# -*- coding: utf-8 -*-
"""B16: cross-currency comparison plumbing, rendering and CLI shape."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fa.application import currency_comparison as service
from fa.reporting import currency_conversion as conversion
from fa.reporting.run_comparison import (CURRENCY_WARNING, compare_runs,
                                         render_comparison)

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "compare_runs_in_base.py"


def _load_script():
    spec = importlib.util.spec_from_file_location("compare_runs_in_base_script",
                                                  SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _metrics(sessions: int = 3) -> SimpleNamespace:
    return SimpleNamespace(
        sessions=sessions, trades=0, cagr=0.1, annualised_vol=0.2, sharpe=1.0,
        sortino=1.1, max_drawdown=-0.05, calmar=2.0, turnover=0.3,
        hit_rate=0.5, exposure=0.9, cost_drag=0.01, total_costs_base=100.0)


def _run(run_id: str, currency: str, sessions, totals, *, spec_id: str = "") -> SimpleNamespace:
    points = tuple(
        SimpleNamespace(session=day, total_base=total, cash_base=0.0,
                        holdings_base=total, exposure=1.0,
                        benchmark_base=None, drawdown=None)
        for day, total in zip(sessions, totals))
    return SimpleNamespace(
        run_id=run_id, spec_id=spec_id or f"spec-{run_id}",
        model_version="v2.4.0", start=sessions[0], end=sessions[-1],
        base_currency=currency, metrics=_metrics(len(sessions)),
        equity_curve=points, created_at=datetime(2026, 11, 25, tzinfo=timezone.utc),
        data_fingerprint="fp", look_ahead_status="ok", anomalies=(),
        quality=None, spec_json="{}")


def _fx_series(pairs) -> SimpleNamespace:
    return SimpleNamespace(points=tuple(
        SimpleNamespace(price_date=day, close=rate) for day, rate in pairs))


class CompareTests(unittest.TestCase):
    def test_same_currency_never_loads_fx(self) -> None:
        left = _run("a", "CNY", (date(2026, 11, 24),), (100.0,))
        right = _run("b", "CNY", (date(2026, 11, 24),), (100.0,))
        repository = mock.MagicMock()
        with mock.patch.object(service.backtesting_service, "load_run",
                               side_effect=[left, right]), \
                mock.patch.object(service, "Repository", return_value=repository) \
                as factory:
            repository.__enter__.return_value = repository
            result = service.compare_runs_in_base(
                "a", "b", repository_path="ignored.db")
        self.assertIsNone(result.basis)
        self.assertEqual(result.converted_currencies, ())
        self.assertEqual(result.note, "兩筆 run 都以 CNY 計價，無需換算。")
        self.assertFalse(repository.load_fx.called)
        factory.assert_not_called()

    def test_same_currency_rendering_is_unchanged(self) -> None:
        left = _run("a", "CNY", (date(2026, 11, 24),), (100.0,))
        right = _run("b", "CNY", (date(2026, 11, 24),), (100.0,))
        with mock.patch.object(service.backtesting_service, "load_run",
                               side_effect=[left, right]):
            result = service.compare_runs_in_base(
                "a", "b", repository_path="ignored.db")
        self.assertEqual(service.render_currency_comparison(result),
                         render_comparison(result.comparison))
        self.assertNotIn("換算基準", service.render_currency_comparison(result))

    def test_cross_currency_converts_and_renders_the_basis(self) -> None:
        left = _run("usd", "USD", (date(2026, 11, 24),), (100.0,))
        right = _run("cny", "CNY", (date(2026, 11, 24),), (100.0,))
        repository = mock.MagicMock()
        repository.__enter__.return_value = repository
        repository.load_fx.return_value = _fx_series(
            ((date(2026, 11, 24), 6.65),))
        with mock.patch.object(service.backtesting_service, "load_run",
                               side_effect=[left, right]), \
                mock.patch.object(service, "Repository",
                                  return_value=repository):
            result = service.compare_runs_in_base(
                "usd", "cny", repository_path="ignored.db")
        self.assertIsNotNone(result.basis)
        self.assertEqual(result.basis.base_currency, "CNY")
        self.assertEqual(result.converted_currencies, ("USD",))
        self.assertEqual(result.comparison.identity.left_base_currency, "CNY")
        self.assertAlmostEqual(
            result.comparison.summary.left_final_value, 665.0)
        self.assertNotIn(CURRENCY_WARNING, result.comparison.warnings)
        text = service.render_currency_comparison(result)
        self.assertIn("## 換算基準", text)
        self.assertIn("基準貨幣：CNY", text)
        self.assertIn("來源：fx_rates（每單位外幣折 CNY）", text)
        self.assertIn("已排除：0 個交易日", text)

    def test_a_usd_base_report_labels_converted_amounts_in_usd(self) -> None:
        left = _run("usd", "USD", (date(2026, 11, 24),), (100.0,))
        right = _run("cny", "CNY", (date(2026, 11, 24),), (665.0,))
        repository = mock.MagicMock()
        repository.__enter__.return_value = repository
        repository.load_fx.return_value = _fx_series(
            ((date(2026, 11, 24), 6.65),))
        with mock.patch.object(service.backtesting_service, "load_run",
                               side_effect=[left, right]), \
                mock.patch.object(service, "Repository",
                                  return_value=repository):
            result = service.compare_runs_in_base(
                "usd", "cny", repository_path="ignored.db",
                base_currency="USD")
        self.assertEqual(result.basis.base_currency, "USD")
        self.assertEqual(result.comparison.identity.left_base_currency, "USD")
        self.assertEqual(result.comparison.identity.right_base_currency, "USD")
        self.assertAlmostEqual(
            result.comparison.summary.right_final_value, 100.0)
        text = service.render_currency_comparison(result)
        for label in ("初始資金（USD）", "期末價值（USD）", "淨損益（USD）",
                      "總成本（USD）"):
            self.assertIn(label, text)
        self.assertNotIn("（CNY）", text)
        self.assertIn("基準貨幣：USD", text)

    def test_a_missing_rate_raises_the_actionable_error(self) -> None:
        left = _run("usd", "USD", (date(2026, 11, 24),), (100.0,))
        right = _run("cny", "CNY", (date(2026, 11, 24),), (100.0,))
        repository = mock.MagicMock()
        repository.__enter__.return_value = repository
        repository.load_fx.return_value = SimpleNamespace(points=())
        with mock.patch.object(service.backtesting_service, "load_run",
                               side_effect=[left, right]), \
                mock.patch.object(service, "Repository",
                                  return_value=repository):
            with self.assertRaises(conversion.MissingFxError) as caught:
                service.compare_runs_in_base("usd", "cny",
                                             repository_path="ignored.db")
        self.assertIn("缺失補齊", str(caught.exception))


class CliTests(unittest.TestCase):
    def test_json_prints_the_documented_shape(self) -> None:
        script = _load_script()
        left = _run("a", "CNY", (date(2026, 11, 24),), (100.0,))
        right = _run("b", "CNY", (date(2026, 11, 24),), (100.0,))
        result = service.CurrencyComparison(
            comparison=compare_runs(left, right), basis=None,
            converted_currencies=(),
            note="兩筆 run 都以 CNY 計價，無需換算。")
        buffer = io.StringIO()
        with mock.patch.object(service, "compare_runs_in_base",
                               return_value=result), \
                contextlib.redirect_stdout(buffer):
            code = script.main(["--left", "a", "--right", "b",
                                "--database", "ignored.db", "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(buffer.getvalue())
        self.assertEqual(set(payload),
                         {"ok", "base_currency", "same_currency",
                          "converted_currencies", "warnings"})
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["same_currency"])
        self.assertEqual(payload["base_currency"], "CNY")

    def test_an_unknown_run_exits_one_with_a_message(self) -> None:
        script = _load_script()
        stderr = io.StringIO()
        with mock.patch.object(service, "compare_runs_in_base",
                               side_effect=LookupError("找不到回測紀錄：x")), \
                contextlib.redirect_stderr(stderr):
            code = script.main(["--left", "a", "--right", "b",
                                "--database", "ignored.db"])
        self.assertEqual(code, 1)
        self.assertIn("錯誤", stderr.getvalue())
        self.assertIn("找不到回測紀錄", stderr.getvalue())


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
