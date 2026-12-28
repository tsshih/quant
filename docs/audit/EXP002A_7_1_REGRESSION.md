# EXP002A.7.1 — 回歸測試與品質門檻報告（Regression）

- **執行日期**：2026-12-28
- **原則**：零修改 `tests/audit/*`、零放寬 tolerance、零 skip/xfail、所有結果均於最終程式碼版本實跑取得（無局部外推）。

---

## 1. 最終品質門檻結果

| 檢查命令 | 結果 | 備註 |
| --- | --- | --- |
| `./venv/bin/uv run pytest tests/unit tests/experiments -q` | **`209 passed, 0 failed` (`77.99s`)** | 含既有全部 P0–P1.2B.3/EXP001/EXP002A 單元與實驗測試 + EXP002A.5 (`8`) + EXP002A.7.1 (`15`) |
| `./venv/bin/uv run pytest tests/audit -q` | **`153 passed, 12 failed` (`371.36s`)** | 既有 P0/P1/P1.2A/P1.2B/P1.2B.3/EXP001/EXP002A.1–4/EXP002A.6C **100% 通過**；全部 12 筆失敗皆位於 Session B `test_exp002a_6b_acquisition_audit.py`（詳見第 2 節） |
| `./venv/bin/uv run ruff check src experiments/exp002a_universe tests/experiments/test_exp002a_5_stage_b_acquisition.py tests/experiments/test_exp002a_7_1_remediation.py` | **`All checks passed!` (`0` errors)** | 本輪修改範圍 100% 乾淨 |
| `./venv/bin/uv run ruff format --check <modified files>` | **`10/10 files already formatted` (`0` diffs)** | 本輪修改範圍 100% 符合格式（`sync.py` 另行驗證通過） |
| `./venv/bin/uv run ruff check .` | `12` pre-existing `E501` in Session B's newly added `tests/audit/exp002a/test_exp002a_6c_real_acquisition_audit.py` | 未觸碰 `tests/audit/*` |
| `stage_b_revalidate.py`（最終版本重跑） | **`1,954/1,954` valid, `refetch_required_count=0`, `unchanged=true`** | 零網路請求、Stage A/B 原始資料位元級不變 |

---

## 2. Session B `test_exp002a_6b_acquisition_audit.py` 翻轉斷言對帳表（供 Session B 更新）

