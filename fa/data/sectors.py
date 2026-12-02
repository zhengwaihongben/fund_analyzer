# -*- coding: utf-8 -*-
"""持倉產業（sector）解析。

給定一組持倉列（``HoldingRow`` 或任何具備 ``ticker`` / ``weight`` 的物件），
逐一解析其產業分類，回傳 :class:`SectorResolution`：已解析與未解析的權重
各自保留，**永不重新歸一化**。

解析順序（先成功者勝）：

1. 研究資料庫快取（``asset_sectors``；同一資產 + provider 只查一次）；
2. 美股代碼 → ``yfinance`` 子進程（``yf_helper.py`` 的 ``sector`` 動作）；
3. 中股／港股代碼 → ``akshare`` 的個股檔案／行業端點；
4. 仍未解析 → ``sector=None``、``sector_source="unresolved"``。

任何外部失敗都不會往外拋：先退到下一層，最後標記為未解析。已嘗試過的結果
（包含未解析）會寫回資料庫，避免每次執行都重問同一個標的。

權重帳（專案不變量）：未解析的權重留在總權重裡，呼叫端看
:attr:`SectorResolution.coverage_ratio` 並列出
:attr:`SectorResolution.unresolved`，不得把已解析部分放大到 100%。
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Iterable

from fa.utils.logging_setup import get_logger

log = get_logger(__name__)

PROVIDER_YFINANCE = "yfinance"
PROVIDER_AKSHARE = "akshare"

SOURCE_YFINANCE = "yfinance"
SOURCE_AKSHARE = "akshare"
SOURCE_CACHE = "cache"
SOURCE_UNRESOLVED = "unresolved"

CONFIDENCE_YFINANCE = 0.9
CONFIDENCE_AKSHARE = 0.7
CONFIDENCE_UNRESOLVED = 0.0

MAPPING_VERSION = "v1"

MARKET_CN = "cn"
MARKET_HK = "hk"
MARKET_US = "us"
MARKET_UNKNOWN = "unknown"

_A_SHARE_SUFFIXES = (".SS", ".SZ", ".BJ")
_CN_CODE_PREFIXES = ("6", "0", "3")

#: 常見產業 → 1–3 個繁中新聞搜尋詞。鍵同時接受 yfinance 的英文名稱與繁中名稱。
_QUERY_TERMS: dict[str, tuple[str, ...]] = {
    "半導體": ("半導體 產業", "晶片 供應鏈"),
    "半導體業": ("半導體 產業", "晶片 供應鏈"),
    "Semiconductors": ("半導體 產業", "晶片 供應鏈"),
    "資訊科技": ("科技 產業", "軟體 服務"),
    "Technology": ("科技 產業", "軟體 服務"),
    "軟體": ("軟體 服務", "雲端 運算"),
    "Software": ("軟體 服務", "雲端 運算"),
    "通訊服務": ("通訊 服務", "媒體 電信"),
    "Communication Services": ("通訊 服務", "媒體 電信"),
    "醫療保健": ("醫療保健 產業", "生技 製藥"),
    "Healthcare": ("醫療保健 產業", "生技 製藥"),
    "金融": ("金融 產業", "銀行 保險"),
    "金融服務": ("金融 產業", "銀行 保險"),
    "Financial Services": ("金融 產業", "銀行 保險"),
    "能源": ("能源 產業", "石油 天然氣"),
    "Energy": ("能源 產業", "石油 天然氣"),
    "工業": ("工業 產業", "製造 機械"),
    "Industrials": ("工業 產業", "製造 機械"),
    "必需消費": ("必需消費 產業", "食品 零售"),
    "Consumer Defensive": ("必需消費 產業", "食品 零售"),
    "非必需消費": ("非必需消費 產業", "零售 消費"),
    "Consumer Cyclical": ("非必需消費 產業", "零售 消費"),
    "公用事業": ("公用事業 產業", "電力 燃氣"),
    "Utilities": ("公用事業 產業", "電力 燃氣"),
    "房地產": ("房地產 產業", "不動產 開發"),
    "Real Estate": ("房地產 產業", "不動產 開發"),
    "原材料": ("原材料 產業", "金屬 化工"),
    "原物料": ("原材料 產業", "金屬 化工"),
    "Basic Materials": ("原材料 產業", "金屬 化工"),
    "電動車": ("電動車 產業", "電池 供應鏈"),
    "人工智慧": ("人工智慧 產業", "AI 伺服器"),
}

#: akshare 回傳欄位／鍵名中代表產業的字樣。
_SECTOR_MARKERS = ("行業", "行业", "產業", "产业", "industry", "sector")


@dataclass(frozen=True)
class SectorMapping:
    """單一資產的產業解析結果。"""

    asset_id: str
    ticker: str
    sector: str | None
    industry: str | None
    sector_source: str
    sector_confidence: float | None

    @property
    def is_resolved(self) -> bool:
        """True 表示拿到明確產業，且不是「已嘗試但失敗」的佔位列。"""
        return self.sector is not None and self.sector_source != SOURCE_UNRESOLVED


@dataclass(frozen=True)
class SectorResolution:
    """一次解析的完整結果，含未解析權重（不重新歸一化）。"""

    mappings: dict[str, SectorMapping]
    resolved_weight: float
    unresolved_weight: float
    total_weight: float
    unresolved: tuple[str, ...]

    @property
    def coverage_ratio(self) -> float:
        """已解析權重占總權重的比例；總權重為 0 時回傳 0.0。"""
        if self.total_weight > 0:
            return self.resolved_weight / self.total_weight
        return 0.0


# ---------------------------------------------------------------------------
# 代碼 / 市場
# ---------------------------------------------------------------------------
def _clean_text(value: Any) -> str | None:
    """把任意值整理成非空字串；空值、``nan``、``--`` 一律視為 None。"""
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.lower() in {"nan", "none", "null", "n/a", "--", "-"}:
        return None
    return text


def market_of(ticker: str) -> str:
    """由代碼判斷市場：``cn`` / ``hk`` / ``us`` / ``unknown``。"""
    raw = str(ticker or "").strip().upper()
    if not raw:
        return MARKET_UNKNOWN

    if raw.endswith(_A_SHARE_SUFFIXES):
        return MARKET_CN
    if raw.endswith(".HK"):
        return MARKET_HK
    if raw.isdigit():
        if len(raw) == 6 and raw.startswith(_CN_CODE_PREFIXES):
            return MARKET_CN
        if len(raw) == 5:
            return MARKET_HK
        if len(raw) == 4:
            # 專案既有慣例（fa.utils.tickers.to_yf_ticker）：1–5 位純數字視為港股。
            return MARKET_HK
        return MARKET_UNKNOWN
    return MARKET_US


def query_terms(mapping: SectorMapping) -> list[str]:
    """該產業的 1–3 個繁中搜尋詞；未知產業回傳 ``[sector]`` 或 ``[]``。"""
    sector = _clean_text(mapping.sector)
    if sector is None:
        return []
    terms = _QUERY_TERMS.get(sector)
    if terms is None:
        terms = _QUERY_TERMS.get(sector.lower())
    if terms is not None:
        return list(terms)[:3]
    return [sector]


# ---------------------------------------------------------------------------
# 外部供應商
# ---------------------------------------------------------------------------
def _fetch_yfinance_sector(ticker: str) -> tuple[str, str | None] | None:
    """透過子進程隔離的 ``yf_helper.py`` 取得 (sector, industry)。"""
    from fa.data.market import _yf_run

    result = _yf_run({"action": "sector", "ticker": ticker}, timeout=60)
    if not isinstance(result, dict) or result.get("error"):
        return None
    sector = _clean_text(result.get("sector"))
    if sector is None:
        return None
    return sector, _clean_text(result.get("industry"))


def _akshare_symbol(ticker: str, market: str) -> str:
    raw = str(ticker or "").strip().upper()
    if market == MARKET_HK:
        code = raw[:-3] if raw.endswith(".HK") else raw
        return code.zfill(5) if code.isdigit() else code
    code = raw
    for suffix in _A_SHARE_SUFFIXES:
        if code.endswith(suffix):
            code = code[: -len(suffix)]
            break
    return code


def _iter_frame_rows(frame: Any) -> Iterable[dict[str, Any]]:
    """把 DataFrame／dict／list[dict] 統一成逐列 dict。"""
    if frame is None:
        return
    if isinstance(frame, dict):
        yield dict(frame)
        return
    columns = getattr(frame, "columns", None)
    if columns is not None:
        names = [str(column) for column in columns]
        try:
            values = frame.astype(object).itertuples(index=False, name=None)
        except Exception:  # 非 pandas 的類表格物件
            return
        for row in values:
            yield dict(zip(names, row))
        return
    try:
        for item in frame:
            if isinstance(item, dict):
                yield item
    except TypeError:
        return


def _row_looks_like_sector_key(key: str) -> bool:
    low = str(key).strip().lower()
    return any(marker in low for marker in _SECTOR_MARKERS)


def _extract_sector_from_frame(frame: Any) -> tuple[str, str | None] | None:
    """從 akshare 回傳的表格中找出行業欄位。

    同時支援 ``{"item": ..., "value": ...}`` 長表（``stock_individual_info_em``）
    與直接以行業命名的欄位（港股公司檔案）。
    """
    for row in _iter_frame_rows(frame):
        item = _clean_text(row.get("item") if "item" in row else row.get("項目"))
        value = _clean_text(row.get("value") if "value" in row else row.get("值"))
        if item is not None and value is not None and _row_looks_like_sector_key(item):
            return value, value
        for key, cell in row.items():
            if not _row_looks_like_sector_key(key):
                continue
            text = _clean_text(cell)
            if text is not None:
                return text, text
    return None


def _fetch_akshare_sector(ticker: str, market: str) -> tuple[str, str | None] | None:
    """以 akshare 取得中股／港股的行業；任何例外都視為失敗。"""
    if market not in (MARKET_CN, MARKET_HK):
        return None
    import akshare as ak

    symbol = _akshare_symbol(ticker, market)
    if market == MARKET_CN:
        candidates: list[tuple[str, Any]] = []
        individual = getattr(ak, "stock_individual_info_em", None)
        if individual is not None:
            candidates.append(("stock_individual_info_em", individual))
    else:
        candidates = []
        for name in ("stock_hk_company_profile_em", "stock_hk_security_profile_em"):
            function = getattr(ak, name, None)
            if function is not None:
                candidates.append((name, function))

    for name, function in candidates:
        try:
            frame = function(symbol=symbol)
        except Exception as exc:  # 供應商失敗 → 換下一個端點
            log.warning("akshare %s 取得 %s 行業失敗: %s", name, ticker, exc)
            continue
        found = _extract_sector_from_frame(frame)
        if found is not None:
            return found
    return None


# ---------------------------------------------------------------------------
# 快取 / 持久化
# ---------------------------------------------------------------------------
def _load_cache(repository: Any, asset_ids: list[str], provider: str) -> dict[str, dict]:
    try:
        cached = repository.load_asset_sectors(asset_ids, provider)
    except Exception as exc:  # 讀快取失敗不影響本次解析
        log.warning("讀取產業快取失敗（%s）: %s", provider, exc)
        return {}
    return dict(cached) if isinstance(cached, dict) else {}


def _persist(repository: Any, mapping: SectorMapping, provider: str) -> None:
    try:
        repository.save_asset_sector(
            mapping.asset_id,
            provider,
            sector=mapping.sector,
            industry=mapping.industry,
            sector_source=mapping.sector_source,
            sector_confidence=mapping.sector_confidence,
            mapping_version=MAPPING_VERSION,
        )
    except Exception as exc:  # 寫入失敗只記錄，絕不往外拋
        log.warning("寫入產業分類失敗 %s（%s）: %s", mapping.asset_id, provider, exc)


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def _coerce_holdings(holdings: Any) -> list[Any]:
    """接受 iterable、``HoldingsView``（``.holdings`` / ``.rows``）或 None。"""
    if holdings is None or isinstance(holdings, (str, bytes)):
        return []
    if not hasattr(holdings, "__iter__"):
        for attribute in ("holdings", "rows"):
            candidate = getattr(holdings, attribute, None)
            if candidate is not None and hasattr(candidate, "__iter__"):
                return list(candidate)
        return []
    try:
        return list(holdings)
    except TypeError:
        return []


def _asset_id_of(row: Any) -> str:
    for attribute in ("asset_id", "ticker"):
        value = _clean_text(getattr(row, attribute, None))
        if value is not None:
            return value
    return ""


def _ticker_of(row: Any) -> str:
    return _clean_text(getattr(row, "ticker", None)) or ""


def _weight_of(row: Any) -> float:
    try:
        weight = float(getattr(row, "weight", 0.0) or 0.0)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(weight) or weight < 0:
        return 0.0
    return weight


def _confidence_of(value: Any) -> float | None:
    try:
        confidence = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(confidence):
        return None
    return confidence


def _mapping_from_cache(asset_id: str, ticker: str, row: dict) -> SectorMapping:
    sector = _clean_text(row.get("sector"))
    sector_source = _clean_text(row.get("sector_source")) or SOURCE_CACHE
    if sector is None:
        # 快取過的空結果（含 unresolved）也算成功，不再重問供應商。
        sector_source = SOURCE_UNRESOLVED
    return SectorMapping(
        asset_id=asset_id,
        ticker=ticker,
        sector=sector,
        industry=_clean_text(row.get("industry")),
        sector_source=sector_source,
        sector_confidence=_confidence_of(row.get("sector_confidence")),
    )


def _resolve_one(asset_id: str, ticker: str) -> SectorMapping:
    """依市場順序解析一個資產；任何失敗都收斂成未解析。"""
    market = market_of(ticker)
    found: tuple[str, str | None] | None = None
    source = SOURCE_UNRESOLVED
    confidence: float | None = CONFIDENCE_UNRESOLVED

    if market == MARKET_US:
        try:
            found = _fetch_yfinance_sector(ticker)
        except Exception as exc:  # 供應商失敗 → 視為未解析
            log.warning("yfinance 取得 %s 產業失敗: %s", ticker, exc)
            found = None
        if found is not None:
            source, confidence = SOURCE_YFINANCE, CONFIDENCE_YFINANCE

    if found is None and market in (MARKET_CN, MARKET_HK):
        try:
            found = _fetch_akshare_sector(ticker, market)
        except Exception as exc:  # 供應商失敗 → 視為未解析
            log.warning("akshare 取得 %s 產業失敗: %s", ticker, exc)
            found = None
        if found is not None:
            source, confidence = SOURCE_AKSHARE, CONFIDENCE_AKSHARE

    if found is None:
        return SectorMapping(
            asset_id=asset_id,
            ticker=ticker,
            sector=None,
            industry=None,
            sector_source=SOURCE_UNRESOLVED,
            sector_confidence=CONFIDENCE_UNRESOLVED,
        )
    sector, industry = found
    return SectorMapping(
        asset_id=asset_id,
        ticker=ticker,
        sector=sector,
        industry=industry,
        sector_source=source,
        sector_confidence=confidence,
    )


def resolve_sectors(
    holdings: Iterable[Any],
    *,
    repository: Any = None,
    provider: str = PROVIDER_YFINANCE,
    use_cache: bool = True,
) -> SectorResolution:
    """解析持倉的產業分類；外部失敗永不往外拋。"""
    rows = _coerce_holdings(holdings)
    provider_name = _clean_text(provider) or PROVIDER_YFINANCE

    entries: list[tuple[str, str, float]] = []
    asset_ids: list[str] = []
    seen_assets: set[str] = set()
    for row in rows:
        asset_id = _asset_id_of(row)
        ticker = _ticker_of(row)
        entries.append((asset_id, ticker, _weight_of(row)))
        if asset_id and asset_id not in seen_assets:
            seen_assets.add(asset_id)
            asset_ids.append(asset_id)

    cache = {}
    if use_cache and repository is not None and asset_ids:
        cache = _load_cache(repository, asset_ids, provider_name)

    mappings: dict[str, SectorMapping] = {}
    resolved_by_asset: dict[str, SectorMapping] = {}
    resolved_weight = 0.0
    unresolved_weight = 0.0
    total_weight = 0.0
    unresolved_tickers: list[str] = []
    seen_unresolved: set[str] = set()

    for asset_id, ticker, weight in entries:
        total_weight += weight
        mapping = resolved_by_asset.get(asset_id) if asset_id else None
        if mapping is None:
            cached_row = cache.get(asset_id) if asset_id else None
            if isinstance(cached_row, dict):
                mapping = _mapping_from_cache(asset_id, ticker, cached_row)
            else:
                mapping = _resolve_one(asset_id, ticker)
                if repository is not None and asset_id:
                    _persist(repository, mapping, provider_name)
            if asset_id:
                resolved_by_asset[asset_id] = mapping
                mappings[asset_id] = mapping

        if mapping is not None and mapping.is_resolved:
            resolved_weight += weight
        else:
            unresolved_weight += weight
            label = ticker or asset_id
            if label and label not in seen_unresolved:
                seen_unresolved.add(label)
                unresolved_tickers.append(label)

    return SectorResolution(
        mappings=mappings,
        resolved_weight=resolved_weight,
        unresolved_weight=unresolved_weight,
        total_weight=total_weight,
        unresolved=tuple(unresolved_tickers),
    )
