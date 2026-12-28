"""Tests for the PDF-to-EPUB conversion helpers and a small synthetic book."""

import sys
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace

import pymupdf as fitz

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pdf2epub as p2e


class TextTests(unittest.TestCase):
    def test_dehyphenates_a_wrapped_word(self):
        pieces = p2e.join_line_pieces(
            [
                [(p2e.Style(), "The disappoint-")],
                [(p2e.Style(), "ments continued.")],
            ]
        )
        self.assertEqual(p2e.pieces_text(pieces), "The disappointments continued.")

    def test_keeps_a_hyphen_before_a_capital(self):
        pieces = p2e.join_line_pieces(
            [
                [(p2e.Style(), "pro-")],
                [(p2e.Style(), "Israel politics")],
            ]
        )
        self.assertEqual(p2e.pieces_text(pieces), "pro-Israel politics")

    def test_keeps_a_hyphen_inside_a_compound(self):
        pieces = p2e.join_line_pieces(
            [
                [(p2e.Style(), "the behind-")],
                [(p2e.Style(), "the-scenes plumbing")],
            ]
        )
        self.assertEqual(p2e.pieces_text(pieces), "the behind-the-scenes plumbing")

    def test_ends_sentence(self):
        self.assertFalse(p2e.ends_sentence("Paul Samuelson"))
        self.assertTrue(p2e.ends_sentence("ebbs of our influence."))
        self.assertTrue(p2e.ends_sentence("time.”"))

    def test_letterspacing_uses_wider_gaps_as_word_spaces(self):
        # Letters are 10 units apart inside a word and 22 apart between words.
        chars = []
        x = 0
        for word in ("sapir", "ideas"):
            for ch in word:
                chars.append((ch, float(x), float(x + 6)))
                x += 10
            x += 12
        text = "s a p i r i d e a s"
        collapsed = p2e.collapse_tracked(text, chars, size=20)
        self.assertEqual(collapsed, "sapir ideas")

    def test_font_name_styles(self):
        italic = p2e.style_from_font_name("PYOCNO+PSFournierStd-Italic")
        self.assertTrue(italic.italic)
        self.assertFalse(italic.bold)
        small = p2e.style_from_font_name("PSFournierStdPetit-Regular-SC700")
        self.assertTrue(small.smallcaps)
        bold = p2e.style_from_font_name("BrandonGrotesque-Bold-SC700")
        self.assertTrue(bold.bold)
        self.assertTrue(bold.smallcaps)
        roman = p2e.style_from_font_name("PSFournierStdGrand-Light")
        self.assertFalse(roman.italic)
        self.assertFalse(roman.mono)
        mono = p2e.style_from_font_name("DejaVuSansMono-Bold")
        self.assertTrue(mono.mono)
        self.assertTrue(mono.bold)

    def test_two_columns_read_left_then_right(self):
        lines = []
        for y in range(100, 400, 20):
            lines.append(_line(x0=50, x1=200, y0=y, text=f"L{y}"))
            lines.append(_line(x0=300, x1=450, y0=y, text=f"R{y}"))
        ordered = p2e.order_items(lines, page_width=500)
        texts = [line.text for line in ordered]
        self.assertLess(texts.index("L380"), texts.index("R100"))

    def test_a_margin_label_is_not_a_second_column(self):
        lines = [
            _line(56, 77, 72, "Perl", size=10),
            _line(84, 200, 84, "Without bind parameters:", size=10),
            _mono_line(84, 111, "my $id;", size=10),
            _mono_line(84, 130, "prepare($sql);", size=10),
            _line(56, 75, 328, "PHP", size=10),
            _line(84, 220, 340, "Using MySQL:", size=10),
            _mono_line(84, 366, "$mysqli->query($sql);", size=10),
        ]
        ordered = [line.text for line in p2e.order_items(lines, page_width=425)]
        self.assertLess(ordered.index("Perl"), ordered.index("my $id;"))
        self.assertLess(ordered.index("prepare($sql);"), ordered.index("PHP"))
        self.assertLess(ordered.index("PHP"), ordered.index("$mysqli->query($sql);"))

    def test_a_long_code_line_stays_above_the_next_label(self):
        long_row = "select first_name, last_name from employees where subsidiary_id = 20"
        lines = [
            _line(42, 56, 72, "C#", size=10),
            _line(60, 174, 88, "Without bind parameters:", size=10),
            _mono_line(70, 110, "int subsidiary_id;", size=9.7),
            _mono_line(70, 122, "SqlCommand cmd =", size=9.7),
            _mono_line(70, 140, long_row, size=9.7, space=6),
            _line(42, 68, 200, "Java", size=10),
            _line(60, 174, 220, "Without bind parameters:", size=10),
            _mono_line(70, 250, "int subsidiary_id;", size=9.7),
        ]
        ordered = [line.text for line in p2e.order_items(lines, page_width=425)]
        self.assertLess(ordered.index(long_row), ordered.index("Java"))
        self.assertLess(ordered.index("SqlCommand cmd ="), ordered.index(long_row))

    def test_a_short_outdented_wrap_stays_inside_the_paragraph(self):
        lines = []
        for y in range(80, 160, 16):
            lines.append(_line(60, 400, y, f"Opening line {y}.", size=10))
        lines.append(_line(72, 400, 180, "Because the class is housed in a module in", size=10))
        lines.append(_line(60, 170, 194, "the infrastructure layer.", size=10))
        lines.append(_line(72, 400, 220, "The next paragraph starts here and", size=10))
        lines.append(_line(60, 400, 234, "continues across the full measure.", size=10))
        lines.append(_line(60, 140, 280, "short code;", size=9))
        ordered = p2e.order_items(lines, page_width=460)
        texts = [line.text for line in ordered]
        self.assertLess(texts.index("Because the class is housed in a module in"), texts.index("the infrastructure layer."))
        self.assertLess(texts.index("the infrastructure layer."), texts.index("The next paragraph starts here and"))
        groups = [" ".join(line.text for line in group) for group in p2e.group_lines(ordered, 60, 10)]
        self.assertTrue(any("module in the infrastructure layer." in group for group in groups))

    def test_a_running_head_does_not_block_the_next_page(self):
        style = p2e.Style()

        def block(kind, text, page):
            return p2e.Block(kind, [(style, text)], 10, page, 80, 92, 60)

        pages = [p2e.Page(1, 460, 650, [], []), p2e.Page(2, 460, 650, [], [])]
        page_blocks = {
            1: [block("p", "to translate the Published", 1)],
            2: [
                p2e.Block("note", [(style, "FACTORY ON SERVICE")], 7, 2, 30, 40, 60),
                block("p", "Language integration continues here.", 2),
            ],
        }
        p2e.merge_across_pages(pages, page_blocks, set())
        self.assertIn("Published Language", page_blocks[1][0].text)
        self.assertEqual(page_blocks[2][0].kind, "note")
        self.assertEqual(len(page_blocks[2]), 1)

    def test_contents_entries_stay_separate_paragraphs(self):
        lines = [
            _line(80, 320, 53, "11.4 Code pollution 266", size=11),
            _line(80, 340, 69, "11.5 Mocking concrete classes 268", size=11),
            _line(80, 300, 85, "11.6 Working with time 271", size=11),
            _line(90, 280, 101, "Time as an ambient context 271", size=10),
            _line(90, 200, 113, "dependency 272", size=10),
        ]
        groups = p2e.group_lines(lines, 80, 10)
        texts = [" ".join(line.text for line in group) for group in groups]
        self.assertEqual(texts[0], "11.4 Code pollution 266")
        self.assertEqual(texts[1], "11.5 Mocking concrete classes 268")
        self.assertEqual(texts[2], "11.6 Working with time 271")
        self.assertEqual(texts[3], "Time as an ambient context 271 dependency 272")
        style = p2e.Style()
        blocks = [
            p2e.Block("p", [(style, text)], 11, 1, y, y + 11, 80)
            for text, y in (
                ("11.4 Code pollution 266", 53),
                ("11.5 Mocking concrete classes 268", 69),
                ("Time as an ambient context 271", 101),
                ("dependency 272", 113),
            )
        ]
        joined = [block.text for block in p2e.join_broken_sentences(blocks)]
        self.assertEqual(joined[0], "11.4 Code pollution 266")
        self.assertEqual(joined[1], "11.5 Mocking concrete classes 268")
        self.assertEqual(joined[2], "Time as an ambient context 271 dependency 272")

    def test_a_full_width_lead_stays_above_the_columns(self):
        lines = []
        for y in (80, 100, 120):
            lines.append(_line(x0=40, x1=500, y0=y, text=f"Lead {y} stays above both columns."))
        for y in range(160, 320, 16):
            lines.append(_line(x0=40, x1=250, y0=y, text=f"L{y}"))
            lines.append(_line(x0=270, x1=480, y0=y, text=f"R{y}"))
        texts = [line.text for line in p2e.order_items(lines, page_width=540)]
        self.assertLess(texts.index("Lead 120 stays above both columns."), texts.index("L160"))
        self.assertLess(texts.index("L304"), texts.index("R160"))

    def test_a_sidebar_does_not_split_the_article(self):
        lines = []
        for y in range(100, 500, 16):
            lines.append(_line(x0=40, x1=230, y0=y, text=f"L{y}"))
        for y in range(100, 280, 14):
            lines.append(_line(x0=250, x1=340, y0=y, text=f"S1-{y}"))
            lines.append(_line(x0=360, x1=450, y0=y, text=f"S2-{y}"))
        for y in range(300, 500, 16):
            lines.append(_line(x0=250, x1=460, y0=y, text=f"R{y}"))
        texts = [line.text for line in p2e.order_items(lines, page_width=520)]
        self.assertLess(texts.index("L484"), texts.index("R300"))
        self.assertLess(texts.index("R492"), texts.index("S1-100"))
        self.assertLess(texts.index("S1-268"), texts.index("S2-100"))

    def test_a_third_column_keeps_the_line_above_the_title(self):
        lines = [_line(x0=40, x1=320, y0=70, text="Title stays above the columns", size=22)]
        for y in range(180, 420, 16):
            lines.append(_line(x0=40, x1=180, y0=y, text=f"L{y}"))
            lines.append(_line(x0=200, x1=340, y0=y, text=f"M{y}"))
        # The rail starts beside the title. Its heading overlaps the first body line,
        # so the opening line cannot join that stream.
        lines.append(_line(x0=360, x1=470, y0=100, text="top of the rail"))
        lines.append(_line(x0=360, x1=450, y0=120, text="HEADING", size=18))
        for y in range(136, 420, 16):
            lines.append(_line(x0=360, x1=500, y0=y, text=f"R{y}"))
        texts = [line.text for line in p2e.order_items(lines, page_width=540)]
        self.assertLess(texts.index("Title stays above the columns"), texts.index("L180"))
        self.assertLess(texts.index("L404"), texts.index("M180"))
        self.assertLess(texts.index("M404"), texts.index("top of the rail"))
        self.assertLess(texts.index("top of the rail"), texts.index("HEADING"))
        self.assertLess(texts.index("HEADING"), texts.index("R136"))

    def test_a_column_break_does_not_end_the_sentence(self):
        style = p2e.Style()
        left = p2e.Block(
            kind="p",
            pieces=[(style, "and, as researchers recently discovered")],
            size=9,
            page=3,
            y0=1,
            y1=2,
            x0=40,
        )
        right = p2e.Block(
            kind="p",
            pieces=[(style, "that tracking continues.")],
            size=9,
            page=3,
            y0=1,
            y1=2,
            x0=260,
        )
        joined = p2e.join_broken_sentences([left, right])
        self.assertEqual(len(joined), 1)
        self.assertIn("recently discovered that tracking", joined[0].text)

    def test_a_name_split_across_columns_is_joined(self):
        style = p2e.Style()
        left = p2e.Block("p", [(style, "By law in the United")], 9, 22, 1, 2, 40)
        right = p2e.Block("p", [(style, "States, they have access.")], 9, 22, 1, 2, 200)
        joined = p2e.join_broken_sentences([left, right])
        self.assertEqual(joined[0].text, "By law in the United States, they have access.")

    def test_a_paragraph_break_does_not_join_two_capitalized_lines(self):
        style = p2e.Style()
        blocks = [
            p2e.Block("p", [(style, "– Phil Knight, founder, Nike")], 12, 3, 132, 144, 235),
            p2e.Block("p", [(style, "Finance is nothing more than watching money.")], 12, 3, 168, 180, 72),
        ]
        joined = p2e.join_broken_sentences(blocks)
        self.assertEqual(len(joined), 2)
        self.assertTrue(joined[0].text.endswith("Nike"))

    def test_wrapped_lines_join_until_the_next_paragraph(self):
        style = p2e.Style()

        def para(text, y0):
            return p2e.Block("p", [(style, text)], 12, 4, y0, y0 + 12, 72)

        joined = p2e.join_broken_sentences(
            [
                para("It makes much more sense for a business to", 100),
                para("give its existing customers more of what they want", 124),
                para("instead of starting new", 148),
                para("businesses in another city.", 210),
            ]
        )
        self.assertEqual(len(joined), 2)
        self.assertIn("business to give its existing", joined[0].text)
        self.assertTrue(joined[0].text.endswith("starting new"))
        self.assertTrue(joined[1].text.startswith("businesses"))

    def test_an_indented_quotation_stays_in_the_sentence(self):
        style = p2e.Style()
        blocks = [
            p2e.Block("p", [(style, "must be a philosophy that discerns")], 10, 160, 180, 191, 62),
            p2e.Block("p", [(style, "an organic connection among the experiences.")], 9.5, 160, 212, 222, 74),
        ]
        joined = p2e.join_broken_sentences(blocks)
        self.assertIn("discerns an organic connection", joined[0].text)

    def test_a_price_continues_the_sentence(self):
        style = p2e.Style()
        blocks = [
            p2e.Block("p", [(style, "our monthly expenses are at least")], 12, 6, 338, 350, 72),
            p2e.Block("p", [(style, "$300,000 a month.")], 12, 6, 362, 374, 72),
        ]
        joined = p2e.join_broken_sentences(blocks)
        self.assertIn("at least $300,000", joined[0].text)

    def test_an_indented_wrap_that_starts_lowercase_is_joined(self):
        style = p2e.Style()
        left = p2e.Block("p", [(style, "view themselves as")], 9, 26, 1, 2, 40)
        right = p2e.Block("p", [(style, "working in the gig economy.")], 9, 26, 1, 2, 210, indented=True)
        joined = p2e.join_broken_sentences([left, right])
        self.assertIn("themselves as working", joined[0].text)

    def test_two_pull_quotes_do_not_split_a_sentence(self):
        style = p2e.Style()
        blocks = [
            p2e.Block("p", [(style, "feedback that")], 10, 1, 0, 12, 60),
            p2e.Block("pull", [(style, "A floated sentence.")], 14, 1, 20, 40, 80),
            p2e.Block("pull", [(style, "Another floated sentence.")], 14, 1, 40, 60, 80),
            p2e.Block("p", [(style, "tempers our behavior.")], 10, 1, 70, 90, 60),
        ]
        joined = p2e.rejoin_pull_quotes(blocks)
        self.assertEqual(joined[0].text, "feedback that tempers our behavior.")
        self.assertEqual([block.kind for block in joined[1:]], ["pull", "pull"])

    def test_a_sidebar_does_not_swallow_the_next_page(self):
        style = p2e.Style()

        def block(kind, text, page, x=40):
            return p2e.Block(kind, [(style, text)], 10, page, 0, 12, x)

        pages = [p2e.Page(1, 500, 700, [], []), p2e.Page(2, 500, 700, [], [])]
        page_blocks = {
            1: [
                block("p", "people who were setting", 1),
                block("p", "THE AUTHOR", 1, 260),
                block("h1", "LESLIE K. JOHN", 1, 260),
                block("p", "She writes about its dangers.", 1, 260),
            ],
            2: [
                block("pull", "A QUOTE FROM THE ARTICLE.", 2),
                block("p", "up a digital wallet were offered a service.", 2),
            ],
        }
        p2e.merge_across_pages(pages, page_blocks, set())
        self.assertIn("setting up a digital wallet", page_blocks[1][0].text)
        self.assertEqual(page_blocks[1][2].text, "LESLIE K. JOHN")
        self.assertEqual(page_blocks[2][0].kind, "pull")
        self.assertEqual(len(page_blocks[2]), 1)

    def test_a_pull_quote_page_does_not_split_the_sentence(self):
        style = p2e.Style()

        def block(kind, text, page):
            return p2e.Block(kind, [(style, text)], 10, page, 0, 12, 40)

        pages = [p2e.Page(n, 500, 700, [], []) for n in (1, 2, 3)]
        page_blocks = {
            1: [block("p", "We often don’t get the same rich, visceral feedback that", 1)],
            2: [block("pull", "ONLINE, THE BOUNDARIES ARE BLURRED.", 2)],
            3: [
                block("pull", "IN A STUDY PEOPLE DISCLOSED EMAIL ADDRESSES.", 3),
                block("p", "tempers our behavior in the off-line world.", 3),
            ],
        }
        p2e.merge_across_pages(pages, page_blocks, set())
        self.assertIn("feedback that tempers our behavior", page_blocks[1][0].text)
        self.assertEqual(page_blocks[2][0].kind, "pull")
        self.assertEqual(page_blocks[3][0].kind, "pull")
        self.assertFalse(any(block.text.startswith("tempers") for block in page_blocks[3]))

    def test_a_drop_cap_wrap_is_not_treated_as_two_columns(self):
        lines = []
        for y in range(80, 180, 16):
            lines.append(_line(x0=180, x1=400, y0=y, text=f"wrap {y}"))
        for y in range(180, 500, 16):
            lines.append(_line(x0=60, x1=400, y0=y, text=f"full {y}"))
        ordered = p2e.order_items(lines, page_width=460)
        texts = [line.text for line in ordered]
        self.assertEqual(texts[0], "wrap 80")
        self.assertLess(texts.index("wrap 160"), texts.index("full 180"))

    def test_modest_indent_is_not_an_image_wrap(self):
        prev = _line(x0=72, x1=400, y0=100, text="Previous sentence.")
        indented = _line(x0=86, x1=400, y0=116, text="A new paragraph.")
        wrapped = _line(x0=190, x1=400, y0=116, text="Beside a picture.")
        self.assertTrue(p2e.is_first_line_indent(indented, prev, margin=72, body=11))
        self.assertFalse(p2e.is_first_line_indent(wrapped, prev, margin=72, body=11))

    def test_a_pull_quote_does_not_split_a_sentence(self):
        style = p2e.Style()
        blocks = [
            p2e.Block("p", [(style, "Yet")], 10, 1, 0, 12, 60),
            p2e.Block("pull", [(style, "A sentence repeated from later.")], 14, 1, 20, 50, 80),
            p2e.Block("p", [(style, "when the story continues.")], 10, 1, 60, 80, 60),
        ]
        joined = p2e.rejoin_pull_quotes(blocks)
        self.assertEqual(joined[0].text, "Yet when the story continues.")
        self.assertEqual(joined[1].kind, "pull")
        self.assertEqual(len(joined), 2)

    def test_junk_metadata(self):
        self.assertTrue(p2e.junk_metadata("String_22_USE.indd"))
        self.assertTrue(p2e.junk_metadata(""))
        self.assertFalse(p2e.junk_metadata("Sapir: Influence"))

    def test_ink_gap_is_not_a_word_space(self):
        span = p2e.Span(
            text="",
            size=10,
            style=p2e.Style(),
            color=0,
            x0=0,
            x1=30,
            origin_y=20,
            chars=[("l", 0, 2, 10), ("u", 8, 14, 10)],
        )
        self.assertEqual(p2e.chars_to_text(span), "lu")

    def test_baseline_groups_split_a_wrapped_text_object(self):
        chars = [
            ("T", 10, 22, 128.2),
            ("h", 22, 34, 128.4),
            ("e", 34, 44, 128.2),
            (" ", 360, 368, 128.2),
            ("J", 10, 24, 162.2),
            ("e", 24, 36, 162.4),
        ]
        groups = p2e._baseline_groups(chars, 30)
        self.assertEqual(["".join(item[0] for item in group) for group in groups], ["The ", "Je"])

    def test_same_baseline_keeps_a_closing_paren(self):
        spans = [
            p2e.Span("The Anxiety of ", 30, p2e.Style(), 0, 60.4, 253.7, 152.17),
            p2e.Span("Waning", 30, p2e.Style(), 0, 262.3, 355.4, 152.17),
            p2e.Span("(", 30, p2e.Style(), 0, 253.4, 262.6, 152.47),
            p2e.Span(")", 30, p2e.Style(), 0, 355.1, 364.3, 152.47),
        ]
        grouped = p2e.group_spans(spans)
        self.assertEqual(len(grouped), 1)
        self.assertEqual(p2e.Line(grouped[0]).text, "The Anxiety of (Waning)")

    def test_a_column_gutter_is_not_one_line(self):
        spans = [
            p2e.Span("Left column text", 9, p2e.Style(), 0, 42, 247, 600),
            p2e.Span("Right column text", 9, p2e.Style(), 0, 258, 460, 600.2),
        ]
        grouped = p2e.group_spans(spans)
        self.assertEqual(len(grouped), 2)

    def test_a_display_word_does_not_glue_to_the_deck(self):
        spans = [
            p2e.Span("TRACKED", 192, p2e.Style(), 0, 40, 500, 640),
            p2e.Span("COMPANIES ARE TAKING", 33, p2e.Style(), 0, 43, 500, 642),
        ]
        texts = ["".join(span.text for span in group) for group in p2e.group_spans(spans)]
        self.assertEqual(texts, ["TRACKED", "COMPANIES ARE TAKING"])

    def test_a_wide_gap_on_one_baseline_stays_two_lines(self):
        spans = [
            p2e.Span("Left words", 11, p2e.Style(), 0, 50, 180, 100),
            p2e.Span("Right words", 11, p2e.Style(), 0, 300, 430, 100),
        ]
        grouped = p2e.group_spans(spans)
        self.assertEqual(len(grouped), 2)

    def test_a_space_glyph_is_not_doubled(self):
        spans = [
            p2e.Span("ow", 8.4, p2e.Style(), 0, 175.5, 190.8, 296, chars=[("o", 175.5, 183, 289), ("w", 183, 190.8, 289)], spacewidth=2.3),
            p2e.Span(" ", 12, p2e.Style(), 0, 191.8, 195.2, 296, chars=[(" ", 191.8, 195.2, 289)], spacewidth=3),
            p2e.Span("has", 8.4, p2e.Style(), 0, 199.5, 219.0, 296, chars=[("h", 199.5, 205, 289), ("a", 205, 212, 289), ("s", 212, 219, 289)], spacewidth=2.3),
        ]
        self.assertEqual(p2e.Line(spans).text, "ow has")

    def test_a_positioned_word_gap_becomes_a_space(self):
        spans = []
        x = 72.0
        for word in ("Your", "friendly", "neighborhood"):
            width = len(word) * 6
            spans.append(
                p2e.Span(
                    word,
                    12,
                    p2e.Style(),
                    0,
                    x,
                    x + width,
                    100,
                    chars=[(ch, x + index * 6, x + index * 6 + 5, 90) for index, ch in enumerate(word)],
                    spacewidth=6.67,
                )
            )
            x += width + 3.34
        self.assertEqual(p2e.Line(spans).text, "Your friendly neighborhood")

    def test_a_split_hyphen_stays_inside_the_word(self):
        spans = [
            p2e.Span("twenty", 7.5, p2e.Style(), 0, 10, 40, 100),
            p2e.Span("-", 7.5, p2e.Style(), 0, 41.69, 45, 100),
            p2e.Span("two", 5.2, p2e.Style(), 0, 46.69, 60, 100, spacewidth=1.45),
        ]
        self.assertEqual(p2e.Line(spans).text, "twenty-two")

    def test_a_list_marker_stays_with_its_item(self):
        marker = _line(x0=90, x1=100, y0=100, text="1.", size=12)
        item = _line(x0=108, x1=400, y0=100, text="Get more customers.", size=12)
        body = _line(x0=72, x1=400, y0=130, text="After the list.", size=12)
        ordered = p2e.order_items([item, body, marker], page_width=612)
        self.assertEqual([line.text for line in ordered], ["1. Get more customers.", "After the list."])

    def test_a_word_beside_the_line_joins_it(self):
        word = _line(60, 80, 94, "The", size=10)
        rest = _line(85, 400, 94, "service provides one method.", size=10)
        ordered = p2e.order_items([rest, word], page_width=462)
        self.assertEqual(len(ordered), 1)
        self.assertEqual(ordered[0].text, "The service provides one method.")

    def test_a_wide_page_gutter_is_not_one_line(self):
        left = _line(53, 536, 138, "are almost ruined, the rain falls in, and", size=27)
        right = _line(561, 1048, 134, "religion and its popularity was resuming", size=32)
        ordered = p2e.order_items([left, right], page_width=1116)
        self.assertCountEqual([line.text for line in ordered], [left.text, right.text])

    def test_a_list_number_joins_the_line_beside_it(self):
        number = _line(72, 88, 100, "1.", size=12)
        item = _line(96, 400, 100, "The first item.", size=12)
        ordered = p2e.order_items([number, item], page_width=500)
        self.assertEqual(len(ordered), 1)
        self.assertIn("1.", ordered[0].text)
        self.assertIn("first", ordered[0].text)

    def test_a_repeated_fragment_stays_separate(self):
        left = _line(x0=175, x1=304, y0=100, text="school dragged on — and", size=10)
        right = _line(x0=310, x1=354, y0=100, text="on — and", size=10)
        ordered = p2e.order_items([left, right], page_width=432)
        self.assertEqual(len(ordered), 2)
        self.assertEqual(ordered[0].text, "school dragged on — and")

    def test_an_artboard_bookmark_yields_to_the_printed_title(self):
        style = p2e.Style()
        pages = [p2e.Page(1, 612, 792, [], []), p2e.Page(2, 612, 792, [], [])]
        page_blocks = {
            1: [p2e.Block("p", [], 0, 1, 0, 10, 0, poster=True)],
            2: [p2e.Block("h1", [(style, "Welcome!")], 18, 2, 80, 100, 200)],
        }
        chapters = p2e.split_chapters(
            pages,
            page_blocks,
            18,
            {1: "The-Lost-Chapter-cover", 2: "The Lost Chapter - Intro vF (1)"},
        )
        self.assertEqual([chapter.title for chapter in chapters], ["Cover", "Welcome!"])

    def test_a_long_outline_section_splits_at_its_children(self):
        class Doc:
            page_count = 200

            def get_toc(self):
                return [
                    [1, "Intro", 1],
                    [1, "The pillars of the framework", 5],
                    [2, "Security", 8],
                    [1, "Appendix: Questions and best practices", 45],
                    [2, "Operational excellence", 45],
                    [2, "Security", 90],
                    [2, "Reliability", 130],
                    [1, "Notices", 180],
                ]

        starts = p2e.outline_starts(Doc())
        self.assertNotIn(8, starts)
        self.assertEqual(starts[5], "The pillars of the framework")
        self.assertEqual(starts[45], "Appendix: Questions and best practices")
        self.assertEqual(starts[90], "Appendix: Security")
        self.assertEqual(starts[130], "Appendix: Reliability")
        self.assertEqual(starts[180], "Notices")

    def test_a_repeated_bookmark_uses_the_section_on_that_page(self):
        class Doc:
            page_count = 20

            def get_toc(self):
                return [
                    [1, "AWS Well-Architected Framework", 1],
                    [1, "AWS Well-Architected Framework", 5],
                    [2, "Introduction", 5],
                    [2, "Definitions", 6],
                    [1, "The pillars of the framework", 9],
                ]

        starts = p2e.outline_starts(Doc())
        self.assertEqual(starts[1], "AWS Well-Architected Framework")
        self.assertEqual(starts[5], "Introduction")
        self.assertNotIn(6, starts)

    def test_a_modest_paragraph_gap_starts_a_new_paragraph(self):
        # Wrapped lines are 18pt apart. The next paragraph is only a few points farther.
        texts = [
            "alpha beta gamma",
            "delta epsilon zeta",
            "eta theta iota.",
            "kappa lambda mu",
            "nu xi omicron",
            "pi rho sigma.",
        ]
        lines = []
        y = 100.0
        for index, text in enumerate(texts):
            lines.append(_line(x0=72, x1=480, y0=y, text=text, size=14.4))
            y += 23.8 if index == 2 else 18.0
        groups = p2e.group_lines(lines, margin=72, body=14.4)
        self.assertEqual(len(groups), 2)
        self.assertTrue(groups[0][-1].text.endswith("iota."))
        self.assertTrue(groups[1][0].text.startswith("kappa"))

    def test_normal_leading_stays_one_paragraph(self):
        lines = [_line(x0=72, x1=400, y0=80 + index * 15.5, text=f"wrap line {index} continues", size=10) for index in range(6)]
        groups = p2e.group_lines(lines, margin=72, body=10)
        self.assertEqual(len(groups), 1)

    def test_bullet_items_stay_separate_paragraphs(self):
        lines = [
            _line(x0=120, x1=400, y0=100, text="• First item wraps", size=9.2),
            _line(x0=129, x1=400, y0=112, text="onto the next line.", size=9.2),
            _line(x0=120, x1=400, y0=124, text="• Second item.", size=9.2),
            _line(x0=120, x1=400, y0=140, text="1. A numbered step.", size=9.2),
        ]
        groups = p2e.group_lines(lines, margin=129, body=9.2)
        self.assertEqual(
            [" ".join(line.text for line in group) for group in groups],
            ["• First item wraps onto the next line.", "• Second item.", "1. A numbered step."],
        )

    def test_a_comma_does_not_join_the_next_bullet(self):
        style = p2e.Style()
        blocks = [
            p2e.Block("p", [(style, "• AWS Well-Architected Labs,")], 9.2, 1, 100, 112, 120),
            p2e.Block("p", [(style, "• The Amazon Builders' Library")], 9.2, 1, 124, 136, 120),
        ]
        self.assertEqual(len(p2e.join_broken_sentences(blocks)), 2)

    def test_a_label_does_not_absorb_the_following_sentence(self):
        lines = [
            _line(x0=120, x1=280, y0=100, text="Implementation guidance", size=10),
            _line(x0=120, x1=420, y0=112, text="Each component needs access.", size=9.2),
        ]
        groups = p2e.group_lines(lines, margin=120, body=9.2)
        self.assertEqual([group[0].text for group in groups], ["Implementation guidance", "Each component needs access."])

    def test_a_section_label_is_not_joined_to_the_line_above(self):
        style = p2e.Style()
        blocks = [
            p2e.Block(
                "p",
                [(style, "Level of risk exposed if this best practice is not established: Low")],
                9.2,
                1,
                100,
                112,
                120,
            ),
            p2e.Block("p", [(style, "Implementation guidance")], 10, 1, 112, 124, 120),
        ]
        self.assertEqual(len(p2e.join_broken_sentences(blocks)), 2)

    def test_a_list_does_not_continue_across_the_page_break(self):
        style = p2e.Style()

        def block(text, page):
            return p2e.Block("p", [(style, text)], 9.2, page, 80, 92, 120)

        pages = [p2e.Page(1, 612, 792, [], []), p2e.Page(2, 612, 792, [], [])]
        page_blocks = {
            1: [block("• OPS01-BP02 Evaluate internal customer needs (p. 51)", 1)],
            2: [block("• OPS01-BP03 Evaluate governance requirements (p. 52)", 2)],
        }
        p2e.merge_across_pages(pages, page_blocks, set())
        self.assertTrue(page_blocks[1][0].text.startswith("• OPS01-BP02"))
        self.assertTrue(page_blocks[2][0].text.startswith("• OPS01-BP03"))

    def test_a_sentence_continues_onto_the_next_page(self):
        style = p2e.Style()

        def block(text, page):
            return p2e.Block("p", [(style, text)], 9.2, page, 80, 92, 120)

        pages = [p2e.Page(1, 612, 792, [], []), p2e.Page(2, 612, 792, [], [])]
        page_blocks = {
            1: [block("If your application", 1)],
            2: [block("relies on external dependencies like DNS.", 2)],
        }
        p2e.merge_across_pages(pages, page_blocks, set())
        self.assertIn("application relies on external", page_blocks[1][0].text)
        self.assertEqual(page_blocks[2], [])

    def test_a_page_join_skips_an_empty_page_and_a_caption_only_page(self):
        style = p2e.Style()

        def block(kind, text, page):
            return p2e.Block(kind, [(style, text)], 9.2, page, 80, 92, 120)

        pages = [p2e.Page(n, 612, 792, [], []) for n in (1, 2, 3)]
        page_blocks = {
            1: [block("p", "The sentence stops here.", 1)],
            3: [block("p", "starts later.", 3)],
        }
        p2e.merge_across_pages(pages, page_blocks, set())
        self.assertEqual(page_blocks[1][0].text, "The sentence stops here.")
        self.assertEqual(page_blocks[3][0].text, "starts later.")

        pages = [p2e.Page(1, 612, 792, [], []), p2e.Page(2, 612, 792, [], [])]
        page_blocks = {
            1: [block("caption", "Photo credit", 1), block("image", "", 1)],
            2: [block("p", "starts a new sentence.", 2)],
        }
        p2e.merge_across_pages(pages, page_blocks, set())
        self.assertEqual(page_blocks[1][0].text, "Photo credit")
        self.assertEqual(page_blocks[2][0].text, "starts a new sentence.")

    def test_capitalized_continuations_join_only_after_a_comma(self):
        style = p2e.Style()

        def pair(left, right, **kwargs):
            return [
                p2e.Block("p", [(style, left)], 10, 1, 10, 22, 40),
                p2e.Block("p", [(style, right)], 10, 1, 24, 36, 40, **kwargs),
            ]

        joined = p2e.join_broken_sentences(pair("After the comma,", "World continues."))
        self.assertEqual(joined[0].text, "After the comma, World continues.")
        indented = p2e.join_broken_sentences(pair("See the", "Report today.", indented=True))
        self.assertEqual(len(indented), 2)
        fresh = p2e.join_broken_sentences(pair("The total was", "About right now."))
        self.assertEqual(len(fresh), 2)

    def test_a_note_or_image_does_not_rejoin_the_sentence(self):
        style = p2e.Style()

        def block(kind, text):
            return p2e.Block(kind, [(style, text)] if text else [], 10, 1, 0, 12, 40)

        noted = p2e.rejoin_pull_quotes(
            [
                block("p", "feedback that"),
                block("note", "A sidebar."),
                block("p", "tempers our behavior."),
            ]
        )
        self.assertEqual(noted[0].text, "feedback that")
        self.assertEqual(noted[2].text, "tempers our behavior.")
        pictured = p2e.rejoin_pull_quotes(
            [
                block("p", "feedback that"),
                block("image", ""),
                block("p", "Tempers our behavior."),
            ]
        )
        self.assertEqual(pictured[0].text, "feedback that")
        self.assertEqual(pictured[2].text, "Tempers our behavior.")

    def test_page_joins_skip_posters_headings_and_finished_sentences(self):
        style = p2e.Style()

        def block(kind, text, page, **kwargs):
            pieces = [(style, text)] if text else []
            return p2e.Block(kind, pieces, 10, page, 0, 12, 40, **kwargs)

        def pages(*numbers):
            return [p2e.Page(number, 612, 792, [], []) for number in numbers]

        def unchanged(page_blocks, page_count):
            before = {number: [(item.kind, item.text) for item in blocks] for number, blocks in page_blocks.items()}
            p2e.merge_across_pages(pages(*range(1, page_count + 1)), page_blocks, set())
            after = {number: [(item.kind, item.text) for item in blocks] for number, blocks in page_blocks.items()}
            self.assertEqual(after, before)

        unchanged(
            {
                1: [block("p", "people who were setting", 1, poster=True)],
                2: [block("p", "up a shop were offered a service.", 2)],
            },
            2,
        )
        unchanged(
            {
                1: [block("h2", "A heading", 1)],
                2: [block("p", "starts here.", 2)],
            },
            2,
        )
        unchanged(
            {
                1: [block("p", "CHAPTER", 1, poster=True), block("p", "The sentence ends.", 1)],
                2: [block("p", "up a shop were offered a service.", 2)],
            },
            2,
        )
        unchanged(
            {
                1: [block("p", "people who were setting up", 1), block("p", "The sentence ends.", 1)],
                2: [block("p", "up a shop were offered a service.", 2)],
            },
            2,
        )
        unchanged(
            {
                1: [block("p", "people who were setting", 1)],
                2: [block("p", "up a shop were offered a service.", 2, indented=True)],
            },
            2,
        )
        unchanged(
            {
                1: [block("p", "people who were setting", 1)],
                2: [block("pull", "A QUOTE.", 2), block("p", "Up a shop were offered a service.", 2)],
            },
            2,
        )
        unchanged(
            {
                1: [block("p", "CHAPTER OPENING", 1, poster=True), block("pull", "A QUOTE.", 1)],
                2: [block("p", "up a shop were offered a service.", 2)],
            },
            2,
        )
        unchanged(
            {
                1: [block("p", "The sentence ends.", 1), block("pull", "QUOTE.", 1)],
                2: [block("h1", "Title", 2), block("pull", "ANOTHER.", 2)],
                3: [block("p", "up a shop were offered a service.", 3)],
            },
            3,
        )
        unchanged(
            {
                1: [block("note", "Credit", 1), block("image", "", 1)],
                2: [block("pull", "ONLY A QUOTE.", 2)],
                3: [block("p", "up a shop were offered a service.", 3)],
            },
            3,
        )

        joined = {
            1: [block("p", "people who were setting", 1), block("pull", "A QUOTE FROM THE PAGE.", 1)],
            2: [block("p", "up a shop were offered a service.", 2)],
        }
        p2e.merge_across_pages(pages(1, 2), joined, set())
        self.assertIn("setting up a shop", joined[1][0].text)
        self.assertEqual(joined[1][1].kind, "pull")
        self.assertEqual(joined[2], [])

    def test_a_slightly_larger_label_starts_its_own_block(self):
        lines = [
            _line(x0=120, x1=400, y0=100, text="Level of risk exposed if this best practice is not established: Low", size=9.2),
            _line(x0=120, x1=280, y0=112, text="Implementation guidance", size=10),
            _line(x0=120, x1=400, y0=124, text="• Allocate time to make improvements.", size=9.2),
        ]
        groups = p2e.group_lines(lines, margin=120, body=9.2)
        self.assertEqual(groups[0][0].text, "Level of risk exposed if this best practice is not established: Low")
        self.assertEqual(groups[1][0].text, "Implementation guidance")
        self.assertEqual(groups[2][0].text, "• Allocate time to make improvements.")

    def test_a_section_bookmark_beats_the_repeated_book_title(self):
        style = p2e.Style()
        pages = [p2e.Page(5, 612, 792, [], [])]
        page_blocks = {
            5: [
                p2e.Block("h1", [(style, "AWS Well-Architected Framework")], 28, 5, 80, 120, 72),
                p2e.Block("h1", [(style, "Introduction")], 21, 5, 200, 230, 72),
                p2e.Block(
                    "p",
                    [(style, "The AWS Well-Architected Framework helps you understand the pros and cons of the choices you make.")],
                    9.2,
                    5,
                    250,
                    280,
                    120,
                ),
            ]
        }
        chapters = p2e.split_chapters(pages, page_blocks, 18, {5: "Introduction"})
        self.assertEqual([chapter.title for chapter in chapters], ["Introduction"])

    def test_an_article_prefix_yields_to_the_printed_title(self):
        style = p2e.Style()
        pages = [p2e.Page(3, 612, 792, [], [])]
        page_blocks = {
            3: [
                p2e.Block("h2", [(style, "Article: Uninformed Consent")], 12, 3, 50, 70, 72),
                p2e.Block("h1", [(style, "Uninformed Consent")], 22, 3, 80, 110, 72),
                p2e.Block(
                    "p",
                    [(style, "A long enough opening paragraph about tracking and consent in the digital economy today.")],
                    9,
                    3,
                    140,
                    180,
                    72,
                ),
            ]
        }
        chapters = p2e.split_chapters(pages, page_blocks, 18, {3: "Article: Uninformed Consent"})
        self.assertEqual([chapter.title for chapter in chapters], ["Uninformed Consent"])

    def test_a_printed_heading_keeps_its_outline_prefix(self):
        style = p2e.Style()
        pages = [p2e.Page(10, 612, 792, [], [])]
        page_blocks = {10: [p2e.Block("h1", [(style, "Performance efficiency")], 21, 10, 80, 110, 72)]}
        chapters = p2e.split_chapters(pages, page_blocks, 18, {10: "Appendix: Performance efficiency"})
        self.assertEqual([chapter.title for chapter in chapters], ["Appendix: Performance efficiency"])

    def test_a_requested_string_is_removed(self):
        pages = [
            p2e.Page(
                1,
                612,
                792,
                [
                    _line(x0=220, x1=380, y0=400, text="OceanofPDF.com", size=14),
                    _line(x0=72, x1=460, y0=120, text="A real paragraph stays.", size=14),
                    _line(x0=72, x1=480, y0=150, text="See OceanofPDF.com for the scan.", size=14),
                ],
                [],
            )
        ]
        p2e.strip_phrases(pages, ["oceanofpdf.com"])
        self.assertEqual(
            [line.text for line in pages[0].lines],
            ["A real paragraph stays.", "See for the scan."],
        )

    def test_a_running_header_is_removed_when_the_section_name_changes(self):
        pages = []
        for number in range(1, 9):
            pages.append(
                p2e.Page(
                    number,
                    612,
                    792,
                    [
                        _line(x0=200, x1=420, y0=36, text="AWS Well-Architected Framework", size=9),
                        _line(x0=220, x1=400, y0=50, text=f"Section {number}", size=9),
                        _line(x0=72, x1=500, y0=90, text="Body text that stays on the page.", size=9.2),
                        _line(x0=300, x1=320, y0=740, text=str(number), size=9),
                    ],
                    [],
                )
            )
        p2e.strip_furniture(pages, body=9.2)
        kept = [line.text for page in pages for line in page.lines]
        self.assertEqual(kept, ["Body text that stays on the page."] * 8)

    def test_a_body_line_in_the_top_margin_stays(self):
        pages = []
        words = ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "golf", "hotel"]
        for number, word in enumerate(words, start=1):
            pages.append(
                p2e.Page(
                    number,
                    612,
                    648,
                    [
                        _line(
                            x0=72,
                            x1=420,
                            y0=50,
                            text=f"The {word} sentence stays in the chapter.",
                            size=10,
                        ),
                        _line(x0=200, x1=420, y0=600, text=f"summer 2026 | sapir {number}", size=7.5),
                    ],
                    [],
                )
            )
        p2e.strip_furniture(pages, body=10)
        kept = [line.text for page in pages for line in page.lines]
        self.assertEqual(len(kept), 8)
        self.assertTrue(all(text.startswith("The ") for text in kept))

    def test_a_title_only_first_page_becomes_a_cover_image(self):
        title = _line(x0=140, x1=400, y0=180, text="AWS Well-", size=32)
        cover = p2e.Page(1, 612, 792, [title], [])
        p2e.mark_posters([cover], body=9.2)
        self.assertTrue(cover.poster)
        article = p2e.Page(
            1,
            612,
            792,
            [_line(x0=72, x1=420, y0=100, text="This paragraph is long enough to count as body text.", size=11)],
            [],
        )
        p2e.mark_posters([article], body=11)
        self.assertFalse(article.poster)

    def test_hebrew_line_is_stored_in_logical_order(self):
        # Drawn left to right. The vowel sits on the leftmost letter.
        chars = [
            ("א", 10, 18, 50),
            ("\u05b7", 12, 16, 48),
            ("ב", 20, 28, 50),
            ("ג", 30, 38, 50),
        ]
        groups = p2e._baseline_groups(chars, 18)
        self.assertEqual("".join(item[0] for item in groups[0]), "גבא\u05b7")