未修改 [`tests/audit/exp002a/test_exp002a_6b_acquisition_audit.py`](file:///home/tsshih/mygits/quant/tests/audit/exp002a/test_exp002a_6b_acquisition_audit.py)。以下 **12/12** 筆失敗均源自舊有 defect-repro 斷言或舊 mock helper 未符合修復後之嚴格契約：

| # | 測試名稱（行號） | 原本斷言（舊缺陷行為） | 修復後實際行為（證據） | 對應 Issue |
| --- | --- | --- | --- | --- |
| 1 | `test_no_stage_a_redownload_no_2026_holdout_and_valid_ranges_and_capabilities` (`:355`) | `rebuilt["scope_summary"] == manifest["scope_summary"]`（舊 manifest 無 `union_csv_sha256`、`providers_filter`） | 新版 `build_stage_b_manifest()` 顯式寫入 `union_csv_sha256` 與 `providers_filter: None`，其餘 8 欄完全相同 | `008` |
| 2 | `test_01_http_200_with_error_message_known_defenses_and_edge_gaps` (`:396`) | 預期 TPEx `{"stat":"error","tables":[]}` 被誤判為 `SUCCEEDED_EMPTY` | 拋出 `InvalidEmptyResponseError: tpex_exdailyq: non-ok or missing TPEx stat='error'` | `001` |
| 3 | `test_03_incorrect_symbol_response_not_detected_by_stage_b_validator` (`:465`) | `assert res["succeeded_non_empty"] == 1`（跨標的回應被靜默接受） | 跨標的 `stock_id` 遭攔截，實際 `succeeded_non_empty == 0` | `002` |
| 4 | `test_04_incorrect_date_range_and_2026_holdout_leak_in_response_or_params` (`:506`) | `assert res["succeeded_non_empty"] == 1`（2026 回應被靜默封存） | 2026 經濟事件日期遭攔截，實際 `succeeded_non_empty == 0` | `002` |
| 5 | `test_06_07_08_invalid_gzip_corrupted_cache_and_sha256_mismatch` (`:562`) | `assert r0["failed"] == 0`（測試內 `_valid_payload()` 行 187 對所有標的皆回 `"2024-03-18"`） | `2887I` 窗口為 `2025-07-24..2025-12-31`，2 筆 `2887I` 請求（dividend/capred）的 `"2024-03-18"` 遭新版區間檢查正確攔截（`failed == 2`） | `002` |
| 6 | `test_09_provider_schema_drift_row0_vs_row1_and_twtb8u_min_cols` (`:607`) | 預期 `data[1]` 缺 `date`/`stock_id` 仍通過 | 拋出 `SchemaDriftError: finmind_dividend: FinMind row[1] missing keys ['date', 'stock_id']` | `005` |
| 7 | `test_10_http_429_retry_after_numeric_vs_http_date_and_402_json_body` (`:688`) | `assert st2["attempts"] == 1`（HTTP 200 JSON `status=402` 零重試） | 正確觸發 `max_retries=3` 共 `attempts == 4` 次重試並含冷卻 | `007` |
| 8 | `test_11_12_13_interrupted_download_partial_write_and_restart_resume` (`:722`) | `assert r2["failed"] == 0`（同 #5，測試 `_valid_payload()` 回傳 `"2024-03-18"` 給 `2887I`） | 新版經濟日期檢查攔截 2 筆 `2887I` 越界日期（`failed == 2`） | `002` |
| 9 | `test_15_stale_manifest_not_detected_after_union_or_filter_change` (`:834`) | 預期 `run(resume=True)` 靜默沿用過期窄範圍 manifest | 拋出 `StageBGuardError: Stale manifest: union_csv SHA-256 changed ...; Narrowed/stale manifest: built with providers_filter=['twse'], but requested providers_filter=None` | `008` |
| 10 | `test_01_never_fetched_and_02_partial_fetch_and_03_failed_requests` (`:929`) | `assert p.validate()["valid"] is True`（有 `FAILED`/`NOT_FETCHED` 仍回 `True`） | `validate()` 改回傳分離旗標，`valid is False` | `009` |
| 11 | `test_05_missing_historical_intervals_and_06_incorrect_provider_capability` (`:1077`) | `assert false_tpex.status == CoverageStatus.COMPLETE`（`symbol=None` 無 market 誤覆蓋 TPEx `6488`） | `false_tpex.status == CoverageStatus.UNKNOWN`（拒絕跨市場／缺市場假覆蓋） | `010` |
| 12 | `test_07_quarantined_data_coverage_and_validate_blind_spot` (`:1111`) | `assert p.validate()["valid"] is True`（有 `QUARANTINED` 仍回 `True`） | `validate()` 改回傳分離旗標，`valid is False` | `009` |

---

## 3. 新增獨立生產單元測試（[`test_exp002a_7_1_remediation.py`](file:///home/tsshih/mygits/quant/tests/experiments/test_exp002a_7_1_remediation.py)）

- `test_001_finmind_rejects_non_exact_success_messages`（5 種壞訊息參數化）
- `test_001_finmind_accepts_exact_success_and_ok`
- `test_001_tpex_rejects_error_or_missing_stat_empty_tables`（4 種錯誤/缺欄位參數化）
- `test_002_symbol_mismatch_and_out_of_range_economic_dates_rejected`（含 2026-01 合法發放日放行驗證）
- `test_005_malformed_later_rows_and_twtb8u_min_cols_rejected`
- `test_003_partial_jsonl_tail_is_isolated_before_append`
- `test_004_fresh_start_rotates_state_and_keeps_status_coverage_synced`
- `test_006_manifest_rejects_2026_and_out_of_window_query_params`
- `test_007_finmind_json_402_retries_with_cooldown_and_parses_http_date`
- `test_007_finmind_http_200_json_402_triggers_retry_and_recovers`
- `test_008_stale_or_narrowed_manifest_raises_guard_error`
- `test_009_separated_validation_flags_on_partial_and_complete_runs`
- `test_010_market_aware_coverage_prevents_cross_market_false_complete`（含轉板分段與 `stage_b_coverage_to_records`）
- `test_011_fixture_0050_dividend_and_split_quarantined_without_fabrication`
- `test_011_fixtures_3481_capred_6548_par_change_and_2888_merger_revisions`

另已更新 [`test_exp002a_5_stage_b_acquisition.py`](file:///home/tsshih/mygits/quant/tests/experiments/test_exp002a_5_stage_b_acquisition.py) 以對齊真實交易所欄位門檻、`--allow-incomplete` CLI 參數與分離式 `validate()` 契約。
