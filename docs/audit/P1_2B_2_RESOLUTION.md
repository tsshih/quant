# Phase 1.2B.2 Resolution Report: Financial Calculation Correctness & Provider Semantics

- **Date**: 2026-12-22
- **Scope**: Mandatory resolution of all 4 targeted Phase 1.2B independent audit issues (`AUDIT-1.2B-004`, `AUDIT-1.2B-007`, `AUDIT-1.2B-009`, `AUDIT-1.2B-010`)
- **Preserved Original Evidence (100% Untouched)**:
  - `docs/audit/P1_2B_INDEPENDENT_AUDIT.md`, `P1_2B_NUMERICAL_COMPARISON.md`, `P1_2B_REAL_EVENT_VERIFICATION.md`, `P1_2B_ISSUES.md`, `P1_2B_1_RESOLUTION.md`
  - `tests/audit/p1_2b/*` (all 33 original Phase 1.2B independent audit tests preserved verbatim — now **33/33 PASSING**)

---

## 1. Issue Resolution Matrix

| Audit ID | Severity | Status | Root Cause | Implementation Changes | Verification |
|---|---|---|---|---|---|
| **AUDIT-1.2B-004** | **CRITICAL (P0)** | **FIXED** | `tr_open` previously credited ex-date dividend $C_t$ (`prev_tri * (O_t * S_t + C_t) / P_{t-1}`), conflating cum-ex exit valuation with post-ex entry valuation, corrupting ex-date entry open-to-open returns by `-26.32 bps` on the audit probe and breaking window independence when starting on an ex-dividend day. | Added explicit separated `tr_open_entry = TRI_t * (O_t / P_t)` (post-ex open entry index, window-independent) and `tr_open_exit = prev_tri * (O_t * S_t + C_t) / P_{t-1}` (cum-ex open exit index) to `total_return_prices`, aligned `tr_open = tr_open_entry`, and implemented authoritative pure function `compute_open_to_open_holding_return()` strictly over `(entry_date, exit_date]` isolated from `MarketDataView`. | `test_tr_open_ex_date_open_to_open_return_accuracy` **PASS** (`diff < 1e-15`); all 11 open-to-open golden cases A–K **PASS**; 1,200 randomized scenarios (`max_rel = 4.64e-16`) **PASS**; 10 real-market checks (`2317`, `2330`, `2884`, `0050`, `2888`, `3481`) **PASS**. |
| **AUDIT-1.2B-007** | **HIGH (P1)** | **FIXED** | `_combine_interval_events()` flattened all events in `(prev_valid_date, row_date]` without grouping by `ex_date`, failing to scale a post-split cash dividend by a split occurring on an earlier date during a multi-day suspension (`-150 bps` error on Case M2). | Replaced flattening with `compose_chronological_events()` in `adjustments.py`, grouping events by strictly ascending `ex_date`: same-day events share entering share count (preventing double conversion), while across distinct dates $d_a < d_b$ earlier share conversions scale later cash distributions; intermediate cash during halts accumulates uninvested without fabricating reinvestment prices. Preserves Phase 1.2B.1 incremental invalidation parity. | `test_case_m2_suspended_trading_across_sequential_split_then_dividend` **PASS** (`diff = 0.00e+00`); all 9 sequential event golden cases A–I **PASS**; 1,200 randomized scenarios (`max_rel = 8.21e-16`) **PASS**. |
| **AUDIT-1.2B-009** | **HIGH (P1)** | **FIXED** | `FinMindProvider` had three silent corruption paths: (1) `stock_ex_raw or cash_ex_raw` silently substituted cash ex-date for missing stock ex-date; (2) hardcoded `1 + stock_twd / 10.0` marked flexible-par stocks (`6531` 5 TWD, `4763` 1 TWD) `VERIFIED` with wrong ratios; (3) `symbols=None` silently skipped `TaiwanStockCapitalReductionReferencePrice` while recording full coverage. | (1) Removed `or cash_ex_raw` fallback for stock dividends and rights issues; pending/missing ex-dates are preserved explicitly as `UNSUPPORTED_MISSING_TERMS` (`NaN`), never `VERIFIED`. (2) Added `par_value_twd` to `SECURITY_MASTER` parsed from official TWSE `t187ap03_L` (`普通股每股面額`) & TPEx `mopsfin_t187ap03_O` (`ParValueOfCommonStock`) via `parse_tw_par_value()`; removed hardcoded `/10.0` via `convert_stock_dividend_twd_to_share_ratio()` and historical par-change guard in `DataSyncPipeline._resolve_stock_dividend_par_values()`. (3) `FinMindProvider._fetch_all_corporate_actions()` attempts all-market capital reduction when `symbols=None` and propagates missing `CAPITAL_REDUCTION` capability into `last_fetch_capabilities` → `DataCoverage` (`PARTIAL`) when rejected (HTTP 400 live), distinct from a successful 0-row empty response (`COMPLETE`). | `test_provider_distinct_cash_stock_dates_par_value_and_capital_reduction_coverage` **PASS**; live verification of TWSE/TPEx `par_value_twd` (`2330/2884/6488=10.0`, `6531=5.0`, `4763=1.0`) and FinMind `HTTP 400` on `data_id=None`. |
| **AUDIT-1.2B-010** | **HIGH (P1)** | **FIXED** | (1) `CorporateAction.__post_init__` crashed `PointInTimeDataLoader.view()`/`snapshot()` whenever `PROCESSED` `corporate_actions` preserved an `INVALID` record (negative cash / non-positive ratio). (2) `classify_valuation_metric()` only mapped `pe == 0.0` / `pb == 0.0` to `INVALID_DENOMINATOR` for `source == "finmind"`, misclassifying `0.0` from other providers as `ZERO`, and lacked an explicit `UNKNOWN` status and raw value preservation. | (1) Updated `CorporateAction.__post_init__` in `domain.py` to allow preserved `INVALID` records without crashing PIT loads (while still rejecting invalid values on supported/verified actions). (2) Extended `ValuationMetricStatus` with `UNKNOWN` (7 states total: `VALID`, `ZERO`, `NEGATIVE`, `MISSING`, `INVALID_DENOMINATOR`, `NOT_APPLICABLE`, `UNKNOWN`), normalized numeric `0.0` for `pe`/`pb` to `(NaN, INVALID_DENOMINATOR)` across **all** providers while preserving `0.0` `dividend_yield` as `(0.0, ZERO)` and negative PE/PB as `NEGATIVE`, and preserved `raw_pe`, `raw_pb`, `raw_dividend_yield` across FinMind, TWSE, and TPEx. | `test_valuation_7_states_all_providers_raw_preservation_and_invalid_ca_pit_load` **PASS**; all 191 offline tests **PASS**. |

