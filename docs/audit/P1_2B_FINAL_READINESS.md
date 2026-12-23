# TWQuant Phase 1.2B 最終獨立放行決策與就緒度報告（FINAL READINESS）

- **評估日期**：2026-12-22
- **評估原則**：
  - 每一項 `GO` 必須具備獨立實證佐證。
  - 殘餘缺陷僅阻斷其「實質影響之能力」，不因未來階段功能（P1.2C/P2–P6）尚未實作而否決當前階段完成度，亦不要求無明確正確性或擴展性證據之架構重寫。
  - 優先考量金融正確性、可重現性、資料完整性與務實研究就緒度。

---

## 一、八項能力最終獨立放行決策總表（Section 15）

| # | 評估能力項目 | 獨立放行決策 | 核心依據與限制條件 |
|---|---|---|---|
| **1** | **Phase 1.2B 整體完成度**（Phase 1.2B overall completion） | **CONDITIONAL GO** | 原先 10 項 P0/P1 缺陷之核心修復紮實（原 33/33 P1.2B 稽核測試全過、2,500 組新隨機帳本誤差 `<= 9.02e-16`、本機 9 檔實盤完全對帳），但本次二次稽核揭露 6 項 P1 邊界／契約缺陷（`AUDIT-1.2B-FINAL-001`, `002`, `003`, `004`, `005`, `008`），須完成針對性修補並使 `tests/audit/p1_2b_final/` 10 項失敗測試轉綠後，方可宣告 Phase 1.2B 無條件結案。 |
| **2** | **小規模動能因子實驗**（Small-scale momentum factor experiment，限本機已驗證 9 檔 2024–2025） | **GO** | 本機 9 檔（`0050`, `1563`, `1701`, `2317`, `2330`, `2884`, `2888`, `3481`, `6488`）皆具 `COMPLETE` 公司行動覆蓋（`_coverage.json`），全部 2,793 筆合格列與獨立 50 位 `Decimal` 帳本精確吻合（`<= 2.72e-16`），原始價 0 異動，`2888` 現增與 `3481` 減資嚴格阻斷為 `NaN`，且 9 檔均無歷史面額變更問題。於離線唯讀使用 `PointInTimeDataLoader(strict_research_scope=True)` 時，不受新發現之管線邊界缺陷影響，**可直接展開小規模動能因子實驗**。 |
| **3** | **收盤對收盤動能研究**（Close-to-close momentum research） | **CONDITIONAL GO** | 純計算核心（`compose_chronological_events` ＋ `compute_adjusted_and_total_return_series`）已達 IEEE-754 機器精度且通過 1/5/10/20/60/120 日視窗獨立性驗證。擴展至新標的或持續更新前須滿足條件：(1) 強制以 `require_coverage=True` 建構並修復 `AUDIT-1.2B-FINAL-003`/`004`；(2) 修復 `AUDIT-1.2B-FINAL-005`/`008`（相容性失效與全量重建移除殘留列）；(3) 排除含未驗證歷史面額變更之配股標的直到 `AUDIT-1.2B-FINAL-001` 修復。 |
| **4** | **開盤對開盤前瞻標籤產生**（Open-to-open forward label generation） | **CONDITIONAL GO** | `tr_open_exit[t+h] / tr_open_entry[t]` 與 `compute_open_to_open_holding_return()` 均精確吻合 2,500 組獨立帳本（`<= 8.33e-16`）與 25 筆實盤事件，並與 `MarketDataView` 嚴格隔離。放行條件：(1) 下游一律使用 `compute_open_to_open_holding_return()` 或成對 `tr_open_exit[t+h] / tr_open_entry[t]`，嚴禁誤用單欄 `tr_open[t+h] / tr_open[t]` 或於 `09:00` 盤中取用 `tr_open_entry`；(2) 修復 `AUDIT-1.2B-FINAL-002`（`as_of` 須同步過濾 `daily_prices`）與 `AUDIT-1.2B-FINAL-003`（連續日曆覆蓋檢核）。 |
| **5** | **估值型研究**（Valuation-based research — PE / PB / DY） | **CONDITIONAL GO** | `AUDIT-1.2B-003`（共用歷史市場轉板與上市前後隔離）與 `AUDIT-1.2B-010`（7 態分類、跨供應商 `PE=0/PB=0 -> INVALID_DENOMINATOR`、負值保留、`DY=0 -> ZERO`）皆已 **`VERIFIED_FIXED`**；原 4 檔 40/40 隨機交易日與 TWSE/TPEx 官方 100% 一致。放行條件：(1) 於可連線環境對新增 4 檔（`2317`, `1563`, `1701`, `2888`）抽樣對照 TWSE `BWIBBU`（目前離線 `NOT VERIFIED`）；(2) 重同步 `./data/processed/valuations` 以補齊 1.2B.2 `raw_*` 欄位（`AUDIT-1.2B-FINAL-009`）。 |
| **6** | **Phase 1.2C 基本面資料整合**（Phase 1.2C fundamental data integration） | **CONDITIONAL GO** | `coverage.py`、`market_membership.py`、`resolve_primary_keys()` 與 `ParquetDuckDBStorage` 之可重用介面設計良好，無須架構重寫即可承接月營收與季報。放行條件：接入 Phase 1.2C 前，須先修補 `AUDIT-1.2B-FINAL-004`（未驗證／無覆蓋資料集不得標 `ready=True`）、`AUDIT-1.2B-FINAL-005`（相容性檢核補齊 `security_master_version` 與無 CA 路徑）及 `AUDIT-1.2B-FINAL-008`（全量重建改用 `write()`），避免缺陷於基本面與衍生資料放大。 |
| **7** | **全市場歷史資料回補**（Full-market historical data backfill, 2015+） | **NO GO** | 受多項實質缺陷直接阻斷：(1) **`AUDIT-1.2B-FINAL-001`**（TWSE/TPEx 單一快照面額回溯會對曾變更面額之台股如 `4763` 產生 2–10 倍股票股利錯誤）；(2) **`AUDIT-1.2B-FINAL-003`/`004`/`008`**（預設 CLI 覆蓋繞過、非交易日縫隙與重分類殘留列）；(3) **`AUDIT-1.2B-011`**（`twquant update` 尚未聯動多資料集）；(4) **`AUDIT-1.2B-012`**（缺 `tri_segment_id` 導致現金減資／現增標的餘生永久 `NaN` 樣本流失，且純 Python 迴圈 450 萬列重建耗時約 20 分鐘）；(5) 尚缺 TPEx 歷史下市櫃名單與實盤反分割事件驗證（`AUDIT-1.2B-013`）。 |
| **8** | **完整歷史投組回測**（Full historical portfolio backtesting） | **NO GO** | 除全市場歷史資料回補之全部阻斷項外，尚缺後續階段必要元件：Phase 1.2C PIT 月營收與季報（`ISSUE-006`）、歷史漲跌停價與官方停牌檔、下市最終結算處置、減資／現增完整帳務條款，以及 P2–P5 模組（`universe`, `factors`, `strategies`, `portfolio`, `execution`, `analysis`, `reporting`）。 |

