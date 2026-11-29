# -*- coding: utf-8 -*-
"""Monitor-M5 snapshot contract: normalisation, digests and verification.

A *snapshot* is the immutable record of one monitor calculation: the payload
that the GUI/CLI already builds is normalised into a JSON-safe dict with a
deterministic ``snapshot_id`` and two content digests, so that

* a stored snapshot can be re-read and compared with the payload that produced
  it (:func:`verify_snapshot`), and
* the exact same instant/state always maps to the same primary key.

Layout and field semantics follow ``specs/MON_M5_snapshot_evaluation_spec.md``
§3.1/§3.2.  This module only *derives*; persistence lives in
:mod:`fa.data.quote_repository`, reporting in
:mod:`fa.analysis.monitor_evaluation`.

Design notes
------------
* Everything is normalised to JSON primitives, so a digest computed on the
  in-memory record equals the digest of the record after a sqlite JSON round
  trip (no ``datetime``/``date`` survives into the record).
* ``NQ`` futures are reference-only (M5-01d): they never enter
  ``known_nav_contribution`` or ``covered_average_return``.
* No third-party imports: normalization must work with the standard library
  only, and this module never touches the network.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from datetime import date, datetime, timezone
from typing import Any

#: Contract version carried by every record (also stored in sqlite).
SNAPSHOT_CONTRACT_VERSION = "M5"

#: NQ futures are shown for context only and never added to the estimate.
NQ_REFERENCE_ONLY = True

#: Coverage buckets, ordered from least to most informative.
COVERAGE_BUCKETS = ("none", "low", "mid", "high")

#: Upper (exclusive) edges: none ``r<=0``, low ``0<r<0.3``, mid ``0.3<=r<0.6``,
#: high ``r>=0.6`` (ruling M5-G).
COVERAGE_BUCKET_EDGES = {"low": 0.3, "mid": 0.6}

#: Per-holding fields persisted with the snapshot (§3.2).  ``weight`` is in
#: percentage points, matching the monitor payload.
HOLDING_FIELDS = (
    "ticker",
    "name",
    "weight",
    "market",
    "currency",
    "asset_type",
    "status_code",
    "bucket",
    "bucket_reason",
    "status",
    "quality_status",
    "quote_session",
    "quote_time",
    "quote_age_seconds",
    "reference_date",
    "reference_price",
    "reference_type",
    "regular_price",
    "post_price",
    "change_pct",
    "local_change",
    "fx_change",
    "cny_change",
    "nav_contribution",
    "fx_status",
    "fx_quote_type",
    "fx_reference_rate",
    "fx_latest_rate",
    "fx_rate",
    "fx_quote_time",
    "fx_quote_time_source",
    "provider",
    "provider_symbol",
    "quote_type",
    "mapping_source",
    "mapping_reason",
)

#: The five weight buckets M3 splits the fund into.
WEIGHT_BUCKETS = ("covered", "stale", "missing", "unsupported", "undisclosed")

_HOLDING_NUMERIC = frozenset({
    "weight", "quote_age_seconds", "reference_price", "regular_price",
    "post_price", "change_pct", "local_change", "fx_change", "cny_change",
    "nav_contribution", "fx_reference_rate", "fx_latest_rate", "fx_rate",
})
_HOLDING_TIME = frozenset({"quote_time", "reference_date"})

_DIGEST_EXCLUDED = ("created_at", "payload_digest")


class SnapshotContractError(ValueError):
    """The payload cannot satisfy the §3.1 snapshot contract."""


# --- generic normalisation helpers ---------------------------------------
def _jsonable(value: Any) -> Any:
    """Recursively convert a payload value into JSON primitives."""
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_jsonable(item) for item in value]
    return str(value)


def _num(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _iso_text(value: Any) -> str | None:
    """ISO text for timestamps; an empty string means "no value"."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        text = value.strip()
        return text or None
    return str(value)


def _as_utc(value: Any, *, field: str = "snapshot_at") -> datetime:
    """Parse ``value`` into an aware UTC datetime or raise a contract error."""
    if isinstance(value, datetime):
        moment = value if value.tzinfo is not None else value.replace(
            tzinfo=timezone.utc)
        return moment.astimezone(timezone.utc)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=timezone.utc)
    if isinstance(value, str) and value.strip():
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            moment = datetime.fromisoformat(text)
        except ValueError as exc:
            raise SnapshotContractError(
                "{} 不是可解析的 ISO 時間：{!r}".format(field, value)) from exc
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.astimezone(timezone.utc)
    raise SnapshotContractError(
        "{} 缺失或無法解析（值為 {!r}）：snapshot 必須有觀測時點".format(field, value))


