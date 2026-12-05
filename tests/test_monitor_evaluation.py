# -*- coding: utf-8 -*-
"""Monitor-M5 evaluation tests (M5-05, M5-06, M5-07, M5-10).

Everything here is read-only: the product database is opened with
``read_only=True`` and its SHA-256 is asserted unchanged.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from fa.analysis.monitor_evaluation import (
    DISCLAIMER,
    MIN_SAMPLES_TO_CLAIM,
    NON_SCORING_SESSION_STATES,
    REPORT_VERSION,
    SCORING_SESSION_STATES,
    NavPoint,
    compare_post_market,
    compare_pre_market,
    evaluate_snapshots,
    load_official_navs,
    main,
    make_price_lookup,
    official_nav_move,
    render_markdown,
    scoring_eligibility,
    scoring_eligible,
    time_bucket,
)
from fa.data.database.connection import DEFAULT_DB_PATH

UTC = dt.timezone.utc
FUND = "000369"
OTHER_FUND = "017436"


def navs_sample():
    return [
        NavPoint(nav_date=dt.date(2026, 11, 24), nav=1.0, source="official"),
        NavPoint(nav_date=dt.date(2026, 11, 25), nav=1.0, source="official"),
        NavPoint(nav_date=dt.date(2026, 11, 26), nav=1.0, source="official"),
        NavPoint(nav_date=dt.date(2026, 11, 27), nav=1.01, source="official"),
        NavPoint(nav_date=dt.date(2026, 11, 30), nav=1.01, source="official"),
    ]


def holding(ticker="NVDA", weight=60.0, bucket="covered",
            reference=100.0, contribution=0.12):
    return {
        "ticker": ticker,
        "name": "{} Corp".format(ticker),
        "weight": weight,
        "bucket": bucket,
        "reference_price": reference,
        "nav_contribution": contribution,
    }


def record(session_date="2026-11-27", market_state="POST_MARKET",
           snapshot_at="2026-11-27T21:30:00+00:00", coverage_ratio=0.6,
           known=0.5, holdings=None, is_valid=True, fund_code=FUND):
    return {
        "fund_code": fund_code,
        "session_date": session_date,
        "market_state": market_state,
        "snapshot_at": snapshot_at,
        "coverage_ratio": coverage_ratio,
        "coverage_bucket": None,
        "known_nav_contribution": known,
        "is_valid": is_valid,
        "provider_status": "ok" if is_valid else "error",
        "session": {"market": "US", "session_state": market_state,
                    "session_date": session_date},
        "holdings": list(holdings if holdings is not None else [holding()]),
    }


def evaluation_records():
    return [
        record(snapshot_at="2026-11-27T21:30:00+00:00"),          # ok, high
        record(session_date="2026-11-25", market_state="PRE_MARKET",
               snapshot_at="2026-11-25T14:00:00+00:00",
               coverage_ratio=0.2, known=0.2),                     # ok, low
        record(snapshot_at="2026-11-27T22:00:00+00:00",
               coverage_ratio=0.0, known=None, holdings=[]),       # missing known
        record(session_date="2026-12-01",
               snapshot_at="2026-12-01T21:30:00+00:00"),           # missing next
        record(snapshot_at="2026-11-27T21:40:00+00:00",
               is_valid=False),                                    # invalid
    ]


class ReportConstantsTest(unittest.TestCase):
    def test_report_constants(self):
        self.assertEqual(REPORT_VERSION, "M5")
        self.assertEqual(MIN_SAMPLES_TO_CLAIM, 20)
        self.assertIn("不得宣稱", DISCLAIMER)

    def test_module_imports_no_network_client(self):
        source = Path("fa/analysis/monitor_evaluation.py").read_text(
            encoding="utf-8")
        for banned in ("yfinance", "akshare", "requests", "urllib"):
            for line in source.splitlines():
                stripped = line.strip()
                if stripped.startswith(("import ", "from ")):
                    self.assertNotIn(banned, stripped,
                                     "monitor_evaluation must stay read-only")


class OfficialNavTest(unittest.TestCase):
    def test_csv_fallback_when_database_path_is_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            save_dir = Path(tmp)
            (save_dir / "{}_daily_nav.csv".format(OTHER_FUND)).write_text(
                "Date,NAV\n2026-11-25,2.768\n2026-11-26,2.773\n",
                encoding="utf-8")
            points = load_official_navs(OTHER_FUND,
                                        db_path=save_dir / "missing.db",
                                        save_dir=save_dir)
            self.assertEqual(len(points), 2)
            self.assertIsInstance(points[0], NavPoint)
            self.assertEqual(points[-1].nav_date, dt.date(2026, 11, 26))
            self.assertAlmostEqual(points[-1].nav, 2.773)

    def test_missing_sources_yield_no_points(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(
                load_official_navs(OTHER_FUND,
                                   db_path=Path(tmp) / "missing.db",
                                   save_dir=None), [])

    @unittest.skipUnless(Path(DEFAULT_DB_PATH).is_file(),
                         "product database is absent")
    def test_product_navs_are_read_without_writing(self):
        def digest():
            return hashlib.sha256(Path(DEFAULT_DB_PATH).read_bytes()).hexdigest()

        before = digest()
        points = load_official_navs(FUND)
        after = digest()
        self.assertEqual(before, after, "product database must stay untouched")
        self.assertGreater(len(points), 1000)
        self.assertTrue(all(isinstance(point, NavPoint) for point in points))
        self.assertEqual(points, sorted(points, key=lambda point: point.nav_date))
        self.assertTrue(points[0].source)

    def test_nav_move_pairs_prior_and_session_dates(self):
        move = official_nav_move(navs_sample(), dt.date(2026, 11, 27))
        self.assertEqual(move.status, "ok")
        self.assertEqual(move.base_date, dt.date(2026, 11, 26))
        self.assertEqual(move.next_date, dt.date(2026, 11, 27))
        self.assertAlmostEqual(move.actual_move, 0.01)

    def test_nav_move_missing_base(self):
        move = official_nav_move(navs_sample(), dt.date(2026, 11, 24))
        self.assertEqual(move.status, "missing-base")
        self.assertIsNone(move.actual_move)

    def test_nav_move_missing_next(self):
        move = official_nav_move(navs_sample(), dt.date(2026, 12, 1))
        self.assertEqual(move.status, "missing-next")
        self.assertIsNone(move.actual_move)
        self.assertIsNotNone(move.base_date)


class PriceLookupTest(unittest.TestCase):
    def test_missing_database_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            lookup = make_price_lookup(Path(tmp) / "nope.db")
            self.assertIsNone(lookup("NVDA", dt.date(2026, 11, 27)))
            self.assertIsNone(lookup("", dt.date(2026, 11, 27)))


class PostMarketComparisonTest(unittest.TestCase):
    def _record(self):
        return record(holdings=[
            holding("NVDA", 60.0, reference=100.0, contribution=0.12),
            holding("TSM", 40.0, reference=50.0, contribution=0.08),
        ], known=0.2, coverage_ratio=1.0)

    def test_ok_when_all_closes_are_known(self):
        prices = {"NVDA": 101.0, "TSM": 50.25}
        result = compare_post_market(self._record(),
                                     lambda ticker, day=None: prices.get(ticker))
        self.assertEqual(result["status"], "ok")
        self.assertAlmostEqual(result["regular_close_move"], 0.8)
        self.assertAlmostEqual(result["error"], -0.6)

    def test_missing_prices_keep_error_null(self):
        result = compare_post_market(self._record(),
                                     lambda ticker, day=None: None)
        self.assertEqual(result["status"], "missing-prices")
        self.assertIsNone(result["error"])
        self.assertEqual(sorted(result["missing_tickers"]), ["NVDA", "TSM"])

    def test_no_covered_holdings(self):
        empty = record(holdings=[], coverage_ratio=0.0, known=None)
        result = compare_post_market(empty, lambda ticker, day=None: 1.0)
        self.assertEqual(result["status"], "no-covered-holdings")
        self.assertIsNone(result["regular_close_move"])


class PreMarketComparisonTest(unittest.TestCase):
    def _record(self):
        return record(market_state="PRE_MARKET",
                      snapshot_at="2026-11-27T14:00:00+00:00",
                      coverage_ratio=1.0, known=1.0,
                      holdings=[holding("NVDA", 100.0, reference=100.0,
                                        contribution=1.0)])

    def test_ok_with_open_price(self):
        result = compare_pre_market([self._record()],
                                    open_lookup=lambda ticker, day=None: 100.5)
        self.assertEqual(result["status"], "ok")
        self.assertAlmostEqual(result["open_vs_prior_close"], 0.5)
        self.assertAlmostEqual(result["pre_vs_gap"], 0.5)

    def test_missing_open_price_is_reported_not_guessed(self):
        result = compare_pre_market([self._record()], open_lookup=None)
        self.assertIsNone(result["open_vs_prior_close"])
        self.assertIsNone(result["pre_vs_gap"])
        self.assertIn("open-price-unavailable", result["missing_reasons"])

    def test_empty_input(self):
        result = compare_pre_market([])
        self.assertEqual(result["status"], "no-data")


class TimeBucketTest(unittest.TestCase):
    def _bucket(self, instant, state="PRE_MARKET"):
        return time_bucket(record(market_state=state, snapshot_at=instant))

    def test_pre_market_boundaries(self):
        self.assertEqual(self._bucket("2026-11-27T05:00:00+00:00"), "pre-early")
        self.assertEqual(self._bucket("2026-11-27T10:30:00+00:00"), "pre-mid")
        self.assertEqual(self._bucket("2026-11-27T13:00:00+00:00"), "pre-mid")
        self.assertEqual(self._bucket("2026-11-27T13:30:00+00:00"), "pre-late")
        self.assertEqual(self._bucket("2026-11-27T14:00:00+00:00"), "pre-late")

    def test_post_market_boundaries(self):
        self.assertEqual(self._bucket("2026-11-27T21:15:00+00:00",
                                      "POST_MARKET"), "post-early")
        self.assertEqual(self._bucket("2026-11-27T22:00:00+00:00",
                                      "POST_MARKET"), "post-late")

    def test_regular_and_idle_states(self):
        self.assertEqual(self._bucket("2026-11-27T17:00:00+00:00",
                                      "REGULAR_SESSION"), "regular")
        self.assertEqual(self._bucket("2026-11-27T21:30:00+00:00", "CLOSED"),
                         "idle")
        self.assertEqual(self._bucket("2026-11-27T21:30:00+00:00", "HOLIDAY"),
                         "idle")
        self.assertEqual(self._bucket("2026-11-27T21:30:00+00:00", "UNKNOWN"),
                         "idle")


class EvaluateSnapshotsTest(unittest.TestCase):
    def test_counts_errors_and_missing_reasons(self):
        report = evaluate_snapshots(evaluation_records(), navs_sample())
        self.assertEqual(report["report_version"], "M5")
        self.assertEqual(report["fund_code"], FUND)
        self.assertEqual(report["snapshot_n"], 5)
        self.assertEqual(report["invalid_n"], 1)
        self.assertEqual(report["sample_n"], 2)
        self.assertEqual(report["missing_n"], 2)
        self.assertAlmostEqual(report["mean_abs_error"], 0.35)
        self.assertAlmostEqual(report["mean_error"], -0.15)
        self.assertEqual(report["missing_by_reason"],
                         {"known-contribution-missing": 1,
                          "nav-not-published": 1})
        self.assertEqual(report["nav_alignment"]["ok"], 2)
        self.assertEqual(report["nav_alignment"]["missing-next"], 1)

    def test_coverage_buckets_are_always_present(self):
        report = evaluate_snapshots(evaluation_records(), navs_sample())
        buckets = report["by_coverage_bucket"]
        for name in ("none", "low", "mid", "high"):
            self.assertIn(name, buckets)
            for key in ("sample_n", "missing_n", "mean_abs_error",
                        "mean_error", "median_abs_error", "max_abs_error"):
                self.assertIn(key, buckets[name])
        self.assertEqual(buckets["high"]["sample_n"], 1)
        self.assertAlmostEqual(buckets["high"]["mean_abs_error"], 0.5)
        self.assertEqual(buckets["low"]["sample_n"], 1)
        self.assertAlmostEqual(buckets["low"]["mean_abs_error"], 0.2)
        self.assertEqual(buckets["none"]["missing_n"], 1)

    def test_sessions_are_split(self):
        report = evaluate_snapshots(evaluation_records(), navs_sample())
        self.assertEqual(report["by_session"]["POST_MARKET"]["sample_n"], 1)
        self.assertEqual(report["by_session"]["PRE_MARKET"]["sample_n"], 1)

    def test_small_sample_cannot_claim_predictive_power(self):
        report = evaluate_snapshots(evaluation_records(), navs_sample())
        self.assertEqual(report["min_samples"], 20)
        self.assertFalse(report["predictive_claim_allowed"])
        self.assertTrue(report["disclaimer"])
        self.assertIn("不得宣稱", report["disclaimer"])
        relaxed = evaluate_snapshots(evaluation_records(), navs_sample(),
                                     min_samples=1)
        self.assertTrue(relaxed["predictive_claim_allowed"])
        self.assertEqual(relaxed["min_samples"], 1)

    def test_no_snapshots_still_reports(self):
        report = evaluate_snapshots([], [])
        self.assertEqual(report["snapshot_n"], 0)
        self.assertEqual(report["sample_n"], 0)
        self.assertIsNone(report["mean_abs_error"])
        self.assertFalse(report["predictive_claim_allowed"])
        self.assertTrue(report["warnings"])


class ScoringEligibilityTest(unittest.TestCase):
    """23/5: overnight and pause snapshots are recorded but never scored.

    Alpaca can start returning overnight quotes at any time; if those snapshots
    slipped into ``sample_n`` the historical score would move without a single
    code change.  The eligibility list is therefore explicit, and the exclusion
    itself is reported (``scoring_eligible=False``), never a silent drop.
    """

    def test_scoring_states_are_the_single_source_of_truth(self):
        self.assertEqual(SCORING_SESSION_STATES, frozenset({
            "PRE_MARKET", "REGULAR_SESSION", "EARLY_CLOSE", "POST_MARKET",
            "CLOSED", "HOLIDAY", "UNKNOWN"}))
        self.assertEqual(NON_SCORING_SESSION_STATES,
                         frozenset({"OVERNIGHT", "PAUSE"}))
        self.assertFalse(SCORING_SESSION_STATES & NON_SCORING_SESSION_STATES)
        # Lazy import: the evaluation module itself must stay network/session
        # free, the test is allowed to know the enum.
        from fa.market.session import SessionState
        covered = SCORING_SESSION_STATES | NON_SCORING_SESSION_STATES
        for state in SessionState:
            self.assertIn(state.value, covered,
                          "session state {!r} is unclassified".format(state.value))

    def test_every_record_reports_a_readable_verdict(self):
        verdict = scoring_eligibility(record(market_state="OVERNIGHT"))
        self.assertFalse(verdict["scoring_eligible"])
        self.assertEqual(verdict["session_state"], "OVERNIGHT")
        self.assertEqual(verdict["reason"], "non-scoring-session")
        self.assertTrue(scoring_eligible(record(market_state="POST_MARKET")))
        self.assertTrue(scoring_eligible(record(market_state="REGULAR_SESSION")))

    def test_overnight_snapshot_is_recorded_but_not_scored(self):
        baseline = evaluation_records()
        with_overnight = baseline + [
            record(session_date="2026-11-26", market_state="OVERNIGHT",
                   snapshot_at="2026-11-27T02:30:00+00:00", known=9.0)]
        before = evaluate_snapshots(baseline, navs_sample())
        after = evaluate_snapshots(with_overnight, navs_sample())
        # If the overnight row had been scored, mean_abs_error would jump from
        # 0.35 to 3.23; these are the keys that must not move.
        for key in ("sample_n", "missing_n", "invalid_n", "mean_abs_error",
                    "mean_error", "by_coverage_bucket", "by_session",
                    "by_time_bucket", "nav_alignment",
                    "predictive_claim_allowed"):
            self.assertEqual(before[key], after[key], key)
        self.assertAlmostEqual(after["mean_abs_error"], 0.35)
        # ... but it is still recorded and clearly labelled as unscored.
        self.assertEqual(after["snapshot_n"], 6)
        self.assertEqual(after["scored_n"], 5)
        self.assertEqual(after["excluded_n"], 1)
        entry = after["excluded_snapshots"][0]
        self.assertEqual(entry["session_state"], "OVERNIGHT")
        self.assertFalse(entry["scoring_eligible"])
        self.assertEqual(entry["session_date"], "2026-11-26")
        self.assertEqual(entry["reason"], "non-scoring-session")
        self.assertEqual(after["excluded_by_session"], {"OVERNIGHT": 1})
        self.assertEqual(after["excluded_by_time_bucket"], {"overnight": 1})
        self.assertTrue(any("不計分" in text for text in after["warnings"]))

    def test_pause_snapshot_is_recorded_but_not_scored(self):
        baseline = evaluation_records()
        with_pause = baseline + [
            record(session_date="2026-11-27", market_state="PAUSE",
                   snapshot_at="2026-11-28T01:30:00+00:00", known=9.0)]
        before = evaluate_snapshots(baseline, navs_sample())
        after = evaluate_snapshots(with_pause, navs_sample())
        for key in ("sample_n", "mean_abs_error", "mean_error", "by_session",
                    "by_time_bucket", "predictive_claim_allowed"):
            self.assertEqual(before[key], after[key], key)
        self.assertEqual(after["excluded_n"], 1)
        self.assertFalse(after["excluded_snapshots"][0]["scoring_eligible"])
        self.assertEqual(after["excluded_by_time_bucket"], {"pause": 1})

    def test_regular_and_post_market_scores_are_still_locked(self):
        records = [
            record(market_state="POST_MARKET",
                   snapshot_at="2026-11-27T21:30:00+00:00", known=0.5),
            record(session_date="2026-11-25", market_state="REGULAR_SESSION",
                   snapshot_at="2026-11-25T18:00:00+00:00", known=0.2),
        ]
        report = evaluate_snapshots(records, navs_sample())
        self.assertEqual(report["scored_n"], 2)
        self.assertEqual(report["excluded_n"], 0)
        self.assertEqual(report["sample_n"], 2)
        self.assertAlmostEqual(report["mean_abs_error"], 0.35)
        self.assertAlmostEqual(report["mean_error"], -0.15)
        self.assertEqual(report["by_session"]["REGULAR_SESSION"]["sample_n"], 1)
        self.assertEqual(report["by_session"]["POST_MARKET"]["sample_n"], 1)

    def test_overnight_and_pause_keep_their_audit_bucket(self):
        self.assertEqual(time_bucket(record(market_state="OVERNIGHT")),
                         "overnight")
        self.assertEqual(time_bucket(record(market_state="PAUSE")), "pause")


class RenderAndCliTest(unittest.TestCase):
    def test_markdown_shows_samples_missing_and_disclaimer(self):
        report = evaluate_snapshots(evaluation_records(), navs_sample())
        text = render_markdown(report)
        for needle in ("樣本", "缺失", "樣本數", "不得宣稱", "M5"):
            self.assertIn(needle, text)
        self.assertIn(str(report["sample_n"]), text)
        self.assertIn(str(report["missing_n"]), text)

    def test_cli_json_on_empty_store(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "empty_store.db"
            db = Path(tmp) / "missing.db"
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                code = main(["--fund-code", FUND, "--store", str(store),
                             "--db", str(db), "--json"])
            self.assertEqual(code, 0)
            last = buffer.getvalue().strip().splitlines()[-1]
            payload = json.loads(last)
            self.assertIsInstance(payload, dict)
            self.assertEqual(payload["snapshot_n"], 0)
            self.assertFalse(payload["predictive_claim_allowed"])
            self.assertTrue(payload["disclaimer"])

    def test_cli_markdown_is_human_readable(self):
        with tempfile.TemporaryDirectory() as tmp:
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                code = main(["--fund-code", FUND,
                             "--store", str(Path(tmp) / "empty.db"),
                             "--db", str(Path(tmp) / "missing.db")])
            self.assertEqual(code, 0)
            self.assertIn("樣本數", buffer.getvalue())


if __name__ == "__main__":  # pragma: no cover - manual runs
    unittest.main()
