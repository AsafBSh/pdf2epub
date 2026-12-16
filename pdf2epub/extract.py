"""Analyze PDF pages and extract reading-order blocks without retaining page resources."""
from collections import Counter
from bisect import bisect_left
from contextlib import ExitStack
from dataclasses import dataclass
from functools import cached_property
from hashlib import sha256
from io import BytesIO
from itertools import groupby
from math import hypot, sqrt
import re
import unicodedata

import pymupdf
from PIL import Image as PILImage, ImageChops

from .model import Heading, Image, Paragraph, Run, Table, paragraph_direction
from .ocr import LetterCounts, ocr_page


SCAN_CHARACTERS = 20
SCAN_COVERAGE = 0.70
IMAGE_COVERAGE = 0.60
GRAPHICS_CHARACTERS = 200
MAX_DRAWING_ITEMS = 300
MARGIN = 0.08
MIN_RASTER_DIMENSION = 48
MIN_RASTER_AREA = 0.01
MIN_FIGURE_AREA = 0.05
MAX_RENDER_PIXELS = 8_000_000
MAX_DECODE_PIXELS = 64_000_000  # Upper bound for an individual source bitmap or mask.
JPEG_MAX_DIMENSION = 65_500
CLUSTER_DISTANCE = 3  # PDF points between neighboring vector primitives.
JITTER = 2  # PDF points allowed for baseline and column-edge rounding.
TEXT_FLAGS = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES


def _bounds(rectangles):
    rectangles = list(rectangles)
    return pymupdf.Rect(min(r.x0 for r in rectangles), min(r.y0 for r in rectangles),
                        max(r.x1 for r in rectangles), max(r.y1 for r in rectangles))


def _page_rect(page):
    # Text, drawing and image coordinates are relative to the unrotated page.
    return page.rect * page.derotation_matrix


def _margin_key(rect, page_rect, text):
    center = (rect.y0 + rect.y1) / 2
    if center <= page_rect.y0 + MARGIN * page_rect.height:
        edge = "top"
    elif center >= page_rect.y1 - MARGIN * page_rect.height:
        edge = "bottom"
    else:
        return None
    return edge, re.sub(r"\d+", "#", " ".join(text.split()))


def _text_lines(data):
    for block in data["blocks"]:
        yield from block.get("lines", ())


def _inline_key(image):
    # Inline images have no PDF object number. Compare stored bytes only when
    # the colorspace and decode settings have an unambiguous interpretation.
    compressed = image.fz_compressed_image_buffer()
    colorspace = image.colorspace().fz_colorspace_name()
    if (not compressed.m_internal or colorspace not in ("DeviceGray", "DeviceRGB", "DeviceCMYK")
            or image.use_decode() or image.use_colorkey()):
        return None
    buffer = compressed.get_buffer()
    digest = sha256(pymupdf.mupdf.fz_buffer_storage_memoryview(buffer)).digest()
    return image.w(), image.h(), image.bpc(), colorspace, image.fz_compressed_image_type(), digest


def _displayed_images(page):
    # Use the same structured-text image blocks as get_image_info(). Its
    # xrefs=True option maps pixel digests back to objects, decoding even
    # unused resources and conflating objects with different soft masks.
    mu = pymupdf.mupdf
    textpage = page.get_textpage(flags=pymupdf.TEXT_PRESERVE_IMAGES, clip=pymupdf.INFINITE_RECT())
    images = []
    dimensions = set()
    rect = _page_rect(page)
    for block in textpage.this:
        if block.m_internal.type != mu.FZ_STEXT_BLOCK_IMAGE:
            continue
        box = pymupdf.Rect(pymupdf.JM_py_from_rect(block.m_internal.bbox)) & rect
        if box.is_empty:
            continue
        image = block.i_image()
        mask = image.mask()
        info = dict(width=image.w(), height=image.h(), native=image,
                    mask_size=(mask.w(), mask.h()) if mask.m_internal else None,
                    transform=pymupdf.JM_py_from_matrix(block.i_transform()))
        images.append((box, info))
        dimensions.add((image.w(), image.h()))
    if not images:
        return images

    # MuPDF shares the same native image handle between a resource and each
    # placement, including placements inside Form XObjects. Handles are used
    # only while this text page owns live references, never across pages.
    pdf = page._pdf_page().doc()
    resources = {}
    for xref, smask, w, h, *_ in page.get_images(full=True):
        if (w, h) not in dimensions or w * h > MAX_DECODE_PIXELS:
            continue
        if smask:
            mw, mh = (int(page.parent.xref_get_key(smask, k)[1]) for k in ("Width", "Height"))
            if mw * mh > MAX_DECODE_PIXELS:
                continue
        resource = mu.pdf_load_image(pdf, mu.pdf_new_indirect(pdf, xref, 0))
        resources[resource.m_internal_value()] = (xref, smask)
    for _, info in images:
        image = info["native"]
        resource = resources.get(image.m_internal_value())
        info["xref"] = resource[0] if resource else 0
        info["key"] = resource
        if resource is None and image.w() * image.h() <= MAX_DECODE_PIXELS and not info["mask_size"]:
            info["key"] = _inline_key(image)
    return images


