# QDII-D3 — 估算品質政策與結果展示

本批把「估算品質」從一句中文警告升級成**可程式判讀的六維度證據**，並由
`output_policy()` 決定要不要顯示點估計。設計目標來自規格的三個問題：

| 問題 | 現象 | 本批處理 |
| --- | --- | --- |
| P-04 | `reasons` 只有中文句子，無法排序或機器判讀 | 19 條固定 `kebab-case` 阻斷原因＋唯一權威順序 |
| P-05 | 完全沒有可用資料仍判 `low`，還照印點估計 | 新增 `unusable`，`show_point_estimate=False`，數字改印 `—` |
| P-06 | 披露日只是「推算值」就扣 5 分，仍可能 `high` | 推算日降為 `warn`（最高 `medium`），不再僥倖 `high` |

## 1. 六個維度

`QUALITY_DIMENSIONS` 的順序就是 GUI／報告／測試的呈現順序：

| 維度 | 標籤 | 證據 | `fail` | `warn` | `ok` |
| --- | --- | --- | --- | --- | --- |
| `holdings` | 持倉 | 已揭露權重、`holdings_scope` | 沒有可用持倉；覆蓋 < 50% | 口徑不是 `full_portfolio` | 完整組合且覆蓋足夠 |
| `price` | 價格 | 價格覆蓋率、過期權重、新鮮度落後、provider 健康 | 有效價格覆蓋 < 50% | 有過期報價／provider `degraded` | 全部新鮮 |
| `fx` | 匯率 | 匯率覆蓋率、過期匯率權重、假設匯率權重、provider 健康 | 有效匯率覆蓋 < 50% | 過期或假設匯率 | 全部新鮮 |
| `mapping` | 對應 | 未對應權重、`asset_type` | —（保留權重、不重新分配） | 有未對應權重或類型未確認 | 全部對應 |
| `pit` | 時點 | `pit_status`、披露日是否推算 | `unsafe`（決策時點前資料不可得） | 推算披露日／可信度未知 | `verified-safe` |
| `valuation` | 估值範圍 | 可估值覆蓋率、未覆蓋權重 | 低於 10% 下限；低於 50% | 仍有未覆蓋權重 | 全數可估值 |

每個維度輸出 `QualityDimension(name, status, coverage, detail)`；`coverage` 只在
有分母時才有值（`pit` 恆為 `None`）。`status` 只允許
`ok` / `warn` / `fail` / `unknown`。

## 2. 具名門檻（暫定值）

程式裡不得出現裸數字，全部走 `fa/utils/data_quality.py` 的常數：

| 常數 | 值 | 意義 |
| --- | --- | --- |
| `QUALITY_UNUSABLE_VALUATION_COVERAGE` | **0.10** | 可估值覆蓋率下限；低於此值直接 `unusable` |
| `QUALITY_LOW_HOLDINGS_COVERAGE` | **0.50** | 持倉覆蓋率低於此值 → `low` |
| `QUALITY_LOW_VALUATION_COVERAGE` | **0.50** | 可估值覆蓋率低於此值 → `low` |
| `QUALITY_LOW_PRICE_COVERAGE` | **0.50** | 有效價格覆蓋率低於此值 → `low` |
| `QUALITY_LOW_FX_COVERAGE` | **0.50** | 有效匯率覆蓋率低於此值 → `low` |
| `QUALITY_UNCOVERED_THRESHOLD` | **0.001** | 未覆蓋權重大於此值才列 warn（容忍四捨五入誤差） |

> **這些是暫定預設值，待 QDII-D4 以歷史樣本校準。** 本批只固定語意與位置，
> 不主張 0.10／0.50／0.001 已是最佳切點；校準時只改常數與測試，不動判定流程。

`QUALITY_UNUSABLE_VALUATION_COVERAGE` 與
`fa/models/return_result.MIN_VALUATION_COVERAGE_FOR_POINT_ESTIMATE` 是**同一個
決策的兩端**（估算端與報酬計算端），因此有一條測試釘住兩者相等；`utils` 不
反向 import `models`，避免分層依賴倒置。

## 3. 阻斷原因詞彙

`QUALITY_BLOCKING_REASONS` 共 **19 條**，順序即 severity：`unusable` → `low` →
`warn`，同級內以「資料新鮮度先於口徑與上下文」排列。`blocking_reasons` 一律
按此表排序，**不是**插入順序；`QUALITY_BLOCKING_LABELS` 提供中文標籤給 GUI、
報告與測試共用。

| 級別 | 代碼 |
| --- | --- |
| `unusable` | `no-usable-holdings`、`valuation-coverage-below-floor`、`pit-unsafe` |
| `low` | `holdings-coverage-low`、`valuation-coverage-low`、`price-coverage-low`、`fx-coverage-low` |
| `warn` | `price-stale`、`fx-stale`、`holdings-scope-partial`、`disclosure-date-estimated`、`disclosure-date-unknown`、`mapping-unresolved`、`asset-type-unknown`、`base-nav-stale`、`provider-degraded`、`assumed-fx-rate`、`calendar-fallback`、`uncovered-weight` |

## 4. 等級與輸出政策

