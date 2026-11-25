# -*- coding: utf-8 -*-
"""F6 visual evidence: the strategy manager and the comparison window.

Seeds two strategy definitions into a **temporary** database (the production
database is never opened), then captures the real ``StrategyWindow`` and
``ComparisonWindow`` with ``PrintWindow`` (the same call a screenshot tool
uses; it also works when the desktop is locked).

Run with ``python scripts/f6_gui_demo.py``.
"""
from __future__ import annotations

import ctypes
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

from fa.application import strategies as service  # noqa: E402
from fa.backtesting.models import (  # noqa: E402
    Instrument,
    RebalanceRule,
    StrategySpec,
    Weighting,
)
from fa.gui import strategy_window as window_module  # noqa: E402

EVIDENCE = ROOT / "docs" / "development" / "v24_evidence" / "F6"


def _spec(spec_id: str, *, start: date, drift: float, weights: dict[str, float]) -> StrategySpec:
    return StrategySpec(
        spec_id=spec_id,
        weighting=Weighting.FIXED,
        start=start,
        end=date(2025, 12, 31),
        initial_capital=1_000_000.0,
        rebalance=RebalanceRule(frequency="monthly", anchor=1),
        target_weights=weights,
        drift_threshold=drift,
        universe=(
            Instrument("LLY", "US", "USD"),
            Instrument("0700", "HK", "HKD"),
        ),
    )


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
    """Copy the window's pixels with PrintWindow (works while locked)."""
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
        db = str(Path(tmp) / "strategies.db")
        first = service.create_strategy(
            _spec("core-equity", start=date(2025, 1, 6), drift=0.02,
                  weights={"LLY": 0.6, "0700": 0.4}), "核心持股（月調倉）",
            "60/40 LLY+0700，月度再平衡", repository_path=db)
        second = service.create_strategy(
            _spec("core-equity-v2", start=date(2025, 2, 3), drift=0.05,
                  weights={"LLY": 0.5, "0700": 0.5}), "核心持股（再平衡 5%）",
            "起始日與偏離閾值不同，權重 50/50", repository_path=db)

        manager = window_module.StrategyWindow(
            root, repository_path=db)
        manager.geometry("1000x700+20+4")
        manager.update()
        manager.refresh()
        manager.update()
        _shoot(manager, "strategy_list.png")

        manager.tree.selection_set([first.strategy_id, second.strategy_id])
        manager.update()
        manager.compare_selected()
        manager.update()
        comparison = manager._comparison_window
        comparison.update()
        _shoot(comparison, "comparison.png")

        comparison.close()
        manager.close()
    root.destroy()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
