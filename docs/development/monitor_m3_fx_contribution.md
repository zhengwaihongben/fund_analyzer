# Monitor-M3：匯率貢獻拆解與覆蓋口徑（M3-01…M3-12）

本批把「盤後監控」從單一 `change = 最新價 / 參考收市 − 1` 改成**本地價格 × 匯率**
的三段拆解，並修正兩個長期口徑問題：覆蓋率分母、以及「stale 仍算已覆蓋」。

裁決以 `specs/MON_M3_rulings.md` 為準；與 spec 衝突時以裁決為準。

## 1. 持倉入口：`fa/data/holdings_service.py`（M3-01）

`fa/analysis/market_monitor.py` 不再自己讀 CSV、也不再 import `top_holdings`；
唯一入口是

```python
from fa.data.holdings_service import load_holdings_view
view = load_holdings_view(fund_code, save_dir)   # -> HoldingsView
```

讀取順序（只有這一個順序）：

1. `save_dir` 有 `<fund_code>_holdings_clean.csv` → 走 CSV（`source="csv"`）；
2. 否則查主庫：先 `Repository.snapshot_as_of(...)`（新 schema 才有
   `holdings_snapshot_revisions`／`holdings_scope`）；舊 schema 會拋
   `OperationalError`／`KeyError`，此時改用只讀 SQL 走
   `holdings_snapshots + holdings + assets` 的最新季度，記為 `source="db:legacy"`，
   並帶 `legacy-schema-holdings` 警告；
3. 兩者都沒有 → `status="missing"`、`rows=()`、`source="none"`，**不拋錯**。

所有連線都是 `connect(path, read_only=True, allow_old_schema=True)`，本模組**沒有
任何寫入語句**（沒有 INSERT／UPDATE／DELETE，也不呼叫 `save_snapshot`）。權重一律
是 0–1 的分數字；CSV 的百分比在此除 100，之後任何一層都**不再重新歸一化**。

### 口徑推斷（M3-Q1／M3-02）

schema 11 沒有 `holdings_scope` 欄位，所以口徑只能來源三種：

| `scope_source` | 來源 | 結果 |
| --- | --- | --- |
| `revision` | 新版 schema 的 revisions/snapshot 欄位 | 直接採用 |
| `inferred-count` | 檔數 ≤ 10 → `top10`；> 10 → `partial` | 附 `scope-inferred-count` 警告 |
| `declared` | 呼叫端明確宣告 | **唯一**能產生 `full_portfolio` 的來源 |

沒宣告又超過 10 檔時不會猜 `partial`，而是 `unknown_scope`；任何情況下都不會把
「未揭露」偷偷算成已揭露。`HoldingsView.scope_label` 的文案：

- `Top 10 holdings monitor（10 檔／已揭露 46.09%／未揭露 53.91%）`
- `部分揭露（{n} 檔／已揭露 {d}／未揭露 {u}）`
- `完整組合（{n} 檔／已揭露 {d}）`（沿用 `fa/gui/formatting.py` 的用字）
- `口徑未知（{n} 檔／已揭露 {d}）`

`asset_type` 只認來源宣告的表格標題（`股票投资明细` → `equity`，來源
`source-declared:…`、信心 0.9）；沒有標題就是 `unknown`，**不得**回推成 equity。

## 2. 匯率：`fa/data/fx_quote.py`（M3-03／M3-04）

- 方向固定 `FX_RATE_DIRECTION = "CNY_PER_UNIT"`（1 單位外幣值多少人民幣），與
  `fx_rates` 表一致；其他方向在 `FxQuote.__post_init__` 直接 `ValueError`。
- `FX_INTRADAY_INTERVAL = "5m"`：Yahoo `CNY=X`／`CHFCNY=X` 等 5 分鐘序列是唯一
  「即時」來源（`quote_type="fx_intraday"`）。
- 日線 `fx_rates` 只能當**參考點**（`quote_type="fx_close"`）；`available_at` 是
  推估的（`availability_source="inferred"`），**不得**當成盤中時間戳（M3-Q3）。
