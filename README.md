# TWQuant V0.1

Taiwan equity quantitative research and backtesting framework (long-only TWSE/TPEx common stocks).

> **Current Phase: Phase 1.2B.2 Completed (Ready for Independent Phase 1.2B Re-Audit; Phase 1.2C Pending — NOT yet GO for Phase 2)**
> - **P0**: Installable package skeleton, strict Pydantic v2 configuration validation, immutable domain data types with `Asia/Taipei` point-in-time semantics and O(1) Copy-on-Write DataFrame safety, abstract `Protocol` interfaces, logging infrastructure, deterministic synthetic market fixtures, and offline unit tests.
> - **P1.1 (Completed)**: Repaired point-in-time data correctness, `Asia/Taipei` timezone enforcement, `FinMindProvider` security master classification, `UniverseFilter.apply(view: MarketDataView)`, PIT `valuations`, Schema/Validator/Loader alignment, and market-session `lookback_days=N` semantics.
> - **P1.2A & Finalization (Completed)**: Real-market ingestion for `daily_prices`, official TWSE `FMTQIK` `trading_calendar`, official TWSE/TPEx `security_master`, pre-listing market isolation (`RAW`/`PROCESSED`/`ELIGIBLE`), three-layer validation status, 6-state `trading_status`, evidence-based listing age lower bounds, and exact 10/10 TPEx `dailyQuotes` volume/turnover reconciliation.
> - **P1.2B, P1.2B.1 & P1.2B.2 (Completed)**: Corporate actions (`CASH_DIVIDEND`, `STOCK_DIVIDEND`, `STOCK_SPLIT`, `REVERSE_SPLIT`, `CAPITAL_REDUCTION` & `RIGHTS_ISSUE` representation), chronological sequential event composition (`compose_chronological_events`), forward split-adjusted prices, forward gross Total Return Index (base=100), separated `tr_open_entry` / `tr_open_exit` & `compute_open_to_open_holding_return()`, 7-state daily valuations with raw preservation, authoritative TWSE/TPEx `par_value_twd`, reusable dataset coverage & readiness gating (`coverage.py`), authoritative PIT derived calculation & versioned caching (`loader.py`), shared historical market resolver (`market_membership.py`), unified multi-version physical keys `(event_id, revision, source)`, strict `view`/`snapshot` scope enforcement, and conservative incremental invalidation (**`191 passed, 1 skipped, 0 failed`**; **`65/65`** audit tests including **`33/33`** Phase 1.2B audit tests passing; all 10 P0/P1 audit defects `AUDIT-1.2B-001`–`010` resolved).
> - **P1.2C (Pending)**: PIT monthly revenue, quarterly financial statements, multi-year 2015+ backfill (`ISSUE-006` remaining), and scalability/Protocol/CLI cleanup (`ISSUE-015`, `016`, `019`, `AUDIT-1.2B-011`–`013`).
>
> **Important Notice**: Default `pytest` runs are **100% offline** using synthetic/recorded fixtures and must **never** be used to claim real backtest performance. Live market API tests are opt-in via `--run-live -m live`.

---

## Quick Start & Verification