def canonical_json(value: Any) -> str:
    """Stable JSON text used for both content digests."""
    return json.dumps(_jsonable(value), ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), default=str)


def digest_of(value: Any) -> str:
    """sha256 of the canonical record, ignoring ``created_at``/``payload_digest``."""
    body: Any = value
    if isinstance(value, Mapping):
        body = {key: item for key, item in value.items()
                if key not in _DIGEST_EXCLUDED}
    return hashlib.sha256(canonical_json(body).encode("utf-8")).hexdigest()


def coverage_bucket(ratio: float | None) -> str:
    """Bucket a coverage ratio (``None`` counts as ``none``)."""
    value = _num(ratio)
    if value is None or value <= 0:
        return "none"
    if value < COVERAGE_BUCKET_EDGES["low"]:
        return "low"
    if value < COVERAGE_BUCKET_EDGES["mid"]:
        return "mid"
    return "high"


def monitor_snapshot_id(fund_code: str, snapshot_at: Any,
                        market_state: str) -> str:
    """Deterministic primary key: ``mon-{fund}-{UTC stamp}-{state}``."""
    code = str(fund_code or "").strip()
    if not code:
        raise SnapshotContractError("fund_code 缺失，無法建立 snapshot_id")
    state = str(market_state or "").strip()
    if not state:
        raise SnapshotContractError("market_state 缺失，無法建立 snapshot_id")
    instant = _as_utc(snapshot_at)
    return "mon-{}-{}-{}".format(code, instant.strftime("%Y%m%dT%H%M%SZ"), state)


def _holding_fields(holding: Mapping) -> dict:
    """Normalise one holding to the §3.2 field set (JSON primitives)."""
    row: dict[str, Any] = {}
    for key in HOLDING_FIELDS:
        value = holding.get(key)
        if key in _HOLDING_NUMERIC:
            row[key] = _num(value)
        elif key in _HOLDING_TIME:
            row[key] = _iso_text(value)
        else:
            row[key] = _jsonable(value)
    return row


def _holding_with_fx(holding: Mapping, fx_provider: Mapping) -> dict:
    """Per-holding fields plus the payload-level FX provenance (ruling M5-B)."""
    row = _holding_fields(holding)
    row["fx_rate"] = row["fx_latest_rate"]
    row["fx_quote_time"] = _iso_text(fx_provider.get("fetched_at"))
    row["fx_quote_time_source"] = "fx_provider.fetched_at"
    return row


def holdings_digest(holdings: Iterable[Mapping], *, fund_code: str = "",
                    quarter: Any = None) -> str:
    """sha256 over the per-holding fields, sorted by ticker."""
    rows = [_holding_fields(item) for item in holdings or ()
            if isinstance(item, Mapping)]
    rows.sort(key=lambda row: (str(row.get("ticker") or ""),
                               str(row.get("name") or "")))
    body = {
        "fund_code": str(fund_code or ""),
        "quarter": _text(quarter),
        "holdings": rows,
    }
    return hashlib.sha256(canonical_json(body).encode("utf-8")).hexdigest()


def _derive_holdings_snapshot_id(fund_code: str,
                                 quarter: str | None) -> str | None:
    """Existing holdings snapshot id for the quarter (ruling M5-C)."""
    if not quarter:
        return None
    try:
        from fa.data.database.repository import snapshot_id_for
    except Exception:  # noqa: BLE001 - provenance is optional, never fatal
        return None
    try:
        return snapshot_id_for(fund_code, quarter) or None
    except Exception:  # noqa: BLE001 - a missing DB row is not an error
        return None


def record_is_valid(record: Mapping) -> bool:
    """§3.4 validity rule, recomputed from the record itself."""
    status = str(record.get("provider_status") or "")
    summary = record.get("quality_summary") or {}
    if status in ("", "error", "unavailable"):
        return False
    if not isinstance(summary, Mapping) or summary.get("provider_ok") is not True:
        return False
    coverage = _num(record.get("coverage_ratio")) or 0.0
    known = _num(record.get("known_nav_contribution"))
    if coverage <= 0 and known is None:
        return False
    return True


