# TWQuant Phase 1.1 Resolution Report (Data Correctness & Interface Repair)

- **Date**: 2026-12-21
- **Baseline Audit**: [docs/audit/P0_P1_AUDIT.md](P0_P1_AUDIT.md), [docs/audit/ISSUES.md](ISSUES.md), [docs/audit/DATA_INVENTORY.md](DATA_INVENTORY.md) (preserved untouched as historical evidence)
- **Scope**: `ISSUE-001`, `ISSUE-002`, `ISSUE-003`, `ISSUE-004`, `ISSUE-005`, `ISSUE-007`, `ISSUE-008`, `ISSUE-009`, `ISSUE-010`, `ISSUE-017`
- **Out-of-Scope (Deferred to Phase 1.2)**: `ISSUE-006`, `ISSUE-011`, `ISSUE-012`, `ISSUE-013`, `ISSUE-014`, `ISSUE-015`, `ISSUE-016`, `ISSUE-018`, `ISSUE-019`

---

## 1. Existing Test Contract Alignment Notice

Per Section 8 of the Phase 1.1 mandate ("If an existing test contradicts a corrected financial contract, document the contradiction before changing it"):

- **`tests/unit/test_interfaces.py::_DummyUniverse`**: Previously implemented `apply(self, snapshot: MarketSnapshot) -> pd.Index`, which contradicted the repaired `ISSUE-007` interface contract (`UniverseFilter.apply(self, view: MarketDataView) -> pd.Index`). Updated `_DummyUniverse.apply` to accept `view: MarketDataView` and return `view.symbols()`.
- **Independent audit tests (`tests/audit/`)**: Preserved 100% untouched (zero deletions, skips, xfails, or weakened assertions).

---

## 2. Issue-by-Issue Resolution Details

### ISSUE-001 — Future `delisting_date` Look-Ahead Leakage
- **Issue ID**: `ISSUE-001` (P0 — Critical)
- **Root cause**: `PointInTimeDataLoader._load_pit_security_master()` returned stored `delisting_date` verbatim on historical rows (e.g., `2475` delisted `2024-01-08` exposed at `2024-01-04`) in both `view.security_master` and `snapshot.bars`, and used `delisting_date >= as_of_date` instead of excluding stocks on/after their effective delisting date.
- **Implementation changes**:
  - Defined `delisting_date` as effective delisting date (`as_of.date() < delisting_date` active; `>= delisting_date` excluded).
  - Masked `delisting_date > as_of.date()` to `None` in `_load_pit_security_master()` unless backed by an explicit non-null `delisting_announced_at` / `delisting_available_at <= as_of`.
  - Added schema timestamp columns `delisting_announced_at` and `delisting_available_at` to `DATASET_SCHEMAS[SECURITY_MASTER]`.
  - Enforced matching defense-in-depth checks in `MarketDataView` and `MarketSnapshot`.
- **Modified files**:
  - [src/twquant/data/loader.py](../../src/twquant/data/loader.py)
  - [src/twquant/data/schemas.py](../../src/twquant/data/schemas.py)
  - [src/twquant/domain.py](../../src/twquant/domain.py)
- **Regression tests**:
  - `tests/audit/test_financial_bias.py::test_pit_loader_must_not_expose_future_delisting_date` (now **PASSED**)
  - `tests/unit/test_p1_1_remediation.py::test_future_delisting_mutation_does_not_affect_historical_view_or_snapshot`
  - `tests/unit/test_p1_1_remediation.py::test_delisting_date_exposed_only_after_explicit_announcement_timestamp`
- **Verification results**: Historical views & snapshots mask unannounced future `delisting_date` to `None`, remain byte-identical under future `delisting_date` mutations, expose `delisting_date` only after `delisting_announced_at <= as_of`, and exclude the stock starting on `delisting_date`.
- **Remaining limitations**: Real Taiwan delisting announcement timestamps and historical delisted settlement records are still unavailable locally (`ISSUE-006`, deferred to P1.2); conservative masking (`None` when unannounced) applies until official announcement timestamps are ingested.
- **Resolution status**: **FIXED**

