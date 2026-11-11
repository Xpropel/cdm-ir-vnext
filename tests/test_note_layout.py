"""WP1-3 D1/D2: drawing notes read as written (``note_layout``) and the specialist passes that read them."""

from __future__ import annotations

import itertools
import unittest

from cdm_ir.disciplines.structure.extractors.concrete_durability import extract_concrete_durability_facts
from cdm_ir.disciplines.structure.extractors.detail_opening import extract_detail_opening_facts
from cdm_ir.disciplines.structure.extractors.general_rules import (
    FACE_QUALIFIER_REASON,
    GENERAL_NOTE_PROPERTY,
    comma_part_bounds,
    extract_general_rules,
)
from cdm_ir.disciplines.structure.extractors.note_layout import (
    degree_restored,
    item_number,
    layout_records,
    note_sheet,
    sentence_spans,
    text_table_payload,
)
from cdm_ir.disciplines.structure.extractors.readers.entities import build_sheet
from cdm_ir.spatial.table_extractor import notes_page_tables

P8_CELL = "%%P0.0以下P8仅用于电梯基坑处"


class Draw:
    """A sheet drawn in paper millimetres (A0 frame, title block on the right)."""

    def __init__(self, drawing_id: str, formal_number: str, sheet_title: str) -> None:
        self.drawing_id, self.formal_number, self.sheet_title = drawing_id, formal_number, sheet_title
        self.rows: list[dict] = []
        self._next = 0x100
        self.rect(0, 0, 1189, 841, "PUB_TITLE")
        self.rect(25, 10, 1179, 831, "PUB_TITLE")
        for y0, y1 in ((10, 226), (231, 731), (731, 831)):
            self.rect(1101, y0, 1179, y1, "图框")
        self.text(sheet_title, 1110, 100, 5, "图框")

    def _add(self, dxf: str, kind: str, layer: str, bbox, **extra) -> str:
        handle = f"{self._next:X}"
        self._next += 1
        row = {"handle": handle, "occurrence_id": f"occurrence:1F/{handle}", "dxf": dxf, "graphic_kind": kind,
               "layer_name": layer, "bbox": [float(v) for v in bbox], "nested": False}
        row.update(extra)
        self.rows.append(row)
        return handle

    def line(self, x0: float, y0: float, x1: float, y1: float, layer: str = "0") -> str:
        return self._add("LINE", "segment", layer, (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)),
                         geometry={"start": [x0, y0], "end": [x1, y1]})

    def rect(self, x0: float, y0: float, x1: float, y1: float, layer: str = "0") -> str:
        points = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
        geometry = {"points": [list(p) for p in points], "closed": True, "bulges": [0.0] * 4}
        return self._add("LWPOLYLINE", "polyline", layer, (x0, y0, x1, y1), geometry=geometry)

    def text(self, value: str, x: float, y: float, height: float, layer: str = "0") -> str:
        label = {"text": value, "origin": [x, y], "horiz": 0, "vert": 0, "rotation": 0.0, "height": height}
        box = (x, y, x + height * len(value), y + height)
        return self._add("TEXT", "text", layer, box, text={"content": value, "height": height},
                         draw_ops=[{"op": "label", "label": label}])

    def index(self) -> dict:
        return {"frame_bbox": [0.0, 0.0, 1189.0, 841.0], "artifact_fingerprint": f"fixture-{self.drawing_id}"}


class FakePort:
    """Serves drawn sheets as a sheet port."""

    _tokens = itertools.count(1)

    def __init__(self, draws: list[Draw]) -> None:
        self.draws = {draw.drawing_id: draw for draw in draws}
        self.token = next(self._tokens)

    def drawing_ids(self) -> list[str]:
        return list(self.draws)

    def resolve_drawing_id(self, drawing_id: str) -> str | None:
        return drawing_id if drawing_id in self.draws else None

    def cache_token(self, drawing_id: str):
        # Sheet caches are process-wide: a token another test module's port can also give would read its sheet.
        return ("test-note-layout-port", self.token, drawing_id) if drawing_id in self.draws else None

    def drawing_info(self, drawing_id: str) -> dict:
        draw = self.draws[drawing_id]
        return {"number": draw.formal_number, "title": draw.sheet_title}

    def sheet_index(self, drawing_id: str) -> dict:
        return self.draws[drawing_id].index()

    def iter_entity_rows(self, drawing_id: str):
        return iter(self.draws[drawing_id].rows)

    def sheet_context(self, drawing_id: str) -> dict:
        return {}


