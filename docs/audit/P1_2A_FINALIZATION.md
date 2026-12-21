# Phase 1.2A Finalization Report

- **Completion Date**: 2026-12-21
- **Scope**: Pre-listing market data isolation, three-layer validation status design, historical `security_master` & evidence-based listing age bounds, 6-state `trading_status` & confirmed suspension handling, official TPEx `6488` volume/turnover reconciliation, and independent regression tests.
- **Original Audit Evidence Preserved**: `docs/audit/P0_P1_AUDIT.md`, `docs/audit/DATA_INVENTORY.md`, `docs/audit/ISSUES.md`, and `tests/audit/*` remain unmodified.

---

## 1. Root Causes

### 1.1 Pre-Listing Market Data & `1563` OHLC Anomalies
- **Observed Defect**: Initial Phase 1.2A validation reported `daily_prices: FAIL` with 18 `ohlc_sanity` errors and 83 `pre_ipo_observation` warnings on `1563` (巧新), while all 1,521 post-IPO listed observations across all 7 symbols had 0 OHLC errors.
- **Root Cause**:
  1. FinMind's `TaiwanStockPrice` endpoint merges historical pre-TWSE-listing records (`2024-01-02..2024-05-10`, 83 rows) with post-TWSE-listing records (`2024-05-13..2024-12-31`, 159 rows) under the same `stock_id="1563"` without a per-row historical `market` column.
  2. On Taiwan's Emerging Stock Market (興櫃), TPEx publishes the prior trading day's weighted average price (`前日均價`) rather than a call-auction opening price. FinMind mapped prior-day VWAP into `open` (verified mathematically: e.g., on `2024-01-17`, `159,421,529 / 2,167,056 = 73.57`, which equals `2024-01-18` `open = 73.57 > high = 73.4`).
  3. Previously, `PROCESSED` `daily_prices` lacked historical market classification (`market`, `research_eligible`, `exclusion_reason`, `quarantine_reason`), `PointInTimeDataLoader` / `MarketDataView` did not isolate out-of-scope pre-listing records from factor windows, and `DataValidator` treated out-of-scope pre-listing OHLC anomalies identically to listed-market OHLC corruption.

### 1.2 Validation Status Conflation
- **Root Cause**: `DataValidator` previously exposed only a single boolean `passed` and binary `PASS`/`WARN`/`FAIL` without separating raw integrity, normalized validity, and research eligibility. Anomalies in out-of-scope pre-listing data caused `daily_prices` to report `FAIL` even though 100% of listed TWSE/TPEx rows (`1,521 / 1,521`) had zero OHLC errors.

### 1.3 Missing Programmatic `listing_date` for `1701` and `2888`
- **Root Cause**: Official TWSE OpenAPI active-issuer endpoint `t187ap03_L` removes delisted companies, and public-company endpoint `t187ap03_P` also omits delisted `1701` and `2888`. Official TWSE delisted endpoint `suspendListingCsvAndHtml` provides authoritative `DelistingDate` (`1701`: `113/09/02` -> `2024-09-02`; `2888`: `114/07/24` -> `2025-07-24`) but omits original IPO `listing_date`.

### 1.4 Trading Status & Suspension Verification (`1701`, `2888`)
- **Root Cause**: Neither TWSE OpenAPI nor FinMind free tier provides a structured historical suspension/cessation JSON archive covering 2024. Consequently:
  - `1701` (中化) ceased trading during `2024-08-21..2024-09-01` (8 trading days absent from both FinMind and TWSE `STOCK_DAY`) for share conversion into `3716` (中化控股) prior to delisting on `2024-09-02`.
  - `2888` (新光金) underwent a TWSE-approved full-day trading halt on `2024-08-22` (Taishin–Shin Kong merger material announcement); TWSE `STOCK_DAY` emits `'--'` for OHLC and `0` volume/turnover, while FinMind emits `0.0` for OHLC and `0` volume/turnover (normalized to `NaN` OHLC + `0` volume/turnover).
  - Without an ingested confirmed `trading_halts` dataset, missing rows or zero-volume `NaN` bars must NOT be silently inferred as `SUSPENDED`.

