# Phase 1.2B Real Market Data Validation Report

- **Validation Date**: 2026-12-21
- **Dataset Scope**: Phase 1.2A 2024 representative dataset (`2330`, `2317`, `0050`, `6488`, `1563`, `2888`, `1701`) + targeted Phase 1.2B extension through `2025-08-31` (`2330`, `0050`, `6488`, `2884`, `3481`)
- **Commands Verified**:
  - `uv run twquant inventory`
  - `uv run twquant validate-data`
  - `uv run twquant inspect-actions --symbol 2330`
  - `uv run twquant inspect-prices --symbol 0050 --start 2025-06-05 --end 2025-06-25`
  - `uv run twquant inspect-valuations --symbol 2330 --start 2024-06-03 --end 2024-06-07`

---

## 1. Local Dataset Inventory (`uv run twquant inventory`)

```text
DATASET            PROVIDER              RAW   PROC   ELIG  EXCL  QUAR  ERR WARN DATE_RANGE                   SIZE STATUS       READY
-------------------------------------------------------------------------------------------------------------------------------------
corporate_actions  finmind                21     21     21     0     0    0    1 N/A                       30.4 KB WARN         YES
daily_prices       finmind              3602   2876   2793    83    18    0    3 2024-01-02..2025-08-29   294.1 KB WARN         YES
security_master    twse_tpex_official     12      9      9     0     0    0    1 N/A                       28.5 KB WARN         YES
total_return_prices twquant_adjustments    N/A   2793   2793     0     0    0    1 2024-01-02..2025-08-29   181.3 KB WARN         YES
trading_calendar   twse                  975    609    609     0     0    0    0 2024-01-01..2025-08-31    24.9 KB PASS         YES
valuations         finmind              1601   1601   1601     0     0    0    0 2024-01-02..2025-08-29    49.5 KB PASS         YES

Overall status=WARN research_ready=True errors=0 warnings=6
```

**Raw vs Derived Row Reconciliation**:
- `daily_prices`: `2,876` processed rows = `2,793` research-eligible (`TWSE`/`TPEX`) + `83` excluded pre-listing (`1563`, including `18` quarantined OHLC rows).
- `total_return_prices`: exactly **`2,793`** rows (100% research-eligible parity; 0 pre-listing rows leaked).
- `corporate_actions`: `21` normalized events across `2330` (6 cash dividends), `0050` (4 cash distributions + 1 stock split), `2884` (2 cash dividends + 2 stock dividends), `6488` (4 cash dividends), and `3481` (1 cash dividend + 1 `CAPITAL_REDUCTION` with `UNSUPPORTED_MISSING_TERMS`).
- `valuations`: `1,601` rows (`2330`, `6488`, `2884`, `3481`; ETF `0050` has 0 rows as PE/PB are not applicable to ETFs).

---

## 2. Offline Validation Diagnostics (`uv run twquant validate-data`)

`Validation passed=True status=WARN research_ready=True errors=0 warnings=6 datasets=6`

| Severity | Dataset | Check | Rows | Root Cause & Engineering Disposition |
|---|---|---|---:|---|
| **WARNING** | `corporate_actions` | `unsupported_corporate_action` | 1 | `3481` `2024-08-26` `CAPITAL_REDUCTION` (`UNSUPPORTED_MISSING_TERMS`): FinMind/TWSE `TWTAUU` omit explicit refund & share-reduction ratios; preserved verbatim without fabrication. |
| **WARNING** | `total_return_prices` | `total_return_adjustment_discontinuity` | 248 | `1` row `2024-08-22:2888:MISSING_PRICE` (merger halt `NaN` close) + `247` rows `3481` from `2024-08-26` onward flagged `UNSUPPORTED_CORPORATE_ACTION` (blocking artificial returns). |
| **INFO** | `valuations` | `valuation_invalid_denominator` | 278 | `3481` loss-making periods where FinMind encoded TWSE `'-'` as `PER=0.0`; cleanly normalized to `pe=NaN`, `pe_status=INVALID_DENOMINATOR`. |
| **WARNING** | `daily_prices` | `excluded_out_of_scope_ohlc_anomaly` | 18 | Preserved & quarantined pre-IPO `1563` rows (same as P1.2A Finalization). |
| **WARNING** | `daily_prices` | `pre_ipo_observation` | 83 | Preserved & excluded pre-IPO `1563` rows (same as P1.2A Finalization). |
| **WARNING** | `daily_prices` | `missing_symbol_trading_days` | 153 | Unconfirmed missing symbol-days: `0050` split suspension (`2025-06-11..17`), `3481` capital reduction suspension (`2024-08-15..23`), `1701` share-conversion stop (`2024-08-21..30`), and 2025 dates for 2024-only P1.2A symbols (`2317`, `1563`, `2888`). |
| **WARNING** | `security_master` | `missing_listing_date` | 2 | Delisted TWSE symbols `1701` & `2888` omit `listing_date` in official delisted table (preserved as `None`). |

---

## 3. Automated Test & Lint Results

| Check | Result | Summary |
|---|---|---|
| `uv sync --offline` | **PASS** | 27 packages resolved, 25 checked |
| `uv run pytest -v` | **PASS** | **142 passed, 1 skipped** (`--run-live` opt-in), 0 failed |
| `uv run pytest tests/audit -v` | **PASS** | **32 / 32 passed** (unmodified independent audit suite) |
| `uv run ruff check .` | **PASS** | All checks passed (0 errors) |
| `uv run ruff format --check .` | **PASS** | 54 files already formatted |
