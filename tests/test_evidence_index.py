"""Evidence index (X2, cross-sheet design 5.2): statement-scope rules on sentences, a synthetic
four-sheet set, and the official 33-sheet set (design 8.1 X2 row; GX-1 … GX-12, GN-6, GN-7)."""

from __future__ import annotations

import hashlib
import itertools
import os
import re
import subprocess
import sys
import time
import unittest
from pathlib import Path

from cdm_ir.disciplines.structure.extractors.readers.entities import build_sheet, clear_sheet_cache, load_sheet
from cdm_ir.disciplines.structure.extractors.readers.evidence_index import (
    FLAG_DEFAULT_SPLIT,
    FLAG_MEMBER_SPLIT,
    KIND_SHEET_TEXT,
    KIND_TITLE,
    LEVEL_NAME_UNRESOLVED,
    SOURCE_LOOSE,
    SOURCE_NOTE,
    SOURCE_TABLE,
    SOURCE_TITLE,
    TARGET_AMBIGUOUS,
    TARGET_IN_SET,
    TARGET_NOT_IN_SET,
    TARGET_SAME_SHEET,
    TARGET_UNKNOWN,
    TARGET_UNRESOLVED,
    TITLE_LEVEL_UNRESOLVED,
    ProjectEvidence,
    build_project_evidence,
    evidence_from_sheets,
    evidence_input_key,
)
from cdm_ir.disciplines.structure.extractors.readers.statement_scope import (
    NATURE_ABSOLUTE,
    QUALIFIER_APPROX,
    QUALIFIER_EQ,
    QUALIFIER_GE,
    QUALIFIER_LE,
    QUANTITY_ABSOLUTE,
    QUANTITY_ANCHORAGE,
    QUANTITY_COVER,
    QUANTITY_GRADE,
    QUANTITY_IMPERMEABILITY,
    QUANTITY_LEVEL,
    QUANTITY_THICKNESS,
    LevelBound,
    LevelScope,
    ScopeContext,
    classify_target,
    clean_target,
    default_clause_start,
    find_members,
    find_parts,
    find_pointers,
    fold,
    parse_values,
    read_exclusions,
    read_level_scope,
    read_scope,
    topics_of,
)
from cdm_ir.disciplines.structure.extractors.readers.subviews import split_sheet

REPO_ROOT = Path(__file__).resolve().parents[1]
REAL_OUTPUTS = REPO_ROOT / "outputs" / "official-structure"


def read(text: str, context: ScopeContext = ScopeContext(), *, caption: str | None = None):
    """Values and scope of one sentence, read the way the index reads a statement."""

    level, taken = read_level_scope(text)
    values = parse_values(text, ((0, len(text), "T1"),), exclude=taken, column_headers=context.column_headers, caption=caption)
    return values, read_scope(text, values, context, level=level)


def level_ends(level: LevelScope | None):
    """(kind, source, lower m, upper m) of a level scope; None for none."""

    return None if level is None else (level.kind, level.source, level.lower and level.lower.value_m, level.upper and level.upper.value_m)


