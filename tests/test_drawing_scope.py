from __future__ import annotations

import unittest

from cdm_ir.capabilities.column_slab_tools import clear_column_slab_memo
from cdm_ir.capabilities.drawing_scope import (
    DRAWING_IDS_MAX,
    DrawingScopeError,
    drawing_ids_schema_message,
    per_drawing,
    resolve_drawing_scope,
)
from cdm_ir.capabilities.envelope import empty_refs, host_rendered_bytes, wrap_empty, wrap_ok, wrap_truncated
from cdm_ir.capabilities.paging import INLINE_BUDGET
from cdm_ir.review.evidence_boxes import DrawingInfo, formal_number_key
from cdm_ir.disciplines.structure.extractors.readers import clear_sheet_cache
from tests.test_column_slab_tools import Harness, synthetic_project

ID = "extract.pingfa_beam_mark"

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


class SharedPageTests(unittest.TestCase):
    """Several drawings on one page of a one-drawing extractor: a part of the items and bytes each."""

    ROWS = {"CP1": (60, 40), "CP2": (5, 40), "NT1": (12, 2400)}

    def setUp(self) -> None:
        self.calls: list[dict] = []

        def executor(parameters, _context):
            self.calls.append(dict(parameters))
            count, width = self.ROWS[parameters["drawing_id"]]
            page, limit = parameters.get("page", 1), parameters["limit"]
            start = (page - 1) * limit
            items = [
                {"fact_ref": f"ground:{parameters['drawing_id']}:{index}", "mark": f"KL{index}", "text": "梁" * width}
                for index in range(start, min(start + limit, count))
            ]
            refs = {**empty_refs(), "facts": [item["fact_ref"] for item in items]}
            data = {"items": items, "count": count}
            if not items:
                return wrap_empty(ID, "无", data, total=count, refs=refs)
            more = start + limit < count
            cursor = {"page": page, "limit": limit, "next": page + 1 if more else None}
            if more:
                return wrap_truncated(ID, "一页", data, counts={"total": count, "returned": len(items)}, refs=refs, page=cursor)
            return wrap_ok(ID, "全部", data, counts={"total": count, "returned": len(items)}, refs=refs, page=cursor)

        self.tool = per_drawing(ID, executor, lambda: CATALOG)

    def test_each_drawing_reads_its_part_with_its_own_cursor(self) -> None:
        envelope = self.tool({"drawing_ids": ["CP1", "CP2"], "page": 2}, None)
        self.assertEqual([(call["drawing_id"], call["limit"], call["page"]) for call in self.calls], [("CP1", 20, 2), ("CP2", 20, 2)])
        first, second = envelope["data"]["groups"]
        self.assertEqual((first["returned"], second["status"]), (20, "empty"))
        self.assertEqual(first["more"], '还有下一页：drawing_ids=["CP1"]，page=3，limit=20')
        self.assertNotIn("more", second)
        self.assertEqual(envelope["status"], "truncated")
        self.assertTrue(any(text.startswith("drawing_more_pages：01/07 还有下一页") for text in envelope["warnings"]))

    def test_a_drawing_over_its_part_of_the_bytes_keeps_what_fits_and_says_how_to_read_it_whole(self) -> None:
        envelope = self.tool({"drawing_ids": ["CP1", "NT1"]}, None)
        self.assertLessEqual(host_rendered_bytes(envelope), INLINE_BUDGET)
        first, notes = envelope["data"]["groups"]
        self.assertEqual(first["returned"], 20)
        self.assertLess(notes["shown"], 12)
        self.assertGreater(notes["shown"], 0)
        self.assertEqual(notes["returned"], notes["shown"])
        self.assertIn(f"本页 12 条按字节预算只列出前 {notes['shown']} 条", notes["more"])
        self.assertIn('单独调用：drawing_ids=["NT1"]，page=1，limit=20', notes["more"])
        cited = {item["fact_ref"] for item in envelope["data"]["items"]}
        self.assertEqual(set(envelope["refs"]["facts"]), cited)
        self.assertTrue(any(text.startswith("drawing_page_cut：07/07 ") for text in envelope["warnings"]))
        self.assertEqual(envelope["status"], "truncated")

    def test_each_drawing_keeps_its_next_hints_and_is_named_once(self) -> None:
        numbers = {"CP1": "01/07", "CP2": "02/07"}

        def executor(parameters, _context):
            drawing = parameters["drawing_id"]
            ref = f"ground:{drawing}:0"
            hint = {"tool": "extract.column_extractor", "why": "核对同图柱", "args": {"drawing_ids": [numbers[drawing]]}}
            summary = f"{numbers[drawing]} 柱 1 条" if drawing == "CP1" else "柱 1 条"
            return wrap_ok(ID, summary, {"items": [{"fact_ref": ref}]}, counts={"total": 1, "returned": 1},
                           refs={**empty_refs(), "facts": [ref]}, next_hints=[hint])

        envelope = per_drawing(ID, executor, lambda: CATALOG)({"drawing_ids": ["CP1", "CP2"]}, None)
        first, second = envelope["data"]["groups"]
        self.assertEqual(first["next_hints"][0]["args"], {"drawing_ids": ["01/07"]})
        self.assertEqual(second["next_hints"][0]["args"], {"drawing_ids": ["02/07"]})
        self.assertEqual([hint["args"] for hint in envelope["next_hints"]], [{"drawing_ids": ["01/07"]}, {"drawing_ids": ["02/07"]}])
        self.assertEqual(envelope["summary"], "2 张图分组返回：01/07 柱 1 条；02/07 柱 1 条")


if __name__ == "__main__":
    unittest.main()
