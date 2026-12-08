# -*- coding: utf-8 -*-
"""Tests for :mod:`fa.llm.search` -- transport is mocked, no network access.

``fa.llm.base`` is owned by the core lane.  When it is not importable yet (or
does not expose the symbols this module imports), a minimal stub with the same
public surface is installed into ``sys.modules`` so these tests are runnable on
their own.  As soon as the real ``base.py`` carries every required symbol the
stub is never used.
"""
from __future__ import annotations

import dataclasses
import importlib
import json
import sys
import types

import pytest
import requests

_REQUIRED_BASE_NAMES = (
    "LLMError",
    "MissingApiKeyError",
    "AuthError",
    "RateLimitError",
    "UnavailableError",
    "ResponseError",
    "UnsupportedCapability",
    "SearchResult",
    "SearchResponse",
    "FetchResponse",
)


def _build_base_stub() -> types.ModuleType:
    """Minimal stand-in for ``fa.llm.base`` (same names, same semantics)."""
    module = types.ModuleType("fa.llm.base")
    module.__doc__ = "Test stub for fa.llm.base; the real module wins when present."

    class LLMError(Exception):
        """Base class for LLM-layer failures."""

    class MissingApiKeyError(LLMError):
        pass

    class AuthError(LLMError):
        pass

    class RateLimitError(LLMError):
        pass

    class UnavailableError(LLMError):
        pass

    class ResponseError(LLMError):
        pass

    class UnsupportedCapability(LLMError):
        pass

    @dataclasses.dataclass
    class SearchResult:
        title: str = ""
        url: str = ""
        snippet: str = ""
        summary: str = ""
        content: str = ""
        date: str = ""
        authority: int = -1
        rerank_score: float = 0.0
        site_name: str = ""

    @dataclasses.dataclass
    class SearchResponse:
        query: str = ""
        results: tuple = ()
        raw: dict = dataclasses.field(default_factory=dict)
        provider: str = ""

    @dataclasses.dataclass
    class FetchResponse:
        url: str = ""
        title: str = ""
        content: str = ""
        raw: dict = dataclasses.field(default_factory=dict)

    for value in (
        LLMError,
        MissingApiKeyError,
        AuthError,
        RateLimitError,
        UnavailableError,
        ResponseError,
        UnsupportedCapability,
        SearchResult,
        SearchResponse,
        FetchResponse,
    ):
        setattr(module, value.__name__, value)
    return module


def _load_base() -> types.ModuleType:
    try:
        from fa.llm import base as real_base
    except ImportError:
        real_base = None
    if real_base is not None and all(
        hasattr(real_base, name) for name in _REQUIRED_BASE_NAMES
    ):
        return real_base
    stub = _build_base_stub()
    import fa.llm

    sys.modules["fa.llm.base"] = stub
    fa.llm.base = stub
    return stub


base = _load_base()

# NOTE: fa.llm's package facade also exports a ``search`` function, which
# shadows the submodule name on the package.  import_module() is the only
# reliable way to get the module object.
llm_search = importlib.import_module("fa.llm.search")
fetch = llm_search.fetch
search = llm_search.search

BASE = "https://api.example.com"
KEY = "sk-test-key-1234"
PROVIDERS = ["deepseek", "glm", "kimi", "openai", "gemini"]
HTTP_PROVIDERS = PROVIDERS  # every one of them really hits the network


# ---------------------------------------------------------------------------
# transport stubs
# ---------------------------------------------------------------------------
class FakeResponse:
    """Stand-in for ``requests.Response``."""

    def __init__(self, status_code: int = 200, payload=None, text: str | None = None):
        self.status_code = status_code
        self._payload = payload
        if text is not None:
            self._text = text
        elif payload is not None:
            self._text = json.dumps(payload, ensure_ascii=False)
        else:
            self._text = ""

    @property
    def text(self) -> str:
        return self._text

    def json(self):
        if self._payload is None:
            raise ValueError("no json body")
        return self._payload


