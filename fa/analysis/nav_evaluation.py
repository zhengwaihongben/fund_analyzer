# -*- coding: utf-8 -*-
"""QDII 估算準確度評估（QDII-D4）。

本模組是**純函式層**：只依賴標準庫，不開啟資料庫、不呼叫估算器、不寫檔。
它把已保存的估算紀錄（runs／results／inputs）與官方 NAV 配對成樣本，再
計算誤差統計、分組統計、模型版本比較與輸入快照重放。

三個不可混淆的數字：

* ``error``          = 估算 NAV − 官方 NAV（絕對誤差，保留正負號）
* ``absolute_error`` = ``abs(error)``
* ``relative_error`` = ``error / official_nav``（僅 official_nav > 0）

舊的 ``estimation_backtest`` 匯出 CSV 把相對誤差放在 ``error`` 欄，那是歷史
格式，本模組不得沿用。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
import math
from typing import Any, Iterable, Mapping, Sequence

EVALUATION_VERSION = "1.0"

STATE_INCLUDED = "included"
STATE_PENDING = "pending"
STATE_EXCLUDED = "excluded"

REASON_OFFICIAL_MISSING = "official-nav-missing"
REASON_ESTIMATE_MISSING = "estimate-missing"
REASON_OFFICIAL_NOT_POSITIVE = "official-nav-not-positive"

COVERAGE_BUCKET_EDGES = (0.0, 0.25, 0.5, 0.75)
COVERAGE_BUCKET_LABELS = ("0-25%", "25-50%", "50-75%", "75-100%")
UNKNOWN_LABEL = "unknown"

ERROR_QUANTILES = (50, 90, 95)
REPLAY_NAV_TOLERANCE = 1e-4

GROUP_KEYS = (
    "coverage",
    "data_quality",
    "fund_type",
    "holdings_scope",
    "holdings_quarter",
    "model_version",
    "fund_code",
    "market",
    "asset_type",
    "price_provider",
    "fx_provider",
)

SAMPLE_COLUMNS = (
    "run_id",
    "fund_code",
    "fund_type",
    "model_version",
    "created_at",
    "target_nav_date",
    "base_nav_date",
    "base_nav",
    "estimated_nav",
    "estimated_return",
    "official_nav",
    "official_nav_source",
    "error",
    "absolute_error",
    "relative_error",
    "coverage_ratio",
    "coverage_bucket",
    "data_quality",
    "quality_score",
    "holdings_scope",
    "holdings_quarter",
    "disclosure_date",
    "disclosure_date_estimated",
    "look_ahead_status",
    "holdings_pit_status",
    "strict_pit",
    "status",
    "state",
    "exclusion_reason",
    "market",
    "asset_type",
    "price_provider",
    "fx_provider",
    "stale_price_weight",
    "stale_fx_weight",
    "mapping_failure_weight",
)

STATUS_LABELS = {
    STATE_INCLUDED: "計入",
    STATE_PENDING: "待官方 NAV",
    STATE_EXCLUDED: "排除",
}

_STALE_PRICE_STATES = ("stale-price", "stale-base-price")
_STALE_FX_STATES = ("stale-fx",)
_MAPPING_FAILURE_STATES = ("unsupported-asset",)


# --------------------------------------------------------------------------- #
# 基本工具
# --------------------------------------------------------------------------- #
def _number(value: Any) -> float | None:
    """把數值轉成 float；bool／字串／None 一律視為缺值。"""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        result = float(value)
        if math.isnan(result) or math.isinf(result):
            return None
        return result
    return None


def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(value)


def _flag(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return False


def normalise_nav_date(value: Any) -> str | None:
    """把日期／時間字串正規化成 ``YYYY-MM-DD``。

    ``official_nav.nav_date`` 在本專案是 ``2026-11-25T00:00:00``；配對前必須
    先截成日期，且**只在讀取端**處理，不改資料。
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    if not text:
        return None
    candidate = text.replace("T", " ").split(" ")[0]
    try:
        return date.fromisoformat(candidate).isoformat()
    except ValueError:
        return None


def coverage_bucket(value: Any) -> str:
    """把 coverage_ratio 對應到固定桶；非數值／負值一律 ``unknown``。"""
    ratio = _number(value)
    if ratio is None or ratio < 0:
        return UNKNOWN_LABEL
    label = COVERAGE_BUCKET_LABELS[0]
    for index, edge in enumerate(COVERAGE_BUCKET_EDGES):
        if ratio >= edge:
            label = COVERAGE_BUCKET_LABELS[index]
    return label


