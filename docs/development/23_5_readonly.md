# 估值讀取路徑的唯讀契約（P4, 2026-12-05）

## 問題

`fa/application/estimation.py` 的兩個讀取入口原本用可寫連線開庫：

```python
Repository(Path(db_path) if db_path else DEFAULT_DATABASE, allow_production=True)
```

`connect()` 在可寫模式下無條件跑 `initialise(conn)`，即使沒有任何 migration
待套用也會開一個 `BEGIN IMMEDIATE` 寫入交易。因此「只是看歷史」這個動作：

- 對 schema 落後的資料庫會**就地遷移**（把使用者的檔案改掉）；
- 會建立 `schema_version` 等表，甚至對本不存在的路徑**新建空檔案**；
- 在只讀媒體、備份檔、正式庫副本上會直接失敗。

這與本專案「歷史不可覆寫、讀取不寫入」的不變量衝突，也正是
`tests/test_application_estimation.py::StoredModeReadOnlyTests` 兩條紅燈的根因。

## 契約

1. `load_estimate()` 與 `list_estimates()` 一律以 `read_only=True` 開庫；
   SQLite 以 `mode=ro` 開啟檔案、並設 `PRAGMA query_only = 1`，
   由作業系統層擋掉寫入（不只是「剛好沒寫」）。
2. 讀取路徑**永不**執行 migration、**永不**建表、**永不**建立資料庫檔案。
3. 資料庫檔案不存在時視為「空庫」：`load_estimate()` 拋 `LookupError`、
   `list_estimates()` 回 `[]`——與舊行為對呼叫端一致，但不再產生副作用。
4. schema 落後（`MAX(version) < SCHEMA_VERSION`）時，讀取直接拋
   `DatabaseUpgradeRequired`，由使用者明確執行
   `python scripts/upgrade_database.py --database <path> --yes` 升級，
   不在背景下改寫檔案。

## 實作位置

- `fa/application/estimation.py:171-179` — 新增 `_open_read_only()`：
  路徑不存在回 `None`（空庫語意），否則 `Repository(path, read_only=True)`。
- `fa/application/estimation.py:181-197` — `load_estimate()` 走唯讀開啟；
  `None` 時拋 `LookupError`，不再先建庫。
- `fa/application/estimation.py:218-229` — `list_estimates()` 走唯讀開啟；
  `None` 時回 `[]`。
- `fa/data/database/connection.py`、`fa/data/database/repository.py` **未改動**：
  唯讀能力本來就在 `connect(read_only=True)` 裡，本次只是把讀取入口接上去。

## 測試

- `tests/test_application_estimation.py:832-841`
  `test_b2_4_08_a_read_never_runs_initialise` — 讀取期間 `initialise`
  呼叫次數為 0（原本釘住「會跑一次」，改釘新契約）。
- `tests/test_application_estimation.py:879-901`
  `test_b2_4_08_a_read_opens_a_read_only_connection` — 觀察
  `Repository(read_only=True)` 與 `PRAGMA query_only == 1`，取代原本的
  「可寫連線」契約；其餘斷言（row/table/version 不變）保留。
- `tests/test_application_estimation.py:903-931`
  `test_a_stale_database_is_not_migrated_by_a_read` — 把版本退一級、
  加一顆 `legacy_marker` 表後讀取：拋 `DatabaseUpgradeRequired`，且
  `MAX(version)`、`sqlite_master` 表集合、`PRAGMA schema_version` 三個
  維度前後完全一致。

## 已知邊界

- 正式（production）資料庫的唯讀讀取不受 `allow_production` 守衛限制：
  該守衛只管可寫連線，唯讀本身不具破壞性。
- 有未 checkpoint 的 WAL 且缺 `-shm` 時，唯讀開啟仍會拋
  `ReadOnlyWALUnavailable`（既有行為，訊息已指引先 checkpoint）。
- `Repository._read_only` 目前只是記錄、沒有任何寫入守衛；真正的最後防線
  是 `mode=ro` 與 `query_only`。若日後要對「誤用可寫連線」加斷言，應在
  `Repository` 內處理，屬另一個任務。
