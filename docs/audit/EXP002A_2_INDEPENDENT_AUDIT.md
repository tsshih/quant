# EXP002A.2 歷史市場資料與月度宇宙建構 — 獨立稽核報告

- **稽核日期**：2026-12-24
- **稽核範圍**：`EXP002A.2` Stage A 歷史市場日行情（`data/exp002a_historical/`，2017–2025）與 84 個月動態歷史宇宙建構產物（`outputs/exp002a_2_historical/`，2019-01 ～ 2025-12）及 Stage B 規劃（`EXP002A_2_STAGE_B_PLAN.md`、`stage_b_acquisition_plan.json`）
- **稽核邊界與隔離紀律**：
  - **零修改生產程式碼**（`src/` 與 `experiments/` 未異動）。
  - **零重新大量下載市場資料**、**未執行 Stage B**、**未執行動能因子研究**。
  - **零重用生產選股函式作為參考**：全部 84 個月 × 雙政策皆由完全獨立之 50 位 `Decimal` 實作重新建構並逐月對帳。
  - 獨立稽核產物：
    - [docs/audit/EXP002A_2_INDEPENDENT_AUDIT.md](EXP002A_2_INDEPENDENT_AUDIT.md)
    - [docs/audit/EXP002A_2_INDEPENDENT_ISSUES.md](EXP002A_2_INDEPENDENT_ISSUES.md)
    - [docs/audit/monthly_universe_reconciliation.csv](monthly_universe_reconciliation.csv)（168 列 = 84 個月 × 雙政策逐月對帳明細）
    - [tests/audit/exp002a/test_exp002a_2_historical_audit.py](../../tests/audit/exp002a/test_exp002a_2_historical_audit.py)

---

## 一、三項最終獨立就緒判定（GO / CONDITIONAL GO / NO-GO）

| 驗收面向 | 最終判定 | 核心依據與放行條件 |
|---|---|---|
| **1. Stage A data readiness** | **GO** | 4,501 個原始 `.json.gz` 歸檔與 `_manifest.jsonl` SHA-256 完全吻合；獨立自原始 `FMTQIK` 重建 `2,194` 個官方交易日（`2017-01-03`～`2025-12-31`，零 2026 洩漏）；TWSE 與 TPEx 覆蓋率皆 **`2,194 / 2,194`（100%）**；`4,426,308` 筆非權證資料零重複、零 OHLC 異常、零負成交金額、與 EXP001 2,793 筆重疊觀察 100% 精確一致、抽驗 18 日 36,401 筆 raw→parquet 零誤差。 |
| **2. Historical universe readiness** | **CONDITIONAL GO** | **已產出之 84 個月靜態快照（嚴格版與替代版）數值 100% 精確無誤**：獨立 50 位 `Decimal` 重建 84 個月 × 雙政策（`33,600` 筆成分股 + `158,199` 筆排除紀錄）達 **零成分股差異、零排名差異、零排除碼差異、`max_abs_turnover_diff = 0.0`、`max_abs_close_diff = 0.0`**，且無 2026 持有月、24 檔事後下市／提前終止股完整保留。<br>**但必須於未來任何增量／修訂重跑前修復 `universe.py` 之 2 項 PIT 引擎缺陷**：(1) **`AUDIT-EXP002A2-001`（P1，嚴重）**：`daily_prices.available_at` 因 PyArrow/pandas 3 之 `datetime64[us]` 轉 `int64`（微秒 `1e15`）與 `Timestamp.value`（奈秒 `1e18`）相差 1,000 倍，導致 `_avail_ns <= as_of_ns` 守衛**完全失效**（所幸本次 Stage A 全部 4,426,308 列皆為同日 `13:30:00` 單一版本故未實際汙染已產出之 84 個月快照，但一旦接入遲到／修訂價格即全面前視洩漏）；(2) **`AUDIT-EXP002A2-002`（P1）**：`sym_ev_index` 於 PIT 過濾前先以 `_avail_ns DESC` 去重，遲到修訂會覆蓋並抹除歷史交易日實證，誤殺轉板股（如 `6446`）。另建議修復 P2 報表雙重計數（`AUDIT-EXP002A2-003`）。 |
| **3. Stage B acquisition readiness** | **CONDITIONAL GO** | `961` 檔歷史成分股聯集（嚴格版＝替代版，完全一致）＋ `0050`（共 `962` 檔）經獨立驗證正確無誤；Stage B 請求數（`28` 官方批次 ＋ `1,924` FinMind ＝ `1,952` 次）與匿名 `6.4h` / 免費 Token `3.2h` 估算精確。<br>**放行前須滿足 3 項前提**：(1) 等待 Session A 完成 EXP002A.1 `tri_segment_id` 缺陷修復（`AUDIT-EXP002A1-001` `MERGER` 主體隔離、`AUDIT-EXP002A1-002` 增量未覆蓋修復）；(2) 針對 961 聯集中 `24` 檔歷史下市／提前終止證券（含 **2 檔於持有月中途終止交易：`2448` 晶電 2020-12-23、`2888` 新光金 2025-07-11**，及 **9 檔缺官方下市表之 TPEx 標的**）明定下市／併購終端報酬與 `MERGER` 處置契約；(3) 修正 Stage B 計畫書中之實際 TRI 列數低估（實測 Stage A 962 檔共有 `1,987,284` 列，較計畫書估算之 `1,728,915` 列多 `+258,369` 列 / `+14.9%`，`AUDIT-EXP002A2-004`）。 |

