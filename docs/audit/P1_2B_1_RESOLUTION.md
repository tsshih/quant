# Phase 1.2B.1 Resolution Report: Data Integrity, PIT Correctness, Historical Market Resolution & Incremental Consistency

- **Date**: 2026-12-22
- **Scope**: Resolution of the 6 targeted Phase 1.2B independent audit issues (`AUDIT-1.2B-001`, `AUDIT-1.2B-002`, `AUDIT-1.2B-003`, `AUDIT-1.2B-005`, `AUDIT-1.2B-006`, `AUDIT-1.2B-008`)
- **Out of Scope (Deferred to Phase 1.2B.2)**: `AUDIT-1.2B-004` (`tr_open` ex-date open-to-open formula), `AUDIT-1.2B-007` (sequential split-then-dividend across multi-day suspension), and non-P1.2B.1 minor items (`009`–`013`).
- **Original Audit Evidence Preserved Untouched**:
  - `docs/audit/P1_2B_INDEPENDENT_AUDIT.md`
  - `docs/audit/P1_2B_NUMERICAL_COMPARISON.md`
  - `docs/audit/P1_2B_REAL_EVENT_VERIFICATION.md`
  - `docs/audit/P1_2B_ISSUES.md`
  - `tests/audit/p1_2b/*` (all 33 audit tests preserved verbatim without skipping, xfailing, or weakening)

---

## 1. Issue Resolution Matrix

