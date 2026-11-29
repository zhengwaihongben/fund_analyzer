# QDII-D1：持倉來源、revision 與 PIT 語意

本批（QDII-D1）把 QDII 持倉從「只有一份 head 快照」升級為「可追溯的
revision 帳本＋四態 PIT」，並補上匯入／稽核腳本與四層 coverage。NAV 公式、
未覆蓋權重不重新正規化、Shapley 分攤與正式／估算 NAV 的語意全部不變。

## 1. 範圍

- 新增 schema v12（3 張表、6 個既有表的新欄位、舊資料回填）。
- 新增 `fa/data/database/holdings_history.py`（revision 身分與序列化）。
- `Repository` 新增 revision／mapping API；`save_snapshot` 保留舊回傳值，
  但同時追加 revision。
- PIT 由布林 `look_ahead_safe` 改為四態 `LookAheadStatus`，另加嚴格模式。
- `holdings_scope` 四值、`total_reported_weight`、四層 coverage。
- 新增 `scripts/import_qdii_holdings.py`、`scripts/audit_qdii_holdings.py`。

## 2. Schema v12

`SCHEMA_VERSION = 12`，`MIGRATION_012` 為 append-only：

| 表 | 內容 |
|---|---|
| `holdings_snapshot_revisions` | 每筆 revision 的完整 provenance（`disclosure_date_type`、`disclosure_source`、`disclosure_confidence`、`disclosure_evidence`、`disclosure_checked_at`、`source_url`、`source_record_id`、`fetched_at`、`available_at`、`raw_payload_hash`、`raw_payload_path`、`holdings_scope`、`total_reported_weight`），`UNIQUE(snapshot_id, revision_no)` |
| `holdings_revision_assets` | revision 當下的持股明細，PK `(revision_id, asset_id)`，另存 `asset_type_source`／`asset_type_confidence` 讓分類可追溯 |
| `asset_symbol_mappings` | PK `(asset_id, provider)`；`provider_symbol`、`mapping_source`、`mapping_version`、`mapping_status` |

既有表新增欄位：`holdings_snapshots.disclosure_date_type`（預設 `unknown`）、
`holdings_scope`（預設 `unknown_scope`）、`current_revision_id`；
`estimation_runs.holdings_revision_id`、`holdings_pit_status`、`strict_pit`；
`estimation_results.holdings_coverage`／`price_coverage`／`fx_coverage`。

回填規則（`connection._backfill_holdings_revisions`，在 v12 交易內）：

- 每筆既有 snapshot 建一筆 `revision_no = 1` 的 revision；
- `disclosure_date_type` 由 `disclosure_date_estimated` 推得
  （`1` → `estimated`、`0` → `unknown`，**永不回填成 `observed`**）；
- `holdings_scope` 只在 migration 內由持股數決定：≤10 → `top10`、
  >10 → `partial`，**永不回填成 `full_portfolio`**；runtime 不會自動升級 scope；
- revision assets 的 `asset_type_source = 'legacy:unknown'`；
- provenance 時間欄位（`fetched_at`／`available_at`）留 `NULL`，不複製
  `created_at`；
- `SYMBOL_OVERRIDES` 種入 mapping 表（`mapping_source='legacy:override-table'`、
  `mapping_version='v1'`）。

寫入路徑的保護：writable `connect()` 在 `0 < stored_version < SCHEMA_VERSION`
時，先備份 `<db>.bak-<UTC>` 與既有 `-wal`／`-shm`，再套 migration；migration
完成後執行 `PRAGMA integrity_check` 與 `foreign_key_check`，失敗即
`DatabaseError("資料庫遷移後完整性檢查失敗: …")`。唯讀路徑仍然只拒絕舊 schema，
不會自動遷移。`scripts/upgrade_database.py` 與 `UpgradeReport` 會回報
`integrity：ok`。

## 3. Revision 身分（D1）

