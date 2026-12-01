# -*- coding: utf-8 -*-
"""公共工作流组件：所有页面的运行页脚、日志面板、结果与记录区共用一套。

设计规范见 `gui/DESIGN.md`。这里只放与具体模块无关的控件与状态语义，
不读取项目配置、不拼接 CLI 命令、不做科学计算；页面只提供回调与文案。
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QWidget, QHBoxLayout, QVBoxLayout, QLabel, QPushButton,
                               QPlainTextEdit, QProgressBar, QListWidget, QListWidgetItem,
                               QSplitter, QFrame, QMessageBox, QButtonGroup)


def label(text, name=None, wrap=False):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    if name:
        widget.setObjectName(name)
    if wrap:
        widget.setWordWrap(True)
    return widget


def button(text, callback, primary=False):
    widget = QPushButton(text)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    if primary:
        widget.setObjectName('primary')
    widget.clicked.connect(callback)
    return widget


def open_path(path):
    """系统默认程序打开文件/目录；不存在时给中文提示而不是静默失败。"""
    path = Path(path)
    if path.exists():
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.resolve())))
    else:
        QMessageBox.information(None, '路径尚不存在', f'尚未生成或创建：\n{path}')


class RunBar(QWidget):
    """页脚运行条：目录入口、日志开关、任务摘要、计时、保存状态与主按钮。

    所有模块共用同一位置与主次关系；主按钮是页面上唯一的强调色实心块。
    """

    def __init__(self, *, on_run, on_log, on_open_dir, on_open_result,
                 run_text='开始分析', parent=None):
        super().__init__(parent)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        self.open_dir_button = button('打开项目目录', on_open_dir)
        self.open_result_button = button('打开结果目录', on_open_result)
        self.log_button = button('展开运行日志', on_log)
        for widget in (self.open_dir_button, self.open_result_button, self.log_button):
            row.addWidget(widget)
        row.addStretch()
        self.caption = label('', 'muted')
        self.caption.setWordWrap(False)
        self.timing = label('', 'muted')
        self.state = label('无未保存修改', 'muted')
        for widget in (self.caption, self.timing, self.state):
            row.addWidget(widget)
        self.run_button = button(run_text, on_run, True)
        row.addWidget(self.run_button)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setVisible(False)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addLayout(row)
        outer.addWidget(self.progress)

    def set_caption(self, text, tooltip=None):
        self.caption.setText(text)
        self.caption.setToolTip(tooltip or text)

    def set_timing(self, text):
        self.timing.setText(text)

    def set_dirty(self, dirty, *, dirty_text='● 未保存修改', saved_text='无未保存修改'):
        self.state.setText(dirty_text if dirty else saved_text)
        self.state.setStyleSheet('color:#F0A020;font-weight:600;' if dirty else '')

    def set_state(self, text, *, warning=False):
        self.state.setText(text)
        self.state.setStyleSheet('color:#F0A020;font-weight:600;' if warning else '')

    def set_busy(self, busy):
        self.progress.setVisible(busy)
        if busy:
            self.progress.setRange(0, 0)
        self.run_button.setEnabled(not busy)

    def set_run_text(self, text):
        self.run_button.setText(text)

    def set_run_enabled(self, enabled):
        self.run_button.setEnabled(enabled)


class LogPanel(QWidget):
    """可折叠运行日志：默认收起，失败时展开；不分模块另起一套日志控件。"""

    toggled = Signal(bool)

    def __init__(self, *, on_open=None, parent=None, height=125, placeholder=None):
        super().__init__(parent)
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.addWidget(label('运行日志', 'eyebrow'))
        head.addStretch()
        self.open_button = button('打开日志文件', on_open or (lambda: None))
        head.addWidget(self.open_button)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addLayout(head)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.document().setMaximumBlockCount(4000)
        self.log.setFixedHeight(height)
        if placeholder:
            self.log.setPlaceholderText(placeholder)
        layout.addWidget(self.log)
        self.hide()

    def append(self, text):
        cursor = self.log.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        cursor.insertText(text)
        self.log.setTextCursor(cursor)
        self.log.ensureCursorVisible()

    def clear(self):
        self.log.clear()

    def toggle(self):
        opened = not self.isVisible()
        self.set_open(opened)
        return opened

    def set_open(self, opened):
        self.setVisible(bool(opened))
        self.toggled.emit(bool(opened))

    @property
    def opened(self):
        return self.isVisible()


class SegmentedControl(QWidget):
    """胶囊分段：同一时刻只有一个实心块，与标签页同一套视觉语言。"""

    changed = Signal(int)

    def __init__(self, options, *, parent=None, index=0):
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.buttons = []
        for position, text in enumerate(options):
            widget = QPushButton(text)
            widget.setObjectName('segment')
            widget.setCheckable(True)
            widget.setCursor(Qt.CursorShape.PointingHandCursor)
            self.group.addButton(widget, position)
            row.addWidget(widget)
            self.buttons.append(widget)
        row.addStretch()
        self.group.idClicked.connect(self._clicked)
        self.set_index(index)

    def _clicked(self, index):
        self.changed.emit(index)

    def set_index(self, index, *, notify=False):
        index = max(0, min(index, len(self.buttons) - 1))
        for position, widget in enumerate(self.buttons):
            widget.setChecked(position == index)
        if notify:
            self.changed.emit(index)

    def index(self):
        for position, widget in enumerate(self.buttons):
            if widget.isChecked():
                return position
        return 0


class ResultPane(QWidget):
    """结果浏览区：运行摘要 + 刷新 + 产物列表 + 预览。"""

    def __init__(self, preview, *, on_refresh, extra=(), caption='选择一次运行查看其实际生成的文件',
                 parent=None, split=(180, 500), list_width=140, list_height=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        top = QHBoxLayout()
        self.caption = label(caption, 'muted')
        self.caption.setWordWrap(True)
        top.addWidget(self.caption, 1)
        for text, callback in extra:
            top.addWidget(button(text, callback))
        self.refresh_button = button('刷新结果', on_refresh)
        top.addWidget(self.refresh_button)
        layout.addLayout(top)
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.list = QListWidget()
        self.list.setObjectName('results')
        self.list.setMinimumWidth(list_width)
        if list_height:
            self.list.setFixedHeight(list_height)
        self.preview = preview
        self.splitter.addWidget(self.list)
        self.splitter.addWidget(self.preview)
        self.splitter.setSizes(list(split))
        layout.addWidget(self.splitter, 1)

    def set_caption(self, text, tooltip=None):
        self.caption.setText(text)
        self.caption.setToolTip(tooltip or text)


class HistoryPane(QWidget):
    """运行记录：一行说明 + 列表；回看路径由页面提供。"""

    def __init__(self, *, hint, on_select, parent=None, empty='尚无运行记录',
                 item_height=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.hint = label(hint, 'muted')
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        self.list = QListWidget()
        self.list.setObjectName('history')
        if item_height:
            self.list.setFixedHeight(item_height)
        self.list.currentItemChanged.connect(on_select)
        layout.addWidget(self.list, 1)
        self.empty_text = empty
        self.show_empty()

    def show_empty(self):
        self.list.clear()
        item = QListWidgetItem(self.empty_text)
        item.setFlags(Qt.ItemFlag.NoItemFlags)
        self.list.addItem(item)

    def reset(self):
        self.list.clear()


class SectionTitle(QWidget):
    """页内分组标题：序号 + 标题 + 右侧一句说明。"""

    def __init__(self, index, title, hint='', parent=None):
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)
        row.addWidget(label(f'{index:02}', 'stepNumber'))
        row.addWidget(label(title, 'sectionTitle'))
        if hint:
            note = label(hint, 'muted')
            note.setWordWrap(True)
            row.addWidget(note, 1)
        else:
            row.addStretch()


def divider():
    line = QFrame()
    line.setObjectName('divider')
    line.setFixedHeight(1)
    return line


def scroll_body(widget):
    """把标签页内容包进独立滚动区：页脚常驻，长表单在自己的标签内滚动。"""
    from PySide6.QtWidgets import QScrollArea
    area = QScrollArea()
    area.setObjectName('tabBody')
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setWidget(widget)
    return area

