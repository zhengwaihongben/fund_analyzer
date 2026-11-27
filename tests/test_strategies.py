# -*- coding: utf-8 -*-
"""F6: saved strategy definitions (CRUD, copy, compare, identity).

The service under test owns the database lifecycle, so every test points it at
a temporary SQLite file; the production database is never opened.
"""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from fa.application import strategies as service
from fa.application.backtesting import (
    spec_from_json,
    spec_to_json,
)
from fa.backtesting.models import (
    COST_MODEL_DEFAULT,
    CostModel,
    Instrument,
    RebalanceRule,
    StrategySpec,
    Weighting,
)


def _spec(**kwargs) -> StrategySpec:
    base = dict(
        spec_id="stage-c-demo",
        universe=(Instrument("LLY", "US", "USD"), Instrument("0700", "HK", "HKD")),
        weighting=Weighting.EQUAL,
        start=date(2025, 1, 6),
        end=date(2025, 12, 31),
        initial_capital=1_000_000.0,
        rebalance=RebalanceRule(frequency="monthly", anchor=1),
        drift_threshold=0.02,
    )
    base.update(kwargs)
    return StrategySpec(**base)


def _fixed(**kwargs) -> StrategySpec:
    return _spec(
        weighting=Weighting.FIXED,
        target_weights={"LLY": 0.6, "0700": 0.4},
        **kwargs,
    )


class StrategyCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "strategies.db"
        self.spec = _spec()

    def create(self, name="My strategy", spec=None, description=""):
        return service.create_strategy(
            spec or self.spec, name, description, repository_path=self.db)

    def insert_run(self, spec_id: str, run_id: str = "run-1") -> None:
        conn = sqlite3.connect(str(self.db))
        try:
            with conn:
                conn.execute(
                    """
                    INSERT INTO strategy_backtest_runs
                        (run_id, spec_id, model_version, start_date, end_date,
                         universe_json, spec_json, costs_json, data_fingerprint,
                         created_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?)
                    """,
                    (run_id, spec_id, "2.3.2", "2025-01-06", "2025-12-31",
                     "[]", "{}", "null", "f" * 64,
                     "2026-11-25T00:00:00+00:00"),
                )
        finally:
            conn.close()

    def run_rows(self) -> int:
        conn = sqlite3.connect(str(self.db))
        try:
            return int(conn.execute(
                "SELECT COUNT(*) FROM strategy_backtest_runs").fetchone()[0])
        finally:
            conn.close()


class CreateTests(StrategyCase):
    def test_create_list_and_get_round_trip(self) -> None:
        saved = self.create(name="  Growth  ", description="core")
        self.assertEqual(saved.name, "Growth")
        self.assertEqual(saved.description, "core")
        rows = service.list_strategies(repository_path=self.db)
        self.assertEqual([row.strategy_id for row in rows], [saved.strategy_id])
        loaded = service.get_strategy(saved.strategy_id, repository_path=self.db)
        self.assertEqual(spec_to_json(loaded.spec), spec_to_json(self.spec))
        self.assertEqual(loaded.spec.spec_id, "stage-c-demo")

    def test_unicode_name_and_description_survive(self) -> None:
        saved = self.create(name="動能策略 α", description="中文描述")
        loaded = service.get_strategy(saved.strategy_id, repository_path=self.db)
        self.assertEqual(loaded.name, "動能策略 α")
        self.assertEqual(loaded.description, "中文描述")

    def test_summary_carries_the_list_fields(self) -> None:
        saved = self.create()
        row = service.list_strategies(repository_path=self.db)[0]
        self.assertEqual(row.strategy_id, saved.strategy_id)
        self.assertEqual(row.weighting, "equal")
        self.assertEqual(row.start, date(2025, 1, 6))
        self.assertEqual(row.end, date(2025, 12, 31))
        self.assertEqual(row.universe_count, 2)
        self.assertTrue(row.readable)

    def test_duplicate_name_is_a_conflict_even_with_different_case(self) -> None:
        self.create(name="Alpha")
        with self.assertRaises(service.StrategyNameConflict):
            self.create(name="alpha")

    def test_invalid_names_are_rejected(self) -> None:
        for bad in ("", "   ", "line\nbreak", "x" * (service.NAME_LIMIT + 1)):
            with self.subTest(name=bad[:12]):
                with self.assertRaises(service.StrategyError):
                    self.create(name=bad)

    def test_description_length_is_bounded(self) -> None:
        with self.assertRaises(service.StrategyError):
            self.create(description="x" * (service.DESCRIPTION_LIMIT + 1))


