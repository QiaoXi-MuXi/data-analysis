# -*- coding: utf-8 -*-
"""Raman 无参数单谱模式：自动窗口、自适应阈值与运行摘要回归。"""
import json
from pathlib import Path
import sys
import tempfile
import unittest

RAMAN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAMAN))
import plot_raman


def write_spectrum(path, start, stop, step=1.0):
    values = []
    value = start
    while value <= stop:
        values.append(f"{value:.3f}\t{100.0 + 10.0 * (value % 7):.3f}")
        value += step
    path.write_text("\n".join(values) + "\n", encoding="utf-8")


class AutoWindowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="raman-auto-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.data = self.root / "data"
        self.data.mkdir()
        self.out = self.root / "out"

    def test_common_range_is_the_intersection(self):
        write_spectrum(self.data / "a.txt", 100, 900)
        write_spectrum(self.data / "b.txt", 200, 1100)
        lo, hi, source = plot_raman.auto_window(
            sorted(self.data.glob("*.txt")))
        self.assertEqual((lo, hi, source), (200.0, 900.0, "intersection"))

    def test_disjoint_ranges_fall_back_to_union_without_extrapolating(self):
        write_spectrum(self.data / "a.txt", 100, 200)
        write_spectrum(self.data / "b.txt", 800, 900)
        lo, hi, source = plot_raman.auto_window(
            sorted(self.data.glob("*.txt")))
        self.assertEqual((lo, hi, source), (100.0, 900.0, "union"))

    def test_single_mode_without_window_runs_and_records_effective_values(self):
        write_spectrum(self.data / "a.txt", 100, 900)
        write_spectrum(self.data / "b.txt", 200, 1100)
        code = plot_raman.main(["--auto-window", "--src", str(self.data),
                                "--out", str(self.out)])
        self.assertEqual(code, 0)
        summary = json.loads((self.out / "run_summary.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["mode"], "single")
        self.assertEqual(summary["window_cm-1"], [200.0, 900.0])
        self.assertEqual(summary["window_source"], "intersection")
        self.assertIsNone(summary["height"])
        self.assertEqual(summary["height_source"], "adaptive")
        self.assertEqual(summary["figures"], 2)
        self.assertTrue((self.out / "a.png").is_file())
        self.assertTrue((self.out / "b.png").is_file())

    def test_explicit_window_still_wins(self):
        write_spectrum(self.data / "a.txt", 100, 900)
        code = plot_raman.main(["--xmin", "300", "--xmax", "800",
                                "--height", "40", "--src", str(self.data),
                                "--out", str(self.out)])
        self.assertEqual(code, 0)
        summary = json.loads((self.out / "run_summary.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["window_cm-1"], [300.0, 800.0])
        self.assertEqual(summary["window_source"], "cli")
        self.assertEqual(summary["height"], 40.0)
        self.assertEqual(summary["height_source"], "cli")

    def test_half_a_window_is_rejected(self):
        write_spectrum(self.data / "a.txt", 100, 900)
        self.assertEqual(plot_raman.main(["--xmin", "300", "--src", str(self.data),
                                          "--out", str(self.out)]), 2)

    def test_auto_window_is_single_mode_only(self):
        write_spectrum(self.data / "a.txt", 100, 900)
        self.assertEqual(plot_raman.main(["--auto-window", "--stack", "no.xlsx",
                                          "--src", str(self.data),
                                          "--out", str(self.out)]), 2)


if __name__ == "__main__":
    unittest.main()
