# -*- coding: utf-8 -*-
"""纳米压痕的 Excel 配置表：先导入 data 的文件清单，再由用户设置。

参照 Raman/stack.xlsx 的做法：
  - 第一次运行或双击 fill_config.bat 时，按 data/ 中实际的 xls 生成 config.xlsx；
  - 用户在「配置」表里改图例名称、样品编号、测点、是否参与、分组、备注；
  - 「全局设置」表里改载荷容差、漂移上限、离群阈值、双峰间隙比、配对样品对；
  - run.bat 每次读这张表，表头按名字识别，列顺序可调，中英文都认。
"""
from __future__ import annotations

import json
import math
import re
import shutil
from datetime import datetime
from pathlib import Path

from nano_core import discover_xls, load_config as load_json_config, parse_filename
from nano_style import STYLE_GLOBAL_KEYS

CONFIG_NAME = "config.xlsx"
SHEET_NAME = "配置"
STATE_DIR = "_state"
SNAPSHOT_NAME = "config_snapshot.json"

HEADERS = ["文件", "图例名称", "样品编号", "测点", "参与(0/1)", "分组", "备注"]
KEYS = ["file", "label", "sample", "point", "include", "group", "note"]
ALIASES = {
    "文件": "file", "文件名": "file", "file": "file",
    "图例名称": "label", "图例": "label", "label": "label", "名称": "label",
    "样品编号": "sample", "样品": "sample", "条件编号": "sample", "sample": "sample",
    "测点": "point", "测点编号": "point", "point": "point",
    "参与": "include", "参与分析": "include", "绘图": "include", "include": "include",
    "分组": "group", "group": "group",
    "备注": "note", "说明": "note", "note": "note",
}
GLOBAL_HEADERS = ["参数", "值", "说明"]
_STYLE_ONLY_KEYS = tuple(k for k in STYLE_GLOBAL_KEYS if k != "输出格式")
GLOBAL_KEYS = ("参考载荷_mN", "载荷容差_pct", "漂移上限_nm_s", "离群z阈值",
               "双峰最小间隙比", "配对样品对", "绘图dpi", "输出格式",
               "压痕合并_启用", "压痕合并_E偏差上限_pct",
               "压痕合并_H偏差上限_pct", "压痕合并_最小压痕数",
               "能量色阶", "端点边距", "样品配色") + _STYLE_ONLY_KEYS
