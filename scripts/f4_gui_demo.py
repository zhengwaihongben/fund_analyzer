# -*- coding: utf-8 -*-
"""F4 visual evidence: the parameter help and the pre-run check tabs.

Builds the real ``BacktestWindow``, fills a form that carries one warning (a
period shorter than two years), and captures the two new tabs with Pillow's
``ImageGrab``.  No database is opened and no run is started: this script is
evidence for the documentation, not a backtest.
"""
from __future__ import annotations

import sys
import time
import tkinter as tk
from pathlib import Path

from PIL import ImageGrab

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fa.gui import backtest_window as window_module  # noqa: E402

EVIDENCE = ROOT / "docs" / "development" / "v24_evidence" / "F4"


def _fill(window) -> None:
    # Enable the fixed-weight field *before* typing into it: a disabled ttk
    # entry ignores insert/delete silently.
    window.vars["weighting"].set("fixed")
    window.vars["rebalance_frequency"].set("monthly")
    window.update_idletasks()

    def put(key: str, value: str) -> None:
        entry = window.entries[key]
        entry.delete(0, "end")
        entry.insert(0, value)

    put("start", "2025-01-06")
    put("end", "2025-12-31")
    put("initial_capital", "1000000")
    put("drift_threshold", "0.02")
    put("target_weights", "LLY=0.6, 0700=0.4")
    window.universe_text.delete("1.0", "end")
    window.universe_text.insert("1.0", "LLY,US,USD\n0700,HK,HKD")
    window._refresh_preview()


def _shoot(window, name: str) -> None:
    window.lift()
    window.attributes("-topmost", True)
    window.focus_force()
    window.update()
    time.sleep(0.4)
    window.update()
    x, y = window.winfo_rootx(), window.winfo_rooty()
    width, height = window.winfo_width(), window.winfo_height()
    image = ImageGrab.grab(bbox=(x, y, x + width, y + height))
    target = EVIDENCE / name
    target.parent.mkdir(parents=True, exist_ok=True)
    image.save(target)
    window.attributes("-topmost", False)
    print(f"saved {target} ({image.width}x{image.height})")


def main() -> int:
    root = tk.Tk()
    root.withdraw()
    window = window_module.BacktestWindow(root)
    window.geometry("1080x760+40+40")
    window.update_idletasks()
    window.update()
    _fill(window)

    window.notebook.select(window.help_text.master)
    window.update()
    _shoot(window, "param_help.png")

    check = window_module.check_form(window.form_values())
    window._show_check(check)
    window.update()
    _shoot(window, "pre_run_check.png")

    window.close(timeout=2.0)
    root.destroy()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
