"""用临时瓦片检查地图拼接、坐标、文字回退与预乘图层。"""
from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw

from marker_detail import DetailCards
from scene_photos import Scene


class CardTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        root = Path(work.name)
        self.level = root / 'clips' / 'Valley_4' / '0'
        self.level.mkdir(parents=True)
        self.cards = DetailCards(root, {
            'regions': {'Valley_4': {'name': '四号谷地'}},
            'types': {'crate_iii': {'name': '储藏箱·高级'}},
            'markers': [['42', -599.98, 400.25, 'crate_iii', 'Valley_4']],
        })

    def test_position_at_intersection(self):
        for name, color in [('1_2', 'red'), ('2_2', 'green'), ('1_3', 'blue'), ('2_3', 'yellow')]:
            Image.new('RGB', (500, 500), color).save(self.level / f'{name}.webp', lossless=True)
        card = self.cards.render('42', '#f2c94c', 1.25)
        self.assertEqual(card.shape, (285, 380, 4))
        self.assertTrue(card.flags.c_contiguous)
        self.assertTrue(np.all(card[:, :, :3] <= card[:, :, 3:]))
        np.testing.assert_equal(card[90, 70], [0, 0, 255, 255])
        np.testing.assert_equal(card[90, 290], [0, 128, 0, 255])
        np.testing.assert_equal(card[200, 70], [255, 0, 0, 255])
        np.testing.assert_equal(card[200, 290], [0, 255, 255, 255])
        np.testing.assert_equal(card[141, 190], [76, 201, 242, 255])
        self.assertIs(card, self.cards.render('42', '#f2c94c', 1.25))

    def test_broken_tile_keeps_text(self):
        (self.level / '2_2.webp').write_bytes(b'incomplete')
        with patch.object(ImageDraw.ImageDraw, 'text') as draw_text:
            card = self.cards.render('42', '#f2c94c')
        self.assertEqual(card.shape, (90, 304, 4))
        self.assertEqual([call.args[1] for call in draw_text.call_args_list],
                         ['四号谷地', '储藏箱·高级', '地图坐标', 'X', '400.25', 'Y', '599.98'])

    def test_real_image_card_stays_put_between_pages(self):
        images = []
        for i, (size, color) in enumerate([((640, 360), 'blue'), ((220, 420), 'red')]):
            buf = BytesIO()
            Image.new('RGB', size, color).save(buf, 'PNG')
            images.append(Scene('ready', 'gs', i, 2, buf.getvalue()))
        first = self.cards.render('42', '#f2c94c', scene=images[0])
        waiting = self.cards.render('42', '#f2c94c', scene=images[0].waiting_for(1, 'loading'))
        second = self.cards.render('42', '#f2c94c', scene=images[1])
        self.assertEqual(first.shape, (377, 488, 4))
        self.assertEqual(first.shape, second.shape)
        np.testing.assert_array_equal(first[:310], waiting[:310])
        np.testing.assert_array_equal(first[171, 244], (255, 0, 0, 255))
        np.testing.assert_array_equal(second[171, 244], (0, 0, 255, 255))


if __name__ == '__main__':
    unittest.main()
