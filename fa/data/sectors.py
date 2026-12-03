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
from datetime import date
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

#: 簡體／交易所分類名 → 上表（:data:`_QUERY_TERMS` 等）的繁中鍵。
#: cninfo 系列端點回簡體（``半导体``、``计算机、通信和其他电子设备制造业``），
#: 不先正規化就查不到精選詞，只能退回 ``["半导体"]`` 這種較差的查詢。
#: 純新增語義：不在表內的名稱由 :func:`_sector_key` 原樣回傳。
_SECTOR_ALIASES: dict[str, str] = {
    # 申萬三級行業（stock_industry_change_cninfo 的 行业大类）
    "半导体": "半導體",
    "数字芯片设计": "半導體",
    "集成电路制造": "半導體",
    "集成电路封测": "半導體",
    "半导体设备": "半導體",
    # 證監會／國標行業（stock_profile_cninfo 的 所属行业）
    "信息技术": "資訊科技",
    "软件和信息技术服务业": "資訊科技",
    "计算机、通信和其他电子设备制造业": "資訊科技",
    "医药制造业": "醫療保健",
    "货币金融服务": "金融",
    "资本市场服务": "金融",
    "电力、热力生产和供应业": "公用事業",
    "汽车制造业": "非必需消費",
    "食品制造业": "必需消費",
    "农副食品加工业": "必需消費",
    "电气机械和器材制造业": "工業",
    "专用设备制造业": "工業",
    "通用设备制造业": "工業",
    "化学原料和化学制品制造业": "原材料",
    "房地产业": "房地產",
    "石油和天然气开采业": "能源",
}


def _sector_key(name: Any) -> str | None:
    """把簡體／別名產業名正規化成查表用的繁中鍵；查不到就原樣回傳。"""
    text = _clean_text(name)
    if text is None:
        return None
    alias = _SECTOR_ALIASES.get(text)
    if alias is not None:
        return alias
    collapsed = text.replace(" ", "").replace("\u3000", "")
    alias = _SECTOR_ALIASES.get(collapsed)
    if alias is not None:
        return alias
    return text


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
    key = _sector_key(sector) or sector
    terms = _QUERY_TERMS.get(key)
    if terms is None:
        terms = _QUERY_TERMS.get(key.lower())
    if terms is None and key != sector:
        # 別名改寫後查不到（表改動過的保險）：再試一次原始字串。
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


#: cninfo 行業變更端點的預設起始日；``end_date`` 不給會被 akshare 預設成
#: ``20220713``，2022 下半年後上市者因此回空表並讓它拋 ``KeyError: '变更日期'``。
_CNINFO_START_DATE = "20000101"
#: 首選分類標準（申萬）；cninfo 的 ``分类标准`` 欄用簡體。
_CNINFO_SW_STANDARD = "申银万国"


def _cninfo_end_date() -> str:
    """cninfo 查詢用的今天（``%Y%m%d``）；不硬編碼日期。"""
    return date.today().strftime("%Y%m%d")


def _extract_cninfo_industry_change(frame: Any) -> tuple[str, str | None] | None:
    """解析 ``stock_industry_change_cninfo``：取**最新一筆**行業。

    該端點每列一種分類標準（申萬新／舊、證監會、巨潮、中證…），且按
    ``变更日期`` 升序排列；直接丟給 :func:`_extract_sector_from_frame` 會命中
    第一列（最舊的申萬舊分類）。這裡先優先申萬列，再按日期排序取最後一列，
    並保留 ``行业大类`` / ``行业次类`` 兩個層級。
    """
    rows = [
        row for row in _iter_frame_rows(frame)
        if _clean_text(row.get("行业大类")) or _clean_text(row.get("行业中类"))
    ]
    if not rows:
        return None

    preferred = [
        row for row in rows
        if _CNINFO_SW_STANDARD in (_clean_text(row.get("分类标准")) or "")
    ]
    pool = preferred or rows
    # sorted 是穩定排序：日期相同時保留原始列序，最後一列勝出。
    latest = sorted(pool, key=lambda row: _clean_text(row.get("变更日期")) or "")[-1]

    sector = _clean_text(latest.get("行业大类")) or _clean_text(latest.get("行业中类"))
    if sector is None:
        return None
    industry = _clean_text(latest.get("行业次类")) or _clean_text(latest.get("行业大类"))
    return sector, industry


