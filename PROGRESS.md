# TWQuant V0.1 Progress Tracker

本文件追蹤 TWQuant V0.1 各階段（P0～P6）的實作進度、驗收條件與已知阻塞項。

---

## Overall Status

| Phase | Scope | Status | Verification Summary |
|---|---|---|---|
| **P0** | Project skeleton, config, domain types, interfaces, logging, synthetic fixtures, unit tests, docs | **Completed (Repaired in P1.1)** | P0 domain/interface/fixture audit items (`ISSUE-002`, `003`, `007`, `008`, `017`) resolved |
| **P1** | Data Provider, Storage (Parquet/DuckDB), Trading Calendar, PIT Loader, Data Validation | **In Progress (P1.1, P1.2A, P1.2B, P1.2B.1, P1.2B.2 & P1.2B.3 Completed; P1.2C Pending)** | **Phase 1.2B Final Correctness Repairs Complete (Ready for Phase 1.2C)**. All 8 targeted final independent audit defects (`AUDIT-1.2B-FINAL-001` through `AUDIT-1.2B-FINAL-008`) resolved (`docs/audit/P1_2B_3_RESOLUTION.md`; `FINAL-009` P3 deferred per scope). Full offline suite: `221 passed, 1 skipped, 0 failed` (`134/134` unit tests, **`87/87`** independent audit tests = `32/32` P0–P1.2A + `33/33` original P1.2B + **`22/22`** final P1.2B audit including 2,500 independent chronological ledger scenarios). Local `./data` validated (`errors=0`, `raw_price=True`, `adjusted_price=True`, `total_return=True`, `valuation=True`). |
| **P2** | Universe Filter, Factor Engine, Single-Factor Analysis (IC, Quantiles, PIT isolation) | Pending | Not started |
| **P3** | Ranking Strategy, Portfolio Construction, Risk Limits | Pending | Not started |
| **P4** | Event-Driven Backtest Engine, Execution Simulator, Accounting, Golden Ledger & Anti-Lookahead Tests | Pending | Not started |
| **P5** | Performance Metrics, Benchmarks, Plotly HTML Report | Pending | Not started |
| **P6** | Real-Data End-to-End Verification, Reproducibility, Runtime/Memory Profiling, CLI & User Docs | Pending | Not started |

---

## Detailed Checklist

### Phase 0 (P0) — Foundation & Contracts
- [x] Specification review, contradiction & risk analysis (`ARCHITECTURE.md`)
- [x] `pyproject.toml`, `uv.lock`, `.gitignore` with `src/twquant` layout
- [x] `configs/default.yaml` matching SPEC Section 5
- [x] `src/twquant/config.py` — Pydantic v2 strict models & YAML loader
- [x] `src/twquant/domain.py` — Typed domain containers & Asia/Taipei time invariants
- [x] `src/twquant/interfaces.py` — Protocol contracts for Section 4 boundaries
- [x] `src/twquant/logging.py` — Standard logging infrastructure
- [x] `tests/fixtures/synthetic_market.py` — Deterministic synthetic market fixture (halt, gap, dividend, delayed announcement)
- [x] `tests/unit/` — Offline unit tests (config, domain, interfaces, logging, fixtures, imports)
- [x] `README.md` with verified `uv` commands
- [x] Verification: `uv sync`, `load_config`, `pytest -q`, `ruff check .`, `ruff format --check .`

### Phase 1 (P1) — Data Layer & PIT Validation *(In Progress — NOT yet GO for Phase 2)*

