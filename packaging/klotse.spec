# PyInstaller spec for Klotse, used for both Windows and macOS.
# Run from the repository root:  python -m PyInstaller --noconfirm --clean packaging/klotse.spec
# (packaging/windows/build.ps1 and packaging/macos/build.sh do this, and the rest of the release steps.)
#
# Windows: dist/Klotse/Klotse.exe (a folder; the installer and the portable zip are made from it)
# macOS:   dist/Klotse.app
#
# Optional environment variables (macOS signing, see packaging/README.md):
#   MACOS_CODESIGN_IDENTITY   e.g. "Developer ID Application: Name (TEAMID)"; without it the app is ad-hoc signed
import os
import re
import sys
from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent  # noqa: F821  (SPECPATH is provided by PyInstaller)
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "packaging"))

import icons  # noqa: E402
import klotse  # noqa: E402
from PyInstaller.utils.hooks import collect_submodules  # noqa: E402

VERSION = klotse.__version__
# Windows file versions and the macOS bundle version must be plain numbers: 0.2.1.dev3 -> 0.2.1
_match = re.match(r"\d+(?:\.\d+){0,2}", VERSION)
NUMERIC_VERSION = _match.group(0) if _match else "0.0.0"
ASSETS = ROOT / "src" / "klotse" / "assets"
LOGO = ASSETS / "klotse_logo.png"
ICON_DIR = ROOT / "build" / "icons"
IS_WINDOWS, IS_MAC = sys.platform == "win32", sys.platform == "darwin"
GO_HELPER = ROOT / "build" / "go-backend" / ("klotse-overview-backend.exe" if IS_WINDOWS else "klotse-overview-backend")
if not GO_HELPER.is_file():
    raise FileNotFoundError(f"Build the Go helper before PyInstaller: {GO_HELPER}")

# The files under src/klotse/assets go to klotse/assets in the app, subfolders included (assets/xterm holds the embedded terminal's
# page; without it the packaged self-test fails). The editable sources in assets/source/ are not packaged.
datas = [(str(path), "klotse_plugins") for path in (ROOT / "src" / "klotse_plugins").glob("*.json")]
for path in ASSETS.rglob("*"):
    if not path.is_file() or path.relative_to(ASSETS).parts[0] == "source":
        continue
    folder = path.parent.relative_to(ASSETS).as_posix()
    datas.append((str(path), "klotse/assets" if folder == "." else f"klotse/assets/{folder}"))

a = Analysis(  # noqa: F821
    [str(ROOT / "packaging" / "entry.py")],
    pathex=[str(ROOT / "src")],
    binaries=[(str(GO_HELPER), ".")],
    datas=datas,
    # The bundled plugins are loaded by name at run time (klotse.plugins.manager.BUNDLED_MODULES), so nothing imports
    # them for PyInstaller to see: list them all, with what they import. The --self-test "plugins" check proves it.
    hiddenimports=collect_submodules("klotse_plugins") + collect_submodules("PySide6.QtWebChannel")
    # The embedded terminal imports these inside functions, which PyInstaller does not follow: list them (the self-test checks them).
    + ["PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets"]
    + (collect_submodules("winpty") if sys.platform == "win32" else []),
    excludes=["tkinter", "pytest", "_pytest", "pytestqt", "unittest"],  # QtWebEngine stays in: the embedded terminal needs it
    noarchive=False,
)
# Klotse is a Qt Widgets app with no OpenGL content, so the 20 MB software OpenGL fallback is dead weight.
UNUSED_BINARIES = {"opengl32sw.dll"}
a.binaries = [entry for entry in a.binaries if os.path.basename(entry[0]).lower() not in UNUSED_BINARIES]
pyz = PYZ(a.pure)  # noqa: F821


def windows_version_file():
    """Version resource: what Explorer shows under Properties -> Details."""
    numbers = (list(int(part) for part in VERSION.split(".") if part.isdigit()) + [0, 0, 0, 0])[:4]
    path = ROOT / "build" / "version_info.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = {"CompanyName": "Marcelo H. Bartsch", "FileDescription": "Klotse - Kubernetes desktop manager",
              "FileVersion": VERSION, "InternalName": "Klotse", "OriginalFilename": "Klotse.exe",
              "ProductName": "Klotse", "ProductVersion": VERSION,
              "LegalCopyright": "Copyright 2026 Marcelo H. Bartsch. Apache License 2.0."}
    strings = ", ".join(f"StringStruct('{key}', '{value}')" for key, value in fields.items())
    path.write_text(
        f"VSVersionInfo(ffi=FixedFileInfo(filevers={tuple(numbers)}, prodvers={tuple(numbers)}, mask=0x3f, flags=0x0, "
        f"OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)), kids=[StringFileInfo([StringTable('040904B0', [{strings}])]), "
        f"VarFileInfo([VarStruct('Translation', [1033, 1200])])])\n", encoding="utf-8")
    return str(path)


exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,  # one-folder build: starts faster than one-file, which unpacks itself on every launch
    name="Klotse",
    console=False,  # no console window; `Klotse.exe --self-test FILE` writes its report to a file instead
    icon=str(icons.make_ico(LOGO, ICON_DIR / "klotse.ico")) if IS_WINDOWS else (
        str(icons.make_icns(LOGO, ICON_DIR / "klotse.icns")) if IS_MAC else None),
    version=windows_version_file() if IS_WINDOWS else None,
    codesign_identity=os.environ.get("MACOS_CODESIGN_IDENTITY") or None if IS_MAC else None,
    entitlements_file=str(ROOT / "packaging" / "macos" / "entitlements.plist") if IS_MAC else None,
)
coll = COLLECT(exe, a.binaries, a.datas, name="Klotse")  # noqa: F821

if IS_MAC:
    app = BUNDLE(  # noqa: F821
        coll,
        name="Klotse.app",
        icon=str(ICON_DIR / "klotse.icns"),
        bundle_identifier="io.github.mbartsch.klotse",
        version=NUMERIC_VERSION,
        info_plist={
            "CFBundleName": "Klotse",
            "CFBundleDisplayName": "Klotse",
            "CFBundleShortVersionString": NUMERIC_VERSION,
            "CFBundleVersion": NUMERIC_VERSION,
            "NSHighResolutionCapable": True,
            "LSApplicationCategoryType": "public.app-category.developer-tools",
            # Without this macOS refuses the Terminal / iTerm2 automation that "Shell" and "Attach" rely on.
            "NSAppleEventsUsageDescription": "Klotse opens shells and attached sessions for pods and nodes in Terminal or iTerm2.",
            "NSHumanReadableCopyright": "Copyright 2026 Marcelo H. Bartsch. Apache License 2.0.",
        },
    )
