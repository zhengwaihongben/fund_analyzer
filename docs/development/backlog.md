# Backlog — non-blocking review notes (V2.4 hand-off)

Recorded 2026-11-21 while closing V2.4. Nothing here blocks acceptance; each item
is a known limitation or a deliberate scope cut, kept so the next developer sees
it instead of rediscovering it.

## Environment limits

- **D-10** — opening an exported Markdown report by double-click could not be
  verified: this VM has no `.md` file association. Export itself is proven
  (`v24_evidence/E-10.md`: 3,381 B backtest + 3,140 B estimate report).

## Stage B — estimation GUI

- History ordering and the 1…200 limit are owned by the service
  (`list_estimates`), not the widget; the GUI does not re-sort.
- Stored look-ahead is rendered from the persisted boolean when the record has
  no `look_ahead_status` column value (four-state text only for new runs).
- The `estimate=` handover record is intentionally never marked persisted.

## Stage C — backtest GUI

- The canvas chart scales total and benchmark independently (two normalised
  series), so the two lines are comparable in shape but not in absolute level.
- No intermediate progress text during a run — only Running → Completed/Failed.
- `tests/test_gui_backtest_view.py` keeps a `if __name__ == "__main__"` block
  in the middle of the file (harmless, slightly odd).

## Stage D — reports & history

- The report centre renders Markdown only; HTML reports stay a CLI concern.
- The CLI `list` keeps ascending `run_id` order (D-02 contract) while the GUI
  history uses `created_at DESC`.
- A reused/historical run shows 「成本來源未持久化」 because the cost-source
  mode is request metadata and is never stored.

## Stage E — acceptance

- Coverage is line coverage measured by the stdlib tracer, not branch coverage;
  GUI tests are excluded from the measurement (Tk teardown aborts the traced
  interpreter).
- GUI coverage is a second tier: `scripts/gui_coverage.py` runs one child process
  per `tests/test_gui*.py` module (aggregate 60 %, per module 30 %, ≥328 tests)
  and writes `docs/development/gui_coverage.md`. It runs in the release gate only;
  every batch delivery just needs the GUI subset green.
- `fa/backtesting/{engine,data_access}.py` and `fa/data/price_pipeline.py` sit
  just under 90 % but are in the informational EXTRA set, not the CORE gate.

## Stage G — research infrastructure (2026-11-27 … 2026-11-28)

G0–G6 的已知限制集中在此，來源是各批證據文件的「已知限制」段；本節只彙整、不改寫原意。

### G1 — data management

- FX 分母以週一至週五計（766 個週間日），與美股指數口徑（735）不同；改用美股日曆需先改規格與 `fx_pipeline.previous_fx_session` 語意（`g_evidence/G1_data_management.md` §5）。（P2 已收斂：分母 753，見 02_g1 §4.1）
- 基準指數 `.NDX` 在 G1 交付時仍不在 `market_prices`（G1 只做 inventory，不下載）；已於 G1 之後的批次補入，正式庫現況 752 筆（`g_evidence/G1_data_management.md` §5 追記）。
- legacy 73 列只標記、不刪除、不補 `available_at`（`g_evidence/G1_data_management.md` §5）。
- GUI 查詢是同步 service 呼叫包在 worker 裡，未改成非同步資料庫 API（`g_evidence/G1_data_management.md` §5）。
- incremental 更新只補「最後一筆之後」，不回填中間缺口；中間缺口要用 `missing` 或 `backfill`（`g_evidence/G1_data_management.md` §5）。

### G2 — strategy versioning

- 重用既有 run 時摘要顯示「重用既有 run（版本 …）」，版本標籤來自該 run 的 `strategy_version_id`（截短顯示；`{name} v{n}` 需另查定義）（`g_evidence/G2_versions.md` §7）。
- 版本 id：backfill 用決定性 `v1-<strategy_id>`，新版本用 uuid4；兩者格式不同，但皆不驗證格式（`g_evidence/G2_versions.md` §7）。
- `runtime_snapshot` 只讀不寫；`spec_json.runtime` 是唯一真相來源（`g_evidence/G2_versions.md` §7）。
- 刪除由 application 檢查（run 無 FK）；SQLite `foreign_keys` 設定差異不影響行為（`g_evidence/G2_versions.md` §7）。

