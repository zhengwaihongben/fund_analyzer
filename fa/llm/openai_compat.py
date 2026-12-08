# -*- coding: utf-8 -*-
"""OpenAI 相容供應商客戶端（GLM / Kimi / Qwen / OpenAI / Gemini）。

只依賴 ``requests``，直接打 ``{base_url}/chat/completions`` 與
``{base_url}/models``；不使用 SDK，所以任何「OpenAI 相容」的端點都能接。

錯誤分類與 :mod:`fa.data.deepseek` 一致：401/403 → :class:`AuthError`；
429 退避重試（共 3 次，等待 1 秒、2 秒）後仍失敗 → :class:`RateLimitError`；
5xx／連線中斷／逾時 → :class:`UnavailableError`；其他 4xx → :class:`ResponseError`。
金鑰只放進 ``Authorization`` 標頭，錯誤訊息與回應片段都會遮罩。

搜尋／抓正文不在這裡實作：原生 ``/tools/search`` 只有 DeepSeek 有，跨供應商
的統一搜尋由 ``fa/llm/search.py`` 另外包一層，本檔案遇到 ``search()`` 直接拋
:class:`UnsupportedCapability`。
"""

from __future__ import annotations

import math
import os
import time
from typing import Any, Iterator

import requests

from fa.config import user_config
from fa.llm import base
from fa.llm.presets import ProviderPreset
from fa.utils.logging_setup import get_logger


log = get_logger(__name__)  # 等同 logging.getLogger("fa.llm.openai_compat")

_DEFAULT_TIMEOUT = 60.0
_TIMEOUT_MIN = 5.0
_TIMEOUT_MAX = 300.0
_ATTEMPTS = 3
_BACKOFF_SECONDS = (1.0, 2.0)
# 只有這些狀態碼值得重試；429 重試用盡後另外拋 RateLimitError。
_RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
_BODY_SNIPPET_CHARS = 500

# 測試可替換成假的 sleep，避免真的等待。
_sleep = time.sleep


# ------------------------------------------------------------ 小工具 -----

