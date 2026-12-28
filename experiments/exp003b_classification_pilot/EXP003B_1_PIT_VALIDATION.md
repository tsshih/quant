# EXP003B.1 — PIT Classification Prototype & Validation Report

- **實作模組**：[pit_classification.py](pit_classification.py)
- **原型資料表**：`data/exp003b_1_pilot/processed/industry_membership_revisions.parquet`（`9,291` 列；全部 18 份 MOPS `t21sc03` 文件誠實標記為 `RETROSPECTIVELY_REVISED`、`available_at = NaT`、`confidence = 0.15`，故預設 PIT 查詢回傳 **`0` 列**，絕不汙染正式研究）
- **獨立回歸測試**：[test_exp003b_1_pit_classification.py](test_exp003b_1_pit_classification.py)

---

## 1. Schema 設計與四類時間戳記分離

`industry_membership_revisions.parquet` 共含 **19 個標準欄位**（涵蓋 15 個強制核心欄位 + 2 個額外時間分離欄位 + 2 個輔助控制欄位）：

| 欄位 | 語意角色 | 時間軸／驗證規則 |
|---|---|---|
| `symbol`, `issuer_id`, `market` | 標的與主體識別 | `symbol` 強制字串保留前導零；`issuer_id` 隔離更名、轉板與代碼重用（如 `2432`） |
| `group_id`, `group_name`, `group_type` | 族群識別與層級 | `group_type ∈ {L1_OFFICIAL_INDUSTRY, L2_SUB_INDUSTRY, L3_MARKET_THEME}` |
| **`effective_from`**, **`effective_to`** | **1. 經濟生效時間（Economic Effective Time）** | 半開區間 `[effective_from, effective_to)`；允許 `effective_from < announcement_at`（回溯生效但公告前不可見） |
| **`announcement_at`**, **`available_at`** | **2. 公告與公開可用時間（Publication Time）** | 強制 tz-aware `Asia/Taipei` 奈秒精度，內部轉 UTC epoch ns 比較；**未知 `available_at`（`NaT`）嚴禁預設已知**，於 PIT 查詢中完全隱藏；`mops_t21sc03` 嚴禁將報告月月底作為 `available_at` |
| **`vendor_revised_at`** | **3. 來源／伺服器修訂時間（Vendor Revision Time）** | 如 HTTP `Last-Modified` header（實測全部 MOPS 文件為 `2026-12-27/28`） |
| **`retrieved_at`** | **4. 本地抓取時間（Local Retrieval Time）** | 寫入 fetch manifest 當下的 `Asia/Taipei` 時間戳 |
| `source`, `source_document_id` | 來源溯源 | 對應 manifest `document_id` 與 SHA-256 |
| `revision` | 不可變修訂版號 | 主鍵 `(issuer_id, group_id, effective_from, revision)`；重複主鍵直接拋出 `ClassificationIntegrityError` |
| `confidence`, `verification_status` | 品質閘門 | `[0.0, 1.0]` 與五態列舉；**預設 PIT 查詢僅允許 `{VERIFIED_HISTORICAL, PARTIALLY_VERIFIED}`**，自動阻斷 `CURRENT_SNAPSHOT_ONLY`、`RETROSPECTIVELY_REVISED`、`UNKNOWN` |
| `is_primary`, `notes` | L1 互斥與備註 | L1 下同 `(issuer_id, d)` 或同 `(symbol, d)` 同時多筆 `is_primary=True` 直接拋錯 |

---

## 2. 查詢介面（Query API）

`PITClassificationStore` 提供三個唯讀介面：
1. **`get_membership(symbol, as_of, *, group_type=None, min_confidence=0.0, allowed_statuses=None, strict_no_overlap=True)`**：
   - 先按 `available_at <= as_of`（且 `available_at` 非空）過濾，再於每個 `(issuer_id, group_id, effective_from)` 取**最大已知 `revision`**（**在狀態過濾之前執行**，因此較新的 `UNKNOWN`/`RETROSPECTIVELY_REVISED` 修訂會正確作廢舊版，而不會靜默復活過期資料！），最後篩選 `effective_from <= as_of.date() < effective_to` 與品質閘門並檢查無重疊／重複。
