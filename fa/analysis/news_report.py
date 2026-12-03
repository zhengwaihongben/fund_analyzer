# -*- coding: utf-8 -*-
"""板塊新聞收集與 AI 摘要。

流程：持倉 → 產業解析（:mod:`fa.data.sectors`）→ 依權重取前 ``max_sectors``
個板塊 → 每個板塊以「政策 / 技術 / 公司」三軌查詢呼叫 DeepSeek 搜尋 →
逐板塊一次 chat 摘要 → 一次宏觀政策搜尋 → 最後一次 chat 整合全體摘要。每筆
搜尋都以 deterministic 的 ``cache_key``（含 ``QUERY_VERSION``）寫入
``news_searches``，因此同一組（查詢、視窗、筆數）重跑時可重現同一份新聞、
不重複付費；查詢改版時版本號一變，舊查詢留下的快取就不會被誤命中。

成本護欄：一次呼叫最多 ``max(4, max_sectors * 4 + 2)`` 次搜尋（每板塊三軌＋
最多 1 次放寬關鍵詞的補跑，再加 1–2 次宏觀）與 ``max_sectors + 2`` 次 chat。
宏觀之所以可能是 2 次：主查詢常常只回沒有日期的 PDF／研究報告，需要一次備援
查詢才找得到可用的政策新聞（見 :func:`_collect_macro_items`）。API key 缺失或 DeepSeek 任一端點失敗時，回傳
``status="unavailable"`` 的報告，**不寫任何文件、不往外拋**；產業解析不可用
時退化為 ``status="no_sectors"``。

報告形狀（其他程式依賴，勿改鍵名）::

    {run_id, fund_code, holdings_date, as_of, window_start, window_end, model,
     status, coverage_ratio,
     sectors: [{sector, sector_source, weight, tickers, items: [...],
                summary_markdown, citations: [...]}],
     topics: {counts: {...}, by_sector: [{sector, weight, counts}]},
     macro: {items: [...], summary_markdown, citations: [...]},
     validation: {unknown_links_removed, unsupported_numbers, unlinked_bullets,
                  ok},
     summary_markdown, warnings,
     cost: {searches, chat_calls, prompt_tokens, completion_tokens,
            total_tokens},
     prompts: {model, created_at, calls: [...], queries: [...]},
     created_at}

``items`` 的每一筆都帶 ``topic``（``policy`` / ``technology`` /
``supply_chain`` / ``company``），由 :func:`_classify_topic` 以來源網域與
標題關鍵詞判定；公司動態另有筆數配額，避免個股新聞把板塊新聞擠掉。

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
from urllib.parse import urlsplit

from fa.utils.logging_setup import get_logger

try:  # 繁體轉換是顯示層的加分項；套件缺失時退回原字串，不讓報告產不出來
    from fa.utils.zh import to_traditional as _to_trad_impl
except ImportError:  # pragma: no cover - 只會在不完整安裝時發生
    _to_trad_impl = None

log = get_logger(__name__)


def _to_trad(text: Any) -> str:
    """把標題／摘要轉成繁體；轉換器不可用或轉換失敗時原樣回傳。

    ``fa.utils.zh`` 在缺 OpenCC 時有自己的退路，但模組本身不存在時（精簡安裝）
    import 就會失敗；那種情況下寧可顯示簡體原文，也不要讓整份報告失敗。
    """
    value = str(text or "")
    if not value or _to_trad_impl is None:
        return value
    try:
        return str(_to_trad_impl(value))
    except Exception as exc:  # noqa: BLE001 - 轉換失敗只降級，不影響收集
        log.debug("繁簡轉換失敗：%s", exc)
        return value

__all__ = [
    "PROMPT_VERSION",
    "QUERY_VERSION",
    "build_news_report",
    "news_report_paths",
]

PROMPT_VERSION = "sector-news-v2"

STATUS_OK = "ok"
STATUS_UNAVAILABLE = "unavailable"
STATUS_NO_SECTORS = "no_sectors"

SEARCH_PROVIDER = "deepseek"
SEARCH_COUNT = 8
# 查詢字串在 v2 改成「政策 / 技術 / 公司」三軌；把版本號併進 cache_key，
# 改版後才不會誤命中舊查詢留下的快取（同一組 key 的內容量級完全不同）。
# v3：查詢拿掉 `site:` 運算子，改成「產業詞＋地區詞＋時效詞」的自然語言；
# 舊查詢在 API 上結構性回 0 筆（`(site:a OR site:b)` 實測 0 命中），快取必須
# 失效才不會繼續回放那些空結果。
QUERY_VERSION = 3
MAX_ITEMS_PER_SECTOR = 10
# 公司動態最容易退化成個股新聞；保留少量，其餘名額留給政策與技術類。
MAX_COMPANY_ITEMS = 2
# 宏觀政策只是背景補充，取少量即可，避免稀釋板塊焦點。
MAX_MACRO_ITEMS = 3

TOPIC_POLICY = "policy"
TOPIC_TECHNOLOGY = "technology"
TOPIC_SUPPLY_CHAIN = "supply_chain"
TOPIC_COMPANY = "company"
# 主題列舉順序：報告的 counts 一律照這個順序輸出，同分時也用它決定優先序。
TOPIC_ORDER = (TOPIC_POLICY, TOPIC_TECHNOLOGY, TOPIC_SUPPLY_CHAIN, TOPIC_COMPANY)
# 只有政策／技術類會被優先保留；不在 ``_TOPIC_PRIORITY`` 的類別（公司動態）
# 在超量時最先被丟掉。
_TOPIC_PRIORITY = (TOPIC_POLICY, TOPIC_TECHNOLOGY, TOPIC_SUPPLY_CHAIN)
# 主題代碼 → 給模型看的中文標籤。要點分類（系統提示詞要求的 ``- [政策]``）
# 與新聞清單裡的類別標註共用同一組字，模型才不會自己發明新標籤。
TOPIC_LABELS = {
    TOPIC_POLICY: "政策",
    TOPIC_TECHNOLOGY: "技術",
    TOPIC_SUPPLY_CHAIN: "供應鏈",
    TOPIC_COMPANY: "公司",
}

MACRO_SECTOR_LABEL = "宏觀政策"
# 產業完全解析不出來時的合成板塊標籤：不 early return，改以持股名稱收集
# 公司／政策消息，報告照樣產出，只是板塊區塊會註明「無法解析產業」。
UNCLASSIFIED_SECTOR_LABEL = "未分類"
DEGRADED_MAX_TICKERS = 3
DEGRADED_MAX_QUERY_LABELS = 2
# 市場 → 宏觀政策查詢用的地區詞；未知市場用「全球」，不硬套美國。
_MACRO_REGION_TERMS = {"us": "美國", "cn": "中國", "hk": "香港"}
_GLOBAL_REGION_TERM = "全球"
# 市場 → 板塊三軌查詢用的地區詞。未知市場**不帶地區詞**（空字串），查詢才不會
# 出現「半導體   政策」這種雙空格；宏觀政策另外用 `_GLOBAL_REGION_TERM` 補「全球」。
_QUERY_REGION_TERMS = {"us": "美國", "cn": "中國", "hk": "香港"}

# 沒有日期的報導無法確認是否落在新聞視窗內，只保留少量並排在最後。
MAX_UNDATED_ITEMS = 2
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

# 主題分類的關鍵詞表：純規則、不呼叫 API，讓每筆新聞在配額前就帶有 topic。
# 英文詞一律存小寫（比對時整段文字也先 lower）；純 ASCII 的詞比對時要求詞
# 邊界，否則 ``sec`` 會命中 ``sector``、``r&d`` 會命中 ``rd`` 之類的雜訊。
_TOPIC_KEYWORDS = {
    TOPIC_POLICY: (
        "政策", "監管", "法案", "補貼", "關稅", "出口管制", "制裁", "央行",
        "利率", "降息", "加息", "通脹", "財政", "預算", "稅收", "條例", "新規",
        "fda", "sec", "antitrust", "tariff", "subsidy", "regulation",
    ),
    TOPIC_TECHNOLOGY: (
        "技術", "研發", "專利", "突破", "原型", "量產", "良率", "新產品",
        "發表", "推出", "演算法", "模型", "製程", "晶片設計",
        "breakthrough", "patent", "prototype", "r&d",
    ),
    TOPIC_SUPPLY_CHAIN: (
        "供應鏈", "產能", "缺貨", "擴產", "工廠", "物流", "原料", "庫存",
        "supply chain", "capacity",
    ),
}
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
    "7. 每個要點開頭必須用類別標籤標明：`- [政策] …`、`- [技術] …`、"
    "`- [供應鏈] …`、`- [公司] …`；標籤要與該則新聞的性質一致。\n"
    "8. 整段摘要至少要包含 2 個 [政策] 或 [技術] 要點；如果手上的資料確實沒有這類"
    "內容，就在摘要最後單獨寫一行：本期無政策或技術面訊息。，不要硬湊。\n"
    "9. 每個要點都必須帶至少一個來自資料的 Markdown 連結；沒有連結的推論不要寫。\n"
    "10. 如果資料不足以支撐某個說法，直接寫「資料未提供」，絕對不要用常識、記憶或"
    "推測補上數字、日期、價格或政策細節。\n"
    "11. 不得提供投資建議或買賣評級。\n"
    "12. 只能寫提示詞提供的報導內容，不得評論這份報告本身。禁止出現「資料未提供"
    "基金 XXX 的持倉日期／持股明細／板塊權重」這類關於報告 metadata 的句子，"
    "也不要說明查詢方式、資料來源清單或本系統的處理流程。\n"
    "13. 每個要點都必須獨立成句，不得用「上述」「前述」「該報導」指代其他要點；"
    "讀者只看單一要點時也必須看得懂。\n"
)

_OVERALL_SYSTEM_PROMPT = (
    "你是盡責的投資研究編輯。只能根據使用者提供的宏觀新聞與各板塊摘要做整合，"
    "不得加入新事實、新數字、新日期或任何外部知識；原文的 [標題](網址) 引用必須"
    "保留，且不得改成 [1] 這類編號引用。\n"
    "輸出格式（嚴格遵守）：\n"
    "1. 恰好三個 Markdown 二級標題，順序固定為 `## 政策與監管`、"
    "`## 技術與產品`、`## 產業與公司`；不得新增、刪除、改名或調換順序。\n"
    "2. 每個標題下寫 1–3 個要點（Markdown 清單），每個要點都要帶著來自資料的"
    " [標題](網址) 引用。\n"
    "3. 某一段真的沒有可用資料時，在該標題下單獨寫一行「本期無相關訊息」，"
    "不要用常識、記憶或推測補內容；也不得把其他章節（例如技術、產品或公司類）"
    "的要點搬到這個標題下充數，沒有素材的那一段就只有這一行。\n"
    "4. 標題只是標題：不得把章節說明文字（例如「法規、補貼、關稅、監管機構"
    "動作、利率與通膨」這類提示詞內容）抄進內文，也不得把提示詞本身寫成段落。\n"
    "全文使用繁體中文 Markdown；不得提供投資建議或買賣評級。\n"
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


def _budget_for(limit: int) -> _Budget:
    """單次報告的 API 用量上限。

    每個板塊最多 3 條查詢（政策／技術／公司）；過濾後若一筆都不剩，再補跑 1 次
    放寬關鍵詞的查詢，所以每個板塊要留 4 次。宏觀政策最多 2 次：主查詢，加上
    「主查詢一筆帶日期的結果都沒有」時才跑的 1 次備援（見
    :func:`_collect_macro_items`），因此 ``limit * 4 + 2`` 剛好留得下，不必再加。
    ``max(4, ...)`` 確保 ``limit`` 很小（含 0）時仍留得下板塊補跑與宏觀那幾次。
    chat 是每板塊 1 次＋整體 1 次，另留重試餘裕。
    """
    return _Budget(
        max_searches=max(4, limit * 4 + 2),
        max_chat_calls=limit + 2,
    )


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
    # 產業解析不出來、改由持股本身合成的 bucket；查詢與佔位文案都走降級分支。
    degraded: bool = False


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


# 聚合頁（個股總覽、行情中心）的標題幾乎都帶這些字，內容卻不是新聞；它們會
# 擠掉真正的政策／技術報導，所以在轉成 item 時一律丟棄。簡繁都列，因為同一個
# 站點會依語系給出不同字形（實測那筆垃圾標題就是簡體）。
_AGGREGATOR_TITLE_MARKERS = (
    "個股概覽", "个股概览", "股票價格", "股票价格", "實時行情", "实时行情",
    "走勢圖", "走势图", "新聞資訊", "新闻资讯", "股評", "股评", "財報", "财报",
    "FinScope", "行情中心", "報價中心", "报价中心", "股票行情",
)
# 行情／個股頁的路徑前綴。只比對「路徑開頭」：有些正當新聞的網址中段也含
# ``/quote/``（AASTOCKS 的 ``/sc/(Z(...))/usq/quote/stock-news.aspx``），
# 用「包含」會把真正的新聞一起丟掉。查詢字串不列入判斷。
_AGGREGATOR_PATH_PREFIXES = (
    "/quote/", "/quotes/", "/stock/", "/stocks/", "/company/",
)


def _is_aggregator_item(title: str, url: str, site_name: str = "") -> bool:
    """判斷一筆結果是不是「個股總覽／行情中心」這類聚合頁（命中即丟）。

    兩種訊號：標題含聚合頁字樣（``個股概覽``、``股票價格``、``財報``…），或
    網址路徑以 ``/quote/``、``/quotes/``、``/stock/``、``/stocks/``、
    ``/company/`` 開頭。兩個訊號都是「這頁不是一篇報導」的強證據。
    """
    haystack = f"{title or ''} {site_name or ''}".lower()
    for marker in _AGGREGATOR_TITLE_MARKERS:
        if marker.lower() in haystack:
            return True
    try:
        path = urlsplit(str(url or "")).path or ""
    except ValueError:  # 含未編碼空白或不合法的 IPv6 寫法
        return False
    path = path.strip().lower()
    return any(path.startswith(prefix) for prefix in _AGGREGATOR_PATH_PREFIXES)


def _normalise_item_date(raw: Any) -> str:
    """把各種日期寫法正規化成 ``YYYY-MM-DD``；無法解析回空字串。

    搜尋結果的 ``date`` 有時是完整 ISO 時間戳
    （``2026-12-02T16:00:00+00:00``），直接顯示在頁面上讀者看不懂。這裡
    **只取日期部分、不做時區換算**：換算會讓同一則報導在 UTC 與本地時間下
    落在不同日期，同一組查詢重跑時（快取命中與否）就會得到不同的視窗判斷。
    """
    parsed = _as_date(raw)
    return parsed.isoformat() if parsed is not None else ""


# snippet 只在前 80 個字元內找日期：財經摘要常引用「2025/12/13 同期的出貨量」
# 這種歷史對照或統計期間，全文搜索會把舊聞標成本期新聞。80 字元足以涵蓋
# 「標題 - 日期 時間 來源」這種開頭格式，又不會掃到後面的內文。
_DATE_SNIPPET_CHARS = 80


def _date_from_text(title: str, snippet: str) -> str:
    """從標題或 snippet 開頭找報導日期；找不到回空字串。

    中文年月日（``2026年11月``）刻意不支援：那種寫法在本專案的摘要裡多半是
    統計期間、財測年度或展望，不是報導日期，硬解會製造新的誤判。
    """
    head = str(snippet or "").strip()[:_DATE_SNIPPET_CHARS]
    for candidate in (head, str(title or "").strip()):
        match = _DATE_RE.search(candidate)
        if match is None:
            continue
        parsed = _as_date(match.group(0))
        if parsed is not None:
            return parsed.isoformat()
    return ""


def _resolve_item_date(raw_date: Any, title: str,
                       snippet: str) -> tuple[str, str]:
    """決定一筆新聞的日期與來源：``(YYYY-MM-DD 或 "", "search"/"snippet"/"")``。

    搜尋結果的 ``date`` 常常是空的，但 snippet 開頭就寫著原始報導時間
    （``陸傳祭… - 2025/12/13 上午4:40 外媒…``）。這種情況改用 snippet／標題
    裡的日期並記成 ``snippet``，呼叫端（:func:`_filter_items`）就會把它當成
    有日期的報導套用視窗過濾，而不是當成「未標示日期」留在清單末端。
    """
    normalised = _normalise_item_date(raw_date)
    if normalised:
        return normalised, "search"
    from_text = _date_from_text(title, snippet)
    if from_text:
        return from_text, "snippet"
    return "", ""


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
        # 以下三組鍵由主流程填；先在這裡放預設值，確保任何提早 return 的分支
        # （缺 API key、缺產業模組、max_sectors=0…）回傳的報告也有這些鍵，
        # 下游（HTML／DB）不會 KeyError。
        "topics": {
            "counts": {topic: 0 for topic in TOPIC_ORDER},
            "by_sector": [],
        },
        "macro": {"items": [], "summary_markdown": "", "citations": []},
        # 防幻覺檢查的預設值：真的跑過流程後由主流程覆寫；提早 return 的分支
        # （缺 API key、缺產業模組、max_sectors=0…）也一定帶著這組鍵，下游
        # （HTML／DB）不必判斷鍵是否存在。
        "validation": {
            "unknown_links_removed": 0,
            "unsupported_numbers": [],
            "unlinked_bullets": 0,
            "ok": True,
        },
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


def _fallback_bucket(holdings_view: Any) -> _SectorBucket:
    """``buckets`` 為空時，用持倉本身造一個合成 bucket（sector=未分類）。

    產業解析不出來不代表沒有新聞可收：持股名稱／代碼本身就是最好的查詢錨點，
    至少還能撈到公司動態與監管消息。權重取全部未解析權重的總和（已經解析不
    出產業，全部持股都算在內），tickers 取權重最高的前
    ``DEGRADED_MAX_TICKERS`` 檔，查詢主詞放進 ``terms``（名稱優先，沒有名稱
    才用代碼）。回傳的 bucket 一定存在——就算一筆持倉都讀不到，報告仍會產出，
    只是板塊區塊只剩說明文字（`:func:`_degraded_queries` 回空清單）。
    """
    entries: list[tuple[str, str, float]] = []
    for row in getattr(holdings_view, "rows", ()) or ():
        try:
            weight = float(getattr(row, "weight", 0.0) or 0.0)
        except (TypeError, ValueError):
            weight = 0.0
        if not math.isfinite(weight) or weight < 0:
            weight = 0.0
        ticker = str(getattr(row, "ticker", "") or "").strip()
        name = " ".join(str(getattr(row, "name", "") or "").split())
        if not ticker and not name:
            continue
        entries.append((ticker, name, weight))

    entries.sort(key=lambda item: (-item[2], item[0], item[1]))
    bucket = _SectorBucket(
        sector=UNCLASSIFIED_SECTOR_LABEL,
        sector_source="fallback",
        degraded=True,
    )
    labels: list[str] = []
    for ticker, name, weight in entries:
        bucket.weight += weight
        bucket.holdings.append((ticker, name, weight))
        label = ticker or name
        if label and label not in bucket.tickers:
            bucket.tickers.append(label)
        query_label = name or ticker
        if query_label and query_label not in labels:
            labels.append(query_label)
    bucket.weight = round(bucket.weight, 6)
    bucket.tickers = bucket.tickers[:DEGRADED_MAX_TICKERS]
    bucket.terms = labels[:DEGRADED_MAX_QUERY_LABELS]
    return bucket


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


def _module_call(sector_module: Any, name: str, *args: Any) -> Any:
    """呼叫產業模組的選用函式；模組或函式不存在時回傳 ``None``。

    ``policy_terms`` / ``tech_terms`` / ``policy_sites`` 這批 API 是後加的，
    舊版模組或測試替身不一定有；缺了只該退回後備查詢，不該讓整份報告失敗。
    """
    if sector_module is None:
        return None
    function = getattr(sector_module, name, None)
    if not callable(function):
        return None
    try:
        return function(*args)
    except Exception as exc:  # noqa: BLE001 - 查詢輔助失敗時退回後備字串
        log.warning("產業模組 %s 呼叫失敗：%s", name, exc)
        return None


def _module_call_with_sector(sector_module: Any, name: str, sector: Any,
                             *args: Any) -> Any:
    """先試「帶產業」的新簽名，``TypeError`` 再退回舊簽名。

    ``policy_sites(market, sector)`` / ``tech_sites(sector)`` 的產業參數讓醫藥
    板塊拿到 HHS／FDA 而不是泛用的 SEC／Fed。舊版模組與只吃舊簽名的替身，多傳
    一個位置參數會拋 ``TypeError``；那時**靜默**退回舊簽名，不留警告——這是
    預期中的相容路徑，不是錯誤。

    查詢字串已不再內嵌 ``site:``（見 :func:`_build_queries`），所以正式流程目前
    不呼叫這個相容層；保留它是因為站點清單仍是 ``fa.data.sectors`` 的公開 API，
    後續若要用產業化站點（例如送進分類對照表）不必再寫一次相容判斷。
    """
    if sector_module is None:
        return None
    function = getattr(sector_module, name, None)
    if not callable(function):
        return None
    try:
        return function(*args, sector)
    except TypeError:
        pass
    except Exception as exc:  # noqa: BLE001 - 查詢輔助失敗時退回後備字串
        log.warning("產業模組 %s 呼叫失敗：%s", name, exc)
        return None
    try:
        return function(*args)
    except Exception as exc:  # noqa: BLE001 - 舊簽名也失敗時退回後備字串
        log.warning("產業模組 %s 呼叫失敗（舊簽名）：%s", name, exc)
        return None


def _term_list(value: Any) -> list[str]:
    """把產業模組的回傳值（list／tuple／單一字串／None）整理成字串清單。"""
    if value is None:
        return []
    if isinstance(value, str):
        candidates = [value]
    else:
        try:
            candidates = list(value)
        except TypeError:
            return []
    return [
        text
        for text in (" ".join(str(item or "").split()) for item in candidates)
        if text
    ]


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
    degraded: bool = False,
) -> list[str]:
    warnings: list[str] = []
    if degraded:
        # 降級路徑的 coverage 一定是 0（全都解析不出來），但「只涵蓋已解析的
        # 部分」在這裡是錯的說明——本期其實改用持股名稱收集新聞了，行為說明
        # 由呼叫端的那條 warning 負責，這裡只報覆蓋率本身。
        warnings.append("產業分類覆蓋率為 0%，全部持倉都無法對應產業。")
    elif coverage < LOW_COVERAGE_THRESHOLD:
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
# 主題分類（純規則，不呼叫 API）
# ---------------------------------------------------------------------------
# 來源網域 → 主題的對照表；站點清單是靜態常數，一個 process 只需組一次。
_DOMAIN_TOPIC_CACHE: dict[str, str] | None = None


def _host_of(url: str) -> str:
    """取 url 的 host 並去掉 ``www.``；解析失敗回傳空字串。"""
    try:
        host = urlsplit(str(url or "")).hostname or ""
    except ValueError:  # 例如含未編碼空白或不合法的 IPv6 寫法
        return ""
    host = host.strip().lower()
    if host.startswith("www."):
        host = host[4:]
    return host


def _domain_topic_map() -> dict[str, str]:
    """彙整「網域 → 主題」對照表；產業模組不可用時回傳空表。

    只有政策與技術類有原始來源站點清單（官方公告站、研究／技術媒體），
    因此這裡只建這兩類；其他網域交給標題關鍵詞判斷。
    """
    global _DOMAIN_TOPIC_CACHE
    if _DOMAIN_TOPIC_CACHE is not None:
        return _DOMAIN_TOPIC_CACHE
    module = _load_sectors()
    mapping: dict[str, str] = {}
    # ``policy_sites("unknown")`` 依設計回空 list，所以只走三個已知市場。
    for market in ("us", "cn", "hk"):
        for domain in _term_list(_module_call(module, "policy_sites", market)):
            mapping.setdefault(domain.lower(), TOPIC_POLICY)
    for domain in _term_list(_module_call(module, "tech_sites")):
        mapping.setdefault(domain.lower(), TOPIC_TECHNOLOGY)
    # 產業專屬的監管機關／技術媒體（``_SECTOR_POLICY_SITES`` /
    # ``_SECTOR_TECH_SITES``）不在上面的泛用清單裡。查詢端已經不再內嵌
    # ``site:``（OR 形式在 API 上回 0 筆），這些網域唯一的用途就是分類：
    # 不補進對照表，``fda.gov`` 這種政策來源就會被歸成「公司動態」而受
    # ``MAX_COMPANY_ITEMS`` 配額限制——正是要修的召回問題。
    for table, topic in (
        (getattr(module, "_SECTOR_POLICY_SITES", None), TOPIC_POLICY),
        (getattr(module, "_SECTOR_TECH_SITES", None), TOPIC_TECHNOLOGY),
    ):
        if not isinstance(table, dict):
            continue
        for domains in table.values():
            for domain in _term_list(domains):
                mapping.setdefault(domain.lower(), topic)
    _DOMAIN_TOPIC_CACHE = mapping
    return mapping


def _topic_of_host(host: str) -> str:
    """用網域判主題；``host`` 等於清單網域或其子網域才算命中。"""
    if not host:
        return ""
    for domain, topic in _domain_topic_map().items():
        if host == domain or host.endswith("." + domain):
            return topic
    return ""


def _keyword_hits(text: str, keyword: str) -> bool:
    """比對單一關鍵詞；純 ASCII 的詞要求詞邊界，避免 ``sec`` 命中 ``sector``。"""
    if keyword.isascii():
        return re.search(rf"\b{re.escape(keyword)}\b", text) is not None
    return keyword in text


# 政府／監管機關網域。查詢不再用 ``site:`` 限定官方站之後，網域本身就變成
# 最可靠的政策訊號：任何政府機關發布的內容都算政策類，不必再看標題有沒有
# 命中「政策」「監管」。比對方式是「等於」或「以 ``.<後綴>`` 結尾」，所以
# ``gov`` / ``mil`` 這種頂級網域涵蓋 ``dea.gov``、``army.mil``；``gov.uk``、
# ``gov.cn``、``go.jp`` 這種「gov 在二級」的國別政府網域也一併涵蓋。
_GOV_DOMAIN_SUFFIXES = (
    "gov", "mil",
    "gov.uk", "gov.cn", "gov.hk", "gov.tw", "gov.au", "gov.sg", "gov.br",
    "gov.in", "gov.de", "gov.fr", "gov.it", "gov.es", "govt.nz",
    "go.jp", "gob.es", "gob.mx", "gc.ca", "europa.eu",
)


def _is_government_host(host: str) -> bool:
    """``host`` 是否為政府／監管機關網域（``.gov``、``.gov.xx``、``.mil``…）。"""
    if not host:
        return False
    return any(
        host == suffix or host.endswith("." + suffix)
        for suffix in _GOV_DOMAIN_SUFFIXES
    )


# 公司動態的強訊號：這些字樣幾乎只出現在公司自己發布的公告／新聞稿，
# 即使來源是新聞媒體轉載也一樣。標題限定的理由見 :func:`_classify_topic`。
_COMPANY_TITLE_MARKERS = ("sec filing", "press release", "投資者關係", "investor")


def _classify_topic(item: dict) -> str:
    """用來源網域與標題關鍵詞把一筆新聞歸類；判不出來就當 company。

    判斷順序（後面的規則一律被前面的蓋過）：

    1. 政府網域 → policy。查詢不再限定官方站，一般媒體也會轉載政策消息，
       政府網域是比標題詞更硬的證據。
    2. 政策／技術來源表（產業表＋泛用表）→ 對應主題。
    3. 標題出現 ``SEC filing``／``press release``／``investor`` 等字樣 →
       company。只比對標題：新聞稿常把「政策」寫進摘要，用摘要判斷會誤傷。
    4. 其餘比對標題＋摘要的關鍵詞：取命中數最多的類別，同分時照
       ``_TOPIC_PRIORITY``（policy > technology > supply_chain），全 0 就是
       公司動態——這是保守的預設，因為「公司」類有配額，誤判的代價最小。
    """
    host = _host_of(item.get("url", ""))
    if _is_government_host(host):
        return TOPIC_POLICY
    domain_topic = _topic_of_host(host)
    if domain_topic:
        return domain_topic
    title = str(item.get("title", "") or "").lower()
    if any(marker in title for marker in _COMPANY_TITLE_MARKERS):
        return TOPIC_COMPANY
    text = f"{item.get('title', '')} {item.get('snippet', '')}".lower()
    scores = {
        topic: sum(1 for word in words if _keyword_hits(text, word))
        for topic, words in _TOPIC_KEYWORDS.items()
    }
    best_topic = TOPIC_COMPANY
    best_score = 0
    for topic in _TOPIC_PRIORITY:
        score = scores.get(topic, 0)
        if score > best_score:
            best_topic = topic
            best_score = score
    return best_topic


def _topic_counts(items: list[dict]) -> dict[str, int]:
    """數一筆 items 各主題的筆數；四個鍵一律存在（0 也要有）。"""
    counts = {topic: 0 for topic in TOPIC_ORDER}
    for item in items:
        topic = item.get("topic")
        if topic in counts:
            counts[topic] += 1
    return counts


def _trim_preferring(items: list[dict], limit: int) -> list[dict]:
    """超量時優先保留政策／技術類，並在必須取捨時先丟沒有日期的、再丟較舊的。

    排序後的新聞是「新到舊」，所以「排序較後面的」就是較舊的；用反向索引
    當丟棄順序，最後留下的自然是最新且與板塊最相關的那幾筆。

    ``drop_order`` 是升冪排序後「先被丟」的順序：公司動態（不在
    ``_TOPIC_PRIORITY``）排最前面先丟，政策／技術／供應鏈留到最後；同一層
    內才比日期與新舊。若把類別那層寫成 ``not in``，優先類別反而會排到最前面
    被丟光——這正是這輪改版要修掉的「個股新聞主導」。
    """
    if len(items) <= limit:
        return list(items)
    drop_order = sorted(
        range(len(items)),
        key=lambda index: (
            items[index].get("topic") in _TOPIC_PRIORITY,
            # 無日期的先丟（0 排前面）；有日期的再依原本順序由後往前丟。
            0 if not items[index].get("date") else 1,
            -index,
        ),
    )
    dropped = set(drop_order[: len(items) - limit])
    return [item for index, item in enumerate(items) if index not in dropped]


def _apply_topic_quota(items: list[dict]) -> list[dict]:
    """套用每板塊配額：公司動態最多 ``MAX_COMPANY_ITEMS`` 筆，其餘依總數上限。

    公司動態是最容易退化成「個股新聞」的類別（也是這次改版要修的問題），
    所以先砍它的筆數，再讓政策／技術類去競爭剩下的名額。
    """
    kept: list[dict] = []
    company_count = 0
    for item in items:
        if item.get("topic") == TOPIC_COMPANY:
            if company_count >= MAX_COMPANY_ITEMS:
                continue
            company_count += 1
        kept.append(item)
    return _trim_preferring(kept, MAX_ITEMS_PER_SECTOR)


def _topics_summary(sector_entries: list[dict]) -> dict:
    """彙整報告的 ``topics``：全局筆數＋逐板塊筆數（順序同 ``sector_entries``）。

    只算板塊 items，不含宏觀政策——宏觀是背景資訊，混進來會讓「哪些板塊
    真的有政策/技術新聞」這件事看不出來。
    """
    totals = {topic: 0 for topic in TOPIC_ORDER}
    by_sector: list[dict] = []
    for entry in sector_entries:
        counts = _topic_counts(entry.get("items") or [])
        for topic in TOPIC_ORDER:
            totals[topic] += counts[topic]
        by_sector.append({
            "sector": str(entry.get("sector", "") or ""),
            "weight": float(entry.get("weight") or 0.0),
            "counts": counts,
        })
    return {"counts": totals, "by_sector": by_sector}


# ---------------------------------------------------------------------------
# 搜尋
# ---------------------------------------------------------------------------
def _cache_key(query: str, window_start: date, window_end: date) -> str:
    raw = "|".join([
        SEARCH_PROVIDER,
        # 查詢字串改版時版本號會變，舊快取自然失效，不必手動清 news_searches。
        f"q{QUERY_VERSION}",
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


def _first_term(values: list[str], fallback: str) -> str:
    """取第一個非空字串；全都空就用後備詞。"""
    for value in values:
        text = " ".join(str(value or "").split())
        if text:
            return text
    return fallback


def _join_query_words(term: str, suffix: str) -> str:
    """把補充詞接到查詢主詞後；主詞已含該詞就不重複。

    產業詞表本身常已含「技術」「政策」（例如「先進製程 技術」、「半導體
    政策 補貼」），照字面再接一次只會浪費 ``QUERY_MAX_CHARS`` 的額度。
    """
    parts = [term]
    for word in suffix.split():
        if word not in term:
            parts.append(word)
    return " ".join(parts)


def _region_term(market: str) -> str:
    """市場代碼 → 查詢用的地區詞；未知市場回空字串（查詢裡不留多餘空格）。"""
    return _QUERY_REGION_TERMS.get(str(market or "").strip().lower(), "")


def _region_query(main: str, region: str, tail: str) -> str:
    """組「主詞 ＋ 地區詞 ＋ 時效詞」的自然語言查詢。

    ``region`` 為空字串（未知市場）時只跳過該段，不會留下雙空格；``tail``
    裡已經出現在主詞的詞會由 :func:`_join_query_words` 略過，避免
    「半導體 政策 補貼 美國 政策 監管 最新消息」把同一個詞算兩次、白白吃掉
    ``QUERY_MAX_CHARS`` 的額度。主詞全空時回空字串，呼叫端會跳過該軌。
    """
    base = " ".join(part for part in (main.strip(), region.strip()) if part)
    if not base:
        return ""
    return _join_query_words(base, tail)


def _build_queries(bucket: _SectorBucket, window_start: date, window_end: date,
                   sector_module: Any = None) -> list[tuple[str, str]]:
    """為板塊組「政策 / 技術 / 公司」三軌查詢，回傳 ``[(track, query), ...]``。

    回傳順序就是搜尋順序：政策與技術先跑，因為公司動態有
    ``MAX_COMPANY_ITEMS`` 配額，先跑公司查詢只會讓名額被個股新聞佔滿。
    持股名最多放 1 檔（原本放 3 檔），查詢才不會退化成個股新聞。

    查詢一律是「產業詞 ＋ 地區詞 ＋ 時效詞」的自然語言，**不用 ``site:``**：
    實測 ``(site:a OR site:b)`` 這種 OR 形式在 DeepSeek 搜尋 API 直接回 0 筆，
    而單一 ``site:`` 雖然有結果，抓到的官方站卻多是沒有日期的靜態頁（照樣被
    日期視窗濾掉），兩者都會讓政策／技術兩軌結構性落空。官方網域改由
    :func:`_classify_topic` 在分類階段判斷（見 :func:`_is_government_host`）。

    ``window_start`` / ``window_end`` 只保留在介面裡（呼叫端沿用的簽名），
    查詢本身不再夾日期——日期過濾由 :func:`_filter_items` 統一負責，查詢
    帶日期反而會讓 cache_key 每天變一次。
    """
    if getattr(bucket, "degraded", False):
        return _degraded_queries(bucket, sector_module)
    policy_term = _first_term(
        _term_list(_module_call(sector_module, "policy_terms", bucket.sector)),
        f"{bucket.sector} 政策 監管")
    market = "unknown"
    if bucket.tickers:
        market = _first_term(
            _term_list(_module_call(sector_module, "market_of", bucket.tickers[0])),
            "unknown")
    region = _region_term(market)

    policy_query = _region_query(policy_term, region, "政策 監管 最新消息")

    tech_term = _first_term(
        _term_list(_module_call(sector_module, "tech_terms", bucket.sector)),
        f"{bucket.sector} 技術 研發")
    tech_query = _region_query(tech_term, region, "最新進展 技術突破")

    # 相關性錨點：一檔持股＋地區詞，避免純中文查詢只撈到中文圈股評；沒有可用
    # 持股名時退回英文產業詞，至少還抓得到該產業的英文報導。
    labels = _top_holding_labels(bucket, limit=3)[:1]
    english = _english_sector_term(bucket.sector)
    company_main = labels[0] if labels else english
    company_query = (
        _region_query(company_main, region, "latest news") if company_main else "")

    queries: list[tuple[str, str]] = []
    seen: set[str] = set()
    for track, raw in (
        (TOPIC_POLICY, policy_query),
        (TOPIC_TECHNOLOGY, tech_query),
        (TOPIC_COMPANY, company_query),
    ):
        query = _truncate_query(raw)
        if not query or query in seen:
            continue
        seen.add(query)
        queries.append((track, query))
    return queries


def _degraded_queries(bucket: _SectorBucket, sector_module: Any = None,
                      ) -> list[tuple[str, str]]:
    """降級 bucket 的查詢：一律以持股名稱／代碼當主詞（政策＋公司兩軌）。

    產業詞此時不存在——就是解析不出產業才走到這裡——所以不再硬湊「未分類
    政策 監管」這種查不到東西的查詢；改抓持股本身的監管消息與公司動態，讓
    company 軌仍有東西進來。連一筆持股名稱都沒有時回空清單，呼叫端會把板塊
    區塊寫成「無法解析產業」的說明。
    """
    anchor = " ".join(bucket.terms).strip()
    if not anchor:
        anchor = str(bucket.tickers[0]).strip() if bucket.tickers else ""
    if not anchor:
        return []
    region = ""
    if bucket.tickers:
        market = _first_term(
            _term_list(_module_call(sector_module, "market_of", bucket.tickers[0])),
            "unknown")
        region = _region_term(market)

    queries: list[tuple[str, str]] = []
    seen: set[str] = set()
    for track, raw in (
        (TOPIC_POLICY, _region_query(anchor, region, "政策 監管 最新消息")),
        (TOPIC_COMPANY, _region_query(anchor, region, "公司 最新消息 新聞")),
    ):
        query = _truncate_query(raw)
        if not query or query in seen:
            continue
        seen.add(query)
        queries.append((track, query))
    return queries


def _fallback_query(bucket: _SectorBucket, sector_module: Any = None) -> str:
    """板塊查詢全空時的第二輪查詢：政策詞＋「政策 新聞」。

    第三軌公司查詢已被過濾、政策／技術兩軌也真的沒東西時用這條放寬查詢，
    讓產業媒體的報導還有機會進得來；主詞沿用政策詞，不再加任何運算子。
    降級 bucket 沒有產業詞，改用持股名稱＋「新聞」。
    """
    if getattr(bucket, "degraded", False):
        anchor = " ".join(bucket.terms).strip()
        if not anchor:
            return ""
        return _truncate_query(_join_query_words(anchor, "新聞"))
    term = _first_term(
        _term_list(_module_call(sector_module, "policy_terms", bucket.sector)),
        f"{bucket.sector} 政策 監管")
    return _truncate_query(_join_query_words(term, "政策 新聞"))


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


_LEADING_MARKDOWN_HEADING_RE = re.compile(r"^(?:#{1,6}\s*)+")
_TRAILING_URL_NOTE_RE = re.compile(
    r"\s*(?:網址|url)\s*[:：]\s*\S+\s*$", re.IGNORECASE)


def _clean_snippet(text: str) -> str:
    """清掉 snippet 開頭的 Markdown 標題符號與尾端的「網址：…」註記。

    搜尋 API 常把原文格式原樣帶回來：``# 國務院11月重要政策``、
    ``## 撰文：梁浩碩``，或把出處黏在句尾（``… 網址: www.aastocks.com``）。
    這些是排版雜訊，直接顯示會讓讀者誤以為是正文。只處理這兩種模式與空白
    壓平，不動正文、不改標題，也不放寬 snippet 長度上限。
    """
    cleaned = _LEADING_MARKDOWN_HEADING_RE.sub("", str(text or ""))
    cleaned = _TRAILING_URL_NOTE_RE.sub("", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def _result_to_item(result: Any) -> dict | None:
    """把 ``SearchResult`` 正規化成報告用 item；沒有標題或網址就丟棄。

    ``site_name`` 一律改用網址的 host：搜尋 API 的 ``site_name`` 欄位常常不是
    這篇報導的來源（實測把「San Juan Basin Royalty Trust(SJT)」掛在禮來的新聞
    上），顯示在頁面等於提供錯誤資訊；原始值留在 ``site_name_raw`` 供除錯。
    日期同理：``date`` 只存正規化後的 ``YYYY-MM-DD``，原值留在 ``date_raw``，
    ``date_source`` 記錄這個日期是從元資料（``search``）還是標題／摘要
    （``snippet``）得到的。標題與摘要一律轉繁體，避免同一個板塊混著簡繁兩種字形。
    """
    title = _to_trad(str(getattr(result, "title", "") or "").strip())
    url = _sanitise_url(getattr(result, "url", ""))
    if not title or not url:
        return None
    snippet = str(getattr(result, "snippet", "") or "").strip()
    if not snippet:
        snippet = str(getattr(result, "summary", "") or "").strip()
    snippet = _clean_snippet(_to_trad(snippet))
    raw_site = str(getattr(result, "site_name", "") or "").strip()
    raw_date = str(getattr(result, "date", "") or "").strip()
    published, date_source = _resolve_item_date(raw_date, title, snippet)
    return {
        "title": title,
        "url": url,
        "site_name": _host_of(url),
        "site_name_raw": raw_site,
        "date": published,
        "date_raw": raw_date,
        "date_source": date_source,
        "snippet": snippet,
    }


def _filter_item(item: Any) -> dict | None:
    """正規化單筆（可能來自舊快取的）item；聚合頁與壞網址回傳 ``None``。

    舊快取裡的 item 沒有 ``date_raw``／``site_name_raw``、日期是原始 ISO 值，
    而且可能是本輪才決定要丟的聚合頁；統一在這裡補齊與過濾，快取命中與新
    搜尋兩條路徑的輸出才會一致（否則重跑時同一則新聞會有兩種長相）。
    """
    if not isinstance(item, dict):
        return None
    url = _sanitise_url(item.get("url"))
    if not url:
        return None
    title = _to_trad(str(item.get("title", "") or "").strip())
    site_name = _host_of(url) or str(item.get("site_name", "") or "").strip()
    if _is_aggregator_item(title, url, site_name):
        return None
    raw_date = str(item.get("date_raw") or item.get("date") or "").strip()
    snippet = _clean_snippet(_to_trad(str(item.get("snippet", "") or "").strip()))
    published, date_source = _resolve_item_date(raw_date, title, snippet)
    stored_source = str(item.get("date_source") or "").strip()
    if published and stored_source:
        # 快取（含新格式）已經記錄過來源時沿用：重跑時 ``date_source`` 不能
        # 因為「date_raw 為空、date 有值」就從 snippet 漂移成 search。
        date_source = stored_source
    entry = {
        "title": title,
        "url": url,
        "site_name": site_name,
        "site_name_raw": str(item.get("site_name_raw", "") or "").strip(),
        "date": published,
        "date_raw": raw_date,
        "date_source": date_source,
        "snippet": snippet,
        # 快取命中或舊快取可能沒有 topic；缺了就當場補分類，配額才不會失真。
        "topic": str(item.get("topic") or "").strip(),
    }
    if not entry["topic"]:
        entry["topic"] = _classify_topic(entry)
    return entry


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
    """丟掉聚合頁、壞網址與早於視窗的報導，依 url 去重。

    回傳 ``(items, has_undated)``；``has_undated`` 只代表「有報導但沒有可用
    日期」，用來產生提示，不是錯誤。
    """
    kept: list[dict] = []
    has_undated = False
    for item in items:
        entry = _filter_item(item)
        if entry is None:
            continue
        if entry["url"] in seen:
            continue
        published = _as_date(entry["date"])
        if published is None:
            has_undated = True
        elif published < window_start:
            continue
        seen.add(entry["url"])
        kept.append(entry)
    return kept, has_undated


_TITLE_SUFFIX_RE = re.compile(r"\s*[-|_]\s*([^-|_]{1,20})\s*$")


def _title_key(title: str) -> str:
    """把標題正規化成「近似重複」的比對鍵。

    只剝最常見的站名尾段：``標題 - 證券之星``、``標題 | 新浪財經``、
    ``標題_東財``。分隔符前後可有空白，尾段長度上限 20 字，重複剝到不能再剝。
    括號內容（``長電科技（600584）``）是標題的一部分，不當站名剝掉。最後把
    全形／半形空白壓成單一空格並轉小寫，讓同一則報導被不同媒體轉載時（標題
    相同、只多了自家站名與網域）能落在同一個鍵上。
    """
    key = str(title or "").strip()
    while True:
        stripped = _TITLE_SUFFIX_RE.sub("", key).strip()
        if stripped == key:
            break
        key = stripped
    return re.sub(r"\s+", " ", key).strip().lower()


def _dedupe_items(items: list[dict], seen_urls: set[str],
                  seen_titles: set[tuple[str, str]] | None = None
                  ) -> tuple[list[dict], int, int, int]:
    """跨板塊去重：同一網址、或同一 ``(title_key, date)`` 只留第一次出現。

    板塊依權重由高到低處理，所以重複新聞會留在權重最高的那個板塊。回傳
    ``(保留的 items, 網址重複移除數, 近似標題重複移除數, 其中無日期筆數)``；
    最後一個值讓呼叫端從 ``undated_total`` 扣掉重複項，warnings 才不會把
    同一則新聞算兩次。``seen_titles`` 為 ``None`` 時只做網址去重。
    """
    kept: list[dict] = []
    url_removed = 0
    title_removed = 0
    removed_undated = 0
    for item in items:
        url = _sanitise_url(item.get("url"))
        signature: tuple[str, str] | None = None
        if seen_titles is not None:
            title_key = _title_key(str(item.get("title") or ""))
            if title_key:
                signature = (title_key, str(item.get("date") or ""))
        duplicate_url = bool(url and url in seen_urls)
        duplicate_title = bool(signature and signature in seen_titles)
        if duplicate_url or duplicate_title:
            if duplicate_url:
                url_removed += 1
            else:
                title_removed += 1
            if _as_date(item.get("date")) is None:
                removed_undated += 1
            continue
        if url:
            seen_urls.add(url)
        if signature:
            seen_titles.add(signature)
        kept.append(item)
    return kept, url_removed, title_removed, removed_undated


def _dedupe_cross_sector(items: list[dict],
                         seen: set[str]) -> tuple[list[dict], int, int]:
    """跨板塊去重（只比網址）：同一網址只保留在第一次出現的板塊。

    ``_filter_items`` 的 ``seen`` 只在單一板塊內有效，同一則 IEK 報導會因為
    四個板塊都查得到而重複四次。這裡用正規化後的網址跨板塊比對，回傳
    ``(保留的 items, 移除筆數, 其中沒有日期的筆數)``。
    """
    kept, removed, _title_removed, removed_undated = _dedupe_items(
        items, seen, None)
    return kept, removed, removed_undated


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


def _run_search(deepseek_module: Any, query: str, label: str,
                budget: _Budget) -> list[dict]:
    """跑一次搜尋並在回傳前補上主題分類。

    ``label`` 只用在日誌（板塊名或「宏觀政策」），讓失敗訊息看得出是哪一軌。
    分類放在這裡而不是收集迴圈，是因為快取未命中的路徑也只有這個出口。
    """
    if not budget.can_search():
        return []
    budget.searches += 1
    try:
        response = deepseek_module.search(query, count=SEARCH_COUNT)
    except Exception as exc:  # noqa: BLE001 - 轉成受控的 unavailable 報告
        log.warning("DeepSeek 搜尋失敗（%s / %s）：%s", label, query, exc)
        raise _ApiFailure(_api_warning(exc)) from exc
    items: list[dict] = []
    for result in getattr(response, "results", ()) or ():
        item = _result_to_item(result)
        if item is not None:
            item["topic"] = _classify_topic(item)
            items.append(item)
    return items


def _search_one(
    *,
    deepseek_module: Any,
    query: str,
    label: str,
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
    sector_label: str = "",
) -> list[dict]:
    """跑一條查詢（優先讀快取），回傳**原始** item 清單（尚未過濾）。

    ``cost["searches"]`` 只在真的呼叫 API 時累加，快取命中不算——否則重跑時
    的成本數字會假性膨脹。快取 key 只由查詢字串＋視窗決定，因此同一條查詢在
    「板塊三軌」與「補跑」兩條路徑上都只會付費一次。
    """
    key = _cache_key(query, window_start, window_end)
    cached = _load_cached_search(repository, key, use_cache)
    if cached is not None:
        log.info("[%s] 新聞命中快取（%s）：%s", fund_code, label,
                 sector_label or label)
        raw_items = cached
    else:
        raw_items = _run_search(deepseek_module, query, label, budget)
        cost["searches"] += 1
        record = {
            "search_id": f"srch_{key[:16]}",
            "cache_key": key,
            "fund_code": fund_code,
            "sector": sector_label or label,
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
    return raw_items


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
    sector_module: Any = None,
) -> tuple[list[dict], int]:
    """收集單一板塊的新聞；回傳 ``(配額後 items, 無日期筆數)``。

    三條查詢依 policy → technology → company 的順序跑（順序由
    :func:`_build_queries` 決定）：政策和技術先搶名額，公司動態最後才補位，
    配額才有東西可填。任何一條開始前就檢查預算與總量，達到上限就停。
    """
    collected: list[dict] = []
    seen: set[str] = set()
    queries = _build_queries(bucket, window_start, window_end, sector_module)
    if prompts is not None:
        prompts.record_queries(
            sector=bucket.sector, weight=bucket.weight,
            queries=[query for _track, query in queries])
    for _track, query in queries:
        if len(collected) >= MAX_ITEMS_PER_SECTOR:
            break
        if not budget.can_search():
            log.info("已達搜尋次數上限，板塊 %s 只使用現有結果", bucket.sector)
            break
        raw_items = _search_one(
            deepseek_module=deepseek_module,
            query=query,
            label=bucket.sector,
            repository=repository,
            use_cache=use_cache,
            window_start=window_start,
            window_end=window_end,
            fund_code=fund_code,
            created_at=created_at,
            budget=budget,
            cost=cost,
            warnings=warnings,
            search_ids=search_ids,
        )
        fresh, _ = _filter_items(raw_items, window_start, seen)
        collected.extend(fresh)

    if not collected and budget.can_search():
        # 三條查詢全空：時效詞把範圍收得太窄，或該產業這幾週真的沒有政策新聞。
        # 放寬成政策詞＋「政策 新聞」再試一次——寧可多花一次搜尋，也不要讓
        # 整個板塊變成「查無報導」。
        fallback = _fallback_query(bucket, sector_module)
        if fallback and fallback not in {query for _track, query in queries}:
            if prompts is not None:
                prompts.record_queries(
                    sector=bucket.sector, weight=bucket.weight,
                    queries=[fallback])
            raw_items = _search_one(
                deepseek_module=deepseek_module,
                query=fallback,
                label=bucket.sector,
                repository=repository,
                use_cache=use_cache,
                window_start=window_start,
                window_end=window_end,
                fund_code=fund_code,
                created_at=created_at,
                budget=budget,
                cost=cost,
                warnings=warnings,
                search_ids=search_ids,
            )
            fresh, _ = _filter_items(raw_items, window_start, seen)
            collected.extend(fresh)
    ordered, undated_count = _order_items(collected)
    return _apply_topic_quota(ordered), undated_count


def _macro_market(selected: list[_SectorBucket],
                  sector_module: Any = None) -> str:
    """決定宏觀政策區塊要看哪個市場：權重最大板塊的第一個持股。

    宏觀政策必須跟持有部位相關才有意義，所以跟著最大板塊的市場走；判斷不出
    來時退回美國（官方站點清單最完整，也最可能是使用者關心的市場）。
    """
    if not selected:
        return "us"
    top = sorted(selected, key=lambda bucket: (-bucket.weight, bucket.sector))[0]
    if not top.tickers:
        return "us"
    market = _first_term(
        _term_list(_module_call(sector_module, "market_of", top.tickers[0])), "us")
    return market or "us"


def _collect_macro_items(
    *,
    deepseek_module: Any,
    sector_module: Any,
    selected: list[_SectorBucket],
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
) -> list[dict]:
    """取一輪宏觀政策新聞（主查詢 1 次、必要時備援 1 次；0 次 chat）。

    宏觀區塊只負責提供「利率、關稅、產業政策」這類背景。主查詢刻意帶「新聞」
    這類時效詞：實測不帶時回來的 8 筆全是 PDF／研究報告（ciis.org.cn、kpmg.com
    之類），一筆日期都沒有，只留有日期報導的規則會讓整塊宏觀變空。若主查詢
    仍然一筆帶日期的都沒有，才補一次備援查詢，且同樣受 ``budget.can_search()``
    保護；兩次都落空就維持 warning，不要讓摘要模型無中生有。
    """
    market = _macro_market(selected, sector_module)
    region = _MACRO_REGION_TERMS.get(market, _GLOBAL_REGION_TERM)
    # 宏觀政策同樣不帶 ``site:``：查詢端的官方站限定在 API 上是空集合陷阱，
    # 官方來源改由分類端判斷（``_is_government_host``）。查詢固定只有主／備
    # 各一句，也讓 cache_key 不隨持股變動；本輪改的是查詢字串本身，舊的宏觀
    # 快取因此自然失效（板塊快取不受影響，不需要動 ``QUERY_VERSION``）。
    query = _truncate_query(f"{region} 最新政策 利率 關稅 產業政策 新聞")
    fallback_query = _truncate_query(f"{region} 經濟政策 最新消息")
    if not query:
        return []
    if prompts is not None:
        prompts.record_queries(
            sector=MACRO_SECTOR_LABEL, weight=1.0, queries=[query])

    collected: list[dict] = []
    seen: set[str] = set()

    def _collect(text: str) -> None:
        """跑一條宏觀查詢，只留「有明確日期」的報導。

        沒日期的 PDF／舊文被當成本期政策背景，比整塊從缺更容易誤導讀者，
        所以寧可留空並由 warning 說明。
        """
        raw_items = _search_one(
            deepseek_module=deepseek_module,
            query=text,
            label=MACRO_SECTOR_LABEL,
            repository=repository,
            use_cache=use_cache,
            window_start=window_start,
            window_end=window_end,
            fund_code=fund_code,
            created_at=created_at,
            budget=budget,
            cost=cost,
            warnings=warnings,
            search_ids=search_ids,
        )
        fresh, _ = _filter_items(raw_items, window_start, seen)
        dated = [item for item in fresh if item.get("date")]
        if len(dated) != len(fresh):
            log.info("[%s] 宏觀區塊略過 %d 筆無日期報導",
                     fund_code, len(fresh) - len(dated))
        collected.extend(dated)

    if budget.can_search():
        _collect(query)
    else:
        log.info("[%s] 已達搜尋次數上限，略過宏觀政策區塊", fund_code)

    # 備援只補一次（``_budget_for`` 的 ``+2`` 就是留給主查詢與這一次），而且要
    # 先確認還有搜尋額度才發；兩次都沒有就讓下面的 warning 說明。
    if not collected and fallback_query and budget.can_search():
        log.info("[%s] 宏觀主查詢沒有帶日期的報導，改用備援查詢", fund_code)
        if prompts is not None:
            prompts.record_queries(
                sector=MACRO_SECTOR_LABEL, weight=1.0, queries=[fallback_query])
        _collect(fallback_query)

    ordered, _ = _order_items(collected)
    items = _trim_preferring(ordered, MAX_MACRO_ITEMS)
    if not items:
        warnings.append("本期沒有取得宏觀政策類報導（搜尋結果為空或不相關）。")
    return items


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
    """組板塊摘要的 user 訊息：每筆新聞都先標類別，讓模型知道分類依據。"""
    lines = [
        f"基金：{fund_code}",
        f"持倉日期：{holdings_date or '未知'}（持倉揭露日，不是新聞日期）",
        f"新聞視窗：{window_start.isoformat()} 至 {window_end.isoformat()}",
        f"板塊：{bucket.sector}（持倉權重 {bucket.weight * 100:.2f}%）",
        "",
        "以下是唯一可使用的資料（類別是本系統依來源網域與標題判定的結果）：",
    ]
    for index, item in enumerate(items, start=1):
        lines.extend([
            f"[{index}]（{_topic_label(item)}）標題：{item.get('title', '')}",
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
    macro_items: list[dict] | None = None,
) -> str:
    """組整體摘要的 user 訊息：宏觀新聞（若有）在前、各板塊摘要在後。

    宏觀區塊放在最前面，是因為它不屬於任何板塊，先給模型看才不會在整合時被
    板塊摘要擠掉；兩段用的都是 ``[n] 標題／網址／網站／日期／摘要`` 同一種
    格式，模型不必重新適應版面。
    """
    macro = list(macro_items or ())
    lines = [
        f"基金：{fund_code}",
        f"持倉日期：{holdings_date or '未知'}（持倉揭露日，不是新聞日期）",
        f"新聞視窗：{window_start.isoformat()} 至 {window_end.isoformat()}",
    ]
    if macro:
        lines.extend(["", "## 宏觀與政策（全市場）"])
        for index, item in enumerate(macro, start=1):
            lines.extend([
                f"[{index}]（{_topic_label(item)}）標題：{item.get('title', '')}",
                f"    網址：{item.get('url', '')}",
                f"    網站：{item.get('site_name') or '未提供'}",
                f"    日期：{item.get('date') or '未提供'}",
                f"    摘要：{_clip(item.get('snippet', '')) or '未提供'}",
            ])
    lines.extend(["", "以下是各板塊的新聞摘要（唯一可使用的資料）："])
    for sector in sectors:
        lines.extend([
            "",
            f"## {sector['sector']}（權重 {sector['weight'] * 100:.2f}%）",
            str(sector.get("summary_markdown") or "").strip() or "（無摘要）",
        ])
    urls: list[str] = []
    for item in macro:
        url = str(item.get("url") or "")
        if url and url not in urls:
            urls.append(url)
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


# ---------------------------------------------------------------------------
# 防幻覺硬檢查（純字串運算，不呼叫 API、不依賴 markdown 套件）
# ---------------------------------------------------------------------------
# 裸網址常黏著標點與中文引號，先把這些字元排除在網址之外，才不會連句子一起刪。
# 括號也排除：已被 ``[...](url)`` 包住的網址會在原字串裡留下 ``(url)``，若不
# 排除括號，第二輪會把「允許清單內的連結」再當成裸網址掃一次。
_BARE_URL_RE = re.compile(
    r'https?://[^\s<>"\'()`\[\]{}，。、；：！？（）【】《》「」…]+')
