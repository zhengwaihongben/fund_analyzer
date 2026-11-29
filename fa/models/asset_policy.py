# -*- coding: utf-8 -*-
"""Asset-class valuation policy table (QDII-D5).

The proposal (§8 QDII-D5) requires every asset class to declare its valuation
source, price/income fields, currency and valuation-time rules *before* it is
allowed into coverage: "不能只為提高 coverage 而將未知資產套用股票模型"
(§8, 739-756).  This module is that declaration and nothing else - data plus
pure lookups - so the estimator, the quality layer and the acceptance checks
read one definition instead of repeating literals.

Adding a class to coverage is a two-step change:

1. give it a row here with ``coverage_eligible=True`` and a valuation model;
2. register a return calculator in :mod:`fa.analysis.returns`.

``validate_policy_table()`` and ``tests/test_asset_policy.py`` keep the two in
sync.  A type can never be valued silently.
"""
from __future__ import annotations

from dataclasses import dataclass

from fa.models.asset import AssetType

#: Valuation models.  ``deferred`` means "identified, documented, not valued".
MODEL_PRICE_RATIO = "price-ratio"
MODEL_TOTAL_RETURN_PRICE = "total-return-price"
MODEL_NAV_RATIO = "nav-ratio"
MODEL_FIXED_RATE = "fixed-rate"
MODEL_DEFERRED = "deferred"

VALUATION_MODELS = (
    MODEL_PRICE_RATIO,
    MODEL_TOTAL_RETURN_PRICE,
    MODEL_NAV_RATIO,
    MODEL_FIXED_RATE,
    MODEL_DEFERRED,
)

#: Machine-readable reasons for staying outside coverage (closed set).
REASON_TOTAL_RETURN_REQUIRED = "total-return-required"
REASON_PROVIDER_CAPABILITY_MISSING = "provider-capability-missing"
REASON_MISSING_COUPON_FIELDS = "missing-coupon-fields"
REASON_NO_NAV_PROVIDER = "no-nav-provider"
REASON_REQUIRES_CONTRACT_TERMS = "requires-contract-terms"
REASON_NO_VALUATION_MODEL = "no-valuation-model"
REASON_TYPE_UNCONFIRMED = "asset-type-unconfirmed"

DEFERRED_REASONS = (
    REASON_TOTAL_RETURN_REQUIRED,
    REASON_PROVIDER_CAPABILITY_MISSING,
    REASON_MISSING_COUPON_FIELDS,
    REASON_NO_NAV_PROVIDER,
    REASON_REQUIRES_CONTRACT_TERMS,
    REASON_NO_VALUATION_MODEL,
    REASON_TYPE_UNCONFIRMED,
)

#: Price/income fields a policy may reference.  Kept closed so a typo like
#: ``"adjclose"`` fails validation instead of silently never matching.
PRICE_FIELD_TOKENS = (
    "close",
    "adj_close",
    "nav",
    "annual_rate",
    "clean_price",
    "accrued_interest",
    "coupon_rate",
)


@dataclass(frozen=True)
class AssetClassPolicy:
    """One asset class: how it is valued, or why it is not."""

    asset_type: AssetType
    valuation_model: str
    price_fields: tuple[str, ...]
    currency_rule: str
    valuation_time_rule: str
    coverage_eligible: bool
    requires_total_return: bool = False
    deferred_reason: str = ""
    basis: str = ""

    @property
    def deferred(self) -> bool:
        return not self.coverage_eligible


