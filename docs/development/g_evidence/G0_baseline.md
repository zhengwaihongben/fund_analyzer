# G0 文件凍結與基線（Baseline & Documentation Freeze）

本文件是 G 階段第 0 批的紀錄：先把「現在到底有什麼、跑得起來嗎、文件說得對不對」
固定下來，之後每一批的驗證都與此對照。內容全部來自實際執行，沒有估算值。

* 凍結前的提交：`5d10b92`（README 更新，工作樹乾淨）
* 批次日期：2026-11-27
* 對應計畫：`fund_analyzer_G_stage_development_plan.md` §9 G0

## 1. 環境基線

| 項目 | 值 |
|---|---|
| Python | 3.10.9（`C:\Users\user\AppData\Local\Programs\Python\Python310\python.exe`） |
| SQLite | 3.39.4 |
| pandas / numpy | 2.2.3 / 2.1.3 |
| yfinance / akshare | 1.7.0 / 1.18.88 |
| 安裝來源 | `requirements.txt`（akshare 鎖 `>=1.18.88,<1.19.0`，pandas `<3`，yfinance `<1`） |
| 時區 | 執行環境 Asia/Macau；資料庫內時間一律 UTC（`iso_utc()`） |
| 測試指令 | `python -m unittest discover -s tests -t .` |

## 2. 測試基線

```
python -m compileall -q fa tests scripts fund_analyzer.py fund_analyzer_gui.py
compileall_exit=0

python -m unittest discover -s tests -t .
Ran 1611 tests in 324.651s
OK
```

以 `unittest` 執行（專案的既定方式）。同一批在 conda 3.11 的 pytest 失敗屬環境問題
（Tk tcl 初始化），已於 Stage F1 記錄，不在本批範圍。

## 3. 資料基線（工作資料庫）

`data/database/fund_analyzer.db`，14,376,960 B，`PRAGMA integrity_check` = `ok`，
`schema_version` 最大值 7，23 張表（另有 1 張舊表 `backtest_results` 已無程式引用）。

原始輸出：`python scripts/audit_data_coverage.py`（唯讀 `mode=ro`，不寫入）。

### 3.1 價格（`market_prices` 6,612 列 / `price_revisions` 912 列）

| 代碼 | 市場 / 幣別 | 列數 | 起 | 迄 | `available_at` 缺 | `availability_source='unknown'` |
|---|---|---|---|---|---|---|
| LLY | US / USD | 752 | 2023-11-27 | 2026-11-24 | 0 | 0 |
| JNJ | US / USD | 752 | 2023-11-27 | 2026-11-24 | 0 | 0 |
| MRK | US / USD | 752 | 2023-11-27 | 2026-11-24 | 0 | 0 |
| .NDX | US / USD | 752 | 2023-11-27 | 2026-11-24 | 0 | 0 |
| TMO | US / USD | 501 | 2024-11-18 | 2026-11-17 | 0 | 0 |
| UNH | US / USD | 501 | 2024-11-18 | 2026-11-17 | 0 | 0 |
| ABBV | US / USD | 501 | 2024-11-18 | 2026-11-17 | 0 | 0 |
| AMGN | US / USD | 501 | 2024-11-18 | 2026-11-17 | 0 | 0 |
| AZN | GB / GBP | 507 | 2024-11-18 | 2026-11-18 | 0 | 0 |
| NOVN | EBS / CHF | 510 | 2024-11-18 | 2026-11-18 | 0 | 0 |
| ROP SW | EBS / CHF | 510 | 2024-11-18 | 2026-11-18 | 0 | 0 |
| 以上 8 檔 | NYQ / NMS / LSE / EBS（舊快速刷新路徑） | 9–10 各 | 2026-11-03 | 2026-11-16 | 全部 | 全部 |

舊快速刷新路徑留下的 73 列（8 組 × 9–10 列）沒有 `available_at`、來源為 `unknown`，
PIT 查詢看不到它們；它們與同日期的 US/GB/EBS 正式列重複，屬於可清理的殘留。

### 3.2 匯率（`fx_rates` 815 列 / `fx_revisions` 6 列）

| 幣別（基準 CNY） | 列數 | 起 | 迄 |
|---|---|---|---|
| USD | 779 | 2023-11-27 | 2026-11-26 |
| GBP | 18 | 2026-11-03 | 2026-11-26 |
| CHF | 18 | 2026-11-03 | 2026-11-26 |

### 3.3 淨值與其他

* `official_nav`：1,188 列（基金 `000369`，2022-01-04 – 2026-11-25）。
* `estimation_runs` / `estimation_inputs` / `estimation_results`：各 43 列。
* `funds` 1、`assets` 10、`holdings_snapshots` 1、`holdings` 10（唯一一季持倉快照）。

### 3.4 研究資料

* `strategy_backtest_runs` 20 筆，全部 `model_version = 2.3.2`、`look_ahead_status = unknown`；
  `strategy_backtest_equity` 10,125、`_trades` 4,895、`_rebalances` 2,475、`_orders` 8,155。
* `strategy_backtest_quality` 只有 6 筆（F3 之前的 run 沒有品質紀錄，屬預期）。
* `strategy_definitions` 0 筆（F6 功能尚無人使用）。

## 4. 缺口偵測實驗（G1 的輸入，本批只做實驗）

### 4.1 價格：交易日層缺失幾乎不存在

`scripts/audit_price_completeness.py` 把同一窗口的 Yahoo 日線與資料庫列逐一比對
（以交易日曆判定應有日期）：

