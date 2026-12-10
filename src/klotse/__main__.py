import ctypes
import gc
import os
import sys
from functools import partial
from threading import Timer
from time import monotonic, time

import psutil
from PySide6.QtCore import QCoreApplication, QTimer, Qt
from PySide6.QtWidgets import QApplication

from . import cli
from .k8s.client import KubeService
from .k8s.timing import timings
from .ui import branding, environment, log_view, theme, watcher
from .ui.settings_store import default_store
from .ui.main_window import MainWindow

THREAD_GRACE_MS = 1000  # how long a thread that is winding down may take before the process stops waiting for it


def _hard_exit(status):
    """Stop immediately without running DLL teardown while a Qt thread is still blocked (Windows)."""
    if sys.platform == "win32":
        # os._exit still reaches Windows process/DLL teardown, where Qt can crash if a QThread is active.
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        kernel32.TerminateProcess.argtypes = (ctypes.c_void_p, ctypes.c_uint)
        if kernel32.TerminateProcess(kernel32.GetCurrentProcess(), status):
            return
    os._exit(status)


def leave(status, threads=None, hard_exit=None, grace_ms=THREAD_GRACE_MS):
    """End the process once the event loop has returned.

    A QThread that is still running when Python tears down is destroyed mid-run: Qt prints "QThread: Destroyed while
    thread is still running" and aborts (a crash report on macOS). Watch and log threads sit in network reads that
    cannot be interrupted, so they may outlive the window by up to the server-side timeout. Give them a moment
    to finish; if one is still blocked, skip the interpreter teardown and end the process directly."""
    pending = list(threads) if threads is not None else [*watcher.running(), *log_view.running_streamers()]
    deadline = monotonic() + grace_ms / 1000
    for thread in pending:
        thread.wait(max(0, int((deadline - monotonic()) * 1000)))
    if not any(thread.isRunning() for thread in pending):
        sys.exit(status)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except (AttributeError, OSError, ValueError):
            pass  # a packaged Windows app has no console streams
    (hard_exit or _hard_exit)(status)


def collect_garbage_on_gui_thread():
    """Run Python's cycle collector only on the GUI thread, from a timer; returns the timer (keep a reference).

    Left automatic, the collector runs on whichever thread allocates. When Qt deletes a widget (deleteLater), PySide
    releases the GIL part-way through the destructor; a worker thread could then collect and walk the half-destroyed
    wrapper, a segfault in SbkObject_tp_traverse (macOS crash 2026-12-09, 46 worker threads). On the GUI thread a
    collection cannot overlap a widget's destruction. Generations as Python's defaults roughly would: young often."""
    gc.disable()
    ticks = 0

    def collect():
        nonlocal ticks
        ticks += 1
        gc.collect(2 if ticks % 60 == 0 else 1 if ticks % 10 == 0 else 0)

    timer = QTimer(interval=1000)
    timer.timeout.connect(collect)
    timer.start()
    return timer


def main(argv=None):
    status = cli.handle(sys.argv[1:] if argv is None else list(argv))  # --version, --self-test, --terminal-session
    if status is not None:
        sys.exit(status)
    environment.prepare_environment()  # macOS: make kubectl and auth helpers findable when started from Finder
    branding.set_windows_app_id()
    branding.set_macos_app_name()  # menu bar says Klotse, not Python, when run through the interpreter
    # QtWebEngine (the embedded terminal) wants this set before the application exists; it costs nothing otherwise
    QCoreApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
    app = QApplication(sys.argv)
    collector = collect_garbage_on_gui_thread()  # noqa: F841 - the timer must outlive this frame's setup
    settings = default_store()
    font = theme.FontSettings(settings).selected()
    theme.set_application_font(app, font)
    theme.apply(app, theme.ThemeSettings(settings).selected())
    app.setApplicationName("Klotse")
    app.setDesktopFileName("klotse")  # Wayland matches the window to klotse.desktop (see desktop_entry.py)
    app.setWindowIcon(branding.app_icon())
    overview = os.environ.get("KLOTSE_OVERVIEW_BACKEND")
    if overview is None and getattr(sys, "frozen", False):
        from .k8s.overview_backend import bundled_executable
        overview = bundled_executable()
    backend = None
    if overview:
        from .k8s.overview_backend import OverviewBackend
        backend = OverviewBackend(None if overview == "python" else overview)

    factory = KubeService if backend is None else partial(KubeService, overview_backend=backend)
    before_splash = time() - psutil.Process().create_time()  # interpreter start, imports and Qt setup
    splash = branding.make_splash()  # building the window and reopening clusters blocks the GUI thread for seconds
    win = MainWindow(factory)  # each open cluster gets its own connection
    timings.record("phase", "startup.splash", before_splash, **getattr(splash, "startup_info", {}))
    # only the clusters the user asked to remember when exiting; otherwise a clean list
    win.restore_clusters(progress=lambda text: branding.splash_message(splash, text))
    exit_timer = None

    def bound_shutdown():
        nonlocal exit_timer
        if exit_timer is None:
            # Qt waits for running QRunnables during teardown. A blocked API or
            # credential helper cannot be safely interrupted; bound process exit.
            exit_timer = Timer(3.0, lambda: _hard_exit(0))
            exit_timer.daemon = True
            exit_timer.start()

    win.closing.connect(bound_shutdown)
    if backend is not None:
        win.closing.connect(backend.close)
    # Also cover native application Quit, which may bypass the window close event.
    app.aboutToQuit.connect(win.shutdown)
    win.show()
    splash.finish(win)
    if backend is not None:
        message = ("Go backend enabled: Kubernetes resources, metrics, logs and resource writes."
                   if backend.executable else "Kubernetes reads and writes use Python.")
        if sys.stderr is not None:
            print(message, file=sys.stderr)
        win.statusBar().showMessage(message, 15000)
    leave(app.exec())


if __name__ == "__main__":
    main()
