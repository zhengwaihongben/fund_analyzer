"""G5 research report tests (pure rendering, no database)."""

from __future__ import annotations

import json
import unittest
from datetime import date, datetime, timezone
from types import SimpleNamespace

from fa.reporting import research_report as report


def _axis(name: str, values: tuple) -> SimpleNamespace:
    return SimpleNamespace(name=name, values=values)


def _experiment(**kwargs) -> SimpleNamespace:
    base = dict(
        name="drift sweep", objective="看 drift 門檻", status="completed",
        base_version_id="ver-1", evaluation_start=date(2025, 1, 6),
        evaluation_end=date(2025, 3, 28), benchmark=None,
        selection_metric="sharpe", max_runs=10, policy="continue_on_error",
        parameter_space=(_axis("drift_threshold", (0.0, 0.05)),),
        preflight={"warnings": ["GBP 匯率只有 18 筆"], "errors": [],
                   "variants": {1: {"coverage": {"complete": True,
                                                 "tradable_start": date(2025, 1, 6),
                                                 "tradable_end": date(2025, 3, 28)}}}},
    )
    base.update(kwargs)
    return SimpleNamespace(**base)


def _result(variant_no: int, *, status: str = "completed",
            sharpe: float | None = 1.5, quality: str = "good",
            anomalies: int = 0) -> SimpleNamespace:
    return SimpleNamespace(
        variant_no=variant_no, status=status, run_id=f"run-{variant_no}",
        metrics={} if sharpe is None else {"cagr": 0.1, "sharpe": sharpe,
                                           "sortino": 2.0, "max_drawdown": -0.1,
                                           "turnover": 0.5, "cost_drag": 0.01},
        quality_grade=quality, anomaly_count=anomalies)


def _run_meta(spec_id: str) -> SimpleNamespace:
    return SimpleNamespace(spec_id=spec_id, spec_json=json.dumps({"runtime": {
        "fractional_shares": False, "decision_lag_minutes": 30,
        "execution_lag_sessions": 1, "risk_free_rate": 0.02,
        "costs": {"commission_rate": 0.0005, "slippage_bps": 10.0,
                  "fx_spread_bps": 20.0, "min_commission": 0.0}}}))


def _fold(fold_no: int, *, status: str = "completed",
          is_sharpe: float = 1.0, oos_sharpe: float = 0.6) -> SimpleNamespace:
    return SimpleNamespace(
        fold_no=fold_no, status=status, train_start=date(2025, 1, 6),
        train_end=date(2025, 2, 4), test_start=date(2025, 2, 5),
        test_end=date(2025, 3, 4), selected_params={"drift_threshold": 0.02},
        is_run_id=f"is-{fold_no}", oos_run_id=f"oos-{fold_no}",
        is_metrics={"sharpe": is_sharpe},
        oos_metrics={"sharpe": oos_sharpe, "total_return": 0.05},
        coverage={"train_window": {"complete": True,
                                   "tradable_start": date(2025, 1, 6),
                                   "tradable_end": date(2025, 2, 4)},
                  "test_window": {"complete": True,
                                  "tradable_start": date(2025, 2, 5),
                                  "tradable_end": date(2025, 3, 4)},
                  "coverage_ratio": 0.95},
        error=None)


def _study(**kwargs) -> SimpleNamespace:
    base = dict(
        name="study one", status="completed", base_version_id="ver-1",
        start=date(2025, 1, 6), end=date(2025, 3, 28), benchmark=None,
        selection_metric="sharpe",
        parameter_space=(_axis("drift_threshold", (0.0, 0.05)),),
        config=SimpleNamespace(train_sessions=60, test_sessions=20,
                               step_sessions=20, anchored=False),
    )
    base.update(kwargs)
    return SimpleNamespace(**base)


def _summary(**kwargs) -> SimpleNamespace:
    base = dict(folds=2, completed=2, failed=0, oos_metric_mean=0.55,
                oos_metric_median=0.55, is_oos_gap_mean=0.45,
                positive_oos_fraction=1.0, significant_folds=1, trials=8,
                coverage_min=0.95, warnings=())
    base.update(kwargs)
    return SimpleNamespace(**base)


