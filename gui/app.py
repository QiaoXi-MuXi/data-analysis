# -*- coding: utf-8 -*-
"""Data Analysis 本地桌面工作台。"""
from __future__ import annotations

import argparse
import codecs
import csv
import io
from itertools import islice
from copy import deepcopy
from datetime import datetime
import json
import math
import os
import shutil
from pathlib import Path
import sys
import traceback
from tempfile import TemporaryDirectory
import uuid

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True

from PySide6.QtCore import (QObject, QRunnable, QThreadPool, QProcess, QProcessEnvironment,
                            Qt, Signal, Slot, QTimer, QUrl, QSize, QEvent, QPointF)
from PySide6.QtGui import (QDesktopServices, QImageReader, QPixmap, QFont, QFontDatabase, QShortcut,
                           QKeySequence, QIcon, QWheelEvent)
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QFrame, QLabel,
    QPushButton, QVBoxLayout, QHBoxLayout, QFormLayout, QGroupBox, QLineEdit,
    QComboBox, QCheckBox, QFileDialog, QMessageBox, QListWidget, QListWidgetItem,
    QStackedWidget, QTabWidget, QTableWidget, QTableWidgetItem, QHeaderView,
    QPlainTextEdit, QSplitter, QScrollArea, QProgressBar, QAbstractItemView, QGridLayout, QSpinBox, QDoubleSpinBox, QAbstractSpinBox,
    QToolButton, QMenu, QAbstractScrollArea, QToolTip, QSizePolicy)

from model import (PROJECTS, default_options, build_command, list_inputs, as_path,
                   Command, natural_key, CompositeRequest)
import sci_pic as sci_pic_services
import scipic_config
from theme import STYLE, WARNING
from documents import (Document, read_exchange, load_json, flag, resolve_source, digest,
                       nano_config_api, nano_global_problems)
from editor import ConfigEditor
from runs import prepare_run, finish_run, history, save_record
from pdf_preview import render_pdf
from pagekit import (label, button, open_path, RunBar, LogPanel, SegmentedControl,
                     ResultPane, HistoryPane, SectionTitle, divider, scroll_body)


class WheelGuard(QObject):
    """滚轮掠过下拉框、数值框时不再偷换值：事件改交给最近的滚动区，页面照常滚动。

    Qt 默认给 QComboBox / QSpinBox 的 focusPolicy 是 WheelFocus，纯滚动就会把焦点抢过去并改值，
    在检查器这种纵向排满输入框的区域最容易误触。
    """
    def eventFilter(self, watched, event):
        if event.type() != QEvent.Type.Wheel or not isinstance(watched, (QComboBox, QAbstractSpinBox)):
            return False
        area = watched.parentWidget()
        while area is not None and not isinstance(area, QAbstractScrollArea):
            area = area.parentWidget()
        if area is None:
            event.ignore()
            return True
        viewport = area.viewport()
        position = QPointF(viewport.mapFrom(watched, event.position().toPoint()))
        forwarded = QWheelEvent(position, event.globalPosition(), event.pixelDelta(), event.angleDelta(),
                                event.buttons(), event.modifiers(), event.phase(), event.inverted())
        QApplication.sendEvent(viewport, forwarded)
        return True


def setup_appearance(application):
    application.setApplicationName('Data Analysis')
    application.setApplicationDisplayName('数据分析工作台')
    application.setWindowIcon(QIcon(str(HERE / 'assets' / 'app.ico')))
    application.setStyle('Fusion')
    # Windows离屏验证没有系统字体数据库；显式加载已有字体，不安装字体或改系统设置。
    if 'Microsoft YaHei UI' not in QFontDatabase.families():
        fonts = Path(os.environ.get('WINDIR', r'C:\Windows')) / 'Fonts'
        for name in ('msyh.ttc', 'msyhl.ttc', 'georgia.ttf', 'consola.ttf'):
            path = fonts / name
            if path.is_file():
                QFontDatabase.addApplicationFont(str(path))
    application.setFont(QFont('Microsoft YaHei UI', 10))
    application.setStyleSheet(STYLE)
    guard = WheelGuard(application)
    application.installEventFilter(guard)
    application.wheel_guard = guard


class WorkSignals(QObject):
    done = Signal(str, object, object)


class Work(QRunnable):
    def __init__(self, function):
        super().__init__()
        self.function = function
        self.token = uuid.uuid4().hex
        self.signals = WorkSignals()

    def run(self):
        try:
            self.signals.done.emit(self.token, self.function(), None)
        except Exception as exc:
            self.signals.done.emit(self.token, None, str(exc))


class ProcessTask(QObject):
    output = Signal(str)
    finished = Signal(int, str)

    def __init__(self, root, command, parent=None):
        super().__init__(parent)
        self.command = command
        self.process = QProcess(self)
        self.process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.process.setWorkingDirectory(str(command.working_directory))
        env = QProcessEnvironment.systemEnvironment()
        for key, value in {'PYTHONNOUSERSITE': '1', 'PYTHONDONTWRITEBYTECODE': '1',
                           'PYTHONIOENCODING': 'utf-8', 'PYTHONUTF8': '1',
                           'PYTHONUNBUFFERED': '1', 'DATA_ANALYSIS_NO_PAUSE': '1'}.items():
            env.insert(key, value)
        for key in ('PYTHONHOME', 'PYTHONPATH'):
            env.remove(key)
        self.process.setProcessEnvironment(env)
        self.program = str(root / 'python' / 'python.exe')
        self.decoder = codecs.getincrementaldecoder('utf-8')(errors='replace')
        self.completed = False
        self.log_path = root / 'out' / 'gui' / 'logs' / (datetime.now().strftime('%Y%m%d_%H%M%S_') + uuid.uuid4().hex[:6] + '.log')
        self.stream = None
        self.process.readyReadStandardOutput.connect(self.read_output)
        self.process.finished.connect(self.on_finished)
        self.process.errorOccurred.connect(self.on_error)

    def start(self):
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            self.stream = self.log_path.open('x', encoding='utf-8')
        except OSError as exc:
            self.finish(-1, f'无法创建运行日志：{exc}')
            return
        arguments = ['-B', '-u', '-X', 'utf8', str(self.command.script), *self.command.arguments]
        self.emit_text('运行参数：' + json.dumps(arguments[4:], ensure_ascii=False) + '\n')
        self.process.start(self.program, arguments)
        self.process.closeWriteChannel()

    def emit_text(self, text):
        if text:
            if self.stream:
                try:
                    self.stream.write(text)
                    self.stream.flush()
                except OSError:
                    # 日志盘写入失败不终止正在计算/写入的业务进程。
                    self.stream.close()
                    self.stream = None
                    self.output.emit('\n[提示] 日志写入失败，后续信息仅显示在界面。\n')
            self.output.emit(text)

    def read_output(self):
        self.emit_text(self.decoder.decode(bytes(self.process.readAllStandardOutput())))

    def on_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.finish(-1, '启动失败：' + self.process.errorString())

    def on_finished(self, code, status):
        self.read_output()
        self.emit_text(self.decoder.decode(b'', final=True))
        crashed = status == QProcess.ExitStatus.CrashExit
        message = ('进程异常退出，请查看日志。' if crashed else '完成' if code == 0 else
                   '部分图像未生成，请查看日志。' if code == 2 and self.command.script.name == 'plot_raman.py' else
                   f'未完成，退出码 {code}。请查看日志及已生成的部分结果。')
        self.finish(code if not crashed else -1, message)

    def finish(self, code, message):
        if self.completed:
            return
        self.completed = True
        self.emit_text('\n' + message + '\n')
        if self.stream:
            self.stream.close()
            self.stream = None
        self.finished.emit(code, message)


class ImageView(QLabel):
    def __init__(self):
        super().__init__()
        self.original = QPixmap()
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumSize(200, 180)
        self.setText('选择图像后在此预览')
        self.setStyleSheet('background: #F2F2F5; color: #8A8A92; border-radius: 10px;')

    def load(self, path):
        reader = QImageReader(str(path))
        reader.setAutoTransform(True)
        size = reader.size()
        if not size.isValid():
            raise ValueError('无法读取这张图像。')
        reader.setScaledSize(size.scaled(QSize(2400, 1600), Qt.AspectRatioMode.KeepAspectRatio))
        image = reader.read()
        if image.isNull():
            raise ValueError(reader.errorString())
        self.original = QPixmap.fromImage(image)
        self.fit()

    def fit(self):
        if not self.original.isNull():
            self.setPixmap(self.original.scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))

    def set_image(self, image):
        self.original = QPixmap.fromImage(image)
        self.fit()

    def resizeEvent(self, event):
        self.fit()
        super().resizeEvent(event)



def read_sheet(path, sheet=None):
    import openpyxl
    workbook = openpyxl.load_workbook(path, read_only=True, data_only=True, keep_links=False)
    try:
        selected = sheet if sheet in workbook.sheetnames else workbook.sheetnames[0]
        ws = workbook[selected]
        rows = list(ws.iter_rows(max_row=min(ws.max_row or 1, 200), max_col=min(ws.max_column or 1, 40), values_only=True))
        return workbook.sheetnames, selected, rows, ws.max_row or 0
    finally:
        workbook.close()


class NumericPresetCombo(QComboBox):
    def __init__(self, unit, *, allow_zero=False, integer_range=None):
        super().__init__()
        self.unit = unit
        self.allow_zero = allow_zero
        self.integer_range = integer_range
        self.custom_index = None
        self.setEditable(True)
        self.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.lineEdit().setPlaceholderText(f'输入数值（{unit}）或选择预设')
        self.setToolTip(f'可直接输入数值（{unit}），或从下拉菜单选择预设。')
        self.setCompleter(None)
        self.lineEdit().editingFinished.connect(self.commit_text)

    def commit_text(self):
        text = self.currentText().strip()
        if text == self.itemText(self.currentIndex()):
            return
        if not self.set_numeric(text.removesuffix(self.unit).strip()):
            self.setEditText(self.itemText(self.currentIndex()))
            message = (f'请输入 {self.integer_range[0]}–{self.integer_range[1]} 的整数。'
                       if self.integer_range else
                       ('请输入大于或等于零的数值。' if self.allow_zero else '请输入大于零的数值。'))
            QToolTip.showText(self.mapToGlobal(self.rect().bottomLeft()), message, self)

    def set_numeric(self, value):
        try:
            numeric = float(value)
        except (TypeError, ValueError, OverflowError):
            return False
        if not math.isfinite(numeric) or numeric < 0 or (numeric == 0 and not self.allow_zero):
            return False
        if self.integer_range:
            low, high = self.integer_range
            if not numeric.is_integer() or not low <= numeric <= high:
                return False
            numeric = int(numeric)
        index = self.findData(numeric)
        if index < 0:
            text = f'{numeric} {self.unit}'
            if self.custom_index is None:
                self.custom_index = self.count()
                self.addItem(text, numeric)
            else:
                self.setItemData(self.custom_index, numeric)
                self.setItemText(self.custom_index, text)
            index = self.custom_index
            if self.currentIndex() == index:
                self.currentIndexChanged.emit(index)
        self.setCurrentIndex(index)
        self.setEditText(self.itemText(index))
        return True


class ToggleSwitch(QWidget):
    """两选项开关：点按在两个选项间切换，不再使用下拉框。

    对外保留 QComboBox 常用子集接口（currentData / findData / setCurrentIndex /
    currentIndex），便于接入既有表单收集与状态恢复逻辑。
    """

    currentIndexChanged = Signal(int)
    currentTextChanged = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._items: list[tuple[str, object]] = []
        self._index = 0
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        self._track = QPushButton()
        self._track.setCheckable(True)
        self._track.setObjectName('toggleTrack')
        self._track.setCursor(Qt.CursorShape.PointingHandCursor)
        self._track.setFixedSize(52, 26)
        self._track.setToolTip('点按切换两种模式')
        self._knob = QLabel(self._track)
        self._knob.setObjectName('toggleKnob')
        self._knob.setFixedSize(20, 20)
        self._label = QLabel('')
        self._label.setObjectName('toggleLabel')
        row.addWidget(self._track)
        row.addWidget(self._label, 1)
        self._track.toggled.connect(self._on_toggled)

    def addItem(self, text, data=None):
        self._items.append((text, data))
        self._sync_label()

    def count(self) -> int:
        return len(self._items)

    def currentIndex(self) -> int:
        return self._index

    def currentData(self):
        return self._items[self._index][1] if self._items else None

    def currentText(self) -> str:
        return self._items[self._index][0] if self._items else ''

    def findData(self, data) -> int:
        for index, (_, value) in enumerate(self._items):
            if value == data:
                return index
        return -1

    def setCurrentIndex(self, index: int):
        if not (0 <= index < len(self._items)):
            return
        if index == self._index:
            return
        self._set(index)

    def _set(self, index: int):
        self._index = index
        self._track.blockSignals(True)
        self._track.setChecked(index == 1)
        self._track.blockSignals(False)
        self._position_knob()
        self._sync_label()
        self.currentIndexChanged.emit(index)
        self.currentTextChanged.emit(self.currentText())

    def _position_knob(self):
        self._knob.move(29 if self._index == 1 else 3, 3)

    def _on_toggled(self, checked: bool):
        self._set(1 if checked else 0)

    def showEvent(self, event):
        super().showEvent(event)
        self._position_knob()

    def _sync_label(self):
        self._label.setText(self.currentText())

    def setToolTip(self, tip: str):  # noqa: D401 - 兼容既有调用
        self._track.setToolTip(tip)
        super().setToolTip(tip)


class Preview(QWidget):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.path = None
        self.generation = 0
        box = QVBoxLayout(self)
        box.setContentsMargins(12, 12, 12, 12)
        top = QHBoxLayout()
        self.caption = label('选择文件查看内容', 'muted')
        self.caption.setTextFormat(Qt.TextFormat.PlainText)
        self.sheets = QComboBox()
        self.sheets.setVisible(False)
        self.sheets.currentTextChanged.connect(self.change_sheet)
        top.addWidget(self.caption, 1)
        top.addWidget(self.sheets)
        top.addWidget(button('外部打开', lambda: open_path(self.path) if self.path else None))
        box.addLayout(top)
        self.pdf_controls = QWidget()
        pdf_bar = QHBoxLayout(self.pdf_controls)
        pdf_bar.setContentsMargins(0, 0, 0, 0)
        self.previous_page = button('上一页', lambda: self.pdf_page.setValue(self.pdf_page.value()-1))
        self.next_page = button('下一页', lambda: self.pdf_page.setValue(self.pdf_page.value()+1))
        self.pdf_page = QSpinBox()
        self.pdf_page.setRange(1, 1)
        self.pdf_page.setPrefix('第 ')
        self.pdf_page.setSuffix(' 页')
        self.pdf_page.setKeyboardTracking(False)
        self.pdf_page.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.pdf_page.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.pdf_page.setFixedWidth(84)
        self.pdf_page.setAccessibleName('PDF页码')
        self.pdf_page.valueChanged.connect(self.load_pdf)
        self.pdf_count = label('', 'muted')
        pdf_bar.addWidget(self.previous_page)
        pdf_bar.addWidget(self.pdf_page)
        pdf_bar.addWidget(self.pdf_count)
        pdf_bar.addWidget(self.next_page)
        pdf_bar.addStretch()
        box.addWidget(self.pdf_controls)
        self.pdf_controls.hide()
        self.stack = QStackedWidget()
        self.empty = label('选择文件\n图片、PDF、Excel、CSV 和追溯记录可直接预览', 'muted')
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image = ImageView()
        self.table = QTableWidget()
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        for widget in (self.empty, self.image, self.table, self.text):
            self.stack.addWidget(widget)
        box.addWidget(self.stack, 1)

    def reset(self, message='选择文件查看内容'):
        self.generation += 1
        self.path = None
        self.caption.setText('选择文件查看内容')
        self.caption.setToolTip('')
        self.sheets.hide()
        self.pdf_controls.hide()
        self.image.original = QPixmap()
        self.image.clear()
        self.stack.setCurrentWidget(self.empty)
        self.empty.setText(message)

    def show_file(self, path):
        self.reset('正在读取…')
        self.path = Path(path)
        self.generation += 1
        self.caption.setText(self.path.name)
        self.caption.setToolTip(str(self.path))
        self.sheets.setVisible(False)
        self.stack.setCurrentWidget(self.empty)
        self.empty.setText('正在读取…')
        extension = self.path.suffix.casefold()
        if extension in ('.png', '.jpg', '.jpeg', '.bmp', '.webp', '.tif', '.tiff'):
            try:
                self.image.load(self.path)
                self.stack.setCurrentWidget(self.image)
            except Exception as exc:
                self.empty.setText(str(exc))
        elif extension == '.xlsx':
            self.load_sheet(None)
        elif extension == '.pdf':
            self.pdf_page.blockSignals(True)
            self.pdf_page.setRange(1, 1)
            self.pdf_page.setValue(1)
            self.pdf_page.blockSignals(False)
            self.pdf_controls.show()
            self.load_pdf(1)
        elif extension in ('.csv', '.json', '.txt', '.log', '.md'):
            token, path = self.generation, self.path
            def read():
                with path.open('r', encoding='utf-8-sig', errors='replace') as stream:
                    return stream.read(262144)
            def done(value, error):
                if token != self.generation:
                    return
                if error:
                    self.empty.setText(error)
                elif extension == '.csv':
                    try:
                        self.fill_table(list(islice(csv.reader(io.StringIO(value, newline='')), 200)))
                        self.caption.setText(path.name + ' · 最多200行，长文件截取前256KB')
                    except csv.Error:
                        self.empty.setText('CSV字段过长或格式无法解析，请使用外部打开。')
                else:
                    self.text.setPlainText(value)
                    self.caption.setText(path.name + ' · 最多256KB')
                    self.stack.setCurrentWidget(self.text)
            self.owner.submit(read, done)
        else:
            self.empty.setText('此格式请使用“外部打开”查看。')

    def load_pdf(self, number):
        if self.path is None or self.path.suffix.casefold() != '.pdf':
            return
        self.generation += 1
        token, path = self.generation, self.path
        self.previous_page.setEnabled(False)
        self.next_page.setEnabled(False)
        self.pdf_page.setEnabled(False)
        self.pdf_count.setText('正在读取…')
        self.stack.setCurrentWidget(self.empty)
        self.empty.setText('正在渲染PDF页面…')
        def done(frame, error):
            if token != self.generation:
                return
            if error:
                self.pdf_count.setText('预览不可用')
                self.empty.setText(error)
                return
            self.pdf_page.blockSignals(True)
            self.pdf_page.setRange(1, frame.count)
            self.pdf_page.setValue(frame.page)
            self.pdf_page.blockSignals(False)
            self.pdf_page.setEnabled(True)
            self.previous_page.setEnabled(frame.page > 1)
            self.next_page.setEnabled(frame.page < frame.count)
            self.pdf_count.setText(f'共 {frame.count} 页 · 只读缩放预览')
            self.caption.setText(f'{path.name} · 第{frame.page}/{frame.count}页')
            self.image.set_image(frame.image)
            self.stack.setCurrentWidget(self.image)
        self.owner.submit(lambda: render_pdf(path, number), done)

    def change_sheet(self, name):
        if name and self.path:
            self.load_sheet(name)

    def load_sheet(self, sheet):
        self.generation += 1
        token, path = self.generation, self.path
        def done(value, error):
            if token != self.generation:
                return
            if error:
                self.empty.setText('读取失败，请关闭 Excel 后重试：\n' + error)
                self.stack.setCurrentWidget(self.empty)
                return
            names, selected, rows, total = value
            self.sheets.blockSignals(True)
            self.sheets.clear()
            self.sheets.addItems(names)
            self.sheets.setCurrentText(selected)
            self.sheets.blockSignals(False)
            self.sheets.setVisible(True)
            self.caption.setText(f'{path.name} · 前{len(rows)}/{total}行，最多40列 · 只读缓存值')
            self.fill_table(rows)
        self.owner.submit(lambda: read_sheet(path, sheet), done)

    def fill_table(self, rows):
        columns = min(max((len(row) for row in rows), default=0), 40)
        self.table.clear()
        self.table.setRowCount(len(rows))
        self.table.setColumnCount(columns)
        for r, row in enumerate(rows):
            for c, value in enumerate(row[:columns]):
                self.table.setItem(r, c, QTableWidgetItem('' if value is None else str(value)))
        self.table.horizontalHeader().setDefaultSectionSize(145)
        self.stack.setCurrentWidget(self.table)


