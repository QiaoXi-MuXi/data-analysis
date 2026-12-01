# -*- coding: utf-8 -*-
"""P2A unit tests for the Nanoindentation Analysis shared-style adapter.

Covers: project defaults, Excel override, blank-cell inheritance, invalid
colour/font-size/location, legacy workbook missing style fields, additive
idempotent workbook upgrade, sample-colour priority, energy ramp aliases,
resolved-config sources, and CLI precedence.
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[2]
NANO = ROOT / "Nanoindentation Analysis"
for _p in (str(NANO), str(ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import nano_config  # noqa: E402
import nano_style  # noqa: E402
from plot_style import StyleInputError  # noqa: E402

FIXTURE = (ROOT / "_style_baseline_20261125" / "fixtures" / "Nano"
           / "config.xlsx")


def _state(rows=None, cfg=None, cli=None, workbook_name=None):
    return nano_style.build_state(cfg, rows or {}, cli_overrides=cli,
                                  workbook_name=workbook_name)


class DefaultsTests(unittest.TestCase):
    def test_project_defaults_match_legacy_look(self):
        state = _state()
        s = state.style
        self.assertEqual(s.figure_title_font_size_pt, 8.0)
        self.assertEqual(s.axis_title_font_size_pt, 8.0)
        self.assertEqual(s.tick_font_size_pt, 7.0)
        self.assertEqual(s.legend_font_size_pt, 7.0)
        self.assertEqual(s.value_label_font_size_pt, 8.0)
        self.assertEqual(s.line_width_pt, 0.75)
        self.assertEqual(s.axis_line_width_pt, 0.7)
        self.assertEqual(s.legend_location, "auto")
        self.assertEqual(s.legend_text_color, "#222222")
        self.assertEqual(s.background_color, "#FFFFFF")
        self.assertEqual(s.grid_color, "#D9D9D9")
        self.assertEqual(s.dpi, 600)
        # Unresolved fields keep the project-layer source, not schema default.
        self.assertEqual(state.sources["tick_font_size_pt"], "project")
        self.assertEqual(state.sources["dpi"], "project")


class OverrideTests(unittest.TestCase):
    def test_excel_values_resolve_with_excel_source(self):
        state = _state({"刻度字号_pt": 9, "线宽_pt": "1.2",
                        "图例文字颜色": "#112233"})
        self.assertEqual(state.style.tick_font_size_pt, 9.0)
        self.assertEqual(state.sources["tick_font_size_pt"], "excel")
        self.assertEqual(state.style.line_width_pt, 1.2)
        self.assertEqual(state.sources["line_width_pt"], "excel")
        self.assertEqual(state.style.legend_text_color, "#112233")
        self.assertEqual(state.sources["legend_text_color"], "excel")

    def test_blank_cells_inherit_lower_layer(self):
        state = _state({"图例字号_pt": "  ", "背景颜色": "", "网格线": None})
        self.assertEqual(state.style.legend_font_size_pt, 7.0)
        self.assertEqual(state.sources["legend_font_size_pt"], "project")
        self.assertEqual(state.style.background_color, "#FFFFFF")
        self.assertEqual(state.sources["background_color"], "project")

    def test_cli_beats_excel(self):
        state = _state({"分辨率_dpi": 300}, cli={"dpi": 600})
        self.assertEqual(state.style.dpi, 600)
        self.assertEqual(state.sources["dpi"], "cli")

    def test_invalid_color_rejected(self):
        with self.assertRaises(StyleInputError):
            _state({"图例文字颜色": "red"})
        with self.assertRaises(StyleInputError):
            _state({"背景颜色": "#12345"})

    def test_invalid_font_size_and_range_rejected(self):
        with self.assertRaises(StyleInputError):
            _state({"刻度字号_pt": "abc"})
        with self.assertRaises(StyleInputError):
            _state({"刻度字号_pt": 80})

    def test_invalid_dpi_and_location_rejected(self):
        with self.assertRaises(StyleInputError):
            _state({"分辨率_dpi": 50})
        with self.assertRaises(StyleInputError):
            _state({"图例位置": "middle"})

    def test_invalid_series_color_segment_rejected(self):
        with self.assertRaises(StyleInputError):
            _state({"系列颜色": "#112233;#"})


class LegacyWorkbookTests(unittest.TestCase):
    def test_old_fixture_without_style_columns_runs(self):
        settings, global_rows = nano_config.read_workbook(FIXTURE)
        state = _state(global_rows)
        # Missing style fields fall back to project defaults without errors.
        self.assertEqual(state.style.tick_font_size_pt, 7.0)
        self.assertEqual(state.style.dpi, 600)
        # Legacy business keys are kept out of the shared style resolver.
        self.assertNotIn("绘图dpi", state.sources)
        # The fixture's named alias resolves to the Nano v1 ramp.
        self.assertEqual(state.ramp, nano_style.NANO_ENERGY_RAMP_V1)
        self.assertTrue(state.ramp_source.startswith("excel:alias:coldwarm"))
        # Sample mapping survives from the legacy 样品配色 row.
        self.assertEqual(state.sample_colors["A"], "#E01B24")
        self.assertEqual(state.color_sources["A"], "excel")

    def test_upgrade_is_additive_and_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "config.xlsx"
            shutil.copy2(FIXTURE, src)
            # A self-built user sheet must survive the additive upgrade.
            wb0 = load_workbook(src)
            wb0.create_sheet("我的备注")
            wb0.save(src)
            wb0.close()

            first = nano_config.upgrade_workbook(src, output=Path(tmp) / "up1.xlsx")
            second = nano_config.upgrade_workbook(first,
                                                  output=Path(tmp) / "up2.xlsx")

            def keys_and_values(path):
                wb = load_workbook(path)
                ws = wb["全局设置"]
                rows = [(str(r[0]).strip(), r[1]) for r in ws.iter_rows(
                    min_row=2, max_col=2, values_only=True) if r[0] is not None]
                wb.close()
                return rows

            rows1 = keys_and_values(first)
            rows2 = keys_and_values(second)
            self.assertEqual(rows1, rows2)  # second run appends nothing
            keys1 = [k for k, _ in rows1]
            self.assertIn("刻度字号_pt", keys1)
            self.assertIn("图标题字号_pt", keys1)
            # Existing user value preserved.
            values1 = dict(rows1)
            self.assertEqual(str(values1["能量色阶"]), "coldwarm")
            # Self-built sheet preserved.
            wb = load_workbook(first)
            self.assertIn("我的备注", wb.sheetnames)
            wb.close()
            # Source workbook was not overwritten by default.
            self.assertTrue(src.exists())
            self.assertNotEqual(src.resolve(), first.resolve())


class ColorPriorityTests(unittest.TestCase):
    def test_sample_mapping_beats_series_cycle(self):
        state = _state({"样品配色": "A:#112233;B:#445566",
                        "系列颜色": "#778899;#AABBCC"})
        self.assertEqual(state.sample_colors["A"], "#112233")
        self.assertEqual(state.sample_colors["B"], "#445566")
        self.assertEqual(state.color_sources["A"], "excel")
        self.assertEqual(state.series_cycle, ("#778899", "#AABBCC"))
        # A sample not listed in the mapping later falls back to the cycle.
        styles = {s: state.sample_color(s, state.series_cycle[i % 2])
                  for i, s in enumerate(["C", "D"])}
        self.assertEqual(styles["C"], "#778899")
        self.assertEqual(styles["D"], "#AABBCC")


class RampAliasTests(unittest.TestCase):
    def test_nano_ramp_keeps_original_anchors(self):
        ramp, source = nano_style.resolve_ramp("coldwarm")
        self.assertEqual(ramp, nano_style.NANO_ENERGY_RAMP_V1)
        self.assertEqual(ramp[4], "#E3A857")
        self.assertNotIn("#D8C69A", ramp)

    def test_scipic_alias_keeps_sand_anchor(self):
        ramp, _ = nano_style.resolve_ramp("sci-pic")
        self.assertIn("#D8C69A", ramp)
        self.assertEqual(ramp[5], "#E3A857")

    def test_explicit_hex_list_passes_through(self):
        ramp, source = nano_style.resolve_ramp("#08306B;#8C1A1A")
        self.assertEqual(ramp, ("#08306B", "#8C1A1A"))
        self.assertTrue(source.endswith("list"))

    def test_unknown_alias_falls_back_to_nano_ramp(self):
        ramp, source = nano_style.resolve_ramp("no-such-ramp")
        self.assertEqual(ramp, nano_style.NANO_ENERGY_RAMP_V1)
        self.assertTrue(source.endswith("fallback"))


class ResolvedConfigTests(unittest.TestCase):
    def test_payload_has_value_unit_source_and_schema(self):
        state = _state({"刻度字号_pt": 9}, workbook_name="config.xlsx")
        payload = nano_style.resolved_config_payload(state)
        self.assertEqual(payload["schema_version"], 1)
        self.assertEqual(payload["project"], "nano")
        entry = payload["values"]["tick_font_size_pt"]
        self.assertEqual(entry["value"], 9.0)
        self.assertEqual(entry["unit"], "pt")
        self.assertEqual(entry["source"], "excel")
        # Only the workbook basename is recorded, never an absolute path.
        self.assertEqual(payload["workbook"], "config.xlsx")
        self.assertNotIn(":", payload["workbook"].replace(".xlsx", ""))
        self.assertIn("energy_ramp", payload["project_specific"])
        self.assertIn("sample_color_sources", payload["project_specific"])

    def test_write_resolved_config_is_serializable(self):
        state = _state({"图例字号_pt": 8}, workbook_name="config.xlsx")
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "resolved_config.json"
            nano_style.write_resolved_config(out, state)
            payload = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(payload["project"], "nano")
            self.assertEqual(payload["values"]["legend_font_size_pt"]["unit"], "pt")


if __name__ == "__main__":
    unittest.main()
