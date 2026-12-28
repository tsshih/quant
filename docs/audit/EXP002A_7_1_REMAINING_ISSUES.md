# EXP002A.7.1 — 剩餘問題與五項就緒度判定

- **日期**：2026-12-28
- **對應範圍**：EXP002A.7.1 結案交接予 EXP002A.7.2

---

## 1. 五項就緒度判定（Readiness Verdicts）

| 項目 | 判定 | 依據與限制 |
| --- | --- | --- |
| **1. Acquisition pipeline** | **GO** | `AUDIT-EXP002A6B-001`～`009` 全數修復並通過離線回歸測試（含 exact success/stat、全列與經濟日期檢查、partial JSONL tail 隔離、fresh `start()` 狀態輪替、query param 日期防護、JSON `status=402` 重試與 HTTP-date `Retry-After`、stale manifest 防護、分離式 `validate()` 旗標）。 |
| **2. Raw data integrity** | **GO** | 1,954 份 Stage B `.json.gz`（25,244 筆原始紀錄）全量離線重驗：`0` SHA-256 mismatch、`0` corrupt gzip、`0` malformed later row、`0` 跨標的污染、`0` 2026 經濟事件違規（12 筆合法 2026-01 股利發放日已正確區分）、`refetch_required_count=0`，且 Stage A 與 Stage B 原始資料指紋前後完全不變。 |
| **3. Economic coverage** | **CONDITIONAL GO** | Market-aware 覆蓋矩陣已完成（TWSE 621 / TPEx 326 / Board transfer 16 / `2887I` 1 / `0050` 1），無跨市場假覆蓋。限制條件：(a) TPEx 無官方減資端點（290 筆空 `finmind_capred` 缺乏第二官方源交叉驗證）；(b) 實測抓出 `finmind_dividend_6283` 空值但 `twse_twt49u_2017` 存在事件，須在 EXP002A.7.2 跨源對帳處理；(c) `1795`、`6589` 轉板轉換空窗期缺乏明確交易所歸屬日。 |
| **4. Normalization** | **CONDITIONAL GO** | PIT 隔離介面（`CorporateActionPitStatus`、`partition_corporate_actions_by_pit`、`preserve_unverified_pit`、`quarantine_unverified_pit`）與 5 個關鍵標的 fixture（`0050` div/split、`3481` capred、`6548` 2.5x、`2888` merger rev）皆已就緒。**完整 provider正規化、跨源對帳與歷史 PIT 可見時間規則尚未實作**（屬 EXP002A.7.2 範疇）。 |
| **5. C1 incremental acquisition** | **CONDITIONAL GO** | 下載管線本身已具備安全續傳、402/429 重試、stale manifest 防護與 tail 修復能力，可進行 C1 增量下載工程驗證；但 **在啟動正式增量補齊前** 應先完成 EXP002A.7.2 正規化契約定案（含官方減資/面額/公告時間補充源策略），並嚴格禁止 2026 holdout 經濟事件污染研究集。 |

---

## 2. `AUDIT-EXP002A6B-012`（P3 外部資料源限制）處置策略

| 子問題 | 現況限制 | EXP002A.7.2 / 後續處置策略 |
| --- | --- | --- |
| **TPEx 缺乏官方減資 / 面額變更端點** | `twse_twtauu` 與 `twse_twtb8u` 僅涵蓋 TWSE；TPEx 326 檔僅有 FinMind `capred`/`split`。 | (1) 維持 market-aware 覆蓋標記，禁止 TWSE bulk 誤標 TPEx；(2) 若無官方 TPEx 替代端點，將 TPEx 單源 `finmind_capred` 空回應明標 `SINGLE_SOURCE_UNVERIFIED_OFFICIAL`，重大異常由 TRI 價格跳躍偵測或 MOPS 公告人工核對補錄。 |
| **減資 / 現金增資缺乏完整數值條件** | FinMind `capred` 與 `TWTAUU` 僅提供停牌前收盤與恢復參考價，缺少精確換股比例與退還現金；`RIGHTS_ISSUE` 僅標記 `UNSUPPORTED_EVENT_TYPE`。 | (1) 嚴禁由參考價反推捏造減資換股比/退現金額；(2) 維持 `UNSUPPORTED_MISSING_TERMS` / `UNSUPPORTED_EVENT_TYPE`，透過既有分段 TRI（EXP002A.1/3）在確認主體連續性時斷段續算；(3) 針對高權重或影響核心研究樣本的事件，建立獨立可稽核之官方 MOPS 補充表（versioned evidence CSV）。 |
| **非整數面額變更（如 `6548` 2.5x）** | `infer_split_ratio_from_reference_prices` 僅核准整數倍率，正確將 `6548` (`90.6 -> 36.24`, 1.0 -> 0.4 TWD) 標為 `UNSUPPORTED_MISSING_TERMS`。 | 在 EXP002A.7.2 建立明確的 `PAR_VALUE_CHANGE` 補充證據檔（含公告日、新舊面額、精確有理數 `share_factor`），不得放寬整數推斷容忍度去猜測小數比例。 |
| **30/963 缺 `par_value_twd` & 14 檔非 10 元現行面額** | `security_master` 為單一快照，缺乏歷史面額變動時間軸；下市/TPEx 舊股缺面額。 | 股票股利 `TWD -> share_ratio` 換算嚴禁在歷史面額未確認時套用現行快照面額或預設 10 元；須配合歷史 `PAR_VALUE_CHANGE` / `TWSE TWTB8U` 證據與 `has_unresolved_par_change` 保護，缺漏者保留 `UNSUPPORTED_MISSING_TERMS` 並隔離報酬。 |
| **一般公司行動缺乏歷史修訂紀錄** | FinMind 僅回傳最新快照，無 `revision` 歷史。 | 明確區分 `VERIFIED_PIT`、`VERIFIED_EVENT_DATE_ONLY`、`INFERRED_AVAILABLE_AT`、`UNKNOWN_AVAILABLE_AT`、`RETROSPECTIVELY_REVISED`；只有具有真實公告時間與修訂歷史者（如 `terminal_event_revisions.csv` 的 2888）才可標記 `VERIFIED_PIT`。 |

---

## 3. 已發現的跨源真實差異（移交 EXP002A.7.2）

- **`finmind_dividend_6283`**：FinMind 回傳空陣列 `data: []`，但 `twse_twt49u_2017.json.gz` 存在 `6283`（淳安）於 `2017-06-29` 之除權息紀錄（`權息`, `3.357143`）。EXP002A.7.2 正規化時須以官方 `TWT49U` / `exDailyQ` 作為股利存在性與日期的交叉基準，並記錄 `SINGLE_SOURCE` / `CONFLICT` 診斷。
- **`1795`、`6589` 轉板空窗期**：於 TPEx → TWSE 轉換間有未分類交易空窗日；EXP002A.7.2 須確認轉板公告生效日以完整對接兩段交易所覆蓋。
