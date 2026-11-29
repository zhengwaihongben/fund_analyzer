# -*- coding: utf-8 -*-
"""Compare 2–6 stored backtest runs by their stored metrics (P4/A6).

The CLI is thin: validation and the ranking live in
``fa.application.reporting.compare_many_backtest_runs`` and
``fa.reporting.multi_comparison``; this script only parses arguments, formats
the output and maps failures to exit codes (0 ok, 1 lookup/IO, 2 usage).

It imports the application layer only and opens the database read-only.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:  # allow ``python scripts/compare_runs.py``
    sys.path.insert(0, str(ROOT))

from fa.application import reporting  # noqa: E402
from fa.reporting.multi_comparison import (  # noqa: E402
    DEFAULT_RANK_METRIC,
    RANK_METRICS,
)

DEFAULT_DATABASE = ROOT / "data" / "database" / "fund_analyzer.db"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="compare_runs.py",
        description="比較 2–6 筆已保存的回測，依指定指標排名（唯讀）。")
    parser.add_argument("--runs", required=True,
                        help="逗號分隔的 run_id（2–6 筆）")
    parser.add_argument("--database", default=str(DEFAULT_DATABASE),
                        help="資料庫路徑（預設：專案內的正式資料庫）")
    parser.add_argument("--rank-by", default=DEFAULT_RANK_METRIC,
                        choices=list(RANK_METRICS), help="排名指標")
    parser.add_argument("--md", metavar="PATH", default=None,
                        help="另存 Markdown（UTF-8、CRLF）")
    parser.add_argument("--json", action="store_true", help="輸出 JSON")
    return parser


def _run_ids(text: str) -> list[str]:
    return [part.strip() for part in str(text or "").split(",")]


def _json_payload(comparison) -> dict:
    return {
        "run_ids": [item.run_id for item in comparison.runs],
        "rank_by": comparison.rank_by,
        "alignment": comparison.alignment,
        "warnings": list(comparison.warnings),
        "runs": [
            {
                "rank": item.rank,
                "run_id": item.run_id,
                "spec_id": item.spec_id,
                "model_version": item.model_version,
                "start": item.start.isoformat() if item.start else None,
                "end": item.end.isoformat() if item.end else None,
                "sessions": item.sessions,
                "aligned_sessions": item.aligned_sessions,
                "total_return": item.total_return,
                "metrics": dict(item.metrics),
                "benchmark": item.benchmark,
                "excess_return": item.excess_return,
                "grade": item.grade,
                "data_fingerprint": item.data_fingerprint,
            }
            for item in comparison.runs
        ],
    }


def _write_markdown(path_text: str, text: str) -> Path:
    target = Path(path_text)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8", newline="\r\n")
    return target


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    database = Path(args.database)
    if not database.is_file():
        print(f"錯誤：找不到資料庫：{database}", file=sys.stderr)
        return 1
    try:
        comparison = reporting.compare_many_backtest_runs(
            _run_ids(args.runs), repository_path=database,
            rank_by=args.rank_by)
    except LookupError as exc:
        print(f"錯誤：{exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"錯誤：{exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"錯誤：{exc}", file=sys.stderr)
        return 1

    if args.md:
        try:
            target = _write_markdown(
                args.md, reporting.render_multi_comparison_report(comparison))
        except OSError as exc:
            print(f"錯誤：{exc}", file=sys.stderr)
            return 1
        print(f"已匯出：{target}")
    if args.json:
        print(json.dumps(_json_payload(comparison), ensure_ascii=False,
                         indent=2))
    elif not args.md:
        sys.stdout.write(reporting.render_multi_comparison_report(comparison))
    return 0


if __name__ == "__main__":  # pragma: no cover - exercised via subprocess
    raise SystemExit(main())
