# -*- coding: utf-8 -*-
"""P4 模板可读性回归：

- ``样式设置`` 表 A 列预填中文显示名、C 列单位、D 列说明（默认值/单位/合法值示例）；
- 中文显示名与英文规范名双向解析，同一份样式解析结果一致；
- 重复升级不增行；含英文旧行的表原地升级，不覆盖用户值与说明；
- compare 生成器模板经 ``ensure_style_sheets`` 预填中文。
"""
from pathlib import Path
import sys
import tempfile
import unittest

from openpyxl import Workbook, load_workbook

RAMAN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAMAN))

import _style_resolve as sr  # noqa: E402
from plot_style import STYLE_FIELDS  # noqa: E402


class PrefillTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "style.xlsx"
        Workbook().save(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def _rows(self, wb):
        ws = wb[sr.GLOBAL_SHEET]
        rows = {}
        for cells in ws.iter_rows(min_row=2, max_col=4, values_only=True):
            if cells[0]:
                rows[sr.resolve_field(cells[0])] = cells
        return ws, rows

    def test_template_columns_chinese_units_and_descriptions(self):
        sr.ensure_style_sheets(str(self.path))
        wb = load_workbook(self.path)
        ws, rows = self._rows(wb)
        try:
            self.assertEqual(set(rows), set(STYLE_FIELDS))
            self.assertEqual(ws.max_row, 1 + len(STYLE_FIELDS))
            for field in STYLE_FIELDS:
                a, _b, c, d = rows[field]
                self.assertEqual(str(a).strip(), sr.display_name(field), field)
                self.assertEqual(str(c or "").strip(), sr._unit(field), field)
                self.assertTrue(str(d or "").strip(), field)
                if sr._unit(field) == "pt":
                    self.assertIn("pt（不是 px）", str(d), field)
            desc = {f: rows[f][3] for f in rows}
            self.assertIn("只改图例文字", desc["legend_text_color"])
            self.assertIn("系列标记", desc["legend_text_color"])
            self.assertIn("分号分隔", desc["series_colors"])
            self.assertIn("按系列顺序循环", desc["series_colors"])
            self.assertIn("outside right", desc["legend_location"])
            self.assertIn("是 / 否", desc["grid_enabled"])
            self.assertIn("png", desc["output_formats"])
            self.assertIn("pdf", desc["output_formats"])
            self.assertIn("svg", desc["output_formats"])
        finally:
            wb.close()

    def test_idempotent_second_run_adds_no_rows(self):
        sr.ensure_style_sheets(str(self.path))
        wb = load_workbook(self.path)
        n_first = wb[sr.GLOBAL_SHEET].max_row
        wb.close()

        changed = sr.ensure_style_sheets(str(self.path))
        wb = load_workbook(self.path)
        n_second = wb[sr.GLOBAL_SHEET].max_row
        wb.close()
        self.assertFalse(changed)
        self.assertEqual(n_first, n_second)

    def test_legacy_english_rows_upgrade_in_place(self):
        wb = Workbook()
        ws = wb.active
        ws.title = sr.GLOBAL_SHEET
        ws.append(list(sr.GLOBAL_HEADER))
        # 英文旧行：有值、说明为空；另一行用户已自填说明，必须原样保留。
        ws.append(["tick_font_size_pt", "11", "pt", None])
        ws.append(["legend_location", "upper right", "", "我的图例说明"])
        wb.save(self.path)
        wb.close()

        sr.ensure_style_sheets(str(self.path))
        wb = load_workbook(self.path)
        ws, rows = self._rows(wb)
        try:
            self.assertEqual(ws.max_row, 1 + len(STYLE_FIELDS))
            legacy = [
                str(cells[0]) for cells in
                ws.iter_rows(min_row=2, max_col=1, values_only=True) if cells[0]
            ]
            # 旧英文行未被改写成中文，也没有追加重复行。
            self.assertIn("tick_font_size_pt", legacy)
            self.assertIn("legend_location", legacy)
            self.assertEqual(legacy.count("tick_font_size_pt"), 1)
            self.assertEqual(legacy.count("legend_location"), 1)
            self.assertEqual(rows["tick_font_size_pt"][1], "11")
            self.assertTrue(str(rows["tick_font_size_pt"][3] or "").strip())
            self.assertEqual(rows["legend_location"][3], "我的图例说明")
        finally:
            wb.close()

        # 第二次升级后行数与内容均不再变化。
        sr.ensure_style_sheets(str(self.path))
        wb = load_workbook(self.path)
        self.assertEqual(wb[sr.GLOBAL_SHEET].max_row, 1 + len(STYLE_FIELDS))
        wb.close()

    def test_compare_generator_prefills_chinese(self):
        from compare_config import write_compare_workbook
        write_compare_workbook(str(self.path), overwrite=True)
        wb = load_workbook(self.path)
        try:
            self.assertIn(sr.GLOBAL_SHEET, wb.sheetnames)
            ws = wb[sr.GLOBAL_SHEET]
            names = [str(c[0]).strip() for c in
                     ws.iter_rows(min_row=2, max_col=1, values_only=True) if c[0]]
            self.assertEqual(len(names), len(STYLE_FIELDS))
            self.assertIn("刻度字号_pt", names)
            self.assertIn("图例位置", names)
            for cells in ws.iter_rows(min_row=2, max_col=4, values_only=True):
                self.assertTrue(str(cells[3] or "").strip())
        finally:
            wb.close()


class ParseRoundTripTests(unittest.TestCase):
    def test_chinese_dict_matches_english_canonical(self):
        english = {
            "tick_font_size_pt": "11",
            "legend_location": "outside right",
            "peak_label_font_size_pt": "9",
            "grid_enabled": "是",
            "legend_text_color": "#112233",
        }
        chinese = {
            "刻度字号_pt": "11",
            "图例位置": "outside right",
            "峰值标注字号_pt": "9",
            "网格线": "是",
            "图例文字颜色": "#112233",
        }
        state_en = sr.resolve_raman_style(None, english)
        state_zh = sr.resolve_raman_style(None, chinese)
        for field in STYLE_FIELDS:
            self.assertEqual(getattr(state_en.style, field),
                             getattr(state_zh.style, field), field)
            self.assertEqual(state_en.sources[field],
                             state_zh.sources[field], field)

    def test_bidirectional_mapping_is_consistent(self):
        for field in STYLE_FIELDS:
            display = sr.display_name(field)
            self.assertEqual(sr.resolve_field(display), field)
            self.assertEqual(sr.resolve_field(field), field)


if __name__ == "__main__":
    unittest.main()
