# Phase 1.2A Real Market Data Validation Report

- **Validation Date**: 2026-12-21
- **Command Executed**: `uv run twquant validate-data --start 2024-01-01 --end 2024-12-31`
- **Calendar Reference**: Official TWSE `FMTQIK` 2024 calendar (`366` calendar days, `242` trading days, `20` weekday closures including all 5 typhoon closures: `2024-07-24`, `2024-07-25`, `2024-10-02`, `2024-10-03`, `2024-10-31`)

---

## 1. Raw Validation Output Summary

`Validation passed=False errors=1 warnings=3 datasets=3`

| Severity | Dataset | Check | Affected Rows | Sample Keys | Root Cause & Engineering Disposition |
|---|---|---|---:|---|---|
| **ERROR** | `daily_prices` | `ohlc_sanity` | 18 | `2024-01-18:1563`, `2024-01-23:1563`, `2024-01-24:1563`, `2024-01-30:1563`, `2024-02-01:1563` | **Real vendor anomaly (pre-IPO Emerging Market bars)**: ALL 18 violations belong strictly to `1563` between `2024-01-18` and `2024-05-02` — BEFORE `1563`'s official TWSE IPO date (`2024-05-13`). FinMind's `TaiwanStockPrice` blends Emerging Stock Market (興櫃) records where reported `open` / reference price can fall outside intraday `[min, max]` (e.g. `2024-01-18`: `open=73.57, high=73.4, low=71.1, close=72.5`). **Post-IPO listed rows (`date >= listing_date`) across ALL 7 symbols have 0 OHLC errors (0 / 1,521 rows).** Intentionally NOT silently modified or deleted so raw evidence remains auditable; P2 `UniverseFilter` / P1.2B pre-IPO exclusion policy will filter `date < listing_date`. |
| **WARNING** | `daily_prices` | `pre_ipo_observation` | 83 | `2024-01-02:1563` .. `2024-05-10:1563` | FinMind returned 83 Emerging Market rows for `1563` prior to its official TWSE `listing_date=2024-05-13`. Detected accurately via official TWSE `t187ap03_L` `listing_date`. |
| **WARNING** | `daily_prices` | `missing_symbol_trading_days` | 8 | `2024-08-21:1701` .. `2024-08-30:1701` | `1701` (中化) stopped trading after `2024-08-20` for share conversion into `3716` (中化控股) prior to formal delisting on `2024-09-02`. Properly surfaced as 8 missing active-period trading observations without fabricating rows or silently marking them suspended. |
| **WARNING** | `security_master` | `missing_listing_date` | 2 | `1701`, `2888` | Official TWSE delisted endpoint `suspendListingCsvAndHtml` provides `DelistingDate` (`2024-09-02` for `1701`, `2025-07-24` for `2888`) but omits original IPO `listing_date`. Honestly preserved as `None` (zero fabrication) and surfaced via validator diagnostics. |

---

## 2. Passed Checks Across Real 2024 Data

- **Primary key uniqueness (`(date, symbol)`)**: PASS (0 duplicates across 1,604 rows)
- **Valid market dates (`non_trading_day_records`)**: PASS (0 observations on weekends, holidays, or 2024 typhoon closure days)
- **Full-market calendar coverage (`historical_trading_day_gaps`)**: PASS (0 missing market trading days across all 242 sessions of 2024)
- **Volume/turnover units & VWAP consistency (`volume_turnover_unit_mismatch`)**: PASS (0 unit mismatches across all 1,604 rows)
- **Finite numeric values (`non_finite_values`)**: PASS (0 `±Inf` values)
- **Post-delisting boundary (`post_delisting_observation`)**: PASS (0 rows on or after `1701` delisting `2024-09-02`)
- **Halted bar consistency (`halted_nonzero_volume`)**: PASS (`2888` on `2024-08-22` has `volume=0`, `turnover=0.0`, `open/high/low/close=NaN`, `trading_status="UNKNOWN"`)
- **Symbol leading zeros (`symbol_leading_zero_type`)**: PASS (`"0050"` preserved as string throughout Parquet & DuckDB)
- **PIT `available_at` timezone & non-null checks**: PASS (100% tz-aware `Asia/Taipei`)

---

## 3. Point-in-Time Inspection Verification (`uv run twquant inspect`)

1. **`2330` at `2024-06-28T18:00:00+08:00` (`lookback=20`)**: Returned exact 20 market sessions (`2024-05-31`..`2024-06-28`, excluding Dragon Boat Festival `2024-06-10`), `available_at=2024-06-28T13:30:00+08:00`, `listing_date=1994-09-05`.
2. **`1701` at `2024-06-28T18:00:00+08:00` (`lookback=5`)**: Retained as active historical member with future `delisting_date=2024-09-02` **masked to `None`** (anti-survivorship + anti-lookahead).
3. **`1701` at `2024-09-02T18:00:00+08:00` (`lookback=5`)**: Excluded from active `security_master` (`<not active at as_of>`), `rows_for_symbol=0`.
4. **`2888` at `2024-08-23T18:00:00+08:00` (`lookback=5`)**: Retained as active in 2024 with future 2025 `delisting_date=2025-07-24` masked to `None`; `2024-08-22` merger halt accurately displays `NaN` OHLC, `volume=0`, `turnover=0.0`, `trading_status=UNKNOWN` (never `0.0` close).