Requires Linux / WSL, Python 3.11+, and [`uv`](https://docs.astral.sh/uv/).
If your environment provides `uv` inside `venv/`, invoke `./venv/bin/uv` directly (or activate `source venv/bin/activate`).

```bash
uv sync
uv run python -c "from twquant.config import load_config; print(load_config('configs/default.yaml'))"
uv run pytest -v
uv run pytest tests/audit -v
uv run ruff check .
uv run ruff format --check .

# Optional opt-in live API integration test (requires network access)
uv run pytest --run-live -m live -v
```

### Real Market Data CLI (Phase 1.2A & 1.2B)

```bash
uv run twquant download --symbols 2330,0050,6488,2884,3481 --start 2024-01-01 --end 2025-08-31 --include-actions --include-valuations --build-total-return
uv run twquant update
uv run twquant build-total-return
uv run twquant inventory
uv run twquant validate-data
uv run twquant inspect --symbol 2330 --as-of 2024-06-28T18:00:00+08:00 --lookback 20
uv run twquant inspect-actions --symbol 2330
uv run twquant inspect-prices --symbol 0050 --start 2025-05-01 --end 2025-07-31
uv run twquant inspect-valuations --symbol 2330
```

### P1 Offline Executable Example (Idempotent Sync, PIT Load, Validation & Source Gaps)

```bash
uv run python -c "
import tempfile
from datetime import date, datetime
from tests.fixtures.synthetic_market import generate_synthetic_market
from twquant.data import (
    DataSyncPipeline,
    DataValidator,
    DatasetName,
    InMemoryDataProvider,
    ParquetDuckDBStorage,
    PointInTimeDataLoader,
    TaiwanTradingCalendar,
)
from twquant.domain import TAIPEI_TZ

bundle = generate_synthetic_market(seed=42)
cal = TaiwanTradingCalendar.from_trading_days(bundle.trading_days)
with tempfile.TemporaryDirectory() as tmp:
    storage = ParquetDuckDBStorage(tmp)
    provider = InMemoryDataProvider(
        {
            DatasetName.DAILY_PRICES.value: bundle.prices,
            DatasetName.TOTAL_RETURN_PRICES.value: bundle.total_return_prices,
            DatasetName.FUNDAMENTALS.value: bundle.fundamentals,
        },
        provider_name='finmind',
    )
    pipeline = DataSyncPipeline(provider, storage, cal)
    r1 = pipeline.sync_dataset(DatasetName.DAILY_PRICES, start_date=bundle.trading_days[0], end_date=bundle.trading_days[-1])
    r2 = pipeline.sync_dataset(DatasetName.DAILY_PRICES, start_date=bundle.trading_days[0], end_date=bundle.trading_days[-1])
    loader = PointInTimeDataLoader(storage, cal, is_synthetic=True)
    view = loader.view(datetime.combine(bundle.trading_days[10], cal.market_close(bundle.trading_days[10]).time(), tzinfo=TAIPEI_TZ))
    report = DataValidator(cal).validate_storage(storage)
    print(f'sync1_written={r1.processed_written}, sync2_written={r2.processed_written}, pit_rows={len(view.prices)}, valid={report.passed}, source_gaps={len(report.source_gaps)}')
"
```

All P0 and P1 tests run completely offline without network access, API tokens, or local market data files.

---

## Repository Structure

```text
.
├── ARCHITECTURE.md            # Module responsibilities, dependencies, time semantics, P1 source assessment
├── PROGRESS.md                # P0–P6 milestone tracker
├── SPEC.md                    # V0.1 specification
├── pyproject.toml             # uv / hatchling project & pytest / ruff configuration
├── uv.lock                    # Reproducible dependency lockfile
├── configs/
│   └── default.yaml           # Default experiment configuration
├── src/
│   └── twquant/
│       ├── __init__.py        # Public package API & NullHandler setup
│       ├── config.py          # Strict Pydantic v2 config models & YAML safe_load
│       ├── domain.py          # Typed immutable domain models & temporal invariants
│       ├── interfaces.py      # Protocol boundaries for P1–P6 modules
│       ├── logging.py         # Asia/Taipei standard logging utilities
│       └── data/              # P1 data layer (Parquet + DuckDB + PIT loader)
│           ├── __init__.py
│           ├── calendar.py
│           ├── loader.py
│           ├── providers.py
│           ├── schemas.py
│           ├── storage.py
│           ├── sync.py
│           └── validator.py
└── tests/
    ├── conftest.py            # Session-level offline pytest fixtures
    ├── fixtures/
    │   └── synthetic_market.py  # Fixed-seed synthetic market (halt, gap, dividend, delayed filing)
    └── unit/
        ├── test_config.py
        ├── test_data_calendar.py
        ├── test_data_loader.py
        ├── test_data_providers.py
        ├── test_data_storage_and_sync.py
        ├── test_data_validator.py
        ├── test_domain.py
        ├── test_imports.py
        ├── test_interfaces.py
        ├── test_logging.py
        └── test_synthetic_fixtures.py
```

---

## Documentation

- [ARCHITECTURE.md](ARCHITECTURE.md): Module boundaries, dependency direction, temporal/timezone contract, CoW mutability semantics, lookback semantics.
- [PROGRESS.md](PROGRESS.md): Phase-by-phase implementation progress from P0 through P6.
- [docs/data/DATA_SOURCES.md](docs/data/DATA_SOURCES.md): Verified FinMind / TWSE / TPEx capability matrix, endpoints, limits, and licensing.
- [docs/data/DATA_PIPELINE.md](docs/data/DATA_PIPELINE.md): Raw/processed storage, watermarks, trading status taxonomy, and CLI guide.
- [docs/audit/P0_P1_AUDIT.md](docs/audit/P0_P1_AUDIT.md): Original independent P0/P1 audit report (preserved untouched).
- [docs/audit/P1_1_RESOLUTION.md](docs/audit/P1_1_RESOLUTION.md): Phase 1.1 issue-by-issue resolution report.
- [docs/audit/P1_2A_REAL_DATA_INVENTORY.md](docs/audit/P1_2A_REAL_DATA_INVENTORY.md), [docs/audit/P1_2A_VALIDATION.md](docs/audit/P1_2A_VALIDATION.md), [docs/audit/P1_2A_CROSS_CHECK.md](docs/audit/P1_2A_CROSS_CHECK.md), [docs/audit/P1_2A_FINALIZATION.md](docs/audit/P1_2A_FINALIZATION.md): Phase 1.2A real 2024 dataset inventory, validation, cross-check, and finalization reports.
- [docs/data/CORPORATE_ACTIONS.md](docs/data/CORPORATE_ACTIONS.md), [docs/data/PRICE_ADJUSTMENT.md](docs/data/PRICE_ADJUSTMENT.md), [docs/data/DATA_COVERAGE.md](docs/data/DATA_COVERAGE.md): Phase 1.2B / 1.2B.1 corporate action contracts, forward split-adjusted & TRI formulas, coverage & readiness architecture.
- [docs/audit/P1_2B_VALIDATION.md](docs/audit/P1_2B_VALIDATION.md), [docs/audit/P1_2B_CROSS_CHECK.md](docs/audit/P1_2B_CROSS_CHECK.md), [docs/audit/P1_2B_INDEPENDENT_AUDIT.md](docs/audit/P1_2B_INDEPENDENT_AUDIT.md), [docs/audit/P1_2B_1_RESOLUTION.md](docs/audit/P1_2B_1_RESOLUTION.md), [docs/audit/P1_2B_2_RESOLUTION.md](docs/audit/P1_2B_2_RESOLUTION.md), [docs/audit/P1_2B_2_NUMERICAL_COMPARISON.md](docs/audit/P1_2B_2_NUMERICAL_COMPARISON.md): Phase 1.2B validation, cross-check, preserved independent audit, Phase 1.2B.1 & 1.2B.2 resolution reports, and randomized Decimal numerical verification.