def _quantile(values: Sequence[float], percentile: int) -> float | None:
    """線性內插分位數（idx = (m-1) * q / 100）。"""
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    position = (len(ordered) - 1) * (percentile / 100.0)
    low = int(math.floor(position))
    high = int(math.ceil(position))
    if low == high:
        return float(ordered[low])
    weight = position - low
    return float(ordered[low]) * (1.0 - weight) + float(ordered[high]) * weight


# --------------------------------------------------------------------------- #
# 樣本
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class EvaluationSample:
    """一筆「估算 vs 官方 NAV」的配對結果（31 欄，順序是契約）。"""

    run_id: str = ""
    fund_code: str = ""
    fund_type: str = ""
    model_version: str = ""
    created_at: str = ""
    target_nav_date: str = ""
    base_nav_date: str = ""
    base_nav: float | None = None
    estimated_nav: float | None = None
    estimated_return: float | None = None
    official_nav: float | None = None
    official_nav_source: str = ""
    coverage_ratio: float | None = None
    uncovered_weight: float | None = None
    data_quality: str = ""
    quality_score: float | None = None
    holdings_scope: str = ""
    holdings_quarter: str = ""
    disclosure_date: str = ""
    disclosure_date_estimated: bool = False
    look_ahead_status: str = ""
    holdings_pit_status: str = ""
    strict_pit: bool = False
    status: str = ""
    market: str = ""
    asset_type: str = ""
    price_provider: str = ""
    fx_provider: str = ""
    stale_price_weight: float | None = None
    stale_fx_weight: float | None = None
    mapping_failure_weight: float | None = None

    @property
    def state(self) -> str:
        if self.official_nav is None:
            return STATE_PENDING
        if self.estimated_nav is None:
            return STATE_EXCLUDED
        if _number(self.official_nav) is None:
            return STATE_EXCLUDED
        if float(self.official_nav) <= 0:
            return STATE_EXCLUDED
        return STATE_INCLUDED

    @property
    def exclusion_reason(self) -> str:
        state = self.state
        if state == STATE_PENDING:
            return REASON_OFFICIAL_MISSING
        if state == STATE_EXCLUDED:
            if self.estimated_nav is None:
                return REASON_ESTIMATE_MISSING
            return REASON_OFFICIAL_NOT_POSITIVE
        return ""

    @property
    def error(self) -> float | None:
        estimated = _number(self.estimated_nav)
        official = _number(self.official_nav)
        if estimated is None or official is None:
            return None
        return estimated - official

    @property
    def absolute_error(self) -> float | None:
        error = self.error
        return None if error is None else abs(error)

    @property
    def relative_error(self) -> float | None:
        error = self.error
        official = _number(self.official_nav)
        if error is None or official is None or official <= 0:
            return None
        return error / official


EMPTY_SAMPLE_FIELDS = tuple(
    name for name in EvaluationSample.__dataclass_fields__  # type: ignore[attr-defined]
)


# --------------------------------------------------------------------------- #
# 輸入快照事實
# --------------------------------------------------------------------------- #
def snapshot_facts(payload: Mapping[str, Any] | None) -> dict:
    """從一筆估算輸入快照取出可比較的事實（只讀，不補值）。"""
    facts = {
        "holdings_scope": "",
        "holdings_quarter": "",
        "disclosure_date": "",
        "disclosure_date_estimated": False,
        "market": "",
        "asset_type": "",
        "stale_price_weight": None,
        "stale_fx_weight": None,
        "mapping_failure_weight": None,
        "price_provider": "",
        "fx_provider": "",
    }
    if not isinstance(payload, Mapping):
        return facts

    holdings = payload.get("holdings")
    if isinstance(holdings, Mapping):
        facts["holdings_scope"] = _text(holdings.get("scope"))
        facts["holdings_quarter"] = _text(holdings.get("quarter"))
        facts["disclosure_date"] = _text(holdings.get("disclosure_date"))
        disclosed = holdings.get("disclosure_date_estimated")
        if disclosed is None:
            disclosed = holdings.get("estimated")
        facts["disclosure_date_estimated"] = _flag(disclosed)

    assets = payload.get("assets")
    best_weight = -1.0
    best_market = ""
    best_type = ""
    stale_price = 0.0
    stale_fx = 0.0
    mapping_failure = 0.0
    if isinstance(assets, Iterable):
        for asset in assets:
            if not isinstance(asset, Mapping):
                continue
            weight = _number(asset.get("weight"))
            if weight is None:
                continue
            if weight > best_weight:
                best_weight = weight
                best_market = _text(asset.get("market"))
                best_type = _text(asset.get("asset_type"))
            status = _text(asset.get("status"))
            if status in _STALE_PRICE_STATES:
                stale_price += weight
            elif status in _STALE_FX_STATES:
                stale_fx += weight
            elif status in _MAPPING_FAILURE_STATES:
                mapping_failure += weight
    facts["market"] = best_market
    facts["asset_type"] = best_type
    facts["stale_price_weight"] = stale_price if stale_price > 0 else None
    facts["stale_fx_weight"] = stale_fx if stale_fx > 0 else None
    facts["mapping_failure_weight"] = mapping_failure if mapping_failure > 0 else None

    providers = payload.get("providers")
    if isinstance(providers, Mapping):
        facts["price_provider"] = _text(providers.get("price"))
        facts["fx_provider"] = _text(providers.get("fx"))
    return facts