`fa/data/database/holdings_history.py` 定義雜湊輸入：canonical payload 為
`fund_code`、`quarter`、`holding_date`、`disclosure_date`、
`disclosure_date_type`、`source`、`source_url`、`source_record_id`、
`holdings_scope`、`disclosure_evidence` 與依 `asset_id` 排序的資產陣列（每筆含
`asset_id`/`name`/`ticker`/`identifier`/`weight`/`asset_type`/
`asset_type_source`/`asset_type_confidence`/`market`/`currency`），
以 `json.dumps(..., sort_keys=True, ensure_ascii=False, separators=(",", ":"))`
序列化後取 sha256（`content_digest`）。

> QD1-F3：`holdings_scope`、`disclosure_evidence`、`source_url`、
> `source_record_id` 自 2026-11-29 起納入 payload。同樣 `fetched_at` 下只修正
> scope 或證據也會產生新 `revision_id`，不會再出現「head 的 scope 被改、但
> revision 沒增加」的不一致。schema 12 之前的估算資料回填成 `revision_no = 1`
> 時沿用同一公式（正式庫當時尚未執行 v12 migration，沒有既有 revision 列要
> 遷移）。

- `revision_id = sha1(f"{fund_code}|{quarter}|{digest}|{fetched_at or ''}")[:20]`；
- `revision_no` 只在同一 `(fund_code, quarter)` 內遞增；
- 同內容且同 `fetched_at` 重跑 → 同一 `revision_id`，不新增 revision；
- 內容改變（例如權重 0.5 → 0.6，或 scope `top10` → `partial`）→ 追加
  `revision_no = 2`；
- **head 只前進（QD1-F2）**：以 `(disclosure_date, revision_no, created_at)`
  字典序比較，候選較新才更新 `holdings_snapshots.current_revision_id`；重匯較舊
  的 revision 只追加歷史，不會把 head 退回事後看來更舊的揭露日；
- `save_snapshot()` 仍回傳原本的 `snapshot_id`（同一季仍是一列 head）。

`Repository` 提供 `save_snapshot_revision`、`load_snapshot_revisions`、
`snapshot_revision_as_of`（參數 `day: datetime.date`，回傳
`HoldingRevision | None`）與 mapping 的 `save_symbol_mapping`／
`load_symbol_mapping`／`list_symbol_mappings`。`snapshot_as_of()` 讀 head 時
會帶回目前 revision 的完整 provenance（type／scope／source／evidence／
fetched_at／available_at／raw payload），不再落回預設值（QD1-F1）；revision
資產讀取時 join `asset_symbol_mappings`，填入 `Asset.provider_symbol` 與
`mapping_status`。

匯入腳本（`scripts/import_qdii_holdings.py`）在 `--apply` 時為每個資產寫入
`asset_symbol_mappings`：`mapping_source='import'`、`mapping_version='1'`、
`mapping_status='mapped'`、`provider_symbol` 取 ticker（QD1-F4）。

## 4. 披露型別、provenance 與原始 payload（D3／D6）

`HoldingSnapshot` 新增 `disclosure_date_type`、`disclosure_source`、
`disclosure_confidence`、`disclosure_evidence`、`disclosure_checked_at`、
`holdings_scope`、`total_reported_weight`、`source_url`、`source_record_id`、
`fetched_at`、`available_at`、`raw_payload_hash`。

- `observed`：必須同時有 `disclosure_source` 與 `disclosure_evidence`，否則
  `HoldingValidationError`；
- `estimated`：自動補 `disclosure_source='rule:quarter_end+21'`、
  `disclosure_confidence=0.3`；
- `unknown`：不假造來源；
- 相容鏡像：`disclosure_date_estimated` 由型別推導（`observed` → `0`，
  `estimated`／`unknown` → `1`），程式不得單獨寫它；UI／JSON 讀
  `disclosure_date_type`。

