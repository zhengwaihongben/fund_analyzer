# -*- coding: utf-8 -*-
"""Stage D — backtest report renderer move (D-01, D-02)."""
from __future__ import annotations

import importlib.util
import json
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from fa.backtesting import run_backtest
from fa.data.database.repository import Repository
from fa.reporting.backtest_report import render as reporting_render
from tests.fixtures.backtesting import NOW, build_store, make_spec


def _load_cli():
    path = Path(__file__).resolve().parents[1] / "scripts" / "backtest_report.py"
    spec = importlib.util.spec_from_file_location("btreport_cli", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class RendererMoveTests(unittest.TestCase):
    """D-01/D-02: one implementation shared by the CLI and the GUI."""

    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repository = Repository(Path(self._tmp.name) / "render.db")
        self.addCleanup(self.repository.close)
        store = build_store(self.repository, days=40)
        spec = make_spec(store, sessions=40)
        self.run, _ = run_backtest(spec, self.repository, now=NOW)

    def test_d01_cli_imports_the_reporting_renderer(self):
        cli = _load_cli()
        self.assertIs(cli.render, reporting_render)
        self.assertFalse(hasattr(cli, "_pct"))

    def test_d01_render_is_the_shared_text(self):
        text = reporting_render(self.run)
        self.assertIn(f"# Backtest report — `{self.run.run_id}`", text)
        for heading in ("## Identity and configuration", "## Performance",
                        "## Costs by side", "## Equity curve", "## Trades",
                        "## Provenance"):
            self.assertIn(heading, text)
        self.assertIn("| Drawdown |", text)
        self.assertIn(f"`{self.run.data_fingerprint}`", text)
        self.assertEqual(text, reporting_render(self.run))

    def test_d02_cli_write_report_matches_the_renderer(self):
        cli = _load_cli()
        target = Path(self._tmp.name) / "report.md"
        written = cli.write_report(
            reporting_render(self.run), self.run.run_id, target)
        text = Path(written).read_text(encoding="utf-8").replace("\r\n", "\n")
        self.assertEqual(text, reporting_render(self.run))

    def test_d02_cli_list_and_show_still_read_stored_runs(self):
        cli = _load_cli()
        db = Path(self._tmp.name) / "render.db"
        rows = cli.list_runs(db, 10)
        self.assertEqual([row["run_id"] for row in rows], [self.run.run_id])
        listing = cli.main(["--db", str(db), "list"])
        self.assertEqual(listing, 0)


class F2EventSectionTests(unittest.TestCase):
    """F2-A21…A23: the report shows stored events and never fabricates them."""

    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repository = Repository(Path(self._tmp.name) / "events.db")
        self.addCleanup(self.repository.close)
        build_store(self.repository, days=40)
        self.run, _ = run_backtest(
            make_spec(sessions=40, drift_threshold=0.0), self.repository, now=NOW)

    def test_rebalances_and_orders_between_trades_and_anomalies(self) -> None:
        text = reporting_render(self.run)
        trades = text.index("## Trades")
        rebalances = text.index("## Rebalances")
        orders = text.index("## Orders")
        self.assertLess(trades, rebalances)
        self.assertLess(rebalances, orders)
        if "## Anomalies" in text:
            self.assertLess(orders, text.index("## Anomalies"))
        self.assertIn("| Session | Execution | Status | Equity (CNY) |", text)
        self.assertIn("| Session | Ticker | Side | Status | Target weight |", text)

    def test_rendered_rows_match_the_persisted_events(self) -> None:
        text = reporting_render(self.run)
        first = self.run.orders[0]
        self.assertIn(f"| {first.session} | `{first.ticker}` | {first.side} |",
                      text)
        self.assertLessEqual(text.count("\n| 2025"), 400)

    def test_a_run_without_events_says_so_explicitly(self) -> None:
        empty = replace(self.run, rebalances=(), orders=())
        text = reporting_render(empty)
        self.assertIn("No rebalance events were stored for this run.", text)
        self.assertIn("No order events were stored for this run.", text)
        self.assertIn("strategy_backtest_rebalances", text)
        self.assertIn("strategy_backtest_orders", text)


    def test_the_order_table_is_capped_at_two_hundred_rows(self) -> None:
        from datetime import date

        from fa.backtesting import OrderEvent

        orders = tuple(
            OrderEvent(session=date(2025, 1, 6), ticker=f"T{index:03d}",
                       side="buy", status="skipped_missing_price")
            for index in range(201))
        text = reporting_render(replace(self.run, orders=orders))
        section = text[text.index("## Orders"):text.index("## Provenance")]
        self.assertEqual(section.count("| `T"), 200)
        self.assertIn("> 1 more orders in the persisted run", section)


class F3QualitySectionTests(unittest.TestCase):
    """F3-A13: the quality block is rendered from the stored report."""

    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repository = Repository(Path(self._tmp.name) / "quality.db")
        self.addCleanup(self.repository.close)
        build_store(self.repository, days=40)
        self.run, _ = run_backtest(
            make_spec(sessions=40, drift_threshold=0.0), self.repository, now=NOW)

    def test_the_section_sits_between_orders_and_anomalies(self) -> None:
        text = reporting_render(self.run)
        self.assertLess(text.index("## Orders"), text.index("## Data quality"))
        if "## Anomalies" in text:
            self.assertLess(text.index("## Data quality"), text.index("## Anomalies"))
        self.assertIn("| Ticker | Market | Sessions | Priced |", text)
        self.assertIn(f"Grade: {self.run.quality.grade}", text)
        self.assertIn(f"Score: {self.run.quality.score:.1f} / 100", text)
        self.assertIn("Data-skipped orders:", text)
        self.assertIn("strategy_backtest_quality", text)

    def test_a_run_without_quality_says_so_explicitly(self) -> None:
        text = reporting_render(replace(self.run, quality=None))
        self.assertIn("No data-quality record was stored for this run.", text)
        self.assertIn("strategy_backtest_quality", text)


class F5PerformanceSectionTests(unittest.TestCase):
    """F5-A13: the derived performance blocks come from analyze_performance()."""

    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repository = Repository(Path(self._tmp.name) / "performance.db")
        self.addCleanup(self.repository.close)
        build_store(self.repository, days=120)
        self.run, _ = run_backtest(
            make_spec(sessions=90, drift_threshold=0.0), self.repository, now=NOW)

    def test_sections_sit_between_performance_and_costs(self) -> None:
        text = reporting_render(self.run)
        order = [text.index(heading) for heading in (
            "## Performance", "## Benchmark comparison", "## Exposure",
            "## Rolling performance", "## Drawdowns", "## Costs by side")]
        self.assertEqual(order, sorted(order))
        self.assertIn("| Initial capital |", text)
        self.assertIn("| Aligned sessions (benchmark) |", text)
        self.assertIn("| Peak | Trough | Recovery | Depth |", text)
        self.assertIn("### 20-session window", text)
        self.assertIn("### 60-session window", text)

    def test_numbers_match_the_analysis_view(self) -> None:
        from fa.reporting.performance import analyze_performance

        view = analyze_performance(self.run)
        text = reporting_render(self.run)
        self.assertIn(f"| Final value | {view.summary.final_value:,.2f} CNY |",
                      text)
        self.assertIn(f"| Total return | {view.summary.total_return:.6%} |",
                      text)
        self.assertIn(f"- Average exposure: {view.exposure.average:.6%}", text)

    def test_a_run_without_a_benchmark_says_so_explicitly(self) -> None:
        text = reporting_render(self.run)
        if self.run.equity_curve[-1].benchmark_base is None:
            self.assertIn("No benchmark comparison was stored for this run.",
                          text)
        else:  # pragma: no cover - the fixture currently stores no benchmark
            self.assertIn("| Benchmark total return |", text)

    def test_a_requested_benchmark_without_data_names_the_reason(self) -> None:
        payload = json.loads(self.run.spec_json)
        payload["benchmark"] = ".NDX"
        no_data = replace(
            self.run,
            spec_json=json.dumps(payload),
            anomalies=("benchmark-unavailable: 找不到 .NDX 的價格紀錄",),
        )
        text = reporting_render(no_data)
        self.assertIn("the requested index has no usable stored data", text)
        self.assertIn("找不到 .NDX 的價格紀錄", text)

    def test_a_short_curve_explains_the_missing_rolling_windows(self) -> None:
        from datetime import date, timedelta

        from fa.backtesting.models import BacktestMetrics, EquityPoint
        from dataclasses import replace

        start = date(2025, 1, 6)
        curve = tuple(
            EquityPoint(session=start + timedelta(days=index), cash_base=0.0,
                        holdings_base=100.0, total_base=100.0 + index,
                        exposure=0.5)
            for index in range(5))
        short = replace(self.run, equity_curve=curve,
                        metrics=BacktestMetrics(sessions=5, trades=0))
        text = reporting_render(short)
        self.assertIn("Not enough sessions for a 20-session rolling window.", text)
        self.assertIn("Not enough sessions for a 60-session rolling window.", text)
        self.assertIn("No drawdown episode was recorded.", text)


if __name__ == "__main__":
    unittest.main()
