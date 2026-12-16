# PDF2epub

Convert PDF files, including Hebrew and scanned books, into clean EPUB e-books - with OCR, right-to-left support and optional Kobo format.

PDF2epub turns a PDF into a reflowable EPUB that fits a small e-reader screen. It keeps text as real text, detects right-to-left books, reads scanned pages with OCR, and keeps pages it cannot reflow (pictures, complex layouts) as page images. The output is a standard EPUB 3 book that works in any EPUB reader. A Kobo edition (`.kepub.epub`) is one switch away.

![PDF2epub window: book list, page thumbnails and settings](docs/images/screenshot-pages.png)

![Reader preview of a converted Hebrew book, dark theme](docs/images/screenshot-preview.png)

**Download:** get the ready-to-run Windows program from [Releases](https://github.com/AsafBSh/pdf2epub/releases) - unzip and run `PDF2epub.exe`, no Python needed.

## Features

- **Plain EPUB by default** - EPUB 3 with a legacy NCX table of contents, for Kobo, PocketBook, Tolino, Apple Books, Calibre and other EPUB readers.
- **Hebrew and right-to-left** - text direction is detected per book; mixed Hebrew/English lines, numbers and nikud are kept in the right order.
- **Scanned books** - built-in OCR (Tesseract via PyMuPDF) for Hebrew, English, Russian, Ukrainian, French, German, Spanish, Italian, Portuguese, Chinese (simplified) and Japanese.
- **Smart layout per page** - `auto` decides for each page between flowing text, a page picture or OCR. Paragraphs, headings, two-column pages, tables and images are handled.
- **Modern window** - book list with covers, page thumbnails with a check box per page, a six-inch reader preview, light and dark themes, drag-and-drop launcher.
- **Kobo extras (optional)** - Kobo format (`.kepub.epub`) for Kobo's own reading engine, and copy-to-Kobo when the device is connected over USB.
- **Command line** - every option of the window, for scripts and batch work.

## Quick start (Windows, from source)

Requires Python 3.13 with Tcl/Tk.

```powershell
git clone https://github.com/AsafBSh/pdf2epub.git
cd pdf2epub
python -m pip install -r requirements.txt
```

Open the window:

```powershell
python -m pdf2epub --gui
```

or double-click `PDF2epub.bat`. You can also drop PDF files on `Convert-Drop-PDF-Here.bat`.

Convert from the terminal:

```powershell
python -m pdf2epub "My Book.pdf" -o ".\Books"
python -m pdf2epub "My Book.pdf" -o ".\Books" --kepub
```

Books are saved as `My Book.epub` (or `My Book.kepub.epub` with `--kepub`). Run `python -m pdf2epub --help` for all options.

### OCR language data

OCR needs Tesseract language files (`<code>.traineddata`), which are not stored in this repository. Download the ones you need from [tesseract-ocr/tessdata_best](https://github.com/tesseract-ocr/tessdata_best) into a `tessdata` folder in the project (for example `heb.traineddata` and `eng.traineddata`). Chinese and Japanese also need `chi_sim_vert` and `jpn_vert`. List what is installed with:

```powershell
python -m pdf2epub --list-languages
```

## Build the Windows program

```powershell
python -m pip install -r requirements-build.txt
python packaging/build.py
```

The build creates `dist\PDF2epub\` with `PDF2epub.exe` (window), `pdf2epub-cli.exe` (command line) and the OCR language data from `tessdata`. The program runs on a PC without Python or Tesseract installed.

## Documentation

- [User guide](docs/user-guide.md) - setup, the window, layouts, every command-line option, troubleshooting.
- [Hebrew on Kobo](docs/hebrew-on-kobo.md) - Hebrew fonts and test books for Kobo e-readers.

## Project layout

| Path | What |
|---|---|
| `pdf2epub/` | The converter: PDF reading (`extract.py`), OCR (`ocr.py`), EPUB writing (`epub.py`), window (`gui.py`), command line (`cli.py`), Kobo copy (`kobo.py`). |
| `packaging/` | PyInstaller build of the Windows program. |
| `docs/` | User guide, Hebrew-on-Kobo guide and screenshots. |
| `fonts/` | Hebrew fonts for Kobo (Tinos, David Libre, Noto Serif Hebrew). |
| `build_test_epub.py`, `check_fonts.py` | Helper scripts for Hebrew test books and font checks. |

## License

PDF2epub is free software under the [GNU Affero General Public License v3.0](LICENSE).

Third-party parts:

- [PyMuPDF](https://github.com/pymupdf/PyMuPDF) - AGPL-3.0 (includes MuPDF and Tesseract).
- [CustomTkinter](https://github.com/TomSchimansky/CustomTkinter) - MIT.
- [Pillow](https://github.com/python-pillow/Pillow) - MIT-CMU.
- Fonts in `fonts/` (Tinos, David Libre, Noto Serif Hebrew) - [SIL Open Font License 1.1](fonts/OFL.txt).
- Tesseract language data (`tessdata`, downloaded separately and bundled in the Windows build) - Apache-2.0.
