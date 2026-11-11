"""Compile-time levels from sheet titles: which title states which level, and with what number.

A plan titled at an elevation ("标高4.150m处现浇板配筋图") is a level carrying that number; a
title that states none keeps a name without a number, and a piece of a drawing name is no level.
The titles are the official structure set's; the real-output check reads
``outputs/official-structure`` read-only and skips when it is absent.
"""

from __future__ import annotations

import unittest
from pathlib import Path

import cdm_ir.pipeline  # noqa: F401  (the observations builder imports the pipeline: load it first)
from cdm_ir.documents.builder import _level_scope_raw, _normalize_title
from cdm_ir.observations import builder

OFFICIAL_DOCUMENTS = Path(__file__).resolve().parents[1] / "outputs" / "official-structure" / "documents"


def _context(number: str, title: str, view_type: str, level_scope_raw: str | None = None) -> dict:
    return {
        "drawing_number": number,
        "sheet_context_id": f"sheet-context:{number}",
        "normalized_title": title,
        "view_type": view_type,
        "level_scope_raw": level_scope_raw,
    }


def _titled(number: str, title: str, view_type: str) -> dict:
    """A context as the documents layer writes it: the title normalised (``~`` / ``～`` → ``-``)."""

    return {**_context(number, _normalize_title(title), view_type, _level_scope_raw(title)), "original_title": title}


def _document_scope(expression: str) -> dict:
    return {
        "source_ref": "scope-rule-observation:note",
        "source_expression": expression,
        "evidence_refs": ("source-record:note",),
    }


def _scopes(*contexts: dict, documents: dict | None = None) -> tuple[dict, dict]:
    objects, index = builder._build_scope_objects(
        contexts=list(contexts),
        revision_key="rev",
        building_id="building:rev:b",
        building_key="b",
        context_evidence={c["drawing_number"]: (f"source-record:{c['drawing_number']}",) for c in contexts},
        document_scope_sources=documents or {},
    )
    levels = {item["spatial_object_id"]: item for item in objects if item["object_type"] == "Level"}
    return levels, index


def _scope_levels(levels: dict, scope: dict) -> list[tuple[str, float | None]]:
    refs = [scope["level_ref"]] if "level_ref" in scope else [scope["bottom_level_ref"], scope["top_level_ref"]]
    return [(levels[ref]["name"], (levels[ref].get("elevation") or {}).get("value")) for ref in refs]


class TitleElevationTests(unittest.TestCase):
    """The official set's titles: every one that writes 标高X is the level X."""

    def test_plan_titled_at_an_elevation_is_that_level(self) -> None:
        for title, view_type, value in (
            ("标高4.150m处现浇板配筋图", "slab_plan", 4.15),
            ("标高4.150m处楼面梁配筋图", "beam_plan", 4.15),
            ("标高-0.050m处楼面梁配筋图", "beam_plan", -0.05),
            ("标高-0.050m处现浇板配筋图", "slab_plan", -0.05),
            ("标高12.000m处吊车梁、车档布置图", "beam_plan", 12.0),
        ):
            with self.subTest(title):
                levels, index = _scopes(_context("A1", title, view_type))
                scope = index["A1"]
                self.assertEqual(scope["scope_kind"], "single_elevation_level")
                self.assertEqual(_scope_levels(levels, scope), [(f"标高{value:.3f}m", value)])
                level = levels[scope["level_ref"]]
                self.assertEqual(level["level_kind"], "structural_elevation")
                self.assertEqual(level["aliases"], [f"标高{value:.3f}m"])
                self.assertEqual(scope["source_expression"], builder._scope_candidate(title))

    def test_beam_and_slab_plans_at_one_elevation_share_the_level(self) -> None:
        levels, index = _scopes(
            _context("S", "标高7.750m处现浇板配筋图", "slab_plan"),
            _context("B", "标高7.750m处楼面梁配筋图", "beam_plan"),
            _context("C", "标高7.750m至标高15.250m柱平面定位图", "column_plan"),
        )
        self.assertEqual(index["S"]["level_ref"], index["B"]["level_ref"])
        self.assertEqual(index["S"]["level_ref"], index["C"]["bottom_level_ref"])
        shared = levels[index["S"]["level_ref"]]
        self.assertEqual(shared["evidence_refs"], ["source-record:S", "source-record:B", "source-record:C"])
        self.assertEqual(len(levels), 2)

    def test_column_plan_range_ends_carry_their_numbers(self) -> None:
        levels, index = _scopes(
            _context("C1", "基础顶面至标高7.750m柱平面定位图", "column_plan"),
            _context("C2", "标高7.750m至标高15.250m柱平面定位图", "column_plan"),
        )
        self.assertEqual(index["C1"]["scope_kind"], "closed_vertical_interval")
        self.assertEqual(_scope_levels(levels, index["C1"]), [("基础顶面", None), ("标高7.750m", 7.75)])
        self.assertEqual(levels[index["C1"]["bottom_level_ref"]]["level_kind"], "structural_datum")
        self.assertEqual(_scope_levels(levels, index["C2"]), [("标高7.750m", 7.75), ("标高15.250m", 15.25)])
        self.assertEqual(index["C2"]["source_expression"], "标高7.750m~标高15.250m")

    def test_roof_titles_keep_their_name(self) -> None:
        levels, index = _scopes(
            _context("R1", "屋面梁配筋图", "beam_plan", "屋面"),
            _context("R2", "主屋面现浇板配筋图", "slab_plan", "屋面"),
            _context("R3", "标高15.250m至主屋面（标高22.50m）柱平面定位图", "column_plan", "屋面"),
        )
        for number in ("R1", "R2", "R3"):
            self.assertEqual(_scope_levels(levels, index[number]), [("屋面", None)])
        self.assertEqual(len(levels), 1)