---

## 二、最小必要修補路徑（解除所有 `CONDITIONAL GO` 之建議順序）

本次發現之 6 項 P1 與 2 項 P2 缺陷皆為**局部、明確且無須架構重寫**的精準修復（預估總改動量約 100–150 行生產程式碼）：

1. **第一批（解除 Phase 1.2B 結案與 Phase 1.2C 接入條件，共 6 項 P1）**：
   - `AUDIT-1.2B-FINAL-004`：CLI `download --build-total-return` / `build-total-return` 改為 `require_coverage=True`；`DataValidator.validate_storage()` 對 `twquant_adjustments` 無條件執行覆蓋檢核，且若含 `UNVERIFIED_CORPORATE_ACTIONS` 或 0 筆有效列則回報 `total_return_ready=False`。
   - `AUDIT-1.2B-FINAL-008`：`sync.py` `build_total_return_prices()` 改呼叫 `storage.write()` 取代 `upsert_incremental()`，確保重分類剔除之舊列徹底清除。
   - `AUDIT-1.2B-FINAL-005`：`loader.py` `_is_materialized_tr_pit_compatible()` 補齊 `security_master_version` 比對，並將 `daily_prices_version` 與 `research_markets` 檢核移至無 `corporate_actions` 提早返回之前。
   - `AUDIT-1.2B-FINAL-002`：`adjustments.py` `compute_open_to_open_holding_return()` 在 `as_of is not None` 時同步以 `date <= cutoff.date()` 與 `available_at <= cutoff` 過濾 `daily_prices`。
   - `AUDIT-1.2B-FINAL-003`：`coverage.py` 新增 `CoverageAssessment.covers_interval(start_exclusive, end_inclusive)` 並於 `adjustments.py` 取代單日 `covers_date(row_date)`。
   - `AUDIT-1.2B-FINAL-001`：為 `security_master.par_value_twd` 標註單一快照來源（防止未核對全期間面額變更表即標 `VERIFIED`），並使顯式 `par_values` 仍受 `DataSyncPipeline._resolve_stock_dividend_par_values()` 的歷史 `面額變更` 防呆約束。
2. **第二批（補齊 P2 決定性與增量邊界）**：
   - `AUDIT-1.2B-FINAL-006`（`_find_earliest_dirty_index()` 檢核停牌日事件與 `base_index` 變更）與 `AUDIT-1.2B-FINAL-007`（`deduplicate_corporate_actions()` 加入 `source`, `source_event_id` 確定性平手鍵）。
3. **驗收關卡**：
   - 確認 `uv run pytest -v`（含 `tests/audit/p1_2b_final/` 全部 22 項測試）、`uv run ruff check .` 與 `uv run ruff format --check .` 全數通過（`0 failed`），即可將項目 1、3、4、6 全面升級為 **`GO`**。