@dataclass
class Statistics:
    margins: set
    logos: set
    letters: LetterCounts

    @property
    def direction(self):
        return self.letters.direction


def _page_statistics(page):
    rect = _page_rect(page)
    margins = set()
    letters = LetterCounts()
    for line in _text_lines(page.get_text("dict", flags=TEXT_FLAGS, sort=True)):
        text = "".join(span["text"] for span in line["spans"])
        key = _margin_key(pymupdf.Rect(line["bbox"]), rect, text)
        if key and key[1]:
            margins.add(key)
        letters.add(text)
    images = {info["key"] for _, info in _displayed_images(page) if info["key"] is not None}
    return margins, images, letters


def document_statistics(document):
    margin_pages = Counter()
    image_pages = Counter()
    letters = LetterCounts()
    total = len(document)
    for index in range(total):
        try:
            margins, images, counts = _page_statistics(document[index])
        except Exception:
            # Statistics are best effort. Selected pages still get extraction and render attempts.
            continue
        margin_pages.update(margins)
        image_pages.update(images)
        letters.total += counts.total
        letters.hebrew += counts.hebrew
    return Statistics({key for key, n in margin_pages.items() if n >= 3 and 2 * n >= total},
                      {key for key, n in image_pages.items() if n >= 2 and 2 * n >= total},
                      letters)


def _union_area(rects):
    if not rects:
        return 0
    # Sweep vertical edges. Each tree node tracks coverage on a fixed y interval.
    ys = sorted({y for r in rects for y in (r.y0, r.y1)})
    index = {y: i for i, y in enumerate(ys)}
    events = sorted((x, delta, index[r.y0], index[r.y1])
                    for r in rects for x, delta in ((r.x0, 1), (r.x1, -1)))
    covers = [0] * (4 * len(ys))
    lengths = [0.0] * len(covers)

    def update(node, lo, hi, start, end, delta):
        if start <= lo and hi <= end:
            covers[node] += delta
        else:
            mid = (lo + hi) // 2
            if start < mid:
                update(node * 2, lo, mid, start, end, delta)
            if end > mid:
                update(node * 2 + 1, mid, hi, start, end, delta)
        if covers[node]:
            lengths[node] = ys[hi] - ys[lo]
        elif hi - lo == 1:
            lengths[node] = 0
        else:
            lengths[node] = lengths[node * 2] + lengths[node * 2 + 1]

    area = 0
    previous = events[0][0]
    for x, delta, start, end in events:
        area += (x - previous) * lengths[1]
        if start < end:
            update(1, 0, len(ys) - 1, start, end, delta)
        previous = x
    return area


def _item_box(item):
    if item[0] == "re":
        return pymupdf.Rect(item[1])
    if item[0] == "qu":
        return item[1].rect
    points = item[1:]
    return pymupdf.Rect(min(p.x for p in points), min(p.y for p in points),
                        max(p.x for p in points), max(p.y for p in points))


