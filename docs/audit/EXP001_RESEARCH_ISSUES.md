# EXP001 動能因子研究 — 審計問題清單（P0–P3）

- **嚴重度分級定義**：
  - `P0`：財務或統計計算損毀（Financial or statistical corruption）
  - `P1`：重大研究正確性問題（Major research correctness issue）
  - `P2`：方法論限制（Methodological limitation）
  - `P3`：輕微報告或診斷問題（Minor reporting issue）

## 問題總覽表

| 編號 | 嚴重度 | 問題標題 | 影響位置 | 驗證測試 |
|---|---|---|---|---|
| — | **P0 (0 項)** | **無 P0 財務或統計計算損毀**（全量因子、標籤、每日 IC 與獨立 50 位 Decimal 重建誤差 `<= 2.40e-15`） | — | `tests/audit/exp001/` |
| `EXP001-AUD-001` | **P1** | 分組報酬與多空價差未套用實現截面門檻，導致嚴重標籤缺漏失真與 `MOM_120 h=20` 符號翻轉 | `analysis.py#L404-L546` | `test_audit_001_*` |
| `EXP001-AUD-002` | **P1** | 分組平均報酬與非重疊累積財富曲線未強制跨組觀測日期一致，破壞多空價差加總恆等式 | `analysis.py#L461-L545` | `test_audit_002_*` |
| `EXP001-AUD-003` | **P2** | 跨因子原生樣本涵蓋期間不對等造成辛普森悖論，共同樣本下因子排序於全持有期完全反轉 | `analysis.py`、`EXP001_MOMENTUM.md` | `test_audit_003_*` |
| `EXP001-AUD-004` | **P2** | 獨立基準 `0050` 報酬以全期（2024–2025）計算，未對齊各因子實際評估日期 | `analysis.py#L935-L957` | `test_audit_004_*` |
| `EXP001-AUD-005` | **P2** | 因子相關矩陣與排名自相關硬編碼截面門檻 `n >= 3`，混入被排除之 2025 年樣本 | `analysis.py#L601,L633` | `test_audit_005_*` |
| `EXP001-AUD-006` | **P2** | 9 檔資料集結構性覆蓋限制（2025 年 0 有效日、年底下載截斷不對稱、事件後 TRI 斷鏈、奇數截面 Q1/Q2 權重不均） | `./data`、`analysis.py#L114` | `EXP001_COMMON_SAMPLE.md` |
| `EXP001-AUD-007` | **P3** | 20 日滾動 Rank IC 圖表與頂層組每日換手率橫跨數月空白斷層（52 日／73 日） | `report.py#L158`、`analysis.py#L656-L672` | `test_audit_007_*` |
| `EXP001-AUD-008` | **P3** | 分組摘要 `median_forward_return` 欄位語義與相鄰中位數欄位不一致、`exclusions.csv` 漏列 `0050` 基準排除與 HTML 標題跳號 | `analysis.py#L480,L847`、`report.py#L397` | `test_audit_005/007_*` |

---

## P1 — 重大研究正確性問題

### `EXP001-AUD-001`（P1）：分組報酬與多空價差未套用實現截面門檻，導致 `MOM_120 h=20` 價差符號翻轉

