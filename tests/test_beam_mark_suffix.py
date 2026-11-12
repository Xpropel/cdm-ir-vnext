from __future__ import annotations

import unittest

from cdm_ir.bindings.span_supports import parse_mark_span_text
from cdm_ir.capabilities.identity_tools import parse_pingfa_beam_mark
from cdm_ir.disciplines.structure.extractors.readers.beam_table import read_beam_tables
from tests.test_readers_common import Rows, synthetic_sheet


class BeamMarkSuffixTests(unittest.TestCase):
    def test_a_letter_after_the_number_is_part_of_the_mark(self) -> None:
        for text, mark, spans, cantilever in (
            ("KL3b (2) 250x600", "KL3b", 2, "none"),
            ("L21c(1)", "L21c", 1, "none"),
            ("WKL5(3A) 300x700", "WKL5", 3, "one_end"),
            ("KL7（2B）", "KL7", 2, "both_ends"),
        ):
            with self.subTest(text=text):
                found = parse_mark_span_text(text)
                self.assertEqual((found["mark"], found["span_count"], found["cantilever"]), (mark, spans, cantilever))

    def test_section_like_texts_are_not_suffixed_marks(self) -> None:
        for text in ("L75x8", "L75x8(2)", "KL3ab(2)", "L4a2(1)"):
            with self.subTest(text=text):
                self.assertIsNone(parse_mark_span_text(text))

    def test_concentrated_mark_keeps_suffix_span_and_section(self) -> None:
        parsed = parse_pingfa_beam_mark(["KL3b (2) 250x600", "%%1328@100/200(2)"])
        self.assertEqual((parsed["state"], parsed["mark"], parsed["span_count"], parsed["section_mm"]), ("parsed", "KL3b", 2, [250, 600]))
        alone = parse_pingfa_beam_mark(["L21c"])
        self.assertEqual((alone["mark"], alone["placement"]), ("L21c", "mark_only"))


class BeamTableTests(unittest.TestCase):
    def test_rows_are_read_by_column_header(self) -> None:
        rows = Rows()
        made = {"title": rows.text("次梁配筋表", 300, 512, 3)}
        header = {"mark": rows.text("梁编号", 300, 504, 3)}
        for name, label, x in (("section", "截面b×h", 330), ("top", "上部纵筋", 370), ("bottom", "下部纵筋", 410), ("stirrup", "箍筋", 450)):
            header[name] = rows.text(label, x, 504, 3)
        cells = {}
        for y, values in ((496, ("L3b", "250x400", "2%%13918", "3%%13920", "φ8@150(2)")), (488, ("KL12", "300x600", "3%%13922", "4%%13922", "φ10@100(2)"))):
            cells[values[0]] = [rows.text(value, x, y, 3) for value, x in zip(values, (300, 330, 370, 410, 450))]
        rows.rows[[row["handle"] for row in rows.rows].index(cells["L3b"][4])]["draw_ops"][0]["label"]["text"] = "%%1328@150(2)"
        rows.text("L9", 600, 496, 3)
        found = {row.mark: row for row in read_beam_tables(synthetic_sheet(rows.rows, "BTAB1"))}
        self.assertEqual(set(found), {"L3b", "KL12"})
        first = found["L3b"]
        self.assertEqual((first.mark_handle, first.section_mm, first.header_handle, first.title_handle),
                         (cells["L3b"][0], (250, 400), header["mark"], made["title"]))
        self.assertEqual(dict(first.cells), {
            "section": ("250x400", cells["L3b"][1]), "top": ("2%%13918", cells["L3b"][2]),
            "bottom": ("3%%13920", cells["L3b"][3]), "stirrup": ("%%1328@150(2)", cells["L3b"][4]),
        })
        self.assertEqual(found["KL12"].cells["stirrup"], ("φ10@100(2)", cells["KL12"][4]))


if __name__ == "__main__":
    unittest.main()
