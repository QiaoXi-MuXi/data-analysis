# -*- coding: utf-8 -*-
"""生成科研矩阵组图模板 ``templates/composite_matrix.xlsx``。

模板与既有 ``sci_pic.xlsx``、``removal_rate.xlsx`` 分开：行组 × 列组矩阵，
含行 / 列标题与横纵方向轴配置。本脚本只生成只读模板；用户编辑的是运行时
创建的工作副本。表头固定在第 4 行，第 5 行起为数据。
"""
from __future__ import annotations

from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

ROOT = Path(__file__).resolve().parent
TEMPLATE = ROOT / "templates" / "composite_matrix.xlsx"

HEADER_FILL = PatternFill("solid", fgColor="FFF2F2F2")
INPUT_FILL = PatternFill("solid", fgColor="FFFFF7E6")
HEADER_FONT = Font(bold=True)
WRAP = Alignment(vertical="center", wrap_text=True)

PANEL_COLUMNS = ["启用", "图片路径", "行组", "列组", "行顺序", "列顺序", "编号",
                 "父面板编号", "适配方式", "面板标题", "备注"]
ROW_COLUMNS = ["行组", "显示标题", "顺序", "行高_cm", "标签带高度_mm", "背景颜色"]
COL_COLUMNS = ["列组", "显示标题", "顺序", "列宽_cm", "背景颜色"]
AXIS_COLUMNS = ["轴ID", "启用", "方向", "标题", "范围起点", "范围终点", "箭头端",
                "箭头形状", "颜色模式", "颜色", "渐变终点色", "线宽_pt",
                "箭头长度_mm", "箭头宽度_mm", "标题偏移_mm"]

SETTING_ROWS = [
    ("布局模式", "matrix", "recommended/grid/matrix/custom；矩阵工作簿默认 matrix"),
    ("编号位置", "bottom", "bottom/outside-top/inside-top-left/none；新工程默认 bottom"),
    ("编号样式", "(a)", "(a)/a/A/(a-1)层级"),
    ("编号顺序", "row-major", "row-major/column-major/grouped/manual"),
    ("编号颜色", "#222222", "#RRGGBB 或 #RRGGBBAA"),
    ("编号字号_pt", "8", "留空或 auto 随面板缩放；范围 6～12 pt"),
    ("编号加粗", "是", "是/否"),
    ("编号背景", "transparent", "transparent 或颜色；默认透明，不用白底掩盖重叠"),
    ("标签间距_mm", "0.8", "编号与图片间距 mm"),
    ("标签带高度_mm", "auto", "auto 或数值 mm"),
    ("行标题显示", "是", "是/否"),
    ("列标题显示", "是", "是/否"),
    ("标题字号_pt", "8", "行/列标题字号"),
    ("横轴启用", "是", "是/否；默认启用顶部渐变横轴"),
    ("纵轴启用", "是", "是/否；默认启用左侧渐变纵轴"),
    ("轴颜色模式", "gradient", "single/gradient/custom"),
    ("轴颜色", "#4BA3C7", "单色模式主轴颜色"),
    ("轴渐变起点色", "#4BA3C7", "gradient 模式起点"),
    ("轴渐变终点色", "#E78A8A", "gradient 模式终点"),
    ("轴线宽_pt", "5", "方向轴主线宽 pt"),
    ("箭头端", "end", "none/start/end/both"),
    ("箭头形状", "filled", "open/filled/triangle"),
    ("箭头长度_mm", "4.0", "箭头长度"),
    ("箭头宽度_mm", "2.5", "箭头宽度"),
    ("横轴标题", "", "示例；由用户填写，不自动推断因果"),
    ("纵轴标题", "", "示例；由用户填写"),
    ("面板边框", "off", "off/on；默认关闭"),
    ("整图边框", "off", "off/on；默认关闭"),
    ("背景颜色", "#FFFFFF", "画布背景"),
    ("画布宽度_cm", "18.0", "目标画布宽度"),
    ("分辨率_dpi", "600", "PNG 导出 DPI，72～1200"),
]


def _write_header(sheet, columns: list[str]) -> None:
    for col, title in enumerate(columns, 1):
        cell = sheet.cell(row=4, column=col, value=title)
        cell.font = HEADER_FONT
        cell.fill = HEADER_FILL
        cell.alignment = WRAP
        sheet.column_dimensions[get_column_letter(col)].width = max(12, len(title) + 2)


