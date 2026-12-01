# -*- coding: utf-8 -*-
"""SCI-Pic 页内工作簿编辑、保存、运行前同步与等比预览回归。"""
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
import json
import os
import shutil
import sys
import tempfile
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
GUI = Path(__file__).resolve().parents[1]
ROOT = GUI.parent
sys.path.insert(0, str(GUI))

import openpyxl
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication, QMessageBox, QTableWidgetItem

import app
import scipic_config
import sci_pic as sci_pic_services


class SciPicGuiEditorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='scipic-editor-', dir=GUI)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        source = ROOT / 'sci-pic'
        (self.root / 'sci-pic').mkdir()
        for name in ('templates', 'previews'):
            shutil.copytree(source / name, self.root / 'sci-pic' / name)
        for name in ('templates.json', 'style_integration.py', 'plot_sci_pic.py'):
            shutil.copy2(source / name, self.root / 'sci-pic' / name)
        shutil.copytree(ROOT / 'plot_style', self.root / 'plot_style')
        self.window = app.Window(self.root)
        self.addCleanup(self.window.pool.waitForDone, 10000)
        self.addCleanup(self.window.deleteLater)
        self.page = self.window.scipic_page
        self.warnings = []
        self.warning_patch = mock.patch.object(
            QMessageBox, 'warning', side_effect=lambda _parent, title, text: self.warnings.append((title, text)))
        self.warning_patch.start()
        self.addCleanup(self.warning_patch.stop)

    def make_copy(self):
        with mock.patch.object(app, 'open_path') as opened:
            self.page.create_copy()
        opened.assert_not_called()
        self.assertEqual(self.warnings, [])
        self.assertIsNotNone(self.page.plot_document)
        return Path(self.page.workbook.text())

    def test_create_copy_imports_data_settings_without_external_open(self):
        path = self.make_copy()
        self.assertTrue(path.is_file())
        self.assertGreater(self.page.data_table.rowCount(), 0)
        self.assertGreater(self.page.settings_table.rowCount(), 0)
        self.assertEqual(self.page.settings_table.horizontalHeaderItem(0).text(), '中文参数')
        self.assertFalse(self.page.document_dirty)
        self.assertTrue(self.page.save_workbook_button.isEnabled())

    def test_edit_save_reread_and_sync_style(self):
        path = self.make_copy()
        self.page.data_table.item(0, 0).setText('新类别')
        self.page.data_table.item(0, 1).setText('123.5')
        self.page.settings_table.item(0, 1).setText('页内标题')
        self.page.style_table.item(0, 1).setText('paper')
        self.assertTrue(self.page.document_dirty)
        self.assertTrue(self.page.save_workbook())
        self.assertFalse(self.page.document_dirty)
        saved = scipic_config.read_plot_document(path)
        self.assertEqual(saved['points'][0]['category'], '新类别')
        self.assertEqual(saved['points'][0]['value'], '123.5')
        self.assertEqual(next(iter(saved['settings'].values())), '页内标题')
        book = openpyxl.load_workbook(path, read_only=True)
        self.addCleanup(book.close)
        global_values = {row[0]: row[1] for row in book['全局设置'].iter_rows(values_only=True)}
        self.assertEqual(global_values['style_preset'], 'paper')

    def test_run_saves_pending_edits_before_prepare(self):
        path = self.make_copy()
        self.page.data_table.item(0, 0).setText('运行前保存')
        captured = {}
        prepared = SimpleNamespace(record={}, command=object())
        def prepare(_root, _entry, source, *_args, **_kwargs):
            captured['document'] = scipic_config.read_plot_document(source)
            return prepared
        self.page.window.submit = lambda function, callback: callback(function(), None)
        with mock.patch.object(app.sci_pic_services, 'prepare_plot', side_effect=prepare), \
                mock.patch.object(app, 'save_record'), mock.patch.object(self.page, 'launch') as launch:
            self.page.run()
        self.assertEqual(captured['document']['points'][0]['category'], '运行前保存')
        self.assertFalse(self.page.document_dirty)
        launch.assert_called_once_with(prepared.command)
        self.assertEqual(scipic_config.read_plot_document(path)['points'][0]['category'], '运行前保存')

    def test_template_and_result_previews_keep_aspect_on_resize(self):
        path = self.make_copy()
        self.page.resize(1100, 800)
        self.page.show()
        source = self.page.preview_image.original.size()
        self.page.preview_image.resize(400, 220)
        shown = self.page.preview_image.pixmap().size()
        self.assertAlmostEqual(shown.width() / shown.height(), source.width() / source.height(), delta=0.02)
        result = self.root / 'wide.png'
        QImage(400, 200, QImage.Format.Format_RGB32).save(str(result))
        self.page.current_record = {'files': [str(result)]}
        self.page.refresh_results()
        self.page.result_preview.resize(200, 300)
        self.page.tabs.setCurrentIndex(2)
        result_size = self.page.result_preview.pixmap().size()
        self.assertAlmostEqual(result_size.width() / result_size.height(), 2.0, delta=0.02)
        self.assertLessEqual(result_size.width(), self.page.result_preview.width())
        self.assertLessEqual(result_size.height(), self.page.result_preview.height())
        self.assertTrue(path.is_file())

    def test_missing_or_invalid_workbook_reports_chinese_error(self):
        self.page.workbook.setText(str(self.root / 'missing.xlsx'))
        self.page.open_workbook()
        self.assertIn('找不到工作簿', self.warnings[-1][1])
        self.assertFalse(self.page.save_workbook())
        self.assertIn('找不到工作簿', self.warnings[-1][1])

    def test_matrix_new_editor_never_opens_external_excel(self):
        with mock.patch.object(app, 'open_path') as opened:
            self.page.comp_new_matrix_editor()
        opened.assert_not_called()
        self.assertEqual(self.page.comp_workbook.text(), '')
        self.assertEqual(self.page.comp_source_tabs.currentIndex(), 1)
        self.assertEqual(self.page.comp_panel_table.rowCount(), 0)
        self.assertEqual(self.page.comp_row_table.rowCount(), 2)
        self.assertEqual(self.page.comp_column_table.rowCount(), 2)
        self.assertFalse(self.page.comp_matrix_dirty)
        settings = dict(self.page._comp_collect_matrix_document()['settings'])
        self.assertEqual(settings['fit'], 'fit')
        self.assertEqual(settings['label_order'], 'row-major')

    def test_matrix_edit_save_round_trip_without_external_excel(self):
        source = self.root / 'panel.png'
        QImage(240, 120, QImage.Format.Format_RGB32).save(str(source))
        with mock.patch.object(app, 'open_path') as opened:
            self.page.comp_new_matrix_editor()
            self.page.comp_panel_table.insertRow(0)
            for col, value in enumerate(['是', str(source), '行1', '列1', '1', '1', '', '', 'fit', '第一面板', '备注']):
                self.page.comp_panel_table.setItem(0, col, QTableWidgetItem(value))
            self.page.comp_row_table.item(0, 1).setText('处理前')
            self.page.comp_column_table.item(0, 1).setText('对照组')
            self.assertTrue(self.page.comp_matrix_dirty)
            target = self.root / 'sci-pic' / 'out' / 'workbooks' / 'gui_matrix.xlsx'
            self.page.comp_workbook.setText(str(target))
            self.assertTrue(self.page.comp_save_matrix_document())
        opened.assert_not_called()
        self.assertTrue(target.is_file())
        self.assertFalse(self.page.comp_matrix_dirty)
        self.assertIn('已保存：gui_matrix.xlsx', self.page.comp_matrix_status.text())
        document = scipic_config.read_matrix_document(target)
        self.assertEqual(document['panels'][0]['面板标题'], '第一面板')
        self.assertEqual(document['rows'][0]['显示标题'], '处理前')
        self.assertEqual(document['columns'][0]['显示标题'], '对照组')
        self.assertEqual(document['settings']['label_position'], self.page.comp_label_pos.currentData())
        self.assertEqual(document['settings']['label_style'], self.page.comp_label_style.currentData())
        book = openpyxl.load_workbook(target, read_only=True)
        self.addCleanup(book.close)
        self.assertEqual({row[0] for row in book['设置'].iter_rows(min_row=5, values_only=True)
                          if row and row[0]}, set(document['settings']))

    def test_matrix_control_change_syncs_settings_and_marks_dirty(self):
        self.page.comp_new_matrix_editor()
        self.assertFalse(self.page.comp_matrix_dirty)
        index = self.page.comp_fit.findData('fill')
        self.assertGreaterEqual(index, 0)
        self.page.comp_fit.setCurrentIndex(index)
        self.assertTrue(self.page.comp_matrix_dirty)
        self.assertEqual(self.page._comp_collect_matrix_document()['settings']['fit'], 'fill')
        settings_rows = self.page._comp_table_rows(self.page.comp_settings_table)
        self.assertEqual({row['参数']: row['填写值'] for row in settings_rows}['fit'], 'fill')

    def test_loading_saved_matrix_restores_right_side_controls(self):
        source = self.root / 'restore.png'
        QImage(300, 160, QImage.Format.Format_RGB32).save(str(source))
        target = self.root / 'sci-pic' / 'out' / 'workbooks' / 'restore.xlsx'
        document = scipic_config.matrix_document(
            [{'行组': '行1', '显示标题': '行一', '顺序': 1}],
            [{'列组': '列1', '显示标题': '列一', '顺序': 1}],
            [{'启用': '是', '图片路径': str(source), '行组': '行1', '列组': '列1',
              '行顺序': 1, '列顺序': 1, '编号': '', '适配方式': 'fill',
              '面板标题': '', '备注': ''}],
            settings={'label_position': 'outside-top', 'label_style': 'A',
                      'label_order': 'column-major', 'fit': 'fill',
                      'gap_mm': 4, 'margin_mm': 5, 'width_cm': 21,
                      'dpi': 300, 'label_size_pt': 12},
            workbook=str(target))
        sci_pic_services.save_composite_document(self.root, document, str(target))
        self.page.comp_workbook.setText(str(target))
        self.page.comp_source_tabs.setCurrentIndex(1)
        self.page.comp_layout.setCurrentIndex(max(0, self.page.comp_layout.findData('matrix')))
        before = self.page.comp_label_pos.currentData()
        self.page.comp_load_matrix_document()
        self.assertNotEqual(before, 'outside-top')
        self.assertEqual(self.page.comp_label_pos.currentData(), 'outside-top')
        self.assertEqual(self.page.comp_label_style.currentData(), 'A')
        self.assertEqual(self.page.comp_fit.currentData(), 'fill')
        self.assertAlmostEqual(float(self.page.comp_gap.currentData()), 4.0)
        self.assertAlmostEqual(float(self.page.comp_margin.currentData()), 5.0)
        self.assertAlmostEqual(float(self.page.comp_width.currentData()), 21.0)
        self.assertEqual(int(self.page.comp_dpi.currentData()), 300)
        self.assertAlmostEqual(float(self.page.comp_label_size.currentData()), 12.0)
        self.assertFalse(self.page.comp_matrix_dirty)
        settings = self.page._comp_collect_matrix_document()['settings']
        self.assertEqual(settings['label_position'], 'outside-top')
        self.assertEqual(settings['label_order'], 'column-major')
        request = self.page.comp_build_request()
        self.assertEqual(request.label_position, 'outside-top')
        self.assertEqual(request.label_style, 'A')
        self.assertEqual(request.fit, 'fill')

    def test_saved_matrix_geometry_has_no_overlap_or_overflow(self):
        engine = sci_pic_services.composite_engine(ROOT)
        sources = []
        for index in range(4):
            source = self.root / f'panel{index}.png'
            QImage(320 + index * 20, 180, QImage.Format.Format_RGB32).save(str(source))
            sources.append(source)
        with mock.patch.object(app.QFileDialog, 'getOpenFileNames',
                               return_value=([str(path) for path in sources], '')):
            self.page.comp_new_matrix_editor()
            self.page.comp_matrix_add_images()
        target = self.root / 'sci-pic' / 'out' / 'workbooks' / 'geometry.xlsx'
        self.page.comp_workbook.setText(str(target))
        self.assertTrue(self.page.comp_save_matrix_document())
        panels, matrix, axes, summary = engine.load_matrix_workbook(target)
        self.assertEqual(len(panels), 4)
        self.assertEqual([row['key'] for row in matrix.rows], ['行1', '行2'])
        self.assertEqual([column['key'] for column in matrix.columns], ['列1', '列2'])
        self.assertEqual(summary['settings']['fit'], 'fit')
        layout = engine.build_matrix_layout(
            panels, fit='fit', gap_mm=2.0, margin_mm=3.0, label_position='bottom',
            label_size_pt=8.0, label_style='(a)', width_cm=18.0, matrix=matrix, axes=axes, title='几何回归')
        self.assertEqual(engine.validate_scene_geometry(layout.boxes, layout.canvas_w_cm, layout.canvas_h_cm), [])


    def test_apply_layout_parameters_preserves_current_panels_and_source_file(self):
        engine = sci_pic_services.composite_engine(self.root)
        self.page.comp_new_matrix_editor()
        panel = self.root / 'current.png'
        self.page.comp_matrix_append_panels([{'图片路径': str(panel), '面板标题': '当前面板'}])
        self.assertTrue(self.page.comp_flush_matrix_autosave())
        current = Path(self.page.comp_workbook.text())
        before = self.page._comp_table_rows(self.page.comp_panel_table)
        preset = self.root / 'preset.json'
        engine.write_matrix_config(preset, {
            'panels': [{'图片路径': str(self.root / 'different.png')}],
            'rows': [{'行组': '行1', '显示标题': '低能量', '行高_cm': 3}],
            'columns': [],
            'axes': self.page.comp_default_axes(),
            'settings': {'gap_mm': 1.25, 'header_font_size_pt': 14},
        })
        original = preset.read_bytes()
        with mock.patch.object(app.QFileDialog, 'getOpenFileName', return_value=(str(preset), '')):
            button = next(b for b in self.page.findChildren(app.QPushButton) if b.text() == '仅应用排版参数')
            button.click()
        self.assertEqual(self.page._comp_table_rows(self.page.comp_panel_table), before)
        self.assertEqual(self.page.comp_row_table.item(0, 1).text(), '低能量')
        self.assertEqual(self.page.comp_gap.currentData(), 1.25)
        self.assertTrue(self.page.comp_flush_matrix_autosave())
        self.assertEqual(Path(self.page.comp_workbook.text()), current)
        self.assertEqual(engine.read_matrix_config(current)['panels'], before)
        self.assertEqual(preset.read_bytes(), original)

    def test_custom_numeric_presets_survive_autosave_and_reload(self):
        self.page.comp_new_matrix_editor()
        for field, text, expected in (('gap', '1.25', 1.25), ('margin', '0.75 mm', 0.75),
                                      ('width', '18.8', 18.8), ('label_size', '9.5', 9.5),
                                      ('dpi', '450', 450), ('gap', '1.5', 1.5)):
            control = getattr(self.page, f'comp_{field}')
            control.lineEdit().setText(text)
            control.lineEdit().editingFinished.emit()
            self.assertEqual(control.currentData(), expected)
        with mock.patch.object(app.QToolTip, 'showText') as hint:
            self.page.comp_dpi.setEditText('1201')
            self.page.comp_dpi.commit_text()
            hint.assert_called_once()
        self.assertEqual(self.page.comp_dpi.currentData(), 450)
        self.page.comp_matrix_save_timer.timeout.emit()
        config = self.page.comp_workbook.text()
        self.page.comp_gap.setCurrentIndex(self.page.comp_gap.findData(2.0))
        self.assertEqual(self.page.comp_gap.currentData(), 2.0)
        restored = app.Window(self.root)
        self.addCleanup(restored.pool.waitForDone, 10000)
        self.addCleanup(restored.deleteLater)
        self.assertTrue(restored.scipic_page.comp_load_matrix_document(config))
        self.assertEqual(restored.scipic_page.comp_gap.currentData(), 1.5)
        self.assertEqual(restored.scipic_page.comp_dpi.currentData(), 450)
        self.assertEqual(restored.scipic_page.comp_width.currentData(), 18.8)

    def test_clear_panels_confirms_and_preserves_saved_layout(self):
        self.page.comp_new_matrix_editor()
        image = self.root / 'panel.png'
        self.assertTrue(QImage(40, 40, QImage.Format.Format_RGB32).save(str(image)))
        self.page.comp_matrix_append_panels([{'图片路径': str(image)}])
        self.assertTrue(self.page.comp_flush_matrix_autosave())
        config = Path(self.page.comp_workbook.text())
        before = json.loads(config.read_text(encoding='utf-8'))
        clear = self.page.comp_clear_panels_button
        self.assertTrue(clear.isEnabled())
        with mock.patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Cancel):
            clear.click()
        self.assertEqual(self.page.comp_panel_table.rowCount(), 1)
        self.assertFalse(self.page.comp_matrix_dirty)
        with mock.patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes):
            clear.click()
        self.assertEqual(self.page.comp_panel_table.rowCount(), 0)
        self.assertFalse(clear.isEnabled())
        self.assertTrue(self.page.comp_matrix_save_timer.isActive())
        self.assertTrue(self.page.comp_flush_matrix_autosave())
        self.assertEqual(json.loads(config.read_text(encoding='utf-8')), dict(before, panels=[]))
        self.assertTrue(image.is_file())

    def test_matrix_autosaves_cell_edits_and_restores_active_config(self):
        self.page.comp_new_matrix_editor()
        self.page.comp_row_table.item(0, 1).setText('E11')
        self.assertTrue(self.page.comp_matrix_save_timer.isActive())
        with mock.patch.object(app.QFileDialog, 'getSaveFileName') as dialog:
            self.page.comp_matrix_save_timer.timeout.emit()
            dialog.assert_not_called()
        config = Path(self.page.comp_workbook.text())
        self.assertEqual(config.suffix, '.json')
        self.assertFalse(self.page.comp_matrix_dirty)
        self.assertIn('已自动保存', self.page.comp_matrix_status.text())
        self.assertEqual(json.loads(config.read_text(encoding='utf-8'))['rows'][0]['显示标题'], 'E11')

        self.page.comp_row_table.item(0, 1).setText('E12')
        self.assertTrue(self.page.comp_flush_matrix_autosave())
        self.assertEqual(Path(self.page.comp_workbook.text()), config)
        self.window.save_state()
        restored = app.Window(self.root)
        self.addCleanup(restored.pool.waitForDone, 10000)
        self.addCleanup(restored.deleteLater)
        self.assertEqual(restored.scipic_page.comp_source_tabs.currentIndex(), 1)
        self.assertEqual(restored.scipic_page.comp_row_table.item(0, 1).text(), 'E12')

    def test_stale_workbook_state_does_not_become_default_source(self):
        source = self.root / 'sci-pic' / 'data'
        source.mkdir(parents=True, exist_ok=True)
        QImage(320, 180, QImage.Format.Format_RGB32).save(str(source / 'real.png'))
        stale = self.root / 'sci-pic' / 'out' / 'composite' / 'matrix_auto.xlsx'
        self.window.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.window.state_path.write_text(json.dumps({'sci-pic': {'comp': {
            'data_dir': str(source), 'workbook': str(stale), 'project': '',
            'fit': 'fit', 'layout': 'matrix', 'label_position': 'bottom'}}}), encoding='utf-8')
        restored = app.Window(self.root)
        self.addCleanup(restored.pool.waitForDone, 10000)
        self.addCleanup(restored.deleteLater)
        page = restored.scipic_page
        self.assertEqual(page.comp_workbook.text(), str(stale))
        self.assertEqual(page.comp_source_tabs.currentIndex(), 0)
        request = page.comp_build_request()
        self.assertEqual(request.data_dir, str(source))
        self.assertEqual(request.workbook, '')
        self.assertEqual(request.project, '')
        document = sci_pic_services.read_composite_document(self.root, request)
        self.assertEqual(Path(document['panels'][0]['图片路径']).name, 'real.png')

    def test_directory_load_uses_real_images_and_default_axes(self):
        source = self.root / 'sci-pic' / 'data'
        source.mkdir(parents=True, exist_ok=True)
        QImage(320, 180, QImage.Format.Format_RGB32).save(str(source / '1-1.png'))
        self.page.comp_data.setText(str(source))
        self.page.comp_source_tabs.setCurrentIndex(0)
        request = self.page.comp_build_request()
        self.assertEqual(request.workbook, '')
        document = sci_pic_services.read_composite_document(self.root, request)
        self.assertEqual(len(document['panels']), 1)
        self.assertEqual(Path(document['panels'][0]['图片路径']).name, '1-1.png')
        self.assertEqual([row['颜色模式'] for row in document['axes']], ['gradient', 'gradient'])

    def test_saved_axes_restore_and_drive_rendered_geometry(self):
        source = self.root / 'axis.png'
        QImage(320, 180, QImage.Format.Format_RGB32).save(str(source))
        self.page.comp_new_matrix_editor()
        self.page.comp_panel_table.insertRow(0)
        for col, value in enumerate(['是', str(source), '行1', '列1', '1', '1', '', '', 'fit', '', '']):
            self.page.comp_panel_table.setItem(0, col, QTableWidgetItem(value))
        self.page.comp_axis_table.item(0, 3).setText('速度变化')
        target = self.root / 'sci-pic' / 'out' / 'workbooks' / 'axes.xlsx'
        self.page.comp_workbook.setText(str(target))
        self.assertTrue(self.page.comp_save_matrix_document())
        panels, matrix, axes, _summary = sci_pic_services.composite_engine(ROOT).load_matrix_workbook(target)
        self.assertEqual([axis.title for axis in axes], ['速度变化', ''])
        self.assertTrue(all(axis.color_mode == 'gradient' for axis in axes))
        layout = sci_pic_services.composite_engine(ROOT).build_matrix_layout(
            panels, fit='fit', gap_mm=2.0, margin_mm=3.0, label_position='bottom',
            label_size_pt=8.0, label_style='(a)', width_cm=18.0, matrix=matrix, axes=axes)
        scene = sci_pic_services.composite_engine(ROOT).build_scene(
            panels, layout, title='', label_style='(a)', label_color='#111111',
            label_font_size_pt=8.0, background='#FFFFFF')
        arrows = [obj for obj in scene['objects'] if obj['type'] == 'arrow']
        self.assertEqual(len(arrows), 2)
        self.assertEqual(arrows[0]['text'], '速度变化')
        self.assertEqual(sci_pic_services.composite_engine(ROOT).validate_scene_objects(scene), [])

    def test_path_only_import_and_batch_reflow_fill_grid(self):
        manifest = self.root / 'panels.csv'
        image = QImage(160, 100, QImage.Format.Format_RGB32)
        image.fill(0xff333333)
        names = [f'panel-{index}.png' for index in range(12)]
        for name in names:
            self.assertTrue(image.save(str(self.root / name)))
        manifest.write_text('图片路径\n' + '\n'.join(names), encoding='utf-8')
        self.page.comp_new_matrix_editor()
        self.page.comp_row_table.item(0, 1).setText('低能量')
        self.page.comp_rows.setCurrentIndex(self.page.comp_rows.findData(3))
        self.page.comp_columns.setCurrentIndex(self.page.comp_columns.findData(4))
        with mock.patch.object(app.QFileDialog, 'getOpenFileName', return_value=(str(manifest), '')):
            self.page.comp_matrix_import_data()
        document = self.page._comp_collect_matrix_document()
        self.assertEqual([(p['行组'], p['列组']) for p in document['panels']],
                         [(f'行{r}', f'列{c}') for r in range(1, 4) for c in range(1, 5)])
        self.assertEqual(document['rows'][0]['显示标题'], '低能量')
        self.page.comp_rows.setCurrentIndex(self.page.comp_rows.findData(4))
        self.page.comp_columns.setCurrentIndex(self.page.comp_columns.findData(3))
        self.page.comp_matrix_reflow()
        document = self.page._comp_collect_matrix_document()
        self.assertEqual([(p['行组'], p['列组']) for p in document['panels']],
                         [(f'行{r}', f'列{c}') for r in range(1, 5) for c in range(1, 4)])
        self.assertEqual(document['rows'][0]['显示标题'], '低能量')
        request = self.page.comp_build_request()
        _, matrix, _, _ = sci_pic_services.composite_engine(self.root).load_matrix_source(Path(request.workbook))
        self.assertEqual(matrix.rows[0]['显示标题'], '低能量')

    def test_import_then_generate_uses_matrix_dimensions_titles_and_reference_axes(self):
        manifest = self.root / 'panels.data'
        lines = ['图片路径\t行组\t列组']
        for row in (1, 2):
            for col in (1, 2):
                name = f'{row}-{col}.png'
                image = QImage(320, 180, QImage.Format.Format_RGB32)
                image.fill(0xff32383a)
                self.assertTrue(image.save(str(self.root / name)))
                lines.append(f'{name}\tR{row}\tC{col}')
        manifest.write_text('\n'.join(lines), encoding='utf-8-sig')
        with mock.patch.object(app.QFileDialog, 'getOpenFileName', return_value=(str(manifest), '')):
            self.page.comp_matrix_import_data()
        self.assertEqual(self.page.comp_panel_table.rowCount(), 4)
        self.page.comp_row_table.item(0, 1).setText('1.42 J/cm²')
        self.page.comp_row_table.item(0, 3).setText('3.25')
        self.page.comp_column_table.item(0, 1).setText('1000 mm/s')
        self.page.comp_header_font_size.setEditText('19.5')
        self.page.comp_header_font_size.lineEdit().editingFinished.emit()
        self.page.comp_column_table.item(0, 3).setText('4.25')
        self.page.comp_apply_reference_axes()
        self.assertEqual(self.page.comp_matrix_tabs.currentWidget(), self.page.comp_axis_table)
        self.page.comp_layout.setCurrentIndex(self.page.comp_layout.findData('matrix'))
        request = self.page.comp_build_request()
        config = Path(request.workbook)
        self.assertEqual(config.suffix, '.json')
        saved = json.loads(config.read_text(encoding='utf-8'))
        self.assertEqual(saved['kind'], 'scipic-matrix')
        engine = sci_pic_services.composite_engine(self.root)
        portable = self.root / 'portable.json'
        engine.write_matrix_config(portable, saved, source_path=config)
        self.assertEqual(json.loads(portable.read_text(encoding='utf-8'))['panels'][0]['图片路径'], '1-1.png')
        with mock.patch.object(app.QFileDialog, 'getOpenFileName', return_value=(str(portable), '')):
            self.page.comp_choose_workbook()
        request = self.page.comp_build_request()
        self.assertEqual(request.workbook, str(portable))
        self.assertEqual(self.page.comp_column_table.item(0, 3).text(), '4.25')
        result = sci_pic_services.run_composite_request(self.root, request)
        self.assertEqual(result.status, 'completed', result.message)
        engine = sci_pic_services.composite_engine(self.root)
        scene = engine.load_project(Path(result.project_file))
        boxes = engine._layout_from_dict(scene['layout']).boxes
        self.assertAlmostEqual(boxes[0].box_w, 4.25)
        self.assertAlmostEqual(boxes[2].box_y - boxes[0].box_y,
                               boxes[0].box_h + request.gap_mm / 10, places=3)
        self.assertAlmostEqual(boxes[0].box_h, 3.25 + engine._label_band_height_cm(request.label_position))
        self.assertIn('1.42 J/cm²', [obj['text'] for obj in scene['objects']])
        self.assertIn('1000 mm/s', [obj['text'] for obj in scene['objects']])
        self.assertEqual(self.page.comp_header_font_size.currentData(), 19.5)
        headers = [obj for obj in scene['objects'] if obj.get('style', {}).get('role') in ('row-header', 'column-header')]
        self.assertEqual(len(headers), 4)
        self.assertTrue(all(obj['style']['font_size_pt'] == 19.5 for obj in headers))
        self.assertGreater(next(obj for obj in headers if obj['text'] == '1.42 J/cm²')['bounds'][2], 1.0)
        arrows = [obj for obj in scene['objects'] if obj['type'] == 'arrow']
        self.assertEqual(len(arrows), 2)
        self.assertGreater(arrows[0]['bounds'][2], 0)
        self.assertGreater(arrows[1]['bounds'][3], 0)
        self.assertTrue(all(arrow['style']['arrow_length_mm'] == 7 for arrow in arrows))
        self.assertTrue(all(arrow['style']['line_width_pt'] == 5 for arrow in arrows))
        self.assertTrue((Path(result.run_dir) / 'composite.png').is_file())

    def test_reference_switch_previews_and_restores_saved_axis_settings(self):
        source = self.root / 'photos'
        source.mkdir()
        image = QImage(160, 100, QImage.Format.Format_RGB32)
        image.fill(0xff333333)
        self.assertTrue(image.save(str(source / 'panel.png')))
        self.page.comp_data.setText(str(source))
        self.page.comp_source_tabs.setCurrentIndex(0)

        self.page.comp_reference_axes_switch._track.click()

        self.assertFalse(self.page.comp_reference_axes_preview.isHidden())
        self.assertFalse(self.page.comp_reference_axes_preview.pixmap().isNull())
        self.assertIn('预览已更新', self.page.comp_reference_axes_status.text())
        self.assertEqual(self.page.comp_matrix_tabs.currentWidget(), self.page.comp_axis_table)
        request = self.page.comp_build_request()
        engine = sci_pic_services.composite_engine(self.root)
        panels, _, axes, _ = engine.load_matrix_source(Path(request.workbook))
        self.assertEqual(Path(panels[0].path), source / 'panel.png')
        self.assertEqual([axis.orientation for axis in axes], ['horizontal', 'vertical'])
        self.assertTrue(all(axis.arrow_length_mm == 7 for axis in axes))

        self.assertTrue(self.page.comp_load_matrix_document(request.workbook))
        self.assertTrue(self.page.comp_reference_axes_switch.currentData())
        self.page.comp_reference_axes_switch._track.click()
        self.assertFalse(self.page.comp_reference_axes_switch.currentData())
        self.assertIn("已恢复原有方向轴", self.page.comp_reference_axes_status.text())
        self.assertFalse(self.page.comp_reference_axes_preview.pixmap().isNull())
        request = self.page.comp_build_request()
        _, _, axes, _ = engine.load_matrix_source(Path(request.workbook))
        self.assertTrue(all(axis.arrow_length_mm == 4 for axis in axes))
        self.assertNotIn("axes_before_reference", engine.read_matrix_config(Path(request.workbook)))

    def test_manual_grid_refresh_rejects_stale_recommendation(self):
        source = self.root / 'photos'
        source.mkdir()
        image = QImage(160, 100, QImage.Format.Format_RGB32)
        image.fill(0xff333333)
        for index in range(12):
            self.assertTrue(image.save(str(source / f'panel-{index}.png')))
        self.page.comp_data.setText(str(source))
        self.page.comp_source_tabs.setCurrentIndex(0)
        self.page.comp_layout.setCurrentIndex(self.page.comp_layout.findData('recommended'))

        with mock.patch.object(self.window, 'submit') as submit:
            self.page.comp_recommend()
            _, old_done = submit.call_args.args
            stale = {'candidates': [{'family': 'grid', 'rows': 6, 'columns': 2, 'score': 4}]}
            old_done(stale, None)
            self.assertEqual(self.page.comp_candidates.count(), 1)

            self.page.comp_rows.setCurrentIndex(self.page.comp_rows.findData(3))
            self.page.comp_columns.setCurrentIndex(self.page.comp_columns.findData(4))
            self.assertEqual(self.page.comp_candidates.count(), 0)
            self.assertTrue(self.page.comp_grid_timer.isActive())
            self.page.comp_grid_timer.timeout.emit()
            worker, done = submit.call_args.args
            done(worker(), None)
            old_done(stale, None)

        self.assertEqual(self.page.comp_candidates.count(), 1)
        self.assertIn('3×4', self.page.comp_candidates.item(0).text())
        request = self.page.comp_build_request()
        self.assertEqual((request.layout, request.rows, request.columns), ('grid', 3, 4))

    def test_legacy_workbook_opens_and_saves_as_json(self):
        source = self.root / 'paper.png'
        image = QImage(160, 100, QImage.Format.Format_RGB32)
        image.fill(0xffeeeeee)
        self.assertTrue(image.save(str(source)))
        engine = sci_pic_services.composite_engine(self.root)
        workbook = self.root / 'legacy.xlsx'
        engine.write_matrix_workbook(engine.discover_images(self.root), workbook, rows=1, columns=1)
        original = workbook.read_bytes()
        with mock.patch.object(app.QFileDialog, 'getOpenFileName', return_value=(str(workbook), '')):
            self.page.comp_choose_workbook()
        self.assertEqual(self.page.comp_panel_table.rowCount(), 1)
        self.page.comp_row_table.item(0, 1).setText('7.07 J/cm²')
        request = self.page.comp_build_request()
        new_path = Path(request.workbook)
        self.assertEqual(new_path.suffix, '.json')
        converted = engine.read_matrix_config(new_path)
        self.assertEqual(Path(converted['panels'][0]['图片路径']), source)
        self.assertEqual(converted['rows'][0]['显示标题'], '7.07 J/cm²')
        self.assertEqual(workbook.read_bytes(), original)

    def test_scene_object_edits_are_saved_before_regeneration(self):
        engine = sci_pic_services.composite_engine(self.root)
        source = self.root / 'scene.png'
        QImage(240, 140, QImage.Format.Format_RGB32).save(str(source))
        panel = engine.discover_images(self.root)[0]
        layout = engine.build_matrix_layout(
            [panel], fit='fit', gap_mm=2.0, margin_mm=3.0, label_position='bottom',
            label_size_pt=8.0, label_style='(a)', width_cm=18.0,
            matrix=engine.MatrixConfig(rows=[{'行组': '行1', '显示标题': '行1', '顺序': 1}],
                                      columns=[{'列组': '列1', '显示标题': '列1', '顺序': 1}]),
            axes=[])
        scene = engine.build_scene([panel], layout, title='原始标题', label_style='(a)',
                                   label_color='#111111', label_font_size_pt=8.0, background='#FFFFFF')
        self.page.comp_load_scene(scene)
        title = next(obj for obj in scene['objects'] if obj.get('style', {}).get('role') == 'composite-title')
        self.page.comp_selected_object = title['id']
        self.page.comp_obj_text.setText('修改后的标题')
        self.page.comp_apply_object()
        self.assertTrue(self.page.comp_scene_dirty)
        self.assertFalse(self.page.comp_preview.original.isNull())
        self.page.comp_undo_object()
        self.assertEqual(title['text'], '原始标题')
        self.page.comp_redo_object()
        self.assertEqual(title['text'], '修改后的标题')
        chosen_project = self.root / 'sci-pic' / 'out' / 'composite' / 'chosen_project.json'
        self.page.comp_project.setText(str(chosen_project))
        request = self.page.comp_build_request()
        self.assertEqual(request.project, str(chosen_project))
        self.assertEqual(request.workbook, '')
        self.assertEqual(request.data_dir, '')
        self.assertFalse(self.page.comp_scene_dirty)
        result = sci_pic_services.run_composite_request(self.root, request)
        self.assertEqual(result.status, 'completed')
        saved = engine.load_project(Path(result.project_file))
        self.assertEqual(next(obj for obj in saved['objects'] if obj['id'] == title['id'])['text'], '修改后的标题')
        self.assertTrue((Path(result.run_dir) / 'composite.png').is_file())


if __name__ == '__main__':
    unittest.main()
