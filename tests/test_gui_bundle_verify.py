# -*- coding: utf-8 -*-
"""P3 A5: the research-bundle verification GUI window."""

from __future__ import annotations

import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from tkinter import ttk
from types import SimpleNamespace

from fa.gui.app import FundAnalyzerGUI
from fa.gui.bundle_verify_window import BundleVerifyWindow


def _buttons(widget: tk.Misc) -> list[str]:
    found: list[str] = []
    for child in widget.winfo_children():
        if child.winfo_class() == "TButton":
            try:
                found.append(str(child.cget("text")))
            except tk.TclError:  # pragma: no cover - defensive
                pass
        found.extend(_buttons(child))
    return found


class _Reporter:
    def report(self, message) -> None:
        pass


class _SyncBridge:
    """Runs the worker function inline so the tests need no threads."""

    is_running = False

    def __init__(self, widget):
        self.widget = widget

    def submit(self, work, *args, on_progress=None, on_result=None, **kwargs):
        try:
            result = work(_Reporter(), *args, **kwargs)
        except BaseException as exc:  # noqa: BLE001 - mirrors WorkerBridge
            if on_result is not None:
                on_result(False, exc)
        else:
            if on_result is not None:
                on_result(True, result)

    def close(self, timeout: float = 2.0) -> None:
        pass


class BundleVerifyGuiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def window(self, service) -> BundleVerifyWindow:
        window = BundleVerifyWindow(
            self.root, service_module=service,
            bridge_factory=lambda widget: _SyncBridge(widget))
        self.addCleanup(window.close)
        return window

    def test_the_window_offers_browse_and_verify_buttons(self) -> None:
        window = self.window(SimpleNamespace())
        labels = _buttons(window)
        for expected in ("瀏覽…", "驗證", "關閉"):
            self.assertIn(expected, labels)
        frame = ttk.Frame(self.root)
        fake = SimpleNamespace(
            open_history_window=lambda: None,
            open_data_management_window=lambda: None,
            open_validation_window=lambda: None,
            open_bundle_verify_window=lambda: None,
        )
        FundAnalyzerGUI._build_reports_tab(fake, frame)
        self.assertIn("驗證研究包", _buttons(frame))

    def test_a_successful_verification_is_shown(self) -> None:
        result = SimpleNamespace(ok=True, files=3, warnings=())
        service = SimpleNamespace(verify_research_bundle=lambda path: result)
        window = self.window(service)
        window.path_var.set(str(Path(self._tmp.name) / "bundle.zip"))
        window.verify()
        self.assertIn("驗證：OK（3 個檔案）", window.status_var.get())
        self.assertIn("驗證：OK（3 個檔案）", window.detail.get("1.0", "end"))

    def test_a_failed_verification_shows_the_error_without_a_traceback(self) -> None:
        def boom(path):
            raise RuntimeError("boom")

        window = self.window(SimpleNamespace(verify_research_bundle=boom))
        window.path_var.set("whatever.zip")
        window.verify()
        self.assertIn("驗證失敗：RuntimeError: boom", window.status_var.get())
        self.assertNotIn("Traceback", window.detail.get("1.0", "end"))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
