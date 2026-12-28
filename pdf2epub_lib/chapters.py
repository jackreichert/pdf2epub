"""Choose chapter breaks and titles from bookmarks and headings."""

from __future__ import annotations

import re
from collections import Counter

from pdf2epub_lib.model import Block, Chapter, Page
from pdf2epub_lib.text import junk_metadata, smart_case

def page_has_h1(blocks: list[Block], h1_cut: float) -> bool:
    """A wrapped title can sit just under the single-line cutoff."""
    return any(
        block.kind == "h1"
        and (block.size >= h1_cut - 0.2 or (block.nlines >= 2 and block.size >= h1_cut * 0.9))
        for block in blocks
    )


def chapter_body_chars(blocks: list[Block]) -> int:
    return sum(len(block.text) for block in blocks if block.kind in {"p", "pull", "note", "pre"})


def _outline_adds_a_qualifier(outline: str, visual: str) -> bool:
    return bool(outline and visual and visual.casefold() in outline.casefold() and len(visual) + 1 < len(outline))


def _generic_outline_prefix(outline: str) -> bool:
    return outline.split(":", 1)[0].strip().casefold() in {"article", "chapter"}


def _image_bookmark(title: str) -> bool:
    """A per-page scan export, such as Image 0001.tif or scan 12."""
    text = title.strip()
    if re.search(r"\.(?:tiff?|jpe?g|png|gif|bmp)\b", text, re.I):
        return True
    return bool(re.fullmatch(r"(?:image|img|scan)[ _-]?\d+(?:\.\w+)?", text, re.I))


def _mostly_page_markers(level1: list[tuple[str, int]]) -> bool:
    """Drop an outline only when it is a list of scan files, not artboard chapter names."""
    markers = sum(1 for title, _page in level1 if _scan_page_name(title) or _image_bookmark(title))
    return markers * 5 >= len(level1) * 4


def _scan_page_name(title: str) -> bool:
    """A bookmark that is only a scan file stem, such as independent71newy_0889."""
    text = title.strip()
    if not text or " " in text:
        return False
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9]*[_-][A-Za-z0-9_-]+", text):
        return False
    return any(ch.isdigit() for ch in text)


def outline_is_filename(title: str) -> bool:
    """Artboard names exported as bookmarks, not titles a reader would see."""
    text = title.strip()
    if not text or junk_metadata(text):
        return True
    if _image_bookmark(text):
        return True
    if re.search(r"\bv\.?\s*f\b|\bbody\b|\(\d+\)", text, re.I):
        return True
    if re.search(r"[-_]cover\b", text, re.I):
        return True
    if " " not in text and ("-" in text or "_" in text):
        return True
    return False


# A level-1 bookmark longer than this is split at its level-2 children.
_LONG_OUTLINE_SPAN = 60


def outline_starts(doc) -> dict[int, str]:
    toc = doc.get_toc() or []
    entries: list[tuple[int, str, int]] = []
    for item in toc:
        if len(item) < 3 or not item[1] or not item[2]:
            continue
        entries.append((int(item[0]), str(item[1]).strip(), int(item[2])))
    level1 = [(title, page) for level, title, page in entries if level == 1]
    # A scan often bookmarks every page with a file name. A few real titles
    # still count; a dump of file names does not.
    if level1 and _mostly_page_markers(level1):
        return {}
    distinct = {page for _title, page in level1}
    if len(distinct) < 2:
        chosen = [(title, page) for level, title, page in entries if level <= 2]
        distinct = {page for _title, page in chosen}
        if len(distinct) < 2:
            return {}
        starts: dict[int, str] = {}
        for title, page in chosen:
            starts.setdefault(page, title)
        return starts

    ordered = sorted(level1, key=lambda item: item[1])
    page_count = int(getattr(doc, "page_count", 0) or 0)
    chosen_pages: list[tuple[str, int]] = []
    used: set[str] = set()
    for title, page in ordered:
        label = title
        if label.casefold() in used:
            children_here = [child for level, child, child_page in entries if level == 2 and child_page == page]
            if children_here:
                label = children_here[0]
        used.add(label.casefold())
        chosen_pages.append((label, page))
    _split_long_outline_spans(entries, ordered, page_count, used, chosen_pages)
    starts = {}
    for title, page in chosen_pages:
        starts.setdefault(int(page), title)
    return starts


