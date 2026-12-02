"""Shared ttk theme for the Fund Analyzer GUI.

Colours, paddings and named ttk styles live here so the individual tab
builders do not hard-code them.
"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk


# ---- 顏色 -----------------------------------------------------------
TEXT_MUTED = "#555555"
TEXT_HINT = "#777777"
TEXT_FAINT = "#888888"
BG_CARD = "#ffffff"
BG_APP = "#f0f2f5"
ACCENT = "#3b6ea5"
ACCENT_TEXT = "#ffffff"
LOG_BG = "#1e1e1e"
LOG_FG = "#d4d4d4"

FONT_BASE = "Segoe UI"
FONT_MONO = "Consolas"


# ---- 間距 -----------------------------------------------------------
PAD_CARD = 16
PAD_SECTION = 10
PAD_COMPACT = 4
GAP_BTN = (0, 8)
GAP_BTN_FIRST = (0, 12)


def _safe(fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except tk.TclError:
        pass


def apply_theme(root: tk.Misc) -> ttk.Style:
    """Register the app-wide ttk styles.  Safe to call more than once."""
    style = ttk.Style(root)

    _safe(style.configure, "TButton", padding=(10, 4))
    _safe(style.configure, "TLabelframe", borderwidth=1, relief="solid")
    _safe(style.configure, "Treeview",
          rowheight=24, fieldbackground=BG_CARD, background=BG_CARD)
    _safe(style.configure, "Treeview.Heading", font=(FONT_BASE, 9, "bold"))
    _safe(style.map, "Treeview",
          background=[("selected", ACCENT)],
          foreground=[("selected", ACCENT_TEXT)])

    # 卡片：白底 + 較大內距
    _safe(style.configure, "Card.TLabelframe",
          padding=PAD_CARD, relief="solid", borderwidth=1, background=BG_CARD)
    _safe(style.configure, "Card.TLabelframe.Label",
          background=BG_CARD, foreground=TEXT_MUTED, font=(FONT_BASE, 9, "bold"))

    # 區塊 / 緊湊
    _safe(style.configure, "Section.TLabelframe",
          padding=PAD_SECTION, borderwidth=1, relief="solid")
    _safe(style.configure, "Compact.TLabelframe",
          padding=PAD_COMPACT, borderwidth=1, relief="solid")

    # 文字層級
    _safe(style.configure, "Muted.TLabel", foreground=TEXT_MUTED, background=BG_CARD)
    _safe(style.configure, "Hint.TLabel", foreground=TEXT_HINT)
    _safe(style.configure, "Faint.TLabel", foreground=TEXT_FAINT)
    _safe(style.configure, "Status.TLabel", padding=(6, 2))

    return style