---

### ISSUE-002 — `MarketDataView` Look-Ahead Guard Bypass & DataFrame Mutation Safety
- **Issue ID**: `ISSUE-002` (P0 — Critical)
- **Root cause**: `MarketDataView.__post_init__` did not validate `security_master` (`available_at`, `effective_date`, `listing_date`, future `delisting_date`), allowed pre-close (`< 13:30`) same-day price rows without `available_at`, and exposed raw mutable DataFrame references without isolation.
- **Implementation changes**:
  - Added full PIT validation in `MarketDataView.__post_init__` for `security_master` (`available_at` required, `effective_date <= as_of.date()`, `listing_date <= as_of.date()`, unannounced future `delisting_date` rejected), `fundamentals.period_end <= as_of.date()`, `valuations` (`date` & required `available_at`), and intraday pre-close guard (`_validate_intraday_bar_availability`) for `prices` and `total_return_prices`.
  - Fixed naive datetime64 check to `pd.api.types.is_datetime64_any_dtype()` (covering `[us]`/`[ms]`/`[s]`/`[ns]`).
  - Added O(1) Copy-on-Write shallow handle isolation (`_shallow_cow_handle`) on construction and `__getattribute__` access (zero full-history deep copy on pandas >= 3.0; deep copy fallback on legacy pandas 2.x without CoW).
- **Modified files**:
  - [src/twquant/domain.py](../../src/twquant/domain.py)
- **Regression tests**:
  - `tests/audit/test_financial_bias.py::test_market_data_view_must_reject_future_security_master` (now **PASSED**)
  - `tests/unit/test_p1_1_remediation.py::test_market_data_view_rejects_intraday_close_without_available_at_and_future_delisting`
  - `tests/unit/test_p1_1_remediation.py::test_dataframe_mutation_safety_for_view_and_snapshot`
- **Verification results**: All look-ahead inputs raise `ValueError`; caller mutations and consumer mutations cannot corrupt validated `MarketDataView` instances.
- **Remaining limitations**: Direct close-of-day (`>= 13:30`) unit constructions of `MarketDataView` without an `available_at` column on `prices` remain permitted for backward compatibility with minimal synthetic domain tests, while all `PointInTimeDataLoader` queries and `DataValidator` checks strictly require `available_at`.
- **Resolution status**: **FIXED**

---

### ISSUE-003 — `MarketSnapshot` Look-Ahead Guard Bypass on `bars`
- **Issue ID**: `ISSUE-003` (P0 — Critical)
- **Root cause**: `MarketSnapshot.__post_init__` only checked scalar `available_at <= as_of` and index uniqueness, never inspecting `bars["date"]`, `bars["available_at"]`, `bars["listing_date"]`, or `bars["delisting_date"]`, nor isolating `bars` against mutation.
- **Implementation changes**:
  - Added `bars` validation against `min(trading_date, as_of.date())` and `as_of` for `date`, `available_at`, intraday pre-close guard, `listing_date`, and unannounced future `delisting_date`.
  - Added O(1) Copy-on-Write shallow handle isolation on `MarketSnapshot.bars` construction and attribute access.
- **Modified files**:
  - [src/twquant/domain.py](../../src/twquant/domain.py)
- **Regression tests**:
  - `tests/audit/test_financial_bias.py::test_market_snapshot_must_reject_future_bars` (now **PASSED**)
  - `tests/unit/test_p1_1_remediation.py::test_dataframe_mutation_safety_for_view_and_snapshot`
- **Verification results**: Future `bars` rows raise `ValueError`; external and consumer mutations cannot invalidate `MarketSnapshot`.
- **Remaining limitations**: None within P1.1 scope.
- **Resolution status**: **FIXED**

---

