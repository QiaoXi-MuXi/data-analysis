# -*- coding: utf-8 -*-
"""Raman adapter for the shared plot_style engine.

Additive only: with no Excel/CLI style setting, renderers keep their legacy
constants.  When a style is configured, this helper publishes one resolved
FigureStyle to all Raman renderers.
"""
from __future__ import annotations

import json
import os
import re
import sys
import warnings
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

try:
    from openpyxl import load_workbook
except ImportError:  # pragma: no cover
    load_workbook = None

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from plot_style import (  # noqa: E402
    STYLE_FIELDS, STYLE_SCHEMA_VERSION, FigureStyle, StyleInputError,
    normalize_header, resolve_style, style_context,
)

GLOBAL_SHEET = "样式设置"
ROW_SHEET = "样式行设置"
GLOBAL_HEADER = ("参数", "值", "单位", "说明")
ROW_HEADER = ("行标识", "参数", "值", "单位", "说明")

# Measured Raman legacy canvas.  A styled run inherits these project defaults;
# ResolvedState.value() separately gates renderer literals on an explicit user
# setting, so adding an Excel sheet never silently changes an unrelated figure.
PROJECT_DEFAULTS: Dict[str, Any] = {
    "style_preset": "paper",
    "font": None,
    "figure_title_font_size_pt": 14.0,
    "axis_title_font_size_pt": 13.0,
    "tick_font_size_pt": 13.0,
    "legend_font_size_pt": 13.0,
    "value_label_font_size_pt": 13.0,
    "peak_label_font_size_pt": 10.0,
    "min_peak_label_font_size_pt": 8.0,
    "line_width_pt": 1.15,
    "axis_line_width_pt": 1.08,
    "legend_location": "auto",
    "legend_text_color": "#000000",
    "series_colors": None,
    "palette": None,
    "background_color": "#FFFFFF",
    "grid_enabled": False,
    "grid_color": "#D9D9D9",
    "dpi": 200,
    "output_formats": None,
}

# P3.1 call matrix: every Raman renderer literal maps to one shared style field.
# Legacy constants remain only as no-config fallbacks; the peak-label floor is
# the single shared field ``min_peak_label_font_size_pt`` (schema 6-24 pt,
# project default 8 pt). No renderer keeps a separate hidden 5/6/7.2/7.5 pt
# lower bound.
STYLE_CALL_MATRIX = {
    "render": {
        "tick_font_size_pt": "tick label size, legacy FS",
        "axis_title_font_size_pt": "axis title size, legacy FS",
        "peak_label_font_size_pt": "peak label size, legacy FS",
        "min_peak_label_font_size_pt": "peak label floor, shared field only",
        "line_width_pt": "curve width, legacy LW_CURVE",
        "axis_line_width_pt": "frame width, legacy LW_FRAME",
        "legend_font_size_pt": "legend size, legacy FS",
        "legend_location": "legend placement, legacy upper right",
        "legend_text_color": "legend text color, legacy BLACK",
        "series_colors": "curve/label/leader colors, legacy SINGLE_COLOR",
        "grid_enabled": "grid on/off, legacy off",
        "dpi": "render DPI, legacy DPI",
    },
    "render_stack": {
        "tick_font_size_pt": "tick label size, legacy FS",
        "axis_title_font_size_pt": "axis title size, legacy FS",
        "peak_label_font_size_pt": "peak label size, band-scaled from shared field",
        "min_peak_label_font_size_pt": "peak label floor, shared field only",
        "legend_font_size_pt": "legend size, legacy FS",
        "legend_location": "legend placement, legacy upper right/upper left",
        "legend_text_color": "legend text color, legacy BLACK",
        "series_colors": "curve/label/leader/legend-marker colors, legacy STACK_COLORS",
        "dpi": "render DPI, legacy DPI",
    },
    "render_montage": {
        "tick_font_size_pt": "tick label size, legacy FS",
        "axis_title_font_size_pt": "axis title size, legacy FS",
        "peak_label_font_size_pt": "peak label size, band-scaled from shared field",
        "min_peak_label_font_size_pt": "peak label floor, shared field only",
        "legend_font_size_pt": "legend size, legacy FS",
        "legend_text_color": "legend text color, legacy BLACK",
        "series_colors": "curve/label/leader/legend-marker colors, legacy MONTAGE_COLORS",
        "dpi": "render DPI, legacy DPI",
    },
    "batch_display_plots": {
        "figure_title_font_size_pt": "panel title size, legacy FS+1/FS+2",
        "axis_title_font_size_pt": "axis title size, legacy FS",
        "tick_font_size_pt": "tick label size, legacy FS",
        "value_label_font_size_pt": "value annotation size, shared field",
        "legend_font_size_pt": "legend size, shared field",
        "series_colors": "curve/legend-marker colors, legacy MONTAGE_COLORS",
        "dpi": "render DPI, legacy DPI",
    },
    "compare_report": {
        "figure_title_font_size_pt": "panel title size, shared field",
        "tick_font_size_pt": "tick label size, legacy FS",
        "axis_title_font_size_pt": "axis title size, legacy FS",
        "value_label_font_size_pt": "comparison annotation size, shared field",
        "legend_font_size_pt": "legend size, shared field",
        "series_colors": "series colors, legacy COLOR_REFERENCE/COLOR_SAMPLE",
        "legend_text_color": "legend text color, shared field",
        "dpi": "render DPI, legacy DPI",
    },
}

