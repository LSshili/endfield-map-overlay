"""将前台窗口中的大地图匹配到 Leaflet CRS.Simple 坐标。灰度帧仅在内存中处理。"""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
import time

import cv2
import numpy as np


@dataclass(frozen=True)
class View:
    scale: float
    left: float
    top: float

    def project(self, lat, lng):
        return self.left + lng * self.scale, self.top - lat * self.scale


def _features(sift, image):
    keys, desc = sift.detectAndCompute(image, None)
    if desc is None:
        return None, None
    # RootSIFT，减小底图与游戏的明暗、渲染差异。
    desc /= np.maximum(desc.sum(axis=1, keepdims=True), 1)
    np.sqrt(desc, out=desc)
    return np.float32([p.pt for p in keys]), desc


class MapIndex:
    """地图文件实际宽度与 Leaflet 的 200 像素瓦片宽度不同。"""

    def __init__(self, tiles):
        detector = cv2.SIFT_create(nfeatures=1800, contrastThreshold=0.025)
        coords, descriptors = [], []
        for filename in tiles:
            path = Path(filename)
            x, y = map(int, path.stem.split('_'))
            units = 200 / (2 ** int(path.parent.name))
            gray = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_GRAYSCALE)
            if gray is None:
                continue
            points, desc = _features(detector, gray)
            if desc is None:
                continue
            points = (points + 0.5) / np.float32(gray.shape[::-1])
            coords.append((points + np.float32([x, y])) * units)
            descriptors.append(desc)
        if not coords:
            raise ValueError("没有可识别的底图，请检查地图缓存或网络")
        self.world = np.concatenate(coords)
        self.search = cv2.FlannBasedMatcher(dict(algorithm=1, trees=4), dict(checks=48))
        self.search.add([np.concatenate(descriptors)])
        self.search.train()
        self.detector = cv2.SIFT_create(nfeatures=1800, contrastThreshold=0.025)

    def match(self, frame):
        points, desc = _features(self.detector, frame)
        if desc is None or len(points) < 10:
            return None
        pairs = self.search.knnMatch(desc, k=2)
        good = [a for a, b in pairs if a.distance < 0.78 * b.distance]
        if len(good) < 10:
            return None
        world = self.world[[m.trainIdx for m in good]]
        pixels = points[[m.queryIdx for m in good]]
        return _fit(world, pixels, frame.shape)


def _fit(world, pixels, shape):
    """排除局部相似图案、小地图和遮挡。大地图应保持正北朝上，等比缩放。"""
    if len(world) < 10:
        return None
    matrix, mask = cv2.estimateAffinePartial2D(
        world, pixels, method=cv2.RANSAC, ransacReprojThreshold=3, maxIters=1200)
    if matrix is None or mask.sum() < 10 or abs(matrix[1, 0]) > 0.035 * matrix[0, 0]:
        return None
    keep = mask.ravel().astype(bool)
    world, pixels = world[keep], pixels[keep]
    a, b = world.mean(axis=0), pixels.mean(axis=0)
    delta = world - a
    scale = float((delta * (pixels - b)).sum() / max(float((delta ** 2).sum()), 1e-6))
    if not 0.15 < scale < 45:
        return None
    offset = b - scale * a
    keep = np.linalg.norm(world * scale + offset - pixels, axis=1) < 3.0
    world, pixels = world[keep], pixels[keep]
    h, w = shape
    if len(pixels) < 10 or cv2.contourArea(cv2.convexHull(pixels)) < w * h * 0.018:
        return None
    if not np.any(np.all(np.abs(pixels / [w, h] - 0.5) < 0.33, axis=1)):
        return None
    return View(scale, *map(float, offset)), world, pixels