def _split_long_outline_spans(
    entries: list[tuple[int, str, int]],
    ordered: list[tuple[str, int]],
    page_count: int,
    used: set[str],
    chosen_pages: list[tuple[str, int]],
) -> None:
    """A level-1 bookmark longer than 60 pages starts chapters at its level-2 children."""
    for index, (title, start) in enumerate(ordered):
        end = ordered[index + 1][1] if index + 1 < len(ordered) else (page_count + 1 if page_count else start)
        if end - start <= _LONG_OUTLINE_SPAN:
            continue
        parent_head = title.split(":", 1)[0].strip()
        for level, child, child_page in entries:
            if level != 2 or not (start < child_page < end):
                continue
            label = child
            # A parent that already has a qualifier, or a repeated child, keeps the parent name.
            if parent_head and (":" in title or label.casefold() in used):
                prefixed = f"{parent_head}: {child}"
                if prefixed.casefold() != title.casefold():
                    label = prefixed
            if label.casefold() in used:
                label = f"{title}: {child}"
            used.add(label.casefold())
            chosen_pages.append((label, child_page))


def _page_groups(pages: list[Page], h1_pages: set[int]) -> list[list[Page]]:
    raw: list[list[Page]] = []
    current: list[Page] = []
    for page in pages:
        if page.number in h1_pages and current:
            raw.append(current)
            current = []
        current.append(page)
    if current:
        raw.append(current)
    return raw


def _heading_key(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower())


def _fold_logo_pages(
    raw_chapters: list[Chapter],
    h1_counts: Counter[str],
    pages: list[Page],
    page_blocks: dict[int, list[Block]],
) -> list[Chapter]:
    assembled: list[Chapter] = []
    held: list[Block] = []
    for chapter in raw_chapters:
        titles = [_heading_key(block.text) for block in chapter.blocks if block.kind == "h1"]
        logo = bool(titles) and all(h1_counts[title] >= 2 and len(title.split()) <= 3 for title in titles)
        has_body = chapter_body_chars(chapter.blocks) >= 60
        if has_body or chapter.outline_title:
            chapter.blocks = held + chapter.blocks
            held = []
            assembled.append(chapter)
            continue
        if logo and assembled:
            assembled[-1].blocks.extend(chapter.blocks)
        else:
            held.extend(chapter.blocks)
    if held:
        if assembled:
            # A trailing section opener with nothing after it stays with the previous chapter.
            if chapter_body_chars(held) >= 60:
                assembled.append(Chapter(blocks=held))
            else:
                assembled[-1].blocks.extend(held)
        else:
            assembled.append(Chapter(blocks=held))
    if not assembled:
        everything = [block for page in pages for block in page_blocks.get(page.number, [])]
        if everything:
            assembled.append(Chapter(blocks=everything))
    return assembled


def _assign_chapter_title(chapter: Chapter, index: int, pages: list[Page]) -> None:
    starts = index == 1 and bool(pages and chapter.blocks and chapter.blocks[0].page == 1)
    visual = choose_title(chapter.blocks, index, starts_at_front=starts)
    bookmark = chapter.outline_title or ""
    headings = {
        re.sub(r"\s+", " ", block.text).strip().casefold()
        for block in chapter.blocks
        if block.kind in {"h1", "h2"} and not block.poster and block.text.strip()
    }
    # Bookmarks often prefix a label ("Article:") or contain a typo the page title does not.
    if bookmark.lower() in {"cover", "contents", "back cover"}:
        chapter.title = bookmark
    elif (
        bookmark
        and not outline_is_filename(bookmark)
        and bookmark.casefold() in headings
        and not _outline_adds_a_qualifier(bookmark, visual)
    ):
        chapter.title = smart_case(bookmark)
    elif (
        bookmark
        and not outline_is_filename(bookmark)
        and _outline_adds_a_qualifier(bookmark, visual)
        and not _generic_outline_prefix(bookmark)
    ):
        # "Appendix: Performance efficiency" stays qualified. "Article: Title" does not.
        chapter.title = smart_case(bookmark)
    elif visual and (len(visual.split()) >= 2 or outline_is_filename(bookmark)):
        chapter.title = smart_case(visual)
    else:
        chapter.title = smart_case(bookmark) if bookmark else visual


