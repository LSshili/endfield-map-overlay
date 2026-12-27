"""按点击异步读取公开点位图片，桌面地图与游戏图层共用缓存。"""
from collections import OrderedDict
from dataclasses import dataclass, replace
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import subprocess
import threading
import time
from urllib.parse import urlsplit
import urllib.request

from PIL import Image, ImageOps


@dataclass(frozen=True)
class Scene:
    state: str
    source: str = ''
    page: int = 0
    count: int = 0
    image: bytes = b''
    requested: int = 0

    def waiting_for(self, page, state):
        """翻页期间保留同一个点位的前图，加载失败也能继续切换。"""
        return replace(self, state=state, requested=page)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _open(request, timeout):
    return urllib.request.build_opener(_NoRedirect()).open(request, timeout=timeout)


def _get(url):
    # 使用系统自带的 HTTPS 客户端。无 Cookie、无登录、无外部配置，不跟随重定向。
    exe = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32' / 'curl.exe'
    if exe.is_file():
        return subprocess.run(
            [str(exe), '-q', '-fsS', '--proto', '=https', '--connect-timeout', '4',
             '--max-time', '12', '--max-filesize', '12582912', '--globoff', url],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True, timeout=15,
            creationflags=subprocess.CREATE_NO_WINDOW).stdout
    with _open(url, timeout=10) as response:
        return response.read(12 * 1024 * 1024)


def _photo_url(url, source):
    if not isinstance(url, str):
        return False
    parsed = urlsplit(url)
    if parsed.scheme != 'https' or not parsed.path.lower().endswith(('.webp', '.jpg', '.jpeg', '.png')):
        return False
    if source == 'gs':
        return bool(re.fullmatch(r'img[0-9]+[a-z]?\.gamersky\.com', parsed.netloc))
    return source == 'et' and parsed.netloc == 'endfieldtools.dev' and parsed.path.startswith('/uploads/comments/')


def _gamersky(number):
    req = urllib.request.Request('https://mapapi.gamersky.com/landmark/getLandmark',
                                 json.dumps({'landmarkId': number}).encode(),
                                 headers={'Content-Type': 'application/json'})
    with _open(req, timeout=5) as response:
        point = json.loads(response.read(1024 * 1024))['landmark']
    if point['id'] != number:
        raise ValueError("点位编号不匹配")
    images = []
    for item in sorted(point.get('landmarkMetas') or [], key=lambda m: m.get('orderIndex') or 0):
        url = item.get('imageUrl') or ''
        if url.startswith('//'):
            url = 'https:' + url
        if item.get('type') == 2 and _photo_url(url, 'gs'):
            images.append(url.replace('/tiny_', '/origin_').replace('/small_', '/origin_'))
    return list(dict.fromkeys(images))[:8]


def _endfieldtools(entity):
    if not re.fullmatch(r'[a-zA-Z0-9_]+', entity):
        raise ValueError("无效的点位编号")
    data = json.loads(_get('https://endfieldtools.dev/api/cache/v1/comments?entityType=poi'
                           f'&entityId={entity}&limit=20&offset=0'))
    if not isinstance(data, list):
        raise ValueError("无法读取图片列表")
    urls = [entry['screenshot_url'] for entry in data
            if entry.get('entity_type') == 'poi' and entry.get('entity_id') == entity
            and not entry.get('parent_comment_id')
            and _photo_url(entry.get('screenshot_url'), 'et')]
    return list(dict.fromkeys(urls))[:8]


def _jpeg(raw):
    with Image.open(BytesIO(raw), formats=('JPEG', 'WEBP', 'PNG')) as im:
        if im.width * im.height > 32_000_000 or min(im.size) < 96:
            raise ValueError("图片尺寸异常")
        im.thumbnail((1600, 1000), Image.Resampling.LANCZOS)
        result = BytesIO()
        ImageOps.exif_transpose(im).convert('RGB').save(result, 'JPEG', quality=91)
        return result.getvalue()


def _save(path, data):
    try:
        path.parent.mkdir(exist_ok=True, parents=True)
        temp = path.with_suffix(path.suffix + '.part')
        temp.write_bytes(data)
        temp.replace(path)
    except OSError:
        pass  # 缓存目录不可写时仍可在内存中显示。