### G3 — experiments

- 變體不掛 `strategy_version_id`：變體 spec 與任何保存版本都不同，硬掛會污染來源追溯（`g_evidence/G3_experiments.md` §7）。
- 執行是序列的；SQLite 單寫入者，平行只會放大鎖等待（`g_evidence/G3_experiments.md` §7）。
- 參數軸只支援離散值；連續掃描屬 G4（`g_evidence/G3_experiments.md` §7）。
- `momentum_window` 下限 20，與引擎一致（`g_evidence/G3_experiments.md` §7）。
- 預檢的資料覆蓋是非 PIT 的快速檢查；真正的 PIT 判定仍由引擎執行時決定（`g_evidence/G3_experiments.md` §7）。
- 實驗與策略版本無外鍵；版本被刪除後，實驗執行會因為 `base_version_id` 失效而失敗（不會自動刪除實驗）（`g_evidence/G3_experiments.md` §7）。
- 實驗結束狀態若為 `completed_with_warnings`，代表有變體的回測產生了異常（例如 `cash-limited` 或 `stale-valuation`），不必然是失敗（`g_evidence/G3_experiments.md` §7）。
- 關閉 GUI 只送出取消訊號並等待最多 2 秒；極慢的單一變體會在下一次邊界檢查時才停止（`g_evidence/G3_experiments.md` §7）。
- 只有 `ready`／`running` 的實驗可以取消；已結束的實驗呼叫 `cancel_experiment()` 會丟 `ExperimentFrozen`（`g_evidence/G3_experiments.md` §7）。
- 「預檢後凍結」指的是定義不可再改；`failed` 的實驗可以重新預檢，也可以刪除（前提是沒有任何組合列）（`g_evidence/G3_experiments.md` §7）。
- `update_experiment(benchmark="")` 會把基準清成 `None`；不傳 `benchmark` 則保留原值（`g_evidence/G3_experiments.md` §7）。

### G4 — validation

- 統計以 iid 日報酬為前提；bootstrap 只給平均報酬的信賴區間，未處理序列相關（`g_evidence/G4_validation.md` §9）。
- 相鄰 fold 的測試窗不重疊，但可能共用同一段行情，顯著性偏樂觀（`g_evidence/G4_validation.md` §9）。
- 本批 5 個 fold 只有 19 個 OOS 觀測，全部 `insufficient_sample`，沒有任何 fold 達到顯著——這是事實，不是缺陷（`g_evidence/G4_validation.md` §9）。
- 靈敏度只讀 G3 的離散格點，未做成本或滑價壓力測試（`g_evidence/G4_validation.md` §9）。
- 沒有平行執行；fold × 變體數量線性成長（`g_evidence/G4_validation.md` §9）。
- OOS 失敗只保留 IS 指標，不重試，也不以 0 報酬代替（`g_evidence/G4_validation.md` §9）。
- 驗證結果尚未進入報告／匯出（留待 G5）（`g_evidence/G4_validation.md` §9）。
- 統計方法未包含 Deflated Sharpe、Reality Check，屬刻意延後（`g_evidence/G4_validation.md` §9）。

### G5 — visualisation

- 圖表只描述已保存的結果，不做統計推論；p 值與 BH 校正仍由 G4 的服務提供（`g_evidence/G5_visualization.md` §8）。
- 熱圖儲存格取 completed 變體的平均值；同格若有失敗／缺值，以紅點與「N 失敗／M 缺值」標示，但不畫離散程度（`g_evidence/G5_visualization.md` §8）。
- 滾動統計以權益曲線回推日報酬，未使用外部報酬序列（`g_evidence/G5_visualization.md` §8）。
- 報告為 Markdown；HTML／圖表嵌入不在本批範圍（`g_evidence/G5_visualization.md` §8）。
- 匯出報告不使用 worker，檔案很大時會短暫阻塞 UI（目前資料量下可接受）（`g_evidence/G5_visualization.md` §8）。
- 跨幣別比較仍不支援（D-G11），與 G4 的限制一致（`g_evidence/G5_visualization.md` §8）。

