# Monitor-M5：盤後快照與評估（snapshot + evaluation）

本文件說明 Monitor-M5 的兩個新模組、快取資料庫與評估口徑。目的只有一個：把
「盤後監控當時說了什麼」與「官方淨值後來公布什麼」留下可稽核的紀錄，並且在樣本
不足時**不宣稱**模型有效。

- 快照契約：`fa/analysis/monitor_snapshot.py`
- 快照儲存：`fa/data/quote_repository.py`（`data/cache/monitor_snapshots.db`）
- 評估與 CLI：`fa/analysis/monitor_evaluation.py`
- payload 新增欄位：`fa/analysis/market_monitor.py` 的 top-level `as_of`
- 寫入入口：`fa/analysis/post_market.py`（`persist=True`）、GUI 盤後監控

---

## 1. 為什麼需要快照（snapshot）

`build_market_monitor` 的 payload 是「當下」的計算結果；只要 provider 資料或時間
往前走，同一個估算就再也無法重現。M5 因此在 payload 加上 top-level `as_of`
（觀測瞬間，不是 `fetched_at`，也不是資料庫寫入時間），並用契約把它固定成
JSON-safe 的 snapshot 記錄：

```text
snapshot_id = mon-{fund_code}-{YYYYMMDDTHHMMSSZ}-{market_state}
```

例：`mon-000369-20261127T213000Z-POST_MARKET`。同一檔基金、同一瞬間、同一盤別
永遠得到同一個 `snapshot_id`，所以重跑只會更新同一列，不會長出重複紀錄。

### 契約要點

| 項目 | 規則 |
| --- | --- |
| `snapshot_at` | 依序取 `payload["as_of"]` → `payload["snapshot"]["fetched_at"]`；兩者皆空時拒絕建立（`SnapshotContractError`），**不以現在時間臆造** |
| `fetched_at` | `payload["snapshot"]["fetched_at"]`，缺漏時等於 `snapshot_at` |
| `coverage_bucket` | `none`（`r<=0` 或缺值）、`low`（`0<r<0.3`）、`mid`（`0.3<=r<0.6`）、`high`（`r>=0.6`） |
| 覆蓋權重 | `quality_summary` 內含 covered/stale/missing/unsupported/undisclosed 五桶與 `coverage_ratio`，`coverage_basis="fund_total_weight"` |
| `holdings_snapshot_id` | `repository.snapshot_id_for(fund_code, quarter)`；無 quarter 時為 `None` 且 `holdings_id_status="unknown"` |
| `nq_reference_only` | 固定 `True`：`NQ=F` 只顯示、不計入 `known_nav_contribution` |
| 每筆持倉 | 36 個欄位（`HOLDING_FIELDS`），`weight` 為百分點；`fx_rate = fx_latest_rate`、`fx_quote_time = fx_provider.fetched_at` |
| 兩組 digest | `payload_digest`（整筆記錄，排除 `created_at`/`payload_digest`）與 `holdings_digest`（持倉，依 ticker 排序），皆為 sha256(canonical JSON) |
| `is_valid` | `provider_status not in ("", "error", "unavailable")` 且 `provider_ok is True` 且 非（`coverage_ratio<=0` 且 `known_nav_contribution is None`） |
| `created_at` | 唯一非決定性欄位（寫入時的 UTC ISO 時間） |

`verify_snapshot(record)` 會重算兩個 digest 與 `covered_weight` 一致性，回傳
`(bool, reason)`；任何欄位被改動都會被抓出來，這是「事後不得美化紀錄」的機制。

---

## 2. 快照庫（`data/cache/monitor_snapshots.db`）

快照**不寫產品庫**（`data/database/fund_analyzer.db`），而是獨立 sqlite：

- `PRAGMA user_version = 1`；兩個表：`monitor_snapshots`（主檔）與
  `monitor_snapshot_holdings`（每筆持倉，`ON DELETE CASCADE`）。
- 檔案毀損或版本不符時，改名為 `monitor_snapshots.db.corrupt-<UTC 時間戳>` 後
  重建；GUI/CLI 不會因此崩潰。**目錄**被當成 store 路徑時直接拒絕（不會把目錄
  搬家），由呼叫端記下 `snapshot_error`。
