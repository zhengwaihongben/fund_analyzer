"""End-to-end smoke: build the event review (大事回顧) for one fund.

Usage:
    python scripts/event_review_smoke.py [fund_code]

Reads NAV/holdings from output/<code>/, searches news for the recent
12 months of events, writes <code>_event_review.json/.html and prints a
compact summary. Re-running reuses the news cache (no extra chat calls).
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> int:
    code = sys.argv[1].strip() if len(sys.argv) > 1 else "012553"
    out = ROOT / "output"
    db = ROOT / "data" / "database" / "fund_analyzer.db"

    from fa.analysis.event_attribution import build_event_review
    from fa.data.database.repository import Repository
    from fa.data.holdings_service import load_holdings_view

    view = load_holdings_view(code, out / code, db_path=db)
    rows = list(getattr(view, "rows", ()) or ())
    print(f"holdings rows={len(rows)} date={getattr(view, 'holding_date', None)}")
    repo = Repository(db, allow_production=True)
    started = time.monotonic()
    try:
        report = build_event_review(
            code, out, view, repository=repo, lookback_days=365,
            use_cache=True)
    finally:
        repo.close()

    print(json.dumps({k: report.get(k) for k in (
        "status", "fund_code", "window_start", "window_end", "nav_days")},
        ensure_ascii=False))
    events = report.get("events") or []
    print(f"events={len(events)} elapsed={time.monotonic() - started:.1f}s "
          f"cost={report.get('cost')}")
    for event in events:
        print(f"  {event.get('start')} ~ {event.get('end')} "
              f"{event.get('label')} | {event.get('attribution_status')} "
              f"| severity={event.get('severity')}")
        if event.get("summary"):
            print(f"      {event['summary']}")
    for warning in report.get("warnings") or ():
        print(f"  [warning] {warning}")
    html = out / f"{code}_event_review.html"
    print(f"html={html} exists={html.exists()}")
    return 0 if report.get("status") == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