class ConvertTests(unittest.TestCase):
    def test_synthetic_pdf_becomes_chapters(self):
        folder = Path(__file__).resolve().parents[1] / ".test-out"
        folder.mkdir(exist_ok=True)
        pdf_path = folder / "sample.pdf"
        epub_path = folder / "sample.epub"
        _write_sample(pdf_path)
        result = p2e.convert(pdf_path, output=epub_path, title="Sample Book", author="Tester")
        self.assertEqual(result.title, "Sample Book")
        self.assertEqual(result.chapters, ["The Sample Chapter", "Second Thoughts"])
        with zipfile.ZipFile(epub_path) as archive:
            names = archive.namelist()
            html = "\n".join(
                archive.read(name).decode("utf-8")
                for name in names
                if name.endswith(".xhtml") and "chap_" in name
            )
        self.assertIn("hyphenated across", html)
        self.assertIn("test document", html)
        self.assertIn("should stay", html)
        self.assertIn("<em>", html)
        self.assertTrue(any(name.startswith("EPUB/images/") or name.startswith("images/") for name in names))

    def test_a_two_column_issue_keeps_order_and_drops_furniture(self):
        folder = _out()
        pdf_path = folder / "layout.pdf"
        epub_path = folder / "layout.epub"
        _write_layout_issue(pdf_path)
        result = p2e.convert(pdf_path, output=epub_path, strip=["oceanofpdf.com"])
        self.assertEqual(result.chapters, ["Cover", "Two Columns"])
        with zipfile.ZipFile(epub_path) as archive:
            cover = archive.read("EPUB/chap_001.xhtml").decode("utf-8")
            body = archive.read("EPUB/chap_002.xhtml").decode("utf-8")
        self.assertIn('class="poster"', cover)
        self.assertNotIn("Sample Journal", body)
        self.assertNotIn("oceanofpdf", body.lower())
        self.assertLess(body.find("Alpha begins"), body.find("Omega begins"))
        self.assertLess(body.rfind("Alpha closes"), body.rfind("Omega closes"))


