# EXP002A.6B — Stage B Acquisition Pipeline 稽核問題清單（P0 / P1 / P2 / P3）

- **稽核日期**：2026-12-24（Asia/Taipei）
- **主報告**：[EXP002A_6B_ACQUISITION_AUDIT.md](EXP002A_6B_ACQUISITION_AUDIT.md)
- **自動化對抗驗證測試**：`tests/audit/exp002a/test_exp002a_6b_acquisition_audit.py`
- **嚴重度統計**：**`P0 = 0`**、**`P1 = 7`**、**`P2 = 4`**、**`P3 = 1`**（合計 **`12`** 項）

| 編號 | 嚴重度 | 分類 | 影響檔案／位置 | 摘要 |
|---|---|---|---|---|
| `AUDIT-EXP002A6B-001` | **P1** | Acquisition / Coverage | `experiments/exp002a_universe/stage_b_acquisition.py:1276-1332` | HTTP 200 錯誤訊息破口：TPEx `stat="error"` 與 FinMind 含 `"success"` 子字串（如 `"unsuccessful"`）之空回應被誤標為權威 `SUCCEEDED_EMPTY` (`COMPLETE`) |
| `AUDIT-EXP002A6B-002` | **P1** | Acquisition / PIT | `experiments/exp002a_universe/stage_b_acquisition.py:1212-1350, 1773` | `validate_stage_b_payload` 未驗證回傳 `stock_id` 與日期範圍，錯股回應與 **2026 Holdout 資料列**會被靜默存檔並標記 `COMPLETE` |
| `AUDIT-EXP002A6B-003` | **P1** | Acquisition / Crash Recovery | `experiments/exp002a_universe/stage_b_acquisition.py:1407-1430` | `fetch_state.jsonl` 不完整尾行（partial write 無 `\n`）於 `resume` append 時與新紀錄黏接，導致新成功下載的狀態紀錄遭靜默破壞遺失 |
| `AUDIT-EXP002A6B-004` | **P1** | Acquisition / State Integrity | `experiments/exp002a_universe/stage_b_acquisition.py:1603, 1716, 1846` | `start` (`resume=False`) 不清空 `fetch_state.jsonl` 卻以空記憶體狀態覆寫 `provider_coverage.json`，造成 `status()` 與 `provider_coverage.json` 嚴重分歧 |
| `AUDIT-EXP002A6B-009` | **P1** | Coverage / Validation | `experiments/exp002a_universe/stage_b_acquisition.py:1886-1940` | `pipeline.validate()` 跳過所有 `NOT_FETCHED`、`FAILED` 與 `QUARANTINED` 請求，即使全數失敗或未抓完仍回傳 `valid=True` |
| `AUDIT-EXP002A6B-010` | **P1** | Coverage / Cross-Market | `experiments/exp002a_universe/stage_b_acquisition.py:1519-1538` & `src/twquant/data/coverage.py:65-80, 321-323` | `ALL_TWSE` 交易所大表（`symbol=None`）若直接映射至無 `market` 欄之 `CoverageRecord`，會將 TPEx 股票（如 `6488`）誤判為 `CAPITAL_REDUCTION` `COMPLETE` |
| `AUDIT-EXP002A6B-011` | **P1** | Normalization / PIT | `src/twquant/data/providers.py:785-788, 1064, 1106` & `src/twquant/data/corporate_actions.py:346-355` | `0050`（18/18 筆無 `AnnouncementTime`）、全部 `finmind_split` 與 `finmind_capred` 之 `available_at=NaT` 遭 `deduplicate_corporate_actions()` 100% 靜默丟棄（另屬 Stage B 正規化層阻斷點） |
| `AUDIT-EXP002A6B-005` | **P2** | Acquisition / Schema | `experiments/exp002a_universe/stage_b_acquisition.py:1244-1345` | Payload schema 驗證僅抽查 `data[0]` 忽略 `data[1..N]`，且 `twse_twtb8u` `min_cols=1`（實際 9 欄）過寬 |
| `AUDIT-EXP002A6B-006` | **P2** | Manifest / PIT Guard | `experiments/exp002a_universe/stage_b_acquisition.py:1007-1056` | `validate_manifest_document` 未核對 `params` 內日期參數（`start_date`/`end_date`/`startDate`/`endDate`/`d`/`ed`）是否與外層起訖日一致或越界 2026 |
| `AUDIT-EXP002A6B-007` | **P2** | Acquisition / Rate Limit | `experiments/exp002a_universe/stage_b_acquisition.py:1752-1813` | FinMind 以 HTTP 200 回傳 JSON `status=402` 額度耗盡時零重試即標 `FAILED`；HTTP-date 格式 `Retry-After` 未解析 |
| `AUDIT-EXP002A6B-008` | **P2** | Manifest / Staleness | `experiments/exp002a_universe/stage_b_acquisition.py:1477-1495` | `_load_or_build_manifest(rebuild=False)` 不驗證 `union_csv` 雜湊、`include_optional_settlement` 或先前窄化之 `providers_filter`，靜默沿用過期 manifest |
| `AUDIT-EXP002A6B-012` | **P3** | Financial Readiness / External | Stage B sources (`twse_twtauu`, `twse_twtb8u`, `twse_twt49u`, `finmind_*`) | 結構性外部資料限制：TPEx 缺官方減資與面額變更端點、減資與現金增資缺完整數值條款、一般公司行動缺歷史修訂軌跡、`security_master` 30 檔缺面額與 14 檔非 PIT 快照面額 |

