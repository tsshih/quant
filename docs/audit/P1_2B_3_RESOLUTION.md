# TWQuant Phase 1.2B.3 最終定向正確性修復報告 (`P1_2B_3_RESOLUTION.md`)

- **修復日期**：2026-12-22
- **修復範圍**：精準解決最終獨立複稽核報告 ([P1_2B_FINAL_AUDIT.md](P1_2B_FINAL_AUDIT.md)、[P1_2B_FINAL_ISSUES.md](P1_2B_FINAL_ISSUES.md)) 中 8 項核心正確性缺陷：**`AUDIT-1.2B-FINAL-001` ~ `AUDIT-1.2B-FINAL-008`**。
- **延後項目**：`AUDIT-1.2B-FINAL-009`（P3，本機 `./data` `valuations v0002` / `corporate_actions v0003` 重同步補齊 `raw_*` 欄位衛生項）依 Phase 1.2B.3 範圍延後至下次連線回補／P1.2C；未新增大型隨機測試框架，未進入 Phase 1.2C 或 Factor/Portfolio/Backtesting 實作。
- **稽核保全承諾**：全部既有獨立稽核測試（`tests/audit/test_*.py`、`tests/audit/p1_2b/*`、`tests/audit/p1_2b_final/*`）與全部既有獨立稽核報告（`docs/audit/*`）皆**零修改、零跳過、零弱化**。

---

## 一、問題修復總覽矩陣

| Issue ID | 嚴重度 | 摘要 | 修復前狀態 | 修復後狀態 | 對應獨立稽核測試（`tests/audit/p1_2b_final/`） | 新增單元回歸測試（`tests/unit/test_p1_2b_3_repairs.py`） |
|---|---|---|---|---|---|---|
| **AUDIT-1.2B-FINAL-001** | P1 | 歷史面額單一今日快照回溯與顯式 `par_values` 繞過防呆 | FAIL（2 項測試失敗） | **FIXED** | `test_audit_new_001_*`, `test_audit_new_001b_*` (PASS) | `test_final_001_historical_verified_par_value_vs_current_snapshot_and_explicit_override` |
| **AUDIT-1.2B-FINAL-002** | P1 | `compute_open_to_open_holding_return(as_of=...)` 漏濾未來價格 | FAIL | **FIXED** | `test_audit_new_002_*` (PASS) | `test_final_002_open_to_open_as_of_cutoff_entry_intraday_and_after_close` |
| **AUDIT-1.2B-FINAL-003** | P1 | 非交易日／停牌日公司行動覆蓋缺口漏檢 | FAIL | **FIXED** | `test_audit_new_003_*` (PASS) | `test_final_003_coverage_covers_interval_adjacent_overlapping_gaps_and_empty` |
| **AUDIT-1.2B-FINAL-004** | P1 | 從未抓取公司行動或 0 有效列衍生表誤報 `total_return_ready=True` | FAIL（2 項測試失敗） | **FIXED** | `test_audit_new_004_*`, `test_audit_new_004b_*` (PASS) | `test_final_004_readiness_distinguishes_documented_unsupported_vs_unverified_and_zero_valid` |
| **AUDIT-1.2B-FINAL-005** | P1 | `_is_materialized_tr_pit_compatible()` 漏檢相依版本且無 CA 時繞過 | FAIL | **FIXED** | `test_audit_new_005_*` (PASS) | `test_final_005_materialized_tr_invalidation_for_every_dependency` |
| **AUDIT-1.2B-FINAL-006** | P2 | 增量計算忽略尾端停牌日新事件與 `base_index` 變更 | FAIL | **FIXED** | `test_audit_new_006_*` (PASS) | `test_final_006_incremental_invalidation_trailing_halt_base_index_and_missing_status` |
| **AUDIT-1.2B-FINAL-007** | P2 | 同權威同版號公司行動去重欠缺確定性平手打破鍵 | FAIL | **FIXED** | `test_audit_new_007_*` (PASS) | `test_final_007_deduplicate_permutation_invariance_and_conflict_warning` |
| **AUDIT-1.2B-FINAL-008** | P1 | 全量重建呼叫 `upsert_incremental()` 致陳舊／不合格列永久殘留 | FAIL | **FIXED** | `test_audit_new_008_*` (PASS) | `test_final_008_full_empty_and_partial_rebuild_semantics_preserve_raw` |
| **AUDIT-1.2B-FINAL-009** | P3 | 本機落地資料與新版 `raw_*` 溯源欄位重同步 | DEFERRED | **DEFERRED** | — | —（留待 P1.2C／下次連線回補） |

