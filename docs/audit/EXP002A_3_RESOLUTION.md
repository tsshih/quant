# EXP002A.3 — 分段總報酬指數（Segmented TRI）缺陷修復報告（RESOLUTION）

- **完成日期**：2026-12-24（Asia/Taipei）
- **對應稽核文件**：[EXP002A_1_SEGMENT_AUDIT.md](EXP002A_1_SEGMENT_AUDIT.md)、[EXP002A_1_SEGMENT_ISSUES.md](EXP002A_1_SEGMENT_ISSUES.md)
- **修復範圍**：完整修復全部 5 項生產缺陷（`AUDIT-EXP002A1-001` ～ `005`），並通過原本失敗之 **6 / 6 項** TRI／segment 獨立稽核測試（**零修改 `tests/audit/*`**）。
- **隔離與邊界確認**：
  - 未修改 `./data`（raw 與 processed SHA-256 前後 100% 一致）與 `outputs/exp001_momentum/baseline_2024_2025/`。
  - 未修改任何 `tests/audit/*` 檔案，未新增 `skip` / `xfail` / 放寬容差。
  - 未開始 Stage B 正式下載、未執行 EXP002B、未使用任何 `2026` holdout 行情。

---

## 修復總覽

| Issue ID | 嚴重度 | 修復狀態 | 對應獨立稽核測試結果 |
|---|---|---|---|
| `AUDIT-EXP002A1-001` | **P1** | **已修復** | `test_audit_seg_001_*` **PASS**；`test_case_o...[MERGER-...]` **PASS** |
| `AUDIT-EXP002A1-002` | **P1** | **已修復** | `test_audit_seg_002_*` **PASS** |
| `AUDIT-EXP002A1-003` | **P2** | **已修復** | `test_audit_seg_003_*` **PASS** |
| `AUDIT-EXP002A1-004` | **P2** | **已修復** | `test_audit_seg_004_*` **PASS** |
| `AUDIT-EXP002A1-005` | **P2** | **已修復** | `test_audit_seg_005_*` **PASS** |

---

## AUDIT-EXP002A1-001（P1）— `MERGER` 未驗證主體連續性即自動重啟新區段

- **Root cause**：
  `_compute_symbol_series()`（原 Case 5）僅判斷 `ev_status == UNSUPPORTED_CORPORATE_ACTION` 與 `allow_segment_recovery=True` 即設 `awaiting_segment_restart = True`，未區分維持單一主體連續性之不支援資本變動（如 `RIGHTS_ISSUE`、缺條款 `CAPITAL_REDUCTION`）與可能破壞經濟／法律主體連續性之合併事件（`MERGER`）。且 `normalize_corporate_actions_frame()` 亦未保留可選之主體連續性驗證旗標。
- **修正方式**：
  1. 於 [adjustments.py](../../src/twquant/data/adjustments.py) 新增 `_NON_RECOVERABLE_UNSUPPORTED_EVENT_TYPES = frozenset({"MERGER"})` 與 `_interval_allows_segment_recovery(events)`，僅在明確帶有布林 `identity_continuity_verified=True` 時才允許 `MERGER` 開啟新區段。
  2. 在 Case 5（現行區段遇事件）與 Case 4（連續不支援事件升級，如 `RIGHTS_ISSUE → MERGER`）中，若 `not _interval_allows_segment_recovery(interval_events)`，一律轉為 `unresolved_broken_status = UNSUPPORTED_CORPORATE_ACTION` 且 `awaiting_segment_restart = False`，後續列維持無效（`tri_segment_id=-1`、`is_adjustment_valid=False`、`total_return_index=NaN`）。
  3. 在 `_find_earliest_dirty_index()` 與 `compute_incremental_adjusted_and_total_return()` 同步檢查 `clean_prefix` 之 `applied_event_ids` 是否包含未驗證 `MERGER`，確保增量與全量位元級一致。
  4. 於 [corporate_actions.py](../../src/twquant/data/corporate_actions.py) `normalize_corporate_actions_frame()` 在輸入表含 `identity_continuity_verified` 欄位時予以保留，使未來具備審計軌跡的存續合併紀錄可通過 PIT 修訂去重。
