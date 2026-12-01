# -*- coding: utf-8 -*-
"""H6-F2: the fifth tab's refresh is refused while one is already in flight.

These are widget-free tests: the window object is built without ``__init__`` so
no Tk root is needed, and every collaborator the method touches is a mock.
"""
from __future__ import annotations

import unittest
from unittest import mock

from fa.gui.data_management_window import DataManagementWindow


def _window(*, closed: bool = False, pending: bool = False) -> DataManagementWindow:
    window = object.__new__(DataManagementWindow)
    window.closed = closed
    window._pending = pending
    window.repository_path = "unused.db"
    window.status_var = mock.Mock()
    window._submit = mock.Mock()
    return window


class FreshnessRefreshGuardTests(unittest.TestCase):
    def test_a_pending_job_refuses_a_second_refresh(self) -> None:
        window = _window(pending=True)
        self.assertIs(window.refresh_freshness(), False)
        window._submit.assert_not_called()

    def test_the_first_refresh_submits_once(self) -> None:
        window = _window()
        self.assertIs(window.refresh_freshness(), True)
        self.assertEqual(window._submit.call_count, 1)

    def test_a_running_job_blocks_the_next_refresh(self) -> None:
        window = _window()
        self.assertIs(window.refresh_freshness(), True)
        window._pending = True
        self.assertIs(window.refresh_freshness(), False)
        self.assertEqual(window._submit.call_count, 1)

    def test_a_closed_window_never_submits(self) -> None:
        window = _window(closed=True)
        self.assertIs(window.refresh_freshness(), False)
        window._submit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
