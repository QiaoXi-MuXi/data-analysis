# -*- coding: utf-8 -*-
"""SCI 多面板图片组图（composite）引擎与 CLI。

本模块与现有 Excel 柱状折线 / 双组柱状模板相互独立：只读取 ``data/`` 下的
位图，按图片数量、宽高比和目标画布生成候选布局，推荐其中一种，导出
PNG/PDF/SVG 并保存可继续编辑的工程 JSON。原始图片只读，不覆盖、不缓存到
输入目录。

坐标单位统一为物理厘米；字号 / 线宽用 pt，间距用 mm，DPI 只影响 PNG 栅格
密度。布局计算、场景模型与渲染分离，CLI、GUI 和自动化测试复用同一套几何结果。

架构（四层，禁止跨层各写一套坐标）：
  1. 输入层：``discover_images`` 目录发现；``load_matrix_workbook`` Excel 矩阵配置。
  2. 布局层：``measure_text``、``build_panel_slots``、矩阵 / 网格几何、几何校验。
  3. 场景层：``SceneObject`` 统一对象协议；JSON 是唯一持久化真相，schema v2。
  4. 渲染层：``render_scene`` 遍历场景对象绘制，PNG/PDF/SVG 共用同一几何。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
from dataclasses import dataclass, field, asdict
from datetime import datetime
from pathlib import Path
import re
import sys
from uuid import uuid4
import warnings

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent
WORKSPACE_ROOT = ROOT.parent
for _directory in (str(ROOT), str(WORKSPACE_ROOT)):
    if _directory not in sys.path:
        sys.path.insert(0, _directory)

VERSION = "2.0.0"
SCHEMA_VERSION = 2
CM_PER_INCH = 2.54

SUPPORTED_SUFFIX = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}
# PDF/SVG/EPS 矢量输入与 GIF 动画在本阶段明确拒绝；不静默转成低质量位图。
UNSUPPORTED_SUFFIX = {".pdf", ".svg", ".eps", ".gif"}

DEFAULT_WIDTH_CM = 17.5
DEFAULT_GAP_MM = 2.0
DEFAULT_MARGIN_MM = 3.0
DEFAULT_DPI = 600
DEFAULT_LABEL_SIZE_PT = 8.0
# 新工程默认：编号位于图片下方独立标签带，不压图片。
DEFAULT_LABEL_POSITION = "bottom"
DEFAULT_LABEL_STYLE = "(a)"
DEFAULT_FIT = "fit"

# 编号字号自适应：参考面板宽 8 cm 对应 8 pt，按面板宽度缩放，限制在 6～12 pt。
LABEL_AUTO: float | None = None
LABEL_SIZE_MIN_PT = 6.0
LABEL_SIZE_MAX_PT = 12.0
LABEL_REF_PANEL_W_CM = 8.0

# 标签带几何（mm / pt）。
LABEL_PAD_MM = 0.6
LABEL_GAP_MM = 0.8
LABEL_BAND_MIN_MM = 3.2
LABEL_CAPTION_GAP_MM = 1.2

LABEL_STYLES = {"(a)", "a", "A"}
LABEL_POSITIONS = {"bottom", "outside-top", "inside-top-left", "none"}
FIT_MODES = {"fit", "fill"}
SORT_MODES = {"name", "mtime", "manual"}
LAYOUT_PRESETS = {"recommended", "grid", "single-row", "single-column", "matrix", "custom"}
ARROW_MODES = {"none", "start", "end", "both"}
ARROW_SHAPES = {"open", "filled", "triangle"}
COLOR_MODES = {"single", "gradient", "custom"}

# 比例分类阈值（仅作为推荐依据，不把方图裁成横/竖图）。
LANDSCAPE_MIN = 1.3
PORTRAIT_MAX = 0.77

# 布局评分权重：可解释加权，不是黑箱；紧凑/统一/可读目标通过权重微调。
SCORE_WEIGHTS = {
    "compact": {"blank": 1.0, "size_bias": 0.6, "consistency": 0.2, "complexity": 0.1},
    "uniform": {"blank": 0.5, "size_bias": 0.4, "consistency": 1.0, "complexity": 0.1},
    "readable": {"blank": 0.4, "size_bias": 1.0, "consistency": 0.3, "complexity": 0.1},
}

# 参考图2样式默认色板（可在 Excel / GUI 覆盖）。
DEFAULT_COLORS = {
    "text": "#222222",
    "muted": "#555555",
    "background": "#FFFFFF",
    "axis_horizontal": "#4BA3C7",
    "axis_vertical": "#6C8EBF",
    "arrow": "#E78A8A",
    "axis_line_pt": 5.0,
    "arrow_length_mm": 4.0,
    "arrow_width_mm": 2.5,
}

MIN_PANEL_WIDTH_MM = 15.0
MIN_IMAGE_HEIGHT_MM = 10.0


class CompositeError(ValueError):
    """用户可纠正的组图输入 / 布局 / 参数错误。"""


# --------------------------------------------------------------------------- #
# 编号与自然排序
# --------------------------------------------------------------------------- #

def natural_key(name: str):
    """文件名自然排序：``2`` 排在 ``10`` 前，大小写不敏感。"""
    text = str(name)
    key = []
    for part in re.split(r"(\d+)", text):
        if part.isdigit():
            key.append((0, int(part), len(part)))
        else:
            key.append((1, part.casefold()))
    return (key, text.casefold())


def panel_label(index: int, style: str) -> str:
    """行优先面板编号；0 -> a/(a)/A。超过 26 个用 aa、ab……可逆。"""
    if index < 0:
        raise CompositeError("面板编号不能为负。")
    if style == "a":
        base = _alpha(index)
    elif style == "A":
        base = _alpha(index).upper()
    else:
        base = f"({_alpha(index)})"
    return base


def _alpha(index: int) -> str:
    if index < 26:
        return chr(ord("a") + index)
    letters: list[str] = []
    n = index
    while n >= 0:
        n, rem = divmod(n, 26)
        letters.append(chr(ord("a") + rem))
        n -= 1
        if n < 0:
            break
    return "".join(reversed(letters))


def _validate_color(value: str, *, field: str = "颜色") -> str:
    """统一颜色校验：接受 #RRGGBB / #RRGGBBAA，拒绝非法值并指出字段。"""
    if value is None:
        raise CompositeError(f"{field}不能为空。")
    text = str(value).strip()
    if not text:
        raise CompositeError(f"{field}不能为空。")
    if re.fullmatch(r"#[0-9A-Fa-f]{6}([0-9A-Fa-f]{2})?", text):
        return text.upper()
    raise CompositeError(f"{field}格式非法：{text!r}；应为 #RRGGBB 或 #RRGGBBAA。")


# --------------------------------------------------------------------------- #
# 输入发现与元数据
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class PanelSpec:
    """一张源图片的只读规格。"""

    source_id: str
    path: str
    rel_name: str
    width_px: int
    height_px: int
    mode: str
    format: str
    size_bytes: int
    sha256: str
    dpi: tuple | None
    orientation: int
    exif_applied: bool
    animation: bool
    sort_key: tuple
    aspect: float = 0.0
    direction: str = "square"
    row_key: str = ""
    column_key: str = ""
    row_order: int | None = None
    column_order: int | None = None
    manual_label: str = ""
    parent_label: str = ""
    panel_title: str = ""
    fit_override: str = ""
    note: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def _read_image_meta(path: Path):
    """读取位图元数据；损坏 / 零尺寸 / 不支持格式抛出可读错误。"""
    from PIL import Image, ImageOps
    suffix = path.suffix.casefold()
    if suffix in UNSUPPORTED_SUFFIX:
        raise CompositeError(f"暂不支持的格式（{suffix}）：{path.name}；本阶段仅支持位图。")
    if suffix not in SUPPORTED_SUFFIX:
        raise CompositeError(f"不支持的图片格式：{path.name}")
    try:
        with Image.open(path) as image:
            image.load()
            original_size = image.size
            mode = image.mode
            fmt = image.format or suffix.lstrip(".").upper()
            animation = bool(getattr(image, "is_animated", False))
            exif_orientation = 1
            try:
                exif = image.getexif()
                if exif is not None:
                    exif_orientation = int(exif.get(274, 1) or 1)
            except Exception:
                exif_orientation = 1
            # EXIF 方向统一到正向像素；GIF/动画只取首帧并在记录中警告。
            oriented = ImageOps.exif_transpose(image)
            width, height = oriented.size
            if width <= 0 or height <= 0:
                raise CompositeError(f"图片尺寸为零：{path.name}")
            dpi = None
            if image.info.get("dpi"):
                try:
                    dpi = (float(image.info["dpi"][0]), float(image.info["dpi"][1]))
                except (TypeError, ValueError):
                    dpi = None
            sha = hashlib.sha256(path.read_bytes()).hexdigest()
            return {
                "width_px": width, "height_px": height, "mode": mode, "format": fmt,
                "size_bytes": path.stat().st_size, "sha256": sha, "dpi": dpi,
                "orientation": exif_orientation, "exif_applied": oriented.size != original_size,
                "animation": animation,
            }
    except CompositeError:
        raise
    except Exception as exc:
        raise CompositeError(f"无法读取图片 {path.name}：{type(exc).__name__}: {exc}") from exc


def discover_images(data_dir: Path, *, recursive: bool = False,
                    manual_order: list[str] | None = None,
                    excluded_dirs: tuple[Path, ...] = (),
                    record_panels: list[PanelSpec] | None = None) -> list[PanelSpec]:
    """扫描输入目录第一层（或递归），返回排序后的 PanelSpec 列表。"""
    data_dir = Path(data_dir)
    if not data_dir.is_dir():
        raise CompositeError(f"输入目录不存在：{data_dir}")
    excluded = {p.resolve() for p in excluded_dirs if p}
    candidates: list[Path] = []
    iterator = data_dir.rglob("*") if recursive else data_dir.iterdir()
    for entry in iterator:
        if not entry.is_file():
            continue
        if entry.resolve() in excluded:
            continue
        if entry.name.startswith(("~$", ".", "_")):
            continue
        suffix = entry.suffix.casefold()
        if suffix not in SUPPORTED_SUFFIX and suffix not in UNSUPPORTED_SUFFIX:
            continue
        if excluded and any(entry.resolve().is_relative_to(p) for p in excluded):
            continue
        candidates.append(entry)

    if manual_order is not None:
        by_name = {p.name: p for p in candidates}
        missing = [name for name in manual_order if name not in by_name]
        if missing:
            raise CompositeError("manual 排序中存在输入目录里没有的文件：" + "、".join(missing))
        ordered = [by_name[name] for name in manual_order]
        ordered.extend(p for p in candidates if p.name not in manual_order)
        candidates = ordered
    else:
        candidates.sort(key=lambda p: natural_key(p.name))

    panels: list[PanelSpec] = []
    unsupported: list[str] = []
    # 编号绑定初始扫描顺序；分组/跨行布局重排位置时，标签跟随图片实例，
    # 不在重排阶段重新从 (a) 编号。
    for scan_index, path in enumerate(candidates):
        if path.suffix.casefold() in UNSUPPORTED_SUFFIX:
            unsupported.append(path.name)
            continue
        meta = _read_image_meta(path)
        aspect = meta["width_px"] / meta["height_px"]
        direction = ("landscape" if aspect >= LANDSCAPE_MIN
                     else "portrait" if aspect <= PORTRAIT_MAX else "square")
        spec = PanelSpec(
            source_id=f"img-{scan_index + 1:03d}",
            path=str(path.resolve()),
            rel_name=path.name,
            aspect=aspect,
            direction=direction,
            sort_key=natural_key(path.name),
            **meta,
        )
        panels.append(spec)
    if unsupported:
        raise CompositeError("暂不支持的格式（PDF/SVG/EPS/GIF）：" + "、".join(unsupported))
    if not panels:
        raise CompositeError("输入目录中没有可支持的位图（PNG/JPEG/TIFF/BMP/WebP）。")
    if record_panels is not None:
        record_panels.clear()
        record_panels.extend(panels)
    return panels

# --------------------------------------------------------------------------- #
# 文本测量（真实字体度量，不按字符数估算）
# --------------------------------------------------------------------------- #

_FONT_CACHE: dict[str, object] = {}


# 编号 / 标题字体：拉丁优先 Arial，中文回退到系统可用的 CJK 字体，避免豆腐块。
FONT_FAMILY_FALLBACK = ["Arial", "Noto Sans SC", "Microsoft YaHei", "SimHei", "DejaVu Sans"]


def _resolve_family(style_family: str | None) -> list[str]:
    family = (style_family or "Arial").strip()
    if family and family != "Arial":
        return [family, *FONT_FAMILY_FALLBACK]
    return list(FONT_FAMILY_FALLBACK)


def _font_properties(style: dict, *, default_size_pt: float) -> "FontProperties":
    from matplotlib.font_manager import FontProperties
    style = style or {}
    families = _resolve_family(style.get("font"))
    size = style.get("font_size_pt") or default_size_pt
    weight = style.get("weight", "normal")
    key = (tuple(families), round(float(size), 2), weight)
    if key not in _FONT_CACHE:
        _FONT_CACHE[key] = FontProperties(family=families, size=float(size), weight=weight)
    return _FONT_CACHE[key]


def measure_text(text: str, style: dict, *, default_size_pt: float) -> dict:
    """用真实字体度量返回宽/高/baseline/descent（cm），含安全裕量。

    测量包含实际字体回退、粗体和括号；中文 / 上下标留有安全裕量。测量在
    Agg 后端的临时 renderer 上完成，不依赖当前是否已打开画布。
    """
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.text import TextPath

    if text in (None, ""):
        return {"width_cm": 0.0, "height_cm": 0.0, "baseline_cm": 0.0, "descent_cm": 0.0}
    font = _font_properties(style, default_size_pt=default_size_pt)
    size_pt = float(style.get("font_size_pt") or default_size_pt)
    # TextPath 以 pt 为单位；按字体度量取 ascent/descent，避免只量字面盒子。
    path = TextPath((0, 0), str(text), prop=font)
    # get_text_width_height_descent 走字体度量，包含实际字体回退与粗体。
    fig = plt.figure(figsize=(0.1, 0.1))
    renderer = fig.canvas.get_renderer()
    try:
        width_pt, height_pt, descent_pt = renderer.get_text_width_height_descent(
            str(text), font, ismath=False)
    finally:
        plt.close(fig)
    # TextPath 边界作为交叉校验；取字体度量与路径宽度的较大值，防止回退截断。
    path_bbox = path.get_extents()
    width_pt = max(width_pt, path_bbox.width)
    height_pt = max(height_pt, path_bbox.height)
    # 中文 / 上下标安全裕量：垂直方向多留 12%。
    height_pt = height_pt * 1.12
    width_cm = width_pt / 72 * CM_PER_INCH
    height_cm = height_pt / 72 * CM_PER_INCH
    descent_cm = descent_pt / 72 * CM_PER_INCH
    return {"width_cm": width_cm, "height_cm": height_cm,
            "baseline_cm": height_cm - descent_cm, "descent_cm": descent_cm}


def _mm(mm_value: float) -> float:
    return mm_value / 10.0


def _adaptive_label_pt(box_w: float) -> float:
    """自动字号：参考面板宽 8 cm 对应 8 pt，按面板宽度缩放并限制在 6～12 pt。"""
    scale = box_w / LABEL_REF_PANEL_W_CM
    size = DEFAULT_LABEL_SIZE_PT * scale
    return round(min(LABEL_SIZE_MAX_PT, max(LABEL_SIZE_MIN_PT, size)), 1)

