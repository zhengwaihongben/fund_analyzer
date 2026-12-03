# -*- coding: utf-8 -*-
"""``fa.data.sectors`` 的單元測試（不連網、不碰 sqlite）。"""
import sys
import types
import unittest
from datetime import date
from unittest import mock

import pandas as pd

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
    _fetch_akshare_sector,
    _sector_key,
    market_of,
    policy_sites,
    policy_terms,
    tech_sites,
    tech_terms,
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


class PolicySitesTests(unittest.TestCase):
    """``policy_sites`` / ``tech_sites`` 的產業別加成。

    實跑 000369（全球醫藥基金）時，Healthcare 的政策查詢被套上
    ``site:sec.gov OR site:federalreserve.gov``，對醫藥政策一篇都搜不到；
    這裡固定「產業專屬部會要排在市場泛用部會前面」的行為。
    """

    def test_healthcare_policy_sites_come_first(self):
        hosts = policy_sites(MARKET_US, "Healthcare")
        self.assertEqual(hosts[:2], ["hhs.gov", "fda.gov"])
        # 市場泛用部會仍保留在後面，向後相容。
        self.assertIn("sec.gov", hosts)

    def test_sector_mapping_is_accepted(self):
        mapping = SectorMapping("LLY", "LLY", "Healthcare", "Healthcare",
                                "yfinance", 1.0)
        self.assertEqual(policy_sites(MARKET_US, mapping),
                         policy_sites(MARKET_US, "Healthcare"))

    def test_unknown_sector_keeps_market_list(self):
        self.assertEqual(policy_sites(MARKET_US, "不存在的產業"),
                         policy_sites(MARKET_US)[:0] + policy_sites(MARKET_US))

    def test_unknown_market_and_sector_returns_empty(self):
        self.assertEqual(policy_sites(MARKET_UNKNOWN), [])
        self.assertEqual(policy_sites(MARKET_UNKNOWN, "不存在的產業"), [])

    def test_policy_sites_are_deduped(self):
        hosts = policy_sites(MARKET_US, "financials")
        self.assertEqual(len(hosts), len(set(hosts)))
        # financials 的產業清單本身就含 sec.gov，不得重複出現。
        self.assertEqual(hosts.count("sec.gov"), 1)

    def test_tech_sites_healthcare_come_first(self):
        hosts = tech_sites("Healthcare")
        self.assertEqual(hosts[0], "statnews.com")
        self.assertIn("spectrum.ieee.org", hosts)

    def test_tech_sites_without_sector_is_unchanged(self):
        self.assertEqual(tech_sites(), tech_sites(None))


_CNINFO_PROFILE_COLUMNS = [
    "公司名称", "英文名称", "曾用简称", "A股代码", "A股简称", "B股代码",
    "B股简称", "H股代码", "H股简称", "入选指数", "所属市场", "所属行业",
    "法人代表", "注册资金", "成立日期", "上市日期", "官方网站", "电子邮箱",
    "联系电话", "传真", "注册地址", "办公地址", "邮政编码", "主营业务",
    "经营范围", "机构简介",
]


def _mapping(sector):
    return SectorMapping("A1", "AAPL", sector, None, SOURCE_YFINANCE, 0.9)


