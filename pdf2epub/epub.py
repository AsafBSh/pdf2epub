"""Write EPUB 3 packages with optional Kobo reading spans and a legacy NCX."""
from copy import copy
from datetime import datetime, timezone
from io import BytesIO
from os import PathLike
from pathlib import Path
import re
from typing import BinaryIO
import unicodedata
from uuid import uuid4
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from PIL import Image as PillowImage, UnidentifiedImageError

from .model import (
    Book, Heading, Image, PageBreak, PageImage, Paragraph, Table,
    book_direction, paragraph_direction,
)

MAX_XHTML = 150 * 1024
XHTML = "http://www.w3.org/1999/xhtml"
OPS = "http://www.idpf.org/2007/ops"
CONTAINER = b'''<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">
<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>'''
CSS = """
table { border-collapse: collapse; font-size: 0.9em; }
th, td { border: 1px solid; padding: 0.2em; }
img { max-width: 100%; height: auto; }
.page-break { break-before: page; page-break-before: always; }
@page picture { margin: 0; }
html.page-image, body.page-image { page: picture; margin: 0; padding: 0; height: 100%; }
body.page-image { display: flex; justify-content: center; align-items: center;
  break-before: page; break-after: page; page-break-before: always; page-break-after: always; }
.page-image img { display: block; width: auto; height: auto; max-width: 100%; max-height: 100%; object-fit: contain; }
"""
INVALID_XML = re.compile(r"[^\x09\x0a\x0d\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
EXTENSIONS = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif",
              "image/svg+xml": "svg", "image/webp": "webp"}


def xml(element):
    # A PDF can contain controls for which XML has no character reference.
    serialized = ET.tostring(element, encoding="unicode")
    return INVALID_XML.sub("\ufffd", serialized).encode("utf-8")


def child(parent, tag, text=None, **attrs):
    node = ET.SubElement(parent, tag, attrs)
    node.text = text
    return node


def xhtml(language, direction, title, picture=False):
    root = ET.Element("html", {"xmlns": XHTML, "xmlns:epub": OPS, "lang": language,
                               "xml:lang": language, "dir": direction})
    head = child(root, "head")
    child(head, "title", title)
    child(head, "link", rel="stylesheet", href="style.css", type="text/css")
    body = child(root, "body")
    if picture:
        root.set("class", "page-image")
        body.set("class", "page-image")
    return root, body


def run_span(parent, runs):
    span = child(parent, "span")
    for run in runs:
        if not run.text:
            continue
        inline = span
        if run.bold:
            inline = child(inline, "strong")
        if run.italic:
            inline = child(inline, "em")
        if inline is span and len(span):
            span[-1].tail = (span[-1].tail or "") + run.text
        else:
            inline.text = (inline.text or "") + run.text


def render(block, direction, image_href):
    if isinstance(block, (Heading, Paragraph)):
        if isinstance(block, Heading):
            node = ET.Element(f"h{block.level}")
        else:
            node = ET.Element("p", dir=paragraph_direction(block, direction))
        run_span(node, block.runs)
    elif isinstance(block, Table):
        node = ET.Element("table")
        for index, row in enumerate(block.rows):
            tr = child(node, "tr")
            for value in row:
                cell = child(tr, "th" if block.header and index == 0 else "td")
                child(cell, "span", value)
    elif isinstance(block, PageBreak):
        node = ET.Element("div", {"class": "page-break", "epub:type": "pagebreak",
                                  "role": "doc-pagebreak", "aria-label": str(block.page_number or "Page break")})
    elif isinstance(block, Image):
        node = ET.Element("div")
        child(node, "img", src=image_href(block.data, block.media_type), alt=block.alt,
              width=str(block.width_px), height=str(block.height_px))
    elif isinstance(block, PageImage):
        node = ET.Element("img", src=image_href(block.data, block.media_type),
                          alt=f"Page {block.page_number}" if block.page_number else "Page image")
    else:
        raise TypeError(f"Unsupported book block: {type(block).__name__}")
    return node


