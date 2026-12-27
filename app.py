"""
终末地资源地图 · 桌面悬浮窗
- 本地 HTTP 服务：提供前端页面 + 地图瓦片代理(带磁盘缓存)
- pywebview 无边框置顶窗口
- 全局热键：
    Ctrl+Alt+M  显示 / 隐藏窗口
    Ctrl+Alt+T  切换鼠标穿透（穿透时点击会直接落到游戏上）
    Ctrl+Alt+↑/↓ 调整窗口不透明度
    Ctrl+Alt+O  开关游戏大地图标记
    Ctrl+Alt+B  绑定当前前台窗口，再按解除
    Ctrl+Alt+X  切换鼠标下的标记收集状态
    Ctrl+Alt+I  显示实景图或查看下一张
依靠屏幕图像定位，不注入游戏、不读写游戏内存。
"""
import ctypes
import json
import os
import re
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from ctypes import wintypes
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import webview

from overlay import Overlay

BASE = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
APP_DIR = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))
WEB_DIR = os.path.join(BASE, "web")
CACHE_DIR = os.path.join(APP_DIR, "cache", "tiles")
USER_FILE = os.path.join(APP_DIR, "user_data.json")
TILE_HOST = "https://opendfieldmap.cn"
TITLE = "终末地资源地图"

# ---------------------------------------------------------------- HTTP 服务


