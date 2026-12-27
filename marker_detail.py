"""游戏内点位详情。局部地图只读取本地缓存，使用与桌面地图相同的平面坐标。"""
from functools import lru_cache
from io import BytesIO
from math import ceil, floor
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps


@lru_cache(maxsize=32)
def _font(size, bold=False):
    names = ('msyhbd.ttc', 'Dengb.ttf') if bold else ('msyh.ttc', 'Deng.ttf')
    for name in (*names, 'simhei.ttf', 'simsun.ttc', 'NotoSansCJK-Regular.ttc'):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


@lru_cache(maxsize=8)
def _tile(path):
    # 相邻点位通常共用底图。用与识别线程相同的解码器，兼容中文目录。
    data = np.frombuffer(path.read_bytes(), np.uint8)
    bgr = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if bgr is None:
        raise ValueError('底图损坏')
    return Image.fromarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))


def _preview(folder, x, y, size):
    """以点位为中心裁出宽 72 地图单位的局部图。优先用能覆盖整幅图的清晰瓦片。"""
    w, h = size
    bounds = x - 36, y - 36 * h / w, x + 36, y + 36 * h / w
    fallback = None
    for zoom in (2, 1, 0):
        span = 200 / 2 ** zoom
        level = folder / str(zoom)
        center = floor(x / span), floor(y / span)
        if not (level / f'{center[0]}_{center[1]}.webp').is_file():
            continue
        x0, y0, x1, y1 = (value / span for value in bounds)
        tiles = {(i, j): level / f'{i}_{j}.webp'
                 for i in range(floor(x0), ceil(x1)) for j in range(floor(y0), ceil(y1))}
        mosaic = None
        complete = True
        for (i, j), path in tiles.items():
            try:
                tile = _tile(path)
            except (OSError, ValueError, cv2.error):
                if (i, j) == center:
                    break
                complete = False
                continue
            if mosaic is None:
                tw, th = tile.size
                mosaic = Image.new('RGB', (tw * (ceil(x1) - floor(x0)), th * (ceil(y1) - floor(y0))),
                                   '#222831')
            mosaic.paste(tile, ((i - floor(x0)) * tw, (j - floor(y0)) * th))
        else:
            crop = ((x0 - floor(x0)) * tw, (y0 - floor(y0)) * th,
                    (x1 - floor(x0)) * tw, (y1 - floor(y0)) * th)
            preview = mosaic.resize(size, Image.Resampling.BILINEAR, box=crop)
            if complete:
                return preview
            if fallback is None:
                fallback = preview
    return fallback


def _target(draw, cx, cy, color, scale):
    """留出中心，避免盖住目标建筑。"""
    for stroke, width in (('#111820', 5), ('white', 2)):
        r = scale(10 + width / 2)
        draw.ellipse((cx-r, cy-r, cx+r, cy+r), outline=stroke, width=scale(width))
        for dx, dy in ((1, 0), (-1, 0), (0, -1), (0, 1)):
            draw.line([(cx + dx * scale(d), cy + dy * scale(d)) for d in (8, 17)],
                      fill=stroke, width=scale(width))
    r = scale(4)
    draw.ellipse((cx-r, cy-r, cx+r, cy+r), fill=color, outline='#111820', width=scale(1.5))


def card_buttons(width, height):
    """使用位图实际宽度计算点击区。图层缩放、移到屏幕另一侧时也保持一致。"""
    def px(value):
        return round(value * width / 488)

    return {
        'navigate': (width-px(170), px(6), width-px(49), px(38)),
        'collect': (width-px(150), height-px(66), width-px(12), height-px(32)),
        'close': (width-px(41), px(5), width-px(7), px(38)),
        'image': (px(12), px(44), width-px(12), height-px(72)),
    }


def card_hit(rect, pos):
    if rect is None or pos is None:
        return None
    left, top, width, height = rect
    x, y = pos[0] - left, pos[1] - top
    if not (0 <= x < width and 0 <= y < height):
        return None
    for name, (x0, y0, x1, y1) in card_buttons(width, height).items():
        if x0 <= x < x1 and y0 <= y < y1:
            return name
    return 'frame'


