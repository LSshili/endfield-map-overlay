"""Win32 前台客户区与独立透明图层。所有图层窗口操作均在创建它的线程内。"""
import ctypes as ct
from ctypes import wintypes as w
from functools import lru_cache
import os
import re

import numpy as np
from PIL import Image, ImageDraw


user = ct.WinDLL('user32', use_last_error=True)
gdi = ct.WinDLL('gdi32', use_last_error=True)


def _bind(dll, name, result, *args):
    fn = getattr(dll, name)
    fn.argtypes, fn.restype = args, result
    return fn


_foreground = _bind(user, 'GetForegroundWindow', w.HWND)
_pid = _bind(user, 'GetWindowThreadProcessId', w.DWORD, w.HWND, w.LPDWORD)
_title = _bind(user, 'GetWindowTextW', ct.c_int, w.HWND, w.LPWSTR, ct.c_int)
_class = _bind(user, 'GetClassNameW', ct.c_int, w.HWND, w.LPWSTR, ct.c_int)
_client = _bind(user, 'GetClientRect', w.BOOL, w.HWND, w.LPRECT)
_to_screen = _bind(user, 'ClientToScreen', w.BOOL, w.HWND, w.LPPOINT)
_minimized = _bind(user, 'IsIconic', w.BOOL, w.HWND)
_is_window = _bind(user, 'IsWindow', w.BOOL, w.HWND)
_key_state = _bind(user, 'GetAsyncKeyState', ct.c_short, ct.c_int)
_create = _bind(user, 'CreateWindowExW', w.HWND, w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD,
                ct.c_int, ct.c_int, ct.c_int, ct.c_int, w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID)
_destroy = _bind(user, 'DestroyWindow', w.BOOL, w.HWND)
_show = _bind(user, 'ShowWindow', w.BOOL, w.HWND, ct.c_int)
_position = _bind(user, 'SetWindowPos', w.BOOL, w.HWND, w.HWND, ct.c_int, ct.c_int,
                  ct.c_int, ct.c_int, w.UINT)
_layer = _bind(user, 'UpdateLayeredWindow', w.BOOL, w.HWND, w.HDC, w.LPPOINT,
               ct.POINTER(w.SIZE), w.HDC, w.LPPOINT, w.COLORREF, w.LPVOID, w.DWORD)
_dc = _bind(gdi, 'CreateCompatibleDC', w.HDC, w.HDC)
_dib = _bind(gdi, 'CreateDIBSection', w.HBITMAP, w.HDC, w.LPVOID, w.UINT,
             ct.POINTER(w.LPVOID), w.HANDLE, w.DWORD)
_select = _bind(gdi, 'SelectObject', w.HGDIOBJ, w.HDC, w.HGDIOBJ)
_delete = _bind(gdi, 'DeleteObject', w.BOOL, w.HGDIOBJ)
_delete_dc = _bind(gdi, 'DeleteDC', w.BOOL, w.HDC)

GAME_TITLE = re.compile(
    r'^(?:(?:明日方舟|Arknights|アークナイツ|명일방주)\s*[:：\-]?\s*)?'
    r'(?:终末地|終末地|Endfield|エンドフィールド|엔드필드)$', re.I)


def identity(hwnd):
    pid = w.DWORD()
    if hwnd and _is_window(hwnd) and _pid(hwnd, ct.byref(pid)) and pid.value != os.getpid():
        return hwnd, pid.value
    return None


def foreground():
    return identity(_foreground())


def is_game(hwnd):
    title, cls = ct.create_unicode_buffer(256), ct.create_unicode_buffer(100)
    _title(hwnd, title, len(title))
    _class(hwnd, cls, len(cls))
    name = title.value.strip()
    if GAME_TITLE.fullmatch(name):
        return True
    return cls.value == "UnityWndClass" and any(
        key in name.lower() for key in ('终末地', '終末地', 'endfield', 'エンドフィールド', '엔드필드'))


