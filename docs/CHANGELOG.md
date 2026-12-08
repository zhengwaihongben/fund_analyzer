# 變更紀錄

本專案以日期分節記錄**使用者可見**的功能變化：新增的介面欄位、新的 CLI 參數、
行為改變，以及使用時需要留意的限制。內部重構、測試與批次紀錄不列入本檔（那些
放在 `docs/development/`）。

格式參考 Keep a Changelog，但小節標題用繁體中文：每一項都先寫「行為」（實際
做什麼），再寫「注意」（容易踩到的情況或已知限制）。日期為 `YYYY-MM-DD`，新
的日期接在最上面。

## 2026-12-08

### 可選擇 AI 供應商（DeepSeek / GLM / Kimi / Qwen / OpenAI / Gemini）

**行為**

- 新增：可選擇 AI 供應商（DeepSeek / GLM / Kimi / Qwen / OpenAI / Gemini），設定頁
  可切換並測試連線；新聞檢索與事件歸因使用所選供應商，無搜尋能力或缺金鑰時自動
  回退 DeepSeek。
- 設定檔新增 `llm` 段：`{"llm": {"provider": "<id>", "providers": {"<id>":
  {"api_key", "base_url", "model"}}}}`；舊的 `{"deepseek": {"api_key": ...}}`
  仍可讀，升級後不必手改。
- 金鑰環境變數改為 `FA_<ID>_API_KEY`（例如 `FA_GLM_API_KEY`、
  `FA_OPENAI_API_KEY`）；DeepSeek 另接受 `FA_DEEPSEEK_API_KEY` /
  `DEEPSEEK_API_KEY`。環境變數優先於設定檔。
- 新聞快取 `news_searches.cache_key` 加入供應商 id，換供應商會重新搜尋。

**注意**

- `qwen` 在相容模式下沒有可用的搜尋端點：搜尋回退 DeepSeek，摘要仍用 `qwen`。
- OpenAI 需組織完成驗證；未開通時回應 403，視為能力不可用並回退 DeepSeek。
- 命令列 `python scripts/set_api_key.py` 仍只設定 DeepSeek；其他供應商請用設定頁。

## 2026-12-05

### 美股行事曆擴充到 2027

**行為**

- `get_calendar("US").supported_years` 現在是 2023–2027；2027 的假日與早收日
  （`2027-07-02`、`2027-11-26`）已收錄，推導依據寫在
  `docs/development/23_5_session.md`。
- 2027 的隔夜交易時段（`OVERNIGHT`/`PAUSE`）與交易日口徑（`trade_date`）現在
  會正常生效；在此之前 2027 的任何即時都回 `UNKNOWN`。

**注意**

- 2027-03-14 起美股轉為 EDT：21:00 ET 對應 `2027-03-15T01:00:00Z`。20:00–21:00
  ET 的交易所維護空窗不受時區切換影響（以美東壁鐘為準）。
- 2027 沒有聖誕夜早收：12-24 本身就是聖誕補假日（週五），當天休市。
- 2028 及以後仍未收錄，`resolve_session()` 回 `UNKNOWN`；排程或回測要跨到 2028
  必須先補假日表。

### 美股 23/5 隔夜交易時段（Nasdaq）

**行為**

- 盤後監控的時段判定新增兩種狀態：`OVERNIGHT`（21:00–04:00，含 21:00–24:00
  與跨午夜尾巴）與 `PAUSE`（20:00–21:00 交易所維護空窗）。隔夜時段不再被當成
  `CLOSED`，20:00–21:00 也不再宣稱「休市」。`PAUSE` 只存在**週一至週四**
  20:00–20:59：週五 20:00 之後（本週最後一場已收，下次開盤是週日 21:00）與
  長假前一晚（隔天不是交易日，當晚 21:00 不會開）一律是 `CLOSED`。