# 只核對「帶單位」的數字：純整數（要點序號、板塊數、年份）誤報率高到沒有意義。
# 單位由長到短排列，``億美元`` 才不會被拆成 ``億`` 而漏掉幣別。
_NUMBER_UNIT = "兆美元|億美元|萬美元|兆|億|萬|美元|元|倍|點|bps|bp|%|％"
_NUMBER_RE = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(" + _NUMBER_UNIT + r")")
# 列點行：Markdown 的 ``- ``、``* `` 與 ``1. `` 三種寫法都算。
_BULLET_LINE_RE = re.compile(r"^(?:[-*]|\d{1,2}[.)])\s+")
# 未對上的數字最多留幾個：夠人工核對就好，不必把整篇的數字都倒出來。
MAX_UNSUPPORTED_NUMBERS = 20
# 小於這個值的整數視為雜訊（要點編號、「3%」這種容易誤命中的短數字）。
_SMALL_INTEGER = 10
# 4 位數且落在這個區間的整數視為年份。
_YEAR_MIN, _YEAR_MAX = 1900, 2100


def _normalise_url(url: str) -> str:
    """把網址正規化成可互相比對的形式（只用於比對，不改動輸出給讀者的網址）。

    正規化四件事：去掉 ``#fragment``、去掉 ``www.``、去掉結尾的 ``/``、
    ``http`` 一律視為 ``https``。主機名轉小寫（網域不分大小寫），路徑與查詢
    字串保持原樣——這兩段的大小寫是有意義的，改了會指向不同頁面。
    """
    text = str(url or "").strip()
    if not text:
        return ""
    text = text.split("#", 1)[0].strip().rstrip(_TRAILING_URL_PUNCT).strip()
    try:
        parts = urlsplit(text)
    except ValueError:  # 含未編碼空白或不合法的 IPv6 寫法
        return text.rstrip("/")
    netloc = parts.netloc.strip().lower()
    if netloc.startswith("www."):
        netloc = netloc[4:]
    if not netloc:
        return text.rstrip("/")
    query = f"?{parts.query}" if parts.query else ""
    return f"https://{netloc}{parts.path.rstrip('/')}{query}"