### ISSUE-004 — Silent Naive Timestamp Shift (+8 Hours as UTC)
- **Issue ID**: `ISSUE-004` (P0 — Critical)
- **Root cause**: `normalize_dataframe_types()` called `pd.to_datetime(series, utc=True).dt.tz_convert(TAIPEI_TZ)`, silently interpreting naive local `Asia/Taipei` datetimes (e.g. `13:30`) and date-only strings (e.g. `"2024-03-29"`) as UTC and shifting them +8 hours (`21:30+08:00`, `08:00+08:00`).
- **Implementation changes**:
  - Implemented strict `normalize_timestamp_series(series, col_name, *, source_tz=None)` in `schemas.py` rejecting naive `datetime`, naive `datetime64`, naive ISO strings, and date-only values on timestamp columns unless a provider explicitly supplies `source_tz`.
  - Updated `DataSyncPipeline._prepare_processed(FUNDAMENTALS)` to normalize date-only `published_at` explicitly to Taiwan local midnight (`00:00:00+08:00`) while setting `available_at` to next trading day open (`09:00:00+08:00`), never shifting +8 hours.
  - Updated `ParquetDuckDBStorage` to bypass canonical timestamp coercion on `StorageTier.RAW` so raw date-only strings are not coerced before processed normalization.
- **Modified files**:
  - [src/twquant/data/schemas.py](../../src/twquant/data/schemas.py)
  - [src/twquant/data/sync.py](../../src/twquant/data/sync.py)
  - [src/twquant/data/storage.py](../../src/twquant/data/storage.py)
  - [src/twquant/data/__init__.py](../../src/twquant/data/__init__.py)
- **Regression tests**:
  - `tests/audit/test_data_correctness.py::test_normalize_dataframe_types_rejects_naive_timestamps` (now **PASSED**)
  - `tests/unit/test_p1_1_remediation.py::test_timezone_normalization_prevents_eight_hour_shift`
  - `tests/unit/test_p1_1_remediation.py::test_sync_date_only_fundamental_published_at_not_shifted_to_0800`
- **Verification results**: All naive inputs raise `ValueError`; explicit `source_tz=TAIPEI_TZ`, UTC, `Asia/Taipei`, date-only, and unknown (`NaT`) cases behave identically to contract with zero 8-hour shift.
- **Remaining limitations**: `StorageTier.RAW` still deduplicates via `upsert_incremental` (`ISSUE-014`, explicitly deferred to Phase 1.2).
- **Resolution status**: **FIXED**

---

### ISSUE-005 — `FinMindProvider._parse_security_master()` Metadata Corruption
- **Issue ID**: `ISSUE-005` (P0 — Critical)
- **Root cause**: `FinMindProvider._parse_security_master()` treated FinMind `TaiwanStockInfo.date` (catalog update date) as IPO `listing_date`, defaulted missing `security_type` to `"common_stock"` (misclassifying `0050` ETF, preferred shares, warrants, and DRs), and wrote `available_at=pd.NaT` without `DataSyncPipeline` resolution, causing `PointInTimeDataLoader` to return 0 rows.
- **Implementation changes**:
  - Implemented `_classify_security_type()` handling `etf`, `etn`, `warrant`, `dr`, `preferred`, `fund_or_reit`, `common_stock`, and `unknown` conservatively while preserving symbol leading zeros (`"0050"`, `"030001"`).
  - Mapped FinMind `date` strictly to `effective_date`; left `listing_date` and `delisting_date` as `None` unless explicitly provided in source payload (zero fabrication).
  - Added conservative `SECURITY_MASTER` availability resolution in `DataSyncPipeline._prepare_processed()`: when `effective_date` is known and `available_at` is `NaT`, sets `available_at` to `next_trading_day(effective_date) 09:00+08:00` (never retroactively available before `effective_date`); unknown `effective_date` stays `NaT`.
  - Updated `DataValidator` (`_check_security_master`) and `PointInTimeDataLoader` to emit explicit warnings for missing `listing_date` and `unknown` `security_type` rather than silently producing an empty universe.