### 1.5 TPEx `6488` Volume & Turnover Discrepancies
- **Root Cause**: Initial cross-check compared FinMind `TaiwanStockPrice` against TPEx's per-stock endpoint `afterTrading/tradingStock` (`成交仟股` / `成交仟元`). Live verification against official TPEx endpoints proved two exact causes:
  1. Official TPEx `tradingStock` JSON metadata explicitly states in `notes`: **`"以上資料不含上櫃股票鉅額交易"`** (excludes TPEx block trades) and rounds units to thousands (`成交仟股`, `成交仟元`).
  2. Official TPEx daily market-wide quote endpoint **`afterTrading/dailyQuotes`** (`https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes?date=YYYY/MM/DD&response=json`) reports exact total-market **`成交股數`** (shares) and **`成交金額(元)`** (TWD), matching FinMind **10/10 = 100% to the single share and single TWD (`diff = 0`)**.

---

## 2. Implementation Changes

All changes are general-purpose and rule-driven (zero hardcoded symbols or dates):

| File | Summary of Changes |
|---|---|
| `src/twquant/data/schemas.py` | Added `DEFAULT_RESEARCH_MARKETS = ("TWSE", "TPEX")`; aligned `TradingStatus` to exact 6 states (`TRADING`, `SUSPENDED`, `NO_TRADE`, `NOT_LISTED`, `DELISTED`, `UNKNOWN`); added `ListingAgeEligibility` (`KNOWN_ELIGIBLE`, `KNOWN_INELIGIBLE`, `UNKNOWN`), `ListingAgeAssessment`, and `assess_listing_age_eligibility(...)`; added `DatasetName.TRADING_HALTS`; extended `DAILY_PRICES` schema with `market`, `exclusion_reason`, `quarantine_reason`, `research_eligible`. |
| `src/twquant/data/sync.py` | Implemented `classify_daily_prices_eligibility(prices_df, security_master, *, trading_halts=None, research_markets=DEFAULT_RESEARCH_MARKETS)`: supports multi-row historical market transitions; classifies unverified pre-listing rows as `market="UNKNOWN"`, `research_eligible=False`, `exclusion_reason="pre_listing_unverified_market"`, `trading_status="NOT_LISTED"` (never assumes `EMERGING` without supporting evidence); flags pre-listing OHLC anomalies via `quarantine_reason="pre_listing_ohlc_anomaly"` while preserving raw OHLC verbatim; upgrades zero-volume/NaN bars to `SUSPENDED` ONLY when backed by confirmed `trading_halts`. Wired into `DataSyncPipeline._prepare_processed(DAILY_PRICES)`. |
| `src/twquant/domain.py` | Added `research_markets: tuple[str, ...] = DEFAULT_RESEARCH_MARKETS` and `_validate_research_scope_prices()` to `MarketDataView`, rejecting any `research_eligible == False` or out-of-scope `market` observation at domain construction (not deferred to `UniverseFilter`). |
| `src/twquant/data/loader.py` | Added `research_markets` to `PointInTimeDataLoader`; enforced `research_eligible = TRUE` and `UPPER(market) IN (...)` in `_query_dated_pit_table(..., enforce_research_scope=True)` and `snapshot()` so out-of-scope history never enters lookback windows or snapshots (while remaining backward-compatible with legacy schemas lacking those columns). |
| `src/twquant/data/validator.py` | Added `ValidationStatus` (`PASS`, `WARN`, `FAIL`, `NOT_VERIFIED`) and three-layer `DatasetCoverageSummary` (`raw_row_count`, `row_count`, `eligible_row_count`, `excluded_row_count`, `quarantined_row_count`, `error_count`, `warning_count`, `status`, `research_ready`). Split OHLC checks into `ohlc_sanity` (`ERROR`, blocks readiness) for research-eligible rows vs `excluded_out_of_scope_ohlc_anomaly` (`WARNING`, visible diagnostic) for excluded historical rows. Supported multi-row `security_master` market transitions and `trading_halts` distinction (`confirmed_suspension_no_bar` `INFO` vs unconfirmed `missing_symbol_trading_days` `WARNING`). |
| `src/twquant/data/providers.py` | Updated `_classify_bar_status()` to emit `TradingStatus.NO_TRADE` for valid zero-volume bars and `TradingStatus.UNKNOWN` for unconfirmed zero-volume `NaN` bars. Added `TPExProvider.fetch_daily_quotes(trading_day, symbols)` querying official TPEx `afterTrading/dailyQuotes` for canonical exact shares & TWD. |
| `src/twquant/cli.py` | Upgraded `twquant inventory` and `twquant validate-data` to display `RAW`, `PROC`, `ELIG`, `EXCL`, `QUAR`, `ERR`, `WARN`, `STATUS`, and `READY` consistently. |
| `src/twquant/data/__init__.py` | Exported new enums, helpers, and classification functions. |
| `tests/unit/test_p1_2a_finalization.py` | Added 9 independent regression tests covering all Section 6 requirements. |

