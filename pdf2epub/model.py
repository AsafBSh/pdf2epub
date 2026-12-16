"""Reading-order book content and Unicode direction resolution."""

from dataclasses import dataclass, field
from typing import Literal
import unicodedata


Direction = Literal["auto", "rtl", "ltr"]


class SourceBlock:
    page_number: int | None

    def __post_init__(self):
        if self.page_number is not None and self.page_number < 1:
            raise ValueError("Source page numbers start at 1")


@dataclass
class Run:
    text: str
    bold: bool = False
    italic: bool = False


@dataclass
class Heading(SourceBlock):
    level: int
    runs: list[Run]
    page_number: int | None = None

    def __post_init__(self):
        super().__post_init__()
        if self.level not in (1, 2, 3):
            raise ValueError("Heading levels must be 1, 2 or 3")


@dataclass
class Paragraph(SourceBlock):
    runs: list[Run]
    direction: Direction = "auto"
    page_number: int | None = None

    def __post_init__(self):
        super().__post_init__()
        _validate_direction(self.direction)


@dataclass
class Image(SourceBlock):
    data: bytes
    media_type: str
    alt: str
    width_px: int
    height_px: int
    page_number: int | None = None


@dataclass
class Table(SourceBlock):
    rows: list[list[str]]
    header: bool = False
    page_number: int | None = None


@dataclass
class PageImage(SourceBlock):
    data: bytes
    media_type: str
    page_number: int | None = None


@dataclass
class PageBreak(SourceBlock):
    page_number: int | None = None


Block = Heading | Paragraph | Image | Table | PageImage | PageBreak


@dataclass
class Book:
    title: str
    author: str = ""
    language: str = "en"
    direction: Direction = "auto"
    blocks: list[Block] = field(default_factory=list)
    cover: bytes | None = None

    def __post_init__(self):
        _validate_direction(self.direction)


def _validate_direction(direction):
    if direction not in ("auto", "rtl", "ltr"):
        raise ValueError(f"Unknown direction: {direction}")


def _content_text(book):
    for block in book.blocks:
        if isinstance(block, (Heading, Paragraph)):
            yield from (run.text for run in block.runs)
        elif isinstance(block, Table):
            for row in block.rows:
                yield from row


def book_direction(book: Book) -> str:
    if book.direction != "auto":
        return book.direction
    letters = hebrew = 0
    for text in _content_text(book):
        for char in text:
            if char.isalpha():
                letters += 1
                hebrew += unicodedata.bidirectional(char) in ("R", "AL")
    return "rtl" if 10 * hebrew > 3 * letters else "ltr"


def paragraph_direction(paragraph: Paragraph, fallback: str) -> str:
    if paragraph.direction != "auto":
        return paragraph.direction
    for run in paragraph.runs:
        for char in run.text:
            strong = unicodedata.bidirectional(char)
            if strong in ("R", "AL"):
                return "rtl"
            if strong == "L":
                return "ltr"
    return fallback
