# -*- coding: utf-8 -*-
"""Backfill planning and execution (no network: updaters are injected)."""
from __future__ import annotations

import json
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fa.application import data_backfill as module
from fa.application.backtesting import (
    benchmark_currency,
    normalise_benchmark,
    spec_to_json,
)
from fa.backtesting.models import (
    AssetQuality,
    DataQualityReport,
    Instrument,
    RebalanceRule,
    StrategySpec,
    Weighting,
)
from fa.backtesting.warmup import plan_warmup, strategy_anchor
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

    def __init__(self, path, **_kwargs):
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
        self.assertIn("資料補齊部分失敗", result.summary_text())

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

    def test_one_skipped_ticker_among_successes_is_not_complete(self):
        """P1: a skipped row among successful ones must fail the whole result."""

        def partial(request, repository=None):
            self.price_calls.append(request)
            series = {ticker: object() for ticker in request.tickers
                      if ticker != "TMO"}
            return PriceUpdateOutcome(series=series, inserted=6, updated=0,
                                      skipped={"TMO": "timeout"})

        plan = module.BackfillPlan(tickers=("LLY", "TMO"), benchmark=None,
                                   currencies=(), start=START, end=END)
        with self._repo_patch():
            result = module.run_backfill(plan, repository_path=Path("x.db"),
                                         price_updater=partial,
                                         fx_updater=self._fx)
        self.assertFalse(result.ok)
        self.assertIn("TMO：下載失敗（timeout）", result.errors)
        self.assertTrue(result.summary_text().startswith("資料補齊部分失敗"))

    def test_partial_failure_reason_is_an_error_not_a_success_line(self):
        """P2-1: the reason must come from ``errors``, not from ``messages[0]``."""
        result = module.BackfillResult(
            plan=module.BackfillPlan(tickers=("LLY",), benchmark=None,
                                     currencies=(), start=START, end=END),
            messages=("價格：新增 6", "USD：下載失敗（timeout）"),
            ok=False,
            errors=("USD：下載失敗（timeout）",),
        )
        text = result.summary_text()
        self.assertIn("USD：下載失敗（timeout）", text)
        self.assertNotIn("價格：新增 6", text)