#### Phase 1.1 — Data Correctness & Interface Repair (**Completed**)
See [docs/audit/P1_1_RESOLUTION.md](docs/audit/P1_1_RESOLUTION.md) for full issue-by-issue verification against the independent audit ([P0_P1_AUDIT.md](docs/audit/P0_P1_AUDIT.md)).
- [x] `ISSUE-001`: Mask future `delisting_date` unless backed by explicit announcement timestamp `<= as_of`; enforce effective delisting cutoff
- [x] `ISSUE-002`: Strengthen `MarketDataView` validation (`security_master`, intraday pre-close guard, `valuations`, O(1) Copy-on-Write DataFrame mutation safety)
- [x] `ISSUE-003`: Strengthen `MarketSnapshot` validation of `bars` (`date`, `available_at`, intraday guard, `listing_date`, `delisting_date`, CoW mutation safety)
- [x] `ISSUE-004`: Enforce strict `Asia/Taipei` timezone contract in `normalize_timestamp_series()` (reject naive timestamps, eliminate +8h UTC shift)
- [x] `ISSUE-005`: Fix `FinMindProvider._parse_security_master()` (no fabricated `listing_date`, accurate ETF/preferred/warrant/DR/unknown classification, preserve leading zeros, diagnostics for unknown metadata)
- [x] `ISSUE-007`: Repair `UniverseFilter.apply(view: MarketDataView)` interface contract (supports 20-day avg turnover, 252-day listing age, latest close, historical listing status without DB I/O)
- [x] `ISSUE-008`: Expose PIT `valuations` in `MarketDataView` and `PointInTimeDataLoader.view()`
- [x] `ISSUE-009`: Align `available_at` across Schema/Validator/Storage/Loader and compute `view.available_at` across all included datasets
- [x] `ISSUE-010`: Fix `lookback_days=N` market-session semantics across after-close, pre-close/intraday, weekends, holidays, insufficient history, and stock suspensions
- [x] `ISSUE-017`: Fix `tests/fixtures/synthetic_market.py` `security_master` schema conformance & PIT `build_view()`

#### Phase 1.2A — Real Market Data Integration (**Completed**)
See [docs/data/DATA_SOURCES.md](docs/data/DATA_SOURCES.md), [docs/data/DATA_PIPELINE.md](docs/data/DATA_PIPELINE.md), [docs/audit/P1_2A_REAL_DATA_INVENTORY.md](docs/audit/P1_2A_REAL_DATA_INVENTORY.md), [docs/audit/P1_2A_VALIDATION.md](docs/audit/P1_2A_VALIDATION.md), and [docs/audit/P1_2A_CROSS_CHECK.md](docs/audit/P1_2A_CROSS_CHECK.md).
- [x] `ISSUE-011`: Fix `FinMindProvider.fetch(symbols=[])` zero-HTTP guard, safe volume parsing, FinMind 0.0 halt close -> `NaN`, and `_parse_fundamentals` normalization
- [x] `ISSUE-012`: Fix `TWSEProvider` error status handling, modernize `TPExProvider` to `tradingStock` with throttling & error checks, add `UrllibHttpClient` exponential backoff & secret redaction
- [x] `ISSUE-013`: Harden `DataValidator` (`±Inf` prices, VWAP turnover/volume unit check, halted consistency, IPO/delisting boundaries, per-symbol missing trading days, `security_master`/`corporate_actions`/`valuations` checks)
- [x] `ISSUE-014`: Preserve verbatim provider payloads in `StorageTier.RAW` (`write_raw_snapshot`), implement per-symbol `_watermarks.json`, watermark-driven `update_dataset()`, and batch checkpoints
- [x] `ISSUE-018`: Split `DataSourceAssessment` into `vendor_available_datasets` vs `implemented_datasets` with verified live URLs & endpoints
- [x] `ISSUE-006` *(Phase 1.2A portion only — NOT fully resolved)*: Implemented official TWSE `FMTQIK` trading calendar (capturing all 2024 typhoon closures), official TWSE/TPEx security master + TWSE delisted table, Typer CLI (`download`, `update`, `inventory`, `validate-data`, `inspect`), downloaded 2024 representative real dataset (7 symbols: `2330`, `2317`, `0050`, `6488`, `1563`, `2888`, `1701`), and executed independent 70-sample two-source TWSE/TPEx cross-check (70/70 OHLC exact match; 60/60 TWSE volume/turnover exact match; TPEx `6488` rounding & block-trade scope documented)