class ScopeRuleTests(unittest.TestCase):
    """``statement_scope`` on sentences of the set (design 4.1)."""

    def test_grade_and_thickness_bind_to_the_member_written_after_them(self) -> None:
        values, scope = read("基础底设C15级砼垫层100厚,每边外扩100")
        self.assertEqual(
            [(value.quantity, value.number, value.members) for value in values],
            [(QUANTITY_GRADE, 15.0, ("垫层",)), (QUANTITY_THICKNESS, 100.0, ("垫层",))],
        )
        self.assertEqual(scope.members, ("垫层",))
        values, _ = read("地下室底板的混凝土垫层强度等级为C15,厚度为100mm")
        self.assertEqual([(value.quantity, value.members) for value in values],
                         [(QUANTITY_GRADE, ("垫层",)), (QUANTITY_THICKNESS, ("垫层",))])

    def test_two_values_of_one_quantity_keep_their_own_members(self) -> None:
        values, _ = read("柱、剪力墙C40,梁板C35")
        self.assertEqual([(value.text, value.members) for value in values], [("C40", ("柱", "剪力墙")), ("C35", ("梁", "板"))])
        values, _ = read("梁板柱C35")
        self.assertEqual(values[0].members, ("梁", "板", "柱"))

    def test_a_colon_label_is_the_subject_of_its_value(self) -> None:
        values, scope = read("位置详电梯资料(或结合门洞顶过梁设置),电梯井:抗渗等级P6")
        self.assertEqual([(value.text, value.members) for value in values], [("P6", ())])
        self.assertIn("电梯井", scope.parts)

    def test_table_cell_takes_members_from_its_row(self) -> None:
        context = ScopeContext(row_headers=("地下构件", "垫层"), column_headers=("强度等级",), table_cell=True)
        values, scope = read("C15", context)
        self.assertEqual([value.text for value in values], ["C15"])
        self.assertEqual((scope.members, scope.member_source, scope.row_binding), (("垫层",), "row_header", "used"))

    def test_cell_with_its_own_scope_overrides_its_row(self) -> None:
        context = ScopeContext(row_headers=("地下构件", "垫层"), column_headers=("抗渗等级",), table_cell=True)
        values, scope = read("±0.0以下P8仅用于电梯基坑处", context)
        self.assertEqual([(value.quantity, value.number) for value in values], [(QUANTITY_IMPERMEABILITY, 8.0)])
        self.assertEqual(scope.row_binding, "overridden")
        self.assertEqual(scope.members, ())
        self.assertNotIn("垫层", scope.parts)
        self.assertEqual((scope.restriction.marker, scope.restriction.target, scope.restriction.parts), ("仅用于", "电梯基坑处", ("电梯基坑",)))
        self.assertEqual(scope.level.kind, "below")
        self.assertIn("restriction", topics_of("±0.0以下P8仅用于电梯基坑处", values, restricted=True))

    def test_level_bounds(self) -> None:
        level, _ = read_level_scope("标高7.750以上")
        self.assertEqual((level.kind, level.lower.value_m, level.upper), ("above", 7.75, None))
        level, _ = read_level_scope("基础顶面至标高7.750(含标高7.750)")
        self.assertEqual(level.kind, "range")
        self.assertEqual((level.lower.name, level.lower.value_m), ("基础顶面", None))
        self.assertEqual((level.upper.value_m, level.upper.inclusive), (7.75, True))

    def test_spacing_ranges_are_not_level_ranges(self) -> None:
        for text in ("后浇带沿长度方向每隔30m~40m设置一道", "每隔10m~15m的轴线上设置"):
            with self.subTest(text=text):
                self.assertIsNone(read_level_scope(text)[0])

    def test_dash_level_ranges(self) -> None:
        for text in ("标高3.550—7.750之间柱C35", "3.550-7.750柱C35", "-0.050-3.550柱C35"):
            with self.subTest(text=text):
                values, scope = read(text)
                self.assertEqual((scope.level.kind, [value.text for value in values], scope.undetermined), ("range", ["C35"], ()))
        level = read("标高3.550—7.750之间柱C35")[1].level
        self.assertEqual((level.lower.value_m, level.upper.value_m), (3.55, 7.75))
        for text in ("屋面标高见22.500-23.000", "屋面标高为22.500~23.000"):
            with self.subTest(text=text):
                values, scope = read(text)
                self.assertEqual((scope.level, scope.undetermined), (None, ()))
                self.assertEqual([(value.number, value.range_role) for value in values], [(22.5, "low"), (23.0, "high")])
        for text in ("基础顶面-3.550柱C40", "基础顶面-3.55柱C40", "标高3.5-7.750以下柱C35"):
            with self.subTest(text=text):
                values, scope = read(text)
                self.assertEqual((scope.level, scope.undetermined), (None, ("level_phrase_unparsed",)))
        self.assertIsNone(read_level_scope("GB50010-2010")[0])

    def test_a_dash_after_a_level_name_gives_no_bound(self) -> None:
        for text in ("主屋面-22.500以上柱混凝土强度等级为C30", "主屋面 - 22.500以上柱C30", "主屋面-22.50以上柱C30",
                     "基础顶面-3.550以下柱C35", "室外地面-0.450以上柱C30", "基础顶面-3.550以下及7.750以上柱C35"):
            with self.subTest(text=text):
                values, scope = read(text)
                self.assertEqual((scope.level, scope.undetermined), (None, ("level_phrase_unparsed",)))
                self.assertEqual([value.quantity for value in values], [QUANTITY_GRADE])
        for text, kind, value_m in (("主屋面22.500以上柱C30", "above", 22.5), ("主屋面标高-22.500以上柱C30", "above", -22.5),
                                    ("-3.550以下柱C35", "below", -3.55)):
            with self.subTest(text=text):
                level = read(text)[1].level
                self.assertEqual((level.kind, (level.lower or level.upper).value_m), (kind, value_m))

    def test_a_title_level_never_hides_the_texts_own_level_phrase(self) -> None:
        bound = LevelBound("8.350", 8.35, None)
        context = ScopeContext(view_title="标高8.350m处楼面梁配筋图", view_kind="plan",
                               title_level=LevelScope("at", bound, bound, "标高8.350m处", "view_title"))
        for text in ("基础顶面-3.550至7.750柱混凝土强度等级为C35", "主屋面-22.500以上柱混凝土强度等级为C30", "标高3.5-7.750以下柱C35"):
            with self.subTest(text=text):
                scope = read(text, context)[1]
                self.assertEqual((scope.level, scope.undetermined), (None, ("level_phrase_unparsed",)))
        own = read("3.550-7.750柱混凝土强度等级为C30", context)[1]
        self.assertEqual((own.level.source, own.level.lower.value_m, own.level.upper.value_m, own.undetermined), ("text", 3.55, 7.75, ()))
        self.assertIs(read("柱混凝土强度等级为C30", context)[1].level, context.title_level)

    def titled(self) -> ScopeContext:
        bound = LevelBound("8.350", 8.35, None)
        return ScopeContext(view_title="标高8.350m处柱平面图", view_kind="plan",
                            title_level=LevelScope("at", bound, bound, "标高8.350m处", "view_title"))

    def assert_unparsed(self, text: str, context: ScopeContext, grades: int = 1) -> None:
        values, scope = read(text, context)
        self.assertEqual((scope.level, scope.undetermined), (None, ("level_phrase_unparsed",)))
        self.assertEqual([value.quantity for value in values], [QUANTITY_GRADE] * grades)

    def test_a_floor_is_a_level_phrase_that_is_not_read(self) -> None:
        for text in ("四层及以上柱混凝土强度等级为C30", "三层以下柱C35", "1~3层混凝土强度等级为C35", "1-3层混凝土C35", "三至五层混凝土C30",
                     "第三层混凝土C30", "地下一层混凝土强度等级为C35", "二层楼面梁C30", "二层梁C30", "顶层墙体C30", "首层柱C35",
                     "底层框架柱C35", "标准层梁C30", "屋面层梁C30", "屋顶层柱C30", "机房层梁C30", "夹层梁C30", "转换层梁C40"):
            for context in (ScopeContext(), self.titled()):
                with self.subTest(text=text, title=context.view_title):
                    self.assert_unparsed(text, context)
        for text in ("见本层现浇板配筋图", "本层无现浇板", "各层柱C30", "上层钢筋保护层C30", "底层钢筋网片", "第二层钢筋网片", "持力层为2-1层粉质黏土",
                     "地上3层,局部5层", "沥青油毡一层", "每浇筑二层设一道", "双层双向配筋"):
            with self.subTest(text=text):
                self.assertEqual(read(text)[1].undetermined, ())
                self.assertEqual(level_ends(read(text, self.titled())[1].level), ("at", "view_title", 8.35, 8.35))

    def test_a_level_name_without_a_number_is_not_read(self) -> None:
        for text in ("室外地面以下柱混凝土强度等级为C30", "室外地面标高以下柱C30", "室外地坪以下柱C30", "地面以上柱C30", "基础顶面以上柱C35",
                     "基础顶以上柱C35", "基础顶面及以上柱C35", "基础底面以上柱C30", "主屋面以上柱C30", "楼电梯屋面以上柱C30",
                     "嵌固端以下柱C40", "嵌固部位以上柱C40", "地下室顶板以上墙C35"):
            for context in (ScopeContext(), self.titled()):
                with self.subTest(text=text, title=context.view_title):
                    self.assert_unparsed(text, context)

    def test_two_bounds_are_one_range_only_as_its_two_ends(self) -> None:
        for text in ("标高-3.550以上,22.500以下柱混凝土强度等级为C30", "标高-3.550以上至22.500以下柱C30", "标高-3.550以上到22.500以下柱C30",
                     "-3.550以上，22.500以下柱C30", "标高-3.550以上~标高22.500以下柱C30", "标高22.500以下,-3.550以上柱C30"):
            with self.subTest(text=text):
                values, scope = read(text, self.titled())
                self.assertEqual((level_ends(scope.level), scope.undetermined), (("range", "text", -3.55, 22.5), ()))
                self.assertEqual([value.quantity for value in values], [QUANTITY_GRADE])
        level = read("标高-3.550以上,22.500以下(含22.500)柱C30")[1].level
        self.assertEqual(level_ends(level), ("range", "text", -3.55, 22.5))
        self.assertEqual((level.lower.inclusive, level.upper.inclusive, level.text), (None, True, "标高-3.550以上,22.500以下(含22.500)"))
        for text in ("标高22.500以上,-3.550以下柱C30", "标高-3.550以上,标高7.750以上柱C30", "-3.550以上,7.750以上柱C30",
                     "标高7.750以上,7.750以下柱C30", "标高-3.550以上及22.500以下柱C30", "标高-3.550以上,22.500以下,30.000以上柱C30",
                     "标高-3.550至7.750,标高7.750以上柱C30", "标高-3.550至7.750,7.750以上柱C30", "标高7.750以上柱C30,另见标高3.550~7.750",
                     "标高4.150以上,四层以下柱C30", "标高4.150以上,室外地面以下柱C30", "主屋面-22.500以上,30.000以下柱C30",
                     "标高7.750以上,主屋面-22.500以下柱C30"):
            for context in (ScopeContext(), self.titled()):
                with self.subTest(text=text, title=context.view_title):
                    self.assert_unparsed(text, context)
        for text in ("标高-3.550以上柱C30,标高22.500以下梁C35", "3.550-7.750柱C30,7.750-11.500梁C35"):
            with self.subTest(text=text):
                self.assert_unparsed(text, self.titled(), grades=2)
        scope = read("标高7.750以上柱C30,屋面标高为22.500~23.000", self.titled())[1]
        self.assertEqual((level_ends(scope.level), scope.undetermined), (("above", "text", 7.75, None), ()))

    def test_a_cell_or_row_with_a_level_phrase_not_read_takes_no_level(self) -> None:
        values, scope = read("C30", ScopeContext(row_headers=("柱", "四层及以上"), column_headers=("强度等级",), table_cell=True))
        self.assertEqual([value.text for value in values], ["C30"])
        self.assertEqual((scope.level, scope.undetermined, scope.row_binding, scope.members), (None, ("level_phrase_unparsed",), "used", ("柱",)))
        for headers in (("柱", "标高7.750以上", "顶层"), ("柱", "除顶层外"), ("柱", "除标高7.750以上外")):
            with self.subTest(headers=headers):
                scope = read("C30", ScopeContext(row_headers=headers, table_cell=True))[1]
                self.assertEqual((scope.level, scope.undetermined), (None, ("level_phrase_unparsed",)))
        scope = read("顶层C30", ScopeContext(row_headers=("柱", "标高7.750以上"), table_cell=True))[1]
        self.assertEqual((scope.level, scope.undetermined, scope.row_binding, scope.members), (None, ("level_phrase_unparsed",), "overridden", ()))
        scope = read("C40", ScopeContext(row_headers=("上部结构", "基础顶面至标高7.750以下(含标高7.750)"), table_cell=True))[1]
        self.assertEqual((level_ends(scope.level), scope.undetermined, scope.row_binding), (("range", "row_header", None, 7.75), (), "used"))

    def test_a_point_is_the_statement_s_own_level(self) -> None:
        for text, value_m, said in (
            ("标高4.150处的梁C35", 4.15, ["C35"]), ("标高 4.150 m 处的梁C35", 4.15, ["C35"]), ("标高-0.050处的圈梁C35", -0.05, ["C35"]),
            ("标高±0.000处圈梁C35", 0.0, ["C35"]), ("标高4.150处的梁C35,板厚120", 4.15, ["C35", "120"]),
            ("除注明外, 标高4.150处的梁C35", 4.15, ["C35"]), ("说明:标高4.150处的梁C35", 4.15, ["C35"]),
            ("标高4.150处的梁,另详配筋图", 4.15, []), ("标高4.150处的梁C35;配筋见图", 4.15, ["C35"]),
            ("标高4.150处的梁C35。配筋见图", 4.15, ["C35"]), ("标高4.150处的梁C35:配筋见图", 4.15, ["C35"]),
            ("标高4.150处的梁及板C35", 4.15, ["C35"]),
        ):
            for context in (ScopeContext(), self.titled()):
                with self.subTest(text=text, title=context.view_title):
                    values, scope = read(text, context)
                    self.assertEqual((level_ends(scope.level), scope.undetermined, [value.text for value in values]),
                                     (("at", "text", value_m, value_m), (), said))
        level = read("标高4.150处的梁C35")[1].level
        self.assertEqual((level.text, level.lower is level.upper), ("标高4.150处", True))
        scope = read("C35", ScopeContext(row_headers=("梁", "标高4.150处"), table_cell=True))[1]
        self.assertEqual((level_ends(scope.level), scope.undetermined, scope.row_binding), (("at", "row_header", 4.15, 4.15), (), "used"))

    def test_a_point_naming_a_drawing_is_no_level_phrase(self) -> None:
        for text, said in (("标高4.150m处现浇板配筋图", ["4.150"]), (" 标高4.150m处现浇板配筋图", ["4.150"]),
                           ("标高12.000m处吊车梁、车档布置图", ["12.000"]), ("梁配筋详见标高4.150m处板配筋图中所示,梁C35", ["4.150", "C35"]),
                           ("板C30,详见标高4.150m处板配筋图", ["C30", "4.150"]), ("板C30,参照标高4.150m处板配筋图施工", ["C30", "4.150"]),
                           ("以标高4.150m处板配筋图为准,板C30", ["4.150", "C30"]), ("H-0.050处梁C35", ["C35"])):
            with self.subTest(text=text):
                values, scope = read(text, self.titled())
                self.assertEqual((level_ends(scope.level), scope.undetermined, [value.text for value in values]),
                                 (("at", "view_title", 8.35, 8.35), (), said))
                self.assertEqual(read(text)[1].undetermined, ())

    def test_a_point_that_is_no_place_of_its_own_is_not_read(self) -> None:
        for text in ("柱伸至标高4.150处,柱C40", "柱伸到标高4.150处,柱C40", "自标高4.150处柱C40", "从标高4.150处柱C40", "同标高4.150处,梁C35",
                     "梁与标高4.150处的板C35", "标高4.150处至屋面柱C30", "标高4.150处到屋面柱C30", "标高4.150处~屋面柱C30", "标高4.150处起柱C40",
                     "标高4.150处向上柱C30", "标高4.150处向下柱C30", "标高4.150处以上的柱C30", "标高4.150处以下的柱C30", "标高4.150处及以上的柱C30",
                     "标高4.150、11.500处的梁C35", "标高4.150及标高11.500处的梁C35", "标高4.150和标高11.500处的梁C35",
                     "标高4.150m、标高11.500m处的梁C35", "4.150处的梁C35", "做法详见标高4.150处节点,梁C35",
                     "标高-0.050以下及标高4.150处的柱C30", "主屋面-22.500以上,标高4.150处的柱C30",
                     "标高-3.550以上,标高4.150处,7.750以上,11.500以上柱C30"):
            for context in (ScopeContext(), self.titled()):
                with self.subTest(text=text, title=context.view_title):
                    self.assert_unparsed(text, context)
        self.assert_unparsed("此粗框内的KZ自屋面向上伸至标高23.30m处纵筋箍筋同相邻层,箍筋间距100", self.titled(), grades=0)
        for text in ("标高4.150处柱C30,标高8.350处梁C35", "标高4.150处的梁C35,标高7.750以上柱C30"):
            with self.subTest(text=text):
                self.assert_unparsed(text, self.titled(), grades=2)
        scope = read("C30", ScopeContext(row_headers=("柱", "自标高4.150处"), table_cell=True))[1]
        self.assertEqual((scope.level, scope.undetermined), (None, ("level_phrase_unparsed",)))

    def test_a_point_not_in_its_plainest_form_is_not_read(self) -> None:
        for text in (
            "4.150m标高处的梁C35", "标高为4.150处的梁C35", "-0.050处设圈梁,混凝土C35", "±0.000处圈梁C35", "标高4.150处的梁C35见图",
            "板C30,按标高4.150m处板配筋图施工", "按照标高4.150m处板配筋图施工,板C30", "依据标高4.150m处板配筋图执行,板C30",
            "参考标高4.150m处板配筋图中做法施工,板C30", "根据标高4.150m处板配筋图施工,板C30", "楼梯间板配筋按标高4.150m处板配筋图,板C30",
            "板C30(标高4.150m处板配筋图)", "板C30,按标高4.150m处板配筋图", "板C30适用于标高4.150m处板配筋图",
            "板按设计及标高4.150m处板配筋图中所注施工,板C30", "执行标高4.150m处板配筋图中做法,板C30", "柱C35,按标高4.150m处柱平面图施工",
            "主屋面-22.500处柱C30", "基础顶面-3.550处柱C40", "屋面-0.100处板C30", "地面-0.050处板C30", "主屋面+0.500处柱C30",
            "楼面-0.050处板C30", "卫生间楼面-0.050处板C30", "降板-0.050处板C30", "板面-0.100处板C30", "板顶-0.100处板C30",
            "梁顶-0.050处梁C30", "完成面-0.050处板C30", "室外地坪-0.450处板C30", "楼面标高-0.050处板C30", "梁顶标高-0.050处梁C30",
            "标高4.150处-屋面柱C30", "标高4.150处往上柱C30", "标高4.150处上方的柱C30", "标高4.150处下方的柱C30", "标高4.150处的上方柱C30",
            "标高4.150处以外的梁C30", "标高4.150处之外的梁C30", "标高4.150处外的梁C30", "标高4.150处附近的梁C30", "标高4.150处左右的梁C30",
            "标高4.150处周边的梁C30", "标高4.150处及屋面的梁C35", "标高4.150处与屋面的梁C35", "标高4.150处和屋面的梁C35",
            "标高4.150处或屋面的梁C35", "标高4.150处、屋面的梁C35", "标高4.150处 以外的梁C30", "详见,标高4.150处节点,梁C35",
        ):
            for context in (ScopeContext(), self.titled()):
                with self.subTest(text=text, title=context.view_title):
                    self.assert_unparsed(text, context)
        for text, said in (("标高4.150处板厚120详图", ["120"]), ("标高4.150处板配筋图中未注明的板厚为120", ["120"]), ("标高4.150处的梁见图", [])):
            with self.subTest(text=text):
                values, scope = read(text, self.titled())
                self.assertEqual((scope.level, scope.undetermined, [value.text for value in values]), (None, ("level_phrase_unparsed",), said))
        scope = read("C30", ScopeContext(row_headers=("板", "楼面-0.050处"), table_cell=True))[1]
        self.assertEqual((scope.level, scope.undetermined), (None, ("level_phrase_unparsed",)))
        scope = read("标高4.150处除外的梁C30", self.titled())[1]
        self.assertEqual((level_ends(scope.level), scope.undetermined), (("at", "view_title", 8.35, 8.35), ("exclusion:标高4.150处",)))

    def test_default_and_universal_markers(self) -> None:
        _, scope = read("平面图中未特殊注明的现浇板厚均为120")
        self.assertEqual((scope.default_marker, scope.universal), ("未特殊注明", "均"))
        _, scope = read("本工程防水的设计抗渗等级为P8")
        self.assertEqual(scope.universal, "本工程")
        self.assertEqual(read("其余板厚为120")[1].default_marker, "其余")
        for text in ("混凝土应均匀浇筑,C30", "荷载均布,板厚120", "平均板厚120"):
            with self.subTest(text=text):
                self.assertIsNone(read(text)[1].universal)

    def test_markers_govern_their_own_clause_and_the_later_ones(self) -> None:
        text = "顶板,梁混凝土抗渗等级P6,防水等级二级,混凝土采用防水混凝土,其余防水措施与做法参见建筑图"
        values, scope = read(text)
        self.assertIsNone(scope.default_marker)
        self.assertEqual(default_clause_start(text, values), text.index("其余"))
        text = "屋面标高见22.500-23.000,图中未注明的现浇板厚均为120"
        values, scope = read(text)
        self.assertEqual(default_clause_start(text, values), text.index("图中"))
        self.assertIsNone(default_clause_start("图中未注明的现浇板厚均为120", read("图中未注明的现浇板厚均为120")[0]))
        self.assertIsNone(read("梁板混凝土C30,构造柱均设置拉结筋")[1].universal)
        self.assertEqual(read("凡地下室外墙,水池池壁均在迎水面的,其钢筋网片保护层厚度为25mm")[1].universal, "均")
        self.assertEqual(read("混凝土等级C30,本工程抗震设防烈度7度")[1].universal, "本工程")

    def test_excepted_objects_are_out_of_scope(self) -> None:
        _, scope = read("除电梯基坑外,其余筏板混凝土抗渗等级为P6")
        self.assertEqual((scope.parts, scope.members, scope.default_marker), (("筏板",), ("筏板",), "其余"))
        self.assertEqual([(item.text, item.parts) for item in scope.exclusions], [("电梯基坑", ("电梯基坑",))])
        self.assertEqual(scope.undetermined, ("exclusion:电梯基坑",))
        _, scope = read("地下室底板抗渗等级P6(电梯基坑除外)")
        self.assertEqual((scope.parts, scope.undetermined), (("地下室", "底板"), ("exclusion:电梯基坑",)))
        values, scope = read("除柱外,梁板混凝土C30")
        self.assertEqual((values[0].members, scope.members), (("梁", "板"), ("梁", "板")))
        _, scope = read("除电梯基坑外,其余筏板混凝土抗渗等级为P6", ScopeContext(view_title="电梯基坑及集水坑大样"))
        self.assertEqual(scope.parts, ("筏板", "集水坑"))
        _, scope = read("C30(柱除外)", ScopeContext(table_cell=True, row_headers=("梁、柱",)))
        self.assertEqual((scope.row_binding, scope.members), ("used", ("梁",)))
        _, scope = read("120(卫生间除外)", ScopeContext(table_cell=True, row_headers=("卫生间、厨房",)))
        self.assertEqual(scope.rooms, ("厨房",))
        for text in ("除满足基础埋深要求外,尚应满足抗浮要求", "除注明者外,板厚均为120", "注明者除外,板厚均为120",
                     "除电梯基坑处抗渗等级为P8外,其余均为P6"):
            with self.subTest(text=text):
                self.assertEqual(read_exclusions(text), ())
        self.assertEqual(read("除注明者外,板厚均为120")[1].default_marker, "除注明者外")
        self.assertEqual(read("注明者除外,板厚均为120")[1].default_marker, "注明者除外")

    def test_any_excepted_object_is_left_out_and_named(self) -> None:
        values, scope = read("除标高7.750以上外,柱C40")
        self.assertEqual(([value.text for value in values], scope.level, scope.members), (["C40"], None, ("柱",)))
        self.assertEqual(scope.undetermined, ("exclusion:标高7.750以上",))
        for text, excluded in (("除顶层外,其余各层梁混凝土C30", "顶层"), ("除一层外,柱C35", "一层"), ("除厂廊外,柱C40", "厂廊")):
            with self.subTest(text=text):
                _, scope = read(text)
                self.assertEqual(([item.text for item in scope.exclusions], scope.undetermined), ([excluded], (f"exclusion:{excluded}",)))
        _, scope = read("除1~3轴外,板厚120mm")
        self.assertEqual((scope.axes, scope.undetermined), ((), ("exclusion:1~3轴",)))
        _, scope = read("除BPB01外,板厚120mm")
        self.assertEqual((scope.marks, scope.members, scope.undetermined), ((), ("板",), ("exclusion:BPB01",)))
        self.assertEqual(read_exclusions("除注明外,板厚均为120mm"), ())

    def test_an_elevation_placing_the_excepted_object_is_no_value_of_it(self) -> None:
        values, scope = read("除标高-0.050处外,其余板厚180mm")
        self.assertEqual([(value.quantity, value.number) for value in values], [(QUANTITY_THICKNESS, 180.0)])
        self.assertEqual(([item.text for item in scope.exclusions], scope.undetermined),
                         (["标高-0.050处"], ("exclusion:标高-0.050处",)))
        for text, excluded in (("除结构标高-0.050外,柱C40", "结构标高-0.050"), ("除板顶标高4.150部位外,板厚120", "板顶标高4.150部位"),
                               ("除地下室为标高-0.050以下外,其余均为C30", "地下室为标高-0.050以下"),
                               *((f"除标高为-0.050{word}外,其余均为C30", f"标高为-0.050{word}") for word in ("处", "部位", "位置", "范围", "区域"))):
            with self.subTest(text=text):
                self.assertEqual([item.text for item in read_exclusions(text)], [excluded])
        for text in ("除电梯基坑处为P8外,其余均为P6", "除电梯基坑处标高为-5.100外,其余基坑标高为-4.800", "除垫层为C15外,其余均为C30",
                     "除垫层顶为标高-0.100外,其余板厚120"):
            with self.subTest(text=text):
                self.assertEqual(read_exclusions(text), ())

    def test_compound_member_words(self) -> None:
        for text in ("基础垫层C15", "承台垫层C15"):
            with self.subTest(text=text):
                values, scope = read(text)
                self.assertEqual((values[0].members, scope.members), (("垫层",), ("垫层",)))
        _, scope = read("基础顶~-0.050柱C40")
        self.assertEqual((scope.members, scope.parts, scope.level), (("柱",), (), None))
        self.assertEqual(scope.undetermined, ("level_phrase_unparsed",))
        _, scope = read("基础顶面~-0.050柱C40")
        self.assertEqual((scope.level.kind, scope.level.lower.name, scope.level.upper.value_m), ("range", "基础顶面", -0.05))
        self.assertEqual(scope.undetermined, ())

    def test_values_in_long_sentences(self) -> None:
        values, _ = read("钢筋混凝土基础均设置100mm混凝土垫层,基础中钢筋的混凝土保护层厚度自垫层顶面算起,且不小于40mm")
        self.assertEqual([(value.quantity, value.number, value.qualifier, value.members) for value in values], [
            (QUANTITY_THICKNESS, 100.0, QUALIFIER_EQ, ("垫层",)), (QUANTITY_COVER, 40.0, QUALIFIER_GE, ("基础",)),
        ])
        values, _ = read("筏板混凝土C35P6")
        self.assertEqual([(value.quantity, value.number) for value in values], [(QUANTITY_GRADE, 35.0), (QUANTITY_IMPERMEABILITY, 6.0)])
        values, _ = read("100厚C15素混凝土垫层")
        self.assertEqual([(value.quantity, value.number, value.members) for value in values],
                         [(QUANTITY_THICKNESS, 100.0, ("垫层",)), (QUANTITY_GRADE, 15.0, ("垫层",))])
        values, _ = read("板厚h=120mm")
        self.assertEqual([(value.quantity, value.number) for value in values], [(QUANTITY_THICKNESS, 120.0)])
        self.assertEqual(read("板厚h=90:φ6@200,板厚h=100~120:φ8@200")[0], ())

    def test_comparators(self) -> None:
        values, _ = read("混凝土强度等级不大于C25")
        self.assertEqual([(value.quantity, value.number, value.qualifier) for value in values], [(QUANTITY_GRADE, 25.0, QUALIFIER_LE)])
        values, _ = read("防水混凝土结构,迎水面钢筋保护层厚度不应小于 50mm")
        self.assertEqual([(value.quantity, value.number, value.qualifier) for value in values], [(QUANTITY_COVER, 50.0, QUALIFIER_GE)])

    def test_numbers_of_a_condition_are_no_values(self) -> None:
        self.assertEqual(read("混凝土强度等级不大于C25时,表中保护层厚度数值应增加5mm")[0], ())
        text = "当板厚≥150时,板厚150"
        values, _ = read(text)
        start = text.rindex("150")
        self.assertEqual([(value.quantity, value.number, value.span) for value in values], [(QUANTITY_THICKNESS, 150.0, (start, start + 3))])

    def test_text_is_folded_first(self) -> None:
        for minus in ("\u2212", "\uff0d", "\u2013"):
            with self.subTest(minus=minus):
                level, _ = read_level_scope(f"标高{minus}3.100以下")
                self.assertEqual((level.kind, level.upper.value_m), ("below", -3.1))
                values = parse_values(f"基础底标高{minus}3.100", ((0, 10, "T1"),))
                self.assertEqual([(value.quantity, value.number) for value in values], [(QUANTITY_LEVEL, -3.1)])
        self.assertEqual(fold("标高\u22123.100\uff5e"), "标高-3.100~")
        values, _ = read("室内地面绝对标高为4.700m")
        self.assertEqual([(value.quantity, value.number, value.nature) for value in values], [(QUANTITY_ABSOLUTE, 4.7, NATURE_ABSOLUTE)])

    def test_a_header_gives_a_bare_number_its_quantity(self) -> None:
        values = parse_values("15", ((0, 2, "T1"),), column_headers=("保护层厚度c(mm)",))
        self.assertEqual([(value.quantity, value.number, value.basis) for value in values], [(QUANTITY_COVER, 15.0, "column_header")])
        values = parse_values("40d", ((0, 3, "T1"),), caption="2.受拉钢筋基本锚固长度Lab")
        self.assertEqual([value.quantity for value in values], [QUANTITY_ANCHORAGE])
        self.assertEqual(parse_values("15", ((0, 2, "T1"),)), ())

    def test_a_header_gives_its_comparator(self) -> None:
        values = parse_values("C30", ((0, 3, "T1"),), column_headers=("最低强度等级",))
        self.assertEqual([(value.quantity, value.qualifier) for value in values], [(QUANTITY_GRADE, QUALIFIER_GE)])
        values = parse_values("20", ((0, 2, "T1"),), column_headers=("最小保护层厚度(mm)",))
        self.assertEqual([(value.quantity, value.number, value.qualifier) for value in values], [(QUANTITY_COVER, 20.0, QUALIFIER_GE)])
        values = parse_values("C30", ((0, 3, "T1"),), column_headers=("强度等级",))
        self.assertEqual([value.qualifier for value in values], [QUALIFIER_EQ])

    def test_thickness_is_not_read_from_cover_or_soil_ranges(self) -> None:
        for text in ("混凝土强度等级不大于C25时,表中保护层厚度数值应增加5mm", "基础保护层厚度为40", "挖除300mm~400mm厚原状土层"):
            with self.subTest(text=text):
                values, _ = read(text)
                self.assertFalse([value for value in values if value.quantity == QUANTITY_THICKNESS])
        self.assertNotIn(QUANTITY_THICKNESS, topics_of("保护层厚度数值应增加5mm"))

    def test_a_range_is_never_read_as_one_of_its_ends(self) -> None:
        cases = {
            "板厚100-120mm": (QUANTITY_THICKNESS, ("板",), 100.0, 120.0),
            "板厚为100至120mm": (QUANTITY_THICKNESS, ("板",), 100.0, 120.0),
            "板厚100~120mm": (QUANTITY_THICKNESS, ("板",), 100.0, 120.0),
            "卫生间板厚h=100到120": (QUANTITY_THICKNESS, ("板",), 100.0, 120.0),
            "100-120厚现浇板": (QUANTITY_THICKNESS, ("现浇板",), 100.0, 120.0),
            "100至150mm混凝土垫层": (QUANTITY_THICKNESS, ("垫层",), 100.0, 150.0),
            "梁保护层厚度为20mm~25mm": (QUANTITY_COVER, ("梁",), 20.0, 25.0),
            "柱保护层30-35mm": (QUANTITY_COVER, ("柱",), 30.0, 35.0),
        }
        for text, (quantity, members, low, high) in cases.items():
            with self.subTest(text=text):
                values, _ = read(text)
                self.assertEqual([(value.quantity, value.number, value.range_role, value.qualifier, value.members) for value in values],
                                 [(quantity, low, "low", QUALIFIER_EQ, members), (quantity, high, "high", QUALIFIER_EQ, members)])
        values, _ = read("板厚100-120mm")
        self.assertEqual([(value.text, value.span) for value in values], [("100", (2, 5)), ("120mm", (6, 11))])
        for text in ("100至120厚", "厚度100-120mm", "保护层厚度为20mm~25mm", "保护层20mm-25", "保留300mm~400mm厚原状土层",
                     "再铺30~50mm厚的1:1水泥砂浆", "板厚120~150:φ8@200", "板厚h=100-120:φ8@200"):
            with self.subTest(text=text):
                values, _ = read(text)
                self.assertEqual([value for value in values if value.quantity in (QUANTITY_THICKNESS, QUANTITY_COVER)], [])
        values, _ = read("100mm厚,板厚120")
        self.assertEqual([(value.number, value.range_role) for value in values], [(100.0, None), (120.0, None)])
        values, _ = read("100-120厚现浇板,梁C30")
        self.assertEqual([value.members for value in values], [("现浇板",), ("现浇板",), ("梁",)])
        values, _ = read("楼板厚度100-120mm,屋面板厚度120-150mm,C30")
        self.assertEqual([(value.number, value.range_role, value.members) for value in values], [
            (100.0, "low", ("楼板",)), (120.0, "high", ("楼板",)), (120.0, "low", ("屋面板",)), (150.0, "high", ("屋面板",)),
            (30.0, None, ("屋面板",)),
        ])

    def test_absolute_elevations(self) -> None:
        values, _ = read("此标高相当于85高程约1.600m")
        self.assertEqual([(value.quantity, value.number, value.qualifier) for value in values], [(QUANTITY_ABSOLUTE, 1.6, QUALIFIER_APPROX)])
        values, _ = read("降水至基坑底部最低高程500mm以下")
        self.assertFalse([value for value in values if value.quantity == QUANTITY_ABSOLUTE])

    def test_level_values_carry_their_nature(self) -> None:
        values, _ = read("结构标高:现浇板面结构标高4.150")
        self.assertEqual([(value.quantity, value.number) for value in values], [(QUANTITY_LEVEL, 4.15)])

    def test_words_that_are_not_members_or_parts(self) -> None:
        cases = {
            "施工高度50m及以上的建筑幕墙安装工程": (),
            "连墙件必须随脚手架逐层拆除": (),
            "平板式振动器振捣密实": (),
            "江苏省房屋建筑和市政基础设施工程危险性较大的分部分项工程安全管理实施细则": (),
            "无梁楼盖结构地下室顶板上的土方回填工程": ("顶板",),
        }
        for text, members in cases.items():
            with self.subTest(text=text):
                self.assertEqual(tuple(dict.fromkeys(word for word, _, _ in find_members(text))), members)
                self.assertEqual(read(text)[1].members, members)
        self.assertEqual(find_parts("基础顶面至标高7.750"), ())

    def test_the_verb_after_a_target_is_no_part_of_it(self) -> None:
        verbs = ("布设", "预留", "预埋", "留设", "埋设", "安装", "实施")
        for name, target in (("电梯工艺图设置", "电梯工艺图"), ("工艺要求设置", "工艺"), ("电梯工艺图要求设置", "电梯工艺图"),
                             *((f"电梯工艺图{verb}", "电梯工艺图") for verb in verbs)):
            with self.subTest(name=name):
                self.assertEqual(clean_target(name), target)
        for name in ("施工图", "建筑施工图", "结构施工图", "单体设计", "设置"):
            with self.subTest(name=name):
                self.assertEqual(clean_target(name), name)
        self.assertEqual([(mention.word, mention.target, mention.kind) for mention in find_pointers("挑翼按工艺要求设置")],
                         [("按", "工艺", "other_discipline")])

    def test_target_kinds(self) -> None:
        cases = {
            "结施-01": "drawing_number",
            "06/33": "drawing_number",
            "施工总说明": "general_notes",
            "建筑图": "other_discipline",
            "22G101-3-94": "atlas",
            "苏02-2019-50页": "atlas",
            "桩基础工程说明": "missing_document",
            "下表": "same_sheet",
            "本图大样1": "same_sheet",
            "本层现浇板配筋图": "same_level_slab_plan",
            "柱配筋表": "column_schedule",
            "单体设计": "external_document",
            "标准层梁配筋图": "missing_document",
            "标准楼层结构平面图": "missing_document",
            "国家标准": "standard",
        }
        for name, kind in cases.items():
            with self.subTest(name=name):
                self.assertEqual(classify_target(name)[0], kind)
        for name in ("各层结构平面图", "各楼层梁配筋图", "该层板配筋图", "该楼层板配筋图", "相应楼层梁配筋图", "相应层梁配筋图", "相应的楼层梁配筋图"):
            with self.subTest(name=name):
                self.assertEqual(clean_target(name), name)
                self.assertEqual([mention.target for mention in find_pointers(f"梁配筋详见{name}")], [name])
        cleaned = [clean_target(name) for name in ("各专业图纸", "该图集", "该大样", "相应的施工图", "相应施工图")]
        self.assertEqual(cleaned, ["专业图纸", "该图集", "大样", "施工图", "施工图"])

    def test_pointers_in_text(self) -> None:
        cases = {
            "外墙墙体施工缝做法详施工总说明": ["施工总说明"],
            "集水坑及基坑位置详见建筑图,做法详见22G101-3-94": ["建筑图", "22G101-3-94"],
            "屋面标高见22.500-23.000": [],
            "参照现场尺寸作相应调整": [],
            "外墙墙体施工缝做法详见结施-01": ["结施-01"],
            "以现场实测为准": [],
            "图中未给出配筋的梁详见“梁配筋补充表”": ["梁配筋补充表"],
        }
        for text, targets in cases.items():
            with self.subTest(text=text):
                self.assertEqual([mention.target for mention in find_pointers(text)], targets)
        self.assertEqual((clean_target("详见结施-01"), clean_target("图中"), clean_target("平面图中")), ("结施-01", "图中", "平面图"))


