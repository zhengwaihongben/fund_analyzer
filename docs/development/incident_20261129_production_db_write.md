# 事故記錄：正式資料庫被探測流程誤寫（2026-11-29）

本文件記錄 `data/database/fund_analyzer.db` 在 QDII-D1 探測期間被誤寫、後續清理與
驗證的完整事實。清理後的檔案已是新基線，但**不是** P6 迴圈結束時的
`2990086c…74fc17`（原因見 §5）。本機沒有該 SHA 的 pre-write 位元組副本，因此不得
再嘗試「還原舊 SHA」。

## 1. 摘要

| 項目 | 值 |
| --- | --- |
| 事件 | QDII-D1 探測流程把 017436 的估算結果、報價與匯率寫進正式庫 |
| 誤寫時間 | 2026-11-29 18:19–18:30（本地時間；UTC 10:19–10:30） |
| 發現方式 | t31 交貨報告自述 + t36 獨立稽核（`review_production_db_incident.md`）判定 REJECT |
| 第一次清理 | 刪除 3 筆估算 run 及其 inputs/results、85 筆 market_prices、10 筆 fx_rates；SHA `2d12a70c…`（仍非邏輯等價） |
| 第二次清理（t37） | 刪除殘留的 funds／holdings_snapshots／holdings／assets／official_nav／fx_revisions／sqlite_sequence 與 11-26 匯率值 |
| 清理後 bytes / SHA-256 | 20,885,504 B / `c5f4cb9bc23eef4cd55d363178edb8d456577ba66c5a7c025b575cab32159e22` |
| 清理前稽核備份 | `data/database/backups/incident_cleanup_20261129T124159Z/`（db、`-wal`、`-shm` + `manifest.json`） |
| 未執行 | VACUUM（captain 裁決：會再改 SHA 且不增加驗證價值）、schema 升級、P6 循環重跑 |

## 2. 誤寫內容（以 t36 稽核與 t37 量測為準）

探測用的是 `fa.analysis.nav_estimator.estimate_qdii_nav("017436", ...)`（`write=True` 預設），
連帶寫入：

- `estimation_runs` / `estimation_inputs` / `estimation_results`：3 筆（run id
  `508f55d52e1b490d85e55dc19d8b1125`、`7b6c0801d5e946cebe6e6b5ec61817c0`、
  `2f317c7ab96c4c5a81bd40f1e27dbae0`），時間 18:19:10、18:29:19、18:30:27。
- `funds`：`017436` 1 列。
- `holdings_snapshots`：`34b77de22362352df2f4` 1 列（fund 017436、2026Q3）。
- `holdings`：同一 snapshot 10 列（AAPL/AMZN/AVGO/META/MRVL/MSFT/MU/NVDA/SMCI/SNDK）。
- `assets`：上述 10 個美股 asset 列。
- `official_nav`：`017436` 425 列。
- `market_prices`：85 列（10 個美股 ticker 的 8–9 個交易日，fetched_at 10:19Z）。
- `fx_rates`：10 筆 USD（9 筆既有 2026-11-16…11-26 被刷新、1 筆 2026-11-27 新增）；
  其中 **2026-11-26 的 `rate` 被覆寫**：`6.650300025939941` →
  `6.664000034332275`（reviewer 在 t36 抓到；第一次清理只還原了列數與時間戳）。
- `fx_revisions`：新增 `revision_id=7`（USD 2026-11-26），`sqlite_sequence.fx_revisions`
  由 6 變 7。

正式庫當時仍是 schema 11 / 30 表：探測腳本直接以 `Repository(path)` 寫入，並未觸發
v12 migration；v12 直到這次都沒有寫進正式庫。

## 3. 第一次清理（不完整）

2026-11-29 11:26Z 先做了稽核備份 `backups/qd1_incident_20261129T112629Z/`，再刪掉
3 筆估算 run 與其 inputs/results、85 筆 market_prices、10 筆 fx_rates（期間一度多刪 9
筆 USD 列，已從備份補回）。結果 SHA `2d12a70c…`，計數看似回到 P6 基線（runs 69、
folds 14、trials 28…），因此當時誤以為「邏輯等價」。

t36 獨立稽核逐表 diff 後判定 **REJECT**：`funds`、`holdings_snapshots`、`holdings`、
`assets`、`official_nav`、`fx_revisions`、`sqlite_sequence` 仍有殘留，且 2026-11-26 的
USD 匯率值被改過。這表示第一次清理只看了「計數表」，漏掉沒有寫進 P6 期望清單的表。

## 4. t37 清理與驗證

### 4.1 備份（C1）

`data/database/backups/incident_cleanup_20261129T124159Z/`：

- `fund_analyzer.db`：20,885,504 B，SHA-256 `2d12a70c63ca09ccb37012671aaf2baea61a9eeaa8ecb7caa1ff58f55db91037`
- `fund_analyzer.db-wal`：0 B，SHA-256 `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855`
- `fund_analyzer.db-shm`：32,768 B，SHA-256 `fd4c9fda9cd3f9ae7c962b0ddf37232294d55580e1aa165aa06129b8549389eb`
- `manifest.json`：上述 bytes/SHA 與來源路徑

