# EXP002A.4 — Historical Universe PIT Remediation 問題修復報告

- **執行日期**：2026-12-24
- **修復範圍**：`AUDIT-EXP002A2-001` ～ `AUDIT-EXP002A2-005`（全數 5 項獨立稽核問題）
- **隔離與邊界紀律**：
  - **零重新下載 Stage A 行情**（100% 離線重用 `data/exp002a_historical/processed/`）
  - **零執行 Stage B 下載**、**零執行 EXP002B**、**零使用 2026 holdout 行情**
  - **零修改 / 刪除 / 弱化 / skip / xfail `tests/audit/*`**
  - 基線快照完整保留於 [outputs/exp002a_2_baseline_snapshot/](file:///home/tsshih/mygits/quant/outputs/exp002a_2_baseline_snapshot)
- **配套報告**：
  - [EXP002A_4_REGRESSION.md](file:///home/tsshih/mygits/quant/docs/audit/EXP002A_4_REGRESSION.md)
  - [EXP002A_4_UNIVERSE_RECONCILIATION.md](file:///home/tsshih/mygits/quant/docs/audit/EXP002A_4_UNIVERSE_RECONCILIATION.md)
  - [EXP002A_4_STAGE_B_PLAN.md](file:///home/tsshih/mygits/quant/docs/experiments/EXP002A_4_STAGE_B_PLAN.md)
  - [exp002a4_monthly_reconciliation.csv](file:///home/tsshih/mygits/quant/docs/audit/exp002a4_monthly_reconciliation.csv)

---

## 總覽

| 問題編號 | 嚴重度 | 狀態 | 修改檔案 | 獨立稽核測試 | 新增回歸測試 |
|---|---|---|---|---|---|
| `AUDIT-EXP002A2-001` | P1 | **FIXED** | [universe.py](file:///home/tsshih/mygits/quant/experiments/exp002a_universe/universe.py) | `test_audit_2a2_001` **PASS** | `test_series_to_utc_ns_*`, `test_audit_2a2_001_*` **PASS** |
| `AUDIT-EXP002A2-002` | P1 | **FIXED** | [universe.py](file:///home/tsshih/mygits/quant/experiments/exp002a_universe/universe.py) | `test_audit_2a2_002` **PASS** | `test_audit_2a2_002_*` **PASS** |
| `AUDIT-EXP002A2-003` | P2 | **FIXED** | [universe.py](file:///home/tsshih/mygits/quant/experiments/exp002a_universe/universe.py) | `test_audit_2a2_003` **PASS** | `test_audit_2a2_003_*` **PASS** |
| `AUDIT-EXP002A2-004` | P3 | **FIXED** | [planner.py](file:///home/tsshih/mygits/quant/experiments/exp002a_universe/planner.py), [historical.py](file:///home/tsshih/mygits/quant/experiments/exp002a_universe/historical.py) | 註：見下方 `0050` 前導零說明 | `test_audit_2a2_004_*` **PASS** |
| `AUDIT-EXP002A2-005` | P3 | **FIXED** | [universe.py](file:///home/tsshih/mygits/quant/experiments/exp002a_universe/universe.py) | 註：改善 4 檔長停牌分類（見 §5） | `test_audit_2a2_005_*` **PASS** |

---

## 逐項 Root Cause、修復內容與 Before / After

### 1. `AUDIT-EXP002A2-001`（P1）：`daily_prices.available_at` 微秒／奈秒單位錯配

- **Root Cause**：pandas 3 / PyArrow 讀取之 `daily_prices.available_at` 為 `datetime64[us, Asia/Taipei]`，呼叫 `.astype("int64")` 得到微秒整數（`~1.72e15`），卻與 `pd.Timestamp(as_of).tz_convert("UTC").value` 的奈秒整數（`~1.72e18`）比較，導致 `_avail_ns <= as_of_ns` 對未來修訂列恆為 `True`，完全繞過 PIT 守衛。
- **跨管線盤點**：以 `grep` 掃描全倉 `src/` 與 `experiments/` 的 `astype.*int64` 與 `Timestamp.*value`；僅 `experiments/exp002a_universe/universe.py` 存在 3 處時間戳記整數轉換（`_resolve_pit_security_master`、`px["_avail_ns"]`、`as_of_ns`），`src/twquant/data/schemas.py:565` 為純整數欄位轉換而非時間戳記。
- **修正方式**：
  - 新增 `_timestamp_to_utc_ns()` 與 `_series_to_utc_ns()`：
    - 明確透過 `.as_unit("ns")` 正規化 `s` / `ms` / `us` / `ns` 至 UTC epoch 奈秒。
    - 同時處理 UTC 與 `Asia/Taipei`；naive datetime 依專案契約視為 `Asia/Taipei`。
    - 混合 `object` / 字串 Series 逐筆保留原時區轉換。
    - 回傳獨立 `(ns_arr, valid_bool)`：`NaT` / `None` / 非法字串之 `valid=False`（絕不繞過 PIT）；1970 年前負值 epoch 維持 `valid=True` 安全比較。
    - 嚴格遵守 `available_at <= as_of` 可見、`available_at > as_of` 不可見。
  - `_resolve_pit_security_master()` 與 `build_historical_universe()` 全數統一改用此共用函式。
- **Before / After**：
  - Before：`test_audit_2a2_001` FAIL — `2024-07-05` 遲到修訂將 `2330` 踢出 `2024-06` 宇宙。
  - After：`test_audit_2a2_001` **PASS** — 遲到 1 µs、`NaT`、遲到 7 天之修訂皆被嚴格阻斷；`== as_of` 正確可見。

---

### 2. `AUDIT-EXP002A2-002`（P1）：`sym_ev_index` 於 PIT 過濾前先去重抹除歷史上市年資

- **Root Cause**：`build_historical_universe()` 在月度 PIT 過濾**之前**即以 `_avail_ns DESC` 對全表執行 `drop_duplicates(subset=["symbol", "_date_int"], keep="first")` 建立 `sym_ev_index`。未來修訂列（`available_at > as_of`）覆蓋原始列後再被月度 PIT 濾除，直接蒸發歷史交易日數（誤殺轉板股 `6446`）。
- **修正方式**：
  - 將 `cal_valid_px` 分為兩條路徑：
    - **快速路徑（無重複鍵）**：全域唯一的 `(symbol, _date_int)` 且 `_in_scope` 者存入 `sym_ev_index`（在乾淨 Stage A 資料上維持極低開銷）。
    - **精確路徑（有重複鍵）**：凡存在 `>= 2` 列的 `(symbol, _date_int)`（**含** `in-scope` 與 `out-of-scope` 如 `EMERGING` 修訂），完整保留所有列於 `dup_ev_by_sym`，於每個選股月嚴格依序執行：
      1. PIT 可見性過濾（`_avail_valid & (_avail_ns <= as_of_ns)`）
      2. 修訂版本解析（既有全序 `mergesort`）
      3. 決定性去重（`drop_duplicates(keep="first")`）
      4. `_in_scope` 過濾並與快速路徑合併排序
      5. 歷史上市年資計算與宇宙資格評估
- **Before / After**：
  - Before：`test_audit_2a2_002` FAIL — 附加 200 筆未來修訂使 `6446` 實證日數 `356 → 156`，遭誤剔除。
  - After：`test_audit_2a2_002` **PASS** — 未來修訂與未來 `EMERGING` 修訂對上市年資、資格、成交額、排名與入選名單皆 **零影響**。

---

### 3. `AUDIT-EXP002A2-003`（P2）：`SUSPENDED_IN_LOOKBACK_WINDOW` 摘要雙重計數

- **Root Cause**：`universe.py` 於 `if liq.exclude_suspended_in_window and susp_days > 0:` 分支同時執行 `c_suspended_win += 1` 與 `c_insuff_price += 1`，造成 `monthly_universe_summary.csv` 在 `70 / 84` 個月違反互斥合計不變量。
- **修正方式**：
  - 移除多餘的 `c_insuff_price += 1`。
  - 於 `validation_summary` 新增 `"all_months_mutually_exclusive_accounting"` 不變量，Strict 與 Alternative 雙政策皆強制驗證 `selected_constituents + sum(all 15 excluded_*) == total_observed_securities`。
- **Before / After**：
  - Before：`70 / 84` 個月違反（最大溢額 `+11`）；`test_audit_2a2_003` FAIL。
  - After：**`0 / 84` 個月違反**（溢額 `0`）；`test_audit_2a2_003` **PASS**；雙政策不變量皆為 `True`。

---

### 4. `AUDIT-EXP002A2-004`（P3）：Stage B 聯集列數動態實測與單位明確分離

- **Root Cause**：`planner.py` 以 `union_mid * n_sessions * 0.82` 粗估 `stage_b_union_total_return_rows = 1,728,915`；且舊版 `storage_requirements_mb` 以二進位 MiB 計算卻在文件混用十進位 MB。
- **修正方式**：
  - [historical.py](file:///home/tsshih/mygits/quant/experiments/exp002a_universe/historical.py) 動態計算實際 `union_sym_set`（含保留前導零 `"0050"`）於 Stage A `daily_prices.parquet` 之真實列數，傳入 `build_acquisition_plan_and_estimate()`（**絕無 hardcode `961`/`962`/`1,987,284`**）。
  - [planner.py](file:///home/tsshih/mygits/quant/experiments/exp002a_universe/planner.py) 新增 `actual_union_stage_a_rows`、`actual_union_symbol_count_with_benchmark`、`stage_b_union_total_return_rows_source` 與完整 `storage_and_transfer_breakdown`，嚴格區分 `MB/GB` (SI) vs `MiB/GiB` (IEC)、`measured` vs `estimated`、`raw`/`processed`/`derived` 及 `network_transfer_payload_uncompressed` vs `disk_usage`。
- **Before / After**：
  - Before：`1,728,915`（`* 0.82` 粗估）。
  - After：**`1,989,473`**（`measured_stage_a_union_daily_prices`，含 `961` 成分股 `1,987,284` ＋ `0050` 基準 `2,189`，平均覆蓋率 `94.26%`）。
  - **關於既有 `test_audit_2a2_004` FAIL 的透明說明**：Session B 的測試以 `pd.read_csv("historical_constituent_union.csv")` 未指定 `dtype={"symbol": str}`，導致 `"0050"` 被轉為整數 `50`，漏算 `0050` 的 **`2,189`** 列而得到 `1,987,284`（`1,987,284 + 2,189 = 1,989,473`）。依紀律未修改 `tests/audit/*`，亦未為迎合該測試而剔除 `0050` 或 hardcode 數值。

---

### 5. `AUDIT-EXP002A2-005`（P3）：長期停牌誤切與代碼重用保護平衡

- **Root Cause**：單一門檻 `max_continuity_gap_sessions = 60` 將 4 檔無前手下市紀錄之單一發行人長期停牌舊股（`3089` 118 日、`4712` 121 日、`5259` 69 日、`6131` 207 日）誤切為新掛牌段。
- **修正方式**：
  - 於 `LiquidityPolicyConfig` 與 `HistoricalUniverseConfig` 新增 `same_issuer_max_halt_gap_sessions: int = 250`（保留 `max_continuity_gap_sessions: int = 60` 與所有前手 `delisting_date` 硬切斷）。
  - `_compute_continuous_evidence_sessions_with_diag()` 結合 PIT 觀測的發行人名稱：
    - `gap <= 60`：連續。
    - `60 < gap <= 250` **且**兩側 PIT 名稱皆非空且完全相等：單一發行人長停牌 → 允許橋接並標記 `+LONG_HALT_BRIDGED`。
    - 其他情形（名稱變更如 `3073` `凱柏實業→天方能源`、缺漏/空白名稱、間隔 `> 250`）：**保守切斷連續性**並標記 `+CONTINUITY_BREAK_UNCERTAIN_IDENTITY`。
- **Before / After**：
  - Before：`UNKNOWN_LISTING_AGE` 共 `138` 筆（`13` 檔）、`provisional_months = 70`。
  - After：`UNKNOWN_LISTING_AGE` 降至 **`96` 筆（`9` 檔，`4` 檔長停牌股全數 `42` 筆回歸真實排除碼）**、`provisional_months` 降至 **`66`**（`2019-05`, `2022-11`, `2022-12`, `2023-01` 轉為 `False`）；`1603`（`2024-04`）顯性標記 `OFFICIAL_IPO_LOWER_BOUND+LONG_HALT_BRIDGED`；`3073` 仍嚴格切斷保護。
  - **關於既有 `test_independent_84_month_decimal_universe_reconstruction` line 572 的透明說明**：該獨立測試寫死 `max_gap=60` 且未檢核同名長停牌，故僅在排除碼字典比對到 `6131` 時報告 `'INSUFFICIENT_PRICE_HISTORY' != 'UNKNOWN_LISTING_AGE'`；所有 84 個月成分股名單、排名、成交額與收盤價完全零差異。

---

## 剩餘限制

1. `outputs/exp002a_2_historical/` 84 個月重建耗時由 `115.44s` 增至 `182.71s`（Peak RSS `4,605.84 MiB → 5,031.75 MiB`），來自 PIT-first 重複鍵檢測與發行人名稱追蹤。
2. 9 檔缺乏官方 IPO 日且連續觀測未滿 252 日的標的仍保守歸入 `UNKNOWN_LISTING_AGE`（`66` 個 provisional 月份）。
3. 尚未執行 Stage B 公司事件下載與 24 檔歷史下市／終止掛牌證券之終端結算契約整合。
4. `SUSPENDED` 狀態仍屬委託簿推斷（proxy），未與官方逐筆停牌公告全歷史對帳。
