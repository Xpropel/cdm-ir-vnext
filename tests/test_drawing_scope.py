from __future__ import annotations

import unittest

from cdm_ir.capabilities.column_slab_tools import clear_column_slab_memo
from cdm_ir.capabilities.drawing_scope import (
    DRAWING_IDS_MAX,
    DrawingScopeError,
    drawing_ids_schema_message,
    resolve_drawing_scope,
)
from cdm_ir.review.evidence_boxes import DrawingInfo, formal_number_key
from cdm_ir.disciplines.structure.extractors.readers import clear_sheet_cache
from tests.test_column_slab_tools import Harness, synthetic_project

CATALOG = {
    drawing: DrawingInfo(drawing, title, number, (number, formal_number_key(number)))
    for drawing, title, number in (("CP1", "柱平面图一", "01/07"), ("CP2", "柱平面图二", "02/07"), ("NT1", "结构设计总说明", "07/07"))
}


class ResolveTests(unittest.TestCase):
    def test_title_block_number_and_id_name_the_same_drawing(self) -> None:
        scope = resolve_drawing_scope(["1/07", "drawing:cp2", "CP1"], CATALOG)
        self.assertEqual(scope.ids, ("CP1", "CP2"))
        self.assertEqual(scope.labels(), "01/07、02/07")

    def test_missing_empty_and_too_many_are_refused_in_chinese(self) -> None:
        for raw in (None, []):
            with self.assertRaises(DrawingScopeError) as caught:
                resolve_drawing_scope(raw, CATALOG)
            self.assertEqual(caught.exception.reason, "drawing_ids_missing")
            self.assertIn("ui.catalog.sheets", str(caught.exception))
        with self.assertRaises(DrawingScopeError) as caught:
            resolve_drawing_scope([f"D{index}" for index in range(DRAWING_IDS_MAX + 1)], CATALOG)
        self.assertEqual(caught.exception.reason, "drawing_ids_too_many")
        self.assertIn("每次最多 5 张图，请分批调用", str(caught.exception))

    def test_unknown_drawing_lists_the_catalog(self) -> None:
        with self.assertRaises(DrawingScopeError) as caught:
            resolve_drawing_scope(["99/07"], CATALOG)
        self.assertEqual(caught.exception.reason, "unknown_drawing")
        self.assertIn("不认识图号「99/07」", str(caught.exception))
        self.assertIn("CP1=01/07", str(caught.exception))

    def test_schema_errors_become_the_same_messages(self) -> None:
        self.assertIn("缺少 drawing_ids", drawing_ids_schema_message("'drawing_ids' is a required property"))
        self.assertIn("分批调用", drawing_ids_schema_message("['a', 'b', 'c', 'd', 'e', 'f'] is too long (drawing_ids)"))
        self.assertIsNone(drawing_ids_schema_message("Additional properties are not allowed ('drawing_ids' was unexpected)"))


class ExtractorScopeTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_column_slab_memo()
        clear_sheet_cache()
        self.port, _made = synthetic_project()
        self.h = Harness(self.port)
        self.addCleanup(self.h.close)

    def test_missing_and_too_many_drawings_are_errors(self) -> None:
        missing = self.h.column({}, self.h.context("extract.column_extractor"))
        self.assertEqual(missing["status"], "error")
        self.assertIn("缺少 drawing_ids", missing["summary"])
        many = self.h.columns(drawing_ids=["CP1", "CP2", "CS1", "SP1", "FD1", "FD2"])
        self.assertEqual(many["status"], "error")
        self.assertIn("每次最多 5 张图，请分批调用", many["summary"])

    def test_unknown_drawing_is_an_error(self) -> None:
        envelope = self.h.slabs(drawing_ids=["ZZ9"])
        self.assertEqual(envelope["status"], "error")
        self.assertIn("ZZ9", envelope["summary"])

    def test_title_block_number_reads_only_that_drawing(self) -> None:
        envelope = self.h.columns(drawing_ids=["01/07"])
        self.assertIn(envelope["status"], ("ok", "truncated"))
        self.assertEqual({item["drawing"] for item in envelope["data"]["items"]}, {"01/07"})

    def test_several_drawings_come_back_grouped(self) -> None:
        envelope = self.h.columns(drawing_ids=["CP1", "CP2"])
        groups = envelope["data"]["groups"]
        self.assertEqual([group["drawing_id"] for group in groups], ["CP1", "CP2"])
        self.assertIn("分组返回", envelope["summary"])
        self.assertEqual({item["drawing"] for item in envelope["data"]["items"]}, {"01/07", "02/07"})


if __name__ == "__main__":
    unittest.main()