_UNITS = {
    "style_preset": "", "font": "", "legend_location": "", "palette": "",
    "legend_text_color": "#RRGGBB", "series_colors": "#RRGGBB list",
    "background_color": "#RRGGBB", "grid_color": "#RRGGBB",
    "grid_enabled": "bool", "dpi": "dpi", "output_formats": "format list",
}

# 规范名 -> 中文显示名（任务书 §4.2）；反向映射用于把中文表头解析回规范名。
FIELD_DISPLAY_NAMES: Dict[str, str] = {
    "style_preset": "样式预设",
    "font": "字体",
    "figure_title_font_size_pt": "图标题字号_pt",
    "axis_title_font_size_pt": "轴标题字号_pt",
    "tick_font_size_pt": "刻度字号_pt",
    "legend_font_size_pt": "图例字号_pt",
    "value_label_font_size_pt": "数值标注字号_pt",
    "peak_label_font_size_pt": "峰值标注字号_pt",
    "min_peak_label_font_size_pt": "最小标注字号_pt",
    "line_width_pt": "线宽_pt",
    "axis_line_width_pt": "轴线宽_pt",
    "legend_location": "图例位置",
    "legend_text_color": "图例文字颜色",
    "series_colors": "系列颜色",
    "palette": "配色",
    "background_color": "背景颜色",
    "grid_enabled": "网格线",
    "grid_color": "网格颜色",
    "dpi": "分辨率_dpi",
    "output_formats": "输出格式",
}
DISPLAY_TO_FIELD: Dict[str, str] = {
    display: field for field, display in FIELD_DISPLAY_NAMES.items()
}

# 各字段说明：含默认值、单位（pt 不是 px）与合法值示例；明确图例文字色与
# 系列色、图例位置枚举、网格开关与多值输出格式的区别。
_FIELD_DESCRIPTIONS: Dict[str, str] = {
    "style_preset": "样式预设；合法值 paper；留空用默认 paper",
    "font": "字体名称；留空用系统默认中文字体",
    "figure_title_font_size_pt": "图标题字号，单位 pt（不是 px）；默认 14，合法 0.1–72 pt",
    "axis_title_font_size_pt": "轴标题字号，单位 pt（不是 px）；默认 13，合法 0.1–72 pt",
    "tick_font_size_pt": "刻度字号，单位 pt（不是 px）；默认 13，合法 0.1–72 pt",
    "legend_font_size_pt": "图例字号，单位 pt（不是 px）；默认 13，合法 0.1–72 pt",
    "value_label_font_size_pt": "数值标注字号，单位 pt（不是 px）；默认 13，合法 0.1–72 pt",
    "peak_label_font_size_pt": "峰值标注字号，单位 pt（不是 px）；默认 10，合法 0.1–72 pt",
    "min_peak_label_font_size_pt": "峰值标注字号硬下限，单位 pt（不是 px）；默认 8，合法 6–24 pt",
    "line_width_pt": "谱线线宽，单位 pt（不是 px）；默认 1.15，合法 0.1–72 pt",
    "axis_line_width_pt": "轴线宽，单位 pt（不是 px）；默认 1.08，合法 0.1–72 pt",
    "legend_location": "图例位置；合法值 auto / best / upper right / upper left / outside right；默认 auto",
    "legend_text_color": "图例文字颜色，#RRGGBB 或颜色名；只改图例文字颜色，不改系列标记色；默认 #000000",
    "series_colors": "系列颜色，分号分隔 #RRGGBB（如 #112233;#445566），按系列顺序循环；同时作用于谱线、峰标注/引线和图例标记",
    "palette": "内置配色方案名；留空用默认顺序",
    "background_color": "背景颜色，#RRGGBB；默认 #FFFFFF",
    "grid_enabled": "网格线；是 / 否（yes/no/1/0）；默认否",
    "grid_color": "网格颜色，#RRGGBB；默认 #D9D9D9",
    "dpi": "分辨率，单位 dpi；默认 200，合法 150–1200 整数",
    "output_formats": "输出格式；png / pdf / svg，可多值逗号或分号分隔；默认 png",
}


