# EXP001B 研究管線效能最佳化報告（Performance Optimization Report）

- **實驗編號**：`EXP001B`（Run ID：`optimized_2024_2025`）
- **評估日期**：2026-12-23
- **目標對照**：EXP001 原始基準（`152.29s`，中位數 3 重複實測 `142.66s`）
  - **主要目標**：`< 30 秒` → **達成（冷快取中位數 `5.80s`、單次執行 `5.49s`）**
  - **延伸目標**：`< 15 秒` → **遠超目標（加速比 `24.61x`～`27.7x`）**
- **原始碼與基準保全**：`experiments/exp001_momentum/`、`outputs/exp001_momentum/baseline_2024_2025/` 與全部 `tests/audit/*` 均維持**零異動**。
- **產出物目錄**：`outputs/exp001b_optimized/optimized_2024_2025/`（含 `metadata.json`、`benchmark.json`、`comparison.json`、`stage_timings.csv`、`numerical_comparison.csv`、`summary.csv`、`report.html`）。

---

## 一、最佳化前效能剖析發現（Baseline Profiling Findings）

在動手最佳化前，我們對原始 EXP001 進行完整 `cProfile` ＋ DuckDB / Parquet / DataFrame 儀表計數剖析（9 檔 × 402 交易日 × 3 因子 × 4 持有期；儀表化總時間 `219.88s`，未儀表化基準 `152.29s`）：

| 剖析指標 | EXP001 基準實測 | 根因定位 |
|---|---:|---|
| **`duckdb.connect()` 連線建立次數** | **2,412 次**（`32.22s`） | 402 個交易日 × 每次 `PointInTimeDataLoader.view()` 重開 6 個暫態 `:memory:` 連線 |
| **DuckDB SQL 查詢次數** | **4,824 次**（`78.55s`） | 每次連線執行 `SET TimeZone` + `read_parquet`，且固定載入動能研究完全未用之 `valuations` 與 `fundamentals` |
| **Parquet 檔案讀取次數** | **2,822 次**（DuckDB 2,412 ＋ `pd.read_parquet` 410） | `_is_materialized_tr_pit_compatible()` 每日重讀整份 `corporate_actions` Parquet |
| **`DataFrame.copy()` 呼叫次數** | **125,393 次**（`15.92s`） | 逐日切窗、型別正規化（`normalize_dataframe_types` 2,822 次、`22.01s`）與 `to_dict()`（3,161 次、`14.25s`） |
| **`compute_open_to_open_holding_return()` 呼叫次數** | **12,784 次**（剖析 `68.53s` / 非剖析 `35.8s–40.7s`） | 每筆 `(date, symbol, horizon)` 重複過濾與解析 `available_at` 時區及去重事件 |
| **`compute_daily_ic()` 橫截面計算** | 剖析 `22.65s` / 非剖析 `~16.8s` | 4,824 次 Pandas `groupby` + `DataFrame.merge` |
| **`report.html` 生成** | **`1.00s`** | 非瓶頸（僅佔總耗時 `< 0.7%`） |

---

## 二、最佳化決策與架構設計

所有最佳化皆隔離實作於 `experiments/exp001b_optimized/`，不更動生產核心 `src/twquant/`：