class PageEvidence:
    """Lazy geometry shared by classification and extraction for one page."""
    def __init__(self, page):
        self.page = page
        self.rect = _page_rect(page)

    @cached_property
    def characters(self):
        return sum(not c.isspace() for c in self.page.get_text("text"))

    @cached_property
    def placements(self):
        return _displayed_images(self.page)

    def check_decode_sizes(self, clip=None):
        for box, info in self.placements:
            if clip is not None and not clip.intersects(box):
                continue
            _check_decode_size(info["width"], info["height"])
            if info["mask_size"]:
                _check_decode_size(*info["mask_size"])

    @cached_property
    def drawings(self):
        return self.page.get_drawings()

    @cached_property
    def tables(self):
        return self.page.find_tables(use_layout=False).tables

    @cached_property
    def primitives(self):
        if not self.drawings:
            return []
        tables = [pymupdf.Rect(t.bbox) + (-1, -1, 1, 1) for t in self.tables]
        boxes = []
        for path in self.drawings:
            for item in path["items"]:
                box = _item_box(item)
                if any(t.x0 <= box.x0 <= box.x1 <= t.x1 and t.y0 <= box.y0 <= box.y1 <= t.y1
                       for t in tables):
                    continue
                # Horizontal and vertical rules have zero area but count as primitives.
                clipped = pymupdf.Rect(max(box.x0, self.rect.x0), max(box.y0, self.rect.y0),
                                       min(box.x1, self.rect.x1), min(box.y1, self.rect.y1))
                if clipped.is_valid:
                    boxes.append(clipped)
        return boxes


def classify_page(page, mode="auto", *, evidence=None):
    if mode == "fixed":
        return "image"
    evidence = evidence or PageEvidence(page)
    characters = evidence.characters
    boxes = [rect for rect, _ in evidence.placements]
    area = evidence.rect.get_area()
    if characters < SCAN_CHARACTERS and any(r.get_area() >= SCAN_COVERAGE * area for r in boxes):
        return "scanned"
    if mode == "reflow":
        return "reflow"
    if _union_area(boxes) >= IMAGE_COVERAGE * area:
        return "image"
    if characters < GRAPHICS_CHARACTERS and (boxes or evidence.primitives):
        return "image"
    return "image" if len(evidence.primitives) > MAX_DRAWING_ITEMS else "reflow"


def _style(span):
    flags = span.get("flags", 0)
    font = span.get("font", "").lower()
    return bool(flags & 16 or "bold" in font), bool(flags & 2 or "italic" in font or "oblique" in font)


def _latin(char):
    return char.isalpha() and unicodedata.name(char, "").startswith("LATIN ")


def _final_letter_visual(clusters):
    bases = (cluster[0][0] for cluster in clusters)
    words = re.findall("[א-ת]+", "".join(ch for ch in bases
                                         if not unicodedata.category(ch).startswith(("P", "M"))))
    finals = "ךםןףץ"
    return sum(w[0] in finals for w in words) > sum(w[-1] in finals for w in words)


def _glyphs(span):
    """Yield (character, x) pairs; x is None when the span carries no positions."""
    chars = span.get("chars")
    if chars is None:
        for char in span["text"]:
            yield char, None
        return
    for glyph in chars:
        origin = glyph.get("origin")
        yield glyph["c"], origin[0] if origin else None