---

## 2. Existing Non-Audit Unit Test Contract Alignment

During `AUDIT-1.2B-009` remediation, one pre-existing internal unit test in `tests/unit/test_p1_2b_corporate_actions_and_valuations.py` (line 650, written in Phase 1.2B before `AUDIT-1.2B-009`) called `FinMindProvider._parse_dividends(rows)` directly without par-value metadata and asserted `1.020033197` (relying on the removed hardcoded `/ 10.0` assumption). Under the corrected Phase 1.2B.2 contract, unverified par values must NEVER default to `10.0`. That unit test was updated to verify BOTH:
1. Passing explicit verified `par_values={"2884": 10.0}` produces `1.020033197` (`VERIFIED`).
2. Omitting `par_values` produces `NaN` (`UNSUPPORTED_MISSING_TERMS`).

No independent audit test in `tests/audit/*` was modified, skipped, weakened, or xfailed.

---

## 3. Real Local Dataset Revalidation (`./data`)

1. **Authoritative Par Value Refresh**: Re-synced `security_master` (`v0003`) from official TWSE OpenAPI (`t187ap03_L`, `t187ap47_L`, `suspendListingCsvAndHtml`) and TPEx OpenAPI (`mopsfin_t187ap03_O`), populating verified `par_value_twd = 10.0` for all 6 active common stocks (`1563`, `2317`, `2330`, `2884`, `3481`, `6488`), while preserving `NaN` (never fabricated) for ETF `0050` and delisted `1701`/`2888`.
2. **Derived Series Rebuild**: Rebuilt `total_return_prices` (`v0003`, 2,793 rows, `require_coverage=True`) with `tr_open`, `tr_open_entry`, and `tr_open_exit`, preserving all existing raw market data untouched.
3. **CLI Validation Output (`twquant inventory` & `twquant validate-data`)**:
   - `Overall status=WARN research_ready=True errors=0 warnings=6`
   - `Readiness: raw_price=True adjusted_price=True total_return=True valuation=True`
   - `2888` (`2024-07-11` `RIGHTS_ISSUE`) and `3481` (`2024-08-26` `CAPITAL_REDUCTION`) remain explicitly blocked as `UNSUPPORTED_CORPORATE_ACTION` (`NaN`), never falsely marked `VALID`.

---

## 4. Full Test & Lint Execution Summary

| Command | Result | Details |
|---|---|---|
| `uv sync --offline` | **PASS** | Clean |
| `uv run ruff format --check .` | **PASS** | 74 files formatted |
| `uv run ruff check .` | **PASS** | 0 errors |
| `uv run pytest -v` | **191 passed, 1 skipped, 0 failed** | 126 unit tests + 65 audit tests (1 opt-in live test skipped offline) |
| `uv run pytest tests/audit -v` | **65 passed, 0 failed** | 32/32 P0–P1.2A + **33/33** P1.2B audit tests |
| `uv run pytest tests/audit/p1_2b -v` | **33 passed, 0 failed** | Up from 24/33 pre-1.2B.1 and 31/33 post-1.2B.1 → **100% PASS** |

---

## 5. Remaining Limitations & Readiness for Independent Re-Audit

- **Deferred P2/P3 Non-Critical Items (Not in Phase 1.2B.2 Scope)**:
  - `AUDIT-1.2B-011` (`twquant update` multi-dataset orchestration), `AUDIT-1.2B-012` (post-discontinuity `tri_segment_id` & vectorization for 5M-row backfill), `AUDIT-1.2B-013` (real Taiwan reverse-split live event sample such as `00632R`).
- **Historical Par-Value Schedule**: Official TWSE/TPEx OpenAPI active lists expose current `par_value_twd` only; when a stock undergoes a `面額變更` split (e.g. `4763`), TWQuant conservatively flags pre-change FinMind TWD stock dividends as `UNSUPPORTED_MISSING_TERMS` unless multi-row historical `security_master` par values or direct share-ratio feeds (TPEx `每仟股無償配股`) are provided.
- **Re-Audit Readiness**: **GO for Independent Phase 1.2B Re-Audit** (all 4 P0 and all 6 P1 independent audit defects `AUDIT-1.2B-001` through `AUDIT-1.2B-010` are now resolved and verified by 33/33 original audit tests + 1,200 randomized Decimal scenarios + real local market data).