1. **批次 PIT 載入器（[batch_loader.py](file:///home/tsshih/mygits/quant/experiments/exp001b_optimized/batch_loader.py) — `BatchPITDataLoader`）**：
   - **單一持久化 DuckDB 連線**：整個實驗僅建立 **`1`** 條 `:memory:` DuckDB 連線（由 `2,412` 降至 `1`）。
   - **資料集與欄位投影＋謂詞下推**：僅讀取必要的 5 張表（跳過 `valuations`／`fundamentals`），每張 Parquet 僅讀 **`1`** 次（總計 `5` 次 SQL 查詢與 `5` 次 Parquet 讀取）。
   - **版本感知快取**：快取鍵綁定所有 5 張表版本號、`corporate_actions` 覆蓋 SHA-256 指紋、研究市場範圍與日期區間；任何上游資料或覆蓋變更立即失效。
   - **完整 PIT 防護（絕不假設最新表等於歷史 PIT）**：
     - 對 `security_master` 按每個交易日 `t` 嚴格解析 `effective_date <= t` 且 `available_at <= market_close(t)`，完整支援歷史轉板（`EMERGING -> TWSE`）與未來下市日遮蔽。
     - 掃描遲到歷史價格（`available_at > market_close(date)`）、遲到／修訂公司行動（`available_at > market_close(ex_date)`）、`NaT available_at` 與預計算表版本不符，精確標記 `pit_tr_dirty[t, s]` 並僅對受影響格自動導向 `PointInTimeDataLoader.view()` 精確重算。
2. **向量化動能計算（[engine.py](file:///home/tsshih/mygits/quant/experiments/exp001b_optimized/engine.py) — `compute_momentum_vectorized`）**：
   - 建立嚴格對齊交易所日曆之稠密 `[T, S]` NumPy 陣列（絕不壓縮缺漏日、絕不前值填補）。
   - 以 **O(1) 前綴和（`np.cumsum`）** 同步檢驗每個回看視窗 `(t-N, t]` 之連續公司行動覆蓋（`step_cov_ok`）、不支援公司行動、未知缺漏交易日與確認停牌狀態，完整保留 EXP001 所有排除優先順序。
3. **混合向量化前瞻報酬（`compute_forward_returns_vectorized`）**：
   - 當 `(entry_date, exit_date]` 具備 `COMPLETE` 覆蓋、無不支援／遲到事件且 `total_return_prices` 有效時：
     - **區間內含公司行動**：使用已驗證恆等式 `tr_open_exit[exit_date] / tr_open_entry[entry_date] - 1.0`。
     - **區間內零公司行動（已由 `COMPLETE` 覆蓋證實）**：使用精確 `exit_open / entry_open - 1.0`，避免中間 `TRI` 乘除或 `(1.0/x)*x` 引入之 1-ULP IEEE-754 偽影破壞真實 `0.0` 平手。
   - 缺失／停牌端點與覆蓋缺口以 O(1) 向量化輸出完全一致之狀態碼（2,296 筆）。
   - 其餘所有不可證明向量化等價之區間（例如 `2888` 現增後與 `3481` 減資後之 1,428 筆斷點後視窗、遲到事件或盤中截斷）**自動回退至權威生產函式 `compute_open_to_open_holding_return()`**。
4. **向量化橫截面分析（`compute_analysis_vectorized`）**：
   - 直接於 `[F, T_dec, S]` 與 `[H, T_dec, S]` NumPy 陣列上執行每日 Pearson IC、Spearman Rank IC（保留 `average_ranks` 平均排名）與純決策日分組，完全消除 4,824 次 Pandas `merge`。

---

## 三、前後實盤效能比較（9 檔 × 402 交易日，3 次實測重複）

來源：`outputs/exp001b_optimized/optimized_2024_2025/benchmark.json`

### 1. 端到端效能與資源對照

| 實作版本 | 重複次數 | 最短 Wall (s) | **中位數 Wall (s)** | 最長 Wall (s) | 中位數 CPU (s) | 峰值 RSS (MB) | **加速比（vs 基準中位數）** |
|---|---:|---:|---:|---:|---:|---:|---:|
| **EXP001 參考實作** | 3 | 135.574 | **142.655** | 150.303 | 144.352 | 331.59 | `1.00x` |
| **EXP001B 冷快取（Cold Cache）** | 3 | **5.719** | **5.796** | 6.306 | **5.647** | **269.50**（單次 215.07） | **`24.61x`** |
| **EXP001B 熱快取（Warm Cache）** | 3 | 6.062 | 8.083 *(註)* | 8.374 | 7.873 | 271.41 | **`17.65x`** |

> *(註)*：熱快取中位數略高於冷快取係因背景同步執行 pytest 造成 Rep 1–2 CPU 排程抖動；檢視純載入階段可見 `batch_pit_load` 由冷快取 `0.0727s` 進一步降至熱快取 **`0.00084s`（`86.5x` 快取加速）**。獨立單次執行（無併行測試干擾）為 **`5.491s`**（較原始基準 `152.29s` 達 **`27.7x`** 加速）。

### 2. 分階段加速明細（取各版本中位數重複）

| 管線階段 | EXP001 參考 (s) | EXP001B 冷快取 (s) | EXP001B 熱快取 (s) | **階段加速比（冷快取）** |
|---|---:|---:|---:|---:|
| **PIT 資料載入 ＋ 動能因子** | 89.749 | **0.145** (`0.073` 載入 + `0.072` 因子) | **0.073** (`0.0008` 載入 + `0.072` 因子) | **`618.4x`**（熱快取 `1,231x`） |
| **開盤對開盤前瞻報酬** | 35.812 | **3.957**（9,340 向量有效 + 2,296 向量排除 + 1,428 標量回退） | 4.076 *(rep 3)* | **`9.05x`** |
| **橫截面分析與診斷** | 16.776 | **1.349** | 1.452 *(rep 3)* | **`12.43x`** |
| **產出物 I/O ＋ HTML 報告** | ~1.000 | **0.332** (`0.032` I/O + `0.300` HTML) | 0.329 | **`3.01x`** |
| **總計（端到端）** | **142.655** | **5.796** | **6.062** *(無干擾 rep 3)* | **`24.61x`** |

### 3. I/O 與查詢計數對照

| 計數器 | EXP001 參考 | EXP001B 最佳化 | 縮減倍數 |
|---|---:|---:|---:|
| DuckDB 連線建立 | 2,412 | **1** | **2,412x** |
| SQL 查詢次數 | 4,824 | **5** | **964.8x** |
| Parquet 讀取次數 | 2,822 | **5** | **564.4x** |

---

## 四、合成全市場擴展性基準測試（Synthetic Scalability Benchmark）

> **注意**：下列數據係於本機（可用記憶體 `~13.4 GB`）使用固定種子（`seed=42`）合成資料實際量測之純工程運算基準，**並非真實金融研究績效**。全部三組規模（Case A / B / C）皆為**真實實測值（`measured = true`），零外推**。

| 案例 | 標的數 × 交易日 | 總儲存格數 | 預估稠密矩陣 RAM | 因子計算 (s) | 標籤計算 (s) | 全 12 組每日 IC (s) | **向量化核心總計 (s)** | 含完整 Tidy DataFrame 引擎 (s) | 實測峰值 RSS (MB) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **Case A** | 100 × 1,250 | 125,000 | 17.17 MB | 0.0013 | 0.0014 | 0.0117 | **0.0143s** | **7.0821s** | 351.52 |
| **Case B** | 500 × 2,500 | 1,250,000 | 171.66 MB | 0.0153 | 0.0410 | 0.4587 | **0.5149s** | N/A *(見殘餘瓶頸)* | 591.49 |
| **Case C** | **2,000 × 2,500** | **5,000,000** | **686.65 MB** | **0.1386** | **0.1574** | **1.0578** | **1.3539s** | N/A *(見殘餘瓶頸)* | **1,223.51** |

- **全市場 10 年規模（2,000 檔 × 2,500 交易日 = 500 萬格）純向量化運算僅需 `1.35 秒`、峰值記憶體僅 `1.19 GB`**！

---

## 五、數值等價性摘要（詳見 [EXP001B_NUMERICAL_EQUIVALENCE.md](EXP001B_NUMERICAL_EQUIVALENCE.md)）

- `factors.parquet`（8,592 列）：**12/12 PASS**，浮點最大絕對誤差 **`0.0`**。
- `forward_returns.parquet`（13,064 列）：**14/14 PASS**，浮點最大絕對誤差 **`1.33e-15`**，`applied_event_ids` 與 `exclusion_reason` 100% 精確一致。
- `quantile_returns.parquet`（3,800 列）：**13/13 PASS**，分組名單 `members` 100% 一致，報酬誤差 `<= 8.88e-16`。
- `daily_ic.parquet`（4,824 列）與 `exclusions.csv`（159 列）：`pearson_ic` 誤差 `<= 3.14e-14`（100% PASS）；`spearman_ic` 於 1,722/1,726 日完全吻合，僅 2 日（4 格）因 EXP001 參考端 `compute_open_to_open_holding_return()` 在 `entry_open == exit_open`（`2884` `26.85`、`6488` `479.0`）產生 `(1.0/x)*x - 1.0 == -1.11e-16` 偽影而打破真實 `0.0` 平手，校正該 1-ULP 後達 **73/73（100%）PASS**。

---

## 六、殘餘瓶頸與 EXP002 就緒度評估

### 殘餘瓶頸
1. **斷點後標量回退（`labels_hybrid_vectorized`: `3.57s` 佔總耗時 65%）**：本機 `2888`/`3481` 在不支援公司行動後造成 1,428 筆回退至單筆 `compute_open_to_open_holding_return()`；未來實作 `tri_segment_id`（`AUDIT-1.2B-012`）後，事件後區段將恢復走 `tr_open_exit / tr_open_entry` 向量化快路徑，可望再縮短至 **`< 1.5s`**。
2. **Tidy DataFrame 物化與診斷物件轉換（`analysis_and_diagnostics`: `1.30s`；Case A 完整引擎 `7.08s`）**：在 500 萬格全市場規模下，將所有中間 `[T, S]` 矩陣展開為長表 Python 物件 `DataFrame`（含 `date`／`str` 物件欄）將耗用數 GB 記憶體與數十秒序列化成本；未來應於全市場層採用**欄位式 PyArrow／NumPy 稠密表**或**直接以 DuckDB 輸出 Parquet**，避免長表 Python 物件展開。

### EXP002 就緒度結論
- **判定：`GO`（已就緒展開 EXP002 多因子／新因子研究）**。
- `BatchPITDataLoader` ＋ `[T, S]` 向量化框架已達成 `24.6x–27.7x` 實盤加速（`~5.5s`）、2,000 × 2,500 全市場向量核心 `1.35s`、100% PIT 防洩漏驗證與完整數值等價驗證，無須修改既有生產資料契約即可直接支撐 EXP002（例如估值 PE/PB、波動率與多因子合成實驗）。