def _significance(fold_no: int = 1, *, note: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        fold_no=fold_no, observations=19, observed_mean=0.001,
        observed_sharpe=0.6, ci_low=-0.01, ci_high=0.02, p_value=0.42,
        adjusted_p=0.5, method="bootstrap+sign-flip", seed=20260101, note=note)


class ExperimentReportTests(unittest.TestCase):
    def _render(self, **kwargs) -> str:
        experiment = kwargs.pop("experiment", _experiment())
        results = kwargs.pop("results", [_result(1), _result(2, sharpe=0.5)])
        runs = kwargs.pop("runs", [_run_meta("spec-1")])
        return report.render_experiment_report(
            experiment, runs=runs, results=results, **kwargs)

    def test_ten_sections_are_present(self) -> None:
        text = self._render()
        for title in ("Research Objective", "Experiment Definition",
                      "Strategy Versions", "Runtime Snapshots",
                      "Data Coverage", "Parameter Space", "Run Results",
                      "Sensitivity Analysis", "Walk-Forward Results",
                      "Limitations and Warnings"):
            self.assertIn(title, text)

    def test_each_section_has_three_parts(self) -> None:
        text = self._render()
        self.assertEqual(text.count("原始結果"), 10)
        self.assertEqual(text.count("研究彙總"), 10)
        self.assertEqual(text.count("文字解讀"), 10)

    def test_missing_section_says_not_provided(self) -> None:
        text = self._render(experiment=_experiment(parameter_space=(
            _axis("drift_threshold", (0.0,)),)))
        self.assertIn("單軸實驗，不適用。", text)

    def test_failed_variants_stay_in_the_table(self) -> None:
        text = self._render(results=[_result(1), _result(2, status="failed",
                                                         sharpe=None)])
        self.assertIn("failed", text)
        self.assertIn("失敗組合：#2", text)

    def test_repeat_render_is_byte_identical(self) -> None:
        self.assertEqual(self._render(), self._render())

    def test_no_advice_or_best_claim(self) -> None:
        text = self._render()
        self.assertIn(report.NO_ADVICE, text)
        self.assertNotIn("最佳策略", text)
        self.assertNotIn("建議買進", text)

    def test_runtime_snapshot_is_rendered(self) -> None:
        text = self._render(runtime={
            "fractional_shares": False, "decision_lag_minutes": 30,
            "execution_lag_sessions": 1, "risk_free_rate": 0.02,
            "costs": {"commission_rate": 0.0005, "slippage_bps": 10.0,
                      "fx_spread_bps": 20.0, "min_commission": 0.0}})
        self.assertIn("fractional_shares", text)
        self.assertIn("commission_rate", text)


class ValidationReportTests(unittest.TestCase):
    def _render(self, *, significance=None, summary=None, folds=None) -> str:
        rows = [_significance()] if significance is None else significance
        return report.render_validation_report(
            _study(), folds=folds or [_fold(1), _fold(2)],
            summary=summary or _summary(), significance=rows)

    def test_fold_table_separates_is_and_oos(self) -> None:
        text = self._render()
        self.assertIn("IS Sharpe", text)
        self.assertIn("OOS Sharpe", text)
        self.assertIn("IS−OOS", text)

    def test_significance_table_carries_method_and_seed(self) -> None:
        text = self._render()
        self.assertIn("bootstrap+sign-flip", text)
        self.assertIn("20260101", text)

    def test_insufficient_sample_is_reported(self) -> None:
        text = self._render(significance=[_significance(note="insufficient_sample")])
        self.assertIn("樣本不足的 fold 共 1 個", text)
        self.assertIn("insufficient_sample", text)

    def test_coverage_ratio_is_labelled_as_session_coverage(self) -> None:
        text = self._render()
        self.assertIn("不是資料完整度", text)

    def test_failed_fold_keeps_its_reason(self) -> None:
        failed = _fold(2, status="failed")
        failed.error = "ValueError: oos boom"
        text = self._render(folds=[_fold(1), failed])
        self.assertIn("ValueError: oos boom", text)
        self.assertIn("失敗 fold：1 個", text)

    def test_no_sensitivity_says_so(self) -> None:
        text = self._render()
        self.assertIn("未連結敏感度實驗。", text)

    def test_report_ends_with_a_newline(self) -> None:
        text = self._render()
        self.assertTrue(text.endswith("\n"))
        self.assertNotIn("\r\n", text)


if __name__ == "__main__":
    unittest.main()