def _extract_cninfo_profile_sector(frame: Any) -> tuple[str, str | None] | None:
    """解析 ``stock_profile_cninfo`` 寬表的 ``所属行业`` 欄。

    該端點對不存在的代碼**不拋錯**，只回 ``(0, 26)`` 空表，所以必須用
    ``df.empty`` 判失敗，不能只看有沒有丟例外。
    """
    if frame is None:
        return None
    try:
        if bool(getattr(frame, "empty", False)):
            return None
    except Exception:  # 非 pandas 物件的 empty 屬性怪異 → 交給逐列解析
        pass
    for row in _iter_frame_rows(frame):
        for key, cell in row.items():
            if not _row_looks_like_sector_key(key):
                continue
            text = _clean_text(cell)
            if text is not None:
                # 寬表只有一層「所屬行業」，industry 留空比複製同一字串誠實。
                return text, None
    return None


def _fetch_cn_industry_change(ak: Any, symbol: str) -> tuple[str, str | None] | None:
    function = getattr(ak, "stock_industry_change_cninfo", None)
    if function is None:
        return None
    frame = function(
        symbol=symbol,
        start_date=_CNINFO_START_DATE,
        end_date=_cninfo_end_date(),
    )
    return _extract_cninfo_industry_change(frame)


def _fetch_cn_profile(ak: Any, symbol: str) -> tuple[str, str | None] | None:
    function = getattr(ak, "stock_profile_cninfo", None)
    if function is None:
        return None
    return _extract_cninfo_profile_sector(function(symbol=symbol))


def _fetch_cn_individual_info(ak: Any, symbol: str) -> tuple[str, str | None] | None:
    function = getattr(ak, "stock_individual_info_em", None)
    if function is None:
        return None
    return _extract_sector_from_frame(function(symbol=symbol))


#: CN 候選端點（順序即優先序）：行業變更（最新一筆）→ 公司檔案 → 東財個股資訊。
#: 東財系在部分網路環境整體被擋且慢，只留作最後手段。
_CN_SECTOR_FETCHERS: tuple[tuple[str, Any], ...] = (
    ("stock_industry_change_cninfo", _fetch_cn_industry_change),
    ("stock_profile_cninfo", _fetch_cn_profile),
    ("stock_individual_info_em", _fetch_cn_individual_info),
)


def _fetch_akshare_sector(ticker: str, market: str) -> tuple[str, str | None] | None:
    """以 akshare 取得中股／港股的行業；任何例外都視為失敗。"""
    if market not in (MARKET_CN, MARKET_HK):
        return None
    import akshare as ak

    symbol = _akshare_symbol(ticker, market)
    if market == MARKET_CN:
        for name, fetcher in _CN_SECTOR_FETCHERS:
            try:
                found = fetcher(ak, symbol)
            except Exception as exc:  # 供應商失敗 → 換下一個端點
                log.warning("akshare %s 取得 %s 行業失敗: %s", name, ticker, exc)
                continue
            if found is not None:
                return found
        return None

    candidates: list[tuple[str, Any]] = []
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


