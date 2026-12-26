"""大地图识别、前台窗口切换及点位筛选。仅截取目标窗口的可见客户区。"""
import ctypes
import json
from pathlib import Path
import threading
import time
import traceback

import cv2
import mss
import numpy as np

import game_window as win
from map_tracking import MapIndex, MapTracker, View
from marker_detail import DetailCards


def visible_markers(view, points, width, height):
    result = []
    for lat, lng, mid, kind, color, done in points:
        x, y = view.project(lat, lng)
        if width * 0.035 < x < width * 0.965 and height * 0.075 < y < height * 0.92:
            result.append((round(x), round(y), mid, kind, color, done))
    return result


def hit_test(pos, markers, radius):
    if pos is None:
        return None
    x, y = pos
    best, nearest = radius ** 2, None
    for px, py, mid, *_ in markers:
        distance = (px - x) ** 2 + (py - y) ** 2
        if distance <= best:
            nearest, best = mid, distance
    return nearest


class MapInput:
    """单击在松开时确认。拖动时用光标预估位移，停止后交还画面定位。"""

    def __init__(self):
        self.selected = self.origin = self.anchor = self.prediction = None
        self.dragging = False
        self.ready = False
        self.released = 0
        self.hover = self.preview = self.dismissed = None
        self.hover_since = 0
        self.raw_down = False

    def sample(self, pos, down, edges, markers, size, view, captured, now):
        # 两帧之间完成的短按也要按顺序处理。按钮按住时不依赖异步查询权限。
        for pressed, point in edges:
            self.raw_down = pressed
            self.update(point, pressed, markers, size, view, captured, now)
        down = self.raw_down or (down and not edges)
        view = self.update(pos, down, markers, size, view, captured, now)
        mid = hit_test(pos, markers, size * 0.56) if pos and not self.dragging else None
        if mid != self.hover or down:
            self.hover_since = now
            self.hover = mid
            if mid != self.dismissed:
                self.dismissed = None
        # 悬停只预览，单击后固定。再次点同一处收起，要移开才能再次预览。
        self.preview = mid if (not down and self.selected is None and mid != self.dismissed
                               and now - self.hover_since >= 0.35) else None
        return view

    def update(self, pos, down, markers, size, view, captured, now):
        if not down:
            self.ready = True
        if not self.ready or pos is None:
            return view
        if down and self.origin is None:
            self.origin = self.anchor = self.last_pos = pos
            self.start = self.last_move = now
            self.base = view
            self.pressed = hit_test(pos, markers, size * 0.56)
            self.prediction = None
        if self.origin is not None:
            if pos != self.last_pos:
                self.last_move, self.last_pos = now, pos
            dx, dy = pos[0] - self.origin[0], pos[1] - self.origin[1]
            if dx*dx + dy*dy > max(5, size // 5) ** 2:
                self.dragging = True
            if self.dragging:
                self.selected = None
                # 光标停下、碰到地图边界或同时缩放后，以实测画面为准。
                if captured > self.last_move + 0.04 or abs(view.scale / self.base.scale - 1) > 0.025:
                    self.anchor, self.base = pos, view
                self.prediction = View(self.base.scale, self.base.left + pos[0] - self.anchor[0],
                                       self.base.top + pos[1] - self.anchor[1])
            if not down:
                if not self.dragging and now - self.start < 0.65:
                    self.selected = self.pressed if self.pressed != self.selected else None
                    self.dismissed = None if self.selected else self.pressed
                self.released = now
                self.origin, self.dragging = None, False
        # 等待松手后的第一帧，避免画面从预测位置跳回拖动前。
        if not down and (captured >= self.released or now - self.released > 0.085):
            self.prediction = None
        return self.prediction or view


def place_card(marker, size, width, height, cards):
    x, y, mid, _, color, _ = marker
    scale = min(1.8, max(1, round(height / 1080, 1)))
    bitmap = cards.render(mid, color, scale)
    h, w = bitmap.shape[:2]
    gap = size // 2 + 9
    left = x + gap if x + gap + w <= width - 8 else x - gap - w
    return mid, max(8, left), max(8, min(y - h // 2, height - h - 8)), bitmap


class Overlay:
    def __init__(self, db_path, tile_path, minimize, saved, cache_dir):
        self.db = json.loads(Path(db_path).read_text(encoding='utf-8'))
        self.cards = DetailCards(cache_dir, self.db)
        self.tile_path = tile_path
        self.minimize = minimize
        self.enabled = saved.get("overlay", True)
        self.bound = None
        self.request = self.sample = self.card_rect = None
        self.dragging = False
        self.tracking_status = "等待大地图"
        self.status = "等待游戏窗口"
        self.last_match = ""
        self.shown = None
        self.palette = {}
        self.stop = threading.Event()
        self.configure(saved.get("app", {}))

    def configure(self, app):
        region = app.get('region')
        if region not in self.db['regions']:
            region = next(iter(self.db['regions']))
        enabled = app.get('enabled') or {}
        collected = app.get('collected') or {}
        points = []
        for mid, lat, lng, key, area in self.db['markers']:
            if area != region or not enabled.get(key, self.db['types'][key]['on']):
                continue
            done = bool(collected.get(mid))
            if app.get('hideCollected') and done:
                continue
            kind = 'chest' if key.startswith('crate') else 'aurylene' if key == 'aurylene' else 'dot'
            points.append((lat, lng, mid, kind, self.palette.get(key, '#ffd354'), done))
        points.sort(key=lambda p: (not p[5], p[3] != 'dot', p[3] == 'chest'))
        self.selection = region, points

    def bind(self):
        # 手动绑定只在本次运行有效，重复按键恢复自动判定。
        current = win.foreground()
        self.bound = None if current == self.bound else current

    def nearest(self):
        shown = self.shown
        pos = win.cursor()
        if not self.enabled or not shown or not pos:
            return None
        target, box, markers, size = shown
        if win.foreground() != target or win.client_box(target[0]) != box:
            return None
        x, y = pos[0] - box[0], pos[1] - box[1]
        return hit_test((x, y), markers, max(14, size * 0.7))

    def _index(self, region):
        # 仅请求含有点位的区域，复用桌面地图缓存。
        coords = sorted({(int(lng // 200), int(-lat // 200))
                         for _, lat, lng, _, area in self.db['markers'] if area == region})
        tiles = []
        for x, y in coords:
            if self.stop.is_set() or region != self.selection[0] or not self.enabled:
                return None
            try:
                tiles.append(self.tile_path(f'clips/{region}/0/{x}_{y}.webp'))
            except OSError:
                continue
        return MapIndex(tiles)

    def _find_target(self):
        if not self.enabled:
            return None
        current = win.foreground()
        if self.bound and win.identity(self.bound[0]) != self.bound:
            self.bound = None
        if current and (current == self.bound if self.bound else win.is_game(current[0])):
            return current
        return None

    def _hide(self, window, message):
        window.listen(False)
        window.hide()
        self.card_rect = self.shown = None
        self.dragging = False
        self.status = message

    def run(self):
        cv2.setNumThreads(4)
        ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        window = win.MarkerWindow()
        worker = threading.Thread(target=self._watch, name='map-vision', daemon=True)
        try:
            worker.start()
            self._loop(window)
        except Exception as exc:
            self.status = f"图层启动失败 · {exc}"
            traceback.print_exc()
        finally:
            self.stop.set()
            window.close()
            worker.join(timeout=1)

    def _watch(self):
        """识别单独运行。始终只发布最近一帧，慢帧不会在绘制线程排队。"""
        ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        tracker = indexed = previous = None
        try:
            with mss.MSS() as capture:
                while not self.stop.is_set():
                    try:
                        region = self.selection[0]
                        if self.enabled and indexed != region:
                            self.tracking_status = "正在准备识别底图…"
                            index = self._index(region)
                            if index is None:
                                continue
                            if tracker:
                                tracker.close()
                            tracker = MapTracker(index)
                            indexed = region
                            self.tracking_status = "等待大地图"
                        request = self.request
                        if request is None or not self.enabled or request[2] != indexed:
                            self.stop.wait(0.04)
                            continue
                        target, box, _ = request
                        if request is not previous:
                            tracker.reset()
                            previous = request
                        if win.foreground() != target or win.client_box(target[0]) != box:
                            self.stop.wait(0.025)
                            continue
                        left, top, width, height = box
                        start = time.monotonic()
                        image = np.asarray(capture.grab((left, top, left + width, top + height)))
                        # 详情卡片本身也包含地图纹理，禁止用它来判断大地图是否打开。
                        mask = self.card_rect
                        if mask:
                            x, y, w, h = mask
                            image[y:y+h, x:x+w] = 0
                        view = tracker.locate(image)
                        if self.request is not request:
                            continue
                        locked = self.sample is not None and self.sample[0] is request
                        self.tracking_status = "未识别到大地图" if view is None else "已对齐"
                        self.sample = (request, view, start) if view else None
                        if view is None:
                            if not locked:
                                self.stop.wait(0.16)
                        else:
                            interval = 1 / 60 if self.dragging else 1 / 35
                            time.sleep(max(0, interval - (time.monotonic() - start)))
                    except Exception as exc:
                        self.sample = None
                        self.tracking_status = f"识别失败 · {exc}"
                        traceback.print_exc()
                        self.stop.wait(1)
        except Exception as exc:
            self.tracking_status = f"截取画面失败 · {exc}"
            traceback.print_exc()
        finally:
            self.sample = None
            if tracker:
                tracker.close()

    def _loop(self, window):
        gesture = MapInput()
        last_view = last_points = None
        markers = []
        while not self.stop.is_set():
            edges = window.pump()
            try:
                start = time.monotonic()
                region, points = self.selection
                target = self._find_target()
                box = win.client_box(target[0]) if target else None
                if not box or not points:
                    self.request = None
                    message = "等待已绑定窗口" if self.bound else "等待游戏窗口"
                    self._hide(window, message if points else "请先勾选点位类型")
                    self.stop.wait(0.1)
                    continue
                if self.request != (target, box, region):
                    self._hide(window, "等待大地图")
                    self.minimize()
                    # 使用对象身份区分两次切换到同一窗口的请求，拒绝旧画面。
                    self.request = (target, box, region)
                    gesture = MapInput()
                sample = self.sample
                if sample is None or sample[0] is not self.request or start - sample[2] > 0.35:
                    self._hide(window, self.tracking_status)
                    gesture = MapInput()
                    self.stop.wait(0.015)
                    continue

                _, view, captured = sample
                left, top, width, height = box
                size = max(20, min(48, round(height / 43)))
                window.listen(True)
                cursor = win.cursor()
                pos = (cursor[0] - left, cursor[1] - top) if cursor else None
                events = [(down, (x - left, y - top)) for down, (x, y) in edges]
                view = gesture.sample(pos, win.left_down(), events, markers, size, view, captured, start)
                self.dragging = gesture.dragging
                if last_view != view or last_points is not points:
                    markers = visible_markers(view, points, width, height)
                    last_view, last_points = view, points
                card = None
                detail = gesture.selected or gesture.preview
                if detail:
                    marker = next((m for m in markers if m[2] == detail), None)
                    if marker:
                        card = place_card(marker, size, width, height, self.cards)
                    else:
                        gesture.selected = None
                self.card_rect = (card[1], card[2], card[3].shape[1], card[3].shape[0]) if card else None
                window.draw(box, markers, size, card)
                self.shown = (target, box, markers, size)
                self.status = f"已对齐 · {len(markers)} 个点位"
                self.last_match = time.strftime('%H:%M:%S') + f" · {len(markers)} 个点位"
                # 鼠标检测与绘制不再等待下一帧截图或底图匹配。
                time.sleep(max(0, 1 / 120 - (time.monotonic() - start)))
            except Exception as exc:
                self.request = None
                self._hide(window, f"绘制失败 · {exc}")
                traceback.print_exc()
                self.stop.wait(1)
