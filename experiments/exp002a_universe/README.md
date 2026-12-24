# EXP002A — Historical Universe Construction and Data Acquisition Pilot

Isolated planning and bounded real-market pilot for dynamic monthly historical universe
construction (up to 200 liquid TWSE + TPEx common stocks) preparing TWQuant for EXP002
(2019–2025 primary research; 2017–2018 warm-up; 2026 reserved out-of-sample).

## Quick Commands

```bash
# 1. Dry-run download plan & resource estimate (zero network requests)
uv run python -m experiments.exp002a_universe.run \
    --config experiments/exp002a_universe/config.yaml \
    --mode dry-run --run-id dry_run_plan

# 2. Bounded 2024-06 real-market pilot (isolated under ./data/exp002a_pilot)
uv run python -m experiments.exp002a_universe.run \
    --config experiments/exp002a_universe/config.yaml \
    --mode pilot --run-id pilot_2024_06

# 3. 100% offline deterministic universe reconstruction from cached pilot storage
uv run python -m experiments.exp002a_universe.run \
    --config experiments/exp002a_universe/config.yaml \
    --mode offline --run-id pilot_2024_06_offline
```

## Outputs (`outputs/exp002a_universe/<run_id>/`)

- `metadata.json` — Execution telemetry, git commit, dependencies, measured pilot metrics
- `config.yaml` — Validated experiment configuration snapshot
- `universe_membership.parquet` — Monthly selected constituents (effective next trading session)
- `universe_rankings.csv` — Full ranked eligible common stocks with turnover & listing diagnostics
- `universe_exclusions.csv` — Every excluded security and exact exclusion reason
- `coverage_summary.csv` — Per-selection-date breakdown across all 13 required categories
- `acquisition_plan.json` — Two-stage 2017–2025 acquisition blueprint & `tri_segment_id` proposal
- `resource_estimate.json` — Separated actual pilot measurements vs extrapolated 2017–2025 estimates
- `validation.json` — Invariant checks, membership SHA-256, and EXP001 local cross-check
