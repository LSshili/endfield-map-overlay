"""缩放、坐标轴、重复纹理与 HUD 遮挡。仅使用合成的本地测试纹理。"""
from pathlib import Path
import tempfile
import unittest

import cv2
import numpy as np

from navigation import Destination, MiniFix, MiniTracker, guide_pixels


class MiniTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        rng = np.random.default_rng(3921)
        tile = np.zeros((500, 500, 3), np.uint8)
        tile[:] = (112, 149, 96)
        for x, y, r, tone in rng.integers([0, 0, 4, 65], [500, 500, 24, 238], size=(450, 4)):
            cv2.circle(tile, (int(x), int(y)), int(r), (int(tone),)*3, -1, cv2.LINE_AA)
        self.tile = tile
        self.path = self.folder / '1_2.webp'
        self.path.write_bytes(cv2.imencode('.webp', tile, [cv2.IMWRITE_WEBP_QUALITY, 101])[1].tobytes())
        self.tracker = MiniTracker(self.folder)

    def frame(self, x=250, y=250, height=1080, arrow=True):
        frame = np.zeros((1080, 1920, 4), np.uint8)
        region = frame[76:249, 76:249, :3]
        patch = self.tile[y-86:y+87, x-86:x+87].copy()
        if arrow:
            cv2.circle(patch, (86, 86), 10, (40, 215, 235), -1)
            cv2.fillConvexPoly(patch, np.int32([(80, 81), (92, 81), (86, 94)]), (255,)*3)
        region[:] = patch
        return cv2.resize(frame, (round(height*16/9), height), interpolation=cv2.INTER_AREA)

    def test_motion_and_scaling(self):
        for height, x, y in [(1080, 250, 250), (720, 265, 257), (1440, 249, 275)]:
            fix = self.tracker.locate(self.frame(x, y, height))
            self.assertIsNotNone(fix)
            self.assertAlmostEqual(fix.x, 200+x/2.5, delta=1)
            self.assertAlmostEqual(fix.y, 400+y/2.5, delta=1)
            self.assertEqual(fix.cx, round(height*.15))

    def test_no_line_for_missing_player_or_ambiguous_terrain(self):
        self.assertIsNone(self.tracker.locate(self.frame(arrow=False)))
        self.assertIsNone(self.tracker.locate(np.zeros((720, 1280, 4), np.uint8)))
        (self.folder / '2_2.webp').write_bytes(self.path.read_bytes())
        self.assertIsNone(self.tracker.locate(self.frame()))

    def test_directions_and_transparent_center(self):
        fix = MiniFix(310, 500, 162, 162, 86, .7)
        for dx, dy in [(12, 0), (-40, 35), (0, -240), (0, 0)]:
            goal = Destination('42', 'Valley_4', 310+dx, 500+dy, '目标')
            _, _, radius, vx, vy = fix.arrow(goal)
            self.assertEqual((np.sign(vx), np.sign(vy)), (np.sign(dx), np.sign(dy)))
            pixels = guide_pixels(radius, vx, vy)
            self.assertFalse(pixels[80:93, 80:93].any())
            self.assertGreater(pixels[:, :, 3].sum(), 0)
            self.assertTrue(np.all(pixels[:, :, :3] <= pixels[:, :, 3:]))
            self.assertFalse(pixels[0].any())
            if dy < 0:
                self.assertFalse(pixels[86:].any())