- **修改檔案**：
  - [src/twquant/data/adjustments.py](../../src/twquant/data/adjustments.py)
  - [src/twquant/data/corporate_actions.py](../../src/twquant/data/corporate_actions.py)
  - [tests/unit/test_exp002a_1_tri_segments.py](../../tests/unit/test_exp002a_1_tri_segments.py)（更新原含 `MERGER` 之連續事件測試並新增 `MERGER` 阻斷斷言）
  - [tests/unit/test_exp002a_3_tri_remediation.py](../../tests/unit/test_exp002a_3_tri_remediation.py)
- **Regression test**：
  - `tests/audit/p1_2b/test_golden_reference.py::test_case_o_unsupported_or_invalid_corporate_actions[MERGER-0.0-1.0-UNSUPPORTED_EVENT_TYPE-UNSUPPORTED_CORPORATE_ACTION]`（**PASS**）
  - `tests/audit/exp002a/test_exp002a_1_segment_audit.py::test_audit_seg_001_merger_must_not_auto_resume_without_identity_continuity`（**PASS**）
  - `tests/unit/test_exp002a_3_tri_remediation.py::test_merger_blocks_auto_recovery_and_escalates_after_rights_issue`（**PASS**）
- **Before / After**：
  - **Before**：`MERGER`（`d[1]`）後，`d[2]` 靜默產出 `is_adjustment_valid=True, tri_segment_id=1, total_return_index=100.0`。
  - **After**：未驗證 `MERGER` 後，`d[1..N]` 全數維持 `is_adjustment_valid=False, tri_segment_id=-1, adjustment_status="UNSUPPORTED_CORPORATE_ACTION", total_return_index=NaN`；僅當明確提供 `identity_continuity_verified=True` 時才允許於下一可信日開啟新區段（且跨段報酬仍嚴格阻斷）。
- **Remaining limitations**：
  - 目前免費資料源尚未自動提供 `identity_continuity_verified` 證據欄位，因此實盤遭遇之 `MERGER` 一律保守阻斷不自動恢復，須待人工或權威主檔（如 MOPS 存續合併紀錄）核准。

---

## AUDIT-EXP002A1-002（P1）— 首列停牌且缺公司行動覆蓋時增量重算靜默放行

- **Root cause**：
  `compute_incremental_adjusted_and_total_return()` 在 `valid_close_rows.empty` 時直接設定 `init_state = None`，遺失已自 `clean_prefix` 萃取的 `unresolved_status`（如 `UNVERIFIED_CORPORATE_ACTIONS`），導致 `tail_prices` 次日被誤當乾淨起點而輸出 `VALID / tri_segment_id=0 / TRI=100.0`。
- **修正方式**：
  在 [adjustments.py](../../src/twquant/data/adjustments.py) `valid_close_rows.empty` 分支中，若 `unresolved_status is not None`，改為建構攜帶 `unresolved_broken_status=unresolved_status` 與 `current_segment_id=current_seg_id` 的 `init_state`（`prev_valid_date=None, prev_valid_close=None, awaiting_segment_restart=False`）；並於 `_find_earliest_dirty_index()` 同步處理首列未覆蓋後的停牌列檢核。
- **修改檔案**：
  - [src/twquant/data/adjustments.py](../../src/twquant/data/adjustments.py)
  - [tests/unit/test_exp002a_3_tri_remediation.py](../../tests/unit/test_exp002a_3_tri_remediation.py)
- **Regression test**：
  - `tests/audit/exp002a/test_exp002a_1_segment_audit.py::test_audit_seg_002_incremental_parity_when_initial_bar_is_halted_and_uncovered`（**PASS**）
  - `tests/unit/test_exp002a_3_tri_remediation.py::test_initial_halted_uncovered_bar_preserves_unverified_in_incremental`（**PASS**）
