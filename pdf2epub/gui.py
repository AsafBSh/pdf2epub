"""Modern conversion window with page thumbnails and a six-inch reader preview.

Only launch() creates a root window. All MuPDF work (conversion, thumbnails and the
preview) runs on one worker thread, because PyMuPDF must not be used from several
threads at the same time.
"""
from dataclasses import dataclass, field, replace
import os
from pathlib import Path
from queue import Empty, Queue
from threading import Event, Thread
import tkinter as tk
from tkinter import filedialog

import customtkinter as ctk

from .cli import default_output_dir, folder_pdfs
from .kobo import copy_to_kobo, drive_label, find_kobo_drives, validate_drive
from .ocr import find_tesseract, installed_languages, language_name


LAYOUT = {"Auto": "auto", "Flowing text": "reflow", "Exact pages": "fixed"}
DIRECTION = {"Auto": "auto", "Right-to-left": "rtl", "Left-to-right": "ltr"}
APPEARANCE = {"System": "system", "Light": "light", "Dark": "dark"}
KINDS = {"reflow": "Text", "image": "Picture", "scanned": "Scan (OCR)"}
NO_KOBO = "No Kobo found"
STARTUP_DELAY_MS = 50  # Tesseract and Kobo checks wait this long after the window opens.

THUMB_WIDTH = 132
CARD_THUMB_WIDTH = 40
PAGE_BLOCK = 48
FAST_PICTURE_ITEMS = 1500
COLUMNS = 4
# Kobo Aura Edition 2: 6-inch screen, 758 x 1024 pixels (about 3.57 x 4.83 inches).
KOBO_PAGE = (257, 348)
KOBO_FONT_SIZE = 9
PREVIEW_WIDTH = 379
PAPER = "#f2f0eb"
INK = "#1c1c1c"

ACCENT = ("#2563eb", "#3b82f6")
ACCENT_HOVER = ("#1d4ed8", "#2563eb")
MUTED = ("#6b7280", "#9ca3af")
CARD = ("#ffffff", "#262a33")
CARD_SELECTED = ("#dbeafe", "#1e3a8a")
SURFACE = ("#f3f4f6", "#1b1e24")
BORDER = ("#e5e7eb", "#363b47")
BADGE = {"Text": ("#dcfce7", "#14532d"), "Picture": ("#fef3c7", "#78350f"),
         "Scan (OCR)": ("#e0e7ff", "#312e81"), "Unknown": ("#f3f4f6", "#374151")}


class Cancelled(Exception):
    """Stop the batch at a converter callback."""


def convert(*args, **kwargs):
    """Load the converter (PyMuPDF) on the worker thread, at the first conversion."""
    from .convert import convert as real_convert

    return real_convert(*args, **kwargs)


def run_batch(files, output, options, drive, events, cancel, pages=None, idle=None):
    """Convert files one by one and report through the events queue.

    pages maps a file to the page numbers to convert; idle runs between pages so the
    worker can do short jobs (thumbnails) while a long conversion is in progress.
    """
    saved = copied = failures = 0
    interrupted = False

    def progress(done, total, message):
        if cancel.is_set():
            raise Cancelled()
        events.put(("page", done, total, message))
        if idle is not None:
            idle()

    for path in files:
        if cancel.is_set():
            interrupted = True
            break
        events.put(("file", path, "Converting"))
        file_options = replace(options, pages=pages[path]) if pages and path in pages else options
        try:
            result = convert(path, output, file_options, progress)
        except Cancelled:
            interrupted = True
            events.put(("file", path, "Cancelled"))
            break
        except Exception as error:
            events.put(("file", path, f"Conversion failed: {error}"))
            failures += 1
            continue
        saved += 1
        events.put(("saved", path, result.output_path))
        events.put(("file", path, f"Saved to {result.output_path}"))
        for warning in result.warnings:
            events.put(("log", f"{path.name}: {warning}"))
        if drive is not None:
            if cancel.is_set():
                interrupted = True
                events.put(("file", path, "Saved locally. Copy cancelled."))
                break
            try:
                destination = copy_to_kobo(result.output_path, drive)
            except Exception as error:
                events.put(("file", path, f"Saved locally. Copy failed: {error}"))
                failures += 1
                continue
            copied += 1
            events.put(("file", path, f"Copied to {destination}"))
    events.put(("finished", saved, copied, failures, interrupted))


def _image(pixmap):
    from PIL import Image

    return Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)


def render_thumbnail(page, width, evidence=None):
    """A page picture `width` pixels wide (rendered at twice that for sharp scaling).

    Refuses pages with oversized embedded images, as the converter does.
    """
    import pymupdf

    from .extract import PageEvidence

    (evidence or PageEvidence(page)).check_decode_sizes()
    scale = 2 * width / max(page.rect.width, 1)
    return _image(page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False))


def page_kind(page, evidence=None):
    """What Auto layout will do with the page, for the tag under its thumbnail."""
    from .extract import PageEvidence, classify_page

    evidence = evidence or PageEvidence(page)
    try:
        # The table search inside classify_page can take many seconds on dense drawings,
        # and such pages always stay pictures.
        if sum(len(path["items"]) for path in evidence.drawings) > FAST_PICTURE_ITEMS:
            return KINDS["image"]
        return KINDS[classify_page(page, "auto", evidence=evidence)]
    except Exception:
        return "Unknown"


def eink(image):
    """Show a rendered book page as grey ink on e-paper."""
    from PIL import ImageOps

    return ImageOps.colorize(image.convert("L"), black=INK, white=PAPER)


