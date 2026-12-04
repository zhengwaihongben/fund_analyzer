# -*- coding: utf-8 -*-
"""大事回顧 HTML 渲染（純函式）。

只驗字串輸出：不連網、不讀資料庫，也不需要 Plotly 實際執行。排序是純前端
行為，這裡只確認頁面帶了排序所需的資料、可點欄頭與對應的 script。
"""
from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path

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


class RenderTests(unittest.TestCase):
    def test_renders_header_events_and_attribution(self):
        html_text = render_event_review_html(_report())

        self.assertIn("大事回顧", html_text)
        self.assertIn("淨值顯著波動事件與原因", html_text)
        self.assertIn("2025-01-02 ~ 2025-01-06 連續下跌 −9.20%", html_text)
        # attributed 事件的摘要與引用連結都要出現
        self.assertIn("市場擔憂政策收緊", html_text)
        self.assertIn('href="https://example.com/a"', html_text)
        self.assertIn("範例財經", html_text)
        # historical 事件只給數字提示
        self.assertIn("僅列出數字（AI 歸因只做最近 12 個月）", html_text)
        # 非 http(s) 的偽連結不得變成 href
        self.assertNotIn('href="javascript:alert(1)"', html_text)
        # 事件表與成本列
        self.assertIn("最大單日 −4.10%", html_text)
        self.assertIn("本次：搜尋 1 次、摘要 1 次、耗時 12.3 秒", html_text)
        self.assertIn("|z| ≥ 2.5σ（60 日）", html_text)

    def test_events_sorted_by_severity_desc(self):
        report = _report()
        report["events"] = list(reversed(report["events"]))
        html_text = render_event_review_html(report)
        table = html_text[html_text.index('class="event-head"'):]
        self.assertLess(table.index("2025-01-02 ~ 2025-01-06"),
                        table.index("2024-06-17 ~ 2024-06-18"))

    def test_empty_events_show_empty_state(self):
        html_text = render_event_review_html(_report(events=[]))
        self.assertIn("沒有超過門檻", html_text)

    def test_no_nav_status_uses_warn_capsule(self):
        html_text = render_event_review_html(
            _report(status="no_nav", series=[], events=[]))
        self.assertIn("無淨值資料", html_text)
        self.assertIn('class="status warn"', html_text)
        self.assertIn("沒有超過門檻", html_text)

    def test_malicious_summary_is_escaped(self):
        report = _report()
        report["events"] = [dict(report["events"][0],
                                 summary='<script>alert("x")</script> 下跌')]
        html_text = render_event_review_html(report)
        self.assertNotIn("<script>alert", html_text)
        self.assertIn("&lt;script&gt;alert", html_text)

    def test_no_evidence_event_shows_grey_notice(self):
        report = _report()
        report["events"] = [dict(report["events"][0],
                                 attribution_status="no_evidence", summary="")]
        html_text = render_event_review_html(report)
        self.assertIn("新聞視窗內未找到明確報導", html_text)
        self.assertIn('class="event-summary muted"', html_text)

    def test_write_event_review_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "012553_event_review.html"
            returned = write_event_review(target, _report())

            self.assertEqual(returned, target)
            text = target.read_text(encoding="utf-8")
            self.assertIn("大事回顧", text)
            self.assertIn('<meta charset="utf-8">', text)


class SortableTableTests(unittest.TestCase):
    """欄頭排序：資料屬性、可點欄頭、預設排序與前端 script。"""

    def setUp(self):
        self.html = render_event_review_html(_report())
        # 只看事件表，避開圖表 script 與 CSS 裡同名的字串
        self.head = self.html[self.html.index('<div class="event-head"'):
                              self.html.index('<div class="event-list"')]
        self.table = self.html[self.html.index('class="card events-card"'):]

    def test_01_rows_carry_sortable_data_attributes(self):
        self.assertIn('data-start="2025-01-02"', self.html)
        self.assertIn('data-end="2025-01-06"', self.html)
        self.assertIn('data-cum="-9.2000"', self.html)
        self.assertIn('data-days="3"', self.html)
        self.assertIn('data-severity="12.3000"', self.html)
        # 兩列都要有，排序才有東西可排
        self.assertEqual(self.html.count('class="event" data-start='), 2)

    def test_02_sortable_headers_are_buttons_with_aria_sort(self):
        for key in ("severity", "start", "cum", "days"):
            self.assertIn(f'data-sort-key="{key}"', self.head)
        self.assertIn('<button type="button" class="sort-btn"', self.head)
        # 只有四個可排序欄頭帶 aria-sort；事件區間／漲跌／持續預設 none
        self.assertEqual(len(re.findall(r'aria-sort="(?:ascending|descending|none)"',
                                        self.head)), 4)
        self.assertEqual(self.head.count('aria-sort="none"'), 3)

    def test_03_default_sort_is_severity_descending(self):
        self.assertEqual(self.head.count('aria-sort="descending"'), 1)
        severity = re.search(
            r'<span class="col-idx head-cell" role="columnheader" '
            r'aria-sort="(?P<sort>[a-z]+)"><button[^>]*'
            r'data-sort-key="severity"', self.head)
        self.assertIsNotNone(severity)
        self.assertEqual(severity.group("sort"), "descending")
        # 初始已標好方向，沒有 JS 也看得出是嚴重度排序
        self.assertIn('data-sort-key="severity" title="依嚴重度排序" '
                      'aria-label="依嚴重度排序">#', self.head)

    def test_04_sorting_script_is_embedded(self):
        self.assertIn("function sortBy(key)", self.html)
        self.assertIn('querySelectorAll("details.event")', self.html)
        self.assertIn("createDocumentFragment", self.html)
        # 重排後重新編號 #，不出現跳號
        self.assertIn('row.querySelector(".col-idx")', self.html)
        self.assertIn('setAttribute("aria-sort"', self.html)

    def test_05_hint_explains_sorting_and_expanding(self):
        self.assertIn("預設依嚴重度排序", self.html)
        self.assertIn("點欄頭", self.html)
        self.assertIn("由舊到新", self.html)
        self.assertIn("由跌到漲", self.html)
        self.assertIn("再點一次反向", self.html)
        self.assertIn("點列展開歸因", self.html)
        self.assertNotIn("依嚴重度排序，點擊任一列展開歸因", self.html)

    def test_06_numbering_matches_initial_order(self):
        self.assertIn('<span class="col-idx">1</span>', self.table)
        self.assertIn('<span class="col-idx">2</span>', self.table)
        first = self.table.index('<span class="col-idx">1</span>')
        self.assertLess(first, self.table.index("2025-01-02 ~ 2025-01-06"))

    def test_07_rows_keep_sort_data_in_degraded_states(self):
        report = _report()
        report["events"] = [dict(report["events"][1],
                                 attribution_status="no_evidence", summary="")]
        html_text = render_event_review_html(report)
        self.assertIn('data-start="2024-06-17"', html_text)
        self.assertIn('data-cum="4.1000"', html_text)
        self.assertIn('data-severity="6.4000"', html_text)
        self.assertIn("新聞視窗內未找到明確報導", html_text)
        self.assertIn('data-sort-key="start"', html_text)

    def test_08_empty_events_have_no_sort_ui(self):
        html_text = render_event_review_html(_report(events=[]))
        self.assertNotIn("data-sort-key", html_text)
        self.assertNotIn("function sortBy", html_text)