- 讀取不存在／壞掉的 store 一律回空值（`[]` / `None` / `0`），不拋例外。
- 已存過 `is_valid=1` 的 `snapshot_id`，若新寫入會變成無效（或持倉歸零、覆蓋率
  更低），拒絕寫入並回 `would-clobber-valid`；同一筆有效快照重存則是就地更新
  （`updated=True`，不新增列）。
- 有效性的**重算**發生在寫入時：不信任呼叫端帶進來的 `is_valid`，避免舊旗標把
  失敗結果寫成成功。

API：

```python
from fa.data import quote_repository as qr

qr.save_snapshot(record, path=None)          # -> SaveResult(saved, snapshot_id, updated, reason, is_valid)
qr.load_snapshot(snapshot_id, path=None)     # -> dict | None（回存進去的 JSON payload）
qr.query_snapshots(path=None, fund_code=..., session_date=..., since=..., until=...,
                   market_state=..., min_coverage=..., max_coverage=...,
                   valid_only=False, order="asc", limit=None)
qr.last_valid_snapshot(fund_code, path=None)
qr.snapshot_count(path=None, fund_code=None)
```

`data/cache/` 已在 `.gitignore`，`data/cache/monitor_snapshots.db` 另列一行明示。

---

## 3. 評估（evaluation）口徑

`evaluate_snapshots(records, nav_points, min_samples=20)` 只回答「可驗證的誤差有
多少」，並把不可驗證的部分誠實列為缺失。

### 官方 NAV 對齊（`official_nav`）

- 來源：產品庫 `official_nav`（`fund_code, nav_date, nav, source`），**唯讀**
  連線 `connect(path, read_only=True, allow_old_schema=True)`；`nav_date` 為
  `YYYY-MM-DDT00:00:00`，一律取前 10 碼解析。
- 備援：資料庫查無資料時，讀 `save_dir` 下的 `<fund>_daily_nav.csv`（`Date,NAV`）。
- 對齊規則：`base = 最後一個 nav_date < session_date`、`next = 第一個
  nav_date >= session_date`；缺 base → `missing-base`、缺 next →
  `missing-next`（缺失原因記為 `nav-not-published`）。**不會**用前一日淨值假裝
  當日、也不會把缺失當 0。

### 誤差

```text
error = known_nav_contribution − actual_move × 100   （百分點，正=高估）
```

只對「有效快照 + 有 `known_nav_contribution` + NAV 已公布」的樣本計算。`None`
不會被當成 0，`stale` 持倉維持 `bucket="stale"`，不重算權重。

報告（`report["by_coverage_bucket"]` 等）固定包含四個桶，每個桶都有
`sample_n / missing_n / mean_abs_error / mean_error / median_abs_error /
max_abs_error`；另按盤別（`by_session`）與時段（`by_time_bucket`）分組。

時段分桶以 `America/New_York` 計：盤前剩餘分鐘 `>240` → `pre-early`、
`60<m<=240` → `pre-mid`、`m<=60` → `pre-late`；盤後經過 `m>=60` →
`post-late`、其餘 `post-early`；`REGULAR_SESSION` → `regular`；
`CLOSED`/`HOLIDAY`/`UNKNOWN` → `idle`。

### 盤前／盤後對照

- `compare_post_market(record, price_lookup)`：以 `covered` 持倉的
  `reference_price` 對照當日收盤（`market_prices`，`adj_close` 優先、其次
  `close`），得到 `regular_close_move` 與 `error`；缺價回
  `status="missing-prices"` 與 `missing_tickers`，`error=None`。
- `compare_pre_market(records, open_lookup=...)`：對照開盤價，得到
  `open_vs_prior_close` 與 `pre_vs_gap`；`open_lookup=None` 時回
  `open-price-unavailable`，不猜測開盤價。

### 樣本門檻與「不得宣稱」

