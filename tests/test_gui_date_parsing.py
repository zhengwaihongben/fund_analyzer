# Fund Analyzer
# Copyright (C) 2026 zhengwaihongben
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
"""GUI 日期欄位解析與區間檢查（不建立任何 Tk 視窗）。"""
from __future__ import annotations

import unittest

from fa.gui.app import FundAnalyzerGUI as App


class ParseDateTest(unittest.TestCase):
    def test_iso(self):
        self.assertEqual(App._parse_date("2024-06-30"), "2024-06-30")

    def test_slash_without_padding(self):
        self.assertEqual(App._parse_date("2024/6/30"), "2024-06-30")

    def test_compact(self):
        self.assertEqual(App._parse_date("20240630"), "2024-06-30")

    def test_dots(self):
        self.assertEqual(App._parse_date("2024.6.30"), "2024-06-30")

    def test_blank_is_none(self):
        self.assertIsNone(App._parse_date(" "))

    def test_garbage_is_none(self):
        self.assertIsNone(App._parse_date("abc"))

    def test_impossible_month_is_none(self):
        self.assertIsNone(App._parse_date("2024-13-01"))


class ValidateRangeTest(unittest.TestCase):
    def test_missing_end_is_ok(self):
        self.assertIsNone(App._validate_range("2024-01-01", None))

    def test_ordered_range_is_ok(self):
        self.assertIsNone(App._validate_range("2024-01-01", "2024-06-30"))

    def test_end_before_start_reports_both_dates(self):
        message = App._validate_range("2024-06-30", "2024-01-01")
        self.assertIsNotNone(message)
        self.assertIn("2024-06-30", message)
        self.assertIn("2024-01-01", message)
        self.assertIn("不能早於", message)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