#: The table.  Every ``AssetType`` member appears exactly once.
ASSET_CLASS_POLICIES: dict[AssetType, AssetClassPolicy] = {
    policy.asset_type: policy
    for policy in (
        AssetClassPolicy(
            asset_type=AssetType.EQUITY,
            valuation_model=MODEL_PRICE_RATIO,
            price_fields=("adj_close", "close"),
            currency_rule="以持倉宣告幣種為準；行情幣種與宣告不一致時拒絕換算（resolve_currency）",
            valuation_time_rule="基準日與目標日各自市場交易日曆的最後收盤價；盤中價不參與",
            coverage_eligible=True,
            basis="§2.4／§7.1 Equity；現行 EquityReturnCalculator",
        ),
        AssetClassPolicy(
            asset_type=AssetType.EQUITY_ETF,
            valuation_model=MODEL_PRICE_RATIO,
            price_fields=("adj_close", "close"),
            currency_rule="同 equity；未宣告幣種時採用行情幣種；交易所取 asset.exchange／market／行情 market",
            valuation_time_rule="同 equity；未識別交易所時退回週末規則並發警告",
            coverage_eligible=True,
            basis="§2.4 equity_etf；D1 已加入 SUPPORTED_ASSET_TYPES，D5-02 補計算器",
        ),
        AssetClassPolicy(
            asset_type=AssetType.ETF,
            valuation_model=MODEL_PRICE_RATIO,
            price_fields=("adj_close", "close"),
            currency_rule="同 equity_etf",
            valuation_time_rule="同 equity_etf",
            coverage_eligible=True,
            basis="現行 EtfReturnCalculator；D5 不改其行為",
        ),
        AssetClassPolicy(
            asset_type=AssetType.BOND_ETF,
            valuation_model=MODEL_TOTAL_RETURN_PRICE,
            price_fields=("adj_close",),
            currency_rule="同 equity_etf",
            valuation_time_rule="只接受總報酬（或已還原分配的調整後收盤）價格；原始收盤價不足以代表總報酬",
            coverage_eligible=True,
            requires_total_return=True,
            basis="現行 BondEtfReturnCalculator；base.py:351-356 已拒收原始收盤價",
        ),
        AssetClassPolicy(
            asset_type=AssetType.CASH,
            valuation_model=MODEL_FIXED_RATE,
            price_fields=("annual_rate",),
            currency_rule="以宣告幣種為準；非 CNY 需 CNY-per-unit 匯率序列",
            valuation_time_rule="按日曆日計息 (1+y/365)**days-1，與交易日曆無關；days<=0 為 invalid-input",
            coverage_eligible=True,
            basis="現行 CashReturnCalculator；cash.py:31-39。利率來源須在白名單（D5-04）",
        ),
        AssetClassPolicy(
            asset_type=AssetType.MONEY_MARKET,
            valuation_model=MODEL_NAV_RATIO,
            price_fields=("nav",),
            currency_rule="基金計價幣種（多為 CNY）；跨幣別需 FX",
            valuation_time_rule="只用目標日或之前已公布的 NAV；缺當日 NAV 不得內插、不得改用價格推估",
            coverage_eligible=False,
            deferred_reason=REASON_PROVIDER_CAPABILITY_MISSING,
            basis="§8 D5「Cash / Cash Equivalent」；providers.py 無 NAV 能力（P-10）",
        ),
        AssetClassPolicy(
            asset_type=AssetType.BOND,
            valuation_model=MODEL_DEFERRED,
            price_fields=("clean_price", "accrued_interest", "coupon_rate"),
            currency_rule="發行幣種；跨幣別需 FX",
            valuation_time_rule="全價＝clean price＋應計利息；需宣告計息慣例（actual/365 或 30/360）",
            coverage_eligible=False,
            deferred_reason=REASON_MISSING_COUPON_FIELDS,
            basis="§8 D5「Individual Bonds」；DB 無票息／應計利息欄位，不得套股票模型",
        ),
        AssetClassPolicy(
            asset_type=AssetType.FUND,
            valuation_model=MODEL_NAV_RATIO,
            price_fields=("nav",),
            currency_rule="基金計價幣種；跨幣別需 FX",
            valuation_time_rule="同 money_market：只用已公布 NAV，不內插",
            coverage_eligible=False,
            deferred_reason=REASON_NO_NAV_PROVIDER,
            basis="§8 D5「Other Funds」；無 NAV provider；名稱不得推斷",
        ),
        AssetClassPolicy(
            asset_type=AssetType.DERIVATIVE,
            valuation_model=MODEL_DEFERRED,
            price_fields=(),
            currency_rule="合約結算幣種",
            valuation_time_rule="依合約到期／結算條款估值，不適用每日 NAV；最後處理",
            coverage_eligible=False,
            deferred_reason=REASON_REQUIRES_CONTRACT_TERMS,
            basis="§8 D5「Derivatives（最後處理）」；缺合約條款，永不套股票模型",
        ),
        AssetClassPolicy(
            asset_type=AssetType.OTHER,
            valuation_model=MODEL_DEFERRED,
            price_fields=(),
            currency_rule="未定",
            valuation_time_rule="未定",
            coverage_eligible=False,
            deferred_reason=REASON_NO_VALUATION_MODEL,
            basis="§2.4 other 為殘差類別",
        ),
        AssetClassPolicy(
            asset_type=AssetType.UNKNOWN,
            valuation_model=MODEL_DEFERRED,
            price_fields=(),
            currency_rule="未知",
            valuation_time_rule="未知",
            coverage_eligible=False,
            deferred_reason=REASON_TYPE_UNCONFIRMED,
            basis="D1 裁決 D9：unknown 保留權重、不估值、不得強行分類",
        ),
    )
}


