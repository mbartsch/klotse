import sys
from time import monotonic
from pathlib import Path

from PySide6.QtCore import QEventLoop, QRect, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QSplashScreen

from .. import __display_version__

ASSETS = Path(__file__).resolve().parent.parent / "assets"
# First one found is used. A PNG is preferred because it can carry transparency.
LOGO_NAMES = ("klotse_logo.png", "logo.png", "klotse_logo.jpg", "klotse_logo.jpeg", "logo.jpg", "logo.jpeg")


def logo_path():
    """The logo file shipped in klotse/assets, or None when it has not been added."""
    return next((ASSETS / name for name in LOGO_NAMES if (ASSETS / name).is_file()), None)


def square_logo(size=None):
    """The logo cropped to a centered square (the artwork sits in the middle of a wide canvas), optionally scaled
    down to at most `size` pixels. Returns a null pixmap when there is no readable logo."""
    path = logo_path()
    pixmap = QPixmap(str(path)) if path else QPixmap()
    if pixmap.isNull():
        return QPixmap()
    side = min(pixmap.width(), pixmap.height())
    pixmap = pixmap.copy(QRect((pixmap.width() - side) // 2, (pixmap.height() - side) // 2, side, side))
    if size and side > size:
        pixmap = pixmap.scaled(size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    return pixmap


def app_icon():
    """The application / window icon (an empty icon when there is no logo)."""
    pixmap = square_logo(256)
    return QIcon(pixmap) if not pixmap.isNull() else QIcon()


def make_splash():
    """Show the startup splash: the GUI thread is busy until the remembered clusters are reopened, so this
    tells the user Klotse is starting instead of leaving them clicking at nothing. Close it with finish(window)."""
    palette = QApplication.palette()
    canvas = QPixmap(440, 400)
    canvas.fill(palette.window().color())
    painter = QPainter(canvas)
    logo = square_logo(260)
    if not logo.isNull():
        painter.drawPixmap((canvas.width() - logo.width()) // 2, 30, logo)
    font = painter.font()
    font.setPointSizeF(font.pointSizeF() * 1.6)
    font.setBold(True)
    painter.setFont(font)
    painter.setPen(palette.windowText().color())
    painter.drawText(QRect(0, 300, canvas.width(), 50), Qt.AlignCenter, f"Klotse {__display_version__}")
    painter.end()
    # On top and activated: started from a terminal (run.sh, python -m klotse), macOS keeps a new app behind the
    # terminal until its main window shows, so a plain splash stayed hidden for the whole restore
    splash = QSplashScreen(canvas, Qt.WindowStaysOnTopHint)
    splash.showMessage("Starting Klotse…", Qt.AlignBottom | Qt.AlignHCenter, palette.windowText().color())
    started = monotonic()
    splash.show()
    splash.raise_()
    splash.activateWindow()
    # The restore that follows blocks the GUI thread, so the splash must be on screen first: the window manager maps
    # it asynchronously, and a single processEvents() returned before that. Nothing else exists yet that could react.
    deadline = monotonic() + 1.0
    while not (splash.windowHandle() and splash.windowHandle().isExposed()) and monotonic() < deadline:
        QApplication.processEvents(QEventLoop.AllEvents, 50)
    splash.repaint()
    QApplication.processEvents()
    handle = splash.windowHandle()
    # for the timing log, which only starts with the main window: when the splash reached the screen, and on what
    splash.startup_info = {"platform": QApplication.platformName(), "exposed": bool(handle and handle.isExposed()),
                           "wait": round(monotonic() - started, 3)}
    return splash


def splash_message(splash, text):
    """Show `text` on the splash. Qt's showMessage also processes pending events, so queued worker answers run
    here, between clusters (restore_clusters calls this before opening the next one, never mid-way)."""
    splash.showMessage(text, Qt.AlignBottom | Qt.AlignHCenter, QApplication.palette().windowText().color())


def set_macos_app_name(name="Klotse"):
    """Run through the Python interpreter (pipx, run.sh, python -m klotse), macOS names the menu bar after the
    interpreter's own bundle: "Python". Rename the running process before the menus are built. A packaged
    Klotse.app already has the right name in its Info.plist, so this only acts on a source or pip install.
    Returns True when the name was set; never raises."""
    if sys.platform != "darwin" or getattr(sys, "frozen", False):
        return False
    try:
        import ctypes
        import ctypes.util
        objc_path = ctypes.util.find_library("objc")
        foundation_path = ctypes.util.find_library("Foundation")
        if not objc_path or not foundation_path:  # LoadLibrary(None) would load this process, not the runtime
            return False
        objc = ctypes.cdll.LoadLibrary(objc_path)
        ctypes.cdll.LoadLibrary(foundation_path)  # makes NSBundle and NSString available
        objc.objc_getClass.restype = objc.sel_registerName.restype = ctypes.c_void_p
        objc.objc_getClass.argtypes = objc.sel_registerName.argtypes = [ctypes.c_char_p]

        def send(receiver, selector, *args):  # objc_msgSend with a signature that fits this call
            kinds = [ctypes.c_char_p if isinstance(a, ctypes.c_char_p) else ctypes.c_void_p for a in args]
            call = ctypes.cast(objc.objc_msgSend, ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, *kinds))
            return call(receiver, objc.sel_registerName(selector), *args)

        def nsstring(text):
            return send(objc.objc_getClass(b"NSString"), b"stringWithUTF8String:", ctypes.c_char_p(text.encode()))

        bundle = send(objc.objc_getClass(b"NSBundle"), b"mainBundle")
        info = send(bundle, b"infoDictionary") if bundle else None
        if not info:
            return False
        send(info, b"setObject:forKey:", nsstring(name), nsstring("CFBundleName"))
        send(send(objc.objc_getClass(b"NSProcessInfo"), b"processInfo"), b"setProcessName:", nsstring(name))
        return True
    except Exception:  # a cosmetic nicety must never stop the app from starting
        return False


def set_windows_app_id():
    """Give the process its own Windows identity so the taskbar shows Klotse's icon, not pythonw's."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Klotse.Klotse")
    except (AttributeError, OSError):
        pass
