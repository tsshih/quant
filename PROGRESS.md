# TWQuant V0.1 Progress Tracker

本文件追蹤 TWQuant V0.1 各階段（P0～P6）的實作進度、驗收條件與已知阻塞項。

---

## Overall Status

| Phase | Scope | Status | Verification Summary |
|---|---|---|---|
| **P0** | Project skeleton, config, domain types, interfaces, logging, synthetic fixtures, unit tests, docs | **Completed** | 49/49 pytest passed (offline), `ruff check .` & `ruff format --check .` clean, `load_config('configs/default.yaml')` verified |
| **P1** | Data Provider, Storage (Parquet/DuckDB), Trading Calendar, PIT Loader, Data Validation | Pending | Not started |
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

### Phase 1 (P1) — Data Layer & PIT Validation
- [ ] Evaluate FinMind / TWSE / TPEx historical coverage, rate limits, and licensing
- [ ] Implement raw/processed/cache Parquet storage + DuckDB query layer
- [ ] Implement Taiwan trading calendar (Asia/Taipei)
- [ ] Implement PIT `MarketDataLoader` enforcing `available_at <= as_of`
- [ ] Implement idempotent incremental updates and data quality validator
- [ ] Report source data gaps and limitations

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