class EdgeTests(unittest.TestCase):
    def test_the_command_writes_an_epub_and_reports_a_missing_file(self):
        folder = _out()
        pdf_path = folder / "cli.pdf"
        epub_path = folder / "cli.epub"
        _write_sample(pdf_path)
        out = StringIO()
        err = StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = p2e.main([str(pdf_path), "-o", str(epub_path), "--title", "CLI Book", "--author", "Tester", "-v"])
        self.assertEqual(code, 0)
        self.assertIn("CLI Book", out.getvalue())
        self.assertTrue(epub_path.is_file())
        err = StringIO()
        with redirect_stderr(err):
            missing = p2e.main([str(folder / "missing.pdf")])
        self.assertEqual(missing, 1)
        self.assertIn("No such file", err.getvalue())
        self.assertIn("missing.pdf", err.getvalue())

        real = folder / "Mobile Documents" / "com~apple~CloudDocs" / "present.pdf"
        real.parent.mkdir(parents=True, exist_ok=True)
        _write_sample(real)
        escaped = str(real).replace("Mobile Documents", "Mobile\\ Documents").replace("~", "\\~")
        err = StringIO()
        out = StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            escaped_code = p2e.main([escaped])
        self.assertEqual(escaped_code, 0, err.getvalue())
        self.assertIn(str(real), err.getvalue())
        self.assertIn("Wrote", out.getvalue())
        self.assertTrue(real.with_suffix(".epub").is_file())

        err = StringIO()
        with redirect_stderr(err):
            still_missing = p2e.main([str(folder / "no\\such.pdf")])
        self.assertEqual(still_missing, 1)
        self.assertIn("No such file", err.getvalue())

    def test_convert_refuses_a_missing_locked_or_nearly_blank_pdf(self):
        folder = _out()
        with self.assertRaises(FileNotFoundError):
            p2e.convert(folder / "missing.pdf")

        scanned = folder / "scanned.pdf"
        doc = fitz.open()
        page = doc.new_page()
        page.insert_text((72, 72), "Hi", fontsize=12)
        doc.save(scanned)
        doc.close()
        with self.assertRaises(ValueError) as caught:
            p2e.convert(scanned)
        self.assertIn("scanned", str(caught.exception).lower())
        self.assertIn("--ocr", str(caught.exception))

        locked = folder / "locked.pdf"
        doc = fitz.open()
        page = doc.new_page()
        page.insert_text((72, 72), "Secret text that is long enough to extract. " * 3, fontsize=12)
        doc.save(locked, encryption=fitz.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="user")
        doc.close()
        with self.assertRaises(ValueError) as caught:
            p2e.convert(locked)
        self.assertIn("password", str(caught.exception).lower())

    def test_metadata_dump_and_default_output(self):
        folder = _out()
        pdf_path = folder / "meta.pdf"
        doc = fitz.open()
        page = doc.new_page()
        page.insert_text((72, 80), "BIG TITLE", fontsize=28)
        page.insert_text((72, 140), "A subtitle", fontsize=16)
        page.insert_text((72, 220), "Enough body text to pass the scanned-page check here.", fontsize=11)
        doc.set_metadata({"title": "notes.pdf", "author": "Ada Lovelace"})
        doc.save(pdf_path)
        doc.close()
        dump = folder / "meta-dump"
        out = StringIO()
        with redirect_stdout(out):
            result = p2e.convert(pdf_path, dump_dir=dump, verbose=True)
        self.assertEqual(result.output, pdf_path.with_suffix(".epub"))
        self.assertEqual(result.author, "Ada Lovelace")
        self.assertEqual(result.title, "Big Title: A subtitle")
        self.assertTrue(any(dump.glob("*.html")))
        self.assertIn("body", out.getvalue())
        self.assertEqual(p2e.slug("???"), "chapter")

    def test_html_covers_images_scenes_and_posters(self):
        style = p2e.Style()
        bold = p2e.Style(bold=True)
        small = p2e.Style(smallcaps=True, italic=True)
        self.assertIn("dropcap", p2e.block_html(_block("image", "", image_href="images/a.png", image_class="dropcap", alt="T")))
        self.assertIn("<figure>", p2e.block_html(_block("image", "", image_href="images/a.png", alt="Picture")))
        self.assertEqual(p2e.block_html(_block("scene", "")), '<hr class="scene"/>')
        self.assertEqual(p2e.block_html(_block("p", "")), "")
        self.assertIn('class="indent"', p2e.block_html(_block("p", "Indented.", indented=True)))
        self.assertIn("<blockquote>", p2e.block_html(_block("pull", "A floated sentence.")))
        self.assertIn('class="note"', p2e.block_html(_block("note", "A note.")))
        self.assertIn('class="caption"', p2e.block_html(_block("caption", "A caption.")))
        self.assertIn('class="byline"', p2e.block_html(_block("byline", "By Ada", style=small)))
        self.assertIn('class="kicker"', p2e.block_html(_block("kicker", "Article", style=bold)))
        self.assertIn('class="deck"', p2e.block_html(_block("deck", "A deck.")))
        self.assertIn("<strong>", p2e.render_pieces([(bold, "Bold ") , (bold, "")], "p"))
        self.assertIn('class="sc"', p2e.render_pieces([(small, "Name")], "p"))
        self.assertNotIn("<strong>", p2e.render_pieces([(bold, "Title")], "h1"))

        poster = _block("p", "", poster=True, page=1)
        chapter = p2e.Chapter(blocks=[poster, poster, _block("p", "After the art.")])
        html = p2e.chapter_inner_html(chapter, {1: "images/page-001.jpeg"})
        self.assertEqual(html.count("poster"), 1)
        self.assertIn("After the art.", html)

        folder = _out()
        pdf_path = folder / "poster.pdf"
        doc = fitz.open()
        doc.new_page()
        doc.save(pdf_path)
        doc.close()
        doc = fitz.open(pdf_path)
        page = p2e.Page(1, 612, 792, [], [])
        page.poster = True
        blobs = p2e.render_posters(doc, [page])
        self.assertIn("images/page-001.jpeg", blobs)
        self.assertTrue(page.poster_jpeg)
        empty = p2e.Chapter(blocks=[_block("p", "")], title="Empty")
        filled = p2e.Chapter(blocks=[_block("p", "Hello")], title="Hello")
        written = p2e.write_epub(
            doc,
            [empty, filled],
            [page],
            {"images/a.gif": (b"GIF89a", "gif"), "images/b.png": (b"png", "png"), "images/c.tif": (b"tiff", "tif")},
            folder / "poster.epub",
            "Poster",
            "",
            "en",
        )
        doc.close()
        self.assertEqual(written, ["Hello"])

    def test_body_size_furniture_and_color_edges(self):
        ornament = _line(40, 80, 100, "*", size=18)
        ornament.spans[0].ornament = True
        tiny = _line(40, 80, 120, "x", size=4)
        self.assertEqual(p2e.detect_body_size([p2e.Page(1, 612, 792, [ornament, tiny], [])]), 11.0)
        body_line = _line(40, 200, 140, "Body text stays.", size=10)
        self.assertEqual(p2e.heading_cutoff([p2e.Page(1, 612, 792, [body_line], [])], 10), 24.0)
        mid = _line(40, 200, 100, "Section", size=14)
        self.assertEqual(p2e.heading_cutoff([p2e.Page(1, 612, 792, [body_line, mid], [])], 10), 14)
        self.assertEqual(p2e.dominant_color([p2e.Page(1, 612, 792, [body_line], [])], 20), 0)

        untouched = [p2e.Page(1, 612, 792, [_line(40, 200, 40, "Header")], [])]
        before = [line.text for line in untouched[0].lines]
        p2e.strip_furniture(untouched, 11)
        self.assertEqual([line.text for line in untouched[0].lines], before)

        pages = []
        for number in range(1, 6):
            credit = _line(10, 20, 300, "getty images", size=8)
            notice = _line(40, 300, 740, "All rights reserved", size=8)
            body = _line(72, 400, 120, f"Paragraph {number} stays.", size=11)
            pages.append(p2e.Page(number, 612, 792, [credit, notice, body], []))
        p2e.strip_furniture(pages, 11)
        kept = [line.text for page in pages for line in page.lines]
        self.assertEqual(kept, [f"Paragraph {number} stays." for number in range(1, 6)])

        phrase_page = p2e.Page(1, 612, 792, [_line(40, 200, 100, "***")], [])
        p2e.strip_phrases([phrase_page], ["", "   "])
        self.assertEqual(phrase_page.lines[0].text, "***")
        p2e.strip_phrases([phrase_page], ["***"])
        self.assertEqual(phrase_page.lines, [])

        art = p2e.RawImage(1, (0, 0, 400, 500), b"x", "jpeg")
        cover = p2e.Page(2, 612, 792, [_line(40, 80, 40, "x", size=11)], [art])
        blank = p2e.Page(3, 612, 792, [], [])
        p2e.mark_posters([cover, blank], 11)
        self.assertTrue(cover.poster)
        self.assertTrue(blank.poster)

    def test_a_missing_code_space_is_restored(self):
        # The PDF draws "CustomerId =" and "of int" with a one-cell gap and no space glyph.
        name = [
            ("d", 79.1, 83.8, 397.0, 404.0),
            ("=", 88.4, 93.1, 397.0, 404.0),
        ]
        of_int = [
            ("o", 83.8, 88.4, 407.8, 415.0),
            ("f", 88.4, 93.1, 407.8, 415.0),
            ("i", 97.8, 102.4, 407.8, 415.0),
            ("n", 102.4, 107.1, 407.8, 415.0),
            ("t", 107.1, 111.8, 407.8, 415.0),
        ]
        self.assertEqual("".join(item[0] for item in p2e._insert_omitted_spaces(name, 4.67, 7.76)), "d =")
        self.assertEqual("".join(item[0] for item in p2e._insert_omitted_spaces(of_int, 4.67, 7.76)), "of int")
        aligned = [("a", 0.0, 4.6, 1.0, 2.0), ("b", 13.8, 18.4, 1.0, 2.0)]
        self.assertEqual("".join(item[0] for item in p2e._insert_omitted_spaces(aligned, 4.67, 7.76)), "a  b")
        tracked = [(ch, index * 14.0, index * 14.0 + 8, 10.0, 20.0) for index, ch in enumerate("TITLE")]
        self.assertEqual("".join(item[0] for item in p2e._insert_omitted_spaces(tracked, 5, 20)), "TITLE")
        # A body font omitted the space. A zero-width ligature piece is not a space.
        missing = [("s", 261.3, 266.4, 243.0, 252.0), ("o", 269.8, 275.3, 243.0, 252.0)]
        self.assertEqual("".join(item[0] for item in p2e._insert_omitted_spaces(missing, 3.10, 9.7)), "s o")
        ligature = [
            ("f", 261.1, 266.9, 10.0, 18.0),
            ("l", 261.1, 261.1, 10.0, 18.0),
            ("u", 267.0, 272.7, 10.0, 18.0),
        ]
        self.assertEqual("".join(item[0] for item in p2e._insert_omitted_spaces(ligature, 2.77, 10)), "flu")

    def test_mono_keyword_stays_on_the_code_line(self):
        bold = p2e.Style(bold=True, mono=True)
        regular = p2e.Style(mono=True)
        spans = [
            p2e.Span("type", 7.8, bold, 0, 13.7, 32.4, 400, spacewidth=4.67),
            p2e.Span("CustomerId=", 7.8, regular, 0, 37.0, 93.1, 400, spacewidth=4.67),
            p2e.Span("ofint", 7.8, bold, 0, 97.8, 120.0, 400.2, spacewidth=4.67),
        ]
        grouped = p2e.group_spans(spans)
        self.assertEqual(len(grouped), 1)
        self.assertIn("type", p2e.Line(grouped[0]).text)
        self.assertIn("CustomerId=", p2e.Line(grouped[0]).text)

    def test_a_code_listing_stays_preformatted(self):
        prose = _line(40, 360, 40, "Here is an example of a function.", size=11)
        first = _mono_line(40, 80, "type CustomerId = CustomerId of int")
        second = _mono_line(49.6, 92, "| CustomerId of int")
        page = p2e.Page(1, 400, 500, [prose, first, second], [])
        blocks = p2e.build_blocks(page, 11, 20, 0, {})
        code = [block for block in blocks if block.kind == "pre"]
        self.assertEqual(len(code), 1)
        self.assertIn("type CustomerId = CustomerId of int", code[0].text)
        self.assertIn("\n  | CustomerId of int", code[0].text)
        self.assertIn("<pre><code>", p2e.block_html(code[0]))
        self.assertNotIn("<code><code>", p2e.block_html(code[0]))
        self.assertTrue(any(block.kind == "p" and "example" in block.text for block in blocks))

    def test_a_sentence_with_type_names_stays_a_paragraph(self):
        # Courier names are most of the letters. The line is still a sentence,
        # so the wrapped word joins and the names stay inline.
        prose = _spans_line(
            [
                (p2e.Style(), "Call "),
                (p2e.Style(mono=True), "BusinessPriorityTotals"),
                (p2e.Style(), " attri-"),
            ],
            y0=80,
            size=10,
        )
        wrap = _line(72, 360, 94, "bute is derived from the sum.", size=10)
        listing = _mono_line(72, 120, "for (Item item : items) {", size=10)
        mostly = _spans_line(
            [
                (p2e.Style(mono=True), "hashCode(),"),
                (p2e.Style(), " and"),
            ],
            y0=160,
            size=10,
        )
        self.assertFalse(prose.mono)
        self.assertTrue(listing.mono)
        self.assertTrue(mostly.mono)
        page = p2e.Page(1, 450, 650, [prose, wrap, listing, mostly], [])
        blocks = p2e.build_blocks(page, 10, 18, 0, {})
        paragraphs = [block for block in blocks if block.kind == "p"]
        listings = [block for block in blocks if block.kind == "pre"]
        self.assertEqual(len(paragraphs), 1)
        self.assertIn("attribute is derived", paragraphs[0].text)
        self.assertNotIn("attri-", paragraphs[0].text)
        html = p2e.block_html(paragraphs[0])
        self.assertIn("<code>BusinessPriorityTotals</code>", html)
        self.assertNotIn("<pre>", html)
        self.assertEqual(len(listings), 2)
        self.assertIn("for (Item item : items) {", listings[0].text)
        self.assertNotIn("<code><code>", p2e.block_html(listings[0]))

    def test_a_courier_book_is_prose_and_hyphens_join(self):
        rows = [
            "The lore of the field is accumulating and there have been several",
            "conferences and sessions and some books and pa-",
            "pers. But it is not yet in shape for any systematic text-",
            "book treatment for the working programmer today at all.",
        ]
        pages = []
        for number in range(1, 4):
            y = 72.0
            lines = []
            for row in rows:
                lines.append(_mono_line(40, y, row, size=10, space=5))
                y += 14
            pages.append(p2e.Page(number, 420, 640, lines, []))
        self.assertTrue(p2e.release_monospaced_body(pages))
        self.assertFalse(pages[0].lines[0].mono)
        blocks = p2e.build_blocks(pages[0], 10, 18, 0, {})
        prose = " ".join(block.text for block in blocks if block.kind == "p")
        self.assertIn("papers.", prose)
        self.assertIn("textbook", prose)
        self.assertNotIn("pa-", prose)
        self.assertFalse(any(block.kind == "pre" for block in blocks))
        body = [
            _line(40, 400, 80 + index * 14, "This sentence is body text that stays proportional here.", size=10)
            for index in range(6)
        ]
        listing = _mono_line(40, 180, "return find(new Long(id));", size=10)
        mixed = p2e.Page(1, 420, 640, body + [listing], [])
        self.assertFalse(p2e.release_monospaced_body([mixed]))
        self.assertTrue(listing.mono)

    def test_a_cover_byline_is_the_author_not_the_subtitle(self):
        title = _line(40, 300, 40, "BIG TITLE", size=28)
        first = _line(40, 320, 90, "Tackle Software Complexity with", size=16)
        second = _line(40, 300, 112, "Domain-Driven Design and F#", size=16)
        author = _line(40, 200, 180, "Scott Wlaschin", size=18)
        page = p2e.Page(1, 612, 792, [title, author, second, first], [])
        self.assertEqual(
            p2e.infer_book_title([page], ""),
            "Big Title: Tackle Software Complexity with Domain-Driven Design and F#",
        )
        self.assertEqual(p2e.infer_cover_author([page]), "Scott Wlaschin")
        self.assertEqual(p2e.infer_cover_author([p2e.Page(1, 612, 792, [title, first], [])]), "")
        book = _line(40, 460, 74, "Refactoring: Improving the Design of Existing Code", size=12)
        credit = _line(40, 460, 88, "by Martin Fowler, Kent Beck (Contributor), William", size=9.8)
        wrapped = _line(40, 300, 99, "Opdyke, don Roberts", size=9.8)
        cover = p2e.Page(1, 612, 792, [book, credit, wrapped], [])
        self.assertEqual(
            p2e.infer_cover_author([cover]),
            "Martin Fowler, Kent Beck, William Opdyke, don Roberts",
        )
        self.assertEqual(
            p2e.infer_book_title([cover], "Refactoring.doc"),
            "Refactoring: Improving the Design of Existing Code",
        )
        blank = p2e.Page(1, 500, 700, [], [])
        half = p2e.Page(2, 500, 700, [_line(40, 240, 80, "Clean Code", size=24)], [])
        later = p2e.Page(
            4,
            500,
            700,
            [
                _line(40, 320, 80, "Clean Code", size=36),
                _line(40, 320, 130, "A Handbook of Agile", size=22),
                _line(40, 320, 156, "Software Craftsmanship", size=22),
                _line(40, 240, 220, "Robert C. Martin", size=12),
            ],
            [],
        )
        self.assertEqual(
            p2e.infer_book_title([blank, half, later], ""),
            "Clean Code: A Handbook of Agile Software Craftsmanship",
        )
        self.assertEqual(p2e.infer_cover_author([blank, half, later]), "Robert C. Martin")
        stacked = p2e.Page(
            2,
            500,
            800,
            [
                _line(40, 400, 80, "Java Concurrency", size=48),
                _line(40, 300, 140, "In Practice", size=48),
                _line(40, 200, 220, "Brian Göetz", size=11),
                _line(40, 200, 234, "Tim Peierls", size=11),
                _line(40, 280, 500, "Addison-Wesley Professional", size=11),
            ],
            [],
        )
        self.assertEqual(p2e.infer_cover_author([blank, stacked]), "Brian Göetz, Tim Peierls")
        pair = p2e.Page(
            2,
            500,
            700,
            [
                _line(40, 300, 70, "Growing Object-Oriented Software, Guided by Tests", size=28),
                _line(40, 320, 140, "Steve Freeman and Nat Pryce", size=16),
            ],
            [],
        )
        self.assertEqual(p2e.infer_cover_author([blank, pair]), "Steve Freeman and Nat Pryce")
        stacked_title = p2e.Page(
            6,
            500,
            700,
            [
                _line(40, 240, 70, "Growing", size=28),
                _line(40, 280, 100, "Object-Oriented", size=28),
                _line(40, 200, 130, "Software,", size=28),
                _line(40, 180, 160, "Guided", size=28),
                _line(40, 180, 190, "by Tests", size=28),
                _line(40, 320, 250, "Steve Freeman and Nat Pryce", size=16),
            ],
            [],
        )
        self.assertEqual(
            p2e.infer_book_title([blank, stacked_title], "0321699750.pdf"),
            "Growing Object-Oriented Software, Guided by Tests",
        )
        self.assertEqual(p2e.infer_cover_author([blank, stacked_title]), "Steve Freeman and Nat Pryce")
        release = p2e.Page(
            3,
            500,
            700,
            [
                _line(40, 200, 148, "Release It!", size=21),
                _line(40, 360, 174, "Design and Deploy Production-Ready Software", size=14),
                _line(40, 220, 236, "Michael T. Nygard", size=12),
            ],
            [],
        )
        self.assertEqual(
            p2e.infer_book_title([blank, release], ""),
            "Release It!: Design and Deploy Production-Ready Software",
        )
        self.assertEqual(p2e.infer_cover_author([blank, release]), "Michael T. Nygard")
        patterns = p2e.Page(
            6,
            500,
            700,
            [
                _line(40, 320, 132, "xUnit Test Patterns", size=35),
                _line(40, 280, 190, "Refactoring Test Code", size=22),
                _line(40, 220, 284, "Gerard Meszaros", size=18),
            ],
            [],
        )
        self.assertEqual(
            p2e.infer_book_title([blank, patterns], ""),
            "xUnit Test Patterns: Refactoring Test Code",
        )
        self.assertEqual(p2e.infer_cover_author([blank, patterns]), "Gerard Meszaros")
        grokking = p2e.Page(
            3,
            500,
            700,
            [
                _line(40, 180, 166, "grokking", size=24),
                _line(40, 280, 202, "Simplicity", size=36),
                _line(40, 360, 262, "taming complex software with", size=16),
                _line(40, 280, 282, "functional thinking", size=16),
                _line(40, 200, 350, "Eric Normand", size=14),
                _line(40, 220, 373, "Foreword by Guy Steele and Jessica Kerr", size=12),
            ],
            [],
        )
        self.assertEqual(
            p2e.infer_book_title([blank, grokking], ""),
            "Grokking Simplicity: Taming Complex Software With Functional Thinking",
        )
        self.assertEqual(p2e.infer_cover_author([blank, grokking]), "Eric Normand")
        chapter = p2e.Page(2, 500, 700, [_line(40, 420, 80, "Chapter One. Crunching Knowledge", size=21)], [])
        self.assertEqual(p2e.infer_book_title([blank, chapter], ""), "Untitled")
        # A body-sized title page still wins over a later preface, and a trial stamp is not the title.
        flat = p2e.Page(
            2,
            595,
            842,
            [
                _line(33, 320, 72, "Patterns of Enterprise Application Architecture", size=12),
                _line(33, 360, 86, "By Martin Fowler, David Rice, Matthew Foemmel, Edward", size=12),
                _line(33, 220, 100, "Hieatt, Robert Mee, Randy Stafford", size=12),
                _line(33, 90, 128, "Publisher", size=12),
            ],
            [],
        )
        preface = p2e.Page(6, 595, 842, [_line(33, 120, 60, "Preface", size=24)], [])
        self.assertEqual(
            p2e.infer_book_title([blank, flat, preface], "Trial version"),
            "Patterns of Enterprise Application Architecture",
        )
        self.assertEqual(
            p2e.choose_author("Carlos", p2e.infer_cover_author([blank, flat, preface])),
            "Martin Fowler, David Rice, Matthew Foemmel, Edward Hieatt, Robert Mee, Randy Stafford",
        )
        self.assertTrue(p2e.junk_metadata("nobody"))
        self.assertTrue(p2e.junk_metadata("Trial version"))
        self.assertEqual(p2e.choose_author("TheDark", "Brian Göetz, Tim Peierls"), "Brian Göetz, Tim Peierls")
        self.assertEqual(p2e.choose_author("Kent Beck", "Someone Else"), "Kent Beck")
        self.assertEqual(p2e.choose_author("Plato", ""), "Plato")

    def test_a_chapter_running_head_is_removed(self):
        pages = []
        for number in range(1, 31):
            lines = [_line(72, 500, 120, f"Body paragraph {number} stays on the page.", size=11)]
            if number <= 3:
                lines.insert(0, _line(72, 420, 28, f"Chapter 5. Domain Modeling with Types • {80 + number}", size=9))
                lines.append(_line(300, 330, 740, f"• {number}", size=9))
            pages.append(p2e.Page(number, 612, 792, lines, []))
        p2e.strip_furniture(pages, 11)
        kept = [line.text for page in pages for line in page.lines]
        self.assertEqual(kept, [f"Body paragraph {number} stays on the page." for number in range(1, 31)])

        raised = []
        for number in range(1, 5):
            head = _line(40, 280, -21, f"Modeling Simple Values • {80 + number}", size=8)
            body = _line(40, 360, 80, f"Body {number} stays.", size=11)
            raised.append(p2e.Page(number, 400, 560, [head, body], []))
        p2e.strip_furniture(raised, 11)
        self.assertEqual([line.text for page in raised for line in page.lines], [f"Body {number} stays." for number in range(1, 5)])

    def test_a_short_running_head_without_a_page_number_is_removed(self):
        # Four repeats in fifty pages is under the 12% rule. The head has no digit.
        pages = []
        for number in range(1, 51):
            lines = [
                _line(72, 200, 160, "Important", size=10),
                _line(72, 280, 380, "Response time [sec]", size=10),
                _line(72, 480, 220, f"Body paragraph {number} stays.", size=10),
            ]
            if number <= 4:
                lines.insert(0, _line(72, 280, 36, "Appendix A: Execution Plans", size=10))
                lines.append(_mono_line(40, 40, "int keep;", size=8))
            if number in (5, 6):
                lines.insert(0, _line(72, 220, 36, "Only Twice", size=10))
            pages.append(p2e.Page(number, 425, 652, lines, []))
        p2e.strip_furniture(pages, 10)
        kept = [line.text for page in pages for line in page.lines]
        self.assertNotIn("Appendix A: Execution Plans", kept)
        self.assertEqual(kept.count("Only Twice"), 2)
        self.assertEqual(kept.count("Important"), 50)
        self.assertEqual(kept.count("Response time [sec]"), 50)
        self.assertEqual(kept.count("int keep;"), 4)
        self.assertEqual(kept.count("Body paragraph 1 stays."), 1)

    def test_a_large_page_number_in_the_margin_is_removed(self):
        pages = []
        for number in range(1, 8):
            lines = [
                _line(72, 400, 120, f"Body paragraph {number} stays.", size=10),
                _line(300, 324, 744, str(number), size=12),
            ]
            if number == 1:
                lines.append(_line(72, 110, 40, "4", size=28))
            pages.append(p2e.Page(number, 612, 792, lines, []))
        p2e.strip_furniture(pages, 10)
        kept = [line.text for page in pages for line in page.lines]
        self.assertEqual(kept.count("4"), 1)
        self.assertFalse(any(text.isdigit() and text != "4" for text in kept))
        self.assertEqual(
            [text for text in kept if text != "4"],
            [f"Body paragraph {number} stays." for number in range(1, 8)],
        )

    def test_blocks_classify_images_drop_caps_and_roles(self):
        ornament = _line(40, 80, 40, "*")
        ornament.spans[0].ornament = True
        self.assertEqual(p2e.classify_group([ornament], "", 11, 22), "scene")
        title = _line(40, 300, 40, "A Real Chapter", size=24)
        self.assertEqual(p2e.classify_group([title], title.text, 11, 20), "h1")
        quote = _line(
            40, 400, 80,
            "This quotation is long enough to end as a complete sentence, so it stays a pull quote.",
            size=16,
        )
        self.assertEqual(p2e.classify_group([quote], quote.text, 11, 30), "pull")
        head = _line(40, 240, 40, "Section title", size=14)
        self.assertEqual(p2e.classify_group([head], head.text, 11, 30), "h2")
        note = _line(40, 240, 40, "A short caption", size=8)
        self.assertEqual(p2e.classify_group([note], note.text, 11, 30), "small")

        italic = _line(72, 400, 100, "An italic sentence.", size=11)
        italic.spans[0].style = p2e.Style(italic=True, smallcaps=True)
        page = p2e.Page(1, 612, 792, [italic], [])
        built = p2e.build_blocks(page, 11, 30, 0, {})
        self.assertGreater(built[0].italic_ratio, 0)
        self.assertGreater(built[0].smallcaps_ratio, 0)

        cover = p2e.Page(1, 612, 792, [], [])
        cover.poster = True
        poster_blocks = p2e.build_blocks(cover, 11, 30, 0, {})
        self.assertTrue(poster_blocks[0].poster)

        beside = _line(120, 400, 100, "Text beside a picture.", size=12)
        image = p2e.RawImage(1, (40, 100, 90, 170), b"png", "png")
        missing = p2e.RawImage(9, (40, 200, 120, 280), b"png", "png")
        photo = p2e.Page(1, 500, 700, [beside], [image, missing])
        placed = p2e.place_images(
            [_block("p", beside.text, y0=100, y1=120, x=120)],
            photo,
            {1: "images/cap.png"},
        )
        self.assertEqual(placed[0].image_class, "dropcap")
        wide = p2e.RawImage(2, (200, 300, 420, 460), b"png", "png")
        below = p2e.Page(1, 500, 700, [_line(40, 180, 100, "Above the picture.", size=12)], [wide])
        placed = p2e.place_images([_block("p", "Above the picture.", y0=100, y1=120)], below, {2: "images/wide.png"})
        self.assertEqual(placed[-1].kind, "image")
        self.assertEqual(placed[-1].image_class, "")
        poster_page = p2e.Page(1, 500, 700, [], [image])
        poster_page.poster = True
        same = [_block("p", "Stay")]
        self.assertIs(p2e.place_images(same, poster_page, {1: "images/cap.png"}), same)

        refined = p2e.refine_blocks(
            [
                _block("scene", "*"),
                _block("scene", "*"),
                _block("h1", "ARTICLE", size=22, y0=40, y1=60),
                _block("h1", "The Real Title", size=22, y0=64, y1=90),
                _block("h2", "A deck under the title", size=14, y0=100, y1=120),
                _block("h2", "By Ada Lovelace", size=12, y0=130, y1=146),
                _block("pull", "A short pull.", size=14, y0=160, y1=180, nlines=1),
                _block("image", "", y0=200, y1=260, image_href="images/a.png"),
                _block("small", "Under the picture", size=8, y0=270, y1=284),
                _block("small", "A footnote", size=8, y0=300, y1=314),
                _block("scene", "*"),
            ],
            0,
        )
        kinds = [block.kind for block in refined]
        self.assertNotIn("scene", kinds)
        self.assertIn("kicker", kinds)
        self.assertIn("deck", kinds)
        self.assertIn("byline", kinds)
        self.assertEqual(kinds.count("note"), 2)

        dropped = p2e.attach_drop_caps(
            [
                _block("p", "T", size=30, y0=40, y1=70),
                _block("p", "he story continues.", size=12, y0=40, y1=54),
                _block("p", "A", size=30, y0=80, y1=110),
                _block("p", "story starts.", size=12, y0=80, y1=94),
            ]
        )
        self.assertEqual(dropped[0].text, "The story continues.")
        self.assertEqual(dropped[1].text, "A story starts.")

    def test_sentence_joins_across_blocks_and_pages(self):
        self.assertEqual(p2e._word_token("", True), "")
        comma = p2e.join_broken_sentences(
            [
                _block("p", "After the comma,", y0=10, y1=22),
                _block("p", "the sentence goes on.", y0=24, y1=36),
            ]
        )
        self.assertEqual(len(comma), 1)
        names = p2e.join_broken_sentences(
            [
                _block("p", "Meet", y0=10, y1=22),
                _block("p", "Ada", y0=24, y1=36),
            ]
        )
        self.assertEqual(names[0].text, "Meet Ada")
        digits = p2e.join_broken_sentences(
            [
                _block("p", "The price is", y0=10, y1=22),
                _block("p", "12 dollars.", y0=24, y1=36),
            ]
        )
        self.assertEqual(len(digits), 1)
        apart = p2e.join_broken_sentences(
            [
                _block("p", "A finished thought", y0=10, y1=22),
                _block("p", "Next", y0=80, y1=92, indented=True),
            ]
        )
        self.assertEqual(len(apart), 2)
        bare = p2e.merge_text_blocks(_block("p", "Keep"), _block("p", ""))
        self.assertEqual(bare.text, "Keep")

        absorbed = p2e.absorb_split_pulls(
            [
                _block("h2", "A floated", size=14),
                _block("pull", "sentence continues here.", size=14),
            ]
        )
        self.assertEqual(absorbed[0].kind, "pull")
        self.assertIn("floated sentence", absorbed[0].text)

        rejoined = p2e.rejoin_pull_quotes(
            [
                _block("p", "feedback that"),
                _block("scene", "*"),
                _block("pull", "A floated sentence."),
                _block("p", "tempers our behavior."),
            ]
        )
        self.assertEqual(rejoined[0].text, "feedback that tempers our behavior.")

        pages = [p2e.Page(1, 500, 700, [], []), p2e.Page(2, 500, 700, [], [])]
        page_blocks = {
            1: [_block("h2", "A floated", size=14, page=1)],
            2: [_block("pull", "sentence continues.", size=14, page=2)],
        }
        p2e.merge_across_pages(pages, page_blocks, set())
        self.assertEqual(page_blocks[2][0].kind, "pull")
        self.assertIn("floated", page_blocks[2][0].text)

        page_blocks = {
            1: [_block("p", "The sentence ends.", page=1), _block("note", "Credit", size=8, page=1)],
            2: [_block("p", "starts a new page.", page=2)],
        }
        p2e.merge_across_pages(pages, page_blocks, {2})
        self.assertEqual(page_blocks[2][0].text, "starts a new page.")

    def test_titles_bookmarks_and_chapter_edges(self):
        self.assertTrue(p2e.outline_is_filename(""))
        self.assertTrue(p2e.outline_is_filename("layout.pdf"))
        self.assertTrue(p2e.outline_is_filename("Body copy"))
        self.assertTrue(p2e.outline_is_filename("The-Lost-Chapter-cover"))
        self.assertTrue(p2e.outline_is_filename("Foo-Bar"))
        self.assertFalse(p2e.outline_is_filename("Real Title"))
        self.assertTrue(p2e.outline_is_filename("independent71newy_0889"))
        self.assertTrue(p2e.outline_is_filename("Image 0001.tif"))
        self.assertTrue(p2e.outline_is_filename("scan 12"))
        self.assertFalse(p2e.outline_is_filename("The Psychology of Everyday Actions"))
        self.assertFalse(p2e.outline_is_filename("Page 12"))

        class TocDoc:
            def __init__(self, toc, pages):
                self._toc = toc
                self.page_count = pages

            def get_toc(self):
                return self._toc

        shallow = p2e.outline_starts(
            TocDoc([[0], [1, "Only", 0], [1, "Only", 3], [2, "Child A", 4], [2, "Child B", 8]], 12)
        )
        self.assertEqual(shallow, {3: "Only", 4: "Child A", 8: "Child B"})
        scans = p2e.outline_starts(
            TocDoc([[1, "independent71newy_0889", 1], [1, "independent71newy_0890", 2]], 5)
        )
        self.assertEqual(scans, {})
        images = p2e.outline_starts(
            TocDoc([[1, f"Image {number:04d}.tif", number] for number in range(1, 13)], 12)
        )
        self.assertEqual(images, {})
        mixed = p2e.outline_starts(
            TocDoc(
                [
                    [1, "Preface", 1],
                    [1, "Image 0002.tif", 4],
                    [1, "The Psychology of Everyday Actions", 8],
                ],
                20,
            )
        )
        self.assertEqual(mixed[1], "Preface")
        self.assertEqual(mixed[8], "The Psychology of Everyday Actions")
        # Artboard names still mark chapters. Only a run of image files is ignored.
        artboards = p2e.outline_starts(
            TocDoc(
                [
                    [1, "The-Lost-Chapter-cover", 1],
                    [1, "The Lost Chapter - Intro vF (1)", 2],
                    [1, "The Lost Chapter BODY", 3],
                ],
                12,
            )
        )
        self.assertEqual(set(artboards), {1, 2, 3})
        long = p2e.outline_starts(
            TocDoc(
                [
                    [1, "Intro", 1],
                    [1, "Intro", 5],
                    [2, "Real Intro", 5],
                    [1, "Appendix: Questions", 10],
                    [2, "Security", 80],
                    [2, "Security", 90],
                ],
                200,
            )
        )
        self.assertEqual(long[1], "Intro")
        self.assertEqual(long[5], "Real Intro")
        self.assertEqual(long[10], "Appendix: Questions")
        self.assertEqual(long[80], "Appendix: Security")
        self.assertIn("Security", long[90])

        style = p2e.Style()
        pages = [p2e.Page(1, 612, 792, [], []), p2e.Page(2, 612, 792, [], [])]
        logo = p2e.Block("h1", [(style, "Sapir")], 20, 2, 40, 60, 40)
        body = "A paragraph with enough letters to count as chapter body text for the split."
        page_blocks = {
            1: [p2e.Block("h1", [(style, "Opening")], 22, 1, 40, 70, 40), p2e.Block("p", [(style, body)], 11, 1, 80, 120, 40)],
            2: [logo],
        }
        chapters = p2e.split_chapters(pages, page_blocks, 18, {})
        self.assertEqual(len(chapters), 1)
        self.assertIn("Sapir", " ".join(block.text for block in chapters[0].blocks))

        scene_only = {1: [_block("scene", "*")]}
        self.assertEqual(p2e.split_chapters([p2e.Page(1, 612, 792, [], [])], scene_only, 18, {}), [])

        cover_blocks = [_block("p", "", poster=True, page=1), _block("h1", "Hi", size=20, page=1)]
        self.assertEqual(p2e.choose_title(cover_blocks, 1, True), "Cover")
        self.assertEqual(p2e.choose_title([_block("h2", "Only a heading")], 4, False), "Only a heading")
        self.assertEqual(p2e.choose_title([], 4, False), "Chapter 4")
        self.assertEqual(p2e.infer_book_title([], "  Notes  "), "Notes")
        self.assertEqual(p2e.infer_book_title([], None), "Untitled")
        short = p2e.Page(1, 612, 792, [_line(40, 80, 40, "Hi", size=20)], [])
        self.assertEqual(p2e.infer_book_title([short], "file.pdf"), "Untitled")
        title = _line(40, 300, 40, "BIG TITLE", size=28)
        subtitle = _line(40, 240, 80, "A subtitle", size=16)
        self.assertEqual(p2e.infer_book_title([p2e.Page(1, 612, 792, [title, subtitle, title], [])], ""), "Big Title: A subtitle")

    def test_glyph_helpers_and_paragraph_breaks(self):
        oblique = p2e.style_from_font_name("Face-Oblique")
        self.assertTrue(oblique.italic)
        self.assertTrue(p2e.style_from_font_name("Face-itali").italic)
        self.assertTrue(p2e.style_from_font_name("Face-Demi").bold)
        self.assertTrue(p2e.style_from_font_name("Face-Black").bold)
        self.assertTrue(p2e.style_from_font_name("Face-Heavy").bold)
        self.assertTrue(p2e.style_from_font_name("Face_SC700").smallcaps)
        self.assertEqual(p2e.clean_chars("o\ufb03ce\u00a0\u200b"), "office ")
        self.assertFalse(p2e.looks_tracked("AB CD"))
        self.assertEqual(p2e.collapse_tracked("A B C D E", [], 12), "ABCDE")
        self.assertEqual(p2e.smart_case("Already Mixed"), "Already Mixed")
        self.assertEqual(p2e.smart_case("fish & chips"), "Fish & Chips")
        self.assertEqual(p2e.smart_case("123"), "123")
        self.assertTrue(p2e.junk_metadata("draft.docx"))
        self.assertTrue(p2e.junk_metadata("Untitled"))
        self.assertTrue(p2e.junk_metadata("Microsoft Word - notes"))
        self.assertTrue(p2e.junk_metadata("Administrator"))
        self.assertFalse(p2e.junk_metadata("Martin Fowler"))
        self.assertEqual(p2e.as_int_color(3), 3)
        self.assertEqual(p2e.as_int_color((1.0, 0.0, 0.0)), 255 << 16)
        self.assertEqual(p2e.as_int_color((10, 20, 30)), (10 << 16) + (20 << 8) + 30)
        self.assertEqual(p2e.as_int_color("red"), 0)
        self.assertEqual(p2e.escape_text("a<b>\ufb01"), "a&lt;b&gt;fi")
        self.assertEqual(p2e.merge_pieces([(p2e.Style(), ""), (p2e.Style(), "A"), (p2e.Style(), "B")]), [(p2e.Style(), "AB")])
        self.assertEqual(p2e.rstrip_pieces([]), [])
        self.assertEqual(p2e.lstrip_pieces([]), [])
        self.assertEqual(p2e.join_line_pieces([[(p2e.Style(), "   ")], [(p2e.Style(), "next")]])[0][1].strip(), "next")
        span = p2e.Span("a\u00a0b", 12, p2e.Style(), 0, 0, 10, 20, chars=[("\u00ad", 0, 4, 10), ("\n", 4, 8, 10), ("\ue000", 8, 12, 10), ("c", 12, 16)])
        self.assertEqual(p2e.chars_to_text(span), "- c")
        self.assertEqual(p2e.Line([span]).y0, 10)
        self.assertEqual(p2e._baseline_groups([], 12), [])
        self.assertEqual(p2e._first_letter("..."), "")
        self.assertFalse(p2e._mostly_rtl([("a", 0, 1, 0)]))
        self.assertEqual(p2e._order_rtl_line([("\u05b7", 0, 1, 0)])[0][0], "\u05b7")
        wide = _line(10, 40, 10, "Left", size=11)
        indented_prev = _line(90, 200, 10, "Already in", size=11)
        nxt = _line(90, 200, 28, "Not an indent", size=11)
        self.assertFalse(p2e.is_first_line_indent(nxt, indented_prev, 40, 11))
        self.assertFalse(p2e.is_first_line_indent(_line(42, 80, 28, "Too small", size=11), wide, 40, 11))

        lines = [
            _line(72, 400, 100, "Same leading one.", size=12),
            _line(72, 400, 118, "Same leading two.", size=20),
            _line(200, 500, 140, "Far across.", size=12),
            _line(72, 400, 120, "Back up.", size=12),
            _line(72, 400, 160, "Body one.", size=12),
            _line(72, 400, 178, "Body two.", size=12),
            _line(72, 400, 196, "Body three.", size=12),
            _line(72, 400, 214, "Body four.", size=12),
            _line(72, 400, 232, "By the editor", size=12),
            _line(72, 400, 250, "Article", size=12),
            _line(72, 400, 268, "continues after.", size=12),
            _line(72, 400, 286, "1. A step", size=12),
        ]
        groups = p2e.group_lines(lines, 72, 12)
        self.assertGreater(len(groups), 4)
        self.assertEqual(p2e.body_margin([], 12), 0.0)

    def test_extraction_accepts_synthetic_traces_and_images(self):
        catalog = p2e.load_font_catalog(_FontDoc())
        self.assertEqual(len(catalog), 2)
        chosen = p2e.resolve_style(
            "Times-Roman",
            [("A", 0.5), ("B", 0.5)],
            [
                p2e.FontRec("Times-Roman", p2e.Style(), {"A": 0.5, "B": 0.5}, None),
                p2e.FontRec("Times-Roman-Extra", p2e.Style(italic=True), {"A": 0.9, "B": 0.9}, None),
            ],
        )
        self.assertFalse(chosen.italic)
        self.assertFalse(p2e.resolve_style("Unknown", [], []).italic)
        self.assertFalse(p2e._vertical_direction({"dir": "nope"}))
        self.assertEqual(p2e._space_vertical([("A", 0, 0, 0, 0)]), [("A", 0, 0, 0, 0)])
        # A rotated "m" is taller than its neighbors. The boxes still touch.
        time_chars = [
            ("t", 124.8, 133.0, 491.99, 494.27),
            ("i", 124.8, 133.0, 489.24, 491.06),
            ("m", 124.8, 133.0, 481.96, 488.78),
            ("e", 124.8, 133.0, 476.25, 480.80),
        ]
        self.assertEqual("".join(item[0] for item in p2e._space_vertical(time_chars, 2.28)), "time")
        stacked = [
            ("A", 10, 18, 100, 108),
            ("B", 10, 18, 91, 99),
            ("C", 10, 18, 70, 78),
        ]
        self.assertEqual("".join(item[0] for item in p2e._space_vertical(stacked, 3)), "AB C")
        style = p2e.Style()
        label = p2e.Span("Execution time [sec]", 8.2, style, 0, 124.8, 133.0, 320.8, vertical=True)
        tick = p2e.Span("0.06", 8.2, style, 0, 136.0, 152.7, 320.0)
        grouped = p2e.group_spans([label, tick])
        self.assertEqual(
            ["".join(span.text for span in group) for group in grouped],
            ["Execution time [sec]", "0.06"],
        )
        self.assertEqual(p2e._char_baseline((65, 0), 10, 12), 10 + 12 * 0.8)

        trace = _TracePage(
            [
                {"size": 0, "font": "Times", "chars": []},
                {"size": 12, "font": "Times", "color": (1.0, 0, 0), "chars": [(None,)]},
                {
                    "size": 12,
                    "font": "Wingdings",
                    "color": 0,
                    "chars": [(0xE100, 1, (10, 40), (10, 30, 20, 42))],
                },
                {
                    "size": 12,
                    "font": "Times-Roman",
                    "color": 0,
                    "dir": (0, -1),
                    "chars": [
                        (ord("A"), 1, "bad", (10, 90, 20, 102)),
                        (ord("B"), 1, (10, 80), (10, 70, 20, 82)),
                        (ord("C"), 1, (10, 40), (10, 30, 20, 42)),
                        (ord("\u00ad"), 1, (10, 20), (10, 10, 20, 22)),
                        (10, 1, (10, 16), (10, 8, 20, 18)),
                    ],
                },
            ]
        )
        lines = p2e.extract_lines(trace, catalog)
        self.assertTrue(any(span.ornament for line in lines for span in line.spans))
        self.assertTrue(any("A" in line.text for line in lines))

        self.assertEqual(p2e.extract_images(_BrokenImages(), object(), {}), [])
        images = p2e.extract_images(_ImagePage(), _ImageDoc(), {})
        self.assertEqual([image.ext for image in images], ["png"])

    def test_extraction_covers_font_advances_ornaments_and_odd_images(self):
        import pdf2epub_lib.extract as extract

        self.assertEqual(p2e.group_spans([]), [])
        bare = extract._ornament_span(12, p2e.Style(), 0, 3.0, None, None)
        self.assertEqual((bare.x0, bare.x1, bare.origin_y), (0.0, 0.0, 0.0))
        self.assertTrue(bare.ornament)

        ornament = _TracePage(
            [
                {
                    "size": 12,
                    "font": "Ornaments",
                    "color": 0,
                    "chars": [
                        (0xE100, 1, (10, 40), (10, 30, 20, 42)),
                        (0xE101, 1, (30, 40), (30, 20, 50, 48)),
                    ],
                }
            ]
        )
        lines = p2e.extract_lines(ornament, [])
        span = lines[0].spans[0]
        self.assertTrue(span.ornament)
        self.assertEqual((span.x0, span.x1), (10.0, 50.0))

        font_path = next(
            (
                path
                for path in (
                    Path("/System/Library/Fonts/Supplemental/Andale Mono.ttf"),
                    Path("/System/Library/Fonts/Supplemental/Arial.ttf"),
                    Path("/Library/Fonts/Arial.ttf"),
                )
                if path.is_file()
            ),
            None,
        )
        if font_path is not None:
            doc = fitz.open()
            page = doc.new_page()
            page.insert_font(fontname="F0", fontfile=str(font_path))
            page.insert_text((72, 72), "Hello", fontname="F0", fontsize=12)
            catalog = p2e.load_font_catalog(doc)
            embedded = [rec for rec in catalog if rec.advances]
            self.assertGreater(embedded[0].advances["A"], 0)
            doc.close()

        class _OddPage:
            def get_image_info(self, xrefs=True):
                return [
                    {"xref": 1, "bbox": (0, 0, 200, 17)},
                    {"xref": 2, "bbox": (10, 10, 90, 90)},
                    {"xref": 3, "bbox": (10, 100, 90, 180)},
                    {"xref": 4, "bbox": (10, 200, 90, 280)},
                ]

        class _OddDoc:
            def extract_image(self, xref):
                if xref == 2:
                    return {}
                if xref == 3:
                    return {"image": b"jpeg-bytes", "ext": "jpg"}
                if xref == 4:
                    return {"image": b"tiff-bytes", "ext": "tiff"}
                return {"image": b"other", "ext": "png"}

        class _Pix:
            n = 4

            def __init__(self, *args):
                pass

            def tobytes(self, kind):
                return b"png-bytes"

        original = extract.fitz.Pixmap
        extract.fitz.Pixmap = _Pix
        try:
            images = p2e.extract_images(_OddPage(), _OddDoc(), {})
        finally:
            extract.fitz.Pixmap = original
        self.assertEqual([(image.ext, image.data) for image in images], [("jpeg", b"jpeg-bytes"), ("png", b"png-bytes")])


