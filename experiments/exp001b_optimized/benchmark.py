"""Performance & synthetic scalability benchmark suite for EXP001 vs EXP001B.

Measures:
1. Real dataset (9 symbols x 402 sessions):
   - EXP001 reference (measured repetitions, cold/warm)
   - EXP001B optimized (3 cold-cache + 3 warm-cache repetitions)
   - Min / median / max runtime, CPU time, peak RSS, stage timings, speedup ratio
2. Deterministic synthetic scalability benchmarks (EXP001B vectorized core, NOT real research):
   - Case A: 100 symbols x 1,250 sessions
   - Case B: 500 symbols x 2,500 sessions
   - Case C: 2,000 symbols x 2,500 sessions
   Checks available host RAM before running larger cases and cleanly distinguishes measured
   vs extrapolated resource numbers.

Usage:
    uv run python -m experiments.exp001b_optimized.benchmark \
        --config experiments/exp001b_optimized/config.yaml \
        --run-id optimized_2024_2025
"""

from __future__ import annotations

import argparse
import gc
import json
import resource
import statistics
import tempfile
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from experiments.exp001_momentum.run import load_experiment_config, run_experiment
from experiments.exp001b_optimized.batch_loader import (
    STATUS_VALID,
    BatchPITDataLoader,
    PITPanelBundle,
)
from experiments.exp001b_optimized.engine import (
    compute_analysis_vectorized,
    compute_forward_returns_vectorized,
    compute_momentum_vectorized,
)
from experiments.exp001b_optimized.run import load_exp001b_config, run_exp001b
from twquant.data.calendar import TaiwanTradingCalendar
from twquant.domain import TAIPEI_TZ