| Audit ID | Severity | Status | Root Cause | Implementation Changes | Verification |
|---|---|---|---|---|---|
| **AUDIT-1.2B-001** | **CRITICAL (P0)** | **FIXED** | `build_total_return_prices()` treated missing `corporate_actions` rows for unsynced symbols (`2317`, `1563`, `1701`, `2888`) as zero events and marked them `VALID`, causing silent `-2.22%` to `-2.87%` ex-date return corruption. Also, `FinMindProvider._parse_dividends()` did not ingest cash capital increase (`TotalNumberOfCashCapitalIncrease`) as `RIGHTS_ISSUE`. | Added reusable coverage engine (`src/twquant/data/coverage.py`, `_coverage.json` in `storage.py`), coverage gating (`PriceAdjustmentStatus.UNVERIFIED_CORPORATE_ACTIONS`) in `adjustments.py` & `sync.py`, validator cross-dataset gate (`unverified_corporate_actions_coverage`) + separated readiness flags in `validator.py`, and FinMind `RIGHTS_ISSUE` ingestion in `providers.py`. Re-synced & rebuilt `./data` for all 9 symbols. | `test_real_stored_data_corporate_actions_coverage_for_total_return_prices` **PASS**; 5 coverage/readiness regression tests in `test_p1_2b_1_integrity.py` **PASS**; `2317`, `1563`, `1701` match TWSE `TWT49U` (`0.00e+00` diff); `2888` blocked as `UNSUPPORTED_CORPORATE_ACTION`. |
| **AUDIT-1.2B-002** | **CRITICAL (P0)** | **FIXED** | `PointInTimeDataLoader.view(as_of)` directly queried precomputed latest-version `total_return_prices`, leaking future revisions (`revision=1`), late-arriving events (`ex_date < as_of < available_at`), and `available_at=NaT` events into historical queries. `deduplicate_corporate_actions(df, as_of=None)` also permitted `NaT` `available_at`. | Implemented authoritative PIT derived calculation path (`_compute_pit_total_return_prices`) and strict compatibility gate (`_is_materialized_tr_pit_compatible`) in `loader.py` with dependency-versioned cache keys (`cutoff`, `daily_prices_version`, `corporate_actions_version`, `security_master_version`, `corporate_actions_coverage_sha256`, `research_markets`, `strict_research_scope`). Updated `deduplicate_corporate_actions()` to always drop `available_at IS NULL/NaT`. | `test_precomputed_total_return_prices_must_not_leak_future_revision_or_late_event` **PASS**; `test_unknown_available_at_excluded_from_pit_queries_and_tri` **PASS**; `test_pit_future_mutation_revision_late_event_nat_and_cache_invalidation` **PASS**. |
| **AUDIT-1.2B-003** | **CRITICAL (P0)** | **FIXED** | `DataSyncPipeline._prepare_processed(VALUATIONS)` classified historical valuation rows using only the latest `security_master` row per symbol and ignored `listing_date`, `delisting_date`, and multi-row market transitions (`EMERGING -> TWSE`, `TPEX -> TWSE`). | Extracted shared historical market membership resolver (`src/twquant/data/market_membership.py`: `resolve_symbol_market_on_date`, `resolve_historical_market_membership`, `classify_valuations_eligibility`) used identically by both `daily_prices` and `valuations`. Added `exclusion_reason` to `VALUATIONS` schema and `valuation_pre_ipo_eligible_leak` / `valuation_post_delisting_eligible_leak` ERROR checks to `validator.py`. | `test_valuations_sync_must_not_leak_pre_ipo_or_future_market_transition` **PASS**; `test_shared_historical_market_transitions_and_pre_post_listing_valuation_isolation` **PASS**. |
| **AUDIT-1.2B-005** | **HIGH (P1)** | **FIXED** | `compute_incremental_adjusted_and_total_return()` only detected late/revised actions via `revision > 0` or `ex_date` string comparison and assumed the prefix OHLC/date sequence never changed, missing historical price corrections, earlier out-of-order arrivals, missing interval backfills, same-revision higher-authority provider overrides, and broken-state persistence across halts. | Rewrote incremental invalidation (`_find_earliest_dirty_index`) in `adjustments.py` to detect the earliest dirty index across exact date sequence alignment, OHLC changes, coverage readiness changes, and resolved event outputs (`event_id`, `share_adj_factor`, `cash_distribution`, `adjustment_status`), plus scanning the entire clean prefix for broken statuses before extending. | `test_incremental_must_recompute_on_higher_authority_same_revision_and_price_gap_backfill` **PASS**; `test_full_vs_incremental_batches_overlapping_duplicates_late_div_and_interrupted` **PASS**; `test_incremental_invalidation_all_mutation_classes` **PASS**. |
| **AUDIT-1.2B-006** | **HIGH (P1)** | **FIXED** | `schemas.py` / `validator.py` used primary keys `(event_id, revision)` while `storage.upsert_incremental()` used `(event_id, revision, source)` and `storage.write()` used `(event_id, revision)`, causing multi-provider versions at the same revision to either overwrite on `write()` or fail `DataValidator` duplicate checks. | Added unified `resolve_primary_keys(dataset, columns)` in `schemas.py` (`("event_id", "revision", "source")` physically for `corporate_actions`), adopted identically by `storage.write()`, `storage.upsert_incremental()`, and `DataValidator._check_primary_keys()`. Kept deterministic single-count economic deduplication in `deduplicate_corporate_actions()`. | `test_corporate_actions_multi_revision_storage_passes_validator` **PASS**; `test_cross_provider_multi_revision_storage_validator_and_single_economic_count` **PASS**. |
| **AUDIT-1.2B-008** | **HIGH (P1)** | **FIXED** | `PointInTimeDataLoader.snapshot()` and `MarketSnapshot` did not enforce `strict_research_scope` / `research_markets`, allowing legacy datasets lacking `research_eligible`/`market` columns or out-of-scope rows to bypass strict research scope. | Added `research_markets` & `strict_research_scope` validation to `MarketSnapshot.__post_init__` (including null metadata checks in strict mode), enforced `strict_research_scope` in `PointInTimeDataLoader.snapshot()`, and added explicit migration helper `reclassify_dataset_market_eligibility()` in `sync.py`. | `test_legacy_schema_research_eligibility_enforcement_in_view_and_snapshot` **PASS**; `test_strict_snapshot_scope_non_strict_mode_and_reclassification_migration` **PASS**. |

---

## 2. Architecture & Design Decisions

1. **Reusable Coverage Layer (`src/twquant/data/coverage.py`)**:
   - Explicitly models `COMPLETE`, `PARTIAL`, `NOT_FETCHED`, `FAILED`, and `UNKNOWN` states across `(dataset, symbol, start_date, end_date, provider, capabilities, retrieved_at, data_version, row_count, is_empty_authoritative)`.
   - Never fabricates coverage for legacy datasets lacking `_coverage.json` (classified as `UNKNOWN` and rejected by the derived readiness gate until explicitly synced).
   - Documented in detail in [docs/data/DATA_COVERAGE.md](../data/DATA_COVERAGE.md).