def split_chapters(pages: list[Page], page_blocks: dict[int, list[Block]], h1_cut: float, outline: dict[int, str]) -> list[Chapter]:
    h1_pages = set(outline) if outline else {
        page.number for page in pages if page_has_h1(page_blocks.get(page.number, []), h1_cut)
    }
    h1_counts: Counter[str] = Counter()
    raw_chapters: list[Chapter] = []
    for group in _page_groups(pages, h1_pages):
        blocks: list[Block] = []
        for page in group:
            blocks.extend(page_blocks.get(page.number, []))
        for block in blocks:
            if block.kind == "h1":
                h1_counts[_heading_key(block.text)] += 1
        raw_chapters.append(Chapter(blocks=blocks, outline_title=outline.get(group[0].number, "")))
    assembled = _fold_logo_pages(raw_chapters, h1_counts, pages, page_blocks)
    for index, chapter in enumerate(assembled, start=1):
        _assign_chapter_title(chapter, index, pages)
    return [chapter for chapter in assembled if chapter_visible(chapter)]


def choose_title(blocks: list[Block], index: int, starts_at_front: bool) -> str:
    if starts_at_front and any(block.poster for block in blocks):
        article = [
            block
            for block in blocks
            if block.kind == "h1" and not block.poster and len(block.text.split()) > 3
        ]
        if not article:
            return "Cover"
    seen: list[Block] = []
    for block in blocks:
        if block.kind == "h1" and block.text.strip():
            seen.append(block)
        elif block.kind in {"p", "pull"} and len(block.text) > 80 and seen:
            break
    if seen:
        titled = [block for block in seen if len(block.text.split()) >= 2] or seen
        best = max(titled, key=lambda block: (block.size, -len(block.text)))
        return re.sub(r"\s+", " ", best.text).strip()[:180]
    for block in blocks:
        if block.kind in {"h1", "h2"} and block.text.strip():
            return re.sub(r"\s+", " ", block.text).strip()[:180]
    return "Cover" if starts_at_front else f"Chapter {index}"


def chapter_visible(chapter: Chapter) -> bool:
    return any(block.kind != "scene" and (block.text.strip() or block.image_href or block.poster) for block in chapter.blocks)


def _cover_text(line) -> str:
    return smart_case(re.sub(r"\s+", " ", line.text).strip())


def _front_lines(page: Page) -> list:
    return [line for line in page.lines if len(line.text.strip()) >= 3 and not line.ornament]


def _is_chapter_opener(lines) -> bool:
    """The first chapter heading is not the book's title."""
    head = max(lines, key=lambda line: line.size)
    return bool(re.match(r"(chapter|part)\s+\w+", head.text.strip(), re.I))


def _is_front_label(lines) -> bool:
    """A preface or introduction page is not the title page."""
    head = max(lines, key=lambda line: line.size)
    return bool(
        re.fullmatch(
            r"(preface|foreword|introduction|acknowledgements?|acknowledgments?)",
            head.text.strip(),
            re.I,
        )
    )


def _is_contents_page(lines) -> bool:
    """A contents page is not the title page, even when its heading is large."""
    if any(re.fullmatch(r"contents", line.text.strip(), re.I) and line.size >= 14 for line in lines):
        return True
    leaders = sum(1 for line in lines if re.search(r"\.{3,}\s*\d{1,4}\s*$", line.text))
    return leaders >= 5


def _reading_order(pages: list[Page]) -> list:
    """Lines from the title page.

    The first page is often a picture. The title then sits on a later page,
    larger than the half-title. Stop at the contents page.
    """
    best: list = []
    best_size = 0.0
    for page in pages[:8]:
        lines = _front_lines(page)
        if not lines:
            continue
        if _is_contents_page(lines) or _is_chapter_opener(lines) or _is_front_label(lines):
            break
        size = max(line.size for line in lines)
        # A later page of body text is not a title. The first page can be small.
        if page is not pages[0] and size < 18:
            continue
        if size > best_size + 0.6:
            best = lines
            best_size = size
    if not best:
        # A Word export can set the title at body size. Use it when a "By ..."
        # credit sits under that line, and stop before the preface.
        for page in pages[:4]:
            lines = _front_lines(page)
            if not lines or _is_contents_page(lines) or _is_chapter_opener(lines) or _is_front_label(lines):
                continue
            ordered = sorted(lines, key=lambda line: (line.y0, line.x0))
            if len(ordered) <= 24 and any(
                re.match(r"by\s+[A-Za-z]", _cover_text(line), re.I) for line in ordered[:4]
            ):
                return ordered
        return []
    best.sort(key=lambda line: (line.y0, line.x0))
    return best


