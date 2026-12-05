# -*- coding: utf-8 -*-
"""RunRecorder（P9）：run 事實的驗證、安全失敗與可讀回。"""
import datetime as dt
import unittest

from fa.analysis.monitor_run import (
    RUN_KEY,
    RunRecorder,
    RunResult,
    build_run_meta,
    load_run,
    run_id_for,
)

UTC = dt.timezone.utc


def utc(*args) -> dt.datetime:
    return dt.datetime(*args, tzinfo=UTC)


def payload(**overrides) -> dict:
    data = {
        "status": "success",
        "fund_code": "017436",
        "as_of": "2026-11-25T21:05:00+00:00",
        "session": {"session_state": "POST_MARKET",
                    "trade_date": "2026-11-25"},
        "provider": {"provider": "yfinance"},
        "session_quotes_supported": True,
        "holdings": [
            {"ticker": "NVDA", "quote_basis": "session-close"},
            {"ticker": "MSFT", "quote_basis": "session-close"},
        ],
    }
    data.update(overrides)
    return data


class _Saver:
    def __init__(self, result=None, error=None):
        self.records = []
        self._result = result
        self._error = error

    def __call__(self, record):
        if self._error is not None:
            raise self._error
        self.records.append(record)
        if self._result is not None:
            return self._result
        return _Stored(saved=True, snapshot_id=record.get("snapshot_id", ""))


class _Stored:
    def __init__(self, saved, snapshot_id="", is_valid=None, reason=""):
        self.saved = saved
        self.snapshot_id = snapshot_id
        self.is_valid = is_valid
        self.reason = reason


class BuildRunMetaTests(unittest.TestCase):
    def test_the_meta_carries_the_auditable_facts(self):
        meta = build_run_meta(
            payload(), started_at=utc(2026, 11, 25, 21, 5),
            completed_at=utc(2026, 11, 25, 21, 5, 3))
        self.assertEqual(meta["kind"], "post-market-monitor")
        self.assertEqual(meta["status"], "success")
        self.assertEqual(meta["session_state"], "POST_MARKET")
        self.assertEqual(meta["trade_date"], "2026-11-25")
        self.assertEqual(meta["quote_basis_counts"], {"session-close": 2})
        self.assertEqual(meta["started_at"], "2026-11-25T21:05:00+00:00")
        self.assertEqual(meta["completed_at"], "2026-11-25T21:05:03+00:00")
        self.assertTrue(meta["run_id"].startswith("post-market-monitor:017436:"))

    def test_a_payload_without_a_fund_code_is_refused(self):
        with self.assertRaises(Exception):
            build_run_meta(payload(fund_code=""), started_at=utc(2026, 11, 25))

    def test_a_completion_before_the_start_is_refused(self):
        with self.assertRaises(Exception):
            build_run_meta(
                payload(), started_at=utc(2026, 11, 25, 21, 5),
                completed_at=utc(2026, 11, 25, 21, 4))

    def test_the_run_id_is_stable_for_the_same_instant(self):
        a = run_id_for("017436", utc(2026, 11, 25, 21, 5))
        b = run_id_for("017436", utc(2026, 11, 25, 21, 5))
        self.assertEqual(a, b)
        self.assertNotEqual(a, run_id_for("017436", utc(2026, 11, 25, 21, 6)))


class SaveRunTests(unittest.TestCase):
    def test_a_successful_save_reports_the_store_result(self):
        saver = _Saver()
        result = RunRecorder(saver=saver).save_run(
            payload(), started_at=utc(2026, 11, 25, 21, 5))
        self.assertTrue(result.saved)
        self.assertEqual(len(saver.records), 1)
        record = saver.records[0]
        self.assertIn(RUN_KEY, record)
        self.assertIn("run_digest", record)
        self.assertEqual(record[RUN_KEY]["trade_date"], "2026-11-25")

    def test_a_store_failure_does_not_raise(self):
        saver = _Saver(error=RuntimeError("disk full"))
        result = RunRecorder(saver=saver).save_run(
            payload(), started_at=utc(2026, 11, 25, 21, 5))
        self.assertFalse(result.saved)
        self.assertIn("disk full", result.reason)

    def test_a_payload_that_cannot_become_a_snapshot_is_refused(self):
        result = RunRecorder(saver=_Saver()).save_run(
            payload(as_of=None, session={}), started_at=utc(2026, 11, 25))
        self.assertFalse(result.saved)
        self.assertIn("snapshot_at", result.reason)

    def test_a_saver_returning_nothing_is_not_treated_as_saved(self):
        result = RunRecorder(saver=lambda record: None).save_run(
            payload(), started_at=utc(2026, 11, 25, 21, 5))
        self.assertFalse(result.saved)
        self.assertIn("saver returned nothing", result.reason)

    def test_a_vanished_snapshot_reads_back_as_none(self):
        self.assertIsNone(load_run("does-not-exist", "C:/definitely/not/here.db"))


class RunResultTests(unittest.TestCase):
    def test_the_result_is_jsonable(self):
        data = RunResult(saved=True, snapshot_id="s-1", is_valid=True).to_dict()
        self.assertEqual(data["snapshot_id"], "s-1")
        self.assertTrue(data["saved"])


if __name__ == "__main__":  # pragma: no cover - manual runs
    unittest.main()