# ---------------------------------------------------------------------------
# 政策 / 技術 / 官方站點查詢詞
# ---------------------------------------------------------------------------
#: 產業 → 1–2 個繁中政策類搜尋詞。鍵與 :data:`_QUERY_TERMS` 一致。
POLICY_QUERY_TERMS: dict[str, tuple[str, ...]] = {
    "半導體": ("半導體 政策 補貼", "晶片 出口管制"),
    "半導體業": ("半導體 政策 補貼", "晶片 出口管制"),
    "Semiconductors": ("半導體 政策 補貼", "晶片 出口管制"),
    "資訊科技": ("數位 政策 補貼", "資安 法規 監管"),
    "Technology": ("數位 政策 補貼", "資安 法規 監管"),
    "軟體": ("軟體 政策 補貼", "資料 保護 法規"),
    "Software": ("軟體 政策 補貼", "資料 保護 法規"),
    "通訊服務": ("電信 監管 政策", "頻譜 標售 法規"),
    "Communication Services": ("電信 監管 政策", "頻譜 標售 法規"),
    "醫療保健": ("醫保 政策 藥品", "FDA 審批 監管"),
    "Healthcare": ("醫保 政策 藥品", "FDA 審批 監管"),
    "金融": ("金融 監管 政策", "資本適足 新規"),
    "金融服務": ("金融 監管 政策", "資本適足 新規"),
    "Financial Services": ("金融 監管 政策", "資本適足 新規"),
    "能源": ("能源 政策 補貼", "碳排 法規"),
    "Energy": ("能源 政策 補貼", "碳排 法規"),
    "工業": ("製造業 政策 補貼", "工業 安全 法規"),
    "Industrials": ("製造業 政策 補貼", "工業 安全 法規"),
    "必需消費": ("食品 安全 法規", "消費 補貼 政策"),
    "Consumer Defensive": ("食品 安全 法規", "消費 補貼 政策"),
    "非必需消費": ("消費 刺激 政策", "零售 監管 法規"),
    "Consumer Cyclical": ("消費 刺激 政策", "零售 監管 法規"),
    "公用事業": ("電價 調整 政策", "公用事業 監管"),
    "Utilities": ("電價 調整 政策", "公用事業 監管"),
    "房地產": ("房地產 調控 政策", "房貸 利率 監管"),
    "Real Estate": ("房地產 調控 政策", "房貸 利率 監管"),
    "原材料": ("原物料 出口 關稅", "礦產 環保 法規"),
    "原物料": ("原物料 出口 關稅", "礦產 環保 法規"),
    "Basic Materials": ("原物料 出口 關稅", "礦產 環保 法規"),
    "電動車": ("新能源車 政策 補貼", "電池 法規"),
    "人工智慧": ("人工智慧 監管 法規", "AI 政策 補貼"),
}

#: 產業 → 1–2 個繁中技術／產品類搜尋詞。鍵與 :data:`_QUERY_TERMS` 一致。
TECH_QUERY_TERMS: dict[str, tuple[str, ...]] = {
    "半導體": ("先進製程 技術", "晶片 新產品"),
    "半導體業": ("先進製程 技術", "晶片 新產品"),
    "Semiconductors": ("先進製程 技術", "晶片 新產品"),
    "資訊科技": ("雲端 運算 技術", "AI 應用 技術"),
    "Technology": ("雲端 運算 技術", "AI 應用 技術"),
    "軟體": ("軟體 開發 技術", "模型 演算法 突破"),
    "Software": ("軟體 開發 技術", "模型 演算法 突破"),
    "通訊服務": ("5G 技術", "衛星 通訊 技術"),
    "Communication Services": ("5G 技術", "衛星 通訊 技術"),
    "醫療保健": ("新藥 研發 臨床試驗", "醫療 技術 突破"),
    "Healthcare": ("新藥 研發 臨床試驗", "醫療 技術 突破"),
    "金融": ("金融科技 技術", "區塊鏈 支付 技術"),
    "金融服務": ("金融科技 技術", "區塊鏈 支付 技術"),
    "Financial Services": ("金融科技 技術", "區塊鏈 支付 技術"),
    "能源": ("儲能 技術", "太陽能 電池 技術"),
    "Energy": ("儲能 技術", "太陽能 電池 技術"),
    "工業": ("自動化 機器人 技術", "工業 製程 技術"),
    "Industrials": ("自動化 機器人 技術", "工業 製程 技術"),
    "必需消費": ("食品 加工 技術", "零售 供應鏈 技術"),
    "Consumer Defensive": ("食品 加工 技術", "零售 供應鏈 技術"),
    "非必需消費": ("消費 電子 新產品", "電商 技術"),
    "Consumer Cyclical": ("消費 電子 新產品", "電商 技術"),
    "公用事業": ("智慧電網 技術", "發電 效率 技術"),
    "Utilities": ("智慧電網 技術", "發電 效率 技術"),
    "房地產": ("建築 技術 創新", "不動產 科技 平台"),
    "Real Estate": ("建築 技術 創新", "不動產 科技 平台"),
    "原材料": ("材料 技術 突破", "化工 製程 技術"),
    "原物料": ("材料 技術 突破", "化工 製程 技術"),
    "Basic Materials": ("材料 技術 突破", "化工 製程 技術"),
    "電動車": ("電池 技術 突破", "電動車 新車型"),
    "人工智慧": ("AI 模型 新技術", "算力 技術突破"),
}

