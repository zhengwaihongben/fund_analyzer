# -*- coding: utf-8 -*-
"""Report provider health from stored evidence (QDII-D2 D2-05).

Usage:
    python scripts/provider_health.py --kind price --database data/database/fund_analyzer.db
    python scripts/provider_health.py --kind fx --probe --json

Exit codes: 0 = ok, 1 = degraded, 2 = unknown, 3 = database missing.
The default run never touches the network; ``--probe`` asks the provider for a
small window and records the failure kind instead of assuming success.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fa.data.provider_health import DEFAULT_DATABASE, provider_health  # noqa: E402

EXIT_CODES = {"ok": 0, "degraded": 1, "unknown": 2}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="provider 健康狀態（只讀證據；--probe 才會連網）")
    parser.add_argument("--kind", choices=("price", "fx", "intraday"), required=True)
    parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE)
    parser.add_argument("--probe", action="store_true",
                        help="向 provider 抓一小段資料驗證可用性（會連網）")
    parser.add_argument("--json", action="store_true", help="輸出 JSON")
    args = parser.parse_args(argv)

    missing = not args.database.exists()
    info = provider_health(args.kind, database=args.database, probe=args.probe)
    if missing:
        info["status"] = "unknown"
        info["error_kind"] = "db-missing"
        info["notes"] = "資料庫不存在；沒有可用的抓取證據"
    if args.json:
        print(json.dumps(info, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(f"provider：{info['provider']}（{info['kind']}）")
        print(f"狀態：{info['status']}")
        print(f"最後成功：{info['last_success_at'] or '—'}")
        print(f"最後錯誤：{info['last_error'] or '—'}（{info['error_kind'] or '—'}）")
        print(f"最後資料日：{info['stored_last_date'] or '—'}"
              f"（落後 {info['lag_sessions'] if info['lag_sessions'] is not None else '—'} 個交易日）")
        print(f"說明：{info['notes'] or '—'}")
    if missing:
        return 3
    return EXIT_CODES.get(str(info["status"]), 2)


if __name__ == "__main__":
    raise SystemExit(main())