---

## 嚴重度總計

- **P0（立即阻斷正在進行之 Session A 下載或造成不可逆資料破壞）**：**0 項**（現行 Session A 之 `stage_b_request_manifest.json` 經獨立驗證 100% 正確、零 2026 請求、零 Stage A 重抓、零 Token 洩漏，可安全繼續跑完）。
- **P1（進入 Stage B 凍結／Coverage 橋接／Normalization 前必須修復）**：**7 項**（`001`, `002`, `003`, `004`, `009`, `010`, `011`）。
- **P2（應於下一次下載或收尾檢核時修復之防禦強度與維運缺陷）**：**4 項**（`005`, `006`, `007`, `008`）。
- **P3（外部資料源結構性限制與文件化追蹤項）**：**1 項**（`012`，含 4 個子項目）。

---

## 一、P1 問題詳述（7 項）

### `AUDIT-EXP002A6B-001` [P1] — HTTP 200 錯誤訊息在 TPEx 與 FinMind 邊界情境下被誤判為權威空回應（`SUCCEEDED_EMPTY`）

- **位置**：`experiments/exp002a_universe/stage_b_acquisition.py:1276-1332`
- **缺陷描述**：
  1. `tpex_exdailyq` 分支僅檢查 `"tables" in payload` 與 `isinstance(tables, list)`，**完全未檢查 `payload.get("stat")`**（正常 TPEx 回應為 `"stat": "ok"`）。當 TPEx 於 HTTP 200 回傳 `{"stat": "error", "msg": "service unavailable", "tables": []}` 時，管線將其判定為 `RequestStatus.SUCCEEDED_EMPTY`、`is_empty_authoritative=True` 與 `coverage_status=COMPLETE`。
  2. `finmind_*` 分支使用 `"success" not in msg.lower()`（第 1320 行）檢查錯誤訊息。任何包含 `"success"` 子字串的否定錯誤（如 `"request unsuccessful"`、`"not successful"`）均會繞過檢查並被判定為 `SUCCEEDED_EMPTY`（`is_empty_authoritative=True`）。
