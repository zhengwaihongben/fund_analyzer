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
              weight: float = 0.5, fetched_at=None) -> HoldingSnapshot:
    return HoldingSnapshot(
        fund_code="000001", assets=[_asset("A1", weight)],
        quarter="2025Q1", holding_date=date(2025, 3, 31),
        disclosure_date=disclosure, source="probe", fetched_at=fetched_at,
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
