# -*- coding: utf-8 -*-
"""One auditable entry point for the production schema 11 -> 12 upgrade.

The upgrade itself is the existing ``fa.application.database_admin`` migration;
this script only adds the operational skeleton required by
``specs/SCHEMA12_upgrade_spec.md`` (S12-01 .. S12-07) and
``specs/SCHEMA12_rulings.md``:

1. back up ``fund_analyzer.db`` + ``-wal`` + ``-shm`` with a manifest;
2. rehearse the upgrade twice on ``%TEMP%`` copies and prove the two results are
   identical except for wall-clock columns;
3. only then upgrade the real file, checkpoint the WAL and record the new bytes
   / SHA-256 / counts;
4. verify the three P6 research bundles against a copy of the upgraded file;
5. on any post-backup failure restore from the backup and prove the restored
   bytes equal the backup (``RESTORE: OK`` / ``RESTORE FAILED``).

Modes::

    python scripts/upgrade_production_to_schema12.py --dry-run
    python scripts/upgrade_production_to_schema12.py --verify-only
    python scripts/upgrade_production_to_schema12.py --yes --allow-production
    python scripts/upgrade_production_to_schema12.py --restore-from DIR --yes

Exit codes: ``0`` success, ``1`` failed/stopped, ``2`` refused by an argument or
the production-database guard.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:  # allow ``python scripts/...`` from any cwd
    sys.path.insert(0, str(ROOT))

from fa import __version__  # noqa: E402
from fa.application import research_reports  # noqa: E402
from fa.application.database_admin import (  # noqa: E402
    UpgradeError,
    plan_upgrade,
    upgrade_database,
)
from fa.data.database.guard import (  # noqa: E402
    ProductionDatabaseError,
    require_writable,
)

DEFAULT_DATABASE = ROOT / "data" / "database" / "fund_analyzer.db"
DEFAULT_BACKUP_DIR = ROOT / "data" / "database" / "backups"
SOURCE_SHA256 = "c5f4cb9bc23eef4cd55d363178edb8d456577ba66c5a7c025b575cab32159e22"
TARGET_SCHEMA = 12
THREE_TABLES = ("holdings_snapshot_revisions", "holdings_revision_assets",
                "asset_symbol_mappings")
SIDECARS = ("-wal", "-shm")
BUNDLE_ROOT = ROOT / "output" / "research" / "bundles"
REQUIRED_BUNDLES = (
    "experiment_8fe7dd2bdb854ec8a164b4bb8513b102",
    "validation_4baa3d62590a4dd086447c7803473be7",
    "validation_5d26567812274edab930631dd7981644",
)

#: Columns whose value comes from the wall clock during the backfill; two
#: rehearsals may differ there and nowhere else (ruling "SHA 不可重現").
WALLCLOCK_COLUMNS = frozenset({"created_at", "updated_at", "applied_at"})

#: Expected row counts after the upgrade (spec §4; ``schema_version`` excluded).
GOLDEN_COUNTS = {
    "assets": 10, "backtest_results": 0, "data_update_runs": 1,
    "estimation_inputs": 43, "estimation_results": 43, "estimation_runs": 43,
    "funds": 1, "fx_rates": 2337, "fx_revisions": 6, "holdings": 10,
    "holdings_snapshots": 1, "market_prices": 6612, "official_nav": 1188,
    "price_revisions": 912, "research_experiment_runs": 4,
    "research_experiments": 1, "strategy_backtest_equity": 25567,
    "strategy_backtest_metrics": 69, "strategy_backtest_orders": 9855,
    "strategy_backtest_quality": 55, "strategy_backtest_rebalances": 3484,
    "strategy_backtest_runs": 69, "strategy_backtest_trades": 6595,
    "strategy_definitions": 3, "strategy_versions": 3, "validation_folds": 14,
    "validation_studies": 2, "validation_trials": 28,
    "holdings_snapshot_revisions": 1, "holdings_revision_assets": 10,
    "asset_symbol_mappings": 10,
}

#: Files that legitimately quote the *old* baseline as history.
HISTORICAL_BASELINE_FILES = frozenset({
    "incident_20261129_production_db_write.md",
    "P6_empirical_loop.md",
    "SCHEMA12_upgrade_spec.md",
    "SCHEMA12_rulings.md",
    "review_production_db_incident.md",
})


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _copy_files(source: Path, target: Path) -> None:
    """Copy *source* and its sidecars next to *target*."""
    shutil.copy2(source, target)
    for suffix in SIDECARS:
        side = Path(str(source) + suffix)
        if side.exists():
            shutil.copy2(side, Path(str(target) + suffix))


def _remove_sidecars(path: Path) -> None:
    for suffix in SIDECARS:
        Path(str(path) + suffix).unlink(missing_ok=True)


def _connect_read_only(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)


def _table_names(conn: sqlite3.Connection) -> list[str]:
    return [row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]


def _row_counts(path: Path) -> dict[str, int]:
    conn = _connect_read_only(path)
    try:
        return {name: int(conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0])
                for name in _table_names(conn) if not name.startswith("sqlite_")}
    finally:
        conn.close()


def _sqlite_facts(path: Path) -> dict:
    conn = _connect_read_only(path)
    try:
        return {
            "integrity": conn.execute("PRAGMA integrity_check").fetchone()[0],
            "foreign_key_check_rows": len(conn.execute("PRAGMA foreign_key_check").fetchall()),
            "journal_mode": conn.execute("PRAGMA journal_mode").fetchone()[0],
            "page_count": conn.execute("PRAGMA page_count").fetchone()[0],
            "page_size": conn.execute("PRAGMA page_size").fetchone()[0],
            "freelist_count": conn.execute("PRAGMA freelist_count").fetchone()[0],
            "schema_version": max(row[0] for row in conn.execute(
                "SELECT version FROM schema_version")),
        }
    finally:
        conn.close()


def _checkpoint(path: Path, *, allow_production: bool) -> None:
    """Fold the WAL into the main file and truncate it (deterministic bytes)."""
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.commit()
    finally:
        conn.close()


# --------------------------------------------------------------------------
# backup
# --------------------------------------------------------------------------
def _file_entry(path: Path) -> dict:
    return {"name": path.name, "bytes": path.stat().st_size if path.exists() else 0,
            "sha256": _sha256(path) if path.exists() else "",
            "exists": path.exists()}


def _snapshot_backup(source: Path, directory: Path, *, expect_sha: str) -> dict:
    directory.mkdir(parents=True, exist_ok=False)
    files = []
    target = directory / source.name
    shutil.copy2(source, target)
    files.append(_file_entry(target))
    sidecars: dict[str, bool] = {}
    for suffix in SIDECARS:
        side = Path(str(source) + suffix)
        sidecars[suffix] = side.exists()
        copied = None
        if side.exists():
            copied = Path(str(target) + suffix)
            shutil.copy2(side, copied)
        entry = (_file_entry(copied) if copied is not None
                 else {"name": side.name, "bytes": 0, "sha256": "", "exists": False})
        entry["exists"] = side.exists()
        files.append(entry)
    manifest = {
        "kind": "schema12-upgrade",
        "created_at": _utc_now(),
        "tool": "upgrade_production_to_schema12",
        "tool_version": __version__,
        "fa_schema_version": TARGET_SCHEMA,
        "source": {"path": str(source.resolve()), "bytes": source.stat().st_size,
                   "sha256": _sha256(source),
                   "schema_version": _sqlite_facts(source)["schema_version"]},
        "target_schema_version": TARGET_SCHEMA,
        "expected_source_sha256": expect_sha,
        "files": files,
        "sidecars": sidecars,
        "sqlite": _sqlite_facts(source),
        "row_counts": _row_counts(source),
    }
    (directory / "backup_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    if not _backup_matches(directory, manifest):
        raise UpgradeError("備份回讀驗證失敗（檔案 bytes/SHA-256 與 manifest 不符）")
    return manifest


def _backup_matches(directory: Path, manifest: dict) -> bool:
    for entry in manifest.get("files") or []:
        path = directory / str(entry.get("name"))
        if not entry.get("exists"):
            continue
        if not path.is_file():
            return False
        if path.stat().st_size != entry.get("bytes"):
            return False
        if _sha256(path) != entry.get("sha256"):
            return False
    return True


# --------------------------------------------------------------------------
# verification (V1 .. V14; shared by --verify-only and the upgrade flow)
# --------------------------------------------------------------------------
def _check(checks: list, cid: str, ok: bool, detail: str = "") -> None:
    checks.append((cid, bool(ok), detail))


def _backfill_checks(conn: sqlite3.Connection, checks: list) -> None:
    snapshots = conn.execute(
        "SELECT snapshot_id, current_revision_id FROM holdings_snapshots").fetchall()
    revisions = conn.execute(
        "SELECT revision_id, snapshot_id, revision_no, disclosure_date_type, "
        "holdings_scope, total_reported_weight FROM holdings_snapshot_revisions"
    ).fetchall()
    by_snapshot: dict[str, list[tuple]] = {}
    for row in revisions:
        by_snapshot.setdefault(row[1], []).append(row)
    one_each = all(
        len(by_snapshot.get(snapshot_id, [])) == 1
        and by_snapshot[snapshot_id][0][2] == 1
        and by_snapshot[snapshot_id][0][0] == current
        for snapshot_id, current in snapshots)
    _check(checks, "V6", one_each,
           f"snapshots={len(snapshots)} revisions={len(revisions)}")

    types = {row[3] for row in revisions}
    scopes = {row[4] for row in revisions}
    head_types = {row[0] for row in conn.execute(
        "SELECT disclosure_date_type FROM holdings_snapshots")}
    head_scopes = {row[0] for row in conn.execute(
        "SELECT holdings_scope FROM holdings_snapshots")}
    _check(checks, "V7",
           types <= {"estimated", "unknown"} and scopes <= {"top10", "partial"}
           and head_types <= {"estimated", "unknown"}
           and head_scopes <= {"top10", "partial"},
           f"types={sorted(types)} scopes={sorted(scopes)}")

    provenance_columns = ("disclosure_source", "disclosure_confidence",
                          "disclosure_evidence", "disclosure_checked_at",
                          "available_at", "fetched_at", "raw_payload_hash",
                          "raw_payload_path")
    counts = [conn.execute(
        f"SELECT COUNT(*) FROM holdings_snapshot_revisions WHERE {column} IS NOT NULL"
    ).fetchone()[0] for column in provenance_columns]
    _check(checks, "V8", not any(counts),
           f"non_null={dict(zip(provenance_columns, counts))}")

    weight_ok = True
    weight_detail = []
    for revision_id, _snapshot_id, _revision_no, _type, _scope, total in revisions:
        weights = conn.execute(
            "SELECT COALESCE(SUM(weight), 0) FROM holdings_revision_assets "
            "WHERE revision_id = ?", (revision_id,)).fetchone()[0]
        expected = float(total) if total is not None else 0.0
        if total is None or abs(float(weights) - expected) > 1e-9:
            weight_ok = False
            weight_detail.append(f"{revision_id}:{weights}!={total}")
    _check(checks, "V9", weight_ok, f"bad={weight_detail}")

    asset_rows = conn.execute(
        "SELECT revision_id, asset_id, weight, asset_type, asset_type_source "
        "FROM holdings_revision_assets").fetchall()
    holdings = {(row[0], row[1]): float(row[2]) for row in conn.execute(
        "SELECT snapshot_id, asset_id, weight FROM holdings").fetchall()}
    head_to_revision = dict(conn.execute(
        "SELECT snapshot_id, current_revision_id FROM holdings_snapshots").fetchall())
    revision_to_snapshot = dict(conn.execute(
        "SELECT revision_id, snapshot_id FROM holdings_snapshot_revisions").fetchall())
    weight_match = True
    for revision_id, asset_id, weight, _atype, source in asset_rows:
        snapshot_id = revision_to_snapshot.get(revision_id)
        stored = holdings.get((snapshot_id, asset_id))
        if stored is None or abs(stored - float(weight)) > 1e-9:
            weight_match = False
        if source != "legacy:unknown":
            weight_match = False
    _check(checks, "V10",
           weight_match and len(asset_rows) == len(holdings)
           and all(head_to_revision.get(sid) for sid in head_to_revision),
           f"assets={len(asset_rows)} holdings={len(holdings)}")

    mappings = conn.execute(
        "SELECT provider_symbol, mapping_source, mapping_version, mapping_status "
        "FROM asset_symbol_mappings").fetchall()
    expected_symbols = {"AZN.L", "NOVN.SW", "ROP.SW"}
    mapping_ok = all(source == "legacy:override-table" and version == "v1"
                     and status == "mapped"
                     for _symbol, source, version, status in mappings)
    # The three override symbols only exist in the production holdings; for the
    # tiny rehearsal fixtures the count/meta checks are the meaningful ones.
    production_like = len(mappings) == GOLDEN_COUNTS["asset_symbol_mappings"]
    symbols_ok = (not production_like
                  or expected_symbols <= {row[0] for row in mappings})
    _check(checks, "V11",
           len(mappings) == _row_counts_len(conn, "assets") and mapping_ok and symbols_ok,
           f"rows={len(mappings)}")

    pit = conn.execute(
        "SELECT holdings_pit_status, look_ahead_status, COUNT(*) FROM estimation_runs "
        "GROUP BY 1, 2").fetchall()
    revision_ids = conn.execute(
        "SELECT COUNT(*) FROM estimation_runs "
        "WHERE holdings_revision_id IS NOT NULL").fetchone()[0]
    coverage = conn.execute(
        "SELECT COUNT(*) FROM estimation_results WHERE holdings_coverage IS NOT NULL "
        "OR price_coverage IS NOT NULL OR fx_coverage IS NOT NULL").fetchone()[0]
    _check(checks, "V12", all(status == legacy for status, legacy, _n in pit)
           and revision_ids == 0, f"pit={pit} revision_ids={revision_ids}")
    _check(checks, "V13", coverage == 0, f"coverage_rows={coverage}")


def _row_counts_len(conn: sqlite3.Connection, table: str) -> int:
    return int(conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])


def _verify(path: Path, *, expected_counts: dict | None = None,
            after_sha: str | None = None) -> list[tuple[str, bool, str]]:
    checks: list[tuple[str, bool, str]] = []
    conn = _connect_read_only(path)
    try:
        versions = [row[0] for row in conn.execute(
            "SELECT version FROM schema_version ORDER BY version")]
        names = _table_names(conn)
        actual = {name: _row_counts_len(conn, name) for name in names
                  if not name.startswith("sqlite_")}
        _check(checks, "V1", bool(versions) and max(versions) == TARGET_SCHEMA
               and versions == list(range(1, TARGET_SCHEMA + 1)),
               f"versions={versions}")
        missing = [name for name in THREE_TABLES if name not in names]
        _check(checks, "V2", not missing, f"missing={missing}")

        expected = dict(expected_counts or GOLDEN_COUNTS)
        expected.pop("schema_version", None)
        for name in THREE_TABLES:
            expected.pop(name, None)  # the three new tables are V4's job
        diff = {name: (count, actual.get(name)) for name, count in expected.items()
                if actual.get(name) != count}
        _check(checks, "V3", not diff, f"diff={diff}")

        snapshot_count = actual.get("holdings_snapshots", -1)
        holdings_count = actual.get("holdings", -1)
        assets_count = actual.get("assets", -1)
        _check(checks, "V4",
               actual.get("holdings_snapshot_revisions") == snapshot_count
               and actual.get("holdings_revision_assets") == holdings_count
               and actual.get("asset_symbol_mappings") == assets_count,
               f"revisions={actual.get('holdings_snapshot_revisions')} "
               f"snapshots={snapshot_count} "
               f"revision_assets={actual.get('holdings_revision_assets')} "
               f"holdings={holdings_count} "
               f"mappings={actual.get('asset_symbol_mappings')} assets={assets_count}")

        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        fk_rows = len(conn.execute("PRAGMA foreign_key_check").fetchall())
        _check(checks, "V5", integrity == "ok" and fk_rows == 0,
               f"integrity={integrity} fk={fk_rows}")

        if all(name in names for name in THREE_TABLES):
            _backfill_checks(conn, checks)
        else:
            for cid in ("V6", "V7", "V8", "V9", "V10", "V11", "V12", "V13"):
                _check(checks, cid, False, "v12 tables missing")
    finally:
        conn.close()

    actual_sha = _sha256(path)
    if after_sha:
        _check(checks, "V14", after_sha == actual_sha and actual_sha != SOURCE_SHA256,
               f"after={after_sha[:8]} actual={actual_sha[:8]}")
    else:
        _check(checks, "V14", actual_sha != SOURCE_SHA256, f"actual={actual_sha[:8]}")
    return checks


# --------------------------------------------------------------------------
# rehearsal
# --------------------------------------------------------------------------
def _normalised_table_digests(path: Path) -> dict[str, str]:
    """Per-table SHA-256 of rows with wall-clock columns masked."""
    conn = _connect_read_only(path)
    try:
        digests: dict[str, str] = {}
        for name in _table_names(conn):
            if name.startswith("sqlite_"):
                continue
            columns = [row[1] for row in conn.execute(f'PRAGMA table_info("{name}")')]
            masked = [index for index, column in enumerate(columns)
                      if column in WALLCLOCK_COLUMNS]
            rows = []
            for row in conn.execute(f'SELECT * FROM "{name}"'):
                values = list(row)
                for index in masked:
                    values[index] = "<wallclock>"
                rows.append(tuple("" if value is None else str(value)
                                  for value in values))
            rows.sort()
            payload = json.dumps(rows, ensure_ascii=False).encode("utf-8")
            digests[name] = hashlib.sha256(payload).hexdigest()
        return digests
    finally:
        conn.close()


def _rehearse(source: Path, snapshot: dict, *, verify_bundles: bool) -> dict:
    workdir = Path(tempfile.mkdtemp(prefix="schema12_rehearsal_"))
    copy = workdir / source.name
    try:
        _copy_files(source, copy)
        before = _sha256(copy)
        report = upgrade_database(copy, confirm=True, backup_dir=workdir,
                                  keep_backups=0)
        checks = _verify(copy, expected_counts=snapshot["row_counts"])
        counts_ok = all(ok for cid, ok, _detail in checks if cid in {"V1", "V2", "V3", "V4", "V5"})
        backfill_ok = all(ok for cid, ok, _detail in checks
                          if cid in {"V6", "V7", "V8", "V9", "V10", "V11", "V12", "V13"})
        bundles = _verify_bundles(copy) if verify_bundles else []
        return {
            "copy_path": str(copy),
            "before_sha256": before,
            "after_sha256": report.after_sha256,
            "bytes": copy.stat().st_size,
            "checks": [{"id": cid, "ok": ok, "detail": detail}
                       for cid, ok, detail in checks],
            "counts_ok": counts_ok,
            "backfill_ok": backfill_ok,
            "bundles": bundles,
            "table_digests": _normalised_table_digests(copy),
        }
    finally:
        for path in workdir.glob("*"):
            try:
                path.unlink()
            except OSError:
                pass
        try:
            workdir.rmdir()
        except OSError:
            pass


# --------------------------------------------------------------------------
# research bundles
# --------------------------------------------------------------------------
def _verify_bundles(database: Path) -> list[dict]:
    workdir = Path(tempfile.mkdtemp(prefix="schema12_bundles_"))
    copy = workdir / database.name
    try:
        _copy_files(database, copy)
        outcomes = []
        for name in REQUIRED_BUNDLES:
            path = BUNDLE_ROOT / name
            if not path.is_dir():
                outcomes.append({"name": name, "ok": False,
                                 "data_snapshot": "missing", "error": "bundle missing"})
                continue
            result = research_reports.verify_research_bundle(
                path, database_path=str(copy))
            outcomes.append({
                "name": name,
                "ok": bool(result.ok),
                "data_snapshot": result.data_snapshot,
                "error": result.error,
                "warnings": list(result.warnings),
            })
        return outcomes
    finally:
        for path in workdir.glob("*"):
            try:
                path.unlink()
            except OSError:
                pass
        try:
            workdir.rmdir()
        except OSError:
            pass


def _bundles_ok(outcomes: list[dict]) -> bool:
    return bool(outcomes) and all(
        item.get("ok") and item.get("data_snapshot") == "ok" for item in outcomes)


# --------------------------------------------------------------------------
# restore
# --------------------------------------------------------------------------
def _write_failed_copy(target: Path) -> Path | None:
    if not target.exists():
        return None
    failed = target.with_name(f"{target.stem}.failed-{_utc_stamp()}{target.suffix}")
    try:
        shutil.copy2(target, failed)
        return failed
    except OSError:
        return None


def _restore(snapshot_dir: Path, target: Path, *, allow_production: bool) -> bool:
    try:
        manifest = json.loads((snapshot_dir / "backup_manifest.json").read_text(
            encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"RESTORE FAILED（無法讀取 backup_manifest.json：{exc}）")
        return False
    if not _backup_matches(snapshot_dir, manifest):
        print("RESTORE FAILED（備份雜湊不符）")
        return False
    try:
        require_writable(target, allow_production=allow_production,
                         tool="upgrade_production_to_schema12 restore")
    except ProductionDatabaseError as exc:
        print(f"錯誤：{exc}")
        return False
    backup = snapshot_dir / Path(str(manifest["source"]["path"])).name
    if not backup.is_file():
        backup = snapshot_dir / target.name
    if not backup.is_file():
        print("RESTORE FAILED（備份目錄缺少資料庫檔）")
        return False
    try:
        _remove_sidecars(target)
        shutil.copy2(backup, target)
        for suffix in SIDECARS:
            source_side = Path(str(backup) + suffix)
            if source_side.exists():
                shutil.copy2(source_side, Path(str(target) + suffix))
    except OSError as exc:
        failed = _write_failed_copy(target)
        print(f"RESTORE FAILED（寫回失敗：{exc}）")
        if failed is not None:
            print(f"保留現場：{failed}")
        print(f"備份目錄：{snapshot_dir}")
        return False
    restored_sha = _sha256(target)
    source_sha = str(manifest["source"]["sha256"])
    if restored_sha != source_sha:
        failed = _write_failed_copy(target)
        print(f"RESTORE FAILED（還原後 SHA 不符：{restored_sha} != {source_sha}）")
        if failed is not None:
            print(f"保留現場：{failed}")
        print(f"備份目錄：{snapshot_dir}")
        return False
    facts = _sqlite_facts(target)
    if facts["integrity"] != "ok" or facts["foreign_key_check_rows"]:
        failed = _write_failed_copy(target)
        print(f"RESTORE FAILED（還原後完整性檢查失敗：{facts}）")
        if failed is not None:
            print(f"保留現場：{failed}")
        return False
    print(f"RESTORE: OK sha256={source_sha}")
    return True


# --------------------------------------------------------------------------
# baseline grep (ruling S12-E)
# --------------------------------------------------------------------------
BASELINE_FILES = (
    "docs/development/database_safety.md",
    "docs/technical_specification/V2/04_database_schema.md",
    "docs/development/backlog.md",
    "../fund_analyzer_improvement/specs/QDII_D1_holdings_spec.md",
    "../fund_analyzer_improvement/specs/DELIVERY_RULES.md",
    "../fund_analyzer_improvement/specs/MON_M1_rulings.md",
    "../fund_analyzer_improvement/specs/MON_M2_rulings.md",
    "../fund_analyzer_improvement/specs/QDII_D2_rulings.md",
)


def _baseline_grep(needle: str = SOURCE_SHA256, new_sha: str | None = None) -> dict:
    """Classify every old-SHA mention into current-baseline docs vs history.

    Ruling S12-E: the files that must carry the *current* baseline are listed in
    ``BASELINE_FILES``; a file is "updated" when it also contains the new SHA.
    Everything else that still quotes the old SHA is a historical reference.
    """
    current: list[dict] = []
    for relative in BASELINE_FILES:
        path = (ROOT / relative).resolve() if not relative.startswith("..") else (
            ROOT.parent / relative[3:]).resolve()
        if not path.is_file():
            current.append({"path": relative, "exists": False,
                            "has_new_sha": False, "has_old_sha": False})
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        current.append({"path": relative, "exists": True,
                        "has_old_sha": needle in text,
                        "has_new_sha": bool(new_sha) and new_sha in text})
    known = {entry["path"] for entry in current}
    historical: list[str] = []
    roots = [ROOT, ROOT.parent / "fund_analyzer_improvement" / "specs"]
    suffixes = {".md", ".py", ".json", ".ps1", ".txt"}
    for base in roots:
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in suffixes:
                continue
            if set(path.parts) & {".git", "__pycache__", "dist", "data", "output"}:
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if needle not in text:
                continue
            try:
                relative = str(path.relative_to(ROOT.parent))
            except ValueError:
                relative = str(path)
            try:
                root_relative = str(path.relative_to(ROOT))
            except ValueError:
                root_relative = relative
            if relative in known or root_relative in known:
                continue
            historical.append(relative)
    stale = [entry["path"] for entry in current
             if not entry["has_new_sha"] and entry["path"] != "docs/development/backlog.md"]
    return {"needle": needle, "new_sha256": new_sha,
            "current_baseline": current, "stale_current_baseline": stale,
            "historical": historical}


# --------------------------------------------------------------------------
# modes
# --------------------------------------------------------------------------
def _resolve_database(value: str) -> Path:
    path = Path(value)
    if not path.is_absolute():
        path = (Path.cwd() / path)
    return path.resolve()


def _print_plan(database: Path) -> int:
    plan = plan_upgrade(database)
    print(f"資料庫：{plan.path}")
    print(f"目前 schema：{plan.current}；目標 schema：{plan.target}")
    print("待套用 migration：" + "、".join(str(version) for version in plan.migrations))
    print("新增資料表：" + "、".join(plan.tables))
    counts = _row_counts(database)
    print("資料列數：" + "、".join(f"{name}={count}" for name, count in sorted(counts.items())))
    return 0


def _print_checks(checks: list[tuple[str, bool, str]]) -> None:
    for cid, ok, detail in checks:
        print(f"{'PASS' if ok else 'FAIL'} {cid} {detail}")


def _verify_only(database: Path, backup_root: Path | None = None) -> int:
    if not database.is_file():
        print(f"錯誤：找不到資料庫：{database}")
        return 1
    expected = GOLDEN_COUNTS
    after_sha = None
    directory = _latest_backup_dir(backup_root)
    if directory is not None:
        try:
            manifest = json.loads((directory / "backup_manifest.json").read_text(
                encoding="utf-8"))
            expected = {k: v for k, v in (manifest.get("row_counts") or {}).items()
                        if k != "schema_version"} or GOLDEN_COUNTS
            report_path = directory / "upgrade_report.json"
            if report_path.is_file():
                report = json.loads(report_path.read_text(encoding="utf-8"))
                after_sha = (report.get("after") or {}).get("sha256")
        except (OSError, ValueError):
            pass
    checks = _verify(database, expected_counts=expected, after_sha=after_sha)
    _print_checks(checks)
    failed = [cid for cid, ok, _detail in checks if not ok]
    if failed:
        print(f"S12: VERIFY FAILED（{len(failed)} 項）")
        return 1
    print(f"S12: VERIFIED schema={TARGET_SCHEMA} sha256={_sha256(database)}")
    return 0


def _latest_backup_dir(root: Path | None = None) -> Path | None:
    base = Path(root) if root is not None else DEFAULT_BACKUP_DIR
    if not base.is_dir():
        return None
    groups = sorted((path for path in base.iterdir()
                     if path.is_dir() and path.name.startswith("schema12_")),
                    key=lambda path: path.name)
    return groups[-1] if groups else None


def _upgrade(args: argparse.Namespace) -> int:
    database = _resolve_database(args.database)
    if not database.is_file():
        print(f"錯誤：找不到資料庫：{database}")
        return 1
    try:
        require_writable(database, allow_production=args.allow_production,
                         tool="upgrade_production_to_schema12")
    except ProductionDatabaseError as exc:
        print(f"錯誤：{exc}")
        return 2
    expect_sha = args.expect_sha or SOURCE_SHA256
    actual_sha = _sha256(database)
    if expect_sha and actual_sha != expect_sha:
        print(f"S12: STOPPED（來源 SHA 不符：{actual_sha} != {expect_sha}）")
        return 1
    if not args.yes:
        print("尚未升級：請加 --yes 確認（會先建立備份）。")
        return 2

    stamp = _utc_stamp()
    backup_dir = Path(args.backup_dir).expanduser() / f"schema12_{stamp}"
    if backup_dir.is_absolute():
        backup_dir = backup_dir
    else:
        backup_dir = (Path.cwd() / backup_dir)
    try:
        manifest = _snapshot_backup(database, backup_dir, expect_sha=expect_sha)
    except (OSError, UpgradeError) as exc:
        print(f"BACKUP: FAILED {exc}")
        return 1
    print(f"BACKUP: OK dir={backup_dir}")
    for entry in manifest["files"]:
        print(f"BACKUP FILE {entry['name']} bytes={entry['bytes']} sha256={entry['sha256'] or '-'}")

    try:
        first = _rehearse(database, manifest, verify_bundles=args.verify_bundles)
        if not (first["counts_ok"] and first["backfill_ok"]):
            bad = [check for check in first["checks"] if not check["ok"]]
            print(f"REHEARSAL: FAILED checks={bad[:5]}")
            return 1
        second = _rehearse(database, manifest, verify_bundles=False)
        identical = first["table_digests"] == second["table_digests"]
        print(f"REHEARSAL: OK after1={first['after_sha256'][:8]} "
              f"after2={second['after_sha256'][:8]} "
              f"identical_except_wallclock={identical}")
        if not identical:
            diff = [name for name in first["table_digests"]
                    if first["table_digests"].get(name) != second["table_digests"].get(name)]
            print(f"REHEARSAL: FAILED tables differ beyond wall clock：{diff}")
            return 1
        if args.verify_bundles and not _bundles_ok(first["bundles"]):
            print(f"REHEARSAL: FAILED bundles={first['bundles']}")
            return 1
    except (OSError, UpgradeError) as exc:
        print(f"REHEARSAL: FAILED {type(exc).__name__}: {exc}")
        return 1

    if _sha256(database) != manifest["source"]["sha256"]:
        print("S12: STOPPED（來源在備份後被改動）")
        return 1

    happened = False
    try:
        report = upgrade_database(database, confirm=True, backup_dir=backup_dir,
                                  keep_backups=0, allow_production=True)
        happened = True
        _checkpoint(database, allow_production=True)
        after = {"bytes": database.stat().st_size, "sha256": _sha256(database),
                 "schema_version": _sqlite_facts(database)["schema_version"]}
        checks = _verify(database, expected_counts=manifest["row_counts"],
                         after_sha=after["sha256"])
        failed = [check for check in checks if not check[1]]
        if failed:
            raise UpgradeError(f"升級後驗證失敗：{failed}")
        bundles = _verify_bundles(database) if args.verify_bundles else []
        if args.verify_bundles and not _bundles_ok(bundles):
            raise UpgradeError(f"研究包驗證失敗：{bundles}")
        for item in bundles:
            print(f"BUNDLE {item['name']} ok={item['ok']} "
                  f"data_snapshot={item['data_snapshot']}")
    except Exception as exc:  # noqa: BLE001 - restore for any post-backup failure
        print(f"升級失敗：{type(exc).__name__}: {exc}")
        if happened and _restore(backup_dir, database,
                                 allow_production=args.allow_production):
            return 1
        if happened:
            print("RESTORE FAILED")
        return 1

    internal = _internal_backup(backup_dir, database.name)
    report_payload = {
        "kind": "schema12-upgrade-report",
        "created_at": _utc_now(),
        "tool": "upgrade_production_to_schema12",
        "tool_version": __version__,
        "database": str(database),
        "before": {"bytes": manifest["source"]["bytes"],
                   "sha256": manifest["source"]["sha256"],
                   "schema_version": manifest["source"]["schema_version"]},
        "after": after,
        "backup": {"dir": str(backup_dir), "files": manifest["files"]},
        "internal_backup": internal,
        "rehearsal": {key: value for key, value in first.items()
                      if key != "table_digests"},
        "rehearsal_2": {key: value for key, value in second.items()
                        if key != "table_digests"},
        "identical_except_wallclock": identical,
        "counts": _row_counts(database),
        "counts_unchanged": all(
            _row_counts(database).get(name) == count
            for name, count in manifest["row_counts"].items() if name != "schema_version"),
        "checks": [{"id": cid, "ok": ok, "detail": detail}
                   for cid, ok, detail in checks],
        "bundles": bundles,
        "baseline_grep": _baseline_grep(new_sha=after["sha256"]),
        "result": "OK",
    }
    (backup_dir / "upgrade_report.json").write_text(
        json.dumps(report_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"S12: OK schema={TARGET_SCHEMA} sha256={after['sha256']} "
          f"bytes={after['bytes']} backup={backup_dir}")
    return 0


def _internal_backup(backup_dir: Path, stem: str) -> dict:
    candidates = sorted(path for path in backup_dir.iterdir()
                        if path.name.startswith(f"{stem}.bak-")
                        and not path.name.endswith(("-wal", "-shm")))
    if not candidates:
        return {}
    latest = candidates[-1]
    return {"name": latest.name, "bytes": latest.stat().st_size,
            "sha256": _sha256(latest)}


def _parse(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="正式庫 schema 11 → 12 升級（備份／預演／升級／驗證／還原）")
    parser.add_argument("--database", default=str(DEFAULT_DATABASE),
                        help="資料庫路徑（預設正式庫）")
    parser.add_argument("--backup-dir", default=str(DEFAULT_BACKUP_DIR),
                        help="備份根目錄（會建立 schema12_<UTC> 子目錄）")
    parser.add_argument("--expect-sha", default=SOURCE_SHA256,
                        help="升級前來源 SHA-256（預設 pin 舊基線）")
    parser.add_argument("--yes", action="store_true", help="確認寫入")
    parser.add_argument("--allow-production", action="store_true",
                        help="允許寫入正式資料庫")
    parser.add_argument("--verify-bundles", dest="verify_bundles", action="store_true",
                        default=True, help="升級後重驗 3 份研究包（預設開）")
    parser.add_argument("--no-verify-bundles", dest="verify_bundles",
                        action="store_false", help="略過研究包重驗")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--dry-run", action="store_true", help="只印出計畫，不寫入")
    group.add_argument("--verify-only", action="store_true", help="唯讀驗證 schema 12")
    group.add_argument("--restore-from", default=None,
                       help="從備份目錄還原（與 --database 搭配）")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse(argv)
    database = _resolve_database(args.database)
    if args.dry_run:
        return _print_plan(database)
    if args.verify_only:
        return _verify_only(database, Path(args.backup_dir).expanduser())
    if args.restore_from:
        try:
            require_writable(database, allow_production=args.allow_production,
                             tool="upgrade_production_to_schema12 restore")
        except ProductionDatabaseError as exc:
            print(f"錯誤：{exc}")
            return 2
        if not args.yes:
            print("尚未還原：請加 --yes 確認。")
            return 2
        return 0 if _restore(Path(args.restore_from).expanduser().resolve(),
                             database, allow_production=args.allow_production) else 1
    return _upgrade(args)


if __name__ == "__main__":
    raise SystemExit(main())