class _FontPage:
    def get_fonts(self, full=True):
        return [
            (1, 0, 0, "ABCDEF+Times-Bold"),
            (1, 0, 0, "ABCDEF+Times-Bold"),
            (2, 0, 0, "NoPlus"),
        ]


class _FontDoc:
    page_count = 1

    def __getitem__(self, index):
        return _FontPage()

    def extract_font(self, xref):
        if xref == 1:
            raise RuntimeError("missing font")
        return ("NoPlus", "ttf", "Type1", b"")


class _TracePage:
    def __init__(self, traces):
        self.traces = traces

    def get_texttrace(self):
        return self.traces


class _BrokenImages:
    def get_image_info(self, xrefs=True):
        raise RuntimeError("no images")


class _ImagePage:
    def get_image_info(self, xrefs=True):
        return [
            {"xref": 0, "bbox": (0, 0, 10, 10)},
            {"xref": 1, "bbox": (0, 0, 10, 40)},
            {"xref": 2, "bbox": (0, 0, 200, 10)},
            {"xref": 3, "bbox": (10, 10, 80, 80)},
            {"xref": 3, "bbox": (10, 10, 80, 80)},
            {"xref": 4, "bbox": (10, 100, 80, 180)},
            {"xref": 5, "bbox": (10, 200, 90, 280)},
        ]


