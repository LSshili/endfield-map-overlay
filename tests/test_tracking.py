"""用临时生成的纹理测试匹配和跟踪。无需联网、游戏或屏幕截图。"""
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from map_tracking import MapIndex, MapTracker


class TrackingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        generator = np.random.default_rng(42)
        cls.tile = np.full((500, 500), 120, np.uint8)
        for x, y, radius, tone in generator.integers((0, 0, 2, 0), (500, 500, 16, 255), size=(800, 4)):
            cv2.circle(cls.tile, (int(x), int(y)), int(radius), int(tone), -1, cv2.LINE_AA)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, '0', '1_3.png')
            path.parent.mkdir()
            path.write_bytes(cv2.imencode('.png', cls.tile)[1].tobytes())
            cls.index = MapIndex([path])

    def setUp(self):
        self.tracker = MapTracker(self.index)
        self.addCleanup(self.tracker.close)

    def frame(self, dx=0, dy=0, zoom=1):
        # 底图中心位于 CRS.Simple 的 [lat, lng] = [-700, 300]。
        matrix = cv2.getRotationMatrix2D((249.5, 249.5), 0, 2.4 * zoom)
        matrix[:, 2] += [350 + dx, 110 + dy]
        view = cv2.warpAffine(self.tile, matrix, (1200, 720))
        return cv2.cvtColor(view, cv2.COLOR_GRAY2BGRA)

    def assert_view(self, dx=0, dy=0, zoom=1):
        result = self.tracker.locate(self.frame(dx, dy, zoom))
        self.assertIsNotNone(result)
        self.assertAlmostEqual(result.scale, 6 * zoom, delta=0.05)
        np.testing.assert_allclose(result.project(-700, 300), (600 + dx, 360 + dy), atol=2)

    def test_pan_zoom_close_and_reopen(self):
        self.assert_view()
        self.assert_view(330, -42)
        self.assert_view(-80, 12)
        self.assert_view(-80, 12, 1.08)
        with patch.object(self.index, 'match', side_effect=AssertionError("关图应立即失锁")):
            self.assertIsNone(self.tracker.locate(np.zeros_like(self.frame())))
        self.assert_view(12, 30, 0.8)

    def test_slow_verification_does_not_block_or_rewind(self):
        self.assert_view()
        started, release = Event(), Event()
        original = self.index.match

        def slow_match(frame):
            started.set()
            self.assertTrue(release.wait(3))
            return original(frame)

        with patch.object(self.index, 'match', slow_match):
            self.tracker.verify_at = 0
            try:
                self.assert_view(30)
                self.assertTrue(started.wait(1))
                self.assert_view(100)
            finally:
                release.set()
            self.tracker._pending[1].result(timeout=3)
            self.assert_view(180)

    def test_static_frames_and_reset(self):
        self.assert_view()
        with patch.object(self.index, 'match', wraps=self.index.match) as match:
            self.tracker.verify_at = 0
            self.assert_view()
            self.assertIsNone(self.tracker._pending)
            self.tracker.reset()
            self.assert_view()
            self.assertEqual(match.call_count, 1)


if __name__ == '__main__':
    unittest.main()
