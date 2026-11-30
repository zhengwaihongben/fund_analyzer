# QDII／Monitor §20 端到端驗收追蹤矩陣

- 來源：`fund_analyzer_closeout_independent_review_20261130.md` §2（Q1–Q14、M1–M20，共 34 條）。
- 交付基線：commit `633e928ba4f3e2a2e1646cb8b5bfb9b36fc90ab3`／tag `qdii-monitor-20261130`。
- 本文件性質：把 §20 的原始場景映射到**既有**測試與文件證據，不改寫測試、不複製測試，也不把
  單元測試當成端到端已驗收。34 條逐條留痕，缺的直接寫 `gap`。
- 狀態定義：
  - `covered` — 有明確對應測試／文件證據，且證據直接對應 §20 描述的條件。
  - `partial` — 相關元件有測試，但缺端到端整合案例、只覆蓋部分端點，或本輪無法執行。
  - `gap` — 找不到能直接證明該情境的證據（含外部能力不存在）。
- 本次執行環境：**Python 3.10.9**（本機無 pytest，改用 `unittest`）。收尾 commit `e15fae2` 以
  `python scripts/run_tests_parallel.py --jobs 8 --serial-modules <27 個 GUI 模組>` 跑完
  **165 模組／2740 tests／0 failures／0 errors／1 skipped**（495.5 s，exit 0），下表所有列皆已實際執行。
  `狀態` 仍只描述證據強度，不等於「該場景已在真實市場上驗收」。

## 1. QDII NAV Estimator（Q1–Q14）

| ID | §20 場景（摘要） | 證據 | 層級 | 狀態 | 本次執行環境與結果 | gap 原因／補測位置 |
|---|---|---|---|---|---|---|
| Q1 | 完整持倉、完整價格及 FX，披露日期真實可驗證 | `tests/test_qdii_pit_strict.py::test_observed_with_evidence_is_verified_safe`；`tests/test_qdii_holdings_history.py`（provenance round-trip，模組級）；`tests/test_qdii_coverage_layers.py` | integration | partial | 3.10.9／全套已跑（e15fae2） | 沒有單一「持倉＋價格＋FX 全鏈路」案例；補測位置：Python 3.10 驗收環境重跑 estimator 整合測試 |
| Q2 | 只有 Top 10，未披露權重清楚保留 | `tests/test_qdii_scope.py::test_ten_holdings_are_top10`；`tests/test_qdii_coverage_layers.py::test_layers_share_the_disclosed_weight_denominator` | unit | covered | 3.10.9／全套已跑（e15fae2） | — |
| Q3 | estimated disclosure 不得標成 verified-safe | `tests/test_qdii_pit_strict.py::test_estimated_date_is_never_verified_safe` | unit | covered | 3.10.9／全套已跑（e15fae2） | — |
| Q4 | 歷史 target date 只使用當時已公開季度 | `tests/test_qdii_holdings_history.py::test_snapshot_revision_as_of_respects_disclosure_dates`；`tests/test_qdii_pit_strict.py::test_strict_selection_falls_back_to_an_earlier_observed_quarter` | unit | covered | 3.10.9／全套已跑（e15fae2） | — |
| Q5 | base price stale | `tests/test_qdii.py::test_stale_base_price_is_flagged`；`tests/test_price_fx_freshness.py::test_stale_beyond_the_threshold_uses_the_price_reason` | unit | partial | 3.10.9／全套已跑（e15fae2） | 有具名單元測試；尚無 estimator 層「base 端 stale → coverage 下降」的整合案例 |
| Q6 | target price stale | `tests/test_qdii_estimator_stale_endpoints.py`::StaleTargetEndpointTests::test_stale_target_price_is_excluded_not_zero_return（本輪補測，`e15fae2`，經 `estimate_qdii_nav`；同類 `::test_fresh_target_price_restores_price_coverage`）| integration | covered | 3.10.9／全套已跑（e15fae2） | — |
| Q7 | base FX stale | `tests/test_price_fx_freshness.py::test_fx_uses_the_fx_reason_and_currency_key`；`tests/test_qdii.py`（FX stale，模組級） | unit | partial | 3.10.9／全套已跑（e15fae2） | 有具名單元測試；尚無 estimator 層 base 端 FX stale 整合案例 |
| Q8 | target FX stale | `tests/test_qdii_estimator_stale_endpoints.py`::StaleTargetEndpointTests::test_stale_target_fx_is_excluded_not_zero_return（本輪補測，`e15fae2`，經 `estimate_qdii_nav`；同類 `::test_fresh_target_fx_restores_fx_coverage`）| integration | covered | 3.10.9／全套已跑（e15fae2） | — |
| Q9 | provider 主來源失敗、備援成功 | `fa/data/providers.py`（registry）；`docs/development/qdii_d2_data_quality.md` §2（只宣告 Yahoo）；`tests/test_provider_retry.py::test_transient_failures_are_retried_to_the_limit`（同一 provider 的 transient retry） | unit | gap | 3.10.9／全套已跑（e15fae2） | **無第二 provider failover**：D2 registry 只宣告 Yahoo；retry ≠ failover，不得記成 fallback。維持「未實作／外部能力限制」，待有第二 provider 再驗收 |
| Q10 | provider 之間價格衝突 | `tests/test_price_conflicts.py`（overlap、signed delta、relative tolerance）；`scripts/audit_price_conflicts.py` | unit | covered | 3.10.9／全套已跑（e15fae2） | — |
| Q11 | ticker mapping 失敗但持倉權重保留 | `tests/test_asset_mapping.py`（模組級）；`tests/test_monitor_contribution.py::test_an_unsupported_holding_keeps_its_weight`；`docs/development/qdii_d5_asset_classes.md` §3、§6 | unit | partial | 3.10.9／全套已跑（e15fae2） | 監控端（unsupported holding 保留權重）已覆蓋；**QDII estimator 專屬 mapping 失敗 → 權重保留的整合案例未見**，屬 partial |
| Q12 | unknown asset type 不被錯誤分類 | `tests/test_asset_classifier.py`；`tests/test_asset_policy.py`；`tests/test_asset_mapping.py::test_unknown_asset_warns_that_it_was_not_valued` | unit | covered | 3.10.9／全套已跑（e15fae2） | — |
| Q13 | 後續 official NAV 公布後完成配對 | `docs/development/qdii_d4_evaluation.md` §3（official NAV 精確日期配對）；`tests/test_nav_evaluation.py::test_21_samples_pair_on_exact_official_date_and_carry_facts` | integration | covered | 3.10.9／全套已跑（e15fae2） | 本輪未跑全部 evaluation 模組；原環境需核對 evaluation runner 結果 |
| Q14 | 歷史估算使用原始 snapshot 重播 | `docs/development/qdii_d4_evaluation.md` §5（replay）；`tests/test_nav_evaluation.py::test_24_replay_reproduces_the_saved_nav`、`::test_25_replay_reports_unavailable_reasons` | integration | partial | 3.10.9／全套已跑（e15fae2） | **43 筆中 33 筆可重播、10 筆 `not-replayable`**（缺原始輸入）；列為不可重放歷史樣本，不補造輸入，保留 33/43 比例與原因 |

