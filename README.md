# TWQuant V0.1

Taiwan equity quantitative research and backtesting framework (long-only TWSE/TPEx common stocks).

> **Current Phase: P0 (Foundation & Contracts)**
> P0 establishes the installable package skeleton, strict Pydantic v2 configuration validation, immutable domain data types with `Asia/Taipei` point-in-time semantics, abstract module interfaces (`Protocol`), logging infrastructure, deterministic synthetic market fixtures, and offline unit tests.
>
> **Important Notice**: All market fixtures in P0 are **synthetic** and exist solely for contract, schema, and anti-look-ahead verification. Synthetic data must **never** be used to claim real backtest performance.

---

## Quick Start & P0 Verification

Requires Linux / WSL, Python 3.11+, and [`uv`](https://docs.astral.sh/uv/).
If your environment provides `uv` inside `venv/`, activate it first via `source venv/bin/activate`.

```bash
uv sync
uv run python -c "from twquant.config import load_config; print(load_config('configs/default.yaml'))"
uv run pytest -q
uv run ruff check .
uv run ruff format --check .
```

All P0 tests run completely offline without network access, API tokens, or local market data files.

---

## Repository Structure

```text
.
├── ARCHITECTURE.md            # Module responsibilities, dependencies, time semantics, risks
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
│       └── logging.py         # Asia/Taipei standard logging utilities
└── tests/
    ├── conftest.py            # Session-level offline pytest fixtures
    ├── fixtures/
    │   └── synthetic_market.py  # Fixed-seed synthetic market (halt, gap, dividend, delayed filing)
    └── unit/
        ├── test_config.py
        ├── test_domain.py
        ├── test_imports.py
        ├── test_interfaces.py
        ├── test_logging.py
        └── test_synthetic_fixtures.py
```

---

## Documentation

- [ARCHITECTURE.md](ARCHITECTURE.md): Module boundaries, dependency direction, time semantics (`available_at`, `decision_time`, `order_time`, `execution_time`, `valuation_time`), design assumptions, and Taiwan data limitations.
- [PROGRESS.md](PROGRESS.md): Phase-by-phase implementation progress from P0 through P6.
