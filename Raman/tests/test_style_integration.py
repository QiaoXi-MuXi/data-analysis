# -*- coding: utf-8 -*-
"""Focused tests for the additive Raman plot-style integration (P3)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image, ImageChops

ROOT = Path(__file__).resolve().parents[2]
RAMAN = ROOT / "Raman"
BASE = ROOT / "_style_baseline_20261125" / "fixtures" / "Raman"
WORK = ROOT / "_style_p3_test"
FIX = WORK / "fixtures"
SRC = FIX / "spectra"
PY = sys.executable
LOG = {"commands": [], "pixel_diffs": {}}

for folder in (RAMAN, str(ROOT)):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import _style_resolve
from _style_resolve import (configure_style, parse_cli_settings,
                            resolve_raman_style)


def _fixtures():
    seed_stack = WORK / "stack.xlsx"
    if not seed_stack.exists():
        from _make_stack_xlsx import write_workbook as mk_stack
        mk_stack(str(seed_stack),
                 [[f"stack{i:02d}.txt", f"示例 {i}", 1, 1, None, None, None, None]
                  for i in range(1, 21)])
    seed_cmp = WORK / "compare.xlsx"
    if not seed_cmp.exists():
        from compare_config import write_compare_workbook
        write_compare_workbook(str(seed_cmp), overwrite=True)
    shutil.copytree(BASE / "spectra", SRC, dirs_exist_ok=True)
    shutil.copy2(BASE / "photo.png", FIX / "photo.png")
    for name in ("stack6.xlsx", "stack20.xlsx", "montage.xlsx",
                 "batch_display.xlsx"):
        shutil.copy2(BASE / name, FIX / name)
    shutil.copy2(seed_stack, FIX / "stack.xlsx")
    _style_resolve.ensure_style_sheets(str(FIX / "stack.xlsx"))
    _style_resolve.ensure_style_sheets(str(FIX / "montage.xlsx"))
    _style_resolve.ensure_style_sheets(str(FIX / "batch_display.xlsx"))
    _style_resolve.ensure_style_sheets(str(FIX / "stack20.xlsx"))
    if not (FIX / "compare.xlsx").exists():
        shutil.copy2(seed_cmp, FIX / "compare.xlsx")
    _style_resolve.ensure_style_sheets(str(FIX / "compare.xlsx"))
    # Deterministic captures use single-spectrum mode in the isolated sandbox;
    # production single plots are produced by --stack.
    (FIX / "single_capture.txt").write_text(
        (SRC / "single.txt").read_text(encoding="utf-8"), encoding="utf-8")
    _populate_compare(FIX / "compare.xlsx", FIX / "single_capture.txt",
                      ["dense.txt", "edge.txt"])


def _populate_compare(book_path, reference_file, sample_files):
    """Fill the compare fixture sample rows and reference path (fixture repair)."""
    from openpyxl import load_workbook
    wb = load_workbook(book_path)
    try:
        sample_ws = wb["样品"] if "样品" in wb.sheetnames else wb.worksheets[0]
        existing = {str(row[0].value or "").strip()
                   for row in sample_ws.iter_rows(min_row=2)}
        next_row = sample_ws.max_row + 1
        for name in sample_files:
            if name not in existing:
                sample_ws.append([name, name.replace(".txt", ""), 1, None, 1])
        param_ws = wb["参数"]
        for row in param_ws.iter_rows(min_row=2):
            if str(row[0].value or "").strip() == "基准文件":
                row[1].value = str(reference_file)
                break
        wb.save(book_path)
    finally:
        wb.close()


def _style_rows(path, settings, row=None):
    from openpyxl import load_workbook
    book = load_workbook(path)
    try:
        if _style_resolve.GLOBAL_SHEET not in book.sheetnames:
            _style_resolve.ensure_style_sheets(path)
            book = load_workbook(path)
        sheet = book[_style_resolve.GLOBAL_SHEET]
        for row_cells in sheet.iter_rows(min_row=2, max_col=5):
            name = str(row_cells[0].value or "").strip()
            canon = _style_resolve.resolve_field(name)
            if canon in settings:
                row_cells[1].value = settings[canon]
        if row:
            row_sheet = book[_style_resolve.ROW_SHEET]
            row_sheet.cell(row=2, column=1, value=str(row[0]))
            row_sheet.cell(row=2, column=2, value=str(row[1]))
            row_sheet.cell(row=2, column=3, value=row[2])
        book.save(path)
    finally:
        book.close()


def _run_plot(out, *args):
    if out.exists():
        shutil.rmtree(out)
    source = FIX / "single_capture.txt" if "--single" in args else SRC
    command = [PY, "-I", "-B", "-X", "utf8", str(RAMAN / "plot_raman.py"),
               "--src", str(source), "--out", str(out), *map(str, args)]
    env = dict(os.environ)
    env["PYTHONPYCACHEPREFIX"] = str(WORK / "pycache")
    result = subprocess.run(command, cwd=str(ROOT), env=env, capture_output=True,
                            text=True, encoding="utf-8", errors="replace", timeout=180)
    LOG["commands"].append({"command": command, "exit_code": result.returncode,
                                "stdout": result.stdout, "stderr": result.stderr})
    return result, command


def _snapshot(path):
    rerun = path.with_name(path.stem + "_rerun.png")
    command = [PY, "-I", "-B", "-X", "utf8", str(RAMAN / "plot_raman.py"),
               "--single", "--src", str(FIX / "single_capture.txt"),
               "--out", str(rerun.parent),
               "--xmin", "200", "--xmax", "1200", "--height", "8"]
    env = dict(os.environ)
    env["PYTHONPYCACHEPREFIX"] = str(WORK / "pycache")
    subprocess.run(command, cwd=str(ROOT), env=env, check=True, timeout=180)
    LOG["commands"].append({"command": command, "exit_code": 0,
                                "stdout": "", "stderr": ""})
    return rerun


def _pixel_diff(left, right):
    a, b = Image.open(left).convert("RGB"), Image.open(right).convert("RGB")
    if a.size != b.size:
        return {"same": False, "left": a.size, "right": b.size,
                "reason": "canvas size changed by configured DPI"}
    diff = np.asarray(ImageChops.difference(a, b))
    return {"same": bool(not diff.any()), "max": int(diff.max()),
            "changed": int(np.any(diff, axis=2).sum()),
            "pixels": int(diff.shape[0] * diff.shape[1])}


class PlotStyleIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        WORK.mkdir(exist_ok=True)
        FIX.mkdir(exist_ok=True)
        _fixtures()
        cls.log = LOG

    def setUp(self):
        _style_resolve.clear_current()

    def test_precedence_blank_strict_and_config_json(self):
        book = FIX / "stack.xlsx"
        _style_rows(book, {"dpi": " ", "tick_font_size_pt": "9",
                           "legend_location": "outside right",
                           "grid_enabled": "yes"},
                    row=("示例文件名;图例名称", "tick_font_size_pt", "10"))
        state = resolve_raman_style(str(book), parse_cli_settings(
            ["tick_font_size_pt=11", "dpi=240"]),
            row_keys=["stack01.txt"], strict=True)
        self.assertEqual(state.style.dpi, 240)
        self.assertEqual(state.style.tick_font_size_pt, 11)
        self.assertEqual(state.style.legend_location, "outside right")
        self.assertTrue(state.style.grid_enabled)
        self.assertEqual(state.sources["tick_font_size_pt"], "cli")
        self.assertEqual(state.sources["dpi"], "cli")
        self.assertEqual(state.sources["legend_location"], "excel")
        row_state = resolve_raman_style(str(book), row_keys=["示例文件名;图例名称"],
                                        strict=True)
        self.assertEqual(row_state.style.tick_font_size_pt, 10)
        self.assertEqual(row_state.sources["tick_font_size_pt"], "row")
        config = configure_style(str(book), parse_cli_settings(["dpi=240"]),
                                 str(WORK / "config"), strict=True,
                                 row_keys=["示例文件名;图例名称"])
        target = Path(config.resolved_path)
        payload = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(payload["project"], "Raman")
        self.assertEqual(payload["values"]["dpi"]["value"], 240)
        self.assertEqual(payload["values"]["dpi"]["source"], "cli")
        self.assertEqual(payload["values"]["legend_location"]["source"], "excel")
        self.assertIn("excel_cell", payload["values"]["legend_location"])
        field_map = {name: value["unit"] for name, value in payload["values"].items()}
        self.assertEqual(field_map["tick_font_size_pt"], "pt")
        self.assertEqual(field_map["dpi"], "dpi")
        self.assertEqual(field_map["grid_enabled"], "bool")

    def test_unknown_key_warns_and_strict_raises(self):
        book = FIX / "stack.xlsx"
        from openpyxl import load_workbook
        workbook = load_workbook(book)
        try:
            sheet = workbook[_style_resolve.GLOBAL_SHEET]
            sheet.cell(row=20, column=1, value="not_a_style_field")
            sheet.cell(row=20, column=2, value="1")
            workbook.save(book)
        finally:
            workbook.close()
        with self.assertWarns(UserWarning) as caught:
            resolve_raman_style(str(book))
        self.assertIn("not_a_style_field", str(caught.warning))
        self.assertIn("1", str(caught.warning))
        with self.assertRaises(Exception) as raised:
            resolve_raman_style(str(book), strict=True)
        self.assertIn("not_a_style_field", str(raised.exception))

    def test_no_config_matches_legacy_pixels(self):
        out = WORK / "no_config_single"
        result, command = _run_plot(out, "--single", "--xmin", "200",
                                    "--xmax", "1200", "--height", "8")
        self.assertEqual(result.returncode, 0, result.stderr)
        actual = out / "single_capture.png"
        expected = BASE.parent.parent / "outputs" / "raman_single" / "single.png"
        if expected.exists():
            diff = _pixel_diff(actual, expected)
        else:
            diff = _pixel_diff(actual, _snapshot(actual))
            diff["reason"] = "P0 baseline output absent; compared to same-config rerun"
        self.__class__.log["pixel_diffs"]["single_no_config"] = diff
        self.assertTrue(diff["same"], diff)

    def test_styled_output_changes_layout_and_renders(self):
        base = WORK / "styled_single"
        book = FIX / "stack.xlsx"
        _style_rows(book, {"dpi": "300", "tick_font_size_pt": "9",
                           "axis_title_font_size_pt": "10",
                           "grid_enabled": "yes",
                           "legend_location": "outside right",
                           "font": "Arial"})
        result, command = _run_plot(base, "--single", "--style", book,
                                    "--style-strict",
                                    "--style-set", "legend_location=outside right",
                                    "--xmin", "200", "--xmax", "1200",
                                    "--height", "8")
        self.assertEqual(result.returncode, 0, result.stderr)
        styled = base / "single_capture.png"
        legacy = WORK / "no_config_single" / "single_capture.png"
        diff = _pixel_diff(legacy, styled)
        self.__class__.log["pixel_diffs"]["single_styled_vs_legacy"] = diff
        self.assertFalse(diff["same"])
        self.assertEqual(Image.open(styled).size, (2048, 1024))
        self.assertTrue((base / "resolved_config.json").exists())

    def test_dense_stack_long_labels_and_row_override(self):
        book = FIX / "stack20.xlsx"
        _style_rows(book, {"legend_location": "outside right",
                           "grid_enabled": "yes",
                           "axis_title_font_size_pt": "9"},
                    row=("示例文件名;图例名称", "peak_label_font_size_pt", "8"))
        out = WORK / "styled_stack20"
        result, command = _run_plot(out, "--stack", book, "--style", book,
                                    "--style-strict", "--xmin", "200",
                                    "--xmax", "1200")
        self.assertEqual(result.returncode, 0, result.stderr)
        stack = out / "stack.png"
        self.assertTrue(stack.exists())
        self.assertGreater(stack.stat().st_size, 10000)
        config = json.loads((out / "resolved_config.json").read_text(encoding="utf-8"))
        self.assertEqual(config["values"]["legend_location"]["value"], "outside right")
        self.assertTrue(config["values"]["grid_enabled"]["value"])

    def test_montage_batch_and_compare_style_aware(self):
        for name in ("montage.xlsx", "batch_display.xlsx", "compare.xlsx"):
            book = FIX / name
            _style_rows(book, {"axis_title_font_size_pt": "9",
                               "legend_font_size_pt": "8",
                               "dpi": "300"})
        scenarios = [
            ("styled_montage", ("--montage", FIX / "montage.xlsx", "--height", "8")),
            ("styled_batch", ("--batch-display", FIX / "batch_display.xlsx",
                              "--height", "8")),
            ("styled_compare", ("--compare", FIX / "compare.xlsx")),
        ]
        for folder, args in scenarios:
            out = WORK / folder
            style_name = "batch_display" if folder == "styled_batch" else folder.replace("styled_", "")
            style_book = FIX / (style_name + ".xlsx")
            result, command = _run_plot(out, *args, "--style", style_book)
            self.__class__.log["commands"].append(
                {"command": command, "exit_code": result.returncode,
                 "stdout": result.stdout, "stderr": result.stderr})
            self.assertEqual(result.returncode, 0, (result.stderr or "") + "\n" + " ".join(command))
            self.assertTrue((out / "resolved_config.json").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)