def display_name(field: str) -> str:
    return FIELD_DISPLAY_NAMES.get(field, field)


def resolve_field(raw: Any) -> Optional[str]:
    """把中文显示名或英文规范名（含别名）解析回规范名；无法识别返回 None。"""
    canon = normalize_header(raw)
    if canon in STYLE_FIELDS:
        return canon
    text = str(raw or "").strip()
    if text in DISPLAY_TO_FIELD:
        return DISPLAY_TO_FIELD[text]
    return None


def _description(field: str) -> str:
    return _FIELD_DESCRIPTIONS.get(field, "")
_CURRENT: Optional["ResolvedState"] = None


def _unit(name: str) -> str:
    if name in _UNITS:
        return _UNITS[name]
    return "pt" if name.endswith("_pt") else ""


def _blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _canonical(raw: Any) -> str:
    text = normalize_header(raw)
    return text


def parse_cli_settings(items: Optional[Iterable[str]]) -> Dict[str, str]:
    """Parse repeated --style-set KEY=VALUE arguments."""
    result: Dict[str, str] = {}
    for item in items or ():
        if "=" not in item:
            raise StyleInputError("--style-set requires KEY=VALUE: %r" % item)
        key, value = item.split("=", 1)
        key = key.strip()
        if not key:
            raise StyleInputError("--style-set parameter name is empty: %r" % item)
        result[key] = value.strip()
    return result


def read_style_settings(path: Optional[str]) -> Tuple[dict, dict, dict, dict]:
    """Read only additive style sheets; blank cells inherit; report locations."""
    settings: Dict[str, Any] = {}
    locations: Dict[str, str] = {}
    row_settings: Dict[str, Dict[str, Any]] = {}
    row_locations: Dict[str, Dict[str, str]] = {}
    if not path or not str(path).lower().endswith((".xlsx", ".xlsm")):
        return settings, locations, row_settings, row_locations
    if not os.path.isfile(path) or load_workbook is None:
        return settings, locations, row_settings, row_locations

    book = load_workbook(path, data_only=True)
    try:
        if GLOBAL_SHEET in book.sheetnames:
            sheet = book[GLOBAL_SHEET]
            for row in sheet.iter_rows(min_row=2, max_col=3):
                raw = row[0].value
                value = row[1].value if len(row) > 1 else None
                if _blank(raw):
                    continue
                canon = _canonical(raw)
                cell = "%s!%s" % (GLOBAL_SHEET, row[1].coordinate)
                locations[canon] = cell
                locations[str(raw).strip()] = cell
                if canon in STYLE_FIELDS:
                    locations[canon] = cell
                if not _blank(value):
                    settings[canon] = value
        if ROW_SHEET in book.sheetnames:
            sheet = book[ROW_SHEET]
            for row in sheet.iter_rows(min_row=2, max_col=4):
                key = row[0].value
                raw = row[1].value if len(row) > 1 else None
                value = row[2].value if len(row) > 2 else None
                if _blank(key) or _blank(raw):
                    continue
                key_text = str(key).strip()
                row_parts = [p.strip() for p in re.split(r"[;；]", key_text) if p.strip()]
                canon = _canonical(raw)
                cell = "%s!%s" % (ROW_SHEET, row[2].coordinate)
                for row_key in set([key_text] + row_parts):
                    row_locations.setdefault(row_key, {})[canon] = cell
                    row_locations[row_key][str(raw).strip()] = cell
                if not _blank(value):
                    for row_key in set([key_text] + row_parts):
                        row_settings.setdefault(row_key, {})[canon] = value
    finally:
        book.close()
    return settings, locations, row_settings, row_locations


def _row_keys(keys: Optional[Iterable[Any]]) -> Tuple[str, ...]:
    result = []
    for key in keys or ():
        if key is None:
            continue
        text = str(key).strip()
        if text and text not in result:
            result.append(text)
        name = os.path.basename(text)
        if name and name not in result:
            result.append(name)
    return tuple(result)


