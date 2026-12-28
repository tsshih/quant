# EXP003B.2 — Cluster Identity Tracking & Lineage Specification (Part D)

- **實作類別**：`ClusterLineageTracker`（[part_c_d_e_dynamic_clustering.py](part_c_d_e_dynamic_clustering.py)）
- **核心原則**：**嚴格前向因果（`t - 1 → t`）**，任何未來時點 `t + k` 的分群結構、合併或解散事件皆**不得回寫或更改**過去時點 `t` 已指派之 `cluster_id`。

---

## 1. 三種跨期相似性與指派方法比較

| 方法 | 數學定義 | 優勢 | 限制與適用角色 |
|---|---|---|---|
| **Jaccard Similarity** | $J(A, B) = \dfrac{|A \cap B|}{|A \cup B|} \in [0, 1]$ | 對稱、對規模劇變敏感（防止小群吃進大量雜訊後仍算同一群） | 在 `SPLIT`／`MERGE` 時分數會低於 `0.50`；**適合判定 `PERSISTENT`（預設 $\ge 0.50$）** |
| **Membership Overlap Coefficient** | $O(A, B) = \dfrac{|A \cap B|}{\min(|A|, |B|)} \in [0, 1]$ | 對子集關係極敏感（當 16 檔拆成 8+8 時，$O = 1.0$ 而 $J = 0.5$） | 易被單純極小群誤觸發（需搭配 `min_cluster_size`）；**適合偵測 `SPLIT` 與 `MERGE`（預設 $\ge 0.40$）** |
| **Hungarian Assignment（最大權配對）** | $\max_{\pi} \sum_{(i,j)\in\pi} J(A_i, B_j)$（純 Python $O(K^3)$ Kuhn-Munkres） | 全域最優一對一匹配，避免貪婪配對在兩群同時漂移時發生 ID 錯換 | 僅輸出 1:1 主幹配對，**無法單獨表達 1:N `SPLIT` 與 N:1 `MERGE`**；需與 Overlap 圖併用 |

**本架構採混合法**：以 **Overlap 閾值圖** 優先偵測多父／多子之 `SPLIT` 與 `MERGE`，其餘單對單候選交由 **Hungarian 最大權 Jaccard 配對** 繼承 `cluster_id`（`PERSISTENT`）或分配新 ID（`NEW`）。

---

## 2. 六類生命週期事件與換手率定義

| 事件類型 | 判定條件（由 $t-1$ 轉移至 $t$） | `cluster_id` 策略 | `parent_cluster_ids` |
|---|---|---|---|
| **`NEW`** | 當期群體與前期無足夠重疊（非 Split/Merge 且未通過 Hungarian Jaccard 門檻） | 分配全新遞增 ID（如 `CLU_0012`） | `""` |
| **`PERSISTENT`** | 唯一對應單一父群且通過 Hungarian 匹配與 `J >= 0.50` | **繼承父群 ID** | 父群 ID（即自身） |
| **`SPLIT`** | 單一父群 $p$ 同時與 $\ge 2$ 個當期子群具 `O >= 0.40` | 每個子群均**分配新 ID**（不偏袒其一保留舊 ID） | `p` |
| **`MERGE`** | 當期單一群體同時與 $\ge 2$ 個父群 $p_1, p_2, \dots$ 具 `O >= 0.40` | 合併後**分配新 ID** | `p1\|p2\|...` |
| **`DISAPPEARED`** | 前期父群未成為任何當期群體之 `PERSISTENT`/`SPLIT`/`MERGE` 來源 | 紀錄終止列（`member_count = 0`） | 原父群 ID |
| **`membership_turnover`** | 相對於主要父群（最大 Jaccard）定義為 $1 - J(\text{parent}, \text{curr})$（`NEW`/`DISAPPEARED` 記為 `1.0`） | 量化群體內部成員漂移度 | — |

---

## 3. `cluster_id` Lineage Schema（不可變追蹤表）

每期再平衡輸出至 `cluster_lineage.parquet`（未來真實資料實作介面）：

| 欄位 | 型別 | 說明 |
|---|---|---|
| `date` | `date32` | 再平衡決策日 $T$ |
| `cluster_id` | `string` | 決定性前向 ID（`CLU_0001`, ...） |
| `event_type` | `dictionary<string>` | `NEW` \| `PERSISTENT` \| `SPLIT` \| `MERGE` \| `DISAPPEARED` |
| `parent_cluster_ids` | `string` | `\|` 分隔之前期父群 ID 清單 |
| `jaccard_to_primary_parent` | `float32` | 與最大 Jaccard 父群之相似度 |
| `overlap_to_primary_parent` | `float32` | 與最大 Jaccard 父群之重疊係數 |
| `membership_turnover` | `float32` | `1 - jaccard_to_primary_parent` |
| `member_count` | `int32` | 當期成分股數（`DISAPPEARED` 為 `0`） |
| `members_hash` | `string` | 排序後成員代號 SHA-256 前 12 碼（快速稽核重現性） |

### Synthetic Case 6 實測血緣輸出範例
（來自 [cluster_performance_diagnostics.json](cluster_performance_diagnostics.json)）：
- `T75`：`CLU_0001` (`NEW`, `16` 檔)
- `T155`：`CLU_0002` (`SPLIT`, parent=`CLU_0001`, `8` 檔, `overlap=1.0`, `jaccard=0.5`)、`CLU_0003` (`SPLIT`, parent=`CLU_0001`, `8` 檔, `overlap=1.0`, `jaccard=0.5`)
- `T235`：`CLU_0004` (`MERGE`, parent=`CLU_0002|CLU_0003`, `16` 檔, `overlap=1.0`, `jaccard=0.5`)
