# -*- coding: utf-8 -*-
"""Raman spectra plotter.

Reads two-column .txt files (rel. 1/cm, CCD cts) from a data folder, plots the
requested wavenumber window in the house style, and labels every peak whose
height above baseline clears a threshold.

Peak height is defined as

    H = I_max - I_baseline

where I_max is the measured intensity at the peak maximum and I_baseline is the
estimated background under it, taken as the higher of the two local minima that
flank the peak (the saddle points of the profile). This is an estimate from the
data, not an instrument baseline measurement.

Usage:
    python plot_raman.py --xmin 500 --xmax 1000 --height 30
    python plot_raman.py --xmin 200 --xmax 1200 --height 80 --src data --out out
    python plot_raman.py --montage --src data
    python plot_raman.py --montage montage.xlsx --src data
"""
import argparse
import concurrent.futures as cf
import csv
import glob
import json
import os
import re
import sys
import time
import warnings

try:
    import numpy as np
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.ticker import MaxNLocator, MultipleLocator
    from matplotlib.transforms import blended_transform_factory
    from matplotlib import font_manager
except ImportError as exc:
    # 依赖检查放在这里而不是 bat 里: 单独跑一次 python -c "import numpy,
    # matplotlib" 要多付一个解释器启动 + 全部导入 (~1 s), 而本脚本反正要
    # 导入它们, 缺了直接报清楚缺哪个就行。
    sys.stderr.write("ERROR: 缺少依赖包 %s\n请执行:\n  \"%s\" -m pip install "
                     "numpy matplotlib openpyxl\n" % (exc.name, sys.executable))
    raise SystemExit(1)

# ---------------------------------------------------------------- house style
# Canvas and layout were measured off the reference figure: 2048x1024 px with
# the frame at x 83..2043 and y 3..944.
PX_W, PX_H = 2048, 1024
DPI = 200
FIG_W, FIG_H = PX_W / DPI, PX_H / DPI

AX_L = 83.5 / 2048.0
AX_R = 2042.5 / 2048.0
AX_B = 1 - 943.0 / 1024.0
AX_T = 1 - 4.0 / 1024.0

FS = 13.0

# Isolated mode (-I) removes this script's directory from sys.path, so insert
# it explicitly before importing the local style adapter.
_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

try:
    from _style_resolve import (
        get_current as _style_current,
        render_context as _render_context,
        record_audit as _record_audit,
    )
except ImportError:  # pragma: no cover - helper ships with the P3 patch
    def _style_current():
        try:
            from _style_resolve import get_current
            return get_current()
        except ImportError:
            return None

    def _record_audit(view, audit):
        try:
            from _style_resolve import record_audit
            record_audit(view, audit)
        except ImportError:
            pass

    @__import__("contextlib").contextmanager
    def _render_context(state, font_fallback=None):
        yield None

LW_FRAME = 1.08
LW_CURVE = 0.42
TICK_LEN = 8.6
RED = (1.0, 0.0, 0.0)
BLACK = (0.0, 0.0, 0.0)

XL_POS = (0.51900, 0.01306)   # "rel. 1/cm" ink centre, figure fraction
YL_POS = (0.01110, 0.53300)   # "CCD cts" ink centre, figure fraction
YTICK_X = 0.0276              # centre of the rotated y tick labels

PAD_TEXT = 0.114              # label bottom, in fractions of the y-span above the peak
STEM_LO, STEM_HI = 0.038, 0.100

FIT_WIN = 30.0                # +- window for the peak-centre fit, cm-1
BASE_WIN = 60.0               # +- window for the baseline search, cm-1
MERGE_DX = 15.0               # maxima closer than this are one peak
MAX_LABELS = 10
# 激光线（瑞利散射）漏光：0 cm-1 附近那条又尖又高的线不是拉曼峰。排除以
# zero_at（校正后的激光线位置）为中心、半宽 ZERO_GUARD cm-1 的区间。
# 半宽取 50：144 cm-1 的最低真带在区外，不会被误伤；50-76 cm-1 的滤光片截止边
# 台阶顶仍按峰标注（读数时记得那是仪器边）。
# 设 0 可关闭排除。
ZERO_GUARD = 50.0

# 峰宽下限（采样点数，半高宽）：真实拉曼带受仪器分辨率限制，半高宽至少跨
# 2 个采样点；宇宙线/坏点只有一个点，平滑后永远到不了半高，计数为 0。
# 设 0 关闭这条判据。
MIN_WIDTH_PTS = 2

# 自适应峰高阈值: thr = max(AUTO_K_SIGMA * 噪声σ, AUTO_PEAK_RATIO * 最强峰H)。
# 噪声下限压掉随机毛刺(弱信号谱靠它兜底), 相对主峰比例压掉高动态谱里的中等
# 杂散峰。σ 用差分 MAD 稳健估计。
# k 为什么是 5.5：H 的基线取 ±60 cm-1 内两侧极小值中较高的那个，在纯噪声谱上
# 这个基线天然比局部电平低 1-1.5σ，所以表观 H/σ 并不是真显著性。124 条实测谱
# 上取"没有任何真实带"的 1200 cm-1 以上区间统计 H/σ：中位数 3.6、90 分位 4.8、
# 最大 7.1。取 5.5 后 124 条谱在该区间只剩 0 个标签，而三个真带（144/566/762）
# 全部保留；取 2.5 时同样的数据会冒出 281 个标签，86% 落在 1200 cm-1 以上。
AUTO_K_SIGMA = 5.5
AUTO_PEAK_RATIO = 0.011


def _style_for_render():
    return _style_current()


def _style_font(state, field=None):
    if state is None:
        return FONT
    configured = state.value(field or "font", None)
    return configured or FONT


def _style_color(state, color):
    if state is not None and state.uses("legend_text_color"):
        raw = state.value("legend_text_color", None)
        if isinstance(raw, str) and raw.startswith("#"):
            return tuple(int(raw[i:i + 2], 16) / 255.0 for i in (1, 3, 5))
    return color


def _apply_grid(ax, state):
    if state is not None and state.uses("grid_enabled") and state.value("grid_enabled", False):
        color = state.value("grid_color", "#D9D9D9")
        ax.grid(True, color=color, linewidth=0.6, alpha=0.7)
        ax.set_axisbelow(True)


def _legend_fontfamily(labels, state=None):
    if state is None:
        return FONT if all(str(s).isascii() for s in labels) else (CJK_FONT or FONT)
    configured = _style_font(state)
    if configured != FONT or state.uses("font"):
        return configured
    return FONT if all(str(s).isascii() for s in labels) else (CJK_FONT or FONT)


def _legend_kwargs(ax, handles, labels, state, default_loc, default_font,
                   default_color=BLACK, inside_kw=None, outside_kw=None,
                   outside_override=None, **extra_kw):
    style = state.legend(default_loc, default_font, default_color) if state else {
        "loc": default_loc, "fontsize": default_font, "color": default_color,
        "outside": False, "bbox": None,
    }
    if outside_override is not None:
        style["outside"] = bool(outside_override)
        style["bbox"] = (1.02, 1.0) if outside_override else None
        if outside_override:
            style["loc"] = "upper left"
    kw = dict(frameon=False, fontsize=style["fontsize"],
              prop={"family": _legend_fontfamily(labels, state)})
    kw.update(extra_kw)
    if style["outside"]:
        kw.pop("loc", None)
        kw["loc"] = "upper left"
    kw.update(inside_kw or {})
    if style["outside"]:
        kw.update(outside_kw or {})
        kw["bbox_to_anchor"] = style["bbox"]
    legend = ax.legend(handles, labels, **kw)
    for text in legend.get_texts():
        text.set_color(_style_color(state, style["color"]))
    return legend


def _figure_dpi(state=None):
    return int(state.value("dpi", DPI) if state else DPI)


def _figure_size(width_px, height_px, state=None):
    dpi = _figure_dpi(state)
    return width_px / float(dpi), height_px / float(dpi)


def _save_dpi(fig, state=None):
    return int(state.value("dpi", fig.dpi) if state else fig.dpi)


def pick_font():
    names = {f.name for f in font_manager.fontManager.ttflist}
    for name in ("Arial", "Helvetica", "Liberation Sans", "DejaVu Sans"):
        if name in names:
            return name
    return "DejaVu Sans"