# --------------------------------------------------------------------------- #
# 建樣本與去重
# --------------------------------------------------------------------------- #
def _official_entry(
    official_nav: Mapping[Any, Any] | None,
    fund_code: str,
    target_nav_date: str,
) -> tuple[float | None, str]:
    if not isinstance(official_nav, Mapping):
        return None, ""
    entry = official_nav.get((fund_code, target_nav_date))
    if entry is None:
        return None, ""
    if isinstance(entry, (tuple, list)):
        nav = _number(entry[0]) if entry else None
        source = _text(entry[1]) if len(entry) > 1 else ""
        return nav, source
    return _number(entry), ""


def build_samples(
    runs: Iterable[Mapping[str, Any]],
    results: Mapping[str, Mapping[str, Any]] | Iterable[Mapping[str, Any]],
    official_nav: Mapping[Any, Any],
    inputs: Mapping[str, Mapping[str, Any]] | None = None,
    *,
    dedupe: str = "latest",
) -> list[EvaluationSample]:
    """把 runs／results／inputs 與官方 NAV 配對成樣本。

    只按 ``(fund_code, official_nav.nav_date)`` 精確配對；配不到就是 pending，
    不做 ``nav_on_or_before`` 之類的近似，也不插補。
    """
    if isinstance(results, Mapping):
        results_by_id = dict(results)
    else:
        results_by_id = {
            _text(item.get("run_id")): item for item in results if item is not None}
    inputs_by_id = dict(inputs or {}) if isinstance(inputs, Mapping) else {}

    samples: list[EvaluationSample] = []
    for run in runs:
        if not isinstance(run, Mapping):
            continue
        run_id = _text(run.get("run_id"))
        result = results_by_id.get(run_id) or {}
        payload = inputs_by_id.get(run_id) or {}
        facts = snapshot_facts(payload)
        fund_code = _text(run.get("fund_code"))
        target = normalise_nav_date(run.get("target_nav_date")) or ""
        official, source = _official_entry(official_nav, fund_code, target)
        samples.append(EvaluationSample(
            run_id=run_id,
            fund_code=fund_code,
            fund_type=_text(run.get("fund_type")),
            model_version=_text(run.get("model_version")),
            created_at=_text(run.get("created_at")),
            target_nav_date=target,
            base_nav_date=_text(run.get("base_nav_date")),
            base_nav=_number(result.get("base_nav")),
            estimated_nav=_number(result.get("estimated_nav")),
            estimated_return=_number(result.get("estimated_return")),
            official_nav=official,
            official_nav_source=source,
            coverage_ratio=_number(result.get("coverage_ratio")),
            uncovered_weight=_number(result.get("uncovered_weight")),
            data_quality=_text(result.get("data_quality")),
            quality_score=_number(result.get("quality_score")),
            holdings_scope=facts["holdings_scope"] or _text(run.get("holdings_scope")),
            holdings_quarter=facts["holdings_quarter"] or _text(run.get("holdings_quarter")),
            disclosure_date=facts["disclosure_date"],
            disclosure_date_estimated=bool(facts["disclosure_date_estimated"]),
            look_ahead_status=_text(run.get("look_ahead_status")),
            holdings_pit_status=_text(run.get("holdings_pit_status")),
            strict_pit=_flag(run.get("strict_pit")),
            status=_text(result.get("status")),
            market=facts["market"],
            asset_type=facts["asset_type"],
            price_provider=facts["price_provider"],
            fx_provider=facts["fx_provider"],
            stale_price_weight=facts["stale_price_weight"],
            stale_fx_weight=facts["stale_fx_weight"],
            mapping_failure_weight=facts["mapping_failure_weight"],
        ))
    samples.sort(key=lambda item: (
        item.target_nav_date or "", item.fund_code, item.run_id))
    kept, _collapsed = deduplicate(samples, dedupe)
    return kept


