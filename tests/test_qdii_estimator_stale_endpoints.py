# -*- coding: utf-8 -*-
"""估算入口層的 target 端 stale 證據（第三方收尾審查 Q6／Q8）。

``tests/test_returns_coverage_paths.py`` 已在計算器層（``priced_return`` /
``convert_to_cny``）證明過期端點會被排除，但審查要求再往上一層：透過
``estimate_qdii_nav`` 這個真正的入口，看 coverage、逐檔持倉列與品質 reason
code 是否也一致地把「過期」和「0% 報酬」分開。

為什麼這裡的 stale 一定落在 target 端
-------------------------------------
fixture 的最後一筆官方 NAV 是 2025-06-06，估值目標日是 2025-06-11：
基準端（06-06）零交易日落差，過期序列只停在基準日，所以落差 3 個交易日
——正好是 ``FA_STALE_SESSIONS_EXCLUDE``（預設 3）的排除門檻，而不是
``FA_STALE_SESSIONS_WARN``（預設 0）的「保留但標記」門檻。因此這些案例
驗的是「target 端價格／匯率 stale 到必須排除」，不是「僅降級」。

三個方向一起釘住
----------------
1. 過期 → 該持倉離開 coverage，且沒有被當成 0% 報酬（``cny_return is None``、
   估算值只由其餘持倉構成）。
2. 匯率過期 → FX 側同樣排除，缺 FX 不補 0（``fx_return is None``）。
3. 對照組：同一份 fixture 只把序列延伸到目標日，持倉回到 covered、
   coverage 回升——證明前面的落差不是別的原因造成的。
"""

from __future__ import annotations

import shutil
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import pandas as pd

from fa.analysis.nav_estimator import estimate_qdii_nav
from fa.data.fx_pipeline import FxUpdateOutcome

FUND_CODE = "000369"
BASE_NAV = 1.2500

#: 台北時間 2025-06-12 10:00 → 交易日 06-12，估值目標日 06-11。
#: 官方 NAV 只到 06-06，所以 base 端新鮮、只有 target 端可能過期。
AS_OF = datetime(2025, 6, 12, 2, 0, tzinfo=timezone.utc)
BASE_DATE = "2025-06-06"
TARGET_DATE = "2025-06-11"

#: 2025-06-09／06-10／06-11 三個交易日（06-02 端午已過，6 月其餘平日皆為
#: 中、美、港交易日），所以停在 06-06 的序列在 06-11 恰好落後 3 個交易日。
STALE_TARGET_SESSIONS = 3

EXCLUDED_WARNING = "1 隻持倉缺少可用價格、匯率或幣種，已排除在覆蓋率之外"
UNCOVERED_WARNING = "未覆蓋 60.0% 的資產按 0% 回報處理（未知，非已知事實）"