def snapshot_from_payload(payload: Mapping, *, snapshot_at: Any = None) -> dict:
    """Normalise a monitor payload into the §3.1 snapshot record."""
    if not isinstance(payload, Mapping):
        raise SnapshotContractError("payload 必須是 mapping，實際為 {!r}".format(
            type(payload).__name__))
    fund_code = str(payload.get("fund_code") or "").strip()
    if not fund_code:
        raise SnapshotContractError("payload 缺少 fund_code，無法建立 snapshot")

    session = _jsonable(payload.get("session") or {})
    if not isinstance(session, Mapping):
        session = {}
    snapshot = _jsonable(payload.get("snapshot") or {})
    if not isinstance(snapshot, Mapping):
        snapshot = {}
    provider = _jsonable(payload.get("provider") or {})
    if not isinstance(provider, Mapping):
        provider = {}
    fx_provider = _jsonable(payload.get("fx_provider") or {})
    if not isinstance(fx_provider, Mapping):
        fx_provider = {}

    raw_at = snapshot_at if snapshot_at is not None else payload.get("as_of")
    if raw_at in (None, ""):
        raw_at = snapshot.get("fetched_at")
    if raw_at in (None, ""):
        raise SnapshotContractError(
            "payload 缺少 snapshot_at（as_of 與 snapshot.fetched_at 皆為空）："
            "不得以現在時間臆造觀測時點")
    snapshot_at_text = _iso_text(raw_at)
    fetched_at_text = _iso_text(snapshot.get("fetched_at")) or snapshot_at_text

    market_state = str(session.get("session_state") or "").strip() or "UNKNOWN"
    session_date = _text(session.get("session_date"))
    quarter = _text(payload.get("quarter"))

    # Provider status: a whole-payload failure wins over a provider hiccup.
    provider_status = "ok"
    if str(payload.get("status") or "").strip().lower() == "error":
        provider_status = "error"
    elif provider.get("ok") is False:
        provider_status = str(provider.get("error_kind") or "").strip() or "unavailable"

    weights_in = payload.get("weights")
    if isinstance(weights_in, Mapping):
        weights = {bucket: _num(weights_in.get(bucket)) or 0.0
                   for bucket in WEIGHT_BUCKETS}
    else:
        weights = {
            "covered": _num(payload.get("covered_weight")) or 0.0,
            "stale": _num(payload.get("stale_weight")) or 0.0,
            "missing": _num(payload.get("missing_weight")) or 0.0,
            "unsupported": _num(payload.get("unsupported_weight")) or 0.0,
            "undisclosed": _num(payload.get("undisclosed_weight")) or 0.0,
        }

    holdings = [_holding_with_fx(item, fx_provider)
                for item in payload.get("holdings") or ()
                if isinstance(item, Mapping)]
    warnings = [_text(item) for item in payload.get("messages") or ()
                if item is not None]
    coverage_ratio = _num(payload.get("coverage_ratio"))
    bucket = coverage_bucket(coverage_ratio)
    contribution_version = _text(payload.get("contribution_version")) or ""

    quality_summary = {
        "provider_ok": provider.get("ok") is True,
        "provider_status": provider_status,
        "overall_quality": _text(payload.get("overall_quality")) or "",
        "quote_count": int(_num(snapshot.get("quote_count")) or 0),
        "covered_weight": weights["covered"],
        "stale_weight": weights["stale"],
        "missing_weight": weights["missing"],
        "unsupported_weight": weights["unsupported"],
        "undisclosed_weight": weights["undisclosed"],
        "coverage_ratio": coverage_ratio,
        "coverage_bucket": bucket,
        "holdings_count": len(holdings),
        "warnings_count": len(warnings),
    }

    holdings_snapshot_id = _derive_holdings_snapshot_id(fund_code, quarter)

    record: dict[str, Any] = {
        "snapshot_id": monitor_snapshot_id(fund_code, snapshot_at_text,
                                          market_state),
        "fund_code": fund_code,
        "contract_version": SNAPSHOT_CONTRACT_VERSION,
        "model_version": contribution_version,
        "contribution_version": contribution_version,
        "coverage_basis": _text(payload.get("coverage_basis")) or "fund_total_weight",
        "market_state": market_state,
        "session_date": session_date,
        "snapshot_at": snapshot_at_text,
        "fetched_at": fetched_at_text,
        "provider_status": provider_status,
        "session": dict(session),
        "provider": dict(provider),
        "fx_provider": dict(fx_provider),
        "overall_quality": _text(payload.get("overall_quality")),
        "coverage_ratio": coverage_ratio,
        "covered_weight": _num(payload.get("covered_weight")),
        "coverage_bucket": bucket,
        "known_nav_contribution": _num(payload.get("known_nav_contribution")),
        "covered_average_return": _num(payload.get("covered_average_return")),
        "covered_weighted_return": _num(payload.get("covered_weighted_return")),
        "local_contribution": _num(payload.get("local_contribution")),
        "fx_contribution": _num(payload.get("fx_contribution")),
        "interaction_contribution": _num(payload.get("interaction_contribution")),
        "weights": weights,
        "stale_weight": _num(payload.get("stale_weight")),
        "missing_weight": _num(payload.get("missing_weight")),
        "unsupported_weight": _num(payload.get("unsupported_weight")),
        "undisclosed_weight": _num(payload.get("undisclosed_weight")),
        "uncovered_weight": _num(payload.get("uncovered_weight")),
        "total_weight": _num(payload.get("total_weight")),
        "disclosed_weight": _num(payload.get("disclosed_weight")),
        "holdings_snapshot_id": holdings_snapshot_id,
        "holdings_id_status": "derived" if holdings_snapshot_id else "unknown",
        "holdings_scope": _text(payload.get("holdings_scope")),
        "scope_source": _text(payload.get("scope_source")),
        "quarter": quarter,
        "holding_date": _text(payload.get("holding_date")),
        "disclosure_date": _text(payload.get("disclosure_date")),
        "disclosure_date_type": _text(payload.get("disclosure_date_type")),
        "nq_futures_return": _num(payload.get("nq_futures_return")),
        "nq_reference_only": NQ_REFERENCE_ONLY,
        "yesterday_official_return": _num(
            payload.get("yesterday_official_return")),
        "holdings": holdings,
        "warnings": warnings,
        "quality_summary": quality_summary,
    }
    record["holdings_digest"] = holdings_digest(
        holdings, fund_code=fund_code, quarter=quarter)
    record["is_valid"] = record_is_valid(record)
    record["payload_digest"] = digest_of(record)
    return record


