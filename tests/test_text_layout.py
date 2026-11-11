from __future__ import annotations

import hashlib
import math
import os
import random
import subprocess
import sys
import time
import unicodedata
import unittest
from pathlib import Path

from cdm_ir.spatial.text_layout import (
    Cell,
    JoinedText,
    Segment,
    TableGrid,
    TableReading,
    TextBox,
    join_same_line,
    read_tables,
    table_bands,
    table_grids,
)


REPO_ROOT = Path(__file__).resolve().parents[1]
REAL_OUTPUTS = REPO_ROOT / "outputs" / "official-structure"
REAL_SHEETS = REAL_OUTPUTS / "presenter-view" / "sheets"

H = 3.0


def width_of(text: str, h: float = H) -> float:
    return h * sum(1.0 if unicodedata.east_asian_width(char) in {"W", "F"} else 0.6 for char in text)


def tb(handle: str, text: str, x: float, y: float, h: float = H) -> TextBox:
    """Upright text with its bottom-left corner at (x, y) and a box from the glyph advances."""

    return TextBox(handle, text, bbox=(x, y, x + width_of(text, h), y + h), insert=(x, y), height=h)


def rotated(handle: str, text: str, x: float, y: float, angle: float, h: float = H) -> TextBox:
    return TextBox(handle, text, insert=(x, y), height=h, rotation_deg=angle)


def drawn(handle: str, text: str, bbox: tuple[float, float, float, float], h: float) -> TextBox:
    """Upright text with a box as measured on a drawing (not estimated from the glyphs)."""

    return TextBox(handle, text, bbox=bbox, insert=bbox[:2], height=h)


def after(box: TextBox, handle: str, text: str, gap: float, h: float = H, dy: float = 0.0) -> TextBox:
    """A text starting ``gap`` (drawing units) after ``box`` on its baseline shifted by ``dy``."""

    return tb(handle, text, box.bbox[2] + gap, box.bbox[1] + dy, h)


def seg(handle: str, x0: float, y0: float, x1: float, y1: float) -> Segment:
    return Segment(handle, (x0, y0), (x1, y1))


def by_handle(results: list[JoinedText], handle: str) -> JoinedText:
    return next(item for item in results if handle in item.handles)


def groups(results: list[JoinedText]) -> list[tuple[str, ...]]:
    return [item.handles for item in results]


def note_codes(item) -> set[str]:
    return {note.code for note in item.notes}


