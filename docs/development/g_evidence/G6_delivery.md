# G6 證據：研究交付與唯讀硬化

執行環境：Windows 10（19045）、Python 3.10.9、`unittest`。
正式資料庫：`data/database/fund_analyzer.db`，schema 11，SHA-256
`e713fb44ffad9d05b39a5401e97ba371c2f51d33ab5622c993c18283b4e94013`
（20 筆回測、6,612 筆價格）。本批未開啟正式庫寫入。

## 1. 交付內容

| 類型 | 檔案 |
|---|---|
| 新增（研究交付） | `fa/reporting/research_bundle.py`、`fa/reporting/research_svg.py` |
| 新增（升級服務） | `fa/application/database_admin.py`、`scripts/upgrade_database.py` |
| 修改 | `fa/data/database/connection.py`（WAL 感知唯讀、`allow_old_schema`）、`fa/data/database/__init__.py`（匯出兩個例外）、`fa/application/research_reports.py`（`export_research_bundle`、單一唯讀連線）、`fa/gui/experiment_window.py`／`fa/gui/validation_window.py`（「匯出研究包」）、`fa/reporting/research_report.py`（`_date` 接受字串日期） |
| 文件 | `docs/technical_specification/G/07_g6_research_delivery.md`、本文件、`G/README.md` |
| 示範腳本 | `scripts/g6_gui_demo.py`、`scripts/_win_capture.py`（共用截圖） |
| 測試 | `tests/test_research_svg.py`、`tests/test_research_bundle.py`、`tests/test_readonly_wal.py`、`tests/test_database_admin.py`、`tests/test_gui_research_bundle.py` |

## 2. 唯讀與 WAL（G6-2）

`connect(read_only=True)` 以 `file:…?mode=ro` 開啟（OS 層唯讀），並額外設
`PRAGMA query_only = ON`。WAL 規則：

* `-wal` 存在且大小 > 0：要求 `-shm` 可讀，否則丟
  `ReadOnlyWALUnavailable`（訊息指向升級腳本），不退回 `immutable=1`。
* `-wal` 不存在或 0 byte：允許 `mode=ro&immutable=1`，並在日誌記錄原因。
* 舊 schema：`DatabaseUpgradeRequired`，訊息為
  `python scripts/upgrade_database.py --database "…" --yes`。

`tests/test_readonly_wal.py`（5 個測試）證明：有 WAL 有 `-shm` 時看得到最新資料
（`schema_version` 11、`SELECT COUNT(*)` = 2）；把 `-shm` 刪掉後同一個複本被拒，
來源資料庫與 `-wal` 的 SHA-256 不變、也沒有建立新的 `-shm`；0 byte WAL 可讀；
唯讀連線執行 `CREATE TABLE` 會得到 `sqlite3.OperationalError`。

## 3. 明確升級（G6-3）

以 `data/database/fund_analyzer.db.bak-20261126`（schema 7）的複本實測：

```
$ python scripts/upgrade_database.py --database copy.db --dry-run
目前 schema：7；目標 schema：11
待套用 migration：8、9、10、11
新增資料表：data_update_runs、strategy_versions、research_experiments、
            research_experiment_runs、validation_studies、validation_folds、validation_trials
exit=0（資料庫未變）

$ python scripts/upgrade_database.py --database copy.db
尚未升級：請加 --yes 確認（會先建立備份）。
exit=2

$ python scripts/upgrade_database.py --database copy.db --yes
備份：copy.db.bak-20261128T143500Z
before sha256：271d2db272bb01cab8bda3a1af8699722ef1caa74eb9d80bc5b8b866650bbd6d
after  sha256：52ccf4123828e0b6270e5546f7d2cb4a18570cae27167535a33ca6f9fa1980c1
新 schema：11
資料列數：market_prices=5107、strategy_backtest_runs=16、strategy_backtest_equity=7421、…
exit=0

$ python scripts/upgrade_database.py --database copy.db --yes
已是最新版本，未做任何變更。
exit=0（不再備份）
```

升級後既有資料表的列數不變（`schema_version` 由 7 變 11，因此列數比對排除該
bookkeeping 表；`tests/test_database_admin.py` 會另外用原始 SQL 確認版本列）。

## 4. 研究包（G6-1）

`scripts/g6_gui_demo.py` 在暫存資料庫上跑 2 組參數組合（`drift_threshold`
0.0／0.05），從實驗視窗按「匯出研究包」，得到：

```
status: 已建立研究包：…/output/research/bundles/experiment_b23545bdd478403e96064b4b15893c0b.zip
charts 2; runs 2
```

