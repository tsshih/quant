# EXP002A.4 — 回歸驗證與品質閘門報告

- **執行日期**：2026-12-24
- **受測程式版本**：最終修復版本（含 `universe.py`、`planner.py`、`historical.py` 及 `tests/experiments/test_exp002a_4_pit_remediation.py`）
- **測試紀律**：全程未修改、刪除、弱化、skip 或 xfail 任何 `tests/audit/*` 檔案；最終程式版本完整重新執行全套 `pytest -q`。

---

## 1. 最終驗證指令與實測結果

| 驗證閘門 | 指令 | 結果 | 耗時 |
|---|---|---|---:|
| 新增 EXP002A.4 回歸測試 | `./venv/bin/uv run pytest tests/experiments/test_exp002a_4_pit_remediation.py -v` | **`6 passed, 0 failed`** | `0.57s` |
| 全套測試（最終程式版本） | `./venv/bin/uv run pytest -q` | **`300 passed, 1 skipped, 6 failed`**（`307` 項執行） | `253.75s` |
| 修改範圍 Lint | `./venv/bin/uv run ruff check experiments/exp002a_universe/ tests/experiments/test_exp002a_4_pit_remediation.py` | **`All checks passed!`**（`0` errors） | `<1s` |
| 修改範圍 Format | `./venv/bin/uv run ruff format --check experiments/exp002a_universe/ tests/experiments/test_exp002a_4_pit_remediation.py` | **`9 files already formatted`** | `<1s` |
| 全倉 Lint | `./venv/bin/uv run ruff check . --output-format=concise` | `42` errors（**100% 位於未修改之 Session B `tests/audit/`**，詳見 §3） | `<1s` |
| 全倉 Format | `./venv/bin/uv run ruff format --check .` | `6 files would be reformatted, 153 already formatted`（**100% 位於未修改之 Session B 稽核檔**，詳見 §3） | `<1s` |

> 註：在全套 `pytest -q` 執行完成後，`pytest --collect-only` 顯示 `tests/audit` 為 `131` 項、`tests/unit`＋`tests/experiments` 為 `179` 項（合計 `310` 項；差異係並行 Session B 於執行期間新增 `tests/audit/exp002a/test_exp002a_4b_terminal_audit.py`）。

---

## 2. `tests/audit/exp002a/test_exp002a_2_historical_audit.py`（8 項）狀態變化

| 測試名稱 | EXP002A.2 基線 | **EXP002A.4 實測** | 說明 |
|---|---|---|---|
| `test_reverify_original_seven_audit_fixes` | PASS | **PASS** | 原 7 項修復維持有效 |
| `test_stage_a_raw_cache_manifest_and_processed_integrity` | PASS | **PASS** | 4,501 raw / 4,426,308 列完整性不變 |
| `test_future_price_delisting_ipo_and_industry_mutations_do_not_alter_selection` | PASS | **PASS** | 未來價格／IPO／下市／產業突變零洩漏 |
| `test_audit_2a2_001_pit_available_at_microsecond_vs_nanosecond_bypass` | FAIL | **PASS** | `AUDIT-EXP002A2-001` 修復確認 |
| `test_audit_2a2_002_pre_pit_dedup_in_sym_ev_index_corrupts_listing_age` | FAIL | **PASS** | `AUDIT-EXP002A2-002` 修復確認 |
| `test_audit_2a2_003_coverage_summary_double_counts_suspended_in_window` | FAIL | **PASS** | `AUDIT-EXP002A2-003` 修復確認 |
| `test_audit_2a2_004_stage_b_plan_union_row_count_matches_actual_stage_a_data` | FAIL (`-258,369`) | **FAIL (`-2,189`)** | **預期差異**：測試未設 `dtype={"symbol": str}` 將 `"0050"` 轉為 `50`，少算 `0050` 之 `2,189` 列；生產計算 `1,989,473` 為全部 962 檔真實列數 |
| `test_independent_84_month_decimal_universe_reconstruction` | PASS | **FAIL (line 572)** | **預期差異**：測試寫死 `max_gap=60` 無同名橋接，僅排除碼比對到 `6131` 出現 `'INSUFFICIENT_PRICE_HISTORY' != 'UNKNOWN_LISTING_AGE'`（`AUDIT-EXP002A2-005` 改善結果） |

