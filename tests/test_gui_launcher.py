# -*- coding: utf-8 -*-
"""B10: the GUI entry point keeps theme/crash/fault guards testable without a mainloop."""
from __future__ import annotations

import unittest
from unittest import mock

from fa.gui import launcher


class ThemeTests(unittest.TestCase):
    def test_the_first_available_theme_wins(self) -> None:
        created = {}

        class FakeStyle:
            def __init__(self, root) -> None:
                self.root = root
                self.used = None

            def theme_names(self):
                return ("clam", "default")

            def theme_use(self, name: str) -> None:
                self.used = name

        def factory(root):
            style = FakeStyle(root)
            created["style"] = style
            return style

        with mock.patch.object(launcher.ttk, "Style", side_effect=factory):
            launcher._apply_theme(object())
        self.assertEqual(created["style"].used, "clam")

    def test_a_broken_theme_is_swallowed(self) -> None:
        with mock.patch.object(launcher.ttk, "Style",
                               side_effect=RuntimeError("no ttk")):
            launcher._apply_theme(object())      # must not raise


class CallbackTests(unittest.TestCase):
    def test_tk_callback_failures_are_reported_not_printed(self) -> None:
        with mock.patch.object(launcher, "format_exception",
                               return_value="trace") as formatter, \
                mock.patch.object(launcher, "report_crash") as report:
            launcher._report_callback_exception(ValueError, ValueError("boom"), None)
        formatter.assert_called_once()
        report.assert_called_once_with("trace", source="Tk callback",
                                       title="界面回调异常")


class FaulthandlerTests(unittest.TestCase):
    def test_faulthandler_is_not_enabled_twice(self) -> None:
        with mock.patch.object(launcher.faulthandler, "is_enabled",
                               return_value=True), \
                mock.patch.object(launcher.faulthandler, "enable") as enable:
            launcher._enable_faulthandler()
        enable.assert_not_called()

    def test_faulthandler_writes_hard_crashes_to_the_log(self) -> None:
        stream = object()
        with mock.patch.object(launcher.faulthandler, "is_enabled",
                               return_value=False), \
                mock.patch.object(launcher, "open", return_value=stream,
                                  create=True), \
                mock.patch.object(launcher.faulthandler, "enable") as enable:
            launcher._enable_faulthandler()
        enable.assert_called_once_with(stream, all_threads=True)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
