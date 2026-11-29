# G6：研究交付與唯讀硬化

狀態：**已接受（2026-11-28）**。

本文件對應 2026-11-28 的批次提案（規格 m24697）。G6 不新增研究指標、不改回測語意，
處理的是 G5 留下的三個缺口：

1. 研究結果只有 Markdown 與 Tk Canvas 圖，沒有可獨立驗證的交付包。
2. 唯讀連線在 WAL 尚未 checkpoint 時，可能讀到過期快照（或誤用 `immutable=1`）。
3. 資料庫升級只能靠「開啟舊庫」被動觸發，升級前沒有備份、沒有 dry-run、沒有紀錄。

## 1. 範圍與不變量

* 唯讀就是唯讀：任何檢視、匯出、驗證流程都不得建立資料表、套用遷移或寫入檔案。
* 研究包只重排已保存的結果：報告文字、圖、manifest 全部由既有資料產生，
  不得重跑回測、不得重算指標。
* 統計與圖的語意與 G3–G5 相同；失敗與缺值必須看得見，不得以 0 或空白代替。
* 升級是明確動作：需要 `--yes`，先備份，套用後比對資料列數。
* 不得改動 `fa/backtesting/**`、`data_fingerprint`、`run_id`、G1–G5 的統計定義，
  不新增依賴、不使用網路。

## 2. 模組邊界

| 模組 | 職責 | 限制 |
|---|---|---|
| `fa/reporting/research_svg.py` | 以純字串產生 SVG 圖 | 只讀輸入，不開 DB、不用時間戳 |
| `fa/reporting/research_bundle.py` | manifest 格式與完整性驗證 | 不產生檔案內容，只寫／驗 manifest |
| `fa/application/research_reports.py` | 匯出研究包與單篇報告 | 一律唯讀連線，必須有明確 `repository_path` |
| `fa/application/database_admin.py` | 升級規劃、備份、套用 | 只有 `upgrade_database(confirm=True)` 寫入 |
| `scripts/upgrade_database.py` | 命令列入口 | 預設 dry-run，加 `--yes` 才套用 |
| `fa/data/database/connection.py` | 唯讀開啟與 WAL 檢查 | 唯讀不得呼叫 `initialise()` |

## 3. 研究包（G6-1）

目錄結構：

```
output/research/bundles/<kind>_<source_id>/
├── manifest.json
├── report.md           # 十段式研究報告（與 G5 相同）
└── charts/
    ├── scatter.svg 或 timeline.svg
    └── heatmap.svg 或 is_oos.svg
```

`<kind>` 為 `experiment` 或 `validation`。`manifest.json` 至少包含：

| 欄位 | 內容 |
|---|---|
| `bundle_version` | 目前為 `1`；未知版本一律拒絕 |
| `kind` / `source_id` | 研究類型與 ID |
| `created_at` | UTC ISO 時間（只記在 manifest，不進圖） |
| `git_commit` / `schema_version` | 產生時的程式版本與資料庫版本 |
| `report` / `charts` | 每個檔案的 `relative_path`、`sha256`、`size` |
| `run_ids` | 這份研究引用到的回測 `run_id` |
| `data_fingerprints` | 每個 `run` 的 `data_fingerprint` |
| `warnings` | 摘要中的警告（含 `insufficient_sample`） |
| `environment` | （P3）產生環境：`python_version`、`python_implementation`、`platform`、`tk_version`、`fa_version`、`packages`、`git`（commit 與失敗原因） |
| `data_snapshot` | （P3）資料切片引用：`market_prices`／`fx_rates` 的 `rows`／`sha256` 與 price／fx series digest；不含原始價量 |

`verify_bundle(directory, *, strict=False)` 重新計算所有雜湊，並拒絕：缺少檔案、多出檔案、
內容不符、manifest 版本不認得、路徑含 `..` 或絕對路徑。驗證過程不開 DB、不改檔案。
P3 起舊包（沒有 `environment`／`data_snapshot`）仍可讀取，但 `verification_warnings()`
會回報缺少欄位；`strict=True` 時這些警告升為 `BundleIntegrityError`。

## 4. SVG 圖（G6-1）

| 函式 | 內容 | 必備元素 |
|---|---|---|
| `scatter_svg` | 參數 × 指標散點 | 完成實心、重用淺色、失敗紅 ×、缺值空心圓、頁尾「失敗 N／缺值 M」 |
| `heatmap_svg` | 兩軸熱圖 | 缺值斜線格＋「—」、格內失敗紅點與「N 失敗」、圖例 |
| `timeline_svg` | fold 訓練／測試時間軸 | 訓練淺色、測試深色、失敗 fold 紅框、F1… 標籤 |
| `is_oos_svg` | IS / OOS 成對長條 | 缺值留空、標數值、跨 0 時畫零線 |

