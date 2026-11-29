# -*- coding: utf-8 -*-
"""P2 / A2 — GBP & CHF production backfill with a verified backup.

Commands (all output is meant to be read from stdout alone)::

    python scripts/p2_a2_backfill.py backup      --db data/database/fund_analyzer.db --out data/database/backups
    python scripts/p2_a2_backfill.py verify-copy --copy <backup.db> --window 2023-11-27:2026-11-26 --currencies GBP,CHF
    python scripts/p2_a2_backfill.py apply       --db ... --backup <backup.db> --window ... --currencies GBP,CHF --i-have-authorisation
    python scripts/p2_a2_backfill.py restore     --db ... --backup <backup.db>
    python scripts/p2_a2_backfill.py verify      --db ... --window ... --currencies GBP,CHF

Only ``fa.application.data_management`` writes data; every read uses ``mode=ro``.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sqlite3
import sys
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fa.application import data_management as service  # noqa: E402
from fa.data.database.guard import (  # noqa: E402
    ProductionDatabaseError,
    require_writable,
)

EXPECTED_SOURCE_SHA = "e713fb44ffad9d05b39a5401e97ba371c2f51d33ab5622c993c18283b4e94013"
COUNT_TABLES = (
    "market_prices",
    "fx_rates",
    "strategy_backtest_runs",
    "strategy_versions",
    "research_experiments",
    "validation_studies",
    "data_update_runs",
)
EXPECTED_COUNTS = {
    "market_prices": 6612,
    "fx_rates": 815,
    "strategy_backtest_runs": 20,
    "strategy_versions": 0,
    "research_experiments": 0,
    "validation_studies": 0,
    "data_update_runs": 0,
    "schema_version": 11,
    "tables": 30,
}
DEFAULT_WINDOW = "2023-11-27:2026-11-26"
DEFAULT_CURRENCIES = "GBP,CHF"


# ---------------------------------------------------------------- primitives
def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _ro(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)


def table_counts(path: Path) -> dict[str, int]:
    counts: dict[str, int] = {}
    connection = _ro(path)
    try:
        for table in COUNT_TABLES:
            counts[table] = connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        counts["schema_version"] = connection.execute(
            "SELECT MAX(version) FROM schema_version"
        ).fetchone()[0]
        counts["tables"] = connection.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table'"
        ).fetchone()[0]
    finally:
        connection.close()
    return counts


def integrity(path: Path) -> tuple[str, list[tuple]]:
    connection = _ro(path)
    try:
        check = connection.execute("PRAGMA integrity_check").fetchone()[0]
        foreign = connection.execute("PRAGMA foreign_key_check").fetchall()
    finally:
        connection.close()
    return check, foreign


def dup_null(path: Path) -> tuple[int, int]:
    connection = _ro(path)
    try:
        dup = connection.execute(
            "SELECT COUNT(*) FROM ("
            "SELECT rate_date, currency, COUNT(*) AS n FROM fx_rates "
            "GROUP BY 1, 2 HAVING n > 1)"
        ).fetchone()[0]
        nulls = connection.execute(
            "SELECT COUNT(*) FROM fx_rates WHERE rate IS NULL OR rate <= 0"
        ).fetchone()[0]
    finally:
        connection.close()
    return dup, nulls


def _last_run(path: Path) -> tuple[dict, list, str]:
    connection = _ro(path)
    try:
        row = connection.execute(
            "SELECT skipped_json, errors_json, status FROM data_update_runs "
            "ORDER BY requested_at DESC, rowid DESC LIMIT 1"
        ).fetchone()
    finally:
        connection.close()
    if row is None:
        return {}, [], "missing"
    return json.loads(row[0] or "{}"), json.loads(row[1] or "[]"), row[2]


def digest(path: Path, currencies: tuple[str, ...]) -> dict[str, tuple[int, str]]:
    """Per-currency content digest of ``(currency, rate_date, rate)``."""
    result: dict[str, tuple[int, str]] = {}
    connection = _ro(path)
    try:
        for currency in currencies:
            rows = connection.execute(
                "SELECT rate_date, rate FROM fx_rates WHERE currency = ? "
                "ORDER BY rate_date",
                (currency,),
            ).fetchall()
            digest_obj = hashlib.sha256()
            for rate_date, rate in rows:
                digest_obj.update(f"{currency}|{rate_date}|{rate!r}\n".encode("utf-8"))
            result[currency] = (len(rows), digest_obj.hexdigest())
    finally:
        connection.close()
    return result


def _window(text: str) -> tuple[date, date]:
    start_text, _, end_text = text.partition(":")
    return date.fromisoformat(start_text), date.fromisoformat(end_text)


def _currencies(text: str) -> list[str]:
    return [item.strip().upper() for item in text.split(",") if item.strip()]


def _coverage(path: Path, window: tuple[date, date], currencies: list[str]):
    start, end = window
    report = service.coverage_report(
        repository_path=path,
        start=start,
        end=end,
        as_of=end + timedelta(days=1),
        currencies=currencies,
    )
    return {row.key: row for row in report.fx}


def _print_coverage(rows: dict) -> None:
    for key, row in rows.items():
        coverage = row.coverage if row.coverage is not None else 0.0
        print(
            f"fx {key} rows={row.rows} expected={row.expected_sessions} "
            f"covered={row.covered_sessions} coverage={coverage:.4f} status={row.status}"
        )


def _copy_database(source: Path, target: Path) -> list[Path]:
    copied = []
    for item in (source, Path(str(source) + "-wal"), Path(str(source) + "-shm")):
        if not item.exists():
            continue
        suffix = item.name[len(source.name):]
        destination = Path(str(target) + suffix)
        shutil.copy2(item, destination)
        copied.append(destination)
    return copied


def _verify_baseline(path: Path, label: str) -> dict[str, int]:
    counts = table_counts(path)
    mismatches = [
        f"{key}: {counts[key]} != {expected}"
        for key, expected in EXPECTED_COUNTS.items()
        if counts[key] != expected
    ]
    print(f"{label} counts: " + " ".join(f"{key}={counts[key]}" for key in EXPECTED_COUNTS))
    if mismatches:
        raise SystemExit(f"{label}: baseline mismatch: {', '.join(mismatches)}")
    return counts


# ------------------------------------------------------------------ commands
def command_backup(args) -> int:
    database = Path(args.db).resolve()
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = out / f"fund_analyzer_{stamp}.db"
    copied = _copy_database(database, backup)
    source_sha = sha256_file(database)
    print(f"source {database} sha256={source_sha} bytes={database.stat().st_size}")
    if source_sha != EXPECTED_SOURCE_SHA:
        print(f"FAIL source sha256 {source_sha} != expected {EXPECTED_SOURCE_SHA}")
        return 1
    files = [
        {
            "path": item.name,
            "bytes": item.stat().st_size,
            "sha256": sha256_file(item),
        }
        for item in copied
    ]
    for item in copied:
        print(f"backup {item} sha256={sha256_file(item)} bytes={item.stat().st_size}")
    check, foreign = integrity(backup)
    print(f"copy integrity_check={check} foreign_key_check={len(foreign)} rows")
    counts = _verify_baseline(backup, "copy")
    manifest = {
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "source_path": str(database),
        "source_sha256_before": source_sha,
        "files": files,
        "row_counts_before": counts,
        "copy_integrity_check": check,
        "copy_foreign_key_check": len(foreign),
    }
    manifest_path = out / "backup_manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"manifest {manifest_path}")
    if check != "ok" or foreign:
        print("FAIL copy integrity")
        return 1
    return 0


def _copy_is_clean(
    path: Path, baseline: dict[str, int], result, window, currencies, usd_before
) -> list[str]:
    problems: list[str] = []
    if result is not None:
        if not result.ok:
            problems.append(f"result.ok=False errors={list(result.errors)}")
        if result.status != "completed":
            problems.append(f"status={result.status!r} != 'completed'")
        if result.errors:
            problems.append(f"errors={list(result.errors)}")
        skipped, errors, status = _last_run(path)
        if status != "completed":
            problems.append(f"log status={status!r}")
        if skipped:
            problems.append(f"skipped={skipped}")
        if errors:
            problems.append(f"logged errors={errors}")
        if result.updated or result.revisions:
            print(f"WARN updated={result.updated} revisions={result.revisions} (expected 0)")
    counts = table_counts(path)
    for table in ("market_prices", "strategy_backtest_runs", "strategy_versions",
                  "research_experiments", "validation_studies"):
        if counts[table] != baseline[table]:
            problems.append(f"{table} {counts[table]} != {baseline[table]}")
    expected_fx = baseline["fx_rates"] + (result.inserted if result is not None else 0)
    if counts["fx_rates"] != expected_fx:
        problems.append(f"fx_rates {counts['fx_rates']} != {expected_fx}")
    expected_runs = baseline["data_update_runs"] + (1 if result is not None else 0)
    if counts["data_update_runs"] != expected_runs:
        problems.append(f"data_update_runs {counts['data_update_runs']} != {expected_runs}")
    if counts["schema_version"] != 11:
        problems.append(f"schema_version {counts['schema_version']} != 11")
    if counts["tables"] != baseline["tables"]:
        problems.append(f"tables {counts['tables']} != {baseline['tables']}")
    rows = _coverage(path, window, currencies)
    _print_coverage(rows)
    for key in currencies:
        row = rows.get(key)
        if row is None:
            problems.append(f"{key}: no coverage row")
            continue
        if row.expected_sessions != 753:
            problems.append(f"{key}: expected {row.expected_sessions} != 753")
        coverage = row.coverage if row.coverage is not None else 0.0
        if coverage < 0.95:
            problems.append(f"{key}: coverage {coverage:.4f} < 0.95")
        if row.status not in ("good", "warning"):
            problems.append(f"{key}: status {row.status!r}")
        if row.covered_sessions < row.expected_sessions:
            print(
                f"NOTE {key}: covered {row.covered_sessions}/{row.expected_sessions} "
                f"(missing {row.missing_dates}) — pre-existing hole; coverage still >= 0.95"
            )
        if row.rows < 700:
            problems.append(f"{key}: rows {row.rows} < 700")
    usd_after = digest(path, ("USD",))
    if usd_after != usd_before:
        problems.append(f"USD digest changed: {usd_after} != {usd_before}")
    cny = digest(path, ("CNY",))
    if cny["CNY"][0] != 0:
        problems.append(f"CNY rows appeared: {cny['CNY'][0]}")
    dup, nulls = dup_null(path)
    if dup or nulls:
        problems.append(f"dup={dup} null={nulls}")
    check, foreign = integrity(path)
    if check != "ok" or foreign:
        problems.append(f"integrity={check} foreign={len(foreign)}")
    return problems


def command_verify_copy(args) -> int:
    backup = Path(args.copy).resolve()
    window = _window(args.window)
    currencies = _currencies(args.currencies)
    baseline = _verify_baseline(backup, "backup")
    usd_before = digest(backup, ("USD",))
    print(f"USD before: rows={usd_before['USD'][0]} digest={usd_before['USD'][1]}")
    failures: list[str] = []
    for attempt in range(1, max(1, args.retries) + 1):
        workdir = Path(tempfile.mkdtemp(prefix="p2_a2_"))
        work = workdir / "fund_analyzer.db"
        _copy_database(backup, work)
        print(f"--- attempt {attempt}: working copy {work}")
        start, end = window
        plan = service.plan_update(
            service.UpdateRequest(
                currencies=currencies, start=start, end=end, mode="missing"
            ),
            repository_path=work,
        )
        result = None
        if plan.is_empty:
            print("plan is empty (copy already complete)")
        else:
            print(f"plan segments={[(s.scope, s.keys, str(s.start), str(s.end)) for s in plan.segments]}")
            result = service.run_update(
                plan, repository_path=work, now=datetime.now(timezone.utc)
            )
            skipped, errors, status = _last_run(work)
            print(
                f"run ok={result.ok} status={result.status} inserted={result.inserted} "
                f"updated={result.updated} revisions={result.revisions} "
                f"log_status={status} errors={errors} skipped={skipped}"
            )
        problems = _copy_is_clean(work, baseline, result, window, currencies, usd_before)
        if problems:
            failures = problems
            print(f"attempt {attempt} FAILED: " + "; ".join(problems))
            continue
        print("restore rehearsal on the copy:")
        _restore_files(backup, work)
        restored_sha = sha256_file(work)
        restored_counts = table_counts(work)
        if restored_sha != EXPECTED_SOURCE_SHA or restored_counts != baseline:
            print(f"RESTORE-REHEARSAL: FAILED sha={restored_sha} counts={restored_counts}")
            return 1
        print(f"RESTORE-REHEARSAL: OK sha256={restored_sha}")
        print("COPY: OK")
        return 0
    print("COPY: FAILED " + "; ".join(failures))
    return 1


def _restore_files(backup: Path, database: Path) -> None:
    shutil.copy2(backup, database)
    for suffix in ("-wal", "-shm"):
        item = Path(str(database) + suffix)
        if item.exists():
            item.unlink()
    wal = Path(str(backup) + "-wal")
    if wal.exists() and wal.stat().st_size:
        shutil.copy2(wal, Path(str(database) + "-wal"))





def _load_manifest(backup: Path) -> dict:
    manifest_path = backup.parent / "backup_manifest.json"
    if not manifest_path.exists():
        raise SystemExit(f"manifest missing: {manifest_path}")
    return json.loads(manifest_path.read_text(encoding="utf-8"))


def command_apply(args) -> int:
    try:
        require_writable(args.db, allow_production=getattr(args, "allow_production", False),
                         tool="p2_a2_backfill apply")
    except ProductionDatabaseError as exc:
        print(f"refused: {exc}")
        return 2
    if not args.i_have_authorisation:
        print("refused: production write requires --i-have-authorisation")
        return 2
    database = Path(args.db).resolve()
    backup = Path(args.backup).resolve()
    manifest = _load_manifest(backup)
    window = _window(args.window)
    currencies = _currencies(args.currencies)
    before_sha = sha256_file(database)
    print(f"production before: sha256={before_sha}")
    if before_sha != EXPECTED_SOURCE_SHA or manifest["source_sha256_before"] != EXPECTED_SOURCE_SHA:
        print(f"refused: production sha {before_sha} / manifest "
              f"{manifest['source_sha256_before']} != {EXPECTED_SOURCE_SHA}")
        return 2
    baseline = _verify_baseline(database, "production")
    usd_before = digest(backup, ("USD",))
    start, end = window
    plan = service.plan_update(
        service.UpdateRequest(currencies=currencies, start=start, end=end, mode="missing"),
        repository_path=database,
    )
    if plan.is_empty:
        print("PRODUCTION: FAILED plan is empty (nothing to backfill)")
        return 1
    result = service.run_update(plan, repository_path=database, now=datetime.now(timezone.utc))
    skipped, logged_errors, log_status = _last_run(database)
    print(
        f"production run ok={result.ok} status={result.status} "
        f"inserted={result.inserted} updated={result.updated} "
        f"revisions={result.revisions} update_id={result.update_id} "
        f"log_status={log_status} errors={logged_errors} skipped={skipped}"
    )
    problems = _copy_is_clean(database, baseline, result, window, currencies, usd_before)
    after_sha = sha256_file(database)
    print(f"production after: sha256={after_sha}")
    print("counts after: " + " ".join(f"{key}={table_counts(database)[key]}" for key in EXPECTED_COUNTS))
    if problems:
        print("PRODUCTION: FAILED " + "; ".join(problems))
        print("restoring from backup ...")
        _restore_files(backup, database)
        restored = sha256_file(database)
        restored_counts = table_counts(database)
        if restored == EXPECTED_SOURCE_SHA and restored_counts == baseline:
            print(f"PRODUCTION: RESTORED sha256={restored}")
            return 1
        print(f"PRODUCTION: RESTORE FAILED sha256={restored} counts={restored_counts}")
        return 2
    manifest["production_sha256_after"] = after_sha
    manifest["update_id"] = result.update_id
    manifest["applied_at_utc"] = datetime.now(timezone.utc).isoformat()
    manifest["row_counts_after"] = table_counts(database)
    (backup.parent / "backup_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("PRODUCTION: OK")
    return 0


def command_restore(args) -> int:
    try:
        require_writable(args.db, allow_production=getattr(args, "allow_production", False),
                         tool="p2_a2_backfill restore")
    except ProductionDatabaseError as exc:
        print(f"refused: {exc}")
        return 2
    database = Path(args.db).resolve()
    backup = Path(args.backup).resolve()
    manifest = _load_manifest(backup)
    _restore_files(backup, database)
    restored_sha = sha256_file(database)
    counts = table_counts(database)
    print(f"restored sha256={restored_sha}")
    print("counts: " + " ".join(f"{key}={counts[key]}" for key in EXPECTED_COUNTS))
    ok = (restored_sha == manifest["source_sha256_before"]
          and counts == manifest["row_counts_before"])
    print("RESTORE: OK" if ok else "RESTORE: FAILED")
    return 0 if ok else 1


def command_verify(args) -> int:
    """Post-backfill verification (A2-06): checks the *current* production state."""
    database = Path(args.db).resolve()
    window = _window(args.window)
    currencies = _currencies(args.currencies)
    verify_currencies = ["USD"] + [key for key in currencies if key != "USD"]
    problems: list[str] = []
    counts = table_counts(database)
    if counts["schema_version"] != 11:
        problems.append(f"schema_version: {counts['schema_version']} != 11")
    if counts["tables"] != 30:
        problems.append(f"tables: {counts['tables']} != 30")
    for key, expected in (
        ("market_prices", 6612),
        ("strategy_backtest_runs", 20),
        ("strategy_versions", 0),
        ("research_experiments", 0),
        ("validation_studies", 0),
    ):
        if counts[key] != expected:
            problems.append(f"{key}: {counts[key]} != {expected}")
    if counts["fx_rates"] < 815:
        problems.append(f"fx_rates: {counts['fx_rates']} < 815")
    if counts["data_update_runs"] > 1:
        problems.append(f"data_update_runs: {counts['data_update_runs']} > 1")
    rows = _coverage(database, window, verify_currencies)
    _print_coverage(rows)
    for key in verify_currencies:
        row = rows.get(key)
        if row is None:
            problems.append(f"{key}: no coverage row")
            continue
        coverage = row.coverage if row.coverage is not None else 0.0
        if coverage < 0.95:
            problems.append(f"{key}: coverage {coverage:.4f} < 0.95")
        if row.status not in ("good", "warning"):
            problems.append(f"{key}: status {row.status!r}")
    dup, nulls = dup_null(database)
    print(f"dup_rows={dup} null_rates={nulls}")
    if dup or nulls:
        problems.append(f"dup_rows={dup} null_rates={nulls}")
    usd = digest(database, ("USD",))
    print(f"USD rows={usd['USD'][0]} digest={usd['USD'][1]}")
    print("counts: " + " ".join(f"{key}={counts[key]}" for key in EXPECTED_COUNTS))
    check, foreign = integrity(database)
    print(f"integrity_check={check} foreign_key_check={len(foreign)}")
    print(f"SHA256={sha256_file(database)}")
    if check != "ok" or foreign:
        problems.append(f"integrity_check={check} foreign_key_check={len(foreign)}")
    if problems:
        print("VERIFY: FAILED: " + "; ".join(problems))
        return 1
    print("VERIFY: OK")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    backup = sub.add_parser("backup")
    backup.add_argument("--db", default="data/database/fund_analyzer.db")
    backup.add_argument("--out", default="data/database/backups")
    backup.set_defaults(func=command_backup)

    verify_copy = sub.add_parser("verify-copy")
    verify_copy.add_argument("--copy", required=True)
    verify_copy.add_argument("--window", default=DEFAULT_WINDOW)
    verify_copy.add_argument("--currencies", default=DEFAULT_CURRENCIES)
    verify_copy.add_argument("--retries", type=int, default=3)
    verify_copy.set_defaults(func=command_verify_copy)

    apply = sub.add_parser("apply")
    apply.add_argument("--db", default="data/database/fund_analyzer.db")
    apply.add_argument("--backup", required=True)
    apply.add_argument("--window", default=DEFAULT_WINDOW)
    apply.add_argument("--currencies", default=DEFAULT_CURRENCIES)
    apply.add_argument("--i-have-authorisation", action="store_true")
    apply.add_argument("--allow-production", action="store_true",
                       help="允許寫入正式資料庫（預設拒絕）")
    apply.set_defaults(func=command_apply)

    restore = sub.add_parser("restore")
    restore.add_argument("--db", default="data/database/fund_analyzer.db")
    restore.add_argument("--backup", required=True)
    restore.add_argument("--allow-production", action="store_true",
                         help="允許寫入正式資料庫（預設拒絕）")
    restore.set_defaults(func=command_restore)

    verify = sub.add_parser("verify")
    verify.add_argument("--db", default="data/database/fund_analyzer.db")
    verify.add_argument("--window", default=DEFAULT_WINDOW)
    verify.add_argument("--currencies", default=DEFAULT_CURRENCIES)
    verify.set_defaults(func=command_verify)

    args = parser.parse_args()
    try:
        return int(args.func(args) or 0)
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        print(f"ERROR: {type(exc).__name__}: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
