# -*- coding: utf-8 -*-
"""F7 visual evidence: the comparison window and its exported Markdown.

Both runs are executed inside a **temporary** database; the production
database is never opened.  The window is captured with ``PrintWindow`` so the
screenshot works even on a locked desktop.
"""
from __future__ import annotations

import ctypes
import shutil
import sys
import tempfile
import time
import tkinter as tk
from ctypes import wintypes
from datetime import date
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fa.application import reporting  # noqa: E402
from fa.backtesting import run_backtest  # noqa: E402
from fa.data.database.repository import Repository  # noqa: E402
from fa.gui.run_comparison_window import RunComparisonWindow  # noqa: E402
from tests.fixtures.backtesting import NOW, build_store, make_spec  # noqa: E402

EVIDENCE = ROOT / "docs" / "development" / "v24_evidence" / "F7"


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
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    hwnd = user32.GetParent(widget.winfo_id())
    rect = _RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    width = rect.right - rect.left
    height = rect.bottom - rect.top
    screen_dc = user32.GetWindowDC(hwnd)
    memory_dc = gdi32.CreateCompatibleDC(screen_dc)
    bitmap = gdi32.CreateCompatibleBitmap(screen_dc, width, height)
    gdi32.SelectObject(memory_dc, bitmap)
    user32.PrintWindow(hwnd, memory_dc, 2)  # PW_RENDERFULLCONTENT
    info = _BITMAPINFO()
    info.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
    info.bmiHeader.biWidth = width
    info.bmiHeader.biHeight = -height
    info.bmiHeader.biPlanes = 1
    info.bmiHeader.biBitCount = 32
    info.bmiHeader.biCompression = 0
    buffer = ctypes.create_string_buffer(width * height * 4)
    gdi32.GetDIBits(memory_dc, bitmap, 0, height, buffer,
                    ctypes.byref(info), 0)
    image = Image.frombuffer("RGBA", (width, height), buffer,
                             "raw", "BGRA", 0, 1).convert("RGB")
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
    width, height = _capture_window(widget, target)
    widget.attributes("-topmost", False)
    print(f"saved {target} ({width}x{height})")


def main() -> int:
    root = tk.Tk()
    root.withdraw()
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "runs.db"
        repository = Repository(db)
        try:
            store = build_store(repository, days=40)
            left, _ = run_backtest(make_spec(store, sessions=40), repository,
                                   now=NOW)
            right, _ = run_backtest(
                make_spec(store, sessions=40, drift_threshold=0.0,
                          initial_capital=500_000.0,
                          spec_id="fixture-secondary"), repository, now=NOW)
        finally:
            repository.close()

        comparison = reporting.compare_backtest_runs(
            left.run_id, right.run_id, repository_path=db)
        markdown = reporting.render_run_comparison(comparison)
        target = EVIDENCE / "exported_report.md"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(markdown, encoding="utf-8", newline="\r\n")
        print(f"saved {target} ({target.stat().st_size} bytes)")

        window = RunComparisonWindow(root, comparison, target_dir=str(EVIDENCE))
        window.geometry("1000x700+20+4")
        window.update()
        _shoot(window, "comparison_window.png")
        window.close()
    root.destroy()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