---

## 3. Before / After Inventory (`uv run twquant inventory`)

### Before Finalization
```text
DATASET            PROVIDER              SYMBOLS    ROWS DATE_RANGE                   SIZE STATUS
--------------------------------------------------------------------------------------------------
daily_prices       finmind                     7    1604 2024-01-02..2024-12-31   133.9 KB FAIL
security_master    twse_tpex_official          7       7 N/A                       14.9 KB WARN
trading_calendar   twse                        0     366 2024-01-01..2024-12-31    11.3 KB PASS
```

### After Finalization
```text
DATASET            PROVIDER              RAW   PROC   ELIG  EXCL  QUAR  ERR WARN DATE_RANGE                   SIZE STATUS       READY
-------------------------------------------------------------------------------------------------------------------------------------
daily_prices       finmind              1604   1604   1521    83    18    0    3 2024-01-02..2024-12-31   121.7 KB WARN         YES
security_master    twse_tpex_official      7      7      7     0     0    0    1 N/A                       14.9 KB WARN         YES
trading_calendar   twse                  366    366    366     0     0    0    0 2024-01-01..2024-12-31    11.3 KB PASS         YES

Overall status=WARN research_ready=True errors=0 warnings=4
```

---

## 4. Before / After Validation Results (`uv run twquant validate-data --start 2024-01-01 --end 2024-12-31`)

### Before Finalization
- `Validation passed=False errors=1 warnings=3 datasets=3`
- `[ERROR] daily_prices.ohlc_sanity (rows=18)` — mixed out-of-scope pre-listing `1563` anomalies with listed data
- `[WARNING] daily_prices.pre_ipo_observation (rows=83)`
- `[WARNING] daily_prices.missing_symbol_trading_days (rows=8)`
- `[WARNING] security_master.missing_listing_date (rows=2)`

### After Finalization
```text
Validation passed=True status=WARN research_ready=True errors=0 warnings=4 datasets=3
  [SUMMARY] daily_prices: status=WARN ready=True raw=1604 processed=1604 eligible=1521 excluded=83 quarantined=18 errors=0 warnings=3
  [SUMMARY] security_master: status=WARN ready=True raw=7 processed=7 eligible=7 excluded=0 quarantined=0 errors=0 warnings=1
  [SUMMARY] trading_calendar: status=PASS ready=True raw=366 processed=366 eligible=366 excluded=0 quarantined=0 errors=0 warnings=0
  [WARNING] daily_prices.excluded_out_of_scope_ohlc_anomaly (rows=18): Excluded out-of-research-scope historical rows contain OHLC anomalies (quarantined and blocked from MarketDataView) samples=['2024-01-18:1563', '2024-01-23:1563', '2024-01-24:1563', '2024-01-30:1563', '2024-02-01:1563']
  [WARNING] daily_prices.pre_ipo_observation (rows=83): Found daily_prices rows prior to official listing_date (excluded from TWSE/TPEx research scope; preserved in raw/processed) samples=['2024-01-02:1563', '2024-01-03:1563', '2024-01-04:1563', '2024-01-05:1563', '2024-01-08:1563']
  [WARNING] daily_prices.missing_symbol_trading_days (rows=8): Found 8 unconfirmed symbol-date missing observation(s) within active listing bounds (not silently treated as suspended) samples=['2024-08-21:1701', '2024-08-22:1701', '2024-08-23:1701', '2024-08-26:1701', '2024-08-27:1701']
  [WARNING] security_master.missing_listing_date (rows=2): security_master contains rows with unavailable listing_date (not fabricated; use evidence-based minimum listing age lower bounds) samples=['1701', '2888']
```

