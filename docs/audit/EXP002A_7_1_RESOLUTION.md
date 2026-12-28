# EXP002A.7.1 — Stage B 資料取得正確性修復報告（Resolution）

- **日期**：2026-12-28
- **依據稽核**：[`EXP002A_6B_ACQUISITION_AUDIT.md`](file:///home/tsshih/mygits/quant/docs/audit/EXP002A_6B_ACQUISITION_AUDIT.md)、[`EXP002A_6B_ACQUISITION_ISSUES.md`](file:///home/tsshih/mygits/quant/docs/audit/EXP002A_6B_ACQUISITION_ISSUES.md)
- **嚴格範疇**：修復 `AUDIT-EXP002A6B-001`～`010`、完成 `AUDIT-EXP002A6B-011` 針對性 PIT 隔離防護、記錄 `AUDIT-EXP002A6B-012` 處置策略（詳見 [`EXP002A_7_1_REMAINING_ISSUES.md`](file:///home/tsshih/mygits/quant/docs/audit/EXP002A_7_1_REMAINING_ISSUES.md)）。
- **未觸碰區域**：`data/exp002a_stage_b/`、`data/exp002a_historical/`、`tests/audit/*`、`experiments/exp003b_*`。

---

## 總表

| Issue | 嚴重度 | 狀態 | 主要修改檔案 | 回歸測試 |
| --- | :---: | :---: | --- | --- |
| `AUDIT-EXP002A6B-001` | P1 | **FIXED** | `stage_b_acquisition.py` | `test_001_*` |
| `AUDIT-EXP002A6B-002` | P1 | **FIXED** | `stage_b_acquisition.py`, `stage_b_report.py` | `test_002_*` |
| `AUDIT-EXP002A6B-003` | P1 | **FIXED** | `stage_b_acquisition.py` | `test_003_*` |
| `AUDIT-EXP002A6B-004` | P1 | **FIXED** | `stage_b_acquisition.py` | `test_004_*` |
| `AUDIT-EXP002A6B-005` | P2 | **FIXED** | `stage_b_acquisition.py` | `test_005_*` |
| `AUDIT-EXP002A6B-006` | P2 | **FIXED** | `stage_b_acquisition.py` | `test_006_*` |
| `AUDIT-EXP002A6B-007` | P2 | **FIXED** | `stage_b_acquisition.py` | `test_007_*` |
| `AUDIT-EXP002A6B-008` | P2 | **FIXED** | `stage_b_acquisition.py` | `test_008_*` |
| `AUDIT-EXP002A6B-009` | P1 | **FIXED** | `stage_b_acquisition.py`, `stage_b_cli.py` | `test_009_*` |
| `AUDIT-EXP002A6B-010` | P1 | **FIXED** | `src/twquant/data/coverage.py`, `src/twquant/data/sync.py`, `stage_b_acquisition.py` | `test_010_*` |
| `AUDIT-EXP002A6B-011` | P1 | **PARTIAL (Scoped PIT Quarantine)** | `src/twquant/data/corporate_actions.py`, `src/twquant/data/adjustments.py`, `src/twquant/data/__init__.py` | `test_011_*` |
| `AUDIT-EXP002A6B-012` | P3 | **DOCUMENTED (Deferred to EXP002A.7.2)** | — | 見 `EXP002A_7_1_REMAINING_ISSUES.md` |

---

## 逐項修復說明

### `AUDIT-EXP002A6B-001` (P1) — Provider 成功語意過於寬鬆
- **Root cause**：FinMind 以 `"success" not in msg.lower()` 子字串比對，會放行 `"unsuccessful"` / `"not successful"`；TPEx `exDailyQ` 完全未檢查 `stat` 欄位，會將 `{"stat": "error", "tables": []}` 誤判為 `SUCCEEDED_EMPTY`。
- **Code changes**：`validate_stage_b_payload()` 改採精確白名單 `msg.strip().lower() in {"success", "ok"}`；TPEx 強制要求無 truthy `"error"` 欄位、`"tables"` 存在（保留 legacy `aaData` 的 `SchemaDriftError`）且 `str(stat).strip().lower() == "ok"`。
- **Before / After**：`msg="unsuccessful"` 與 `{"stat":"error","tables":[]}` 從放行／`SUCCEEDED_EMPTY` 改為明確拋出 `InvalidEmptyResponseError`。
- **Remaining limitations**：仍需於 EXP002A.7.2 透過跨源對帳捕捉「HTTP 200 + `msg="success"` 但實質缺漏事件」（如實測抓出之 `finmind_dividend_6283`）。

### `AUDIT-EXP002A6B-002` (P1) — Payload 驗證缺少請求上下文（symbol 與經濟日期）
- **Root cause**：`validate_stage_b_payload()` 未接收 `expected_symbol`、`min_date`、`max_date`，接受錯誤 `stock_id` 與超出授權視窗／2026 年的經濟事件日期。
- **Code changes**：擴充 `validate_stage_b_payload()` 與所有呼叫端（`_execute_single_request()`、`_verify_cached_entry()`、`stage_b_report.py`）傳遞請求上下文；嚴格區分 FinMind 欄位語意：
  - `date` / `CashExDividendTradingDate` / `StockExDividendTradingDate`：強制 `<= 2025-12-31` 且落於 `[min_date, max_date]`。
  - `AnnouncementDate`：強制合法日期且 `<= 2025-12-31`（允許早於 `min_date`）。
  - `CashDividendPaymentDate`：僅驗證日期格式（合法的 2025-12 除息現金股利會於 2026-01 發放，實測共有 12 筆，不得誤判為 holdout 洩漏）。
- **Before / After**：跨標的 `stock_id` 與 2026 除息日從靜默通過改為拋出 `SchemaDriftError`；12 筆合法 2026-01 發放日正確區分。

### `AUDIT-EXP002A6B-003` (P1) — `fetch_state.jsonl` 斷行尾巴損壞
- **Root cause**：`_append_state()` 直接以 `"a"` 模式附加新行，若檔案結尾無 `\n` 或為截斷 JSON，會將新紀錄黏接於壞行後方導致資料雙雙遺失。
- **Code changes**：新增 `_load_state_with_diagnostics()` 與 `_repair_partial_state_tail_if_needed()`，於每次 append 前檢查結尾換行與末行 JSON 合法性，若異常則將壞行隔離至 `quarantine/fetch_state_corrupt_tail.*.txt` 並原子重寫合法紀錄後才附加新行。
- **Before / After**：截斷尾行不再破壞後續寫入紀錄，且保留可稽核隔離證據。

### `AUDIT-EXP002A6B-004` (P1) — `start` (`resume=False`) 狀態殘留導致不一致
- **Root cause**：`run(resume=False)` 僅清空記憶體 `state = {}`，未處理磁碟上既有 `fetch_state.jsonl`，造成 `status()` 與 `provider_coverage.json` 嚴重分歧。
- **Code changes**：新增 `_rotate_state_for_fresh_start()`，於 `resume=False` 時透過 `os.replace()` 原子歸檔既有 `fetch_state.jsonl` 為 `fetch_state.archived.*.jsonl`，**絕不刪除** `raw/` 下已下載之 `.json.gz` 檔案。
- **Before / After**：重新 `start` 後 `status()` 與 `provider_coverage.json` 100% 一致，原始快取安全保留。

### `AUDIT-EXP002A6B-005` (P2) — 僅驗證 `data[0]` 且 `TWTB8U` 欄位門檻過低
- **Root cause**：僅檢查首列，且 `twse_twtb8u` `min_cols=1`。
- **Code changes**：改為逐列驗證全部 `data[0..N]`（欄位型別、長度、`fields` 長度、ROC/ISO 日期、非空 symbol/stock_id），並將 `twse_twtb8u` 門檻提高至 `min_cols=9`（符合實際 9 欄格式）。
- **Before / After**：第 2+ 列缺欄位／壞日期或短欄位 `TWTB8U` 均拋出 `SchemaDriftError`。

### `AUDIT-EXP002A6B-006` (P2) — Manifest 未驗證 query params 日期
- **Root cause**：`validate_manifest_document()` 僅檢查外層 `start_date`/`end_date`，未檢查 `params` 內的 `startDate`/`endDate`/`d`/`ed`/`date`（含 ROC 日期）。
- **Code changes**：新增 `_parse_roc_or_iso_date()` 與 `_validate_request_param_dates()`，並於 `StageBRequestSpec.__post_init__()` 與 `validate_manifest_document()` 同步驗證所有 query params 日期 `<= 2025-12-31`、落於外層區間內且 `start <= end`。
- **Before / After**：如 TPEx `ed="115/01/02"` 或 FinMind `end_date="2026-03-01"` 皆立即遭 `StageBGuardError` 攔截。

### `AUDIT-EXP002A6B-007` (P2) — FinMind HTTP 200 JSON `status=402` 未重試與 HTTP-date `Retry-After`
- **Root cause**：FinMind 以 HTTP 200 回傳 `{"status": 402}` 時直接拋出不可重試的 `InvalidEmptyResponseError`；`Retry-After` 亦僅支援浮點秒數。
- **Code changes**：新增 `_parse_retry_after_header()`（支援數字秒數與 RFC 7231 HTTP-date）；`_execute_single_request()` 針對 FinMind HTTP 200 中 `status in {402, 429, 500, 502, 503, 504}` 轉為可重試 `TransportError`（`402` 預設冷卻 `60.0s`）。
- **Before / After**：`status=402` 會依冷卻時間與指數退避重試並成功恢復。

### `AUDIT-EXP002A6B-008` (P2) — Stale / Narrowed Manifest 未偵測
- **Root cause**：`_load_or_build_manifest(rebuild=False)` 直接重用既有 manifest，未比對 `union.csv` SHA-256、`include_optional_settlement` 與 `providers_filter`。
- **Code changes**：於 manifest 寫入 `union_csv_sha256`、`providers_filter`、`include_optional_settlement` 與 `manifest_fingerprint`；新增 `_check_manifest_freshness()`（並向下相容讀取既有不含 SHA-256 的 legacy manifest，改比對 symbol set）。
- **Before / After**：當 `union.csv` 變動或以較窄 `providers_filter` 建立之 manifest 被全量呼叫時，明確拋出 `StageBGuardError`。

### `AUDIT-EXP002A6B-009` (P1) — `validate()` 單一布林值隱藏未完成狀態
- **Root cause**：`validate()` 跳過 `NOT_FETCHED`、`FAILED`、`QUARANTINED`，即使未下載完成亦回傳 `valid=True`。
- **Code changes**：分離回傳 `manifest_valid`、`cache_integrity_valid`、`payload_valid`、`acquisition_complete`、`coverage_complete`、`normalization_ready`、`valid`（嚴格等於前五項之邏輯 AND），另支援 `providers_filter` 與 CLI `--allow-incomplete`（供 dry-run / partial 驗證使用）。
- **Before / After**：dry-run / partial / failed / quarantined 一律回傳 `valid=False`，並能清楚分辨檔案完整性與取得完成度。

### `AUDIT-EXP002A6B-010` (P1) — `CoverageRecord` 缺乏市場範圍導致跨市場假覆蓋
- **Root cause**：`CoverageRecord` 無 `market` 欄位，導致 `symbol=None` 的 `twse_twtauu` 紀錄誤覆蓋 TPEx 標的（如 `6488`）。
- **Code changes**：
  - `src/twquant/data/coverage.py`：`CoverageRecord` 擴充選填 `market`、`source_request_id`；`evaluate_symbol_coverage()` 擴充 `symbol_market`、`market_intervals`；bulk 紀錄（`symbol=None`）若 `market` 缺失或為 `UNKNOWN`，**絕不預設為 `ALL_MARKET`**，且交易所專屬紀錄僅匹配重疊之歷史市場分段（完整支援轉板標的）。
  - `src/twquant/data/sync.py`：針對 `twse`/`tpex`/`finmind` 的 `symbol=None` 同步紀錄顯式標記 `market="TWSE"/"TPEX"/"ALL_MARKET"`（不猜測未知 provider）。
  - `stage_b_acquisition.py`：`_rebuild_coverage()` 寫入 `market` 與 `source_request_id`，並提供唯讀轉換器 `stage_b_coverage_to_records()`。
- **Before / After**：`ALL_TWSE` 紀錄對 TPEx `6488` 不再回傳 `COMPLETE`；轉板標的未覆蓋段落明確標記 `PARTIAL`。

### `AUDIT-EXP002A6B-011` (P1, Targeted) — 缺漏公告時間之原始事件遭靜默丟棄
- **Root cause**：`deduplicate_corporate_actions()` 預設移除所有 `available_at=NaT` 列，導致 `0050` 配息（18/18）、`0050` 分割及減資事件在無明確 PIT 解決方案前被靜默歸零。
- **Code changes**：
  - `src/twquant/data/corporate_actions.py`：新增 `CorporateActionPitStatus`、`CorporateActionPitPartition`、`partition_corporate_actions_by_pit()`，以及 `deduplicate_corporate_actions(..., preserve_unverified_pit=False)`；啟用時保留 `available_at=NaT` 原始事件（絕不偽造時間戳）並標記 `pit_status="UNVERIFIED_MISSING_ANNOUNCEMENT_AT"`, `pit_quarantined=True`, `return_computable=False`。
  - `src/twquant/data/adjustments.py`：`compute_adjusted_and_total_return_series()` 與 `compute_open_to_open_holding_return()` 新增 `quarantine_unverified_pit=False`，啟用時若區間內存在被隔離之 `NaT` 事件，該日／持有期間會轉為 `UNVERIFIED_CORPORATE_ACTIONS`（`is_adjustment_valid=False`, `tri_segment_id=-1`, `NaN` 報酬），絕不當作零事件 `VALID`。
  - 保留預設 `False` 以 100% 維持既有 P1.2B / P1.2B.3 嚴格 `NaT` 契約測試向下相容。
- **Fixtures 驗證**：`0050` 現金股利、`0050` 1:4 分割、`3481` 減資、`6548` 非整數 2.5x 面額變更、`2888` 併購 3 版修訂 PIT 序列皆已建立回歸測試（`test_011_*`）。
- **Remaining limitations**：完整跨源正規化與官方公告時間回溯對齊仍屬 EXP002A.7.2 範圍。