class ProjectPage(QWidget):
    status_changed = Signal(str, str)

    def __init__(self, window, project, saved):
        super().__init__()
        self.window, self.project, self.root = window, project, window.root
        self.fields = {}
        self.task = None
        self.task_kind = 'analysis'
        self.preparing = False
        self.recording = False
        self.current_run = None
        self.current_record = None
        self.editor = None
        self.globals_table = None
        self.saved_globals = {}
        self.globals_guard = False
        self.project_path = self.root / 'out' / 'gui' / 'projects' / (project.key + '.json')
        self.document = Document(project.key, self.root / project.directory)
        self.result_roots = []
        self.scan_generation = 0
        self.result_generation = 0
        self.input_total = None
        self.setObjectName('workspace')
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 16)
        head = QHBoxLayout()
        head.setSpacing(8)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(label(project.subtitle, 'eyebrow'))
        titles.addWidget(label(project.title, 'title'))
        head.addLayout(titles, 1)
        self.status = label('就绪', 'status')
        head.addWidget(self.status, 0, Qt.AlignmentFlag.AlignVCenter)
        head.addSpacing(8)
        self.save_button = button('保存项目', self.save_project)
        head.addWidget(button('打开项目', self.open_project))
        head.addWidget(self.save_button)
        head.addWidget(button('使用说明', lambda: open_path(self.root / project.directory / 'README.md')))
        layout.addLayout(head)
        layout.addWidget(label(project.note, 'note', True))

        split = QSplitter(Qt.Orientation.Horizontal)
        controls_scroll = QScrollArea()
        controls_scroll.setWidgetResizable(True)
        self.controls = QWidget()
        control_layout = QVBoxLayout(self.controls)
        control_layout.setContentsMargins(0, 0, 9, 0)
        controls_scroll.setWidget(self.controls)
        controls_scroll.setMinimumWidth(300)
        io, form = self.group('01  输入与输出')
        self.io_form = form
        self.path_field(form, 'input', '输入目录', directory=True)
        if project.key in ('Ra', 'Raman'):
            modes = ([('使用界面中的项目配置', 'config'), ('扫描目录 / 单独处理', 'directory')]
                     if project.key == 'Ra' else
                     [('多峰堆叠（表格配置）', 'config'), ('单谱（扫描目录）', 'directory'),
                      ('多峰比对（基准对比）', 'compare'), ('Montage 拼图（实物图 + 各位置谱）', 'montage'),
                      ('分层批次展示', 'batch_display')])
            if len(modes) == 2:
                self.toggle(form, 'mode', '处理模式', modes)
            else:
                self.combo(form, 'mode', '处理模式', modes)
            if project.key == 'Raman':
                self.config_field = self.path_field(form, 'config', '堆叠/对比配置表', file=True)
                form.addRow(label('单谱/拼图/批次展示不需要该表；留空项由分析程序自动发现。', 'muted', True))
            form.addRow(label('在“数据与配置”直接编辑，或导入 JSON / Excel / CSV。', 'muted', True))
            self.mode_hint = label('', 'muted', True)
            form.addRow(self.mode_hint)
            form.addRow(button('从输入目录导入样本（可选替换/追加）', self.import_config))
        if project.key == 'Nano':
            form.addRow(label('参与方式：在“01 数据与配置”勾选启用行并填样品/测点；'
                              '运行前界面把启用行与全局参数冻结成 config.xlsx 快照，原配置表与 xls 只读。', 'muted', True))
        if project.key == 'ER':
            self.path_field(form, 'template', '模板（留空自动识别）', file=True)
        self.path_field(form, 'output', '结果父目录（每次新建独立运行）', directory=True)
        if project.key == 'CLSM':
            self.path_field(form, 'xlsx', '结果工作簿（使用文件名）', save=True)
            form.addRow(label('GUI 将工作簿保存到本次运行目录；此处仅使用文件名。', 'muted', True))
        control_layout.addWidget(io)
        params, pf = self.group('02  分析参数')
        if project.key == 'Ra':
            self.combo(pf, 'types', '数据类型', [('全部', 'all'), ('仅BMP / 图片', 'bmp'), ('仅DAT', 'dat')])
            self.line(pf, 'batch', '每组数量', '留空处理全部启用行')
            self.check(pf, 'no_plot', '只计算，不生成图像')
        elif project.key == 'Raman':
            self.raman_form = pf
            self.line(pf, 'xmin', '区间下限 / cm⁻¹', '留空自动取数据波数范围')
            self.line(pf, 'xmax', '区间上限 / cm⁻¹', '留空自动取数据波数范围')
            self.line(pf, 'height', '峰高阈值', '5；基准对比使用逐样品阈值')
            self.line(pf, 'peak_label_font_size_pt', '峰标注字号 / pt', '留空沿用绘图样式，例如 12')
            self.line(pf, 'series_colors', '系列配色（谱线及峰标注）', '例如 #C0392B;#2471A3')
            self.series_color_hint = label('峰标注与对应谱线共用颜色。拼图配置表可为单条谱指定颜色。', 'muted', True)
            pf.addRow(self.series_color_hint)
            self.line(pf, 'shift', '峰位校正 / cm⁻¹', '仅单谱、拼图和基准对比生效')
            self.mode_config_box = self.path_field(pf, 'mode_config',
                                                   '拼图/批次配置表（留空自动发现）', file=True)
        elif project.key == 'CLSM':
            self.combo(pf, 'input_format', '输入格式', [('自动 / 同名TXT优先', 'auto'), ('仅TXT', 'txt'), ('仅LSM', 'lsm')])
            self.line(pf, 'count', '取样分区数')
            self.line(pf, 'strip', '条带宽度 / µm')
            self.line(pf, 'seed', '随机种子')
            self.line(pf, 'attempts', '每区最多候选数')
            self.line(pf, 'dy', 'Y步距 / µm', '留空沿用输入规则')
            self.check(pf, 'no_plot', '只计算，不生成图像')
        elif project.key == 'Nano':
            pf.addRow(label('E/H 由卸载段与面积系数计算，阈值见下方“全局参数”；'
                            '输出目录内的既往产物会被分析程序先行清理（保留子目录）。', 'muted', True))
            self.check(pf, 'no_plot', '只计算，不生成图像')
            self.check(pf, 'no_curves', '不解析原始载荷–位移曲线（只保留汇总）')
        else:
            pf.addRow(label('保留完整票据名称、模板样式和合并单元格。\n生成当天日期；品名与金额请在结果中复核。', 'muted', True))
        control_layout.addWidget(params)
        if project.key == 'Nano':
            control_layout.addWidget(self.nano_globals_group())
        if project.key == 'Raman':
            advanced, af = self.advanced_group('高级设置：基准对比与激光线排除（点击展开）')
            self.raman_advanced = af
            self.path_field(af, 'compare_reference', '基准光谱 TXT', file=True,
                            filters='TXT 光谱 (*.txt)')
            self.line(af, 'reference_height', '基准峰高阈值', '留空自动计算')
            self.line(af, 'compare_tolerance', '匹配容差 / cm⁻¹', '10')
            self.check(af, 'compare_normalize', '对比图逐谱归一化')
            self.line(af, 'zero_guard', '激光线排除半宽 / cm⁻¹', '50；0 表示关闭')
            control_layout.addWidget(advanced)
        if project.key == 'CLSM':
            calibrate, cf = self.advanced_group('高级设置：LSM 高度标定（未确认前保持默认）')
            self.toggle(cf, 'lsm_mode', '标定策略', [('要求外部标定', 'require-calibration'), ('待核验试算', 'metadata-pending')])
            self.line(cf, 'scale', '有符号比例 / µm', '未确认请留空')
            self.line(cf, 'offset', '高度偏移 / µm')
            control_layout.addWidget(calibrate)
        control_layout.addStretch()

        self.tabs = QTabWidget()
        files_box = QWidget()
        fl = QVBoxLayout(files_box)
        top = QHBoxLayout()
        self.file_count = label('点击刷新读取输入', 'muted')
        top.addWidget(self.file_count, 1)
        top.addWidget(button('刷新输入', self.refresh_inputs))
        fl.addLayout(top)
        self.files = QTableWidget(0, 3)
        self.files.setHorizontalHeaderLabels(['文件', '类型', '位置'])
        self.files.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.files.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.files.setAlternatingRowColors(True)
        files_header = self.files.horizontalHeader()
        files_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        files_header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        files_header.resizeSection(1, 90)
        files_header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.input_preview = None
        if project.key == 'ER':
            input_split = QSplitter(Qt.Orientation.Horizontal)
            self.input_preview = Preview(window)
            self.input_preview.reset('选择输入票据查看图片或PDF；原始文件只读')
            self.files.setMinimumWidth(180)
            input_split.addWidget(self.files)
            input_split.addWidget(self.input_preview)
            input_split.setSizes([380, 440])
            fl.addWidget(input_split, 1)
            self.files.currentCellChanged.connect(self.select_input)
        else:
            fl.addWidget(self.files)
        fl.addWidget(label('列表用于核对输入，最终处理范围由模式、Excel启用行及正式分析程序决定。', 'muted', True))
        if project.key in ('Ra', 'Raman', 'Nano'):
            try:
                remembered = (saved or {}).get('_project_file')
                source = as_path(remembered, self.root) if remembered else self.project_path if self.project_path.exists() else as_path((saved or {}).get('config') or default_options(self.root, project)['config'], self.root)
                if source.is_file():
                    self.document = read_exchange(source, project.key)
                elif remembered:
                    raise ValueError(f'上次打开的项目不存在：{source}；请重新选择项目')
            except Exception as exc:
                self.append_startup_error = str(exc)
            self.editor = ConfigEditor(self.document, submit=window.submit)
            self.editor.can_replace = self.confirm_replace
            self.editor.changed.connect(self.update_dirty)
            self.editor.imported.connect(self.project_imported)
            self.editor.save_as_requested.connect(lambda: self.save_project(save_as=True))
            if project.key == 'Nano':
                self.load_nano_globals(self.document)
            self.tabs.addTab(self.editor, '01  数据与配置')
            self.tabs.addTab(controls_scroll, '运行设置')
            files_box.setParent(self)
            files_box.hide()
        else:
            self.tabs.addTab(files_box, '01  输入文件')
            self.tabs.addTab(controls_scroll, '运行设置')
            try:
                source = as_path((saved or {}).get('_project_file'), self.root) if (saved or {}).get('_project_file') else self.project_path
                if source.exists():
                    self.document = load_json(source, project.key)
            except (OSError, ValueError) as exc:
                self.append_startup_error = str(exc)
        self.history_pane = HistoryPane(
            hint='每次运行保留配置、输入摘要、日志及独立结果；最多列出最近200次。双击记录回看本次结果。',
            on_select=self.select_history)
        self.history_list = self.history_pane.list
        self.history_box = QWidget()
        hl = QVBoxLayout(self.history_box)
        hl.addWidget(self.history_pane)
        self.tabs.addTab(self.history_box, '02  运行记录')
        result_box = QWidget()
        rl = QVBoxLayout(result_box)
        self.preview = Preview(window)
        self.result_pane = ResultPane(
            self.preview, on_refresh=self.refresh_results,
            extra=(('创建 SCI-Pic 副本', self.send_result_to_scipic),))
        self.result_caption = self.result_pane.caption
        self.results = self.result_pane.list
        self.results.currentItemChanged.connect(self.select_result)
        rl.addWidget(self.result_pane)
        self.result_tab = self.tabs.addTab(result_box, '03  分析结果')

        self.tabs.currentChanged.connect(self.tab_changed)
        split.addWidget(self.tabs)
        split.setSizes([360, 740])
        split.setStretchFactor(1, 1)
        split.setChildrenCollapsible(False)
        # 窄窗口（1366×768 在 125% 缩放下约 1093×614）放不下时横向滚动，而不是把检查器裁掉。
        body = QScrollArea()
        body.setObjectName('pageBody')
        body.setWidgetResizable(True)
        body.setFrameShape(QFrame.Shape.NoFrame)
        body.setWidget(split)
        self.body_scroll = body
        layout.addWidget(body, 1)

        self.run_bar = RunBar(on_run=self.start_analysis, on_log=self.toggle_log,
                              on_open_dir=lambda: open_path(self.root / project.directory),
                              on_open_result=self.open_output)
        self.run_button = self.run_bar.run_button
        self.task_caption = self.run_bar.caption
        self.timing_label = self.run_bar.timing
        self.save_state_label = self.run_bar.state
        self.log_toggle = self.run_bar.log_button
        self.progress = self.run_bar.progress
        layout.addWidget(self.run_bar)
        self.clock = QTimer(self)
        self.clock.setInterval(1000)
        self.clock.timeout.connect(self.tick_clock)
        self.run_started = None
        self.log_panel = LogPanel(on_open=self.open_log,
                                  placeholder='就绪。分析过程在后台运行，切换项目不会中断任务。')
        self.logs_container = self.log_panel
        self.log = self.log_panel.log
        layout.addWidget(self.log_panel)


        values = default_options(self.root, project)
        if isinstance(saved, dict):
            values.update({k: v for k, v in saved.items() if k in values and isinstance(v, (str, bool))})
        values.update({k: v for k, v in self.document.options.items() if k in values and isinstance(v, (str, bool))})
        for key, widget in self.fields.items():
            value = values[key]
            if isinstance(widget, (QComboBox, ToggleSwitch)):
                index = widget.findData(value)
                widget.setCurrentIndex(max(index, 0))
            elif isinstance(widget, QCheckBox):
                widget.setChecked(bool(value))
            else:
                widget.setText(str(value))
        if 'mode' in self.fields:
            self.fields['mode'].currentIndexChanged.connect(self.mode_changed)
            self.mode_changed()
        self.document.options = self.values()
        self.saved_options = deepcopy(self.values())
        for widget in self.fields.values():
            signal = (widget.currentIndexChanged if isinstance(widget, (QComboBox, ToggleSwitch))
                      else widget.toggled if isinstance(widget, QCheckBox)
                      else widget.textChanged)
            signal.connect(self.update_dirty)
        self.update_dirty()
        if getattr(self, 'append_startup_error', None):
            self.append_log('项目配置未能打开，来源文件保持不变：' + self.append_startup_error + '\n')
            self.show_log(True)
        self.refresh_history()

    def show_log(self, opened):
        """展开/收起日志与按钮文案只在一处维护，四个分析页同一行为。"""
        self.log_panel.set_open(opened)
        self.log_toggle.setText('收起运行日志' if opened else '展开运行日志')

    def advanced_group(self, title):
        """可折叠的低频参数区：默认收起，避免常用任务被一屏无关字段淹没。"""
        container = QWidget()
        outer = QVBoxLayout(container)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(4)
        toggle = QToolButton()
        toggle.setObjectName('advanced_toggle')
        toggle.setText(title)
        toggle.setCheckable(True)
        toggle.setChecked(False)
        toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        toggle.setArrowType(Qt.ArrowType.RightArrow)
        toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        body = QGroupBox()
        form = QFormLayout(body)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        form.setVerticalSpacing(9)
        body.setVisible(False)

        def sync(checked):
            body.setVisible(checked)
            toggle.setArrowType(Qt.ArrowType.DownArrow if checked else Qt.ArrowType.RightArrow)

        toggle.toggled.connect(sync)
        outer.addWidget(toggle)
        outer.addWidget(body)
        return container, form

    def group(self, title):
        group = QGroupBox(title)
        form = QFormLayout(group)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        form.setVerticalSpacing(9)
        return group, form

    def line(self, form, key, title, placeholder=''):
        widget = QLineEdit()
        widget.setPlaceholderText(placeholder)
        widget.setObjectName(key)
        self.fields[key] = widget
        form.addRow(title, widget)
        return widget

    def path_field(self, form, key, title, *, directory=False, file=False, save=False,
                   filters='Excel (*.xlsx)'):
        box = QWidget()
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 0, 0, 0)
        widget = QLineEdit()
        widget.setObjectName(key)
        widget.textChanged.connect(widget.setToolTip)
        self.fields[key] = widget
        def choose():
            current = widget.text() or str(self.root / self.project.directory)
            if directory:
                selected = QFileDialog.getExistingDirectory(self, title, current)
            elif save:
                selected, _ = QFileDialog.getSaveFileName(self, title, current, filters)
            else:
                selected, _ = QFileDialog.getOpenFileName(self, title, current, filters)
            if selected:
                widget.setText(selected)
        row.addWidget(widget, 1)
        choose_button = button('选择', choose)
        choose_button.setMaximumWidth(56)
        row.addWidget(choose_button)
        form.addRow(title, box)
        return box

    def combo(self, form, key, title, choices):
        widget = QComboBox()
        widget.setObjectName(key)
        for text, value in choices:
            widget.addItem(text, value)
        self.fields[key] = widget
        form.addRow(title, widget)

    def toggle(self, form, key, title, choices):
        widget = ToggleSwitch()
        widget.setObjectName(key)
        for text, value in choices:
            widget.addItem(text, value)
        self.fields[key] = widget
        form.addRow(title, widget)

    def check(self, form, key, title):
        widget = QCheckBox(title)
        self.fields[key] = widget
        form.addRow(widget)

    def values(self):
        values = default_options(self.root, self.project)
        for key, widget in self.fields.items():
            if isinstance(widget, (QComboBox, ToggleSwitch)):
                values[key] = widget.currentData()
            elif isinstance(widget, QCheckBox):
                values[key] = widget.isChecked()
            else:
                values[key] = widget.text().strip()
        return values

    def task_caption_text(self):
        """一行说明本次要跑什么：模式、关键输入限制和输出位置，不展开方法学。"""
        try:
            values = self.values()
        except Exception:
            return ''

        def name(key):
            value = str(values.get(key, '') or '').strip()
            return Path(value).name or value or '未选择'

        if self.project.key == 'Raman':
            mode = values.get('mode', 'config')
            label = {'config': '堆叠对比', 'directory': '单谱扫描', 'compare': '基准对比',
                     'montage': '拼图', 'batch_display': '分层批次展示'}.get(mode, mode)
            table = ''
            if mode in ('config', 'compare'):
                table = f' · {name("config")}'
            elif mode in ('montage', 'batch_display') and str(values.get('mode_config', '')).strip():
                table = f' · {name("mode_config")}'
            elif mode == 'directory':
                table = ' · 区间自动'
            return f'本次任务：{label} · 输出 {name("output")}{table}'
        if self.project.key == 'CLSM':
            fmt = {'auto': 'TXT/LSM 自动', 'txt': '仅 TXT', 'lsm': '仅 LSM'}.get(values.get('input_format'), '输入格式待定')
            calib = '要求外部标定' if values.get('lsm_mode') == 'require-calibration' else '待核验试算'
            return f'本次任务：槽宽/槽深 · {fmt} · {calib} · 不清理 out'
        if self.project.key == 'Ra':
            mode = '界面启用行' if values.get('mode') == 'config' else '扫描目录'
            return f'本次任务：Ra 粗糙度 · {mode} · 输出 {name("output")}'
        if self.project.key == 'ER':
            return f'本次任务：验收单 · 输出 {name("output")}（每次新建，不覆盖）· 品名与金额需人工复核'
        if self.project.key == 'Nano':
            rows = [row for row in (self.editor.document.rows if self.editor else self.document.rows)
                    if flag(row.get('enabled'), True)]
            globals_map = self.globals_values() if self.globals_table is not None else {}
            load = globals_map.get('参考载荷_mN') or '30'
            fmt = globals_map.get('输出格式') or 'png'
            extras = []
            if not self.fields.get('no_plot') or not self.fields['no_plot'].isChecked():
                extras.append(f'出图 {fmt}')
            if self.fields.get('no_curves') and self.fields['no_curves'].isChecked():
                extras.append('不解析曲线')
            tail = ' · ' + ' · '.join(extras) if extras else ''
            return (f'本次任务：纳米压痕 E/H · {len(rows)} 个启用文件 · 参考载荷 {load} mN'
                    f' · 输出 {name("output")}{tail}')
        return f'本次任务：SCI-Pic · 输出 {name("output")}'

    def refresh_caption(self):
        if hasattr(self, 'task_caption'):
            text = self.task_caption_text()
            if getattr(self, 'input_total', None):
                text += f' · {self.input_total} 份输入'
            self.task_caption.setText(text)
            self.task_caption.setToolTip(text)

    def tick_clock(self):
        if self.run_started is None:
            return
        elapsed = int((datetime.now() - self.run_started).total_seconds())
        self.timing_label.setText(f'已运行 {elapsed} 秒')

    def nano_globals_group(self):
        """Nano 全局参数表：参数/填写值/说明三列，与 config.xlsx 的「全局设置」同构。"""
        box = QGroupBox('03  全局参数（单位与阈值）')
        layout = QVBoxLayout(box)
        layout.addWidget(label('留空沿用模块默认值（config.json）。此处填写的值随本次快照写入，'
                              '不改动原 config.xlsx；数值是否合理以报告为准。', 'muted', True))
        table = QTableWidget(0, 3)
        table.setObjectName('nanoGlobals')
        table.setHorizontalHeaderLabels(['参数', '填写值', '说明'])
        table.setAlternatingRowColors(True)
        table.setMinimumHeight(220)
        table.verticalHeader().setDefaultSectionSize(30)
        header = table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        header.resizeSection(1, 150)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        api = nano_config_api(self.root / self.project.directory)
        for key in api.GLOBAL_KEYS:
            row = table.rowCount()
            table.insertRow(row)
            name = QTableWidgetItem(key)
            name.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            name.setToolTip(key)
            value = QTableWidgetItem('')
            value.setToolTip('留空沿用默认值')
            note = QTableWidgetItem(api.GLOBAL_DOC.get(key, ''))
            note.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            table.setItem(row, 0, name)
            table.setItem(row, 1, value)
            table.setItem(row, 2, note)
        table.itemChanged.connect(self.nano_globals_changed)
        layout.addWidget(table, 1)
        self.globals_table = table
        return box

    def globals_values(self):
        if self.globals_table is None:
            return {}
        values = {}
        for row in range(self.globals_table.rowCount()):
            key = self.globals_table.item(row, 0)
            value = self.globals_table.item(row, 1)
            text = (value.text() if value else '').strip()
            if key and text:
                values[key.text()] = text
        return values

    def load_nano_globals(self, document):
        if self.globals_table is None:
            return
        stored = (getattr(document, 'metadata', None) or {}).get('globals') or {}
        self.globals_guard = True
        try:
            for row in range(self.globals_table.rowCount()):
                key = self.globals_table.item(row, 0).text()
                self.globals_table.item(row, 1).setText(str(stored.get(key, '')))
        finally:
            self.globals_guard = False
        self.saved_globals = deepcopy(self.globals_values())

    def nano_globals_changed(self, *unused):
        if self.globals_guard:
            return
        self.update_dirty()

    def mode_changed(self):
        mode = self.fields['mode'].currentData()
        configured = mode == 'config'
        managed = mode in ('config', 'compare')
        if self.project.key == 'Ra':
            self.mode_hint.setText('分析使用界面启用行；输入目录用于追加新样本。' if configured else
                                   '目录扫描不读取项目表格，DAT去噪和高通默认关闭。')
        elif mode == 'compare':
            self.mode_hint.setText('一个基准谱对多个启用样品；逐样品峰阈值，归一化、容差和区间为全局设置。')
        elif mode == 'montage':
            self.mode_hint.setText('每个样品一张图：上方实物照片，下方该样品各位置的谱；'
                                   '不填配置表时按 <组名>-1-1 图片与 <组名>-<序号> TXT 自动配对。')
        elif mode == 'batch_display':
            self.mode_hint.setText('多个基准 × 两组 × 多点位的分层展示：总览 → 单点 → 重复 → 对照 → 指标，'
                                   '生成可离线打开的 index.html；区间可选，峰高阈值不参与。')
        elif configured:
            self.mode_hint.setText('堆叠只做视觉对照；归一化、顺序和逐行参数由界面配置。')
        else:
            self.mode_hint.setText('单谱模式区间留空则自动使用输入数据的波数范围；扫描目录不读取项目表格。')
        if self.editor:
            self.editor.document.options = self.values()
            self.editor.sync_mode()
            self.editor.setEnabled(managed and not self.preparing and
                                   (not self.task or self.task.completed))
        if self.project.key == 'Raman':
            compare = mode == 'compare'
            self.fields['series_colors'].setEnabled(not compare)
            self.series_color_hint.setText(
                '多峰比对图使用状态色区分匹配、缺失和新增。' if compare else
                '峰标注与对应谱线共用颜色。拼图配置表可为单条谱指定颜色。')
            needs_table = mode in ('config', 'compare')
            needs_auto_config = mode in ('montage', 'batch_display')
            self.fields['shift'].setEnabled(mode in ('directory', 'compare', 'montage'))
            self.fields['height'].setEnabled(mode in ('config', 'directory', 'montage'))
            self.fields['zero_guard'].setEnabled(mode in ('config', 'directory', 'montage'))
            for key in ('compare_reference', 'reference_height', 'compare_tolerance',
                        'compare_normalize'):
                self.fields[key].setEnabled(compare)
            self.set_row_visible(self.io_form, self.config_field, needs_table)
            self.set_row_visible(self.raman_form, self.mode_config_box, needs_auto_config)
            self.sync_mode_table(mode)
            reference = self.fields['compare_reference']
            reference.setToolTip('选择基准光谱 TXT；匹配只表示峰位差在容差内，不代表物相鉴定。'
                                 if compare else '仅在基准对比模式使用')
        self.refresh_caption()

    def sync_mode_table(self, mode):
        """堆叠/基准对比各用一张表；当前仍是另一模式的默认表时自动切到该模式的表。"""
        widget = self.fields['config']
        current = Path(widget.text().strip())
        target = self.root / self.project.directory / ('stack.xlsx' if mode == 'config' else 'compare.xlsx')
        if mode not in ('config', 'compare') or current.name not in ('stack.xlsx', 'compare.xlsx'):
            return
        if target.is_file() and current.resolve() != target.resolve():
            widget.setText(str(target))

    def set_row_visible(self, form, widget, visible):
        row, _role = form.getWidgetPosition(widget)
        if row >= 0:
            form.setRowVisible(row, bool(visible))

    def import_config(self):
        if self.preparing or (self.task and not self.task.completed) or not self.editor:
            return
        self.editor.import_from_input()

    def tab_changed(self, index):
        if self.tabs.widget(index) is self.history_box:
            self.refresh_history()

    def dirty(self):
        options_dirty = hasattr(self, 'saved_options') and self.values() != self.saved_options
        globals_dirty = self.globals_table is not None and self.globals_values() != self.saved_globals
        return (self.editor is not None and self.editor.dirty()) or options_dirty or globals_dirty

    def update_dirty(self, *unused):
        if not hasattr(self, 'save_state_label') or not hasattr(self, 'saved_options'):
            return
        dirty = self.dirty()
        # 顶部状态点 + 底部一句话；不靠星号标记，保存键在未保存时自己变成强调色。
        self.run_bar.set_dirty(dirty)
        self.save_button.setText('保存项目')
        self.save_button.setProperty('dirty', dirty)
        self.save_button.style().unpolish(self.save_button)
        self.save_button.style().polish(self.save_button)
        self.refresh_caption()
        if self.editor:
            values = self.values()
            if self.editor.document.options != values:
                self.editor.document.options = values
                self.editor.schedule_validation()

    def confirm_replace(self):
        if not self.dirty():
            return True
        answer = QMessageBox.question(self, '打开另一份配置', '当前项目有未保存修改。是否先保存？',
            QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Save)
        return self.save_project() if answer == QMessageBox.StandardButton.Save else answer == QMessageBox.StandardButton.Discard

    def apply_options(self, values):
        for key, widget in self.fields.items():
            if key not in values:
                continue
            value = values[key]
            if isinstance(widget, QComboBox):
                index = widget.findData(value)
                if index >= 0:
                    widget.setCurrentIndex(index)
            elif isinstance(widget, QCheckBox):
                widget.setChecked(bool(value))
            else:
                widget.setText(str(value))

    def project_imported(self, document):
        self.document = document
        self.apply_options(document.options)
        self.document.options = self.values()
        self.saved_options = deepcopy(self.values())
        self.load_nano_globals(document)
        self.update_dirty()

    def open_project(self):
        if self.preparing or (self.task and not self.task.completed):
            return
        if self.editor:
            self.editor.import_file()
            return
        path, _ = QFileDialog.getOpenFileName(self, '打开项目参数', str(self.project_path.parent), '项目 (*.json)')
        if path:
            try:
                document = load_json(path, self.project.key)
                if self.confirm_replace():
                    self.project_imported(document)
            except (OSError, ValueError) as exc:
                QMessageBox.warning(self, '无法打开项目', str(exc))

    def save_project(self, checked=False, *, save_as=False):
        self.save_button.setFocus()
        document = self.editor.document if self.editor else self.document
        destination = document.path or self.project_path
        if save_as:
            selected, _ = QFileDialog.getSaveFileName(self, '项目另存为（选择新文件名）', str(destination), '项目 (*.json)')
            if not selected:
                return False
            destination = Path(selected).resolve()
        try:
            document.options = self.values()
            if self.globals_table is not None:
                document.metadata = dict(document.metadata or {}, globals=self.globals_values())
            backup = document.save(destination)
            self.document = document
            self.saved_options = deepcopy(self.values())
            if self.globals_table is not None:
                self.saved_globals = deepcopy(self.globals_values())
            if self.editor:
                self.editor.mark_saved()
            self.update_dirty()
            self.window.save_state()
            self.window.statusBar().showMessage('已保存：' + str(destination) + (f'；备份：{backup}' if backup else ''), 12000)
            return True
        except (OSError, ValueError, TypeError) as exc:
            QMessageBox.warning(self, '项目未保存', str(exc) + '\n编辑内容仍保留，可使用“另存为”。')
            return False

    def toggle_log(self):
        visible = self.log_panel.toggle()
        self.log_toggle.setText('收起运行日志' if visible else '展开运行日志')

    def refresh_history(self):
        selected = self.current_run.record['id'] if self.current_run else None
        self.history_list.blockSignals(True)
        self.history_list.clear()
        labels = {'success': '已完成', 'partial': '部分成功', 'failed': '失败', 'review': '输入变化，需复核', 'running': '未记录结束', 'prepared': '已准备'}
        for entry in history(self.root, self.project.key):
            status = '运行中' if selected == entry.get('id') and self.task and not self.task.completed else labels.get(entry.get('status'), '待检查')
            item = QListWidgetItem(f'{entry.get("started", "")}    {status}\n{entry.get("input_count", 0)} 份输入  ·  {entry.get("id", "")}')
            item.setData(Qt.ItemDataRole.UserRole, entry)
            item.setToolTip(str(entry.get('record_path', '')))
            self.history_list.addItem(item)
        self.history_list.blockSignals(False)

    def select_history(self, item, previous):
        if not item:
            return
        try:
            entry = item.data(Qt.ItemDataRole.UserRole)
            record = json.loads(Path(entry['record_path']).read_text(encoding='utf-8'))
            if record.get('module') != self.project.key:
                raise ValueError('记录所属项目不匹配')
            self.current_record = record
            self.result_roots = tuple(Path(p) for p in record.get('result_roots', []))
            self.refresh_results()
            self.tabs.setCurrentIndex(self.result_tab)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.append_log('无法打开运行记录：' + str(exc) + '\n')

    def refresh_inputs(self):
        self.scan_generation += 1
        generation = self.scan_generation
        self.file_count.setText('正在读取…')
        values = self.values()
        def done(result, error):
            if generation != self.scan_generation:
                return
            self.files.setRowCount(0)
            if self.input_preview:
                self.input_preview.reset('选择输入票据查看内容')
            if error:
                self.file_count.setText('读取失败，请检查路径或配置')
                self.file_count.setToolTip(error)
                self.append_log('输入检查：' + error + '\n')
                return
            paths, truncated = result
            self.input_total = len(paths)
            self.file_count.setText(f'{len(paths)} 份输入' + ('（仅显示前2000份）' if truncated else ''))
            self.refresh_caption()
            self.file_count.setToolTip('')
            self.files.setRowCount(len(paths))
            for i, path in enumerate(paths):
                for col, text in enumerate((path.name, path.suffix.upper().lstrip('.'), str(path.parent))):
                    self.files.setItem(i, col, QTableWidgetItem(text))
                self.files.item(i, 0).setData(Qt.ItemDataRole.UserRole, str(path))
        if self.editor and values['mode'] == 'config':
            frozen = deepcopy(self.editor.document)
            frozen.options = deepcopy(values)
            def configured_inputs():
                paths = [resolve_source(frozen, row, values) for row in frozen.rows if flag(row.get('enabled'), True)]
                return paths[:2000], len(paths) > 2000
            self.window.submit(configured_inputs, done)
        else:
            self.window.submit(lambda: list_inputs(self.root, self.project, values), done)

    def select_input(self, row, column, previous_row, previous_column):
        if self.input_preview and row >= 0:
            item = self.files.item(row, 0)
            if item and item.data(Qt.ItemDataRole.UserRole):
                self.input_preview.show_file(item.data(Qt.ItemDataRole.UserRole))

    def refresh_results(self):
        self.result_generation += 1
        generation = self.result_generation
        values = self.values()
        try:
            output = as_path(values['output'], self.root)
        except ValueError:
            return
        record = deepcopy(self.current_record)
        roots = tuple(self.result_roots)
        self.results.clear()
        self.preview.reset('选择运行记录查看结果' if record is None else '选择本次生成的文件查看内容')
        status_name = {'success': '已完成', 'partial': '部分成功', 'failed': '失败', 'review': '需复核', 'running': '运行中', 'prepared': '已准备'}
        self.result_caption.setText('尚未选择运行；旧结果仍保留在原目录' if record is None else
                                    f'{record.get("id", "")}  ·  {status_name.get(record.get("status"), "待检查")}  ·  仅本次产物')
        def find():
            found = set()
            if record and record.get('status') not in ('running', 'prepared'):
                # 已结束的任务只使用产物清单；目录里后来增加的文件不会混入。
                candidates = (Path(p) for p in record.get('files', []))
                return [p for p in candidates if p.is_file() and p.suffix.casefold() in ('.png', '.jpg', '.jpeg', '.xlsx', '.csv', '.json', '.pdf', '.log')][:2000]
            for path in roots if record else ():
                candidates = (path,) if path.is_file() else path.rglob('*') if path.is_dir() else ()
                for item in candidates:
                    if item.is_file() and not item.name.startswith('~$') and item.suffix.casefold() in ('.png', '.jpg', '.jpeg', '.xlsx', '.csv', '.json'):
                        # ER默认输出目录为模块根目录，只展示生成验收单和out，避免把输入票据列为结果。
                        if self.project.key == 'ER' and output == self.root / 'ER' and not item.is_relative_to(output / 'out') and not item.name.startswith('物品验收单_'):
                            continue
                        found.add(item)
                        if len(found) >= 2000:
                            break
            return sorted(found, key=lambda p: (p.suffix != '.xlsx', str(p).casefold()))[:2000]
        def done(paths, error):
            if generation != self.result_generation:
                return
            if error:
                self.append_log('结果扫描：' + error + '\n')
                return
            for path in paths:
                try:
                    display = str(path.relative_to(output))
                except ValueError:
                    display = path.name
                item = QListWidgetItem(display)
                item.setData(Qt.ItemDataRole.UserRole, str(path))
                item.setToolTip(str(path))
                self.results.addItem(item)
            if paths:
                self.results.setCurrentRow(0)
            self.result_caption.setText(self.result_caption.text() + f'  ·  {len(paths)} 个产物')
        self.window.submit(find, done)

    def select_result(self, item, previous):
        if item:
            self.preview.show_file(item.data(Qt.ItemDataRole.UserRole))

    def send_result_to_scipic(self):
        item = self.results.currentItem()
        if not item:
            QMessageBox.information(self, 'SCI-Pic', '请先选择一个结果文件。')
            return
        raw_path = item.data(Qt.ItemDataRole.UserRole) or item.text()
        path = Path(raw_path)
        if not path.is_file():
            QMessageBox.warning(self, 'SCI-Pic', '所选结果文件当前不可用，请刷新结果后重试。')
            return
        record = self.current_record or {}
        self.window.navigate_to_key('sci-pic')
        self.window.scipic_page.accept_source(path, self.project.key, record.get('id', ''))

    def open_output(self):
        try:
            destination = Path(self.current_record['project']).parent if self.current_record else as_path(self.values()['output'], self.root)
            open_path(destination)
        except ValueError as exc:
            QMessageBox.information(self, '结果路径', str(exc))

    def append_log(self, text):
        cursor = self.log.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        cursor.insertText(text)
        self.log.setTextCursor(cursor)
        self.log.ensureCursorVisible()

    def start_analysis(self):
        if self.preparing or self.recording or (self.task and not self.task.completed):
            return
        self.run_button.setFocus()
        if self.project.key == 'Nano':
            document = self.editor.document if self.editor else self.document
            problems = nano_global_problems(document, self.globals_values())
            if problems:
                self.show_log(True)
                self.append_log('全局参数需要修正：\n' + '\n'.join('· ' + p for p in problems) + '\n')
                QMessageBox.warning(self, '全局参数需要修正', '\n'.join(problems))
                return
        if self.dirty():
            if QMessageBox.question(self, '保存后运行', '当前有未保存修改。保存项目并按当前配置开始？',
                    QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Cancel,
                    QMessageBox.StandardButton.Save) != QMessageBox.StandardButton.Save or not self.save_project():
                return
        self.preparing = True
        self.run_button.setEnabled(False)
        self.controls.setEnabled(False)
        if self.editor:
            self.editor.setEnabled(False)
        self.status.setText('准备运行')
        self.progress.setRange(0, 0)
        self.progress.show()
        values = deepcopy(self.values())
        document = deepcopy(self.editor.document if self.editor else self.document)
        def ready(prepared, error):
            self.preparing = False
            if error:
                self.controls.setEnabled(True)
                if self.editor:
                    self.editor.setEnabled(True)
                self.mode_changed() if 'mode' in self.fields else None
                self.run_button.setEnabled(True)
                self.progress.hide()
                self.status.setText('请检查配置')
                QMessageBox.warning(self, '无法开始分析', error)
                return
            try:
                self.window.check_conflicts(self.project.key, prepared.command)
                self.current_run = prepared
                self.current_record = prepared.record
                prepared.record['status'] = 'running'
                save_record(prepared)
                self.launch(prepared.command)
                self.refresh_history()
            except (OSError, ValueError) as exc:
                self.controls.setEnabled(True)
                if self.editor:
                    self.editor.setEnabled(True)
                self.run_button.setEnabled(True)
                self.progress.hide()
                self.status.setText('启动失败')
                QMessageBox.warning(self, '无法开始分析', str(exc))
        self.task_kind = 'analysis'
        self.window.submit(lambda: prepare_run(self.root, self.project, values, document), ready)

    def launch(self, command):
        self.window.save_state()
        self.result_roots = command.results
        self.log.clear()
        self.controls.setEnabled(False)
        if self.editor:
            self.editor.setEnabled(False)
        self.run_button.setEnabled(False)
        self.progress.setRange(0, 0)
        self.progress.setVisible(True)
        self.status.setText('运行中')
        self.status_changed.emit(self.project.key, '运行中')
        self.run_started = datetime.now()
        self.timing_label.setText('已运行 0 秒')
        self.clock.start()
        if self.task:
            self.task.deleteLater()
        self.task = ProcessTask(self.root, command, self)
        self.task.output.connect(self.append_log)
        self.task.finished.connect(self.analysis_finished)
        self.task.start()

    def analysis_finished(self, code, message):
        self.controls.setEnabled(True)
        if self.editor:
            self.editor.setEnabled(True)
        if 'mode' in self.fields:
            self.mode_changed()
        self.run_button.setEnabled(True)
        self.progress.setVisible(False)
        self.clock.stop()
        if self.run_started is not None:
            elapsed = int((datetime.now() - self.run_started).total_seconds())
            self.timing_label.setText(f'本次耗时 {elapsed} 秒')
            self.run_started = None
        self.status.setText('已完成' if code == 0 else '部分成功' if code == 2 and self.project.key == 'Raman' else '需检查日志')
        self.status_changed.emit(self.project.key, '已完成' if code == 0 else '需检查')
        if code != 0:
            self.show_log(True)
        if self.current_run:
            self.recording = True
            self.run_button.setEnabled(False)
            prepared = self.current_run
            log_path = self.task.log_path
            def recorded(record, error):
                self.recording = False
                self.run_button.setEnabled(True)
                if error:
                    self.append_log('运行记录未能完整保存：' + error + '\n')
                    self.show_log(True)
                else:
                    self.current_record = record
                    if record.get('status') == 'review':
                        self.status.setText('输入变化，需复核')
                        self.append_log(record.get('message', '') + '\n')
                        self.show_log(True)
                self.refresh_history()
                self.refresh_results()
                self.tabs.setCurrentIndex(self.result_tab)
            self.window.submit(lambda: finish_run(prepared, code, message, log_path), recorded)
        else:
            self.refresh_results()

    def open_log(self):
        if self.current_record and self.current_record.get('log_path'):
            open_path(Path(self.current_record['log_path']))
        elif self.task:
            open_path(self.task.log_path)
        else:
            QMessageBox.information(self, '运行日志', '开始分析后会生成独立日志文件。')