def client_box(hwnd):
    rect, origin = w.RECT(), w.POINT()
    if (_minimized(hwnd) or not _client(hwnd, ct.byref(rect)) or
            not _to_screen(hwnd, ct.byref(origin)) or rect.right < 480 or rect.bottom < 300):
        return None
    return origin.x, origin.y, rect.right, rect.bottom


def cursor():
    pos = w.POINT()
    if user.GetCursorPos(ct.byref(pos)):
        return pos.x, pos.y


def left_down():
    # 只观察当前按钮状态。透明窗口不截获、模拟或转发游戏输入。
    return bool(_key_state(1) & 0x8000)


class _Device(ct.Structure):
    _fields_ = [('page', w.WORD), ('usage', w.WORD), ('flags', w.DWORD), ('target', w.HWND)]


class _RawHeader(ct.Structure):
    _fields_ = [('kind', w.DWORD), ('bytes', w.DWORD), ('device', w.HANDLE), ('param', w.WPARAM)]


class _MousePacket(ct.Structure):
    _fields_ = [('header', _RawHeader), ('flags', w.WORD), ('padding', w.WORD),
                ('changes', w.WORD), ('data', w.WORD), ('buttons', w.DWORD),
                ('dx', w.LONG), ('dy', w.LONG), ('extra', w.DWORD)]


_register = _bind(user, 'RegisterRawInputDevices', w.BOOL, ct.POINTER(_Device), w.UINT, w.UINT)
_read_packet = _bind(user, 'GetRawInputData', w.UINT, w.HANDLE, w.UINT, w.LPVOID,
                     ct.POINTER(w.UINT), w.UINT)
_dispatch = _bind(user, 'DispatchMessageW', ct.c_ssize_t, ct.POINTER(w.MSG))


def _mouse_edge(handle):
    packet = _MousePacket()
    size = w.UINT(ct.sizeof(packet))
    count = _read_packet(handle, 0x10000003, ct.byref(packet), ct.byref(size), ct.sizeof(_RawHeader))
    if count != ct.sizeof(packet) or packet.header.kind != 0:
        return None
    if packet.changes & 2:
        return False
    if packet.changes & 1:
        return True
    return None


@lru_cache(maxsize=256)
def sprite(kind, color, done, size):
    """预绘独立图标，转成 UpdateLayeredWindow 使用的预乘 BGRA。"""
    im = Image.new('RGBA', (96, 96))
    draw = ImageDraw.Draw(im)
    ink, edge = '#10151c', '#fff9da'
    if done:
        draw.ellipse((15, 15, 81, 81), fill='#30363cbb', outline='#bcc2c6ca', width=4)
        draw.line([(30, 49), (42, 62), (66, 34)], fill='#f5f5f5dd', width=8)
    elif kind == 'chest':
        draw.rounded_rectangle((4, 12, 92, 84), radius=15, fill=ink, outline=edge, width=4)
        draw.rounded_rectangle((13, 21, 83, 75), radius=7, fill=color)
        draw.line((11, 44, 85, 44), fill=ink, width=7)
        draw.rounded_rectangle((36, 35, 60, 59), radius=4, fill=ink)
        draw.rectangle((44, 42, 52, 51), fill='white')
        draw.line((22, 26, 73, 26), fill='#ffffffbd', width=3)
    elif kind == 'aurylene':
        draw.polygon([(48, 1), (88, 48), (48, 95), (8, 48)], fill=ink, outline=edge, width=4)
        draw.polygon([(48, 14), (76, 48), (48, 82), (20, 48)], fill=color)
        draw.polygon([(48, 31), (60, 48), (48, 65), (36, 48)], fill='white')
    else:
        draw.ellipse((17, 17, 79, 79), fill=ink, outline='white', width=4)
        draw.ellipse((27, 27, 69, 69), fill=color)
    rgba = np.asarray(im.resize((size, size), Image.Resampling.LANCZOS))
    bgra = rgba[..., [2, 1, 0, 3]].copy()
    bgra[:, :, :3] = (bgra[:, :, :3].astype(np.uint16) * bgra[:, :, 3:] + 127) // 255
    return bgra.view(np.uint32).reshape(size, size), bgra[:, :, 3] > 0


