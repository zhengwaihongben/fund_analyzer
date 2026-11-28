# -*- coding: utf-8 -*-
"""Shared Windows window capture helpers for the G-stage demo scripts."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import time
import tkinter as tk
from pathlib import Path

from PIL import Image


def capture_window(widget: tk.Misc, target: Path) -> None:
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


def wait(root: tk.Tk, predicate, timeout: float = 300.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        root.update()
        if predicate():
            return True
        time.sleep(0.05)
    return False
