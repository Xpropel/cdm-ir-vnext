from __future__ import annotations

import unittest

from cdm_ir.capabilities.structure_specialist_ground import _not_project_fact_reasons


def candidate(prop: str, value: str, clause: str, matched: str | None = None, raw_text: str | None = None) -> dict:
    return {
        "property": prop,
        "value": {"raw": value},
        "raw_text": clause if raw_text is None else raw_text,
        "source": {"locator": {"clause_text": clause, "matched_text": matched or value}},
    }


CITED = "cited_standard_not_project_fact"
TITLE = "drawing_title_not_project_fact"


class NotProjectFactTests(unittest.TestCase):
    def test_foundation_types_named_by_a_cited_title(self) -> None:
        for value, clause, reasons in (
            ("条形基础", "2.构造做法详见16G101-3平法制图规则和构造详图(独立基础,条形基础,桩基承台)", (CITED,)),
            ("箱形基础", "5.《建筑地基基础设计规范》及<<箱形基础技术规程>>", (CITED,)),
            ("独立基础", "1.本工程采用柱下独立基础(详见基础平面)", ()),
            ("独立基础", "1.独立基础构造详见16G101-3(独立基础)", ()),
            ("筏板基础", "1.本工程采用筏板基础,做法见《地基规范》", ()),
        ):
            with self.subTest(clause=clause):
                self.assertEqual(_not_project_fact_reasons(candidate("foundation_type", value, clause)), reasons)

    def test_levels_read_from_a_drawing_title(self) -> None:
        for clause, raw_text, reasons in (
            ("基础顶面至标高4.150m墙柱平面图", None, (TITLE,)),
            ("屋面(标高18.30m)", "A | 屋面至机房屋面(标高18.30m)柱定位图 | 3600", (TITLE,)),
            ("此独立基础底标高-2.500m", None, ()),
            ("1.筏板底标高-4.200m,垫层厚100", None, ()),
            ("基础底标高-1.800m", "基础详图 | 基础底标高-1.800m", ()),
        ):
            with self.subTest(clause=clause):
                found = candidate("foundation_elevation", clause.split("标高")[-1][:6], clause, raw_text=raw_text)
                self.assertEqual(_not_project_fact_reasons(found), reasons)

    def test_other_properties_are_left_alone(self) -> None:
        self.assertEqual(_not_project_fact_reasons(candidate("concrete_grade", "C30", "详见《混凝土规范》(C30)")), ())
        self.assertEqual(_not_project_fact_reasons(candidate("floor_elevation", "4.150", "基础顶面至标高4.150m墙柱平面图")), ())


if __name__ == "__main__":
    unittest.main()
