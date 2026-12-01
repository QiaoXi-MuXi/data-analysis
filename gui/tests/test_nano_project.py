# -*- coding: utf-8 -*-
"""纳米压痕页面：配置表导入、快照冻结、命令拼装与全局参数预检。

全部在临时目录内用合成文件完成，不处理任何真实实验数据，也不启动分析进程。
"""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
GUI = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(GUI))
ROOT = GUI.parent
FOLDER = ROOT / 'Nanoindentation Analysis'

from PySide6.QtWidgets import QApplication  # noqa: E402
from documents import (SCHEMAS, Document, read_exchange, write_snapshot_xlsx,  # noqa: E402
                       inspect_document, validate, nano_config_api, nano_global_problems,
                       resolve_source)
from editor import sample_columns  # noqa: E402
from model import PROJECTS, default_options, build_command, as_path  # noqa: E402


def nano_project():
    return next(p for p in PROJECTS if p.key == 'Nano')


def make_config(path, names, globals_values=None):
    """用模块自己的 write_workbook 造一张 config.xlsx（合成文件名）。"""
    api = nano_config_api(FOLDER)
    rows = [[name, 'S1', '1100', '1', 1, '0.39J/cm²', ''] for name in names]
    globals_rows = [[key, str(value), api.GLOBAL_DOC.get(key, '')]
                    for key, value in (globals_values or {}).items()]
    api.write_workbook(Path(path), rows, globals_rows)


class NanoDocumentTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='nano-doc-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root / 'Nanoindentation Analysis'
        self.folder.mkdir()
        (self.folder / 'data').mkdir()

    def source(self, name):
        path = self.folder / 'data' / name
        path.write_bytes(b'fake xls placeholder\n')
        return path

    def test_schema_and_editor_columns_follow_the_nano_workbook(self):
        keys = [column.key for column in SCHEMAS['Nano']]
        self.assertEqual(keys, ['file', 'enabled', 'label', 'sample', 'point', 'group', 'note'])
        document = Document('Nano', self.folder)
        self.assertEqual(sample_columns(document),
                         ['enabled', 'file', 'label', 'sample', 'point', 'group', '_status'])

    def test_defaults_use_the_module_config_and_out(self):
        options = default_options(self.root, nano_project())
        self.assertEqual(Path(options['config']).name, 'config.xlsx')
        self.assertEqual(Path(options['config']).parent, self.folder)
        self.assertEqual(Path(options['output']), self.folder / 'out')
        self.assertEqual(options['mode'], 'config')
        self.assertFalse(options['no_curves'])

    def test_import_keeps_rows_and_global_settings(self):
        config = self.folder / 'config.xlsx'
        make_config(config, ['1100-1.xls', '1210-2.xls'],
                    {'参考载荷_mN': 30, '输出格式': 'png;pdf'})
        document = read_exchange(config, 'Nano')
        self.assertEqual(len(document.rows), 2)
        self.assertEqual(document.rows[0]['file'], '1100-1.xls')
        self.assertTrue(document.rows[0]['enabled'])
        self.assertEqual(document.rows[0]['group'], '0.39J/cm²')
        self.assertEqual(document.metadata['globals'],
                         {'参考载荷_mN': '30', '输出格式': 'png;pdf'})
        self.assertEqual(document.base, self.folder)

    def test_import_rejects_a_workbook_without_rows(self):
        config = self.folder / 'empty.xlsx'
        make_config(config, [])
        with self.assertRaises(ValueError):
            read_exchange(config, 'Nano')

    def test_inputs_must_be_xls_and_duplicates_are_blocked(self):
        first = self.source('A.xls')
        document = Document('Nano', self.folder, rows=[
            {'file': first.name, 'enabled': True, 'label': '', 'sample': '1100',
             'point': '1', 'group': '', 'note': ''}],
            options=default_options(self.root, nano_project()))
        _, problems = inspect_document(document, check_files=True, options=document.options)
        self.assertEqual(problems, [])
        self.assertEqual(resolve_source(document, document.rows[0]), first.resolve())

        document.rows[0]['file'] = 'A.txt'
        _, problems = inspect_document(document, options=document.options)
        self.assertTrue(any('MTS' in problem.message for problem in problems))

        document.rows[0]['file'] = first.name
        document.rows.append(dict(document.rows[0]))
        _, problems = inspect_document(document, options=document.options)
        self.assertTrue(any('重复' in problem.message for problem in problems))

    def test_missing_source_blocks_run_but_not_save(self):
        document = Document('Nano', self.folder, rows=[
            {'file': 'missing.xls', 'enabled': True}],
            options=default_options(self.root, nano_project()))
        validate(document)
        _, problems = inspect_document(document, check_files=True, options=document.options)
        self.assertTrue(any(not problem.blocks_save for problem in problems))

    def test_snapshot_freezes_active_rows_and_global_rows(self):
        first, second = self.source('1100-1.xls'), self.source('1210-2.xls')
        document = Document('Nano', self.folder, rows=[
            {'file': str(first), 'enabled': True, 'label': 'S1', 'sample': '1100',
             'point': '1', 'group': '0.39J/cm²', 'note': 'a'},
            {'file': str(second), 'enabled': False, 'label': 'S2', 'sample': '1210',
             'point': '1', 'group': '', 'note': ''}],
            options=default_options(self.root, nano_project()),
            metadata={'globals': {'参考载荷_mN': '25', '输出格式': 'png;svg'}})
        snapshot = self.folder / 'out' / 'gui' / 'snapshot.xlsx'
        snapshot.parent.mkdir(parents=True)
        sources = write_snapshot_xlsx(document, document.options, snapshot)
        self.assertEqual(sources, [first.resolve()])
        api = nano_config_api(self.folder)
        settings, globals_rows = api.read_workbook(snapshot)
        self.assertEqual(len(settings), 1)
        self.assertTrue(settings[api.file_key(str(first))]['include'])
        self.assertEqual(settings[api.file_key(str(first))]['label'], 'S1')
        self.assertEqual(globals_rows['参考载荷_mN'], '25')
        self.assertEqual(globals_rows['输出格式'], 'png;svg')

    def test_global_values_are_prechecked_with_units(self):
        problems = nano_global_problems(Document('Nano', self.folder), {
            '参考载荷_mN': '-1', '输出格式': 'png;docx', '双峰最小间隙比': '2'})
        self.assertEqual(len(problems), 3)
        self.assertTrue(any('参考载荷' in text for text in problems))
        self.assertTrue(any('输出格式' in text for text in problems))
        self.assertEqual(nano_global_problems(Document('Nano', self.folder), {
            '参考载荷_mN': '30', '输出格式': 'png;pdf;svg', '双峰最小间隙比': '0.25'}), [])


class NanoCommandTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='nano-cmd-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root / 'Nanoindentation Analysis'
        (self.folder / 'data').mkdir(parents=True)
        (self.folder / 'nano_analysis.py').write_text('# test stub\n', encoding='utf-8')
        self.source = self.folder / 'data' / '1100-1.xls'
        self.source.write_bytes(b'fake xls placeholder\n')
        self.options = default_options(self.root, nano_project())
        self.config = self.folder / 'config.xlsx'
        make_config(self.config, [self.source.name], {'参考载荷_mN': 30})

    def test_command_uses_the_formal_cli_and_keeps_algorithms(self):
        command = build_command(self.root, nano_project(), self.options)
        args = list(command.arguments)
        self.assertEqual(command.script, self.folder / 'nano_analysis.py')
        self.assertEqual(args[:2], ['--src', str((self.folder / 'data').resolve())])
        self.assertIn('--out', args)
        self.assertIn('--config', args)
        self.assertIn(str(self.config.resolve()), args)
        self.assertNotIn('--no-plots', args)
        self.assertNotIn('--no-curves', args)
        self.assertNotIn('--clean-out', args)
        self.assertIn('清理', command.impact)

        quiet = dict(self.options, no_plot=True, no_curves=True)
        args = list(build_command(self.root, nano_project(), quiet).arguments)
        self.assertIn('--no-plots', args)
        self.assertIn('--no-curves', args)

    def test_command_requires_an_xlsx_config_and_a_source_dir(self):
        options = dict(self.options, config=str(self.folder / 'missing.xlsx'))
        with self.assertRaises(ValueError):
            build_command(self.root, nano_project(), options)
        options = dict(self.options, input=str(self.folder / 'no-data'))
        with self.assertRaises(ValueError):
            build_command(self.root, nano_project(), options)
        options = dict(self.options, output=str(self.folder / 'data'))
        with self.assertRaises(ValueError):
            build_command(self.root, nano_project(), options)


class NanoRunPreparationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='nano-prep-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root / 'Nanoindentation Analysis'
        (self.folder / 'data').mkdir(parents=True)
        (self.folder / 'nano_analysis.py').write_text('# test stub\n', encoding='utf-8')
        self.source = self.folder / 'data' / '1100-1.xls'
        self.source.write_bytes(b'fake xls placeholder\n')
        self.options = default_options(self.root, nano_project())
        self.document = Document('Nano', self.folder, rows=[
            {'file': str(self.source), 'enabled': True, 'label': 'S1', 'sample': '1100',
             'point': '1', 'group': '0.39J/cm²', 'note': ''}],
            options=self.options,
            metadata={'globals': {'参考载荷_mN': '30'}})

    def test_run_is_frozen_into_an_isolated_folder(self):
        from runs import prepare_run
        prepared = prepare_run(self.root, nano_project(), self.options, self.document)
        folder = Path(prepared.record['project']).parent
        self.assertTrue((folder / 'config.xlsx').is_file())
        snapshot = json.loads((folder / 'project.json').read_text(encoding='utf-8'))
        self.assertEqual(snapshot['metadata']['globals'], {'参考载荷_mN': '30'})
        self.assertEqual(snapshot['samples'][0]['label'], 'S1')
        args = prepared.record['command']['arguments']
        self.assertIn('--config', args)
        self.assertIn(str(folder / 'config.xlsx'), args)
        output = Path(args[args.index('--out') + 1])
        self.assertEqual(output, folder / 'results')
        self.assertEqual(output.parent.parent, self.folder / 'out' / 'runs')
        self.assertEqual(prepared.record['inputs'][0]['path'], str(self.source.resolve()))


class NanoPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='nano-page-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        from app import Window
        self.window = Window(self.root)
        self.addCleanup(self.stop)
        self.page = self.window.pages['Nano']

    def stop(self):
        self.window.pool.waitForDone(10000)
        self.window.deleteLater()

    def test_page_uses_the_common_workflow_and_nano_globals(self):
        titles = [self.page.tabs.tabText(index) for index in range(self.page.tabs.count())]
        self.assertEqual(titles, ['01  数据与配置', '运行设置', '02  运行记录', '03  分析结果'])
        self.assertEqual(self.page.run_button.text(), '开始分析')
        self.assertTrue(self.page.task_caption.text().startswith('本次任务：纳米压痕'))
        self.assertIn('参考载荷', self.page.task_caption.text())
        api = nano_config_api(self.root / 'Nanoindentation Analysis')
        self.assertEqual(self.page.globals_table.rowCount(), len(api.GLOBAL_KEYS))
        self.assertEqual(self.page.globals_table.horizontalHeaderItem(1).text(), '填写值')

    def test_globals_are_saved_into_the_project_metadata(self):
        self.page.globals_table.item(0, 1).setText('25')
        self.assertTrue(self.page.dirty())
        self.assertIn('参考载荷 25 mN', self.page.task_caption.text())
        self.assertTrue(self.page.save_project())
        payload = json.loads(self.page.project_path.read_text(encoding='utf-8'))
        self.assertEqual(payload['metadata']['globals'].get('参考载荷_mN'), '25')
        self.assertFalse(self.page.dirty())
        self.page.globals_table.item(0, 1).setText('abc')
        self.assertTrue(self.page.dirty())


if __name__ == '__main__':
    unittest.main()