---

## 二、逐項根因、最小修復與前後對照

### 1. `AUDIT-1.2B-FINAL-001`（P1）— 歷史面額防呆強化

- **根因**：
  1. `TWSEProvider`（`t187ap03_L`）與 `TPExProvider`（`mopsfin_t187ap03_O`）僅回傳今日單一快照面額，卻將其寫入 `effective_date = listing_date`。若 `面額變更` 分割發生於同步區間外（如僅同步 2024 年 `4763`），系統無法區分今日快照與歷史已驗證面額，誤以新 1 元面額驗證舊 10 元時期股票股利，造成 10 倍比例失真。
  2. 顯式傳入 `FinMindProvider(par_values=...)` 會直接在 parser 提前將股票股利標記 `VERIFIED`，而 `DataSyncPipeline._resolve_stock_dividend_par_values()` 先前只檢查 `UNSUPPORTED_MISSING_TERMS` 列，導致同批次已偵測到 `面額變更` 時無法攔截降級。
- **最小實作修改**：
  - `src/twquant/data/schemas.py`：`SECURITY_MASTER.string_columns` 新增 `par_value_provenance`。
  - `src/twquant/data/providers.py`：`TWSEProvider._fetch_security_master()` 與 `TPExProvider._fetch_security_master()` 將即時 OpenAPI 面額標記為 `par_value_provenance="CURRENT_SNAPSHOT"`（無值則 `"UNKNOWN"`）。
  - `src/twquant/data/sync.py`（`_resolve_stock_dividend_par_values()`）：
    - 在檢查 `security_master` 前先掃描全部 `面額變更` 分割紀錄，對所有含 `raw_stock_twd=` 之 `STOCK_DIVIDEND` 列（包含顯式 `par_values` 已標 `VERIFIED` 者）執行歷史面額變更檢核；若存在後續 `面額變更` 且無跨變更點之多列歷史面額時程，強制降級為 `UNSUPPORTED_MISSING_TERMS`（`NaN`）。
    - 對單一 `CURRENT_SNAPSHOT` 非 10 元面額（`abs(par - 10.0) > 1e-9` 且 `par_value_provenance != "HISTORICAL_VERIFIED"` 且無多列歷史面額時程）拒絕靜默轉為 `VERIFIED`，保留 `UNSUPPORTED_MISSING_TERMS` 與診斷標籤 `unsupported_unverified_snapshot_par_value`。
- **回歸測試**：
  - 獨立稽核：`test_audit_new_001_current_snapshot_par_value_must_not_silently_verify_pre_change_dividend`、`test_audit_new_001b_explicit_par_values_bypasses_same_fetch_par_change_guard`、`test_par_value_10_to_1_transition_with_multi_row_history_and_missing_history`。
  - 新增單元測試：`test_final_001_historical_verified_par_value_vs_current_snapshot_and_explicit_override`。
- **前後結果**：
  - 修復前：單一快照回溯輸出錯誤 `VERIFIED (ratio=2.4978)`；顯式 `par_values` 繞過同批次 `面額變更` 防呆（2 FAIL）。
  - 修復後：單一 `CURRENT_SNAPSHOT` 非 10 元與無歷史時程之顯式 `par_values` 皆阻斷為 `UNSUPPORTED_MISSING_TERMS (NaN)`；具 `HISTORICAL_VERIFIED` 或完整多列歷史面額時程者正常 `VERIFIED`（PASS）。
- **殘餘限制**：若一檔股票歷史上曾變更為非 10 元後又改回 10 元且變更事件未在已同步區間內，仍須於全市場回補時導入官方全歷史 `TWSE TWTB8U`／面額變更清單以建立完整多列 `HISTORICAL_VERIFIED` 歷史面額表。

---

### 2. `AUDIT-1.2B-FINAL-002`（P1）— `compute_open_to_open_holding_return()` `as_of` PIT 一致性

