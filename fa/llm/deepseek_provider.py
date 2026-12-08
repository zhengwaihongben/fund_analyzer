# -*- coding: utf-8 -*-
"""DeepSeek 客戶端的多供應商轉接器。

**不重寫** :mod:`fa.data.deepseek`，只是把它的函式委派過來，並把它的例外
（``DeepSeekError`` 家族）轉成 :mod:`fa.llm.base` 的共通例外，讓上層用同一套
``except LLMError`` 就能處理所有供應商。
"""

from __future__ import annotations

from typing import Any

from fa.data import deepseek as _ds
from fa.llm import base
from fa.llm.presets import PRESETS


def _translate(exc: Exception) -> base.LLMError:
    """把 DeepSeek 專屬例外換成 LLM 層的對應型別（訊息原樣保留）。"""
    message = str(exc)
    if isinstance(exc, _ds.MissingApiKeyError):
        return base.MissingApiKeyError(message)
    if isinstance(exc, _ds.DeepSeekAuthError):
        return base.AuthError(message)
    if isinstance(exc, _ds.DeepSeekRateLimitError):
        return base.RateLimitError(message)
    if isinstance(exc, _ds.DeepSeekUnavailableError):
        return base.UnavailableError(message)
    if isinstance(exc, _ds.DeepSeekResponseError):
        return base.ResponseError(message)
    return base.ResponseError(message)


def _call(func, *args, **kwargs):
    """呼叫 deepseek 模組的函式，例外一律轉譯後再拋。"""
    try:
        return func(*args, **kwargs)
    except _ds.DeepSeekError as exc:
        raise _translate(exc) from exc


def _to_search_result(item: _ds.SearchResult) -> base.SearchResult:
    return base.SearchResult(**item.to_dict())


class DeepSeekProvider:
    """:class:`fa.llm.base.LLMClient` 的 DeepSeek 實作。

    ``chat`` / ``search`` / ``fetch`` / ``list_models`` / ``resolve_model`` /
    ``api_key`` 全部轉呼叫 :mod:`fa.data.deepseek`；``supports`` 依
    :data:`fa.llm.presets.PRESETS` 回答。
    """

    provider_id = "deepseek"

    def __init__(self) -> None:
        self.preset = PRESETS["deepseek"]

    # ------------------------------------------------------------ 金鑰 -----

    def api_key(self) -> str:
        return _call(_ds.api_key)

    # ------------------------------------------------------------ 能力 -----

    def supports(self, capability: str) -> bool:
        return (capability or "").strip().lower() in self.preset.capabilities

    # ------------------------------------------------------------ 對話 -----

    def chat(self, messages: list[dict], *, model: str = "",
             temperature: float = 0.3, max_tokens: int = 2000,
             timeout: float | None = None,
             response_format: dict | None = None,
             thinking: dict | None = None) -> base.ChatResult:
        # fa.data.deepseek 沒有 thinking 開關（DeepSeek 的 reasoning 由模型決定），
        # 參數收下但不往下傳，維持介面一致。
        model_name = (model or "").strip() or self.resolve_model()
        result = _call(
            _ds.chat,
            messages,
            model=model_name,
            temperature=temperature,
            max_tokens=max_tokens,
            timeout=timeout,
            response_format=response_format,
        )
        return base.ChatResult(
            text=result.text,
            model=result.model,
            citations=tuple(dict(item) for item in result.citations),
            usage=dict(result.usage),
            raw=result.raw,
        )

    # ------------------------------------------------------------ 搜尋 -----

    def search(self, query: str, *, count: int = 10,
               need_content: bool = False,
               timeout: float | None = None) -> base.SearchResponse:
        result = _call(
            _ds.search,
            query,
            count=count,
            need_content=need_content,
            timeout=timeout,
        )
        return base.SearchResponse(
            query=result.query,
            results=tuple(_to_search_result(item) for item in result.results),
            raw=result.raw,
            provider=self.provider_id,
        )

    def fetch(self, url: str, *, timeout: float | None = None) -> base.FetchResponse:
        result = _call(_ds.fetch, url, timeout=timeout)
        return base.FetchResponse(
            url=result.url,
            title=result.title,
            content=result.content,
            raw=result.raw,
        )

    # ------------------------------------------------------------ 模型 -----

    def list_models(self, *, timeout: float | None = None,
                    api_key: str | None = None) -> list[str]:
        return _call(_ds.list_models, timeout=timeout, api_key=api_key)

    def resolve_model(self, preferred: str | None = None, *,
                      allow_network: bool = True) -> str:
        return _call(_ds.resolve_model, preferred, allow_network=allow_network)


__all__ = ["DeepSeekProvider"]