def pick_cjk_font():
    """A font that actually has CJK glyphs, for user-supplied curve labels."""
    names = {f.name for f in font_manager.fontManager.ttflist}
    for name in ("Microsoft YaHei", "Noto Sans SC", "SimHei", "DengXian",
                 "WenQuanYi Micro Hei", "Microsoft JhengHei"):
        if name in names:
            return name
    return None


FONT = pick_font()
CJK_FONT = pick_cjk_font()
plt.rcParams["font.family"] = FONT
plt.rcParams["axes.unicode_minus"] = False


# ------------------------------------------------------------------ analysis
def smooth(y, k=5):
    if k <= 1 or len(y) < k:
        return y
    pad = k // 2
    yp = np.r_[np.full(pad, y[0]), y, np.full(pad, y[-1])]
    return np.convolve(yp, np.ones(k) / k, mode="same")[pad:pad + len(y)]


def local_maxima(ys):
    return [i for i in range(2, len(ys) - 2)
            if ys[i] >= ys[i - 1] and ys[i] > ys[i + 1]
            and ys[i] > ys[i - 2] and ys[i] >= ys[i + 2]]


def baseline_under(x, ys, i, win=BASE_WIN):
    """I_baseline: the higher of the two local minima flanking the peak."""
    lo = int(np.searchsorted(x, x[i] - win, side="left"))
    hi = int(np.searchsorted(x, x[i] + win, side="right"))
    left = ys[lo:i + 1]
    right = ys[i:hi]
    lmin = float(left.min()) if left.size else float(ys[i])
    rmin = float(right.min()) if right.size else float(ys[i])
    return max(lmin, rmin)


def gauss_fit(x, y, mu0, s0):
    """Gaussian on a linear background: A*exp(-(x-mu)^2/2s^2) + b + c*(x-mu)."""
    p = np.array([y.max() - y.min(), mu0, s0, y.min(), 0.0], float)
    for _ in range(500):
        A, mu, s, b, c = p
        s = abs(s) + 1e-6
        e = np.exp(-(x - mu) ** 2 / (2 * s * s))
        r = y - (A * e + b + c * (x - mu))
        J = np.column_stack([e, A * e * (x - mu) / s ** 2,
                             A * e * (x - mu) ** 2 / s ** 3,
                             np.ones_like(x), (x - mu)])
        try:
            dp = np.linalg.lstsq(J, r, rcond=None)[0]
        except Exception:
            break
        p = p + 0.3 * dp
        if np.max(np.abs(dp)) < 1e-10:
            break
    return p


def parabolic_center(x, ys, i):
    if i < 1 or i >= len(x) - 1:
        return x[i]
    y1, y2, y3 = ys[i - 1], ys[i], ys[i + 1]
    d = y1 - 2 * y2 + y3
    if d == 0:
        return x[i]
    return x[i] + 0.5 * (x[i + 1] - x[i - 1]) * (y1 - y3) / (2 * d)


def peak_center(x, y, ys, i):
    """Gaussian + linear-background fit over +-FIT_WIN, else a 3-point parabola."""
    w = FIT_WIN
    m = (x >= x[i] - w) & (x <= x[i] + w)
    if m.sum() < 6:
        return parabolic_center(x, ys, i)
    p = gauss_fit(x[m], y[m], x[i], max(2.0, w / 3.0))
    mu = p[1]
    if not np.isfinite(mu) or abs(mu - x[i]) > 0.5 * w:
        return parabolic_center(x, ys, i)
    return mu


def noise_sigma(y):
    """用差分的中位数绝对偏差稳健估计噪声标准差。

    白噪声下 diff 的 MAD*1.4826 ≈ sigma*sqrt(2), 故再除以 sqrt(2)。
    MAD 抗异常值, 尖峰和基线漂移不会把它拉高。读原始 y (非平滑) 更准。
    """
    d = np.diff(y)
    med = np.median(d)
    return float(1.4826 * np.median(np.abs(d - med)) / np.sqrt(2.0))


def auto_threshold(x, y, k_sigma=AUTO_K_SIGMA, ratio=AUTO_PEAK_RATIO,
                   zero_at=0.0, zero_guard=ZERO_GUARD):
    """为一条谱算自适应峰高阈值: max(k_sigma*σ, ratio*最强峰H)。

    两条约束缺一不可:
      - 噪声下限 k_sigma*σ 让弱信号谱也有一个统计下限, 不至于把随机毛刺当峰;
      - 相对主峰比例 ratio*H_max 在高动态范围的谱上自动抬高阈值, 压掉中等
        杂散峰 —— 这是固定噪声倍数做不到的 (最弱真峰可能比杂峰还矮, 但它们
        与主峰的强度比稳定)。
    σ 用 noise_sigma() 稳健估计; 最强峰 H 用与 find_peaks 一致的
    baseline_under 定义在排除激光线后的局部极大里取。
    返回 (阈值, σ, 最强峰H); 没有候选峰时退回 k_sigma*σ。
    """
    ys = smooth(y)
    sig = noise_sigma(y)
    hs = []
    for i in local_maxima(ys):
        if zero_guard and abs(x[i] - zero_at) <= zero_guard:
            continue
        hs.append(float(y[i]) - baseline_under(x, ys, i))
    hmax = max(hs) if hs else 0.0
    return max(k_sigma * sig, ratio * hmax), sig, hmax


def half_width_pts(ys, i, base, h):
    """半高宽的采样点数：平滑曲线上高于 base + h/2 的连续点数。

    用平滑曲线量宽度、用原始采样点的值量高度，是刻意的：一个宇宙线尖峰
    平滑后只剩 h/5 高的鼓包，永远到不了原始 h 的一半，宽度记为 0；真实带
    半高宽跨 4-6 个点，读出来就是 4-6。两者一对比就能把单点尖峰挑出来。
    """
    if h <= 0:
        return 0
    half = base + 0.5 * h
    n = len(ys)
    l = i
    while l > 0 and ys[l] > half:
        l -= 1
    r = i
    while r < n - 1 and ys[r] > half:
        r += 1
    return r - l


def find_peaks(x, y, ys, h_min, max_labels=MAX_LABELS,
               zero_at=0.0, zero_guard=ZERO_GUARD, min_width=MIN_WIDTH_PTS):
    """Peaks whose height above baseline H = I_max - I_baseline clears h_min.

    max_labels keeps the tallest few, so a crowded plot labels the peaks that
    matter instead of the leftmost ones.

    zero_at / zero_guard 排除激光线（瑞利散射）漏光和滤光片截止边造成的假峰：
    0 cm-1 附近那个又尖又高的台阶不是拉曼峰。zero_at 是激光线所在的波数（单
    谱模式校正后等于 shift，堆叠模式为 0），zero_guard 是排除半宽；用 0 关闭。

    min_width 是半高宽下限（采样点数），挡掉宇宙线/坏点这类只有一个点的尖峰
    ——它们的 H 来自单个点，平滑后的半高宽是 0。真实带受仪器分辨率限制，半高
    宽至少跨 2 个点；用 0 关闭。
    """
    found = []
    for i in local_maxima(ys):
        # 激光线漏光/滤光片截止边：落在排除区内的局部极大直接丢掉，不做拟合
        if zero_guard and abs(x[i] - zero_at) <= zero_guard:
            continue
        base = baseline_under(x, ys, i)
        h = float(y[i]) - base
        if h >= h_min:
            if min_width and half_width_pts(ys, i, base, h) < min_width:
                continue
            found.append((h, i, base))
    if not found:
        return []
    # one label per feature
    found.sort(key=lambda t: -t[0])
    kept = []
    for h, i, base in found:
        if all(abs(x[i] - x[j]) > MERGE_DX for _, j, _ in kept):
            kept.append((h, i, base))
    kept.sort(key=lambda t: x[t[1]])
    # max_labels=None 表示保留全部分析峰；None 只供定量比较使用，既有
    # 单谱/堆叠调用的默认整数上限不变。
    if max_labels is not None and len(kept) > max_labels:
        # 超出上限时按峰高筛，不是按横轴位置截断
        tall = sorted(kept, key=lambda t: -t[0])[:max_labels]
        kept = sorted(tall, key=lambda t: x[t[1]])
    return kept