# --------------------------------------------------------------------------- #
# 布局数据结构与几何计算
# --------------------------------------------------------------------------- #

@dataclass
class PanelBox:
    """面板框与图片在画布上的几何结果（单位：cm）。

    槽位从外到内：``panel_rect``（含标签的总区域）→ ``content_rect``
    （图片最大区域）→ ``image_rect``（按 fit/fill 与原比例计算的实际图片）；
    下方独立 ``label_band_rect`` / ``label_rect``，可选 ``caption_rect``。
    """

    source_id: str
    row: int
    col: int
    row_span: int
    col_span: int
    panel_rect: list[float]
    content_rect: list[float]
    image_rect: list[float]
    label_band_rect: list[float]
    label_rect: list[float]
    caption_rect: list[float]
    scale: float
    crop: dict
    label: str
    fit: str
    label_position: str
    label_font_size_pt: float | None = None
    row_key: str = ""
    column_key: str = ""
    order: int = 0
    parent_label: str = ""
    warnings: list[str] = field(default_factory=list)
    overflow: bool = False
    effective_dpi: float | None = None

    @property
    def box_x(self): return self.panel_rect[0]
    @property
    def box_y(self): return self.panel_rect[1]
    @property
    def box_w(self): return self.panel_rect[2]
    @property
    def box_h(self): return self.panel_rect[3]
    @property
    def image_x(self): return self.image_rect[0]
    @property
    def image_y(self): return self.image_rect[1]
    @property
    def image_w(self): return self.image_rect[2]
    @property
    def image_h(self): return self.image_rect[3]


@dataclass
class AxisSpec:
    """横 / 纵方向轴（场景对象）；只表达用户指定的方向关系，不生成坐标刻度。"""

    axis_id: str
    enabled: bool
    orientation: str  # horizontal / vertical
    title: str
    scope: list[str]
    arrow_mode: str
    arrow_shape: str
    color_mode: str
    color: str
    gradient_end: str
    line_width_pt: float
    arrow_length_mm: float
    arrow_width_mm: float
    title_offset_mm: float
    title_rotation: float = 0.0
    visible: bool = True
    locked: bool = False

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "AxisSpec":
        return cls(
            axis_id=str(data.get("axis_id", "")), enabled=bool(data.get("enabled", False)),
            orientation=str(data.get("orientation", "horizontal")),
            title=str(data.get("title", "")), scope=list(data.get("scope") or []),
            arrow_mode=str(data.get("arrow_mode", "end")),
            arrow_shape=str(data.get("arrow_shape", "filled")),
            color_mode=str(data.get("color_mode", "single")),
            color=str(data.get("color", DEFAULT_COLORS["axis_horizontal"])),
            gradient_end=str(data.get("gradient_end", DEFAULT_COLORS["arrow"])),
            line_width_pt=float(data.get("line_width_pt", DEFAULT_COLORS["axis_line_pt"])),
            arrow_length_mm=float(data.get("arrow_length_mm", DEFAULT_COLORS["arrow_length_mm"])),
            arrow_width_mm=float(data.get("arrow_width_mm", DEFAULT_COLORS["arrow_width_mm"])),
            title_offset_mm=float(data.get("title_offset_mm", 1.0)),
            title_rotation=float(data.get("title_rotation", 0.0)),
            visible=bool(data.get("visible", True)), locked=bool(data.get("locked", False)))


@dataclass
class MatrixConfig:
    enabled: bool = False
    rows: list[dict] = field(default_factory=list)
    columns: list[dict] = field(default_factory=list)
    row_header_band_cm: float = 1.0
    column_header_band_cm: float = 0.6
    horizontal_axis_band_cm: float = 1.2
    vertical_axis_band_cm: float = 1.0
    label_position: str = DEFAULT_LABEL_POSITION
    label_gap_mm: float = LABEL_GAP_MM
    label_band_height_cm: float | None = None
    label_style: str = DEFAULT_LABEL_STYLE
    label_order: str = "row-major"
    header_font_size_pt: float = 8.0

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict | None) -> "MatrixConfig":
        data = data or {}
        return cls(
            enabled=bool(data.get("enabled", False)),
            rows=list(data.get("rows") or []), columns=list(data.get("columns") or []),
            row_header_band_cm=float(data.get("row_header_band_cm", 1.0)),
            column_header_band_cm=float(data.get("column_header_band_cm", 0.6)),
            horizontal_axis_band_cm=float(data.get("horizontal_axis_band_cm", 1.2)),
            vertical_axis_band_cm=float(data.get("vertical_axis_band_cm", 1.0)),
            label_position=str(data.get("label_position", DEFAULT_LABEL_POSITION)),
            label_gap_mm=float(data.get("label_gap_mm", LABEL_GAP_MM)),
            label_band_height_cm=data.get("label_band_height_cm"),
            label_style=str(data.get("label_style", DEFAULT_LABEL_STYLE)),
            label_order=str(data.get("label_order", "row-major")),
            header_font_size_pt=_matrix_header_font_size(data))


@dataclass
class LayoutSpec:
    """一种候选布局；网格/行式/自由/矩阵方案共用同一可序列化结构。"""

    family: str
    rows: int
    columns: int
    boxes: list[PanelBox]
    canvas_w_cm: float
    canvas_h_cm: float
    gap_mm: float
    margin_mm: float
    score: float
    score_breakdown: dict
    reason: str
    target: str
    matrix: MatrixConfig = field(default_factory=MatrixConfig)
    axes: list[AxisSpec] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "family": self.family, "rows": self.rows, "columns": self.columns,
            "canvas_w_cm": self.canvas_w_cm, "canvas_h_cm": self.canvas_h_cm,
            "gap_mm": self.gap_mm, "margin_mm": self.margin_mm,
            "score": round(self.score, 4), "score_breakdown": self.score_breakdown,
            "reason": self.reason, "target": self.target,
            "matrix": self.matrix.to_dict(),
            "axes": [a.to_dict() for a in self.axes],
            "boxes": [_box_dict(box) for box in self.boxes],
        }


def _box_dict(box: PanelBox) -> dict:
    return {
        "source_id": box.source_id, "row": box.row, "col": box.col,
        "row_span": box.row_span, "col_span": box.col_span,
        "panel_rect": list(box.panel_rect),
        "content_rect": list(box.content_rect),
        "image_rect": list(box.image_rect),
        "label_band_rect": list(box.label_band_rect),
        "label_rect": list(box.label_rect),
        "caption_rect": list(box.caption_rect),
        "scale": round(box.scale, 6), "crop": box.crop, "label": box.label,
        "fit": box.fit, "label_position": box.label_position,
        "label_font_size_pt": box.label_font_size_pt,
        "row_key": box.row_key, "column_key": box.column_key, "order": box.order,
        "parent_label": box.parent_label, "warnings": box.warnings,
        "overflow": box.overflow, "effective_dpi": box.effective_dpi,
    }


def _box_from_dict(data: dict) -> PanelBox:
    return PanelBox(
        source_id=data["source_id"], row=int(data["row"]), col=int(data["col"]),
        row_span=int(data["row_span"]), col_span=int(data["col_span"]),
        panel_rect=list(data["panel_rect"]), content_rect=list(data["content_rect"]),
        image_rect=list(data["image_rect"]), label_band_rect=list(data["label_band_rect"]),
        label_rect=list(data["label_rect"]), caption_rect=list(data["caption_rect"]),
        scale=float(data.get("scale", 1.0)), crop=dict(data.get("crop") or {}),
        label=data["label"], fit=data.get("fit", "fit"),
        label_position=data.get("label_position", DEFAULT_LABEL_POSITION),
        label_font_size_pt=data.get("label_font_size_pt"),
        row_key=data.get("row_key", ""), column_key=data.get("column_key", ""),
        order=int(data.get("order", 0)), parent_label=data.get("parent_label", ""),
        warnings=list(data.get("warnings") or []), overflow=bool(data.get("overflow", False)),
        effective_dpi=data.get("effective_dpi"))


def _layout_from_dict(data: dict) -> LayoutSpec:
    return LayoutSpec(
        family=data["family"], rows=int(data["rows"]), columns=int(data["columns"]),
        boxes=[_box_from_dict(box) for box in data["boxes"]],
        canvas_w_cm=float(data["canvas_w_cm"]), canvas_h_cm=float(data["canvas_h_cm"]),
        gap_mm=float(data["gap_mm"]), margin_mm=float(data["margin_mm"]),
        score=float(data.get("score", 0.0)),
        score_breakdown=dict(data.get("score_breakdown") or {}),
        reason=data.get("reason", ""), target=data.get("target", "readable"),
        matrix=MatrixConfig.from_dict(data.get("matrix")),
        axes=[AxisSpec.from_dict(a) for a in data.get("axes", [])])

# --------------------------------------------------------------------------- #
# 面板槽位划分与适配（先分配标签槽位，再计算图片框）
# --------------------------------------------------------------------------- #

def _fit_image(panel: PanelSpec, box_w: float, box_h: float, fit: str) -> tuple[float, float, float, dict]:
    """在面板内容框内等比例适配；返回图片宽高、缩放比与裁切参数（cm）。"""
    src_ar = panel.aspect
    if fit == "fill":
        scale = max(box_w / panel.width_px, box_h / panel.height_px)
        image_w = panel.width_px * scale
        image_h = panel.height_px * scale
        crop = {"mode": "fill", "crop_w_px": round(box_w / scale, 2),
                "crop_h_px": round(box_h / scale, 2),
                "offset_x_px": round(max(0.0, (image_w - box_w) / 2 / scale), 2),
                "offset_y_px": round(max(0.0, (image_h - box_h) / 2 / scale), 2)}
    else:
        scale = min(box_w / panel.width_px, box_h / panel.height_px)
        image_w = panel.width_px * scale
        image_h = panel.height_px * scale
        crop = {"mode": "fit", "crop_w_px": panel.width_px, "crop_h_px": panel.height_px,
                "offset_x_px": 0.0, "offset_y_px": 0.0}
    return image_w, image_h, scale, crop


def _slot_panel(panel: PanelSpec, panel_rect: list[float], *, fit: str, label_position: str,
                label_size_pt: float | None, label_text: str, caption_text: str,
                label_style: dict, gap_mm: float) -> PanelBox:
    """把一个面板外框划分为内容框、图片框、编号带 / 编号框 / 标题框。

    顺序固定为：图片 → 编号 → 小标题（bottom）；标签槽位在图片缩放前扣除。
    """
    px, py, pw, ph = panel_rect
    pad = _mm(LABEL_PAD_MM)
    gap = _mm(gap_mm)
    warnings: list[str] = []

    caption_text = (caption_text or "").strip()
    caption_h = 0.0
    caption_rect = [px, py + ph, pw, 0.0]
    if caption_text:
        cap_style = dict(label_style)
        cap_style["font_size_pt"] = 8.0
        cap_meas = measure_text(caption_text, cap_style, default_size_pt=8.0)
        caption_h = cap_meas["height_cm"] + 2 * pad
        caption_rect = [px, py + ph - caption_h, pw, caption_h]

    if label_position == "none" or label_text in (None, ""):
        label_band_rect = [px, py + ph, pw, 0.0]
        label_rect = [px, py + ph, pw, 0.0]
        content_rect = [px, py, pw, ph - caption_h]
        used_label_h = 0.0
        effective_pt = label_size_pt
    else:
        if label_size_pt is None:
            effective_pt = _adaptive_label_pt(pw)
        else:
            effective_pt = float(label_size_pt)
        style = dict(label_style)
        style["font_size_pt"] = effective_pt
        measured = measure_text(label_text, style, default_size_pt=effective_pt)
        text_w = measured["width_cm"]
        text_h = measured["height_cm"]

        if label_position == "inside-top-left":
            # 兼容旧工程 / 用户手动选择：标签留在图片内左上，但几何上不参与
            # 自动默认布局；此处不扣减内容高度，渲染时加覆盖警告。
            label_band_rect = [px, py, pw, 0.0]
            content_rect = [px, py, pw, ph - caption_h]
            band_h = 0.0
            lx = px + pad
            ly = py + pad
            label_rect = [lx, ly, text_w + 2 * pad, text_h + 2 * pad]
            warnings.append("inside 编号与图片同槽位；自动布局建议改用 bottom。")
        elif label_position == "outside-top":
            # 顶部独立槽位：先预留标签带，内容向下让位，不向上一行借空间。
            band_h = max(_mm(LABEL_BAND_MIN_MM), text_h + 2 * pad + gap)
            label_band_rect = [px, py, pw, band_h]
            content_rect = [px, py + band_h, pw, ph - band_h - caption_h]
            lx = px + (pw - text_w) / 2
            ly = py + gap
            label_rect = [lx, ly, text_w + 2 * pad, text_h + 2 * pad]
        else:
            # bottom（默认）：编号带位于内容区下方，图片在上、编号居中在下。
            band_h = max(_mm(LABEL_BAND_MIN_MM), text_h + 2 * pad + gap)
            content_h = ph - band_h - caption_h
            content_rect = [px, py, pw, content_h]
            label_band_rect = [px, py + content_h, pw, band_h]
            lx = px + (pw - text_w) / 2
            ly = py + content_h + gap
            label_rect = [lx, ly, text_w + 2 * pad, text_h + 2 * pad]
        used_label_h = band_h

    cw, ch = content_rect[2], content_rect[3]
    if cw <= 0 or ch <= 0:
        raise CompositeError("面板内容区为负；请增大画布、减少列数或关闭可选标题。")
    if cw < _mm(MIN_PANEL_WIDTH_MM):
        warnings.append("面板宽度小于 15 mm，可能不易阅读。")
    src_ar = panel.aspect
    if fit == "fill":
        # 填满内容框：等比放大到覆盖内容框，超出部分由裁切参数记录；
        # 绘制矩形裁剪到内容框，不侵入下方编号带。
        scale = max(cw / panel.width_px, ch / panel.height_px)
        raw_w = panel.width_px * scale
        raw_h = panel.height_px * scale
        image_w = min(raw_w, cw)
        image_h = min(raw_h, ch)
        crop = {"mode": "fill", "crop_w_px": round(cw / scale, 2),
                "crop_h_px": round(ch / scale, 2),
                "offset_x_px": round(max(0.0, (raw_w - cw) / 2 / scale), 2),
                "offset_y_px": round(max(0.0, (raw_h - ch) / 2 / scale), 2)}
    else:
        scale = min(cw / panel.width_px, ch / panel.height_px)
        image_w = panel.width_px * scale
        image_h = panel.height_px * scale
        crop = {"mode": "fit", "crop_w_px": panel.width_px, "crop_h_px": panel.height_px,
                "offset_x_px": 0.0, "offset_y_px": 0.0}
    image_x = content_rect[0] + (cw - image_w) / 2
    image_y = content_rect[1] + (ch - image_h) / 2
    image_rect = [image_x, image_y, image_w, image_h]

    effective_dpi = None
    if panel.dpi and panel.dpi[0] > 0:
        effective_dpi = (image_w / CM_PER_INCH) / (panel.width_px / panel.dpi[0])

    overflow = bool(content_rect[2] < 0 or content_rect[3] < 0)
    return PanelBox(
        source_id=panel.source_id, row=0, col=0, row_span=1, col_span=1,
        panel_rect=[px, py, pw, ph], content_rect=content_rect, image_rect=image_rect,
        label_band_rect=label_band_rect, label_rect=label_rect, caption_rect=caption_rect,
        scale=scale, crop=crop, label=label_text, fit=fit, label_position=label_position,
        label_font_size_pt=effective_pt, row_key=panel.row_key, column_key=panel.column_key,
        order=0, parent_label=panel.parent_label, warnings=warnings, overflow=overflow,
        effective_dpi=effective_dpi)


