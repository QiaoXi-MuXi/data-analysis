# -*- coding: utf-8 -*-
"""P3.10 回归：默认字号下限、20 条堆叠、密集相邻峰、边缘峰、中文长图例、
用户颜色、无峰、缺列旧表、非法颜色与非法字号。"""
from pathlib import Path
import os
import shutil
import sys
import tempfile
import unittest

import numpy as np
from PIL import Image

RAMAN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAMAN))

from _style_resolve import (  # noqa: E402
    clear_current, configure_style, read_style_settings, resolve_raman_style,
    set_current)
from plot_style import StyleInputError  # noqa: E402


def _grid(lo=200.0, hi=1200.0, step=1.0):
    return np.arange(lo, hi + step, step)


def _spectrum(x, centers, amplitude=120.0, sigma=4.0, base=20.0, seed=0):
    rng = np.random.default_rng(seed)
    y = np.full_like(x, base)
    for c in centers:
        y += amplitude * np.exp(-0.5 * ((x - c) / sigma) ** 2)
    y += rng.normal(0, 1.5, size=x.shape)
    return y


class ResolverDefaultsTests(unittest.TestCase):
    def test_default_peak_font_not_below_new_floor(self):
        state = resolve_raman_style(None)
        self.assertEqual(state.style.peak_label_font_size_pt, 10.0)
        self.assertEqual(state.style.min_peak_label_font_size_pt, 8.0)
        self.assertGreaterEqual(state.style.peak_label_font_size_pt,
                                state.style.min_peak_label_font_size_pt)
        self.assertGreaterEqual(state.style.min_peak_label_font_size_pt, 6.0)
        self.assertLessEqual(state.style.min_peak_label_font_size_pt, 24.0)

    def test_no_explicit_setting_is_legacy(self):
        state = resolve_raman_style(None)
        self.assertFalse(state.has_explicit())

    def test_explicit_setting_is_styled(self):
        state = resolve_raman_style(None, {"tick_font_size_pt": "11"})
        self.assertTrue(state.has_explicit())
        self.assertEqual(state.style.tick_font_size_pt, 11.0)

    def test_illegal_font_size_raises(self):
        with self.assertRaises(StyleInputError):
            resolve_raman_style(None, {"peak_label_font_size_pt": "-1"}, strict=True)
        with self.assertRaises(StyleInputError):
            resolve_raman_style(None, {"peak_label_font_size_pt": "100"}, strict=True)
        with self.assertRaises(StyleInputError):
            resolve_raman_style(None, {"min_peak_label_font_size_pt": "3"},
                                 strict=True)
        with self.assertRaises(StyleInputError):
            resolve_raman_style(None, {"min_peak_label_font_size_pt": "30"},
                                 strict=True)

    def test_illegal_color_raises(self):
        with self.assertRaises(StyleInputError):
            resolve_raman_style(None, {"legend_text_color": "not-a-color"},
                                 strict=True)

    def test_user_series_colors_and_legend_text_color_are_separate(self):
        state = resolve_raman_style(
            None, {"series_colors": "#112233;#445566",
                   "legend_text_color": "#00ff00"})
        self.assertEqual(state.series_color(0, ["#c0392b"]), "#112233")
        self.assertEqual(state.series_color(1, ["#c0392b"]), "#445566")
        self.assertEqual(str(state.legend("upper right", 8)["color"]).lower(),
                         "#00ff00")

    def test_old_workbook_without_style_sheets_is_accepted(self):
        # 缺列/旧表：没有样式工作表时读取为空，不报错、不抛未知字段。
        settings, locations, rows, row_loc = read_style_settings(None)
        self.assertEqual(settings, {})
        self.assertEqual(rows, {})
        missing = str(Path(tempfile.gettempdir()) / "no-such-style.xlsx")
        settings, _, _, _ = read_style_settings(missing)
        self.assertEqual(settings, {})


class RenderRegressionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="raman_p3_"))
        clear_current()

    def tearDown(self):
        clear_current()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _det(self, x, y, centers, seed=0):
        peaks, peak_idx = [], []
        for q, c in enumerate(centers):
            i = int(np.argmin(np.abs(x - c)))
            peaks.append((float(y[i] - 20.0), i, 20.0))
            peak_idx.append(i)
        return {"x": x, "y": y, "peaks": peaks, "centers": list(centers),
                "path": "", "n": len(x), "err": None, "werr": None}

    def test_single_dense_adjacent_and_edge_peaks_render(self):
        from plot_raman import render
        x = _grid()
        centers = [210.0, 560.0, 566.0, 572.0, 1190.0]
        y = _spectrum(x, centers, seed=1)
        det = self._det(x, y, centers)
        out = self.tmp / "single.png"
        render(x, y, det["peaks"], str(out), xlim=(200.0, 1200.0),
               centers=det["centers"])
        self.assertTrue(out.is_file())
        with Image.open(out) as im:
            self.assertEqual(im.size, (2048, 1024))

    def test_no_peak_spectrum_renders_cleanly(self):
        from plot_raman import render
        x = _grid()
        rng = np.random.default_rng(2)
        y = 20.0 + rng.normal(0, 1.0, size=x.shape)
        out = self.tmp / "flat.png"
        render(x, y, [], str(out), xlim=(200.0, 1200.0), centers=[])
        self.assertTrue(out.is_file())

    def test_twenty_stack_with_chinese_long_legend_and_user_color(self):
        from plot_raman import render_stack
        x = _grid()
        rows, det = [], []
        for k in range(20):
            c = 500.0 + 8.0 * k
            y = _spectrum(x, [c], amplitude=90.0, seed=k)
            rows.append({"label": "长中文图例名称·样品组 A 第%d 次平均" % (k + 1),
                         "normalize": True, "peaks": True, "height": None,
                         "offset": None})
            det.append(self._det(x, y, [c], seed=k))
        state = resolve_raman_style(
            None, {"series_colors": "#112233;#445566",
                   "legend_text_color": "#222222"})
        set_current(state)
        out = self.tmp / "stack20.png"
        render_stack(rows, det, str(out), xlim=(200.0, 1200.0), state=state)
        self.assertTrue(out.is_file())
        with Image.open(out) as im:
            self.assertGreaterEqual(im.size[0], 2048)
            self.assertGreater(im.size[1], 1024)

    def test_styled_single_applies_config(self):
        from plot_raman import render
        x = _grid()
        centers = [519.96, 620.03, 709.97]
        y = _spectrum(x, centers, amplitude=120.0, seed=3)
        det = self._det(x, y, centers)
        state = resolve_raman_style(
            None, {"tick_font_size_pt": "9", "grid_enabled": "yes",
                   "legend_location": "outside right"})
        set_current(state)
        out = self.tmp / "styled.png"
        render(x, y, det["peaks"], str(out), xlim=(200.0, 1200.0),
               centers=det["centers"], state=state)
        self.assertTrue(out.is_file())
        # 解析态确实带显式来源，样式上下文应当生效。
        self.assertTrue(state.has_explicit())


if __name__ == "__main__":
    unittest.main()