def _advance(previous, frame, result, estimate=None):
    """先粗估整张地图的位移，再用匹配过底图的特征点精确跟踪。"""
    if np.array_equal(previous, frame):
        return result
    _, world, points = result
    seed = None
    if estimate:
        # 后台校正可能落后多帧，借助当前的缩放和平移给出特征点的搜索起点。
        anchor = result[0]
        scale = estimate.scale / anchor.scale
        offset = np.float32([estimate.left - scale * anchor.left, estimate.top - scale * anchor.top])
        seed = points * scale + offset
        if abs(scale - 1) > 0.08:
            matrix = np.float32([[scale, 0, offset[0]], [0, scale, offset[1]]])
            previous = cv2.warpAffine(previous, matrix, frame.shape[::-1])
            points = seed.copy()
    else:
        # 大幅平移会超出局部光流的搜索范围。先用小图的相位相关估计位移。
        small = (160, 96)
        shift, confidence = cv2.phaseCorrelate(
            cv2.resize(previous, small).astype(np.float32),
            cv2.resize(frame, small).astype(np.float32))
        if confidence > 0.25:
            delta = np.float32(shift) * np.float32(frame.shape[::-1]) / np.float32(small)
            seed = points + delta
    moved, status, errors = cv2.calcOpticalFlowPyrLK(
        previous, frame, points, seed, winSize=(19, 19),
        maxLevel=1 if seed is not None else 3,
        flags=cv2.OPTFLOW_USE_INITIAL_FLOW if seed is not None else 0)
    keep = (status.ravel() == 1) & (errors.ravel() < 16)
    return _fit(world[keep], moved[keep], frame.shape)


class MapTracker:
    def __init__(self, index):
        self.index = index
        # SIFT 和 FLANN 始终由同一个线程使用，保证切换窗口后也没有并发调用。
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="map-match")
        self._pending = None
        self.reset()

    def reset(self):
        if self._pending:
            self._pending[1].cancel()
            self._pending = None
        self.previous = self._result = None
        self.verify_at = 0
        self._refresh_below = 0

    def close(self):
        self.reset()
        self._worker.shutdown(wait=False, cancel_futures=True)

    def _track(self, frame):
        now = time.monotonic()
        if self.previous is None or self.previous.shape != frame.shape:
            self.reset()
            match = self._worker.submit(self.index.match, frame).result()
            self.verify_at = time.monotonic() + 0.85
            if match is not None:
                self._refresh_below = len(match[1]) // 2
            return match

        # 周期校正在后台执行。用光流把校正结果推进到当前帧，避免拖动时跳回旧位置。
        result = _advance(self.previous, frame, self._result)
        if self._pending and self._pending[1].done():
            anchor, future = self._pending
            self._pending = None
            match = future.result()
            if match is not None:
                corrected = _advance(anchor, frame, match, result[0] if result else None)
                if corrected is not None and (result is None or len(corrected[1]) >= len(result[1]) // 2):
                    self._refresh_below = len(corrected[1]) // 2
                    return corrected
        if result is None or result is self._result or self._pending:
            return result
        # 连续放大或快速平移会使原有地标离开屏幕。丢失一半时提前补充匹配点。
        if now >= self.verify_at or len(result[1]) < self._refresh_below:
            self._pending = frame, self._worker.submit(self.index.match, frame)
            self.verify_at = now + 0.85
            self._refresh_below = len(result[1]) // 2
        return result

    def locate(self, image):
        """输入游戏客户区的 BGR(A) 或灰度图，返回客户区物理像素变换。"""
        height, width = image.shape[:2]
        # 避开两侧菜单、顶部标题与下方操作提示。
        x, y = int(width * 0.08), int(height * 0.09)
        frame = image[y:height-y, x:width-x]
        ratio = min(1.0, 900 / frame.shape[1], 650 / frame.shape[0])
        if ratio < 1:
            # 常用 1080p、1440p、4K 优先整倍数降采样，减少每帧处理 BGRA 的开销。
            ratio = 1 / round(1 / ratio) if ratio <= 2 / 3 else ratio
            frame = cv2.resize(frame, None, fx=ratio, fy=ratio, interpolation=cv2.INTER_LINEAR)
        if frame.ndim == 3:
            frame = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        elif ratio == 1:
            frame = frame.copy()
        result = self._track(frame)
        if result is None:
            # 失锁立即隐藏，下一帧再全局定位，关图时不让旧标记滞留。
            self.reset()
            return None
        self.previous, self._result = frame, result
        view = result[0]
        return View(view.scale / ratio, x + (view.left + 0.5) / ratio, y + (view.top + 0.5) / ratio)