---

## 二、原有七項稽核缺陷（`EXP002A-AUD-001` ～ `007`）獨立重新驗收

不依賴開發者報告，逐項以獨立程式碼與本地歷史資料重測驗證：

| 原始編號 | 原嚴重度 | 獨立重驗結論 | 實證結果 |
|---|---|---|---|
| **EXP002A-AUD-001** | P1 | **VERIFIED FIXED** | `_assess_listing_sessions_pit()` 對 `6446`（TPEx→TWSE 轉板）傳入 `official_listing_date=2024-01-25, evidence=1826` 正確回傳 `KNOWN_ELIGIBLE (EVIDENCE_CONTINUOUS_LISTING_OVERRIDES_BOARD_TRANSFER)`；2024-06 宇宙中 `6446` 入選 `#53`、`6472` 入選 `#54`；全 9 年 `16` 檔入選轉板股（如 `1597, 1752, 1795, 2233, 3092, 3563, 4736, 4739, 5284, 5306, 6426, 6438, 6446, 6472, 6589, 8462`）皆連續累計上市日數，無轉板誤殺。 |
| **EXP002A-AUD-002** | P1 | **VERIFIED FIXED** | 透過買賣揭示價區分 `SUSPENDED`（`EXCHANGE_TAPE_HALT_NO_BOOK`，共 `673` 列，`is_halted=True` 1 對 1 對應）與 `NO_TRADE`（`EXCHANGE_TAPE_ZERO_VOLUME_WITH_BOOK`，共 `52,314` 列，`is_halted=False`）。實證 `2024-06-05` `5347` 與 `1102` 均精確標為 `SUSPENDED`（嚴格版排除、替代版保留 `5347` 為 `#32`），`2024-06-28` `8077` 精確標為 `NO_TRADE`。 |
| **EXP002A-AUD-003** | P1 | **VERIFIED FIXED（附帶新發 PIT 缺陷見 §五）** | 對 `1101` 注入跨來源（`finmind` vs `twse_mi_index`）與同來源重複價量列、及對 `2330` 注入同 `effective_date` 主檔衝突列，置頂與置尾之 `membership_df` 100% 位元級一致，且 `duplicate_and_conflict_diagnostics` 正確記錄衝突。 |
| **EXP002A-AUD-004** | P1 | **VERIFIED FIXED（微小單位差異註記）** | `reconstruct_manifest_telemetry()` 自 4,501 筆 `_manifest.jsonl` 真實還原 `raw_bytes=2,881,925,700`、`disk_bytes=665,460,472`、壓縮率 `0.2309`、TWSE/TPEx 實測延遲 `0.4103s / 0.9761s`，並如實標註 `measurement_source = "reconstructed_from_raw_manifest"`。（註：`resource_estimate.json` 以 MiB 呈現 `638.4 MB` 而文件混用十進位 `665.5 MB`，屬輕微單位標註一致性提醒。） |
| **EXP002A-AUD-005** | P2 | **VERIFIED FIXED（附註：長停牌切斷副作用見 §四）** | `security_master` 正確保留 `2432` 前手（`2008-09-01` 下市）與新發行人（`2023-05-31` 上市）雙列，`_compute_continuous_evidence_sessions()` 嚴格截斷於前手下市日之後並設 `max_continuity_gap_sessions = 60`。惟 60 日切斷門檻會對超過 60 日之單一發行人長期停牌（如 `3089, 4712, 5259, 6131`）造成暫時重計年資（`AUDIT-EXP002A2-005`，P3）。 |
| **EXP002A-AUD-006** | P2 | **VERIFIED FIXED** | 實作獨立 Host 後置節流（`_host_locks` + `_host_last_resp_end`）、產業代碼 `'91'` 正確正規化為 `存託憑證`（主檔零未映射數字代碼）、且 Stage B 改採實際 84 個月 `961` 檔聯集規劃（實證前次審計所預估「原 410 檔嚴重低估」屬實——實際擴大 2.34 倍）。 |
| **EXP002A-AUD-007** | P3 | **VERIFIED FIXED** | `MarketWidePilotStore` 預設啟用 `verify_cache_sha256=True` 並設損毀隔離 `_quarantine/`；`MAX_AUTHORIZED_STAGE_A_DATE = 2025-12-31` 硬性阻擋 2026；`EXP002A_2_UNIVERSE.md` §3 已更正 `#200 1101` / `#201 2613` / `#202 1402` 紀錄。 |