#### Phase 1.2A Finalization — Market Isolation, Readiness & Reconciliation (**Completed**)
See [docs/audit/P1_2A_FINALIZATION.md](docs/audit/P1_2A_FINALIZATION.md) for root causes, before/after inventory & validation, raw vs eligible reconciliation, official TPEx `dailyQuotes` reconciliation, and full test results.
- [x] Pre-listing & historical market isolation (`classify_daily_prices_eligibility`, multi-row market transitions, `PointInTimeDataLoader` + `MarketDataView` research-scope enforcement; zero hardcoded symbols/dates; 1,604 raw preserved verbatim = 1,521 eligible + 83 excluded / 18 quarantined)
- [x] Three-layer validation status & inventory reporting (`ValidationStatus`: `PASS`/`WARN`/`FAIL`/`NOT_VERIFIED`; separate `raw`/`processed`/`eligible`/`excluded`/`quarantined`/`errors`/`warnings`/`research_ready`; eligible OHLC errors continue to fail readiness)
- [x] Unknown `listing_date` preservation (`1701`, `2888`) & evidence-based listing age lower bounds (`assess_listing_age_eligibility`: `KNOWN_ELIGIBLE` / `KNOWN_INELIGIBLE` / `UNKNOWN`)
- [x] 6-state `TradingStatus` (`TRADING`, `SUSPENDED`, `NO_TRADE`, `NOT_LISTED`, `DELISTED`, `UNKNOWN`) and confirmed `trading_halts` vs unconfirmed missing bars (zero synthetic OHLC)
- [x] TPEx `6488` numerical reconciliation against official TPEx `dailyQuotes` (10/10 exact single-share / single-TWD match; `tradingStock` block-trade exclusion & thousand-unit rounding proved from official JSON metadata; canonical total-market volume/turnover defined)
- [x] 9 independent regression tests in `tests/unit/test_p1_2a_finalization.py` (including mandatory 10-eligible + 65-out-of-scope `lookback_days=61` isolation test)

#### Phase 1.2B — Corporate Actions, Adjusted Prices, Total Return Index & Daily Valuations (**Completed**)
See [docs/data/CORPORATE_ACTIONS.md](docs/data/CORPORATE_ACTIONS.md), [docs/data/PRICE_ADJUSTMENT.md](docs/data/PRICE_ADJUSTMENT.md), [docs/audit/P1_2B_VALIDATION.md](docs/audit/P1_2B_VALIDATION.md), and [docs/audit/P1_2B_CROSS_CHECK.md](docs/audit/P1_2B_CROSS_CHECK.md).
- [x] Pure corporate action normalization, multi-provider deduplication, PIT revision resolution, and same-day event ordering (`src/twquant/data/corporate_actions.py`)
- [x] Pure forward split-adjusted prices & forward gross Total Return Index engine + incremental parity (`src/twquant/data/adjustments.py`)
- [x] FinMind (`TaiwanStockDividend`, `TaiwanStockSplitPrice`, `TaiwanStockCapitalReductionReferencePrice`, `TaiwanStockPER`), TWSE (`TWT49U`, `TWTAUU`, `BWIBBU`), and TPEx (`exDailyQ_result.php`, `peQryDate`) provider adapters
- [x] Explicit handling of unsupported / incomplete events (`3481` `CAPITAL_REDUCTION` `UNSUPPORTED_MISSING_TERMS` -> `UNSUPPORTED_CORPORATE_ACTION` `NaN`, blocking fake returns) and valuation status taxonomy (`VALID`, `ZERO`, `NEGATIVE`, `MISSING`, `INVALID_DENOMINATOR`, `NOT_APPLICABLE`)
- [x] CLI extensions (`inspect-actions`, `inspect-prices`, `inspect-valuations`, `build-total-return`, `download --include-actions --include-valuations --build-total-return`)
- [x] Golden reference tests (Cases A–G) + Phase 1.2B regression suite (`tests/unit/test_p1_2b_corporate_actions_and_valuations.py`) & independent 2024–2025 TWSE/TPEx cross-check (17/17 supported events `diff=0.00e+00`, 1/1 unsupported capital reduction blocked by design, 11/11 valuations exact match)

