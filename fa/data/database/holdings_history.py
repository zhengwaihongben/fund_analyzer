# -*- coding: utf-8 -*-
"""Holdings revisions: the same quarter may be imported more than once.

``holdings_snapshots`` remains the per-quarter *head* (one row per fund and
quarter).  Every stored version is recorded in ``holdings_snapshot_revisions``
together with the assets that were disclosed at that time, so a later import
never destroys the data an earlier estimate was based on.

``revision_id`` is a content hash: sha1 over ``fund|quarter|digest|fetched_at``
where ``digest`` is sha256 of the canonical JSON of the normalised payload
(keys sorted, weights rounded to ten decimals).  The payload covers the
disclosed portfolio (assets, holding_date, disclosure_date, disclosure type,
source, fund, quarter) **and** the provenance fields that change how the
numbers should be read: ``holdings_scope``, ``disclosure_evidence``,
``source_url`` and ``source_record_id``.  Correcting any of those is therefore a
new revision instead of a silent overwrite of the head (QD1-F3).  The exact
field list is documented on :func:`canonical_payload`; the schema-v12 backfill
(fa11 -> 12) builds its ``revision_no = 1`` rows with the same formula, so
legacy and imported revisions hash consistently.

Re-importing identical content with the same ``fetched_at`` therefore yields
the same id and adds no revision; ``revision_no`` is scoped to
``(fund_code, quarter)``.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Iterable

from fa.models.asset import Asset, AssetType

SCOPE_TOP10 = "top10"
SCOPE_FULL = "full_portfolio"
SCOPE_PARTIAL = "partial"
SCOPE_UNKNOWN = "unknown_scope"
SCOPES = (SCOPE_TOP10, SCOPE_FULL, SCOPE_PARTIAL, SCOPE_UNKNOWN)

TYPE_OBSERVED = "observed"
TYPE_ESTIMATED = "estimated"
TYPE_UNKNOWN = "unknown"
DISCLOSURE_TYPES = (TYPE_OBSERVED, TYPE_ESTIMATED, TYPE_UNKNOWN)

PROVIDER_YAHOO = "yahoo"
MAPPING_SOURCES = ("manual", "override-table", "provider")

_WEIGHT_DECIMALS = 10


def _iso(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.isoformat(timespec="seconds")
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def canonical_asset(asset: Asset) -> dict[str, Any]:
    """One asset in the canonical (hashable) payload form."""
    return {
        "asset_id": str(asset.asset_id),
        "asset_type": asset.asset_type.value,
        "asset_type_confidence": (None if asset.asset_type_confidence is None
                                  else round(float(asset.asset_type_confidence), 6)),
        "asset_type_source": str(asset.asset_type_source or ""),
        "currency": str(asset.currency or ""),
        "identifier": str(asset.identifier or ""),
        "market": str(asset.market or ""),
        "name": str(asset.name or ""),
        "ticker": str(asset.ticker or ""),
        "weight": round(float(asset.weight), _WEIGHT_DECIMALS),
    }


def canonical_payload(*, fund_code: str, quarter: str, holding_date: date | None,
                      disclosure_date: date | None, disclosure_date_type: str,
                      source: str, assets: Iterable[Asset],
                      holdings_scope: str = SCOPE_UNKNOWN,
                      disclosure_evidence: str = "",
                      source_url: str = "",
                      source_record_id: str = "") -> str:
    """The exact byte payload ``revision_id`` hashes.

    Hash inputs (all of them, stable ordering):

    - ``fund_code``, ``quarter``;
    - ``holding_date``, ``disclosure_date`` (ISO-8601 or ``""``);
    - ``disclosure_date_type`` (``observed`` / ``estimated`` / ``unknown``);
    - ``source``, ``source_url``, ``source_record_id``;
    - ``holdings_scope`` (``top10`` / ``partial`` / ``full_portfolio`` /
      ``unknown_scope``);
    - ``disclosure_evidence``;
    - ``assets`` sorted by ``asset_id``: ``asset_id``, ``name``, ``ticker``,
      ``identifier``, ``market``, ``currency``, ``asset_type``,
      ``asset_type_source``, ``asset_type_confidence``, ``weight`` (rounded to
      ten decimals).

    Volatile metadata (created_at, fetched_at, available_at, raw payload file
    path) is **not** part of the digest; ``fetched_at`` is appended by
    :func:`revision_id_for` so identical content re-imported later still maps to
    a new revision only when the caller supplies a new ``fetched_at``.
    """
    rows = sorted((canonical_asset(asset) for asset in assets),
                  key=lambda row: row["asset_id"])
    payload = {
        "fund_code": str(fund_code),
        "quarter": str(quarter),
        "holding_date": _iso(holding_date),
        "disclosure_date": _iso(disclosure_date),
        "disclosure_date_type": str(disclosure_date_type),
        "source": str(source or ""),
        "source_url": str(source_url or ""),
        "source_record_id": str(source_record_id or ""),
        "holdings_scope": str(holdings_scope or ""),
        "disclosure_evidence": str(disclosure_evidence or ""),
        "assets": rows,
    }
    return json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def content_digest(*, fund_code: str, quarter: str, holding_date: date | None,
                   disclosure_date: date | None, disclosure_date_type: str,
                   source: str, assets: Iterable[Asset],
                   holdings_scope: str = SCOPE_UNKNOWN,
                   disclosure_evidence: str = "",
                   source_url: str = "",
                   source_record_id: str = "") -> str:
    payload = canonical_payload(
        fund_code=fund_code, quarter=quarter, holding_date=holding_date,
        disclosure_date=disclosure_date,
        disclosure_date_type=disclosure_date_type, source=source,
        assets=assets, holdings_scope=holdings_scope,
        disclosure_evidence=disclosure_evidence, source_url=source_url,
        source_record_id=source_record_id)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def revision_id_for(fund_code: str, quarter: str, digest: str,
                    fetched_at: datetime | None = None) -> str:
    """sha1(20) content hash — see the module docstring for the exact input."""
    raw = f"{fund_code}|{quarter}|{digest}|{_iso(fetched_at)}".encode("utf-8")
    return hashlib.sha1(raw).hexdigest()[:20]


@dataclass
class HoldingRevision:
    """One stored version of one quarter's disclosed portfolio."""

    fund_code: str
    quarter: str
    revision_id: str
    revision_no: int
    holding_date: date | None = None
    disclosure_date: date | None = None
    disclosure_date_type: str = TYPE_UNKNOWN
    disclosure_source: str = ""
    disclosure_confidence: float | None = None
    disclosure_evidence: str = ""
    disclosure_checked_at: datetime | None = None
    source: str = ""
    source_url: str = ""
    source_record_id: str = ""
    fetched_at: datetime | None = None
    available_at: datetime | None = None
    raw_payload_hash: str = ""
    raw_payload_path: str = ""
    holdings_scope: str = SCOPE_UNKNOWN
    total_reported_weight: float = 0.0
    assets: list[Asset] = field(default_factory=list)
    created_at: datetime | None = None
    warnings: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.fund_code = str(self.fund_code or "").strip()
        self.quarter = str(self.quarter or "").strip()
        self.revision_id = str(self.revision_id or "").strip()
        self.disclosure_date_type = str(self.disclosure_date_type or TYPE_UNKNOWN)
        if self.disclosure_date_type not in DISCLOSURE_TYPES:
            self.disclosure_date_type = TYPE_UNKNOWN
        if self.holdings_scope not in SCOPES:
            self.holdings_scope = SCOPE_UNKNOWN
        self.assets = list(self.assets or [])

    @property
    def derived_estimated(self) -> int:
        """Compatibility mirror: 1 for estimated/unknown, 0 only for observed."""
        return 0 if self.disclosure_date_type == TYPE_OBSERVED else 1

    def to_row(self) -> dict[str, Any]:
        return {
            "revision_id": self.revision_id,
            "fund_code": self.fund_code,
            "quarter": self.quarter,
            "revision_no": int(self.revision_no),
            "holding_date": _iso(self.holding_date) or None,
            "disclosure_date": _iso(self.disclosure_date) or None,
            "disclosure_date_type": self.disclosure_date_type,
            "disclosure_source": self.disclosure_source or None,
            "disclosure_confidence": self.disclosure_confidence,
            "disclosure_evidence": self.disclosure_evidence or None,
            "disclosure_checked_at": _iso(self.disclosure_checked_at) or None,
            "source": self.source or None,
            "source_url": self.source_url or None,
            "source_record_id": self.source_record_id or None,
            "fetched_at": _iso(self.fetched_at) or None,
            "available_at": _iso(self.available_at) or None,
            "raw_payload_hash": self.raw_payload_hash or None,
            "raw_payload_path": self.raw_payload_path or None,
            "holdings_scope": self.holdings_scope,
            "total_reported_weight": float(self.total_reported_weight or 0.0),
            "created_at": _iso(self.created_at) or datetime.now().isoformat(
                timespec="seconds"),
            "assets": [
                {
                    "asset_id": asset.asset_id,
                    "name": asset.name,
                    "ticker": asset.ticker,
                    "identifier": asset.identifier or "",
                    "weight": float(asset.weight),
                    "asset_type": asset.asset_type.value,
                    "asset_type_source": asset.asset_type_source or "",
                    "asset_type_confidence": asset.asset_type_confidence,
                    "market": asset.market,
                    "currency": asset.currency,
                }
                for asset in self.assets
            ],
        }