# -------------------------------------------------------------------- figure
def label_peaks(ax, fig, ax_rect, lo, hi, color, fs, items,
                pad, stem_lo, stem_hi, step_up, levels=3, state=None):
    """Leader line + value above each peak, shared by both figure types.

    items: [(centre, y at the peak), ...] already sorted left to right.

    无样式配置（state is None）时沿用原始字宽估算与错层算法，保证 legacy 出图
    像素不变；有样式配置时（P3.3–P3.5）先用 ``get_window_extent(renderer)``
    量出标签在数据坐标下的真实边界，再按错层依次避让：同一档内仍与已放标签
    横向相撞才升到下一档；各档都放不下的标签不再上图（导出峰表不受影响），
    计入 ``dropped``。边界峰按真实边界改向内对齐，标签与引线保持 ``clip_on``，
    不靠关闭裁剪把文字放出画布。

    Returns an audit dict ``{requested, kept, dropped}``.
    """
    audit = {"requested": len(items), "kept": 0, "dropped": 0,
             "font_pt": round(float(fs), 3)}
    if not items:
        return audit
    label_color = _style_color(state, color)
    label_font = _style_font(state)
    stem_lw = state.value("line_width_pt", LW_CURVE) if state else LW_CURVE

    if state is None:
        # Legacy estimate path: keep the pre-P3 spacing/align decision byte-for-byte.
        fig_w, fig_h = fig.get_size_inches()
        ax_w_pt = ax_rect[2] * fig_w * 72.0
        text_w_pt = 0.62 * fs * 6.0               # "1281.79"
        min_dx = text_w_pt / ax_w_pt * (hi - lo) * 1.20
        last_x, level = None, 0
        for c, yp in items:
            if last_x is not None and c - last_x < min_dx:
                level = (level + 1) % levels
            else:
                level = 0
            last_x = c
            ha = "center"
            if c - lo < 0.5 * min_dx:
                ha = "left"
            elif hi - c < 0.5 * min_dx:
                ha = "right"
            ax.plot([c, c], [yp + stem_lo, yp + stem_hi], color=label_color,
                    lw=stem_lw, solid_capstyle="butt", zorder=3, clip_on=True)
            ax.text(c, yp + pad + level * step_up, "%.2f" % c,
                    color=label_color, fontsize=fs, fontfamily=label_font,
                    ha=ha, va="bottom", zorder=4, clip_on=True)
            audit["kept"] += 1
        return audit

    # Styled path: real measured extents, tiered avoidance, overflow dropped.
    try:
        fig.canvas.draw()
        renderer = fig.canvas.get_renderer()
    except Exception:
        renderer = None
    trans_inv = ax.transData.inverted() if renderer is not None else None

    def measure(text_obj):
        if renderer is None:
            half = 0.62 * fs * 6.0 / 2.0
            xc = text_obj.get_position()[0]
            return xc - half, xc + half
        bbox = text_obj.get_window_extent(renderer=renderer)
        (x0, _), (x1, _) = trans_inv.transform(
            [(bbox.x0, bbox.y0), (bbox.x1, bbox.y1)])
        return x0, x1

    placed = {tier: [] for tier in range(levels)}
    edge_frac = 0.06 * (hi - lo)

    for c, yp in items:
        text = "%.2f" % c
        chosen = None
        for tier in range(levels):
            y_text = yp + pad + tier * step_up
            ha = "left" if c - lo < edge_frac else (
                "right" if hi - c < edge_frac else "center")
            t = ax.text(c, y_text, text, color=label_color, fontsize=fs,
                        fontfamily=label_font, ha=ha, va="bottom", zorder=4,
                        clip_on=True)
            x0, x1 = measure(t)
            if x0 < lo or x1 > hi:
                inward = "left" if c < (lo + hi) / 2 else "right"
                if inward != ha:
                    t.set_ha(inward)
                    x0, x1 = measure(t)
            clash = any(not (x1 < px0 or x0 > px1) for px0, px1 in placed[tier])
            if not clash:
                chosen = (tier, t, (x0, x1))
                break
            t.remove()
        if chosen is None:
            audit["dropped"] += 1
            continue
        tier, kept_text, box = chosen
        placed[tier].append(box)
        audit["kept"] += 1
        ax.plot([c, c], [yp + stem_lo, yp + stem_hi], color=label_color,
                lw=stem_lw, solid_capstyle="butt", zorder=3, clip_on=True)
    return audit


def style_axes(ax, fig, lo, hi, y_numbers=True, y_ticks=True,
               ytick_x=YTICK_X, xl_pos=XL_POS, state=None):
    """House-style frame, ticks and axis labels. The caller sets the y limits."""
    ax.set_xlim(lo, hi)

    span_x = hi - lo
    step = 100.0 if span_x <= 1200 else (200.0 if span_x <= 3000 else 300.0)
    ax.xaxis.set_major_locator(MultipleLocator(step))
    ax.yaxis.set_major_locator(MaxNLocator(nbins=6, steps=[1, 2, 2.5, 3, 5, 10]))

    frame_lw = state.value("axis_line_width_pt", LW_FRAME) if state else LW_FRAME
    text_color = _style_color(state, BLACK)
    axis_font = _style_font(state)
    tick_fs = state.value("tick_font_size_pt", FS) if state else FS
    for sp in ax.spines.values():
        sp.set_linewidth(frame_lw)
        sp.set_color(text_color)

    ax.tick_params(axis="x", which="major", direction="inout", length=TICK_LEN,
                   width=frame_lw, color=text_color, labelsize=tick_fs, pad=2.0,
                   top=False, bottom=True)
    ax.tick_params(axis="y", which="major", direction="inout", length=TICK_LEN,
                   width=frame_lw, color=text_color, labelleft=False,
                   right=False, left=y_ticks)
    # 刻度标签的字体和颜色由 rcParams 统一给（font.family 已是 FONT，刻度默认
    # 黑色），不必逐个取回标签对象：get_xticklabels() 会为每个标签重新量一次
    # 字宽，26 张图累计多花约 0.5 s。
    # 只有当刻度正好落在区间端点上时才需要内缩对齐，端点位置直接算，不取标签。
    for val, ha in ((lo, "left"), (hi, "right")):
        if abs(val / step - round(val / step)) > 1e-6:
            continue                     # 端点不是整数刻度，没有标签要挪
        for lab in ax.get_xticklabels():
            try:
                tv = float(lab.get_position()[0])
            except Exception:
                continue
            if abs(tv - val) < step * 1e-6:
                lab.set_ha(ha)
                break

    # y tick labels are drawn by hand: matplotlib measures the unrotated box for
    # rotated ticks, which puts them on the wrong pixels
    if y_numbers:
        ylo, yhi = ax.get_ylim()
        ytrans = blended_transform_factory(fig.transFigure, ax.transData)
        for val in ax.get_yticks():
            if not (ylo <= val <= yhi):
                continue
            ax.text(ytick_x, val, "%d" % round(val), transform=ytrans, rotation=90,
                    rotation_mode="anchor", ha="center", va="center",
                    fontsize=tick_fs, fontfamily=axis_font, color=text_color,
                    zorder=3)

    axis_fs = state.value("axis_title_font_size_pt", FS) if state else FS
    ax.set_xlabel("rel. 1/cm", fontsize=axis_fs, fontfamily=axis_font,
                  color=text_color, labelpad=0, ha="center", va="center",
                  rotation_mode="anchor")
    ax.set_ylabel("CCD cts", fontsize=axis_fs, fontfamily=axis_font,
                  color=text_color, labelpad=0, ha="center", va="center",
                  rotation_mode="anchor")
    ax.xaxis.set_label_coords(xl_pos[0], xl_pos[1], transform=fig.transFigure)
    ax.yaxis.set_label_coords(YL_POS[0], YL_POS[1], transform=fig.transFigure)
    _apply_grid(ax, state)


def render(x, y, peaks, out_path, xlim=None, centers=None, normalize=False,
           state=None):
    """centers: 峰位, 由调用方算好传进来; 不给就自己算 (会重复做高斯拟合)."""
    state = _style_for_render() if state is None else state
    if state is not None:
        with _render_context(state):
            return _render_impl(x, y, peaks, out_path, xlim, centers, normalize, state)
    return _render_impl(x, y, peaks, out_path, xlim, centers, normalize, state)


