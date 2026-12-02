# -*- coding: utf-8 -*-
"""``fa.data.sectors`` 的單元測試（不連網、不碰 sqlite）。"""
import unittest
from unittest import mock

from fa.data.holdings_service import HoldingRow
from fa.data.sectors import (
    CONFIDENCE_AKSHARE,
    CONFIDENCE_UNRESOLVED,
    CONFIDENCE_YFINANCE,
    MAPPING_VERSION,
    MARKET_CN,
    MARKET_HK,
    MARKET_UNKNOWN,
    MARKET_US,
    SOURCE_AKSHARE,
    SOURCE_UNRESOLVED,
    SOURCE_YFINANCE,
    SectorMapping,
    market_of,
    query_terms,
    resolve_sectors,
)


def _row(ticker, weight=0.5):
    return HoldingRow(ticker=ticker, name=ticker, weight=weight)


class FakeRepository:
    """記錄寫入並可模擬快取／資料庫失敗。"""

    def __init__(self, cache=None, fail_load=False, fail_save=False):
        self.cache = dict(cache or {})
        self.fail_load = fail_load
        self.fail_save = fail_save
        self.loaded_ids = []
        self.saved = []

    def load_asset_sectors(self, asset_ids, provider):
        if self.fail_load:
            raise RuntimeError("load boom")
        self.loaded_ids.append((list(asset_ids), provider))
        return {key: self.cache[key] for key in asset_ids if key in self.cache}

    def save_asset_sector(self, asset_id, provider, *, sector, industry=None,
                          sector_source, sector_confidence=None,
                          mapping_version=None):
        if self.fail_save:
            raise RuntimeError("save boom")
        self.saved.append({
            "asset_id": asset_id,
            "provider": provider,
            "sector": sector,
            "industry": industry,
            "sector_source": sector_source,
            "sector_confidence": sector_confidence,
            "mapping_version": mapping_version,
        })


class MarketOfTests(unittest.TestCase):
    def test_a_share_suffixes(self):
        for ticker in ("600519.SS", "000001.SZ", "430047.BJ"):
            self.assertEqual(market_of(ticker), MARKET_CN, ticker)

    def test_a_share_bare_six_digit_codes(self):
        for ticker in ("600519", "000001", "300750"):
            self.assertEqual(market_of(ticker), MARKET_CN, ticker)

    def test_hong_kong_codes(self):
        for ticker in ("00700.HK", "00700", "0700"):
            self.assertEqual(market_of(ticker), MARKET_HK, ticker)

    def test_us_codes(self):
        for ticker in ("AAPL", "BRK.B", "MSFT"):
            self.assertEqual(market_of(ticker), MARKET_US, ticker)

    def test_unknown_or_empty(self):
        self.assertEqual(market_of(""), MARKET_UNKNOWN)
        self.assertEqual(market_of(None), MARKET_UNKNOWN)
        self.assertEqual(market_of("1234567"), MARKET_UNKNOWN)

    def test_lowercase_suffix_is_recognised(self):
        self.assertEqual(market_of("600519.ss"), MARKET_CN)
        self.assertEqual(market_of("0700.hk"), MARKET_HK)


class QueryTermTests(unittest.TestCase):
    def _mapping(self, sector):
        return SectorMapping("A1", "AAPL", sector, None, SOURCE_YFINANCE, 0.9)

    def test_a_known_sector_returns_short_phrases(self):
        terms = query_terms(self._mapping("半導體"))
        self.assertEqual(terms, ["半導體 產業", "晶片 供應鏈"])
        self.assertLessEqual(len(terms), 3)

    def test_english_sector_name_matches_the_same_entry(self):
        self.assertEqual(query_terms(self._mapping("Technology")),
                         ["科技 產業", "軟體 服務"])

    def test_an_unknown_sector_falls_back_to_itself(self):
        self.assertEqual(query_terms(self._mapping("神祕產業")), ["神祕產業"])

    def test_a_missing_sector_has_no_terms(self):
        self.assertEqual(query_terms(self._mapping(None)), [])