### Validation Status Aggregation Semantics
- **`FAIL` (`research_ready=False`)**: Any `ERROR` in research-eligible data (including any eligible OHLC violation, non-finite price, unit mismatch, post-delisting row, duplicate key, or missing required dataset).
- **`NOT_VERIFIED` (`research_ready=False`)**: Empty dataset (`row_count == 0`) or no eligible observations to verify.
- **`WARN` (`research_ready=True`)**: Zero `ERROR`s in research-eligible data, but one or more `WARNING` diagnostics remain visible (excluded out-of-scope anomalies, unconfirmed missing trading days, unknown historical `listing_date`).
- **`PASS` (`research_ready=True`)**: Zero `ERROR`s, zero `WARNING`s, and non-empty verified coverage.

---

## 5. Raw vs Research-Eligible Record Reconciliation

All 1,604 raw records are preserved verbatim in both `StorageTier.RAW` and `StorageTier.PROCESSED` (zero deletions, zero silent OHLC edits):

| Symbol | Raw Rows | Processed Rows | Research-Eligible (`TWSE`/`TPEX`) | Excluded (Out-of-Scope) | Quarantined (Subset of Excluded) | Market Classification | Trading Status Breakdown |
|---|---:|---:|---:|---:|---:|---|---|
| `0050` | 242 | 242 | 242 | 0 | 0 | `TWSE` (242) | `TRADING` (242) |
| `1563` | 242 | 242 | 159 | 83 | 18 | `TWSE` (159), `UNKNOWN` (83) | `TRADING` (159), `NOT_LISTED` (83) |
| `1701` | 152 | 152 | 152 | 0 | 0 | `TWSE` (152) | `TRADING` (152); 8 missing days (`08-21..08-30`) unconfirmed |
| `2317` | 242 | 242 | 242 | 0 | 0 | `TWSE` (242) | `TRADING` (242) |
| `2330` | 242 | 242 | 242 | 0 | 0 | `TWSE` (242) | `TRADING` (242) |
| `2888` | 242 | 242 | 242 | 0 | 0 | `TWSE` (242) | `TRADING` (241), `UNKNOWN` (1 on `2024-08-22`, `NaN` OHLC / `0` vol) |
| `6488` | 242 | 242 | 242 | 0 | 0 | `TPEX` (242) | `TRADING` (242) |
| **Total** | **1,604** | **1,604** | **1,521** | **83** | **18** | `TWSE` 1,279 / `TPEX` 242 / `UNKNOWN` 83 | **Reconciles: `1,521 + 83 = 1,604`** |

**Live CLI Lookback Isolation Proof (`1563`)**:
- `uv run twquant inspect --symbol 1563 --as-of 2024-05-24T18:00:00+08:00 --lookback 61` -> `market_sessions_in_view=61`, `rows_for_symbol=10` (strictly `2024-05-13..2024-05-24`; zero pre-listing leakage despite 83 earlier 2024 rows in storage).
- `uv run twquant inspect --symbol 1563 --as-of 2024-06-28T18:00:00+08:00 --lookback 61` -> `market_sessions_in_view=61`, `rows_for_symbol=34` (strictly `2024-05-13..2024-06-28`).

---

## 6. Official Source Evidence

### 6.1 TPEx `6488` Numerical Volume & Turnover Reconciliation (All 10 Sampled Dates)