- **重現驗證**：`TestAdversarialAcquisitionCorrectness::test_01_http_200_with_error_message_known_defenses_and_edge_gaps`
- **財務／覆蓋風險**：上游暫時性錯誤被永久快取為「權威無公司行動」，導致整年 TPEx 除權息或單一股票所有歷史股利遺失而不觸發任何警報。
- **修復建議**：
  - TPEx 強制要求 `str(payload.get("stat", "")).strip().lower() == "ok"`（對空 `tables` 更須同時確認無 `error`/`msg` 錯誤欄位）。
  - FinMind 改採精確白名單（`msg.strip().lower() in {"success", "ok"}`），禁用鬆散子字串包含比對。

---

### `AUDIT-EXP002A6B-002` [P1] — Payload 驗證未檢查 `stock_id` 一致性與日期邊界（錯股回應與 2026 Holdout 列會被靜默接受）

- **位置**：`experiments/exp002a_universe/stage_b_acquisition.py:1212-1350, 1773`
- **缺陷描述**：
  - `validate_stage_b_payload(dataset, raw_bytes)` 未接收 `StageBRequestSpec`（無 `req.symbol`、`req.start_date`、`req.end_date`）。
  - 當 FinMind 對 `data_id="2330"` 錯誤回傳 `stock_id="9999"`，或任一資料源回傳 `date="2026-06-15"`（違反 2026 Holdout 隔離邊界）或請求年份之外的資料時，管線完全不報錯，直接壓縮存檔並標記 `SUCCEEDED_NON_EMPTY` + `COMPLETE`。
- **重現驗證**：
  - `TestAdversarialAcquisitionCorrectness::test_03_incorrect_symbol_response_not_detected_by_stage_b_validator`
  - `TestAdversarialAcquisitionCorrectness::test_04_incorrect_date_range_and_2026_holdout_leak_in_response_or_params`
- **修復建議**：
  - 將 `expected_symbol: str | None`, `min_date: date | None`, `max_date: date | None`（並硬性要求 `<= MAX_AUTHORIZED_STAGE_B_DATE`）傳入 `validate_stage_b_payload`；
  - 對每筆 per-symbol FinMind 列驗證 `str(row["stock_id"]).strip() == expected_symbol`，對所有資料集驗證列日期落在授權範圍且絕無 `> 2025-12-31`；
  - 於 Session A 完成下載後，立即對 1,954 個已落盤 `.json.gz` 補跑一次離線掃描驗證。

---

### `AUDIT-EXP002A6B-003` [P1] — `fetch_state.jsonl` 遭遇不完整尾行（Partial Write）後，後續 `resume` 會將新成功紀錄黏接破壞

- **位置**：`experiments/exp002a_universe/stage_b_acquisition.py:1407-1430`
- **缺陷描述**：
  - `_load_state()` 會忽略無法解析的截斷 JSONL 行，但 `_append_state()` 直接以 `"a"` 模式寫入 `safe_line + "\n"`，未確認檔案末尾是否已以 `\n` 結尾。
  - 若系統當機／強制斷電造成 `fetch_state.jsonl` 尾行停在無換行之殘缺字串（如 `{"request_id": "X", "status": "SUCC`），下次 `resume` 成功抓完新請求並 append 時，會形成 `{"request_id": "X", "status": "SUCC{"request_id": "X", ...}\n`，導致這筆**全新且正確寫入 raw cache 的成功狀態永遠從 `_load_state()` 消失**，陷入重複抓取與狀態不一致。
- **重現驗證**：`TestAdversarialAcquisitionCorrectness::test_11_12_13_interrupted_download_partial_write_and_restart_resume`
- **修復建議**：
  - 在 `_append_state()` 寫入前（或 `_load_state()` 啟動時）檢查檔案最後一個位元組是否為 `b"\n"`；若不是，先補寫 `b"\n"`（或隔離截斷尾行並紀錄 warning）再寫入新紀錄。

---

### `AUDIT-EXP002A6B-004` [P1] — `start`（`resume=False`）未清空 `fetch_state.jsonl` 導致 `status()` 與 `provider_coverage.json` 嚴重分歧