GLOBAL_DOC = {
    "参考载荷_mN": "标称最大载荷，用于偏差质控（默认 30）",
    "载荷容差_pct": "相对标称载荷的允许偏差 %（默认 8）",
    "漂移上限_nm_s": "仪器漂移修正绝对值的上限 nm/s（默认 0.15）",
    "离群z阈值": "稳健 z 分数（中位数/MAD）离群阈值（默认 3.5）",
    "双峰最小间隙比": "最大间隙占全距的比例，达到才认为有两簇（默认 0.25）",
    "配对样品对": "同一测点下要比的样品编号，如 1100-1210；多对用分号隔开",
    "绘图dpi": "输出图片分辨率（默认 600）",
    "输出格式": "图片格式：png（默认）；需要矢量稿时写 png;pdf;svg（可任意组合，至少一种）",
    "压痕合并_启用": "同一 xls 内 Test 1..N 偏差小则合并为一条代表曲线（1开/0关，默认1）",
    "压痕合并_E偏差上限_pct": "文件内各次压痕 E 变异系数上限 %（默认 5），低于它才合并",
    "压痕合并_H偏差上限_pct": "文件内各次压痕 H 变异系数上限 %（默认 5），低于它才合并",
    "压痕合并_最小压痕数": "一个文件至少几次有效压痕才考虑合并（默认 3）",
    "能量色阶": ("能量分组的冷暖色轴：从冷到暖写一串颜色，长度任意，用分号隔开，"
                 "如 #08306B;#2C80BB;#C8CB94;#DD8438;#8C1A1A；"
                 "留空用内置 8 锚点色轴；程序按分组数在色轴上等分取色"),
    "端点边距": ("取色区间两端各留出的比例（0–0.35，默认 0.06）；"
                 "分组很少时避免取到色轴最暗的两端"),
    "样品配色": ("按样品编号指定颜色，如 1100:#2f6fb5;1210:#d1495b;1120:#e08b2e；"
                 "未列出的样品用默认色板，也可写 其他:#5c6b73"),
    # --- 公共样式字段（P2A.2）：中文显示名 + 单位 + 合法值示例 ---
    "样式预设": "样式预设 | 枚举 | 首期仅 paper；旧配色模板名不属于样式预设",
    "字体": "字体 | 字体名 | 英文/数字优先 Arial 或项目等价字体，中文走现有 CJK 回退；留空用项目默认",
    "图标题字号_pt": "图标题字号 | 单位 pt | >0，示例 8；无标题时忽略",
    "轴标题字号_pt": "轴标题字号 | 单位 pt | >0，示例 8",
    "刻度字号_pt": "刻度字号 | 单位 pt | >0，示例 7",
    "图例字号_pt": "图例字号 | 单位 pt | >0，示例 7；不随系列条数无限缩小",
    "数值标注字号_pt": "数值标注字号 | 单位 pt | grouped_bar 柱顶数值标注，示例 8",
    "峰值标注字号_pt": "峰值标注字号 | 单位 pt | Nano 不使用峰标注，字段为兼容保留，示例 10",
    "最小标注字号_pt": "最小标注字号 | 单位 pt | 6–24 的布局硬下限；Nano 不使用，兼容保留，示例 8",
    "线宽_pt": "主线宽 | 单位 pt | 主数据线默认宽度，示例 0.75",
    "轴线宽_pt": "轴线宽 | 单位 pt | 坐标轴线与刻度线宽度，示例 0.7",
    "图例位置": "图例位置 | 枚举 | auto/best/upper right/upper left/outside right；留空 auto",
    "图例文字颜色": "图例文字颜色 | #RRGGBB | 只改图例文字，不改系列标记色，示例 #222222",
    "系列颜色": "系列颜色 | #RRGGBB;#... | 分号分隔，按系列顺序循环；样品配色优先于本循环",
    "配色": "调色板 | 命名调色板或色阶 | 保留既有命名调色板；energy 是有序色阶，不与分类色混用",
    "背景颜色": "背景颜色 | #RRGGBB | 图与坐标轴背景，示例 #FFFFFF",
    "网格线": "网格线 | 是/否 | Nano 按现有面板规则；留空沿用项目默认",
    "网格颜色": "网格颜色 | #RRGGBB | 仅网格开启时生效，示例 #D9D9D9",
    "分辨率_dpi": "分辨率 | dpi | 150–1200，仅影响位图，示例 600",
}


def norm_header(name) -> str:
    """表头 -> 内部键；去掉括号提示和空白，查中英文别名。"""
    s = "" if name is None else str(name)
    s = re.sub(r"[(（][^)）]*[)）]", "", s)
    s = s.replace(" ", "").replace("\u3000", "").strip().lower()
    return ALIASES.get(s, s)


def file_key(name) -> str:
    n = Path(str(name or "").strip()).name.lower()
    return n if n.endswith(".xls") else n + ".xls"


def sample_value(v):
    """数值样式的编号转成整数，其余保留文字；空值返回 None。"""
    if v is None:
        return None
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        if isinstance(v, float) and (not math.isfinite(v) or not v.is_integer()):
            return str(v)
        return int(v)
    s = str(v).strip()
    if not s:
        return None
    if re.fullmatch(r"\d+(?:\.0+)?", s):
        return int(float(s))
    return s


def strip_sample_from_label(label, sample=None):
    """图例名称不再手写样品编号：去掉末尾的 (样品编号)。"""
    s = "" if label is None else str(label).strip()
    if not s or sample is None:
        return s
    pattern = r"^(.*?)\s*[（(]\s*" + re.escape(str(sample).strip()) + r"\s*[)）]\s*$"
    m = re.match(pattern, s)
    return m.group(1).strip() if m else s


def infer_group(label, sample=None):
    """从图例名称推断分组：图例名称本身已是能量/条件，无需再拆样品编号。"""
    s = "" if label is None else str(label).strip()
    if not s:
        return ""
    m = re.match(r"^(.*?)\s*[（(]([^（）()]*)[)）]\s*$", s)
    if m and sample is not None and m.group(2).strip() == str(sample).strip():
        return m.group(1).strip()
    return s


def int_value(v):
    if v is None or str(v).strip() == "":
        return None
    try:
        f = float(v)
        return int(f) if math.isfinite(f) and f.is_integer() else None
    except (TypeError, ValueError):
        return None