def revision_from_row(row: Any, assets: Iterable[Any] = ()) -> HoldingRevision:
    """Build a :class:`HoldingRevision` from a sqlite row plus asset rows."""
    def value(key: str, default: Any = None) -> Any:
        try:
            return row[key]
        except (KeyError, IndexError):
            return default

    return HoldingRevision(
        fund_code=value("fund_code", ""),
        quarter=value("quarter", ""),
        revision_id=value("revision_id", ""),
        revision_no=int(value("revision_no", 1) or 1),
        holding_date=_parse_date(value("holding_date")),
        disclosure_date=_parse_date(value("disclosure_date")),
        disclosure_date_type=value("disclosure_date_type", TYPE_UNKNOWN),
        disclosure_source=value("disclosure_source") or "",
        disclosure_confidence=value("disclosure_confidence"),
        disclosure_evidence=value("disclosure_evidence") or "",
        disclosure_checked_at=_parse_datetime(value("disclosure_checked_at")),
        source=value("source") or "",
        source_url=value("source_url") or "",
        source_record_id=value("source_record_id") or "",
        fetched_at=_parse_datetime(value("fetched_at")),
        available_at=_parse_datetime(value("available_at")),
        raw_payload_hash=value("raw_payload_hash") or "",
        raw_payload_path=value("raw_payload_path") or "",
        holdings_scope=value("holdings_scope", SCOPE_UNKNOWN),
        total_reported_weight=float(value("total_reported_weight") or 0.0),
        created_at=_parse_datetime(value("created_at")),
        assets=[asset_from_row(item) for item in assets],
    )