def _characters(spans, repair):
    """Keep each character's styling through normalization and visual-order repair."""
    clusters = []
    positions = []
    decomposed = set()
    for span in spans:
        style = _style(span)
        for glyph, x in _glyphs(span):
            for char in {"ﬁ": "fi", "ﬂ": "fl"}.get(glyph, glyph):
                # Embedded fonts can map a pointed Hebrew glyph to a presentation form.
                expanded = unicodedata.normalize("NFKD", char) if "\ufb1d" <= char <= "\ufb4f" else char
                for ch in expanded:
                    if clusters and unicodedata.category(ch).startswith("M"):
                        clusters[-1].append((ch, style))
                    else:
                        clusters.append([(ch, style)])
                        positions.append(x)
                    if expanded != char:
                        decomposed.add(len(clusters) - 1)
    for index in decomposed:
        cluster = clusters[index]
        cluster[1:] = sorted(cluster[1:], key=lambda entry: unicodedata.combining(entry[0]))
    visual = False
    if repair:
        bases = [cluster[0][0] for cluster in clusters]
        hebrew = sum("א" <= ch <= "ת" for ch in bases)
        if hebrew > sum(_latin(ch) for ch in bases) and positions and None not in positions:
            # Positions are the truth for a right-to-left line: put the glyphs in visual
            # (left-to-right) order whatever order the PDF stored them in, then repair.
            order = sorted(range(len(clusters)), key=positions.__getitem__)
            clusters = [clusters[i] for i in order]
            visual = True
        else:
            visual = _final_letter_visual(clusters)
    if visual:
        # Reverse words and numbers as units, including decimal points and percent signs.
        tokens = []
        for cluster in clusters:
            base = cluster[0][0]
            tokens.append("L" if _latin(base) else "0" if base.isdigit() else base)
        # Words that follow a Latin word stay in one left-to-right run (bidi rule W7), so a
        # run that starts with a Latin word keeps its word order; a leading number stands alone.
        number = r"0+(?:[.,]0+)*%?"
        unit = rf"(?:L|{number})+"
        for match in re.finditer(rf"L(?:L|{number})*(?: +{unit})*|{unit}", "".join(tokens)):
            start, end = match.span()
            clusters[start:end] = reversed(clusters[start:end])
        clusters.reverse()
        # Visual order stores mirrored brackets; logical order needs the opposite glyph.
        mirror = str.maketrans("()[]{}<>", ")(][}{><")
        clusters = [[(cluster[0][0].translate(mirror), cluster[0][1]), *cluster[1:]]
                    for cluster in clusters]
    chars = []
    for cluster in clusters:
        for char, style in cluster:
            if char.isspace():
                if not chars or chars[-1][0] == " ":
                    continue
                char = " "
            chars.append((char, style))
    if chars and chars[-1][0] == " ":
        chars.pop()
    return chars


def _runs(chars):
    return [Run("".join(ch for ch, _ in group), *style)
            for style, group in groupby(chars, key=lambda item: item[1])]


def _inside(rect, regions):
    if not regions:
        return False
    center = (rect.tl + rect.br) / 2
    return any(region.contains(center) for region in regions)


@dataclass
class Line:
    box: pymupdf.Rect
    spans: list
    chars: list
    size: float


def _lines(block, rect, margins, excluded, repair):
    fragments = []
    for line in block.get("lines", ()):
        spans = [s for s in line["spans"] if not _inside(pymupdf.Rect(s["bbox"]), excluded)]
        if not spans:
            continue
        box = _bounds(pymupdf.Rect(s["bbox"]) for s in spans)
        text = "".join(s["text"] for s in spans).strip()
        margin = _margin_key(box, rect, text)
        if not text or (margin and (text.isdecimal() or margin in margins)):
            continue
        if fragments:
            prev, group = fragments[-1]
            # MuPDF may split one bidi baseline at each change of text direction.
            if (abs(prev.y1 - box.y1) <= JITTER and
                    max(box.x0 - prev.x1, prev.x0 - box.x1) <= JITTER):
                fragments[-1] = (_bounds([prev, box]), group + spans)
                continue
        fragments.append((box, spans))
    for box, spans in fragments:
        chars = _characters(spans, repair)
        if chars:
            sizes = Counter()
            for s in spans:
                sizes[s["size"]] += len(s["text"].strip())
            yield Line(box, spans, chars, sizes.most_common(1)[0][0])


def _gutter(boxes, rect):
    # Vote with boxes completely on either side of each possible gap. A
    # crossing box can span the columns without erasing the underlying gap.
    by_start = sorted(boxes, key=lambda r: r.x0)
    starts = [r.x0 for r in by_start]
    right_extents = []
    top, bottom = float("inf"), -float("inf")
    for box in reversed(by_start):
        top, bottom = min(top, box.y0), max(bottom, box.y1)
        right_extents.append((top, bottom))
    right_extents.reverse()
    best = None
    top, bottom = float("inf"), -float("inf")
    minimum = max(2 * JITTER, 0.025 * rect.width)
    for count, box in enumerate(sorted(boxes, key=lambda r: r.x1), 1):
        top, bottom = min(top, box.y0), max(bottom, box.y1)
        index = bisect_left(starts, box.x1 + minimum)
        if index == len(starts):
            continue
        gap = starts[index] - box.x1
        middle = box.x1 + gap / 2
        distance = abs(middle - (rect.x0 + rect.x1) / 2)
        right_top, right_bottom = right_extents[index]
        overlap = min(bottom, right_bottom) - max(top, right_top)
        if overlap > 0 and distance < 0.25 * rect.width:
            score = (count + len(starts) - index, overlap, gap, -distance, middle)
            if best is None or score > best:
                best = score
    return best[-1] if best else None


