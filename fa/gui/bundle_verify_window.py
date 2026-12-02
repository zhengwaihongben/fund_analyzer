# -*- coding: utf-8 -*-
"""A5: verify a research bundle from the GUI.

The window only talks to the application layer; the slow work (hashing every
file, optionally rebuilding the data snapshot) runs on the
:class:`fa.gui.worker.WorkerBridge` thread so the UI never freezes.
"""
from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk
from typing import Any, Callable

from fa.gui.theme import TEXT_MUTED
from fa.gui.worker import WorkerBridge

__all__ = ["BundleVerifyWindow"]


def _default_service() -> Any:
    from fa.application import research_reports

    return research_reports


def _verify_job(reporter, service, path):
    reporter.report("正在驗證研究包…")
    return service.verify_research_bundle(path)


class BundleVerifyWindow(tk.Toplevel):
    """研究包驗證視窗：選目錄或 zip，顯示雜湊、warnings 與資料快照結果。"""

    def __init__(
        self,
        master,
        *,
        service_module: Any = None,
        bridge_factory: Callable[[tk.Misc], Any] | None = None,
        on_close: Callable[[], None] | None = None,
    ):
        super().__init__(master)
        self.title("驗證研究包")
        self.geometry("780x480")
        self.minsize(640, 380)
        self._closed = False
        self._on_close = on_close
        self._service = service_module if service_module is not None else _default_service()
        self._bridge_factory = bridge_factory or WorkerBridge
        self.path_var = tk.StringVar(value="")
        self.status_var = tk.StringVar(value="待命")
        self._build()
        self.worker = self._bridge_factory(self)
        self.protocol("WM_DELETE_WINDOW", self.close)

    # ---- layout ------------------------------------------------------
    def _build(self) -> None:
        root = ttk.Frame(self, padding=12)
        root.pack(fill="both", expand=True)

        row = ttk.Frame(root)
        row.pack(fill="x")
        ttk.Label(row, text="研究包路徑").pack(side="left")
        ttk.Entry(row, textvariable=self.path_var, width=60).pack(
            side="left", fill="x", expand=True, padx=(8, 6))
        ttk.Button(row, text="瀏覽…", command=self.browse).pack(side="left", padx=(0, 6))
        ttk.Button(row, text="驗證", command=self.verify).pack(side="left")

        self.detail = tk.Text(root, height=12, wrap="word", state="disabled")
        self.detail.pack(fill="both", expand=True, pady=(10, 8))

        bottom = ttk.Frame(root)
        bottom.pack(fill="x")
        ttk.Label(bottom, textvariable=self.status_var, foreground=TEXT_MUTED).pack(
            side="left")
        ttk.Button(bottom, text="關閉", command=self.close).pack(side="right")

    def _set_text(self, text: str) -> None:
        self.detail.configure(state="normal")
        self.detail.delete("1.0", "end")
        self.detail.insert("1.0", text)
        self.detail.configure(state="disabled")

    # ---- actions -----------------------------------------------------
    def browse(self) -> None:
        selected = filedialog.askdirectory(title="選擇研究包目錄")
        if not selected:
            selected = filedialog.askopenfilename(
                title="選擇研究包 zip", filetypes=[("研究包", "*.zip")])
        if selected:
            self.path_var.set(selected)

    def verify(self) -> None:
        path = self.path_var.get().strip()
        if not path:
            self.status_var.set("請先選擇研究包目錄或 zip")
            self._set_text("")
            return
        self.status_var.set("驗證中…")
        self._set_text("")
        self.worker.submit(_verify_job, self._service, path,
                           on_result=self._on_verified)

    def _on_verified(self, ok: bool, payload: Any) -> None:
        if self._closed:
            return
        if not ok:
            detail = (f"{type(payload).__name__}: {payload}"
                      if isinstance(payload, BaseException) else str(payload))
            message = f"驗證失敗：{detail}"
            self.status_var.set(message)
            self._set_text(message)
            return
        if getattr(payload, "ok", False):
            lines = [f"驗證：OK（{getattr(payload, 'files', 0)} 個檔案）"]
            warnings = tuple(getattr(payload, "warnings", ()) or ())
            if warnings:
                lines.append("")
                lines.append("警告：")
                lines.extend(f"- {item}" for item in warnings)
            self.status_var.set(lines[0])
            self._set_text("\n".join(lines))
        else:
            message = f"驗證失敗：{getattr(payload, 'error', '') or '未知錯誤'}"
            self.status_var.set(message)
            self._set_text(message)

    # ---- lifecycle ---------------------------------------------------
    def close(self, *, timeout: float = 2.0) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.worker.close(timeout=timeout)
        finally:
            callback, self._on_close = self._on_close, None
            try:
                self.destroy()
            except tk.TclError:
                pass
            if callback is not None:
                callback()