def _rects_overlap(a: list[float], b: list[float]) -> float:
    """返回两个轴对齐矩形的相交面积（cm²）；空矩形面积为 0。"""
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    if aw <= 0 or ah <= 0 or bw <= 0 or bh <= 0:
        return 0.0
    ox = max(0.0, min(ax + aw, bx + bw) - max(ax, bx))
    oy = max(0.0, min(ay + ah, by + bh) - max(ay, by))
    return ox * oy


def validate_scene_geometry(boxes: list[PanelBox], canvas_w: float, canvas_h: float) -> list[str]:
    """硬约束校验：图片与自动编号 / 标题不相交；槽位不互相交；对象不出画布。

    返回警告 / 错误清单；存在不可交付相交时调用方应拒绝该候选。
    """
    problems: list[str] = []
    for box in boxes:
        x, y, w, h = box.panel_rect
        if x < -1e-6 or y < -1e-6 or x + w > canvas_w + 1e-6 or y + h > canvas_h + 1e-6:
            problems.append(f"{box.source_id} 面板越出画布。")
        if box.image_w <= 0 or box.image_h <= 0:
            problems.append(f"{box.source_id} 图片尺寸为零。")
        # 自动编号（bottom / outside-top）必须与实际绘制图片不相交。
        # fill 模式图片可能大于内容框，校验以实际 image_rect 为准。
        if box.label_position in ("bottom", "outside-top") and box.label_rect[2] > 0:
            if _rects_overlap(box.image_rect, box.label_rect) > 1e-6:
                problems.append(f"{box.source_id} 编号与图片相交。")
            if _rects_overlap(box.image_rect, box.caption_rect) > 1e-6:
                problems.append(f"{box.source_id} 标题与图片相交。")
    # 相邻面板槽位不得相交。
    for i, left in enumerate(boxes):
        for right in boxes[i + 1:]:
            if _rects_overlap(left.panel_rect, right.panel_rect) > 1e-6:
                problems.append(f"{left.source_id} 与 {right.source_id} 面板槽位相交。")
    return problems


def validate_scene_objects(scene: dict) -> list[str]:
    """Check visible objects and arrow labels against the canvas."""
    canvas = scene.get("canvas") or {}
    width, height = float(canvas.get("width_cm", 0)), float(canvas.get("height_cm", 0))
    problems: list[str] = []
    for obj in scene.get("objects", []):
        if not obj.get("visible", True):
            continue
        for kind, rect in (("对象", obj.get("bounds")),
                           ("标题", (obj.get("style") or {}).get("title_rect"))):
            if not rect or len(rect) != 4:
                continue
            x, y, w, h = (float(v) for v in rect)
            if x < -1e-6 or y < -1e-6 or x + w > width + 1e-6 or y + h > height + 1e-6:
                problems.append(f"{obj.get('id', '未命名对象')} 的{kind}越出画布。")
    return problems


def _default_reason(family: str, panels: list[PanelSpec]) -> str:
    n = len(panels)
    if family == "single-row":
        return f"{n} 张图排成一行，阅读顺序连续，适合横向栏宽展示。"
    if family == "single-column":
        return f"{n} 张图排成一列，适合纵向画布或竖图较多的场景。"
    if family == "cross-row":
        return "宽图独占整行，其余方/竖图分组排布，减少横向留白。"
    if family == "grid":
        return "规则网格，面板尺寸一致，编号顺序自然。"
    if family == "matrix":
        return "按行组 × 列组排布的科研矩阵，行列标题与方向轴独立成带。"
    return "自由排布候选。"


def _score_layout(boxes: list[PanelBox], canvas_w: float, canvas_h: float,
                  target: str, family: str) -> tuple[float, dict]:
    weights = SCORE_WEIGHTS.get(target, SCORE_WEIGHTS["readable"])
    panel_area = sum(b.box_w * b.box_h for b in boxes)
    image_area = sum(b.image_w * b.image_h for b in boxes)
    canvas_area = max(canvas_w * canvas_h, 1e-6)
    blank = 1 - panel_area / canvas_area
    image_use = image_area / canvas_area
    fit_fill = (image_area / panel_area) if panel_area > 0 else 0.0

    min_box = min(b.box_w * b.box_h for b in boxes) if boxes else 0.0
    size_bias = 1.0 / (1.0 + max(0.0, 3.0 - min_box))
    ratios = [b.box_w / max(b.box_h, 1e-6) for b in boxes]
    if ratios:
        mean_ratio = sum(ratios) / len(ratios)
        consistency = 1.0 / (1.0 + sum(abs(r - mean_ratio) for r in ratios) / len(ratios))
    else:
        consistency = 0.0
    complexity = 0.0 if family in ("grid", "single-row", "single-column") else 0.15

    # 外框以 3:2 为参考，横版和竖版同等评分；缺角或空位降低矩形填充度。
    frame_w = max(b.box_x + b.box_w for b in boxes) - min(b.box_x for b in boxes)
    frame_h = max(b.box_y + b.box_h for b in boxes) - min(b.box_y for b in boxes)
    frame_ratio = max(frame_w, frame_h) / min(frame_w, frame_h)
    proportion = math.exp(-abs(math.log(frame_ratio / 1.5)))
    rectangular_fill = min(1.0, panel_area / (frame_w * frame_h))
    breakdown = {"frame_ratio": round(frame_ratio, 4), "proportion": round(proportion, 4),
                 "rectangular_fill": round(rectangular_fill, 4),
                 "blank": round(blank, 4), "image_use": round(image_use, 4),
                 "fit_fill": round(fit_fill, 4),
                 "min_panel_cm2": round(min_box, 4), "consistency": round(consistency, 4),
                 "complexity": complexity}
    score = (proportion * 1.1 + rectangular_fill * 0.6 + image_use * 1.2 + fit_fill * 0.9
             - weights["blank"] * blank * 0.25
             - weights["size_bias"] * (1 - size_bias) * 0.15
             - weights["consistency"] * (1 - consistency) * 0.2
             - weights["complexity"] * complexity * 0.2)
    return round(score, 4), breakdown