def _strip_unknown_links(markdown: str,
                         allowed_urls: set[str]) -> tuple[str, int]:
    """剝掉正文裡不在白名單的連結；回傳 ``(新 markdown, 移除筆數)``。

    順序刻意是「先 Markdown 連結、再裸網址」，不能顛倒：Markdown 連結的網址
    寫在 ``]( )`` 裡面，若先掃裸網址，合法連結會被砍成 ``[文字]()``、非法連結
    會被砍成 ``[文字]( )`` 這種半截語法，事後再也分不出「本來就是裸網址」與
    「被拆壞的連結」。反過來先處理 Markdown 連結，剩下的裸網址就一定是真的
    裸網址，兩種情況都能清乾淨。

    白名單內的裸網址原樣保留（與 Markdown 連結一致），只有不在白名單的才刪；
    否則合法的出處會被一起吃掉，``validation.ok`` 也會變成永遠不成立的假警報。
    """
    text = str(markdown or "")
    if not text:
        return "", 0
    allowed = {
        normalised
        for normalised in (_normalise_url(url) for url in (allowed_urls or ()))
        if normalised
    }
    removed = 0

    def _keep_link_or_unwrap(match: re.Match) -> str:
        """Markdown 連結：白名單內整段保留，否則只留文字。"""
        nonlocal removed
        if _normalise_url(match.group(2)) in allowed:
            return match.group(0)
        removed += 1
        return match.group(1)

    text = _MARKDOWN_LINK_RE.sub(_keep_link_or_unwrap, text)

    def _keep_bare_or_drop(match: re.Match) -> str:
        """裸網址：白名單內保留，否則整段刪掉（沒有文字可留）。"""
        nonlocal removed
        if _normalise_url(match.group(0)) in allowed:
            return match.group(0)
        removed += 1
        return ""

    text = _BARE_URL_RE.sub(_keep_bare_or_drop, text)
    return text, removed


