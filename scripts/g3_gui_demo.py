# -*- coding: utf-8 -*-
"""G3 evidence screenshots: the experiment setup and its results."""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import tempfile
import time
import tkinter as tk
from datetime import date
from pathlib import Path
from unittest import mock

from PIL import Image

from fa.application import experiments as service
from fa.application import strategies as strategy_service
from fa.backtesting.models import Weighting
from fa.data.database.repository import Repository
from fa.gui import experiment_window as window_module
from fa.gui.experiment_window import ExperimentWindow
from tests.fixtures.backtesting import build_store, make_spec

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "development" / "g_evidence" / "G3"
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
    bmi.bmiHeader.biHeight = -h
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


def _wait(root: tk.Tk, window: ExperimentWindow, marker: str,
          timeout: float = 180.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        root.update()
        if marker in window.status_var.get():
            return
        time.sleep(0.05)
    raise RuntimeError(f"timeout waiting for {marker!r}: "
                       f"{window.status_var.get()!r}")


def main() -> None:
    tmp = tempfile.TemporaryDirectory()
    db = Path(tmp.name) / "demo.db"
    repository = Repository(db)
    try:
        build_store(repository, days=60)
        spec = make_spec(repository, sessions=40, drift_threshold=0.0,
                         weighting=Weighting.FIXED,
                         target_weights={"LLY": 0.6, "0700": 0.4})
        saved = strategy_service.create_strategy(spec, "Demo base",
                                                 repository_path=db)
        definition = service.ExperimentDefinition(
            name="drift sweep",
            objective="觀察偏離閾值對 Sharpe 的影響",
            base_version_id=saved.current_version_id,
            evaluation_start=date(2025, 1, 6),
            evaluation_end=date(2025, 2, 28),
            parameter_space=(
                service.ParameterAxis(service.AXIS_DRIFT_THRESHOLD,
                                      (0.0, 0.02, 0.05)),
            ),
            selection_metric="sharpe",
            max_runs=10,
            policy="continue_on_error",
        )
        experiment = service.create_experiment(definition, repository_path=db)

        root = tk.Tk()
        root.withdraw()
        window = ExperimentWindow(root, repository_path=db,
                                  base_version_id=saved.current_version_id)
        window.geometry("1096x700+40+40")
        window.list_tree.selection_set(experiment.experiment_id)
        window._on_select()
        window.preview()
        root.update()
        _capture_window(window, OUT / "experiment_setup.png")

        window.preflight()
        _wait(root, window, "預檢完成")
        window.refresh()
        window.list_tree.selection_set(experiment.experiment_id)
        window._on_select()
        with mock.patch.object(window_module.messagebox, "askyesno",
                               return_value=True):
            window.run()
        _wait(root, window, "實驗結束")
        window.refresh()
        window.list_tree.selection_set(experiment.experiment_id)
        window._on_select()
        root.update()
        _capture_window(window, OUT / "experiment_results.png")

        rows = service.experiment_results(experiment.experiment_id,
                                          repository_path=db)
        print("variants", len(rows))
        for row in rows:
            print(row.variant_no, row.status,
                  (row.metrics or {}).get("sharpe"))
        window.close()
        root.destroy()
    finally:
        repository.close()
        tmp.cleanup()


if __name__ == "__main__":
    main()
