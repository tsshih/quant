# TWQuant V0.1 Progress Tracker

本文件追蹤 TWQuant V0.1 各階段（P0～P6）的實作進度、驗收條件與已知阻塞項。

---

## Overall Status

| Phase | Scope | Status | Verification Summary |
|---|---|---|---|
| **P0** | Project skeleton, config, domain types, interfaces, logging, synthetic fixtures, unit tests, docs | **Completed (Repaired in P1.1)** | P0 domain/interface/fixture audit items (`ISSUE-002`, `003`, `007`, `008`, `017`) resolved |
| **P1** | Data Provider, Storage (Parquet/DuckDB), Trading Calendar, PIT Loader, Data Validation | **In Progress (P1.1, P1.2A & P1.2A Finalization Completed; P1.2B Pending)** | **NO GO for P2 (GO for P1.2B)**. All 32/32 audit tests pass (`126 passed, 1 skipped` offline). Pre-listing market isolation (`MarketDataView` & `PointInTimeDataLoader`), three-layer validation readiness (`raw`/`processed`/`eligible`/`excluded`/`quarantined`), evidence-based listing age bounds, 6-state `trading_status`, and 10/10 exact TPEx `dailyQuotes` volume/turnover reconciliation verified (`docs/audit/P1_2A_FINALIZATION.md`). `ISSUE-006` remains partially open for P1.2B (monthly revenue, balance sheet, corporate actions, valuations, total-return builder, 2015+ backfill). |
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

#### Phase 1.2B — Remaining Datasets, Real PIT Fundamentals, Total Return & Scalability (**Pending**)
- [ ] `ISSUE-006` *(remaining)*: Monthly revenue (`TaiwanStockMonthRevenue`), balance sheet (`TaiwanStockBalanceSheet`), full corporate actions (stock dividends, splits, capital reductions, delisting settlements), forward total-return series builder (incl. `0050` total return), daily valuations (`pe`/`pb`), `limit_up`/`limit_down`, TPEx delisted archive, confirmed historical `trading_halts` source if available, and multi-year (2015+) real dataset verification
- [ ] `ISSUE-015`, `ISSUE-016`, `ISSUE-019`: Scalability optimizations for 5M-row scale, `DataStorage` Protocol alignment / `cache` tier lifecycle, repo hygiene & environment warning cleanup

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
