"""Read-only freshness report model for the CLI and the GUI (phase H6).

The module never writes to the database: every connection is opened with
``mode=ro`` and ``PRAGMA query_only=1``.  It reuses the pure decision layer
(:mod:`fa.data.freshness`) and the refresh history store
(:mod:`fa.data.refresh_store`) so the CLI, the GUI tab and the JSON export all
show the same picture.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

from fa.config import PROJECT_ROOT
from fa.data import freshness, refresh_store

DEFAULT_DATABASE = PROJECT_ROOT / "data" / "database" / "fund_analyzer.db"

STATE_TEXT = {
    "fresh": "新鮮",
    "delayed": "延遲",
    "stale": "過期",
    "missing": "缺資料",
    "unavailable": "不可用",
    "blocked": "受阻",
    "not_expected": "非預期（今日無此資料）",
}

STATE_ORDER = {
    "missing": 0,
    "blocked": 1,
    "unavailable": 2,
    "stale": 3,
    "delayed": 4,
    "not_expected": 5,
    "fresh": 6,
}

FRESHNESS_COLUMNS = (
    "asset_id",
    "data_type",
    "market",
    "state",
    "reason_code",
    "expected_available_at",
    "latest_market_timestamp",
    "latest_fetched_at",
    "provider",
)

_FX_ANCHOR_MARKET = "US"


@dataclass(frozen=True)
class FreshnessRow:
    """One asset/market row of the freshness read model."""

    asset_id: str
    data_type: str
    market: str
    state: str
    reason_code: str = ""
    expected_available_at: str | None = None
    latest_market_timestamp: str | None = None
    latest_fetched_at: str | None = None
    provider: str = ""
    staleness_trading_days: int | None = None

    @property
    def state_label(self) -> str:
        return STATE_TEXT.get(self.state, self.state)

    def to_dict(self) -> dict[str, Any]:
        return {
            "asset_id": self.asset_id,
            "data_type": self.data_type,
            "market": self.market,
            "state": self.state,
            "state_label": self.state_label,
            "reason_code": self.reason_code,
            "expected_available_at": self.expected_available_at,
            "latest_market_timestamp": self.latest_market_timestamp,
            "latest_fetched_at": self.latest_fetched_at,
            "provider": self.provider,
            "staleness_trading_days": self.staleness_trading_days,
        }


# ---------------------------------------------------------------------------
# connection / helpers
# ---------------------------------------------------------------------------


def open_read_only(database: str | Path | None = None) -> sqlite3.Connection:
    """Open ``database`` read-only (``mode=ro`` + ``query_only``)."""

    path = Path(database) if database is not None else DEFAULT_DATABASE
    if not path.exists():
        raise FileNotFoundError(f"資料庫不存在：{path}")
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = 1")
    # Touch the schema so a corrupt file fails here instead of much later.
    conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
    return conn


def _schema_version(conn: sqlite3.Connection) -> int:
    try:
        row = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()
    except sqlite3.Error:
        return 0
    if row is None or row[0] is None:
        return 0
    try:
        return int(row[0])
    except (TypeError, ValueError):
        return 0


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    try:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
        ).fetchone()
    except sqlite3.Error:
        return False
    return row is not None


def _parse_ts(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        text = str(value).strip()
        if not text:
            return None
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _require_aware(now: datetime) -> None:
    if now.tzinfo is None:
        raise ValueError("now 必須是帶時區的 datetime")


# ---------------------------------------------------------------------------
# tracked assets
# ---------------------------------------------------------------------------


def tracked_assets(
    conn: sqlite3.Connection, *, fund_code: str = ""
) -> tuple[tuple[str, str, str], ...]:
    """Return ``(asset_id, data_type, market)`` triples tracked in the DB."""

    items: set[tuple[str, str, str]] = set()
    price_sql = (
        "SELECT DISTINCT ticker, market FROM market_prices "
        "WHERE ticker IS NOT NULL AND ticker != ''"
    )
    try:
        if fund_code:
            rows = conn.execute(
                "SELECT DISTINCT a.ticker, p.market FROM holdings h "
                "JOIN holdings_snapshots s ON s.snapshot_id = h.snapshot_id "
                "JOIN assets a ON a.asset_id = h.asset_id "
                "LEFT JOIN market_prices p ON p.ticker = a.ticker "
                "WHERE s.fund_code = ? AND a.ticker IS NOT NULL AND a.ticker != ''",
                (fund_code,),
            ).fetchall()
        else:
            rows = conn.execute(price_sql).fetchall()
    except sqlite3.Error:
        rows = []
    for row in rows:
        ticker = str(row[0] or "").strip()
        if not ticker:
            continue
        items.add((ticker, "daily_price", str(row[1] or "").strip()))

    try:
        fx_rows = conn.execute(
            "SELECT DISTINCT currency FROM fx_rates WHERE currency IS NOT NULL AND currency != ''"
        ).fetchall()
    except sqlite3.Error:
        fx_rows = []
    for row in fx_rows:
        currency = str(row[0] or "").strip()
        if currency:
            items.add((currency, "fx_rate", _FX_ANCHOR_MARKET))

    return tuple(sorted(items))


# ---------------------------------------------------------------------------
# per-asset evidence
# ---------------------------------------------------------------------------


def _latest_evidence(
    conn: sqlite3.Connection, asset_id: str, data_type: str, market: str
) -> tuple[datetime | None, datetime | None, datetime | None]:
    if data_type == "daily_price":
        sql = (
            "SELECT market_timestamp, available_at, fetched_at, price_timestamp, retrieved_at "
            "FROM market_prices WHERE ticker = ?"
        )
        params: list[Any] = [asset_id]
        if market:
            sql += " AND (market = ? OR market IS NULL OR market = '')"
            params.append(market)
        sql += " ORDER BY price_date DESC, price_timestamp DESC LIMIT 1"
    elif data_type == "fx_rate":
        sql = (
            "SELECT market_timestamp, available_at, fetched_at, rate_date, retrieved_at "
            "FROM fx_rates WHERE currency = ? "
            "ORDER BY rate_date DESC, market_timestamp DESC LIMIT 1"
        )
        params = [asset_id]
    else:
        return None, None, None
    try:
        row = conn.execute(sql, params).fetchone()
    except sqlite3.Error:
        return None, None, None
    if row is None:
        return None, None, None
    market_ts = _parse_ts(row[0]) or _parse_ts(row[3])
    available_at = _parse_ts(row[1])
    fetched_at = _parse_ts(row[2]) or _parse_ts(row[4])
    return market_ts, available_at, fetched_at


def _one_row(
    asset_id: str,
    data_type: str,
    market: str,
    *,
    now: datetime,
    latest_market_timestamp: datetime | None,
    latest_available_at: datetime | None,
    latest_fetched_at: datetime | None,
    provider: str = "",
) -> FreshnessRow:
    assessment = freshness.assess(
        asset_id,
        data_type,
        market,
        now=now,
        latest_market_timestamp=latest_market_timestamp,
        latest_available_at=latest_available_at,
        latest_fetched_at=latest_fetched_at,
    )
    state = assessment.state.value
    reason = "" if state == "fresh" else assessment.reason_code
    return FreshnessRow(
        asset_id=asset_id,
        data_type=data_type,
        market=market,
        state=state,
        reason_code=reason,
        expected_available_at=_iso(assessment.expected_available_at),
        latest_market_timestamp=_iso(assessment.latest_market_timestamp),
        latest_fetched_at=_iso(assessment.latest_fetched_at),
        provider=provider,
        staleness_trading_days=assessment.staleness_trading_days,
    )


def asset_freshness_rows(
    conn: sqlite3.Connection,
    *,
    now: datetime,
    fund_code: str = "",
    assets: Iterable[Sequence[str]] | None = None,
    provider: str = "",
) -> tuple[FreshnessRow, ...]:
    """Assess each tracked asset (or the explicitly given ``assets``)."""

    _require_aware(now)
    triples = (
        tuple(tuple(item) for item in assets)
        if assets is not None
        else tracked_assets(conn, fund_code=fund_code)
    )
    rows: list[FreshnessRow] = []
    for triple in triples:
        if len(triple) < 3:
            raise ValueError(f"assets 每列必須是 (asset_id, data_type, market)：{triple!r}")
        asset_id, data_type, market = (str(value) for value in triple[:3])
        if data_type not in freshness.DATA_TYPES:
            raise ValueError(f"未知的資料類型：{data_type}")
        latest_ts, available_at, fetched_at = _latest_evidence(
            conn, asset_id, data_type, market
        )
        rows.append(
            _one_row(
                asset_id,
                data_type,
                market,
                now=now,
                latest_market_timestamp=latest_ts,
                latest_available_at=available_at,
                latest_fetched_at=fetched_at,
                provider=provider,
            )
        )
    rows.sort(key=lambda row: (STATE_ORDER.get(row.state, 99), row.market, row.asset_id))
    return tuple(rows)


def market_freshness_rows(
    conn: sqlite3.Connection, *, now: datetime, markets: Iterable[str] | None = None
) -> tuple[FreshnessRow, ...]:
    """One aggregate row per market (latest price timestamp of that market)."""

    _require_aware(now)
    selected = tuple(markets) if markets is not None else freshness.MARKETS
    rows: list[FreshnessRow] = []
    for market in selected:
        latest_ts = available_at = fetched_at = None
        try:
            row = conn.execute(
                "SELECT market_timestamp, available_at, fetched_at, price_timestamp "
                "FROM market_prices WHERE market = ? "
                "ORDER BY price_date DESC, price_timestamp DESC LIMIT 1",
                (market,),
            ).fetchone()
        except sqlite3.Error:
            row = None
        if row is not None:
            latest_ts = _parse_ts(row[0]) or _parse_ts(row[3])
            available_at = _parse_ts(row[1])
            fetched_at = _parse_ts(row[2])
        rows.append(
            _one_row(
                market,
                "daily_price",
                market,
                now=now,
                latest_market_timestamp=latest_ts,
                latest_available_at=available_at,
                latest_fetched_at=fetched_at,
            )
        )
    return tuple(rows)


# ---------------------------------------------------------------------------
# history / provider health
# ---------------------------------------------------------------------------


def refresh_history_rows(
    conn: sqlite3.Connection, *, limit: int = 20
) -> tuple[dict[str, Any], ...]:
    """Recent refresh runs with their items (empty on schema < 13)."""

    if _schema_version(conn) < 13 or not _has_table(conn, "refresh_items"):
        return ()
    try:
        records = refresh_store.load_refresh_history(conn, limit=limit)
    except sqlite3.Error:
        return ()
    rows: list[dict[str, Any]] = []
    for record in records:
        items = []
        for item in record.items:
            if hasattr(item, "to_dict"):
                items.append(item.to_dict())
            else:
                items.append(dict(item))
        rows.append(
            {
                "run_id": record.update_id,
                "update_id": record.update_id,
                "fund_code": record.fund_code,
                "trigger_source": record.trigger_source,
                "policy_version": record.policy_version,
                "requested_at": record.requested_at,
                "status": record.status,
                "items": items,
                "total_items": record.total_items,
            }
        )
    return tuple(rows)


def provider_health_rows(
    conn: sqlite3.Connection,
    *,
    providers: Iterable[str] | None = None,
    kinds: Iterable[str] = ("price", "fx"),
) -> tuple[dict[str, Any], ...]:
    """Provider health rows (empty when the table does not exist)."""

    if not _has_table(conn, "provider_health"):
        return ()
    sql = (
        "SELECT provider, kind, health_state, consecutive_failures, last_success_at, "
        "last_failure_at, last_error_code, detail, updated_at FROM provider_health"
    )
    clauses: list[str] = []
    params: list[Any] = []
    provider_list = tuple(providers) if providers is not None else ()
    kind_list = tuple(kinds) if kinds is not None else ()
    if provider_list:
        clauses.append("provider IN (%s)" % ",".join("?" for _ in provider_list))
        params.extend(provider_list)
    if kind_list:
        clauses.append("kind IN (%s)" % ",".join("?" for _ in kind_list))
        params.extend(kind_list)
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY provider, kind"
    try:
        rows = conn.execute(sql, params).fetchall()
    except sqlite3.Error:
        return ()
    result: list[dict[str, Any]] = []
    for row in rows:
        result.append(
            {
                "provider": str(row[0] or ""),
                "kind": str(row[1] or ""),
                "health_state": str(row[2] or ""),
                "consecutive_failures": int(row[3] or 0),
                "last_success_at": row[4],
                "last_failure_at": row[5],
                "last_error_code": str(row[6] or ""),
                "detail": str(row[7] or ""),
                "updated_at": row[8],
            }
        )
    return tuple(result)


def _notes(conn: sqlite3.Connection, history: Sequence[Any], providers: Sequence[Any]) -> tuple[str, ...]:
    version = _schema_version(conn)
    notes: list[str] = []
    if version < 13:
        notes.append(
            f"目前資料庫為 schema {version}，尚無刷新歷史與 provider 健康紀錄"
            "（需 schema 13，升級屬獨立批次）"
        )
        return tuple(notes)
    if not history:
        notes.append("尚無刷新歷史（refresh_items 為空）")
    if not providers:
        notes.append("尚無 provider 健康紀錄（provider_health 為空）")
    return tuple(notes)


# ---------------------------------------------------------------------------
# report / rendering
# ---------------------------------------------------------------------------


def build_freshness_report(
    conn: sqlite3.Connection,
    *,
    now: datetime | None = None,
    fund_code: str = "",
    limit: int = 20,
) -> dict[str, Any]:
    """Assemble the read model consumed by the CLI, the GUI and the export."""

    if now is None:
        now = datetime.now(timezone.utc)
    _require_aware(now)
    assets = asset_freshness_rows(conn, now=now, fund_code=fund_code)
    markets = market_freshness_rows(conn, now=now)
    history = refresh_history_rows(conn, limit=limit)
    providers = provider_health_rows(conn)
    return {
        "generated_at": _iso(now),
        "schema_version": _schema_version(conn),
        "fund_code": fund_code,
        "assets": tuple(row.to_dict() for row in assets),
        "markets": tuple(row.to_dict() for row in markets),
        "history": history,
        "providers": providers,
        "notes": _notes(conn, history, providers),
    }


def _fallback_lines(history: Sequence[dict[str, Any]]) -> list[str]:
    lines: list[str] = []
    for run in history:
        reasons: list[str] = []
        for item in run.get("items") or ():
            reason = str(item.get("failure_reason") or "")
            if reason.startswith("fallback:") and reason not in reasons:
                reasons.append(reason)
        if reasons:
            lines.append(
                f"- 本輪 fallback：used={len(reasons)}、reasons={reasons}"
            )
            for reason in reasons:
                lines.append(f"  - ⚠ {reason}")
    return lines


def render_freshness_report(report: dict[str, Any]) -> str:
    """Render the read model as Markdown text."""

    lines: list[str] = ["# 資料新鮮度報告", ""]
    lines.append(f"- 產生時間：{report.get('generated_at') or '-'}")
    lines.append(f"- 資料庫 schema：{report.get('schema_version') or '-'}")
    if report.get("fund_code"):
        lines.append(f"- 基金代碼：{report['fund_code']}")
    lines.append(
        "- 筆數：資產 {a}／市場 {m}／刷新歷史 {h}／provider 健康 {p}".format(
            a=len(report.get("assets") or ()),
            m=len(report.get("markets") or ()),
            h=len(report.get("history") or ()),
            p=len(report.get("providers") or ()),
        )
    )
    notes = report.get("notes") or ()
    if notes:
        lines.append("")
        lines.append("## 備註")
        lines.extend(f"- {note}" for note in notes)

    lines.extend(["", "## 資產新鮮度", ""])
    lines.append("| 代碼 | 類型 | 市場 | 狀態 | 原因 | 應可得 | 最新市場時間 | 抓取時間 |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for row in report.get("assets") or ():
        label = STATE_TEXT.get(str(row.get("state")), str(row.get("state")))
        lines.append(
            "| {asset} | {kind} | {market} | {state} | {reason} | {expected} | {market_ts} | {fetched} |".format(
                asset=row.get("asset_id", ""),
                kind=row.get("data_type", ""),
                market=row.get("market", ""),
                state=label,
                reason=row.get("reason_code", "") or "-",
                expected=row.get("expected_available_at") or "-",
                market_ts=row.get("latest_market_timestamp") or "-",
                fetched=row.get("latest_fetched_at") or "-",
            )
        )

    lines.extend(["", "## 市場狀態", ""])
    for row in report.get("markets") or ():
        label = STATE_TEXT.get(str(row.get("state")), str(row.get("state")))
        lines.append(f"- {row.get('market')}：{label}（{row.get('reason_code') or '-'}）")

    lines.extend(["", "## 刷新歷史", ""])
    history = report.get("history") or ()
    if not history:
        lines.append("- 無刷新歷史")
    for run in history:
        lines.append(
            "- {run}：{status}（{trigger}）{requested}".format(
                run=run.get("run_id", ""),
                status=run.get("status", ""),
                trigger=run.get("trigger_source", "") or "-",
                requested=run.get("requested_at", "") or "-",
            )
        )
        for item in run.get("items") or ():
            lines.append(
                "  - {asset}：{status}／{provider}／{reason}".format(
                    asset=item.get("asset_id", ""),
                    status=item.get("status", ""),
                    provider=item.get("provider", "") or "-",
                    reason=item.get("failure_reason", "") or "-",
                )
            )

    lines.extend(["", "## Provider 健康", ""])
    providers = report.get("providers") or ()
    if not providers:
        lines.append("- 無 provider 健康紀錄")
    for row in providers:
        lines.append(
            "- {provider}／{kind}：{state}（連續失敗 {count} 次，錯誤 {code}）".format(
                provider=row.get("provider", ""),
                kind=row.get("kind", ""),
                state=row.get("health_state", ""),
                count=row.get("consecutive_failures", 0),
                code=row.get("last_error_code", "") or "-",
            )
        )
    fallback = _fallback_lines(history)
    if fallback:
        lines.extend(["", "## Fallback", ""])
        lines.extend(fallback)

    lines.extend(["", "## 讀法", ""])
    for state, label in STATE_TEXT.items():
        lines.append(f"- {state}：{label}")
    lines.append("")
    return "\n".join(lines)


def export_freshness_report(
    report: dict[str, Any], save_dir: str | Path
) -> dict[str, Path]:
    """Write ``freshness_report.md`` and ``freshness_report.json``."""

    target = Path(save_dir)
    target.mkdir(parents=True, exist_ok=True)
    markdown = target / "freshness_report.md"
    payload = target / "freshness_report.json"
    markdown.write_text(render_freshness_report(report), encoding="utf-8")
    payload.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    return {"markdown": markdown, "json": payload}


__all__ = [
    "DEFAULT_DATABASE",
    "FRESHNESS_COLUMNS",
    "STATE_TEXT",
    "FreshnessRow",
    "asset_freshness_rows",
    "build_freshness_report",
    "export_freshness_report",
    "market_freshness_rows",
    "open_read_only",
    "provider_health_rows",
    "refresh_history_rows",
    "render_freshness_report",
    "tracked_assets",
]