def notes_page() -> tuple[Draw, dict[str, str]]:
    """A general-notes page: a ruled strength table under its caption, and numbered notes below it."""

    made: dict[str, str] = {}
    page = Draw("N0001", "01/09", "结构设计总说明")
    page.text("结构设计总说明", 300, 790, 8)
    page.rect(298, 786, 420, 786.5, "图名底线")
    made["section"] = page.text("(一)主要结构材料", 60, 762, 3.5)
    made["caption"] = page.text("1.混凝土强度等级", 64, 755, 3.5)
    xs = (64.0, 124.0, 174.0, 254.0)
    ys = (745.0, 733.0, 721.0, 709.0)
    for y in ys:
        page.line(xs[0], y, xs[-1], y)
    for x in xs:
        page.line(x, ys[-1], x, ys[0])
    cells = [["构件部位", "强度等级", "抗渗等级"], ["垫层", "C15", P8_CELL], ["基础", "C35", None]]
    for r, row in enumerate(cells):
        for c, value in enumerate(row):
            if value is not None:
                made[f"r{r}c{c}"] = page.text(value, xs[c] + 2, ys[r + 1] + 4, 3.5)
    page.line(xs[2], ys[3], xs[3], ys[2])
    made["wrap1"] = page.text("2.未注明的现浇板厚均为120mm,板顶标高同结构标高,详见施工", 64, 693, 3.5)
    made["wrap2"] = page.text("总说明.", 64, 686, 3.5)
    made["degree"] = page.text("3.冬季施工时混凝土入模温度不应低于5\x8c0\x8dC.", 64, 679, 3.5)
    made["room"] = page.text("4.如有变电所及配电间,其防水等级为一级.", 64, 672, 3.5)
    made["grade"] = page.text("5.本工程混凝土强度等级为C30.", 64, 665, 3.5)
    made["digits1"] = page.text("6.未注明者,板厚均为1", 64, 658, 3.5)
    made["digits2"] = page.text("20mm,楼梯板除外.", 64, 651, 3.5)
    return page, made


def annotation_records(draw: Draw) -> list[dict]:
    """The document layer's annotation records of ``draw`` (raw text kept as written)."""

    sheet_ref = f"sheet-{draw.drawing_id}"
    records = []
    for row in draw.rows:
        if row["graphic_kind"] != "text":
            continue
        handle, raw = row["handle"], row["text"]["content"]
        records.append({
            "source_kind": "annotation",
            "annotation_id": f"annotation:{handle}",
            "handle": handle,
            "raw_text": raw,
            "text": raw,
            "sheet_ref": sheet_ref,
            "drawing_number": draw.formal_number,
            "source_refs": [f"cad-handle:{handle}"],
            "bbox": list(row["bbox"]),
            "locator": {"annotation_id": f"annotation:{handle}", "sheet_ref": sheet_ref},
        })
    return records


FIELD_TABLE = {
    "table_id": "field-table:1",
    "drawing_number": "01/09",
    "sheet_ref": "sheet-N0001",
    "cells": [
        {"row": 0, "col": 0, "raw_text": "构件", "source_refs": ["field:1"]},
        {"row": 0, "col": 1, "raw_text": "混凝土强度等级", "source_refs": ["field:2"]},
        {"row": 1, "col": 0, "raw_text": "柱", "source_refs": ["field:3"]},
        {"row": 1, "col": 1, "raw_text": "C40", "source_refs": ["field:4"]},
    ],
    "source_refs": ["field:1", "field:2", "field:3", "field:4"],
}


