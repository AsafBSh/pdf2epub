"""Discover local OCR resources and turn a recognized page into reading-order text."""
from dataclasses import dataclass
from math import ceil
import os
from pathlib import Path
import re
import subprocess
import sys
import unicodedata

from .model import Block


PROJECT_TESSDATA = Path(__file__).resolve().parents[1] / "tessdata"
WINDOWS_EXECUTABLES = (
    Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe"),
    Path(r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe"),
)
OCR_DPI = 300
MAX_OCR_PIXELS = 12_000_000  # Fits Letter, A4 and Legal at 300 DPI.
UNAVAILABLE = ("OCR unavailable. Install Tesseract or set TESSERACT_EXE, and set "
               "PDF2EPUB_TESSDATA to a directory containing all requested language files.")


# Display names, in the order the window lists them. Any other installed language shows by its code.
LANGUAGE_NAMES = {
    "heb": "Hebrew", "eng": "English", "rus": "Russian",
    "ukr": "Ukrainian", "fra": "French", "deu": "German", "spa": "Spanish", "ita": "Italian",
    "por": "Portuguese", "chi_sim": "Chinese (simplified)", "jpn": "Japanese",
}
_NOT_LANGUAGES = {"osd", "equ"}


def language_name(code):
    return LANGUAGE_NAMES.get(code, code)


def installed_languages() -> list[str]:
    """Language codes with readable data in any directory OCR searches, in display order."""
    directories = [os.getenv("PDF2EPUB_TESSDATA"), PROJECT_TESSDATA]
    engine = _engine()
    if engine:
        directories.append(engine.parent / "tessdata")
    found = set()
    for directory in directories:
        if not directory or not os.path.isdir(directory):
            continue
        for path in Path(directory).glob("*.traineddata"):
            code = path.stem
            if (code not in _NOT_LANGUAGES and not code.endswith("_vert")
                    and re.fullmatch(r"[A-Za-z0-9_-]+", code) and os.access(path, os.R_OK)):
                found.add(code)
    order = list(LANGUAGE_NAMES)
    return sorted(found, key=lambda code: (order.index(code) if code in order else len(order), code))


def _path_directories():
    return [Path(os.path.abspath(entry.strip('"')))
            for entry in os.environ.get("PATH", "").split(os.pathsep) if entry]


def _engine() -> Path | None:
    if getattr(sys, "frozen", False):
        # The packaged program reads scans with the Tesseract engine built into PyMuPDF; only
        # language data is needed, in the tessdata folder beside the program.
        return Path(sys.executable).resolve()
    name = "tesseract.exe" if os.name == "nt" else "tesseract"
    directories_on_path = _path_directories()
    override = os.getenv("TESSERACT_EXE")
    candidates = [Path(override)] if override else []
    candidates.extend(directory / name for directory in directories_on_path)
    candidates.extend(WINDOWS_EXECUTABLES)
    exe = None
    for path in candidates:
        if os.name == "nt" and path.suffix.lower() != ".exe":
            continue
        if not os.path.isfile(path) or not os.access(path, os.X_OK):
            continue
        try:
            version = subprocess.run([str(path.resolve()), "--version"], timeout=5,
                                     stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, check=True)
        except (OSError, subprocess.SubprocessError):
            continue
        if re.search(rb"^tesseract\s+v?\d", version.stdout, re.MULTILINE | re.IGNORECASE):
            exe = path.resolve()
            break
    return exe


def find_tesseract(ocr_lang="heb+eng") -> tuple[Path | None, Path | None]:
    path_value = os.environ.get("PATH", "")
    directories_on_path = _path_directories()
    exe = _engine()
    languages = ocr_lang.split("+")
    if not all(re.fullmatch(r"[A-Za-z0-9_-]+", lang) for lang in languages):
        return exe, None
    directories = (os.getenv("PDF2EPUB_TESSDATA"), PROJECT_TESSDATA,
                   exe.parent / "tessdata" if exe else None)
    data = None
    for directory in directories:
        if directory:
            files = (Path(directory) / (lang + ".traineddata") for lang in languages)
            if all(os.path.isfile(p) and os.access(p, os.R_OK) for p in files):
                data = Path(directory).resolve()
                break
    if exe and data and exe.parent not in directories_on_path:
        os.environ["PATH"] = str(exe.parent) + (os.pathsep + path_value if path_value else "")
    return exe, data


@dataclass
class LetterCounts:
    total: int = 0
    hebrew: int = 0

    def add(self, text):
        for ch in text:
            if ch.isalpha():
                self.total += 1
                # Hebrew, Yiddish, Arabic, Persian and other right-to-left scripts.
                self.hebrew += unicodedata.bidirectional(ch) in ("R", "AL")

    @property
    def direction(self):
        return "rtl" if 10 * self.hebrew > 3 * self.total else "ltr"


def _quality(data):
    letters = LetterCounts()
    words = singles = 0
    for block in data["blocks"]:
        for line in block.get("lines", ()):
            text = "".join(span["text"] for span in line["spans"])
            letters.add(text)
            length = 0
            for ch in text:
                if ch.isalpha():
                    length += 1
                elif not unicodedata.category(ch).startswith("M"):
                    words += length > 0
                    singles += length == 1
                    length = 0
            words += length > 0
            singles += length == 1
    return letters if letters.total >= 20 and 5 * singles <= 2 * words else None


def ocr_page(page, options, *, discover=None, before_recognition=None, warn=None) -> list[Block] | None:
    from .extract import build_blocks

    if options.ocr == "off":
        return None
    if discover is None:
        discover = find_tesseract
    exe, data_dir = discover(options.ocr_lang)
    if exe is None or data_dir is None:
        if warn is not None:
            warn(UNAVAILABLE)
        return None
    number = page.number + 1
    rect = page.rect
    width = ceil(rect.width * OCR_DPI / 72)
    height = ceil(rect.height * OCR_DPI / 72)
    if width * height > MAX_OCR_PIXELS:
        if warn is not None:
            warn(f"Page {number}: OCR exceeds the render pixel limit. Rendered as an image.")
        return None
    if before_recognition is not None:
        before_recognition()
    try:
        textpage = page.get_textpage_ocr(language=options.ocr_lang, dpi=OCR_DPI, full=True,
                                         tessdata=str(data_dir))
        data = page.get_text("dict", textpage=textpage, sort=True)
    except Exception:
        # PyMuPDF's exception types vary by backend. Keep document text out of warnings.
        if warn is not None:
            warn(f"Page {number}: OCR failed. Rendered as an image.")
        return None
    letters = _quality(data)
    if letters:
        direction = letters.direction if options.direction == "auto" else options.direction
        blocks = build_blocks(data, number, direction, repair_visual=False)
        if blocks:
            return blocks
    if warn is not None:
        warn(f"Page {number}: OCR text quality was too low. Rendered as an image.")
    return None
