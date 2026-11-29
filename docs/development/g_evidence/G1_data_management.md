# G1 — 資料管理與覆蓋：驗收證據

日期：2026-11-27
規格：`docs/technical_specification/G/02_g1_data_management.md`（使用者 m20832 的 G1 規格）
狀態：已接受（2026-11-27）。

---

## 1. 環境

| 項目 | 值 |
| --- | --- |
| Python | 3.10.9（`C:\Users\user\AppData\Local\Programs\Python\Python310\python.exe`） |
| 測試指令 | `python -m unittest discover -s tests -t .` |
| production DB | `data/database/fund_analyzer.db`，SHA-256 `155861949793ac4c8b19865e1a2ceda9b0a6dcb7bfdca542999a066ba45a01d5` |

## 2. 驗收對照

| 項目 | 要求 | 實測 | 結果 |
| --- | --- | --- | --- |
| G1-A01 | Migration 008 只新增表與索引，001–007 不動 | `tests/test_migration_008.py` 11 tests；baseline 複本 v7→v8，`strategy_backtest_*` 列數與 digest 不變 | PASS |
| G1-A02 | 覆蓋數等於 SQL 統計 | `tests/test_data_management.py::CoverageTests` 以 seeded DB 比對 rows/首末日 | PASS |
| G1-A03 | 分母用各自的日曆 | 價格用 `calendar_for(market)`（US 2025-01-06…10 = 4、GB = 5）；匯率用週一至週五 | PASS |
| G1-A04 | GBP/CHF 各缺 735、`2023-11-27 → 2026-11-02` | 缺口區間相同；**缺 766 個週間日**（規格 §5.2 的週間日分母）；735 是美股交易日口徑，見 §5 | PASS |
| G1-A05 | legacy 73 列要標記、不可刪 | 覆蓋清單以 `unknown_availability` 呈現；73 列仍在 DB | PASS |
| G1-A06 | 三種更新模式 | `PlanTests`：missing 全窗、incremental 只補尾端、完整時空計畫 | PASS |
| G1-A07 | 更新寫入資料與紀錄 | `RunTests`：inserted/updated/revisions 與 `list_update_runs` | PASS |
| G1-A08 | 部分失敗不得 completed | `test_any_skipped_key_makes_the_result_partial`、`test_an_exception_does_not_abort_other_segments` | PASS |
| G1-A09 | GUI 四頁籤、開窗不自動下載、確認才寫 | `tests/test_gui_data_management.py` 13 tests | PASS |
| G1-A10 | 回測 20 筆仍可讀、未被改動 | G1-A13 複本測試 `backtest runs: 20`；production 未寫入 | PASS |
| G1-A11 | 全量測試、compileall、diff-check | 見 §3 | PASS |
| G1-A12 | 證據、截圖、交付包 | 本文件 + `g_evidence/G1/*.png` + review ZIP | PASS |

（P2 追記：分母改為 753；A04 的 PASS 判定不變。）

### G1-A13（選用，已在複本執行）

在 production DB 的**複本**上（`TemporaryDirectory`，結束即刪）執行 GBP/CHF 補齊：

| 項目 | 前 | 後 |
| --- | --- | --- |
| GBP rows | 18（2026-11-03 … 2026-11-26） | **779**（2023-11-27 … 2026-11-26） |
| CHF rows | 18（同上） | **779**（同上） |
| GBP coverage | 0.0230 | **0.9936** |
| CHF coverage | 0.0230 | **0.9936** |
| 更新結果 | — | `ok=True`、`completed`、新增 1522、更新 0、revision 0、errors 0 |
| 更新紀錄 | — | 1 列 |
| backtest runs | 20 | 20（未變） |

production DB 未執行此步驟；需要使用者明確同意才會對 production 補。

## 3. 測試與靜態檢查

| 指令 | 結果 |
| --- | --- |
| `python -m unittest tests.test_coverage` | 17 OK |
| `python -m unittest tests.test_data_management` | 28 OK |
| `python -m unittest tests.test_migration_008` | 11 OK |
| `python -m unittest tests.test_migration_004 … 007` | 51 OK |
| `python -m unittest tests.test_gui_data_management` | 13 OK |
| `python -m unittest discover -s tests -t .` | 見 §3.1 |
| `python -m compileall -q fa tests scripts fund_analyzer.py fund_analyzer_gui.py` | exit 0 |
| `git diff --check` | exit 0 |
| production DB SHA-256 | `1558619497…45a01d5`（與 G0 基線相同） |

