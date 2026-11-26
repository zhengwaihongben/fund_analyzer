# -*- coding: utf-8 -*-
"""Backfill planning and execution (no network: updaters are injected)."""
from __future__ import annotations

import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

from fa.application import data_backfill as module
from fa.application.backtesting import normalise_benchmark, benchmark_currency
from fa.backtesting.models import (
    Instrument,
    RebalanceRule,
    StrategySpec,
    Weighting,
)
from fa.data.fx_pipeline import FxUpdateOutcome
from fa.data.price_pipeline import PriceUpdateOutcome

START = date(2024, 6, 15)
END = date(2024, 12, 31)


def equal_spec(**overrides) -> StrategySpec:
    values = dict(
        spec_id="backfill",
        universe=(Instrument("LLY", "US", "USD"), Instrument("0700", "HK", "HKD")),
        weighting=Weighting.EQUAL,
        start=START,
        end=END,
        initial_capital=100_000.0,
        rebalance=RebalanceRule(frequency="monthly", anchor=1),
        benchmark="NDX",
    )
    values.update(overrides)
    return StrategySpec(**values)


def momentum_spec() -> StrategySpec:
    return equal_spec(
        weighting=Weighting.MOMENTUM,
        momentum_window=20,
        universe=(Instrument("LLY", "US", "USD"),),
    )


class PlanTests(unittest.TestCase):
    def test_equal_plan_lists_tickers_currencies_and_benchmark(self):
        plan = module.plan_backfill(equal_spec())
        self.assertEqual(plan.tickers, ("LLY", "0700"))
        self.assertEqual(plan.benchmark, ".NDX")
        self.assertEqual(plan.currencies, ("USD", "HKD"))
        self.assertEqual(plan.start, START - timedelta(days=7))
        self.assertEqual(plan.end, END)

    def test_momentum_plan_starts_before_the_warmup_window(self):
        plan = module.plan_backfill(momentum_spec())
        self.assertLess(plan.start, START - timedelta(days=7))
        self.assertEqual(plan.end, END)

    def test_no_benchmark_adds_no_currency(self):
        plan = module.plan_backfill(equal_spec(benchmark=None))
        self.assertIsNone(plan.benchmark)
        self.assertEqual(plan.currencies, ("USD", "HKD"))

    def test_benchmark_aliases_all_normalise(self):
        for spelling in ("NDX", ".NDX", "^NDX", "ndx.us", " ndx "):
            self.assertEqual(normalise_benchmark(spelling), ".NDX")
        self.assertIsNone(normalise_benchmark(""))
        self.assertIsNone(normalise_benchmark(None))
        self.assertEqual(normalise_benchmark("SPX"), "SPX")
        self.assertEqual(benchmark_currency("^NDX"), "USD")
        self.assertIsNone(benchmark_currency("SPX"))

    def test_duplicate_currencies_are_reported_once(self):
        spec = equal_spec(universe=(Instrument("LLY", "US", "USD"),
                                    Instrument("JNJ", "US", "USD")),
                          benchmark="NDX")
        plan = module.plan_backfill(spec)
        self.assertEqual(plan.tickers, ("LLY", "JNJ"))
        self.assertEqual(plan.currencies, ("USD",))

    def test_plan_describes_what_will_be_downloaded(self):
        lines = module.plan_backfill(equal_spec()).describe()
        self.assertIn("下載標的：LLY、0700", lines)
        self.assertIn("基準：.NDX", lines)
        self.assertTrue(any(line.startswith("期間：") for line in lines))

    def test_plan_rejects_inverted_dates(self):
        with self.assertRaises(ValueError):
            module.BackfillPlan(tickers=(), benchmark=None, currencies=(),
                                start=END, end=START)


class _FakeRepository:
    instances: list["_FakeRepository"] = []

    def __init__(self, path):
        self.path = path
        self.closed = False
        _FakeRepository.instances.append(self)

    def close(self):
        self.closed = True


