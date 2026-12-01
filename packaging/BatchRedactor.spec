# PyInstaller spec for Batch Redactor (bundles the Tesseract OCR engine).
#   set BR_TESSERACT_DIR=<folder with tesseract.exe, its DLLs and tessdata\>   (default: build\tesseract)
#   Single-file exe:  pyinstaller packaging/BatchRedactor.spec
#   Portable folder:  set BR_ONEDIR=1 then run the same command
# -*- mode: python ; coding: utf-8 -*-
import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules

ROOT = Path(SPECPATH).resolve().parent
ONEDIR = os.environ.get("BR_ONEDIR") == "1"
TESS = Path(os.environ.get("BR_TESSERACT_DIR", ROOT / "build" / "tesseract"))
if not TESS.is_absolute():  # relative to the project root, not to this spec file
    TESS = (ROOT / TESS).resolve()
if not (TESS / "tesseract.exe").exists():
    raise SystemExit(f"Tesseract not found in {TESS} - set BR_TESSERACT_DIR")

datas = [
    (str(ROOT / "batch_redactor" / "resources"), "batch_redactor/resources"),
    (str(ROOT / "THIRD_PARTY_LICENSES.md"), "."),
    (str(ROOT / "LICENSE"), "."),
    (str(TESS / "tessdata"), "tesseract/tessdata"),
]
binaries = [(str(p), "tesseract") for p in TESS.iterdir() if p.suffix.lower() in (".exe", ".dll")]
hiddenimports = ["zxingcpp"]
for pkg in ("pypdfium2", "pypdfium2_raw"):
    try:
        datas += collect_data_files(pkg)
        binaries += collect_dynamic_libs(pkg)
        hiddenimports += collect_submodules(pkg)
    except Exception:
        pass

excludes = [
    "tkinter", "matplotlib", "scipy", "pandas", "IPython", "pytest", "reportlab", "PyQt5", "PyQt6",
    "pytesseract", "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtQml", "PySide6.QtQuick",
    "PySide6.QtMultimedia", "PySide6.Qt3DCore", "PySide6.QtCharts", "PySide6.QtDataVisualization",
    "PySide6.QtPdf", "PySide6.QtSql", "PySide6.QtNetwork", "PySide6.QtOpenGL",
]

a = Analysis(
    [str(ROOT / "packaging" / "launcher_batch.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=excludes,
    noarchive=False,
)
pyz = PYZ(a.pure)
common = dict(
    name="BatchRedactor",
    debug=False,
    strip=False,
    upx=False,
    console=False,
    icon=str(ROOT / "batch_redactor" / "resources" / "icon.ico"),
    version=str(ROOT / "packaging" / "version_info_batch.txt"),
)

if ONEDIR:
    exe = EXE(pyz, a.scripts, [], exclude_binaries=True, **common)
    coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="BatchRedactor_portable")
else:
    exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], runtime_tmpdir=None, **common)