def asset_from_row(row: Any) -> Asset:
    def value(key: str, default: Any = None) -> Any:
        try:
            return row[key]
        except (KeyError, IndexError):
            return default

    return Asset(
        asset_id=value("asset_id", ""),
        name=value("name") or value("asset_id", ""),
        asset_type=AssetType.parse(value("asset_type")),
        ticker=value("ticker"),
        market=value("market"),
        currency=value("currency") or "",
        weight=value("weight", 0.0),
        identifier=value("identifier") or "",
        asset_type_source=value("asset_type_source") or "",
        asset_type_confidence=value("asset_type_confidence"),
        provider_symbol=value("provider_symbol") or "",
        mapping_status=value("mapping_status") or "",
    )


def _parse_date(value: Any) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _parse_datetime(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


__all__ = [
    "DISCLOSURE_TYPES",
    "HoldingRevision",
    "MAPPING_SOURCES",
    "PROVIDER_YAHOO",
    "SCOPES",
    "SCOPE_FULL",
    "SCOPE_PARTIAL",
    "SCOPE_TOP10",
    "SCOPE_UNKNOWN",
    "TYPE_ESTIMATED",
    "TYPE_OBSERVED",
    "TYPE_UNKNOWN",
    "canonical_asset",
    "canonical_payload",
    "content_digest",
    "revision_from_row",
    "revision_id_for",
    "asset_from_row",
]
