"""用左上角小地图的道路和地貌匹配底图，在圆内绘制目标方位。"""
from dataclasses import dataclass
from functools import lru_cache
from math import hypot
from pathlib import Path
import time

import cv2
import numpy as np


@dataclass(frozen=True)
class Destination:
    mid: str
    region: str
    x: float
    y: float
    name: str


@dataclass(frozen=True)
class MiniFix:
    x: float
    y: float
    cx: int
    cy: int
    radius: int
    confidence: float

    def arrow(self, destination):
        # 地图坐标和屏幕坐标均为向右、向下递增。超出视野时只画到圆的内沿。
        dx, dy = destination.x - self.x, destination.y - self.y
        factor = self.radius / max(34.5, hypot(dx, dy))
        return self.cx, self.cy, self.radius, round(dx*factor), round(dy*factor)


def _channels(image):
    b, g, r = cv2.split(image.astype(np.float32))
    gray = (r + g + g + b) * 0.25
    edges = cv2.GaussianBlur(gray, (0, 0), .65) - cv2.GaussianBlur(gray, (0, 0), 3)
    # 滤掉半透明界面、游戏光照造成的亮度变化，保留道路、山体和草地的差异。
    structure = np.clip(edges * 2 + 128, 70, 186).astype(np.uint8)
    terrain = np.clip(((g-r) + .5*(g-b)) * 2 + 32, 26, 142).astype(np.uint8)
    return structure, terrain


def _atlas(folder):
    tiles = []
    for path in Path(folder).glob('*.webp'):
        try:
            x, y = map(int, path.stem.split('_'))
        except ValueError:
            continue
        tiles.append((x, y, path))
    if not tiles:
        raise FileNotFoundError('未缓存导航底图')
    x0 = min(t[0] for t in tiles)
    y0 = min(t[1] for t in tiles)
    w = max(t[0] for t in tiles) - x0 + 1
    h = max(t[1] for t in tiles) - y0 + 1
    out = np.zeros((h*200+80, w*200+80, 3), np.uint8)
    for x, y, path in tiles:
        tile = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
        if tile is not None:
            i, j = (x-x0)*200+40, (y-y0)*200+40
            out[j:j+200, i:i+200] = cv2.resize(tile, (200, 200), interpolation=cv2.INTER_AREA)
    return _channels(out), (x0*200-40, y0*200-40)


_Y, _X = np.ogrid[-34:35, -34:35]
_R2 = _Y**2 + _X**2


def _read_radar(image):
    """默认 HUD 的中心和半径按客户区高度缩放。缺少玩家三角标时跳过全图匹配。"""
    height, width = image.shape[:2]
    cx = cy = round(height * .15)
    radius = round(height * .080)
    if radius < 25 or cx+radius >= width or cy+radius >= height:
        return None
    crop = image[cy-radius:cy+radius+1, cx-radius:cx+radius+1, :3]
    mini = cv2.resize(crop, (69, 69), interpolation=cv2.INTER_AREA)
    b, g, r = cv2.split(mini.astype(np.int16))
    center = _R2 <= 25
    white = center & (np.minimum(np.minimum(b, g), r) > 195)
    yellow = center & (r-b > 29) & (g-b > 18) & (r > 140)
    if white.sum() < 5 or yellow.sum() < 5:
        return None
    # 排除玩家标、设施图标、圆周与本工具的青色方向线。
    mask = (_R2 < 31**2) & (_R2 > 6**2) & (b-r < 45) & (r-b < 38)
    if mask.sum() < 1700:
        return None
    return cx, cy, radius, mini, mask


class MiniTracker:
    """首次全区检索，随后只在上一帧附近匹配。弱匹配或多解时不发布方向。"""
    def __init__(self, folder):
        self.folder = folder
        self.atlas = None
        self.previous = None
        self.next_search = 0
        self.misses = 0

    def reset(self):
        self.previous = None
        self.next_search = self.misses = 0

    def locate(self, image):
        radar = _read_radar(image)
        if radar is None:
            return None
        cx, cy, radius, mini, mask = radar
        now = time.perf_counter()
        if self.previous is None and now < self.next_search:
            return None
        if self.atlas is None:
            self.atlas, self.origin = _atlas(self.folder)
        h, w = self.atlas[0].shape
        if self.previous is None:
            left, right, top, bottom = 0, w, 0, h
            self.next_search = now + .55
        else:
            x, y = self.previous
            left, right = max(x-58, 0), min(x+59, w)
            top, bottom = max(y-58, 0), min(y+59, h)
        texture, color = _channels(mini)
        if texture[mask].std() < 4:
            return None
        weight = .35 if color[mask].std() > 9 else .08
        result = None
        for atlas, sample, importance in zip(self.atlas, (texture, color), (1-weight, weight)):
            sample[~mask] = round(float(sample[mask].mean()))
            similarity = cv2.matchTemplate(atlas[top:bottom, left:right], sample, cv2.TM_CCOEFF_NORMED)
            score = importance * similarity
            result = score if result is None else result + score
        _, peak, _, (i, j) = cv2.minMaxLoc(result)
        result[max(0, j-10):j+11, max(0, i-10):i+11] = -1
        second = cv2.minMaxLoc(result)[1]
        if peak < (.24 if self.previous else .29) or peak-second < .055:
            self.misses += 1
            if self.misses >= 3:
                self.previous = None
            return None
        x, y = left+i+34, top+j+34
        self.previous = (x, y)
        self.misses = 0
        return MiniFix(x+self.origin[0]+.5, y+self.origin[1]+.5, cx, cy, radius, peak)


@lru_cache(maxsize=96)
def guide_pixels(radius, dx, dy):
    """预乘 BGRA。留出小地图中心的玩家三角标，箭头始终落在地图内。"""
    side = radius*2+1
    pixels = np.zeros((side, side, 4), np.uint8)
    center = np.float32([radius, radius])
    delta = np.float32([dx, dy])
    distance = hypot(dx, dy)
    unit = delta / max(distance, 1)
    norm = np.float32([-unit[1], unit[0]])
    ink, accent = (30, 28, 12, 255), (241, 248, 41, 255)
    thickness = max(2, round(radius*.038))
    ring = max(4, round(radius*.078))
    point = lambda p: tuple(np.rint(p).astype(int))
    if distance < radius*.24:
        # 已经进入目标附近。用圆环围住中心，不盖住玩家指针。
        for color, t in ((ink, thickness+3), (accent, thickness)):
            cv2.circle(pixels, point(center), round(radius*.24), color, t, cv2.LINE_AA)
        return pixels
    tip = center + unit * min(distance, radius*.91)
    start = center + unit * (radius*.17)
    base = tip - unit * min(radius*.16, distance*.32)
    head = np.int32([base+norm*ring, tip, base-norm*ring])
    for color, t in ((ink, thickness+3), (accent, thickness)):
        cv2.line(pixels, point(start), point(tip), color, t, cv2.LINE_AA)
        cv2.polylines(pixels, [head], False, color, t, cv2.LINE_AA)
    return pixels