def _column(box, gutter):
    if gutter is not None:
        if box.x1 <= gutter:
            return "left"
        if box.x0 >= gutter:
            return "right"
    return "full"


def _reading_order(positioned, gutter, direction):
    columns = ("right", "left") if direction == "rtl" else ("left", "right")
    pending = {key: [] for key in columns}
    result = []
    for box, block in sorted(positioned, key=lambda item: (item[0].y0, item[0].x0)):
        side = _column(box, gutter)
        if side == "full":
            for key in columns:
                result.extend(pending[key])
                pending[key].clear()
            result.append(block)
        else:
            pending[side].append(block)
    return result + pending[columns[0]] + pending[columns[1]]


def _split_paragraph(prev, line, column, direction, hyphenated):
    height = prev.height
    gap = line.y0 - prev.y1
    if direction == "rtl":
        indent, short = prev.x1 - line.x1, prev.x0 - column.x0
    else:
        indent, short = prev.x0 - line.x0, column.x1 - prev.x1
    return (gap > 0.8 * height or abs(indent) > max(JITTER, 0.45 * height)
            or (not hyphenated and short > max(2 * height, 0.16 * column.width)))


def _heading_level(line, standalone, body, levels):
    if (standalone and line.size == body and len(line.chars) < 120 and
            all(style[0] for ch, style in line.chars if not ch.isspace())):
        return 3
    return levels.get(line.size)


def _text_blocks(lines, column, body, levels, direction, number):
    chars, boxes = [], []
    flow = "auto"

    def paragraph():
        return _bounds(boxes), Paragraph(_runs(chars), direction if flow == "auto" else flow, number)

    for line in lines:
        level = _heading_level(line, len(lines) == 1, body, levels)
        if level:
            if chars:
                yield paragraph()
                chars, boxes, flow = [], [], "auto"
            yield line.box, Heading(level, _runs(line.chars), number)
            continue
        if chars:
            hyphen = (len(chars) >= 2 and chars[-1][0] == "-" and _latin(chars[-2][0])
                      and _latin(line.chars[0][0]))
            leading = direction if flow == "auto" else flow
            if _split_paragraph(boxes[-1], line.box, column, leading, hyphen):
                yield paragraph()
                chars, boxes, flow = [], [], "auto"
            elif hyphen:
                chars.pop()
            elif chars[-1][0] != "־":
                chars.append((" ", chars[-1][1]))
        if flow == "auto":
            flow = paragraph_direction(Paragraph(_runs(line.chars)), "auto")
        chars.extend(line.chars)
        boxes.append(line.box)
    if chars:
        yield paragraph()


def build_blocks(data, page_number, direction="ltr", *, repair_visual=True, margins=(),
                 excluded=(), positioned=(), rect=None):
    """Build ordered blocks from a text dictionary. OCR callers can disable visual repair."""
    rect = rect if rect is not None else pymupdf.Rect(0, 0, data["width"], data["height"])
    groups = [list(_lines(b, rect, margins, excluded, repair_visual)) for b in data["blocks"]]
    positioned = list(positioned)
    media_boxes = [box for box, _ in positioned]
    weights = Counter()
    for lines in groups:
        for line in lines:
            for span in line.spans:
                weights[span["size"]] += len(span["text"].strip())
    if not weights:
        return _reading_order(positioned, _gutter(media_boxes, rect), direction)
    body = weights.most_common(1)[0][0]
    headings = sorted((s for s in weights if 100 * s >= 115 * body), reverse=True)
    levels = {s: min(3, rank) for rank, s in enumerate(headings, 1)}
    body_boxes = [line.box for lines in groups for line in lines
                  if not _heading_level(line, len(lines) == 1, body, levels)]
    gutter = _gutter(body_boxes + media_boxes, rect)
    columns = {}
    for box in body_boxes:
        columns.setdefault(_column(box, gutter), []).append(box)
    bounds = {side: _bounds(items) for side, items in columns.items()}
    for lines in groups:
        parts = {}
        for line in lines:
            parts.setdefault(_column(line.box, gutter), []).append(line)
        for side, part in parts.items():
            part.sort(key=lambda line: line.box.y0)
            positioned.extend(_text_blocks(part, bounds.get(side, rect), body, levels, direction, page_number))
    return _reading_order(positioned, gutter, direction)