class _ImageDoc:
    def extract_image(self, xref):
        if xref == 3:
            return {"image": b"\x89PNG\r\n", "ext": "png"}
        if xref == 4:
            raise RuntimeError("missing")
        if xref == 5:
            return {"image": b"abc", "ext": "jp2"}
        return {}


def _out() -> Path:
    folder = Path(__file__).resolve().parents[1] / ".test-out"
    folder.mkdir(exist_ok=True)
    return folder


def _block(kind, text, size=12, page=1, y0=0, y1=None, x=40, **kwargs):
    if y1 is None:
        y1 = y0 + size
    style = kwargs.pop("style", p2e.Style())
    pieces = [(style, text)] if text else []
    return p2e.Block(kind, pieces, size, page, y0, y1, x, **kwargs)


def _mono_line(x0, y0, text, size=8, space=4.8):
    chars = []
    x = x0
    for ch in text:
        chars.append((ch, x, x + space * 0.9, y0))
        x += space
    span = p2e.Span(
        text=text,
        size=size,
        style=p2e.Style(mono=True),
        color=0,
        x0=x0,
        x1=x,
        origin_y=y0 + size * 0.8,
        chars=chars,
        spacewidth=space,
    )
    return p2e.Line([span])


def _spans_line(parts, y0, size=10, x0=72):
    spans = []
    x = x0
    for style, text in parts:
        width = max(len(text), 1) * size * 0.45
        spans.append(
            p2e.Span(
                text=text,
                size=size,
                style=style,
                color=0,
                x0=x,
                x1=x + width,
                origin_y=y0 + size,
            )
        )
        x += width
    return p2e.Line(spans)