Verified live against two independent official TPEx endpoints:
- **Official TPEx `dailyQuotes`** (total market, exact shares & exact TWD): `https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes?date=YYYY/MM/DD&response=json`
- **Official TPEx `tradingStock`** (excludes block trades per official JSON `notes: "以上資料不含上櫃股票鉅額交易"`; rounded to `成交仟股` / `成交仟元`): `https://www.tpex.org.tw/www/zh-tw/afterTrading/tradingStock?code=6488&date=YYYY/MM/01&response=json`

| Date | FinMind Vol (shares) | TPEx `dailyQuotes` Vol (shares) | Diff vs `dailyQuotes` | TPEx `tradingStock` Vol (shares) | Abs Diff vs `tradingStock` | Rel Diff vs `tradingStock` | FinMind Turnover (TWD) | TPEx `dailyQuotes` Turnover (TWD) | Diff vs `dailyQuotes` | TPEx `tradingStock` Turnover (TWD) | Abs Diff vs `tradingStock` | Rel Diff vs `tradingStock` | Confirmed Explanation & Verification Status |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| **`2024-03-07`** | 4,106,759 | **4,106,759** | **0** | 3,671,000 | +435,759 | +11.87% | 2,433,409,981 | **2,433,409,981** | **0** | 2,182,274,000 | +251,135,981 | +11.51% | **VERIFIED**: 100% exact match with TPEx `dailyQuotes`; `tradingStock` excludes block trades (`不含上櫃股票鉅額交易`) + thousand-unit rounding |
| `2024-05-07` | 2,231,927 | **2,231,927** | **0** | 2,232,000 | -73 | -0.003% | 1,171,676,452 | **1,171,676,452** | **0** | 1,171,676,000 | +452 | +0.00004% | **VERIFIED**: 100% exact match with TPEx `dailyQuotes`; `tradingStock` thousand-unit rounding (`仟股`/`仟元`) |
| **`2024-05-10`** | 1,501,271 | **1,501,271** | **0** | 1,466,000 | +35,271 | +2.41% | 766,852,447 | **766,852,447** | **0** | 749,020,000 | +17,832,447 | +2.38% | **VERIFIED**: 100% exact match with TPEx `dailyQuotes`; `tradingStock` excludes block trades + thousand-unit rounding |
| `2024-05-21` | 1,051,107 | **1,051,107** | **0** | 1,051,000 | +107 | +0.010% | 542,724,538 | **542,724,538** | **0** | 542,725,000 | -462 | -0.00009% | **VERIFIED**: 100% exact match with TPEx `dailyQuotes`; `tradingStock` thousand-unit rounding |
| `2024-05-23` | 791,147 | **791,147** | **0** | 791,000 | +147 | +0.019% | 410,499,683 | **410,499,683** | **0** | 410,500,000 | -317 | -0.00008% | **VERIFIED**: 100% exact match with TPEx `dailyQuotes`; `tradingStock` thousand-unit rounding |
| `2024-05-24` | 1,347,236 | **1,347,236** | **0** | 1,347,000 | +236 | +0.018% | 701,477,269 | **701,477,269** | **0** | 701,477,000 | +269 | +0.00004% | **VERIFIED**: 100% exact match with TPEx `dailyQuotes`; `tradingStock` thousand-unit rounding |
| **`2024-05-27`** | 1,183,969 | **1,183,969** | **0** | 962,000 | +221,969 | +23.07% | 623,290,656 | **623,290,656** | **0** | 505,964,000 | +117,326,656 | +23.19% | **VERIFIED**: 100% exact match with TPEx `dailyQuotes`; `tradingStock` excludes block trades + thousand-unit rounding |
| `2024-05-30` | 1,212,382 | **1,212,382** | **0** | 1,212,000 | +382 | +0.032% | 632,464,745 | **632,464,745** | **0** | 632,465,000 | -255 | -0.00004% | **VERIFIED**: 100% exact match with TPEx `dailyQuotes`; `tradingStock` thousand-unit rounding |
| `2024-12-09` | 1,629,362 | **1,629,362** | **0** | 1,629,000 | +362 | +0.022% | 682,685,863 | **682,685,863** | **0** | 682,686,000 | -137 | -0.00002% | **VERIFIED**: 100% exact match with TPEx `dailyQuotes`; `tradingStock` thousand-unit rounding |
| **`2024-12-12`** | 1,366,352 | **1,366,352** | **0** | 1,332,000 | +34,352 | +2.58% | 555,159,405 | **555,159,405** | **0** | 541,355,000 | +13,804,405 | +2.55% | **VERIFIED**: 100% exact match with TPEx `dailyQuotes`; `tradingStock` excludes block trades + thousand-unit rounding |