- **根因**：`compute_open_to_open_holding_return()` 僅將 `as_of` 傳遞給 `deduplicate_corporate_actions()`，未對 `daily_prices` 執行 `date <= as_of.date()` 與 `available_at <= as_of` 截斷，導致查詢早於 `exit_date` 之 `as_of` 時仍讀取未來開盤價。
- **最小實作修改**：
  - `src/twquant/data/adjustments.py`（`compute_open_to_open_holding_return()`）：當 `as_of is not None` 時，先以 `date <= cutoff.date()` 與 `available_at IS NOT NULL AND available_at <= cutoff` 過濾 `work_prices`，再進入進／出場 bar 查找；若進場或出場價格尚未可用，回傳明確無效結果（`is_valid=False`, `status="MISSING_ENTRY_PRICE"` / `"MISSING_EXIT_PRICE"`）。
- **回歸測試**：
  - 獨立稽核：`test_audit_new_002_open_to_open_as_of_must_filter_future_prices`。
  - 新增單元測試：`test_final_002_open_to_open_as_of_cutoff_entry_intraday_and_after_close`（驗證進場前、出場當日盤中 `10:00 < 13:30`、收盤後三個邊界）。
- **前後結果**：
  - 修復前：傳入 `as_of = 2024-06-04 13:30` 仍洩漏 `2024-06-05` 未來開盤價（FAIL）。
  - 修復後：精確阻斷未來與盤中尚未收盤之價格 bar，回傳 `MISSING_EXIT_PRICE`／`MISSING_ENTRY_PRICE`（PASS）。
- **殘餘限制**：無；研究特徵觀測截斷（`MarketDataView`）與未來標籤計算（`compute_open_to_open_holding_return`）維持嚴格邊界隔離。

---

### 3. `AUDIT-1.2B-FINAL-003`（P1）— 完整半開區間覆蓋度檢核

- **根因**：`_compute_symbol_series()` 與 `compute_open_to_open_holding_return()` 先前僅檢驗存在價格列之交易日 `covers_date(row_date)`，忽略相鄰有效交易日間之非交易日（如颱風休市日或個股停牌日）覆蓋缺口，導致落於休市／停牌日之除權息事件可能遭靜默遺漏。
- **最小實作修改**：
  - `src/twquant/data/coverage.py`：於 `CoverageAssessment` 新增 `covers_interval(start_exclusive: date | None, end_inclusive: date) -> bool`，驗證 `(start_exclusive, end_inclusive]` 區間內**所有日曆日**（含非交易日與停牌日）於全數 `required_capabilities` 皆無缺口（`compute_missing_intervals(start_exclusive + 1 day, end_inclusive, self.covered_intervals) == ()`）。
  - `src/twquant/data/adjustments.py`：`_compute_symbol_series()`、`_find_earliest_dirty_index()` 與 `compute_open_to_open_holding_return()` 一律改用 `covers_interval(prev_valid_date, row_date)` 與 `covers_interval(entry_date, exit_date)`。
- **回歸測試**：
  - 獨立稽核：`test_audit_new_003_coverage_gap_on_non_trading_ex_date_must_not_mark_resumption_valid`。
  - 新增單元測試：`test_final_003_coverage_covers_interval_adjacent_overlapping_gaps_and_empty`（涵蓋相鄰區間、重疊區間、單日休市缺口、零事件權威空回應）。
- **前後結果**：
  - 修復前：`(2024-07-23, 2024-07-26]` 中 `2024-07-24..25` 未覆蓋仍誤標 `2024-07-26` 為 `VALID`（FAIL）。
  - 修復後：收盤對收盤與開盤對開盤皆準確標記 `UNVERIFIED_CORPORATE_ACTIONS`（PASS）。
- **殘餘限制**：無。

---

### 4. `AUDIT-1.2B-FINAL-004`（P1）— 嚴格覆蓋度與就緒度強制閘道

- **根因**：
  1. `build_total_return_prices()` 與 CLI（`download --build-total-return`、`build-total-return`）未對從未抓取之 `corporate_actions` 強制覆蓋檢查；`DataValidator.validate_storage()` 在缺乏 `_coverage.json` 且無 `_watermarks.json` 時亦跳過檢核，使從未下載公司行動之儲存庫產出 `VALID` 總報酬並誤報 `total_return_ready=True`。
  2. 即使全部列皆為 `UNVERIFIED_CORPORATE_ACTIONS`（0 筆有效列），`DataValidator` 因僅記錄 `WARNING` 而仍回報 `total_return_ready=True`。