## 2. Extended-hours Monitor（M1–M20）

| ID | §20 場景（摘要） | 證據 | 層級 | 狀態 | 本次執行環境與結果 | gap 原因／補測位置 |
|---|---|---|---|---|---|---|
| M1 | 美東 03:59，尚未進入盤前 | `tests/test_market_session.py::test_one_minute_before_the_pre_market_is_closed_not_pre_market`（本輪補測，`e15fae2`） | unit | covered | 3.10.9／全套已跑（e15fae2） | — |
| M2 | 美東 04:00，盤前開始 | `tests/test_market_session.py::test_pre_market_before_the_open`（冬令時 UTC 09:00，即 04:00 ET） | unit | covered | 3.10.9／全套已跑（e15fae2） | — |
| M3 | 美東 09:29，盤前最後階段 | `tests/test_market_session.py::test_pre_market_one_minute_before_the_open` | unit | covered | 3.10.9／全套已跑（e15fae2） | — |
| M4 | 美東 09:30，正常交易開始 | `tests/test_market_session.py::test_regular_session_starts_exactly_at_the_open` | unit | covered | 3.10.9／全套已跑（e15fae2） | — |
| M5 | 美東 16:00，正常交易結束 | `tests/test_market_session.py::test_post_market_after_the_regular_close`（UTC 21:00 = 16:00 ET → `POST_MARKET`） | unit | covered | 3.10.9／全套已跑（e15fae2） | — |
| M6 | 美東 16:01，盤後時段 | `tests/test_market_session.py::test_one_minute_after_the_regular_close_is_post_market`（本輪補測，`e15fae2`） | unit | covered | 3.10.9／全套已跑（e15fae2） | — |
| M7 | 美東 20:00 後，盤後結束 | `tests/test_market_session.py::test_closed_after_the_post_market_window`；`tests/test_market_session.py::test_the_post_market_ends_at_twenty_eastern`（本輪補測，`e15fae2`） | unit | covered | 3.10.9／全套已跑（e15fae2） | 已覆蓋；20:00 前後精確邊界由本輪補測一併提供 |
| M8 | 週末及美股假期 | `tests/test_market_session.py::test_a_holiday_is_reported_as_holiday_not_closed`；`tests/test_calendars.py` | unit | covered | 3.10.9／全套已跑（e15fae2） | — |
| M9 | 提前收市日 | `tests/test_market_session.py::test_an_early_close_day_is_early_close_at_thirteen_hundred` 等 early-close quartet；`tests/test_market_quotes.py::test_an_early_close_uses_that_days_one_pm_regular_close` | unit | covered | 3.10.9／全套已跑（e15fae2） | — |
| M10 | DST 切換前後 | `tests/test_market_session.py::DstWallClockTests`（本輪補測，`e15fae2`）：春季 `test_the_spring_forward_pair_maps_to_the_expected_utc_instants`、`test_est_side_is_pre_market_until_the_open`、`test_edt_side_is_pre_market_until_the_open`、`test_the_same_utc_minute_is_an_hour_apart_on_the_wall_clock`；秋季回撥 `test_the_fall_back_pair_maps_to_the_expected_utc_instants`、`test_the_edt_side_before_the_fall_back_is_pre_market_until_the_open`、`test_the_est_side_after_the_fall_back_is_pre_market_until_the_open`、`test_the_same_utc_minute_moves_an_hour_after_the_fall_back` | unit | covered | 3.10.9／全套已跑（e15fae2） | 兩個方向都補：春季 2026-03-06 EST／2026-03-09 EDT，秋季 2026-10-30 EDT／2026-11-02 EST |
| M11 | 某持倉報價過舊 | `tests/test_market_quotes.py::test_a_regular_quote_past_the_threshold_is_stale`、`::test_a_regular_quote_at_the_threshold_is_fresh` | unit | covered | 3.10.9／全套已跑（e15fae2） | — |
| M12 | 某持倉無報價 | `tests/test_market_quotes.py::test_a_quote_without_a_price_is_missing`、`::test_a_quote_without_a_timestamp_is_invalid`；`tests/test_market_monitor.py::test_a_partial_quote_set_lowers_coverage_and_says_so` | unit | covered | 3.10.9／全套已跑（e15fae2） | — |
| M13 | provider 回傳上一交易日分鐘資料 | `tests/test_market_quotes.py`（timestamp age／future／last-known 分類：`test_a_future_timestamp_is_invalid`、`test_a_closed_session_is_last_known_even_when_young`） | unit | partial | 3.10.9／全套已跑（e15fae2） | 未見「上一交易日分鐘 bars」端到端案例；補測：該 bar 必須被判 stale／last-known，不得當 fresh |
| M14 | provider 暫時故障，但上一筆有效 snapshot 存在 | `tests/test_gui_post_market_m4.py::test_provider_error_reports_data_time_and_keeps_numbers`、`::test_error_keeps_previous_rows`；`tests/test_monitor_snapshot.py`（snapshot contract）；`tests/test_market_monitor.py::test_a_provider_failure_is_reported_without_fake_numbers` | GUI | covered | 3.10.9／全套已跑（含 Tk GUI，e15fae2） | — |
| M15 | coverage 低於預期 | `tests/test_market_monitor.py::test_a_partial_quote_set_lowers_coverage_and_says_so`；`tests/test_gui_post_market_m4.py::test_low_coverage_banner_is_red` | GUI | covered | 3.10.9／全套已跑（含 Tk GUI，e15fae2） | — |
| M16 | 非美股或 unsupported asset | `tests/test_multi_market.py::test_every_market_has_its_own_independent_definition`、`::test_blocked_market_is_unknown_and_has_no_reference_price`、`::test_provider_capability_gating`；`tests/test_monitor_contribution.py::test_an_unsupported_holding_keeps_its_weight` | integration | partial | 3.10.9／全套已跑（e15fae2） | US／HK／JP 有 profile 與測試；**歐洲五市場（LSE／SIX／XETRA／EPA／AMS）在 M6 為 `blocked`**（無經核實假期表，session 一律 `UNKNOWN`），屬外部能力限制，不得以 live 驗收；見 `docs/development/monitor_m6_multi_market.md` §1、§8 |
| M17 | FX 缺失 | `tests/test_monitor_contribution.py::test_a_missing_rate_is_none_and_never_zero`、`::test_a_missing_rate_leaves_nothing_covered`；`tests/test_fx_quote.py` | unit | covered | 3.10.9／全套已跑（e15fae2） | — |
| M18 | 不同持倉 quote timestamp 差距過大 | `tests/test_market_quotes.py::test_the_snapshot_range_and_spread_warning`；`tests/test_multi_market.py::test_reference_instants_are_utc_closes_and_differ`（`fx_reference_skew_seconds`）、`::test_payload_resolves_each_market_independently` | unit | covered | 3.10.9／全套已跑（e15fae2） | 已覆蓋 timestamp skew；**跨市場 FX 交易日曆完整對齊仍是獨立限制**，不得把 43200 秒 skew threshold 描述成 calendar alignment |
| M19 | 關閉 GUI 時背景任務仍在執行 | `tests/test_gui_post_market_m4.py::test_close_releases_all_after_callbacks`；`::test_close_while_a_fetch_is_in_flight_stops_new_fetches`（本輪補測，`e15fae2`）；`docs/development/monitor_m4_gui.md` §7（關窗生命週期） | manual | partial | 3.10.9／全套已跑（含 Tk GUI，e15fae2） | 自動化覆蓋 callback 釋放與「關窗後不再啟動 fetch」；**實際關窗的外觀與人工操作仍需在 Windows／Tk 環境驗收** |
| M20 | 手動刷新與自動刷新同時觸發 | `tests/test_gui_post_market_m4.py::PostMarketRefreshOverlapTests`（本輪補測，`e15fae2`）：`test_manual_and_auto_refresh_overlap_starts_a_single_fetch`、`test_a_failed_fetch_also_releases_the_in_flight_guard`、`test_close_while_a_fetch_is_in_flight_stops_new_fetches` | GUI | covered | 3.10.9／全套已跑（含 Tk GUI，e15fae2） | 原測試只分別測 manual refresh／auto toggle／interval／backoff；本輪補競態三例，產品碼未改（in-flight 保護本來就在 `fa/gui/post_market.py:350-372`） |