def _render_impl(x, y, peaks, out_path, xlim, centers, normalize, state):
    if normalize:
        # 单图跟着 Excel 的 normalize 走, 同一个文件的两张图纵轴才对得上
        span = float(y.max() - y.min())
        y = (y - y.min()) / (span if span else 1.0)
    ymin, ymax = float(y.min()), float(y.max())
    span = max(ymax - ymin, 1e-9)

    fig = plt.figure(figsize=_figure_size(PX_W, PX_H, state),
                     dpi=_figure_dpi(state), facecolor="white")
    rect = [AX_L, AX_B, AX_R - AX_L, AX_T - AX_B]
    ax = fig.add_axes(rect)

    ax.plot(x, y, color=_style_color(state, RED),
            lw=state.value("line_width_pt", LW_CURVE) if state else LW_CURVE,
            solid_joinstyle="miter",
            solid_capstyle="butt", antialiased=False, zorder=2)

    # Pin the axis to the requested window rather than the data extent: the first
    # and last samples rarely land exactly on the limits, and letting them set the
    # range pushes the boundary tick labels out of view.
    # 单边 xlim: 空的那端回退到数据边界
    if xlim is None:
        lo, hi = x[0], x[-1]
    else:
        lo = float(xlim[0]) if xlim[0] is not None else float(x[0])
        hi = float(xlim[1]) if xlim[1] is not None else float(x[-1])
    ax.set_ylim(ymin - 0.02 * span, ymax + 0.20 * span)
    style_axes(ax, fig, lo, hi, y_numbers=not normalize,
               y_ticks=not normalize, state=state)
    if normalize:
        ax.set_ylabel("norm.", fontsize=state.value("axis_title_font_size_pt", FS)
                      if state else FS, fontfamily=_style_font(state),
                      color=_style_color(state, BLACK),
                      labelpad=0, ha="center", va="center", rotation_mode="anchor")
        ax.yaxis.set_label_coords(YL_POS[0], YL_POS[1], transform=fig.transFigure)

    if centers is None:
        ys = smooth(y)
        centers = [peak_center(x, y, ys, i) for _, i, _ in peaks]
    items = sorted((centers[k], float(y[i])) for k, (_, i, _) in enumerate(peaks))
    peak_font, peak_min = state.peak_sizes(FS, 8.0) if state else (FS, 8.0)
    _record_audit("single", label_peaks(
        ax, fig, rect, lo, hi, _style_color(state, RED), peak_font, items,
        pad=PAD_TEXT * span, stem_lo=STEM_LO * span,
        stem_hi=STEM_HI * span, step_up=0.14 * span, state=state))

    save_figure(fig, out_path, state=state)
    plt.close(fig)


# ------------------------------------------------------------------- stacked
STACK_COLORS = ["#c0392b", "#2b5fa8", "#2e7d32", "#8e44ad",
                "#c47c10", "#12776a", "#7f8c8d", "#ad1457"]

# stack.xlsx 的表头写给人看：全中文，带 0/1 的列顺便把取值提示挂在括号里。
# 读表时统一还原成下面这些键，所以列顺序、中英文表头都不影响。
STACK_HEADERS = ["文件", "图例名称", "归一化(0/1)", "标注峰位(0/1)",
                 "峰高阈值", "纵向偏移", "区间下限", "区间上限"]
STACK_KEYS = ["file", "label", "normalize", "peaks", "height", "offset",
              "xmin", "xmax"]
HEADER_ALIASES = {
    "文件": "file", "文件名": "file", "file": "file",
    "图例": "label", "图例名称": "label", "名称": "label", "label": "label",
    "归一化": "normalize", "normalize": "normalize",
    "标注峰位": "peaks", "峰位": "peaks", "peaks": "peaks",
    "峰高阈值": "height", "峰高": "height", "阈值": "height", "height": "height",
    "纵向偏移": "offset", "偏移": "offset", "offset": "offset",
    "区间下限": "xmin", "起点": "xmin", "xmin": "xmin",
    "区间上限": "xmax", "终点": "xmax", "xmax": "xmax",
}


def norm_header(name):
    """表头 -> 键：去掉 (0/1) 这类提示和空白，再查中英文别名。

    认不出的原样返回，所以拼错的列名不会悄悄匹配到别的列。
    """
    s = "" if name is None else str(name)
    s = re.sub(r"[(（][^)）]*[)）]", "", s)
    s = s.replace(" ", "").replace("\u3000", "").strip().lower()
    return HEADER_ALIASES.get(s, s)


def warn_if_excel_open(path):
    """Excel 打开工作簿时会生成 ~$ 锁文件；读取仍会成功，但读的是磁盘上已保存的版本。"""
    folder, name = os.path.split(os.path.abspath(path))
    lock = os.path.join(folder, "~$" + name)
    if os.path.exists(lock):
        print("提示：%s 正在 Excel 中打开；本次读取磁盘上已保存的版本，"
              "Excel 里未保存的修改不会生效。建议保存并关闭后重跑。" % name,
              file=sys.stderr)


def load_stack(path):
    """Read the stack workbook.

    Only the first sheet is read; the header row names the columns, so their
    order does not matter. Headers may be written in Chinese or carry a value
    hint like "normalize(0/1)" - norm_header maps them back to these keys:
        file       txt file name in data\\ (required; .txt may be omitted)
        label      text drawn in the legend; "|" breaks the line, empty = file stem
        normalize  1/0 - scale this curve to its own 0..1 range
        offset     vertical offset; empty = automatic spacing
        peaks      1/0 - label this curve's peak positions
        height     peak threshold H, counts on the raw data; empty = --height
        xmin/xmax  optional shared axis window; either side may be left empty
                   (that side falls back to the data boundary); both empty = full range
    Blank rows and rows whose first cell starts with # are ignored.
    """
    try:
        import openpyxl
    except ImportError:
        raise ValueError("reading stack.xlsx needs openpyxl: "
                         "python -m pip install openpyxl")
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    try:
        header, rows = None, []
        window = [None, None]
        for raw in wb.worksheets[0].iter_rows(values_only=True):
            cells = ["" if c is None else str(c).strip() for c in raw]
            if not any(cells):
                continue
            if header is None:
                header = [norm_header(c) for c in cells]
                idx = {n: i for i, n in enumerate(header) if n}
                continue
            if cells[0].startswith("#"):
                continue
            get = lambda name: (cells[idx[name]]
                                if name in idx and idx[name] < len(cells) else "")
            name = get("file")
            if not name:
                continue
            for k, col in enumerate(("xmin", "xmax")):
                raw_v = get(col)
                if raw_v and window[k] is None:
                    window[k] = float(raw_v)
            raw_off = get("offset")
            raw_h = get("height")
            raw_pk = get("peaks").lower()
            rows.append({
                "file": name,
                "label": get("label"),
                "normalize": get("normalize").lower()
                             in ("1", "1.0", "y", "yes", "true", "是"),
                "offset": float(raw_off) if raw_off else None,
                # 没有 peaks 列或留空时默认标峰: 堆叠图不标峰反而更奇怪
                "peaks": raw_pk not in ("0", "0.0", "n", "no", "false", "否"),
                "height": float(raw_h) if raw_h else None,
            })
    finally:
        wb.close()
    if not rows:
        raise ValueError("no data rows in %s" % path)
    if len({r["normalize"] for r in rows}) > 1:
        # 归一化和原始强度混在一张图里，弱的谱会被压成一条线，没法比
        raise ValueError("normalize must be the same (all 1 or all 0) for every "
                         "row in %s" % path)
    # 允许只填一端: 空的那端在切窗/画轴时自动取数据边界, 不必两端都填。
    # 两端都空时返回 None, 沿用"整段数据"的语义。
    if window[0] is None and window[1] is None:
        return rows, None
    return rows, (window[0], window[1])


def resolve_src(src, name):
    """Excel 里可以只写文件名, 省略 .txt; 也允许绝对路径."""
    path = name if os.path.isabs(name) else os.path.join(src, name)
    if not os.path.exists(path) and not path.lower().endswith(".txt"):
        path += ".txt"
    return path


