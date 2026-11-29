# -*- coding: utf-8 -*-
"""Verify a research bundle without opening the GUI (A5).

Exit codes:
    0  the bundle verified (advisory warnings are printed, not fatal)
    1  integrity failure or a data_snapshot mismatch
    2  bad arguments, missing path, or another I/O error

The script imports the application layer only; it never touches sqlite3, so it
cannot migrate or write a database.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fa.application import research_reports  # noqa: E402  (after sys.path setup)

_IO_ERRORS = ("找不到研究包", "不是有效的 zip", "zip 內含不安全路徑")


def _print_text(result: research_reports.BundleVerification) -> None:
    path = Path(result.path)
    print(f"研究包：{path.resolve()}")
    print(f"bundle_version：{result.bundle_version}")
    print(f"kind：{result.kind}")
    print(f"source_id：{result.source_id}")
    print(f"schema_version：{result.schema_version}")
    print(f"git_commit：{result.git_commit or 'unknown'}")
    print(f"檔案：{result.files}")
    if result.ok and path.is_dir():
        try:
            manifest = research_reports.bundle_module.read_manifest(path)
        except Exception:  # pragma: no cover - verification already succeeded
            manifest = None
        if manifest is not None:
            for item in (manifest.report, *manifest.charts):
                print(f"{item.relative_path} ({item.size} bytes, "
                      f"sha256 {item.sha256[:12]}…)")
    if result.ok:
        print(f"驗證：OK（{result.files} 個檔案，雜湊全部相符）")
    else:
        print("驗證：FAILED")
        print(f"原因：{result.error}")
    if result.warnings:
        print("warnings：")
        for warning in result.warnings:
            print(f"- {warning}")
    else:
        print("warnings：（無）")
    if result.data_snapshot == "ok":
        print("資料快照：ok（資料快照相符）")
    elif result.data_snapshot == "mismatch":
        print(f"資料快照：mismatch（{result.error}）")
    else:
        print("資料快照：skipped（未提供 --database 或舊包沒有 data_snapshot）")


def _payload(result: research_reports.BundleVerification) -> dict:
    return {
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
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="驗證研究包（目錄或 zip）的雜湊、provenance 與資料快照。")
    parser.add_argument("path", help="研究包目錄或 .zip 路徑")
    parser.add_argument("--database", default=None,
                        help="同一個資料庫的路徑；提供時比對 data_snapshot")
    parser.add_argument("--json", action="store_true", help="以 JSON 輸出結果")
    parser.add_argument("--strict", action="store_true",
                        help="把 provenance 警告視為失敗")
    args = parser.parse_args(argv)

    try:
        result = research_reports.verify_research_bundle(
            args.path, database_path=args.database, strict=args.strict)
    except Exception as exc:  # pragma: no cover - defensive I/O guard
        print(f"錯誤：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    io_error = result.error.startswith(_IO_ERRORS)
    if io_error:
        print(f"錯誤：{result.error}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(_payload(result), ensure_ascii=False, indent=2))
    else:
        _print_text(result)
    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