解壓後目錄（本文件旁的 `G6/sample_bundle/`）：

```
variant_demo/
├── manifest.json        1,014 bytes
├── report.md            3,576 bytes（十段式報告，原始結果／研究彙總／文字解讀）
└── charts/
    ├── scatter.svg      1,183 bytes（參數 × 選定指標）
    └── scatter_secondary.svg  1,177 bytes（單軸實驗的第二指標）
```

`manifest.json` 內容（節錄）：

```json
{
  "bundle_version": 1,
  "kind": "experiment",
  "source_id": "experiment_b23545bdd478403e96064b4b15893c0b",
  "created_at": "2026-11-28T14:22:00+00:00",
  "git_commit": "f9e06250…",
  "schema_version": 11,
  "report": {"relative_path": "report.md", "sha256": "60b2760389512073…", "size": 3576},
  "charts": [{"relative_path": "charts/scatter.svg", …}, …],
  "run_ids": ["…", "…"],
  "data_fingerprints": ["…"],
  "warnings": []
}
```

`verify_bundle()` 重新計算每個檔案雜湊並回傳 manifest。測試另外證明：改一個 byte、
刪檔、加檔、改 manifest 版本或路徑，都會丟 `BundleIntegrityError`。

## 5. GUI（G6-4）

* 實驗視窗「視覺化」頁與驗證視窗「Walk-Forward」頁各有一個獨立的匯出列，
  同時保留「匯出研究報告」與「匯出研究包」；按鈕分別是 `export_report()` 與
  `export_bundle()`。
* 兩者都經 `WorkerBridge`；狀態列顯示 zip 路徑；失敗顯示
  `型別: 訊息`（`tests/test_gui_research_bundle.py` 斷言不含 `Traceback`）。
* `fa/gui/experiment_window.py` 與 `fa/gui/validation_window.py` 沒有
  `import sqlite3`、`from fa.data` 或 `Repository(`（G5 的匯入守門測試仍在）。

截圖：

* `G6/bundle_export.png`（1296×884）：實驗視窗匯出後，狀態列顯示研究包路徑。
* `G6/bundle_verify.png`（876×459）：`verify_bundle` 的內容。G6 沒有產品內建
  的驗證視窗，這個視窗由 `scripts/g6_gui_demo.py` 直接顯示回傳值，標題也寫明
  是示範腳本；正式驗證入口是 `fa.reporting.research_bundle.verify_bundle()`。

## 6. 測試結果

| 模組 | 測試數 | 結果 |
|---|---|---|
| `tests/test_research_svg.py` | 9 | OK |
| `tests/test_research_bundle.py` | 15 | OK |
| `tests/test_readonly_wal.py` | 5 | OK |
| `tests/test_database_admin.py` | 13 | OK |
| `tests/test_gui_research_bundle.py` | 4 | OK |
| 五個模組合跑 | 46 | OK |

全套：

```
python -m unittest discover -s tests -t .
Ran 1959 tests in 634.597s
OK
```

`python -m compileall -q fa tests scripts fund_analyzer.py fund_analyzer_gui.py` → 0；
`git diff --check` → 0；正式資料庫 SHA-256 與 schema 未變（見開頭）。

## 7. 驗收對照（G6-A01…A12）

| 編號 | 結果 | 證據 |
|---|---|---|
| G6-A01 | 通過 | `fa/data/database/schema.py` 無 diff；正式庫 schema 11 |
| G6-A02 | 通過 | `G6/sample_bundle/`：report + 2 SVG + manifest（kind／source／run_ids／fingerprints／schema／commit） |
| G6-A03 | 通過 | `verify_bundle` 回傳 manifest（`G6/bundle_verify.png`） |
| G6-A04 | 通過 | `tests/test_research_bundle.py` 的竄改／刪檔／加檔／manifest 版本測試 |
| G6-A05 | 通過 | `tests/test_research_svg.py`：失敗紅 ×／缺值空心／斜線格／「N 失敗」 |
| G6-A06 | 通過 | `tests/test_readonly_wal.py::test_a_live_wal_is_visible` |
| G6-A07 | 通過 | `tests/test_readonly_wal.py::test_a_missing_shm_file_is_refused`（雜湊不變、不建 `-shm`） |
| G6-A08 | 通過 | `tests/test_g5_readonly.py::test_a_schema_seven_copy_is_refused` |
| G6-A09 | 通過 | 本文件 §3；`tests/test_database_admin.py` 的 dry-run／未確認／`--yes`／非最新 `--to` 拒絕測試 |
| G6-A10 | 通過 | 本文件 §3 的重複升級；`tests/test_database_admin.py` 幂等測試 |
| G6-A11 | 通過 | 本文件 §5；`tests/test_gui_research_bundle.py` |
| G6-A12 | 通過 | 本文件 §6 與交付包的 ZIP 驗證紀錄（本次環境 0 skip；若審查環境顯示 skipped=1，那是 `skipUnless` 的環境前置未滿足——凍結基準、Tk 顯示或 Windows ACL 能力——不是產品失敗） |

