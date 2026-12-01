# -*- coding: utf-8 -*-
"""Raman 分层批次展示：总览、点位、重复性与跨组配对图。

全部图沿用单谱/堆叠的 house style；总览不标峰、共享横轴，单点图可复用
montage 的实物图拼图。归一化只用于显示，不改变任何定量口径。

样式解析（P3.8）：所有图统一从 ``_style_resolve.state_for_renderer()`` 取当前
解析态；无配置时回退既有常量。图例字号、标题/坐标轴/刻度字号、系列颜色、
图例文字颜色都走共享样式字段，不再保留互不相干的 6/7 pt 隐式下限。
"""
from __future__ import annotations

import math
import os

import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from plot_raman import (AX_L, AX_R, BLACK, CJK_FONT, DPI, FONT, FS,
                        PX_W, save_figure, style_axes, find_peaks,
                        peak_center, smooth, auto_threshold, ZERO_GUARD)
from _style_resolve import (figure_size_for_renderer, font_for_renderer,
                            record_audit, render_context, state_for_renderer)
from raman_montage import MONTAGE_COLORS, render_montage
from raman_compare import detect_spectrum, window_data, SpectrumError


def _state():
    return state_for_renderer()


def _norm(y):
    arr = np.asarray(y, dtype=float)
    span = float(arr.max() - arr.min())
    return (arr - arr.min()) / (span if span else 1.0)


def _title_font(state=None):
    return (font_for_renderer(state, "figure_title_font") or
            font_for_renderer(state) or CJK_FONT or FONT)


def _safe_title(text):
    return str(text).replace("|", " / ")


def _curve_color(index, state=None):
    return state.series_color(index, MONTAGE_COLORS) if state else \
        MONTAGE_COLORS[index % len(MONTAGE_COLORS)]


def _scan_color(item, fallback, state=None):
    """按扫描号（S1/S2/S3）取色，对齐照片十字颜色；取不到扫描号时回退组内序号。"""
    n = getattr(getattr(item, "scan", None), "scan", None)
    idx = (int(n) - 1) if isinstance(n, (int, float)) and n >= 1 else fallback
    return _curve_color(idx, state)


def _legend_text_color(state, default=BLACK):
    if state is not None and state.uses("legend_text_color"):
        raw = state.value("legend_text_color", None)
        if isinstance(raw, str) and raw.startswith("#"):
            return tuple(int(raw[i:i + 2], 16) / 255.0 for i in (1, 3, 5))
    return default


def _detect_peaks(x, y, config, threshold=None, max_labels=None):
    """在显示窗口内检测峰，供图面标签使用；完整分析峰仍走 compare 核心。"""
    limit = config.point_peaks if max_labels is None else max_labels
    if limit <= 0:
        return [], []
    ys = smooth(y)
    if threshold is None:
        threshold, _, _ = auto_threshold(x, y, zero_at=config.shift,
                                         zero_guard=config.zero_guard)
    found = find_peaks(x, y, ys, threshold, max_labels=limit,
                       zero_at=config.shift, zero_guard=config.zero_guard)
    if not found:
        return [], []
    centers = [peak_center(x, y, ys, index) for _, index, _ in found]
    return found, centers


def _style_legend(ax, handles, labels, state, default_loc="upper right"):
    cfg = state.legend(default_loc, FS, None) if state else {
        "loc": default_loc, "fontsize": FS, "color": BLACK, "outside": False}
    legend = ax.legend(handles, labels, loc=cfg["loc"], frameon=False,
                       fontsize=cfg["fontsize"],
                       prop={"family": _title_font(state)})
    color = _legend_text_color(state, BLACK)
    for text in legend.get_texts():
        text.set_color(color)
    return legend


