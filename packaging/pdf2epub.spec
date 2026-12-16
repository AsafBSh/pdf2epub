# PyInstaller spec: one folder with PDF2epub.exe (window) and pdf2epub-cli.exe (command line).
# Run through packaging/build.py, which also writes the icon and copies the OCR language data.
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files

HERE = Path(SPECPATH)
ROOT = HERE.parent
ICON = str(ROOT / "build" / "pdf2epub.ico")
DATAS = collect_data_files("customtkinter")
EXCLUDES = [
    # Test tools.
    "pytest", "_pytest",
    # PyMuPDF's optional layout analyser (ONNX models). The converter calls find_tables(use_layout=False).
    "pymupdf.layout", "pymupdf4llm", "onnxruntime",
    # Pulled in only by optional imports in Pillow and the layout package; never imported at run time.
    "numpy", "yaml", "_yaml", "psutil",
]
# Data the program never reads: the layout models and MuPDF's C headers and .lib files.
DROP_PREFIXES = ("pymupdf/layout/", "pymupdf/mupdf-devel/")


def keep(entries):
    return [entry for entry in entries
            if not entry[0].replace("\\", "/").lower().startswith(DROP_PREFIXES)]


def analysis(script):
    result = Analysis([str(HERE / script)], pathex=[str(ROOT)], datas=DATAS, excludes=EXCLUDES,
                      noarchive=False)
    result.datas = keep(result.datas)
    result.binaries = keep(result.binaries)
    return result


window = analysis("launch_window.py")
console = analysis("launch_cli.py")
window_exe = EXE(PYZ(window.pure), window.scripts, [], exclude_binaries=True, name="PDF2epub",
                 icon=ICON, console=False, upx=False)
console_exe = EXE(PYZ(console.pure), console.scripts, [], exclude_binaries=True, name="pdf2epub-cli",
                  icon=ICON, console=True, upx=False)
COLLECT(window_exe, window.binaries, window.datas, console_exe, console.binaries, console.datas,
        name="PDF2epub", upx=False)