def _cell_text(cell):
    lines = ("".join(ch for ch, _ in _characters([{"text": line}], repair=True))
             for line in str(cell or "").splitlines())
    return " ".join(line for line in lines if line)


def _positioned_cell(bbox, glyphs):
    box = pymupdf.Rect(bbox)
    start = bisect_left(glyphs, (box.y0,))
    end = bisect_left(glyphs, (box.y1,))
    lines = []
    baseline = None
    for index in range(start, end):
        y, order, glyph = glyphs[index]
        # Assign glyphs touching a shared column border to just one cell.
        left, _, right, _ = glyph["bbox"]
        if not box.x0 <= (left + right) / 2 < box.x1:
            continue
        if baseline is None or y - baseline > JITTER:
            lines.append([])
            baseline = y
        lines[-1].append((order, glyph))
    text = []
    for line in lines:
        # Baseline jitter can change the y sort. Restore storage order
        # before consulting the x positions for this particular line.
        chars = [glyph for _, glyph in sorted(line)]
        span = {"chars": chars, "text": "".join(glyph["c"] for glyph in chars)}
        repaired = "".join(ch for ch, _ in _characters([span], repair=True))
        if repaired:
            text.append(repaired)
    return " ".join(text)


def _positioned_row(values, row, glyphs):
    cells = iter(getattr(row, "cells", ()))
    result = []
    for value in values:
        bbox = next(cells, None)
        result.append(_cell_text(value) if bbox is None else _positioned_cell(bbox, glyphs))
    return result


def _table_blocks(tables, data, number):
    regions = []
    positioned = []
    if not tables:
        return regions, positioned
    chars = (glyph for line in _text_lines(data) for span in line["spans"]
             for glyph in span.get("chars", ()))
    glyphs = sorted((glyph["origin"][1], order, glyph) for order, glyph in enumerate(chars))
    for table in tables:
        box = pymupdf.Rect(table.bbox)
        regions.append(box)
        geometry = iter(getattr(table, "rows", ()))
        rows = [_positioned_row(row, next(geometry, None), glyphs) for row in table.extract()]
        if not rows:
            continue
        header = table.header
        # MuPDF also copies row zero into header.names for ordinary data rows.
        detected = bool(header and header.external and any(header.names))
        if detected:
            head_box = pymupdf.Rect(header.bbox)
            regions.append(head_box)
            box = _bounds([head_box, box])
            rows.insert(0, _positioned_row(header.names, header, glyphs))
        if not detected:
            first = pymupdf.Rect(table.rows[0].bbox)
            styles = [_style(s)[0] for line in _text_lines(data) for s in line["spans"]
                      if s["text"].strip() and _inside(pymupdf.Rect(s["bbox"]), [first])]
            detected = bool(styles) and all(styles)
        positioned.append((box, Table(rows, detected, number)))
    return regions, positioned


def _fit_size(w, h, width):
    scale = min(1, width / w, JPEG_MAX_DIMENSION / max(w, h),
                sqrt(MAX_RENDER_PIXELS / (w * h)))
    return max(1, int(w * scale)), max(1, int(h * scale))


def _check_decode_size(w, h):
    if w < 1 or h < 1 or w * h > MAX_DECODE_PIXELS:
        raise ValueError("Embedded image exceeds the decode pixel limit")


def _encoded(image, options, number, label, width, low_color=None):
    _check_decode_size(*image.size)
    alpha = "A" in image.getbands() or "transparency" in image.info
    mode = ("LA" if alpha else "L") if options.grayscale else ("RGBA" if alpha else "RGB")
    if low_color is None:
        low_color = image.getcolors(32) is not None
    target = _fit_size(*image.size, width)
    if target != image.size:
        image.thumbnail(target, PILImage.Resampling.LANCZOS)
    with image.convert(mode) as converted:
        stream = BytesIO()
        if alpha or low_color or converted.getcolors(32) is not None:
            converted.save(stream, "PNG")
            media = "image/png"
        else:
            converted.save(stream, "JPEG", quality=options.jpeg_quality)
            media = "image/jpeg"
        return Image(stream.getvalue(), media, label, converted.width, converted.height, number)


