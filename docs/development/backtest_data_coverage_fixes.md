# 回測資料覆蓋：基準訊息、資料覆蓋與異常摘要的修正紀錄

## 症狀（2026-11-25 的回測）

同一筆設定（equal、weekly anchor=2、AZN/GB/GBP、基準 `.NDX`、2024-06-15 起）
跑出 618 筆異常、權益曲線長期平線、績效頁只顯示「（未提供基準指數）」。

## 診斷（唯讀查詢）

| 資料 | 實際範圍 | 需要的範圍 |
| --- | --- | --- |
| `market_prices` | 2024-11-18 → 2026-11-18，5 107 筆 | 2024-06-15 起 |
| `fx_rates` | 2026-11-03 → 2026-11-25，每種幣別 17 筆 | 2024-06-15 起 |
| `.NDX` | 0 筆 | 2024-06-15 起 |

因此 2024-06-15 → 2024-11-14 是 `missing-price`、2024-11-18 → 2026-10-29 是
`missing-fx`，只有 2026-11-03 之後價格與匯率同時存在。`.NDX` 是分析頁即時抓取
（`fa/data/benchmark.py`），不寫入 `market_prices`，所以回測端永遠沒有基準資料。
權益曲線的「尖峰」是 Canvas 依整段最小／最大值縮放造成，`total_base` 實際只在
2 973.28 – 3 069.31 之間。

## 本次修正（修改 1，P1）

基準比較由「有／沒有」二態改為三態，且「有指定但沒有資料」會引用引擎自己的
`benchmark-unavailable:` 異常文字，而不是籠統的「未提供」：

* `fa/reporting/performance.py`
  * `BenchmarkComparison` 新增 `requested: bool = False`、`reason: str | None = None`。
  * 新增 `_spec_benchmark(run)`（讀 `spec_json["benchmark"]`）與
    `_benchmark_unavailable_reason(run)`（取 `benchmark-unavailable: …` 的後半段）。
  * `_benchmark_comparison()` 兩條回傳路徑都帶上 `requested`；不可用時才填 `reason`。
* `fa/gui/backtest_window.py::_fill_performance()`
  * 有資料 → 原本的 `benchmark_rows`；
  * 有指定但不可用 → `（<reason>）`，沒有 reason 時退回「沒有足夠的共同交易日」；
  * 完全沒指定 → 維持「（未提供基準指數）」。
* `fa/reporting/backtest_report.py::_benchmark_section()`
  * 有指定但不可用 → `No benchmark comparison: the requested index has no usable
    stored data (<reason>).`
  * 未指定 → 原本的 `No benchmark comparison was stored for this run.`

不動引擎、不動指紋、不動 Migration。

## 測試

| 檔案 | 新增 |
| --- | --- |
| `tests/test_performance.py::RequestedBenchmarkTests` | `test_a_requested_index_reports_the_engine_reason`、`test_no_declared_benchmark_is_not_requested`、`test_an_available_benchmark_carries_no_reason` |
| `tests/test_gui_performance.py::PerformanceTabTests` | `test_a_requested_benchmark_without_data_shows_the_reason`、`test_no_declared_benchmark_still_says_not_provided` |
| `tests/test_reports_backtest.py::RendererMoveTests` | `test_a_requested_benchmark_without_data_names_the_reason` |

驗證：`python -m unittest tests.test_performance tests.test_reports_backtest
tests.test_gui_performance` → 55 tests OK；`compileall` 0；`git diff --check` 0。

以資料庫中那筆失敗的回測（`68c49614…58195a`）重跑報告：

```
## Benchmark comparison

No benchmark comparison: the requested index has no usable stored data
(.NDX: 資料庫沒有任何價格紀錄).
```

GUI 的「績效分析」頁同一筆改顯示 `基準比較 ／（.NDX: 資料庫沒有任何價格紀錄）`。

## 執行前資料覆蓋檢查（修改 2）

`fa/application/backtesting.py` 新增純讀取的服務層函式：

```python
inspect_data_coverage(spec, *, repository_path) -> CoverageCheck
CoverageCheck(tradable_start, tradable_end, messages, complete=True)
```

`repository_path` 為必填（`None` → `ValueError`）：`Repository(None)` 會開／建預設 DB
並跑 WAL 與 migration，不是唯讀，所以服務層直接拒絕。