class MediaWorker:
    """One background thread for every MuPDF job.

    Jobs: ("cover", path), ("thumbs", path, first, count, token),
    ("preview", book, index, token) and ("convert", run_batch arguments...).
    Thumbnail jobs run step by step, also between pages of a running conversion.
    """

    def __init__(self, events):
        self.events = events
        self.jobs = Queue()
        self.thumbs = None
        self.books = {}
        self.stopped = False
        self.thread = Thread(target=self._run, daemon=True, name="pdf2epub-media")
        self.thread.start()

    def submit(self, kind, *args):
        self.jobs.put((kind, args))

    def stop(self):
        self.jobs.put(None)

    def _run(self):
        while not self.stopped:
            try:
                job = self.jobs.get(timeout=0.02) if self.thumbs else self.jobs.get()
            except Empty:
                self._step(4)
                continue
            if job is None:
                break
            self._handle(*job)
        self.thumbs = None
        for book in self.books.values():
            book.close()
        self.books.clear()

    def _handle(self, kind, args):
        try:
            if kind == "convert":
                run_batch(*args, idle=self._idle)
            elif kind == "thumbs":
                self.thumbs = self._thumbnails(*args)
            elif kind == "cover":
                self._cover(*args)
            elif kind == "preview":
                self._preview(*args)
        except Exception as error:
            self.events.put(("log", f"{kind.capitalize()} failed ({type(error).__name__})."))

    def _idle(self):
        """Run quick jobs that arrived while a conversion is running."""
        waiting = []
        while True:
            try:
                job = self.jobs.get_nowait()
            except Empty:
                break
            if job is None:
                self.stopped = True
            elif job[0] == "convert":
                waiting.append(job)
            else:
                self._handle(*job)
        for job in waiting:
            self.jobs.put(job)
        self._step(2)

    def _step(self, count):
        for _ in range(count):
            if self.thumbs is None:
                return
            try:
                next(self.thumbs)
            except StopIteration:
                self.thumbs = None
            except Exception as error:
                self.thumbs = None
                self.events.put(("log", f"Thumbnails failed ({type(error).__name__})."))

    def _cover(self, path):
        import pymupdf

        try:
            with pymupdf.open(path) as document:
                total = document.page_count
                image = render_thumbnail(document[0], CARD_THUMB_WIDTH) if total else None
        except Exception as error:
            self.events.put(("cover", path, None, 0, type(error).__name__))
            return
        self.events.put(("cover", path, image, total, None))

    def _thumbnails(self, path, first, count, token):
        import pymupdf

        try:
            document = pymupdf.open(path)
        except Exception as error:
            self.events.put(("thumb-error", token, path, type(error).__name__))
            return
        with document:
            last = min(first + count, document.page_count)
            # Pictures first (fast), then the layout tags (slower).
            for index in range(first, last):
                yield
                try:
                    image = render_thumbnail(document[index], THUMB_WIDTH)
                except Exception:
                    image = None
                self.events.put(("thumb", token, path, index, image))
            for index in range(first, last):
                yield
                try:
                    kind = page_kind(document[index])
                except Exception:
                    kind = "Unknown"
                self.events.put(("kind", token, path, index, kind))

    def _preview(self, book, index, token):
        # The Kobo reads CSS that MuPDF does not know; keep MuPDF's notes off the console.
        import pymupdf

        display = pymupdf.TOOLS.mupdf_display_errors()
        pymupdf.TOOLS.mupdf_display_errors(False)
        try:
            self._render_preview(book, index, token)
        finally:
            pymupdf.TOOLS.mupdf_display_errors(display)

    def _render_preview(self, book, index, token):
        import pymupdf

        document = self.books.get(book)
        if document is None:
            for old in self.books.values():
                old.close()
            self.books.clear()
            document = pymupdf.open(book)
            document.layout(width=KOBO_PAGE[0], height=KOBO_PAGE[1], fontsize=KOBO_FONT_SIZE)
            self.books[book] = document
        count = document.page_count
        index = max(0, min(index, count - 1))
        scale = 2 * PREVIEW_WIDTH / KOBO_PAGE[0]
        image = eink(_image(document[index].get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)))
        self.events.put(("preview", token, book, index, count, image))


@dataclass
class FileEntry:
    path: Path
    card: ctk.CTkFrame
    thumb: ctk.CTkLabel
    status_label: ctk.CTkLabel
    status: str = "Ready"
    total: int = 0
    excluded: set = field(default_factory=set)
    result: Path | None = None
    image: ctk.CTkImage | None = None

    def selected_pages(self):
        if not self.excluded:
            return None
        return [n for n in range(1, self.total + 1) if n not in self.excluded]


