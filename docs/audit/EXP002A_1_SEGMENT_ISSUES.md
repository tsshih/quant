# EXP002A.1 分段總報酬指數獨立稽核問題清單（SEGMENT ISSUES）

- **稽核日期**：2026-12-23
- **受稽核功能**：`EXP002A.1` 分段總報酬指數（`twquant_tri_v2_segmented` / `tri_segment_id`）
- **問題編號空間**：`AUDIT-EXP002A1-001` ~ `AUDIT-EXP002A1-005`（不與歷史 P1.2B / EXP001 / EXP002A 編號衝突）
- **處理分工**：Session B 僅建立獨立重現測試與報告；所有生產端修復交由 **Session A** 執行。

---

## 嚴重度統計

| 嚴重度 | 定義 | 數量 | 問題編號 |
|---|---|---:|---|
| **P0** | 直接汙染既有實盤有效區段報酬或造成必然跨段洩漏 | **0** | — |
| **P1** | 重大財務主體契約違反或未驗證覆蓋靜默放行漏洞（全市場回補前必修） | **2** | `AUDIT-EXP002A1-001`、`AUDIT-EXP002A1-002` |
| **P2** | 增量計算邊界分歧或驗證器漏檢（建議併同修復） | **3** | `AUDIT-EXP002A1-003`、`AUDIT-EXP002A1-004`、`AUDIT-EXP002A1-005` |
| **合計** | — | **5** | — |

---

## AUDIT-EXP002A1-001