class HttpStub:
    """Replays a queue of responses/exceptions and records every call."""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.queue: list = []

    def push(self, *items) -> "HttpStub":
        self.queue.extend(items)
        return self

    def __call__(self, method, url, **kwargs):
        self.calls.append({"method": method, "url": url, **kwargs})
        if not self.queue:
            raise AssertionError(f"unexpected request: {method} {url}")
        item = self.queue.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    @property
    def last(self) -> dict:
        return self.calls[-1]


@pytest.fixture
def http(monkeypatch) -> HttpStub:
    stub = HttpStub()
    monkeypatch.setattr(llm_search.requests, "request", stub)
    return stub


@pytest.fixture
def sleeps(monkeypatch) -> list:
    recorded: list = []
    monkeypatch.setattr(llm_search, "_sleep", recorded.append)
    return recorded


def _payload(provider: str, *, url: str = "https://example.com/a", title: str = "標題A"):
    """Smallest happy-path payload per provider (one usable hit)."""
    if provider == "deepseek":
        return {
            "results": [
                {
                    "title": title,
                    "url": url,
                    "snippet": "摘要",
                    "summary": "更長的摘要",
                    "date": "2026-01-02",
                    "site_name": "example.com",
                    "rerank_score": 0.9,
                }
            ]
        }
    if provider == "glm":
        return {
            "search_result": [
                {
                    "title": title,
                    "link": url,
                    "content": "內容" * 10,
                    "publish_date": "2026-01-02",
                    "media": "example.com",
                }
            ]
        }
    if provider == "kimi":
        return {
            "search_results": [
                {
                    "title": title,
                    "url": url,
                    "site_name": "example.com",
                    "date": "2026-01-02",
                    "snippet": "摘要",
                    "chunks": [{"text": "片段", "score": 0.8}],
                }
            ]
        }
    if provider == "openai":
        return {
            "output": [
                {
                    "type": "message",
                    "content": [
                        {
                            "type": "output_text",
                            "text": "答案本文",
                            "annotations": [
                                {"type": "url_citation", "url": url, "title": title}
                            ],
                        }
                    ],
                },
                {
                    "type": "web_search_call",
                    "action": {"sources": [{"url": "https://example.com/b", "title": "來源B"}]},
                },
            ]
        }
    if provider == "gemini":
        return {
            "candidates": [
                {
                    "groundingMetadata": {
                        "groundingChunks": [{"web": {"uri": url, "title": title}}]
                    }
                }
            ]
        }
    raise AssertionError(f"no payload for {provider}")


def _call(provider: str, **overrides):
    kwargs = {"provider": provider, "base_url": BASE, "api_key": KEY}
    kwargs.update(overrides)
    return search("基金 新聞", **kwargs)


# ---------------------------------------------------------------------------
# happy path / field mapping
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("provider", PROVIDERS)
def test_search_parses_success(http, provider):
    http.push(FakeResponse(200, _payload(provider)))

    response = _call(provider)

    assert response.provider == provider
    assert response.results, "expected at least one hit"
    hit = response.results[0]
    assert hit.url.startswith("https://")
    assert hit.title
    assert isinstance(hit.snippet, str) and hit.snippet
    for field in ("title", "url", "snippet", "date", "site_name"):
        assert isinstance(getattr(hit, field), str)


def test_search_response_carries_query_raw_and_tuple_results(http):
    http.push(FakeResponse(200, _payload("deepseek")))

    response = _call("deepseek")

    assert response.query == "基金 新聞"
    assert isinstance(response.results, tuple)
    assert isinstance(response.raw, dict) and response.raw["results"]


@pytest.mark.parametrize("provider", PROVIDERS)
def test_search_response_raw_is_the_upstream_payload(http, provider):
    payload = _payload(provider)
    http.push(FakeResponse(200, payload))

    assert _call(provider).raw == payload


def test_deepseek_quality_fields_are_passed_through(http):
    http.push(FakeResponse(200, _payload("deepseek")))

    hit = _call("deepseek").results[0]

    assert hit.summary == "更長的摘要"
    assert hit.rerank_score == pytest.approx(0.9)
    assert hit.authority == -1  # absent upstream field keeps the default