- **最小實作修改**：
  - `src/twquant/cli.py`：`download --build-total-return` 與 `build-total-return` 一律傳遞 `require_coverage=True`。
  - `src/twquant/data/sync.py`（`_evaluate_corporate_actions_coverage()`、`build_total_return_prices()`）：`require_coverage: bool | None = None` 於 `_coverage.json` 存在、`_watermarks.json` 存在、`corporate_actions` 從未同步（`not has_ca_rows`）或顯式 `require_coverage=True` 時皆強制啟用覆蓋閘道。
  - `src/twquant/data/loader.py`（`_compute_pit_total_return_prices()`）：於 `not has_ca_ds` 時同步啟用 `NOT_FETCHED` 覆蓋判定，避免即時計算路徑繞過。
  - `src/twquant/data/validator.py`（`validate_storage()`）：對 `source == "twquant_adjustments"` 之 `total_return_prices`，當 `corporate_actions` 從未抓取（`not has_ca_ds`）亦必執行覆蓋檢核；對含 `UNVERIFIED_CORPORATE_ACTIONS` 列或 `valid_row_count == 0` 之衍生表強制輸出診斷並將 `research_ready`、`total_return_ready`、`adjusted_price_ready` 設為 `False`（同時保留已驗證覆蓋下之文件化不支援事件如 `2888` 現金增資／`3481` 減資不誤傷有效標的與有效前段列）。
- **回歸測試**：
  - 獨立稽核：`test_audit_new_004_all_unverified_total_return_dataset_must_not_report_total_return_ready`、`test_audit_new_004b_never_fetched_corporate_actions_must_not_produce_valid_ready_tri`。
  - 新增單元測試：`test_final_004_readiness_distinguishes_documented_unsupported_vs_unverified_and_zero_valid`（含 `CliRunner` 驗證 `twquant build-total-return`）。
- **前後結果**：
  - 修復前：從未同步 CA 或 100% 未驗證表皆回報 `total_return_ready=True`（2 FAIL）。
  - 修復後：兩情境皆阻斷為 `total_return_ready=False` 與 `UNVERIFIED_CORPORATE_ACTIONS`，且既有本機 9 檔驗證維持 `total_return=True`（PASS）。
- **殘餘限制**：既有單元／稽核測試中以 `storage.upsert_incremental()` 直接寫入 `daily_prices` 與 `corporate_actions` 雙表而未寫 `_coverage.json` 的離線合成測試，在 `require_coverage=None` 下仍保留向後相容；生產 CLI 與所有新流程一律強制 `require_coverage=True`。

---

### 5. `AUDIT-1.2B-FINAL-005`（P1）— 預計算 `total_return_prices` 相依版本失效修補

- **根因**：
  1. `PointInTimeDataLoader._is_materialized_tr_pit_compatible()` 在 `if not has_ca:` 時直接 `return True`，完全繞過 `daily_prices_version`、`security_master_version` 與 `research_markets` 檢核。
  2. 實作遺漏 `security_master_version` 比對與遲到歷史 `daily_prices` 列（`date < cutoff.date() AND available_at > cutoff`）檢查。
  3. 單元回歸測試另發現 `ParquetDuckDBStorage.write()` 僅以 `content_sha256` 判斷冪等，當 `total_return_prices` 重建後數值列未變但相依 metadata（如 `corporate_actions_coverage_sha256`）更新時，會跳過寫入新版 manifest 致相依雜湊殘留舊值。
- **最小實作修改**：
  - `src/twquant/data/loader.py`（`_is_materialized_tr_pit_compatible()`）：對 `source == "twquant_adjustments"` 無論 `corporate_actions` 是否存在，一律依序驗證 `daily_prices_version`、`security_master_version`、`corporate_actions_version`、`corporate_actions_coverage_sha256`、`research_markets` 及歷史遲到價格列（`date <= max_date AND date < cutoff.date() AND (available_at IS NULL OR available_at > cutoff)`，精確區分盤中尚未收盤當日 bar）。
  - `src/twquant/data/storage.py` 與 `src/twquant/data/sync.py`：`storage.write()` 新增預設關閉之 `force_new_version: bool = False`，由 `build_total_return_prices()` 在確認 `content_sha256` 或任一相依 metadata 變更時啟用，確保內容與相依版本皆相同時維持冪等、僅相依版本變更時亦原子刷新 manifest。