@dataclass(frozen=True)
class ResolvedState:
    """Resolved style, source map and optional row-level settings."""
    style: FigureStyle
    sources: Dict[str, str]
    workbook: Optional[str] = None
    row_key: Optional[str] = None
    excel_settings: Dict[str, Any] = field(default_factory=dict)
    excel_locations: Dict[str, str] = field(default_factory=dict)
    cli_overrides: Dict[str, Any] = field(default_factory=dict)
    row_settings_map: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    row_location_map: Dict[str, Dict[str, str]] = field(default_factory=dict)
    strict: bool = False
    resolved_path: Optional[str] = None

    def uses(self, name: str) -> bool:
        return self.sources.get(name) in ("excel", "row", "cli")

    def has_explicit(self) -> bool:
        """True 当任一字段来自 excel/row/cli；否则视为无配置，走 legacy 渲染。"""
        return any(source in ("excel", "row", "cli")
                   for source in self.sources.values())

    def value(self, name: str, legacy: Any) -> Any:
        """Explicit user values override renderer literals; others inherit."""
        if self.uses(name):
            return getattr(self.style, name)
        return legacy

    def peak_sizes(self, legacy_font: float, legacy_min: float) -> Tuple[float, float]:
        """Only explicit peak-label settings move renderer literals."""
        if not (self.uses("peak_label_font_size_pt") or
                self.uses("min_peak_label_font_size_pt")):
            return float(legacy_font), float(legacy_min)
        font = (float(self.style.peak_label_font_size_pt)
                if self.uses("peak_label_font_size_pt") else float(legacy_font))
        floor = (float(self.style.min_peak_label_font_size_pt)
                 if self.uses("min_peak_label_font_size_pt") else float(legacy_min))
        return font, max(6.0, floor)

    def legend(self, default_loc: str = "upper right",
               default_font: Optional[float] = None,
               default_color: Any = None) -> Dict[str, Any]:
        loc = self.value("legend_location", default_loc)
        outside = loc == "outside right"
        return {
            "loc": "upper left" if outside else loc,
            "fontsize": self.value("legend_font_size_pt", default_font),
            "color": self.value("legend_text_color", default_color),
            "outside": outside,
            "bbox": (1.02, 1.0) if outside else None,
        }

    def series_color(self, index: int, legacy_colors: Iterable[Any]) -> Any:
        colors = list(legacy_colors)
        if self.uses("series_colors") and self.style.series_colors:
            chosen = list(self.style.series_colors)
            return chosen[index % len(chosen)]
        return colors[index % len(colors)]

    def with_row(self, keys: Optional[Iterable[Any]]) -> "ResolvedState":
        """Child state using the first matching row-level settings."""
        location = dict(self.excel_locations)
        row = None
        matched = None
        for key in _row_keys(keys):
            if key in self.row_settings_map:
                row = self.row_settings_map[key]
                matched = key
                location.update(self.row_location_map.get(key, {}))
                break
        if row is None:
            return self
        combined = dict(self.excel_settings)
        combined.update(row)
        style, sources = resolve_style(
            excel_settings=combined, project_defaults=PROJECT_DEFAULTS,
            explicit_overrides=self.cli_overrides, strict=self.strict,
            location=location,
        )
        return ResolvedState(
            style=style, sources=sources, workbook=self.workbook, row_key=matched,
            excel_settings=self.excel_settings, excel_locations=location,
            cli_overrides=self.cli_overrides, row_settings_map=self.row_settings_map,
            row_location_map=self.row_location_map, strict=self.strict,
            resolved_path=self.resolved_path,
        )


def resolve_raman_style(workbook: Optional[str] = None,
                        cli_overrides: Optional[dict] = None,
                        row_keys: Optional[Iterable[Any]] = None,
                        strict: bool = False) -> ResolvedState:
    """Resolve one FigureStyle using default < project < Excel < row < CLI."""
    if load_workbook is None:  # pragma: no cover
        raise RuntimeError("openpyxl is required to resolve workbook styles")
    excel, locations, rows, row_locations = read_style_settings(workbook)
    location = dict(locations)
    row = None
    matched = None
    for key in _row_keys(row_keys):
        if key in rows:
            row = rows[key]
            matched = key
            location.update(row_locations.get(key, {}))
            break
    style, sources = resolve_style(
        excel_settings=excel, project_defaults=PROJECT_DEFAULTS,
        explicit_overrides=cli_overrides or {}, source_name="excel",
        strict=strict, location=location, row_settings=row,
    )
    return ResolvedState(
        style=style, sources=sources, workbook=workbook, row_key=matched,
        excel_settings=excel, excel_locations=locations,
        cli_overrides=dict(cli_overrides or {}),
        row_settings_map=rows, row_location_map=row_locations, strict=strict,
    )