### G6 — research delivery

- SVG 與 Tk Canvas 不共用繪圖程式；標記與顏色一致，但座標不逐像素相同，版面變更時兩邊要一起改（`g_evidence/G6_delivery.md` §8）。
- 有未 checkpoint WAL 且缺 `-shm` 時，所有唯讀檢視一律拒絕；使用者要先關閉寫入者或執行升級腳本（腳本會連 `-wal` 一起備份）（`g_evidence/G6_delivery.md` §8）。
- 升級備份（含 `-wal`／`-shm`）會讓暫存用量接近兩倍，且不自動清理（`g_evidence/G6_delivery.md` §8）。
- 研究包不含原始價量資料；要重現結果需要同一個資料庫與相同的 `data_fingerprint`（`g_evidence/G6_delivery.md` §8）。
- `verify_bundle` 沒有產品內建 UI，目前是函式與測試入口；若需要 GUI 驗證畫面，屬下一個批次（`g_evidence/G6_delivery.md` §8）。

### 未排程的審查建議

`fund_analyzer_improvement/review_state_20261129_plan_audit.md`（2026-11-29 審查）記錄的待改善項中，P1 已處理 A8、B1–B8（文件與階段狀態同步）。尚未排程：A1–A7、B9–B16、C1–C3。

### G 階段交付

- tag `g-stage-20261129`（annotated）；單一交付記錄見 `docs/development/release_manifest_gstage.md`。
- schema 11；`1,959 tests` `OK`（G6 實跑 `634.597 s`，P1 未重跑）。
- G0–G6 的交付 zip 與 digest 見 `dist/` 與 `docs/development/review_records/SHA256SUMS_G*.txt`。

## P2 — data coverage fixes (2026-11-29)

- A1 benchmark coverage：`coverage.py` 新增 benchmark scope；資料管理 GUI 顯示「基準」列與輸入欄。
- B11 FX denominator：改為基準交易日曆（753），規格 §4.1。
- A2 G1-A13：GBP/CHF 已在正式庫補齊（見 `g_evidence/P2_data_coverage.md`）。
- B12：使用者選擇「之後再決定」，未實作。

## P3 — research bundle provenance & verification (2026-11-29)

- A3 provenance：manifest 新增 `environment`（Python／Tk／`fa`、套件版本、git commit 與失敗原因）與 `verification_warnings()`；`verify_bundle(strict=True)` 可把 warnings 升級為失敗；非 git 匯出仍成功（`unknown` + reason）。
- A4 data_snapshot：`fa/reporting/data_reference.py` 以 canonical JSON bytes 計算 `market_prices`／`fx_rates` 的 `rows`/`sha256` 與 series digest；不含原始價量。
- A5 驗證入口：`scripts/verify_research_bundle.py`（exit 0／1／2、`--json`、`--strict`、`--database`）與 GUI「驗證研究包」；舊包向後相容（warnings + `data_snapshot` skipped）。
- 測試：`test_research_bundle` 21、`test_verify_research_bundle` 7、`test_gui_bundle_verify` 3；文件同步含 `usage.md`、`07_g6_research_delivery.md` 與本檔。

## P5 — tech-debt batch (2026-11-29)

- B9：SVG 與 Tk Canvas 共用 `fa/reporting/chart_geometry.py` 的 view-model（座標、顏色、標記），
  兩邊不再各自算幾何；`tests/test_chart_geometry.py` 與 `tests/test_gui_chart_parity.py` 鎖住一致性。
- B10：GUI 覆蓋率第二層 gate `scripts/gui_coverage.py`（每個 GUI 測試模組一個子程序，
  60 %／30 %／≥328 tests），報告 `docs/development/gui_coverage.md`；與 `coverage_core.py` 的
  CORE 90 % gate 互補，只在 release gate 執行。