def _fill_example_panels(sheet) -> None:
    examples = [
        ["否", "", "低能量", "1000 mm/s", 1, 1, "", "", "fit", "", "示例行1列1（请替换为真实图片路径）"],
        ["否", "", "低能量", "400 mm/s", 1, 2, "", "", "fit", "", "示例行1列2（请替换为真实图片路径）"],
        ["否", "", "高能量", "1000 mm/s", 2, 1, "", "", "fit", "", "示例行2列1（请替换为真实图片路径）"],
        ["否", "", "高能量", "400 mm/s", 2, 2, "", "", "fit", "", "示例行2列2（请替换为真实图片路径）"],
    ]
    for r, row in enumerate(examples, 5):
        for c, value in enumerate(row, 1):
            cell = sheet.cell(row=r, column=c, value=value)
            cell.fill = INPUT_FILL
            cell.alignment = WRAP


def build_workbook() -> Workbook:
    wb = Workbook()
    wb.remove(wb.active)

    guide = wb.create_sheet("使用说明")
    guide_lines = [
        "科研矩阵组图模板（行组 × 列组）",
        "",
        "1. 在「面板」表一行一张图片：填写图片路径、行组、列组；行顺序 / 列顺序控制排序。",
        "2. 图片路径支持相对本工作簿目录的相对路径或绝对路径；中文、空格、括号路径可用。",
        "3. 「行设置」「列设置」配置分组标题与行高 / 列宽；留高 / 宽留空则自动适配。",
        "4. 「方向轴」表配置顶部横轴与左侧纵轴；必须在「启用」列填「是」才会绘制。",
        "5. 「设置」表 B 列留空即继承默认；C 列为合法值示例与说明。",
        "6. 表头固定在第 4 行，第 5 行起为数据；不要删改表头名称。",
        "7. 编号默认位于图片下方独立标签带，不压图片；空编号按行优先自动生成 (a)(b)…。",
        "8. 保存并关闭 Excel 后再运行；程序读取磁盘已保存版本。原图与本模板只读。",
        "9. 本模板只按用户显式配置绘制分组方向轴与标题，不自动推断实验条件或单调关系。",
    ]
    for r, line in enumerate(guide_lines, 1):
        guide.cell(row=r, column=1, value=line)
    guide.column_dimensions["A"].width = 100

    panel = wb.create_sheet("面板")
    _write_header(panel, PANEL_COLUMNS)
    _fill_example_panels(panel)

    rows = wb.create_sheet("行设置")
    _write_header(rows, ROW_COLUMNS)
    for r, (key, title) in enumerate([("低能量", "低能量"), ("高能量", "高能量")], 5):
        rows.cell(row=r, column=1, value=key)
        rows.cell(row=r, column=2, value=title)
        rows.cell(row=r, column=3, value=r - 4)

    cols = wb.create_sheet("列设置")
    _write_header(cols, COL_COLUMNS)
    for r, (key, title) in enumerate([("1000 mm/s", "1000 mm/s"), ("400 mm/s", "400 mm/s")], 5):
        cols.cell(row=r, column=1, value=key)
        cols.cell(row=r, column=2, value=title)
        cols.cell(row=r, column=3, value=r - 4)

    axis = wb.create_sheet("方向轴")
    _write_header(axis, AXIS_COLUMNS)
    axis.append([])  # row 5 占位由示例行填充
    axis_rows = [
        ["axis-h", "是", "horizontal", "", "", "", "end", "filled", "gradient",
         "#4BA3C7", "#E78A8A", "5", "4.0", "2.5", "1.0"],
        ["axis-v", "是", "vertical", "", "", "", "end", "filled", "gradient",
         "#6C8EBF", "#E78A8A", "5", "4.0", "2.5", "1.0"],
    ]
    for r, row in enumerate(axis_rows, 5):
        for c, value in enumerate(row, 1):
            axis.cell(row=r, column=c, value=value)

    settings = wb.create_sheet("设置")
    settings.cell(row=4, column=1, value="参数").font = HEADER_FONT
    settings.cell(row=4, column=2, value="填写值").font = HEADER_FONT
    settings.cell(row=4, column=3, value="说明").font = HEADER_FONT
    for r, (key, default, note) in enumerate(SETTING_ROWS, 5):
        settings.cell(row=r, column=1, value=key)
        settings.cell(row=r, column=2, value=default).fill = INPUT_FILL
        settings.cell(row=r, column=3, value=note).alignment = WRAP
    settings.column_dimensions["A"].width = 18
    settings.column_dimensions["B"].width = 16
    settings.column_dimensions["C"].width = 60

    return wb


def main() -> int:
    TEMPLATE.parent.mkdir(parents=True, exist_ok=True)
    wb = build_workbook()
    wb.save(TEMPLATE)
    print(f"矩阵模板已生成：{TEMPLATE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