def text_boundary(text):
    """Prefer the nearest whitespace break, keeping marks with their base."""
    middle = len(text) // 2

    def can_break(index):
        before, after = text[index - 1:index + 1]
        if (unicodedata.category(after).startswith("M")
                or unicodedata.category(before) == "Cf" or after in "\u200c\u200d"
                or "\U0001f3fb" <= after <= "\U0001f3ff"
                or "\U000e0020" <= after <= "\U000e007f"
                or (before == "\r" and after == "\n")):
            return False
        # A flag is a pair of regional indicators. Count from the run's start.
        if "\U0001f1e6" <= after <= "\U0001f1ff":
            start = index
            while start and "\U0001f1e6" <= text[start - 1] <= "\U0001f1ff":
                start -= 1
            return (index - start) % 2 == 0
        # Preserve Hangul jamo sequences and consonants following a virama.
        if ("\u1100" <= after <= "\u11ff" or "\ua960" <= after <= "\ua97c"
                or "\ud7b0" <= after <= "\ud7fb" or "\uac00" <= after <= "\ud7a3"):
            if "\u1100" <= before <= "\u115f" or "\ua960" <= before <= "\ua97c":
                return False
            if "\u1160" <= after <= "\u11ff" or "\ud7b0" <= after <= "\ud7fb":
                return False
        while index and unicodedata.category(text[index - 1]).startswith("M"):
            index -= 1
            if unicodedata.combining(text[index]) == 9:
                return False
        return True

    spaces = (m.end() for m in re.finditer(r"\s+", text) if m.end() < len(text))
    boundary = min((i for i in spaces if can_break(i)),
                   key=lambda i: abs(i - middle), default=None)
    if boundary is not None:
        return boundary
    for distance in range(middle + 1):
        for index in (middle - distance, middle + distance):
            if 0 < index < len(text) and can_break(index):
                return index
    raise ValueError("A single text cluster exceeds the document size limit")


def split_row(row, left, right):
    # Continuation padding spans omitted columns, including on repeated splits.
    cells = [cell for cell in row if "colspan" not in cell.attrib]
    leading = int(row[0].get("colspan", 0))
    trailing = int(row[-1].get("colspan", 0))

    def pad(part, width):
        if width:
            cell = child(part, row[0].tag, colspan=str(width))
            child(cell, "span")

    def fill(part, before, values, after):
        pad(part, before)
        part.extend(values)
        pad(part, after)

    if len(cells) == 1:
        a, b = halves(cells[0])
        fill(left, leading, [a], trailing)
        fill(right, leading, [b], trailing)
    else:
        mid = len(cells) // 2
        fill(left, leading, cells[:mid], trailing + len(cells) - mid)
        fill(right, leading + mid, cells[mid:], trailing)


def split_inline(node, offset):
    """Carry the text split through the inline markup, including element tails."""
    left = ET.Element(node.tag, node.attrib)
    right = ET.Element(node.tag, node.attrib)
    prefix = node.text or ""
    left.text, right.text = prefix[:offset], prefix[offset:]
    offset -= len(prefix)
    for index, element in enumerate(node):
        if offset <= 0:
            right.extend(node[index:])
            break
        length = sum(map(len, element.itertext()))
        if offset < length:
            a, b = split_inline(element, offset)
            b.tail = element.tail
            left.append(a)
            right.append(b)
            right.extend(node[index + 1:])
            break
        offset -= length
        tail = element.tail or ""
        if offset < len(tail):
            end = copy(element)
            end.tail, right.text = tail[:offset], tail[offset:]
            left.append(end)
            right.extend(node[index + 1:])
            break
        left.append(element)
        offset -= len(tail)
    return left, right


def halves(node):
    """Partition oversized XML while retaining the ancestors of every text run."""
    if node.tag == "span":
        return split_inline(node, text_boundary("".join(node.itertext())))
    left = ET.Element(node.tag, node.attrib.copy())
    right = ET.Element(node.tag, node.attrib.copy())
    if node.tag == "tr" and len(node):
        split_row(node, left, right)
    elif len(node) > 1:
        mid = len(node) // 2
        left.text = node.text
        left.extend(node[:mid])
        right.extend(node[mid:])
    elif len(node):
        a, b = halves(node[0])
        left.append(a)
        right.append(b)
    else:
        raise ValueError("A single XHTML element exceeds the document size limit")
    return left, right


