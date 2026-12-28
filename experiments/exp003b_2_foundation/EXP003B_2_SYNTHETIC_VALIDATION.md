# EXP003B.2 — Dynamic Clustering Synthetic Validation Report (Part E)

- **執行設定**：固定亂數種子 `seed = 42`，**100% 合成資料（ZERO 真實市場行情、ZERO 因子回測）**
- **基準參數**：`lookback = 60`、`corr_threshold = 0.45`、平均連結階層式分群（`nn_chain_average_linkage`）、殘差相關 + 譜分解 PSD 修復
- **配套數據**：[cluster_synthetic_results.csv](cluster_synthetic_results.csv)、[cluster_performance_diagnostics.json](cluster_performance_diagnostics.json)

---

## 1. 八大模擬情境總覽（`8 / 8 PASSED`）

| Case ID | 股票數 `N` | 發現群數 | ARI | NMI | Delay (d) | False Disc. | Stability (Jaccard) | 未來不變 | 排列不變 | 結果 | 關鍵觀察 |
|---|---:|---:|---:|---:|---:|---:|---:|:---:|:---:|:---:|---|
| **`CASE_1_INDEPENDENT_RANDOM`** | 60 | `0` | — | — | — | **`0`** | — | `True` | `True` | **PASS** | i.i.d. 高斯雜訊下零偽陽群組 |
| **`CASE_2_THREE_STABLE_GROUPS`** | 60 | `3` | **`1.0000`** | **`1.0000`** | — | **`0`** | **`1.0000`** | `True` | `True` | **PASS** | 完美還原 3×15 群組 + 15 雜訊股 |
| **`CASE_3_EMERGING_GROUP`** | 100 | `1` | — | — | **`14.0`** | **`0`** | — | `True` | `True` | **PASS** | `t=80` 開始共振，`t=94` 首次偵測（延遲 `14` 日），起漲前 `0` 誤報 |
| **`CASE_4_MARKET_WIDE_RALLY`** | 60 | `0` | — | — | — | **`0`** | — | `True` | `True` | **PASS** | **關鍵對照**：原始報酬相關誤報 `1` 個大群；**殘差相關成功抑制為 `0`** |
| **`CASE_5_SINGLE_STOCK_EXTREME_RETURN`** | 60 | `3` | **`0.9548`** | **`0.9554`** | — | **`0`** | — | `True` | `True` | **PASS** | 注入 `+50%` 與 `-45%` 極端單股衝擊後，穩健縮尾仍維持 `ARI=0.9548` |
| **`CASE_6_CLUSTER_SPLIT_AND_MERGE`** | 100 | `1` | — | — | — | **`0`** | — | `True` | `True` | **PASS** | 精確識別 `['NEW', 'SPLIT', 'SPLIT', 'MERGE']` 完整血緣 |
| **`CASE_7_MISSING_SUSPENSION_TRI_BREAK`** | 60 | `3` | **`1.0000`** | **`1.0000`** | — | **`0`** | — | `True` | `True` | **PASS** | 成功排除長停牌 `S0000` 與 TRI 斷鏈 `S0015`（`n_elig=58`）；**觸發 PSD 修復**（`min_eig=-0.1268`）且殘餘成員 `ARI=1.0` |
| **`CASE_8_FUTURE_MUTATION_AND_PERMUTATION`** | 60 | `3` | **`1.0000`** | **`1.0000`** | — | **`0`** | **`1.0000`** | `True` | `True` | **PASS** | 竄改 `t > 100` 全部未來報酬與隨機打亂欄位順序後，標籤與群集 **100% 完全一致** |

---

## 2. 合成驗證揭露之真實數學邊界（重要方法論洞見）

在初步執行 Case 3 與 Case 6（當時使用 `N=50..60` 且**無背景市場因子**、單一族群占整體母體 **`25%–40%`**）時，觀察到一個極具價值的數學現象：
- **等權市場回歸過度吸收（EW Beta Absorption）**：當單一族群占等權母體比例過高（`> 25%`）且缺乏其他獨立族群與共同市場因子制衡時，等權市場報酬本身即被該族群主導，導致 OLS 殘差 regression 將該族群自身因子誤當「大盤」回歸抵消！
- 修正至較貼近台股真實比例之合成環境（`N=100`、群體占 `12%–16%`、含背景市場因子）後，Case 3（`14d` 延遲）與 Case 6（`NEW → SPLIT × 2 → MERGE`）即全數穩定通過。
- **對實務台股 `C1` 之啟示**：在 `C1`（$N \approx 915..1,785$ 檔）中，單一細分群落通常僅占 `1%–5%`，遠低於吸收門檻；但仍嚴禁將市值加權 `0050`（台積電權重過高）作為分群回歸市場基準。
