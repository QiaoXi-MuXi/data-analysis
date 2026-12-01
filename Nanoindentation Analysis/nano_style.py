# -*- coding: utf-8 -*-
"""Shared plot-style adapter for the Nanoindentation Analysis module (P2A).

This layer sits between ``nano_config`` / ``nano_plots`` and the frozen
``plot_style`` package.  It keeps every Nano-specific project constant in one
place, maps the Chinese Excel headers onto the public P1 field names, records
which source supplied each resolved value, and builds the machine-readable
``resolved_config.json`` payload.

Design rules (TASKS.md §4.2, P2A.1–P2A.4):

* Public style fields resolve through ``plot_style.resolve_style``; the frozen
  shared package is never modified.
* Project defaults mirror the pre-P2A ``nano_plots.py`` literals, so a legacy
  workbook without the new style rows reproduces the original look.
* The ``样品配色`` (``sample:color``) mapping wins over the generic
  ``系列颜色`` cycle; the winning source is recorded per sample.
* The Nano energy ramp keeps its original eight anchors.  The nine-anchor
  Sci-Pic ramp (which adds ``#D8C69A``) is exposed under an explicit versioned
  alias and is never silently substituted for the Nano ramp.
"""
from __future__ import annotations

import json
import re
import sys
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, Mapping, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from plot_style import (  # noqa: E402  (path setup above)
    STYLE_FIELDS,
    STYLE_SCHEMA_VERSION,
    FigureStyle,
    StyleInputError,
    normalize_header,
    resolve_style,
)

# ---------------------------------------------------------------------------
# Project legacy constants (pre-P2A nano_plots.py literals, kept verbatim)
# ---------------------------------------------------------------------------

# Nano default cold->warm ordered ramp: 8 anchors, deep blue -> deep red.
NANO_ENERGY_RAMP_V1: Tuple[str, ...] = (
    "#08306B", "#1F4E9C", "#2F6DB5", "#5A9BD4",
    "#E3A857", "#D9772B", "#B93A25", "#8C1A1A",
)

# Sci-Pic ramp: 9 anchors, the middle sand anchor ``#D8C69A`` was added later.
# It lives here under an explicit versioned alias only; the Nano ramp is
# never replaced by it.
SCIPIC_ENERGY_RAMP_V1: Tuple[str, ...] = (
    "#08306B", "#1F4E9C", "#2F6DB5", "#5A9BD4",
    "#D8C69A", "#E3A857", "#D9772B", "#B93A25", "#8C1A1A",
)

RAMP_ALIASES: Dict[str, Tuple[str, ...]] = {
    "coldwarm": NANO_ENERGY_RAMP_V1,
    "nano": NANO_ENERGY_RAMP_V1,
    "nano-v1": NANO_ENERGY_RAMP_V1,
    "scipic": SCIPIC_ENERGY_RAMP_V1,
    "sci-pic": SCIPIC_ENERGY_RAMP_V1,
    "sci-pic-v1": SCIPIC_ENERGY_RAMP_V1,
}

# Legacy Nano business/global keys that must NOT be forwarded to the shared
# style resolver (they are thresholds, sample mappings or pre-existing
# module-specific knobs).
LEGACY_NON_STYLE_KEYS = frozenset({
    "参考载荷_mN", "载荷容差_pct", "漂移上限_nm_s", "离群z阈值",
    "双峰最小间隙比", "配对样品对", "绘图dpi",
    "压痕合并_启用", "压痕合并_E偏差上限_pct", "压痕合并_H偏差上限_pct",
    "压痕合并_最小压痕数", "能量色阶", "端点边距", "样品配色",
})

# Chinese workbook headers for the public style fields.  ``输出格式`` already
# exists in Nano and maps to the shared ``output_formats`` alias.
STYLE_GLOBAL_KEYS: Tuple[str, ...] = (
    "样式预设", "字体",
    "图标题字号_pt", "轴标题字号_pt", "刻度字号_pt", "图例字号_pt",
    "数值标注字号_pt", "峰值标注字号_pt", "最小标注字号_pt",
    "线宽_pt", "轴线宽_pt", "图例位置", "图例文字颜色", "系列颜色",
    "配色", "背景颜色", "网格线", "网格颜色", "分辨率_dpi", "输出格式",
)