---

## 三、Stage A 歷史資料完整性獨立驗證（2017–2025）

直接檢查 `data/exp002a_historical/raw/` 與 `processed/`：

1. **原始快取與 Manifest SHA-256**：
   - 總原始檔案 **`4,501` 檔**（`twse_fmtqik` 108、`twse_mi_index` 2,194、`tpex_daily_quotes` 2,194、`security_master` 5），與 `_manifest.jsonl` 鍵值 100% 吻合（`0` 遺失、`0` 未追蹤、`0` 個 `2026*` 鍵、`_quarantine/` 不存在）。
   - 實測磁碟大小 `665,460,472 bytes` 與 manifest `disk_bytes` 加總完全一致（壓縮率 `0.2309`）。
   - 對全部 `108` 個日曆檔、全部 `5` 個主檔及 `180` 個分層抽樣日行情檔重算 SHA-256：**`293 / 293` 零錯誤**。
2. **交易日曆與覆蓋率**：
   - 獨立解壓全部 `108` 個 `twse_fmtqik` `.json.gz` 重建交易日曆：**`2,194` 天**（`2017-01-03` ～ `2025-12-31`；暖身期 `2017–2018` = `493` 天，研究期 `2019–2025` = `1,701` 天，`>= 2026` = **`0` 天**），與 `trading_calendar.parquet` 完全一致。
   - TWSE 覆蓋 `2,194 / 2,194`、TPEx 覆蓋 `2,194 / 2,194`，零遺漏交易日、零非日曆日。
3. **4,426,308 筆資料與 Raw-to-Parquet 精確對帳**：
   - `daily_prices.parquet` 筆數 **`4,426,308`** ＝ 9 個年度分檔 `daily_prices_by_year/*.parquet` 加總 **`4,426,308`**。
   - 分層抽樣跨 9 年 18 個交易日直接比對原始 `.json.gz` 與 Parquet：**`36,401 / 36,401` 筆收盤價與成交金額零誤差（`mismatches = 0`）**。
   - 重複鍵 `(date, symbol)` = **`0`**；OHLC 異常（`<=0`、`H<L`、`H<C`、`L>C`、`H<O`、`L>O`）= **`0`**；負成交量／負成交金額 = **`0`**。
   - **Turnover Units 核對**：對全部 `4,352,054` 筆 `TRADING` 列檢核隱含均價 `turnover / volume` 相對 `close` 之比值，第 1% ～ 第 99% 分位為 **`[0.9716, 1.0296]`**，全體普通股零單位錯誤；僅 4 筆債券／反向 ETF（`00689R`, `00841B`, `00749B`）比值 `> 2.0`，經直接核對原始交易所 JSON，確認係交易所原始回報數值（如債券 ETF 零股／鉅額均價差異），非解析器單位錯誤。