- B13：升級備份回報檔案數與大小，成功後預設只留最近 3 份（`--keep-backups`，0 = 不清理）。
- B14：缺 `-shm` 的唯讀 WAL 拒絕訊息改成三步復原指引；`troubleshooting.md` 新增同名章節，
  `usage.md` 補唯讀複本說明；行為不變（仍拒絕、不自動 checkpoint）。
- P4.1（P4 複審 low）：測試與 `.git` 解耦（無 `.git` 的樹也能全綠）、`verify_research_bundle`
  數量行改前綴 `檔案數：`、`export_results_csv` 先載入實驗再檢查覆寫。

## P6 — production empirical loop & cross-currency comparison (2026-11-29)

- B12：`scripts/p6_empirical_loop.py`（`backup`／`rehearse`／`verify-copy`／
  `apply`／`restore`／`verify`）把完整研究循環先在複本上跑通並驗收，再以
  `--i-have-authorisation` 寫入正式庫；備份記錄 db／`-wal`／`-shm` 的 bytes 與
  SHA-256，apply 失敗會自動還原並回報失敗階段。
- 正式庫由 20 筆 run 增加到 69 筆（3 筆 base + 4 筆實驗 + 42 筆驗證）、
  `strategy_definitions`／`strategy_versions` 各 3、實驗 1、研究 2、fold 14、
  trial 28；三份研究包驗證通過（證據見 `g_evidence/P6_empirical_loop.md`）。
- B16：`fa/reporting/currency_conversion.py` 與
  `fa/application/currency_comparison.py` 提供跨幣種比較（預設 CNY，三角換算、
  最近 5 個 FX 交易日回退、缺值門檻 2 %／10 日）；`scripts/compare_runs_in_base.py`
  是同幣別 no-op、跨幣別才載入 FX 的 CLI。GUI 入口留到 P6.1，引擎仍只產生
  CNY 基準 run。
- P6.2（P6 複審 F1／F4／F5／F6）：跨幣別比較的 run identity 與金額標籤改用換算後
  基準幣別（不再寫死 CNY）；`restore` 改為同目錄暫存檔 + `os.replace` 原子替換，
  複製失敗時原 DB 不動；P6 證據補記實驗 `status=completed_with_warnings`
  （4 筆變體皆有 cash-limited anomaly）與變體 2 的 `-1` run_id 去重後綴。

## QDII-D1 — holdings provenance & PIT (2026-11-29)

- Schema v12：`holdings_snapshot_revisions`／`holdings_revision_assets`／
  `asset_symbol_mappings`；既有的 `holdings_snapshots`、`estimation_runs`、
  `estimation_results` 補 provenance、PIT 與四層 coverage 欄位。舊資料回填
  `revision_no = 1`，披露型別只回填 `estimated`／`unknown`、scope 只回填
  `top10`／`partial`，不假造 `observed` 或 `full_portfolio`。
- Revision 身分用 canonical JSON 的 sha256 + `fetched_at` 取 sha1 20 碼；
  `(fund_code, quarter)` 內 `revision_no` 遞增，同內容重跑不新增 revision。
- 四態 PIT（`verified-safe`／`estimated-disclosure`／`unsafe`／`unknown`）與
  嚴格模式：CLI `--qdii-strict-pit`、GUI 勾選，run record 記 `strict_pit` 與
  `holdings_pit_status`。
- `holdings_scope` 四值（`top10`／`partial`／`full_portfolio`／`unknown_scope`）
  加 `total_reported_weight`；四層 coverage（holdings／price／fx／valuation）
  分母固定為已揭露權重，`coverage_ratio` 保留為 valuation 層。可估值覆蓋率
  低於 10 % 只降級（`low-valuation-coverage`），不拒絕估算。
- `scripts/import_qdii_holdings.py`（dry-run／`--apply`、observed 需來源＋證據、
  原始 payload 存 `data/qdii_raw/`）與 `scripts/audit_qdii_holdings.py`
  （`--json`／`--strict`）。