def render_stack(rows, det, out_path, xlim=None, state=None):
    """Draw every row on one axis, each curve offset above the previous one.

    det comes from render_one: the windowed data and every detected peak, so the
    per-file single figures already used the same load and the same detection.
    Peak detection ran on the raw counts (before normalisation) so the height
    threshold keeps its "counts" meaning; the label is placed at the
    offset+normalised position of the same point.
    """
    state = _style_for_render() if state is None else state
    if state is not None:
        with _render_context(state):
            return _render_stack_impl(rows, det, out_path, xlim, state)
    return _render_stack_impl(rows, det, out_path, xlim, state)


def _render_stack_impl(rows, det, out_path, xlim, state):
    curves = []
    for r, d in zip(rows, det):
        y = d["y"]
        y_raw = y
        if r["normalize"]:
            # 0..1 per curve, so every sample keeps the same visual weight
            span = float(y.max() - y.min())
            y = (y - y.min()) / (span if span else 1.0)
        curves.append((r, d["path"], d["x"], y, y_raw))

    # 单边 xlim: 空的那端用数据边界补齐
    data_lo = min(c[2].min() for c in curves)
    data_hi = max(c[2].max() for c in curves)
    if xlim is None:
        lo, hi = data_lo, data_hi
    else:
        lo = float(xlim[0]) if xlim[0] is not None else data_lo
        hi = float(xlim[1]) if xlim[1] is not None else data_hi

    spans = [float(y.max() - y.min()) or 1.0 for _, _, _, y, _ in curves]
    # 要标峰位时留出"峰顶到上一条谱基线"的空间，否则标签会被上一条谱的峰穿过
    gap_ratio = 0.75 if any(r["peaks"] for r in rows) else 0.35
    gap = gap_ratio * max(spans)
    offs, top = [], 0.0
    for r, sp in zip(rows, spans):
        off = r["offset"] if r["offset"] is not None else top
        offs.append(off)
        top = off + sp + gap

    y0 = min(o + float(y.min()) for o, (_, _, _, y, _) in zip(offs, curves))
    y1 = max(o + float(y.max()) for o, (_, _, _, y, _) in zip(offs, curves))
    span_y = max(y1 - y0, 1e-9)

    n = len(curves)
    # 谱越多画布越高：固定的 1024 px 塞十几条谱，标注必然糊成一片
    dpi = _figure_dpi(state)
    px_h = max(PX_H, 300 + 62 * n)
    fig_h = px_h / float(dpi)
    # 默认图例移到坐标轴外右侧并预留带宽，避免平直尾段穿过图例文字；
    # 只有用户在样式表里显式指定 legend_location（如 upper right 框内）才跟随。
    legend_out = True
    if state and state.uses("legend_location"):
        legend_out = state.legend("upper right")["outside"]

    leg_font = (state.value("legend_font_size_pt", FS) if state else FS)
    if n > 10 and not (state and state.uses("legend_font_size_pt")):
        leg_font = FS * 0.85
    labels = []
    for r, (_, path, *_rest) in zip(rows, curves):
        labels.append((r["label"] or
                       os.path.splitext(os.path.basename(path))[0]).replace("|", "\n"))

    fig = plt.figure(figsize=(FIG_W + 2.6, fig_h), dpi=dpi, facecolor="white")
    band_in = 0.0
    if legend_out:
        # 用真实文字边界量最长图例条目，按实测宽度预留固定带宽（不用 tight bbox）。
        from matplotlib.text import Text
        renderer = fig.canvas.get_renderer()
        max_px = 0.0
        for lab in labels:
            probe = Text(0, 0, lab, fontsize=leg_font)
            probe.set_figure(fig)
            max_px = max(max_px, probe.get_window_extent(renderer=renderer).width)
        band_in = max(2.6, max_px / float(dpi) + 0.45)
    fig_w = FIG_W + band_in
    fig.set_size_inches(fig_w, fig_h)
    px_w, px_h = round(fig_w * dpi), round(fig_h * dpi)
    ax_rect = [AX_L * FIG_W / fig_w, AX_B,
               (AX_R - AX_L) * FIG_W / fig_w, AX_T - AX_B]
    ax = fig.add_axes(ax_rect)

    # 标注尺寸全部按"字号折合成数据单位"来定：谱多、画布窄时字自动变小，
    # 间距也跟着字走，不会像固定比例那样在密集排布下压成一团
    ax_h_pt = ax_rect[3] * fig_h * 72.0
    band_pt = ax_h_pt / (n * (1.0 + gap / max(spans)))
    peak_font, peak_min = state.peak_sizes(FS, 8.0) if state else (FS, 8.0)
    fs_peak = max(peak_min, min(peak_font * 0.92, 0.55 * band_pt))
    label_h = fs_peak / ax_h_pt * span_y        # 一行字在 y 方向占多少
    pad = 0.40 * label_h
    stem_lo, stem_hi = 0.15 * label_h, 1.05 * label_h
    step_up = 1.30 * label_h                    # 错层一格的位移
    # 谱多的时候每条只标最高的几个，标满 8 个纯属互相遮挡
    max_labels = 8 if n <= 6 else (5 if n <= 12 else 3)

    lfont = None
    leg_default = dict(frameon=False, handlelength=2.2, handletextpad=0.6,
                       labelspacing=0.5 if n <= 10 else 0.35)

    handles = []
    for k, ((r, path, x, y, y_raw), off) in enumerate(zip(curves, offs)):
        color = state.series_color(k, STACK_COLORS) if state else STACK_COLORS[k % len(STACK_COLORS)]
        ln, = ax.plot(x, y + off, color=color,
                      lw=state.value("line_width_pt", 1.15) if state else 1.15,
                      antialiased=True,
                      solid_capstyle="round", zorder=2)
        handles.append(ln)

        # 峰已经在上一步按文件并行检测过了, 这里只按谱条数截到最高的几个:
        # 谱多时标满 10 个纯属互相遮挡。
        peaks, centers = det[k]["peaks"], det[k]["centers"]
        if peaks:
            idx = np.flatnonzero((x >= lo) & (x <= hi))  # 窗口点的原始下标
            if len(peaks) > max_labels:
                top = sorted(range(len(peaks)), key=lambda q: -peaks[q][0])[:max_labels]
                top.sort(key=lambda q: peaks[q][1])
                peaks = [peaks[q] for q in top]
                centers = [centers[q] for q in top]
            items = sorted((centers[q], float(y[idx[peaks[q][1]]]) + off)
                           for q in range(len(peaks)))
            aud = label_peaks(
                ax, fig, ax_rect, lo, hi, color, fs_peak, items,
                pad=pad, stem_lo=stem_lo, stem_hi=stem_hi,
                step_up=step_up, state=state)
            aud["canvas_px"] = [px_w, px_h]
            aud["canvas_in"] = [round(fig_w, 3), round(fig_h, 3)]
            aud["legend"] = "outside right" if legend_out else "inside upper right"
            aud["legend_font_pt"] = leg_font
            _record_audit("stack", aud)

    ax.set_ylim(y0 - 0.05 * span_y, y1 + 0.12 * span_y)
    # Normalised curves have no counts to report, so the y numbers are dropped
    # instead of showing meaningless offset values.
    y_numbers = not any(r["normalize"] for r in rows)
    # 画布变宽后，轴刻度数字和横轴标题要跟着新位置走，否则会跑到框外
    ytick_x = ax_rect[0] - 0.0055 if legend_out else YTICK_X
    xl_pos = (ax_rect[0] + 0.5 * ax_rect[2], XL_POS[1]) if legend_out else XL_POS
    style_axes(ax, fig, lo, hi, y_numbers=y_numbers, y_ticks=y_numbers,
               ytick_x=ytick_x, xl_pos=xl_pos, state=state)
    axis_fs = state.value("axis_title_font_size_pt", FS) if state else FS
    axis_text = "CCD cts" if y_numbers else "norm."
    ax.set_ylabel(axis_text, fontsize=axis_fs, fontfamily=_style_font(state),
                  color=_style_color(state, BLACK), labelpad=0,
                  ha="center", va="center", rotation_mode="anchor")
    ax.yaxis.set_label_coords(YL_POS[0], YL_POS[1], transform=fig.transFigure)

    # 图例：默认框外右侧（画布已预留带宽）；用户显式指定位置时跟随。
    lfont = _legend_fontfamily(labels, state)
    leg = _legend_kwargs(ax, handles, labels, state,
                         "upper left" if legend_out else "upper right",
                         leg_font,
                         BLACK, inside_kw=dict(borderaxespad=0.35),
                         outside_kw=dict(borderaxespad=0.0),
                         outside_override=legend_out, **leg_default)
    for txt in leg.get_texts():
        txt.set_fontfamily(lfont)
        txt.set_color(_style_color(state, BLACK))

    save_figure(fig, out_path, state=state)
    plt.close(fig)


