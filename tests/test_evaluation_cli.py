# -*- coding: utf-8 -*-
"""QDII-D4：CLI 三旗標與早退行為。"""
from __future__ import annotations

import io
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from fa import cli
from fa.analysis import nav_evaluation as ne


def _empty_report(fund_code: str = "000369"):
    return ne.build_report((), fund_code=fund_code, dedupe="latest")


class CliEvaluationTests(unittest.TestCase):
    def _run(self, argv):
        buffer = io.StringIO()
        with mock.patch.object(sys, "argv", ["fa.cli", *argv]):
            with redirect_stdout(buffer):
                code = cli.main()
        return code, buffer.getvalue()

    def test_01_flags_are_registered(self):
        parser_source = Path(cli.__file__).read_text(encoding="utf-8")
        for flag in ("--qdii-evaluate", "--qdii-evaluation-output",
                     "--qdii-evaluation-all-runs"):
            self.assertIn(flag, parser_source)

    def test_02_evaluate_returns_before_analyze_fund(self):
        report = _empty_report()
        with mock.patch.object(cli, "analyze_fund",
                               side_effect=AssertionError("analyze_fund 不該被呼叫")):
            with mock.patch("fa.application.reporting.evaluate_qdii",
                            return_value=report) as evaluate:
                code, output = self._run(["000369", "--qdii-evaluate"])
        self.assertIn(code, (0, None))
        self.assertIn("## Accuracy", output)
        evaluate.assert_called_once()

    def test_03_output_flag_writes_three_artifacts(self):
        report = _empty_report()
        folder = Path(tempfile.mkdtemp(prefix="d4_cli_"))
        with mock.patch.object(cli, "analyze_fund", side_effect=AssertionError):
            with mock.patch("fa.application.reporting.evaluate_qdii",
                            return_value=report):
                code, output = self._run([
                    "000369", "--qdii-evaluate",
                    "--qdii-evaluation-output", str(folder)])
        self.assertIn(code, (0, None))
        names = sorted(path.name for path in folder.iterdir())
        self.assertEqual(names, ["000369_qdii_evaluation.json",
                                 "000369_qdii_evaluation.md",
                                 "000369_qdii_evaluation_samples.csv"])
        self.assertIn("已寫出", output)

    def test_04_all_runs_flag_switches_dedupe_policy(self):
        report = _empty_report()
        with mock.patch.object(cli, "analyze_fund", side_effect=AssertionError):
            with mock.patch("fa.application.reporting.evaluate_qdii",
                            return_value=report) as evaluate:
                self._run(["000369", "--qdii-evaluate",
                           "--qdii-evaluation-all-runs"])
        self.assertEqual(evaluate.call_args.kwargs.get("dedupe"), "none")

    def test_05_backtest_flag_is_overridden_with_a_warning(self):
        report = _empty_report()
        with mock.patch.object(cli, "analyze_fund", side_effect=AssertionError):
            with mock.patch("fa.application.reporting.evaluate_qdii",
                            return_value=report):
                code, output = self._run(
                    ["000369", "--qdii-evaluate", "--qdii-backtest"])
        self.assertIn(code, (0, None))
        self.assertIn("以 --qdii-evaluate 為準", output)
        self.assertIn("## Accuracy", output)


if __name__ == "__main__":
    unittest.main()