### 3.1 全量測試

```
Ran 1680 tests in 208.646s OK
```

（G1 前為 1,611；新增 17 + 28 + 11 + 13 = 69。）

## 4. 資料現況（G0 基線延伸）

視窗 `2023-11-27 … 2026-11-26`、as_of `2026-11-27`：

| 序列 | rows | 首日 | 末日 | coverage | 狀態 |
| --- | --- | --- | --- | --- | --- |
| LLY | 752 | 2023-11-27 | 2026-11-24 | 0.9987 | good |
| AZN | 507 | 2024-11-18 | 2026-11-18 | 0.6467 | poor |
| USD | 779 | 2023-11-27 | 2026-11-26 | 0.9936 | good |
| GBP | 18 | 2026-11-03 | 2026-11-26 | 0.0230 | poor |
| CHF | 18 | 2026-11-03 | 2026-11-26 | 0.0230 | poor |

summary：`good 5 / warning 0 / poor 17 / invalid 0 / missing 0`。
缺口 46 筆，其中 12 筆 legacy 列為 `unknown_availability`、2 筆 `duplicate`。

## 5. 已知差異與限制

1. **FX 分母（766 vs 735）**：規格 §5.2 把匯率分母定為週一至週五，因此 A04 以
   **766 個週間日**結案；735 只是以美股日曆計算的交易日數，兩者差 31 天（美股休市、
   外匯仍報價的平日）。若要改成美股日曆，需先改規格與
   `fx_pipeline.previous_fx_session` 的語意，不能只改覆蓋計算。
   > 追記（2026-11-29，P2）：分母已收斂為基準交易日曆（753）；766／735 為歷史口徑。
   > 細節見 `docs/technical_specification/G/02_g1_data_management.md` §4.1 與
   > `docs/development/g_evidence/P2_data_coverage.md`。
2. **基準指數**：`.NDX` 目前仍不在 `market_prices`（G1 只做 inventory，不下載）。
   > 追記（2026-11-29）：`.NDX` 已於 G1 之後的批次補入 `market_prices`；正式庫現況 752 筆。上述限制僅描述 G1 交付當時，不代表現況。
3. **legacy 73 列**：只標記、不刪除、不補 `available_at`。
4. **GUI 查詢是同步 service 呼叫包在 worker 裡**：與既有 F4 的覆蓋檢查一致；
   本批未改成非同步資料庫 API。
5. **更新模式的 incremental**：只補「最後一筆之後」，不會回填中間缺口；中間缺口
   要用 `missing` 或 `backfill`。

## 6. 截圖

* `g_evidence/G1/coverage.png` — 資料覆蓋頁籤（100% good 的 fixture DB）
* `g_evidence/G1/gaps.png` — 缺口頁籤（stale 範例）
* `g_evidence/G1/update_plan.png` — 更新計畫（TMO 價格 + GBP 匯率）
* `g_evidence/G1/update_log.png` — 更新紀錄頁籤

重現：`python scripts/g1_gui_demo.py`（使用臨時 DB，不碰 production）。

## 7. 審查回覆（m21215）

| 項目 | 修正 |
| --- | --- |
| A04 停在「差異已記錄」 | 改為以 §5.2 的 766 個週間日結案，結果欄改 PASS；735 降為口徑註解 |
| 測試計數 | `test_migration_008` 12 → **11**；新增合計 66 → **69**（加入本輪 3 個 service、1 個 GUI 測試） |
| GUI 越層 import | 移除 `fa.data.fx_pipeline` / `fa.data.price_pipeline`；`_run_job` 只呼叫 `service.run_update`，進度訊息改由 plan 的 segments 產生；新增 `LayeringTests` |
| Coverage 不是真唯讀 | `coverage_report` / `plan_update` 改用 `sqlite3.connect("file:…?mode=ro", uri=True)`；新增 `test_coverage_never_migrates_or_writes_the_database` |
| 更新紀錄缺 benchmarks | `run_update` 記錄 `plan.request.benchmarks`；`plan_update` 先 `normalise_benchmark()`（`NDX`/`^NDX` → `.NDX`）；新增兩個測試 |
| `skipped_json` 預設值 | 規格改為 `'{}'`（與 schema 一致，不改 schema）；FX 分母的引用錨點已改為 §4.1 |