- 隔夜時段的參考價改用「剛收完的那一場 16:00 收盤競價」：21:00–24:00 的成交
  屬於下一個交易日，參考價用當日 16:00 收盤；跨午夜尾巴與週日／假日前一晚退回
  上一個交易日收盤。官方收盤（OCP）語義不變。
- 盤後監控狀態列在隔夜時段顯示「隔夜交易中（21:00–04:00，本筆歸屬交易日
  YYYY-MM-DD）」，維護空窗顯示「維護空窗（20:00–21:00 無交易，下一場 21:00
  開）」。
- 快照評分新增 `overnight` 與 `pause` 兩個時段桶，隔夜快照不再被歸進 `idle`。
- 盤中報價 provider 未宣告支援 `OVERNIGHT` 時，監控改為明確降級：回報新增
  `session_quotes_supported=false`，訊息說明「本輪沒有盤中報價，覆蓋率 0 屬
  預期；NAV 錨點仍是 16:00 收盤競價」，並寫一筆日誌警告，不再把空結果當成
  provider 失敗。
- 各市場 session payload 新增 `trade_date`（美股的隔夜段會是下一個交易日；
  其他市場為 `null`）。**這是 payload 形狀變更**：之後新寫入的快照列
  `payload_digest` 會與舊版本不同（既有列不重算，仍然有效；目前沒有任何去重
  邏輯要求跨版本 digest 相等）。
- `trade_date_for()` 與 `resolve_session().trade_date` 現在共用同一個狀態機
  （交易日只有一套口徑），`PAUSE`、週五夜、週日夜、假日前一晚不會再各說各話。


**注意**

- 目前唯一支援盤中報價的 provider（yfinance 1 分鐘序列）宣告的時段只到
  `POST_MARKET`，所以隔夜時段的盤中報價**仍然抓不到**。本版只保證不崩、不誤判
  時段、不把降級誤報成錯誤。
- 日線仍是 09:30–16:00 的收盤序列，隔夜成交不計入日線 bar；當日日線在 20:00
  ET 之前都是會變動的 partial bar，跨午夜後才定稿。
- 假日／半日的前一晚隔夜是否開市只有媒體報導（交易所規則文件未明載），本版
  沿用「非交易日不開隔夜」。
- 美股以外的市場行為不變。

## 2026-12-04

### 結束日期（end date）

**行為**

- GUI 的「分析參數」區在「起始日期」右側新增「結束日期」欄位。留空 = 追蹤到
  資料最後一天；填了日期就只保留該日（含）以前的淨值。
- 格式接受 `YYYY-MM-DD`，另接受 `YYYY/MM/DD`、`YYYY.MM.DD`、`YYYYMMDD`，
  一律轉成 `YYYY-MM-DD` 再往下傳。無法辨識的格式會擋下分析並提示；結束日期
  早於起始日期也會被擋下。
- 結束日期晚於資料最後一天時，自動截到資料最後一天，並在日誌寫下
  「結束日期 X 晚於資料最後一天 Y，已截到 Y」。
- CLI 新增 `--end-date YYYY-MM-DD`，與既有的 `--start-date` 對稱。
- `fetch_nav(fund_code, save_dir, start_date=None, end_date=None)` 以閉區間
  `[start, end]` 篩選淨值；區間內沒有資料時，日誌明確寫出
  「指定區間 … 內沒有淨值資料」並回傳空結果，分析失敗訊息也會帶上該區間。

**注意**

- 帶 `--end-date` 執行時，寫出的 `output/<code>/<code>_daily_nav.csv` 是**截斷
  後**的區間，不是全量（這是既有的寫檔行為）。之後若「大事回顧」、QDII 估算或
  技術圖直接讀這份 CSV，看到的就是截斷資料。
- 要恢復全量，請清掉該 CSV，或跑一次**不帶** `--end-date` 的分析（會重新抓取
  並覆寫該檔）。

### 趨勢標注入口（GUI）（後續移除 GUI 按鈕，模組與設定保留）

