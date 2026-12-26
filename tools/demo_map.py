"""本机叠加测试窗口。用不同分辨率的缓存瓦片模拟平移、缩放和关图。"""
from pathlib import Path
import tkinter as tk

from PIL import Image, ImageTk


def main():
    cache = Path(__file__).resolve().parents[1] / 'cache/tiles/clips/Valley_4/2'
    scene = Image.new('RGB', (4000, 3000))
    for path in cache.glob('*.webp'):
        x, y = map(int, path.stem.split('_'))
        if 4 <= x < 12 and 10 <= y < 16:
            with Image.open(path) as tile:
                scene.paste(tile.resize((500, 500)), ((x - 4) * 500, (y - 10) * 500))
    width, height = 1200, 720
    root = tk.Tk()
    root.title('明日方舟：终末地')
    root.resizable(False, False)
    canvas = tk.Canvas(root, width=width, height=height, highlightthickness=0, bg='#181b21')
    canvas.pack()
    cx, cy, zoom = 1630, 1500, 0.55
    show = True
    drag = None
    clicks = 0

    def render():
        canvas.delete('all')
        if show:
            w, h = width / zoom / 2, height / zoom / 2
            img = scene.transform((width, height), Image.Transform.EXTENT,
                                  (cx - w, cy - h, cx + w, cy + h), Image.Resampling.BILINEAR)
            canvas.image = ImageTk.PhotoImage(img)
            canvas.create_image(0, 0, image=canvas.image, anchor='nw')
        canvas.create_rectangle(0, 0, width, 44, fill='#15181e', outline='')
        canvas.create_text(20, 22, text='本地测试  /  四号谷地     拖动平移    滚轮缩放    M 开关地图    Esc 退出',
                           fill='#f2c94c', anchor='w', font=('Microsoft YaHei UI', 12))
        canvas.create_text(width - 20, 22, text=f'收到点击 {clicks} 次', anchor='e', fill='white')

    def press(event):
        nonlocal drag, clicks
        drag = event.x, event.y, cx, cy
        clicks += 1
        render()

    def move(event):
        nonlocal cx, cy
        if drag:
            cx = drag[2] - (event.x - drag[0]) / zoom
            cy = drag[3] - (event.y - drag[1]) / zoom
            render()

    def scroll(event):
        nonlocal zoom
        zoom = max(0.25, min(1.8, zoom * (1.12 if event.delta > 0 else 1 / 1.12)))
        render()

    def toggle(_):
        nonlocal show
        show = not show
        render()

    canvas.bind('<ButtonPress-1>', press)
    canvas.bind('<B1-Motion>', move)
    canvas.bind('<MouseWheel>', scroll)
    root.bind('<m>', toggle)
    root.bind('<Escape>', lambda _: root.destroy())
    render()
    root.mainloop()


if __name__ == '__main__':
    main()
