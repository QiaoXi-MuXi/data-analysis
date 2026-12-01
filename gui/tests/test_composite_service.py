# -*- coding: utf-8 -*-
"""Composite service-layer contract: models, discovery, recommendation and run."""
from pathlib import Path
import os
import sys
import tempfile
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
GUI = Path(__file__).resolve().parents[1]
ROOT = GUI.parent
sys.path.insert(0, str(GUI))
sys.path.insert(0, str(ROOT))

from PIL import Image, ImageDraw  # noqa: E402
import openpyxl  # noqa: E402

import sci_pic  # noqa: E402
import scipic_config  # noqa: E402
from model import CompositeRequest, CompositeResult  # noqa: E402


def _image(directory: Path, name: str, size: tuple[int, int], color=(200, 220, 240)):
    directory.mkdir(parents=True, exist_ok=True)
    image = Image.new('RGB', size, color)
    ImageDraw.Draw(image).rectangle([6, 6, size[0] - 6, size[1] - 6], outline=(60, 60, 60))
    image.save(directory / name)


class CompositeServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='scipic-composite-svc-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.data = self.root / 'sci-pic' / 'data'
        self.out = self.root / 'sci-pic' / 'out'
        _image(self.data, '01_wide.png', (800, 300), (180, 210, 235))
        for index, color in enumerate(((225, 225, 225), (210, 225, 210),
                                       (230, 215, 205), (215, 215, 230)), 2):
            _image(self.data, f'{index:02d}.png', (400, 400), color)

    def _request(self, **overrides):
        defaults = dict(data_dir=str(self.data), output_dir=str(self.out),
                        layout='recommended', fit='fit', dpi=300,
                        formats=('png', 'pdf', 'svg'))
        defaults.update(overrides)
        return CompositeRequest(**defaults)

    def test_request_round_trip(self):
        request = self._request(columns=2, label_style='A')
        restored = CompositeRequest.from_dict(request.to_dict())
        self.assertEqual(restored, request)

    def test_discovery_lists_images_with_aspect(self):
        panels, clipped = sci_pic.list_composite_images(self.root, str(self.data))
        self.assertFalse(clipped)
        self.assertEqual(len(panels), 5)
        self.assertEqual(panels[0]['direction'], 'landscape')

    def test_recommend_returns_families_and_reason(self):
        proposal = sci_pic.recommend_composite_layout(self.root, self._request())
        self.assertEqual(proposal['panel_count'], 5)
        self.assertGreaterEqual(len(proposal['candidates']), 3)
        families = {c['family'] for c in proposal['candidates']}
        self.assertIn('grid', families)
        self.assertIsNotNone(proposal['selected'])
        self.assertTrue(proposal['selected']['reason'])

    def test_recommend_fixed_grid_honors_explicit_rows_columns(self):
        proposal = sci_pic.recommend_composite_layout(
            self.root, self._request(layout='grid', rows=3, columns=2))
        self.assertEqual(len(proposal['candidates']), 1)
        selected = proposal['selected']
        self.assertEqual(selected['family'], 'grid')
        self.assertEqual(selected['rows'], 3)
        self.assertEqual(selected['columns'], 2)

    def test_recommend_grid_without_dims_falls_back_to_families(self):
        proposal = sci_pic.recommend_composite_layout(
            self.root, self._request(layout='grid', rows=None, columns=None))
        self.assertGreaterEqual(len(proposal['candidates']), 1)

    def test_run_collects_result_and_project(self):
        result = sci_pic.run_composite_request(self.root, self._request())
        self.assertEqual(result.status, 'completed')
        self.assertEqual(result.panel_count, 5)
        self.assertGreaterEqual(result.candidate_count, 3)
        self.assertTrue(Path(result.project_file).is_file())
        self.assertTrue(Path(result.manifest).is_file())
        self.assertTrue(Path(result.layout).is_file())
        self.assertTrue(any(str(item).endswith('composite.png') for item in result.outputs))
        # 结果可序列化。
        restored = CompositeResult.from_dict(result.to_dict())
        self.assertEqual(restored.status, 'completed')

    def test_error_result_is_readable(self):
        result = sci_pic.run_composite_request(
            self.root, self._request(data_dir=str(self.root / 'missing')))
        self.assertEqual(result.status, 'error')
        self.assertTrue(result.message)
        self.assertFalse(result.outputs)

    def test_explicit_grid_request(self):
        result = sci_pic.run_composite_request(
            self.root, self._request(layout='grid', columns=2, formats=('png',)))
        self.assertEqual(result.status, 'completed')
        layout = __import__('json').loads(Path(result.layout).read_text(encoding='utf-8'))
        self.assertEqual(layout['selected']['columns'], 2)
        self.assertEqual(layout['selected']['family'], 'grid')

    def test_chosen_layout_spec_preserves_candidate_family(self):
        proposal = sci_pic.recommend_composite_layout(self.root, self._request())
        chosen = proposal['candidates'][0]
        request = self._request(layout_spec=chosen, formats=('png',))
        restored = CompositeRequest.from_dict(request.to_dict())
        self.assertEqual(restored.layout_spec, chosen)
        result = sci_pic.run_composite_request(self.root, request)
        self.assertEqual(result.status, 'completed')
        layout = __import__('json').loads(Path(result.layout).read_text(encoding='utf-8'))
        self.assertEqual(layout['selected']['family'], chosen['family'])
        self.assertEqual(layout['selected']['rows'], chosen['rows'])
        self.assertEqual(layout['selected']['columns'], chosen['columns'])

    def test_scene_open_edit_undo_redo_round_trip(self):
        result = sci_pic.run_composite_request(self.root, self._request(formats=('png',)))
        self.assertEqual(result.status, 'completed')
        opened = sci_pic.composite_scene_open(self.root, result.project_file)
        scene = opened['scene']
        objects = sci_pic.composite_scene_list_objects(scene)
        self.assertTrue(objects)
        label = next(o for o in objects if o['type'] == 'text')
        snapshot = sci_pic.composite_scene_update_object(
            scene, label['id'], text='(Z)', visible=False)
        self.assertFalse(next(o for o in scene['objects'] if o['id'] == label['id'])['visible'])
        sci_pic.composite_scene_restore(scene, snapshot)
        restored = next(o for o in scene['objects'] if o['id'] == label['id'])
        self.assertTrue(restored['visible'])
        self.assertEqual(restored['text'], label['text'])

    def test_scene_update_unknown_object_raises(self):
        opened = sci_pic.composite_scene_open(
            self.root, self._run_project())
        with self.assertRaises(ValueError):
            sci_pic.composite_scene_update_object(opened['scene'], 'no-such-id')

    def test_matrix_document_round_trip_keeps_settings_and_titles(self):
        """页内矩阵写回 xlsx 后，行列标题与英文设置键可完整读回。"""
        images = self.root / 'images'
        _image(images, 'p1.png', (400, 320))
        document = scipic_config.matrix_document(
            [{'行组': '低能量', '显示标题': '低能量组', '顺序': 1}],
            [{'列组': '1000', '显示标题': '1000 mm/s', '顺序': 1}],
            [{'启用': '是', '图片路径': str(images / 'p1.png'),
              '行组': '低能量', '列组': '1000', '行顺序': 1, '列顺序': 1}],
            settings={'label_position': 'outside-top', 'label_style': 'A',
                      'label_order': 'column-major', 'gap_mm': 4},
            workbook=self.root / 'matrix_gui.xlsx')
        path = sci_pic.save_composite_document(self.root, document)
        restored = scipic_config.read_matrix_document(path)
        self.assertEqual(restored['rows'][0]['显示标题'], '低能量组')
        self.assertEqual(restored['columns'][0]['显示标题'], '1000 mm/s')
        self.assertEqual(restored['settings']['label_position'], 'outside-top')
        self.assertEqual(restored['settings']['label_style'], 'A')
        self.assertEqual(restored['settings']['label_order'], 'column-major')
        self.assertEqual(restored['settings']['gap_mm'], '4')
        panels, matrix, _axes, summary = sci_pic.composite_engine(self.root).load_matrix_workbook(Path(path))
        self.assertEqual(len(panels), 1)
        self.assertEqual(matrix.label_position, 'outside-top')
        self.assertEqual(matrix.label_style, 'A')
        self.assertEqual(matrix.label_order, 'column-major')
        self.assertEqual(summary['settings']['gap_mm'], '4')
        self.assertEqual(scipic_config.read_matrix_document(path)['settings']['label_position'], 'outside-top')

    def test_legacy_chinese_setting_keys_are_read_back(self):
        """历史中文键 xlsx 仍能在页内载入并被引擎识别。"""
        engine = sci_pic.composite_engine(self.root)
        images = self.root / 'images'
        _image(images, 'p1.png', (400, 320))
        path = self.root / 'legacy.xlsx'
        engine.write_matrix_workbook(
            engine.discover_images(images), path, rows=1, columns=1,
            label_position='bottom', label_style='(a)')
        book = openpyxl.load_workbook(path)
        sheet = book['设置']
        for row in range(5, sheet.max_row + 1):
            key = sheet.cell(row, 1).value
            if key == 'label_position':
                sheet.cell(row, 1, '编号位置')
                sheet.cell(row, 2, 'outside-top')
            elif key == 'label_style':
                sheet.cell(row, 1, '编号样式')
                sheet.cell(row, 2, 'A')
        book.save(path)
        book.close()
        restored = scipic_config.read_matrix_document(path)
        self.assertEqual(restored['settings']['label_position'], 'outside-top')
        self.assertEqual(restored['settings']['label_style'], 'A')
        _panels, matrix, _axes, _summary = engine.load_matrix_workbook(path)
        self.assertEqual(matrix.label_position, 'outside-top')
        self.assertEqual(matrix.label_style, 'A')

    def test_workbook_matrix_run_completes(self):
        """GUI 服务层可直接走矩阵工作簿来源，生成 matrix 布局组图。"""
        from openpyxl import Workbook
        images = self.root / 'images'
        images.mkdir(exist_ok=True)
        for index in range(4):
            _image(images, f'p{index + 1}.png', (400, 320))
        book = Workbook()
        panel = book.active
        panel.title = '面板'
        for col, title in enumerate(['启用', '图片路径', '行组', '列组', '行顺序', '列顺序'], 1):
            panel.cell(row=4, column=col, value=title)
        rows = [('低能量', '1000'), ('低能量', '400'),
                ('高能量', '1000'), ('高能量', '400')]
        for index, (row_key, col_key) in enumerate(rows, 5):
            panel.cell(row=index, column=1, value='是')
            panel.cell(row=index, column=2, value=f'images/p{index - 4}.png')
            panel.cell(row=index, column=3, value=row_key)
            panel.cell(row=index, column=4, value=col_key)
        row_sheet = book.create_sheet('行设置')
        for col, title in enumerate(['行组', '显示标题', '顺序'], 1):
            row_sheet.cell(row=4, column=col, value=title)
        row_sheet.cell(row=5, column=1, value='低能量')
        row_sheet.cell(row=6, column=1, value='高能量')
        col_sheet = book.create_sheet('列设置')
        for col, title in enumerate(['列组', '显示标题', '顺序'], 1):
            col_sheet.cell(row=4, column=col, value=title)
        col_sheet.cell(row=5, column=1, value='1000')
        col_sheet.cell(row=6, column=1, value='400')
        workbook = self.root / 'matrix.xlsx'
        book.save(workbook)

        request = self._request(data_dir='', workbook=str(workbook),
                                layout='matrix', formats=('png',))
        result = sci_pic.run_composite_request(self.root, request)
        self.assertEqual(result.status, 'completed')
        self.assertEqual(result.panel_count, 4)
        layout = __import__('json').loads(Path(result.layout).read_text(encoding='utf-8'))
        self.assertEqual(layout['selected']['family'], 'matrix')

    def _run_project(self):
        result = sci_pic.run_composite_request(self.root, self._request(formats=('png',)))
        return result.project_file


if __name__ == '__main__':
    unittest.main()