def save_figure(fig, out_path, attempts=3, compress_level=1, state=None):
    """Write the png through a temp file, retrying a few times.

    Saving straight onto the target is fragile on Windows: an antivirus or sync
    filter can hold the file for a moment and the open() fails with a bare
    OSError. Rendering to a temp file first and swapping it in with os.replace
    keeps a half-written png from ever being left behind, and the retries ride
    out the transient locks.

    compress_level 默认 1: 单谱/堆叠一次出几十张，压缩到 6 每张多花的时间
    叠起来明显; 拼图一次只有十几张、底图又大, 由调用方传 6 换体积。
    """
    tmp = out_path + ".part"
    # compress_level=1: PNG 大一点, 但每张省 ~20 ms (26 张省半秒), 肉眼看不出差别
    pil_kw = {"compress_level": compress_level}
    for n in range(attempts):
        try:
            fig.savefig(tmp, dpi=_save_dpi(fig, state), facecolor="white", format="png",
                        pil_kwargs=pil_kw)
            os.replace(tmp, out_path)
            return
        except OSError:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass
            time.sleep(0.4 * (n + 1))
    # last resort: write straight at the target, so a stuck rename does not cost
    # the figure
    fig.savefig(out_path, dpi=_save_dpi(fig, state), facecolor="white", format="png",
                pil_kwargs=pil_kw)


def natural_key(name):
    """Windows 资源管理器式自然排序：2-1 排在 10-1 前，数字按数值比较。"""
    text = str(name)
    parts = re.split(r"(\d+)", text)
    key = []
    for part in parts:
        if part.isdigit():
            key.append((0, int(part), len(part)))
        else:
            key.append((1, part.casefold()))
    return (key, text.casefold())


def default_out_dir(here, compare=None, stack=None, montage=None,
                    batch_display=None):
    """四种模式默认各用独立子目录，避免互相清理结果。"""
    mode = ("batch_display" if batch_display is not None else
            "montage" if montage is not None else
            "compare" if compare else "stack" if stack else "single")
    return os.path.join(here, "out", mode)


def safe_stem(name):
    """A file stem Windows will accept as a file name."""
    bad = '<>:"/\\|?*'
    stem = "".join("_" if c in bad else c for c in name)
    stem = stem.strip(" .")
    if not stem:
        stem = "untitled"
    reserved = {"CON", "PRN", "AUX", "NUL"}
    reserved |= {"COM%d" % i for i in range(1, 10)}
    reserved |= {"LPT%d" % i for i in range(1, 10)}
    if stem.upper() in reserved:
        stem = "_" + stem
    return stem


# ---------------------------------------------------------------------- main
def load_txt(path):
    a = np.loadtxt(path, comments="#")
    if a.ndim == 1:
        a = a.reshape(1, -1)
    if a.shape[1] < 2:
        raise ValueError("need at least two columns")
    return a[:, 0].astype(float), a[:, 1].astype(float)


def x_extent(path):
    """只读首列取一条谱的波数范围; 比整表 loadtxt 快, 空行/注释直接跳过。"""
    lo = hi = None
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line or line[0] in "#;":
                continue
            try:
                value = float(line.split()[0])
            except (ValueError, IndexError):
                continue
            lo = value if lo is None or value < lo else lo
            hi = value if hi is None or value > hi else hi
    if lo is None or not hi > lo:
        raise ValueError("no numeric wavenumber column")
    return lo, hi


def auto_window(paths):
    """无参数单谱模式的默认窗口: 所有输入的公共波数范围。

    取交集保证每条谱在窗口内都有实测点, 不外推。交集窄到无法出图时退回
    并集, 由调用方按每条谱的实际点数决定是否跳过。
    """
    spans = [x_extent(path) for path in paths]
    lo = max(span[0] for span in spans)
    hi = min(span[1] for span in spans)
    if hi > lo:
        return lo, hi, "intersection"
    return min(span[0] for span in spans), max(span[1] for span in spans), "union"


def write_run_summary(out_dir, payload):
    """把本次实际采用的模式与参数写到 out/run_summary.json, 供复核。"""
    path = os.path.join(out_dir, "run_summary.json")
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(temporary, path)
    return path


def warm():
    """空任务: 让子进程真正导入 numpy/matplotlib。

    start_pool 之前提交 int() 是没用的 —— 子进程解包内置类型不需要 import
    本模块, numpy/matplotlib 要等到第一个真任务才加载。提交本模块的函数才会
    触发那次导入 (~0.4 s), 也就才能和主进程的读表重叠。
    """
    return None


# 每个 worker 都要重新导入一遍 numpy/matplotlib (~0.4 s), 所以不是越多越快:
# 16 核上实测 6 个 1716 ms, 8 个 1734~1856 ms, 16 个 2270 ms。
WORKERS = min(6, os.cpu_count() or 1)


def start_pool():
    """提前把 worker 拉起来但不等待。

    子进程要重新导入 numpy/matplotlib (~0.4 s), 先提交几个 warm 让它们开始
    导入, 主进程继续读表, 两件事重叠。池起不来就返回 None 走串行。
    """
    if WORKERS < 2:
        return None
    try:
        pool = cf.ProcessPoolExecutor(max_workers=WORKERS)
        for _ in range(WORKERS):
            pool.submit(warm)            # 只为触发子进程导入, 不取结果
        return pool
    except Exception:
        return None


def render_one(job):
    """子进程入口: 读一个 txt、切窗口、找峰、画单谱图, 把曲线数据带回去。

    这三步都只依赖一个文件, 且是最费 CPU 的部分 (26 个文件的高斯拟合约
    0.3 s, 单张 2048x1024 图约 76 ms), 所以合成一个任务按文件并行。主进程
    拿到返回的数据再画合并图, 读文件和找峰都只做一遍。

    job: (path, win_lo, win_hi, shift, do_peaks, thr, max_labels,
          out_path, normalize, xlim, zero_guard)
        win_lo/win_hi  None = 用数据自身范围
        shift          峰位校正量, 加到 xw 上
        xlim           画轴范围, None = 用窗口数据自身范围
        zero_guard     激光线排除半宽; 0 = 关闭
    读文件失败放 err, 写图失败放 werr, 都不抛异常, 免得一个坏文件毁掉整批。
    窗口内点数不足 8 个时不画图 (n 会小于 8), 由调用方决定怎么报。
    """
    (path, win_lo, win_hi, shift, do_peaks, thr, max_labels,
     out_path, normalize, xlim, zero_guard) = job[:11]
    state = job[11] if len(job) > 11 else _style_for_render()
    try:
        x, y = load_txt(path)
    except Exception as exc:
        return {"path": path, "n": 0, "x": None, "y": None, "peaks": [],
                "centers": [], "err": str(exc), "werr": None}
    lo = float(x[0]) if win_lo is None else float(win_lo)
    hi = float(x[-1]) if win_hi is None else float(win_hi)
    m = (x >= lo) & (x <= hi)
    xw, yw = x[m], y[m]
    if shift:
        xw = xw + shift
    peaks, centers = [], []
    if do_peaks and len(xw) >= 8:
        ys = smooth(yw)
        # thr = None 表示这条谱没有指定阈值（表里留空 / 命令行没给 --height），
        # 按它自己的噪声和最强峰算，弱信号谱不会因为固定 5 counts 冒出假峰。
        if thr is None:
            thr, _sig, _hmax = auto_threshold(xw, yw, zero_at=shift,
                                              zero_guard=zero_guard)
        peaks = find_peaks(xw, yw, ys, thr, max_labels=max_labels,
                           zero_at=shift, zero_guard=zero_guard)
        centers = [peak_center(xw, yw, ys, i) for _, i, _ in peaks]
    werr = None
    if out_path is not None and len(xw) >= 8:
        try:
            render(xw, yw, peaks, out_path, xlim=xlim, centers=centers,
                   normalize=normalize, state=state)
        except OSError as exc:
            werr = str(exc)
    return {"path": path, "out": out_path, "n": len(xw), "x": xw, "y": yw,
            "xw": xw, "yw": yw, "peaks": peaks, "centers": centers,
            "normalize": normalize, "err": None, "werr": werr}


