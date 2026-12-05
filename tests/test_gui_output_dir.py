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
"""輸出目錄跟隨基金代碼的純函式（不建立任何 Tk 視窗）。"""
from __future__ import annotations

import unittest
from pathlib import Path

from fa.gui.app import _base_output_for, _next_output_dir, _output_dir_for_code


class OutputDirForCodeTest(unittest.TestCase):
    def test_code_becomes_subdirectory(self):
        self.assertEqual(_output_dir_for_code("012553"), "output/012553")

    def test_strips_surrounding_space(self):
        self.assertEqual(_output_dir_for_code(" 000369 "), "output/000369")


class NextOutputDirTest(unittest.TestCase):
    def test_default_gets_autofilled(self):
        self.assertEqual(
            _next_output_dir("output", "012553", False),
            ("output/012553", True),
        )

    def test_changing_code_replaces_previous_autofill(self):
        self.assertEqual(
            _next_output_dir("output/012553", "000369", True),
            ("output/000369", True),
        )

    def test_manual_path_is_never_overwritten(self):
        self.assertEqual(
            _next_output_dir("D:/reports/custom", "012553", False),
            ("D:/reports/custom", False),
        )
        self.assertEqual(
            _next_output_dir("output/自訂", "012553", False),
            ("output/自訂", False),
        )

    def test_clearing_code_reverts_autofill(self):
        self.assertEqual(
            _next_output_dir("output/012553", "", True),
            ("output", False),
        )

    def test_clearing_code_keeps_manual_path(self):
        self.assertEqual(
            _next_output_dir("D:/reports/custom", "", False),
            ("D:/reports/custom", False),
        )

    def test_manual_path_is_kept_after_code_turns_invalid(self):
        self.assertEqual(
            _next_output_dir("output/012553", "0125", False),
            ("output/012553", False),
        )

    def test_non_six_digit_codes_do_not_autofill(self):
        for code in ("0125", "", "abc", "0125530", "  "):
            with self.subTest(code=code):
                self.assertEqual(
                    _next_output_dir("output", code, False),
                    ("output", False),
                )


class BaseOutputTest(unittest.TestCase):
    def test_strips_trailing_code(self):
        self.assertEqual(_base_output_for("output/012553", "012553"), Path("output"))

    def test_plain_default_is_unchanged(self):
        self.assertEqual(_base_output_for("output", "012553"), Path("output"))

    def test_absolute_path_with_code(self):
        self.assertEqual(
            _base_output_for("D:/reports/012553", "012553"), Path("D:/reports"))

    def test_custom_directory_is_unchanged(self):
        self.assertEqual(
            _base_output_for("output/自訂", "012553"), Path("output/自訂"))

    def test_trailing_slash_is_stripped(self):
        self.assertEqual(
            _base_output_for("output/012553/", "012553"), Path("output"))

    def test_case_insensitive_code_match(self):
        self.assertEqual(
            _base_output_for("output/abc123", "ABC123"), Path("output"))

    def test_blank_falls_back_to_default(self):
        self.assertEqual(_base_output_for("  ", "012553"), Path("output"))

    def test_pipeline_save_dir_keeps_one_level(self):
        # pipeline 的規則是 save_dir = base_output / fund_code
        base = _base_output_for(_output_dir_for_code("012553"), "012553")
        self.assertEqual(Path(base) / "012553", Path("output/012553"))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