2. **Authoritative PIT Calculation Path (`PointInTimeDataLoader`)**:
   - `view(as_of)` checks `_is_materialized_tr_pit_compatible(cutoff, max_date)` against stored dependency versions (`daily_prices_version`, `corporate_actions_version`, `corporate_actions_coverage_sha256`, `research_markets`) and verifies no `NaT` `available_at`, future revision, or late-arriving event affects `<= max_date`.
   - Whenever compatibility is not provable, `view(as_of)` executes `_compute_pit_total_return_prices()` on the fly from PIT-filtered raw prices and PIT-filtered corporate actions, cached per loader instance under a full dependency-versioned key (`cutoff`, window bounds, dataset versions, coverage SHA-256, scope flags).
3. **Shared Historical Market Membership (`src/twquant/data/market_membership.py`)**:
   - Single source of truth for `daily_prices`, `valuations`, and future Phase 1.2C `fundamentals`.
   - Evaluates `[listing_date, delisting_date)` intervals and multi-row market transitions (`EMERGING -> TWSE`, `TPEX -> TWSE`) strictly by observation date rather than the latest `security_master` row.
4. **Physical Multi-Version Storage vs Economic Single-Count Deduplication**:
   - Physical storage uniqueness for `corporate_actions` is uniformly `("event_id", "revision", "source")` across `schemas.py`, `storage.write()`, `storage.upsert_incremental()`, and `validator.py`.
   - Economic calculations always pass through `deduplicate_corporate_actions(df, as_of)`, which drops `available_at IS NULL/NaT`, selects highest `revision` then highest-authority `source` (`twse_official`/`tpex_official` > `finmind` > other), guaranteeing every economic event contributes at most once.
5. **Conservative Incremental Invalidation**:
   - `_find_earliest_dirty_index()` checks date sequence equality, OHLC finite/value equality, coverage readiness equality, and resolved per-bar event output equality (`event_id`, `share_adj_factor`, `cash_distribution`, `adjustment_status`). Any divergence invalidates from the earliest dirty bar (and falls back cleanly to index 0 when required), matching full recomputation bit-for-bit.

---

## 3. Real Local Dataset Revalidation (`./data`)

### 3.1 Before vs After Validation & Inventory

- **Before Repair** (running new Phase 1.2B.1 validator on pre-repair `./data`):
  - `total_return_prices`: **`FAIL` (`ready=False`)** — immediately detected `[ERROR] total_return_prices.unverified_corporate_actions_coverage (rows=9)` for `['0050(UNKNOWN)', '1563(NOT_FETCHED)', '1701(NOT_FETCHED)', '2317(NOT_FETCHED)', '2330(UNKNOWN)', '2884(UNKNOWN)', '2888(NOT_FETCHED)', '3481(UNKNOWN)', '6488(UNKNOWN)']`.
  - Overall: `status=FAIL`, `research_ready=False`, `errors=1`, `warnings=6`.
- **Repair Actions Executed (Zero Hardcoding, Preserving All Existing Raw Data)**:
  1. Re-synced `corporate_actions` for `2330, 0050, 6488, 2884, 3481` (`2024-01-01..2025-08-31`) to record verified `_coverage.json` (`raw_written=False`, existing raw preserved idempotently).
  2. Synced `corporate_actions` for previously unsynced `2317, 1563, 1701, 2888` (`2024-01-01..2024-12-31`, +4 real events: `2317`, `1563`, `1701` cash dividends and `2888` rights issue).
  3. Synced `valuations` for `2317, 1563, 1701, 2888` (`2024-01-01..2024-12-31`, +795 rows) and recorded coverage for `2330, 6488, 2884, 3481` (`2024-01-01..2025-08-31`, `proc_written=False`), reclassified uniformly via `reclassify_dataset_market_eligibility()`.
  4. Rebuilt `total_return_prices` with `build_total_return_prices(incremental=False, require_coverage=True)`.
- **After Repair (`twquant inventory` / `twquant validate-data`)**:
  - `Overall status=WARN`, `research_ready=True`, `errors=0`, `warnings=6`
  - `Readiness: raw_price=True adjusted_price=True total_return=True valuation=True`
  - All 6 warnings represent preserved real-world market/data facts (`1563` 83 pre-IPO rows / 18 quarantined OHLC anomalies, `1701`/`2888` missing `listing_date`, `3481` capital reduction & `2888` rights issue unsupported events, unconfirmed missing bars including `0050` split suspension).