def test_deepseek_authority_and_bad_numbers_are_tolerated(http):
    http.push(
        FakeResponse(
            200,
            {
                "results": [
                    {
                        "title": "t",
                        "url": "https://example.com/a",
                        "authority": "7",
                        "rerank_score": "not-a-number",
                    }
                ]
            },
        )
    )

    hit = _call("deepseek").results[0]

    assert hit.authority == 7
    assert hit.rerank_score == 0.0


def test_glm_content_is_preserved(http):
    payload = _payload("glm")
    http.push(FakeResponse(200, payload))

    hit = _call("glm").results[0]

    assert hit.content == payload["search_result"][0]["content"]
    assert 0 < len(hit.snippet) <= 200


def test_kimi_chunks_join_into_content(http):
    http.push(FakeResponse(200, _payload("kimi")))

    assert _call("kimi").results[0].content == "片段"


@pytest.mark.parametrize(
    "provider, path, body_keys",
    [
        ("deepseek", "/v1/tools/search", {"query", "count", "need_content"}),
        ("glm", "/web_search", {"search_engine", "search_query", "count"}),
        ("kimi", "/tools/search", {"text_query", "limit", "include_content"}),
        ("openai", "/responses", {"model", "input", "tools"}),
    ],
)
def test_search_request_shape(http, provider, path, body_keys):
    http.push(FakeResponse(200, _payload(provider)))

    _call(provider)

    call = http.last
    assert call["method"] == "POST"
    assert call["url"] == BASE + path
    assert body_keys.issubset(call["json"])
    assert call["headers"]["Authorization"] == f"Bearer {KEY}"


def test_deepseek_body_uses_defaults(http):
    http.push(FakeResponse(200, _payload("deepseek")))

    _call("deepseek")

    body = http.last["json"]
    assert body == {"query": "基金 新聞", "count": 10, "need_content": False}


def test_count_is_clamped(http):
    for requested, expected in ((0, 1), (-5, 1), (999, 50), (7, 7)):
        http.push(FakeResponse(200, _payload("kimi")))
        _call("kimi", count=requested)
        assert http.last["json"]["limit"] == expected


def test_deepseek_base_with_v1_suffix_is_not_doubled(http):
    http.push(FakeResponse(200, _payload("deepseek")))

    _call("deepseek", base_url="https://api.deepseek.com/v1/")

    assert http.last["url"] == "https://api.deepseek.com/v1/tools/search"


def test_provider_id_is_normalised(http):
    http.push(FakeResponse(200, _payload("glm")))

    response = _call(" GLM ")

    assert response.provider == "glm"


@pytest.mark.parametrize("provider", ["glm", "kimi", "openai", "deepseek"])
def test_search_dates_and_site_names_survive(http, provider):
    http.push(FakeResponse(200, _payload(provider, url="https://news.example.org/x")))

    hit = _call(provider).results[0]

    assert hit.url == "https://news.example.org/x"
    assert hit.site_name and "example" in hit.site_name


def test_glm_field_mapping_and_snippet_limit(http):
    long_content = "字" * 500
    http.push(
        FakeResponse(
            200,
            {
                "search_result": [
                    {
                        "title": "標題",
                        "link": "https://www.example.com/news",
                        "content": long_content,
                        "publish_date": "2026-03-04",
                    }
                ]
            },
        )
    )

    hit = _call("glm").results[0]

    assert hit.url == "https://www.example.com/news"
    assert hit.date == "2026-03-04"
    assert hit.snippet == long_content[:200]
    # media 缺省 -> 由主機名推導，且去掉 www.
    assert hit.site_name == "example.com"


def test_kimi_falls_back_to_first_chunk(http):
    http.push(
        FakeResponse(
            200,
            {
                "search_results": [
                    {
                        "title": "標題",
                        "url": "https://example.com/k",
                        "snippet": "",
                        "chunks": [{"text": "x" * 400, "score": 0.5}],
                    }
                ]
            },
        )
    )

    hit = _call("kimi").results[0]

    assert hit.snippet == "x" * 200