4. **`SUSPENDED` / `NO_TRADE` / `UNKNOWN` 分類核查**：
   - `TRADING`: `4,352,054`、`NO_TRADE`: `52,314`、`UNKNOWN`: `21,267`、`SUSPENDED`: `673`（加總精確為 `4,426,308`）。
   - 全數 `673` 筆 `SUSPENDED` 皆嚴格滿足 `volume=0, turnover=0, close=NaN, bid<=0/NaN, ask<=0/NaN, is_halted=True`（其中 `961` 成分聯集僅佔 `160` 筆、126 檔，涵蓋真實重大訊息停牌如 `1101, 1216, 2327, 2456, 2498, 2823, 3036, 5347`）；全數 `52,314` 筆 `NO_TRADE` 皆具備有效買或賣委託揭示；全數 `21,267` 筆 `UNKNOWN` 皆為零股成交無整股收盤價（`volume > 0 & close is NaN`）。
   - **方法論提醒**：冷門低流動性 TPEx 標的（如 `5205` 中茂/漢康 93 天、`4419` 元勝 31 天、`6103` 合邦 26 天）因長期無委託簿亦會落入 `EXCHANGE_TAPE_HALT_NO_BOOK`；對流動性 Top 200 而言這些冷門股本就不達 5,000 萬成交額門檻，故對 Top 200 影響極微，但 `SUSPENDED` 本質上仍為**委託簿推斷（proxy）而非官方停牌公告對帳**。
5. **缺少 Security Master 之歷史證券與下市股**：
   - 全期 `2,538` 檔證券中，有 **`30` 檔（`13,491` 列，全數為 `2017–2020` TPEx 歷史下市／併購股）**不在 `security_master.parquet` 中（含 `4947` 昂寶-KY、`5317` 凱美等 28 檔普通股與 `00769B`/`00797B` 2 檔債券 ETF）。
   - **未被錯誤排除**：因其皆原生存在於官方 TPEx `dailyQuotes` 底帶，透過 `evidence_observed_sessions >= 252` 仍可正常進入歷史宇宙（實證 `4947` 昂寶-KY 入選 9 個月、`5317` 凱美入選 1 個月）。
   - 全 84 個月共 `20` 列（19 檔）`EXCLUDED_DELISTED`，經獨立交叉核對 **`0` 檔在選股日仍具合法收盤價**（均為確實已終止上市之標的）。

---

## 四、84 個月歷史宇宙獨立重建與逐月對帳結果（2019-01 ～ 2025-12）

以獨立 50 位 `Decimal` 實作（不呼叫任何 `experiments.exp002a_universe` 選股函式）完整重建全部 84 個月（選股基準月 `2018-12` ～ `2025-11`，持有月 `2019-01` ～ `2025-12`），逐月對帳完整明細已輸出至 [docs/audit/monthly_universe_reconciliation.csv](monthly_universe_reconciliation.csv)：

| 核對項目 | 嚴格版（`strict`） | 替代版（`alternative_min18_traded`） |
|---|---:|---:|
| 重建月份數 / 總成分股列數 | `84` 個月 / `16,800` 列 | `84` 個月 / `16,800` 列 |
| 選股日（前月最後交易日）與下月首交易日生效吻合率 | **`84 / 84`（100%）** | **`84 / 84`（100%）** |
| 逐月成分股集合差異總數（`symbol_set_diff`） | **`0`** | **`0`** |
| 逐月 Top 200 排名順序差異總數（`rank_order_diff`） | **`0`** | **`0`** |
| 逐月 20 日均成交金額最大絕對誤差（固定分母 20） | **`0.0` TWD** | **`0.0` TWD** |
| 逐月選股日原始收盤價最大絕對誤差 | **`0.0` TWD** | **`0.0` TWD** |
| 全部 `158,199` 筆排除原因（`exclusion_reason`）逐筆差異 | **`0` / `158,199`** | —（未落地替代版排除表） |
| 歷史成分股聯集驗證 | **`961` 檔（與 CSV 差異 `0`）** | **`961` 檔（與嚴格版差異 `0`）** |
| 嚴格版 vs 替代版差異月份與替換總人次 | **`31 / 84` 個月，共 `52` 次單股替換**（全數為 20 日內恰有 `1` 天 `SUSPENDED` 且 `19` 天正常交易之流動股，如 `2327` 國巨*、`5347` 世界、`5269` 祥碩） | — |

### 第 200 / 201 名邊界精確性抽查（嚴格版最緊密 5 個月）

