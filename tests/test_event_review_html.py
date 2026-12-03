# -*- coding: utf-8 -*-
"""大事回顧 HTML 渲染（純函式）。

只驗字串輸出：不連網、不讀資料庫，也不需要 Plotly 實際執行。
"""
from __future__ import annotations

import pytest

from fa.viz.event_review import render_event_review_html, write_event_review


def _report(**overrides) -> dict:
    report = {
        "status": "ok",
        "fund_code": "012553",
        "generated_at": "2026-12-03 23:30:00",
        "window_start": "2024-06-17",
        "window_end": "2026-12-03",
        "nav_days": 601,
        "detection": {
            "vol_window": 60,
            "z_threshold": 2.5,
            "gap_sessions": 5,
            "per_year": 8,
            "total_cap": 12,
            "min_cum_return": 1.5,
        },
        "series": [
            {"date": "2024-06-17", "nav": 0.5951, "return": 2.18},
            {"date": "2024-06-18", "nav": 0.6012, "return": 1.02},
            {"date": "2025-01-02", "nav": 0.5800, "return": -3.10},
            {"date": "2025-01-06", "nav": 0.5270, "return": -4.10},
            {"date": "2026-12-03", "nav": 0.7100, "return": 0.45},
        ],
        "events": [
            {
                "start": "2025-01-02",
                "end": "2025-01-06",
                "direction": -1,
                "cum_return": -9.2,
                "max_single": -4.1,
                "max_drawdown": -9.5,
                "days": 3,
                "severity": 12.3,
                "label": "2025-01-02 ~ 2025-01-06 連續下跌 −9.20%",
                "attribution_status": "attributed",
                "summary": "市場擔憂政策收緊，[相關報導](https://example.com/a) 指出贖回壓力。",
                "bullets": [
                    "監管消息拖累板塊，[原文](https://example.com/b) 提到成交量放大。",
                    "[壞連結](javascript:alert(1)) 應退成純文字。",
                ],
                "citations": [{
                    "title": "政策收緊憂慮升溫",
                    "url": "https://example.com/a",
                    "site_name": "範例財經",
                    "date": "2025-01-05",
                }],
                "queries": ["012553 淨值 下跌 原因"],
            },
            {
                "start": "2024-06-17",
                "end": "2024-06-18",
                "direction": 1,
                "cum_return": 4.1,
                "max_single": 2.2,
                "max_drawdown": -0.8,
                "days": 2,
                "severity": 6.4,
                "label": "2024-06-17 ~ 2024-06-18 連續上漲 +4.10%",
                "attribution_status": "historical",
                "summary": "",
                "bullets": [],
                "citations": [],
                "queries": [],
            },
        ],
        "warnings": ["2025 年春節前後淨值揭露有 3 個交易日缺口。"],
        "cost": {"searches": 1, "chats": 1, "elapsed": 12.3},
    }
    report.update(overrides)
    return report


def test_renders_header_events_and_attribution():
    html_text = render_event_review_html(_report())

    assert "大事回顧" in html_text
    assert "淨值顯著波動事件與原因" in html_text
    assert "2025-01-02 ~ 2025-01-06 連續下跌 −9.20%" in html_text
    # attributed 事件的摘要與引用連結都要出現
    assert "市場擔憂政策收緊" in html_text
    assert 'href="https://example.com/a"' in html_text
    assert "範例財經" in html_text
    # historical 事件只給數字提示
    assert "僅列出數字（AI 歸因只做最近 12 個月）" in html_text
    # 非 http(s) 的偽連結不得變成 href
    assert 'href="javascript:alert(1)"' not in html_text
    # 事件表與成本列
    assert "最大單日 −4.10%" in html_text
    assert "本次：搜尋 1 次、摘要 1 次、耗時 12.3 秒" in html_text
    assert "|z| ≥ 2.5σ（60 日）" in html_text


def test_events_sorted_by_severity_desc():
    report = _report()
    report["events"] = list(reversed(report["events"]))
    html_text = render_event_review_html(report)
    table = html_text[html_text.index('class="event-head"'):]
    assert table.index("2025-01-02 ~ 2025-01-06") < table.index(
        "2024-06-17 ~ 2024-06-18")


def test_empty_events_show_empty_state():
    html_text = render_event_review_html(_report(events=[]))
    assert "沒有超過門檻" in html_text


def test_no_nav_status_uses_warn_capsule():
    html_text = render_event_review_html(
        _report(status="no_nav", series=[], events=[]))
    assert "無淨值資料" in html_text
    assert 'class="status warn"' in html_text
    assert "沒有超過門檻" in html_text


def test_malicious_summary_is_escaped():
    report = _report()
    report["events"] = [dict(report["events"][0],
                             summary='<script>alert("x")</script> 下跌')]
    html_text = render_event_review_html(report)
    assert "<script>alert" not in html_text
    assert "&lt;script&gt;alert" in html_text


def test_no_evidence_event_shows_grey_notice():
    report = _report()
    report["events"] = [dict(report["events"][0],
                             attribution_status="no_evidence", summary="")]
    html_text = render_event_review_html(report)
    assert "新聞視窗內未找到明確報導" in html_text
    assert 'class="event-summary muted"' in html_text


def test_write_event_review_roundtrip(tmp_path):
    target = tmp_path / "012553_event_review.html"
    returned = write_event_review(target, _report())

    assert returned == target
    text = target.read_text(encoding="utf-8")
    assert "大事回顧" in text
    assert "<meta charset=\"utf-8\">" in text