def test_openai_reads_citations_and_action_sources(http):
    http.push(FakeResponse(200, _payload("openai")))

    results = _call("openai").results
    urls = [hit.url for hit in results]

    assert "https://example.com/a" in urls
    assert "https://example.com/b" in urls
    assert results[0].snippet and results[0].title
    assert results[1].title == "來源B"


def test_openai_body_pins_search_model(http):
    http.push(FakeResponse(200, _payload("openai")))

    _call("openai")

    body = http.last["json"]
    assert body["model"] == "gpt-4.1"
    assert body["tools"] == [{"type": "web_search"}]


def test_gemini_rewrites_openai_base_and_puts_key_in_query(http):
    http.push(FakeResponse(200, _payload("gemini")))

    response = _call(
        "gemini",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
    )

    call = http.last
    assert "/openai/" not in call["url"]
    assert call["url"] == (
        "https://generativelanguage.googleapis.com/v1beta"
        f"/models/gemini-2.5-pro:generateContent?key={KEY}"
    )
    assert call["json"]["tools"] == [{"google_search": {}}]
    assert call["json"]["contents"][0]["parts"][0]["text"] == "基金 新聞"
    assert "Authorization" not in call["headers"]
    assert response.provider == "gemini"
    assert response.results[0].url == "https://example.com/a"


# ---------------------------------------------------------------------------
# URL filtering
# ---------------------------------------------------------------------------
def test_non_http_urls_are_dropped(http):
    http.push(
        FakeResponse(
            200,
            {
                "results": [
                    {"title": "bad", "url": "javascript:alert(1)"},
                    {"title": "bad", "url": "ftp://example.com/file"},
                    {"title": "bad", "url": "mailto:a@b.c"},
                    {"title": "bad", "url": ""},
                    {"title": "bad"},
                    {"title": "相對路徑", "url": "/news/1"},
                    {"title": "ok", "url": "http://example.com/plain"},
                    {"title": "ok2", "url": "HTTPS://example.com/secure"},
                ]
            },
        )
    )

    results = _call("deepseek").results

    assert [hit.url for hit in results] == [
        "http://example.com/plain",
        "HTTPS://example.com/secure",
    ]


def test_duplicate_urls_are_collapsed(http):
    http.push(
        FakeResponse(
            200,
            {
                "results": [
                    {"title": "a", "url": "https://example.com/dup"},
                    {"title": "b", "url": "https://example.com/dup"},
                ]
            },
        )
    )

    assert len(_call("deepseek").results) == 1


def test_all_urls_filtered_yields_empty_result_not_error(http):
    http.push(FakeResponse(200, {"results": [{"title": "x", "url": "javascript:void(0)"}]}))

    response = _call("deepseek")

    assert response.provider == "deepseek"
    assert response.results == ()


# ---------------------------------------------------------------------------
# error classification
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("provider", HTTP_PROVIDERS)
def test_401_is_auth_error(http, provider):
    http.push(FakeResponse(401, {"error": "invalid key"}))

    with pytest.raises(base.AuthError):
        _call(provider)

    assert len(http.calls) == 1  # 401 is not retried


@pytest.mark.parametrize("provider", ["deepseek", "glm", "kimi", "gemini"])
def test_403_is_auth_error(http, provider):
    http.push(FakeResponse(403, {"error": "forbidden"}))

    with pytest.raises(base.AuthError):
        _call(provider)


@pytest.mark.parametrize("provider", PROVIDERS)
def test_429_retries_then_rate_limits(http, sleeps, provider):
    http.push(*[FakeResponse(429, {"error": "slow down"})] * 3)

    with pytest.raises(base.RateLimitError):
        _call(provider)

    assert sleeps == [1.0, 2.0]
    assert len(http.calls) == 3