SCI_STYLE_LABELS = {
    'style_preset': ('样式预设', '留空继承；如 paper / presentation'),
    'font': ('字体', '留空继承；中文字体名'),
    'figure_title_font_size_pt': ('图标题字号 pt', '图上方标题'),
    'axis_title_font_size_pt': ('轴标题字号 pt', '横轴/纵轴标题'),
    'tick_font_size_pt': ('刻度字号 pt', '坐标刻度数字'),
    'legend_font_size_pt': ('图例字号 pt', '图例文字'),
    'value_label_font_size_pt': ('数值标注字号 pt', '柱顶数值'),
    'peak_label_font_size_pt': ('峰值标注字号 pt', '峰位标注'),
    'min_peak_label_font_size_pt': ('最小标注字号 pt', '自动缩放下限'),
    'line_width_pt': ('线宽 pt', '折线与边框'),
    'axis_line_width_pt': ('轴线宽 pt', '坐标轴线'),
    'legend_location': ('图例位置', '留空继承；如 upper center'),
    'legend_text_color': ('图例文字颜色', 'HEX 或颜色名'),
    'series_colors': ('系列颜色', '逗号分隔的 HEX'),
    'palette': ('配色方案', '如 academic / energy'),
    'background_color': ('背景颜色', 'HEX 或颜色名'),
    'grid_enabled': ('显示网格', '是 / 否'),
    'grid_color': ('网格颜色', 'HEX 或颜色名'),
    'dpi': ('分辨率 dpi', '位图输出精度'),
    'output_formats': ('输出格式', '逗号分隔：png, pdf, svg'),
}


