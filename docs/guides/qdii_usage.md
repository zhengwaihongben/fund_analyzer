# QDII 使用指南（D1–D5）

本檔收錄 QDII 估算相關的操作說明：持倉修訂與 strict PIT、資料品質稽核、
估算品質政策、估算準確度評估與資產類別政策。GUI 快速開始、CLI 摘要與其他功能見
[usage.md](usage.md)。

本檔章節：

1. [QDII holdings revisions, strict PIT and coverage (QDII-D1)](#qdii-holdings-revisions-strict-pit-and-coverage-qdii-d1)
2. [資料品質稽核 (QDII-D2)](#資料品質稽核-qdii-d2)
3. [估算品質政策 (QDII-D3)](#估算品質政策-qdii-d3)
4. [QDII 估算準確度評估 (D4)](#qdii-估算準確度評估-d4)
5. [資產類別政策（QDII-D5）](#資產類別政策qdii-d5)

## QDII holdings revisions, strict PIT and coverage (QDII-D1)

QDII holdings now live in an append-only revision ledger. Every import keeps the
disclosure type (`observed` / `estimated` / `unknown`), its source and evidence,
the raw payload hash, and a `revision_no`; re-importing identical content is a
no-op, while a changed weight appends a new revision. Use the importer rather
than editing the database by hand:

```bash
python scripts/import_qdii_holdings.py --database data/database/fund_analyzer.db \
  --fund 017436 --csv holdings.csv --quarter 2026Q3 \
  --holding-date 2026-09-30 --disclosure-date 2026-10-21 \
  --disclosure-type observed --disclosure-source eastmoney \
  --disclosure-evidence "sha256:<原文摘要>" --scope top10 --apply
```

It defaults to a dry run; `--apply` writes. It refuses (exit 2) an `observed`
disclosure without source/evidence, a weight sum above 100 %, duplicate asset
ids, or a database that still uses schema v11 (run
`python scripts/upgrade_database.py --database PATH --yes` first). Audit the
ledger with `python scripts/audit_qdii_holdings.py --database PATH [--json]`;
`--strict` exits 1 when any quarter still relies on an estimated or unknown
disclosure date.

Estimates default to the lenient point-in-time rule; `--qdii-strict-pit` (or the
GUI checkbox「嚴格 PIT（僅用已驗證披露日）」) drops estimated quarters and may fall
back to the last verified one. Run records store `strict_pit` and
`holdings_pit_status`. Quality lines report the scope (`top10` / 部分揭露 /
`unknown_scope`), the disclosed weight, and four coverage layers (holdings,
price, FX, valuation); a valuation coverage below 10 % only lowers the quality
grade (reason code `low-valuation-coverage`) and never renormalises the missing
weight. Full design and schema: [qdii_d1_holdings.md](../development/qdii_d1_holdings.md).

## 資料品質稽核 (QDII-D2)

資料品質工具只讀不寫；正式庫仍在 schema 11，任何寫入或升級請先複製資料庫
（見 [database_safety.md](../development/database_safety.md)）。

- **總覽報告** — metadata、表計數、覆蓋率、缺口、新鮮度、修訂原因、估計輸入、
  provider 健康狀態；`--check-conflicts` 才會連網比對 vendor 價格：

  ```bash
  python scripts/audit_qdii_data_quality.py --database data/database/fund_analyzer.db
  python scripts/audit_qdii_data_quality.py --database COPY.db --json --markdown output/audit.md
  ```

- **缺口檢查（CI 用）** — 每個價格/FX series 的缺漏交易日；`GAPS: OK` 代表沒有
  error 級問題，`--fail-on-warning` 會讓 warning 也回傳 1：

  ```bash
  python scripts/check_price_fx_gaps.py --database COPY.db --start 2025-01-01 --end 2026-11-28 --scope both
  ```

- **新鮮度** — 以「該市場自己的交易日」計算，`as_of` 當天不算；落後超過 2 個
  已完整交易日才算 stale；日曆未收錄的年份一律 `unknown`（`stale-unknown`），
  不會被當成 fresh。

- **修訂原因** — 新的修订列只接受 `pipeline-refresh`、`restatement`、
  `backfill`、`manual-fix`；舊列的描述文字保留不重寫，稽核會分開列出。

- **provider 健康** — `python scripts/provider_health.py --kind price|fx --json`
  從資料庫證據回答（最後成功、最後資料日、落後交易日、錯誤類型）；`--probe`
  才會實際抓一小段資料。

- **匯率方向** — 匯率一律是 CNY per unit；`validate_fx_direction` 會把顛倒的
  報價標成 `reciprocal`（整條拒絕）或 `out-of-band`（保留 bars + warning），
  不會靜默寫入。設計文件：[qdii_d2_data_quality.md](../development/qdii_d2_data_quality.md)。

## 估算品質政策 (QDII-D3)

估算結果現在附帶可機器判讀的品質資訊；四級（`high`／`medium`／`low`／
`unusable`）都會顯示完整摘要，差別只在強調程度與是否顯示點估計。

- **要不要相信數字** — `unusable` 代表資料不足以產生可信的點估計：估算淨值與
  漲跌顯示 `—`，明細仍會列出六個維度（持倉、價格、匯率、對應、時點、估值範圍）
  與對應的阻斷原因；`low` 會把標題標成「（偏低）」並把資產明細轉灰。GUI 的
  「資料品質」欄位同時顯示等級與分數。

- **Top 10 揭露** — 若持倉只取得前十大（`holdings_scope=top10`），品質等級
  **最高只到 `medium`**：未揭露的權重按未覆蓋處理，不是 0% 報酬。GUI 與
  Markdown 報告都會標示「Top 10 揭露」，請不要把前十大當成完整組合。

- **舊紀錄** — 既有紀錄的 `partial`／`ok` 不會被改寫，畫面照原樣顯示；沒有品質
  明細快照的紀錄（例如只從資料庫摘要回讀）會明確標示「明細不可得」，不會假造
  維度。設計文件：[qdii_d3_quality_policy.md](../development/qdii_d3_quality_policy.md)。

## QDII 估算準確度評估 (D4)

一鍵評估已保存的 QDII 估算與官方 NAV 的差距（唯讀，不產生新估算、不寫資料庫）：

```
python -m fa.cli 000369 --qdii-evaluate
python -m fa.cli 000369 --qdii-evaluate --qdii-evaluation-all-runs
python -m fa.cli 000369 --qdii-evaluate --qdii-evaluation-output output\reports
```

- `--qdii-evaluate`：只讀評估，預設每個（基金, 目標日）只留最新一筆估算；
  `--qdii-evaluation-all-runs` 關閉去重，逐筆列出。
- `--qdii-evaluation-output DIR`：另寫 Markdown／CSV／JSON 三份產物；
  只給旗標不給目錄時結果印在 stdout。
- 官方 NAV 只按 `official_nav.nav_date` 精確配對；缺官方 NAV 的估算列為
  `pending`（原因碼 `official-nav-missing`），不插補、不推估。
- 誤差語義：`error = estimated_nav - official_nav`（NAV 絕對值），
  `relative_error` 才除上官方 NAV；MAE 一律是 NAV 絕對誤差，MAPE 才是百分比。
  引用 MAE 時必須同時給樣本數（n）。

設計與判讀規則：[qdii_d4_evaluation.md](../development/qdii_d4_evaluation.md)。

## 資產類別政策（QDII-D5）

估算只對「已建模」的資產類別估值：`equity`、`equity_etf`、`etf`、`bond_etf`、`cash`。
其餘類別（`money_market`、`bond`、`fund`、`derivative`、`other`、`unknown`）
**保留權重但不估值**，品質報告以 `mapping-asset-type-deferred`（已識別但未建模）
與 `mapping-asset-type-unknown`（類別未確認）分開列出，不再混進 `mapping-unresolved`。
政策表在 `fa/models/asset_policy.py`，細節見 `docs/development/qdii_d5_asset_classes.md`。

- 現金利率來源若是未知字串，會標成 `unverified` 並保留原利率；未提供利率時用
  `CASH_ASSUMPTION_RATE`（0.0）並在 warning 標明假設值。
- 「貨幣市場 ETF」依 ETF 處理，不歸類為 `money_market`。
