# -*- coding: utf-8 -*-
"""Explicitly upgrade a Fund Analyzer database (G6-3).

    python scripts/upgrade_database.py --database PATH [--to 11]
                                       [--dry-run] [--yes] [--backup-dir DIR]

Without ``--yes`` (and without ``--dry-run``) the script only reports the plan
and exits 2; ``--dry-run`` prints the plan and exits 0 without touching the file.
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


def _parse(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="顯式升級 Fund Analyzer 資料庫")
    parser.add_argument("--database", required=True, help="資料庫檔案路徑")
    parser.add_argument("--to", type=int, default=None,
                        help="目標 schema；只接受 11（最新），其他值會被拒絕")
    parser.add_argument("--dry-run", action="store_true", help="只印出計畫，不寫入")
    parser.add_argument("--yes", action="store_true", help="確認寫入（會先備份）")
    parser.add_argument("--backup-dir", default=None, help="備份目錄（預設與資料庫同層）")
    return parser.parse_args(argv)


def _print_plan(plan) -> None:
    print(f"資料庫：{plan.path}")
    print(f"目前 schema：{plan.current}；目標 schema：{plan.target}")
    pending = "、".join(str(version) for version in plan.migrations) or "（無）"
    print(f"待套用 migration：{pending}")
    tables = "、".join(plan.tables) or "（無新增資料表）"
    print(f"新增資料表：{tables}")


def main(argv: list[str] | None = None) -> int:
    args = _parse(argv)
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
        report = upgrade_database(plan.path, to_version=target, confirm=True,
                                  backup_dir=args.backup_dir)
    except UpgradeNotConfirmed as exc:
        print(str(exc))
        return 2
    except UpgradeError as exc:
        print(f"升級失敗：{exc}")
        return 1
    print(f"備份：{report.backup_path}")
    print(f"before sha256：{report.before_sha256}")
    print(f"after  sha256：{report.after_sha256}")
    print(f"新 schema：{plan_upgrade(plan.path).current}")
    kept = "、".join(f"{name}={count}" for name, count in sorted(report.row_counts.items()))
    print(f"資料列數：{kept}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
