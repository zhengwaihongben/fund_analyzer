# -*- coding: utf-8 -*-
"""Compare two persisted backtests in a shared base currency (B16 CLI).

Reads the production (or any explicit) database read-only, converts both runs
to ``--base-currency`` when needed, and prints the Markdown comparison.  With
``--json`` it prints one machine-readable object instead.

Exit codes: 0 success, 1 unknown run or missing FX (the message is actionable),
2 bad arguments or I/O.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fa.application import currency_comparison as service          # noqa: E402
from fa.reporting.currency_conversion import MissingFxError        # noqa: E402


def _json_payload(result: service.CurrencyComparison, *,
                  requested_base: str) -> dict[str, object]:
    basis = result.basis
    return {
        "ok": True,
        "base_currency": basis.base_currency if basis else requested_base,
        "same_currency": basis is None,
        "converted_currencies": list(result.converted_currencies),
        "warnings": list(result.comparison.warnings),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Compare two backtest runs in a shared base currency (B16)")
    parser.add_argument("--left", required=True, help="left backtest run_id")
    parser.add_argument("--right", required=True, help="right backtest run_id")
    parser.add_argument("--database", type=Path, required=True,
                        help="SQLite database (read-only)")
    parser.add_argument("--base-currency", default="CNY",
                        choices=("CNY", "USD", "CHF", "GBP"),
                        help="shared base currency (default CNY)")
    parser.add_argument("--md", type=Path, help="write the report here")
    parser.add_argument("--json", action="store_true",
                        help="print one JSON object instead of the report")
    parser.add_argument("--quiet", action="store_true",
                        help="do not print the Markdown report")
    args = parser.parse_args(argv)

    try:
        result = service.compare_runs_in_base(
            args.left, args.right, repository_path=args.database,
            base_currency=args.base_currency)
    except MissingFxError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except LookupError as exc:
        print(f"錯誤：{exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"錯誤：{exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"錯誤：{exc}", file=sys.stderr)
        return 2

    report = service.render_currency_comparison(result)
    if args.md is not None:
        args.md.parent.mkdir(parents=True, exist_ok=True)
        args.md.write_text(report, encoding="utf-8", newline="\r\n")
        print(f"已匯出：{args.md}")
    if args.json:
        print(json.dumps(_json_payload(result, requested_base=args.base_currency),
                         ensure_ascii=False))
        return 0
    print("compare_runs_in_base: OK")
    basis = result.basis
    print("base_currency=" + (basis.base_currency if basis
                              else args.base_currency))
    print("note=" + result.note)
    if not args.quiet:
        print(report, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