- **Modified files**:
  - [src/twquant/data/providers.py](../../src/twquant/data/providers.py)
  - [src/twquant/data/sync.py](../../src/twquant/data/sync.py)
  - [src/twquant/data/validator.py](../../src/twquant/data/validator.py)
  - [src/twquant/data/loader.py](../../src/twquant/data/loader.py)
- **Regression tests**:
  - `tests/audit/test_data_correctness.py::test_finmind_security_master_preserves_etf_type_and_usable_available_at` (now **PASSED**)
  - `tests/unit/test_p1_1_remediation.py::test_finmind_security_master_classification_leading_zeros_and_no_fabricated_ipo`
- **Verification results**: `0050` classified as `etf`, `2881A` as `preferred`, `030001` as `warrant`, `2330` as `common_stock`, ambiguous symbol as `unknown`; `listing_date` stays `None`; leading zeros preserved; validator and loader emit explicit diagnostics.
- **Remaining limitations**: Official TWSE/TPEx ISIN / IPO `listing_date` ingestion and historical delisting registry integration are part of real-market dataset completion (`ISSUE-006`, Phase 1.2). Because FinMind `TaiwanStockInfo` lacks true IPO dates, `listing_date` remains `None` (with explicit diagnostics) until official exchange metadata is merged in P1.2.
- **Resolution status**: **PARTIALLY FIXED** *(parser corruption, classification, no-fabrication, conservative availability, and diagnostics are fixed; official exchange IPO/delisting ingestion belongs to P1.2 `ISSUE-006`)*

---

### ISSUE-007 — `UniverseFilter.apply()` Interface Incompatibility with P2 Screening
- **Issue ID**: `ISSUE-007` (P1 — High)
- **Root cause**: `UniverseFilter.apply(snapshot: MarketSnapshot)` only received a single-day snapshot, making it impossible to compute 20-day average turnover and 252 trading-day listing age without bypassing the interface to read storage/DuckDB directly.
- **Implementation changes**:
  - Updated `UniverseFilter.apply(self, view: MarketDataView) -> pd.Index` in `src/twquant/interfaces.py`.
  - Updated `SPEC.md` Section 4 and `ARCHITECTURE.md` to reflect the repaired contract.
  - Updated `tests/unit/test_interfaces.py::_DummyUniverse` to conform to the new signature.
- **Modified files**:
  - [src/twquant/interfaces.py](../../src/twquant/interfaces.py)
  - [SPEC.md](../../SPEC.md)
  - [ARCHITECTURE.md](../../ARCHITECTURE.md)
  - [tests/unit/test_interfaces.py](../../tests/unit/test_interfaces.py)
- **Regression tests**:
  - `tests/unit/test_interfaces.py::test_structural_protocol_compliance`
  - `tests/unit/test_p1_1_remediation.py::test_universe_filter_uses_market_data_view_without_db_access_and_loads_pit_valuations`
- **Verification results**: Demonstrated a pure `UniverseFilter` operating strictly on `MarketDataView` (zero DB/storage/provider access) computing 20-day average turnover, listing age, latest close, and `security_type == "common_stock"`.
- **Remaining limitations**: Concrete `UniverseFilter` implementation is intentionally deferred to Phase 2.
- **Resolution status**: **FIXED**

---

### ISSUE-008 — `MarketDataView` & Loader Missing `valuations` Dataset
- **Issue ID**: `ISSUE-008` (P1 — High)
- **Root cause**: `DatasetName.VALUATIONS` was defined and stored separately, but `MarketDataView` lacked a `valuations` field and `PointInTimeDataLoader.view()` never queried `valuations`, blocking P2 `pe`/`pb` factors.
- **Implementation changes**:
  - Added `valuations: pd.DataFrame | None = None` to `MarketDataView` with strict PIT validation (`date <= as_of.date()` and required `available_at <= as_of`).
  - Updated `PointInTimeDataLoader.view()` to load `DatasetName.VALUATIONS` with identical lookback and `available_at <= as_of` filtering, and included `valuations` in `view.available_at` calculation.
  - Added `valuations` to `SyntheticMarketBundle` and `build_view()`.
