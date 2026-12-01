# -*- coding: utf-8 -*-
"""SCI 多面板组图（composite）单元与端到端回归测试。

使用临时目录和程序化生成的测试图片，不把真实科研图片或大体积二进制夹具
写入仓库。每个测试独立建临时目录并在结束时清理。
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

CLI_ENV = {**os.environ, "PYTHONIOENCODING": "utf-8"}

import matplotlib  # noqa: E402
matplotlib.use("Agg")
from PIL import Image, ImageDraw  # noqa: E402

SCIPIC = Path(__file__).resolve().parents[1]
WORKSPACE = SCIPIC.parent
for item in (WORKSPACE, SCIPIC):
    if str(item) not in sys.path:
        sys.path.insert(0, str(item))

import composite  # noqa: E402
from composite import (  # noqa: E402
    CompositeError, discover_images, generate_candidates, panel_label,
    run_composite, apply_fixed_grid, load_project, verify_sources,
)


def _make_image(directory: Path, name: str, size: tuple[int, int],
                color=(200, 220, 240), fmt: str = "PNG") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    image = Image.new("RGB", size, color)
    draw = ImageDraw.Draw(image)
    draw.rectangle([8, 8, size[0] - 8, size[1] - 8], outline=(60, 60, 60), width=3)
    target = directory / name
    image.save(target, format=fmt)
    return target


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="scipic-discovery-"))
        self.addCleanup(shutil.rmtree, self.root, True)

    def test_natural_order_two_before_ten(self):
        for name in ("10_a.png", "2_b.png", "1_c.png"):
            _make_image(self.root, name, (200, 200))
        panels = discover_images(self.root)
        self.assertEqual([p.rel_name for p in panels], ["1_c.png", "2_b.png", "10_a.png"])

    def test_case_insensitive_extension(self):
        _make_image(self.root, "up.PNG", (200, 200))
        _make_image(self.root, "lower.png", (200, 200))
        panels = discover_images(self.root)
        self.assertEqual(len(panels), 2)

    def test_chinese_and_space_path(self):
        sub = self.root / "实验 图片"
        _make_image(sub, "横版图.png", (400, 200))
        panels = discover_images(sub)
        self.assertEqual(panels[0].width_px, 400)
        self.assertEqual(panels[0].height_px, 200)
        self.assertEqual(panels[0].direction, "landscape")

    def test_hidden_and_temp_files_ignored(self):
        _make_image(self.root, ".hidden.png", (200, 200))
        _make_image(self.root, "~$temp.png", (200, 200))
        _make_image(self.root, "keep.png", (200, 200))
        panels = discover_images(self.root)
        self.assertEqual([p.rel_name for p in panels], ["keep.png"])

    def test_empty_directory_raises(self):
        with self.assertRaises(CompositeError):
            discover_images(self.root)

    def test_unsupported_vector_format_rejected(self):
        (self.root / "chart.svg").write_text("<svg></svg>", encoding="utf-8")
        with self.assertRaises(CompositeError) as ctx:
            discover_images(self.root)
        self.assertIn("svg", str(ctx.exception).lower())

    def test_corrupt_image_raises(self):
        bad = self.root / "broken.png"
        bad.write_bytes(b"not a png")
        with self.assertRaises(CompositeError):
            discover_images(self.root)

    def test_metadata_hash_and_dimensions(self):
        source = _make_image(self.root, "meta.png", (320, 160), color=(210, 210, 210))
        before = hashlib.sha256(source.read_bytes()).hexdigest()
        panels = discover_images(self.root)
        self.assertEqual(panels[0].sha256, before)
        self.assertEqual(panels[0].mode, "RGB")
        self.assertEqual(panels[0].aspect, 2.0)
        # 原图字节未被改写。
        self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), before)

    def test_recursive_option(self):
        nested = self.root / "sub"
        _make_image(nested, "nested.png", (200, 200))
        _make_image(self.root, "top.png", (200, 200))
        shallow = discover_images(self.root)
        self.assertEqual(len(shallow), 1)
        deep = discover_images(self.root, recursive=True)
        self.assertEqual(len(deep), 2)

    def test_manual_order_missing_raises(self):
        _make_image(self.root, "a.png", (200, 200))
        with self.assertRaises(CompositeError):
            discover_images(self.root, manual_order=["missing.png"])


class LabelTests(unittest.TestCase):
    def test_label_sequence_and_styles(self):
        self.assertEqual(panel_label(0, "(a)"), "(a)")
        self.assertEqual(panel_label(1, "(a)"), "(b)")
        self.assertEqual(panel_label(0, "a"), "a")
        self.assertEqual(panel_label(0, "A"), "A")

    def test_label_beyond_26_reversible(self):
        self.assertEqual(panel_label(26, "a"), "aa")
        self.assertEqual(panel_label(27, "a"), "ab")
        self.assertEqual(panel_label(51, "a"), "az")


class LayoutMathTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="scipic-layout-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        # 1 横图 + 4 方图，覆盖混合比例。
        _make_image(self.root, "01_wide.png", (800, 300), (180, 210, 235))
        for index, color in enumerate(((225, 225, 225), (210, 225, 210),
                                       (230, 215, 205), (215, 215, 230)), 2):
            _make_image(self.root, f"{index:02d}_square.png", (400, 400), color)
        self.panels = discover_images(self.root)

    def test_candidate_families_present(self):
        candidates = generate_candidates(self.panels, fit="fit", gap_mm=2.0,
                                         margin_mm=3.0, label_position="bottom",
                                         label_size_pt=8.0, label_style="(a)")
        families = {c.family for c in candidates}
        self.assertIn("grid", families)
        self.assertIn("single-row", families)
        self.assertIn("single-column", families)
        self.assertIn("cross-row", families)

    def test_geometry_no_negative_or_overflow(self):
        candidates = generate_candidates(self.panels, fit="fit", gap_mm=2.0,
                                         margin_mm=3.0, label_position="bottom",
                                         label_size_pt=8.0, label_style="(a)")
        for layout in candidates:
            for box in layout.boxes:
                self.assertGreaterEqual(box.box_x, -1e-6)
                self.assertGreaterEqual(box.box_y, -1e-6)
                self.assertLessEqual(box.box_x + box.box_w, layout.canvas_w_cm + 1e-6)
                self.assertLessEqual(box.box_y + box.box_h, layout.canvas_h_cm + 1e-6)
                self.assertGreater(box.image_w, 0)
                self.assertGreater(box.image_h, 0)

    def test_fit_does_not_crop(self):
        layout = apply_fixed_grid(self.panels, rows=2, columns=3, fit="fit",
                                  gap_mm=2.0, margin_mm=3.0, label_position="bottom",
                                  label_size_pt=8.0, label_style="(a)",
                                  width_cm=17.5, layout_name="grid")
        for box in layout.boxes:
            self.assertEqual(box.crop["mode"], "fit")
            self.assertEqual(box.crop["offset_x_px"], 0.0)
            self.assertEqual(box.crop["offset_y_px"], 0.0)

    def test_fill_records_crop(self):
        layout = apply_fixed_grid(self.panels, rows=2, columns=3, fit="fill",
                                  gap_mm=2.0, margin_mm=3.0, label_position="bottom",
                                  label_size_pt=8.0, label_style="(a)",
                                  width_cm=17.5, layout_name="grid")
        for box in layout.boxes:
            self.assertEqual(box.crop["mode"], "fill")

    def test_adaptive_label_size_auto_scales_with_panel(self):
        auto = apply_fixed_grid(self.panels, rows=2, columns=3, fit="fit",
                                gap_mm=2.0, margin_mm=3.0, label_position="bottom",
                                label_size_pt=None, label_style="(a)",
                                width_cm=17.5, layout_name="grid")
        for box in auto.boxes:
            self.assertIsNotNone(box.label_font_size_pt)
            self.assertGreaterEqual(box.label_font_size_pt, 6.0)
            self.assertLessEqual(box.label_font_size_pt, 12.0)
        fixed = apply_fixed_grid(self.panels, rows=2, columns=3, fit="fit",
                                 gap_mm=2.0, margin_mm=3.0, label_position="bottom",
                                 label_size_pt=10.0, label_style="(a)",
                                 width_cm=17.5, layout_name="grid")
        for box in fixed.boxes:
            self.assertEqual(box.label_font_size_pt, 10.0)

    def test_explicit_grid_holds_rows_and_columns(self):
        layout = apply_fixed_grid(self.panels, rows=1, columns=5, fit="fit",
                                   gap_mm=2.0, margin_mm=3.0, label_position="bottom",
                                   label_size_pt=8.0, label_style="(a)",
                                   width_cm=17.5,
                                   layout_name="single-row")
        self.assertEqual(layout.rows, 1)
        self.assertEqual(layout.columns, 5)

    def test_grid_too_small_raises(self):
        with self.assertRaises(CompositeError):
            apply_fixed_grid(self.panels, rows=1, columns=2, fit="fit", gap_mm=2.0,
                             margin_mm=3.0, label_position="bottom", label_size_pt=8.0,
                             label_style="(a)", width_cm=17.5, layout_name="grid")

    def test_portrait_panels_detected(self):
        portrait_root = self.root / "portrait"
        _make_image(portrait_root, "p.png", (200, 400))
        panels = discover_images(portrait_root)
        self.assertEqual(panels[0].direction, "portrait")

    def test_scoring_differs_across_families(self):
        candidates = generate_candidates(self.panels, fit="fit", gap_mm=2.0,
                                         margin_mm=3.0, label_position="bottom",
                                         label_size_pt=8.0, label_style="(a)")
        scores = [c.score for c in candidates]
        self.assertGreater(len(set(round(s, 3) for s in scores)), 1)

    def test_zero_margin_grid_stays_inside_canvas_after_round_trip(self):
        layout = apply_fixed_grid(
            self.panels[1:], rows=2, columns=3, fit="fit", gap_mm=0, margin_mm=0,
            label_position="bottom", label_size_pt=8.0, label_style="(a)",
            width_cm=17.6, layout_name="grid")
        restored = composite._layout_from_dict(layout.to_dict())
        self.assertEqual(composite.validate_scene_geometry(
            restored.boxes, restored.canvas_w_cm, restored.canvas_h_cm), [])

    def test_auto_grid_and_recommendation_prefer_balanced_rectangle(self):
        panels = self.panels[1:]
        options = dict(fit="fit", gap_mm=2.0, margin_mm=3.0, label_position="bottom",
                       label_size_pt=8.0, label_style="(a)", width_cm=17.5)
        for target in ("readable", "compact", "uniform"):
            candidates = generate_candidates(panels, target=target, **options)
            self.assertEqual((candidates[0].rows, candidates[0].columns), (2, 2), target)
        grid = apply_fixed_grid(panels, rows=None, columns=None, layout_name="grid", **options)
        self.assertEqual((grid.rows, grid.columns), (2, 2))

    def test_fixed_grid_reserves_label_band_no_overflow(self):
        """规则网格行高必须预留底部编号带，下排面板不得越出画布。"""
        layout = apply_fixed_grid(
            self.panels, rows=2, columns=3, fit="fit", gap_mm=2.0, margin_mm=3.0,
            label_position="bottom", label_size_pt=8.0, label_style="(a)",
            width_cm=17.5, layout_name="grid")
        problems = composite.validate_scene_geometry(
            layout.boxes, layout.canvas_w_cm, layout.canvas_h_cm)
        self.assertEqual(problems, [])
        bottom = max(b.box_y + b.box_h for b in layout.boxes)
        self.assertLessEqual(bottom, layout.canvas_h_cm + 1e-6)


class RenderAndProjectTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="scipic-render-"))
        self.data = self.root / "data"
        self.out = self.root / "out"
        _make_image(self.data, "01_wide.png", (800, 300), (180, 210, 235))
        for index, color in enumerate(((225, 225, 225), (210, 225, 210),
                                       (230, 215, 205), (215, 215, 230)), 2):
            _make_image(self.data, f"{index:02d}.png", (400, 400), color)

    def test_end_to_end_writes_all_artifacts(self):
        result = run_composite(data_dir=self.data, out_dir=self.out, fit="fit",
                               formats=("png", "pdf", "svg"), dpi=300)
        run_dir = Path(result["run_dir"])
        for name in ("composite.png", "composite.pdf", "composite.svg",
                     "composite_project.json", "input_manifest.json", "layout.json",
                     "resolved_config.json", "run_info.json", "panels.csv"):
            self.assertTrue((run_dir / name).is_file(), name)
        manifest = json.loads((run_dir / "input_manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["panel_count"], 5)
        info = json.loads((run_dir / "run_info.json").read_text(encoding="utf-8"))
        self.assertEqual(info["panel_count"], 5)
        self.assertEqual(info["figure_size"]["dpi"], 300)
        self.assertIn("png_pixels", info["figure_size"])

    def test_svg_keeps_label_text(self):
        result = run_composite(data_dir=self.data, out_dir=self.out,
                               formats=("svg",))
        run_dir = Path(result["run_dir"])
        svg = (run_dir / "composite.svg").read_text(encoding="utf-8")
        for label in ("(a)", "(b)", "(c)", "(d)", "(e)"):
            self.assertIn(label, svg)

    def test_project_reopen_and_source_verify(self):
        result = run_composite(data_dir=self.data, out_dir=self.out)
        run_dir = Path(result["run_dir"])
        project = run_dir / "composite_project.json"
        scene = load_project(project)
        self.assertEqual(scene["kind"], "sci-composite")
        checks = verify_sources(scene)
        self.assertTrue(all(item["status"] == "ok" for item in checks))

    def test_rerun_does_not_overwrite(self):
        first = run_composite(data_dir=self.data, out_dir=self.out)
        second = run_composite(data_dir=self.data, out_dir=self.out)
        self.assertNotEqual(first["run_dir"], second["run_dir"])

    def test_source_hash_unchanged_after_run(self):
        before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                  for p in self.data.glob("*.png")}
        run_composite(data_dir=self.data, out_dir=self.out)
        after = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                 for p in self.data.glob("*.png")}
        self.assertEqual(before, after)

    def test_reopen_project_reexports_without_rescan(self):
        first = run_composite(data_dir=self.data, out_dir=self.out)
        project = Path(first["run_dir"]) / "composite_project.json"
        result = run_composite(project_path=project, out_dir=self.out / "reopen",
                               formats=("png",))
        self.assertTrue((Path(result["run_dir"]) / "composite.png").is_file())

    def test_failed_source_change_detected(self):
        result = run_composite(data_dir=self.data, out_dir=self.out)
        project = Path(result["run_dir"]) / "composite_project.json"
        scene = load_project(project)
        target = Path(scene["sources"][0]["path"])
        target.write_bytes(b"changed")
        with self.assertRaises(CompositeError):
            run_composite(project_path=project, out_dir=self.out / "fail")

    def test_invalid_parameters_raise(self):
        with self.assertRaises(CompositeError):
            run_composite(data_dir=self.data, fit="stretch")
        with self.assertRaises(CompositeError):
            run_composite(data_dir=self.data, dpi=10)
        with self.assertRaises(CompositeError):
            run_composite(data_dir=self.data, label_position="outside-in")
    def test_check_mode_writes_nothing(self):
        before = set(self.out.glob("**/*")) if self.out.exists() else set()
        result = run_composite(data_dir=self.data, out_dir=self.out, check_only=True)
        self.assertEqual(result["status"], "checked")
        after = set(self.out.glob("**/*")) if self.out.exists() else set()
        self.assertEqual(before, after)

    def test_cli_check_return_code(self):
        proc = subprocess.run(
            [sys.executable, str(SCIPIC / "composite.py"), "--data", str(self.data),
             "--out", str(self.out), "--check"],
            cwd=WORKSPACE, env=CLI_ENV, capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("检查通过", proc.stdout)


class CLIContractTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="scipic-cli-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.data = self.root / "data"
        self.out = self.root / "out"
        _make_image(self.data, "a.png", (400, 300))
        _make_image(self.data, "b.png", (300, 400))

    def test_cli_grid_and_label_options(self):
        proc = subprocess.run(
            [sys.executable, str(SCIPIC / "composite.py"), "--data", str(self.data),
             "--out", str(self.out), "--layout", "grid", "--columns", "2",
             "--label-position", "bottom", "--label-size", "9", "--label-style", "A",
             "--fit", "fit", "--dpi", "300"],
            cwd=WORKSPACE, env=CLI_ENV, capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        run_dir = next(self.out.glob("*"))
        svg = (run_dir / "composite.svg").read_text(encoding="utf-8")
        self.assertIn("A", svg)
        self.assertIn("B", svg)

    def test_cli_missing_directory_returns_nonzero(self):
        proc = subprocess.run(
            [sys.executable, str(SCIPIC / "composite.py"), "--data",
             str(self.root / "nope"), "--out", str(self.out)],
            cwd=WORKSPACE, env=CLI_ENV, capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("不存在", proc.stderr)


class LabelSlotTests(unittest.TestCase):
    """阶段1：真实字体测量 + 下方独立标签带 + 几何不相交校验。"""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="scipic-label-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.data = self.root / "data"
        for index, size in enumerate(((400, 300), (300, 300), (300, 300),
                                     (300, 300), (300, 300)), 1):
            _make_image(self.data, f"{index:02d}.png", size)

    def test_label_band_below_image_and_no_overlap(self):
        panels = discover_images(self.data)
        layout = apply_fixed_grid(panels, rows=2, columns=3, fit="fit", gap_mm=2.0,
                                  margin_mm=3.0, label_position="bottom",
                                  label_size_pt=8.0, label_style="(a)",
                                  width_cm=17.5, layout_name="grid")
        for box in layout.boxes:
            # 标签带整体位于图片下方。
            self.assertGreaterEqual(box.label_band_rect[1], box.image_rect[1] + box.image_rect[3] - 1e-6)
            # 编号框与图片框不相交。
            self.assertLessEqual(composite._rects_overlap(box.image_rect, box.label_rect), 1e-6)
            self.assertGreater(box.label_rect[2], 0)
            self.assertGreater(box.label_font_size_pt, 0)

    def test_measure_text_real_metrics_nonzero(self):
        measured = composite.measure_text("(a)", {}, default_size_pt=8.0)
        self.assertGreater(measured["width_cm"], 0.1)
        self.assertGreater(measured["height_cm"], 0.1)
        chinese = composite.measure_text("低能量", {"font": "Arial"}, default_size_pt=8.0)
        self.assertGreater(chinese["width_cm"], measured["width_cm"])

    def test_many_panel_grid_labels_do_not_overlap(self):
        data = self.root / "many"
        for index in range(9):
            _make_image(data, f"{index:02d}.png", (300, 300))
        panels = discover_images(data)
        layout = apply_fixed_grid(panels, rows=3, columns=3, fit="fit", gap_mm=2.0,
                                  margin_mm=3.0, label_position="bottom",
                                  label_size_pt=None, label_style="(a)",
                                  width_cm=17.5, layout_name="grid")
        problems = composite.validate_scene_geometry(layout.boxes, layout.canvas_w_cm, layout.canvas_h_cm)
        self.assertEqual(problems, [])


class SceneSchemaTests(unittest.TestCase):
    """阶段2：场景 v2 对象协议、可序列化、v1 读取兼容。"""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="scipic-scene-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.data = self.root / "data"
        for index in range(3):
            _make_image(self.data, f"{index}.png", (300, 300))

    def test_scene_is_schema_v2_with_object_types(self):
        result = run_composite(data_dir=self.data, out_dir=self.root / "out",
                               formats=("png",))
        scene = load_project(Path(result["run_dir"]) / "composite_project.json")
        self.assertEqual(scene["schema_version"], 2)
        types = {obj["type"] for obj in scene["objects"]}
        self.assertIn("image", types)
        self.assertIn("text", types)
        for obj in scene["objects"]:
            self.assertIn("bounds", obj)
            self.assertIn("z_order", obj)
            self.assertIn("visible", obj)
            self.assertIn("locked", obj)

    def test_v1_project_migratable_without_position_change(self):
        scene = {
            "kind": "sci-composite", "schema_version": 1,
            "canvas": {"width_cm": 10.0, "height_cm": 10.0},
            "objects": [{"id": "o1", "type": "image", "bounds": [1, 1, 3, 3]}],
            "sources": [], "layout": {"family": "grid", "rows": 1, "columns": 1,
                                      "boxes": []},
        }
        migrated = composite._migrate_v1_to_v1(scene)
        self.assertIn("matrix", migrated)
        self.assertIn("axes", migrated)
        obj = migrated["objects"][0]
        self.assertTrue(obj["visible"])
        self.assertFalse(obj["locked"])


class MatrixWorkbookTests(unittest.TestCase):
    """阶段3/4：矩阵工作簿解析、行列标题与方向轴几何。"""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="scipic-matrix-"))
        self.addCleanup(shutil.rmtree, self.root, True)

    def _make_workbook(self, path: Path) -> None:
        from openpyxl import Workbook
        book = Workbook()
        panel = book.active
        panel.title = "面板"
        headers = ["启用", "图片路径", "行组", "列组", "行顺序", "列顺序"]
        for col, title in enumerate(headers, 1):
            panel.cell(row=4, column=col, value=title)
        images = path.parent / "images"
        images.mkdir(exist_ok=True)
        rows = [("低能量", "1000 mm/s"), ("低能量", "400 mm/s"),
                ("高能量", "1000 mm/s"), ("高能量", "400 mm/s")]
        for index, (r, c) in enumerate(rows, 5):
            img = images / f"row{index - 4}.png"
            _make_image(images, img.name, (400, 320))
            panel.cell(row=index, column=1, value="是")
            panel.cell(row=index, column=2, value=f"images/{img.name}")
            panel.cell(row=index, column=3, value=r)
            panel.cell(row=index, column=4, value=c)
        row_sheet = book.create_sheet("行设置")
        for col, title in enumerate(["行组", "显示标题", "顺序"], 1):
            row_sheet.cell(row=4, column=col, value=title)
        for index, (r, t) in enumerate([("低能量", "低能量"), ("高能量", "高能量")], 5):
            row_sheet.cell(row=index, column=1, value=r)
            row_sheet.cell(row=index, column=2, value=t)
        col_sheet = book.create_sheet("列设置")
        for col, title in enumerate(["列组", "显示标题", "顺序"], 1):
            col_sheet.cell(row=4, column=col, value=title)
        for index, (c, t) in enumerate([("1000 mm/s", "1000 mm/s"), ("400 mm/s", "400 mm/s")], 5):
            col_sheet.cell(row=index, column=1, value=c)
            col_sheet.cell(row=index, column=2, value=t)
        axis = book.create_sheet("方向轴")
        for col, title in enumerate(["轴ID", "启用", "方向", "标题", "箭头端", "颜色模式"], 1):
            axis.cell(row=4, column=col, value=title)
        axis.cell(row=5, column=1, value="axis-h")
        axis.cell(row=5, column=2, value="是")
        axis.cell(row=5, column=3, value="horizontal")
        axis.cell(row=5, column=4, value="速度方向")
        axis.cell(row=6, column=1, value="axis-v")
        axis.cell(row=6, column=2, value="是")
        axis.cell(row=6, column=3, value="vertical")
        axis.cell(row=6, column=4, value="能量方向")
        settings = book.create_sheet("设置")
        for col, title in enumerate(("参数", "填写值", "说明"), 1):
            settings.cell(row=4, column=col, value=title)
        for row, (key, value) in enumerate((("label_position", "outside-top"),
                                            ("label_style", "A"),
                                            ("label_order", "column-major")), 5):
            settings.cell(row=row, column=1, value=key)
            settings.cell(row=row, column=2, value=value)
        book.save(path)

    def test_workbook_loads_matrix_and_axes(self):
        self.root = Path(tempfile.mkdtemp(prefix="scipic-matrix-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        wb = self.root / "matrix.xlsx"
        self._make_workbook(wb)
        panels, matrix, axes, _summary = composite.load_matrix_workbook(wb)
        self.assertEqual(len(panels), 4)
        self.assertEqual([r["key"] for r in matrix.rows], ["低能量", "高能量"])
        self.assertEqual([c["key"] for c in matrix.columns], ["1000 mm/s", "400 mm/s"])
        self.assertEqual(len(axes), 2)
        self.assertEqual(matrix.label_position, "outside-top")
        self.assertEqual(matrix.label_style, "A")
        self.assertEqual(matrix.label_order, "column-major")
        self.assertEqual(_summary["settings"]["label_style"], "A")
        layout = composite.build_matrix_layout(
            panels, fit="fit", gap_mm=2.0, margin_mm=3.0, label_position="bottom",
            label_size_pt=None, label_style="(a)", width_cm=18.0,
            matrix=matrix, axes=axes)
        self.assertEqual(layout.family, "matrix")
        self.assertEqual((layout.rows, layout.columns), (2, 2))
        problems = composite.validate_scene_geometry(layout.boxes, layout.canvas_w_cm, layout.canvas_h_cm)
        self.assertEqual(problems, [])

    def test_workbook_missing_sheet_raises_with_context(self):
        from openpyxl import Workbook
        self.root = Path(tempfile.mkdtemp(prefix="scipic-matrix-bad-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        book = Workbook()
        wb = self.root / "bad.xlsx"
        book.save(wb)
        with self.assertRaises(CompositeError) as ctx:
            composite.load_matrix_workbook(wb)
        self.assertIn("工作表", str(ctx.exception))

    def test_cli_workbook_renders_objects(self):
        self.root = Path(tempfile.mkdtemp(prefix="scipic-matrix-cli-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        wb = self.root / "matrix.xlsx"
        self._make_workbook(wb)
        result = run_composite(workbook_path=wb, out_dir=self.root / "out", formats=("svg", "png"))
        run_dir = Path(result["run_dir"])
        scene = load_project(run_dir / "composite_project.json")
        roles = [o["style"].get("role") for o in scene["objects"]]
        self.assertIn("row-header", roles)
        self.assertIn("column-header", roles)
        self.assertIn("direction-axis", roles)
        svg = (run_dir / "composite.svg").read_text(encoding="utf-8")
        self.assertIn("速度方向", svg)
        self.assertIn("能量方向", svg)

    def test_directory_matrix_auto_fills_workbook(self):
        """目录来源选 matrix 布局：引擎自动预填图片路径 / 行组 / 列组，无需手工录入。"""
        self.root = Path(tempfile.mkdtemp(prefix="scipic-matrix-auto-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        data = self.root / "data"
        for index in range(6):
            _make_image(data, f"{index + 1:02d}.png", (400, 320))
        auto_wb = self.root / "auto.xlsx"
        result = run_composite(
            data_dir=data, out_dir=self.root / "out", layout="matrix",
            columns=3, fit="fit", formats=("png",), auto_workbook_path=auto_wb)
        run_dir = Path(result["run_dir"])
        self.assertEqual(result["report"]["panel_count"], 6)
        layout = json.loads((run_dir / "layout.json").read_text(encoding="utf-8"))
        self.assertEqual(layout["selected"]["family"], "matrix")
        self.assertEqual(result["report"]["panel_count"], 6)
        # 自动生成的工作簿已写入六行图片与行列分组。
        from openpyxl import load_workbook
        book = load_workbook(auto_wb, read_only=True, data_only=True)
        panel = book["面板"]
        rows = [r for r in panel.iter_rows(min_row=5, values_only=True) if r[1]]
        self.assertEqual(len(rows), 6)
        groups = {(r[2], r[3]) for r in rows}
        self.assertEqual(len(groups), 6)
        book.close()
        # 快照工作簿随运行目录保留。
        self.assertTrue((run_dir / "input_snapshot.xlsx").exists())


    def test_auto_matrix_contains_gradient_axes(self):
        data = self.root / "data"
        for index in range(2):
            _make_image(data, f"{index + 1}.png", (400, 240))
        workbook = self.root / "auto.xlsx"
        result = run_composite(data_dir=data, out_dir=self.root / "out", layout="matrix",
                               columns=2, fit="fit", formats=("png",), auto_workbook_path=workbook)
        panels, matrix, axes, summary = composite.load_matrix_workbook(workbook)
        self.assertEqual([axis.color_mode for axis in axes], ["gradient", "gradient"])
        self.assertEqual([axis.title for axis in axes], ["", ""])
        self.assertEqual(summary["settings"]["horizontal_axis"], "yes")
        scene = composite.load_project(Path(result["run_dir"]) / "composite_project.json")
        arrows = [obj for obj in scene["objects"] if obj["type"] == "arrow" and obj.get("visible", True)]
        self.assertEqual(len(arrows), 2)
        self.assertTrue(all(obj["style"]["color_mode"] == "gradient" for obj in arrows))
        self.assertEqual(composite.validate_scene_objects(scene), [])

    def test_gradient_arrow_renderer_uses_endpoint_colors(self):
        import numpy as np
        from PIL import Image
        from matplotlib import pyplot as plt
        scene = {"canvas": {"width_cm": 5.0, "height_cm": 3.0}, "objects": [{
            "id": "obj-axis-test", "type": "arrow", "bounds": [0.5, 1.5, 4.0, 0.0],
            "z_order": 110, "source_id": "", "text": "速度方向", "visible": True, "locked": False,
            "style": {"color_mode": "gradient", "color": "#0000FF", "gradient_end": "#FF0000",
                      "line_width_pt": 2.0, "arrow_length_mm": 4.0, "arrow_width_mm": 2.5,
                      "arrow_mode": "end", "arrow_shape": "filled", "title_rect": [0.5, 2.0, 4.0, 0.5],
                      "title_rotation": 0.0}}]}
        figure, outputs, warnings = composite.render_scene(
            scene, self.root, dpi=150, formats=("png",), label_font_size_pt=8.0)
        self.assertTrue((self.root / "composite.png").is_file())
        pixels = np.asarray(Image.open(self.root / "composite.png").convert("RGB"))
        blue = ((pixels[:, :, 2] > 150) & (pixels[:, :, 0] < 100)).sum()
        red = ((pixels[:, :, 0] > 150) & (pixels[:, :, 2] < 100)).sum()
        self.assertGreater(int(blue), 20)
        self.assertGreater(int(red), 5)

    def test_template_does_not_enable_missing_example_images(self):
        import importlib.util
        script = SCIPIC / "build_matrix_template.py"
        spec = importlib.util.spec_from_file_location("build_matrix_template", script)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        target = self.root / "template.xlsx"
        module.build_workbook().save(target)
        with self.assertRaisesRegex(CompositeError, "没有启用"):
            composite.load_matrix_workbook(target)


if __name__ == "__main__":
    unittest.main()
