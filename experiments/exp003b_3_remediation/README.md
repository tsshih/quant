# EXP003B.3 — Dynamic Clustering Robustness & PIT Correctness Remediation

Isolated remediation and robustness validation directory complementing [exp003b_2_foundation](file:///home/tsshih/mygits/quant/experiments/exp003b_2_foundation/README.md). Zero edits to production code, Session A/B pipelines, or 2026 holdout data.

## Quick Index

| Report | Topic | Verdict |
| --- | --- | :---: |
| [EXP003B_3_PIT_RESOLUTION.md](file:///home/tsshih/mygits/quant/experiments/exp003b_3_remediation/EXP003B_3_PIT_RESOLUTION.md) | P1 Theme DB criteria PIT leakage fix + end-to-end clustering PIT interface | **`GO`** |
| [EXP003B_3_ROBUSTNESS.md](file:///home/tsshih/mygits/quant/experiments/exp003b_3_remediation/EXP003B_3_ROBUSTNESS.md) | 150-seed benchmark (`0–49` dev + `1000–1099` held-out) & 10 new scenarios A–J | **`GO`** |
| [EXP003B_3_DETECTION_DELAY.md](file:///home/tsshih/mygits/quant/experiments/exp003b_3_remediation/EXP003B_3_DETECTION_DELAY.md) | 7 estimators vs baseline `ROLL_60D` under matched 1%/5% FP budgets & Pareto frontiers | **`CONDITIONAL GO`** |
| [EXP003B_3_PERFORMANCE.md](file:///home/tsshih/mygits/quant/experiments/exp003b_3_remediation/EXP003B_3_PERFORMANCE.md) | Isolated 1-thread BLAS timing & Peak RSS (`200 / 1,000 / 1,800` × 5 regimes) | — |
| [EXP003B_3_TERMINAL_AUDIT.md](file:///home/tsshih/mygits/quant/experiments/exp003b_3_remediation/EXP003B_3_TERMINAL_AUDIT.md) | Official-calendar Open-to-Open audit of all 54 pre-2026 terminated C1 symbols (`H=1/5/10/20`) | **`CONDITIONAL GO`** |
| [EXP003B_3_FINAL_READINESS.md](file:///home/tsshih/mygits/quant/experiments/exp003b_3_remediation/EXP003B_3_FINAL_READINESS.md) | 5 final verdicts, seed config, reproduction commands, verbatim pytest & Ruff outputs | — |

## Key Artifacts

- Data CSVs: `synthetic_multiseed_results.csv`, `synthetic_heldout_results.csv`, `detection_delay_comparison.csv`, `false_positive_comparison.csv`, `c1_terminal_window_impact.csv`.
- Diagnostics JSONs: `seed_config.json`, `multiseed_summary.json`, `detection_delay_calibration.json`, `performance_benchmark_results.json`, `terminal_audit_diagnostics.json`.
- Verification: `20 passed in 1.45s` (`pytest`), `All checks passed!` (`ruff check`), `25 files already formatted` (`ruff format --check`).