`MIN_SAMPLES_TO_CLAIM = 20`；`predictive_claim_allowed = sample_n >= min_samples`。
報告一律印出 **實際樣本數**、`min_samples` 與 `disclaimer`；即使樣本不足，分組
與 `sample_n` 仍照實顯示（不得隱藏小樣本組）。`--min-samples` 可覆寫門檻，但
報告印的是**實際生效**的門檻。

---

## 4. CLI

```bash
python -m fa.analysis.monitor_evaluation --fund-code 000369
python -m fa.analysis.monitor_evaluation --fund-code 000369 --json
python -m fa.analysis.monitor_evaluation --fund-code 000369 --markdown \
       --store data/cache/monitor_snapshots.db --db data/database/fund_analyzer.db
```

| 參數 | 說明 |
| --- | --- |
| `--fund-code` | 必填，基金代碼 |
| `--store` | 快照庫路徑（預設 `data/cache/monitor_snapshots.db`） |
| `--db` | 產品庫路徑（**唯讀**開啟；預設 `data/database/fund_analyzer.db`） |
| `--save-dir` | 官方 NAV CSV 備援目錄 |
| `--min-samples` | 宣稱門檻（預設 20；報告印實際值） |
| `--json` | 單行 JSON（最後一行一定是 JSON） |
| `--markdown` | Markdown 報告 |

沒有資料時仍以 exit code 0 結束、`snapshot_n=0`、`predictive_claim_allowed=false`，
並印出「不得宣稱」的 disclaimer——「沒有資料」是結論，不是錯誤。

GUI 端：盤後監控每次抓取都帶 `persist=True`（`fa/gui/post_market.py`），
寫入失敗只會在 payload 留下 `snapshot_saved=False` 與 `snapshot_error`，不影響
畫面顯示。

---

## 5. 已知限制（必須一起看）

1. **官方 NAV 只有 `000369`**：產品庫 `official_nav` 目前 1,188 筆，範圍
   2022-01-04…2026-11-25。其他基金沒有官方 NAV，評估只能全數列為缺失。
2. **盤中 provider 只有 `yahoo`/`intraday`**：開盤價對照需要盤中報價；CLI 目前
   不帶 `open_lookup`，因此盤前段落通常顯示 `open-price-unavailable`。
3. **快照庫與產品庫是兩個 sqlite 檔**：不能 JOIN。評估時先從快照庫讀紀錄，再
   讀產品庫的 NAV／價格，兩邊以 `fund_code`、`session_date` 對齊。
4. **不重算歷史**：M5 只新增紀錄與報告，不改寫既有 `estimation_runs` 或 M1–M4
   的 payload 語義（`estimate_return` 仍是「已覆蓋部位平均」，不是基金淨值預估）。
5. **`NQ=F` 僅供參考**：`nq_reference_only=True`，不進入任何貢獻或誤差。

---

## 6. 與規格字面的差異（deviation）

| 項目 | 規格字面 | 實作 | 理由 |
| --- | --- | --- | --- |
| `REGULAR_SESSION` 的時段桶 | 只定義盤前／盤後與 `idle` | 另立 `regular` | 盤中快照確實存在，硬塞進 `pre/post` 會誤導；`idle` 也不能表達「正在盤中」 |
| 失敗快照的 `provider_status` | 允許 `error`/`unavailable` | `provider["ok"] is False` 時優先取 `error_kind`（例如 `timeout`） | 保留可診斷的原因；仍屬 `is_valid` 規則裡的無效狀態 |
| 快照寫入衝突 | 只描述 `would-clobber-valid` | 另外把「持倉歸零」與「覆蓋率下降」視為降級寫入一併拒絕 | 失敗快照常是空持倉＋覆蓋率 0，若只比 `is_valid` 會讓外部傳錯旗標的呼叫端覆蓋有效紀錄 |
| 開盤價 | 未指定來源 | `open_lookup=None` 時明確回 `open-price-unavailable` | 不引入新 provider／新依賴 |
| 目錄當 store 路徑 | 未描述 | 直接拒絕、不動檔案系統 | 避免把使用者目錄改名搬走 |

相關文件：[monitor_m2_market_data.md](monitor_m2_market_data.md)（M2 資料層）、
[monitor_usage.md](../guides/monitor_usage.md)（M5 操作說明）。