- **Before / After**：
  - **Before**：首列 `d[0]` 停牌且缺覆蓋時，全量 `d[1]` 為 `UNVERIFIED_CORPORATE_ACTIONS / seg=-1`，增量卻翻轉為 `VALID / seg=0 / TRI=100.0`。
  - **After**：增量與全量位元級一致，`d[1..N]` 全數維持 `UNVERIFIED_CORPORATE_ACTIONS / seg=-1 / TRI=NaN`。
- **Remaining limitations**：
  - 無；須待缺漏期間之公司行動覆蓋補齊後重新建置才會解除封鎖。

---

## AUDIT-EXP002A1-003（P2）— `_find_earliest_dirty_index()` 忽略 `allow_segment_recovery` 模式切換

- **Root cause**：
  `_find_earliest_dirty_index()` 接受 `allow_segment_recovery` 參數但未使用，切換 `True -> False` 時保留既有 `seg=1` 列，切換 `False -> True` 時亦未重新啟動應重啟之區段；且合併 `clean_prefix` 與 `tail_rows` 時 `applied_event_ids` 可能產生 `object` vs `StringDtype` 型別差異。
- **修正方式**：
  1. 在 `_find_earliest_dirty_index()` 逐列追蹤 `expect_awaiting_restart` 與 `expect_unresolved_status` 狀態機：
     - 當 `not allow_segment_recovery` 且 `e_seg_int > 0` 立即回傳髒索引 `i`（偵測 `True -> False`）。
     - 當 `expect_awaiting_restart` 且區間事件 `VALID`，若 `not e_valid` 或 `e_seg_int <= 0` 立即回傳髒索引 `i`（偵測 `False -> True`）。
     - 當 `expect_unresolved_status is not None`，若 `e_valid` 或 `e_seg_int >= 0` 或狀態不符立即回傳髒索引 `i`。
  2. 在 `compute_incremental_adjusted_and_total_return()` 合併輸出前統一 `applied_event_ids` 之 pandas 型別推斷，保證與全量結果 `assert_frame_equal` 嚴格位元級相等。
- **修改檔案**：
  - [src/twquant/data/adjustments.py](../../src/twquant/data/adjustments.py)
  - [tests/unit/test_exp002a_3_tri_remediation.py](../../tests/unit/test_exp002a_3_tri_remediation.py)
- **Regression test**：
  - `tests/audit/exp002a/test_exp002a_1_segment_audit.py::test_audit_seg_003_incremental_parity_on_allow_segment_recovery_toggle`（**PASS**）
  - `tests/unit/test_exp002a_3_tri_remediation.py::test_allow_segment_recovery_toggle_both_directions`（**PASS**）
- **Before / After**：
  - **Before**：`True -> False` 增量輸出 `[0, -1, 1, -1]`，與全量 `[0, -1, -1, -1]` 嚴重分歧。
  - **After**：`True -> False`（`[0, -1, -1, -1, -1]`）與 `False -> True`（`[0, -1, 1, 1, 1]`）雙向切換皆與全量計算位元級一致。
- **Remaining limitations**：
  - 無。

---

## AUDIT-EXP002A1-004（P2）— 增量未偵測歷史市場別與中繼欄位異動

- **Root cause**：
  `_find_earliest_dirty_index()` 僅比對 OHLC、事件與覆蓋狀態，未比對 `market`、`currency`、`research_eligible`、`available_at`，導致如 `TPEX -> TWSE` 轉板日期勘誤後增量輸出保留陳舊 `market` 標籤。
- **修正方式**：
  在 [adjustments.py](../../src/twquant/data/adjustments.py) `_find_earliest_dirty_index()` 新增 `_norm_upper_str()` 與 `_timestamps_equal()`（UTC 正規化比較），於逐列檢核中比對 `market`、`currency`、`research_eligible` 與 `available_at`，任一變更立即回傳 `i` 觸發重算。
- **修改檔案**：
  - [src/twquant/data/adjustments.py](../../src/twquant/data/adjustments.py)
  - [tests/unit/test_exp002a_3_tri_remediation.py](../../tests/unit/test_exp002a_3_tri_remediation.py)
