# 資料庫安全：探測、測試與寫入保護

> 背景：2026-11-29 的 QDII-D1 探測把估算結果、報價與匯率誤寫進正式資料庫
> `data/database/fund_analyzer.db`。完整事故記錄見
> [`incident_20261129_production_db_write.md`](incident_20261129_production_db_write.md)。

## 三條規則

1. **探測、測試與演練一律使用 DB 複本。**
   先複製 `.db`（連同 `-wal`／`-shm`，若存在）到 `%TEMP%` 或
   `data/database/tmp/`，之後所有寫入都指向複本。不要用「只是讀一下」當理由對正式庫
   開可寫連線：`Repository(path)`、`connect(path)` 的可寫模式會在開啟時跑
   `initialise()`，可能把 schema migration 套進正式庫。

2. **寫入工具必須帶 `--allow-production`。**
   共用檢查在 `fa/data/database/guard.py`：

   ```python
   from fa.data.database.guard import ProductionDatabaseError, require_writable

   try:
       require_writable(path, allow_production=args.allow_production, tool="my_tool")
   except ProductionDatabaseError as exc:
       print(f"錯誤：{exc}", file=sys.stderr)
       return 2
   ```

   `is_production_database(path)` 會解析相對路徑、忽略 Windows 大小寫，並把
   `fund_analyzer.db-wal`／`fund_analyzer.db-shm` 視為同一個資料庫。

   已接入的腳本：

   | 腳本 | 需要旗標的子命令 |
   | --- | --- |
   | `scripts/p6_empirical_loop.py` | `apply`、`restore`（另有 `--i-have-authorisation`） |
   | `scripts/p2_a2_backfill.py` | `apply`、`restore`（另有 `--i-have-authorisation`） |
   | `scripts/import_qdii_holdings.py` | 一律（`--apply`／`--dry-run` 都先過 guard） |
   | `scripts/upgrade_database.py` | 寫入路徑；`--dry-run` 不需要 |
   | `scripts/ingest_market_data.py` | 一律（預設寫入正式庫，現在必須明示） |
   | `scripts/backtest_report.py` | `run`（`list`／`show` 不寫） |

   被拒絕時輸出訊息並以 exit 2 結束，**在開啟資料庫之前**就結束，不會留下部分寫入。

3. **讀取一律唯讀。**
   - 純 SQL：`sqlite3.connect(f"file:{path}?mode=ro", uri=True)`
   - 應用層：`Repository(path, read_only=True)` 或 `connect(path, read_only=True)`
   - 唯讀連線遇到 schema 較舊會拋 `DatabaseUpgradeRequired`，這是預期行為；不要為了
     繞過它改用可寫連線。

## 正式庫版本狀態與驗證方式

正式庫 `data/database/fund_analyzer.db` 目前停在 **schema 11**，而程式碼的
`SCHEMA_VERSION` 已是 **12**（QDII-D1 的三張新表與欄位）。這個落差是刻意保留的，
不是資料庫損壞：

- 正式庫升 12 會再改一次 SHA-256 與既有基線，因此另立批次處理（含 `-wal`／`-shm`
  備份、`upgrade_database.py` 與新基線公告）。在該批次之前，請不要對正式庫手動跑
  migration。
- **不要**直接對正式庫跑
  `python scripts/verify_research_bundle.py <bundle> --database data/database/fund_analyzer.db`：
  唯讀連線看到 schema 11 < 程式 12 會拋 `DatabaseUpgradeRequired`，這是預期行為，
  不代表 bundle 壞掉，也不該為了繞過它改用可寫連線。

正確做法是「複製 → 升級 → 對複本驗」：

```powershell
$copy = Join-Path $env:TEMP "fund_analyzer_schema12.db"
Copy-Item data\database\fund_analyzer.db $copy -Force
# 若正式庫正在使用，連同 -wal／-shm 一起複製
python scripts\upgrade_database.py --database $copy --yes
python scripts\verify_research_bundle.py output\research\bundles\experiment_<id> --database $copy
```