原始 payload 存檔（`scripts/import_qdii_holdings.py`）：檔案寫到
`data/qdii_raw/<fund>/<quarter>_<UTC>.json`（`.gitignore` 已排除），DB 只存
sha256 與相對於 repo root 的 POSIX 路徑；檔案上限 2 MB，超過只存 hash。檔案
遺失時稽核回報 `raw_missing`，不靜默略過。兩支稽核腳本
（`audit_qdii_holdings.py`、`audit_qdii_data_quality.py`）對每筆 revision
檢查 `raw_payload_hash` 與 `raw_payload_path`，固定 reason code：

- `raw_hash_invalid`：hash 非空但不是 64 位小寫 hex（舊版把路徑寫進 hash 欄的
  遺留資料）；
- `raw_missing`：path 非空但檔案不存在（相對 repo root 解析）；
- `raw_absent`：兩欄皆空（v12 回填的舊列，無原始檔可考；僅供資訊，不算失敗）。

前兩者會讓兩支稽核都回傳非 0。

## 5. PIT 四態與嚴格模式

`resolve_pit_status(*, disclosure_date, disclosure_date_type, target_date,
available_at=None, disclosure_source="", disclosure_evidence="")`
（位於 `fa/models/estimation.py`，`fa/data/qdii_pit.py` re-export）：

| 條件（依序） | 結果 |
|---|---|
| 缺 `disclosure_date` | `unknown` |
| `disclosure_date` 或 `available_at` 晚於目標日 | `unsafe` |
| `estimated` | `estimated-disclosure` |
| `observed` 且有來源＋證據 | `verified-safe` |
| `observed` 但缺來源或證據 | `unknown` |

`select_point_in_time(holdings, target_date, *, strict=False)` 保留舊欄位
`look_ahead_safe`（歷史語意不變），另回傳 `pit_status`、
`disclosure_date_type`、`revision_id`、`revision_no`、`available_at`。嚴格模式
只保留 `verified-safe`，可退回更早的已驗證季度，但**永不把 estimated 當成
observed**；沒有可用季度時回傳 `insufficient-data`。

入口：`estimate_qdii_nav(..., strict_pit=False)`、
`fa.application.estimation.run_estimate(..., strict_pit=False)`、CLI
`--qdii-strict-pit`、GUI 勾選「嚴格 PIT（僅用已驗證披露日）」（預設關閉）。
`estimation_runs.strict_pit` 與 `holdings_pit_status` 記錄每次執行實際使用的
模式與狀態。

## 6. `holdings_scope` 與已揭露權重（D2）

四個值：`top10`、`partial`、`full_portfolio`、`unknown_scope`。執行時依持股數
推導 ≤10 → `top10`、>10 → `partial`；`full_portfolio` **只能由匯入者明確宣告**，
未宣告時為 `unknown_scope`。`_assemble` 同時回傳
`total_reported_weight = sum(weights)`，GUI 顯示「口徑：部分揭露 · 已揭露權重
67.33%」，`scope_text` 對 `partial`／`unknown_scope` 分別顯示「部分揭露」／
「口徑未知」。

## 7. 四層 coverage（D4）

`PortfolioReturnResult` 新增 `holdings_coverage`、`price_coverage`、
`fx_coverage`、`valuation_coverage`；分母一律是「已揭露權重」
（`Σ weights`），不重新正規化。舊 `coverage_ratio` 保留，等於
`valuation_coverage`。`AssetReturnResult` 新增 `price_usable`、`fx_usable`，
價格與匯率分開判斷。

`valuation_coverage < MIN_VALUATION_COVERAGE_FOR_POINT_ESTIMATE (0.10)` 時只
降級並顯示，`QualityReport.reason` 帶固定代碼 `low-valuation-coverage`，
本批不拒絕估算（硬拒絕留 QDII-D3）。GUI 品質區塊顯示「覆蓋：已揭露 X%／
有效價格 Y%／有效匯率 Z%／可估值 V%（未覆蓋 U%）」。