def verify_snapshot(record: Mapping) -> tuple[bool, str]:
    """Recompute every digest of ``record`` and report the first mismatch."""
    if not isinstance(record, Mapping):
        return False, "記錄不是 mapping"
    version = str(record.get("contract_version") or "")
    if version != SNAPSHOT_CONTRACT_VERSION:
        return False, "contract_version={!r}，需要 {!r}".format(
            version, SNAPSHOT_CONTRACT_VERSION)
    stored = str(record.get("payload_digest") or "")
    if not stored:
        return False, "payload_digest 缺失"
    actual = digest_of(record)
    if actual != stored:
        return False, "payload_digest 不符：記錄內容已被改動（{} != {}）".format(
            actual[:12], stored[:12])
    holdings = [item for item in record.get("holdings") or ()
                if isinstance(item, Mapping)]
    expected = holdings_digest(holdings,
                               fund_code=str(record.get("fund_code") or ""),
                               quarter=record.get("quarter"))
    if str(record.get("holdings_digest") or "") != expected:
        return False, "holdings_digest 不符：持倉內容已被改動"
    covered = _num(record.get("covered_weight"))
    if covered is not None:
        total = sum(_num(row.get("weight")) or 0.0 for row in holdings
                    if str(row.get("bucket") or "") == "covered") / 100.0
        if abs(total - covered) > 1e-6:
            return False, "covered_weight 與 covered 持倉權重不一致（{} != {}）".format(
                round(covered, 6), round(total, 6))
    return True, "ok"


__all__ = [
    "COVERAGE_BUCKETS",
    "COVERAGE_BUCKET_EDGES",
    "HOLDING_FIELDS",
    "NQ_REFERENCE_ONLY",
    "SNAPSHOT_CONTRACT_VERSION",
    "SnapshotContractError",
    "WEIGHT_BUCKETS",
    "canonical_json",
    "coverage_bucket",
    "digest_of",
    "holdings_digest",
    "monitor_snapshot_id",
    "record_is_valid",
    "snapshot_from_payload",
    "verify_snapshot",
]