def set_current(state: Optional[ResolvedState]) -> None:
    global _CURRENT
    _CURRENT = state


def get_current() -> Optional[ResolvedState]:
    """Current state for batch/compare runners outside this patch boundary."""
    return _CURRENT


def clear_current() -> None:
    global _CURRENT
    _CURRENT = None


_AUDITS: List[dict] = []


def record_audit(view: str, audit: Optional[dict]) -> None:
    """Record a per-view peak-label audit {requested, kept, dropped, font_pt}."""
    if isinstance(audit, dict):
        entry = {"view": view,
                 "requested": int(audit.get("requested", 0)),
                 "kept": int(audit.get("kept", 0)),
                 "dropped": int(audit.get("dropped", 0))}
        if audit.get("font_pt") is not None:
            entry["font_pt"] = audit["font_pt"]
        for key in ("canvas_px", "canvas_in", "legend", "legend_font_pt",
                    "note"):
            if audit.get(key) is not None:
                entry[key] = audit[key]
        _AUDITS.append(entry)


def collect_audits() -> List[dict]:
    return list(_AUDITS)


def reset_audits() -> None:
    _AUDITS.clear()


@contextmanager
def render_context(state: Optional[ResolvedState], font_fallback: Optional[str] = None):
    """Apply rcParams only to styled runs; no-config stays legacy.

    A state resolved from defaults only (no excel/row/cli source) does not
    touch global rcParams, so legacy pixel output stays byte-stable.
    """
    if state is None or not state.has_explicit():
        yield None
        return
    with style_context(state.style, font_fallback=font_fallback) as effective:
        yield effective


