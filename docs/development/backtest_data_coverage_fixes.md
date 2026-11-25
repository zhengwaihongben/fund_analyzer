# 回測資料覆蓋：基準訊息的修正紀錄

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
tests.test_gui_performance` → 55 tests OK；全量 `Ran 1539 tests in 316.493s OK`；
`compileall` 0；`git diff --check` 0。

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
inspect_data_coverage(spec, *, repository_path=None) -> CoverageCheck
CoverageCheck(tradable_start, tradable_end, messages)
```

- 使用 `Repository.price_date_range(ticker)` 與 `fx_date_range(currency)`（新方法，
  只回 `MIN/MAX`，不做 PIT 判定），取每個標的「價格與匯率都有」的交集；
  `tradable_start`／`tradable_end` 是所有標的交集的最早／最晚可交易日。
- 無價格、無匯率、整個視窗都沒有資料時，`messages` 會逐條列出原因。
- **不阻擋執行**：它回答「資料庫裡有沒有這些日期」，不是引擎的 PIT 判定。

GUI：`BacktestWindow._coverage_check(form)` 以表單鍵快取結果，`start_preflight()`
與 `submit()` 都會更新「執行前檢查」頁的 `資料覆蓋` 區塊；`_render_preflight()`
的結果頁也附上同一區塊。只有 `repository_path` 有值時才查詢，避免任何呼叫端
意外打開 production DB；`fa/gui/app.py` 明確傳入 `DEFAULT_DATABASE`。

以使用者回報的設定（`AZN` GB/GBP、2024-06-15 起）實測：

```
tradable: 2026-11-03 -> 2026-11-18
- 2024-06-15 → 2026-11-03 之間沒有同時具備價格與匯率（最早可交易日 2026-11-03）
- 2026-11-18 → 2026-11-25 之間沒有資料（最後可交易日 2026-11-18）
```

也就是說：618 筆異常其實來自「只有 12 個可交易日」的資料視窗。

## 異常分類顯示（修改 3）

`fa/gui/formatting.py::anomaly_summary_lines(anomalies, *, detail_limit=50)`
先按 `kind:` 前綴彙總（`missing-price × N`、`missing-fx × N`，依首次出現排序），
再列前 50 筆原文，最後補「（共 N 筆，僅顯示前 50）」。GUI 的「異常」頁改用這個
檢視；原始 `run.anomalies` 不變，報表／JSON 仍輸出完整清單。

## 尚未處理（後續修改項）

1. `.NDX` 的 ingestion（修改 4）：仍需要 `--benchmarks` 與 `market_prices` 寫入路徑。
2. GBp 正規化（修改 5）：AZN 仍以「便士」數值標成 GBP，報酬率不受影響，但股數與單價
   差 100 倍。
3. 資料補齊：`scripts/ingest_market_data.py --years 3 --currencies USD,GBP` 尚未執行；
   目前 FX 只有 2026-11-03 之後 17 天。

## 資料庫狀態

production DB `data/database/fund_analyzer.db`：schema 7、價格 5 107 筆、
`fx_rates` 51 筆、`strategy_backtest_runs` 15 筆、`official_nav` 1 187 筆、
`estimation_runs` 40 筆（後兩者含使用者近日的即時執行）。
本次全量測試前後 SHA-256 相同（`4E00F246…B5BBF545`），測試不寫 production DB。
