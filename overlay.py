"""大地图识别、前台窗口切换及点位筛选。仅截取目标窗口的可见客户区。"""
import ctypes
from collections import deque
import json
from pathlib import Path
import threading
import time
from time import perf_counter
import traceback

import cv2
import mss
import numpy as np

import game_window as win
from map_tracking import MapIndex, MapTracker, View
from marker_detail import DetailCards, card_hit
from navigation import Destination, MiniTracker, guide_pixels
from scene_photos import ScenePhotos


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


class CameraMotion:
    """以相邻两帧的实测移动补偿采集延迟。仅在连续平移时使用。"""

    def __init__(self):
        self.previous = None
        self.dx = self.dy = 0
        self.steady = False
        self.history = deque(maxlen=40)
        self.cursor_at_capture = None
        self.matched_cursor = False

    def follow(self, view, captured, now, width, height, released=None, cursor=None):
        if cursor is not None:
            self.history.append((now, cursor))
        if self.previous is None:
            self.previous = view, captured
            return view
        last, stamp = self.previous
        if stamp != captured:
            self.previous = view, captured
            dt = captured - stamp
            zoom = view.scale / last.scale
            # 在视口中心测位移，消去小幅缩放引起的原点抖动。
            x = view.left - last.left + (zoom-1) * (width/2 - last.left)
            y = view.top - last.top + (zoom-1) * (height/2 - last.top)
            distance = (x*x + y*y) ** 0.5
            # 有些全屏游戏只允许读取指针位置。先确认画面与指针同向、等速，
            # 再用最新的鼠标位置补上截帧延迟，避免仅移动鼠标时带动地图。
            self.matched_cursor = False
            old = self.cursor_at_capture
            self.cursor_at_capture = None
            if cursor is not None:
                origin_time = captured - .014
                moment, anchor = min(self.history, key=lambda item: abs(item[0] - origin_time))
                if abs(moment - origin_time) < .009:
                    self.cursor_at_capture = anchor
                    if old and 1.5 < distance < width/5 and abs(zoom-1) < .006 and 0 < dt < .08:
                        dx, dy = anchor[0]-old[0], anchor[1]-old[1]
                        self.matched_cursor = (x*dx + y*dy > 0 and
                                               (dx-x)**2 + (dy-y)**2 < (.55*distance + 2)**2)
            if not (0.004 < dt < 0.090 and abs(zoom-1) < 0.006 and 1.5 < distance < width/5):
                self.dx = self.dy = 0
                self.steady = False
            else:
                # 单次跳动、反向和急停不外推。连续同向移动时才补偿相机惯性。
                vx, vy = x / dt, y / dt
                dot = vx*self.dx + vy*self.dy
                speed2 = max(vx*vx + vy*vy, self.dx*self.dx + self.dy*self.dy)
                self.steady = dot > 0.35 * speed2
                self.dx, self.dy = vx, vy
        # 松手后的第一、二帧可能仍是拖动中的旧画面，不能再叠加一段移动。
        if (now - captured > 0.07
                or (released is not None and captured - released < 0.055)):
            return view
        if self.matched_cursor and cursor:
            ax, ay = self.cursor_at_capture
            dx, dy = cursor[0]-ax, cursor[1]-ay
            if max(abs(dx), abs(dy)) < width*.055:
                return View(view.scale, view.left+dx, view.top+dy)
        if not self.steady:
            return view
        lead = min(0.032, max(0, now - captured + 0.005),
                   42 / max(abs(self.dx), abs(self.dy)))
        return View(view.scale, view.left + self.dx*lead, view.top + self.dy*lead)