#### Phase 1.2B.1 — Data Integrity, PIT Correctness, Historical Market Resolution & Incremental Consistency (**Completed**)
See [docs/audit/P1_2B_1_RESOLUTION.md](docs/audit/P1_2B_1_RESOLUTION.md) and [docs/data/DATA_COVERAGE.md](docs/data/DATA_COVERAGE.md).
- [x] `AUDIT-1.2B-001`: Reusable dataset coverage engine (`src/twquant/data/coverage.py`, `_coverage.json`), `UNVERIFIED_CORPORATE_ACTIONS` derived gate, separated readiness flags (`raw_price_ready`, `adjusted_price_ready`, `total_return_ready`, `valuation_ready`), FinMind `RIGHTS_ISSUE` parsing, and full 9-symbol `./data` repair (`2317`/`1563`/`1701` exact TWSE `TWT49U` match; `2888` rights issue blocked)
- [x] `AUDIT-1.2B-002`: Authoritative PIT `total_return_prices` calculation path & dependency-versioned cache in `PointInTimeDataLoader.view()`; unconditional exclusion of `available_at=NaT` in `deduplicate_corporate_actions()`
- [x] `AUDIT-1.2B-003`: Shared historical market membership resolver (`src/twquant/data/market_membership.py`) applied identically across `daily_prices` and `valuations`, plus validator pre-IPO / post-delisting eligible valuation leak checks
- [x] `AUDIT-1.2B-005`: Rewritten `_find_earliest_dirty_index()` incremental invalidation covering price corrections, earlier out-of-order arrivals, missing interval backfills, same-revision content/provider overrides, coverage changes, and broken-state persistence across halts
- [x] `AUDIT-1.2B-006`: Unified physical primary key resolution `resolve_primary_keys()` (`("event_id", "revision", "source")`) across `schemas.py`, `storage.write()`, `storage.upsert_incremental()`, and `DataValidator`
- [x] `AUDIT-1.2B-008`: Strict research-scope enforcement across `view()`, `snapshot()`, `MarketDataView`, and `MarketSnapshot`, plus explicit migration helper `reclassify_dataset_market_eligibility()`
- [x] 11 independent regression tests in `tests/unit/test_p1_2b_1_integrity.py` (all 7 P1.2B.1 audit tests in `tests/audit/p1_2b` now passing)

#### Phase 1.2B.2 — Financial Calculation Correctness & Provider Semantics (**Completed**)
See [docs/audit/P1_2B_2_RESOLUTION.md](docs/audit/P1_2B_2_RESOLUTION.md) and [docs/audit/P1_2B_2_NUMERICAL_COMPARISON.md](docs/audit/P1_2B_2_NUMERICAL_COMPARISON.md).
- [x] `AUDIT-1.2B-004`: Separated `tr_open_entry` (window-independent post-ex open entry index, canonical `tr_open`) and `tr_open_exit` (cum-ex open exit index), plus authoritative `compute_open_to_open_holding_return()` strictly over `(entry_date, exit_date]` isolated from `MarketDataView` (Cases A–K verified)
- [x] `AUDIT-1.2B-007`: Replaced interval flattening with chronological day-by-day `compose_chronological_events()` scaling later cash dividends by prior splits across multi-day suspensions without fabricating intermediate reinvestment prices (Cases A–I & incremental/full parity verified)
- [x] `AUDIT-1.2B-009`: Separated cash/stock/rights ex-dates (removed `or cash_ex_raw` fallback), removed hardcoded `/10.0` par-value assumption using official TWSE/TPEx `par_value_twd` with historical `面額變更` ambiguity guard, and propagated unsupported `symbols=None` `CAPITAL_REDUCTION` into `DataCoverage` (`PARTIAL`)
- [x] `AUDIT-1.2B-010`: Extended `ValuationMetricStatus` to 7 states (`VALID`, `ZERO`, `NEGATIVE`, `MISSING`, `INVALID_DENOMINATOR`, `NOT_APPLICABLE`, `UNKNOWN`), normalized `pe == 0.0`/`pb == 0.0` to `INVALID_DENOMINATOR` across all providers, preserved `raw_pe`/`raw_pb`/`raw_dividend_yield`, and made `CorporateAction`/`PointInTimeDataLoader` safely handle preserved `INVALID` records
- [x] 1,200 deterministic randomized scenarios verified against independent 50-digit Decimal scalar reference (`max_rel < 8.22e-16`, `0` failed invariants) and **33/33** original Phase 1.2B audit tests passing

