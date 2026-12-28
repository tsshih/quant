# EXP003B.2 — Dynamic Statistical Sector Discovery & Evaluation Spec (Parts C & F)

- **實作原型**：[part_c_d_e_dynamic_clustering.py](part_c_d_e_dynamic_clustering.py)（純 NumPy + Python stdlib，無 scipy/sklearn/networkx 相依）
- **研究定位**：**完全不依賴官方 L1 產業或 L3 主題分類**，僅利用截至決策日 $T$ 收盤可取得之已驗證日總報酬與成交活動，自動偵測具有共同市場行為之動態股票群體。

---

## PART C — 動態統計分群技術規格

### 1. 十項核心元件與數學定義

1. **Daily Total Return Matrix（日總報酬矩陣）**：
   取自已通過 Stage B 審計之分段 `TRI`（`tri_segment_id` 連續且 `CoverageStatus.COMPLETE`），形狀 `[T, N]`；**禁止使用未還原 raw close return 替代正式 total return**。
2. **Market-Adjusted Returns（市場調整報酬）**：
   計算當日 PIT 合格母體之穩健等權市場報酬 $r_{m,t}$（當 $N \ge 20$ 時採截尾 2%–98% 均值以防單股極端跳空汙染基準；$N < 20$ 採中位數）。
3. **Residual Returns from Rolling Market Regression（滾動市場模型殘差）**：
   嚴格在 `[T - L + 1, T]` 內對每檔合格股（有效觀測 $\ge \lceil 0.8 L \rceil$）先進行單股 MAD 穩健縮尾（$\pm 5\sigma$，其中 $\sigma = 1.4826 \cdot \text{MAD}$），再執行 OLS：
   $$r_{i,\tau} = \hat{\alpha}_i + \hat{\beta}_i r_{m,\tau} + \varepsilon_{i,\tau}, \quad \tau \in [T-L+1, T]$$
   *(重要邊界發現：如 EXP003B.2 Synthetic 驗證所示，若單一族群占等權母體 $>25\%$ 且缺乏其他獨立族群制衡，等權市場平均會吸收該族群因子；實務台股 `C1`（$N \approx 915..1,785$）多數次族群僅占 $1\%–5\%$，不易發生過度吸收。)*
4. **Rolling Correlation Matrix（滾動相關矩陣）**：
   於殘差矩陣上以向量化 BLAS 計算成對有效交集 Pearson 相關（要求共同有效日 $\ge \lceil 0.75 L \rceil$，不足者保守收縮為 `0.0`），並進行**譜分解 PSD 修復**（特徵值小於 `1e-8` 者截斷至 `1e-8` 後重正規化對角線為 `1.0`）。
5. **Hierarchical Clustering（階層式分群）**：
   第一版優先採用 Mantegna 距離 $d_{ij} = \sqrt{\max(0,\, 2(1 - \rho_{ij}^{\text{psd}}))}$ 與 **exact $O(N^2)$ Nearest-Neighbor Chain 平均連結法（Average Linkage）**；於呼叫前強制按 `symbol ASC` 正規化排序並採固定 tie-breaking（`|d_a - d_b| <= 1e-12`），保證 **100% 輸入順序排列不變性**。
6. **Correlation Graph Community Detection（二階段候選替代方案）**：
   規劃於未來消融實驗中比較「相關係數門檻圖 / KNN 圖 + Louvain/Leiden 社群偵測」與階層式分群在非球形群落與大型市場上之穩定度差異（本輪第一版原型優先實作階層式分群）。
7. **Cluster Stability（分群穩定度）**：
   於相鄰再平衡期 $t-1 \to t$ 透過 Jaccard / Overlap / Hungarian 配對追蹤持續性與 `membership_turnover`（詳見 [EXP003B_2_CLUSTER_TRACKING_SPEC.md](EXP003B_2_CLUSTER_TRACKING_SPEC.md)）。
8. **Cluster Emergence（動態群體湧現）**：
   記錄自未成群（`NOISE`）或無父群狀態首次跨越距離門檻與最小規模（`size >= min_cluster_size`）形成之 `NEW` / `SPLIT` 群體，並追蹤其連續存活期數。
9. **Cluster Leadership（動態群體領先強度）**：
   將 [EXP003A_FACTOR_SPEC.md](../exp003a_sector_rotation/EXP003A_FACTOR_SPEC.md) 的 16 項因子（`RS_5D/10D/20D/60D`、`RS_ACCELERATION_5D`、`BREADTH_*`、`TURNOVER_SURGE_5D_60D`、`LEADERSHIP_DIFFUSION`）直接套用於動態 cluster 成員，嚴格區分「群體內齊漲」與「單股異常」。
