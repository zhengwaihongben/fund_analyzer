# -*- coding: utf-8 -*-
"""Web search and page fetch across the configured LLM providers.

The module is deliberately thin: it knows the HTTP shape of each provider's
search endpoint, maps the payload onto :class:`fa.llm.base.SearchResult`, and
classifies failures into the typed errors declared in :mod:`fa.llm.base`, so
the caller can fall back to the next provider instead of guessing from a bare
``Exception``.

Design notes
------------
* Only ``requests`` is used -- no vendor SDKs.
* A provider that cannot search at all (``qwen``: the compatible-mode API has
  no independent search endpoint and returns no citations) raises
  :class:`UnsupportedCapability` instead of returning an empty list, so the
  fallback chain is driven by facts rather than by silence.
* ``fetch`` is implemented for ``deepseek`` only; every other provider raises
  :class:`UnsupportedCapability`.
* API keys never appear in an exception message: every text path runs through
  :func:`_redact`.  Gemini carries the key in the query string, so the request
  URL is redacted before it is quoted anywhere.
* Retries cover 429, every 5xx and broken connections (three attempts total,
  1s then 2s).  The backoff sleeps through :func:`time.sleep` via the module
  level ``_sleep`` hook so tests can replace it.
* :func:`search` returns :class:`fa.llm.base.SearchResponse` (``provider`` is
  the normalised id, ``results`` is a tuple, ``raw`` keeps the upstream
  payload); :func:`fetch` returns :class:`fa.llm.base.FetchResponse`.

Providers
---------
==========  ==========================================  ====================
provider    endpoint                                    result path
==========  ==========================================  ====================
deepseek    ``POST {base}/v1/tools/search``             ``results[]``
glm         ``POST {base}/web_search``                  ``search_result[]``
kimi        ``POST {base}/tools/search``                ``search_results[]``
qwen        -- (UnsupportedCapability)                  --
openai      ``POST {base}/responses``                   ``output[]``
gemini      ``POST {base}/models/gemini-2.5-pro:...``   ``candidates[0]``
==========  ==========================================  ====================
"""
from __future__ import annotations

import dataclasses
import inspect
import time
from typing import Any, Callable, Iterable, NoReturn, Sequence
from urllib.parse import urlparse

import requests

from fa.llm.base import (
    AuthError,
    FetchResponse,
    LLMError,  # re-exported for callers that only import this module
    MissingApiKeyError,
    RateLimitError,
    ResponseError,
    SearchResponse,
    SearchResult,
    UnavailableError,
    UnsupportedCapability,
)

__all__ = [
    "search",
    "fetch",
    "DEFAULT_TIMEOUT",
    "MIN_TIMEOUT",
    "MAX_TIMEOUT",
    # exception / result types are re-exported so callers can handle failures
    # without a second import from fa.llm.base.
    "AuthError",
    "FetchResponse",
    "LLMError",
    "MissingApiKeyError",
    "RateLimitError",
    "ResponseError",
    "SearchResponse",
    "SearchResult",
    "UnavailableError",
    "UnsupportedCapability",
]

#: Default / allowed request timeout in seconds (clamped, never unbounded).
DEFAULT_TIMEOUT = 60.0
MIN_TIMEOUT = 5.0
MAX_TIMEOUT = 300.0

#: Total attempts per request and the sleep before each retry.
MAX_ATTEMPTS = 3
RETRY_BACKOFF = (1.0, 2.0)

#: Replacement text for anything secret.
MASK = "***"

#: ``/responses`` has no model parameter in this module's signature; the
#: search-tool model is pinned here and documented on :func:`search`.
OPENAI_SEARCH_MODEL = "gpt-4.1"

#: Gemini's search model (grounding is a property of the model, not the tool).
GEMINI_SEARCH_MODEL = "gemini-2.5-pro"

#: Snippet length handed to the UI.
SNIPPET_LIMIT = 200

#: Providers that need an API key before a request is worth building.
_KEYED_PROVIDERS = frozenset({"deepseek", "glm", "kimi", "openai", "gemini"})

