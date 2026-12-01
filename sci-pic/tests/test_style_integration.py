# -*- coding: utf-8 -*-
"""P2 integration tests for SCI-Pic and Nano additive style configuration."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from uuid import uuid4
import warnings

import matplotlib
matplotlib.use("Agg")

SCIPIC = Path(__file__).resolve().parents[1]
WORKSPACE = SCIPIC.parent
NANO = WORKSPACE / "Nano"
for item in (WORKSPACE, SCIPIC):
    if str(item) not in sys.path:
        sys.path.insert(0, str(item))

from openpyxl import load_workbook  # noqa: E402
from plot_style import StyleInputError  # noqa: E402
import style_integration as sci_style  # noqa: E402
import plot_sci_pic  # noqa: E402

def _test_root(case):
    root = WORKSPACE / "_style_p2_test" / ("case_" + uuid4().hex)
    root.mkdir(parents=True, exist_ok=False)
    case.addCleanup(shutil.rmtree, root, True)
    return root

NANO_ENERGY_RAMP = sci_style.NANO_ENERGY_RAMP
SCIPIC_OPTIONAL_ROWS = sci_style.SCIPIC_OPTIONAL_ROWS
load_style_config = sci_style.load_style_config
resolve_project_style = sci_style.resolve_project_style
resolved_config_payload = sci_style.resolved_config_payload
upgrade_workbook_copy = sci_style.upgrade_workbook_copy

import importlib.util  # noqa: E402
_spec = importlib.util.spec_from_file_location("nano_p2_style", NANO / "style_integration.py")
nano_style = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(nano_style)


class PrecedenceTests(unittest.TestCase):
    def test_precedence_and_units(self):
        base = plot_sci_pic.load_input(SCIPIC / "templates" / "sci_pic.xlsx")[2]
        style, sources, units = resolve_project_style(
            "sci-pic", base, project_defaults={"tick_font_size_pt": 7, "dpi": 240},
            explicit_overrides={"tick_font_size_pt": 9})
        self.assertEqual(style.tick_font_size_pt, 9)
        self.assertEqual(sources["tick_font_size_pt"], "cli")
        self.assertEqual(style.dpi, 600)
        self.assertEqual(sources["dpi"], "excel")

        settings = {**base, "刻度字号_pt": None, "分辨率_dpi": None}
        config_path = _test_root(self)
        self.addCleanup(shutil.rmtree, config_path, True)
        overlay = config_path / "style.json"
        overlay.write_text(json.dumps({"刻度字号_pt": 12, "dpi": 300}), encoding="utf-8")
        style, sources, _ = resolve_project_style(
            "sci-pic", settings, overlay, project_defaults={"tick_font_size_pt": 7, "dpi": 240},
            row_settings={"dpi": 400}, explicit_overrides={"tick_font_size_pt": "14pt"})
        self.assertEqual(style.tick_font_size_pt, 14)
        self.assertEqual(sources["tick_font_size_pt"], "cli")
        self.assertEqual(style.dpi, 400)
        self.assertEqual(sources["dpi"], "row")
        self.assertEqual(units["font_sizes"], "pt")
        self.assertEqual(units["line_and_axes"], "pt")
        self.assertEqual(units["dpi"], "dpi")

    def test_blank_cells_inherit(self):
        base = plot_sci_pic.load_input(SCIPIC / "templates" / "sci_pic.xlsx")[2]
        style, sources, _ = resolve_project_style("sci-pic", {**base, "刻度字号_pt": "  "})
        self.assertEqual(style.tick_font_size_pt, 7)
        self.assertEqual(sources["tick_font_size_pt"], "project")

    def test_unknown_warns_and_strict_raises(self):
        base = plot_sci_pic.load_input(SCIPIC / "templates" / "sci_pic.xlsx")[2]
        settings = {**base, "未知样式参数": 9}
        locations = {"未知样式参数": "设置!A99"}
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            resolve_project_style("sci-pic", settings, location=locations)
        self.assertTrue(any("未知样式参数" in str(item.message)
                            and "设置!A99" in str(item.message) for item in caught))
        with self.assertRaises(StyleInputError) as ctx:
            resolve_project_style("sci-pic", settings, location=locations, strict=True)
        self.assertIn("未知样式参数", str(ctx.exception))
        self.assertIn("设置!A99", str(ctx.exception))

    def test_nano_defaults_and_palette_untouched(self):
        style, sources, units = nano_style.resolve_nano_style({"图标题字号_pt": 12})
        self.assertEqual(style.figure_title_font_size_pt, 12)
        self.assertEqual(sources["figure_title_font_size_pt"], "excel")
        self.assertEqual(style.tick_font_size_pt, 7)
        self.assertEqual(sources["tick_font_size_pt"], "project")
        self.assertEqual(units["font_sizes"], "pt")
        self.assertEqual(NANO_ENERGY_RAMP[4], "#E3A857")
        self.assertNotIn("#D8C69A", NANO_ENERGY_RAMP)
        payload = nano_style.plot_with_style([("sample", [1, 2])])["resolved_config"]
        self.assertEqual(payload["project"], "nano")
        self.assertEqual(payload["values"]["tick_font_size_pt"]["unit"], "pt")
        with self.assertRaises(ValueError):
            resolve_project_style("ra", {})


class WorkbookAndCliTests(unittest.TestCase):
    def test_style_rows_are_additive_only(self):
        root = _test_root(self)
        self.addCleanup(shutil.rmtree, root, True)
        source = SCIPIC / "templates" / "sci_pic.xlsx"
        output = root / "sci_pic.upgraded.xlsx"
        before = load_workbook(source)
        original_sheets = list(before.sheetnames)
        original_a10 = before["设置"]["A10"].value
        original_b5 = before["设置"]["B5"].value
        before.close()
        info = upgrade_workbook_copy(source, output)
        self.assertEqual(info["output_path"], str(output))
        upgraded = load_workbook(output)
        self.assertEqual(upgraded.sheetnames, original_sheets)
        self.assertEqual(upgraded["设置"]["A10"].value, original_a10)
        self.assertEqual(upgraded["设置"]["B5"].value, original_b5)
        for name, _, _ in SCIPIC_OPTIONAL_ROWS:
            if name in ("峰值标注字号_pt", "最小标注字号_pt"):
                continue
            self.assertIn(name, resolve_project_style.__globals__["_style_settings"]({name: 1}))
        upgraded.close()
        with self.assertRaises(ValueError):
            upgrade_workbook_copy(source, output)

    def test_json_overlay_locations(self):
        root = _test_root(self)
        self.addCleanup(shutil.rmtree, root, True)
        overlay = root / "style.json"
        overlay.write_text(json.dumps({"图例位置": "outside right", "系列颜色": "#112233;#445566"}), encoding="utf-8")
        settings, locations = load_style_config(overlay)
        self.assertEqual(settings["图例位置"], "outside right")
        self.assertIn("style.json:图例位置", locations["图例位置"])

    def test_cli_preserves_legacy_without_flags(self):
        root = _test_root(self)
        self.addCleanup(shutil.rmtree, root, True)
        out = root / "legacy"
        proc = subprocess.run(
            [sys.executable, str(SCIPIC / "plot_sci_pic.py"),
             "--excel", str(SCIPIC / "templates" / "sci_pic.xlsx"), "--out", str(out)],
            cwd=WORKSPACE, capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        runs = list(out.glob("*"))
        self.assertEqual(len(runs), 1)
        info = json.loads((runs[0] / "run_info.json").read_text(encoding="utf-8"))
        self.assertNotIn("_style_context", info["settings"])
        self.assertTrue((runs[0] / "roughness.png").exists())
        self.assertTrue((runs[0] / "roughness.pdf").exists())
        self.assertTrue((runs[0] / "roughness.svg").exists())

    def test_cli_style_config_writes_resolved(self):
        root = _test_root(self)
        self.addCleanup(shutil.rmtree, root, True)
        out = root / "styled"
        overlay = root / "style.json"
        overlay.write_text(json.dumps({
            "图标题字号_pt": "12pt", "图例位置": "outside right",
            "系列颜色": "#112233;#445566", "输出格式": "png",
            "网格线": "否", "字体": "Arial"}), encoding="utf-8")
        resolved = root / "resolved_config.json"
        proc = subprocess.run(
            [sys.executable, str(SCIPIC / "plot_sci_pic.py"),
             "--excel", str(SCIPIC / "templates" / "removal_rate.xlsx"), "--out", str(out),
             "--style-config", str(overlay), "--write-resolved", str(resolved)],
            cwd=WORKSPACE, capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        runs = list(out.glob("*"))
        self.assertEqual(len(runs), 1)
        self.assertTrue((runs[0] / "removal_rate.png").exists())
        self.assertFalse((runs[0] / "removal_rate.pdf").exists())
        info = json.loads((runs[0] / "run_info.json").read_text(encoding="utf-8"))
        self.assertGreater(info["settings"]["_legend_dimensions_px"]["width"], 0)
        payload = json.loads(resolved.read_text(encoding="utf-8"))
        self.assertEqual(payload["values"]["figure_title_font_size_pt"]["value"], 12)
        self.assertEqual(payload["values"]["figure_title_font_size_pt"]["unit"], "pt")
        self.assertEqual(payload["values"]["figure_title_font_size_pt"]["source"], "excel")
        self.assertEqual(payload["values"]["grid_enabled"]["value"], False)
        self.assertEqual(payload["values"]["series_colors"]["value"], ["#112233", "#445566"])

    def test_strict_cli_rejects_unknown(self):
        root = _test_root(self)
        self.addCleanup(shutil.rmtree, root, True)
        overlay = root / "bad.json"
        overlay.write_text(json.dumps({"完全未知键": 1}), encoding="utf-8")
        proc = subprocess.run(
            [sys.executable, str(SCIPIC / "plot_sci_pic.py"),
             "--excel", str(SCIPIC / "templates" / "sci_pic.xlsx"),
             "--out", str(root / "out"), "--style-config", str(overlay), "--style-strict"],
            cwd=WORKSPACE, capture_output=True, text=True, encoding="utf-8", errors="replace",
            env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        self.assertEqual(proc.returncode, 1)
        self.assertIn("完全未知键", proc.stderr)


if __name__ == "__main__":
    unittest.main()