10. **Cluster Membership Tracking（成員血緣追蹤）**：
    前向因果寫入 `cluster_id` lineage 表（禁止回溯改寫過去群組 ID）。

### 2. 候選研究參數網格（皆為待驗證假設，禁止依績效調整）

| 參數 | 候選集合 | 第一版基準設定 |
|---|---|---|
| Lookback window $L$ | `20` / `60` / `120` 交易日 | `60`（平衡敏感度與相關係數雜訊） |
| Rebalance frequency | `Weekly` / `Monthly` | `Weekly`（或 `Monthly` 對照換手成本） |
| Minimum cluster size | `3` / `5` / `10` 檔 | `5` |
| Distance metric | $\sqrt{2(1 - \rho)}$ | Mantegna 距離（搭配 PSD 修復） |
| Correlation threshold | 依 $L$ 事先設定顯著性門檻 | $\rho = 0.45$（$L=60$ 時雙尾顯著 $t \approx 3.84$） |

### 3. 九大邊界與異常處置契約

| 異常情境 | 強制處置方式 |
|---|---|
| Missing prices（單日缺價） | 成對遮罩相關（`counts >= 0.75 * L`），禁止前向填補 |
| Suspended securities（停牌） | 停牌列 `valid_mask = False`；缺值超 `20%` 直接排除並紀錄於 `n_excluded` |
| Incomplete corporate action coverage | 非 `CoverageStatus.COMPLETE` 標的標記 `valid_mask = False` |
| TRI segment breaks（跨段斷鏈） | 僅允許使用同一 `tri_segment_id` 內連續日報酬；有效段長不足 `0.8 * L` 者排除 |
| Insufficient overlapping observations | 雙股共同有效日 `< 0.75 * L` 時收縮相關係數為 `0.0` |
| Non-PSD correlation matrices | `np.linalg.eigh` 譜分解截斷至 `1e-8` 並重歸一對角線 |
| Outlier returns（極端單股跳空） | 市場基準採截尾均值 + 單股 MAD `±5σ` 縮尾 |
| Single stock dominance | `use_residuals=True` 剔除共同市場 Beta；族群評估同時並列 `EW` 與 `MED` |
| Changing universe membership | 每期 $T$ 嚴格使用當下 PIT `C1_BROAD_LIQ_10M(T)`，**禁止全樣本相關矩陣反向建群** |

---

## PART F — 動態分群提前辨識評估與防循環論證（Anti-Circularity）

沿用 [EXP003B_1_EVALUATION_ADDENDUM.md](../exp003b_classification_pilot/EXP003B_1_EVALUATION_ADDENDUM.md) 全部事件評估指標，針對動態分群額外定義**三段嚴格不相交時間窗**：

```text
|<--- Cluster Formation Window --->|   |   |<--- Future Evaluation Window --->|
[        T - L + 1  ...  T         ]   T   [  T+1 open  ...  T+1+H open       ]
  (建立 cluster & 計算因果訊號)      (收盤決策) (嚴格獨立的未來可交易標籤, H=5/10/20)
```

> **反循環論證硬性禁令（Anti-Circularity Rule）**：
> **絕對禁止**將「用於建立 cluster 的 `[T-L+1, T]` 期間報酬或相關係數」直接作為「該 cluster 預測成功或領先強勢」的證據。所有預測績效必須完全落在**嚴格未來、固定決策日 $T$ 成員籃子**之 `[T+1 open, T+1+H open]` 開盤對開盤視窗內計算！

| 動態分群專屬指標 | 精確定義 |
|---|---|
| **Cluster Formation Lead Time** | 相較事後基準強勢波段（`eval_episodes`）之 `t_onset` 或 `t_peak`，該動態 cluster 首次合法滿足成群與動能警示門檻之領先交易日數 |
| **Cluster Emergence Precision** | 所有未右設限且剛形成（`NEW` / `SPLIT`）並觸發訊號之 cluster 中，於未來 $H$ 日取得正超額報酬（或匹配合格波段）之比例 |
| **Cluster Persistence** | 連續相鄰再平衡期維持 `PERSISTENT` 之期數中位數、平均 Jaccard 相似度與 `membership_turnover` |
| **Forward Relative Return** | 固定 $T$ 日 cluster 成員與權重（`EW` / `CTW`），計算 `T+1 open -> T+1+H open` 相較同母體基準之超額報酬（附 Newey-West HAC t-stat） |
| **Breadth Expansion** | cluster 內成員未來 $H$ 日跑贏市場之廣度比例變化（檢驗是否真正「同群齊漲」而非單股拉抬） |
| **Out-of-Sample Stability** | 在 Walk-Forward 測試折與 `2019–2022` vs `2023–2025` 子區間比較 ARI/NMI 穩定度、出現頻率與績效一致性 |
