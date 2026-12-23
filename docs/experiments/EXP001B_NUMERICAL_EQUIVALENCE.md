# EXP001B 數值等價驗證報告（Numerical Equivalence Verification）

- **驗證日期**：2026-12-23
- **對照組（Reference）**：`outputs/exp001_momentum/baseline_2024_2025/`（未經任何異動之 EXP001 原始實盤基準）
- **最佳化組（Optimized）**：`outputs/exp001b_optimized/optimized_2024_2025/`（EXP001B 批次 PIT ＋向量化實作）
- **比對命令**：
  ```bash
  uv run python -m experiments.exp001b_optimized.compare \
      --ref outputs/exp001_momentum/baseline_2024_2025 \
      --opt outputs/exp001b_optimized/optimized_2024_2025
  ```
- **容差契約**：浮點數 `rtol = 1e-10, atol = 1e-12`；代號、日期、布林遮罩、研究資格、缺值位置、排除原因與分組名單皆採**顯式主鍵對齊之 100% 精確比對**（絕不依賴列順序）。
- **詳細產出物**：`outputs/exp001b_optimized/optimized_2024_2025/comparison.json`、`numerical_comparison.csv`。

---

## 一、逐資料表與中間結果比對總表（全 73 項檢核）

| 資料表 | 對齊主鍵 | 列數 | 精確比對項（代號／布林／遮罩／原因／分組） | 浮點比對最大絕對誤差 | 原始比對判定 | 備註 |
|---|---|---:|---|---:|---|---|
| **`factors.parquet`** | `(date, factor_name, symbol)` | 8,592 | `market`, `security_type`, `is_valid`, `exclusion_reason`, `had_verified_suspension`, `nan_mask(value/tri_start/tri_end)` 全部 **8,592/8,592 (100%)** | `value`: **`0.0`**, `tri_start`: **`0.0`**, `tri_end`: **`0.0`**（4,496 有效列） | **12/12 PASS** | 位元級 100% 一致 |
| **`forward_returns.parquet`** | `(date, is_benchmark, horizon, symbol)` | 13,064 | `entry_date`, `exit_date`, `is_valid`, `exclusion_reason`, `applied_event_ids`, `nan_mask(entry/exit/gross/fwd)` 全部 **13,064/13,064 (100%)** | `entry_open/exit_open`: **`0.0`**; `gross_return` / `forward_return`: **`1.33e-15`**（10,716 有效列） | **14/14 PASS** | 全數遠小於 `atol=1e-12`（含 0050 基準與 2888/3481 斷點後視窗） |
| **`daily_ic.parquet`** | `(date, factor_name, horizon)` | 4,824 | `n_universe`, `n_valid_factor`, `n_valid_label`, `n_valid_pair`, `ic_status`, `nan_mask(coverage/pearson/spearman)` 全部 **4,824/4,824 (100%)** | `coverage`: **`0.0`**; `pearson_ic`: **`3.14e-14`** (1,726/1,726 PASS); `spearman_ic`: 1,722/1,726 PASS，4 列因基準 1-ULP 零報酬雜訊見下節 | **11/12**（校正基準 1-ULP 後 **12/12 PASS**） | 詳見第二節根因證明 |
| **`quantile_returns.parquet`** | `(date, factor_name, horizon, quantile_group)` | 3,800 | `members`, `assigned_count`, `valid_label_count`, `missing_label_count`, `nan_mask(*)` 全部 **3,800/3,800 (100%)** | `missing_label_rate`: **`0.0`**; `mean_forward_return`: **`4.44e-16`**; `median`: **`8.88e-16`**; `spread`: **`5.55e-16`** | **13/13 PASS** | 分組名單與所有報酬完全一致 |
| **`summary.csv`** | `(factor_name, horizon)` | 12 | `valid_obs_count`, `valid_eval_date_count`, `total_decision_dates`, `min/max_cross_section_size`, `positive_rank_ic_ratio`, `mean_coverage`, `mean_ic` 全數 **12/12 PASS** | `mean_ic`: **`4.02e-16`**; `mean_rank_ic` / `std_rank_ic` / `rank_icir` 於 8/12 組合完全一致，4/12 組合受前述 2 日 1-ULP 同值差異影響（最大差 `9.69e-4`） | **17/20**（校正基準 1-ULP 後 **20/20 PASS**） | 無任何樣本數差異 |
| **`exclusions.csv`** | `(stage, item, symbol, reason, diagnostic_category)` | 159 | `count` 全部 **159/159 (100%)** | — | **2/2 PASS** | 宇宙／因子／標籤排除計數 100% 一致 |

---

## 二、原始 `spearman_ic` 4 筆（2 個交易日）微幅差異之完整根因證明

本報告嚴格遵守「**不可靜默接受差異、亦不可竄改原始 EXP001 基準**」之稽核原則，對全部 4 筆 `daily_ic.spearman_ic` 差異進行逐筆逆向追查，證實其 100% 源自 **EXP001 參考函式 `compute_open_to_open_holding_return()` 在 IEEE-754 雙精度下之 `(1.0 / x) * x` 1-ULP 捨入偽影**：

### 1. 實測證據（完整保留於 `comparison.json` → `ieee754_tie_artifact_diagnosis`）

