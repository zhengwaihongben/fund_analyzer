# QDII-D5 資產類別政策（asset class policy）

本文件說明 QDII 估算如何決定「哪些資產類別可以估值、哪些保留權重但不估值」。
政策表是唯一來源：`fa/models/asset_policy.py`。程式碼不再用散落的 `if` 判斷類別。

## 1. 為什麼需要政策表

文件可以揭露十幾種資產類別（股票、ETF、債券、貨幣市場工具、基金、衍生品…），
但資料層只有股票／ETF／債券 ETF 的價格與外匯，現金的利率則是假設值。
若把「沒有價格」誤當成「沒有對應」，品質報告會把政策結果說成 mapping 失敗，
使用者就看不出實際原因。政策表把三件事分開：

1. **可估值（coverage eligible）** — 有計算器、有價格來源、有明確的幣別規則。
2. **已識別但未建模（deferred）** — 認得出類別，但缺資料或模型，保留權重、不估值。
3. **無法識別（unknown）** — 名稱與宣告都沒有可用線索。

## 2. 政策表的十一列

| asset_type | valuation_model | coverage_eligible | deferred_reason |
| --- | --- | --- | --- |
| `equity` | `price-ratio` | 是 | — |
| `equity_etf` | `price-ratio` | 是 | — |
| `etf` | `price-ratio` | 是 | — |
| `bond_etf` | `total-return-price` | 是 | — |
| `cash` | `fixed-rate` | 是 | — |
| `money_market` | `deferred` | 否 | `provider-capability-missing` |
| `bond` | `deferred` | 否 | `missing-coupon-fields` |
| `fund` | `deferred` | 否 | `no-nav-provider` |
| `derivative` | `deferred` | 否 | `requires-contract-terms` |
| `other` | `deferred` | 否 | `no-valuation-model` |
| `unknown` | `deferred` | 否 | `asset-type-unconfirmed` |

`equity_etf` 是 D5 新增的類別：它與 `etf` 共用同一個報酬公式（調整收盤價比率），
但分開宣告才能在政策表與品質報告裡區分「股票 ETF」與「其他 ETF」。

## 3. 延後估值的四類（保留權重）

`money_market`、`bond`、`fund`、`derivative`（以及 `other`、`unknown`）都走
`deferred` 模型。估算器遇到這些類別時：

- 回傳 `unsupported-asset`，權重**原樣保留**，不重新分配到其他持倉；
- `extra` 帶三個鍵：`asset_type`（類別值）、`asset_policy`（`deferred`）、
  `deferred_reason`（上表的原因碼）；
- 產生一則 warning，說明「已識別但未建模、保留權重、不估值」。

原因碼的意義：

- `missing-coupon-fields`：個別債券需要票息、到期日、久期等欄位，現行 schema 沒有。
- `provider-capability-missing`：貨幣市場工具沒有 provider capability（`money_market`
  不在 `price_asset_types()` 裡）。
- `no-nav-provider`：基金需要基金淨值來源，目前只有持倉標的的價格來源。
- `requires-contract-terms`：衍生品需要合約條款（名目、標的、到期），無法從持倉揭露推得。
- `no-valuation-model`：其他資產沒有可用的估值模型。
- `asset-type-unconfirmed`：名稱與宣告都無法確認類別。

## 4. 現金與 `CASH_ASSUMPTION_RATE`

現金可估值，利率來源必須是已知清單之一（`policy_rate`、`market_rate`、`manual`）。
沒有提供利率時，估算器使用 `CASH_ASSUMPTION_RATE`（目前 0.0，即 0% 年利率），
並在 warning 中標明「假設年利率 0.00%」。D5 不動這個數值，只把它標成
「未驗證的假設」：`CASH_ASSUMPTION_RATE` 仍是 0.0，但來源欄位是 `assumption`，
使用者看得到它不是市場資料。

若來源字串不在已知清單，估算器保留原利率，但把 `rate_source` 標成 `unverified`
並發出 warning——不因為一個未知字串就丟掉使用者的輸入。

## 5. 名稱分類（classifier）

`fa/data/asset_classifier.py` 只做保守推斷：

- 債券 ETF 先於一般 ETF（`債券ETF` 不會被當成 `etf`）；
- ETF 先於貨幣市場——`貨幣市場ETF` 是 ETF，不是 `money_market`；
- `MONEY_MARKET_MARKERS` 有十個詞（货币市场、貨幣市場、货币基金、貨幣基金、
  现金管理、現金管理、同业存单、同業存單、存款证、存款證）；
- 現金 markers 只收明確詞（现金、現金、存款、银行间、銀行間、货币资金、貨幣資金），
  **移除**了裸的「货币／貨幣」，避免把「貨幣」這種泛稱誤判成現金；
- 不會從名稱猜 `bond`、`fund`、`derivative`——這些只能靠揭露宣告（declared）。

## 6. 品質層的三分解

`fa/data/quality_policy.py` 的 mapping 維度把未覆蓋權重拆成三塊：

1. **deferred**：已識別但未建模 → `mapping-asset-type-deferred`（warning 級）；
2. **unknown**：類別無法確認 → `mapping-asset-type-unknown`（warning 級）；
3. **unresolved**：類別可估值但價格／幣別對不上 → `mapping-unresolved`（blocking）。

detail 會寫出「已知類型未建模 N 筆（原因）」與「資產類型未確認 N 筆」，
讓讀者知道權重為什麼沒被估算。`UNRESOLVED_STATUSES` 只收
`missing-currency` 與 `currency-mismatch`；`unsupported-asset` 不再算 mapping 失敗。

## 7. Provider capability

`price_asset_types()` 回傳 price provider 宣告可服務的類別聯集
（目前 `equity`、`equity_etf`、`etf`、`bond_etf`）。現金沒有價格 provider，
它靠利率模型。`providers_for("price", asset_type=…)` 對上述四類有值，
對 `money_market`、`bond`、`fund`、`derivative` 為空——這正是
`provider-capability-missing` 的由來。

## 8. 測試

- `tests/test_asset_policy.py`：政策表完整性與原因碼。
- `tests/test_asset_classifier.py`：名稱分類的保守性（含「貨幣市場 ETF 仍是 ETF」）。
- `tests/test_returns_equity_etf.py`：股票 ETF 計算器、deferred 的 extra 三鍵、
  債券 ETF 的 `total-return-required`、現金來源。
- `tests/test_quality_asset_types.py`：品質層三分解、`price_asset_types()` 對齊。
- `tests/test_asset_mapping.py`、`tests/test_return_calculators.py`：既有對照組。
