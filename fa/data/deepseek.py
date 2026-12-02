# -*- coding: utf-8 -*-
"""DeepSeek 公開 API 的輕量客戶端。

只依賴 ``requests``，包住四個端點：

* ``GET  {base}/v1/models``            列出可用模型；
* ``POST {base}/v1/tools/search``      網頁搜尋（支援 site:/after: 等運算子）；
* ``POST {base}/v1/tools/fetch``       抓取單一網址的正文；
* ``POST {base}/v1/chat/completions``  對話補全，並抽出回覆裡的 URL 引用。

設定走環境變數，金鑰另外接受使用者設定檔（見 :mod:`fa.config.user_config`）：

* ``FA_DEEPSEEK_API_KEY``（沒設定時退回 ``DEEPSEEK_API_KEY``）—— 最優先；
* 兩個環境變數都沒有時，讀使用者設定檔的 ``deepseek.api_key``（Windows：
  ``%APPDATA%\\FundAnalyzer\\config.json``，其他平台：
  ``~/.config/fund_analyzer/config.json``），由 GUI 的「設定」按鈕或
  ``python scripts/set_api_key.py --set`` 寫入；
* ``FA_DEEPSEEK_BASE_URL`` —— 預設 ``https://api.deepseek.com``；
* ``FA_DEEPSEEK_TIMEOUT`` —— 單次請求秒數，預設 60，夾在 5..300；
* ``FA_NEWS_MODEL`` —— 覆寫模型選擇（見 :func:`resolve_model`）。

API key 只會放進 ``Authorization`` 標頭，不進 URL 也不進日誌；錯誤訊息只帶
狀態碼與截斷後的回應片段（同樣會把 key 遮掉）。429 / 5xx / 連線中斷 / 逾時
會退避重試（共 3 次，等待 1 秒、2 秒），其餘 4xx 直接拋錯。
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
import os
import time
from typing import Any, Iterator

import requests

from fa.config import user_config
from fa.utils.logging_setup import get_logger


log = get_logger(__name__)  # 等同 logging.getLogger("fa.data.deepseek")

_DEFAULT_BASE_URL = "https://api.deepseek.com"
_DEFAULT_TIMEOUT = 60.0
_TIMEOUT_MIN = 5.0
_TIMEOUT_MAX = 300.0
_DEFAULT_MODEL = "deepseek-flash"
_MAX_QUERY_CHARS = 128
_COUNT_DEFAULT = 10
_COUNT_MIN = 1
_COUNT_MAX = 50
_ATTEMPTS = 3
_BACKOFF_SECONDS = (1.0, 2.0)
# 只有這些狀態碼值得重試；429 重試用盡後另外拋 RateLimitError。
_RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
_BODY_SNIPPET_CHARS = 500

# 測試可替換成假的 sleep，避免真的等待。
_sleep = time.sleep

# 已發現的模型清單；``None`` 表示還沒問過網路（空 list 也算問過了）。
_MODEL_CACHE: list[str] | None = None


# ---------------------------------------------------------------- 例外 -----

class DeepSeekError(Exception):
    """DeepSeek 客戶端所有錯誤的基底類別。"""


class MissingApiKeyError(DeepSeekError):
    """環境變數裡找不到 API key。"""


class DeepSeekAuthError(DeepSeekError):
    """API key 無效或沒有該端點的權限（HTTP 401/403）。"""


class DeepSeekRateLimitError(DeepSeekError):
    """重試之後仍然被限流（HTTP 429）。"""


class DeepSeekUnavailableError(DeepSeekError):
    """服務暫時不可用：5xx、連線中斷或逾時。"""


class DeepSeekResponseError(DeepSeekError):
    """回應格式不對，或是不該重試的 4xx。"""


# ------------------------------------------------------------ 基本設定 -----

def api_key() -> str:
    """目前生效的 DeepSeek API key。

    來源優先序由 :func:`fa.config.user_config.resolve_api_key` 決定：環境變數
    （``FA_DEEPSEEK_API_KEY`` → ``DEEPSEEK_API_KEY``）優先，其次是使用者設定檔。
    兩者都沒有時拋 :class:`MissingApiKeyError`，訊息裡說明 GUI 與 CLI 兩種設定方式。
    """
    key, source = user_config.resolve_api_key()
    if key:
        # 只記錄來源類別，key 本身永遠不進日誌。
        log.debug("DeepSeek API key 來源：%s", user_config.source_label(source))
        return key

    raise MissingApiKeyError(
        "未設定 DeepSeek API key。設定方式："
        "（1）在 GUI 主視窗按「設定」輸入金鑰並儲存；"
        "（2）或執行 python scripts/set_api_key.py --set。"
        "CI／臨時執行也可以設環境變數 FA_DEEPSEEK_API_KEY=sk-...（優先於設定檔）。"
    )


def _secret_for_request(override: str | None = None) -> str:
    """這一次請求要用的金鑰：呼叫端給的就用它，否則走 :func:`api_key`。

    「測試連線」會在金鑰還沒儲存時直接帶入使用者剛輸入的值，所以覆寫值也走
    同一套正規化（去空白／引號／零寬字元），免得貼上的雜訊讓上游回 401。
    覆寫值正規化後是空的就當作沒給，退回已儲存的金鑰。
    """
    if override:
        cleaned = user_config.normalise_api_key(override)
        if cleaned:
            return cleaned
    return api_key()


def base_url() -> str:
    """API 根網址，保證沒有結尾斜線。"""
    raw = (os.environ.get("FA_DEEPSEEK_BASE_URL") or "").strip()
    return (raw or _DEFAULT_BASE_URL).rstrip("/")


def request_timeout() -> float:
    """單次請求逾時秒數，預設 60，夾在 5..300 之間。"""
    raw = (os.environ.get("FA_DEEPSEEK_TIMEOUT") or "").strip()
    if not raw:
        return _DEFAULT_TIMEOUT
    try:
        value = float(raw)
    except ValueError:
        log.warning("FA_DEEPSEEK_TIMEOUT 不是數字（%r），改用預設 %.0f 秒", raw, _DEFAULT_TIMEOUT)
        return _DEFAULT_TIMEOUT
    if not math.isfinite(value):
        log.warning("FA_DEEPSEEK_TIMEOUT 不是有限數（%r），改用預設 %.0f 秒", raw, _DEFAULT_TIMEOUT)
        return _DEFAULT_TIMEOUT
    return min(max(value, _TIMEOUT_MIN), _TIMEOUT_MAX)


def _resolve_timeout(timeout: float | None) -> float:
    """呼叫端給的 timeout 優先；不合理時退回環境變數／預設值。"""
    if timeout is None:
        return request_timeout()
    try:
        value = float(timeout)
    except (TypeError, ValueError):
        return request_timeout()
    if not math.isfinite(value) or value <= 0:
        return request_timeout()
    return value


# -------------------------------------------------------------- 傳輸層 -----

def _response_text(resp: Any) -> str:
    """盡量取出回應原文；取不到就回空字串，不要因為診斷資訊再拋一次錯。"""
    try:
        text = resp.text
    except Exception:  # noqa: BLE001 - 診斷用，失敗就算了
        return ""
    return text if isinstance(text, str) else ""


def _redact(text: str, secret: str) -> str:
    """把意外出現在訊息裡的 key 遮掉；空字串不處理。"""
    if secret and secret in text:
        return text.replace(secret, "***")
    return text


def _body_snippet(resp: Any, secret: str) -> str:
    """回應片段（截斷到約 500 字），用來放進錯誤訊息。"""
    text = _redact(_response_text(resp), secret).strip()
    if len(text) <= _BODY_SNIPPET_CHARS:
        return text
    return text[:_BODY_SNIPPET_CHARS] + "…"


def _decode_json(resp: Any, path: str, secret: str) -> dict[str, Any]:
    """把回應解析成 dict；格式不對就當成上游壞掉。"""
    try:
        data = resp.json()
    except ValueError as exc:
        raise DeepSeekResponseError(
            f"DeepSeek {path} 回應不是合法 JSON：{_body_snippet(resp, secret)}"
        ) from exc
    if not isinstance(data, dict):
        raise DeepSeekResponseError(
            f"DeepSeek {path} 回應不是 JSON 物件（{type(data).__name__}）"
        )
    return data


def _request(method: str, path: str, *, payload: dict[str, Any] | None = None,
             timeout: float | None = None,
             api_key: str | None = None) -> dict[str, Any]:
    """發一次請求並回傳解析後的 JSON；暫時性錯誤會退避重試。

    ``api_key`` 是選用的覆寫值（GUI 的「測試連線」在還沒儲存時用），沒給就
    走 :func:`api_key`。不論金鑰從哪裡來，都會被遮罩後才寫進日誌或例外訊息。

    重試規則：429 / 500 / 502 / 503 / 504 以及連線中斷、逾時，共 3 次，
    等待 1 秒、2 秒。401/403 立刻拋 :class:`DeepSeekAuthError`，其餘 4xx
    立刻拋 :class:`DeepSeekResponseError`（附截斷後的回應片段）。
    """
    # 參數名 ``api_key`` 刻意跟模組層函式同名（對外合約），這裡只當值用，
    # 解析一律走 _secret_for_request()。
    secret = _secret_for_request(api_key)
    url = f"{base_url()}{path}"
    seconds = _resolve_timeout(timeout)
    headers = {
        "Authorization": f"Bearer {secret}",
        "Content-Type": "application/json",
    }

    last_reason = "未知原因"
    last_status = 0

    for attempt in range(1, _ATTEMPTS + 1):
        try:
            if payload is None:
                resp = requests.request(method, url, headers=headers, timeout=seconds)
            else:
                resp = requests.request(
                    method, url, headers=headers, json=payload, timeout=seconds
                )
        except (requests.ConnectionError, requests.Timeout) as exc:
            last_status = 0
            last_reason = f"連線失敗（{type(exc).__name__}）"
            log.debug("%s %s 第 %d/%d 次失敗：%s",
                      method, path, attempt, _ATTEMPTS, last_reason)
        except requests.RequestException as exc:
            # 例如重導向過多：不是暫時性錯誤，重試也沒用。
            raise DeepSeekUnavailableError(
                f"呼叫 DeepSeek {path} 失敗（{type(exc).__name__}）："
                f"{_redact(str(exc), secret)}"
            ) from exc
        else:
            status = resp.status_code
            if 200 <= status < 300:
                return _decode_json(resp, path, secret)
            if status in (401, 403):
                log.debug("DeepSeek %s 認證失敗（HTTP %d）", path, status)
                raise DeepSeekAuthError(
                    f"DeepSeek 拒絕了請求（HTTP {status}）："
                    f"請確認 FA_DEEPSEEK_API_KEY 是否有效、是否有 {path} 的權限。"
                    f"回應：{_body_snippet(resp, secret)}"
                )
            if status in _RETRY_STATUSES:
                last_status = status
                last_reason = f"HTTP {status}"
                log.debug("%s %s 第 %d/%d 次得到 HTTP %d",
                          method, path, attempt, _ATTEMPTS, status)
            else:
                raise DeepSeekResponseError(
                    f"DeepSeek 回應異常（HTTP {status}）：{_body_snippet(resp, secret)}"
                )

        if attempt < _ATTEMPTS:
            wait = _BACKOFF_SECONDS[min(attempt - 1, len(_BACKOFF_SECONDS) - 1)]
            log.debug("DeepSeek 暫時不可用（%s），%.0f 秒後重試（第 %d/%d 次）",
                      last_reason, wait, attempt, _ATTEMPTS)
            _sleep(wait)

    if last_status == 429:
        raise DeepSeekRateLimitError(
            f"DeepSeek 連續 {_ATTEMPTS} 次回應 HTTP 429（請求過於頻繁），"
            "已停止重試，請稍後再試或降低呼叫頻率。"
        )
    raise DeepSeekUnavailableError(
        f"DeepSeek 連續 {_ATTEMPTS} 次不可用（最後原因：{last_reason}），請稍後再試。"
    )


# ---------------------------------------------------------------- 模型 -----

def _reset_model_cache() -> None:
    """清空模型清單快取（測試用；正式流程不需要呼叫）。"""
    global _MODEL_CACHE
    _MODEL_CACHE = None


def list_models(*, timeout: float | None = None,
                api_key: str | None = None) -> list[str]:
    """列出可用模型 id，排序後回傳（同樣的帳號永遠拿到同樣順序）。

    ``api_key`` 可選：給了就用它打（GUI「測試連線」在尚未儲存時用），
    沒給就用已設定的金鑰。
    """
    payload = _request("GET", "/v1/models", timeout=timeout, api_key=api_key)
    data = payload.get("data")
    ids: list[str] = []
    if isinstance(data, list):
        for item in data:
            if not isinstance(item, dict):
                continue
            model_id = item.get("id")
            if isinstance(model_id, str) and model_id.strip():
                ids.append(model_id.strip())
    if not ids:
        log.warning("DeepSeek /v1/models 回應裡沒有可用的模型 id")
        return []
    return sorted(ids)


def _discovered_models(*, timeout: float | None = None) -> list[str]:
    """問過一次就把模型清單留在模組層，之後不再打網路。"""
    global _MODEL_CACHE
    if _MODEL_CACHE is None:
        _MODEL_CACHE = list(list_models(timeout=timeout))
    return list(_MODEL_CACHE)


def resolve_model(preferred: str | None = None, *,
                  allow_network: bool = True) -> str:
    """決定要用哪個模型。

    順序：``FA_NEWS_MODEL`` → ``preferred`` → 清單裡有 ``deepseek-flash``
    就用它 → 清單第一個 id → ``deepseek-flash``。``allow_network=False``
    時跳過網路，只回傳環境變數／參數／預設值中第一個有值的。
    """
    env_model = (os.environ.get("FA_NEWS_MODEL") or "").strip()
    if env_model:
        return env_model

    candidate = (preferred or "").strip()
    if candidate:
        return candidate

    if allow_network:
        try:
            models = _discovered_models()
        except DeepSeekError as exc:
            # 模型探測失敗不該讓整個流程停擺，退回預設模型。
            log.warning("無法取得 DeepSeek 模型清單（%s），改用預設 %s",
                        exc, _DEFAULT_MODEL)
            models = []
        if _DEFAULT_MODEL in models:
            return _DEFAULT_MODEL
        if models:
            log.debug("DeepSeek 沒有 %s，改用清單第一個模型 %s",
                      _DEFAULT_MODEL, models[0])
            return models[0]

    return _DEFAULT_MODEL


# ---------------------------------------------------------------- 解析 -----

def _as_text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _as_int(value: Any, default: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_float(value: Any, default: float) -> float:
    if isinstance(value, bool):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _first_text(payload: dict[str, Any], keys: tuple[str, ...]) -> str:
    """在回應（含常見的 data/result 巢狀層）裡找第一個非空字串。"""
    layers: list[dict[str, Any]] = [payload]
    for nested_key in ("data", "result", "page"):
        inner = payload.get(nested_key)
        if isinstance(inner, dict):
            layers.append(inner)
    for layer in layers:
        for key in keys:
            text = _as_text(layer.get(key))
            if text:
                return text
    return ""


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

    @property
    def is_empty(self) -> bool:
        return not self.results


def _parse_search_result(item: Any) -> SearchResult | None:
    """把一筆原始結果轉成 :class:`SearchResult`；沒有可用網址就丟掉。"""
    if not isinstance(item, dict):
        return None
    url = _as_text(item.get("url"))
    if not url.startswith(("http://", "https://")):
        return None
    return SearchResult(
        title=_as_text(item.get("title")),
        url=url,
        snippet=_as_text(item.get("snippet")),
        summary=_as_text(item.get("summary")),
        content=_as_text(item.get("content")),
        date=_as_text(item.get("date")),
        authority=_as_int(item.get("authority"), -1),
        rerank_score=_as_float(item.get("rerank_score"), 0.0),
        site_name=_as_text(item.get("site_name")),
    )


def search(query: str, *, count: int = _COUNT_DEFAULT,
           need_content: bool = False, ori_question: str | None = None,
           timeout: float | None = None) -> SearchResponse:
    """呼叫 ``/v1/tools/search``。

    查詢字串會先去頭尾空白，必須 1..128 字元；太長直接拋 ``ValueError``，
    這裡不替呼叫端截斷（截斷後的語意由呼叫端決定）。
    """
    text = _as_text(query)
    if not text:
        raise ValueError("搜尋字串不能為空")
    if len(text) > _MAX_QUERY_CHARS:
        raise ValueError(
            f"搜尋字串有 {len(text)} 字元，超過上限 {_MAX_QUERY_CHARS} 字元，請先自行縮短"
        )

    size = min(max(_as_int(count, _COUNT_DEFAULT), _COUNT_MIN), _COUNT_MAX)
    body: dict[str, Any] = {
        "query": text,
        "count": size,
        "need_content": bool(need_content),
    }
    question = _as_text(ori_question)
    if question:
        body["ori_question"] = question

    payload = _request("POST", "/v1/tools/search", payload=body, timeout=timeout)

    raw_results = payload.get("results")
    results: list[SearchResult] = []
    if isinstance(raw_results, list):
        for item in raw_results:
            parsed = _parse_search_result(item)
            if parsed is not None:
                results.append(parsed)

    log.info("DeepSeek 搜尋完成：查詢 %d 字元，取回 %d 筆結果（count=%d）",
             len(text), len(results), size)
    return SearchResponse(query=text, results=tuple(results), raw=payload)


@dataclass(frozen=True)
class FetchResponse:
    """``/v1/tools/fetch`` 的結果；``raw`` 保留完整 payload。"""

    url: str
    title: str = ""
    content: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


def fetch(url: str, *, timeout: float | None = None) -> FetchResponse:
    """抓取單一網址的正文。"""
    text = _as_text(url)
    if not text.startswith(("http://", "https://")):
        raise ValueError("需要完整的 http(s) 網址才能抓取")

    payload = _request("POST", "/v1/tools/fetch", payload={"url": text},
                       timeout=timeout)
    title = _first_text(payload, ("title", "name"))
    content = _first_text(payload, ("content", "text", "markdown", "body"))
    if not content:
        log.warning("DeepSeek fetch 沒有回傳正文：%s", text[:120])
    else:
        log.info("DeepSeek fetch 完成：%s（%d 字元）", text[:120], len(content))
    return FetchResponse(url=text, title=title, content=content, raw=payload)


@dataclass(frozen=True)
class ChatResult:
    """一次對話補全的結果，附上從 content annotations 抽出的引用。"""

    text: str
    model: str = ""
    citations: tuple[dict[str, Any], ...] = ()
    usage: dict[str, Any] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)


def _content_parts(content: Any) -> Iterator[dict[str, Any]]:
    if isinstance(content, list):
        for part in content:
            if isinstance(part, dict):
                yield part


def _content_text(content: Any) -> str:
    """content 可能是字串，也可能是 [{"type":"text","text":...}] 的分段。"""
    if isinstance(content, str):
        return content
    chunks = []
    for part in _content_parts(content):
        piece = part.get("text")
        if isinstance(piece, str):
            chunks.append(piece)
    return "".join(chunks)


def _iter_annotations(message: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """走訪 message 及其 content 分段上的 annotations。"""
    for part in _content_parts(message.get("content")):
        annotations = part.get("annotations")
        if isinstance(annotations, list):
            for annotation in annotations:
                if isinstance(annotation, dict):
                    yield annotation
    annotations = message.get("annotations")
    if isinstance(annotations, list):
        for annotation in annotations:
            if isinstance(annotation, dict):
                yield annotation


def _normalise_citation(annotation: dict[str, Any]) -> dict[str, Any] | None:
    """把兩種 annotation 形狀收斂成同一組欄位；沒有網址就回傳 None。

    官方文件給的是平舖的 ``{"type","url","title","cited_text"}``，但 OpenAI
    相容層有時會把欄位包在 ``url_citation`` / ``web_search_result_location``
    底下，兩種都吃。
    """
    kind = _as_text(annotation.get("type"))
    payload = annotation.get(kind) if kind else None
    if not isinstance(payload, dict):
        payload = {}

    url = _as_text(annotation.get("url")) or _as_text(payload.get("url"))
    if not url:
        return None

    citation: dict[str, Any] = {
        "type": kind or "url_citation",
        "url": url,
        "title": _as_text(annotation.get("title")) or _as_text(payload.get("title")),
    }
    cited_text = (_as_text(annotation.get("cited_text"))
                  or _as_text(payload.get("cited_text")))
    if cited_text:
        citation["cited_text"] = cited_text
    return citation


def _collect_citations(payload: dict[str, Any]) -> tuple[dict[str, Any], ...]:
    """從每個 choice 的 message 抽引用，依 url 去重、保留出現順序。"""
    citations: list[dict[str, Any]] = []
    seen: set[str] = set()
    choices = payload.get("choices")
    if not isinstance(choices, list):
        return ()
    for choice in choices:
        if not isinstance(choice, dict):
            continue
        message = choice.get("message")
        if not isinstance(message, dict):
            continue
        for annotation in _iter_annotations(message):
            citation = _normalise_citation(annotation)
            if citation is None or citation["url"] in seen:
                continue
            seen.add(citation["url"])
            citations.append(citation)
    return tuple(citations)


def chat(messages: list[dict], *, model: str, temperature: float = 0.3,
         max_tokens: int = 2000, timeout: float | None = None,
         response_format: dict | None = None) -> ChatResult:
    """呼叫 ``/v1/chat/completions``（OpenAI 相容格式）。

    ``response_format`` 原樣往下傳，例如 ``{"type": "json_object"}`` 要求
    回覆是 JSON；本函式不去改寫它，用到哪種由呼叫端負責在提示詞裡交代。
    """
    if not isinstance(messages, list) or not messages:
        raise ValueError("messages 必須是非空的訊息列表")
    normalised: list[dict[str, Any]] = []
    for message in messages:
        if not isinstance(message, dict):
            raise ValueError("messages 的每一項都必須是 dict")
        normalised.append(dict(message))

    model_name = _as_text(model)
    if not model_name:
        raise ValueError("model 不能為空，先用 resolve_model() 取得模型名稱")

    body: dict[str, Any] = {
        "model": model_name,
        "messages": normalised,
        "temperature": _as_float(temperature, 0.3),
        "max_tokens": max(_as_int(max_tokens, 2000), 1),
    }
    if response_format is not None:
        body["response_format"] = response_format

    payload = _request("POST", "/v1/chat/completions", payload=body, timeout=timeout)

    choices = payload.get("choices")
    first_message: dict[str, Any] = {}
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        candidate = choices[0].get("message")
        if isinstance(candidate, dict):
            first_message = candidate

    text = _content_text(first_message.get("content"))
    citations = _collect_citations(payload)
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        usage = {}
    used_model = _as_text(payload.get("model")) or model_name

    if not text:
        log.warning("DeepSeek chat 回覆沒有文字內容（model=%s）", used_model)
    else:
        log.info("DeepSeek chat 完成：model=%s，%d 字元，%d 條引用",
                 used_model, len(text), len(citations))

    return ChatResult(
        text=text,
        model=used_model,
        citations=citations,
        usage=dict(usage),
        raw=payload,
    )