#### Phase 1.2B.3 — Final Targeted Correctness Repairs (**Completed**)
See [docs/audit/P1_2B_3_RESOLUTION.md](docs/audit/P1_2B_3_RESOLUTION.md) for root causes, minimal production changes, before/after results, and full test/CLI outputs.
- [x] `AUDIT-1.2B-FINAL-001`: Added `par_value_provenance` (`CURRENT_SNAPSHOT` / `HISTORICAL_VERIFIED` / `UNKNOWN`) to `SECURITY_MASTER` and TWSE/TPEx providers; blocked single-snapshot non-10 TWD par values from verifying historical stock dividends and ensured explicit `par_values` cannot bypass known `面額變更` par transitions
- [x] `AUDIT-1.2B-FINAL-002`: Enforced consistent `as_of` PIT cutoff (`date <= as_of.date()` and `available_at <= as_of`) on `daily_prices` inside `compute_open_to_open_holding_return()`
- [x] `AUDIT-1.2B-FINAL-003`: Added `CoverageAssessment.covers_interval(start_exclusive, end_inclusive)` verifying every calendar day (including holidays/suspensions) across `(prev_valid_date, row_date]` and `(entry_date, exit_date]`
- [x] `AUDIT-1.2B-FINAL-004`: Enforced strict corporate-action coverage & readiness across CLI (`download --build-total-return`, `build-total-return`), `DataSyncPipeline`, `PointInTimeDataLoader`, and `DataValidator` (never-fetched CA, `UNVERIFIED_CORPORATE_ACTIONS` rows, and 0-valid-row derived tables cannot report `total_return_ready=True`)
- [x] `AUDIT-1.2B-FINAL-005`: Fixed `_is_materialized_tr_pit_compatible()` to unconditionally validate `daily_prices_version`, `security_master_version`, `corporate_actions_version`, `corporate_actions_coverage_sha256`, `research_markets`, and late historical `daily_prices` rows even when `corporate_actions` is absent; added `force_new_version` to `storage.write()` so dependency-only metadata refreshes persist atomically
- [x] `AUDIT-1.2B-FINAL-006`: Updated `_find_earliest_dirty_index()` to detect new corporate actions on trailing suspended (`NaN` close) bars and `base_index` changes
- [x] `AUDIT-1.2B-FINAL-007`: Added deterministic `(source, source_event_id)` tie-breaking to `deduplicate_corporate_actions()` guaranteeing permutation invariance plus `WARNING` logs on material conflicts between equally authoritative sources
- [x] `AUDIT-1.2B-FINAL-008`: Replaced `upsert_incremental()` with atomic `storage.write()` in `build_total_return_prices()` so full rebuilds remove obsolete/reclassified rows (including empty rebuilds) while optional `symbols=[...]` partial rebuilds preserve out-of-scope symbols without touching `StorageTier.RAW`
- [x] 8 focused regression unit tests in `tests/unit/test_p1_2b_3_repairs.py`; **22/22** final independent audit tests, **33/33** original Phase 1.2B audit tests, **32/32** P0–P1.2A audit tests (**87/87** total audit), and **221 passed, 1 skipped, 0 failed** offline suite (`FINAL-009` P3 deferred per scope)

#### Phase 1.2C — PIT Fundamentals (Monthly Revenue & Quarterly Statements), Multi-Year Backfill & Scalability (**Pending**)
- [ ] `ISSUE-006` *(remaining)*: Monthly revenue (`TaiwanStockMonthRevenue`), quarterly balance sheet & income statements (`TaiwanStockBalanceSheet` / `TaiwanStockFinancialStatements`) with verified PIT announcement timestamps, `limit_up`/`limit_down`, TPEx delisted archive, confirmed historical `trading_halts` source if available, and multi-year (2015+) real dataset backfill
- [ ] `ISSUE-015`, `ISSUE-016`, `ISSUE-019`: Scalability optimizations for 5M-row scale, `DataStorage` Protocol alignment / `cache` tier lifecycle, repo hygiene & environment warning cleanup

