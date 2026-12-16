"""Build the Windows program: dist/PDF2epub/PDF2epub.exe plus pdf2epub-cli.exe and OCR language data.

Run from any folder:  python packaging/build.py
The first run creates a private Python environment in build/venv and installs requirements.txt and
requirements-build.txt there (needs internet once). Building from that clean environment keeps
unrelated packages installed on this PC out of the program.
"""
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "build"
DIST = ROOT / "dist"
APP = DIST / "PDF2epub"
VENV = BUILD / "venv"
VENV_PYTHON = VENV / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
REQUIRED_LANGUAGES = ("heb", "eng")


def in_build_environment():
    return Path(sys.prefix).resolve() == VENV.resolve()


def prepare_environment():
    if not VENV_PYTHON.is_file():
        subprocess.run([sys.executable, "-m", "venv", str(VENV)], check=True)
    subprocess.run([str(VENV_PYTHON), "-m", "pip", "install", "--disable-pip-version-check", "-q",
                    "-r", str(ROOT / "requirements.txt"), "-r", str(ROOT / "requirements-build.txt")],
                   check=True)


def make_icon(path):
    from PIL import Image, ImageDraw, ImageFont

    size = 256
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((8, 8, size - 8, size - 8), radius=52, fill=(37, 99, 235, 255))
    draw.rounded_rectangle((70, 42, 186, 214), radius=14, fill=(242, 240, 235, 255))
    for top in range(78, 190, 22):
        draw.rounded_rectangle((92, top, 164, top + 8), radius=4, fill=(28, 28, 28, 255))
    try:
        font = ImageFont.truetype("arialbd.ttf", 64)
    except OSError:
        font = ImageFont.load_default()
    draw.ellipse((150, 150, 240, 240), fill=(16, 185, 129, 255))
    draw.text((195, 195), "E", font=font, fill="white", anchor="mm")
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])


def check_language_data(source):
    missing = [code for code in REQUIRED_LANGUAGES if not (source / f"{code}.traineddata").is_file()]
    if missing:
        sys.exit(f"Missing OCR language data in {source}: {', '.join(missing)}. See docs/user-guide.md.")


def copy_language_data(source, target):
    files = sorted(source.glob("*.traineddata"))
    target.mkdir(parents=True, exist_ok=True)
    for file in files:
        shutil.copy2(file, target / file.name)
    return [file.stem for file in files]


def main():
    check_language_data(ROOT / "tessdata")
    if not in_build_environment():
        prepare_environment()
        sys.exit(subprocess.run([str(VENV_PYTHON), str(Path(__file__).resolve())]).returncode)
    make_icon(BUILD / "pdf2epub.ico")
    if APP.exists():
        shutil.rmtree(APP)
    subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
                    "--distpath", str(DIST), "--workpath", str(BUILD / "pyinstaller"),
                    str(ROOT / "packaging" / "pdf2epub.spec")], check=True)
    languages = copy_language_data(ROOT / "tessdata", APP / "tessdata")
    shutil.copy2(ROOT / "docs" / "user-guide.md", APP / "README.md")
    shutil.copy2(ROOT / "LICENSE", APP / "LICENSE.txt")
    shutil.copy2(ROOT / "packaging" / "licenses" / "tessdata-LICENSE.txt", APP / "tessdata" / "LICENSE.txt")
    size = sum(path.stat().st_size for path in APP.rglob("*") if path.is_file())
    print(f"Built {APP}  ({size / 2**20:.0f} MB, OCR languages: {', '.join(languages)})")


if __name__ == "__main__":
    main()
