# G2 — 策略版本與執行環境快照（Strategy Versioning & Runtime Snapshot）

狀態：**已接受（2026-11-27）**。

## 1. 批次定位

G2 要解決的問題很具體：

> 現在 `strategy_definitions` 的 `spec_json` 會被 `update_strategy()` **直接覆寫**；跑過的回測雖然保存了 `spec_json`，但**沒有任何欄位說明它用的是哪一份策略設定**。因此「上週的 v3 跑出什麼」與「今天的 v5 改了什麼」無法從資料庫回答。

G2 不改變回測語義、不重算歷史 run、不改 fingerprint/run_id；它只做三件事：

1. **策略設定改成 append-only 版本**：每次真正改動 spec 就新增一版，舊版不可變。
2. **run 連結到版本**：新 run 記錄 `strategy_version_id`；舊 run 保持 NULL。
3. **runtime snapshot 可讀**：沿用已有的 `spec_json.runtime`，加一個唯讀 accessor 與 GUI 顯示，不新增重複欄位。

G3（Experiment）、G4（Walk-forward／sensitivity）、G5（Visualization）不在本批。

## 2. 現況與不變量

目前：

- `strategy_definitions`（Migration 007）：`strategy_id`、`name`、`description`、`spec_json`、`created_at`、`updated_at`。
- `update_strategy()` 直接覆寫 `spec_json`，沒有歷史。
- `strategy_backtest_runs`：沒有 `strategy_version_id`。
- `canonical_spec(spec, runtime)` 已把 `runtime` 寫進 `spec_json`：`fractional_shares`、`decision_lag_minutes`、`execution_lag_sessions`、`risk_free_rate`、`costs`。
- `run_id_for()` 的 hash 只含 canonical spec + model version + data fingerprint；`runtime` 已在 canonical spec 內。

G2 必須維持：

| 不變量 | 要求 |
|---|---|
| 版本不可變 | `strategy_versions` 寫入後不得 UPDATE；只能新增 |
| 定義指標一致 | `strategy_definitions.current_version_id` 必須指向存在的版本 |
| run 身分不變 | `strategy_version_id` 不進 `data_fingerprint`、不進 `run_id` |
| 舊資料可讀 | Migration 009 前的 definition 自動成為 v1；舊 run 的版本欄為 NULL |
| 刪除安全 | 任何版本被 run 引用時，不得刪除該策略 |
| 引擎不動 | `fa/backtesting/engine.py` 的計算、成本、FX、排序完全不改 |

## 3. Migration 009（schema 9）

`fa/data/database/schema.py`：

```sql
CREATE TABLE IF NOT EXISTS strategy_versions (
    version_id   TEXT PRIMARY KEY,
    strategy_id  TEXT NOT NULL
                 REFERENCES strategy_definitions(strategy_id) ON DELETE CASCADE,
    version_no   INTEGER NOT NULL CHECK (version_no >= 1),
    spec_json    TEXT NOT NULL,
    note         TEXT NOT NULL DEFAULT '',
    created_at   TEXT NOT NULL,
    UNIQUE (strategy_id, version_no)
);

CREATE INDEX IF NOT EXISTS idx_strategy_versions_strategy
    ON strategy_versions (strategy_id, version_no DESC);

ALTER TABLE strategy_definitions
    ADD COLUMN current_version_id TEXT;

ALTER TABLE strategy_backtest_runs
    ADD COLUMN strategy_version_id TEXT;

INSERT OR IGNORE INTO strategy_versions
    (version_id, strategy_id, version_no, spec_json, note, created_at)
SELECT 'v1-' || strategy_id, strategy_id, 1, spec_json, '', created_at
FROM strategy_definitions;

UPDATE strategy_definitions
SET current_version_id = 'v1-' || strategy_id
WHERE current_version_id IS NULL;
```

- `SCHEMA_VERSION = 9`；`MIGRATIONS` 追加 `(9, MIGRATION_009)`。
- 001–008 一個字都不改。
- `strategy_backtest_runs.strategy_version_id` 可為 NULL（舊 run）。
- 不建 FK 在 run 上：刪除由 application 檢查。
- `FINGERPRINT_SCHEMA_VERSION` 保持 **4**。

## 4. Application service（`fa/application/strategies.py`）

### 4.1 資料類別