| 選股月 | `#200` 代號 | `#200` 20 日均成交額 (TWD) | `#201` 代號 | `#201` 20 日均成交額 (TWD) | 價差 (TWD) | 差距比率 |
|---|---|---:|---|---:|---:|---:|
| `2020-08` | `9904` | `267,105,412.85` | `4912` | `267,092,414.15` | `12,998.70` | `0.0049%` |
| `2024-10` | `2425` | `406,645,236.65` | `9914` | `406,614,952.15` | `30,284.50` | `0.0074%` |
| `2020-12` | `3019` | `334,927,831.30` | `1476` | `334,861,324.70` | `66,506.60` | `0.0199%` |
| `2024-02` | `2465` | `395,703,652.60` | `6409` | `395,601,754.30` | `101,898.30` | `0.0258%` |
| `2022-10` | `6235` | `182,267,365.35` | `4551` | `182,204,075.50` | `63,289.85` | `0.0347%` |

---

## 五、偏差與前視洩漏深度稽核（Bias & Leakage Audit）

### 5.1 重大新發現缺陷：未來突變測試揭露 2 項 PIT 引擎漏洞

執行未來資料突變測試時，**正常未來日期突變**（竄改 `> 2024-06-28` 未來價格、寫入未來 IPO、寫入未來下市日、修改未來／現有產業別）**全數 100% 通過不變性檢定**；但針對**遲到歷史價格修訂（`available_at > as_of`）**與**盤後逾時列**進行突變測試時，獨立揭露兩項 P1 生產缺陷（完整重現詳見 `EXP002A_2_INDEPENDENT_ISSUES.md`）：

1. **`AUDIT-EXP002A2-001`（P1，嚴重 PIT 守衛失效）**：`universe.py:696-697` 將 PyArrow 讀取之 `datetime64[us, UTC]` 呼叫 `.astype("int64")` 得到**微秒（`~1.72e15`）**，卻與第 789 行 `pd.Timestamp(as_of).tz_convert("UTC").value` 之**奈秒（`~1.72e18`）**比較 `_avail_ns <= as_of_ns`。因奈秒恆為微秒的 1,000 倍，**任何遲到價格修訂（如 `available_at = 2024-07-05` 修改 `2024-06-28` 收盤價為 `1.0`）皆直接穿透 PIT 守衛並將 `2330` 剔出宇宙！**
   - **對本次已產出 84 個月快照之實際影響評估**：經實測檢查，本地 `data/exp002a_historical/processed/daily_prices.parquet` 全部 `4,426,308` 列均為單一快照且 `available_at` 100% 為交易日當日 `13:30:00+08:00`（`0` 筆遲到／修訂列、`0` 筆 `NaT`），而 `date <= selection_date` 之日期切片有效，**故本次 84 個月產物未受實際汙染**；但 `universe.py` 引擎程式碼本身在未來接入任何價格修訂時將立即洩漏，**必須修復**。
2. **`AUDIT-EXP002A2-002`（P1，PIT 前提前去重汙染上市年資）**：`universe.py:760` 在逐月 PIT 過濾之前即對 `in_scope_all` 以 `_avail_ns DESC` 執行全域 `drop_duplicates(..., keep="first")` 建立 `sym_ev_index`。即使修復微秒／奈秒單位，若某標的 200 個歷史交易日存在較晚抵達之修訂列（`available_at = 2024-07-05`），修訂列會先在 `sym_ev_index` 覆蓋原始列，隨後在 `2024-06-28` PIT 過濾時被整批丟棄，直接抹除 200 個歷史交易日並將 `6446` 藥華藥誤踢出宇宙。

### 5.2 關鍵風險專項檢核結論

1. **2026 Holdout 隔離**：
   - Raw 歸檔 4,501 檔零 `2026` 鍵；`daily_prices.parquet` 最大日期 `2025-12-31`；84 個月度投組最大持有月為 `2025-12`（`0` 筆 `2026` 持有）。
   - `security_master.parquet` 雖含 `118` 筆 `effective_date >= 2026-01-01` 與 `6` 筆 `delisting_date >= 2026-01-01`（來自 `2026-12-23` 抓取之現存主檔），但 `_resolve_pit_security_master()` 使用正確的 `Timestamp` 比較（無單位 bug）且對 `delisting_date > selection_date` 嚴格遮罩，實證 4 檔 2026 下市股（`1589, 2314, 3454, 6806`）於 2019–2025 全數正常參與選股，**無 2026 洩漏**。