#: 市場代碼 → 會發布政策／統計公告的官方網域（只放 host，不含 ``https://``）。
POLICY_SITES: dict[str, tuple[str, ...]] = {
    MARKET_CN: (
        "gov.cn",
        "pbc.gov.cn",
        "csrc.gov.cn",
        "stats.gov.cn",
        "miit.gov.cn",
        "ndrc.gov.cn",
    ),
    MARKET_HK: (
        "gov.hk",
        "info.gov.hk",
        "hkma.gov.hk",
        "sfc.hk",
        "censtatd.gov.hk",
    ),
    MARKET_US: (
        "sec.gov",
        "federalreserve.gov",
        "whitehouse.gov",
        "census.gov",
        "bls.gov",
    ),
}

#: 技術類原始來源網域（媒體／研究機構，非股評站）。
TECH_SITES: tuple[str, ...] = (
    "spectrum.ieee.org",
    "technologyreview.com",
    "arstechnica.com",
    "nature.com",
    "science.org",
    "arxiv.org",
    "semiengineering.com",
    "eetimes.com",
)


def _sector_name(value: Any) -> str | None:
    """接受 SectorMapping 或字串，取出可查表的產業名。"""
    if isinstance(value, str):
        return _clean_text(value)
    return _clean_text(getattr(value, "sector", None))


def policy_terms(value: SectorMapping | str) -> list[str]:
    """該產業的政策類搜尋詞；查不到就用「{sector} 政策 監管」的後備。

    ``value`` 可傳 :class:`SectorMapping`，也可直接傳產業名稱字串。
    """
    sector = _sector_name(value)
    if sector is None:
        return []
    key = _sector_key(sector) or sector
    terms = POLICY_QUERY_TERMS.get(key)
    if terms is None:
        terms = POLICY_QUERY_TERMS.get(key.lower())
    if terms is None and key != sector:
        terms = POLICY_QUERY_TERMS.get(sector)
        if terms is None:
            terms = POLICY_QUERY_TERMS.get(sector.lower())
    if terms is not None:
        return list(terms)[:2]
    return [f"{sector} 政策 監管"]


def tech_terms(value: SectorMapping | str) -> list[str]:
    """該產業的技術類搜尋詞；查不到就用「{sector} 技術 研發」的後備。

    ``value`` 可傳 :class:`SectorMapping`，也可直接傳產業名稱字串。
    """
    sector = _sector_name(value)
    if sector is None:
        return []
    key = _sector_key(sector) or sector
    terms = TECH_QUERY_TERMS.get(key)
    if terms is None:
        terms = TECH_QUERY_TERMS.get(key.lower())
    if terms is None and key != sector:
        terms = TECH_QUERY_TERMS.get(sector)
        if terms is None:
            terms = TECH_QUERY_TERMS.get(sector.lower())
    if terms is not None:
        return list(terms)[:2]
    return [f"{sector} 技術 研發"]


