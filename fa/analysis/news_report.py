# -*- coding: utf-8 -*-
"""板塊新聞收集與 AI 摘要。

流程：持倉 → 產業解析（:mod:`fa.data.sectors`）→ 依權重取前 ``max_sectors``
個板塊 → 每個板塊 1–2 條查詢呼叫 DeepSeek 搜尋 → 逐板塊一次 chat 摘要 →
最後一次 chat 整合全體摘要。每筆搜尋都以 deterministic 的 ``cache_key`` 寫入
``news_searches``，因此同一組（查詢、視窗、筆數）重跑時可重現同一份新聞、
不重複付費。

成本護欄：一次呼叫最多 ``max_sectors * 2`` 次搜尋與 ``max_sectors + 1`` 次
chat。API key 缺失或 DeepSeek 任一端點失敗時，回傳 ``status="unavailable"``
的報告，**不寫任何文件、不往外拋**；產業解析不可用時退化為
``status="no_sectors"``。

報告形狀（其他程式依賴，勿改鍵名）::

    {run_id, fund_code, holdings_date, as_of, window_start, window_end, model,
     status, coverage_ratio,
     sectors: [{sector, sector_source, weight, tickers, items: [...],
                summary_markdown, citations: [...]}],
     summary_markdown, warnings,
     cost: {searches, chat_calls, prompt_tokens, completion_tokens,
            total_tokens},
     prompts: {model, created_at, calls: [...], queries: [...]},
     created_at}

持有日期與新聞視窗是兩件不同的事：持倉日期是揭露日（通常落後數週），新聞
視窗是本次搜尋涵蓋的日期範圍；兩者都會寫進報告，讀者不會把舊聞當成當前事件。

環境變數：

- ``FA_NEWS_THINKING``：``off``（預設）在 chat 請求帶
  ``thinking={"type": "disabled"}``，省下 reasoning 額度；``on`` 則不送該
  欄位，保留模型思考。其他值一律視為 ``off`` 並記警告。
- ``FA_NEWS_DEBUG_PROMPTS``：設為 ``1`` 時額外寫出
  ``<code>_news_report.prompts.json``，內容就是報告裡的 ``prompts`` 欄位
  （實際送進 chat 的 messages 與搜尋查詢），方便另外核對；未設定時不產生
  額外檔案。``prompts`` 本身一律寫進報告與 json，HTML 也直接顯示。
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from fa.utils.logging_setup import get_logger

log = get_logger(__name__)

__all__ = [
    "PROMPT_VERSION",
    "build_news_report",
    "news_report_paths",
]

PROMPT_VERSION = "sector-news-v1"

STATUS_OK = "ok"
STATUS_UNAVAILABLE = "unavailable"
STATUS_NO_SECTORS = "no_sectors"

SEARCH_PROVIDER = "deepseek"
SEARCH_COUNT = 8
MAX_ITEMS_PER_SECTOR = 8
# 沒有日期的報導無法確認是否落在新聞視窗內，只保留少量並排在最後。
MAX_UNDATED_ITEMS = 2
SECOND_QUERY_THRESHOLD = 4
LOW_COVERAGE_THRESHOLD = 0.5
ITEM_TEXT_CHARS = 300
QUERY_MAX_CHARS = 120
# `thinking={"type": "disabled"}` 真的能關掉 reasoning（實測 reasoning_tokens
# 從 48 掉到 0，prompt_tokens 39→13）；關掉後輸出額度不會被 reasoning 吃光，
# 2500 已足夠。`_run_chat` 仍保留「空回覆加倍重試一次」當保險。
SECTOR_MAX_TOKENS = 2500
OVERALL_MAX_TOKENS = 2500
CHAT_RETRY_MAX_TOKENS = 5000
CHAT_TEMPERATURE = 0.2

THINKING_ENV = "FA_NEWS_THINKING"
PROMPTS_ENV = "FA_NEWS_DEBUG_PROMPTS"
PROMPTS_SUFFIX = "_news_report.prompts.json"

# 中文板塊名 → 英文查詢詞。中文查詢容易只抓到中文圈新聞（aastocks 等），
# 第一條查詢改用英文板塊詞＋美股持倉名，讓美國大型股新聞回到英文來源。
_SECTOR_EN_TERMS = {
    "醫療保健": "Healthcare pharma",
    "醫療": "Healthcare pharma",
    "健康護理": "Healthcare",
    "醫藥": "Pharma",
    "半導體": "Semiconductor",
    "資訊科技": "Technology",
    "科技": "Technology",
    "軟體": "Software",
    "金融": "Financial",
    "銀行": "Banking",
    "保險": "Insurance",
    "消費": "Consumer",
    "非必需消費": "Consumer discretionary",
    "必需消費": "Consumer staples",
    "工業": "Industrial",
    "能源": "Energy",
    "原物料": "Materials",
    "材料": "Materials",
    "通訊服務": "Communication services",
    "電訊": "Telecom",
    "公用事業": "Utilities",
    "房地產": "Real estate",
    "地產": "Real estate",
}

# 英文板塊詞的關鍵字後備（板塊名可能是「醫療保健設備」這類組合詞）。
_EN_HINTS = (
    ("半導體", "Semiconductor"),
    ("醫療", "Healthcare pharma"),
    ("醫藥", "Pharma"),
    ("保健", "Healthcare"),
    ("科技", "Technology"),
    ("軟體", "Software"),
    ("金融", "Financial"),
    ("銀行", "Banking"),
    ("消費", "Consumer"),
    ("工業", "Industrial"),
    ("能源", "Energy"),
    ("材料", "Materials"),
    ("原物料", "Materials"),
    ("通訊", "Communication services"),
    ("電訊", "Telecom"),
    ("公用", "Utilities"),
    ("房地產", "Real estate"),
)

_DATE_RE = re.compile(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})")
_MARKDOWN_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
_HTTP_PREFIXES = ("http://", "https://")
# 網址尾端常被模型或搜尋結果黏上中文/英文標點，清掉才不會變成壞連結。
_TRAILING_URL_PUNCT = "。，、；）)]},;"

_SYSTEM_PROMPT = (
    "你是嚴謹的產業新聞編輯。你只能使用使用者提供的資料，不得引入任何外部知識、"
    "推測，或自行補上資料裡沒有的數字。\n"
    "規則：\n"
    "1. 只輸出繁體中文 Markdown。\n"
    "2. 每一項事實都必須引用來源，寫成 [標題](網址)；網址只能取自使用者提供的資料，"
    "不得自行生成、改寫或拼接網址。\n"
    "3. 禁止使用 [1]、[2] 這類編號引用；每個論點後面都必須是完整的 Markdown 連結。\n"
    "4. 不得出現資料中沒有的數字、日期、價格、漲跌幅、目標價、評級或財測；資料沒寫"
    "就寫「資料未提供」。\n"
    "5. 不要把舊聞寫成當前事件；每一項要點都標明報導日期。\n"
    "6. 輸出 3–6 個要點（Markdown 清單），不要寫開場白或結尾客套話。\n"
)

_OVERALL_SYSTEM_PROMPT = (
    "你是盡責的投資研究編輯。只能根據使用者提供的各板塊摘要做整合，不得加入新事實、"
    "新數字、新日期或任何外部知識；原文的 [標題](網址) 引用必須保留，"
    "且不得改成 [1] 這類編號引用。\n"
    "輸出繁體中文 Markdown：先寫 2–3 句全局重點，再列 3–5 個跨板塊要點；"
    "不得提供投資建議或買賣評級。\n"
)


class _ApiFailure(Exception):
    """一次 DeepSeek 呼叫失敗；由 :func:`build_news_report` 轉成 unavailable。"""

    def __init__(self, warning: str):
        super().__init__(warning)
        self.warning = warning


@dataclass
class _Budget:
    """單次呼叫的 API 用量上限（付費護欄）。"""

    max_searches: int
    max_chat_calls: int
    searches: int = 0
    chat_calls: int = 0

    def can_search(self) -> bool:
        return self.searches < self.max_searches

    def can_chat(self) -> bool:
        return self.chat_calls < self.max_chat_calls


@dataclass
class _SectorBucket:
    """同一產業的持倉（權重直接相加，永不重新歸一化）。"""

    sector: str
    sector_source: str
    weight: float = 0.0
    tickers: list[str] = field(default_factory=list)
    # (ticker, name, weight)：用來挑權重最大的持股寫進英文查詢。
    holdings: list[tuple[str, str, float]] = field(default_factory=list)
    mappings: list[Any] = field(default_factory=list)
    terms: list[str] = field(default_factory=list)


def news_report_paths(fund_code: str, save_dir: Path | str) -> tuple[Path, Path]:
    """回傳 ``(json_path, html_path)``。"""
    out_dir = Path(save_dir)
    return (
        out_dir / f"{fund_code}_news_report.json",
        out_dir / f"{fund_code}_news_report.html",
    )


def news_prompts_path(fund_code: str, save_dir: Path | str) -> Path:
    """回傳除錯用 prompt dump 檔路徑（只有 ``FA_NEWS_DEBUG_PROMPTS=1`` 才寫）。"""
    return Path(save_dir) / f"{fund_code}{PROMPTS_SUFFIX}"


# ---------------------------------------------------------------------------
# 日期
# ---------------------------------------------------------------------------
def _as_date(value: Any) -> date | None:
    """把 ``date`` / ``datetime`` / 字串解析成日期；無法解析回傳 ``None``。"""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    match = _DATE_RE.search(str(value))
    if match is None:
        return None
    try:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None


def _resolve_as_of(value: Any, fallback: date | None) -> date:
    return _as_date(value) or fallback or date.today()


def _iso_date(value: date | None) -> str | None:
    return value.isoformat() if value is not None else None


# ---------------------------------------------------------------------------
# 延遲載入：缺少 requests／模組時 GUI 仍可啟動
# ---------------------------------------------------------------------------
def _load_deepseek():
    """載入 DeepSeek 客戶端；不可用時回傳 ``None``。"""
    try:
        from fa.data import deepseek
    except Exception as exc:  # noqa: BLE001 - 缺套件時只降級，不讓呼叫端崩潰
        log.warning("無法載入 fa.data.deepseek：%s", exc)
        return None
    return deepseek


def _load_sectors():
    """載入產業解析模組；不可用時回傳 ``None``。"""
    try:
        from fa.data import sectors
    except Exception as exc:  # noqa: BLE001 - 產業模組缺失時退化為 no_sectors
        log.warning("無法載入 fa.data.sectors：%s", exc)
        return None
    return sectors


def _resolve_model(deepseek_module: Any) -> str:
    """取得模型名稱；``allow_network=False`` 避免多打一次 models 端點。"""
    resolver = getattr(deepseek_module, "resolve_model", None)
    if callable(resolver):
        try:
            return str(resolver(allow_network=False))
        except TypeError:
            try:
                return str(resolver())
            except Exception as exc:  # noqa: BLE001 - 退回預設模型即可
                log.warning("解析模型名稱失敗：%s", exc)
        except Exception as exc:  # noqa: BLE001 - 退回預設模型即可
            log.warning("解析模型名稱失敗：%s", exc)
    return str(getattr(deepseek_module, "_DEFAULT_MODEL", "deepseek-flash"))


def _api_warning(exc: BaseException) -> str:
    return f"DeepSeek 服務無法使用，已停止收集新聞：{exc}"


def _missing_key_warning(exc: BaseException) -> str:
    return (
        "尚未設定 DeepSeek API key（環境變數 FA_DEEPSEEK_API_KEY），"
        f"無法收集板塊新聞：{exc}"
    )


# ---------------------------------------------------------------------------
# 報告骨架 / 成本
# ---------------------------------------------------------------------------
def _new_report(
    *,
    run_id: str,
    fund_code: str,
    holdings_date: str | None,
    as_of: date,
    window_start: date,
    window_end: date,
    model: str,
    status: str,
    warnings: list[str],
) -> dict:
    created_at = datetime.now().isoformat(timespec="seconds")
    return {
        "run_id": run_id,
        "fund_code": fund_code,
        "holdings_date": holdings_date,
        "as_of": _iso_date(as_of),
        "window_start": _iso_date(window_start),
        "window_end": _iso_date(window_end),
        "model": model,
        "status": status,
        "coverage_ratio": 0.0,
        "sectors": [],
        "summary_markdown": "",
        "warnings": list(warnings),
        "cost": {
            "searches": 0,
            "chat_calls": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        },
        # 實際送出的 prompt 一律放進報告（GUI/HTML 會直接顯示）；即使後面
        # 失敗提前返回，這個鍵也一定存在，只是 calls 可能是空的。
        "prompts": {
            "model": model,
            "created_at": created_at,
            "calls": [],
            "queries": [],
        },
        "created_at": created_at,
    }


def _coerce_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _add_usage(cost: dict, usage: Any) -> None:
    """把 chat 回傳的 usage 累加到成本欄位（缺欄位視為 0）。"""
    if not isinstance(usage, dict):
        return
    cost["prompt_tokens"] += _coerce_int(usage.get("prompt_tokens"))
    cost["completion_tokens"] += _coerce_int(usage.get("completion_tokens"))
    total = _coerce_int(usage.get("total_tokens"))
    if total == 0:
        total = _coerce_int(usage.get("prompt_tokens")) + _coerce_int(
            usage.get("completion_tokens"))
    cost["total_tokens"] += total


# ---------------------------------------------------------------------------
# 產業分組
# ---------------------------------------------------------------------------
def _lookup_mapping(mappings: dict, row: Any) -> Any:
    ticker = str(getattr(row, "ticker", "") or "")
    mapping = mappings.get(ticker) if ticker else None
    if mapping is not None:
        return mapping
    for candidate in mappings.values():
        if str(getattr(candidate, "ticker", "") or "") == ticker:
            return candidate
    return None


def _group_by_sector(holdings_view: Any, resolution: Any,
                     sector_module: Any) -> tuple[list[_SectorBucket], float]:
    """依產業彙總權重；回傳 ``(buckets, unresolved_weight)``。"""
    mappings = getattr(resolution, "mappings", {}) or {}
    buckets: dict[str, _SectorBucket] = {}
    unresolved_weight = 0.0

    for row in getattr(holdings_view, "rows", ()) or ():
        try:
            weight = float(getattr(row, "weight", 0.0) or 0.0)
        except (TypeError, ValueError):
            weight = 0.0
        if not math.isfinite(weight) or weight < 0:
            weight = 0.0
        mapping = _lookup_mapping(mappings, row)
        if mapping is None or not getattr(mapping, "is_resolved", False):
            unresolved_weight += weight
            continue
        sector = str(getattr(mapping, "sector", "") or "").strip()
        if not sector:
            unresolved_weight += weight
            continue

        bucket = buckets.get(sector)
        if bucket is None:
            bucket = _SectorBucket(
                sector=sector,
                sector_source=str(getattr(mapping, "sector_source", "") or "unknown"),
            )
            buckets[sector] = bucket
        bucket.weight += weight
        ticker = str(getattr(row, "ticker", "") or getattr(row, "name", "") or "").strip()
        if ticker and ticker not in bucket.tickers:
            bucket.tickers.append(ticker)
        bucket.holdings.append(
            (ticker, str(getattr(row, "name", "") or "").strip(), weight))
        bucket.mappings.append(mapping)

    for bucket in buckets.values():
        bucket.terms = _sector_terms(bucket, sector_module)
        bucket.weight = round(bucket.weight, 6)
    return list(buckets.values()), round(unresolved_weight, 6)


def _sector_terms(bucket: _SectorBucket, sector_module: Any) -> list[str]:
    """彙整該產業的搜尋詞（``query_terms``），去重後最多四個。"""
    terms: list[str] = []
    seen: set[str] = set()
    for mapping in bucket.mappings:
        try:
            found = sector_module.query_terms(mapping) or []
        except Exception as exc:  # noqa: BLE001 - 搜尋詞缺失不影響主流程
            log.warning("取得板塊搜尋詞失敗（%s）：%s", bucket.sector, exc)
            continue
        for term in found:
            text = str(term or "").strip()
            if text and text not in seen:
                seen.add(text)
                terms.append(text)
    return terms[:4]


def _coverage_ratio(resolution: Any, holdings_view: Any) -> float:
    raw = getattr(resolution, "coverage_ratio", None)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        value = float("nan")
    if math.isfinite(value):
        return round(min(max(value, 0.0), 1.0), 6)
    total = 0.0
    for row in getattr(holdings_view, "rows", ()) or ():
        try:
            total += max(float(getattr(row, "weight", 0.0) or 0.0), 0.0)
        except (TypeError, ValueError):
            continue
    resolved = float(getattr(resolution, "resolved_weight", 0.0) or 0.0)
    if total <= 0:
        return 0.0
    return round(min(max(resolved / total, 0.0), 1.0), 6)


def _warnings_for(
    *,
    coverage: float,
    unresolved: Any,
    total_sectors: int,
    limit: int,
) -> list[str]:
    warnings: list[str] = []
    if coverage < LOW_COVERAGE_THRESHOLD:
        warnings.append(
            f"產業分類覆蓋率僅 {coverage * 100:.0f}%，未解析的持倉沒有對應新聞，"
            "報告只涵蓋已解析的部分。"
        )
    unexplained = [str(t) for t in (unresolved or ()) if str(t)]
    if unexplained:
        sample = "、".join(unexplained[:5])
        more = f" 等 {len(unexplained)} 個" if len(unexplained) > 5 else ""
        warnings.append(f"以下持倉無法對應產業：{sample}{more}。")
    if total_sectors > limit:
        warnings.append(
            f"持倉共涵蓋 {total_sectors} 個板塊，本次只取權重前 {limit} 個。"
        )
    return warnings


# ---------------------------------------------------------------------------
# 搜尋
# ---------------------------------------------------------------------------
def _cache_key(query: str, window_start: date, window_end: date) -> str:
    raw = "|".join([
        SEARCH_PROVIDER,
        query,
        window_start.isoformat(),
        window_end.isoformat(),
        str(SEARCH_COUNT),
    ])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _truncate_query(text: str) -> str:
    collapsed = " ".join(str(text or "").split())
    if len(collapsed) <= QUERY_MAX_CHARS:
        return collapsed
    return collapsed[:QUERY_MAX_CHARS].rstrip()


def _is_ascii_label(text: str) -> bool:
    """判斷是否適合直接放進英文查詢（有英文字母、幾乎沒有中日韓字元）。"""
    has_alpha = any(ch.isascii() and ch.isalpha() for ch in text)
    has_cjk = any("\u3400" <= ch <= "\u9fff" for ch in text)
    return has_alpha and not has_cjk


def _english_sector_term(sector: str) -> str:
    """把中文板塊名轉成英文查詢詞；已是英文或查不到時給保守後備。"""
    text = " ".join(str(sector or "").split())
    if not text:
        return "sector"
    if _is_ascii_label(text):
        return text
    term = _SECTOR_EN_TERMS.get(text)
    if term:
        return term
    for key, hint in _EN_HINTS:
        if key in text:
            return hint
    return "sector"


def _top_holding_labels(bucket: _SectorBucket, limit: int = 3) -> list[str]:
    """取權重最大的幾檔持股，優先英文公司名，否則用 ticker。"""
    ordered = sorted(bucket.holdings, key=lambda item: (-item[2], item[0]))[:limit]
    labels: list[str] = []
    for ticker, name, _weight in ordered:
        label = name if name and _is_ascii_label(name) else ticker
        label = " ".join(str(label or "").split())
        if label and label not in labels:
            labels.append(label)
    return labels


def _build_queries(bucket: _SectorBucket, window_start: date,
                   window_end: date) -> list[str]:
    """為板塊組 1–2 條查詢。

    第 1 條走英文：英文板塊詞＋權重最大的 2–3 檔持股（英文名或 ticker），
    避免中文板塊詞只搜到中文圈新聞；第 2 條保留中文板塊詞與 ``query_terms``。
    """
    labels = _top_holding_labels(bucket, limit=3)
    english = _english_sector_term(bucket.sector)
    primary_parts = labels + [english, "news"]
    primary = _truncate_query(" ".join(part for part in primary_parts if part))

    zh_terms = [term for term in bucket.terms
                if term and bucket.sector not in term and term not in bucket.sector]
    secondary_core = bucket.sector
    if zh_terms:
        secondary_core = f"{secondary_core} {zh_terms[0]}"
    secondary = _truncate_query(
        f"{secondary_core} {window_end.isoformat()} 最新消息")

    queries: list[str] = []
    for query in (primary, secondary):
        if query and query not in queries:
            queries.append(query)
    return queries


def _sanitise_url(value: Any) -> str:
    """把網址清成可用形式：去掉 fragment、尾端標點，只接受絕對 http(s) 網址。

    搜尋結果常帶假錨點（``#1``、``#:~:text=...``），模型引用時會把錨點一起
    寫進 Markdown，渲染後就是打不開的連結。這裡只做最小清理：不嘗試
    percent-decode、也不重新編碼，因為像 AASTOCKS 這種雙重編碼的網址解碼後
    反而會壞掉；清完後原樣保留路徑與查詢字串。
    """
    url = str(value or "").strip()
    hash_index = url.find("#")
    if hash_index >= 0:
        url = url[:hash_index]
    url = url.strip().rstrip(_TRAILING_URL_PUNCT).strip()
    if not url.startswith(_HTTP_PREFIXES):
        return ""
    return url


def _result_to_item(result: Any) -> dict | None:
    """把 ``SearchResult`` 正規化成報告用 item；沒有標題或網址就丟棄。"""
    title = str(getattr(result, "title", "") or "").strip()
    url = _sanitise_url(getattr(result, "url", ""))
    if not title or not url:
        return None
    snippet = str(getattr(result, "snippet", "") or "").strip()
    if not snippet:
        snippet = str(getattr(result, "summary", "") or "").strip()
    return {
        "title": title,
        "url": url,
        "site_name": str(getattr(result, "site_name", "") or "").strip(),
        "date": str(getattr(result, "date", "") or "").strip(),
        "snippet": snippet.replace("\n", " ").strip(),
    }


def _order_items(items: list[dict]) -> tuple[list[dict], int]:
    """排序整理後的新聞：有日期的由新到舊，無日期的排最後且最多保留 2 筆。

    回傳 ``(排序後的 items, 無日期筆數)``；無日期筆數是「排序前」的實際數量，
    讓呼叫端可以在 warnings 裡寫出真實筆數。Python 的排序是穩定的，因此
    同日期與無日期項目都會維持原本的先後順序。
    """
    dated: list[tuple[date, dict]] = []
    undated: list[dict] = []
    for item in items:
        published = _as_date(item.get("date"))
        if published is None:
            undated.append(item)
        else:
            dated.append((published, item))
    dated.sort(key=lambda pair: pair[0], reverse=True)
    ordered = [item for _, item in dated]
    ordered.extend(undated[:MAX_UNDATED_ITEMS])
    return ordered, len(undated)


def _filter_items(items: list[dict], window_start: date,
                  seen: set[str]) -> tuple[list[dict], bool]:
    """丟掉早於視窗的報導與壞網址，依 url 去重；回傳 ``(items, has_undated)``。"""
    kept: list[dict] = []
    has_undated = False
    for item in items:
        if not isinstance(item, dict):
            continue
        url = _sanitise_url(item.get("url"))
        if not url:
            continue
        if url in seen:
            continue
        published = _as_date(item.get("date"))
        if published is None:
            has_undated = True
        elif published < window_start:
            continue
        seen.add(url)
        kept.append({
            "title": str(item.get("title", "") or "").strip(),
            "url": url,
            "site_name": str(item.get("site_name", "") or "").strip(),
            "date": str(item.get("date", "") or "").strip(),
            "snippet": str(item.get("snippet", "") or "").strip(),
        })
    return kept, has_undated


def _load_cached_search(repository: Any, cache_key: str,
                        use_cache: bool) -> list[dict] | None:
    if not use_cache or repository is None:
        return None
    try:
        row = repository.load_news_search(cache_key)
    except Exception as exc:  # noqa: BLE001 - 讀快取失敗就當作沒命中
        log.warning("讀取新聞搜尋快取失敗（%s）：%s", cache_key[:12], exc)
        return None
    if not isinstance(row, dict):
        return None
    payload = row.get("result_json")
    if not payload:
        return None
    try:
        data = json.loads(payload)
    except (TypeError, ValueError) as exc:
        log.warning("新聞搜尋快取內容無法解析（%s）：%s", cache_key[:12], exc)
        return None
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return None
    return [item for item in items if isinstance(item, dict)]


def _save_search(repository: Any, record: dict, warnings: list[str]) -> None:
    if repository is None:
        return
    try:
        repository.save_news_search(record)
    except Exception as exc:  # noqa: BLE001 - 快取寫入失敗不影響本報告
        if type(exc).__name__ == "NewsSearchExists":
            log.debug("新聞搜尋快取已存在：%s", record.get("query", ""))
            return
        log.warning("寫入新聞搜尋快取失敗（%s）：%s", record.get("query", ""), exc)
        message = "新聞搜尋快取寫入失敗，重跑時會再次呼叫 API。"
        if message not in warnings:
            warnings.append(message)


def _run_search(deepseek_module: Any, query: str, bucket: _SectorBucket,
                budget: _Budget) -> list[dict]:
    if not budget.can_search():
        return []
    budget.searches += 1
    try:
        response = deepseek_module.search(query, count=SEARCH_COUNT)
    except Exception as exc:  # noqa: BLE001 - 轉成受控的 unavailable 報告
        log.warning("DeepSeek 搜尋失敗（%s / %s）：%s", bucket.sector, query, exc)
        raise _ApiFailure(_api_warning(exc)) from exc
    items: list[dict] = []
    for result in getattr(response, "results", ()) or ():
        item = _result_to_item(result)
        if item is not None:
            items.append(item)
    return items


def _collect_sector_items(
    *,
    deepseek_module: Any,
    bucket: _SectorBucket,
    repository: Any,
    use_cache: bool,
    window_start: date,
    window_end: date,
    fund_code: str,
    created_at: str,
    budget: _Budget,
    cost: dict,
    warnings: list[str],
    search_ids: list[str],
    prompts: _PromptLog | None = None,
) -> tuple[list[dict], int]:
    """收集單一板塊的新聞；回傳 ``(排序後的 items, 無日期筆數)``。"""
    collected: list[dict] = []
    seen: set[str] = set()
    queries = _build_queries(bucket, window_start, window_end)
    if prompts is not None:
        prompts.record_queries(
            sector=bucket.sector, weight=bucket.weight, queries=queries)
    for index, query in enumerate(queries):
        if len(collected) >= MAX_ITEMS_PER_SECTOR:
            break
        if index > 0 and len(collected) >= SECOND_QUERY_THRESHOLD:
            break
        if not budget.can_search():
            log.info("已達搜尋次數上限，板塊 %s 只使用現有結果", bucket.sector)
            break

        key = _cache_key(query, window_start, window_end)
        cached = _load_cached_search(repository, key, use_cache)
        if cached is not None:
            log.info("[%s] 板塊新聞命中快取：%s", fund_code, bucket.sector)
            raw_items = cached
        else:
            raw_items = _run_search(deepseek_module, query, bucket, budget)
            cost["searches"] += 1
            record = {
                "search_id": f"srch_{key[:16]}",
                "cache_key": key,
                "fund_code": fund_code,
                "sector": bucket.sector,
                "query": query,
                "window_start": window_start.isoformat(),
                "window_end": window_end.isoformat(),
                "provider": SEARCH_PROVIDER,
                "status": "ok" if raw_items else "empty",
                "result_json": json.dumps(
                    {"query": query, "items": raw_items}, ensure_ascii=False),
                "requested_at": created_at,
                "finished_at": created_at,
            }
            _save_search(repository, record, warnings)

        search_id = f"srch_{key[:16]}"
        if search_id not in search_ids:
            search_ids.append(search_id)
        fresh, _ = _filter_items(raw_items, window_start, seen)
        collected.extend(fresh)
    ordered, undated_count = _order_items(collected)
    return ordered[:MAX_ITEMS_PER_SECTOR], undated_count


# ---------------------------------------------------------------------------
# 摘要
# ---------------------------------------------------------------------------
def _clip(text: str, limit: int = ITEM_TEXT_CHARS) -> str:
    collapsed = " ".join(str(text or "").split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[:limit].rstrip() + "…"


def _sector_user_prompt(
    *,
    fund_code: str,
    holdings_date: str | None,
    window_start: date,
    window_end: date,
    bucket: _SectorBucket,
    items: list[dict],
) -> str:
    lines = [
        f"基金：{fund_code}",
        f"持倉日期：{holdings_date or '未知'}（持倉揭露日，不是新聞日期）",
        f"新聞視窗：{window_start.isoformat()} 至 {window_end.isoformat()}",
        f"板塊：{bucket.sector}（持倉權重 {bucket.weight * 100:.2f}%）",
        "",
        "以下是唯一可使用的資料：",
    ]
    for index, item in enumerate(items, start=1):
        lines.extend([
            f"[{index}] 標題：{item.get('title', '')}",
            f"    網址：{item.get('url', '')}",
            f"    網站：{item.get('site_name') or '未提供'}",
            f"    日期：{item.get('date') or '未提供'}",
            f"    摘要：{_clip(item.get('snippet', '')) or '未提供'}",
        ])
    lines.extend(["", f"請只根據以上資料，輸出板塊「{bucket.sector}」的新聞摘要。"])
    return "\n".join(lines)


def _overall_user_prompt(
    *,
    fund_code: str,
    holdings_date: str | None,
    window_start: date,
    window_end: date,
    sectors: list[dict],
) -> str:
    lines = [
        f"基金：{fund_code}",
        f"持倉日期：{holdings_date or '未知'}（持倉揭露日，不是新聞日期）",
        f"新聞視窗：{window_start.isoformat()} 至 {window_end.isoformat()}",
        "",
        "以下是各板塊的新聞摘要（唯一可使用的資料）：",
    ]
    for sector in sectors:
        lines.extend([
            "",
            f"## {sector['sector']}（權重 {sector['weight'] * 100:.2f}%）",
            str(sector.get("summary_markdown") or "").strip() or "（無摘要）",
        ])
    urls: list[str] = []
    for sector in sectors:
        for item in sector.get("items", ()):
            url = str(item.get("url") or "")
            if url and url not in urls:
                urls.append(url)
    if urls:
        lines.extend(["", "可引用的來源網址（只能使用這些）："])
        lines.extend(f"- {url}" for url in urls[:20])
    lines.extend([
        "",
        f"請整合成一份全局摘要。最後一行寫「新聞視窗：{window_start.isoformat()} 至 "
        f"{window_end.isoformat()}」。",
    ])
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 思考開關 / prompt dump
# ---------------------------------------------------------------------------
def _thinking_setting() -> tuple[bool, str | None]:
    """讀 ``FA_NEWS_THINKING``，回傳 ``(thinking_disabled, warning)``。

    預設關閉思考：``off``（或未設定）會在請求帶 ``thinking={"type":
    "disabled"}``；``on`` 不送該欄位，保留模型思考。其他值一律當 ``off``
    並回報警告，避免使用者以為自己開了思考。
    """
    raw = os.environ.get(THINKING_ENV)
    if raw is None:
        return True, None
    value = raw.strip().lower()
    if value in ("", "off"):
        return True, None
    if value == "on":
        return False, None
    return True, (
        f"環境變數 {THINKING_ENV}={raw!r} 不是 on/off，已按 off 處理（關閉思考）。"
    )


def _prompts_enabled() -> bool:
    """``FA_NEWS_DEBUG_PROMPTS=1`` 時才輸出 prompt 除錯檔。"""
    return os.environ.get(PROMPTS_ENV, "").strip() == "1"


@dataclass
class _PromptLog:
    """收集實際送出的 chat 內容與搜尋查詢。

    ``target`` 指向 ``report["prompts"]``，每筆記錄都會即時同步過去，因此
    無論是成功、降級還是中途失敗的報告，``prompts`` 都反映實際完成過的呼叫。
    """

    model: str
    created_at: str
    calls: list[dict] = field(default_factory=list)
    queries: list[dict] = field(default_factory=list)
    target: dict | None = None

    def record_chat(self, *, label: str, model: str, max_tokens: int,
                    temperature: float, thinking: str, messages: list[dict],
                    usage: Any) -> None:
        self.calls.append({
            "label": label,
            "model": model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "thinking": thinking,
            # 這裡放的就是實際傳進 chat() 的 messages：不重新拼、不截斷。
            "messages": [dict(message) for message in messages],
            "usage": dict(usage) if isinstance(usage, dict) else {},
        })
        self._sync()

    def record_queries(self, *, sector: str, weight: float,
                       queries: list[str]) -> None:
        self.queries.append({
            "sector": sector,
            "weight": round(float(weight), 6),
            "queries": list(queries),
        })
        self._sync()

    def as_dict(self) -> dict:
        return {
            "model": self.model,
            "created_at": self.created_at,
            "calls": self.calls,
            "queries": self.queries,
        }

    def _sync(self) -> None:
        """把目前內容寫回 ``report["prompts"]``（同一個 dict 物件）。"""
        if self.target is not None:
            self.target.clear()
            self.target.update(self.as_dict())


def _write_prompts_file(path: Path, prompts: dict) -> None:
    """寫出 prompt 除錯檔；內容就是 ``report["prompts"]``，兩者不會分叉。"""
    try:
        path.write_text(
            json.dumps(prompts, ensure_ascii=False, indent=2),
            encoding="utf-8")
    except OSError as exc:
        log.warning("寫入 prompt 除錯檔失敗（%s）：%s", path, exc)
        return
    log.info("prompt 除錯檔 → %s", path.name)


# ---------------------------------------------------------------------------
# chat 呼叫
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class _ChatReply:
    """與 ``deepseek.ChatResult`` 形狀相容的最小回覆物件。"""

    text: str
    model: str
    citations: tuple
    usage: dict
    raw: dict


def _chat_call(
    deepseek_module: Any,
    messages: list[dict],
    model: str,
    max_tokens: int,
    *,
    thinking_disabled: bool,
) -> Any:
    """呼叫 chat；關閉思考時把 ``thinking`` 欄位放進請求 body。

    ``deepseek.chat()`` 沒有開放額外欄位的參數，而 ``reasoning_effort``／
    ``effort`` 都會被 API 靜默忽略；真正有效的是 body 裡的
    ``thinking={"type": "disabled"}``。這裡在模組提供 ``_request`` 時直接組 body
    送出（並用模組自己的解析函式還原回覆），否則退回一般 ``chat()``。
    """
    if not thinking_disabled:
        return deepseek_module.chat(
            messages, model=model, temperature=CHAT_TEMPERATURE,
            max_tokens=max_tokens)
    request = getattr(deepseek_module, "_request", None)
    if not callable(request):
        log.debug("DeepSeek 模組沒有 _request，退回 chat()：thinking 無法關閉")
        return deepseek_module.chat(
            messages, model=model, temperature=CHAT_TEMPERATURE,
            max_tokens=max_tokens)
    body = {
        "model": model,
        "messages": [dict(message) for message in messages],
        "temperature": CHAT_TEMPERATURE,
        "max_tokens": max(_coerce_int(max_tokens), 1),
        "thinking": {"type": "disabled"},
    }
    payload = request("POST", "/v1/chat/completions", payload=body)
    return _chat_result_from_payload(deepseek_module, payload, model)


def _chat_result_from_payload(deepseek_module: Any, payload: Any,
                              model: str) -> _ChatReply:
    """把 chat/completions 的原始 payload 解析成 :class:`_ChatReply`。"""
    data = payload if isinstance(payload, dict) else {}
    choices = data.get("choices")
    message: dict = {}
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        candidate = choices[0].get("message")
        if isinstance(candidate, dict):
            message = candidate
    content = message.get("content")
    extractor = getattr(deepseek_module, "_content_text", None)
    if callable(extractor):
        text = str(extractor(content) or "")
    elif isinstance(content, str):
        text = content
    else:
        text = ""
    collector = getattr(deepseek_module, "_collect_citations", None)
    citations: tuple = ()
    if callable(collector):
        try:
            citations = tuple(collector(data))
        except Exception as exc:  # noqa: BLE001 - 解析引用失敗不影響正文
            log.debug("解析 chat 引用失敗：%s", exc)
    usage = data.get("usage")
    usage_dict = dict(usage) if isinstance(usage, dict) else {}
    used_model = str(data.get("model") or model)
    factory = getattr(deepseek_module, "ChatResult", None)
    if callable(factory):
        try:
            return factory(text=text, model=used_model, citations=citations,
                           usage=usage_dict, raw=data)
        except TypeError as exc:
            log.debug("ChatResult 建構失敗，改用內部回覆物件：%s", exc)
    return _ChatReply(text=text, model=used_model, citations=citations,
                      usage=usage_dict, raw=data)


def _run_chat(
    *,
    deepseek_module: Any,
    messages: list[dict],
    model: str,
    max_tokens: int,
    budget: _Budget,
    cost: dict,
    label: str,
    prompts: _PromptLog | None = None,
    thinking_disabled: bool = True,
) -> Any | None:
    """呼叫 chat，並在回覆沒有文字時加倍 ``max_tokens`` 重試一次。

    預設會在請求關閉 thinking（見 :func:`_chat_call`），因此 reasoning 不會
    吃掉輸出額度；重試只是保險，用來應付模型仍回空字串的偶發情況。
    """
    attempt_tokens = max_tokens
    result = None
    for attempt in (1, 2):
        if not budget.can_chat():
            log.info("已達 chat 次數上限，略過摘要呼叫")
            return result
        budget.chat_calls += 1
        cost["chat_calls"] += 1
        try:
            result = _chat_call(
                deepseek_module,
                messages,
                model,
                attempt_tokens,
                thinking_disabled=thinking_disabled,
            )
        except Exception as exc:  # noqa: BLE001 - 轉成受控的 unavailable 報告
            log.warning("DeepSeek chat 失敗：%s", exc)
            raise _ApiFailure(_api_warning(exc)) from exc
        usage = getattr(result, "usage", None)
        _add_usage(cost, usage)
        if prompts is not None:
            prompts.record_chat(
                label=label,
                model=model,
                max_tokens=attempt_tokens,
                temperature=CHAT_TEMPERATURE,
                thinking="disabled" if thinking_disabled else "enabled",
                messages=messages,
                usage=usage,
            )
        text = str(getattr(result, "text", "") or "").strip()
        if text:
            return result
        log.warning(
            "DeepSeek chat 回覆沒有文字內容（model=%s, max_tokens=%d, attempt=%d）",
            model, attempt_tokens, attempt)
        if attempt == 2:
            break
        attempt_tokens = min(attempt_tokens * 2, CHAT_RETRY_MAX_TOKENS)
    return result


def _clean_url(value: Any) -> str:
    """清理引用網址；無法清理成乾淨的 http(s) 網址時回傳空字串。

    先共用 ``_sanitise_url`` 去掉 fragment 與尾端標點（``#1``、``#:~:text=``、
    句號、括號等），再驗證：不得含空白或非 ASCII 字元、括號必須成對；若只是
    尾段被截斷，會嘗試退到最後一個 ``/`` 前的乾淨前綴，仍不合格就丟棄。
    """
    url = _sanitise_url(value)
    if not url:
        return ""
    if _is_basic_url(url):
        return url
    # 括號不平衡通常代表整段網址都已被模型寫壞，不再搶救。
    if "(" in url or ")" in url:
        return ""
    if "/" in url:
        prefix = url.rsplit("/", 1)[0]
        if not prefix.endswith("/") and _is_basic_url(prefix):
            return prefix
    return ""


def _is_basic_url(url: str) -> bool:
    """只允許乾淨的絕對 http(s) 網址。"""
    if not url.startswith(_HTTP_PREFIXES):
        return False
    if not url.isascii() or any(ch.isspace() for ch in url):
        return False
    if "(" in url or ")" in url:
        return False
    host = url.split("://", 1)[1].split("/", 1)[0]
    return bool(host)


def _normalise_citations(raw_citations: Any, allowed_urls: set[str]) -> list[dict]:
    """把 chat 回傳的 citations 正規化；只保留真的有提供的網址。"""
    output: list[dict] = []
    seen: set[str] = set()
    for raw in raw_citations or ():
        if isinstance(raw, dict):
            url = str(raw.get("url", "") or "").strip()
            title = str(raw.get("title", "") or "").strip()
            cited_text = str(raw.get("cited_text", "") or "").strip()
        else:
            url = str(getattr(raw, "url", "") or "").strip()
            title = str(getattr(raw, "title", "") or "").strip()
            cited_text = str(getattr(raw, "cited_text", "") or "").strip()
        url = _clean_url(url)
        if not url or url in seen:
            continue
        if allowed_urls and url not in allowed_urls:
            continue
        seen.add(url)
        output.append({"url": url, "title": title, "cited_text": cited_text})
    return output


def _citations_from_markdown(markdown: str, allowed_urls: set[str]) -> list[dict]:
    """從摘要 Markdown 的連結推導引用；模型不一定會回傳 citations 標註。"""
    output: list[dict] = []
    seen: set[str] = set()
    for match in _MARKDOWN_LINK_RE.finditer(markdown or ""):
        title = match.group(1).strip()
        url = _clean_url(match.group(2))
        if not url or url in seen:
            continue
        if allowed_urls and url not in allowed_urls:
            continue
        seen.add(url)
        output.append({"url": url, "title": title or url, "cited_text": ""})
    return output


def _merge_citations(primary: list[dict], extra: list[dict]) -> list[dict]:
    """合併兩組引用，保留先出現的順序並依網址去重。"""
    merged = list(primary)
    seen = {citation["url"] for citation in merged}
    for citation in extra:
        if citation["url"] in seen:
            continue
        merged.append(citation)
        seen.add(citation["url"])
    return merged


def _no_items_markdown(sector: str, window_start: date, window_end: date) -> str:
    return (
        f"板塊「{sector}」在 {window_start.isoformat()} 至 "
        f"{window_end.isoformat()} 的新聞視窗內查無可用報導。"
    )


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def build_news_report(
    fund_code: str,
    save_dir: Path,
    holdings_view: Any,
    *,
    as_of: Any = None,
    repository: Any = None,
    window_days: int = 7,
    max_sectors: int = 5,
    use_cache: bool = True,
) -> dict:
    """收集板塊新聞並產生報告；任何供應商失敗都只降級、不往外拋。

    參數
    ----
    fund_code:
        六位基金代碼。
    save_dir:
        輸出目錄；成功時寫入 ``<code>_news_report.json`` 與
        ``<code>_news_report.html``。
    holdings_view:
        :class:`fa.data.holdings_service.HoldingsView`（或其他有 ``rows`` 的物件）。
    as_of:
        新聞視窗截止日；預設為今天（不是持倉日期——持倉揭露日通常落後數週，
        新聞要抓當下，兩者分開呈現）。
    repository:
        ``Repository``；用於讀寫 ``news_searches`` / ``news_reports``。
    window_days:
        新聞視窗長度（日）。
    max_sectors:
        最多處理幾個板塊（依權重排序）。
    use_cache:
        ``False`` 時略過 ``news_searches`` 快取，重新搜尋但仍寫入快取。
    """
    code = str(fund_code or "").strip()
    out_dir = Path(save_dir)
    holdings_date = _iso_date(_as_date(getattr(holdings_view, "holding_date", None)))
    days = max(_coerce_int(window_days), 0)
    limit = max(_coerce_int(max_sectors), 0)
    as_of_date = _resolve_as_of(as_of, None)
    window_end = as_of_date
    window_start = as_of_date - timedelta(days=days)
    run_id = uuid.uuid4().hex[:12]

    deepseek_module = _load_deepseek()
    if deepseek_module is None:
        report = _new_report(
            run_id=run_id,
            fund_code=code,
            holdings_date=holdings_date,
            as_of=as_of_date,
            window_start=window_start,
            window_end=window_end,
            model="",
            status=STATUS_UNAVAILABLE,
            warnings=["找不到 DeepSeek 客戶端模組（fa.data.deepseek），無法收集新聞。"],
        )
        return report

    model = _resolve_model(deepseek_module)
    report = _new_report(
        run_id=run_id,
        fund_code=code,
        holdings_date=holdings_date,
        as_of=as_of_date,
        window_start=window_start,
        window_end=window_end,
        model=model,
        status=STATUS_OK,
        warnings=[],
    )
    cost = report["cost"]
    warnings = report["warnings"]

    thinking_disabled, thinking_warning = _thinking_setting()
    if thinking_warning:
        log.warning(thinking_warning)
        warnings.append(thinking_warning)
    prompts = _PromptLog(
        model=model,
        created_at=report["created_at"],
        target=report["prompts"],
    )

    # 先確認 API key，避免做到一半才失敗。
    api_key = getattr(deepseek_module, "api_key", None)
    if callable(api_key):
        try:
            api_key()
        except Exception as exc:  # noqa: BLE001 - 缺少 key 時回傳 unavailable
            log.warning("DeepSeek API key 不可用：%s", exc)
            report["status"] = STATUS_UNAVAILABLE
            warnings.append(_missing_key_warning(exc))
            return report

    sector_module = _load_sectors()
    if sector_module is None:
        report["status"] = STATUS_NO_SECTORS
        warnings.append("找不到產業解析模組（fa.data.sectors），無法收集板塊新聞。")
        return report

    try:
        resolution = sector_module.resolve_sectors(
            holdings_view, repository=repository, use_cache=use_cache)
    except Exception as exc:  # noqa: BLE001 - 產業模組失敗時退化
        log.warning("產業解析失敗：%s", exc)
        report["status"] = STATUS_NO_SECTORS
        warnings.append(f"產業解析失敗，無法收集板塊新聞：{exc}")
        return report

    try:
        buckets, _unresolved_weight = _group_by_sector(
            holdings_view, resolution, sector_module)
        coverage = _coverage_ratio(resolution, holdings_view)
    except Exception as exc:  # noqa: BLE001 - 產業模組資料異常時同樣退化
        log.warning("[%s] 整理產業分類失敗：%s", code, exc)
        report["status"] = STATUS_NO_SECTORS
        warnings.append(f"產業分類整理失敗，無法收集板塊新聞：{exc}")
        return report
    report["coverage_ratio"] = coverage
    report["warnings"].extend(_warnings_for(
        coverage=coverage,
        unresolved=getattr(resolution, "unresolved", ()),
        total_sectors=len(buckets),
        limit=limit,
    ))

    if not buckets:
        report["status"] = STATUS_NO_SECTORS
        report["warnings"].append("持倉沒有可解析的產業分類，無法收集板塊新聞。")
        return report
    if limit <= 0:
        report["status"] = STATUS_NO_SECTORS
        report["warnings"].append("max_sectors 為 0，未處理任何板塊。")
        return report

    buckets.sort(key=lambda bucket: (-bucket.weight, bucket.sector))
    selected = buckets[:limit]
    budget = _Budget(max_searches=limit * 2, max_chat_calls=limit * 2 + 2)
    search_ids: list[str] = []
    all_citations: list[dict] = []
    sectors_with_items = 0
    empty_summaries: list[str] = []
    undated_total = 0

    try:
        for bucket in selected:
            log.info("[%s] 收集板塊新聞：%s（權重 %.2f%%）",
                     code, bucket.sector, bucket.weight * 100)
            items, undated_count = _collect_sector_items(
                deepseek_module=deepseek_module,
                bucket=bucket,
                repository=repository,
                use_cache=use_cache,
                window_start=window_start,
                window_end=window_end,
                fund_code=code,
                created_at=report["created_at"],
                budget=budget,
                cost=cost,
                warnings=warnings,
                search_ids=search_ids,
                prompts=prompts,
            )
            if undated_count:
                undated_total += undated_count
            allowed_urls = {item["url"] for item in items}
            if items:
                sectors_with_items += 1
                result = _run_chat(
                    deepseek_module=deepseek_module,
                    messages=[
                        {"role": "system", "content": _SYSTEM_PROMPT},
                        {"role": "user", "content": _sector_user_prompt(
                            fund_code=code,
                            holdings_date=holdings_date,
                            window_start=window_start,
                            window_end=window_end,
                            bucket=bucket,
                            items=items,
                        )},
                    ],
                    model=model,
                    max_tokens=SECTOR_MAX_TOKENS,
                    budget=budget,
                    cost=cost,
                    label=f"sector_chat:{bucket.sector}",
                    prompts=prompts,
                    thinking_disabled=thinking_disabled,
                )
                summary_markdown = str(getattr(result, "text", "") or "").strip()
                citations = _merge_citations(
                    _normalise_citations(
                        getattr(result, "citations", ()), allowed_urls),
                    _citations_from_markdown(summary_markdown, allowed_urls),
                )
                if not summary_markdown:
                    # 重試後仍為空：留下佔位文案並明確警告，不讓讀者以為有摘要。
                    empty_summaries.append(bucket.sector)
                    summary_markdown = _no_items_markdown(
                        bucket.sector, window_start, window_end)
                    warnings.append(
                        f"板塊「{bucket.sector}」的 AI 摘要為空（已自動加倍 max_tokens "
                        "重試一次），報告只保留新聞列表。")
            else:
                summary_markdown = _no_items_markdown(
                    bucket.sector, window_start, window_end)
                citations = []
                warnings.append(
                    f"板塊「{bucket.sector}」在新聞視窗內沒有可用報導。")

            for citation in citations:
                if not any(existing["url"] == citation["url"] for existing in all_citations):
                    all_citations.append(citation)
            report["sectors"].append({
                "sector": bucket.sector,
                "sector_source": bucket.sector_source,
                "weight": bucket.weight,
                "tickers": list(bucket.tickers),
                "items": items,
                "summary_markdown": summary_markdown,
                "citations": citations,
            })

        if undated_total:
            warnings.append(
                f"{undated_total} 筆新聞未標示日期，已排到清單末端"
                f"（最多保留 {MAX_UNDATED_ITEMS} 筆）。")

        if sectors_with_items and len(empty_summaries) == sectors_with_items:
            raise _ApiFailure(
                "DeepSeek 對所有板塊摘要都回覆空內容（reasoning 佔滿輸出額度），"
                "本次報告不完整，未寫入檔案；請稍後再試。")

        if any(sector.get("items") for sector in report["sectors"]):
            overall = _run_chat(
                deepseek_module=deepseek_module,
                messages=[
                    {"role": "system", "content": _OVERALL_SYSTEM_PROMPT},
                    {"role": "user", "content": _overall_user_prompt(
                        fund_code=code,
                        holdings_date=holdings_date,
                        window_start=window_start,
                        window_end=window_end,
                        sectors=report["sectors"],
                    )},
                ],
                model=model,
                max_tokens=OVERALL_MAX_TOKENS,
                budget=budget,
                cost=cost,
                label="overall_chat",
                prompts=prompts,
                thinking_disabled=thinking_disabled,
            )
            report["summary_markdown"] = str(
                getattr(overall, "text", "") or "").strip()
            if not report["summary_markdown"]:
                warnings.append(
                    "整體摘要為空（已自動加倍 max_tokens 重試一次），"
                    "只保留各板塊摘要。")
            overall_citations = _merge_citations(
                _normalise_citations(
                    getattr(overall, "citations", ()),
                    {item["url"] for sector in report["sectors"]
                     for item in sector.get("items", ())},
                ),
                _citations_from_markdown(
                    report["summary_markdown"],
                    {item["url"] for sector in report["sectors"]
                     for item in sector.get("items", ())},
                ),
            )
            for citation in overall_citations:
                if not any(existing["url"] == citation["url"] for existing in all_citations):
                    all_citations.append(citation)
        if not report["summary_markdown"]:
            report["summary_markdown"] = (
                f"{window_start.isoformat()} 至 {window_end.isoformat()} 的新聞視窗內，"
                "沒有可彙整的板塊報導。"
            )
    except _ApiFailure as failure:
        log.warning("板塊新聞收集中止：%s", failure.warning)
        report["status"] = STATUS_UNAVAILABLE
        warnings.append(failure.warning)
        return report

    report["status"] = STATUS_OK
    _persist_report(
        repository=repository,
        report=report,
        window_days=days,
        search_ids=search_ids,
        citations=all_citations,
        warnings=warnings,
    )

    json_path, html_path = news_report_paths(code, out_dir)
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        json_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        from fa.viz.news import generate_news_report_html

        generate_news_report_html(code, out_dir, report)
    except Exception as exc:  # noqa: BLE001 - 寫檔失敗只回報，不讓 GUI 崩潰
        log.exception("[%s] 寫入板塊新聞報告失敗", code)
        warnings.append(f"板塊新聞報告寫入失敗：{exc}")
        return report

    if _prompts_enabled():
        _write_prompts_file(news_prompts_path(code, out_dir), report["prompts"])

    log.info("[%s] 板塊新聞報告 → %s / %s", code, json_path.name, html_path.name)
    return report


def _persist_report(
    *,
    repository: Any,
    report: dict,
    window_days: int,
    search_ids: list[str],
    citations: list[dict],
    warnings: list[str],
) -> None:
    """把摘要寫進 ``news_reports``；DB 失敗只記警告，不影響已生成的檔案。"""
    if repository is None:
        return
    record = {
        "run_id": report["run_id"],
        "fund_code": report["fund_code"],
        "holdings_date": report["holdings_date"],
        "model": report["model"],
        "prompt_version": PROMPT_VERSION,
        "window_days": window_days,
        "status": STATUS_OK if report["status"] == STATUS_OK else "partial",
        "sectors_json": json.dumps(report["sectors"], ensure_ascii=False),
        "search_ids_json": json.dumps(search_ids, ensure_ascii=False),
        "citations_json": json.dumps(citations, ensure_ascii=False),
        "report_markdown": report["summary_markdown"],
        "created_at": report["created_at"],
    }
    try:
        repository.save_news_report(record)
    except Exception as exc:  # noqa: BLE001 - DB 失敗不應讓報告消失
        log.warning("寫入板塊新聞報告紀錄失敗：%s", exc)
        warnings.append("板塊新聞報告紀錄寫入資料庫失敗，但檔案已生成。")