def deduplicate(
    samples: Sequence[EvaluationSample],
    policy: str = "latest",
) -> tuple[list[EvaluationSample], int]:
    """同一個 ``(fund_code, target_nav_date)`` 只留一筆。

    ``latest``：保留 ``(created_at, run_id)`` 最大者；``none``：不折疊。
    回傳 ``(保留樣本, 被折疊筆數)``，保留樣本維持原順序。
    """
    if policy not in ("latest", "none"):
        raise ValueError(f"未知的去重策略：{policy}（可用：latest、none）")
    if policy == "none":
        return list(samples), 0
    best: dict[tuple[str, str], EvaluationSample] = {}
    for sample in samples:
        key = (sample.fund_code, sample.target_nav_date)
        current = best.get(key)
        if current is None or (sample.created_at, sample.run_id) > (
                current.created_at, current.run_id):
            best[key] = sample
    keep_ids = {id(item) for item in best.values()}
    kept = [item for item in samples if id(item) in keep_ids]
    return kept, len(samples) - len(kept)


# --------------------------------------------------------------------------- #
# 統計
# --------------------------------------------------------------------------- #
def _empty_metrics(total: int = 0) -> dict:
    return {
        "n": 0,
        "pending": 0,
        "excluded": 0,
        "total": total,
        "mae": None,
        "rmse": None,
        "mean_error": None,
        "max_abs_error": None,
        "mape": None,
        "absolute_error_quantiles": {},
        "relative_error_quantiles": {},
        "mean_coverage": None,
        "median_coverage": None,
        "zero_return_count": 0,
        "first_target_date": None,
        "last_target_date": None,
    }


def compute_error_metrics(samples: Iterable[EvaluationSample]) -> dict:
    """回傳固定 16 鍵的誤差統計；``n == 0`` 時統計鍵一律 ``None``。"""
    items = list(samples)
    metrics = _empty_metrics(len(items))
    included = [item for item in items if item.state == STATE_INCLUDED]
    metrics["n"] = len(included)
    metrics["pending"] = sum(1 for item in items if item.state == STATE_PENDING)
    metrics["excluded"] = sum(1 for item in items if item.state == STATE_EXCLUDED)

    dates = [item.target_nav_date for item in items if item.target_nav_date]
    if dates:
        metrics["first_target_date"] = min(dates)
        metrics["last_target_date"] = max(dates)

    coverages = [item.coverage_ratio for item in items
                 if item.coverage_ratio is not None]
    if coverages:
        ordered = sorted(coverages)
        metrics["mean_coverage"] = sum(ordered) / len(ordered)
        metrics["median_coverage"] = _quantile(ordered, 50)

    metrics["zero_return_count"] = sum(
        1 for item in included
        if item.base_nav is not None and item.estimated_nav is not None
        and abs(item.estimated_nav - item.base_nav) <= 1e-9)

    if not included:
        return metrics

    errors = [item.error for item in included if item.error is not None]
    absolute = [abs(value) for value in errors]
    metrics["mae"] = sum(absolute) / len(absolute) if absolute else None
    metrics["rmse"] = (
        math.sqrt(sum(value * value for value in errors) / len(errors))
        if errors else None)
    metrics["mean_error"] = sum(errors) / len(errors) if errors else None
    metrics["max_abs_error"] = max(absolute) if absolute else None

    relatives = [item.relative_error for item in included
                 if item.relative_error is not None]
    metrics["mape"] = (
        100.0 * sum(abs(value) for value in relatives) / len(relatives)
        if relatives else None)

    if absolute:
        metrics["absolute_error_quantiles"] = {
            quantile: _quantile(absolute, quantile) for quantile in ERROR_QUANTILES}
    if relatives:
        percentages = [abs(value) * 100.0 for value in relatives]
        metrics["relative_error_quantiles"] = {
            quantile: _quantile(percentages, quantile) for quantile in ERROR_QUANTILES}
    return metrics