```python
@dataclass(frozen=True)
class StrategyVersion:
    version_id: str
    strategy_id: str
    version_no: int
    spec: StrategySpec
    note: str
    created_at: datetime

@dataclass(frozen=True)
class SavedStrategy:
    strategy_id: str
    name: str
    description: str
    spec: StrategySpec
    created_at: datetime
    updated_at: datetime
    current_version_id: str | None = None
    current_version_no: int | None = None

@dataclass(frozen=True)
class StrategySummary:
    strategy_id: str
    name: str
    description: str
    weighting: str
    start: date | None
    end: date | None
    universe_count: int
    updated_at: datetime | None
    readable: bool = True
    current_version_no: int | None = None
    version_count: int = 0
    run_count: int = 0

@dataclass(frozen=True)
class StrategyVersionComparison:
    left: StrategyVersion
    right: StrategyVersion
    identical: bool
    diffs: tuple[StrategyDiff, ...]
    universe_added: tuple[str, ...]
    universe_removed: tuple[str, ...]
    weights_added: tuple[str, ...]
    weights_removed: tuple[str, ...]
    weights_changed: tuple[str, ...]
```

### 4.2 函式

- `create_strategy(spec, name, description="", *, note="", repository_path=None)`：同一 transaction 寫 definition + v1；`version_no = 1`；儲存前先 `normalise_benchmark()`。
- `update_strategy(strategy_id, spec, *, name=None, description=None, note="", repository_path=None)`：

| 情況 | 行為 |
|---|---|
| canonical spec 有變 | 新增 `version_no = max+1`；更新 `spec_json`、`current_version_id`、`updated_at` |
| 只有 name/description 變 | 不新增版本；只更新 metadata 與 `updated_at` |
| spec 完全相同、name 也沒變 | 不寫入；回傳現況 |

- `restore_version(version_id, *, note=None, repository_path=None)`：新增一版（不覆寫舊版），`version_no = max+1`，預設 note `restored from v{n}`。
- `list_versions(strategy_id)` / `get_version(version_id)` / `compare_versions(left_id, right_id)` / `delete_strategy(strategy_id)` / `count_runs_for_version(version_id)`。
- `compare_versions()` 重用 `compare_specs()`，不比較 version_id、name、note、created_at。
- `delete_strategy()` 先 `count_runs_for_strategy()`；>0 丟 `StrategyInUse(strategy_id, run_count)`；0 才刪 versions + definition。
- `duplicate_strategy(strategy_id, new_name)`：取 current spec 建立新 definition 的 v1；不複製歷史；note `copied from {name} v{n}`。

## 5. Repository 新方法（全部 append）

```python
def create_strategy_with_version(self, *, strategy_id, name, description,
                                 spec_json, version_id, created_at, note="")
def update_strategy_metadata(self, strategy_id, *, name, description, updated_at)
def append_strategy_version(self, *, version_id, strategy_id, version_no,
                            spec_json, note, created_at, current_updated_at)
def list_strategy_versions(self, strategy_id) -> list[dict]
def load_strategy_version(self, version_id) -> dict | None
def count_runs_for_strategy(self, strategy_id) -> int
def count_runs_for_version(self, version_id) -> int
def delete_strategy_with_versions(self, strategy_id) -> bool
```

- `create_strategy_with_version` 與 `append_strategy_version` 各包在單一 `with self._conn` transaction。
- `append_strategy_version` 也更新 `strategy_definitions` 的 `spec_json`、`current_version_id`、`updated_at`。
- `save_backtest_run()` 加 `strategy_version_id` 欄（可 NULL）；`load_backtest_run()` 讀回。

## 6. Run 與 runtime snapshot

### 6.1 Model

`BacktestRun` 加 `strategy_version_id: str | None = None`（放 `quality` 之後）；`__post_init__` strip 後空字串視為 None，不驗證格式。不新增 `runtime_json` 欄。

### 6.2 Runner

`run_backtest(..., strategy_version_id: str | None = None)` 一路傳給 `_run_from_result`。不改 fingerprint、`run_id_for()`、`canonical_spec()`。

### 6.3 Application

- `run_strategy(..., strategy_version_id=None)` 傳給 runner。
- 新 `fa/application/strategy_runs.py`：
  - `run_saved_version(version_id, *, repository_path=None, force=False, now=None)`：`get_version` 後 `run_strategy(..., strategy_version_id=version.version_id)`。
  - `runtime_snapshot(run) -> dict`：只回傳 `spec_json["runtime"]` 的五個鍵，缺欄位回 `{}`。

### 6.4 Run 重用

`run_backtest()` 在 spec/runtime/PIT 相同時回傳既有 run（`created=False`），**不會改寫既有 run 的 `strategy_version_id`**。這是刻意的 identity 規則。

## 7. GUI

### 7.1 StrategyWindow（F6 擴充）