class ChartInteractivityTests(unittest.TestCase):
    """淨值走勢圖的互動設定：時間軸滑桿、拖曳平移、工具列與刻度密度。"""

    def setUp(self):
        self.html = render_event_review_html(_report())
        # 只看圖表那一段，避開 CSS 與事件表裡同名的字串
        self.chart = self.html[self.html.index('<section class="card chart-card"'):
                               self.html.index('<div class="event-head"')]

    def test_01_rangeslider_is_visible(self):
        self.assertIn('"rangeslider": {"visible": true', self.html)
        # 真的帶了粗細與邊框，才不會是看不見的預設值
        self.assertIn('"thickness": 0.08', self.html)
        self.assertIn('"bordercolor": "#e3e8ee"', self.html)

    def test_02_dragmode_enables_panning(self):
        self.assertIn('"dragmode": "pan"', self.html)
        # 雙擊還原全區間，不讓使用者卡在縮小後的時間窗
        self.assertIn('"doubleClick": "reset"', self.html)

    def test_03_modebar_is_shown_on_hover(self):
        self.assertNotIn('"displayModeBar": false', self.html)
        self.assertIn('"displayModeBar": "hover"', self.html)
        self.assertIn('"displaylogo": false', self.html)

    def test_04_modebar_buttons_are_curated(self):
        self.assertIn('"zoom2d"', self.html)
        self.assertIn('"pan2d"', self.html)
        self.assertIn('"resetScale2d"', self.html)
        self.assertIn('"toImage"', self.html)
        # 沒用到的預設鈕不要出現
        for unwanted in ("lasso2d", "select2d", "hoverClosestCartesian",
                         "toggleSpikelines"):
            self.assertNotIn(unwanted, self.html)

    def test_05_ticks_are_denser_and_numeric(self):
        self.assertIn('"nticks": 13', self.html)
        self.assertIn('"tickformatstops"', self.html)
        # 週／月／年三種粒度，且都是數字格式
        for fmt in ('"%Y-%m-%d"', '"%Y-%m"', '"%Y"'):
            self.assertIn(fmt, self.html)
        # 英文月份名（%b / %B）不得出現在刻度或 hover 格式裡
        self.assertNotIn("%b", self.html)
        self.assertNotIn("%B", self.html)
        self.assertIn('"hoverformat": "%Y-%m-%d"', self.html)

    def test_06_note_explains_dragging_and_reset(self):
        self.assertIn("色帶標示事件區間；滑過色帶上的點可看事件說明。", self.html)
        self.assertIn("拖動下方時間軸可縮放時間窗", self.html)
        self.assertIn("拖曳圖面可平移", self.html)
        self.assertIn("雙擊圖面或按工具列的還原鈕回到全區間", self.html)

    def test_07_event_bands_and_tooltip_markers_survive(self):
        self.assertIn('"type": "rect"', self.html)
        self.assertIn('"fillcolor": "rgba(192, 57, 43, 0.10)"', self.html)
        self.assertIn('"hovermode": "x unified"', self.html)
        # 透明 marker 的 hover 文案仍在（"<extra>" 已被轉成 \u003c 逃脫）
        self.assertIn('"%{hovertext}', self.html)

    def test_08_chart_absent_without_points(self):
        html_text = render_event_review_html(
            _report(status="no_nav", series=[], events=[]))
        self.assertNotIn("rangeslider", html_text)
        self.assertNotIn("dragmode", html_text)


if __name__ == "__main__":
    unittest.main()
