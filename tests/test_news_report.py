# -*- coding: utf-8 -*-
"""板塊新聞報告的單元測試。

全部使用假的 DeepSeek client、假的 repository 與假的產業解析，不碰網絡、
不讀寫真實資料庫。重點驗證：報告形狀、成本護欄、降級路徑、HTML 跳脫，以及
綜合報告與 pipeline 清理清單的整合。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
import pandas as pd

from fa.analysis import news_report
from fa.data.deepseek import DeepSeekUnavailableError
from fa.data.holdings_service import HoldingRow, HoldingsView
from fa.data.sectors import SectorMapping, SectorResolution
from fa.pipeline import analyze_fund
from fa.viz.master import generate_master_report
from fa.viz.news import generate_news_report_html


def strip_prompts_section(html_text: str) -> str:
    """去掉「本次調用 Prompt」區塊，只留下報告正文。

    Prompt 區塊刻意逐字顯示送出的原文（含模型可能誤用的破損網址與重複標題），
    因此「引用必須乾淨／標題只出現一次」這類斷言只能在正文區塊上做。
    """
    marker = '<section class="card prompts">'
    start = html_text.find(marker)
    if start < 0:
        return html_text
    end = html_text.find("</section>", start)
    if end < 0:
        return html_text
    return html_text[:start] + html_text[end + len("</section>"):]


def make_result(title: str, url: str, published: str = "2026-11-30",
                site: str = "Example News", snippet: str = "測試摘要") -> SimpleNamespace:
    return SimpleNamespace(title=title, url=url, snippet=snippet, summary="",
                           date=published, site_name=site)


def make_view() -> HoldingsView:
    rows = (
        HoldingRow(ticker="AAPL", name="Apple", weight=0.25),
        HoldingRow(ticker="MSFT", name="Microsoft", weight=0.15),
        HoldingRow(ticker="BABA", name="Alibaba", weight=0.10),
    )
    return HoldingsView(
        fund_code="017436",
        rows=rows,
        holdings_scope="top10",
        total_reported_weight=0.5,
        holding_date=date(2026, 9, 30),
        source="csv",
        status="ok",
    )


def make_resolution() -> SectorResolution:
    mappings = {
        "AAPL": SectorMapping("AAPL", "AAPL", "半導體", "Semiconductors", "yfinance", 0.9),
        "MSFT": SectorMapping("MSFT", "MSFT", "半導體", "Semiconductors", "yfinance", 0.9),
        "BABA": SectorMapping("BABA", "BABA", None, None, "unresolved", 0.0),
    }
    return SectorResolution(
        mappings=mappings,
        resolved_weight=0.4,
        unresolved_weight=0.1,
        total_weight=0.5,
        unresolved=("BABA",),
    )


def make_sector_module(resolution: SectorResolution | None = None) -> SimpleNamespace:
    resolution = resolution or make_resolution()
    return SimpleNamespace(
        resolve_sectors=mock.Mock(return_value=resolution),
        query_terms=lambda mapping: ["半導體 產業", "晶片 供應鏈"],
    )


def _header_date(html_text: str) -> str:
    match = re.search(
        r'持倉日期</span>\s*<span class="value">([^<]*)</span>', html_text)
    return match.group(1).strip() if match else ""


class FakeRepository:
    """只實作 news 相關方法的記憶體版本。"""

    def __init__(self):
        self.searches: dict[str, dict] = {}
        self.saved_searches: list[dict] = []
        self.reports: list[dict] = []

    def load_news_search(self, cache_key):
        return self.searches.get(cache_key)

    def save_news_search(self, record):
        stored = dict(record)
        self.saved_searches.append(stored)
        self.searches[stored["cache_key"]] = {
            "cache_key": stored["cache_key"],
            "result_json": stored["result_json"],
        }

    def save_news_report(self, record):
        self.reports.append(dict(record))


class FakeDeepSeek:
    """假的 DeepSeek client：記錄呼叫、可注入錯誤。"""

    def __init__(self, *, results=None, chat_text="這是板塊摘要。",
                 citations=None, search_error=None, chat_error=None):
        self.results = list(results or [])
        self.chat_text = chat_text
        self.citations = list(citations or [])
        self.search_error = search_error
        self.chat_error = chat_error
        self.search_calls: list[dict] = []
        self.chat_calls: list[dict] = []

    def api_key(self):
        return "test-key"

    def resolve_model(self, preferred=None, *, allow_network=True):
        return "deepseek-test"

    def search(self, query, *, count=10):
        self.search_calls.append({"query": query, "count": count})
        if self.search_error is not None:
            raise self.search_error
        return SimpleNamespace(results=tuple(self.results))

    def chat(self, messages, *, model, temperature=0.3, max_tokens=2000):
        self.chat_calls.append({
            "messages": messages,
            "model": model,
            "max_tokens": max_tokens,
        })
        if self.chat_error is not None:
            raise self.chat_error
        return SimpleNamespace(
            text=self.chat_text,
            citations=tuple(self.citations),
            usage={"prompt_tokens": 10, "completion_tokens": 5,
                   "total_tokens": 15},
            model=model,
        )


class EmptyFirstChatDeepSeek(FakeDeepSeek):
    """第一次 chat 回空字串，模擬 reasoning tokens 吃光 max_tokens。"""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._records: list[dict] = []

    def chat(self, messages, *, model, temperature=0.3, max_tokens=2000):
        self.chat_calls.append({"messages": messages, "model": model,
                                "max_tokens": max_tokens})
        self._records.append({"max_tokens": max_tokens})
        if len(self.chat_calls) == 1:
            return SimpleNamespace(
                text="", citations=(),
                usage={"prompt_tokens": 7, "completion_tokens": 3000,
                       "total_tokens": 3007},
                model=model,
            )
        return SimpleNamespace(
            text="這是重試後正常的板塊摘要，長度足以通過檢查。",
            citations=tuple(self.citations),
            usage={"prompt_tokens": 10, "completion_tokens": 5,
                   "total_tokens": 15},
            model=model,
        )


class AlwaysEmptyChatDeepSeek(FakeDeepSeek):
    """每次都回空字串：板塊層重試後仍空，整份報告應降級。"""

    def chat(self, messages, *, model, temperature=0.3, max_tokens=2000):
        self.chat_calls.append({"messages": messages, "model": model,
                                "max_tokens": max_tokens})
        return SimpleNamespace(
            text="", citations=(),
            usage={"prompt_tokens": 7, "completion_tokens": 3000,
                   "total_tokens": 3007},
            model=model,
        )


class LinkedChatDeepSeek(FakeDeepSeek):
    """模型只把來源寫成 Markdown 連結、不回傳 citations 標註。"""

    def chat(self, messages, *, model, temperature=0.3, max_tokens=2000):
        self.chat_calls.append({"messages": messages, "model": model,
                                "max_tokens": max_tokens})
        return SimpleNamespace(
            text="- 重點：[報導](https://example.com/a)；另有來路不明的 "
                 "[連結](https://evil.example/x)。",
            citations=(),
            usage={"prompt_tokens": 10, "completion_tokens": 5,
                   "total_tokens": 15},
            model=model,
        )


class MessyLinksChatDeepSeek(FakeDeepSeek):
    """模型把錨點、括號寫進網址，並重複同一標題。"""

    def chat(self, messages, *, model, temperature=0.3, max_tokens=2000):
        self.chat_calls.append({"messages": messages, "model": model,
                                "max_tokens": max_tokens})
        return SimpleNamespace(
            text="- 要點：[報導](https://example.com/a#1)；"
                 "[壞掉](http://aastocks.example/sc/(Z(@@x))；"
                 "[同樣標題 | SiteA](https://example.com/b)；"
                 "[同樣標題](https://example.com/c)；"
                 "另見 AASTOCKS 财经新闻 - 美股)/usq/quote/stock-news.aspx"
                 "?symbol=JNJ#1)",
            citations=(),
            usage={"prompt_tokens": 10, "completion_tokens": 5,
                   "total_tokens": 15},
            model=model,
        )


class RequestRecordingDeepSeek(FakeDeepSeek):
    """走 ``_request`` 路徑的假 client：記錄實際送出的請求 body。"""

    def __init__(self, *, text="這是板塊摘要，內容長度足以代表正常回覆。",
                 **kwargs):
        super().__init__(chat_text=text, **kwargs)
        self.request_bodies: list[dict] = []
        self._payload_text = text

    def _request(self, method, path, *, payload=None, timeout=None):
        self.request_bodies.append(
            {"method": method, "path": path, "payload": payload})
        return {
            "model": "deepseek-test",
            "choices": [{"message": {"content": self._payload_text}}],
            "usage": {"prompt_tokens": 11, "completion_tokens": 7,
                      "total_tokens": 18},
        }

    @staticmethod
    def _content_text(content):
        return content if isinstance(content, str) else ""

    @staticmethod
    def _collect_citations(payload):
        return ()


class NewsReportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.save_dir = self.tmp / "017436"
        self.save_dir.mkdir(parents=True)
        self.view = make_view()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _build(self, fake, *, repository=None, sector_module=None,
               use_cache=True):
        repository = repository if repository is not None else FakeRepository()
        sector_module = sector_module or make_sector_module()
        with mock.patch.object(news_report, "_load_deepseek", lambda: fake), \
                mock.patch.object(news_report, "_load_sectors",
                                  lambda: sector_module):
            report = news_report.build_news_report(
                "017436", self.save_dir, self.view,
                as_of=date(2026, 12, 1),
                repository=repository,
                use_cache=use_cache,
            )
        return report, repository

    def _base_report(self) -> dict:
        return {
            "run_id": "news-test",
            "fund_code": "017436",
            "holdings_date": None,
            "as_of": None,
            "window_start": "2026-11-24",
            "window_end": "2026-12-01",
            "model": "deepseek-test",
            "status": "ok",
            "coverage_ratio": 1.0,
            "sectors": [],
            "summary_markdown": "",
            "warnings": [],
            "cost": {"searches": 0, "chat_calls": 0, "prompt_tokens": 0,
                     "completion_tokens": 0, "total_tokens": 0},
            "created_at": "2026-12-01T12:00:00",
        }

    # -- 正常路徑 ---------------------------------------------------------
    def test_happy_path_writes_files_and_persists_rows(self):
        results = [
            make_result("晶片需求回升", "https://example.com/a", "2026-11-28"),
            make_result("供應鏈調整", "https://example.com/b", "2026-12-01"),
            make_result("重複報導", "https://example.com/a", "2026-11-29"),
            make_result("去年的舊聞", "https://example.com/old", "2026-01-01"),
        ]
        fake = FakeDeepSeek(results=results, citations=[
            {"url": "https://example.com/a", "title": "晶片需求回升",
             "cited_text": "需求回升"},
            {"url": "https://example.com/b", "title": "供應鏈調整",
             "cited_text": "供應鏈"},
        ])
        report, repo = self._build(fake)

        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["fund_code"], "017436")
        self.assertEqual(report["holdings_date"], "2026-09-30")
        self.assertEqual(report["as_of"], "2026-12-01")
        self.assertEqual(report["window_start"], "2026-11-24")
        self.assertEqual(report["window_end"], "2026-12-01")
        self.assertAlmostEqual(report["coverage_ratio"], 0.8, places=6)

        self.assertEqual(len(report["sectors"]), 1)
        sector = report["sectors"][0]
        self.assertEqual(sector["sector"], "半導體")
        self.assertAlmostEqual(sector["weight"], 0.4, places=6)
        self.assertEqual(sector["tickers"], ["AAPL", "MSFT"])
        # 有日期的報導由新到舊：b（12-01）在 a（11-28）前面。
        self.assertEqual([item["url"] for item in sector["items"]],
                         ["https://example.com/b", "https://example.com/a"])
        self.assertEqual(len(sector["citations"]), 2)
        self.assertEqual(sector["citations"][0]["url"], "https://example.com/a")

        self.assertEqual(report["cost"]["searches"], 2)
        self.assertEqual(report["cost"]["chat_calls"], 2)
        self.assertEqual(report["cost"]["total_tokens"], 30)

        json_path = self.save_dir / "017436_news_report.json"
        html_path = self.save_dir / "017436_news_report.html"
        self.assertTrue(json_path.exists())
        self.assertTrue(html_path.exists())
        raw_json = json_path.read_text(encoding="utf-8")
        self.assertIn("半導體", raw_json)  # ensure_ascii=False
        on_disk = json.loads(raw_json)
        self.assertEqual(on_disk["status"], "ok")
        self.assertEqual(on_disk["run_id"], report["run_id"])

        html_text = html_path.read_text(encoding="utf-8")
        self.assertIn("半導體", html_text)
        self.assertIn("https://example.com/a", html_text)

        self.assertEqual(len(repo.saved_searches), 2)
        self.assertTrue(all("cache_key" in row for row in repo.saved_searches))
        self.assertEqual(len(repo.reports), 1)
        report_row = repo.reports[0]
        self.assertEqual(report_row["prompt_version"], "sector-news-v1")
        self.assertEqual(report_row["status"], "ok")
        self.assertEqual(len(json.loads(report_row["search_ids_json"])), 2)

    def test_rerun_reuses_search_cache(self):
        results = [make_result("新聞一", "https://example.com/a")]
        fake = FakeDeepSeek(results=results)
        repo = FakeRepository()

        first, _ = self._build(fake, repository=repo)
        first_search_count = len(fake.search_calls)
        second, _ = self._build(fake, repository=repo)

        self.assertEqual(first_search_count, 2)
        self.assertEqual(len(fake.search_calls), first_search_count)
        self.assertEqual(second["cost"]["searches"], 0)
        self.assertEqual(second["status"], "ok")
        self.assertEqual(len(repo.saved_searches), 2)

    # -- 降級路徑 ---------------------------------------------------------
    def test_empty_search_results_degrade_per_sector(self):
        fake = FakeDeepSeek(results=[])
        report, _repo = self._build(fake)

        self.assertEqual(report["status"], "ok")
        self.assertEqual(fake.chat_calls, [])
        self.assertEqual(report["cost"]["chat_calls"], 0)
        sector = report["sectors"][0]
        self.assertEqual(sector["items"], [])
        self.assertIn("查無可用報導", sector["summary_markdown"])
        self.assertTrue(any("沒有可用報導" in w for w in report["warnings"]))
        self.assertTrue((self.save_dir / "017436_news_report.html").exists())

    def test_api_error_returns_unavailable_without_raising(self):
        fake = FakeDeepSeek(search_error=DeepSeekUnavailableError("boom"))
        report, repo = self._build(fake)

        self.assertEqual(report["status"], "unavailable")
        self.assertTrue(any("DeepSeek" in w for w in report["warnings"]))
        # 失敗路徑也要有 prompts 欄位，只是 calls 是空的。
        self.assertEqual(set(report["prompts"]),
                         {"model", "created_at", "calls", "queries"})
        self.assertEqual(report["prompts"]["calls"], [])
        self.assertFalse((self.save_dir / "017436_news_report.json").exists())
        self.assertFalse((self.save_dir / "017436_news_report.html").exists())
        self.assertEqual(repo.reports, [])

    def test_sector_resolution_failure_degrades_to_no_sectors(self):
        sector_module = SimpleNamespace(
            resolve_sectors=mock.Mock(side_effect=RuntimeError("no sectors")),
            query_terms=lambda mapping: [],
        )
        fake = FakeDeepSeek()
        report, repo = self._build(fake, sector_module=sector_module)

        self.assertEqual(report["status"], "no_sectors")
        self.assertEqual(fake.search_calls, [])
        self.assertFalse((self.save_dir / "017436_news_report.json").exists())
        self.assertEqual(repo.reports, [])

    def test_item_without_url_is_dropped_and_empty_citations_still_render(self):
        results = [
            make_result("有連結", "https://example.com/ok", "2026-11-30"),
            make_result("沒有連結", "", "2026-11-30"),
        ]
        fake = FakeDeepSeek(results=results, citations=[])
        report, _repo = self._build(fake)

        sector = report["sectors"][0]
        self.assertEqual([item["title"] for item in sector["items"]], ["有連結"])
        self.assertEqual(sector["citations"], [])
        html_path = self.save_dir / "017436_news_report.html"
        self.assertTrue(html_path.exists())
        self.assertIn("有連結", html_path.read_text(encoding="utf-8"))

    # -- 查詢與摘要重試 ---------------------------------------------------
    def test_queries_use_english_sector_and_top_holdings(self):
        fake = FakeDeepSeek(results=[make_result("x", "https://example.com/a")])
        self._build(fake)

        queries = [call["query"] for call in fake.search_calls]
        self.assertEqual(queries[0], "Apple Microsoft Semiconductor news")
        self.assertTrue(any("半導體" in query for query in queries[1:]))

    def test_sector_chat_retries_with_doubled_max_tokens_when_empty(self):
        fake = EmptyFirstChatDeepSeek(
            results=[make_result("x", "https://example.com/a")])
        report, _repo = self._build(fake)

        self.assertEqual(report["status"], "ok")
        tokens = [call["max_tokens"] for call in fake.chat_calls]
        self.assertEqual(tokens[:2], [2500, 5000])
        sector = report["sectors"][0]
        self.assertGreaterEqual(len(sector["summary_markdown"]), 10)
        # 板塊 2 次（2500→5000 重試）+ 整體 1 次
        self.assertEqual(report["cost"]["chat_calls"], 3)

    def test_all_empty_sector_summaries_degrade_instead_of_ok_placeholder(self):
        fake = AlwaysEmptyChatDeepSeek(
            results=[make_result("x", "https://example.com/a")])
        report, repo = self._build(fake)

        self.assertEqual(report["status"], "unavailable")
        self.assertEqual(report["cost"]["chat_calls"], 2)
        self.assertTrue(any("空內容" in w for w in report["warnings"]))
        self.assertFalse((self.save_dir / "017436_news_report.json").exists())
        self.assertEqual(repo.reports, [])

    def test_markdown_links_become_citations_and_foreign_links_dropped(self):
        fake = LinkedChatDeepSeek(
            results=[make_result("x", "https://example.com/a")])
        report, _repo = self._build(fake)

        citations = report["sectors"][0]["citations"]
        self.assertEqual([c["url"] for c in citations],
                         ["https://example.com/a"])
        self.assertEqual(citations[0]["title"], "報導")
        self.assertGreaterEqual(
            len(report["sectors"][0]["summary_markdown"]), 10)

    # -- 顯示瑕疵 ---------------------------------------------------------
    def test_header_prefers_holdings_date_then_as_of(self):
        base = self._base_report()

        with_holdings = generate_news_report_html(
            "017436", self.save_dir,
            dict(base, holdings_date="2026-09-30", as_of="2026-12-02"))
        value = _header_date(with_holdings.read_text(encoding="utf-8"))
        self.assertEqual(value, "2026-09-30")

        without_holdings = generate_news_report_html(
            "017436", self.save_dir,
            dict(base, holdings_date=None, as_of="2026-12-02"))
        value = _header_date(without_holdings.read_text(encoding="utf-8"))
        self.assertEqual(value, "2026-12-02")

        neither = generate_news_report_html(
            "017436", self.save_dir,
            dict(base, holdings_date=None, as_of=None))
        value = _header_date(neither.read_text(encoding="utf-8"))
        self.assertEqual(value, "—")

    def test_bad_citation_url_dropped_and_anchor_stripped(self):
        fake = MessyLinksChatDeepSeek(
            results=[make_result("x", "https://example.com/a"),
                     make_result("y", "https://example.com/b")])
        report, _repo = self._build(fake)

        urls = [c["url"] for c in report["sectors"][0]["citations"]]
        self.assertIn("https://example.com/a", urls)
        self.assertNotIn("http://aastocks.example/sc/(Z(@@x)", urls)
        self.assertFalse(any("aastocks.example" in url for url in urls))

        html_file = generate_news_report_html("017436", self.save_dir, report)
        html_text = html_file.read_text(encoding="utf-8")
        body = strip_prompts_section(html_text)
        self.assertNotIn("aastocks.example", body)
        self.assertNotIn("aspx?symbol=", body)
        self.assertIn('href="https://example.com/a"', body)
        # Prompt 區塊仍要保留原文（含模型自己產生的破損網址），供人工檢視。
        self.assertIn("aastocks.example", html_text)

    def test_duplicate_citation_titles_rendered_once(self):
        fake = MessyLinksChatDeepSeek(
            results=[make_result("x", "https://example.com/a"),
                     make_result("y", "https://example.com/b"),
                     make_result("z", "https://example.com/c")])
        report, _repo = self._build(fake)

        html_file = generate_news_report_html("017436", self.save_dir, report)
        html_text = html_file.read_text(encoding="utf-8")
        body = strip_prompts_section(html_text)
        citations_block = body.split("引用來源", 1)[1]
        self.assertEqual(citations_block.count("同樣標題"), 1)
        self.assertEqual(
            sum(1 for c in report["sectors"][0]["citations"]
                if "同樣標題" in c["title"]), 2)

    # -- HTML -------------------------------------------------------------
    def test_html_escapes_hostile_title(self):
        report = {
            "run_id": "abc123",
            "fund_code": "017436",
            "holdings_date": "2026-09-30",
            "as_of": "2026-12-01",
            "window_start": "2026-11-24",
            "window_end": "2026-12-01",
            "model": "deepseek-test",
            "status": "ok",
            "coverage_ratio": 1.0,
            "summary_markdown": "<script>alert('summary')</script>",
            "warnings": [],
            "created_at": "2026-12-01T12:00:00",
            "cost": {"searches": 1, "chat_calls": 1, "prompt_tokens": 1,
                     "completion_tokens": 1, "total_tokens": 2},
            "sectors": [{
                "sector": "半導體",
                "sector_source": "yfinance",
                "weight": 0.4,
                "tickers": ["AAPL"],
                "items": [{
                    "title": "<script>alert('title')</script>",
                    "url": "https://example.com/x",
                    "site_name": "<img src=x onerror=alert(1)>",
                    "date": "2026-11-30",
                    "snippet": "<b>摘要</b>",
                }],
                "summary_markdown": "要點 [來源](https://example.com/x)",
                "citations": [{
                    "url": "javascript:alert(1)",
                    "title": "<script>cite</script>",
                    "cited_text": "<script>text</script>",
                }],
            }],
        }
        path = generate_news_report_html("017436", self.save_dir, report)
        html_text = path.read_text(encoding="utf-8")

        self.assertNotIn("<script>alert", html_text)
        self.assertIn("&lt;script&gt;alert", html_text)
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;", html_text)
        self.assertNotIn('href="javascript:', html_text)
        self.assertIn('href="https://example.com/x"', html_text)
        self.assertIn("權重 40.00%", html_text)


    # -- 思考開關 / prompt dump -------------------------------------------
    def test_thinking_disabled_by_default(self):
        fake = RequestRecordingDeepSeek(
            results=[make_result("晶片需求回升", "https://example.com/a")])
        report, _repo = self._build(fake)

        self.assertEqual(report["status"], "ok")
        self.assertEqual(len(fake.request_bodies), 2)  # 板塊 + 整體
        for body in fake.request_bodies:
            self.assertEqual(body["method"], "POST")
            self.assertEqual(body["path"], "/v1/chat/completions")
            self.assertEqual(body["payload"]["thinking"],
                             {"type": "disabled"})
            self.assertEqual(body["payload"]["max_tokens"], 2500)
        self.assertEqual(fake.chat_calls, [])
        self.assertEqual(report["cost"]["chat_calls"], 2)

    def test_thinking_on_does_not_send_thinking_field(self):
        with mock.patch.dict(os.environ, {"FA_NEWS_THINKING": "on"}):
            fake = RequestRecordingDeepSeek(
                results=[make_result("晶片需求回升", "https://example.com/a")])
            report, _repo = self._build(fake)

        self.assertEqual(report["status"], "ok")
        # thinking=on 走一般 chat()，不經 _request，也不會多送 thinking 欄位。
        self.assertEqual(fake.request_bodies, [])
        self.assertEqual(len(fake.chat_calls), 2)
        for call in fake.chat_calls:
            self.assertNotIn("thinking", call)

    def test_debug_prompts_file_not_written_by_default(self):
        fake = FakeDeepSeek(
            results=[make_result("晶片需求回升", "https://example.com/a")])
        report, _repo = self._build(fake)

        # 報告本身一律帶 prompts，只是不另外寫檔。
        self.assertEqual([call["label"] for call in report["prompts"]["calls"]],
                         ["sector_chat:半導體", "overall_chat"])
        path = self.save_dir / "017436_news_report.prompts.json"
        self.assertFalse(path.exists())

    def test_prompts_in_report_dict_and_json(self):
        fake = FakeDeepSeek(
            results=[make_result("晶片需求回升", "https://example.com/a")])
        report, _repo = self._build(fake)

        prompts = report["prompts"]
        self.assertEqual(set(prompts),
                         {"model", "created_at", "calls", "queries"})
        self.assertEqual(prompts["model"], "deepseek-test")
        self.assertEqual(len(prompts["calls"]), 2)
        self.assertEqual([call["label"] for call in prompts["calls"]],
                         ["sector_chat:半導體", "overall_chat"])
        for call in prompts["calls"]:
            self.assertEqual([m["role"] for m in call["messages"]],
                             ["system", "user"])
            self.assertIn("https://example.com/a",
                          call["messages"][1]["content"])

        saved = json.loads(
            (self.save_dir / "017436_news_report.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["prompts"], prompts)

    def test_debug_prompts_file_written_when_enabled(self):
        with mock.patch.dict(os.environ, {"FA_NEWS_DEBUG_PROMPTS": "1"}):
            fake = RequestRecordingDeepSeek(
                results=[make_result("晶片需求回升", "https://example.com/a")])
            report, _repo = self._build(fake)

        self.assertEqual(report["status"], "ok")
        path = self.save_dir / "017436_news_report.prompts.json"
        self.assertTrue(path.exists())
        raw_text = path.read_text(encoding="utf-8")
        self.assertNotIn("test-key", raw_text)  # 不可寫入 API key
        data = json.loads(raw_text)

        # 除錯檔與報告內的 prompts 必須完全一致（同一份 as_dict()）。
        self.assertEqual(data, report["prompts"])
        self.assertEqual(data["model"], "deepseek-test")
        self.assertEqual([call["label"] for call in data["calls"]],
                         ["sector_chat:半導體", "overall_chat"])
        for call in data["calls"]:
            self.assertEqual(call["thinking"], "disabled")
            self.assertEqual(call["max_tokens"], 2500)
            self.assertEqual(len(call["messages"]), 2)
            self.assertEqual([m["role"] for m in call["messages"]],
                             ["system", "user"])
            self.assertIn("https://example.com/a",
                          call["messages"][1]["content"])
            self.assertIn("usage", call)
            self.assertIn("total_tokens", call["usage"])
        self.assertEqual(len(data["queries"]), 1)
        self.assertEqual(data["queries"][0]["sector"], "半導體")
        self.assertAlmostEqual(data["queries"][0]["weight"], 0.4)
        self.assertEqual(len(data["queries"][0]["queries"]), 2)


class MasterReportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_news_section_only_when_file_exists(self):
        first = generate_master_report("017436", self.tmp)
        first_text = first.read_text(encoding="utf-8")
        self.assertNotIn("板塊新聞", first_text)
        self.assertNotIn("_news_report.html", first_text)

        (self.tmp / "017436_news_report.html").write_text(
            "<html></html>", encoding="utf-8")
        second = generate_master_report("017436", self.tmp)
        second_text = second.read_text(encoding="utf-8")
        self.assertIn("板塊新聞", second_text)
        self.assertIn('src="017436_news_report.html"', second_text)


class UrlSanitisingTests(unittest.TestCase):
    """網址在進入流程時就清乾淨：去 fragment、丟非 http(s)。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.save_dir = self.tmp / "017436"
        self.save_dir.mkdir(parents=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _build(self, fake):
        with mock.patch.object(news_report, "_load_deepseek", lambda: fake), \
                mock.patch.object(news_report, "_load_sectors",
                                  lambda: make_sector_module()):
            report = news_report.build_news_report(
                "017436", self.save_dir, make_view(),
                as_of=date(2026, 12, 1),
                repository=FakeRepository(),
            )
        return report, None

    def test_sanitise_url_strips_fragment_and_trailing_punctuation(self):
        dirty = ("http://wdatacn.aastocks.com/sc/(Z(@@bfg1889))/usq/quote/"
                 "stock-news.aspx?symbol=JNJ#1")
        self.assertEqual(
            news_report._sanitise_url(dirty),
            "http://wdatacn.aastocks.com/sc/(Z(@@bfg1889))/usq/quote/"
            "stock-news.aspx?symbol=JNJ")
        self.assertEqual(
            news_report._sanitise_url("https://example.com/a#:~:text=漲價"),
            "https://example.com/a")
        self.assertEqual(
            news_report._sanitise_url(" https://example.com/b。，）) "),
            "https://example.com/b")

    def test_sanitise_url_rejects_non_http_and_empty(self):
        for value in ("javascript:alert(1)", "ftp://example.com/a", "", None,
                      "example.com/a"):
            self.assertEqual(news_report._sanitise_url(value), "")

    def test_build_strips_fragment_before_prompt_and_items(self):
        results = [
            make_result("JNJ 財報",
                        "http://wdatacn.aastocks.com/sc/(Z(@@x))/q.aspx?symbol=JNJ#1"),
            make_result("LLY 新聞",
                        "https://www.financecharts.com/stocks/LLY,JNJ/news#1"),
        ]
        fake = FakeDeepSeek(results=results)
        report, _ = self._build(fake)

        urls = [item["url"] for item in report["sectors"][0]["items"]]
        self.assertEqual(urls, [
            "http://wdatacn.aastocks.com/sc/(Z(@@x))/q.aspx?symbol=JNJ",
            "https://www.financecharts.com/stocks/LLY,JNJ/news",
        ])
        prompt = fake.chat_calls[0]["messages"][1]["content"]
        self.assertIn("q.aspx?symbol=JNJ", prompt)
        self.assertNotIn("#1", prompt)

    def test_non_http_results_are_dropped_but_report_still_renders(self):
        results = [
            make_result("惡意連結", "javascript:alert(1)"),
            make_result("正常新聞", "https://example.com/ok#2"),
        ]
        fake = FakeDeepSeek(results=results)
        report, _ = self._build(fake)

        urls = [item["url"] for item in report["sectors"][0]["items"]]
        self.assertEqual(urls, ["https://example.com/ok"])
        self.assertEqual(report["status"], "ok")
        self.assertTrue((self.save_dir / "017436_news_report.html").exists())


class ItemOrderingTests(unittest.TestCase):
    """沒有日期的報導降權、排到最後，且最多保留 2 筆。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.save_dir = self.tmp / "017436"
        self.save_dir.mkdir(parents=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _build(self, fake):
        with mock.patch.object(news_report, "_load_deepseek", lambda: fake), \
                mock.patch.object(news_report, "_load_sectors",
                                  lambda: make_sector_module()):
            return news_report.build_news_report(
                "017436", self.save_dir, make_view(),
                as_of=date(2026, 12, 1),
                repository=FakeRepository(),
            )

    def test_order_items_sorts_dated_desc_and_appends_undated(self):
        items = [
            {"url": "https://example.com/old", "date": "2026-11-25"},
            {"url": "https://example.com/undated-1", "date": ""},
            {"url": "https://example.com/new", "date": "2026-12-01"},
            {"url": "https://example.com/undated-2", "date": "未提供"},
        ]
        ordered, undated_count = news_report._order_items(items)
        self.assertEqual([item["url"] for item in ordered], [
            "https://example.com/new",
            "https://example.com/old",
            "https://example.com/undated-1",
            "https://example.com/undated-2",
        ])
        self.assertEqual(undated_count, 2)

    def test_undated_items_capped_at_two_and_warned_with_count(self):
        results = [
            make_result("舊聞", "https://example.com/d1", "2026-11-26"),
            make_result("新聞", "https://example.com/d2", "2026-12-01"),
            make_result("無日期一", "https://example.com/u1", ""),
            make_result("無日期二", "https://example.com/u2", "未提供"),
            make_result("無日期三", "https://example.com/u3", "unknown"),
        ]
        report = self._build(FakeDeepSeek(results=results))

        urls = [item["url"] for item in report["sectors"][0]["items"]]
        self.assertEqual(urls, [
            "https://example.com/d2",
            "https://example.com/d1",
            "https://example.com/u1",
            "https://example.com/u2",
        ])
        warning = next(
            text for text in report["warnings"] if "未標示日期" in text)
        self.assertIn("3 筆新聞未標示日期", warning)
        self.assertIn("最多保留 2 筆", warning)


class PipelineKeepTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.out_dir = self.tmp / "out"
        self.save_dir = self.out_dir / "017436"
        self.save_dir.mkdir(parents=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_prune_keeps_news_report_files(self):
        rng = np.random.default_rng(7)
        index = pd.bdate_range("2024-01-02", periods=120)
        nav = pd.DataFrame({
            "Date": index,
            "NAV": np.cumprod(1 + rng.normal(4e-4, 0.012, len(index))),
        })
        news_html = self.save_dir / "017436_news_report.html"
        news_json = self.save_dir / "017436_news_report.json"
        stale = self.save_dir / "017436_stale.html"
        for path in (news_html, news_json, stale):
            path.write_text("x", encoding="utf-8")

        def fake_fetch_nav(fund_code, save_dir, start_date=None):
            dst = Path(save_dir) / f"{fund_code}_daily_nav.csv"
            nav.to_csv(dst, index=False)
            return nav

        with mock.patch.multiple(
                "fa.pipeline",
                fetch_nav=mock.DEFAULT,
                fetch_aum=mock.DEFAULT,
                fetch_holdings=mock.DEFAULT,
                resolve_fund_mode=mock.DEFAULT,
                estimate_qdii_nav=mock.DEFAULT,
        ) as patched:
            patched["fetch_nav"].side_effect = fake_fetch_nav
            patched["fetch_aum"].return_value = (None, None)
            patched["fetch_holdings"].return_value = pd.DataFrame()
            patched["resolve_fund_mode"].return_value = (
                "standard", {"name": "測試基金", "type": "standard",
                             "source": "test"})
            patched["estimate_qdii_nav"].return_value = None
            summary = analyze_fund(
                "017436", base_output=self.out_dir,
                cfg={"benchmark": None, "db_path": str(self.tmp / "p.db")},
                use_cache=False)

        self.assertTrue(summary["success"], summary)
        self.assertTrue(news_html.exists())
        self.assertTrue(news_json.exists())
        self.assertFalse(stale.exists())


if __name__ == "__main__":
    unittest.main()