class RunBackfillPlanTests(unittest.TestCase):
    """The post-run button only fetches the assets this run was short of."""

    def _asset(self, ticker, *, sessions=160, priced=160, fx_covered=160,
               momentum=None, stale=0, excluded=None):
        fx_sessions = 160
        return AssetQuality(
            ticker=ticker,
            market="US",
            currency="USD",
            sessions=sessions,
            priced_sessions=priced,
            fx_sessions=fx_sessions,
            fx_covered_sessions=fx_covered,
            momentum_required=momentum[0] if momentum else None,
            momentum_visible=momentum[1] if momentum else None,
            stale_valuations=stale,
            excluded_reason=excluded,
            price_coverage=priced / sessions,
            fx_coverage=fx_covered / fx_sessions,
            momentum_coverage=(min(1.0, momentum[1] / momentum[0])
                               if momentum else None),
        )

    def _run(self, spec, assets, *, grade="invalid", anomalies=()):
        quality = DataQualityReport(
            grade=grade, score=72.0, price_coverage=1.0, fx_coverage=1.0,
            momentum_coverage=None, assets=tuple(assets))
        return SimpleNamespace(
            spec_json=json.dumps(spec_to_json(spec)), quality=quality,
            anomalies=tuple(anomalies))

    def test_only_the_deficient_ticker_is_planned(self):
        spec = equal_spec(universe=(
            Instrument("LLY", "US", "USD"), Instrument("TMO", "US", "USD")))
        run = self._run(spec, [self._asset("LLY"), self._asset("TMO", priced=115)],
                        grade="invalid")
        plan = module.plan_backfill_for_run(run)
        self.assertEqual(plan.deficient, ("TMO",))
        self.assertEqual(plan.plan.tickers, ("TMO",))
        self.assertEqual(plan.plan.start, spec.start - timedelta(days=7))
        self.assertIn("TMO：價格覆蓋 71.88% < 95%", plan.reasons)
        self.assertIsNone(plan.skip_reason)

    def test_a_warning_without_gaps_is_not_actionable(self):
        spec = equal_spec(universe=(Instrument("LLY", "US", "USD"),))
        run = self._run(spec, [self._asset("LLY", stale=13)], grade="warning")
        plan = module.plan_backfill_for_run(run)
        self.assertEqual(plan.skip_reason, module.NO_GAP_TEXT)
        self.assertTrue(plan.plan.is_empty)
        self.assertEqual(plan.deficient, ())

    def test_a_missing_benchmark_is_added_to_the_plan(self):
        spec = equal_spec(universe=(Instrument("LLY", "US", "USD"),),
                          benchmark="NDX")
        run = self._run(
            spec, [self._asset("LLY")], grade="warning",
            anomalies=("benchmark-unavailable: .NDX: 資料庫沒有任何價格紀錄",))
        plan = module.plan_backfill_for_run(run)
        self.assertTrue(plan.benchmark_missing)
        self.assertEqual(plan.plan.benchmark, ".NDX")
        self.assertEqual(plan.plan.tickers, ())
        self.assertIn(".NDX：沒有基準價格資料", plan.reasons)
        self.assertEqual(plan.plan.currencies, ("USD",))

    def test_momentum_gaps_start_before_the_warmup_window(self):
        spec = momentum_spec()
        instrument = Instrument("LLY", "US", "USD")
        warmup = plan_warmup(spec, instrument, anchor=strategy_anchor(spec))
        run = self._run(spec, [self._asset("LLY", momentum=(21, 10))],
                        grade="poor")
        plan = module.plan_backfill_for_run(run)
        self.assertEqual(plan.deficient, ("LLY",))
        self.assertEqual(plan.plan.start,
                         warmup.warmup_start - timedelta(days=7))
        self.assertIn("LLY：動能覆蓋 47.62% < 95%", plan.reasons)

    def test_deficient_tickers_keep_the_universe_order(self):
        spec = equal_spec(universe=(
            Instrument("LLY", "US", "USD"), Instrument("JNJ", "US", "USD"),
            Instrument("TMO", "US", "USD")))
        run = self._run(spec, [self._asset("TMO", priced=120),
                               self._asset("LLY", priced=120),
                               self._asset("JNJ")], grade="poor")
        plan = module.plan_backfill_for_run(run)
        self.assertEqual(plan.deficient, ("LLY", "TMO"))
        self.assertEqual(plan.plan.currencies, ("USD",))

    def test_the_plan_carries_no_runtime_and_parses_the_stored_spec(self):
        spec = equal_spec(universe=(Instrument("LLY", "US", "USD"),))
        run = self._run(spec, [self._asset("LLY", priced=120)])
        plan = module.plan_backfill_for_run(run)
        payload = json.loads(run.spec_json)
        self.assertIn("universe", payload)
        self.assertEqual(set(vars(plan)), {
            "plan", "deficient", "reasons", "benchmark_missing", "skip_reason"})

    def test_missing_quality_is_not_a_gap(self):
        spec = equal_spec(universe=(Instrument("LLY", "US", "USD"),))
        run = SimpleNamespace(spec_json=json.dumps(spec_to_json(spec)),
                              quality=None, anomalies=())
        plan = module.plan_backfill_for_run(run)
        self.assertEqual(plan.skip_reason, module.NO_QUALITY_TEXT)
        self.assertTrue(plan.plan.is_empty)


class RepositoryGuardTests(unittest.TestCase):
    def test_run_backfill_requires_an_explicit_path(self):
        plan = module.BackfillPlan(tickers=("LLY",), benchmark=None,
                                   currencies=(), start=START, end=END)
        with self.assertRaises(ValueError):
            module.run_backfill(plan, repository_path=None)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            module.run_backfill(plan, repository_path="   ")  # type: ignore[arg-type]

    def test_a_partial_failure_does_not_claim_nothing_changed(self):
        plan = module.BackfillPlan(tickers=("LLY",), benchmark=None,
                                   currencies=(), start=START, end=END)
        result = module.BackfillResult(
            plan=plan,
            prices=PriceUpdateOutcome(series={}, inserted=6, updated=2),
            messages=("LLY：下載失敗（timeout）",), ok=False)
        text = result.summary_text()
        self.assertIn("資料補齊部分失敗", text)
        self.assertIn("已寫入 6 筆", text)
        self.assertNotIn("未變更既有資料", text)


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