class GetAndUpdateTests(StrategyCase):
    def test_unknown_id_raises_not_found(self) -> None:
        with self.assertRaises(service.StrategyNotFound):
            service.get_strategy("nope", repository_path=self.db)

    def test_update_keeps_created_at_and_moves_updated_at(self) -> None:
        saved = self.create()
        later = saved.updated_at + timedelta(seconds=5)
        with mock.patch.object(service, "_now", return_value=later):
            updated = service.update_strategy(
                saved.strategy_id, _fixed(), name="Renamed",
                repository_path=self.db)
        self.assertEqual(updated.created_at, saved.created_at)
        self.assertEqual(updated.updated_at, later)
        self.assertEqual(updated.name, "Renamed")
        self.assertEqual(updated.spec.weighting, Weighting.FIXED)

    def test_update_name_conflict_keeps_the_original_row(self) -> None:
        first = self.create(name="First")
        second = self.create(name="Second")
        with self.assertRaises(service.StrategyNameConflict):
            service.update_strategy(second.strategy_id, self.spec, name="first",
                                    repository_path=self.db)
        loaded = service.get_strategy(first.strategy_id, repository_path=self.db)
        self.assertEqual(loaded.name, "First")

    def test_update_unknown_id_raises(self) -> None:
        with self.assertRaises(service.StrategyNotFound):
            service.update_strategy("nope", self.spec, repository_path=self.db)


class DuplicateAndDeleteTests(StrategyCase):
    def test_duplicate_copies_the_spec_under_a_new_identity(self) -> None:
        source = self.create(name="Source")
        copy = service.duplicate_strategy(
            source.strategy_id, "Copy", repository_path=self.db)
        self.assertNotEqual(copy.strategy_id, source.strategy_id)
        self.assertEqual(copy.name, "Copy")
        self.assertEqual(spec_to_json(copy.spec), spec_to_json(source.spec))
        updated = service.update_strategy(
            copy.strategy_id, _fixed(), repository_path=self.db)
        self.assertEqual(updated.spec.weighting, Weighting.FIXED)
        untouched = service.get_strategy(source.strategy_id, repository_path=self.db)
        self.assertEqual(untouched.spec.weighting, Weighting.EQUAL)

    def test_delete_removes_the_strategy_but_never_the_runs(self) -> None:
        saved = self.create()
        self.insert_run(self.spec.spec_id)
        service.delete_strategy(saved.strategy_id, repository_path=self.db)
        self.assertEqual(service.list_strategies(repository_path=self.db), [])
        self.assertEqual(self.run_rows(), 1)

    def test_delete_unknown_id_raises(self) -> None:
        with self.assertRaises(service.StrategyNotFound):
            service.delete_strategy("nope", repository_path=self.db)

    def test_delete_is_refused_when_a_run_uses_the_version(self) -> None:
        saved = self.create()
        conn = sqlite3.connect(str(self.db))
        try:
            with conn:
                conn.execute(
                    "INSERT INTO strategy_backtest_runs (run_id, spec_id,"
                    " model_version, start_date, end_date, universe_json,"
                    " spec_json, costs_json, data_fingerprint, created_at,"
                    " strategy_version_id) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    ("run-v1", self.spec.spec_id, "2.3.2", "2025-01-06",
                     "2025-12-31", "[]", "{}", "null", "f" * 64,
                     "2026-11-25T00:00:00+00:00", saved.current_version_id),
                )
        finally:
            conn.close()
        with self.assertRaises(service.StrategyInUse) as caught:
            service.delete_strategy(saved.strategy_id, repository_path=self.db)
        self.assertEqual(caught.exception.run_count, 1)

    def test_the_in_use_message_lists_every_reference_kind(self) -> None:
        error = service.StrategyInUse("sid", 2, 3, 4)
        self.assertEqual(error.validation_count, 4)
        text = str(error)
        self.assertIn("2 筆回測", text)
        self.assertIn("3 個實驗", text)
        self.assertIn("4 個驗證研究", text)

    def test_list_is_ordered_by_updated_at(self) -> None:
        first = self.create(name="First")
        second = self.create(name="Second")
        later = max(first.updated_at, second.updated_at) + timedelta(seconds=10)
        with mock.patch.object(service, "_now", return_value=later):
            service.update_strategy(first.strategy_id, self.spec,
                                    repository_path=self.db)
        rows = service.list_strategies(repository_path=self.db)
        self.assertEqual(rows[0].strategy_id, first.strategy_id)