2. **`get_group_members(group_id, as_of, *, min_confidence=0.0, allowed_statuses=None, strict_no_overlap=True)`**：
   - 以相同雙時間軸規則取出族群當日全體有效成員，並對受影響 `issuer_id` 跨族群檢查 L1 主分類無衝突重疊。
3. **`get_classification_history(symbol, *, as_of=None, include_unknown_availability=False)`**：
   - 回傳完整修訂歷程供稽核與對帳；預設同樣遮蔽未知 `available_at` 與未來修訂，僅在稽核明確傳入 `include_unknown_availability=True` 時顯示。

---

## 3. 十二項獨立 PIT 回歸測試矩陣

全部測試落地於 [test_exp003b_1_pit_classification.py](test_exp003b_1_pit_classification.py)（使用 synthetic fixtures + 實際 pilot Parquet + C1 規劃輸出）：

| # | 強制測試情境 | 驗證重點 |
|---:|---|---|
| 1 | Future industry mutation | 加入未來改類列後，歷史 `as_of` 查詢結果 bit-for-bit 不變 |
| 2 | Future classification revisions | Rev 1 → Rev 2 在 `available_at` 前後精確切換；Rev 2 若降為 `UNKNOWN` 正確作廢 Rev 1 不復活舊版 |
| 3 | Unknown publication timestamp | `available_at = None/NaT` 永遠不可見於 `get_membership`/`get_group_members`，僅在稽核模式可見；naive datetime 與 MOPS 月底 `available_at` 拋錯 |
| 4 | Classification effective before announcement | `effective_from < announcement_at` 之回溯生效紀錄在 `available_at` 之前完全不可見，之後始生效 |
| 5 | Delisting | 公告前維持可見（不提前洩漏）；公告生效且 `as_of >= delisting_date` 後排除於活躍成員 |
| 6 | Relisting | 下市空窗期查詢為空；重新上市並達 `available_at` 後恢復有效 |
| 7 | Board transfer | `6446` TPEx → TWSE 維持相同 `issuer_id`，轉板前後產業連續性完整 |
| 8 | Ticker reuse | `2432` 前手「倚天資訊」（`2008-09-01` 下市）與後手「倚天酷碁-創」（`2023-05-31` 上市）以不同 `issuer_id` 嚴格隔離 |
| 9 | Duplicate memberships | 重複主鍵 `(issuer_id, group_id, effective_from, revision)` 或同日重複 `(issuer_id, group_id)` 拋出 `ClassificationIntegrityError` |
| 10 | Overlapping validity intervals | L1 `is_primary=True` 區間重疊拋出 `ClassificationIntegrityError`；L2/L3 一對多同時有效合法允許 |
| 11 | 2023 classification structural break | `2023-07-02` 回傳舊類別（如 `觀光事業`／`貿易百貨`），`2023-07-03` 精確切換為新類別（`觀光餐旅`／`數位雲端`） |
| 12 | Missing source document | 缺文件／標記 `UNKNOWN` 或 `RETROSPECTIVELY_REVISED` 之紀錄於預設 PIT 查詢回傳空結果 |

*額外實測整合測試*：
- 驗證 `pilot_fetch_manifest.jsonl` 筆數 `<= 20`、全部 200 OK 檔案 SHA-256 吻合、實際 `industry_membership_revisions.parquet` 在 `as_of = 2025-12-31T23:59:59+08:00` 下 **零 2025-12 洩漏** 且預設 PIT 查詢 **正確攔截全部 18 份 `RETROSPECTIVELY_REVISED` 文件**。
- 驗證 `c1_historical_union.csv` − `Stage B 963` == `c1_incremental_stage_b_symbols.csv`（零硬編碼），並保留 `"0050"` / `"2887I"` 前導零與尾碼。
- 驗證本輪全部必要交付檔案與五大就緒判定關鍵字齊備。
