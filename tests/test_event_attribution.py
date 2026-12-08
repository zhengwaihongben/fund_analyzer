# -*- coding: utf-8 -*-
"""事件歸因的單元測試：假 DeepSeek、tmp_path 的 NAV CSV，全程不連網。"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from fa.analysis.event_attribution import (
    EVENT_CHAT_ATTEMPTS,
    NO_EVIDENCE_SUMMARY,
    _event_keywords,
    _event_queries,
    _select_items,
    build_event_review,
)
from fa.analysis.event_review import EventEpisode
from fa.llm.base import ChatResult, SearchResponse

TODAY = date.today()


# ---------------------------------------------------------------------------
# 測試替身
# ---------------------------------------------------------------------------
class _Row:
    def __init__(self, ticker: str, name: str, weight: float) -> None:
        self.ticker = ticker
        self.name = name
        self.weight = weight
        self.asset_id = ticker


class _View:
    def __init__(self, rows) -> None:
        self.rows = tuple(rows)


class _Result:
    def __init__(self, title: str, url: str, date_text: str,
                 snippet: str = "") -> None:
        self.title = title
        self.url = url
        self.date = date_text
        self.snippet = snippet


class _FakeDeepSeek:
    """符合 ``LLMClient`` 形狀的替身：回傳真的 ChatResult／SearchResponse。"""

    provider_id = "deepseek"
    _DEFAULT_MODEL = "deepseek-flash"

    def __init__(self, results=(), chat_text: str = "",
                 chat_texts=None) -> None:
        self.results = list(results)
        self.chat_text = chat_text
        # 依序回覆：讓測試能模擬「第一次空回覆、第二次正常」。
        self.chat_texts = list(chat_texts or [])
        self.search_calls: list[str] = []
        self.search_counts: list[int] = []
        self.chat_calls: list[list[dict]] = []
        self.chat_kwargs: list[dict] = []

    def api_key(self) -> str:
        return "test-key"

    def search(self, query, *, count=10, need_content=False,
               ori_question=None, timeout=None):
        self.search_calls.append(query)
        self.search_counts.append(count)
        return SearchResponse(query=query, results=tuple(self.results),
                              provider=self.provider_id)

    def chat(self, messages, *, model, temperature=0.3, max_tokens=2000,
             timeout=None, response_format=None, thinking=None):
        self.chat_calls.append(messages)
        self.chat_kwargs.append({"model": model, "thinking": thinking,
                                 "max_tokens": max_tokens})
        if self.chat_texts:
            index = min(len(self.chat_calls) - 1, len(self.chat_texts) - 1)
            return ChatResult(text=self.chat_texts[index], model=model)
        return ChatResult(text=self.chat_text, model=model)

    def resolve_model(self, preferred=None, allow_network=True) -> str:
        return "deepseek-flash"


class NewsSearchExists(Exception):
    pass


class _FakeRepository:
    """只實作事件回顧用到的 news_searches 介面（不做板塊解析）。"""

    def __init__(self) -> None:
        self.rows: dict[str, dict] = {}

    def load_news_search(self, cache_key):  # noqa: ANN001
        return self.rows.get(cache_key)

    def save_news_search(self, record):  # noqa: ANN001
        key = record["cache_key"]
        if key in self.rows:
            raise NewsSearchExists(key)
        self.rows[key] = dict(record)


# ---------------------------------------------------------------------------
# 資料建構
# ---------------------------------------------------------------------------
def _flat(count: int, amplitude: float = 0.1) -> list[float]:
    return [
        amplitude if index % 2 == 0 else -amplitude
        for index in range(count)
    ]


def _dates_ending(count: int) -> list[date]:
    return [TODAY - timedelta(days=count - 1 - index) for index in range(count)]


def _write_nav(out_dir, code: str, dates, returns) -> None:
    folder = out_dir / code
    folder.mkdir(parents=True, exist_ok=True)
    nav = 1.0
    lines = ["Date,NAV,DailyReturn"]
    for day, ret in zip(dates, returns):
        nav *= 1.0 + ret / 100.0
        lines.append(f"{day.isoformat()},{nav:.6f},{ret:.4f}")
    (folder / f"{code}_daily_nav.csv").write_text(
        "\n".join(lines) + "\n", encoding="utf-8"
    )


def _simple_series():
    """60 天，第 40 天一根 -3.0%，事件剛好在 lookback 內。"""
    dates = _dates_ending(60)
    returns = _flat(60)
    returns[40] = -3.0
    return dates, returns


def _long_series():
    """700 天，第 30 天與第 690 天各一根 -3.0%（一舊一新）。"""
    dates = _dates_ending(700)
    returns = _flat(700)
    returns[30] = -3.0
    returns[690] = -3.0
    return dates, returns


def _view() -> _View:
    return _View([
        _Row("AAPL", "蘋果", 0.30),
        _Row("2330.TW", "台積電", 0.20),
        _Row("MSFT", "微軟", 0.10),
    ])


def _item(event_end: date, url: str = "https://example.com/news/apple-reg"):
    return _Result(
        "蘋果供應鏈監管消息",
        url,
        event_end.isoformat(),
        "監管消息拖累相關類股。",
    )


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def test_attributed_when_reply_cites_valid_item(tmp_path):
    dates, returns = _simple_series()
    _write_nav(tmp_path, "012553", dates, returns)
    event_end = dates[40]
    url = "https://example.com/news/apple-reg"
    fake = _FakeDeepSeek(
        results=[_item(event_end)],
        chat_text=(
            "歸因：監管消息拖累類股表現。\n"
            "要點：\n"
            f"- [監管消息拖累類股]({url}) 報導指出監管收緊。\n"
        ),
    )

    report = build_event_review(
        "012553", tmp_path, _view(), deepseek_module=fake, repository=None
    )

    assert report["status"] == "ok"
    assert len(report["events"]) == 1
    event = report["events"][0]
    assert event["attribution_status"] == "attributed"
    assert event["summary"] == "監管消息拖累類股表現。"
    assert event["citations"], "有引用時 citations 必須非空"
    assert event["citations"][0]["url"] == url
    assert event["bullets"]
    assert event["queries"]
    assert len(event["queries"]) == 3
    assert all(len(query) <= 128 for query in event["queries"])
    assert len(fake.chat_calls) == 1
    assert len(report["series"]) == report["nav_days"] == len(dates)


def test_no_evidence_sentence_from_model(tmp_path):
    dates, returns = _simple_series()
    _write_nav(tmp_path, "012553", dates, returns)
    fake = _FakeDeepSeek(
        results=[_item(dates[40])], chat_text="無足夠公開報導"
    )

    report = build_event_review("012553", tmp_path, _view(), deepseek_module=fake)

    event = report["events"][0]
    assert event["attribution_status"] == "no_evidence"
    assert event["summary"] == NO_EVIDENCE_SUMMARY
    assert event["bullets"] == []
    assert event["citations"] == []


def test_citation_outside_list_is_dropped(tmp_path):
    dates, returns = _simple_series()
    _write_nav(tmp_path, "012553", dates, returns)
    repository = _FakeRepository()
    fake = _FakeDeepSeek(
        results=[_item(dates[40])],
        chat_text=(
            "歸因：監管消息拖累類股。\n"
            "要點：\n"
            "- [來源不明的報導](https://evil.example.net/x) 說了原因。\n"
        ),
    )

    report = build_event_review(
        "012553", tmp_path, _view(), repository=repository,
        deepseek_module=fake,
    )

    event = report["events"][0]
    assert event["attribution_status"] == "no_evidence"
    assert event["bullets"] == []
    assert event["citations"] == []
    assert event["summary"] == NO_EVIDENCE_SUMMARY

    # 「無可信引用」的結論也會被快取，重跑不再花 chat。
    again = build_event_review(
        "012553", tmp_path, _view(), repository=repository,
        deepseek_module=fake,
    )
    assert again["events"][0]["attribution_status"] == "no_evidence"
    assert len(fake.chat_calls) == 1


def test_items_outside_window_and_undated_are_dropped():
    episode = EventEpisode(
        start=date(2026, 3, 2),
        end=date(2026, 3, 10),
        direction=-1,
        cum_return=-9.2,
        max_single=-3.1,
        max_drawdown=-10.0,
        days=7,
        severity=1.0,
        triggers=(date(2026, 3, 2),),
    )
    results = [
        _Result("蘋果監管消息", "https://example.com/a", "2026-03-05"),
        _Result("蘋果後續追蹤", "https://example.com/b", "2026-04-10"),
        _Result("蘋果無日期", "https://example.com/c", ""),
        _Result("個股概覽：蘋果", "https://example.com/d", "2026-03-06"),
    ]

    items = _select_items(results, episode, ["蘋果"])

    assert [item["url"] for item in items] == ["https://example.com/a"]


def test_old_events_are_historical_and_do_not_call_chat(tmp_path):
    dates, returns = _long_series()
    _write_nav(tmp_path, "012553", dates, returns)
    fake = _FakeDeepSeek(
        results=[_item(dates[690])],
        chat_text=(
            "歸因：監管消息拖累類股。\n"
            "要點：\n"
            "- [監管消息拖累類股](https://example.com/news/apple-reg) 說明原因。\n"
        ),
    )

    report = build_event_review(
        "012553", tmp_path, _view(), deepseek_module=fake, lookback_days=365
    )

    assert len(report["events"]) == 2
    old, recent = report["events"]
    assert old["attribution_status"] == "historical"
    assert old["summary"] == ""
    assert old["bullets"] == []
    assert old["citations"] == []
    assert recent["attribution_status"] == "attributed"
    # 只對近期事件做一次 chat；歷史事件完全不碰 API。
    assert len(fake.chat_calls) == 1


def test_search_and_attribution_results_are_cached(tmp_path):
    dates, returns = _simple_series()
    _write_nav(tmp_path, "012553", dates, returns)
    repository = _FakeRepository()
    fake = _FakeDeepSeek(
        results=[_item(dates[40])],
        chat_text=(
            "歸因：監管消息拖累類股。\n"
            "要點：\n"
            "- [監管消息拖累類股](https://example.com/news/apple-reg) 說明原因。\n"
        ),
    )

    first = build_event_review(
        "012553", tmp_path, _view(), repository=repository,
        deepseek_module=fake,
    )
    assert first["events"][0]["attribution_status"] == "attributed"
    searches_after_first = len(fake.search_calls)
    chats_after_first = len(fake.chat_calls)

    second = build_event_review(
        "012553", tmp_path, _view(), repository=repository,
        deepseek_module=fake,
    )
    assert second["events"][0]["attribution_status"] == "attributed"
    assert len(fake.search_calls) == searches_after_first
    assert len(fake.chat_calls) == chats_after_first == 1


def test_missing_nav_returns_no_nav(tmp_path):
    report = build_event_review("999999", tmp_path, deepseek_module=_FakeDeepSeek())

    assert report["status"] == "no_nav"
    assert report["events"] == []
    assert report["warnings"]


def test_json_file_is_written_with_schema(tmp_path):
    dates, returns = _simple_series()
    _write_nav(tmp_path, "012553", dates, returns)
    build_event_review(
        "012553", tmp_path, None, deepseek_module=_FakeDeepSeek(),
        lookback_days=0,
    )

    path = tmp_path / "012553_event_review.json"
    assert path.exists()
    payload = path.read_text(encoding="utf-8")
    assert '"status": "ok"' in payload
    assert '"attribution_status": "historical"' in payload


# ---------------------------------------------------------------------------
# 召回改造：查詢、關鍵詞、條數、空回覆重試
# ---------------------------------------------------------------------------
def _episode(start: date, end: date, direction: int = -1) -> EventEpisode:
    return EventEpisode(
        start=start,
        end=end,
        direction=direction,
        cum_return=-6.5 if direction < 0 else 6.5,
        max_single=-3.1 if direction < 0 else 3.1,
        max_drawdown=-8.0,
        days=5,
        severity=1.0,
        triggers=(start,),
    )


def test_event_queries_cover_sector_direction_and_date_span():
    episode = _episode(date(2026, 7, 14), date(2026, 7, 20))

    queries = _event_queries(episode, "半導體", ["北方華創"])

    assert len(queries) == 3
    assert all(len(query) <= 128 for query in queries)
    joined = " ".join(queries)
    assert "板塊" in joined
    assert "下跌" in joined and "回調" in joined
    assert any(
        "2026年7月14日" in query and "2026年7月20日" in query
        for query in queries
    )


def test_event_queries_use_up_words_for_rising_event():
    episode = _episode(date(2026, 7, 14), date(2026, 7, 20), direction=1)

    joined = " ".join(_event_queries(episode, "半導體", ["寒武紀"]))

    assert "上漲" in joined and "反彈" in joined
    assert "下跌" not in joined and "回調" not in joined


def test_event_queries_fall_back_when_theme_and_labels_empty():
    episode = _episode(date(2026, 7, 14), date(2026, 7, 20))

    queries = _event_queries(episode, "", [])

    assert len(queries) == 3
    assert all("基金" in query or "板塊" in query or "2026年7月" in query
               for query in queries)


def test_event_keywords_add_theme_aliases_and_generic_words():
    keywords = _event_keywords("半導體", ["兆易創新"])

    assert "半導體" in keywords and "兆易創新" in keywords
    assert "晶片" in keywords
    assert "積體電路" in keywords
    assert "板塊" in keywords and "行情" in keywords
    assert "板塊" in _event_keywords("", [])


def test_select_items_keeps_synonym_report_outside_literal_keywords():
    episode = _episode(date(2026, 7, 14), date(2026, 7, 20))
    results = [
        _Result(
            "積體電路板塊回調 科技股承壓",
            "https://example.com/news/ic-sector",
            "2026-07-16",
            "芯片股走弱拖累大盤。",
        )
    ]

    items = _select_items(results, episode, _event_keywords("半導體", []))

    assert [item["url"] for item in items] == [
        "https://example.com/news/ic-sector"
    ]
    # 舊的字面過濾（只認「半導體」）會把這則同義報導濾掉。
    assert _select_items(results, episode, ["半導體"]) == []


def test_empty_chat_reply_is_retried_once(tmp_path):
    dates, returns = _simple_series()
    _write_nav(tmp_path, "012553", dates, returns)
    url = "https://example.com/news/apple-reg"
    fake = _FakeDeepSeek(
        results=[_item(dates[40])],
        chat_texts=[
            "",
            "歸因：監管消息拖累類股。\n"
            "要點：\n"
            f"- [監管消息拖累類股]({url}) 說明原因。\n",
        ],
    )

    report = build_event_review(
        "012553", tmp_path, _view(), deepseek_module=fake
    )

    event = report["events"][0]
    assert event["attribution_status"] == "attributed"
    assert event["citations"][0]["url"] == url
    assert len(fake.chat_calls) == 2


def test_empty_chat_reply_twice_falls_back_to_no_evidence(tmp_path):
    dates, returns = _simple_series()
    _write_nav(tmp_path, "012553", dates, returns)
    fake = _FakeDeepSeek(
        results=[_item(dates[40])], chat_texts=["", "   ", ""]
    )

    report = build_event_review(
        "012553", tmp_path, _view(), deepseek_module=fake
    )

    event = report["events"][0]
    assert event["attribution_status"] == "no_evidence"
    assert event["summary"] == NO_EVIDENCE_SUMMARY
    assert len(fake.chat_calls) == EVENT_CHAT_ATTEMPTS
    assert any(
        "沒有可核對的引用" in warning for warning in report["warnings"]
    )


def test_build_event_review_defaults_to_ten_search_results(tmp_path):
    dates, returns = _simple_series()
    _write_nav(tmp_path, "012553", dates, returns)
    fake = _FakeDeepSeek(
        results=[_item(dates[40])], chat_text="無足夠公開報導"
    )

    build_event_review(
        "012553", tmp_path, _view(), deepseek_module=fake
    )

    assert fake.search_counts
    assert all(count == 10 for count in fake.search_counts)