def write_resolved_config(state: ResolvedState, out_dir: str) -> str:
    """Write resolved values, units and sources to out_dir/resolved_config.json."""
    folder = os.path.abspath(out_dir)
    os.makedirs(folder, exist_ok=True)
    target = os.path.join(folder, "resolved_config.json")
    source_names = {"schema": "default", "project": "default"}
    values = {}
    for name in STYLE_FIELDS:
        raw = getattr(state.style, name)
        if isinstance(raw, tuple):
            raw = list(raw)
        source_name = state.sources.get(name)
        if source_name in ("excel", "row") and name in state.excel_locations:
            source_name = "row" if state.excel_locations[name].startswith(ROW_SHEET + "!") else "excel"
        source = source_names.get(source_name, source_name)
        entry = {"value": raw, "unit": _unit(name), "source": source}
        if name in state.excel_locations and source in ("excel", "row"):
            entry["excel_cell"] = state.excel_locations[name]
        if name in state.cli_overrides and source == "cli":
            entry["cli"] = state.cli_overrides[name]
        values[name] = entry
    payload = {
        "schema_version": STYLE_SCHEMA_VERSION,
        "config_version": STYLE_SCHEMA_VERSION,
        "project": "Raman",
        "workbook": os.path.basename(state.workbook) if state.workbook else None,
        "row": state.row_key,
        "values": values,
    }
    with open(target, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    return target


def configure_style(workbook: Optional[str], cli_overrides: Optional[dict],
                    out_dir: str, strict: bool = False,
                    row_keys: Optional[Iterable[Any]] = None,
                    enabled: bool = True) -> Optional[ResolvedState]:
    """Resolve, publish and record a style; disabled means legacy rendering."""
    if not enabled:
        set_current(None)
        return None
    state = resolve_raman_style(workbook, cli_overrides, row_keys=row_keys,
                                strict=strict)
    target = write_resolved_config(state, out_dir)
    state = ResolvedState(**{**state.__dict__, "resolved_path": target})
    set_current(state)
    return state


def persist_current_config(out_dir: str) -> Optional[str]:
    """Re-write resolved_config.json after a runner clears the output folder.

    Runners call ``prepare_out`` before rendering, which deletes the config
    written by :func:`configure_style`; call this once the runner finishes so
    the delivered folder still carries the effective resolved style.
    """
    state = get_current()
    if state is None:
        return None
    target = write_resolved_config(state, out_dir)
    set_current(ResolvedState(**{**state.__dict__, "resolved_path": target}))
    return target


def write_style_summary(out_dir: str, payload: dict) -> str:
    """Write a render audit summary (effective fonts, label/drop counts)."""
    folder = os.path.abspath(out_dir)
    os.makedirs(folder, exist_ok=True)
    target = os.path.join(folder, "style_summary.json")
    with open(target, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2,
                  allow_nan=False, default=str)
        handle.write("\n")
    return target

class _StyleStateHolder:
    """Minimal shared-state facade for renderers that cannot import plot_raman."""
    def __init__(self, state):
        self._state = state

    @property
    def style(self):
        return self._state.style

    def dpi_for_renderer(self):
        from plot_raman import DPI
        return self.value("dpi", DPI)

    def figure_size_for_renderer(self, width_px, height_px):
        dpi = float(self.dpi_for_renderer())
        return width_px / dpi, height_px / dpi

    def save_kwargs(self):
        return {"dpi": self.dpi_for_renderer()}

    def uses(self, name):
        return self._state.uses(name)

    def has_explicit(self):
        return self._state.has_explicit()

    def value(self, name, legacy=None):
        return self._state.value(name, legacy)

    def series_color(self, index, legacy_colors):
        return self._state.series_color(index, legacy_colors)

    def legend(self, default_loc="upper right", default_font=None, default_color=None):
        return self._state.legend(default_loc, default_font, default_color)

    def peak_sizes(self, legacy_font, legacy_min):
        return self._state.peak_sizes(legacy_font, legacy_min)


def state_for_renderer():
    """Return a shared-state adaptor for the currently configured style."""
    state = get_current()
    return _StyleStateHolder(state) if state is not None else None


def font_for_renderer(state, field=None):
    """Resolve a configured font without changing legacy MATLAB fallback."""
    name = field or "font"
    if state is not None and state.uses(name):
        return getattr(state.style, name)
    return None


def dpi_for_renderer(state=None):
    from plot_raman import DPI
    return state.value("dpi", DPI) if state is not None else DPI


def figure_size_for_renderer(width_px, height_px, state=None):
    dpi = dpi_for_renderer(state)
    return width_px / float(dpi), height_px / float(dpi)


def save_kwargs(state=None):
    from plot_raman import DPI
    return {"dpi": dpi_for_renderer(state) if state is not None else DPI} if state is not None else {}


def ensure_style_sheets(path: str) -> bool:
    """Add additive style sheets and prefill Chinese display names + units + notes.

    Idempotent: existing user values, hand-written rows and extra sheets are
    preserved; a row already present under either the Chinese display name or
    the English canonical name is not duplicated. Blank notes are filled in;
    missing fields are appended with the Chinese display name in column A.
    """
    if load_workbook is None:
        raise RuntimeError("openpyxl is required to add style sheets")
    book = load_workbook(path)
    try:
        changed = False
        if GLOBAL_SHEET not in book.sheetnames:
            sheet = book.create_sheet(GLOBAL_SHEET)
            for column, text in enumerate(GLOBAL_HEADER, 1):
                sheet.cell(row=1, column=column, value=text)
            changed = True
        else:
            sheet = book[GLOBAL_SHEET]

        # 已存在的行按规范名归并：中文显示名与英文规范名任一形式都视为已存在。
        existing_rows: Dict[str, int] = {}
        for r in range(2, max(sheet.max_row, 1) + 1):
            field = resolve_field(sheet.cell(row=r, column=1).value)
            if field:
                existing_rows.setdefault(field, r)

        next_row = max(sheet.max_row, 1) + 1
        for field in STYLE_FIELDS:
            if field in existing_rows:
                row_idx = existing_rows[field]
                desc_cell = sheet.cell(row=row_idx, column=4)
                # 已有值（B 列）与用户自填说明（D 列）都不动；说明为空才补。
                if _blank(desc_cell.value):
                    desc_cell.value = _description(field)
                    changed = True
            else:
                sheet.cell(row=next_row, column=1, value=display_name(field))
                sheet.cell(row=next_row, column=2, value=None)
                sheet.cell(row=next_row, column=3, value=_unit(field))
                sheet.cell(row=next_row, column=4, value=_description(field))
                next_row += 1
                changed = True

        if ROW_SHEET not in book.sheetnames:
            row_sheet = book.create_sheet(ROW_SHEET)
            for column, text in enumerate(ROW_HEADER, 1):
                row_sheet.cell(row=1, column=column, value=text)
            changed = True
        if changed:
            book.save(path)
        return changed
    finally:
        book.close()