- **回歸測試**：
  - 獨立稽核：`test_audit_new_005_materialized_tr_must_invalidate_on_sm_and_no_ca_dp_mutation`、`test_pit_five_path_equivalence_and_microsecond_boundaries`。
  - 新增單元測試：`test_final_005_materialized_tr_invalidation_for_every_dependency`。
- **前後結果**：
  - 修復前：更新 `security_master` 或無 CA 下更新 `daily_prices` 均未使預計算 TRI 失效（FAIL）。
  - 修復後：任一相依版本、覆蓋指紋、研究市場範圍或遲到歷史價格變動皆立即觸發權威 PIT 重算（PASS）。
- **殘餘限制**：無。

---

### 6. `AUDIT-1.2B-FINAL-006`（P2）— 增量失效偵測尾端停牌日新事件與 `base_index` 變更

- **根因**：
  1. `_find_earliest_dirty_index()` 僅對收盤價有效列檢查區間事件，忽略尾端停牌日（`NaN` close）新抵達公司行動，使該列滯留 `MISSING_PRICE` 而非 `MISSING_EX_DATE_PRICE`。
  2. 未檢查 `base_index` 參數是否與既有首個有效列 `total_return_index` 一致。
- **最小實作修改**：
  - `src/twquant/data/adjustments.py`：`_find_earliest_dirty_index()` 接收 `base_index`，比對首個有效列 `total_return_index` 與 `base_index`（不等時回傳 `0`）；並對 `NaN` 收盤停牌列檢查 `(prev_valid_date, d_cur]` 區間事件與既有 `adjustment_status`／`applied_event_ids` 是否一致。
- **回歸測試**：
  - 獨立稽核：`test_audit_new_006_incremental_halt_day_event_and_base_index_change`。
  - 新增單元測試：`test_final_006_incremental_invalidation_trailing_halt_base_index_and_missing_status`。
- **前後結果**：
  - 修復前：尾端停牌日增量回傳 `MISSING_PRICE`，且 `base_index` 變更仍沿用 `100.0`（FAIL）。
  - 修復後：增量與全量重算在停牌日新事件、`base_index` 變更及缺失價修補上完全一致（PASS）。
- **殘餘限制**：無。

---

### 7. `AUDIT-1.2B-FINAL-007`（P2）— 確定性公司行動去重與衝突診斷

- **根因**：`deduplicate_corporate_actions()` 排序鍵為 `["event_id", "revision", "_source_rank", "_avail_sort"]`，當多個同權威等級來源在相同版號與相同時間戳出現時，依賴輸入列順序而違反排列不變性。
- **最小實作修改**：
  - `src/twquant/data/corporate_actions.py`（`deduplicate_corporate_actions()`）：加入 `_source_name` 與 `_source_event_id_sort` 作為確定性全序平手打破鍵（排序鍵 `["event_id", "revision", "_source_rank", "_avail_sort", "_source_name", "_source_event_id_sort"]`）；同時偵測同 `event_id`、同最高 `revision` 與同最高權威 `_source_rank` 之多來源若現金或股數條款存在實質差異（`> 1e-9`），明確透過 `logger.warning(...)` 輸出衝突診斷。
- **回歸測試**：
  - 獨立稽核：`test_audit_new_007_deduplicate_equal_rank_source_tie_must_be_permutation_invariant`。
  - 新增單元測試：`test_final_007_deduplicate_permutation_invariance_and_conflict_warning`（驗證 3 來源全 6 種排列完全一致且觸發 `WARNING`）。
- **前後結果**：
  - 修復前：`[vendor_a, vendor_b]` 與 `[vendor_b, vendor_a]` 選出不同勝出者（FAIL）。
  - 修復後：任意排列 100% 輸出相同結果並記錄衝突診斷（PASS）。
- **殘餘限制**：衝突診斷目前記錄於結構化日誌；若未來引入多組同權威付費資料源，可進一步擴展至 `ValidationReport` 獨立檢查項。

---

### 8. `AUDIT-1.2B-FINAL-008`（P1）— 原子性全量與局部重建語意

