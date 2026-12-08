# -*- coding: utf-8 -*-
"""「大事回顧」的 AI 歸因與報告組裝。

把 :mod:`fa.analysis.event_review` 偵測到的事件，接上新聞搜尋與 DeepSeek
對話，組出前端要渲染的 JSON（``out_dir/<code>_event_review.json``）。

設計上的硬規則：

* 只有**最近** ``lookback_days`` 天內結束的事件才做 AI 歸因，更早的事件只列
  數字（``attribution_status="historical"``），不花任何 API 呼叫。
* 每條要點都必須引用清單內的真實報導；引用不在清單內、或完全沒有引用，整段
  歸因作廢（``no_evidence``）。不接受「可能與…有關」這種無出處的推測。
* 搜尋與歸因結果都走既有的 ``news_searches`` 快取，重跑不重複付費。
* 缺少 NAV、缺 API key、HTML 產生器還沒就緒，都只降級並記 warning，不讓整份
  報告失敗。
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fa.analysis.event_review import EventEpisode, detect_episodes, load_nav_series
from fa.analysis.news_report import (
    _as_date,
    _clean_snippet,
    _host_of,
    _is_aggregator_item,
    _normalise_url,
    _sanitise_url,
    _strip_urls,
    _to_trad,
    _unsupported_numbers,
)
from fa.utils.logging_setup import get_logger

log = get_logger(__name__)

__all__ = ["build_event_review"]

QUERY_MAX_CHARS = 128
ATTRIBUTION_VERSION = "event-attribution-v1"
# 最後手段的後備 id：客戶端沒有 ``provider_id``、設定檔又讀不到時才用它。
EVENT_SEARCH_PROVIDER = "deepseek"
MAX_EVENT_ITEMS = 5
MAX_HOLDING_LABELS = 5
EVENT_CHAT_ATTEMPTS = 3
NO_EVIDENCE_SUMMARY = "新聞視窗內未找到明確報導"

# ---------------------------------------------------------------------------
# 事件偵測參數（報告與圖說用的公開鏡像）
# ---------------------------------------------------------------------------
# 本模組不做偵測；下面這組數字是 :func:`fa.analysis.event_review.detect_episodes`
# 預設參數的鏡像，會原樣寫進報告 JSON 的 ``detection`` 欄位（兩個回傳分支各寫
# 一次，見 ``build_event_review``），前端圖說再讀 ``z_threshold``／``vol_window``
# 標註「幾倍標準差」與「滾動窗口」。逐一說明各數字在偵測流程中的實際作用：
#
# * ``vol_window`` = 30 —— 滾動標準差的回看長度（交易日）。第 i 天只取
#   ``returns[i-30:i]``，**不含當天**（刻意的 look-ahead 防護，見 event_review）。
# * ``z_threshold`` = 2.2 —— 單日觸發門檻：``|日報酬| / 滾動 sigma >= 2.2``
#   且日報酬 != 0。event_review 的三日合計門檻也用同一個 2.2。
# * ``gap_sessions`` = 4 —— 合併天數：同方向、且與「當前事件最後一個觸發日」
#   相隔 <= 4 個交易日的觸發日才併入同一事件，超過就切開。
# * ``per_year`` = 20 —— 每年事件配額：各年先依 severity 由大到小取前 20 個。
# * ``total_cap`` = 30 —— 全部年份合計的總配額：每年篩完後再取前 30 個。
# * ``min_cum_return`` = 1.5 —— 區間累積報酬門檻（%）：``|cum_return| < 1.5``
#   的事件直接丟棄，這步發生在配額之前。
#
# 真正的判定邏輯與參數定義在 ``fa/analysis/event_review.py:121-128``。該函式
# 另外還有兩個沒鏡像到這裡的參數：``min_vol_window`` = 20（滾動窗口的最少樣
# 本數，樣本不足就不判定）與 ``three_day_threshold`` = 2.2（三日合計門檻），
# 所以報告的 ``detection`` 欄位不含這兩者。
# **這些閾值與 event_review.py 的定義重複，兩處必須同步修改**，否則圖說標的
# 門檻會和實際偵測結果對不上。
DETECTION_DEFAULTS = {
    "vol_window": 30,
    "z_threshold": 2.2,
    "gap_sessions": 4,
    "per_year": 20,
    "total_cap": 30,
    "min_cum_return": 1.5,
}

_SYSTEM_PROMPT = (
    "你是基金淨值事件歸因分析師。只能根據使用者提供的報導清單作答，"
    "不得引用清單以外的來源，也不得自行推測沒有報導支持的原因。"
)

_ATTRIBUTION_RE = re.compile(r"^\s*(?:歸因|摘要|原因)\s*[:：]\s*(.+?)\s*$")
_BULLET_RE = re.compile(r"^\s*(?:[-*•·]|\d{1,2}[.)、])\s+(.+?)\s*$")
_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------
def _generated_at() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _naive_now() -> str:
    return datetime.now().replace(microsecond=0).isoformat()


def _weight_of(row: Any) -> float:
    try:
        weight = float(getattr(row, "weight", 0.0) or 0.0)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(weight) or weight <= 0:
        return 0.0
    return weight


def _label_of(row: Any) -> str:
    name = str(getattr(row, "name", "") or "").strip()
    if name:
        return name
    return str(getattr(row, "ticker", "") or "").strip()


def _holding_rows(view: Any) -> list[Any]:
    rows = getattr(view, "rows", None)
    if rows is None:
        return []
    try:
        return [row for row in rows if row is not None]
    except TypeError:
        return []


def _holding_labels(rows: list[Any]) -> list[str]:
    """權重前 5 大的持倉名稱（沒有名稱就用代碼），去重後保留順序。"""
    ranked = sorted(rows, key=lambda row: _weight_of(row), reverse=True)
    labels: list[str] = []
    seen: set[str] = set()
    for row in ranked:
        label = _label_of(row)
        if not label or label in seen:
            continue
        seen.add(label)
        labels.append(label)
        if len(labels) >= MAX_HOLDING_LABELS:
            break
    return labels


def _sector_theme(rows: list[Any], repository: Any) -> str:
    """權重最重的板塊名；解析不可用或失敗時回空字串。

    沒有可讀產業快取的 ``repository`` 時直接跳過：``resolve_sectors`` 在沒有
    快取的情況下會逐一呼叫 yfinance／akshare，讓「只是要一個板塊名」變成慢速
    網路操作；報告其餘部分不需要它。
    """
    if not rows or repository is None:
        return ""
    if not callable(getattr(repository, "load_asset_sectors", None)):
        return ""
    try:
        from fa.data import sectors
    except Exception as exc:  # noqa: BLE001 - 產業模組缺失只降級
        log.warning("無法載入 fa.data.sectors：%s", exc)
        return ""
    try:
        resolution = sectors.resolve_sectors(rows, repository=repository)
    except Exception as exc:  # noqa: BLE001 - 解析失敗只降級
        log.warning("解析持倉板塊失敗：%s", exc)
        return ""

    mappings = getattr(resolution, "mappings", None) or {}
    weights: dict[str, float] = {}
    for row in rows:
        asset_id = str(
            getattr(row, "asset_id", None)
            or getattr(row, "ticker", None)
            or ""
        ).strip()
        mapping = mappings.get(asset_id) if asset_id else None
        sector = getattr(mapping, "sector", None) if mapping is not None else None
        if not sector:
            continue
        try:
            key = sectors._sector_key(sector) or str(sector)
        except Exception:  # noqa: BLE001 - 別名表異常時用原文
            key = str(sector)
        weights[key] = weights.get(key, 0.0) + _weight_of(row)
    if not weights:
        return ""
    return max(weights.items(), key=lambda item: (item[1], item[0]))[0]


def _fit_query(theme: str, anchor: str) -> str:
    """組出 ``"{主題} {錨點}"``，總長度不超過搜尋 API 的 128 字元上限。"""
    suffix = anchor.strip()
    core = theme.strip()
    room = QUERY_MAX_CHARS - len(suffix) - 1
    if room < 1:
        return suffix[:QUERY_MAX_CHARS]
    if len(core) > room:
        core = core[:room].rstrip()
    query = f"{core} {suffix}".strip() if core else suffix
    return query[:QUERY_MAX_CHARS]


def _direction_words(event: EventEpisode) -> str:
    """查詢用的方向詞；下跌事件查「下跌 回調」，其餘查「上漲 反彈」。"""
    return "下跌 回調" if event.direction < 0 else "上漲 反彈"


def _event_queries(event: EventEpisode, theme: str,
                   labels: list[str]) -> list[str]:
    """事件的 3 條查詢：板塊＋方向、持倉＋月份、明確日期區間。

    月份一律用「事件結束月」錨定，不用「最新」。三條查詢刻意各有偏重：

    * a ``{主題} 板塊 {年}年{月}月 {方向詞}``：抓同板塊的行情報導。
    * b ``{labels[0]} {年}年{月}月``：抓個股／持倉相關報導。
    * c ``{主題或labels[0]或"基金"} {起始日} {結束日}``：明確日期區間，
      命中的報導幾乎都落在事件視窗內。

    沒有板塊時 a、b、c 會退化成較短的查詢，甚至互相重複是預期結果；呼叫端
    用 ``dict.fromkeys`` 去重，重複查詢命中同一筆搜尋快取。
    """
    year, month = event.end.year, event.end.month
    anchor = f"{year}年{month}月"
    direction = _direction_words(event)
    topic = theme or (labels[0] if labels else "")
    primary = topic or "基金"
    span = (
        f"{event.start.year}年{event.start.month}月{event.start.day}日 "
        f"{event.end.year}年{event.end.month}月{event.end.day}日"
    )
    return [
        _fit_query(topic, f"板塊 {anchor} {direction}"),
        _fit_query(labels[0] if labels else topic, anchor),
        _fit_query(primary, span),
    ]


_THEME_ALIASES: dict[str, tuple[str, ...]] = {
    "半導體": (
        "半導體", "晶片", "芯片", "積體電路", "集成電路",
        "AI晶片", "科技股", "電子",
    ),
    "醫藥": ("醫藥", "醫療", "生物", "創新藥"),
}

GENERIC_EVENT_KEYWORDS: tuple[str, ...] = ("板塊", "行情")


def _event_keywords(theme: str, labels: list[str]) -> list[str]:
    """事件的報導關鍵詞：字面主題＋持倉名＋同義別名＋通用行情詞。

    只比對字面值會漏掉「積體電路」「AI晶片」「芯片」這類同義報導，所以主題
    命中別名表時把整組同義詞一起加進來；``板塊``、``行情`` 一律加入，讓
    「半導體板塊回調」這種沒有個股名的報導也能進候選。
    """
    words: list[str] = []
    theme_text = str(theme or "").strip()
    if theme_text:
        words.append(theme_text)
    for label in labels or ():
        text = str(label or "").strip()
        if text:
            words.append(text)
    for key, aliases in _THEME_ALIASES.items():
        if key in theme_text:
            words.extend(aliases)
    words.extend(GENERIC_EVENT_KEYWORDS)
    return list(dict.fromkeys(word for word in words if word))


def _cache_key(*parts: str) -> str:
    raw = "|".join([ATTRIBUTION_VERSION, *parts])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _load_cached(repository: Any, cache_key: str, use_cache: bool) -> dict | None:
    if repository is None or not use_cache:
        return None
    try:
        row = repository.load_news_search(cache_key)
    except Exception as exc:  # noqa: BLE001 - 讀不到快取就當沒命中
        log.warning("讀取事件回顧快取失敗（%s）：%s", cache_key[:12], exc)
        return None
    if not isinstance(row, dict):
        return None
    payload = row.get("result_json")
    if not payload:
        return None
    try:
        data = json.loads(payload)
    except (TypeError, ValueError) as exc:
        log.warning("事件回顧快取無法解析（%s）：%s", cache_key[:12], exc)
        return None
    return data if isinstance(data, dict) else None


def _save_cached(repository: Any, record: dict, warnings: list[str]) -> None:
    if repository is None:
        return
    try:
        repository.save_news_search(record)
    except Exception as exc:  # noqa: BLE001 - 快取寫入失敗不影響本報告
        if type(exc).__name__ == "NewsSearchExists":
            log.debug("事件回顧快取已存在：%s", record.get("query", ""))
            return
        log.warning("寫入事件回顧快取失敗（%s）：%s", record.get("query", ""), exc)
        message = "事件回顧快取寫入失敗，重跑時會再次呼叫 API。"
        if message not in warnings:
            warnings.append(message)


def _event_numbers(event: EventEpisode) -> set[str]:
    """事件本身帶的數字（%）；核對摘要時視為有據，不算幻覺。"""
    return {
        f"{abs(event.cum_return):.2f}%",
        f"{abs(event.max_single):.2f}%",
        f"{abs(event.max_drawdown):.2f}%",
        f"{abs(event.cum_return):.2f}",
        f"{abs(event.max_single):.2f}",
    }


def _event_item(result: Any) -> dict | None:
    """把一筆搜尋結果轉成 item；**沒有明確日期就丟棄**（不從 snippet 回填）。"""
    title = _to_trad(str(getattr(result, "title", "") or "").strip())
    url = _sanitise_url(getattr(result, "url", ""))
    published = _as_date(getattr(result, "date", ""))
    if not title or not url or published is None:
        return None
    snippet = str(getattr(result, "snippet", "") or "").strip()
    if not snippet:
        snippet = str(getattr(result, "summary", "") or "").strip()
    snippet = _clean_snippet(_to_trad(snippet))
    return {
        "title": title,
        "url": url,
        "site_name": _host_of(url),
        "date": published.isoformat(),
        "snippet": snippet,
    }


def _matches_keywords(item: dict, keywords: list[str]) -> bool:
    haystack = f"{item.get('title', '')} {item.get('snippet', '')}".lower()
    return any(word.lower() in haystack for word in keywords if word)


def _select_items(results: Any, event: EventEpisode,
                  keywords: list[str]) -> list[dict]:
    """日期視窗 → 聚合頁 → 主題關鍵詞 → 網址去重 → 最多 5 則。

    日期必須是搜尋結果自帶的（``_event_item`` 已丟掉無日期者），視窗為
    ``[start - 2 天, end + 3 天]``。
    """
    window_start = event.start - timedelta(days=2)
    window_end = event.end + timedelta(days=3)
    items: list[dict] = []
    seen: set[str] = set()
    for result in results or ():
        item = result if isinstance(result, dict) else _event_item(result)
        if not isinstance(item, dict):
            continue
        try:
            published = date.fromisoformat(str(item["date"]))
            title = str(item["title"])
            url = str(item["url"])
            site_name = str(item.get("site_name") or "")
        except (KeyError, TypeError, ValueError):
            continue
        if not title or not url:
            continue
        if not (window_start <= published <= window_end):
            continue
        if _is_aggregator_item(title, url, site_name):
            continue
        if keywords and not _matches_keywords(item, keywords):
            continue
        key = _normalise_url(url)
        if key in seen:
            continue
        seen.add(key)
        items.append(item)
    items.sort(key=lambda item: (item["date"], item["title"]))
    return items[:MAX_EVENT_ITEMS]


def _provider_of(client: Any) -> str:
    """客戶端實際服務的供應商 id。

    有 ``provider_id``（:class:`fa.llm.base.LLMClient` 的協定）就用它；測試替身
    或舊模組沒有這個屬性時，退回 :func:`fa.llm.active_provider`。
    """
    provider = str(getattr(client, "provider_id", "") or "").strip().lower()
    if provider:
        return provider
    try:
        from fa import llm

        return str(llm.active_provider() or EVENT_SEARCH_PROVIDER).strip().lower()
    except Exception as exc:  # noqa: BLE001 - 設定檔壞掉時用後備 id
        log.warning("讀取目前 LLM 供應商失敗：%s", exc)
        return EVENT_SEARCH_PROVIDER


def _default_client() -> Any:
    """``fa.llm`` 的預設客戶端；建不起來時回 ``None``（只降級、不拋）。"""
    try:
        from fa import llm

        return llm.default_client()
    except Exception as exc:  # noqa: BLE001 - 客戶端不可用只降級
        log.warning("無法建立 LLM 客戶端：%s", exc)
        return None


def _model_of(client: Any) -> str:
    resolver = getattr(client, "resolve_model", None)
    if callable(resolver):
        try:
            return str(resolver(allow_network=False))
        except TypeError:
            try:
                return str(resolver())
            except Exception as exc:  # noqa: BLE001 - 退回預設模型
                log.warning("解析事件回顧模型名稱失敗：%s", exc)
        except Exception as exc:  # noqa: BLE001 - 退回預設模型
            log.warning("解析事件回顧模型名稱失敗：%s", exc)
    return str(getattr(client, "_DEFAULT_MODEL", "deepseek-flash"))


def _build_prompt(event: EventEpisode, items: list[dict],
                  theme: str = "", labels: list[str] | None = None) -> str:
    direction = "下跌" if event.direction < 0 else "上漲"
    lines = [
        f"事件：{event.start.isoformat()} ~ {event.end.isoformat()}，連續{direction}，"
        f"累積 {event.cum_return:+.2f}%，最大單日 {event.max_single:+.2f}%，"
        f"最大回撤 {event.max_drawdown:.2f}%，共 {event.days} 個交易日。",
        "",
    ]
    context = []
    if theme:
        context.append(f"基金主要投資板塊：{theme}")
    if labels:
        context.append(f"主要持倉：{'、'.join(labels[:5])}")
    if context:
        lines.append("；".join(context) + "。")
        lines.append(
            "若清單報導直接涉及上述板塊或持倉，即可據此說明淨值變動；"
            "不要臆測清單沒有提到的事件（例如個別公司利空）。"
        )
        lines.append("")
    lines += [
        "請只根據下列報導清單，用繁體中文輸出：",
        "歸因：<一句話，60 字內>",
        "要點：（最多 3 條，每條必須以 [標題](網址) 引用清單中的某一則）",
        "",
        f"若清單不足以支持歸因，整段只輸出：{NO_EVIDENCE_SUMMARY_SENTINEL}",
        "",
        "報導：",
    ]
    for index, item in enumerate(items, start=1):
        lines.append(
            f"[{index}] {item['title']} / {item['url']} / "
            f"{item['site_name']} / {item['date']} / {item['snippet']}"
        )
    return "\n".join(lines)


NO_EVIDENCE_SUMMARY_SENTINEL = "無足夠公開報導"


def _strip_invalid_links(text: str, allowed: dict[str, dict]) -> str:
    """把不在清單內的 Markdown 連結拆成純文字（引用作廢）。"""

    def _unwrap(match: re.Match) -> str:
        if _normalise_url(match.group(2)) in allowed:
            return match.group(0)
        return match.group(1)

    return _LINK_RE.sub(_unwrap, text)


def _parse_attribution(text: str, items: list[dict],
                       event_numbers: set[str]) -> tuple[str, list[str], list[dict]]:
    """解析模型回覆；回傳 ``(摘要, 要點, 引用)``，全部無效時都是空值。

    這是逐行掃描的狀態機，優先序如下（先命中就 ``continue``，同一行不會被後面
    的規則重複處理）：

    1. 空行跳過。整份回覆只要含「無足夠公開報導」哨兵字串就直接判定無證據
       ——模型被要求在清單不足時只輸出那一句。
    2. 先剝除 ``**`` 與 ``__``：模型常把「歸因：」加粗，不剝就看不出標籤。
    3. 標籤行 ``歸因：``／``摘要：``／``原因：`` → 當摘要，只認第一個命中的。
    4. 項目符號行（``-``／``*``／``•``／``1.`` 等）→ 收為要點候選。
    5. 含「要點」或開頭是「報導」的行 → 當標題丟棄。
    6. 其他含 Markdown 連結的行 → 也收為要點候選（模型偶爾不加符號）。
    7. 其餘純文字 → 進 ``plain_lines``；掃完仍沒有摘要時，才拿第一行充當摘要。

    失敗語義（寧可空手，不可半真半假）：

    * 摘要：先把不在清單內的連結拆成純文字；若仍含清單外的數字
      （``_unsupported_numbers``），整個摘要作廢（清空），但要點不受牽連。
    * 要點：必須至少有一個連結；**只要有一條引用不在清單內，整條要點作廢**
      （不是只拿掉那條連結，避免句子失去主詞後語意反轉）。要點含清單外數字
      同樣作廢。
    * 引用：只收合格要點裡的連結，以 ``_normalise_url`` 後的字串去重，順序即
      要點出現順序；輸出裡保留的仍是原始 ``item["url"]``。
    * 最後一條要點都沒活下來 → 回三個空值（連合格的摘要也一併丟棄），呼叫端
      據此走 ``no_evidence`` 降級路徑；有要點卻沒有摘要 → 用第一條要點剝掉
      URL 後截 60 字當摘要。
    """
    raw = str(text or "").strip()
    if not raw or NO_EVIDENCE_SUMMARY_SENTINEL in raw:
        return "", [], []
    # 模型常把標籤加粗；先去掉 ``**`` 才認得出「歸因：」。
    raw = raw.replace("**", "").replace("__", "")

    allowed: dict[str, dict] = {}
    for item in items:
        key = _normalise_url(item["url"])
        if key:
            allowed[key] = item

    summary = ""
    bullet_lines: list[str] = []
    plain_lines: list[str] = []
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        match = _ATTRIBUTION_RE.match(stripped)
        if match and not summary:
            summary = match.group(1).strip()
            continue
        bullet_match = _BULLET_RE.match(stripped)
        if bullet_match:
            bullet_lines.append(bullet_match.group(1).strip())
            continue
        if "要點" in stripped or stripped.startswith("報導"):
            continue
        if _LINK_RE.search(stripped):
            bullet_lines.append(stripped)
            continue
        plain_lines.append(stripped)

    if not summary and plain_lines:
        summary = plain_lines[0]

    if summary:
        summary = _strip_invalid_links(summary, allowed).strip()
        if summary and _unsupported_numbers(
            summary, items, context_numbers=event_numbers
        ):
            summary = ""

    bullets: list[str] = []
    citations: list[dict] = []
    seen: set[str] = set()
    for line in bullet_lines:
        links = list(_LINK_RE.finditer(line))
        if not links:
            continue
        # 只要有一條引用不在清單內，整條要點作廢（不接受半真半假）。
        if any(_normalise_url(match.group(2)) not in allowed for match in links):
            continue
        if _unsupported_numbers(line, items, context_numbers=event_numbers):
            continue
        bullets.append(line)
        for match in links:
            key = _normalise_url(match.group(2))
            if key in seen:
                continue
            seen.add(key)
            item = allowed[key]
            citations.append({
                "title": item["title"],
                "url": item["url"],
                "site_name": item["site_name"],
                "date": item["date"],
            })

    if not bullets:
        return "", [], []
    if not summary:
        summary = _strip_urls(bullets[0]).strip()[:60]
    return summary, bullets, citations


# ---------------------------------------------------------------------------
# 搜尋（含 news_searches 快取）
# ---------------------------------------------------------------------------
def _search_items(
    *,
    client: Any,
    query: str,
    event: EventEpisode,
    fund_code: str,
    repository: Any,
    use_cache: bool,
    search_count: int,
    created_at: str,
    warnings: list[str],
    cost: dict,
) -> list[dict]:
    """一條查詢的搜尋結果（原始轉換後的 item，尚未套事件視窗過濾）。"""
    key = _cache_key(
        query,
        event.start.isoformat(),
        event.end.isoformat(),
        str(search_count),
    )
    cached = _load_cached(repository, key, use_cache)
    if isinstance(cached, dict) and isinstance(cached.get("items"), list):
        return [item for item in cached["items"] if isinstance(item, dict)]

    if client is None:
        return []
    try:
        response = client.search(query, count=search_count)
    except TypeError:
        # 某些測試替身／替代客戶端只接受位置參數；退回最小呼叫。
        try:
            response = client.search(query)
        except Exception as exc:  # noqa: BLE001 - 單一查詢失敗不讓整份報告失敗
            log.warning("事件回顧搜尋失敗（%s）：%s", query, exc)
            warnings.append(f"事件 {event.start} ~ {event.end} 搜尋失敗：{exc}")
            return []
    except Exception as exc:  # noqa: BLE001 - 單一查詢失敗不讓整份報告失敗
        log.warning("事件回顧搜尋失敗（%s）：%s", query, exc)
        warnings.append(f"事件 {event.start} ~ {event.end} 搜尋失敗：{exc}")
        return []

    cost["searches"] += 1
    served = str(getattr(response, "provider", "") or _provider_of(client))
    items: list[dict] = []
    for result in getattr(response, "results", ()) or ():
        item = _event_item(result)
        if item is not None:
            items.append(item)

    record = {
        "search_id": f"srch_{key[:16]}",
        "cache_key": key,
        "fund_code": fund_code,
        "sector": "event_review",
        "query": query,
        "window_start": event.start.isoformat(),
        "window_end": event.end.isoformat(),
        "provider": served.strip().lower(),
        "status": "ok" if items else "empty",
        "result_json": json.dumps(
            {"query": query, "items": items}, ensure_ascii=False
        ),
        "requested_at": created_at,
        "finished_at": created_at,
    }
    _save_cached(repository, record, warnings)
    return items


def _attribution_cache_key(event: EventEpisode) -> str:
    return _cache_key(f"event:{event.start.isoformat()}:{event.end.isoformat()}")


def _load_attribution_cache(repository: Any, key: str,
                            use_cache: bool) -> tuple[str, list[str], list[dict]] | None:
    data = _load_cached(repository, key, use_cache)
    if not isinstance(data, dict) or data.get("kind") != "event_attribution":
        return None
    summary = data.get("summary")
    bullets = data.get("bullets")
    citations = data.get("citations")
    if not isinstance(summary, str) or not isinstance(bullets, list):
        return None
    if not isinstance(citations, list):
        citations = []
    clean_bullets = [item for item in bullets if isinstance(item, str)]
    clean_citations = [item for item in citations if isinstance(item, dict)]
    return summary, clean_bullets, clean_citations


def _save_attribution_cache(repository: Any, key: str, event: EventEpisode,
                            fund_code: str, summary: str, bullets: list[str],
                            citations: list[dict], created_at: str,
                            warnings: list[str],
                            provider: str = EVENT_SEARCH_PROVIDER) -> None:
    record = {
        "search_id": f"srch_{key[:16]}",
        "cache_key": key,
        "fund_code": fund_code,
        "sector": "event_attribution",
        "query": f"event:{event.start.isoformat()}:{event.end.isoformat()}",
        "window_start": event.start.isoformat(),
        "window_end": event.end.isoformat(),
        "provider": str(provider or EVENT_SEARCH_PROVIDER).strip().lower(),
        "status": "ok",
        "result_json": json.dumps(
            {
                "kind": "event_attribution",
                "summary": summary,
                "bullets": bullets,
                "citations": citations,
            },
            ensure_ascii=False,
        ),
        "requested_at": created_at,
        "finished_at": created_at,
    }
    _save_cached(repository, record, warnings)


# ---------------------------------------------------------------------------
# 單一事件的歸因
# ---------------------------------------------------------------------------
def _attribute_event(
    *,
    event: EventEpisode,
    theme: str,
    labels: list[str],
    client: Any,
    fund_code: str,
    repository: Any,
    use_cache: bool,
    search_count: int,
    created_at: str,
    warnings: list[str],
    cost: dict,
) -> dict:
    """回傳 ``{status, summary, bullets, citations, queries}``。"""
    empty = {
        "attribution_status": "no_evidence",
        "summary": NO_EVIDENCE_SUMMARY,
        "bullets": [],
        "citations": [],
        "queries": [],
    }

    cache_key = _attribution_cache_key(event)
    cached = _load_attribution_cache(repository, cache_key, use_cache)
    if cached is not None:
        summary, bullets, citations = cached
        if not citations or not bullets:
            return empty
        return {
            "attribution_status": "attributed",
            "summary": summary,
            "bullets": bullets,
            "citations": citations,
            "queries": _event_queries(event, theme, labels),
        }

    queries = _event_queries(event, theme, labels)
    if not queries:
        return empty

    keywords = _event_keywords(theme, labels)
    collected: list[dict] = []
    seen: set[str] = set()
    if client is None:
        warnings.append(
            "無法載入 DeepSeek 客戶端，事件只列出數字、不做 AI 歸因。"
        )
    else:
        for query in dict.fromkeys(queries):
            raw_items = _search_items(
                client=client,
                query=query,
                event=event,
                fund_code=fund_code,
                repository=repository,
                use_cache=use_cache,
                search_count=search_count,
                created_at=created_at,
                warnings=warnings,
                cost=cost,
            )
            for item in _select_items(raw_items, event, keywords):
                key = _normalise_url(item["url"])
                if key in seen:
                    continue
                seen.add(key)
                collected.append(item)
    collected.sort(key=lambda item: (item["date"], item["title"]))
    collected = collected[:MAX_EVENT_ITEMS]

    if not collected or client is None:
        return {**empty, "queries": queries}

    messages = [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {"role": "user", "content": _build_prompt(event, collected, theme, labels)},
    ]
    model = _model_of(client)

    def _chat() -> Any:
        kwargs = {"model": model, "temperature": 0.2, "max_tokens": 3000,
                  "thinking": {"type": "disabled"}}
        try:
            return client.chat(messages, **kwargs)
        except TypeError:
            # 不支援 thinking 的替身／舊模組：退回不帶 thinking 的呼叫。
            kwargs.pop("thinking", None)
            try:
                return client.chat(messages, **kwargs)
            except TypeError:
                # 只接受最小參數的替身；退回不帶 temperature/max_tokens。
                return client.chat(messages, model=model)

    def _chat_text(response: Any) -> str:
        text = getattr(response, "text", None)
        if text is None:
            text = str(response or "")
        return str(text or "")

    text = ""
    # 重試策略：只對「空回覆」重試，例外立即放棄。邊界取捨如下：
    #
    # * 空回覆（HTTP 成功但沒有文字）多半是供應端偶發抽風，重打一次通常就好；
    #   而且沒有文字本來就沒東西可解析，重試的代價只是再一次 chat 呼叫，所以
    #   在 ``EVENT_CHAT_ATTEMPTS``（3）次內重試，每次之間固定 sleep 1 秒。這
    #   是為了不讓一次 API 抽風就吃掉整個事件的歸因。
    # * 例外（連線、認證、額度、參數錯誤）代表這次呼叫本身有問題，重試只會
    #   重複失敗並把延遲乘三，所以立刻記 warning、把該事件降級成空歸因回傳，
    #   不讓單一事件拖垮整份報告。
    # * 用完 3 次仍空 → 不再試，往下走「沒有可信引用」的降級路徑（結果照樣
    #   快取，重跑不再付費）。
    # 1 秒是固定退避、沒有指數成長：次數少、事件又是循序處理，不值得為它加
    # 退避曲線。
    for attempt in range(1, EVENT_CHAT_ATTEMPTS + 1):
        try:
            response = _chat()
        except Exception as exc:  # noqa: BLE001 - 歸因失敗只降級
            log.warning("事件回顧 AI 歸因失敗（%s）：%s", cache_key[:12], exc)
            warnings.append(f"事件 {event.start} ~ {event.end} 的 AI 歸因失敗：{exc}")
            return {**empty, "queries": queries}
        cost["chats"] += 1
        text = _chat_text(response)
        if text.strip():
            break
        # 偶發空回覆（log 過「DeepSeek chat 回覆沒有文字內容」）：等一秒再試，
        # 免得一次 API 抽風就吃掉整個事件。
        log.warning(
            "事件回顧 DeepSeek 回覆沒有文字內容（第 %d/%d 次，%s）",
            attempt, EVENT_CHAT_ATTEMPTS, cache_key[:12],
        )
        if attempt < EVENT_CHAT_ATTEMPTS:
            time.sleep(1.0)
    if not text.strip():
        log.warning(
            "事件回顧 DeepSeek 連續 %d 次沒有文字內容（%s）",
            EVENT_CHAT_ATTEMPTS, cache_key[:12],
        )
    summary, bullets, citations = _parse_attribution(
        text, collected, _event_numbers(event)
    )
    if not citations or not bullets:
        # 連「沒有可信引用」也快取：重跑不該再花一次 chat。
        if NO_EVIDENCE_SUMMARY_SENTINEL not in text:
            warnings.append(
                f"事件 {event.start} ~ {event.end}：新聞視窗內有 {len(collected)} 則"
                "報導，但模型回覆沒有可核對的引用，歸因留空。"
            )
        _save_attribution_cache(
            repository, cache_key, event, fund_code, "", [], [],
            created_at, warnings, _provider_of(client),
        )
        return {**empty, "queries": queries}

    _save_attribution_cache(
        repository, cache_key, event, fund_code, summary, bullets, citations,
        created_at, warnings, _provider_of(client),
    )
    return {
        "attribution_status": "attributed",
        "summary": summary,
        "bullets": bullets,
        "citations": citations,
        "queries": queries,
    }


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def _event_label(event: EventEpisode) -> str:
    span = f"{event.start.isoformat()} ~ {event.end.isoformat()}"
    if event.direction < 0:
        return f"{span} 連續下跌 −{abs(event.cum_return):.2f}%"
    return f"{span} 顯著上漲 +{event.cum_return:.2f}%"


def _no_nav_report(fund_code: str, out_dir: Path, warnings: list[str],
                   generated_at: str, elapsed: float) -> dict:
    warnings.append(
        f"找不到 {fund_code} 的 NAV 資料（{out_dir / fund_code / (fund_code + '_daily_nav.csv')}），"
        "無法產生大事回顧。"
    )
    return {
        "status": "no_nav",
        "fund_code": fund_code,
        "generated_at": generated_at,
        "window_start": "",
        "window_end": "",
        "nav_days": 0,
        "detection": dict(DETECTION_DEFAULTS),
        "series": [],
        "events": [],
        "warnings": warnings,
        "cost": {"searches": 0, "chats": 0, "elapsed": round(elapsed, 3)},
    }


def _write_outputs(report: dict, out: Path, fund_code: str,
                   warnings: list[str]) -> None:
    # 先把 HTML 產生好，這樣渲染器的 warning 才會被寫進 JSON。
    html: str | None = None
    try:
        from fa.viz.event_review import render_event_review_html
    except Exception as exc:  # noqa: BLE001 - 渲染器可能還沒就緒
        log.warning("事件回顧 HTML 產生器不可用：%s", exc)
        warnings.append(f"事件回顧 HTML 產生器不可用，已跳過 HTML 輸出：{exc}")
    else:
        try:
            html = str(render_event_review_html(report))
        except Exception as exc:  # noqa: BLE001 - HTML 失敗不影響 JSON
            log.warning("產生事件回顧 HTML 失敗：%s", exc)
            warnings.append(f"事件回顧 HTML 產生失敗：{exc}")

    json_path = out / f"{fund_code}_event_review.json"
    try:
        out.mkdir(parents=True, exist_ok=True)
        json_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError as exc:
        log.warning("寫入事件回顧 JSON 失敗（%s）：%s", json_path, exc)
        warnings.append(f"事件回顧 JSON 寫入失敗：{exc}")
        return

    if html is None:
        return
    html_path = out / f"{fund_code}_event_review.html"
    try:
        html_path.write_text(html, encoding="utf-8")
    except OSError as exc:
        log.warning("寫入事件回顧 HTML 失敗（%s）：%s", html_path, exc)
        warnings.append(f"事件回顧 HTML 寫入失敗：{exc}")


def build_event_review(
    fund_code: str,
    out_dir: Path | str,
    view: Any = None,
    *,
    repository: Any = None,
    lookback_days: int = 365,
    use_cache: bool = True,
    deepseek_module: Any = None,
    search_count: int = 10,
) -> dict:
    """組出「大事回顧」報告；同時寫出 JSON（與可選的 HTML）。

    回傳值就是寫進 ``<out_dir>/<code>_event_review.json`` 的 dict；沒有 NAV
    時回 ``status="no_nav"``，不會拋例外。
    """
    started = time.monotonic()
    warnings: list[str] = []
    generated_at = _generated_at()
    created_at = _naive_now()
    out = Path(out_dir)
    code = str(fund_code or "").strip()
    cost = {"searches": 0, "chats": 0, "elapsed": 0.0}

    loaded = load_nav_series(out, code)
    if loaded is None:
        cost["elapsed"] = round(time.monotonic() - started, 3)
        return _no_nav_report(code, out, warnings, generated_at, cost["elapsed"])

    dates, navs, returns = loaded
    episodes = detect_episodes(dates, returns, navs=navs)

    rows = _holding_rows(view)
    labels = _holding_labels(rows)
    theme = _sector_theme(rows, repository)

    # 注入的 client（或舊的 deepseek_module 參數）優先；沒有就用 fa.llm 門面。
    client = deepseek_module
    if client is None:
        client = _default_client()

    window_end = dates[-1]
    events: list[dict] = []
    for episode in episodes:
        payload = {
            "start": episode.start.isoformat(),
            "end": episode.end.isoformat(),
            "direction": episode.direction,
            "cum_return": round(episode.cum_return, 4),
            "max_single": round(episode.max_single, 4),
            "max_drawdown": round(episode.max_drawdown, 4),
            "days": episode.days,
            "severity": round(episode.severity, 4),
            "label": _event_label(episode),
            "attribution_status": "historical",
            "summary": "",
            "bullets": [],
            "citations": [],
            "queries": [],
        }

        age_days = (window_end - episode.end).days
        if age_days > max(0, int(lookback_days)):
            events.append(payload)
            continue

        attribution = _attribute_event(
            event=episode,
            theme=theme,
            labels=labels,
            client=client,
            fund_code=code,
            repository=repository,
            use_cache=use_cache,
            search_count=max(1, int(search_count)),
            created_at=created_at,
            warnings=warnings,
            cost=cost,
        )
        payload.update(attribution)
        events.append(payload)

    cost["elapsed"] = round(time.monotonic() - started, 3)
    report = {
        "status": "ok",
        "fund_code": code,
        "generated_at": generated_at,
        "window_start": dates[0].isoformat(),
        "window_end": window_end.isoformat(),
        "nav_days": len(dates),
        "detection": dict(DETECTION_DEFAULTS),
        "series": [
            {"date": day.isoformat(), "nav": nav, "return": ret}
            for day, nav, ret in zip(dates, navs, returns)
        ],
        "events": events,
        "warnings": warnings,
        "cost": cost,
    }

    _write_outputs(report, out, code, warnings)
    return report