# Public fields the Nano figure family actually consumes.  ``数值标注字号_pt``
# applies to grouped_bar value labels only; peak-label fields are accepted but
# are not wired to any Nano view (P2A.4: new legend/label settings act only on
# figures that explicitly support them).
SUPPORTED_FIELDS: Dict[str, str] = {
    "figure_title_font_size_pt": "面板与图级标题",
    "axis_title_font_size_pt": "坐标轴标题",
    "tick_font_size_pt": "刻度标签",
    "legend_font_size_pt": "图例文字（外置上中图例）",
    "value_label_font_size_pt": "grouped_bar 柱顶数值标注",
    "line_width_pt": "主数据线默认宽度",
    "axis_line_width_pt": "坐标轴线与刻度线宽度",
    "legend_location": "图例位置（默认沿用 Nano 上中置外置布局）",
    "legend_text_color": "图例文字颜色（不改系列标记色）",
    "series_colors": "样品未在样品配色中列名时的通用循环色",
    "background_color": "图与坐标轴背景",
    "grid_enabled": "面板网格（沿用 Nano 现有 y/双轴面板规则）",
    "grid_color": "网格颜色",
    "dpi": "位图分辨率（仅影响 png/pdf 栅格化提示）",
    "output_formats": "输出格式",
}

UNSUPPORTED_FIELDS: Tuple[str, ...] = (
    "style_preset", "font", "palette",
    "peak_label_font_size_pt", "min_peak_label_font_size_pt",
)

_FIELD_UNITS: Dict[str, str] = {
    "figure_title_font_size_pt": "pt",
    "axis_title_font_size_pt": "pt",
    "tick_font_size_pt": "pt",
    "legend_font_size_pt": "pt",
    "value_label_font_size_pt": "pt",
    "peak_label_font_size_pt": "pt",
    "min_peak_label_font_size_pt": "pt",
    "line_width_pt": "pt",
    "axis_line_width_pt": "pt",
    "dpi": "dpi",
}

_SOURCE_MAP = {
    "schema": "default",
    "default": "default",
    "project": "project",
    "json": "json",
    "excel": "excel",
    "row": "row",
    "cli": "cli",
}


def _is_blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _to_hex_tuple(value: Any) -> Tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, Iterable) and not isinstance(value, str):
        tokens = list(value)
    else:
        tokens = [t.strip() for t in str(value).split(";") if t.strip()]
    return tuple(tokens)


NANO_PROJECT_DEFAULTS: Dict[str, Any] = {
    "style_preset": "paper",
    "font": None,
    "figure_title_font_size_pt": 8.0,
    "axis_title_font_size_pt": 8.0,
    "tick_font_size_pt": 7.0,
    "legend_font_size_pt": 7.0,
    "value_label_font_size_pt": 8.0,
    "peak_label_font_size_pt": 10.0,
    "min_peak_label_font_size_pt": 8.0,
    "line_width_pt": 0.75,
    "axis_line_width_pt": 0.7,
    "legend_location": "auto",
    "legend_text_color": "#222222",
    "series_colors": None,
    "palette": None,
    "background_color": "#FFFFFF",
    "grid_enabled": True,   # legacy Nano panels carry a light grid
    "grid_color": "#D9D9D9",
    "dpi": 600,
    "output_formats": ("png",),
}


