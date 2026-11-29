# P6 — 正式庫完整研究循環與跨幣種比較（B12／B16／P6.1）

- 日期：2026-11-29
- 基礎 commit：`a5d7fc3`（P5 交付）；schema `11`；資料表 `30`（含 `sqlite_sequence`）
- 執行環境：Windows、Python 3.10.9；正式庫 `data/database/fund_analyzer.db`
- 範圍：B12 正式庫完整研究循環（先備份、複本驗證、再寫正式庫）、B16 跨幣種比較、
  P6.1 GUI 覆蓋率報告重生成與安全預設

## 1. 基線（寫入前）

| 項目 | 值 |
|---|---|
| 正式庫 SHA-256 | `d94c8009f850bb871a74b770b72835e62e9f2ace773bca66cec783aea45475f2` |
| 檔案大小 | `15,155,200` bytes |
| `strategy_definitions` / `strategy_versions` | `0` / `0` |
| `research_experiments` / `research_experiment_runs` | `0` / `0` |
| `validation_studies` / `validation_folds` / `validation_trials` | `0` / `0` / `0` |
| `strategy_backtest_runs` | `20`（全部 CNY，`strategy_version_id` 皆 NULL） |
| `market_prices` / `fx_rates` | `6612` / `2337` |
| `data_update_runs` | `1`（P2 A2） |

## 2. B12 循環設計與實際結果

### 2.1 策略（皆 CNY 基準、初始資金 1,000,000、benchmark `.NDX`、預設成本模型）

| 代號 | 名稱 | 設定 | 區間 |
|---|---|---|---|
| `P6-S1` | P6 S1 — fixed weights | LLY 0.6 / JNJ 0.4，月頻 rebalance（anchor 1） | 2024-01-02–2026-11-24 |
| `P6-S1-v2` | P6 S1-v2 — equal weight | 同上標的，等權重，`drift_threshold=0.02` | 2024-01-02–2026-11-24 |
| `P6-S2` | P6 S2 — Swiss equal weight | NOVN 0.5 / ROP SW 0.5（EBS／CHF），等權重，月頻 | 2025-01-02–2026-11-18 |

- 策略 id：`27bfe91a52124dd993b385d80ecfaa9e`、`c998e738145347c284060daf6ede5bc4`、
  `0e694e1838b94852937d5232a1e6cacd`（各 1 個 version）。
- 基準 run 3 筆以 `run_strategy(..., force=True, strategy_version_id=…)` 產生，皆有
  `strategy_version_id`；其餘 46 筆（實驗＋驗證）由引擎派生，`strategy_version_id`
  為 NULL（見 §2.7 偏差 2）。

### 2.2 研究實驗

- 名稱：`P6 empirical loop — drift and rebalance`；id `8fe7dd2bdb854ec8a164b4bb8513b102`。
- base `P6-S1-v2`；評估區間 2024-01-02–2026-11-24；benchmark `.NDX`；selection `sharpe`；
  `max_runs=20`；policy `continue_on_error`。
- 參數空間：`rebalance_frequency ["monthly","weekly"]` × `drift_threshold [0.0, 0.02]`
  → 4 個變體，狀態全部 `completed`，`force=True` 讓 4 筆都是新 run。
- 實驗列本身 status 為 `completed_with_warnings`：4 個變體 run 都帶 `cash-limited`
  anomaly（現金受初始資金限制），引擎因此把實驗記為 completed_with_warnings；變體
  本身仍是 `completed`，這不是失敗。
- 變體 2 的 `run_id` 帶 `-1` 後綴：該變體與基準 `P6-S1-v2` 同 spec，引擎以 `-1`
  去重命名；它是獨立的 run 列，不是重複。

### 2.3 驗證研究

| 名稱 | id | 模式 | fold 數 | trial／fold |
|---|---|---|---|---|
| P6 rolling walk-forward | `5d26567812274edab930631dd7981644` | rolling | 7 | 2 |
| P6 anchored walk-forward | `4baa3d62590a4dd086447c7803473be7` | anchored | 7 | 2 |

- 幾何：train 252 / test 63 / step 63；`min_train_sessions=126`、`min_test_sessions=21`；
  selection `sharpe`；參數空間 `drift_threshold [0.0, 0.02]`。