- 資產分類新增 `equity_etf`／`bond`／`money_market`／`fund`／`derivative`／
  `other`；`bond`／`fund` 不再別名成 ETF，未支援時明示「因資產類型無法確認而
  未估值」。symbol mapping 以 `asset_symbol_mappings` 優先，
  `SYMBOL_OVERRIDES` 降為 fallback。
- 文件：`docs/development/qdii_d1_holdings.md`（設計＋驗收）、
  `docs/technical_specification/V2/04_database_schema.md` §4.5、`usage.md`
  新增 QDII-D1 章節。

## Monitor-M1 — US session, quote freshness, covered average (2026-11-29)

- `fa/market/session.py`：以 `America/New_York`（IANA DST）解析
  `PRE_MARKET`／`REGULAR_SESSION`／`POST_MARKET`／`CLOSED`／`HOLIDAY`／
  `EARLY_CLOSE`／`UNKNOWN`；假日沿用 2023–2026 `USCalendar`，早收日內建
  2023–2026 共 11 筆（含 13:00 收市時間與 NYSE 來源註記），未收錄年份回
  `UNKNOWN` 並在 `calendar_source` 記 `unsupported-year`。`refresh_interval_seconds`
  由 session 提供（盤中 60 秒、休市／未知 300 秒）。
- `fa/market/quotes.py`：報價年齡一律 `now(UTC) - market_timestamp`，
  `fetched_at` 不參與；CLOSED/HOLIDAY/UNKNOWN 一律 `last_known`，不會因年齡小
  而被當成 `fresh`；另提供參考收市（盤前／盤中＝前一交易日、盤後＝當日、
  休市＝最後完整交易日）與 snapshot 時間跨度警告。
- `fa/data/extended_hours_provider.py`：yfinance 盤前／盤後 1 分鐘 bars、日收市
  與 provider 狀態（失敗時保留上次成功時間與錯誤型別，不回傳 0 元）。
- `fa/analysis/market_monitor.py`：保留舊鍵 `estimate_return`（＝covered
  average），新增 `covered_average_return`、`known_nav_contribution`、
  `uncovered_weight`；休市只顯示 last known，不以 0% 代替。
- `fa/gui/post_market.py`：狀態列顯示 Market／Session／美東時間／snapshot／
  fetched_at／provider／品質／日曆；標題改為「已覆蓋持倉平均（非基金預估漲幅）」；
  表格新增報價時間、Age、工作階段、狀態；刷新間隔取自 session，不再寫死 60 秒；
  provider 失敗保留上一筆快照並顯示錯誤型別與上次成功更新。
- 文件：`docs/guides/usage.md` 新增 Monitor-M1 章節（舊鍵語義、last-known 與
  未知年份行為）。測試：`tests/test_market_*`、`tests/test_gui_post_market_m1.py`、
  `tests/test_data_market.py`。

## 事故善後：正式庫誤寫與寫入保護 (2026-11-29)

- 事故：QDII-D1 探測把 3 筆 017436 估算 run、10 筆持倉、425 筆 official_nav、85 筆
  market_prices、1 筆 fx revision 與 2026-11-26 匯率值寫進正式庫；t36 獨立稽核判定
  第一次清理後仍非邏輯等價（殘留 funds/holdings/assets/official_nav/fx_revisions）。
- 清理：以 P6 前備份逐表差集為真值，刪除殘留並還原 9 筆 USD fx 列（含 rate），
  不執行 VACUUM；清理前備份 `data/database/backups/incident_cleanup_20261129T124159Z/`。
  最終 20,885,504 B，SHA-256 `c5f4cb9b…32159e22`；正式庫仍為 schema 11。
- 文件：`docs/development/incident_20261129_production_db_write.md`（時間線、寫入
  內容、兩次清理、C7–C9 驗證、為何回不到 `2990086c…`）、
  `docs/development/database_safety.md`（三條規則與範例）。