- **程式碼位置**：
  - [analysis.py](file:///home/tsshih/mygits/quant/experiments/exp001_momentum/analysis.py#L404-L493)（`compute_quantile_returns`）
  - [analysis.py](file:///home/tsshih/mygits/quant/experiments/exp001_momentum/analysis.py#L498-L546)（`compute_non_overlapping_cumulative_returns`）
- **根本原因**：
  `compute_quantile_returns()` 在 Step 1 僅依據決策日有效因子數 `>= min_cross_section_size (5)` 鎖定分組歸屬（此步維持零前視，設計正確）；但在 Step 2 計算實現前瞻報酬與摘要統計時，只要 Q1 與 Q2 各有 `>= 1` 檔有效標籤，即將該日計入 `mean_forward_return`、`mean_top_minus_bottom_spread` 與非重疊累積財富，**未檢查該日實現有效配對總數 `n_valid_pair` 是否滿足 `min_cross_section_size`**。
- **重現步驟與實際數據**：
  檢視 `outputs/exp001_momentum/baseline_2024_2025/quantile_returns.parquet`（自動化測試：`test_audit_001_quantile_subthreshold_dropout_flips_mom120_h20_spread`）：
  - `MOM_120 / FWD_20D` 共有 `71` 個分組日，其中僅 **`29` 日**滿足 `n_valid_pair >= 5`（與 `summary.csv` 之 `valid_eval_date_count = 29` 一致），其餘 **`42` 日（59.2%）**實際總有效標籤數僅為 `3` 檔（21 日）或 `4` 檔（21 日）。
  - 在這 71 日中，Q1 有高達 **`33` 日（46.5%）僅剩 1 檔標的（`6488`）**有效，原因為 `1701` 下市、`3481` 減資、`1563`/`2317` 年底資料截斷集中落在 Q1（Q1 缺漏率 `36.24%` vs Q2 `5.29%`）。
- **預期結果 vs 實際結果**：
  - **在符合截面門檻的 29 日（`n_valid_pair >= 5`）**：`Q1 = -5.549%`、`Q2 = -6.047%`、**`Q2 - Q1 = -0.498%`**，與同組 29 日之負向 Mean Rank IC（`-0.0800`）完全一致。
  - **在 42 個截面不足日（`n_valid_pair < 5`）**：`Q1 = -5.636%`、`Q2 = +1.279%`、**`Q2 - Q1 = +6.915%`**（其中 33 個 Q1 單檔日價差更高達 `+7.627%`）。
  - **EXP001 實際報告結果**：將兩者混合平均，報告 `MOM_120 h=20` 價差為 **`+3.887%`（71 日）**，符號完全翻轉，使研究人員誤判 `MOM_120` 具備顯著正向多空收益。同樣的向上偏誤亦出現在 `MOM_60 h=20`（`+2.165%` 膨脹至 `+2.598%`）與 `MOM_20 h=20`（`+3.742%` 膨脹至 `+4.005%`），且 `MOM_120 h=20` 非重疊累積曲線 4 步中即有 2 步為 `n < 5`。
- **研究影響**：
  直接破壞 Rank IC 與分組多空價差之間的方法論一致性，嚴重扭曲長持有期之分組績效判讀。
- **建議修補**：
  1. 維持 Step 1 分組歸屬**完全只依決策日因子值**（嚴守零標籤前視）。
  2. 於 Step 2 實現評估層級，增設與 IC 一致之實現評估有效門檻（例如 `n_valid_pair >= min_cross_section_size` 且每組至少保有 `>= min_group_realized_count` 檔或低於最高缺漏率上限），於主摘要表與非重疊累積財富曲線僅納入合格評估日，並另列全部分派日（含缺漏診斷）作透明對照。

---

### `EXP001-AUD-002`（P1）：分組摘要與非重疊累積財富未強制跨組觀測日期一致

- **程式碼位置**：
  - [analysis.py](file:///home/tsshih/mygits/quant/experiments/exp001_momentum/analysis.py#L461-L492)（`quantile_summary_df`）
  - [analysis.py](file:///home/tsshih/mygits/quant/experiments/exp001_momentum/analysis.py#L525-L545)（`compute_non_overlapping_cumulative_returns`）
- **根本原因**：
  - `quantile_summary_df` 對每個分組 `g` 分別計算 `valid_means = sub_g["mean_forward_return"].dropna()` 後取 `.mean()`，未限定於「所有組（或至少 `Q1` 與 `Q_K`）皆具非空實現報酬之共同日期」。
  - `compute_non_overlapping_cumulative_returns()` 先依所有 `daily_quantile_df` 日期挑選再平衡日，再於各組迴圈中獨立執行 `if not np.isfinite(ret): continue`，使不同組別在單組全缺漏日上複利不同日期集合。
- **重現步驟**：
  執行自動化審計測試 `test_audit_002_quantile_summary_and_cumulative_curve_date_misalignment`（2 個交易日 `d1, d2`、5 檔標的分為 `Q1(3檔)` / `Q2(2檔)`）：
  - `d1`：Q1 全數 3 檔標籤缺漏（`NaN`），Q2 平均報酬 `+20%`。
  - `d2`：Q1 平均報酬 `+10%`，Q2 平均報酬 `0%`（真實同日價差 `-10%`）。
- **預期結果 vs 實際結果**：
  - **預期結果**：在同日對齊比較（`d2`）下，`Q1 = +10%`、`Q2 = 0%`、`Q2 - Q1 = -10%`；累積財富曲線各組應僅比較相同再平衡日（或統一處理空倉報酬為 0%）。
  - **實際結果**：`quantile_summary_df` 回報 `Q1 = +10.0% (valid_dates=1)`、`Q2 = +10.0% (valid_dates=2)`、`mean_top_minus_bottom_spread = -10.0% (valid_spread_dates=1)`，直接違反 `Mean(Q2) - Mean(Q1) = Mean(Q2 - Q1)`（`0% != -10%`）；且 `compute_non_overlapping_cumulative_returns()` 讓 Q2 複利 2 期（`1.20`）、Q1 僅複利 1 期（`1.10`）。
- **研究影響**：
  雖本次 8 檔 2 分組基線中恰好未出現單組全數缺漏日，但一旦擴展至 `n_groups = 3` 或 `5`、或擴大股票池遇停牌／下市集中事件，將立即靜默扭曲分組報酬比較與累積財富曲線。
- **建議修補**：
  1. 在 `quantile_summary_df` 中，先以跨組共同有效日期遮罩（所有組 `Q1..Q_K` 皆非空，或明確標註 `matched_spread_dates` 遮罩）對齊後再計算各組平均報酬，確保 `Mean(Q_K) - Mean(Q1) == Mean(Q_K - Q1)` 嚴格成立。
  2. 在 `compute_non_overlapping_cumulative_returns()` 中，僅納入所有分組皆具合法報酬（且符合截面門檻）之再平衡日，確保所有分組累積曲線具完全相同的再平衡時間軸。

---

## P2 — 方法論限制

### `EXP001-AUD-003`（P2）：原生樣本涵蓋期間不對等引發辛普森悖論，共同樣本完全反轉因子排序

- **影響位置**：[analysis.py](file:///home/tsshih/mygits/quant/experiments/exp001_momentum/analysis.py#L243-L315)、[EXP001_MOMENTUM.md](file:///home/tsshih/mygits/quant/docs/experiments/EXP001_MOMENTUM.md) §4.1
- **現象與證據**（詳見 [EXP001_COMMON_SAMPLE.md](file:///home/tsshih/mygits/quant/docs/audit/EXP001_COMMON_SAMPLE.md) 與 `test_audit_003_*`）：
  - 原生樣本中，`MOM_20`（`N=201–220`，自 `2024-01-30` 起）涵蓋 2024H1 強勁多頭趨勢，因此 `h=20D` 呈現 `MOM_20 (+0.2383) > MOM_60 (+0.2111) > MOM_120 (-0.0800)`。
  - 改採**三因子完全相同標的與日期之共同樣本**（`N = 67 / 59 / 49 / 29`）後，全部四個持有期排序皆完全反轉為 **`MOM_120 > MOM_60 > MOM_20`**（`h=20D`：`-0.0800 > -0.1764 > -0.4685`；`h=1D`：`+0.0769 > +0.0310 > -0.1802`）。
  - 即便僅對齊 `MOM_20` 與 `MOM_60` 之**二因子共同樣本**（`N = 149–180`，自 `2024-04-09` 起），亦在全數四個持有期呈現 **`MOM_60 > MOM_20`**（`h=20D`：`+0.2111` vs `+0.1552`）。
- **建議修補**：
  於 `analysis.py` 與研究報告中新增強制性的「共同樣本對照摘要表（Common-Sample IC & Quantile Summary）」，禁止在缺乏共同樣本對照下跨不同回看視窗直接比較原生 IC 優劣。

---

### `EXP001-AUD-004`（P2）：獨立基準 `0050` 未對齊因子評估交易日

- **影響位置**：[analysis.py](file:///home/tsshih/mygits/quant/experiments/exp001_momentum/analysis.py#L935-L957)、[report.py](file:///home/tsshih/mygits/quant/experiments/exp001_momentum/report.py#L384-L387)
- **現象與證據**（`test_audit_004_*`）：
  - 報告呈現的 `0050` 基準 `FWD_20D` 平均報酬為 **`+2.795%`**（371 日，橫跨 2024–2025 全期）。
  - 但實際對齊各因子有效評估日後：`MOM_20` 評估日（201 日）對應 `0050` 為 **`+3.443%`**、`MOM_60`（149 日）為 **`+3.126%`**，而 `MOM_120`（29 日）更僅為 **`-1.910%`**（落差高達 **4.71 個百分點**）。
- **建議修補**：
  除保留全期 `0050` 參考外，應針對每個 `(factor_name, horizon)` 與共同樣本區間輸出**日期精確對齊之基準平均／中位報酬**。

---

### `EXP001-AUD-005`（P2）：因子相關矩陣與排名自相關硬編碼門檻 `n >= 3`，混入被排除之 2025 年樣本

- **影響位置**：[analysis.py](file:///home/tsshih/mygits/quant/experiments/exp001_momentum/analysis.py#L601)（相關矩陣）、[analysis.py](file:///home/tsshih/mygits/quant/experiments/exp001_momentum/analysis.py#L633)（排名自相關）
- **現象與證據**（`test_audit_005_*`）：
  - 兩項診斷皆硬編碼 `>= 3` 而非採用設定之 `min_cross_section_size = 5`，使 2025 年全數 160 個 `n = 3` 交易日（以及 2024 年 51 個 `n = 4` 日）混入相關性統計。
  - `MOM_60` vs `MOM_120` 相關在有效截面（`n >= 5`, `N = 71`）實為 **`0.847`**，但因混入 211 個被排除日，報告值被稀釋至 **`0.571`**（差異 `0.276`）；`MOM_20` vs `MOM_60` 由 `0.181` 變為 `0.304`；`MOM_60` lag-1 自相關由 `0.9619`（`N=181`）變為 `0.9314`（`N=341`）。
- **建議修補**：
  將 `min_cross_section_size` 傳入 `compute_factor_diagnostics()` 並作為相關性與自相關之預設門檻（或並列呈現「全可得樣本」與「有效評估截面」兩組數據）。

---

### `EXP001-AUD-006`（P2）：現有 9 檔資料集之結構性樣本限制與奇數截面分組不對稱

- **影響位置**：`./data` 本地資料覆蓋範圍、[analysis.py](file:///home/tsshih/mygits/quant/experiments/exp001_momentum/analysis.py#L114)
- **現象與證據**：
  1. **極端小截面與 2025 年全滅**：僅 8 檔普通股；`1563`、`2317`、`2888` 價格資料截斷於 `2024-12-31`，`1701` 下市、`3481` 減資後 TRI 中斷，使 2025 年僅剩 3 檔有效（`2330`/`2884`/`6488`），導致 2025 年有效 IC 評估日全數為 **0**。
  2. **不支援事件後 TRI 無法分段恢復**（承襲 `AUDIT-1.2B-012`）：`2888` 自 `2024-07-11` 起、`3481` 自 `2024-08-26` 起全數標記無效，使 `MOM_120 h=20` 僅餘 `29` 日（約 `1.45` 個非重疊視窗）。
  3. **奇數截面分組權重系統性偏向 Q1**：`floor((rank - 1) * n_groups / n) + 1` 在 `n = 5` 時固定將 3 檔（60%）歸入 Q1、2 檔（40%）歸入 Q2；`n = 7` 時固定將 4 檔（57.1%）歸入 Q1、3 檔（42.9%）歸入 Q2（例如 `MOM_20` Q1 累計 794 筆 vs Q2 598 筆），造成 Q2 投資組合集中度與變異數系統性高於 Q1。
  4. **基準分割事件推算狀態**：`0050` `2025-06-18` 分割為 `INFERRED_FROM_REFERENCE_PRICE`（影響 20 筆基準標籤），數值正確但應於報告明列。
- **建議修補**：
  於擴大動能研究階段前完成多年度一致區間之大樣本普通股回補，並實作 `tri_segment_id` 以安全恢復不支援事件後新區段之動能視窗。

---

## P3 — 輕微報告與診斷問題

### `EXP001-AUD-007`（P3）：滾動 20 日 Rank IC 與頂層組換手率橫跨多月空白斷層

- **影響位置**：[report.py](file:///home/tsshih/mygits/quant/experiments/exp001_momentum/report.py#L158)、[analysis.py](file:///home/tsshih/mygits/quant/experiments/exp001_momentum/analysis.py#L656-L672)
- **現象與證據**（`test_audit_007_*`）：
  - `MOM_120` 頂層分組日於 `2024-08-20 → 2024-11-07` 中斷 **52 個交易日**，`top_group_turnover_df` 仍將該次跨越兩個半月的跳躍計入 `transitions = 70` 之「每日換手率」。
  - `MOM_120 h=20` 有效 IC 日於 `2024-07-18 → 2024-11-07` 中斷 **73 個交易日**，`report.py` 在篩選 `ic_status == "VALID"` 後直接執行 `.rolling(20, min_periods=5)`，使 11 月滾動 IC 混雜 7 月數據且折線橫跨近 4 個月空白。
- **建議修補**：
  滾動 IC 應先依完整交易日曆 reindex（保留 `NaN` 斷點）再做時間視窗滾動，並將換手率限制在相鄰交易日（`cal_idx[t] - cal_idx[t-1] == 1`）。

---

### `EXP001-AUD-008`（P3）：分組摘要欄位語義不一致、基準排除未入表與 HTML 標題跳號

- **影響位置**：[analysis.py](file:///home/tsshih/mygits/quant/experiments/exp001_momentum/analysis.py#L480-L486)、[analysis.py](file:///home/tsshih/mygits/quant/experiments/exp001_momentum/analysis.py#L847-L853)、[report.py](file:///home/tsshih/mygits/quant/experiments/exp001_momentum/report.py#L397-L443)
- **現象與證據**（`test_audit_005_*`、`test_audit_007_*`）：
  1. 在 HTML Table 4 中，`median_forward_return` 實為 `valid_meds.mean()`（每日組內中位數之時間平均，如 `MOM_20 h=20 Q1` 為 `-1.72%`），而相鄰之 `median_top_minus_bottom_spread` 則為 `valid_spreads.median()`（每日價差之時間中位數；若對齊採每日均值之時間中位數則為 `-0.46%`），命名易造成誤解。
  2. `exclusions.csv` 完整涵蓋普通股因子（4,096 筆）與普通股標籤（2,272 筆）及 `0050` 宇宙排除（402 筆），但未收錄 `0050` 基準標籤之 `76` 筆無效列（包含 `2025-06-11..17` 分割停牌所致之 `MISSING_ENTRY_PRICE=20`、`MISSING_EXIT_PRICE=16` 與期末邊界 `40`）。
  3. `report.html` 的 `<h2>` 標題由 `3.` 直接跳至 `13.`（第 4–12 項位於 Plotly 圖表標題中）。
- **建議修補**：
  將 `median_forward_return` 改名為 `mean_of_daily_median_return`（或改採時間序列中位數以與 `median_top_minus_bottom_spread` 一致）、於 `exclusions.csv` 新增 `stage = "benchmark_label"` 紀錄基準無效列，並統一 HTML 章節標題層級。
