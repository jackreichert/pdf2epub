"""Turn ordered lines and images into typed blocks."""

from __future__ import annotations

import re

from pdf2epub_lib.joins import absorb_split_pulls, merge_text_blocks, rejoin_pull_quotes
from pdf2epub_lib.layout import body_margin, group_lines, order_items
from pdf2epub_lib.model import Block, Line, Page
from pdf2epub_lib.text import _first_letter, color_distance, ends_sentence, join_line_pieces, pieces_text

def _emphasis_ratios(group: list[Line]) -> tuple[float, float]:
    italic_letters = 0
    small_letters = 0
    letter_count = 0
    for line in group:
        for span in line.spans:
            count = sum(1 for ch in span.text if ch.isalpha())
            letter_count += count
            if span.style.italic:
                italic_letters += count
            if span.style.smallcaps:
                small_letters += count
    if not letter_count:
        return 0.0, 0.0
    return italic_letters / letter_count, small_letters / letter_count


def build_blocks(page: Page, body: float, h1_cut: float, body_color: int, image_names: dict[int, str]) -> list[Block]:
    margin = body_margin(page.lines, body)
    ordered = order_items(page.lines, page.width)
    text_lines = [item for item in ordered if not getattr(item, "is_image", False)]
    groups = group_lines(text_lines, margin, body)
    blocks: list[Block] = []
    for group in groups:
        pieces = join_line_pieces([line.pieces for line in group])
        text = pieces_text(pieces)
        if not text and not any(line.ornament for line in group):
            continue
        italic_ratio, smallcaps_ratio = _emphasis_ratios(group)
        kind = classify_group(group, text, body, h1_cut)
        color = group[0].spans[0].color if group[0].spans else 0
        delta = group[0].x0 - margin
        blocks.append(
            Block(
                kind=kind,
                pieces=pieces if text else [],
                size=group[0].size,
                page=page.number,
                y0=min(line.y0 for line in group),
                y1=max(line.y1 for line in group),
                x0=min(line.x0 for line in group),
                indented=body * 0.45 <= delta <= body * 2.3,
                color=color,
                nlines=len(group),
                italic_ratio=italic_ratio,
                smallcaps_ratio=smallcaps_ratio,
                poster=page.poster,
            )
        )

    placed = place_images(blocks, page, image_names)
    refined = refine_blocks(placed, body_color)
    # A cover drawn as vectors has no text blocks. Keep a poster block so the page
    # still becomes a chapter and the rendered page is written into the book.
    if page.poster and not any(block.poster for block in refined):
        refined.append(
            Block(
                kind="p",
                pieces=[],
                size=0,
                page=page.number,
                y0=0,
                y1=page.height,
                x0=0,
                poster=True,
            )
        )
    return refined


def classify_group(group: list[Line], text: str, body: float, h1_cut: float) -> str:
    if group and all(line.mono for line in group) and not any(line.ornament for line in group):
        return "pre"
    if any(line.ornament for line in group) and len(text) < 2:
        return "scene"
    size = group[0].size
    length = len(text)
    # A clock face or a figure number is not a chapter. A year can be a title.
    if re.fullmatch(r"\d{3,}", text.strip()) and not re.fullmatch(r"(?:19|20)\d{2}", text.strip()):
        return "p"
    # A long deck can be larger than body text. Titles stay within a handful of words.
    if size >= h1_cut and length <= 180 and len(group) <= 6 and len(text.split()) <= 16:
        return "h1"
    if size >= body * 1.18 and length <= 320:
        # A one-line quotation ends a sentence. A section heading does not.
        sentence_quote = ends_sentence(text) and length > 80
        if len(group) >= 3 or length > 120 or sentence_quote:
            return "pull"
        return "h2"
    if size <= body * 0.86 and length <= 260:
        return "small"
    return "p"


