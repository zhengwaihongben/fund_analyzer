"""驗證腳本：對指定基金跑一次板塊新聞收集（與 GUI 的 _news_job 同路徑）。

用法（在 fund_analyzer 目錄或任何位置）：
    python scripts/news_report_smoke.py 012553 [--cache]

不帶 --cache 時會重新解析產業分類並使用搜尋快取；一次約 40 秒、會消耗
DeepSeek 額度（摘要呼叫）。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fa.data.holdings_service import load_holdings_view  # noqa: E402


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    use_cache = "--cache" in sys.argv
    code = args[0] if args else "012553"
    db_path = ROOT / "data" / "database" / "fund_analyzer.db"
    out_dir = ROOT / "output"

    view = load_holdings_view(code, out_dir / code, db_path=db_path)
    rows = list(getattr(view, "rows", ()) or ())
    print(f"holdings rows={len(rows)} date={getattr(view, 'holding_date', None)}")
    for r in rows:
        print(f"  {getattr(r, 'code', getattr(r, 'ticker', '?'))} "
              f"w={getattr(r, 'weight', None)} {getattr(r, 'name', '')}")

    from fa.analysis.news_report import build_news_report
    from fa.data.database.repository import Repository

    repo = Repository(db_path, allow_production=True)
    started = time.time()
    try:
        report = build_news_report(code, out_dir, view, repository=repo,
                                   use_cache=use_cache)
    finally:
        repo.close()
    elapsed = time.time() - started

    print(f"\nstatus={report.get('status')} elapsed={elapsed:.1f}s")
    print(f"degraded={report.get('sector_resolution_degraded')}")
    print(f"window={report.get('window_start')} .. {report.get('window_end')}")
    for sec in report.get("sectors") or []:
        print(f"  [{sec.get('sector')}] source={sec.get('sector_source')} "
              f"weight={sec.get('weight')} items={len(sec.get('items') or [])} "
              f"queries={len(sec.get('queries') or [])} "
              f"summary={bool(sec.get('summary_markdown') or sec.get('summary'))}")
    print(f"searches={len(report.get('searches') or [])}")
    print("warnings:")
    for w in report.get("warnings") or []:
        print(f"  - {w}")
    json_path = out_dir / f"{code}_news_report.json"
    html_path = out_dir / f"{code}_news_report.html"
    print("files:", json_path if json_path.exists() else None,
          html_path if html_path.exists() else None)
    print("validation:", json.dumps(report.get("validation") or {}, ensure_ascii=False))
    print("\nreport keys:", sorted(report.keys()))
    print(json.dumps({"status": report.get("status"),
                      "degraded": report.get("sector_resolution_degraded")},
                     ensure_ascii=False))
    return 0 if report.get("status") == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
