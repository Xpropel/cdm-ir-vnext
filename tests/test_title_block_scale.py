from __future__ import annotations

import unittest

from cdm_ir.capabilities.intake_tools import _merge_title_fields


class TitleBlockScaleTests(unittest.TestCase):
    def test_the_frame_factor_is_not_the_title_block_scale(self) -> None:
        header = {"title": "二层梁配筋图", "scale_factor": 1.0}
        self.assertIsNone(_merge_title_fields({}, header, {}, "SHEET1")[3])
        self.assertEqual(_merge_title_fields({"title": "二层梁配筋图", "scale": "1:100"}, header, {}, "SHEET1")[3], "1:100")
        self.assertEqual(_merge_title_fields({}, header, {"scale": "1:50"}, "SHEET1")[3], "1:50")


if __name__ == "__main__":
    unittest.main()