class RunTests(unittest.TestCase):
    def setUp(self):
        _FakeRepository.instances.clear()
        self.price_calls = []
        self.fx_calls = []

    def _repo_patch(self):
        return mock.patch.object(module, "Repository", _FakeRepository)

    def _price(self, request, repository=None):
        self.price_calls.append(request)
        return PriceUpdateOutcome(
            series={ticker: object() for ticker in request.tickers},
            inserted=10, updated=2, revisions=1)

    def _fx(self, request, repository=None):
        self.fx_calls.append(request)
        return FxUpdateOutcome(
            series={currency: object() for currency in request.currencies},
            inserted=7, updated=1)

    def test_run_calls_price_then_benchmark_then_fx(self):
        plan = module.plan_backfill(equal_spec())
        with self._repo_patch():
            result = module.run_backfill(
                plan, repository_path=Path("unused.db"),
                price_updater=self._price, fx_updater=self._fx)
        self.assertTrue(result.ok)
        self.assertEqual([request.tickers for request in self.price_calls],
                         [["LLY", "0700"], [".NDX"]])
        self.assertEqual(self.fx_calls[0].currencies, ["USD", "HKD"])
        self.assertEqual(self.price_calls[0].start, plan.start)
        self.assertEqual(self.price_calls[0].end, plan.end)
        self.assertTrue(any("新增 10" in message for message in result.messages))
        self.assertIn("資料補齊完成", result.summary_text())

    def test_benchmark_inside_the_universe_is_not_downloaded_twice(self):
        plan = module.BackfillPlan(tickers=("LLY",), benchmark="LLY",
                                   currencies=(), start=START,
                                   end=END)
        with self._repo_patch():
            module.run_backfill(plan, repository_path=Path("x.db"),
                                price_updater=self._price, fx_updater=self._fx)
        self.assertEqual(len(self.price_calls), 1)
        self.assertEqual(self.fx_calls, [])

    def test_the_repository_is_closed_on_success(self):
        plan = module.plan_backfill(equal_spec())
        with self._repo_patch():
            module.run_backfill(plan, repository_path=Path("x.db"),
                                price_updater=self._price, fx_updater=self._fx)
        self.assertEqual(len(_FakeRepository.instances), 1)
        self.assertTrue(_FakeRepository.instances[0].closed)

    def test_the_repository_is_closed_when_an_updater_raises(self):
        def boom(request, repository=None):
            raise RuntimeError("network down")

        plan = module.plan_backfill(equal_spec())
        with self._repo_patch():
            result = module.run_backfill(
                plan, repository_path=Path("x.db"),
                price_updater=boom, fx_updater=self._fx)
        self.assertTrue(_FakeRepository.instances[0].closed)
        self.assertFalse(result.ok)
        self.assertEqual(self.fx_calls[0].currencies, ["USD", "HKD"])
        self.assertTrue(any("network down" in message
                            for message in result.messages))
        self.assertIn("資料補齊失敗", result.summary_text())

    def test_an_empty_plan_opens_nothing(self):
        plan = module.BackfillPlan(tickers=(), benchmark=None,
                                   currencies=(), start=START, end=END)
        with self._repo_patch():
            result = module.run_backfill(plan, repository_path=Path("x.db"),
                                         price_updater=self._price,
                                         fx_updater=self._fx)
        self.assertEqual(_FakeRepository.instances, [])
        self.assertEqual(self.price_calls, [])
        self.assertEqual(self.fx_calls, [])
        self.assertEqual(result.messages, (module.EMPTY_PLAN_TEXT,))

    def test_skipped_series_are_reported_and_mark_the_result_partial(self):
        def partial(request, repository=None):
            self.price_calls.append(request)
            return PriceUpdateOutcome(series={}, inserted=0, updated=0,
                                      skipped={"LLY": "timeout"})

        plan = module.BackfillPlan(tickers=("LLY",), benchmark=None,
                                   currencies=(), start=START, end=END)
        with self._repo_patch():
            result = module.run_backfill(plan, repository_path=Path("x.db"),
                                         price_updater=partial,
                                         fx_updater=self._fx)
        self.assertFalse(result.ok)
        self.assertIn("LLY：下載失敗（timeout）", result.messages)


class FormattingTests(unittest.TestCase):
    def test_backfill_lines_show_counts_and_the_benchmark(self):
        from fa.gui import formatting

        plan = module.BackfillPlan(tickers=("LLY",), benchmark=".NDX",
                                   currencies=("USD",), start=START, end=END)
        result = module.BackfillResult(
            plan=plan,
            prices=PriceUpdateOutcome(series={"LLY": object()},
                                      inserted=12, updated=3),
            benchmark=PriceUpdateOutcome(series={".NDX": object()},
                                         inserted=8, downloads=1),
            fx=FxUpdateOutcome(series={"USD": object()}, inserted=4),
            messages=("價格：新增 12、更新 3、revision 0",
                      "基準 .NDX：1 個序列、1 次下載"),
        )
        text = "\n".join(formatting.backfill_lines(result))
        self.assertIn("資料補齊結果：成功", text)
        self.assertIn("新增 12", text)
        self.assertIn("基準 .NDX", text)
        self.assertIn(".NDX", text)


if __name__ == "__main__":
    unittest.main()