#: 產業 → 該產業的監管機關網域（只放 host）。這些會排在市場清單「前面」，
#: 因為市場清單是泛用部會（SEC、Fed），對醫藥、半導體這類產業幾乎不會有可用報導。
_SECTOR_POLICY_SITES: dict[str, tuple[str, ...]] = {
    "healthcare": ("hhs.gov", "fda.gov", "cms.gov", "nih.gov"),
    "health care": ("hhs.gov", "fda.gov", "cms.gov", "nih.gov"),
    "醫療保健": ("mohw.gov.tw", "fda.gov", "hhs.gov"),
    "醫藥": ("mohw.gov.tw", "fda.gov", "hhs.gov"),
    "生物科技": ("fda.gov", "hhs.gov", "nih.gov"),
    "semiconductors": ("commerce.gov", "bis.doc.gov", "nist.gov"),
    "半導體": ("commerce.gov", "bis.doc.gov", "nist.gov"),
    "technology": ("commerce.gov", "nist.gov", "ftc.gov"),
    "資訊科技": ("ncc.gov.tw", "commerce.gov", "nist.gov"),
    "energy": ("energy.gov", "eia.gov", "ferc.gov"),
    "能源": ("energy.gov", "eia.gov", "ferc.gov"),
    "financials": ("sec.gov", "federalreserve.gov", "occ.gov", "fdic.gov"),
    "金融": ("sec.gov", "federalreserve.gov", "occ.gov"),
    "industrials": ("commerce.gov", "dol.gov"),
    "consumer defensive": ("ftc.gov", "usda.gov"),
    "consumer cyclical": ("ftc.gov", "commerce.gov"),
    "utilities": ("energy.gov", "ferc.gov"),
    "real estate": ("hud.gov", "federalreserve.gov"),
}

#: 產業 → 該產業的技術／研究原始來源（媒體、期刊、研究機構），排在泛用清單前面。
_SECTOR_TECH_SITES: dict[str, tuple[str, ...]] = {
    "healthcare": ("statnews.com", "fiercebiotech.com", "nejm.org",
                   "jamanetwork.com"),
    "health care": ("statnews.com", "fiercebiotech.com", "nejm.org"),
    "醫療保健": ("statnews.com", "fiercebiotech.com", "nejm.org"),
    "醫藥": ("statnews.com", "fiercebiotech.com", "nejm.org"),
    "生物科技": ("fiercebiotech.com", "nature.com", "nejm.org"),
    "semiconductors": ("semiengineering.com", "eetimes.com", "anandtech.com"),
    "半導體": ("semiengineering.com", "eetimes.com", "anandtech.com"),
    "energy": ("pv-magazine.com", "utilitydive.com", "energy.gov"),
    "能源": ("pv-magazine.com", "utilitydive.com", "energy.gov"),
}


def _sector_sites(table: dict[str, tuple[str, ...]],
                  value: SectorMapping | str | None) -> tuple[str, ...]:
    """由產業名（或 SectorMapping）取出對應網域；查不到回空 tuple。"""
    if value is None:
        return ()
    sector = _sector_name(value)
    if sector is None:
        return ()
    key = _sector_key(sector) or sector
    for candidate in (key, key.lower(), sector, sector.lower()):
        hits = table.get(candidate)
        if hits:
            return hits
    return ()


def _unique_hosts(*groups: tuple[str, ...] | list[str]) -> list[str]:
    """把多組 host 攤平並去重，保留第一次出現的順序。"""
    seen: set[str] = set()
    out: list[str] = []
    for group in groups:
        for host in group:
            if host and host not in seen:
                seen.add(host)
                out.append(host)
    return out


def policy_sites(market: str,
                 sector: SectorMapping | str | None = None) -> list[str]:
    """官方／監管網域清單：產業專屬部會優先，其次是該市場的泛用部會。

    未知市場且未知產業時回傳空 list（不要硬套美股站）。
    """
    key = _clean_text(market)
    market_sites = POLICY_SITES.get(key.lower(), ()) if key else ()
    return _unique_hosts(_sector_sites(_SECTOR_POLICY_SITES, sector),
                         market_sites)


def tech_sites(sector: SectorMapping | str | None = None) -> list[str]:
    """技術類來源網域清單：產業專屬期刊／媒體優先，其次是泛用清單。"""
    return _unique_hosts(_sector_sites(_SECTOR_TECH_SITES, sector), TECH_SITES)