@pytest.mark.parametrize("provider", PROVIDERS)
def test_5xx_retries_then_unavailable(http, sleeps, provider):
    http.push(*[FakeResponse(503, {"error": "down"})] * 3)

    with pytest.raises(base.UnavailableError):
        _call(provider)

    assert sleeps == [1.0, 2.0]


def test_5xx_then_success_single_retry(http, sleeps):
    http.push(FakeResponse(500, {"error": "boom"}), FakeResponse(200, _payload("deepseek")))

    response = _call("deepseek")

    assert response.results
    assert sleeps == [1.0]
    assert len(http.calls) == 2


def test_connection_error_is_retried_then_unavailable(http, sleeps):
    http.push(*[requests.ConnectionError("connection aborted")] * 3)

    with pytest.raises(base.UnavailableError):
        _call("kimi")

    assert sleeps == [1.0, 2.0]


def test_connection_error_then_success(http, sleeps):
    http.push(requests.ConnectionError("reset"), FakeResponse(200, _payload("kimi")))

    assert _call("kimi").results
    assert sleeps == [1.0]


def test_timeout_is_retried_then_unavailable(http, sleeps):
    http.push(*[requests.Timeout("read timed out")] * 3)

    with pytest.raises(base.UnavailableError):
        _call("glm")

    assert sleeps == [1.0, 2.0]


def test_other_4xx_is_response_error(http):
    http.push(FakeResponse(422, {"error": "bad query"}))

    with pytest.raises(base.ResponseError):
        _call("deepseek")


def test_non_json_200_is_response_error(http):
    http.push(FakeResponse(200, payload=None, text="<html>not json</html>"))

    with pytest.raises(base.ResponseError):
        _call("deepseek")


def test_list_payload_is_response_error(http):
    http.push(FakeResponse(200, ["unexpected"]))

    with pytest.raises(base.ResponseError):
        _call("deepseek")


def test_empty_query_is_rejected(http):
    with pytest.raises(ValueError):
        search("   ", provider="deepseek", base_url=BASE, api_key=KEY)


# ---------------------------------------------------------------------------
# unsupported capabilities
# ---------------------------------------------------------------------------
def test_qwen_search_is_unsupported(http):
    with pytest.raises(base.UnsupportedCapability) as excinfo:
        _call("qwen")

    assert "搜尋" in str(excinfo.value)
    assert http.calls == []


def test_unknown_provider_is_unsupported(http):
    with pytest.raises(base.UnsupportedCapability):
        _call("does-not-exist")

    assert http.calls == []


def test_openai_400_means_capability_missing(http):
    http.push(FakeResponse(400, {"error": {"message": "web_search not enabled"}}))

    with pytest.raises(base.UnsupportedCapability):
        _call("openai")


def test_openai_403_means_capability_missing(http):
    http.push(FakeResponse(403, {"error": {"message": "tool not permitted"}}))

    with pytest.raises(base.UnsupportedCapability):
        _call("openai")


@pytest.mark.parametrize("provider", ["glm", "kimi", "openai", "gemini", "qwen", "nope"])
def test_fetch_unsupported_for_other_providers(http, provider):
    with pytest.raises(base.UnsupportedCapability):
        fetch("https://example.com/a", provider=provider, base_url=BASE, api_key=KEY)

    assert http.calls == []


def test_fetch_rejects_non_http_url(http):
    with pytest.raises(base.ResponseError):
        fetch("javascript:alert(1)", provider="deepseek", base_url=BASE, api_key=KEY)

    assert http.calls == []


@pytest.mark.parametrize("provider", PROVIDERS)
def test_missing_api_key_is_reported(http, provider):
    with pytest.raises(base.MissingApiKeyError):
        _call(provider, api_key="")

    assert http.calls == []


# ---------------------------------------------------------------------------
# deepseek fetch
# ---------------------------------------------------------------------------
def test_deepseek_fetch_parses_title_and_content(http):
    http.push(
        FakeResponse(200, {"result": {"title": "頁面標題", "content": "正文內容"}})
    )

    page = fetch("https://example.com/a?b=1", provider="deepseek", base_url=BASE, api_key=KEY)

    assert http.last["url"] == BASE + "/v1/tools/fetch"
    assert http.last["json"] == {"url": "https://example.com/a?b=1"}
    assert page.url == "https://example.com/a?b=1"
    assert page.title == "頁面標題"
    assert page.content == "正文內容"
    assert page.raw["result"]["title"] == "頁面標題"