def place_images(blocks: list[Block], page: Page, image_names: dict[int, str]) -> list[Block]:
    if page.poster:
        return blocks
    text_lines = [line for line in page.lines if not line.ornament and line.text]
    for image in sorted(page.images, key=lambda img: (img.y0, img.x0)):
        href = image_names.get(image.xref)
        if not href:
            continue
        beside = []
        for line in text_lines:
            overlap = min(image.y1, line.y1) - max(image.y0, line.y0)
            if overlap > 4 and line.x0 >= image.x0 + image.width * 0.45:
                beside.append(line)
        dropcap = False
        target_y = image.y0
        if beside and image.width < page.width * 0.5:
            text_left = min(line.x0 for line in beside)
            if image.x1 <= text_left + 10:
                dropcap = True
                target_y = min(line.y0 for line in beside)
        target = len(blocks)
        for index, block in enumerate(blocks):
            if block.kind == "image":
                continue
            if dropcap and block.y0 - 4 <= target_y <= block.y1 + 4:
                target = index
                break
            if not dropcap and block.y0 >= image.y0 - 6:
                target = index
                break
        blocks.insert(
            target,
            Block(
                kind="image",
                pieces=[],
                size=0,
                page=page.number,
                y0=image.y0,
                y1=image.y1,
                x0=image.x0,
                poster=False,
                image_href=href,
                image_class="dropcap" if dropcap else "",
                alt="",
            ),
        )
    return blocks


def _title_fragment(block: Block) -> bool:
    """One line of a stacked chapter title, not a sentence."""
    if block.kind not in {"h1", "h2"}:
        return False
    text = block.text.strip()
    if not text or text[-1] in ".,;:?!":
        return False
    words = text.split()
    return 1 <= len(words) <= 4 and len(text) <= 32


def _kicker_above_title(previous: Block, block: Block) -> bool:
    """A one-word label such as ARTICLE sits above the title. It is not a title line."""
    text = previous.text.strip()
    if re.match(r"(chapter|part|section|appendix)\b", text, re.I):
        return True
    return len(text.split()) == 1 and len(text) < 12 and len(block.text.split()) >= 3


def _title_stack(previous: Block, block: Block) -> bool:
    """Short display lines piled a few points apart are one wrapped title.

    OCRia sizes the lines of one title a few points apart, so the smaller
    line is an h2 or stays just under the chapter cutoff.
    """
    if previous.page != block.page or previous.kind not in {"h1", "h2"}:
        return False
    # A title already joined from short lines can take another short line.
    # A finished one-line heading cannot.
    if not _title_fragment(block):
        return False
    if previous.nlines < 2 and not _title_fragment(previous):
        return False
    if block.y0 - previous.y1 > 10:
        return False
    larger = max(previous.size, block.size)
    smaller = min(previous.size, block.size)
    if larger < 18 or smaller < larger * 0.65:
        return False
    return not _kicker_above_title(previous, block)


def _wrapped_title_tail(block: Block) -> bool:
    """The next line of a wrapped title is short, or it continues in lowercase."""
    text = block.text.strip()
    if not text:
        return False
    if text[:1].islower():
        return True
    return len(text.split()) <= 3 or len(text) <= 24


def _same_heading(previous: Block, block: Block) -> bool:
    """Two display lines are one wrapped title.

    A printed face matches within a point. OCRia can report the second line
    several points smaller, while its top still sits on the line above.
    Two long statements whose boxes overlap stay separate headings.
    """
    gap = block.y0 - previous.y1
    if abs(block.size - previous.size) < 1.2 and gap < max(block.size * 0.85, 8):
        return True
    if gap > 6 or abs(block.size - previous.size) > max(6.0, previous.size * 0.22):
        return False
    return _wrapped_title_tail(block)


def _stack_headings(blocks: list[Block]) -> list[Block]:
    merged: list[Block] = []
    for block in blocks:
        if (
            block.kind in {"h1", "h2"}
            and re.match(r"by\b", block.text.strip(), re.I)
            and len(block.text.split()) <= 8
            and len(block.text) < 80
        ):
            block.kind = "byline"
        same_face = bool(merged) and (
            block.kind == "h1"
            and merged[-1].kind == "h1"
            and block.page == merged[-1].page
            and _same_heading(merged[-1], block)
        )
        if same_face or (merged and _title_stack(merged[-1], block)):
            # "ARTICLE" above the real title is a kicker, not the first line of the title.
            if same_face and len(merged[-1].text.split()) <= 2 and len(merged[-1].text) < 18 and len(block.text.split()) >= 3:
                merged[-1].kind = "kicker"
            else:
                size = max(merged[-1].size, block.size)
                merged[-1] = merge_text_blocks(merged[-1], block, " ")
                merged[-1].size = size
                if size >= 18:
                    merged[-1].kind = "h1"
                continue
        merged.append(block)
    return merged


def _text_neighbor(blocks: list[Block], start: int, step: int) -> Block | None:
    index = start + step
    while 0 <= index < len(blocks):
        if blocks[index].kind not in {"image", "scene", "empty"}:
            return blocks[index]
        index += step
    return None