def run_jobs(jobs, pool=None):
    """并行跑一批 render_one。数据量小的时候不值得付进程启动的代价。"""
    if len(jobs) < 5 or WORKERS < 2:
        return [render_one(j) for j in jobs]
    try:
        if pool is not None:
            return list(pool.map(render_one, jobs))
        with cf.ProcessPoolExecutor(max_workers=WORKERS) as ex:
            return list(ex.map(render_one, jobs))
    except Exception:
        # 进程池起不来 (受限环境 / 打包) 就退回串行, 别让出图整体失败
        return [render_one(j) for j in jobs]


def prepare_out(out_dir):
    """建立输出目录, 并清掉上次运行留下的旧文件 (png / csv 等)。

    不清空的话, data 里已经删掉的谱对应的旧 png 会一直躺在 out 里,
    让人误以为是这次生成的。只删普通文件, 不动子目录; 被占用的文件
    删不掉就警告并跳过, 不让整个出图失败。
    """
    os.makedirs(out_dir, exist_ok=True)
    removed, failed = 0, []
    for name in os.listdir(out_dir):
        path = os.path.join(out_dir, name)
        if not (os.path.isfile(path) or os.path.islink(path)):
            continue
        try:
            os.remove(path)
            removed += 1
        except OSError:
            failed.append(name)
    if removed:
        print("  cleared %d old file(s) from %s" % (removed, out_dir))
    if failed:
        print("  WARNING: 无法清除旧文件(可能被占用): %s"
              % ", ".join(failed), file=sys.stderr)
    return removed


