# -*- coding: utf-8 -*-
"""多供應商 LLM 層的共用契約：例外、資料容器與客戶端 Protocol。

這一層只定義「長什麼樣子」，不碰網路也不讀設定：

* 例外樹 —— 呼叫端只要認得 :class:`LLMError` 就能攔下所有供應商錯誤，
  需要分流時再看 :class:`AuthError` / :class:`RateLimitError` /
  :class:`UnavailableError` / :class:`ResponseError` /
  :class:`MissingApiKeyError` / :class:`UnsupportedCapability`；
* 資料容器 —— :class:`SearchResult`、:class:`SearchResponse`、
  :class:`ChatResult`、:class:`FetchResponse` 全部是 frozen dataclass，
  各家供應商的回應在這裡收斂成同一組欄位；
* :class:`LLMClient` —— 供應商客戶端必須滿足的結構（``typing.Protocol``），
  各家實作見 :mod:`fa.llm.deepseek_provider` 與 :mod:`fa.llm.openai_compat`。

這個檔案刻意不 import 其他 ``fa`` 模組，讓它成為依賴圖的最底層。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


# ---------------------------------------------------------------- 例外 -----

class LLMError(Exception):
    """LLM 層所有錯誤的基底類別。"""


class MissingApiKeyError(LLMError):
    """找不到該供應商的 API key。"""


class AuthError(LLMError):
    """API key 無效或沒有該端點的權限（HTTP 401/403）。"""


class RateLimitError(LLMError):
    """重試之後仍然被限流（HTTP 429）。"""


class UnavailableError(LLMError):
    """服務暫時不可用：5xx、連線中斷或逾時。"""


class ResponseError(LLMError):
    """回應格式不對，或是不該重試的 4xx。"""


class UnsupportedCapability(LLMError):
    """這個供應商不支援要求的端點／能力。"""


# ---------------------------------------------------------------- 容器 -----

@dataclass(frozen=True)
class SearchResult:
    """一筆搜尋結果。

    ``authority`` 由低到高是 -1..4（>=3 視為高權威），``rerank_score`` 是
    0..3 的相關性分數（>=1.5 視為高品質）。缺欄位時填中性值，不猜。
    """

    title: str = ""
    url: str = ""
    snippet: str = ""
    summary: str = ""
    content: str = ""
    date: str = ""
    authority: int = -1
    rerank_score: float = 0.0
    site_name: str = ""

    @property
    def is_authoritative(self) -> bool:
        return self.authority >= 3

    @property
    def is_high_quality(self) -> bool:
        return self.rerank_score >= 1.5

    def to_dict(self) -> dict[str, Any]:
        """轉回純 dict，可直接 ``json.dumps``。"""
        return {
            "title": self.title,
            "url": self.url,
            "snippet": self.snippet,
            "summary": self.summary,
            "content": self.content,
            "date": self.date,
            "authority": self.authority,
            "rerank_score": self.rerank_score,
            "site_name": self.site_name,
        }


@dataclass(frozen=True)
class SearchResponse:
    """一次搜尋的結果集合；``raw`` 保留上游原始 payload 以便日後補欄位。"""

    query: str
    results: tuple[SearchResult, ...] = ()
    raw: dict[str, Any] = field(default_factory=dict)
    provider: str = ""

    @property
    def is_empty(self) -> bool:
        return not self.results

    def to_dict(self) -> dict[str, Any]:
        """轉成純 dict（``results`` 是 list[dict]）。"""
        return {
            "query": self.query,
            "results": [item.to_dict() for item in self.results],
            "raw": self.raw,
            "provider": self.provider,
        }


@dataclass(frozen=True)
class ChatResult:
    """一次對話補全的結果，附上從 content annotations 抽出的引用。"""

    text: str
    model: str = ""
    citations: tuple[dict[str, Any], ...] = ()
    usage: dict[str, Any] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class FetchResponse:
    """抓取單一網址的結果；``raw`` 保留完整 payload。"""

    url: str
    title: str = ""
    content: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


# ------------------------------------------------------------- 客戶端 -----

class LLMClient(Protocol):
    """各家供應商客戶端的共同介面。

    實作端只要提供這些屬性／方法即可被 :func:`fa.llm.get_client` 回傳；
    不支援的端點一律拋 :class:`UnsupportedCapability`，不要靜默回空結果。
    """

    provider_id: str

    def chat(self, messages: list[dict], *, model: str = "",
             temperature: float = 0.3, max_tokens: int = 2000,
             timeout: float | None = None,
             response_format: dict | None = None,
             thinking: dict | None = None) -> ChatResult:
        ...

    def search(self, query: str, *, count: int = 10,
               need_content: bool = False,
               timeout: float | None = None) -> SearchResponse:
        ...

    def fetch(self, url: str, *, timeout: float | None = None) -> FetchResponse:
        ...

    def list_models(self, *, timeout: float | None = None,
                    api_key: str | None = None) -> list[str]:
        ...

    def resolve_model(self, preferred: str | None = None, *,
                      allow_network: bool = True) -> str:
        ...

    def api_key(self) -> str:
        ...

    def supports(self, capability: str) -> bool:
        ...


__all__ = [
    "AuthError",
    "ChatResult",
    "FetchResponse",
    "LLMClient",
    "LLMError",
    "MissingApiKeyError",
    "RateLimitError",
    "ResponseError",
    "SearchResponse",
    "SearchResult",
    "UnavailableError",
    "UnsupportedCapability",
]