## 3. 本輪補測（已提交 `e15fae2`）

以下 4 條原為 `partial`／`gap`，本輪補測試後改判；測試與本矩陣同批 commit `e15fae2`，
在全套 165 模組／2740 tests 中執行並通過。

- **M1**（03:59）— `tests/test_market_session.py::SessionBoundaryTests::test_one_minute_before_the_pre_market_is_closed_not_pre_market`；狀態：`covered`。
- **M6**（16:01）— `tests/test_market_session.py::SessionBoundaryTests::test_one_minute_after_the_regular_close_is_post_market`；狀態：`covered`。
- **M10**（DST）— `tests/test_market_session.py::DstWallClockTests`，春季與秋季各 4 例；狀態：`covered`。
- **M20**（manual／auto 併發）— `tests/test_gui_post_market_m4.py::PostMarketRefreshOverlapTests` 3 例（同批亦補 M19 的 `test_close_while_a_fetch_is_in_flight_stops_new_fetches`）；狀態：`covered`。

產品碼未改：`fa/gui/post_market.py:350-372` 的 in-flight 保護原本就存在，缺的是測試。

## 4. 已知 gap 與限制（照實登錄）

- **Q9**：沒有第二 provider failover；`tests/test_provider_retry.py` 是同一 provider 的 transient
  retry，≠ provider fallback。維持「未實作／外部能力限制」。