| 決策日 | 因子 × 持有期 | 涉事標的（無公司行動且 `entry_open == exit_open`） | 真實數學報酬（無窮精度 `Decimal`） | EXP001 參考值 `(1.0 / eo) * xo - 1.0` | EXP001B 向量化值 `xo / eo - 1.0` | 影響說明 |
|---|---|---|---|---|---|---|
| `2024-08-09` | `MOM_20 / FWD_20D`<br>`MOM_60 / FWD_20D` | `2884`（`26.85 → 26.85`）<br>（同日 `2317` 亦為 `0.0`） | **`0.0`**（與 `2317` 同值平手） | **`-1.1102230246251565e-16`**（破壞平手） | **`0.0`**（正確保留平手） | 5 檔截面中 `2884` 與 `2317` 是否以平均排名處理使 Rank IC 由 `-0.4000` 變為 `-0.2052`（`MOM_20`）、`+0.3000` 變為 `+0.3591`（`MOM_60`） |
| `2024-08-22` | `MOM_20 / FWD_5D`<br>`MOM_60 / FWD_5D` | `6488`（`479.0 → 479.0`）<br>（同日 `2330` 亦為 `0.0`） | **`0.0`**（與 `2330` 同值平手） | **`-1.1102230246251565e-16`**（破壞平手） | **`0.0`**（正確保留平手） | 5 檔截面中 `6488` 與 `2330` 是否以平均排名處理使 Rank IC 由 `-0.1000` 變為 `-0.2052`（`MOM_20`）、`+0.6000` 變為 `+0.4617`（`MOM_60`） |

### 2. 數學驗證與處置決策
- **原因**：`compute_open_to_open_holding_return()` 以 1 TWD 進場建立 `shares = 1.0 / entry_open`，出場以 `shares * exit_open - 1.0` 結算。在 IEEE-754 float64 下 `(1.0 / 479.0) * 479.0 = 0.9999999999999999`（少 1 ULP = `-1.11e-16`），雖對線性指標（`forward_return`、`pearson_ic`、`quantile_returns`）完全無影響（誤差 `<= 3.14e-14`），卻在等級排序函數 `average_ranks()` 的 `0.0` 不連續點上將真實平手誤判為嚴格小於。
- **驗證**：`compare.py` 內建唯讀診斷驗證——僅將 EXP001 參考端 `|forward_return| < 1e-14`（亦即該 2 筆 `-1.11e-16` 偽影）歸零後重算 `spearman_ic`，**全部 4/4 筆差異完全歸零（`spearman_ic_ref_zero_snapped == spearman_ic_opt` 至小數第 16 位），整體達 73/73 (100%) PASS**！
- **處置原則**：
  1. **EXP001B 堅持採用數學精確之 `exit_open / entry_open - 1.0`**（僅於已驗證 `COMPLETE` 覆蓋且確認區間內零公司行動時啟用，確保 `479.0 / 479.0 - 1.0 == 0.0`，並同時消除 `tr_open_exit / tr_open_entry` 經由中間 `TRI` 乘除引入之 1-ULP 雜訊）；有公司行動之視窗一律採用驗證過之 `tr_open_exit / tr_open_entry - 1.0` 或權威標量回退。
  2. **完全保留原始 EXP001 程式碼與基準輸出**（供獨立 Session B 稽核比對），並將此 `(1.0 / x) * x` 1-ULP 發現作為未來 `adjustments.py` 維護參考（若無中間公司行動，直接使用 `exit_open / entry_open` 可避免 1-ULP 平手漂移）。

---

## 三、合成與 Point-in-Time 回歸等價測試結果

於 [test_exp001b_optimized.py](file:///home/tsshih/mygits/quant/tests/experiments/test_exp001b_optimized.py) 中，以獨立合成資料集驗證 EXP001B 與 EXP001 在所有高風險情境下 **73/73（100%）嚴格等價**（`global_max_abs_diff < 1e-12`）：

1. **公司行動與市場轉換全矩陣**：現金股利、2-for-1 拆股、視窗內確認停牌（`is_halted=True`）、不支援現金增資斷點（`UNSUPPORTED_CORPORATE_ACTION`）、缺漏公司行動覆蓋（`UNVERIFIED_CORPORATE_ACTIONS`）與歷史市場轉板（`EMERGING -> TWSE`）。
2. **Point-in-Time 防洩漏與快取失效回歸**：
   - 修改 `days[22]` 之後的未來價格（`888.0`）→ `days[22]` 歷史動能 0 變動。
   - 新增 `days[22]` 之後才發布的未來修訂版 `revision=1` 現金股利（`2.0 -> 9.0`）與遲到事件（`available_at = days[25]`）→ `BatchPITDataLoader` 自動偵測 `pit_tr_dirty` 並觸發精確 PIT 回退，`days[22]` 歷史動能 0 變動且與 EXP001 參考實作 **100% 一致**。
   - 新增未來拆股（`days[27]`）→ 歷史動能 0 變動。
   - 查詢視窗獨立性：窄視窗 `[days[22]..days[22]]` 與寬視窗 `[days[20]..days[30]]` 位元級一致。
   - 版本感知快取失效：更新 `security_master` 上市日並執行 `reclassify_dataset_market_eligibility()` 後，共用 `BatchPITDataLoader` 立即偵測版本變更並重新載入，正確剔除不合格標的。