- 新鮮度門檻在 `fa/market/quotes.py`：`FX_FRESHNESS_THRESHOLDS = {"fresh": 900,
  "stale": 7200}`，`fx_quality_status(market_timestamp, now=…)` 回
  `fresh` / `stale` / `missing`。

### `resolve_fx` 狀態機（首個命中即返回）

| 順序 | 條件 | `status` | `fx_change` |
| --- | --- | --- | --- |
| 1 | 幣別空白／`None` | `missing-currency` | `None` |
| 2 | `currency == "CNY"` | `base_currency` | `0.0` |
| 3 | 不在 `FX_QUOTE_CONVENTIONS` | `unsupported-currency` | `None` |
| 4 | 完全沒有報價點 | `missing-fx` | `None` |
| 5 | 參考時間之前沒有點 | `missing-reference-fx` | `None` |
| 6 | 參考時間之後沒有點 | `missing-fx` | `None` |
| 7 | 最新點來自日線，或新鮮度非 fresh | `stale-fx` | `最新/參考 − 1` |
| 8 | 其餘 | `ok` | `最新/參考 − 1` |

三條鐵律（測試直接鎖住）：缺資料**不得**回 `0.0`；`stale-fx` **不得**被升級成
fresh（列不入已覆蓋桶）；未知幣別**不得**當成 CNY。

`regular_close_instant(day)` 把美股正規收市換成 UTC，半日（`us_early_closes`）用
13:00：`2026-11-25 → 21:00Z`、`2026-11-27（早收） → 18:00Z`。

`FxQuoteFetch` 與 `IntradayFetch` 同構（`ok`／`error`／`error_kind`／`attempts`／
`unavailable`／`missing`），provider 由 `get_fx_quote_provider()` 注入，狀態由
`fx_provider_status()` 讀取；`YahooFxQuoteProvider` 只讀網路、`RepositoryFxQuoteProvider`
只讀 `fx_rates`，兩者都不寫任何表。

## 3. 三段拆解與基金層彙總（M3-05／M3-06）

每一列（`w` 是 0–1 分數，`P` 是價格，`F` 是 CNY per unit 匯率）：

```
r_local = P_latest / P_reference − 1
r_fx    = F_latest / F_reference − 1
r_cny   = (1 + r_local) × (1 + r_fx) − 1        # 唯一公式
```

公式直接呼叫 `fa/analysis/portfolio_return.py` 的 `price_return`／`rate_return`／
`combine_returns`（與 P6 的 `cny=(1+local)(1+fx)−1` 同一份實作），不另立第三套。
`cny_change` 由**已四捨五入的** `local_change`／`fx_change` 重算，確保
`cny_change/100 == (1+local/100)(1+fx/100) − 1` 在 1e-9 內成立。

基金層（只加總已覆蓋桶）：

```
local_contribution       = Σ w · r_local            · 100
fx_contribution          = Σ w · r_fx               · 100
interaction_contribution = Σ w · (r_local · r_fx)   · 100
known_nav_contribution   = 三者相加 = Σ w · r_cny · 100
covered_average_return   = known_nav_contribution / coverage_ratio
```

交叉項是**真的逐列累加**的（不是事後補乘），三個分量四捨五入到 6 位後相加等於
`known_nav_contribution`（1e-6 內）。`covered_average_return` 才是「已覆蓋持倉平均」，
和 `known_nav_contribution` 只差一個除數 —— 兩者不可互相取代。

spec 的算例（NVDA 30% +10%、MSFT 30% −5%、ROP SW 20% +5% CHF 6.0→6.0、AAPL 10%
債券表無報價；USD 7.0→7.2）：local `2.5`、fx `1.714286`、interaction `0.042857`、
known `4.257143`、covered average `5.321429`。

### 覆蓋口徑（M3-Q2，本批唯一的語義變更）

| 鍵 | M2 | M3 |
| --- | --- | --- |
| `coverage_ratio` | 已揭露口徑（分母＝十大權重） | **分母＝基金總權重** |
| `uncovered_weight` | `total_weight − covered_weight` | `1 − coverage_ratio` |
| `total_weight` | 已揭露權重和 | 不變（仍是已揭露權重和） |
| `coverage_of_known` | — | `covered_weight / disclosed_weight`（＝舊口徑） |
| `disclosed_weight` / `undisclosed_weight` | — | 已揭露 / `1 − 已揭露` |
| `estimate_return` / `covered_weighted_return` | 已覆蓋平均 | 語義不變 |

