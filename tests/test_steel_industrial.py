from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from cdm_ir.disciplines.structure.extractors.contracts import separate_colliding_candidate_ids
from cdm_ir.disciplines.structure.extractors.specialist_projection import run_project_specialist_projection
from cdm_ir.disciplines.structure.extractors.steel_industrial import extract_steel_industrial_candidates

EXTRACTOR_ID = "structure_steel_industrial_extractor"

# A recovered "table" that runs a whole sheet together (25D9A): its row reads header:cell pieces.
SHEET_ROW_CELLS = (
    (0, 0, "名称"),
    (0, 1, "按吊车梁高度"),
    (1, 0, "4. 钢吊车梁与混凝土柱的连接见图集20G520-1第28-29页"),
    (1, 1, "2. 该处KZ的纵筋见柱配筋表"),
)


def note(text: str) -> dict:
    return {
        "source_kind": "annotation",
        "raw_text": text,
        "text": text,
        "handle": "N1",
        "source_refs": ["cad-handle:N1"],
        "drawing_number": "06/33",
    }


def sheet_row_table() -> dict:
    return {
        "table_id": "table:25D9A",
        "drawing_number": "25D9A",
        "source_refs": ["table:25D9A"],
        "cells": [
            {"row": row, "col": col, "raw_text": text, "source_refs": [f"cell:{row}{col}"]}
            for row, col, text in SHEET_ROW_CELLS
        ],
    }


def read(property_name: str, *texts: str) -> list[tuple]:
    return [
        (item["subject"]["part"], item["value"], item["unresolved"])
        for item in extract_steel_industrial_candidates([note(text) for text in texts])
        if item["property"] == property_name
    ]


def read_candidates(text: str) -> list[dict]:
    return [item for item in extract_steel_industrial_candidates([note(text)]) if item["property"] == "plate_thickness"]


class PlateThicknessContextTests(unittest.TestCase):
    def test_cover_bedding_and_grout_thickness_are_not_plate_thickness(self):
        self.assertEqual(
            read(
                "plate_thickness",
                "2. 底板底面及外墙外侧迎水面钢筋保护层厚度为50mm,另加%%1324-150钢筋网(网宽按梁,柱边各延伸300计).",
                "底板顶面及外墙内侧非迎水面保护层厚度为25mm.",
                "2.地下室底板的混凝土垫层强度等级为C15,厚度为100mm",
                "柱脚底板与基础之间二次灌浆层厚度为50mm",
            ),
            [],
        )

    def test_steel_plates_still_read(self):
        self.assertEqual(
            read("plate_thickness", "节点板厚度为10mm", "连接板t=12mm", "钢柱柱脚底板采用20mm厚", "钢柱底板厚度为25mm,锚栓M24"),
            [("节点板", 10, []), ("连接板", 12, []), ("柱脚底板", 20, []), ("底板", 25, [])],
        )

    def test_base_plate_without_steel_words_is_undecidable(self):
        self.assertEqual(
            read("plate_thickness", "底板厚度为20mm"),
            [("底板", 20, ["subject:base_plate_not_confirmed_steel"])],
        )


class DetailReferenceTests(unittest.TestCase):
    def test_reference_in_the_neighbouring_cell_is_undecidable(self):
        found = {
            item["value"]: item["unresolved"]
            for item in extract_steel_industrial_candidates([sheet_row_table()])
            if item["property"] == "detail_reference"
        }
        self.assertEqual(found, {"图集20G520-1第28-29页": [], "柱配筋表": ["subject:reference_in_another_cell"]})

    def test_reference_right_after_the_label_still_reads(self):
        self.assertEqual(read("detail_reference", "吊车梁：详见结施-05"), [("吊车梁", "结施-05", [])])


class CollidingIdTests(unittest.TestCase):
    def test_only_ids_shared_by_different_values_change(self):
        candidates = extract_steel_industrial_candidates([sheet_row_table(), note("节点板厚度为10mm")])
        shared = {item["candidate_id"] for item in candidates if item["property"] == "detail_reference"}
        self.assertEqual(len(shared), 1)

        separated = separate_colliding_candidate_ids(candidates)
        changed = [after for before, after in zip(candidates, separated) if after != before]
        self.assertEqual(len({item["candidate_id"] for item in changed}), 2)
        self.assertEqual({item["value"] for item in changed}, {"图集20G520-1第28-29页", "柱配筋表"})
        self.assertTrue(all(item["candidate_id"] not in shared for item in changed))
        for before, after in zip(candidates, separated):
            self.assertEqual({**after, "candidate_id": before["candidate_id"]}, before)

    def test_repeats_of_one_statement_keep_their_id(self):
        [plate] = read_candidates("节点板厚度为10mm")
        repeated = separate_colliding_candidate_ids([plate, dict(plate)])
        self.assertEqual([item["candidate_id"] for item in repeated], [plate["candidate_id"]] * 2)

    def test_bridge_writes_one_id_per_statement(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "documents").mkdir()
            rows = [
                {
                    "observation_id": f"obs:{row}{col}",
                    "table_ref": "table:25D9A",
                    "table_cell_ref": f"cell:{row}{col}",
                    "sheet_ref": "sheet:frame-25D9A",
                    "field": {"raw_text": text, "row_index": row, "column_index": col},
                }
                for row, col, text in SHEET_ROW_CELLS
            ]
            (root / "documents" / "field_observations.jsonl").write_text(
                "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in rows), encoding="utf-8"
            )
            run_project_specialist_projection(root, EXTRACTOR_ID)
            path = root / "components" / EXTRACTOR_ID / "observations.jsonl"
            written = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        references = {item["value"]: item["candidate_id"] for item in written if item.get("property") == "detail_reference"}
        self.assertEqual(set(references), {"图集20G520-1第28-29页", "柱配筋表"})
        self.assertEqual(len(set(references.values())), 2)


if __name__ == "__main__":
    unittest.main()
