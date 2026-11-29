# -*- coding: utf-8 -*-
"""Verify a research bundle without opening the GUI (A5).

Exit codes (spec §5.5):

* ``0`` — the bundle verified (advisory warnings are printed, not fatal);
* ``1`` — integrity failure or a ``data_snapshot`` mismatch;
* ``2`` — bad arguments, a missing path, or another I/O error.

The script imports the application layer only, so it cannot migrate or write a
database.  File lines are printed for a bundle directory **and** for a ``.zip``
(``manifest.json`` is read straight out of the archive).
"""
from __future__ import annotations

import argparse
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:  # allow ``python scripts/verify_research_bundle.py``
    sys.path.insert(0, str(ROOT))

from fa.application import research_reports  # noqa: E402

TABLES = ("market_prices", "fx_rates")


def _manifest_payload(path: Path) -> dict | None:
    """Read ``manifest.json`` from a bundle directory or zip."""
    try:
        if path.is_dir():
            return json.loads((path / "manifest.json").read_text(encoding="utf-8"))
        if path.is_file() and zipfile.is_zipfile(path):
            with zipfile.ZipFile(path) as archive:
                return json.loads(archive.read("manifest.json").decode("utf-8"))
    except (OSError, KeyError, ValueError, zipfile.BadZipFile):
        return None
    return None


def _file_lines(payload: dict | None) -> list[str]:
    if not isinstance(payload, dict):
        return []
    entries = [payload.get("report")] + list(payload.get("charts") or [])
    lines: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        relative = str(entry.get("relative_path") or "")
        digest = str(entry.get("sha256") or "")
        size = entry.get("size")
        if relative and digest:
            lines.append(
                f"檔案：{relative}（{size} bytes，sha256 {digest}）")
    return lines


def _table_counts(payload: dict | None) -> str:
    snapshot = (payload or {}).get("data_snapshot") or {}
    tables = snapshot.get("tables") or {}
    parts = []
    for name in TABLES:
        entry = tables.get(name)
        if isinstance(entry, dict) and "rows" in entry:
            parts.append(f"{name} {entry['rows']} 列")
    return "、" .join(parts)


def _print_text(result: research_reports.BundleVerification,
                *, used_database: bool) -> None:
    if not result.ok:
        # F1(b) (P3 review): a failed verification prints only the verdict and
        # the reason — no empty default fields above the failure.
        print("驗證：FAILED")
        print(f"原因：{result.error}")
        return
    payload = _manifest_payload(Path(result.path))
    print(f"研究包：{Path(result.path).resolve()}")
    print(f"bundle_version：{result.bundle_version}")
    print(f"kind：{result.kind}　source_id：{result.source_id}")
    print(f"schema_version：{result.schema_version}")
    print(f"git_commit：{result.git_commit or 'unknown'}")
    print(f"檔案數：{result.files}")
    for line in _file_lines(payload):
        print(line)
    print(f"驗證：OK（{result.files} 個檔案，雜湊全部相符）")
    if result.warnings:
        print("warnings：")
        for warning in result.warnings:
            print(f"- {warning}")
    else:
        print("warnings：（無）")
    if result.data_snapshot == "ok":
        counts = _table_counts(payload)
        suffix = f"{counts}" if counts else ""
        print(f"資料快照：ok（資料快照相符）{suffix}")
    elif result.data_snapshot == "mismatch":
        print(f"資料快照：mismatch（{result.error}）")
    elif used_database:
        print("資料快照：skipped（舊包沒有 data_snapshot，無法比對）")
    else:
        print("資料快照：skipped（未提供 --database）")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="verify_research_bundle.py",
        description="驗證研究包的 manifest 與選用的 data_snapshot。")
    parser.add_argument("path", help="研究包目錄或 .zip")
    parser.add_argument("--database", default=None, help="比對 data_snapshot 的資料庫")
    parser.add_argument("--json", action="store_true", help="輸出 JSON")
    parser.add_argument("--strict", action="store_true",
                        help="把 warnings 當成失敗（舊包會失敗）")
    args = parser.parse_args(argv)

    try:
        result = research_reports.verify_research_bundle(
            args.path, database_path=args.database, strict=args.strict)
    except (OSError, ValueError, research_reports.BundleError) as exc:
        print(f"錯誤：{exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps({
            "path": str(result.path),
            "ok": result.ok,
            "bundle_version": result.bundle_version,
            "kind": result.kind,
            "source_id": result.source_id,
            "schema_version": result.schema_version,
            "git_commit": result.git_commit,
            "files": result.files,
            "warnings": list(result.warnings),
            "data_snapshot": result.data_snapshot,
            "error": result.error,
        }, ensure_ascii=False, indent=2))
    else:
        message = result.error or ""
        io_error = bool(message) and any(token in message for token in (
            "找不到研究包", "不是有效的 zip", "zip 內含不安全路徑"))
        if not result.ok and io_error:
            print(f"錯誤：{message}", file=sys.stderr)
            return 2
        _print_text(result, used_database=args.database is not None)
    if result.ok:
        return 0
    message = result.error or ""
    if any(token in message for token in (
            "找不到研究包", "不是有效的 zip", "zip 內含不安全路徑")):
        return 2
    return 1


if __name__ == "__main__":  # pragma: no cover - exercised via subprocess
    raise SystemExit(main())