class NoNumberWithoutTitleTests(unittest.TestCase):
    """Zero misuse: a number is taken only where the title states the plan's one elevation."""

    def test_title_naming_no_level_gives_no_level(self) -> None:
        levels, index = _scopes(_context("P", "地下水池墙柱平面定位及配筋图", "column_plan"))
        self.assertEqual(levels, {})
        self.assertNotIn("P", index)

    def test_pieces_of_drawing_names_are_not_levels(self) -> None:
        for expression in (
            "地下水池墙柱平面定位及",
            "主屋面~楼电梯屋面柱平面定位图、框架柱配筋表3",
            "9-10轴楼梯、电梯机房屋面梁板配筋图、C、E轴带吊车处KZ模板图",
            "水池处筏板基础底",
        ):
            with self.subTest(expression):
                self.assertIsNone(builder._parse_scope_expression(expression))

    def test_level_names_without_drawing_words_stay_levels(self) -> None:
        for title, view_type, name in (
            ("地下室顶板结构平面图", "structural_plan", "地下室顶板"),
            ("二层梁配筋图", "beam_plan", "二层"),
            ("夹层结构平面图", "structural_plan", "夹层"),
        ):
            with self.subTest(title):
                levels, index = _scopes(_context("N", title, view_type))
                self.assertEqual(_scope_levels(levels, index["N"]), [(name, None)])

    def test_title_saying_more_than_one_elevation_keeps_no_number(self) -> None:
        for title in (
            "标高4.150m处降板区域配筋图",
            "标高4.150m处以下墙柱配筋图",
            "标高4.150m处以上墙柱配筋图",
            "标高4.150m处楼面(局部降0.300)梁配筋图",
            "标高4.150m处相对标高-0.300楼面梁配筋图",
            "标高4.150m处2层楼面梁配筋图",
        ):
            with self.subTest(title):
                levels, index = _scopes(_context("Q", title, "beam_plan"))
                numbers = [level.get("elevation") for level in levels.values()]
                self.assertEqual(numbers, [None] * len(levels))

    def test_only_structural_plans_read_the_title_elevation(self) -> None:
        levels, index = _scopes(_context("A", "标高4.200m处平面图", "architecture_plan"))
        self.assertEqual(_scope_levels(levels, index["A"]), [("标高4.200m处", None)])

    def test_only_the_title_states_the_plan_elevation(self) -> None:
        # A drawing note "标高7.700m处卫生间" is a local zone of the plan, not the plan's level; the
        # same words as the plan's title are.
        for title, view_type, written, plan in (
            ("标高7.750m处现浇板配筋图", "slab_plan", "标高7.700m处卫生间", "标高7.700m处卫生间现浇板配筋图"),
            ("标高7.750m处现浇板配筋图", "slab_plan", "标高7.700m处", "标高7.700m处现浇板配筋图"),
            ("标高4.150m处楼面梁配筋图", "beam_plan", "标高4.450m处楼梯平台", "标高4.450m处楼梯平台梁配筋图"),
        ):
            with self.subTest(written):
                levels, index = _scopes(
                    _context("D", title, view_type), documents={"D": (_document_scope(written),)}
                )
                self.assertEqual(index["D"]["scope_source"], "document_semantic_scope")
                self.assertEqual([value for _, value in _scope_levels(levels, index["D"])], [None])
                self.assertEqual([level.get("elevation") for level in levels.values()], [None] * len(levels))
                stated = float(written[2:written.index("m")])
                levels, index = _scopes(_context("T", plan, view_type))
                self.assertEqual(_scope_levels(levels, index["T"]), [(f"标高{stated:.3f}m", stated)])

    def test_negative_elevation_is_not_a_range(self) -> None:
        self.assertEqual(
            builder._parse_scope_expression("标高-0.050m"),
            {"scope_kind": "single_level", "level_tokens": ("标高-0.050m",)},
        )
        levels, index = _scopes(_context("M", "标高-0.050m结构平面图", "structural_plan"))
        self.assertEqual(_scope_levels(levels, index["M"]), [("标高-0.050m", -0.05)])
        self.assertEqual(
            builder._parse_scope_expression("4.150-7.750")["level_tokens"], ("4.150", "7.750")
        )

    def test_stated_elevation_token(self) -> None:
        for token, expected in (
            ("标高4.150m处楼面", "标高4.150m"),
            ("标高-0.050m处现浇", "标高-0.050m"),
            ("标高12.000m处吊车梁、车档", "标高12.000m"),
            ("4.150m处楼面", "4.150m"),
            ("标高±0.000处楼面", "标高±0.000"),
            ("标高4.150m处", "标高4.150m"),
            ("标高±1.000处楼面", "标高±1.000处楼面"),
            ("9处楼面", "9处楼面"),
            ("标高4.150m处标高4.200楼面", "标高4.150m处标高4.200楼面"),
            ("标高4.150m至标高7.750m处楼面", "标高4.150m至标高7.750m处楼面"),
            ("2轴标高4.150m处楼面", "2轴标高4.150m处楼面"),
            ("基础顶面", "基础顶面"),
        ):
            with self.subTest(token):
                self.assertEqual(builder._stated_elevation_token(token), expected)