- **Issue ID**：`AUDIT-EXP002A1-001`
- **Severity**：**P1（High）**
- **Production source location**：
  - [adjustments.py](file:///home/tsshih/mygits/quant/src/twquant/data/adjustments.py#L259-L268)（`compose_chronological_events`）
  - [adjustments.py](file:///home/tsshih/mygits/quant/src/twquant/data/adjustments.py#L684-L696)（`_compute_symbol_series` Case 5）
- **Root cause**：
  `_compute_symbol_series()` 僅依 `ev_status == PriceAdjustmentStatus.UNSUPPORTED_CORPORATE_ACTION.value` 決定是否允許自動重啟新區段（`awaiting_segment_restart = True`），並未區分「**維持公司法律／經濟主體連續性之不支援資本變動**（如 `RIGHTS_ISSUE`、缺條款 `CAPITAL_REDUCTION`）」與「**可能破壞主體連續性之合併事件**（`MERGER`）」。當單一股票代號出現 `MERGER`（`UNSUPPORTED_EVENT_TYPE`）時，次一交易日會被靜默開啟 `tri_segment_id = 1` 並標記 `VALID`，完全未驗證合併後是否仍屬同一存續標的或具備明確主體分離識別。
- **Reproduction procedure**：
  ```bash
  ./venv/bin/uv run pytest \
    tests/audit/p1_2b/test_golden_reference.py::test_case_o_unsupported_or_invalid_corporate_actions \
    tests/audit/exp002a/test_exp002a_1_segment_audit.py::test_audit_seg_001_merger_must_not_auto_resume_without_identity_continuity -v
  ```
- **Expected result**：
  在缺乏明確「已驗證存續主體連續性（verified identity continuity）」元資料或顯式實體分離識別（如 `entity_id` / `continuity_verified=True`）前，遇 `MERGER` 事件之標的不得自動重啟新區段，後續列須維持無效（`is_adjustment_valid=False`、`tri_segment_id=-1`、`total_return_index=NaN`），直到主體連續性獲明確驗證或分離為新標的。
- **Actual result**：
  兩項測試皆 **FAIL**：`d[2]`（合併後次一交易日）靜默產出 `is_adjustment_valid=True, tri_segment_id=1, total_return_index=100.0`。
- **Financial impact**：
  全市場 2015+ 歷史回補涵蓋多起台股合併、吸收合併、控股換股或借殼重組案例；若未驗證主體連續性即在同一個 `symbol` 上自動開啟新區段，會把不同經濟主體之報酬歷史錯誤歸屬於同一標的，扭曲長期統計、樣本年齡計算與回測部位追蹤。
- **Recommended fix**：
  1. 在 `compose_chronological_events()` 或事件檢核中將 `MERGER`（未帶已驗證連續性旗標者）與一般可重啟之不支援事件區分（例如獨立標記或歸入 `unresolved_broken_status`，不設 `awaiting_segment_restart=True`）。
  2. 若未來支援存續合併分段重啟，須透過明確且具審計軌跡之欄位（例如 `security_master` / `corporate_actions` 上之主體連續性驗證旗標或 `entity_id`）顯式核准。
- **Required regression test**：
  - `tests/audit/p1_2b/test_golden_reference.py::test_case_o_unsupported_or_invalid_corporate_actions[MERGER-...]`
  - `tests/audit/exp002a/test_exp002a_1_segment_audit.py::test_audit_seg_001_merger_must_not_auto_resume_without_identity_continuity`

---

## AUDIT-EXP002A1-002

- **Issue ID**：`AUDIT-EXP002A1-002`
- **Severity**：**P1（High）**
- **Production source location**：
  - [adjustments.py](file:///home/tsshih/mygits/quant/src/twquant/data/adjustments.py#L1237-L1268)（`compute_incremental_adjusted_and_total_return`）
- **Root cause**：
  在 `compute_incremental_adjusted_and_total_return()` 中，第 1238–1245 行雖正確自 `clean_prefix` 萃取出 `unresolved_status`（如 `UNVERIFIED_CORPORATE_ACTIONS`），但緊接在第 1251–1255 行：
  ```python
  valid_close_rows = clean_prefix[clean_prefix["raw_close"].notna() & (clean_prefix["raw_close"] > 0)]
  if valid_close_rows.empty:
      init_state = None
  ```
  當 `clean_prefix` 僅包含停牌／缺收盤價列（`raw_close = NaN`）且該列已因缺公司行動覆蓋被標為 `UNVERIFIED_CORPORATE_ACTIONS` 時，`valid_close_rows.empty` 為 `True`，導致 `init_state = None` 而**完全丟棄 `unresolved_status`**！隨後 `_compute_symbol_series()` 處理 `tail_prices`（次日 `d[1]` 若具備覆蓋與有效收盤價）時，誤以為這是乾淨起點，將 `d[1]` 標記為 `VALID / tri_segment_id=0 / total_return_index=100.0`，違反「缺覆蓋不得自動恢復」契約並與全量計算結果分歧。
- **Reproduction procedure**：
  ```bash
  ./venv/bin/uv run pytest \
    tests/audit/exp002a/test_exp002a_1_segment_audit.py::test_audit_seg_002_incremental_parity_when_initial_bar_is_halted_and_uncovered -v
  ```
- **Expected result**：
  增量計算結果須與全量計算位元級一致：`d[1]` 維持 `is_adjustment_valid=False`、`tri_segment_id=-1`、`adjustment_status="UNVERIFIED_CORPORATE_ACTIONS"`、`total_return_index=NaN`。
- **Actual result**：
  測試 **FAIL**：全量輸出 `d[1]` 為 `UNVERIFIED_CORPORATE_ACTIONS`（`is_adjustment_valid=False, seg=-1, TRI=NaN`），增量卻靜默翻轉為 `VALID`（`is_adjustment_valid=True, seg=0, TRI=100.0`）。
- **Financial impact**：
  若單股上市初期或歷史起始窗首日即為停牌且尚未補齊公司行動覆蓋，後續每日增量同步將靜默產出 `VALID` 總報酬序列，繞過覆蓋閘道並破壞全量／增量等價保證。
- **Recommended fix**：
  在 `valid_close_rows.empty` 分支中，若 `unresolved_status is not None`，必須傳入攜帶 `unresolved_broken_status=unresolved_status` 之 `init_state`（或直接退回全量重算該標的），絕不可將 `init_state` 重設為 `None`。
- **Required regression test**：
  - `tests/audit/exp002a/test_exp002a_1_segment_audit.py::test_audit_seg_002_incremental_parity_when_initial_bar_is_halted_and_uncovered`

---

## AUDIT-EXP002A1-003

- **Issue ID**：`AUDIT-EXP002A1-003`
- **Severity**：**P2（Medium）**
- **Production source location**：
  - [adjustments.py](file:///home/tsshih/mygits/quant/src/twquant/data/adjustments.py#L965-L1111)（`_find_earliest_dirty_index`）
- **Root cause**：
  `_find_earliest_dirty_index()` 接受 `allow_segment_recovery: bool = True` 參數但**函式本體從未使用該參數**。若 `existing_derived` 以 `allow_segment_recovery=True` 建置（包含 `seg=1` 恢復列），隨後呼叫端以 `allow_segment_recovery=False` 執行增量更新，`_find_earliest_dirty_index()` 回傳 `None`，保留舊有 `seg=1` 列，僅將新增尾端列標為 `UNSUPPORTED_CORPORATE_ACTION`，產出 `[0, -1, 1, -1]` 之矛盾狀態，與全量結果 `[0, -1, -1, -1]` 不一致（反向 `False -> True` 亦同，會因 `clean_prefix` 已標破段而殘留無效列）。
- **Reproduction procedure**：
  ```bash
  ./venv/bin/uv run pytest \
    tests/audit/exp002a/test_exp002a_1_segment_audit.py::test_audit_seg_003_incremental_parity_on_allow_segment_recovery_toggle -v
  ```
- **Expected result**：
  切換 `allow_segment_recovery` 參數時，增量輸出須與同參數之全量重算完全一致（`[0, -1, -1, -1]`）。
- **Actual result**：
  測試 **FAIL**：增量輸出 `tri_segment_id = [0, -1, 1, -1]`（`d[2]` 仍留 `VALID`、`d[3]` 卻變 `UNSUPPORTED_CORPORATE_ACTION`），與全量 `[0, -1, -1, -1]` 嚴重分歧。
- **Financial impact**：
  呼叫端若於分段模式與舊契約對照模式間切換增量計算，將產出內部不一致的混合序列。
- **Recommended fix**：
  在 `_find_earliest_dirty_index()` 中，若 `not allow_segment_recovery` 且 `prev_df` 存在任何 `tri_segment_id > 0` 列，立即回傳最早該列（或最早不支援列）索引；若 `allow_segment_recovery` 且存在緊接於 `UNSUPPORTED_CORPORATE_ACTION` 之後卻未重啟之有效收盤列，亦標髒重算。
- **Required regression test**：
  - `tests/audit/exp002a/test_exp002a_1_segment_audit.py::test_audit_seg_003_incremental_parity_on_allow_segment_recovery_toggle`

---

## AUDIT-EXP002A1-004

- **Issue ID**：`AUDIT-EXP002A1-004`
- **Severity**：**P2（Medium）**
- **Production source location**：
  - [adjustments.py](file:///home/tsshih/mygits/quant/src/twquant/data/adjustments.py#L1037-L1048)（`_find_earliest_dirty_index`）
- **Root cause**：
  `_find_earliest_dirty_index()` 僅比對 `(open, high, low, close)`、公司行動與覆蓋狀態，**未比對 `market`（及 `currency`/`available_at`）欄位是否變更**。當某標的歷史列均位於合法研究市場內（如 `TPEX` 與 `TWSE`），但 `security_master` 修訂歷史轉板日期並對 `daily_prices` 執行市場重分類（`TPEX -> TWSE`）後，以預設 `incremental=True` 重建 `total_return_prices` 時，`_find_earliest_dirty_index()` 判定為乾淨，導致歷史 `total_return_prices.market` 永久停留在舊市場別 `TPEX` 而與全量計算結果（`TWSE`）分歧。
- **Reproduction procedure**：
  ```bash
  ./venv/bin/uv run pytest \
    tests/audit/exp002a/test_exp002a_1_segment_audit.py::test_audit_seg_004_incremental_parity_on_historical_market_reclassification -v
  ```
- **Expected result**：
  `daily_prices.market` 歷史修正後，增量輸出之 `market` 欄位須與全量計算完全一致（`['TWSE', 'TWSE', 'TWSE']`）。
- **Actual result**：
  測試 **FAIL**：增量輸出 `['TPEX', 'TPEX', 'TWSE']`，與全量 `['TWSE', 'TWSE', 'TWSE']` 不符。
- **Financial impact**：
  上櫃轉上市（`TPEX -> TWSE`）或歷史市場別勘誤後，若走增量建置，`total_return_prices.market` 會與 `daily_prices.market` 不同步，影響按市場別分層檢定或嚴格 `research_markets=("TWSE",)` 過濾結果。
- **Recommended fix**：
  在 `_find_earliest_dirty_index()` 的逐列檢查加入 `market`（大小寫正規化比對）及 `currency` 變更偵測，發現差異即回傳 `i`。
- **Required regression test**：
  - `tests/audit/exp002a/test_exp002a_1_segment_audit.py::test_audit_seg_004_incremental_parity_on_historical_market_reclassification`

---

## AUDIT-EXP002A1-005

- **Issue ID**：`AUDIT-EXP002A1-005`
- **Severity**：**P2（Medium）**
- **Production source location**：
  - [validator.py](file:///home/tsshih/mygits/quant/src/twquant/data/validator.py#L1231-L1277)（`DataValidator._check_total_return_prices`）
- **Root cause**：
  `DataValidator._check_total_return_prices()` 僅先濾出有效列 `valid_g = grp[grp["_seg_num"] >= 0]` 再檢核相鄰有效列非遞減（`seg_vals[k] < seg_vals[k - 1]`）。若兩段有效資料之間存在 `UNSUPPORTED_CORPORATE_ACTION`（`tri_segment_id = -1`），但毀損／異常資料於斷點後仍沿用同一個 `tri_segment_id`（例如 `[0, -1, 0, 0]`），濾掉 `-1` 後剩下 `[0, 0, 0]` 仍滿足非遞減，**`DataValidator` 輸出 `0` 筆 `ERROR` 並放行**，無法防範「重連無關歷史區段」之資料毀損。
- **Reproduction procedure**：
  ```bash
  ./venv/bin/uv run pytest \
    tests/audit/exp002a/test_exp002a_1_segment_audit.py::test_audit_seg_005_validator_must_reject_reconnected_segment_across_break -v
  ```
- **Expected result**：
  當單一標的在出現 `UNSUPPORTED_CORPORATE_ACTION`（或 `INVALID_EVENT` / `UNVERIFIED_CORPORATE_ACTIONS`）列之後再次出現有效列且沿用相同（或更小）之 `tri_segment_id` 時，`DataValidator` 必須發出 `ERROR`（例如 `tri_segment_reconnected_across_discontinuity`）。（註：純粹停牌 `MISSING_PRICE` 允許延續同一 `tri_segment_id`。）
- **Actual result**：
  測試 **FAIL**：對 `[0, -1(UNSUPPORTED_CORPORATE_ACTION), 0, 0]` 毀損表，`DataValidator` 發出 **`0` 筆 `ERROR`**（僅有 1 筆一般 `WARNING`）。
- **Financial impact**：
  若外部資料匯入、手動修補或未來程式碼重構不慎導致斷點後未遞增 `tri_segment_id`，`DataValidator` 無法充當最後防線攔截跨斷點偽報酬計算。
- **Recommended fix**：
  在 `validator.py` 的逐標的迴圈中依時間順序追蹤是否已歷經 `UNSUPPORTED_CORPORATE_ACTION` 斷點（記錄斷點前最新有效 `last_valid_seg`）；斷點後出現的任何有效列，其 `tri_segment_id` 必須**嚴格大於** `last_valid_seg`，否則記錄 `ValidationSeverity.ERROR`。同時檢核若出現 `INVALID_EVENT` 或 `UNVERIFIED_CORPORATE_ACTIONS` 後不得再出現任何有效區段。
- **Required regression test**：
  - `tests/audit/exp002a/test_exp002a_1_segment_audit.py::test_audit_seg_005_validator_must_reject_reconnected_segment_across_break`