def flag01(v, default=True) -> bool:
    if v is None or str(v).strip() == "":
        return default
    return str(v).strip().lower() not in ("0", "0.0", "n", "no", "false", "否", "跳过", "不开")


def _as_cell(v):
    return "" if v is None else v


def build_rows(data_dir, existing=None):
    """按 data/ 现状生成配置行；同名行保留用户设置，只补缺失的自动列。"""
    files = discover_xls(data_dir)
    old = {}
    for name, row in (existing or {}).items():
        old[file_key(name)] = row
    rows, added = [], []
    for path in files:
        key = file_key(path.name)
        meta = parse_filename(path.name)
        raw = old.pop(key, None)
        if isinstance(raw, dict):          # 兼容 read_workbook 的 settings dict
            row = [raw.get(k) for k in KEYS]
        else:
            row = list(raw) if raw else [None] * len(KEYS)
        row += [None] * (len(KEYS) - len(row))
        label_val = row[KEYS.index("label")] or Path(path.name).stem
        sample_val = (sample_value(row[KEYS.index("sample")])
                      if row[KEYS.index("sample")] not in (None, "")
                      else meta["sample"])
        label_val = strip_sample_from_label(label_val, sample_val)
        auto = {
            "file": path.name,
            "label": label_val,
            "sample": sample_val,
            "point": int_value(row[KEYS.index("point")])
                     if row[KEYS.index("point")] not in (None, "") else meta["point"],
            "include": flag01(row[KEYS.index("include")]),
            "group": row[KEYS.index("group")] or infer_group(label_val, sample_val),
            "note": row[KEYS.index("note")] or "",
        }
        rows.append([_as_cell(auto[k]) for k in KEYS])
        if key not in (file_key(n) for n, _ in (existing or {}).items()):
            added.append(path.name)
    # leftovers in old = rows in config.xlsx but no longer in data/
    return rows, added, sorted(old)


def write_workbook(path, rows, globals_rows=None):
    """写出配置表；「配置」第一行表头，后面是数据行。"""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = SHEET_NAME
    ws.append(HEADERS)
    for c in ws[1]:
        c.font = Font(bold=True)
        c.fill = PatternFill("solid", fgColor="DDEBF7")
        c.alignment = Alignment(horizontal="center")
    for r in rows:
        ws.append(list(r))
    for col, width in zip("ABCDEFG", (30, 24, 12, 9, 12, 14, 30)):
        ws.column_dimensions[col].width = width

    gs = wb.create_sheet("全局设置")
    gs.append(GLOBAL_HEADERS)
    for c in gs[1]:
        c.font = Font(bold=True)
        c.fill = PatternFill("solid", fgColor="DDEBF7")
    base = globals_rows if globals_rows is not None else [
        [k, "", GLOBAL_DOC[k]] for k in GLOBAL_KEYS]
    for r in base:
        gs.append(list(r))
    gs.column_dimensions["A"].width = 22
    gs.column_dimensions["B"].width = 18
    gs.column_dimensions["C"].width = 70

    doc = wb.create_sheet("说明")
    lines = [
        ("纳米压痕出图配置", True),
        ("", False),
        ("1. data\\ 里放 MTS 导出的 .xls（可直接用原文件名）。", False),
        ("2. 双击 fill_config.bat 把 data 里的文件导入本表；已有行的设置会保留。", False),
        ("3. 打开 config.xlsx，在「配置」表里设置，存盘后双击 run.bat。", False),
        ("4. 全局参数在「全局设置」表；留空用默认值，不用改 config.json。", False),
        ("5. 图片格式由「全局设置」的「输出格式」控制：默认 png；需要矢量稿写 png;pdf;svg。", False),
        ("6. 配色在「全局设置」：能量色阶=一长串冷暖颜色（长度任意，按分组数等分取色）；"
         "端点边距=两端留边；样品配色=按样品编号指定颜色。", False),
        ("7. 换了样品数量或能量分组数量，不用改颜色设置；色阶会自动按新的组数重新等分。", False),
        ("", False),
        ("配置列说明", True),
        ("文件        data 文件夹里的 xls 文件名，必填", False),
        ("图例名称    图上显示的名字（不用写样品编号，程序会自动附在后面）；留空用文件名", False),
        ("样品编号    分组标签，默认从文件名第二段读取；可改成任意编号（如 1100A）", False),
        ("测点        配对键；同一测点下不同样品会被配对比较，默认从文件名末段读取", False),
        ("参与(0/1)   0 = 本文件不参与分析和绘图；留空或 1 = 参与", False),
        ("分组        柱状图分组名（如 0.39J/cm²），同一组的不同样品柱子紧挨着；"
         "留空时自动从图例名称去掉末尾样品编号得到", False),
        ("备注        只写给自己看，不影响计算", False),
        ("", False),
        ("表头中英文都认，列顺序可以调整；括号里的 (0/1) 只是提示。", False),
        ("产物统一写入 out：report.md、nano_results.xlsx、summary.json、indent_detail.csv。", False),
        ("图片：out\\figures\\Fig1–Fig5、FigS1、merged_curves、grouped_bar，以及 per_file\\*.png。", False),
        ("默认只输出 PNG；在「全局设置」的「输出格式」可改为 png;pdf;svg。", False),
    ]
    for text, bold in lines:
        doc.append([text])
        if bold:
            doc.cell(row=doc.max_row, column=1).font = Font(bold=True, size=12)
    doc.column_dimensions["A"].width = 95
    wb.save(path)