## 8. 已知限制

1. SVG 與 Tk Canvas 不共用繪圖程式；P5 起兩邊改共用
   `fa/reporting/chart_geometry.py` 的 view-model（標記、顏色、幾何位置一致），
   只剩 SVG 固定版面的縮放差異。
2. 有未 checkpoint WAL 且缺 `-shm` 時，所有唯讀檢視一律拒絕；使用者要先關閉
   寫入者或執行升級腳本（腳本會連 `-wal` 一起備份）。
3. 升級備份（含 `-wal`／`-shm`）會讓暫存用量接近兩倍，且不自動清理。
   P5 起升級會回報備份檔案數與大小，並預設只保留最近 3 份（`--keep-backups`
   可調，`0` = 不清理）；拒絕訊息與指南見
   `docs/guides/troubleshooting.md` 的同名章節。
4. 研究包不含原始價量資料；要重現結果需要同一個資料庫與相同的
   `data_fingerprint`。
5. `verify_bundle` 沒有產品內建 UI，目前是函式與測試入口；若需要 GUI 驗證畫面，
   屬下一個批次。

## 9. 審查修正（2026-11-28）

| 編號 | 問題 | 修正 | 驗證 |
|---|---|---|---|
| P1 | `upgrade_database(..., to_version=9)` 仍升到 11：函式只把 `to_version` 用在降級/未知檢查，`connect()` 一次套用全部遷移，`applied < target` 也接受超過目標 | 採方案 1：`to_version` 只接受 `None` 或 `SCHEMA_VERSION`，其他值丟 `UpgradeError("目前只支援升級到最新 schema 11")`；CLI `--to` help 改為「只接受 11」 | `tests/test_database_admin.py::test_a_partial_target_is_refused_and_nothing_changes`（檔案雜湊、列數、schema 皆不變）、`test_the_latest_version_is_still_accepted` |
| P3-1 | `read_manifest` 用 `int(payload.get("schema_version") or 0)`，非數字會丟 `ValueError` 而非 `BundleIntegrityError` | 先轉型再 `try/except (TypeError, ValueError)`，統一套成 `BundleIntegrityError` | `tests/test_research_bundle.py::test_a_non_numeric_schema_version_is_rejected` |
| P3-2 | `_backup` 是檔案複製，不是 SQLite 一致快照 | 規格 §6 與限制明寫「升級前必須關閉 GUI 與所有寫入者」；改用 backup API 列為未來工作 | `docs/technical_specification/G/07_g6_research_delivery.md` §6 |
| P3-3 | G6-A12 的全量有 1 skip 未說明 | A12 註明 skip 來源是 `skipUnless` 環境前置（凍結基準／Tk 顯示／Windows ACL），本次環境 0 skip | 本文件 §7 |

**編號說明**：本表沿用 2026-11-28 審查報告的編號（P1、P3-1～P3-3）。P2 為同批審查中已於同一修正批次處理、未單獨列為表列的項目；原始審查紀錄見 `review_records/` 與 G6 交付包，故編號不連續。

## 10. P3 追記（2026-11-29）

- A3：研究包 manifest 新增 `environment`（Python／Tk／`fa` 版本、套件版本、git commit／失敗原因）與 `data_snapshot`；舊包向後相容，`verification_warnings` 回報缺少欄位；`verify_bundle(..., strict=True)` 可把 warnings 升級為失敗。
- A4：`data_snapshot` 記錄 `market_prices`／`fx_rates` 的列數與 canonical SHA-256，以及按 ticker／currency 的 series digest；不含原始價量，`verify_research_bundle(..., database_path=...)` 可與同一個資料庫比對。
- A5：`scripts/verify_research_bundle.py`（exit 0／1／2）與 GUI「驗證研究包」入口；`G6/sample_bundle` 驗證結果 `驗證：OK（3 個檔案，雜湊全部相符）`，warnings 兩條（缺 environment／data_snapshot），`資料快照：skipped`；竄改複本回 `驗證：FAILED`、exit 1；缺檔回 `錯誤：找不到研究包`、exit 2。
- 測試：21 + 7 + 3 = 31 全過；`P3: ALL CHECKS PASSED`（spec §10）。