class Sections:
    def __init__(self, archive, book, direction, kepub):
        self.kepub = kepub
        self.archive = archive
        self.documents = []
        self.chunks = []
        self.size = self.spans = 0
        self.label = ""
        self.frames = {}
        for picture in (False, True):
            root, body = xhtml(book.language, direction, "Reading", picture)
            body.append(ET.Comment("content"))
            self.frames[picture] = xml(root).split(b"<!--content-->")
        self.picture = False

    def add(self, node):
        first, last = self.frames[self.picture]
        counter = self.spans
        if self.kepub:
            for span in node.iter("span"):
                counter += 1
                span.set("class", "koboSpan")
                span.set("id", f"kobo.{counter}.1")
        data = xml(node)
        capacity = MAX_XHTML - len(first) - len(last)
        if self.size + len(data) <= capacity:
            self.chunks.append(data)
            self.spans = counter
            self.size += len(data)
        elif self.chunks:
            self.flush()
            self.add(node)
        else:
            for part in halves(node):
                self.add(part)

    def flush(self, force=False):
        if not self.chunks and not force:
            return
        index = len(self.documents) + 1
        href = f"section{index}.xhtml"
        first, last = self.frames[self.picture]
        self.archive.writestr("OEBPS/" + href, b"".join([first, *self.chunks, last]))
        self.documents.append((f"s{index}", href, self.label or f"Section {index}"))
        self.chunks.clear()
        self.size = self.spans = 0
        self.label = ""