def render_reference_overview(references, lo, hi, config, out_path):
    """5 条基准叠加；最多 5 色，默认不标峰。"""
    out_path = str(out_path)
    state = _state()
    with render_context(state):
        fig_w, _fig_h = figure_size_for_renderer(PX_W, PX_W, state)
        fig = plt.figure(figsize=(fig_w, fig_w / 2.0),
                         dpi=state.value("dpi", DPI) if state else DPI,
                         facecolor="white")
        ax = fig.add_axes([AX_L, 0.15, AX_R - AX_L, 0.78])
        handles = []
        for index, (ref, spectrum) in enumerate(references):
            x, y = window_data(spectrum, lo, hi, config.shift)
            plot_y = _norm(y) if config.normalize else y
            line, = ax.plot(x, plot_y, color=_curve_color(index, state), lw=1.15,
                            antialiased=True, label=_safe_title(ref.display_label))
            handles.append(line)
            if config.overview_peaks > 0:
                found, centers = _detect_peaks(
                    x, y, config, max_labels=config.overview_peaks)
                vfs = state.value("value_label_font_size_pt", FS * 0.7) if state \
                    else FS * 0.7
                drawn = 0
                for center in centers[:config.overview_peaks]:
                    ax.text(center, float(np.max(plot_y)), "%.0f" % center,
                            color=_curve_color(index, state), fontsize=vfs,
                            rotation=90, va="top", ha="center")
                    drawn += 1
                record_audit("batch", {"requested": len(centers),
                                        "kept": drawn,
                                        "dropped": len(centers) - drawn})
        ymin = float(np.min([_norm(s.y).min() if config.normalize else s.y.min()
                             for _, s in references]))
        ymax = float(np.max([_norm(s.y).max() if config.normalize else s.y.max()
                             for _, s in references])) * 1.08
        ax.set_ylim(ymin, ymax)
        style_axes(ax, fig, lo, hi, y_numbers=not config.normalize,
                   y_ticks=not config.normalize, state=state)
        ax.set_ylabel("norm." if config.normalize else "CCD cts",
                      fontproperties=_title_font(state),
                      fontsize=state.value("axis_title_font_size_pt", FS) if state else FS)
        ax.set_title("基准总览（%d 条，%s）" % (
            len(references),
            "normalized for display" if config.normalize else "raw intensity"),
            fontproperties=_title_font(state),
            fontsize=state.value("figure_title_font_size_pt", FS + 1) if state else FS + 1)
        _style_legend(ax, handles, [h.get_label() for h in handles], state)
        save_figure(fig, out_path, compress_level=6, state=state)
        plt.close(fig)


def render_contact(group, points, lo, hi, config, out_path):
    """一个组 20 点的 4x5 小多图；每格 1 点，不标峰，标题零填充点号。"""
    out_path = str(out_path)
    state = _state()
    with render_context(state):
        cols = max(1, config.overview_cols)
        n = len(points)
        rows = int(math.ceil(n / float(cols)))
        fig_w, _fig_h = figure_size_for_renderer(PX_W, PX_W, state)
        fig_h = fig_w * 0.62
        fig, axes = plt.subplots(rows, cols, figsize=(fig_w, fig_h),
                                 dpi=state.value("dpi", DPI) if state else DPI,
                                 facecolor="white", squeeze=False)
        flat = axes.ravel()
        tick_fs = state.value("tick_font_size_pt", FS * 0.62) if state else FS * 0.62
        title_fs = state.value("figure_title_font_size_pt", FS) if state else FS
        for index, axis in enumerate(flat):
            axis.set_visible(False)
        for index, (point, items, rep) in enumerate(points):
            axis = flat[index]
            axis.set_visible(True)
            axis.set_title("%s-P%02d" % (group, point), fontsize=title_fs,
                           fontproperties=_title_font(state))
            for scan_index, item in enumerate(items):
                if item.status != "ok" or item.spectrum is None:
                    continue
                x, y = window_data(item.spectrum, lo, hi, config.shift)
                axis.plot(x, _norm(y) if config.normalize else y,
                          color=_scan_color(item, scan_index, state), lw=0.85,
                          antialiased=True)
            if rep is not None and rep["y"] is not None:
                axis.plot(rep["x"], _norm(rep["y"]) if config.normalize else rep["y"],
                          color="#222222", lw=1.35, antialiased=True)
            if not any(item.status == "ok" for item in items):
                axis.text(0.5, 0.5, "No valid spectrum", transform=axis.transAxes,
                          ha="center", va="center", fontsize=title_fs, color="#a00",
                          fontproperties=_title_font(state))
            axis.set_xlim(lo, hi)
            axis.set_yticks([])
            axis.tick_params(axis="x", labelsize=tick_fs)
            if index % cols:
                axis.set_yticklabels([])
            for spine in axis.spines.values():
                spine.set_linewidth(0.7)
                spine.set_color(BLACK)
        fig.suptitle("%s 组总览（%d 点；%s）" % (
            group, n,
            "normalized for display" if config.normalize else "raw intensity"),
            fontproperties=_title_font(state),
            fontsize=state.value("figure_title_font_size_pt", FS + 2) if state else FS + 2)
        fig.tight_layout(rect=[0, 0, 1, 0.96])
        save_figure(fig, out_path, compress_level=6, state=state)
        plt.close(fig)