### 3.2 Before vs After Numerical Reconciliation (`2317`, `1563`, `1701`, `2888`)

| Symbol | Event Date (Trading Date) | Event Type & Official TWSE `TWT49U` Reference | Before Repair Return (Status) | After Repair Return (Status) | Reference Diff |
|---|---|---|---|---|---|
| **2317** | `2024-07-02` | `CASH_DIVIDEND` `5.40` TWD (`P_{t-1}=216.0`, `P_t=204.5`, expected `(204.5+5.4)/216.0 - 1 = -2.824074%`) | `-5.324074%` (`VALID` — **-2.5000% corrupted!**) | **`-2.824074%`** (`VALID`, `cash=5.40`) | **`0.00e+00`** |
| **1563** | `2024-07-18` | `CASH_DIVIDEND` `1.80209858` TWD (`P_{t-1}=71.9`, `P_t=69.9`, expected `(69.9+1.80209858)/71.9 - 1 = -0.275245%`) | `-2.781641%` (`VALID` — **-2.5064% corrupted!**) | **`-0.275245%`** (`VALID`, `cash=1.802099`) | **`0.00e+00`** |
| **1701** | `2024-07-25` → `2024-07-26` (Typhoon Gaemi) | `CASH_DIVIDEND` `0.50002684` TWD (`P_{t-1}=22.55`, `P_t=21.95`, expected `(21.95+0.50002684)/22.55 - 1 = -0.443344%`) | `-2.660754%` (`VALID` — **-2.2174% corrupted!**) | **`-0.443344%`** (`VALID`, `cash=0.500027`) | **`0.00e+00`** |
| **2888** | `2024-07-11` | `RIGHTS_ISSUE` (TWSE `TWT49U` `權`, `dividend_value=0.339652`; FinMind `TotalNumberOfCashCapitalIncrease=1.67B`, `CashIncreaseSubscriptionRate=7.934935%`) | `-0.421941%` (`VALID` — **silently unadjusted!**) | **`NaN`** (`UNSUPPORTED_CORPORATE_ACTION`, `is_adjustment_valid=False` for `117` rows `2024-07-11..2024-12-31`; `125` prior rows `VALID`) | **Correctly blocked (no fake return)** |

### 3.3 Per-Symbol Readiness Matrix (All 9 Symbols)

| Symbol | Price Rows (Eligible / Date Range) | CA Rows & Coverage | Missing CA Event Types | Valuation Rows (Eligible) | Derived TRI Valid / Invalid | Readiness & Notes |
|---|---|---|---|---|---|---|
| **0050** | 397 (397, `2024-01-02..2025-08-29`) | 5 (`COMPLETE`) | None | 0 (ETF — N/A) | `397 / 0` (`VALID`) | Full price & TRI ready; ETF PE/PB N/A |
| **1563** | 242 (159, `2024-05-13..2024-12-31`; 83 pre-IPO excluded) | 1 (`COMPLETE`) | None | 159 (159, `TWSE`) | `159 / 0` (`VALID`) | Full eligible price, valuation & TRI ready |
| **1701** | 152 (152, `2024-01-02..2024-08-20`; delisted `2024-09-02`) | 1 (`COMPLETE`) | None | 152 (152, `TWSE`) | `152 / 0` (`VALID`) | Full pre-delisting price, val & TRI ready; `listing_date` unknown |
| **2317** | 242 (242, `2024-01-02..2024-12-31`) | 1 (`COMPLETE`) | None | 242 (242, `TWSE`) | `242 / 0` (`VALID`) | Full price, valuation & TRI ready |
| **2330** | 402 (402, `2024-01-02..2025-08-29`) | 6 (`COMPLETE`) | None | 402 (402, `TWSE`) | `402 / 0` (`VALID`) | Full price, valuation & TRI ready |
| **2884** | 402 (402, `2024-01-02..2025-08-29`) | 4 (`COMPLETE`) | None | 402 (402, `TWSE`) | `402 / 0` (`VALID`) | Full price, valuation & TRI ready |
| **2888** | 242 (242, `2024-01-02..2024-12-31`) | 1 (`COMPLETE`) | None | 242 (242, `TWSE`) | `125 / 117` (`UNSUPPORTED_CORPORATE_ACTION` from `2024-07-11`) | Raw price & val ready; TRI valid before `2024-07-11`, explicitly blocked on/after rights issue |
| **3481** | 395 (395, `2024-01-02..2025-08-29`) | 2 (`COMPLETE`) | None | 395 (395, `TWSE`) | `148 / 247` (`UNSUPPORTED_CORPORATE_ACTION` from `2024-08-26`) | Raw price & val ready; TRI valid before `2024-08-26`, explicitly blocked on/after capital reduction |
| **6488** | 402 (402, `2024-01-02..2025-08-29`) | 4 (`COMPLETE`) | None | 402 (402, `TPEX`) | `402 / 0` (`VALID`) | Full price, valuation & TRI ready |