2. **70 個 Provisional Months（`UNKNOWN_LISTING_AGE`）之實際量化影響**：
   - 全 84 個月中確實有 `70` 個月標記 `is_provisional=True`，合計 **`138` 筆** `UNKNOWN_LISTING_AGE` 排除紀錄，**涵蓋僅 `13` 檔證券**（絕大多數在 `18–251` 日之間）。
   - 獨立逐筆回算這 `138` 筆之選股日收盤價與 20 日均成交額：**其中僅有 `2` 筆（皆為同一檔 `6589` 台康生技，於 `2020-05` 觀測 `224` 日與 `2020-06` 觀測 `244` 日）同時超過價量門檻與 `#200` 切線**！而核對 `6589` 台康生技歷史底帶，其**真實首次上櫃日期確為 `2019-06-28`**，因此在 `2020-05`（224 日）與 `2020-06`（244 日）本來就**確實未滿 252 個交易日**，理應排除！
   - 至於因 60 日長停牌切斷而落入 `UNKNOWN_LISTING_AGE` 的 4 檔舊股（`3089, 4712, 5259, 6131`），其成交額皆遠低於 `#200` 門檻（`0` 筆影響 Top 200）。
   - **結論**：70 個 provisional months 的實際 Top 200 選股偏差影響為 **`0` 筆（實質影響極低）**。
3. **24 檔事後下市／提前終止證券（15 TWSE + 9 TPEx）之歷史資格與持有月中途終止風險**：
   - 15 檔 TWSE 官方確認下市（11 檔於 2021–2025 下市 ＋ 4 檔於 2026 下市）與 9 檔 TPEx 行情提前終止（`3202, 4803, 4947, 5317, 5349, 5820, 6238, 6457, 8406`）皆成功保留並選入歷史宇宙，無現行清單倖存者濾網。
   - **關鍵檢核結果**：無任何一檔在最後交易日**之後**仍被選入下月宇宙；但共有 **2 檔於「持有月中途」終止交易**：
     - **`2448` 晶電**：`2020-11-30` 入選 `2020-12` 持有月（`2020-12-01..12-31`），但於 **`2020-12-23`** 終止交易（2021-01-06 併入富采投控下市）；
     - **`2888` 新光金**：`2025-06-30` 入選 `2025-07` 持有月（`2025-07-01..07-31`），但於 **`2025-07-11`** 終止交易（2025-07-24 併入台新金下市）。
   - 此結果屬完全合法的 PIT 行為（月底選股時尚未下市），但意味著 **Stage B 與 EXP002B 回測／前瞻標籤引擎必須對月中合併／下市強制定義終端結算規則**。
   - 另 `9` 檔 TPEx 提前終止股因無官方批次下市表，Stage B 須人工或從公開資訊觀測站（MOPS）核實其終止原因（例如 `5317` 凱美併購、`4947` 昂寶-KY 私有化、`6238` 勝麗換股併入同欣電、`5820` 日盛金併入富邦金、`8406` 金可-KY 私有化、`3202` 樺晟／`4803` VHQ-KY 財務異常下櫃等），避免將併購換股與違約下櫃混為一談。
4. **最新產業分類是否影響歷史選股**：
   - 經程式碼審查與突變測試確認，`industry` 僅作為輸出欄位與月度統計描述，**完全未參與任何過濾或排名條件**（全數改寫為假字串後，選股名單、排名與成交額 100% 位元級一致）。
   - 惟需注意 `134` 筆入選列（13 檔，含 `1597, 1795, 3563, 6438, 6446, 6472` 轉板前時期）呈現 `industry = "UNKNOWN"`（因現行主檔僅存轉板後日期之 TWSE 列，轉板前在 PIT 濾鏡下無主檔列），且其餘非 UNKNOWN 產業皆為 2026 快照，**EXP002B 不可直接用於 PIT 產業中性化**。
5. **月度摘要雙重計數瑕疵（`AUDIT-EXP002A2-003`，P2）**：
   - `universe.py:1104-1106` 遇 `SUSPENDED_IN_LOOKBACK_WINDOW` 時同時遞增 `c_suspended_win += 1` 與 `c_insuff_price += 1`，造成 `monthly_universe_summary.csv` 中 **`70 / 84` 個月**之 `sum(selected + all excluded_*)` 較 `total_observed_securities` 精確多出 `excluded_suspended_in_window`（違反互斥合計不變量；惟 `universe_exclusions.csv` 本身每檔每期僅有一筆，未受影響）。