**行為**

- 分析完成後，按鈕列「設定」左邊出現「趨勢標注」按鈕（初始為 disabled，需要
  先有分析輸出才能按）。（後續移除 GUI 按鈕，模組與設定保留）
- 流程：全量重抓淨值 → 複製一份到 `<trend_label_workspace>/data/non_labelled/
  <code>_daily_nav.csv` → 若 `<workspace>/data/candidates/<code>.csv` 不存在，
  先執行 `[python] -X utf8 scripts/make_candidates.py --funds <code>` → 執行
  `[python] -X utf8 tools/labeler.py --fund <code>`（同步等待使用者關閉標注器）
  → 執行 `[python] -X utf8 scripts/validate_labels.py
  <workspace>/data/labelled/<code>.csv` → 視窗顯示段數／error／warning 摘要，
  成功後可按「開啟已標注資料夾」。
- 資料契約：`data/non_labelled/<code>_daily_nav.csv` 是本程式唯一可寫的新資料；
  `data/candidates/<code>.csv`（8 欄）由 `make_candidates.py` 產生、本程式不
  產生；`data/labelled/<code>.csv`（7 欄
  `fund,start_date,end_date,label,scale,source,note`，UTF-8 BOM）是人手標注的
  真實來源。
- 設定：`trend_label_workspace`（預設
  `C:\Users\user\Desktop\Finance\codes\trends_recogniser`）與
  `trend_label_python`（預設
  `C:\Users\user\anaconda3\envs\machine_learning\python.exe`），可用環境變數
  `FA_TREND_LABEL_WORKSPACE`、`FA_TREND_LABEL_PYTHON` 覆寫。
- 路徑不存在時，視窗顯示可讀的提示訊息而不是崩潰。

**注意**

- `data/labelled/**` 只讀：本程式絕不寫入、也不刪除標注結果或
  `data/.autosave` 的草稿。
- 標注流程會**全量重抓**淨值，與分析頁的起始／結束日期無關；因此不會被截斷的
  CSV 影響，但會多一次網路請求。
- 執行 `make_candidates.py`、`tools/labeler.py` 的解譯器需要
  numpy／scipy／matplotlib；`trend_label_python` 指到的環境必須裝好這些套件。
- 候選產生有 300 秒逾時；標注器本身不設逾時，使用者關閉它才繼續。
- 這兩個路徑除了環境變數與 `fa/config/__init__.py` 的預設值，現在也可以在
  GUI 的「設定」對話框（新增的「趨勢標注」區塊）直接改；填空字串即回復預設值，
  寫入使用者設定檔，下一輪標注立刻生效。優先序：GUI 設定 > 環境變數 > 預設值。

### 批量抓取淨值（CLI）

**行為**

- 新增子命令：

  ```bash
  python fund_analyzer.py batch-nav --codes 000369,004877,012553 [--out output] [--workspace-out <dir>] [--force]
  ```

- 每一檔寫 `<out>/<code>/<code>_daily_nav.csv`，再複製到 `--workspace-out`
  （預設 `<trend_label_workspace>/data/non_labelled`）。
- 一律全量抓取（不帶 start／end date），**不產生圖表或報告**。
- 單檔失敗不中斷整批；結尾固定印出「成功／失敗／跳過」三行摘要。
- `--codes` 會去掉空白、重複與空片段；只給逗號或空白時以 exit code 2 結束。
- 有任一檔失敗時，結束碼為 1。

**注意**

- 目的檔已存在且行數不少於新抓的資料時會跳過；`--force` 強制重新抓取並覆寫。
- 行數指的是**資料行**（不含表頭）。
- 因為全量抓取，這裡寫出的 CSV 不會有 `--end-date` 的截斷問題；但同一個
  `<out>/<code>/` 若之前被帶 `--end-date` 的分析寫過，該檔會被本次全量結果覆寫。