def upgrade_workbook(source, output=None, *, backup=True, allow_overwrite=False):
    """只追加缺失的公共样式行，不重建工作簿（P2A.2）。

    - 保留用户已填值、自建工作表、列顺序与既有单元格格式；
    - 幂等：第二次运行不再追加任何行；
    - 默认写到工作副本（``<name>_upgraded.xlsx``），源表不动；
      ``allow_overwrite=True`` 覆盖源表前先在 ``_state`` 留时间戳备份。
    返回写入的工作簿路径。
    """
    from openpyxl import load_workbook

    src = Path(source)
    if output is None:
        out = src if allow_overwrite else src.with_name(src.stem + "_upgraded.xlsx")
    else:
        out = Path(output)
    if out != src and out.exists() and not allow_overwrite:
        raise FileExistsError(out)

    wb = load_workbook(src)
    if "全局设置" in wb.sheetnames:
        gs = wb["全局设置"]
    else:
        gs = wb.create_sheet("全局设置")
        gs.append(GLOBAL_HEADERS)

    existing = set()
    for row in gs.iter_rows(min_row=2, max_col=1, values_only=True):
        if row and row[0] is not None and str(row[0]).strip():
            existing.add(str(row[0]).strip())

    added = []
    for key in GLOBAL_KEYS:
        if key in existing:
            continue
        gs.append([key, "", GLOBAL_DOC.get(key, "")])
        added.append(key)

    if allow_overwrite and out.resolve() == src.resolve() and backup:
        state_dir = src.parent / STATE_DIR
        state_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d%H%M%S")
        backup_path = state_dir / f"{src.stem}.bak-{stamp}{src.suffix}"
        shutil.copy2(src, backup_path)

    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out)
    wb.close()
    return out


def read_workbook(path):
    """返回 (文件设置 dict, 全局设置 dict)。只读第一张「配置」表 + 全局设置表。"""
    from openpyxl import load_workbook
    if not Path(path).is_file():
        raise FileNotFoundError(path)
    wb = load_workbook(path, data_only=True, read_only=True)
    try:
        settings, global_rows = {}, {}
        ws = wb.worksheets[0]
        pos = None
        for raw in ws.iter_rows(values_only=True):
            cells = [_as_cell(c).strip() if isinstance(c, str) else c for c in raw]
            if not any(c not in (None, "") for c in cells):
                continue
            header = [norm_header(c) for c in cells]
            if pos is None:
                pos = {k: i for i, k in enumerate(header) if k}
                continue
            get = lambda k: cells[pos[k]] if k in pos and pos[k] < len(cells) else None
            name = str(get("file") or "").strip()
            if not name or name.startswith("#"):
                continue
            settings[file_key(name)] = {
                "file": Path(name).name,
                "label": str(get("label") or "").strip(),
                "sample": sample_value(get("sample")),
                "point": int_value(get("point")),
                "include": flag01(get("include")),
                "group": str(get("group") or "").strip(),
                "note": str(get("note") or "").strip(),
            }
        if len(wb.worksheets) > 1:
            for raw in wb.worksheets[1].iter_rows(values_only=True):
                if not raw or raw[0] is None:
                    continue
                key = str(raw[0]).strip()
                if key in GLOBAL_KEYS and len(raw) > 1 and raw[1] not in (None, ""):
                    global_rows[key] = raw[1]
        return settings, global_rows
    finally:
        wb.close()


