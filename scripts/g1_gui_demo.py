# -*- coding: utf-8 -*-
"""G1 visual evidence: the four data-management tabs.

Uses a **temporary** database; the production database is never opened.  The
screenshots go through ``PrintWindow`` so they render even on a locked desktop.
"""
from __future__ import annotations

import ctypes
import sys
import tempfile
import time
import tkinter as tk
from ctypes import wintypes
from datetime import date, timedelta
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fa.data.database.repository import Repository  # noqa: E402
from fa.gui.data_management_window import DataManagementWindow  # noqa: E402
from tests.fixtures.backtesting import build_store  # noqa: E402

EVIDENCE = ROOT / "docs" / "development" / "g_evidence" / "G1"
START = date(2025, 1, 6)
END = date(2025, 3, 28)


class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD), ("biWidth", ctypes.c_long),
        ("biHeight", ctypes.c_long), ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", ctypes.c_long),
        ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


def _capture_window(widget, target: Path) -> tuple[int, int]:
    user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
    hwnd = user32.GetParent(widget.winfo_id())
    rect = _RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    width, height = rect.right - rect.left, rect.bottom - rect.top
    screen_dc = user32.GetWindowDC(hwnd)
    memory_dc = gdi32.CreateCompatibleDC(screen_dc)
    bitmap = gdi32.CreateCompatibleBitmap(screen_dc, width, height)
    gdi32.SelectObject(memory_dc, bitmap)
    user32.PrintWindow(hwnd, memory_dc, 2)
    info = _BITMAPINFO()
    info.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
    info.bmiHeader.biWidth = width
    info.bmiHeader.biHeight = -height
    info.bmiHeader.biPlanes = 1
    info.bmiHeader.biBitCount = 32
    info.bmiHeader.biCompression = 0
    buffer = ctypes.create_string_buffer(width * height * 4)
    gdi32.GetDIBits(memory_dc, bitmap, 0, height, buffer, ctypes.byref(info), 0)
    image = Image.frombuffer("RGBA", (width, height), buffer, "raw", "BGRA", 0, 1).convert("RGB")
    gdi32.DeleteObject(bitmap)
    gdi32.DeleteDC(memory_dc)
    user32.ReleaseDC(hwnd, screen_dc)
    target.parent.mkdir(parents=True, exist_ok=True)
    image.save(target)
    return image.width, image.height


def _shoot(widget, name: str) -> None:
    widget.lift()
    widget.attributes("-topmost", True)
    widget.update()
    time.sleep(0.3)
    widget.update()
    target = EVIDENCE / name
    size = _capture_window(widget, target)
    widget.attributes("-topmost", False)
    print(f"saved {target} ({size[0]}x{size[1]})")


def _pump(root, predicate, timeout=20.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        root.update()
        if predicate():
            return True
        time.sleep(0.02)
    return False


def main() -> int:
    root = tk.Tk()
    root.withdraw()
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "g1.db"
        repository = Repository(db)
        try:
            build_store(repository, days=60)
        finally:
            repository.close()

        window = DataManagementWindow(root, repository_path=db)
        window.geometry("1080x700+20+4")
        _pump(root, lambda: not window.bridge.is_running and not window._pending)
        window.start_var.set(START.isoformat())
        window.end_var.set(END.isoformat())
        window.refresh_coverage()
        _pump(root, lambda: window.last_report is not None and window.last_report.window.start == START)
        window.notebook.select(window.coverage_frame)
        _shoot(window, "coverage.png")

        window.notebook.select(window.gaps_frame)
        _shoot(window, "gaps.png")

        window.tickers_var.set("TMO,GBP")
        window.currencies_var.set("GBP")
        _pump(root, lambda: not window.bridge.is_running and not window._pending)
        window.preview_update()
        _pump(root, lambda: window.last_plan is not None)
        window.notebook.select(window.update_frame)
        _shoot(window, "update_plan.png")

        window.notebook.select(window.history_frame)
        _shoot(window, "update_log.png")
        window.close()
    root.destroy()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
