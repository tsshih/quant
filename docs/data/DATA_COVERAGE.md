# TWQuant Dataset Coverage & Readiness Architecture (`DATA_COVERAGE.md`)

- **Module**: `src/twquant/data/coverage.py`
- **Storage Artifact**: `<data.path>/processed/<dataset>/_coverage.json` (atomic writes via `ParquetDuckDBStorage.append_coverage()` / `read_coverage()`)
- **Introduced in**: Phase 1.2B.1 (`AUDIT-1.2B-001`)
- **Designed for Reuse**: `corporate_actions`, `daily_prices`, `valuations`, and future Phase 1.2C `fundamentals` (monthly revenue, quarterly financial statements)

---

## 1. Core Financial Invariant

> **Never silently treat missing, unfetched, failed, or partially fetched upstream data as zero events.**

Without explicit coverage tracking, an empty result for symbol `2317` in `corporate_actions` is ambiguous between:
1. **Verified empty**: The provider was queried across `[start, end]` for all required event types and authoritatively returned zero events (`COMPLETE`).
2. **Never fetched**: The symbol was never included in a `corporate_actions` sync (`NOT_FETCHED`).
3. **Partial capability**: Only cash dividends were fetched, while splits, rights issues, or capital reductions were not checked (`PARTIAL`).
4. **Partial date range**: Only `2024-01-01..2024-06-30` was fetched, leaving `2024-07-01..2024-12-31` unchecked (`PARTIAL`).
5. **Failed fetch**: Network/HTTP/parse failure prevented ingestion (`FAILED`).
6. **Legacy dataset**: Stored prior to coverage tracking without `_coverage.json` (`UNKNOWN` — never fabricated as `COMPLETE`).

---

## 2. Coverage State Machine (`CoverageStatus`)

| Status | Meaning | Derived Return Policy |
|---|---|---|
| `COMPLETE` | Every calendar day in `[required_start, required_end]` is covered across **all** `required_capabilities` by successful, authoritative `COMPLETE` records. | Allowed to compute `VALID` returns (subject to individual event support). |
| `PARTIAL` | At least one sub-interval is covered across all required capabilities, **or** only a subset of required capabilities was checked, leaving non-empty `missing_intervals` and/or `missing_capabilities`. | Dates covered across all capabilities may be `VALID`; from the first uncovered date onward, returns are flagged `UNVERIFIED_CORPORATE_ACTIONS` (`is_adjustment_valid=False`, `NaN`). |
| `NOT_FETCHED` | No coverage records exist for `(dataset, symbol)` (nor a dataset-wide `symbol=None` record). | All derived rows marked `UNVERIFIED_CORPORATE_ACTIONS` (`is_adjustment_valid=False`, `NaN`). |
| `FAILED` | No required dates are authoritatively covered and a `FAILED` fetch record overlaps the required interval. | All derived rows marked `UNVERIFIED_CORPORATE_ACTIONS` (`is_adjustment_valid=False`, `NaN`). |
| `UNKNOWN` | Legacy dataset lacking `_coverage.json` (never fabricated), or empty provider response marked `is_empty_authoritative=False`. | All derived rows marked `UNVERIFIED_CORPORATE_ACTIONS` (`is_adjustment_valid=False`, `NaN`). |

---

## 3. Tracked Dimensions (`CoverageRecord`)

Each immutable `CoverageRecord` persisted in `_coverage.json` captures:

- `dataset`: Canonical dataset name (e.g., `"corporate_actions"`, `"valuations"`, `"fundamentals"`).
- `symbol`: Specific symbol (e.g., `"2317"`) or `None` for dataset-wide fetches.
- `start_date`, `end_date`: Inclusive requested `[start_date, end_date]` calendar interval.
- `provider`: Provider identifier (e.g., `"finmind"`, `"twse"`, `"tpex"`).
- `capabilities`: Sorted tuple of verified event/data capabilities checked by this fetch (for corporate actions, `FULL_CORPORATE_ACTION_CAPABILITIES = ("CASH_DIVIDEND", "STOCK_DIVIDEND", "STOCK_SPLIT", "REVERSE_SPLIT", "CAPITAL_REDUCTION", "RIGHTS_ISSUE")`).
- `status`: `CoverageStatus` of this fetch attempt (`COMPLETE`, `PARTIAL`, `FAILED`, `UNKNOWN`).
- `retrieved_at`: Timezone-aware `Asia/Taipei` retrieval timestamp.
- `data_version`: Resulting processed dataset version (e.g., `"v0003"`) or `None` on failed fetches.
- `row_count`: Number of rows returned by the provider for this fetch.
- `is_empty_authoritative`: `True` iff a `0`-row response authoritatively establishes that no records exist for the requested `(symbol, interval, capabilities)`; `False` prevents empty responses from falsely establishing `COMPLETE` coverage.
- `notes`: Optional error/diagnostic details (e.g., exception summary on `FAILED`).

