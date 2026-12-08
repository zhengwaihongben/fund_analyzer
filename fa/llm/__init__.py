# -*- coding: utf-8 -*-
"""多供應商 LLM 層的公開入口。

上層（fa/analysis、fa/gui）只該 import 這裡：

* :func:`active_provider` —— 設定檔 ``llm.provider`` 指的供應商 id（預設
  ``"deepseek"``）；
* :func:`get_client` —— 依 id 建一個客戶端（deepseek 走
  :class:`fa.llm.deepseek_provider.DeepSeekProvider`，其餘走
  :class:`fa.llm.openai_compat.OpenAICompatProvider`）；
* :func:`default_client` —— 同上但依 :func:`active_provider` 快取一份，
  一般流程用它就不必每次判斷供應商；設定改變後呼叫 :func:`reset_client`。

資料容器與例外都從 :mod:`fa.llm.base` 轉出，呼叫端不需要知道實作在哪個模組。
"""

from __future__ import annotations

from fa.config import user_config
from fa.llm.base import (
    AuthError,
    ChatResult,
    FetchResponse,
    LLMClient,
    LLMError,
    MissingApiKeyError,
    RateLimitError,
    ResponseError,
    SearchResponse,
    SearchResult,
    UnavailableError,
    UnsupportedCapability,
)
from fa.llm.deepseek_provider import DeepSeekProvider
from fa.llm.openai_compat import OpenAICompatProvider
from fa.llm.presets import PRESETS, ProviderPreset
from fa.llm.registry import available_providers, get_preset
from fa.utils.logging_setup import get_logger

log = get_logger(__name__)


# 依 active_provider() 快取；None 表示還沒建或剛被 reset。
_CLIENT: LLMClient | None = None


def active_provider() -> str:
    """設定檔選定的供應商 id；沒設定時回 ``"deepseek"``。"""
    provider = user_config.get_llm_settings().get("provider") or "deepseek"
    return str(provider).strip().lower() or "deepseek"


def get_client(provider: str | None = None) -> LLMClient:
    """建一個 ``provider`` 的客戶端；``None`` 表示用 :func:`active_provider`。

    未知 id 由 :func:`fa.llm.registry.get_preset` 拋 :class:`ValueError`（訊息
    會列出可用 id），這裡不吞掉。
    """
    provider_id = (provider or active_provider() or "deepseek").strip().lower()
    get_preset(provider_id)  # 未知 id 在這裡拋 ValueError

    if provider_id == "deepseek":
        return DeepSeekProvider()
    return OpenAICompatProvider(get_preset(provider_id))


def default_client() -> LLMClient:
    """依 :func:`active_provider` 快取的客戶端（第一次呼叫才建）。"""
    global _CLIENT
    if _CLIENT is None:
        _CLIENT = get_client()
    return _CLIENT


def reset_client() -> None:
    """清掉 :func:`default_client` 的快取（測試或設定變更後呼叫）。"""
    global _CLIENT
    _CLIENT = None


# ---------------------------------------------------------------------------
# 統一門面：上層不必知道是哪一家，也不必自己處理能力差異與回退
# ---------------------------------------------------------------------------
_DEFAULT_PROVIDER = "deepseek"

# 先把 ``fa.llm.search`` 子模組載進來：Python 在子模組**第一次**被 import 時會把
# 父套件的同名屬性換成模組物件。若那發生在 :func:`search` 定義之後，
# ``llm.search(...)`` 會突然變成「module object is not callable」。提前載入之後，
# 下面定義的門面函式才是 ``fa.llm.search`` 的最終值。
from fa.llm import search as _search_module  # noqa: E402,F401  (只為載入子模組)


def _provider_id(provider: str | None) -> str:
    """把 ``None``／空白收斂成目前選定的供應商 id。"""
    return str(provider or active_provider() or _DEFAULT_PROVIDER).strip().lower()


def _provider_search_endpoint(provider_id: str) -> tuple[str, str]:
    """回傳 ``(base_url, api_key)``：設定檔優先，沒有就用 preset 的預設值。

    缺金鑰時回空字串，讓 :mod:`fa.llm.search` 自己拋
    :class:`MissingApiKeyError`（門面只負責組參數，不重複判定）。
    """
    preset = get_preset(provider_id)
    try:
        settings = user_config.get_llm_provider_settings(provider_id) or {}
    except Exception as exc:  # noqa: BLE001 - 設定檔壞掉時退回 preset
        log.warning("讀取 %s 的 LLM 設定失敗：%s", provider_id, exc)
        settings = {}
    base_url = str(settings.get("base_url") or preset.base_url or "")
    try:
        api_key, _source = user_config.resolve_llm_api_key(provider_id)
    except Exception as exc:  # noqa: BLE001 - 缺 key 由 search 端回報
        log.warning("解析 %s 的 API key 失敗：%s", provider_id, exc)
        api_key = ""
    return base_url, str(api_key or "")


