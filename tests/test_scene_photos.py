"""用临时数据验证图片来源、请求合并与离线缓存，不访问任何外部站点。"""
from io import BytesIO
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from PIL import Image

import scene_photos as photos


GS = 'https://img1.gamersky.com/upimg/users/scene.jpg'
ET = 'https://endfieldtools.dev/uploads/comments/scene.webp'


class PhotoTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.index = root / 'scenes.json'
        self.index.write_text(json.dumps({'42': ['map01', 987], '17': ['map01', 0]}))
        self.cache = root / 'cache'
        self.photos = photos.ScenePhotos(self.index, self.cache)
        im = BytesIO()
        Image.new('RGB', (320, 240), (48, 130, 201)).save(im, 'PNG')
        self.raw = im.getvalue()

    def wait(self, page=0, mid='42'):
        until = time.perf_counter() + 3
        while time.perf_counter() < until:
            scene = self.photos.request(mid, page)
            if scene.state != 'loading':
                return scene
            time.sleep(.003)
        self.fail('请求未完成')

    def test_async_coalescing_and_warm_cache(self):
        started, finish = threading.Event(), threading.Event()

        def slow(number):
            started.set()
            if not finish.wait(2):
                raise TimeoutError
            return [GS]

        with patch.object(photos, '_gamersky', side_effect=slow) as fetch, \
                patch.object(photos, '_get', return_value=self.raw) as get:
            try:
                self.assertEqual(self.photos.request('42').state, 'loading')
                self.assertTrue(started.wait(1))
                for _ in range(15):
                    self.assertEqual(self.photos.request('42').state, 'loading')
            finally:
                finish.set()
            scene = self.wait()
            fetch.assert_called_once_with(987)
            get.assert_called_once_with(GS)
            self.assertEqual((scene.state, scene.source, scene.count), ('ready', 'gs', 1))
            self.assertEqual(Image.open(BytesIO(scene.image)).format, 'JPEG')
        self.photos = photos.ScenePhotos(self.index, self.cache)
        with patch.object(photos, '_get', side_effect=OSError) as get, \
                patch.object(photos, '_gamersky', side_effect=OSError) as fetch:
            self.assertEqual(self.wait(), scene)
            get.assert_not_called()
            fetch.assert_not_called()

    def test_exact_id_fallback_and_broken_second_page(self):
        with patch.object(photos, '_gamersky', return_value=[]) as gs, \
                patch.object(photos, '_endfieldtools', return_value=[ET, ET+'2.jpg']) as et, \
                patch.object(photos, '_get', side_effect=[self.raw, OSError('offline')]):
            scene = self.wait()
            self.assertEqual((scene.source, scene.page, scene.count), ('et', 0, 2))
            self.assertEqual(self.wait(1).state, 'offline')
            self.assertEqual(self.wait(2).state, 'missing')
            self.assertEqual(self.wait(), scene)
            et.assert_called_once_with('map01_42')
            gs.assert_called_once_with(987)

    def test_invalid_or_missing_source_does_not_trigger_download(self):
        with patch.object(photos, '_get') as get, \
                patch.object(photos, '_endfieldtools', return_value=[]) as et:
            self.assertEqual(self.photos.request('../17').state, 'missing')
            self.assertEqual(self.photos.request('17', -1).state, 'missing')
            self.assertEqual(self.wait(mid='17').state, 'missing')
            et.assert_called_once_with('map01_17')
            get.assert_not_called()
        for url in ('http://img1.gamersky.com/test.jpg', 'https://example.org/test.png',
                    'https://endfieldtools.dev/user.png', GS + '.html', ET.replace('.dev', '.dev.example')):
            self.assertFalse(photos._photo_url(url, 'gs') or photos._photo_url(url, 'et'))

    def test_bad_cache_redownloads_only_the_damaged_page(self):
        with patch.object(photos, '_gamersky', return_value=[GS]), \
                patch.object(photos, '_get', return_value=self.raw) as get:
            first = self.wait()
            self.assertEqual(first.state, 'ready')
            next((self.cache / '42').glob('*.jpg')).write_bytes(b'incomplete')
            self.photos = photos.ScenePhotos(self.index, self.cache)
            self.assertEqual(self.wait(), first)
            self.assertEqual(get.call_count, 2)

    def test_image_list_only_includes_main_pictures(self):
        point = {'entity_type': 'poi', 'entity_id': 'map01_42'}
        comments = [dict(point, screenshot_url=ET), dict(point, screenshot_url=ET),
                    dict(point, screenshot_url=ET+'2.png', parent_comment_id=1),
                    dict(point, screenshot_url=ET+'3.png', entity_id='map01_43'),
                    dict(point, screenshot_url=None), dict(point, screenshot_url=GS)]
        with patch.object(photos, '_get', return_value=json.dumps(comments).encode()):
            self.assertEqual(photos._endfieldtools('map01_42'), [ET])
        landmark = {'id': 987, 'landmarkMetas': [
            {'type': 2, 'imageUrl': GS.replace('/scene', '/tiny_scene'), 'orderIndex': 2},
            {'type': 2, 'imageUrl': GS, 'orderIndex': 1},
            {'type': 1, 'imageUrl': GS+'3.jpg'}]}
        with patch.object(photos, '_open', return_value=BytesIO(json.dumps({'landmark': landmark}).encode())):
            self.assertEqual(photos._gamersky(987), [GS, GS.replace('/scene', '/origin_scene')])
        with patch.object(photos, '_open', return_value=BytesIO(json.dumps({'landmark': landmark}).encode())):
            with self.assertRaises(ValueError):
                photos._gamersky(988)