def _bucket_key(sample: EvaluationSample, by: str) -> str:
    if by == "coverage":
        return coverage_bucket(sample.coverage_ratio)
    value = getattr(sample, by, "")
    text = _text(value).strip()
    return text or UNKNOWN_LABEL


def group_error_metrics(
    samples: Iterable[EvaluationSample],
    by: str,
) -> dict[str, dict]:
    """依 ``GROUP_KEYS`` 其中一個維度分組；缺值歸 ``unknown``，不丟樣本。"""
    if by not in GROUP_KEYS:
        raise ValueError(f"未知的分組維度：{by}（可用：{', '.join(GROUP_KEYS)}）")
    buckets: dict[str, list[EvaluationSample]] = {}
    for sample in samples:
        buckets.setdefault(_bucket_key(sample, by), []).append(sample)
    names = sorted(name for name in buckets if name != UNKNOWN_LABEL)
    if UNKNOWN_LABEL in buckets:
        names.append(UNKNOWN_LABEL)
    return {name: compute_error_metrics(buckets[name]) for name in names}


def compare_model_versions(samples: Iterable[EvaluationSample]) -> dict:
    """依模型版本比較；共同目標日只算「至少兩個版本都有 included」的日期。"""
    items = list(samples)
    grouped: dict[str, list[EvaluationSample]] = {}
    for sample in items:
        grouped.setdefault(sample.model_version or UNKNOWN_LABEL, []).append(sample)
    versions = [
        {"model_version": version,
         "metrics": compute_error_metrics(grouped[version])}
        for version in sorted(grouped)
    ]

    included_dates: dict[str, set[str]] = {}
    for sample in items:
        if sample.state != STATE_INCLUDED:
            continue
        included_dates.setdefault(sample.target_nav_date, set()).add(
            sample.model_version or UNKNOWN_LABEL)
    common = sorted(day for day, versions_on_day in included_dates.items()
                    if day and len(versions_on_day) >= 2)
    return {"versions": versions, "common_target_dates": common}


# --------------------------------------------------------------------------- #
# 重放
# --------------------------------------------------------------------------- #
def _replay_result(status: str, reason: str, **extra: Any) -> dict:
    result = {
        "status": status,
        "reason": reason,
        "estimated_nav": None,
        "stored_nav": None,
        "difference": None,
        "within_tolerance": None,
        "assets_used": 0,
        "base_nav": None,
    }
    result.update(extra)
    return result


def replay_estimate(
    inputs: Mapping[str, Any] | None,
    *,
    stored_nav: float | None = None,
) -> dict:
    """用保存的輸入快照重算一次估算 NAV（不連網、不用今日價格）。"""
    payload = inputs if isinstance(inputs, Mapping) else {}
    base_nav = _number(payload.get("base_nav"))
    stored = _number(stored_nav)
    if base_nav is None:
        return _replay_result("not-replayable", "snapshot-has-no-base-nav",
                              stored_nav=stored)

    assets = payload.get("assets")
    contribution = 0.0
    used = 0
    if isinstance(assets, Iterable):
        for asset in assets:
            if not isinstance(asset, Mapping):
                continue
            weight = _number(asset.get("weight"))
            value = _number(asset.get("return_cny"))
            if weight is None or value is None:
                continue
            contribution += weight * value
            used += 1
    if used == 0:
        return _replay_result("not-replayable", "snapshot-has-no-valued-assets",
                              stored_nav=stored, base_nav=base_nav)

    estimated = base_nav * (1.0 + contribution)
    difference = None
    within = None
    if stored is not None:
        difference = stored - estimated
        within = abs(difference) <= REPLAY_NAV_TOLERANCE
    return _replay_result(
        "ok",
        "",
        estimated_nav=estimated,
        stored_nav=stored,
        difference=difference,
        within_tolerance=within,
        assets_used=used,
        base_nav=base_nav,
    )


# --------------------------------------------------------------------------- #
# 報表
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class EvaluationReport:
    evaluation_version: str
    fund_code: str
    dedupe: str
    samples: tuple[EvaluationSample, ...]
    metrics: dict
    groups: dict
    versions: dict
    replay: dict
    total_runs: int
    duplicates_collapsed: int
    official_nav_sources: tuple[str, ...] = field(default=())