def _as_text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _as_float(value: Any, default: float) -> float:
    if isinstance(value, bool):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _as_int(value: Any, default: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _response_text(resp: Any) -> str:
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
    text = _redact(_response_text(resp), secret).strip()
    if len(text) <= _BODY_SNIPPET_CHARS:
        return text
    return text[:_BODY_SNIPPET_CHARS] + "…"


# ---------------------------------------------------------- 回應解析 -----

def _content_parts(content: Any) -> Iterator[dict[str, Any]]:
    if isinstance(content, list):
        for part in content:
            if isinstance(part, dict):
                yield part


def _content_text(content: Any) -> str:
    """content 可能是字串，也可能是 ``[{"type":"text","text":...}]`` 的分段。"""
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
    """把兩種 annotation 形狀收斂成同一組欄位；沒有網址就回傳 ``None``。

    官方文件給的是平舖的 ``{"type","url","title","cited_text"}``，但 OpenAI
    相容層有時會把欄位包在 ``url_citation`` 底下，兩種都吃（與
    ``fa/data/deepseek.py:_normalise_citation`` 相同的兩種形狀）。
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


def _thinking_payload(thinking: dict[str, Any]) -> dict[str, Any]:
    """接受 ``{"type": "disabled"}`` 或完整的 ``{"thinking": {...}}`` 兩種寫法。"""
    if set(thinking) == {"thinking"} and isinstance(thinking.get("thinking"), dict):
        return dict(thinking["thinking"])
    return dict(thinking)


# ------------------------------------------------------------ 客戶端 -----

class OpenAICompatProvider:
    """用 ``requests`` 直接打 OpenAI 相容端點的客戶端。

    ``preset`` 決定端點、預設模型與能力；使用者設定
    （``llm.providers.<id>`` 的 ``api_key`` / ``base_url`` / ``model``）與環境
    變數 ``FA_<ID>_API_KEY`` / ``FA_<ID>_BASE_URL`` / ``FA_<ID>_TIMEOUT`` 會覆寫
    preset 的值。
    """

    def __init__(self, preset: ProviderPreset) -> None:
        self.preset = preset
        self.provider_id = preset.id

    def __repr__(self) -> str:  # pragma: no cover - 只給除錯看
        return f"OpenAICompatProvider({self.provider_id!r})"

    # ------------------------------------------------------------ 金鑰 -----

    def api_key(self) -> str:
        """目前生效的金鑰；找不到時拋 :class:`MissingApiKeyError`（含設定提示）。"""
        key, source = user_config.resolve_llm_api_key(self.provider_id)
        if key:
            log.debug("%s API key 來源：%s", self.provider_id, source)
            return key

        env_names = " 或 ".join(self.preset.key_env) or (
            f"FA_{self.provider_id.upper().replace('-', '_')}_API_KEY")
        raise base.MissingApiKeyError(
            f"未設定 {self.preset.label} 的 API key。設定方式："
            f"（1）在「設定 → LLM 供應商」輸入金鑰並儲存；"
            f"（2）或設定環境變數 {env_names}。"
        )

    def _secret(self, override: str | None = None) -> str:
        """這次請求要用的金鑰：呼叫端給的就用它，否則走 :meth:`api_key`。"""
        if override:
            cleaned = user_config.normalise_api_key(override)
            if cleaned:
                return cleaned
        return self.api_key()

    def supports(self, capability: str) -> bool:
        return (capability or "").strip().lower() in self.preset.capabilities

    # ---------------------------------------------------------- 端點設定 -----

    def base_url(self) -> str:
        """API 根網址（環境變數 > 設定檔 > preset），保證沒有結尾斜線。"""
        env_name = f"FA_{self.provider_id.upper().replace('-', '_')}_BASE_URL"
        raw = (os.environ.get(env_name) or "").strip()
        if not raw:
            raw = user_config.get_llm_provider_settings(self.provider_id)["base_url"]
        return (raw or self.preset.base_url).rstrip("/")

    def request_timeout(self) -> float:
        """單次請求逾時秒數，預設 60，夾在 5..300 之間。"""
        env_name = f"FA_{self.provider_id.upper().replace('-', '_')}_TIMEOUT"
        raw = (os.environ.get(env_name) or "").strip()
        if not raw:
            return _DEFAULT_TIMEOUT
        try:
            value = float(raw)
        except ValueError:
            log.warning("%s 不是數字（%r），改用預設 %.0f 秒",
                        env_name, raw, _DEFAULT_TIMEOUT)
            return _DEFAULT_TIMEOUT
        if not math.isfinite(value):
            log.warning("%s 不是有限數（%r），改用預設 %.0f 秒",
                        env_name, raw, _DEFAULT_TIMEOUT)
            return _DEFAULT_TIMEOUT
        return min(max(value, _TIMEOUT_MIN), _TIMEOUT_MAX)

    def _resolve_timeout(self, timeout: float | None) -> float:
        if timeout is None:
            return self.request_timeout()
        try:
            value = float(timeout)
        except (TypeError, ValueError):
            return self.request_timeout()
        if not math.isfinite(value) or value <= 0:
            return self.request_timeout()
        return value

    # ------------------------------------------------------------ 傳輸 -----

    def _decode_json(self, resp: Any, path: str, secret: str) -> dict[str, Any]:
        try:
            data = resp.json()
        except ValueError as exc:
            raise base.ResponseError(
                f"{self.preset.label} {path} 回應不是合法 JSON："
                f"{_body_snippet(resp, secret)}"
            ) from exc
        if not isinstance(data, dict):
            raise base.ResponseError(
                f"{self.preset.label} {path} 回應不是 JSON 物件"
                f"（{type(data).__name__}）"
            )
        return data

    def _request(self, method: str, path: str, *,
                 payload: dict[str, Any] | None = None,
                 timeout: float | None = None,
                 api_key: str | None = None) -> dict[str, Any]:
        """發一次請求並回傳解析後的 JSON；暫時性錯誤會退避重試。"""
        secret = self._secret(api_key)
        url = f"{self.base_url()}{path}"
        seconds = self._resolve_timeout(timeout)
        headers = {
            "Authorization": f"Bearer {secret}",
            "Content-Type": "application/json",
        }

        last_reason = "未知原因"
        last_status = 0

        for attempt in range(1, _ATTEMPTS + 1):
            try:
                if payload is None:
                    resp = requests.request(method, url, headers=headers,
                                            timeout=seconds)
                else:
                    resp = requests.request(method, url, headers=headers,
                                            json=payload, timeout=seconds)
            except (requests.ConnectionError, requests.Timeout) as exc:
                last_status = 0
                last_reason = f"連線失敗（{type(exc).__name__}）"
                log.debug("%s %s 第 %d/%d 次失敗：%s",
                          method, path, attempt, _ATTEMPTS, last_reason)
            except requests.RequestException as exc:
                # 例如重導向過多：不是暫時性錯誤，重試也沒用。
                raise base.UnavailableError(
                    f"呼叫 {self.preset.label} {path} 失敗（{type(exc).__name__}）："
                    f"{_redact(str(exc), secret)}"
                ) from exc
            else:
                status = resp.status_code
                if 200 <= status < 300:
                    return self._decode_json(resp, path, secret)
                if status in (401, 403):
                    log.debug("%s %s 認證失敗（HTTP %d）",
                              self.provider_id, path, status)
                    raise base.AuthError(
                        f"{self.preset.label} 拒絕了請求（HTTP {status}）："
                        "請確認 API key 有效、且有該端點的權限。"
                        f"回應：{_body_snippet(resp, secret)}"
                    )
                if status in _RETRY_STATUSES:
                    last_status = status
                    last_reason = f"HTTP {status}"
                    log.debug("%s %s 第 %d/%d 次得到 HTTP %d",
                              method, path, attempt, _ATTEMPTS, status)
                else:
                    raise base.ResponseError(
                        f"{self.preset.label} 回應異常（HTTP {status}）："
                        f"{_body_snippet(resp, secret)}"
                    )

            if attempt < _ATTEMPTS:
                wait = _BACKOFF_SECONDS[min(attempt - 1, len(_BACKOFF_SECONDS) - 1)]
                log.debug("%s 暫時不可用（%s），%.0f 秒後重試（第 %d/%d 次）",
                          self.provider_id, last_reason, wait, attempt, _ATTEMPTS)
                _sleep(wait)

        if last_status == 429:
            raise base.RateLimitError(
                f"{self.preset.label} 連續 {_ATTEMPTS} 次回應 HTTP 429（請求過於頻繁），"
                "已停止重試，請稍後再試或降低呼叫頻率。"
            )
        raise base.UnavailableError(
            f"{self.preset.label} 連續 {_ATTEMPTS} 次不可用（最後原因：{last_reason}），"
            "請稍後再試。"
        )

    # ------------------------------------------------------------ 對話 -----

    def chat(self, messages: list[dict], *, model: str = "",
             temperature: float = 0.3, max_tokens: int = 2000,
             timeout: float | None = None,
             response_format: dict | None = None,
             thinking: dict | None = None) -> base.ChatResult:
        """呼叫 ``/chat/completions`` 並抽出一段文字與 url_citation 引用。

        * ``temperature`` 只在 preset 宣告支援時送出（reasoning 模型常拒收）；
        * ``thinking`` 只在支援時併入 body，接受 ``{"type": "disabled"}`` 或
          已包好的 ``{"thinking": {"type": "disabled"}}``；
        * ``response_format`` 原樣往下傳，本函式不改寫它。
        """
        if not isinstance(messages, list) or not messages:
            raise ValueError("messages 必須是非空的訊息列表")
        normalised: list[dict[str, Any]] = []
        for message in messages:
            if not isinstance(message, dict):
                raise ValueError("messages 的每一項都必須是 dict")
            normalised.append(dict(message))

        model_name = _as_text(model) or self.resolve_model()
        if not model_name:
            raise ValueError("model 不能為空，先用 resolve_model() 取得模型名稱")

        body: dict[str, Any] = {
            "model": model_name,
            "messages": normalised,
            "max_tokens": max(_as_int(max_tokens, 2000), 1),
        }
        if self.supports("temperature"):
            body["temperature"] = _as_float(temperature, 0.3)
        if response_format is not None:
            body["response_format"] = response_format
        if isinstance(thinking, dict) and thinking and self.supports("thinking"):
            body["thinking"] = _thinking_payload(thinking)

        payload = self._request("POST", "/chat/completions", payload=body,
                                timeout=timeout)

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
            log.warning("%s chat 回覆沒有文字內容（model=%s）",
                        self.provider_id, used_model)
        else:
            log.info("%s chat 完成：model=%s，%d 字元，%d 條引用",
                     self.provider_id, used_model, len(text), len(citations))

        return base.ChatResult(
            text=text,
            model=used_model,
            citations=citations,
            usage=dict(usage),
            raw=payload,
        )

    # ------------------------------------------------------------ 模型 -----

    def list_models(self, *, timeout: float | None = None,
                    api_key: str | None = None) -> list[str]:
        """列出可用模型 id（``data[].id``），排序後回傳（穩定順序）。"""
        payload = self._request("GET", "/models", timeout=timeout,
                                api_key=api_key)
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
            log.warning("%s /models 回應裡沒有可用的模型 id", self.provider_id)
            return []
        return sorted(ids)

    def resolve_model(self, preferred: str | None = None, *,
                      allow_network: bool = True) -> str:
        """決定要用哪個模型。

        順序：``preferred`` → 設定檔的 ``model`` → 網路清單裡的預設模型／第一個
        → preset 的 ``default_model``。``allow_network=False`` 時跳過網路。
        """
        candidate = _as_text(preferred) or user_config.get_llm_provider_settings(
            self.provider_id)["model"]
        if candidate:
            return candidate

        if allow_network:
            try:
                models = self.list_models()
            except base.LLMError as exc:
                log.warning("無法取得 %s 模型清單（%s），改用預設 %s",
                            self.provider_id, exc, self.preset.default_model)
                models = []
            if self.preset.default_model in models:
                return self.preset.default_model
            if models:
                log.debug("%s 沒有 %s，改用清單第一個模型 %s",
                          self.provider_id, self.preset.default_model, models[0])
                return models[0]

        return self.preset.default_model

    # -------------------------------------------------- 不支援的端點 -----

    def search(self, query: str, *, count: int = 10,
               need_content: bool = False,
               timeout: float | None = None) -> base.SearchResponse:
        """本類別不提供搜尋（統一搜尋在 ``fa/llm/search.py``）。"""
        raise base.UnsupportedCapability(
            f"{self.preset.label} 沒有原生搜尋端點；請改用 fa.llm.search 的統一"
            "搜尋介面（會依 search_via 決定用 chat tool 還是外部 API）。"
        )

    def fetch(self, url: str, *, timeout: float | None = None) -> base.FetchResponse:
        """只有 DeepSeek 有原生抓正文端點；其餘供應商一律拒絕。"""
        if self.provider_id == "deepseek":
            from fa.llm.deepseek_provider import DeepSeekProvider
            return DeepSeekProvider().fetch(url, timeout=timeout)
        raise base.UnsupportedCapability(
            f"{self.preset.label} 不支援抓取正文；請改用 fa.llm.search 的統一"
            "抓取介面。"
        )


__all__ = ["OpenAICompatProvider"]