class TextBoxTests(unittest.TestCase):
    def test_bbox_is_normalised(self) -> None:
        box = TextBox("A", "x", bbox=(10, 5, 0, 0))
        self.assertEqual(box.bbox, (0.0, 0.0, 10.0, 5.0))
        self.assertIsNone(box.height)

    def test_height_comes_from_the_bbox_when_absent(self) -> None:
        joined = join_same_line([TextBox("A", "ab", bbox=(0, 0, 4, 2.5))])
        self.assertEqual(joined[0].height, 2.5)

    def test_needs_a_bbox_or_an_insert_point_and_a_height(self) -> None:
        with self.assertRaises(ValueError):
            TextBox("A", "x")
        with self.assertRaises(ValueError):
            TextBox("A", "x", insert=(0, 0))
        TextBox("A", "x", insert=(0, 0), height=3)

    def test_rejects_bad_numbers(self) -> None:
        for kwargs in (
            {"bbox": (0, 0, math.nan, 1)},
            {"bbox": (0, 0, 1)},
            {"insert": (0, math.inf), "height": 3},
            {"insert": (0, 0), "height": 0},
            {"insert": (0, 0), "height": -1},
            {"insert": (0, 0), "height": 3, "rotation_deg": math.nan},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                TextBox("A", "x", **kwargs)

    def test_segment_length_and_frozen(self) -> None:
        piece = Segment("S", (0, 0), (3, 4))
        self.assertEqual(piece.length, 5.0)
        with self.assertRaises(AttributeError):
            piece.handle = "T"  # type: ignore[misc]


class SameLineTests(unittest.TestCase):
    def test_pieces_of_one_line_join_with_handles_and_spans(self) -> None:
        a = tb("A", "2.本工程防水的设计抗渗等级为", 0, 0, h=4.6)
        b = after(a, "B", "P8", gap=1.0 * 4.6, h=3.85)
        [joined] = join_same_line([a, b])
        self.assertEqual(joined.text, "2.本工程防水的设计抗渗等级为P8")
        self.assertEqual(joined.handles, ("A", "B"))
        self.assertEqual(joined.span("A"), (0, 15))
        self.assertEqual(joined.span("B"), (15, 17))
        self.assertEqual(joined.part_at(15).handle, "B")
        self.assertEqual(joined.handles_for(10, 17), ("A", "B"))
        self.assertEqual(joined.line_count, 1)
        for part in joined.parts:
            self.assertEqual(joined.text[part.start:part.end], {"A": a.text, "B": b.text}[part.handle])

    def test_space_only_between_ascii_letters_or_digits(self) -> None:
        a = tb("A", "C30", 0, 0)
        b = after(a, "B", "HRB400", gap=H)
        self.assertEqual(join_same_line([a, b])[0].text, "C30 HRB400")
        c = tb("C", "混凝土", 0, 0)
        d = after(c, "D", "C30", gap=H)
        joined = join_same_line([c, d])[0]
        self.assertEqual(joined.text, "混凝土C30")
        self.assertEqual(joined.span("D"), (3, 6))
        e = tb("E", "C30", 0, 0)
        f = after(e, "F", "以上", gap=H)
        self.assertEqual(join_same_line([e, f])[0].text, "C30以上")

    def test_baseline_near_miss(self) -> None:
        a = tb("A", "基础顶面", 0, 0)
        inside = after(a, "B", "以上", gap=H, dy=0.2 * H)
        outside = after(a, "B", "以上", gap=H, dy=0.3 * H)
        self.assertEqual(groups(join_same_line([a, inside])), [("A", "B")])
        self.assertEqual(sorted(groups(join_same_line([a, outside]))), [("A",), ("B",)])

    def test_height_ratio(self) -> None:
        a = tb("A", "抗渗等级", 0, 0)
        small = after(a, "B", "P6", gap=H, h=0.54 * H)
        result = join_same_line([a, small])
        self.assertEqual(len(result), 2)
        self.assertIn("not_joined_height", note_codes(by_handle(result, "A")))
        self.assertIn("not_joined_height", note_codes(by_handle(result, "B")))
        fair = after(a, "B", "P6", gap=H, h=0.84 * H)
        self.assertEqual(groups(join_same_line([a, fair])), [("A", "B")])

    def test_wide_gap_is_flagged_then_unrelated(self) -> None:
        a = tb("A", "垫层", 0, 0)
        near = after(a, "B", "C15", gap=2.75 * H)
        result = join_same_line([a, near])
        self.assertEqual(len(result), 2)
        self.assertEqual({note.handles for note in by_handle(result, "A").notes}, {("A", "B")})
        self.assertEqual(note_codes(by_handle(result, "B")), {"not_joined_wide_gap"})
        far = after(a, "B", "C15", gap=4.8 * H)
        result = join_same_line([a, far])
        self.assertEqual(len(result), 2)
        self.assertFalse(any(item.notes for item in result))

    def test_overlap_is_flagged(self) -> None:
        a = tb("A", "混凝土强度等级", 0, 0)
        b = tb("B", "C30", a.bbox[2] - 2.0 * H, 0)
        result = join_same_line([a, b])
        self.assertEqual(len(result), 2)
        self.assertIn("not_joined_overlap", note_codes(by_handle(result, "B")))

    def test_small_overlap_of_estimated_boxes_still_joins(self) -> None:
        a = tb("A", "混凝土强度等级", 0, 0)
        b = tb("B", "C30", a.bbox[2] - 0.3 * H, 0)
        self.assertEqual(groups(join_same_line([a, b])), [("A", "B")])

    def test_ruling_line_separates(self) -> None:
        a = tb("A", "垫层", 0, 0)
        b = after(a, "B", "C15", gap=H)
        x = a.bbox[2] + 0.5 * H
        rule = seg("R", x, -1.0, x, H + 1.0)
        self.assertEqual(len(join_same_line([a, b], [rule])), 2)
        tick = seg("T", x, H - 0.4, x, H + 1.0)
        self.assertEqual(groups(join_same_line([a, b], [tick])), [("A", "B")])
        underline = seg("U", -1.0, -0.5, 30.0, -0.5)
        self.assertEqual(groups(join_same_line([a, b], [underline])), [("A", "B")])

    def test_numbered_item_on_the_right_is_never_joined(self) -> None:
        a = tb("A", "按图施工", 0, 0)
        for text in ("2.其余做法", "(2)其余做法", "（二）其余", "二、其余", "a)其余", "②其余"):
            with self.subTest(text=text):
                b = after(a, "B", text, gap=H)
                result = join_same_line([a, b])
                self.assertEqual(len(result), 2)
                self.assertFalse(any(item.notes for item in result))
        b = after(a, "B", "1.5倍锚固长度", gap=H)
        self.assertEqual(groups(join_same_line([a, b])), [("A", "B")])

    def test_column_margin_blocks_unless_the_left_text_is_a_bare_numeral(self) -> None:
        texts = []
        for row, label in enumerate(("名称甲", "名称乙", "名称丙")):
            y = -2.0 * H * row
            texts.append(tb(f"L{row}", label, 0, y))
            texts.append(tb(f"R{row}", f"取值{row}号", 12.0, y))
        result = join_same_line(texts)
        self.assertEqual(len(result), 6)
        self.assertIn("not_joined_column", note_codes(by_handle(result, "R1")))
        markers = []
        for row in range(3):
            y = -2.0 * H * row
            markers.append(tb(f"M{row}", f"{row + 1}.", 0, y))
            markers.append(tb(f"S{row}", f"第{row + 1}条说明", 4.5, y))
        result = join_same_line(markers)
        self.assertEqual(groups(result), [("M0", "S0"), ("M1", "S1"), ("M2", "S2")])

    def test_rotated_90_text_joins_along_its_reading_direction(self) -> None:
        a = rotated("A", "基础顶面", 10.0, 0.0, 90.0)
        b = rotated("B", "以上", 10.0, width_of("基础顶面") + H, 90.0)
        [joined] = join_same_line([a, b])
        self.assertEqual(joined.handles, ("A", "B"))
        self.assertEqual(joined.rotation_deg, 90.0)
        side = rotated("C", "以上", 10.0 + H, 0.0, 90.0)
        self.assertEqual(len(join_same_line([a, side])), 2)

    def test_arbitrary_angle(self) -> None:
        angle = 30.0
        u = (math.cos(math.radians(angle)), math.sin(math.radians(angle)))
        a = rotated("A", "混凝土", 5.0, 5.0, angle)
        step = width_of("混凝土") + 0.5 * H
        b = rotated("B", "C30", 5.0 + step * u[0], 5.0 + step * u[1], angle)
        [joined] = join_same_line([a, b])
        self.assertEqual(joined.text, "混凝土C30")
        self.assertAlmostEqual(joined.rotation_deg, angle, places=6)

    def test_different_rotations_never_join(self) -> None:
        a = tb("A", "混凝土", 0, 0)
        b = rotated("B", "C30", a.bbox[2] + 0.5 * H, 0.0, 90.0)
        self.assertEqual(len(join_same_line([a, b])), 2)
        nearly = rotated("C", "C30", a.bbox[2] + 0.5 * H, 0.0, 0.5)
        self.assertEqual(groups(join_same_line([a, nearly])), [("A", "C")])
        upside = rotated("D", "C30", a.bbox[2] + 0.5 * H, 0.0, 180.0)
        self.assertEqual(len(join_same_line([a, upside])), 2)

    def test_partition_reading_order_and_determinism(self) -> None:
        texts = [
            tb("T1", "1.本工程结构安全等级为二级,设计使用年限为", 0, 20),
            tb("T2", "50年。", 0, 20 - 1.6 * H),
            tb("T3", "2.抗渗等级", 0, 0),
            tb("T4", "P8", width_of("2.抗渗等级") + H, 0),
            tb("T5", "备注", 100, 20),
            tb("T6", "  ", 100, 0),
            tb("T7", "第一行\n第二行", 100, -20),
        ]
        first = join_same_line(texts)
        self.assertEqual(sorted(h for item in first for h in item.handles), sorted(t.handle for t in texts))
        self.assertEqual(groups(first), [("T1", "T2"), ("T5",), ("T3", "T4"), ("T6",), ("T7",)])
        shuffled = list(texts)
        random.Random(7).shuffle(shuffled)
        self.assertEqual(join_same_line(shuffled), first)
        self.assertEqual(join_same_line(texts), first)

    def test_empty_input(self) -> None:
        self.assertEqual(join_same_line([]), [])

    def test_one_character_script(self) -> None:
        unit = tb("A", "3.5 KN/m", 0, 0)
        two = tb("B", "2", unit.bbox[2] + 0.1 * H, 0.5 * H, h=0.6 * H)
        [joined] = join_same_line([unit, two])
        self.assertEqual(joined.text, "3.5 KN/m2")
        self.assertEqual([part.script for part in joined.parts], [None, "superscript"])
        index = tb("C", "As", 0, 0)
        low = tb("D", "1", index.bbox[2] + 0.1 * H, -0.3 * H, h=0.6 * H)
        [joined] = join_same_line([index, low])
        self.assertEqual((joined.text, joined.parts[1].script), ("As1", "subscript"))
        far = tb("B", "2", unit.bbox[2] + 1.0 * H, 0.5 * H, h=0.6 * H)
        self.assertEqual(len(join_same_line([unit, far])), 2)
        dimension = tb("E", "550", unit.bbox[2] + 0.1 * H, 0.5 * H, h=0.6 * H)
        self.assertEqual(len(join_same_line([unit, dimension])), 2)

    def test_symbol_drawn_over_a_blank_is_an_overlay(self) -> None:
        text = "纵筋为T4 18;B4 18,箍筋为 8@200"
        host = tb("A", text, 0, 0)
        blanks = [index for index, char in enumerate(text) if char == " "]
        symbols = [
            tb(f"S{k}", "φ", width_of(text[:index]) + 0.5 * width_of(" ") - 0.5 * width_of("φ"), 0)
            for k, index in enumerate(blanks)
        ]
        [joined] = join_same_line([host] + symbols)
        self.assertEqual((joined.text, joined.handles), (text, ("A",)))
        self.assertEqual(joined.reading, "纵筋为T4φ18;B4φ18,箍筋为φ8@200")
        self.assertEqual([(o.handle, o.offset, o.replaces, o.host, o.kind) for o in joined.overlays],
                         [("S0", 5, 1, "A", "symbol"), ("S1", 11, 1, "A", "symbol"), ("S2", 18, 1, "A", "symbol")])
        self.assertEqual(joined.all_handles, ("A", "S0", "S1", "S2"))
        solid = tb("A", "纵筋为T4φ18", 0, 0)
        over = tb("S", "φ", width_of("纵筋为"), 0)
        result = join_same_line([solid, over])
        self.assertEqual(len(result), 2)
        self.assertIn("overlay_unplaced", note_codes(by_handle(result, "S")))

    def test_rebar_callout_drawn_over_a_blank(self) -> None:
        host = drawn("A", "3. 图中未编号的构造柱均为GZ(bXH=240x240),内配 的钢筋.", (0.0, 0.0, 118.24, 5.91), 5.906)
        ties = drawn("B", "φ6@200", (108.96, 0.62, 119.05, 3.82), 3.2)
        bars = drawn("C", "4φ12", (92.44, 0.62, 98.69, 3.82), 3.2)
        result = join_same_line([host, ties, bars])
        self.assertEqual(len(result), 2)
        sentence = by_handle(result, "A")
        self.assertEqual(sentence.reading, "3. 图中未编号的构造柱均为GZ(bXH=240x240),内配4φ12的钢筋.")
        self.assertEqual([(o.handle, o.offset, o.replaces) for o in sentence.overlays], [("C", 32, 1)])
        self.assertEqual(note_codes(sentence), {"not_joined_height"})
        apart = by_handle(result, "B")
        self.assertEqual((apart.handles, apart.overlays, note_codes(apart)), (("B",), (), {"not_joined_height"}))
        five = drawn("C", "10φ12", (91.6, 0.62, 99.5, 3.82), 3.2)
        [joined] = join_same_line([host, five])
        self.assertEqual(joined.reading, "3. 图中未编号的构造柱均为GZ(bXH=240x240),内配10φ12的钢筋.")

    def test_duplicate_handles_are_flagged(self) -> None:
        a = tb("A", "混凝土", 0, 0)
        b = tb("A", "垫层", 60, 0)
        result = join_same_line([a, b])
        self.assertEqual(len(result), 2)
        for item in result:
            self.assertEqual([(note.code, note.handles) for note in item.notes], [("duplicate_handle", ("A",))])

    def test_two_columns_of_two_lines(self) -> None:
        texts = []
        for row in range(2):
            y = -1.6 * H * row
            left = tb(f"L{row}", f"第一栏第{row + 1}行的说明文字", 0, y)
            texts += [left, after(left, f"R{row}", f"第二栏第{row + 1}行的说明文字", gap=1.2 * H, dy=y - left.bbox[1])]
        result = join_same_line(texts)
        self.assertEqual(sorted(groups(result)), [("L0",), ("L1",), ("R0",), ("R1",)])
        self.assertIn("not_joined_column", note_codes(by_handle(result, "R0")))
        units = []
        for row, (value, unit) in enumerate((("0.30", "KN/m2"), ("0.45", "KN/m2"))):
            number = tb(f"N{row}", value, 0, -1.6 * H * row)
            units += [number, after(number, f"U{row}", unit, gap=0.6 * H)]
        self.assertEqual(sorted(groups(join_same_line(units))), [("N0", "U0"), ("N1", "U1")])

    def test_shuffled_input_gives_identical_output(self) -> None:
        texts = [
            tb("T1", "1.本工程结构安全等级为二级,设计使用年限为", 0, 20),
            tb("T2", "50年。", 0, 20 - 1.6 * H),
            tb("T3", "2.抗渗等级", 0, 0),
            tb("T4", "P8", width_of("2.抗渗等级") + H, 0),
            tb("T5", "备注", 100, 20),
            tb("T6", "备注", 100.2, 20.1),
            tb("T7", "KN/m", 100, 0),
            tb("T8", "2", 100 + width_of("KN/m") + 0.1 * H, 0.5 * H, h=0.6 * H),
            tb("T9", "说明", 0, -30),
            tb("T10", "说明", 0, -30),
        ]
        segments = [seg("R", 95, -5, 95, 30), seg("U", 0, -8, 60, -8)]
        first = repr(join_same_line(texts, segments))
        for seed in range(5):
            shuffled, pieces = list(texts), list(segments)
            random.Random(seed).shuffle(shuffled)
            random.Random(seed + 10).shuffle(pieces)
            self.assertEqual(repr(join_same_line(shuffled, pieces)), first)


class ContinuationTests(unittest.TestCase):
    PITCH = 1.6 * H

    def lines(self, *rows: tuple[str, str, float]) -> list[TextBox]:
        return [tb(handle, text, x, -self.PITCH * number) for number, (handle, text, x) in enumerate(rows)]

    def test_wrapped_sentence_joins_with_line_numbers(self) -> None:
        texts = self.lines(
            ("A", "2.底板底面及外墙外侧迎水面钢筋保护层厚度为50mm,另加", 0.0),
            ("B", "钢筋网(网宽按梁,柱边各延伸300计).", 0.0),
        )
        [joined] = join_same_line(texts)
        self.assertEqual(joined.text, texts[0].text + texts[1].text)
        self.assertEqual(joined.line_count, 2)
        self.assertEqual([part.line for part in joined.parts], [0, 1])
        self.assertEqual(joined.span("B"), (len(texts[0].text), len(texts[0].text) + len(texts[1].text)))

    def test_ascii_wrap_gets_a_space(self) -> None:
        texts = self.lines(("A", "The design working life of the structure is", 0.0), ("B", "50 years.", 0.0))
        self.assertEqual(join_same_line(texts)[0].text, "The design working life of the structure is 50 years.")

    def test_finished_sentence_does_not_continue(self) -> None:
        for end in ("。", "．", "!", "?"):
            with self.subTest(end=end):
                texts = self.lines(("A", "本工程结构安全等级为二级设计使用年限为五十年" + end, 0.0), ("B", "地基基础设计等级为乙级", 0.0))
                result = join_same_line(texts)
                self.assertEqual(len(result), 2)
                self.assertFalse(any(item.notes for item in result))

    def test_semicolon_is_a_possible_continuation(self) -> None:
        for end in (";", "；"):
            with self.subTest(end=end):
                texts = self.lines(("A", "a.当采用环氧树脂涂层钢筋时ζ取1.25" + end, 0.0), ("B", "但当锚固长度范围内纵筋保护层厚度较大时", 0.0))
                result = join_same_line(texts)
                self.assertEqual(groups(result), [("A",), ("B",)])
                for item in result:
                    [note] = item.notes
                    self.assertEqual((note.code, note.handles), ("possible_continuation", ("A", "B")))
                    self.assertTrue(note.detail.startswith("ends with a semicolon"))

    def test_semicolon_over_a_longer_line_hanging_under_its_item(self) -> None:
        marker = drawn("A", "a.", (0.0, 6.88, 3.19, 10.68), 3.8)
        formula = drawn("B", "La=ζLab", (6.51, 6.88, 16.80, 10.38), 3.5)
        clause = "但当带肋钢筋的公称直径大于25mm时或当钢筋在混凝土施工过程中易受扰动时ζ取1.10;"
        hanging = drawn("D", clause, (6.33, 0.0, 101.88, 3.5), 3.5)
        for end in (";", "；"):
            with self.subTest(end=end):
                upper = [marker, formula, drawn("C", "一般情况下ζ取1.0" + end, (19.53, 6.88, 41.58, 10.38), 3.5)]
                result = join_same_line(upper + [hanging])
                self.assertEqual(groups(result), [("A", "B", "C"), ("D",)])
                for item in result:
                    [note] = item.notes
                    self.assertEqual((note.code, note.handles), ("possible_continuation", ("C", "D")))
                    self.assertTrue(note.detail.startswith("ends with a semicolon, next line hangs under its item"))
        upper = [marker, formula, drawn("C", "一般情况下ζ取1.0;", (19.53, 6.88, 41.58, 10.38), 3.5)]
        unended = [marker, formula, drawn("C", "一般情况下ζ取1.0", (19.53, 6.88, 40.0, 10.38), 3.5)]
        for name, texts, rules in (
            ("flush under the marker", upper + [drawn("D", clause, (0.0, 0.0, 95.55, 3.5), 3.5)], []),
            ("no semicolon", unended + [hanging], []),
            ("rule between", upper + [hanging], [seg("R", -1.0, 5.2, 105.0, 5.2)]),
        ):
            with self.subTest(name):
                result = join_same_line(texts, rules)
                self.assertEqual(groups(result), [("A", "B", "C"), ("D",)])
                self.assertFalse(any(item.notes for item in result))

    def test_code_broken_at_a_hyphen_wraps(self) -> None:
        texts = [tb("q0", "2.构造柱做法及与墙连接做法参见苏G02-", 0, 0), tb("q1", "2011.", 0, -1.6 * H)]
        [item] = join_same_line(texts)
        self.assertEqual((item.text, item.line_count), ("2.构造柱做法及与墙连接做法参见苏G02-2011.", 2))

    def test_note_heading_starts_a_new_line(self) -> None:
        for head in ("注:附加防水层做法,由外向内,由下向上.", "注：图中未注明的板厚均为120", "说明:钢筋采用HRB400", "附注:详见总说明", "注1:未注明者同上"):
            with self.subTest(head=head):
                texts = self.lines(("A", "2.后浇带处底板和外墙宜采用附加防水层,顶板,底板和墙体的钢筋在后浇带处贯通不断,后浇带两", 0.0),
                                   ("B", head, 0.0))
                self.assertEqual(groups(join_same_line(texts)), [("A",), ("B",)])
        texts = self.lines(("A", "2.后浇带处底板和外墙宜采用附加防水层,顶板,底板和墙体的钢筋在后浇带处贯通不断,后浇带两", 0.0),
                           ("B", "注意钢筋支架的间距", 0.0))
        self.assertEqual(groups(join_same_line(texts)), [("A", "B")])

    def test_cjk_wrap_inside_a_token_has_no_separator(self) -> None:
        texts = self.lines(("A", "(7)作业平台脚手板应铺满,脚手架内立杆与建筑物距离大于150", 0.0), ("B", "mm时,应采取封闭防护措施.", 0.0))
        [joined] = join_same_line(texts)
        self.assertEqual(joined.text, "(7)作业平台脚手板应铺满,脚手架内立杆与建筑物距离大于150mm时,应采取封闭防护措施.")
        self.assertEqual(joined.notes, ())
        texts = self.lines(("A", "(7)作业平台脚手板应铺满,脚手架内立杆与建筑物距离大于1", 0.0), ("B", "50mm时,应采取封闭防护措施.", 0.0))
        [joined] = join_same_line(texts)
        self.assertEqual(joined.text, "(7)作业平台脚手板应铺满,脚手架内立杆与建筑物距离大于150mm时,应采取封闭防护措施.")
        [note] = joined.notes
        self.assertEqual((note.code, note.handles), ("digits_across_wrap", ("A", "B")))

    def test_stacked_codes_never_wrap(self) -> None:
        texts = self.lines(("A", "KL14(6) 400x1000", 0.0), ("B", "φ8@100/200(4)", 0.0), ("C", "2φ25;4φ20", 0.0))
        result = join_same_line(texts)
        self.assertEqual(groups(result), [("A",), ("B",), ("C",)])
        self.assertFalse(any(item.notes for item in result))

    def test_first_line_that_reads_like_a_title(self) -> None:
        title = self.lines(
            ("A", "钢筋混凝土结构的耐久性要求与保护层厚度规定说明如下所述内容", 0.0),
            ("B", "混凝土结构的环境类别按下表确定,各类构件保护层厚度满足要求", 0.0),
        )
        result = join_same_line(title)
        self.assertEqual(groups(result), [("A",), ("B",)])
        self.assertIn("first line reads like a title", by_handle(result, "A").notes[0].detail)
        english = self.lines(("A", "General Notes On Reinforced Concrete Structural Design Works", 0.0),
                             ("B", "The design working life of the structure is fifty years.", 0.0))
        self.assertEqual(groups(join_same_line(english)), [("A",), ("B",)])
        hanging = [
            tb("A", "3. 配筋规则详见22G101-3混凝土结构施工图平面整体表示方法制图规则和", 0.0, 0.0),
            tb("B", "构造详图(独立基础,条形基础,筏形基础及桩基承台)", 1.5 * H, -self.PITCH),
        ]
        [joined] = join_same_line(hanging)
        self.assertEqual((joined.handles, joined.notes), (("A", "B"), ()))
        flush = [hanging[0], tb("B", hanging[1].text, 0.0, -self.PITCH)]
        self.assertEqual(groups(join_same_line(flush)), [("A",), ("B",)])
        middle = self.lines(
            ("A", "3.施工时参照图集22G101-1<<混凝土结构", 0.0),
            ("B", "施工图平面整体表示方法制图规则和构造", 0.0),
            ("C", "详图>>有关内容进行,柱箍筋加密区域详见", 0.0),
            ("D", "该图集第41页有关要求.", 0.0),
        )
        [joined] = join_same_line(middle)
        self.assertEqual((joined.handles, joined.line_count), (("A", "B", "C", "D"), 4))

    def test_full_stop_after_a_number(self) -> None:
        stop = self.lines(("A", "基础垫层采用C15素混凝土,垫层厚度为100.", 0.0), ("B", "其余构件做法详见各详图说明", 0.0))
        result = join_same_line(stop)
        self.assertEqual(len(result), 2)
        self.assertFalse(any(item.notes for item in result))
        split = self.lines(("A", "基础顶面至标高7.750以下的框架柱,标高7.", 0.0), ("B", "750以上的框架柱见各层柱表", 0.0))
        result = join_same_line(split)
        self.assertEqual(len(result), 2)
        note = next(note for note in by_handle(result, "A").notes if note.code == "possible_continuation")
        self.assertIn("number then full stop", note.detail)
        self.assertEqual(note.handles, ("A", "B"))

    def test_numbered_next_line_is_a_new_item(self) -> None:
        texts = self.lines(("A", "1.本工程结构安全等级为二级,设计使用年限为", 0.0), ("B", "2.地基基础设计等级为乙级", 0.0))
        self.assertEqual(len(join_same_line(texts)), 2)

    def test_heading_over_body_is_not_joined(self) -> None:
        texts = self.lines(("A", "说明", 0.0), ("B", "本工程结构安全等级为二级,设计使用年限为50年", 0.0))
        result = join_same_line(texts)
        self.assertEqual(len(result), 2)
        self.assertFalse(any(item.notes for item in result))
        texts = self.lines(("A", "1.工程地质概况", 0.0), ("B", "本工程场地位于某市某区,地貌单元为冲洪积平原,场地平坦", 0.0))
        result = join_same_line(texts)
        self.assertEqual(len(result), 2)
        self.assertFalse(any(item.notes for item in result))

    def test_short_first_line_is_flagged(self) -> None:
        texts = self.lines(("A", "钢筋保护", 0.0), ("B", "层厚度", 0.0))
        result = join_same_line(texts)
        self.assertEqual(len(result), 2)
        note = next(note for note in by_handle(result, "B").notes if note.code == "possible_continuation")
        self.assertIn("first line short", note.detail)

    def test_first_line_ending_early_is_flagged(self) -> None:
        texts = self.lines(("A", "地下室外墙迎水面钢筋保护", 0.0), ("B", "层厚度为五十毫米内侧为二十五毫米基础底板", 0.0))
        result = join_same_line(texts)
        self.assertEqual(len(result), 2)
        self.assertIn("first line ends early", by_handle(result, "A").notes[0].detail)

    def test_short_parallel_lines_are_flagged(self) -> None:
        texts = self.lines(("A", "当梁宽度不小于250时,用", 0.0), ("B", "当梁宽度小于250时", 0.0))
        result = join_same_line(texts)
        self.assertEqual(len(result), 2)
        self.assertIn("short lines start alike", by_handle(result, "A").notes[0].detail)
        prose = self.lines(
            ("A", "水泥采用普通硅酸盐水泥,强度等级不低于42.5,其质量应符合现行国家", 0.0),
            ("B", "水泥标准的规定", 0.0),
        )
        self.assertEqual(len(join_same_line(prose)), 1)

    def test_text_inside_a_row_does_not_start_a_wrap(self) -> None:
        upper = tb("A", "本工程混凝土结构的环境类别:地下室外墙及底板为二b类,其余为", 12.0, 0.0)
        label = tb("L", "注", 12.0 - H - 0.5 * H, -self.PITCH, h=0.5 * H)
        lower = tb("B", "一类环境,露天构件为二a类", 12.0, -self.PITCH)
        self.assertEqual(groups(join_same_line([upper, lower])), [("A", "B")])
        result = join_same_line([upper, label, lower])
        self.assertEqual(len(result), 3)
        self.assertIn("not_joined_height", note_codes(by_handle(result, "B")))

    def test_paragraph_indent(self) -> None:
        texts = self.lines(
            ("A", "本工程结构设计使用年限为50年,结构安全等级为二级,抗震设防", 2.0 * H),
            ("B", "类别为丙类,地基基础设计等级为乙级,设计时未考虑", 0.0),
        )
        self.assertEqual(groups(join_same_line(texts)), [("A", "B")])
        texts = self.lines(
            ("A", "本工程结构设计使用年限为50年,结构安全等级为二级,抗震设防", 3.0 * H),
            ("B", "类别为丙类,地基基础设计等级为乙级,设计时未考虑", 0.0),
        )
        self.assertEqual(len(join_same_line(texts)), 2)
        texts = self.lines(
            ("A", "1.本工程结构设计使用年限为50年,结构安全等级为二级,抗震", 0.0),
            ("B", "设防类别为丙类,地基基础设计等级为乙级", 2.0 * H),
        )
        self.assertEqual(groups(join_same_line(texts)), [("A", "B")])

    def test_two_equally_near_next_lines_are_ambiguous(self) -> None:
        upper = tb("A", "混凝土结构的环境类别为二b类的构件,其保护层厚度应按下列", 0.0, 0.0)
        left = tb("B", "梁柱", 0.0, -self.PITCH)
        right = tb("C", "板墙壳", 10.0, -self.PITCH)
        wall = seg("W", 8.0, -self.PITCH - 0.5, 8.0, -self.PITCH + H + 0.2)
        result = join_same_line([upper, left, right], [wall])
        self.assertEqual(len(result), 3)
        self.assertEqual(note_codes(by_handle(result, "A")), {"ambiguous_continuation"})
        self.assertEqual(by_handle(result, "A").notes[0].handles, ("A", "B", "C"))

    def test_rule_between_lines_blocks_the_wrap(self) -> None:
        texts = self.lines(
            ("A", "2.底板底面及外墙外侧迎水面钢筋保护层厚度为50mm,另加", 0.0),
            ("B", "钢筋网(网宽按梁,柱边各延伸300计).", 0.0),
        )
        y = -0.5 * (self.PITCH - H)
        rule = seg("R", -1.0, y, 120.0, y)
        self.assertEqual(len(join_same_line(texts, [rule])), 2)
        self.assertEqual(len(join_same_line(texts, [seg("V", 50.0, -10.0, 50.0, 10.0)])), 1)

    def test_three_line_chain(self) -> None:
        texts = self.lines(
            ("A", "4.基础,外墙(外围柱)等与土壤接触处混凝土抗渗等级", 0.0),
            ("B", "P6.顶板,梁混凝土抗渗等级P6,防水等级二级,混凝土采用", 0.0),
            ("C", "防水混凝土,其余防水措施与做法参见建筑图.", 0.0),
        )
        [joined] = join_same_line(texts)
        self.assertEqual(joined.handles, ("A", "B", "C"))
        self.assertEqual(joined.line_count, 3)


XS = (0.0, 30.0, 60.0, 90.0)
YS = (40.0, 30.0, 20.0, 10.0, 0.0)
BODY = (("名称", "数值", "备注"), ("甲", "10", "12"), ("乙", "20", "22"), ("丙", "30", "32"))


def runs(indices: list[int]) -> list[tuple[int, int]]:
    found: list[list[int]] = []
    for index in indices:
        if found and found[-1][1] == index - 1:
            found[-1][1] = index
        else:
            found.append([index, index])
    return [(a, b) for a, b in found]


def ruled(xs, ys, prefix: str = "G", missing=frozenset()) -> list[Segment]:
    """Rules of a table with column edges ``xs`` (left to right) and row edges ``ys`` (top to bottom).

    ``missing`` holds ``("h", k, c)``: rule k from the top left undrawn over column c, or ``("v", k, r)``:
    rule k from the left left undrawn over row r. Each drawn run is one segment.
    """

    segments = []
    for k, y in enumerate(ys):
        for a, b in runs([c for c in range(len(xs) - 1) if ("h", k, c) not in missing]):
            segments.append(seg(f"{prefix}H{k}.{a}", xs[a], y, xs[b + 1], y))
    for k, x in enumerate(xs):
        for a, b in runs([r for r in range(len(ys) - 1) if ("v", k, r) not in missing]):
            segments.append(seg(f"{prefix}V{k}.{a}", x, ys[a], x, ys[b + 1]))
    return segments


def in_cell(handle: str, text: str, xs, ys, r: int, c: int, r1: int | None = None, c1: int | None = None,
            h: float = H) -> TextBox:
    r1 = r if r1 is None else r1
    c1 = c if c1 is None else c1
    cx, cy = 0.5 * (xs[c] + xs[c1 + 1]), 0.5 * (ys[r] + ys[r1 + 1])
    return tb(handle, text, cx - 0.5 * width_of(text, h), cy - 0.5 * h, h)


def simple_table(prefix: str = "G", missing=frozenset(), rows=BODY, xs=XS, ys=YS):
    texts = [
        in_cell(f"{prefix}t{r}{c}", text, xs, ys, r, c)
        for r, row in enumerate(rows) for c, text in enumerate(row) if text
    ]
    return texts, ruled(xs, ys, prefix, missing)


def codes(grid: TableGrid) -> set[str]:
    return {note.code for note in grid.notes}


def notes_of(grid: TableGrid, code: str):
    return [note for note in grid.notes if note.code == code]


def cell_with(grid: TableGrid, handle: str) -> Cell:
    return next(cell for cell in grid.cells if handle in cell.handles or handle in cell.diagonal_handles)


class TableTests(unittest.TestCase):
    def test_simple_table(self) -> None:
        texts, segments = simple_table()
        grid = table_bands(texts, segments)
        self.assertIsNotNone(grid)
        self.assertEqual((grid.n_rows, grid.n_cols), (4, 3))
        self.assertEqual(grid.bbox, (0.0, 0.0, 90.0, 40.0))
        self.assertEqual([(band.low, band.high) for band in grid.rows], [(30.0, 40.0), (20.0, 30.0), (10.0, 20.0), (0.0, 10.0)])
        self.assertEqual([(band.low, band.high) for band in grid.cols], [(0.0, 30.0), (30.0, 60.0), (60.0, 90.0)])
        self.assertEqual(len(grid.cells), 12)
        self.assertEqual(grid.layout, tuple(tuple(range(3 * r, 3 * r + 3)) for r in range(4)))
        cell = grid.cell_at(2, 1)
        self.assertEqual((cell.text, cell.handles), ("20", ("Gt21",)))
        self.assertEqual(cell.edge_cover, (1.0, 1.0, 1.0, 1.0))
        self.assertEqual(set(cell.edge_handles), {"GH2.0", "GH3.0", "GV1.0", "GV2.0"})
        self.assertEqual((grid.title_rows, grid.header_rows, grid.footer_rows, grid.header_cols), (0, 1, 0, 1))
        self.assertEqual(grid.body_rows, 3)
        self.assertEqual(grid.header_evidence, ("digit_contrast",))
        self.assertTrue(grid.cell_at(0, 1).is_header)
        self.assertIn("header_row", grid.cell_at(0, 1).hints)
        self.assertTrue(grid.cell_at(2, 0).is_row_header)
        self.assertIn("header_col", grid.cell_at(2, 0).hints)
        self.assertEqual(grid.column_headers(cell), (grid.cell_at(0, 1),))
        self.assertEqual(grid.row_headers(cell), (grid.cell_at(2, 0),))
        self.assertEqual(len(grid.body_cells()), 6)
        self.assertEqual(set(grid.rule_handles), {piece.handle for piece in segments})
        self.assertEqual(grid.text_height, H)
        self.assertEqual(grid.notes, ())
        self.assertEqual(grid.outside_handles, ())
        self.assertIsNone(grid.cell_at(4, 0))
        self.assertEqual(table_grids(texts, segments), [grid])

    def test_broken_rule_is_one_rule(self) -> None:
        texts, segments = simple_table()
        segments = [piece for piece in segments if piece.handle != "GH2.0"]
        gap = 0.3 * H
        segments += [seg("B1", 0, 20, 45 - gap / 2, 20), seg("B2", 45 + gap / 2, 20, 90, 20)]
        grid = table_bands(texts, segments)
        self.assertEqual((grid.n_rows, grid.n_cols, len(grid.cells)), (4, 3, 12))
        self.assertEqual([note.handles for note in notes_of(grid, "broken_rule")], [("B1", "B2")])
        self.assertEqual(grid.cell_at(1, 1).edge_cover[1], 1.0)

    def test_doubled_rule_is_one_rule(self) -> None:
        texts, segments = simple_table()
        segments.append(seg("D", 0, 20 + 0.27 * H, 90, 20 + 0.27 * H))
        grid = table_bands(texts, segments)
        self.assertEqual((grid.n_rows, grid.n_cols), (4, 3))
        [note] = notes_of(grid, "doubled_rule")
        self.assertEqual(set(note.handles), {"GH2.0", "D"})
        self.assertIn("D", grid.rule_handles)

    def test_misaligned_pieces_are_one_rule(self) -> None:
        texts, segments = simple_table()
        segments = [piece for piece in segments if piece.handle != "GH2.0"]
        segments += [seg("M1", 0, 20.0, 45, 20.0), seg("M2", 45, 20.3, 90, 20.3)]
        grid = table_bands(texts, segments)
        self.assertEqual((grid.n_rows, grid.n_cols, len(grid.cells)), (4, 3, 12))
        self.assertEqual({note.code for note in grid.notes}, {"misaligned_rule"})

    def test_rules_running_past_the_border(self) -> None:
        texts, segments = simple_table()
        longer = []
        for piece in segments:
            (x0, y0), (x1, y1) = piece.start, piece.end
            if y0 == y1:
                longer.append(seg(piece.handle, x0 - 6.0, y0, x1 + 10.0, y1))
            else:
                longer.append(seg(piece.handle, x0, y0, x1, y1 - 6.0))
        grid = table_bands(texts, longer)
        self.assertEqual(grid.bbox, (0.0, 0.0, 90.0, 40.0))
        self.assertEqual((grid.n_rows, grid.n_cols), (4, 3))
        self.assertEqual(len(notes_of(grid, "rule_beyond_border")), 9)
        self.assertNotIn("stray_rule", codes(grid))

    def test_merged_cells(self) -> None:
        missing = {("v", 2, 0), ("h", 2, 0), ("v", 1, 3)}
        texts = [
            in_cell("t00", "构件", XS, YS, 0, 0),
            in_cell("t01", "强度", XS, YS, 0, 1, c1=2),
            in_cell("t10", "基础", XS, YS, 1, 0, r1=2),
            in_cell("t11", "C30", XS, YS, 1, 1),
            in_cell("t12", "P6", XS, YS, 1, 2),
            in_cell("t21", "C35", XS, YS, 2, 1),
            in_cell("t22", "P8", XS, YS, 2, 2),
            in_cell("t30", "梁板柱", XS, YS, 3, 0, c1=1),
            in_cell("t32", "C30", XS, YS, 3, 2),
        ]
        grid = table_bands(texts, ruled(XS, YS, "G", missing))
        header = grid.cell_at(0, 1)
        self.assertIs(header, grid.cell_at(0, 2))
        self.assertEqual((header.row_span, header.col_span, header.text), (1, 2, "强度"))
        self.assertTrue({"spans_cols", "groups_below", "header_row"} <= header.hints)
        part = grid.cell_at(1, 0)
        self.assertIs(part, grid.cell_at(2, 0))
        self.assertEqual((part.row_span, part.col_span, part.text), (2, 1, "基础"))
        self.assertTrue({"spans_rows", "groups_right", "header_col"} <= part.hints)
        self.assertEqual(grid.layout[1][0], grid.layout[2][0])
        wide = grid.cell_at(3, 0)
        self.assertEqual((wide.col_span, wide.text), (2, "梁板柱"))
        self.assertEqual(len(grid.cells), 9)
        self.assertEqual(grid.header_rows, 1)
        self.assertIn("spanning_header", grid.header_evidence)
        self.assertEqual(grid.column_headers(grid.cell_at(2, 2)), (header,))
        self.assertEqual(grid.row_headers(grid.cell_at(2, 2)), (part,))
        self.assertEqual(grid.header_cols, 1)
        self.assertIn("no_full_height_rule", codes(grid))
        self.assertEqual((grid.header_row_indices, grid.bottom_header_evidence), ((0,), ()))
        self.assertFalse(wide.is_header)

    def test_slash_cross_split_and_slash_with_text(self) -> None:
        rows = (("", "数值", "备注"), ("甲", "10", "12"), ("乙", "", ""), ("丙", "30", ""))
        texts, segments = simple_table(rows=rows)
        texts += [tb("top", "项目", 20.0, 36.0), tb("low", "部位", 2.0, 30.5), tb("one", "见注", 63.0, 1.0)]
        segments += [
            seg("split", 0, 40, 30, 30),
            seg("slash", 30, 10, 60, 20),
            seg("x1", 60, 10, 90, 20),
            seg("x2", 60, 20, 90, 10),
            seg("half", 60, 0, 90, 10),
        ]
        grid = table_bands(texts, segments)
        corner = grid.cell_at(0, 0)
        self.assertEqual((corner.diagonal, corner.diagonal_handles), ("split", ("split",)))
        self.assertIn("split_header", corner.hints)
        self.assertIn("split_header", grid.header_evidence)
        self.assertEqual(corner.text, "项目部位")
        self.assertEqual((corner.column_label.text, corner.row_label.text), ("项目", "部位"))
        slash = grid.cell_at(2, 1)
        self.assertEqual((slash.diagonal, slash.diagonal_handles), ("slash", ("slash",)))
        self.assertTrue(slash.not_applicable)
        self.assertTrue({"not_applicable", "empty"} <= slash.hints)
        cross = grid.cell_at(2, 2)
        self.assertEqual((cross.diagonal, set(cross.diagonal_handles)), ("cross", {"x1", "x2"}))
        self.assertTrue(cross.not_applicable)
        [crossed] = notes_of(grid, "crossed_cell")
        self.assertEqual(set(crossed.handles), {"x1", "x2"})
        undecided = grid.cell_at(3, 2)
        self.assertEqual(undecided.diagonal, "slash_with_text")
        self.assertFalse(undecided.not_applicable)
        self.assertEqual([note.handles for note in notes_of(grid, "slash_with_text")], [("half", "one")])
        self.assertNotIn("stray_diagonal", codes(grid))
        self.assertFalse({"split", "slash", "x1", "x2", "half"} & set(grid.rule_handles))

    def test_open_border(self) -> None:
        texts, segments = simple_table(missing={("v", 0, 3)})
        grid = table_bands(texts, segments)
        [note] = notes_of(grid, "open_border")
        self.assertEqual(note.detail, "left drawn 75%")
        cell = grid.cell_at(3, 0)
        self.assertEqual((cell.text, cell.edge_cover[2]), ("丙", 0.0))
        self.assertNotIn("outside", cell.hints)

    def test_outline_that_is_not_a_rectangle(self) -> None:
        rows = (("名称", "数值", ""), ("甲", "10", "12"), ("乙", "20", "22"), ("丙", "30", "32"))
        texts, segments = simple_table(rows=rows, missing={("h", 0, 2), ("v", 3, 0)})
        grid = table_bands(texts, segments)
        beyond = grid.cell_at(0, 2)
        self.assertEqual(beyond.hints, frozenset({"outside", "empty"}))
        self.assertEqual((list(beyond.hints), repr(beyond.hints)), (["empty", "outside"], "frozenset({'empty', 'outside'})"))
        self.assertFalse(beyond.is_header)
        self.assertNotIn(beyond, grid.body_cells())
        self.assertEqual((grid.header_rows, grid.header_cols), (1, 1))
        self.assertEqual({note.detail for note in notes_of(grid, "open_border")}, {"top drawn 67%", "right drawn 75%"})
        self.assertTrue(grid.cell_at(0, 1).is_header)

    def test_stray_rules_segments_and_diagonals(self) -> None:
        texts, segments = simple_table()
        segments = [piece for piece in segments if piece.handle != "GV1.0"]
        segments += [
            seg("GV1.0", 30, 46, 30, 0),
            seg("cap", 28, 46, 32, 46),
            seg("inner", 0, 35, 8, 35),
            seg("loose", 65, 12, 75, 12),
            seg("tick", 62, 22, 70, 28),
        ]
        grid = table_bands(texts, segments)
        self.assertEqual((grid.n_rows, grid.n_cols, len(grid.cells)), (4, 3, 12))
        self.assertEqual(grid.bbox, (0.0, 0.0, 90.0, 40.0))
        self.assertEqual({note.handles for note in notes_of(grid, "stray_rule")}, {("cap",), ("inner",)})
        self.assertEqual([note.handles for note in notes_of(grid, "stray_segment")], [("loose",)])
        [diagonal] = notes_of(grid, "stray_diagonal")
        self.assertEqual((diagonal.handles, diagonal.detail), (("tick",), "cell (1, 2): 1 not corner to corner"))

    def test_text_straddling_a_rule(self) -> None:
        texts, segments = simple_table()
        texts = [text for text in texts if text.handle != "Gt30"]
        texts.append(tb("wide", "跨越竖线", 30.0 - 0.4 * width_of("跨越竖线"), 3.5))
        grid = table_bands(texts, segments)
        [note] = notes_of(grid, "text_straddles_rule")
        self.assertEqual(note.handles, ("wide",))
        self.assertIn("wide", grid.cell_at(3, 1).handles)

    def test_not_a_table(self) -> None:
        texts, segments = simple_table()
        self.assertIsNone(table_bands([], []))
        self.assertEqual(table_grids([], []), [])
        self.assertIsNone(table_bands([], segments))
        self.assertIsNone(table_bands(texts, []))
        box = [seg("a", 0, 0, 30, 0), seg("b", 30, 0, 30, 10), seg("c", 30, 10, 0, 10), seg("d", 0, 10, 0, 0)]
        self.assertIsNone(table_bands([tb("t", "说明", 5, 3)], box))
        lattice = ruled((0, 30, 60, 90), (30, 20, 10, 0))
        self.assertIsNone(table_bands([in_cell("t", "说明", XS, (30, 20, 10, 0), 1, 1)], lattice))
        small = ruled((0, 30, 60), (20, 10, 0))
        two = [in_cell("a", "宽", (0, 30, 60), (20, 10, 0), 0, 0), in_cell("b", "高", (0, 30, 60), (20, 10, 0), 1, 1)]
        self.assertIsNone(table_bands(two, small))
        three = two + [in_cell("c", "厚", (0, 30, 60), (20, 10, 0), 0, 1)]
        self.assertIsNotNone(table_bands(three, small))
        prose = [tb("p1", "本工程结构安全等级为二级。", 0, 10), tb("p2", "设计使用年限为50年。", 0, 5)]
        self.assertIsNone(table_bands(prose, [seg("u", 0, 4.5, 40, 4.5)]))
        not_segments = [seg("z", 1, 1, 1, 1)]
        self.assertIsNone(table_bands(texts, not_segments))

    def test_partly_drawn_lattice_is_a_drawing(self) -> None:
        xs, ys = (0.0, 30.0, 60.0, 90.0), (30.0, 20.0, 10.0, 0.0)
        segments = [seg("top", 0, 30, 90, 30), seg("bottom", 0, 0, 90, 0), seg("left", 0, 0, 0, 30), seg("right", 90, 0, 90, 30)]
        for x in (30.0, 60.0):
            for r in range(3):
                low = ys[r + 1]
                segments += [seg(f"v{x}{r}a", x, low, x, low + 3.5), seg(f"v{x}{r}b", x, low + 6.5, x, low + 10)]
        for y in (20.0, 10.0):
            for c in range(3):
                left = xs[c]
                segments += [seg(f"h{y}{c}a", left, y, left + 10.5, y), seg(f"h{y}{c}b", left + 19.5, y, left + 30, y)]
        texts = [in_cell(f"t{r}{c}", "标注", xs, ys, r, c) for r in range(3) for c in range(3)]
        self.assertIsNone(table_bands(texts, segments))
        self.assertIsNotNone(table_bands(texts, ruled(xs, ys)))

    def test_labels_on_lines_are_a_drawing(self) -> None:
        xs, ys = (0.0, 30.0, 60.0, 90.0), (30.0, 20.0, 10.0, 0.0)
        texts = [in_cell(f"t{r}{c}", "标注", xs, ys, r, c) for r in range(3) for c in range(3)]
        for r in range(3):
            texts[3 * r + 1] = tb(f"on{r}", "钢筋网", 30.0 - 0.5 * width_of("钢筋网"), ys[r + 1] + 3.5)
        self.assertIsNone(table_bands(texts, ruled(xs, ys)))

    def test_title_header_body_footer(self) -> None:
        xs, ys = XS, (60.0, 50.0, 40.0, 30.0, 20.0, 10.0, 0.0)
        missing = {("v", 1, 0), ("v", 2, 0), ("v", 2, 5)}
        texts = [
            in_cell("title", "材料表", xs, ys, 0, 0, c1=2),
            in_cell("h0", "编号", xs, ys, 1, 0), in_cell("h1", "规格", xs, ys, 1, 1), in_cell("h2", "数量", xs, ys, 1, 2),
            in_cell("note", "注", xs, ys, 5, 0), in_cell("noted", "长度单位为毫米", xs, ys, 5, 1, c1=2),
        ]
        for r in (2, 3, 4):
            texts += [in_cell(f"b{r}0", str(r - 1), xs, ys, r, 0), in_cell(f"b{r}1", f"φ{8 + 2 * r}", xs, ys, r, 1),
                      in_cell(f"b{r}2", str(10 * r), xs, ys, r, 2)]
        grid = table_bands(texts, ruled(xs, ys, "G", missing))
        self.assertEqual((grid.title_rows, grid.header_rows, grid.footer_rows, grid.body_rows), (1, 2, 1, 3))
        self.assertEqual((grid.header_row_indices, grid.header_evidence), ((0, 1), ("title_row", "digit_contrast")))
        self.assertEqual((grid.header_cols, grid.header_col_indices, grid.candidate_header_cols), (0, (), (0,)))
        title = cell_with(grid, "title")
        self.assertTrue({"title_row", "header_row", "full_width"} <= title.hints)
        self.assertIn("footer_row", cell_with(grid, "noted").hints)
        self.assertFalse(cell_with(grid, "note").is_row_header)
        self.assertFalse(cell_with(grid, "b20").is_row_header)
        self.assertIn("header_col_candidate", cell_with(grid, "b20").hints)
        body = grid.body_cells()
        self.assertEqual({cell.text for cell in body}, {"1", "2", "3", "φ12", "φ14", "φ16", "20", "30", "40"})
        self.assertEqual({cell.text for cell in grid.body_cells(cols=(0,))}, {"φ12", "φ14", "φ16", "20", "30", "40"})
        self.assertEqual(grid.column_headers(cell_with(grid, "b31")), (title, cell_with(grid, "h1")))
        self.assertEqual(grid.row_headers(cell_with(grid, "b31")), ())
        self.assertEqual(grid.row_headers(cell_with(grid, "b31"), cols=(0,)), (cell_with(grid, "b30"),))

    def test_no_full_width_rule(self) -> None:
        missing = {("h", 1, 0), ("h", 2, 0), ("h", 3, 0)}
        rows = (("构件", "数值", "备注"), ("", "10", "12"), ("", "20", "22"), ("", "30", "32"))
        texts, segments = simple_table(rows=rows, missing=missing)
        grid = table_bands(texts, segments)
        self.assertEqual(grid.cell_at(0, 0).row_span, 4)
        self.assertEqual(grid.header_rows, 1)
        self.assertEqual([note.detail for note in notes_of(grid, "no_full_width_rule")], ["header candidate rows fall back to 1"])

    def test_sentence_running_on_into_the_next_ruled_row(self) -> None:
        xs, ys = (0.0, 10.0, 100.0), (30.0, 20.0, 10.0, 0.0)
        long = "结构设计使用年限为五十年结构安全等级为二级抗震设防类别为"
        texts = [
            in_cell("n0", "序号", xs, ys, 0, 0, h=2.0), in_cell("c0", "内容", xs, ys, 0, 1),
            in_cell("n1", "1", xs, ys, 1, 0), tb("c1", long[:23], 11.0, 13.5),
            tb("c2", "丙类。", 11.0, 3.5),
        ]
        grid = table_bands(texts, ruled(xs, ys))
        self.assertEqual([note.handles for note in notes_of(grid, "possible_continuation")], [("c1", "c2")])
        self.assertEqual(cell_with(grid, "c1").text, long[:23])
        texts[-1] = tb("c2", "2.其余", 11.0, 3.5)
        self.assertNotIn("possible_continuation", codes(table_bands(texts, ruled(xs, ys))))

    def test_several_grids(self) -> None:
        first_texts, first_segments = simple_table("A")
        xs, ys = (200.0, 230.0, 260.0), (40.0, 30.0, 20.0, 10.0)
        rows = (("名称", "数值"), ("甲", "1"), ("乙", "2"))
        second_texts, second_segments = simple_table("B", rows=rows, xs=xs, ys=ys)
        texts, segments = first_texts + second_texts, first_segments + second_segments
        grids = table_grids(texts, segments)
        self.assertEqual([(grid.n_rows, grid.n_cols) for grid in grids], [(4, 3), (3, 2)])
        self.assertEqual([grid.outside_handles for grid in grids], [(), ()])
        best = table_bands(texts, segments)
        self.assertEqual(best.bbox, (0.0, 0.0, 90.0, 40.0))
        [other] = notes_of(best, "other_grid")
        self.assertEqual(set(other.handles), {piece.handle for piece in second_segments})

    def test_cell_lines_and_mixed_rotation(self) -> None:
        texts, segments = simple_table()
        texts = [text for text in texts if text.handle not in {"Gt12", "Gt32"}]
        texts += [tb("up", "钢筋", 64.0, 25.2), tb("down", "HRB400", 64.0, 21.0)]
        texts += [tb("flat", "C30", 64.0, 3.0), rotated("tall", "竖排", 85.0, 1.0, 90.0, h=2.0)]
        grid = table_bands(texts, segments)
        stacked = grid.cell_at(1, 2)
        self.assertEqual((stacked.text, stacked.content.line_count), ("钢筋HRB400", 2))
        self.assertEqual([part.line for part in stacked.content.parts], [0, 1])
        mixed = grid.cell_at(3, 2)
        self.assertEqual(mixed.text, "C30")
        self.assertEqual([item.text for item in mixed.other_texts], ["竖排"])
        self.assertEqual(mixed.handles, ("flat", "tall"))
        self.assertEqual([note.handles for note in notes_of(grid, "mixed_rotation_in_cell")], [("flat", "tall")])

    def test_double_border(self) -> None:
        texts, segments = simple_table()
        outer = 90.0 + 0.6 * 0.8 * H
        segments = [piece for piece in segments if piece.handle not in {"GH0.0", "GH4.0"}]
        segments += [seg("GH0.0", 0, 40, outer, 40), seg("GH4.0", 0, 0, outer, 0), seg("frame", outer, 0, outer, 40)]
        grid = table_bands(texts, segments)
        self.assertEqual((grid.n_rows, grid.n_cols), (4, 3))
        self.assertEqual(grid.bbox[2], 90.0)
        [note] = notes_of(grid, "double_border")
        self.assertEqual((set(note.handles), note.detail), ({"frame", "GV3.0"}, "right"))
        self.assertIn("frame", grid.rule_handles)

    def test_irregular_merge_falls_back_to_elementary_cells(self) -> None:
        texts, segments = simple_table(missing={("v", 1, 1), ("h", 2, 1)})
        texts = [text for text in texts if text.handle not in {"Gt11", "Gt21"}]
        grid = table_bands(texts, segments)
        self.assertEqual(len(grid.cells), 12)
        [note] = notes_of(grid, "irregular_merge")
        self.assertEqual(note.detail, "rows 1-2 cols 0-1: undrawn sides do not enclose a rectangle")
        self.assertEqual(grid.cell_at(1, 0).edge_cover[3], 0.0)
        self.assertEqual(grid.cell_at(1, 1).text, "")

    def test_several_stray_diagonals_in_one_cell_are_one_note(self) -> None:
        texts, segments = simple_table()
        segments += [seg("d1", 62, 22, 70, 28), seg("d2", 72, 22, 80, 28)]
        grid = table_bands(texts, segments)
        [note] = notes_of(grid, "stray_diagonal")
        self.assertEqual((note.handles, note.detail), (("d1", "d2"), "cell (1, 2): 2 not corner to corner"))

    def test_grid_of_numbers_only_is_a_dimensioned_detail(self) -> None:
        xs, ys = (0.0, 30.0, 60.0, 90.0), (30.0, 20.0, 10.0, 0.0)
        numbers = [in_cell(f"n{r}{c}", str(100 + 25 * (3 * r + c)), xs, ys, r, c) for r in range(3) for c in range(3)]
        self.assertIsNone(table_bands(numbers, ruled(xs, ys)))
        numbers[0] = in_cell("label", "尺寸", xs, ys, 0, 0)
        self.assertIsNotNone(table_bands(numbers, ruled(xs, ys)))

    def test_sheet_frame_is_not_a_table_and_tables_inside_it_are_read_once(self) -> None:
        frame = [
            seg("F1", 0, 0, 400, 0), seg("F2", 400, 0, 400, 300), seg("F3", 400, 300, 0, 300), seg("F4", 0, 300, 0, 0),
            seg("F5", 300, 0, 300, 40), seg("F6", 300, 20, 400, 20), seg("F7", 300, 40, 400, 40),
        ]
        title = [tb("name", "工程名称", 320, 25), tb("number", "结施-01", 320, 5)]
        loose = [tb("n1", "1.本工程结构安全等级为二级。", 10, 280), tb("n2", "2.抗震设防烈度为7度。", 10, 270)]
        inner_texts, inner_segments = simple_table("I", xs=tuple(x + 50 for x in XS), ys=tuple(y + 100 for y in YS))
        texts = title + loose + inner_texts
        segments = frame + inner_segments
        grids = table_grids(texts, segments)
        self.assertEqual([(grid.n_rows, grid.n_cols) for grid in grids], [(4, 3)])
        self.assertEqual(table_bands(texts, segments).bbox, (50.0, 100.0, 140.0, 140.0))
        self.assertEqual({h for cell in grids[0].cells for h in cell.handles}, {text.handle for text in inner_texts})
        self.assertIsNone(table_bands(title + loose, frame))

    def test_table_inside_a_cell_of_another(self) -> None:
        xs, ys = (0.0, 60.0, 120.0, 180.0), (90.0, 60.0, 30.0, 0.0)
        outer_texts = [
            in_cell(f"o{r}{c}", text, xs, ys, r, c)
            for r, row in enumerate((("部位", "做法", "备注"), ("外墙", "", "见详图"), ("底板", "防水", "二级")))
            for c, text in enumerate(row) if text
        ]
        ixs, iys = (65.0, 85.0, 105.0), (55.0, 45.0, 35.0)
        inner_texts = [in_cell(f"i{r}{c}", text, ixs, iys, r, c) for r, row in enumerate((("层", "厚"), ("砂浆", "20"))) for c, text in enumerate(row)]
        inner_segments = ruled(ixs, iys, "I")
        texts, segments = outer_texts + inner_texts, ruled(xs, ys, "O") + inner_segments
        grids = table_grids(texts, segments)
        self.assertEqual(sorted((grid.n_rows, grid.n_cols) for grid in grids), [(2, 2), (3, 3)])
        outer = next(grid for grid in grids if grid.n_cols == 3)
        inner = next(grid for grid in grids if grid.n_cols == 2)
        self.assertIsNone(outer.cell_at(1, 1).content)
        self.assertEqual({h for cell in inner.cells for h in cell.handles}, {text.handle for text in inner_texts})
        self.assertEqual((outer.outside_handles, inner.outside_handles), ((), ()))
        self.assertEqual([note.detail for note in notes_of(outer, "nested_grid")], ["bbox=(65.00, 35.00, 105.00, 55.00)"])
        self.assertNotIn("stray_segment", codes(outer))

    def test_deterministic(self) -> None:
        texts, segments = simple_table(missing={("h", 2, 0)})
        segments.append(seg("slash", 60, 0, 90, 10))
        texts = [text for text in texts if text.handle != "Gt32"]
        first = table_bands(texts, segments)
        self.assertEqual(table_bands(texts, segments), first)
        shuffled_texts, shuffled_segments = list(texts), list(segments)
        random.Random(3).shuffle(shuffled_texts)
        random.Random(4).shuffle(shuffled_segments)
        again = table_bands(shuffled_texts, shuffled_segments)
        self.assertEqual(again.layout, first.layout)
        self.assertEqual([(c.row, c.col, c.text, c.handles, c.diagonal) for c in again.cells],
                         [(c.row, c.col, c.text, c.handles, c.diagonal) for c in first.cells])
        self.assertEqual(set(again.notes), set(first.notes))

    def test_shuffled_input_reads_identically(self) -> None:
        texts, segments = simple_table(missing={("h", 2, 0)})
        segments += [seg("slash", 60, 0, 90, 10), seg("dbl", 0, 20.6, 90, 20.6), seg("cap", 28, 46, 32, 46)]
        texts = [text for text in texts if text.handle != "Gt32"] + [tb("below", "注", 2.0, -5.0)]
        texts += [tb("twinA", "同", 62.0, 2.0), tb("twinB", "同", 62.0, 2.0)]
        segments += [seg("twinTop", 0, 40, 90, 40)]
        first = repr(read_tables(texts, segments))
        for seed in range(5):
            shuffled_texts, shuffled_segments = list(texts), list(segments)
            random.Random(seed).shuffle(shuffled_texts)
            random.Random(seed + 10).shuffle(shuffled_segments)
            self.assertEqual(repr(read_tables(shuffled_texts, shuffled_segments)), first)

    def test_output_does_not_depend_on_the_hash_seed(self) -> None:
        script = (
            "import importlib.util, sys; sys.path.insert(0, sys.argv[2]); import cdm_ir.spatial; "
            "spec = importlib.util.spec_from_file_location('cdm_ir.spatial.text_layout', sys.argv[1]); "
            "layout = sys.modules[spec.name] = importlib.util.module_from_spec(spec); spec.loader.exec_module(layout); "
            "import test_text_layout as t; texts, segments = t.simple_table(); "
            "print(repr(layout.read_tables(texts, segments))); print(repr(layout.join_same_line(texts, segments)))"
        )
        tested = sys.modules[read_tables.__module__].__file__
        outputs = {
            subprocess.run(
                [sys.executable, "-c", script, tested, str(Path(__file__).resolve().parent)],
                cwd=REPO_ROOT, env={**os.environ, "PYTHONHASHSEED": seed}, capture_output=True, text=True, check=True,
            ).stdout
            for seed in ("0", "1", "2", "3")
        }
        self.assertEqual(len(outputs), 1)
        self.assertIn("hints=frozenset({", outputs.pop())

    def test_gaps_in_rules_are_breaks_not_loose_ends(self) -> None:
        texts, segments = simple_table()
        segments = [piece for piece in segments if piece.handle != "GH4.0"] + [seg("B1", 0, 0, 42, 0), seg("B2", 48, 0, 90, 0)]
        self.assertEqual([note.detail for note in notes_of(table_bands(texts, segments), "open_border")], ["bottom drawn 93%"])
        bridged = [piece for piece in segments if piece.handle != "B2"] + [seg("B2", 43.4, 0, 90, 0)]
        self.assertEqual(notes_of(table_bands(texts, bridged), "open_border"), [])
        texts, segments = simple_table()
        segments = [piece for piece in segments if piece.handle != "GH2.0"] + [seg("I1", 0, 20, 42, 20), seg("I2", 48, 20, 90, 20)]
        grid = table_bands(texts, segments)
        self.assertEqual((grid.n_rows, grid.n_cols), (4, 3))
        self.assertEqual([note.handles for note in notes_of(grid, "partial_edge")], [("I1", "I2")])

    def test_position_alone_asserts_no_header(self) -> None:
        rows = (("地下室外墙迎土面", "50"), ("地下室外墙背土面", "40"), ("基础底板", "40"), ("顶板", "30"))
        texts, segments = simple_table(rows=rows, xs=(0.0, 60.0, 90.0))
        grid = table_bands(texts, segments)
        self.assertEqual((grid.header_row_indices, grid.header_evidence, grid.candidate_header_rows), ((), (), (0,)))
        self.assertEqual((grid.header_rows, grid.body_rows), (0, 4))
        top = grid.cell_at(0, 1)
        self.assertFalse(top.is_header)
        self.assertIn("header_candidate", top.hints)
        self.assertNotIn("header_row", top.hints)
        self.assertIn(top, grid.body_cells())
        self.assertEqual(grid.column_headers(grid.cell_at(1, 1)), ())
        self.assertEqual(grid.column_headers(grid.cell_at(1, 1), rows=(0,)), (top,))
        self.assertNotIn(top, grid.body_cells(rows=(0,)))
        self.assertEqual((grid.header_col_indices, grid.header_col_evidence), ((0,), ("digit_contrast",)))

    def test_words_over_a_single_row_of_values(self) -> None:
        xs, ys = (0.0, 30.0, 60.0, 90.0, 120.0), (20.0, 10.0, 0.0)
        rows = (("编号", "梁截面", "上部纵筋", "箍筋"), ("L5", "250x300", "2φ16", "φ8@150"))
        grid = table_bands(*simple_table(rows=rows, xs=xs, ys=ys))
        self.assertEqual((grid.header_row_indices, grid.header_evidence), ((0,), ("digit_contrast",)))
        lone = (("编号", "说明", "备注", "附注"), ("L5", "同板顶", "见详图", "另详"))
        self.assertEqual(table_bands(*simple_table(rows=lone, xs=xs, ys=ys)).header_row_indices, ())

    def test_header_drawn_at_the_bottom(self) -> None:
        rows = (("截面", "KZ1 500x500", "KZ2 600x600"), ("纵筋", "12φ20", "16φ22"), ("箍筋", "φ8@100", "φ10@100"),
                ("柱号", "KZ1", "KZ2"))
        texts, segments = simple_table(rows=rows)
        grid = table_bands(texts, segments)
        self.assertEqual((grid.header_row_indices, grid.header_evidence, grid.bottom_header_evidence), ((3,), (), ("key_row",)))
        self.assertEqual((grid.header_rows, grid.body_rows, grid.header_col_indices), (0, 3, (0,)))
        key = grid.cell_at(3, 1)
        self.assertTrue(key.is_header)
        value = grid.cell_at(1, 1)
        self.assertEqual(grid.column_headers(value), (key,))
        self.assertEqual(grid.row_headers(value), (grid.cell_at(1, 0),))
        self.assertEqual({cell.text for cell in grid.body_cells()},
                         {"KZ1 500x500", "KZ2 600x600", "12φ20", "16φ22", "φ8@100", "φ10@100"})
        named = table_bands(*simple_table(rows=rows[:3] + (("柱号", "甲柱", "乙柱"),)))
        self.assertEqual((named.header_row_indices, named.bottom_header_evidence, named.candidate_header_rows), ((), (), (0,)))
        self.assertIn(named.cell_at(3, 1), named.body_cells())
        total = simple_table(rows=rows[:3] + (("合计", "24φ20", "32φ22"),))
        self.assertEqual(table_bands(*total).header_row_indices, ())

    def test_a_last_row_of_words_is_data(self) -> None:
        ditto = (("构件", "强度等级", "抗渗等级"), ("基础", "C30", "P6"), ("柱", "C35", "P6"), ("梁板", "同上", "同上"))
        unlimited = (("构件", "保护层", "碱含量"), ("板", "15", "3.0"), ("梁", "20", "3.0"), ("其他", "25", "不限制"))
        for rows in (ditto, unlimited):
            with self.subTest(last=rows[3]):
                grid = table_bands(*simple_table(rows=rows))
                self.assertEqual((grid.header_row_indices, grid.header_evidence, grid.bottom_header_evidence),
                                 ((0,), ("digit_contrast",), ()))
                self.assertEqual(grid.body_rows, 3)
                self.assertEqual(grid.column_headers(grid.cell_at(2, 1)), (grid.cell_at(0, 1),))
                self.assertFalse(any(cell.is_header for cell in grid.cells if cell.row == 3))
        no_top = (("基础", "C30", "P6"), ("柱", "C35", "P8"), ("墙", "C40", "P8"), ("其余", "按构造", "不限"))
        grid = table_bands(*simple_table(rows=no_top))
        self.assertEqual((grid.header_row_indices, grid.bottom_header_evidence, grid.candidate_header_rows), ((), (), (0,)))
        self.assertEqual(grid.column_headers(grid.cell_at(1, 1)), ())
        self.assertIn(grid.cell_at(3, 1), grid.body_cells())

    def test_header_rule_drawn_short_of_a_column(self) -> None:
        rows = (("构件", "强度等级", "备注"), ("基础", "C30", "无"), ("柱", "C35", "无"), ("梁板", "C30", "无"))
        placeholder = rows[:1] + (("基础", "—", "无"),) + rows[2:]
        for name, table, missing in (
            ("short over 备注", rows, {("h", 1, 2)}),
            ("short over 构件", rows, {("h", 1, 0)}),
            ("placeholder under 强度等级", placeholder, {("h", 1, 2)}),
        ):
            with self.subTest(name):
                grid = table_bands(*simple_table(rows=table, missing=missing))
                self.assertEqual((grid.header_row_indices, grid.header_evidence, grid.candidate_header_rows), ((), (), (0, 1)))
                self.assertEqual(grid.column_headers(grid.cell_at(2, 1)), ())
                self.assertFalse(grid.cell_at(0, 1).is_header)
                self.assertIn("header_candidate", grid.cell_at(0, 1).hints)
        remark = table_bands(*simple_table(rows=rows, missing={("h", 2, 2)}))
        self.assertEqual((remark.header_row_indices, remark.header_evidence), ((0,), ("digit_contrast",)))
        self.assertEqual((remark.cell_at(1, 2).row_span, remark.cell_at(1, 2).is_header), (2, False))

    def test_header_cell_spanning_a_lower_level_of_words(self) -> None:
        for top in ("配筋", "钢筋(HRB400)"):
            with self.subTest(top=top):
                rows = (("", "截面", top), ("", "b×h", "纵筋"), ("KL1", "300x600", "4φ20"), ("KL2", "250x500", "3φ18"))
                texts, segments = simple_table(rows=rows, missing={("h", 1, 0)})
                grid = table_bands(texts + [in_cell("code", "编号", XS, YS, 0, 0, r1=1)], segments)
                self.assertEqual((grid.header_row_indices, grid.header_evidence),
                                 ((0, 1), ("spanning_header", "digit_contrast")))
                self.assertEqual([cell.text for cell in grid.column_headers(grid.cell_at(2, 1))], ["截面", "b×h"])

    def test_rows_that_only_resemble_a_header(self) -> None:
        keyed = (("截面", "KZ1 500x500", "KZ2 600x600"), ("纵筋", "12φ20", "16φ22"), ("箍筋", "φ8@100", "φ10@100"),
                 ("柱号", "KZ1", "KZ2"))
        xs4, xs5 = (0.0, 30.0, 60.0, 90.0, 120.0), (0.0, 30.0, 60.0, 90.0, 120.0, 150.0)
        ys5 = (50.0, 40.0, 30.0, 20.0, 10.0, 0.0)
        keyed_texts, keyed_rules = simple_table(rows=keyed, missing={("h", 3, 1)})
        merged, grid_rules = simple_table(rows=(
            ("", "", "", ""), ("KZ2", "12φ20", "16φ22", "700x700"), ("KZ3", "14φ20", "18φ22", "800x800"),
            ("KZ4", "16φ20", "20φ22", "900x900"),
        ), xs=xs4, missing={("v", 2, 0)})
        merged += [in_cell("m0", "KZ1", xs4, YS, 0, 0), in_cell("m1", "见详图", xs4, YS, 0, 1, c1=2),
                   in_cell("m3", "600x600", xs4, YS, 0, 3)]
        cases = {
            "names over one body row": simple_table(rows=(keyed[0], keyed[3]), ys=(20.0, 10.0, 0.0)),
            "a label running into the last row": simple_table(
                rows=(("截面", "KZ1 500x500", "KZ2 600x600", "KZ3 700x700"), ("纵筋", "12φ20", "16φ22", "20φ25"),
                      ("箍筋", "φ8@100", "φ10@100", "φ12@100"), ("", "KZ1", "KZ2", "KZ3")),
                xs=(0.0, 8.0, 38.0, 68.0, 98.0), missing={("h", 3, 0)},
            ),
            "rule over the last row drawn short": (keyed_texts, keyed_rules + [seg("short", 30.0, 10.0, 48.0, 10.0)]),
            "names with a space": simple_table(rows=(("截面", "KZ 1 500x500", "KZ 2 600x600"),) + keyed[1:3]
                                               + (("柱号", "KZ 1", "KZ 2"),)),
            "half of the names found above": simple_table(rows=(
                ("截面", "KZ1 500x500", "KZ2 600x600", "700x700", "800x800"), ("纵筋", "12φ20", "16φ22", "20φ25", "22φ25"),
                ("箍筋", "φ8@100", "φ10@100", "φ10@100", "φ12@100"), ("柱号", "KZ1", "KZ2", "KZ3", "KZ4"),
            ), xs=xs5),
            "names that begin longer names": simple_table(rows=(("截面", "KZ10 500x500", "KZ20 600x600"),) + keyed[1:]),
            "a single name": simple_table(rows=tuple(row[:2] for row in keyed), xs=(0.0, 30.0, 60.0)),
            "a data row with a merged cell of words": (merged, grid_rules),
            "the only full rule deeper than the header share": simple_table(
                rows=(("项目", "说明", "备注"), ("基础", "详见基础图", ""), ("柱", "详见柱表", ""), ("梁", "详见梁图", ""),
                      ("合计", "12", "8")),
                ys=ys5, missing={("h", 1, 2), ("h", 2, 2), ("h", 3, 2)},
            ),
        }
        for name, (texts, segments) in cases.items():
            with self.subTest(name):
                grid = table_bands(texts, segments)
                self.assertEqual((grid.header_row_indices, grid.header_evidence, grid.bottom_header_evidence), ((), (), ()))
        numbered = (("序号", "截面", "配筋"), ("1", "500x500", "12φ20"), ("2", "600x600", "16φ22"), ("3", "700x700", "20φ25"),
                    ("合计", "", "48φ20"))
        grid = table_bands(*simple_table(rows=numbered, ys=ys5))
        self.assertEqual((grid.header_row_indices, grid.header_col_indices, grid.candidate_header_cols), ((0,), (), (0,)))

    def test_staircase_outline_keeps_partly_closed_rows(self) -> None:
        xs = (0.0, 30.0, 60.0, 90.0, 120.0)
        missing = {("h", 4, 1), ("h", 4, 2), ("h", 4, 3), ("v", 2, 3), ("v", 3, 3), ("v", 4, 3)}
        rows = (("柱号", "KZ1", "KZ2", "KZ3"), ("截面", "500", "600", "700"), ("纵筋", "12φ20", "16φ22", "20φ25"),
                ("KZ-9", "", "", ""))
        texts, segments = simple_table(rows=rows, xs=xs, missing=missing)
        grid = table_bands(texts, segments)
        self.assertEqual((grid.n_rows, grid.n_cols), (4, 4))
        self.assertEqual(cell_with(grid, "Gt30").hints & {"outside"}, frozenset())
        self.assertEqual([grid.cell_at(3, c).hints >= {"outside", "empty"} for c in (1, 2, 3)], [True, True, True])
        self.assertIn("GH4.0", grid.rule_handles)
        self.assertNotIn("stray_rule", codes(grid))
        self.assertEqual([note.detail for note in notes_of(grid, "open_border")], ["bottom drawn 25%", "right drawn 75%"])

    def test_drawing_inside_a_cell_is_cut_off(self) -> None:
        xs, ys = (0.0, 40.0, 80.0, 120.0), (60.0, 40.0, 20.0, 0.0)
        rows = (("编号", "截面", "备注"), ("KZ1", "", "角柱"), ("KZ2", "500x500", "边柱"))
        texts, segments = simple_table(rows=rows, xs=xs, ys=ys)
        sketch = [seg("s1", 50, 24, 70, 24), seg("s2", 70, 24, 70, 36), seg("s3", 70, 36, 50, 36), seg("s4", 50, 36, 50, 24),
                  seg("lead", 40, 30, 50, 30)]
        texts.append(tb("label", "KZ1", 52, 37.2, h=1.5))
        grid = table_bands(texts, segments + sketch)
        self.assertEqual((grid.n_rows, grid.n_cols, len(grid.cells)), (3, 3, 9))
        [note] = notes_of(grid, "drawing_in_cell")
        self.assertEqual(note.handles, ("lead", "s1", "s2", "s3", "s4"))
        self.assertTrue(note.detail.startswith("cell (1, 1)"))
        self.assertFalse({"lead", "s1", "s2", "s3", "s4"} & set(grid.rule_handles))
        self.assertIn("label", grid.cell_at(1, 1).handles)

    def test_rule_ends_and_touching(self) -> None:
        texts, segments = simple_table()
        near = [piece for piece in segments if piece.handle != "GV1.0"] + [seg("GV1.0", 30, 0.05 * H, 30, 40)]
        self.assertIn("GV1.0", table_bands(texts, near).rule_handles)
        leader = segments + [seg("lead", -20, 25, -0.2 * H, 25)]
        grid = table_bands(texts, leader)
        self.assertEqual((grid.n_rows, grid.n_cols), (4, 3))
        self.assertNotIn("lead", grid.rule_handles)

    def test_rejected_candidates_say_why(self) -> None:
        xs, ys = (0.0, 30.0, 60.0, 90.0), (30.0, 20.0, 10.0, 0.0)
        numbers = [in_cell(f"n{r}{c}", str(100 + 25 * (3 * r + c)), xs, ys, r, c) for r in range(3) for c in range(3)]
        reading = read_tables(numbers, ruled(xs, ys))
        self.assertEqual(reading.grids, ())
        self.assertEqual([(item.reason, item.detail) for item in reading.rejected], [("no_label_cells", "every text holds a digit")])
        self.assertEqual(reading.rejected[0].bbox, (0.0, 0.0, 90.0, 30.0))
        self.assertEqual(len(reading.rejected[0].text_handles), 9)
        texts, segments = simple_table()
        open_sides = [piece for piece in segments if not piece.handle.startswith(("GV0", "GV3"))]
        self.assertEqual([item.reason for item in read_tables(texts, open_sides).rejected], ["too_few_rules"])
        detail = [
            seg("top", 0, 30, 90, 30), seg("bottom", 0, 0, 90, 0), seg("left", 0, 0, 0, 30), seg("right", 90, 0, 90, 30),
            seg("a", 30, 30, 30, 15), seg("b", 60, 0, 60, 15), seg("c", 0, 20, 75, 20), seg("d", 15, 10, 90, 10),
        ]
        labels = [in_cell(f"t{r}{c}", "标注", xs, ys, r, c) for r in range(3) for c in range(3)]
        [item] = read_tables(labels, detail).rejected
        self.assertEqual((item.reason, item.detail), ("drawing_loose_ends", "4 of 8 ends of inner rules end inside the outline on no rule"))

    def test_lost_outer_rows_are_reported(self) -> None:
        texts, segments = simple_table()
        segments = [piece for piece in segments if not piece.handle.startswith(("GH0", "GH4"))]
        grid = table_bands(texts, segments)
        self.assertEqual((grid.n_rows, grid.n_cols), (2, 3))
        lost = ("Gt00", "Gt01", "Gt02", "Gt30", "Gt31", "Gt32")
        self.assertEqual(grid.outside_handles, lost)
        self.assertTrue(grid.truncated)
        self.assertEqual(sorted(h for note in notes_of(grid, "truncated_outline") for h in note.handles), sorted(lost))

    def test_outside_handles_are_texts_just_outside_in_line(self) -> None:
        texts, segments = simple_table()
        texts += [tb("near", "注:单位mm", 2.0, -6.0), tb("far", "其余见说明", 2.0, -60.0), tb("side", "备", -6.0, 22.0),
                  tb("away", "附", -16.0, 22.0), tb("off", "图名", 95.0, -6.0)]
        grid = table_bands(texts, segments)
        self.assertEqual(grid.outside_handles, ("side", "near"))
        self.assertFalse(grid.truncated)

    def test_cell_items(self) -> None:
        xs, ys = (0.0, 30.0, 120.0), (50.0, 40.0, 30.0, 0.0)
        texts = [in_cell("h0", "编号", xs, ys, 0, 0), in_cell("h1", "说明", xs, ys, 0, 1), in_cell("b0", "1", xs, ys, 1, 0),
                 in_cell("b1", "C30", xs, ys, 1, 1), in_cell("f0", "注", xs, ys, 2, 0)]
        texts += [
            tb("n1", "1.本表适用于框架梁,未注明者见总说明。", 32.0, 23.0),
            tb("n2", "2.钢筋采用HRB400,箍筋采用HPB300,", 32.0, 23.0 - 1.6 * H),
            tb("n3", "末端做135°弯钩。", 32.0, 23.0 - 3.2 * H),
            tb("n4", "3.其余见各详图。", 32.0, 23.0 - 4.8 * H),
        ]
        grid = table_bands(texts, ruled(xs, ys))
        cell = cell_with(grid, "n1")
        self.assertEqual([item.handles for item in cell.items], [("n1",), ("n2", "n3"), ("n4",)])
        self.assertEqual([item.line_count for item in cell.items], [1, 2, 1])
        self.assertEqual(cell.text, "".join(text.text for text in texts[-4:]))
        self.assertEqual(cell.content.handles, ("n1", "n2", "n3", "n4"))
        self.assertEqual(cell_with(grid, "b1").items[0].text, "C30")

    def test_items_in_a_cell_follow_sentences_not_line_lengths(self) -> None:
        xs, ys = (0.0, 20.0, 110.0, 140.0), (40.0, 20.0, 0.0)
        label = ("同一连接", "区段长度", "内纵向受", "力钢筋")
        texts = [tb(f"w{k}", text, 10.0 - 0.5 * width_of(text, H), 34.0 - 1.4 * H * k) for k, text in enumerate(label)]
        texts += [
            tb("m0", "240厚多孔砖", 22.0, 34.0), tb("m1", "(材料容重小于等于13KN/M3)", 22.0, 34.0 - 1.4 * H),
            in_cell("b0", "1", xs, ys, 1, 0),
            tb("p0", "砌体填充墙每隔5m及转角处设构造柱,尺寸为墙厚x200,", 22.0, 14.0),
            tb("p1", "高度大于等于3米洞口两侧均设置GZ", 22.0, 14.0 - 1.4 * H),
            tb("p2", "窗台处设置通长窗台梁", 22.0, 14.0 - 2.8 * H),
            tb("c0", "-0.060", 120.0, 34.0), tb("c1", "以上", 122.4, 34.0 - 1.4 * H),
            tb("k0", "KZ-5 850x750", 112.0, 14.0), tb("k1", "20φ20", 112.0, 14.0 - 1.4 * H),
        ]
        grid = table_bands(texts, ruled(xs, ys))
        self.assertEqual([item.text for item in cell_with(grid, "w0").items], ["同一连接区段长度内纵向受力钢筋"])
        self.assertEqual([item.handles for item in cell_with(grid, "m0").items], [("m0", "m1")])
        self.assertEqual([item.handles for item in cell_with(grid, "p0").items], [("p0", "p1"), ("p2",)])
        self.assertEqual([item.text for item in cell_with(grid, "c0").items], ["-0.060以上"])
        self.assertEqual([item.handles for item in cell_with(grid, "k0").items], [("k0",), ("k1",)])
        self.assertEqual(groups(join_same_line(texts[:4])), [("w0",), ("w1",), ("w2",), ("w3",)])


def layout_inputs(entities) -> tuple[list[TextBox], list[Segment]]:
    """The reader base's entities as this module's inputs (texts; lines and polyline pieces)."""

    texts: list[TextBox] = []
    segments: list[Segment] = []
    for entity in entities:
        if entity.text is not None:
            info = entity.text
            texts.append(TextBox(
                handle=entity.handle, text=info.value, bbox=info.box, insert=info.origin, height=info.height,
                rotation_deg=info.rotation_deg, layer=entity.layer,
            ))
        elif entity.kind in ("segment", "polyline"):
            for start, end in entity.segments():
                segments.append(Segment(entity.handle, start, end, entity.layer))
    return texts, segments


def digest(value) -> str:
    return hashlib.sha256(repr(value).encode("utf-8")).hexdigest()[:12]


def table_entry(grid: TableGrid) -> tuple:
    """Shape, header rows and columns, and a digest of the rest a reader takes from ``grid``: bands, evidence,
    candidates, outside texts, rules, notes and every cell (span, flags, hints, reading and handles in order,
    diagonal and its labels, items with handles and notes)."""

    cells = tuple(
        (
            cell.row, cell.col, cell.row_span, cell.col_span, cell.is_header, cell.is_row_header, cell.diagonal,
            tuple(sorted(cell.hints)), cell.reading, cell.handles, cell.diagonal_handles,
            tuple(label.reading if label is not None else None for label in (cell.column_label, cell.row_label)),
            tuple((item.reading, item.all_handles, tuple(sorted(note.code for note in item.notes))) for item in cell.items),
        )
        for cell in grid.cells
    )
    rest = (
        grid.title_rows, grid.footer_rows, grid.header_evidence, grid.bottom_header_evidence, grid.header_col_evidence,
        grid.candidate_header_rows, grid.candidate_header_cols, grid.outside_handles, grid.truncated, grid.rule_handles,
        tuple(sorted((note.code, note.handles) for note in grid.notes)), cells,
    )
    return (grid.n_rows, grid.n_cols), grid.header_row_indices, grid.header_col_indices, digest(rest)


def joins_digest(joined: list[JoinedText]) -> str:
    return digest(tuple(
        (item.reading, item.handles, item.all_handles, item.line_count,
         tuple(sorted((note.code, note.handles) for note in item.notes)))
        for item in joined
    ))


def rejected_counts(reading: TableReading) -> tuple[tuple[str, int], ...]:
    counts: dict[str, int] = {}
    for item in reading.rejected:
        counts[item.reason] = counts.get(item.reason, 0) + 1
    return tuple(sorted(counts.items()))


SHEET_01, SHEET_04 = "84944", "84194"

#: Every sheet of the official set as read now: digest of its joined texts, rejected candidates by reason,
#: and per table (shape, header rows, header columns, digest of the rest). A change here is a change of
#: output: check it on the drawing before updating the entry.
SHEET_MANIFEST: dict[str, tuple[str, tuple[tuple[str, int], ...], tuple[tuple, ...]]] = {
    "01/33": (
        "33b1051097d1",
        (("sheet_frame", 1), ("too_few_filled_cells", 1), ("too_few_rules", 2)),
        (
            ((9, 5), (0, 1), (0, 1), "7d81642fb8d1"),
            ((20, 2), (), (0,), "dc458220ee51"),
            ((15, 7), (0,), (0, 1), "e2ee15292618"),
            ((5, 6), (0,), (), "4985aa845ec3"),
            ((5, 4), (0,), (), "da892511f814"),
            ((5, 10), (0,), (0,), "5d5c2b3b179a"),
            ((6, 2), (0,), (), "ce8c37f4d6a2"),
            ((8, 6), (0,), (0, 1, 2), "9fd260cb6df9"),
            ((6, 4), (), (), "1e609dd1efbf"),
            ((3, 5), (0,), (0,), "fdc3f36ddf13"),
            ((17, 2), (0,), (0,), "8e5c03ce6de3"),
        ),
    ),
    "02/33": (
        "0c7d9fa11aa9",
        (("drawing_loose_ends", 11), ("rotated_rules", 1), ("too_few_filled_cells", 14), ("too_few_rules", 17)),
        (),
    ),
    "03/33": (
        "dc0f3034134c",
        (("sheet_frame", 1), ("too_few_rules", 1)),
        (),
    ),
    "04/33": (
        "57bdc2dc9c34",
        (("drawing_loose_ends", 14), ("drawing_partial_sides", 2), ("rotated_rules", 1), ("too_few_filled_cells", 2),
         ("too_few_rules", 19)),
        (
            ((5, 2), (), (0,), "045b040bccb0"),
        ),
    ),
    "05/33": (
        "de9946491d02",
        (("drawing_loose_ends", 2), ("sheet_frame", 1), ("too_few_filled_cells", 1), ("too_few_rules", 5)),
        (),
    ),
    "06/33": (
        "dbc7f324de28",
        (("drawing_loose_ends", 2), ("rotated_rules", 1), ("sheet_frame", 1), ("too_few_filled_cells", 8),
         ("too_few_rules", 6)),
        (),
    ),
    "07/33": (
        "39cf4d3488f8",
        (("drawing_loose_ends", 1), ("sheet_frame", 1), ("too_few_rules", 1)),
        (
            ((4, 5), (0, 1), (), "a73ccf1749dd"),
            ((10, 18), (), (0,), "e4ecdf4786ea"),
        ),
    ),
    "08/33": (
        "664fdca90790",
        (("drawing_loose_ends", 1), ("sheet_frame", 1), ("too_few_rules", 1)),
        (),
    ),
    "09/33": (
        "3bc4053ee274",
        (("sheet_frame", 1), ("too_few_filled_cells", 1), ("too_few_rules", 1)),
        (),
    ),
    "10/33": (
        "0f43f07f883a",
        (("drawing_loose_ends", 1), ("sheet_frame", 1), ("too_few_rules", 1)),
        (),
    ),
    "11/33": (
        "daf128e1c41f",
        (("drawing_loose_ends", 3), ("sheet_frame", 1), ("too_few_rules", 2)),
        (
            ((17, 5), (16,), (0,), "ea03fedfcc75"),
        ),
    ),
    "12/33": (
        "3f2a451ef573",
        (("drawing_loose_ends", 5), ("sheet_frame", 1), ("too_few_filled_cells", 1), ("too_few_rules", 1)),
        (
            ((17, 17), (16,), (0,), "9e8aee394b38"),
            ((9, 8), (0,), (0,), "833d0276ffe8"),
        ),
    ),
    "13/33": (
        "821646c3efc8",
        (("sheet_frame", 1), ("too_few_rules", 1)),
        (
            ((19, 17), (18,), (0,), "22c925c0e910"),
        ),
    ),
    "14/33": (
        "06ebdcda3b52",
        (("sheet_frame", 1), ("too_few_filled_cells", 2), ("too_few_rules", 1)),
        (),
    ),
    "15/33": (
        "cd54d446bff6",
        (("drawing_loose_ends", 1), ("sheet_frame", 1), ("too_few_rules", 1)),
        (
            ((2, 5), (0,), (), "36d8a43099a0"),
        ),
    ),
    "16/33": (
        "4a21f5c397c3",
        (("drawing_loose_ends", 4), ("too_few_rules", 1)),
        (),
    ),
    "17/33": (
        "e2d9c25135f6",
        (("drawing_loose_ends", 1), ("sheet_frame", 1), ("too_few_rules", 1)),
        (
            ((3, 5), (0,), (), "268f4ba6560e"),
        ),
    ),
    "18/33": (
        "b0a8913bb43b",
        (("drawing_loose_ends", 1), ("sheet_frame", 1), ("too_few_rules", 1)),
        (),
    ),
    "19/33": (
        "f755419ffd11",
        (("drawing_loose_ends", 1), ("sheet_frame", 1), ("too_few_rules", 1)),
        (),
    ),
    "20/33": (
        "2274dbc1af62",
        (("drawing_loose_ends", 1), ("sheet_frame", 1), ("too_few_rules", 2)),
        (
            ((3, 5), (0,), (), "3ce273983eeb"),
        ),
    ),
    "21/33": (
        "850aa70f2311",
        (("drawing_loose_ends", 1), ("sheet_frame", 1), ("too_few_rules", 1)),
        (),
    ),
    "22/33": (
        "854235ab10e7",
        (("drawing_loose_ends", 1), ("sheet_frame", 1), ("too_few_rules", 1)),
        (
            ((3, 5), (0,), (), "24f72834838c"),
        ),
    ),
    "23/33": (
        "11e9ad5ba0b4",
        (("drawing_loose_ends", 1), ("sheet_frame", 1), ("too_few_rules", 2)),
        (),
    ),
    "24/33": (
        "4be839c6e1ed",
        (("drawing_loose_ends", 1), ("sheet_frame", 1), ("too_few_rules", 3)),
        (
            ((3, 5), (0,), (), "399d41dee085"),
        ),
    ),
    "25/33": (
        "47e13b4d4b9a",
        (("drawing_loose_ends", 1), ("sheet_frame", 1), ("too_few_rules", 1)),
        (),
    ),
    "26/33": (
        "24a0c2d7e38a",
        (("drawing_loose_ends", 1), ("sheet_frame", 1), ("too_few_rules", 1)),
        (
            ((3, 5), (0,), (), "9f562744b28c"),
        ),
    ),
    "27/33": (
        "7fdf05b3d988",
        (("drawing_loose_ends", 1), ("sheet_frame", 1), ("too_few_rules", 2)),
        (),
    ),
    "28/33": (
        "fa640dab3a2e",
        (("drawing_loose_ends", 1), ("sheet_frame", 1), ("too_few_rules", 1)),
        (
            ((2, 5), (0,), (), "9966c1c57e47"),
        ),
    ),
    "29/33": (
        "c52317947aa2",
        (("drawing_loose_ends", 7), ("sheet_frame", 1), ("too_few_rules", 6)),
        (
            ((2, 5), (0,), (), "097c0f95d644"),
        ),
    ),
    "30/33": (
        "3d8e1d558c50",
        (("drawing_loose_ends", 11), ("drawing_partial_sides", 2), ("sheet_frame", 1), ("too_few_filled_cells", 3),
         ("too_few_rules", 9)),
        (),
    ),
    "31/33": (
        "43a0e4b59acb",
        (("drawing_loose_ends", 20), ("drawing_partial_sides", 1), ("drawing_straddling_texts", 3),
         ("no_label_cells", 3), ("too_few_filled_cells", 6), ("too_few_rules", 16)),
        (
            ((13, 10), (0, 1, 2), (), "5cd912361e2b"),
            ((16, 10), (0, 1, 2), (), "54f991139429"),
        ),
    ),
    "32/33": (
        "7ac8c99fe14f",
        (("drawing_loose_ends", 7), ("rotated_rules", 3), ("sheet_frame", 1), ("too_few_filled_cells", 22),
         ("too_few_rules", 3)),
        (),
    ),
    "33/33": (
        "9e8d8d226977",
        (("drawing_loose_ends", 2), ("drawing_partial_sides", 1), ("sheet_frame", 1), ("too_few_filled_cells", 5),
         ("too_few_rules", 11)),
        (),
    ),
}


@unittest.skipUnless(
    all((REAL_SHEETS / drawing / "entities.jsonl").is_file() for drawing in (SHEET_01, SHEET_04)),
    "official structure outputs are not present",
)
class OfficialDrawingTests(unittest.TestCase):
    """Acceptance on the official structure set (01/33 = 84944, 04/33 = 84194), read through the reader base."""

    @classmethod
    def setUpClass(cls) -> None:
        from cdm_ir.capabilities.sheet_entities import CompilerSheetEntityPort

        cls.port = CompilerSheetEntityPort(REAL_OUTPUTS)
        cls.loaded: dict[str, tuple[list[TextBox], list[Segment]]] = {}
        cls.readings: dict[str, TableReading] = {}

    @classmethod
    def inputs(cls, drawing_id: str) -> tuple[list[TextBox], list[Segment]]:
        from cdm_ir.disciplines.structure.extractors.readers import load_sheet

        if drawing_id not in cls.loaded:
            cls.loaded[drawing_id] = layout_inputs(load_sheet(cls.port, drawing_id).entities)
        return cls.loaded[drawing_id]

    @classmethod
    def drawing(cls, number: str) -> str | None:
        for drawing_id in cls.port.drawing_ids():
            if cls.port.drawing_info(drawing_id).get("number") == number:
                return drawing_id
        return None

    def sheet(self, number: str) -> tuple[list[TextBox], list[Segment]]:
        drawing_id = self.drawing(number)
        if drawing_id is None:
            self.skipTest(f"{number} is not in the set")
        return self.inputs(drawing_id)

    def tables(self, number: str) -> TableReading:
        if number not in self.readings:
            self.readings[number] = read_tables(*self.sheet(number))
        return self.readings[number]

    def grid_on(self, number: str, handle: str) -> TableGrid:
        found = [grid for grid in self.tables(number).grids if any(handle in cell.handles for cell in grid.cells)]
        self.assertEqual(len(found), 1, f"{handle} should be in exactly one table")
        return found[0]

    def grid_holding(self, drawing_id: str, handle: str) -> TableGrid:
        texts, segments = self.inputs(drawing_id)
        found = [grid for grid in table_grids(texts, segments) if any(handle in cell.handles for cell in grid.cells)]
        self.assertEqual(len(found), 1, f"{handle} should be in exactly one table")
        return found[0]

    def test_01_strength_table_reads_six_body_rows_by_five_columns(self) -> None:
        grid = self.grid_holding(SHEET_01, "9415B")
        self.assertEqual((grid.n_rows, grid.n_cols), (9, 5))
        self.assertEqual((grid.title_rows, grid.header_rows, grid.body_rows, grid.footer_rows), (0, 2, 6, 1))
        self.assertEqual(grid.header_cols, 2)
        self.assertEqual(grid.header_evidence, ("spanning_header", "digit_contrast"))
        first = grid.header_rows

        def handles(row: int, col: int) -> tuple[str, ...]:
            return grid.cell_at(first + row, col).handles

        self.assertEqual([handles(row, 1) for row in range(4)], [("9413C",), ("93EEC",), ("96DAB", "96E30"), ("96DAD",)])
        self.assertEqual([handles(row, 2) for row in range(4)], [("93EEB",), ("94132",), ("96DAC", "96E31"), ("96DAE",)])
        self.assertEqual([handles(row, 3) for row in (4, 5)], [("93EE0",), ("93EE9",)])
        self.assertEqual([handles(row, 0) for row in (4, 5)], [("93EE1",), ("93EEA",)])
        self.assertEqual([grid.cell_at(first + row, 0).col_span for row in (4, 5)], [2, 2])
        ground = grid.cell_at(first, 0)
        self.assertEqual((ground.handles, ground.row_span), (("9413B",), 2))
        upper = grid.cell_at(first + 2, 0)
        self.assertEqual((upper.handles, upper.row_span), (("9413E",), 1))
        self.assertEqual(grid.cell_at(first + 3, 0).handles, ())
        self.assertEqual(grid.cell_at(first + 6, 0).handles, ("93EE2", "93EE3"))
        self.assertEqual([note.handles for note in notes_of(grid, "doubled_rule")], [("93EC0", "93ED7", "93EDA")])

    def test_01_p8_sits_in_the_first_body_row_and_three_slashes_are_not_applicable(self) -> None:
        grid = self.grid_holding(SHEET_01, "9415B")
        p8 = cell_with(grid, "9415B")
        self.assertEqual((p8.row - grid.header_rows, p8.col), (0, 4))
        self.assertEqual(p8.content.handles, ("9415B", "94106"))
        self.assertIn("P8", p8.text)
        self.assertEqual([cell.handles for cell in grid.column_headers(p8)], [("93ED0",)])
        self.assertIn("9413C", grid.cell_at(p8.row, 1).handles)
        below = grid.cell_at(p8.row + 1, 4)
        self.assertEqual((below.content, below.diagonal), (None, None))
        slashed = {}
        for handle in ("93EEE", "93EEF", "93ED4"):
            cell = cell_with(grid, handle)
            self.assertTrue(cell.not_applicable, handle)
            self.assertIn("not_applicable", cell.hints)
            slashed[handle] = (cell.row - grid.header_rows, cell.col)
        self.assertEqual(slashed, {"93EEE": (2, 4), "93EEF": (3, 4), "93ED4": (5, 4)})
        self.assertEqual(sum(cell.not_applicable for cell in grid.cells), 3)

    def test_01_region_call_reads_the_same_table(self) -> None:
        texts, segments = self.inputs(SHEET_01)
        whole = self.grid_holding(SHEET_01, "9415B")
        x0, y0, x1, y1 = whole.bbox
        pad = 5.0
        inside = lambda box: box[0] >= x0 - pad and box[2] <= x1 + pad and box[1] >= y0 - pad and box[3] <= y1 + pad
        region_texts = [text for text in texts if text.bbox is not None and inside(text.bbox)]
        region_segments = [
            piece for piece in segments
            if inside((min(piece.start[0], piece.end[0]), min(piece.start[1], piece.end[1]),
                       max(piece.start[0], piece.end[0]), max(piece.start[1], piece.end[1])))
        ]
        grid = table_bands(region_texts, region_segments)
        self.assertEqual((grid.n_rows, grid.n_cols, grid.header_rows, grid.body_rows), (9, 5, 2, 6))
        self.assertEqual([(cell.row, cell.col, cell.handles) for cell in grid.cells],
                         [(cell.row, cell.col, cell.handles) for cell in whole.cells])

    def test_04_p8_sentence_joins_with_both_handles(self) -> None:
        texts, segments = self.inputs(SHEET_04)
        joined = by_handle(join_same_line(texts, segments), "82B88")
        self.assertEqual(joined.handles, ("82B88", "82D00"))
        self.assertEqual(joined.text, "2.本工程防水的设计抗渗等级为P8")
        self.assertEqual((joined.span("82B88"), joined.span("82D00")), ((0, 15), (15, 17)))
        self.assertEqual(joined.line_count, 1)

    def test_01_c25_c35_c40_are_header_cells(self) -> None:
        grid = self.grid_holding(SHEET_01, "94200")
        body = grid.body_cells()
        for handle in ("94200", "941FC", "941FA"):
            cell = cell_with(grid, handle)
            self.assertTrue(cell.is_header, handle)
            self.assertIn("header_row", cell.hints)
            self.assertLess(cell.last_row, grid.header_rows)
            self.assertNotIn(cell, body)
        self.assertIn("split_header", grid.header_evidence)
        self.assertEqual(cell_with(grid, "9420E").diagonal, "split")

    def test_wrapped_note_lines_on_03_and_06(self) -> None:
        for number, pairs in (("06/33", (("6B8DB", "6B8EF"), ("6B8DE", "6B8F7"))), ("03/33", (("83D30", "83D31"),))):
            drawing_id = self.drawing(number)
            if drawing_id is None:
                self.skipTest(f"{number} is not in the set")
            texts, segments = self.inputs(drawing_id)
            joined = join_same_line(texts, segments)
            for first, second in pairs:
                with self.subTest(number=number, first=first):
                    item = by_handle(joined, first)
                    self.assertIn(second, item.handles)
                    lines = {part.handle: part.line for part in item.parts}
                    self.assertEqual(lines[second], lines[first] + 1)

    def test_beam_tables_over_one_row_have_their_header(self) -> None:
        for number in ("15/33", "28/33", "29/33"):
            with self.subTest(number=number):
                [grid] = [grid for grid in self.tables(number).grids if grid.n_rows == 2]
                self.assertEqual((grid.n_cols, grid.header_row_indices, grid.header_evidence), (5, (0,), ("digit_contrast",)))
                self.assertEqual(grid.cell_at(0, 0).content.text, "编号")
                self.assertEqual(grid.header_col_indices, ())

    def test_04_fifty_is_data_not_a_header(self) -> None:
        grid = self.grid_on("04/33", "82B90")
        self.assertEqual((grid.n_rows, grid.n_cols), (5, 2))
        self.assertEqual((grid.header_row_indices, grid.header_evidence, grid.bottom_header_evidence), ((), (), ()))
        self.assertEqual((grid.header_col_indices, grid.header_col_evidence), ((0,), ("digit_contrast",)))
        fifty, forty = cell_with(grid, "82B90"), cell_with(grid, "82CFE")
        self.assertFalse(fifty.is_header)
        self.assertIn("header_candidate", fifty.hints)
        self.assertIn(fifty, grid.body_cells())
        self.assertEqual(grid.column_headers(forty), ())
        self.assertEqual([cell.handles for cell in grid.row_headers(forty)], [("82CFD",)])
        self.assertEqual([cell.handles for cell in grid.column_headers(forty, rows=grid.candidate_header_rows)], [("82B90",)])

    def test_01_headers_of_every_table(self) -> None:
        expected = {
            "93EDF": ((9, 5), (0, 1), ("spanning_header", "digit_contrast"), (0, 1), ("spanning_header", "digit_contrast")),
            "940AA": ((20, 2), (), (), (0,), ("digit_contrast",)),
            "93F59": ((15, 7), (0,), ("digit_contrast",), (0, 1), ("spanning_header", "digit_contrast")),
            "93FC7": ((5, 6), (0,), ("digit_contrast",), (), ()),
            "940C3": ((5, 4), (0,), ("digit_contrast",), (), ()),
            "94202": ((5, 10), (0,), ("split_header",), (0,), ("split_header",)),
            "940EB": ((6, 2), (0,), ("digit_contrast",), (), ()),
            "94042": ((8, 6), (0,), ("spanning_header", "digit_contrast"), (0, 1, 2), ("spanning_header",)),
            "9407E": ((6, 4), (), (), (), ()),
            "93F8D": ((3, 5), (0,), ("digit_contrast",), (0,), ("digit_contrast",)),
            "96DB3": ((17, 2), (0,), ("digit_contrast",), (0,), ("digit_contrast",)),
        }
        self.assertEqual(len(self.tables("01/33").grids), len(expected))
        for handle, (shape, rows, evidence, cols, col_evidence) in expected.items():
            with self.subTest(handle=handle):
                grid = self.grid_on("01/33", handle)
                self.assertEqual((grid.n_rows, grid.n_cols), shape)
                self.assertEqual((grid.header_row_indices, grid.header_evidence, grid.bottom_header_evidence), (rows, evidence, ()))
                self.assertEqual((grid.header_col_indices, grid.header_col_evidence), (cols, col_evidence))
                self.assertEqual(grid.outside_handles == (), handle not in ("93EDF", "93FC7", "940C3", "9407E"))
                self.assertFalse(grid.truncated)

    def test_01_items_of_cells(self) -> None:
        footnote = cell_with(self.grid_on("01/33", "940C3"), "94016")
        self.assertIn("footer_row", footnote.hints)
        self.assertEqual([item.handles for item in footnote.items], [("94016", "94015", "94014", "94013"), ("94012",), ("941D2",)])
        self.assertEqual([item.text[:2] for item in footnote.items], ["注:", "2.", "3."])
        lap = self.grid_on("01/33", "93F8D")
        self.assertEqual([item.text for item in cell_with(lap, "93F80").items], ["同一连接区段长度内纵向受力钢筋接头面积百分率"])
        masonry = self.grid_on("01/33", "94042")
        self.assertEqual([item.text for item in cell_with(masonry, "94039").items], ["非承重墙"])
        self.assertEqual([item.text for item in cell_with(masonry, "94139").items], ["-0.060以上"])
        notes = cell_with(masonry, "9402E").items
        self.assertEqual(len(notes), 16)
        self.assertEqual([item.text[:6] for item in notes[2:4]], ["高度大于等于", "窗台处设置通"])
        split = cell_with(self.grid_on("12/33", "44ED5"), "44ED5")
        self.assertEqual([item.text for item in split.items], ["梁宽", "柱边长"])

    def test_07_wall_tables(self) -> None:
        wall = self.grid_on("07/33", "80960")
        self.assertEqual((wall.n_rows, wall.n_cols, wall.title_rows), (4, 5, 1))
        self.assertEqual((wall.header_row_indices, wall.header_evidence), ((0, 1), ("title_row", "digit_contrast")))
        self.assertEqual(wall.header_col_indices, ())
        piers = self.grid_on("07/33", "80811")
        self.assertEqual((piers.n_rows, piers.n_cols), (10, 18))
        self.assertEqual((piers.header_row_indices, piers.header_col_indices, piers.header_col_evidence), ((), (0,), ("digit_contrast",)))

    def test_column_schedules_keep_their_staircase_outline(self) -> None:
        for number, handle, shape, header in (
            ("11/33", "5AA19", (17, 5), (16,)), ("12/33", "4E045", (17, 17), (16,)), ("13/33", "505BD", (19, 17), (18,)),
        ):
            with self.subTest(number=number):
                grid = self.grid_on(number, handle)
                self.assertEqual((grid.n_rows, grid.n_cols), shape)
                self.assertEqual((grid.header_row_indices, grid.header_evidence, grid.bottom_header_evidence), (header, (), ("key_row",)))
                self.assertEqual((grid.header_col_indices, grid.header_col_evidence), ((0,), ("digit_contrast",)))
                self.assertEqual((grid.outside_handles, grid.truncated), ((), False))
                self.assertTrue(any("outside" in cell.hints for cell in grid.cells))
                self.assertIn("open_border", {note.code for note in grid.notes})
                self.assertTrue(grid.cell_at(header[0], 1).is_header)
        grid = self.grid_on("11/33", "5AA19")
        key = cell_with(grid, "5AA19")
        self.assertEqual((key.row, key.col, key.text, key.is_header), (16, 4, "LZ-36", True))
        self.assertEqual([cell.handles for cell in grid.column_headers(cell_with(grid, "5A8D1"))], [("5A759",)])
        self.assertEqual([note.detail for note in notes_of(grid, "open_border")], ["left drawn 65%", "top drawn 25%", "right drawn 14%"])

    def test_section_sketches_near_the_schedule_rules_stay_out(self) -> None:
        for number, sketch, schedule in (("13/33", "5C03F", "505BD"), ("12/33", "4E321", "4E045")):
            with self.subTest(number=number):
                grid = self.grid_on(number, schedule)
                self.assertNotIn(sketch, grid.rule_handles)
                self.assertNotIn("drawing_in_cell", codes(grid))
                self.assertFalse(any(sketch in item.rule_handles for item in self.tables(number).rejected))

    def test_31_material_tables(self) -> None:
        for handle, shape in (("55E17", (13, 10)), ("57266", (16, 10))):
            with self.subTest(handle=handle):
                grid = self.grid_on("31/33", handle)
                self.assertEqual((grid.n_rows, grid.n_cols, grid.title_rows), shape + (1,))
                self.assertEqual(grid.header_row_indices, (0, 1, 2))
                self.assertEqual(grid.header_evidence, ("title_row", "spanning_header", "digit_contrast"))

    def test_joins_on_the_notes_sheets(self) -> None:
        for number, handle, handles, text in (
            ("06/33", "6B8DD", ("6B8DD", "6B8F6"), "3. 配筋规则详见22G101-3"),
            ("11/33", "5ADC7", ("5ADC7", "5ADC9", "5ADC8", "5ADCC"), "3.施工时参照图集22G101-1"),
            ("04/33", "82BDB", ("82BDB", "82BDC"), "2.后浇带处底板和外墙"),
            ("04/33", "82BDD", ("82BDD",), "注:附加防水层做法"),
            ("03/33", "83D58", ("83D58", "83D49", "83D4A"), "(7)作业平台脚手板"),
        ):
            with self.subTest(number=number, handle=handle):
                item = by_handle(join_same_line(*self.sheet(number)), handle)
                self.assertEqual((item.handles, item.line_count), (handles, len(handles)))
                self.assertTrue(item.text.startswith(text), item.text)
        stair = by_handle(join_same_line(*self.sheet("03/33")), "83D58")
        self.assertIn("大于150mm时", stair.text)
        units = [item for item in join_same_line(*self.sheet("01/33")) if item.text == "KN/m2"]
        self.assertEqual(len(units), 8)
        self.assertEqual({tuple(part.script for part in item.parts) for item in units}, {(None, "superscript")})

    def test_01_semicolon_item_over_its_hanging_clause(self) -> None:
        joined = join_same_line(*self.sheet("01/33"))
        item, clause = by_handle(joined, "93F65"), by_handle(joined, "93F68")
        self.assertEqual((item.handles, item.text), (("93F69", "93F6A", "93F65"), "a.La=ζLab一般情况下ζ取1.0;"))
        self.assertEqual(clause.handles, ("93F68",))
        for each in (item, clause):
            [note] = each.notes
            self.assertEqual((note.code, note.handles), ("possible_continuation", ("93F65", "93F68")))
            self.assertTrue(note.detail.startswith("ends with a semicolon, next line hangs under its item"), note.detail)

    def test_06_symbols_drawn_over_blanks(self) -> None:
        joined = join_same_line(*self.sheet("06/33"))
        overlays = {overlay.handle: (overlay.host, overlay.kind) for item in joined for overlay in item.overlays}
        self.assertEqual(overlays, {
            "6B8EE": ("6B8DB", "superscript"), "6B8EB": ("6B8EA", "subscript"), "6B8EC": ("6B8EA", "subscript"),
            "6B8ED": ("6B8FD", "symbol"), "6B8F2": ("6B8FE", "symbol"), "6B8F3": ("6B8FE", "symbol"),
            "6B8F4": ("6B8FE", "symbol"),
        })
        beam = by_handle(joined, "6B8F1")
        self.assertIn("纵筋为T4φ18;B4φ18,箍筋为φ8", beam.reading)
        self.assertNotIn("6B8F2", beam.handles)
        self.assertIn("6B8F2", beam.all_handles)

    def test_rebar_callouts_over_blanks_on_the_slab_sheets(self) -> None:
        for number, sentence, bars, ties in (
            ("14/33", "447D9", "447DB", "447DA"), ("16/33", "236B9", "236BB", "236BA"), ("19/33", "247CC", "247CE", "247CD"),
            ("21/33", "39806", "39808", "39807"), ("23/33", "3980B", "3980D", "3980C"), ("25/33", "2484A", "2484C", "2484B"),
        ):
            with self.subTest(number=number):
                joined = join_same_line(*self.sheet(number))
                item = by_handle(joined, sentence)
                self.assertTrue(item.text.endswith(",内配 的钢筋."), item.text)
                self.assertTrue(item.reading.endswith(",内配4φ12的钢筋."), item.reading)
                self.assertEqual([(overlay.handle, overlay.text) for overlay in item.overlays], [(bars, "4φ12")])
                self.assertEqual(by_handle(joined, ties).handles, (ties,))

    def test_every_sheet_reads_as_recorded(self) -> None:
        self.maxDiff = None
        numbers = sorted(self.port.drawing_info(drawing_id).get("number") for drawing_id in self.port.drawing_ids())
        self.assertEqual(numbers, sorted(SHEET_MANIFEST))
        for number, (joins, rejected, tables) in SHEET_MANIFEST.items():
            with self.subTest(number=number):
                reading = self.tables(number)
                self.assertEqual(tuple(table_entry(grid) for grid in reading.grids), tables)
                self.assertEqual(rejected_counts(reading), rejected)
                self.assertEqual(joins_digest(join_same_line(*self.sheet(number))), joins)

    def test_sweep_every_sheet(self) -> None:
        swept, spent, slowest = 0, 0.0, (0.0, "")
        for drawing_id in sorted(self.port.drawing_ids()):
            texts, segments = self.inputs(drawing_id)
            source = {text.handle: text.text for text in texts}
            with self.subTest(drawing=drawing_id):
                started = time.perf_counter()
                joined = join_same_line(texts, segments)
                reading = read_tables(texts, segments)
                best = table_bands(texts, segments, grids=reading.grids)
                elapsed = time.perf_counter() - started
                spent += elapsed
                slowest = max(slowest, (elapsed, drawing_id))
                self.assertEqual(sorted(h for item in joined for h in item.all_handles), sorted(source))
                for item in joined:
                    self.assertEqual(len(item.notes), len(set(item.notes)))
                    for part in item.parts:
                        self.assertEqual(item.text[part.start:part.end], source[part.handle])
                self.assertEqual(best is None, not reading.grids)
                if best is not None:
                    [same] = [grid for grid in reading.grids if grid.bbox == best.bbox]
                    self.assertEqual(best.cells, same.cells)
                    self.assertEqual(len(notes_of(best, "other_grid")), len(reading.grids) - 1)
                cell_texts: list[str] = []
                rules: list[str] = []
                for grid in reading.grids:
                    self.assertEqual(list(grid.rule_handles), sorted(set(grid.rule_handles)))
                    self.assertEqual(len(grid.notes), len(set(grid.notes)))
                    rules += grid.rule_handles
                    self.assertEqual(bool(grid.header_row_indices), bool(grid.header_evidence or grid.bottom_header_evidence))
                    self.assertEqual(bool(grid.header_col_indices), bool(grid.header_col_evidence))
                    header_rows = set(grid.header_row_indices)
                    for cell in grid.cells:
                        cell_texts += cell.handles
                        self.assertEqual(sorted(h for item in cell.items for h in item.all_handles), sorted(cell.handles))
                        if cell.is_header:
                            self.assertNotIn("outside", cell.hints)
                            self.assertLessEqual(set(range(cell.row, cell.last_row + 1)), header_rows)
                    self.assertFalse(set(grid.outside_handles) & set(cell_texts))
                self.assertEqual(len(cell_texts), len(set(cell_texts)))
                self.assertEqual(len(rules), len(set(rules)))
                for rejected in reading.rejected:
                    self.assertTrue(rejected.reason and rejected.detail)
                swept += 1
        self.assertEqual(swept, 33)
        self.assertLess(slowest[0], 3.0, slowest)
        self.assertLess(spent, 30.0)


if __name__ == "__main__":
    unittest.main()
