"""Public PDF conversion API.

The converter and EPUB writer load on first use, so the command line and the window start
without PyMuPDF and Pillow.
"""
from importlib import import_module
import os
import sys
import types

from .model import Book, Heading, Image, PageBreak, PageImage, Paragraph, Run, Table

# The pymupdf_layout package is not shipped; keep its advice off the command-line output.
os.environ.setdefault("PYMUPDF_SUGGEST_LAYOUT_ANALYZER", "0")

__all__ = [
    "Book", "ConvertOptions", "ConvertResult", "Heading", "Image", "PageBreak",
    "PageImage", "Paragraph", "Run", "Table", "convert", "write_epub",
]

_LAZY = {"convert": ".convert", "ConvertOptions": ".convert", "ConvertResult": ".convert",
         "write_epub": ".epub"}


def __getattr__(name):
    if name not in _LAZY:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(_LAZY[name], __name__), name)
    globals()[name] = value
    return value


class _Package(types.ModuleType):
    def __setattr__(self, name, value):
        # Importing the pdf2epub.convert submodule binds it here; keep the public function instead.
        if name == "convert" and isinstance(value, types.ModuleType):
            value = value.convert
        super().__setattr__(name, value)


sys.modules[__name__].__class__ = _Package