class App:
    def __init__(self, root):
        self.root = root
        root.title("PDF to EPUB")
        root.geometry("1320x820")
        root.minsize(1100, 680)
        self.files = {}
        self.selected = None
        self.drives = []
        self.output = tk.StringVar(root, str(default_output_dir()))
        self.layout = tk.StringVar(root, "Auto")
        self.direction = tk.StringVar(root, "Auto")
        self.ocr = tk.BooleanVar(root, True)
        self.language = tk.StringVar(root, "heb+eng")
        self.language_vars = {}
        self.color = tk.BooleanVar(root, False)
        self.kepub = tk.BooleanVar(root, False)
        self.copy = tk.BooleanVar(root, False)
        self.drive_choice = tk.StringVar(root, NO_KOBO)
        self.availability = tk.StringVar(root)
        self.summary = tk.StringVar(root, "Add PDF files to start.")
        self.page_info = tk.StringVar(root)
        self.preview_info = tk.StringVar(root)
        self.events = Queue()
        self.cancel = Event()
        self.running = False
        self.closing = False
        self.batch_output = None
        self.controls = []
        self.tiles = {}
        self.block_first = 0
        self.thumb_token = 0
        self.preview_token = 0
        self.preview_index = 0
        self.preview_count = 0
        self.preview_image = None
        self.worker = MediaWorker(self.events)

        root.columnconfigure(1, weight=1)
        root.rowconfigure(1, weight=1)
        self._header()
        self._sidebar()
        self._center()
        self._settings()
        self._footer()
        self.language.trace_add("write", self.check_ocr)
        self._show_pages_placeholder("Add a PDF to see its pages.")
        self._show_preview_placeholder("Convert a PDF to see how it will look on a six-inch reader.")
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.bind("<Destroy>", self._destroyed, add="+")
        # Look for Tesseract and Kobo drives once the window is up, not before its first draw.
        # A timer, not after_idle: Tk draws the window in idle callbacks that run before timers.
        self.startup_id = root.after(STARTUP_DELAY_MS, self._after_first_draw)
        self.after_id = root.after(40, self.poll)

    # Layout -----------------------------------------------------------------

    def _header(self):
        bar = ctk.CTkFrame(self.root, corner_radius=0, fg_color=SURFACE, height=64)
        bar.grid(row=0, column=0, columnspan=3, sticky="ew")
        bar.columnconfigure(1, weight=1)
        ctk.CTkLabel(bar, text="PDF → EPUB", font=ctk.CTkFont(size=22, weight="bold")
                     ).grid(row=0, column=0, padx=(24, 12), pady=14, sticky="w")
        ctk.CTkLabel(bar, text="Turn PDF files into EPUB books for any e-reader, Hebrew included",
                     text_color=MUTED).grid(row=0, column=1, sticky="w")
        theme = ctk.CTkSegmentedButton(bar, values=list(APPEARANCE), command=self.set_appearance)
        theme.set("System")
        theme.grid(row=0, column=2, padx=24)

    def _sidebar(self):
        side = ctk.CTkFrame(self.root, width=290, corner_radius=0, fg_color="transparent")
        side.grid(row=1, column=0, sticky="nsw", padx=(16, 8), pady=12)
        side.rowconfigure(1, weight=1)
        ctk.CTkLabel(side, text="Books", font=ctk.CTkFont(size=16, weight="bold")
                     ).grid(row=0, column=0, sticky="w", pady=(0, 6))
        self.listing = ctk.CTkScrollableFrame(side, width=262, fg_color=SURFACE, corner_radius=12)
        self.listing.grid(row=1, column=0, sticky="nsew")
        self.listing.columnconfigure(0, weight=1)
        self.empty_list = ctk.CTkLabel(self.listing, text="No PDFs yet", text_color=MUTED)
        self.empty_list.grid(row=0, column=0, pady=30)
        actions = ctk.CTkFrame(side, fg_color="transparent")
        actions.grid(row=2, column=0, sticky="ew", pady=(8, 0))
        actions.columnconfigure((0, 1), weight=1)
        for index, (label, command, primary) in enumerate([
                ("+ Add PDFs", self.add_pdfs, True), ("+ Add folder", self.add_folder, True),
                ("Remove", self.remove, False), ("Clear all", self.clear, False)]):
            button = ctk.CTkButton(actions, text=label, command=command, height=32,
                                   **({} if primary else {"fg_color": "transparent", "border_width": 1,
                                                          "border_color": BORDER,
                                                          "text_color": ("#111827", "#e5e7eb")}))
            button.grid(row=index // 2, column=index % 2, sticky="ew", padx=3, pady=3)
            self._control(button)

    def _center(self):
        self.tabs = ctk.CTkTabview(self.root, corner_radius=12, command=self._tab_changed)
        self.tabs.grid(row=1, column=1, sticky="nsew", padx=8, pady=(4, 12))
        pages = self.tabs.add("Pages")
        preview = self.tabs.add("Reader preview")
        activity = self.tabs.add("Activity")

        pages.columnconfigure(0, weight=1)
        pages.rowconfigure(1, weight=1)
        tools = ctk.CTkFrame(pages, fg_color="transparent")
        tools.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        tools.columnconfigure(2, weight=1)
        self.block_prev = ctk.CTkButton(tools, text="‹", width=34, command=lambda: self.move_block(-1))
        self.block_prev.grid(row=0, column=0, padx=(0, 4))
        self.block_next = ctk.CTkButton(tools, text="›", width=34, command=lambda: self.move_block(1))
        self.block_next.grid(row=0, column=1)
        ctk.CTkLabel(tools, textvariable=self.page_info, text_color=MUTED
                     ).grid(row=0, column=2, sticky="w", padx=12)
        for column, (label, include) in enumerate([("Select all", True), ("Select none", False)], 3):
            button = ctk.CTkButton(tools, text=label, width=96, fg_color="transparent", border_width=1,
                                   border_color=BORDER, text_color=("#111827", "#e5e7eb"),
                                   command=lambda include=include: self.select_all(include))
            button.grid(row=0, column=column, padx=3)
            self._control(button)
        self.grid_frame = ctk.CTkScrollableFrame(pages, fg_color="transparent")
        self.grid_frame.grid(row=1, column=0, sticky="nsew")
        for column in range(COLUMNS):
            self.grid_frame.columnconfigure(column, weight=1)

        preview.columnconfigure(0, weight=1)
        preview.rowconfigure(0, weight=1)
        stage = ctk.CTkFrame(preview, fg_color="transparent")
        stage.grid(row=0, column=0, sticky="nsew")
        stage.columnconfigure(0, weight=1)
        stage.rowconfigure(0, weight=1)
        self.device = ctk.CTkFrame(stage, corner_radius=26, fg_color=("#2b2b2b", "#111111"),
                                   border_width=2, border_color=("#444444", "#333333"))
        self.device.grid(row=0, column=0, pady=4)
        self.screen = ctk.CTkLabel(self.device, text="", fg_color=PAPER, corner_radius=4,
                                   width=PREVIEW_WIDTH, height=round(PREVIEW_WIDTH * KOBO_PAGE[1] / KOBO_PAGE[0]),
                                   text_color="#555555", wraplength=PREVIEW_WIDTH - 40)
        self.screen.grid(row=0, column=0, padx=22, pady=(26, 10))
        ctk.CTkLabel(self.device, text="6-inch reader", text_color="#8a8a8a", font=ctk.CTkFont(size=12, weight="bold")
                     ).grid(row=1, column=0, pady=(0, 10))
        nav = ctk.CTkFrame(preview, fg_color="transparent")
        nav.grid(row=1, column=0, pady=(6, 0))
        self.preview_prev = ctk.CTkButton(nav, text="‹  Previous", width=110,
                                          command=lambda: self.turn_page(-1))
        self.preview_prev.grid(row=0, column=0, padx=6)
        ctk.CTkLabel(nav, textvariable=self.preview_info, width=150).grid(row=0, column=1)
        self.preview_next = ctk.CTkButton(nav, text="Next  ›", width=110,
                                          command=lambda: self.turn_page(1))
        self.preview_next.grid(row=0, column=2, padx=6)
        ctk.CTkLabel(preview, text="Six-inch reader preview. On the device you can still change the "
                     "font and its size.", text_color=MUTED).grid(row=2, column=0, pady=(6, 0))

        activity.columnconfigure(0, weight=1)
        activity.rowconfigure(0, weight=1)
        self.log = ctk.CTkTextbox(activity, wrap="word", corner_radius=10)
        self.log.grid(row=0, column=0, sticky="nsew")
        self.log.configure(state="disabled")

    def _section(self, parent, row, title):
        ctk.CTkLabel(parent, text=title, font=ctk.CTkFont(size=13, weight="bold")
                     ).grid(row=row, column=0, columnspan=2, sticky="w", pady=(14, 4))

    def _settings(self):
        panel = ctk.CTkScrollableFrame(self.root, width=290, corner_radius=12, fg_color=SURFACE,
                                       label_text="Settings", label_font=ctk.CTkFont(size=16, weight="bold"),
                                       label_fg_color="transparent", label_anchor="w")
        panel.grid(row=1, column=2, sticky="nse", padx=(8, 16), pady=12)
        panel.columnconfigure(0, weight=1)

        self._section(panel, 0, "Save books to")
        self._control(ctk.CTkEntry(panel, textvariable=self.output)).grid(row=1, column=0, sticky="ew")
        self._control(ctk.CTkButton(panel, text="Browse", width=72, command=self.pick_output)
                      ).grid(row=1, column=1, padx=(6, 0))

        self._section(panel, 2, "Layout")
        self._control(ctk.CTkSegmentedButton(panel, values=list(LAYOUT), variable=self.layout)
                      ).grid(row=3, column=0, columnspan=2, sticky="ew")
        ctk.CTkLabel(panel, text="Auto: text pages flow, picture pages stay as pictures.",
                     text_color=MUTED, wraplength=250, justify="left", font=ctk.CTkFont(size=11)
                     ).grid(row=4, column=0, columnspan=2, sticky="w")

        self._section(panel, 5, "Text direction")
        self._control(ctk.CTkSegmentedButton(panel, values=list(DIRECTION), variable=self.direction)
                      ).grid(row=6, column=0, columnspan=2, sticky="ew")

        self._section(panel, 7, "Scanned pages")
        self._control(ctk.CTkSwitch(panel, text="Read scanned pages (OCR)", variable=self.ocr,
                                    onvalue=True, offvalue=False)).grid(row=8, column=0, columnspan=2, sticky="w")
        ctk.CTkLabel(panel, text="Languages in the book", text_color=MUTED
                     ).grid(row=9, column=0, columnspan=2, sticky="w", pady=(6, 0))
        box = ctk.CTkFrame(panel, fg_color="transparent")
        box.grid(row=10, column=0, columnspan=2, sticky="ew")
        box.columnconfigure((0, 1), weight=1)
        chosen = set(self.language.get().split("+"))
        for index, code in enumerate(installed_languages() or ["heb", "eng"]):
            var = tk.BooleanVar(self.root, code in chosen)
            self.language_vars[code] = var
            self._control(ctk.CTkCheckBox(
                box, text=language_name(code), variable=var, onvalue=True, offvalue=False,
                checkbox_width=18, checkbox_height=18, font=ctk.CTkFont(size=12),
                command=self.languages_changed)).grid(row=index // 2, column=index % 2, sticky="w", pady=2)
        ctk.CTkLabel(panel, text="Tick only the languages the book uses. Each extra language makes "
                     "reading slower.",
                     text_color=MUTED, wraplength=250, justify="left", font=ctk.CTkFont(size=11)
                     ).grid(row=11, column=0, columnspan=2, sticky="w", pady=(4, 0))
        ctk.CTkLabel(panel, textvariable=self.availability, text_color=MUTED, wraplength=250, justify="left",
                     font=ctk.CTkFont(size=11)).grid(row=12, column=0, columnspan=2, sticky="w")

        self._section(panel, 13, "Pictures")
        self._control(ctk.CTkSwitch(panel, text="Keep colors", variable=self.color, onvalue=True,
                                    offvalue=False)).grid(row=14, column=0, columnspan=2, sticky="w")

        self._section(panel, 15, "Book format")
        self._control(ctk.CTkSwitch(panel, text="Kobo format (.kepub.epub)", variable=self.kepub,
                                    onvalue=True, offvalue=False)).grid(row=16, column=0, columnspan=2, sticky="w")

        self._section(panel, 17, "Kobo")
        self._control(ctk.CTkSwitch(panel, text="Copy to Kobo when done", variable=self.copy, onvalue=True,
                                    offvalue=False)).grid(row=18, column=0, columnspan=2, sticky="w")
        self.drive_box = self._control(ctk.CTkOptionMenu(panel, variable=self.drive_choice, values=[NO_KOBO],
                                                         dynamic_resizing=False))
        self.drive_box.grid(row=19, column=0, sticky="ew", pady=(6, 0))
        self._control(ctk.CTkButton(panel, text="Refresh", width=72, command=self.refresh_drives)
                      ).grid(row=19, column=1, padx=(6, 0), pady=(6, 0))

    def _footer(self):
        bar = ctk.CTkFrame(self.root, corner_radius=0, fg_color=SURFACE)
        bar.grid(row=2, column=0, columnspan=3, sticky="ew")
        bar.columnconfigure(1, weight=1)
        self.start_button = self._control(ctk.CTkButton(
            bar, text="Convert", width=160, height=42, corner_radius=21, fg_color=ACCENT,
            hover_color=ACCENT_HOVER, font=ctk.CTkFont(size=15, weight="bold"), command=self.start))
        self.start_button.grid(row=0, column=0, rowspan=2, padx=(24, 16), pady=14)
        self.bar = ctk.CTkProgressBar(bar, height=10, corner_radius=5, progress_color=ACCENT)
        self.bar.set(0)
        self.bar.grid(row=0, column=1, sticky="ew", pady=(18, 2))
        ctk.CTkLabel(bar, textvariable=self.summary, text_color=MUTED, anchor="w"
                     ).grid(row=1, column=1, sticky="ew", pady=(0, 12))
        self.cancel_button = ctk.CTkButton(bar, text="Cancel", width=100, state="disabled",
                                           fg_color="transparent", border_width=1, border_color=BORDER,
                                           text_color=("#111827", "#e5e7eb"), command=self.request_cancel)
        self.cancel_button.grid(row=0, column=2, rowspan=2, padx=8)
        self.open_button = ctk.CTkButton(bar, text="Open folder", width=120, state="disabled",
                                         command=self.open_output)
        self.open_button.grid(row=0, column=3, rowspan=2, padx=(0, 24))

    def _control(self, widget):
        self.controls.append(widget)
        return widget

    def _set_controls(self, enabled):
        for widget in self.controls:
            widget.configure(state="normal" if enabled else "disabled")
        for tile in self.tiles.values():
            tile["check"].configure(state="normal" if enabled else "disabled")

    def set_appearance(self, choice):
        ctk.set_appearance_mode(APPEARANCE[choice])

    # Log and status ---------------------------------------------------------

    def write_log(self, message):
        self.log.configure(state="normal")
        self.log.insert("end", message + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def log_text(self):
        return self.log.get("1.0", "end")

    def set_status(self, path, status):
        entry = self.files.get(path)
        if entry is None:
            return
        entry.status = status
        short = status if len(status) <= 34 else status[:31] + "…"
        color = {"Ready": MUTED, "Waiting": MUTED, "Converting": ACCENT}.get(status)
        if color is None:
            bad = any(word in status.lower() for word in ("failed", "cannot", "cancelled", "skipped"))
            color = ("#b91c1c", "#f87171") if bad else ("#15803d", "#4ade80")
        entry.status_label.configure(text=short, text_color=color)

    # Files ------------------------------------------------------------------

    def _add(self, paths):
        for path in map(Path, paths):
            if path in self.files:
                continue
            card = ctk.CTkFrame(self.listing, corner_radius=10, fg_color=CARD, border_width=1,
                                border_color=BORDER)
            card.grid(row=len(self.files) + 1, column=0, sticky="ew", padx=4, pady=4)
            card.columnconfigure(1, weight=1)
            thumb = ctk.CTkLabel(card, text="PDF", width=CARD_THUMB_WIDTH, height=52, fg_color=SURFACE,
                                 corner_radius=4, text_color=MUTED)
            thumb.grid(row=0, column=0, rowspan=2, padx=8, pady=8)
            name = ctk.CTkLabel(card, text=path.stem if len(path.stem) <= 26 else path.stem[:24] + "…",
                                anchor="w", font=ctk.CTkFont(weight="bold"))
            name.grid(row=0, column=1, sticky="ew", padx=(0, 8), pady=(8, 0))
            status = ctk.CTkLabel(card, text="Ready", anchor="w", text_color=MUTED, font=ctk.CTkFont(size=11))
            status.grid(row=1, column=1, sticky="ew", padx=(0, 8), pady=(0, 8))
            self.files[path] = FileEntry(path, card, thumb, status)
            for widget in (card, thumb, name, status):
                widget.bind("<Button-1>", lambda _event, path=path: self.select_file(path))
            self.worker.submit("cover", path)
        self.empty_list.grid_remove() if self.files else self.empty_list.grid()
        if self.selected is None and self.files:
            self.select_file(next(iter(self.files)))

    def add_pdfs(self):
        self._add(filedialog.askopenfilenames(parent=self.root, filetypes=[("PDF files", "*.pdf")]))

    def add_folder(self):
        folder = filedialog.askdirectory(parent=self.root)
        if folder:
            try:
                paths = folder_pdfs(Path(folder))
                self._add(paths)
                if not paths:
                    self.write_log(f"No PDFs in {folder}")
            except OSError as error:
                self.write_log(str(error))

    def _regrid(self):
        for row, entry in enumerate(self.files.values(), 1):
            entry.card.grid(row=row)
        self.empty_list.grid_remove() if self.files else self.empty_list.grid()

    def remove(self):
        if self.selected is None:
            return
        self.files.pop(self.selected).card.destroy()
        self.selected = None
        self._regrid()
        if self.files:
            self.select_file(next(iter(self.files)))
        else:
            self._show_pages_placeholder("Add a PDF to see its pages.")
            self._show_preview_placeholder("Convert a PDF to see how it will look on a six-inch reader.")

    def clear(self):
        for entry in self.files.values():
            entry.card.destroy()
        self.files.clear()
        self.selected = None
        self._regrid()
        self._show_pages_placeholder("Add a PDF to see its pages.")
        self._show_preview_placeholder("Convert a PDF to see how it will look on a six-inch reader.")

    def select_file(self, path):
        if path not in self.files:
            return
        for other, entry in self.files.items():
            entry.card.configure(fg_color=CARD_SELECTED if other == path else CARD)
        changed = path != self.selected
        self.selected = path
        if changed:
            self.block_first = 0
            self.load_pages()
            self.preview_index = 0
        self.load_preview()

    # Page thumbnails --------------------------------------------------------

    def _clear_grid(self):
        for child in self.grid_frame.winfo_children():
            child.destroy()
        self.tiles = {}

    def _show_pages_placeholder(self, text):
        self._clear_grid()
        ctk.CTkLabel(self.grid_frame, text=text, text_color=MUTED).grid(row=0, column=0, columnspan=COLUMNS,
                                                                       pady=60)
        self.page_info.set("")
        self.block_prev.configure(state="disabled")
        self.block_next.configure(state="disabled")

    def load_pages(self):
        entry = self.files.get(self.selected)
        if entry is None:
            return
        self.thumb_token += 1
        self._clear_grid()
        if entry.total:
            last = min(self.block_first + PAGE_BLOCK, entry.total)
            for index in range(self.block_first, last):
                self._tile(entry, index)
        self._update_page_info()
        self.worker.submit("thumbs", entry.path, self.block_first, PAGE_BLOCK, self.thumb_token)

    def _tile(self, entry, index):
        number = index + 1
        offset = index - self.block_first
        tile = ctk.CTkFrame(self.grid_frame, corner_radius=10, fg_color=CARD, border_width=2,
                            border_color=BORDER)
        tile.grid(row=offset // COLUMNS, column=offset % COLUMNS, padx=6, pady=6, sticky="n")
        picture = ctk.CTkLabel(tile, text="…", width=THUMB_WIDTH, height=round(THUMB_WIDTH * 1.3),
                               fg_color=SURFACE, corner_radius=6, text_color=MUTED)
        picture.grid(row=0, column=0, columnspan=2, padx=8, pady=(8, 4))
        include = tk.BooleanVar(self.root, number not in entry.excluded)
        check = ctk.CTkCheckBox(tile, text=str(number), width=48, variable=include, onvalue=True, offvalue=False,
                                checkbox_width=18, checkbox_height=18,
                                command=lambda: self.toggle_page(number))
        check.grid(row=1, column=0, sticky="w", padx=(8, 2), pady=(0, 8))
        badge = ctk.CTkLabel(tile, text="", corner_radius=8, height=20, font=ctk.CTkFont(size=10))
        badge.grid(row=1, column=1, sticky="e", padx=(2, 8), pady=(0, 8))
        picture.bind("<Button-1>", lambda _event: self.toggle_page(number, flip=True))
        if self.running:
            check.configure(state="disabled")
        self.tiles[index] = {"frame": tile, "picture": picture, "check": check, "var": include,
                             "badge": badge, "image": None}
        self._paint_tile(index)

    def _paint_tile(self, index):
        tile = self.tiles[index]
        on = tile["var"].get()
        tile["frame"].configure(border_color=ACCENT if on else BORDER)

    def toggle_page(self, number, flip=False):
        entry = self.files.get(self.selected)
        tile = self.tiles.get(number - 1)
        if entry is None or tile is None or self.running:
            return
        if flip:
            tile["var"].set(not tile["var"].get())
        if tile["var"].get():
            entry.excluded.discard(number)
        else:
            entry.excluded.add(number)
        self._paint_tile(number - 1)
        self._update_page_info()

    def select_all(self, include):
        entry = self.files.get(self.selected)
        if entry is None or not entry.total:
            return
        entry.excluded = set() if include else set(range(1, entry.total + 1))
        for index, tile in self.tiles.items():
            tile["var"].set(include)
            self._paint_tile(index)
        self._update_page_info()

    def move_block(self, step):
        entry = self.files.get(self.selected)
        if entry is None or not entry.total:
            return
        first = self.block_first + step * PAGE_BLOCK
        if 0 <= first < entry.total:
            self.block_first = first
            self.load_pages()

    def _update_page_info(self):
        entry = self.files.get(self.selected)
        if entry is None or not entry.total:
            self.page_info.set("Reading pages…" if entry else "")
            self.block_prev.configure(state="disabled")
            self.block_next.configure(state="disabled")
            return
        last = min(self.block_first + PAGE_BLOCK, entry.total)
        chosen = entry.total - len(entry.excluded)
        self.page_info.set(f"Pages {self.block_first + 1}–{last} of {entry.total}   ·   "
                           f"{chosen} selected to convert")
        self.block_prev.configure(state="normal" if self.block_first > 0 else "disabled")
        self.block_next.configure(state="normal" if last < entry.total else "disabled")

    def _show_thumb(self, path, index, image):
        if path != self.selected:
            return
        entry = self.files[path]
        if index not in self.tiles:
            if not entry.total:
                return
            self._tile(entry, index)
        tile = self.tiles[index]
        if image is not None:
            size = (THUMB_WIDTH, round(THUMB_WIDTH * image.height / max(image.width, 1)))
            tile["image"] = ctk.CTkImage(light_image=image, dark_image=image, size=size)
            tile["picture"].configure(image=tile["image"], text="", fg_color="transparent",
                                      height=size[1])
        else:
            tile["picture"].configure(text="Cannot show page")

    # Reader preview -----------------------------------------------------------

    def _show_preview_placeholder(self, text):
        self.preview_image = None
        self.preview_count = 0
        self.screen.configure(image=None, text=text)
        self.preview_info.set("")
        self.preview_prev.configure(state="disabled")
        self.preview_next.configure(state="disabled")

    def load_preview(self):
        entry = self.files.get(self.selected)
        if entry is None or entry.result is None:
            self._show_preview_placeholder("Convert this PDF to see how it will look on a six-inch reader.")
            return
        self.preview_token += 1
        self.preview_info.set("Preparing preview…")
        self.worker.submit("preview", entry.result, self.preview_index, self.preview_token)

    def turn_page(self, step):
        if self.preview_count:
            index = self.preview_index + step
            if 0 <= index < self.preview_count:
                self.preview_index = index
                self.load_preview()

    def _show_preview(self, book, index, count, image):
        entry = self.files.get(self.selected)
        if entry is None or entry.result != book:
            return
        self.preview_index, self.preview_count = index, count
        size = (PREVIEW_WIDTH, round(PREVIEW_WIDTH * image.height / max(image.width, 1)))
        self.preview_image = ctk.CTkImage(light_image=image, dark_image=image, size=size)
        self.screen.configure(image=self.preview_image, text="")
        self.preview_info.set(f"Page {index + 1} of {count}")
        self.preview_prev.configure(state="normal" if index > 0 else "disabled")
        self.preview_next.configure(state="normal" if index + 1 < count else "disabled")

    def _tab_changed(self):
        if self.tabs.get() == "Reader preview" and self.preview_image is None:
            self.load_preview()

    # Settings ---------------------------------------------------------------

    def pick_output(self):
        folder = filedialog.askdirectory(parent=self.root, title="Choose output folder")
        if folder:
            self.output.set(folder)

    def languages_changed(self):
        self.language.set("+".join(code for code, var in self.language_vars.items() if var.get()))

    def check_ocr(self, *_):
        chosen = set(self.language.get().split("+"))
        for code, var in self.language_vars.items():
            if var.get() != (code in chosen):
                var.set(code in chosen)
        if not self.language.get():
            self.availability.set("Tick at least one language.")
            return
        engine, data = find_tesseract(self.language.get())
        self.availability.set("Engine {}. Language data {}.".format(
            "available" if engine else "missing", "available" if data else "missing"))

    def selected_drive(self):
        labels = [drive_label(path) for path in self.drives]
        choice = self.drive_choice.get()
        return self.drives[labels.index(choice)] if choice in labels else None

    def refresh_drives(self):
        previous = self.selected_drive()
        self.drives = find_kobo_drives()
        labels = [drive_label(path) for path in self.drives]
        self.drive_box.configure(values=labels or [NO_KOBO])
        if previous in self.drives:
            self.drive_choice.set(labels[self.drives.index(previous)])
        elif self.drives and self.copy.get():
            self.drive_choice.set("")
        else:
            self.drive_choice.set(labels[0] if labels else NO_KOBO)

    def options(self):
        from .convert import ConvertOptions

        return ConvertOptions(mode=LAYOUT[self.layout.get()], direction=DIRECTION[self.direction.get()],
                              ocr="auto" if self.ocr.get() else "off", ocr_lang=self.language.get(),
                              grayscale=not self.color.get(), kepub=self.kepub.get())

    # Conversion -------------------------------------------------------------

    def start(self):
        if self.running:
            return
        try:
            if not self.files:
                raise ValueError("Add at least one PDF.")
            if not self.output.get().strip():
                raise ValueError("Choose an output folder.")
            if self.ocr.get() and not self.language.get():
                raise ValueError("Tick at least one language under Scanned pages, or turn off OCR.")
            output = Path(self.output.get()).absolute()
            pages = {}
            for path, entry in self.files.items():
                chosen = entry.selected_pages()
                if chosen is not None:
                    if not chosen:
                        raise ValueError(f"Select at least one page of {path.name}.")
                    pages[path] = chosen
            drive = None
            if self.copy.get():
                if self.selected_drive() is None:
                    raise ValueError("Connect a Kobo, click Refresh and select its drive.")
                drive = validate_drive(self.selected_drive())
            args = (tuple(self.files), output, self.options(), drive, self.events, self.cancel, pages)
        except (OSError, ValueError) as error:
            self.write_log(str(error))
            self.summary.set(str(error))
            return
        self.batch_output = output
        self.running = True
        self.cancel.clear()
        self._set_controls(False)
        self.open_button.configure(state="disabled")
        self.cancel_button.configure(state="normal")
        self.summary.set("Converting…")
        self.bar.set(0)
        for path in self.files:
            self.set_status(path, "Waiting")
        self.worker.submit("convert", *args)

    def request_cancel(self):
        self.cancel.set()
        self.summary.set("Cancelling…")
        self.cancel_button.configure(state="disabled")

    def poll(self):
        self.after_id = None
        while True:
            try:
                kind, *values = self.events.get_nowait()
            except Empty:
                break
            if self._event(kind, values):
                return
        try:
            self.after_id = self.root.after(40, self.poll)
        except tk.TclError:
            pass

    def _event(self, kind, values):
        """Apply one worker event. Returns True when the window was closed."""
        if kind == "page":
            done, total, message = values
            self.bar.set(done / total if total else 0)
            self.summary.set(message)
        elif kind == "file":
            path, status = values
            self.set_status(path, status)
            if status == "Converting":
                self.bar.set(0)
            self.write_log(f"{path.name}: {status}")
        elif kind == "saved":
            path, book = values
            if path in self.files:
                self.files[path].result = book
                if path == self.selected:
                    self.preview_index = 0
                    self.load_preview()
        elif kind == "log":
            self.write_log(values[0])
        elif kind == "cover":
            path, image, total, error = values
            entry = self.files.get(path)
            if entry is not None:
                entry.total = total
                if image is not None:
                    entry.image = ctk.CTkImage(light_image=image, dark_image=image,
                                               size=(CARD_THUMB_WIDTH, round(CARD_THUMB_WIDTH * image.height
                                                                             / max(image.width, 1))))
                    entry.thumb.configure(image=entry.image, text="", fg_color="transparent")
                if error:
                    self.set_status(path, f"Cannot open ({error})")
                elif entry.status == "Ready":
                    entry.status_label.configure(text=f"{total} page{'s' if total != 1 else ''} · Ready")
                if path == self.selected:
                    self._update_page_info()
        elif kind == "thumb":
            token, path, index, image = values
            if token == self.thumb_token:
                self._show_thumb(path, index, image)
        elif kind == "kind":
            token, path, index, name = values
            if token == self.thumb_token and path == self.selected and index in self.tiles:
                self.tiles[index]["badge"].configure(text=f"  {name}  ", fg_color=BADGE.get(name, BADGE["Unknown"]))
        elif kind == "thumb-error":
            token, path, error = values
            if token == self.thumb_token and path == self.selected:
                self._show_pages_placeholder(f"Cannot show the pages of this PDF ({error}).")
        elif kind == "preview":
            token, book, index, count, image = values
            if token == self.preview_token:
                self._show_preview(book, index, count, image)
        elif kind == "finished":
            saved, copied, failures, cancelled = values
            label = "Cancelled" if cancelled else "Finished"
            self.summary.set(f"{label}. Saved locally: {saved}. Copied: {copied}. Failures: {failures}.")
            self.write_log(self.summary.get())
            for path, entry in self.files.items():
                if cancelled and entry.status == "Waiting":
                    self.set_status(path, "Skipped")
            self._set_controls(True)
            self.cancel_button.configure(state="disabled")
            if self.batch_output.is_dir():
                self.open_button.configure(state="normal")
            self.bar.set(1 if saved and not cancelled else self.bar.get())
            self.running = False
            entry = self.files.get(self.selected)
            if entry is not None and entry.result is not None and not cancelled:
                self.tabs.set("Reader preview")
            if self.closing:
                self.root.destroy()
                return True
        return False

    def open_output(self):
        try:
            if not self.batch_output.is_dir():
                raise OSError(f"Output folder unavailable: {self.batch_output}")
            os.startfile(str(self.batch_output))
        except OSError as error:
            self.write_log(str(error))

    def _destroyed(self, event):
        if event.widget is self.root:
            self.shutdown()

    def _after_first_draw(self):
        """Run the start-up checks on the UI thread once the window has been drawn."""
        self.startup_id = None
        try:
            if not self.root.winfo_exists():
                return
            self.check_ocr()
            self.refresh_drives()
        except tk.TclError:
            pass  # The window closed before the checks ran.

    def shutdown(self):
        if self.startup_id is not None:
            try:
                self.root.after_cancel(self.startup_id)
            except tk.TclError:
                pass
            self.startup_id = None
        if self.after_id is not None:
            try:
                self.root.after_cancel(self.after_id)
            except tk.TclError:
                pass
            self.after_id = None
        self.worker.stop()

    def close(self):
        if self.running:
            self.closing = True
            self.request_cancel()
        else:
            self.root.destroy()


def launch():
    ctk.set_appearance_mode("system")
    ctk.set_default_color_theme("blue")
    root = ctk.CTk()
    App(root)
    root.mainloop()
