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
# -*- coding: utf-8 -*-
"""``batch-nav`` batching logic and CLI wiring (no network: fetch_nav is stubbed)."""
from __future__ import annotations

import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

from fa import cli
from fa.data import nav_batch
from fa.data.nav_batch import batch_fetch_nav, normalize_codes


def _frame(rows: int) -> pd.DataFrame:
    return pd.DataFrame({
        "Date": pd.date_range("2026-01-01", periods=rows, freq="D"),
        "NAV": [1.0 + i / 1000 for i in range(rows)],
        "DailyReturn": [0.1] * rows,
    })


class _Workspace(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.out = self.root / "output"
        self.workspace = self.root / "non_labelled"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def fake_fetch(self, rows_by_code):
        """Stub that writes the CSV exactly like fetch_nav and returns a frame."""
        def _fetch(fund_code, save_dir, **kwargs):
            assert not kwargs, f"batch-nav must call fetch_nav without extras: {kwargs}"
            rows = rows_by_code.get(fund_code)
            if isinstance(rows, Exception):
                raise rows
            frame = _frame(rows or 0)
            save_dir = Path(save_dir)
            save_dir.mkdir(parents=True, exist_ok=True)
            if frame.empty:
                return frame
            frame.to_csv(save_dir / f"{fund_code}_daily_nav.csv",
                         index=False, encoding="utf-8-sig")
            return frame
        return _fetch


class BatchFetchTests(_Workspace):
    def test_two_codes_write_both_locations(self) -> None:
        with mock.patch("fa.data.nav.fetch_nav", self.fake_fetch({"000369": 5, "012553": 3})):
            results = batch_fetch_nav(
                ["000369", "012553"], self.out, self.workspace)
        self.assertEqual([r.status for r in results], ["ok", "ok"])
        self.assertEqual([r.rows for r in results], [5, 3])
        for code in ("000369", "012553"):
            self.assertTrue((self.out / code / f"{code}_daily_nav.csv").exists())
            self.assertTrue((self.workspace / f"{code}_daily_nav.csv").exists())
        self.assertEqual(
            (self.workspace / "000369_daily_nav.csv").read_text(encoding="utf-8-sig"),
            (self.out / "000369" / "000369_daily_nav.csv").read_text(encoding="utf-8-sig"),
        )

    def test_empty_frame_fails_only_that_code(self) -> None:
        with mock.patch("fa.data.nav.fetch_nav", self.fake_fetch({"000369": 4, "004877": 0})):
            results = batch_fetch_nav(
                ["000369", "004877"], self.out, self.workspace)
        by_code = {r.code: r for r in results}
        self.assertEqual(by_code["000369"].status, "ok")
        self.assertEqual(by_code["004877"].status, "failed")
        self.assertEqual(by_code["004877"].message, nav_batch.EMPTY_NAV_MESSAGE)
        self.assertEqual(by_code["004877"].rows, 0)
        self.assertEqual(sum(r.status == "failed" for r in results), 1)
        self.assertFalse((self.workspace / "004877_daily_nav.csv").exists())

    def test_exception_is_recorded_not_raised(self) -> None:
        boom = RuntimeError("連線逾時")
        with mock.patch("fa.data.nav.fetch_nav", self.fake_fetch({"004877": boom, "000369": 2})):
            results = batch_fetch_nav(
                ["004877", "000369"], self.out, self.workspace)
        by_code = {r.code: r for r in results}
        self.assertEqual(by_code["004877"].status, "failed")
        self.assertIn("連線逾時", by_code["004877"].message)
        self.assertEqual(by_code["000369"].status, "ok")

    def test_existing_workspace_file_is_skipped_untouched(self) -> None:
        self.workspace.mkdir(parents=True)
        target = self.workspace / "000369_daily_nav.csv"
        target.write_text("stale content\n" * 7, encoding="utf-8")
        before = target.stat().st_mtime_ns
        with mock.patch("fa.data.nav.fetch_nav", self.fake_fetch({"000369": 5})):
            results = batch_fetch_nav(["000369"], self.out, self.workspace)
        self.assertEqual(results[0].status, "skipped")
        self.assertEqual(results[0].message, "已存在 6 行")
        self.assertEqual(target.stat().st_mtime_ns, before)
        self.assertEqual(target.read_text(encoding="utf-8"), "stale content\n" * 7)
        # the analysis copy must still be produced
        self.assertTrue((self.out / "000369" / "000369_daily_nav.csv").exists())

    def test_force_overwrites_existing_workspace_file(self) -> None:
        self.workspace.mkdir(parents=True)
        target = self.workspace / "000369_daily_nav.csv"
        target.write_text("stale content\n" * 7, encoding="utf-8")
        with mock.patch("fa.data.nav.fetch_nav", self.fake_fetch({"000369": 5})):
            results = batch_fetch_nav(
                ["000369"], self.out, self.workspace, force=True)
        self.assertEqual(results[0].status, "ok")
        self.assertEqual(results[0].rows, 5)
        self.assertNotIn("stale content", target.read_text(encoding="utf-8"))


class NormalizeCodesTests(unittest.TestCase):
    def test_dedupe_strip_and_sort(self) -> None:
        self.assertEqual(
            normalize_codes(" 012553,000369 , 000369,,   "),
            ["000369", "012553"],
        )

    def test_whitespace_only_is_empty(self) -> None:
        self.assertEqual(normalize_codes("   "), [])
        self.assertEqual(normalize_codes(""), [])
        self.assertEqual(cli._parse_codes(" , "), [])

    def test_batch_fetch_nav_normalizes_its_input(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            calls = []

            def _fetch(fund_code, save_dir, **kwargs):
                calls.append(fund_code)
                frame = _frame(2)
                save_dir = Path(save_dir)
                save_dir.mkdir(parents=True, exist_ok=True)
                frame.to_csv(save_dir / f"{fund_code}_daily_nav.csv",
                             index=False, encoding="utf-8-sig")
                return frame

            with mock.patch("fa.data.nav.fetch_nav", _fetch):
                results = batch_fetch_nav(
                    [" 012553", "000369", "000369", " "],
                    root / "out", root / "ws")
            self.assertEqual(calls, ["000369", "012553"])
            self.assertEqual([r.code for r in results], ["000369", "012553"])


class BatchNavCliTests(_Workspace):
    def _run(self, argv):
        out = io.StringIO()
        err = io.StringIO()
        with mock.patch.object(cli, "setup_logging"), \
                mock.patch.object(cli, "apply_default_timeout"):
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = cli.run_batch_nav(argv)
        return code, out.getvalue() + err.getvalue()

    def test_all_success_returns_zero_and_prints_table(self) -> None:
        with mock.patch("fa.data.nav.fetch_nav", self.fake_fetch({"000369": 3, "012553": 4})):
            code, text = self._run([
                "--codes", "000369,012553",
                "--out", str(self.out),
                "--workspace-out", str(self.workspace),
            ])
        self.assertEqual(code, 0)
        self.assertIn("成功：000369, 012553", text)
        self.assertIn("失敗：", text)
        self.assertIn("跳過：", text)

    def test_any_failure_returns_one(self) -> None:
        with mock.patch("fa.data.nav.fetch_nav",
                        self.fake_fetch({"000369": 3, "004877": RuntimeError("網路錯誤")})):
            code, text = self._run([
                "--codes", "000369,004877",
                "--out", str(self.out),
                "--workspace-out", str(self.workspace),
            ])
        self.assertEqual(code, 1)
        self.assertIn("失敗：004877（網路錯誤）", text)

    def test_empty_codes_is_rejected_without_fetching(self) -> None:
        with mock.patch("fa.data.nav.fetch_nav") as fetch:
            code, text = self._run([
                "--codes", "  ,  ",
                "--out", str(self.out),
                "--workspace-out", str(self.workspace),
            ])
        self.assertEqual(code, 2)
        fetch.assert_not_called()
        self.assertIn("沒有可用的基金代碼", text)

    def test_main_dispatches_batch_nav_subcommand(self) -> None:
        fake = self.fake_fetch({"000369": 3})
        out = io.StringIO()
        argv = ["fund_analyzer.py", "batch-nav", "--codes", "000369",
                "--out", str(self.out), "--workspace-out", str(self.workspace)]
        with mock.patch.object(cli.sys, "argv", argv), \
                mock.patch.object(cli.os, "chdir"), \
                mock.patch.object(cli, "setup_logging"), \
                mock.patch.object(cli, "apply_default_timeout"), \
                mock.patch("fa.data.nav.fetch_nav", fake):
            with contextlib.redirect_stdout(out):
                code = cli.main()
        self.assertEqual(code, 0)
        self.assertIn("成功：000369", out.getvalue())
        self.assertTrue((self.workspace / "000369_daily_nav.csv").exists())

    def test_default_workspace_out_comes_from_config(self) -> None:
        with mock.patch.object(cli, "merge_config",
                               return_value={"trend_label_workspace": r"D:\labels"}):
            self.assertEqual(
                cli.default_workspace_out(),
                Path(r"D:\labels") / "data" / "non_labelled",
            )


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