class MarkerWindow:
    def __init__(self):
        # WS_EX_LAYERED | TRANSPARENT | TOOLWINDOW | NOACTIVATE | TOPMOST, WS_POPUP
        self.hwnd = _create(0x080800A8, 'STATIC', '资源点图层', 0x80000000,
                            0, 0, 1, 1, None, None, None, None)
        if not self.hwnd:
            raise ct.WinError(ct.get_last_error())
        self.dc = _dc(None)
        self.bitmap = self.pixels = self.last = None
        self.visible = False
        self.listening = False

    def listen(self, active):
        # 仅大地图可见时订阅鼠标。保留常规输入，游戏仍正常接收拖动和点击。
        if active == self.listening:
            return
        device = _Device(1, 2, 0x100 if active else 1, self.hwnd if active else None)
        if _register(ct.byref(device), 1, ct.sizeof(device)):
            self.listening = active

    def _release(self):
        if self.bitmap:
            self.pixels = None
            _select(self.dc, self.old)
            _delete(self.bitmap)
            self.bitmap = None

    def _resize(self, width, height):
        self._release()
        info = (w.DWORD * 10)(40, width, -height, (32 << 16) | 1)
        bits = w.LPVOID()
        self.bitmap = _dib(self.dc, info, 0, ct.byref(bits), None, 0)
        if not self.bitmap:
            raise ct.WinError(ct.get_last_error())
        self.old = _select(self.dc, self.bitmap)
        raw = (ct.c_ubyte * (width * height * 4)).from_address(bits.value)
        self.pixels = np.ctypeslib.as_array(raw).reshape(height, width, 4)

    def draw(self, box, markers, size, card=None):
        if not markers:
            self.hide()
            return
        snapshot = box, markers, size, card[:3] if card else None
        if self.visible and snapshot == self.last:
            return
        left, top, width, height = box
        if self.pixels is None or self.pixels.shape[:2] != (height, width):
            self._resize(width, height)
        # 以 32 位像素为单位写入透明位图，减小密集点位平移时的复制开销。
        surface = self.pixels.view(np.uint32).reshape(height, width)
        surface.fill(0)
        for x, y, _, kind, color, done in markers:
            icon, mask = sprite(kind, color, done, size)
            x, y = x - size // 2, y - size // 2
            if 0 <= x <= width - size and 0 <= y <= height - size:
                np.copyto(surface[y:y+size, x:x+size], icon, where=mask)
        if card:
            _, x, y, bitmap = card
            h, w_ = bitmap.shape[:2]
            dest = self.pixels[y:y+h, x:x+w_]
            np.copyto(dest, bitmap, where=bitmap[:, :, 3:] > 0)
        blend = (ct.c_ubyte * 4)(0, 0, 255, 1)
        if not _layer(self.hwnd, None, w.POINT(left, top), w.SIZE(width, height),
                      self.dc, w.POINT(0, 0), 0, blend, 2):
            raise ct.WinError(ct.get_last_error())
        if not self.visible:
            # SWP_NOMOVE | NOSIZE | NOACTIVATE | SHOWWINDOW
            _position(self.hwnd, -1, 0, 0, 0, 0, 0x53)
            self.visible = True
        self.last = snapshot

    def hide(self):
        if self.visible:
            _show(self.hwnd, 0)
            self.visible = False

    def pump(self):
        edges = []
        msg = w.MSG()
        while user.PeekMessageW(ct.byref(msg), None, 0, 0, 1):
            if self.listening and msg.message == 0xFF:  # WM_INPUT
                down = _mouse_edge(msg.lParam)
                if down is not None:
                    edges.append((down, (msg.pt.x, msg.pt.y)))
            user.TranslateMessage(ct.byref(msg))
            _dispatch(ct.byref(msg))
        return edges

    def close(self):
        self.listen(False)
        self._release()
        _delete_dc(self.dc)
        _destroy(self.hwnd)