# ---------------------------------------------------------------- synthetic sheets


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

    def polyline(self, points, layer: str = "0", *, closed: bool = False) -> str:
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        geometry = {"points": [list(p) for p in points], "closed": closed, "bulges": [0.0] * len(points)}
        return self._add("LWPOLYLINE", "polyline", layer, (min(xs), min(ys), max(xs), max(ys)), geometry=geometry)

    def rect(self, x0: float, y0: float, x1: float, y1: float, layer: str = "0") -> str:
        return self.polyline([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], layer, closed=True)

    def circle(self, cx: float, cy: float, r: float, layer: str = "AXIS-DIM") -> str:
        return self._add("CIRCLE", "circle", layer, (cx - r, cy - r, cx + r, cy + r), geometry={"center": [cx, cy], "radius": r})

    def text(self, value: str, x: float, y: float, height: float, layer: str = "0", *, horiz: int = 0, vert: int = 0) -> str:
        label = {"text": value, "origin": [x, y], "horiz": horiz, "vert": vert, "rotation": 0.0, "height": height}
        box = (x, y, x + height * len(value), y + height)
        return self._add("TEXT", "text", layer, box, text={"content": value, "height": height}, draw_ops=[{"op": "label", "label": label}])

    def index(self, revision: str | None = "fixture") -> dict:
        found = {"frame_bbox": [0.0, 0.0, 1189.0, 841.0]}
        if revision:
            found["artifact_fingerprint"] = f"{revision}-{self.drawing_id}"
        return found

    def sheet(self, revision: str | None = "fixture"):
        return build_sheet(self.drawing_id, self.rows, index=self.index(revision), formal_number=self.formal_number, title=self.sheet_title)