- **位置**：`experiments/exp002a_universe/stage_b_acquisition.py:1603, 1716, 1846`
- **缺陷描述**：
  - 呼叫 `pipeline.run(resume=False)`（CLI `start`）時，第 1603 行僅於記憶體初始化 `state = {}`，但**不清空也不輪替磁碟上既有之 `fetch_state.jsonl`**。
  - 若 `start` 搭配 `--max-requests 1` 或中途發生中斷，結束時 `_rebuild_coverage(manifest, state)` 會依記憶體內僅有的 1 筆紀錄覆寫 `provider_coverage.json`（顯示 `COMPLETE=1, NOT_FETCHED=N-1`），但 `pipeline.status()` 重新讀取整個 `fetch_state.jsonl` 卻回報 `completed_requests == N`（全數完成）。
- **重現驗證**：`TestAdversarialAcquisitionCorrectness::test_11_12_13_interrupted_download_partial_write_and_restart_resume`
- **修復建議**：
  - `resume=False` 啟動時應明確要求 `--force-reset` 或原子歸檔舊 `fetch_state.jsonl`（例如移至 `state/fetch_state.<ts>.bak.jsonl`）後重新建立空檔，確保 `fetch_state.jsonl`、`provider_coverage.json` 與 `status()` 單一真相來源一致。

---

### `AUDIT-EXP002A6B-009` [P1] — `pipeline.validate()` 跳過 `NOT_FETCHED` / `FAILED` / `QUARANTINED` 請求，未完成下載仍回傳 `valid=True`

- **位置**：`experiments/exp002a_universe/stage_b_acquisition.py:1914-1939`
- **缺陷描述**：
  - `validate()` 僅對狀態為 `SUCCEEDED_NON_EMPTY` 或 `SUCCEEDED_EMPTY` 的請求執行 `_verify_cached_entry()`，對 `NOT_FETCHED`、`FAILED` 與 `QUARANTINED` 一律 `continue` 跳過，且未計入 `errors`。
  - 結果：即使 `1,954` 筆請求全數失敗、遭隔離或從未下載，`stage_b_cli validate` 仍回傳 `{"valid": true, "errors": []}` 與 exit code `0`。
- **重現驗證**：
  - `TestCoverageCorrectness::test_01_never_fetched_and_02_partial_fetch_and_03_failed_requests`
  - `TestCoverageCorrectness::test_07_quarantined_data_coverage_and_validate_blind_spot`
- **修復建議**：
  - 明確區分 `integrity_valid`（已落盤檔案無損毀）與 `acquisition_complete`（`NOT_FETCHED == FAILED == QUARANTINED == 0`），並於 `validate()` 新增 `require_complete: bool = False`（於正式交接門檻預設 `True`），同時固定回報 `not_fetched_count`、`failed_count`、`quarantined_count`。

---

### `AUDIT-EXP002A6B-010` [P1] — `ALL_TWSE` / `ALL_TPEX` 交易所大表缺少 `market` 作用域，直接橋接至 `twquant.data.coverage` 會造成跨市場假覆蓋

- **位置**：`experiments/exp002a_universe/stage_b_acquisition.py:1519-1538` & `src/twquant/data/coverage.py:65-80, 321-323`
- **缺陷描述**：
  - Stage B 之 `twse_twt49u`、`twse_twtauu`、`twse_twtb8u` 在 `provider_coverage.json` 中記錄為 `symbol=None, security_role="ALL_TWSE"`；`tpex_exdailyq` 記錄為 `symbol=None, security_role="ALL_TPEX"`。
  - 然而 `twquant.data.coverage.CoverageRecord` 無 `market` 欄位，且 `evaluate_symbol_coverage` 第 322 行將 `r.symbol is None` 視為適用於**全市場任意標的**。
  - 實證：將 `twse_twtauu`（僅涵蓋 TWSE 股票）轉成 `CoverageRecord(symbol=None, capabilities=("CAPITAL_REDUCTION",))` 後，對 **TPEx 股票 `6488`** 呼叫 `evaluate_symbol_coverage()` 會錯誤回傳 **`CoverageStatus.COMPLETE`**，縱使 TWSE `TWTAUU` 完全不含任何 TPEx 減資！