def _estimate_canvas(panels: list[PanelSpec], *, target: str,
                     width_cm: float | None, gap_mm: float, margin_mm: float) -> tuple[float, float]:
    if width_cm is not None:
        canvas_w = width_cm
    elif target == "portrait":
        canvas_w = 12.0
    else:
        canvas_w = DEFAULT_WIDTH_CM
    n = len(panels)
    avg_ar = sum(p.aspect for p in panels) / n
    landscape_n = sum(1 for p in panels if p.direction == "landscape")
    if target == "compact":
        per_row = max(1, round(math.sqrt(n * avg_ar)))
    elif target == "uniform":
        per_row = max(1, math.ceil(math.sqrt(n)))
    else:
        per_row = max(1, round(avg_ar * 1.4))
    rows_guess = max(1, math.ceil(n / per_row))
    panel_w = (canvas_w - 2 * margin_mm / 10) / per_row
    band_h = LABEL_BAND_MIN_MM / 10.0
    panel_h = panel_w / max(avg_ar, 0.3) + band_h
    gap = gap_mm / 10
    canvas_h = 2 * margin_mm / 10 + rows_guess * panel_h + (rows_guess - 1) * gap
    canvas_h = min(max(canvas_h, 6.0), 40.0)
    if landscape_n >= max(1, n // 2) and width_cm is None:
        canvas_w = min(22.0, canvas_w * 1.1)
    return round(canvas_w, 4), round(canvas_h, 4)


def _fit_canvas_height(boxes: list[PanelBox], margin_mm: float) -> float:
    if not boxes:
        return 6.0
    bottom = max(b.box_y + b.box_h for b in boxes)
    return bottom + _mm(margin_mm)


def _label_band_height_cm(label_position: str) -> float:
    """底部 / 顶部标签带的预留高度（cm）；none / inside 不预留。"""
    if label_position in ("none", "inside-top-left"):
        return 0.0
    return LABEL_BAND_MIN_MM / 10.0


def _panel_panel_height_cm(panel: PanelSpec, panel_w: float, label_position: str) -> float:
    """单面板外框高度：图片等比高度 + 底部标签带。"""
    image_h = panel_w / max(panel.aspect, 0.3)
    return image_h + _label_band_height_cm(label_position)


def _label_for(panel: PanelSpec, index: int, label_style: str) -> str:
    return panel.manual_label.strip() or panel_label(index, label_style)


def _grid_boxes(panels: list[PanelSpec], rows: int, columns: int, *,
                canvas_w_cm: float, canvas_h_cm: float, gap_mm: float, margin_mm: float,
                fit: str, label_position: str, label_size_pt: float, label_style: str,
                spans: dict[str, tuple[int, int]] | None = None, family: str = "grid",
                target: str = "readable", reason: str = "", row_ar: list[float] | None = None,
                ordered: list[PanelSpec] | None = None,
                label_style_props: dict | None = None) -> LayoutSpec:
    """规则网格几何；spans 允许个别面板跨行/跨列；row_ar 支持非均匀行高。"""
    gap = _mm(gap_mm)
    margin = _mm(margin_mm)
    inner_w = canvas_w_cm - 2 * margin
    inner_h = canvas_h_cm - 2 * margin
    available_h = inner_h - gap * (rows - 1)
    col_w = (inner_w - gap * (columns - 1)) / columns
    if col_w <= 0 or available_h <= 0:
        raise CompositeError("间距或边距过大，面板框为负；请减小 gap/margin 或增大画布。")
    if row_ar and len(row_ar) == rows:
        raw_h = [col_w / max(ar, 0.3) for ar in row_ar]
        scale_h = min(1.0, available_h / sum(raw_h))
        row_h = [h * scale_h for h in raw_h]
    else:
        uniform_h = available_h / rows
        row_h = [uniform_h] * rows

    boxes: list[PanelBox] = []
    row_y = [margin]
    for r in range(1, rows):
        row_y.append(row_y[-1] + row_h[r - 1] + gap)

    positioned = ordered if ordered is not None else panels
    index_by_id = {p.source_id: i for i, p in enumerate(panels)}

    reserved: set[tuple[int, int]] = set()
    span_map: dict[str, tuple[int, int]] = {}
    if spans:
        for panel in panels:
            if panel.source_id in spans:
                r_span, c_span = spans[panel.source_id]
                for dr in range(r_span):
                    for dc in range(c_span):
                        reserved.add((dr, dc))
                span_map[panel.source_id] = (r_span, c_span)
    free_cells = [(r, c) for r in range(rows) for c in range(columns) if (r, c) not in reserved]
    free_iter = iter(free_cells)

    props = label_style_props or {"font": "Arial", "weight": "bold", "color": DEFAULT_COLORS["text"]}

    for panel in positioned:
        index = index_by_id[panel.source_id]
        if panel.source_id in span_map:
            row_span, col_span = span_map[panel.source_id]
            row, col = 0, 0
        else:
            try:
                row, col = next(free_iter)
            except StopIteration:
                raise CompositeError("面板数量超过网格单元。")
            row_span, col_span = 1, 1
        box_w = col_w * col_span + gap * (col_span - 1)
        box_h = sum(row_h[row:row + row_span]) + gap * (row_span - 1)
        box_x = margin + col * (col_w + gap)
        box_y = row_y[row]
        label_text = _label_for(panel, index, label_style)
        box = _slot_panel(
            panel, [box_x, box_y, box_w, box_h], fit=panel.fit_override or fit,
            label_position=label_position, label_size_pt=label_size_pt,
            label_text=label_text, caption_text=panel.panel_title,
            label_style=props, gap_mm=gap_mm)
        box.row, box.col, box.row_span, box.col_span = row, col, row_span, col_span
        box.order = index
        boxes.append(box)

    canvas_h_cm = _fit_canvas_height(boxes, margin_mm)
    problems = validate_scene_geometry(boxes, canvas_w_cm, canvas_h_cm)
    if problems:
        raise CompositeError("布局几何校验失败：" + "；".join(problems[:3]))

    score, breakdown = _score_layout(boxes, canvas_w_cm, canvas_h_cm, target, family)
    return LayoutSpec(family, rows, columns, boxes, canvas_w_cm, canvas_h_cm,
                      gap_mm, margin_mm, score, breakdown, reason or _default_reason(family, panels),
                      target)

def _uniform_grid_height(rows: int, columns: int, *, canvas_w: float, avg_ar: float,
                         gap_mm: float, margin_mm: float, label_position: str) -> float:
    gap = _mm(gap_mm)
    margin = _mm(margin_mm)
    panel_w = (canvas_w - 2 * margin - gap * (columns - 1)) / columns
    panel_h = panel_w / max(avg_ar, 0.3) + _label_band_height_cm(label_position)
    return 2 * margin + rows * panel_h + gap * (rows - 1)


def generate_candidates(panels: list[PanelSpec], *, fit: str, gap_mm: float, margin_mm: float,
                        label_position: str, label_size_pt: float, label_style: str,
                        target: str = "readable", width_cm: float | None = None) -> list[LayoutSpec]:
    """从多个布局族采样候选，评分排序；用户指定方案始终可作为候选保留。"""
    n = len(panels)
    canvas_w, canvas_h = _estimate_canvas(panels, target=target, width_cm=width_cm,
                                          gap_mm=gap_mm, margin_mm=margin_mm)
    candidates: list[LayoutSpec] = []
    common = dict(fit=fit, gap_mm=gap_mm, margin_mm=margin_mm, label_position=label_position,
                  label_size_pt=label_size_pt, label_style=label_style)

    avg_ar = sum(panel.aspect for panel in panels) / n

    def grid_height(rows, columns):
        return _uniform_grid_height(rows, columns, canvas_w=canvas_w, avg_ar=avg_ar,
                                    gap_mm=gap_mm, margin_mm=margin_mm, label_position=label_position)

    grid_counts: list[tuple[int, int]] = []
    for rows in range(1, n + 1):
        columns = math.ceil(n / rows)
        if (rows - 1) * columns < n:
            grid_counts.append((rows, columns))
    seen = set()
    for rows, columns in grid_counts:
        if (rows, columns) in seen:
            continue
        seen.add((rows, columns))
        try:
            candidates.append(_grid_boxes(
                panels, rows, columns, canvas_w_cm=canvas_w, canvas_h_cm=grid_height(rows, columns),
                family="grid", target=target, **common))
        except CompositeError:
            continue

    for family, rows, columns in (("single-row", 1, n), ("single-column", n, 1)):
        try:
            candidates.append(_grid_boxes(
                panels, rows, columns, canvas_w_cm=canvas_w, canvas_h_cm=grid_height(rows, columns),
                family=family, target=target, **common))
        except CompositeError:
            continue

    landscape = [p for p in panels if p.direction == "landscape"]
    if landscape and n > 1:
        main = landscape[0]
        rest = [p for p in panels if p.source_id != main.source_id]
        rest_cols = max(1, math.ceil(math.sqrt(len(rest))))
        rest_rows = max(1, math.ceil(len(rest) / rest_cols))
        rows = 1 + rest_rows
        spans = {main.source_id: (1, rest_cols)}
        try:
            candidates.append(_grid_boxes(
                panels, rows, rest_cols, canvas_w_cm=canvas_w,
                canvas_h_cm=canvas_h * 1.15, spans=spans, family="cross-row",
                target=target, reason="最宽图片独占整行，其余图片在下方网格分组，减少横向留白。",
                **common))
        except CompositeError:
            pass

    groups = {"landscape": [p for p in panels if p.direction == "landscape"],
              "square": [p for p in panels if p.direction == "square"],
              "portrait": [p for p in panels if p.direction == "portrait"]}
    groups = {k: v for k, v in groups.items() if v}
    if len(groups) >= 2:
        rows = len(groups)
        columns = max(len(v) for v in groups.values())
        row_ar = [sum(p.aspect for p in group) / len(group) for group in groups.values()]
        band_h = LABEL_BAND_MIN_MM / 10.0
        raw_h = [(canvas_w - 2 * margin_mm / 10) / max(len(group), 1) / max(ar, 0.3) + band_h
                 for group, ar in zip(groups.values(), row_ar)]
        grouped_h = 2 * margin_mm / 10 + sum(raw_h) + gap_mm / 10 * (rows - 1)
        grouped_panels = [p for group in groups.values() for p in group]
        try:
            candidates.append(_grid_boxes(
                panels, rows, columns, canvas_w_cm=canvas_w,
                canvas_h_cm=min(grouped_h, 40.0), family="grouped-rows", target=target,
                row_ar=row_ar, ordered=grouped_panels,
                reason="按横/方/竖分组成行，同类图片面板高度更接近。", **common))
        except CompositeError:
            pass

    best_by_family: dict[str, LayoutSpec] = {}
    for layout in candidates:
        current = best_by_family.get(layout.family)
        if current is None or layout.score > current.score:
            best_by_family[layout.family] = layout
    return sorted(best_by_family.values(), key=lambda item: item.score, reverse=True)


def apply_fixed_grid(panels: list[PanelSpec], *, rows: int | None, columns: int | None,
                     fit: str, gap_mm: float, margin_mm: float, label_position: str,
                     label_size_pt: float, label_style: str, width_cm: float | None,
                     layout_name: str) -> LayoutSpec:
    """用户明确指定行列 / 预设时，生成确定性均匀网格布局。"""
    n = len(panels)
    if layout_name == "single-row":
        rows, columns = 1, n
    elif layout_name == "single-column":
        rows, columns = n, 1
    elif rows is None and columns is None:
        candidates = generate_candidates(
            panels, fit=fit, gap_mm=gap_mm, margin_mm=margin_mm, label_position=label_position,
            label_size_pt=label_size_pt, label_style=label_style, width_cm=width_cm)
        grid = next((candidate for candidate in candidates if candidate.family == "grid"), None)
        if grid is None:
            raise CompositeError("无法排出有效网格；请增大画布宽度或减小间距、边距。")
        return grid
    rows = rows or max(1, math.ceil(n / (columns or 1)))
    columns = columns or max(1, math.ceil(n / rows))
    if rows * columns < n:
        raise CompositeError(f"网格 {rows}×{columns} 放不下 {n} 张图。")
    canvas_w = width_cm or DEFAULT_WIDTH_CM
    avg_ar = sum(p.aspect for p in panels) / n
    canvas_h = _uniform_grid_height(rows, columns, canvas_w=canvas_w, avg_ar=avg_ar,
                                    gap_mm=gap_mm, margin_mm=margin_mm, label_position=label_position)
    family = "single-row" if rows == 1 else "single-column" if columns == 1 else "grid"
    return _grid_boxes(
        panels, rows, columns, canvas_w_cm=canvas_w, canvas_h_cm=canvas_h,
        gap_mm=gap_mm, margin_mm=margin_mm, fit=fit, label_position=label_position,
        label_size_pt=label_size_pt, label_style=label_style, family=family,
        target="readable", reason=f"用户指定 {rows}×{columns} 均匀网格布局。")

# --------------------------------------------------------------------------- #
# 矩阵布局（行组 × 列组；行列标题与方向轴独立成带）
# --------------------------------------------------------------------------- #

def _ordered_keys(panels: list[PanelSpec], key_attr: str, order_attr: str,
                  settings: list[dict] | None = None) -> list[str]:
    keys: dict[str, tuple[int, int]] = {}
    group_key = "行组" if key_attr == "row_key" else "列组"
    for item in settings or []:
        key = str(item.get(group_key, item.get("key", ""))).strip()
        if key:
            order = item.get("顺序", item.get("order"))
            keys.setdefault(key, (int(order) if order not in (None, "") else 1_000_000, key))
    for panel in panels:
        key = getattr(panel, key_attr)
        order = getattr(panel, order_attr)
        keys.setdefault(key, (order if order is not None else 1_000_000, key))
    return [k for k, _ in sorted(keys.items(), key=lambda item: item[1])]


def _matrix_header_font_size(settings: dict) -> float:
    try:
        size = float(settings.get("header_font_size_pt") or 8.0)
    except (TypeError, ValueError, OverflowError) as exc:
        raise CompositeError("行列标题字号必须是正数。") from exc
    if not math.isfinite(size) or size <= 0:
        raise CompositeError("行列标题字号必须是正数。")
    return size


def _matrix_titles(settings, group_field):
    return {(item.get("key") or item.get(group_field)): item.get("显示标题", item.get("title", ""))
            for item in settings}


def build_matrix_layout(panels: list[PanelSpec], *, fit: str, gap_mm: float, margin_mm: float,
                        label_position: str, label_size_pt: float, label_style: str,
                        width_cm: float | None, matrix: MatrixConfig,
                        axes: list[AxisSpec], title: str = "") -> LayoutSpec:
    """按行组 / 列组排布科研矩阵；行列标题与横纵轴分别预留独立槽位。"""
    if not panels:
        raise CompositeError("矩阵没有可绘制的图片。")
    row_keys = [key for key in _ordered_keys(panels, "row_key", "row_order", matrix.rows)
                if any(panel.row_key == key for panel in panels)]
    col_keys = [key for key in _ordered_keys(panels, "column_key", "column_order", matrix.columns)
                if any(panel.column_key == key for panel in panels)]
    if not row_keys or not col_keys:
        raise CompositeError("矩阵模式下每张图片必须填写行组与列组。")
    row_index = {key: i for i, key in enumerate(row_keys)}
    col_index = {key: i for i, key in enumerate(col_keys)}

    gap = _mm(gap_mm)
    margin = _mm(margin_mm)
    canvas_w = width_cm or 18.0
    # 纵向轴带 + 行标题带 占左侧；横向轴带 + 列标题带 占顶部。
    v_axis_band = matrix.vertical_axis_band_cm if any(a.enabled and a.orientation == "vertical" for a in axes) else 0.0
    h_axis_band = matrix.horizontal_axis_band_cm if any(a.enabled and a.orientation == "horizontal" for a in axes) else 0.0
    row_header_band = matrix.row_header_band_cm if matrix.rows else 1.0
    col_header_band = matrix.column_header_band_cm if matrix.columns else 0.6
    header_style = {"font": "Arial", "font_size_pt": matrix.header_font_size_pt}
    for axis_keys, settings, group, dimension in (
        (row_keys, matrix.rows, "行组", "width_cm"),
        (col_keys, matrix.columns, "列组", "height_cm"),
    ):
        titles = _matrix_titles(settings, group)
        extent = max((measure_text(str(titles.get(key, key)), header_style,
                                   default_size_pt=matrix.header_font_size_pt)[dimension]
                      for key in axis_keys), default=0.0) + 2 * _mm(LABEL_PAD_MM)
        if dimension == "width_cm":
            row_header_band = max(row_header_band, extent)
        else:
            col_header_band = max(col_header_band, extent)
    left = margin + v_axis_band + row_header_band
    title_band = 0.0
    if title.strip():
        title_style = {"font": "Arial", "weight": "bold", "font_size_pt": 12.0}
        title_band = measure_text(title, title_style, default_size_pt=12.0)["height_cm"] + 0.4
    top = margin + title_band + h_axis_band + col_header_band
    inner_w = canvas_w - left - margin
    columns = len(col_keys)
    available_w = inner_w - gap * (columns - 1)
    if available_w <= 0:
        raise CompositeError("矩阵列宽为负；请增大画布宽度或减少列数。")

    def configured_size(config, key, group_name, field_name):
        item = next((item for item in config if (item.get("key") or item.get(group_name)) == key), {})
        value = item.get(field_name, "")
        try:
            size = float(value) if value not in (None, "") else 0.0
        except (TypeError, ValueError) as exc:
            raise CompositeError(f"{key} 的 {field_name} 必须是正数。") from exc
        if not math.isfinite(size) or size < 0:
            raise CompositeError(f"{key} 的 {field_name} 必须是有限非负数。")
        return size

    requested_widths = [configured_size(matrix.columns, key, "列组", "列宽_cm") for key in col_keys]
    remaining = available_w - sum(requested_widths)
    unset = requested_widths.count(0.0)
    if remaining < -1e-9 or (unset and remaining <= 0):
        raise CompositeError("设置的列宽超过可用空间，请增大画布宽度或减小列宽。")
    auto_width = remaining / unset if unset else 0.0
    col_widths = [value or auto_width for value in requested_widths]

    # 行高可指定为绝对 cm；留空时按行内图片平均宽高比推导。
    rows = len(row_keys)
    row_ar: list[float] = []
    for rkey in row_keys:
        members = [p for p in panels if p.row_key == rkey]
        row_ar.append(sum(p.aspect for p in members) / len(members))
    raw_h: list[float] = []
    for ar, rkey in zip(row_ar, row_keys):
        members = [p for p in panels if p.row_key == rkey]
        captions = [measure_text(p.panel_title, {"font": "Arial", "font_size_pt": 8.0},
                                 default_size_pt=8.0)["height_cm"] + 2 * _mm(LABEL_PAD_MM)
                    for p in members if p.panel_title.strip()]
        default_h = sum(col_widths) / max(len(col_widths), 1) / max(ar, 0.3)
        configured_h = configured_size(matrix.rows, rkey, "行组", "行高_cm")
        raw_h.append((configured_h if configured_h > 0 else default_h)
                     + _label_band_height_cm(label_position)
                     + max(captions, default=0.0))
    total_raw = sum(raw_h) + gap * (rows - 1)
    canvas_h = top + total_raw + margin
    if canvas_h > 60.0:
        raise CompositeError("矩阵高度超过 60 cm，请减小行高或画布宽度。")
    canvas_h = max(canvas_h, 6.0)

    boxes: list[PanelBox] = []
    row_y: list[float] = []
    y = top
    for r in range(rows):
        row_y.append(y)
        y += raw_h[r] + gap

    props = {"font": "Arial", "weight": "bold", "color": DEFAULT_COLORS["text"]}
    positioned = sorted(panels, key=lambda p: (row_index[p.row_key], col_index[p.column_key]))
    index_by_id = {p.source_id: i for i, p in enumerate(panels)}

    for panel in positioned:
        r, c = row_index[panel.row_key], col_index[panel.column_key]
        box_w = col_widths[c]
        box_h = raw_h[r]
        box_x = left + sum(col_widths[:c]) + gap * c
        box_y = row_y[r]
        label_text = _label_for(panel, index_by_id[panel.source_id], label_style)
        box = _slot_panel(
            panel, [box_x, box_y, box_w, box_h], fit=panel.fit_override or fit,
            label_position=label_position, label_size_pt=label_size_pt,
            label_text=label_text, caption_text=panel.panel_title,
            label_style=props, gap_mm=gap_mm)
        box.row, box.col, box.row_span, box.col_span = r, c, 1, 1
        box.order = index_by_id[panel.source_id]
        boxes.append(box)

    problems = validate_scene_geometry(boxes, canvas_w, canvas_h)
    if problems:
        raise CompositeError("矩阵几何校验失败：" + "；".join(problems[:3]))

    score, breakdown = _score_layout(boxes, canvas_w, canvas_h, "readable", "matrix")
    layout = LayoutSpec("matrix", rows, columns, boxes, canvas_w, canvas_h,
                        gap_mm, margin_mm, score, breakdown,
                        f"按 {rows} 个行组 × {columns} 个列组排布；行列标题与方向轴独立成带。",
                        "readable", matrix=matrix, axes=axes)
    # 记录标题 / 轴带几何，供场景层与渲染器使用。
    layout.matrix_bands = {"left": left, "top": top, "v_axis_band": v_axis_band,
                           "h_axis_band": h_axis_band, "row_header_band": row_header_band,
                           "col_header_band": col_header_band,
                           "row_keys": row_keys, "col_keys": col_keys,
                           "margin": margin, "title_band": title_band}
    return layout

# --------------------------------------------------------------------------- #
# 可编辑场景模型（schema v2）
# --------------------------------------------------------------------------- #

@dataclass
class SceneObject:
    id: str
    type: str  # image / text / line / arrow / rect / ellipse
    bounds: list[float]
    rotation: float = 0.0
    z_order: int = 0
    visible: bool = True
    locked: bool = False
    style: dict = field(default_factory=dict)
    source_id: str = ""
    text: str = ""
    crop: dict | None = None
    fit: str = "fit"

    def to_dict(self) -> dict:
        return asdict(self)


def _matrix_header_objects(layout: LayoutSpec, matrix: MatrixConfig) -> list[SceneObject]:
    """把行 / 列标题作为独立可编辑文本对象写入场景。"""
    objects: list[SceneObject] = []
    bands = getattr(layout, "matrix_bands", {}) or {}
    row_keys = bands.get("row_keys") or []
    col_keys = bands.get("col_keys") or []
    left = bands.get("left", 0.0)
    top = bands.get("top", 0.0)
    row_header_band = bands.get("row_header_band", 1.0)
    col_header_band = bands.get("col_header_band", 0.6)
    gap = _mm(layout.gap_mm)

    row_titles = _matrix_titles(matrix.rows, "行组")
    col_titles = _matrix_titles(matrix.columns, "列组")

    row_boxes = {b.row_key: b for b in layout.boxes if b.row_key}
    for r, rkey in enumerate(row_keys):
        box = row_boxes.get(rkey)
        if box is None:
            continue
        title = row_titles.get(rkey, rkey)
        band_x = bands.get("margin", layout.margin_mm / 10)
        band_rect = [band_x, box.box_y, row_header_band, box.box_h]
        objects.append(SceneObject(
            id=f"obj-row-title-{rkey}", type="text", bounds=band_rect, z_order=120,
            text=str(title), source_id="",
            style={"font": "Arial", "font_size_pt": matrix.header_font_size_pt,
                   "color": DEFAULT_COLORS["text"], "weight": "normal", "align": "center", "auto_bind": True,
                   "role": "row-header"}))
    col_boxes: dict[str, list[PanelBox]] = {}
    for box in layout.boxes:
        col_boxes.setdefault(box.column_key, []).append(box)
    for c, ckey in enumerate(col_keys):
        members = col_boxes.get(ckey, [])
        if not members:
            continue
        title = col_titles.get(ckey, ckey)
        x0 = min(b.box_x for b in members)
        x1 = max(b.box_x + b.box_w for b in members)
        band_rect = [x0, top - bands.get("h_axis_band", 0.0) - col_header_band, x1 - x0, col_header_band]
        objects.append(SceneObject(
            id=f"obj-col-title-{ckey}", type="text", bounds=band_rect, z_order=120,
            text=str(title), source_id="",
            style={"font": "Arial", "font_size_pt": matrix.header_font_size_pt,
                   "color": DEFAULT_COLORS["text"], "weight": "normal", "align": "center", "auto_bind": True,
                   "role": "column-header"}))
    return objects


def _axis_objects(layout: LayoutSpec, axes: list[AxisSpec]) -> list[SceneObject]:
    """把横 / 纵方向轴转换为独立 arrow 场景对象（矢量，不栅格化）。"""
    objects: list[SceneObject] = []
    bands = getattr(layout, "matrix_bands", {}) or {}
    row_keys = bands.get("row_keys") or []
    col_keys = bands.get("col_keys") or []
    left = bands.get("left", 0.0)
    top = bands.get("top", 0.0)
    gap = _mm(layout.gap_mm)
    col_boxes: dict[str, list[PanelBox]] = {}
    row_boxes: dict[str, list[PanelBox]] = {}
    for box in layout.boxes:
        col_boxes.setdefault(box.column_key, []).append(box)
        row_boxes.setdefault(box.row_key, []).append(box)

    for axis in axes:
        if not axis.enabled:
            continue
        scope = axis.scope or (col_keys if axis.orientation == "horizontal" else row_keys)
        if axis.orientation == "horizontal":
            members = [b for key in scope for b in col_boxes.get(key, [])]
            if not members:
                continue
            x0 = min(b.box_x for b in members)
            x1 = max(b.box_x + b.box_w for b in members)
            y = top - bands.get("h_axis_band", 1.2) / 2
            start, end = (x0, y), (x1, y)
            title_rect = [x0, y - bands.get("h_axis_band", 1.2), x1 - x0, bands.get("h_axis_band", 1.2)]
        else:
            members = [b for key in scope for b in row_boxes.get(key, [])]
            if not members:
                continue
            y0 = min(b.box_y for b in members)
            y1 = max(b.box_y + b.box_h for b in members)
            x = left - bands.get("v_axis_band", 1.0) / 2
            start, end = (x, y0), (x, y1)
            title_rect = [x - bands.get("v_axis_band", 1.0), y0, bands.get("v_axis_band", 1.0), y1 - y0]
        objects.append(SceneObject(
            id=f"obj-axis-{axis.axis_id}", type="arrow",
            bounds=[start[0], start[1], end[0] - start[0], end[1] - start[1]],
            z_order=110, source_id="", text=axis.title,
            style={"axis_id": axis.axis_id, "orientation": axis.orientation,
                   "arrow_mode": axis.arrow_mode, "arrow_shape": axis.arrow_shape,
                   "color_mode": axis.color_mode, "color": axis.color,
                   "gradient_end": axis.gradient_end, "line_width_pt": axis.line_width_pt,
                   "arrow_length_mm": axis.arrow_length_mm,
                   "arrow_width_mm": axis.arrow_width_mm,
                   "title_offset_mm": axis.title_offset_mm,
                   "title_rotation": axis.title_rotation,
                   "title_rect": [round(v, 4) for v in title_rect],
                   "auto_bind": True, "role": "direction-axis"}))
    return objects


def build_scene(panels: list[PanelSpec], layout: LayoutSpec, *, title: str,
                label_style: str, label_color: str, label_font_size_pt: float,
                background: str, project_path: Path | None = None) -> dict:
    """版本化工程场景：图片实例、编号文字、标题、轴、画布、样式与源哈希。"""
    objects: list[SceneObject] = []
    for index, panel in enumerate(panels):
        box = next(b for b in layout.boxes if b.source_id == panel.source_id)
        image_obj = SceneObject(
            id=f"obj-{panel.source_id}", type="image",
            bounds=list(box.image_rect), z_order=index, source_id=panel.source_id,
            crop=box.crop, fit=box.fit,
            style={"source_path": panel.path, "sha256": panel.sha256,
                   "width_px": panel.width_px, "height_px": panel.height_px,
                   "panel_rect": box.panel_rect, "content_rect": box.content_rect})
        objects.append(image_obj)
        if box.label_position != "none" and box.label_rect[2] > 0:
            label_obj = SceneObject(
                id=f"obj-{panel.source_id}-label", type="text",
                bounds=list(box.label_rect), z_order=100 + index, text=box.label,
                style={"font": "Arial", "font_size_pt": box.label_font_size_pt or label_font_size_pt,
                       "color": label_color, "weight": "bold", "align": "center",
                       "auto_bind": True, "label_position": box.label_position,
                       "role": "panel-label"})
            objects.append(label_obj)
        if panel.panel_title:
            objects.append(SceneObject(
                id=f"obj-{panel.source_id}-caption", type="text",
                bounds=list(box.caption_rect), z_order=100 + index, text=panel.panel_title,
                style={"font": "Arial", "font_size_pt": 8.0, "color": DEFAULT_COLORS["muted"],
                       "weight": "normal", "align": "center", "auto_bind": True,
                       "role": "panel-caption"}))

    if title.strip():
        bands = getattr(layout, "matrix_bands", {}) or {}
        title_h = bands.get("title_band", 1.0)
        objects.append(SceneObject(
            id="obj-composite-title", type="text",
            bounds=[layout.margin_mm / 10, layout.margin_mm / 10,
                    layout.canvas_w_cm - 2 * layout.margin_mm / 10, title_h],
            z_order=130, text=title,
            style={"font": "Arial", "font_size_pt": 12.0, "color": DEFAULT_COLORS["text"],
                   "weight": "bold", "align": "center", "role": "composite-title"}))
    objects.extend(_matrix_header_objects(layout, layout.matrix))
    objects.extend(_axis_objects(layout, layout.axes))

    scene = {
        "schema_version": SCHEMA_VERSION,
        "kind": "sci-composite",
        "project_path": str(project_path) if project_path else "",
        "canvas": {"width_cm": layout.canvas_w_cm, "height_cm": layout.canvas_h_cm,
                   "background": background, "gap_mm": layout.gap_mm,
                   "margin_mm": layout.margin_mm,
                   "panel_border": False, "canvas_border": False},
        "style": {"label_font": "Arial", "label_style": label_style,
                  "label_color": label_color, "label_font_size_pt": label_font_size_pt,
                  "title": title},
        "matrix": layout.matrix.to_dict(),
        "axes": [a.to_dict() for a in layout.axes],
        "sources": [panel.to_dict() for panel in panels],
        "layout": layout.to_dict(),
        "objects": [obj.to_dict() for obj in objects],
        "next_object_id": len(objects) + 1,
    }
    return scene


def _migrate_v1_to_v1(scene: dict) -> dict:
    """v1 工程读取兼容：补齐 v2 字段，不静默改变旧成果的位置 / 编号。"""
    scene.setdefault("schema_version", 1)
    scene.setdefault("matrix", {"enabled": False, "rows": [], "columns": []})
    scene.setdefault("axes", [])
    scene.setdefault("style", {})
    canvas = scene.setdefault("canvas", {})
    canvas.setdefault("panel_border", False)
    canvas.setdefault("canvas_border", False)
    # v1 场景的对象缺少新字段时补默认，保证渲染器可遍历。
    for obj in scene.get("objects", []):
        obj.setdefault("rotation", 0.0)
        obj.setdefault("visible", True)
        obj.setdefault("locked", False)
        obj.setdefault("style", {})
        obj.setdefault("source_id", "")
        obj.setdefault("text", "")
    return scene

# --------------------------------------------------------------------------- #
# 渲染（PNG/PDF/SVG 共用同一 Matplotlib 场景；文字与箭头保留为矢量对象）
# --------------------------------------------------------------------------- #

def _load_embedded_image(path: Path, crop: dict, fit: str):
    from PIL import Image, ImageOps
    with Image.open(path) as image:
        image.load()
        image = ImageOps.exif_transpose(image)
        if crop and crop.get("crop_w_px"):
            left = int(crop.get("offset_x_px") or 0)
            top = int(crop.get("offset_y_px") or 0)
            right = min(image.width, left + int(crop["crop_w_px"]))
            bottom = min(image.height, top + int(crop["crop_h_px"]))
            image = image.crop((left, top, right, bottom))
        return image.copy()


def _draw_text(ax, obj: dict, warnings_list: list[str]) -> None:
    style = obj.get("style", {})
    x, y, w, h = obj["bounds"]
    text = obj.get("text", "")
    if text == "":
        return
    from matplotlib.font_manager import FontProperties
    families = _resolve_family(style.get("font"))
    size_pt = float(style.get("font_size_pt") or DEFAULT_LABEL_SIZE_PT)
    weight = style.get("weight", "normal")
    color = style.get("color", DEFAULT_COLORS["text"])
    align = style.get("align", "left")
    font = FontProperties(family=families, size=size_pt, weight=weight)
    ha = {"left": "left", "center": "center", "right": "right"}.get(align, "left")
    if align == "center":
        tx = x + w / 2
    elif align == "right":
        tx = x + w
    else:
        tx = x
    # 垂直按标签带居中；真实 baseline 由渲染后端处理。
    ty = y + h / 2
    ax.text(tx, ty, text, fontproperties=font, fontsize=size_pt, color=color,
            fontweight=weight, ha=ha, va="center", zorder=obj["z_order"], clip_on=False)


def _draw_arrow(ax, obj: dict) -> None:
    from matplotlib.patches import Polygon
    style = obj.get("style", {})
    x, y, w, h = obj["bounds"]
    start = (x, y)
    end = (x + w, y + h)
    mode = style.get("arrow_mode", "end")
    color = style.get("color", DEFAULT_COLORS["axis_horizontal"])
    line_width = float(style.get("line_width_pt", DEFAULT_COLORS["axis_line_pt"]))
    head_len = _mm(float(style.get("arrow_length_mm", DEFAULT_COLORS["arrow_length_mm"])))
    head_w = _mm(float(style.get("arrow_width_mm", DEFAULT_COLORS["arrow_width_mm"])))
    length = math.hypot(w, h)
    shape = style.get("arrow_shape", "filled")
    head_len = min(head_len, length / 2 if mode == "both" else length)
    shaft_start, shaft_end = start, end
    if length and head_len > 0 and head_w > 0 and shape != "open":
        inset = head_len * 0.8 / length
        if mode in ("start", "both"):
            shaft_start = (x + w * inset, y + h * inset)
        if mode in ("end", "both"):
            shaft_end = (end[0] - w * inset, end[1] - h * inset)
    end_color = color
    if style.get("color_mode", "single") == "gradient":
        from matplotlib.collections import LineCollection
        from matplotlib.colors import to_rgb
        import numpy as np
        end_color = style.get("gradient_end", DEFAULT_COLORS["arrow"])
        points = np.linspace(np.asarray(shaft_start, dtype=float), np.asarray(shaft_end, dtype=float), 65)
        segments = np.stack((points[:-1], points[1:]), axis=1)
        blend = np.linspace(0.0, 1.0, len(segments))[:, None]
        rgb = np.asarray(to_rgb(color)) * (1 - blend) + np.asarray(to_rgb(end_color)) * blend
        ax.add_collection(LineCollection(segments, colors=rgb, linewidths=line_width, capstyle="projecting", zorder=obj["z_order"]))
    else:
        ax.plot([shaft_start[0], shaft_end[0]], [shaft_start[1], shaft_end[1]], color=color,
                linewidth=line_width, solid_capstyle="butt", zorder=obj["z_order"])

    if length and mode != "none" and head_len > 0 and head_w > 0:
        ux, uy = w / length, h / length
        for side, tip, direction, tip_color in (("start", start, -1, color), ("end", end, 1, end_color)):
            if mode not in (side, "both"):
                continue
            base_x = tip[0] - direction * head_len * ux
            base_y = tip[1] - direction * head_len * uy
            wings = [(base_x - uy * head_w / 2, base_y + ux * head_w / 2), tip,
                     (base_x + uy * head_w / 2, base_y - ux * head_w / 2)]
            if shape == "open":
                xs, ys = zip(*wings)
                ax.plot(xs, ys, color=tip_color, linewidth=line_width, zorder=obj["z_order"] + 0.1)
            else:
                ax.add_patch(Polygon(wings, facecolor=tip_color,
                                     edgecolor=tip_color if shape == "triangle" else "none",
                                     linewidth=line_width, zorder=obj["z_order"] + 0.1))
    title = obj.get("text", "")
    if title:
        title_rect = style.get("title_rect")
        if title_rect:
            tx, ty, tw, th = title_rect
            from matplotlib.font_manager import FontProperties
            font = FontProperties(family=_resolve_family(None), size=8.0)
            rotation = float(style.get("title_rotation", 0.0))
            offset = _mm(float(style.get("title_offset_mm", 0)))
            horizontal = style.get("orientation", "horizontal") == "horizontal"
            ax.text(tx + tw / 2 - (0 if horizontal else offset),
                    ty + th / 2 - (offset if horizontal else 0), title, fontproperties=font, fontsize=8.0,
                    color=color, ha="center", va="center", rotation=rotation,
                    zorder=obj["z_order"] + 1, clip_on=False)


def render_scene(scene: dict, output_dir: Path, *, dpi: int, formats: tuple[str, ...],
                 label_font_size_pt: float) -> tuple[dict, list[str], list[str]]:
    """按场景当前状态渲染 PNG/PDF/SVG；返回尺寸记录、产物路径与警告。"""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle

    canvas = scene["canvas"]
    width_in = canvas["width_cm"] / CM_PER_INCH
    height_in = canvas["height_cm"] / CM_PER_INCH
    warnings_list: list[str] = []

    fig = plt.figure(figsize=(width_in, height_in), dpi=dpi,
                     facecolor=canvas.get("background", DEFAULT_COLORS["background"]))
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(0, canvas["width_cm"])
    ax.set_ylim(canvas["height_cm"], 0)
    ax.set_axis_off()
    ax.set_facecolor(canvas.get("background", DEFAULT_COLORS["background"]))

    outputs: list[str] = []
    try:
        ordered = sorted(scene["objects"], key=lambda o: o.get("z_order", 0))
        for obj in ordered:
            if not obj.get("visible", True):
                continue
            otype = obj["type"]
            if otype == "image":
                source = next(s for s in scene["sources"] if s["source_id"] == obj["source_id"])
                image = _load_embedded_image(Path(source["path"]), obj.get("crop") or {}, obj.get("fit", "fit"))
                ix, iy, iw, ih = obj["bounds"]
                ax.imshow(image, extent=(ix, ix + iw, iy + ih, iy), zorder=obj["z_order"],
                          interpolation="bilinear", aspect="equal")
                if source["dpi"] and source["dpi"][0] > 0:
                    effective_dpi = (iw / CM_PER_INCH) / (source["width_px"] / source["dpi"][0])
                    if effective_dpi > source["dpi"][0]:
                        warnings_list.append(
                            f"{source['rel_name']} 放大后有效 DPI 低于源图，编辑时请注意分辨率。")
            elif otype == "text":
                _draw_text(ax, obj, warnings_list)
            elif otype == "arrow":
                _draw_arrow(ax, obj)
            elif otype in ("rect", "ellipse"):
                rx, ry, rw, rh = obj["bounds"]
                if otype == "rect":
                    patch = Rectangle((rx, ry), rw, rh, fill=False,
                                      edgecolor=obj.get("style", {}).get("color", "#222222"),
                                      linewidth=0.7, zorder=obj["z_order"])
                    ax.add_patch(patch)
            elif otype == "line":
                lx, ly, lw, lh = obj["bounds"]
                ax.plot([lx, lx + lw], [ly, ly + lh],
                        color=obj.get("style", {}).get("color", "#222222"),
                        linewidth=float(obj.get("style", {}).get("line_width_pt", 0.7)),
                        zorder=obj["z_order"])

        if canvas.get("canvas_border"):
            ax.add_patch(Rectangle((0, 0), canvas["width_cm"], canvas["height_cm"],
                                   fill=False, edgecolor="#222222", linewidth=0.7, zorder=0))

        saved: dict[str, Path] = {}
        for extension in formats:
            target = output_dir / f"composite.{extension}"
            if extension == "png":
                fig.savefig(target, dpi=dpi, facecolor=canvas.get("background", DEFAULT_COLORS["background"]))
            elif extension == "pdf":
                fig.savefig(target, facecolor=canvas.get("background", DEFAULT_COLORS["background"]),
                            metadata={"Creator": f"sci-pic composite {VERSION}"})
            elif extension == "svg":
                fig.savefig(target, facecolor=canvas.get("background", DEFAULT_COLORS["background"]))
            else:
                raise CompositeError(f"不支持的输出格式：{extension}")
            saved[extension] = target
            outputs.append(str(target))

        inch_w, inch_h = fig.get_size_inches()
        figure_size = {"width_in": round(float(inch_w), 4), "height_in": round(float(inch_h), 4),
                       "dpi": dpi}
        if "png" in saved:
            try:
                import matplotlib.image as _mpl_image
                array = _mpl_image.imread(saved["png"])
                figure_size["png_pixels"] = [int(array.shape[1]), int(array.shape[0])]
            except Exception:
                pass
        return figure_size, outputs, sorted(set(warnings_list))
    finally:
        plt.close(fig)

# --------------------------------------------------------------------------- #
# 工程保存 / 校验
# --------------------------------------------------------------------------- #

def save_project(scene: dict, project_path: Path) -> Path:
    """原子写入工程 JSON；先写临时文件再替换，保留一个备份。"""
    project_path = Path(project_path)
    project_path.parent.mkdir(parents=True, exist_ok=True)
    if project_path.exists():
        backup = project_path.with_suffix(".json.bak")
        backup.write_bytes(project_path.read_bytes())
    tmp = project_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(scene, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, project_path)
    return project_path


def load_project(project_path: Path) -> dict:
    path = Path(project_path)
    if not path.is_file():
        raise CompositeError(f"工程文件不存在：{path}")
    scene = json.loads(path.read_text(encoding="utf-8"))
    if scene.get("kind") != "sci-composite":
        raise CompositeError("工程文件类型不识别。")
    # v1 工程读取时补齐 v2 字段；不静默改变旧成果的位置 / 编号。
    if int(scene.get("schema_version", 1)) < SCHEMA_VERSION:
        scene = _migrate_v1_to_v1(scene)
    return scene


def verify_sources(scene: dict) -> list[dict]:
    """核对源图存在且哈希未变；返回逐条状态，不静默重绑。"""
    results = []
    for source in scene.get("sources", []):
        path = Path(source["path"])
        if not path.is_file():
            results.append({"source_id": source["source_id"], "status": "missing",
                            "message": f"源文件不存在：{path.name}"})
            continue
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest != source["sha256"]:
            results.append({"source_id": source["source_id"], "status": "changed",
                            "message": "源文件内容已变化，请核对后再继续。"})
        else:
            results.append({"source_id": source["source_id"], "status": "ok",
                            "message": "源文件与工程记录一致。"})
    return results


# --------------------------------------------------------------------------- #
# 矩阵 Excel 工作簿解析（输入层：只转成 PanelSpec + MatrixConfig + AxisSpec）
# --------------------------------------------------------------------------- #

def _cell_text(sheet, row: int, col: int) -> str:
    if not col:
        return ""
    value = sheet.cell(row=row, column=col).value
    return "" if value is None else str(value).strip()


def _parse_bool(value, *, default: bool) -> bool:
    if value is None or str(value).strip() == "":
        return default
    text = str(value).strip().lower()
    if text in ("是", "true", "1", "yes", "y"):
        return True
    if text in ("否", "false", "0", "no", "n"):
        return False
    raise CompositeError(f"布尔值只能是 是/否 或 true/false，收到：{text!r}")


def _parse_bool_cell(value, *, default: bool) -> bool:
    return _parse_bool(value, default=default)


def _header_map(sheet, header_row: int) -> dict[str, int]:
    mapping: dict[str, int] = {}
    for col in range(1, sheet.max_column + 1):
        title = sheet.cell(row=header_row, column=col).value
        if title is not None and str(title).strip():
            mapping[str(title).strip()] = col
    return mapping


def _resolve_image_path(raw: str, workbook_path: Path) -> Path:
    raw = (raw or "").strip()
    if not raw:
        raise CompositeError("图片路径为空。")
    path = Path(raw)
    if not path.is_absolute():
        path = workbook_path.parent / path
    return path.resolve()


def _parse_matrix_panels(records, workbook_path, *, first_row=1):
    panels: list[PanelSpec] = []
    scan_index = 0
    for row, record in enumerate(records, first_row):
        def cell(name):
            value = record.get(name)
            return "" if value is None else str(value).strip()
        enabled = _parse_bool(cell("启用"), default=True)
        path_text = cell("图片路径")
        if not enabled:
            continue
        if not path_text:
            raise CompositeError(f"面板表第 {row} 行：图片路径为空。")
        image_path = _resolve_image_path(path_text, workbook_path)
        if not image_path.is_file():
            raise CompositeError(f"面板表第 {row} 行：图片不存在：{image_path.name}")
        row_key = cell("行组")
        col_key = cell("列组")
        if not row_key or not col_key:
            raise CompositeError(f"面板表第 {row} 行：矩阵模式必须填写行组与列组。")

        def _int_cell(name: str) -> int | None:
            text = cell(name)
            if text == "":
                return None
            try:
                number = float(text)
                if number >= 1 and number.is_integer():
                    return int(number)
            except ValueError:
                pass
            raise CompositeError(f"面板表第 {row} 行 {name} 必须是正整数。")

        order_row = _int_cell("行顺序")
        order_col = _int_cell("列顺序")
        manual_label = cell("编号")
        parent_label = cell("父面板编号")
        fit_override = cell("适配方式")
        panel_title = cell("面板标题")
        note = cell("备注")
        if fit_override and fit_override not in FIT_MODES:
            raise CompositeError(f"面板表第 {row} 行适配方式只能是 fit/fill。")

        meta = _read_image_meta(image_path)
        aspect = meta["width_px"] / meta["height_px"]
        direction = ("landscape" if aspect >= LANDSCAPE_MIN
                     else "portrait" if aspect <= PORTRAIT_MAX else "square")
        panels.append(PanelSpec(
            source_id=f"img-{scan_index + 1:03d}", path=str(image_path),
            rel_name=image_path.name, aspect=aspect, direction=direction,
            sort_key=natural_key(image_path.name), row_key=row_key, column_key=col_key,
            row_order=order_row, column_order=order_col, manual_label=manual_label,
            parent_label=parent_label, panel_title=panel_title, fit_override=fit_override,
            note=note, **meta))
        scan_index += 1

    if not panels:
        raise CompositeError("矩阵配置没有启用的图片行。")
    return panels


def load_matrix_workbook(workbook_path: Path) -> tuple[list[PanelSpec], MatrixConfig, list[AxisSpec], dict]:
    """解析矩阵配置工作簿，返回面板规格、矩阵配置、方向轴与原始配置摘要。

    不在这里排版；几何由布局层完成。错误信息包含工作表 / 行号 / 列名。
    """
    from openpyxl import load_workbook
    workbook_path = Path(workbook_path)
    if not workbook_path.is_file():
        raise CompositeError(f"矩阵工作簿不存在：{workbook_path}")
    book = load_workbook(workbook_path, read_only=True, data_only=True)
    try:
        required = {"面板", "行设置", "列设置"}
        missing = required - set(book.sheetnames)
        if missing:
            raise CompositeError("矩阵工作簿缺少工作表：" + "、".join(sorted(missing)))

        panel_sheet = book["面板"]
        panel_cols = _header_map(panel_sheet, 4)
        required_cols = ["启用", "图片路径", "行组", "列组"]
        absent = [c for c in required_cols if c not in panel_cols]
        if absent:
            raise CompositeError("面板表缺少列：" + "、".join(absent))

        records = ({name: _cell_text(panel_sheet, row, column) for name, column in panel_cols.items()}
                   for row in range(5, panel_sheet.max_row + 1))
        panels = _parse_matrix_panels(records, workbook_path, first_row=5)

        # 行 / 列设置。
        row_cfg = _read_header_settings(book["行设置"], ("行组", "显示标题", "顺序", "行高_cm", "标签带高度_mm", "背景颜色"))
        col_cfg = _read_header_settings(book["列设置"], ("列组", "显示标题", "顺序", "列宽_cm", "背景颜色"))

        axes: list[AxisSpec] = []
        if "方向轴" in book.sheetnames:
            axes = _read_axis_settings(book["方向轴"])

        settings_summary = _read_settings_summary(book["设置"]) if "设置" in book.sheetnames else {}
        matrix = MatrixConfig(
            enabled=True, rows=row_cfg, columns=col_cfg,
            label_position=settings_summary.get("label_position", DEFAULT_LABEL_POSITION),
            label_style=settings_summary.get("label_style", DEFAULT_LABEL_STYLE),
            label_order=settings_summary.get("label_order", "row-major"),
            header_font_size_pt=_matrix_header_font_size(settings_summary))
        return panels, matrix, axes, {"workbook": str(workbook_path.resolve()),
                                      "settings": settings_summary,
                                      "row_config": row_cfg, "col_config": col_cfg}
    finally:
        book.close()


def read_matrix_config(path: Path) -> dict:
    path = Path(path)
    document = json.loads(path.read_text(encoding="utf-8-sig"))
    if (not isinstance(document, dict) or document.get("kind") != "scipic-matrix"
            or document.get("version") != 1):
        raise CompositeError("需要 SCI-Pic 排版配置 JSON（scipic-matrix，版本 1）。")
    for key in ("panels", "rows", "columns", "axes"):
        if not isinstance(document.get(key), list) or any(not isinstance(row, dict) for row in document[key]):
            raise CompositeError(f"排版配置的 {key} 必须为对象列表。")
    if "axes_before_reference" in document:
        original_axes = document["axes_before_reference"]
        if not isinstance(original_axes, list) or any(not isinstance(axis, dict) for axis in original_axes):
            raise CompositeError("排版配置的 axes_before_reference 必须为对象列表。")
    if not isinstance(document.get("settings"), dict):
        raise CompositeError("排版配置的 settings 必须为对象。")
    for panel in document["panels"]:
        if panel.get("图片路径"):
            panel["图片路径"] = str(_resolve_image_path(str(panel["图片路径"]), path))
    return document


def write_matrix_config(path: Path, document: dict, *, source_path: Path | None = None) -> Path:
    path = Path(path)
    panels = [dict(row) for row in document["panels"]]
    for panel in panels:
        if panel.get("图片路径"):
            image = _resolve_image_path(str(panel["图片路径"]), source_path or path)
            panel["图片路径"] = _relative_image_path(image, path)
    payload = {"kind": "scipic-matrix", "version": 1, "panels": panels,
               **{key: document[key] for key in ("rows", "columns", "axes", "settings")}}
    if "axes_before_reference" in document:
        payload["axes_before_reference"] = document["axes_before_reference"]
    encoded = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        temporary.write_text(encoded, encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return path


def load_matrix_source(path: Path) -> tuple[list[PanelSpec], MatrixConfig, list[AxisSpec], dict]:
    path = Path(path)
    if path.suffix.lower() != ".json":
        return load_matrix_workbook(path)
    document = read_matrix_config(path)
    panels = _parse_matrix_panels(document["panels"], path)
    axes = _parse_matrix_axes(document["axes"])
    settings = document["settings"]
    matrix = MatrixConfig(enabled=True, rows=document["rows"], columns=document["columns"],
                          label_position=settings.get("label_position") or DEFAULT_LABEL_POSITION,
                          label_style=settings.get("label_style") or DEFAULT_LABEL_STYLE,
                          label_order=settings.get("label_order") or "row-major",
                          header_font_size_pt=_matrix_header_font_size(settings))
    return panels, matrix, axes, {"config": str(path.resolve()), "settings": settings,
                                  "row_config": matrix.rows, "col_config": matrix.columns}


def _matrix_grid_dims(count: int, rows: int | None, columns: int | None) -> tuple[int, int]:
    """把图片数量分配成行 × 列；未指定时按接近方形的网格估算。"""
    if rows and columns:
        return rows, columns
    if rows:
        columns = max(1, (count + rows - 1) // rows)
        return rows, columns
    if columns:
        rows = max(1, (count + columns - 1) // columns)
        return rows, columns
    if count <= 0:
        return 1, 1
    cols = int(math.ceil(math.sqrt(count)))
    rows = int(math.ceil(count / cols))
    return rows, cols


def write_matrix_document(workbook_path: Path, document: dict) -> Path:
    """Write the shared GUI matrix document without regenerating its grouping."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    workbook_path = Path(workbook_path)
    workbook_path.parent.mkdir(parents=True, exist_ok=True)
    panels = list(document.get("panels") or [])
    if not panels:
        raise CompositeError("矩阵文档没有可保存的面板。")
    wb = Workbook()
    wb.remove(wb.active)
    header_font = Font(bold=True)
    fill = PatternFill("solid", fgColor="FFF2F2F2")
    wrap = Alignment(vertical="center", wrap_text=True)

    def table(name: str, columns: list[str], rows: list[dict]) -> None:
        sheet = wb.create_sheet(name)
        for col, title in enumerate(columns, 1):
            cell = sheet.cell(4, col, title)
            cell.font, cell.fill, cell.alignment = header_font, fill, wrap
        for row, item in enumerate(rows, 5):
            for col, title in enumerate(columns, 1):
                sheet.cell(row, col, item.get(title, "")).alignment = wrap
        for col, title in enumerate(columns, 1):
            sheet.column_dimensions[sheet.cell(4, col).column_letter].width = max(14, min(50, len(title) * 2 + 8))

    normalized = []
    for index, item in enumerate(panels):
        row = dict(item)
        enabled = _parse_bool(row.get("启用"), default=True)
        row["启用"] = "是" if enabled else "否"
        source_text = str(row.get("图片路径") or "").strip()
        if enabled:
            if not source_text:
                raise CompositeError(f"面板第 {index + 1} 行：图片路径为空。")
            source = _resolve_image_path(source_text, workbook_path)
            if not source.is_file():
                raise CompositeError(f"面板第 {index + 1} 行：图片不存在：{source}")
            row["图片路径"] = _relative_image_path(source, workbook_path)
        fit = str(row.get("适配方式") or "").strip()
        if fit and fit not in FIT_MODES:
            raise CompositeError(f"面板第 {index + 1} 行适配方式只能是 fit/fill。")
        row["适配方式"] = fit or "fit"
        normalized.append(row)
    table("面板", ["启用", "图片路径", "行组", "列组", "行顺序", "列顺序", "编号",
                   "父面板编号", "适配方式", "面板标题", "备注"], normalized)

    def headers(items, group_key: str, prefix: str):
        result = []
        for index, item in enumerate(items or []):
            row = dict(item)
            row[group_key] = str(row.get(group_key) or row.get("key") or f"{prefix}{index + 1}")
            row["显示标题"] = str(row.get("显示标题", row.get("title", row[group_key])))
            row["顺序"] = row.get("顺序", row.get("order", index + 1))
            result.append(row)
        return result

    row_items = headers(document.get("rows"), "行组", "行")
    col_items = headers(document.get("columns"), "列组", "列")
    known_rows = {row["行组"] for row in row_items}
    known_cols = {row["列组"] for row in col_items}
    for row in normalized:
        for key, items, known, prefix in (("行组", row_items, known_rows, "行"),
                                           ("列组", col_items, known_cols, "列")):
            value = str(row.get(key) or "").strip()
            if not value:
                raise CompositeError(f"面板 {row.get('图片路径', '')} 缺少{key}。")
            if value not in known:
                items.append({key: value, "显示标题": value, "顺序": len(items) + 1})
                known.add(value)
    table("行设置", ["行组", "显示标题", "顺序", "行高_cm", "标签带高度_mm", "背景颜色"], row_items)
    table("列设置", ["列组", "显示标题", "顺序", "列宽_cm", "背景颜色"], col_items)
    table("方向轴", ["轴ID", "启用", "方向", "标题", "范围起点", "范围终点", "箭头端",
                     "箭头形状", "颜色模式", "颜色", "渐变终点色", "线宽_pt",
                     "箭头长度_mm", "箭头宽度_mm", "标题偏移_mm"], list(document.get("axes") or []))
    settings = wb.create_sheet("设置")
    for col, title in enumerate(("参数", "填写值", "说明"), 1):
        settings.cell(4, col, title).font = header_font
    values = dict(document.get("settings") or {})
    values.setdefault("布局模式", "matrix")
    for row, (key, value) in enumerate(values.items(), 5):
        settings.cell(row, 1, str(key))
        settings.cell(row, 2, value)
    wb.save(workbook_path)
    wb.close()
    return workbook_path


def write_matrix_workbook(panels: list[PanelSpec], workbook_path: Path, *,
                          rows: int | None = None, columns: int | None = None,
                          label_style: str = DEFAULT_LABEL_STYLE,
                          label_position: str = DEFAULT_LABEL_POSITION) -> Path:
    """把目录发现的图片按网格自动预填进矩阵工作簿，行组 / 列组 / 顺序一并写好。

    - 行标签 ``行1…行R``、列标签 ``列1…列C``，可在「行设置」「列设置」改标题；
    - 图片路径写成相对工作簿目录的相对路径，便于随工作簿一起迁移；
    - 不自动推断实验条件或单调关系，分组名只是占位，由用户后续替换。
    """
    import math as _math  # noqa: F401  (math 已在顶部导入，保留本地别名备用)
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    workbook_path = Path(workbook_path)
    workbook_path.parent.mkdir(parents=True, exist_ok=True)
    total = len(panels)
    if total == 0:
        raise CompositeError("没有可写入矩阵工作簿的图片。")
    grid_rows, grid_cols = _matrix_grid_dims(total, rows, columns)

    panel_cols = ["启用", "图片路径", "行组", "列组", "行顺序", "列顺序", "编号",
                  "父面板编号", "适配方式", "面板标题", "备注"]
    row_cols = ["行组", "显示标题", "顺序", "行高_cm", "标签带高度_mm", "背景颜色"]
    col_cols = ["列组", "显示标题", "顺序", "列宽_cm", "背景颜色"]
    axis_cols = ["轴ID", "启用", "方向", "标题", "范围起点", "范围终点", "箭头端",
                 "箭头形状", "颜色模式", "颜色", "渐变终点色", "线宽_pt",
                 "箭头长度_mm", "箭头宽度_mm", "标题偏移_mm"]

    header_fill = PatternFill("solid", fgColor="FFF2F2F2")
    input_fill = PatternFill("solid", fgColor="FFFFF7E6")
    header_font = Font(bold=True)
    wrap = Alignment(vertical="center", wrap_text=True)

    def header(sheet, cols: list[str]) -> None:
        for col, title in enumerate(cols, 1):
            cell = sheet.cell(row=4, column=col, value=title)
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = wrap

    wb = Workbook()
    wb.remove(wb.active)

    guide = wb.create_sheet("使用说明")
    guide_lines = [
        "科研矩阵组图工作簿（由目录图片自动预填）",
        "",
        "1. 图片路径、行组、列组与顺序已按网格自动填写；你只需在「行设置」「列设置」把占位标题改成实际分组。",
        "2. 行组 / 列组占位为 行1…行R、列1…列C；程序不自动推断实验条件，分组名由你确认。",
        "3. 图片路径为相对本工作簿目录的相对路径；移动工作簿时请连同图片目录一起迁移。",
        "4. 「方向轴」表默认生成顶部横轴与左侧纵轴；可改标题、范围、颜色，或将「启用」改为「否」。",
        "5. 表头固定在第 4 行，第 5 行起为数据；不要删改表头名称。",
    ]
    for r, line in enumerate(guide_lines, 1):
        guide.cell(row=r, column=1, value=line)
    guide.column_dimensions["A"].width = 100

    panel = wb.create_sheet("面板")
    header(panel, panel_cols)
    for index, spec in enumerate(panels):
        row = index + 5
        r_group = f"行{index // grid_cols + 1}"
        c_group = f"列{index % grid_cols + 1}"
        rel = _relative_image_path(Path(spec.path), workbook_path)
        values = ["是", rel, r_group, c_group,
                  index // grid_cols + 1, index % grid_cols + 1, "", "", "fit", "", ""]
        for col, value in enumerate(values, 1):
            cell = panel.cell(row=row, column=col, value=value)
            cell.fill = input_fill
            cell.alignment = wrap

    rows_sheet = wb.create_sheet("行设置")
    header(rows_sheet, row_cols)
    for r in range(1, grid_rows + 1):
        rows_sheet.cell(row=r + 4, column=1, value=f"行{r}")
        rows_sheet.cell(row=r + 4, column=2, value=f"行{r}")
        rows_sheet.cell(row=r + 4, column=3, value=r)

    cols_sheet = wb.create_sheet("列设置")
    header(cols_sheet, col_cols)
    for c in range(1, grid_cols + 1):
        cols_sheet.cell(row=c + 4, column=1, value=f"列{c}")
        cols_sheet.cell(row=c + 4, column=2, value=f"列{c}")
        cols_sheet.cell(row=c + 4, column=3, value=c)

    axis = wb.create_sheet("方向轴")
    header(axis, axis_cols)
    axis_rows = [
        ["axis-h", "是", "horizontal", "", "", "", "end", "filled", "gradient",
         "#4BA3C7", "#E78A8A", str(DEFAULT_COLORS["axis_line_pt"]), "4.0", "2.5", "1.0"],
        ["axis-v", "是", "vertical", "", "", "", "end", "filled", "gradient",
         "#6C8EBF", "#E78A8A", str(DEFAULT_COLORS["axis_line_pt"]), "4.0", "2.5", "1.0"],
    ]
    for r, values in enumerate(axis_rows, 5):
        for c, value in enumerate(values, 1):
            axis.cell(row=r, column=c, value=value)

    settings = wb.create_sheet("设置")
    settings.cell(row=4, column=1, value="参数").font = header_font
    settings.cell(row=4, column=2, value="填写值").font = header_font
    settings.cell(row=4, column=3, value="说明").font = header_font
    setting_rows = [
        ("布局模式", "matrix", "recommended/grid/matrix/custom"),
        ("label_position", label_position, "bottom/outside-top/inside-top-left/none"),
        ("label_style", label_style, "(a)/a/A/(a-1)层级"),
        ("label_order", "row-major", "row-major/column-major/grouped/manual"),
        ("show_row_titles", "yes", "yes/no"),
        ("show_column_titles", "yes", "yes/no"),
        ("horizontal_axis", "yes", "yes/no"),
        ("vertical_axis", "yes", "yes/no"),
    ]
    for r, (key, default, note) in enumerate(setting_rows, 5):
        settings.cell(row=r, column=1, value=key)
        settings.cell(row=r, column=2, value=default).fill = input_fill
        settings.cell(row=r, column=3, value=note).alignment = wrap
    settings.column_dimensions["A"].width = 18
    settings.column_dimensions["B"].width = 16
    settings.column_dimensions["C"].width = 60

    wb.save(workbook_path)
    return workbook_path


def _relative_image_path(image: Path, workbook_path: Path) -> str:
    """返回图片相对工作簿目录的路径；跨盘无法相对时退回绝对路径。"""
    try:
        rel = image.resolve().relative_to(workbook_path.parent.resolve())
        return rel.as_posix()
    except ValueError:
        return str(image.resolve())


def _read_header_settings(sheet, columns: tuple[str, ...]) -> list[dict]:
    header = _header_map(sheet, 4)
    out: list[dict] = []
    for row in range(5, sheet.max_row + 1):
        key_col = header.get(columns[0])
        if not key_col:
            continue
        key = _cell_text(sheet, row, key_col)
        if not key:
            continue
        record: dict = {"key": key}
        for name in columns[1:]:
            c = header.get(name)
            record[name] = _cell_text(sheet, row, c) if c else ""
        out.append(record)
    return out


def _read_axis_settings(sheet) -> list[AxisSpec]:
    header = _header_map(sheet, 4)
    records = ({name: _cell_text(sheet, row, column) for name, column in header.items()}
               for row in range(5, sheet.max_row + 1))
    return _parse_matrix_axes(records, first_row=5)


def _parse_matrix_axes(records, *, first_row=1):
    axes: list[AxisSpec] = []
    for row, record in enumerate(records, first_row):
        def cell(name):
            value = record.get(name)
            return "" if value is None else str(value).strip()
        id_text = cell("轴ID")
        if not id_text:
            continue
        enabled = _parse_bool(cell("启用"), default=False)
        orientation = cell("方向") or "horizontal"
        title = cell("标题")
        scope_text = cell("范围起点")
        scope_end = cell("范围终点")
        scope = [s for s in (scope_text, scope_end) if s]
        arrow_mode = cell("箭头端") or "end"
        arrow_shape = cell("箭头形状") or "filled"
        color_mode = cell("颜色模式") or "single"
        color = cell("颜色")
        gradient_end = cell("渐变终点色")
        line_width = cell("线宽_pt") or str(DEFAULT_COLORS["axis_line_pt"])
        arrow_len = cell("箭头长度_mm") or str(DEFAULT_COLORS["arrow_length_mm"])
        arrow_w = cell("箭头宽度_mm") or str(DEFAULT_COLORS["arrow_width_mm"])
        title_offset = cell("标题偏移_mm") or "1.0"

        if orientation not in ("horizontal", "vertical"):
            raise CompositeError(f"方向轴第 {row} 行方向只能是 horizontal/vertical。")
        if arrow_mode not in ARROW_MODES:
            raise CompositeError(f"方向轴第 {row} 行箭头端只能是 none/start/end/both。")
        if arrow_shape not in ARROW_SHAPES:
            raise CompositeError(f"方向轴第 {row} 行箭头形状只能是 open/filled/triangle。")
        if color_mode not in COLOR_MODES:
            raise CompositeError(f"方向轴第 {row} 行颜色模式只能是 single/gradient/custom。")
        if color:
            _validate_color(color, field=f"方向轴第 {row} 行颜色")
        if gradient_end:
            _validate_color(gradient_end, field=f"方向轴第 {row} 行渐变终点色")
        axes.append(AxisSpec(
            axis_id=id_text, enabled=enabled, orientation=orientation, title=title, scope=scope,
            arrow_mode=arrow_mode, arrow_shape=arrow_shape, color_mode=color_mode,
            color=color or (DEFAULT_COLORS["axis_horizontal"] if orientation == "horizontal" else DEFAULT_COLORS["axis_vertical"]),
            gradient_end=gradient_end or DEFAULT_COLORS["arrow"],
            line_width_pt=float(line_width), arrow_length_mm=float(arrow_len),
            arrow_width_mm=float(arrow_w), title_offset_mm=float(title_offset)))
    return axes


_SETTING_KEY_ALIASES = {
    "编号位置": "label_position",
    "编号样式": "label_style",
    "编号顺序": "label_order",
    "适配方式": "fit",
    "画布宽_cm": "width_cm",
    "间距_mm": "gap_mm",
    "边距_mm": "margin_mm",
    "分辨率_dpi": "dpi",
}


def _read_settings_summary(sheet) -> dict:
    summary: dict = {}
    for row in range(5, sheet.max_row + 1):
        key = sheet.cell(row=row, column=1).value
        value = sheet.cell(row=row, column=2).value
        if key is None:
            continue
        key_text = str(key).strip()
        value_text = "" if value is None else str(value).strip()
        canonical = _SETTING_KEY_ALIASES.get(key_text, key_text)
        old = summary.get(canonical)
        if canonical not in summary or (old in (None, "") and value_text):
            summary[canonical] = value_text
        if key_text != canonical:
            summary[key_text] = value_text
    return summary

# --------------------------------------------------------------------------- #
# CLI 编排
# --------------------------------------------------------------------------- #

def _parse_formats(text: str | None) -> tuple[str, ...]:
    if not text:
        return ("png", "pdf", "svg")
    items = [item.strip().lower() for item in re.split(r"[;；,，]", text) if item.strip()]
    for item in items:
        if item not in ("png", "pdf", "svg"):
            raise CompositeError(f"不支持的输出格式：{item}")
    return tuple(items)


def _validate_label_style(style: str) -> str:
    if style not in LABEL_STYLES:
        raise CompositeError("label-style 只能是 (a)、a、A。")
    return style


def run_composite(*, data_dir: Path | None = None, project_path: Path | None = None,
                  workbook_path: Path | None = None, out_dir: Path | None = None,
                  layout: str = "recommended", rows: int | None = None,
                  columns: int | None = None, width_cm: float | None = None,
                  gap_mm: float = DEFAULT_GAP_MM, margin_mm: float = DEFAULT_MARGIN_MM,
                  fit: str = DEFAULT_FIT, dpi: int = DEFAULT_DPI,
                  label_position: str = DEFAULT_LABEL_POSITION,
                  label_size_pt: float | None = DEFAULT_LABEL_SIZE_PT,
                  label_style: str = DEFAULT_LABEL_STYLE, sort: str = "name",
                  title: str = "", target: str = "readable", recursive: bool = False,
                  formats: tuple[str, ...] = ("png", "pdf", "svg"),
                  manual_order: list[str] | None = None, check_only: bool = False,
                  layout_spec: dict | None = None,
                  auto_workbook_path: Path | None = None) -> dict:
    """一次完整组图运行；返回运行报告。CLI 与 GUI 服务层共用。"""
    config = None
    if project_path is None and workbook_path and Path(workbook_path).suffix.lower() == ".json":
        config = load_matrix_source(workbook_path)
        settings = config[3]["settings"]

        def option(name, current, cast, *, optional=False):
            if name not in settings:
                return current
            value = settings[name]
            if value in (None, ""):
                return None if optional else current
            try:
                return cast(value)
            except (ValueError, TypeError, OverflowError) as exc:
                raise CompositeError(f"排版配置参数 {name} 无效。") from exc

        fit = option("fit", fit, str)
        label_position = option("label_position", label_position, str)
        label_style = option("label_style", label_style, str)
        dpi = option("dpi", dpi, int)
        gap_mm = option("gap_mm", gap_mm, float)
        margin_mm = option("margin_mm", margin_mm, float)
        width_cm = option("width_cm", width_cm, float, optional=True)
        label_size_pt = option("label_size_pt", label_size_pt, float, optional=True)
        title = str(settings.get("title", title) or "")
        saved_formats = settings.get("formats")
        if isinstance(saved_formats, list):
            saved_formats = ",".join(map(str, saved_formats))
        if saved_formats:
            formats = _parse_formats(str(saved_formats))
            if not formats:
                raise CompositeError("排版配置至少需要一种输出格式。")
    if fit not in FIT_MODES:
        raise CompositeError("fit 只能是 fit 或 fill。")
    if label_position not in LABEL_POSITIONS:
        raise CompositeError("label-position 只能是 bottom/outside-top/inside-top-left/none。")
    if sort not in SORT_MODES:
        raise CompositeError("sort 只能是 name、mtime、manual。")
    if target not in SCORE_WEIGHTS:
        raise CompositeError("推荐目标只能是 compact、uniform、readable。")
    label_style = _validate_label_style(label_style)
    if dpi < 72 or dpi > 1200:
        raise CompositeError("DPI 须在 72～1200 之间。")
    if gap_mm < 0 or margin_mm < 0:
        raise CompositeError("间距和边距不能为负。")
    if workbook_path and data_dir:
        raise CompositeError("--workbook 与 --data 互斥，不能同时提供两个图片来源。")

    panels: list[PanelSpec]
    scene: dict
    candidates: list[LayoutSpec]
    selected: LayoutSpec
    matrix = MatrixConfig()
    axes: list[AxisSpec] = []
    workbook_summary: dict = {}

    if project_path is not None:
        scene = load_project(project_path)
        source_check = verify_sources(scene)
        if any(item["status"] != "ok" for item in source_check):
            bad = [item["message"] for item in source_check if item["status"] != "ok"]
            raise CompositeError("；".join(bad))
        panels = [PanelSpec(**item) for item in scene["sources"]]
        selected = _layout_from_dict(scene["layout"])
        candidates = [selected]
    elif workbook_path is not None:
        panels, matrix, axes, workbook_summary = config or load_matrix_source(Path(workbook_path))
        if sort == "mtime":
            panels.sort(key=lambda p: (p.sort_key, p.path))
        selected = build_matrix_layout(
            panels, fit=fit, gap_mm=gap_mm, margin_mm=margin_mm,
            label_position=label_position, label_size_pt=label_size_pt,
            label_style=label_style, width_cm=width_cm, matrix=matrix, axes=axes)
        candidates = [selected]
        scene = build_scene(panels, selected, title=title, label_style=label_style,
                            label_color=DEFAULT_COLORS["text"], label_font_size_pt=label_size_pt,
                            background=DEFAULT_COLORS["background"], project_path=None)
    else:
        if data_dir is None:
            raise CompositeError("必须提供 --data 目录、--project 工程或 --workbook 矩阵工作簿。")
        data_dir = Path(data_dir)
        panels = discover_images(data_dir, recursive=recursive, manual_order=manual_order,
                                 excluded_dirs=((out_dir or ROOT / "out").resolve(),))
        if sort == "mtime":
            panels.sort(key=lambda p: (p.sort_key, p.path))
        elif sort == "manual" and manual_order is None:
            raise CompositeError("sort=manual 时必须通过 layout.json 或参数给出文件顺序。")

        if layout_spec:
            selected = _layout_from_dict(layout_spec)
            candidates = [selected]
        elif layout in ("recommended", "grid", "single-row", "single-column", "custom", "matrix"):
            if layout == "recommended":
                candidates = generate_candidates(
                    panels, fit=fit, gap_mm=gap_mm, margin_mm=margin_mm,
                    label_position=label_position, label_size_pt=label_size_pt,
                    label_style=label_style, target=target, width_cm=width_cm)
                selected = candidates[0]
            elif layout == "matrix":
                # 目录来源走矩阵模式：按网格自动预填工作簿（行组/列组/顺序），无需逐张录入路径。
                wb_target = Path(auto_workbook_path) if auto_workbook_path else (
                    out_dir / "matrix_auto.xlsx" if out_dir else ROOT / "out" / "matrix_auto.xlsx")
                write_matrix_workbook(panels, wb_target, rows=rows, columns=columns,
                                      label_style=label_style, label_position=label_position)
                panels, matrix, axes, workbook_summary = load_matrix_workbook(wb_target)
                selected = build_matrix_layout(
                    panels, fit=fit, gap_mm=gap_mm, margin_mm=margin_mm,
                    label_position=label_position, label_size_pt=label_size_pt,
                    label_style=label_style, width_cm=width_cm, matrix=matrix, axes=axes)
                candidates = [selected]
            else:
                preset = "grid" if layout == "custom" else layout
                selected = apply_fixed_grid(
                    panels, rows=rows, columns=columns, fit=fit, gap_mm=gap_mm,
                    margin_mm=margin_mm, label_position=label_position,
                    label_size_pt=label_size_pt, label_style=label_style,
                    width_cm=width_cm, layout_name=preset)
                candidates = [selected]
        else:
            raise CompositeError("layout 只能是 recommended/grid/single-row/single-column/matrix/custom。")

        scene = build_scene(panels, selected, title=title, label_style=label_style,
                            label_color=DEFAULT_COLORS["text"], label_font_size_pt=label_size_pt,
                            background=DEFAULT_COLORS["background"], project_path=project_path)

    if check_only:
        return {"status": "checked", "panel_count": len(panels),
                "candidate_count": len(candidates), "selected": selected.family,
                "panels": [p.to_dict() for p in panels]}

    out_dir = Path(out_dir) if out_dir else ROOT / "out"
    run_dir = out_dir / (datetime.now().strftime("%Y%m%d_%H%M%S_%f") + "_" + uuid4().hex[:6])
    run_dir.mkdir(parents=True, exist_ok=False)

    manifest = {
        "version": SCHEMA_VERSION, "data_dir": str(data_dir.resolve()) if data_dir else "",
        "workbook": workbook_summary.get("workbook", ""),
        "matrix_config": workbook_summary.get("config", ""),
        "panel_count": len(panels), "sort": sort, "recursive": recursive,
        "panels": [p.to_dict() for p in panels],
    }
    (run_dir / "input_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    layout_payload = {
        "selected": selected.to_dict(),
        "candidates": [c.to_dict() for c in candidates],
        "target": target, "fit": fit, "label_position": label_position,
        "label_style": label_style, "label_size_pt": label_size_pt,
    }
    (run_dir / "layout.json").write_text(
        json.dumps(layout_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    project_file = run_dir / "composite_project.json"
    save_project(scene, project_file)

    resolved = {
        "schema_version": SCHEMA_VERSION, "project": "sci-pic-composite",
        "values": {
            "fit": {"value": fit, "unit": "enum", "source": "cli"},
            "gap_mm": {"value": gap_mm, "unit": "mm", "source": "cli"},
            "margin_mm": {"value": margin_mm, "unit": "mm", "source": "cli"},
            "width_cm": {"value": selected.canvas_w_cm, "unit": "cm", "source": "layout"},
            "height_cm": {"value": selected.canvas_h_cm, "unit": "cm", "source": "layout"},
            "dpi": {"value": dpi, "unit": "dpi", "source": "cli"},
            "label_position": {"value": label_position, "unit": "enum", "source": "cli"},
            "label_font_size_pt": {"value": "auto" if label_size_pt is None else label_size_pt,
                                   "unit": "pt", "source": "cli"},
            "label_style": {"value": label_style, "unit": "enum", "source": "cli"},
            "output_formats": {"value": list(formats), "unit": "format-list", "source": "cli"},
        },
    }
    (run_dir / "resolved_config.json").write_text(
        json.dumps(resolved, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 几何报告：图片 / 编号 / 标题相交校验结果与槽位测量值。
    geometry_problems = validate_scene_geometry(selected.boxes, selected.canvas_w_cm, selected.canvas_h_cm)
    geometry_report = {
        "canvas_cm": [selected.canvas_w_cm, selected.canvas_h_cm],
        "panel_count": len(selected.boxes),
        "problems": geometry_problems,
        "panels": [{
            "source_id": b.source_id, "label": b.label,
            "panel_rect": b.panel_rect, "content_rect": b.content_rect,
            "image_rect": b.image_rect, "label_band_rect": b.label_band_rect,
            "label_rect": b.label_rect, "label_font_size_pt": b.label_font_size_pt,
            "warnings": b.warnings, "overflow": b.overflow,
        } for b in selected.boxes],
    }
    (run_dir / "geometry_report.json").write_text(
        json.dumps(geometry_report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    geometry_problems.extend(validate_scene_objects(scene))
    geometry_report["problems"] = geometry_problems
    (run_dir / "geometry_report.json").write_text(
        json.dumps(geometry_report, ensure_ascii=False, indent=2), encoding="utf-8")
    if geometry_problems:
        raise CompositeError("场景几何校验失败：" + "；".join(geometry_problems[:3]))
    figure_size, outputs, render_warnings = render_scene(
        scene, run_dir, dpi=dpi, formats=formats, label_font_size_pt=label_size_pt)

    with (run_dir / "panels.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["顺序", "文件名", "宽_px", "高_px", "宽高比", "方向", "格式", "SHA256"])
        for index, panel in enumerate(panels, 1):
            writer.writerow([index, panel.rel_name, panel.width_px, panel.height_px,
                             round(panel.aspect, 4), panel.direction, panel.format, panel.sha256])

    report = {
        "version": VERSION, "schema_version": SCHEMA_VERSION, "status": "completed",
        "run_dir": str(run_dir.resolve()), "panel_count": len(panels),
        "selected_layout": selected.family, "candidate_count": len(candidates),
        "figure_size": figure_size, "outputs": [Path(item).name for item in outputs],
        "render_warnings": render_warnings,
        "script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "project_file": project_file.name,
        "verification": "图片区与自动编号 / 标题不相交；面板槽位互不相交；对象不越出画布；fit 不裁切，fill 裁切参数记录在 layout.json。",
        "geometry_problems": geometry_problems,
        "limitations": ["不分析科研内容或自动分组；不生成误差棒或统计推断。",
                        "原始图片内部像素不承诺矢量化，可替换/裁剪/缩放/移动/旋转。",
                        "PDF/SVG/EPS/GIF 矢量或动画输入本阶段不支持；未验证其他机器字体环境。"],
        "dependencies": {"matplotlib": _pkg_version("matplotlib"), "PIL": _pkg_version("PIL"),
                          "numpy": _pkg_version("numpy")},
    }
    (run_dir / "run_info.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if workbook_summary.get("workbook"):
        snapshot = run_dir / "input_snapshot.xlsx"
        snapshot.write_bytes(Path(workbook_summary["workbook"]).read_bytes())

    return {"status": "completed", "run_dir": str(run_dir), "outputs": outputs,
            "report": report, "scene": scene}


def _pkg_version(name: str) -> str:
    try:
        module = __import__(name)
        return getattr(module, "__version__", "unknown")
    except ImportError:
        return "not-installed"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="SCI 多面板图片组图：读取 data/ 位图或矩阵工作簿，推荐布局并导出 PNG/PDF/SVG。")
    parser.add_argument("--data", type=Path, help="输入图片目录；默认 sci-pic/data/")
    parser.add_argument("--project", type=Path, help="已保存的 composite_project.json；从工程重新导出，不重扫目录。")
    parser.add_argument("--workbook", type=Path, help="矩阵配置 .xlsx；与 --data 互斥。")
    parser.add_argument("--auto-workbook", type=Path,
                        help="目录来源选 matrix 布局时，自动把图片预填到该矩阵工作簿；默认写到 out/matrix_auto.xlsx。")
    parser.add_argument("--out", type=Path, default=ROOT / "out", help="输出根目录；每次新建独立运行子目录。")
    parser.add_argument("--layout", choices=sorted(LAYOUT_PRESETS), default="recommended")
    parser.add_argument("--rows", type=int, help="指定网格行数；与 --columns 配合。")
    parser.add_argument("--columns", type=int, help="指定网格列数；与 --rows 配合。")
    parser.add_argument("--width-cm", type=float, help="目标画布宽度 cm；高度由布局估算。")
    parser.add_argument("--gap-mm", type=float, default=DEFAULT_GAP_MM, help="面板间距 mm，默认 2。")
    parser.add_argument("--margin-mm", type=float, default=DEFAULT_MARGIN_MM, help="外边距 mm，默认 3。")
    parser.add_argument("--fit", choices=sorted(FIT_MODES), default=DEFAULT_FIT)
    parser.add_argument("--dpi", type=int, default=DEFAULT_DPI, help="PNG 分辨率 dpi，默认 600。")
    parser.add_argument("--label-position", choices=sorted(LABEL_POSITIONS), default=DEFAULT_LABEL_POSITION)
    parser.add_argument("--label-size", type=float, default=DEFAULT_LABEL_SIZE_PT, help="编号字号 pt，默认 8；传 auto 随面板缩放。")
    parser.add_argument("--label-style", choices=sorted(LABEL_STYLES), default=DEFAULT_LABEL_STYLE)
    parser.add_argument("--sort", choices=sorted(SORT_MODES), default="name")
    parser.add_argument("--target", choices=sorted(SCORE_WEIGHTS), default="readable")
    parser.add_argument("--title", default="", help="整图标题；默认留空，由论文图注编写。")
    parser.add_argument("--recursive", action="store_true", help="递归扫描子目录；默认只扫描第一层。")
    parser.add_argument("--formats", default="png;pdf;svg", help="分号分隔 png/pdf/svg。")
    parser.add_argument("--check", action="store_true", help="只读检查输入与依赖，不生成结果。")
    args = parser.parse_args(argv)

    try:
        formats = _parse_formats(args.formats)
        label_size = None if str(args.label_size).lower() == "auto" else args.label_size
        data_dir = None
        if args.data is not None:
            data_dir = args.data
        elif args.workbook is None and args.project is None:
            data_dir = ROOT / "data"
        result = run_composite(
            data_dir=data_dir, project_path=args.project, workbook_path=args.workbook,
            out_dir=args.out, layout=args.layout, rows=args.rows, columns=args.columns,
            width_cm=args.width_cm, gap_mm=args.gap_mm, margin_mm=args.margin_mm,
            fit=args.fit, dpi=args.dpi, label_position=args.label_position,
            label_size_pt=label_size, label_style=args.label_style, sort=args.sort,
            title=args.title, target=args.target, recursive=args.recursive,
            formats=formats, check_only=args.check,
            auto_workbook_path=args.auto_workbook)
        if args.check:
            print(f"检查通过：{result['panel_count']} 张图，候选布局 {result['candidate_count']} 种，"
                  f"推荐 {result['selected']}。未生成结果，未改写输入。")
            return 0
        print(f"已生成组图：{result['run_dir']}")
        for item in result["outputs"]:
            print(" -", Path(item).name)
        warnings_list = result["report"].get("render_warnings") or []
        if warnings_list:
            print("存在提示，详见 run_info.json：")
            for item in warnings_list:
                print(" *", item)
        return 0
    except CompositeError as exc:
        print(f"[错误] {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"[错误] {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