def _is_noise_number(digits: str) -> bool:
    """判斷一個數字是否屬於「不必核對」的雜訊。

    有小數的一律要核對；整數小於 ``_SMALL_INTEGER`` 的視為雜訊（要點編號、
    「3%」這類短數字太容易誤命中）；4 位數且落在 1900–2100 的整數視為年份。
    代價是 ``2,026 億`` 這種寫法會被一起略過，換取「每年都被誤報」的噪音歸零。
    """
    value = digits.replace(",", "")
    if not value.isdigit():
        return False  # 含小數點
    number = int(value)
    if number < _SMALL_INTEGER:
        return True
    return len(value) == 4 and _YEAR_MIN <= number <= _YEAR_MAX


def _number_key(digits: str, unit: str) -> str:
    """把（數字, 單位）組成比對用的鍵：去千分位、去掉「元／美元」這種幣別尾巴。

    ``4.5 億美元`` 與 ``4.5億`` 是同一個規模，比對時只留規模單位，才不會因為
    語料少寫一個「美元」就被判成幻覺。
    """
    number = digits.replace(",", "").strip()
    suffix = unit.replace("％", "%").strip().lower()
    if suffix.endswith("美元") and suffix != "美元":
        suffix = suffix[:-2]
    elif suffix.endswith("元") and suffix != "元":
        suffix = suffix[:-1]
    return f"{number}{suffix}"