def render_point(items, rep, photo_path, lo, hi, config, out_path):
    """点位详情：有实物图时复用 montage；否则画纯谱图。"""
    out_path = str(out_path)
    state = _state()
    if photo_path and os.path.isfile(photo_path):
        curves = []
        for scan_index, item in enumerate(items):
            if item.status != "ok" or item.spectrum is None:
                continue
            x, y = window_data(item.spectrum, lo, hi, config.shift)
            found, centers = _detect_peaks(x, y, config)
            curves.append({"x": x, "y": y, "label": item.label,
                           "color": _scan_color(item, scan_index, state),
                           "normalize": config.normalize, "offset": None,
                           "peaks": found, "centers": centers})
        if curves:
            render_montage(photo_path, curves, out_path, xlim=(lo, hi))
            return
    with render_context(state):
        fig_w, _fig_h = figure_size_for_renderer(PX_W, PX_W, state)
        fig = plt.figure(figsize=(fig_w, fig_w / 2.0),
                         dpi=state.value("dpi", DPI) if state else DPI,
                         facecolor="white")
        ax = fig.add_axes([AX_L, 0.16, AX_R - AX_L, 0.76])
        values = []
        for scan_index, item in enumerate(items):
            if item.status != "ok" or item.spectrum is None:
                continue
            x, y = window_data(item.spectrum, lo, hi, config.shift)
            plot_y = _norm(y) if config.normalize else y
            values.append(plot_y)
            ax.plot(x, plot_y, color=_scan_color(item, scan_index, state), lw=1.1,
                    label=item.label, antialiased=True)
        if rep is not None and rep["y"] is not None:
            ax.plot(rep["x"], _norm(rep["y"]) if config.normalize else rep["y"],
                    color="#222222", lw=1.6, label=rep["label"], antialiased=True)
        if not values:
            ax.text(0.5, 0.5, "No valid spectrum", transform=ax.transAxes,
                    ha="center", va="center", fontsize=FS + 2, color="#a00",
                    fontproperties=_title_font(state))
        else:
            ax.set_ylim(min(float(v.min()) for v in values),
                        max(float(v.max()) for v in values) * 1.08)
        style_axes(ax, fig, lo, hi, y_numbers=not config.normalize,
                   y_ticks=not config.normalize, state=state)
        ax.set_ylabel("norm." if config.normalize else "CCD cts",
                      fontproperties=_title_font(state),
                      fontsize=state.value("axis_title_font_size_pt", FS) if state else FS)
        status = rep["label"] if rep else ""
        ax.set_title(_safe_title(status), fontproperties=_title_font(state),
                     fontsize=state.value("figure_title_font_size_pt", FS + 1) if state else FS + 1)
        if values:
            lfs = state.value("legend_font_size_pt", FS * 0.8) if state else FS * 0.8
            legend = ax.legend(loc="upper right", frameon=False, fontsize=lfs,
                               prop={"family": _title_font(state)})
            for text in legend.get_texts():
                text.set_color(_legend_text_color(state))
        save_figure(fig, out_path, compress_level=6, state=state)
        plt.close(fig)


def render_repeat(items, rep, lo, hi, config, out_path):
    """同点重复性：上叠加、下差值（display residual，不宣称扣仪器基线）。"""
    out_path = str(out_path)
    state = _state()
    with render_context(state):
        fig_w, _fig_h = figure_size_for_renderer(PX_W, PX_W, state)
        fig, (ax_top, ax_bottom) = plt.subplots(
            2, 1, figsize=(fig_w, fig_w * 0.62),
            dpi=state.value("dpi", DPI) if state else DPI, facecolor="white",
            sharex=True, gridspec_kw={"height_ratios": [2, 1]})
        fig.subplots_adjust(left=AX_L, right=AX_R, top=0.94, bottom=0.12, hspace=0.10)
        plotted = []
        for scan_index, item in enumerate(items):
            if item.status != "ok" or item.spectrum is None:
                continue
            x, y = window_data(item.spectrum, lo, hi, config.shift)
            norm = _norm(y)
            line_color = _scan_color(item, scan_index, state)
            plotted.append((x, norm, line_color))
            ax_top.plot(x, norm, color=line_color, lw=1.0,
                        label=item.label, antialiased=True)
        if rep is not None and rep["y"] is not None and plotted:
            grid = rep["x"]
            mean_curve = _norm(rep["y"])
            ax_top.plot(grid, mean_curve, color="#222222", lw=1.6,
                        label=rep["label"], antialiased=True)
            for x, norm, line_color in plotted:
                residual = norm - np.interp(x, grid, mean_curve)
                ax_bottom.plot(x, residual, color=line_color,
                               lw=0.9, antialiased=True)
            ax_bottom.axhline(0.0, color=BLACK, lw=0.8)
        if not plotted:
            for axis in (ax_top, ax_bottom):
                axis.text(0.5, 0.5, "No valid spectrum", transform=axis.transAxes,
                          ha="center", va="center", fontsize=FS, color="#a00",
                          fontproperties=_title_font(state))
        axis_fs = state.value("axis_title_font_size_pt", FS) if state else FS
        tick_fs = state.value("tick_font_size_pt", FS * 0.8) if state else FS * 0.8
        ax_top.set_ylabel("norm.", fontproperties=_title_font(state), fontsize=axis_fs)
        ax_bottom.set_ylabel("norm. diff.", fontproperties=_title_font(state), fontsize=axis_fs)
        ax_bottom.set_xlabel("rel. 1/cm", fontproperties=_title_font(state), fontsize=axis_fs)
        ax_top.set_title("同点重复性（display residual，非仪器基线扣除）",
                         fontproperties=_title_font(state),
                         fontsize=state.value("figure_title_font_size_pt", FS) if state else FS)
        for axis in (ax_top, ax_bottom):
            for spine in axis.spines.values():
                spine.set_linewidth(1.0)
                spine.set_color(BLACK)
            axis.tick_params(labelsize=tick_fs)
        ax_bottom.set_xlim(lo, hi)
        if plotted:
            lfs = state.value("legend_font_size_pt", FS * 0.75) if state else FS * 0.75
            legend = ax_top.legend(loc="upper right", frameon=False, fontsize=lfs,
                                   prop={"family": _title_font(state)})
            for text in legend.get_texts():
                text.set_color(_legend_text_color(state))
        save_figure(fig, out_path, compress_level=6, state=state)
        plt.close(fig)


