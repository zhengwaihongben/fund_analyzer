# -*- coding: utf-8 -*-
"""F1-4 visual evidence: the guard-failure panel in the real window.

Builds the actual ``BacktestWindow``, feeds it the exact exception type the
engine raises on the first momentum decision, and captures the window with
Pillow's ``ImageGrab``.  The message below is canned on purpose: this script is
evidence, not a backtest, and it must never touch the production database.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

from PIL import ImageGrab

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fa.application import backtesting as service  # noqa: E402
from fa.gui import backtest_window as window_module  # noqa: E402
import tkinter as tk  # noqa: E402

MESSAGE = (
    "Momentum 回測無法開始：第一個決策時點沒有任何標的具備足夠的 PIT 歷史。\n"
    "\n"
    "Decision date: 2025-01-06T21:30:00+00:00\n"
    "Momentum window: 20\n"
    "Required observations: 21\n"
    "LLY (US): 12 / 21 — insufficient_history\n"
    "JNJ (US): 8 / 21 — insufficient_history\n"
    "\n"
    "回測已中止，沒有建立回測結果。")


def main() -> int:
    root = tk.Tk()
    root.withdraw()
    window = window_module.BacktestWindow(root)
    window.geometry("1080x760+40+40")
    window.update_idletasks()
    window.update()
    window._on_result(
        False, service.MomentumHistoryUnavailableError(MESSAGE))
    window.lift()
    window.attributes("-topmost", True)
    window.focus_force()
    window.update()
    time.sleep(0.5)
    window.update()

    x, y = window.winfo_rootx(), window.winfo_rooty()
    width, height = window.winfo_width(), window.winfo_height()
    image = ImageGrab.grab(bbox=(x, y, x + width, y + height))
    target = (ROOT / "docs" / "development" / "v24_evidence" / "F1-4"
              / "guard_failure.png")
    target.parent.mkdir(parents=True, exist_ok=True)
    image.save(target)
    window.attributes("-topmost", False)
    window.close(timeout=2.0)
    root.destroy()
    print(f"saved {target} ({image.width}x{image.height})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
