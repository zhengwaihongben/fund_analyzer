# -*- coding: utf-8 -*-
"""QDII-D1: same-quarter holdings revisions are append-only history."""
from __future__ import annotations

import inspect
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

from fa.data.database import holdings_history
from fa.data.database.connection import connect
from fa.data.database.repository import Repository, snapshot_from_assets
from fa.models.asset import Asset, AssetType
from fa.models.holding import HoldingSnapshot


def _asset(asset_id: str, weight: float) -> Asset:
    return Asset(asset_id=asset_id, name=asset_id, asset_type=AssetType.EQUITY,
                 ticker=asset_id, market="US", currency="USD", weight=weight)


def _snapshot(*, disclosure: date = date(2025, 4, 21),
              weight: float = 0.5, fetched_at=None,
              disclosure_date_type: str = "estimated",
              disclosure_source: str = "",
              disclosure_confidence=None,
              disclosure_evidence: str = "",
              holdings_scope: str = "top10",
              source_url: str = "",
              source_record_id: str = "",
              raw_payload_hash: str = "",
              raw_payload_path: str = "",
              available_at=None) -> HoldingSnapshot:
    return HoldingSnapshot(
        fund_code="000001", assets=[_asset("A1", weight)],
        quarter="2025Q1", holding_date=date(2025, 3, 31),
        disclosure_date=disclosure, source="probe", fetched_at=fetched_at,
        disclosure_date_type=disclosure_date_type,
        disclosure_source=disclosure_source,
        disclosure_confidence=disclosure_confidence,
        disclosure_evidence=disclosure_evidence,
        holdings_scope=holdings_scope,
        source_url=source_url, source_record_id=source_record_id,
        raw_payload_hash=raw_payload_hash, raw_payload_path=raw_payload_path,
        available_at=available_at,
    )


class RevisionRepositoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "x.db"
        connect(self.path).close()
        self.repository = Repository(self.path)

    def tearDown(self) -> None:
        self.repository.close()
        self._tmp.cleanup()

    def test_repeated_identical_content_adds_no_revision(self) -> None:
        fetched = datetime(2025, 5, 1, tzinfo=timezone.utc)
        self.repository.save_snapshot(_snapshot(fetched_at=fetched))
        self.repository.save_snapshot(_snapshot(fetched_at=fetched))
        revisions = self.repository.load_snapshot_revisions("000001")
        self.assertEqual(len(revisions), 1)
        self.assertEqual(revisions[0].revision_no, 1)
        self.assertEqual(revisions[0].fetched_at, fetched)

    def test_changed_content_appends_the_next_revision_number(self) -> None:
        self.repository.save_snapshot(_snapshot())
        self.repository.save_snapshot(_snapshot(weight=0.6))
        revisions = self.repository.load_snapshot_revisions("000001", "2025Q1")
        self.assertEqual([item.revision_no for item in revisions], [1, 2])
        self.assertEqual(revisions[1].total_reported_weight, 0.6)

    def test_save_revision_is_idempotent_for_the_same_id(self) -> None:
        self.repository.save_snapshot(_snapshot())
        revision = self.repository.load_snapshot_revisions("000001")[0]
        before = len(self.repository.load_snapshot_revisions("000001"))
        self.repository.save_snapshot_revision(revision)
        self.assertEqual(len(self.repository.load_snapshot_revisions("000001")), before)

    def test_snapshot_revision_as_of_respects_disclosure_dates(self) -> None:
        self.repository.save_snapshot(_snapshot(disclosure=date(2025, 4, 21)))
        self.repository.save_snapshot(_snapshot(disclosure=date(2025, 4, 25),
                                                weight=0.7))
        self.assertIsNone(self.repository.snapshot_revision_as_of(
            "000001", date(2025, 4, 20)))
        first = self.repository.snapshot_revision_as_of("000001", date(2025, 4, 22))
        self.assertEqual(first.disclosure_date, date(2025, 4, 21))
        second = self.repository.snapshot_revision_as_of("000001", date(2025, 4, 26))
        self.assertEqual(second.revision_no, 2)

    def test_signature_and_head_mirror(self) -> None:
        signature = inspect.signature(Repository.snapshot_revision_as_of)
        self.assertEqual(signature.return_annotation, "HoldingRevision | None")
        self.assertIn("day", signature.parameters)
        self.repository.save_snapshot(_snapshot())
        revision = self.repository.load_snapshot_revisions("000001")[0]
        snapshot = snapshot_from_assets(revision)
        self.assertEqual(snapshot.fund_code, "000001")
        self.assertEqual(len(snapshot.assets), 1)