`coverage_ratio == 0` 時 `known_nav_contribution`／`covered_average_return`／
`estimate_return`／`coverage_of_known` 全部是 `None`（不是 0.0），
`uncovered_weight = 1.0`（M3-Q6）。

## 4. 五桶權重（M3-07／M3-08）

互斥、依序首個命中：

| 順序 | 條件 | 桶 | `bucket_reason` |
| --- | --- | --- | --- |
| 1 | `mapping_status != "mapped"` | `unsupported` | `unmapped_ticker` |
| 2 | `asset_type ∉ SUPPORTED_ASSET_TYPES` | `unsupported` | `unsupported_asset_type` |
| 3 | 匯率 `missing-*`／`unsupported-currency` | `missing` | 該匯率狀態 |
| 4 | 匯率 `stale-fx` | `stale` | `stale-fx` |
| 5 | 沒有報價／報價 `missing`／`invalid` | `missing` | `missing-quote` |
| 6 | 報價 `stale`／`last_known` | `stale` | 該品質狀態 |
| 7 | 其餘 | `covered` | `ok` |

`weights` 一定有五個鍵（`covered`／`stale`／`missing`／`unsupported`／
`undisclosed`），其中 `undisclosed = 1 − disclosed_weight`，五者總和 1.0
（容差 1e-4）；同時提供 `covered_weight`／`stale_weight`／`missing_weight`／
`unsupported_weight`／`undisclosed_weight` 五個別名。未支援標的**保留原始權重**
（`weight` 不變、`nav_contribution=None`），計入 `unsupported` 桶，也不會被改判成
equity。這是修掉 M2 的 `:293` 缺陷：`stale` 不再算已覆蓋。

## 5. GUI（M3-09）

只加欄位與文字，不動版面／配色／卡片（那是 M4）：

- 表格 13 欄：`代码/名称/权重(%)/币别/参考收市/最新报价/本地涨跌(%)/汇率涨跌(%)/
  人民币涨跌(%)/净值贡献/报价时间(美东)/Age/状态`；「工作階段」欄移除，資訊已在上方
  session 行（`_session_line`）。
- detail 追加三行：`口径：…`、`贡献拆解：本地 +x% + 汇率 +y% + 交叉项 +z% = 净值贡献 +n%`、
  `权重分桶：覆盖 … / 过旧 … / 缺失 … / 未支援 … / 未揭露 …`；
  `coverage_ratio < 0.10` 時再紅字提示「覆盖过低（x%）：已覆盖持仓平均值不是基金涨跌」。
- 大字標題與 M1-D5 免責聲明不動。

## 6. 市場／時區限制（M3-Q8）

持倉列的 `market`（US／SIX／LSE…）只用於顯示與分桶，**不驅動 session**：M3 仍以
美股 session 當所有標的的時間軸，因此歐洲標的（SIX／LSE）在美股盤後可能尚未收市或
已收市。payload 會帶一則 `跨市場時區限制（cross-market-timing）` 訊息說明此限制；
真正的多市場時間軸留待後續批次。

## 7. 驗收與裁決對照

- `specs/mon_m3_check.ps1`：46 項檢查（M3-01a…M3-12c），尾行
  `M3: ALL CHECKS PASSED (46 passed)`，並在結束時比對正式庫 SHA-256 前後一致。
- 測試：`tests/test_holdings_service.py`、`tests/test_fx_quote.py`、
  `tests/test_monitor_contribution.py`，以及更新後的
  `tests/test_market_monitor.py`；`tests/test_gui_post_market_m1.py` 不變且維持綠燈。
- 裁決落地：Q1 口徑推斷（本文件 §1）、Q2 分母改基金總權重（§3）、Q3 匯率新鮮度與
  日線僅參考（§2）、Q4 `KIND_FX` 5 分鐘能力（§2）、Q5 `FxQuoteFetch` 同構（§2）、
  Q6 0 覆蓋回 `None`（§3）、Q7 GUI 最小新增（§5）、Q8 跨市場標記（§6）。