def _photo_path(folder, url):
    # 文件名跟随实际图片，不能因为来源切换或重新排序而读到其他页。
    return folder / (sha256(url.encode()).hexdigest()[:20] + '.jpg')


def _cached_photo(path):
    try:
        if path.stat().st_size <= 4 * 1024 * 1024:
            data = path.read_bytes()
            with Image.open(BytesIO(data), formats=('JPEG',)) as im:
                if max(im.size) <= 1600:
                    im.load()
                    return data
    except (OSError, ValueError, Image.DecompressionBombError):
        pass
    return None


class ScenePhotos:
    """一次只下载用户点开的那一张，快速换点时跳过已过时的排队请求。"""
    def __init__(self, index_path, folder):
        path = Path(index_path)
        self.index = json.loads(path.read_bytes()) if path.is_file() else {}
        self.folder = Path(folder)
        self.lock = threading.Lock()
        self.recent = OrderedDict()
        self.inflight = set()
        self.waiting = OrderedDict()

    def request(self, mid, page=0):
        key = mid, page
        if mid not in self.index or not 0 <= page < 8:
            return Scene('missing')
        with self.lock:
            if key in self.recent:
                scene, expires = self.recent[key]
                if time.monotonic() < expires:
                    self.recent.move_to_end(key)
                    return scene
                del self.recent[key]
            if key not in self.inflight:
                self.waiting[key] = None
                self.waiting.move_to_end(key)
                while len(self.waiting) > 2:
                    self.waiting.popitem(last=False)
                self._start()
        return Scene('loading')

    def _start(self):
        for key in reversed(self.waiting):
            if len(self.inflight) == 2:
                return
            if all(item[0] != key[0] for item in self.inflight):
                del self.waiting[key]
                self.inflight.add(key)
                threading.Thread(target=self._load, args=key, name='scene-photo', daemon=True).start()
                return

    def _load(self, mid, page):
        try:
            scene = self._read(mid, page)
        except Exception:
            scene = Scene('offline')
        ttl = {'offline': 15, 'missing': 1800, 'ready': 86400}[scene.state]
        with self.lock:
            self.recent[mid, page] = scene, time.monotonic() + ttl
            while len(self.recent) > 20:
                self.recent.popitem(last=False)
            self.inflight.discard((mid, page))
            self._start()

    def _read(self, mid, page):
        folder = self.folder / mid
        manifest = folder / 'source.json'
        prefix, landmark = self.index[mid]
        try:
            meta = json.loads(manifest.read_bytes())
            urls, source = meta['urls'], meta['source']
            valid = (meta.get('ref', self.index[mid]) == self.index[mid]
                     and isinstance(urls, list) and 0 < len(urls) <= 8
                     and all(_photo_url(url, source) for url in urls))
        except (OSError, KeyError, TypeError, ValueError):
            valid = False
        if valid:
            if page >= len(urls):
                return Scene('missing')
            data = _cached_photo(_photo_path(folder, urls[page]))
            if not data and 'ref' not in meta:
                data = _cached_photo(folder / f'{page}.jpg')
            if data:
                return Scene('ready', source, page, len(urls), data)
            # 翻页时保持图集不变。某一页暂时不可用时仍可继续看其余图片。
            return self._download(folder, source, urls, page)
        # 按位置核对过的游民星空点位优先。没有配图时按原始 ID 查找社区实景。
        prefix, landmark = self.index[mid]
        failed = False
        for source in ('gs', 'et'):
            if not (landmark if source == 'gs' else prefix):
                continue
            try:
                urls = _gamersky(landmark) if source == 'gs' else _endfieldtools(f'{prefix}_{mid}')
                if urls:
                    if page >= len(urls):
                        return Scene('missing')
                    scene = self._download(folder, source, urls, page)
                    _save(manifest, json.dumps({'source': source, 'urls': urls,
                                                'ref': self.index[mid]}).encode())
                    return scene
            except Exception:
                failed = True
        return Scene('offline' if failed else 'missing')

    def _download(self, folder, source, urls, page):
        url = urls[page]
        if not _photo_url(url, source):
            raise ValueError('不支持的图片来源')
        photo = _jpeg(_get(url))
        _save(_photo_path(folder, url), photo)
        return Scene('ready', source, page, len(urls), photo)
