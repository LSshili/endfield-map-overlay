"""双击启动，不保留控制台窗口。"""
import ctypes

try:
    from app import main
    main()
except Exception as exc:
    ctypes.windll.user32.MessageBoxW(None, str(exc), "终末地资源地图启动失败", 0x10)