- 使用 `Repository.price_date_range(ticker, market=…)` 與 `fx_date_range(currency)`
  （只回 `MIN/MAX`，不做 PIT 判定，且價格查詢按 `market` 隔離 venue），取每個標的
  「價格與匯率都有」的交集，再與請求的 `spec.start`／`spec.end` 取交集：
  `[max(data_start, spec.start), min(data_end, spec.end)]`。
- 價格與匯率沒有共同區間 → `tradable_start/end = None` 並說明，不再回倒置窗口。
- 有標的或幣別完全沒有資料 → `complete=False`，窗口只描述其餘標的，GUI 會標
  「部分標的缺資料」。
- 訊息用邊界語意（「<日期> 之前沒有…」「<日期> 之後沒有資料」），不再把第一個
  有資料的日期說成缺口。
- **不阻擋執行**：它回答「資料庫裡有沒有這些日期」，不是引擎的 PIT 判定。

GUI：`BacktestWindow._coverage_check(form)` 以「表單鍵 + DB mtime」快取結果
（補完資料後同一份表單會重查），`start_preflight()` 與 `submit()` 都會更新
「執行前檢查」頁的 `資料覆蓋（非 PIT）` 區塊；`_render_preflight()` 的結果頁也附上
同一區塊。只有 `repository_path` 有值時才查詢；`fa/gui/app.py` 明確傳
`DEFAULT_DATABASE`。

以使用者回報的設定（`AZN` GB/GBP、2024-06-15 起）實測：

```
tradable: 2026-11-03 -> 2026-11-18
- 2026-11-03 之前沒有同時具備價格與匯率；最早有紀錄的日期是 2026-11-03
- 2026-11-18 之後沒有資料；最後有紀錄的日期是 2026-11-18
```

也就是說：618 筆異常其實來自「只有 12 個可交易日」的資料視窗。

## 異常分類顯示（修改 3）

`fa/gui/formatting.py::anomaly_summary_lines(anomalies, *, detail_limit=50)`
先按 `kind:` 前綴彙總（`missing-price × N`、`missing-fx × N`，依首次出現排序），
再列前 50 筆原文，最後補「（共 N 筆，僅顯示前 50）」。GUI 的「異常」頁改用這個
檢視；原始 `run.anomalies` 不變，報表／JSON 仍輸出完整清單。

### 硬化（審查 P1-A…D、P2）

| 項目 | 修正 |
| --- | --- |
| P1-A 未與請求期間取交集 | 窗口改為 `[max(data, spec.start), min(data, spec.end)]` |
| P1-B 倒置窗口 | `data_start > data_end` 或 `window_start > window_end` → `None` + 訊息 |
| P1-C 部分缺資料仍宣稱完整 | `CoverageCheck.complete=False`，GUI 標「部分標的缺資料」 |
| P1-D 無路徑開預設 DB | `repository_path` 必填，`None` → `ValueError` |
| P2 market 混用 | `price_date_range(ticker, market=…)` |
| P2 off-by-one 訊息 | 改為邊界語意（見上） |
| P2 「可交易日」過強 | 訊息與 GUI 皆標「非 PIT」 |
| P2 快取過期 | key 加入 DB `st_mtime_ns` |

硬化補丁由審查者提供（`coverage_hardening.patch`，5 檔 +181/−33），以 `1d10989`
為基準，`git apply --check` 通過。

## 測試

| 檔案 | 覆蓋 |
| --- | --- |
| `tests/test_data_coverage.py`（14） | 必填路徑、窗口裁切、disjoint → None、partial → `complete=False`、market 隔離、訊息邊界、空庫、唯讀 |
| `tests/test_gui_backtest_view.py::CoverageHintTests`（3） | 缺資料窗口、完整窗口、partial 標示 |
| `tests/test_gui_formatting.py::AnomalySummaryTests`（4） | 分組、截斷、空清單、`detail_limit=0` |
| `tests/test_gui_backtest_view.py::F5AnomalyViewTests`（1） | 異常頁先顯示分組 |

驗證：`tests.test_data_coverage tests.test_gui_backtest_view` → 61 tests OK；
全量 **`Ran 1561 tests in 311.089s OK`**；`compileall` 0；`git diff --check` 0；
production DB 前後 SHA-256 相同。

## 修改 4：`.NDX` 的 ingestion（2026-11-26）

基準索引不再依賴分析頁的即時抓取，而是與其他標的一樣寫進 `market_prices`：