- **根因**：`DataSyncPipeline.build_total_return_prices()` 即使在 `incremental=False`（`--full-rebuild`）下仍呼叫 `storage.upsert_incremental()`，該方法以主鍵聯集合併而絕不刪除既有列，導致重分類為 `research_eligible=False` 或來源已剔除之陳舊歷史列永久殘留於 `total_return_prices`。
- **最小實作修改**：
  - `src/twquant/data/sync.py`（`build_total_return_prices()`）：
    - 新增選填參數 `symbols: Sequence[str] | None = None` 支援局部標的重建。
    - 改以原子性 `storage.write(..., force_new_version=True)` 完整取代目標快照（取代前先比對 `content_sha256` 與全部 `dep_keys` 維持冪等）：全量重建（`symbols=None`）徹底移除已刪除、不合格或重分類之陳舊列（包含空重建產出 0 列快照）；局部重建（`symbols=[...]`）僅取代指定標的並原封保留其他標的；絕不更動 `StorageTier.RAW`。
- **回歸測試**：
  - 獨立稽核：`test_audit_new_008_full_rebuild_must_remove_stale_ineligible_rows`。
  - 新增單元測試：`test_final_008_full_empty_and_partial_rebuild_semantics_preserve_raw`（涵蓋局部重建保留非範圍標的、全量空重建及 `RAW` 層保全）。
- **前後結果**：
  - 修復前：`1563` `listing_date` 更正並重分類後，全量重建仍殘留 `2` 列含上市前 `2024-07-01`（FAIL）。
  - 修復後：全量重建精確移除不合格列僅剩 `1` 列，空重建與局部重建皆符合原子取代語意（PASS）。
- **殘餘限制**：無。

---

## 三、完整驗證與測試結果

全部指令於最終程式碼與測試定版後實際執行（離線環境）：

| 指令 | 結果 | 摘要 |
|---|---|---|
| `./venv/bin/uv sync --offline` | **PASS** | `Resolved 27 packages in 0.76ms; Checked 25 packages in 0.28ms` |
| `./venv/bin/uv run ruff format --check .` | **PASS** | `86 files already formatted` |
| `./venv/bin/uv run ruff check .` | **PASS** | `All checks passed!` |
| `./venv/bin/uv run pytest tests/audit/p1_2b_final -v` | **PASS** | **`22 passed in 54.90s`**（修復前 `12 passed, 10 failed`） |
| `./venv/bin/uv run pytest tests/audit/p1_2b -v` | **PASS** | **`33 passed in 41.69s`** |
| `./venv/bin/uv run pytest tests/audit -v` | **PASS** | **`87 passed in 99.50s`**（`32` 既有 P0–P1.2A + `33` 原 P1.2B + `22` 最終獨立複稽核） |
| `./venv/bin/uv run pytest -q` | **PASS** | **`221 passed, 1 skipped in 130.81s`**（0 failed；唯一 skipped 為既有 opt-in 連線測試 `tests/integration/test_live_market_data.py:25`） |
| `./venv/bin/uv run twquant inventory` | **PASS** | `Overall status=WARN research_ready=True errors=0 warnings=6` |
| `./venv/bin/uv run twquant validate-data` | **PASS** | `Validation passed=True status=WARN research_ready=True errors=0 warnings=6 datasets=6` |

---

## 四、實盤資料集 `inventory` 與 `validate-data` 實測輸出

### `uv run twquant inventory`

```text
DATASET            PROVIDER              RAW   PROC   ELIG  EXCL  QUAR  ERR WARN DATE_RANGE                   SIZE STATUS       READY
-------------------------------------------------------------------------------------------------------------------------------------
corporate_actions  finmind                25     25     25     0     0    0    1 N/A                       79.9 KB WARN         YES
daily_prices       finmind              3602   2876   2793    83    18    0    3 2024-01-02..2025-08-29   294.1 KB WARN         YES
security_master    twse_tpex_official     21      9      9     0     0    0    1 N/A                       48.0 KB WARN         YES
total_return_prices twquant_adjustments    N/A   2793   2793     0     0    0    1 2024-01-02..2025-08-29   575.5 KB WARN         YES
trading_calendar   twse                  975    609    609     0     0    0    0 2024-01-01..2025-08-31    24.9 KB PASS         YES
valuations         finmind              3997   2396   2396     0     0    0    0 2024-01-02..2025-08-29   120.2 KB PASS         YES

Overall status=WARN research_ready=True errors=0 warnings=6
Readiness: raw_price=True adjusted_price=True total_return=True valuation=True
```