def _merge_globals(base, overrides):
    cfg = dict(base)
    cfg["组间比较"] = dict(base["组间比较"])
    cfg["绘图"] = dict(base["绘图"])
    numeric = ("参考载荷_mN", "载荷容差_pct", "漂移上限_nm_s",
               "离群z阈值", "双峰最小间隙比", "绘图dpi")
    for k in numeric:
        if k in overrides:
            try:
                cfg[k] = float(overrides[k])
            except (TypeError, ValueError):
                pass
    # 压痕合并：数值项 + 开关
    merge = dict(cfg.get("压痕合并", {}))
    for key, opt in (("压痕合并_E偏差上限_pct", "E偏差上限_pct"),
                     ("压痕合并_H偏差上限_pct", "H偏差上限_pct"),
                     ("压痕合并_最小压痕数", "最小压痕数")):
        if key in overrides:
            try:
                merge[opt] = float(overrides[key])
            except (TypeError, ValueError):
                pass
    if "压痕合并_启用" in overrides:
        v = str(overrides["压痕合并_启用"]).strip().lower()
        merge["启用"] = v not in ("0", "0.0", "n", "no", "false", "否", "关闭", "关")
    cfg["压痕合并"] = merge
    if "配对样品对" in overrides:
        pairs = []
        for chunk in str(overrides["配对样品对"]).replace("，", ";").split(";"):
            bits = re.split(r"[-—~到vsVS]", chunk.strip(), maxsplit=1)
            if len(bits) == 2 and bits[0] and bits[1]:
                pairs.append([sample_value(bits[0]), sample_value(bits[1])])
        if pairs:
            cfg["组间比较"]["关注样品对"] = pairs
    formats = cfg["绘图"].get("格式", ["png"])
    if "输出格式" in overrides:
        formats = overrides["输出格式"]
    if isinstance(formats, str):
        formats = re.split(r"[;,，、\s]+", formats)
    valid = {"png", "pdf", "svg"}
    clean = [str(f).strip().lower() for f in (formats or [])]
    clean = [f for f in clean if f in valid]
    cfg["绘图"]["格式"] = list(dict.fromkeys(clean)) or ["png"]

    # 配色：能量色阶（任意长度）、取色端点边距、样品颜色
    draw = cfg["绘图"]
    draw.setdefault("端点边距", 0.06)
    if not draw.get("样品配色") and isinstance(draw.get("配色"), dict):
        # 兼容旧配置：绘图 -> 配色 就是按样品编号给的颜色
        draw["样品配色"] = {str(k): v for k, v in draw["配色"].items()}
    if "能量色阶" in overrides:
        ramp = _split_colors(overrides["能量色阶"])
        if len(ramp) >= 2:
            draw["能量色阶"] = ramp
    if "端点边距" in overrides:
        try:
            edge = float(overrides["端点边距"])
        except (TypeError, ValueError):
            edge = None
        if edge is not None and 0.0 <= edge <= 0.35:
            draw["端点边距"] = edge
    if "样品配色" in overrides:
        mapping = _parse_sample_colors(overrides["样品配色"])
        if mapping:
            draw["样品配色"] = {**draw.get("样品配色", {}), **mapping}
    return cfg


def _split_colors(text):
    """'#08306B;#2C80BB' -> ['#08306B', '#2C80BB']; 忽略非法 token。"""
    tokens = re.split(r"[;,，、\s]+", str(text or ""))
    colors = []
    for token in tokens:
        token = token.strip()
        if re.fullmatch(r"#?[0-9a-fA-F]{6}", token):
            colors.append(token if token.startswith("#") else "#" + token)
    return colors


def _parse_sample_colors(text):
    """'1100:#2f6fb5;1210:#d1495b' -> {1100: '#2f6fb5', 1210: '#d1495b'}."""
    mapping = {}
    for chunk in re.split(r"[;，]+", str(text or "")):
        if ":" not in chunk and "：" not in chunk:
            continue
        name, color = re.split(r"[:：]", chunk, maxsplit=1)
        name, color = name.strip(), color.strip()
        colors = _split_colors(color)
        if not name or not colors:
            continue
        key = name if name.lower() in ("其他", "other", "default") else sample_value(name)
        mapping[key] = colors[0]
        if isinstance(key, int):
            mapping[str(key)] = colors[0]
    return mapping