- **Modified files**:
  - [src/twquant/domain.py](../../src/twquant/domain.py)
  - [src/twquant/data/loader.py](../../src/twquant/data/loader.py)
  - [tests/fixtures/synthetic_market.py](../../tests/fixtures/synthetic_market.py)
- **Regression tests**:
  - `tests/audit/test_architecture_and_contracts.py::test_market_data_view_exposes_valuations_for_phase2_pe_pb_factors` (now **PASSED**)
  - `tests/unit/test_p1_1_remediation.py::test_universe_filter_uses_market_data_view_without_db_access_and_loads_pit_valuations`
- **Verification results**: `MarketDataView.valuations` is exposed, validated against `as_of`, and loaded offline via DuckDB by `PointInTimeDataLoader.view()`.
- **Remaining limitations**: Real-market valuation download & cross-check with TWSE/TPEx `BWIBBU_d` remains in P1.2 (`ISSUE-006`).
- **Resolution status**: **FIXED**

---

### ISSUE-009 — Schema/Validator/Storage/Loader `available_at` Mismatch & Incomplete `view.available_at`
- **Issue ID**: `ISSUE-009` (P1 — High)
- **Root cause**: `DATASET_SCHEMAS[DAILY_PRICES]` and `DATASET_SCHEMAS[TOTAL_RETURN_PRICES]` omitted `available_at` from `required_columns` while `PointInTimeDataLoader` queried `available_at` unconditionally (causing raw DuckDB `BinderException`), and `loader.view()` computed `view.available_at` solely from `prices`, ignoring newer `fundamentals`, `valuations`, `security_master`, `total_return_prices`, and `corporate_actions`.
- **Implementation changes**:
  - Added `available_at` to `required_columns` for `DAILY_PRICES` and `TOTAL_RETURN_PRICES` in `schemas.py`.
  - Added `_check_available_at_non_null` in `DataValidator` for `DAILY_PRICES`, `TOTAL_RETURN_PRICES`, `VALUATIONS`, `SECURITY_MASTER`, and `CORPORATE_ACTIONS`.
  - Added O(1) metadata-only `ParquetDuckDBStorage.get_columns()` and `PointInTimeDataLoader._require_columns()` to raise descriptive `ValueError` instead of DuckDB `BinderException` if an unvalidated table is queried.
  - Added `_collect_max_available_at()` in `PointInTimeDataLoader` aggregating across all included DataFrames and `corporate_actions` (capped at `as_of`).
- **Modified files**:
  - [src/twquant/data/schemas.py](../../src/twquant/data/schemas.py)
  - [src/twquant/data/storage.py](../../src/twquant/data/storage.py)
  - [src/twquant/data/validator.py](../../src/twquant/data/validator.py)
  - [src/twquant/data/loader.py](../../src/twquant/data/loader.py)
- **Regression tests**:
  - `tests/unit/test_p1_1_remediation.py::test_schema_validator_loader_available_at_alignment_and_view_max_available_at`
- **Verification results**: Missing `available_at` fails `DataValidator` with `ERROR` and raises clear `ValueError` in `PointInTimeDataLoader`; `view.available_at` accurately reflects newer fundamentals/valuations/actions.
- **Remaining limitations**: None within P1.1 scope.
- **Resolution status**: **FIXED**

---