class FakePort:
    """Serves drawn sheets as a sheet port; rows of ``broken`` sheets cannot be read."""

    _tokens = itertools.count(1)

    def __init__(self, draws: list[Draw], broken: tuple[str, ...] = ()) -> None:
        self.draws = {draw.drawing_id: draw for draw in draws}
        self.broken = frozenset(broken)
        self.token = next(self._tokens)

    def drawing_ids(self) -> list[str]:
        return list(self.draws)

    def resolve_drawing_id(self, drawing_id: str) -> str | None:
        return drawing_id if drawing_id in self.draws else None

    def cache_token(self, drawing_id: str):
        return ("fake-port", self.token, drawing_id) if drawing_id in self.draws else None

    def drawing_info(self, drawing_id: str) -> dict:
        draw = self.draws[drawing_id]
        return {"number": draw.formal_number, "title": draw.sheet_title}

    def sheet_index(self, drawing_id: str) -> dict:
        return self.draws[drawing_id].index()

    def iter_entity_rows(self, drawing_id: str):
        if drawing_id in self.broken:
            raise ValueError("truncated rows")
        return iter(self.draws[drawing_id].rows)

    def sheet_context(self, drawing_id: str) -> dict:
        return {}


def draw_plan(d: Draw, title: str, notes: tuple[str, ...] = ()) -> tuple[str, list[str]]:
    """A 3 × 3 axis plan with a title and a 说明 block below it."""

    ox, oy = 150.0, 330.0
    xs = [("1", 0.0), ("2", 60.0), ("3", 120.0)]
    ys = [("A", 0.0), ("B", 60.0), ("C", 150.0)]
    left, right, bottom, top = ox, ox + 120, oy, oy + 150
    for label, x in xs:
        d.line(ox + x, bottom - 10, ox + x, top + 10, "AXIS")
        d.circle(ox + x, top + 44, 4)
        d.text(label, ox + x, top + 44, 4.4, "AXIS-DIM", horiz=1, vert=2)
        d.line(ox + x, top + 40, ox + x, top + 12, "AXIS-DIM")
    for label, y in ys:
        d.line(left - 10, oy + y, right + 10, oy + y, "AXIS")
        d.circle(left - 44, oy + y, 4)
        d.text(label, left - 44, oy + y, 4.4, "AXIS-DIM", horiz=1, vert=2)
        d.line(left - 40, oy + y, left - 12, oy + y, "AXIS-DIM")
    title_handle = d.text(title, ox, oy - 50, 8)
    d.polyline([(ox - 2, oy - 54), (ox + 8 * len(title) + 40, oy - 54)], "图名底线")
    d.text("1:100", ox + 8 * len(title) + 6, oy - 50, 8)
    handles = []
    if notes:
        handles.append(d.text("说明:", ox, oy - 72, 4.5, "SM"))
        for position, value in enumerate(notes):
            handles.append(d.text(value, ox, oy - 80 - 8 * position, 4.5, "SM"))
    return title_handle, handles


FLOOR_NAMES = (
    "标准层梁配筋图", "负一层顶板配筋图", "B1层顶板配筋图", "夹层梁配筋图", "屋顶层梁配筋图", "屋顶梁配筋图", "出屋面梁配筋图",
    "楼层结构平面图", "各层结构平面图", "各层梁配筋图", "相应楼层梁配筋图", "对应楼层梁配筋图", "相邻层梁配筋图", "屋顶结构平面图",
)
"""Names of a floor's drawings (round-3 confirmation): never ``not_in_set``."""


def synthetic_sheets() -> tuple[list, dict[str, str]]:
    draws, made = synthetic_draws()
    return [draw.sheet() for draw in draws], made


def synthetic_draws(impermeability: str = "P8") -> tuple[list[Draw], dict[str, str]]:
    made: dict[str, str] = {}

    notes = Draw("N0001", "01/09", "结构设计总说明")
    made["notes_title"] = notes.text("结构设计总说明", 300, 790, 8)
    notes.polyline([(298, 786), (420, 786)], "图名底线")
    made["section"] = notes.text("(一)主要结构材料", 60, 762, 3.5)
    made["caption"] = notes.text("1.混凝土强度等级", 64, 755, 3.5)
    xs = (64.0, 124.0, 174.0, 254.0)
    ys = (745.0, 733.0, 721.0, 709.0)
    for y in ys:
        notes.line(xs[0], y, xs[-1], y)
    for x in xs:
        notes.line(x, ys[-1], x, ys[0])
    cells = [["构件部位", "强度等级", "抗渗等级"], ["垫层", "C15", "/"], ["基础", "C35", "P6仅用于水池处"]]
    for r, row in enumerate(cells):
        for c, value in enumerate(row):
            made[f"r{r}c{c}"] = notes.text(value, xs[c] + 2, ys[r + 1] + 4, 3.5)
    made["section2"] = notes.text("(二)其他", 60, 700, 3.5)
    made["p8"] = notes.text(f"1.本工程防水的设计抗渗等级为{impermeability}.", 64, 693, 3.5)
    made["slab"] = notes.text("2.未注明的现浇板厚均为120mm,详见施工总说明.", 64, 686, 3.5)
    made["pit"] = notes.text("3.集水坑位置详见建筑图.", 64, 679, 3.5)

    slab = Draw("S0001", "02/09", "标高4.150m处现浇板配筋图")
    made["slab_title"], slab_notes = draw_plan(slab, "标高4.150m处现浇板配筋图", (
        "1.结构标高:现浇板面结构标高4.150;平面图中未特殊注明的现浇板厚均为120.",
        "2.1-2轴楼梯间板厚均为150.",
    ))
    made["slab_note1"], made["slab_note2"] = slab_notes[1], slab_notes[2]
    made["room"] = slab.text("卫生间", 228, 400, 3.5)

    beam = Draw("B0001", "03/09", "标高4.150m处楼面梁配筋图")
    made["beam_title"], beam_notes = draw_plan(beam, "标高4.150m处楼面梁配筋图", (
        "1.填充墙内构造柱的设置见本层现浇板配筋图.",
        "2.图中未给出配筋的梁详见“梁配筋补充表”.",
    ))
    made["beam_note"], made["beam_note2"] = beam_notes[1], beam_notes[2]
    made["beam_table"] = beam.text("梁配筋补充表(一)", 300, 430, 5)

    detail = Draw("D0001", "04/09", "基础详图")
    detail.text("电梯基坑大样", 200, 300, 6)
    detail.polyline([(198, 296), (300, 296)], "图名底线")
    detail.text("1:30", 280, 300, 6)
    detail.rect(200, 320, 320, 420, "0")
    made["loose"] = detail.text("混凝土:C35;抗渗等级:P8", 210, 430, 3.5)
    made["label1"] = detail.text("C35", 330, 360, 3.5)
    made["label2"] = detail.text("C35", 330, 330, 3.5)
    return [notes, slab, beam, detail], made


