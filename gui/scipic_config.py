# -*- coding: utf-8 -*-
"""SCI-Pic GUI 编辑文档与现有 Excel 工作簿之间的纯数据适配。"""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path


def plot_document(points, settings=None, *, workbook="") -> dict:
    return {
        "version": 1,
        "workbook": str(workbook),
        "points": [{"category": str(row.get("category", "")),
                    "value": row.get("value", ""),
                    "note": str(row.get("note", ""))}
                   for row in points],
        "settings": dict(settings or {}),
    }


def matrix_document(rows=None, columns=None, panels=None, axes=None,
                    settings=None, *, workbook="") -> dict:
    return {
        "version": 1,
        "workbook": str(workbook),
        "panels": deepcopy(panels or []),
        "rows": deepcopy(rows or []),
        "columns": deepcopy(columns or []),
        "axes": deepcopy(axes or []),
        "settings": dict(settings or {}),
    }


def _sheet_table(sheet, required):
    for header in range(1, min(sheet.max_row or 1, 6) + 1):
        names = {str(sheet.cell(header, col).value or "").strip(): col
                 for col in range(1, (sheet.max_column or 1) + 1)}
        if all(name in names for name in required):
            rows = []
            for row in range(header + 1, (sheet.max_row or header) + 1):
                if any(sheet.cell(row, col).value not in (None, "") for col in names.values()):
                    rows.append({name: sheet.cell(row, col).value for name, col in names.items()})
            return rows
    raise ValueError(f"工作表“{sheet.title}”缺少表头：{'、'.join(required)}。")


def read_plot_document(path) -> dict:
    from openpyxl import load_workbook
    path = Path(path)
    book = load_workbook(path, read_only=True, data_only=False, keep_links=False)
    try:
        if not {"数据", "设置"}.issubset(book.sheetnames):
            raise ValueError("工作簿必须保留“数据”和“设置”两张表。")
        points = [{"category": row.get("类别", ""), "value": row.get("数值", ""),
                   "note": row.get("备注说明", "")}
                  for row in _sheet_table(book["数据"], ("类别", "数值"))]
        settings = {str(row["参数"]): row["填写值"]
                    for row in _sheet_table(book["设置"], ("参数", "填写值"))
                    if row.get("参数") not in (None, "", "使用说明")}
        return plot_document(points, settings, workbook=str(path.resolve()))
    finally:
        book.close()


def write_plot_document(path, document) -> Path:
    from openpyxl import Workbook
    path = Path(path)
    book = Workbook()
    data = book.active
    data.title = "数据"
    for col, title in enumerate(("类别", "数值", "备注说明"), 1):
        data.cell(4, col, title)
    for row, item in enumerate(document.get("points", []), 5):
        data.cell(row, 1, item.get("category", ""))
        data.cell(row, 2, item.get("value", ""))
        data.cell(row, 3, item.get("note", ""))
    settings = book.create_sheet("设置")
    for col, title in enumerate(("参数", "填写值", "说明"), 1):
        settings.cell(4, col, title)
    for row, (key, value) in enumerate(document.get("settings", {}).items(), 5):
        settings.cell(row, 1, key)
        settings.cell(row, 2, value)
    book.save(path)
    book.close()
    return path


_LEGACY_SETTING_KEYS = {
    "编号位置": "label_position",
    "编号样式": "label_style",
    "编号顺序": "label_order",
    "适配方式": "fit",
    "画布宽_cm": "width_cm",
    "间距_mm": "gap_mm",
    "边距_mm": "margin_mm",
    "分辨率_dpi": "dpi",
}


def read_matrix_document(path) -> dict:
    from openpyxl import load_workbook
    path = Path(path)
    book = load_workbook(path, read_only=True, data_only=False, keep_links=False)
    try:
        panels = _sheet_table(book["面板"], ("启用", "图片路径", "行组", "列组"))
        rows = _sheet_table(book["行设置"], ("行组", "显示标题"))
        columns = _sheet_table(book["列设置"], ("列组", "显示标题"))
        axes = _sheet_table(book["方向轴"], ("轴ID", "启用")) if "方向轴" in book.sheetnames else []
        settings = {}
        if "设置" in book.sheetnames:
            for row in book["设置"].iter_rows(min_row=5, values_only=True):
                if not row or row[0] is None:
                    continue
                key = str(row[0]).strip()
                value = "" if len(row) < 2 or row[1] is None else str(row[1]).strip()
                canonical = _LEGACY_SETTING_KEYS.get(key, key)
                old = settings.get(canonical)
                if canonical not in settings or (old in (None, "") and value):
                    settings[canonical] = value
        return matrix_document(rows, columns, panels, axes, settings, workbook=str(path.resolve()))
    except KeyError as exc:
        raise ValueError(f"矩阵工作簿缺少工作表：{exc.args[0]}。") from None
    finally:
        book.close()


def scene_document(scene: dict, *, workbook="") -> dict:
    """从已验证场景读取可编辑的矩阵字段，不自行重算排版。"""
    matrix = scene.get("matrix") or {}
    panels = []
    sources = {item.get("source_id", item.get("id")): item for item in scene.get("sources", [])}
    boxes = (scene.get("layout") or {}).get("boxes") or []
    for box in boxes:
        source = sources.get(box.get("source_id"), {})
        panels.append({"启用": "是", "图片路径": source.get("path", ""),
                       "行组": box.get("row_key", ""), "列组": box.get("column_key", ""),
                       "编号": box.get("label", ""), "面板标题": box.get("caption", ""),
                       "适配方式": box.get("fit", "fit")})
    return matrix_document(matrix.get("rows"), matrix.get("columns"), panels,
                           scene.get("axes"), scene.get("style"), workbook=workbook)


def write_matrix_document(path, document) -> Path:
    """经现有引擎写入标准矩阵工作簿，路径解析仍由引擎负责。"""
    import sys
    root = Path(__file__).resolve().parents[1]
    if str(root / "sci-pic") not in sys.path:
        sys.path.insert(0, str(root / "sci-pic"))
    from composite import write_matrix_document as engine_write
    return engine_write(Path(path), document)