class SciPicPage(QWidget):
    """SCI-Pic workbench page; no run starts until the user submits a request."""
    def __init__(self, window, state=None):
        super().__init__()
        self.window = window
        self.root = window.root
        self.state = deepcopy(state) if isinstance(state, dict) else {}
        self.entries = []
        self.entry_cache = {}
        self.current_prepared = None
        self.current_record = None
        self.task = None
        self.preparing = False
        self.log_path = None
        self.editor = None
        self.proposal = None
        self.pending_source = None
        self.pending_run_id = ''
        self.plot_document = None
        self.document_guard = False
        self.document_dirty = False
        self.output_root = self.root / 'sci-pic' / 'out'
        self.setObjectName('workspace')
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        body = QScrollArea()
        body.setObjectName('pageBody')
        body.setWidgetResizable(True)
        body.setFrameShape(QFrame.Shape.NoFrame)
        inner = QWidget()
        inner.setObjectName('workspace')
        layout = QVBoxLayout(inner)
        layout.setContentsMargins(30, 24, 30, 24)
        body.setWidget(inner)
        outer.addWidget(body, 1)
        self.page_outer = outer
        self.body = body
        layout.addWidget(label('SCI-PIC  /  STYLE-AWARE FIGURES', 'eyebrow'))
        title_row = QHBoxLayout()
        title_row.addWidget(label('SCI-Pic 学术绘图', 'title'))
        title_row.addStretch()
        self.status = label('尚未运行；界面不会自动开始绘图。', 'status')
        self.status.setToolTip('最近一次运行或工作副本状态；不在这里写方法学结论。')
        title_row.addWidget(self.status)
        layout.addLayout(title_row)
        layout.addWidget(label('工作副本与可选样式在同一页面完成；留空继承，不自动运行。图片组图与绘图共用同一套保存、运行、日志与结果入口。', 'note', True))
        self.tabs = QTabWidget()
        input_page = QWidget()
        input_layout = QVBoxLayout(input_page)
        input_layout.setContentsMargins(0, 6, 0, 0)
        self.tabs.addTab(scroll_body(input_page), '01  数据与配置')
        box = QGroupBox('01  输入与配置：模板、示意图与工作副本')
        outer = QVBoxLayout(box)
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        self.template = QComboBox()
        form.addRow('绘图模板', self.template)
        self.workbook = QLineEdit()
        self.workbook.setReadOnly(True)
        self.workbook.setPlaceholderText('尚未创建工作副本；点“新建工作副本”生成到 sci-pic/out/workbooks/')
        self.workbook.setToolTip('双击将当前工作副本的数据、设置和样式导入页内编辑器')
        self.workbook.installEventFilter(self)
        workbook_row = QWidget()
        workbook_layout = QHBoxLayout(workbook_row)
        workbook_layout.setContentsMargins(0, 0, 0, 0)
        workbook_layout.setSpacing(8)
        workbook_layout.addWidget(self.workbook, 1)
        self.open_workbook_button = button('导入', self.open_workbook)
        self.open_workbook_button.setMinimumWidth(64)
        self.open_workbook_button.setEnabled(False)
        workbook_layout.addWidget(self.open_workbook_button)
        self.reveal_workbook_button = button('文件夹', self.reveal_workbook)
        self.reveal_workbook_button.setMinimumWidth(64)
        self.reveal_workbook_button.setEnabled(False)
        self.reveal_workbook_button.setToolTip('打开工作副本所在的文件夹')
        workbook_layout.addWidget(self.reveal_workbook_button)
        self.workbook.textChanged.connect(self.sync_workbook_state)
        form.addRow('工作簿副本', workbook_row)
        self.mapping = QLineEdit(','.join(sorted((self.state.get('mapping') or {}).keys())))
        form.addRow('映射（类别,数值[,分组]）', self.mapping)
        actions = QHBoxLayout()
        actions.addWidget(button('新建工作副本', self.create_copy))
        actions.addWidget(button('选择工作副本', self.choose_workbook))
        self.recent_button = button('最近副本', self.show_recent)
        self.recent_button.setToolTip('最近使用的工作副本，按时间倒序，最多 8 份')
        actions.addWidget(self.recent_button)
        actions.addWidget(button('打开输出目录', self.open_output))
        actions.addStretch()
        form.addRow(actions)
        outer.addLayout(form)
        card = QFrame()
        card.setObjectName('previewCard')
        card_layout = QHBoxLayout(card)
        card_layout.setContentsMargins(14, 12, 14, 12)
        card_layout.setSpacing(14)
        self.preview_image = ImageView()
        self.preview_image.setObjectName('previewImage')
        self.preview_image.setMinimumSize(220, 220)
        self.preview_image.setText('模板示意图加载中…')
        self.preview_image.setWordWrap(True)
        self.preview_image.setToolTip('缩略示意图：显示模板的版式与配色；坐标、图例文字请点“查看大图”。')
        card_layout.addWidget(self.preview_image, 0, Qt.AlignmentFlag.AlignTop)
        details = QVBoxLayout()
        details.setSpacing(5)
        details.addWidget(label('模板示意图', 'eyebrow'))
        self.preview_title = label('', 'dataset')
        details.addWidget(self.preview_title)
        self.preview_type = label('', 'muted', True)
        self.preview_type.setWordWrap(True)
        details.addWidget(self.preview_type)
        self.preview_desc = label('', 'methodNote', True)
        self.preview_desc.setWordWrap(True)
        details.addWidget(self.preview_desc)
        self.preview_example = label('', 'muted', True)
        self.preview_example.setWordWrap(True)
        details.addWidget(self.preview_example)
        details.addStretch()
        card_actions = QHBoxLayout()
        card_actions.addStretch()
        card_actions.addWidget(button('查看大图', self.open_preview))
        details.addLayout(card_actions)
        card_layout.addLayout(details, 1)
        outer.addWidget(card)
        editor_box = QGroupBox('02  页内编辑：类别 / 数值与工作簿设置（保存后运行）')
        editor_layout = QVBoxLayout(editor_box)
        self.data_table = QTableWidget(0, 3)
        self.data_table.setHorizontalHeaderLabels(['类别', '数值', '备注说明'])
        self.data_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.data_table.setMinimumHeight(180)
        editor_layout.addWidget(self.data_table)
        self.settings_table = QTableWidget(0, 2)
        self.settings_table.setHorizontalHeaderLabels(['中文参数', '填写值'])
        self.settings_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.settings_table.setMinimumHeight(150)
        editor_layout.addWidget(self.settings_table)
        editor_actions = QHBoxLayout()
        editor_actions.addWidget(button('新增数据行', self.add_data_row))
        editor_actions.addWidget(button('删除选中数据行', self.remove_data_rows))
        self.save_workbook_button = button('保存到工作副本', self.save_workbook, True)
        editor_actions.addWidget(self.save_workbook_button)
        editor_actions.addStretch()
        editor_layout.addLayout(editor_actions)
        input_layout.addWidget(box)
        input_layout.addWidget(editor_box)
        self.data_table.itemChanged.connect(self.mark_document_dirty)
        self.settings_table.itemChanged.connect(self.mark_document_dirty)
        input_layout.addStretch()
        mapping_box = QGroupBox('02  关键设置：从分析结果创建工作副本（先确认列映射）')
        mapping_form = QFormLayout(mapping_box)
        self.map_category = QComboBox()
        self.map_value = QComboBox()
        self.map_group = QComboBox()
        self.map_group.addItem('（无分组）', '')
        mapping_form.addRow('类别列', self.map_category)
        mapping_form.addRow('数值列', self.map_value)
        mapping_form.addRow('分组列（可选）', self.map_group)
        self.map_info = label('尚未选择源结果；原始 Raman 光谱不能直接映射为柱/折模板。', 'note', True)
        mapping_form.addRow(self.map_info)
        mapping_actions = QHBoxLayout()
        mapping_actions.addWidget(button('确认映射并生成副本', self.confirm_mapping))
        mapping_actions.addStretch()
        mapping_form.addRow(mapping_actions)
        self.tabs.setTabToolTip(0, '选模板、看示意图、创建工作副本')
        style_box = QGroupBox('03  可选样式（SCI-Pic 字号/线宽 pt；分辨率 dpi）')
        style_page = QWidget()
        style_page_layout = QVBoxLayout(style_page)
        style_page_layout.setContentsMargins(0, 6, 0, 0)
        style_page_layout.addWidget(mapping_box)
        style_page_layout.addWidget(style_box)
        self.tabs.addTab(scroll_body(style_page), '02  映射与样式')
        style_layout = QVBoxLayout(style_box)
        self.style_table = QTableWidget(0, 3)
        self.style_table.setHorizontalHeaderLabels(['参数', '填写值', '说明'])
        self.style_table.verticalHeader().setVisible(False)
        self.style_table.setMinimumHeight(160)
        self.style_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        style_layout.addWidget(self.style_table)
        self.style_table.itemChanged.connect(self.mark_document_dirty)
        style_actions = QHBoxLayout()
        style_actions.addWidget(button('从副本读取', self.load_style))
        style_actions.addWidget(button('预览解析结果', self.preview_style))
        style_actions.addWidget(button('打开解析结果', self.open_resolved))
        style_actions.addStretch()
        style_layout.addLayout(style_actions)
        style_page_layout.addStretch()

        # ---- 运行设置：输出与运行选项；与其它模块同一位置、同一顺序 ----
        run_settings = QWidget()
        run_settings_layout = QVBoxLayout(run_settings)
        run_settings_layout.setContentsMargins(0, 6, 0, 0)
        run_box = QGroupBox('运行设置：输出位置与本次选项')
        run_form = QFormLayout(run_box)
        self.output = QLineEdit(str(self.state.get('output', self.output_root)))
        run_form.addRow('输出目录', self.output)
        self.strict = QCheckBox('未知样式键报错')
        self.strict.setToolTip('勾选后，副本中出现 SCI-Pic 不认识的中文参数键会直接报错，而不是忽略。')
        run_form.addRow('样式校验', self.strict)
        self.run_summary = label('', 'methodNote', True)
        run_form.addRow(self.run_summary)
        run_settings_layout.addWidget(run_box)
        run_settings_layout.addStretch()
        self.tabs.addTab(run_settings, '运行设置')
        self.output.textChanged.connect(self.refresh_run_summary)
        self.strict.toggled.connect(self.refresh_run_summary)

        # ---- 运行记录：绘图与组图共用一页，用分段控件切换，不另起一套习惯 ----
        history_page = QWidget()
        history_layout = QVBoxLayout(history_page)
        history_layout.setContentsMargins(0, 6, 0, 0)
        self.history_switch = SegmentedControl(['学术绘图', '图片组图'])
        history_layout.addWidget(self.history_switch)
        history_stack = QStackedWidget()
        draw_history = QWidget()
        dh = QVBoxLayout(draw_history)
        dh.setContentsMargins(0, 0, 0, 0)
        self.history_list = QListWidget()
        self.history_list.setObjectName('history')
        self.history_list.itemSelectionChanged.connect(self.select_history)
        self.history_hint = label('每次绘图保留工作副本、解析样式、日志与独立结果；点击记录回看当次产物。', 'muted', True)
        dh.addWidget(self.history_hint)
        dh.addWidget(self.history_list, 1)
        comp_history = QWidget()
        ch = QVBoxLayout(comp_history)
        ch.setContentsMargins(0, 0, 0, 0)
        self.comp_history = QListWidget()
        self.comp_history.setObjectName('history')
        self.comp_history.itemSelectionChanged.connect(self.comp_select_history)
        ch.addWidget(label('组图记录只在本会话内保留；工程 JSON 才是可长期复用的来源。', 'muted', True))
        ch.addWidget(self.comp_history, 1)
        history_stack.addWidget(draw_history)
        history_stack.addWidget(comp_history)
        self.history_switch.changed.connect(history_stack.setCurrentIndex)
        history_layout.addWidget(history_stack, 1)
        self.tabs.addTab(history_page, '02  运行记录')

        # ---- 分析结果：绘图与组图同一页；分段切换查看两类产物 ----
        result_page = QWidget()
        result_layout = QVBoxLayout(result_page)
        result_layout.setContentsMargins(0, 6, 0, 0)
        self.result_switch = SegmentedControl(['学术绘图', '图片组图'])
        result_layout.addWidget(self.result_switch)
        result_stack = QStackedWidget()
        draw_result = QWidget()
        dr = QVBoxLayout(draw_result)
        dr.setContentsMargins(0, 0, 0, 0)
        self.result_preview = ImageView()
        self.result_preview.setText('运行完成后在此预览 PNG 结果')
        self.result_preview.setMinimumHeight(240)
        dr.addWidget(self.result_preview, 1)
        draw_actions = QHBoxLayout()
        self.back_source = button('回到来源项目', self.open_source_project)
        draw_actions.addWidget(label('结果文件（双击打开）', 'eyebrow'))
        draw_actions.addStretch()
        draw_actions.addWidget(self.back_source)
        dr.addLayout(draw_actions)
        self.results = QListWidget()
        self.results.setObjectName('results')
        self.results.itemDoubleClicked.connect(self.open_result)
        self.results.setFixedHeight(120)
        dr.addWidget(self.results)
        comp_result = QWidget()
        cr = QVBoxLayout(comp_result)
        cr.setContentsMargins(0, 0, 0, 0)
        self.comp_preview = ImageView()
        self.comp_preview.setObjectName('compPreview')
        self.comp_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.comp_preview.setMinimumHeight(220)
        self.comp_preview.setText('生成后在此预览组图')
        self.comp_preview.setWordWrap(True)
        self.comp_preview.setToolTip('最近一次（或所选历史）组图的缩略预览；双击结果文件可打开原图。')
        cr.addWidget(self.comp_preview, 1)
        cr.addWidget(label('组图结果（双击打开）', 'eyebrow'))
        self.comp_results = QListWidget()
        self.comp_results.setObjectName('results')
        self.comp_results.setFixedHeight(120)
        self.comp_results.itemDoubleClicked.connect(self.comp_open_result)
        cr.addWidget(self.comp_results)
        result_stack.addWidget(draw_result)
        result_stack.addWidget(comp_result)
        self.result_switch.changed.connect(result_stack.setCurrentIndex)
        result_layout.addWidget(result_stack, 1)
        self.tabs.addTab(result_page, '03  分析结果')
        self.result_tab = 4
        self.status = label('尚未运行；界面不会自动开始绘图。', 'status')

        # ---- 04 图片组图（独立于 Excel 模板；组图不是模板条目，不写入 templates.json）----
        self.comp_chosen = None
        self.comp_guard = False
        self.comp_run_dir = ''
        comp_page = QWidget()
        comp_page_layout = QVBoxLayout(comp_page)
        comp_page_layout.setContentsMargins(0, 6, 0, 0)

        comp_dir_box = QGroupBox('01  图片来源（只读发现；原图与模板不被改写）')
        comp_dir_form = QFormLayout(comp_dir_box)
        source_tabs = QTabWidget()
        dir_tab = QWidget()
        dir_l = QVBoxLayout(dir_tab)
        dir_l.setContentsMargins(0, 6, 0, 0)
        self.comp_data = QLineEdit(str(self.state.get('comp_data', self.root / 'sci-pic' / 'data')))
        comp_dir_row = QWidget(dir_tab)
        comp_dir_rl = QHBoxLayout(comp_dir_row)
        comp_dir_rl.setContentsMargins(0, 0, 0, 0)
        comp_dir_rl.setSpacing(8)
        comp_dir_rl.addWidget(self.comp_data, 1)
        comp_dir_rl.addWidget(button('选择目录', self.comp_choose_dir))
        comp_dir_rl.addWidget(button('刷新图片', self.comp_refresh_images))
        dir_l.addWidget(comp_dir_row)
        self.comp_images = QListWidget()
        self.comp_images.setFixedHeight(120)
        dir_l.addWidget(self.comp_images)
        source_tabs.addTab(dir_tab, '位图目录')

        wb_tab = QWidget()
        wb_l = QVBoxLayout(wb_tab)
        wb_l.setContentsMargins(0, 6, 0, 0)
        self.comp_workbook = QLineEdit('')
        wb_row = QWidget(wb_tab)
        wb_rl = QHBoxLayout(wb_row)
        wb_rl.setContentsMargins(0, 0, 0, 0)
        wb_rl.setSpacing(8)
        wb_rl.addWidget(self.comp_workbook, 1)
        wb_rl.addWidget(button('打开排版配置', self.comp_choose_workbook))
        wb_rl.addWidget(button('仅应用排版参数', self.comp_apply_layout_parameters))
        wb_rl.addWidget(button('新建页内矩阵', self.comp_new_matrix_editor))
        wb_l.addWidget(wb_row)
        self.comp_workbook_hint = label('排版配置保存为 JSON。支持打开旧 Excel 矩阵工作簿和导入 CSV 面板数据。', 'muted')
        wb_l.addWidget(self.comp_workbook_hint)
        matrix_editor_box = QGroupBox('页内矩阵编辑（无需打开 Excel）')
        matrix_editor_layout = QVBoxLayout(matrix_editor_box)
        self.comp_matrix_tabs = QTabWidget()
        self.comp_panel_table = QTableWidget(0, 11)
        self.comp_panel_table.setHorizontalHeaderLabels(
            ['启用', '图片路径', '行组', '列组', '行顺序', '列顺序', '编号', '父面板编号', '适配方式', '面板标题', '备注'])
        self.comp_row_table = QTableWidget(0, 6)
        self.comp_row_table.setHorizontalHeaderLabels(
            ['行组', '显示标题', '顺序', '行高_cm', '标签带高度_mm', '背景颜色'])
        self.comp_column_table = QTableWidget(0, 5)
        self.comp_column_table.setHorizontalHeaderLabels(['列组', '显示标题', '顺序', '列宽_cm', '背景颜色'])
        self.comp_settings_table = QTableWidget(0, 2)
        self.comp_settings_table.setHorizontalHeaderLabels(['参数', '填写值'])
        self.comp_axis_table = QTableWidget(0, 15)
        self.comp_axis_table.setHorizontalHeaderLabels(
            ['轴ID', '启用', '方向', '轴标题', '范围起点', '范围终点', '箭头端', '箭头形状',
             '颜色模式', '颜色', '渐变终点色', '线宽_pt', '箭头长度_mm', '箭头宽度_mm', '标题偏移_mm'])
        axis_title = self.comp_axis_table.horizontalHeaderItem(3)
        axis_title.setData(Qt.ItemDataRole.UserRole, '标题')
        axis_title.setToolTip('双击单元格填写轴标题，例如扫描速度。留空时只显示箭头。')
        self.comp_matrix_tables = (self.comp_panel_table, self.comp_row_table,
                                   self.comp_column_table, self.comp_settings_table, self.comp_axis_table)
        for title, table in zip(('面板', '行设置', '列设置', '设置', '方向轴'), self.comp_matrix_tables):
            header = table.horizontalHeader()
            header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
            header.setStretchLastSection(True)
            table.setMinimumHeight(150)
            self.comp_matrix_tabs.addTab(table, title)
        axis_header = self.comp_axis_table.horizontalHeader()
        axis_header.setStretchLastSection(False)
        axis_header.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        axis_header.resizeSection(3, 145)
        for table, column in ((self.comp_panel_table, 1), (self.comp_row_table, 1),
                              (self.comp_column_table, 1)):
            table.horizontalHeader().setStretchLastSection(False)
            table.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)
        matrix_editor_layout.addWidget(self.comp_matrix_tabs)
        panel_actions = QWidget()
        panel_toolbar = QGridLayout(panel_actions)
        panel_toolbar.setContentsMargins(0, 0, 0, 0)
        add_images = button('添加图片', self.comp_matrix_add_images)
        add_images.setObjectName('primarySmall')
        reflow = button('按行列重排', self.comp_matrix_reflow)
        reflow.setToolTip('按面板表当前顺序重新分配全部行组和列组，保留各组的显示标题和尺寸。')
        panel_toolbar.addWidget(add_images, 0, 0)
        panel_toolbar.addWidget(button('导入面板数据', self.comp_matrix_import_data), 0, 1)
        panel_toolbar.addWidget(reflow, 0, 2)
        panel_toolbar.addWidget(button('新增面板行', lambda: self.comp_matrix_insert_row(self.comp_panel_table)), 1, 0)
        panel_toolbar.addWidget(button('删除所选行', self.comp_matrix_remove_row), 1, 1)
        self.comp_clear_panels_button = button('清空面板行', self.comp_matrix_clear_panels)
        self.comp_clear_panels_button.setEnabled(False)
        panel_toolbar.addWidget(self.comp_clear_panels_button, 1, 2)
        panel_toolbar.setColumnStretch(3, 1)
        matrix_editor_layout.addWidget(panel_actions)

        axis_actions = QHBoxLayout()
        add_axis = button('新增方向轴', lambda: self.comp_matrix_insert_row(self.comp_axis_table))
        axis_actions.addWidget(add_axis)
        axis_actions.addStretch()
        matrix_editor_layout.addLayout(axis_actions)

        def update_matrix_actions():
            table = self.comp_matrix_tabs.currentWidget()
            panel_actions.setVisible(table is self.comp_panel_table)
            add_axis.setVisible(table is self.comp_axis_table)

        self.comp_matrix_tabs.currentChanged.connect(update_matrix_actions)
        update_matrix_actions()
        for signal in (self.comp_panel_table.model().rowsInserted, self.comp_panel_table.model().rowsRemoved):
            signal.connect(lambda *_: self.comp_clear_panels_button.setEnabled(self.comp_panel_table.rowCount() > 0))

        config_actions = QHBoxLayout()
        config_actions.addWidget(button('从当前来源载入', lambda: self.comp_load_matrix_document()))
        config_actions.addStretch()
        config_actions.addWidget(button('另存为…', lambda: self.comp_save_matrix_document(save_as=True)))
        matrix_editor_layout.addLayout(config_actions)
        self.comp_matrix_status = label('尚未载入矩阵；点“新建页内矩阵”或“从当前来源载入”。', 'muted')
        matrix_editor_layout.addWidget(self.comp_matrix_status)
        wb_l.addWidget(matrix_editor_box)
        self.comp_matrix_document = None
        self.comp_matrix_dirty = False
        self.comp_matrix_guard = False
        self.comp_matrix_save_timer = QTimer(self)
        self.comp_matrix_save_timer.setSingleShot(True)
        self.comp_matrix_save_timer.setInterval(350)
        self.comp_matrix_save_timer.timeout.connect(self.comp_flush_matrix_autosave)
        for table in self.comp_matrix_tables:
            table.itemChanged.connect(self.comp_matrix_on_edit)
        source_tabs.addTab(wb_tab, '矩阵配置')

        proj_tab = QWidget()
        proj_l = QVBoxLayout(proj_tab)
        proj_l.setContentsMargins(0, 6, 0, 0)
        self.comp_project = QLineEdit('')
        proj_row = QWidget(proj_tab)
        proj_rl = QHBoxLayout(proj_row)
        proj_rl.setContentsMargins(0, 0, 0, 0)
        proj_rl.setSpacing(8)
        proj_rl.addWidget(self.comp_project, 1)
        proj_rl.addWidget(button('选择工程 JSON', self.comp_choose_project))
        proj_l.addWidget(proj_row)
        self.comp_project_hint = label('从已保存的 composite_project.json 重新导出；重开前核对源图哈希。', 'muted')
        proj_l.addWidget(self.comp_project_hint)
        source_tabs.addTab(proj_tab, '已存工程')
        self.comp_source_tabs = source_tabs
        comp_dir_form.addRow(source_tabs)
        comp_page_layout.addWidget(comp_dir_box)

        comp_opt_box = QGroupBox('02  布局、适配与编号属性')
        comp_opt_layout = QVBoxLayout(comp_opt_box)
        comp_opt_layout.setContentsMargins(10, 10, 10, 10)
        comp_opt_layout.setSpacing(8)

        primary_form = QFormLayout()
        primary_form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        primary_form.setVerticalSpacing(9)
        self.comp_layout = QComboBox()
        for key, title in (('recommended', '推荐（评分自动）'), ('grid', '规则网格'),
                           ('single-row', '单行'), ('single-column', '单列'),
                           ('matrix', '科研矩阵（工作簿）'),
                           ('custom', '自定义网格')):
            self.comp_layout.addItem(title, key)
        # 版式示意：随“布局方式”切换更新，避免纯文字下拉难以判断形状。
        self.comp_sketch = QLabel('')
        self.comp_sketch.setObjectName('layoutSketch')
        self.comp_sketch.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.comp_sketch.setToolTip('当前布局的版式示意；生成后以结果预览为准。')
        layout_row = QWidget()
        layout_rl = QHBoxLayout(layout_row)
        layout_rl.setContentsMargins(0, 0, 0, 0)
        layout_rl.setSpacing(10)
        layout_rl.addWidget(self.comp_layout, 1)
        layout_rl.addWidget(self.comp_sketch)
        primary_form.addRow('布局方式', layout_row)
        comp_grid_row = QWidget()
        comp_grid_rl = QHBoxLayout(comp_grid_row)
        comp_grid_rl.setContentsMargins(0, 0, 0, 0)
        comp_grid_rl.setSpacing(8)
        self.comp_rows = QComboBox()
        for value in (0, 1, 2, 3, 4, 5, 6):
            self.comp_rows.addItem('自动' if value == 0 else str(value), value)
        self.comp_columns = QComboBox()
        for value in (0, 1, 2, 3, 4, 5, 6):
            self.comp_columns.addItem('自动' if value == 0 else str(value), value)
        comp_grid_rl.addWidget(label('行'))
        comp_grid_rl.addWidget(self.comp_rows)
        comp_grid_rl.addWidget(label('列'))
        comp_grid_rl.addWidget(self.comp_columns)
        comp_grid_rl.addStretch()
        primary_form.addRow('网格行列（grid / custom）', comp_grid_row)
        self.comp_fit = ToggleSwitch()
        self.comp_fit.addItem('框内适配（fit，不裁切）', 'fit')
        self.comp_fit.addItem('填满裁切（fill）', 'fill')
        primary_form.addRow('图片适配', self.comp_fit)
        comp_opt_layout.addLayout(primary_form)

        # 低频参数默认收起，避免一屏被编号 / 间距 / 边距 / 尺寸 / DPI 等字段淹没。
        adv_toggle = QToolButton()
        adv_toggle.setObjectName('advanced_toggle')
        adv_toggle.setText('高级选项：编号 / 间距 / 尺寸 / 导出（默认已合适，展开可改）')
        adv_toggle.setCheckable(True)
        adv_toggle.setChecked(False)
        adv_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        adv_toggle.setArrowType(Qt.ArrowType.RightArrow)
        adv_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        adv_body = QGroupBox()
        adv_form = QFormLayout(adv_body)
        adv_form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        adv_form.setVerticalSpacing(9)
        axis_actions = QHBoxLayout()
        edit_axes_button = button('编辑矩阵方向轴', self.comp_show_matrix_axes)
        edit_axes_button.setObjectName('primarySmall')
        axis_actions.addWidget(edit_axes_button)
        self.comp_reference_axes_switch = ToggleSwitch()
        self.comp_reference_axes_switch.addItem('参考图箭头：关闭', False)
        self.comp_reference_axes_switch.addItem('参考图箭头：开启', True)
        self.comp_reference_axes_switch.currentIndexChanged.connect(self.comp_apply_reference_axes)
        axis_actions.addWidget(self.comp_reference_axes_switch)
        adv_form.addRow(axis_actions)
        self.comp_reference_axes_status = label('', 'muted')
        self.comp_reference_axes_status.setWordWrap(True)
        self.comp_reference_axes_status.hide()
        adv_form.addRow(self.comp_reference_axes_status)
        self.comp_reference_axes_preview = QLabel()
        self.comp_reference_axes_preview.hide()
        adv_form.addRow(self.comp_reference_axes_preview)
        adv_body.setVisible(False)

        def _sync_advanced(checked):
            adv_body.setVisible(checked)
            adv_toggle.setArrowType(Qt.ArrowType.DownArrow if checked else Qt.ArrowType.RightArrow)

        adv_toggle.toggled.connect(_sync_advanced)
        self.comp_target = QComboBox()
        for key, title in (('readable', '易读（默认）'), ('compact', '紧凑'), ('uniform', '面板均匀')):
            self.comp_target.addItem(title, key)
        adv_form.addRow('推荐目标', self.comp_target)
        self.comp_label_pos = QComboBox()
        self.comp_label_pos.addItem('图片下方标签带（默认）', 'bottom')
        self.comp_label_pos.addItem('图片上方标签带', 'outside-top')
        self.comp_label_pos.addItem('图片内左上（旧工程兼容）', 'inside-top-left')
        self.comp_label_pos.addItem('不显示编号', 'none')
        adv_form.addRow('编号位置', self.comp_label_pos)
        self.comp_label_style = QComboBox()
        for style in ('(a)', 'a', 'A'):
            self.comp_label_style.addItem(style, style)
        adv_form.addRow('编号样式', self.comp_label_style)
        self.comp_label_size = NumericPresetCombo('pt')
        self.comp_label_size.addItem('自动（随面板）', None)
        for value in (6, 8, 10, 12, 14, 16, 18, 20, 24):
            self.comp_label_size.addItem(f'{value} pt', value)
        adv_form.addRow('编号字号', self.comp_label_size)
        self.comp_header_font_size = NumericPresetCombo('pt')
        for value in (8, 10, 12, 14, 16, 18, 24):
            self.comp_header_font_size.addItem(f'{value} pt', value)
        adv_form.addRow('矩阵行列标题字号', self.comp_header_font_size)
        self.comp_gap = NumericPresetCombo('mm', allow_zero=True)
        for value in (0, 1, 2, 3, 4, 5):
            self.comp_gap.addItem(f'{value:g} mm', float(value))
        self.comp_gap.setCurrentIndex(2)
        adv_form.addRow('面板间距', self.comp_gap)
        self.comp_margin = NumericPresetCombo('mm', allow_zero=True)
        for value in (0, 1, 2, 3, 4, 5):
            self.comp_margin.addItem(f'{value:g} mm', float(value))
        self.comp_margin.setCurrentIndex(3)
        adv_form.addRow('画布边距', self.comp_margin)
        self.comp_width = NumericPresetCombo('cm')
        self.comp_width.addItem('继承默认', 0.0)
        for value in (12, 14, 16, 17.5, 19, 21):
            self.comp_width.addItem(f'{value:g} cm', float(value))
        adv_form.addRow('画布宽度', self.comp_width)
        self.comp_dpi = NumericPresetCombo('dpi', integer_range=(72, 1200))
        for value in (150, 300, 600, 900, 1200):
            self.comp_dpi.addItem(f'{value} dpi', value)
        self.comp_dpi.setCurrentIndex(2)
        adv_form.addRow('导出 DPI', self.comp_dpi)
        comp_opt_layout.addWidget(adv_toggle)
        comp_opt_layout.addWidget(adv_body)

        # 手动改布局方式或行列后，旧的推荐候选场景不再生效。
        self.comp_layout.currentIndexChanged.connect(self.comp_on_layout_changed)
        self.comp_rows.currentIndexChanged.connect(self.comp_on_grid_changed)
        self.comp_columns.currentIndexChanged.connect(self.comp_on_grid_changed)
        for widget in (self.comp_fit, self.comp_label_pos, self.comp_label_style,
                       self.comp_label_size, self.comp_gap, self.comp_margin,
                       self.comp_width, self.comp_dpi, self.comp_header_font_size):
            widget.currentIndexChanged.connect(self.comp_on_control_changed)
        comp_page_layout.addWidget(comp_opt_box)

        comp_cand_box = QGroupBox('03  候选布局（评分与理由；点选一项作为本次方案）')
        comp_cand_layout = QVBoxLayout(comp_cand_box)
        self.comp_candidates = QListWidget()
        self.comp_recommend_revision = 0
        self.comp_grid_timer = QTimer(self)
        self.comp_grid_timer.setSingleShot(True)
        self.comp_grid_timer.setInterval(180)
        self.comp_grid_timer.timeout.connect(self.comp_recommend)
        self.comp_candidates.setFixedHeight(140)
        self.comp_candidates.itemSelectionChanged.connect(self.comp_select_candidate)
        comp_cand_layout.addWidget(self.comp_candidates)
        cand_actions = QHBoxLayout()
        cand_actions.addWidget(button('重新推荐', self.comp_recommend))
        cand_actions.addStretch()
        comp_cand_layout.addLayout(cand_actions)
        comp_page_layout.addWidget(comp_cand_box)

        comp_obj_box = QGroupBox('04  场景对象（图层；可改文字 / 显隐 / 锁定，撤销重做）')
        comp_obj_layout = QVBoxLayout(comp_obj_box)
        obj_controls = QHBoxLayout()
        self.comp_objects = QListWidget()
        self.comp_objects.setFixedHeight(110)
        self.comp_objects.itemSelectionChanged.connect(self.comp_select_object)
        obj_controls.addWidget(self.comp_objects)
        obj_side = QVBoxLayout()
        self.comp_obj_text = QLineEdit()
        self.comp_obj_text.setPlaceholderText('选中文字对象后编辑文本')
        obj_side.addWidget(self.comp_obj_text)
        obj_flags = QHBoxLayout()
        self.comp_obj_visible = QCheckBox('可见')
        self.comp_obj_locked = QCheckBox('锁定')
        obj_flags.addWidget(self.comp_obj_visible)
        obj_flags.addWidget(self.comp_obj_locked)
        obj_flags.addStretch()
        obj_side.addLayout(obj_flags)
        obj_btns = QHBoxLayout()
        obj_btns.addWidget(button('应用修改', self.comp_apply_object))
        obj_btns.addWidget(button('撤销', self.comp_undo_object))
        obj_btns.addWidget(button('重做', self.comp_redo_object))
        obj_side.addLayout(obj_btns)
        obj_controls.addLayout(obj_side)
        comp_obj_layout.addLayout(obj_controls)
        comp_page_layout.addWidget(comp_obj_box)

        comp_run_box = QGroupBox('05  生成状态（运行按钮在页脚，结果在“03 分析结果”）')
        comp_run_layout = QVBoxLayout(comp_run_box)
        comp_controls = QHBoxLayout()
        comp_controls.addWidget(button('打开工程目录', self.comp_open_run_dir))
        comp_controls.addWidget(button('查看组图结果', lambda: self.show_results('comp')))
        comp_controls.addStretch()
        comp_run_layout.addLayout(comp_controls)
        self.comp_status = label('尚未生成；在目录内放入 png/jpg/jpeg/tif/tiff/bmp/webp 后刷新。', 'muted')
        comp_run_layout.addWidget(self.comp_status)
        comp_page_layout.addWidget(comp_run_box)
        comp_page_layout.addStretch()
        self.tabs.addTab(scroll_body(comp_page), '04  图片组图')
        self.tabs.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        self.tabs.setMinimumHeight(320)
        # 隐藏标签页中的 QLabel 不会收到 resize/show 事件；切换后主动按当前尺寸重拟合，避免预览超出控件。
        self.tabs.currentChanged.connect(self.refit_previews)
        self.comp_source_tabs.currentChanged.connect(self.refit_previews)

        comp_state = self.state.get('comp', {}) if isinstance(self.state.get('comp', {}), dict) else {}
        self._comp_restoring_state = True
        if isinstance(comp_state.get('data_dir'), str) and comp_state['data_dir']:
            self.comp_data.setText(comp_state['data_dir'])
        # 场景对象编辑状态：当前工程场景、撤销 / 重做栈、选中对象。
        self.comp_scene = None
        self.comp_scene_dirty = False
        self.comp_undo_stack = []
        self.comp_redo_stack = []
        self.comp_selected_object = None
        if isinstance(comp_state.get('workbook'), str) and comp_state['workbook']:
            self.comp_workbook.setText(comp_state['workbook'])
        if isinstance(comp_state.get('project'), str) and comp_state['project']:
            self.comp_project.setText(comp_state['project'])
        # 默认从 data 目录发现真实图片；工作簿只在用户主动选择后作为来源。
        self.comp_source_tabs.setCurrentIndex(2 if self.comp_project.text().strip() else 0)
        for combo, field in ((self.comp_layout, 'layout'), (self.comp_fit, 'fit'),
                              (self.comp_target, 'target'), (self.comp_label_pos, 'label_position'),
                              (self.comp_label_style, 'label_style')):
            value = comp_state.get(field)
            if value is not None:
                combo.setCurrentIndex(max(0, combo.findData(value)))
        def _restore_combo(combo, field):
            raw = comp_state.get(field)
            if raw is None:
                return
            idx = combo.findData(raw)
            if idx >= 0:
                combo.setCurrentIndex(idx)
            elif isinstance(combo, NumericPresetCombo):
                combo.set_numeric(raw)
        _restore_combo(self.comp_rows, 'rows')
        _restore_combo(self.comp_columns, 'columns')
        _restore_combo(self.comp_gap, 'gap_mm')
        _restore_combo(self.comp_margin, 'margin_mm')
        _restore_combo(self.comp_width, 'width_cm')
        _restore_combo(self.comp_label_size, 'label_size_pt')
        _restore_combo(self.comp_dpi, 'dpi')
        _restore_combo(self.comp_header_font_size, 'header_font_size_pt')
        self._comp_restoring_state = False
        matrix_path = self.comp_workbook.text().strip()
        if (comp_state.get('matrix_active') and Path(matrix_path).suffix.lower() == '.json'
                and self.comp_load_matrix_document(matrix_path, quiet=True)):
            self.comp_source_tabs.setCurrentIndex(1)
        self.comp_history_records = list(comp_state.get('history') or [])
        self.comp_refresh_history()
        self.comp_update_layout_sketch()

        layout.addWidget(self.tabs, 1)
        try:
            self.entries = sci_pic_services.catalog(self.root)
            for entry in self.entries:
                self.template.addItem(entry['title'], entry['id'])
            self.template.currentIndexChanged.connect(self.refresh_preview)
        except (OSError, ValueError) as exc:
            self.status.setText('模板目录不可用：' + str(exc))
        stored = self.state.get('style', {}) if isinstance(self.state.get('style', {}), dict) else {}
        for field in sci_pic_services.style_rows():
            title, help_text = SCI_STYLE_LABELS.get(field, (field, '留空继承'))
            row = self.style_table.rowCount()
            self.style_table.insertRow(row)
            name = QTableWidgetItem(title)
            name.setData(Qt.ItemDataRole.UserRole, field)
            name.setToolTip(field)
            self.style_table.setItem(row, 0, name)
            self.style_table.setItem(row, 1, QTableWidgetItem(str(stored.get(field, ''))))
            help_item = QTableWidgetItem(help_text)
            help_item.setToolTip(field)
            self.style_table.setItem(row, 2, help_item)
        identifier = self.state.get('template_id', '')
        index = self.template.findData(identifier)
        if index >= 0:
            self.template.setCurrentIndex(index)
        if isinstance(self.state.get('workbook'), str) and Path(self.state['workbook']).is_file():
            self.workbook.setText(self.state['workbook'])
            self.load_plot_document()
        self.output.setText(str(self.state.get('output', self.output_root)))
        self.refresh_preview()
        self.make_footer()

    def make_footer(self):
        """页脚运行条与日志：与四个分析页同一位置、同一套状态文案。"""
        footer = QWidget()
        footer_layout = QVBoxLayout(footer)
        footer_layout.setContentsMargins(30, 0, 30, 12)
        footer_layout.setSpacing(8)
        self.run_bar = RunBar(on_run=self.run_current, on_log=self.toggle_log,
                              on_open_dir=lambda: open_path(self.output.text().strip() or self.output_root),
                              on_open_result=self.open_output, run_text='开始绘图')
        self.run_button = self.run_bar.run_button
        self.task_caption = self.run_bar.caption
        self.timing_label = self.run_bar.timing
        self.save_state_label = self.run_bar.state
        self.progress = self.run_bar.progress
        footer_layout.addWidget(self.run_bar)
        self.log_panel = LogPanel(on_open=self.open_log,
                                  placeholder='就绪。绘图在后台进程中运行；组图在本地生成并记录在同一日志。')
        self.logs_container = self.log_panel
        self.log = self.log_panel.log
        self.log_toggle = self.run_bar.log_button
        footer_layout.addWidget(self.log_panel)
        self.page_outer.addWidget(footer)
        self.clock = QTimer(self)
        self.clock.setInterval(1000)
        self.clock.timeout.connect(self.tick_clock)
        self.run_started = None
        self.tabs.currentChanged.connect(self.sync_workflow)
        self.refresh_run_summary()
        self.sync_workflow()

    def workflow(self):
        """当前工作流由所在标签决定：04 图片组图 → comp，其余 → draw。"""
        return 'comp' if self.tabs.currentIndex() == 5 else 'draw'

    def focus_workflow(self, flow):
        """主导航的两个入口指向同一页面：只切工作流标签，不复制页面与状态。"""
        index = 5 if flow == 'comp' else 0
        if self.tabs.currentIndex() != index:
            self.tabs.setCurrentIndex(index)
        else:
            self.sync_workflow()

    def sync_workflow(self, *_):
        flow = self.workflow()
        comp = flow == 'comp'
        self.run_bar.set_run_text('生成组图' if comp else '开始绘图')
        self.refresh_caption()
        self.update_dirty()
        # 分段控件与标签同步：从“图片组图”进入时，结果页默认看组图。
        self.result_switch.set_index(1 if comp else 0)
        self.history_switch.set_index(1 if comp else 0)

    def tick_clock(self):
        if self.run_started is None:
            return
        elapsed = int((datetime.now() - self.run_started).total_seconds())
        self.run_bar.set_timing(f'已运行 {elapsed} 秒')

    def toggle_log(self):
        visible = self.log_panel.toggle()
        self.log_toggle.setText('收起运行日志' if visible else '展开运行日志')

    def show_log(self, opened):
        self.log_panel.set_open(opened)
        self.log_toggle.setText('收起运行日志' if opened else '展开运行日志')

    def refresh_caption(self):
        values = self.values() if hasattr(self, 'output') else {}
        if self.workflow() == 'comp':
            task = '本次任务：图片组图'
            if self.comp_layout is not None:
                task += ' · ' + self.comp_layout.currentText().split('（')[0]
            count = self.comp_panel_table.rowCount() if hasattr(self, 'comp_panel_table') else 0
            task += f' · {count} 个面板' if count else ' · 面板未配置'
        else:
            task = '本次任务：学术绘图'
            entry = self.entry() if self.entries else None
            task += ' · ' + (entry['title'] if entry else '模板未加载')
            name = Path(self.workbook.text().strip()).name if self.workbook.text().strip() else '未选工作副本'
            task += ' · ' + name
        self.run_bar.set_caption(task)

    def run_current(self):
        """页脚唯一主按钮：按当前标签分流到绘图或组图，避免两套并排按钮。"""
        if self.workflow() == 'comp':
            self.comp_run()
        else:
            self.run()

    def show_results(self, flow):
        """把结果页切到指定工作流并跳转过去；组图与绘图共用同一页。"""
        self.result_switch.set_index(1 if flow == 'comp' else 0)
        self.tabs.setCurrentIndex(self.result_tab)


    def refresh_preview(self, *_):
        """Show the selected template's thumbnail, type and description."""
        identifier = self.template.currentData()
        entry = next((item for item in self.entries if item['id'] == identifier), None)
        if entry is None:
            self.preview_image.setPixmap(QPixmap())
            self.preview_image.setText('暂无模板示意图\n（模板目录不可用）')
            self.preview_title.setText('')
            self.preview_type.setText('')
            self.preview_desc.setText('')
            self.preview_example.setText('')
            return
        pixmap = self.entry_cache.get(entry['id'])
        if pixmap is None:
            pixmap = QPixmap(str(entry['preview']))
            self.entry_cache[entry['id']] = pixmap
        if pixmap.isNull():
            self.preview_image.original = QPixmap()
            self.preview_image.setPixmap(QPixmap())
            self.preview_image.setText('示意图文件无法读取：' + Path(entry['preview']).name)
        else:
            self.preview_image.original = pixmap
            self.preview_image.fit()
            self.preview_image.setText('')
        self.preview_title.setText(entry['title'])
        self.preview_type.setText('类型：%s　·　图 %s' % (entry['plot_type'], Path(entry['preview']).name))
        self.preview_desc.setText(entry['description'])
        self.preview_example.setText('示例：' + entry['example'])

    def open_preview(self):
        try:
            dialog = QMessageBox(self)
            dialog.setWindowTitle('模板示意图')
            dialog.setText(self.entry()['title'])
            view = ImageView()
            view.load(self.entry()['preview'])
            view.setMinimumSize(720, 480)
            dialog.layout().addWidget(view, 0, 0, 1, dialog.layout().columnCount())
            dialog.exec()
        except (OSError, ValueError) as exc:
            QMessageBox.information(self, '模板示意图', str(exc))

    def entry(self):
        identifier = self.template.currentData()
        for item in self.entries:
            if item['id'] == identifier:
                return item
        raise ValueError('请选择一个绘图模板。')

    def values(self):
        values = {}
        for row in range(self.style_table.rowCount()):
            text = self.style_table.item(row, 1).text().strip()
            if text:
                name = self.style_table.item(row, 0)
                values[name.data(Qt.ItemDataRole.UserRole) or name.text()] = text
        return values

    def create_copy(self):
        try:
            path = sci_pic_services.working_copy(self.root, self.entry(), target_dir=self.output.text().strip())
            if self.values():
                sci_pic_services.add_style_rows(path, self.values(), root=self.root)
            self.workbook.setText(str(path))
            self.remember_workbook(path)
            self.load_plot_document()
            self.status.setText('已创建工作副本：' + path.name + '；可直接在页内编辑。')
            self.status.setToolTip(str(path))
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, '工作副本', str(exc))

    def mark_document_dirty(self, *_):
        if not self.document_guard:
            self.document_dirty = True
            self.update_dirty()

    def update_dirty(self, *unused):
        """页脚保存状态与关闭提示共用一份判断，不再各写一套。"""
        if not hasattr(self, 'run_bar'):
            return
        dirty = self.dirty()
        self.run_bar.set_dirty(dirty)
        self.refresh_caption()

    def dirty(self):
        matrix = getattr(self, 'comp_matrix_dirty', False)
        scene = getattr(self, 'comp_scene_dirty', False)
        return bool(self.document_dirty or matrix or scene)

    def save_project(self):
        """把页内尚在缓冲区的内容落到副本/工程，并记录窗口状态；不触发任何分析。"""
        ok = True
        if getattr(self, 'comp_matrix_dirty', False):
            ok = self.comp_flush_matrix_autosave() and ok
        if self.workbook.text().strip():
            ok = self.save_workbook(quiet=True) and ok
        self.document_dirty = False
        self.comp_matrix_dirty = False
        self.comp_scene_dirty = False
        self.window.save_state()
        self.update_dirty()
        return ok

    def refresh_run_summary(self, *_):
        if not hasattr(self, 'run_summary'):
            return
        if not hasattr(self, 'run_bar'):
            return
        source = Path(self.workbook.text().strip()).name if self.workbook.text().strip() else '未选择工作副本'
        self.run_summary.setText(
            f'将使用工作副本：{source}；输出到：{self.output.text().strip() or self.output_root}；'
            f'样式校验：{"未知键报错" if self.strict.isChecked() else "未知键忽略并记录"}；'
            '工作副本与原图只读，每次运行生成独立目录、不清理旧目录。')
        self.update_dirty()

    @staticmethod
    def _table_rows(table):
        return [[table.item(row, col).text() if table.item(row, col) else ''
                 for col in range(table.columnCount())] for row in range(table.rowCount())]

    def populate_plot_document(self, document):
        self.document_guard = True
        try:
            self.data_table.setRowCount(0)
            for point in document.get('points', []):
                self.add_data_row(point)
            self.settings_table.setRowCount(0)
            for name, value in document.get('settings', {}).items():
                row = self.settings_table.rowCount()
                self.settings_table.insertRow(row)
                key = QTableWidgetItem(str(name))
                key.setFlags(key.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.settings_table.setItem(row, 0, key)
                self.settings_table.setItem(row, 1, QTableWidgetItem('' if value is None else str(value)))
            if not self.data_table.rowCount():
                self.add_data_row()
        finally:
            self.document_guard = False
        self.plot_document = document
        self.document_dirty = False

    def add_data_row(self, point=None):
        row = self.data_table.rowCount()
        self.data_table.insertRow(row)
        for col, field in enumerate(('category', 'value', 'note')):
            self.data_table.setItem(row, col, QTableWidgetItem(str((point or {}).get(field, ''))))
        self.document_dirty = True

    def remove_data_rows(self):
        rows = sorted({index.row() for index in self.data_table.selectedIndexes()}, reverse=True)
        if not rows:
            QMessageBox.information(self, '数据编辑', '请先选中要删除的数据行。')
            return
        for row in rows:
            self.data_table.removeRow(row)
        self.document_dirty = True

    def document_values(self):
        if self.plot_document is None:
            raise ValueError('尚未导入工作簿；请先创建或选择有效的工作副本。')
        document = dict(self.plot_document)
        document['points'] = [
            {'category': row[0], 'value': row[1], 'note': row[2]}
            for row in self._table_rows(self.data_table) if any(row)]
        document['settings'] = {row[0]: row[1] for row in self._table_rows(self.settings_table) if row[0]}
        return document

    def load_plot_document(self):
        path = self.workbook.text().strip()
        if not path or not Path(path).is_file():
            raise ValueError('找不到工作簿，请重新创建或选择工作副本。')
        try:
            document = scipic_config.read_plot_document(path)
        except Exception as exc:
            raise ValueError(f'无法读取工作簿“{Path(path).name}”：{exc}') from exc
        self.document_guard = True
        try:
            self.populate_plot_document(document)
            self.load_style()
        finally:
            self.document_guard = False
        self.document_dirty = False
        self.status.setText('已导入数据、中文设置和样式，可在页内编辑。')

    def save_workbook(self, *, quiet=False):
        try:
            path = self.workbook.text().strip()
            if not path or not Path(path).is_file():
                raise ValueError('找不到工作簿，请重新创建或选择工作副本。')
            document = self.document_values()
            try:
                scipic_config.write_plot_document(path, document)
                sci_pic_services.add_style_rows(path, self.values(), root=self.root)
            except Exception as exc:
                raise ValueError(f'无法保存工作簿“{Path(path).name}”：{exc}') from exc
            self.plot_document = document
            self.document_dirty = False
            self.status.setText('已保存数据、设置和样式：' + Path(path).name)
            return True
        except (OSError, ValueError) as exc:
            self.status.setText('保存失败')
            if not quiet:
                QMessageBox.warning(self, '保存工作副本', str(exc))
            else:
                QMessageBox.warning(self, '运行前保存', str(exc))
            return False

    def sync_workbook_state(self):
        """有工作副本且文件存在时，“打开”“文件夹”才可点。"""
        text = self.workbook.text().strip()
        path = Path(text) if text else None
        exists = bool(path) and path.is_file()
        self.open_workbook_button.setEnabled(exists)
        self.reveal_workbook_button.setEnabled(bool(path))
        self.open_workbook_button.setToolTip('导入工作副本的数据、设置和样式' if exists else '还没有可导入的工作副本')
        self.reveal_workbook_button.setToolTip(
            str(path.parent) if path else '打开工作副本所在的文件夹')
        self.save_workbook_button.setEnabled(exists)
        if text:
            # 只读框默认把光标停在末尾，长路径只能看到文件名尾部；回到行首才能从根目录读起。
            self.workbook.setCursorPosition(0)

    def open_workbook(self):
        try:
            self.load_plot_document()
        except ValueError as exc:
            QMessageBox.warning(self, '导入工作副本', str(exc))

    def reveal_workbook(self):
        text = self.workbook.text().strip()
        folder = Path(text).parent if text else self.root / 'sci-pic' / 'out' / 'workbooks'
        if folder.is_dir():
            open_path(folder)
        else:
            QMessageBox.information(self, '工作副本', f'文件夹还不存在：{folder}')

    def remember_workbook(self, path):
        """把副本记进本次会话的最近列表（去重、最多 8 条），随 state 一起持久化。"""
        text = str(path)
        items = [str(p) for p in (self.state.get('recent_workbooks') or []) if str(p).strip()]
        self.state['recent_workbooks'] = [text] + [p for p in items if p != text][:7]

    def recent_paths(self):
        """当前副本 → 历史列表 → 输出目录/工作副本目录里按时间倒序的 .xlsx，去重后最多 8 条。"""
        seen = []
        current = self.workbook.text().strip()
        if current and Path(current).is_file():
            seen.append(current)
        for item in self.state.get('recent_workbooks') or []:
            text = str(item).strip()
            if text and text not in seen and Path(text).is_file():
                seen.append(text)
        folders = []
        try:
            folders.append(as_path(self.output.text().strip() or str(self.output_root), self.root))
        except (OSError, ValueError):
            pass
        folders.append(self.output_root / 'workbooks')
        found = []
        for folder in folders:
            if not folder.is_dir():
                continue
            try:
                for path in folder.glob('*.xlsx'):
                    if path.is_file():
                        found.append((path.stat().st_mtime, path))
            except OSError:
                continue
        for _, path in sorted(found, key=lambda pair: pair[0], reverse=True):
            text = str(path)
            if text not in seen:
                seen.append(text)
        return [Path(p) for p in seen][:8]

    def use_recent(self, path):
        self.workbook.setText(str(path))
        self.remember_workbook(path)
        try:
            self.load_plot_document()
        except ValueError as exc:
            QMessageBox.warning(self, '导入工作副本', str(exc))

    def show_recent(self):
        menu = QMenu(self)
        paths = self.recent_paths()
        if not paths:
            empty = menu.addAction('还没有历史副本')
            empty.setEnabled(False)
        else:
            for path in paths:
                try:
                    stamp = datetime.fromtimestamp(path.stat().st_mtime).strftime('%m-%d %H:%M')
                except OSError:
                    stamp = ''
                action = menu.addAction(f'{path.name}    {stamp}' if stamp else path.name)
                action.setToolTip(str(path))
                action.triggered.connect(lambda _checked=False, target=path: self.use_recent(target))
            menu.addSeparator()
            menu.addAction('打开工作副本目录').triggered.connect(self.reveal_workbook)
        menu.exec(self.recent_button.mapToGlobal(self.recent_button.rect().bottomLeft()))

    def eventFilter(self, watched, event):
        if watched is self.workbook and event.type() == QEvent.Type.MouseButtonDblClick:
            self.open_workbook()
            return True
        return super().eventFilter(watched, event)

    def choose_workbook(self):
        path, _ = QFileDialog.getOpenFileName(self, '选择 SCI-Pic 工作副本', str(self.root / 'sci-pic' / 'out'), 'Excel 工作簿 (*.xlsx *.xlsm)')
        if path:
            self.workbook.setText(path)
            self.remember_workbook(path)
            try:
                self.load_plot_document()
            except ValueError as exc:
                QMessageBox.warning(self, '导入工作副本', str(exc))

    def load_style(self):
        path = self.workbook.text().strip()
        if not path or not Path(path).is_file():
            QMessageBox.information(self, '样式配置', '请先创建或选择工作副本。')
            return
        try:
            settings, locations = sci_pic_services.inspect_style(path)['settings'], sci_pic_services.inspect_style(path)['locations']
            for row in range(self.style_table.rowCount()):
                name = self.style_table.item(row, 0)
                field = name.data(Qt.ItemDataRole.UserRole) or name.text()
                self.style_table.item(row, 1).setText('' if settings.get(field) in (None, '') else str(settings[field]))
            self.status.setText('已读取 %d 个样式单元。' % len(locations))
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, '样式配置', str(exc))

    def preview_style(self):
        try:
            payload = sci_pic_services.validate_style(self.root, workbook=self.workbook.text().strip() or None,
                                                       overrides=self.values(), strict=self.strict.isChecked())
            self.status.setText('解析成功：%d 个字段；schema %s' % (len(payload['values']), payload['schema_version']))
            self.append_log(json.dumps(payload, ensure_ascii=False, indent=2) + '\n')
        except Exception as exc:
            self.status.setText('样式解析失败')
            QMessageBox.warning(self, '样式解析', str(exc))

    def open_output(self):
        open_path(as_path(self.output.text().strip() or str(self.output_root), self.root))

    def open_resolved(self):
        path = (self.current_record or {}).get('resolved_config', '')
        if path and Path(path).is_file():
            open_path(Path(path))
        else:
            QMessageBox.information(self, '解析结果', '本次运行尚未生成 resolved_config.json。')

    def open_log(self):
        if self.log_path and Path(self.log_path).is_file():
            open_path(Path(self.log_path))
        else:
            QMessageBox.information(self, '运行日志', '开始运行后会生成独立日志。')

    def open_result(self, item):
        path = Path(item.text())
        if path.exists():
            open_path(path)

    def append_log(self, text):
        self.log_panel.append(text)

    def refresh_results(self):
        self.results.clear()
        first_png = None
        for path in (self.current_record or {}).get('files', []):
            if Path(path).is_file():
                self.results.addItem(path)
                if first_png is None and Path(path).suffix.lower() == '.png':
                    first_png = path
        if first_png:
            try:
                self.result_preview.load(first_png)
                self.result_preview.setText('')
            except ValueError as exc:
                self.status.setText('结果图无法预览：' + str(exc))

    def accept_source(self, path, source_project='', source_run_id=''):
        """Called from another module's result list; mapping proposal runs off the Qt thread."""
        self.pending_source = str(path)
        self.pending_run_id = source_run_id
        self._source_project = source_project

        def worker():
            return sci_pic_services.propose_mapping(path, source_project)

        def done(proposal, error):
            if error:
                self.map_info.setText('无法识别源结果：' + error)
                return
            self.proposal = proposal
            self._fill_mapping(proposal)

        self.window.submit(worker, done)

    def _fill_mapping(self, proposal):
        self.map_category.clear()
        self.map_value.clear()
        self.map_group.clear()
        self.map_group.addItem('（无分组）', '')
        for col in proposal['category_candidates']:
            self.map_category.addItem(col, col)
        for col in proposal['value_candidates']:
            self.map_value.addItem(col, col)
        for col in proposal['group_candidates']:
            self.map_group.addItem(col, col)
        if not proposal['supported']:
            self.map_info.setText(proposal['reason'])
            return
        self.map_info.setText(
            f"可映射 {proposal['rows']} 行；忽略 {proposal['ignored']} 行；"
            f"错误 {len(proposal['errors'])} 行。{proposal['reason']}")

    def confirm_mapping(self):
        if not self.proposal or not self.pending_source:
            QMessageBox.information(self, '列映射', '请先从分析结果选择要制图的源文件。')
            return
        mapping = {'category': self.map_category.currentData(),
                   'value': self.map_value.currentData(),
                   'group': self.map_group.currentData() or ''}
        entry = self.entry()

        def worker():
            return sci_pic_services.create_work_copy_from_mapping(
                self.root, entry, self.pending_source,
                getattr(self, '_source_project', ''), self.pending_run_id, mapping,
                target_dir=self.output.text().strip() or None, style_values=self.values())

        def done(result, error):
            self.preparing = False
            if error:
                self.map_info.setText('工作副本生成失败：' + error)
                QMessageBox.warning(self, '工作副本', error)
                return
            self.workbook.setText(str(result['workbook']))
            try:
                self.load_plot_document()
            except ValueError as exc:
                QMessageBox.warning(self, '导入工作副本', str(exc))
            self.map_info.setText(f"已生成副本：{result['row_count']} 行；忽略 {result['ignored']} 行。")
            self.current_record = {'manifest_path': str(result['manifest_path'])}

        self.preparing = True
        self.window.submit(worker, done)

    def refresh_history(self):
        self.history_list.blockSignals(True)
        self.history_list.clear()
        records = history(self.root, 'sci-pic')
        for record in records:
            title = f"{record.get('started', '')} · {record.get('template_title', '')} · {record.get('status', '')}"
            item = QListWidgetItem(title)
            item.setData(Qt.ItemDataRole.UserRole, record)
            self.history_list.addItem(item)
        if not records:
            empty = QListWidgetItem('尚无绘图记录；完成一次绘图后在此回看。')
            empty.setFlags(Qt.ItemFlag.NoItemFlags)
            self.history_list.addItem(empty)
        self.history_list.blockSignals(False)

    def select_history(self):
        item = self.history_list.currentItem()
        if not item or not item.data(Qt.ItemDataRole.UserRole):
            return
        record = item.data(Qt.ItemDataRole.UserRole)
        self.current_record = record
        self.result_preview.original = QPixmap()
        self.result_preview.setPixmap(QPixmap())
        self.result_preview.setText('所选历史没有可预览的 PNG 结果')
        self.refresh_results()
        if record.get('source_project'):
            self.map_info.setText(
                f"来源项目：{record['source_project']}；运行记录：{record.get('source_run_id', '') or '—'}")

    def open_source_project(self):
        record = self.current_record or {}
        project = record.get('source_project')
        if project:
            self.window.navigate_to_key(project)
        else:
            QMessageBox.information(self, '来源项目', '本次记录没有可回溯的来源项目。')

    def run(self):
        if self.task and not self.task.completed:
            return
        if self.preparing:
            return
        try:
            source = self.workbook.text().strip()
            if not source or not Path(source).is_file():
                raise ValueError('请先创建或选择工作副本。')
            if not self.save_workbook(quiet=True):
                return
            manifest_path = (self.current_record or {}).get('manifest_path', '')
            source_project = getattr(self, '_source_project', '')
            source_run_id = self.pending_run_id

            def ready(prepared, error):
                self.preparing = False
                self.run_bar.set_busy(False)
                if error:
                    self.status.setText('准备失败')
                    self.show_log(True)
                    self.append_log('准备失败：' + str(error) + '\n')
                    QMessageBox.warning(self, '无法开始绘图', error)
                    return
                self.current_prepared, self.current_record = prepared, prepared.record
                prepared.record['status'] = 'running'
                save_record(prepared)
                self.launch(prepared.command)
            self.preparing = True
            self.run_bar.set_busy(True)
            self.status.setText('准备运行')
            self.window.submit(lambda: sci_pic_services.prepare_plot(
                self.root, self.entry(), source, self.output.text().strip() or str(self.output_root),
                style_config=source, style_overrides=self.values(), style_strict=self.strict.isChecked(),
                source_project=source_project, source_run_id=source_run_id, manifest_path=manifest_path), ready)
        except (OSError, ValueError) as exc:
            self.preparing = False
            self.run_bar.set_busy(False)
            self.status.setText('启动失败')
            self.show_log(True)
            self.append_log('启动失败：' + str(exc) + '\n')
            QMessageBox.warning(self, '无法开始绘图', str(exc))

    def launch(self, command):
        self.window.save_state()
        self.log_panel.clear()
        self.status.setText('运行中')
        self.run_bar.set_busy(True)
        self.run_started = datetime.now()
        self.run_bar.set_timing('已运行 0 秒')
        self.clock.start()
        if self.task:
            self.task.deleteLater()
        self.task = ProcessTask(self.root, command, self)
        self.task.output.connect(self.append_log)
        def finished(code, message):
            self.log_path = self.task.log_path
            self.clock.stop()
            if self.run_started is not None:
                elapsed = int((datetime.now() - self.run_started).total_seconds())
                self.run_bar.set_timing(f'本次耗时 {elapsed} 秒')
                self.run_started = None
            self.run_bar.set_busy(False)
            self.status.setText('已完成' if code == 0 else '需检查日志')
            self.append_log(message + '\n')
            if code != 0:
                self.show_log(True)
            if self.current_prepared:
                def recorded(record, error):
                    if not error:
                        self.current_record = record
                        self.refresh_results()
                        self.refresh_history()
                        self.result_switch.set_index(0)
                        self.tabs.setCurrentIndex(self.result_tab)
                    else:
                        self.append_log('运行记录未能完整保存：' + error + '\n')
                        self.show_log(True)
                self.window.submit(lambda: finish_run(self.current_prepared, code, message, self.log_path), recorded)
        self.task.finished.connect(finished)
        self.task.start()

    # ---------------- 图片组图 ----------------
    def refit_previews(self, *_):
        for view in (self.preview_image, self.result_preview, self.comp_preview):
            if view is not None:
                view.fit()

    def _comp_data_dir(self):
        return as_path(self.comp_data.text().strip() or str(self.root / 'sci-pic' / 'data'), self.root)

    def comp_choose_dir(self):
        path, _ = QFileDialog.getExistingDirectory(self, '选择位图目录', str(self.root / 'sci-pic' / 'data'))
        if path:
            self.comp_data.setText(path)
            self.comp_refresh_images()

    def comp_choose_workbook(self):
        path, _ = QFileDialog.getOpenFileName(self, '打开排版配置', str(self.root / 'sci-pic'),
                                              '排版配置 (*.json *.xlsx)')
        if path and self.comp_load_matrix_document(path):
            self.comp_workbook.setText(path)
            self.comp_source_tabs.setCurrentIndex(1)
            # 选了工作簿即按科研矩阵排版；避免布局仍停留在推荐/网格导致来源与模式不一致。
            self.comp_guard = True
            try:
                self.comp_layout.setCurrentIndex(max(0, self.comp_layout.findData('matrix')))
            finally:
                self.comp_guard = False

    def comp_apply_layout_parameters(self):
        document = self._comp_collect_matrix_document()
        if not document or not document['panels']:
            self.comp_matrix_status.setText('请先载入或添加当前组图的面板。')
            return
        path, _ = QFileDialog.getOpenFileName(
            self, '仅应用排版参数', str(self.root / 'sci-pic'), 'JSON 排版配置 (*.json)')
        if not path:
            return
        try:
            preset = sci_pic_services.composite_engine(self.root).read_matrix_config(Path(path))
        except (ValueError, OSError, RuntimeError) as exc:
            self.comp_matrix_status.setText(f'应用排版参数失败：{exc}')
            return

        for section, field, table in (('rows', '行组', self.comp_row_table),
                                      ('columns', '列组', self.comp_column_table)):
            by_group = {row.get(field): row for row in preset[section] if row.get(field)}
            groups = document[section]
            known = {row.get(field) for row in groups}
            for panel in document['panels']:
                key = panel.get(field)
                if key and key not in known:
                    groups.append({field: key, '显示标题': key, '顺序': len(groups) + 1})
                    known.add(key)
            self._comp_fill_table(table, [dict(row, **by_group.get(row.get(field), {})) for row in groups])
        if 'axes_before_reference' in preset:
            self.comp_matrix_document['axes_before_reference'] = preset['axes_before_reference']
        else:
            self.comp_matrix_document.pop('axes_before_reference', None)
        self._comp_fill_table(self.comp_axis_table, preset['axes'])
        self.comp_sync_reference_axes_switch()
        self.comp_reference_axes_preview.hide()
        self.comp_reference_axes_status.hide()
        self.comp_apply_matrix_settings({**document['settings'], **preset['settings']})
        self.comp_matrix_on_edit()
        self.comp_matrix_status.setText(f'已从 {Path(path).name} 应用排版参数，当前图片已保留。正在自动保存…')

    def comp_choose_project(self):
        path, _ = QFileDialog.getOpenFileName(self, '选择组图工程 JSON', str(self.root / 'sci-pic'),
                                              '组图工程 (*.json)')
        if path:
            self.comp_project.setText(path)
            self.comp_source_tabs.setCurrentIndex(2)

    def comp_new_matrix_editor(self):
        """在页内建立一份空白矩阵编辑文档；不再自动打开外部 Excel。"""
        if not self.comp_flush_matrix_autosave():
            return
        self.comp_matrix_document = scipic_config.matrix_document(
            [{'行组': f'行{i + 1}', '显示标题': f'行{i + 1}', '顺序': i + 1} for i in range(2)],
            [{'列组': f'列{i + 1}', '显示标题': f'列{i + 1}', '顺序': i + 1} for i in range(2)],
            [], axes=self.comp_default_axes(), settings={'label_position': self.comp_label_pos.currentData(),
                          'label_style': self.comp_label_style.currentData(),
                          'fit': self.comp_fit.currentData(),
                           'label_order': 'row-major',
                           'gap_mm': self.comp_gap.currentData(),
                           'margin_mm': self.comp_margin.currentData(),
                           'width_cm': self.comp_width.currentData() or '',
                           'dpi': self.comp_dpi.currentData(),
                           'label_size_pt': self.comp_label_size.currentData() or '',
                           'header_font_size_pt': self.comp_header_font_size.currentData()},
            workbook=str(self.root / 'sci-pic' / 'out' / 'matrix' / f'matrix_{uuid.uuid4().hex[:10]}.json'))
        self.comp_matrix_dirty = False
        self.comp_populate_matrix_tables()
        self.comp_source_tabs.setCurrentIndex(1)
        self.comp_workbook.setText('')
        self.comp_status.setText('已建立空白矩阵。可添加图片或导入 CSV，再保存排版配置。')

    @staticmethod
    def comp_default_axes():
        return sci_pic_services.default_matrix_axes()

    def comp_show_matrix_axes(self):
        self.comp_source_tabs.setCurrentIndex(1)
        self.comp_matrix_tabs.setCurrentWidget(self.comp_axis_table)
        self.comp_axis_table.setFocus()

    def comp_sync_reference_axes_switch(self):
        document = self.comp_matrix_document or {}
        switch = self.comp_reference_axes_switch
        previous = switch.blockSignals(True)
        switch.setCurrentIndex(int('axes_before_reference' in document))
        switch.blockSignals(previous)

    def comp_apply_reference_axes(self, enabled=1):
        status = self.comp_reference_axes_status
        status.show()
        if not self.comp_flush_matrix_autosave():
            status.setText(self.comp_matrix_status.text())
            self.comp_sync_reference_axes_switch()
            return
        self.comp_reference_axes_preview.hide()
        if not enabled:
            document = self.comp_matrix_document or {}
            original = document.pop('axes_before_reference', None)
            if original is not None:
                self._comp_fill_table(self.comp_axis_table, original)
                self.comp_matrix_on_edit()
                self.comp_refresh_reference_axes_preview('参考图箭头已关闭，已恢复原有方向轴。')
            return
        source = self.comp_source_index()
        try:
            if source == 0:
                request = CompositeRequest(
                    data_dir=str(self._comp_data_dir()), output_dir='',
                    rows=self.comp_rows.currentData() or None, columns=self.comp_columns.currentData() or None,
                    fit=self.comp_fit.currentData(), label_position=self.comp_label_pos.currentData(),
                    label_style=self.comp_label_style.currentData())
                self.comp_matrix_document = sci_pic_services.read_composite_document(self.root, request)
                self.comp_populate_matrix_tables()
                self.comp_workbook.clear()
                self.comp_on_control_changed()
            elif source == 2:
                raise ValueError('请先切换到「位图目录」或打开「矩阵配置」。')
            elif not isinstance(self.comp_matrix_document, dict):
                path = self.comp_workbook.text().strip()
                if path:
                    if not self.comp_load_matrix_document(path):
                        raise ValueError(self.comp_matrix_status.text())
                else:
                    self.comp_new_matrix_editor()
        except (ValueError, OSError, RuntimeError) as exc:
            status.setText(f'无法套用参考图箭头：{exc}')
            self.comp_sync_reference_axes_switch()
            return
        axes = self._comp_table_rows(self.comp_axis_table)
        self.comp_matrix_document.setdefault('axes_before_reference', deepcopy(axes))
        reference = self.comp_default_axes()
        for axis in reference:
            axis.update({'标题': '', '箭头长度_mm': '7', '箭头宽度_mm': '3.8',
                         '颜色': '#52A8D4', '渐变终点色': '#DF7575'})
            matched = next((row for row in axes if row['方向'] == axis['方向']), None)
            if matched is None:
                axes.append(axis)
            else:
                axis['轴ID'] = matched['轴ID'] or axis['轴ID']
                matched.update(axis)
        self._comp_fill_table(self.comp_axis_table, axes)
        self.comp_matrix_on_edit()
        self.comp_show_matrix_axes()
        self.comp_sync_reference_axes_switch()
        status.show()
        self.comp_refresh_reference_axes_preview('参考图箭头已开启。')

    def comp_refresh_reference_axes_preview(self, message):
        status = self.comp_reference_axes_status
        document = self._comp_collect_matrix_document()
        if not document['panels']:
            status.setText(message + '添加或导入面板后即可预览组图。')
            return
        try:
            engine = sci_pic_services.composite_engine(self.root)
            original = document.get('workbook') or self.comp_workbook.text().strip()
            document['settings'].update({'dpi': 80, 'formats': 'png'})
            with TemporaryDirectory(prefix='scipic-axes-') as directory:
                folder = Path(directory)
                config = engine.write_matrix_config(folder / 'preview.json', document,
                                                    source_path=as_path(original, self.root) if original else None)
                result = engine.run_composite(workbook_path=config, out_dir=folder)
                run_dir = Path(result['run_dir'])
                self.comp_load_preview(str(run_dir))
                preview = self.comp_preview.original.scaled(
                    QSize(460, 200), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
                self.comp_reference_axes_preview.setPixmap(preview)
                self.comp_reference_axes_preview.show()
        except (ValueError, OSError, RuntimeError) as exc:
            self.comp_load_preview(self.comp_run_dir)
            status.setText(f'{message}预览更新失败：{exc}')
            return
        status.setText(message + '预览已更新。点击「05 生成组图」导出。')

    def _comp_matrix_field(self, table, key):
        header = table.horizontalHeaderItem(key)
        return header.data(Qt.ItemDataRole.UserRole) or header.text()

    def _comp_fill_table(self, table, rows):
        previous_guard = self.comp_matrix_guard
        self.comp_matrix_guard = True
        try:
            table.setRowCount(0)
            headers = [self._comp_matrix_field(table, col) for col in range(table.columnCount())]
            for index, row in enumerate(rows):
                table.insertRow(index)
                for col, key in enumerate(headers):
                    value = '' if row is None else row.get(key, '')
                    text = '' if value is None else str(value)
                    item = QTableWidgetItem(text)
                    if table is self.comp_panel_table and key == '图片路径':
                        item.setToolTip(text)
                    table.setItem(index, col, item)
        finally:
            self.comp_matrix_guard = previous_guard

    def _comp_table_rows(self, table):
        headers = [self._comp_matrix_field(table, col) for col in range(table.columnCount())]
        rows = []
        for row in range(table.rowCount()):
            item = {key: (table.item(row, col).text().strip() if table.item(row, col) else '')
                    for col, key in enumerate(headers)}
            if any(item.values()):
                rows.append(item)
        return rows

    def comp_populate_matrix_tables(self):
        document = self.comp_matrix_document
        if not isinstance(document, dict):
            return
        self._comp_fill_table(self.comp_panel_table, document.get('panels') or [])
        self._comp_fill_table(self.comp_row_table, document.get('rows') or [])
        self._comp_fill_table(self.comp_column_table, document.get('columns') or [])
        self._comp_fill_table(self.comp_axis_table, document.get('axes') or [])
        self.comp_sync_reference_axes_switch()
        self.comp_reference_axes_preview.hide()
        self.comp_reference_axes_status.hide()
        settings = [{'参数': str(key), '填写值': '' if value is None else str(value)}
                    for key, value in (document.get('settings') or {}).items()]
        self._comp_fill_table(self.comp_settings_table, settings)

    def comp_matrix_on_edit(self, *_):
        if self.comp_matrix_guard or not isinstance(self.comp_matrix_document, dict):
            return
        self.comp_matrix_dirty = True
        self.comp_matrix_status.setText('正在自动保存…')
        self.comp_matrix_save_timer.start()

    def comp_flush_matrix_autosave(self):
        self.comp_matrix_save_timer.stop()
        return not self.comp_matrix_dirty or self.comp_save_matrix_document(quiet=True, automatic=True)

    def comp_matrix_insert_row(self, table):
        self.comp_matrix_guard = True
        try:
            table.insertRow(table.rowCount())
            for col in range(table.columnCount()):
                field = self._comp_matrix_field(table, col)
                value = '5' if table is self.comp_axis_table and field == '线宽_pt' else ''
                table.setItem(table.rowCount() - 1, col, QTableWidgetItem(value))
        finally:
            self.comp_matrix_guard = False
        self.comp_matrix_on_edit()

    def comp_matrix_add_images(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, '选择组图源图片', str(self._comp_data_dir()),
            '位图 (*.png *.jpg *.jpeg *.tif *.tiff *.bmp *.webp)')
        if not paths:
            return
        if not isinstance(self.comp_matrix_document, dict):
            self.comp_new_matrix_editor()
        self.comp_matrix_append_panels([{'图片路径': path, '启用': '是'} for path in paths])

    def comp_matrix_reflow(self):
        panels = self._comp_table_rows(self.comp_panel_table)
        if not panels:
            self.comp_matrix_status.setText('请先添加图片或导入面板数据。')
            return
        for panel in panels:
            for key in ('行组', '列组', '行顺序', '列顺序'):
                panel.pop(key, None)
        self.comp_matrix_assign_panels(panels)

    def comp_matrix_append_panels(self, imported):
        panels = self._comp_table_rows(self.comp_panel_table) + imported
        self.comp_matrix_assign_panels(panels)

    def comp_matrix_assign_panels(self, panels):
        row_groups = self._comp_table_rows(self.comp_row_table)
        col_groups = self._comp_table_rows(self.comp_column_table)
        for field, groups in (('行组', row_groups), ('列组', col_groups)):
            groups[:] = [group for group in groups if group[field]]
            known = {group[field] for group in groups}
            for panel in panels:
                key = panel.get(field)
                if key and key not in known:
                    groups.append({field: key, '显示标题': key, '顺序': len(groups) + 1})
                    known.add(key)

        unassigned = [panel for panel in panels if not panel.get('行组') or not panel.get('列组')]
        if unassigned:
            engine = sci_pic_services.composite_engine(self.root)
            rows, columns = engine._matrix_grid_dims(len(panels), self.comp_rows.currentData(),
                                                     self.comp_columns.currentData())
            if len(panels) > rows * columns:
                self.comp_matrix_status.setText(f'{rows}×{columns} 放不下 {len(panels)} 张图片，请增大行列数。')
                return
            for groups, field, prefix, count in ((row_groups, '行组', '行', rows),
                                                  (col_groups, '列组', '列', columns)):
                while len(groups) < count:
                    order = len(groups) + 1
                    key = f'{prefix}{order}'
                    while any(group[field] == key for group in groups):
                        key += '_'
                    groups.append({field: key, '显示标题': key, '顺序': order})
            occupied = {(panel.get('行组'), panel.get('列组')) for panel in panels}
            # 先安排已填写一个分组的面板，给它们保留可用位置。
            unassigned.sort(key=lambda panel: not (panel.get('行组') or panel.get('列组')))
            for panel in unassigned:
                slot = next(((r, c) for r in range(rows) for c in range(columns)
                             if (row_groups[r]['行组'], col_groups[c]['列组']) not in occupied
                             and (not panel.get('行组') or panel['行组'] == row_groups[r]['行组'])
                             and (not panel.get('列组') or panel['列组'] == col_groups[c]['列组'])), None)
                if slot is None:
                    self.comp_matrix_status.setText('当前分组没有空位，请增大行列数或使用「按行列重排」。')
                    return
                r, c = slot
                pair = row_groups[r]['行组'], col_groups[c]['列组']
                occupied.add(pair)
                panel.update({'行组': pair[0], '列组': pair[1], '行顺序': r + 1, '列顺序': c + 1})
        self._comp_fill_table(self.comp_panel_table, panels)
        self._comp_fill_table(self.comp_row_table, row_groups)
        self._comp_fill_table(self.comp_column_table, col_groups)
        self.comp_matrix_tabs.setCurrentWidget(self.comp_panel_table)
        self.comp_matrix_on_edit()
        self.comp_matrix_status.setText(f'面板表已更新，共 {len(panels)} 张图片。正在自动保存…')

    def comp_matrix_import_data(self):
        filename, _ = QFileDialog.getOpenFileName(
            self, '导入矩阵面板数据', str(self._comp_data_dir()), '表格数据 (*.csv *.tsv *.txt *.data)')
        if not filename:
            return
        source = Path(filename)
        table = self.comp_panel_table
        headers = [self._comp_matrix_field(table, col) for col in range(table.columnCount())]
        required = {'图片路径'}
        try:
            raw = source.read_bytes()
            try:
                text = raw.decode('utf-8-sig')
            except UnicodeDecodeError:
                text = raw.decode('gb18030')
            delimiter = '\t' if '\t' in text.partition('\n')[0] else ','
            reader = csv.reader(io.StringIO(text), delimiter=delimiter, strict=True)
            fields = [field.strip() for field in next(reader, [])]
            if not required.issubset(fields) or len(set(fields)) != len(fields):
                raise ValueError('表头须包含图片路径，且列名不能重复。行组和列组可留空，由矩阵自动填写。')
            imported = []
            for values in reader:
                if not any(value.strip() for value in values):
                    continue
                row = dict(zip(fields, (value.strip() for value in values)))
                if len(values) != len(fields) or any(not row.get(key) for key in required):
                    raise ValueError(f'第 {reader.line_num} 行缺少必填值，或列数与表头不一致。')
                row['图片路径'] = str((source.parent / row['图片路径']).resolve())
                imported.append({key: row[key] for key in headers if key in row})
            if not imported:
                raise ValueError('文件中没有面板数据。')
        except (OSError, ValueError, csv.Error) as exc:
            QMessageBox.warning(self, '导入矩阵面板数据', str(exc))
            return
        if not isinstance(self.comp_matrix_document, dict):
            if self.comp_workbook.text().strip():
                self.comp_source_tabs.setCurrentIndex(1)
                self.comp_load_matrix_document()
                if not isinstance(self.comp_matrix_document, dict):
                    return
            else:
                self.comp_new_matrix_editor()
                self._comp_fill_table(self.comp_row_table, [])
                self._comp_fill_table(self.comp_column_table, [])
        self.comp_matrix_append_panels(imported)

    def comp_matrix_remove_row(self):
        row = self.comp_panel_table.currentRow()
        if row < 0:
            QMessageBox.information(self, '矩阵编辑', '请先在“面板”表选中一行。')
            return
        self.comp_panel_table.removeRow(row)
        self.comp_matrix_on_edit()

    def comp_matrix_clear_panels(self):
        count = self.comp_panel_table.rowCount()
        if not count or not isinstance(self.comp_matrix_document, dict):
            return
        answer = QMessageBox.question(
            self, '清空面板行', f'清空当前配置中的 {count} 个面板行并自动保存？原始图片和排版参数会保留。',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel)
        if answer == QMessageBox.StandardButton.Yes:
            self._comp_fill_table(self.comp_panel_table, [])
            self.comp_matrix_on_edit()

    def comp_load_matrix_document(self, path=None, *, quiet=False):
        if not self.comp_flush_matrix_autosave():
            return False
        try:
            request = (CompositeRequest(data_dir='', output_dir='', workbook=path)
                       if path else self.comp_build_request())
            document = sci_pic_services.read_composite_document(self.root, request)
        except (ValueError, OSError, RuntimeError) as exc:
            if not quiet:
                QMessageBox.warning(self, '矩阵载入', str(exc))
            self.comp_matrix_status.setText('矩阵载入失败：' + str(exc))
            return
        self.comp_matrix_document = document
        self.comp_matrix_dirty = False
        self.comp_populate_matrix_tables()
        self.comp_apply_matrix_settings(document.get('settings') or {})
        self.comp_matrix_dirty = False
        self.comp_matrix_status.setText(
            f"已载入 {len(document.get('panels') or [])} 个面板；来源 {Path(document.get('workbook', '')).name or '位图目录'}。")

        return True

    def _comp_select_value(self, widget, value):
        index = widget.findData(value)
        if index >= 0 and str(widget.currentData()) != str(value):
            widget.setCurrentIndex(index)

    def comp_apply_matrix_settings(self, settings):
        """载入时先用工作簿设置恢复右侧控件，再把最终控件值写回设置表。"""
        if not isinstance(self.comp_matrix_document, dict):
            return
        values = {str(key): '' if value is None else str(value)
                  if not isinstance(value, list) else ','.join(map(str, value))
                  for key, value in (settings or {}).items()}
        previous_guard = self.comp_matrix_guard
        self.comp_matrix_guard = True
        try:
            self._comp_select_value(self.comp_label_pos, values.get('label_position', ''))
            self._comp_select_value(self.comp_label_style, values.get('label_style', ''))
            self._comp_select_value(self.comp_fit, values.get('fit', ''))
            self.comp_gap.set_numeric(values.get('gap_mm', ''))
            self.comp_margin.set_numeric(values.get('margin_mm', ''))
            self.comp_width.set_numeric(values.get('width_cm', ''))
            self.comp_dpi.set_numeric(values.get('dpi', ''))
            self.comp_label_size.set_numeric(values.get('label_size_pt', ''))
            self.comp_header_font_size.set_numeric(values.get('header_font_size_pt') or 8.0)
        finally:
            self.comp_matrix_guard = previous_guard
        text = lambda value: '' if value is None else str(value)
        restored = {
            'label_position': text(self.comp_label_pos.currentData()),
            'label_style': text(self.comp_label_style.currentData()),
            'fit': text(self.comp_fit.currentData()),
            'gap_mm': text(self.comp_gap.currentData()),
            'margin_mm': text(self.comp_margin.currentData()),
            'width_cm': self.comp_width.currentData() or '',
            'dpi': text(self.comp_dpi.currentData()),
            'label_size_pt': text(self.comp_label_size.currentData()),
            'header_font_size_pt': text(self.comp_header_font_size.currentData()),
        }
        for key, value in values.items():
            if key not in restored and value:
                restored[key] = value
        if not restored.get('label_order'):
            restored['label_order'] = 'row-major'
        self.comp_matrix_document['settings'] = restored
        self._comp_fill_table(self.comp_settings_table,
                              [{'参数': key, '填写值': value} for key, value in restored.items()])

    def _comp_collect_matrix_document(self):
        if not isinstance(self.comp_matrix_document, dict):
            return None
        document = dict(self.comp_matrix_document)
        document['version'] = 1
        document['panels'] = self._comp_table_rows(self.comp_panel_table)
        document['rows'] = self._comp_table_rows(self.comp_row_table)
        document['columns'] = self._comp_table_rows(self.comp_column_table)
        document['settings'] = {row['参数']: row['填写值']
                                for row in self._comp_table_rows(self.comp_settings_table) if row.get('参数')}
        document['settings'].setdefault('formats', 'png,pdf,svg')
        document['axes'] = self._comp_table_rows(self.comp_axis_table)
        return document

    def comp_save_matrix_document(self, *, quiet=False, save_as=False, automatic=False):
        document = self._comp_collect_matrix_document()
        if document is None:
            if not quiet:
                QMessageBox.information(self, '矩阵保存', '请先新建或载入矩阵。')
            return False
        path = document.get('workbook', '') if automatic else (
            self.comp_workbook.text().strip() or document.get('workbook', ''))
        if path and path == self.comp_project.text().strip():
            path = ''
        if save_as:
            suggested = as_path(path, self.root).with_suffix('.json') if path else self.root / 'matrix.json'
            path, _ = QFileDialog.getSaveFileName(self, '保存排版配置', str(suggested), 'JSON 排版配置 (*.json)')
            if not path:
                return False
            path = str(Path(path).with_suffix('.json'))
        elif not path or (quiet and Path(path).suffix.lower() != '.json'):
            path = str(self.root / 'sci-pic' / 'out' / 'matrix' / f'matrix_{uuid.uuid4().hex[:10]}.json')
        target = as_path(str(path), self.root)
        stamp = datetime.now().strftime('%Y%m%d_%H%M%S_%f')
        backup = target.with_name(target.stem + f'.backup_{stamp}' + target.suffix)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists() and target.suffix.lower() != '.json':
                shutil.copy2(target, backup)
            saved = sci_pic_services.save_composite_document(self.root, document, str(target))
            if target.suffix.lower() == '.json':
                normalized = sci_pic_services.composite_engine(self.root).read_matrix_config(target)
                if [p.get('图片路径') for p in document['panels']] != [p.get('图片路径') for p in normalized['panels']]:
                    self._comp_fill_table(self.comp_panel_table, normalized['panels'])
                document = normalized
        except (ValueError, OSError, RuntimeError) as exc:
            if backup.exists():
                shutil.copy2(backup, target)
            if not quiet:
                QMessageBox.warning(self, '矩阵保存', str(exc))
            self.comp_matrix_status.setText('矩阵保存失败：' + str(exc))
            return False
        self.comp_matrix_document = document
        self.comp_matrix_document['workbook'] = saved
        self.comp_matrix_save_timer.stop()
        self.comp_matrix_dirty = False
        self.comp_workbook.setText(saved)
        self.comp_matrix_status.setText(('已自动保存：' if automatic else '已保存：') + Path(saved).name)
        self.comp_matrix_status.setToolTip(saved)
        return True


    def comp_refresh_images(self):
        data = self.comp_data.text().strip()

        def worker():
            return sci_pic_services.list_composite_images(self.root, data)

        def done(payload, error):
            self.comp_images.clear()
            if error:
                self.comp_status.setText('图片发现失败：' + error)
                return
            images, _clipped = payload
            for item in images:
                text = f"{item['name']}　{item['width_px']}×{item['height_px']}　{item['direction']}　比例 {item['aspect']}"
                row = QListWidgetItem(text)
                row.setData(Qt.ItemDataRole.UserRole, item)
                self.comp_images.addItem(row)
            self.comp_status.setText(f'发现 {len(images)} 张位图。')

        self.window.submit(worker, done)

    def comp_build_request(self):
        rows = self.comp_rows.currentData() or None
        columns = self.comp_columns.currentData() or None
        for control in (self.comp_label_size, self.comp_gap, self.comp_margin, self.comp_width,
                        self.comp_dpi, self.comp_header_font_size):
            control.commit_text()
        width = float(self.comp_width.currentData() or 0)
        mode = self.comp_layout.currentData()
        # 用户显式填了行列，即按确定性网格排版；固定预设模式下不套用旧推荐候选的场景。
        if (rows is not None or columns is not None) and mode == 'recommended':
            mode = 'grid'
        chosen = self.comp_chosen if mode == 'recommended' else None
        workbook = self.comp_workbook.text().strip()
        project = self.comp_project.text().strip()
        source_index = self.comp_source_index()
        # 有未保存的场景对象修改时优先保存当前工程，生成不得从来源重建场景。
        if self.comp_scene_dirty and self.comp_scene is not None:
            if source_index != 1:
                source_index = 2
            try:
                project = sci_pic_services.composite_scene_save(
                    self.root, self.comp_scene, self.comp_project.text().strip() or None)
            except (ValueError, OSError, RuntimeError) as exc:
                raise ValueError('场景修改保存失败：' + str(exc)) from exc
            self.comp_project.setText(project)
            if source_index == 2:
                self.comp_source_tabs.setCurrentIndex(2)
            self.comp_scene_dirty = False
        # 来源由当前标签页决定：0 位图目录 / 1 矩阵工作簿 / 2 已存工程；三者互斥由引擎校验。
        data_dir = self.comp_data.text().strip() if source_index == 0 else ''
        if source_index != 1:
            workbook = ''
        if source_index != 2:
            project = ''
        if self.comp_matrix_dirty and source_index in (0, 1):
            if not self.comp_flush_matrix_autosave():
                raise ValueError('矩阵配置保存失败，请检查「矩阵配置」中的保存提示。')
            source_index = 1
            workbook = self.comp_workbook.text().strip()
            data_dir = ''
            project = ''
            self.comp_source_tabs.setCurrentIndex(1)
        if source_index == 1 and not workbook:
            raise ValueError('请先打开排版配置，或在页内矩阵添加面板。')
        if source_index == 2 and not project:
            raise ValueError('当前为「已存工程」来源，请先选择 composite_project.json。')
        return CompositeRequest(
            data_dir=data_dir,
            output_dir=str(self.root / 'sci-pic' / 'out' / 'composite'),
            project=project, workbook=workbook,
            layout=mode,
            rows=rows, columns=columns,
            width_cm=width if width > 0 else None,
            gap_mm=float(self.comp_gap.currentData()),
            margin_mm=float(self.comp_margin.currentData()),
            fit=self.comp_fit.currentData(), dpi=int(self.comp_dpi.currentData()),
            label_position=self.comp_label_pos.currentData(),
            label_size_pt=self.comp_label_size.currentData(),
            label_style=self.comp_label_style.currentData(),
            target=self.comp_target.currentData(),
            layout_spec=chosen)

    def comp_recommend(self):
        self.comp_grid_timer.stop()
        self.comp_invalidate_chosen()
        revision = self.comp_recommend_revision
        try:
            request = self.comp_build_request()
        except ValueError as exc:
            self.comp_status.setText('推荐失败：' + str(exc))
            QMessageBox.warning(self, '组图', str(exc))
            return

        def worker():
            return sci_pic_services.recommend_composite_layout(self.root, request)

        def done(payload, error):
            if revision != self.comp_recommend_revision:
                return
            if error:
                self.comp_status.setText('推荐失败：' + error)
                return
            candidates = payload.get('candidates', [])
            for index, cand in enumerate(candidates):
                title = f"#{index + 1}　{cand['family']}　{cand['rows']}×{cand['columns']}　评分 {cand['score']}"
                row = QListWidgetItem(title)
                row.setData(Qt.ItemDataRole.UserRole, cand)
                row.setToolTip(cand.get('reason', ''))
                self.comp_candidates.addItem(row)
            if request.data_dir and request.layout in ('grid', 'custom') and (request.rows or request.columns) and candidates:
                grid = candidates[0]
                self.comp_status.setText(f"按手动行列排版：{grid['rows']}×{grid['columns']}。")
            else:
                self.comp_status.setText(f"候选 {len(candidates)} 个；面板 {payload.get('panel_count', 0)} 张。")

        self.window.submit(worker, done)

    def comp_on_grid_changed(self, *_):
        if self.comp_guard or getattr(self, '_comp_restoring_state', False):
            return
        self.comp_invalidate_chosen()
        if (self.comp_source_index() == 0 and self.comp_data.text().strip()
                and self.comp_layout.currentData() in ('recommended', 'grid', 'custom')):
            self.comp_status.setText('按当前行列更新推荐方案…')
            self.comp_grid_timer.start()

    def comp_invalidate_chosen(self, *_):
        if not self.comp_guard:
            self.comp_chosen = None
            self.comp_recommend_revision += 1
            self.comp_grid_timer.stop()
            self.comp_candidates.clear()

    def comp_on_control_changed(self, *_):
        """右侧控件是参数源；改动同步到页内矩阵设置表并标记待保存。"""
        if not isinstance(self.comp_matrix_document, dict) or self.comp_matrix_guard:
            return
        settings = {row['参数']: row['填写值']
                    for row in self._comp_table_rows(self.comp_settings_table) if row.get('参数')}
        settings.update({
            'label_position': self.comp_label_pos.currentData(),
            'label_style': self.comp_label_style.currentData(),
            'fit': self.comp_fit.currentData(),
            'gap_mm': self.comp_gap.currentData(),
            'margin_mm': self.comp_margin.currentData(),
            'width_cm': self.comp_width.currentData() or '',
            'dpi': self.comp_dpi.currentData(),
            'label_size_pt': self.comp_label_size.currentData() or '',
            'header_font_size_pt': self.comp_header_font_size.currentData(),
        })
        self.comp_matrix_document['settings'] = settings
        self._comp_fill_table(self.comp_settings_table,
                              [{'参数': str(key), '填写值': '' if value is None else str(value)}
                               for key, value in settings.items()])
        self.comp_matrix_on_edit()

    def comp_on_layout_changed(self, *_):
        """布局方式与来源标签联动：已有工作簿走矩阵标签，否则留在位图目录由引擎自动预填。"""
        if getattr(self, '_comp_restoring_state', False):
            self.comp_invalidate_chosen()
            return
        self.comp_invalidate_chosen()
        self.comp_update_layout_sketch()
        mode = self.comp_layout.currentData()
        if mode == 'matrix':
            if self.comp_workbook.text().strip():
                self.comp_source_tabs.setCurrentIndex(1)
            else:
                # 目录来源选矩阵时，生成前会把图片按网格写入 JSON 排版配置。
                self.comp_source_tabs.setCurrentIndex(0)
        elif self.comp_project.text().strip():
            self.comp_source_tabs.setCurrentIndex(2)
        else:
            self.comp_source_tabs.setCurrentIndex(0)

    def comp_source_index(self) -> int:
        """当前来源标签页：0 位图目录 / 1 矩阵工作簿 / 2 已存工程。"""
        return self.comp_source_tabs.currentIndex()

    _LAYOUT_SKETCH = {
        'recommended': '□ □ □\n□ □ □　自动评分',
        'grid': '□ □ □\n□ □ □　规则网格',
        'single-row': '□ □ □ □　单行横排',
        'single-column': '□\n□\n□　单列竖排',
        'matrix': '▢ ▢ ▢\n▢ ▢ ▢　行组×列组',
        'custom': '□ □\n□ □　自定义网格',
    }

    def comp_update_layout_sketch(self):
        """按当前布局方式刷新版式示意文字。"""
        mode = self.comp_layout.currentData()
        self.comp_sketch.setText(self._LAYOUT_SKETCH.get(mode, ''))

    def comp_load_preview(self, run_dir: str):
        """在页内载入最近结果的缩略预览；找不到组图时清空提示。"""
        directory = Path(run_dir) if run_dir else None
        candidate = directory / 'composite.png' if directory else None
        if candidate and candidate.is_file():
            pixmap = QPixmap(str(candidate))
            if not pixmap.isNull():
                self.comp_preview.load(str(candidate))
                self.comp_preview.setText('')
                self.refit_previews()
                return
        self.comp_preview.original = QPixmap()
        self.comp_preview.setPixmap(QPixmap())
        self.comp_preview.setText('生成后在此预览组图')

    def comp_select_candidate(self):
        item = self.comp_candidates.currentItem()
        if not item:
            return
        cand = item.data(Qt.ItemDataRole.UserRole)
        self.comp_chosen = cand
        family = cand.get('family')
        mapping = {'grid': 'grid', 'single-row': 'single-row', 'single-column': 'single-column'}
        if family in mapping:
            self.comp_guard = True
            try:
                self.comp_layout.setCurrentIndex(max(0, self.comp_layout.findData(mapping[family])))
                row_idx = self.comp_rows.findData(int(cand.get('rows') or 0))
                col_idx = self.comp_columns.findData(int(cand.get('columns') or 0))
                if row_idx >= 0:
                    self.comp_rows.setCurrentIndex(row_idx)
                if col_idx >= 0:
                    self.comp_columns.setCurrentIndex(col_idx)
            finally:
                self.comp_guard = False
        self.comp_status.setText(f"已选方案：{family} {cand.get('rows')}×{cand.get('columns')}；{cand.get('reason', '')}")

    def comp_run(self):
        if self.task and not self.task.completed:
            return
        try:
            request = self.comp_build_request()
            if request.layout == 'matrix' and request.data_dir:
                document = sci_pic_services.read_composite_document(self.root, request)
                options = request.to_dict()
                document['settings'].update({key: options[key] for key in
                                             ('gap_mm', 'margin_mm', 'width_cm', 'dpi', 'label_size_pt')})
                document['settings']['header_font_size_pt'] = self.comp_header_font_size.currentData()
                self.comp_matrix_document = document
                self.comp_populate_matrix_tables()
                self.comp_matrix_dirty = True
                self.comp_workbook.clear()
                request = self.comp_build_request()
        except (ValueError, OSError, RuntimeError) as exc:
            self.comp_status.setText('组图失败：' + str(exc))
            QMessageBox.warning(self, '组图', str(exc))
            return

        def worker():
            return sci_pic_services.run_composite_request(self.root, request)

        def done(result, error):
            self.clock.stop()
            if self.run_started is not None:
                elapsed = int((datetime.now() - self.run_started).total_seconds())
                self.run_bar.set_timing(f'本次耗时 {elapsed} 秒')
                self.run_started = None
            self.run_bar.set_busy(False)
            if error:
                self.status.setText('需检查日志')
                self.comp_status.setText('组图失败：' + error)
                self.append_log('组图失败：' + error + '\n')
                self.show_log(True)
                QMessageBox.warning(self, '组图', error)
                return
            if result.status != 'completed':
                self.status.setText('需检查日志')
                self.comp_status.setText('组图失败：' + result.message)
                self.append_log('组图失败：' + result.message + '\n')
                self.show_log(True)
                QMessageBox.warning(self, '组图', result.message)
                return
            self.comp_run_dir = result.run_dir
            self.comp_results.clear()
            for path in result.outputs:
                self.comp_results.addItem(path)
            record = {'started': datetime.now().isoformat(timespec='seconds'),
                      'run_dir': result.run_dir, 'panel_count': result.panel_count,
                      'layout': result.layout, 'message': result.message,
                      'outputs': list(result.outputs), 'project_file': result.project_file}
            self.comp_history_records.insert(0, record)
            self.comp_history_records = self.comp_history_records[:20]
            self.comp_refresh_history()
            self.comp_load_preview(result.run_dir)
            # 载入工程场景供图层 / 属性编辑；源图哈希已在引擎侧核对。
            try:
                opened = sci_pic_services.composite_scene_open(self.root, result.project_file)
                self.comp_load_scene(opened['scene'])
            except Exception:
                self.comp_scene = None
            self.comp_status.setText(f"已生成 {result.panel_count} 面板；工程 {Path(result.project_file).name}。")
            self.status.setText('已完成')
            self.append_log(f'组图完成：{result.panel_count} 个面板 · {result.layout} · {result.message}\n')
            self.result_switch.set_index(1)
            self.tabs.setCurrentIndex(self.result_tab)
            self.window.save_state()

        self.comp_status.setText('组图生成中…')
        self.status.setText('运行中')
        self.append_log('开始生成组图…\n')
        self.run_bar.set_busy(True)
        self.run_started = datetime.now()
        self.run_bar.set_timing('已运行 0 秒')
        self.clock.start()
        self.comp_scene_dirty = False
        self.window.submit(worker, done)

    def comp_open_result(self, item):
        path = Path(item.text())
        if path.is_file():
            open_path(path)

    def comp_open_run_dir(self):
        folder = Path(self.comp_run_dir) if self.comp_run_dir else self._comp_data_dir()
        if folder.is_dir():
            open_path(folder)
        else:
            QMessageBox.information(self, '工程目录', '本次运行尚未生成目录。')

    def comp_refresh_history(self):
        self.comp_history.blockSignals(True)
        self.comp_history.clear()
        for record in self.comp_history_records:
            title = f"{record.get('started', '')}　{record.get('layout', '')}　{record.get('panel_count', 0)} 面板"
            row = QListWidgetItem(title)
            row.setData(Qt.ItemDataRole.UserRole, record)
            self.comp_history.addItem(row)
        if not self.comp_history_records:
            empty = QListWidgetItem('本次会话尚无组图记录；生成一次后在此回看。')
            empty.setFlags(Qt.ItemFlag.NoItemFlags)
            self.comp_history.addItem(empty)
        self.comp_history.blockSignals(False)

    def comp_select_history(self):
        item = self.comp_history.currentItem()
        if not item or not item.data(Qt.ItemDataRole.UserRole):
            return
        record = item.data(Qt.ItemDataRole.UserRole)
        self.comp_run_dir = record.get('run_dir', '')
        self.comp_results.clear()
        for path in record.get('outputs', []):
            if Path(path).is_file():
                self.comp_results.addItem(path)
        self.comp_load_preview(self.comp_run_dir)
        # 重开历史工程：核对源图后载入场景；缺失 / 变更时给出提示，不静默重绑。
        project_file = record.get('project_file', '')
        if project_file and Path(project_file).is_file():
            try:
                opened = sci_pic_services.composite_scene_open(self.root, project_file)
                self.comp_load_scene(opened['scene'])
                self.comp_status.setText('已重开历史工程，源图核对一致。')
            except Exception as exc:
                self.comp_scene = None
                self.comp_status.setText('历史工程无法重开：' + str(exc))

    def comp_load_scene(self, scene: dict) -> None:
        """把已渲染工程载入对象编辑层，刷新图层列表并清空撤销 / 重做栈。"""
        self.comp_scene = scene
        self.comp_selected_object = None
        self.comp_scene_dirty = False
        self.comp_undo_stack.clear()
        self.comp_redo_stack.clear()
        self.comp_refresh_objects()

    def comp_refresh_objects(self) -> None:
        self.comp_objects.clear()
        if not self.comp_scene:
            return
        for obj in sci_pic_services.composite_scene_list_objects(self.comp_scene):
            text = obj['text'] or obj['id']
            title = f"[{obj['type']}] {text}"
            row = QListWidgetItem(title)
            row.setData(Qt.ItemDataRole.UserRole, obj['id'])
            self.comp_objects.addItem(row)

    def comp_select_object(self) -> None:
        item = self.comp_objects.currentItem()
        if not item or not self.comp_scene:
            return
        object_id = item.data(Qt.ItemDataRole.UserRole)
        obj = next((o for o in self.comp_scene['objects'] if o['id'] == object_id), None)
        if obj is None:
            return
        self.comp_selected_object = object_id
        self.comp_obj_text.setText(obj.get('text', ''))
        self.comp_obj_visible.setChecked(obj.get('visible', True))
        self.comp_obj_locked.setChecked(obj.get('locked', False))

    def comp_preview_scene(self, message):
        try:
            engine = sci_pic_services.composite_engine(self.root)
            with TemporaryDirectory(prefix='scipic-preview-') as directory:
                engine.render_scene(self.comp_scene, Path(directory), dpi=80, formats=('png',),
                                    label_font_size_pt=self.comp_label_size.currentData() or 8)
                self.comp_load_preview(directory)
        except Exception as exc:
            self.comp_status.setText(f'{message}预览更新失败：{exc}')
            return
        self.comp_status.setText(message + '预览已更新，点击“生成组图”导出。')

    def comp_apply_object(self) -> None:
        if not self.comp_scene or not self.comp_selected_object:
            QMessageBox.information(self, '场景对象', '请先在图层列表选择一个对象。')
            return
        try:
            snapshot = sci_pic_services.composite_scene_update_object(
                self.comp_scene, self.comp_selected_object,
                text=self.comp_obj_text.text(),
                visible=self.comp_obj_visible.isChecked(),
                locked=self.comp_obj_locked.isChecked())
            self.comp_undo_stack.append(snapshot)
            self.comp_redo_stack.clear()
            self.comp_scene_dirty = True
            self.comp_refresh_objects()
            self.comp_preview_scene('对象已修改。')
        except (ValueError, KeyError) as exc:
            QMessageBox.warning(self, '场景对象', str(exc))

    def comp_undo_object(self) -> None:
        if not self.comp_scene or not self.comp_undo_stack:
            return
        snapshot = self.comp_undo_stack.pop()
        self.comp_restore_object(snapshot, self.comp_redo_stack, '已撤销一步。')

    def comp_redo_object(self) -> None:
        if not self.comp_scene or not self.comp_redo_stack:
            return
        snapshot = self.comp_redo_stack.pop()
        self.comp_restore_object(snapshot, self.comp_undo_stack, '已重做一步。')

    def comp_restore_object(self, snapshot, inverse_stack, message):
        current = next(obj for obj in self.comp_scene['objects'] if obj['id'] == snapshot['id'])
        inverse_stack.append(deepcopy(current))
        sci_pic_services.composite_scene_restore(self.comp_scene, snapshot)
        self.comp_scene_dirty = True
        self.comp_refresh_objects()
        self.comp_preview_scene(message)

    def _safe_text(self, widget) -> str:
        try:
            return widget.text().strip()
        except RuntimeError:
            return ''

    def state_values(self):
        values = {'template_id': self.template.currentData(), 'workbook': self._safe_text(self.workbook),
                  'output': self._safe_text(self.output), 'style': self.values(),
                  'recent_workbooks': [str(p) for p in (self.state.get('recent_workbooks') or [])],
                  'style_strict': self.strict.isChecked()}
        values['comp'] = {
            'data_dir': self._safe_text(self.comp_data),
            'workbook': self._safe_text(self.comp_workbook),
            'project': self._safe_text(self.comp_project),
            'layout': self.comp_layout.currentData(), 'fit': self.comp_fit.currentData(),
            'target': self.comp_target.currentData(),
            'label_position': self.comp_label_pos.currentData(),
            'label_style': self.comp_label_style.currentData(),
            'rows': self.comp_rows.currentData(), 'columns': self.comp_columns.currentData(),
            'gap_mm': self.comp_gap.currentData(), 'margin_mm': self.comp_margin.currentData(),
            'width_cm': self.comp_width.currentData(), 'label_size_pt': self.comp_label_size.currentData(),
            'dpi': self.comp_dpi.currentData(), 'history': self.comp_history_records,
            'header_font_size_pt': self.comp_header_font_size.currentData(),
            'matrix_workbook': self._safe_text(self.comp_workbook),
            'matrix_active': self.comp_source_index() == 1}
        return values

    def dirty(self):
        return False


class Window(QMainWindow):
    def __init__(self, root):
        super().__init__()
        self.root = root.resolve()
        self.setWindowTitle('Data Analysis · 实验数据工作台')
        available = QApplication.primaryScreen().availableGeometry()
        self.setMinimumSize(940, 560)
        # 常见 1366×768 在 125% 缩放下只有 1093×614 的逻辑空间，初始尺寸不能按 1050×680 硬顶。
        self.resize(min(1480, max(940, available.width() - 64)),
                    min(960, max(560, available.height() - 90)))
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(2)
        self.workers = {}
        self.state_path = self.root / 'out' / 'gui' / 'state.json'
        self.state = {}
        self.state_error = None
        try:
            if self.state_path.is_file():
                self.state = json.loads(self.state_path.read_text(encoding='utf-8'))
                if not isinstance(self.state, dict):
                    raise ValueError('界面状态必须是对象')
        except (OSError, ValueError) as exc:
            self.state_error = str(exc)
            self.state = {}
        central = QWidget()
        row = QHBoxLayout(central)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        sidebar = QFrame()
        sidebar.setObjectName('sidebar')
        sidebar.setFixedWidth(232)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(0, 26, 0, 18)
        brand = label('Data Analysis.', 'brand')
        brand.setContentsMargins(24, 0, 0, 2)
        side.addWidget(brand)
        small = label('EXPERIMENT WORKBENCH', 'muted')
        small.setContentsMargins(26, 0, 0, 18)
        side.addWidget(small)
        self.navigation = QListWidget()
        self.navigation.setObjectName('navigation')
        self.navigation.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.navigation.addItem('工作台概览')
        for project in PROJECTS:
            self.navigation.addItem(f'{project.key}    {project.title}')
        self.navigation.addItem('sci-pic    SCI-Pic 学术绘图')
        self.navigation.addItem('图片组图    SCI-Pic 组图')
        self.navigation.addItem('环境与设置')
        self.nav_targets = (['home'] + [project.key for project in PROJECTS]
                            + ['sci-pic', 'sci-pic-composite', 'environment'])
        side.addWidget(self.navigation, 1)
        footer = label('LOCAL WORKSPACE\n本地处理 · 原始数据只读', 'muted')
        footer.setContentsMargins(24, 0, 12, 0)
        side.addWidget(footer)
        row.addWidget(sidebar)
        self.stack = QStackedWidget()
        row.addWidget(self.stack, 1)
        self.setCentralWidget(central)
        self.stack.addWidget(self.make_home())
        projects_state = self.state.get('projects', {})
        if not isinstance(projects_state, dict):
            projects_state = {}
        self.pages = {}
        project_files = self.state.get('project_files', {})
        if not isinstance(project_files, dict):
            project_files = {}
        for project in PROJECTS:
            page_state = deepcopy(projects_state.get(project.key, {}))
            if not isinstance(page_state, dict):
                page_state = {}
            if isinstance(project_files.get(project.key), str):
                page_state['_project_file'] = project_files[project.key]
            page = ProjectPage(self, project, page_state)
            page.status_changed.connect(self.project_status)
            self.pages[project.key] = page
            self.stack.addWidget(page)
        scipic_state = self.state.get('sci-pic', {})
        self.scipic_page = SciPicPage(self, scipic_state if isinstance(scipic_state, dict) else {})
        self.pages['sci-pic'] = self.scipic_page
        self.stack.addWidget(self.scipic_page)
        self.stack.addWidget(self.make_environment())
        self.navigation.currentRowChanged.connect(self.navigate)
        self.home_page = self.stack.widget(0)
        self.env_page = self.stack.widget(self.stack.count() - 1)
        self.navigation.setCurrentRow(0)
        self.save_shortcut = QShortcut(QKeySequence.StandardKey.Save, self)
        self.save_shortcut.activated.connect(self.save_current_project)
        self.run_shortcut = QShortcut(QKeySequence('Ctrl+R'), self)
        self.run_shortcut.activated.connect(self.start_current_run)

    def start_current_run(self):
        """Ctrl+R：把焦点留在键盘上也能启动当前页面的分析。"""
        current = self.stack.currentWidget()
        if isinstance(current, ProjectPage):
            if current.run_button.isEnabled():
                current.run_button.click()
        elif isinstance(current, SciPicPage):
            if current.run_bar.run_button.isEnabled():
                current.run_bar.run_button.click()

    def save_current_project(self):
        current = self.stack.currentWidget()
        if isinstance(current, (ProjectPage, SciPicPage)):
            current.save_project()

    def submit(self, function, callback):
        work = Work(function)
        self.workers[work.token] = (work, callback)
        work.signals.done.connect(self.work_done, Qt.ConnectionType.QueuedConnection)
        self.pool.start(work)

    @Slot(str, object, object)
    def work_done(self, token, result, error):
        entry = self.workers.pop(token, None)
        if entry:
            try:
                entry[1](result, error)
            except Exception as exc:
                self.statusBar().showMessage('预览更新失败：' + str(exc), 15000)
                traceback.print_exc()

    def navigate(self, index):
        if index < 0 or index >= len(self.nav_targets):
            return
        target = self.nav_targets[index]
        if target == 'home':
            self.stack.setCurrentWidget(self.home_page)
            return
        if target == 'environment':
            self.stack.setCurrentWidget(self.env_page)
            return
        if target in ('sci-pic', 'sci-pic-composite'):
            self.stack.setCurrentWidget(self.scipic_page)
            self.scipic_page.focus_workflow('comp' if target == 'sci-pic-composite' else 'draw')
            self.scipic_page.refresh_results()
            return
        page = self.pages[target]
        self.stack.setCurrentWidget(page)
        page.refresh_inputs()
        page.refresh_results()

    def navigate_to_key(self, key):
        """Key-based navigation used by cross-module back-to-source links."""
        key = {'sci-pic-composite': 'sci-pic-composite'}.get(key, key)
        if key in self.nav_targets:
            self.navigation.setCurrentRow(self.nav_targets.index(key))
            if key == 'sci-pic':
                self.scipic_page.focus_workflow('draw')
            return
        for offset, project in enumerate(PROJECTS, 1):
            if project.key == key:
                self.navigation.setCurrentRow(offset)
                return

    def make_home(self):
        page = QScrollArea()
        page.setObjectName('pageBody')
        page.setWidgetResizable(True)
        page.setFrameShape(QFrame.Shape.NoFrame)
        widget = QWidget()
        widget.setObjectName('workspace')
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(42, 38, 42, 30)
        layout.addWidget(label('RESEARCH WORKSPACE   /   01', 'eyebrow'))
        layout.addSpacing(10)
        layout.addWidget(label('从原始数据，到可核对的结果。', 'title'))
        layout.addWidget(label('选择一个项目开始。输入、配置、分析与结果，在同一个工作台完成。', 'muted', True))
        layout.addSpacing(20)
        grid = QGridLayout()
        grid.setHorizontalSpacing(20)
        grid.setVerticalSpacing(20)
        for index, project in enumerate(PROJECTS, 1):
            card = QGroupBox()
            card.setObjectName('homeCard')
            card.setMinimumHeight(208)
            content = QVBoxLayout(card)
            content.setContentsMargins(23, 19, 23, 21)
            content.addWidget(label(f'{index:02}   /   {project.subtitle}', 'eyebrow'))
            content.addWidget(label(project.title, 'cardTitle'))
            content.addWidget(label(project.note, 'muted', True), 1)
            enter = QHBoxLayout()
            enter.addStretch()
            enter.addWidget(button('进入项目', lambda checked=False, n=index: self.navigation.setCurrentRow(n)))
            content.addLayout(enter)
            grid.addWidget(card, (index-1)//2, (index-1)%2)
        # 卡片最小高度不会被网格自动带进行高，显式给每行定高，避免圆角边框互相压住。
        for row in range((len(PROJECTS) + 1) // 2):
            grid.setRowMinimumHeight(row, 208)
        card = QGroupBox()
        card.setObjectName('homeCard')
        card.setMinimumHeight(208)
        content = QVBoxLayout(card)
        content.setContentsMargins(23, 19, 23, 21)
        content.addWidget(label('05   /   SCI-PIC  /  STYLE-AWARE FIGURES', 'eyebrow'))
        content.addWidget(label('SCI-Pic 学术绘图', 'cardTitle'))
        content.addWidget(label('模板工作副本与可选样式；图片组图从同一页的组图工作流进入，共用保存、运行、日志与结果。', 'muted', True), 1)
        enter = QHBoxLayout()
        enter.addStretch()
        enter.addWidget(button('学术绘图', lambda checked=False, n=len(PROJECTS)+1: self.navigation.setCurrentRow(n)))
        enter.addWidget(button('图片组图', lambda checked=False, n=len(PROJECTS)+2: self.navigation.setCurrentRow(n)))
        content.addLayout(enter)
        grid.addWidget(card, len(PROJECTS)//2, len(PROJECTS)%2)
        layout.addLayout(grid)
        layout.addStretch()
        layout.addWidget(label('开始之前', 'eyebrow'))
        layout.addWidget(label('配置直接在窗口中编辑并保存。每次 GUI 分析使用独立目录，保留输入摘要、配置快照与运行日志。\n原始数据只读；计算结果用于报告或报销前仍需核对。', 'note', True))
        page.setWidget(widget)
        return page

    def make_environment(self):
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(28, 24, 28, 20)
        layout.addWidget(label('WORKSPACE SETTINGS', 'eyebrow'))
        layout.addWidget(label('环境与设置', 'title'))
        layout.addWidget(label('本地运行，无需启动服务或登录账户。基础检查不会运行分析，也不会清理结果。', 'note', True))
        group = QGroupBox('当前工作区')
        form = QFormLayout(group)
        for title, text in [('项目目录', str(self.root)), ('共享解释器', str(self.root / 'python' / 'python.exe')),
                            ('界面状态', str(self.state_path)), ('结果策略', 'GUI 每次独立运行目录及配置快照；原 BAT 默认行为保留')]:
            value = label(text, 'muted', True)
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            form.addRow(title, value)
        layout.addWidget(group)
        actions = QHBoxLayout()
        self.check_button = button('运行环境检查', self.check_environment, True)
        actions.addWidget(self.check_button)
        actions.addWidget(button('打开日志目录', lambda: open_path(self.root / 'out' / 'gui' / 'logs')))
        actions.addWidget(button('项目说明', lambda: open_path(self.root / 'README.md')))
        actions.addStretch()
        layout.addLayout(actions)
        layout.addWidget(label('检查输出', 'eyebrow'))
        self.check_log = QPlainTextEdit()
        self.check_log.setReadOnly(True)
        self.check_log.setMaximumHeight(220)
        self.check_log.setPlaceholderText('点击“运行环境检查”，核对便携解释器、依赖、源码语法与启动器格式。')
        layout.addWidget(self.check_log)
        layout.addStretch()
        self.check_task = None
        return widget

    def check_environment(self):
        if self.check_task and not self.check_task.completed:
            return
        self.check_button.setEnabled(False)
        self.check_log.clear()
        command = Command(self.root / 'check_projects.py', (), self.root, (), '')
        if self.check_task:
            self.check_task.deleteLater()
        self.check_task = ProcessTask(self.root, command, self)
        def output(text):
            cursor = self.check_log.textCursor()
            cursor.movePosition(cursor.MoveOperation.End)
            cursor.insertText(text)
            self.check_log.setTextCursor(cursor)
        self.check_task.output.connect(output)
        self.check_task.finished.connect(lambda code, message: self.check_button.setEnabled(True))
        self.check_task.start()

    def project_status(self, key, status):
        for index, project in enumerate(PROJECTS, 1):
            if project.key == key:
                self.navigation.item(index).setText(f'{key}  {project.title}\n{status}')

    def check_conflicts(self, key, command):
        for other, page in self.pages.items():
            if other == key or not getattr(page, 'task', None) or page.task.completed:
                continue
            for new in command.results:
                for old in page.task.command.results:
                    if new == old or new.is_relative_to(old) or old.is_relative_to(new):
                        raise ValueError(f'结果位置与正在运行的{other}任务重叠，请等待该任务完成或选择独立目录。')

    def save_state(self):
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            if self.state_error and self.state_path.exists():
                # 损坏的旧状态不覆盖，保存到新文件供下次人工检查。
                destination = self.state_path.with_name('state_recovered.json')
            else:
                destination = self.state_path
            temporary = destination.with_suffix('.' + uuid.uuid4().hex[:8] + '.tmp')
            state = {'version': 3,
                'projects': {key: page.values() for key, page in self.pages.items() if key != 'sci-pic'},
                'sci-pic': self.scipic_page.state_values(),
                'project_files': {key: str((page.editor.document if page.editor else page.document).path) for key, page in self.pages.items()
                                  if key != 'sci-pic' and (page.editor.document if page.editor else page.document).path}}
            temporary.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding='utf-8')
            temporary.replace(destination)
        except OSError as exc:
            self.statusBar().showMessage('界面设置未保存：' + str(exc), 15000)

    def closeEvent(self, event):
        running = [key for key, page in self.pages.items() if getattr(page, 'preparing', False)
                   or getattr(page, 'recording', False) or (getattr(page, 'task', None) and not page.task.completed)]
        if self.check_task and not self.check_task.completed:
            running.append('环境检查')
        if running:
            QMessageBox.information(self, '任务正在运行', '请等待以下任务完成后关闭窗口：\n' + '、'.join(running) + '\n可继续切换项目查看状态。')
            event.ignore()
            return
        if self.workers:
            self.statusBar().showMessage('正在结束只读预览，请稍候…')
            event.ignore()
            QTimer.singleShot(200, self.close)
            return
        dirty = [page for page in self.pages.values() if getattr(page, 'dirty', lambda: False)()]
        if dirty:
            names = '、'.join(getattr(getattr(page, 'project', None), 'key', 'SCI-Pic') for page in dirty)
            answer = QMessageBox.question(self, '保存项目修改', '以下项目有未保存修改：' + names + '\n是否保存后关闭？',
                QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Save)
            if answer == QMessageBox.StandardButton.Cancel or (answer == QMessageBox.StandardButton.Save and not all(p.save_project() for p in dirty)):
                event.ignore()
                return
        if not self.scipic_page.comp_flush_matrix_autosave():
            message = self.scipic_page.comp_matrix_status.text()
            answer = QMessageBox.question(self, '矩阵自动保存失败', message + '\n是否放弃本次矩阵修改并关闭？',
                                          QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                                          QMessageBox.StandardButton.Cancel)
            if answer != QMessageBox.StandardButton.Discard:
                event.ignore()
                return
        self.save_state()
        event.accept()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', help='只检查GUI依赖，不显示窗口')
    args = parser.parse_args()
    if args.check:
        import PySide6
        print(f'GUI依赖正常：PySide6 {PySide6.__version__}\n解释器：{sys.executable}')
        return 0
    if sys.platform == 'win32':
        # 使用稳定任务栏标识与统一图标，不更改注册表或系统关联。
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('DataAnalysis.Workbench')
    application = QApplication(sys.argv[:1])
    setup_appearance(application)
    root = HERE.parent
    # 界面状态只有一份；同一工作区只允许一个GUI，避免重复写入同一结果。
    from PySide6.QtCore import QLockFile
    from PySide6.QtNetwork import QLocalServer, QLocalSocket
    import hashlib
    state_dir = root / 'out' / 'gui'
    state_dir.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(state_dir / 'workspace.lock'))
    lock.setStaleLockTime(0)
    name = 'DataAnalysis-' + hashlib.sha256(str(root.resolve()).casefold().encode('utf-8')).hexdigest()[:24]
    if not lock.tryLock(0):
        client = QLocalSocket()
        client.connectToServer(name)
        if client.waitForConnected(500):
            client.write(b'activate')
            client.waitForBytesWritten(500)
            client.disconnectFromServer()
            return 0
        QMessageBox.information(None, '工作台已打开', '该工作区的GUI已在运行，请切换到已打开的窗口。')
        return 0
    window = Window(root)
    server = QLocalServer(application)
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    def activate_existing():
        while server.hasPendingConnections():
            connection = server.nextPendingConnection()
            if window.isMinimized():
                window.showNormal()
            window.show()
            window.raise_()
            window.activateWindow()
            connection.disconnectFromServer()
            connection.deleteLater()
    server.newConnection.connect(activate_existing)
    if not server.listen(name):
        window.statusBar().showMessage('窗口已启动；重复启动时请手动切回此窗口。', 15000)
    window.show()
    result = application.exec()
    server.close()
    lock.unlock()
    return result


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception:
        error = traceback.format_exc()
        directory = HERE.parent / 'out' / 'gui'
        try:
            directory.mkdir(parents=True, exist_ok=True)
            (directory / 'startup_error.log').write_text(error, encoding='utf-8')
        except OSError:
            pass
        application = QApplication.instance() or QApplication([])
        QMessageBox.critical(None, '工作台启动失败', '启动失败，请检查 out/gui/startup_error.log。\n' + error[-1800:])
        raise SystemExit(1)