# 量級單位 → 10 的次方數（``億`` 是 10**8，``billion`` 是 10**9）。
# 中文與英文並列，是因為來源常是英文報導而摘要是中文：``91 billion`` 必須能被
# 「910 億」支撐，否則每一則美元金額都會變成假警報。
_MAGNITUDE_SCALES = {
    "兆": 12,
    "億": 8,
    "萬": 4,
    "trillion": 12,
    "trillions": 12,
    "billion": 9,
    "billions": 9,
    "million": 6,
    "millions": 6,
    "thousand": 3,
    "thousands": 3,
}
# 比對用：長的字面量擺前面，``億美元`` 才不會先被 ``億`` 吃掉、``trillions``
# 才不會只吃到 ``trillion``。
_MAGNITUDE_UNIT = (
    "trillions|trillion|billions|billion|millions|million|thousands|thousand"
    "|兆美元|億美元|萬美元|兆|億|萬"
)
_MAGNITUDE_NUMBER_RE = re.compile(
    r"(\d[\d,]*(?:\.\d+)?)\s*(" + _MAGNITUDE_UNIT + r")")


def _magnitude_scale(unit: str) -> int | None:
    """取單位裡的量級次方數（``億``→8、``billion``→9）；沒有量級時回 ``None``。

    ``億美元``／``億`` 是同一個量級，先剝掉幣別尾巴再查表。百分比（``%``／``％``）
    與 ``元``、``倍``、``點``、``bps`` 這類非量級單位一律回 ``None``：換算成純數字
    會讓 ``55%`` 跟同值的量級數字互撞，也失去「百分比只比百分比」的現行語意。
    """
    suffix = str(unit or "").replace("％", "%").strip().lower()
    if suffix.endswith("美元") and suffix != "美元":
        suffix = suffix[:-2]
    elif suffix.endswith("元") and suffix != "元":
        suffix = suffix[:-1]
    return _MAGNITUDE_SCALES.get(suffix)