- 每 fold 2 個 trial 加 1 筆 OOS run → 每個 study `7×(2+1)=21` 筆；兩個 study 共 42 筆。
  `force=True` 讓 anchored 不重用 rolling 的 run。

### 2.4 備份

- 目錄：`data/database/backups/p6_20261129T072155Z/`；manifest
  `backup_manifest.json`（`kind: p6-empirical`、schema 11、tables 30、8 個 row counts、
  plan 內 `strategy_backtest_runs: 69`、`validation_studies_folds: [7, 7]`）。

| 檔案 | bytes | SHA-256 |
|---|---|---|
| `fund_analyzer.db` | 15,155,200 | `d94c8009f850bb871a74b770b72835e62e9f2ace773bca66cec783aea45475f2` |
| `fund_analyzer.db-wal` | 0 | `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855` |
| `fund_analyzer.db-shm` | 32,768 | `fd4c9fda9cd3f9ae7c962b0ddf37232294d55580e1aa165aa06129b8549389eb` |

`source.sha256` 與寫入前正式庫相同。

### 2.5 複本演練（rehearse）與複本驗收（verify-copy）

- 工作目錄 `%TEMP%\p6_loop\`，複本 `loop.db`；全程不碰正式庫。
- 依序 18 個 stage（3×`create_strategy`、3×`run_strategy`、3 個實驗 stage、
  6 個驗證 stage、3×`export_research_bundle`），每步輸出一行 `STAGE … rows=…`，
  最後 `REHEARSE: OK`：

```text
counts={"data_update_runs": 1, "fx_rates": 2337, "market_prices": 6612,
        "research_experiment_runs": 4, "research_experiments": 1,
        "strategy_backtest_runs": 69, "strategy_definitions": 3,
        "strategy_versions": 3, "validation_folds": 14,
        "validation_studies": 2, "validation_trials": 28}
```

- `verify-copy`：`integrity_check=ok`、`foreign_key_check` 0 列、counts 等於預期、
  schema 11、tables 30；實驗變體全 `completed`（4）、研究全 `completed`（2）、
  fold 各 7、每 fold 2 trials 且 `selected_trial_no` 屬於該 fold、69 筆 run
  `run_id` 無重複、`data_fingerprint` 非空；3 份 bundle 以
  `verify_research_bundle(dir, database_path=copy)` 全部 ok → `VERIFY-COPY: OK bundles=3`。

### 2.6 正式寫入（apply）與寫入後驗證

```text
before={"strategy_definitions": 0, "strategy_versions": 0, "research_experiments": 0,
        "research_experiment_runs": 0, "validation_studies": 0, "validation_folds": 0,
        "validation_trials": 0, "strategy_backtest_runs": 20, "data_update_runs": 1,
        "market_prices": 6612, "fx_rates": 2337}
       sha256=d94c8009f850bb871a74b770b72835e62e9f2ace773bca66cec783aea45475f2
after={"strategy_definitions": 3, "strategy_versions": 3, "research_experiments": 1,
       "research_experiment_runs": 4, "validation_studies": 2, "validation_folds": 14,
       "validation_trials": 28, "strategy_backtest_runs": 69, "data_update_runs": 1,
       "market_prices": 6612, "fx_rates": 2337}
      sha256=2990086ce6f7ce425228c3cbc40722ea107226c5d512bbf594b47f4beb74fc17
APPLY: OK
```

- 寫入前以 `--i-have-authorisation` 授權；無授權時輸出
  `APPLY: refused — 需要 --i-have-authorisation`、exit 2；備份 SHA 不符時輸出
  `APPLY: refused — backup does not match the current database`。
- `verify`：`VERIFY: OK`，counts 與上列 `after` 相同，schema 11、tables 30。
- 獨立查表（C8）：

```text
{'strategy_definitions': 3, 'strategy_versions': 3, 'research_experiments': 1,
 'research_experiment_runs': 4, 'validation_studies': 2, 'validation_folds': 14,
 'validation_trials': 28, 'strategy_backtest_runs': 69, 'market_prices': 6612,
 'fx_rates': 2337, 'data_update_runs': 1}