DEFAULT_REPLAY_SUMMARY = {
    "ok": 0,
    "not_replayable": 0,
    "mismatch": 0,
    "max_difference": None,
}


def build_report(
    samples: Sequence[EvaluationSample],
    *,
    fund_code: str = "",
    dedupe: str = "latest",
    total_runs: int = 0,
    duplicates_collapsed: int = 0,
    official_nav_sources: Sequence[str] = (),
    replay: Mapping[str, Any] | None = None,
) -> EvaluationReport:
    items = tuple(samples)
    summary = dict(DEFAULT_REPLAY_SUMMARY)
    if replay:
        summary.update(replay)
    sources = tuple(sorted({str(item) for item in official_nav_sources if item}))
    return EvaluationReport(
        evaluation_version=EVALUATION_VERSION,
        fund_code=fund_code or "",
        dedupe=dedupe,
        samples=items,
        metrics=compute_error_metrics(items),
        groups={by: group_error_metrics(items, by) for by in GROUP_KEYS},
        versions=compare_model_versions(items),
        replay=summary,
        total_runs=total_runs or (len(items) + duplicates_collapsed),
        duplicates_collapsed=duplicates_collapsed,
        official_nav_sources=sources,
    )


def sample_records(samples: Iterable[EvaluationSample]) -> list[dict]:
    """把樣本攤成 CSV／JSON 用的紀錄，鍵順序等於 ``SAMPLE_COLUMNS``。"""
    records: list[dict] = []
    for sample in samples:
        values = {
            "run_id": sample.run_id,
            "fund_code": sample.fund_code,
            "fund_type": sample.fund_type,
            "model_version": sample.model_version,
            "created_at": sample.created_at,
            "target_nav_date": sample.target_nav_date,
            "base_nav_date": sample.base_nav_date,
            "base_nav": sample.base_nav,
            "estimated_nav": sample.estimated_nav,
            "estimated_return": sample.estimated_return,
            "official_nav": sample.official_nav,
            "official_nav_source": sample.official_nav_source,
            "error": sample.error,
            "absolute_error": sample.absolute_error,
            "relative_error": sample.relative_error,
            "coverage_ratio": sample.coverage_ratio,
            "coverage_bucket": coverage_bucket(sample.coverage_ratio),
            "data_quality": sample.data_quality,
            "quality_score": sample.quality_score,
            "holdings_scope": sample.holdings_scope,
            "holdings_quarter": sample.holdings_quarter,
            "disclosure_date": sample.disclosure_date,
            "disclosure_date_estimated": sample.disclosure_date_estimated,
            "look_ahead_status": sample.look_ahead_status,
            "holdings_pit_status": sample.holdings_pit_status,
            "strict_pit": sample.strict_pit,
            "status": sample.status,
            "state": sample.state,
            "exclusion_reason": sample.exclusion_reason,
            "market": sample.market,
            "asset_type": sample.asset_type,
            "price_provider": sample.price_provider,
            "fx_provider": sample.fx_provider,
            "stale_price_weight": sample.stale_price_weight,
            "stale_fx_weight": sample.stale_fx_weight,
            "mapping_failure_weight": sample.mapping_failure_weight,
        }
        records.append({column: values[column] for column in SAMPLE_COLUMNS})
    return records


__all__ = [
    "COVERAGE_BUCKET_EDGES",
    "COVERAGE_BUCKET_LABELS",
    "ERROR_QUANTILES",
    "EVALUATION_VERSION",
    "GROUP_KEYS",
    "REASON_ESTIMATE_MISSING",
    "REASON_OFFICIAL_MISSING",
    "REASON_OFFICIAL_NOT_POSITIVE",
    "REPLAY_NAV_TOLERANCE",
    "SAMPLE_COLUMNS",
    "STATE_EXCLUDED",
    "STATE_INCLUDED",
    "STATE_PENDING",
    "STATUS_LABELS",
    "UNKNOWN_LABEL",
    "EvaluationReport",
    "EvaluationSample",
    "build_report",
    "build_samples",
    "compare_model_versions",
    "compute_error_metrics",
    "coverage_bucket",
    "deduplicate",
    "group_error_metrics",
    "normalise_nav_date",
    "replay_estimate",
    "sample_records",
    "snapshot_facts",
]