- 保護：`fa/data/database/guard.py::is_production_database` /`require_writable`；
  `p6_empirical_loop`（apply/restore）、`p2_a2_backfill`（apply/restore）、
  `import_qdii_holdings`、`upgrade_database`（非 dry-run）、`ingest_market_data`、
  `backtest_report`（run）在目標是正式庫且沒有 `--allow-production` 時 exit 2。
  測試：`tests/test_production_db_guard.py`（18 tests，測試前後正式庫 SHA 不變）。

## QDII-D1 修正：head 一致性與 mapping (2026-11-29)

- QD1-F1：`Repository._snapshot_from_row` 改為從 `current_revision_id` 帶回
  `disclosure_date_type`／`holdings_scope`／`disclosure_source`／`confidence`／
  `evidence`／`fetched_at`／`available_at`／`raw_payload`；`snapshot_as_of` 以
  `(holding_date, disclosure_date, revision_no, created_at)` 排序。新增
  estimated/top10 與 observed/partial 的 head 往返測試。
- QD1-F2：head 只前進。`_ensure_head`／`_advance_head` 以
  `(disclosure_date, revision_no, created_at)` 字典序比較，重匯較舊 revision
  只追加歷史；`save_snapshot_revision` 對已存在 id 直接 no-op。新增「先新後舊」
  與「重播舊 revision」測試。
- QD1-F3：`canonical_payload` 納入 `holdings_scope`、`disclosure_evidence`、
  `source_url`、`source_record_id`；同 fetched_at 的 provenance 修正會產生新
  revision，head 與 revision 不再不一致。migration 回填沿用同一公式。
- QD1-F4：`scripts/import_qdii_holdings.py` 匯入時寫入 `asset_symbol_mappings`
  （source `import`、version `1`、status `mapped`）；讀 revision 資產時 join
  mapping 填入 `provider_symbol`／`mapping_status`。
- 文件：`docs/development/qdii_d1_holdings.md` §3 更新 hash 輸入清單與 head
  前進規則。

## Monitor-M1 修正：EARLY_CLOSE 涵蓋 13:00–16:00 (2026-11-29)

- captain 追加裁決 A1：早收日 09:30–13:00 維持 `REGULAR_SESSION`；13:00–16:00 為
  `EARLY_CLOSE`；16:00–20:00 為 `POST_MARKET`。原本「只有 13:00 整點是
  EARLY_CLOSE、之後即 POST_MARKET」不符合裁決。
- `EARLY_CLOSE` 新鮮度門檻改為 300s（與 POST_MARKET 相同），
  `refresh_interval_seconds` 維持 60s（盤後交易仍活躍，不退避）。
- `EARLY_CLOSE` 的 reference price 改為當日 13:00 regular close
  （`today_regular_close`，不再取前一交易日）。
- GUI 狀態列在 `EARLY_CLOSE` 顯示「早收後（13:00 收市）」。
- 測試：早收日與正常日的 12:59:59／13:00／15:59:59／16:00 四個邊界、
  EARLY_CLOSE 299s/301s fresh/stale、不得 last_known、reference 當日收市、
  monitor 的 EARLY_CLOSE refresh=60、GUI 文案。

## QDII-D2 — data quality: provenance, freshness, conflicts (2026-11-29)

- D2-01 mirror drift: `save_snapshot` only rebuilds `holdings` when the head
  moves; `_sync_head_holdings` recreates the mirror from the head revision so
  an older re-import can no longer leak stale assets.
- D2-02 removed the UTF-8 BOM from `fa/data/database/holdings_history.py`.
- D2-03 split `raw_payload_hash` (sha256 hex of the raw payload) from
  `raw_payload_path`; legacy rows read back as a path plus a
  `legacy-raw-payload-path` warning, never rewritten.
- D2-04 provider capability registry (stdlib only, Yahoo price/FX declared).
- D2-05 offline provider health with a fixed 13-key record and four exit codes.
- D2-06 price fetch records `provider`/`fallback_used`/`fallback_reason` and
  refuses a currency mismatch instead of filling a series across currencies.
- D2-07 session-based freshness (2 completed sessions, unknown years are never
  fresh); D2-09 conflict detectors with relative tolerances.