```

### 2.7 三份研究包

| 目錄（`output/research/bundles/`） | 驗證結果 |
|---|---|
| `experiment_8fe7dd2bdb854ec8a164b4bb8513b102` | `驗證：OK（3 個檔案，雜湊全部相符）`、`資料快照：ok`（market_prices 6516 列、fx_rates 2253 列） |
| `validation_5d26567812274edab930631dd7981644` | 同上 |
| `validation_4baa3d62590a4dd086447c7803473be7` | 同上 |

研究包不進版控（`output/` 已在 `.gitignore`）。

### 2.8 偏差與已知限制

1. **S1／S1-v2／S2 以三個獨立 `create_strategy` 建立**（規格 §2.5 寫的是 S1→`update_strategy` S1-v2）：
   規格 §2.3 與 C8 要求 `strategy_definitions=3`、`strategy_versions=3`，而
   `update_strategy` 只會追加 version、definitions 只有 2，無法同時滿足；故此處以三筆獨立
   definition 達成，`strategy_version_id` 仍正確指向各自的 baseline。
2. **`strategy_version_id` 非空只適用於 3 筆基準 run**：實驗與驗證 run 由引擎派生，
   引擎不寫入 `strategy_version_id`（P6 前 20 筆亦為 NULL）。C8 只看總數，故不繞過引擎、
   不改 schema；`verify-copy` 檢查 `data_fingerprint` 非空（69 筆皆非空）與
   未帶版本數 `66 = 20 + 4 + 42`。
3. 規格 §2.6 C3 寫「`STAGE … ×11`」；實際輸出 18 行（三個策略、三筆基準 run、實驗三步、
   驗證六步、三個 bundle），每行都對應一個成功的 application 呼叫，資訊更完整。
4. 規格 §2.6 C10 預期 `Ran 8 tests`；實作 8 個測試加上一個 `verify` 拒絕測試共 9 個。
5. 引擎仍只產生 CNY 基準 run；跨幣別換算只作用於比較與報告（GUI 入口留 P6.1）。

## 3. B16 跨幣種比較

### 3.1 模組

- `fa/reporting/currency_conversion.py`：`RatePoint`／`RateTable`／`ConversionGap`／
  `ConversionBasis`／`ConvertedSeries`、`rate_on`、`cross_rate`、`convert_totals`、
  `require_basis`；常數 `MAX_STALENESS_SESSIONS=5`、`MAX_MISSING_SESSIONS=10`、
  `MAX_MISSING_RATIO=0.02`。
- `fa/application/currency_comparison.py`：`compare_runs_in_base`、
  `render_currency_comparison`、`CurrencyComparison`（同幣別 `note` 固定為
  `兩筆 run 都以 CNY 計價，無需換算。`）。
- `scripts/compare_runs_in_base.py`：CLI（`--left`／`--right`／`--database`／
  `--base-currency`／`--md`／`--json`／`--quiet`）。

### 3.2 驗收輸出

| 檢查 | 實際輸出 |
|---|---|
| C1 模組與符號 | `ok` |
| C2 USD→CNY | `665.0 CNY` |
| C3 回退 6 個 FX 交易日 | `None` |
| C4 缺值訊息 | 含「資料管理 → 更新」、「缺失補齊」、`CHF（2026-11-25–2026-11-25）` |
| C5 同幣別 CLI | `compare_runs_in_base: OK`／`base_currency=CNY`／`note=兩筆 run 都以 CNY 計價，無需換算。`、exit 0 |
| C6 同幣別回歸 | `tests.test_run_comparison tests.test_application_reporting` → `Ran 44 tests OK`（輸出不含「換算基準」） |
| C7 新增測試 | `Ran 20 tests ... OK`（conversion 14 + comparison 6） |
| C8 CLI 參數錯誤 | `--right` 缺失 → exit 2；未知 run → exit 1 |
| C9 文件 | `usage.md` 有「跨幣種比較」；`backlog.md` 有 B16 |

## 4. P6.1（GUI 覆蓋率報告與安全預設）

1. `docs/development/gui_coverage.md` 以預設門檻重跑並覆寫：24 個 GUI 測試模組、
   `380` tests、`0` failures/errors、`4223/5148 = 82.0%`，尾行 `GUI: ALL CHECKS PASSED`。
2. `scripts/gui_coverage.py` 預設**不寫檔**：新增 `--report PATH`（明確指定才寫）與
   `--no-write`；兩者同時給 → argparse 錯誤。批次檢查只印 stdout，不再有機會把
   negative 證據覆蓋進版控檔案。`tests/test_gui_coverage.py` 新增 3 個 `WriteTests`。

## 5. 驗證命令（本批實跑）

```powershell
python scripts/p6_empirical_loop.py --help
python scripts/p6_empirical_loop.py backup  --db data/database/fund_analyzer.db
python scripts/p6_empirical_loop.py rehearse --db data/database/fund_analyzer.db --workdir $env:TEMP\p6_loop
python scripts/p6_empirical_loop.py verify-copy --copy $env:TEMP\p6_loop\loop.db
python scripts/p6_empirical_loop.py apply --db data/database/fund_analyzer.db --backup data/database/backups/p6_20261129T072155Z/fund_analyzer.db --i-have-authorisation
python scripts/p6_empirical_loop.py verify --db data/database/fund_analyzer.db
python -m unittest tests.test_p6_empirical_loop tests.test_currency_conversion tests.test_currency_comparison -q
python -m unittest tests.test_run_comparison tests.test_application_reporting -q
python scripts/gui_coverage.py --report docs/development/gui_coverage.md
python -m compileall -q fa scripts tests
```

## 6. 備份與回滾

- 備份：`data/database/backups/p6_20261129T072155Z/`（db／`-wal`／`-shm`，
  `backup_manifest.json` 記錄 bytes 與 SHA-256）。
- 回滾：`python scripts/p6_empirical_loop.py restore --db data/database/fund_analyzer.db
  --backup data/database/backups/p6_20261129T072155Z/fund_analyzer.db`
  → 還原後 SHA-256 應回到 `d94c8009…`（manifest 的 `source.sha256`）。
- 研究包留在 `output/research/bundles/`，不進版控。

## 7. 2026-11-29 事故註記

P6 apply 之後，正式資料庫曾被 QDII-D1 探測誤寫（估算結果、報價、匯率；完整記錄見
[`incident_20261129_production_db_write.md`](../incident_20261129_production_db_write.md)）。
已於 commit `03b242d` 完成清理與寫入保護，正式庫新基線為
**20,885,504 bytes / SHA-256 `c5f4cb9bc23eef4cd55d363178edb8d456577ba66c5a7c025b575cab32159e22`**
（原 P6 前的 `d94c8009…` 與清理前的 `2d12a70c…` 都已是歷史值，勿再用於驗收比對）。

**P6 的資料增量本身未被改動**：清理後逐表比對 P6 前的備份
（`data/database/backups/p6_20261129T072155Z/`），14 張增量表的差值恰為 §2 的期望值
（`strategy_backtest_runs` +49、definitions/versions +3/+3、experiments +1、
experiment_runs +4、validation studies/folds/trials +2/+14/+28，其餘 P6 子表同步成長），
其餘表逐列內容相同（row-level diff 0）。換句話說，事故影響的是非 P6 的殘留列
（已全部刪除並還原匯率時間戳），不是 P6 的循環結果。

**P6 bundle 的驗證方式已改為「複製 → 升級 → 對複本驗」**：正式庫目前停在 schema 11、
程式 `SCHEMA_VERSION` 為 12，直接對正式庫跑
`python scripts/verify_research_bundle.py <bundle> --database data/database/fund_analyzer.db`
會因 schema 落後而 `DatabaseUpgradeRequired`。正確流程（t40 實測 3/3 `驗證：OK`、
`資料快照：ok`）見 [`database_safety.md`](../database_safety.md) 的
「正式庫版本狀態與驗證方式」一節：先複製正式庫，對複本跑
`python scripts/upgrade_database.py --database <複本> --yes`，再以 `<複本>` 驗 bundle。
P6 規格 §2.6 C9 與舊驗收紀錄中以正式庫直接驗 bundle 的寫法自此作廢。