class TildeRangeTests(unittest.TestCase):
    """A range written with ~ / ～ reaches the builder as "-" (the documents layer normalises the
    title): after a named level that "-" separates the range; only a bare 标高 signs the number."""

    def test_range_from_a_level_named_with_biaogao(self) -> None:
        for title, view_type, ends in (
            ("基础顶标高~-0.050柱平面布置图", "column_plan", [("基础顶标高", None), ("-0.050", -0.05)]),
            ("承台顶标高~-0.050柱平面布置图", "pile_cap_plan", [("承台顶标高", None), ("-0.050", -0.05)]),
            ("基础顶面标高~-0.050墙柱平面定位图", "column_plan", [("基础顶面标高", None), ("-0.050", -0.05)]),
            ("基础顶标高~标高-0.050柱平面布置图", "column_plan", [("基础顶标高", None), ("标高-0.050", -0.05)]),
            ("基础顶标高~4.150柱平面布置图", "column_plan", [("基础顶标高", None), ("4.150", 4.15)]),
            ("基础顶标高～4.150m柱平面定位图", "column_plan", [("基础顶标高", None), ("4.150m", 4.15)]),
            ("承台顶标高~7.750柱平面布置图", "pile_cap_plan", [("承台顶标高", None), ("7.750", 7.75)]),
            ("基础顶标高~±0.000柱平面布置图", "column_plan", [("基础顶标高", None), ("±0.000", 0.0)]),
            ("基础顶标高~标高4.150柱平面布置图", "column_plan", [("基础顶标高", None), ("标高4.150", 4.15)]),
        ):
            with self.subTest(title):
                levels, index = _scopes(_titled("T", title, view_type))
                self.assertEqual(index["T"]["scope_kind"], "closed_vertical_interval")
                self.assertEqual(_scope_levels(levels, index["T"]), ends)
                # the same range written with 至 (which survives normalisation) reads the same
                levels, index = _scopes(_titled("Z", title.replace("~", "至").replace("～", "至"), view_type))
                self.assertEqual(_scope_levels(levels, index["Z"]), ends)

    def test_bare_biaogao_signs_the_number(self) -> None:
        for title, view_type, ends in (
            ("标高-0.050m结构平面图", "structural_plan", [("标高-0.050m", -0.05)]),
            ("标高-0.050m处楼面梁配筋图", "beam_plan", [("标高-0.050m", -0.05)]),
            ("标高-1.500~标高-0.050柱平面布置图", "column_plan", [("标高-1.500", -1.5), ("标高-0.050", -0.05)]),
            ("标高-1.500至标高-0.050m柱平面定位图", "column_plan", [("标高-1.500", -1.5), ("标高-0.050m", -0.05)]),
            ("标高4.150~标高7.750柱平面布置图", "column_plan", [("标高4.150", 4.15), ("标高7.750", 7.75)]),
        ):
            with self.subTest(title):
                levels, index = _scopes(_titled("B", title, view_type))
                self.assertEqual(_scope_levels(levels, index["B"]), ends)

    def test_qualified_biaogao_is_never_a_range_up_to_the_unsigned_number(self) -> None:
        levels, index = _scopes(_titled("Q", "结构标高-0.050m结构平面图", "structural_plan"))
        self.assertNotEqual(index["Q"]["scope_kind"], "closed_vertical_interval")
        self.assertLessEqual({value for _, value in _scope_levels(levels, index["Q"])}, {None, -0.05})

    def test_sign_or_separator_in_the_parser(self) -> None:
        for expression, tokens in (
            ("基础顶标高--0.050", ("基础顶标高", "-0.050")),
            ("基础顶标高-4.150", ("基础顶标高", "4.150")),
            ("基础顶标高-标高-0.050", ("基础顶标高", "标高-0.050")),
            ("标高-1.500-标高-0.050", ("标高-1.500", "标高-0.050")),
            ("标高-0.050m", ("标高-0.050m",)),
            ("结构标高-0.050m", ("结构标高-0.050m",)),
        ):
            with self.subTest(expression):
                self.assertEqual(builder._parse_scope_expression(expression)["level_tokens"], tokens)