def excel_lock_path(path):
    """Excel 打开文件时会生成 ~$xxx.xlsx 锁文件。"""
    p = Path(path)
    return p.with_name("~$" + p.name)


def _snapshot_path(config_path):
    return Path(config_path).resolve().parent / STATE_DIR / SNAPSHOT_NAME


def _save_snapshot(config_path, settings, global_rows):
    """配置读取成功后留一份快照，供文件被占用/损坏时兜底。"""
    try:
        path = _snapshot_path(config_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "source": str(Path(config_path).resolve()),
            "saved": datetime.now().isoformat(timespec="seconds"),
            "settings": settings,
            "globals": global_rows,
        }
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str),
                       encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def _load_snapshot(config_path):
    path = _snapshot_path(config_path)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data.get("settings"), dict) else None


def _rows_to_settings(rows):
    """把 build_rows 生成的行转成 read_workbook 风格的 settings dict。"""
    out = {}
    for row in rows:
        rec = dict(zip(KEYS, row))
        name = str(rec.get("file") or "").strip()
        if not name:
            continue
        out[file_key(name)] = {
            "file": Path(name).name,
            "label": str(rec.get("label") or "").strip(),
            "sample": sample_value(rec.get("sample")),
            "point": int_value(rec.get("point")),
            "include": flag01(rec.get("include")),
            "group": str(rec.get("group") or "").strip(),
            "note": str(rec.get("note") or "").strip(),
        }
    return out


def load_settings(config_path=None, data_dir=None, create=True):
    """读取配置表并与 config.json 合并，返回 (cfg, 文件设置 dict)。

    config.xlsx 不存在时按 data/ 自动生成一次（等价于先导入 Excel）。
    """
    root = Path(__file__).resolve().parent
    src = Path(data_dir) if data_dir else root / "data"
    if config_path is None:
        json_path, xlsx = root / "config.json", root / CONFIG_NAME
    else:
        cp = Path(config_path)
        if cp.suffix.lower() == ".json":
            json_path, xlsx = cp, cp.with_suffix(".xlsx")
        else:
            json_path, xlsx = root / "config.json", cp
    cfg = load_json_config(json_path)
    if not xlsx.is_file():
        if not create:
            return cfg, {}
        rows, _, _ = build_rows(src)
        write_workbook(xlsx, rows)
        print(f"已按 data/ 生成配置表：{xlsx}（可在表里改设置后重跑）")
    elif excel_lock_path(xlsx).exists():
        print(f"提示：{xlsx.name} 正在 Excel 中打开；本次读取磁盘上已保存的版本，"
              "Excel 里未保存的修改不会生效。建议保存并关闭 Excel 后重跑。")

    # 读取失败时依次回退：上次成功快照 -> 按 data/ 自动生成默认配置
    try:
        settings, global_rows = read_workbook(xlsx)
        _save_snapshot(xlsx, settings, global_rows)
    except Exception as exc:
        print(f"WARNING: 读取 {xlsx.name} 失败（{type(exc).__name__}: {exc}）")
        snap = _load_snapshot(xlsx)
        if snap:
            settings, global_rows = snap["settings"], snap.get("globals") or {}
            print(f"已回退到上次成功读取的配置快照：{_snapshot_path(xlsx)}"
                  f"（保存于 {snap.get('saved', '未知时间')}）")
        else:
            rows, _, _ = build_rows(src)
            settings, global_rows = _rows_to_settings(rows), {}
            print("已回退到按 data/ 自动生成的默认配置"
                  "（图例名称=文件名，样品编号/测点从文件名解析）。")

    for row in settings.values():
        row["label"] = strip_sample_from_label(row.get("label"), row.get("sample"))
        if not row.get("group"):
            row["group"] = infer_group(row.get("label"), row.get("sample"))
    cfg = _merge_globals(cfg, global_rows)
    cfg["配置文件"] = str(xlsx)
    # 原始 Excel 全局行保留给共享样式适配层解析；只存文件名，不把绝对路径写进产物。
    cfg["_global_rows"] = dict(global_rows)
    cfg["_config_name"] = xlsx.name
    cfg["组间比较"]["关注样品对"] = [
        [sample_value(a), sample_value(b)]
        for a, b in cfg["组间比较"].get("关注样品对", [])
    ]
    return cfg, settings
