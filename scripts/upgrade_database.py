# -*- coding: utf-8 -*-
"""Explicitly upgrade a Fund Analyzer database (G6-3).

    python scripts/upgrade_database.py --database PATH [--to 11]
                                       [--dry-run] [--yes] [--backup-dir DIR]
                                       [--keep-backups N]

Without ``--yes`` (and without ``--dry-run``) the script only reports the plan
and exits 2; ``--dry-run`` prints the plan and exits 0 without touching the file.
The backup line reports the backup size, and older upgrade backups are pruned to
the newest ``--keep-backups`` timestamp groups (default 3; 0 = no pruning).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fa.application.database_admin import (  # noqa: E402
    UpgradeError,
    UpgradeNotConfirmed,
    plan_upgrade,
    upgrade_database,
)
from fa.data.database.guard import (  # noqa: E402
    ProductionDatabaseError,
    require_writable,
)


def _parse(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="顯式升級 Fund Analyzer 資料庫")
    parser.add_argument("--database", required=True, help="資料庫檔案路徑")
    parser.add_argument("--to", type=int, default=None,
                        help="目標 schema；只接受 11（最新），其他值會被拒絕")
    parser.add_argument("--dry-run", action="store_true", help="只印出計畫，不寫入")
    parser.add_argument("--yes", action="store_true", help="確認寫入（會先備份）")
    parser.add_argument("--backup-dir", default=None, help="備份目錄（預設與資料庫同層）")
    parser.add_argument("--keep-backups", type=int, default=3,
                        help="保留最近 N 份備份（預設 3；0 = 不清理）")
    parser.add_argument("--allow-production", action="store_true",
                        help="允許寫入正式資料庫（--dry-run 不需要）")
    return parser.parse_args(argv)


def _print_plan(plan) -> None:
    print(f"資料庫：{plan.path}")
    print(f"目前 schema：{plan.current}；目標 schema：{plan.target}")
    pending = "、".join(str(version) for version in plan.migrations) or "（無）"
    print(f"待套用 migration：{pending}")
    tables = "、".join(plan.tables) or "（無新增資料表）"
    print(f"新增資料表：{tables}")


def _backup_sidecar_count(backup: Path) -> int:
    return 1 + sum(1 for suffix in ("-wal", "-shm")
                   if Path(str(backup) + suffix).exists())


def main(argv: list[str] | None = None) -> int:
    args = _parse(argv)
    if not args.dry_run:
        try:
            require_writable(args.database, allow_production=args.allow_production,
                             tool="upgrade_database")
        except ProductionDatabaseError as exc:
            print(f"錯誤：{exc}")
            return 2
    try:
        plan = plan_upgrade(args.database)
        target = args.to if args.to is not None else plan.target
        if target != plan.target and args.to is not None:
            plan = plan.__class__(path=plan.path, current=plan.current,
                                  target=target,
                                  migrations=tuple(v for v in plan.migrations
                                                   if v <= target),
                                  tables=plan.tables)
        _print_plan(plan)
        if args.dry_run:
            return 0
        if plan.up_to_date:
            print("已是最新版本，未做任何變更。")
            return 0
        if not args.yes:
            print("尚未升級：請加 --yes 確認（會先建立備份）。")
            return 2
        backup_dir = Path(args.backup_dir) if args.backup_dir else None
        report = upgrade_database(plan.path, to_version=target, confirm=True,
                                  backup_dir=backup_dir,
                                  keep_backups=args.keep_backups,
                                  allow_production=args.allow_production)
    except UpgradeNotConfirmed as exc:
        print(str(exc))
        return 2
    except UpgradeError as exc:
        print(f"升級失敗：{exc}")
        return 1
    assert report.backup_path is not None  # the write path always takes one
    megabytes = report.backup_size_bytes / (1024 * 1024)
    print(f"備份：{report.backup_path.resolve()}"
          f"（{_backup_sidecar_count(report.backup_path)} 個檔案，{megabytes:.1f} MB）")
    if report.removed_backups:
        print(f"已清理 {len(report.removed_backups)} 份較舊備份"
              f"（保留最近 {args.keep_backups} 份）")
    print(f"before sha256：{report.before_sha256}")
    print(f"after  sha256：{report.after_sha256}")
    print(f"新 schema：{plan_upgrade(plan.path).current}")
    print(f"integrity：{report.integrity}")
    kept = "、".join(f"{name}={count}" for name, count in sorted(report.row_counts.items()))
    print(f"資料列數：{kept}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