---

## 4. Interval & Capability Algebra

- **Overlapping & Adjacent Interval Merging (`merge_date_intervals`)**: Automatically merges overlapping or contiguous `[start, end]` intervals (e.g., `[2024-01-01, 2024-04-15]`, `[2024-04-01, 2024-06-30]`, `[2024-07-01, 2024-12-31]` → `[2024-01-01, 2024-12-31]`).
- **Capability-Wise Intersection (`intersect_date_intervals`)**: Computes covered intervals separately per required capability and takes their exact set intersection. A date is considered verified (`CoverageAssessment.covers_date(d)`) **only** if **every** required capability has verified coverage on `d`.
- **Complete Half-Open Interval Verification (`CoverageAssessment.covers_interval`, Phase 1.2B.3 / `AUDIT-1.2B-FINAL-003`)**: Verifies that **every calendar day** in `(start_exclusive, end_inclusive]` — including non-trading holidays and individual-stock suspension days where an `ex_date` may fall — is continuously covered across all required capabilities (`compute_missing_intervals(start_exclusive + 1 day, end_inclusive, covered_intervals) == ()`). Both `_compute_symbol_series()` (over `(prev_valid_date, row_date]`) and `compute_open_to_open_holding_return()` (over `(entry_date, exit_date]`) enforce `covers_interval()` so coverage gaps during suspensions or market closures can never silently mark resumption returns `VALID`.
- **Missing Interval Detection (`compute_missing_intervals`)**: Explicitly enumerates exact uncovered sub-intervals within `[required_start, required_end]`.
- **Deterministic Content Hash (`compute_coverage_sha256`)**: Used as part of `total_return_prices` dependency metadata and `PointInTimeDataLoader` PIT cache keys so any coverage expansion or failure immediately invalidates cached/materialized derived series.

---

## 5. Separated Downstream Readiness Indicators

`DataValidator.validate_storage()` exposes four independent readiness flags on `ValidationReport` (also printed by `twquant inventory` and `twquant validate-data`):

| Readiness Flag | Governing Datasets & Rules |
|---|---|
| `raw_price_ready` | `daily_prices` (and `trading_calendar`, `security_master` when present) have zero `ERROR` issues. Valid raw prices remain usable even if derived total returns fail readiness. |
| `adjusted_price_ready` | `raw_price_ready` AND `total_return_prices` has zero `ERROR` issues, verified `corporate_actions` coverage (never-fetched `corporate_actions` fails readiness), zero `UNVERIFIED_CORPORATE_ACTIONS` rows, and at least one valid adjusted observation (`valid_row_count > 0`, `AUDIT-1.2B-FINAL-004`). |
| `total_return_ready` | Same strict derived readiness gate as `adjusted_price_ready`; never `True` when `corporate_actions` was never fetched, when any row is `UNVERIFIED_CORPORATE_ACTIONS`, or when `valid_row_count == 0` (documented unsupported corporate actions with `COMPLETE` coverage and valid preceding rows continue to surface via `WARN` without falsely invalidating verified rows). |
| `valuation_ready` | `valuations` has zero `ERROR` issues (including zero pre-IPO or post-delisting `research_eligible=True` leaks). |

---

## 6. Reuse Guide for Phase 1.2C (Monthly Revenue & Quarterly Financials)

Future Phase 1.2C fundamental datasets plug directly into `coverage.py` without schema changes:
- **Monthly Revenue**: `dataset="fundamentals"`, `capabilities=("MONTHLY_REVENUE",)`, tracking `[start_date, end_date]` per symbol with `is_empty_authoritative=False` when free API quotas truncate history.
- **Quarterly Financial Statements**: `dataset="fundamentals"`, `capabilities=("INCOME_STATEMENT", "BALANCE_SHEET", "CASH_FLOW")`, distinguishing `COMPLETE` multi-statement filings from `PARTIAL` income-statement-only coverage so ROE/leverage factors never silently compute against incomplete statements.