- D2-08 FX direction validation (CNY per unit); reciprocal series rejected.
- D2-10 revision reason vocabulary plus per-reason summaries.
- D2-11/D2-12 read-only audit and gap CLIs; D2-13 tests and this batch's docs.

## QDII-D2 修正：raw provenance 與孤兒 reason code (2026-11-29)

- `audit_qdii_holdings.py`／`audit_qdii_data_quality.py` 對每筆 revision 檢查
  `raw_payload_hash`（須 64 位小寫 hex）與 `raw_payload_path`（檔案須存在），
  固定 code：`raw_hash_invalid`、`raw_missing`、資訊性的 `raw_absent`；前兩者
  讓兩支稽核回非 0。
- `audit_qdii_data_quality.py` 的 revision 問題改用固定 code
  `orphan-revision-no-assets`／`head-revision-missing`，`--markdown` 補
  Provenance／Coverage／Provider health／Conflicts 節。
- `MIGRATION_012` 註記 pre-release amendment（裁決 D-A）：正式庫仍 schema 11、
  本機無不可重建 v12 庫，故就地擴充 DDL 不升 v13。
- 回歸測試補上 `outcome.direction`（FX 正／反向）與
  `outcome.providers`／`outcome.fallback`（價格正常／symbol fallback）。

## Monitor-M2 — 行情資料層（2026-11-30）

- `fa/data/providers.py`：`ProviderCapability` 補 `session_states`、`min_interval`、
  `history_days`、`has_timestamp`、`has_bid_ask`、`rate_limit_per_minute`，新增
  yahoo `intraday` 宣告（1m、5 交易日、PRE/REGULAR/EARLY/POST）。
- `fa/data/ticker_mapping.py`：override → 舊規則 → 後綴 → 未映射，A 股等回
  `unsupported-market`，未映射代碼保留在 payload。
- `fa/data/intraday_provider.py`：`IntradayRequest`/`IntradayFetch`/`IntradayProvider`
  介面、`RetryPolicy`、`RateLimiter`、`YahooIntradayProvider`；不支援的 session、
  限流、空 ticker 皆 `unavailable` 且不發請求。
- `fa/data/intraday_repository.py`：`data/cache/intraday_quotes.db`
  （user_version 1、冪等 UPSERT、損毀重建），與 `market_prices` 完全分離。
- `fa/analysis/market_monitor.py`：ticker 改 `resolve_tickers`、報價走
  `get_intraday_provider()`；payload 增 `mapping` 與 provider `unavailable`／
  `capability`；`NQ=F` 改 `fetch_daily_close_history` 兩日收盤比率。
- `fa/gui/post_market.py`：詳情列只留一個「对净值贡献」，加「未覆盖权重」與
  未映射代碼。
- `fa/data/provider_health.py`／`scripts/provider_health.py`：支援 `intraday`。
- `fa/data/database/repository.py`：`save_prices` 兼容 `(ticker, points)` 舊呼叫。
- 測試：新增 5 檔（extended-hours/provider interface/ticker mapping/retry/
  intraday repository）、擴充 3 檔；`specs/mon_m2_check.ps1` 28/28。

## S12 — 正式庫 schema 11 → 12 升級 (2026-11-30)

- 新入口 `scripts/upgrade_production_to_schema12.py`（S12-A）：備份（db／`-wal`／
  `-shm`＋`backup_manifest.json`）→ 兩次 `%TEMP%` 預演（除 wall-clock 欄位外逐表
  雜湊相同）→ 升級正式庫 → `wal_checkpoint(TRUNCATE)` → V1…V14 驗證 → 三個 P6
  bundle 重驗 → 寫 `upgrade_report.json`；失敗自動還原並驗證備份 SHA。
- `tests/test_upgrade_production_schema12.py` 7 tests（dry-run、verify-only、
  升級＋report、兩次預演一致、restore round-trip、guard 拒絕、預演失敗中止）。