#: Indirection kept at module level so tests can monkeypatch the backoff.
_sleep = time.sleep


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------
def _mask(secret: Any) -> str:
    """Return ``***`` for a non-empty secret, ``""`` otherwise.

    The mask is total on purpose: a partially masked key still leaks its
    prefix, and the only consumers of these strings are error messages.
    """
    if secret is None:
        return ""
    return MASK if str(secret) else ""


def _redact(text: Any, *secrets: Any) -> str:
    """Strip every non-empty secret (4+ chars) out of ``text``."""
    out = "" if text is None else str(text)
    for secret in secrets:
        if secret is None:
            continue
        needle = str(secret)
        if len(needle) >= 4:
            out = out.replace(needle, MASK)
    return out


def _clamp_timeout(timeout: float | None) -> float:
    """Clamp ``timeout`` into ``[MIN_TIMEOUT, MAX_TIMEOUT]`` (default 60s)."""
    value = DEFAULT_TIMEOUT if timeout is None else float(timeout)
    return max(MIN_TIMEOUT, min(MAX_TIMEOUT, value))


def _text(value: Any) -> str:
    """Best-effort string view of a JSON scalar; containers become ``""``."""
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float)):
        return str(value)
    return ""


def _first_text(*values: Any) -> str:
    """First non-empty :func:`_text` of ``values``."""
    for value in values:
        text = _text(value)
        if text:
            return text
    return ""


def _int_value(value: Any, default: int) -> int:
    """Best-effort ``int`` conversion for upstream numeric fields."""
    if value is None or isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _float_value(value: Any, default: float) -> float:
    """Best-effort ``float`` conversion for upstream numeric fields."""
    if value is None or isinstance(value, bool):
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _snippet(value: Any, limit: int = SNIPPET_LIMIT) -> str:
    """Trim a snippet to ``limit`` characters."""
    return _text(value)[:limit]


def _host(url: Any) -> str:
    """Host of an http(s) URL, without a leading ``www.``."""
    try:
        host = urlparse(_text(url)).netloc.strip()
    except ValueError:  # pragma: no cover - urlparse rarely raises
        return ""
    return host[4:] if host.startswith("www.") else host


def _clean_url(value: Any) -> str:
    """Accept only absolute http(s) URLs; everything else becomes ``""``."""
    url = _text(value)
    if not url:
        return ""
    try:
        parsed = urlparse(url)
    except ValueError:
        return ""
    if parsed.scheme.lower() not in ("http", "https"):
        return ""
    if not parsed.netloc:
        return ""
    return url


def _as_list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _as_dicts(value: Any) -> list[dict]:
    return [item for item in _as_list(value) if isinstance(item, dict)]


def _mapping(value: Any, what: str = "回應") -> dict:
    """Require a JSON object; a list/scalar payload is a protocol error."""
    if isinstance(value, dict):
        return value
    raise ResponseError(f"{what}格式不正確：預期 JSON 物件，實際為 {type(value).__name__}")


def _with_path(base_url: str, path: str) -> str:
    """Join ``base_url`` and ``path`` without doubling a trailing ``/v1``."""
    root = (base_url or "").strip().rstrip("/")
    tail = (path or "").lstrip("/")
    if root.endswith("/v1") and tail.startswith("v1/"):
        tail = tail[len("v1/"):]
    return f"{root}/{tail}"


def _gemini_base(base_url: str) -> str:
    """Undo the OpenAI-compatible path suffix for the native Gemini API."""
    root = (base_url or "").strip().rstrip("/")
    for marker in ("/openai/", "/openai"):
        index = root.find(marker)
        if index != -1:
            root = root[:index]
            break
    return root.rstrip("/")


def _headers(api_key: str) -> dict:
    return {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }


# ---------------------------------------------------------------------------
# construction of the shared types (base.py owns their exact shape)
# ---------------------------------------------------------------------------
def _field_names(cls: type) -> set[str] | None:
    try:
        return {field.name for field in dataclasses.fields(cls)}
    except TypeError:
        return None