| 等級 | 何時 | 顯示點估計 | 強調 | 摘要 |
| --- | --- | --- | --- | --- |
| `high` | 六維度全 `ok` 且無任何 code | 是 | `normal` | 完整（狀態、分數、六維度、無阻斷原因、政策） |
| `medium` | 只有 `warn` 級 code／`warn` 維度 | 是 | `normal` | 同上，並列出阻斷原因 |
| `low` | 任一 `low` 級 code／`fail` 維度 | 是 | `muted` | 同上，標題加「（偏低）」、資產列轉灰 |
| `unusable` | 任一 `unusable` 級 code | **否** | `suppressed` | 估算淨值與漲跌印 `—`，明細仍完整列出原因 |
| `unknown` | 舊紀錄／無法判定 | 是 | `muted` | 標示未知，不阻擋顯示 |

四級都輸出**完整摘要**（狀態、分數、六維度、阻斷原因、輸出政策），差別只在
強調程度與點估計是否顯示——`unusable` 不是「什麼都不說」，而是「說清楚為什麼
不給數字」。

## 5. Top 10 揭露口徑

`holdings_scope="top10"` 代表只拿到前十大持倉（其餘按未覆蓋處理），這是資料
來源限制，不是估算錯誤。此口徑一律產生 `holdings-scope-partial`，因此**品質
等級最高只到 `medium`**，即使六個維度看起來都乾淨也不會是 `high`。

GUI 的品質明細與 Markdown 報告都會出現「**Top 10 揭露**」字樣，避免使用者把
「前十大」誤讀成「完整組合」。此規則不改變 QDII-D1 的揭露口徑與權重處理。

## 6. 估算品質 vs 回測品質（兩套詞彙，不合併）

估算端的 `QualityGrade` 與回測端的 `good` / `warning` / `poor` / `invalid` 是
**不同問題的不同答案**：前者回答「這次估算能不能信、要不要顯示」，後者回答
「這段回測的策略表現如何」。兩者不互轉、不共用欄位；文件與 UI 也不混用。

| 估算（`QualityGrade`） | 意思 | 回測（quality） | 意思 |
| --- | --- | --- | --- |
| `high` | 六維度齊全，可視為可信 | `good` | 回測資料與樣本充足 |
| `medium` | 有小缺陷，仍可參考 | `warning` | 有已知缺口，結論打折 |
| `low` | 覆蓋不足，只能看方向 | `poor` | 樣本不足，不宜下結論 |
| `unusable` | 不顯示點估計 | `invalid` | 回測結果不可用 |
| `unknown` | 舊紀錄未分級 | — | （回測沒有等價級別） |

## 7. 相容與資料落地

- **新寫入**只寫 `QualityGrade` 的值（`high`/`medium`/`low`/`unusable`/`unknown`）；
  既有列的 `partial`／`ok` **不重寫**，讀取層原樣顯示（`fa.gui.formatting` 保留
  舊詞），未知值不拋錯、降級成 `unknown` 並在明細標示。
- **不改 DDL／不加欄**：`quality` 明細與 `quality_policy` 都放在估算 record 的
  JSON 快照（`*_qdii_estimate.json`、`inputs.snapshots[run_id]`）；資料庫只存既有的
  `data_quality`（等級字串）與 `quality_score`。本批不寫入任何資料庫。
- **只有 DB 摘要、沒有 JSON 快照**時，報告與 GUI 會明確輸出「明細不可得」，不會
  靜默給空 dict，也不會假造維度。
- `QualityGrade.from_score()` 保留（標記 `@deprecated`），新流程一律走
  `assess_qdii_quality()`；`assess_quality()` 凍結為相容層，舊呼叫端與既有測試
  行為不變。

## 8. 模組與流程

| 檔案 | 角色 |
| --- | --- |
| `fa/utils/data_quality.py` | 詞彙與政策：`QualityGrade`、`QualityDimension`、19 條 code、門檻常數、`grade_for()`、`output_policy()`、`QualityReport`；`assess_quality()` 相容層 |
| `fa/data/quality_policy.py` | 純函式 `assess_qdii_quality()`：輸入結果列＋`valuation`＋`holdings`＋`providers`，輸出六維度 `QualityReport`；**不 import GUI、不開資料庫** |
| `fa/analysis/nav_estimator.py` | 接線：`as_of`、`valuation=summary`、`holdings`、`providers=_provider_evidence()`；record 寫 `quality` 與 `quality_policy` |
| `fa/application/estimation.py` | `EstimationView.quality` / `quality_source` 與 `quality_detail()`（record → inputs snapshot → 明細不可得） |
| `fa/gui/qdii_estimate.py` | 標題（`headline_text`）、摘要分數、品質明細前三行、Top 10 標示、`muted` 列 |
| `fa/reporting/estimation_report.py` | Markdown 報告：`### Quality dimensions`、`### Blocking reasons`、`Point estimate shown` |

## 9. 驗收與測試

- `tests/test_quality_policy.py`：詞彙、門檻、`grade_for`、`output_policy` 與
  `assess_qdii_quality` 的邊界（0.0999／0.10、0.4999／0.50、0.001、新鮮度落後
  2 vs 3 個 session、top10、PIT、provider degraded、排序）。
- `tests/test_quality_policy_integration.py`：AST 確認估算器只呼叫新入口一次、
  `quality`/`quality_policy` 落地、`quality_detail` 三況、GUI 文案、報告表格與
  「明細不可得」。
- `fund_analyzer_improvement/specs/qdii_d3_check.ps1`：24 條唯讀檢查（含正式庫
  bytes／SHA-256／schema 11 不變）。

## 10. 本批不做

不下載資料、不改 DDL／不寫資料庫、不改 NAV 公式或權重、不新增 provider、不做
GUI 版面重構、不做門檻校準（留給 QDII-D4）、不合併回測品質詞彙、不改既有列。
