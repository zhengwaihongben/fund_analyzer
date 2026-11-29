# -*- coding: utf-8 -*-
"""QDII 估算品質：六維度證據 + 輸出政策（D3-04）。

這一層只做「把證據變成可稽核的判斷」，**不**讀資料庫、**不**碰 GUI、**不**做
任何 I/O：所有輸入都由呼叫端（``nav_estimator``、CLI、測試）準備好，因此可以
在沒有網路、沒有 DB 的情況下完整單元測試。這是 QDII-D3 裁決 B 的落地方式：
本批不改 DDL、不新增欄位，品質明細只是隨估值結果一起寫入的 JSON。

六個維度（順序固定，見 :data:`fa.utils.data_quality.QUALITY_DIMENSIONS`）：

* ``holdings`` — 已揭露持倉覆蓋率與揭露口徑（top10 最高只能到 medium）
* ``price``    — 可用價格覆蓋、過期權重、新鮮度未知序列數
* ``fx``       — 可用匯率覆蓋、過期權重、假設匯率權重
* ``mapping``  — 未對應權重（保留權重，不重新分配）
* ``pit``      — point-in-time 前視狀態（嚴格模式需 ``verified-safe``）
* ``valuation``— 可估值覆蓋率（低於 0.10 即不可產生點估計）

門檻全部是**具名常數**（``fa.utils.data_quality``），且都標明「預設值，待
QDII-D4 以歷史樣本校準」：QDII-D3 只負責把它們變成可稽核、可展示的判斷，不
宣稱它們是實證最佳值。
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import date
from typing import Any

from fa.data.quality_checks import (
    DEFAULT_MAX_LAG_SESSIONS,
    STALE,
    UNKNOWN as FRESHNESS_UNKNOWN,
    series_freshness,
)
from fa.models.return_result import USABLE_STALE_STATUSES, ReturnStatus
from fa.models.asset_policy import deferred_reason
from fa.utils.calendars import get_calendar
from fa.utils.data_quality import (
    BLOCKING_ASSUMED_FX,
    BLOCKING_ASSET_TYPE_DEFERRED,
    BLOCKING_ASSET_TYPE_UNKNOWN,
    BLOCKING_BASE_NAV_STALE,
    BLOCKING_CALENDAR_FALLBACK,
    BLOCKING_DISCLOSURE_ESTIMATED,
    BLOCKING_DISCLOSURE_UNKNOWN,
    BLOCKING_FX_LOW,
    BLOCKING_FX_STALE,
    BLOCKING_HOLDINGS_LOW,
    BLOCKING_MAPPING_UNRESOLVED,
    BLOCKING_NO_USABLE_HOLDINGS,
    BLOCKING_PIT_UNSAFE,
    BLOCKING_PRICE_LOW,
    BLOCKING_PRICE_STALE,
    BLOCKING_PROVIDER_DEGRADED,
    BLOCKING_SCOPE_PARTIAL,
    BLOCKING_UNCOVERED_WEIGHT,
    BLOCKING_VALUATION_BELOW_FLOOR,
    BLOCKING_VALUATION_LOW,
    DIMENSION_FAIL,
    DIMENSION_OK,
    DIMENSION_WARN,
    DEFERRED_ASSET_TYPES,
    QUALITY_BLOCKING_REASONS,
    QUALITY_LOW_FX_COVERAGE,
    QUALITY_LOW_HOLDINGS_COVERAGE,
    QUALITY_LOW_PRICE_COVERAGE,
    QUALITY_LOW_VALUATION_COVERAGE,
    QUALITY_UNCOVERED_THRESHOLD,
    QUALITY_UNUSABLE_VALUATION_COVERAGE,
    QualityDimension,
    QualityReport,
    _scored_report,
    grade_for,
)

__all__ = [
    "assess_qdii_quality",
    "SCOPE_LABELS",
    "PIT_SAFE",
    "PIT_ESTIMATED",
    "PIT_UNSAFE",
    "UNRESOLVED_STATUSES",
    "PRICE_LESS_STATUSES",
    "FX_LESS_STATUSES",
    "PROVIDER_HEALTHY",
    "PROVIDER_DEGRADED",
]

#: 持倉口徑的人話；沒看過的口徑照原樣顯示，不假裝認識。
SCOPE_LABELS: dict[str, str] = {
    "top10": "前十大（揭露口徑）",
    "partial": "部分揭露",
    "full_portfolio": "完整組合",
    "unknown_scope": "口徑未知",
}

PIT_SAFE = "verified-safe"
PIT_ESTIMATED = "estimated-disclosure"
PIT_UNSAFE = "unsafe"
_KNOWN_PIT = (PIT_SAFE, PIT_ESTIMATED, PIT_UNSAFE)

#: 真正的對應失敗：權重保留在原資產上，不會被重新分配。 ``unsupported-asset``
#: **不在**此集合（QDII-D5-09）：已識別但未建模的類型是政策結果，不是 mapping
#: 失敗，應以 ``mapping-asset-type-deferred``／``-unknown`` 分開回報。
UNRESOLVED_STATUSES = frozenset(
    {
        ReturnStatus.MISSING_CURRENCY,
        ReturnStatus.CURRENCY_MISMATCH,
    }
)

#: 沒有「可用價格」的狀態（過期價格仍可用，因此只影響覆蓋率計算）。
PRICE_LESS_STATUSES = frozenset(
    {
        ReturnStatus.MISSING_PRICE,
        ReturnStatus.MISSING_TARGET_PRICE,
        ReturnStatus.MISSING_BASE_PRICE,
        ReturnStatus.STALE_PRICE,
        ReturnStatus.STALE_BASE_PRICE,
        ReturnStatus.UNSUPPORTED_ASSET,
        ReturnStatus.INVALID_INPUT,
    }
)

#: 沒有「可用匯率」的狀態。
FX_LESS_STATUSES = frozenset(
    {
        ReturnStatus.MISSING_FX,
        ReturnStatus.STALE_FX,
        ReturnStatus.STALE_BASE_FX,
        ReturnStatus.MISSING_CURRENCY,
        ReturnStatus.CURRENCY_MISMATCH,
        ReturnStatus.UNSUPPORTED_ASSET,
        ReturnStatus.INVALID_INPUT,
    }
)

#: provider 健康狀態（見 ``fa.data.provider_health``）。
PROVIDER_HEALTHY = "ok"
PROVIDER_DEGRADED = "degraded"


# --------------------------------------------------------------------------- #
# 小工具：同時吃 dataclass 與 dict，缺欄位一律回預設值
# --------------------------------------------------------------------------- #
def _field(item: Any, name: str, default: Any = None) -> Any:
    if isinstance(item, Mapping):
        return item.get(name, default)
    return getattr(item, name, default)


def _extra(item: Any) -> Mapping[str, Any]:
    extra = _field(item, "extra")
    return extra if isinstance(extra, Mapping) else {}


def _value(source: Any, name: str, default: Any = None) -> Any:
    """valuation 可能是 dataclass，也可能是 ``value_portfolio`` 的 dict。"""
    if source is None:
        return default
    if isinstance(source, Mapping):
        return source.get(name, default)
    return getattr(source, name, default)


def _status_of(item: Any) -> ReturnStatus:
    raw = _field(item, "status", "")
    try:
        return ReturnStatus(raw)
    except (TypeError, ValueError):
        return ReturnStatus.UNSUPPORTED_ASSET


def _usable(item: Any) -> bool:
    flag = _field(item, "is_usable", None)
    if isinstance(flag, bool):
        return flag
    return _status_of(item).is_usable


def _weight_of(item: Any) -> float:
    try:
        weight = float(_field(item, "weight", 0.0) or 0.0)
    except (TypeError, ValueError):
        return 0.0
    if weight != weight:  # NaN
        return 0.0
    return weight


def _coverage(value: Any) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:  # NaN
        return None
    return max(0.0, min(1.0, number))


def _ratio(part: float, whole: float) -> float:
    if whole <= 0:
        return 0.0
    return max(0.0, min(1.0, part / whole))


def _asset_type(item: Any) -> str:
    raw = _field(item, "asset_type")
    if not raw:
        raw = _extra(item).get("asset_type")
    # ``AssetType`` 在 3.10 的 str() 是 "AssetType.BOND"，必須先取 .value，
    # 否則政策表與品質層看到的是兩個不同的字串（D5-09）。
    if not isinstance(raw, str):
        raw = getattr(raw, "value", raw)
    return str(raw or "").strip().lower()


def _price_key(item: Any) -> str:
    return str(_field(item, "asset_id") or _field(item, "ticker") or "")


def _fx_key(item: Any) -> str:
    return str(_field(item, "currency", "") or "")


def _date_field(item: Any, name: str) -> Any:
    return _field(item, name)


def _provider_status(providers: Mapping[str, Any] | None,
                     name: str) -> tuple[bool, str]:
    """回 (是否 degraded, 顯示用 provider 名稱)；沒有證據就不算降級。"""
    if not isinstance(providers, Mapping):
        return False, ""
    entry = providers.get(name)
    if not isinstance(entry, Mapping):
        return False, ""
    state = str(entry.get("status") or "").strip().lower()
    if state != PROVIDER_DEGRADED:
        return False, ""
    return True, str(entry.get("provider") or name)


# --------------------------------------------------------------------------- #
# 主要入口
# --------------------------------------------------------------------------- #
def assess_qdii_quality(
    results,
    *,
    as_of: date | None = None,
    valuation: Any = None,
    holdings: Mapping[str, Any] | None = None,
    providers: Mapping[str, Any] | None = None,
    base_nav_fresh: bool = True,
    calendar_fallback: bool = False,
    max_lag_sessions: int = DEFAULT_MAX_LAG_SESSIONS,
    calendar_for: Callable[..., Any] | None = None,
) -> QualityReport:
    """把一次估算的證據整理成六維度報告與輸出政策（D3-04）。

    ``as_of`` 為 ``None`` 時**不查**新鮮度（沒有基準日就無從判斷），price／fx
    維度會在明細註明「新鮮度未查」。其餘欄位皆為可選證據，缺少時以已揭露權重
    自行推導覆蓋率，不會偽造資料。
    """
    items = list(results)
    weights = [_weight_of(item) for item in items]
    statuses = [_status_of(item) for item in items]
    usable = [_usable(item) for item in items]

    disclosed = sum(weights)
    excluded_w = sum(w for w, ok in zip(weights, usable) if not ok)
    covered_w = max(0.0, disclosed - excluded_w)

    price_usable_w = sum(
        w for w, status, ok in zip(weights, statuses, usable)
        if ok and status not in PRICE_LESS_STATUSES)
    fx_usable_w = sum(
        w for w, status, ok in zip(weights, statuses, usable)
        if ok and status not in FX_LESS_STATUSES)
    unresolved_w = sum(
        w for w, status in zip(weights, statuses)
        if status in UNRESOLVED_STATUSES)
    assumption_w = sum(
        w for w, extra in ((w, _extra(item)) for w, item in zip(weights, items))
        if str(extra.get("rate_source") or "").lower() == "assumption")

    scope = str((holdings or {}).get("holdings_scope") or "") or "unknown_scope"
    pit = str((holdings or {}).get("pit_status") or "") or "unknown"
    disclosure_estimated = bool((holdings or {}).get("disclosure_date_estimated"))

    # 依狀態判定「已知過期」的權重；最新的新鮮度查詢會再補上「查了才知道過期」的。
    price_stale_idx = {
        index for index, (status, ok) in enumerate(zip(statuses, usable))
        if ok and status in (ReturnStatus.STALE_PRICE, ReturnStatus.STALE_BASE_PRICE)
    }
    fx_stale_idx = {
        index for index, (status, ok) in enumerate(zip(statuses, usable))
        if ok and status in (ReturnStatus.STALE_FX, ReturnStatus.STALE_BASE_FX)
    }
    stale_idx = {
        index for index, (status, ok) in enumerate(zip(statuses, usable))
        if ok and status in USABLE_STALE_STATUSES
    }

    unknown_rows = 0
    if as_of is not None:
        calendar = calendar_for or get_calendar
        price_rows = series_freshness(
            [
                {
                    "ticker": _price_key(item),
                    "last_date": _date_field(item, "target_price_date"),
                    "market": _extra(item).get("market") or "US",
                }
                for item in items
            ],
            scope="price",
            as_of=as_of,
            calendar_for=calendar,
            max_lag_sessions=max_lag_sessions,
        )
        fx_rows = series_freshness(
            [
                {
                    "currency": _fx_key(item),
                    "last_date": _date_field(item, "target_fx_date"),
                }
                for item in items
            ],
            scope="fx",
            as_of=as_of,
            calendar_for=calendar,
            max_lag_sessions=max_lag_sessions,
        )
        unknown_rows = sum(
            1 for row in price_rows if row.status == FRESHNESS_UNKNOWN)
        for row in price_rows:
            if row.status != STALE:
                continue
            price_stale_idx |= {
                index for index, item in enumerate(items)
                if usable[index] and _price_key(item) == row.key
            }
        for row in fx_rows:
            if row.status != STALE:
                continue
            fx_stale_idx |= {
                index for index, item in enumerate(items)
                if usable[index] and _fx_key(item) == row.key
            }
        stale_idx |= price_stale_idx | fx_stale_idx

    stale_w = sum(weights[index] for index in stale_idx)
    price_stale_w = sum(weights[index] for index in price_stale_idx)
    fx_stale_w = sum(weights[index] for index in fx_stale_idx)

    # 覆蓋率：有 valuation 就用它（已含未揭露權重），否則從已揭露權重推導。
    holdings_cov = _coverage(_value(valuation, "holdings_coverage"))
    if holdings_cov is None:
        holdings_cov = _ratio(covered_w, disclosed)
    price_cov = _coverage(_value(valuation, "price_coverage"))
    if price_cov is None:
        price_cov = _ratio(price_usable_w, disclosed)
    fx_cov = _coverage(_value(valuation, "fx_coverage"))
    if fx_cov is None:
        fx_cov = _ratio(fx_usable_w, disclosed)
    valuation_cov = _coverage(_value(valuation, "valuation_coverage"))
    if valuation_cov is None:
        valuation_cov = _ratio(covered_w, disclosed)
    raw_uncovered = _value(valuation, "uncovered_weight", None)
    if raw_uncovered is None:
        uncovered_w = max(0.0, disclosed - covered_w)
    else:
        try:
            uncovered_w = max(0.0, float(raw_uncovered or 0.0))
        except (TypeError, ValueError):
            uncovered_w = max(0.0, disclosed - covered_w)

    dimensions: list[QualityDimension] = []
    codes: set[str] = set()

    # holdings --------------------------------------------------------------
    holdings_codes: list[str] = []
    if disclosed <= 0 or holdings_cov <= 0:
        holdings_status = DIMENSION_FAIL
        holdings_codes.append(BLOCKING_NO_USABLE_HOLDINGS)
    elif holdings_cov < QUALITY_LOW_HOLDINGS_COVERAGE:
        holdings_status = DIMENSION_FAIL
        holdings_codes.append(BLOCKING_HOLDINGS_LOW)
    elif scope != "full_portfolio":
        holdings_status = DIMENSION_WARN
        holdings_codes.append(BLOCKING_SCOPE_PARTIAL)
    else:
        holdings_status = DIMENSION_OK
    codes.update(holdings_codes)
    dimensions.append(QualityDimension(
        "holdings", holdings_status, holdings_cov,
        f"已揭露權重 {disclosed * 100:.1f}%；"
        f"口徑 {SCOPE_LABELS.get(scope, scope)}"))

    # price -----------------------------------------------------------------
    price_codes: list[str] = []
    if price_cov < QUALITY_LOW_PRICE_COVERAGE:
        price_status = DIMENSION_FAIL
        price_codes.append(BLOCKING_PRICE_LOW)
    elif price_stale_w > 0:
        price_status = DIMENSION_WARN
        price_codes.append(BLOCKING_PRICE_STALE)
    elif _provider_status(providers, "price")[0]:
        price_status = DIMENSION_WARN
        price_codes.append(BLOCKING_PROVIDER_DEGRADED)
    else:
        price_status = DIMENSION_OK
    degraded, provider_name = _provider_status(providers, "price")
    if degraded:
        price_codes.append(BLOCKING_PROVIDER_DEGRADED)
    price_detail = (
        f"有效價格覆蓋 {price_cov * 100:.1f}%；"
        f"過期權重 {price_stale_w * 100:.1f}%；"
        f"新鮮度未知 {unknown_rows} 個序列")
    if as_of is None:
        price_detail += "；新鮮度未查（未提供 as_of）"
    if degraded:
        price_detail += f"；來源 {provider_name} 狀態 degraded"
    codes.update(price_codes)
    dimensions.append(QualityDimension(
        "price", price_status, price_cov, price_detail))

    # fx --------------------------------------------------------------------
    fx_codes: list[str] = []
    if fx_cov < QUALITY_LOW_FX_COVERAGE:
        fx_status = DIMENSION_FAIL
        fx_codes.append(BLOCKING_FX_LOW)
    elif fx_stale_w > 0:
        fx_status = DIMENSION_WARN
        fx_codes.append(BLOCKING_FX_STALE)
    elif assumption_w > 0:
        fx_status = DIMENSION_WARN
        fx_codes.append(BLOCKING_ASSUMED_FX)
    elif _provider_status(providers, "fx")[0]:
        fx_status = DIMENSION_WARN
        fx_codes.append(BLOCKING_PROVIDER_DEGRADED)
    else:
        fx_status = DIMENSION_OK
    if fx_stale_w > 0:
        fx_codes.append(BLOCKING_FX_STALE)
    if assumption_w > 0:
        fx_codes.append(BLOCKING_ASSUMED_FX)
    fx_degraded, fx_provider_name = _provider_status(providers, "fx")
    if fx_degraded:
        fx_codes.append(BLOCKING_PROVIDER_DEGRADED)
    fx_detail = (
        f"有效匯率覆蓋 {fx_cov * 100:.1f}%；"
        f"過期權重 {fx_stale_w * 100:.1f}%；"
        f"假設匯率權重 {assumption_w * 100:.1f}%")
    if as_of is None:
        fx_detail += "；新鮮度未查（未提供 as_of）"
    if fx_degraded:
        fx_detail += f"；來源 {fx_provider_name} 狀態 degraded"
    codes.update(fx_codes)
    dimensions.append(QualityDimension("fx", fx_status, fx_cov, fx_detail))

    # mapping ---------------------------------------------------------------
    # 三分解（D5-09）：未對應（真正的 mapping 失敗）／已識別但未建模／
    # 資產類型未確認。三者互斥，且後兩者不重新分配權重。
    unknown_type = sum(1 for item in items if _asset_type(item) in ("", "unknown"))
    deferred_reason_counts: dict[str, int] = {}
    for item in items:
        kind = _asset_type(item)
        if kind in ("", "unknown") or kind not in DEFERRED_ASSET_TYPES:
            continue
        reason = deferred_reason(kind) or "no-valuation-model"
        deferred_reason_counts[reason] = deferred_reason_counts.get(reason, 0) + 1
    deferred_type = sum(deferred_reason_counts.values())
    mapping_codes: list[str] = []
    if unresolved_w > 0:
        mapping_status = DIMENSION_WARN
        mapping_codes.append(BLOCKING_MAPPING_UNRESOLVED)
    elif deferred_type > 0 or unknown_type > 0:
        mapping_status = DIMENSION_WARN
    else:
        mapping_status = DIMENSION_OK
    if deferred_type > 0:
        mapping_codes.append(BLOCKING_ASSET_TYPE_DEFERRED)
    if unknown_type > 0:
        mapping_codes.append(BLOCKING_ASSET_TYPE_UNKNOWN)
    mapping_detail = (
        f"未對應權重 {unresolved_w * 100:.1f}%（保留權重，不重新分配）")
    if unknown_type:
        mapping_detail += f"；資產類型未確認 {unknown_type} 筆"
    if deferred_type:
        reasons = "、".join(
            f"{reason} {count} 筆"
            for reason, count in sorted(deferred_reason_counts.items()))
        mapping_detail += f"；已知類型未建模 {deferred_type} 筆（{reasons}）"
    codes.update(mapping_codes)
    dimensions.append(QualityDimension(
        "mapping", mapping_status, _ratio(disclosed - unresolved_w, disclosed),
        mapping_detail))

    # pit -------------------------------------------------------------------
    pit_codes: list[str] = []
    if pit == PIT_UNSAFE:
        pit_status = DIMENSION_FAIL
        pit_codes.append(BLOCKING_PIT_UNSAFE)
    elif pit == PIT_ESTIMATED or disclosure_estimated:
        pit_status = DIMENSION_WARN
        pit_codes.append(BLOCKING_DISCLOSURE_ESTIMATED)
    elif pit not in _KNOWN_PIT:
        pit_status = DIMENSION_WARN
        pit_codes.append(BLOCKING_DISCLOSURE_UNKNOWN)
    else:
        pit_status = DIMENSION_OK
    codes.update(pit_codes)
    dimensions.append(QualityDimension(
        "pit", pit_status, None,
        f"前視狀態 {pit}（嚴格模式需 verified-safe）"))

    # valuation -------------------------------------------------------------
    valuation_codes: list[str] = []
    if disclosed <= 0 or valuation_cov <= 0:
        valuation_status = DIMENSION_FAIL
        valuation_codes.append(BLOCKING_NO_USABLE_HOLDINGS)
    elif valuation_cov < QUALITY_UNUSABLE_VALUATION_COVERAGE:
        valuation_status = DIMENSION_FAIL
        valuation_codes.append(BLOCKING_VALUATION_BELOW_FLOOR)
    elif valuation_cov < QUALITY_LOW_VALUATION_COVERAGE:
        valuation_status = DIMENSION_FAIL
        valuation_codes.append(BLOCKING_VALUATION_LOW)
    elif uncovered_w > QUALITY_UNCOVERED_THRESHOLD:
        valuation_status = DIMENSION_WARN
        valuation_codes.append(BLOCKING_UNCOVERED_WEIGHT)
    else:
        valuation_status = DIMENSION_OK
    if uncovered_w > QUALITY_UNCOVERED_THRESHOLD:
        valuation_codes.append(BLOCKING_UNCOVERED_WEIGHT)
    codes.update(valuation_codes)
    dimensions.append(QualityDimension(
        "valuation", valuation_status, valuation_cov,
        f"可估值覆蓋 {valuation_cov * 100:.1f}%；"
        f"未覆蓋權重 {uncovered_w * 100:.1f}%（未估算，不代表 0% 報酬）"))

    # context 級證據（不是維度，但同樣會阻斷點估計）
    if not base_nav_fresh:
        codes.add(BLOCKING_BASE_NAV_STALE)
    if calendar_fallback:
        codes.add(BLOCKING_CALENDAR_FALLBACK)

    ordered = [code for code in QUALITY_BLOCKING_REASONS if code in codes]
    scored = _scored_report(
        items,
        disclosure_date_estimated=disclosure_estimated,
        base_nav_fresh=bool(base_nav_fresh),
        calendar_fallback=bool(calendar_fallback),
    )
    return QualityReport(
        grade=grade_for(dimensions, ordered),
        score=scored.score,
        coverage_ratio=scored.coverage_ratio,
        stale_weight=stale_w,
        excluded_weight=excluded_w,
        assumption_weight=assumption_w,
        calendar_fallback=bool(calendar_fallback),
        reasons=list(scored.reasons),
        dimensions=dimensions,
        blocking_reasons=ordered,
    )