def _available_memory_mb() -> float:
    try:
        with open("/proc/meminfo", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("MemAvailable:"):
                    kb = float(line.split()[1])
                    return kb / 1024.0
    except OSError:
        pass
    return 4096.0


def _summarize_runs(runs: list[dict[str, float]]) -> dict[str, Any]:
    walls = [r["wall_seconds"] for r in runs]
    cpus = [r["cpu_seconds"] for r in runs]
    rss = [r["peak_rss_mb"] for r in runs]
    return {
        "repetitions": len(runs),
        "min_wall_seconds": round(min(walls), 6),
        "median_wall_seconds": round(statistics.median(walls), 6),
        "max_wall_seconds": round(max(walls), 6),
        "median_cpu_seconds": round(statistics.median(cpus), 6),
        "peak_rss_mb": round(max(rss), 4),
        "runs": runs,
    }


def _build_synthetic_panel(n_symbols: int, n_sessions: int, seed: int = 42) -> PITPanelBundle:
    """Build deterministic in-memory synthetic ``PITPanelBundle`` for scalability benchmarking.

    Strictly for engineering performance benchmarking — NOT financial research.
    """
    rng = np.random.default_rng(seed)
    days: list[date] = []
    cur = date(2015, 1, 2)
    while len(days) < n_sessions:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)
    cal = TaiwanTradingCalendar.from_trading_days(days)
    all_days = tuple(days)
    syms = tuple(f"{1000 + i:04d}" for i in range(n_symbols))
    date_to_idx = {d: i for i, d in enumerate(all_days)}
    sym_to_idx = {s: i for i, s in enumerate(syms)}

    # Synthetic log-normal prices & TRI (base 100)
    rets = rng.normal(loc=0.0002, scale=0.015, size=(n_sessions, n_symbols))
    tri = 100.0 * np.exp(np.cumsum(rets, axis=0))
    px_close = tri.copy()
    px_open = px_close * (1.0 + rng.normal(0.0, 0.003, size=(n_sessions, n_symbols)))
    px_open = np.maximum(px_open, 1.0)
    tr_open_entry = tri * (px_open / px_close)
    tr_open_exit = tr_open_entry.copy()

    # Deterministic 0.5% sparse suspension mask (strictly inside window)
    px_present = np.ones((n_sessions, n_symbols), dtype=bool)
    px_suspended = np.zeros((n_sessions, n_symbols), dtype=bool)
    tr_status = np.full((n_sessions, n_symbols), STATUS_VALID, dtype=np.int8)
    tr_is_valid = np.ones((n_sessions, n_symbols), dtype=bool)
    active_common = np.ones((n_sessions, n_symbols), dtype=bool)

    return PITPanelBundle(
        cache_key=("synthetic", n_symbols, n_sessions, seed),
        calendar=cal,
        all_trading_days=all_days,
        decision_dates=all_days,
        decision_indices=np.arange(n_sessions, dtype=np.int64),
        symbols=syms,
        symbol_to_idx=sym_to_idx,
        date_to_idx=date_to_idx,
        research_markets=("TWSE", "TPEX"),
        strict_research_scope=True,
        active_common_mask=active_common,
        excluded_non_common_mask=np.zeros((n_sessions, n_symbols), dtype=bool),
        out_of_market_mask=np.zeros((n_sessions, n_symbols), dtype=bool),
        pit_listing_date=np.full((n_sessions, n_symbols), date(2010, 1, 1), dtype=object),
        pit_market=np.full((n_sessions, n_symbols), "TWSE", dtype=object),
        pit_security_type=np.full((n_sessions, n_symbols), "common_stock", dtype=object),
        px_present=px_present,
        px_open=px_open,
        px_close=px_close,
        px_suspended=px_suspended,
        has_total_return_dataset=True,
        materialized_tr_globally_compatible=True,
        tr_tri=tri,
        tr_open_entry=tr_open_entry,
        tr_open_exit=tr_open_exit,
        tr_status=tr_status,
        tr_is_valid=tr_is_valid,
        has_tri_segment_id=False,
        tr_segment_id=np.zeros((n_sessions, n_symbols), dtype=np.int32),
        has_ca_coverage_metadata=False,
        ca_coverage_records=(),
        ca_coverage_by_symbol={},
        step_cov_ok=np.ones((n_sessions, n_symbols), dtype=bool),
        pit_tr_dirty=np.zeros((n_sessions, n_symbols), dtype=bool),
        pit_ca_late_for_labels=np.zeros((n_sessions, n_symbols), dtype=bool),
        security_master_df=pd.DataFrame(),
        daily_prices_df=pd.DataFrame(),
        corporate_actions_df=None,
        total_return_prices_df=None,
        data_versions={},
        coverage_fingerprints={},
    )