def write_navigation(archive, book, direction, documents, manifest, spine):
    root, body = xhtml(book.language, direction, "Contents")
    listing = child(child(body, "nav", **{"epub:type": "toc"}), "ol")
    listing.append(ET.Comment("links"))
    first, last = xml(root).split(b"<!--links-->")
    capacity = MAX_XHTML - len(first) - len(last)

    def link(href, label):
        li = ET.Element("li")
        child(li, "a", label, href=href)
        return xml(li)

    def save(href, links):
        archive.writestr("OEBPS/" + href, b"".join([first, *links, last]))

    entries = [link(target, label) for _, target, label in documents]
    if sum(map(len, entries)) <= capacity:
        save("nav.xhtml", entries)
        return

    # Each label character uses at most five bytes after XML escaping (&amp;).
    markup_size = sum(len(link(target, "…")) for _, target, _ in documents)
    characters = max(12, (capacity - markup_size) // (5 * len(documents)))
    entries = [link(target, label if len(label) <= characters else label[:characters] + "…")
               for _, target, label in documents]
    if sum(map(len, entries)) <= capacity:
        save("nav.xhtml", entries)
        return

    href = "nav.xhtml"
    chunk = []
    size = 0
    part = 1
    link_budget = len(link(f"contents{len(documents) + 1}.xhtml", "More sections"))
    for index, entry in enumerate(entries):
        next_href = f"contents{part + 1}.xhtml"
        more = link(next_href, "More sections")
        reserve = link_budget if index + 1 < len(documents) else 0
        if chunk and size + len(entry) + reserve > capacity:
            save(href, [*chunk, more])
            part += 1
            href = next_href
            child(manifest, "item", id=f"contents{part}", href=href,
                  **{"media-type": "application/xhtml+xml"})
            child(spine, "itemref", idref=f"contents{part}", linear="no")
            size = 0
            chunk.clear()
        chunk.append(entry)
        size += len(entry)
    save(href, chunk)


def write_package(archive, book, direction, documents, images):
    uid = "urn:uuid:" + str(uuid4())
    package = ET.Element("package", {"xmlns": "http://www.idpf.org/2007/opf",
                                     "version": "3.0", "unique-identifier": "uid"})
    metadata = child(package, "metadata", **{"xmlns:dc": "http://purl.org/dc/elements/1.1/"})
    child(metadata, "dc:identifier", uid, id="uid")
    child(metadata, "dc:title", book.title)
    child(metadata, "dc:creator", book.author)
    child(metadata, "dc:language", book.language)
    modified = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    child(metadata, "meta", modified, property="dcterms:modified")
    manifest = child(package, "manifest")
    spine = child(package, "spine", toc="ncx", **{"page-progression-direction": direction})

    def item(id_, href, media, **attrs):
        child(manifest, "item", id=id_, href=href, **{"media-type": media}, **attrs)

    item("css", "style.css", "text/css")
    item("nav", "nav.xhtml", "application/xhtml+xml", properties="nav")
    item("ncx", "toc.ncx", "application/x-dtbncx+xml")
    for index, (payload, (href, media)) in enumerate(images.items(), 1):
        attrs = {"properties": "cover-image"} if payload == book.cover else {}
        item(f"img{index}", href, media, **attrs)

    ncx = ET.Element("ncx", xmlns="http://www.daisy.org/z3986/2005/ncx/", version="2005-1")
    child(child(ncx, "head"), "meta", name="dtb:uid", content=uid)
    child(child(ncx, "docTitle"), "text", book.title)
    nav_map = child(ncx, "navMap")
    for index, (id_, href, label) in enumerate(documents, 1):
        item(id_, href, "application/xhtml+xml")
        child(spine, "itemref", idref=id_)
        point = child(nav_map, "navPoint", id=f"n{index}", playOrder=str(index))
        child(child(point, "navLabel"), "text", label)
        child(point, "content", src=href)
    write_navigation(archive, book, direction, documents, manifest, spine)
    archive.writestr("OEBPS/content.opf", xml(package))
    archive.writestr("OEBPS/toc.ncx", xml(ncx))


def check_output_directory(directory: Path) -> None:
    """Check a directory after its caller has resolved the output path."""
    if directory == directory.parent:
        raise ValueError("Choose an output folder below the drive root")


def write_epub(book: Book, path: str | PathLike[str], kepub: bool = False) -> None:
    destination = Path(path).resolve()
    check_output_directory(destination.parent)
    with destination.open("wb") as stream:
        _write_epub_stream(book, stream, kepub)


def _cover_media_type(data: bytes) -> str:
    try:
        with PillowImage.open(BytesIO(data)) as image:
            return image.get_format_mimetype()
    except UnidentifiedImageError:
        root = ET.fromstring(data)
        if root.tag in ("svg", "{http://www.w3.org/2000/svg}svg"):
            return "image/svg+xml"
        raise


def _write_epub_stream(book: Book, stream: BinaryIO, kepub: bool) -> None:
    direction = book_direction(book)
    with ZipFile(stream, "w", ZIP_DEFLATED) as archive:
        archive.writestr("mimetype", b"application/epub+zip", compress_type=ZIP_STORED)
        archive.writestr("META-INF/container.xml", CONTAINER)
        archive.writestr("OEBPS/style.css", f"body {{ direction: {direction}; }}\n" + CSS)
        images = {}

        def image_href(payload, media):
            if payload not in images:
                href = f"images/image{len(images) + 1}.{EXTENSIONS[media]}"
                images[payload] = href, media
                archive.writestr("OEBPS/" + href, payload)
            return images[payload][0]

        sections = Sections(archive, book, direction, kepub)
        for block in book.blocks:
            picture = isinstance(block, PageImage)
            if picture or (isinstance(block, Heading) and block.level == 1):
                sections.flush()
                if isinstance(block, Heading):
                    sections.label = "".join(run.text for run in block.runs)
                elif block.page_number:
                    sections.label = f"Page {block.page_number}"
            sections.picture = picture
            sections.add(render(block, direction, image_href))
            if picture:
                sections.flush()
        sections.flush(force=not sections.documents and not sections.chunks)
        if book.cover is not None and book.cover not in images:
            image_href(book.cover, _cover_media_type(book.cover))
        write_package(archive, book, direction, sections.documents, images)