- **重現驗證**：`TestCoverageCorrectness::test_05_missing_historical_intervals_and_06_incorrect_provider_capability`
- **修復建議**：
  - 在 `CoverageRecord` 擴充選用欄位 `market: str | None = None`（由 `evaluate_symbol_coverage(..., symbol_market=...)` 比對），或於 Stage B → `DataCoverage` 橋接層嚴格依 PIT 市場歸屬將 `ALL_TWSE` 僅展開至 TWSE 標的、`ALL_TPEX` 僅展開至 TPEx 標的（含跨市場轉板期間分段處理）。

---

### `AUDIT-EXP002A6B-011` [P1] — 缺失 `AnnouncementTime` 之股利（含 `0050` 18/18 筆）、所有分割與減資在現行 PIT 去重器中會被 100% 靜默丟棄

- **位置**：`src/twquant/data/providers.py:785-788, 1064, 1106` & `src/twquant/data/corporate_actions.py:346-355`
- **缺陷描述**：
  - 唯讀檢驗 Session A 已下載之真實原始檔 `finmind_dividend_0050.json.gz` 顯示：**`0050` 全部 `18 / 18` 筆現金股利之 `AnnouncementDate` 與 `AnnouncementTime` 皆為空字串 `""`**（其他首批股票亦有大量歷史列缺 `AnnouncementTime`）。
  - `FinMindProvider._parse_dividends()` 在缺少 `AnnouncementTime` 時將 `available_at` 設為 `pd.NaT`；`FinMindProvider._parse_splits()`、`FinMindProvider._parse_capital_reductions()` 與 `TWSEProvider.fetch_capital_reductions()` 亦全部硬編碼 `available_at = pd.NaT`。
  - 同時 `deduplicate_corporate_actions()`（第 348-355 行）嚴格排除所有 `available_at is NaT` 的列。因此現行管線一旦進入正規化＋去重，**`0050` 全部 18 筆現金股利、全部 25 筆 `finmind_split`（含 `0050` 4-for-1 分割與 11 筆聯集面額變更）與全部減資事件會被 100% 靜默刪除**，導致基準 `0050` TRI 失去所有配息與 2025-06-18 4-for-1 分割！
- **重現驗證**：`TestFinancialDataReadiness::test_cash_dividend_missing_announcement_time_dropped_by_pit_dedup`
- **修復建議**：
  - 在即將建置的 Stage B Normalization 層中，針對交易所官方除權息／分割／減資恢復買賣事件，明確設計 PIT `available_at` 解析契約（例如：若具真實公告時間戳採公告時間；若來自交易所官方除權息參考價表 `TWT49U`/`exDailyQ`/`TWTB8U`/`TWTAUU` 且該事件為除權息當日開盤前已確定生效之市場事實，依交易所公告機制於除權息日前一交易日收盤後或除權息當日 `09:00:00+08:00` 註記 `available_at` 與 provenance 標籤，且明確禁止用於提前預測交易，僅供事後／開盤後價格調整與 TRI 結算），並為此新增獨立 PIT 回歸測試。

---

## 二、P2 問題詳述（4 項）

### `AUDIT-EXP002A6B-005` [P2] — Payload Schema 驗證僅抽檢 `data[0]` 且 `twse_twtb8u` `min_cols=1` 過寬

- **位置**：`experiments/exp002a_universe/stage_b_acquisition.py:1244-1252, 1304-1306, 1333-1341`
- **缺陷描述**：
  - 所有資料集僅檢查 `data[0]`（第 1 列），若 `data[1..N]` 出現缺欄、型別錯誤或非 dict/list 物件完全不會報錯。
  - `twse_twtb8u` 實際回傳 9 欄（`['恢復買賣日期', '股票代號', '名稱', '停止買賣前收盤價格', '恢復買賣參考價', '漲停價格', '跌停價格', '開盤競價基準', '詳細資料']`），但程式設定 `min_cols = 1`（第 1246 行），即使回傳 1 欄殘缺資料仍會通過驗證。