### `uv run twquant validate-data`

```text
Validation passed=True status=WARN research_ready=True errors=0 warnings=6 datasets=6
Readiness: raw_price=True adjusted_price=True total_return=True valuation=True
  [SUMMARY] corporate_actions: status=WARN ready=True raw=25 processed=25 eligible=25 excluded=0 quarantined=0 errors=0 warnings=1
  [SUMMARY] daily_prices: status=WARN ready=True raw=3602 processed=2876 eligible=2793 excluded=83 quarantined=18 errors=0 warnings=3
  [SUMMARY] security_master: status=WARN ready=True raw=21 processed=9 eligible=9 excluded=0 quarantined=0 errors=0 warnings=1
  [SUMMARY] total_return_prices: status=WARN ready=True raw=None processed=2793 eligible=2793 excluded=0 quarantined=0 errors=0 warnings=1
  [SUMMARY] trading_calendar: status=PASS ready=True raw=975 processed=609 eligible=609 excluded=0 quarantined=0 errors=0 warnings=0
  [SUMMARY] valuations: status=PASS ready=True raw=3997 processed=2396 eligible=2396 excluded=0 quarantined=0 errors=0 warnings=0
  [WARNING] corporate_actions.unsupported_corporate_action (rows=2): corporate_actions contains unsupported/incomplete event(s) (preserved in storage; derived returns explicitly flagged) samples=['2024-08-26:3481:CAPITAL_REDUCTION', '2024-07-11:2888:RIGHTS_ISSUE']
  [WARNING] daily_prices.excluded_out_of_scope_ohlc_anomaly (rows=18): Excluded out-of-research-scope historical rows contain OHLC anomalies (quarantined and blocked from MarketDataView) samples=['2024-01-18:1563', '2024-01-23:1563', '2024-01-24:1563', '2024-01-30:1563', '2024-02-01:1563']
  [WARNING] daily_prices.pre_ipo_observation (rows=83): Found daily_prices rows prior to official listing_date (excluded from TWSE/TPEx research scope; preserved in raw/processed) samples=['2024-01-02:1563', '2024-01-03:1563', '2024-01-04:1563', '2024-01-05:1563', '2024-01-08:1563']
  [WARNING] daily_prices.missing_symbol_trading_days (rows=153): Found 153 unconfirmed symbol-date missing observation(s) within active listing bounds (not silently treated as suspended) samples=['2025-06-11:0050', '2025-06-12:0050', '2025-06-13:0050', '2025-06-16:0050', '2025-06-17:0050']
  [WARNING] security_master.missing_listing_date (rows=2): security_master contains rows with unavailable listing_date (not fabricated; use evidence-based minimum listing age lower bounds) samples=['1701', '2888']
  [WARNING] total_return_prices.total_return_adjustment_discontinuity (rows=364): total_return_prices contains rows flagged for unsupported corporate actions or missing prices (no artificial return computed) samples=['2024-07-11:2888:UNSUPPORTED_CORPORATE_ACTION', '2024-07-12:2888:UNSUPPORTED_CORPORATE_ACTION', '2024-07-15:2888:UNSUPPORTED_CORPORATE_ACTION', '2024-07-16:2888:UNSUPPORTED_CORPORATE_ACTION', '2024-07-17:2888:UNSUPPORTED_CORPORATE_ACTION']
  [INFO] valuations.valuation_invalid_denominator (rows=373): valuations contains PE observations with non-positive/invalid denominator (normalized to NaN, not zero)
```

---

## 五、Phase 1.2B 結案就緒結論

- **所有 8 項定向修復目標（`AUDIT-1.2B-FINAL-001` ~ `008`）皆已修復並經獨立稽核測試與新增單元回歸測試驗證通過**。
- **87/87 獨立稽核測試（`32` P0–P1.2A + `33` 原 P1.2B + `22` 最終複稽核）與 `221 passed, 1 skipped, 0 failed` 完整離線測試套件全數通過**。
- 延後項目（`AUDIT-1.2B-FINAL-009`、`AUDIT-1.2B-011`、`AUDIT-1.2B-012`、`AUDIT-1.2B-013`）維持明確記錄，留待 Phase 1.2C（月營收、季財報與多年全市場回補）處理。