def cell_record(text: str, *, caption: str, row_headers=(), column_headers=(), row_labels=()) -> dict:
    """A notes-page table cell record as ``layout_records`` writes it."""

    path = "/".join([*row_headers, *(f"{header}:{label}" if header else label for header, label in row_labels)])
    column = "/".join(column_headers)
    context = " | ".join(part for part in (caption, path, f"{column}: {text}" if column else text) if part)
    return {
        "source_kind": "table_cell",
        "raw_text": text,
        "text": text,
        "handle": "C1",
        "handles": ["C1"],
        "source_refs": ["cad-handle:C1"],
        "drawing_number": "01/09",
        "locator": {"table_id": "text-table:N0001:C0", "table_row": 1, "table_col": 1},
        "table_context": {
            "table_id": "text-table:N0001:C0",
            "caption": caption,
            "row_headers": list(row_headers),
            "column_headers": list(column_headers),
            "row_labels": [list(pair) for pair in row_labels],
            "context": context,
        },
    }


class TextHelperTests(unittest.TestCase):
    def test_degree_sign_restored_only_in_its_drawn_form(self) -> None:
        self.assertEqual(degree_restored("不应低于5\x8c0\x8dC."), "不应低于5℃.")
        self.assertEqual(degree_restored("25%%1400%%141C以下"), "25℃以下")
        self.assertEqual(degree_restored("100%%1400%%141F"), "100℉")
        for raw in ("250C", "C30", "5\x8c0\x8dCM", "A\x8c0\x8dC", "25%%1400C"):
            with self.subTest(raw=raw):
                self.assertIsNone(degree_restored(raw))

    def test_sentence_spans(self) -> None:
        def sentences(text: str) -> list[str]:
            return [text[start:end] for start, end in sentence_spans(text)]

        self.assertEqual(sentences("2. 底板保护层厚度为50mm.另加钢筋网."), ["2. 底板保护层厚度为50mm.", "另加钢筋网."])
        self.assertEqual(sentences("1).纵向受拉钢筋的基本锚固长度按下表采用."), ["1).纵向受拉钢筋的基本锚固长度按下表采用."])
        self.assertEqual(sentences("a.厚度不小于0.5mm,间距1.2m."), ["a.厚度不小于0.5mm,间距1.2m."])
        self.assertEqual(sentences("按16G101-1.P58执行.其余同上"), ["按16G101-1.P58执行.", "其余同上"])
        self.assertEqual(sentences("注:1.本工程。其余"), ["注:1.本工程。", "其余"])

    def test_item_number(self) -> None:
        cases = {"1).纵向": "1)", "(5)砂率": "(5)", "注:1.本工程": "1.", "a.混凝土": "a.", "12.大体积": "12."}
        for text, number in cases.items():
            with self.subTest(text=text):
                self.assertEqual(item_number(text), number)
        for text in ("1.5m厚", "本工程", "(一)主要结构材料"):
            with self.subTest(text=text):
                self.assertIsNone(item_number(text))