class SyntheticSetTests(unittest.TestCase):
    """Four sheets: general notes with a strength table, a slab plan, a beam plan, a detail."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.sheets, cls.made = synthetic_sheets()
        cls.evidence = evidence_from_sheets(cls.sheets)

    def one(self, key: str, drawing: str):
        found = self.evidence.statements_with_handle(self.made[key], drawing)
        self.assertEqual(len(found), 1, [statement.statement_id for statement in found])
        return found[0]

    def test_sources_and_ids(self) -> None:
        counts = {kind: len(self.evidence.statements(source_kind=kind)) for kind in (SOURCE_NOTE, SOURCE_TABLE, SOURCE_TITLE, SOURCE_LOOSE)}
        self.assertEqual(counts, {SOURCE_NOTE: 11, SOURCE_TABLE: 3, SOURCE_TITLE: 4, SOURCE_LOOSE: 3})
        for statement in self.evidence.all_statements:
            self.assertRegex(statement.statement_id, rf"^st:{statement.drawing_id}:{statement.handles[0]}(~\d+)?$")
        self.assertEqual(self.one("p8", "01/09").statement_id, f"st:N0001:{self.made['p8']}")

    def test_notes_carry_their_heading(self) -> None:
        statement = self.one("p8", "01/09")
        self.assertEqual((statement.text, statement.heading, statement.item), ("本工程防水的设计抗渗等级为P8", "(二)其他", "1"))
        self.assertEqual(statement.scope.universal, "本工程")
        self.assertEqual(statement.tier, "project")

    def test_table_cells_with_row_and_column_headers(self) -> None:
        cell = self.one("r1c1", "01/09")
        self.assertEqual((cell.source_kind, cell.text, cell.scope.members), (SOURCE_TABLE, "C15", ("垫层",)))
        self.assertEqual((cell.table.caption.text, cell.table.caption.handles), ("1.混凝土强度等级", (self.made["caption"],)))
        self.assertEqual(cell.heading, "1.混凝土强度等级")
        self.assertEqual([header.text for header in cell.table.row_headers], ["垫层"])
        self.assertEqual([header.text for header in cell.table.column_headers], ["强度等级"])
        self.assertIn(self.made["r1c0"], cell.table.context_handles)
        self.assertIn(cell, self.evidence.statements_with_handle(self.made["r1c0"], "01/09", include_context=True))
        self.assertEqual(self.evidence.statements_with_handle(self.made["r1c0"], "01/09"), ())
        for key in ("r0c0", "r0c1", "r0c2", "r1c0", "r2c0", "r1c2"):
            self.assertEqual(self.evidence.statements_with_handle(self.made[key], "01/09"), (), key)

    def test_a_restricted_cell_is_not_bound_to_its_row(self) -> None:
        cell = self.one("r2c2", "01/09")
        self.assertEqual([value.text for value in cell.values], ["P6"])
        self.assertEqual((cell.scope.row_binding, cell.scope.members), ("overridden", ()))
        self.assertEqual(cell.scope.restriction.parts, ("水池",))
        self.assertNotIn("基础", cell.scope.parts)
        self.assertEqual(cell.table.row_labels, ())

    def test_pointers_resolve_inside_and_outside_the_set(self) -> None:
        statement = self.one("slab", "01/09")
        self.assertEqual([(p.target, p.status, p.formal_numbers) for p in statement.pointers], [("施工总说明", TARGET_IN_SET, ("01/09",))])
        self.assertIsNotNone(statement.scope.default_marker)
        statement = self.one("pit", "01/09")
        self.assertEqual([(p.target, p.status) for p in statement.pointers], [("建筑图", TARGET_NOT_IN_SET)])
        statement = self.one("beam_note", "03/09")
        self.assertEqual([(p.target, p.status, p.formal_numbers) for p in statement.pointers], [("本层现浇板配筋图", TARGET_IN_SET, ("02/09",))])
        self.assertEqual(self.evidence.targets("本图", from_drawing="02/09").status, TARGET_SAME_SHEET)
        self.assertEqual(self.evidence.targets("施工总说明").formal_numbers, ("01/09",))

    def test_a_name_written_on_the_pointing_sheet_is_same_sheet(self) -> None:
        statement = self.one("beam_note2", "03/09")
        self.assertEqual(
            [(p.target, p.status, p.kind, p.formal_numbers, p.target_handles) for p in statement.pointers],
            [("梁配筋补充表", TARGET_SAME_SHEET, KIND_SHEET_TEXT, ("03/09",), (self.made["beam_table"],))],
        )
        elsewhere = self.evidence.targets("梁配筋补充表")
        self.assertEqual((elsewhere.status, elsewhere.formal_numbers, elsewhere.reason), (TARGET_IN_SET, ("03/09",), "text_on_another_sheet"))
        draws, _ = synthetic_draws()
        draws[3].text("地下室部分构件的梁配筋补充表由施工单位另行整理归档", 210, 500, 3.5)
        sentence = evidence_from_sheets([draw.sheet() for draw in draws]).targets("梁配筋补充表", from_drawing="04/09")
        self.assertEqual((sentence.status, sentence.formal_numbers, sentence.reason), (TARGET_IN_SET, ("03/09",), "text_on_another_sheet"))

    def test_names_matched_to_titles(self) -> None:
        cases = {
            "标高4.150m处现浇板配筋图": (TARGET_IN_SET, ("02/09",), "title"),
            "基础详图": (TARGET_IN_SET, ("04/09",), "title"),
            "楼面梁配筋图": (TARGET_IN_SET, ("03/09",), "title_loose"),
            "电梯基坑大样详图": (TARGET_IN_SET, ("04/09",), "title_loose"),
            "配筋图": (TARGET_AMBIGUOUS, ("02/09", "03/09"), "title_loose"),
        }
        for name, expected in cases.items():
            with self.subTest(name=name):
                found = self.evidence.targets(name)
                self.assertEqual((found.status, found.formal_numbers, found.reason), expected)
                self.assertEqual(found.kind, KIND_TITLE)
        self.assertEqual(self.evidence.targets("标高4.150m处楼面梁配筋图", from_drawing="03/09").status, TARGET_SAME_SHEET)
        among = self.evidence.targets("配筋图", from_drawing="02/09")
        self.assertEqual((among.status, among.formal_numbers, among.reason), (TARGET_AMBIGUOUS, ("02/09", "03/09"), "title_loose"))

    def test_names_found_nowhere(self) -> None:
        for name in ("图", "表", "说明", "附图", "图纸"):
            with self.subTest(name=name):
                found = self.evidence.targets(name)
                self.assertEqual((found.status, found.kind, found.reason), (TARGET_UNKNOWN, "unknown", "generic_name"))
        self.assertEqual(self.evidence.targets("图中", from_drawing="02/09").formal_numbers, ("02/09",))
        self.assertEqual(self.evidence.targets("桩基详图").reason, "name_too_generic")
        self.assertEqual(self.evidence.targets("水池").reason, "on_no_list")
        for name in ("桩基础工程说明", "桩位平面图", "人防施工图"):
            with self.subTest(name=name):
                found = self.evidence.targets(name)
                self.assertEqual((found.status, found.kind, found.reason), (TARGET_NOT_IN_SET, "missing_document", "named_document_not_in_set"))
        for name, reason in (("二层梁配筋图", "floor_named"), ("本层梁平法施工图", "floor_named"), ("基础平面图", "subject_named_in_set"),
                             ("梁平法施工图", "subject_too_generic"), ("现浇板施工图", "subject_named_in_set")):
            with self.subTest(name=name):
                found = self.evidence.targets(name, from_drawing="03/09")
                self.assertEqual((found.status, found.kind, found.reason), (TARGET_UNKNOWN, "unknown", reason))
        self.assertEqual(self.evidence.targets("水池平面图").reason, "named_document_not_in_set")
        unregistered = Draw("X0001", "05/09", "水池结构详图").sheet()
        evidence = evidence_from_sheets([*self.sheets, unregistered], skeleton=self.evidence.skeleton)
        self.assertEqual(evidence.targets("水池平面图").reason, "subject_named_in_set")

    def test_a_sentence_of_two_ranges_is_cut_after_each_range(self) -> None:
        draws, _ = synthetic_draws()
        extra = Draw("S0002", "05/09", "标高8.350m处现浇板配筋图")
        draw_plan(extra, "标高8.350m处现浇板配筋图", ("1.楼板厚度100-120mm,屋面板厚度120-150mm.",))
        evidence = evidence_from_sheets([draw.sheet() for draw in (*draws, extra)])
        notes = evidence.statements(drawing_id="S0002", source_kind=SOURCE_NOTE)
        self.assertEqual([(s.text, s.flags, [(v.number, v.range_role, v.members) for v in s.values]) for s in notes], [
            ("楼板厚度100-120mm", (FLAG_MEMBER_SPLIT,), [(100.0, "low", ("楼板",)), (120.0, "high", ("楼板",))]),
            ("屋面板厚度120-150mm", (FLAG_MEMBER_SPLIT,), [(120.0, "low", ("屋面板",)), (150.0, "high", ("屋面板",))]),
        ])

    def test_floor_names_are_never_out_of_the_set(self) -> None:
        for name in FLOOR_NAMES:
            with self.subTest(name=name):
                found = self.evidence.targets(name)
                self.assertEqual((found.status, found.kind, found.reason), (TARGET_UNKNOWN, "unknown", "floor_named"))
        roof = self.evidence.targets("钢结构屋顶详图")
        self.assertEqual((roof.status, roof.reason), (TARGET_NOT_IN_SET, "named_document_not_in_set"))
        draws, _ = synthetic_draws()
        extra = Draw("B0002", "05/09", "标高8.350m处楼面梁配筋图")
        draw_plan(extra, "标高8.350m处楼面梁配筋图", tuple(f"{n}.本图中梁的配筋详见{name}." for n, name in enumerate(FLOOR_NAMES, 1)))
        evidence = evidence_from_sheets([draw.sheet() for draw in (*draws, extra)])
        pointers = [pointer for statement in evidence.statements(drawing_id="B0002") for pointer in statement.pointers]
        self.assertEqual([(p.target, p.status, p.kind) for p in pointers], [(name, TARGET_UNKNOWN, "unknown") for name in FLOOR_NAMES])
        self.assertEqual({evidence.targets(p.target, from_drawing="05/09").reason for p in pointers}, {"floor_named"})

    def test_names_of_document_words_only_name_no_one_drawing(self) -> None:
        for name, sheet in (("结构设计说明", None), ("结构设计说明", "02/09"), ("结构施工图", None), ("结构布置图", "03/09"), ("施工图", None)):
            with self.subTest(name=name, sheet=sheet):
                found = self.evidence.targets(name, from_drawing=sheet)
                self.assertEqual((found.status, found.kind, found.reason), (TARGET_UNKNOWN, "unknown", "generic_name"))
        draws, _ = synthetic_draws()
        draws[2].text("结构施工图", 300, 460, 5)
        evidence = evidence_from_sheets([draw.sheet() for draw in draws])
        for sheet in ("03/09", "02/09", None):
            with self.subTest(sheet=sheet):
                self.assertEqual(evidence.targets("结构施工图", from_drawing=sheet).reason, "generic_name")
        draws.append(Draw("X0002", "05/09", "结构设计说明"))
        evidence = evidence_from_sheets([draw.sheet() for draw in draws])
        exact = evidence.targets("结构设计说明")
        self.assertEqual((exact.status, exact.formal_numbers, exact.reason), (TARGET_IN_SET, ("05/09",), "title"))

    def test_targets_by_drawing_number(self) -> None:
        for name in ("结施-02", "结施02", "详见结施-02", "02/09"):
            with self.subTest(name=name):
                found = self.evidence.targets(name)
                self.assertEqual((found.status, found.kind, found.formal_numbers), (TARGET_IN_SET, "drawing_number", ("02/09",)))
        self.assertEqual(self.evidence.targets("结施-12").status, TARGET_UNRESOLVED)
        self.assertEqual(self.evidence.targets("结施-02", from_drawing="02/09").status, TARGET_SAME_SHEET)

    def test_a_drawing_number_two_sheets_carry_is_unresolved(self) -> None:
        draws, _ = synthetic_draws()
        draws[3].formal_number = "03/09"
        evidence = evidence_from_sheets([draw.sheet() for draw in draws])
        for name in ("结施-03", "03/09"):
            with self.subTest(name=name):
                found = evidence.targets(name)
                self.assertEqual((found.status, found.reason, found.formal_numbers), (TARGET_UNRESOLVED, "number_not_unique", ()))

    def test_room_labels_are_plan_texts(self) -> None:
        labels = self.evidence.room_labels("卫生间")
        self.assertEqual([(label.formal_number, label.handles, label.text) for label in labels], [("02/09", (self.made["room"],), "卫生间")])
        self.assertEqual(self.evidence.room_labels("卫生间处"), labels)
        self.assertEqual(self.evidence.room_labels("楼梯间"), ())
        for text in ("标高4.150m处现浇板配筋图", "2.1-2轴楼梯间板厚均为150.", "说明:"):
            with self.subTest(text=text):
                self.assertEqual(self.evidence.room_labels(text), ())

    def test_an_index_without_the_sheets_texts_knows_no_rooms_and_no_complete_set(self) -> None:
        bare = ProjectEvidence(
            fingerprint=self.evidence.fingerprint, skeleton=self.evidence.skeleton, all_statements=self.evidence.all_statements,
            view_entries=self.evidence.view_entries, sheets=self.evidence.sheets,
        )
        self.assertIsNone(bare.room_labels("卫生间"))
        self.assertEqual(bare.targets("桩基础工程说明").reason, "set_incomplete")
        found = bare.targets("施工总说明")
        self.assertEqual((found.status, found.formal_numbers, found.reason), (TARGET_AMBIGUOUS, ("01/09",), "set_incomplete"))
        self.assertEqual(bare.targets("结施-02").status, TARGET_IN_SET)

    def test_axis_labels_no_frame_has_are_undetermined(self) -> None:
        self.assertFalse(self.evidence.skeleton.frames)
        statement = self.one("slab_note2", "02/09")
        self.assertEqual([(axis.labels, axis.status) for axis in statement.scope.axes], [(("1", "2"), "unknown_labels")])
        self.assertEqual(statement.scope.undetermined, ("axis_labels_unknown:1-2",))

    def test_unreadable_sheets_are_listed_and_leave_names_unknown(self) -> None:
        draws, _ = synthetic_draws()
        evidence = build_project_evidence(FakePort(draws, broken=("D0001",)))
        self.assertEqual(evidence.missing_sheets, (("D0001", "SheetCorrupt"),))
        self.assertEqual([sheet.formal_number for sheet in evidence.sheets], ["01/09", "02/09", "03/09"])
        found = evidence.targets("桩基础工程说明")
        self.assertEqual((found.status, found.kind, found.reason), (TARGET_UNKNOWN, "unknown", "set_incomplete"))
        self.assertEqual(evidence.targets("建筑图").status, TARGET_NOT_IN_SET)
        self.assertNotEqual(evidence.input_key, self.evidence.input_key)
        for name in ("施工总说明", "标高4.150m处现浇板配筋图", "楼面梁配筋图", "梁配筋补充表"):
            with self.subTest(name=name):
                found = evidence.targets(name)
                self.assertEqual((found.status, found.reason), (TARGET_AMBIGUOUS, "set_incomplete"))
                self.assertEqual(found.formal_numbers, self.evidence.targets(name).formal_numbers)
        self.assertEqual(evidence.targets("结施-02").status, TARGET_IN_SET)
        self.assertEqual(evidence.targets("本图", from_drawing="02/09").status, TARGET_SAME_SHEET)
        pointers = [(p.target, p.status) for statement in evidence.all_statements for p in statement.pointers]
        self.assertIn(("施工总说明", TARGET_AMBIGUOUS), pointers)
        self.assertNotIn(TARGET_IN_SET, {status for _, status in pointers})

    def test_index_cache_is_dropped_with_the_sheet_cache(self) -> None:
        draws, _ = synthetic_draws()
        port = FakePort(draws)
        first = build_project_evidence(port)
        self.assertIs(build_project_evidence(port), first)
        self.assertEqual([s.text for s in first.all_statements], [s.text for s in self.evidence.all_statements])
        clear_sheet_cache()
        second = build_project_evidence(port)
        self.assertIsNot(second, first)
        self.assertEqual(second.to_json(), first.to_json())

    def test_fingerprint_hashes_the_output_and_input_key_the_inputs(self) -> None:
        changed = evidence_from_sheets([draw.sheet() for draw in synthetic_draws("P6")[0]])
        self.assertNotEqual(changed.fingerprint, self.evidence.fingerprint)
        self.assertEqual(changed.input_key, self.evidence.input_key)
        plain = evidence_from_sheets([draw.sheet(None) for draw in synthetic_draws()[0]])
        plain_changed = evidence_from_sheets([draw.sheet(None) for draw in synthetic_draws("P6")[0]])
        self.assertNotEqual(plain.input_key, plain_changed.input_key)
        self.assertEqual(evidence_from_sheets(list(reversed(self.sheets))).input_key, self.evidence.input_key)
        self.assertRegex(self.evidence.input_key, r"^sha256:[0-9a-f]{64}$")

    def test_input_key_is_known_before_the_build(self) -> None:
        self.assertEqual(evidence_input_key(self.sheets), self.evidence.input_key)
        self.assertEqual(evidence_input_key(iter(reversed(self.sheets))), self.evidence.input_key)
        missing = [("X0001", "SheetCorrupt")]
        self.assertEqual(evidence_input_key(self.sheets, missing), evidence_from_sheets(self.sheets, missing_sheets=missing).input_key)
        self.assertNotEqual(evidence_input_key(self.sheets, missing), self.evidence.input_key)
        given = evidence_input_key(self.sheets, skeleton=self.evidence.skeleton)
        self.assertEqual(given, evidence_from_sheets(self.sheets, skeleton=self.evidence.skeleton).input_key)
        self.assertNotEqual(given, self.evidence.input_key)
        draws, made = synthetic_draws()
        plain = evidence_input_key([draw.sheet(None) for draw in draws])
        row = next(row for row in draws[1].rows if row["handle"] == made["room"])
        row["text"]["height"] *= 5
        row["draw_ops"][0]["label"]["height"] *= 5
        self.assertNotEqual(evidence_input_key([draw.sheet(None) for draw in draws]), plain)
        draws, _ = synthetic_draws()
        notes = draws[0]
        moved = build_sheet(notes.drawing_id, notes.rows, index={"frame_bbox": [0.0, 0.0, 1189.0, 842.0]},
                            formal_number=notes.formal_number, title=notes.sheet_title)
        self.assertNotEqual(evidence_input_key([moved, *(draw.sheet(None) for draw in draws[1:])]), plain)

    def test_two_sheets_with_one_id(self) -> None:
        self.assertEqual(evidence_from_sheets(self.sheets + [self.sheets[0]]).to_json(), self.evidence.to_json())
        other = synthetic_draws("P6")[0][0].sheet(None)
        with self.assertRaises(ValueError):
            evidence_from_sheets(self.sheets + [other])

    def test_numbered_note_items_lose_their_marker(self) -> None:
        statement = self.one("slab_note2", "02/09")
        self.assertEqual((statement.text, statement.item), ("1-2轴楼梯间板厚均为150", "2"))
        self.assertEqual([(value.quantity, value.number) for value in statement.values], [(QUANTITY_THICKNESS, 150.0)])
        first = self.evidence.statements_with_handle(self.made["slab_note1"], "02/09")
        self.assertEqual([statement.text for statement in first], ["结构标高:现浇板面结构标高4.150", "平面图中未特殊注明的现浇板厚均为120"])
        self.assertEqual([statement.statement_id for statement in first], [f"st:S0001:{self.made['slab_note1']}", f"st:S0001:{self.made['slab_note1']}~2"])

    def test_view_titles_and_their_level(self) -> None:
        title = self.one("slab_title", "02/09")
        self.assertEqual((title.source_kind, title.scope.level.kind, title.scope.level.source), (SOURCE_TITLE, "at", "view_title"))
        self.assertEqual([(entry.formal_number, entry.view_type) for entry in self.evidence.views(level_m=4.15)],
                         [("02/09", "slab_plan"), ("03/09", "beam_plan")])

    def test_a_text_level_phrase_is_not_hidden_by_the_title_level(self) -> None:
        draws, _ = synthetic_draws()
        sheet = Draw("B0005", "07/09", "标高8.350m处楼面梁配筋图")
        draw_plan(sheet, "标高8.350m处楼面梁配筋图", (
            "1.基础顶面-3.550至7.750柱混凝土强度等级为C35.", "2.标高3.550-7.750柱混凝土强度等级为C30.",
            "3.主屋面-22.500以上柱混凝土强度等级为C40.", "4.柱混凝土强度等级为C45.",
        ))
        evidence = evidence_from_sheets([draw.sheet() for draw in (*draws, sheet)])
        found = {statement.values[0].text: statement.scope for statement in evidence.statements(drawing_id="B0005") if statement.values}
        for grade in ("C35", "C40"):
            with self.subTest(grade=grade):
                self.assertEqual((found[grade].level, found[grade].undetermined), (None, ("level_phrase_unparsed",)))
        own = found["C30"].level
        self.assertEqual((own.source, own.lower.value_m, own.upper.value_m), ("text", 3.55, 7.75))
        self.assertEqual((found["C45"].level.source, found["C45"].level.lower.value_m), ("view_title", 8.35))

    def test_floors_level_names_and_second_bounds_take_no_title_level(self) -> None:
        draws, _ = synthetic_draws()
        sheet = Draw("B0005", "07/09", "标高8.350m处楼面梁配筋图")
        draw_plan(sheet, "标高8.350m处楼面梁配筋图", (
            "1.室外地面以下柱混凝土强度等级为C30.", "2.四层及以上柱混凝土强度等级为C35.",
            "3.标高-3.550以上,22.500以下柱混凝土强度等级为C40.", "4.标高-3.550以上,标高7.750以上柱混凝土强度等级为C50.",
            "5.柱混凝土强度等级为C45.",
        ))
        evidence = evidence_from_sheets([draw.sheet() for draw in (*draws, sheet)])
        found = {value.text: statement for statement in evidence.statements(drawing_id="B0005")
                 for value in statement.values if value.quantity == QUANTITY_GRADE}
        self.assertEqual(sorted(found), ["C30", "C35", "C40", "C45", "C50"])
        for grade in ("C30", "C35", "C50"):
            with self.subTest(grade=grade):
                self.assertEqual((found[grade].scope.level, found[grade].scope.undetermined), (None, ("level_phrase_unparsed",)))
                self.assertEqual([value.quantity for value in found[grade].values], [QUANTITY_GRADE])
        self.assertEqual(level_ends(found["C40"].scope.level), ("range", "text", -3.55, 22.5))
        self.assertNotIn("level_phrase_unparsed", found["C40"].scope.undetermined)
        self.assertEqual(level_ends(found["C45"].scope.level), ("at", "view_title", 8.35, 8.35))

    def test_a_point_in_a_note_is_its_own_level_and_a_drawing_name_is_none(self) -> None:
        draws, _ = synthetic_draws()
        sheet = Draw("B0005", "07/09", "标高8.350m处楼面梁配筋图")
        draw_plan(sheet, "标高8.350m处楼面梁配筋图", (
            "1.标高4.150处的梁混凝土强度等级为C35.", "2.此粗框内的KZ自屋面向上伸至标高23.30m处,柱混凝土强度等级为C40.",
            "3.梁配筋详见标高4.150m处楼面梁配筋图中所示,梁混凝土强度等级为C30.", "4.梁混凝土强度等级为C45.",
            "5.板混凝土强度等级为C25,按标高4.150m处板配筋图施工.", "6.主屋面-22.500处柱混凝土强度等级为C50.",
            "7.楼面-0.050处楼板混凝土强度等级为C20.",
        ))
        evidence = evidence_from_sheets([draw.sheet() for draw in (*draws, sheet)])
        statements = evidence.statements(drawing_id="B0005")
        found = {value.text: statement for statement in statements for value in statement.values if value.quantity == QUANTITY_GRADE}
        self.assertEqual(sorted(found), ["C20", "C25", "C30", "C35", "C40", "C45", "C50"])
        self.assertEqual((level_ends(found["C35"].scope.level), found["C35"].scope.undetermined), (("at", "text", 4.15, 4.15), ()))
        for grade in ("C20", "C25", "C40", "C50"):
            with self.subTest(grade=grade):
                self.assertEqual((found[grade].scope.level, found[grade].scope.undetermined), (None, ("level_phrase_unparsed",)))
                self.assertEqual([value.quantity for value in found[grade].values], [QUANTITY_GRADE])
        for grade in ("C30", "C45"):
            with self.subTest(grade=grade):
                self.assertEqual((level_ends(found[grade].scope.level), found[grade].scope.undetermined), (("at", "view_title", 8.35, 8.35), ()))
        title = [statement for statement in statements if statement.source_kind == SOURCE_TITLE]
        self.assertEqual([(level_ends(statement.scope.level), [value.text for value in statement.values]) for statement in title],
                         [(("at", "view_title", 8.35, 8.35), ["8.350"])])

    def test_loose_texts_and_repeats(self) -> None:
        found = self.evidence.statements_with_handle(self.made["loose"], "04/09")
        self.assertEqual([(statement.text, statement.source_kind) for statement in found], [("混凝土:C35", SOURCE_LOOSE), ("抗渗等级:P8", SOURCE_LOOSE)])
        labels = self.evidence.statements_with_handle(self.made["label1"], "04/09")
        self.assertEqual(len(labels), 1)
        self.assertEqual(labels, self.evidence.statements_with_handle(self.made["label2"], "04/09"))
        self.assertIn("repeated:2", labels[0].flags)

    def test_render_hides_handles_and_ids(self) -> None:
        rows = self.evidence.render_statements()
        self.assertEqual(len(rows), len(self.evidence.all_statements))
        self.assertEqual([row["id"] for row in rows], [f"t{position}" for position in range(1, len(rows) + 1)])
        for row, statement in zip(rows, self.evidence.all_statements):
            self.assertEqual(set(row), {"id", "sheet", "place", "text"})
            self.assertEqual(self.evidence.render_ids()[row["id"]], statement.statement_id)
            self.assertNotIn("st:", row["text"])
        table_row = rows[self.evidence.all_statements.index(self.one("r1c1", "01/09"))]
        self.assertEqual(table_row["text"], "1.混凝土强度等级｜行：垫层｜列：强度等级｜格：C15")

    def test_build_is_deterministic_and_order_free(self) -> None:
        first = self.evidence.to_json()
        self.assertEqual(evidence_from_sheets(self.sheets).to_json(), first)
        self.assertEqual(evidence_from_sheets(list(reversed(self.sheets))).to_json(), first)


# ---------------------------------------------------------------- the official set


STRENGTH_TABLE = {
    "93EEB": ("C15", ("垫层",), None),
    "94132": ("C35", ("基础",), None),
    "96DAC": ("C40", ("柱", "剪力墙"), "range"),
    "96E31": ("C35", ("梁", "板"), "range"),
    "96DAE": ("C35", ("梁", "板", "柱"), "above"),
    "93EE0": ("C25", ("圈梁", "过梁", "构造柱"), None),
    "93EE9": ("C25", ("窗台梁", "窗台板带"), None),
}
HEADER_OR_MARKER_RE = re.compile(r"^\s*(?:(?:说明|注|附注)\s*[:：]?|[(（]?\s*(?:\d{1,2}|[a-hA-H])\s*[)）]?\s*[.．]?)\s*$")
BEAM_SUPPLEMENT_POINTERS = {
    "40A52": ("15/33", "437D8"),
    "A89EA": ("17/33", "A89D2"),
    "2668B": ("20/33", "31318"),
    "A89EE": ("22/33", "A8BCE"),
    "3C1C6": ("24/33", "33A76"),
    "2670E": ("26/33", "A8C18"),
    "4050D": ("28/33", "35E5A"),
    "40527": ("29/33", "36787"),
}
"""The eight "图中未给出配筋的梁详见'梁配筋补充表'" notes (design 1.6 丁) → the table title on the same sheet."""


@unittest.skipUnless((REAL_OUTPUTS / "presenter-view").is_dir(), "outputs/official-structure is not present")
class RealProjectTests(unittest.TestCase):
    """The 33-sheet set: design 8.1 X2 row and the GX / GN samples."""

    @classmethod
    def setUpClass(cls) -> None:
        from cdm_ir.capabilities.sheet_entities import CompilerSheetEntityPort

        cls.port = CompilerSheetEntityPort(REAL_OUTPUTS)
        clear_sheet_cache()
        started = time.perf_counter()
        cpu_started = time.process_time()
        cls.evidence = build_project_evidence(cls.port)
        cls.cold_cpu_seconds = time.process_time() - cpu_started
        cls.cold_seconds = time.perf_counter() - started

    def with_handle(self, handle: str, sheet: str, **kwargs):
        return self.evidence.statements_with_handle(handle, sheet, **kwargs)

    def only(self, handle: str, sheet: str):
        found = self.with_handle(handle, sheet)
        self.assertEqual(len(found), 1, [statement.statement_id for statement in found])
        return found[0]

    def test_statement_counts(self) -> None:
        stats = self.evidence.stats()
        self.assertEqual(stats["statements"], 1102)
        self.assertEqual(stats["source_kind"], {SOURCE_LOOSE: 34, SOURCE_NOTE: 770, SOURCE_TABLE: 231, SOURCE_TITLE: 67})
        self.assertEqual(stats["tier"], {"project": 728, "sheet": 241, "view": 133})
        self.assertEqual(stats["axis_status"], {"known": 13})
        self.assertEqual(stats["undetermined"], {
            "exclusion": 1, LEVEL_NAME_UNRESOLVED: 5, "level_phrase_unparsed": 11, "restriction_target_unregistered": 1,
            TITLE_LEVEL_UNRESOLVED: 36,
        })
        self.assertEqual(stats["pointer_status"], {"ambiguous": 2, "in_set": 20, "not_in_set": 60, "same_sheet": 18, "unresolved": 1})
        self.assertEqual(len(self.evidence.sheets), 33)
        self.assertEqual(self.evidence.missing_sheets, ())

    def test_the_level_phrases_not_read(self) -> None:
        flagged = [statement for statement in self.evidence.all_statements if "level_phrase_unparsed" in statement.scope.undetermined]
        self.assertEqual(sorted(statement.statement_id.rsplit(":", 1)[1] for statement in flagged), [
            "5F1C8", "83C93", "93EC2", "93F9F", "94025", "94069~2", "96DD7", "96E0F~2", "96E2D", "A8767", "A9937",
        ])
        self.assertEqual([(statement.scope.level, statement.values) for statement in flagged], [(None, ())] * 11)
        for handle, row in (("96DD7", "二层楼面"), ("96E2D", "三层楼面")):
            with self.subTest(handle=handle):
                statement = self.only(handle, "01/33")
                self.assertEqual((statement.scope.row_binding, statement.table.row_headers[0].text), ("used", row))
        here = [statement for statement in self.evidence.all_statements if "本层" in statement.text]
        self.assertEqual(len(here), 9)
        self.assertEqual([statement for statement in here if statement not in flagged], here)

    def test_the_points_of_the_set_are_drawing_names_but_one(self) -> None:
        points = [statement for statement in self.evidence.all_statements if re.search(r"标高-?\d+\.\d+m处", statement.text)]
        names = [statement for statement in points if statement.source_kind == SOURCE_TITLE and not statement.text.startswith("基础顶面至")]
        self.assertEqual(len(names), 18)
        for statement in names:
            with self.subTest(statement=statement.statement_id):
                self.assertEqual((statement.scope.level.source, statement.scope.undetermined, [value.quantity for value in statement.values]),
                                 ("view_title", (), [QUANTITY_LEVEL]))
        others = {statement.statement_id.rsplit(":", 1)[1]: statement for statement in points if statement not in names}
        self.assertEqual(sorted(others), ["80F73", "A8767"])
        self.assertEqual(level_ends(others["80F73"].scope.level), ("range", "text", None, -0.05))
        self.assertEqual((others["A8767"].scope.level, others["A8767"].scope.undetermined, others["A8767"].values),
                         (None, ("level_phrase_unparsed",), ()))

    def test_every_unresolved_level_end_is_marked(self) -> None:
        unresolved = [
            statement for statement in self.evidence.all_statements
            if statement.scope.level is not None
            and any(bound is not None and bound.status == "unresolved" for bound in (statement.scope.level.lower, statement.scope.level.upper))
        ]
        marks: dict[str, int] = {}
        for statement in unresolved:
            found = [item for item in statement.scope.undetermined if item.startswith((f"{LEVEL_NAME_UNRESOLVED}:", f"{TITLE_LEVEL_UNRESOLVED}:"))]
            self.assertTrue(found, statement.statement_id)
            for item in found:
                marks[item] = marks.get(item, 0) + 1
        self.assertEqual(len(unresolved), 41)
        self.assertEqual(marks, {
            "level_name_unresolved:基础顶面": 5, "title_level_unresolved:屋面": 11, "title_level_unresolved:楼梯、电梯机房屋面": 25,
        })
        titled = [statement.formal_number for statement in unresolved if statement.scope.level.source == "view_title"]
        self.assertEqual({number: titled.count(number) for number in titled}, {"28/33": 11, "29/33": 15, "30/33": 10})

    def test_every_titled_view_has_one_title_statement(self) -> None:
        titled = [entry for entry in self.evidence.view_entries if entry.title_handles]
        for entry in titled:
            found = self.evidence.statements(drawing_id=entry.drawing_id, view_key=entry.view_key, source_kind=SOURCE_TITLE)
            self.assertEqual([statement.handles for statement in found], [entry.title_handles], (entry.formal_number, entry.view_key))
        self.assertEqual(len(titled), 67)
        untitled = [entry.formal_number for entry in self.evidence.view_entries if entry.title and not entry.title_handles]
        self.assertEqual(untitled, ["02/33"])

    def test_every_note_line_with_words_is_in_a_statement(self) -> None:
        covered = {(statement.drawing_id, handle) for statement in self.evidence.all_statements for handle in statement.all_handles}
        missed = []
        for drawing_id in self.port.drawing_ids():
            split = split_sheet(load_sheet(self.port, drawing_id))
            for position, view in enumerate(split.views):
                for block in (*view.notes, *(view.shared_notes if position == 0 else ())):
                    for line in block.lines:
                        if (drawing_id, line.handle) not in covered and not HEADER_OR_MARKER_RE.match(line.text):
                            missed.append((drawing_id, line.handle, line.text))
        self.assertEqual(missed, [])

    def test_note_paragraphs_take_pieces_drawn_outside_the_block(self) -> None:
        beam = self.with_handle("6B8EA", "06/33")
        self.assertEqual([(statement.text, statement.handles) for statement in beam], [
            ("图中外围混凝土墙下均增设JAL1,梁截面为墙厚(300)x650,纵筋为T4φ18", ("6B8EA", "6B8EB")),
            ("B4φ18,箍筋为φ8@200(2)", ("6B8EA", "6B8EC", "6B8FD", "6B8ED")),
        ])
        self.assertEqual(self.only("A8768", "10/33").text, "此粗框内的KZ自屋面向上伸至标高23.30m处纵筋箍筋同相邻层,箍筋间距100")
        self.assertEqual(self.only("40516", "28/33").text, "填充墙在顶部未设梁时,墙顶部设bxh=bx200(b同墙厚)的压顶,内配4φ10,φ6@200的钢筋")

    def test_strength_table_gives_seven_grade_statements(self) -> None:
        cells = [
            statement for statement in self.evidence.statements(drawing_id="01/33", source_kind=SOURCE_TABLE, quantity=QUANTITY_GRADE)
            if statement.table.caption is not None and statement.table.caption.text == "1.混凝土强度等级"
        ]
        found = {
            statement.handles[0]: (statement.values_of(QUANTITY_GRADE)[0].text, statement.scope.members,
                                   statement.scope.level.kind if statement.scope.level else None)
            for statement in cells
        }
        self.assertEqual(found, STRENGTH_TABLE)
        self.assertEqual(len(cells), 7)
        c40 = self.only("96DAC", "01/33")
        self.assertIn(FLAG_MEMBER_SPLIT, c40.flags)
        self.assertEqual(c40.scope.undetermined, ("level_name_unresolved:基础顶面",))
        self.assertEqual((c40.scope.level.lower.name, c40.scope.level.upper.value_m, c40.scope.level.upper.inclusive), ("基础顶面", 7.75, True))
        self.assertEqual(c40.scope.level.upper.level_ids, ("lv:main:7.750",))
        for header in ("96DAB", "96E30"):
            self.assertEqual({s.handles[0] for s in self.with_handle(header, "01/33", include_context=True)}, {"96DAC", "96E31"})
            self.assertEqual(self.with_handle(header, "01/33"), ())
        self.assertEqual([s.handles[0] for s in self.with_handle("96DAD", "01/33", include_context=True)], ["96DAE"])
        self.assertEqual([s.handles[0] for s in self.with_handle("93EEC", "01/33", include_context=True)], ["94132"])
        cushion_row = self.with_handle("9413C", "01/33", include_context=True)
        self.assertEqual([(s.handles[0], s.scope.row_binding) for s in cushion_row], [("93EEB", "used"), ("9415B", "overridden")])

    def test_p8_cell_is_restricted_and_not_bound_to_the_cushion(self) -> None:
        cell = self.only("9415B", "01/33")
        self.assertEqual(cell.handles, ("9415B", "94106"))
        self.assertEqual(cell, self.only("94106", "01/33"))
        self.assertEqual([(value.quantity, value.number) for value in cell.values], [(QUANTITY_IMPERMEABILITY, 8.0)])
        self.assertEqual((cell.scope.row_binding, cell.scope.members), ("overridden", ()))
        self.assertEqual(cell.scope.restriction.parts, ("电梯基坑",))
        self.assertEqual(cell.scope.level.kind, "below")
        self.assertNotIn("垫层", cell.scope.parts)
        bound = [s.statement_id for s in self.evidence.with_number(QUANTITY_IMPERMEABILITY, 8) if "垫层" in s.scope.members]
        self.assertEqual(bound, [])

    def test_elevator_pit_detail_label(self) -> None:
        found = self.with_handle("6C5AF", "06/33")
        self.assertEqual([statement.text for statement in found], ["混凝土:C35", "抗渗等级:P8"])
        for statement in found:
            self.assertEqual((statement.view_title, statement.view_type, statement.source_kind), ("电梯基坑大样", "detail", SOURCE_LOOSE))
            self.assertEqual(statement.scope.detail, "电梯基坑大样")
            self.assertIn(("电梯基坑", "view_title"), statement.scope.part_sources)

    def test_targets(self) -> None:
        general = self.evidence.targets("施工总说明")
        self.assertEqual((general.status, general.formal_numbers), (TARGET_IN_SET, ("01/33", "04/33")))
        self.assertEqual(self.evidence.targets("建筑图").status, TARGET_NOT_IN_SET)
        self.assertEqual(self.evidence.targets("桩基础工程说明").status, TARGET_NOT_IN_SET)
        self.assertEqual(self.evidence.targets("22G101-3").status, TARGET_NOT_IN_SET)
        self.assertEqual(self.evidence.targets("柱配筋表").formal_numbers, ("11/33", "12/33", "13/33"))
        slab = self.evidence.targets("本层现浇板配筋图", from_drawing="15/33")
        self.assertEqual((slab.status, slab.formal_numbers), (TARGET_IN_SET, ("14/33",)))
        self.assertEqual(self.evidence.targets("本层现浇板配筋图").status, "needs_context")

    def test_names_that_are_not_titles_are_never_out_of_the_set(self) -> None:
        cases = {
            "基础平面图": (TARGET_IN_SET, KIND_TITLE, ("05/33",)),
            "基础平面布置图": (TARGET_IN_SET, KIND_TITLE, ("05/33",)),
            "楼梯结构布置图": (TARGET_IN_SET, KIND_TITLE, ("32/33",)),
            "地下室工程结构设计总说明": (TARGET_IN_SET, KIND_TITLE, ("04/33",)),
            "结构施工图设计总说明": (TARGET_IN_SET, KIND_TITLE, ("01/33",)),
            "结施-06": (TARGET_IN_SET, "drawing_number", ("06/33",)),
            "06/33": (TARGET_IN_SET, "drawing_number", ("06/33",)),
            "详见结施-01": (TARGET_IN_SET, "drawing_number", ("01/33",)),
            "梁配筋图": (TARGET_AMBIGUOUS, KIND_TITLE, ("15/33", "17/33", "20/33", "22/33", "24/33", "26/33", "28/33", "29/33", "30/33", "33/33")),
            "板配筋图": (TARGET_AMBIGUOUS, KIND_TITLE, ("06/33", "14/33", "16/33", "19/33", "21/33", "23/33", "25/33", "27/33", "29/33", "30/33", "33/33")),
            "基础详图": (TARGET_UNKNOWN, "unknown", ()),
            "图": (TARGET_UNKNOWN, "unknown", ()),
            "表": (TARGET_UNKNOWN, "unknown", ()),
            "说明": (TARGET_UNKNOWN, "unknown", ()),
            "附图": (TARGET_UNKNOWN, "unknown", ()),
        }
        for name, expected in cases.items():
            with self.subTest(name=name):
                found = self.evidence.targets(name)
                self.assertEqual((found.status, found.kind, found.formal_numbers), expected)
        inside = self.evidence.targets("图中", from_drawing="06/33")
        self.assertEqual((inside.status, inside.formal_numbers), (TARGET_SAME_SHEET, ("06/33",)))
        roof = self.evidence.targets("本层现浇板配筋图", from_drawing="29/33")
        self.assertEqual((roof.status, roof.formal_numbers), (TARGET_SAME_SHEET, ("29/33",)))
        other_roof = self.evidence.targets("本层现浇板配筋图", from_drawing="28/33")
        self.assertEqual((other_roof.status, other_roof.reason), (TARGET_UNRESOLVED, "source_level_has_no_number"))
        ground = self.evidence.targets("本层现浇板配筋图", from_drawing="33/33", from_view="标高-0.050m处楼面梁配筋图")
        self.assertEqual((ground.status, ground.reason), (TARGET_UNRESOLVED, "no_slab_plan_at_that_level"))
        among = self.evidence.targets("板配筋图", from_drawing="14/33")
        self.assertEqual((among.status, among.reason, len(among.formal_numbers)), (TARGET_AMBIGUOUS, "title_loose", 11))

    def test_other_names_of_the_sets_drawings_are_unknown(self) -> None:
        cases = [
            ("本层梁配筋图", "14/33"), ("本层梁平法施工图", "14/33"), ("本层结构平面图", "15/33"), ("本层柱平面图", "14/33"),
            ("上层梁配筋图", None), ("二层梁配筋图", None), ("梁平法施工图", None), ("结构平面图", None), ("基础施工图", None),
            ("基础布置图", None), ("楼梯大样图", None), ("女儿墙详图", None), ("水池平面图", None), ("厂廊平面图", "33/33"),
            ("厂廊基础平面图", None),
        ]
        for name, sheet in cases:
            with self.subTest(name=name):
                found = self.evidence.targets(name, from_drawing=sheet)
                self.assertEqual((found.status, found.kind, found.formal_numbers), (TARGET_UNKNOWN, "unknown", ()))
        self.assertEqual([self.evidence.targets(name).reason for name in ("二层梁配筋图", "梁平法施工图", "水池平面图")],
                         ["floor_named", "subject_too_generic", "subject_named_in_set"])
        for name in ("桩基础工程说明", "建筑平面图", "人防施工图", "钢结构施工图", "桩位平面图", "设备基础图", "二次结构图", "桩基础平面图"):
            with self.subTest(name=name):
                found = self.evidence.targets(name)
                self.assertEqual((found.status, found.reason), (TARGET_NOT_IN_SET, "named_document_not_in_set"))
        cases = {
            "屋面层梁配筋图": (TARGET_IN_SET, ("28/33",), "title_loose"),
            "电梯表": (TARGET_AMBIGUOUS, ("11/33",), "title_loose_short_name"),
            "结构图": (TARGET_AMBIGUOUS, ("01/33", "02/33", "32/33", "33/33"), "title_loose"),
        }
        for name, expected in cases.items():
            with self.subTest(name=name):
                found = self.evidence.targets(name)
                self.assertEqual((found.status, found.formal_numbers, found.reason), expected)

    def test_floor_names_are_never_out_of_the_set(self) -> None:
        for name in FLOOR_NAMES:
            for sheet in (None, "15/33"):
                with self.subTest(name=name, sheet=sheet):
                    found = self.evidence.targets(name, from_drawing=sheet)
                    self.assertEqual((found.status, found.kind, found.reason), (TARGET_UNKNOWN, "unknown", "floor_named"))
            with self.subTest(sentence=name):
                (mention,) = find_pointers(f"本图中梁的配筋详见{name}")
                self.assertEqual(mention.target, name)
                self.assertEqual(self.evidence.targets(mention.target, from_drawing="15/33").reason, "floor_named")

    def test_names_of_document_words_only_name_no_one_drawing(self) -> None:
        for name, sheet in (("结构施工图", None), ("结构施工图", "04/33"), ("结构施工图", "15/33"), ("结构布置图", None),
                            ("结构设计说明", None), ("施工图", None), ("施工图", "01/33"), ("施工说明", "01/33")):
            with self.subTest(name=name, sheet=sheet):
                found = self.evidence.targets(name, from_drawing=sheet)
                self.assertEqual((found.status, found.kind, found.reason), (TARGET_UNKNOWN, "unknown", "generic_name"))
        for name, sheet in (("结构施工图设计总说明", "01/33"), ("地下室工程结构设计总说明", "04/33"), ("楼梯配筋图", "32/33")):
            with self.subTest(name=name):
                found = self.evidence.targets(name)
                self.assertEqual((found.status, found.formal_numbers, found.reason), (TARGET_IN_SET, (sheet,), "title"))
        details = self.evidence.targets("结构常用构造大样")
        self.assertEqual((details.status, details.formal_numbers, details.reason), (TARGET_IN_SET, ("02/33",), "title_loose"))

    def test_pointer_targets_carry_no_verb(self) -> None:
        found = sorted((statement.formal_number, pointer.word, pointer.target, pointer.status)
                       for statement in self.evidence.all_statements for pointer in statement.pointers if "工艺" in pointer.target)
        self.assertEqual(found, [("02/33", "按", "电梯工艺图", TARGET_NOT_IN_SET), ("06/33", "按", "工艺", TARGET_NOT_IN_SET),
                                 ("06/33", "按", "电梯工艺图", TARGET_NOT_IN_SET)])

    def test_beam_supplement_tables_are_on_the_pointing_sheet(self) -> None:
        for handle, (sheet, title) in BEAM_SUPPLEMENT_POINTERS.items():
            with self.subTest(handle=handle):
                pointers = [pointer for statement in self.with_handle(handle, sheet) for pointer in statement.pointers]
                self.assertEqual(
                    [(p.target, p.status, p.kind, p.formal_numbers, p.target_handles) for p in pointers],
                    [("梁配筋补充表", TARGET_SAME_SHEET, KIND_SHEET_TEXT, (sheet,), (title,))],
                )
        documents = [
            (statement.formal_number, pointer.target, pointer.status)
            for statement in self.evidence.all_statements for pointer in statement.pointers if pointer.kind == "missing_document"
        ]
        self.assertEqual(documents, [("04/33", "桩基础工程说明", TARGET_NOT_IN_SET)])

    def test_pointer_samples(self) -> None:
        def pointers(handle: str, sheet: str):
            return [(p.target, p.status, p.formal_numbers) for s in self.with_handle(handle, sheet) for p in s.pointers]

        self.assertEqual(pointers("6B8F8", "06/33"), [("施工总说明", TARGET_IN_SET, ("01/33", "04/33"))])
        self.assertEqual(pointers("6B8E9", "06/33"), [("建筑图", TARGET_NOT_IN_SET, ()), ("22G101-3-94", TARGET_NOT_IN_SET, ())])
        self.assertEqual(pointers("82CE1", "04/33"), [("桩基础工程说明", TARGET_NOT_IN_SET, ())])
        self.assertEqual(pointers("40513", "28/33")[0][1], "unresolved")
        elevator = self.only("406D0", "29/33")
        self.assertEqual((elevator.source_kind, elevator.text), (SOURCE_LOOSE, "电梯井吊钩及具体位置应配合电梯井土建图要求施工"))
        self.assertEqual([(p.target, p.status, p.kind) for p in elevator.pointers], [("电梯井土建图", TARGET_NOT_IN_SET, "other_discipline")])

    def test_room_labels(self) -> None:
        self.assertEqual(self.evidence.room_labels("卫生间"), ())
        labels = self.evidence.room_labels("电梯井")
        self.assertEqual(len(labels), 22)
        kinds = {(entry.drawing_id, entry.view_key): entry.kind for entry in self.evidence.view_entries}
        self.assertEqual({kinds[(label.drawing_id, label.view_key)] for label in labels}, {"plan"})

    def test_value_samples(self) -> None:
        p8 = self.only("82D00", "04/33")
        self.assertEqual(p8, self.only("82B88", "04/33"))
        self.assertEqual((p8.text, p8.scope.universal), ("本工程防水的设计抗渗等级为P8", "本工程"))
        self.assertEqual([(value.text, value.handle) for value in p8.values], [("P8", "82D00")])
        p6 = self.with_handle("6B8DE", "06/33")
        self.assertEqual([(s.values[0].text, s.scope.members) for s in p6], [("P6", ("基础", "外墙", "柱")), ("P6", ("顶板", "梁"))])
        raft = self.only("6B8DC", "06/33")
        self.assertEqual([(v.quantity, v.number, v.members) for v in raft.values if v.quantity != QUANTITY_LEVEL],
                         [(QUANTITY_GRADE, 35.0, ("筏板",)), (QUANTITY_THICKNESS, 600.0, ("筏板",))])
        cushion = self.with_handle("80B54", "05/33")[0]
        self.assertEqual([(v.quantity, v.number, v.members) for v in cushion.values],
                         [(QUANTITY_GRADE, 15.0, ("垫层",)), (QUANTITY_THICKNESS, 100.0, ("垫层",))])
        cushion = self.with_handle("82BA7", "04/33")[0]
        self.assertEqual([(v.quantity, v.number, v.members) for v in cushion.values],
                         [(QUANTITY_GRADE, 15.0, ("垫层",)), (QUANTITY_THICKNESS, 100.0, ("垫层",))])
        well = self.only("93FA3", "01/33")
        self.assertEqual([(v.text, v.members) for v in well.values], [("P6", ())])
        footing = self.only("93F19", "01/33")
        self.assertEqual([(v.quantity, v.number, v.qualifier, v.members) for v in footing.values], [
            (QUANTITY_THICKNESS, 100.0, QUALIFIER_EQ, ("垫层",)), (QUANTITY_COVER, 40.0, QUALIFIER_GE, ("基础",)),
        ])
        stirrups = self.only("A87FC", "08/33")
        self.assertEqual(stirrups.values, ())
        self.assertEqual((stirrups.scope.level.lower.value_m, stirrups.scope.level.upper.value_m), (4.15, 7.75))

    def test_a_default_governs_only_what_follows_it(self) -> None:
        roof = self.with_handle("24862", "27/33")
        self.assertEqual([(s.text, s.scope.default_marker, s.flags) for s in roof], [
            ("屋面采用结构找坡,屋面标高见22.500-23.000", None, (FLAG_DEFAULT_SPLIT,)),
            ("图中未注明的现浇板厚均为120,配筋见平面图所示", "未注明", (FLAG_DEFAULT_SPLIT,)),
        ])
        self.assertEqual([v.number for v in roof[0].values], [22.5, 23.0])
        p6 = self.with_handle("6B8DE", "06/33")
        self.assertEqual([s.scope.default_marker for s in p6], [None, None])
        rest = self.evidence.statement("st:6D8D4:6B8F7")
        self.assertEqual((rest.text, rest.scope.default_marker, rest.values), ("其余防水措施与做法参见建筑图", "其余", ()))
        excepted = self.only("96DF9", "01/33")
        self.assertEqual((excepted.scope.members, excepted.scope.undetermined), (("屋面板",), ("exclusion:双层双向配筋的板",)))

    def test_anchorage_header_grades_are_context_only(self) -> None:
        for handle in ("94200", "941FC", "941FA"):
            self.assertEqual(self.with_handle(handle, "01/33"), ())
            context = self.with_handle(handle, "01/33", include_context=True)
            self.assertEqual(len(context), 4, handle)
            for statement in context:
                self.assertEqual([value.quantity for value in statement.values], [QUANTITY_ANCHORAGE])

    def test_queries(self) -> None:
        self.assertEqual([s.handles[0] for s in self.evidence.statements(quantity=QUANTITY_IMPERMEABILITY)],
                         ["9415B", "93FA8", "82B88", "6B8DE", "6B8DE", "6C5AF"])
        grade15 = {s.statement_id for s in self.evidence.with_number(QUANTITY_GRADE, 15)}
        self.assertTrue({"st:84944:93EEB", "st:6DC25:80B54", "st:84194:82BA7"} <= grade15)
        self.assertFalse(self.evidence.statements(quantity=QUANTITY_IMPERMEABILITY, exclude_drawing="01/33")[0].formal_number == "01/33")
        slab = self.evidence.views(view_type="slab_plan", level_m=4.15)
        self.assertEqual([(entry.formal_number, entry.view_key) for entry in slab], [("16/33", "primary")])
        named = self.evidence.named_levels()
        roof = [(item.formal_number, item.value_m) for item in named["主屋面"] if item.value_m is not None]
        self.assertIn(("10/33", 22.5), roof)
        self.assertIn("基础顶面", named)

    def test_render_has_no_handles(self) -> None:
        rows = self.evidence.render_statements()
        self.assertEqual(len(rows), 1102)
        for row, statement in zip(rows, self.evidence.all_statements):
            self.assertEqual(set(row), {"id", "sheet", "place", "text"})
            self.assertNotIn("st:", row["text"])
            for handle in statement.all_handles:
                if len(handle) >= 5:
                    self.assertNotIn(handle, row["text"])

    def test_render_places_and_grade_letters(self) -> None:
        rows = dict(zip((statement.statement_id for statement in self.evidence.all_statements), self.evidence.render_statements()))
        self.assertEqual(rows["st:84194:82BB3"]["place"], "总说明（五.防水混凝土 / 8.防水混凝土的配合比,应符合下列规定）")
        self.assertEqual(rows["st:84194:82BB2"]["place"], "总说明（五.防水混凝土）")
        self.assertEqual(rows["st:84194:82BBB"]["place"], "总说明（五.防水混凝土）")
        self.assertEqual(rows["st:84944:940C1"]["text"], "列：符号｜格：A")
        self.assertEqual([row["id"] for row in rows.values() if re.search(r"%%13[0-3]", row["text"] + row["place"])], [])

    def test_cache(self) -> None:
        self.assertIs(build_project_evidence(self.port), self.evidence)
        self.assertIs(self.evidence.skeleton, build_project_evidence(self.port).skeleton)

    def test_rebuilds_are_byte_identical_and_independent_of_hash_seed(self) -> None:
        first = self.evidence.to_json()
        sheets = [load_sheet(self.port, drawing_id) for drawing_id in self.port.drawing_ids()]
        rebuilt = evidence_from_sheets(sheets)
        self.assertEqual(rebuilt.to_json(), first)
        self.assertEqual(rebuilt.input_key, self.evidence.input_key)
        digest = hashlib.sha256(first.encode("utf-8")).hexdigest()
        code = (
            "import hashlib; from cdm_ir.capabilities.sheet_entities import CompilerSheetEntityPort; "
            "from cdm_ir.disciplines.structure.extractors.readers.evidence_index import build_project_evidence; "
            f"print(hashlib.sha256(build_project_evidence(CompilerSheetEntityPort({str(REAL_OUTPUTS)!r})).to_json().encode('utf-8')).hexdigest())"
        )
        runs = [
            subprocess.Popen([sys.executable, "-c", code], cwd=REPO_ROOT, env={**os.environ, "PYTHONHASHSEED": seed, "PYTHONDONTWRITEBYTECODE": "1"},
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            for seed in ("0", "31337")
        ]
        for run in runs:
            out, err = run.communicate(timeout=600)
            self.assertEqual(run.returncode, 0, err[-2000:])
            self.assertEqual(out.strip(), digest)

    def test_cold_build_within_budget(self) -> None:
        self.assertLessEqual(self.cold_cpu_seconds, 7.5)
        load = os.getloadavg()[0] if hasattr(os, "getloadavg") else 0.0
        cpus = os.cpu_count() or 1
        if self.cold_seconds > 5.0 and load > cpus / 2:
            self.skipTest(f"cold build {self.cold_seconds:.2f} s with load average {load:.1f} on {cpus} CPUs")
        self.assertLessEqual(self.cold_seconds, 5.0)


if __name__ == "__main__":
    unittest.main()