class StaleTargetEndpointTests(unittest.TestCase):
    """target 端價格／匯率過期時，估算入口必須排除該持倉，不得當 0 回報。"""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="fa-stale-endpoint-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.save = self.tmp / FUND_CODE
        self.save.mkdir(parents=True, exist_ok=True)
        pd.DataFrame(
            {
                "Date": pd.to_datetime(["2025-06-04", "2025-06-05", BASE_DATE]),
                "NAV": [1.2400, 1.2450, BASE_NAV],
            }
        ).to_csv(self.save / f"{FUND_CODE}_daily_nav.csv", index=False)

    # -- fixtures ---------------------------------------------------------- #
    @staticmethod
    def _holdings(rows: list[tuple[str, str, float, str, str]]) -> pd.DataFrame:
        return pd.DataFrame(
            [
                {
                    "ticker": ticker,
                    "name": name,
                    "weight": weight,
                    "currency_hint": currency,
                    "market": market,
                    "quarter": "2025Q1",
                    "holding_date": "2025-03-31",
                    "disclosure_date": "2025-04-21",
                    "asset_type": "equity",
                }
                for ticker, name, weight, currency, market in rows
            ]
        )

    @staticmethod
    def _quote(
        ticker: str,
        currency: str,
        exchange: str,
        pairs: list[tuple[str, float]],
    ) -> dict:
        return {
            "status": "ok",
            "symbol": ticker,
            "currency": currency,
            "exchange": exchange,
            "prices": pd.DataFrame(
                {
                    "Date": pd.to_datetime([day for day, _ in pairs]),
                    "Price": [price for _, price in pairs],
                }
            ),
            "tried": [ticker],
            "error": None,
        }

    @staticmethod
    def _fx(rate: float, days: list[str]) -> pd.Series:
        # 匯率水平刻意保持不變：這些案例要證明的是端點「可不可用」，
        # 不是匯率漲跌，所以讓 FX 貢獻固定為 0，斷言才只看得到排除效果。
        return pd.Series([rate] * len(days), index=pd.to_datetime(days), name="USD")

    def _estimate(
        self,
        holdings: pd.DataFrame,
        prices: dict,
        fx: dict,
    ) -> dict:
        portfolio = {
            "holdings": holdings,
            "quarters": ["2025Q1"],
            "quarter": "2025Q1",
            "holding_date": "2025-03-31",
            "disclosure_date": "2025-04-21",
            "source": "test",
            "cache_hit": False,
            "holdings_scope": "full_portfolio",
            "history_available": False,
        }
        with mock.patch.multiple(
            "fa.analysis.nav_estimator",
            fetch_qdii_holdings=mock.DEFAULT,
            fetch_holding_prices=mock.DEFAULT,
            fetch_fx_rates=mock.DEFAULT,
            update_fx=mock.DEFAULT,
        ) as patched:
            patched["fetch_qdii_holdings"].return_value = portfolio
            patched["fetch_holding_prices"].return_value = prices
            patched["fetch_fx_rates"].return_value = fx
            patched["update_fx"].return_value = FxUpdateOutcome()
            record = estimate_qdii_nav(FUND_CODE, self.save, as_of=AS_OF)
        # 前提檢查：base 端必須是新鮮的，否則下面的 stale 可能來自 base。
        self.assertEqual(record["target_nav_date"], TARGET_DATE)
        self.assertEqual(record["base_nav_date"], BASE_DATE)
        return record

    @staticmethod
    def _row(record: dict, ticker: str) -> dict:
        for row in record["holdings"]:
            if row["ticker"] == ticker:
                return row
        raise AssertionError(f"估算結果缺少持倉列：{ticker}")

    # -- Q6：target 端價格過期 --------------------------------------------- #
    def _price_fixture(self) -> tuple[pd.DataFrame, dict, dict]:
        holdings = self._holdings(
            [
                ("NVO", "諾和諾德", 0.6, "USD", "US"),
                ("MU", "美光", 0.4, "USD", "US"),
            ]
        )
        prices = {
            # 價格停在基準日：目標端落後 3 個交易日，達到排除門檻。
            "NVO": self._quote(
                "NVO", "USD", "NYQ",
                [("2025-06-05", 100.0), (BASE_DATE, 104.0)],
            ),
            # 對照持倉：目標日報價新鮮。
            "MU": self._quote(
                "MU", "USD", "NYQ",
                [("2025-06-05", 198.0), (BASE_DATE, 200.0), (TARGET_DATE, 220.0)],
            ),
        }
        fx = {"USD": self._fx(7.10, [BASE_DATE, TARGET_DATE])}
        return holdings, prices, fx

    def test_stale_target_price_is_excluded_not_zero_return(self) -> None:
        holdings, prices, fx = self._price_fixture()
        record = self._estimate(holdings, prices, fx)

        # coverage 以整個基金為分母，不重新標準化：只有 MU（0.4）可估值。
        self.assertEqual(record["status"], "partial")
        self.assertAlmostEqual(record["covered_weight"], 0.4, places=12)
        self.assertAlmostEqual(record["coverage_ratio"], 0.4, places=12)
        self.assertAlmostEqual(record["uncovered_weight"], 0.6, places=12)
        self.assertAlmostEqual(record["price_coverage"], 0.4, places=12)
        self.assertAlmostEqual(record["fx_coverage"], 0.4, places=12)
        self.assertAlmostEqual(record["valuation_coverage"], 0.4, places=12)
        # 持倉本身有揭露，缺的是價格——不是「沒有持倉」。
        self.assertAlmostEqual(record["holdings_coverage"], 1.0, places=12)
        self.assertEqual(record["holdings_included"], 1)
        self.assertEqual(record["holdings_excluded"], 1)

        # 估算值只由 MU 構成（0.4 × +10%）；NVO 沒有以 0% 參與加總。
        self.assertAlmostEqual(record["estimated_return"], 0.04, places=9)
        self.assertAlmostEqual(record["estimated_nav"], 1.3, places=9)

        self.assertIn(EXCLUDED_WARNING, record["warnings"])
        self.assertIn(UNCOVERED_WARNING, record["warnings"])

        row = self._row(record, "NVO")
        self.assertEqual(row["status"], "stale-price")
        # 排除＝沒有報酬數字，不是「報酬 0」。
        self.assertIsNone(row["local_return"])
        self.assertIsNone(row["fx_return"])
        self.assertIsNone(row["cny_return"])
        self.assertEqual(
            row["notes"],
            [f"價格過期已排除（基準日 0、目標日 {STALE_TARGET_SESSIONS} 個交易日）"],
        )
        self.assertEqual(row["base_price_date"], BASE_DATE)
        self.assertEqual(row["price_date"], BASE_DATE)

        reference = self._row(record, "MU")
        self.assertEqual(reference["status"], "ok")
        self.assertAlmostEqual(reference["local_return"], 0.10, places=12)

        # 品質層：價格覆蓋不足是 fail，而不是「只是有點過期」（warn）。
        reasons = record["quality"]["blocking_reasons"]
        self.assertIn("price-coverage-low", reasons)
        self.assertIn("valuation-coverage-low", reasons)
        self.assertIn("uncovered-weight", reasons)
        self.assertNotIn("price-stale", reasons)
        self.assertEqual(record["data_quality"], "low")

    def test_fresh_target_price_restores_price_coverage(self) -> None:
        holdings, prices, fx = self._price_fixture()
        # 唯一的差別：NVO 的序列延伸到目標日（不再是 stale）。
        prices["NVO"] = self._quote(
            "NVO", "USD", "NYQ",
            [("2025-06-05", 100.0), (BASE_DATE, 104.0), (TARGET_DATE, 109.2)],
        )
        record = self._estimate(holdings, prices, fx)

        self.assertEqual(record["status"], "estimated")
        self.assertAlmostEqual(record["covered_weight"], 1.0, places=12)
        self.assertAlmostEqual(record["coverage_ratio"], 1.0, places=12)
        self.assertAlmostEqual(record["uncovered_weight"], 0.0, places=12)
        self.assertAlmostEqual(record["price_coverage"], 1.0, places=12)
        self.assertAlmostEqual(record["valuation_coverage"], 1.0, places=12)
        self.assertEqual(record["holdings_included"], 2)
        self.assertEqual(record["holdings_excluded"], 0)
        # 0.6 × +5% + 0.4 × +10%
        self.assertAlmostEqual(record["estimated_return"], 0.07, places=9)
        self.assertAlmostEqual(record["estimated_nav"], 1.3375, places=6)

        self.assertNotIn(EXCLUDED_WARNING, record["warnings"])
        self.assertNotIn(UNCOVERED_WARNING, record["warnings"])

        row = self._row(record, "NVO")
        self.assertEqual(row["status"], "ok")
        self.assertEqual(row["notes"], [])
        self.assertAlmostEqual(row["local_return"], 0.05, places=12)
        self.assertAlmostEqual(row["cny_return"], 0.05, places=12)
        self.assertEqual(row["price_date"], TARGET_DATE)

        reasons = record["quality"]["blocking_reasons"]
        self.assertNotIn("price-coverage-low", reasons)
        self.assertNotIn("price-stale", reasons)
        self.assertNotIn("valuation-coverage-low", reasons)
        self.assertNotIn("uncovered-weight", reasons)

    # -- Q8：target 端匯率過期 --------------------------------------------- #
    def _fx_fixture(self) -> tuple[pd.DataFrame, dict, dict]:
        holdings = self._holdings(
            [
                ("TSM", "台積電 ADR", 0.6, "USD", "US"),
                ("0700.HK", "騰訊控股", 0.4, "HKD", "HK"),
            ]
        )
        prices = {
            "TSM": self._quote(
                "TSM", "USD", "NYQ",
                [("2025-06-05", 148.0), (BASE_DATE, 150.0), (TARGET_DATE, 165.0)],
            ),
            "0700.HK": self._quote(
                "0700.HK", "HKD", "HKEX",
                [("2025-06-05", 378.0), (BASE_DATE, 380.0), (TARGET_DATE, 399.0)],
            ),
        }
        fx = {
            # 美元匯率停在基準日：目標端落後 3 個交易日，達到排除門檻。
            "USD": self._fx(7.10, ["2025-06-05", BASE_DATE]),
            # 對照幣別：港幣匯率有目標日報價。
            "HKD": self._fx(0.91, ["2025-06-05", BASE_DATE, TARGET_DATE]),
        }
        return holdings, prices, fx

    def test_stale_target_fx_is_excluded_not_zero_return(self) -> None:
        holdings, prices, fx = self._fx_fixture()
        record = self._estimate(holdings, prices, fx)

        self.assertEqual(record["status"], "partial")
        self.assertAlmostEqual(record["covered_weight"], 0.4, places=12)
        self.assertAlmostEqual(record["coverage_ratio"], 0.4, places=12)
        self.assertAlmostEqual(record["uncovered_weight"], 0.6, places=12)
        # 兩檔價格都新鮮，缺的只有 TSM 的匯率。
        self.assertAlmostEqual(record["price_coverage"], 1.0, places=12)
        self.assertAlmostEqual(record["fx_coverage"], 0.4, places=12)
        self.assertAlmostEqual(record["valuation_coverage"], 0.4, places=12)
        self.assertAlmostEqual(record["holdings_coverage"], 1.0, places=12)
        self.assertEqual(record["holdings_included"], 1)
        self.assertEqual(record["holdings_excluded"], 1)

        # 估算值只由騰訊構成（0.4 × +5%）；TSM 沒有以「匯率 0」被換算。
        self.assertAlmostEqual(record["estimated_return"], 0.02, places=9)
        self.assertAlmostEqual(record["estimated_nav"], 1.275, places=6)

        self.assertIn(EXCLUDED_WARNING, record["warnings"])
        self.assertIn(UNCOVERED_WARNING, record["warnings"])

        row = self._row(record, "TSM")
        self.assertEqual(row["status"], "missing-fx")
        # 本地報酬算得出來，但缺少匯率時不補 0：人民幣報酬留空。
        self.assertAlmostEqual(row["local_return"], 0.10, places=12)
        self.assertIsNone(row["fx_return"])
        self.assertIsNone(row["cny_return"])
        self.assertEqual(row["notes"], ["USD 匯率在目標日過期不可用"])
        self.assertEqual(row["base_fx_date"], BASE_DATE)
        self.assertEqual(row["fx_date"], BASE_DATE)
        self.assertEqual(row["price_date"], TARGET_DATE)

        reference = self._row(record, "0700.HK")
        self.assertEqual(reference["status"], "ok")
        self.assertAlmostEqual(reference["cny_return"], 0.05, places=12)

        # 品質層：FX 覆蓋不足是 fail，而且不會被說成「過期但仍可用」。
        reasons = record["quality"]["blocking_reasons"]
        self.assertIn("fx-coverage-low", reasons)
        self.assertIn("valuation-coverage-low", reasons)
        self.assertIn("uncovered-weight", reasons)
        self.assertNotIn("fx-stale", reasons)
        self.assertNotIn("price-coverage-low", reasons)
        self.assertEqual(record["data_quality"], "low")

    def test_fresh_target_fx_restores_fx_coverage(self) -> None:
        holdings, prices, fx = self._fx_fixture()
        # 唯一的差別：USD 匯率序列延伸到目標日。
        fx["USD"] = self._fx(7.10, ["2025-06-05", BASE_DATE, TARGET_DATE])
        record = self._estimate(holdings, prices, fx)

        self.assertEqual(record["status"], "estimated")
        self.assertAlmostEqual(record["covered_weight"], 1.0, places=12)
        self.assertAlmostEqual(record["coverage_ratio"], 1.0, places=12)
        self.assertAlmostEqual(record["uncovered_weight"], 0.0, places=12)
        self.assertAlmostEqual(record["price_coverage"], 1.0, places=12)
        self.assertAlmostEqual(record["fx_coverage"], 1.0, places=12)
        self.assertAlmostEqual(record["valuation_coverage"], 1.0, places=12)
        self.assertEqual(record["holdings_included"], 2)
        self.assertEqual(record["holdings_excluded"], 0)
        # 0.6 × +10% + 0.4 × +5%
        self.assertAlmostEqual(record["estimated_return"], 0.08, places=9)
        self.assertAlmostEqual(record["estimated_nav"], 1.35, places=6)

        self.assertNotIn(EXCLUDED_WARNING, record["warnings"])
        self.assertNotIn(UNCOVERED_WARNING, record["warnings"])

        row = self._row(record, "TSM")
        self.assertEqual(row["status"], "ok")
        self.assertEqual(row["notes"], [])
        self.assertAlmostEqual(row["cny_return"], 0.10, places=12)
        self.assertAlmostEqual(row["fx_return"], 0.0, places=12)
        self.assertEqual(row["fx_date"], TARGET_DATE)

        reasons = record["quality"]["blocking_reasons"]
        self.assertNotIn("fx-coverage-low", reasons)
        self.assertNotIn("fx-stale", reasons)
        self.assertNotIn("valuation-coverage-low", reasons)
        self.assertNotIn("uncovered-weight", reasons)


if __name__ == "__main__":
    unittest.main()