### 4.2 刪除與還原（C2–C5，實際輸出）

```
DELETED: {"assets": 10, "funds": 1, "fx_rates_updated": 9, "fx_revisions": 1,
          "holdings": 10, "holdings_snapshots": 1, "official_nav": 425}
```

- FK 安全順序：holdings → holdings_snapshots → official_nav → funds → assets（刪前確認
  已無 holdings 引用）→ fx_revisions → `sqlite_sequence` 7→6 → fx_rates 9 列 UPDATE。
- fx_rates 的 9 列（USD 2026-11-16…11-26）之 `rate`、`retrieved_at`、`fetched_at` 全部
  取自 P6 前備份 `backups/p6_20261129T072155Z/fund_analyzer.db`。
- 沒有 VACUUM（C6）。

### 4.3 逐表差集（C7，與 P6 前備份比對）

非 P6 表：**added=0、removed=0、內容完全相同**（以逐列排序後的 SHA-256 比對），包含
`fx_rates`（2337）、`funds`（1）、`holdings_snapshots`（1）、`holdings`（10）、
`assets`（10）、`official_nav`（1188）、`market_prices`（6612）、`price_revisions`
（912）、`estimation_runs`/`estimation_inputs`/`estimation_results`（各 43）、
`funds`、`data_update_runs`（1）、`fx_revisions`（6）、`sqlite_sequence`（見下）。

P6 增量：

```
strategy_backtest_runs: 20 -> 69 (+49)
strategy_definitions: 0 -> 3 (+3)
strategy_versions: 0 -> 3 (+3)
research_experiments: 0 -> 1 (+1)
research_experiment_runs: 0 -> 4 (+4)
validation_studies: 0 -> 2 (+2)
validation_folds: 0 -> 14 (+14)
validation_trials: 0 -> 28 (+28)
```

P6 附帶表（只有新增列，沒有刪除）：

```
strategy_backtest_metrics: 20 -> 69 (+49)
strategy_backtest_quality: 6 -> 55 (+49)
strategy_backtest_orders: 8155 -> 9855 (+1700)
strategy_backtest_trades: 4895 -> 6595 (+1700)
strategy_backtest_rebalances: 2475 -> 3484 (+1009)
strategy_backtest_equity: 10125 -> 25567 (+15442)
```

### 4.4 結構與殘留（C8–C9，實際輸出）

```
integrity_check: ok
foreign_key_check: []
schema_version: 1..11（沒有 12）
tables: 30
017436 remaining: funds 0 / holdings_snapshots 0 / official_nav 0 /
                  estimation_runs 0 / estimation_inputs 0 / estimation_results 0
fx 2026-11-27: 0
fx_revisions: count 6, max(revision_id) 6
sqlite_sequence: fx_revisions=6, price_revisions=912
USD 2026-11-26: rate=6.650300025939941,
                retrieved_at=fetched_at=2026-11-26T14:51:24.631696Z
```

### 4.5 最終基線（C10）

```
bytes: 20,885,504
sha256: c5f4cb9bc23eef4cd55d363178edb8d456577ba66c5a7c025b575cab32159e22
```

## 5. 為何回不到 `2990086c…74fc17`

- 本機沒有該 SHA 的 pre-write 位元組副本：`backups/p6_20261129T072155Z/` 是 P6 **之前**的
  `d94c8009…`；`review_P4/` 內備份亦為 `d94c8009…`；暫存探測副本全部是誤寫之後的檔案。
- 依 captain 裁決不執行 VACUUM：頁面配置（free pages）與檔尾 padding 不會因邏輯刪除而
  回到 P6 時的排列，因此即使資料列完全等價，SHA 也不會相同。
- 重建（重跑 P6 循環）會再寫入大量列並改變更多 SHA，風險更高，已排除。

結論：以「與 P6 前備份逐表等價 + P6 增量正好符合」作為驗收基礎，新基線 SHA 由
reviewer 在 t40 獨立驗收後決定是否 ACCEPT。

## 6. 防再犯

1. **探測、測試、演練一律用 DB 複本**：先 `Copy-Item data/database/fund_analyzer.db*`
   到 `%TEMP%` 或 `data/database/tmp/`，所有寫入都指向複本；不得對正式庫開啟可寫連線。
2. **寫入工具需 `--allow-production`**：`fa/data/database/guard.py::is_production_database`
   與 `require_writable` 已接入 `scripts/p6_empirical_loop.py`（apply/restore）、
   `scripts/p2_a2_backfill.py`（apply/restore）、`scripts/import_qdii_holdings.py`、
   `scripts/upgrade_database.py`（非 `--dry-run`）、`scripts/ingest_market_data.py`、
   `scripts/backtest_report.py`（run）。目標是正式庫且沒有旗標 → 印出原因並 exit 2。
3. **讀取一律唯讀**：稽核與查詢用 `sqlite3` 的 `mode=ro` 或 `Repository(..., read_only=True)`；
   不要用可寫的 `Repository(path)` 只為了讀資料（會觸發 `initialise()` 自動遷移）。

細節與範例見 `docs/development/database_safety.md`；guard 測試在
`tests/test_production_db_guard.py`（18 tests）。