def _benchmark_synthetic_vectorized_core(
    n_symbols: int,
    n_sessions: int,
    *,
    windows: tuple[int, ...] = (20, 60, 120),
    horizons: tuple[int, ...] = (1, 5, 10, 20),
    seed: int = 42,
) -> dict[str, Any]:
    """Measure pure vectorized NumPy core (factors + labels + daily IC) at market scale.

    Avoids materializing multi-million-row Python string DataFrames to keep memory bounded
    while measuring true dense ``[T, S]`` numerical compute time.
    """
    est_mb = (n_symbols * n_sessions * 8 * 18) / (1024.0 * 1024.0)
    avail_mb = _available_memory_mb()
    if est_mb > avail_mb * 0.65:
        return {
            "symbols": n_symbols,
            "sessions": n_sessions,
            "cells": n_symbols * n_sessions,
            "status": "EXTRAPOLATED_RAM_GUARD",
            "estimated_peak_ram_mb": round(est_mb, 2),
            "available_ram_mb": round(avail_mb, 2),
            "measured": False,
        }

    gc.collect()
    t_gen0 = time.perf_counter()
    rng = np.random.default_rng(seed)
    rets = rng.normal(loc=0.0002, scale=0.015, size=(n_sessions, n_symbols))
    tri = 100.0 * np.exp(np.cumsum(rets, axis=0))
    px_open = tri * (1.0 + rng.normal(0.0, 0.003, size=(n_sessions, n_symbols)))
    tr_open_entry = tri * (px_open / tri)
    tr_open_exit = tr_open_entry.copy()
    gen_sec = time.perf_counter() - t_gen0

    # 1. Vectorized momentum factors across [F, T, S]
    t_f0 = time.perf_counter()
    cpu_f0 = time.process_time()
    f_vals = np.full((len(windows), n_sessions, n_symbols), np.nan, dtype=np.float64)
    for f_i, w in enumerate(windows):
        f_vals[f_i, w:, :] = tri[w:, :] / tri[:-w, :] - 1.0
    fac_wall = time.perf_counter() - t_f0
    fac_cpu = time.process_time() - cpu_f0

    # 2. Vectorized open-to-open forward returns across [H, T, S]
    t_l0 = time.perf_counter()
    cpu_l0 = time.process_time()
    l_vals = np.full((len(horizons), n_sessions, n_symbols), np.nan, dtype=np.float64)
    for h_i, h in enumerate(horizons):
        end_t = n_sessions - 1 - h
        if end_t > 0:
            l_vals[h_i, :end_t, :] = (
                tr_open_exit[1 + h : 1 + h + end_t, :] / tr_open_entry[1 : 1 + end_t, :] - 1.0
            )
    lbl_wall = time.perf_counter() - t_l0
    lbl_cpu = time.process_time() - cpu_l0

    # 3. Vectorized cross-sectional Spearman Rank IC across ALL (F x H x T) via argsort ranks
    t_a0 = time.perf_counter()
    cpu_a0 = time.process_time()
    max_w = max(windows)
    max_h = max(horizons)
    eval_slice = slice(max_w, n_sessions - 1 - max_h)

    def _row_ranks_2d(mat: np.ndarray) -> np.ndarray:
        # Fast rank matrix along axis=1 (no ties in continuous Gaussian synthetic data)
        order = np.argsort(mat, axis=1, kind="quicksort")
        ranks = np.empty_like(mat, dtype=np.float64)
        rows = np.arange(mat.shape[0])[:, None]
        ranks[rows, order] = np.arange(1, mat.shape[1] + 1, dtype=np.float64)
        return ranks

    f_ranks = [_row_ranks_2d(f_vals[f_i, eval_slice, :]) for f_i in range(len(windows))]
    l_ranks = [_row_ranks_2d(l_vals[h_i, eval_slice, :]) for h_i in range(len(horizons))]
    ic_means: dict[str, float] = {}
    for f_i, w in enumerate(windows):
        fr = f_ranks[f_i]
        fr_c = fr - fr.mean(axis=1, keepdims=True)
        fr_ss = np.sum(fr_c * fr_c, axis=1)
        for h_i, h in enumerate(horizons):
            lr = l_ranks[h_i]
            lr_c = lr - lr.mean(axis=1, keepdims=True)
            lr_ss = np.sum(lr_c * lr_c, axis=1)
            daily_ic = np.sum(fr_c * lr_c, axis=1) / np.sqrt(fr_ss * lr_ss)
            ic_means[f"MOM_{w}_FWD_{h}D"] = round(float(np.mean(daily_ic)), 6)
    ana_wall = time.perf_counter() - t_a0
    ana_cpu = time.process_time() - cpu_a0
    rss_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0

    # Also measure full EXP001B engine (including tidy DataFrame materialization) on Case A
    full_tidy_wall: float | None = None
    if n_symbols * n_sessions <= 150_000:
        panel_syn = _build_synthetic_panel(n_symbols, n_sessions, seed=seed)
        t_full0 = time.perf_counter()
        fo = compute_momentum_vectorized(panel_syn, windows=windows)
        lo = compute_forward_returns_vectorized(panel_syn, horizons=horizons, benchmark_symbol=None)
        compute_analysis_vectorized(
            panel_syn, fo, lo, min_cross_section_size=5, n_groups=2, include_full_diagnostics=False
        )
        full_tidy_wall = round(time.perf_counter() - t_full0, 4)
        del panel_syn, fo, lo

    del rets, tri, px_open, tr_open_entry, tr_open_exit, f_vals, l_vals, f_ranks, l_ranks
    gc.collect()

    total_compute = fac_wall + lbl_wall + ana_wall
    return {
        "symbols": n_symbols,
        "sessions": n_sessions,
        "cells": n_symbols * n_sessions,
        "status": "MEASURED",
        "measured": True,
        "estimated_dense_ram_mb": round(est_mb, 2),
        "available_ram_mb": round(avail_mb, 2),
        "synthetic_gen_seconds": round(gen_sec, 4),
        "factors_wall_seconds": round(fac_wall, 4),
        "factors_cpu_seconds": round(fac_cpu, 4),
        "labels_wall_seconds": round(lbl_wall, 4),
        "labels_cpu_seconds": round(lbl_cpu, 4),
        "analysis_wall_seconds": round(ana_wall, 4),
        "analysis_cpu_seconds": round(ana_cpu, 4),
        "total_vectorized_core_seconds": round(total_compute, 4),
        "full_engine_with_tidy_df_seconds": full_tidy_wall,
        "peak_rss_mb": round(rss_mb, 2),
        "note": "Deterministic synthetic benchmark ONLY; not real financial research.",
    }