- **Regression test**：
  - `tests/audit/exp002a/test_exp002a_1_segment_audit.py::test_audit_seg_004_incremental_parity_on_historical_market_reclassification`（**PASS**）
  - `tests/unit/test_exp002a_3_tri_remediation.py::test_incremental_detects_market_and_available_at_reclassification`（**PASS**）
- **Before / After**：
  - **Before**：`TPEX -> TWSE` 歷史重分類後，增量輸出 `['TPEX', 'TPEX', 'TWSE']`。
  - **After**：增量偵測第 0 列市場異動並完整重算，輸出 `['TWSE', 'TWSE', 'TWSE']`，與全量結果位元級一致。
- **Remaining limitations**：
  - 若未來 `total_return_prices` 新增其他源自 `daily_prices` 的可變中繼欄位，仍須同步納入 `_find_earliest_dirty_index()` 比對。

---

## AUDIT-EXP002A1-005（P2）— `DataValidator` 未攔截跨斷點重用之 `tri_segment_id`

- **Root cause**：
  `DataValidator._check_total_return_prices()` 先濾出 `tri_segment_id >= 0` 之有效列再檢核非遞減，對 `[0, -1(UNSUPPORTED), 0, 0]` 這類毀損資料濾除 `-1` 後僅見 `[0, 0, 0]`，因此輸出 `0` 筆 `ERROR`。
- **修正方式**：
  在 [validator.py](../../src/twquant/data/validator.py) 改為按時間順序走訪單一標的**全部列**，追蹤 `last_valid_seg`、`saw_discontinuity_since_valid`（遇 `UNSUPPORTED_CORPORATE_ACTION` 置位）與 `saw_unresolved`（遇 `UNVERIFIED_CORPORATE_ACTIONS` / `INVALID_EVENT` 置位）：
  - 若 `saw_discontinuity_since_valid` 後出現有效列且 `sv <= last_valid_seg` → 發出 `ERROR`（`tri_segment_reconnected_across_discontinuity`）。
  - 若 `saw_unresolved` 後出現任何有效列 → 發出 `ERROR`（`tri_segment_recovered_after_unresolved`）。
  - 純粹停牌（`MISSING_PRICE` / `MISSING_EX_DATE_PRICE`）保留上述旗標不誤報，合法延續同一 `tri_segment_id`。
- **修改檔案**：
  - [src/twquant/data/validator.py](../../src/twquant/data/validator.py)
  - [tests/unit/test_exp002a_3_tri_remediation.py](../../tests/unit/test_exp002a_3_tri_remediation.py)
- **Regression test**：
  - `tests/audit/exp002a/test_exp002a_1_segment_audit.py::test_audit_seg_005_validator_must_reject_reconnected_segment_across_break`（**PASS**）
  - `tests/unit/test_exp002a_3_tri_remediation.py::test_validator_rejects_reconnected_and_post_unresolved_segments`（**PASS**）
- **Before / After**：
  - **Before**：`[0, -1(UNSUPPORTED), 0, 0]` 輸出 `0` 筆 `ERROR` 放行。
  - **After**：精確攔截並發出 `ERROR`（`tri_segment_reconnected_across_discontinuity`）；同時攔截 `UNVERIFIED_CORPORATE_ACTIONS`／`INVALID_EVENT` 後之非法恢復（`tri_segment_recovered_after_unresolved`），而合法停牌 `[0, -1(MISSING_PRICE), 0, 0]` 與合法重啟 `[0, -1(UNSUPPORTED), 1, 1]` 仍維持 `0` `ERROR`。
- **Remaining limitations**：
  - `DataValidator` 僅檢核 `total_return_prices` 表身之區段順序與狀態一致性；若單一公司事件表未併傳，無法單靠 `total_return_prices` 反查該 `UNSUPPORTED_CORPORATE_ACTION` 是否屬未驗證 `MERGER`（由計算層 `AUDIT-EXP002A1-001` 防護）。