- **重現驗證**：`TestAdversarialAcquisitionCorrectness::test_09_provider_schema_drift_row0_vs_row1_and_twtb8u_min_cols`
- **修復建議**：逐列（全部列）驗證 row 型別、最小欄數（`twse_twtb8u` 改為 `>= 9`）與必要欄位鍵集合。

---

### `AUDIT-EXP002A6B-006` [P2] — `validate_manifest_document` 未核驗 query `params` 內之日期參數

- **位置**：`experiments/exp002a_universe/stage_b_acquisition.py:1029-1035`
- **缺陷描述**：
  - `validate_manifest_document` 僅檢核外層 `r["start_date"]` 與 `r["end_date"]`，未檢核實際送出給上游的 `params["start_date"]`、`params["end_date"]`、`params["startDate"]`、`params["endDate"]`、`params["d"]`、`params["ed"]`。
  - 若 manifest 遭人工或外部腳本竄改為外層 `2025-12-31`、內層 `params.end_date = "2026-12-31"`，`validate_manifest_document` 會回傳 `valid=True`。
- **重現驗證**：`TestAdversarialAcquisitionCorrectness::test_04_incorrect_date_range_and_2026_holdout_leak_in_response_or_params`
- **修復建議**：在 `validate_manifest_document` 與 `StageBRequestSpec.__post_init__` 中解析所有日期 query params（含 YYYYMMDD 與民國 `YYY/MM/DD`），強制驗證 `<= MAX_AUTHORIZED_STAGE_B_DATE` 且與外層 `start_date`/`end_date` 精確一致。

---

### `AUDIT-EXP002A6B-007` [P2] — HTTP 200 搭配 FinMind JSON `status=402` 額度耗盡無重試，且未解析 HTTP-date 格式 `Retry-After`

- **位置**：`experiments/exp002a_universe/stage_b_acquisition.py:1115-1121, 1752-1813`
- **缺陷描述**：
  1. `_RETRYABLE_HTTP_STATUS` 雖納入 `402`，但僅檢查 HTTP 狀態碼 `resp.status_code`。實務上 FinMind 有時以 **HTTP 200** 回傳 JSON `{"status": 402, "msg": "Your requests exceed upper limit", "data": []}`；此時程式進入 `validate_stage_b_payload()` 拋出不可重試之 `InvalidEmptyResponseError`，**零重試即立即標記 `FAILED`**（未套用 60s cooldown）。
  2. `Retry-After` 僅以 `float(ra_raw)` 解析秒數，若伺服器依 RFC 7231 回傳 HTTP-date（如 `Wed, 21 Oct 2026 07:28:00 GMT`）則靜默退回 `None`。
- **重現驗證**：`TestAdversarialAcquisitionCorrectness::test_10_http_429_retry_after_numeric_vs_http_date_and_402_json_body`
- **修復建議**：
  - 在 FinMind JSON 解析層若偵測 `payload.get("status") in {402, 429, 500, 502, 503, 504}`，改拋可重試之 `TransportError(http_status=..., retry_after_seconds=60.0 if 402 else None, retryable=True)`；
  - 使用 `email.utils.parsedate_to_datetime` 支援 HTTP-date 格式 `Retry-After`。

---

### `AUDIT-EXP002A6B-008` [P2] — `_load_or_build_manifest(rebuild=False)` 不偵測過期（Stale）或窄化過濾之 Manifest

- **位置**：`experiments/exp002a_universe/stage_b_acquisition.py:1477-1495`
- **缺陷描述**：
  - 若先前曾執行 `dry-run --providers twse` 寫入僅含 19 筆請求的 manifest，或 `historical_constituent_union.csv` 更新新增成分股，或切換 `--include-optional-settlement`，後續呼叫 `run(resume=True)` 都會因 `rebuild=False` 而無條件沿用舊 manifest，完全無任何警告或雜湊校驗。