### Research Experiments (Isolated under `experiments/`)
- [x] **EXP001 — Cross-Sectional Momentum Factor Research**: Verified `MOM_20`/`MOM_60`/`MOM_120` vs `1/5/10/20`-day open-to-open forward returns on real 2024–2025 local dataset (`152.29s`), standalone offline Plotly HTML report, 7 golden/PIT/reproducibility tests ([EXP001_MOMENTUM.md](docs/experiments/EXP001_MOMENTUM.md))
- [x] **EXP001B — Research Pipeline Performance Optimization**: Single-connection batch PIT loader (`BatchPITDataLoader`, 2,412→1 DuckDB conn, 4,824→5 SQL queries), vectorized `[T, S]` momentum & hybrid `tr_open_exit/tr_open_entry` + scalar fallback forward returns, vectorized cross-sectional IC/quantiles (**`5.80s` cold median / `5.49s` standalone = `24.6x–27.7x` speedup**, crushing `<30s` & `<15s` targets), full key-aligned equivalence suite (`factors` max diff `0.0`, `forward_returns` max diff `1.33e-15`, proven 1-ULP `(1/x)*x` tie diagnosis on 2 reference dates), PIT mutation/revision regression tests, and real measured synthetic scalability benchmarks up to 2,000 × 2,500 = 5M cells (`1.35s` vectorized core, `1.19 GB` RSS) ([EXP001B_PERFORMANCE.md](docs/experiments/EXP001B_PERFORMANCE.md), [EXP001B_NUMERICAL_EQUIVALENCE.md](docs/experiments/EXP001B_NUMERICAL_EQUIVALENCE.md))
- [x] **EXP001C — Research Methodology Correction & Baseline Consolidation**: Built on EXP001B's numerical foundation under `experiments/exp001c_research/`, resolving all 7 scoped audit defects (`EXP001-AUD-001` through `005`, `007`, `008`; `AUD-006` structurally deferred to EXP002) plus deterministic rank-only zero canonicalization (`|x| <= 1e-12 -> 0.0`) without modifying raw returns. Enforced realized cross-sectional & per-group quantile thresholds (`MOM_120 h=20` spread corrected from `+3.887%` to `-0.498%`), identical cross-group evaluation date masks (`max |mean(Q2-Q1)-(mean(Q2)-mean(Q1))| = 1.56e-17`) & synchronized non-overlapping wealth curves, dual Native & Common Sample IC/quantiles (zero-lookahead decision-date common mask; full ordering reversal `MOM_120 > MOM_60 > MOM_20`), date-aligned `0050` benchmark & excess returns (`-1.910%` vs `+2.795%` unconditional), configurable `n >= 5` diagnostics (`MOM_60` vs `MOM_120` corr `0.8467`, 52-day turnover gap excluded, calendar-aware rolling IC), and `benchmark_label` exclusions (`76` rows). End-to-end 3-rep median runtime **`4.882s`** (`29.2x` speedup vs EXP001, `329.86 MB` RSS), standalone 15-section Traditional Chinese HTML report, and 5 regression tests ([EXP001C_RESEARCH.md](docs/experiments/EXP001C_RESEARCH.md), [EXP001C_RECONCILIATION.md](docs/experiments/EXP001C_RECONCILIATION.md))

### Phase 2 (P2) — Universe, Factors & Factor Analysis
- [ ] Implement `UniverseFilter` (markets, listing days, price, average turnover)
- [ ] Implement core factors (momentum 20/60/120, volatility 20, PE, PB, revenue YoY/MoM, ROE)
- [ ] Implement `FactorEngine` (missing policy, winsorization, percentile/zscore normalization, weighting, tie-breaking)
- [ ] Implement `FactorAnalyzer` (Pearson/Spearman IC, ICIR, hit rate, coverage, turnover, correlation matrix, Q1–Q5 analysis)
- [ ] Verify with hand-calculated unit tests and PIT isolation tests

### Phase 3 (P3) — Strategy, Portfolio Construction & Risk
- [ ] Implement ranking strategy with retention buffer (`top_k`, `exit_rank`)
- [ ] Implement equal-weight portfolio construction
- [ ] Implement risk constraints (max position, max industry, cash reserve, halted exposure accounting)
- [ ] Verify edge cases (under-filled universe, concentration caps, residual cash)

### Phase 4 (P4) — Event-Driven Backtest, Execution & Accounting
- [ ] Implement execution simulator (T-close -> T+1 next_open, slippage, commission, sell tax, board lot vs odd lot, halts, limit-up/down)
- [ ] Implement accounting engine (sell-before-buy, cash/receivables separation, dividends, splits, capital reductions, delisting checks)
- [ ] Implement `BacktestEngine` daily event loop
- [ ] Verify against hand-built golden ledger (>= 5 stocks, >= 20 trading days)
- [ ] Verify look-ahead & survivorship regression tests

### Phase 5 (P5) — Performance Evaluation & HTML Reporting
- [ ] Implement benchmark comparisons (0050 total return, equal-weight universe, single-factor baselines)
- [ ] Implement risk/return metrics (CAGR, Sharpe, Sortino, MDD, Calmar, win rate, profit factor, turnover, Alpha/Beta)
- [ ] Implement Plotly HTML report generator & `outputs/<experiment_id>/` artifacts
- [ ] Verify metrics against known synthetic NAV series

### Phase 6 (P6) — Real-Data E2E & CLI
- [ ] Implement CLI (`download`, `update`, `validate-data`, `analyze-factor`, `backtest`, `select`)
- [ ] Run real-data end-to-end verification and reproducibility checks
- [ ] Measure runtime and memory usage; document actual coverage and limitations
