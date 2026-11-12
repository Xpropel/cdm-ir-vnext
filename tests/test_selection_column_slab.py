"""ui.selection.resolve on the column and slab facts (WP-G).

The rules run on small synthetic facts: a column outline or mark answers with its
schedule rows, a click lands in the smallest member outline around it (holes
excluded) ahead of the axis through it, slab notes and sheet-wide axis envelopes
answer only their own handles, millimetre tolerances follow the proven unit
factor while an axis keeps its label bubble and leader, a marked slab answers as
the sheet it was picked on, a drawing nobody extracted says which extractor to
run, and the hits fit the inline budget. The real-project checks run on a
temporary copy of ``.runtime/desktop-projects/official-structure``: picks
before the extractors ran, then both extractors through the bridge, then the
acceptance picks and a review finding citing what was picked. They skip when
the project is absent.

Run::
    .venv/bin/python -m unittest tests.test_selection_column_slab -v
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from cdm_ir.capabilities.column_slab_tools import COLUMN_EXTRACTOR_ID, SLAB_EXTRACTOR_ID
from cdm_ir.capabilities.envelope import host_rendered_bytes
from cdm_ir.capabilities.paging import INLINE_BUDGET
from cdm_ir.ground import GroundStore
from cdm_ir.review.evidence_boxes import approved_drawing_writers
from cdm_ir.vnext.desktop_bridge.tool_invoke import InvokeRepeatGuard, invoke_capability
from cdm_ir.vnext.runtime import ProjectRuntime
from cdm_ir.vnext.selection_resolve import (
    GROUND_POINT_TOLERANCE,
    HINT_HANDLE_INSIDE_MEMBER,
    HINT_MEMBER_FACTS_MISSING,
    MISS_NOT_FOUND,
    NOTE_CLICK_INSIDE,
    NOTE_GRID_ADOPTED,
    NOTE_POINT_ADOPTED,
    SELECTION_HITS_BYTE_BUDGET,
    SelectionQuery,
    _latest_ground_revisions,
    _rendered_hit_bytes,
    drawing_unit_factors,
    point_query,
    resolve_selection,
)


REPO_ROOT = Path(__file__).resolve().parents[1]
REAL_PROJECT = REPO_ROOT / ".runtime" / "desktop-projects" / "official-structure"
RESOLVE = "ui.selection.resolve"
MEMBER_KINDS = frozenset({"column_instance", "slab_panel", "slab_instance", "slab_field"})
PROVEN = {"status": "proven", "mm_per_unit": 100.0}


# --------------------------------------------------------------------------- synthetic facts


def fact(kind: str, key: str, value: dict, *, revision: int = 1, producer: str = "extract.slab_extractor") -> dict:
    return {
        "record_id": f"{key}@{revision}", "stable_key": key, "revision": revision,
        "fact_kind": kind, "producer": producer, "value": value,
    }


def column(
    key: str = "ground.column-instance:c1", *, mark: str = "KZ-1", box=(0.0, 0.0, 7.0, 7.0),
    outline: str = "AC1", mark_handle: str = "AB1", rows=(), excluded=(), shared=(), drawing: str = "D1",
    unit_factor: dict = PROVEN,
) -> dict:
    return fact("column_instance", key, {
        "drawing_id": drawing, "formal_number": "08/33", "view_title": "柱平面定位图",
        "outline": {"kind": "rect", "handles": [outline], "anchor": outline, "bbox": list(box)},
        "mark": {"value": mark, "mark_key": mark.replace("-", ""), "state": "bound_adjacent", "handles": [mark_handle]},
        "handles": [outline, mark_handle, *shared],
        "section_mm": {"b": 700, "h": 700, "status": "measured"},
        "grid": {"status": "located", "label": "1/A", "offset_mm": [110.0, 110.0]},
        "elevation_range": {"raw": "基础顶面至标高7.750m"},
        "schedule": {
            "agreement": "agree",
            "row_keys": [row_key for row_key, _ in rows],
            "rows": [{"row_key": row_key, "relation": relation} for row_key, relation in rows],
            "excluded_rows": [{"row_key": row_key} for row_key in excluded],
        },
        "unit_factor": unit_factor, "confidence_class": "high",
    }, producer=COLUMN_EXTRACTOR_ID)


def schedule_row(key: str, mark: str, level: str, handle: str) -> dict:
    return fact("schedule_row", key, {
        "kind": "column_schedule_row", "mark": mark, "section": "700x700", "elevation_range": level,
        "rebar_text": "16C25", "drawing_id": "T1", "handle": handle,
        "source": {"bbox": [900.0, 900.0, 940.0, 950.0]},
    }, producer=COLUMN_EXTRACTOR_ID)


def panel(
    key: str, ring, *, state: str = "slab", holes=(), handles=(), bay=("1", "2", "A", "B"), drawing: str = "D1",
    area: float | None = None, extra: dict | None = None,
) -> dict:
    xs = [point[0] for point in ring]
    ys = [point[1] for point in ring]
    if state == "slab":
        thickness = {"value": 120.0, "basis": "sheet_note_default", "raw": "未注明的现浇板厚均为120"}
    else:
        thickness = {"value": None, "basis": "not_applicable" if state == "void" else "missing", "reason": state}
    return fact("slab_panel", key, {
        "drawing_id": drawing, "formal_number": "16/33", "panel_key": key.rsplit(":", 1)[-1],
        "geometry": {
            "outline": [list(point) for point in ring], "bbox": [min(xs), min(ys), max(xs), max(ys)],
            "holes": [[list(point) for point in hole] for hole in holes], "is_rect": len(ring) == 4,
            **({"area_units": area} if area is not None else {}),
        },
        "classification": {
            "value": state, "void_reasons": ["h_zero"] if state == "void" else [],
            "reason": "conflicting_cues" if state == "unresolved" else None,
        },
        "thickness_mm": thickness,
        "grid_bay": {"x": list(bay[:2]), "y": list(bay[2:])},
        "handles": list(handles), "confidence_class": "high",
        **(extra or {}),
    })


def slab_field(
    key: str = "ground.slab-field:f1", *, title_handle: str = "FA9", drawing: str = "D1", unit_factor: dict = PROVEN,
) -> dict:
    return fact("slab_field", key, {
        "drawing_id": drawing, "formal_number": "16/33",
        "title": {"text": "标高4.150m处现浇板配筋图", "handles": [title_handle], "bbox": [0.0, -30.0, 60.0, -24.0]},
        "note_handles": ["FB1"],
        "default_thickness_mm": {"value": 120.0, "raw": "未注明的现浇板厚均为120"},
        "status": "defaults_found", "unit_factor": unit_factor,
    })


def raft(key: str = "ground.slab-instance:bpb01") -> dict:
    """BPB01 marked on D5 (05/33) and matched on D6 (06/33), drawn 500 units further right."""

    sheets = (
        ("D5", "05/33", square(0, 0, 100, 50), "mark_leader", "6E5"),
        ("D6", "06/33", square(500, 0, 600, 50), "same_axis_relative_outline", "6E6"),
    )
    return fact("slab_instance", key, {
        "drawing_id": "D5", "formal_number": "05/33", "mark": "BPB01", "slab_kind": "raft",
        "thickness_mm": {"value": 500.0, "status": "stated"},
        "occurrences": [
            {"drawing_id": drawing, "formal_number": number, "outline": [list(point) for point in ring],
             "bbox": [*ring[0], *ring[2]], "matched_by": matched_by, "outline_handles": [handle]}
            for drawing, number, ring, matched_by, handle in sheets
        ],
        "unit_factor": PROVEN,
    })


def axis(
    key: str, label: str, handle: str, box, *, family: str = "numeric", drawing: str = "D1", bubble=None,
) -> dict:
    value = {"label": label, "family": family, "handle": handle, "drawing_id": drawing, "bbox": list(box)}
    if bubble:
        value["label_source"] = {"circle_handle": bubble[0], "text_handle": bubble[1]}
    return fact("axis_source", key, value, producer="axis")


def square(x0: float, y0: float, x1: float, y1: float) -> list[tuple[float, float]]:
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def resolve(facts, **query) -> object:
    return resolve_selection(SelectionQuery(**query), facts=facts)


class PickRuleTests(unittest.TestCase):
    def test_column_answers_with_its_rows_bound_first_then_the_other_ranges(self) -> None:
        facts = [
            column(rows=[("ground.schedule-row:r2", "overlap"), ("ground.schedule-row:r1", "within")],
                   excluded=["ground.schedule-row:r3"]),
            schedule_row("ground.schedule-row:r1", "KZ-1", "基础顶面-(-0.050)", "E01"),
            schedule_row("ground.schedule-row:r2", "KZ-1", "(-0.050)-7.750", "E02"),
            schedule_row("ground.schedule-row:r3", "KZ1", "7.750-22.450", "E03"),
            schedule_row("ground.schedule-row:r4", "KZ-1", "22.450-屋面", "E04"),
            schedule_row("ground.schedule-row:r9", "KZ-10", "基础顶面-7.750", "E09"),
        ]
        for handle in ("AC1", "AB1"):
            result = resolve(facts, handle=handle, drawing_id="D1", point=(3.0, 3.0))
            lead, *rows = result.hits
            self.assertEqual((lead.role, lead.source, lead.mapped_type), ("primary", "ground_fact", "column"))
            self.assertEqual((lead.handle, lead.preview.get("adopted_via")), (handle, None))
            self.assertEqual(lead.preview["label"], "柱 KZ-1")
            self.assertEqual(lead.preview["section"], "700x700")
            self.assertEqual(lead.preview["fact_ref"], "ground.column-instance:c1@1")
            self.assertEqual(
                [(row.stable_key[-2:], row.preview["linked_via"], row.preview.get("relation")) for row in rows],
                [("r2", "column_instance", "overlap"), ("r1", "column_instance", "within"),
                 ("r3", "member_mark", None), ("r4", "member_mark", None)],
            )
            self.assertEqual({row.role for row in rows}, {"related"})

    def test_a_note_drawn_for_several_columns_lists_the_lead_rows_first(self) -> None:
        facts = [
            column("ground.column-instance:a", mark="KZ-1", box=(0, 0, 7, 7), outline="AC1", mark_handle="AB1",
                   rows=[("ground.schedule-row:a", "overlap")], shared=["ADD"]),
            column("ground.column-instance:b", mark="KZ-2", box=(100, 0, 107, 7), outline="AC2", mark_handle="AB2",
                   rows=[("ground.schedule-row:b", "overlap")], shared=["ADD"]),
            schedule_row("ground.schedule-row:a", "KZ-1", "全高", "E0A"),
            schedule_row("ground.schedule-row:b", "KZ-2", "全高", "E0B"),
        ]
        result = resolve(facts, handle="ADD", drawing_id="D1", point=(101.0, 3.0))
        self.assertEqual(
            [hit.stable_key.rsplit(":", 1)[-1] for hit in result.hits],
            ["b", "b", "a", "a"],
        )
        self.assertEqual([hit.mapped_type for hit in result.hits], ["column", "schedule_row", "column", "schedule_row"])

    def test_a_click_lands_in_the_smallest_outline_and_holes_are_outside(self) -> None:
        hall = panel("ground.slab-panel:hall", square(0, 0, 100, 100), state="void",
                     holes=[square(40, 40, 60, 60)], handles=["F00"])
        room = panel("ground.slab-panel:room", square(10, 10, 30, 30), handles=["F01"])
        well = panel("ground.slab-panel:well", square(40, 40, 60, 60), state="unresolved")
        facts = [hall, room, well, column(box=(20, 20, 27, 27))]

        def lead(point):
            result = resolve(facts, handle="DEAD", drawing_id="D1", point=point)
            return result.hits[0] if result.hits else None, result

        hit, result = lead((5.0, 5.0))
        self.assertEqual((hit.stable_key, hit.preview["classification"]), ("ground.slab-panel:hall", "void"))
        self.assertEqual(hit.preview["label"], "板区格 1-2/A-B（无板）")
        self.assertEqual(hit.preview["adopted_via"], NOTE_CLICK_INSIDE)
        self.assertEqual(hit.role, "primary")
        self.assertIn(HINT_HANDLE_INSIDE_MEMBER, result.warning)
        hit, _ = lead((15.0, 15.0))
        self.assertEqual(hit.stable_key, "ground.slab-panel:room")
        self.assertEqual(hit.preview["label"], "板区格 1-2/A-B")
        self.assertEqual(hit.preview["thickness_mm"], 120.0)
        self.assertEqual(hit.preview["thickness_mm_basis"], "sheet_note_default")
        hit, result = lead((23.0, 23.0))
        self.assertEqual([item.mapped_type for item in result.hits[:3]], ["column", "slab", "slab"])
        self.assertEqual(result.hits[1].stable_key, "ground.slab-panel:room")
        hit, result = lead((50.0, 50.0))
        self.assertEqual([item.stable_key for item in result.hits], ["ground.slab-panel:well"])
        self.assertEqual(hit.preview["classification"], "unresolved")
        self.assertEqual(hit.preview["unresolved_reason"], "conflicting_cues")
        self.assertEqual(hit.preview["label"], "板区格 1-2/A-B（未定）")
        _, result = lead((150.0, 150.0))
        self.assertEqual((result.status, result.miss_reason), ("empty", MISS_NOT_FOUND))

    def test_outline_size_is_the_declared_area_or_the_ring_less_its_holes(self) -> None:
        frame = panel("ground.slab-panel:frame", square(0, 0, 100, 100), holes=[square(10, 10, 90, 90)])
        room = panel("ground.slab-panel:room", square(0, 0, 70, 70))
        lead = resolve([frame, room], handle="DEAD", drawing_id="D1", point=(5.0, 5.0)).hits[0]
        self.assertEqual(lead.stable_key, "ground.slab-panel:frame")
        declared = panel("ground.slab-panel:declared", square(0, 0, 100, 100), area=100.0)
        lead = resolve([declared, room], handle="DEAD", drawing_id="D1", point=(5.0, 5.0)).hits[0]
        self.assertEqual(lead.stable_key, "ground.slab-panel:declared")

    def test_a_click_inside_a_panel_answers_with_it_ahead_of_the_axis_through_it(self) -> None:
        facts = [
            panel("ground.slab-panel:room", square(0, 0, 100, 100)),
            axis("ground.axis-source:5", "5", "A05", (50.0, -10.0, 50.0, 110.0)),
            slab_field(),
        ]
        result = resolve(facts, handle="DEAD", drawing_id="D1", point=(51.0, 40.0))
        self.assertEqual(
            [(hit.preview["fact_kind"], hit.role, hit.preview["adopted_via"]) for hit in result.hits],
            [("slab_panel", "primary", NOTE_CLICK_INSIDE), ("axis_source", "related", NOTE_POINT_ADOPTED)],
        )

    def test_a_cited_entity_answers_by_itself_without_its_panel(self) -> None:
        facts = [
            panel("ground.slab-panel:room", square(10, 10, 30, 30), handles=["F01"]),
            fact("annotation_group", "ground.annotation:a", {
                "value": "详见大样", "handle": "EA1", "drawing_id": "D1", "bbox": [12.0, 12.0, 18.0, 14.0],
            }, producer="annotations"),
        ]
        result = resolve(facts, handle="EA1", drawing_id="D1", point=(15.0, 13.0))
        self.assertEqual([hit.mapped_type for hit in result.hits], ["annotation_group"])
        result = resolve(facts, handle="F01", drawing_id="D1", point=(15.0, 13.0))
        self.assertEqual(result.hits[0].stable_key, "ground.slab-panel:room")
        self.assertNotIn("adopted_via", result.hits[0].preview)

    def test_a_panel_answers_its_rebar_and_local_texts_by_handle(self) -> None:
        room = panel("ground.slab-panel:room", square(0, 0, 50, 50), extra={
            "rebar": {
                "bottom": [{"text_handle": "B10", "bar_handle": "B11"}],
                "top": [{"text_handle": "B20", "bar_handle": "B21"}],
                "bars_without_text": [{"handle": "B30"}],
            },
            "local_texts": [{"handle": "C40", "text": "h=0"}],
        })
        for handle in ("B10", "B11", "B20", "B21", "B30", "C40"):
            [hit] = resolve([room], handle=handle, drawing_id="D1", point=(25.0, 25.0)).hits
            self.assertEqual((hit.handle, hit.preview.get("adopted_via")), (handle, None), handle)

    def test_slab_notes_answer_only_their_own_handles(self) -> None:
        facts = [slab_field(), panel("ground.slab-panel:room", square(0, 0, 50, 50))]
        result = resolve(facts, handle="FA9", drawing_id="D1", point=(30.0, -27.0))
        self.assertEqual(result.hits[0].mapped_type, "slab_field")
        self.assertEqual(result.hits[0].preview["label"], "板说明")
        self.assertEqual(result.hits[0].preview["default_thickness_mm"], 120.0)
        result = resolve(facts, drawing_id="D1", bbox=(-10.0, -40.0, 70.0, -20.0))
        self.assertEqual(result.hits, ())
        result = resolve(facts, handle="DEAD", drawing_id="D1", point=(25.0, 25.0))
        self.assertEqual([hit.mapped_type for hit in result.hits], ["slab"])

    def test_a_box_meets_a_panel_by_its_outline_not_its_bbox(self) -> None:
        ring = [(0, 0), (100, 0), (100, 10), (10, 10), (10, 100), (0, 100)]
        facts = [panel("ground.slab-panel:ell", ring)]
        self.assertEqual(resolve(facts, drawing_id="D1", bbox=(50.0, 50.0, 60.0, 60.0)).hits, ())
        self.assertEqual(len(resolve(facts, drawing_id="D1", bbox=(50.0, 5.0, 60.0, 60.0)).hits), 1)
        hall = [panel("ground.slab-panel:hall", square(0, 0, 100, 100), state="void",
                      holes=[square(10, 10, 45, 90), square(55, 10, 90, 90)])]
        self.assertEqual(resolve(hall, drawing_id="D1", bbox=(20.0, 40.0, 30.0, 60.0)).hits, ())
        self.assertEqual(len(resolve(hall, drawing_id="D1", bbox=(40.0, 40.0, 60.0, 60.0)).hits), 1)

    def test_a_marked_slab_answers_as_the_sheet_it_was_picked_on(self) -> None:
        facts = [raft()]
        [hit] = resolve(facts, handle="DEAD", drawing_id="D6", point=(550.0, 25.0)).hits
        self.assertEqual(
            (hit.preview["label"], hit.preview["drawing_id"], hit.preview["formal_number"], hit.bbox),
            ("筏板 BPB01", "D6", "06/33", [500.0, 0.0, 600.0, 50.0]),
        )
        self.assertEqual((hit.preview["source_drawing_id"], hit.preview["source_formal_number"]), ("D5", "05/33"))
        self.assertEqual(hit.preview["matched_by"], "same_axis_relative_outline")
        self.assertEqual(resolve(facts, handle="DEAD", drawing_id="D6", point=(50.0, 25.0)).hits, ())
        [hit] = resolve(facts, handle="6E6", drawing_id="D6", point=(550.0, 25.0)).hits
        self.assertEqual((hit.handle, hit.preview["drawing_id"]), ("6E6", "D6"))
        [hit] = resolve(facts, handle="DEAD", drawing_id="D5", point=(50.0, 25.0)).hits
        self.assertEqual((hit.preview["drawing_id"], hit.preview["formal_number"], hit.bbox), ("D5", "05/33", [0.0, 0.0, 100.0, 50.0]))
        self.assertNotIn("source_drawing_id", hit.preview)

    def test_an_axis_member_envelope_answers_only_its_own_handle(self) -> None:
        member = fact("axis_member", "ground.axis-member:5", {
            "label": "5", "family": "numeric", "drawing_id": "D1", "cad_entity": "cad-entity:D1:A05",
            "bbox": [-5000.0, -5000.0, 5000.0, 5000.0], "source_refs": ["ground.axis-source:5@1"],
        }, producer="axis")
        facts = [
            axis("ground.axis-source:5", "5", "A05", (50.0, -100.0, 50.0, 200.0)), member,
            panel("ground.slab-panel:room", square(10, 10, 30, 30)), slab_field(),
        ]
        for query in (
            {"bbox": (12.0, 12.0, 18.0, 18.0)},
            {"bbox": (15.0, 15.0, 15.0, 15.0)},
            {"bbox": (15.0, 15.0, 15.0, 15.0), "point": (15.0, 15.0)},
        ):
            result = resolve(facts, drawing_id="D1", **query)
            self.assertEqual([hit.stable_key for hit in result.hits], ["ground.slab-panel:room"], query)
        result = resolve(facts, drawing_id="D1", bbox=(45.0, 0.0, 55.0, 10.0))
        self.assertEqual([hit.preview["fact_kind"] for hit in result.hits], ["axis_source"])
        result = resolve(facts, handle="A05", drawing_id="D1", point=(50.0, 0.0))
        self.assertEqual([hit.preview["fact_kind"] for hit in result.hits], ["axis_source", "axis_member"])

    def test_a_withdrawn_member_is_not_picked(self) -> None:
        live = panel("ground.slab-panel:room", square(0, 0, 50, 50), handles=["F01"])
        withdrawn = fact("slab_panel", "ground.slab-panel:room", {
            "publication_status": "withdrawn", "retired": True, "drawing_id": "D1",
        }, revision=2)
        facts = _latest_ground_revisions([live, withdrawn])
        self.assertEqual(resolve(facts, handle="F01", drawing_id="D1", point=(5.0, 5.0)).hits, ())

    def test_axis_slop_beside_the_line_is_millimetres_and_past_its_end_drawing_units(self) -> None:
        line = axis("ground.axis-source:1", "1", "A01", (0.0, -100.0, 0.0, 100.0))
        measured = [line, column(box=(500, 500, 507, 507))]
        self.assertEqual(drawing_unit_factors(measured), {"D1": 100.0})

        def adopted(facts, point, **extra):
            query = SelectionQuery(handle="DEAD", drawing_id="D1", point=point)
            result = resolve_selection(query, facts=facts, **extra)
            return [hit.preview.get("label") for hit in result.hits if hit.preview.get("adopted_via") == NOTE_POINT_ADOPTED]

        self.assertEqual(adopted(measured, (3.0, 50.0)), ["1"])
        self.assertEqual(adopted(measured, (6.0, 50.0)), [])
        self.assertEqual(adopted(measured, (0.0, 250.0)), ["1"])
        self.assertEqual(adopted(measured, (0.0, 100.0 + GROUND_POINT_TOLERANCE - 1.0)), ["1"])
        self.assertEqual(adopted(measured, (0.0, 100.0 + GROUND_POINT_TOLERANCE + 1.0)), [])
        self.assertEqual(adopted([line], (6.0, 50.0)), ["1"])
        self.assertEqual(adopted([line], (6.0, 50.0), units={"D1": 100.0}), [])

        estimated = column(box=(500, 500, 507, 507), unit_factor={"status": "estimated", "mm_per_unit": 100.0})
        self.assertEqual(drawing_unit_factors([line, estimated]), {})
        self.assertEqual(adopted([line, estimated], (6.0, 50.0)), ["1"])
        views = fact("column_extraction_coverage", "ground.cov:d1", {"drawing_id": "D1", "views": [
            {"unit_factor": {"status": "proven", "mm_per_unit": 50.0}},
            {"unit_factor": {"status": "proven", "mm_per_unit": 100.0}},
        ]}, producer=COLUMN_EXTRACTOR_ID)
        coarse = slab_field(unit_factor={"status": "proven", "mm_per_unit": 50.0})
        self.assertEqual(drawing_unit_factors([views]), {"D1": 100.0})
        self.assertEqual(drawing_unit_factors([coarse, *measured]), {"D1": 100.0})
        self.assertEqual(drawing_unit_factors([*measured, coarse]), {"D1": 100.0})

    def test_an_axis_answers_its_label_bubble_and_the_leader_past_its_end(self) -> None:
        line = axis("ground.axis-source:1", "1", "A01", (0.0, -100.0, 0.0, 100.0), bubble=("C01", "C02"))
        facts = [line, column(box=(500, 500, 507, 507))]
        for handle in ("C01", "C02"):
            [hit] = resolve(facts, handle=handle, drawing_id="D1", point=(0.0, 160.0)).hits
            self.assertEqual((hit.role, hit.preview["label"], hit.handle), ("primary", "1", handle))
            self.assertNotIn("adopted_via", hit.preview)
        result = resolve(facts, handle="DEAD", drawing_id="D1", point=(0.0, 130.0))
        self.assertEqual(
            [(hit.role, hit.preview["label"], hit.preview["adopted_via"]) for hit in result.hits],
            [("primary", "1", NOTE_POINT_ADOPTED)],
        )
        neighbour = axis("ground.axis-source:2", "2", "A02", (3.0, -100.0, 3.0, 100.0))
        result = resolve([*facts, neighbour], handle="C02", drawing_id="D1", point=(2.5, 50.0))
        self.assertEqual([hit.preview["label"] for hit in result.hits], ["1", "2"])

    def test_grid_adoption_reads_the_click_offset_in_millimetres(self) -> None:
        lines = [
            axis("ground.axis-source:1", "1", "A01", (0.0, -100.0, 0.0, 100.0), bubble=("C01", "C02")),
            axis("ground.axis-source:a", "A", "A0A", (-100.0, 0.0, 100.0, 0.0), family="letter"),
        ]
        runs = [
            {"object_type": "ColumnRun", "object_id": run, "grid_location": {
                "intersection_ref": "grid:1-a", "offset": {"x": metres, "y": 0.0}, "unit": "m",
            }}
            for run, metres in (("run-near", 1.0), ("run-far", 2.0))
        ]
        ledger = [
            {"object_revision_ref": f"object:column:{run}@1", "stable_key": f"object:column:{run}",
             "object_type": "Column", "compiler_object_id": run}
            for run in ("run-near", "run-far")
        ]

        def adopted(facts, point, handle="DEAD"):
            query = SelectionQuery(handle=handle, drawing_id="D1", point=point)
            result = resolve_selection(query, facts=facts, objects=ledger, compiler_objects=runs)
            return [hit.object_revision_ref for hit in result.hits if hit.preview.get("adopted_via") == NOTE_GRID_ADOPTED]

        measured = [*lines, column(box=(500, 500, 507, 507))]
        self.assertEqual(adopted(measured, (10.0, 0.5)), ["object:column:run-near@1"])
        self.assertEqual(adopted(measured, (20.0, 0.0)), [])
        self.assertEqual(adopted(measured, (10.0, 0.5), handle="C02"), [])
        self.assertEqual(adopted(lines, (1000.0, 50.0)), ["object:column:run-near@1"])

    def test_axis_spacing_reads_in_millimetres_once_the_factor_is_proven(self) -> None:
        lines = [
            axis("ground.axis-source:1", "1", "A01", (0.0, -100.0, 0.0, 100.0)),
            axis("ground.axis-source:2", "2", "A02", (83.2, -100.0, 83.2, 100.0)),
        ]
        legacy = resolve(lines, handle="A01", drawing_id="D1").hits[0].preview
        self.assertEqual((legacy["spacing"], legacy["unit"]), (83.2, "drawing_unit"))
        measured = resolve([*lines, column(box=(500, 500, 507, 507))], handle="A01", drawing_id="D1").hits[0].preview
        self.assertEqual((measured["spacing"], measured["unit"]), (8320.0, "mm"))

    def test_a_drawing_nobody_extracted_names_the_extractor(self) -> None:
        census = fact("sheet_catalog", "ground.sheet:d1", {
            "drawing_id": "D1", "title": "柱平面定位图", "view_channels": ["column_plan"],
        }, producer="census")
        title = fact("title_block", "ground.title:d1", {"drawing_id": "D1", "drawing_number": "8/33"}, producer="census")
        notes = fact("sheet_catalog", "ground.sheet:d2", {
            "drawing_id": "D2", "title": "结构设计总说明", "view_channels": ["general_notes"],
        }, producer="census")
        line = axis("ground.axis-source:1", "1", "A01", (0.0, -100.0, 0.0, 100.0))
        facts = [census, title, notes, line]

        missing = resolve(facts, handle="DEAD", drawing_id="D1", point=(300.0, 300.0))
        self.assertIn(HINT_MEMBER_FACTS_MISSING, missing.warning)
        self.assertIn("extract.column_extractor（drawing_ids=[D1]）", missing.warning)
        self.assertIn("8/33（D1）", missing.warning)
        self.assertNotIn("extract.slab_extractor", missing.warning)
        self.assertNotIn(HINT_MEMBER_FACTS_MISSING, resolve(facts, handle="A01", drawing_id="D1").warning)
        self.assertNotIn(HINT_MEMBER_FACTS_MISSING, resolve(facts, handle="DEAD", drawing_id="D2", point=(1.0, 1.0)).warning)
        inferred = resolve_selection(
            SelectionQuery(handle="DEAD", drawing_id="D1", point=(300.0, 300.0), drawing_inferred=True), facts=facts,
        )
        self.assertNotIn(HINT_MEMBER_FACTS_MISSING, inferred.warning)
        covered = [*facts, fact("column_extraction_coverage", "ground.cov:d1", {"drawing_id": "D1"}, producer=COLUMN_EXTRACTOR_ID)]
        self.assertNotIn(HINT_MEMBER_FACTS_MISSING, resolve(covered, handle="DEAD", drawing_id="D1", point=(300.0, 300.0)).warning)

    def test_sheet_numbers_resolve_with_or_without_leading_zeros(self) -> None:
        facts = [
            column(),
            fact("title_block", "ground.title:d1", {"drawing_id": "D1", "drawing_number": "8/33"}, producer="census"),
        ]
        for spelling in ("D1", "8/33", "08/33"):
            hits = resolve(facts, handle="AC1", drawing_id=spelling).hits
            self.assertEqual([hit.cad_entity for hit in hits], ["cad-entity:D1:AC1"], spelling)

    def test_point_query_is_a_click_with_no_entity_under_it(self) -> None:
        facts = [panel("ground.slab-panel:room", square(0, 0, 50, 50))]
        query = point_query("D1", (10.0, 10.0))
        self.assertEqual((query.bbox, query.point, query.drawing_id), ((10.0, 10.0, 10.0, 10.0), (10.0, 10.0), "D1"))
        [hit] = resolve_selection(query, facts=facts).hits
        self.assertEqual((hit.stable_key, hit.preview["adopted_via"]), ("ground.slab-panel:room", NOTE_CLICK_INSIDE))
        self.assertEqual(resolve_selection(point_query("D1", (80.0, 80.0)), facts=facts).hits, ())

    def test_hits_fit_the_inline_budget(self) -> None:
        facts = [
            fact("annotation_group", f"ground.annotation:{index:02d}", {
                "value": "注" * 1500, "handle": f"E{index:02X}", "drawing_id": "D1",
                "bbox": [float(index), 0.0, float(index) + 1.0, 1.0],
            }, producer="annotations")
            for index in range(50)
        ]
        result = resolve(facts, drawing_id="D1", bbox=(0.0, 0.0, 60.0, 1.0), limit=50)
        self.assertTrue(result.truncated)
        self.assertLess(len(result.hits), 50)
        self.assertLessEqual(sum(_rendered_hit_bytes(hit) for hit in result.hits), SELECTION_HITS_BYTE_BUDGET)


# --------------------------------------------------------------------------- real project


def session_hub(runtime) -> SimpleNamespace:
    session = SimpleNamespace(
        session_id="s1", project_id="p1", turns=[], skill_ids=[], project_ref=runtime.project_ref,
        drawing_id=None, sheet_ref=None, disciplines=(), allowed_object_types=(),
    )
    return SimpleNamespace(
        get=lambda _session_id: session,
        runtime=lambda _project_id: runtime,
        display=SimpleNamespace(port=lambda: None),
    )


def invoke(hub, capability_id: str, arguments: dict) -> dict:
    body = {"capability_id": capability_id, "session_id": "s1", "arguments": arguments}
    return invoke_capability(hub, body, repeat_guard=InvokeRepeatGuard())["value"]


def copy_project(source: Path, target: Path) -> None:
    try:
        subprocess.run(["cp", "-c", "-R", str(source), str(target)], check=True, capture_output=True)
    except (OSError, subprocess.CalledProcessError):
        shutil.rmtree(target, ignore_errors=True)
        shutil.copytree(source, target)


def xy(x: float, y: float) -> dict:
    return {"x": x, "y": y}


def zero_box(x: float, y: float) -> dict:
    return {"xmin": x, "ymin": y, "xmax": x, "ymax": y}


def center(box) -> tuple[float, float]:
    return ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)


KZ1_CENTER = xy(38075.8, 148081.6)
KZ1_PICKS = (("4B496", KZ1_CENTER), ("4B4F0", xy(38080.0, 148088.0)))
HALL_TEXT = ("577", xy(39869.16, 145103.53))
EMPTY_PICKS = {
    "column": {"handle": "4B496", "drawing_id": "08/33", "point": KZ1_CENTER},
    "panel": {"handle": "FFFFF", "drawing_id": "16/33", "point": xy(40298.955, 145184.78)},
}


@unittest.skipUnless((REAL_PROJECT / "project.json").is_file(), "real official-structure project is not present")
class RealProjectPickTests(unittest.TestCase):
    """Picks on a temporary copy of the real project, before and after the two extractors ran."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory(prefix="wpg-real-")
        root = Path(cls._tmp.name) / REAL_PROJECT.name
        copy_project(REAL_PROJECT, root)
        cls.runtime = ProjectRuntime.open(root)
        cls.hub = session_hub(cls.runtime)
        cls.base_facts = [
            item for item in cls.latest_facts()
            if item.fact_kind not in MEMBER_KINDS and not item.fact_kind.endswith("_extraction_coverage")
            and not (item.fact_kind == "schedule_row" and item.producer == COLUMN_EXTRACTOR_ID)
        ]
        cls.base_had_members = len(cls.base_facts) != len(cls.latest_facts())
        lines = cls.ground_lines()
        cls.empty_picks = {name: invoke(cls.hub, RESOLVE, args) for name, args in EMPTY_PICKS.items()}
        cls.empty_pick_writes = cls.ground_lines() - lines
        cls.extracted = {
            tool: invoke(cls.hub, tool, {"drawing_ids": [drawing]})
            for tool, drawing in ((COLUMN_EXTRACTOR_ID, "57C41"), (SLAB_EXTRACTOR_ID, "170A6"))
        }
        cls.facts = cls.latest_facts()

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    @classmethod
    def latest_facts(cls) -> list:
        return _latest_ground_revisions(GroundStore(cls.runtime.layout.ground).iter_records())

    @classmethod
    def ground_lines(cls) -> int:
        with cls.runtime.layout.ground.open("rb") as handle:
            return sum(1 for _ in handle)

    def pick(self, arguments: dict) -> tuple[list[dict], str, dict]:
        lines = self.ground_lines()
        output = invoke(self.hub, RESOLVE, arguments)
        self.assertTrue(output["ok"], output.get("summary"))
        self.assertLessEqual(host_rendered_bytes(output), INLINE_BUDGET)
        self.assertEqual(self.ground_lines(), lines, "a pick wrote Ground")
        return list(output["data"].get("hits") or ()), " ".join(output.get("warnings") or ()), output

    def member(self, kind: str, drawing: str, **wanted) -> object:
        for item in self.facts:
            if item.fact_kind != kind or item.value.get("drawing_id") != drawing:
                continue
            if all(item.value.get(key) == value for key, value in wanted.items()):
                return item
        self.fail(f"no {kind} on {drawing} with {wanted}")

    def test_the_extractors_wrote_the_member_facts(self) -> None:
        for tool, output in self.extracted.items():
            self.assertTrue(output.get("ok"), (tool, output.get("summary")))
        kinds = {item.fact_kind for item in self.facts}
        self.assertLessEqual(MEMBER_KINDS, kinds)
        factors = drawing_unit_factors(self.facts)
        self.assertEqual((factors.get("57C41"), factors.get("170A6")), (100.0, 100.0))

    def test_kz1_outline_and_mark_text_bring_its_four_schedule_rows(self) -> None:
        instance = next(
            item for item in self.facts
            if item.fact_kind == "column_instance" and (item.value.get("source") or {}).get("handle") == "4B496"
        )
        bound = list(instance.value["schedule"]["row_keys"])
        for handle, point in KZ1_PICKS:
            hits, _, _ = self.pick({"handle": handle, "drawing_id": "08/33", "point": point})
            lead = hits[0]
            self.assertEqual((lead["role"], lead["source"], lead["mapped_type"]), ("primary", "ground_fact", "column"))
            self.assertEqual(lead["preview"]["fact_ref"], instance.record_id)
            self.assertEqual((lead["preview"]["mark"], lead["preview"]["label"]), ("KZ-1", "柱 KZ-1"))
            self.assertEqual(lead["preview"]["section"], "700x700")
            rows = hits[1:5]
            self.assertEqual([row["preview"]["fact_kind"] for row in rows], ["schedule_row"] * 4)
            self.assertEqual({row["preview"]["mark"] for row in rows}, {"KZ-1"})
            self.assertEqual(
                [row["preview"]["linked_via"] for row in rows],
                ["column_instance"] * len(bound) + ["member_mark"] * (4 - len(bound)),
            )
            self.assertEqual({row["stable_key"] for row in rows[: len(bound)]}, set(bound))
            self.assertEqual(len([hit for hit in hits if hit["mapped_type"] == "schedule_row"]), 4)

    def test_a_click_inside_a_16_33_panel_answers_with_that_panel(self) -> None:
        target = self.member("slab_panel", "170A6", panel_key="g:9-10/D-E#2")
        x, y = center(target.value["geometry"]["bbox"])
        for arguments in (
            {"handle": "FFFFF", "drawing_id": "16/33", "point": xy(x, y)},
            {"bbox": zero_box(x, y), "drawing_id": "170A6"},
        ):
            hits, warnings, _ = self.pick(arguments)
            lead = hits[0]
            self.assertEqual((lead["role"], lead["mapped_type"]), ("primary", "slab"))
            self.assertEqual([hit["preview"]["fact_ref"] for hit in hits], [target.record_id])
            self.assertEqual(lead["preview"]["adopted_via"], NOTE_CLICK_INSIDE)
            self.assertEqual(lead["preview"]["classification"], "slab")
            self.assertEqual(lead["preview"]["label"], "板区格 9-10/D-E")
            self.assertEqual(
                (lead["preview"]["thickness_mm"], lead["preview"]["thickness_mm_basis"]), (120.0, "sheet_note_default")
            )
        self.assertIn(HINT_HANDLE_INSIDE_MEMBER, self.pick(
            {"handle": "FFFFF", "drawing_id": "16/33", "point": xy(x, y)}
        )[1])
        region = {"xmin": x - 5.0, "ymin": y - 5.0, "xmax": x + 5.0, "ymax": y + 5.0}
        hits, _, _ = self.pick({"bbox": region, "drawing_id": "16/33"})
        self.assertEqual([hit["preview"]["fact_ref"] for hit in hits], [target.record_id])
        others = {
            handle for item in self.facts
            if item.fact_kind == "slab_panel" and item.stable_key != target.stable_key
            for handle in self.panel_handles(item)
        }
        own = sorted(set(self.panel_handles(target)) - others)
        if own:
            hits, _, _ = self.pick({"handle": own[0], "drawing_id": "16/33", "point": xy(x, y)})
            self.assertEqual(hits[0]["preview"]["fact_ref"], target.record_id)
            self.assertNotIn("adopted_via", hits[0]["preview"])

    @staticmethod
    def panel_handles(item) -> list[str]:
        rebar = item.value.get("rebar") or {}
        found = [str(handle) for handle in item.value.get("handles") or ()]
        for group in ("bottom", "top"):
            found.extend(str(entry.get("text_handle") or "") for entry in rebar.get(group) or ())
        return [handle for handle in found if handle]

    def test_the_hall_is_void_and_the_rooms_inside_its_bbox_are_themselves(self) -> None:
        hall = self.member("slab_panel", "170A6", panel_key="g:1-9/A-G#1")
        handle, point = HALL_TEXT
        for arguments in (
            {"handle": handle, "drawing_id": "16/33", "point": point},
            {"bbox": zero_box(39900.0, 145150.0), "drawing_id": "16/33"},
        ):
            hits, _, _ = self.pick(arguments)
            self.assertEqual(hits[0]["preview"]["fact_ref"], hall.record_id)
            self.assertEqual(hits[0]["preview"]["classification"], "void")
            self.assertEqual(hits[0]["preview"]["label"], "板区格 1-9/A-G（无板）")
            self.assertIn("h_zero", hits[0]["preview"]["void_reasons"])
            self.assertNotIn("thickness_mm", hits[0]["preview"])
        corner = self.member("slab_panel", "170A6", panel_key="g:1-2/A-B#1")
        hits, _, _ = self.pick({"bbox": zero_box(*center(corner.value["geometry"]["bbox"])), "drawing_id": "16/33"})
        self.assertEqual(hits[0]["preview"]["fact_ref"], corner.record_id)
        unresolved = self.member("slab_panel", "170A6", panel_key="g:9-10/B-C#3")
        hits, _, _ = self.pick({"bbox": zero_box(*center(unresolved.value["geometry"]["bbox"])), "drawing_id": "16/33"})
        self.assertEqual(hits[0]["preview"]["fact_ref"], unresolved.record_id)
        self.assertEqual(hits[0]["preview"]["classification"], "unresolved")
        self.assertTrue(hits[0]["preview"]["label"].endswith("（未定）"), hits[0]["preview"]["label"])
        # Bay 2-3/C-D of the hall: the box corners sit in the four column holes.
        bay = SelectionQuery(bbox=(39549.8, 144973.5, 39650.8, 145103.5), drawing_id="170A6")
        self.assertIn(hall.record_id, [hit.preview.get("fact_ref") for hit in resolve_selection(bay, facts=self.facts).hits])

    def test_bpb01_answers_on_both_foundation_sheets(self) -> None:
        [raft] = [item for item in self.facts if item.fact_kind == "slab_instance" and item.value.get("mark") == "BPB01"]
        hits, _, _ = self.pick({"handle": "6EE95", "drawing_id": "05/33", "point": xy(43560.0, 149528.0)})
        self.assertEqual(hits[0]["preview"]["fact_ref"], raft.record_id)
        self.assertEqual(hits[0]["preview"]["label"], "筏板 BPB01")
        self.assertEqual(hits[0]["preview"]["occurrences"], ["05/33", "06/33"])
        for drawing, point, sheet, source in (
            ("05/33", (43700.0, 149400.0), "6DC25", None),
            ("06/33", (44800.0, 149500.0), "6D8D4", ("6DC25", "05/33")),
        ):
            hits, _, _ = self.pick({"bbox": zero_box(*point), "drawing_id": drawing})
            preview = hits[0]["preview"]
            self.assertEqual(preview["fact_ref"], raft.record_id, drawing)
            self.assertEqual(preview["adopted_via"], NOTE_CLICK_INSIDE)
            self.assertEqual((preview["drawing_id"], preview["formal_number"]), (sheet, drawing))
            self.assertEqual(
                (preview.get("source_drawing_id"), preview.get("source_formal_number")), source or (None, None),
            )

    def test_axis_picks_keep_working_with_tolerances_in_millimetres(self) -> None:
        line = next(
            item for item in self.facts
            if item.fact_kind == "axis_source" and item.value.get("drawing_id") == "170A6" and item.value.get("label") == "1"
        )
        x0, y0, _, y1 = line.value["bbox"]
        hits, _, _ = self.pick({"handle": line.value["handle"], "drawing_id": "16/33", "point": xy(x0, (y0 + y1) / 2)})
        self.assertEqual((hits[0]["role"], hits[0]["mapped_type"], hits[0]["preview"]["label"]), ("primary", "axis", "1"))
        self.assertEqual((hits[0]["preview"]["spacing"], hits[0]["preview"]["unit"]), (8320.0, "mm"))

        near = {"handle": "DEAD01", "drawing_id": "16/33", "point": xy(x0 + 1.0, y0 - 10.0)}
        hits, warnings, _ = self.pick(near)
        self.assertEqual([hit["preview"]["label"] for hit in hits], ["1"])
        self.assertEqual(hits[0]["preview"]["adopted_via"], NOTE_POINT_ADOPTED)
        far = SelectionQuery(handle="DEAD01", drawing_id="170A6", point=(x0 + 9.0, y0 - 10.0))
        self.assertEqual(resolve_selection(far, facts=self.facts).hits, ())
        legacy = resolve_selection(far, facts=self.base_facts)
        self.assertEqual([hit.preview["label"] for hit in legacy.hits[:1]], ["1"])
        self.assertEqual(resolve_selection(far, facts=self.base_facts, units={"170A6": 100.0}).hits, ())

    def test_axis_label_bubbles_and_leaders_answer_with_their_axis(self) -> None:
        hits, warnings, _ = self.pick({"handle": "66B", "drawing_id": "16/33", "point": xy(39466.58, 145443.11)})
        self.assertEqual((hits[0]["role"], hits[0]["preview"]["label"], hits[0]["handle"]), ("primary", "1", "66B"))
        self.assertNotIn("adopted_via", hits[0]["preview"])
        self.assertNotIn("requested_handle_not_found", warnings)
        # The stroke the renderer picks halfway between a line's end and its bubble.
        for handle, point, label in (
            ("264E7", xy(39466.58, 145413.32), "1"),
            ("6B4", xy(39549.78, 145413.32), "2"),
            ("264E8", xy(39435.82, 144823.53), "A"),
            ("85C", xy(39435.82, 144903.53), "B"),
        ):
            hits, _, _ = self.pick({"handle": handle, "drawing_id": "16/33", "point": point})
            self.assertEqual(
                (hits[0]["role"], hits[0]["preview"]["label"], hits[0]["preview"].get("adopted_via")),
                ("primary", label, NOTE_POINT_ADOPTED), handle,
            )
        axes = [
            item for item in self.facts
            if item.fact_kind == "axis_source" and item.value.get("drawing_id") in ("170A6", "57C41")
        ]
        self.assertGreater(len(axes), 20)
        for item in axes:
            source = item.value["label_source"]
            for handle in (source["circle_handle"], source["text_handle"]):
                query = SelectionQuery(handle=handle, drawing_id=item.value["drawing_id"])
                for facts in (self.facts, self.base_facts):
                    lead = resolve_selection(query, facts=facts).hits[0]
                    self.assertEqual((lead.preview["label"], lead.handle), (item.value["label"], handle), handle)

    def test_titles_and_break_bands_answer_with_no_member(self) -> None:
        hits, _, _ = self.pick({"handle": "236AB", "drawing_id": "16/33", "point": xy(39860.0, 144738.0)})
        self.assertEqual((hits[0]["mapped_type"], hits[0]["preview"]["label"]), ("slab_field", "板说明"))
        self.assertEqual(hits[0]["preview"]["default_thickness_mm"], 120.0)
        for arguments in (
            {"handle": "170A8", "drawing_id": "16/33", "point": xy(40490.0, 144686.0)},
            {"handle": "58A97", "drawing_id": "08/33", "point": xy(38500.0, 147900.0)},
            {"bbox": zero_box(47688.2, 145100.0), "drawing_id": "29/33"},
            {"handle": "40551", "drawing_id": "29/33", "point": xy(47688.2, 145100.0)},
        ):
            hits, _, _ = self.pick(arguments)
            self.assertEqual(
                [hit["preview"].get("fact_kind") for hit in hits if hit["preview"].get("fact_kind") in MEMBER_KINDS],
                [], arguments,
            )

    def test_a_region_select_stays_inside_the_inline_budget(self) -> None:
        boxes = [
            item.value["geometry"]["bbox"] for item in self.facts
            if item.fact_kind == "slab_panel" and item.value.get("drawing_id") == "239FD"
        ]
        region = {
            "xmin": min(box[0] for box in boxes), "ymin": min(box[1] for box in boxes),
            "xmax": max(box[2] for box in boxes), "ymax": max(box[3] for box in boxes),
        }
        hits, _, output = self.pick({"bbox": region, "drawing_id": "19/33", "limit": 50})
        self.assertTrue(hits)
        if output["data"]["truncated"]:
            self.assertIn("缩小选择范围", output["summary"])

    def test_an_unextracted_drawing_says_which_extractor_to_run_and_nothing_is_written(self) -> None:
        self.assertEqual(self.empty_pick_writes, 0)
        column_query = SelectionQuery(handle="4B496", drawing_id="08/33", point=(38075.8, 148081.6))
        before = resolve_selection(column_query, facts=self.base_facts)
        self.assertIn(HINT_MEMBER_FACTS_MISSING, before.warning)
        self.assertIn("extract.column_extractor（drawing_ids=[57C41]）", before.warning)
        self.assertEqual([hit for hit in before.hits if hit.preview.get("fact_kind") in MEMBER_KINDS], [])
        panel_query = SelectionQuery(handle="FFFFF", drawing_id="16/33", point=(40298.955, 145184.78))
        self.assertIn("extract.slab_extractor（drawing_ids=[170A6]）", resolve_selection(panel_query, facts=self.base_facts).warning)
        if not self.base_had_members:
            for name, output in self.empty_picks.items():
                self.assertIn(HINT_MEMBER_FACTS_MISSING, " ".join(output.get("warnings") or ()), name)
        self.assertNotIn(HINT_MEMBER_FACTS_MISSING, resolve_selection(column_query, facts=self.facts).warning)
        self.assertNotIn(HINT_MEMBER_FACTS_MISSING, resolve_selection(panel_query, facts=self.facts).warning)

    def plan_quote(self) -> tuple[str, str]:
        documents = invoke(self.hub, "plan.list", {})["data"].get("documents") or []
        if not documents:
            self.skipTest("the real project has no ingested plan")
        entry = str(documents[0]["inbox_entry_id"])
        chunks = invoke(self.hub, "plan.read", {"inbox_entry_id": entry, "limit": 5})["data"].get("chunks") or []
        lines = [line.strip() for chunk in chunks for line in str(chunk.get("text") or "").splitlines()]
        text = next((line for line in lines if len(line) >= 4), "")
        if not text:
            self.skipTest("the real plan has no readable paragraph")
        return entry, text[:12]

    def test_picked_fact_refs_draw_their_boxes_in_a_review_finding(self) -> None:
        self.assertLessEqual({COLUMN_EXTRACTOR_ID, SLAB_EXTRACTOR_ID}, set(approved_drawing_writers()))
        column_hits, _, _ = self.pick({"handle": "4B496", "drawing_id": "08/33", "point": KZ1_CENTER})
        target = self.member("slab_panel", "170A6", panel_key="g:9-10/D-E#2")
        panel_hits, _, _ = self.pick({"bbox": zero_box(*center(target.value["geometry"]["bbox"])), "drawing_id": "16/33"})
        raft_hits, _, _ = self.pick({"handle": "6EE95", "drawing_id": "05/33", "point": xy(43560.0, 149528.0)})
        matched_hits, _, _ = self.pick({"bbox": zero_box(44800.0, 149500.0), "drawing_id": "06/33"})
        picked = [column_hits[0], column_hits[1], panel_hits[0], raft_hits[0], matched_hits[0]]
        evidence = [{"drawing_id": hit["preview"]["drawing_id"], "fact_refs": [hit["preview"]["fact_ref"]]} for hit in picked]

        entry, quote = self.plan_quote()
        recorded = invoke(self.hub, "review.findings.record", {"inbox_entry_id": entry, "findings": [{
            "title": "点选的柱、柱表行、板区格与筏板", "severity": "medium", "category": "needs_confirmation",
            "reason": "核对点选结果。", "plan_anchor": {"quote": quote}, "evidence": evidence,
        }]})
        [finding] = recorded["data"]["recorded"]
        self.assertEqual(finding["unresolved_refs"], [])
        stored = [
            json.loads(line) for line in self.runtime.layout.review_findings.read_text(encoding="utf-8").splitlines()
        ]
        latest = [item for item in stored if item.get("finding_id") == finding["finding_id"]][-1]
        boxes = [list(item.get("boxes") or ()) for item in latest["evidence"]]
        self.assertEqual([len(item) >= 1 for item in boxes], [True] * 5)
        by_ref = {item.record_id: item for item in self.facts}
        for index in (0, 2):
            declared = by_ref[picked[index]["preview"]["fact_ref"]].value["source"]["display_bbox"]
            self.assertEqual([round(value, 3) for value in self.box_values(boxes[index][0])],
                             [round(value, 3) for value in declared])
        # BPB01 picked on 05/33 and on 06/33: each box lands on the sheet it was picked on.
        self.assertEqual([item["drawing_id"] for item in latest["evidence"][3:]], ["6DC25", "6D8D4"])
        occurrences = {
            item["drawing_id"]: item["bbox"]
            for item in by_ref[picked[4]["preview"]["fact_ref"]].value["occurrences"]
        }
        for index, sheet in ((3, "6DC25"), (4, "6D8D4")):
            self.assertEqual([round(value, 3) for value in self.box_values(boxes[index][0])],
                             [round(value, 3) for value in occurrences[sheet]], sheet)

    @staticmethod
    def box_values(raw) -> list[float]:
        if isinstance(raw, dict):
            return [float(raw[key]) for key in ("xmin", "ymin", "xmax", "ymax")]
        return [float(value) for value in raw]


if __name__ == "__main__":
    unittest.main()