def main(argv=None):
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    argv = list(sys.argv[1:] if argv is None else argv)
    single = "--single" in argv
    if single:
        argv.remove("--single")
    ap = argparse.ArgumentParser(description="Plot Raman spectra over a window.")
    ap.add_argument("--xmin", type=float, default=None, help="left edge, cm-1")
    ap.add_argument("--xmax", type=float, default=None, help="right edge, cm-1")
    ap.add_argument("--height", type=float, default=None,
                    help="label peaks with H = I_max - I_baseline at least this "
                         "(counts); omit for the per-spectrum adaptive threshold "
                         "max(5.5 sigma, 1.1%% of the tallest peak)")
    ap.add_argument("--shift", type=float, default=0.0,
                    help="peak-position correction in cm-1: every wavenumber is "
                         "moved by this amount, positive to the right")
    ap.add_argument("--auto-window", action="store_true",
                    help="single mode without --xmin/--xmax: use the common "
                         "wavenumber range of the inputs as the window instead of "
                         "stopping at a prompt")
    ap.add_argument("--zero-guard", type=float, default=ZERO_GUARD,
                    help="ignore peaks within this half-width (cm-1) of the "
                         "laser line at zero; 0 disables the guard")
    ap.add_argument("--style", default=None,
                    help="optional workbook with additive style sheets")
    ap.add_argument("--style-set", action="append", default=[], metavar="KEY=VALUE",
                    help="highest-precedence style override; may be repeated")
    ap.add_argument("--style-strict", action="store_true",
                    help="turn unknown style parameters into errors")
    ap.add_argument("--single", action="store_true",
                    help="render one spectrum directly, without a stack workbook")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--stack", default=None,
                      help="xlsx listing spectra to stack on one figure; each row "
                           "also gets its own single-spectrum figure")
    mode.add_argument("--compare", default=None,
                      help="compare.xlsx naming one reference spectrum and sample "
                           "spectra; writes quantitative peak comparison reports")
    mode.add_argument("--montage", nargs="?", const="", default=None,
                      metavar="XLSX",
                      help="photo + spectra montage: the optical image on top, the "
                           "spectra of that sample's positions below; omit the value "
                           "to auto-match <name>-1-1.png to <name>-<n>.txt, or pass "
                           "montage.xlsx to list them explicitly")
    mode.add_argument("--batch-display", nargs="?", const="", default=None,
                      metavar="XLSX",
                      help="layered batch display: overview + per-point + repeat + "
                           "paired + reference metrics with an offline index.html; "
                           "omit the value to auto-discover, or pass batch_display.xlsx")
    ap.add_argument("--src", default=os.path.join(here, "data"), help="input folder")
    ap.add_argument("--out", default=None,
                    help="output folder; default: out/single, out/stack, out/compare "
                         "or out/montage according to the selected mode")
    args = ap.parse_args(argv)
    if args.auto_window and (args.stack or args.compare
                             or args.montage is not None
                             or args.batch_display is not None
                             or single):
        print("ERROR: --auto-window 只用于单谱模式", file=sys.stderr)
        return 2
    if args.out is None:
        args.out = default_out_dir(here, args.compare, args.stack,
                                   args.montage, args.batch_display)
    from _style_resolve import (configure_style, parse_cli_settings,
                                persist_current_config)
    try:
            configure_style(args.style, parse_cli_settings(args.style_set), args.out,
                        strict=args.style_strict,
                        row_keys=[args.stack, args.montage, args.batch_display,
                                  args.compare])
    except Exception as exc:
        print("ERROR: style configuration: %s" % exc, file=sys.stderr)
        return 2

    if single:
        if not args.src:
            print("ERROR: --single requires --src", file=sys.stderr)
            return 2
        sources = []
        if os.path.isdir(args.src):
            for name in sorted(os.listdir(args.src)):
                if name.lower().endswith(".txt"):
                    sources.append(os.path.join(args.src, name))
        elif os.path.isfile(args.src):
            sources = [args.src]
        if not sources:
            print("ERROR: no .txt spectra under %s" % args.src, file=sys.stderr)
            return 1
        os.makedirs(args.out, exist_ok=True)
        try:
            details = [(path, None, None, 0.0, True, args.height,
                        int(MAX_LABELS) if str(MAX_LABELS).isdigit() else None,
                        os.path.join(args.out, safe_stem(
                            os.path.splitext(os.path.basename(path))[0]) + ".png"),
                        None, None, None, None, _style_for_render())
                       for path in sources]
            results = run_jobs(details, None)
            for detail in results:
                if detail["err"]:
                    print("ERROR: %s: %s" % (detail["path"], detail["err"]),
                          file=sys.stderr)
                    return 1
                render(detail["xw"], detail["yw"], detail["peaks"],
                       detail["out"], xlim=None, centers=detail["centers"],
                       normalize=detail["normalize"], state=_style_for_render())
            persist_current_config(args.out)
            return 0
        except (OSError, ValueError, RuntimeError) as exc:
            print("ERROR: %s" % exc, file=sys.stderr)
            return 1

    if args.batch_display is not None:
        if (args.xmin is None) != (args.xmax is None):
            print("ERROR: --xmin and --xmax must be supplied together", file=sys.stderr)
            return 2
        try:
            if here not in sys.path:
                sys.path.insert(0, here)
            from batch_display_runner import run_batch_display
            print("[Raman] 模式=批次展示  配置=%s  输出=%s"
                  % (args.batch_display or "自动发现", args.out))
            rc = run_batch_display(args.batch_display or None, args.src, args.out,
                                   xmin=args.xmin, xmax=args.xmax)
            persist_current_config(args.out)
            return rc
        except (OSError, ValueError) as exc:
            print("ERROR: %s" % exc, file=sys.stderr)
            return 1

    if args.montage is not None:
        if (args.xmin is None) != (args.xmax is None):
            print("ERROR: --xmin and --xmax must be supplied together", file=sys.stderr)
            return 2
        try:
            if here not in sys.path:
                sys.path.insert(0, here)
            from raman_montage import run_montage
            print("[Raman] 模式=拼图  配置=%s  输出=%s"
                  % (args.montage or "自动匹配", args.out))
            rc = run_montage(args.montage or None, args.src, args.out,
                             xmin=args.xmin, xmax=args.xmax,
                             height=args.height, shift=args.shift,
                             zero_guard=args.zero_guard)
            persist_current_config(args.out)
            return rc
        except (OSError, ValueError) as exc:
            print("ERROR: %s" % exc, file=sys.stderr)
            return 1

    if args.compare:
        if (args.xmin is None) != (args.xmax is None):
            print("ERROR: --xmin and --xmax must be supplied together", file=sys.stderr)
            return 2
        try:
            if here not in sys.path:
                sys.path.insert(0, here)
            from compare_runner import run_compare
            print("[Raman] 模式=基准对比  配置=%s  输出=%s" % (args.compare, args.out))
            rc = run_compare(args.compare, args.src, args.out,
                             xmin=args.xmin, xmax=args.xmax)
            persist_current_config(args.out)
            return rc
        except (OSError, ValueError) as exc:
            print("ERROR: %s" % exc, file=sys.stderr)
            return 1

    if args.stack:
        from _style_resolve import get_current as _style_get_current
        warn_if_excel_open(args.stack)
        pool = start_pool()
        try:
            try:
                rows, window = load_stack(args.stack)
            except (OSError, ValueError) as exc:
                print("ERROR: %s" % exc, file=sys.stderr)
                return 1
            if args.xmin is not None and args.xmax is not None:
                window = (args.xmin, args.xmax)
            prepare_out(args.out)
            out_path = os.path.join(args.out, "stack.png")
            print("[Raman] 模式=堆叠  配置=%s  曲线=%d  区间=%s  输出=%s"
                  % (args.stack, len(rows),
                     ("%.2f..%.2f cm-1" % window) if window else "每条谱自身范围",
                     args.out))

            stems, jobs = [], []
            for r in rows:
                path = resolve_src(args.src, r["file"])
                if not os.path.exists(path):
                    print("ERROR: no such file: %s" % path, file=sys.stderr)
                    return 1
                thr = r["height"] if r["height"] is not None else args.height
                if os.path.isabs(r["file"]):
                    stem = safe_stem(os.path.splitext(
                        os.path.basename(r["file"]))[0])
                else:
                    stem = safe_stem(os.path.splitext(r["file"])[0]
                                     .replace("\\", "-").replace("/", "-"))
                stems.append(stem)
                jobs.append((path,
                             window[0] if window else None,
                             window[1] if window else None,
                             0.0, r["peaks"], thr, MAX_LABELS,
                             os.path.join(args.out, stem + ".png"),
                             r["normalize"], window, args.zero_guard,
                             _style_get_current()))
            det = run_jobs(jobs, pool)
        finally:
            if pool is not None:
                pool.shutdown(wait=True)

        for d in det:
            if d["err"]:
                print("ERROR: %s: %s" % (d["path"], d["err"]), file=sys.stderr)
                return 1
        try:
            render_stack(rows, det, out_path, xlim=window,
                         state=_style_get_current())
        except (OSError, ValueError) as exc:
            print("ERROR: %s" % exc, file=sys.stderr)
            return 1
        print("stacked %d curve(s) -> %s" % (len(rows), out_path))
        persist_current_config(args.out)

        made, failed = 0, []
        for stem, d in zip(stems, det):
            if d["n"] < 8:
                msg = "only %d points in the plotted window" % d["n"]
                failed.append((stem, msg))
                print("  FAILED %s: %s" % (stem, msg))
                continue
            if d["werr"]:
                failed.append((stem, d["werr"]))
                print("  FAILED %s: %s" % (stem, d["werr"]))
                continue
            made += 1
            print("  %-12s %d peak(s)  %s" % (stem, len(d["centers"]),
                  " ".join("%.1f" % c for c in d["centers"])))

        print("\n%d single figure(s) -> %s" % (made, args.out))
        if failed:
            print("\n%d file(s) could not be written:" % len(failed))
            for nm, msg in failed:
                print("  %s: %s" % (nm, msg))
            return 2 if made else 1
        return 0

    if args.xmin is None or args.xmax is None:
        if args.xmin is not None or args.xmax is not None or not args.auto_window:
            print("ERROR: --xmin 与 --xmax 须同时给出；单谱模式加 --auto-window "
                  "可直接用输入数据范围", file=sys.stderr)
            return 2

    files = sorted(glob.glob(os.path.join(args.src, "*.txt")),
                   key=lambda path: natural_key(os.path.basename(path)))
    if not files:
        print("ERROR: no .txt files in %s" % args.src, file=sys.stderr)
        return 1
    if args.xmin is None:
        try:
            args.xmin, args.xmax, window_source = auto_window(files)
        except (OSError, ValueError) as exc:
            print("ERROR: 无法从输入读取波数范围: %s" % exc, file=sys.stderr)
            return 1
    else:
        window_source = "cli"
    if args.xmax <= args.xmin:
        print("ERROR: 区间上界必须大于下界 (%.2f .. %.2f)"
              % (args.xmin, args.xmax), file=sys.stderr)
        return 2
    prepare_out(args.out)

    thr_text = ("H >= %g counts" % args.height if args.height is not None else
                "自适应 max(5.5 sigma, 最强峰 1.1%)")
    print("[Raman] 模式=单谱  样本=%d  区间=%.2f..%.2f cm-1 (%s)  "
          "峰高阈值=%s  峰位校正=%+.1f  激光线排除=%g  输出=%s"
          % (len(files), args.xmin, args.xmax,
             "数据范围交集" if window_source == "intersection" else
             "数据范围并集" if window_source == "union" else "命令行指定",
             thr_text, args.shift, args.zero_guard, args.out))

    pool = start_pool()
    if args.shift:
        print("peak-position correction: %+.1f cm-1" % args.shift)

    lo = args.xmin - args.shift
    hi = args.xmax - args.shift
    jobs = [(path, lo, hi, args.shift, True, args.height, MAX_LABELS,
             os.path.join(args.out,
                          safe_stem(os.path.splitext(os.path.basename(path))[0])
                          + ".png"),
             False, (args.xmin, args.xmax), args.zero_guard,
             _style_for_render()) for path in files]
    try:
        res = run_jobs(jobs, pool)
    finally:
        if pool is not None:
            pool.shutdown(wait=True)

    rows = []
    made = 0
    failed = []
    skipped = []
    for path, d in zip(files, res):
        name = os.path.splitext(os.path.basename(path))[0]
        if d["err"]:
            skipped.append([name, d["err"]])
            print("  skip %s: %s" % (name, d["err"]))
            continue
        if d["n"] < 8:
            message = ("only %d points in [%g, %g]" % (d["n"], args.xmin, args.xmax))
            skipped.append([name, message])
            print("  skip %s: %s (raw %g..%g)" % (name, message, lo, hi))
            continue
        if d["werr"]:
            failed.append((name, d["werr"]))
            print("  FAILED %s: %s" % (name, d["werr"]))
            continue
        made += 1
        yw, peaks, centers = d["y"], d["peaks"], d["centers"]
        for k, (h, i, base) in enumerate(peaks):
            rows.append([name, "%.2f" % centers[k],
                         "%.1f" % h, "%.1f" % yw[i], "%.1f" % base,
                         "%.1f" % args.shift])
        print("  %-12s %d peak(s)  %s" % (name, len(peaks),
              " ".join("%.1f" % c for c in centers)))

    if rows:
        csv_path = os.path.join(args.out, "peaks.csv")
        with open(csv_path, "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.writer(fh)
            w.writerow(["file", "peak_cm-1", "H_counts", "I_max", "I_baseline",
                        "shift_cm-1"])
            w.writerows(rows)
        print("\npeak table -> %s" % csv_path)

    print("\n%d figure(s) -> %s" % (made, args.out))
    persist_current_config(args.out)
    summary_path = write_run_summary(args.out, {
        "mode": "single",
        "generated": time.strftime("%Y-%m-%d %H:%M:%S"),
        "src": args.src,
        "out": args.out,
        "window_cm-1": [args.xmin, args.xmax],
        "window_source": window_source,
        "height": args.height,
        "height_source": "cli" if args.height is not None else "adaptive",
        "shift_cm-1": args.shift,
        "zero_guard_cm-1": args.zero_guard,
        "inputs": len(files),
        "figures": made,
        "failed": [[name, message] for name, message in failed],
        "skipped": skipped,
    })
    if failed:
        print("\n%d file(s) could not be written:" % len(failed))
        for nm, msg in failed:
            print("  %s: %s" % (nm, msg))
        return 2 if made else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