def _search_once(provider_id: str, query: str, count: int,
                 need_content: bool, timeout: float | None) -> SearchResponse:
    """真正跑一次搜尋；非 deepseek 一律走 :mod:`fa.llm.search`。"""
    if provider_id == _DEFAULT_PROVIDER:
        return get_client(_DEFAULT_PROVIDER).search(query, count=count)

    from fa.llm.search import search as _provider_search

    base_url, api_key = _provider_search_endpoint(provider_id)
    return _provider_search(
        query,
        provider=provider_id,
        base_url=base_url,
        api_key=api_key,
        count=count,
        need_content=need_content,
        timeout=timeout,
    )


def search(
    query: str,
    *,
    provider: str | None = None,
    count: int = 10,
    need_content: bool = False,
    timeout: float | None = None,
    fallback: str | None = "deepseek",
) -> SearchResponse:
    """用指定（或目前選定）的供應商搜尋；不支援時可回退 ``fallback``。

    回傳的 :attr:`SearchResponse.provider` 一定反映**實際**服務的供應商，
    呼叫端寫資料庫時該用它，而不是自己傳進來的 id。
    """
    provider_id = _provider_id(provider)
    try:
        return _search_once(provider_id, query, count, need_content, timeout)
    except (UnsupportedCapability, MissingApiKeyError) as exc:
        target = str(fallback or "").strip().lower()
        if not target or target == provider_id:
            raise
        log.warning("%s 無法搜尋（%s），改用 %s 重試。",
                    provider_id, exc, target)
        return _search_once(target, query, count, need_content, timeout)


def chat(
    messages: list[dict],
    *,
    provider: str | None = None,
    model: str = "",
    temperature: float = 0.3,
    max_tokens: int = 2000,
    timeout: float | None = None,
    response_format: dict | None = None,
    thinking: dict | None = None,
) -> ChatResult:
    """用指定供應商做一次對話補全；``model`` 留空時用該家預設模型。

    ``thinking`` 只有部分供應商支援（DeepSeek 的 reasoning 開關）；不支援的
    實作會忽略它，不會拋錯。
    """
    provider_id = _provider_id(provider)
    client = get_client(provider_id)
    kwargs: dict = {
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    kwargs["model"] = str(model or get_preset(provider_id).default_model or "")
    if timeout is not None:
        kwargs["timeout"] = timeout
    if response_format is not None:
        kwargs["response_format"] = response_format
    if thinking is not None:
        kwargs["thinking"] = thinking
    return client.chat(messages, **kwargs)


def resolve_model(preferred: str | None = None, *,
                  provider: str | None = None) -> str:
    """解析實際要用的模型名稱；deepseek 沿用舊 client 的解析邏輯。"""
    provider_id = _provider_id(provider)
    if provider_id == _DEFAULT_PROVIDER:
        client = get_client(_DEFAULT_PROVIDER)
        resolver = getattr(client, "resolve_model", None)
        if callable(resolver):
            try:
                return str(resolver(preferred, allow_network=False))
            except TypeError:
                try:
                    return str(resolver())
                except Exception as exc:  # noqa: BLE001 - 退回預設模型即可
                    log.warning("解析 deepseek 模型名稱失敗：%s", exc)
            except Exception as exc:  # noqa: BLE001 - 退回預設模型即可
                log.warning("解析 deepseek 模型名稱失敗：%s", exc)
        return str(getattr(client, "_DEFAULT_MODEL", "") or
                   get_preset(_DEFAULT_PROVIDER).default_model)

    preset = get_preset(provider_id)
    try:
        settings = user_config.get_llm_provider_settings(provider_id) or {}
    except Exception as exc:  # noqa: BLE001 - 設定檔壞掉時用 preset
        log.warning("讀取 %s 的 LLM 設定失敗：%s", provider_id, exc)
        settings = {}
    return str(settings.get("model") or preset.default_model or preferred or "")


def describe_provider(provider: str | None = None) -> dict:
    """回傳目前供應商的摘要 ``{id,label,model,base_url,source}``（給 GUI 顯示）。"""
    provider_id = _provider_id(provider)
    preset = get_preset(provider_id)
    base_url, _api_key = _provider_search_endpoint(provider_id)
    try:
        _key, source = user_config.resolve_llm_api_key(provider_id)
    except Exception as exc:  # noqa: BLE001 - 只影響顯示
        log.warning("解析 %s 的 API key 來源失敗：%s", provider_id, exc)
        source = ""
    return {
        "id": provider_id,
        "label": preset.label,
        "model": resolve_model(None, provider=provider_id),
        "base_url": base_url,
        "source": str(source or ""),
    }


__all__ = [
    "AuthError",
    "ChatResult",
    "DeepSeekProvider",
    "FetchResponse",
    "LLMClient",
    "LLMError",
    "MissingApiKeyError",
    "OpenAICompatProvider",
    "PRESETS",
    "ProviderPreset",
    "RateLimitError",
    "ResponseError",
    "SearchResponse",
    "SearchResult",
    "UnavailableError",
    "UnsupportedCapability",
    "active_provider",
    "available_providers",
    "chat",
    "default_client",
    "describe_provider",
    "get_client",
    "get_preset",
    "reset_client",
    "resolve_model",
    "search",
]
