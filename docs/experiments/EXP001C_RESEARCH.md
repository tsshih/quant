# EXP001C — 橫斷面動能研究方法論修正與整合基線報告

- **實驗名稱**：`EXP001C`（`experiments/exp001c_research/`）
- **實作日期**：2026-12-23
- **執行基準 Run ID**：`consolidated_2024_2025`（輸出目錄：[outputs/exp001c_research/consolidated_2024_2025](file:///home/tsshih/mygits/quant/outputs/exp001c_research/consolidated_2024_2025)）
- **互動式報告**：[report.html](file:///home/tsshih/mygits/quant/outputs/exp001c_research/consolidated_2024_2025/report.html)
- **前置依據**：
  - [EXP001_MOMENTUM.md](file:///home/tsshih/mygits/quant/docs/experiments/EXP001_MOMENTUM.md)（原始研究參考實作）
  - [EXP001B_PERFORMANCE.md](file:///home/tsshih/mygits/quant/docs/experiments/EXP001B_PERFORMANCE.md) & [EXP001B_NUMERICAL_EQUIVALENCE.md](file:///home/tsshih/mygits/quant/docs/experiments/EXP001B_NUMERICAL_EQUIVALENCE.md)（向量化與加速數值基礎）
  - [EXP001_RESEARCH_AUDIT.md](file:///home/tsshih/mygits/quant/docs/audit/EXP001_RESEARCH_AUDIT.md)、[EXP001_RESEARCH_ISSUES.md](file:///home/tsshih/mygits/quant/docs/audit/EXP001_RESEARCH_ISSUES.md)、[EXP001_COMMON_SAMPLE.md](file:///home/tsshih/mygits/quant/docs/audit/EXP001_COMMON_SAMPLE.md)（獨立研究審計證據）

> **核心聲明**：本階段目標為**修正獨立審計揭露之研究方法論缺陷（`EXP001-AUD-001`～`005`、`007`、`008`）與浮點排名一致性**，並以 EXP001B 向量化管線為底層建立可信賴、高速且可重現之整合研究基線。現有本地資料僅含 8 檔普通股與 1 檔 ETF（有效評估集中於 2024 單一年度），**嚴禁據此宣稱市場超額報酬（Alpha）、統計顯著性或投資建議**。

---

## 1. 架構與重用設計（避免第三份重複管線）

EXP001C 嚴格遵守「零重複複製」原則，直接重用 EXP001B 已驗證之數值底層，僅在 `experiments/exp001c_research/` 封裝修正後的方法論層、診斷層與報告層：

- **資料載入與財務計算（100% 重用 EXP001B）**：
  - `BatchPITDataLoader`（單一 DuckDB 連線、5 次 SQL／5 次 Parquet 讀取、強制嚴格研究市場範圍 `TWSE`/`TPEX`、完整保留 `available_at` 與版本指紋）
  - `compute_momentum_vectorized()`（交易日曆對齊 `[T, S]` 矩陣、`MOM_20/60/120` 需 21/61/121 交易日視窗、不前向填補、不跨越不支援公司行動斷鏈）
  - `compute_forward_returns_vectorized()`（向量化 `tr_open_exit / tr_open_entry - 1` 搭配 `compute_open_to_open_holding_return()` 權威標量退回）
- **新增研究方法論核心（[methodology.py](file:///home/tsshih/mygits/quant/experiments/exp001c_research/methodology.py)）**：
  - 七層顯式研究樣本契約 `SampleEligibilityMasks`（`build_sample_eligibility_masks`）
  - 僅作用於排名之零報酬數值正規化 `canonicalize_for_ranking()` / `spearman_corr_canonical()`
  - 原生樣本與共同樣本雙模式 IC（`compute_ic_native_and_common`）
  - 修正後零前視分組報酬、加總恆等式驗證與同步非重疊累積財富（`compute_corrected_quantile_returns`、`compute_synchronized_non_overlapping_wealth`）
  - 評估日精確對齊 `0050` 基準與超額報酬（`compute_benchmark_aligned_comparison`）
  - 交易日曆感知滾動 Rank IC 與連續交易日換手率診斷（`compute_calendar_aware_rolling_ic`、`compute_consistent_diagnostics`）
- **完整保留歷史資產**：原始 `experiments/exp001_momentum/`、`outputs/exp001_momentum/baseline_2024_2025/`、`experiments/exp001b_optimized/`、`outputs/exp001b_optimized/optimized_2024_2025/`、`src/twquant/` 及所有 `tests/audit/*` 均零修改。

---

## 2. 研究樣本契約（Research Sample Contract）

為杜絕任何標籤前視（label look-ahead）與跨圖表口徑漂移，EXP001C 定義七層顯式可重用布林遮罩：

| 層級 | 遮罩名稱 | 決定時點 | 定義與防前視規則 |
|---|---|---|---|
| 1 | `historical_universe_mask` | 決策日 $T$ 收盤後 | 當日於研究範圍（`TWSE`/`TPEX`）掛牌且屬普通股之標的（排除 ETF `0050`） |
| 2 | `decision_factor_eligible_mask[f]` | 決策日 $T$ 收盤後 | 屬歷史宇宙且因子 $f$ 有效、無不支援事件斷鏈（完全不參考未來標籤） |
| 3 | `common_decision_factor_mask` | 決策日 $T$ 收盤後 | 同時滿足全部比較因子有效（$\bigcap_f \text{decision\_factor\_eligible}[f]$），供共同樣本分組歸屬使用 |
| 4 | `forward_label_available_mask[h]` | 事後 $T+1+h$ 開盤後 | 權威開盤對開盤前瞻報酬 $R_{T+1 \to T+1+h}$ 有效（無停牌、無缺價、無不支援事件） |
| 5 | `valid_pair_mask[mode][f, h]` | 事後統計評估 | `native`: `decision_factor_eligible[f] & label[h]`；`common`: `common_decision_factor & label[h]` |
| 6 | `valid_eval_date_mask[mode][f, h]` | 事後統計評估 | 當日有效配對數 $n_{\text{valid\_pair}} \ge \text{min\_cross\_section\_size}\ (5)$ |
| 7 | `valid_quantile_eval_date_mask` / `valid_benchmark_eval_date_mask` | 事後統計評估 | 分組評估需同時滿足 $n_{\text{valid\_pair}} \ge 5$、每組至少 `min_group_realized_count`（預設 1）有效標籤且符合 `min_group_coverage`；基準配對比較另要求當日 `0050` 標籤有效（缺漏基準日僅自基準配對表排除，不影響非基準統計） |

---

## 3. 方法論修正摘要（Issue Resolution Matrix）

| 審計議題 | 嚴重度 | 狀態 | 核心修補實作 | 關鍵驗證結果 |
|---|---|---|---|---|
| `EXP001-AUD-001` | P1 | **FIXED** | 分組歸屬嚴守決策日因子值；事後評估強制 $n_{\text{valid\_pair}} \ge 5$ 與每組有效數門檻 | `MOM_120 / FWD_20D` 價差由誤報 `+3.887%`（71 日）修正為 **`-0.498%`**（29 日），與 Rank IC `-0.0800` 一致 |
| `EXP001-AUD-002` | P1 | **FIXED** | `Q1..QK` 平均報酬、`top_minus_bottom_spread` 與同步非重疊累積財富共用完全相同之 `is_eval_valid` 日期遮罩 | 全部模式／因子／持有期恆等式 $\overline{Q_K - Q_1} = \overline{Q_K} - \overline{Q_1}$ 最大誤差 **`1.56e-17`**；同步累積曲線各組再平衡日期 100% 一致 |
| `EXP001-AUD-003` | P2 | **FIXED** | 實作雙模式 Native & Common Sample（含二因子與三因子交集），共同樣本分組採決策日零前視交集 | 清楚揭露辛普森悖論：共同樣本全四持有期排序完全反轉為 **`MOM_120 > MOM_60 > MOM_20`** |
| `EXP001-AUD-004` | P2 | **FIXED** | 新增 `benchmark_aligned.csv`，逐 `(sample_mode, factor, horizon)` 對齊決策／進場／出場日與評估遮罩計算 `0050` 基準與高低組超額報酬 | `FWD_20D` 全期 `0050 = +2.795%`（371d）vs 對齊後 `MOM_20 = +3.443%`（201d）、`MOM_60 = +3.126%`（149d）、`MOM_120`/共同樣本 = **`-1.910%`**（29d，落差 `-4.71%`） |
| `EXP001-AUD-005` | P2 | **FIXED** | 移除 `n >= 3` 硬編碼，統一以可設定 `diagnostics_min_cross_section_size = 5` 套用於相關矩陣、排名自相關與換手率 | `MOM_60` vs `MOM_120` 相關由 `0.571` 還原為 **`0.8467`**（71 日）；`MOM_60` lag-1 自相關由 `0.9314` 還原為 **`0.9619`**（181 日） |
| `EXP001-AUD-007` | P3 | **FIXED** | 滾動 20 日 Rank IC 先依完整交易日曆 reindex 再滾動（絕不跨空白斷層平滑）；換手率區分連續相鄰交易日與跨斷層跳躍 | `MOM_120` 52 個交易日空白斷層（`2024-08-20 → 2024-11-07`）自每日換手率顯式排除並報告（`69` 連續日、`1` 跨斷層排除、`max_gap=52`） |
| `EXP001-AUD-008` | P3 | **FIXED** | 明確拆分 `median_of_daily_mean_return` 與 `mean_of_daily_median_return`；`exclusions.csv` 納入 `stage="benchmark_label"`（76 筆）；HTML 標題依序為 1–15 | 消除欄位命名歧義、完整收錄 `0050` 分割停牌（36 筆）與邊界排除（40 筆）、HTML `<h2>` 編號連續無跳號 |
| **浮點排名一致性** | P2 | **FIXED** | 實作 `canonicalize_for_ranking(values, zero_eps=1e-12)`：僅在計算 Rank 之前將 $|x| \le 10^{-12}$ 之數值正規化為 `0.0`，**完全保留原始價差與報酬浮點數值** | 消除 EXP001 與 EXP001B 間因 `(1/x)*x = -1.11e-16` 浮點雜訊造成之 4 處 Spearman IC 差異；對小額真實非零報酬（如 `1e-6`）零干擾且具輸入排列不變性 |
| `EXP001-AUD-006` | P2 | **DEFERRED** | 依範圍明列延期至 `EXP002`（多年度擴大股票池回補、不支援事件後 `tri_segment_id` 分段重啟、大截面平衡分組） | 於報告與本文件誠實揭露 2025 年 0 有效日與奇數截面權重不均限制 |

---

## 4. 整合實證結果（2024-01-02 ～ 2025-08-29，9 檔真實資料）

### 4.1 原生樣本摘要（Native Sample，`native_summary.csv`）

所有 12 組 `(factor, horizon)` 之 IC 有效評估日數與分組有效評估日數完全一致（`valid_eval_date_count == valid_quantile_eval_dates`），且均通過 $n_{\text{valid\_pair}} \ge 5$：

| 因子 | 持有期 | 有效日數 | 有效觀測數 | 平均截面 | Mean Pearson IC | Mean Rank IC | Rank ICIR（未年化） | 正 Rank IC 率 | 修正後 Q2−Q1 平均價差 | 有效期間 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `MOM_20` | 1D | 220 | 1,377 | 6.26 | +0.0291 | +0.0037 | +0.0080 | 48.6% | -0.008% | `2024-01-30..2024-12-27` |
| `MOM_20` | 5D | 216 | 1,345 | 6.23 | +0.1098 | +0.1079 | +0.2223 | 57.4% | +0.685% | `2024-01-30..2024-12-23` |
| `MOM_20` | 10D | 211 | 1,305 | 6.18 | +0.1865 | +0.1605 | +0.3195 | 63.5% | +1.648% | `2024-01-30..2024-12-16` |
| `MOM_20` | 20D | 201 | 1,225 | 6.09 | +0.2461 | +0.2392 | +0.4826 | 73.1% | +3.742% | `2024-01-30..2024-12-02` |
| `MOM_60` | 1D | 180 | 1,057 | 5.87 | +0.0348 | +0.0728 | +0.1574 | 55.6% | +0.080% | `2024-04-09..2024-12-27` |
| `MOM_60` | 5D | 176 | 1,025 | 5.82 | +0.1229 | +0.1426 | +0.3034 | 61.9% | +0.540% | `2024-04-09..2024-12-23` |
| `MOM_60` | 10D | 169 | 977 | 5.78 | +0.1890 | +0.1784 | +0.3381 | 65.7% | +1.107% | `2024-04-09..2024-12-16` |
| `MOM_60` | 20D | 149 | 857 | 5.75 | +0.2423 | +0.2115 | +0.3870 | 65.8% | +2.165% | `2024-04-09..2024-12-02` |
| `MOM_120` | 1D | 67 | 365 | 5.45 | -0.0050 | +0.0769 | +0.1574 | 52.2% | -0.012% | `2024-07-04..2024-12-27` |
| `MOM_120` | 5D | 59 | 318 | 5.39 | -0.0028 | +0.0701 | +0.1238 | 55.9% | -0.331% | `2024-07-04..2024-12-23` |
| `MOM_120` | 10D | 49 | 263 | 5.37 | -0.0661 | +0.0124 | +0.0207 | 49.0% | -0.674% | `2024-07-04..2024-12-16` |
| `MOM_120` | 20D | 29 | 153 | 5.28 | -0.0597 | **-0.0800** | -0.1563 | 31.0% | **-0.498%** | `2024-07-04..2024-12-02` |

### 4.2 三因子共同樣本摘要（Common Sample，`common_summary.csv`）

在嚴格對齊同一決策日與標的交集後（`2024-07-04..2024-12-27`，其中 `MOM_20` 與 `MOM_60` 分別損失 153–172 日與 113–120 日覆蓋），**全數四個持有期的因子排序完全反轉為 `MOM_120 > MOM_60 > MOM_20`**：

| 持有期 | 共同日數（觀測數） | 因子 | Mean Pearson IC | Mean Rank IC | Rank ICIR | 正 Rank IC 率 | 零前視共同分組 Q2−Q1 價差 | 覆蓋損失日數 |
|---|---:|---|---:|---:|---:|---:|---:|---:|
| **1D** | 67（365） | `MOM_20` | -0.1150 | **-0.1802** | -0.3718 | 35.8% | -0.613% | 153 |
| **1D** | 67（365） | `MOM_60` | -0.0484 | **+0.0310** | +0.0665 | 50.7% | -0.154% | 113 |
| **1D** | 67（365） | `MOM_120` | -0.0050 | **+0.0769** | +0.1574 | 52.2% | -0.012% | 0 |
| **5D** | 59（318） | `MOM_20` | -0.2282 | **-0.2012** | -0.3901 | 33.9% | -1.515% | 157 |
| **5D** | 59（318） | `MOM_60` | -0.0849 | **-0.0056** | -0.0100 | 45.8% | -0.538% | 117 |
| **5D** | 59（318） | `MOM_120` | -0.0028 | **+0.0701** | +0.1238 | 55.9% | -0.331% | 0 |
| **10D** | 49（263） | `MOM_20` | -0.2054 | **-0.1958** | -0.4390 | 28.6% | -2.544% | 162 |
| **10D** | 49（263） | `MOM_60` | -0.1160 | **-0.0848** | -0.1388 | 42.9% | -1.028% | 120 |
| **10D** | 49（263） | `MOM_120` | -0.0661 | **+0.0124** | +0.0207 | 49.0% | -0.674% | 0 |
| **20D** | 29（153） | `MOM_20` | -0.4975 | **-0.4685** | -1.3070 | 10.3% | -5.500% | 172 |
| **20D** | 29（263→153） | `MOM_60` | -0.1465 | **-0.1764** | -0.3514 | 24.1% | -0.842% | 120 |
| **20D** | 29（153） | `MOM_120` | -0.0597 | **-0.0800** | -0.1563 | 31.0% | -0.498% | 0 |

此外，在較長之**二因子共同樣本**（`MOM_20 ∩ MOM_60`，`2024-04-09..2024-12-27`，149–180 日）下，四個持有期亦全數呈現 `MOM_60 > MOM_20`（`h=1D`: `+0.0728` vs `-0.0250`；`h=5D`: `+0.1426` vs `+0.0724`；`h=10D`: `+0.1784` vs `+0.1382`；`h=20D`: `+0.2115` vs `+0.1565`）。

### 4.3 評估日對齊 `0050` 基準比較（`benchmark_aligned.csv`，重點節錄 `h = 20D`）

全期無條件 `0050` 平均報酬為 `1D: +0.133% (394d)`、`5D: +0.672% (386d)`、`10D: +1.356% (381d)`、`20D: +2.795% (371d)`。對齊各因子實際有效評估日後（2024 年有效日之基準缺漏數均為 `0`）：

| 模式 | 因子 | 持有期 | 對齊日數 | 無條件 `0050` | **對齊後 `0050`** | 高組 Q2 | 低組 Q1 | **Q2 超額報酬** | **Q1 超額報酬** |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Native | `MOM_20` | 20D | 201 | +2.795% | **+3.443%** | +3.467% | -0.275% | +0.024% | -3.718% |
| Native | `MOM_60` | 20D | 149 | +2.795% | **+3.126%** | +2.184% | +0.019% | -0.942% | -3.107% |
| Native | `MOM_120` | 20D | 29 | +2.795% | **-1.910%** | -6.047% | -5.549% | -4.137% | -3.639% |
| Common | `MOM_20` | 20D | 29 | +2.795% | **-1.910%** | -8.789% | -3.289% | -6.879% | -1.379% |
| Common | `MOM_60` | 20D | 29 | +2.795% | **-1.910%** | -6.180% | -5.338% | -4.270% | -3.428% |
| Common | `MOM_120` | 20D | 29 | +2.795% | **-1.910%** | -6.047% | -5.549% | -4.137% | -3.639% |

> **判讀警示**：在共同樣本 `h = 20D` 中，所有因子的 Q2 與 Q1 均顯著跑輸對齊後的 `0050`（`-1.910%`），而原始 EXP001 將 `MOM_120` 與無條件 `0050`（`+2.795%`）比較造成 4.71 個百分點之期間錯位。

### 4.4 一致化因子診斷（`diagnostics_min_cross_section_size = 5`）

1. **因子橫斷面 Spearman 相關矩陣（`n >= 5`）**：
   - `MOM_20` vs `MOM_60` = **`0.5113`**（182 日）
   - `MOM_20` vs `MOM_120` = **`0.1221`**（71 日）
   - `MOM_60` vs `MOM_120` = **`0.8467`**（71 日；修正前 `n >= 3` 為 `0.571`）
2. **因子排名自相關（`n >= 5`）**：
   - `MOM_20`: Lag-1 = `0.8820`（221 對）、Lag-5 = `0.6951`（217 對）
   - `MOM_60`: Lag-1 = `0.9619`（181 對）、Lag-5 = `0.8961`（177 對）
   - `MOM_120`: Lag-1 = `0.9784`（69 對）、Lag-5 = `0.9475`（61 對）
3. **頂層組（Q2）連續交易日換手率（排除跨斷層跳躍）**：
   - `Native MOM_20`: `12.97%`（221 個相鄰交易日，0 次跨斷層排除）
   - `Native MOM_60`: `4.33%`（181 個相鄰交易日，0 次跨斷層排除）
   - `Native MOM_120`: `1.69%`（69 個相鄰交易日，**1 次跨 52 交易日斷層排除**）
   - `Common MOM_20 / MOM_60 / MOM_120`: `20.77% / 5.07% / 1.69%`（皆 69 個相鄰交易日，各排除 1 次 52 日斷層）
4. **分階段排除統計（`exclusions.csv`）**：
   - `universe`: `402`（`EXCLUDED_NON_COMMON_STOCK = 402`，`0050`）
   - `factor`: `4,096`（`INSUFFICIENT_LOOKBACK = 1,437`、`MISSING_ENDPOINT_DATA = 1,404`、`UNSUPPORTED_CORPORATE_ACTION = 1,092`、`INSUFFICIENT_LISTING_HISTORY = 163`）
   - `label`: `2,272`（`MISSING_ENTRY_PRICE = 1,808`、`CALENDAR_BOUNDARY_EXIT = 216`、`MISSING_EXIT_PRICE = 164`、`UNSUPPORTED_CORPORATE_ACTION = 52`、`CALENDAR_BOUNDARY_ENTRY = 24`、`SUSPENDED_ENTRY = 4`、`SUSPENDED_EXIT = 4`）
   - `benchmark_label`: **`76`**（`CALENDAR_BOUNDARY_EXIT = 36`、`MISSING_ENTRY_PRICE = 20`、`MISSING_EXIT_PRICE = 16`、`CALENDAR_BOUNDARY_ENTRY = 4`）

---

## 5. 效能與資源量測（3 次獨立重複）

在與 EXP001／EXP001B 相同之本地 9 檔資料與設定下，執行 `--reps 3`：

| 指標 | EXP001 基線 | EXP001B 最佳化 | **EXP001C 整合基線** | 目標門檻 | 達成 |
|---|---:|---:|---:|---|---|
| 中位端對端牆鐘時間 | `142.66s`（單次 `152.29s`） | `5.80s` | **`4.882s`**（`min 4.826s` / `max 5.644s`） | `< 15s` | **通過（約 29.2x 加速）** |
| CPU 時間（第 3 輪） | — | — | `5.441s` | — | — |
| 峰值常駐記憶體（Peak RSS） | `~319 MB` | `~331 MB` | **`329.86 MB`** | 合理範圍 | 通過 |
| DuckDB 連線／SQL／Parquet 讀取 | `2,412 / 4,824 / —` | `1 / 5 / 5` | **`1 / 5 / 5`** | 批次重用 | 通過 |
| PIT 退回與標量標籤退回 | 全量標量 | `0 / 1,428` | **`0 / 1,428`** | 零回歸 | 通過 |

**單輪各階段耗時拆解（Rep 3，`5.644s`）**：
- `batch_pit_load`: `0.068s`
- `factors_vectorized`: `0.070s`
- `labels_hybrid_vectorized`: `3.590s`（主耗時為含事件／缺價區間之 1,428 筆權威標量退回）
- `methodology_analysis`（原生+共同樣本 IC、分組、基準對齊、診斷）: `1.069s`
- `reconciliation`（vs EXP001 & EXP001B 自動對帳）: `0.063s`
- `artifact_io`: `0.034s`
- `report_html`: `0.720s`

---

## 6. 剩餘限制（`EXP001-AUD-006`，延期至 EXP002）與 EXP002 就緒評估

### 6.1 尚未解決之結構性資料限制（明確延期至 EXP002）
1. **極端小樣本與 2025 年 0 有效日**：本地僅 8 檔普通股，且 `1563`、`2317`、`2888` 截斷於 `2024-12-31`，2025 年僅剩 3 檔低於 `min_cross_section_size = 5`。
2. **不支援公司行動後之 TRI 不可恢復中斷**：`2888`（2024-07-11 現增）與 `3481`（2024-08-26 減資）之後所有觀測永久失效，需於未來引入分段編號（`tri_segment_id`）方能於事件後重新啟算。
3. **奇數截面二組人數不均**：`n = 5` 時 `Q1` 分派 3 檔、`Q2` 分派 2 檔；此屬極小截面之結構現象，將於 EXP002 擴大普通股宇宙後自然緩解。
4. **重疊視窗統計推論**：`FWD_5D/10D/20D` 每日 IC 具高度時間序列自相關（如 `MOM_120 h=20` 29 日僅相當約 `1.45` 個非重疊視窗），本階段不宣告顯著性或 p-value。

### 6.2 EXP002 就緒判定：**GO（有條件）**
- **方法論與數值引擎**：全部 P1/P2/P3 審計缺陷（`AUD-001..005, 007, 008`）與浮點排名一致性均已修復並通過獨立回歸測試，端對端執行時間僅 **4.88 秒**（29.2x 加速），具備直接承接擴大宇宙之能力。
- **進入 EXP002 之必要前提**：需先完成多年度、一致起迄日期、較大截面（建議 $\ge 50$～$100$ 檔以上含歷史下市股）之真實台股普通股與公司行動覆蓋回補，方能進行具統計意義之因子研究。
