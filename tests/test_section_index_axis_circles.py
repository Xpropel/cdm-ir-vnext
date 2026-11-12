from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from cdm_ir.capabilities.p1_extractors import _axis_label_circles
from tests.test_readers_common import Rows, synthetic_sheet


class AxisLabelCircleTests(unittest.TestCase):
    def test_axis_number_circles_are_not_index_bubbles(self) -> None:
        rows = Rows()
        for x in (200.0, 300.0):
            rows.line(x, 100.0, x, 400.0, "AXIS")
        made = {"on_axis_layer": rows.circle(200.0, 420.0, 4, "AXIS-DIM")}
        rows.text("4", 198.0, 418.0, 3, "AXIS-DIM")
        made["stacked"] = rows.circle(300.0, 420.0, 4, "0")
        rows.text("7", 298.0, 418.0, 3, "0")
        made["index"] = rows.circle(250.0, 250.0, 4, "0")
        rows.text("2", 248.0, 251.0, 3, "0")
        sheet = synthetic_sheet(rows.rows, "AXC1")
        axes = [SimpleNamespace(orientation="vertical", coord=200.0, label="4"), SimpleNamespace(orientation="vertical", coord=300.0, label="7")]
        view = SimpleNamespace(axes=axes)
        bubbles = [
            {"drawing_number": "AXC1", "source_record_id": f"source-record:libredwg:fixture:{made[name]}", "mark": mark}
            for name, mark in (("on_axis_layer", "4"), ("stacked", "7"), ("index", "2"))
        ]
        port = SimpleNamespace(root="/fixture")
        with (
            mock.patch("cdm_ir.capabilities.sheet_entities.CompilerSheetEntityPort"),
            mock.patch("cdm_ir.disciplines.structure.extractors.readers.load_sheet", return_value=sheet),
            mock.patch("cdm_ir.disciplines.structure.extractors.readers.split_subviews", return_value=(view,)),
        ):
            found = _axis_label_circles(port, bubbles)
        self.assertEqual(found, {("AXC1", made["on_axis_layer"]), ("AXC1", made["stacked"])})
        self.assertEqual(_axis_label_circles(SimpleNamespace(), bubbles), set())


if __name__ == "__main__":
    unittest.main()
