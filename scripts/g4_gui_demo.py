# -*- coding: utf-8 -*-
"""G4 evidence: capture the validation window (setup / folds / significance)."""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import tempfile
import time
import tkinter as tk
from datetime import date
from pathlib import Path
from tkinter import messagebox
from unittest import mock

from PIL import Image

from fa.application import strategies as strategy_service
from fa.application import validation as validation_service
from fa.backtesting.models import Weighting
from fa.data.database.repository import Repository
from fa.gui.validation_window import ValidationWindow
from tests.fixtures.backtesting import build_store, make_spec

TARGET = (Path(__file__).resolve().parents[1] / "docs" / "development"
          / "g_evidence" / "G4")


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


def _wait(root: tk.Tk, window: ValidationWindow, predicate, timeout=240.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        root.update()
        if predicate():
            return
        time.sleep(0.05)
    raise SystemExit("timed out waiting for the window")


def main() -> None:
    TARGET.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.TemporaryDirectory()
    path = Path(tmp.name) / "g4_demo.db"
    repository = Repository(path)
    try:
        store = build_store(repository, days=200)
        spec = make_spec(store, sessions=170, drift_threshold=0.0,
                         weighting=Weighting.FIXED,
                         target_weights={"LLY": 0.6, "0700": 0.4})
    finally:
        repository.close()
    saved = strategy_service.create_strategy(spec, "G4 demo", repository_path=path)
    root = tk.Tk()
    root.withdraw()
    window = ValidationWindow(root, repository_path=path,
                              base_version_id=saved.current_version_id)
    window.lift()
    window.name_var.set("walk-forward demo")
    window.start_var.set(spec.start.isoformat())
    window.end_var.set(spec.end.isoformat())
    window.train_var.set("60")
    window.test_var.set("20")
    window.step_var.set("20")
    window.axes_text.delete("1.0", "end")
    window.axes_text.insert("1.0", "drift_threshold: 0.0, 0.02")
    window.create_draft()
    _wait(root, window, lambda: len(window._studies) == 1)
    window.tree.selection_set(window.tree.get_children()[0])
    window._on_select()
    window.preview()
    _capture_window(window, TARGET / "validation_setup.png")
    window.preflight()
    _wait(root, window, lambda: (window._selected is not None
                                and window._selected.status == "ready"
                                and not window._busy()))
    with mock.patch.object(messagebox, "askyesno", return_value=True):
        window.run()
    _wait(root, window, lambda: (not window._busy()
                                and window._selected.status
                                in {"completed", "completed_with_warnings",
                                    "failed"}))
    window.notebook.select(0)
    _capture_window(window, TARGET / "validation_folds.png")
    window.notebook.select(2)
    _capture_window(window, TARGET / "validation_significance.png")
    studies = validation_service.list_validation_studies(repository_path=path)
    folds = validation_service.fold_results(studies[0].study_id,
                                            repository_path=path)
    print("folds", len(folds), "status", studies[0].status)
    window.close()
    root.destroy()
    tmp.cleanup()


if __name__ == "__main__":
    main()
