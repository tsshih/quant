# EXP002A.2 歷史市場資料與月度宇宙建構 — 獨立稽核問題清單（P0–P3）

- **稽核日期**：2026-12-24
- **受稽核範圍**：`EXP002A.2` Stage A 歷史市場資料（`data/exp002a_historical/`）、84 個月歷史宇宙（`outputs/exp002a_2_historical/`）與選股引擎（`experiments/exp002a_universe/universe.py`）
- **問題編號空間**：`AUDIT-EXP002A2-001` ～ `AUDIT-EXP002A2-005`
- **既有 7 項問題（`EXP002A-AUD-001` ～ `007`）**：經獨立重測，**全部 7 項原問題皆已確認修復（`VERIFIED_FIXED`）**。以下為本輪獨立深度稽核新發現之問題，供 Session A 修復。

---

## 嚴重度統計

| 嚴重度 | 定義 | 數量 | 問題編號 |
|---|---|---:|---|
| **P0** | 直接毀損已產出 84 個月靜態宇宙或 Stage A 原始資料不可還原錯誤 | **0** | —（註：`AUDIT-EXP002A2-001` 於接入修訂價量時屬 P0 等級洩漏，但因本次 Stage A 全部 4,426,308 列皆為同日 `13:30` 單一版本未觸發實質汙染，故評為 **P1 嚴重阻塞引擎缺陷**） |
| **P1** | 重大 PIT 守衛失效或歷史修訂破壞上市年資（未來任何增量／修訂重跑前必修） | **2** | `AUDIT-EXP002A2-001`、`AUDIT-EXP002A2-002` |
| **P2** | 月度摘要統計違反互斥合計不變量（建議修復） | **1** | `AUDIT-EXP002A2-003` |
| **P3** | Stage B 計畫列數低估與長停牌 60 日切斷邊界提醒 | **2** | `AUDIT-EXP002A2-004`、`AUDIT-EXP002A2-005` |
| **合計** | — | **5** | — |

---

## P1 — 重大 PIT 引擎缺陷

### `AUDIT-EXP002A2-001`（P1，嚴重）：`daily_prices.available_at` PIT 守衛因微秒／奈秒 1,000 倍單位錯配而完全失效