class NotesPageTests(unittest.TestCase):
    """The synthetic notes page through ``layout_records`` and the passes reading it."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.page, cls.made = notes_page()
        cls.port = FakePort([cls.page])
        cls.records = [*annotation_records(cls.page), FIELD_TABLE]
        cls.out, cls.stats = layout_records(cls.records, cls.port)

    def holding(self, key: str) -> list[dict]:
        handle = self.made[key]
        return [row for row in self.out if handle in (row.get("handles") or [row.get("handle")])]

    def one(self, key: str) -> dict:
        found = self.holding(key)
        self.assertEqual(len(found), 1, found)
        return found[0]

    def test_sheet_is_read_as_a_notes_page(self) -> None:
        note = note_sheet(self.port, "N0001")
        self.assertIsNotNone(note)
        self.assertTrue(note.notes_page)
        self.assertEqual(len(note.tables), 1)
        grid = note.tables[0]
        self.assertEqual((grid.n_rows, grid.n_cols), (3, 3))

    def test_table_cells_with_headers_as_context(self) -> None:
        c15 = self.one("r1c1")
        self.assertEqual(c15["source_kind"], "table_cell")
        self.assertEqual(c15["raw_text"], "C15")
        context = c15["table_context"]
        self.assertEqual(context["caption"], "1.混凝土强度等级")
        self.assertEqual(context["row_headers"], ["垫层"])
        self.assertEqual(context["column_headers"], ["强度等级"])
        self.assertEqual(context["context"], "1.混凝土强度等级 | 垫层 | 强度等级: C15")
        self.assertEqual((c15["locator"]["table_row"], c15["locator"]["table_col"]), (1, 1))
        headers = [self.made["r1c0"], self.made["r0c1"]]
        self.assertEqual(c15["handles"], [self.made["r1c1"]])
        self.assertEqual(c15["locator"]["context_handles"], headers)
        self.assertEqual(c15["source_refs"], [f"cad-handle:{handle}" for handle in (self.made["r1c1"], *headers)])
        p8 = self.one("r1c2")
        self.assertEqual(p8["raw_text"], P8_CELL)
        self.assertEqual(p8["locator"]["table_row"], 1)
        self.assertEqual(self.one("r2c1")["table_context"]["row_headers"], ["基础"])

    def test_header_texts_are_context_only(self) -> None:
        for key in ("r0c0", "r0c1", "r0c2", "r1c0", "r2c0"):
            with self.subTest(key=key):
                self.assertEqual(self.holding(key), [])
        self.assertEqual(self.stats["table_cell_records"], 3)

    def test_slash_cell_is_not_applicable(self) -> None:
        payload = text_table_payload(note_sheet(self.port, "N0001"))
        self.assertEqual(len(payload), 1)
        cells = {(cell["row"], cell["col"]): cell for cell in payload[0]["cells"]}
        self.assertTrue(cells[(2, 2)]["not_applicable"])
        self.assertEqual(cells[(2, 2)]["role"], "body")
        self.assertEqual(cells[(0, 1)]["role"], "header")
        self.assertEqual(cells[(1, 0)]["role"], "row_header")
        self.assertEqual(payload[0]["caption"]["text"], "1.混凝土强度等级")

    def test_wrapped_note_is_one_clause(self) -> None:
        joined = self.one("wrap1")
        self.assertEqual(joined["source_kind"], "joined_annotation")
        self.assertEqual(joined["handles"], [self.made["wrap1"], self.made["wrap2"]])
        self.assertEqual(joined["raw_text"], "2.未注明的现浇板厚均为120mm,板顶标高同结构标高,详见施工总说明.")
        self.assertEqual(joined["note_paragraph"]["item"], "2")

    def test_digits_across_a_wrap_stay_apart(self) -> None:
        first, second = self.one("digits1"), self.one("digits2")
        self.assertIsNot(first, second)
        self.assertEqual(first["raw_text"], "6.未注明者,板厚均为1")
        self.assertEqual(second["raw_text"], "20mm,楼梯板除外.")
        self.assertEqual(self.stats["join_uncertain"], 1)

    def test_degree_sign_restored_and_flagged(self) -> None:
        row = self.one("degree")
        self.assertEqual(row["raw_text"], "3.冬季施工时混凝土入模温度不应低于5℃.")
        self.assertEqual(row["layout_flags"], ["degree_sign_restored"])
        self.assertEqual(row["note_paragraph"]["item"], "3")

    def test_untouched_records_keep_their_position(self) -> None:
        positions = {record["handle"]: index for index, record in enumerate(self.records) if record.get("handle")}
        for key in ("section", "room", "grade"):
            with self.subTest(key=key):
                self.assertEqual(self.one(key)["source_index"], positions[self.made[key]])
        self.assertEqual(self.out[-1]["table_id"], "field-table:1")
        self.assertEqual(self.out[-1]["source_index"], len(self.records) - 1)

    def test_rule_ids_of_untouched_records_are_stable(self) -> None:
        def ids(records) -> dict[str, str]:
            rules = extract_general_rules(records)["rules"]
            return {rule["raw_text"]: rule["candidate_id"] for rule in rules if rule["raw_text"] in wanted}

        wanted = {"5.本工程混凝土强度等级为C30.", "构件:柱 | 混凝土强度等级:C40"}
        before, after = ids(self.records), ids(self.out)
        self.assertEqual(set(before), wanted)
        self.assertEqual(after, before)

    def test_general_rules_skip_table_cells(self) -> None:
        rules = extract_general_rules(self.out)["rules"]
        self.assertFalse([rule for rule in rules if rule["source"].get("handle") in (self.made["r1c1"], self.made["r2c1"])])

    def test_numbered_note_without_a_family_is_a_general_note(self) -> None:
        self.assertFalse([
            rule for rule in extract_general_rules(self.out)["rules"] if rule["property"] == GENERAL_NOTE_PROPERTY
        ])
        notes = [
            rule for rule in extract_general_rules(self.out, general_notes=True)["rules"]
            if rule["property"] == GENERAL_NOTE_PROPERTY
        ]
        room = [rule for rule in notes if "变电所" in rule["raw_text"]]
        self.assertEqual(len(room), 1)
        self.assertIsNone(room[0]["value"])
        self.assertIn("note_property_not_recognised", room[0]["unresolved"])
        self.assertIn("value:not_extracted", room[0]["unresolved"])
        self.assertEqual(room[0]["source"]["handle"], self.made["room"])
        self.assertFalse([rule for rule in notes if "主要结构材料" in rule["raw_text"]])
        self.assertFalse([rule for rule in notes if "C30" in rule["raw_text"]])

    def test_strength_table_candidates(self) -> None:
        facts = [
            item for item in extract_concrete_durability_facts(self.out)
            if item["source"]["locator"].get("table_id")
        ]
        found = {
            (item["property"], item["value"]["normalized"]): item for item in facts
        }
        self.assertEqual(
            set(found),
            {("concrete_strength_grade", "C15"), ("concrete_strength_grade", "C35"), ("impermeability_grade", "P8")},
        )
        c15 = found[("concrete_strength_grade", "C15")]
        self.assertEqual((c15["subject"]["object_class"], c15["subject"]["object_mark"]), ("structural_member", "垫层"))
        self.assertIn("subject.object_class:row_header_member_not_recognised", c15["unresolved"])
        self.assertEqual(c15["raw_text"], "1.混凝土强度等级 | 垫层 | 强度等级: C15")
        span = c15["source"]["locator"]["span"]
        self.assertEqual(c15["raw_text"][span[0]:span[1]], "C15")
        c35 = found[("concrete_strength_grade", "C35")]
        self.assertEqual(c35["subject"]["object_class"], "foundation")
        self.assertEqual(c35["unresolved"], [])
        p8 = found[("impermeability_grade", "P8")]
        self.assertEqual(p8["subject"]["object_class"], "elevator_pit")
        self.assertEqual(p8["operator"], "only")
        self.assertEqual(p8["source"]["locator"]["table_row"], 1)

    def test_notes_page_tables_for_the_table_extractor(self) -> None:
        row = {"drawing_number": "N0001", "status": "skipped_title", "reason": "title_sheet"}
        self.assertEqual(notes_page_tables(row, None), row)
        read = notes_page_tables(row, self.port)
        self.assertEqual(read["status"], "ok")
        self.assertEqual(read["lattice_skipped"], "title_sheet")
        self.assertNotIn("reason", read)
        self.assertEqual(read["text_table_count"], 1)
        table = read["text_tables"][0]
        self.assertEqual((table["row_count"], table["col_count"]), (3, 3))
        self.assertEqual(table["header_rows"], [0])
        missing = {"drawing_number": "X9999", "status": "skipped_title", "reason": "title_sheet"}
        self.assertEqual(notes_page_tables(missing, self.port), missing)


class TableCellCandidateTests(unittest.TestCase):
    """The concrete-durability table pass over cell records."""

    def facts(self, record: dict) -> list[dict]:
        return extract_concrete_durability_facts([record])

    def test_header_grades_are_never_values(self) -> None:
        anchorage = cell_record(
            "40d", caption="1).纵向受拉钢筋的基本锚固长度Lab按下表采用.",
            row_headers=["HRB400"], column_headers=["混凝土强度等级/C25"],
        )
        self.assertEqual(self.facts(anchorage), [])
        strength = cell_record("40d", caption="1.混凝土强度等级", row_headers=["梁"], column_headers=["C30"])
        self.assertEqual(self.facts(strength), [])

    def test_cad_escapes_are_not_grades(self) -> None:
        record = cell_record(P8_CELL, caption="1.混凝土强度等级", row_headers=["垫层"], column_headers=["抗渗等级"])
        values = [item["value"]["normalized"] for item in self.facts(record)]
        self.assertEqual(values, ["P8"])
        diameter = cell_record("%%C12@200", caption="1.混凝土强度等级", row_headers=["梁"], column_headers=["强度等级"])
        self.assertEqual(self.facts(diameter), [])

    def test_masonry_tables_are_not_concrete(self) -> None:
        record = cell_record("C20", caption="砌体材料", row_headers=["±0.000以下"], column_headers=["砌块强度等级"])
        self.assertEqual(self.facts(record), [])

    def test_cover_per_row(self) -> None:
        caption = "3.地下室结构构件净保护层厚度(与结构设计总说明保护层厚度含义统一)"
        members = self.facts(cell_record("25", caption=caption, row_headers=["梁,柱"]))
        self.assertEqual(len(members), 1)
        self.assertEqual(members[0]["property"], "nominal_concrete_cover")
        self.assertEqual(members[0]["value"]["normalized"], 25)
        self.assertEqual(members[0]["unit"], "mm")
        self.assertEqual(members[0]["subject"]["object_class"], "member_group")
        self.assertEqual([item["object_class"] for item in members[0]["subject"]["members"]], ["beam", "column"])
        self.assertEqual(members[0]["unresolved"], [])
        mixed = self.facts(cell_record("20", caption=caption, row_headers=["基础外墙,地下室底板,顶板"]))
        self.assertEqual(mixed[0]["subject"]["object_class"], "structural_member")
        self.assertEqual(mixed[0]["subject"]["object_mark"], "基础外墙,地下室底板,顶板")
        self.assertIn("subject.object_class:row_header_member_not_recognised", mixed[0]["unresolved"])
        self.assertEqual(self.facts(cell_record("150", caption=caption, row_headers=["梁,柱"])), [])
        self.assertEqual(self.facts(cell_record("25", caption="锚固长度", row_headers=["梁,柱"])), [])

    def test_a_face_in_the_headers_holds_the_value_for_review(self) -> None:
        caption = "3.地下室结构构件净保护层厚度(与结构设计总说明保护层厚度含义统一)"
        for record in (
            cell_record("50", caption=caption, row_headers=["地下室外墙迎土面壁迎水面"]),
            cell_record("40", caption=caption, row_headers=["基础迎土面"]),
            cell_record("25", caption=caption, row_headers=["地下室外墙"], column_headers=["内侧"]),
            cell_record("C35", caption="1.混凝土强度等级", row_headers=["水池池壁迎水面"]),
        ):
            with self.subTest(record["table_context"]["context"]):
                facts = self.facts(record)
                self.assertEqual(len(facts), 1)
                self.assertIn(FACE_QUALIFIER_REASON, facts[0]["unresolved"])
        wall = self.facts(cell_record("50", caption=caption, row_headers=["地下室外墙迎土面壁迎水面"]))[0]
        self.assertEqual(wall["subject"]["object_class"], "basement_wall")
        self.assertEqual(self.facts(cell_record("50", caption=caption, row_headers=["地下室外墙"]))[0]["unresolved"], [])

    def test_several_grades_in_a_cell_without_their_members(self) -> None:
        for cell in ("C30/C35", "C30 C35", "C30(C25)", "C25~C30", "梁C30/C35"):
            with self.subTest(cell):
                record = cell_record(cell, caption="1.混凝土强度等级", row_headers=["梁"], column_headers=["强度等级"])
                facts = self.facts(record)
                self.assertEqual(len(facts), 2)
                for item in facts:
                    self.assertIn("multiple_values_require_subject_alignment", item["unresolved"])
        single = self.facts(cell_record("C30", caption="1.混凝土强度等级", row_headers=["梁"], column_headers=["强度等级"]))
        self.assertEqual(single[0]["unresolved"], [])
        mixed = self.facts(cell_record("C30 P6", caption="1.混凝土强度等级/抗渗等级", row_headers=["梁"]))
        self.assertEqual({item["property"]: item["unresolved"] for item in mixed},
                         {"concrete_strength_grade": [], "impermeability_grade": []})

    def test_cover_row_environment(self) -> None:
        record = cell_record(
            "35", caption="混凝土耐久性的基本要求(设计使用年限50年)", row_headers=["梁、柱、杆等条形构件"],
            column_headers=["保护层厚度c(mm)"], row_labels=[["环境作用等级", "二 b"]],
        )
        facts = self.facts(record)
        self.assertEqual(len(facts), 1)
        self.assertEqual(facts[0]["scope"]["environment"], "IIb")
        self.assertIn("subject.object_class:row_header_member_not_recognised", facts[0]["unresolved"])

    def test_members_named_in_the_cell_come_first(self) -> None:
        record = cell_record(
            "柱、剪力墙C40,梁板C35", caption="1.混凝土强度等级",
            row_headers=["上部结构", "基础顶面至标高7.750以下(含标高7.750)"], column_headers=["强度等级", "砼结构体系"],
        )
        facts = self.facts(record)
        found = {item["value"]["normalized"]: item["subject"] for item in facts}
        self.assertEqual(set(found), {"C40", "C35"})
        self.assertEqual({item["object_class"] for item in found["C40"]["members"]}, {"column", "shear_wall"})
        self.assertEqual(found["C35"]["object_class"], "beam_and_slab")
        self.assertEqual([item["unresolved"] for item in facts], [[], []])


def note_record(text: str, *, joined: bool) -> dict:
    """A note sentence as ``layout_records`` writes it, read over two drawn texts when ``joined``."""

    handles = ["J1", "J2"] if joined else ["J1"]
    return {
        "source_kind": "joined_annotation" if joined else "annotation",
        "raw_text": text,
        "text": text,
        "handle": handles[0],
        "handles": handles,
        "source_refs": [f"cad-handle:{handle}" for handle in handles],
        "drawing_number": "01/09",
    }


UNCERTAIN = "joined_clause_association_uncertain"


class JoinedSentenceTests(unittest.TestCase):
    """A value in a sentence joined over lines keeps the sentence's members and operator only where its own
    comma-delimited part reads the same."""

    def rule(self, text: str, property_name: str, *, joined: bool) -> dict:
        found = [item for item in extract_general_rules([note_record(text, joined=joined)])["rules"]
                 if item["property"] == property_name]
        self.assertEqual(len(found), 1, found)
        return found[0]

    def test_cues_elsewhere_in_a_joined_sentence_leave_the_value_unresolved(self) -> None:
        text = "砂石垫层须分层夯实,级配石子粒径不得大于60,用平板式振动器压实,应尽快浇筑100厚C15素混凝土垫层."
        joined = self.rule(text, "material.concrete_strength_grade", joined=True)
        self.assertEqual((joined["operator"], joined["subject"]["object_class"]), ("max", "slab"))
        self.assertIn(UNCERTAIN, joined["unresolved"])
        self.assertNotIn(UNCERTAIN, self.rule(text, "material.concrete_strength_grade", joined=False)["unresolved"])

    def test_listed_members_and_bracketed_commas_are_one_part(self) -> None:
        listed = self.rule("顶板,梁混凝土抗渗等级P6,防水等级二级.", "material.concrete_impermeability_grade", joined=True)
        self.assertEqual(listed["subject"]["object_class"], "structural_members")
        self.assertEqual(listed["unresolved"], [])
        bracketed = self.rule(
            "4).轴心受拉及小偏心受拉构件(如拉杆,吊柱,吊板等)不得采用绑扎搭接接头.", "reinforcement.connection_method",
            joined=True,
        )
        self.assertEqual(bracketed["operator"], "prohibited")
        self.assertEqual(bracketed["unresolved"], [])

    def test_durability_operator_from_elsewhere_in_a_joined_sentence(self) -> None:
        text = "基础垫层采用C15混凝土,当超挖深度不大于300mm时回填至设计标高."

        def grade(joined: bool) -> dict:
            found = [item for item in extract_concrete_durability_facts([note_record(text, joined=joined)])
                     if item["property"] == "concrete_strength_grade"]
            self.assertEqual(len(found), 1, found)
            return found[0]

        self.assertIn(UNCERTAIN, grade(True)["unresolved"])
        self.assertNotIn(UNCERTAIN, grade(False)["unresolved"])

    def test_a_comparison_sign_is_not_a_bracket(self) -> None:
        clause = "3.当板厚h<150mm时,采用分离式配筋,梁混凝土强度等级为C35."
        start = clause.index("C35")
        left, right = comma_part_bounds(clause, start, start + 3)
        self.assertEqual(clause[left:right], "梁混凝土强度等级为C35.")
        self.assertIn(UNCERTAIN, self.rule(clause, "material.concrete_strength_grade", joined=True)["unresolved"])
        titled = "钢筋锚固按<<混凝土结构设计规范,GB50010>>执行,梁混凝土C35"
        start = titled.index("GB50010")
        self.assertEqual(comma_part_bounds(titled, start, start + 7), (0, titled.index(",梁")))

    def test_a_face_in_the_values_part_holds_it_for_review(self) -> None:
        inner = "底板顶面及外墙内侧非迎水面保护层厚度为25mm."
        self.assertIn(FACE_QUALIFIER_REASON, self.rule(inner, "durability.concrete_cover_thickness", joined=False)["unresolved"])
        covers = [item for item in extract_concrete_durability_facts([note_record(inner, joined=False)])
                  if item["property"] == "nominal_concrete_cover"]
        self.assertEqual([FACE_QUALIFIER_REASON in item["unresolved"] for item in covers], [True])
        sentence = "防水混凝土结构,迎水面钢筋保护层厚度不应小于 50mm."
        self.assertIn(FACE_QUALIFIER_REASON, self.rule(sentence, "durability.concrete_cover_thickness", joined=False)["unresolved"])
        self.assertNotIn(FACE_QUALIFIER_REASON, self.rule(sentence, "material.concrete_type", joined=False)["unresolved"])
        plain = "梁,柱保护层厚度为25mm."
        self.assertNotIn(FACE_QUALIFIER_REASON, self.rule(plain, "durability.concrete_cover_thickness", joined=False)["unresolved"])


class JoinedDetailReferenceTests(unittest.TestCase):
    """In a sentence joined over lines, a detail reference or opening takes its member from its own
    comma-delimited part; where that part or the sentence names several, the member is left for review."""

    def facts(self, text: str, property_name: str, *, joined: bool) -> list[dict]:
        found = [item for item in extract_detail_opening_facts([note_record(text, joined=joined)])
                 if item["property"] == property_name]
        return sorted(found, key=lambda item: item["source"]["locator"]["span"])

    def test_one_atlas_twice_for_two_members(self) -> None:
        text = ("非框架梁及各类梁的悬挑端纵向钢筋构造,箍筋,附加箍筋和吊筋构造等要求见图集22G101-1,"
                "框架柱纵向钢筋构造要求和箍筋加密要求等见图集22G101-1.")
        first, second = self.facts(text, "detail_reference", joined=True)
        self.assertIn(UNCERTAIN, first["unresolved"])
        self.assertEqual(second["subject"]["object_class"], "column")
        self.assertEqual(second["unresolved"], [])
        self.assertEqual({item["value"]["normalized"]["target"] for item in (first, second)}, {"22G101-1"})
        single = self.facts(text, "detail_reference", joined=False)
        self.assertEqual([item["unresolved"] for item in single], [[], []])

    def test_a_part_naming_several_members(self) -> None:
        text = "4.填充墙和内隔墙墙长大于5m时,墙顶与梁,或板,设拉结钢筋,填充墙和内隔墙与现浇梁或板垂直拉接做法参见12G014-1."
        (reference,) = self.facts(text, "detail_reference", joined=True)
        self.assertIn(UNCERTAIN, reference["unresolved"])

    def test_opening_class_from_its_own_part(self) -> None:
        wall = "应留在高出底板表面不小于500mm的墙体上,墙体有预留孔洞时,施工缝距孔洞边缘不应小于300mm."
        (opening,) = self.facts(wall, "opening_presence", joined=True)
        self.assertEqual(opening["subject"]["object_class"], "wall_opening")
        self.assertNotIn(UNCERTAIN, opening["unresolved"])
        listed = "特别是墙,板上预留洞及预埋件应与有关专业图纸核对无误后方可施工."
        (opening,) = self.facts(listed, "opening_presence", joined=True)
        self.assertIn(UNCERTAIN, opening["unresolved"])


if __name__ == "__main__":
    unittest.main()
