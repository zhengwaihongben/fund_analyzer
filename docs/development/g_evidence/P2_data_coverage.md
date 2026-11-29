# P2 — data coverage（B11 + A1 + A2）證據

環境：2026-11-29（UTC）；Windows；Python 3.10.9；工作目錄
`C:\Users\user\Desktop\Finance\codes\alipay_funds\fund_analyzer`。
基準 commit：P1 `fbc09df4162a2302103eefedd6149c932a35e8b4`（tag `g-stage-20261129`）。
P2 交付 commit：本文件所在的 commit（`git rev-parse HEAD`，交付報告附上）。

## 1. B11 — FX 分母改為基準交易日曆

| 項目 | 數值 |
| --- | --- |
| 視窗 2023-11-27 … 2026-11-26 週間日 | 784 |
| 同視窗美股基準交易日（`benchmark_sessions`） | **753** |
| GBP 回填前（新分母） | rows 18（視窗內 17）、covered 17/753 = 0.022576、`poor` |
| GBP `missing_start` | 2023-11-27 … 2026-11-02、736 個交易日 |
| 歷史口徑（G1/A04） | 766 個週間日 vs 735 個美股交易日、GBP 0.9936（複本） |

`fx_pipeline.previous_fx_session` 語意不變（仍是週一至週五，只服務下載邊界）；
覆蓋分母改用 `benchmark_sessions(start, end, calendar_for)`，規格見
`docs/technical_specification/G/02_g1_data_management.md` §4.1。

`python scripts/p2_verify.py` 的 C1（`benchmark_sessions` 存在、`weekday_sessions` 已移除）、
C2（長度 753）、C4（GBP `expected_sessions = 753`）皆 PASS。

## 2. A1 — benchmark coverage

正式庫唯讀查詢 `coverage_report(benchmarks=[".NDX"])`：

```
CoverageRow(scope='benchmark', key='.NDX', market='US', currency='USD', rows=752,
            expected_sessions=753, covered_sessions=752, coverage=0.99867197875166,
            status='good', missing_dates=(2026-11-25,))
```

- `.NDX` 752/753 = 0.9987、`good`，與 G1 追記的 752 筆一致。
- GUI（`fa/gui/data_management_window.py`）四個頁籤標題：
  `資料覆蓋（價格／匯率／基準）`、`缺口（價格／匯率／基準）`、`更新`、`更新紀錄`。
- 更新頁籤有「基準指數」輸入欄（`benchmark_var`）；`coverage_rows` 的基準列 scope
  文字為「基準」（`_SCOPE_TEXT["benchmark"]`）。
- `tests/test_coverage.py`（20）、`tests/test_data_management.py`（27）、
  `tests/test_gui_data_management.py`（15）涵蓋 benchmark scope、別名正規化與 GUI 傳遞。

## 3. A2 — GBP/CHF 正式庫回填

### 3.1 備份（A2-01）

`data/database/backups/fund_analyzer_20261129T033142Z.db`

| 檔案 | bytes | SHA-256 |
| --- | --- | --- |
| `fund_analyzer_20261129T033142Z.db` | 14,471,168 | `e713fb44ffad9d05b39a5401e97ba371c2f51d33ab5622c993c18283b4e94013` |
| `fund_analyzer_20261129T033142Z.db-wal` | 0 | `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855` |
| `fund_analyzer_20261129T033142Z.db-shm` | 32,768 | `fd4c9fda9cd3f9ae7c962b0ddf37232294d55580e1aa165aa06129b8549389eb` |

`backup_manifest.json` 已寫入同目錄（`created_at_utc`、`source_path`、
`source_sha256_before = e713…`、`files`、`row_counts_before`，A2 後補上
`production_sha256_after`、`update_id`）。複本 `PRAGMA integrity_check` = `ok`、
`foreign_key_check` 空、row counts 與前置表相同；備份檔與 manifest 不進版控。

### 3.2 複本回填與驗收（A2-02）

命令：`python scripts/p2_a2_backfill.py verify-copy --copy <backup.db> --window 2023-11-27:2026-11-26 --currencies GBP,CHF --retries 3`

| 幣別 | rows | expected | covered | coverage | status |
| --- | --- | --- | --- | --- | --- |
| GBP（前） | 18 | 753 | 17 | 0.0226 | poor |
| CHF（前） | 18 | 753 | 17 | 0.0226 | poor |
| GBP（後） | 779 | 753 | 752 | 0.9987 | good |
| CHF（後） | 779 | 753 | 752 | 0.9987 | good |

- `run_update`：`ok=True`、`status="completed"`、`inserted=1522`、`updated=0`、
  `revisions=0`、`errors=[]`、`skipped={}`；`data_update_runs` 紀錄 status `completed`。
- 其他幣別：USD 回填前後皆 779 列、內容 digest
  `bd3fdbf393228d8735302ce0762895aa2b5ec12b1f6f28ddd77a15fd04266d1e` 不變；
  回填後 CNY 仍 0 列。
- `fx_rates` 無重複列、無 NULL／非正值（dup 0 / null 0）；`schema_version` 仍 11；
  `integrity_check` = ok。