`upgrade_database.py` 會在複本旁留下 `<copy>.bak-<UTC>`；驗證完即可刪除複本。
t40 已用此流程實測三個 P6 bundle：3/3 `驗證：OK`、`資料快照：ok`。

## 常用範例

```powershell
# 1) 複製一份並在複本上演練
$copy = Join-Path $env:TEMP "fund_analyzer_probe.db"
Copy-Item data\database\fund_analyzer.db $copy -Force
python scripts\p6_empirical_loop.py rehearse --db $copy --workdir "$env:TEMP\p6_loop"

# 2) 真的要寫正式庫時（流程仍要求各自的授權旗標）
python scripts\upgrade_database.py --database data\database\fund_analyzer.db --yes --allow-production

# 3) 讀取稽核
python scripts\audit_qdii_holdings.py --database data\database\fund_analyzer.db --json
```

## 測試

`tests/test_production_db_guard.py` 覆蓋：

- 相對／絕對／大小寫／`-wal`／`-shm` 的名稱判定，以及複本不被誤判；
- `require_writable` 無旗標拒絕、有旗標允許、複本允許；
- 六個寫入腳本在沒有 `--allow-production` 時對正式庫 exit 2；
- 測試前後正式庫 SHA-256 不變（`tearDownClass` 檢查）。

## 第二次事故（2026-11-30）：`Repository(path)` 會觸發遷移

`Repository(path)` 內部呼叫 `connect(path)`（`read_only=False`），而
`connect()` 會在 `0 < stored_version < SCHEMA_VERSION` 時先備份、再執行
`initialise()` 套用 migration。正式庫當時是 schema 11、程式是 12，所以任何
「只是探測一下」的 `Repository(path)` 都會把正式庫升成 schema 12——這正是
2026-11-30 第二次誤寫的成因（當下已用備份位元組還原，恢復 schema 11）。

修法（t67）：`connect()` 與 `Repository()` 都在開檔前呼叫
`guard.require_open()`，目標是正式庫且未帶 `allow_production=True` 時直接拋
`ProductionDatabaseError`（別名 `ProductionDatabaseGuardError`），連檔案都不開。
正式庫的**讀取**不受影響，因為 `read_only=True` 不會進入這段守門。

正確的唯讀開法（不會遷移、OS 層唯讀）：

```python
from fa.data.database import Repository, connect

conn = connect("data/database/fund_analyzer.db", read_only=True, allow_old_schema=True)
repository = Repository(conn=conn)      # 不要用 Repository(path)
```

`allow_old_schema=True` 是必要的：否則 schema 11 < 12 會拋
`DatabaseUpgradeRequired`（唯讀檢視本來就不該自動升級）。

## 為什麼不再用 `Repository(path)` 探測

- `Repository(path)` 預設 `read_only=False`，會走 migration 路徑；
- 探測／測試／演練請一律用 `%TEMP%` 或 `data/database/tmp/` 的**複本**；
- 應用層真正要寫正式庫的入口（CLI pipeline、GUI 估算、資料更新、回補、
  `ingest_market_data` / `import_qdii_holdings` / `backtest_report run` /
  `upgrade_database`）都已在呼叫點明確傳 `allow_production=True`（腳本則由
  `--allow-production` 旗標傳遞），沒有環境變數後門。

## 測試（t67 之後）

`tests/test_production_db_guard.py` 不再依賴真檔存在：模組在 `%TEMP%` 造一個
**假正式庫**並 monkeypatch `guard.PRODUCTION_DATABASE`，新增案例包括
`Repository(production)` 拒絕且檔案 SHA 不變、`connect(production)` 拒絕、
`connect(..., read_only=True, allow_old_schema=True)` 可開且 `PRAGMA query_only=1`、
`Repository(production, allow_production=True)` 可寫、非正式路徑行為不變。