- **程式碼位置**：
  - [universe.py](file:///home/tsshih/mygits/quant/experiments/exp002a_universe/universe.py#L696-L697)
  - [universe.py](file:///home/tsshih/mygits/quant/experiments/exp002a_universe/universe.py#L789)
  - [universe.py](file:///home/tsshih/mygits/quant/experiments/exp002a_universe/universe.py#L807-L819) 與 [L1031](file:///home/tsshih/mygits/quant/experiments/exp002a_universe/universe.py#L1031)
- **根本原因**：
  在 pandas 3 / PyArrow 讀取之 `daily_prices.parquet` 中，`available_at` 之 dtype 為 **`datetime64[us, Asia/Taipei]`**（微秒解析度）。第 696–697 行執行：
  ```python
  px["_avail_ts"] = pd.to_datetime(px["available_at"], utc=True, errors="coerce")
  px["_avail_ns"] = px["_avail_ts"].astype("int64").where(px["_avail_ts"].notna(), -1)
  ```
  對 `datetime64[us, UTC]` 呼叫 `.astype("int64")` 產出的是**微秒整數**（約 `1.72e15`），而非奈秒！然而第 789 行使用：
  ```python
  as_of_ns = int(pd.Timestamp(as_of).tz_convert("UTC").value)
  ```
  `pd.Timestamp.value` 產出的是**奈秒整數**（約 `1.72e18` — 大了整整 **1,000 倍**）。因此所有 `win_slice["_avail_ns"] <= as_of_ns`、`sel_slice["_avail_ns"] <= as_of_ns` 與 `av_s <= as_of_ns` 對任何未來時間戳記（直到西元 50,000 年！）皆恆為 `True`，導致 `daily_prices` 的 `available_at` PIT 守衛完全失效（註：`_resolve_pit_security_master()` 第 334 行改採 `Timestamp <= Timestamp` 比較，故主檔未受此 bug 影響）。
- **重現步驟**：
  ```bash
  ./venv/bin/uv run pytest \
    tests/audit/exp002a/test_exp002a_2_historical_audit.py::test_audit_2a2_001_pit_available_at_microsecond_vs_nanosecond_bypass -v
  ```
- **預期結果**：對 `2024-06-28` 注入一筆 `available_at = 2024-07-05 18:00+08:00` 之 `2330` 遲到價格修訂（`close=1.0, turnover=1.0`）時，`2024-06` 選股（`as_of = 2024-06-28 18:00+08:00`）應完全阻斷該遲到列並維持 `2330` 入選。
- **實際結果**：測試 **FAIL** — 遲到修訂列直接通過 `1720173600000000 <= 1719568800000000000` 並以較大 `_avail_ns` 勝出，將 `2330` 依 `BELOW_MIN_RAW_CLOSE (close=1.00 < 10.00)` 剔出 Top 200！
- **實際影響評估**：
  - 對**已產出**之 `outputs/exp002a_2_historical/` 84 個月快照：**零實質汙染**（經獨立驗證，Stage A `daily_prices.parquet` 4,426,308 列 100% 皆為單一版本且 `available_at` 統一為交易日 `13:30:00+08:00`，且 `date <= selection_date` 切片生效）。
  - 對**選股引擎重用與未來任何修訂／增量管線**：屬致命 PIT 漏洞，一旦存在遲到價格或盤後逾時列即直接前視洩漏。
- **建議修復**：
  於第 696 行明確強制轉換解析度 `px["_avail_ts"] = pd.to_datetime(px["available_at"], utc=True, errors="coerce").dt.as_unit("ns")`（或改用 `pd.Timestamp` / 統一秒或微秒整數），絕不假設 `pd.to_datetime(...).astype("int64")` 恆為奈秒。

---

### `AUDIT-EXP002A2-002`（P1）：`sym_ev_index` 在 PIT 過濾前先以 `_avail_ns DESC` 去重，導致未來修訂抹除歷史上市年資實證

- **程式碼位置**：
  - [universe.py](file:///home/tsshih/mygits/quant/experiments/exp002a_universe/universe.py#L707-L725)（`_avail_ns` 降冪排序）
  - [universe.py](file:///home/tsshih/mygits/quant/experiments/exp002a_universe/universe.py#L759-L774)（`in_scope_dedup_all` 全域提前去重）
  - [universe.py](file:///home/tsshih/mygits/quant/experiments/exp002a_universe/universe.py#L1028-L1037)
- **根本原因**：
  `build_historical_universe()` 先對全表依 `_avail_ns DESC`（較新修訂優先）排序，再於**任何月度 PIT 過濾之前**直接執行 `in_scope_all.drop_duplicates(subset=["symbol", "_date_int"], keep="first")` 建立 `sym_ev_index`。若某檔標的於歷史日期 `d <= sel_date` 既有原始行情（`available_at = d 13:30`），又有較晚抵達的價格修訂（`available_at = future > as_of`），則 `sym_ev_index` 只會保留該未來修訂列的 `available_at`。待計算 `sel_date` 之上市年資時，第 1031 行 `av_s <= as_of_ns` 將該日期整個剔除，**憑空蒸發歷史交易日數**！
- **重現步驟**：
  ```bash
  ./venv/bin/uv run pytest \
    tests/audit/exp002a/test_exp002a_2_historical_audit.py::test_audit_2a2_002_pre_pit_dedup_in_sym_ev_index_corrupts_listing_age -v
  ```
- **預期結果**：即使已將時間戳記正規化為奈秒，對 `6446` 藥華藥 2023 年 200 個歷史日期附加 `available_at = 2024-07-05` 修訂列，不得影響 `2024-06-28` 選股時 `6446` 的連續上市年資實證。
- **實際結果**：測試 **FAIL** — `6446` 之實證交易日數由 `356` 驟降至 `156 < 252`，遭 `INSUFFICIENT_LISTING_HISTORY` 錯誤剔除出 `2024-06` 宇宙！
- **建議修復**：
  `sym_ev_index` 計算某 `(symbol, _date_int)` 的「最早可知存在時間」時，應保留該日期所有合法來源列中的 **最小有效 `available_at`（`min(_avail_ns)`）**（因為一檔股票在某日曾掛牌交易之事實於原始行情抵達時即已知，後續修訂不會使該交易日未曾發生），或於 `av_s <= as_of_ns` 過濾後再行去重。

---

## P2 — 報表統計與不變量瑕疵

### `AUDIT-EXP002A2-003`（P2）：`monthly_universe_summary.csv` 對 `SUSPENDED_IN_LOOKBACK_WINDOW` 雙重計數，破壞互斥合計不變量

- **程式碼位置**：
  - [universe.py](file:///home/tsshih/mygits/quant/experiments/exp002a_universe/universe.py#L1104-L1113)
- **根本原因**：
  ```python
  if liq.exclude_suspended_in_window and susp_days > 0:
      c_suspended_win += 1
      c_insuff_price += 1
  ```
  同一筆 `SUSPENDED_IN_LOOKBACK_WINDOW` 排除同時累加至 `excluded_suspended_in_window` 與 `excluded_insufficient_price_history`，導致 `monthly_universe_summary.csv` 在 **`70 / 84` 個月**中，所有分類欄位加總 `selected_constituents + sum(excluded_*)` 嚴格大於 `total_observed_securities`（差額恰等於 `excluded_suspended_in_window`，最高多出 11 檔）。（註：`universe_exclusions.csv` 明細表並無重複列，僅摘要計數器雙計。）
- **重現步驟**：
  ```bash
  ./venv/bin/uv run pytest \
    tests/audit/exp002a/test_exp002a_2_historical_audit.py::test_audit_2a2_003_coverage_summary_double_counts_suspended_in_window -v
  ```
- **建議修復**：
  移除第 1106 行之 `c_insuff_price += 1`，使 `excluded_suspended_in_window` 與 `excluded_insufficient_price_history` 保持嚴格互斥，恢復 `selected + sum(all excluded_*) == total_observed_securities` 合計守恆。

---

## P3 — 規劃估算與邊界行為提醒

### `AUDIT-EXP002A2-004`（P3）：Stage B 計畫書低估 962 檔實際 TRI 列數 `258,369` 列（`14.9%`），且檔案容量混用十進位 MB 與二進位 MiB

- **影響位置**：
  - [resource_estimate.json](file:///home/tsshih/mygits/quant/outputs/exp002a_2_historical/resource_estimate.json#L56)
  - [EXP002A_2_STAGE_B_PLAN.md](file:///home/tsshih/mygits/quant/docs/experiments/EXP002A_2_STAGE_B_PLAN.md#L51)
  - [EXP002A_2_ACQUISITION.md](file:///home/tsshih/mygits/quant/docs/experiments/EXP002A_2_ACQUISITION.md#L53)
- **具體發現**：
  - 計畫書估算 962 檔（961 成分股 ＋ `0050`）之 `stage_b_union_total_return_rows` 為 **`1,728,915`**（約以 82% 覆蓋率粗估），但直接對本地 Stage A `daily_prices.parquet` 實測該 962 檔之真實列數為 **`1,987,284` 列**（實際平均存續覆蓋率達 `94.1%`，比計畫書多出 **`+258,369` 列 / `+14.9%`**）。
  - 另 `EXP002A_2_ACQUISITION.md` 以十進位記 `665.5 MB`（`665,460,472 / 1e6`），而 `resource_estimate.json` 以二進位 MiB 記 `638.4`（對應欄位名卻為 `*_mb`）。
- **重現步驟**：
  ```bash
  ./venv/bin/uv run pytest \
    tests/audit/exp002a/test_exp002a_2_historical_audit.py::test_audit_2a2_004_stage_b_plan_union_row_count_matches_actual_stage_a_data -v
  ```
- **建議修復**：在啟動 Stage B 前，將 `planner.py` 改由實際 Stage A 篩出之聯集列數計算，並統一使用 `MiB` 或 `MB` 單位標示。

---

### `AUDIT-EXP002A2-005`（P3）：`max_continuity_gap_sessions = 60` 將單一發行人超過 60 日之長期停牌誤切為新掛牌分段

- **影響位置**：[universe.py](file:///home/tsshih/mygits/quant/experiments/exp002a_universe/universe.py#L94,L517)
- **具體發現**：
  實盤驗證發現 4 檔缺乏官方 IPO 日之既有舊股（`3089` 停牌 118 日、`4712` 停牌 121 日、`5259` 停牌 69 日、`6131` 停牌 207 日）在無任何前手下市紀錄的情況下，於復牌後遭 `gaps > 60` 切斷並重計上市年資，導致該 4 檔於復牌後長達 12 個月落入 `UNKNOWN_LISTING_AGE`（貢獻了 70 個 provisional months 中約 40 筆紀錄）。雖經獨立核算此 4 檔流動性皆遠低於 `#200` 門檻（對 Top 200 零影響），但語意上「長期停牌復牌」不等於「代碼重用新發行人」。
- **建議**：在 `security_master` 無 `prior_delisting_dates` 且前後名稱一致之情況下，可提高代碼重用缺口門檻（例如 `>= 250` 交易日，或於 `is_provisional` 診斷中將「長停牌復牌」與「真正欠缺 IPO 日」分開標註）。