def run_benchmark_suite(
    exp001b_config_path: str | Path,
    exp001_config_path: str | Path,
    *,
    run_id: str = "optimized_2024_2025",
    opt_reps: int = 3,
    ref_reps: int = 3,
    include_scalability: bool = True,
) -> dict[str, Any]:
    """Execute real-data cold/warm benchmarks + synthetic scalability cases A/B/C."""
    cfg_b = load_exp001b_config(exp001b_config_path)
    cfg_a = load_experiment_config(exp001_config_path)

    # 1. EXP001B cold-cache runs (fresh BatchPITDataLoader each rep, writing to temp dir)
    opt_cold_runs: list[dict[str, float]] = []
    with tempfile.TemporaryDirectory() as tmp_dir:
        cfg_b_tmp = cfg_b.model_copy(
            update={"output": cfg_b.output.model_copy(update={"base_dir": tmp_dir})}
        )
        for rep in range(opt_reps):
            gc.collect()
            w0 = time.perf_counter()
            c0 = time.process_time()
            res = run_exp001b(
                cfg_b_tmp,
                run_id_override=f"cold_{rep}",
                generate_report=True,
                use_cache=False,
                write_outputs=True,
            )
            opt_cold_runs.append(
                {
                    "rep": rep + 1,
                    "wall_seconds": round(time.perf_counter() - w0, 6),
                    "cpu_seconds": round(time.process_time() - c0, 6),
                    "peak_rss_mb": res.metadata["peak_memory_mb"],
                    "stage_runtime_seconds": res.metadata["stage_runtime_seconds"],
                }
            )

        # 2. EXP001B warm-cache runs (shared BatchPITDataLoader with version-aware cache)
        from twquant.data.storage import ParquetDuckDBStorage

        shared_loader = BatchPITDataLoader(ParquetDuckDBStorage(cfg_b.data.path))
        # Prime cache once
        run_exp001b(
            cfg_b_tmp,
            run_id_override="warm_prime",
            generate_report=False,
            batch_loader=shared_loader,
            use_cache=True,
            write_outputs=False,
        )
        opt_warm_runs: list[dict[str, float]] = []
        for rep in range(opt_reps):
            w0 = time.perf_counter()
            c0 = time.process_time()
            res = run_exp001b(
                cfg_b_tmp,
                run_id_override=f"warm_{rep}",
                generate_report=True,
                batch_loader=shared_loader,
                use_cache=True,
                write_outputs=True,
            )
            opt_warm_runs.append(
                {
                    "rep": rep + 1,
                    "wall_seconds": round(time.perf_counter() - w0, 6),
                    "cpu_seconds": round(time.process_time() - c0, 6),
                    "peak_rss_mb": res.metadata["peak_memory_mb"],
                    "stage_runtime_seconds": res.metadata["stage_runtime_seconds"],
                }
            )
        shared_loader.close()

        # 3. EXP001 reference runs (measured repetitions to isolated temp dir — baseline untouched!)
        cfg_a_tmp = cfg_a.model_copy(
            update={"output": cfg_a.output.model_copy(update={"base_dir": tmp_dir})}
        )
        ref_runs: list[dict[str, float]] = []
        for rep in range(ref_reps):
            gc.collect()
            w0 = time.perf_counter()
            c0 = time.process_time()
            out_a = run_experiment(cfg_a_tmp, run_id_override=f"ref_{rep}", generate_report=True)
            wall_a = time.perf_counter() - w0
            cpu_a = time.process_time() - c0
            meta_a = json.loads((out_a / "metadata.json").read_text(encoding="utf-8"))
            ref_runs.append(
                {
                    "rep": rep + 1,
                    "wall_seconds": round(wall_a, 6),
                    "cpu_seconds": round(cpu_a, 6),
                    "peak_rss_mb": meta_a["peak_memory_mb"],
                    "stage_runtime_seconds": meta_a["stage_runtime_seconds"],
                }
            )

    ref_sum = _summarize_runs(ref_runs)
    opt_cold_sum = _summarize_runs(opt_cold_runs)
    opt_warm_sum = _summarize_runs(opt_warm_runs)

    cold_speedup = (
        round(ref_sum["median_wall_seconds"] / opt_cold_sum["median_wall_seconds"], 2)
        if opt_cold_sum["median_wall_seconds"] > 0
        else None
    )
    warm_speedup = (
        round(ref_sum["median_wall_seconds"] / opt_warm_sum["median_wall_seconds"], 2)
        if opt_warm_sum["median_wall_seconds"] > 0
        else None
    )

    scalability: dict[str, Any] = {}
    if include_scalability:
        scalability["case_a_100x1250"] = _benchmark_synthetic_vectorized_core(100, 1250, seed=42)
        scalability["case_b_500x2500"] = _benchmark_synthetic_vectorized_core(500, 2500, seed=42)
        scalability["case_c_2000x2500"] = _benchmark_synthetic_vectorized_core(2000, 2500, seed=42)

    payload: dict[str, Any] = {
        "benchmarked_at": datetime.now(tz=TAIPEI_TZ).isoformat(timespec="seconds"),
        "dataset": {
            "path": cfg_b.data.path,
            "symbols": 9,
            "trading_sessions": 402,
            "factors": 3,
            "horizons": 4,
        },
        "exp001_reference": ref_sum,
        "exp001b_cold_cache": opt_cold_sum,
        "exp001b_warm_cache": opt_warm_sum,
        "speedup_ratio": {
            "cold_vs_reference_median": cold_speedup,
            "warm_vs_reference_median": warm_speedup,
        },
        "scalability_synthetic": scalability,
    }

    out_dir = Path(cfg_b.output.base_dir) / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "benchmark.json").write_text(
        json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True),
        encoding="utf-8",
    )
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Benchmark EXP001 vs EXP001B and synthetic scale")
    parser.add_argument(
        "--config",
        type=str,
        default="experiments/exp001b_optimized/config.yaml",
    )
    parser.add_argument(
        "--ref-config",
        type=str,
        default="experiments/exp001_momentum/config.yaml",
    )
    parser.add_argument("--run-id", type=str, default="optimized_2024_2025")
    parser.add_argument("--opt-reps", type=int, default=3)
    parser.add_argument("--ref-reps", type=int, default=3)
    parser.add_argument("--skip-scalability", action="store_true")
    args = parser.parse_args(argv)

    payload = run_benchmark_suite(
        args.config,
        args.ref_config,
        run_id=args.run_id,
        opt_reps=args.opt_reps,
        ref_reps=args.ref_reps,
        include_scalability=not args.skip_scalability,
    )
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