def _required_fields(cls: type) -> dict[str, Any]:
    """Map every required dataclass field of ``cls`` to a type-appropriate blank."""
    try:
        fields = dataclasses.fields(cls)
    except TypeError:
        return {}
    blanks: dict[str, Any] = {}
    for field in fields:
        if field.default is not dataclasses.MISSING:
            continue
        if field.default_factory is not dataclasses.MISSING:  # type: ignore[misc]
            continue
        annotation = field.type
        token = (
            annotation.strip().lower()
            if isinstance(annotation, str)
            else str(getattr(annotation, "__name__", "")).lower()
        )
        if "list" in token or "sequence" in token:
            blanks[field.name] = []
        elif "dict" in token or "mapping" in token:
            blanks[field.name] = {}
        elif "int" == token:
            blanks[field.name] = 0
        elif "float" in token or "number" in token:
            blanks[field.name] = 0.0
        elif "bool" in token:
            blanks[field.name] = False
        else:
            blanks[field.name] = ""
    return blanks


def _build(cls: type, **fields: Any) -> Any:
    """Instantiate ``cls`` with the subset of ``fields`` it actually declares.

    ``fa.llm.base`` is owned by another lane and may carry extra required
    fields; they are filled with a blank of the annotated type instead of
    letting construction fail over a field this module does not produce.
    """
    names = _field_names(cls)
    if names is None:
        try:
            names = set(inspect.signature(cls).parameters)
        except (TypeError, ValueError):
            return cls(**fields)
        names.discard("self")
    payload = {key: value for key, value in fields.items() if key in names}
    for name, blank in _required_fields(cls).items():
        payload.setdefault(name, blank)
    return cls(**payload)


def _result(
    *,
    title: Any = "",
    url: Any = "",
    snippet: Any = "",
    date: Any = "",
    site_name: Any = "",
    summary: Any = "",
    content: Any = "",
    authority: Any = None,
    rerank_score: Any = None,
) -> SearchResult | None:
    """Build one :class:`SearchResult`, or ``None`` when the URL is unusable.

    Every field is filtered against the dataclass actually declared by
    :mod:`fa.llm.base`, so a leaner (or richer) base.py keeps working while the
    fields it does declare are still populated.
    """
    clean = _clean_url(url)
    if not clean:
        return None
    return _build(
        SearchResult,
        title=_text(title),
        url=clean,
        snippet=_snippet(snippet),
        summary=_text(summary),
        content=_text(content),
        date=_text(date),
        site_name=_text(site_name) or _host(clean),
        authority=_int_value(authority, -1),
        rerank_score=_float_value(rerank_score, 0.0),
    )


def _collect(items: Iterable[SearchResult | None]) -> list[SearchResult]:
    """Drop unusable rows and duplicates (same URL), preserving order."""
    results: list[SearchResult] = []
    seen: set[str] = set()
    for item in items:
        if item is None:
            continue
        url = _text(getattr(item, "url", ""))
        if url in seen:
            continue
        seen.add(url)
        results.append(item)
    return results


# ---------------------------------------------------------------------------
# HTTP plumbing
# ---------------------------------------------------------------------------
def _retriable(status: int) -> bool:
    return status == 429 or status >= 500


def _detail(response: Any, *secrets: Any) -> str:
    try:
        raw = response.text or ""
    except Exception:  # pragma: no cover - defensive
        raw = ""
    return _redact(" ".join(str(raw).split())[:300], *secrets)


def _raise_http_error(
    response: Any, *, api_key: str = "", unsupported_statuses: Sequence[int] = ()
) -> None:
    """Translate a non-2xx response into the typed error the caller expects."""
    status = int(response.status_code)
    if 200 <= status < 300:
        return
    detail = _detail(response, api_key)
    message = f"HTTP {status}: {detail}" if detail else f"HTTP {status}"
    if status in unsupported_statuses:
        raise UnsupportedCapability(f"上游未開通此能力（{message}）")
    if status in (401, 403):
        raise AuthError(f"認證失敗（{message}）")
    if status == 429:
        raise RateLimitError(f"被上游限流（{message}）")
    if status >= 500:
        raise UnavailableError(f"上游暫時不可用（{message}）")
    raise ResponseError(f"上游拒絕了請求（{message}）")


