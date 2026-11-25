# -*- coding: utf-8 -*-
"""F5 visual evidence: the 績效分析 and 滾動績效 tabs.

Runs one real backtest on a throwaway database (synthetic fixtures, no network),
then captures the two read-only tabs with Pillow's ``ImageGrab``.  Evidence for
the documentation only — nothing is written to the production database.
"""
from __future__ import annotations

import shutil
import sys
import tempfile
import time
import tkinter as tk
from pathlib import Path

from PIL import ImageGrab

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fa.application import backtesting as service  # noqa: E402
from fa.backtesting import run_backtest  # noqa: E402
from fa.data.database.repository import Repository  # noqa: E402
from fa.gui import backtest_window as window_module  # noqa: E402
from tests.fixtures.backtesting import build_store, make_spec  # noqa: E402

EVIDENCE = ROOT / "docs" / "development" / "v24_evidence" / "F5"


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
    scratch = Path(tempfile.mkdtemp(prefix="f5-demo-"))
    try:
        repository = Repository(scratch / "demo.db")
        try:
            build_store(repository, days=120)
            spec = make_spec(sessions=90, drift_threshold=0.0)
            run, created = run_backtest(spec, repository)
        finally:
            repository.close()
        result = service.BacktestRunResult(
            run=run, created=created,
            request_cost_source=service.COST_SOURCE_DEFAULT)

        root = tk.Tk()
        root.withdraw()
        window = window_module.BacktestWindow(root)
        window.geometry("1080x760+40+40")
        window.update_idletasks()
        window.render(result)
        window.update()

        window.notebook.select(window.performance_tree.master)
        window.update()
        _shoot(window, "performance.png")

        window.notebook.select(window.rolling_tree.master)
        window.update()
        _shoot(window, "rolling.png")

        window.close(timeout=2.0)
        root.destroy()
        return 0
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