- 還原演練（A2-04，在複本上）：以備份覆蓋複本、刪除 `-wal`/`-shm` 後
  SHA-256 回到 `e713…`，row counts 與 manifest 相同 → `RESTORE-REHEARSAL: OK`。
- 結論：`COPY: OK`。

### 3.3 正式庫寫入（A2-03）

`python scripts/p2_a2_backfill.py apply --db data/database/fund_analyzer.db --backup <backup.db> --window 2023-11-27:2026-11-26 --currencies GBP,CHF --i-have-authorisation`

| 項目 | 寫入前 | 寫入後 |
| --- | --- | --- |
| DB SHA-256 | `e713fb44ffad9d05b39a5401e97ba371c2f51d33ab5622c993c18283b4e94013` | `d94c8009f850bb871a74b770b72835e62e9f2ace773bca66cec783aea45475f2` |
| `market_prices` | 6,612 | 6,612 |
| `fx_rates` | 815 | **2,337** |
| `strategy_backtest_runs` | 20 | 20 |
| `strategy_versions` | 0 | 0 |
| `research_experiments` | 0 | 0 |
| `validation_studies` | 0 | 0 |
| `data_update_runs` | 0 | **1** |
| `schema_version` 最大值 | 11 | 11 |
| 表數 | 30 | 30 |

- `run_update`：`ok=True`、`status="completed"`、`inserted=1522`、`updated=0`、
  `revisions=0`、`errors=[]`、`skipped={}`、`update_id=e586c4845b2b4e49a84627d3ba8db87e`。
- GBP/CHF：rows 779、covered 752/753、coverage 0.9987、status `good`。
- `data_update_runs.window_start`／`window_end` 記的是實際下載 segment
  （2023-11-27…2026-11-02），不是請求窗的 2026-11-26；11-03…11-26 的既有列未重抓。
- USD 內容 digest 不變（同 3.2）；CNY 0 列；dup 0 / null 0；`integrity_check` = ok。
- 結束輸出：`PRODUCTION: OK`。

### 3.4 已知差異（誠實記錄）

- 覆蓋率為 752/753 = 0.9987，而非 1.0：缺少的交易日是 `2025-04-21`，
  且**所有**幣別（含未回填的 USD）都缺同一天，屬資料庫既有缺口，不是 P2 引入。
  規格 §5.4／§5.5 的硬性條件是 `coverage >= 0.95`、status `good|warning`，兩者皆滿足；
  `rows ≈ 779` 與 `fx_rates = 815 + 1522 = 2,337` 與規格預期一致。
- 未修改 `fa/backtesting/**`；未改 schema；未動 `dist/` 既有 zip。

## 4. A2 驗收對照

| id | 條件 | 證據 |
| --- | --- | --- |
| A2-01 | 備份完成、每個檔案 SHA/bytes/UTC、複本 integrity ok | §3.1、`backup_manifest.json` |
| A2-02 | 複本 GBP/CHF coverage ≥0.95、其他幣別不變、無重複/NULL | §3.2 |
| A2-03 | 正式庫寫入後 coverage ≥0.95、schema 11、其他表不變、`data_update_runs`=1、前後 SHA/counts | §3.3 |
| A2-04 | 失敗即停止＋備份還原＋還原演練 | §3.2 還原演練 `RESTORE-REHEARSAL: OK` |
| A2-05 | Yahoo FX、單次 GET、30 s 逾時、來源不可用不寫正式庫 | 規格 §5.7；本次來源可用，未觸發 |
| A2-06 | 可重跑唯讀驗收命令與期望輸出、P2 前後 SHA | §3.3 與 §5 命令 |

## 5. 命令與輸出摘要（可重跑）

```powershell
python scripts/p2_a2_backfill.py backup --db data/database/fund_analyzer.db --out data/database/backups
python scripts/p2_a2_backfill.py verify-copy --copy data/database/backups/fund_analyzer_20261129T033142Z.db --window 2023-11-27:2026-11-26 --currencies GBP,CHF --retries 3
python scripts/p2_a2_backfill.py apply --db data/database/fund_analyzer.db --backup data/database/backups/fund_analyzer_20261129T033142Z.db --window 2023-11-27:2026-11-26 --currencies GBP,CHF --i-have-authorisation
python scripts/p2_a2_backfill.py restore --db data/database/fund_analyzer.db --backup data/database/backups/fund_analyzer_20261129T033142Z.db
python scripts/p2_a2_backfill.py verify --db data/database/fund_analyzer.db --window 2023-11-27:2026-11-26 --currencies GBP,CHF
python scripts/p2_verify.py --phase after
python -m unittest tests.test_coverage tests.test_data_management tests.test_gui_data_management tests.test_fx_pipeline tests.test_data_backfill -q
python -m compileall -q fa tests scripts
git diff --check
```

`restore` 子命令的實際還原演練在 3.2 的複本上執行（正式庫未觸發還原）。

## 6. 未解問題

- B12 依使用者決定「之後再決定」，未實作，已記錄於 `docs/development/backlog.md`。
- 無網路不可用問題（Yahoo FX 於本次執行可用）。