def _request_json(
    method: str,
    url: str,
    *,
    body: Any = None,
    api_key: str = "",
    headers: dict | None = None,
    timeout: float | None = None,
    unsupported_statuses: Sequence[int] = (),
) -> Any:
    """Send one request, retrying 429/5xx/broken connections, and decode JSON."""
    timeout_value = _clamp_timeout(timeout)
    secret = api_key or ""
    for attempt in range(MAX_ATTEMPTS):
        try:
            response = requests.request(
                method,
                url,
                json=body,
                headers=headers or {},
                timeout=timeout_value,
            )
        except (
            requests.exceptions.Timeout,
            requests.exceptions.ConnectionError,
            requests.exceptions.ChunkedEncodingError,
        ) as exc:
            last = UnavailableError(
                _redact(f"{type(exc).__name__}: {exc}", secret)
            )
            if attempt < MAX_ATTEMPTS - 1:
                _sleep(RETRY_BACKOFF[attempt])
                continue
            raise last from exc
        except requests.exceptions.RequestException as exc:
            raise UnavailableError(
                _redact(f"{type(exc).__name__}: {exc}", secret)
            ) from exc

        status = int(response.status_code)
        if _retriable(status) and attempt < MAX_ATTEMPTS - 1:
            _sleep(RETRY_BACKOFF[attempt])
            continue
        _raise_http_error(
            response, api_key=secret, unsupported_statuses=unsupported_statuses
        )
        try:
            return response.json()
        except ValueError as exc:
            raise ResponseError(
                _redact(f"HTTP {status} 回應不是合法 JSON", secret)
            ) from exc
    raise UnavailableError(_redact("請求在重試後仍未完成", secret))  # pragma: no cover


# ---------------------------------------------------------------------------
# per-provider search implementations
# ---------------------------------------------------------------------------
def _search_deepseek(
    query: str,
    *,
    base_url: str,
    api_key: str,
    count: int,
    need_content: bool,
    timeout: float,
) -> tuple[list[SearchResult], dict]:
    url = _with_path(base_url, "v1/tools/search")
    data = _request_json(
        "POST",
        url,
        body={"query": query, "count": count, "need_content": bool(need_content)},
        api_key=api_key,
        headers=_headers(api_key),
        timeout=timeout,
    )
    payload = _mapping(data)
    items = _as_dicts(payload.get("results") or payload.get("data"))
    results = _collect(
        _result(
            title=item.get("title"),
            url=item.get("url"),
            snippet=_first_text(
                item.get("snippet"), item.get("summary"), item.get("content")
            ),
            summary=item.get("summary"),
            content=item.get("content"),
            date=item.get("date") or item.get("publish_date"),
            site_name=item.get("site_name"),
            authority=item.get("authority"),
            rerank_score=item.get("rerank_score"),
        )
        for item in items
    )
    return results, payload


def _search_glm(
    query: str,
    *,
    base_url: str,
    api_key: str,
    count: int,
    need_content: bool,
    timeout: float,
) -> tuple[list[SearchResult], dict]:
    url = _with_path(base_url, "web_search")
    data = _request_json(
        "POST",
        url,
        body={"search_engine": "search_std", "search_query": query, "count": count},
        api_key=api_key,
        headers=_headers(api_key),
        timeout=timeout,
    )
    payload = _mapping(data)
    items = _as_dicts(payload.get("search_result"))
    results = _collect(
        _result(
            title=item.get("title"),
            url=item.get("link"),
            snippet=_snippet(item.get("content")),
            content=item.get("content"),
            date=item.get("publish_date"),
            site_name=item.get("media"),
        )
        for item in items
    )
    return results, payload


def _search_kimi(
    query: str,
    *,
    base_url: str,
    api_key: str,
    count: int,
    need_content: bool,
    timeout: float,
) -> tuple[list[SearchResult], dict]:
    url = _with_path(base_url, "tools/search")
    data = _request_json(
        "POST",
        url,
        body={
            "text_query": query,
            "limit": count,
            "include_content": bool(need_content),
        },
        api_key=api_key,
        headers=_headers(api_key),
        timeout=timeout,
    )
    payload = _mapping(data)
    items = _as_dicts(payload.get("search_results"))
    results = []
    for item in items:
        chunks = _as_dicts(item.get("chunks"))
        snippet = _first_text(item.get("snippet"))
        if not snippet:
            snippet = _snippet(chunks[0].get("text")) if chunks else ""
        results.append(
            _result(
                title=item.get("title"),
                url=item.get("url"),
                snippet=snippet,
                content="\n".join(
                    text
                    for text in (_text(chunk.get("text")) for chunk in chunks)
                    if text
                ),
                date=item.get("date") or item.get("publish_date"),
                site_name=item.get("site_name"),
            )
        )
    return _collect(results), payload