def _scaled_number_key(digits: str, unit: str) -> str:
    """把（數字, 量級單位）換算成同一基準的精確值字串；不適用時回空字串。

    ``91 billion``、``910 億``、``9.1 兆`` 都換算成 ``91000000000``，英文語料與
    中文摘要因此可以直接比對。換算全程用字串與整數運算，不經過 ``float``：
    ``62.5 million`` 必須精確等於 ``6250 萬``，不能被 0.1 的浮點誤差搞成兩種值。

    量級是鍵的一部分——沒有量級單位時回空字串，由 :func:`_number_key` 的原有
    比對負責，``4.5億`` 不會退化成 ``4.5`` 去跟 ``4.5萬`` 相撞。
    """
    scale = _magnitude_scale(unit)
    if scale is None:
        return ""
    raw = str(digits or "").replace(",", "").strip()
    whole, _, frac = raw.partition(".")
    if not whole.isdigit() or (frac and not frac.isdigit()):
        return ""
    # 先當成整數 ``int(whole + frac)``，小數點實際上落在 ``len(frac)`` 位之前。
    unscaled = int(whole + frac) if frac else int(whole)
    shift = scale - len(frac)
    if shift >= 0:
        return str(unscaled * 10 ** shift)
    divisor = 10 ** -shift
    whole_part, remainder = divmod(unscaled, divisor)
    if remainder == 0:
        return str(whole_part)
    decimals = str(remainder).rjust(-shift, "0").rstrip("0")
    return f"{whole_part}.{decimals}"