def _looks_like_byline(text: str) -> bool:
    """A cover credit such as 'Scott Wlaschin' or 'Steve Freeman and Nat Pryce'.

    Three bare words are a subtitle ("Refactoring Test Code"), not a person.
    A third word is a name only when it is an initial ("Robert C. Martin").
    "and" joins two short names, not a phrase ("Design and Deploy ... Software").
    """
    words = re.findall(r"[^\W\d_]+(?:[.'’-][^\W\d_]+)*", text)
    if not words:
        return False
    fillers = {"a", "an", "the", "of", "with", "for", "to", "in", "on", "from", "by"}
    # "Donald A. Norman" uses the initial A. The article "a" is longer than one letter.
    if any(len(word) > 1 and word.casefold() in fillers for word in words):
        return False

    if any(word.casefold() == "and" for word in words):
        # "Principles, Patterns, and Practices" is a list. "Freeman and Pryce" is not.
        if "," in text:
            return False
        sides: list[list[str]] = [[]]
        for word in words:
            if word.casefold() == "and":
                sides.append([])
            else:
                sides[-1].append(word)
        if len(sides) != 2 or not all(1 <= len(side) <= 2 for side in sides):
            return False
        return all(token[:1].isupper() for side in sides for token in side)
    if len(words) == 2:
        return all(word[:1].isupper() for word in words)
    if not 3 <= len(words) <= 4:
        return False
    if not all(word[:1].isupper() for word in words):
        return False
    return any(re.fullmatch(r"[A-Za-z]", word) for word in words)


def _stacked_title_lines(pool, seeds, title_size: float):
    """OCRia jitters a stacked title by a few points. Keep the lines that touch.

    The author sits a gap below that stack, so a similar point size there stays
    a byline.
    """
    chosen = list(seeds)
    changed = True
    while changed:
        changed = False
        top = min(line.y0 for line in chosen)
        bottom = max(line.y1 for line in chosen)
        for line in pool:
            if any(line is item for item in chosen) or line.size < title_size * 0.7:
                continue
            if _looks_like_byline(_cover_text(line)):
                continue
            if line.y0 - bottom <= 8 or top - line.y1 <= 8:
                chosen.append(line)
                changed = True
    chosen.sort(key=lambda line: (line.y0, line.x0))
    return chosen