def _search_qwen(
    query: str,
    *,
    base_url: str,
    api_key: str,
    count: int,
    need_content: bool,
    timeout: float,
) -> NoReturn:
    raise UnsupportedCapability("qwen 沒有可用的搜尋來源")


def _search_openai(
    query: str,
    *,
    base_url: str,
    api_key: str,
    count: int,
    need_content: bool,
    timeout: float,
) -> tuple[list[SearchResult], dict]:
    url = _with_path(base_url, "responses")
    data = _request_json(
        "POST",
        url,
        body={
            "model": OPENAI_SEARCH_MODEL,
            "input": query,
            "tools": [{"type": "web_search"}],
        },
        api_key=api_key,
        headers=_headers(api_key),
        timeout=timeout,
        # An account without the web_search tool answers 400/403; that is a
        # capability gap, not a credential problem, so the caller can fall back.
        unsupported_statuses=(400, 403),
    )
    payload = _mapping(data)
    results: list[SearchResult | None] = []
    for item in _as_dicts(payload.get("output")):
        for part in _as_dicts(item.get("content")):
            text = _first_text(part.get("text"))
            for annotation in _as_dicts(part.get("annotations")):
                citation = annotation.get("url_citation")
                citation = citation if isinstance(citation, dict) else annotation
                results.append(
                    _result(
                        title=citation.get("title") or text or citation.get("url"),
                        url=citation.get("url"),
                        snippet=text,
                        content=text,
                    )
                )
        action = item.get("action")
        if isinstance(action, dict):
            for source in _as_dicts(action.get("sources")):
                target = source.get("url") or source.get("uri")
                results.append(
                    _result(
                        title=source.get("title") or source.get("name") or target,
                        url=target,
                    )
                )
    return _collect(results), payload


def _search_gemini(
    query: str,
    *,
    base_url: str,
    api_key: str,
    count: int,
    need_content: bool,
    timeout: float,
) -> tuple[list[SearchResult], dict]:
    root = _gemini_base(base_url)
    url = f"{root}/models/{GEMINI_SEARCH_MODEL}:generateContent?key={api_key}"
    data = _request_json(
        "POST",
        url,
        body={
            "contents": [{"role": "user", "parts": [{"text": query}]}],
            "tools": [{"google_search": {}}],
        },
        api_key=api_key,
        timeout=timeout,
    )
    payload = _mapping(data)
    results: list[SearchResult | None] = []
    for candidate in _as_dicts(payload.get("candidates")):
        metadata = candidate.get("groundingMetadata")
        metadata = metadata if isinstance(metadata, dict) else {}
        for chunk in _as_dicts(metadata.get("groundingChunks")):
            web = chunk.get("web")
            if not isinstance(web, dict):
                web = chunk.get("retrievedContext")
            if not isinstance(web, dict):
                web = {}
            target = web.get("uri") or web.get("url")
            title = web.get("title") or target
            results.append(
                _result(title=title, url=target, snippet=title, site_name=web.get("domain"))
            )
    return _collect(results), payload


_SEARCHERS: dict[str, Callable[..., tuple[list[SearchResult], dict]]] = {
    "deepseek": _search_deepseek,
    "glm": _search_glm,
    "kimi": _search_kimi,
    "qwen": _search_qwen,
    "openai": _search_openai,
    "gemini": _search_gemini,
}