def test_deepseek_fetch_returns_fetch_response(http):
    http.push(FakeResponse(200, {"result": {"title": "t", "content": "c"}}))

    page = fetch("https://example.com/a", provider="deepseek", base_url=BASE, api_key=KEY)

    assert isinstance(page, base.FetchResponse)
    assert isinstance(page.raw, dict) and page.raw


def test_deepseek_fetch_accepts_flat_payload(http):
    http.push(FakeResponse(200, {"title": "t", "content": "c"}))

    page = fetch("https://example.com/a", provider="deepseek", base_url=BASE, api_key=KEY)

    assert page.title == "t"
    assert page.content == "c"


def test_deepseek_fetch_missing_fields_default_to_empty(http):
    http.push(FakeResponse(200, {"result": {"content": "只有正文"}}))

    page = fetch("https://example.com/a", provider="deepseek", base_url=BASE, api_key=KEY)

    assert page.title == ""
    assert page.content == "只有正文"


def test_deepseek_fetch_requires_key(http):
    with pytest.raises(base.MissingApiKeyError):
        fetch("https://example.com/a", provider="deepseek", base_url=BASE, api_key="")


# ---------------------------------------------------------------------------
# keys never leak
# ---------------------------------------------------------------------------
def test_mask_and_redact():
    assert llm_search._mask(KEY) == "***"
    assert llm_search._mask("") == ""
    assert llm_search._mask(None) == ""
    assert KEY not in llm_search._redact(f"Authorization: Bearer {KEY}", KEY)
    assert llm_search._redact("no secret here", KEY) == "no secret here"


def test_gemini_error_body_key_is_masked(http):
    http.push(
        FakeResponse(
            400,
            payload=None,
            text=f'{{"error": {{"message": "API key not valid: {KEY}"}}}}',
        )
    )

    with pytest.raises(base.ResponseError) as excinfo:
        _call("gemini")

    assert KEY not in str(excinfo.value)
    assert "***" in str(excinfo.value)


def test_connection_error_url_key_is_masked(http, sleeps):
    leaky = requests.ConnectionError(
        f"Max retries exceeded with url: /models/gemini-2.5-pro:generateContent?key={KEY}"
    )
    http.push(leaky, leaky, leaky)

    with pytest.raises(base.UnavailableError) as excinfo:
        _call("gemini")

    assert KEY not in str(excinfo.value)


@pytest.mark.parametrize("provider", ["deepseek", "glm", "kimi"])
def test_auth_error_message_does_not_contain_key(http, provider):
    http.push(FakeResponse(401, payload=None, text=f"bad key {KEY}"))

    with pytest.raises(base.AuthError) as excinfo:
        _call(provider)

    assert KEY not in str(excinfo.value)


# ---------------------------------------------------------------------------
# timeout handling
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "requested, expected",
    [(None, 60.0), (1, 5.0), (5, 5.0), (300, 300.0), (9000, 300.0), (42.5, 42.5)],
)
def test_timeout_is_clamped(http, requested, expected):
    http.push(FakeResponse(200, _payload("deepseek")))

    _call("deepseek", timeout=requested)

    assert http.last["timeout"] == expected


def test_fetch_timeout_is_clamped(http):
    http.push(FakeResponse(200, {"title": "t", "content": "c"}))

    fetch("https://example.com/a", provider="deepseek", base_url=BASE, api_key=KEY, timeout=0.1)

    assert http.last["timeout"] == 5.0


def test_timeout_default_constant():
    assert llm_search._clamp_timeout(None) == llm_search.DEFAULT_TIMEOUT == 60.0
    assert (llm_search.MIN_TIMEOUT, llm_search.MAX_TIMEOUT) == (5.0, 300.0)