class DetailCards:
    def __init__(self, cache_dir, db):
        self.folder = Path(cache_dir) / 'clips'
        self.db = db
        self.markers = {m[0]: m for m in db['markers']}
        self.render = lru_cache(maxsize=16)(self.render)

    def render(self, mid, color, dpi_scale=1.0, scene=None, done=False, navigating=False):
        """返回预乘 BGRA 数组。相同参数复用只读结果，无需在拖动时重新绘制。"""
        _, lat, x, key, region = self.markers[str(mid)]
        y = -lat
        title = self.db['types'][key]['name']
        area = self.db['regions'][region]['name']

        def px(v):
            return round(v * dpi_scale)

        def box(*values):
            return tuple(map(px, values))

        caption = ''
        photo = bool(scene and scene.image)
        if photo:
            with Image.open(BytesIO(scene.image)) as im:
                preview = ImageOps.pad(im, box(464, 261), Image.Resampling.LANCZOS, color='#0c1014')
            source = '游民星空' if scene.source == 'gs' else 'EndfieldTools'
            caption = f'实景图  ·  {source}'
            if scene.state == 'loading':
                caption = f'正在加载第 {scene.requested+1} 张…'
            elif scene.state != 'ready':
                caption = f'第 {scene.requested+1} 张暂时无法显示'
        else:
            preview = _preview(self.folder / region, x, y, box(464, 261) if scene else box(280, 138))
            if scene:
                caption = {'loading': '正在加载实景图…', 'missing': '此点位暂无实景图',
                           'offline': '实景图加载失败，稍后可重试'}[scene.state]
        width = px(488 if scene else 304)
        height = px(((261 if scene else 138) if preview else 0) + (116 if scene else 90))
        card = Image.new('RGBA', (width, height))
        draw = ImageDraw.Draw(card)
        draw.rounded_rectangle((0, 0, width-1, height-1), radius=px(11), fill='#14191f',
                               outline='#69727d', width=max(1, px(1)))
        draw.rounded_rectangle(box(13, 13, 17, 31), radius=px(2), fill=color)
        small = _font(px(13))
        area_right = width - px(182 if scene else 14)
        draw.text((area_right, px(21)), area, font=small, fill='#bac4ce', anchor='rm')
        available = area_right - px(37) - draw.textlength(area, font=small)
        for size in range(17, 11, -1):
            heading = _font(px(size), bold=True)
            if draw.textlength(title, font=heading) <= available:
                break
        draw.text(box(25, 21), title, font=heading, fill='white', anchor='lm')

        if preview is not None:
            mask = Image.new('L', preview.size)
            ImageDraw.Draw(mask).rounded_rectangle((0, 0, preview.width-1, preview.height-1),
                                                   radius=px(5), fill=255)
            card.paste(preview, ((width - preview.width) // 2, px(44)), mask)
            if not photo:
                _target(draw, width//2, px(44)+preview.height//2, color, px)
        else:
            draw.line((px(13), px(44), width-px(13), px(44)), fill='#343e48', width=max(1, px(1)))

        if scene:
            controls = card_buttons(width, height)
            x0, y0, x1, y1 = controls['navigate']
            draw.rounded_rectangle((x0, y0, x1-1, y1-1), radius=px(6),
                                   fill='#19383c' if navigating else '#67ede3',
                                   outline='#67ede3', width=max(1, px(1)))
            ink = '#99f9ef' if navigating else '#0d2324'
            cx, cy = x0+px(17), (y0+y1)//2
            if navigating:
                draw.rectangle((cx-px(5), cy-px(5), cx+px(5), cy+px(5)), fill=ink)
            else:
                draw.polygon([(cx-px(8),cy), (cx+px(7),cy-px(7)), (cx,cy+px(8)), (cx-px(2),cy+px(2))], fill=ink)
            draw.text((x0+px(31), cy), '停止导航' if navigating else '导航到这里',
                      font=_font(px(15), True), fill=ink, anchor='lm')
            x0, y0, x1, y1 = controls['close']
            cx, cy = (x0+x1)//2, (y0+y1)//2
            r = px(6)
            for dy in (-r, r):
                draw.line((cx-r, cy-dy, cx+r, cy+dy), fill='#d5dce3', width=max(1, px(2)))
            x0, y0, x1, y1 = controls['collect']
            draw.rounded_rectangle((x0, y0, x1-1, y1-1), radius=px(6),
                                   fill='#263f37' if done else '#f3cd57',
                                   outline='#8fd8ae' if done else '#f3cd57', width=max(1, px(1)))
            cy = (y0+y1)//2
            ink = '#a1efc2' if done else '#201c11'
            draw.line([(x0+px(15), cy), (x0+px(20), cy+px(5)), (x0+px(29), cy-px(5))],
                      fill=ink, width=max(1, px(2)))
            draw.text((x0+px(40), cy), '取消已收集' if done else '标记已收集',
                      font=_font(px(16), True), fill=ink, anchor='lm')
            draw.text((px(13), height - px(16)), caption, font=small, fill='#c0c6cf', anchor='lm')
            if photo and scene.count > 1:
                label = f'{scene.page+1} / {scene.count}    点击图片切换  ›'
                draw.text((width-px(13), height-px(16)), label, font=small, fill='#f2c94c', anchor='rm')
        baseline = height - px(48 if caption else 24)
        draw.text((px(13), baseline), '地图坐标', font=small, fill='#bac4ce', anchor='lm')
        for idx, label, number in ((80, 'X', x), (187, 'Y', y)):
            draw.text((px(idx), baseline), label, font=_font(px(14), True), fill=color, anchor='lm')
            draw.text((px(idx+17), baseline), f'{number:.2f}', font=_font(px(16), True),
                      fill='white', anchor='lm')
        rgba = np.asarray(card.convert('RGBa'))
        result = np.ascontiguousarray(rgba[:, :, [2, 1, 0, 3]])
        result.flags.writeable = False
        return result