---

## 六、Stage B 就緒度獨立審查（Section 5）

| 項目 | 計畫書記載 | 獨立核對結果 | 審查判定 |
|---|---|---|---|
| 歷史成分股聯集 ＋ 基準 | `961` 普通股 ＋ `0050` ＝ `962` 檔 | 嚴格版與替代版獨立重建皆精確為相同 `961` 檔 ＋ `0050`；`0050` 在 Stage A 具備 `2,189 / 2,194` 列（`2025-06-11..06-17` 4 拆 1 停牌自然缺列，符合實盤） | **PASS** |
| 歷史完整期間 | `2017-01-01` ～ `2025-12-31`（暖身 493 + 研究 1,701 = 2,194 日） | 涵蓋所有 252 日上市驗證、120 日動能暖身與 20 日前瞻退場 | **PASS** |
| API 請求數與耗時估算 | 官方批次 `28`（TWSE `TWT49U`×9、`TWTAUU`×9、`TWTB8U`×1；TPEx `exDailyQ`×9）＋ FinMind `1,924`（`SplitPrice`×1、`Dividend`×962、`CapRed`×961）＝ **`1,952`**；匿名 `385.5m (6.42h)`、免費 Token `193.1m (3.22h)` | 算術核對精確：`1924/300 = 6.413h`、`1924/600 = 3.207h`；確認 `342` 檔曾於 TPEx 交易（含 16 檔轉板股）必須併查 TPEx 除權息與 FinMind 減資 | **PASS** |
| 聯集 TRI 預估列數與空間 | 估算 `1,728,915` 列（`~158 MiB`） | **實測 Stage A 962 檔實際列數為 `1,987,284` 列（低估 `258,369` 列 / `14.9%`）**，實際 TRI Parquet 空間約增至 `~182 MiB`（總空間仍 `< 1 GB`） | **WARN（`AUDIT-EXP002A2-004`）** |
| 覆蓋率契約（Coverage Contract） | 要求每檔寫入 `DataCoverage` 涵蓋 `2017-01-01..2025-12-31`，區分權威空回應與未抓取 | 符合 P1.2B.3 與 `AUDIT-1.2B-FINAL-003/004` 契約；執行時須確保對 `TWTB8U` 歷史面額變更完成交叉檢核（`AUDIT-1.2B-FINAL-001`） | **PASS（待實施時驗證）** |
| 下市／併購處置需求 | 僅提及須確認 24 檔最後交易日與下市／併購事件 | 須先完成 Session A 之 `AUDIT-EXP002A1-001`（`MERGER` 禁靜默自動重啟）與 `AUDIT-EXP002A1-002`（增量覆蓋），並為 9 檔 TPEx 提前終止股與 2 檔月中終止股（`2448`, `2888`）制定明確終端結算規則 | **CONDITIONAL** |

---

## 七、獨立稽核測試執行摘要

- 新增獨立測試檔：[tests/audit/exp002a/test_exp002a_2_historical_audit.py](../../tests/audit/exp002a/test_exp002a_2_historical_audit.py)（共 8 項測試）
  - **4 項核心驗證全數通過**：
    1. `test_reverify_original_seven_audit_fixes`（**PASS**）
    2. `test_stage_a_raw_cache_manifest_and_processed_integrity`（**PASS**）
    3. `test_independent_84_month_decimal_universe_reconstruction`（**PASS** — 84 個月 × 雙政策 + 158,199 排除紀錄 0 誤差）
    4. `test_future_price_delisting_ipo_and_industry_mutations_do_not_alter_selection`（**PASS**）
  - **4 項新發現生產缺陷回歸測試按設計保留為失敗（FAIL），待 Session A 修復後轉綠**：
    5. `test_audit_2a2_001_pit_available_at_microsecond_vs_nanosecond_bypass`（**FAIL — P1**）
    6. `test_audit_2a2_002_pre_pit_dedup_in_sym_ev_index_corrupts_listing_age`（**FAIL — P1**）
    7. `test_audit_2a2_003_coverage_summary_double_counts_suspended_in_window`（**FAIL — P2**）
    8. `test_audit_2a2_004_stage_b_plan_union_row_count_matches_actual_stage_a_data`（**FAIL — P3**）
