# -*- coding: utf-8 -*-
"""板塊新聞 HTML 的降級狀態標示。

產業分類解析不到時，報告仍以 status == "ok" 產出（板塊改用持股名稱彙整），
但頁首要說清楚這是降級結果，不能讓讀者誤以為分類正常。這裡只驗 HTML 產生
函式的輸出，不碰網絡與真實資料庫。
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from fa.viz.news import generate_news_report_html


DEGRADED_WARNING = (
    "持倉沒有可解析的產業分類，本期改以持股名稱收集公司與政策相關報導，"
    "板塊區塊僅供參考。")
COVERAGE_WARNING = "產業分類覆蓋率為 0%，全部持倉都無法對應產業。"


class NewsHtmlDegradedStateTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.save_dir = Path(self._tmp.name)

    def _render(self, report: dict) -> str:
        path = generate_news_report_html("017436", self.save_dir, report)
        return path.read_text(encoding="utf-8")

    def _report(self, **overrides) -> dict:
        report = {
            "fund_code": "017436",
            "status": "ok",
            "coverage_ratio": 1.0,
            "warnings": [],
            "sectors": [],
        }
        report.update(overrides)
        return report

    def test_degraded_report_marks_category_unresolved(self):
        report = self._report(
            coverage_ratio=0.0,
            sector_resolution_degraded=True,
            warnings=[DEGRADED_WARNING, COVERAGE_WARNING],
            sectors=[{
                "sector": "未分類",
                "sector_source": "fallback",
                "weight": 1.0,
                "tickers": ["AAPL"],
                "items": [],
            }],
        )

        html_text = self._render(report)

        self.assertIn("已完成（產業分類未解析）", html_text)
        self.assertIn('class="status warn"', html_text)
        # 沿用既有警示色變數，沒有新增色系與版面結構
        self.assertIn(
            ".status.warn { color: var(--warn); background: var(--warn-bg); }",
            html_text)
        # 警告全文只留在既有的 warnings 區塊，不在狀態標籤重複堆疊
        self.assertEqual(html_text.count("板塊區塊僅供參考"), 1)

    def test_plain_report_keeps_original_status(self):
        html_text = self._render(self._report())

        self.assertIn('<span class="status">已完成</span>', html_text)
        self.assertNotIn("產業分類未解析", html_text)
        self.assertNotIn('class="status warn"', html_text)


class PromptQueriesGroupingTest(unittest.TestCase):
    """同一個 sector 被記錄多次時，查詢區塊只能出現一個群組。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.save_dir = Path(self._tmp.name)

    def _render_queries(self, queries: list) -> str:
        report = {
            "fund_code": "017436",
            "status": "ok",
            "coverage_ratio": 1.0,
            "warnings": [],
            "sectors": [],
            "prompts": {
                "model": "test-model",
                "calls": [{"label": "search", "messages": []}],
                "queries": queries,
            },
        }
        path = generate_news_report_html("017436", self.save_dir, report)
        return path.read_text(encoding="utf-8")

    def test_same_sector_entries_merge_into_one_group(self):
        html_text = self._render_queries([
            {"sector": "宏觀政策", "weight": 1.0,
             "queries": ["中國 最新政策 利率 關稅 產業政策 新聞"]},
            {"sector": "宏觀政策", "weight": 1.0,
             "queries": ["中國 經濟政策 最新消息"]},
        ])

        self.assertEqual(html_text.count("宏觀政策"), 1)
        self.assertEqual(html_text.count("權重 100.00%"), 1)
        self.assertIn("中國 最新政策 利率 關稅 產業政策 新聞", html_text)
        self.assertIn("中國 經濟政策 最新消息", html_text)
        self.assertEqual(html_text.count('class="query-group"'), 1)

    def test_different_sectors_stay_separate(self):
        html_text = self._render_queries([
            {"sector": "宏觀政策", "weight": 1.0, "queries": ["政策查詢"]},
            {"sector": "科技", "weight": 0.4, "queries": ["科技查詢"]},
        ])

        self.assertEqual(html_text.count('class="query-group"'), 2)
        self.assertEqual(html_text.count("宏觀政策"), 1)
        self.assertEqual(html_text.count("科技"), 2)  # 群組標題 + 查詢內文
        self.assertIn("權重 100.00%", html_text)
        self.assertIn("權重 40.00%", html_text)


if __name__ == "__main__":
    unittest.main()