@unittest.skipUnless(OFFICIAL_DOCUMENTS.is_dir(), "official structure outputs absent")
class OfficialSetTests(unittest.TestCase):
    """The 33 official sheets: every level but 基础顶面 and 屋面 carries the number of its title."""

    def test_official_levels(self) -> None:
        contexts = builder._load_sheet_contexts(OFFICIAL_DOCUMENTS)
        schedule = builder.collect_storey_height_schedule(OFFICIAL_DOCUMENTS)
        objects, index = builder._build_scope_objects(
            contexts=contexts,
            revision_key="rev",
            building_id="building:rev:b",
            building_key="b",
            context_evidence={str(c["drawing_number"]): builder._source_record_refs(c) for c in contexts},
            document_scope_sources=builder._load_document_scope_sources(OFFICIAL_DOCUMENTS),
            sheet_ranges=schedule.get("sheet_ranges") or (),
            named_storeys=builder._named_storeys_from_schedule(schedule),
        )
        levels = {item["spatial_object_id"]: item for item in objects if item["object_type"] == "Level"}
        named = sorted(level["name"] for level in levels.values() if level.get("elevation") is None)
        numbers = sorted(level["elevation"]["value"] for level in levels.values() if level.get("elevation"))
        self.assertEqual(named, ["基础顶面", "屋面"])
        self.assertEqual(numbers, [-0.05, 4.15, 7.75, 11.5, 12.0, 15.25, 18.85, 30.4, 33.7])
        titled = {
            "170A6": 4.15, "239FD": 7.75, "23D5E": 11.5, "240BF": 15.25, "24420": 18.85, "42685": -0.05,
            "37230": 4.15, "37581": 7.75, "378D2": 11.5, "37C23": 15.25, "37F74": 18.85, "40D92": -0.05,
            "548DB": 12.0,
        }
        for number, value in titled.items():
            self.assertEqual(_scope_levels(levels, index[number]), [(f"标高{value:.3f}m", value)], number)
        self.assertEqual(_scope_levels(levels, index["57C41"]), [("基础顶面", None), ("标高7.750m", 7.75)])
        self.assertEqual(_scope_levels(levels, index["57F92"]), [("标高7.750m", 7.75), ("标高15.250m", 15.25)])
        for number in ("24781", "25A49", "25D9A", "382C5", "582E3", "58634"):
            self.assertEqual(_scope_levels(levels, index[number]), [("屋面", None)], number)
        self.assertNotIn("6D583", index)


if __name__ == "__main__":
    unittest.main()
