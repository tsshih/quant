# TWQuant Phase 1.2B 最終獨立複稽核問題清單（FINAL ISSUES）

- **複稽核日期**：2026-12-22
- **受稽核 Git Commit**：`7022c56c9c9ee79130e5576a0947e3f8bc5b1aa3`（`main`）＋ 未提交工作樹變更（Phase 1.2B、1.2B.1、1.2B.2，共 13 個修改追蹤檔與新增模組／測試／文件）
- **稽核原則**：
  - 零修改生產程式碼（`src/` 零異動）、零修改既有獨立稽核測試（`tests/audit/test_*.py` 與 `tests/audit/p1_2b/*` 雜湊完全保留）、零修改本機 `./data` 市場資料。
  - 所有開發端修復宣稱皆視為待驗證假設，經由獨立 50 位 `Decimal` 投資人帳本與全新突變／邊界測試重新檢核。
  - 新發現缺陷一律配置新編號 **`AUDIT-1.2B-FINAL-001` ~ `AUDIT-1.2B-FINAL-009`**，不重複使用歷史編號。

---

## 一、原始 13 項稽核問題（`AUDIT-1.2B-001` ~ `013`）獨立重評總表

| 原始編號 | 原嚴重度 | 問題摘要 | 複稽核判定 | 關鍵證據、程式碼位置與殘餘風險 |
|---|---|---|---|---|
| **AUDIT-1.2B-001** | P0 | 公司行動覆蓋完整性與衍生就緒閘道 | **PARTIALLY_FIXED** | `coverage.py`（`_coverage.json`）、`UNVERIFIED_CORPORATE_ACTIONS` 狀態、FinMind `RIGHTS_ISSUE` 解析與本機 9 檔補齊（`2317`/`1563`/`1701` 精確吻合、`2888` 阻斷）皆已實作並通過原測試。**惟仍存 2 項可繞過覆蓋閘道之缺陷**：(1) 從未抓取 `corporate_actions` 時，預設 `build_total_return_prices(require_coverage=False)`（CLI 預設路徑）與 `validator.py:1335` 仍產出 `VALID` 並回報 `total_return_ready=True`，且 100% 未驗證表亦回報 `total_return_ready=True`（`AUDIT-1.2B-FINAL-004`）；(2) 僅查交易日當日 `covers_date(row_date)`，忽略區間內非交易日（颱風休市）覆蓋缺口（`AUDIT-1.2B-FINAL-003`）。 |
| **AUDIT-1.2B-002** | P0 | 預先計算總報酬之 Point-in-Time 洩漏 | **PARTIALLY_FIXED** | `loader.py` `_compute_pit_total_return_prices()` 與 `deduplicate_corporate_actions()` 無條件剔除 `available_at=NaT` 均已生效，歷史修訂／遲到事件／微秒邊界與 `NaT` 隔離測試全數通過。**惟 `_is_materialized_tr_pit_compatible()`（`loader.py:454-487`）仍存 2 項失效漏洞**：漏檢 `security_master_version`（與自身 docstring 矛盾），且當 `corporate_actions` 不存在時直接 `return True` 繞過 `daily_prices_version` 與 `research_markets` 檢查（`AUDIT-1.2B-FINAL-005`）。 |
| **AUDIT-1.2B-003** | P0 | 歷史估值資格與市場轉板隔離 | **VERIFIED_FIXED** | 已抽離共用歷史市場解析器 [market_membership.py](file:///home/tsshih/mygits/quant/src/twquant/data/market_membership.py)，`daily_prices` 與 `valuations` 統一依觀測日解析 `[listing_date, delisting_date)` 與多列市場轉板（`EMERGING -> TWSE`、`TPEX -> TWSE`）；`validator.py:1148-1197` 亦加入 `valuation_pre_ipo_eligible_leak` 與 `valuation_post_delisting_eligible_leak` `ERROR` 檢核。本機 8 檔普通股估值皆已同步並通過隔離驗證。 |
| **AUDIT-1.2B-004** | P0 | 除息日開盤對開盤持有期報酬 | **PARTIALLY_FIXED** | 核心財務公式已完全修復：`total_return_prices` 明確分離 `tr_open_entry` 與 `tr_open_exit`，且 `compute_open_to_open_holding_return()` 在 2,500 組獨立隨機情境（`max_rel = 4.26e-16`）及 9 檔實盤事件窗全數精確吻合獨立帳本，並與 `MarketDataView` 隔離。**惟新函式 `compute_open_to_open_holding_return(as_of=...)`（`adjustments.py:1024-1037`）未對 `daily_prices` 套用 `as_of` 過濾**，傳入早於 `exit_date` 之 `as_of` 時會靜默讀取未來價格（`AUDIT-1.2B-FINAL-002`）。 |
| **AUDIT-1.2B-005** | P1 | 全量對增量計算一致性 | **PARTIALLY_FIXED** | `_find_earliest_dirty_index()`（`adjustments.py:725-820`）成功修復歷史價格修正、更早亂序抵達、缺段補齊、同版號高權威覆蓋及跨停牌中斷狀態維持（日／週／亂序／重疊／修正批次均通過）。**惟仍存 2 項邊界分歧**：(1) 尾端停牌日（`NaN` close）新事件與 `base_index` 變更未觸發重算（`AUDIT-1.2B-FINAL-006`）；(2) `build_total_return_prices(incremental=False)` 呼叫 `upsert_incremental()` 而非 `write()`，無法移除重分類後改判不合格之歷史殘留列（`AUDIT-1.2B-FINAL-008`）。 |
| **AUDIT-1.2B-006** | P1 | Schema、儲存與事件身分主鍵一致性 | **VERIFIED_FIXED** | [schemas.py](file:///home/tsshih/mygits/quant/src/twquant/data/schemas.py#L317-L343) 新增統一 `resolve_primary_keys()`（`corporate_actions` 實體主鍵 `("event_id", "revision", "source")`），並於 `storage.write()`、`storage.upsert_incremental()` 與 `validator.py` 全面一致採用；多來源與多修訂版共存通過 `DataValidator` 且經濟去重僅計入一次。（同優先級且同時間戳排列依賴另列 P2 `AUDIT-1.2B-FINAL-007`。） |
| **AUDIT-1.2B-007** | P1 | 跨停牌連續公司行動時間序列組合 | **VERIFIED_FIXED** | `compose_chronological_events()`（[adjustments.py](file:///home/tsshih/mygits/quant/src/twquant/data/adjustments.py#L168-L260)）依 `ex_date` 嚴格升序分組，同日共享進場股數基礎、跨日依先後放大後續股利且停牌期間不虛構再投資價格；經 2,500 組獨立帳本隨機測試（含 1,355 組停牌、11,033 事件、`0` 不變量失敗、`max_rel = 9.02e-16`）與正／反分割序列驗證完全正確。 |
| **AUDIT-1.2B-008** | P1 | 嚴格 Snapshot 研究範圍強制檢查 | **VERIFIED_FIXED** | `PointInTimeDataLoader.view()`、`snapshot()`（[loader.py](file:///home/tsshih/mygits/quant/src/twquant/data/loader.py#L649-L737)）、`MarketDataView` 與 `MarketSnapshot`（[domain.py](file:///home/tsshih/mygits/quant/src/twquant/domain.py#L430-L490)）一致強制 `strict_research_scope` 與 `research_markets`，並提供明確遷移函式 `reclassify_dataset_market_eligibility()`。 |
| **AUDIT-1.2B-009** | P1 | 供應商公司行動解析與面額語意 | **PARTIALLY_FIXED** | 已移除 `or cash_ex_raw` 除權日誤借、移除硬編碼 `/10.0`、實作官方 `par_value_twd` 解析與 `symbols=None` 減資失敗轉 `PARTIAL` 覆蓋。**惟面額歷史有效性防線仍存重大漏洞（`AUDIT-1.2B-FINAL-001`）**：(1) TWSE/TPEx OpenAPI 今日單一快照 `par_value_twd` 被回溯掛載至 `effective_date=listing_date`，當 `面額變更` 分割落在同步區間外時（例如只同步 2024 年 `4763`），會將舊 10 元面額配股靜默以新 1 元面額放大 10 倍標為 `VERIFIED`；(2) 顯式傳入 `par_values` 至 `FinMindProvider`／`_parse_dividends()` 會提前標為 `VERIFIED` 並直接繞過 `DataSyncPipeline._resolve_stock_dividend_par_values()` 的同批次 `面額變更` 防呆！ |
| **AUDIT-1.2B-010** | P1 | PE/PB 零值分類與 `INVALID` 事件安全載入 | **VERIFIED_FIXED** | `ValuationMetricStatus` 擴展為 7 態（新增 `UNKNOWN`），跨所有供應商統一將 `pe == 0.0`/`pb == 0.0` 正規化為 `(NaN, INVALID_DENOMINATOR)`、保留 `dividend_yield == 0.0` 為 `(0.0, ZERO)` 與負值為 `NEGATIVE`，並於 FinMind/TWSE/TPEx parser 保留 `raw_pe`/`raw_pb`/`raw_dividend_yield`；`CorporateAction` 與 `PointInTimeDataLoader` 安全承載 `INVALID` 紀錄不再崩潰。（本機舊 `valuations v0002` 未重同步補齊 `raw_*` 欄位另列 P3 `AUDIT-1.2B-FINAL-009`。） |
| **AUDIT-1.2B-011** | P2 | `twquant update` 多資料集聯動與 Provider 介面一致化 | **DEFERRED_ACCEPTABLE** | 依 Phase 1.2B.1/1.2B.2 範圍延後至 P1.2C；不影響既有離線小規模因子研究，但進入每日自動化更新與全市場回補前必須補齊 `update` 聯動更新 `corporate_actions`/`valuations`/`total_return_prices`。 |
| **AUDIT-1.2B-012** | P2 | 不支援事件後永久 `NaN`（缺 `tri_segment_id`）與純 Python 迴圈擴展性 | **DEFERRED_ACCEPTABLE** | 對 Phase 1.2B 9 檔小規模研究可接受（保守阻斷避免假報酬，且 `compute_open_to_open_holding_return()` 對中斷後不跨事件之視窗如 `3481` 2025-05 仍能正確計算）；**但對全市場 2015+ 歷史回補與多年期組合回測將造成嚴重樣本流失與 ~20 分鐘重建瓶頸，進入全市場階段前須實作 `tri_segment_id` 與向量化**。 |
| **AUDIT-1.2B-013** | P3 | 實盤反分割事件未驗證（0 筆）與資料集覆蓋衛生 | **DEFERRED_ACCEPTABLE** | 本機 9 檔之 `corporate_actions` 與 8 檔普通股 `valuations` 覆蓋不對稱已補齊；惟實盤反分割事件（如 `00632R`）仍為 `NOT VERIFIED`（僅有合成與推論單元測試驗證），建議於全市場回補時納入真實反分割樣本。 |

---

## 二、複稽核新發現問題清單（`AUDIT-1.2B-FINAL-001` ~ `009`）

### 嚴重度統計

| 嚴重度 | 定義 | 數量 | 新問題編號 |
|---|---|---:|---|
| **P0** | 直接毀損現存本機 9 檔資料或無法規避之前視洩漏 | **0** | — |
| **P1** | 重大正確性、覆蓋閘道、歷史面額或 PIT 失效缺陷（於特定管線／全市場／重分類路徑可觸發財務計算錯誤或洩漏） | **6** | `AUDIT-1.2B-FINAL-001`、`002`、`003`、`004`、`005`、`008` |
| **P2** | 邊界增量一致性或排列決定性缺陷 | **2** | `AUDIT-1.2B-FINAL-006`、`007` |
| **P3** | 本機落地資料與新版 schema 溯源欄位未重跑同步 | **1** | `AUDIT-1.2B-FINAL-009` |
| **合計** | — | **9** | — |

---

### AUDIT-1.2B-FINAL-001
- **Issue ID**：`AUDIT-1.2B-FINAL-001`
- **Severity**：**P1（High）**
- **Production source location**：
  - [providers.py](file:///home/tsshih/mygits/quant/src/twquant/data/providers.py#L815-L895)（`FinMindProvider._parse_dividends`）
  - [providers.py](file:///home/tsshih/mygits/quant/src/twquant/data/providers.py#L1655-L1671)（`TWSEProvider._fetch_security_master`）
  - [providers.py](file:///home/tsshih/mygits/quant/src/twquant/data/providers.py#L2178-L2192)（`TPExProvider._fetch_security_master`）
  - [sync.py](file:///home/tsshih/mygits/quant/src/twquant/data/sync.py#L780-L833)（`DataSyncPipeline._resolve_stock_dividend_par_values`）
- **Root cause**：歷史面額（`par_value_twd`）防呆存在兩條真實穿透路徑：
  1. **單一今日快照回溯至上市日**：`TWSEProvider`（`t187ap03_L`）與 `TPExProvider`（`mopsfin_t187ap03_O`）僅回傳**今日最新面額**，卻將該快照寫入 `effective_date = listing_date`。以真實台股 `4763`（材料*-KY，2025-06-30 面額由 10 元變更為 1 元，1 拆 10）為例，其 `security_master` 單列即成為 `effective_date=2015-11-09, par_value_twd=1.0`。而 `sync.py:809-825` 僅從已同步之本地 `corporate_actions` 尋找 `面額變更` 分割；若使用者僅同步 2024 年區間（`2025-06-30` 分割不在區間內），系統誤認無面額變更，將 2024 年 10 元面額時期之股票股利（如 `1.49782` 元）除以 `1.0` 標為 `VERIFIED`（`2.49782` vs 真實 `1.14978`）。
  2. **顯式 `par_values` 繞過同批次防呆**：當呼叫端以 `FinMindProvider(par_values={"4763": 1.0})` 或 `_parse_dividends(..., par_values=...)` 傳入面額時，`_parse_dividends()` 直接呼叫 `convert_stock_dividend_twd_to_share_ratio(..., has_unresolved_par_change=False)` 並標為 `VERIFIED`；隨後 `sync.py:782-795` 因只檢查 `validation_status == UNSUPPORTED_MISSING_TERMS` 而**完全跳過該列**，即使同一次抓取的 `TaiwanStockSplitPrice` 已包含 `2025-06-30 面額變更` 紀錄亦無法攔截。
- **Reproduction procedure**：
  ```bash
  ./venv/bin/uv run pytest tests/audit/p1_2b_final/test_provider_coverage_pit_incremental.py::test_audit_new_001_current_snapshot_par_value_must_not_silently_verify_pre_change_dividend tests/audit/p1_2b_final/test_provider_coverage_pit_incremental.py::test_audit_new_001b_explicit_par_values_bypasses_same_fetch_par_change_guard -v
  ```
- **Expected result**：無歷史面額變更時間軸佐證之單一快照（特別是 `par_value_twd != 10.0` 或未跨全期間核對 TWSE `TWTB8U`／面額變更清單者），絕不得將歷史股票股利靜默標為 `VERIFIED`；且顯式傳入 `par_values` 不得繞過歷史面額變更檢核。
- **Actual result**：兩項測試皆 **FAIL**：單一快照回溯測試產出 `validation_status='VERIFIED', shares_after_per_old_share=2.4978205387`（10 倍誤差）；顯式 `par_values` 測試即使同批次有 `2025-06-30 面額變更` 仍產出 `validation_status='VERIFIED', ratio=2.4978`。
- **Financial impact**：對曾變更面額之台股（如 `4763`、`6531`、`8476` 等），在歷史回補或分段下載時會造成 **2 倍至 10 倍股票股利股數失真**，直接摧毀調整後價格與總報酬指數。
- **Recommended fix**：
  1. 在 `security_master` 新增 `par_value_provenance`（區分 `CURRENT_SNAPSHOT` vs `HISTORICAL_VERIFIED`），或於同步公司行動前自動查詢官方全歷史 `TWSE TWTB8U`／`TaiwanStockSplitPrice` 面額變更日期清單；對僅有 `CURRENT_SNAPSHOT` 之 `par_value_twd` 且未能核實「`ex_date` 至快照日間無面額變更」者，一律標為 `UNSUPPORTED_MISSING_TERMS`。
  2. `_parse_dividends()` 在接獲非歷史時序之單一 `par_values` 映射時，仍須於 `DataSyncPipeline._resolve_stock_dividend_par_values()` 接受歷史 `面額變更` 交叉檢核，或直接改由管線統一解析面額（不於單純 parser 提前標 `VERIFIED`）。
- **Required regression test**：`test_audit_new_001_current_snapshot_par_value_must_not_silently_verify_pre_change_dividend` 與 `test_audit_new_001b_explicit_par_values_bypasses_same_fetch_par_change_guard`（已建於 [test_provider_coverage_pit_incremental.py](file:///home/tsshih/mygits/quant/tests/audit/p1_2b_final/test_provider_coverage_pit_incremental.py)）。

---

### AUDIT-1.2B-FINAL-002
- **Issue ID**：`AUDIT-1.2B-FINAL-002`
- **Severity**：**P1（High）**
- **Production source location**：[adjustments.py](file:///home/tsshih/mygits/quant/src/twquant/data/adjustments.py#L1024-L1037) 與 [L1138-L1152](file:///home/tsshih/mygits/quant/src/twquant/data/adjustments.py#L1138-L1152)（`compute_open_to_open_holding_return`）
- **Root cause**：`compute_open_to_open_holding_return()` 簽章接受 `as_of: datetime | None = None`，但僅將 `as_of` 傳遞給 `deduplicate_corporate_actions(corporate_actions, as_of=as_of)`，**完全未對 `daily_prices` 執行 `date <= as_of.date()` 與 `available_at <= as_of` 過濾**（與同檔 `compute_adjusted_and_total_return_series()` lines 632-648 的實作不一致）。
- **Reproduction procedure**：
  ```bash
  ./venv/bin/uv run pytest tests/audit/p1_2b_final/test_open_and_chronological.py::test_audit_new_002_open_to_open_as_of_must_filter_future_prices -v
  ```
- **Expected result**：當呼叫端傳入 `as_of = 2024-06-04 13:30+08:00` 並請求 `entry_date=2024-06-03, exit_date=2024-06-05` 時，`2024-06-05` 之價格 bar 尚未可用，應回傳 `is_valid=False, status='MISSING_EXIT_PRICE'`（或拋出顯式 PIT 違反例外）。
- **Actual result**：函式靜默讀取 `2024-06-05` 未來開盤價 `110.0`，回傳 `is_valid=True, status='VALID', gross_return=1.1, net_return=0.10`。
- **Financial impact**：若未來 P2 分析／回測模組呼叫 `compute_open_to_open_holding_return(..., as_of=cutoff)` 並仰賴 `as_of` 阻斷尚未實現之前瞻價格，將發生未來價格洩漏且價格與公司行動之 `as_of` 時間基準不一致。
- **Recommended fix**：比照 `compute_adjusted_and_total_return_series()`，在 `as_of is not None` 時同步以 `date <= cutoff.date()` 與 `available_at <= cutoff` 過濾 `work_prices`（或在設計上若 `as_of` 僅適用於分析端公司行動修訂版本，改名為 `actions_as_of` 並以文件明確區分）。
- **Required regression test**：`test_audit_new_002_open_to_open_as_of_must_filter_future_prices`（已建於 [test_open_and_chronological.py](file:///home/tsshih/mygits/quant/tests/audit/p1_2b_final/test_open_and_chronological.py)）。

---

### AUDIT-1.2B-FINAL-003
- **Issue ID**：`AUDIT-1.2B-FINAL-003`
- **Severity**：**P1（High）**
- **Production source location**：[adjustments.py](file:///home/tsshih/mygits/quant/src/twquant/data/adjustments.py#L349)（`_compute_symbol_series`）與 [L1122-L1135](file:///home/tsshih/mygits/quant/src/twquant/data/adjustments.py#L1122-L1135)（`compute_open_to_open_holding_return`）
- **Root cause**：覆蓋度檢查僅逐日測試**存在價格列之交易日** `coverage_assessment.covers_date(row_date)`（以及 `open-to-open` 中的 `bars_by_date` 集合），並未檢驗整個半開日曆區間 `(prev_valid_date, row_date]`（或 `(entry_date, exit_date]`）是否連續覆蓋。在台股實務中，公司行動原訂 `ex_date` 可能落於颱風休市日（如 `2884`/`1701` `2024-07-25` 凱米颱風休市）或個股停牌日（如 `0050` 停牌期間）。若 `2024-07-24..25` 恰好落在 `corporate_actions` 覆蓋缺口內，復市日 `2024-07-26` 與前一日 `2024-07-23` 雖各有覆蓋，卻會靜默漏掉 `2024-07-25` 的除權息事件並將 `2024-07-26` 標為 `VALID`！
- **Reproduction procedure**：
  ```bash
  ./venv/bin/uv run pytest tests/audit/p1_2b_final/test_provider_coverage_pit_incremental.py::test_audit_new_003_coverage_gap_on_non_trading_ex_date_must_not_mark_resumption_valid -v
  ```
- **Expected result**：當 `(2024-07-23, 2024-07-26]` 存在未覆蓋日曆缺口 `(2024-07-24, 2024-07-25)` 時，`total_return_prices` 的 `2024-07-26` 與 `compute_open_to_open_holding_return(2024-07-23 -> 2024-07-26)` 皆須標記 `UNVERIFIED_CORPORATE_ACTIONS` (`is_valid=False`)。
- **Actual result**：兩者皆回傳 `VALID`（`-5.0%` 未調整報酬）。
- **Financial impact**：分段或補抓公司行動若在休市日／停牌日留下日曆縫隙，會靜默遺漏該日除權息事件，重演 `AUDIT-1.2B-001` 類型之報酬毀損。
- **Recommended fix**：在 `CoverageAssessment` 新增 `covers_interval(start_exclusive, end_inclusive) -> bool`（驗證 `compute_missing_intervals(start_exclusive + 1 day, end_inclusive, self.covered_intervals) == ()`），並於 `_compute_symbol_series()` 與 `compute_open_to_open_holding_return()` 對 `(prev_valid_date, row_date]` 與 `(entry_date, exit_date]` 執行連續區間檢查。
- **Required regression test**：`test_audit_new_003_coverage_gap_on_non_trading_ex_date_must_not_mark_resumption_valid`（已建於 [test_provider_coverage_pit_incremental.py](file:///home/tsshih/mygits/quant/tests/audit/p1_2b_final/test_provider_coverage_pit_incremental.py)）。

---

### AUDIT-1.2B-FINAL-004
- **Issue ID**：`AUDIT-1.2B-FINAL-004`
- **Severity**：**P1（High）**
- **Production source location**：
  - [sync.py](file:///home/tsshih/mygits/quant/src/twquant/data/sync.py#L1138) 與 [L1182](file:///home/tsshih/mygits/quant/src/twquant/data/sync.py#L1182)（`build_total_return_prices` 預設 `require_coverage=False`）
  - [cli.py](file:///home/tsshih/mygits/quant/src/twquant/cli.py#L252) 與 [L595](file:///home/tsshih/mygits/quant/src/twquant/cli.py#L595)（CLI 未傳 `require_coverage=True`）
  - [validator.py](file:///home/tsshih/mygits/quant/src/twquant/data/validator.py#L1335-L1425)（`DataValidator.validate_storage`）
- **Root cause**：衍生就緒閘道存在兩條靜默假綠燈漏洞：
  1. **從未同步 `corporate_actions` 時完全跳過覆蓋檢查**：`build_total_return_prices()` 預設 `require_coverage=False`（且 CLI `download --build-total-return` 與 `build-total-return` 均未開啟），當儲存庫中無 `corporate_actions/_coverage.json` 且無 `_watermarks.json` 時，`sync.py:1138` 直接回傳 `coverage_assessments=None` 並將全部價格列標為 `VALID`；`validator.py:1335` 亦因 `if ca_cov_records is not None or ca_wm:` 為 `False` 而完全跳過覆蓋檢核，回報 **`errors=0, research_ready=True, total_return_ready=True`**！
  2. **100% 未驗證之 `total_return_prices` 仍回報 `total_return_ready=True`**：即使開啟 `require_coverage=True` 使所有列皆標記 `UNVERIFIED_CORPORATE_ACTIONS`（0 筆 `VALID`、`100% NaN`），`validator.py:1399-1425` 因僅計入 1 筆 `WARNING`（`total_return_adjustment_discontinuity`）而無 `ERROR`，仍將 `total_return_prices.research_ready` 與 `report.total_return_ready`、`report.adjusted_price_ready` 設為 **`True`**！
- **Reproduction procedure**：
  ```bash
  ./venv/bin/uv run pytest tests/audit/p1_2b_final/test_provider_coverage_pit_incremental.py::test_audit_new_004_all_unverified_total_return_dataset_must_not_report_total_return_ready tests/audit/p1_2b_final/test_provider_coverage_pit_incremental.py::test_audit_new_004b_never_fetched_corporate_actions_must_not_produce_valid_ready_tri -v
  ```
- **Expected result**：(1) 未同步 `corporate_actions` 時，CLI 與預設管線不得標為 `VALID` 且 `DataValidator` 不得回報 `total_return_ready=True`；(2) 若 `total_return_prices` 含 0 筆有效列或存在 `UNVERIFIED_CORPORATE_ACTIONS` 列，不得無條件回報 `total_return_ready=True`。
- **Actual result**：兩項測試皆 **FAIL**：兩情境下 `report.total_return_ready` 皆為 `True`（且情境 2 產出 100% 錯誤的 `VALID` 假總報酬）。
- **Financial impact**：使用者若執行 `twquant download --symbols 2317 --start 2024-01-01 --end 2024-12-31 --build-total-return`（忘記加 `--include-actions`），系統會靜默產出漏除息 `-250 bps` 的 `VALID` 總報酬且 `validate-data` 全面綠燈；或對全數 `NaN` 之未驗證表回報 `total_return_ready=True` 誤導下游研究管線。
- **Recommended fix**：
  1. 將 CLI `download --build-total-return` 與 `build-total-return` 改為強制傳入 `require_coverage=True`（或於 `DataValidator.validate_storage()` 對 `source == "twquant_adjustments"` 之 `total_return_prices` 無條件執行公司行動覆蓋檢核，不再因 `ca_cov_records is None and not ca_wm` 而跳過）。
  2. 在 `DataValidator.validate_storage()` 中，若 `total_return_prices` 存在 `UNVERIFIED_CORPORATE_ACTIONS` 列（或 `valid_row_count == 0`），強制將 `total_return_ready = False` 與 `adjusted_price_ready = False`（並回報明確診斷統計）。
- **Required regression test**：`test_audit_new_004_all_unverified_total_return_dataset_must_not_report_total_return_ready` 與 `test_audit_new_004b_never_fetched_corporate_actions_must_not_produce_valid_ready_tri`（已建於 [test_provider_coverage_pit_incremental.py](file:///home/tsshih/mygits/quant/tests/audit/p1_2b_final/test_provider_coverage_pit_incremental.py)）。

---

### AUDIT-1.2B-FINAL-005
- **Issue ID**：`AUDIT-1.2B-FINAL-005`
- **Severity**：**P1（High）**
- **Production source location**：[loader.py](file:///home/tsshih/mygits/quant/src/twquant/data/loader.py#L437-L504)（`PointInTimeDataLoader._is_materialized_tr_pit_compatible`）
- **Root cause**：預計算 `total_return_prices` 的相容性檢核存在兩處明確缺漏（另附一處遲到價格邊界）：
  1. **遺漏 `security_master_version` 比對**：`sync.py:1244` 已將 `security_master_version` 寫入 `total_return_prices` metadata，`loader.py:444` 的 docstring 亦明載「Materialized metadata does not match current ... `security_master`」，且 `_compute_pit_total_return_prices()` 的快取鍵包含 `sm_ver`，但 `_is_materialized_tr_pit_compatible()` 實作本體**完全未比對 `meta.get("security_master_version") != sm_ver`**！變更 `security_master` 不會使預計算 TRI 失效。
  2. **無 `corporate_actions` 時直接 `return True`**：`loader.py:454-456` 寫道 `if not self._has_dataset(DatasetName.CORPORATE_ACTIONS): return True`，直接跳過後方的 `daily_prices_version` 與 `research_markets` 比對！只要儲存庫尚未建立（或刪除）`corporate_actions`，嗣後修正 `daily_prices`（v0001 → v0002），`loader.view()` 仍回傳 v0001 陳舊的預計算 TRI（`raw_close=105.0` 而非修正後 `120.0`）！
  3. **補充觀察**：`_is_materialized_tr_pit_compatible()` 亦未檢查 `daily_prices` 是否含 `available_at > cutoff` 之遲到價格修訂，且 `_compute_pit_total_return_prices()` 僅讀取 `daily_prices` 既有 `research_eligible`/`market` 欄位，未在 `security_master` 變更但未重分類時動態重算市場資格。
- **Reproduction procedure**：
  ```bash
  ./venv/bin/uv run pytest tests/audit/p1_2b_final/test_provider_coverage_pit_incremental.py::test_audit_new_005_materialized_tr_must_invalidate_on_sm_and_no_ca_dp_mutation -v
  ```
- **Expected result**：(1) 更新 `security_master`（v0001 → v0002）時，`_is_materialized_tr_pit_compatible()` 須回傳 `False`；(2) 無 `corporate_actions` 下更新 `daily_prices`（105 → 120）時，`loader.view()` 須即時重算並回傳 `raw_close=120.0`。
- **Actual result**：測試 **FAIL**：更新 `security_master` 後相容性仍回傳 `True`；無 `corporate_actions` 下更新 `daily_prices` 後 `loader.view()` 仍回傳陳舊 `105.0`。
- **Financial impact**：依賴版本變動後快取／預計算表未失效，導致 PIT 查詢靜默回傳與當前 `daily_prices` 或 `security_master` 不一致之陳舊總報酬。
- **Recommended fix**：將 `daily_prices_version`、`security_master_version` 與 `research_markets` 的相容性檢核移至 `if not self._has_dataset(DatasetName.CORPORATE_ACTIONS):` 之前（對 `source == "twquant_adjustments"` 一律檢核），並於 `security_master` 更新時提示／觸發重分類或動態解析。
- **Required regression test**：`test_audit_new_005_materialized_tr_must_invalidate_on_sm_and_no_ca_dp_mutation`（已建於 [test_provider_coverage_pit_incremental.py](file:///home/tsshih/mygits/quant/tests/audit/p1_2b_final/test_provider_coverage_pit_incremental.py)）。

---

### AUDIT-1.2B-FINAL-006
- **Issue ID**：`AUDIT-1.2B-FINAL-006`
- **Severity**：**P2（Medium）**
- **Production source location**：[adjustments.py](file:///home/tsshih/mygits/quant/src/twquant/data/adjustments.py#L725-L820)（`_find_earliest_dirty_index`）與 [L882-L905](file:///home/tsshih/mygits/quant/src/twquant/data/adjustments.py#L882-L905)（`compute_incremental_adjusted_and_total_return`）
- **Root cause**：
  1. `_find_earliest_dirty_index()` 第 790 行僅於 `prev_valid_date is not None and np.isfinite(raw_c) and raw_c > 0.0` 時檢查區間公司行動；若序列尾端為停牌日（`raw_c = NaN`），嗣後該停牌日新增遲到公司行動，增量計算未標髒而保留舊狀態 `MISSING_PRICE`（`applied_event_ids=None`），與全量重算之 `MISSING_EX_DATE_PRICE`（含 `applied_event_ids`）分歧。
  2. `compute_incremental_adjusted_and_total_return()` 未檢核傳入之 `base_index` 是否與 `prev_df` 首個有效列之 `total_return_index` 一致；當 `base_index` 由 `100.0` 改為 `1000.0` 時，增量計算沿用 `100.0` 而不重算。
- **Reproduction procedure**：
  ```bash
  ./venv/bin/uv run pytest tests/audit/p1_2b_final/test_provider_coverage_pit_incremental.py::test_audit_new_006_incremental_halt_day_event_and_base_index_change -v
  ```
- **Expected result**：尾端停牌日抵達新公司行動時，增量輸出須與全量完全一致（`MISSING_EX_DATE_PRICE`）；變更 `base_index` 時須從頭重算並輸出 `1000.0`。
- **Actual result**：測試 **FAIL**：停牌日增量回傳 `'MISSING_PRICE'` 而非 `'MISSING_EX_DATE_PRICE'`；`base_index=1000.0` 增量仍回傳 `100.0`。
- **Financial impact**：停牌日事件診斷旗標在增量與全量間不一致（實質復牌後若再接續新交易日會觸發重算，故主要影響當日診斷一致性與 `base_index` 參數切換）。
- **Recommended fix**：在 `_find_earliest_dirty_index()` 中對 `NaN` 收盤列亦檢查 `(prev_valid_date, d_cur]` 之 `interval_events` 與 `adjustment_status`/`applied_event_ids`，並於開頭比對首個有效列 `total_return_index` 與 `base_index`（不等時回傳 `0`）。
- **Required regression test**：`test_audit_new_006_incremental_halt_day_event_and_base_index_change`（已建於 [test_provider_coverage_pit_incremental.py](file:///home/tsshih/mygits/quant/tests/audit/p1_2b_final/test_provider_coverage_pit_incremental.py)）。

---

### AUDIT-1.2B-FINAL-007
- **Issue ID**：`AUDIT-1.2B-FINAL-007`
- **Severity**：**P2（Medium）**
- **Production source location**：[corporate_actions.py](file:///home/tsshih/mygits/quant/src/twquant/data/corporate_actions.py#L345-L353)（`deduplicate_corporate_actions`）
- **Root cause**：`deduplicate_corporate_actions()` 排序鍵為 `["event_id", "revision", "_source_rank", "_avail_sort"]` 並採穩定排序（`mergesort`）與 `keep="last"`。當兩筆同事件紀錄具有相同 `revision`、相同 `_source_rank`（例如皆未列名於 `_SOURCE_PRIORITY` 而同為 `99`，或 `twse` 與 `tpex` 同為 `1`）及相同 `available_at` 時，缺少最終確定性平手打破鍵（tie-breaker，如 `source` 名稱或 `source_event_id`），導致輸入列順序 `[A, B]` 與 `[B, A]` 產生不同選定結果，違反輸入排列不變性。
- **Reproduction procedure**：
  ```bash
  ./venv/bin/uv run pytest tests/audit/p1_2b_final/test_open_and_chronological.py::test_audit_new_007_deduplicate_equal_rank_source_tie_must_be_permutation_invariant -v
  ```
- **Expected result**：對相同事件集合任意排列輸入列順序，`deduplicate_corporate_actions()` 必須輸出完全相同的勝出紀錄。
- **Actual result**：測試 **FAIL**：`[vendor_a, vendor_b]` 選出 `vendor_b`（`cash=4.0`），而 `[vendor_b, vendor_a]` 選出 `vendor_a`（`cash=3.5`）。
- **Financial impact**：若未來引入多組同權威等級供應商或自訂修正來源，事件選擇結果可能受檔案列順序影響而破壞可重現性。
- **Recommended fix**：將排序鍵擴充為 `["event_id", "revision", "_source_rank", "_avail_sort", "source", "source_event_id"]`（並對空值填 `""`），確保 100% 排列無關。
- **Required regression test**：`test_audit_new_007_deduplicate_equal_rank_source_tie_must_be_permutation_invariant`（已建於 [test_open_and_chronological.py](file:///home/tsshih/mygits/quant/tests/audit/p1_2b_final/test_open_and_chronological.py)）。

---

### AUDIT-1.2B-FINAL-008
- **Issue ID**：`AUDIT-1.2B-FINAL-008`
- **Severity**：**P1（High）**
- **Production source location**：[sync.py](file:///home/tsshih/mygits/quant/src/twquant/data/sync.py#L1251-L1256)（`DataSyncPipeline.build_total_return_prices`）
- **Root cause**：`build_total_return_prices()` 無論 `incremental=True` 或 **`incremental=False`（`twquant build-total-return --full-rebuild`）**，最後皆呼叫 `self._storage.upsert_incremental(ds_name, normalized, ...)`。`upsert_incremental()` 會將新計算的 `normalized` 與既有 `total_return_prices` 做聯集合併，**絕不刪除既有主鍵**。因此一旦某標的歷史列因 `security_master` 更正（例如修正 `listing_date`）並透過 `reclassify_dataset_market_eligibility()` 改判為 `research_eligible=False`，或自 `daily_prices` 刪除，即使執行 `--full-rebuild`，原本錯誤計入的上市前列仍**永久殘留於 `total_return_prices`**（保持 `research_eligible=True, market="TWSE"`），且因新版 metadata 已寫入最新的 `daily_prices_version`，`PointInTimeDataLoader.view()` 會判定預計算表相容並直接回傳該殘留上市前列！
- **Reproduction procedure**：
  ```bash
  ./venv/bin/uv run pytest tests/audit/p1_2b_final/test_provider_coverage_pit_incremental.py::test_audit_new_008_full_rebuild_must_remove_stale_ineligible_rows -v
  ```
- **Expected result**：將 `1563` `listing_date` 由 `2024-07-01` 更正為 `2024-07-02`、執行 `reclassify_dataset_market_eligibility(storage, "daily_prices")` 並執行 `build_total_return_prices(incremental=False)` 後，`total_return_prices` 應僅剩 `1` 列（`2024-07-02`），原上市前 `2024-07-01` 必須被移除。
- **Actual result**：測試 **FAIL**：`daily_prices` 合格列數已降為 `1`，但全量重建後的 `total_return_prices` 仍殘留 **`2` 列（含 `2024-07-01`）**！
- **Financial impact**：歷史市場轉板修正、IPO 日期勘誤或異常列剔除後，即使執行官方 `--full-rebuild` 亦無法清除已落地之錯誤 `total_return_prices` 列，導致上市前資料持續洩漏至 PIT 查詢與動能因子。
- **Recommended fix**：`build_total_return_prices()` 已計算出完整當前派生表（無論增量或全量模式皆包含全量 `(date, symbol)`），應改呼叫 `self._storage.write()`（以完整快照取代，且相同內容 SHA-256 仍具冪等性），而非 `upsert_incremental()`。
- **Required regression test**：`test_audit_new_008_full_rebuild_must_remove_stale_ineligible_rows`（已建於 [test_provider_coverage_pit_incremental.py](file:///home/tsshih/mygits/quant/tests/audit/p1_2b_final/test_provider_coverage_pit_incremental.py)）。

---

### AUDIT-1.2B-FINAL-009
- **Issue ID**：`AUDIT-1.2B-FINAL-009`
- **Severity**：**P3（Low）**
- **Production source location**：本機資料 `./data/processed/valuations/v0002.parquet` 與 `./data/processed/corporate_actions/v0003.parquet`（建置於 Phase 1.2B.1 `2026-12-22 11:10`，未於 Phase 1.2B.2 後重同步）
- **Root cause**：Phase 1.2B.2 僅更新了 `security_master v0003` 與 `total_return_prices v0003`，未以新版 1.2B.2 解析器重跑 `valuations` 與 `corporate_actions`。因此本機已儲存之 `valuations v0002` 尚未包含 1.2B.2 新增之 `raw_pe`、`raw_pb`、`raw_dividend_yield` 溯源欄位；`corporate_actions v0003` 中 `2884` 股票股利之 `notes` 亦仍殘留舊版字串 `par_value_10_twd_conversion`（而非新版 `par_value_verified_twd=10.0`）。
- **Reproduction procedure**：檢視 `./data/processed/valuations/v0002.parquet` 欄位與 `./data/processed/corporate_actions/v0003.parquet` 之 `notes` 欄位。
- **Expected result**：本機落地之實盤示範資料集應完整反映 Phase 1.2B.2 最新欄位契約（含 `raw_pe`/`raw_pb`/`raw_dividend_yield` 與 `par_value_verified_twd=10.0`）。
- **Actual result**：`valuations` 缺 `raw_*` 欄位（`raw_pe present: False`）；`2884` `notes` 仍為舊版標籤。（經獨立帳本驗算，所有數值與狀態本身均正確無誤。）
- **Financial impact**：無數值偏差，屬實盤示範資料與新版 schema 溯源欄位對齊之衛生項目。
- **Recommended fix**：下次連線同步或進入 P1.2C 回補時重跑 `valuations` 與 `corporate_actions`（併同補納至少 1 檔真實反分割標的如 `00632R`）。
- **Required regression test**：於實盤盤點檢核 `valuations` 包含 `raw_pe`/`raw_pb`/`raw_dividend_yield` 欄位。