* `fa/data/qdii_market.py::SYMBOL_OVERRIDES` 新增 `".NDX": "^NDX"`；策略
  `spec_json["benchmark"]` 的 `.NDX` 因此解析到 Yahoo 的 `^NDX`。
* `fa/utils/calendars/__init__.py::_EXCHANGE_NAMES` 新增 `"NIM": "US"`：
  `^NDX` 的 `exchangeName` 是 `NIM`（Nasdaq Global Indexes），沒有這個對照時
  市場會留成 `NIM`，US 行事曆與 `DataAccess._check_market` 都無法接受。
* `scripts/ingest_market_data.py` 新增 `--benchmarks`（預設 `.NDX`），索引與
  標的一起交給 `update_prices()`，因此 `available_at`／`source` 與修訂帳本
  完全走既有的 Price Pipeline；執行後會印出
  `benchmark .NDX: market=US currency=USD`，若該幣別沒有匯率也會提示。
* 沒有把新浪等即時報價寫進資料庫；PIT 語意仍由 `available_at` 決定。

實測（暫存庫，2023-11-27 … 2026-11-25，`--years 3`）：

```
window: 2023-11-26 … 2026-11-25
prices: downloads=1 inserted=753 updated=0 revisions=0
  .NDX: 753 bars 2023-11-27 … 2026-11-25 [US/USD]
fx: downloads=1 inserted=778 updated=0 revisions=0
  USD: 778 rates 2023-11-27 … 2026-11-25
  benchmark .NDX: market=US currency=USD
EXIT=0
```

另外做過 1 年 smoke（`--years 1`，251 bars，2025-11-26 … 2026-11-25），
只證明路徑可用；要覆蓋 2024-06-15 起的回測需要上面 3 年窗口。

`.NDX` 以 USD 計價，人民幣換算仍需要 USD 匯率；補齊前基準曲線在缺匯率的
交易日會留空並記 `benchmark-missing-fx`，這是既有規則，不是新缺陷。

**exit code（P2-1）**：`--benchmarks` 預設仍是 `.NDX`，但 `complete` 只要求
`--tickers` 與 `--currencies`；指數抓不到只印警告（
`benchmark .NDX: 沒有寫入任何價格紀錄`），不會讓一次成功的股票/FX 匯入
回傳 1。help 也註明 `--benchmarks ""` 可關閉。

## 測試（修改 4）

| 檔案 | 覆蓋 |
| --- | --- |
| `tests/test_ingest_market_data.py`（9） | `.NDX → ^NDX`、`NIM → US`、預設與逗號 list、`--benchmarks` 併入 `PriceRequest`、benchmark 失敗不影響 exit code |
| `tests/test_backtest_benchmark.py::BenchmarkIndexTests`（2） | 以 `.NDX`/US/USD 種子資料得到完整 levels、無 `benchmark-unavailable`、進入 `equity_curve` |

驗證（本批）：全量 **`Ran 1572 tests in 316.969s OK`**（Python 3.10.9）；
`compileall` 0；`git diff --check` 0；production DB 前後 SHA-256 相同
（`4E00F246…5BBF545`）。1561 → 1572 的 +11 就是
`test_ingest_market_data` 9 個加 `BenchmarkIndexTests` 2 個。

## 尚未處理（後續修改項）

1. GBp 正規化（修改 5）：AZN 仍以「便士」數值標成 GBP，報酬率不受影響，但股數與單價
   差 100 倍；改寫已存 close 會改變 `data_fingerprint` 與既有 `run_id`，需要獨立的
   資料版本批次。
2. 資料補齊：`scripts/ingest_market_data.py --years 3 --currencies USD,GBP` 尚未在
   production DB 執行；目前 FX 只有 2026-11-03 之後 17 天，`.NDX` 也還沒寫入
   production DB（只在暫存庫驗證）。

## 資料庫狀態

production DB `data/database/fund_analyzer.db`：schema 7、價格 5 107 筆、
`fx_rates` 51 筆、`strategy_backtest_runs` 15 筆、`official_nav` 1 187 筆、
`estimation_runs` 40 筆（後兩者含使用者近日的即時執行）。
本次全量測試前後 SHA-256 相同（`4E00F246FBE043C2EEA77FE23527A63DF6F504B32F63848D405CDA11B5BBF545`），
測試不寫 production DB。