- **重現驗證**：`TestAdversarialAcquisitionCorrectness::test_15_stale_manifest_not_detected_after_union_or_filter_change`
- **修復建議**：
  - 在 manifest 中記錄 `union_csv_sha256`、`providers_filter`（若為全量則為 `null`）與 `include_optional_settlement`；
  - `_load_or_build_manifest(rebuild=False)` 載入時驗證三者與當前執行參數一致，若不一致則顯性拋出 `StageBGuardError`（要求明確重建或對齊參數）。

---

## 三、P3 問題與外部資料源結構性限制（1 項，4 個子項目）

### `AUDIT-EXP002A6B-012` [P3] — Stage B 原始資料源結構性限制與正規化層設計前提

下列四項屬台灣公開免費資料源之客觀限制，Stage B 原始下載本身無法單靠既有端點消除，但必須在 Stage B Normalization 與 EXP002A.7 正式 TRI 建置前顯性納入規格處理，**絕不可靜默假設或猜測數值**：

1. **TPEx 缺少官方減資與面額變更端點**：
   - Stage B 聯集含 `331` 檔 TPEx 股票，但官方端點僅有 TWSE 的 `TWTAUU`（減資）與 `TWTB8U`（面額變更）。
   - 實證 `finmind_split` 中 12 筆聯集面額變更恰有 **6 筆為 TPEx 股票**（`6548`×2, `5536`, `6763`, `8932`, `5314`），全數單一依賴 FinMind；TPEx 減資亦全數單一依賴 `finmind_capred`。建議評估補齊 TPEx 官方減資／面額變更端點作為雙源交叉驗證。
2. **減資（131 筆 TWSE 聯集）與現金增資認股（Rights Issue）之條款限制**：
   - `twse_twtauu` 與 `finmind_capred` 皆只含停牌前收盤價、恢復買賣參考價與減資原因，缺乏「減資換股率」與「每股退還現金」（88 筆退還股款無法由參考價唯一反解）；
   - `twse_twt49u` 摘要表僅含合併「權值+息值」與「權/息」標記，不含拆分之現金股利／配股率／認購價（相較之下 `tpex_exdailyq` 21 欄原生提供完整「現金股利」、「每仟股無償配股」與「現金增資認購價／仟股認購率」）。
   - 在未補 MOPS 正式減資條款前，所有減資與現金增資必須嚴格維持 `UNSUPPORTED_MISSING_TERMS` / `UNSUPPORTED_EVENT_TYPE` 並由分段 TRI 安全切段。
3. **非整數面額變更與非 PIT `par_value_twd` 快照**：
   - 實證 `6548`（`2022-09-05` `90.6 → 36.24`）為 **2.5 倍**非整數面額變更，現行整數推論器安全標記為 `UNSUPPORTED_MISSING_TERMS`；
   - Stage A `security_master` 中，963 檔有 **`30` 檔缺 `par_value_twd`**（15 檔 TWSE 下市股、13 檔 TPEx 股、`0050`、`2887I`）及 **`14` 檔非 10 元面額股**（均為 `CURRENT_SNAPSHOT`）。Stage B Normalization 必須先以 `twse_twtb8u` + `finmind_split`（並優先使用 `tpex_exdailyq` 每仟股配股）建置歷史 PIT 面額時間軸，絕不可用現時面額回溯換算歷史股票股利。
4. **一般公司行動缺少歷史修訂紀錄（Historical Event Revisions）**：
   - 終端下市／合併事件已由 `docs/audit/terminal_event_revisions.csv`（49 列、24 檔）完成完整版本化 PIT 重建；
   - 一般現金／股票股利與除權息在 TWSE / TPEx / FinMind 皆僅保留最終生效快照，無歷次公告修訂軌跡，須於研究文件明確揭露此資料源邊界。