def _line(x0, x1, y0, text, size=11):
    span = p2e.Span(
        text=text,
        size=size,
        style=p2e.Style(),
        color=0,
        x0=x0,
        x1=x1,
        origin_y=y0 + size,
        chars=[],
    )
    return p2e.Line([span])


def _write_layout_issue(path: Path) -> None:
    """A cover, then three article pages with two columns, a header, and a watermark."""
    doc = fitz.open()
    cover = doc.new_page()
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 400, 500), 0)
    pix.set_rect(pix.irect, (30, 60, 90))
    cover.insert_image(fitz.Rect(80, 120, 500, 640), pixmap=pix)
    cover.insert_text((180, 80), "Cover", fontsize=28)
    left = [
        "Alpha begins the left column.",
        "Alpha continues down the left.",
        "Alpha stays on the left side.",
        "Alpha closes the left column.",
    ]
    right = [
        "Omega begins the right column.",
        "Omega continues down the right.",
        "Omega stays on the right side.",
        "Omega closes the right column.",
    ]

    def article(page, number, heading):
        page.insert_text((220, 36), "Sample Journal", fontsize=9)
        page.insert_text((300, 770), str(number), fontsize=9)
        if heading:
            page.insert_text((72, 100), "Two Columns", fontsize=22)
        y = 130
        for line in left:
            page.insert_text((72, y), line, fontsize=11)
            y += 22
        y = 130
        for line in right:
            page.insert_text((360, y), line, fontsize=11)
            y += 22
        if number == 3:
            page.insert_text((200, 460), "oceanofpdf.com", fontsize=12)

    article(doc.new_page(), 2, True)
    article(doc.new_page(), 3, False)
    article(doc.new_page(), 4, False)
    doc.set_toc([[1, "Cover", 1], [1, "Two Columns", 2]])
    doc.save(path)
    doc.close()