def _label_roles(blocks: list[Block], body_color: int) -> None:
    for index, block in enumerate(blocks):
        nxt = _text_neighbor(blocks, index, 1)
        prev = _text_neighbor(blocks, index, -1)
        colored = color_distance(block.color, body_color) > 90 and body_color != 0
        if block.kind == "h2" and nxt and nxt.kind == "h1" and len(block.text) < 90:
            block.kind = "byline" if (block.smallcaps_ratio > 0.5 or colored) else "kicker"
        elif block.kind == "h2" and prev and prev.kind == "h1" and len(block.text) < 180 and block.nlines <= 4:
            block.kind = "deck"
        elif block.kind == "pull" and prev and prev.kind == "h1" and block.nlines <= 5:
            block.kind = "deck"
        elif (
            block.kind == "h2"
            and prev
            and prev.kind in {"h1", "deck"}
            and re.match(r"by\b", block.text.strip(), re.I)
            and len(block.text) < 90
        ):
            block.kind = "byline"
        elif block.kind == "small":
            # Neighbors skip image blocks, so a credit under a picture stays a note.
            block.kind = "note"


def _drop_edge_scenes(blocks: list[Block]) -> list[Block]:
    collapsed: list[Block] = []
    for block in blocks:
        if block.kind == "scene" and (not collapsed or collapsed[-1].kind == "scene"):
            if collapsed and collapsed[-1].kind == "scene":
                continue
            if not collapsed:
                continue
        collapsed.append(block)
    while collapsed and collapsed[-1].kind == "scene":
        collapsed.pop()
    return collapsed


def _coalesce_code(blocks: list[Block]) -> list[Block]:
    """Join consecutive code lines into one preformatted block, keeping the indent."""
    merged: list[Block] = []
    index = 0
    while index < len(blocks):
        block = blocks[index]
        if block.kind != "pre":
            merged.append(block)
            index += 1
            continue
        run = [block]
        index += 1
        while index < len(blocks):
            nxt = blocks[index]
            prev = run[-1]
            if nxt.kind != "pre" or nxt.page != prev.page or nxt.y0 + 2 < prev.y0:
                break
            if nxt.y0 - prev.y0 > max(prev.size * 3.2, 22):
                break
            run.append(nxt)
            index += 1
        merged.append(_code_block(run))
    return merged


def _code_block(run: list[Block]) -> Block:
    base = min(block.x0 for block in run)
    cell = max(run[0].size * 0.6, 1)
    pieces: list[tuple] = []
    for offset, block in enumerate(run):
        cells = int(round((block.x0 - base) / cell))
        cells = max(0, min(cells, 32))
        if offset and pieces:
            style, text = pieces[-1]
            pieces[-1] = (style, text + "\n")
        if cells and block.pieces:
            pieces.append((block.pieces[0][0], " " * cells))
        pieces.extend(block.pieces)
    head = run[0]
    return Block(
        kind="pre",
        pieces=pieces,
        size=head.size,
        page=head.page,
        y0=min(block.y0 for block in run),
        y1=max(block.y1 for block in run),
        x0=base,
        nlines=sum(block.nlines for block in run),
    )


def refine_blocks(blocks: list[Block], body_color: int) -> list[Block]:
    stacked = _stack_headings(blocks)
    _label_roles(stacked, body_color)
    trimmed = _drop_edge_scenes(stacked)
    return _coalesce_code(rejoin_pull_quotes(absorb_split_pulls(attach_drop_caps(trimmed))))


def attach_drop_caps(blocks: list[Block]) -> list[Block]:
    """A one-letter display initial belongs to the paragraph beside it."""
    index = 0
    while index < len(blocks) - 1:
        block = blocks[index]
        nxt = blocks[index + 1]
        letter = block.text.strip()
        if (
            len(letter) == 1
            and letter.isalpha()
            and nxt.kind == "p"
            and nxt.pieces
            and block.size >= max(nxt.size * 2, 1)
        ):
            head = _first_letter(nxt.text)
            if head.islower() and letter.upper() not in {"A", "I"}:
                style, text = nxt.pieces[0]
                nxt.pieces = [(style, letter + text.lstrip())] + list(nxt.pieces[1:])
            else:
                nxt.pieces = join_line_pieces([block.pieces, nxt.pieces])
            del blocks[index]
            continue
        index += 1
    return blocks
