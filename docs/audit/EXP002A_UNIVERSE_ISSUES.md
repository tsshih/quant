# EXP002A 歷史宇宙建構 Pilot — 審計問題清單（P0–P3）

- **嚴重度分級定義**：
  - `P0`：資料或財務計算嚴重損毀（無法還原或數值錯誤）
  - `P1`：重大歷史宇宙正確性、PIT 規格失效或資源推估失真問題
  - `P2`：多年期方法論限制或推估假設偏差
  - `P3`：文件數據誤植與輕微診斷瑕疵

## 問題總覽表

| 編號 | 嚴重度 | 問題標題 | 影響位置 | 自動化驗證測試 |
|---|---|---|---|---|
| — | **P0 (0 項)** | **無 P0 數值計算損毀**（200 檔入選與 728 檔合格標的與 50 位 Decimal 獨立重建誤差 `<= 1e-6`，零單位錯誤） | — | `test_exp002a_independent_reconstruction.py` |
| `EXP002A-AUD-001` | **P1** | 轉板標的（TPEx→TWSE／創新板→一般板）以轉板後上市日覆寫多年度交易底帶實證，導致高流動性舊股遭錯誤驅逐 252 交易日 | `universe.py#L228-L265`、`market_wide.py#L402,L505` | `test_audit_001_*` |
| `EXP002A-AUD-002` | **P1** | `exclude_suspended_in_window=True` 實際為死碼：解析器從不產出 `SUSPENDED`，`5347` 世界先進等重大訊息停牌股繞過過濾入選 | `market_wide.py#L234-L245,L327-L337`、`universe.py#L394,L567` | `test_audit_002_*` |
| `EXP002A-AUD-003` | **P1** | 重複 `(symbol, date)` 價格列與同 `(symbol, effective_date)` 主檔列未先決定性排序，破壞輸入順序置換不變性 | `universe.py#L191-L192,L367-L380` | `test_audit_003_*`、`test_audit_006_*` |
| `EXP002A-AUD-004` | **P1** | 快取重跑之 `resource_estimate.json` 誤標為實測、遺失實測延遲並錯誤計算 gzip 壓縮率（`pilot` `0.2405`／`offline` `0.15` vs 真實 `0.2227`） | `run.py#L323-L337`、`planner.py#L35-L41,L344` | `test_audit_004_*`、`test_audit_007_*` |
| `EXP002A-AUD-005` | **P2** | 歷史代碼重用若遇新發行人日後下市失去官方 IPO 日，`obs_session_counts` 會將舊下市發行人之交易日數錯誤計入新發行人 | `universe.py#L347-L352` | `test_audit_005_*` |
| `EXP002A-AUD-006` | **P2** | Stage B 歷史成分股聯集 `340–480` 檔假設對 7 年 20 日均量 Top 200 顯著過低；另存現存主檔產業前視漂移、FinMind 標籤不一致與 `_throttle()` 跨所零等待風險 | `planner.py#L22-L23,L100-L105`、`market_wide.py#L47-L87,L649-L656` | —（量化分析見主報告 §4、§7） |
| `EXP002A-AUD-007` | **P3** | `EXP002A_PILOT.md` 誤植 `#200`/`#201` 門檻標的與數值、誇稱 26 檔 `UNKNOWN_LISTING_AGE` 皆將累積滿 252 日（實含新股 `6423`），且原始檔載入未核對 manifest SHA-256 | `EXP002A_PILOT.md#L42-L43,L74-L77`、`EXP002A_DATA_PLAN.md#L56,L68`、`market_wide.py#L681-L689` | `test_audit_007_*`、`test_independent_verification_of_26_*` |

---

## P1 — 重大正確性與規格缺陷

### `EXP002A-AUD-001`（P1）：轉板標的（TPEx→TWSE／創新板→一般板）遭轉板後上市日覆寫而錯誤驅逐 252 個交易日