def render_matrix(rect, fit_width, pixel_limit):
    width = min(fit_width, JPEG_MAX_DIMENSION,
                max(1, int(sqrt(pixel_limit * rect.width / rect.height))))
    height = min(JPEG_MAX_DIMENSION, pixel_limit // width)
    scale = min(width / rect.width, height / rect.height)
    matrix = pymupdf.Matrix(scale, scale)
    bounds = (rect * matrix).irect
    if bounds.width * bounds.height > pixel_limit:
        raise ValueError("Page exceeds the render pixel limit")
    return matrix


def _render_clip(page, box, options, number, label, width):
    clip = box * page.rotation_matrix
    pix = page.get_pixmap(matrix=render_matrix(clip, width, MAX_RENDER_PIXELS), clip=clip, alpha=False,
                          colorspace=pymupdf.csGRAY if options.grayscale else pymupdf.csRGB)
    with PILImage.frombytes("L" if options.grayscale else "RGB", (pix.width, pix.height),
                            pix.samples) as image:
        return _encoded(image, options, number, label, width)


def _decode(doc, xref, payload):
    image = None
    try:
        image = PILImage.open(BytesIO(payload))
        _check_decode_size(*image.size)
        image.load()
        return image
    except OSError:
        if image is not None:
            image.close()
        # Decode the isolated PDF object, including PDF-specific image codecs.
        # Rendering the page here would bake surrounding artwork into the pixels.
        pix = pymupdf.Pixmap(doc, xref) if xref else pymupdf.Pixmap(payload)
        _check_decode_size(pix.width, pix.height)
        if pix.colorspace and pix.colorspace.n not in (1, 3):
            pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
        mode = "RGB" if pix.colorspace and pix.colorspace.n == 3 else "L"
        if pix.alpha and pix.colorspace:
            mode += "A"
        return PILImage.frombytes(mode, (pix.width, pix.height), pix.samples)


def _placed_pixels(image, box, matrix, size):
    """Sample only the visible placement, using PDF's unit-square image transform."""
    unit = pymupdf.Rect(0, 0, 1, 1)
    if matrix.b == matrix.c == 0 and min(matrix.a, matrix.d) > 0 and unit * matrix == box:
        if image.size == size:
            return image
        return image.resize(size, PILImage.Resampling.LANCZOS, reducing_gap=2)
    inverse = ~matrix
    origin = box.tl * inverse
    dx, dy = box.width / size[0], box.height / size[1]
    w, h = image.size
    coefficients = (inverse.a * dx * w, inverse.c * dy * w, origin.x * w,
                    inverse.b * dx * h, inverse.d * dy * h, origin.y * h)
    return image.transform(size, PILImage.Transform.AFFINE, coefficients, PILImage.Resampling.BILINEAR)


def _raster(page, box, info, options, number):
    w, h = info["width"], info["height"]
    _check_decode_size(w, h)
    if info["mask_size"]:
        _check_decode_size(*info["mask_size"])
    matrix = pymupdf.Matrix(info["transform"])
    density = min(w / hypot(matrix.a, matrix.b), h / hypot(matrix.c, matrix.d))
    size = _fit_size(max(1, round(box.width * density)), max(1, round(box.height * density)),
                     options.image_max_width)
    doc, xref = page.parent, info["xref"]
    if xref:
        source = doc.extract_image(xref) or {}
    else:
        # The original inline object includes pixels beyond the page edge.
        # A clipped text dictionary can omit the placement altogether.
        native = info["native"]
        source = {}
        pymupdf._make_image_dict(native, source)
        if info["mask_size"]:
            mu = pymupdf.mupdf
            buffer = native.mask().fz_new_buffer_from_image_as_png(mu.FzColorParams(mu.fz_default_color_params))
            source["mask"] = buffer.fz_buffer_extract()
    smask = source.get("smask")
    if xref and not source:
        kind, value = doc.xref_get_key(xref, "SMask")
        if kind == "xref":
            smask = int(value.split()[0])
    mask = source.get("mask")
    if smask:
        dims = [int(doc.xref_get_key(smask, key)[1]) for key in ("Width", "Height")]
        _check_decode_size(*dims)
        mask = (doc.extract_image(smask) or {}).get("image", b"")
    with ExitStack() as stack:
        def place(bitmap):
            stack.enter_context(bitmap)
            _check_decode_size(*bitmap.size)
            placed = _placed_pixels(bitmap, box, matrix, size)
            return stack.enter_context(placed) if placed is not bitmap else bitmap

        original = _decode(doc, xref, source.get("image", b""))
        low_color = original.getcolors(32) is not None
        image = place(original)
        # A skewed/oblique placement has empty corners in its bounding box.
        oblique = (matrix.a or matrix.d) and (matrix.b or matrix.c)
        if smask or mask or (oblique and "A" not in image.getbands()):
            if smask or mask:
                alpha = _decode(doc, smask, mask)
            else:
                alpha = PILImage.new("L", (w, h), 255)
            alpha = stack.enter_context(place(alpha).convert("L"))
            has_transparency = "transparency" in image.info
            image = stack.enter_context(image.convert("RGBA"))
            if has_transparency and not (smask or mask):
                with image.getchannel("A") as intrinsic:
                    alpha = stack.enter_context(ImageChops.multiply(intrinsic, alpha))
            image.putalpha(alpha)
        return _encoded(image, options, number, f"Image on page {number}", options.image_max_width, low_color)


class _DrawingIndex:
    """Bounding-volume tree of unvisited primitives, including zero-area rules."""

    def __init__(self, boxes):
        self.bounds = _bounds(boxes)
        self.children = []
        if len(boxes) > 1:
            def center_x(r):
                return r.x0 + r.x1

            def center_y(r):
                return r.y0 + r.y1

            axis = max((center_x, center_y), key=lambda f: max(map(f, boxes)) - min(map(f, boxes)))
            boxes = sorted(boxes, key=axis)
            mid = len(boxes) // 2
            self.children = [_DrawingIndex(boxes[:mid]), _DrawingIndex(boxes[mid:])]

    def take(self, target, found):
        b = self.bounds
        if (b is None or b.x0 > target.x1 or b.x1 < target.x0 or
                b.y0 > target.y1 or b.y1 < target.y0):
            return
        if not self.children:
            found.append(b)
            self.bounds = None
            return
        for child in self.children:
            child.take(target, found)
        live = [child.bounds for child in self.children if child.bounds is not None]
        self.bounds = _bounds(live) if live else None


def _clusters(primitives):
    if not primitives:
        return []
    index = _DrawingIndex(primitives)
    result = []
    pad = (-CLUSTER_DISTANCE, -CLUSTER_DISTANCE, CLUSTER_DISTANCE, CLUSTER_DISTANCE)
    for seed in primitives:
        pending = []
        index.take(seed, pending)
        if not pending:
            continue
        group = []
        while pending:
            box = pending.pop()
            group.append(box)
            index.take(box + pad, pending)
        result.append(_bounds(group))
    return result


def reflow_page(page, options, stats, evidence=None, *, warn=None):
    evidence = evidence or PageEvidence(page)
    number = page.number + 1
    area = evidence.rect.get_area()
    placements = [(r, info) for r, info in evidence.placements
                  if min(info["width"], info["height"]) >= MIN_RASTER_DIMENSION
                  and r.get_area() >= area * MIN_RASTER_AREA and info["key"] not in stats.logos]
    data = page.get_text("rawdict", sort=True, flags=TEXT_FLAGS)
    for line in _text_lines(data):
        for span in line["spans"]:
            span["text"] = "".join(glyph["c"] for glyph in span["chars"])
    regions, positioned = _table_blocks(evidence.tables, data, number)
    image_warning = f"Page {number}: an image could not be read and was skipped."
    for box, info in placements:
        try:
            image = _raster(page, box, info, options, number)
        except Exception:
            if warn is not None:
                warn(image_warning)
            continue
        positioned.append((box, image))
    for box in _clusters(evidence.primitives):
        if box.get_area() >= MIN_FIGURE_AREA * area:
            try:
                evidence.check_decode_sizes(clip=box)
                figure = _render_clip(page, box, options, number, f"Figure on page {number}",
                                      options.image_max_width)
            except Exception:
                if warn is not None:
                    warn(image_warning)
                continue
            positioned.append((box, figure))
    direction = stats.direction if options.direction == "auto" else options.direction
    return build_blocks(data, number, direction, margins=stats.margins, rect=evidence.rect,
                        positioned=positioned, excluded=regions)
