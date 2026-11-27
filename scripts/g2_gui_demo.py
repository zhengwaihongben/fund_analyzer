# -*- coding: utf-8 -*-
"""G2 evidence screenshots: the version history and the version comparison."""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import tempfile
import tkinter as tk
from pathlib import Path

from PIL import Image

from fa.application import strategies as service
from fa.gui.strategy_window import ComparisonWindow, StrategyWindow

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "development" / "g_evidence" / "G2"
OUT.mkdir(parents=True, exist_ok=True)


def _capture_window(widget, target: Path) -> None:
    widget.update_idletasks()
    widget.update()
    hwnd = widget.winfo_id()
    parent = ctypes.windll.user32.GetParent(hwnd)

    class RECT(ctypes.Structure):
        _fields_ = [("left", wt.LONG), ("top", wt.LONG),
                    ("right", wt.LONG), ("bottom", wt.LONG)]

    rect = RECT()
    ctypes.windll.user32.GetWindowRect(parent, ctypes.byref(rect))
    w = rect.right - rect.left
    h = rect.bottom - rect.top

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
            ("biPlanes", wt.WORD), ("biBitCount", wt.WORD),
            ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
            ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG),
            ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD),
        ]

    class BITMAPINFO(ctypes.Structure):
        _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wt.DWORD * 3)]

    bmi = BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = w
    bmi.bmiHeader.biHeight = -h  # top-down
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = 0

    screen_dc = ctypes.windll.user32.GetDC(0)
    mem_dc = ctypes.windll.gdi32.CreateCompatibleDC(screen_dc)
    bits = ctypes.c_void_p()
    dib = ctypes.windll.gdi32.CreateDIBSection(
        mem_dc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
    old = ctypes.windll.gdi32.SelectObject(mem_dc, dib)
    ok = ctypes.windll.user32.PrintWindow(parent, mem_dc, 2)
    raw = ctypes.string_at(bits, w * h * 4) if ok else b""
    ctypes.windll.gdi32.SelectObject(mem_dc, old)
    ctypes.windll.gdi32.DeleteObject(dib)
    ctypes.windll.gdi32.DeleteDC(mem_dc)
    ctypes.windll.user32.ReleaseDC(0, screen_dc)
    if not ok:
        raise RuntimeError("PrintWindow failed")
    Image.frombuffer("RGBA", (w, h), raw, "raw", "BGRA", 0, 1).save(target)


def main() -> None:
    from fa.backtesting.models import StrategySpec
    from tests.fixtures.backtesting import make_spec

    tmp = tempfile.TemporaryDirectory()
    db = Path(tmp.name) / "demo.db"

    base = make_spec()
    spec = StrategySpec(
        spec_id="demo", universe=base.universe, weighting=base.weighting,
        start=base.start, end=base.end, initial_capital=100_000.0,
        rebalance=base.rebalance, drift_threshold=0.02)
    saved = service.create_strategy(spec, "Demo", repository_path=db)
    changed = StrategySpec(**{**spec.__dict__, "drift_threshold": 0.5})
    service.update_strategy(saved.strategy_id, changed, repository_path=db)

    root = tk.Tk()
    root.withdraw()
    try:
        manager = StrategyWindow(root, repository_path=db)
        manager.geometry("1000x620")
        manager.update_idletasks()
        manager.refresh()
        manager.tree.selection_set(saved.strategy_id)
        manager._open_detail()
        manager.update_idletasks()
        manager.update()
        _capture_window(manager, OUT / "versions.png")

        versions = service.list_versions(saved.strategy_id, repository_path=db)
        comparison = service.compare_versions(
            versions[0].version_id, versions[1].version_id, repository_path=db)
        win = ComparisonWindow(root, comparison,
                               left_label=f"v{comparison.left.version_no}",
                               right_label=f"v{comparison.right.version_no}")
        win.geometry("860x520")
        win.update_idletasks()
        win.update()
        _capture_window(win, OUT / "version_compare.png")
        win.close()
        manager.close()
    finally:
        root.destroy()
        tmp.cleanup()
    print(f"saved {OUT / 'versions.png'}")
    print(f"saved {OUT / 'version_compare.png'}")


if __name__ == "__main__":
    main()
