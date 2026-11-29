# -*- coding: utf-8 -*-
"""Import one QDII holdings revision from CSV or JSON (QDII-D1 A4).

The importer never guesses provenance: an ``observed`` disclosure must carry
both ``--disclosure-source`` and ``--disclosure-evidence``, an over-100% weight
sum is rejected, duplicate asset ids are rejected, and a database older than
schema 12 is refused (run ``scripts/upgrade_database.py`` first).

Run with::

    python scripts/import_qdii_holdings.py --database data/database/fund_analyzer.db \\
        --fund 017436 --csv holdings.csv --quarter 2026Q3 \\
        --holding-date 2026-09-30 --disclosure-date 2026-10-21 \\
        --disclosure-type observed --disclosure-source eastmoney \\
        --disclosure-evidence "page sha256:..." --scope full_portfolio --apply
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sqlite3
import sys
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fa.data.database.holdings_history import (  # noqa: E402
    DISCLOSURE_TYPES,
    PROVIDER_YAHOO,
    SCOPE_UNKNOWN,
    SCOPES,
    TYPE_OBSERVED,
    HoldingRevision,
    canonical_payload,
    content_digest,
    revision_id_for,
)
from fa.data.database.repository import Repository  # noqa: E402
from fa.data.database.guard import (  # noqa: E402
    ProductionDatabaseError,
    require_writable,
)
from fa.models.asset import Asset, AssetType  # noqa: E402

RAW_ROOT = ROOT / "data" / "qdii_raw"
MAX_RAW_BYTES = 2 * 1024 * 1024


class ImportError_(RuntimeError):
    """A user-facing import problem (exit code 2)."""


def _schema_version(path: Path) -> int:
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error as exc:
        raise ImportError_(f"無法開啟資料庫：{path}（{exc}）") from exc
    try:
        row = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()
    except sqlite3.Error as exc:
        raise ImportError_(f"資料庫 schema_version 讀取失敗：{exc}") from exc
    finally:
        conn.close()
    return int(row[0]) if row and row[0] is not None else 0


def _date(text: str | None, field: str) -> date | None:
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise ImportError_(f"{field} 不是 YYYY-MM-DD：{text}") from exc


def _read_csv(path: Path) -> list[dict]:
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            return list(csv.DictReader(handle))
    except OSError as exc:
        raise ImportError_(f"讀不到 CSV：{path}（{exc}）") from exc


def _read_json(path: Path) -> list[dict]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ImportError_(f"讀不到 JSON：{path}（{exc}）") from exc
    if isinstance(payload, dict):
        payload = payload.get("assets")
    if not isinstance(payload, list):
        raise ImportError_("JSON 必須是資產陣列或 {\"assets\": [...]}")
    return [item for item in payload if isinstance(item, dict)]


def _build_assets(rows: list[dict], *, scope: str) -> list[Asset]:
    assets: list[Asset] = []
    seen: set[str] = set()
    for row in rows:
        ticker = str(row.get("ticker") or "").strip().upper()
        name = str(row.get("name") or "").strip()
        weight_text = str(row.get("weight") or "").strip()
        if not ticker or not weight_text:
            raise ImportError_("每一列都需要 ticker 與 weight")
        if ticker in seen:
            raise ImportError_(f"asset_id 重複：{ticker}")
        seen.add(ticker)
        try:
            weight = float(weight_text)
        except ValueError as exc:
            raise ImportError_(f"{ticker} 的 weight 不是數字：{weight_text}") from exc
        asset_type_text = str(row.get("asset_type") or "unknown").strip().lower()
        try:
            asset_type = AssetType.parse(asset_type_text)
        except ValueError as exc:
            raise ImportError_(f"{ticker} 的 asset_type 不合法：{asset_type_text}") from exc
        assets.append(Asset(
            asset_id=ticker, name=name, asset_type=asset_type,
            ticker=ticker, market=str(row.get("market") or "").strip().upper(),
            currency=str(row.get("currency") or "").strip().upper(),
            weight=weight, identifier=str(row.get("identifier") or "").strip(),
            asset_type_source="import",
            asset_type_confidence=1.0,
        ))
    total = sum(asset.weight for asset in assets)
    if total > 1.0 + 1e-9:
        raise ImportError_(f"權重總和 {total:.4f} 超過 100%")
    return assets


def _write_raw(fund: str, quarter: str, fetched: datetime,
               payload: bytes) -> tuple[str, str]:
    """Write the payload file; return ``(sha256, repo-relative POSIX path)``."""
    digest = hashlib.sha256(payload).hexdigest()
    if len(payload) > MAX_RAW_BYTES:
        raise ImportError_(f"原始 payload 超過 2 MB（{len(payload)} bytes）")
    target_dir = RAW_ROOT / fund
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{quarter}_{fetched:%Y%m%dT%H%M%SZ}.json"
    target.write_bytes(payload)
    return digest, target.relative_to(ROOT).as_posix()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="匯入一筆 QDII 持倉 revision")
    parser.add_argument("--database", required=True)
    parser.add_argument("--fund", required=True)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--csv")
    group.add_argument("--json")
    parser.add_argument("--quarter", required=True)
    parser.add_argument("--holding-date", required=True)
    parser.add_argument("--disclosure-date", required=True)
    parser.add_argument("--disclosure-type", required=True, choices=DISCLOSURE_TYPES)
    parser.add_argument("--disclosure-source", default="")
    parser.add_argument("--disclosure-evidence", default="")
    parser.add_argument("--source", default="")
    parser.add_argument("--source-url", default="")
    parser.add_argument("--scope", default=SCOPE_UNKNOWN, choices=SCOPES)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--allow-production", action="store_true",
                        help="允許寫入正式資料庫（預設拒絕）")
    args = parser.parse_args(argv)

    if not args.dry_run and not args.apply:
        print("錯誤：請指定 --apply 或 --dry-run", file=sys.stderr)
        return 2
    try:
        require_writable(args.database, allow_production=args.allow_production,
                         tool="import_qdii_holdings")
        database = Path(args.database)
        if not database.exists():
            raise ImportError_(f"找不到資料庫：{database}")
        version = _schema_version(database)
        if version < 12:
            raise ImportError_(
                f"資料庫 schema v{version}，請先執行 "
                f"python scripts/upgrade_database.py --database \"{database}\" --yes")
        rows = _read_csv(Path(args.csv)) if args.csv else _read_json(Path(args.json))
        assets = _build_assets(rows, scope=args.scope)
        if args.disclosure_type == TYPE_OBSERVED and not (
                args.disclosure_source.strip() and args.disclosure_evidence.strip()):
            raise ImportError_("observed 披露必須提供 --disclosure-source 與 --disclosure-evidence")
        fund = str(args.fund).strip()
        quarter = str(args.quarter).strip()
        holding_date = _date(args.holding_date, "holding-date")
        disclosure_date = _date(args.disclosure_date, "disclosure-date")
        fetched = datetime.now(timezone.utc)
        payload = canonical_payload(
            fund_code=fund, quarter=quarter, holding_date=holding_date,
            disclosure_date=disclosure_date,
            disclosure_date_type=args.disclosure_type, source=args.source,
            assets=assets, holdings_scope=args.scope,
            disclosure_evidence=args.disclosure_evidence,
            source_url=args.source_url)
        raw_bytes = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                               separators=(",", ":")).encode("utf-8")
        digest = content_digest(
            fund_code=fund, quarter=quarter, holding_date=holding_date,
            disclosure_date=disclosure_date,
            disclosure_date_type=args.disclosure_type,
            source=args.source, assets=assets, holdings_scope=args.scope,
            disclosure_evidence=args.disclosure_evidence,
            source_url=args.source_url)
        revision_id = revision_id_for(fund, quarter, digest, fetched)
        raw_hash = hashlib.sha256(raw_bytes).hexdigest()
        if args.dry_run:
            print(f"DRY-RUN: assets={len(assets)} weight_sum="
                  f"{sum(asset.weight for asset in assets):.4f} "
                  f"revision_id={revision_id} quarter={quarter} scope={args.scope}")
            return 0
        raw_hash, raw_path = _write_raw(fund, quarter, fetched, raw_bytes)
        revision = HoldingRevision(
            fund_code=fund, quarter=quarter, revision_id=revision_id,
            revision_no=0, holding_date=holding_date,
            disclosure_date=disclosure_date,
            disclosure_date_type=args.disclosure_type,
            disclosure_source=args.disclosure_source,
            disclosure_evidence=args.disclosure_evidence,
            source=args.source, source_url=args.source_url,
            fetched_at=fetched, raw_payload_hash=raw_hash,
            raw_payload_path=raw_path, holdings_scope=args.scope,
            total_reported_weight=sum(asset.weight for asset in assets),
            assets=assets, created_at=fetched,
        )
        repository = Repository(database, allow_production=args.allow_production)
        try:
            revision_id = repository.save_snapshot_revision(revision)
            # QD1-F4: every imported asset gets a yahoo mapping with its
            # source/version so readers never have to guess the provider
            # symbol (D8: mappings carry source + version).
            for asset in assets:
                repository.save_symbol_mapping(
                    asset.asset_id, PROVIDER_YAHOO,
                    provider_symbol=asset.ticker or asset.identifier,
                    source="import", version="1", status="mapped")
            stored = [item for item in repository.load_snapshot_revisions(fund, quarter)
                      if item.revision_id == revision_id]
        finally:
            repository.close()
        revision_no = stored[0].revision_no if stored else revision.revision_no
        print(f"IMPORT: OK revision_id={revision_id} revision_no={revision_no} "
              f"quarter={quarter} scope={args.scope}")
        return 0
    except ImportError_ as exc:
        print(f"錯誤：{exc}", file=sys.stderr)
        return 2
    except ProductionDatabaseError as exc:
        print(f"錯誤：{exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 - one clear line, exit 2
        print(f"錯誤：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