def project_defaults(cfg: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """Nano project defaults.  Values mirror the pre-P2A source constants;
    ``cfg`` may override the output formats from the legacy 绘图 -> 格式 key."""
    defaults: Dict[str, Any] = dict(NANO_PROJECT_DEFAULTS)
    draw = (cfg or {}).get("绘图") or {}
    if draw.get("格式"):
        raw = draw["格式"]
        if isinstance(raw, str):
            tokens = [t.strip() for t in raw.replace(",", ";").split(";") if t.strip()]
        else:
            tokens = [str(t).strip() for t in raw if str(t).strip()]
        defaults["output_formats"] = tuple(tokens)
    return defaults


def _recognized_style_settings(settings: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    """Drop legacy Nano keys; keep style aliases and genuine unknowns for the
    shared resolver's unknown-key warning/strict handling."""
    cleaned: Dict[str, Any] = {}
    if not settings:
        return cleaned
    for header, value in settings.items():
        if _is_blank(value):
            continue
        if header in LEGACY_NON_STYLE_KEYS:
            continue
        cleaned[normalize_header(header)] = value
    return cleaned


def resolve_nano_style(
    excel_settings: Optional[Mapping[str, Any]] = None,
    cfg: Optional[Mapping[str, Any]] = None,
    *,
    explicit_overrides: Optional[Mapping[str, Any]] = None,
    row_settings: Optional[Mapping[str, Any]] = None,
    strict: bool = False,
    location: Optional[Any] = None,
) -> Tuple[FigureStyle, Dict[str, str], Dict[str, str]]:
    """Resolve the public style through the frozen shared engine.

    Returns ``(style, sources, units)``.  ``sources`` maps every public field
    to ``default / json / excel / row / cli``.
    """
    project = project_defaults(cfg)
    excel = _recognized_style_settings(excel_settings)
    style, raw_sources = resolve_style(
        excel,
        project_defaults=project,
        explicit_overrides=explicit_overrides,
        row_settings=row_settings,
        strict=strict,
        location=location,
    )
    sources = {field: _SOURCE_MAP.get(raw_sources.get(field, "schema"),
                                       raw_sources.get(field, "schema"))
               for field in STYLE_FIELDS}
    units = {"font_sizes": "pt", "line_and_axes": "pt", "dpi": "dpi"}
    return style, sources, units


def resolve_ramp(raw: Any, cfg: Optional[Mapping[str, Any]] = None,
                 source: str = "default") -> Tuple[Tuple[str, ...], str]:
    """Resolve the energy ramp.

    A single token naming a registered alias selects that versioned ramp;
    otherwise a semicolon/space separated list of hex anchors is used.  An
    unrecognised alias or a short list falls back to the Nano v1 ramp and the
    original anchor semantics are preserved.
    """
    draw = (cfg or {}).get("绘图") or {}
    if _is_blank(raw):
        raw = draw.get("能量色阶")
        source = "json" if not _is_blank(raw) else "default"
    if isinstance(raw, (list, tuple)):
        tokens = [str(t).strip() for t in raw if str(t).strip()]
    else:
        tokens = [t.strip() for t in str(raw).replace(",", ";").split(";") if t.strip()]
    if len(tokens) == 1 and tokens[0].lower() in RAMP_ALIASES:
        alias = tokens[0].lower()
        return RAMP_ALIASES[alias], f"{source}:alias:{alias}"
    hexes = [t for t in tokens if t.startswith("#")]
    if len(hexes) >= 2:
        return tuple(hexes), f"{source}:list"
    return NANO_ENERGY_RAMP_V1, f"{source}:fallback"


@dataclass
class ResolvedState:
    """Resolved style + Nano-specific colour mappings, attached to ``cfg``."""

    style: FigureStyle
    sources: Dict[str, str]
    units: Dict[str, str]
    series_cycle: Tuple[str, ...] = ()
    ramp: Tuple[str, ...] = NANO_ENERGY_RAMP_V1
    ramp_source: str = "default"
    sample_colors: Dict[str, str] = field(default_factory=dict)
    color_sources: Dict[str, str] = field(default_factory=dict)
    edge_margin: Optional[float] = None
    workbook_name: Optional[str] = None
    cfg: Optional[Dict[str, Any]] = None

    def uses(self, field_name: str) -> bool:
        """True when the field was set by an explicit excel/row/cli source."""
        return self.sources.get(field_name) in ("excel", "row", "cli")

    def value(self, field_name: str, legacy: Any) -> Any:
        """Resolve a public field, falling back to the legacy literal when the
        shared field was not explicitly supplied (P2A.1: preserve old look)."""
        if self.uses(field_name):
            return getattr(self.style, field_name)
        return legacy

    def legend_text_color(self, legacy: str = "#222222") -> str:
        return self.value("legend_text_color", legacy)

    def sample_color(self, sample: str, fallback: str) -> str:
        return self.sample_colors.get(str(sample), fallback)

    def color_source(self, sample: str) -> str:
        return self.color_sources.get(str(sample), "default")


def _parse_sample_mapping(raw: Any) -> Dict[str, str]:
    mapping: Dict[str, str] = {}
    if _is_blank(raw):
        return mapping
    for chunk in str(raw).split(";"):
        chunk = chunk.strip()
        if not chunk:
            continue
        name, sep, color = chunk.partition(":")
        if not sep:
            continue
        token = color.strip()
        if re.fullmatch(r"#?[0-9a-fA-F]{6}", token):
            token = ("#" + token.lstrip("#")).upper()
        mapping[name.strip()] = token
    return mapping


def build_state(
    cfg: Optional[Dict[str, Any]],
    excel_global_rows: Optional[Mapping[str, Any]] = None,
    *,
    cli_overrides: Optional[Mapping[str, Any]] = None,
    workbook_name: Optional[str] = None,
    strict: bool = False,
) -> ResolvedState:
    """Build the resolved state from merged config + raw Excel global rows."""
    cfg = dict(cfg or {})
    draw = cfg.get("绘图") or {}
    excel_rows = dict(excel_global_rows or {})

    style, sources, units = resolve_nano_style(
        excel_rows, cfg, explicit_overrides=cli_overrides, strict=strict,
        location=workbook_name or "config.xlsx",
    )

    # Sample colour priority: explicit sample:color mapping > series cycle >
    # legacy default palette (P2A.4).
    sample_excel = excel_rows.get("样品配色")
    sample_json = draw.get("样品配色")
    if not _is_blank(sample_excel):
        sample_map = _parse_sample_mapping(sample_excel)
        sample_source = "excel"
    elif not _is_blank(sample_json):
        sample_map = _parse_sample_mapping(sample_json)
        sample_source = "json"
    else:
        sample_map = {}
        sample_source = "default"

    series_cycle = tuple(style.series_colors or ())
    sample_colors: Dict[str, str] = dict(sample_map)
    color_sources: Dict[str, str] = {}
    for sample in sample_map:
        color_sources[sample] = sample_source
    if style.series_colors:
        for sample in sample_map:
            color_sources.setdefault(sample, sample_source)
        # series cycle is recorded as a generic fallback source per sample when
        # the palette later falls back to it; see nano_plots._sample_styles.

    ramp_raw = excel_rows.get("能量色阶") if not _is_blank(
        excel_rows.get("能量色阶")) else None
    ramp, ramp_source = resolve_ramp(ramp_raw, cfg,
                                     source="excel" if ramp_raw else "json")

    margin_raw = excel_rows.get("端点边距")
    edge_margin: Optional[float] = None
    if not _is_blank(margin_raw):
        try:
            edge_margin = float(margin_raw)
        except (TypeError, ValueError):
            edge_margin = None
    elif draw.get("端点边距") is not None:
        try:
            edge_margin = float(draw.get("端点边距"))
        except (TypeError, ValueError):
            edge_margin = None

    state = ResolvedState(
        style=style,
        sources=sources,
        units=units,
        series_cycle=series_cycle,
        ramp=ramp,
        ramp_source=ramp_source,
        sample_colors=sample_colors,
        color_sources=color_sources,
        edge_margin=edge_margin,
        workbook_name=workbook_name,
        cfg=cfg,
    )
    return state


def _scalar(value: Any) -> Any:
    if isinstance(value, (list, tuple)):
        return list(value)
    return value


def resolved_config_payload(
    state: ResolvedState,
    *,
    project: str = "nano",
    cli_overrides: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Machine-readable resolved configuration.

    Every public value carries its unit, source and the schema version.  Only
    workbook/file basenames are recorded, never sensitive absolute paths.
    """
    values: Dict[str, Dict[str, Any]] = {}
    for field_name in STYLE_FIELDS:
        values[field_name] = {
            "value": _scalar(getattr(state.style, field_name)),
            "unit": _FIELD_UNITS.get(field_name, ""),
            "source": state.sources.get(field_name, "default"),
        }
    payload: Dict[str, Any] = {
        "schema_version": STYLE_SCHEMA_VERSION,
        "project": project,
        "workbook": Path(state.workbook_name).name if state.workbook_name else None,
        "units": state.units,
        "values": values,
        "project_specific": {
            "energy_ramp": list(state.ramp),
            "ramp_source": state.ramp_source,
            "sample_colors": dict(state.sample_colors),
            "sample_color_sources": dict(state.color_sources),
            "edge_margin": state.edge_margin,
            "supported": dict(SUPPORTED_FIELDS),
            "unsupported": list(UNSUPPORTED_FIELDS),
        },
    }
    return payload


def write_resolved_config(path: Any, state: ResolvedState,
                         *, project: str = "nano") -> Path:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = resolved_config_payload(state, project=project)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2,
                             sort_keys=False), encoding="utf-8")
    return out
