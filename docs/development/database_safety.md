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