- 新基線：`data/database/fund_analyzer.db` 20,885,504 B、SHA-256
  `ed01b5545110177e1f3d36824eaeb6697029e9333f29f404f02cabce57b84d29`、schema 12、
  33 張表；備份與報告在 `data/database/backups/schema12_20261129T193927Z/`。
  升級前基線 20,885,504 B / `c5f4cb9bc23eef4cd55d363178edb8d456577ba66c5a7c025b575cab32159e22`
  （schema 11）自此僅為歷史。
- 文件同步：`docs/development/database_safety.md`、`docs/technical_specification/V2/04_database_schema.md`
  改為 schema 12；`specs/QDII_D1_holdings_spec.md`、`specs/DELIVERY_RULES.md` 與三份
  rulings 舊基線標為歷史並補新基線。

## QDII-D4 — estimation accuracy evaluation (2026-11-30)

- 新 `fa/analysis/nav_evaluation.py`：31 欄 `EvaluationSample`（frozen）、16 鍵誤差
  統計、11 個分組維度、coverage 桶、模型版本比較、輸入快照重放（容差 1e-4）。
- 新 `fa/application/evaluation.py`：唯讀載入 runs/results/inputs/official_nav，
  `evaluate_estimates` 回 `EvaluationReport`，`write_evaluation_artifacts` 寫
  Markdown／CSV(UTF-8-BOM)／JSON。
- 新 `fa/reporting/evaluation_report.py`：固定九章（Sample accounting…Reading rules）。
- CLI：`--qdii-evaluate`／`--qdii-evaluation-output`／`--qdii-evaluation-all-runs`，
  在 `analyze_fund` 之前早退，補上 `python -m fa.cli` 的 `__main__`。
- GUI：`fa/gui/evaluation_window.py` 唯讀表格視窗，`fa/gui/app.py` 註冊 `evaluation`。
- 官方 NAV 只按精確 `nav_date` 配對，缺值列 `pending`；不使用 `nav_on_or_before`。
- 凍結：`estimation_backtest.HISTORY_COLUMNS`（21 欄）與 `compute_metrics`（9 鍵）
  未動，舊 CSV 的 `error` 仍是相對誤差。
- 測試 +54：`test_nav_evaluation`（27）、`test_evaluation_service`（9）、
  `test_evaluation_report`（8）、`test_evaluation_cli`（5）、`test_gui_evaluation`（5）。
- 文件：`docs/development/qdii_d4_evaluation.md`、`docs/guides/usage.md`。

## QDII-D5 — asset class policy (2026-11-30)

- 新 `fa/models/asset_policy.py`：11 列政策表（`AssetClassPolicy`）、5 個估值模型、
  7 個延後原因；`coverage_eligible_types()` 與 `SUPPORTED_ASSET_TYPES` 對齊。
- 新 `fa/analysis/returns/equity_etf.py`：股票 ETF 走調整收盤價比率，與 ETF 共用公式。
- `money_market`／`bond`／`fund`／`derivative`／`other`／`unknown` 走 `deferred`：
  `calculate_asset` 回 `unsupported-asset`，保留權重，`extra` 帶
  `asset_type`／`asset_policy`／`deferred_reason`，並在估算 warning 說明。
- 品質層三分解：`mapping-asset-type-deferred`（已識別未建模）、
  `mapping-asset-type-unknown`、`mapping-unresolved`；deferred/unknown 不進 blocking。
- `fa/data/asset_classifier.py`：新增十個 `MONEY_MARKET_MARKERS`，移除裸「货币／貨幣」，
  貨幣市場 ETF 仍判 ETF；不從名稱猜 bond／fund／derivative。
- 現金：未知利率來源標 `unverified` 並保留原利率；`CASH_ASSUMPTION_RATE`（0.0）不動。
- `fa/data/providers.py::price_asset_types()`：price capability 聯集（equity／equity_etf／
  etf／bond_etf），deferred 類別無 price provider。
- 測試 +51：`test_asset_policy`（17）、`test_asset_classifier`（13）、
  `test_returns_equity_etf`（10）、`test_quality_asset_types`（11）。
- 文件：`docs/development/qdii_d5_asset_classes.md`、`docs/guides/usage.md`。
