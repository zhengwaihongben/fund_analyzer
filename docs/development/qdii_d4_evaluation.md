# QDII-D4：估算準確度評估（v1.0）

本文件說明 `fa.analysis.nav_evaluation`、`fa.application.evaluation`、
`fa.reporting.evaluation_report` 與 GUI 評估視窗的行為。模組只做「讀已保存的
估算 → 對官方 NAV → 統計誤差 → 輸出」，不重跑估算、不寫任何資料表。

## 1. 樣本狀態機

| 條件 | state | 原因碼 |
| --- | --- | --- |
| 沒有官方 NAV | `pending` | `official-nav-missing` |
| 有官方 NAV、沒有估算 NAV | `excluded` | `estimate-missing` |
| 官方 NAV ≤ 0 | `excluded` | `official-nav-not-positive` |
| 兩者都有且官方 NAV > 0 | `included` | — |

`pending` 優先於 `excluded`：一筆估算若同時缺估算值與官方 NAV，仍算 `pending`。
`error`／`absolute_error`／`relative_error` 是 `EvaluationSample` 的 property，
不是欄位；`pending` 三種誤差皆 None，官方 NAV ≤ 0 時 `relative_error` 為 None。

## 2. 誤差語義

* `error = estimated_nav - official_nav`，保留正負號，單位是 NAV。
* `relative_error = error / official_nav`（僅 official > 0）。
* MAE／RMSE／Bias／MaxAE 用 NAV 絕對差；MAPE 才是 `100 × mean(|relative_error|)`。
* 分位數 P50/P90/P95 以 `idx = (m-1)×q/100` 線性內插；相對誤差分位數同樣換成百分比。
* `n = 0` 時所有統計鍵回 None，不回 0.0——避免把「沒有樣本」誤讀成「誤差為零」。
* `zero_return_count` 統計 `estimated_nav == base_nav`（容差 1e-9）且 included 的樣本。

## 3. 配對與去重

* 官方 NAV 只按 `(fund_code, official_nav.nav_date)` 精確配對，`nav_date` 先用
  `normalise_nav_date` 去掉 `T00:00:00`；**不使用** `nav_on_or_before`，避免用
  前一日 NAV 假裝當日已公布。
* `dedupe="latest"`：同一 `(fund_code, target_nav_date)` 只留 `created_at` 最大者
  （同時間再比 `run_id`），其餘計入 `duplicates_collapsed`；`"none"` 全留。
  GUI／CLI 預設 `latest`，`--qdii-evaluation-all-runs` 切到 `none`。

## 4. 分組與 coverage 桶

`group_error_metrics(samples, by)` 支援 11 個維度（`coverage`、`data_quality`、
`fund_type`、`holdings_scope`、`holdings_quarter`、`model_version`、`fund_code`、
`market`、`asset_type`、`price_provider`、`fx_provider`）。缺值一律歸 `unknown`
桶且**不丟樣本**；每桶同時保留 `n`、`pending`、`excluded`，`unknown` 固定排最後。

coverage 桶邊界：`[0, 0.25)`、`[0.25, 0.5)`、`[0.5, 0.75)`、`[0.75, ∞)`，負值、
None、非數值都是 `unknown`。

## 5. 重放（replay）

`replay_estimate(payload, stored_nav=...)` 用保存當時的輸入快照重算：

```
estimated_nav = base_nav × (1 + Σ weight × return_cny)
```

只納入 `weight` 與 `return_cny` 同時是數值的資產（`return_cny=None` 不當 0）。
`difference = stored_nav - replayed_nav`，`within_tolerance = |difference| ≤ 1e-4`。
沒有可用資產 → `not-replayable`／`snapshot-has-no-valued-assets`；缺 `base_nav`
→ `snapshot-has-no-base-nav`。報告只彙總 `ok`／`not_replayable`／`mismatch`／
`max_difference`，三類計數和必須等於樣本數。

## 6. 產物

`write_evaluation_artifacts(report, save_dir)` 寫三份檔（prefix 為基金代碼，
全市場評估時是 `all`）：

| 檔名 | 編碼 | 內容 |
| --- | --- | --- |
| `<prefix>_qdii_evaluation.md` | UTF-8 | `render(report)` 的九章 Markdown |
| `<prefix>_qdii_evaluation_samples.csv` | UTF-8 with BOM | `SAMPLE_COLUMNS` 36 欄逐樣本 |
| `<prefix>_qdii_evaluation.json` | UTF-8 | 版本、統計、分組、重放與 samples |

CSV 的 `error` 是 NAV 絕對誤差，與凍結的舊回測 CSV（相對誤差）不同欄名語義，
兩者不可互相比較；舊 `fa.analysis.estimation_backtest` 的
`HISTORY_COLUMNS`／`compute_metrics` 完全未動。

## 7. 設計決策

* 服務層自帶 SELECT，不用 `Repository`：評估只需要固定幾個欄位，且連線必須是
  `read_only=True` + `allow_old_schema=True`，不應有機會觸發遷移。
* provider 分組保留 `price_provider`／`fx_provider` 維度，但目前快照多半沒有
  `providers` 欄位，因此實際落在 `unknown`；不以 `price_type_used` 或
  `fx_source` 冒充 provider。
* GUI 評估視窗只吃已算好的 `EvaluationReport`，模組內沒有 sqlite 連線。

## 8. 判讀規則

1. `pending` 官方 NAV 不計入任何誤差統計。
2. MAE 不得脫離樣本數（n）單獨引用。
3. 高 coverage 不代表低誤差；低 coverage 也可能偶然估得準確。
4. 各樣本使用其保存當時的輸入快照（original snapshot），未以今日價格重算。
5. 未覆蓋權重以 0% 收益計入估算（§1.1 實作現況），coverage 越低此影響越大。

## 9. 測試

`tests/test_nav_evaluation.py`（純函式 27）、`tests/test_evaluation_service.py`
（唯讀服務 9）、`tests/test_evaluation_report.py`（九章 8）、
`tests/test_evaluation_cli.py`（CLI 5）、`tests/test_gui_evaluation.py`（GUI 5）。