**Canonical TWQuant Volume & Turnover Semantics**:
- **Volume (`volume`, `int`)**: Exact total-market daily traded shares (`成交股數`, including regular, odd-lot, after-hours fixed-price, and block trades) per TWSE `STOCK_DAY` and TPEx `afterTrading/dailyQuotes` (matching FinMind `TaiwanStockPrice` **70/70 = 100%** across both TWSE and TPEx).
- **Turnover (`turnover`, `float`)**: Exact total-market daily traded value in TWD (`成交金額(元)`).
- **Unsupported Microstructure Scope**: Because public TPEx JSON endpoints for itemized historical block-trade tickets (`/www/zh-tw/block/*`) are not publicly available (HTTP 404/empty), **regular-session-only liquidity filtering** (excluding block trades) and **intraday odd-lot microstructure studies** are explicitly **unsupported** in V0.1.

### 6.2 `1701` and `2888` Authoritative Record Checks
- **TWSE `suspendListingCsvAndHtml`**: Confirmed `1701` (`DelistingDate: 113/09/02` = `2024-09-02`) and `2888` (`DelistingDate: 114/07/24` = `2025-07-24`); field `listing_date` is absent.
- **TWSE OpenAPI `t187ap03_L` & `t187ap03_P`**: Verified live that neither `1701` nor `2888` appears in active listed or public-company OpenAPI tables. Secondary public records confirm `1701` trading ceased `2024-08-21` for share conversion to `3716` (last trade `2024-08-20`), and `2888` originally listed `2002-02-19` and halted `2024-08-22` (TWSE-approved material announcement for Taishin–Shin Kong merger). Per policy, unverified secondary dates are NOT injected into `security_master`; `listing_date` remains `None` and is handled via evidence-based minimum listing age lower bounds (`assess_listing_age_eligibility`).

---

## 7. Remaining Limitations & Survivorship Bias Disclosure

1. **Historical `listing_date` for Delisted TWSE Issuers (`1701`, `2888`)**: In our 2024 sample (7 symbols), `2 / 7` (`28.6%`) lack programmatic `listing_date`. In a short 1-year window (`2024`), `assess_listing_age_eligibility(..., min_listing_days=252)` classifies `1701` (`152` observed sessions) and `2888` (`242` observed sessions) as `UNKNOWN` rather than `KNOWN_ELIGIBLE`. Once multi-year history (`>= 252` prior trading sessions, e.g. 2015–2024 in Phase 1.2B) is ingested, long-listed delisted companies with `>= 252` observed eligible sessions automatically qualify as `KNOWN_ELIGIBLE` via evidence-based lower bounds without fabricating IPO dates. **Survivorship risk**: any downstream filter that drops `UNKNOWN` listing-age stocks on a short backfill window will under-represent delisted companies; Phase 2 `UniverseFilter` must explicitly configure and report `UNKNOWN` handling.
2. **Programmatic Historical Suspension Archive (`trading_halts`)**: Schema, sync classification, and validator hooks for `DatasetName.TRADING_HALTS` are implemented and unit-tested, but no free official TWSE/TPEx historical suspension JSON archive is ingested yet; hence `1701` (`08-21..08-30`) remains `missing_symbol_trading_days` (`WARNING`) and `2888` (`08-22`) remains `TradingStatus.UNKNOWN` (never silently inferred as `SUSPENDED`).
3. **Itemized TPEx Block-Trade Breakdown**: Total-market volume/turnover is reconciled 10/10 against TPEx `dailyQuotes`, but separate regular-only vs block-trade series remain unavailable via public JSON.
4. **Remaining Phase 1.2B Scope (`ISSUE-006`, `015`, `016`, `019`)**: Monthly revenue, quarterly balance sheet/income statements, corporate actions, daily valuations (`pe`/`pb`), forward `total_return_prices` builder (including `0050`), `limit_up`/`limit_down`, TPEx delisted archive, and multi-year 2015+ backfill remain pending for Phase 1.2B.

