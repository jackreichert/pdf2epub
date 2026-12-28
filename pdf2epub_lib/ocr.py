"""Read scanned pages with OCRia-nano-1 through LiteParse.

Digital pages keep the PDF text layer. A page with almost no text is
replaced by OCRia-nano-1 lines, in the same point space the layout
code already uses. The model weights download on the first run.
"""

from __future__ import annotations

import re
import statistics
import sys
from dataclasses import replace
from pathlib import Path

from pdf2epub_lib.extract import group_spans
from pdf2epub_lib.model import Line, Page, Span, Style
from pdf2epub_lib.text import style_from_font_name

# Same bar as the scanned-page check in convert._require_text.
SPARSE_CHARS = 40
# Matches the "large artwork" test in mark_posters.
_SCAN_AREA = 0.18
# LiteParse layout kinds for a running head and a page number.
_CHROME = {"page_header", "page_footer"}
# A display word the model is unsure of ("IBTSOT" at 0.46). Body lines sit near 0.9.
_MIN_CONFIDENCE = 0.6
# `void draw();` and `editor.delete(cursor);`. Not an English sentence.
_STATEMENT = re.compile(
    r"(?:(?:public|private|protected|static|final|void|int|long|bool|boolean|string|class|def|func|function|return|if|elif|else|for|while|new)\b.+)"
    r"|(?:[A-Za-z_][\w.]*(?:<[^>]+>)?\([^)]*\)\s*;?)"
)


def page_text_chars(page: Page) -> int:
    return sum(len(line.text) for line in page.lines)


def lines_from_items(items) -> list[Line]:
    """Turn LiteParse text items into lines. Boxes are top-left, in points."""
    spans: list[Span] = []
    for item in items:
        span = _span_from_item(item)
        if span is not None:
            spans.append(span)
    return [Line(spans=group) for group in group_spans(spans)]


def fill_sparse_pages(pdf_path: Path, pages: list[Page], parser=None, all_pages: bool = False) -> int:
    """Replace pages with OCRia-nano-1 text. Returns how many changed.

    By default only a page with almost no text is replaced, and only when
    the new text is longer. ``all_pages`` is the ``--ocr`` path: every page
    is read again, including one whose text layer is present but unusable.
    """
    chosen = list(pages) if all_pages else [page for page in pages if page_text_chars(page) < SPARSE_CHARS]
    if not chosen:
        return 0
    parsed = _parse(pdf_path, parser, [page.number for page in chosen])
    by_number = {int(item.page_num): item for item in parsed.pages}
    filled = 0
    for page in chosen:
        source = by_number.get(page.number)
        if source is None:
            continue
        lines = lines_from_items(_body_items(source))
        gained = sum(len(line.text) for line in lines)
        if all_pages:
            if gained < SPARSE_CHARS:
                continue
        elif gained <= page_text_chars(page):
            continue
        page.lines = lines
        page.ocr = True
        if page_text_chars(page) >= SPARSE_CHARS:
            _drop_page_scans(page)
        filled += 1
    return filled


def _parse(pdf_path: Path, parser, page_numbers: list[int]):
    if parser is not None:
        return parser.parse(str(pdf_path))
    try:
        from liteparse import LiteParse, ParseError
    except ImportError as exc:
        raise ValueError(
            "OCRia-nano-1 needs LiteParse. From the project directory, run: uv sync"
        ) from exc
    # Pull first. A parse that starts before the weights exist remembers that
    # miss for the rest of the process, so a retry in this process cannot see them.
    _ensure_models()
    target = ",".join(str(number) for number in page_numbers)
    try:
        return LiteParse(
            ocr_backend="ocria-nano",
            quiet=True,
            target_pages=target,
            extract_blocks=True,
        ).parse(str(pdf_path))
    except ParseError as exc:
        raise ValueError(f"OCRia-nano-1 could not read {pdf_path.name}: {exc}") from exc


def _ensure_models() -> None:
    from liteparse import models

    installed = models.list()
    ready = any(
        getattr(item, "name", None) == "ocria-nano" and getattr(item, "complete", True)
        for item in installed
    )
    if ready:
        return
    print("Downloading OCRia-nano-1 (about 75 MB). This happens once.", file=sys.stderr)
    try:
        models.pull("ocria-nano")
    except Exception as exc:
        raise ValueError(
            "OCRia-nano-1 models are not installed. Run: uv run lit models pull ocria-nano"
        ) from exc


def _drop_page_scans(page: Page) -> None:
    """Drop a page-sized scan once its text has been read."""
    area = page.width * page.height
    if area <= 0:
        return
    page.images = [image for image in page.images if image.width * image.height <= area * _SCAN_AREA]


def _span_from_item(item) -> Span | None:
    text = str(_field(item, "text") or "")
    if _field(item, "trailing_space_generated") and text and not text.endswith(" "):
        text += " "
    if not text.strip():
        return None
    try:
        x = float(_field(item, "x"))
        y = float(_field(item, "y"))
        width = float(_field(item, "width"))
        height = float(_field(item, "height"))
    except (TypeError, ValueError):
        return None
    if width <= 0 or height <= 0:
        return None
    size = _font_size(item, height)
    origin_y = y + size * 0.9
    step = width / len(text)
    chars = [(ch, x + index * step, x + (index + 1) * step, y) for index, ch in enumerate(text)]
    return Span(
        text=text,
        size=size,
        style=_style(item),
        color=0,
        x0=x,
        x1=x + width,
        origin_y=origin_y,
        chars=chars,
    )