- 清單欄位加「版本」（`v3`）與「版本數」。
- 明細下方加「版本歷史」Treeview：`版本 / 建立時間 / 備註 / 回測數`。
- 按鈕：載入此版本（`on_load_version`）、還原此版本、比較兩個版本、執行此版本（`on_run_version`）。
- 刪除遇 `StrategyInUse` 顯示「此策略有 N 筆回測，不能刪除」。
- 版本比較視窗重用 `ComparisonWindow`，資料來自 `compare_versions()`。

### 7.2 BacktestWindow

- 新增 `self._strategy_version_id` 與 `self._strategy_id`。
- `load_version(version_id)` 載入該版本 spec，設定版本 id；`load_strategy(strategy_id)` 載入 current version。
- `save_as_strategy()`：新策略 → `create_strategy`；已載入 → `update_strategy`，新增版本顯示「已儲存 vN」，只改名稱顯示「已更新名稱（未新增版本）」。
- `_run_job` 呼叫 `run_strategy(..., strategy_version_id=self._strategy_version_id)`。
- 摘要頁加一列「策略版本」；重用時「重用狀態」顯示「重用既有 run（版本 …）」。
- **版本連結的 dirty 規則**：任一可編輯欄位（`self.entries`、`universe_text`、weighting／
  frequency／cost mode 的 trace）變更時呼叫 `_mark_form_edited()`，立即清空
  `_strategy_version_id` 並提示「表單已修改：執行時不會連結到版本；請先儲存為新版本再執行」。
  `load_spec()` 以 `_suppress_edit` 包住表單寫入，載入完成後才設定版本 id。
  理由：run 會把 `spec_json` 記成當下表單；若仍標上舊版本，出處就是錯的。
- `StrategyWindow`：選取版本即在詳情顯示該版本 spec／備註／回測數；刪除前先查
  `run_count`，有回測直接拒絕，不彈確認。

## 8. 測試與驗收

| 檔案 | 內容 |
|---|---|
| `tests/test_migration_009.py` | v8→9、表/欄位/index、v1 backfill、current pointer、舊 run NULL、unique、idempotent、rollback、資料不動 |
| `tests/test_strategy_versions.py` | create v1、update v2、v1 不變、metadata-only 不加版、restore、duplicate、list/get、compare、note/name 驗證、corrupt |
| `tests/test_strategy_runs.py` | run_saved_version 連結、run_strategy 連結、重用不改連結、runtime_snapshot 五鍵、舊 run NULL、fingerprint/run_id 不變 |
| `tests/test_gui_strategy_window.py`（擴充） | 版本清單、載入版本、執行版本、刪除被拒、版本比較 |

驗收 G2-A01…A14 見 `docs/development/g_evidence/G2_versions.md`。

## 9. 禁止與允許

**禁止**：`fa/backtesting/engine.py` 的計算/成本/FX/排序/event 內容；`data_fingerprint`、`run_id_for`、`FINGERPRINT_SCHEMA_VERSION`、`MODEL_VERSION`；Migration 001–008 內容；既有 `strategy_backtest_runs` 列的改寫或 backfill；CLI、QDII、estimation、其他 GUI 視窗。

**允許**：`schema.py` 追加 Migration 009；`repository.py` 追加方法；`models.py` 加欄位；`runner.py` metadata 傳遞；`application/strategies.py`、`strategy_runs.py`、GUI、tests、docs。

## 10. 交付

1. `docs/technical_specification/G/03_g2_versioning.md`（本文件）。
2. `docs/development/g_evidence/G2_versions.md`。
3. 截圖 `G2/versions.png`、`G2/version_compare.png`。
4. review ZIP：entries／size／uncompressed／`testzip()`／SHA-256；tracked 與 `git archive` 逐檔比對。
5. 回報：changed files、每個檔案的 purpose、known limits。

## 11. 風險與已定決策

| 風險 | 決策 |
|---|---|
| 既有策略沒有版本 | Migration 009 全部 backfill v1；`current_version_id` 必填 |
| 版本 id 重複 | backfill 用 `v1-<strategy_id>`；新版本用 uuid4 |
| run 重用造成版本連結爭議 | 只記錄第一次建立 run 的版本；GUI 顯示「重用既有 run」；不改 run_id |
| 刪除造成 run 失去版本 | 有 run 就拒絕刪除；不做 cascade |
| runtime 兩個來源 | 不新增 `runtime_json`；只讀 `spec_json.runtime` |
| 只改名稱被當成新版本 | canonical spec 相同就不新增版本 |
| benchmark 拼字差異 | 儲存前 `normalise_benchmark()` |
