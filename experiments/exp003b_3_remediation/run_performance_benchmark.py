"""Controlled single-thread performance & scalability benchmark (EXP003B.3).

Measures EACH (N, regime) cell in an ISOLATED worker subprocess with BLAS threads=1:
- N in {200, 1000, 1800}
- Regimes: CLEAN, MISSING_5PCT, MISSING_15PCT, HETEROGENEOUS_LISTING, TRI_SEGMENT_BREAKS

Individually measures (NEVER sacrificing numerical correctness):
- residualization_time_s
- rolling_corr_time_s
- ewma_corr_time_s
- psd_repair_time_s (exact eigvalsh / eigh verification)
- clustering_time_s (O(N^2) NN-chain average linkage)
- tracking_time_s (ClusterLineageTracker.step between t-1 and t)
- total_wall_time_s
- peak_rss_mib (uncontaminated isolated subprocess ru_maxrss)
- peak_python_alloc_mib

Writes ``performance_benchmark_results.json``.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import resource
import subprocess
import sys
import time
import tracemalloc
from pathlib import Path
from typing import Any

EXP_DIR = Path(__file__).resolve().parent
SEED_CFG_PATH = EXP_DIR / "seed_config.json"


def _run_worker(n: int, regime: str, seed: int) -> dict[str, Any]:
    import numpy as np
    import pandas as pd

    from experiments.exp003b_2_foundation.part_c_d_e_dynamic_clustering import (
        ClusterLineageTracker,
        compute_ewma_corr_detailed,
        compute_rolling_corr_detailed,
        compute_rolling_residuals,
        correlation_to_mantegna_distance,
        cut_linkage_by_distance,
        nn_chain_average_linkage,
    )

    rng = np.random.default_rng(seed + n)
    L = 60
    t_len = 80
    syms = [f"S{i:04d}" for i in range(n)]
    mkt = rng.normal(0.0, 0.012, size=(t_len, 1))
    r = 0.8 * mkt + rng.normal(0.0, 0.015, size=(t_len, n))
    for g in range(5):
        if (g + 1) * 15 <= n:
            r[:, g * 15 : (g + 1) * 15] += rng.normal(0.0, 0.02, size=(t_len, 1))
    v = np.ones_like(r, dtype=bool)
    seg = np.zeros_like(r, dtype=np.int64)

    if regime == "CLEAN":
        pass
    elif regime == "MISSING_5PCT":
        miss = rng.random((t_len, n)) < 0.05
        v[miss] = False
        r[miss] = np.nan
    elif regime == "MISSING_15PCT":
        miss = rng.random((t_len, n)) < 0.15
        v[miss] = False
        r[miss] = np.nan
    elif regime == "HETEROGENEOUS_LISTING":
        # 15% late-listed stocks with varying valid lengths (some < 48 -> excluded cleanly)
        n_late = max(1, int(0.15 * n))
        late_cols = rng.choice(n, size=n_late, replace=False)
        for col in late_cols:
            start = int(rng.integers(5, 55))
            v[:start, col] = False
            r[:start, col] = np.nan
    elif regime == "TRI_SEGMENT_BREAKS":
        # 20% stocks experience a TRI segment break inside window
        n_brk = max(1, int(0.20 * n))
        brk_cols = rng.choice(n, size=n_brk, replace=False)
        for col in brk_cols:
            bt = int(rng.integers(25, 65))
            seg[bt:, col] = 1
        cur_seg = seg[-1]
        v = v & (seg == cur_seg[None, :])
    else:
        raise ValueError(f"Unknown regime: {regime}")

    def _clusters_from_z(elig: np.ndarray, Z: np.ndarray) -> dict[int, frozenset[str]]:
        if len(elig) < 5:
            return {}
        dt = float(np.sqrt(max(0.0, 2.0 * (1.0 - 0.45))))
        lbls = cut_linkage_by_distance(Z, len(elig), dt, min_cluster_size=5)
        out: dict[int, frozenset[str]] = {}
        for cid in sorted({int(x) for x in lbls if int(x) >= 0}):
            out[cid] = frozenset(syms[elig[i]] for i, lb in enumerate(lbls) if int(lb) == cid)
        return out

    # Warm snapshot (t-1) for tracking benchmark
    res_prev, elig_prev, _m0 = compute_rolling_residuals(r[:-1], v[:-1], L)
    c_prev, _mr0, _mf0, _rp0, _l0, _tc0, _tp0 = compute_rolling_corr_detailed(
        res_prev, verify_psd=False
    )
    Z_prev = nn_chain_average_linkage(correlation_to_mantegna_distance(c_prev))
    cl_prev = _clusters_from_z(elig_prev, Z_prev)

    tracemalloc.start()
    t_total0 = time.perf_counter()

    # 1. Residualization
    t0 = time.perf_counter()
    resid, elig, _mkt = compute_rolling_residuals(r, v, L)
    t_resid = time.perf_counter() - t0

    # 2. Rolling correlation + PSD repair (exact verification enabled!)
    c_roll, mr_roll, mf_roll, rep_roll, _lr, t_roll_corr, t_roll_psd = (
        compute_rolling_corr_detailed(resid, use_shrinkage=False, verify_psd=True)
    )

    # 3. EWMA correlation (hl=10, shrunk) + PSD repair
    _c_ewma, mr_ewma, mf_ewma, rep_ewma, lam_ewma, t_ewma_corr, t_ewma_psd = (
        compute_ewma_corr_detailed(
            resid, half_life=10.0, min_eff_obs=8.0, use_shrinkage=True, verify_psd=True
        )
    )

    # 4. Hierarchical clustering (O(N^2) NN-chain average linkage)
    t_cl0 = time.perf_counter()
    dist = correlation_to_mantegna_distance(c_roll)
    Z = nn_chain_average_linkage(dist)
    cl_cur = _clusters_from_z(elig, Z)
    t_clust = time.perf_counter() - t_cl0

    # 5. Cluster identity tracking (t-1 -> t)
    t_tr0 = time.perf_counter()
    tracker = ClusterLineageTracker()
    tracker.step("T_PREV", cl_prev)
    tracker.step("T_CUR", cl_cur)
    t_track = time.perf_counter() - t_tr0

    t_total = time.perf_counter() - t_total0
    _cur, peak_py = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    peak_rss_mib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0

    # Also capture BLAS library string concisely
    return {
        "n_stocks": n,
        "regime": regime,
        "lookback": L,
        "n_eligible": len(elig),
        "n_excluded": int(n - len(elig)),
        "residualization_time_s": round(t_resid, 4),
        "rolling_corr_time_s": round(t_roll_corr, 4),
        "rolling_psd_time_s": round(t_roll_psd, 4),
        "ewma_corr_time_s": round(t_ewma_corr, 4),
        "ewma_psd_time_s": round(t_ewma_psd, 4),
        "psd_repair_time_s": round(t_roll_psd + t_ewma_psd, 4),
        "clustering_time_s": round(t_clust, 4),
        "tracking_time_s": round(t_track, 4),
        "total_wall_time_s": round(t_total, 4),
        "peak_python_alloc_mib": round(peak_py / (1024.0 * 1024.0), 2),
        "peak_rss_mib": round(peak_rss_mib, 2),
        "clusters_found": len(cl_cur),
        "roll_min_raw_eig": round(mr_roll, 6),
        "roll_min_final_eig": round(mf_roll, 6),
        "roll_was_psd_repaired": rep_roll,
        "ewma_min_raw_eig": round(mr_ewma, 6),
        "ewma_min_final_eig": round(mf_ewma, 6),
        "ewma_was_psd_repaired": rep_ewma,
        "ewma_shrinkage_lam": round(lam_ewma, 4),
        "numpy_version": np.__version__,
        "pandas_version": pd.__version__,
    }


def _env_metadata() -> dict[str, Any]:
    import numpy as np
    import pandas as pd

    cpu_model = "unknown"
    try:
        for line in Path("/proc/cpuinfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("model name"):
                cpu_model = line.split(":", 1)[1].strip()
                break
    except OSError:
        pass
    return {
        "os": platform.platform(),
        "python": sys.version.split()[0],
        "cpu_count": os.cpu_count(),
        "cpu_model": cpu_model,
        "numpy_version": np.__version__,
        "pandas_version": pd.__version__,
        "omp_num_threads": "1",
        "openblas_num_threads": "1",
        "mkl_num_threads": "1",
        "numexpr_num_threads": "1",
        "veclib_maximum_threads": "1",
        "isolation": "Each (N, regime) cell measured in a fresh single-thread subprocess",
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--n", type=int, default=200)
    parser.add_argument("--regime", type=str, default="CLEAN")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    if args.worker:
        print(json.dumps(_run_worker(args.n, args.regime, args.seed)))
        return

    scfg = json.loads(SEED_CFG_PATH.read_text(encoding="utf-8"))
    seed = int(scfg["scale_seed"])
    env = dict(os.environ)
    env["OMP_NUM_THREADS"] = "1"
    env["OPENBLAS_NUM_THREADS"] = "1"
    env["MKL_NUM_THREADS"] = "1"
    env["NUMEXPR_NUM_THREADS"] = "1"
    env["VECLIB_MAXIMUM_THREADS"] = "1"

    regimes = [
        "CLEAN",
        "MISSING_5PCT",
        "MISSING_15PCT",
        "HETEROGENEOUS_LISTING",
        "TRI_SEGMENT_BREAKS",
    ]
    rows: list[dict[str, Any]] = []
    t0 = time.perf_counter()
    for n in (200, 1000, 1800):
        for reg in regimes:
            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "experiments.exp003b_3_remediation.run_performance_benchmark",
                    "--worker",
                    "--n",
                    str(n),
                    "--regime",
                    reg,
                    "--seed",
                    str(seed),
                ],
                capture_output=True,
                text=True,
                env=env,
                check=True,
            )
            rows.append(json.loads(proc.stdout.strip().splitlines()[-1]))

    payload = {
        "experiment": "EXP003B.3_PERFORMANCE_BENCHMARK",
        "seed": seed,
        "elapsed_s": round(time.perf_counter() - t0, 2),
        "environment": _env_metadata(),
        "results": rows,
    }
    out_path = EXP_DIR / "performance_benchmark_results.json"
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"elapsed_s": payload["elapsed_s"], "rows": len(rows)}, indent=2))


if __name__ == "__main__":
    main()