class FakeAkshareEndpointTests(unittest.TestCase):
    """CN 分支端點優先序：行業變更 → 公司檔案 → 東財個股資訊。

    全部用假的 ``akshare`` 模組（``sys.modules`` 替換），不連網。
    """

    def _call(self, endpoints, ticker="688008"):
        module = types.ModuleType("akshare")
        for name, function in endpoints.items():
            setattr(module, name, function)
        with mock.patch.dict(sys.modules, {"akshare": module}):
            return _fetch_akshare_sector(ticker, MARKET_CN)

    def test_primary_endpoint_takes_the_newest_sw_row(self):
        rows = [
            {
                "变更日期": "2019-01-01",
                "分类标准": "申银万国行业分类标准",
                "行业大类": "计算机、通信和其他电子设备制造业",
                "行业次类": "电子",
            },
            {
                "变更日期": "2021-06-30",
                "分类标准": "证监会行业分类标准",
                "行业大类": "计算机、通信和其他电子设备制造业",
                "行业次类": "计算机",
            },
            {
                "变更日期": "2025-03-01",
                "分类标准": "申银万国行业分类标准",
                "行业大类": "数字芯片设计",
                "行业次类": "半导体",
            },
        ]
        calls = []

        def change(symbol, start_date, end_date):
            calls.append((symbol, start_date, end_date))
            # 端點實際回傳的是按 变更日期 升序的寬表。
            return pd.DataFrame(rows)

        found = self._call({
            "stock_industry_change_cninfo": change,
            "stock_profile_cninfo": mock.Mock(
                side_effect=AssertionError("profile must not run")),
            "stock_individual_info_em": mock.Mock(
                side_effect=AssertionError("em must not run")),
        })

        self.assertEqual(found, ("数字芯片设计", "半导体"))
        self.assertNotEqual(found[0], rows[0]["行业大类"])
        self.assertEqual(
            calls,
            [("688008", "20000101", date.today().strftime("%Y%m%d"))],
        )

    def test_without_sw_rows_the_newest_date_wins(self):
        # 刻意把最新列放在第一列，證明挑選依據是 变更日期 而不是列序。
        rows = [
            {
                "变更日期": "2024-05-01",
                "分类标准": "证监会行业分类标准",
                "行业大类": "软件和信息技术服务业",
                "行业次类": "软件",
            },
            {
                "变更日期": "2020-05-01",
                "分类标准": "证监会行业分类标准",
                "行业大类": "计算机、通信和其他电子设备制造业",
                "行业次类": "计算机",
            },
        ]
        found = self._call({
            "stock_industry_change_cninfo": lambda symbol, start_date, end_date:
                pd.DataFrame(rows),
        })

        self.assertEqual(found, ("软件和信息技术服务业", "软件"))

    def test_primary_failure_falls_back_to_profile(self):
        profile_frame = pd.DataFrame(
            [{"所属行业": "计算机、通信和其他电子设备制造业"}],
            columns=_CNINFO_PROFILE_COLUMNS,
        )

        found = self._call({
            "stock_industry_change_cninfo": mock.Mock(
                side_effect=RuntimeError("JSONDecodeError")),
            "stock_profile_cninfo": lambda symbol: profile_frame,
            "stock_individual_info_em": mock.Mock(
                side_effect=AssertionError("em must not run")),
        })

        self.assertEqual(found, ("计算机、通信和其他电子设备制造业", None))

    def test_empty_profile_frame_is_not_success_and_uses_individual_info(self):
        profile_empty = pd.DataFrame(columns=_CNINFO_PROFILE_COLUMNS)
        self.assertTrue(profile_empty.empty)
        self.assertEqual(profile_empty.shape, (0, 26))
        calls = []

        def individual(symbol):
            calls.append(symbol)
            return pd.DataFrame([{"item": "行业", "value": "半导体"}])

        found = self._call({
            "stock_industry_change_cninfo": mock.Mock(
                side_effect=RuntimeError("cninfo down")),
            "stock_profile_cninfo": lambda symbol: profile_empty,
            "stock_individual_info_em": individual,
        })

        self.assertEqual(found, ("半导体", "半导体"))
        self.assertEqual(calls, ["688008"])

    def test_profile_only_with_empty_frame_returns_none(self):
        found = self._call({
            "stock_profile_cninfo": lambda symbol:
                pd.DataFrame(columns=_CNINFO_PROFILE_COLUMNS),
        })
        self.assertIsNone(found)

    def test_empty_industry_change_frame_is_not_success(self):
        found = self._call({
            "stock_industry_change_cninfo": lambda symbol, start_date, end_date:
                pd.DataFrame(columns=["变更日期", "行业大类", "行业次类", "分类标准"]),
        })
        self.assertIsNone(found)

    def test_all_endpoints_failing_returns_none(self):
        found = self._call({
            "stock_industry_change_cninfo": mock.Mock(side_effect=RuntimeError("a")),
            "stock_profile_cninfo": mock.Mock(side_effect=RuntimeError("b")),
            "stock_individual_info_em": mock.Mock(side_effect=RuntimeError("c")),
        })
        self.assertIsNone(found)

    def test_all_endpoints_failing_resolves_unresolved(self):
        module = types.ModuleType("akshare")
        for name in ("stock_industry_change_cninfo", "stock_profile_cninfo",
                     "stock_individual_info_em"):
            setattr(module, name, mock.Mock(side_effect=RuntimeError(name)))
        repository = FakeRepository()
        with mock.patch.dict(sys.modules, {"akshare": module}):
            resolution = resolve_sectors([_row("600584", 0.5)],
                                         repository=repository)

        mapping = resolution.mappings["600584"]
        self.assertIsNone(mapping.sector)
        self.assertEqual(mapping.sector_source, SOURCE_UNRESOLVED)
        self.assertFalse(mapping.is_resolved)
        self.assertEqual(resolution.unresolved, ("600584",))
        self.assertEqual(resolution.coverage_ratio, 0.0)
        self.assertEqual(repository.saved[0]["sector_source"], SOURCE_UNRESOLVED)


class SimplifiedSectorAliasTests(unittest.TestCase):
    """cninfo 回簡體，查表前要正規化成既有繁中鍵（純新增語義）。"""

    def test_query_terms_accept_simplified_names(self):
        self.assertEqual(query_terms(_mapping("半导体")),
                         ["半導體 產業", "晶片 供應鏈"])
        self.assertEqual(query_terms(_mapping("软件和信息技术服务业")),
                         ["科技 產業", "軟體 服務"])

    def test_policy_terms_accept_simplified_names(self):
        self.assertEqual(policy_terms("半导体"),
                         ["半導體 政策 補貼", "晶片 出口管制"])
        self.assertEqual(policy_terms("汽车制造业"),
                         ["消費 刺激 政策", "零售 監管 法規"])

    def test_tech_terms_accept_simplified_names(self):
        self.assertEqual(tech_terms("半导体"),
                         ["先進製程 技術", "晶片 新產品"])
        self.assertEqual(tech_terms("医药制造业"),
                         ["新藥 研發 臨床試驗", "醫療 技術 突破"])

    def test_policy_sites_accept_simplified_names(self):
        hosts = policy_sites(MARKET_CN, "半导体")
        self.assertEqual(hosts[0], "commerce.gov")
        self.assertIn("csrc.gov.cn", hosts)

    def test_existing_traditional_and_english_keys_are_unchanged(self):
        self.assertEqual(_sector_key("半導體"), "半導體")
        self.assertEqual(_sector_key("Technology"), "Technology")
        self.assertEqual(_sector_key("神祕產業"), "神祕產業")
        self.assertEqual(query_terms(_mapping("半導體")),
                         ["半導體 產業", "晶片 供應鏈"])
        self.assertEqual(query_terms(_mapping("神祕產業")), ["神祕產業"])
        self.assertEqual(policy_sites(MARKET_US, "Healthcare")[:2],
                         ["hhs.gov", "fda.gov"])


if __name__ == "__main__":
    unittest.main()