| 代碼 | 窗口 | 廠商 | 已存 | 缺 | 多 |
|---|---|---|---|---|---|
| LLY | 2023-11-27 – 2024-11-18 | 247 | 247 | 0 | 0 |
| LLY | 2024-11-18 – 2025-11-18 | 251 | 251 | 0 | 0 |
| LLY | 2025-11-18 – 2026-11-18 | 252 | 252 | 0 | 0 |
| JNJ / MRK | 2024-11-18 – 2026-11-18 | 502 | 502 | 0 | 0 |
| AZN | 2024-11-18 – 2026-11-18 | 507 | 507 | 0 | 0 |
| NOVN | 2024-11-18 – 2026-11-18 | 500 | 500 | 0 | 0 |
| TMO / UNH / ABBV / AMGN | 2024-11-18 – 2026-11-18 | 502 | 501 | 1（2026-11-18 尚未抓到） | 0 |
| .NDX | 2023-11-27 – 2026-11-25 | 753 | 752 | 1（2026-11-25） | 0 |

結論：價格缺口是**時間層**（各檔起點不同、US 四檔只到 2026-11-17）與最後一日未更新，
不是交易日中間的斷點。G1 的價格缺口偵測應以「起點 / 終點 / 最新交易日」為主。

### 4.2 匯率：這是真正的缺口

資料庫只有 3 個幣別（USD / GBP / CHF），G0-A05 因此定義為「涵蓋資料庫全部幣別」，不是「≥ 8 個幣別」——把幣別補到 8 個屬於 G1 的資料補齊，不是 G0 的範圍。以下是全部 3 個幣別，以美股交易日為分母，`fx_rates` 與 Yahoo 三年匯率的差集：

| 幣別 | 已存 | 廠商 | 應有交易日 | 缺 | 起 | 迄 |
|---|---|---|---|---|---|---|
| USD | 779 | 779 | 752 | 0 | — | — |
| GBP | 18 | 779 | 752 | **735** | 2023-11-27 | 2026-11-02 |
| CHF | 18 | 779 | 752 | **735** | 2023-11-27 | 2026-11-02 |

GBP / CHF 幾乎整段缺失，且廠商三年資料其實抓得到 → 這一類缺口是「沒下載」，不是
「資料源沒有」。對照 `strategy_backtest_runs` 的異常：2024 年起的 run 全部是
`missing-fx`，與此完全一致。

### 4.3 對現有 run 的影響

`strategy_backtest_quality` 的 6 筆全部是 `invalid`：

| run | 策略 | 期間 | 分數 | 價格覆蓋 | FX 覆蓋 |
|---|---|---|---|---|---|
| `68c49614…` | First Trying | 2024-06-15 – 2026-11-24 | 2.4 | 79.6 % | 2.35 % |
| `06e36643…` | first trying | 同上 | 2.4 | 81.7 % | 2.45 % |
| `fd096bc9…` | first trying | 同上 | 0.0 | 0 % | 100 % |
| `924d47fd…` | trying first | 2024-02-14 – 2026-11-23 | 71.9 | 71.9 % | 100 % |
| `dfd6e899…` | trying first | 同上 | 71.9 | 71.9 % | 100 % |
| `020c8450…` | trying first | 同上 | 0.0 | 0 % | 100 % |

（FX 覆蓋 100 % 的三筆是 2024-02 起、但資產是美股，2026-11-03 之後才有匯率，
數值合理；價格覆蓋 71.9 % 的兩筆對應使用者提到的 TMO。）

## 5. 本批的程式與文件改動

* 文件整理：`docs/README.md`→`docs/guides/document_index.md`、`docs/usage.md`→
  `docs/guides/usage.md`、`docs/troubleshooting.md`→`docs/guides/troubleshooting.md`；
  索引改為相對路徑並補上 `BACKTEST_GUIDE.md`、backfill 兩份文件與 G 階段入口；
  `README.md`、`BACKTEST_GUIDE.md`、`scripts/build_project_review_package.py` 的引用同步更新。
  連結檢查：41 條索引連結、README 與 BACKTEST_GUIDE 全部指向存在的檔案。
* 新增唯讀稽核腳本：`scripts/audit_data_coverage.py`（資料庫全貌）、
  `scripts/audit_price_completeness.py`（廠商 vs 已存交易日）。
* 新增需要管理員權限的清理輔助：`docs/guides/g0_cleanup_elevated.cmd`（見 §6）。

## 6. 未完成事項與已知限制

* `_tmp/`、`_pytmp/`、`.pytest_cache/`、8 個 `pytest-cache-files-*` 目錄帶有繼承的
  `Everyone (DENY)` 與 Low integrity ACL，一般權限無法刪除；已產出
  `docs/guides/g0_cleanup_elevated.cmd`（`takeown` + `icacls` + `rd`），需以管理員身分執行。
  它們都是空的、且被 `.gitignore` 排除，不影響系統。
* 根目錄三個 log（`fatal.log`、`fund_analyzer.log`、`launch_stdout.log`）被其他行程持有，
  目前無法刪除；下次 GUI 完全關閉後可直接刪。
* 價格可追溯性只到 **2024-11-18**（除 LLY/JNJ/MRK/.NDX 到 2023-11-27），
  2016–2018 的 `us-tech-health-equal` run 需要 2015 年起的資料，現階段做不到。
* 舊快速刷新路徑的 73 列 `unknown` 價格仍是資料品質負債，G1 要決定保留或清理。
* `market_prices` 的價格代碼共 11 個（LLY / JNJ / MRK / .NDX / TMO / UNH / ABBV / AMGN / AZN / NOVN / ROP SW），全部列入 §4.1 比較；`fx_rates` 只有 USD / GBP / CHF 3 個幣別，全部列入 §4.2 比較。缺口型態結論：價格 = 時間層（起點 / 最新交易日），匯率 = 完全沒下載的歷史段。
* 本批**沒有**修復任何缺口、沒有下載資料、沒有改動 `fa/` 內的回測／資料程式。