輸出必須 deterministic：同一份輸入產生相同位元組。文字一律經 `html.escape`。

## 5. 唯讀連線與 WAL（G6-2）

`connect(path, read_only=True)` 的行為：

1. 沒有 `path` → `DatabaseError("唯讀連線需要明確的資料庫路徑…")`。
2. 檔案不存在 → 直接報錯，不得建立新檔。
3. 版本低於 `SCHEMA_VERSION` → `DatabaseUpgradeRequired`，訊息指向
   `python scripts/upgrade_database.py --database "…" --yes`；不得自動遷移。
4. `-wal` 存在且大小 > 0 時，`-shm` 必須存在且可讀；否則
   `ReadOnlyWALUnavailable`（「資料庫有未 checkpoint 的 WAL…」）。
   這種情況**不得**退回 `immutable=1`。
5. `-wal` 不存在或為空時，才允許 `mode=ro&immutable=1`，並記錄警告。

`PRAGMA query_only = ON` 只是第二道防線，OS 層唯讀由 URI 的 `mode=ro` 保證。

## 6. 明確升級（G6-3）

* `plan_upgrade(path)`：唯讀開啟（允許舊 schema），回傳 `UpgradePlan`
  （目前版本、目標版本、待套用遷移、會建立的資料表），不寫入任何東西。
* `upgrade_database(path, *, to_version=None, confirm=False, backup_dir=None,
  keep_backups=3)`：
  - `confirm=False` → `UpgradeNotConfirmed`；
  - `to_version` 只接受 `None` 或目前 `SCHEMA_VERSION`（11）；其他值一律
    `UpgradeError("目前只支援升級到最新 schema 11")`，不會偷偷升到別處
    —— 底層 `connect()` 一次套用全部註冊遷移，做不到「停在 9」；
  - 等於目前 → `already latest` 報告，不備份；
  - 先複製 `<db>.bak-<UTC>`（含 `-wal`、`-shm`）並記錄前後 SHA-256；
  - 套用後重新統計資料列數，既有資料表（`schema_version` 除外）的列數必須不變；
  - 套用並通過列數比對後，`prune_backups()` 按 `<db>.bak-<UTC>` 時間戳分組，
    只保留最近 `keep_backups` 組（預設 3；`0` = 不清理），報告會帶備份大小與
    清理清單；任何失敗路徑都不會刪除備份；
  - 備份是檔案層複製，不是 SQLite 一致快照：升級前必須關閉 GUI 與所有寫入者；
    改用具名 `backup` API（Python `sqlite3.Connection.backup`，底層 `sqlite3_backup_*`）列為未來工作。
* `scripts/upgrade_database.py --database PATH [--to 11] [--dry-run] [--yes] [--backup-dir DIR] [--keep-backups N]`：
  - `--to` 只接受 11（help 文字已寫明），其他值離開碼 1 並印出上述錯誤；
  - 未加 `--yes` 且非 `--dry-run` → 印出計畫，離開碼 2；
  - `--dry-run` → 印出計畫，離開碼 0，資料庫不動；
  - 成功 → 印出舊/新版本、備份路徑與大小（檔案數、MB）、前後 SHA-256 與資料列數；
    清理舊備份時另印「已清理 N 份較舊備份（保留最近 N 份）」。

## 7. GUI（G6-4）

* 實驗視窗與驗證視窗各加一個「匯出研究包」按鈕，經 `WorkerBridge` 執行，
  完成後狀態列顯示 zip 路徑，失敗顯示 `型別: 訊息`（不顯示 traceback）。
* GUI 不直接匯入 `Repository` 或 `sqlite3`，輸出與錯誤處理都走應用層。
* 檢視視窗遇到舊 schema 時只提示升級指令，不觸發遷移。

## 8. 測試

| 檔案 | 數量 | 覆蓋 |
|---|---|---|
| `tests/test_research_svg.py` | 9 | 四種圖的失敗/缺值標記、跳脫、determinism、缺口斷線 |
| `tests/test_research_bundle.py` | 15 | manifest 格式、雜湊、竄改/刪除/新增、非數字 schema_version、force、zip、不寫 DB |
| `tests/test_readonly_wal.py` | 6 | 有 WAL 有 `-shm`、有 WAL 無 `-shm`（含復原步驟訊息）、0 byte WAL、寫入被拒、來源雜湊不變 |
| `tests/test_database_admin.py` | 17 | 規劃、未確認、dry-run、備份、列數、幂等、非最新目標拒絕、最新目標接受、腳本離開碼、備份保留與清理 |
| `tests/test_gui_research_bundle.py` | 4 | 按鈕存在、worker 呼叫、路徑顯示、錯誤格式 |