class CostSentinelTests(StrategyCase):
    def test_default_costs_round_trip_as_the_sentinel(self) -> None:
        saved = self.create(spec=self.spec)
        self.assertIs(saved.spec.costs, COST_MODEL_DEFAULT)
        payload = json.loads(self._stored_json(saved.strategy_id))
        self.assertIsNone(payload["costs"])
        loaded = service.get_strategy(saved.strategy_id, repository_path=self.db)
        self.assertIs(loaded.spec.costs, COST_MODEL_DEFAULT)

    def test_explicit_default_costs_are_not_the_sentinel(self) -> None:
        explicit = _spec(costs=CostModel())
        saved = self.create(spec=explicit)
        loaded = service.get_strategy(saved.strategy_id, repository_path=self.db)
        self.assertIsNot(loaded.spec.costs, COST_MODEL_DEFAULT)
        self.assertEqual(loaded.spec.costs, CostModel())

    def _stored_json(self, strategy_id: str) -> str:
        conn = sqlite3.connect(str(self.db))
        try:
            return conn.execute(
                "SELECT spec_json FROM strategy_definitions WHERE strategy_id = ?",
                (strategy_id,)).fetchone()[0]
        finally:
            conn.close()


class CorruptRowTests(StrategyCase):
    def test_get_reports_corruption_without_leaking_json_errors(self) -> None:
        saved = self.create()
        conn = sqlite3.connect(str(self.db))
        try:
            with conn:
                conn.execute(
                    "UPDATE strategy_definitions SET spec_json = ? WHERE strategy_id = ?",
                    ("{not json", saved.strategy_id))
        finally:
            conn.close()
        with self.assertRaises(service.StrategyCorruptError) as caught:
            service.get_strategy(saved.strategy_id, repository_path=self.db)
        self.assertIn(saved.strategy_id, str(caught.exception))
        self.assertIsNone(caught.exception.__cause__)

    def test_list_keeps_an_unreadable_row(self) -> None:
        saved = self.create()
        conn = sqlite3.connect(str(self.db))
        try:
            with conn:
                conn.execute(
                    "UPDATE strategy_definitions SET spec_json = ? WHERE strategy_id = ?",
                    ("[]", saved.strategy_id))
        finally:
            conn.close()
        rows = service.list_strategies(repository_path=self.db)
        self.assertEqual(len(rows), 1)
        self.assertFalse(rows[0].readable)
        self.assertEqual(rows[0].name, saved.name)
        self.assertEqual(rows[0].universe_count, 0)


