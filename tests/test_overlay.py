import unittest
from unittest.mock import Mock, patch

import numpy as np

import game_window
from map_tracking import View
from overlay import MapInput, hit_test, place_card, visible_markers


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
