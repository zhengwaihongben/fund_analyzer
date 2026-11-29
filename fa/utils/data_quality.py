# -*- coding: utf-8 -*-
"""Data quality grading for V2 estimates.

V2 keeps two separate questions apart:

* **Coverage Ratio** — how much of the fund do we have usable data for?
* **Data Quality** — how reliable is that data?

A stale price may still be used (policy B), but the estimate's quality grade
drops and the affected weight is recorded, so a 46 %-coverage estimate built on
week-old prices can never look like a fresh full-coverage one.

QDII-D3 adds the *policy* layer: five grades (``high``/``medium``/``low``/
``unusable``/``unknown``), six auditable quality dimensions, a fixed vocabulary
of blocking reasons and one :func:`output_policy` that tells every caller what
may be shown.  The legacy D2 score path lives on in :func:`assess_quality` and
:meth:`QualityGrade.from_score` so old callers keep working unchanged.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Iterable

from fa.models.return_result import ReturnStatus, USABLE_STALE_STATUSES


class QualityGrade(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    UNUSABLE = "unusable"
    UNKNOWN = "unknown"

    @classmethod
    def from_score(cls, score: float) -> "QualityGrade":
        """Deprecated (QDII-D3 D3-01): the legacy D2 score→grade mapping.

        Kept only so existing callers and tests keep their behaviour; new
        callers use :func:`grade_for`, which derives the grade from evidence
        (dimension statuses + blocking reasons) instead of a single number.
        """
        if score >= 85.0:
            return cls.HIGH
        if score >= 60.0:
            return cls.MEDIUM
        return cls.LOW

    @property
    def is_usable(self) -> bool:
        """low 仍可顯示（加警告）；unusable／unknown 不可宣稱可信。"""
        return self in (QualityGrade.HIGH, QualityGrade.MEDIUM, QualityGrade.LOW)


#: The six auditable slices every QDII estimate must report (QDII-D3 D3-01).
QUALITY_DIMENSIONS: tuple[str, ...] = (
    "holdings", "price", "fx", "mapping", "pit", "valuation")
QUALITY_DIMENSION_LABELS: dict[str, str] = {
    "holdings": "持倉", "price": "價格", "fx": "匯率",
    "mapping": "對應", "pit": "時點", "valuation": "估值範圍",
}
DIMENSION_OK = "ok"
DIMENSION_WARN = "warn"
DIMENSION_FAIL = "fail"
DIMENSION_UNKNOWN = "unknown"
DIMENSION_STATUSES: tuple[str, ...] = (
    DIMENSION_OK, DIMENSION_WARN, DIMENSION_FAIL, DIMENSION_UNKNOWN)


@dataclass(frozen=True)
class QualityDimension:
    """One auditable slice of the quality report (D3-01)."""

    name: str
    status: str = DIMENSION_UNKNOWN
    coverage: float | None = None
    detail: str = ""

    def __post_init__(self) -> None:
        if self.name not in QUALITY_DIMENSIONS:
            raise ValueError(f"未知品質維度：{self.name}")
        if self.status not in DIMENSION_STATUSES:
            raise ValueError(f"未知維度狀態：{self.status}")

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "status": self.status,
                "coverage": self.coverage, "detail": self.detail}


# --------------------------------------------------------------------------- #
# Thresholds and blocking-reason vocabulary (QDII-D3 D3-02)
#
# 全部是「預設值，待 QDII-D4 以歷史樣本校準」：規格 §5 行 508 明言門檻需先用
# 歷史樣本校準，這裡的 0.10／0.50 只是可稽核的起點，不是實證最佳值，banner
# 與文件都不得宣稱它們是。
# --------------------------------------------------------------------------- #

#: 低於此覆蓋率即不可產生點估計（與 valuation 層同一個數字，見 D3-02 驗收）。
#: 預設值，待 QDII-D4 以歷史樣本校準；必須等於
#: ``fa.models.return_result.MIN_VALUATION_COVERAGE_FOR_POINT_ESTIMATE``（測試釘住，
#: 不 import 該常數以免 ``utils`` 反向依賴 ``models``）。
QUALITY_UNUSABLE_VALUATION_COVERAGE = 0.10
#: 預設值，待 QDII-D4 以歷史樣本校準。
QUALITY_LOW_HOLDINGS_COVERAGE = 0.50
#: 預設值，待 QDII-D4 以歷史樣本校準。
QUALITY_LOW_VALUATION_COVERAGE = 0.50
#: 預設值，待 QDII-D4 以歷史樣本校準。
QUALITY_LOW_PRICE_COVERAGE = 0.50
#: 預設值，待 QDII-D4 以歷史樣本校準。
QUALITY_LOW_FX_COVERAGE = 0.50
#: 與 portfolio_valuation.py 的 uncovered>0.001 對齊；預設值，待 QDII-D4 以歷史樣本校準。
QUALITY_UNCOVERED_THRESHOLD = 0.001

BLOCKING_NO_USABLE_HOLDINGS = "no-usable-holdings"
BLOCKING_VALUATION_BELOW_FLOOR = "valuation-coverage-below-floor"
BLOCKING_PIT_UNSAFE = "pit-unsafe"
BLOCKING_HOLDINGS_LOW = "holdings-coverage-low"
BLOCKING_VALUATION_LOW = "valuation-coverage-low"
BLOCKING_PRICE_LOW = "price-coverage-low"
BLOCKING_FX_LOW = "fx-coverage-low"
BLOCKING_SCOPE_PARTIAL = "holdings-scope-partial"
BLOCKING_DISCLOSURE_ESTIMATED = "disclosure-date-estimated"
BLOCKING_DISCLOSURE_UNKNOWN = "disclosure-date-unknown"
BLOCKING_MAPPING_UNRESOLVED = "mapping-unresolved"
BLOCKING_ASSET_TYPE_UNKNOWN = "mapping-asset-type-unknown"
#: 已識別、但政策表明定不建模的類型（QDII-D5-09）。與 unknown 分開：前者是
#: 「知道它是什麼，但沒有估值模型」，後者是「還不知道它是什麼」。
BLOCKING_ASSET_TYPE_DEFERRED = "mapping-asset-type-deferred"
#: 政策表中不進 coverage 的類型（unknown 另行計數）。
DEFERRED_ASSET_TYPES: tuple[str, ...] = (
    "money_market", "bond", "fund", "derivative", "other")
BLOCKING_PRICE_STALE = "price-stale"
BLOCKING_FX_STALE = "fx-stale"
BLOCKING_BASE_NAV_STALE = "base-nav-stale"
BLOCKING_PROVIDER_DEGRADED = "provider-degraded"
BLOCKING_ASSUMED_FX = "assumed-fx-rate"
BLOCKING_CALENDAR_FALLBACK = "calendar-fallback"
BLOCKING_UNCOVERED_WEIGHT = "uncovered-weight"

UNUSABLE_BLOCKING_REASONS: tuple[str, ...] = (
    BLOCKING_NO_USABLE_HOLDINGS, BLOCKING_VALUATION_BELOW_FLOOR, BLOCKING_PIT_UNSAFE,
)
LOW_BLOCKING_REASONS: tuple[str, ...] = (
    BLOCKING_HOLDINGS_LOW, BLOCKING_VALUATION_LOW, BLOCKING_PRICE_LOW, BLOCKING_FX_LOW,
)
WARN_BLOCKING_REASONS: tuple[str, ...] = (
    BLOCKING_PRICE_STALE, BLOCKING_FX_STALE, BLOCKING_SCOPE_PARTIAL,
    BLOCKING_DISCLOSURE_ESTIMATED, BLOCKING_DISCLOSURE_UNKNOWN,
    BLOCKING_MAPPING_UNRESOLVED, BLOCKING_ASSET_TYPE_UNKNOWN,
    BLOCKING_ASSET_TYPE_DEFERRED,
    BLOCKING_BASE_NAV_STALE, BLOCKING_PROVIDER_DEGRADED, BLOCKING_ASSUMED_FX,
    BLOCKING_CALENDAR_FALLBACK, BLOCKING_UNCOVERED_WEIGHT,
)
#: 唯一權威順序：unusable → low → warn；GUI／報告／測試都依此順序列出。
QUALITY_BLOCKING_REASONS: tuple[str, ...] = (
    UNUSABLE_BLOCKING_REASONS + LOW_BLOCKING_REASONS + WARN_BLOCKING_REASONS
)
QUALITY_BLOCKING_LABELS: dict[str, str] = {
    BLOCKING_NO_USABLE_HOLDINGS: "沒有可用的持倉權重",
    BLOCKING_VALUATION_BELOW_FLOOR: "可估值覆蓋率低於 10% 下限",
    BLOCKING_PIT_UNSAFE: "時點不安全（決策時點前資料尚不可得）",
    BLOCKING_HOLDINGS_LOW: "持倉覆蓋率低於 50%",
    BLOCKING_VALUATION_LOW: "可估值覆蓋率低於 50%",
    BLOCKING_PRICE_LOW: "有效價格覆蓋率低於 50%",
    BLOCKING_FX_LOW: "有效匯率覆蓋率低於 50%",
    BLOCKING_SCOPE_PARTIAL: "持倉僅部分揭露（口徑不是完整組合）",
    BLOCKING_DISCLOSURE_ESTIMATED: "披露日為推算值",
    BLOCKING_DISCLOSURE_UNKNOWN: "披露日可信度未知",
    BLOCKING_MAPPING_UNRESOLVED: "部分資產無法對應（ticker／幣別／市場）",
    BLOCKING_ASSET_TYPE_UNKNOWN: "部分資產類型未確認",
    BLOCKING_ASSET_TYPE_DEFERRED: "部分資產類型已識別但未建模（保留權重、不估值）",
    BLOCKING_PRICE_STALE: "部分價格為過期報價",
    BLOCKING_FX_STALE: "部分匯率為過期報價",
    BLOCKING_BASE_NAV_STALE: "基準 NAV 不是目標日前最後一個交易日",
    BLOCKING_PROVIDER_DEGRADED: "價格／匯率來源健康狀態降級",
    BLOCKING_ASSUMED_FX: "部分權重使用假設匯率",
    BLOCKING_CALENDAR_FALLBACK: "交易日曆退回週末規則",
    BLOCKING_UNCOVERED_WEIGHT: "仍有未覆蓋權重未估算",
}

#: 估算品質等級的中文標籤（GUI 與 Markdown 報告共用語意；history 的
#: ``partial``／``ok`` 由 ``fa.gui.formatting`` 另外容忍，不在此表）。
QUALITY_GRADE_LABELS: dict[str, str] = {
    "high": "高", "medium": "中等", "low": "偏低",
    "unusable": "不可用", "unknown": "未知",
}


# --------------------------------------------------------------------------- #
# Output policy (QDII-D3 D3-03)
# --------------------------------------------------------------------------- #

QUALITY_EMPHASIS: tuple[str, ...] = ("normal", "muted", "suppressed")

_POLICY_TEXT: dict[QualityGrade, tuple[bool, str, str]] = {
    QualityGrade.HIGH:     (True,  "normal",
                            "品質良好：持倉、價格、匯率覆蓋與時點均可信"),
    QualityGrade.MEDIUM:   (True,  "normal",
                            "部分可信：已估值的部分可信，未覆蓋部分未估算（不是 0% 報酬）"),
    QualityGrade.LOW:      (True,  "muted",
                            "低度可信：覆蓋不足或關鍵來源不確定，數字僅供參考，不是完整估算"),
    QualityGrade.UNUSABLE: (False, "suppressed",
                            "不可用：資料不足以產生可信的點估計，只顯示原因與缺口"),
    QualityGrade.UNKNOWN:  (True,  "muted",
                            "品質未知：缺少可判定的品質證據，不代表高品質"),
}


@dataclass(frozen=True)
class QualityPolicy:
    """What a caller may DO with the estimate, given its grade (D3-03)."""

    grade: QualityGrade
    show_point_estimate: bool
    emphasis: str
    banner: str
    blocking_reasons: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.emphasis not in QUALITY_EMPHASIS:
            raise ValueError(f"未知強調等級：{self.emphasis}")

    def to_dict(self) -> dict[str, Any]:
        return {"grade": self.grade.value,
                "show_point_estimate": self.show_point_estimate,
                "emphasis": self.emphasis,
                "banner": self.banner,
                "blocking_reasons": list(self.blocking_reasons)}


def grade_for(dimensions: Iterable[QualityDimension],
              blocking_reasons: Iterable[str]) -> QualityGrade:
    """Policy-driven grade: unusable > low > medium > high (D3-03)."""
    codes = set(blocking_reasons)
    if codes & set(UNUSABLE_BLOCKING_REASONS):
        return QualityGrade.UNUSABLE
    if codes & set(LOW_BLOCKING_REASONS):
        return QualityGrade.LOW
    dims = list(dimensions)
    statuses = {item.status for item in dims}
    if DIMENSION_FAIL in statuses:      # fail 必伴隨 code；若無，保守降級
        return QualityGrade.LOW
    if codes or DIMENSION_WARN in statuses or not dims:
        return QualityGrade.MEDIUM
    return QualityGrade.HIGH


def output_policy(report: "QualityReport") -> QualityPolicy:
    """Map a report to its display policy; the single source of truth."""
    show, emphasis, banner = _POLICY_TEXT[report.grade]
    return QualityPolicy(report.grade, show, emphasis, banner,
                         tuple(report.blocking_reasons))


#: Statuses that make an asset unusable rather than merely less reliable.
HARD_FAILURES = frozenset(
    {
        ReturnStatus.MISSING_PRICE,
        ReturnStatus.MISSING_TARGET_PRICE,
        ReturnStatus.MISSING_BASE_PRICE,
        ReturnStatus.MISSING_CURRENCY,
        ReturnStatus.CURRENCY_MISMATCH,
        ReturnStatus.MISSING_FX,
        ReturnStatus.UNSUPPORTED_ASSET,
        ReturnStatus.INVALID_INPUT,
    }
)

#: Statuses that keep the asset but lower confidence.
SOFT_WARNINGS = USABLE_STALE_STATUSES


@dataclass
class QualityReport:
    grade: QualityGrade = QualityGrade.UNKNOWN
    score: float = 0.0
    coverage_ratio: float = 0.0
    stale_weight: float = 0.0
    excluded_weight: float = 0.0
    assumption_weight: float = 0.0
    calendar_fallback: bool = False
    reasons: list[str] = field(default_factory=list)
    dimensions: list[QualityDimension] = field(default_factory=list)
    blocking_reasons: list[str] = field(default_factory=list)

    def dimension(self, name: str) -> QualityDimension | None:
        for item in self.dimensions:
            if item.name == name:
                return item
        return None

    @property
    def policy(self) -> QualityPolicy:
        return output_policy(self)

    def to_dict(self) -> dict[str, Any]:
        return {
            "grade": self.grade.value,
            "score": round(self.score, 2),
            "coverage_ratio": self.coverage_ratio,
            "stale_weight": self.stale_weight,
            "excluded_weight": self.excluded_weight,
            "assumption_weight": self.assumption_weight,
            "calendar_fallback": self.calendar_fallback,
            "reasons": list(self.reasons),
            "dimensions": [item.to_dict() for item in self.dimensions],
            "blocking_reasons": list(self.blocking_reasons),
            "policy": self.policy.to_dict(),
        }


def _scored_report(
    results: Iterable[Any],
    *,
    disclosure_date_estimated: bool = False,
    base_nav_fresh: bool = True,
    calendar_fallback: bool = False,
) -> QualityReport:
    """D2 scoring, unchanged (D3-06). Returns a report without dimensions."""
    score = 100.0
    stale_weight = 0.0
    excluded_weight = 0.0
    assumption_weight = 0.0
    covered_weight = 0.0
    reasons: list[str] = []

    for item in results:
        status = item.status if hasattr(item, "status") else item.get("status")
        weight = float(
            (item.weight if hasattr(item, "weight") else item.get("weight", 0.0)) or 0.0
        )
        try:
            status = ReturnStatus(status)
        except ValueError:
            status = ReturnStatus.UNSUPPORTED_ASSET
        usable = getattr(item, "is_usable", None)
        if usable is None:
            usable = status.is_usable
        if not usable:
            excluded_weight += weight
        elif status in SOFT_WARNINGS:
            covered_weight += weight
            stale_weight += weight
        else:
            covered_weight += weight
        extra = getattr(item, "extra", None) or (
            item.get("extra") if isinstance(item, dict) else None
        ) or {}
        if str(extra.get("rate_source", "")).lower() == "assumption":
            assumption_weight += weight

    if stale_weight > 0:
        score -= min(30.0, stale_weight * 100.0 * 0.5)
        reasons.append(f"輕微過期價格影響 {stale_weight * 100:.1f}% 的權重")
    if excluded_weight > 0:
        score -= min(40.0, excluded_weight * 100.0)
        reasons.append(f"{excluded_weight * 100:.1f}% 的權重因資料不足被排除")
    coverage = max(0.0, min(1.0, covered_weight))
    if coverage < 1.0:
        score -= (1.0 - coverage) * 40.0
        reasons.append(f"持倉覆蓋率僅 {coverage * 100:.1f}%")
    if disclosure_date_estimated:
        score -= 5.0
        reasons.append("持倉披露日為推算值")
    if not base_nav_fresh:
        score -= 10.0
        reasons.append("基準 NAV 並非目標日前最後一個交易日")
    if assumption_weight > 0:
        score -= min(15.0, assumption_weight * 100.0 * 0.3)
        reasons.append(f"{assumption_weight * 100:.1f}% 的權重使用假設利率")
    if calendar_fallback:
        score -= 5.0
        reasons.append("部分市場沒有假期表，交易日曆退回週末規則")

    score = max(0.0, min(100.0, score))
    return QualityReport(
        grade=QualityGrade.from_score(score),
        score=score,
        coverage_ratio=coverage,
        stale_weight=stale_weight,
        excluded_weight=excluded_weight,
        assumption_weight=assumption_weight,
        calendar_fallback=calendar_fallback,
        reasons=reasons,
    )


def assess_quality(
    results: Iterable[Any],
    *,
    disclosure_date_estimated: bool = False,
    base_nav_fresh: bool = True,
    calendar_fallback: bool = False,
) -> QualityReport:
    """Deprecated D2 entry point; kept byte-for-byte compatible (D3-06).

    New callers use :func:`fa.data.quality_policy.assess_qdii_quality`, which
    additionally returns dimensions, blocking reasons and a policy.
    """
    return _scored_report(
        results,
        disclosure_date_estimated=disclosure_date_estimated,
        base_nav_fresh=base_nav_fresh,
        calendar_fallback=calendar_fallback,
    )
