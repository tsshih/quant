# EXP002A.1 — 分段總報酬指數（Segmented Total Return Series, `tri_segment_id`）

- **階段名稱**：`EXP002A.1`
- **完成日期**：2026-12-23
- **衍生 Schema 版本**：`twquant_tri_v2_segmented`（`TRI_SEGMENT_SCHEMA_VERSION`）
- **核心目標**：在不跨越或虛構任何不支援公司行動報酬的前提下，導入決定性分段識別碼 `tri_segment_id`，使單股在經歷不支援公司行動（如缺條款減資、現金增資、合併）之後的下一個可信交易日可安全開啟新區段進行後續動能與前瞻報酬研究。
- **保留原則**：不更動既有 `./data` 與 `outputs/exp001_momentum/baseline_2024_2025/`；所有實盤驗證皆於隔離目錄 `./data/exp002a_1_segmented_isolated` 與 `outputs/exp002a_1_tri_segments/` 執行；所有 `tests/audit/*` 獨立審計測試原樣保留未改。

---

## 1. 架構變更總覽

| 模組 | 變更內容 |
|---|---|
| [schemas.py](file:///home/tsshih/mygits/quant/src/twquant/data/schemas.py) | 於 `DatasetName.TOTAL_RETURN_PRICES.int_columns` 新增 `tri_segment_id`（`int32`）。 |
| [adjustments.py](file:///home/tsshih/mygits/quant/src/twquant/data/adjustments.py) | 新增 `INVALID_TRI_SEGMENT_ID = -1`、`TRI_SEGMENT_SCHEMA_VERSION = "twquant_tri_v2_segmented"`、`HoldingPeriodReturnStatus.CROSS_SEGMENT_DISCONTINUITY`、`compute_tri_window_return()`；於 `_compute_symbol_series()`、`compute_adjusted_and_total_return_series()`、`_find_earliest_dirty_index()` 與 `compute_incremental_adjusted_and_total_return()` 實作分段狀態機（預設 `allow_segment_recovery=True`，保留 `False` 供舊契約對照）。 |
| [sync.py](file:///home/tsshih/mygits/quant/src/twquant/data/sync.py) | `build_total_return_prices()` 寫入 `tri_schema_version` 並納入相依失效鍵 `dep_keys`；新增明確遷移／重建函式 `migrate_total_return_prices_to_segmented()`（不觸碰 `StorageTier.RAW`）。 |
| [loader.py](file:///home/tsshih/mygits/quant/src/twquant/data/loader.py) | `_is_materialized_tr_pit_compatible()` 強制檢查 `tri_segment_id` 欄位存在且 `tri_schema_version == "twquant_tri_v2_segmented"`（絕不靜默將舊版未分段表誤作新版）；`_pit_tr_cache` 鍵加入 `TRI_SEGMENT_SCHEMA_VERSION`。 |
| [domain.py](file:///home/tsshih/mygits/quant/src/twquant/domain.py) | `MarketDataView` 建構驗證強制檢查 `is_adjustment_valid=True` ↔ `tri_segment_id >= 0` 與 `is_adjustment_valid=False` ↔ `tri_segment_id = -1`。 |
| [validator.py](file:///home/tsshih/mygits/quant/src/twquant/data/validator.py) | 缺 `tri_segment_id` 時發出 `legacy_unsegmented_total_return_prices` `WARNING`；具備時檢核 `tri_segment_valid_row_invalid_id`、`tri_segment_invalid_row_nonnegative_id`、`tri_segment_non_monotonic` 與 `tri_segment_fabricated_restart_return` 四項 `ERROR` 規則。 |
| [factors.py](file:///home/tsshih/mygits/quant/experiments/exp001_momentum/factors.py) | 新增 `FactorExclusionReason.CROSS_SEGMENT_DISCONTINUITY`，並於 `compute_momentum_from_view()` 透過 `compute_tri_window_return()` 阻斷跨段相除。 |
| [batch_loader.py](file:///home/tsshih/mygits/quant/experiments/exp001b_optimized/batch_loader.py) & [engine.py](file:///home/tsshih/mygits/quant/experiments/exp001b_optimized/engine.py) | 密集 `[T, S]` 面板新增 `has_tri_segment_id` / `tr_segment_id`；`compute_momentum_vectorized()` 與 `compute_forward_returns_vectorized()` 均強制驗證兩端點屬相同非負區段。 |

---

## 2. 分段契約與財務語意（Segment Contract）

1. **區段識別碼唯一性與決定性**：
   - 每檔標的獨立從 `0` 起始；遇到明確之 `UNSUPPORTED_CORPORATE_ACTION` 後進入 `awaiting_segment_restart = True`，當日標記 `tri_segment_id = -1`、`is_adjustment_valid = False`、`total_return_index = NaN`（**原始 `raw_*` OHLC 永不修改**）。
   - 於下一個可信交易日（具備有效正收盤價、`COMPLETE` 公司行動覆蓋且區間內無新增不支援或無效事件）遞增 `current_segment_id += 1` 並重新以 `base_index = 100.0` 起算。
   - **新區段首日絕不虛構日報酬**：`daily_total_return = NaN`、`tr_open_exit = NaN`（防止前段進場者於重啟日出場計算跨段報酬），`tr_open_entry = 100.0 * (raw_o / raw_c)` 僅供同段後續出場使用。
   - **連續不支援事件**：連續兩日皆為不支援事件時，兩日皆標 `tri_segment_id = -1`，不跳號（下個可信日仍為 `prev_seg + 1`）。
2. **六類中斷與不確定性嚴格區分（禁止自動恢復未知不確定性）**：

| 狀況類型 | `adjustment_status` | `tri_segment_id` | 是否允許於次一可信日開啟新區段 |
|---|---|---:|---|
| 明確不支援公司行動（減資缺條款、現增、合併） | `UNSUPPORTED_CORPORATE_ACTION` | `-1` | **允許**（`awaiting_segment_restart=True`；仍嚴格阻斷所有跨段視窗） |
| 公司行動覆蓋度不足 | `UNVERIFIED_CORPORATE_ACTIONS` | `-1` | **禁止自動恢復**（屬 `unresolved_broken_status`，直到覆蓋補齊並重算） |
| 無效財務條款（如負現金股利） | `INVALID_EVENT` | `-1` | **禁止自動恢復**（屬 `unresolved_broken_status`，須先修正源頭錯誤事件） |
| 一般停牌／缺收盤價（無公司行動） | `MISSING_PRICE` | `-1` | 延續原區段狀態（不推進 `prev_valid_date`） |
| 除權息日停牌／缺收盤價 | `MISSING_EX_DATE_PRICE` | `-1` | 延續原區段並保留待套用事件於復牌日結算（若該事件不支援則轉為 `UNSUPPORTED_CORPORATE_ACTION` 並等待下一個可信日重啟） |
| 未知品質／異常 | 非 `VALID` 狀態 | `-1` | **禁止自動恢復** |

3. **跨區段計算嚴格阻斷**：
   - 任何區間報酬（`compute_tri_window_return`、動能因子 `MOM_N`、開盤對開盤前瞻標籤 `tr_open_exit / tr_open_entry` 與 `compute_open_to_open_holding_return()`）皆要求：兩端點有效、**相同非負 `tri_segment_id`**、內部無不支援事件斷點且具完整公司行動覆蓋。
   - **黃金範例 Case A（已通過單元測試）**：
     - Day 1 (`close=100`): `TRI=100.0`, `seg=0`
     - Day 2 (`close=105`): `TRI=105.0`, `seg=0`
     - Day 3（不支援事件）: `TRI=NaN`, `seg=-1`, `UNSUPPORTED_CORPORATE_ACTION`
     - Day 4 (`close=86`): `TRI=100.0`, `seg=1`, `daily_total_return=NaN`, `tr_open_exit=NaN`
     - Day 5 (`close=88`): `TRI=102.32558139534884`, `seg=1`, `daily_total_return=88/86-1`
     - Day 2 → Day 5：`CROSS_SEGMENT_DISCONTINUITY`（`NaN`, `is_valid=False`）；Day 4 → Day 5：`88/86 - 1`。

---

## 3. PIT、增量一致性與遷移路徑驗證

- **Point-in-Time 隔離**：`PointInTimeDataLoader.view(as_of)` 在不支援事件 `available_at` 之前不會看到斷點或 `seg=1`；事件生效／可用後立即呈現正確分段（已於 `test_incremental_parity_add_remove_and_pit_isolation` 驗證）。
- **增量與全量等價**：`_find_earliest_dirty_index()` 偵測歷史新增／移除不支援事件、事件修訂、停牌日事件、`base_index` 變更與覆蓋度異動；`compute_incremental_adjusted_and_total_return()` 自 `clean_prefix` 精確重建 `current_segment_id`、`awaiting_segment_restart` 與 `unresolved_broken_status`，新增與移除事件皆與全量計算結果完全一致。
- **舊版資料遷移路徑**：舊表缺少 `tri_segment_id` 或 `tri_schema_version` 時，Loader 不會直接沿用預計算表（自動走 PIT 重算），Validator 發出 `legacy_unsegmented_total_return_prices` `WARNING`；呼叫 `migrate_total_return_prices_to_segmented(storage, calendar)` 即可執行原子性重建升級。

---

## 4. 獨立審計測試保存與契約衝突清單（提請 Session B 複核）

依規範**未修改任何 `tests/audit/*` 檔案**。執行完整 `./venv/bin/uv run pytest tests/audit -v` 共 **`102 passed, 5 failed`**（含 Session B 新增之 `tests/audit/exp002a/` 9/9 全數通過！），其餘 **5 項失敗均屬預期之舊契約衝突**（舊契約要求不支援事件後永久無效）：

| 獨立審計測試 | 舊契約預期 | 新分段契約實際行為 | 處置 |
|---|---|---|---|
| `tests/audit/p1_2b/test_golden_reference.py::test_case_o_unsupported_or_invalid_corporate_actions[CAPITAL_REDUCTION-...]` | `d2`（`2024-08-27`）永久 `is_adjustment_valid=False` | `d1` 維持 `UNSUPPORTED_CORPORATE_ACTION / seg=-1`；`d2` 合法開啟 `seg=1, TRI=100.0, daily_ret=NaN` | **保留原測試**，提請 Session B 確認並更新獨立參考引擎 |
| `tests/audit/p1_2b/test_golden_reference.py::test_case_o_unsupported_or_invalid_corporate_actions[RIGHTS_ISSUE-...]` | 同上 | 同上 | 同上 |
| `tests/audit/p1_2b/test_golden_reference.py::test_case_o_unsupported_or_invalid_corporate_actions[MERGER-...]` | 同上 | 同上 | 同上 |
| `tests/audit/p1_2b_final/test_randomized_and_real_market.py::test_2500_randomized_scenarios_against_independent_chronological_ledger` | `independent_ledger.py::run_close_to_close_ledger()` 對不支援事件後所有列設 `is_valid=False` | 新契約於下一個可信日重啟新區段（而單元測試 `test_1200_randomized_*` 更新分段參考後 1,200/1,200 精確通過） | 同上 |
| `tests/audit/p1_2b_final/test_randomized_and_real_market.py::test_real_nine_symbol_dataset_independent_ledger_reverification` | line 399 斷言 `2888` 於 `2024-08-01`（`2024-07-11` 現增後）仍為 `UNSUPPORTED_CORPORATE_ACTION` | `2024-07-11` 為 `seg=-1 / UNSUPPORTED_CORPORATE_ACTION`，`2024-07-12` 開啟 `seg=1` 故 `2024-08-01` 為 `VALID / seg=1`（且所有跨 `2024-07-11` 之 60 日動能與 `hp_2888`/`hp_3481` 均維持無效） | 同上 |

---

## 5. 剩餘限制

1. 現有本機示範 `./data/processed/total_return_prices/v0003.parquet` 刻意保持未覆寫（供舊基線對帳），隔離重建版置於 `./data/exp002a_1_segmented_isolated`。
2. 獨立審計測試 `tests/audit/p1_2b/` 與 `tests/audit/p1_2b_final/` 中之獨立參考帳本尚採用舊版永久無效契約，待 Session B 審核 EXP002A.1 後同步升級。
3. 現金增資認股與缺條款減資事件本身之經濟條款仍未補齊（保持 `UNSUPPORTED_CORPORATE_ACTION` 絕不橋接），僅允許於事件後新區段恢復研究。