---

## 3. 全套 `pytest -q` 其餘 4 項既有失敗（全數未修改）

皆為 `tests/audit/exp002a/test_exp002a_pit_leakage_and_defects.py` 中專門重現 **EXP002A.2 已修復缺陷**的舊版 bug-repro 測試：

1. `test_audit_001_tpex_to_twse_transfer_evicted_even_with_multiyear_evidence`
2. `test_audit_003_duplicate_symbol_date_breaks_permutation_invariance`
3. `test_audit_005_ticker_reuse_evidence_bleed_when_new_issuer_lacks_ipo`
4. `test_audit_006_provider_revision_timestamp_guard_and_sm_same_effective_date_order`

---

## 4. 新增回歸測試覆蓋明細（[test_exp002a_4_pit_remediation.py](file:///home/tsshih/mygits/quant/tests/experiments/test_exp002a_4_pit_remediation.py)）

| 測試函式 | 對應問題 | 驗證要點 |
|---|---|---|
| `test_series_to_utc_ns_units_timezones_nat_and_pre1970` | `AUDIT-EXP002A2-001` | `s`/`ms`/`us`/`ns`、UTC/`Asia/Taipei`/naive 台北時區、混合 `object`、ISO 字串、`None`/`NaT`/非法字串、1970 前負 epoch |
| `test_audit_2a2_001_pit_blocks_us_precision_future_and_nat` | `AUDIT-EXP002A2-001` | 微秒精度遲到 1 µs 與 `NaT` 阻斷、`available_at == as_of` 可見 |
| `test_audit_2a2_002_future_revisions_do_not_corrupt_listing_age_or_selection` | `AUDIT-EXP002A2-002` | 200 筆未來修訂＋50 筆未來 `EMERGING` 修訂不影響 `6446` 上市年資/資格/排名，置頂置尾皆一致 |
| `test_audit_2a2_003_mutually_exclusive_accounting_strict_and_alternative` | `AUDIT-EXP002A2-003` | Strict 與 Alternative 雙政策嚴格滿足互斥合計不變量 |
| `test_audit_2a2_004_dynamic_stage_b_estimate_and_unit_separation` | `AUDIT-EXP002A2-004` | 動態列數傳遞、`MB/MiB/GB/GiB`、`measured/estimated`、`raw/processed/derived`、`network/disk` 分離 |
| `test_audit_2a2_005_long_halt_vs_ticker_reuse_continuity` | `AUDIT-EXP002A2-005` | 同發行人長停牌（120 日同名）、異發行人（`3073` 改名）、缺漏名稱、`>250` 日、前手 official `delisting_date` 硬切斷（`2432`）、TPEx→TWSE 轉板（`6472`） |

---

## 5. 全倉 Ruff 既有問題清單（未修改之 Session B 稽核檔）

**本次修改之所有檔案（`experiments/exp002a_universe/`、`tests/experiments/test_exp002a_4_pit_remediation.py`）與 `src/`、`tests/unit/` 皆為 `0` errors / `0` unformatted。**

全倉剩餘問題 100% 位於未觸碰的獨立稽核檔：
- `tests/audit/exp002a/test_exp002a_2_historical_audit.py`（26 ruff errors、需 format）
- `tests/audit/exp002a/test_exp002a_4b_terminal_audit.py`（8 ruff errors、需 format）
- `tests/audit/exp002a/test_exp002a_1_segment_audit.py`（6 ruff errors、需 format）
- `tests/audit/p1_2b/test_golden_reference.py`（1 ruff error、需 format）
- `tests/audit/p1_2b_final/independent_ledger.py`（1 ruff error、需 format）
- `docs/audit/EXP002A_1_SEGMENT_ISSUES.md`（需 format）