_MATH_ESCAPE_RE = re.compile(r"\\([()%\[\]$,;])")


def _unescape_math(text: str) -> str:
    """去掉 LaTeX 式跳脫：``\\(55\\%\\)`` → ``(55%)``。

    來源新聞常用 ``\\(55\\%\\)`` 這種寫法排版百分比；不正規化的話，摘要寫
    ``55%`` 會被誤判成「來源沒有的數字」，真幻覺反而被假警報淹沒。
    """
    return _MATH_ESCAPE_RE.sub(r"\1", str(text or ""))


def _corpus_key(text: str) -> str:
    """語料正規化：去 LaTeX 跳脫、全形％轉半形、去千分位逗號、去空白、轉小寫。

    去掉空白是為了讓語料裡的 ``4.5 億`` 與摘要裡的 ``4.5億`` 對得上；來源
    新聞的數字常被排版切成兩段。
    """
    normalized = _unescape_math(text).replace("％", "%")
    normalized = normalized.replace(",", "").replace("，", "")
    return re.sub(r"\s+", "", normalized).lower()


def _strip_urls(text: str) -> str:
    """拿掉網址、只留 Markdown 連結的錨文字，供數字核對使用。

    新聞網址常是百分比編碼的中文路徑（``%E6%BB%AC``、``%80%E6``…）。數字抽取
    會把 ``%E6`` 尾巴讀成「6%」、``%80%E6`` 讀成「80%」，於是摘要裡根本沒寫過
    的數字被當成「來源沒有的數字」，防幻覺檢查整片失準。網址是出處位置、不是
    敘述內容，不該參與數字核對；錨文字是模型真的寫出來的句子，必須保留。

    順序與 :func:`_strip_unknown_links` 一致：先拆 Markdown 連結（只留錨文字），
    再掃剩下的裸網址。錨文字本身就是網址時，第二輪也會把它清掉。
    """
    stripped = _MARKDOWN_LINK_RE.sub(r"\1", str(text or ""))
    return _BARE_URL_RE.sub(" ", stripped)


def _anchor_numbers(markdown: str) -> set[tuple[str, str]]:
    """抽出 Markdown 連結錨文字裡的「（數字, 單位）」組合。

    錨文字是摘要自己寫的主張，不是網址碎片。它比照一般摘要文字核對，但不
    套用「小整數視為雜訊」的豁免：否則 ``[滬指漲 3%](url)`` 只要把幻覺寫進
    連結文字就能繞過檢查。網址本身完全不參與（見 :func:`_strip_urls`）。
    """
    numbers: set[tuple[str, str]] = set()
    for link in _MARKDOWN_LINK_RE.finditer(str(markdown or "")):
        for match in _NUMBER_RE.finditer(_unescape_math(link.group(1))):
            numbers.add((match.group(1), match.group(2)))
    return numbers


def _unsupported_numbers(markdown: str, items: list[dict],
                         context_numbers: set[str] | None = None) -> list[str]:
    """找出「摘要出現、但所有來源資料都沒有」的數字；回傳去重排序清單。

    語料 = 每筆 item 的 ``title`` ＋ ``snippet`` ＋ ``published_at``／``date``
    串接後正規化；摘要先整段移除 ISO 日期（``2026-01-31``），免得年份與月日
    被當成待核對的數字。空清單代表摘要裡的數字全部有據。

    兩側都會先經過 :func:`_strip_urls`：網址（Markdown 連結的目標與裸網址）
    不參與數字核對，連結的錨文字則照常核對。百分比編碼的新聞網址（``%E6%80``）
    因此不會再被讀成「80%」這種來源外數字；摘要自己寫的「成長 42%」不在網址裡，
    一樣會被列出來。

    比對時語料側與摘要側都會做量級換算（:func:`_scaled_number_key`）：來源的
    ``$91 billion`` 足以支撐摘要的「910 億」。百分比與沒有量級單位的數字不參與
    換算，仍走原本的字面比對。

    ``context_numbers`` 是「提示詞裡本來就有的數字」（板塊權重、基金代碼、
    新聞視窗起訖日、持股代碼）。這些是我們自己注入的背景，不是模型捏造的，
    必須視為有據——否則「Healthcare 板塊權重 39.61%」會被誤報成幻覺數字，
    真正的幻覺反而淹沒在假警報裡。
    """
    corpus_parts: list[str] = []
    for item in items or ():
        if not isinstance(item, dict):
            continue
        for key in ("title", "snippet", "published_at", "date"):
            value = item.get(key)
            if value:
                corpus_parts.append(str(value))
    corpus_parts.extend(str(number) for number in (context_numbers or ()))
    corpus = _corpus_key(_strip_urls(" ".join(corpus_parts)))
    # 語料側的量級數字換算成標準值：英文 ``91 billion`` 與中文 ``910 億`` 都變成
    # ``91000000000``。摘要側用同一個函式換算，兩邊才算「對稱」。
    corpus_scaled = {
        key
        for key in (
            _scaled_number_key(match.group(1), match.group(2))
            for match in _MAGNITUDE_NUMBER_RE.finditer(corpus)
        )
        if key
    }

    body = _DATE_RE.sub(" ", _unescape_math(_strip_urls(markdown)))
    found: set[str] = set()
    for match in _NUMBER_RE.finditer(body):
        digits, unit = match.group(1), match.group(2)
        if _is_noise_number(digits):
            continue
        key = _number_key(digits, unit)
        if key and key in corpus:
            continue
        # 原樣比對不到時，再比一次量級換算後的值：來源寫 ``$91 billion``、
        # 摘要寫「910 億」是正確的翻譯，不該被列成「來源沒有的數字」。
        # 真幻覺（例如來源只有 91–92 billion、摘要寫 999 億）換算後仍然對不上。
        scaled = _scaled_number_key(digits, unit)
        if scaled and scaled in corpus_scaled:
            continue
        if key:
            found.add(key)

    # 錨文字是摘要自己的主張：連「3%」這種小數字也要核對，不套用雜訊豁免
    # （網址已被 _strip_urls 移除，這裡只看得到人寫的字）。
    for digits, unit in _anchor_numbers(markdown):
        key = _number_key(digits, unit)
        if key and key in corpus:
            continue
        scaled = _scaled_number_key(digits, unit)
        if scaled and scaled in corpus_scaled:
            continue
        if key:
            found.add(key)
    return sorted(found)[:MAX_UNSUPPORTED_NUMBERS]


def _unlinked_bullets(markdown: str) -> int:
    """數「看起來是列點、但整行沒有任何 Markdown 連結」的行數。

    摘要的主體是要點，每一點都該有出處；整行找不到 ``](http`` 就代表模型寫了
    主張卻沒標來源。這個計數只用來提醒讀者，不會刪掉任何文字。
    """
    count = 0
    for line in str(markdown or "").splitlines():
        body = line.strip()
        if not body or not _BULLET_LINE_RE.match(body):
            continue
        if "](http" not in body:
            count += 1
    return count


def _validate_summary(markdown: str, items: list[dict],
                      allowed_urls: set[str],
                      context_numbers: set[str] | None = None
                      ) -> tuple[str, dict]:
    """清洗摘要並回報防幻覺檢查結果；回傳 ``(乾淨 markdown, 四項計數)``。

    順序固定：先剝掉白名單以外的連結，再對「剝除後」的文字算未對上的數字與
    無出處要點。被剝掉的假連結本身不該再算成「沒有來源」，否則同一個問題會
    在報告裡被算兩次。

    ``ok`` 只看未知連結與未支撐數字：要點沒帶來源連結是格式缺漏（讀者少一個
    可點的出處），不是模型捏造內容；真正的幻覺由「未知連結」與「來源沒有的
    數字」兩道檢查攔下。``unlinked_bullets`` 仍照常計算並回傳，報告與 GUI 會
    用它產生提醒，但不影響 ``ok``。

    ``context_numbers`` 見 :func:`_unsupported_numbers`：提示詞內建的數字
    （板塊權重、基金代碼、視窗日期、持股代碼）不算「來源沒有的數字」。
    """
    cleaned, removed = _strip_unknown_links(markdown, allowed_urls)
    unsupported = _unsupported_numbers(cleaned, items, context_numbers)
    return cleaned, {
        "unknown_links_removed": removed,
        "unsupported_numbers": unsupported,
        "unlinked_bullets": _unlinked_bullets(cleaned),
        "ok": removed == 0 and not unsupported,
    }