def _cover_parts(pages: list[Page]) -> tuple[str, str, str, bool]:
    """Title, subtitle, byline, and whether the title used more than one line."""
    ordered = _reading_order(pages)
    if not ordered:
        return "", "", "", False
    # A long "By First Last, ..." credit is the author even at title size.
    # "by Tests" is the last line of a stacked title, not that credit.
    by_at = next(
        (
            index
            for index, line in enumerate(ordered)
            if re.match(r"by\s+\S", _cover_text(line), re.I) and len(_cover_text(line).split()) >= 4
        ),
        None,
    )
    title_pool = ordered[:by_at] if by_at else ordered
    if not title_pool:
        title_pool = ordered
    title_size = max(line.size for line in title_pool)
    title_lines = [line for line in title_pool if abs(line.size - title_size) <= 0.6]
    source = next(
        (page for page in pages if any(line is ordered[0] for line in page.lines)),
        None,
    )
    if source is not None and source.ocr:
        title_lines = _stacked_title_lines(title_pool, title_lines, title_size)
    # "grokking" can sit above the larger word "Simplicity". Keep that lead-in.
    title_top = min(line.y0 for line in title_lines)
    kickers = [
        line
        for line in title_pool
        if line not in title_lines
        and line.y1 <= title_top + 2
        and title_top - line.y1 <= max(title_size * 1.2, 28)
        and line.size >= title_size * 0.55
    ]
    # The same display line can be listed twice. Keep each wording once.
    title_words: list[str] = []
    for line in kickers:
        text = _cover_text(line)
        if text and text not in title_words and not _looks_like_byline(text):
            title_words.append(text)
    for line in title_lines:
        text = _cover_text(line)
        if text and text not in title_words:
            title_words.append(text)
    title = " ".join(title_words).strip()
    title_bottom = max(line.y1 for line in title_lines)
    author = ""
    author_line = None
    previous = None
    floor = max(9.0, title_size * 0.2)
    for line in ordered:
        if line in title_lines or line.y0 < title_bottom - 2:
            continue
        text = _cover_text(line)
        # A long same-size "By ..." credit is the author. "by Tests" stays in the title.
        same_size_byline = bool(re.match(r"by\s+\S", text, re.I) and len(text.split()) >= 4)
        if line.size < floor or (line.size >= title_size - 0.4 and not same_size_byline):
            previous = line
            continue
        # The second line of a subtitle is the same size as the first. A byline
        # is a smaller line, or the first line under the title.
        wrapped_subtitle = (
            previous is not None
            and previous not in title_lines
            and abs(line.size - previous.size) <= 0.6
        )
        if _looks_like_byline(text) and not wrapped_subtitle:
            names = [text]
            cursor = line
            for follow in ordered[ordered.index(line) + 1:]:
                if follow.y0 - cursor.y0 > max(cursor.size * 1.6, 8):
                    break
                if abs(follow.size - line.size) > 0.6:
                    break
                follow_text = _cover_text(follow)
                if not _looks_like_byline(follow_text):
                    break
                names.append(follow_text)
                cursor = follow
                if len(names) >= 8:
                    break
            author = ", ".join(names)
            author_line = line
            break
        if author_line is None and re.match(r"by\s+\S", text, re.I):
            # "by Martin Fowler, Kent Beck..." can wrap onto the next line.
            parts = [text]
            cursor = line
            for follow in ordered[ordered.index(line) + 1:]:
                if follow.y0 - cursor.y0 > max(cursor.size * 1.6, 8):
                    break
                if abs(follow.size - line.size) > 0.6:
                    break
                parts.append(_cover_text(follow))
                cursor = follow
                if len(parts) >= 3:
                    break
            credit = re.sub(r"^\s*by\s+", "", " ".join(parts), flags=re.I)
            credit = re.sub(r"\s*\([^)]*\)", "", credit)
            credit = re.sub(r"\s+", " ", credit).strip(" ,")
            if credit:
                author = credit
                author_line = line
                break
        previous = line
    subtitle = ""
    if author_line is not None:
        between = [
            line
            for line in ordered
            if line not in title_lines
            and title_bottom - 2 <= line.y0 < author_line.y0
            and line.size >= title_size * 0.4
        ]
        if between:
            # A smaller series label under the subtitle is not part of it.
            cap = max(line.size for line in between)
            between = [line for line in between if line.size >= cap - 0.6]
        subtitle = " ".join(_cover_text(line) for line in between).strip()
    return title, subtitle, author, len(title_words) > 1


def infer_cover_author(pages: list[Page]) -> str:
    """The name under the title when the PDF metadata has no author.

    A scanned cover can miss the display title and still show the byline.
    When the page we trust for the title has no byline, use a large credit
    on an earlier front page.
    """
    author = _cover_parts(pages)[2]
    if author:
        return author
    for page in pages[:8]:
        lines = _front_lines(page)
        if not lines:
            continue
        if _is_contents_page(lines) or _is_chapter_opener(lines) or _is_front_label(lines):
            break
        size = max(line.size for line in lines)
        if size < 18:
            continue
        for line in lines:
            if not (size * 0.7 <= line.size <= size - 0.6):
                continue
            text = _cover_text(line)
            if _looks_like_byline(text):
                return text
    return ""


def choose_author(meta_author: str | None, cover_author: str | None) -> str:
    """Prefer the cover when metadata is missing or a single placeholder token.

    "Kent Beck" is a name. "TheDark" and "nobody" are not. A one-word metadata
    value loses to a cover byline, and stays when the cover has no byline.
    """
    meta = (meta_author or "").strip()
    cover = (cover_author or "").strip()
    if junk_metadata(meta):
        meta = ""
    if cover and (not meta or " " not in meta):
        return cover
    return meta


def infer_book_title(pages: list[Page], meta_title: str | None) -> str:
    if not junk_metadata(meta_title):
        return meta_title.strip()
    title, subtitle, author, multi_line = _cover_parts(pages)
    if not title:
        return "Untitled"
    if subtitle and len(subtitle.split()) <= 18:
        return f"{title}: {subtitle}"[:180]
    # A byline is already the author. Do not paste it onto the title.
    if subtitle or multi_line or author:
        return title
    ranked = sorted(_reading_order(pages), key=lambda line: line.size, reverse=True)
    chosen: list[str] = []
    for line in ranked:
        text = _cover_text(line)
        if not text or text in chosen:
            continue
        if chosen and _looks_like_byline(text):
            continue
        chosen.append(text)
        if len(chosen) == 2:
            break
    if len(chosen) == 2 and len(chosen[1].split()) <= 6:
        return f"{chosen[0]}: {chosen[1]}"
    return title