class IdentityTests(StrategyCase):
    def test_canonical_json_is_byte_stable(self) -> None:
        first = self.create(name="A")
        second = self.create(name="B")
        self.assertEqual(self._spec_json(first.strategy_id),
                         self._spec_json(second.strategy_id))

    def test_spec_id_survives_save_and_load(self) -> None:
        saved = self.create()
        loaded = service.get_strategy(saved.strategy_id, repository_path=self.db)
        self.assertEqual(loaded.spec.spec_id, self.spec.spec_id)
        self.assertEqual(spec_to_json(loaded.spec), spec_to_json(self.spec))
        self.assertEqual(
            spec_from_json(spec_to_json(loaded.spec)).spec_id, self.spec.spec_id)

    def _spec_json(self, strategy_id: str) -> str:
        conn = sqlite3.connect(str(self.db))
        try:
            return conn.execute(
                "SELECT spec_json FROM strategy_definitions WHERE strategy_id = ?",
                (strategy_id,)).fetchone()[0]
        finally:
            conn.close()


class CompareTests(StrategyCase):
    def test_identical_specs_have_no_differences(self) -> None:
        result = service.compare_specs(_spec(), _spec())
        self.assertTrue(result.identical)
        self.assertEqual(result.diffs, ())

    def test_field_and_collection_differences_are_listed(self) -> None:
        left = _fixed()
        right = _spec(
            universe=(Instrument("LLY", "US", "USD"), Instrument("AMGN", "US", "USD")),
            weighting=Weighting.FIXED,
            target_weights={"LLY": 0.5, "AMGN": 0.5},
            start=date(2025, 2, 3),
        )
        result = service.compare_specs(left, right)
        self.assertFalse(result.identical)
        fields = {diff.field for diff in result.diffs}
        self.assertIn("start", fields)
        self.assertIn("universe[0700]", fields)
        self.assertIn("universe[AMGN]", fields)
        self.assertIn("target_weights[0700]", fields)
        self.assertIn("target_weights[AMGN]", fields)
        self.assertIn("target_weights[LLY]", fields)
        self.assertEqual(result.universe_removed, ("0700",))
        self.assertEqual(result.universe_added, ("AMGN",))
        self.assertEqual(result.weights_removed, ("0700",))
        self.assertEqual(result.weights_added, ("AMGN",))
        self.assertEqual(result.weights_changed, ("LLY",))

    def test_market_change_counts_as_a_universe_difference(self) -> None:
        left = _spec()
        right = _spec(universe=(
            Instrument("LLY", "US", "USD"), Instrument("0700", "HK", "USD")))
        result = service.compare_specs(left, right)
        self.assertFalse(result.identical)
        self.assertIn("universe[0700]", {d.field for d in result.diffs})

    def test_costs_display_distinguishes_sentinel_from_explicit(self) -> None:
        result = service.compare_specs(self.spec, _spec(costs=CostModel()))
        costs = [diff for diff in result.diffs if diff.field == "costs"]
        self.assertEqual(len(costs), 1)
        self.assertEqual(costs[0].left, "預設（FA_BACKTEST_*）")
        self.assertTrue(costs[0].right.startswith("自訂："))

    def test_compare_strategies_uses_the_stored_rows(self) -> None:
        first = self.create(name="One")
        second = self.create(name="Two", spec=_fixed())
        result = service.compare_strategies(
            first.strategy_id, second.strategy_id, repository_path=self.db)
        self.assertFalse(result.identical)
        self.assertEqual(result.left.name, "One")
        self.assertEqual(result.right.name, "Two")
        self.assertIn("weighting", {diff.field for diff in result.diffs})

    def test_compare_specs_never_opens_a_repository(self) -> None:
        with mock.patch.object(service.Repository, "__init__", side_effect=AssertionError):
            result = service.compare_specs(self.spec, self.spec)
        self.assertTrue(result.identical)


if __name__ == "__main__":
    unittest.main()