def _write_sample(path: Path) -> None:
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 80), "The Sample Chapter", fontsize=24, fontname="times-bold")
    rect = fitz.Rect(72, 110, 400, 250)
    page.insert_textbox(
        rect,
        "This paragraph is long enough to wrap across several lines in the test document so the extractor must join them.",
        fontsize=11,
        fontname="times-roman",
    )
    page.insert_text((72, 300), "Words are hyphen-", fontsize=11, fontname="times-roman")
    page.insert_text((72, 314), "ated across a line.", fontsize=11, fontname="times-roman")
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 48, 48), 0)
    pix.set_rect(pix.irect, (180, 40, 40))
    page.insert_image(fitz.Rect(72, 340, 140, 408), pixmap=pix)

    second = doc.new_page()
    second.insert_text((72, 80), "Second Thoughts", fontsize=24, fontname="times-bold")
    second.insert_textbox(
        fitz.Rect(72, 110, 420, 360),
        "An italic follow up that should stay emphasized. " * 8,
        fontsize=11,
        fontname="times-italic",
    )
    doc.save(path)
    doc.close()


class OcrTests(unittest.TestCase):
    def test_items_become_lines_with_size_and_emphasis(self):
        lines = p2e.lines_from_items(
            [
                SimpleNamespace(text="Hello", x=72, y=100, width=40, height=12, font_size=12, font_name="Times"),
                SimpleNamespace(text="there", x=116, y=100, width=40, height=12, font_size=12, font_name="Times-Italic"),
                SimpleNamespace(text="Next line", x=72, y=130, width=80, height=20, font_size=None, font_name=None),
                SimpleNamespace(text="   ", x=72, y=160, width=20, height=12, font_size=12, font_name="Times"),
                {"text": "skip", "x": None, "y": 10, "width": 10, "height": 10},
            ]
        )
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0].text, "Hello there")
        self.assertTrue(lines[0].spans[1].style.italic)
        self.assertEqual(lines[1].text, "Next line")
        self.assertAlmostEqual(lines[1].size, 18.0)

    def test_ocr_flag_reads_a_scanned_page_and_drops_the_scan(self):
        folder = _out()
        scanned = folder / "scanned-ocr.pdf"
        epub_path = folder / "scanned-ocr.epub"
        doc = fitz.open()
        page = doc.new_page()
        page.insert_text((72, 72), "Hi", fontsize=12)
        pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 80, 80), 1)
        page.insert_image(page.rect, pixmap=pix)
        doc.save(scanned)
        doc.close()

        sentence = "A scanned paragraph about water quality stayed clear."
        parser = SimpleNamespace(
            parse=lambda _path: SimpleNamespace(
                pages=[
                    SimpleNamespace(
                        page_num=1,
                        text_items=[
                            SimpleNamespace(
                                text=sentence,
                                x=72.0,
                                y=120.0,
                                width=420.0,
                                height=14.0,
                                font_size=12.0,
                                font_name="Times-Roman",
                            )
                        ],
                    )
                ]
            )
        )
        import pdf2epub_lib.convert as convert_mod

        original = convert_mod.fill_sparse_pages

        def wrapped(pdf_path, pages, all_pages=False):
            return original(pdf_path, pages, parser=parser, all_pages=all_pages)

        convert_mod.fill_sparse_pages = wrapped
        try:
            result = p2e.convert(scanned, output=epub_path, ocr=True, title="Water")
        finally:
            convert_mod.fill_sparse_pages = original
        self.assertGreater(result.word_count, 5)
        with zipfile.ZipFile(epub_path) as archive:
            html = "\n".join(
                archive.read(name).decode("utf-8") for name in archive.namelist() if name.endswith(".xhtml")
            )
        self.assertIn("water quality", html)
        self.assertNotIn('class="poster"', html)

    def test_ocr_keeps_a_text_page_and_reports_an_empty_read(self):
        page = p2e.Page(
            number=1,
            width=612,
            height=792,
            lines=[_line(72, 400, 100, "Plenty of body text that already lives in the file.")],
            images=[],
        )

        class Boom:
            def parse(self, _path):
                raise AssertionError("a text page should not be sent to OCR")

        self.assertEqual(p2e.fill_sparse_pages(Path("unused.pdf"), [page], parser=Boom()), 0)
        self.assertIn("Plenty of body", page.lines[0].text)
        replacement = SimpleNamespace(
            parse=lambda _path: SimpleNamespace(
                pages=[
                    SimpleNamespace(
                        page_num=1,
                        text_items=[
                            SimpleNamespace(
                                text="Fresh OCR text that replaces the old layer completely.",
                                x=72.0,
                                y=100.0,
                                width=420.0,
                                height=14.0,
                                font_size=12.0,
                                font_name="OCR",
                            )
                        ],
                    )
                ]
            )
        )
        self.assertEqual(p2e.fill_sparse_pages(Path("unused.pdf"), [page], parser=replacement, all_pages=True), 1)
        self.assertIn("Fresh OCR", page.lines[0].text)

        folder = _out()
        scanned = folder / "empty-ocr.pdf"
        doc = fitz.open()
        doc.new_page().insert_text((72, 72), "Hi", fontsize=12)
        doc.save(scanned)
        doc.close()
        empty = SimpleNamespace(parse=lambda _path: SimpleNamespace(pages=[SimpleNamespace(page_num=1, text_items=[])]))
        import pdf2epub_lib.convert as convert_mod

        original = convert_mod.fill_sparse_pages

        def wrapped(pdf_path, pages, all_pages=False):
            return original(pdf_path, pages, parser=empty, all_pages=all_pages)

        convert_mod.fill_sparse_pages = wrapped
        try:
            with self.assertRaises(ValueError) as caught:
                p2e.convert(scanned, ocr=True)
        finally:
            convert_mod.fill_sparse_pages = original
        self.assertIn("OCRia-nano-1", str(caught.exception))

    def test_the_command_accepts_ocr(self):
        folder = _out()
        scanned = folder / "cli-ocr.pdf"
        epub_path = folder / "cli-ocr.epub"
        doc = fitz.open()
        doc.new_page().insert_text((72, 72), "Hi", fontsize=12)
        doc.save(scanned)
        doc.close()
        import pdf2epub_lib.convert as convert_mod

        original = convert_mod.fill_sparse_pages

        def wrapped(pdf_path, pages, all_pages=False):
            return original(
                pdf_path,
                pages,
                parser=SimpleNamespace(
                    parse=lambda _path: SimpleNamespace(
                        pages=[
                            SimpleNamespace(
                                page_num=1,
                                text_items=[
                                    SimpleNamespace(
                                        text="The command read this scanned sentence cleanly.",
                                        x=72.0,
                                        y=140.0,
                                        width=400.0,
                                        height=14.0,
                                        font_size=12.0,
                                        font_name="Times",
                                    )
                                ],
                            )
                        ]
                    )
                ),
                all_pages=all_pages,
            )

        convert_mod.fill_sparse_pages = wrapped
        out = StringIO()
        try:
            with redirect_stdout(out):
                code = p2e.main([str(scanned), "-o", str(epub_path), "--ocr", "--title", "CLI Scan"])
        finally:
            convert_mod.fill_sparse_pages = original
        self.assertEqual(code, 0)
        self.assertIn("CLI Scan", out.getvalue())
        self.assertTrue(epub_path.is_file())

    def test_ocr_drops_a_running_head_and_a_page_number(self):
        page = p2e.Page(1, 500, 720, [], [])
        parser = SimpleNamespace(
            parse=lambda _path: SimpleNamespace(
                pages=[
                    SimpleNamespace(
                        page_num=1,
                        text_items=[
                            SimpleNamespace(
                                text="Running Head",
                                x=180.0,
                                y=36.0,
                                width=120.0,
                                height=11.0,
                                font_size=11.0,
                                font_name="OCR",
                            ),
                            SimpleNamespace(
                                text="A scanned paragraph about water quality stayed clear.",
                                x=72.0,
                                y=120.0,
                                width=400.0,
                                height=12.0,
                                font_size=12.0,
                                font_name="OCR",
                            ),
                            SimpleNamespace(
                                text="39",
                                x=250.0,
                                y=680.0,
                                width=16.0,
                                height=9.0,
                                font_size=9.0,
                                font_name="OCR",
                            ),
                        ],
                        blocks=[
                            SimpleNamespace(kind="page_header", text_item_indices=[0], bbox=None),
                            SimpleNamespace(kind="paragraph", text_item_indices=[1], bbox=None),
                            SimpleNamespace(kind="page_footer", text_item_indices=[2], bbox=None),
                        ],
                    )
                ]
            )
        )
        self.assertEqual(p2e.fill_sparse_pages(Path("unused.pdf"), [page], parser=parser), 1)
        self.assertTrue(page.ocr)
        text = "\n".join(line.text for line in page.lines)
        self.assertIn("water quality", text)
        self.assertNotIn("Running Head", text)
        self.assertNotIn("39", text)

    def test_ocr_size_noise_stays_prose_and_a_statement_stays_code(self):
        body = 11.4
        page = p2e.Page(
            1,
            500,
            720,
            [
                _line(72, 280, 100, "21.1 How to decide what matters?", size=13.8),
                _line(72, 210, 140, "6.1 Storage", size=13.7),
                _line(72, 430, 180, "The disappoint-", size=13.6),
                _line(72, 430, 194, "ments continued in the", size=11.4),
                _line(72, 220, 208, "student projects.", size=9.1),
                _line(96, 360, 236, "void backspace(Cursor cursor);", size=11.4),
                _line(96, 340, 250, "void delete(Cursor cursor);", size=13.5),
            ],
            [],
            ocr=True,
        )
        digital = p2e.Page(2, 500, 720, [_line(72, 430, 180, "The disappoint-", size=13.6)], [])
        p2e.refine_ocr_lines([page, digital], body)
        self.assertAlmostEqual(digital.lines[0].size, 13.6)
        self.assertAlmostEqual(page.lines[0].size, 13.8)
        self.assertAlmostEqual(page.lines[1].size, 13.7)
        self.assertAlmostEqual(page.lines[2].size, body)
        self.assertAlmostEqual(page.lines[4].size, body)
        self.assertTrue(page.lines[5].mono)
        self.assertTrue(page.lines[6].mono)
        blocks = p2e.build_blocks(page, body, body * 1.9, 0, {})
        headings = [block.text for block in blocks if block.kind == "h2"]
        prose = " ".join(block.text for block in blocks if block.kind == "p")
        code = "\n".join(block.text for block in blocks if block.kind == "pre")
        self.assertEqual(headings, ["21.1 How to decide what matters?", "6.1 Storage"])
        self.assertIn("The disappointments continued in the student projects.", prose)
        self.assertIn("void backspace(Cursor cursor);", code)
        self.assertIn("void delete(Cursor cursor);", code)

    def test_a_wrapped_display_title_is_one_heading(self):
        page = p2e.Page(
            1,
            500,
            720,
            [
                _line(72, 160, 150, "Chapter 6", size=25),
                _line(72, 400, 200, "General Modules are", size=27),
                _line(72, 160, 228, "Deeper", size=23),
            ],
            [],
        )
        blocks = p2e.build_blocks(page, 11.0, 20.0, 0, {})
        headings = [block.text for block in blocks if block.kind == "h1"]
        self.assertEqual(headings, ["Chapter 6", "General Modules are Deeper"])
        # A printed face still stacks a long second line. Overlapping OCR
        # statements, a point or two apart, stay separate.
        stacked = p2e.Page(
            1,
            500,
            720,
            [
                _line(72, 420, 200, "Grokking Simplicity", size=28),
                _line(72, 480, 236, "Taming Complex Software With Functional Thinking", size=28),
            ],
            [],
        )
        stacked_heads = [block.text for block in p2e.build_blocks(stacked, 12.0, 22.0, 0, {}) if block.kind == "h1"]
        self.assertEqual(stacked_heads, ["Grokking Simplicity Taming Complex Software With Functional Thinking"])
        statements = p2e.Page(
            1,
            500,
            720,
            [
                _line(72, 460, 286, "Individuals and interactions over processes and tools", size=28.4),
                _line(72, 480, 310, "Working software over comprehensive documentation", size=30.0),
            ],
            [],
        )
        statement_heads = [block.text for block in p2e.build_blocks(statements, 12.8, 24.0, 0, {}) if block.kind == "h1"]
        self.assertEqual(
            statement_heads,
            [
                "Individuals and interactions over processes and tools",
                "Working software over comprehensive documentation",
            ],
        )

    def test_a_wrapped_chapter_title_stacks_across_heading_sizes(self):
        body = 12.5
        cutoff = body * 1.9
        psychology = p2e.Page(
            1,
            500,
            720,
            [
                _line(110, 400, 71, "THE PSYCHOLOGY", size=27.1),
                _line(159, 360, 107, "OF EVERYDAY", size=23.4),
                _line(215, 400, 136, "ACTIONS", size=28.9),
            ],
            [],
        )
        knowledge = p2e.Page(
            5,
            500,
            720,
            [
                _line(138, 400, 72, "KNOWLEDGE IN", size=22.7),
                _line(105, 420, 103, "THE HEAD AND IN", size=26.1),
                _line(185, 400, 138, "THE WORLD", size=21.6),
            ],
            [],
        )
        design = p2e.Page(
            2,
            500,
            720,
            [
                _line(283, 340, 88, "THE", size=18),
                _line(236, 400, 116, "DESIGN", size=23.6),
                _line(187, 420, 150, "CHALLENGE", size=22.7),
            ],
            [],
        )
        number = p2e.Page(3, 500, 720, [_line(225, 320, 46, "1211", size=31.8)], [])
        year = p2e.Page(4, 500, 720, [_line(200, 360, 80, "1984", size=28)], [])
        self.assertEqual(
            [block.text for block in p2e.build_blocks(psychology, body, cutoff, 0, {}) if block.kind == "h1"],
            ["THE PSYCHOLOGY OF EVERYDAY ACTIONS"],
        )
        self.assertEqual(
            [block.text for block in p2e.build_blocks(knowledge, body, cutoff, 0, {}) if block.kind == "h1"],
            ["KNOWLEDGE IN THE HEAD AND IN THE WORLD"],
        )
        self.assertEqual(
            [block.text for block in p2e.build_blocks(design, body, cutoff, 0, {}) if block.kind == "h1"],
            ["THE DESIGN CHALLENGE"],
        )
        self.assertEqual(
            [block.kind for block in p2e.build_blocks(number, body, cutoff, 0, {})],
            ["p"],
        )
        self.assertEqual(
            [block.kind for block in p2e.build_blocks(year, body, cutoff, 0, {})],
            ["h1"],
        )

    def test_a_wrapped_ocr_sentence_is_not_a_heading(self):
        body = 12.8
        page = p2e.Page(
            1,
            500,
            720,
            [
                _line(72, 430, 100, "Welcome changing requirements, even late in development. Agile", size=20),
                _line(72, 420, 128, "processes harness change for the customer's advantage.", size=12.8),
                _line(72, 280, 180, "6.1 Storage", size=16.5),
                _line(72, 430, 210, "The module keeps one value.", size=12.8),
                _line(72, 460, 250, "Working software is the primary measure of progress.", size=20),
                _line(72, 430, 278, "The team delivers a useful increment.", size=12.8),
            ],
            [],
            ocr=True,
        )
        p2e.refine_ocr_lines([page], body)
        self.assertAlmostEqual(page.lines[0].size, body)
        self.assertAlmostEqual(page.lines[2].size, 16.5)
        blocks = p2e.build_blocks(page, body, body * 1.9, 0, {})
        headings = [block.text for block in blocks if block.kind in {"h1", "h2"}]
        prose = " ".join(block.text for block in blocks if block.kind == "p")
        self.assertEqual(headings, ["6.1 Storage"])
        self.assertAlmostEqual(page.lines[4].size, body)
        self.assertIn("Welcome changing requirements", prose)
        self.assertIn("customer's advantage", prose)
        self.assertIn("primary measure of progress", prose)

    def test_an_uncertain_ocr_word_is_dropped(self):
        page = p2e.Page(1, 500, 720, [], [])
        parser = SimpleNamespace(
            parse=lambda _path: SimpleNamespace(
                pages=[
                    SimpleNamespace(
                        page_num=1,
                        text_items=[
                            SimpleNamespace(
                                text="IBTSOT",
                                x=40.0,
                                y=20.0,
                                width=200.0,
                                height=80.0,
                                font_size=80.0,
                                font_name="OCR",
                                confidence=0.46,
                            ),
                            SimpleNamespace(
                                text="DODD",
                                x=80.0,
                                y=240.0,
                                width=80.0,
                                height=29.0,
                                font_size=29.0,
                                font_name="OCR",
                                confidence=0.60,
                            ),
                            SimpleNamespace(
                                text="A scanned paragraph about water quality stayed clear.",
                                x=72.0,
                                y=200.0,
                                width=400.0,
                                height=14.0,
                                font_size=12.0,
                                font_name="OCR",
                                confidence=0.98,
                            ),
                        ],
                        blocks=[],
                    )
                ]
            )
        )
        self.assertEqual(p2e.fill_sparse_pages(Path("unused.pdf"), [page], parser=parser), 1)
        text = "\n".join(line.text for line in page.lines)
        self.assertNotIn("IBTSOT", text)
        self.assertNotIn("DODD", text)
        self.assertIn("water quality", text)

    def test_ocr_stacked_title_keeps_the_author_with_an_initial_a(self):
        page = p2e.Page(
            1,
            500,
            720,
            [
                _line(200, 280, 80, "THE", size=30.4),
                _line(150, 360, 118, "DESIGN", size=41.1),
                _line(90, 400, 164, "OF EVERYDAY", size=36.7),
                _line(160, 340, 206, "THINGS", size=39.3),
                _line(95, 400, 280, "Donald A. Norman", size=36.6),
            ],
            [],
            ocr=True,
        )
        self.assertEqual(p2e.infer_book_title([page], ""), "The Design Of Everyday Things")
        self.assertEqual(p2e.infer_cover_author([page]), "Donald A. Norman")

    def test_a_comma_list_is_not_the_author(self):
        page = p2e.Page(
            1,
            500,
            720,
            [
                _line(40, 400, 40, "IBTSOT", size=80),
                _line(40, 400, 160, "Principles, Patterns, and Practices", size=28),
                _line(40, 300, 230, "Robert C. Martin", size=18),
            ],
            [],
        )
        self.assertEqual(p2e.infer_cover_author([page]), "Robert C. Martin")
        cover = p2e.Page(
            1,
            500,
            720,
            [
                _line(40, 420, 80, "Principles, Patterns, and Practices", size=47),
                _line(40, 280, 400, "Robert C. Martin", size=40),
            ],
            [],
            ocr=True,
        )
        copyright_page = p2e.Page(
            4,
            500,
            720,
            [
                _line(40, 360, 80, "Agile Software", size=62),
                _line(40, 300, 150, "Development", size=54),
                _line(40, 280, 240, "Robert Cecil Martin", size=26),
            ],
            [],
            ocr=True,
        )
        self.assertEqual(
            p2e.infer_book_title([cover, copyright_page], ""),
            "Agile Software Development",
        )
        self.assertEqual(p2e.infer_cover_author([cover, copyright_page]), "Robert C. Martin")

    def test_a_lowercase_ocr_line_joins_the_sentence(self):
        body = 12.8
        page = p2e.Page(
            1,
            500,
            720,
            [
                _line(72, 430, 120, "Our highest priority is to satisfy the customer through early and", size=body),
                _line(72, 400, 140, "continuous delivery of valuable software.", size=19.3),
            ],
            [],
            ocr=True,
        )
        p2e.refine_ocr_lines([page], body)
        blocks = p2e.build_blocks(page, body, body * 1.9, 0, {})
        text = " ".join(block.text for block in blocks)
        self.assertIn("early and continuous delivery of valuable software.", text)
        self.assertFalse(any(block.kind == "h2" for block in blocks))


if __name__ == "__main__":
    unittest.main()
