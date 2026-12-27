import unittest
from unittest.mock import Mock, patch

import numpy as np

import game_window
from map_tracking import View
from overlay import CameraMotion, MapInput, hit_test, place_card, visible_markers
from scene_photos import Scene


class MapInputTest(unittest.TestCase):
    def setUp(self):
        self.pointer = MapInput()
        self.view = View(2, 0, 0)
        self.points = [(-50, 50, 'a', 'chest', '#ffd354', False),
                       (-75, 55, 'b', 'aurylene', '#b47cff', False)]
        self.markers = visible_markers(self.view, self.points, 800, 600)
        self.tick(False, (50, 50), 0)

    def tick(self, down, pos, now, captured=None):
        return self.pointer.update(pos, down, self.markers, 24, self.view,
                                   now - 0.03 if captured is None else captured, now)

    def click(self, pos, start):
        self.tick(True, pos, start)
        self.tick(False, pos, start + 0.06)
        return self.pointer.selected

    def test_click_and_dismiss(self):
        self.assertEqual(self.click((100, 99), 1), 'a')
        self.assertEqual(self.click((110, 151), 2), 'b')
        self.assertIsNone(self.click((110, 151), 3))
        self.assertEqual(self.click((100, 100), 4), 'a')
        self.assertIsNone(self.click((70, 80), 5))

    def test_follow_during_stale_capture_then_correct_on_release(self):
        self.click((100, 100), 1)
        self.tick(True, (110, 150), 2)
        dragged = self.tick(True, (270, 195), 2.015, 1.98)
        self.assertEqual(dragged.project(-75, 55), (270, 195))
        self.assertIsNone(self.pointer.selected)
        self.assertEqual(self.tick(False, (270, 195), 2.035, 2.01), dragged)
        self.view = View(2, 159, 42)
        self.assertEqual(self.tick(False, (270, 195), 2.06, 2.045), self.view)
        self.assertIsNone(self.pointer.selected)

    def test_drag_back_to_start_is_not_a_click(self):
        self.tick(True, (100, 100), 1)
        self.tick(True, (110, 120), 1.1)
        self.tick(False, (100, 100), 1.2)
        self.assertIsNone(self.pointer.selected)

    def test_drag_hits_map_boundary(self):
        self.tick(True, (100, 100), 1)
        self.tick(True, (500, 120), 1.1)
        self.view = View(2, 300, 20)
        held = self.tick(True, (500, 120), 1.2, 1.18)
        self.assertEqual(held, self.view)

    def test_nearest_topmost_and_ignored_background(self):
        self.assertEqual(hit_test((50, 50), [(50, 50, 'a'), (50, 50, 'b')], 14), 'b')
        self.assertIsNone(hit_test((100, 100), [(150, 150, 'a')], 14))
        self.assertIsNone(hit_test(None, self.markers, 14))

    def test_short_click_and_hover_without_polling_button_access(self):
        p = (100, 100)
        def sample(t, events=(), pos=p):
            return self.pointer.sample(pos, False, events, self.markers, 24, self.view, t - .02, t)
        sample(1)
        sample(1.4)
        self.assertEqual(self.pointer.preview, 'a')
        sample(1.5, [(True, p), (False, p)])
        sample(1.6, pos=(10, 15))
        self.assertEqual(self.pointer.selected, 'a')
        sample(1.7, [(True, p), (False, p)])
        sample(2.3)
        self.assertIsNone(self.pointer.selected or self.pointer.preview)
        sample(2.4, [(True, p)])
        moved = sample(2.5, pos=(250, 130))
        self.assertEqual(moved.project(-50, 50), (250, 130))
        sample(2.6, [(False, (250, 130))], pos=(250, 130))
        self.assertFalse(self.pointer.dragging)
        self.assertIsNone(self.pointer.selected)

    def test_click_photo_cycles_and_new_marker_resets_page(self):
        self.assertEqual(self.click((100, 100), 1), 'a')
        self.pointer.card_rect = (135, 10, 488, 377)
        self.pointer.count = 2
        self.pointer.last_scene = Scene('ready', 'et', 0, 2, b'old')
        self.assertEqual(self.click((300, 150), 2), 'a')
        self.assertEqual(self.pointer.page, 1)
        self.assertEqual(self.click((300, 150), 3), 'a')
        self.assertEqual(self.pointer.page, 0)
        self.assertEqual(self.click((110, 150), 4), 'b')
        self.assertEqual(self.pointer.count, 0)
        self.assertIsNone(self.pointer.last_scene)

    def test_direct_press_is_independent_of_game_button_state(self):
        target = (100, 100)
        self.pointer.sample(None, False, [], self.markers, 24, self.view, 1, 1.01, target)
        self.assertEqual(self.pointer.selected, 'a')
        # 同一次按下的原始输入与松开事件不能再把卡片收起。
        self.pointer.sample(target, False, [(True, target), (False, target)],
                            self.markers, 24, self.view, 1, 1.02)
        self.assertEqual(self.pointer.selected, 'a')
        self.pointer.card_rect = 120, 15, 488, 377
        self.pointer.count = 3
        self.pointer.sample(target, False, [], self.markers, 24, self.view, 1.1, 1.13, (243, 110))
        self.assertEqual(self.pointer.page, 1)
        self.pointer.sample(target, False, [], self.markers, 24, self.view, 1.4, 1.44, target)
        self.assertIsNone(self.pointer.selected)

    def test_win32_click_message_survives_mixed_events(self):
        layer = game_window.MarkerWindow.__new__(game_window.MarkerWindow)
        layer.hwnd, layer.listening, layer.visible = 25, True, True
        messages = iter([(25, 0x200), (25, 0x201), (88, 0x201), (25, 0xff)])

        def peek(pointer, *_):
            msg = pointer._obj
            item = next(messages, None)
            if not item:
                return 0
            msg.hWnd, msg.message = item
            msg.pt.x, msg.pt.y = (965, 545) if msg.hWnd == 25 else (200, 250)
            return 1

        with patch.object(game_window.user, 'PeekMessageW', side_effect=peek), \
                patch.object(game_window.user, 'TranslateMessage'), \
                patch.object(game_window, '_dispatch'), \
                patch.object(game_window, '_mouse_edge', return_value=False):
            self.assertEqual(layer.pump(), [(False, (965, 545))])
            self.assertEqual(layer.tap, (965, 545))
            self.assertEqual(layer.pump(), [])
            self.assertIsNone(layer.tap)

    def test_rebase_when_game_constrains_drag(self):
        self.tick(True, (100, 100), 3)
        for i in range(1, 36):
            t = 3 + i * .005
            self.view = View(2, min(56, 6 * max(0, i-6)), max(0, (i-6)*2))
            result = self.tick(True, (100 + 6*i, 100 + 2*i), t, t - .015)
        self.assertEqual(result, View(2, 56, 70))
        result = self.tick(True, (300, 170), 3.18, 3.165)
        self.assertEqual(result, View(2, 46, 70))
        self.assertEqual(self.tick(True, (300, 170), 3.26), self.view)

    def test_inertia_needs_consistent_frames_and_stops_after_release(self):
        motion = CameraMotion()
        def shift(x, t, released=None, scale=2):
            return motion.follow(View(scale, x, 0), t, t+.012, 1920, 1080, released)
        self.assertEqual(shift(0, 1).left, 0)
        self.assertEqual(shift(16, 1.016).left, 16)
        self.assertGreater(shift(32, 1.032).left, 32)
        self.assertEqual(shift(48, 1.048, 1.04).left, 48)
        self.assertEqual(shift(48, 1.064).left, 48)
        self.assertEqual(shift(32, 1.08).left, 32)
        self.assertLess(shift(16, 1.096).left, 16)
        self.assertEqual(shift(32, 1.112).left, 32)
        self.assertEqual(shift(48, 1.128, scale=2.5).left, 48)

    def test_drag_when_button_state_is_unavailable(self):
        motion = CameraMotion()
        self.pointer.select('a')
        for i in range(24):
            now = 1 + i*.005
            captured = 1 + (i//4)*.020 - .006
            x = max(0, round((captured - 1.014) * 500))
            view = View(2, x, 0)
            self.pointer.dismiss_if_panned(view, 24)
            moved = motion.follow(view, captured, now, 1920, 1080, cursor=(i*2.5, 0))
        self.assertIsNone(self.pointer.selected)
        self.assertAlmostEqual(moved.left, 57.5, delta=2)
        self.assertEqual(motion.follow(view, 1.13, 1.14, 1920, 1080, cursor=(350, 0)), view)

    def test_pan_moves_existing_layer_and_rebuilds_on_new_content(self):
        layer = game_window.MarkerWindow.__new__(game_window.MarkerWindow)
        layer.visible, layer.last, layer.hwnd, layer.dc = True, None, None, None
        layer.pixels = np.zeros((600, 800, 4), np.uint8)
        box = (46, -20, 800, 600)
        with patch.object(game_window, '_layer', return_value=True) as draw, \
                patch.object(game_window, '_position', return_value=True) as move:
            layer.draw(box, self.markers, 24)
            for offset in (8, 17, -12):
                next_frame = visible_markers(View(2, offset, 3), self.points, 800, 600)
                layer.draw(box, next_frame, 24)
                move.assert_called_with(None, None, 46 + offset, -17, 0, 0, 0x15)
            draw.assert_called_once()
            layer.draw(box, next_frame[:-1], 24)
            self.assertEqual(draw.call_count, 2)
            self.assertEqual(layer.translation, (0, 0))
            self.assertTrue(layer.pixels[103, 88, 3])

    def test_composite_and_clear_card_without_a_visible_window(self):
        # 直接调用与实机相同的位图绘制路径，拦截最后的系统窗口提交。
        layer = game_window.MarkerWindow.__new__(game_window.MarkerWindow)
        layer.visible, layer.last, layer.hwnd, layer.dc = True, None, None, None
        layer.pixels = np.zeros((600, 800, 4), np.uint8)
        cards = Mock()
        cards.render.return_value = np.full((228, 304, 4), 255, np.uint8)
        card = place_card((776, 550, 'a', 'chest', '#fff', False), 24, 800, 600, cards)
        _, left, top, _ = card
        self.assertLess(left + 304, 776)
        self.assertLess(top + 228, 600)
        with patch.object(game_window, '_layer', return_value=True) as draw:
            box = (100, 0, 800, 600)
            layer.draw(box, self.markers, 24, card)
            self.assertTrue(layer.pixels[top, left].all())
            layer.draw(box, self.markers, 24, card)
            draw.assert_called_once()
            layer.draw(box, self.markers, 24)
            self.assertFalse(layer.pixels[top, left].any())
            self.assertTrue(layer.pixels[100, 100, 3])
            self.assertTrue(layer.pixels[150, 110, 3])
