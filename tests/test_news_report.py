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
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
import pandas as pd

from fa.analysis import news_report
from fa.data.deepseek import DeepSeekUnavailableError
from fa.data.holdings_service import HoldingRow, HoldingsView
from fa.data.sectors import SectorMapping, SectorResolution
from fa.llm.base import ChatResult, SearchResponse, UnsupportedCapability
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


def make_chat_result(*, text: str, model: str = "deepseek-test",
                     citations=(), usage=None) -> ChatResult:
    """建構真正的 :class:`fa.llm.base.ChatResult`（不再用 dict 相容層）。"""
    return ChatResult(
        text=text,
        model=model,
        citations=tuple(citations),
        usage=dict(usage or {"prompt_tokens": 10, "completion_tokens": 5,
                             "total_tokens": 15}),
        raw={},
    )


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
    """假產業模組：補上 v2 查詢需要的政策／技術詞與網域清單。

    ``_build_queries`` 會依個股市場挑官方網域（policy_sites）與技術媒體
    （tech_sites）；假模組少了這兩個函式，政策／技術查詢就不會有 site: 條件，
    測試也無法鎖定「政策軌道優先官方來源」這個行為。
    """
    resolution = resolution or make_resolution()
    return SimpleNamespace(
        resolve_sectors=mock.Mock(return_value=resolution),
        query_terms=lambda mapping: ["半導體 產業", "晶片 供應鏈"],
        market_of=lambda ticker: "us",
        policy_terms=lambda value: ["半導體 政策 補貼"],
        tech_terms=lambda value: ["先進製程 技術"],
        policy_sites=lambda market: ["sec.gov", "federalreserve.gov"],
        tech_sites=lambda: ["spectrum.ieee.org"],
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
    """假的 LLM client（符合 ``fa.llm.base.LLMClient`` 形狀）：記錄呼叫、可注入錯誤。

    回傳的是真的 :class:`~fa.llm.base.ChatResult` 與
    :class:`~fa.llm.base.SearchResponse`，所以生產程式碼不必再為測試留相容層。
    """

    provider_id = "deepseek"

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

    def search(self, query, *, count=10, need_content=False, timeout=None,
               **kwargs):
        self.search_calls.append({"query": query, "count": count})
        if self.search_error is not None:
            raise self.search_error
        return SearchResponse(query=query, results=tuple(self.results),
                              provider=self.provider_id)

    def chat(self, messages, *, model, temperature=0.3, max_tokens=2000,
             timeout=None, response_format=None, thinking=None):
        call = {
            "messages": messages,
            "model": model,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if thinking is not None:
            call["thinking"] = thinking
        self.chat_calls.append(call)
        if self.chat_error is not None:
            raise self.chat_error
        return make_chat_result(text=self.chat_text, model=model,
                                citations=tuple(self.citations))


class EmptyFirstChatDeepSeek(FakeDeepSeek):
    """第一次 chat 回空字串，模擬 reasoning tokens 吃光 max_tokens。"""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._records: list[dict] = []

    def chat(self, messages, *, model, temperature=0.3, max_tokens=2000,
             **kwargs):
        self.chat_calls.append({"messages": messages, "model": model,
                                "max_tokens": max_tokens})
        self._records.append({"max_tokens": max_tokens})
        if len(self.chat_calls) == 1:
            return make_chat_result(
                text="", citations=(),
                usage={"prompt_tokens": 7, "completion_tokens": 3000,
                       "total_tokens": 3007},
                model=model,
            )
        return make_chat_result(
            text="這是重試後正常的板塊摘要，長度足以通過檢查。",
            citations=tuple(self.citations),
            usage={"prompt_tokens": 10, "completion_tokens": 5,
                   "total_tokens": 15},
            model=model,
        )


class AlwaysEmptyChatDeepSeek(FakeDeepSeek):
    """每次都回空字串：板塊層重試後仍空，整份報告應降級。"""

    def chat(self, messages, *, model, temperature=0.3, max_tokens=2000,
             **kwargs):
        self.chat_calls.append({"messages": messages, "model": model,
                                "max_tokens": max_tokens})
        return make_chat_result(
            text="", citations=(),
            usage={"prompt_tokens": 7, "completion_tokens": 3000,
                   "total_tokens": 3007},
            model=model,
        )


class LinkedChatDeepSeek(FakeDeepSeek):
    """模型只把來源寫成 Markdown 連結、不回傳 citations 標註。"""

    def chat(self, messages, *, model, temperature=0.3, max_tokens=2000,
             **kwargs):
        self.chat_calls.append({"messages": messages, "model": model,
                                "max_tokens": max_tokens})
        return make_chat_result(
            text="- 重點：[報導](https://example.com/a)；另有來路不明的 "
                 "[連結](https://evil.example/x)。",
            citations=(),
            usage={"prompt_tokens": 10, "completion_tokens": 5,
                   "total_tokens": 15},
            model=model,
        )


class MessyLinksChatDeepSeek(FakeDeepSeek):
    """模型把錨點、括號寫進網址，並重複同一標題。"""

    def chat(self, messages, *, model, temperature=0.3, max_tokens=2000,
             **kwargs):
        self.chat_calls.append({"messages": messages, "model": model,
                                "max_tokens": max_tokens})
        return make_chat_result(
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


class UnlinkedSectorChatDeepSeek(FakeDeepSeek):
    """板塊摘要有一個沒帶連結的要點；整體摘要正常帶連結。"""

    def chat(self, messages, *, model, temperature=0.3, max_tokens=2000,
             **kwargs):
        self.chat_calls.append({"messages": messages, "model": model,
                                "max_tokens": max_tokens})
        if len(self.chat_calls) == 1:
            text = "- [公司] 半導體需求回升，但沒有標註來源。"
        else:
            text = "- [技術] 晶片焦點：[報導](https://example.com/a)"
        return make_chat_result(
            text=text,
            citations=(),
            usage={"prompt_tokens": 10, "completion_tokens": 5,
                   "total_tokens": 15},
            model=model,
        )


class MacroEmptyDeepSeek(FakeDeepSeek):
    """板塊查詢照常回結果，但宏觀政策的主查詢與備援查詢都刻意回空。"""

    _MACRO_MARKERS = ("最新政策 利率", "經濟政策 最新消息")

    def search(self, query, *, count=10, **kwargs):
        self.search_calls.append({"query": query, "count": count})
        if any(marker in query for marker in self._MACRO_MARKERS):
            return SimpleNamespace(results=())
        return SimpleNamespace(results=tuple(self.results))


class MacroUndatedPrimaryDeepSeek(FakeDeepSeek):
    """宏觀主查詢只回沒有日期的 PDF（現場狀況），備援查詢才回得出有日期的報導。"""

    def search(self, query, *, count=10, **kwargs):
        self.search_calls.append({"query": query, "count": count})
        if "最新政策 利率" in query:
            return SimpleNamespace(results=(
                make_result("政策研究報告", "https://ciis.example/report.pdf",
                            published=""),
            ))
        if "經濟政策 最新消息" in query:
            return SimpleNamespace(results=(
                make_result("Fed 維持利率不變", "https://example.com/fed",
                            "2026-11-29"),
            ))
        return SimpleNamespace(results=tuple(self.results))


class MissingKeyDeepSeek(FakeDeepSeek):
    """沒有 API key 的 client：build_news_report 應降級而不是拋錯。"""

    def api_key(self):
        raise RuntimeError("DEEPSEEK_API_KEY 未設定")


class RequestRecordingDeepSeek(FakeDeepSeek):
    """記錄 ``chat()`` 收到的參數（等同過去記錄送出的請求 body）。

    關閉思考時把整份 payload 記進 ``request_bodies``；沒關思考就不記，模擬
    「一般 chat() 呼叫、不多送 thinking 欄位」的兩種路徑。
    """

    def __init__(self, *, text="這是板塊摘要，內容長度足以代表正常回覆。",
                 **kwargs):
        super().__init__(chat_text=text, **kwargs)
        self.request_bodies: list[dict] = []

    def chat(self, messages, *, model, temperature=0.3, max_tokens=2000,
             timeout=None, response_format=None, thinking=None):
        call = {
            "method": "POST",
            "path": "/v1/chat/completions",
            "payload": {
                "model": model,
                "messages": messages,
                "temperature": temperature,
                "max_tokens": max_tokens,
            },
        }
        if thinking is not None:
            call["payload"]["thinking"] = thinking
            self.request_bodies.append(call)
        self.chat_calls.append({"messages": messages, "model": model,
                                "max_tokens": max_tokens})
        return make_chat_result(text=self.chat_text, model=model,
                                citations=tuple(self.citations))


class NewsReportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.save_dir = self.tmp / "017436"
        self.save_dir.mkdir(parents=True)
        self.view = make_view()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _build(self, fake, *, repository=None, sector_module=None,
               use_cache=True, max_sectors=5, view=None):
        repository = repository if repository is not None else FakeRepository()
        sector_module = sector_module or make_sector_module()
        with mock.patch.object(news_report, "_load_sectors",
                               lambda: sector_module):
            report = news_report.build_news_report(
                "017436", self.save_dir, view or self.view,
                as_of=date(2026, 12, 1),
                repository=repository,
                use_cache=use_cache,
                max_sectors=max_sectors,
                llm_client=fake,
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
        # window_days 預設由 7 放寬到 14（政策新聞實測多落在 1–3 週內），
        # 所以 12-01 往前 14 天是 11-17。
        self.assertEqual(report["window_start"], "2026-11-17")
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

        # 每個板塊改為 policy/technology/company 三條查詢，外加 1 條宏觀政策；
        # 假產業模組只有 1 個板塊，所以是 1*3 + 1 = 4 次搜尋（由板塊數推算）。
        expected_searches = len(report["sectors"]) * 3 + 1
        self.assertEqual(report["cost"]["searches"], expected_searches)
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

        self.assertEqual(len(repo.saved_searches), expected_searches)
        self.assertTrue(all("cache_key" in row for row in repo.saved_searches))
        self.assertEqual(len(repo.reports), 1)
        report_row = repo.reports[0]
        # PROMPT_VERSION 升到 v2：prompt 多了主題標籤、三段式整體摘要與宏觀資料。
        self.assertEqual(report_row["prompt_version"], "sector-news-v2")
        self.assertEqual(report_row["status"], "ok")
        self.assertEqual(
            len(json.loads(report_row["search_ids_json"])), expected_searches)

    def test_rerun_reuses_search_cache(self):
        results = [make_result("新聞一", "https://example.com/a")]
        fake = FakeDeepSeek(results=results)
        repo = FakeRepository()

        first, _ = self._build(fake, repository=repo)
        first_search_count = len(fake.search_calls)
        second, _ = self._build(fake, repository=repo)

        # 每個板塊改為 policy/technology/company 三條查詢，外加 1 條宏觀政策：
        # 板塊數（1）*3 + 1 = 4；第二輪全部命中快取，不再新增搜尋。
        self.assertEqual(first_search_count, len(first["sectors"]) * 3 + 1)
        self.assertEqual(len(fake.search_calls), first_search_count)
        self.assertEqual(second["cost"]["searches"], 0)
        self.assertEqual(second["status"], "ok")
        self.assertEqual(len(repo.saved_searches), first_search_count)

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

    def test_unresolved_sectors_degrade_to_holdings_bucket(self):
        resolution = SectorResolution(
            mappings={
                "AAPL": SectorMapping("AAPL", "AAPL", None, None, "unresolved", 0.0),
                "MSFT": SectorMapping("MSFT", "MSFT", None, None, "unresolved", 0.0),
                "BABA": SectorMapping("BABA", "BABA", None, None, "unresolved", 0.0),
            },
            resolved_weight=0.0,
            unresolved_weight=0.5,
            total_weight=0.5,
            unresolved=("AAPL", "MSFT", "BABA"),
        )
        sector_module = make_sector_module(resolution)
        fake = FakeDeepSeek(results=[
            make_result("Apple 監管消息", "https://example.com/a")])
        report, repo = self._build(fake, sector_module=sector_module)

        # 解析不出產業時報告仍要產生：status 不能是 GUI 當成失敗的 no_sectors。
        self.assertEqual(report["status"], "ok")
        self.assertTrue(report["sector_resolution_degraded"])
        self.assertAlmostEqual(report["coverage_ratio"], 0.0, places=6)
        self.assertEqual(len(report["sectors"]), 1)
        sector = report["sectors"][0]
        self.assertEqual(sector["sector"], "未分類")
        self.assertAlmostEqual(sector["weight"], 0.5, places=6)
        self.assertEqual(sector["tickers"], ["AAPL", "MSFT", "BABA"])
        # 查詢要以持股名稱／代碼為主詞，而不是「未分類 政策 監管」。
        queries = [call["query"] for call in fake.search_calls]
        self.assertTrue(queries)
        self.assertTrue(any("Apple" in query for query in queries))
        self.assertFalse(any("未分類" in query for query in queries))
        self.assertGreaterEqual(report["cost"]["searches"], 2)
        self.assertTrue(any("沒有可解析的產業分類" in text
                            for text in report["warnings"]))
        # 檔案仍要寫出（GUI 只認 status=ok 才會列出檔案）。
        self.assertTrue((self.save_dir / "017436_news_report.json").exists())
        self.assertTrue((self.save_dir / "017436_news_report.html").exists())
        self.assertEqual(repo.reports[0]["status"], "ok")

    def test_unresolved_sectors_without_holdings_still_produce_report(self):
        resolution = SectorResolution(
            mappings={}, resolved_weight=0.0, unresolved_weight=0.0,
            total_weight=0.0, unresolved=())
        view = HoldingsView(
            fund_code="017436", rows=(), holdings_scope="top10",
            total_reported_weight=0.0, holding_date=date(2026, 9, 30),
            source="csv", status="ok")
        fake = FakeDeepSeek(results=[
            make_result("政策消息", "https://example.com/a")])
        report, _repo = self._build(
            fake, sector_module=make_sector_module(resolution), view=view)

        # 連持股都讀不到：仍要產出報告，板塊區塊只留說明文字。
        self.assertEqual(report["status"], "ok")
        self.assertEqual(fake.chat_calls, [])
        self.assertEqual(len(report["sectors"]), 1)
        sector = report["sectors"][0]
        self.assertEqual(sector["sector"], "未分類")
        self.assertEqual(sector["items"], [])
        self.assertIn("無法解析產業", sector["summary_markdown"])
        self.assertTrue((self.save_dir / "017436_news_report.html").exists())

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
    def test_queries_use_three_tracks(self):
        fake = FakeDeepSeek(results=[make_result("x", "https://example.com/a")])
        self._build(fake)

        queries = [call["query"] for call in fake.search_calls]
        # 每個板塊固定 3 條查詢（policy → technology → company）＋ 1 條宏觀政策。
        self.assertEqual(len(queries), 4)
        policy_query, tech_query, company_query, macro_query = queries
        # 查詢改用「產業詞＋地區詞＋時效詞」的自然語言：地區詞（美股→美國）
        # 與時效詞（最新消息／最新進展）是召回率的主要來源。
        self.assertIn("政策", policy_query)
        self.assertIn("美國", policy_query)
        self.assertIn("最新消息", policy_query)
        self.assertIn("技術", tech_query)
        self.assertIn("美國", tech_query)
        self.assertIn("技術突破", tech_query)
        # company 軌道只放持股權重最大的 1 檔（原本 3 檔），避免整段被個股新聞吃滿。
        self.assertEqual(company_query, "Apple 美國 latest news")
        self.assertNotIn("Microsoft", company_query)
        # 三軌都不得再帶 site: —— (site:a OR site:b) 在 API 上實測回 0 筆。
        for query in (policy_query, tech_query, company_query):
            self.assertNotIn("site:", query)
        self.assertIn("最新政策 利率", macro_query)
        self.assertNotIn("site:", macro_query)

    def test_window_days_defaults_to_fourteen_days(self):
        # 政策新聞實測多落在 1–3 週內，7 天視窗常把唯一那幾筆也濾掉。
        # window_days 是 keyword-only 參數，預設值在 `__kwdefaults__`。
        kwdefaults = news_report.build_news_report.__kwdefaults__ or {}
        self.assertEqual(kwdefaults.get("window_days"), 14)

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

    # -- 百分比編碼網址不得被當成數字 ---------------------------------------
    _PERCENT_URL = (
        "https://hk.finance.yahoo.com/news/"
        "%E6%BB%AC%E6%B7%B1-%E6%BB%AC%E6%8C%87%E5%8D%8A%E6%97%A5%E5%BE%AE"
        "%E5%8D%87%E4%B8%8D%E8%B6%B3-%E9%BB%9E-%E6%91%A9%E7%88%BE%E7%B7%9A"
        "%E7%A8%8B%E6%8C%AB%E9%80%BE%E5%8D%8A%E6%88%90-%E5%8C%96%E5%B7%A5"
        "%E8%82%A1%E6%8F%9A-035528392.html")

    def test_percent_encoded_link_url_is_not_scanned_as_numbers(self):
        fake = FakeDeepSeek(
            results=[make_result("《滬深》滬指半日微升不足一點",
                                 self._PERCENT_URL,
                                 snippet="滬指半日微升 0.3%，化工股造好")],
            chat_text=(f"- 港股焦點：[《滬深》滬指半日微升 0.3%]"
                       f"({self._PERCENT_URL})"),
        )
        report, _repo = self._build(fake)

        # 網址裡的 %E6/%80/%82… 不是摘要的主張：全部有據，檢查要通過。
        self.assertEqual(report["validation"]["unsupported_numbers"], [])
        self.assertEqual(report["validation"]["unknown_links_removed"], 0)
        self.assertEqual(report["validation"]["unlinked_bullets"], 0)
        self.assertIs(report["validation"]["ok"], True)

    def test_percent_encoded_url_does_not_hide_real_unsupported_number(self):
        fake = FakeDeepSeek(
            results=[make_result("《滬深》滬指半日微升不足一點",
                                 self._PERCENT_URL,
                                 snippet="滬指半日微升 0.3%，化工股造好")],
            chat_text=(f"- 港股焦點：[《滬深》滬指半日微升 0.3%]"
                       f"({self._PERCENT_URL})，全年成長 42%。"),
        )
        report, _repo = self._build(fake)

        # 忽略網址不等於放過所有百分比：來源沒寫的 42% 仍要抓出來。
        self.assertEqual(report["validation"]["unsupported_numbers"], ["42%"])
        self.assertIs(report["validation"]["ok"], False)

    def test_unlinked_bullet_is_warning_not_validation_failure(self):
        fake = UnlinkedSectorChatDeepSeek(
            results=[make_result("晶片需求回升", "https://example.com/a")])
        report, _repo = self._build(fake)

        # 要點沒帶連結是格式缺漏：照樣算進 unlinked_bullets、照樣提醒，但
        # 不能讓整份報告的 ok 變成 false（幻覺才由未知連結／數字檢查攔）。
        self.assertEqual(report["validation"]["unlinked_bullets"], 1)
        self.assertIs(report["validation"]["ok"], True)
        self.assertTrue(any("1 個要點沒有標註來源連結" in text
                            for text in report["warnings"]))

    def test_anchor_text_numbers_are_still_verified(self):
        fake = FakeDeepSeek(
            results=[make_result("《滬深》滬指半日微升不足一點",
                                 self._PERCENT_URL,
                                 snippet="滬指半日微升，化工股造好")],
            chat_text=(f"- 港股焦點：[滬指漲 13%，成交額增 3%]"
                       f"({self._PERCENT_URL})"),
        )
        report, _repo = self._build(fake)

        # 錨文字是模型自己寫的句子，仍然要核對；13% 與「3%」都不在來源裡，
        # 後者不套用「小整數視為雜訊」的豁免（那條豁免只給散落在正文的短數字）。
        self.assertIn("13%", report["validation"]["unsupported_numbers"])
        self.assertIn("3%", report["validation"]["unsupported_numbers"])
        self.assertIs(report["validation"]["ok"], False)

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
        # 防幻覺檢查會把不在來源白名單的連結剝掉，破損網址正是被剝掉的對象。
        self.assertGreaterEqual(
            report["validation"]["unknown_links_removed"], 1)
        # 未知連結是真的幻覺訊號，ok 仍必須是 false。
        self.assertIs(report["validation"]["ok"], False)

        html_file = generate_news_report_html("017436", self.save_dir, report)
        html_text = html_file.read_text(encoding="utf-8")
        body = strip_prompts_section(html_text)
        self.assertNotIn("aastocks.example", body)
        self.assertNotIn("aspx?symbol=", body)
        self.assertIn('href="https://example.com/a"', body)
        # Prompt 區塊記錄的是「送出的請求」：板塊 prompt 只有搜尋結果的原始 url，
        # 整體 prompt 用的是已清洗的板塊摘要，故破損網址整份 HTML 都不會出現。
        self.assertNotIn("aastocks.example", html_text)

    def test_company_quota_keeps_two_items_and_dedupes_rendered_title(self):
        # 每個板塊 company 類最多 2 筆：第 3 筆不會進 items，其連結也會被剝掉；
        # 存活的 2 筆同標題在「引用來源」只渲染一次（_dedupe_citations 依標題去重）。
        fake = FakeDeepSeek(
            results=[make_result("x", "https://example.com/a"),
                     make_result("y", "https://example.com/b"),
                     make_result("z", "https://example.com/c")],
            chat_text=("- [公司] 第一則：[同樣標題](https://example.com/a)\n"
                       "- [公司] 第二則：[同樣標題](https://example.com/b)\n"
                       "- [公司] 第三則：[同樣標題](https://example.com/c)"),
        )
        report, _repo = self._build(fake)

        sector = report["sectors"][0]
        self.assertEqual([item["topic"] for item in sector["items"]],
                         ["company", "company"])
        self.assertEqual([item["url"] for item in sector["items"]],
                         ["https://example.com/a", "https://example.com/b"])
        self.assertEqual(len(sector["citations"]), 2)
        # 第 3 筆的連結不在白名單，會被剝成純文字並計數。
        self.assertGreaterEqual(
            report["validation"]["unknown_links_removed"], 1)

        html_file = generate_news_report_html("017436", self.save_dir, report)
        html_text = html_file.read_text(encoding="utf-8")
        body = strip_prompts_section(html_text)
        citations_block = body.split("引用來源", 1)[1]
        self.assertEqual(citations_block.count("同樣標題"), 1)
        self.assertIn('href="https://example.com/a"', citations_block)
        # 被 company 配額擋掉的第 3 筆，板塊卡片與引用來源都不該再出現它的網址
        # （宏觀區塊是另一輪搜尋的獨立結果，仍可能列出同一則報導）。
        sector_block = body.split('<section class="card sector">', 1)[1]
        self.assertNotIn("https://example.com/c", sector_block)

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
        # 兩次 chat 都經過同一個 client，只是關閉思考時多帶 thinking 欄位。
        self.assertEqual(len(fake.chat_calls), 2)
        self.assertEqual(report["cost"]["chat_calls"], 2)

    def test_thinking_on_does_not_send_thinking_field(self):
        with mock.patch.dict(os.environ, {"FA_NEWS_THINKING": "on"}):
            fake = RequestRecordingDeepSeek(
                results=[make_result("晶片需求回升", "https://example.com/a")])
            report, _repo = self._build(fake)

        self.assertEqual(report["status"], "ok")
        # thinking=on 時不帶 thinking 欄位，chat() 收到的參數裡不該出現它。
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
        # v2 每板塊 3 條查詢（policy/technology/company）＋ 宏觀政策 1 條，
        # 所以除錯檔要留下 2 筆查詢紀錄。
        self.assertEqual(len(data["queries"]), 2)
        self.assertEqual(data["queries"][0]["sector"], "半導體")
        self.assertAlmostEqual(data["queries"][0]["weight"], 0.4)
        self.assertEqual(len(data["queries"][0]["queries"]), 3)
        self.assertEqual(data["queries"][1]["sector"], "宏觀政策")
        self.assertEqual(len(data["queries"][1]["queries"]), 1)

    # -- 主題分布與宏觀政策 -----------------------------------------------
    def test_topics_counts_and_by_sector_shape(self):
        results = [
            make_result("晶片需求回升", "https://example.com/a", "2026-11-28"),
            make_result("供應鏈調整", "https://example.com/b", "2026-12-01"),
        ]
        report, _repo = self._build(FakeDeepSeek(results=results))

        topics = report["topics"]
        # 四個固定類別都要有鍵，且總數等於所有板塊 items 的總和。
        self.assertEqual(list(topics["counts"]), list(news_report.TOPIC_ORDER))
        total_items = sum(len(sector["items"]) for sector in report["sectors"])
        self.assertEqual(sum(topics["counts"].values()), total_items)
        self.assertEqual(total_items, 2)
        # by_sector 的順序必須跟報告中的板塊順序一致。
        self.assertEqual([entry["sector"] for entry in topics["by_sector"]],
                         [sector["sector"] for sector in report["sectors"]])
        self.assertEqual(topics["by_sector"][0]["counts"], topics["counts"])
        self.assertAlmostEqual(topics["by_sector"][0]["weight"],
                               report["sectors"][0]["weight"], places=6)

    def test_macro_section_collected_after_sectors(self):
        results = [
            make_result("利率決策", "https://example.com/a", "2026-11-28"),
            make_result("供應鏈調整", "https://example.com/b", "2026-12-01"),
        ]
        report, _repo = self._build(FakeDeepSeek(results=results))

        macro = report["macro"]
        self.assertIsInstance(macro["items"], list)
        self.assertEqual(len(macro["items"]), 2)
        # 宏觀區塊只做一輪搜尋、不呼叫 chat，所以沒有摘要與引用。
        self.assertEqual(macro["summary_markdown"], "")
        self.assertEqual(macro["citations"], [])
        # 3 條板塊查詢（1 個板塊）＋ 1 條宏觀政策查詢。
        self.assertEqual(report["cost"]["searches"],
                         len(report["sectors"]) * 3 + 1)

    def test_empty_macro_search_adds_warning(self):
        fake = MacroEmptyDeepSeek(
            results=[make_result("晶片需求回升", "https://example.com/a")])
        report, _repo = self._build(fake)

        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["macro"]["items"], [])
        self.assertTrue(any("本期沒有取得宏觀政策類報導" in text
                            for text in report["warnings"]))
        # 主查詢與備援查詢都空：備援只補一次，不會無限重試。
        fallbacks = [call["query"] for call in fake.search_calls
                     if "經濟政策 最新消息" in call["query"]]
        self.assertEqual(len(fallbacks), 1)

    def test_macro_query_prefers_recent_news(self):
        fake = FakeDeepSeek(
            results=[make_result("利率決策", "https://example.com/a")])
        report, _repo = self._build(fake)

        self.assertEqual(len(report["macro"]["items"]), 1)
        macro_queries = [call["query"] for call in fake.search_calls
                         if "最新政策 利率" in call["query"]]
        self.assertEqual(len(macro_queries), 1)
        # 主查詢要帶時效詞，否則回來的全是沒有日期的 PDF／研究報告。
        self.assertIn("新聞", macro_queries[0])
        self.assertNotIn("site:", macro_queries[0])
        for call in fake.search_calls:
            self.assertLessEqual(len(call["query"]),
                                 news_report.QUERY_MAX_CHARS)

    def test_macro_falls_back_when_primary_has_only_undated_items(self):
        # 現場狀況：主查詢 8 筆全是 PDF、一筆日期都沒有 → 補一次備援查詢。
        fake = MacroUndatedPrimaryDeepSeek(
            results=[make_result("晶片需求回升", "https://example.com/c0")])
        report, _repo = self._build(fake)

        self.assertEqual([item["title"] for item in report["macro"]["items"]],
                         ["Fed 維持利率不變"])
        fallbacks = [call["query"] for call in fake.search_calls
                     if "經濟政策 最新消息" in call["query"]]
        self.assertEqual(len(fallbacks), 1)
        self.assertFalse(any("本期沒有取得宏觀政策類報導" in text
                             for text in report["warnings"]))

    def test_macro_drops_undated_items(self):
        # 沒日期的 PDF／舊文若進宏觀區塊，會被讀者當成本期政策背景。
        results = [
            make_result("利率決策", "https://example.com/a", published=""),
            make_result("供應鏈調整", "https://example.com/b", "2026-12-01"),
        ]
        report, _repo = self._build(FakeDeepSeek(results=results))

        self.assertEqual([item["title"] for item in report["macro"]["items"]],
                         ["供應鏈調整"])

    # -- 提早返回仍要帶完整預設鍵 -----------------------------------------
    def test_missing_api_key_report_has_default_validation(self):
        fake = MissingKeyDeepSeek(
            results=[make_result("x", "https://example.com/a")])
        report, repo = self._build(fake)

        self.assertEqual(report["status"], "unavailable")
        self.assertEqual(repo.reports, [])
        # 沒有 API key 就提早返回，validation 仍是完整的預設值且 ok=True。
        self.assertEqual(report["validation"], {
            "unknown_links_removed": 0,
            "unsupported_numbers": [],
            "unlinked_bullets": 0,
            "ok": True,
        })
        self.assertEqual(list(report["topics"]["counts"]),
                         list(news_report.TOPIC_ORDER))
        self.assertEqual(report["topics"]["by_sector"], [])
        self.assertEqual(report["macro"],
                         {"items": [], "summary_markdown": "", "citations": []})

    def test_zero_max_sectors_report_has_default_validation(self):
        fake = FakeDeepSeek(results=[make_result("x", "https://example.com/a")])
        report, _repo = self._build(fake, max_sectors=0)

        self.assertEqual(report["status"], "no_sectors")
        self.assertEqual(fake.search_calls, [])
        self.assertTrue(any("max_sectors 為 0" in text
                            for text in report["warnings"]))
        self.assertEqual(report["validation"]["ok"], True)
        self.assertEqual(report["validation"]["unknown_links_removed"], 0)
        self.assertEqual(report["validation"]["unsupported_numbers"], [])
        self.assertEqual(report["validation"]["unlinked_bullets"], 0)
        self.assertEqual(report["macro"]["items"], [])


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
        with mock.patch.object(news_report, "_load_sectors",
                               lambda: make_sector_module()):
            report = news_report.build_news_report(
                "017436", self.save_dir, make_view(),
                as_of=date(2026, 12, 1),
                repository=FakeRepository(),
                llm_client=fake,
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
            # 標題原本是 "JNJ 財報"；本輪新增的聚合頁過濾會丟掉含「財報」的
            # 標題（個股總覽頁的典型字樣），改標題以維持「只測 fragment」的原意。
            make_result("JNJ 臨床試驗",
                        "http://wdatacn.aastocks.com/sc/(Z(@@x))/q.aspx?symbol=JNJ#1"),
            make_result("LLY 新聞",
                        "https://www.financecharts.com/news/LLY-JNJ#1"),
        ]
        fake = FakeDeepSeek(results=results)
        report, _ = self._build(fake)

        urls = [item["url"] for item in report["sectors"][0]["items"]]
        self.assertEqual(urls, [
            "http://wdatacn.aastocks.com/sc/(Z(@@x))/q.aspx?symbol=JNJ",
            "https://www.financecharts.com/news/LLY-JNJ",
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
        with mock.patch.object(news_report, "_load_sectors",
                               lambda: make_sector_module()):
            return news_report.build_news_report(
                "017436", self.save_dir, make_view(),
                as_of=date(2026, 12, 1),
                repository=FakeRepository(),
                llm_client=fake,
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
        # 主題刻意混搭：若全是 company，MAX_COMPANY_ITEMS=2 的配額會先砍掉
        # 無日期報導，就看不到 MAX_UNDATED_ITEMS=2 這個上限本身的效果。
        results = [
            make_result("政策 補貼 舊聞", "https://example.com/d1", "2026-11-26"),
            make_result("技術 突破 新聞", "https://example.com/d2", "2026-12-01"),
            make_result("政策 補貼 無日期一", "https://example.com/u1", ""),
            make_result("技術 突破 無日期二", "https://example.com/u2", "未提供"),
            # 原本是 "公司 財報 無日期三"；「財報」現在屬於聚合頁字樣，會在
            # 進入日期排序前就被丟掉，改標題才測得到 MAX_UNDATED_ITEMS=2。
            make_result("公司 訴訟 無日期三", "https://example.com/u3", "unknown"),
        ]
        report = self._build(FakeDeepSeek(results=results))

        urls = [item["url"] for item in report["sectors"][0]["items"]]
        # 有日期的由新到舊，無日期的排最後且只留 MAX_UNDATED_ITEMS=2 筆。
        self.assertEqual(urls, [
            "https://example.com/d2",
            "https://example.com/d1",
            "https://example.com/u1",
            "https://example.com/u2",
        ])
        self.assertEqual(len(urls), 4)  # 5 筆輸入，第 3 筆無日期被上限丟掉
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


class TopicClassificationTests(unittest.TestCase):
    """``_classify_topic``：先看來源網域，再看標題關鍵詞，最後才預設 company。"""

    def setUp(self):
        # 模組層快取會被其他測試的假產業模組影響，這裡強制用真的產業資料重建。
        self._saved_cache = news_report._DOMAIN_TOPIC_CACHE
        news_report._DOMAIN_TOPIC_CACHE = None

    def tearDown(self):
        news_report._DOMAIN_TOPIC_CACHE = self._saved_cache

    def test_official_domain_is_policy(self):
        topic = news_report._classify_topic({
            "url": "https://www.sec.gov/news/press-release",
            "title": "SEC 發布新規", "snippet": "",
        })
        # 官方監管機構網域一律算政策類，不看標題關鍵詞。
        self.assertEqual(topic, news_report.TOPIC_POLICY)

    def test_tech_media_domain_is_technology(self):
        topic = news_report._classify_topic({
            "url": "https://spectrum.ieee.org/chip-packaging",
            "title": "先進封裝", "snippet": "",
        })
        self.assertEqual(topic, news_report.TOPIC_TECHNOLOGY)

    def test_government_domains_are_policy(self):
        # 查詢不再用 site: 限定官方站，所以政府網域本身必須能判成政策類；
        # 這兩個站都不在 sectors.py 的站點表裡，只能靠網域後綴規則。
        for url in ("https://www.dea.gov/press-release/2026/12/x",
                    "https://www.congress.gov/bill/119th-congress/house-bill/1"):
            with self.subTest(url=url):
                topic = news_report._classify_topic({
                    "url": url, "title": "監管動態", "snippet": "",
                })
                self.assertEqual(topic, news_report.TOPIC_POLICY)

    def test_country_level_government_domains_are_policy(self):
        # 「gov 在二級」的國別政府網域（.gov.uk / .gov.cn / .go.jp）與
        # 歐盟、加拿大政府網域都要命中。
        for url in ("https://www.gov.uk/government/news/x",
                    "https://www.gov.cn/zhengce/x",
                    "https://www.meti.go.jp/press/x",
                    "https://ec.europa.eu/commission/presscorner/x",
                    "https://www.ic.gc.ca/eic/site/x.nsf/eng/home"):
            with self.subTest(url=url):
                self.assertEqual(
                    news_report._classify_topic({"url": url, "title": "監管動態",
                                                 "snippet": ""}),
                    news_report.TOPIC_POLICY)

    def test_press_release_title_from_media_is_company(self):
        # 標題出現 press release／investor 字樣＝公司自己發布，即使摘要提到政策。
        for title in ("Foo Announces Q3 Results (Press Release)",
                      "投資者關係：法說會公告",
                      "Bar Investor Day 2026"):
            with self.subTest(title=title):
                self.assertEqual(
                    news_report._classify_topic({
                        "url": "https://example.com/news/9",
                        "title": title, "snippet": "政策 監管",
                    }),
                    news_report.TOPIC_COMPANY)

    def test_supply_chain_keywords(self):
        topic = news_report._classify_topic({
            "url": "https://example.com/news/1",
            "title": "供應鏈 缺貨", "snippet": "",
        })
        self.assertEqual(topic, news_report.TOPIC_SUPPLY_CHAIN)

    def test_plain_earnings_story_defaults_to_company(self):
        topic = news_report._classify_topic({
            "url": "https://example.com/news/2",
            "title": "Q3 財報 淨利成長", "snippet": "營收優於預期",
        })
        self.assertEqual(topic, news_report.TOPIC_COMPANY)

    def test_missing_url_does_not_raise(self):
        # 搜尋結果沒有 url 時仍要能分類（退回關鍵詞／預設值），不得拋錯。
        self.assertEqual(
            news_report._classify_topic({"title": "財報"}),
            news_report.TOPIC_COMPANY)
        self.assertEqual(
            news_report._classify_topic({"url": None, "title": ""}),
            news_report.TOPIC_COMPANY)


class QueryTrackTests(unittest.TestCase):
    """``_build_queries``：三軌順序，且 company 軌道只帶 1 檔持股。"""

    def test_three_tracks_ordered_and_single_holding(self):
        bucket = news_report._SectorBucket(
            sector="半導體", sector_source="yfinance", weight=0.4,
            tickers=["AAPL", "MSFT", "BABA"],
            holdings=[("AAPL", "Apple", 0.25), ("MSFT", "Microsoft", 0.15),
                      ("BABA", "Alibaba", 0.10)],
        )
        queries = news_report._build_queries(
            bucket, date(2026, 11, 24), date(2026, 12, 1), make_sector_module())

        self.assertEqual([track for track, _ in queries],
                         ["policy", "technology", "company"])
        company_query = queries[2][1]
        self.assertIn("Apple", company_query)
        # 只放權重最大的一檔；其餘持股不進查詢（原本會帶 3 檔）。
        self.assertNotIn("Microsoft", company_query)
        self.assertNotIn("Alibaba", company_query)

    def test_unknown_market_omits_region_term_without_double_space(self):
        module = SimpleNamespace(
            policy_terms=lambda value: ["半導體 政策 補貼"],
            tech_terms=lambda value: ["先進製程 技術"],
            market_of=lambda ticker: "unknown",
        )
        bucket = news_report._SectorBucket(
            sector="半導體", sector_source="yfinance", weight=0.4,
            tickers=["AAPL"], holdings=[("AAPL", "Apple", 0.25)])
        queries = news_report._build_queries(
            bucket, date(2026, 11, 24), date(2026, 12, 1), module)

        self.assertEqual(queries[0][0], "policy")
        # 未知市場不猜地區詞：寧可少一個詞，也不要留雙空格或硬套美國。
        for _track, query in queries:
            self.assertNotIn("  ", query)
            self.assertNotIn("美國", query)
            self.assertNotIn("site:", query)
        self.assertEqual(queries[0][1], "半導體 政策 補貼 監管 最新消息")

    def test_cn_market_uses_chinese_region_term(self):
        module = SimpleNamespace(
            policy_terms=lambda value: ["半導體 政策 補貼"],
            tech_terms=lambda value: ["先進製程 技術"],
            market_of=lambda ticker: "cn",
        )
        bucket = news_report._SectorBucket(
            sector="半導體", sector_source="yfinance", weight=0.4,
            tickers=["600519"], holdings=[("600519", "", 0.25)])
        queries = dict(news_report._build_queries(
            bucket, date(2026, 11, 24), date(2026, 12, 1), module))

        self.assertIn("中國", queries[news_report.TOPIC_POLICY])
        self.assertIn("中國", queries[news_report.TOPIC_TECHNOLOGY])


class TopicQuotaTests(unittest.TestCase):
    """``_apply_topic_quota``：company 有獨立上限，其他類別不受影響。"""

    @staticmethod
    def _item(url: str, topic: str, published: str = "2026-12-01") -> dict:
        return {"url": url, "title": url, "date": published, "topic": topic}

    def test_company_capped_but_policy_and_technology_kept(self):
        items = ([self._item(f"https://example.com/c{i}", "company")
                  for i in range(4)]
                 + [self._item(f"https://example.com/p{i}", "policy")
                    for i in range(3)]
                 + [self._item("https://example.com/t0", "technology")])
        kept = news_report._apply_topic_quota(items)

        counts: dict[str, int] = {}
        for item in kept:
            counts[item["topic"]] = counts.get(item["topic"], 0) + 1
        # company 超過 MAX_COMPANY_ITEMS=2 的部分被裁掉，policy/technology 全留。
        self.assertEqual(counts["company"], news_report.MAX_COMPANY_ITEMS)
        self.assertEqual(counts["policy"], 3)
        self.assertEqual(counts["technology"], 1)
        self.assertLessEqual(len(kept), news_report.MAX_ITEMS_PER_SECTOR)

    def test_company_quota_does_not_drop_policy_items(self):
        items = ([self._item(f"https://example.com/c{i}", "company")
                  for i in range(8)]
                 + [self._item(f"https://example.com/p{i}", "policy")
                    for i in range(6)])
        kept = news_report._apply_topic_quota(items)

        self.assertEqual(
            sum(1 for item in kept if item["topic"] == "company"),
            news_report.MAX_COMPANY_ITEMS)
        self.assertEqual(
            sum(1 for item in kept if item["topic"] == "policy"), 6)

    def test_trim_over_limit_drops_company_before_policy(self):
        # 迴歸：2 company + 10 policy 超過上限時，必須先丟 company。
        # 這裡不能靠 company 配額擋（只砍到 2 筆，總數仍 12），一定會進
        # ``_trim_preferring``；若丟棄順序寫反，留下來的會是最舊的 policy
        # 被砍、company 全留——正是改版前的問題。
        items = ([self._item(f"https://example.com/c{i}", "company")
                  for i in range(2)]
                 + [self._item(f"https://example.com/p{i}", "policy")
                    for i in range(10)])
        kept = news_report._apply_topic_quota(items)

        kept_urls = [item["url"] for item in kept]
        self.assertEqual(len(kept), news_report.MAX_ITEMS_PER_SECTOR)
        self.assertLessEqual(
            sum(1 for item in kept if item["topic"] == "company"),
            news_report.MAX_COMPANY_ITEMS)
        for index in range(10):
            self.assertIn(f"https://example.com/p{index}", kept_urls)
        self.assertNotIn("https://example.com/c0", kept_urls)
        self.assertNotIn("https://example.com/c1", kept_urls)


class LinkStrippingTests(unittest.TestCase):
    """``_strip_unknown_links``：白名單連結保留，其餘剝成純文字並計數。"""

    def test_whitelisted_link_kept_and_others_unwrapped(self):
        markdown = (
            "- [甲](https://example.com/a) 與 [乙](https://evil.example/x)，"
            "裸網址 https://example.com/b 與 https://evil.example/y"
        )
        cleaned, removed = news_report._strip_unknown_links(
            markdown, {"https://example.com/a", "https://example.com/b"})

        self.assertIn("[甲](https://example.com/a)", cleaned)
        self.assertIn("https://example.com/b", cleaned)
        self.assertIn("乙", cleaned)  # 連結被剝掉，標題文字留下
        self.assertNotIn("evil.example", cleaned)
        # 1 個 Markdown 連結 + 1 個裸網址，共移除 2 個。
        self.assertEqual(removed, 2)

    def test_whitelist_matches_after_url_normalisation(self):
        cleaned, removed = news_report._strip_unknown_links(
            "- [報導](https://example.com/a#section)",
            {"https://www.example.com/a/"})

        # 正規化（去錨點、去 www.、去尾斜線）後仍算同一個網址，不應被剝掉。
        self.assertIn("[報導]", cleaned)
        self.assertIn("https://example.com/a", cleaned)
        self.assertEqual(removed, 0)


class NumberValidationTests(unittest.TestCase):
    """``_unsupported_numbers``：抓出沒有來源支撐的數字，但不誤報年份／小整數。"""

    def test_number_without_item_support_is_flagged(self):
        found = news_report._unsupported_numbers(
            "本季營收 4.5億 美元，較去年成長 20%。",
            [{"title": "公司財報", "snippet": "營收成長"}])
        self.assertIn("4.5億", found)
        self.assertIn("20%", found)

    def test_year_and_small_integers_are_not_flagged(self):
        found = news_report._unsupported_numbers(
            "2026 年市場規模 2026 億美元，較去年成長 3 倍。",
            [{"title": "t", "snippet": ""}])
        # 年份（1900–2100）與 10 以下的小整數視為雜訊，不算無支撐數字。
        self.assertEqual(found, [])

    def test_number_supported_by_item_corpus_is_not_flagged(self):
        found = news_report._unsupported_numbers(
            "營收 4.5億美元。",
            [{"title": "t", "snippet": "營收 4.5億美元"}])
        self.assertEqual(found, [])

    def test_latex_escaped_percent_in_source_is_supported(self):
        # 來源新聞用 LaTeX 形式排版百分比：摘要寫 55% 時不該被判成幻覺。
        found = news_report._unsupported_numbers(
            "First-in-Class 創新藥約佔總數 55%。",
            [{"title": "統計", "snippet": "創新藥約佔總數之 \\(55\\%\\)"}])
        self.assertEqual(found, [])

    def test_english_magnitude_in_source_supports_translated_number(self):
        # 來源英文 ``between $91 billion and $92 billion``，摘要合理翻成
        # 「910 億至 920 億美元」；量級換算後必須視為有據。
        found = news_report._unsupported_numbers(
            "上調全年營收指引至 910 億至 920 億美元。",
            [{"title": "t",
              "snippet": "raised its full-year 2026 revenue guidance to "
                         "between $91 billion and $92 billion"}])
        self.assertEqual(found, [])

    def test_decimal_magnitude_conversion_is_exact(self):
        # 62.5 million 必須精確等於 6250 萬；float 換算會差一點點。
        found = news_report._unsupported_numbers(
            "出貨量達 6250 萬台。",
            [{"title": "t", "snippet": "shipped 62.5 million units"}])
        self.assertEqual(found, [])

    def test_magnitude_mismatch_is_still_flagged(self):
        # 量級換算不能變成「只要是數字就放行」：999 億不在 91–92 billion 裡。
        found = news_report._unsupported_numbers(
            "營收 999 億。",
            [{"title": "t", "snippet": "between $91 billion and $92 billion"}])
        self.assertEqual(found, ["999億"])

    def test_units_without_magnitude_do_not_collide(self):
        # 沒有量級單位時維持原比對：4.5億 不能因為語料有 4.5萬 就過關。
        found = news_report._unsupported_numbers(
            "營收 4.5億。",
            [{"title": "t", "snippet": "營收 4.5萬"}])
        self.assertEqual(found, ["4.5億"])

    def test_percent_encoded_link_url_is_not_scanned_as_numbers(self):
        # 現場案例：Yahoo 新聞網址是百分比編碼中文，%E6/%80/%82 全被讀成
        # 「80%」這種百分比，導致 validation.ok 永遠是 false。
        url = ("https://hk.finance.yahoo.com/news/"
               "%E6%BB%AC%E6%B7%B1-%E6%BB%AC%E6%8C%87%E5%8D%8A%E6%97%A5"
               "-%E5%BE%AE%E5%8D%87-035528392.html")
        found = news_report._unsupported_numbers(
            f"- 港股焦點：[《滬深》滬指半日微升 0.3%]({url})",
            [{"title": "《滬深》滬指半日微升", "snippet": "滬指半日微升 0.3%"}])
        self.assertEqual(found, [])

    def test_bare_url_is_not_scanned_as_numbers(self):
        found = news_report._unsupported_numbers(
            "- 港股半日微升 0.3%，見 https://example.com/%E6%80%BB-80%25 說明",
            [{"title": "《滬深》滬指半日微升", "snippet": "滬指半日微升 0.3%"}])
        self.assertEqual(found, [])

    def test_number_inside_source_url_does_not_support_summary(self):
        # 來源側同理：網址裡的 42%（%25 是 % 的編碼）不是報導內容，
        # 不能拿來替摘要的「成長 42%」背書，否則真幻覺會被網址掩護。
        found = news_report._unsupported_numbers(
            "公司營收成長 42%。",
            [{"title": "t", "snippet": "詳見 https://example.com/a-42%25.html"}])
        self.assertEqual(found, ["42%"])

    def test_anchor_text_small_number_is_still_flagged(self):
        # 散落在正文的「3%」屬雜訊豁免；寫進連結錨文字就是明確主張，要核對。
        found = news_report._unsupported_numbers(
            "- [滬指漲 3%](https://example.com/a)",
            [{"title": "滬指微升", "snippet": "滬指半日微升"}])
        self.assertEqual(found, ["3%"])


class NoSiteFallbackDeepSeek(FakeDeepSeek):
    """三條板塊查詢全部落空；含「新聞」的查詢（板塊補跑、宏觀主查詢）才回結果。

    模擬現場狀況：官方部會站點對醫藥板塊幾乎沒有可用報導，不放寬查詢就整個
    板塊變成「查無報導」。補跑查詢是板塊裡唯一含「新聞」的那一條（政策詞＋政策
    新聞），用這個特徵把它和公司動態查詢區分開。
    """

    def search(self, query, *, count=10, **kwargs):
        self.search_calls.append({"query": query, "count": count})
        if "新聞" in query:
            return SimpleNamespace(results=tuple(self.results))
        return SimpleNamespace(results=())


class NewsQualityRegressionTests(unittest.TestCase):
    """本輪缺陷的回歸測試：聚合頁、錯欄位來源、ISO 日期、板塊權重誤報。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.save_dir = self.tmp / "017436"
        self.save_dir.mkdir(parents=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _build(self, fake, sector_module=None):
        with mock.patch.object(
                news_report, "_load_sectors",
                lambda: sector_module or make_sector_module()):
            return news_report.build_news_report(
                "017436", self.save_dir, make_view(),
                as_of=date(2026, 12, 1),
                repository=FakeRepository(),
                llm_client=fake,
            )

    def test_aggregator_page_is_dropped_from_items(self):
        # 實際留在報告裡的那筆垃圾：FinScope 的「个股概览」聚合頁。
        results = [
            make_result(
                "礼来(LLY)_个股概览_股票价格_实时行情_走势图_新闻资讯_股评_财报",
                "https://www.finscope.example/news/LLY",
                site="San Juan Basin Royalty Trust(SJT)"),
            make_result("禮來 III 期試驗達標", "https://example.com/real"),
        ]
        report = self._build(FakeDeepSeek(results=results))

        urls = [item["url"] for item in report["sectors"][0]["items"]]
        self.assertEqual(urls, ["https://example.com/real"])

    def test_item_source_is_host_and_date_is_iso_date_only(self):
        results = [make_result(
            "禮來 III 期試驗達標", "https://www.reuters.example/LLY?id=1",
            published="2026-12-02T16:00:00+00:00",
            site="San Juan Basin Royalty Trust(SJT)")]
        report = self._build(FakeDeepSeek(results=results))

        item = report["sectors"][0]["items"][0]
        # 來源改用網域（並去掉 www.），原始 site_name 只留在 *_raw 供除錯。
        self.assertEqual(item["site_name"], "reuters.example")
        self.assertEqual(item["site_name_raw"],
                         "San Juan Basin Royalty Trust(SJT)")
        # 頁面上要看到 YYYY-MM-DD，不是原始 ISO 時間戳（且不做時區換算）。
        self.assertEqual(item["date"], "2026-12-02")
        self.assertEqual(item["date_raw"], "2026-12-02T16:00:00+00:00")

    def test_empty_sector_falls_back_to_query_without_site_filter(self):
        results = [make_result("醫保 政策 新規", "https://example.com/hhs")]
        fake = NoSiteFallbackDeepSeek(results=results)
        report = self._build(fake)

        urls = [item["url"] for item in report["sectors"][0]["items"]]
        self.assertEqual(urls, ["https://example.com/hhs"])
        queries = [call["query"] for call in fake.search_calls]
        fallback = next(query for query in queries
                        if "政策" in query and "新聞" in query)
        # 補跑查詢必須是「政策詞＋政策 新聞」，不能再夾 site:。
        self.assertIn("政策", fallback)
        self.assertIn("新聞", fallback)
        self.assertNotIn("site:", fallback)
        # 3 條板塊查詢 + 1 條補跑 + 1 條宏觀；cost 要反映實際呼叫次數。
        self.assertEqual(report["cost"]["searches"], 5)


class AggregatorFilterTests(unittest.TestCase):
    """``_is_aggregator_item``：個股總覽／行情中心這類聚合頁一律丟棄。"""

    def test_simplified_aggregator_title_is_dropped(self):
        self.assertTrue(news_report._is_aggregator_item(
            "礼来(LLY)_个股概览_股票价格_实时行情_走势图_新闻资讯_股评_财报",
            "https://www.finscope.example/news/LLY"))

    def test_traditional_aggregator_title_is_dropped(self):
        self.assertTrue(news_report._is_aggregator_item(
            "台積電 個股概覽 行情中心", "https://example.com/a"))

    def test_quote_and_stock_paths_are_dropped(self):
        for url in ("https://example.com/quote/LLY",
                    "https://example.com/quotes/LLY?symbol=LLY",
                    "https://example.com/stock/LLY",
                    "https://example.com/stocks/LLY/news",
                    "https://example.com/company/LLY"):
            self.assertTrue(
                news_report._is_aggregator_item("禮來擴大試驗", url), url)

    def test_real_news_with_quote_in_the_middle_of_path_is_kept(self):
        # AASTOCKS 的新聞網址路徑中段就有 /quote/，用「包含」判斷會誤殺。
        self.assertFalse(news_report._is_aggregator_item(
            "禮來 III 期試驗達標",
            "http://wdatacn.aastocks.com/sc/(Z(@@x))/usq/quote/"
            "stock-news.aspx?symbol=JNJ"))


class DateNormalisationTests(unittest.TestCase):
    """``_normalise_item_date``：各種寫法都收斂成 YYYY-MM-DD。"""

    def test_iso_timestamp_is_reduced_to_date_without_timezone_shift(self):
        # 16:00Z 在台灣是隔天，但這裡刻意不做時區換算，只取日期部分。
        self.assertEqual(
            news_report._normalise_item_date("2026-12-02T16:00:00+00:00"),
            "2026-12-02")

    def test_slash_and_space_forms_are_normalised(self):
        self.assertEqual(news_report._normalise_item_date("2026/12/02"),
                         "2026-12-02")
        self.assertEqual(news_report._normalise_item_date("2026-12-02 08:00"),
                         "2026-12-02")

    def test_unparsable_values_become_empty_string(self):
        for value in ("", None, "未提供", "unknown", "最近"):
            self.assertEqual(news_report._normalise_item_date(value), "")


class ContextNumberTests(unittest.TestCase):
    """提示詞內建數字（板塊權重等）不得被當成「來源沒有的數字」。"""

    def test_sector_weight_from_prompt_is_not_flagged(self):
        markdown = "- [政策] 醫療保健板塊權重 39.61% 的持倉受到藥價談判影響。"
        items = [{"title": "t", "snippet": ""}]

        _, with_context = news_report._validate_summary(
            markdown, items, set(), context_numbers={"39.61%"})
        self.assertNotIn("39.61%", with_context["unsupported_numbers"])

        # 對照組：同樣的數字若不在提示詞背景裡，仍然必須被抓出來。
        _, without_context = news_report._validate_summary(
            markdown, items, set())
        self.assertIn("39.61%", without_context["unsupported_numbers"])

    def test_context_numbers_cover_sector_weight_forms(self):
        bucket = news_report._SectorBucket(
            sector="Healthcare", sector_source="yfinance", weight=0.3961,
            tickers=["LLY"])
        numbers = news_report._context_numbers(
            fund_code="000369",
            holdings_date=None,
            buckets=[bucket],
            window_start=date(2026, 11, 24),
            window_end=date(2026, 12, 1),
        )

        # 摘要可能寫 39.61%／39.6%／0.3961，三種都要視為有據。
        for value in ("39.61%", "39.6%", "0.3961", "000369", "2026-11-24"):
            self.assertIn(value, numbers)


class PromptHardeningTests(unittest.TestCase):
    """提示詞要擋掉本輪看到的退化寫法。"""

    def test_overall_prompt_pins_exactly_three_headings(self):
        prompt = news_report._OVERALL_SYSTEM_PROMPT
        self.assertIn("恰好三個", prompt)
        for heading in ("## 政策與監管", "## 技術與產品", "## 產業與公司"):
            self.assertIn(heading, prompt)
        # 現場缺陷就是把章節說明文字當內文抄了一遍。
        self.assertIn("不得把章節說明文字", prompt)

    def test_overall_prompt_forbids_filling_empty_section_with_other_bullets(self):
        prompt = news_report._OVERALL_SYSTEM_PROMPT
        # 現場缺陷：該期沒有政策新聞，模型把「新藥送 FDA 補充資料」塞進政策段落。
        self.assertIn("本期無相關訊息", prompt)
        self.assertIn("不得把其他章節", prompt)
        self.assertIn("就只有這一行", prompt)

    def test_sector_prompt_forbids_metadata_commentary_and_anaphora(self):
        prompt = news_report._SYSTEM_PROMPT
        # 模型曾寫「資料未提供基金 000369 的持倉日期、持股明細…」。
        self.assertIn("不得評論這份報告本身", prompt)
        self.assertIn("持倉日期", prompt)
        # 模型曾用「上述 IIIb 期試驗」指代別的要點。
        self.assertIn("不得用「上述」", prompt)


class BudgetTests(unittest.TestCase):
    """``_budget_for``：每個板塊要留得下 3 軌＋1 次補跑，再加宏觀。"""

    def test_budget_keeps_room_for_fallback_and_macro(self):
        budget = news_report._budget_for(3)
        self.assertEqual(budget.max_searches, 14)   # 3*4+2
        self.assertEqual(budget.max_chat_calls, 5)  # 3+2

    def test_budget_never_drops_below_four_searches(self):
        # limit=0/1 時仍要留得下補跑與宏觀那兩次。
        self.assertEqual(news_report._budget_for(0).max_searches, 4)
        self.assertEqual(news_report._budget_for(1).max_searches, 6)

    def test_budget_pins_room_for_two_macro_searches(self):
        # 每板塊 4 次（3 軌＋1 次補跑）＋宏觀最多 2 次（主查詢＋條件式備援）。
        for limit in (1, 2, 3, 5):
            self.assertEqual(news_report._budget_for(limit).max_searches,
                             limit * 4 + 2)


class SectorSiteSelectionTests(unittest.TestCase):
    """政策／技術軌改用產業詞＋地區詞；官方站清單只留給分類，不進查詢。"""

    def _bucket(self, sector, weight):
        return news_report._SectorBucket(
            sector=sector, sector_source="yfinance", weight=weight,
            tickers=["LLY"], holdings=[("LLY", "Eli Lilly", weight)])

    def test_healthcare_policy_query_uses_sector_terms_and_region(self):
        module = SimpleNamespace(
            policy_terms=lambda value: ["醫保 政策 藥品"],
            tech_terms=lambda value: ["新藥 研發 臨床試驗"],
            market_of=lambda ticker: "us",
            policy_sites=lambda market, sector=None: ["hhs.gov", "fda.gov"],
            tech_sites=lambda sector=None: ["statnews.com", "fiercebiotech.com"],
        )
        queries = dict(news_report._build_queries(
            self._bucket("Healthcare", 0.3961),
            date(2026, 11, 24), date(2026, 12, 1), module))

        # 查詢不再內嵌 site:（OR 形式實測回 0 筆）；召回改靠產業詞＋地區詞＋
        # 時效詞，官方網域則由 _classify_topic 在分類階段認定。
        self.assertEqual(queries[news_report.TOPIC_POLICY],
                         "醫保 政策 藥品 美國 監管 最新消息")
        self.assertIn("技術突破", queries[news_report.TOPIC_TECHNOLOGY])
        self.assertIn("新藥", queries[news_report.TOPIC_TECHNOLOGY])
        for query in queries.values():
            self.assertNotIn("site:", query)
            self.assertNotIn("sec.gov", query)
        self.assertEqual(queries[news_report.TOPIC_COMPANY],
                         "Eli Lilly 美國 latest news")

    def test_legacy_sector_module_signature_is_still_supported(self):
        # 舊版 fa.data.sectors 與只吃舊簽名的替身會拋 TypeError，必須靜默退回。
        legacy = SimpleNamespace(
            policy_sites=lambda market: ["sec.gov", "federalreserve.gov"],
            tech_sites=lambda: ["spectrum.ieee.org"],
        )
        self.assertEqual(
            news_report._module_call_with_sector(
                legacy, "policy_sites", "Healthcare", "us"),
            ["sec.gov", "federalreserve.gov"])
        # 新簽名（帶產業）優先：醫藥板塊才會拿到 HHS／FDA 而不是 SEC／Fed。
        current = SimpleNamespace(
            policy_sites=lambda market, sector=None: [sector or market])
        self.assertEqual(
            news_report._module_call_with_sector(
                current, "policy_sites", "Healthcare", "us"),
            ["Healthcare"])


class SnippetDateBackfillTests(unittest.TestCase):
    """搜尋結果沒有 ``date`` 時，改從 snippet 開頭／標題回填報導日期。"""

    def test_snippet_head_date_backfills_date_and_marks_source(self):
        result = make_result(
            "陸傳祭史上最大半導體投資|半導體|產業新聞|產科國際所【IEK產業情報網】",
            "https://ieknet.iek.org.tw/ieknews/news_open.aspx?nsl_id=85dabfb5f3b145e2a2398ce0a33cc535",
            published="",
            snippet="陸傳祭史上最大半導體投資 - 2025/12/13 上午4:40 外媒12日報導…",
        )
        item = news_report._result_to_item(result)

        self.assertEqual(item["date"], "2025-12-13")
        self.assertEqual(item["date_source"], "snippet")
        self.assertEqual(item["date_raw"], "")

    def test_metadata_date_wins_and_marks_source_search(self):
        result = make_result("晶片需求回升", "https://example.com/a", "2026-11-28")
        item = news_report._result_to_item(result)

        self.assertEqual(item["date"], "2026-11-28")
        self.assertEqual(item["date_source"], "search")

    def test_no_date_anywhere_stays_empty(self):
        result = make_result("晶片需求回升", "https://example.com/a", "",
                             snippet="外媒報導，需求回升。")
        item = news_report._result_to_item(result)

        self.assertEqual(item["date"], "")
        self.assertEqual(item["date_source"], "")

    def test_date_beyond_snippet_head_is_ignored(self):
        # 80 字元外的日期多半是歷史對照或統計期間，不能拿來當報導日期。
        snippet = "外媒報導，" + "市" * 80 + " - 2025/12/13 舊聞回顧"
        result = make_result("晶片需求回升", "https://example.com/a", "",
                             snippet=snippet)
        item = news_report._result_to_item(result)

        self.assertEqual(item["date"], "")
        self.assertEqual(item["date_source"], "")

    def test_title_date_is_used_when_snippet_has_none(self):
        result = make_result("2026/11/30 半導體擴產", "https://example.com/a", "",
                             snippet="外媒報導，擴產計畫啟動。")
        item = news_report._result_to_item(result)

        self.assertEqual(item["date"], "2026-11-30")
        self.assertEqual(item["date_source"], "snippet")

    def test_chinese_year_month_is_not_supported(self):
        result = make_result("2026年11月 半導體展望", "https://example.com/a", "",
                             snippet="2026年11月 展望樂觀")
        item = news_report._result_to_item(result)

        self.assertEqual(item["date"], "")

    def test_cached_item_with_empty_date_uses_snippet(self):
        # 舊快取路徑（_filter_item）必須和新搜尋路徑（_result_to_item）一致。
        entry = news_report._filter_item({
            "title": "陸傳祭史上最大半導體投資",
            "url": "https://ieknet.iek.org.tw/ieknews/news_open.aspx?nsl_id=85da",
            "date": "",
            "date_raw": "",
            "snippet": "陸傳祭史上最大半導體投資 - 2025/12/13 上午4:40 外媒12日報導…",
        })

        self.assertEqual(entry["date"], "2025-12-13")
        self.assertEqual(entry["date_source"], "snippet")


class SnippetDateWindowTests(unittest.TestCase):
    """snippet 回填的日期要走同一條視窗過濾，早於 window_start 一律丟掉。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.save_dir = self.tmp / "017436"
        self.save_dir.mkdir(parents=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _build(self, fake):
        with mock.patch.object(news_report, "_load_sectors",
                               lambda: make_sector_module()):
            return news_report.build_news_report(
                "017436", self.save_dir, make_view(),
                as_of=date(2026, 12, 1),
                repository=FakeRepository(),
                llm_client=fake,
            )

    def test_snippet_dated_item_before_window_is_dropped(self):
        results = [
            make_result(
                "陸傳祭史上最大半導體投資", "https://example.com/iek-2025", "",
                snippet="陸傳祭史上最大半導體投資 - 2025/12/13 上午4:40 外媒12日報導…"),
            make_result("晶片需求回升", "https://example.com/new", "2026-11-28"),
        ]
        report = self._build(FakeDeepSeek(results=results))

        urls = [item["url"] for item in report["sectors"][0]["items"]]
        self.assertEqual(urls, ["https://example.com/new"])
        # 回填成功就不該再被當成「未標示日期」而留下警告。
        self.assertFalse(any("未標示日期" in text for text in report["warnings"]))


class SnippetCleaningTests(unittest.TestCase):
    """snippet 只清排版雜訊：開頭 Markdown 標題符號與尾端網址註記。"""

    def test_leading_heading_marks_are_removed(self):
        self.assertEqual(news_report._clean_snippet("# 國務院11月重要政策"),
                         "國務院11月重要政策")
        self.assertEqual(news_report._clean_snippet("## 撰文：梁浩碩"),
                         "撰文：梁浩碩")

    def test_trailing_url_note_is_removed(self):
        self.assertEqual(
            news_report._clean_snippet("港股焦點 網址: www.aastocks.com"),
            "港股焦點")
        self.assertEqual(
            news_report._clean_snippet("港股焦點 URL：https://example.com/a"),
            "港股焦點")

    def test_body_and_whitespace_are_preserved(self):
        self.assertEqual(
            news_report._clean_snippet("第一行\n\n  第二行\t內容"),
            "第一行 第二行 內容")
        # 句中的「網址」不是尾端註記，不能把正文切掉。
        self.assertEqual(
            news_report._clean_snippet("公司公布網址：example.com 供投資人查詢"),
            "公司公布網址：example.com 供投資人查詢")

    def test_result_to_item_uses_cleaned_snippet(self):
        result = make_result(
            "晶片需求回升", "https://example.com/a",
            snippet="# 晶片需求回升 網址: www.aastocks.com")
        item = news_report._result_to_item(result)
        self.assertEqual(item["snippet"], "晶片需求回升")


class TitleKeyTests(unittest.TestCase):
    """近似重複標題只剝站名尾段，括號內容要保留。"""

    _BASE = "長電科技（600584）12月2日主力資金淨買入4241.02萬元"

    def test_site_suffix_is_stripped(self):
        base = news_report._title_key(self._BASE)
        for suffix in ("-證券之星", " - 證券之星", " | 新浪財經", "_東財"):
            self.assertEqual(news_report._title_key(self._BASE + suffix), base)

    def test_repeated_suffixes_are_all_stripped(self):
        self.assertEqual(news_report._title_key("標題 - 站A | 站B"),
                         news_report._title_key("標題"))

    def test_bracket_content_is_kept(self):
        self.assertIn("（600584）", news_report._title_key(self._BASE))

    def test_different_titles_stay_different(self):
        self.assertNotEqual(news_report._title_key("晶片需求回升"),
                            news_report._title_key("供應鏈調整"))


class ValidationSemanticsTests(unittest.TestCase):
    """未帶連結只是提醒；未知連結才是幻覺、才讓 ok 變 false。"""

    def test_unlinked_bullets_do_not_fail_validation(self):
        _, validation = news_report._validate_summary(
            "- 沒有連結的要點。", [], set())

        self.assertEqual(validation["unlinked_bullets"], 1)
        self.assertIs(validation["ok"], True)

    def test_unknown_link_fails_validation(self):
        _, validation = news_report._validate_summary(
            "- 要點：[外連](https://evil.example/x)", [], set())

        self.assertEqual(validation["unknown_links_removed"], 1)
        self.assertIs(validation["ok"], False)


class CrossSectorDedupeTests(unittest.TestCase):
    """同一網址出現在多個板塊時，只保留在權重最高的那個板塊。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.save_dir = self.tmp / "017436"
        self.save_dir.mkdir(parents=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    @staticmethod
    def _two_sector_resolution() -> SectorResolution:
        return SectorResolution(
            mappings={
                "AAPL": SectorMapping(
                    "AAPL", "AAPL", "半導體", "Semiconductors", "yfinance", 0.9),
                "MSFT": SectorMapping(
                    "MSFT", "MSFT", "軟體", "Software", "yfinance", 0.9),
            },
            resolved_weight=0.4,
            unresolved_weight=0.0,
            total_weight=0.4,
            unresolved=(),
        )

    def _build(self, fake, resolution):
        with mock.patch.object(news_report, "_load_sectors",
                               lambda: make_sector_module(resolution)):
            return news_report.build_news_report(
                "017436", self.save_dir, make_view(),
                as_of=date(2026, 12, 1),
                repository=FakeRepository(),
                llm_client=fake,
            )

    def test_duplicate_url_keeps_only_first_sector(self):
        results = [
            make_result("晶片需求回升", "https://example.com/dup", "2026-11-28"),
            make_result("政策 補貼 無日期", "https://example.com/undated", ""),
        ]
        report = self._build(FakeDeepSeek(results=results),
                             self._two_sector_resolution())

        sectors = report["sectors"]
        self.assertEqual([sector["sector"] for sector in sectors],
                         ["半導體", "軟體"])
        first_urls = [item["url"] for item in sectors[0]["items"]]
        second_urls = [item["url"] for item in sectors[1]["items"]]
        self.assertIn("https://example.com/dup", first_urls)
        self.assertNotIn("https://example.com/dup", second_urls)
        self.assertNotIn("https://example.com/undated", second_urls)

        # 被移除的重複項不得計入「N 筆新聞未標示日期」。
        warning = next(
            text for text in report["warnings"] if "未標示日期" in text)
        self.assertIn("1 筆新聞未標示日期", warning)

    def test_same_title_different_domains_kept_in_first_sector(self):
        title = "國務院推出半導體政策補貼"
        results = [
            make_result(title + "-證券之星", "https://a.example/one", "2026-11-28"),
            make_result(title, "https://b.example/two", "2026-11-28"),
            make_result("地方政策細則-站甲", "https://c.example/u1", ""),
            make_result("地方政策細則", "https://d.example/u2", ""),
        ]
        report = self._build(FakeDeepSeek(results=results),
                             self._two_sector_resolution())

        sectors = report["sectors"]
        self.assertEqual([sector["sector"] for sector in sectors],
                         ["半導體", "軟體"])
        # 同 (title_key, date)、不同網址：只留在權重最高的板塊。
        self.assertEqual([item["url"] for item in sectors[0]["items"]],
                         ["https://a.example/one", "https://c.example/u1"])
        self.assertEqual(sectors[1]["items"], [])

        # 被移除的重複項（含無日期那筆）不得重複計入「未標示日期」。
        warning = next(
            text for text in report["warnings"] if "未標示日期" in text)
        self.assertIn("1 筆新聞未標示日期", warning)

    def test_dedupe_helper_ignores_sanitised_url_variants(self):
        items = [
            {"url": "https://example.com/a#1", "date": "2026-11-28"},
            {"url": "https://example.com/a。", "date": ""},
            {"url": "https://example.com/b", "date": ""},
        ]
        kept, removed, removed_undated = news_report._dedupe_cross_sector(
            items, set())

        self.assertEqual([item["url"] for item in kept], [
            "https://example.com/a#1", "https://example.com/b"])
        self.assertEqual(removed, 1)
        self.assertEqual(removed_undated, 1)


class LlmFacadeTests(unittest.TestCase):
    """``fa.llm`` 門面的接線：注入 client、非 deepseek provider、回退與 thinking。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.save_dir = self.tmp / "017436"
        self.save_dir.mkdir(parents=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _build(self, fake, repository=None):
        repository = repository if repository is not None else FakeRepository()
        with mock.patch.object(news_report, "_load_sectors",
                               lambda: make_sector_module()):
            report = news_report.build_news_report(
                "017436", self.save_dir, make_view(),
                as_of=date(2026, 12, 1),
                repository=repository,
                llm_client=fake,
            )
        return report, repository

    def test_non_deepseek_provider_goes_through_facade_and_records_id(self):
        results = [make_result("晶片需求回升", "https://example.com/a",
                              "2026-11-28")]
        fake = FakeDeepSeek(results=results)
        fake.provider_id = "glm"
        facade = mock.Mock(
            side_effect=lambda query, **kwargs: SearchResponse(
                query=query, results=tuple(results), provider="glm"))

        with mock.patch.object(import_module("fa.llm.search"), "search", facade), \
                mock.patch("fa.config.user_config.get_llm_provider_settings",
                           return_value={"base_url": ""}), \
                mock.patch("fa.config.user_config.resolve_llm_api_key",
                           return_value=("test-key", "config")):
            report, repository = self._build(fake)

        self.assertEqual(report["status"], "ok")
        self.assertTrue(facade.called, "非 deepseek provider 必須走 fa.llm.search")
        self.assertEqual(facade.call_args.kwargs["provider"], "glm")
        # 注入 client 自己的 search() 不該被用到。
        self.assertEqual(fake.search_calls, [])
        self.assertEqual({row["provider"] for row in repository.saved_searches},
                         {"glm"})

    def test_unsupported_capability_falls_back_to_deepseek(self):
        results = [make_result("晶片需求回升", "https://example.com/a",
                              "2026-11-28")]
        fake = FakeDeepSeek(results=results)
        fake.provider_id = "glm"
        calls: list[str] = []

        def _search_once(provider, query, count, need_content, timeout):
            calls.append(provider)
            if provider == "glm":
                raise UnsupportedCapability("glm 不支援搜尋")
            return SearchResponse(query=query, results=tuple(results),
                                  provider="deepseek")

        with mock.patch("fa.llm._search_once", side_effect=_search_once):
            report, repository = self._build(fake)

        self.assertEqual(report["status"], "ok")
        self.assertEqual(calls[:2], ["glm", "deepseek"])
        self.assertTrue(all(calls[index] == "glm" and calls[index + 1] == "deepseek"
                            for index in range(0, len(calls), 2)))
        # 回傳的 provider 反映實際服務者，DB 也記 deepseek。
        self.assertEqual({row["provider"] for row in repository.saved_searches},
                         {"deepseek"})

    def test_injected_client_never_reaches_real_deepseek(self):
        results = [make_result("晶片需求回升", "https://example.com/a",
                              "2026-11-28")]
        fake = FakeDeepSeek(results=results)
        boom = AssertionError("注入 client 時不該碰真實 fa.llm/fa.data.deepseek")

        with mock.patch("fa.llm.default_client", side_effect=boom), \
                mock.patch("fa.data.deepseek.chat", side_effect=boom), \
                mock.patch("fa.data.deepseek.search", side_effect=boom):
            report, _repo = self._build(fake)

        self.assertEqual(report["status"], "ok")
        self.assertEqual(len(fake.search_calls), 4)  # 3 條板塊查詢 ＋ 宏觀 1 條
        self.assertEqual(len(fake.chat_calls), 2)

    def test_chat_sends_thinking_disabled(self):
        results = [make_result("晶片需求回升", "https://example.com/a",
                              "2026-11-28")]
        fake = FakeDeepSeek(results=results)
        report, _repo = self._build(fake)

        self.assertEqual(report["status"], "ok")
        self.assertEqual(len(fake.chat_calls), 2)
        for call in fake.chat_calls:
            self.assertEqual(call["thinking"], {"type": "disabled"})


if __name__ == "__main__":
    unittest.main()