## 8. 資產分類與 symbol mapping（D8／D9）

`AssetType` 新增 `equity_etf`、`bond`、`money_market`、`fund`、`derivative`、
`other`；`parse` 不再把 `bond`／`fund` 別名成 `bond_etf`／`etf`。
`SUPPORTED_ASSET_TYPES` 只新增 `equity_etf`，因此 `bond`／`fund` 進入未支援
狀態、不估值，且警告「因資產類型無法確認而未估值」，權重不會被靜默丟棄。

`Asset` 新增 `identifier`、`asset_type_source`、`asset_type_confidence`、
`provider_symbol`、`mapping_status`，讓分類來源可追溯（例如
`source-declared:股票投资明细`、信心度 0.9）。symbol mapping 以
`asset_symbol_mappings` 優先，`SYMBOL_OVERRIDES` 降為 fallback；用到 fallback
時 run record 記 `mapping_fallback_used`。

## 9. 匯入與稽核

```bash
# 匯入（預設 dry-run；--apply 才寫入）
python scripts/import_qdii_holdings.py --database data/database/fund_analyzer.db \
  --fund 017436 --csv holdings.csv --quarter 2026Q3 \
  --holding-date 2026-09-30 --disclosure-date 2026-10-21 \
  --disclosure-type observed --disclosure-source eastmoney \
  --disclosure-evidence "sha256:<原文摘要>" --scope top10 --apply

# 稽核（--strict 遇到 estimated／unknown 回傳 1）
python scripts/audit_qdii_holdings.py --database data/database/fund_analyzer.db
python scripts/audit_qdii_holdings.py --database data/database/fund_analyzer.db --json
```

拒絕條件（exit 2）：`observed` 缺 source／evidence、權重總和 > 1、重複
`asset_id`、schema < 12（先跑 `scripts/upgrade_database.py`）。成功輸出一行
`IMPORT: OK revision_id=… revision_no=… quarter=… scope=…`。

## 10. 驗收對照

| 交付 | 測試 |
|---|---|
| revision 身分／PIT 邊界 | `tests.test_qdii_holdings_history` |
| migration v12／回填／備份／完整性 | `tests.test_migration_012` |
| PIT 四態與嚴格模式 | `tests.test_qdii_pit_strict` |
| scope 四值 | `tests.test_qdii_scope` |
| 四層 coverage | `tests.test_qdii_coverage_layers` |
| 資產分類／mapping | `tests.test_asset_mapping` |
| 匯入腳本 | `tests.test_import_qdii_holdings` |
| 稽核腳本 | `tests.test_audit_qdii_holdings` |
| GUI／JSON 品質提示 | `tests.test_gui_qdii_d1` |
| 既有行為不回歸 | `tests.test_qdii`、`tests.test_database`、`tests.test_analysis/test_nav_estimator_v2`、`tests.test_gui_estimation_view`、`tests.test_cli` |

一鍵驗收：`fund_analyzer_improvement/specs/qdii_d1_check.ps1`（20 項）。
在 Windows PowerShell 5.1 直接執行時，`python -c` 內含雙引號的 `$Code`
會被原生參數傳遞破壞（例如 `print(",".join(...))` 變成
`print(,.join(...))`），造成假 FAIL；以 UTF-8 暫存 `.py` 檔改寫 `Py()` 後
20 項全過（`QDII-D1: ALL CHECKS PASSED`）。這是 harness 的 PowerShell 版本
問題，不是專案程式缺陷。

## 11. 回滾

程式面：`git revert` 本批 commit。資料面：migration 前的
`<db>.bak-<UTC>`（含 `-wal`／`-shm`）可原樣覆蓋回去；正式庫在本批未被寫入，
`scripts/upgrade_database.py` 只在明確執行時才遷移。回復後
`SCHEMA_VERSION` 與程式版本需一致（v11 程式讀 v12 庫會被拒絕）。