- **Q11**：QDII 端 mapping 失敗「保留權重」只有監控端測試（`test_an_unsupported_holding_keeps_its_weight`），
  estimator 專屬整合案例未見，屬 `partial`。
- **Q14**：43 筆歷史估算中 **10 筆 `not-replayable`**（缺原始輸入），保留 33/43 可重放比例，
  不以今日資料補造歷史輸入。
- **M10**：春季跳時與秋季回撥兩個方向都已補；仍屬單元層，沒有真實市場日誌比對。
- **M13**：上一交易日分鐘 bars 的 stale／last-known 分類只有元件級測試，缺端到端案例。
- **M19**：GUI 關閉視窗需人工驗收（Windows／Tk），自動化只覆蓋 callback 釋放。
- **M20**：已補競態三例並通過；GUI 手動操作仍需人工驗收（同 M19）。
- **歐洲五市場**：LSE／SIX／XETRA／EPA／AMS 在 M6 為 `blocked`（`UNKNOWN`，`calendar_verified=False`），
  不得顯示為 live；見 `docs/development/monitor_m6_multi_market.md` §1、§8。
- **FX 跨市場日曆對齊**：只做到逐市場 reference instant 與 skew warning，未完成跨市場交易日曆完整對齊。

## 5. 環境註記

- 本輪環境：Python 3.10.9；無 pytest，改用 `unittest` 跑全套（數字見檔頭「本次執行環境」）。
- 第三方審查在 Python 3.13（未安裝 `akshare`）跑出 6 errors（第二輪 3 errors），全部是
  `ModuleNotFoundError: No module named 'akshare'`，發生在測試模組 import 階段，**不算產品失敗**，
  也不能推翻交付環境的 165 modules／2740 tests／0 failures／0 errors／1 skipped（`e15fae2`）。
- 本文件本身不改程式碼；本輪新增的測試集中在 `tests/test_market_session.py`、
  `tests/test_gui_post_market_m4.py`、`tests/test_qdii_estimator_stale_endpoints.py`，與本文件同批落地。

本輪收尾 commit：`e15fae2`（測試與本矩陣同批落地；狀態欄的補記在其次一個 docs-only commit）