def _font_size(item, height: float) -> float:
    raw = _field(item, "font_size")
    try:
        size = float(raw)
    except (TypeError, ValueError):
        size = 0.0
    if size <= 0:
        size = height * 0.9
    return max(size, 1.0)


def _style(item) -> Style:
    name = _field(item, "font_name") or ""
    return style_from_font_name(str(name))


def _field(item, name: str):
    if isinstance(item, dict):
        return item.get(name)
    return getattr(item, name, None)


def _body_items(source):
    """Drop a running head and a page number LiteParse already classified."""
    items = list(getattr(source, "text_items", None) or [])
    if not items:
        return items
    chrome = _chrome_indexes(source, len(items))
    return [
        item
        for index, item in enumerate(items)
        if index not in chrome and not _unsure(item)
    ]


def _chrome_indexes(source, count: int) -> set[int]:
    chosen: set[int] = set()
    for block in getattr(source, "blocks", None) or []:
        if getattr(block, "kind", None) not in _CHROME:
            continue
        indexes = getattr(block, "text_item_indices", None) or []
        if indexes:
            for index in indexes:
                try:
                    number = int(index)
                except (TypeError, ValueError):
                    continue
                if 0 <= number < count:
                    chosen.add(number)
            continue
        box = getattr(block, "bbox", None)
        if box is None:
            continue
        for index, item in enumerate(source.text_items):
            if _item_in_box(item, box):
                chosen.add(index)
    return chosen


def _unsure(item) -> bool:
    raw = _field(item, "confidence")
    if raw is None:
        return False
    try:
        score = float(raw)
    except (TypeError, ValueError):
        return False
    if score < _MIN_CONFIDENCE:
        return True
    # A one-word misread on a figure ("DODD" at 0.60). Prose on these scans sits higher.
    text = str(_field(item, "text") or "").strip()
    return score < 0.75 and " " not in text and 3 <= len(text) <= 8


def _item_in_box(item, box) -> bool:
    try:
        x = float(_field(item, "x"))
        y = float(_field(item, "y"))
        width = float(_field(item, "width"))
        height = float(_field(item, "height"))
    except (TypeError, ValueError):
        return False
    center_x = x + width / 2
    center_y = y + height / 2
    return box.x <= center_x <= box.x + box.width and box.y <= center_y <= box.y + box.height


def refine_ocr_lines(pages: list[Page], body: float) -> None:
    """Quiet OCRia size noise, and mark a statement as code.

    The model names every face "OCR" and moves the point size by a couple of
    points. A full line near the body size is body text. A short line set in
    from the right margin keeps its size, so a section heading still stands
    out. A statement such as ``void draw();`` has no monospace face to go on.
    """
    if body <= 0:
        return
    band = max(3.6, body * 0.34)
    for page in pages:
        if not page.ocr:
            continue
        lines = [line for line in page.lines if line.text and not line.ornament]
        long_rights = [line.x1 for line in lines if len(line.text) >= 55]
        body_right = statistics.median(long_rights) if long_rights else page.width * 0.8
        for line in lines:
            text = line.text.strip()
            # A wrapped word the model sized up is still the same sentence.
            if text[:1].islower() and body < line.size <= body * 1.65:
                for span in line.spans:
                    span.size = body
            elif not _keeps_ocr_size(line, body, body_right) and abs(line.size - body) <= band:
                for span in line.spans:
                    span.size = body
            _mark_statement(line)
        # The first line of a wrapped sentence can sit above the noise band
        # and still look like a short heading. The next line gives it away.
        for index, line in enumerate(lines):
            if line.size <= body + 0.4 or line.size >= body * 1.7:
                continue
            text = line.text.strip()
            if not text or text[-1] in "?!":
                continue
            # A long sentence is body text. A short "Note." can still be a heading.
            if text[-1] == ".":
                if len(text.split()) > 6:
                    for span in line.spans:
                        span.size = body
                continue
            nxt = next((cand for cand in lines[index + 1 :] if cand.text.strip()), None)
            if nxt is None or not nxt.text.strip()[:1].islower():
                continue
            if nxt.y0 - line.y1 > max(body * 0.8, 10):
                continue
            for span in line.spans:
                span.size = body


def _keeps_ocr_size(line: Line, body: float, body_right: float) -> bool:
    if line.size >= body * 1.7:
        return True
    if line.size < body + 0.8:
        return False
    text = line.text.strip()
    words = text.split()
    if not words or len(words) > 16 or len(text) > 90:
        return False
    # A section heading may end in "?" or "!". A wrapped sentence ends in a stop.
    if text[-1] in ".,;:":
        return False
    if text[0].islower():
        return False
    return body_right - line.x1 >= max(28.0, body * 2.2)


def _mark_statement(line: Line) -> None:
    text = line.text.strip()
    if not text or len(text) > 140 or len(text.split()) > 14:
        return
    if not _STATEMENT.fullmatch(text):
        return
    if "(" not in text and "{" not in text and not text.endswith("}"):
        return
    for span in line.spans:
        span.style = replace(span.style, mono=True)