### ISSUE-010 — `lookback_days` Off-by-One / Empty Result on Non-Trading Days & Intraday Queries
- **Issue ID**: `ISSUE-010` (P1 — High)
- **Root cause**: `PointInTimeDataLoader.view(as_of, lookback_days=N)` called `shift_trading_days(cutoff.date(), -(N - 1))` directly on `cutoff.date()`, returning 0 rows on weekends/holidays for `N=1`, returning `N-1` sessions for `N >= 2` on non-trading days or pre-close queries, and crashing when explicit calendar history had fewer than `N` sessions.
- **Implementation changes**:
  - Added `TaiwanTradingCalendar.latest_available_trading_day(as_of)` (returns `as_of.date()` if trading day and `>= 13:30+08:00`, else `previous_trading_day` or `None`) and `latest_trading_days(on_or_before, count)` (returns up to `count` market trading sessions gracefully without raising on insufficient history).
  - Updated `PointInTimeDataLoader._resolve_lookback_bounds()` to anchor strictly on market trading sessions so individual stock suspensions never shift or extend the market session window.
- **Modified files**:
  - [src/twquant/data/calendar.py](../../src/twquant/data/calendar.py)
  - [src/twquant/data/loader.py](../../src/twquant/data/loader.py)
- **Regression tests**:
  - `tests/audit/test_data_correctness.py::test_loader_lookback_on_non_trading_day_returns_latest_trading_day` (now **PASSED**)
  - `tests/unit/test_p1_1_remediation.py::test_lookback_semantics_across_intraday_holiday_suspension_and_61_sessions`
- **Verification results**: Verified after-close (61 sessions for 60-day return), pre-close (09:00), intraday (11:15), weekend, holiday, insufficient history, before-calendar-start empty window, and individual stock suspension independence.
- **Remaining limitations**: None within P1.1 scope.
- **Resolution status**: **FIXED**

---

### ISSUE-017 — Synthetic Fixture `security_master` Schema Violation
- **Issue ID**: `ISSUE-017` (P2 — Medium)
- **Root cause**: `generate_synthetic_market()` omitted `effective_date` and `available_at` from `security_master`, failing `DataValidator`, and `SyntheticMarketBundle.build_view()` returned `self.security_master.copy()` without PIT filtering.
- **Implementation changes**:
  - Added canonical `effective_date` and tz-aware `Asia/Taipei` `available_at` to `security_master` in `generate_synthetic_market()`.
  - Added synthetic `valuations` table to `SyntheticMarketBundle`.
  - Updated `SyntheticMarketBundle.build_view()` to apply PIT filtering (including future `delisting_date` masking) to `security_master` and `valuations` and compute `available_at` across all tables.
- **Modified files**:
  - [tests/fixtures/synthetic_market.py](../../tests/fixtures/synthetic_market.py)
- **Regression tests**:
  - `tests/audit/test_architecture_and_contracts.py::test_synthetic_fixture_security_master_conforms_to_canonical_schema` (now **PASSED**)
  - `tests/unit/test_p1_1_remediation.py::test_all_synthetic_fixture_tables_pass_validator`
- **Verification results**: All synthetic fixture tables pass `DataValidator` with 0 errors.
- **Remaining limitations**: None within P1.1 scope.
- **Resolution status**: **FIXED**

---

## 3. Remaining Audit Failures (Out-of-Scope for Phase 1.1 -> Mapped to Phase 1.2)

All 4 remaining failures in `tests/audit/` correspond strictly to unresolved Phase 1.2 issues (zero new regressions):

| Failing Audit Test | Mapped Unresolved Issue | Target Phase |
|---|---|---|
| `tests/audit/test_data_correctness.py::test_finmind_empty_symbol_list_must_not_fetch_entire_market` | `ISSUE-011` | Phase 1.2 |
| `tests/audit/test_data_correctness.py::test_twse_provider_raises_on_api_error_instead_of_silently_empty` | `ISSUE-012` | Phase 1.2 |
| `tests/audit/test_data_correctness.py::test_validator_rejects_infinite_prices_and_unit_mismatch` | `ISSUE-013` | Phase 1.2 |
| `tests/audit/test_data_correctness.py::test_raw_tier_preserves_raw_provider_rows_without_silent_dedup` | `ISSUE-014` | Phase 1.2 |