---

## 8. Full Verification Results

| Check Command | Result | Details |
|---|---|---|
| `uv sync --offline` | **PASS** | 27 packages resolved, 25 checked |
| `uv run pytest -v` | **PASS** | **126 passed, 1 skipped** (`tests/integration/test_live_market_data.py` opt-in `--run-live`), 0 failed |
| `uv run pytest tests/audit -v` | **PASS** | **32 / 32 passed**, 0 failed (no audit tests deleted, skipped, xfailed, or weakened) |
| `uv run ruff check .` | **PASS** | All checks passed (0 errors) |
| `uv run ruff format --check .` | **PASS** | 50 files already formatted |
| `uv run twquant inventory` | **PASS** | `Overall status=WARN research_ready=True errors=0 warnings=4` |
| `uv run twquant validate-data --start 2024-01-01 --end 2024-12-31` | **PASS** | `Validation passed=True status=WARN research_ready=True errors=0 warnings=4 datasets=3` |

---

## 9. Previous Audit Issue Resolution Matrix

| Issue ID | Scope in P1.2A + Finalization | Verification Evidence | Status |
|---|---|---|---|
| **ISSUE-011** | FinMind empty symbol list guard, safe volume/0.0 halt close parsing, fundamentals normalization | `tests/audit/test_data_correctness.py` + `tests/unit/test_p1_2a_pipeline_and_cli.py` | **FIXED** |
| **ISSUE-012** | TWSE error handling, TPEx `tradingStock` + canonical `dailyQuotes`, backoff & secret redaction | `tests/audit/test_data_correctness.py` + `tests/unit/test_p1_2a_finalization.py` | **FIXED** |
| **ISSUE-013** | Validator `±Inf`, VWAP unit checks, three-layer raw/processed/eligible readiness, IPO/delist & halt vs missing diagnostics | `tests/audit/test_data_correctness.py` + `tests/unit/test_p1_2a_finalization.py` | **FIXED** |
| **ISSUE-014** | Verbatim `RAW` tier preservation (no silent dedup/mutation), per-symbol watermarks, idempotent incremental updates | `tests/audit/test_data_correctness.py` + `tests/unit/test_p1_2a_finalization.py` | **FIXED** |
| **ISSUE-018** | Verified `DataSourceAssessment` (`vendor_available_datasets` vs `implemented_datasets`) + `DATA_SOURCES.md` | `tests/unit/test_p1_2a_pipeline_and_cli.py` | **FIXED** |
| **ISSUE-006** | Real 2024 `daily_prices`, official `trading_calendar`, official `security_master`, research-scope isolation, 70-sample two-source cross-check (100% matched vs TWSE `STOCK_DAY` & TPEx `dailyQuotes`) | Real `./data` verification + `P1_2A_FINALIZATION.md` | **PARTIALLY FIXED** *(P1.2B datasets & 2015+ backfill still pending)* |

---

## 10. Readiness Assessment

- **Phase 1.2A Finalization**: **COMPLETE** (zero critical correctness defects remain in daily price ingestion, historical market isolation, trading calendar, security master boundaries, or volume/turnover reconciliation).
- **Phase 1.2B Readiness**: **GO** — ready to proceed to monthly revenue, quarterly fundamentals, corporate actions, daily valuations (`pe`/`pb`), forward `total_return_prices`, TPEx delisted archive, and multi-year backfill.
- **Phase 2 Readiness**: **NO GO** — blocked until Phase 1.2B completes `ISSUE-006` remaining datasets.