def tile_path(rel):
    if not re.fullmatch(r"(?:clips/\w+|satellite/\w+/light)/\d+/-?\d+_-?\d+\.webp", rel):
        raise ValueError("无效的地图瓦片")
    local = os.path.join(CACHE_DIR, *rel.split('/'))
    if os.path.isfile(local):
        return local
    miss = local + ".404"
    if os.path.isfile(miss):
        raise FileNotFoundError(rel)
    os.makedirs(os.path.dirname(local), exist_ok=True)
    req = urllib.request.Request(f"{TILE_HOST}/{rel}", headers={"User-Agent": "EndfieldMapOverlay/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=8) as response:
            data = response.read()
            if data[:4] != b'RIFF' or data[8:12] != b'WEBP':
                raise OSError('底图格式不正确')
    except urllib.error.HTTPError as e:
        if e.code == 404:
            open(miss, "w").close()
            raise FileNotFoundError(rel) from e
        raise
    # 识别线程和浏览器可以同时取同一张图，不让读者看到写了一半的文件。
    with tempfile.NamedTemporaryFile(dir=os.path.dirname(local), delete=False) as tmp:
        tmp.write(data)
    try:
        os.replace(tmp.name, local)
    finally:
        if os.path.exists(tmp.name):
            os.remove(tmp.name)
    return local


class Handler(SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def end_headers(self):
        self.send_header("Cache-Control", "no-cache" if not self.path.startswith("/tiles/") else "max-age=604800")
        super().end_headers()

    def do_GET(self):
        if self.path.startswith('/scene/'):
            return self.serve_scene()
        if self.path.startswith("/tiles/"):
            return self.serve_tile()
        return super().do_GET()

    def serve_scene(self):
        match = re.fullmatch(r'/scene/([0-9]{1,20})/([0-7])', self.path)
        if not match or self.headers.get('X-Map-Scene') != '1' or not self.server.photos:
            return self.send_error(404)
        scene = self.server.photos.request(match[1], int(match[2]))
        self.send_response(200)
        self.send_header('Content-Type', 'image/jpeg' if scene.image else 'text/plain')
        self.send_header('Content-Length', str(len(scene.image)))
        self.send_header('X-Scene-State', scene.state)
        self.send_header('X-Scene-Source', scene.source)
        self.send_header('X-Scene-Page', str(scene.page))
        self.send_header('X-Scene-Count', str(scene.count))
        self.end_headers()
        if scene.image:
            self.wfile.write(scene.image)

    def serve_tile(self):
        rel = self.path[len("/tiles/"):].split("?")[0]
        try:
            with open(tile_path(rel), "rb") as f:
                data = f.read()
        except ValueError:
            return self.send_error(400)
        except FileNotFoundError:
            return self.send_error(404)
        except OSError:
            return self.send_error(502)
        self.send_response(200)
        self.send_header("Content-Type", "image/webp")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def start_server(photos=None):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=WEB_DIR))
    srv.photos = photos
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv.server_address[1]


# ---------------------------------------------------------------- Win32 窗口控制
# 注意：所有窗口操作都直接走 Win32 API，而不是调用 pywebview 的窗口方法，
# 因为后者会跨线程 Invoke 到 UI 线程并持有 GIL，容易与 JS 桥接线程死锁。
user32 = ctypes.windll.user32
GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
LWA_ALPHA = 0x2
HWND_TOPMOST, HWND_NOTOPMOST = -1, -2
SWP_NOSIZE, SWP_NOMOVE, SWP_NOZORDER, SWP_NOACTIVATE = 0x1, 0x2, 0x4, 0x10
SW_HIDE, SW_SHOWNOACTIVATE, SW_MINIMIZE = 0, 4, 6
WM_CLOSE = 0x0010
user32.GetWindowLongW.restype = ctypes.c_long
user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
user32.SetLayeredWindowAttributes.argtypes = [wintypes.HWND, wintypes.COLORREF, ctypes.c_ubyte, wintypes.DWORD]
user32.FindWindowW.restype = wintypes.HWND
user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.IsIconic.argtypes = [wintypes.HWND]
user32.ShowWindowAsync.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetDpiForWindow.argtypes = [wintypes.HWND]
user32.SetForegroundWindow.argtypes = [wintypes.HWND]


class Api:
    def __init__(self):
        self._hwnd = None
        self._opacity = 1.0
        self._click_through = False
        self._visible = True
        self._lock = threading.RLock()
        self._revision = 0
        self._failed_keys = []
        self._overlay = Overlay(os.path.join(WEB_DIR, "data", "markers.json"), tile_path,
                                self._minimize_for_game, self.load_user(), CACHE_DIR, self._toggle_marker)

    # ---- 内部
    def _get_hwnd(self):
        if not self._hwnd:
            self._hwnd = user32.FindWindowW(None, TITLE)
        return self._hwnd

    def _minimize_for_game(self):
        hwnd = self._get_hwnd()
        if hwnd and self._visible and not user32.IsIconic(hwnd):
            user32.ShowWindowAsync(hwnd, 7)  # SW_SHOWMINNOACTIVE，不抢游戏焦点

    def _toggle_marker(self, mid=None):
        if mid is None:
            mid = self._overlay.nearest()
        if mid is None or mid not in self._overlay.cards.markers:
            return
        with self._lock:
            data = self.load_user()
            app = data.setdefault("app", {})
            collected = app.setdefault("collected", {})
            if collected.get(mid):
                del collected[mid]
            else:
                collected[mid] = 1
            self._save_user(data)
            self._revision += 1
            self._overlay.configure(app)

    def _apply_style(self):
        hwnd = self._get_hwnd()
        if not hwnd:
            return
        style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        need_layered = self._opacity < 0.999 or self._click_through
        style = (style | WS_EX_LAYERED) if need_layered else (style & ~WS_EX_LAYERED)
        style = (style | WS_EX_TRANSPARENT) if self._click_through else (style & ~WS_EX_TRANSPARENT)
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)
        if need_layered:
            user32.SetLayeredWindowAttributes(hwnd, 0, int(max(0.15, self._opacity) * 255), LWA_ALPHA)

    def window_rect(self):
        r = wintypes.RECT()
        if self._get_hwnd() and user32.GetWindowRect(self._hwnd, ctypes.byref(r)):
            return r.left, r.top, r.right - r.left, r.bottom - r.top
        return None

    # ---- 暴露给前端
    def load_user(self):
        try:
            with open(USER_FILE, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    def _save_user(self, data):
        with self._lock:
            tmp = USER_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(tmp, USER_FILE)
        return True

    def save_app(self, app, revision):
        with self._lock:
            data = self.load_user()
            # 网页最小化后定时器会降频，不能让旧进度覆盖游戏内按钮或热键的变更。
            if revision != self._revision:
                app['collected'] = data.get('app', {}).get('collected', {})
            data['app'] = app
            self._save_user(data)
            self._overlay.configure(app)

    def set_palette(self, colors):
        with self._lock:
            self._overlay.palette = colors
            self._overlay.configure(self.load_user().get("app", {}))

    def set_overlay(self, enabled):
        with self._lock:
            self._overlay.enabled = bool(enabled)
            if not self._overlay.enabled:
                self._overlay.navigate(None)
            data = self.load_user()
            data["overlay"] = self._overlay.enabled
            self._save_user(data)
            return self._overlay.enabled

    def unbind(self):
        self._overlay.bound = None

    def navigate(self, mid=None):
        with self._lock:
            return self._overlay.navigate(mid)

    def get_native_state(self, revision=-1):
        with self._lock:
            ov = self._overlay
            destination = ov.destination
            state = {"opacity": self._opacity, "clickThrough": self._click_through,
                     "overlay": ov.enabled, "tracking": ov.status, "bound": bool(ov.bound),
                     "destination": destination.mid if destination else "",
                     "destinationName": destination.name if destination else "",
                     "lastMatch": ov.last_match, "revision": self._revision, "failedKeys": self._failed_keys}
            if revision != self._revision:
                state["collected"] = self.load_user().get("app", {}).get("collected", {})
            return state

    def set_on_top(self, on):
        user32.SetWindowPos(self._get_hwnd(), HWND_TOPMOST if on else HWND_NOTOPMOST, 0, 0, 0, 0,
                            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
        return bool(on)

    def set_opacity(self, value):
        self._opacity = max(0.15, min(1.0, float(value)))
        self._apply_style()
        return self._opacity

    def set_click_through(self, on):
        self._click_through = bool(on)
        self._apply_style()
        return self._click_through

    def toggle_visible(self):
        if not self._visible or user32.IsIconic(self._get_hwnd()):
            self._visible = True
            user32.ShowWindowAsync(self._get_hwnd(), 9)
            user32.SetForegroundWindow(self._get_hwnd())
            return
        self._visible = not self._visible
        user32.ShowWindow(self._get_hwnd(), SW_SHOWNOACTIVATE if self._visible else SW_HIDE)

    def minimize(self):
        user32.ShowWindow(self._get_hwnd(), SW_MINIMIZE)

    def close(self):
        user32.PostMessageW(self._get_hwnd(), WM_CLOSE, 0, 0)

    def resize(self, w, h):
        user32.SetWindowPos(self._get_hwnd(), None, 0, 0, max(320, int(w)), max(240, int(h)),
                            SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE)

    def get_size(self):
        r = self.window_rect()
        return [r[2], r[3]] if r else [520, 680]


# ---------------------------------------------------------------- 全局热键
MOD_ALT, MOD_CONTROL, MOD_NOREPEAT = 0x1, 0x2, 0x4000
WM_HOTKEY = 0x0312
VK_M, VK_T, VK_UP, VK_DOWN = 0x4D, 0x54, 0x26, 0x28


def hotkey_loop(api: Api):
    mods = MOD_ALT | MOD_CONTROL | MOD_NOREPEAT
    keys = {1: VK_M, 2: VK_T, 3: VK_UP, 4: VK_DOWN, 5: ord("O"), 6: ord("B"), 7: ord("X"), 8: ord("I")}
    for hid, vk in keys.items():
        if not user32.RegisterHotKey(None, hid, mods if vk not in (VK_UP, VK_DOWN) else (MOD_ALT | MOD_CONTROL), vk):
            api._failed_keys.append({VK_UP: '↑', VK_DOWN: '↓'}.get(vk, chr(vk)))
    msg = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
        if msg.message != WM_HOTKEY:
            continue
        try:
            if msg.wParam == 1:
                api.toggle_visible()
            elif msg.wParam == 2:
                api.set_click_through(not api._click_through)
            elif msg.wParam == 3:
                api.set_opacity(api._opacity + 0.1)
            elif msg.wParam == 4:
                api.set_opacity(api._opacity - 0.1)
            elif msg.wParam == 5:
                api.set_overlay(not api._overlay.enabled)
            elif msg.wParam == 6:
                api._overlay.bind()
            elif msg.wParam == 7:
                api._toggle_marker()
            elif msg.wParam == 8 and api._overlay.shown:
                api._overlay.detail_key.set()
        except Exception as e:
            print("hotkey error:", e)


def main():
    # 重复双击时调出原窗口，避免两套图层和快捷键同时运行。
    existing = user32.FindWindowW(None, TITLE)
    if existing:
        user32.ShowWindowAsync(existing, 9)
        user32.SetForegroundWindow(existing)
        return
    api = Api()
    port = start_server(api._overlay.photos)
    saved = api.load_user().get("window", {})
    win = webview.create_window(
        TITLE,
        f"http://127.0.0.1:{port}/index.html?desktop=1",
        js_api=api,
        width=saved.get("w", 520),
        height=saved.get("h", 680),
        x=saved.get("x"),
        y=saved.get("y"),
        frameless=True,
        easy_drag=False,
        on_top=True,
        resizable=True,
        min_size=(320, 240),
        background_color="#14161a",
    )

    def on_shown():
        hwnd = api._get_hwnd()
        # WebView 创建无边框窗口时会扣除一次系统边框。按实际客户区恢复，
        # 避免每次重启都把较小的宽高再次写入存档。
        if saved.get('w') and saved.get('h') and hwnd:
            scale = user32.GetDpiForWindow(hwnd) / 96 or 1
            api.resize(round(saved['w'] * scale), round(saved['h'] * scale))
        threading.Thread(target=hotkey_loop, args=(api,), daemon=True).start()
        threading.Thread(target=api._overlay.run, name="map-overlay", daemon=True).start()

    def on_closing():
        api._overlay.stop.set()
        try:
            rect = api.window_rect()
            if rect and rect[2] > 0 and not user32.IsIconic(api._get_hwnd()):
                scale = user32.GetDpiForWindow(api._get_hwnd()) / 96 or 1
                data = api.load_user()
                data["window"] = {"x": int(rect[0] / scale), "y": int(rect[1] / scale),
                                  "w": int(rect[2] / scale), "h": int(rect[3] / scale)}
                api._save_user(data)
        except Exception:
            pass

    win.events.shown += on_shown
    win.events.closing += on_closing
    webview.start(private_mode=True, debug="--debug" in sys.argv)


if __name__ == "__main__":
    main()