class DragAxis:
    """分别跟随横、纵轴，底图到达边界后仅锁住受限的方向。"""

    def __init__(self, value, pointer, now):
        self.offset = value - pointer
        self.reference = value, pointer, now
        self.blocked = 0
        self.last = pointer

    def observe(self, value, old_pointer, captured, size):
        previous, start, stamp = self.reference
        if abs(value - previous) > 1.5:
            if self.blocked:
                self.offset = value - old_pointer
            self.blocked = 0
            self.reference = value, old_pointer, captured
        elif captured - stamp > 0.045 and abs(old_pointer - start) >= 7:
            self.blocked = 1 if old_pointer > start else -1
        if abs(value - (old_pointer + self.offset)) > size * 1.5:
            self.offset = value - old_pointer

    def follow(self, value, pointer, now):
        if self.blocked:
            if (pointer - self.last) * self.blocked < 0:
                # 已经反向拖回可移动范围，不必等下一次画面定位。
                self.blocked = 0
                self.reference = value, self.last, now
            else:
                self.offset = value - pointer
        self.last = pointer
        return self.offset + pointer


class MapInput:
    """图标直接收按下消息。地图空白处区分普通单击和拖动。"""

    def __init__(self, toggle_collected=None, navigate=None):
        self.toggle_collected = toggle_collected
        self.navigate = navigate
        self.last_collection = None
        self.selected = self.origin = self.prediction = None
        self.dragging = False
        self.ready = False
        self.released = 0
        self.drag_released = None
        self.hover = self.preview = self.dismissed = None
        self.hover_since = 0
        self.raw_down = False
        self.card_rect = None
        self.page = self.count = 0
        self.last_scene = None
        self.history = deque(maxlen=60)
        self.checked = 0
        self.native_until = self.last_click = -1
        self.card_origin = None

    def select(self, mid):
        self.card_origin = None
        self.selected = mid if mid != self.selected else None
        self.dismissed = None if self.selected else mid
        self.page = self.count = 0
        self.last_scene = None

    def advance(self):
        if self.count > 1:
            self.page = (self.page + 1) % self.count

    def dismiss_if_panned(self, view, size):
        # 游戏屏蔽鼠标按键状态时，仍可按实测地图位置判断是否开始拖动。
        if not self.selected:
            return
        if self.card_origin is None:
            self.card_origin = view
            return
        old = self.card_origin
        if (abs(view.scale / old.scale - 1) > .008 or
                max(abs(view.left-old.left), abs(view.top-old.top)) > max(size, 24)):
            self.select(None)
            self.preview = None

    def _reset_axes(self, pos, view, now):
        self.scale = view.scale
        self.x = DragAxis(view.left, pos[0], now)
        self.y = DragAxis(view.top, pos[1], now)

    def _drag(self, pos, view, size, captured, now):
        if captured > self.last_move + 0.04 or abs(view.scale / self.scale - 1) > 0.025:
            self._reset_axes(pos, view, now)
        elif captured != self.checked and captured > self.start:
            # 截取到的游戏帧大致对应上一显示帧。跳过时间差过大的鼠标样本。
            at = captured - 0.015
            stamp, old = min(self.history, key=lambda item: abs(item[0] - at))
            if abs(stamp - at) <= 0.012:
                self.x.observe(view.left, old[0], captured, size)
                self.y.observe(view.top, old[1], captured, size)
        self.checked = captured
        return View(self.scale, self.x.follow(view.left, pos[0], now),
                    self.y.follow(view.top, pos[1], now))

    def _inside_card(self, pos):
        return card_hit(self.card_rect, pos) if self.selected else None

    def _click(self, mid, action, now):
        if now - self.last_click < 0.045:  # 同一次物理点击可能同时产生原始输入和窗口消息。
            return
        self.last_click = now
        if action == 'collect':
            # 按钮可能盖在另一枚宝箱上。始终操作打开卡片时选中的点位。
            last = self.last_collection
            if self.selected and self.toggle_collected and not (
                    last and self.selected == last[0] and now - last[1] < 0.32):
                self.toggle_collected(self.selected)
                self.last_collection = self.selected, now
        elif action == 'navigate':
            if self.selected and self.navigate:
                self.navigate(self.selected)
        elif action == 'image' and self.count > 1:
            self.advance()
        elif action == 'close' or (action == 'image' and self.count == 1):
            self.select(None)
        elif action is None:
            self.select(mid)

    def sample(self, pos, down, edges, markers, size, view, captured, now, tap=None):
        if tap is not None:
            self._click(hit_test(tap, markers, max(16, size * 0.72)), self._inside_card(tap), now)
            self.origin = self.prediction = None
            self.raw_down = self.dragging = self.ready = False
            self.native_until = now + 0.05
        if now < self.native_until:
            self.preview = None
            self.hover_since = now
            return view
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
            self.origin = self.last_pos = pos
            self.start = self.last_move = now
            self._reset_axes(pos, view, now)
            self.history.clear()
            self.checked = captured
            self.on_card = self._inside_card(pos)
            self.pressed = hit_test(pos, markers, max(16, size * 0.72))
            self.prediction = None
        if self.origin is not None:
            self.history.append((now, pos))
            if pos != self.last_pos:
                self.last_move, self.last_pos = now, pos
            dx, dy = pos[0] - self.origin[0], pos[1] - self.origin[1]
            if dx*dx + dy*dy > max(4, size // 6) ** 2:
                self.dragging = True
            if self.dragging:
                self.selected = None
                self.last_scene = None
                self.prediction = self._drag(pos, view, size, captured, now)
            if not down:
                if self.dragging:
                    self.drag_released = now
                if not self.dragging and now - self.start < 0.65:
                    self._click(self.pressed, self.on_card, now)
                self.released = now
                self.origin, self.dragging = None, False
        # 等待松手后的第一帧，避免画面从预测位置跳回拖动前。
        if not down and (captured >= self.released or now - self.released > 0.085):
            self.prediction = None
        return self.prediction or view


def place_card(marker, size, width, height, cards, scene=None, navigating=False):
    x, y, mid, _, color, done = marker
    scale = min(1.8, max(1, round(height / 1080, 1)), (width-16)/488, (height-16)/390)
    bitmap = cards.render(mid, color, scale, scene, done, navigating)
    h, w = bitmap.shape[:2]
    gap = size // 2 + 9
    left = x + gap if x + gap + w <= width - 8 else x - gap - w
    top = y - h // 2
    if left < 8:
        left = x - w // 2
        top = y + gap if y + gap + h <= height-8 else y - gap - h
    return mid, max(8, min(left, width-w-8)), max(8, min(top, height-h-8)), bitmap


class Overlay:
    def __init__(self, db_path, tile_path, minimize, saved, cache_dir, toggle_collected=None):
        self.toggle_collected = toggle_collected
        self.db = json.loads(Path(db_path).read_text(encoding='utf-8'))
        self.cards = DetailCards(cache_dir, self.db)
        self.guide = self.destination = None
        self.photos = ScenePhotos(Path(db_path).with_name('scenes.json'), Path(cache_dir).parent / 'scenes')
        self.detail_key = threading.Event()
        self.tile_path = tile_path
        self.minimize = minimize
        self.enabled = saved.get("overlay", True)
        self.bound = None
        self.request = self.sample = self.card_rect = None
        self.dragging = self.moving = False
        self.cursor_until = 0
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
        destination = self.destination
        if destination and (destination.region != region or collected.get(destination.mid)
                            or not any(p[2] == destination.mid for p in points)):
            self.navigate(None)

    def navigate(self, mid):
        current = self.destination
        if mid is None or (current and current.mid == mid):
            self.guide = self.destination = None
            return False
        item = self.cards.markers.get(mid)
        if not item or item[4] != self.selection[0] or not self.enabled:
            return False
        _, lat, lng, key, region = item
        self.destination = Destination(mid, region, lng, -lat, self.db['types'][key]['name'])
        self.guide = None
        return True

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
        self.dragging = self.moving = False
        self.detail_key.clear()
        self.status = message

    def run(self):
        cv2.setNumThreads(4)
        ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        window = win.MarkerWindow()
        guide_window = win.MarkerWindow(pass_through=True)
        worker = threading.Thread(target=self._watch, name='map-vision', daemon=True)
        try:
            worker.start()
            self._loop(window, guide_window)
        except Exception as exc:
            self.status = f"图层启动失败 · {exc}"
            traceback.print_exc()
        finally:
            self.stop.set()
            guide_window.close()
            window.close()
            worker.join(timeout=1)

    def _watch(self):
        """识别单独运行。始终只发布最近一帧，慢帧不会在绘制线程排队。"""
        ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        tracker = indexed = previous = radar = None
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
                            radar = MiniTracker(self.cards.folder / region / '0')
                            indexed = region
                            self.tracking_status = "等待大地图"
                        request = self.request
                        if request is None or not self.enabled or request[2] != indexed:
                            if previous:
                                tracker.reset()
                                radar.reset()
                                previous = self.sample = self.guide = None
                            self.stop.wait(0.04)
                            continue
                        target, box, _ = request
                        if request is not previous:
                            tracker.reset()
                            radar.reset()
                            previous = request
                        if win.foreground() != target or win.client_box(target[0]) != box:
                            self.stop.wait(0.025)
                            continue
                        left, top, width, height = box
                        # Windows / Python 3.12 的 monotonic 可能以 15.6 ms 为单位跳变。
                        # 截帧和鼠标事件统一使用高分辨率计时，避免预测错用相邻帧。
                        start = perf_counter()
                        image = np.asarray(capture.grab((left, top, left + width, top + height)))
                        destination = self.destination
                        if destination and destination.region == region and tracker.previous is None:
                            fix = radar.locate(image)
                            if fix and self.request is request and self.destination is destination:
                                self.sample = None
                                self.guide = request, destination, fix, perf_counter()
                                self.tracking_status = f'小地图导航 · {destination.name}'
                                del image
                                self.stop.wait(max(0, .065 - (perf_counter() - start)))
                                continue
                        self.guide = None
                        # 详情卡片本身也包含地图纹理，禁止用它来判断大地图是否打开。
                        mask = self.card_rect
                        if mask:
                            x, y, w, h = mask
                            image[y:y+h, x:x+w] = 0
                        view = tracker.locate(image)
                        del image
                        if self.request is not request:
                            continue
                        locked = self.sample is not None and self.sample[0] is request
                        self.tracking_status = "未识别到大地图" if view is None else "已对齐"
                        # 拖动途中偶尔一帧失配时保留鼠标跟随，后续帧马上重新定位。
                        if view:
                            self.sample = (request, view, start)
                        elif not (locked and self.dragging and start - self.sample[2] < 0.14):
                            self.sample = None
                        if view is None:
                            if not locked:
                                self.stop.wait(0.065 if destination else 0.16)
                        else:
                            interval = 1 / 90 if self.dragging or self.moving or start < self.cursor_until else 1 / 42
                            time.sleep(max(0, interval - (perf_counter() - start)))
                    except Exception as exc:
                        self.sample = self.guide = None
                        self.tracking_status = f"识别失败 · {exc}"
                        traceback.print_exc()
                        self.stop.wait(1)
        except Exception as exc:
            self.tracking_status = f"截取画面失败 · {exc}"
            traceback.print_exc()
        finally:
            self.sample = self.guide = None
            if tracker:
                tracker.close()

    def _loop(self, window, guide_window):
        gesture = MapInput(self.toggle_collected, self.navigate)
        motion = CameraMotion()
        last_cursor = None
        last_view = last_points = None
        last_extent = None
        markers = []
        while not self.stop.is_set():
            try:
                edges = window.pump()
                start = perf_counter()
                region, points = self.selection
                target = self._find_target()
                box = win.client_box(target[0]) if target else None
                if not box or not points:
                    self.request = None
                    guide_window.hide()
                    message = "等待已绑定窗口" if self.bound else "等待游戏窗口"
                    self._hide(window, message if points else "请先勾选点位类型")
                    self.stop.wait(0.1)
                    continue
                if self.request != (target, box, region):
                    self._hide(window, "等待大地图")
                    self.minimize()
                    # 使用对象身份区分两次切换到同一窗口的请求，拒绝旧画面。
                    self.request = (target, box, region)
                    gesture = MapInput(self.toggle_collected, self.navigate)
                    motion = CameraMotion()
                guide = self.guide
                if (guide and guide[0] is self.request and guide[1] is self.destination
                        and start - guide[3] < .28):
                    if self.shown:
                        gesture = MapInput(self.toggle_collected, self.navigate)
                        motion = CameraMotion()
                    self._hide(window, self.tracking_status)
                    cx, cy, radius, dx, dy = guide[2].arrow(guide[1])
                    guide_window.draw_guide(box[0]+cx, box[1]+cy, guide_pixels(radius, dx, dy))
                    self.stop.wait(.016)
                    continue
                guide_window.hide()
                sample = self.sample
                max_age = 0.17 if self.dragging else 0.35
                if sample is None or sample[0] is not self.request or start - sample[2] > max_age:
                    self._hide(window, self.tracking_status)
                    gesture = MapInput(self.toggle_collected, self.navigate)
                    motion = CameraMotion()
                    self.stop.wait(0.015)
                    continue

                _, view, captured = sample
                left, top, width, height = box
                size = max(20, min(48, round(height / 43)))
                window.listen(True)
                cursor = win.cursor()
                if cursor != last_cursor:
                    self.cursor_until = start + .12
                    last_cursor = cursor
                pos = (cursor[0] - left, cursor[1] - top) if cursor else None
                events = [(down, (x - left, y - top)) for down, (x, y) in edges]
                tap = (window.tap[0] - left, window.tap[1] - top) if window.tap else None
                gesture.sample(pos, win.left_down(), events, markers, size, view, captured, start, tap)
                gesture.dismiss_if_panned(view, size)
                # 游戏内按钮可能刚刚更新了进度或隐藏了当前点位，同一帧刷新图标和按钮。
                if self.selection[0] == region:
                    points = self.selection[1]
                estimate = motion.follow(view, captured, start, width, height, gesture.drag_released, pos)
                self.dragging = gesture.dragging
                self.moving = bool(motion.dx or motion.dy)
                view = gesture.prediction or estimate
                if last_view != view or last_points is not points or last_extent != box:
                    markers = visible_markers(view, points, width, height)
                    last_view, last_points, last_extent = view, points, box
                card = None
                if self.detail_key.is_set():
                    self.detail_key.clear()
                    pointed = hit_test(pos, markers, max(14, size * 0.7))
                    if gesture.selected and gesture.count > 1 and pointed in (None, gesture.selected):
                        gesture.advance()
                    else:
                        gesture.select(pointed)
                detail = gesture.selected or gesture.preview
                if detail:
                    marker = next((m for m in markers if m[2] == detail), None)
                    if marker:
                        scene = self.photos.request(detail, gesture.page) if gesture.selected else None
                        if scene and scene.state == 'ready':
                            gesture.count = scene.count
                            gesture.page = scene.page
                            gesture.last_scene = scene
                        elif scene and gesture.last_scene:
                            scene = gesture.last_scene.waiting_for(gesture.page, scene.state)
                        target_point = self.destination
                        card = place_card(marker, size, width, height, self.cards, scene,
                                          bool(target_point and target_point.mid == detail))
                    else:
                        gesture.selected = None
                self.card_rect = (card[1], card[2], card[3].shape[1], card[3].shape[0]) if card else None
                gesture.card_rect = self.card_rect
                window.draw(box, markers, size, card)
                self.shown = (target, box, markers, size)
                self.status = f"已对齐 · {len(markers)} 个点位"
                self.last_match = time.strftime('%H:%M:%S') + f" · {len(markers)} 个点位"
                # 鼠标检测与绘制不再等待下一帧截图或底图匹配。
                interval = 1 / 240 if self.dragging or self.moving or gesture.origin else 1 / 120
                time.sleep(max(0, interval - (perf_counter() - start)))
            except Exception as exc:
                self.request = None
                guide_window.hide()
                self._hide(window, f"绘制失败 · {exc}")
                traceback.print_exc()
                self.stop.wait(1)