class HeadProvenanceTests(unittest.TestCase):
    """QD1-F1: snapshot_as_of() must not drop the head's provenance."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "x.db"
        connect(self.path).close()
        self.repository = Repository(self.path)

    def tearDown(self) -> None:
        self.repository.close()
        self._tmp.cleanup()

    def _round_trip(self, **kwargs) -> HoldingSnapshot:
        self.repository.save_snapshot(_snapshot(**kwargs))
        snapshot = self.repository.snapshot_as_of("000001", date(2026, 1, 1))
        self.assertIsNotNone(snapshot)
        return snapshot

    def test_estimated_top10_round_trips_every_provenance_field(self) -> None:
        fetched = datetime(2025, 5, 2, 8, 0, tzinfo=timezone.utc)
        snapshot = self._round_trip(
            disclosure_date_type="estimated",
            disclosure_source="rule:quarter_end+21",
            disclosure_confidence=0.3,
            holdings_scope="top10", fetched_at=fetched,
            source_url="https://example.test/q1",
            source_record_id="rec-1",
            raw_payload_hash="a" * 64,
            raw_payload_path="data/qdii_raw/000001/2025Q1.json",
            available_at=datetime(2025, 5, 3, tzinfo=timezone.utc),
        )
        self.assertEqual(snapshot.disclosure_date_type, "estimated")
        self.assertTrue(snapshot.disclosure_date_estimated)
        self.assertEqual(snapshot.holdings_scope, "top10")
        self.assertEqual(snapshot.disclosure_source, "rule:quarter_end+21")
        self.assertEqual(snapshot.disclosure_confidence, 0.3)
        self.assertEqual(snapshot.fetched_at, fetched)
        self.assertEqual(snapshot.source_url, "https://example.test/q1")
        self.assertEqual(snapshot.source_record_id, "rec-1")
        self.assertEqual(snapshot.raw_payload_hash, "a" * 64)
        self.assertEqual(snapshot.raw_payload_path,
                         "data/qdii_raw/000001/2025Q1.json")
        self.assertEqual(snapshot.available_at,
                         datetime(2025, 5, 3, tzinfo=timezone.utc))
        self.assertEqual(snapshot.total_reported_weight, 0.5)

    def test_observed_partial_round_trips_every_provenance_field(self) -> None:
        fetched = datetime(2025, 5, 2, 9, 30, tzinfo=timezone.utc)
        snapshot = self._round_trip(
            disclosure_date_type="observed",
            disclosure_source="eastmoney",
            disclosure_evidence="sha256:abc",
            holdings_scope="partial", fetched_at=fetched,
        )
        self.assertEqual(snapshot.disclosure_date_type, "observed")
        self.assertFalse(snapshot.disclosure_date_estimated)
        self.assertEqual(snapshot.holdings_scope, "partial")
        self.assertEqual(snapshot.disclosure_source, "eastmoney")
        self.assertEqual(snapshot.disclosure_evidence, "sha256:abc")
        self.assertEqual(snapshot.fetched_at, fetched)


class HeadOrderingTests(unittest.TestCase):
    """QD1-F2/F3: the head only moves forward and matches its revision."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "x.db"
        connect(self.path).close()
        self.repository = Repository(self.path)

    def tearDown(self) -> None:
        self.repository.close()
        self._tmp.cleanup()

    def test_reimporting_an_older_revision_does_not_move_the_head_back(self) -> None:
        self.repository.save_snapshot(_snapshot(disclosure=date(2025, 5, 20)))
        self.repository.save_snapshot(_snapshot(disclosure=date(2025, 4, 15),
                                                weight=0.6))
        revisions = self.repository.load_snapshot_revisions("000001")
        self.assertEqual(len(revisions), 2)
        head = self.repository.snapshot_as_of("000001", date(2026, 1, 1))
        self.assertEqual(head.disclosure_date, date(2025, 5, 20))
        current = self.repository.load_snapshot_revisions("000001")[-1]
        self.assertGreater(current.revision_no, 1)

    def test_replaying_the_older_revision_keeps_the_newer_head(self) -> None:
        newer = self.repository.save_snapshot(_snapshot(disclosure=date(2025, 5, 20)))
        older_snapshot = _snapshot(disclosure=date(2025, 4, 15), weight=0.6)
        self.repository.save_snapshot(older_snapshot)
        older = [item for item in self.repository.load_snapshot_revisions("000001")
                 if item.disclosure_date == date(2025, 4, 15)][0]
        # A replay of the stored (older) revision must be a no-op for the head.
        self.repository.save_snapshot_revision(older)
        head = self.repository.snapshot_as_of("000001", date(2026, 1, 1))
        self.assertEqual(head.disclosure_date, date(2025, 5, 20))
        self.assertEqual(head.fund_code, "000001")
        self.assertEqual(len(self.repository.load_snapshot_revisions("000001")), 2)
        self.assertTrue(newer)

    def test_same_fetched_at_scope_correction_is_a_new_revision(self) -> None:
        fetched = datetime(2025, 5, 2, tzinfo=timezone.utc)
        self.repository.save_snapshot(_snapshot(
            fetched_at=fetched, holdings_scope="top10"))
        self.repository.save_snapshot(_snapshot(
            fetched_at=fetched, holdings_scope="partial"))
        revisions = self.repository.load_snapshot_revisions("000001")
        self.assertEqual(len(revisions), 2)
        self.assertNotEqual(revisions[0].revision_id, revisions[1].revision_id)
        head = self.repository.snapshot_as_of("000001", date(2026, 1, 1))
        self.assertEqual(head.holdings_scope, "partial")
        self.assertEqual(head.holdings_scope, revisions[1].holdings_scope)

    def test_scope_and_evidence_change_the_content_digest(self) -> None:
        kwargs = dict(fund_code="000001", quarter="2025Q1",
                      holding_date=date(2025, 3, 31),
                      disclosure_date=date(2025, 4, 21),
                      disclosure_date_type="estimated", source="probe",
                      assets=[_asset("A1", 0.5)])
        base = holdings_history.content_digest(**kwargs)
        scoped = holdings_history.content_digest(
            **kwargs, holdings_scope="partial")
        evidenced = holdings_history.content_digest(
            **kwargs, disclosure_evidence="sha256:abc")
        self.assertNotEqual(base, scoped)
        self.assertNotEqual(base, evidenced)
        self.assertNotEqual(scoped, evidenced)


class HashContractTests(unittest.TestCase):
    def test_revision_id_is_a_sha1_prefix_of_the_declared_input(self) -> None:
        digest = holdings_history.content_digest(
            fund_code="000001", quarter="2025Q1", holding_date=date(2025, 3, 31),
            disclosure_date=date(2025, 4, 21), disclosure_date_type="estimated",
            source="probe", assets=[_asset("A1", 0.5)])
        first = holdings_history.revision_id_for("000001", "2025Q1", digest)
        second = holdings_history.revision_id_for("000001", "2025Q1", digest)
        self.assertEqual(first, second)
        self.assertEqual(len(first), 20)

    def test_weights_are_rounded_so_float_noise_does_not_hash(self) -> None:
        one = holdings_history.content_digest(
            fund_code="000001", quarter="2025Q1", holding_date=None,
            disclosure_date=None, disclosure_date_type="unknown", source="",
            assets=[_asset("A1", 0.1 + 0.2)])
        two = holdings_history.content_digest(
            fund_code="000001", quarter="2025Q1", holding_date=None,
            disclosure_date=None, disclosure_date_type="unknown", source="",
            assets=[_asset("A1", 0.3)])
        self.assertEqual(one, two)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
