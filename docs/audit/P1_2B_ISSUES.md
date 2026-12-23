# Phase 1.2B 獨立稽核問題清單（ISSUES）

- **稽核日期**：2026-12-21
- **稽核原則**：不修改任何生產程式碼、不跳過或弱化任何測試、所有問題皆附檔案行號、重現步驟、財務影響、修復建議與回歸測試。

## 嚴重度定義與統計總覽

| 嚴重度 | 定義 | 數量 | 問題編號 |
|---|---|---:|---|
| **P0** | 財務計算毀損（Financial calculation corruption）或資料洩漏（Data leakage） | **4** | `AUDIT-1.2B-001` ~ `AUDIT-1.2B-004` |
| **P1** | 重大正確性或可靠性問題（Major correctness or reliability issue） | **6** | `AUDIT-1.2B-005` ~ `AUDIT-1.2B-010` |
| **P2** | 可維護性或效能擴展性問題（Maintainability or performance issue） | **2** | `AUDIT-1.2B-011` ~ `AUDIT-1.2B-012` |
| **P3** | 次要文件或衛生問題（Minor documentation or hygiene issue） | **1** | `AUDIT-1.2B-013` |
| **合計** | — | **13** | — |

---

## P0 — 財務計算毀損與資料洩漏

### AUDIT-1.2B-001
- **Severity**：**P0**
- **Affected file and line number**：[sync.py](file:///home/tsshih/mygits/quant/src/twquant/data/sync.py#L939-L1002)、[validator.py](file:///home/tsshih/mygits/quant/src/twquant/data/validator.py#L1148-L1185)
- **Root cause**：`DataSyncPipeline.build_total_return_prices()` 讀取整個 `daily_prices`（9 檔標的）與 `corporate_actions`（僅同步 5 檔標的），但**完全未檢查每檔標的在 `corporate_actions/_watermarks.json` 是否曾執行過公司行動同步與覆蓋期間是否涵蓋該標的之價格區間**。凡是未同步公司行動的標的（`2317`, `1563`, `1701`, `2888`），皆被靜默視為「零公司行動」並標示 `adjustment_status="VALID"`, `is_adjustment_valid=True`；`DataValidator` 亦未核對 `total_return_prices` 與 `corporate_actions` 之標的覆蓋一致性，因而回報 `errors=0, research_ready=True`。
- **Reproduction steps**：
  ```bash
  ./venv/bin/uv run pytest tests/audit/p1_2b/test_window_and_incremental.py::test_real_stored_data_corporate_actions_coverage_for_total_return_prices -v
  ```
- **Expected result**：對尚未同步 `corporate_actions`（或同步區間未涵蓋價格日期）的標的，`build_total_return_prices()` 必須拒絕將其標示為 `VALID`（應標記 `UNVERIFIED_CORPORATE_ACTIONS` 或排除／阻斷建構），且 `DataValidator` 必須回報 `ERROR`。
- **Actual result**：本機 `./data/processed/total_return_prices` 將 `['1563', '1701', '2317', '2888']` 全部標為 `VALID`；經即時向官方 TWSE `TWT49U` 核對，**4 檔在 2024 年全數皆有真實公司行動**：
  - `2317`（鴻海）`2024-07-02` 現金股利 `5.40` 元：儲存報酬 `-5.324074%` vs 真實 `-2.824074%`（**誤差 `-250.00 bps`**）
  - `1563`（巧新）`2024-07-18` 現金股利 `1.802098` 元：儲存報酬 `-2.781641%` vs 真實 `-0.275246%`（**誤差 `-250.64 bps`**）
  - `1701`（中化）`2024-07-25`（颱風順延至 `07-26`）現金股利 `0.500026` 元：儲存報酬 `-2.660754%` vs 真實 `-0.443344%`（**誤差 `-221.74 bps`**）
  - `2888`（新光金）`2024-07-11` 現金增資除權（`權`, `dividend_value=0.339652`）：漏未攔截，應為 `UNSUPPORTED_CORPORATE_ACTION`（`NaN`）卻輸出 `-0.421941%` (`VALID`)。
- **Financial impact**：現存實盤資料集中 **4/9 檔標的（44.4%）** 之總報酬序列與 20/60/120 日動能因子遭嚴重低估（單日即達 `-2.5%` 以上）或遺漏除權中斷，直接污染橫截面因子排序與回測績效。
- **Recommended fix**：在 `corporate_actions/_watermarks.json` 明確記錄每檔已同步之 `[synced_start_date, synced_end_date]`（含「查詢成功但該期間確實無事件」之空結果標記）；`build_total_return_prices()` 與 `DataValidator` 強制核對每個 `daily_prices` 標的之日期區間均被 `corporate_actions` 覆蓋，否則標記 `UNVERIFIED_ACTIONS` (`is_adjustment_valid=False`) 並於驗證階段阻斷 `research_ready`。
- **Regression test**：[test_window_and_incremental.py::test_real_stored_data_corporate_actions_coverage_for_total_return_prices](file:///home/tsshih/mygits/quant/tests/audit/p1_2b/test_window_and_incremental.py#L482-L502)（目前 **FAIL**）。

---

### AUDIT-1.2B-002
- **Severity**：**P0**
- **Affected file and line number**：[sync.py](file:///home/tsshih/mygits/quant/src/twquant/data/sync.py#L939-L977)、[loader.py](file:///home/tsshih/mygits/quant/src/twquant/data/loader.py#L378-L387)、[corporate_actions.py](file:///home/tsshih/mygits/quant/src/twquant/data/corporate_actions.py#L311-L323)
- **Root cause**：`build_total_return_prices()` 以 `as_of=None` 預先離線計算單一平面 `(date, symbol)` 的 `total_return_prices` Parquet 檔，將所有最新修訂版（`revision > 0`）、遲到公司行動（`available_at > ex_date`）甚至 `available_at=NaT` 的事件全部納入計算，並直接沿用 `daily_prices.available_at`（交易日收盤 `13:30+08:00`）作為該列之 `available_at`。`PointInTimeDataLoader.view(as_of)` 直接讀取此預先計算表，僅依 `available_at <= as_of` 過濾。
- **Reproduction steps**：
  ```bash
  ./venv/bin/uv run pytest tests/audit/p1_2b/test_pit_and_leakage.py::test_precomputed_total_return_prices_must_not_leak_future_revision_or_late_event tests/audit/p1_2b/test_pit_and_leakage.py::test_unknown_available_at_excluded_from_pit_queries_and_tri -v
  ```
- **Expected result**：
  1. 若 `ex_date=2024-06-04` 之現金股利於 `2024-05-01` 公告 `rev0=3.0`，嗣後於 `2024-06-10` 發布修訂 `rev1=8.0`，則在 `as_of=2024-06-05 18:00` 查詢 `loader.view(as_of)` 時，`view.total_return_prices` 必須維持 `cash=3.0, TRI=100.0`，不得受未來修訂污染。
  2. `available_at=NaT`（未知可用時間）之公司行動絕不得被 `build_total_return_prices()` 套用進 `total_return_prices`。
- **Actual result**：
  1. 執行 `build_total_return_prices()` 後，歷史查詢 `loader.view(2024-06-05 18:00)` 之 `view.corporate_actions` 雖仍顯示 `cash=3.0` (`rev0`)，但 `view.total_return_prices` 竟直接洩漏未來修訂 `cash=8.0`，歷史 TRI 由 `100.0` 被回溯改寫為 **`105.0`**（+500 bps 未來資料洩漏！）。
  2. `available_at=NaT` 之公司行動在 `as_of=None` 下被直接套用，導致 `view.corporate_actions` 為空但 `view.total_return_prices` 已計入 `cash_distribution=5.0`。
- **Financial impact**：直接構成 **Look-ahead Bias（前視偏差）**，透過預先計算快取表繞過整個 PIT 防護系統，使歷史因子回測讀到未來修訂或遲到入庫的公司行動。
- **Recommended fix**：
  1. 在 `PointInTimeDataLoader.view(as_of)` 中，若 `corporate_actions` 存在任何 `available_at > as_of` 的修訂／遲到事件影響 `ex_date <= max_date`（或乾脆在 `view(as_of)` 針對受影響標的／視窗依 PIT 過濾後之 `daily_prices` 與 `corporate_actions` 即時呼叫 `compute_adjusted_and_total_return_series(..., as_of=cutoff)` 計算，僅於確認無未來修訂且覆蓋一致時才走快取快速路徑）。
  2. 在 `deduplicate_corporate_actions()` 與 `compute_adjusted_and_total_return_series()` 中，即使 `as_of=None` 亦嚴格排除 `available_at IS NaT` 之列。
- **Regression test**：[test_pit_and_leakage.py::test_precomputed_total_return_prices_must_not_leak_future_revision_or_late_event](file:///home/tsshih/mygits/quant/tests/audit/p1_2b/test_pit_and_leakage.py#L326-L388) 與 [test_unknown_available_at_excluded_from_pit_queries_and_tri](file:///home/tsshih/mygits/quant/tests/audit/p1_2b/test_pit_and_leakage.py#L292-L323)（目前皆 **FAIL**）。

---

### AUDIT-1.2B-003
- **Severity**：**P0**
- **Affected file and line number**：[sync.py](file:///home/tsshih/mygits/quant/src/twquant/data/sync.py#L682-L724)
- **Root cause**：`DataSyncPipeline._prepare_processed(DatasetName.VALUATIONS)` 在標註 `market` 與 `research_eligible` 時，僅擷取 `sec_master.drop_duplicates(subset=["symbol"], keep="last")`（最新一列），完全未比對 `date < listing_date`、`date >= delisting_date` 或多列歷史市場轉板（如 `EMERGING -> TWSE`、`TPEX -> TWSE`）。
- **Reproduction steps**：
  ```bash
  ./venv/bin/uv run pytest tests/audit/p1_2b/test_pit_and_leakage.py::test_valuations_sync_must_not_leak_pre_ipo_or_future_market_transition -v
  ```
- **Expected result**：對 `listing_date=2024-05-13` 之標的（如 `1563`），發生於 `2024-05-10`（上市前）的估值紀錄應比照 `daily_prices` 標記為 `market="UNKNOWN"`, `research_eligible=False`，且轉板前之歷史估值須保留當時市場別。
- **Actual result**：`2024-05-10` 上市前估值紀錄被直接標記為 `market="TWSE"`, `research_eligible=True`，直接通過 `PointInTimeDataLoader` 與 `MarketDataView` 檢查。
- **Financial impact**：上市前（興櫃）與下市後估值污染 TWSE/TPEx 研究樣本，且以未來最新上市板塊回填歷史市場別造成前視偏差，直接影響 P2 的 PE/PB 橫截面因子。
- **Recommended fix**：將 `classify_daily_prices_eligibility()` 中的歷史 `security_master` 區間匹配邏輯抽離為共用純函式 `classify_market_membership_by_date(df, security_master, research_markets)`，同時套用於 `daily_prices` 與 `valuations`（並同步於 `DataValidator._check_valuations` 加入上市／下市界線檢核）。
- **Regression test**：[test_pit_and_leakage.py::test_valuations_sync_must_not_leak_pre_ipo_or_future_market_transition](file:///home/tsshih/mygits/quant/tests/audit/p1_2b/test_pit_and_leakage.py#L438-L500)（目前 **FAIL**）。

---

### AUDIT-1.2B-004
- **Severity**：**P0**
- **Affected file and line number**：[adjustments.py](file:///home/tsshih/mygits/quant/src/twquant/data/adjustments.py#L379-L388)、[PRICE_ADJUSTMENT.md](file:///home/tsshih/mygits/quant/docs/data/PRICE_ADJUSTMENT.md#L36-L37)
- **Root cause**：目前 `tr_open_t = prev_tri * (raw_o * S_t + C_t) / prev_valid_close` 將除息日現金股利 $C_t$ 計入 `tr_open_t`，該定義反映的是「前一日持股至除息日開盤賣出（含息）」之退出淨值，而非「除息日開盤買進（不含息）」之進場淨值。
- **Reproduction steps**：
  ```bash
  ./venv/bin/uv run pytest tests/audit/p1_2b/test_golden_reference.py::test_tr_open_ex_date_open_to_open_return_accuracy -v
  ```
- **Expected result**：依 `SPEC.md` 第 7 節「h 日標籤由下一交易日開盤至再過 h 個交易日開盤，含權息」，若於除息日 $t$ 開盤（$O_t=95$，已除息，不領 $C_t=5$）買進並於 $t+1$ 開盤（$O_{t+1}=100$，日收盤 $P_t=100$）賣出，真實 1 日開盤對開盤報酬為 $100 / 95 - 1 = +5.26315789\%$。
- **Actual result**：使用 `tr_open[t+1] / tr_open[t] - 1` 算得 `105.0 / 100.0 - 1 = +5.000000%`，單日即產生 **`-26.32 bps`** 系統性誤差；且當子視窗起始日恰為除息日且 $O_t \ne P_t$ 時，`tr_open_sub[0] / TRI_sub[0] = O_t / P_t` 與全歷史 `tr_open_full[t] / TRI_full[t] = (O_t S_t + C_t)/(P_t S_t + C_t)` 不一致，破壞視窗獨立性。
- **Financial impact**：直接導致 P2 因子分析（`FactorAnalyzer`）之 $h$ 日開盤對開盤前瞻報酬標籤（forward return labels）在除息日進場的樣本上全面產生系統性偏差（殖利率愈高、當日振幅愈大則偏差愈大）。
- **Recommended fix**：因現金股利在除息日開盤前離散發放且於收盤再投資，單一 `tr_open` 欄位無法在 $O_t \ne P_t$ 時同時精確代表「進場價」與「出場價」。建議於 `total_return_prices` 明確分離 `tr_open_entry`（除息後開盤進場指數 $= \text{TRI}_t \cdot (O_t / P_t)$）與 `tr_open_exit`（含息開盤出場指數 $= \text{TRI}_{t-1} \cdot (O_t S_t + C_t)/P_{t-1}$），或於 P2 前瞻標籤工具直接以 $P_{\text{entry}}=O_{t_1}$ 與區間 $(t_1, t_2]$ 內事件逐期計算開盤對開盤含息報酬。
- **Regression test**：[test_golden_reference.py::test_tr_open_ex_date_open_to_open_return_accuracy](file:///home/tsshih/mygits/quant/tests/audit/p1_2b/test_golden_reference.py#L530-L551)（目前 **FAIL**）。

---

## P1 — 重大正確性與可靠性問題

### AUDIT-1.2B-005
- **Severity**：**P1**
- **Affected file and line number**：[adjustments.py](file:///home/tsshih/mygits/quant/src/twquant/data/adjustments.py#L617-L674)
- **Root cause**：`compute_incremental_adjusted_and_total_return()` 的全量重算觸發條件存在三處邏輯盲點：
  1. 僅在 `ev_id not in existing_ev_ids or int(ev.get("revision", 0)) > 0` 時觸發全量重算；當較高權威官方來源（如 `twse`）以相同 `event_id` 且 `revision=0` 取代既有 `finmind`（`revision=0`）但金額不同（例如 `4.5` 取代 `4.0`）時，增量引擎完全未偵測而保留舊值。
  2. `tail_prices` 僅濾取 `date > last_existing_date`，若歷史區間內出現缺漏交易日補齊（missing interval backfill）、歷史價格修正、或更早日期之亂序批次抵達，增量計算會靜默忽略而與全量計算分歧。
  3. 若已中斷（`UNSUPPORTED_CORPORATE_ACTION`）序列之最後一列剛好遇到停牌且有事件（`MISSING_EX_DATE_PRICE`），`broken_status` 會被重設為 `None` 而 `prev_tri` 為 `None`，後續恢復交易時將觸發 `assert prev_tri is not None` 崩潰。
- **Reproduction steps**：
  ```bash
  ./venv/bin/uv run pytest tests/audit/p1_2b/test_window_and_incremental.py::test_incremental_must_recompute_on_higher_authority_same_revision_and_price_gap_backfill -v
  ```
- **Expected result**：不論是官方同版號覆蓋、歷史缺段補齊或價格修訂，增量計算結果須與全量計算位元級一致。
- **Actual result**：同版號官方覆蓋保留舊值 `cash_distribution=4.0 != 4.5`；歷史缺段補齊則完全遺漏補進之交易日。
- **Financial impact**：長期增量更新後，資料庫中的衍生總報酬會與重跑全量結果逐漸飄移，破壞可重現性。
- **Recommended fix**：對每個標的比對 `prev_df` 與 `all_daily_prices`（`date <= last_existing_date`）之列數、日期集合、OHLC 雜湊，以及比對該區間內經 `deduplicate_corporate_actions` 解析後之事件 `(event_id, share_factor, cash_dist, validation_status)` 摘要；有任何差異或存在更早日期即觸發該標的從頭重算；且檢查 `broken_status` 時應掃描整段 `prev_df["adjustment_status"]` 而非僅看 `iloc[-1]`。
- **Regression test**：[test_window_and_incremental.py::test_incremental_must_recompute_on_higher_authority_same_revision_and_price_gap_backfill](file:///home/tsshih/mygits/quant/tests/audit/p1_2b/test_window_and_incremental.py#L406-L479)（目前 **FAIL**）。

---

### AUDIT-1.2B-006
- **Severity**：**P1**
- **Affected file and line number**：[schemas.py](file:///home/tsshih/mygits/quant/src/twquant/data/schemas.py#L245-L247)、[storage.py](file:///home/tsshih/mygits/quant/src/twquant/data/storage.py#L415-L418) 與 [L480-L535](file:///home/tsshih/mygits/quant/src/twquant/data/storage.py#L480-L535)、[validator.py](file:///home/tsshih/mygits/quant/src/twquant/data/validator.py#L217-L232)
- **Root cause**：`ParquetDuckDBStorage.upsert_incremental()` 為支援多版本與多來源併存，針對 `corporate_actions` 特例將主鍵改為 `("event_id", "revision", "source")`，但 `DATASET_SCHEMAS[CORPORATE_ACTIONS].primary_keys` 仍停留在舊的 `("symbol", "ex_date", "action_type")`。因此：(a) 只要 `PROCESSED` `corporate_actions` 儲存了同事件的 `revision=0` 與 `revision=1`（或多來源 `finmind` + `twse`），`DataValidator` 立即回報 `duplicate_primary_keys` **ERROR** 並判定 `FAIL / research_ready=False`；(b) `storage.write()` 仍以舊主鍵排序與計算 SHA-256，與 `upsert_incremental()` 計算雜湊所用的排序鍵不一致。
- **Reproduction steps**：
  ```bash
  ./venv/bin/uv run pytest tests/audit/p1_2b/test_pit_and_leakage.py::test_corporate_actions_multi_revision_storage_passes_validator -v
  ```
- **Expected result**：儲存同一公司行動之 `revision=0` 與 `revision=1`（或多來源紀錄）屬合法 PIT 歷史保存，應通過 `DataValidator` 且於 `storage.write()` 具一致雜湊。
- **Actual result**：`DataValidator` 回報 `ERROR: Duplicate rows detected on primary key ['symbol', 'ex_date', 'action_type']`。
- **Financial impact**：使文件宣稱支援之「多來源併存去重」與「PIT 歷史修訂保存」在真實驗證管線中無法通過 `validate-data`，迫使系統只能保留單一覆寫版本。
- **Recommended fix**：統一將 `DATASET_SCHEMAS[CORPORATE_ACTIONS].primary_keys` 更新（或在存在 `event_id`/`revision`/`source` 欄位時由共用輔助函式 `resolve_primary_keys(dataset, columns)` 統一提供給 `storage.write`, `upsert_incremental` 與 `DataValidator`）。
- **Regression test**：[test_pit_and_leakage.py::test_corporate_actions_multi_revision_storage_passes_validator](file:///home/tsshih/mygits/quant/tests/audit/p1_2b/test_pit_and_leakage.py#L391-L435)（目前 **FAIL**）。

---

### AUDIT-1.2B-007
- **Severity**：**P1**
- **Affected file and line number**：[adjustments.py](file:///home/tsshih/mygits/quant/src/twquant/data/adjustments.py#L135-L177)
- **Root cause**：`_combine_interval_events()` 將區間 $(d_{t-1}, d_t]$ 內所有事件扁平化為 `combined_share_factor *= ratio` 與 `combined_cash += cash`，未區分「同日事件（同一舊股基礎）」與「跨多日停牌期間的先後不同除權息日事件（$d_a < d_b$）」。當股票停牌跨越 $d_a$（1 拆 2 分割）與 $d_b$（每股配息 3.0 元，係以 $d_b$ 當時已分割後之股數計算）時，未將 $d_b$ 現金乘上 $d_a$ 的分割倍率 2。
- **Reproduction steps**：
  ```bash
  ./venv/bin/uv run pytest tests/audit/p1_2b/test_golden_reference.py::test_case_m2_suspended_trading_across_sequential_split_then_dividend -v
  ```
- **Expected result**：停牌前收盤 `200`、`d1` 1 拆 2、`d2` 配息 `3.0`（對 `d0` 舊股而言相當於 `6.0` 元）、`d2` 收盤 `97.0`，真實報酬率為 `(2 * 97 + 6) / 200 - 1 = 0.00%`。
- **Actual result**：生產端算得 `(2 * 97 + 3) / 200 - 1 = -1.50%`（低估 **`150 bps`**）。
- **Financial impact**：若停牌期間依序發生分割／配股與現金股利，將漏計分割後新增股份應領之現金股利。
- **Recommended fix**：在 `_combine_interval_events()` 中先依 `ex_date` 升序分組，逐日累計 `running_share_factor`：同日內現金直接加總後乘上 `running_share_factor` 累加至 `combined_cash`，再將 `running_share_factor *= day_share_factor`（與獨立參考引擎 `scalar_decimal_reference` 相同）。
- **Regression test**：[test_golden_reference.py::test_case_m2_suspended_trading_across_sequential_split_then_dividend](file:///home/tsshih/mygits/quant/tests/audit/p1_2b/test_golden_reference.py#L418-L448)（目前 **FAIL**）。

---

### AUDIT-1.2B-008
- **Severity**：**P1**
- **Affected file and line number**：[loader.py](file:///home/tsshih/mygits/quant/src/twquant/data/loader.py#L422-L440)、[domain.py](file:///home/tsshih/mygits/quant/src/twquant/domain.py#L419-L466)
- **Root cause**：`PointInTimeDataLoader(..., strict_research_scope=True)` 僅於 `view()` 呼叫之 `_query_dated_pit_table()` 檢核 `research_eligible` 與 `market` 欄位存在性，但在 `snapshot()` 完全漏掉該檢核；且 `MarketSnapshot.__post_init__` 亦未呼叫 `_validate_research_scope_prices()`。
- **Reproduction steps**：
  ```bash
  ./venv/bin/uv run pytest tests/audit/p1_2b/test_pit_and_leakage.py::test_legacy_schema_research_eligibility_enforcement_in_view_and_snapshot -v
  ```
- **Expected result**：當 `strict_research_scope=True` 且底層 `daily_prices` 為缺少 `research_eligible`/`market` 欄位之舊版 schema 時，`loader.snapshot()` 須比照 `loader.view()` 拋出 `ValueError`。
- **Actual result**：`loader.view()` 正確拋錯，但 `loader.snapshot()` 靜默放行舊版資料。
- **Financial impact**：未來 P3/P4 投組與撮合引擎使用 `snapshot()` 時，舊版或未分類資料可能繞過市場隔離檢查直接進入撮合。
- **Recommended fix**：在 `PointInTimeDataLoader.snapshot()` 加入與 `_query_dated_pit_table()` 相同之 `self._strict_research_scope` 欄位檢查，並於 `MarketSnapshot` 加入 `research_markets` / `strict_research_scope` 與 `_validate_research_scope_prices()` 驗證。
- **Regression test**：[test_pit_and_leakage.py::test_legacy_schema_research_eligibility_enforcement_in_view_and_snapshot](file:///home/tsshih/mygits/quant/tests/audit/p1_2b/test_pit_and_leakage.py#L503-L553)（目前 **FAIL**）。

---

### AUDIT-1.2B-009
- **Severity**：**P1**
- **Affected file and line number**：[providers.py](file:///home/tsshih/mygits/quant/src/twquant/data/providers.py#L649-L656) 與 [L779-L790](file:///home/tsshih/mygits/quant/src/twquant/data/providers.py#L779-L790)
- **Root cause**：`FinMindProvider` 公司行動解析與抓取含三項靜默風險路徑：
  1. 第 779 行 `if total_stock_twd > 0.0 and (stock_ex_raw or cash_ex_raw): ex_d = date.fromisoformat((stock_ex_raw or cash_ex_raw)[:10])`：台股常見現金股利與股票股利分開除息／除權（或除息日已公告而除權日尚未訂定呈空字串），此時 `or cash_ex_raw` 會**靜默把除息日張冠李戴為股票股利除權日**。
  2. 第 781 行硬編碼 `share_ratio = 1.0 + (total_stock_twd / 10.0)` 並直接標註 `validation_status="VERIFIED"`，對台灣**彈性面額股票**（如 5 元面額 `6531` 愛普*、1 元面額 `4763` 材料-KY 等）會產生 2 倍至 10 倍配股率錯誤卻仍標示為已驗證。
  3. 第 649–656 行於 `symbols=None` 呼叫全市場公司行動抓取時，`if symbols is not None:` 直接靜默跳過 `TaiwanStockCapitalReductionReferencePrice`，導致全市場同步遺漏全部減資事件且無任何警告。
- **Reproduction steps**：檢視 `providers.py:779-782` 並傳入 `StockEarningsDistribution=1.0, CashExDividendTradingDate="2024-07-01", StockExDividendTradingDate=""` 測試 `_parse_dividends()`；或以 `symbols=None` 呼叫 `FinMindProvider.fetch("corporate_actions", ...)`。
- **Expected result**：缺 `StockExDividendTradingDate` 時不應借用 `CashExDividendTradingDate`（應標記缺日期／`UNSUPPORTED_MISSING_TERMS`）；非標準面額標的應核對面額中繼資料或降級驗證狀態；`symbols=None` 跳過減資 API 時應顯式拋錯或記錄警告。
- **Actual result**：靜默誤派日期、無條件除以 10 並標示 `VERIFIED`、靜默跳過減資抓取。
- **Financial impact**：對分開除權息標的造成錯誤日期報酬暴漲暴跌；對彈性面額配股標的造成嚴重股數調整錯誤；全市場回補時漏抓減資事件。
- **Recommended fix**：移除 `or cash_ex_raw` 回退（僅用 `stock_ex_raw`，若空則標 `UNSUPPORTED_MISSING_TERMS`）；在 `security_master` 引入 `par_value_twd` 欄位，未知面額者配股標註風險旗標或以 TWSE/TPEx `每仟股無償配股` 交叉驗證；`symbols=None` 時改採 TWSE `TWTAUU` 全市場區間查詢或顯式拋出 `ValueError`。
- **Regression test**：須於修復時新增單元測試覆蓋上述三路徑（`test_finmind_stock_div_missing_ex_date_not_using_cash_date`, `test_finmind_corporate_actions_symbols_none_warns_or_raises`）。

---

### AUDIT-1.2B-010
- **Severity**：**P1**
- **Affected file and line number**：[domain.py](file:///home/tsshih/mygits/quant/src/twquant/domain.py#L371-L391)、[loader.py](file:///home/tsshih/mygits/quant/src/twquant/data/loader.py#L258-L277)、[corporate_actions.py](file:///home/tsshih/mygits/quant/src/twquant/data/corporate_actions.py#L490-L499)
- **Root cause**：
  1. `normalize_corporate_actions_frame()` 對負現金或非正比率事件標示 `validation_status="INVALID"` 並允許入庫保存，但 `CorporateAction.__post_init__` 僅放寬 `UNSUPPORTED_MISSING_TERMS` 與 `UNSUPPORTED_EVENT_TYPE` 且強制 `cash_per_share >= 0`, `share_ratio > 0`，導致一旦 `PROCESSED` `corporate_actions` 含任何 `INVALID` 紀錄，`PointInTimeDataLoader.view()` 即直接崩潰拋出 `ValueError`。
  2. `classify_valuation_metric()` 僅在 `source.lower() == "finmind"` 時將 `pe == 0.0` / `pb == 0.0` 轉為 `NaN (INVALID_DENOMINATOR)`；若其他來源（如 `twse` / `tpex` / `unknown`）回傳數值 `0.0`，會錯誤標示為 `0.0 (ZERO)`——在正股價下 `PE=0` 或 `PB=0` 數學上不可能成立。
- **Reproduction steps**：寫入一筆 `cash_per_share=-1.0, validation_status="INVALID"` 至 `corporate_actions` 後呼叫 `loader.view(...)`；或呼叫 `classify_valuation_metric(0.0, metric="pe", source="unknown")`。
- **Expected result**：`loader.view()` 應能安全載入或顯式隔離 `INVALID` 事件而不崩潰；任何來源之 `pe == 0.0` 與 `pb == 0.0` 皆應統一正規化為 `NaN (INVALID_DENOMINATOR)`。
- **Actual result**：`loader.view()` 拋出 `ValueError` 中斷查詢；非 FinMind 來源之 `pe=0.0` 回傳 `(0.0, "ZERO")`。
- **Financial impact**：單一異常公司行動紀錄即可讓全市場 PIT 讀取崩潰；非 FinMind 估值來源之零值 sentinel 可能被誤認為「極低 PE 價值股」排入前段班。
- **Recommended fix**：在 `CorporateAction` 明確處理 `INVALID` 狀態（或於 `loader._load_pit_corporate_actions` 隔離並記錄警告），並將 `classify_valuation_metric()` 中 `val == 0.0` 且 `metric in {"pe", "pb"}` 一律歸類為 `NaN (INVALID_DENOMINATOR)`（不分來源）。
- **Regression test**：須於修復時新增 `test_loader_handles_invalid_corporate_action_safely` 與 `test_classify_valuation_zero_pe_pb_all_sources`。

---

## P2 — 可維護性與效能擴展性問題

### AUDIT-1.2B-011
- **Severity**：**P2**
- **Affected file and line number**：[cli.py](file:///home/tsshih/mygits/quant/src/twquant/cli.py#L256-L322)、[providers.py](file:///home/tsshih/mygits/quant/src/twquant/data/providers.py#L404-L468) 與 [L1590-L1605](file:///home/tsshih/mygits/quant/src/twquant/data/providers.py#L1590-L1605)
- **Root cause**：
  1. `twquant update` CLI 僅增量更新 `daily_prices`，完全未更新 `corporate_actions`、`valuations` 或觸發 `build_total_return_prices()`，實務執行例行更新後將立刻導致價格與公司行動／估值／TRI 脫節。
  2. `DataSyncPipeline._advance_watermarks()` 對 `corporate_actions` 記錄 `max(ex_date)` 而非 `requested_end`，導致數月無配息標的每次增量更新都重複回抓數月資料。
  3. `evaluate_data_sources()` 中 `twse.implemented_datasets` 仍未列出已實作於 `TWSEProvider.fetch()` 的 `valuations`；而 `TWSEProvider.fetch_ex_right_dividend()`、`TPExProvider.fetch_ex_right_dividend()`、`TPExProvider.fetch_valuations()` 尚未接軌至標準 `DataProvider.fetch()` 介面。
- **Reproduction steps**：檢視 `cli.py:303-322` 及 `data/processed/corporate_actions/_watermarks.json`（`2330` 水位停在 `2025-06-12` 而非請求迄日 `2025-08-31`）。
- **Expected result**：`twquant update` 應能同步更新所有已啟用資料集並重建衍生序列；水位應區分「資料最新事件日」與「已查詢迄日」；Provider 能力矩陣與介面應保持一致。
- **Actual result**：執行 `twquant update` 後衍生表與估值保持陳舊；水位未記錄已查詢迄日。
- **Financial impact**：長期每日運維時易發生漏抓最新除權息與估值未同步的操作事故。
- **Recommended fix**：為 `twquant update` 新增 `--include-actions`, `--include-valuations`, `--build-total-return`（預設對已存在資料集聯動更新）；在水位紀錄增設 `last_queried_end_date`；將 TWSE/TPEx 估值與公司行動整合至 `fetch()` 並更新 `evaluate_data_sources()`。
- **Regression test**：新增 CLI `twquant update` 全鏈路聯動更新離線測試。

---

### AUDIT-1.2B-012
- **Severity**：**P2**
- **Affected file and line number**：[adjustments.py](file:///home/tsshih/mygits/quant/src/twquant/data/adjustments.py#L217-L415)
- **Root cause**：
  1. **中斷後永久 NaN 傳播與視窗獨立性衝突**：遇到 `UNSUPPORTED_CORPORATE_ACTION`（例如 `3481` `2024-08-26` 減資）後，`series_broken_status` 永久鎖死，連之後 247 個正常交易日的單日報酬 `daily_total_return` 與 `2025-05-22` 正常現金股利亦全數抹為 `NaN`。這雖避免了跨越不支援事件的錯誤累積報酬，但也導致「從 `2024-09-01` 起算之子視窗」與「完整歷史視窗」在 2025 年的 20/60/120 日動能因子上完全不一致（前者有效、後者為 `NaN`）。
  2. **純 Python 逐列迴圈效能限制**：實測 50 檔 × 252 日（12,600 列、5,520 事件）耗時 **`3.39 s`**、峰值記憶體 `30.38 MB`；線性推估全市場 1,800 檔 × 10 年（約 450 萬列）單次全量重算需約 **20 分鐘**（與既有開放項目 `ISSUE-015` 相符）。
- **Reproduction steps**：比較 `3481` 在 `2024-01-02..2025-08-29`（2025-06 全為 `NaN`）與 `2024-09-01..2025-08-29`（2025-06 全為有效有限值）之輸出，並執行效能基準腳本。
- **Expected result**：在不跨越不支援事件之純區間（如中斷點之後的新區段），應明確區分「不可跨段比較的累積 TRI 區段編號（`segment_id`）」與「段內有效的 `daily_total_return`」，使中斷點之後 20/60/120 日純段內報酬具備視窗獨立性；並於全市場回補前向量化核心迴圈。
- **Actual result**：單次不支援事件使該標的從此永久退出所有後續年度之價格型因子研究。
- **Financial impact**：台股常見現金減資或現金增資，若每次未具完整條款之事件皆永久報廢該標的餘生所有日報酬，數年回測後股票池將出現嚴重樣本流失與選擇偏差。
- **Recommended fix**：引入 `tri_segment_id`（遇不支援事件時將事件當日設為 `NaN` / `UNSUPPORTED_CORPORATE_ACTION`，並於下一個有效交易日開啟新 `segment_id` 重新以 `base_index=100` 起算，下游計算 $N$ 日報酬時強制要求起迄日屬同一 `segment_id`），兼顧「絕不跨不支援事件造假報酬」與「段後視窗獨立性」；並於 P1.2C 階段以 NumPy 向量化加速計算。
- **Regression test**：新增跨段 `segment_id` 隔離與段後視窗獨立性測試。

---

## P3 — 次要文件與資料覆蓋衛生問題

### AUDIT-1.2B-013
- **Severity**：**P3**
- **Affected file and line number**：[P1_2B_VALIDATION.md](file:///home/tsshih/mygits/quant/docs/audit/P1_2B_VALIDATION.md#L17-L29)、[PROGRESS.md](file:///home/tsshih/mygits/quant/PROGRESS.md#L10)、[P1_2B_CROSS_CHECK.md](file:///home/tsshih/mygits/quant/docs/audit/P1_2B_CROSS_CHECK.md)
- **Root cause**：
  1. 本機實盤 `./data` 中**無任何真實反分割（Reverse Split）事件**（0 筆），反分割僅經合成單元測試驗證，尚未實盤驗證。
  2. 本機 `./data/processed/valuations` 僅涵蓋 4 檔非 ETF 標的（`2330`, `2884`, `3481`, `6488`），未涵蓋另外 4 檔已有價格之普通股（`2317`, `1563`, `1701`, `2888`）。
  3. `P1_2B_VALIDATION.md` 與 `PROGRESS.md` 宣告 `research_ready=True` 與 `GO for P1.2C`，卻未揭露 4/9 檔標的未同步 `corporate_actions` 導致實盤 `total_return_prices` 毀損之事實。
- **Reproduction steps**：比對 `./data/processed/{daily_prices,corporate_actions,valuations}` 之標的清單並檢閱 `P1_2B_VALIDATION.md`。
- **Expected result**：實作驗證報告應如實標記反分割實盤驗證為 `NOT VERIFIED`，並明確揭露各資料集標的覆蓋不對稱問題，不得在 44.4% 標的漏除權息下宣告 `research_ready=True`。
- **Actual result**：報告呈現全面綠燈與 `GO for P1.2C`。
- **Financial impact**：誤導研究人員誤以為現存 `./data` 全體 9 檔標的皆已可直接用於動能與估值研究。
- **Recommended fix**：修復 `AUDIT-1.2B-001` 後補抓 `2317`, `1563`, `1701`, `2888` 之公司行動與估值、補抓至少 1 檔真實台股反分割標的（如 `00632R` 等）納入實盤驗證，並更新驗證報告與 `PROGRESS.md`。
- **Regression test**：於實盤盤點腳本檢查 `daily_prices`、`corporate_actions`（含水位）與 `valuations`（排除 ETF）之標的對齊度。
