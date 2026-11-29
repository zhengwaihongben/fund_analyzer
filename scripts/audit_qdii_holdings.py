# -*- coding: utf-8 -*-
"""Audit QDII holdings revisions in a database (QDII-D1 A4).

Prints one line per fund/quarter: revision count, newest revision number,
disclosure date type(s), scope, reported weight and the point-in-time status
the latest revision would have today.  ``--strict`` exits 1 when any revision
still relies on an estimated/unknown disclosure date.
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fa.data.database.repository import Repository  # noqa: E402
from fa.data.qdii_pit import resolve_pit_status  # noqa: E402

RAW_HASH_PATTERN = re.compile(r"^[0-9a-f]{64}$")
RAW_HASH_INVALID = "raw_hash_invalid"
RAW_MISSING = "raw_missing"
RAW_ABSENT = "raw_absent"
RAW_ERROR_CODES = frozenset({RAW_HASH_INVALID, RAW_MISSING})


def _provenance_issues(conn: sqlite3.Connection) -> list[dict]:
    """Check raw payload hash/path for every holdings revision (QD2-F1).

    ``raw_hash_invalid``: the stored hash is not 64 lowercase hex chars.
    ``raw_missing``: the stored path does not resolve to a file.
    ``raw_absent``: both fields are empty (legacy backfill) - informational.
    """
    issues: list[dict] = []
    rows = conn.execute(
        "SELECT revision_id, fund_code, quarter, raw_payload_hash, raw_payload_path "
        "FROM holdings_snapshot_revisions ORDER BY fund_code, quarter, revision_no"
    ).fetchall()
    for row in rows:
        hash_value = (row["raw_payload_hash"] or "").strip()
        path_value = (row["raw_payload_path"] or "").strip()
        base = {"revision_id": row["revision_id"],
                "fund_code": row["fund_code"], "quarter": row["quarter"]}
        if not hash_value and not path_value:
            issues.append({**base, "code": RAW_ABSENT, "detail": ""})
            continue
        if hash_value and not RAW_HASH_PATTERN.fullmatch(hash_value):
            issues.append({**base, "code": RAW_HASH_INVALID,
                           "detail": f"raw_payload_hash={hash_value!r}"})
        if path_value:
            candidate = Path(path_value)
            resolved = candidate if candidate.is_absolute() else ROOT / candidate
            if not resolved.is_file():
                issues.append({**base, "code": RAW_MISSING,
                               "detail": f"raw_payload_path={path_value}"})
    return issues


def _rows(database: Path, *, read_only: bool) -> tuple[list[dict], list[dict]]:
    repository = Repository(database, read_only=read_only)
    try:
        conn = repository._conn  # read-only facade: the audit owns no writes
        out: list[dict] = []
        for row in conn.execute(
                "SELECT DISTINCT fund_code, quarter FROM holdings_snapshot_revisions "
                "ORDER BY fund_code, quarter"):
            revisions = repository.load_snapshot_revisions(
                row["fund_code"], row["quarter"])
            if not revisions:
                continue
            latest = revisions[-1]
            types = sorted({item.disclosure_date_type for item in revisions})
            status = resolve_pit_status(
                disclosure_date=latest.disclosure_date,
                disclosure_date_type=latest.disclosure_date_type,
                target_date=date.today(),
                disclosure_source=latest.disclosure_source,
                disclosure_evidence=latest.disclosure_evidence,
            )
            out.append({
                "fund_code": row["fund_code"],
                "quarter": row["quarter"],
                "revisions": len(revisions),
                "latest_revision_no": latest.revision_no,
                "disclosure_date_types": types,
                "holdings_scope": latest.holdings_scope,
                "total_reported_weight": round(latest.total_reported_weight, 6),
                "pit_status": status.value,
            })
        return out, _provenance_issues(conn)
    finally:
        repository.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="稽核 QDII 持倉 revisions")
    parser.add_argument("--database", required=True)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--strict", action="store_true")
    args = parser.parse_args(argv)

    database = Path(args.database)
    if not database.exists():
        print(f"錯誤：找不到資料庫：{database}", file=sys.stderr)
        return 2
    try:
        entries, provenance = _rows(database, read_only=True)
    except Exception as exc:  # noqa: BLE001 - one clear line
        print(f"錯誤：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({"ok": True, "entries": entries,
                          "provenance_issues": provenance},
                         ensure_ascii=False, indent=2))
    else:
        for issue in provenance:
            print(
                f"RAW {issue['code']} {issue['fund_code']} {issue['quarter']} "
                f"revision_id={issue['revision_id']} {issue['detail']}".rstrip())
        for entry in entries:
            print(
                f"{entry['fund_code']} {entry['quarter']} "
                f"revisions={entry['revisions']} "
                f"latest_revision_no={entry['latest_revision_no']} "
                f"disclosure_type={','.join(entry['disclosure_date_types'])} "
                f"scope={entry['holdings_scope']} "
                f"weight={entry['total_reported_weight']:.4f} "
                f"pit_status={entry['pit_status']}")
        if not entries:
            print("AUDIT: 沒有 revision")
    raw_errors = [issue for issue in provenance
                  if issue["code"] in RAW_ERROR_CODES]
    if raw_errors:
        print(f"AUDIT: FAILED（{len(raw_errors)} 個 raw payload 問題）",
              file=sys.stderr)
        return 1
    risky = [entry for entry in entries
             if any(kind in ("estimated", "unknown")
                    for kind in entry["disclosure_date_types"])]
    if args.strict and risky:
        print(f"AUDIT: FAILED（{len(risky)} 個季度仍為推算或未知披露日）",
              file=sys.stderr)
        return 1
    if not args.json:
        print("AUDIT: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