def _paired_curve(items, rep, lo, hi, config):
    if rep is None or rep["y"] is None:
        return None, None
    x, y = rep["x"], rep["y"]
    return x, _norm(y) if config.normalize else y


def render_paired(left_items, left_rep, right_items, right_rep,
                  lo, hi, config, out_path, left_label="1100", right_label="1210"):
    """同点 1100/1210 配对：上叠加、下差值；任一侧无有效谱则不画伪图。"""
    out_path = str(out_path)
    state = _state()
    with render_context(state):
        x1, y1 = _paired_curve(left_items, left_rep, lo, hi, config)
        x2, y2 = _paired_curve(right_items, right_rep, lo, hi, config)
        fig_w, _fig_h = figure_size_for_renderer(PX_W, PX_W, state)
        fig, (ax_top, ax_bottom) = plt.subplots(
            2, 1, figsize=(fig_w, fig_w * 0.62),
            dpi=state.value("dpi", DPI) if state else DPI, facecolor="white",
            sharex=True, gridspec_kw={"height_ratios": [2, 1]})
        fig.subplots_adjust(left=AX_L, right=AX_R, top=0.94, bottom=0.12, hspace=0.10)
        if x1 is not None and x2 is not None:
            grid = np.union1d(x1, x2)
            a = np.interp(grid, x1, y1)
            b = np.interp(grid, x2, y2)
            ax_top.plot(grid, a, color=_curve_color(0, state), lw=1.2, label=left_label)
            ax_top.plot(grid, b, color=_curve_color(1, state), lw=1.2, label=right_label)
            ax_bottom.plot(grid, b - a, color="#222222", lw=1.0)
            ax_bottom.axhline(0.0, color=BLACK, lw=0.8)
            legend = ax_top.legend(loc="upper right", frameon=False, fontsize=FS,
                                   prop={"family": _title_font(state)})
            for text in legend.get_texts():
                text.set_color(_legend_text_color(state))
        else:
            for axis in (ax_top, ax_bottom):
                axis.text(0.5, 0.5, "No valid spectrum on one or both sides",
                          transform=axis.transAxes, ha="center", va="center",
                          fontsize=FS, color="#a00", fontproperties=_title_font(state))
        axis_fs = state.value("axis_title_font_size_pt", FS) if state else FS
        tick_fs = state.value("tick_font_size_pt", FS * 0.8) if state else FS * 0.8
        ax_top.set_ylabel("norm." if config.normalize else "CCD cts",
                          fontproperties=_title_font(state), fontsize=axis_fs)
        ax_bottom.set_ylabel("norm. diff." if config.normalize else "diff.",
                             fontproperties=_title_font(state), fontsize=axis_fs)
        ax_bottom.set_xlabel("rel. 1/cm", fontproperties=_title_font(state), fontsize=axis_fs)
        ax_top.set_title("同点跨组对比（同口径代表谱）",
                         fontproperties=_title_font(state),
                         fontsize=state.value("figure_title_font_size_pt", FS) if state else FS)
        for axis in (ax_top, ax_bottom):
            for spine in axis.spines.values():
                spine.set_linewidth(1.0)
                spine.set_color(BLACK)
            axis.tick_params(labelsize=tick_fs)
        ax_bottom.set_xlim(lo, hi)
        save_figure(fig, out_path, compress_level=6, state=state)
        plt.close(fig)
