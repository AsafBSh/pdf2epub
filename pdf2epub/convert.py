"""Convert selected PDF pages to a new EPUB in the destination directory."""
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from functools import cache
from io import BytesIO
from itertools import count
from pathlib import Path
import re

import pymupdf
from PIL import Image as PillowImage

from . import extract, ocr
from .epub import _write_epub_stream, check_output_directory
from .extract import MAX_RENDER_PIXELS
from .model import Book, Heading, Image, PageImage, Paragraph, Table
from .ocr import UNAVAILABLE


@dataclass
class ConvertOptions:
    mode: str = "auto"
    ocr: str = "auto"
    ocr_lang: str = "heb+eng"
    direction: str = "auto"
    title: str | None = None
    author: str | None = None
    grayscale: bool = True
    image_max_width: int = 1072
    jpeg_quality: int = 80
    pages: str | Sequence[int] | None = None
    kepub: bool = False


@dataclass
class ConvertResult:
    output_path: Path
    pages_total: int
    pages_reflowed: int
    pages_as_image: int
    pages_ocr: int
    images: int
    tables: int
    warnings: list[str] = field(default_factory=list)


def _selected_pages(selection, total):
    if total == 0:
        raise ValueError("PDF has no pages")
    if selection is None:
        return range(1, total + 1)
    selected = set()
    items = selection.split(",") if isinstance(selection, str) else selection
    for item in items:
        match = re.fullmatch(r"\s*([0-9]+)(?:\s*-\s*([0-9]+))?\s*", str(item))
        if not match:
            raise ValueError(f"Invalid page selection: {item!r}")
        start = int(match[1])
        end = int(match[2] or start)
        if not 1 <= start <= end <= total:
            raise ValueError(f"Page range {item!r} is outside 1–{total} or reversed")
        selected.update(range(start, end + 1))
    if not selected:
        raise ValueError("Select at least one page")
    return sorted(selected)


def _render(page, options, evidence=None):
    (evidence or extract.PageEvidence(page)).check_decode_sizes()
    matrix = extract.render_matrix(page.rect, options.image_max_width, MAX_RENDER_PIXELS)
    pix = page.get_pixmap(matrix=matrix, alpha=False,
                          colorspace=pymupdf.csGRAY if options.grayscale else pymupdf.csRGB)
    with PillowImage.frombytes("L" if options.grayscale else "RGB", (pix.width, pix.height),
                               pix.samples) as image:
        if image.width > options.image_max_width:
            image.thumbnail((options.image_max_width, image.height))
        stream = BytesIO()
        image.save(stream, "JPEG", quality=options.jpeg_quality)
        return stream.getvalue()


def _save(book, out_dir, stem, kepub):
    suffix = ".kepub.epub" if kepub else ".epub"
    if not kepub and stem.lower().endswith(".kepub"):
        stem += " (plain)"
    check_output_directory(out_dir.resolve())
    out_dir.mkdir(parents=True, exist_ok=True)
    for index in count(1):
        name = stem if index == 1 else f"{stem} ({index})"
        path = out_dir / (name + suffix)
        try:
            destination = path.open("xb")
        except FileExistsError:
            continue
        try:
            with destination:
                _write_epub_stream(book, destination, kepub)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        return path


def _extract_page(page, options, stats, cover, warnings, before_recognition, discover):
    number = page.number + 1
    evidence = extract.PageEvidence(page)
    kind = extract.classify_page(page, options.mode, evidence=evidence)
    if kind == "reflow":
        return "Reflowed", extract.reflow_page(page, options, stats, evidence, warn=warnings.append)
    reason = None
    if options.mode != "fixed" and options.ocr != "off" and (
            kind == "scanned" or (options.ocr == "on" and evidence.characters < extract.SCAN_CHARACTERS)):
        evidence.check_decode_sizes()
        reasons = []
        blocks = extract.ocr_page(page, options, discover=discover, before_recognition=before_recognition,
                                  warn=reasons.append)
        if blocks is not None:
            for block in blocks:
                block.page_number = number
            return "OCR", blocks
        reason = reasons[0] if reasons else f"Page {number}: OCR returned no text. Rendered as an image."
    data = cover if number == 1 and cover is not None else _render(page, options, evidence)
    if reason and (reason != UNAVAILABLE or reason not in warnings):
        warnings.append(reason)
    return "Rendered", [PageImage(data, "image/jpeg", number)]


def convert(pdf_path: str | Path, out_dir: str | Path, options: ConvertOptions,
            progress: Callable[[int, int, str], None] | None = None) -> ConvertResult:
    """Report selected page outcomes and counts of inline images and tables."""
    if options.mode not in ("auto", "fixed", "reflow") or options.ocr not in ("auto", "on", "off"):
        raise ValueError("Invalid conversion or OCR mode")
    if options.direction not in ("auto", "ltr", "rtl"):
        raise ValueError("Invalid book direction")
    if options.image_max_width < 1 or not 1 <= options.jpeg_quality <= 100:
        raise ValueError("Width must be positive and JPEG quality must be in 1–100")
    source = Path(pdf_path)
    with pymupdf.open(source) as document:
        if not document.is_pdf or document.needs_pass:
            raise ValueError("Input must be an unlocked PDF")
        pages = _selected_pages(options.pages, len(document))
        metadata = document.metadata or {}
        book = Book(options.title or metadata.get("title") or source.stem,
                    options.author if options.author is not None else metadata.get("author") or "")
        stats = extract.document_statistics(document)
        letters = replace(stats.letters)
        warnings = []
        try:
            book.cover = _render(document[0], options)
        except Exception as error:
            warnings.append(f"Page 1: cover could not be rendered ({type(error).__name__}).")
        outcomes = {"Reflowed": 0, "Rendered": 0, "OCR": 0, "Skipped": 0}
        discover = cache(ocr.find_tesseract)
        for done, number in enumerate(pages, 1):
            in_progress_callback = False

            def before_recognition():
                # Cancellation from the caller must propagate past page recovery.
                nonlocal in_progress_callback
                in_progress_callback = True
                progress(done - 1, len(pages), f"OCR page {number}")
                in_progress_callback = False

            try:
                outcome, blocks = _extract_page(document[number - 1], options, stats, book.cover,
                                                warnings, before_recognition if progress else None, discover)
            except Exception as error:
                if in_progress_callback:
                    raise
                layout_error = type(error).__name__
                try:
                    data = _render(document[number - 1], options)
                except Exception as render_error:
                    warnings.append(f"Page {number}: skipped, the page could not be read "
                                    f"({type(render_error).__name__}).")
                    outcome, blocks = "Skipped", []
                else:
                    warnings.append(f"Page {number}: could not read the page layout ({layout_error}). "
                                    "Rendered as an image.")
                    outcome, blocks = "Rendered", [PageImage(data, "image/jpeg", number)]
            if outcome == "OCR":
                for block in blocks:
                    if isinstance(block, (Paragraph, Heading)):
                        for run in block.runs:
                            letters.add(run.text)
            book.blocks.extend(blocks)
            outcomes[outcome] += 1
            if progress is not None:
                progress(done, len(pages), f"{outcome} page {number}")
        book.direction = letters.direction if options.direction == "auto" else options.direction
        book.language = "he" if letters.direction == "rtl" else "en"
    path = _save(book, Path(out_dir), source.stem, options.kepub)
    return ConvertResult(path, len(pages), outcomes["Reflowed"], outcomes["Rendered"], outcomes["OCR"],
                         sum(isinstance(b, Image) for b in book.blocks),
                         sum(isinstance(b, Table) for b in book.blocks), warnings)