def policy_for(asset_type: AssetType | str) -> AssetClassPolicy:
    """Return the policy row for ``asset_type`` (``str`` is parsed)."""
    return ASSET_CLASS_POLICIES[AssetType.parse(asset_type)]


def coverage_eligible_types() -> frozenset[AssetType]:
    return frozenset(
        item for item, policy in ASSET_CLASS_POLICIES.items()
        if policy.coverage_eligible
    )


def deferred_asset_types() -> frozenset[AssetType]:
    return frozenset(
        item for item, policy in ASSET_CLASS_POLICIES.items()
        if not policy.coverage_eligible
    )


def deferred_reason(asset_type: AssetType | str) -> str:
    """Reason code for a type outside coverage (``""`` when eligible)."""
    policy = ASSET_CLASS_POLICIES.get(AssetType.parse(asset_type))
    return policy.deferred_reason if policy else ""


def validate_policy_table() -> tuple[str, ...]:
    """Return every contract violation, in table order (empty tuple = valid)."""
    errors: list[str] = []
    for member in AssetType:
        policy = ASSET_CLASS_POLICIES.get(member)
        if policy is None:
            errors.append(f"缺少資產類別政策：{member.value}")
            continue
        if policy.asset_type is not member:
            errors.append(f"{member.value}：asset_type 欄位不一致")
        if policy.valuation_model not in VALUATION_MODELS:
            errors.append(f"{member.value}：未知估值模型 {policy.valuation_model!r}")
        if not policy.currency_rule.strip():
            errors.append(f"{member.value}：currency_rule 不可為空")
        if not policy.valuation_time_rule.strip():
            errors.append(f"{member.value}：valuation_time_rule 不可為空")
        if policy.coverage_eligible:
            if policy.valuation_model == MODEL_DEFERRED:
                errors.append(f"{member.value}：進 coverage 的類型不得使用 deferred 模型")
            if policy.deferred_reason:
                errors.append(f"{member.value}：進 coverage 的類型不得有 deferred_reason")
        else:
            if policy.valuation_model != MODEL_DEFERRED and not policy.price_fields:
                errors.append(f"{member.value}：有估值模型但沒有價格欄位")
            if policy.deferred_reason not in DEFERRED_REASONS:
                errors.append(
                    f"{member.value}：deferred_reason {policy.deferred_reason!r} 不在白名單")
        if policy.requires_total_return and policy.valuation_model != MODEL_TOTAL_RETURN_PRICE:
            errors.append(f"{member.value}：requires_total_return 只適用 total-return-price")
        if policy.valuation_model == MODEL_FIXED_RATE and "annual_rate" not in policy.price_fields:
            errors.append(f"{member.value}：fixed-rate 必須有 annual_rate 欄位")
        for field in policy.price_fields:
            if field not in PRICE_FIELD_TOKENS:
                errors.append(f"{member.value}：未知價格欄位 {field!r}")
    for key in ASSET_CLASS_POLICIES:
        if not isinstance(key, AssetType):
            errors.append(f"政策表含非 AssetType 的鍵：{key!r}")
    return tuple(errors)


__all__ = [
    "ASSET_CLASS_POLICIES",
    "AssetClassPolicy",
    "DEFERRED_REASONS",
    "MODEL_DEFERRED",
    "MODEL_FIXED_RATE",
    "MODEL_NAV_RATIO",
    "MODEL_PRICE_RATIO",
    "MODEL_TOTAL_RETURN_PRICE",
    "PRICE_FIELD_TOKENS",
    "REASON_MISSING_COUPON_FIELDS",
    "REASON_NO_NAV_PROVIDER",
    "REASON_NO_VALUATION_MODEL",
    "REASON_PROVIDER_CAPABILITY_MISSING",
    "REASON_REQUIRES_CONTRACT_TERMS",
    "REASON_TOTAL_RETURN_REQUIRED",
    "REASON_TYPE_UNCONFIRMED",
    "VALUATION_MODELS",
    "coverage_eligible_types",
    "deferred_asset_types",
    "deferred_reason",
    "policy_for",
    "validate_policy_table",
]