---

## 4. Test & Lint Verification Results

| Check Command | Before Phase 1.2B.1 | After Phase 1.2B.1 | Notes |
|---|---|---|---|
| `uv sync --offline` | PASS | **PASS** | Clean |
| `uv run ruff format --check .` | PASS | **PASS** (71 files formatted) | Clean |
| `uv run ruff check .` | PASS | **PASS** (0 errors) | Clean |
| `uv run pytest tests/unit -q` | 110 passed | **121 passed, 0 failed** | +11 new independent Phase 1.2B.1 regression tests in `tests/unit/test_p1_2b_1_integrity.py` |
| `uv run pytest tests/audit/test_*.py -q` | 32 passed | **32 passed, 0 failed** | Zero regressions in P0/P1/P1.2A audit tests |
| `uv run pytest tests/audit/p1_2b -v` | 24 passed, **9 failed** | **31 passed, 2 failed** | **All 7 Phase 1.2B.1 audit tests now PASS**; only the 2 Phase 1.2B.2 formula tests remain |

### Remaining Audit Failures (Mapped Exclusively to Phase 1.2B.2)

1. `tests/audit/p1_2b/test_golden_reference.py::test_tr_open_ex_date_open_to_open_return_accuracy` → **`AUDIT-1.2B-004`** (Phase 1.2B.2: ex-date `tr_open` open-to-open return formula credits `C_t` to buyers entering at ex-date open; deferred per Phase 1.2B.1 scope boundary).
2. `tests/audit/p1_2b/test_golden_reference.py::test_case_m2_suspended_trading_across_sequential_split_then_dividend` → **`AUDIT-1.2B-007`** (Phase 1.2B.2: sequential split followed by cash dividend during a multi-day trading suspension where post-split dividend per post-split share must be multiplied by cumulative split ratio; deferred per Phase 1.2B.1 scope boundary).

---

## 5. Remaining Limitations & Readiness for Phase 1.2B.2

- **Provider Revision History Limitation**: Free FinMind/TWSE/TPEx endpoints overwrite historical corporate action corrections in place rather than exposing an append-only vendor revision archive. TWQuant preserves all locally ingested revisions across `(event_id, revision, source)` and enforces strict PIT selection on `available_at <= as_of`, but cannot reconstruct vendor revisions that occurred prior to local ingestion.
- **Unsupported Complex Events Preserved & Blocked**: `2888` (`2024-07-11` `RIGHTS_ISSUE`) and `3481` (`2024-08-26` `CAPITAL_REDUCTION` lacking cash-return/share-ratio terms) remain explicitly quarantined (`UNSUPPORTED_CORPORATE_ACTION`, `NaN`) until verified financial formulas & authoritative terms are implemented in Phase 1.2B.2+.
- **Daily Prices Legacy Coverage**: Existing Phase 1.2A `daily_prices` parquet was not re-downloaded during Phase 1.2B.1 (preserving raw snapshot integrity); new `sync_dataset(DAILY_PRICES)` calls will automatically populate `daily_prices/_coverage.json`.
- **Phase 1.2B.2 Readiness**: **GO for Phase 1.2B.2** (the data integrity, coverage gating, PIT derived calculation, historical market resolution, multi-version storage contract, and incremental invalidation foundations are verified and passing all tests; remaining Phase 1.2B.2 work is cleanly isolated to `AUDIT-1.2B-004` and `AUDIT-1.2B-007` plus optional minor enhancements).