- **程式碼位置**：
  - [universe.py](file:///home/tsshih/mygits/quant/experiments/exp002a_universe/universe.py#L228-L265)（`_assess_listing_sessions_pit`）
  - [market_wide.py](file:///home/tsshih/mygits/quant/experiments/exp002a_universe/market_wide.py#L398-L421)（`twse_t187ap03_L` `上市日期` 擷取）
- **根本原因**：
  TWSE `t187ap03_L` 的 `上市日期` 對「上櫃轉上市（TPEx→TWSE）」或「創新板轉一般板」公司記錄的是**轉板日**而非公司首次進入 `TWSE/TPEX` 公開市場之日；且該公司退出 TPEx 後已不在現役 `tpex_mopsfin_t187ap03_O` 內。`_assess_listing_sessions_pit()` 先檢查 `if official_listing_date is not None:` 並直接據此回傳 `KNOWN_INELIGIBLE`，完全忽略 `evidence_observed_sessions` 已在合法研究市場內累積的數百至上千個真實交易日。
- **實證數據與重現**（自動化測試：`test_audit_001_tpex_to_twse_transfer_evicted_even_with_multiyear_evidence`）：
  - 在 `2024-06-28` Pilot 中，共有 `4` 檔已於 TPEx 掛牌多年的轉上市標的遭誤判為 `INSUFFICIENT_LISTING_HISTORY` 排除：
    - **`6446` 藥華藥**：TWSE 轉板日 `2024-01-25`（判為 `100 < 252` 日），但本審計獨立探測證實其至少自 `2017-01-03` 起已在 TPEx 掛牌；其 20 日均成交金額高達 **`20.69 億`**（若入選將居 **`#54`**）。
    - **`6472` 保瑞**：TWSE 轉板日 `2023-12-19`（判為 `126 < 252` 日），獨立探測證實 `2020-01-02` 已在 TPEx 掛牌；其 20 日均成交金額達 **`19.78 億`**（若入選將居 **`#54`**）。
    - `4736` 泰博（`2023-12-22` 轉上市）與 `8476` 台境*（`2023-10-31` 轉上市）亦同遭誤殺。
  - 在 `26` 檔 `UNKNOWN_LISTING_AGE` 中，另有 `5` 檔（`5236, 6589, 6873, 8908, 6423`）因在 `2024-06-28` **之後**轉板，現階段因 `effective_date > 2024-06-28` 暫落入 `UNKNOWN`；但在 2019–2025 全期間執行時，一旦選樣日跨過其轉板日（如 `6873` 於 `2024-09-26`、`6589` 於 `2025-07-21`），將立刻觸發本缺陷並遭錯誤踢出宇宙長達一年！
  - 傳入 `official_listing_date=date(2024, 1, 25)` 與 `evidence_observed_sessions=1500` 時，`_assess_listing_sessions_pit()` 仍回傳 `("KNOWN_INELIGIBLE", 100, "OFFICIAL_IPO_EXACT")`。
- **影響**：
  直接違反 EXP002A「連續跨市場轉板（`TPEX → TWSE`）不得中斷歷史資格」之設計目標，在 2019–2025 多年度研究中系統性剔除高成長高流動性之轉上市龍頭股，造成重大宇宙構成偏誤。
- **建議修補**：
  1. 在 `_assess_listing_sessions_pit()` 中，若同發行人在允許市場（`TWSE`/`TPEX`）內之**連續歷史交易底帶實證**已達 `evidence_observed_sessions >= minimum_listing_sessions`（且已排除歷史代碼重用跨段，見 `EXP002A-AUD-005`），應優先判定為 `KNOWN_ELIGIBLE`（`EVIDENCE_MARKET_CONTINUITY`），絕不可因較晚之轉板 `official_listing_date` 而將其降級為 `KNOWN_INELIGIBLE`。
  2. 以有效歷史首見日期（或結合 TPEx 歷史上櫃日）取代單一轉板後日期，使 `effective_date` 不致遮蔽轉板前之歷史紀錄。

---

### `EXP002A-AUD-002`（P1）：`exclude_suspended_in_window=True` 實際為死碼，重大訊息暫停交易標的直接入選

- **程式碼位置**：
  - [market_wide.py](file:///home/tsshih/mygits/quant/experiments/exp002a_universe/market_wide.py#L234-L245)（TWSE 解析）與 [market_wide.py](file:///home/tsshih/mygits/quant/experiments/exp002a_universe/market_wide.py#L327-L337)（TPEx 解析）
  - [universe.py](file:///home/tsshih/mygits/quant/experiments/exp002a_universe/universe.py#L394) 與 [universe.py](file:///home/tsshih/mygits/quant/experiments/exp002a_universe/universe.py#L567-L575)
- **根本原因**：
  `market_wide.py` 兩套交易所解析器僅會產出 `TRADING`、`NO_TRADE`、`UNKNOWN` 三種狀態，**從未產出 `TradingStatus.SUSPENDED`**。當標的於某日因重大訊息全天暫停交易（raw tape 呈現 `volume=0, turnover=0, close=--`，且最後買賣價為 `0.00`/`--`）時，解析器標記 `trading_status = "NO_TRADE"`、`is_halted = True`。然而 `universe.py` 的停牌檢查只比對 `trading_status == TradingStatus.SUSPENDED.value`，完全無視 `is_halted`，導致 `exclude_suspended_in_window: true` 在真實市場資料上成為無效死碼。
- **實證數據與重現**（自動化測試：`test_audit_002_suspended_filter_dead_code_and_5347_halt_leakthrough`）：
  - `data/exp002a_pilot/processed/daily_prices.parquet` 45,461 列中 `SUSPENDED` 筆數為 **`0`**。
  - `2024-06-05` 當日 **`5347` 世界先進**（TPEx，重訊停牌：`close=---, vol=0, turn=0, bid=0.00, ask=0.00`）與 **`1102` 亞泥**（TWSE，重訊停牌：`close=--, vol=0, turn=0, bid=--, ask=--`）皆被標記為 `is_halted=True, trading_status="NO_TRADE"`。
  - 結果 `5347` 世界先進不僅未遭排除，反以 `0.0` 計入 20 日均量（使其 20 日均量被壓低 5% 至 `28.78 億`）並入選 **Rank `#32`**。
- **影響**：
  規格書（`EXP002A_DATA_PLAN.md` §4.1）與 `config.yaml` 承諾之停牌排除保證在實務中形同虛設；且因停牌日被當作 `turnover=0` 計入分母，會人為壓低該股流動性排名（位於 `#195–#205` 邊界之標的將被無故擠出）。
- **建議修補**：
  1. 明確界定並實作停牌識別來源：優先整合官方停牌紀錄（如 TPEx `tpex_spendi_history` / TWSE `TWTAWU` / MOPS 停牌公告）；若無多年期停牌歸檔，則應以原始盤口欄位（如 `volume == 0` 且無任何委託揭示 `最後買價/賣價` 均為 `0.00` 或 `--`，與冷門股仍有買賣報價之 `8077` 明確區分）標記疑似停牌，或於設定與文件中如實揭露 `exclude_suspended_in_window` 之實際生效範圍，避免規格與實作脫鉤。
  2. 移除未使用的 `is_halted` 假訊號或將其與 `trading_status` 語意一致化（注意：`is_halted` 目前連零股成交 `volume > 0, close = NaN` 亦標為 `True`，不可直接等同於停牌）。

---

### `EXP002A-AUD-003`（P1）：重複觀測與同生效日主檔紀錄缺乏決定性排序，破壞輸入順序置換不變性

- **程式碼位置**：
  - [universe.py](file:///home/tsshih/mygits/quant/experiments/exp002a_universe/universe.py#L380)（`win_dedup = win_in_scope.drop_duplicates(subset=["symbol", "_date"], keep="last")`）
  - [universe.py](file:///home/tsshih/mygits/quant/experiments/exp002a_universe/universe.py#L367-L372)（`sel_sorted` 未指定穩定排序與 `available_at`）
  - [universe.py](file:///home/tsshih/mygits/quant/experiments/exp002a_universe/universe.py#L191-L192)（`_resolve_pit_security_master` 僅依 `["symbol", "effective_date"]` 排序）
- **根本原因**：
  `win_in_scope` 呼叫 `drop_duplicates(..., keep="last")` 前未依 `(symbol, _date, available_at, market, source)` 做任何決定性排序；`sel_day_px` 去重未納入 `available_at` 且使用預設不穩定 `quicksort`；`_resolve_pit_security_master()` 僅依 `["symbol", "effective_date"]` 排序，當同一標的同日有兩筆主檔來源時，最終生效紀錄完全取決於輸入 DataFrame 列順序。
- **重現與實際結果**（自動化測試：`test_audit_003_*`、`test_audit_006_*`）：
  - 對 `#200` `1101` 台泥於 `2024-06-28` 附加上一筆同日重複列（`turnover=100.0`），將其置於 DataFrame 尾部時 `1101` **遭淘汰出 Top 200**；將同一列置於 DataFrame 頭部時 `1101` **保留於 Top 200**。
  - 對 `2330` 構造兩筆同為 `effective_date=2017-01-01` 的主檔列（`common_stock` vs `etf`），僅顛倒兩列順序即讓 `2330` 在入選與排除間翻轉。
- **建議修補**：
  1. 在 `build_historical_universe()` 執行去重前，一律以明確全序鍵（如 `["symbol", "_date", "_avail_ts", "market", "source"]`，`kind="mergesort"`）排序，或對同 `(symbol, date, market)` 重複衝突直接拋出資料完整性異常。
  2. 在 `_resolve_pit_security_master()` 補齊次排序鍵（如 `["symbol", "effective_date", "available_at", "market", "source"]`）。

---

### `EXP002A-AUD-004`（P1）：快取重跑污染 `resource_estimate.json`，誤標為實測並產生三組互相矛盾之資源推估

- **程式碼位置**：
  - [run.py](file:///home/tsshih/mygits/quant/experiments/exp002a_universe/run.py#L323-L337)
  - [planner.py](file:///home/tsshih/mygits/quant/experiments/exp002a_universe/planner.py#L31-L41) 與 [planner.py](file:///home/tsshih/mygits/quant/experiments/exp002a_universe/planner.py#L343-L346)
- **根本原因**：
  1. 在 `2026-12-23T14:21` 冷啟動抓取完成後，開發者因修正 `2301`/`2432` 主檔邏輯於 `14:23:34` 以 `--mode pilot` 重跑並覆蓋 `outputs/exp002a_universe/pilot_2024_06/`。該次重跑 `requests_executed=0, requests_from_cache=62`，故 `twse_daily_mean_latency_s` 與 `tpex_daily_mean_latency_s` 均為 `null`。
  2. `planner.py` 僅檢查 `if pm:` 即一律將 `"source"` 寫為 `"measured_directly_during_pilot"`，且遇到 `null` 延遲時靜默回退至硬編碼預設值（`0.25s / 0.95s`），導致 Stage A 下載耗時由冷啟動基準 `101 分鐘` 被低估為 **`85.5 分鐘`**。
  3. `run.py#L325-L337` 在快取命中時（`raw_bytes_downloaded == 0`），用「42 個日檔未壓縮位元組」作為分母，卻以「全部 62 個檔案（含 15 個日曆與 5 個主檔）之磁碟壓縮大小」作為分子，導致 gzip 壓縮率由真實 **`0.2227`** 被膨脹為 **`0.2405`**（連帶使 `raw_gzip_archived_mb` 由 `731 MB` 膨脹為 `788.7 MB`）；而在 `offline` 模式直接讀 Parquet 時 `twse_daily_mean_raw_bytes` 為 `None`，竟靜默回退至硬編碼 **`0.15`**（使 `raw_gzip_archived_mb` 跌至 **`497.0 MB`**）。
- **重現與證據**（自動化測試：`test_audit_004_*`、`test_audit_007_*`）：
  - `pilot_2024_06/resource_estimate.json`：`source="measured_directly_during_pilot"`, `requests_executed=0`, `requests_from_cache=62`, `raw_gzip_compression_ratio=0.2405`, `stage_a_official_throttled=85.5`。
  - `pilot_2024_06_offline/resource_estimate.json`：`source="measured_directly_during_pilot"`, `requests_from_cache=0`, `raw_gzip_compression_ratio=0.15`, `raw_gzip_archived_mb=497.0`。
- **建議修補**：
  1. 在 `_manifest.jsonl` 記錄每次真實 HTTP 請求的 `latency_s`（目前僅記錄 `raw_bytes`/`disk_bytes`/`sha256`），並讓 `run.py` 直接自 `_manifest.jsonl` 聚合真實冷啟動延遲與全部 62 檔壓縮率。
  2. 在 `resource_estimate.json` 嚴格區分 `measured_live_network`、`reconstructed_from_raw_manifest` 與 `fallback_defaults`，絕不可在 `requests_executed == 0` 且使用預設延遲時標記 `measured_directly_during_pilot`。

---

## P2 — 方法論限制與推估假設風險

### `EXP002A-AUD-005`（P2）：代碼重用情境下 `obs_session_counts` 可能跨舊下市分段累加交易日數

- **程式碼位置**：[universe.py](file:///home/tsshih/mygits/quant/experiments/exp002a_universe/universe.py#L347-L352)
- **原因與重現**（自動化測試：`test_audit_005_*`）：
  `obs_session_counts` 對整條 `date <= sel_date` 歷史底帶直接計算 `groupby("symbol")["_date"].nunique()`，未依已知前身下市日（`prev_delisting_date`）或長時間掛牌空窗切分發行人世代。當重用代碼（如 `2432`）的新發行人日後亦下市導致失去官方 IPO 日（`listing_date=None`）時，僅掛牌 `30` 個交易日的新發行人會繼承舊發行人 `280` 個歷史交易日，以 `310 >= 252`（`EVIDENCE_LOWER_BOUND`）提前錯誤入選。
- **建議修補**：
  計算 `evidence_observed_sessions` 時，僅累計自最近一次已確認前身下市日之後（或無超長交易空窗之當前連續掛牌區段內）的觀測交易日數。

### `EXP002A-AUD-006`（P2）：Stage B 成分股聯集與限流假設偏樂觀，且主檔產業別存在前視漂移與格式不一致

- **影響位置**：[planner.py](file:///home/tsshih/mygits/quant/experiments/exp002a_universe/planner.py#L22-L23,L100-L105)、[market_wide.py](file:///home/tsshih/mygits/quant/experiments/exp002a_universe/market_wide.py#L47-L87,L649-L656)
- **具體發現**：
  1. **聯集規模低估**：2019–2025 共 84 個月之 20 日均量 Top 200 聯集假設為 `340–480`（中位 `410`），隱含每月僅新增 `2.53` 檔新標的。鑑於 `#200`（`5.64 億`）至 `#300`（`3.44 億`）門檻坡度平緩且台股題材輪動劇烈，7 年實際聯集估計達 `600–850` 檔，對應 Stage B FinMind 請求將由 `822` 增至 `1,200–1,700` 次（匿名需 `4.0–5.7h`、免費 Token 需 `2.0–2.8h`）。
  2. **限流實作與模型不一致**：`market_wide.py#_throttle()` 在送出請求**前**更新 `_last_req_ts`，使 `TPEx` 長延遲（`~1.4s`）之後的 `TWSE` 請求實際零等待（`0.0s`），與 `planner.py` 假設之 `latency + 0.55s` 行為不符；全量抓取 `4,497` 次時可能提高 TWSE IP 限流風險。
  3. **產業標籤前視漂移與不一致**：現役主檔之產業別為 `2026-12-23` 快照（如 `6806` 森崴能源由「其他」改列「綠能環保」），不應於 EXP002B 當作 PIT 歷史產業使用；且 `TW_INDUSTRY_CODE_MAP` 遺漏官方代碼 `'91'`，FinMind 補齊標籤（如「金融保險」、「其他」、「電子工業」）亦與官方標籤（「金融保險業」、「其他業」）未統一正規化。

---

## P3 — 文件與完整性檢核瑕疵

### `EXP002A-AUD-007`（P3）：Pilot 報告門檻與 26 檔宣稱誤植，且快取載入未驗證 SHA-256

- **影響位置**：
  - [EXP002A_PILOT.md](file:///home/tsshih/mygits/quant/docs/experiments/EXP002A_PILOT.md#L42-L43,L74-L77)
  - [EXP002A_DATA_PLAN.md](file:///home/tsshih/mygits/quant/docs/experiments/EXP002A_DATA_PLAN.md#L56,L68)
  - [market_wide.py](file:///home/tsshih/mygits/quant/experiments/exp002a_universe/market_wide.py#L681-L689)
- **具體發現**（自動化測試：`test_audit_007_*`、`test_independent_verification_of_26_*`）：
  1. `EXP002A_PILOT.md` §2 記載第 200 名門檻「`5.635 億`」、`#201`「`1402` 遠東新（`5.585 億`）」；實際輸出為 **`#200` `1101` 台泥（`5.639 億`）**、**`#201` `2613` 中櫃（`5.635 億`）**、`#202` `1402` 遠東新（`5.585 億`）。
  2. `EXP002A_PILOT.md` §4 記載 26 檔 `UNKNOWN_LISTING_AGE`「全數退出今日現役主檔」且「執行 2017 起 Stage A 後皆會累積 `>= 252` 交易日轉正」；實際其中 `5` 檔（`5236, 6589, 6873, 8908, 6423`）仍在現役主檔，且 `6423` 億而得-創係 `2024-05` 始掛牌之創新板新股，在 `2024-06-28` 絕不可能累積滿 `252` 日。
  3. `EXP002A_DATA_PLAN.md` 記載 `2,913` 列主檔、`731 MB` gzip、`101 分鐘` Stage A，與現行 `pilot_2024_06` 輸出（`2,914` 列主檔、`788.7 MB`、`85.5 分鐘`）不一致；且 `45.18 MB`（十進位 MB）與 `9.60 MB`（二進位 MiB）混用單位。
  4. `MarketWidePilotStore._fetch_or_load_raw()` 讀取本地 `.json.gz` 快取時未比對 `_manifest.jsonl` 中的 `sha256`，建議於全量抓取前加入完整性驗證以確保歷史快照不可變。