## 9. 驗收（G6-A01…A12）

| 編號 | 條件 |
|---|---|
| G6-A01 | `schema.py` 未改、未新增 Migration；schema 仍為 11 |
| G6-A02 | 研究包含報告、至少 2 張 SVG、manifest（kind／source／run_ids／fingerprints／schema／commit） |
| G6-A03 | `verify_bundle` 回傳相同 manifest |
| G6-A04 | 竄改任一檔案、刪檔、加檔、改 manifest（含非數字 schema_version）→ `BundleIntegrityError` |
| G6-A05 | SVG 的失敗／缺值標記與 G5 canvas 一致，且沒有隱藏任何組合 |
| G6-A06 | 有未 checkpoint WAL 且有 `-shm` 時，唯讀看得到最新資料列 |
| G6-A07 | 有 WAL 但缺 `-shm` → `ReadOnlyWALUnavailable`，來源雜湊不變、不建立 `-shm` |
| G6-A08 | schema 7 唯讀開啟 → `DatabaseUpgradeRequired`，訊息指向升級腳本 |
| G6-A09 | `plan_upgrade` 與 `--dry-run` 不改檔案；`--to` 非 11 一律拒絕且檔案不變；`--yes` 由 7 升到 11 後 20 筆 run／6,612 筆價格不變 |
| G6-A10 | 升級前存在備份；重複升級回報 already latest 且不再備份 |
| G6-A11 | GUI 匯出經應用層、無 `Repository`／`sqlite3` 匯入、錯誤無 traceback |
| G6-A12 | 全套測試、`compileall`、`git diff --check`、ZIP 驗證（entries／size／SHA-256） |

## 10. 已知限制

1. SVG 以固定版面繪製，與 Tk Canvas 的像素座標不同；P5 起兩邊共用
   `fa/reporting/chart_geometry.py` 的 view-model，同一結果的標記、顏色與幾何
   位置一致（SVG 仍按固定版面縮放），版面變更只需改一處。
2. 有未 checkpoint WAL 且缺 `-shm` 時，唯讀一律拒絕；使用者需先關閉寫入者或
   執行升級腳本（腳本會一併備份 `-wal`）。P5 起拒絕訊息直接列出三步復原方式，
   另見 `docs/guides/troubleshooting.md` 的「A read-only copy fails with an
   uncheckpointed WAL」與 `docs/guides/usage.md` 的唯讀複本說明。
3. 升級備份會讓資料庫暫存用量接近兩倍；P5 起備份會回報檔案數與大小，並在升級
   成功後預設只保留最近 3 份（`--keep-backups` 可調，`0` = 不清理）。
4. 研究包不包含原始價量資料；重現需要同一個資料庫與 `data_fingerprint`。
   P3 起 manifest 另記 `data_snapshot`（表／序列 digest），可直接用
   `scripts/verify_research_bundle.py --database` 核對同一資料切片。
5. GUI 一次匯出會開一個唯讀連線；多個報告同時匯出沒有共用連線。
   P3 起另提供 `scripts/verify_research_bundle.py` 與 GUI「驗證研究包」入口
   （報告與歷史頁籤），本限制已解除。

## 11. P3 追記（2026-11-29）

- A3 provenance：manifest 新增 `environment`（`python_version`、`python_implementation`、
  `platform`、`tk_version`、`fa_version`、`packages`、`git`）與 `data_snapshot`；
  非 git 目錄匯出仍成功，`git_commit` 為 `unknown` 並在 manifest 記錄原因，
  `verification_warnings()` 產生對應警告；`verify_bundle(directory, *, strict=False)`
  在 strict 下把警告升為 `BundleIntegrityError`。
- A4 data_snapshot：`fa/reporting/data_reference.py` 以 canonical JSON bytes 計算
  `market_prices`／`fx_rates` 的 `rows` 與 `sha256`，並按 ticker／currency 分組記
  `series`；`repository.snapshot_price_rows`／`snapshot_fx_rows` 只讀查詢，不嵌入原始價量。
- A5 驗證入口：`scripts/verify_research_bundle.py PATH [--database PATH] [--json] [--strict]`
  （exit 0／1／2）與 GUI「驗證研究包」視窗；舊包（無 environment／data_snapshot）仍可驗證，
  但會回報 warnings，`data_snapshot` 顯示 skipped。
- 測試：`tests/test_research_bundle.py` 21、`tests/test_verify_research_bundle.py` 7、
  `tests/test_gui_bundle_verify.py` 3（31 全過）；G6 交付的 `sample_bundle` 驗證輸出見
  `docs/development/g_evidence/G6_delivery.md` §10。