def _context_numbers(
    *,
    fund_code: str,
    holdings_date: str | None,
    buckets: list[_SectorBucket],
    window_start: date,
    window_end: date,
) -> set[str]:
    """收集「提示詞裡本來就有」的數字，供數字核對排除。

    包含板塊權重的三種常見寫法（``39.61%``／``39.6%``／``0.3961``）、基金
    代碼、新聞視窗起訖日、持倉日期與持股代碼：這些都會出現在送給模型的
    prompt 裡，模型引用它們不該被當成幻覺。
    """
    numbers: set[str] = set()

    def _add(value: Any) -> None:
        text = str(value or "").strip()
        if text:
            numbers.add(text)

    _add(fund_code)
    _add(window_start.isoformat())
    _add(window_end.isoformat())
    _add(holdings_date)
    for bucket in buckets or ():
        try:
            weight = float(bucket.weight)
        except (TypeError, ValueError):
            continue
        percent = weight * 100.0
        _add(f"{percent:.2f}%")
        _add(f"{percent:.1f}%")
        _add(f"{percent:.0f}%")
        _add(f"{weight:.4f}")
        _add(f"{weight:.2f}")
        for ticker in bucket.tickers:
            _add(ticker)
    return numbers


def _append_validation_warnings(
    warnings: list[str],
    *,
    removed_links: int,
    unsupported: list[str],
    unlinked: int,
) -> None:
    """把防幻覺檢查結果轉成產品語氣的使用者提示（同一句只加一次）。

    這些是「提醒讀者留意」而不是錯誤：報告照常產出，只是標明哪些地方需要
    人工核對。
    """
    messages = (
        (removed_links > 0,
         f"已移除 {removed_links} 個不在來源清單中的連結，避免讀者連到不相關頁面。"),
        (bool(unsupported),
         f"摘要中有 {len(unsupported)} 個數字未出現在取得的報導中，已標記供人工核對。"),
        (unlinked > 0,
         f"摘要中有 {unlinked} 個要點沒有標註來源連結。"),
    )
    for enabled, message in messages:
        if enabled and message not in warnings:
            warnings.append(message)


def _topic_label(item: dict) -> str:
    """取一筆新聞的中文類別標籤；缺 ``topic`` 時退回「公司」（保守預設）。"""
    topic = str(item.get("topic") or "")
    return TOPIC_LABELS.get(topic, TOPIC_LABELS[TOPIC_COMPANY])


def _no_items_markdown(sector: str, window_start: date, window_end: date) -> str:
    return (
        f"板塊「{sector}」在 {window_start.isoformat()} 至 "
        f"{window_end.isoformat()} 的新聞視窗內查無可用報導。"
    )


def _sector_no_items_markdown(bucket: _SectorBucket, window_start: date,
                              window_end: date) -> str:
    """板塊沒有任何可用報導時的佔位文案；降級 bucket 要說清楚原因。"""
    if getattr(bucket, "degraded", False):
        return (
            "持倉無法解析產業分類，本期僅以持股名稱收集新聞（未取得可用報導）；"
            f"{window_start.isoformat()} 至 {window_end.isoformat()} 的內容"
            "僅提供宏觀政策與本說明。"
        )
    return _no_items_markdown(bucket.sector, window_start, window_end)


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
    window_days: int = 14,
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
        新聞視窗長度（日），預設 14。政策／監管類報導實測多半落在 1–3 週內，
        7 天視窗常常把唯一抓到的那幾筆也濾掉（報告只剩「查無報導」）。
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
    # 產業解析不出來時不再整份報告作廢：用持倉本身造一個合成 bucket（未分類），
    # 改以持股名稱收集公司／政策消息，宏觀政策照跑，GUI 仍拿得到檔案。
    degraded = not buckets
    if degraded:
        buckets = [_fallback_bucket(holdings_view)]
        report["sector_resolution_degraded"] = True
        warnings.append(
            "持倉沒有可解析的產業分類，本期改以持股名稱收集公司與政策相關報導，"
            "板塊區塊僅供參考。")

    report["coverage_ratio"] = coverage
    report["warnings"].extend(_warnings_for(
        coverage=coverage,
        unresolved=getattr(resolution, "unresolved", ()),
        total_sectors=len(buckets),
        limit=limit,
        degraded=degraded,
    ))

    if limit <= 0:
        report["status"] = STATUS_NO_SECTORS
        report["warnings"].append("max_sectors 為 0，未處理任何板塊。")
        return report

    buckets.sort(key=lambda bucket: (-bucket.weight, bucket.sector))
    selected = buckets[:limit]
    # 每個板塊最多 3 次搜尋（政策／技術／公司）＋ 1 次放寬關鍵詞的補跑，
    # 再加 1 次宏觀政策；chat 每個板塊 1 次＋整體 1 次，另留 1 次重試餘裕。
    budget = _budget_for(limit)
    context_numbers = _context_numbers(
        fund_code=code,
        holdings_date=holdings_date,
        buckets=selected,
        window_start=window_start,
        window_end=window_end,
    )
    search_ids: list[str] = []
    # 跨板塊去重用的集合：板塊依權重由高到低處理，所以重複新聞會留在
    # 權重最高的那個板塊。除了同一網址，同一標題（剝掉站名尾段後）也視為
    # 同一則轉載，只留第一次出現。
    sector_seen_urls: set[str] = set()
    sector_seen_titles: set[tuple[str, str]] = set()
    all_citations: list[dict] = []
    sectors_with_items = 0
    empty_summaries: list[str] = []
    undated_total = 0
    # 防幻覺檢查的累計值：所有板塊摘要與整體摘要一起算，最後寫回 validation。
    total_removed_links = 0
    total_unlinked_bullets = 0
    unsupported_numbers: set[str] = set()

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
                sector_module=sector_module,
            )
            if undated_count:
                undated_total += undated_count
            items, url_duplicates, title_duplicates, duplicates_undated = (
                _dedupe_items(items, sector_seen_urls, sector_seen_titles))
            if url_duplicates:
                log.info("[%s] 跨板塊重複新聞已移除 %d 筆", code, url_duplicates)
            if title_duplicates:
                log.info("[%s] 近似重複新聞已移除 %d 筆", code, title_duplicates)
            if url_duplicates or title_duplicates:
                # 重複項不該計入「N 筆新聞未標示日期」，否則同一則無日期報導
                # 會依板塊數被重複計算。
                undated_total -= min(undated_total, duplicates_undated)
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
                # 先洗掉不在白名單的連結、標記未對上的數字，再抽引用：引用必須
                # 從清洗後的文字長出來，否則被剝掉的假連結會變成「已驗證來源」。
                summary_markdown, validation = _validate_summary(
                    summary_markdown, items, allowed_urls,
                    context_numbers=context_numbers)
                total_removed_links += validation["unknown_links_removed"]
                total_unlinked_bullets += validation["unlinked_bullets"]
                unsupported_numbers.update(validation["unsupported_numbers"])
                citations = _merge_citations(
                    _normalise_citations(
                        getattr(result, "citations", ()), allowed_urls),
                    _citations_from_markdown(summary_markdown, allowed_urls),
                )
                if not summary_markdown:
                    # 重試後仍為空：留下佔位文案並明確警告，不讓讀者以為有摘要。
                    empty_summaries.append(bucket.sector)
                    summary_markdown = _sector_no_items_markdown(
                        bucket, window_start, window_end)
                    warnings.append(
                        f"板塊「{bucket.sector}」的 AI 摘要為空（已自動加倍 max_tokens "
                        "重試一次），報告只保留新聞列表。")
            else:
                summary_markdown = _sector_no_items_markdown(
                    bucket, window_start, window_end)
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

        # 宏觀政策：一輪搜尋、不呼叫 chat，補上「利率／關稅／產業政策」這種
        # 不屬於單一板塊但會影響所有持股的背景。
        macro_items = _collect_macro_items(
            deepseek_module=deepseek_module,
            sector_module=sector_module,
            selected=selected,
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
        report["macro"] = {
            "items": macro_items,
            "summary_markdown": "",
            "citations": [],
        }
        report["topics"] = _topics_summary(report["sectors"])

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
                        macro_items=report["macro"].get("items") or (),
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
            # 整體摘要的來源＝所有板塊 items ∪ 宏觀 items。宏觀新聞不屬於任何
            # 板塊，漏掉它的網址會把正確的宏觀引用誤判成幻覺連結而剝掉。
            overall_allowed = {
                item["url"]
                for sector in report["sectors"]
                for item in sector.get("items", ())
            } | {
                item["url"] for item in report["macro"].get("items", ())
            }
            overall_items = [
                item
                for sector in report["sectors"]
                for item in sector.get("items", ())
            ] + list(report["macro"].get("items", ()))
            report["summary_markdown"], validation = _validate_summary(
                report["summary_markdown"], overall_items, overall_allowed,
                context_numbers=context_numbers)
            total_removed_links += validation["unknown_links_removed"]
            total_unlinked_bullets += validation["unlinked_bullets"]
            unsupported_numbers.update(validation["unsupported_numbers"])
            overall_citations = _merge_citations(
                _normalise_citations(
                    getattr(overall, "citations", ()), overall_allowed),
                _citations_from_markdown(
                    report["summary_markdown"], overall_allowed),
            )
            for citation in overall_citations:
                if not any(existing["url"] == citation["url"] for existing in all_citations):
                    all_citations.append(citation)
        if not report["summary_markdown"]:
            report["summary_markdown"] = (
                f"{window_start.isoformat()} 至 {window_end.isoformat()} 的新聞視窗內，"
                "沒有可彙整的板塊報導。"
            )
        # 防幻覺檢查結果寫進報告，並轉成使用者看得到的提示；寫在 try 內、
        # _ApiFailure 之前，讓「有產出但檢查不通過」的報告仍帶著完整計數。
        report["validation"] = {
            "unknown_links_removed": total_removed_links,
            "unsupported_numbers": sorted(unsupported_numbers)[
                :MAX_UNSUPPORTED_NUMBERS],
            "unlinked_bullets": total_unlinked_bullets,
            # 未帶來源連結是格式缺漏，不是幻覺：只提醒讀者，不讓整份報告的
            # ok 變 false。幻覺由未知連結與來源沒有的數字兩項攔下。
            "ok": total_removed_links == 0 and not unsupported_numbers,
        }
        _append_validation_warnings(
            warnings,
            removed_links=total_removed_links,
            unsupported=sorted(unsupported_numbers)[:MAX_UNSUPPORTED_NUMBERS],
            unlinked=total_unlinked_bullets,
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