class ResolveSectorsTests(unittest.TestCase):
    def test_a_cache_hit_never_calls_a_provider(self):
        repository = FakeRepository(cache={
            "AAPL": {
                "sector": "Technology",
                "industry": "Consumer Electronics",
                "sector_source": "yfinance",
                "sector_confidence": 0.9,
            },
        })
        with mock.patch("fa.data.sectors._fetch_yfinance_sector",
                        side_effect=AssertionError("provider must not run")), \
             mock.patch("fa.data.sectors._fetch_akshare_sector",
                        side_effect=AssertionError("provider must not run")):
            resolution = resolve_sectors([_row("AAPL", 0.5)], repository=repository)

        mapping = resolution.mappings["AAPL"]
        self.assertEqual(mapping.sector, "Technology")
        self.assertEqual(mapping.sector_source, SOURCE_YFINANCE)
        self.assertTrue(mapping.is_resolved)
        self.assertEqual(repository.saved, [])
        self.assertEqual(resolution.coverage_ratio, 1.0)

    def test_a_cached_unresolved_row_is_not_retried(self):
        repository = FakeRepository(cache={
            "0700.HK": {
                "sector": None,
                "industry": None,
                "sector_source": SOURCE_UNRESOLVED,
                "sector_confidence": 0.0,
            },
        })
        with mock.patch("fa.data.sectors._fetch_akshare_sector",
                        side_effect=AssertionError("provider must not run")):
            resolution = resolve_sectors([_row("0700.HK", 0.3)],
                                         repository=repository)

        self.assertFalse(resolution.mappings["0700.HK"].is_resolved)
        self.assertEqual(resolution.unresolved, ("0700.HK",))
        self.assertEqual(repository.saved, [])
        self.assertEqual(resolution.coverage_ratio, 0.0)

    def test_yfinance_success_is_persisted(self):
        repository = FakeRepository()
        with mock.patch("fa.data.sectors._fetch_yfinance_sector",
                        return_value=("Technology", "Software—Application")):
            resolution = resolve_sectors([_row("AAPL", 0.5)],
                                         repository=repository)

        mapping = resolution.mappings["AAPL"]
        self.assertEqual(mapping.sector, "Technology")
        self.assertEqual(mapping.industry, "Software—Application")
        self.assertEqual(mapping.sector_source, SOURCE_YFINANCE)
        self.assertEqual(mapping.sector_confidence, CONFIDENCE_YFINANCE)
        self.assertTrue(mapping.is_resolved)
        self.assertEqual(len(repository.saved), 1)
        self.assertEqual(repository.saved[0]["asset_id"], "AAPL")
        self.assertEqual(repository.saved[0]["provider"], "yfinance")
        self.assertEqual(repository.saved[0]["mapping_version"], MAPPING_VERSION)

    def test_a_yfinance_failure_becomes_unresolved_and_is_persisted(self):
        repository = FakeRepository()
        with mock.patch("fa.data.sectors._fetch_yfinance_sector",
                        side_effect=RuntimeError("provider down")):
            resolution = resolve_sectors([_row("AAPL", 0.5)],
                                         repository=repository)

        mapping = resolution.mappings["AAPL"]
        self.assertIsNone(mapping.sector)
        self.assertEqual(mapping.sector_source, SOURCE_UNRESOLVED)
        self.assertEqual(mapping.sector_confidence, CONFIDENCE_UNRESOLVED)
        self.assertFalse(mapping.is_resolved)
        self.assertEqual(resolution.unresolved, ("AAPL",))
        self.assertEqual(len(repository.saved), 1)
        self.assertEqual(repository.saved[0]["sector"], None)
        self.assertEqual(repository.saved[0]["sector_source"], SOURCE_UNRESOLVED)
        self.assertEqual(repository.saved[0]["mapping_version"], MAPPING_VERSION)

    def test_a_cn_ticker_uses_akshare_and_skips_yfinance(self):
        repository = FakeRepository()
        with mock.patch("fa.data.sectors._fetch_yfinance_sector",
                        side_effect=AssertionError("yfinance must not run for cn")), \
             mock.patch("fa.data.sectors._fetch_akshare_sector",
                        return_value=("白酒", "釀酒行業")):
            resolution = resolve_sectors([_row("600519.SS", 0.6)],
                                         repository=repository)

        mapping = resolution.mappings["600519.SS"]
        self.assertEqual(mapping.sector, "白酒")
        self.assertEqual(mapping.sector_source, SOURCE_AKSHARE)
        self.assertEqual(mapping.sector_confidence, CONFIDENCE_AKSHARE)
        self.assertTrue(mapping.is_resolved)
        self.assertEqual(repository.saved[0]["sector_source"], SOURCE_AKSHARE)

    def test_unresolved_weight_is_kept_in_the_total(self):
        repository = FakeRepository()

        def fake_yfinance(ticker):
            if ticker == "AAPL":
                return ("Technology", None)
            raise RuntimeError("no data")

        with mock.patch("fa.data.sectors._fetch_yfinance_sector",
                        side_effect=fake_yfinance), \
             mock.patch("fa.data.sectors._fetch_akshare_sector",
                        return_value=("半導體", "晶片")):
            resolution = resolve_sectors(
                [_row("AAPL", 0.4), _row("MSFT", 0.4), _row("600519.SS", 0.2)],
                repository=repository,
            )

        self.assertAlmostEqual(resolution.resolved_weight, 0.6)
        self.assertAlmostEqual(resolution.unresolved_weight, 0.4)
        self.assertAlmostEqual(resolution.total_weight, 1.0)
        self.assertAlmostEqual(resolution.coverage_ratio, 0.6)
        self.assertEqual(resolution.unresolved, ("MSFT",))
        # 未解析權重沒有被分攤掉，解析後的權重也沒有被放大。
        self.assertAlmostEqual(
            resolution.resolved_weight + resolution.unresolved_weight,
            resolution.total_weight,
        )

    def test_no_holdings_gives_zero_coverage(self):
        resolution = resolve_sectors([], repository=FakeRepository())
        self.assertEqual(resolution.total_weight, 0.0)
        self.assertEqual(resolution.coverage_ratio, 0.0)
        self.assertEqual(resolution.unresolved, ())
        self.assertEqual(resolution.mappings, {})

    def test_it_never_raises_when_every_provider_raises(self):
        repository = FakeRepository()
        with mock.patch("fa.data.sectors._fetch_yfinance_sector",
                        side_effect=RuntimeError("yf down")), \
             mock.patch("fa.data.sectors._fetch_akshare_sector",
                        side_effect=RuntimeError("ak down")):
            resolution = resolve_sectors(
                [_row("AAPL", 0.5), _row("600519.SS", 0.5)],
                repository=repository,
            )

        self.assertEqual(resolution.coverage_ratio, 0.0)
        self.assertEqual(set(resolution.unresolved), {"AAPL", "600519.SS"})

    def test_it_never_raises_when_the_repository_raises(self):
        repository = FakeRepository(fail_load=True, fail_save=True)
        with mock.patch("fa.data.sectors._fetch_yfinance_sector",
                        return_value=("Technology", None)):
            resolution = resolve_sectors([_row("AAPL", 0.5)],
                                         repository=repository)

        self.assertTrue(resolution.mappings["AAPL"].is_resolved)
        self.assertEqual(resolution.coverage_ratio, 1.0)
        self.assertEqual(repository.saved, [])

    def test_use_cache_false_bypasses_stored_rows(self):
        repository = FakeRepository(cache={
            "AAPL": {
                "sector": "Technology",
                "industry": None,
                "sector_source": "yfinance",
                "sector_confidence": 0.9,
            },
        })
        with mock.patch("fa.data.sectors._fetch_yfinance_sector",
                        return_value=None):
            resolution = resolve_sectors([_row("AAPL", 0.5)],
                                         repository=repository,
                                         use_cache=False)

        self.assertFalse(resolution.mappings["AAPL"].is_resolved)
        self.assertEqual(repository.loaded_ids, [])


if __name__ == "__main__":
    unittest.main()