# ---------------------------------------------------------------------------
# public API
# ---------------------------------------------------------------------------
def search(
    query: str,
    *,
    provider: str,
    base_url: str,
    api_key: str,
    count: int = 10,
    need_content: bool = False,
    timeout: float | None = None,
) -> SearchResponse:
    """Search the web through ``provider`` and normalise the hits.

    Parameters
    ----------
    query:
        Free-text query; whitespace-only input is rejected with ``ValueError``.
    provider:
        Provider id (``deepseek`` / ``glm`` / ``kimi`` / ``qwen`` / ``openai``
        / ``gemini``).  Case and surrounding spaces are ignored; the returned
        :attr:`SearchResponse.provider` carries the normalised id.
    base_url:
        Provider base URL.  OpenAI-compatible suffixes (``/v1``, ``/openai/``)
        are handled per provider.
    api_key:
        Credential.  Required for every provider except ``qwen`` (which never
        reaches the network).
    count:
        Requested hit count, clamped to ``1..50``.
    need_content:
        Ask the upstream for page bodies where the API supports the flag.
    timeout:
        Per-request timeout in seconds; ``None`` means 60, clamped to 5..300.

    Returns
    -------
    SearchResponse
        ``provider`` is the normalised provider id and ``results`` holds only
        http(s) hits with ``title`` / ``url`` / ``snippet`` / ``date`` /
        ``site_name`` always present (possibly empty).

    Raises
    ------
    MissingApiKeyError, AuthError, RateLimitError, UnavailableError,
    ResponseError, UnsupportedCapability
        ``qwen`` always raises :class:`UnsupportedCapability`; unknown provider
        ids do the same.  For ``openai``, HTTP 400/403 (web_search not enabled
        on the account) is reported as :class:`UnsupportedCapability` too.

    Notes
    -----
    The ``/responses`` request carries no model parameter in this signature,
    so the OpenAI search model is pinned to :data:`OPENAI_SEARCH_MODEL`
    (``"gpt-4.1"``).  Change that constant if the account needs another model.
    """
    text = (query or "").strip()
    if not text:
        raise ValueError("搜尋關鍵字不可為空")

    provider_id = (provider or "").strip().lower()
    impl = _SEARCHERS.get(provider_id)
    if impl is None:
        raise UnsupportedCapability(f"不支援的搜尋供應商：{provider!r}")

    if provider_id in _KEYED_PROVIDERS and not (api_key or "").strip():
        raise MissingApiKeyError(f"{provider_id} 需要 API key 才能搜尋")

    size = max(1, min(int(count), 50))
    results, payload = impl(
        text,
        base_url=base_url,
        api_key=api_key,
        count=size,
        need_content=need_content,
        timeout=_clamp_timeout(timeout),
    )
    return _build(
        SearchResponse,
        provider=provider_id,
        query=text,
        results=tuple(results),
        raw=dict(payload),
    )


def fetch(
    url: str,
    *,
    provider: str,
    base_url: str,
    api_key: str,
    timeout: float | None = None,
) -> FetchResponse:
    """Fetch one page's readable text through ``provider``.

    Only ``deepseek`` implements this (``POST {base}/v1/tools/fetch``); every
    other provider raises :class:`UnsupportedCapability` so the caller can
    decide between skipping the body and using another provider.

    Returns
    -------
    FetchResponse
        ``url`` is the requested (http/https) URL, ``title``/``content`` are
        the extracted text (empty string when upstream omits them) and ``raw``
        carries the upstream JSON payload.
    """
    target = _clean_url(url)
    if not target:
        raise ResponseError(f"只接受 http(s) URL：{url!r}")

    provider_id = (provider or "").strip().lower()
    if provider_id != "deepseek":
        raise UnsupportedCapability(f"{provider_id or provider!r} 不支援頁面抓取（fetch）")
    if not (api_key or "").strip():
        raise MissingApiKeyError("deepseek 需要 API key 才能抓取頁面")

    endpoint = _with_path(base_url, "v1/tools/fetch")
    data = _request_json(
        "POST",
        endpoint,
        body={"url": target},
        api_key=api_key,
        headers=_headers(api_key),
        timeout=_clamp_timeout(timeout),
    )
    payload = _mapping(data)
    body = payload.get("result") if isinstance(payload.get("result"), dict) else payload
    return _build(
        FetchResponse,
        url=target,
        title=_text(body.get("title")),
        content=_text(body.get("content")),
        raw=payload,
    )
