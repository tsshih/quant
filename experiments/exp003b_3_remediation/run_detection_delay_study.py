"""Detection delay & matched false-positive budget research (EXP003B.3).

Compares 7 estimators on identical synthetic scenarios & seeds:
- Baseline: ROLL_60D
- Rolling alternatives: ROLL_10D (shrunk), ROLL_20D (shrunk), ROLL_120D
- EWMA alternatives: EWMA_HL5 (shrunk), EWMA_HL10 (shrunk), EWMA_HL20 (shrunk)
- Unregularized diagnostics (at COMMON_045): ROLL_10D_RAW, ROLL_20D_RAW, EWMA_HL5_RAW

Strictly calibrates per-estimator thresholds on DEV seeds 0-49 (matched FP budget:
1% and 5% daily false alert rate on Null + 3x Vol Shock), freezes them, and evaluates
both DEV (0-49) and HELD-OUT (1000-1099) seeds with ZERO re-tuning.

Writes:
- ``detection_delay_comparison.csv``
- ``false_positive_comparison.csv``
- ``detection_delay_calibration.json``
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")
os.environ.setdefault("NUMEXPR_NUM_THREADS", "1")
os.environ.setdefault("VECLIB_MAXIMUM_THREADS", "1")

import numpy as np
import pandas as pd

from experiments.exp003b_2_foundation.part_c_d_e_dynamic_clustering import (
    compute_ewma_corr_detailed,
    compute_rolling_corr_detailed,
    compute_rolling_residuals,
    correlation_to_mantegna_distance,
    cut_linkage_by_distance,
    evaluate_group_recovery,
    jaccard_similarity,
    nn_chain_average_linkage,
)

EXP_DIR = Path(__file__).resolve().parent
SEED_CFG_PATH = EXP_DIR / "seed_config.json"


@dataclass(frozen=True)
class EstimatorSpec:
    name: str
    estimator: str  # "rolling" | "ewma"
    lookback: int
    half_life: float | None
    use_shrinkage: bool
    min_eff_obs: float
    is_baseline: bool = False
    diagnostic_raw_only: bool = False


ESTIMATORS: tuple[EstimatorSpec, ...] = (
    EstimatorSpec("ROLL_10D", "rolling", 10, None, True, 8.0),
    EstimatorSpec("ROLL_20D", "rolling", 20, None, True, 12.0),
    EstimatorSpec("ROLL_60D", "rolling", 60, None, False, 20.0, is_baseline=True),
    EstimatorSpec("ROLL_120D", "rolling", 120, None, False, 30.0),
    EstimatorSpec("EWMA_HL5", "ewma", 60, 5.0, True, 8.0),
    EstimatorSpec("EWMA_HL10", "ewma", 60, 10.0, True, 10.0),
    EstimatorSpec("EWMA_HL20", "ewma", 120, 20.0, True, 12.0),
    # Diagnostics showing unshrunk high-dimensional estimation noise at COMMON_045
    EstimatorSpec("ROLL_10D_RAW", "rolling", 10, None, False, 8.0, diagnostic_raw_only=True),
    EstimatorSpec("ROLL_20D_RAW", "rolling", 20, None, False, 12.0, diagnostic_raw_only=True),
    EstimatorSpec("EWMA_HL5_RAW", "ewma", 60, 5.0, False, 8.0, diagnostic_raw_only=True),
)

THRESHOLD_GRID: list[float] = sorted(
    {round(0.10 + 0.02 * k, 3) for k in range(38)} | {0.45}
)  # 0.10..0.84 + exact 0.45 reference
MIN_CLUSTER_SIZE = 5
ONSET = 120  # Full 120-session clean baseline before onset for ALL estimators (incl. ROLL_120D)


def _make_symbols(n: int) -> list[str]:
    return [f"S{i:04d}" for i in range(n)]


def _compute_linkage_at(
    r: np.ndarray,
    v: np.ndarray,
    t_end: int,
    spec: EstimatorSpec,
) -> tuple[list[int], np.ndarray, float]:
    """Compute exact residual corr + linkage tree Z at index ``t_end`` (inclusive)."""
    r_win = r[: t_end + 1]
    v_win = v[: t_end + 1]
    resid, elig, _mkt = compute_rolling_residuals(r_win, v_win, spec.lookback)
    if spec.estimator == "rolling":
        corr_psd, _mr, _mf, _rep, lam, _tc, _tp = compute_rolling_corr_detailed(
            resid, use_shrinkage=spec.use_shrinkage, verify_psd=False
        )
    else:
        assert spec.half_life is not None
        corr_psd, _mr, _mf, _rep, lam, _tc, _tp = compute_ewma_corr_detailed(
            resid,
            spec.half_life,
            min_eff_obs=spec.min_eff_obs,
            use_shrinkage=spec.use_shrinkage,
            verify_psd=False,
        )
    dist = correlation_to_mantegna_distance(corr_psd)
    Z = nn_chain_average_linkage(dist)
    return elig.tolist(), Z, float(lam)


def _clusters_from_linkage(
    elig_idx: list[int], Z: np.ndarray, syms: list[str], corr_thr: float
) -> dict[int, frozenset[str]]:
    n = len(elig_idx)
    if n < MIN_CLUSTER_SIZE:
        return {}
    dist_thr = float(np.sqrt(max(0.0, 2.0 * (1.0 - corr_thr))))
    labels = cut_linkage_by_distance(Z, n, dist_thr, min_cluster_size=MIN_CLUSTER_SIZE)
    out: dict[int, frozenset[str]] = {}
    for cid in sorted({int(x) for x in labels if int(x) >= 0}):
        out[cid] = frozenset(syms[elig_idx[i]] for i, lbl in enumerate(labels) if int(lbl) == cid)
    return out


def _gen_null_and_vol(seed: int) -> tuple[np.ndarray, np.ndarray, list[str]]:
    """Null market with 3x vol shock during [130, 150) — zero true sectors."""
    rng = np.random.default_rng(seed * 97 + 1)
    n, t_len = 100, 160
    mkt = rng.normal(0.0, 0.015, size=(t_len, 1))
    mkt[130:150] *= 3.0
    betas = rng.uniform(0.6, 1.4, size=(1, n))
    r = mkt * betas + rng.normal(0.0, 0.012, size=(t_len, n))
    return r, np.ones_like(r, dtype=bool), _make_symbols(n)


def _gen_emerging(
    seed: int, scen: str
) -> tuple[np.ndarray, np.ndarray, list[str], frozenset[str], int, int]:
    """Generate emerging scenario panel; returns (r, v, syms, true_set, onset, horizon)."""
    n = 100
    syms = _make_symbols(n)
    tg = frozenset(syms[:12])
    if scen == "ABRUPT_EMERGING":
        rng = np.random.default_rng(seed * 97 + 10)
        t_len, horizon = ONSET + 60, 60
        mkt = rng.normal(0.0, 0.015, size=(t_len, 1))
        r = 0.9 * mkt + rng.normal(0.0, 0.012, size=(t_len, n))
        r[ONSET:, :12] += rng.normal(0.0, 0.025, size=(t_len - ONSET, 1))
    elif scen == "WEAK_EMERGING":
        rng = np.random.default_rng(seed * 97 + 11)
        t_len, horizon = ONSET + 60, 60
        mkt = rng.normal(0.0, 0.015, size=(t_len, 1))
        r = 0.9 * mkt + rng.normal(0.0, 0.012, size=(t_len, n))
        r[ONSET:, :12] += rng.normal(0.0, 0.012, size=(t_len - ONSET, 1))
    elif scen == "GRADUAL_RAMP":
        rng = np.random.default_rng(seed * 97 + 12)
        t_len, horizon, ramp = ONSET + 80, 80, 50
        mkt = rng.normal(0.0, 0.015, size=(t_len, 1))
        r = 0.9 * mkt + rng.normal(0.0, 0.012, size=(t_len, n))
        gf = rng.normal(0.0, 1.0, size=(t_len - ONSET, 1))
        mult = np.minimum(1.0, np.arange(1, t_len - ONSET + 1) / float(ramp)) * 0.026
        r[ONSET:, :12] += gf * mult[:, None]
    elif scen == "LEADER_FOLLOWERS":
        rng = np.random.default_rng(seed * 97 + 13)
        t_len, horizon = ONSET + 70, 70
        mkt = rng.normal(0.0, 0.015, size=(t_len, 1))
        r = 0.9 * mkt + rng.normal(0.0, 0.012, size=(t_len, n))
        gf = rng.normal(0.0, 0.025, size=(t_len, 1))
        r[ONSET:, 0] += gf[ONSET:, 0]
        for k in range(1, 12):
            fk_start = ONSET + min(k, 6) * 3
            if fk_start < t_len:
                r[fk_start:, k] += gf[fk_start:, 0]
    elif scen == "SHORT_LIVED_FALSE_THEME":
        rng = np.random.default_rng(seed * 97 + 14)
        t_len, horizon = ONSET + 60, 60
        mkt = rng.normal(0.0, 0.015, size=(t_len, 1))
        r = 0.9 * mkt + rng.normal(0.0, 0.012, size=(t_len, n))
        r[ONSET : ONSET + 10, :12] += rng.normal(0.0, 0.025, size=(10, 1))
    else:
        raise ValueError(f"Unknown scenario: {scen}")
    return r, np.ones_like(r, dtype=bool), syms, tg, ONSET, horizon


def _pareto_2d(
    df: pd.DataFrame, *, x_col: str, y_col: str, x_min: bool = True, y_max: bool = True
) -> list[bool]:
    xs = df[x_col].to_numpy(dtype=np.float64)
    ys = df[y_col].to_numpy(dtype=np.float64)
    n = len(df)
    out = [True] * n
    for i in range(n):
        if not (np.isfinite(xs[i]) and np.isfinite(ys[i])):
            out[i] = False
            continue
        for j in range(n):
            if i == j or not (np.isfinite(xs[j]) and np.isfinite(ys[j])):
                continue
            bx = (xs[j] <= xs[i]) if x_min else (xs[j] >= xs[i])
            by = (ys[j] >= ys[i]) if y_max else (ys[j] <= ys[i])
            sx = (xs[j] < xs[i]) if x_min else (xs[j] > xs[i])
            sy = (ys[j] > ys[i]) if y_max else (ys[j] < ys[i])
            if bx and by and (sx or sy):
                out[i] = False
                break
    return out


def main() -> None:
    t0 = time.perf_counter()
    scfg = json.loads(SEED_CFG_PATH.read_text(encoding="utf-8"))
    dev_seeds: list[int] = list(scfg["dev_seeds"])
    ho_cfg = scfg["heldout_seeds_range"]
    heldout_seeds = list(range(int(ho_cfg["start_inclusive"]), int(ho_cfg["end_inclusive"]) + 1))

    # ------------------------------------------------------------------
    # Step 1: Precompute Null + Vol Shock linkages on DEV seeds (0-49)
    #         and calibrate matched FP thresholds (1% & 5% daily FPR)
    # ------------------------------------------------------------------
    null_snaps = [125, 138, 148, 158]  # includes calm & 3x vol shock days
    fp_rows: list[dict[str, Any]] = []
    calibrated: dict[str, dict[str, float]] = {}

    dev_null_panels = {s: _gen_null_and_vol(s) for s in dev_seeds}
    ho_null_panels = {s: _gen_null_and_vol(s) for s in heldout_seeds}

    for spec in ESTIMATORS:
        dev_trees: list[tuple[list[int], np.ndarray, list[str]]] = []
        dev_lams: list[float] = []
        for s in dev_seeds:
            r, v, syms = dev_null_panels[s]
            for ts in null_snaps:
                elig, Z, lam = _compute_linkage_at(r, v, ts, spec)
                dev_trees.append((elig, Z, syms))
                dev_lams.append(lam)

        ho_trees: list[tuple[list[int], np.ndarray, list[str]]] = []
        for s in heldout_seeds:
            r, v, syms = ho_null_panels[s]
            for ts in null_snaps:
                elig, Z, _lam = _compute_linkage_at(r, v, ts, spec)
                ho_trees.append((elig, Z, syms))

        # Sweep threshold grid on DEV trees ONLY
        thr_fpr_dev: list[tuple[float, float]] = []
        for thr in THRESHOLD_GRID:
            fp_hits = sum(
                1
                for elig, Z, syms in dev_trees
                if len(_clusters_from_linkage(elig, Z, syms, thr)) > 0
            )
            fpr_dev = fp_hits / float(len(dev_trees))
            thr_fpr_dev.append((thr, fpr_dev))
            if thr in (0.30, 0.40, 0.45, 0.50, 0.60, 0.70):
                ho_hits = sum(
                    1
                    for elig, Z, syms in ho_trees
                    if len(_clusters_from_linkage(elig, Z, syms, thr)) > 0
                )
                fp_rows.append(
                    {
                        "estimator": spec.name,
                        "is_baseline": spec.is_baseline,
                        "use_shrinkage": spec.use_shrinkage,
                        "lookback": spec.lookback,
                        "half_life": spec.half_life if spec.half_life is not None else np.nan,
                        "threshold_mode": f"FIXED_{thr:.2f}",
                        "corr_threshold": thr,
                        "mean_shrinkage_lam_dev": round(float(np.mean(dev_lams)), 4),
                        "dev_false_alert_rate": round(fpr_dev, 4),
                        "dev_n_snapshots": len(dev_trees),
                        "heldout_false_alert_rate": round(ho_hits / float(len(ho_trees)), 4),
                        "heldout_n_snapshots": len(ho_trees),
                    }
                )

        if not spec.diagnostic_raw_only:
            # Lowest threshold achieving <= budget on DEV
            t_1pct = next((t for t, f in thr_fpr_dev if f <= 0.01), THRESHOLD_GRID[-1])
            t_5pct = next((t for t, f in thr_fpr_dev if f <= 0.05), THRESHOLD_GRID[-1])
            calibrated[spec.name] = {
                "BUDGET_1PCT": t_1pct,
                "BUDGET_5PCT": t_5pct,
                "COMMON_045": 0.45,
            }
            for bname, bthr in (("BUDGET_1PCT", t_1pct), ("BUDGET_5PCT", t_5pct)):
                d_hits = sum(
                    1
                    for elig, Z, syms in dev_trees
                    if len(_clusters_from_linkage(elig, Z, syms, bthr)) > 0
                )
                h_hits = sum(
                    1
                    for elig, Z, syms in ho_trees
                    if len(_clusters_from_linkage(elig, Z, syms, bthr)) > 0
                )
                fp_rows.append(
                    {
                        "estimator": spec.name,
                        "is_baseline": spec.is_baseline,
                        "use_shrinkage": spec.use_shrinkage,
                        "lookback": spec.lookback,
                        "half_life": spec.half_life if spec.half_life is not None else np.nan,
                        "threshold_mode": bname,
                        "corr_threshold": bthr,
                        "mean_shrinkage_lam_dev": round(float(np.mean(dev_lams)), 4),
                        "dev_false_alert_rate": round(d_hits / float(len(dev_trees)), 4),
                        "dev_n_snapshots": len(dev_trees),
                        "heldout_false_alert_rate": round(h_hits / float(len(ho_trees)), 4),
                        "heldout_n_snapshots": len(ho_trees),
                    }
                )

    df_fp = pd.DataFrame(fp_rows)
    df_fp.to_csv(EXP_DIR / "false_positive_comparison.csv", index=False, encoding="utf-8")

    # Lookup realized FPR per (estimator, budget, split)
    fpr_lookup: dict[tuple[str, str, str], float] = {}
    for _, row in df_fp.iterrows():
        mode = str(row["threshold_mode"])
        if mode in ("BUDGET_1PCT", "BUDGET_5PCT"):
            fpr_lookup[(str(row["estimator"]), mode, "DEV_0_49")] = float(
                row["dev_false_alert_rate"]
            )
            fpr_lookup[(str(row["estimator"]), mode, "HELDOUT_1000_1099")] = float(
                row["heldout_false_alert_rate"]
            )
        elif mode == "FIXED_0.45":
            fpr_lookup[(str(row["estimator"]), "COMMON_045", "DEV_0_49")] = float(
                row["dev_false_alert_rate"]
            )
            fpr_lookup[(str(row["estimator"]), "COMMON_045", "HELDOUT_1000_1099")] = float(
                row["heldout_false_alert_rate"]
            )

    # ------------------------------------------------------------------
    # Step 2: Evaluate all 7 regularized estimators across scenarios
    #         on DEV (0-49) and HELD-OUT (1000-1099)
    # ------------------------------------------------------------------
    active_specs = [s for s in ESTIMATORS if not s.diagnostic_raw_only]
    scenarios = [
        "ABRUPT_EMERGING",
        "WEAK_EMERGING",
        "GRADUAL_RAMP",
        "LEADER_FOLLOWERS",
        "SHORT_LIVED_FALSE_THEME",
    ]
    eval_rows: list[dict[str, Any]] = []

    for split_name, seeds in (("DEV_0_49", dev_seeds), ("HELDOUT_1000_1099", heldout_seeds)):
        for scen in scenarios:
            # Generate panels once per seed (identical across all estimators!)
            panels = [_gen_emerging(s, scen) for s in seeds]
            horizon = panels[0][5]
            # Evaluate every 2 sessions after onset for speed & uniform precision
            eval_steps = list(range(ONSET + 2, ONSET + horizon, 2))
            for spec in active_specs:
                # Precompute linkage trees ONCE per (seed, t) across all 3 budgets
                seed_trees: list[
                    tuple[list[tuple[int, list[int], np.ndarray]], frozenset[str], list[str]]
                ] = []
                for r, v, syms, tg, _ons, _hz in panels:
                    ts_list: list[tuple[int, list[int], np.ndarray]] = []
                    for t in eval_steps:
                        elig, Z, _lam = _compute_linkage_at(r, v, t, spec)
                        ts_list.append((t, elig, Z))
                    seed_trees.append((ts_list, tg, syms))

                for bname in ("BUDGET_1PCT", "BUDGET_5PCT", "COMMON_045"):
                    thr = calibrated[spec.name][bname]
                    delays_cens: list[float] = []
                    delays_cond: list[float] = []
                    detected_flags: list[float] = []
                    subset_flags: list[float] = []
                    precs: list[float] = []
                    recs: list[float] = []
                    jaccards: list[float] = []
                    overlaps: list[float] = []
                    stabs: list[float] = []
                    false_persist_late: list[float] = []

                    for ts_list, tg, syms in seed_trees:
                        first_jac: int | None = None
                        first_ov: int | None = None
                        best_rec = evaluate_group_recovery({}, tg)
                        prev_best_set: frozenset[str] | None = None
                        stab_vals: list[float] = []
                        late_hit = 0.0

                        for t, elig, Z in ts_list:
                            cl = _clusters_from_linkage(elig, Z, syms, thr)
                            if scen == "SHORT_LIVED_FALSE_THEME":
                                if t >= ONSET + 30 and len(cl) > 0:
                                    late_hit = 1.0
                                if first_jac is None and len(cl) > 0:
                                    first_jac = t
                                if cl:
                                    rc = evaluate_group_recovery(cl, tg)
                                    if rc["jaccard"] > best_rec["jaccard"]:
                                        best_rec = rc
                                continue

                            rc = evaluate_group_recovery(cl, tg)
                            if rc["jaccard"] > best_rec["jaccard"]:
                                best_rec = rc
                            if first_jac is None and rc["jaccard"] >= 0.50:
                                first_jac = t
                            if first_ov is None and rc["overlap_coefficient"] >= 0.80:
                                first_ov = t
                            if t >= ONSET + 20 and cl:
                                cur_best = max(cl.values(), key=lambda g: jaccard_similarity(g, tg))
                                if prev_best_set is not None:
                                    stab_vals.append(jaccard_similarity(prev_best_set, cur_best))
                                prev_best_set = cur_best

                        det_ok = 1.0 if first_jac is not None else 0.0
                        detected_flags.append(det_ok)
                        subset_flags.append(1.0 if first_ov is not None else 0.0)
                        if first_jac is not None:
                            delays_cens.append(float(first_jac - ONSET))
                            delays_cond.append(float(first_jac - ONSET))
                        else:
                            delays_cens.append(float(horizon))
                        precs.append(best_rec["precision"])
                        recs.append(best_rec["recall"])
                        jaccards.append(best_rec["jaccard"])
                        overlaps.append(best_rec["overlap_coefficient"])
                        stabs.append(float(np.mean(stab_vals)) if stab_vals else 0.0)
                        false_persist_late.append(late_hit)

                    eval_rows.append(
                        {
                            "split": split_name,
                            "scenario": scen,
                            "budget": bname,
                            "estimator": spec.name,
                            "is_baseline": spec.is_baseline,
                            "lookback": spec.lookback,
                            "half_life": (spec.half_life if spec.half_life is not None else np.nan),
                            "use_shrinkage": spec.use_shrinkage,
                            "corr_threshold": thr,
                            "n_seeds": len(seeds),
                            "realized_fpr": round(fpr_lookup[(spec.name, bname, split_name)], 4),
                            "detection_prob": round(float(np.mean(detected_flags)), 4),
                            "subset_ov08_prob": round(float(np.mean(subset_flags)), 4),
                            "delay_censored_mean": round(float(np.mean(delays_cens)), 2),
                            "delay_censored_median": round(float(np.median(delays_cens)), 2),
                            "delay_censored_p95": round(float(np.percentile(delays_cens, 95)), 2),
                            "delay_cond_median": (
                                round(float(np.median(delays_cond)), 2) if delays_cond else np.nan
                            ),
                            "precision_mean": round(float(np.mean(precs)), 4),
                            "recall_mean": round(float(np.mean(recs)), 4),
                            "jaccard_mean": round(float(np.mean(jaccards)), 4),
                            "overlap_mean": round(float(np.mean(overlaps)), 4),
                            "stability_jaccard_mean": round(float(np.mean(stabs)), 4),
                            "false_persist_rate_t30plus": (
                                round(float(np.mean(false_persist_late)), 4)
                                if scen == "SHORT_LIVED_FALSE_THEME"
                                else np.nan
                            ),
                        }
                    )

    df_eval = pd.DataFrame(eval_rows)
    # Mark Pareto frontiers per (split, scenario, budget)
    df_eval["pareto_delay_vs_detprob"] = False
    df_eval["pareto_delay_vs_precision"] = False
    df_eval["pareto_delay_vs_stability"] = False
    for (_sp, _sc, _bu), idxs in df_eval.groupby(["split", "scenario", "budget"]).groups.items():
        sub = df_eval.loc[idxs]
        df_eval.loc[idxs, "pareto_delay_vs_detprob"] = _pareto_2d(
            sub, x_col="delay_censored_median", y_col="detection_prob", x_min=True, y_max=True
        )
        df_eval.loc[idxs, "pareto_delay_vs_precision"] = _pareto_2d(
            sub, x_col="delay_censored_median", y_col="precision_mean", x_min=True, y_max=True
        )
        df_eval.loc[idxs, "pareto_delay_vs_stability"] = _pareto_2d(
            sub,
            x_col="delay_censored_median",
            y_col="stability_jaccard_mean",
            x_min=True,
            y_max=True,
        )

    df_eval.to_csv(EXP_DIR / "detection_delay_comparison.csv", index=False, encoding="utf-8")
    cal_payload = {
        "experiment": "EXP003B.3_DETECTION_DELAY_STUDY",
        "elapsed_s": round(time.perf_counter() - t0, 2),
        "onset": ONSET,
        "min_cluster_size": MIN_CLUSTER_SIZE,
        "calibrated_thresholds_from_dev_0_49": calibrated,
        "eval_rows": len(df_eval),
        "fp_rows": len(df_fp),
    }
    (EXP_DIR / "detection_delay_calibration.json").write_text(
        json.dumps(cal_payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(cal_payload, indent=2))


if __name__ == "__main__":
    main()
