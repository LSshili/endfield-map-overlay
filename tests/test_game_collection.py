"""用独立存档检查游戏内卡片、桌面进度和隐藏筛选的联动。"""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import app
from map_tracking import View
from marker_detail import card_hit
from overlay import MapInput, place_card
from scene_photos import Scene


class GameCollectionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.file = Path(temp.name) / 'user_data.json'
        self.saved = {'app': {'region': 'Wuling', 'enabled': {'aurylene': True},
                              'collected': {'old': 1}, 'hideCollected': False},
                      'window': {'w': 550, 'h': 780}}
        self.file.write_text(json.dumps(self.saved), encoding='utf-8')
        mock_file = patch.object(app, 'USER_FILE', str(self.file))
        mock_file.start()
        self.addCleanup(mock_file.stop)
        self.api = app.Api()
        self.layer = self.api._overlay
        self.mid = '22800540063'
        self.point = (860, 450, self.mid, 'aurylene', '#b47cff', False)
        self.gesture = MapInput(self.layer.toggle_collected, self.layer.navigate)
        self.gesture.select(self.mid)
        self.gesture.count, self.gesture.page = 4, 2

    def point_at(self, w, h, x, y, scene):
        marker = x, y, *self.point[2:]
        mid, left, top, rgba = place_card(marker, 25, w, h, self.layer.cards, scene)
        height, width = rgba.shape[:2]
        self.assertEqual(mid, self.mid)
        self.assertGreaterEqual(left, 0)
        self.assertGreaterEqual(top, 0)
        self.assertLessEqual(left + width, w)
        self.assertLessEqual(top + height, h)
        self.gesture.card_rect = left, top, width, height
        # 按钮中间的空白处，避免文字笔画。独立于命中区计算验证图上确实是黄色。
        bx, by = round(width * 0.77), height - round(width * 0.10)
        self.assertEqual(tuple(rgba[by, bx]), (87, 205, 243, 255))
        return left + bx, top + by

    def click(self, pos, when):
        # 模拟按钮后面正好有另一个标记，鼠标轮询不可用的游戏模式。
        behind = (*pos, 'old', 'chest', '#f2c94c', False)
        self.gesture.sample(None, False, [], [self.point, behind], 25, View(2, 0, 0),
                            when-.02, when, tap=pos)

    def test_collect_then_cancel_with_desktop_sync(self):
        pos = self.point_at(1920, 1080, 860, 450, Scene('loading'))
        self.click(pos, 1)
        self.assertEqual(self.gesture.selected, self.mid)
        self.assertEqual(self.gesture.page, 2)
        self.assertEqual(self.api.get_native_state(0)['collected'], {'old': 1, self.mid: 1})
        self.assertTrue(next(p[-1] for p in self.layer.selection[1] if p[2] == self.mid))
        self.click(pos, 1.15)
        self.assertEqual(self.api.get_native_state(0)['revision'], 1)
        # 网页最小化时可能有滞后的自动保存，不能撤销游戏里的操作。
        self.api.save_app(deepcopy(self.saved['app']), 0)
        self.assertTrue(app.Api().load_user()['app']['collected'][self.mid])
        self.click(pos, 2)
        self.assertEqual(json.loads(self.file.read_bytes()), self.saved)
        self.assertEqual(self.api.get_native_state(1)['revision'], 2)
        self.assertFalse(next(p[-1] for p in self.layer.selection[1] if p[2] == self.mid))

    def test_hide_collected_and_different_sizes(self):
        state = deepcopy(self.saved['app'])
        state['hideCollected'] = True
        self.api.save_app(state, 0)
        for dims in [(480, 300, 240, 150), (1280, 720, 1180, 650),
                     (2560, 1440, 2400, 100), (3840, 2160, 1250, 1980)]:
            pos = self.point_at(*dims, Scene('missing'))
            self.assertEqual(card_hit(self.gesture.card_rect, pos), 'collect')
        self.click(pos, 5)
        self.assertIn(self.mid, self.api.load_user()['app']['collected'])
        self.assertNotIn(self.mid, {p[2] for p in self.layer.selection[1]})

    def test_close_and_next_never_modify_collection(self):
        self.gesture.card_rect = (200, 300, 488, 377)
        self.click((290, 413), 1)
        self.assertEqual(self.gesture.page, 3)
        self.click((321, 631), 2)
        self.assertEqual(self.gesture.page, 3)
        self.click((664, 321), 3)
        self.assertIsNone(self.gesture.selected)
        self.assertEqual(self.api.load_user(), self.saved)

    def test_navigate_stop_and_collect_same_target(self):
        self.gesture.card_rect = (200, 300, 488, 377)
        self.click((574, 322), 1)
        dest = self.layer.destination
        self.assertEqual((dest.mid, dest.region), (self.mid, 'Wuling'))
        self.assertEqual((dest.x, dest.y), (436.82, 956.63))
        self.assertEqual(self.api.get_native_state()['destination'], self.mid)
        self.assertEqual(self.gesture.page, 2)
        self.click((574, 322), 2)
        self.assertIsNone(self.layer.destination)
        self.click((574, 322), 3)
        self.click((604, 628), 4)
        self.assertIsNone(self.layer.destination)
        self.assertTrue(self.api.load_user()['app']['collected'][self.mid])

    def test_clear_guide_on_region_switch_or_disable(self):
        self.api.navigate(self.mid)
        self.api.set_overlay(False)
        self.assertIsNone(self.layer.destination)
        self.api.set_overlay(True)
        self.api.navigate(self.mid)
        self.layer.configure({'region': 'Valley_4'})
        self.assertIsNone(self.layer.destination)
        self.assertFalse(self.api.navigate(self.mid))
