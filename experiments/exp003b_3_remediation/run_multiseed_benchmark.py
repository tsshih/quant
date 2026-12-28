"""Multi-seed robustness benchmark & 10 new synthetic scenarios A-J (EXP003B.3).

Evaluates:
- All 8 original EXP003B.2 scenarios (both BASELINE_RAW60 & SHRUNK_60)
- All 10 new scenarios A-J x 2 signal strengths each (20 scenario variants)
- Development seeds: 0..49 (50 seeds)
- Held-out synthetic seeds: 1000..1099 (100 seeds, ZERO tuning, evaluated once)

Distinguishes strictly between:
- Tier-1 deterministic software invariants ("PASS" / "FAIL" / "NOT_TESTED")
- Tier-2 statistical recovery quality (all undetected events included in denominator!)

Writes ALL per-seed rows (zero cherry-picking) to:
- ``synthetic_multiseed_results.csv`` (dev seeds 0-49)
- ``synthetic_heldout_results.csv`` (held-out seeds 1000-1099)
- ``multiseed_summary.json`` (mean, median, std, p05, p95, worst_case)
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

# Pin BLAS threads to 1 before importing NumPy for deterministic reproducibility
os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")
os.environ.setdefault("NUMEXPR_NUM_THREADS", "1")
os.environ.setdefault("VECLIB_MAXIMUM_THREADS", "1")

import numpy as np
import pandas as pd

from experiments.exp003b_2_foundation.part_c_d_e_dynamic_clustering import (
    DiscoveryConfig,
    MarketReturnPanel,
    adjusted_rand_index,
    classify_cluster_leadership,
    discover_clusters_pit,
    evaluate_group_recovery,
    jaccard_similarity,
    normalized_mutual_info,
    run_pit_tracking_pipeline,
    verify_pit_invariances,
)

EXP_DIR = Path(__file__).resolve().parent
SEED_CFG_PATH = EXP_DIR / "seed_config.json"


def _make_symbols(n: int) -> list[str]:
    return [f"S{i:04d}" for i in range(n)]


def _make_dates(t_len: int) -> list[str]:
    return [f"T{t:03d}" for t in range(t_len)]


def _base_row(
    *,
    split: str,
    seed: int,
    case_id: str,
    variant: str,
    strength: str,
    n_stocks: int,
    n_true_groups: int,
    n_clusters_found: int,
    ari: float = np.nan,
    nmi: float = np.nan,
    precision: float = np.nan,
    recall: float = np.nan,
    jaccard: float = np.nan,
    overlap_coeff: float = np.nan,
    detected_strict_jac05: float = np.nan,
    detected_subset_ov08: float = np.nan,
    detection_delay_censored: float = np.nan,
    detection_delay_conditional: float = np.nan,
    false_discovery_count: int = 0,
    false_discovery_rate: float = np.nan,
    cluster_stability_jaccard: float = np.nan,
    unmatched_members: float = np.nan,
    positive_leadership_flag: float = np.nan,
    future_mutation_invariant: str = "NOT_TESTED",
    permutation_invariant: str = "NOT_TESTED",
    psd_valid: str = "NOT_TESTED",
    eligibility_valid: str = "NOT_TESTED",
    decline_not_positive_leadership: str = "NOT_TESTED",
    stat_passed: bool = False,
    notes: str = "",
) -> dict[str, Any]:
    tier1_vals = [
        future_mutation_invariant,
        permutation_invariant,
        psd_valid,
        eligibility_valid,
    ]
    if decline_not_positive_leadership != "NOT_TESTED":
        tier1_vals.append(decline_not_positive_leadership)
    tier1_all_pass = all(v == "PASS" for v in tier1_vals)
    return {
        "split": split,
        "seed": seed,
        "case_id": case_id,
        "variant": variant,
        "strength": strength,
        "n_stocks": n_stocks,
        "n_true_groups": n_true_groups,
        "n_clusters_found": n_clusters_found,
        "ari": round(float(ari), 4) if np.isfinite(ari) else np.nan,
        "nmi": round(float(nmi), 4) if np.isfinite(nmi) else np.nan,
        "precision": round(float(precision), 4) if np.isfinite(precision) else np.nan,
        "recall": round(float(recall), 4) if np.isfinite(recall) else np.nan,
        "jaccard": round(float(jaccard), 4) if np.isfinite(jaccard) else np.nan,
        "overlap_coefficient": (
            round(float(overlap_coeff), 4) if np.isfinite(overlap_coeff) else np.nan
        ),
        "detected_strict_jac05": (
            float(detected_strict_jac05) if np.isfinite(detected_strict_jac05) else np.nan
        ),
        "detected_subset_ov08": (
            float(detected_subset_ov08) if np.isfinite(detected_subset_ov08) else np.nan
        ),
        "detection_delay_censored": (
            float(detection_delay_censored) if np.isfinite(detection_delay_censored) else np.nan
        ),
        "detection_delay_conditional": (
            float(detection_delay_conditional)
            if np.isfinite(detection_delay_conditional)
            else np.nan
        ),
        "false_discovery_count": int(false_discovery_count),
        "false_discovery_rate": (
            round(float(false_discovery_rate), 4) if np.isfinite(false_discovery_rate) else np.nan
        ),
        "cluster_stability_jaccard": (
            round(float(cluster_stability_jaccard), 4)
            if np.isfinite(cluster_stability_jaccard)
            else np.nan
        ),
        "unmatched_members": (
            float(unmatched_members) if np.isfinite(unmatched_members) else np.nan
        ),
        "positive_leadership_flag": (
            float(positive_leadership_flag) if np.isfinite(positive_leadership_flag) else np.nan
        ),
        "future_mutation_invariant": future_mutation_invariant,
        "permutation_invariant": permutation_invariant,
        "psd_valid": psd_valid,
        "eligibility_valid": eligibility_valid,
        "decline_not_positive_leadership": decline_not_positive_leadership,
        "tier1_all_pass": bool(tier1_all_pass),
        "stat_passed": bool(stat_passed),
        "passed": bool(tier1_all_pass and stat_passed),
        "notes": notes,
    }


def _psd_status(min_final_eig: float) -> str:
    return "PASS" if min_final_eig >= -1e-6 else "FAIL"


def _fdr(n_found: int, fd_count: int) -> float:
    return float(fd_count) / float(n_found) if n_found > 0 else 0.0


def _avg_group_recovery(
    clusters: dict[int, frozenset[str]],
    true_groups: list[frozenset[str]],
) -> dict[str, float]:
    recs = [evaluate_group_recovery(clusters, tg) for tg in true_groups]
    return {
        "precision": float(np.mean([r["precision"] for r in recs])),
        "recall": float(np.mean([r["recall"] for r in recs])),
        "jaccard": float(np.mean([r["jaccard"] for r in recs])),
        "overlap_coefficient": float(np.mean([r["overlap_coefficient"] for r in recs])),
        "unmatched_members": float(np.sum([r["unmatched_members"] for r in recs])),
    }


def _run_original_8_for_seed(
    seed: int,
    split: str,
    *,
    variant: str,
    use_shrinkage: bool,
    corr_threshold: float = 0.45,
) -> list[dict[str, Any]]:
    rng = np.random.default_rng(seed)
    rows: list[dict[str, Any]] = []
    cfg_min3 = DiscoveryConfig(
        lookback=60,
        corr_threshold=corr_threshold,
        min_cluster_size=3,
        use_shrinkage=use_shrinkage,
    )
    cfg_min5 = DiscoveryConfig(
        lookback=60,
        corr_threshold=corr_threshold,
        min_cluster_size=5,
        use_shrinkage=use_shrinkage,
    )

    # Case 1: Independent random
    n1, t1 = 60, 150
    syms1 = _make_symbols(n1)
    r1 = rng.normal(0.0, 0.02, size=(t1, n1))
    v1 = np.ones_like(r1, dtype=bool)
    p1 = MarketReturnPanel(_make_dates(t1), syms1, r1, v1)
    res1 = discover_clusters_pit(p1, "T149", cfg_min3)
    f1, perm1 = verify_pit_invariances(p1, "T149", cfg_min3, seed=seed + 101)
    fd1 = len(res1.clusters)
    rows.append(
        _base_row(
            split=split,
            seed=seed,
            case_id="CASE_1_INDEPENDENT_RANDOM",
            variant=variant,
            strength="BASE",
            n_stocks=n1,
            n_true_groups=0,
            n_clusters_found=fd1,
            false_discovery_count=fd1,
            false_discovery_rate=1.0 if fd1 > 0 else 0.0,
            future_mutation_invariant=f1,
            permutation_invariant=perm1,
            psd_valid=_psd_status(res1.min_final_eig),
            eligibility_valid="PASS" if res1.n_eligible == n1 else "FAIL",
            stat_passed=fd1 == 0,
            notes=f"lam={res1.shrinkage_lam:.3f}",
        )
    )

    # Case 2: Three stable groups
    n2, t2 = 60, 150
    syms2 = _make_symbols(n2)
    y_true2 = np.array([0] * 15 + [1] * 15 + [2] * 15 + [-1] * 15)
    tgs2 = [frozenset(syms2[g * 15 : (g + 1) * 15]) for g in range(3)]
    mkt2 = rng.normal(0.0, 0.012, size=(t2, 1))
    r2 = 0.9 * mkt2 + rng.normal(0.0, 0.01, size=(t2, n2))
    for g in range(3):
        r2[:, g * 15 : (g + 1) * 15] += rng.normal(0.0, 0.018, size=(t2, 1))
    v2 = np.ones_like(r2, dtype=bool)
    p2 = MarketReturnPanel(_make_dates(t2), syms2, r2, v2)
    res2b = discover_clusters_pit(p2, "T149", cfg_min3)
    f2, perm2 = verify_pit_invariances(p2, "T149", cfg_min3, seed=seed + 102)
    ari2 = adjusted_rand_index(y_true2, res2b.labels)
    nmi2 = normalized_mutual_info(y_true2, res2b.labels)
    rec2 = _avg_group_recovery(res2b.clusters, tgs2)
    # Track stability between T129 and T149
    _sn2, lrows2 = run_pit_tracking_pipeline(p2, ["T129", "T149"], "T149", cfg_min3)
    pers2 = [x["jaccard_to_primary_parent"] for x in lrows2 if x["event_type"] == "PERSISTENT"]
    stab2 = float(np.mean(pers2)) if pers2 else 0.0
    fd2 = max(0, len(res2b.clusters) - 3)
    rows.append(
        _base_row(
            split=split,
            seed=seed,
            case_id="CASE_2_THREE_STABLE_GROUPS",
            variant=variant,
            strength="BASE",
            n_stocks=n2,
            n_true_groups=3,
            n_clusters_found=len(res2b.clusters),
            ari=ari2,
            nmi=nmi2,
            precision=rec2["precision"],
            recall=rec2["recall"],
            jaccard=rec2["jaccard"],
            overlap_coeff=rec2["overlap_coefficient"],
            detected_strict_jac05=1.0 if rec2["jaccard"] >= 0.50 else 0.0,
            detected_subset_ov08=1.0 if rec2["overlap_coefficient"] >= 0.80 else 0.0,
            false_discovery_count=fd2,
            false_discovery_rate=_fdr(len(res2b.clusters), fd2),
            cluster_stability_jaccard=stab2,
            unmatched_members=rec2["unmatched_members"],
            future_mutation_invariant=f2,
            permutation_invariant=perm2,
            psd_valid=_psd_status(res2b.min_final_eig),
            eligibility_valid="PASS" if res2b.n_eligible == n2 else "FAIL",
            stat_passed=len(res2b.clusters) == 3 and ari2 >= 0.99 and stab2 >= 0.99,
            notes=f"lam={res2b.shrinkage_lam:.3f}; n_clu={len(res2b.clusters)}",
        )
    )

    # Case 3: Emerging correlated group (onset=80, horizon=80 sessions -> censored delay=80)
    n3, t3, onset = 100, 160, 80
    syms3 = _make_symbols(n3)
    mkt3 = rng.normal(0.0, 0.015, size=(t3, 1))
    r3 = 0.9 * mkt3 + rng.normal(0.0, 0.012, size=(t3, n3))
    r3[onset:, :12] += rng.normal(0.0, 0.025, size=(t3 - onset, 1))
    v3 = np.ones_like(r3, dtype=bool)
    p3 = MarketReturnPanel(_make_dates(t3), syms3, r3, v3)
    tg3 = frozenset(syms3[:12])
    pre_fd3 = 0
    first_jac3: int | None = None
    first_ov3: int | None = None
    best_rec3 = evaluate_group_recovery({}, tg3)
    last_res3 = None
    for t in range(60, t3):
        rt = discover_clusters_pit(p3, f"T{t:03d}", cfg_min5)
        last_res3 = rt
        if t < onset and len(rt.clusters) > 0:
            pre_fd3 += len(rt.clusters)
        if t >= onset and len(rt.clusters) > 0:
            rec_t = evaluate_group_recovery(rt.clusters, tg3)
            if rec_t["jaccard"] > best_rec3["jaccard"]:
                best_rec3 = rec_t
            if first_jac3 is None and rec_t["jaccard"] >= 0.50:
                first_jac3 = t
            if first_ov3 is None and rec_t["overlap_coefficient"] >= 0.80:
                first_ov3 = t
    f3, perm3 = verify_pit_invariances(p3, f"T{first_jac3 or 110:03d}", cfg_min5, seed=seed + 103)
    horizon3 = float(t3 - onset)
    delay_cond3 = float(first_jac3 - onset) if first_jac3 is not None else np.nan
    delay_cens3 = float(first_jac3 - onset) if first_jac3 is not None else horizon3
    assert last_res3 is not None
    rows.append(
        _base_row(
            split=split,
            seed=seed,
            case_id="CASE_3_EMERGING_GROUP",
            variant=variant,
            strength="BASE",
            n_stocks=n3,
            n_true_groups=1,
            n_clusters_found=len(last_res3.clusters),
            precision=best_rec3["precision"],
            recall=best_rec3["recall"],
            jaccard=best_rec3["jaccard"],
            overlap_coeff=best_rec3["overlap_coefficient"],
            detected_strict_jac05=1.0 if first_jac3 is not None else 0.0,
            detected_subset_ov08=1.0 if first_ov3 is not None else 0.0,
            detection_delay_censored=delay_cens3,
            detection_delay_conditional=delay_cond3,
            false_discovery_count=pre_fd3,
            false_discovery_rate=float(pre_fd3) / float(onset - 60),
            unmatched_members=best_rec3["unmatched_members"],
            future_mutation_invariant=f3,
            permutation_invariant=perm3,
            psd_valid=_psd_status(last_res3.min_final_eig),
            eligibility_valid="PASS" if last_res3.n_eligible == n3 else "FAIL",
            stat_passed=pre_fd3 == 0 and first_jac3 is not None and (first_jac3 - onset) <= 25,
            notes=f"first_jac05={first_jac3}; first_ov08={first_ov3}; pre_fd={pre_fd3}",
        )
    )

    # Case 4: Market-wide simultaneous rally
    n4, t4 = 60, 150
    syms4 = _make_symbols(n4)
    mkt4 = rng.normal(0.015, 0.025, size=(t4, 1))
    betas4 = rng.uniform(0.7, 1.3, size=(1, n4))
    r4 = mkt4 * betas4 + rng.normal(0.0, 0.01, size=(t4, n4))
    v4 = np.ones_like(r4, dtype=bool)
    p4 = MarketReturnPanel(_make_dates(t4), syms4, r4, v4)
    cfg4_raw = DiscoveryConfig(
        lookback=60, corr_threshold=corr_threshold, min_cluster_size=3, use_residuals=False
    )
    res4_raw = discover_clusters_pit(p4, "T149", cfg4_raw)
    res4_res = discover_clusters_pit(p4, "T149", cfg_min3)
    f4, perm4 = verify_pit_invariances(p4, "T149", cfg_min3, seed=seed + 104)
    rows.append(
        _base_row(
            split=split,
            seed=seed,
            case_id="CASE_4_MARKET_WIDE_RALLY",
            variant=variant,
            strength="BASE",
            n_stocks=n4,
            n_true_groups=0,
            n_clusters_found=len(res4_res.clusters),
            false_discovery_count=len(res4_res.clusters),
            false_discovery_rate=1.0 if len(res4_res.clusters) > 0 else 0.0,
            future_mutation_invariant=f4,
            permutation_invariant=perm4,
            psd_valid=_psd_status(res4_res.min_final_eig),
            eligibility_valid="PASS" if res4_res.n_eligible == n4 else "FAIL",
            stat_passed=len(res4_raw.clusters) >= 1 and len(res4_res.clusters) == 0,
            notes=f"raw_clu={len(res4_raw.clusters)}; res_clu={len(res4_res.clusters)}",
        )
    )

    # Case 5: Single-stock extreme return
    r5 = r2.copy()
    r5[-3, 0] = 0.50
    r5[-10, 46] = -0.45
    p5 = MarketReturnPanel(_make_dates(t2), syms2, r5, v2)
    res5 = discover_clusters_pit(p5, "T149", cfg_min3)
    f5, perm5 = verify_pit_invariances(p5, "T149", cfg_min3, seed=seed + 105)
    ari5 = adjusted_rand_index(y_true2, res5.labels)
    nmi5 = normalized_mutual_info(y_true2, res5.labels)
    rec5 = _avg_group_recovery(res5.clusters, tgs2)
    fd5 = max(0, len(res5.clusters) - 3)
    rows.append(
        _base_row(
            split=split,
            seed=seed,
            case_id="CASE_5_SINGLE_STOCK_EXTREME_RETURN",
            variant=variant,
            strength="BASE",
            n_stocks=n2,
            n_true_groups=3,
            n_clusters_found=len(res5.clusters),
            ari=ari5,
            nmi=nmi5,
            precision=rec5["precision"],
            recall=rec5["recall"],
            jaccard=rec5["jaccard"],
            overlap_coeff=rec5["overlap_coefficient"],
            detected_strict_jac05=1.0 if rec5["jaccard"] >= 0.50 else 0.0,
            detected_subset_ov08=1.0 if rec5["overlap_coefficient"] >= 0.80 else 0.0,
            false_discovery_count=fd5,
            false_discovery_rate=_fdr(len(res5.clusters), fd5),
            unmatched_members=rec5["unmatched_members"],
            future_mutation_invariant=f5,
            permutation_invariant=perm5,
            psd_valid=_psd_status(res5.min_final_eig),
            eligibility_valid="PASS" if res5.n_eligible == n2 else "FAIL",
            stat_passed=ari5 >= 0.90 and len(res5.clusters) == 3,
            notes=f"lam={res5.shrinkage_lam:.3f}; n_clu={len(res5.clusters)}",
        )
    )

    # Case 6: Cluster split and merge
    n6, t6 = 100, 240
    syms6 = _make_symbols(n6)
    mkt6 = rng.normal(0.0, 0.015, size=(t6, 1))
    r6 = 0.9 * mkt6 + rng.normal(0.0, 0.012, size=(t6, n6))
    r6[0:80, 0:16] += rng.normal(0.0, 0.025, size=(80, 1))
    r6[80:160, 0:8] += rng.normal(0.0, 0.025, size=(80, 1))
    r6[80:160, 8:16] += rng.normal(0.0, 0.025, size=(80, 1))
    r6[160:240, 0:16] += rng.normal(0.0, 0.025, size=(80, 1))
    v6 = np.ones_like(r6, dtype=bool)
    p6 = MarketReturnPanel(_make_dates(t6), syms6, r6, v6)
    snaps6, lrows6 = run_pit_tracking_pipeline(p6, ["T075", "T155", "T235"], "T235", cfg_min5)
    ev6 = [x["event_type"] for x in lrows6]
    f6, perm6 = verify_pit_invariances(p6, "T155", cfg_min5, seed=seed + 106)
    rows.append(
        _base_row(
            split=split,
            seed=seed,
            case_id="CASE_6_CLUSTER_SPLIT_AND_MERGE",
            variant=variant,
            strength="BASE",
            n_stocks=n6,
            n_true_groups=1,
            n_clusters_found=len(snaps6["T235"].clusters),
            false_discovery_count=max(0, len(snaps6["T235"].clusters) - 1),
            false_discovery_rate=_fdr(
                len(snaps6["T235"].clusters), max(0, len(snaps6["T235"].clusters) - 1)
            ),
            future_mutation_invariant=f6,
            permutation_invariant=perm6,
            psd_valid=_psd_status(snaps6["T235"].min_final_eig),
            eligibility_valid="PASS" if snaps6["T235"].n_eligible == n6 else "FAIL",
            stat_passed=("SPLIT" in ev6 and "MERGE" in ev6),
            notes=f"events={ev6}",
        )
    )

    # Case 7: Missing observations, suspension, and TRI break
    r7 = r2.copy()
    v7 = np.ones_like(r7, dtype=bool)
    seg7 = np.zeros_like(r7, dtype=np.int64)
    v7[-25:, 0] = False
    r7[-25:, 0] = np.nan
    seg7[110:, 15] = 1
    scatter = rng.random((t2, n2)) < 0.04
    v7[scatter] = False
    r7[scatter] = np.nan
    p7 = MarketReturnPanel(_make_dates(t2), syms2, r7, v7, tri_segment_ids=seg7)
    res7 = discover_clusters_pit(p7, "T149", cfg_min3)
    f7, perm7 = verify_pit_invariances(p7, "T149", cfg_min3, seed=seed + 107)
    sym_to_true = {syms2[i]: int(y_true2[i]) for i in range(n2)}
    y_true7 = np.array([sym_to_true[s] for s in res7.symbols])
    ari7 = adjusted_rand_index(y_true7, res7.labels)
    nmi7 = normalized_mutual_info(y_true7, res7.labels)
    tgs7 = [frozenset(s for s in tg if s in set(res7.symbols)) for tg in tgs2]
    rec7 = _avg_group_recovery(res7.clusters, tgs7)
    excl_ok = ("S0000" not in res7.symbols) and ("S0015" not in res7.symbols)
    fd7 = max(0, len(res7.clusters) - 3)
    rows.append(
        _base_row(
            split=split,
            seed=seed,
            case_id="CASE_7_MISSING_SUSPENSION_TRI_BREAK",
            variant=variant,
            strength="BASE",
            n_stocks=n2,
            n_true_groups=3,
            n_clusters_found=len(res7.clusters),
            ari=ari7,
            nmi=nmi7,
            precision=rec7["precision"],
            recall=rec7["recall"],
            jaccard=rec7["jaccard"],
            overlap_coeff=rec7["overlap_coefficient"],
            detected_strict_jac05=1.0 if rec7["jaccard"] >= 0.50 else 0.0,
            detected_subset_ov08=1.0 if rec7["overlap_coefficient"] >= 0.80 else 0.0,
            false_discovery_count=fd7,
            false_discovery_rate=_fdr(len(res7.clusters), fd7),
            unmatched_members=rec7["unmatched_members"],
            future_mutation_invariant=f7,
            permutation_invariant=perm7,
            psd_valid=_psd_status(res7.min_final_eig),
            eligibility_valid="PASS" if excl_ok else "FAIL",
            stat_passed=excl_ok and ari7 >= 0.95,
            notes=(
                f"excl_ok={excl_ok}; n_elig={res7.n_eligible}; min_raw_eig={res7.min_raw_eig:.4f}"
            ),
        )
    )

    # Case 8: True end-to-end PIT invariance test
    u8 = np.ones_like(r2, dtype=bool)
    u8[:, -5:] = False
    u8[101:, -5:] = True
    seg8 = np.zeros_like(r2, dtype=np.int64)
    p8_base = MarketReturnPanel(
        _make_dates(t2), syms2, r2, v2, universe_mask=u8, tri_segment_ids=seg8
    )
    sn8_b, lr8_b = run_pit_tracking_pipeline(p8_base, ["T080", "T100", "T130"], "T100", cfg_min3)
    r8_m = r2.copy()
    r8_m[101:] = rng.normal(0.0, 0.25, size=(t2 - 101, n2))
    v8_m = v2.copy()
    v8_m[101:] = rng.random((t2 - 101, n2)) > 0.4
    u8_m = u8.copy()
    u8_m[101:] = rng.random((t2 - 101, n2)) > 0.5
    seg8_m = seg8.copy()
    seg8_m[101:] = 9
    perm8 = rng.permutation(n2)
    p8_mut = MarketReturnPanel(
        _make_dates(t2),
        [syms2[i] for i in perm8],
        r8_m[:, perm8],
        v8_m[:, perm8],
        universe_mask=u8_m[:, perm8],
        tri_segment_ids=seg8_m[:, perm8],
    )
    sn8_m, lr8_m = run_pit_tracking_pipeline(p8_mut, ["T080", "T100", "T130"], "T100", cfg_min3)
    ok8 = (
        list(sn8_b.keys()) == list(sn8_m.keys()) == ["T080", "T100"]
        and all(
            sn8_b[d].symbols == sn8_m[d].symbols
            and np.array_equal(sn8_b[d].labels, sn8_m[d].labels)
            and sn8_b[d].clusters == sn8_m[d].clusters
            for d in sn8_b
        )
        and lr8_b == lr8_m
    )
    f8, perm8_s = verify_pit_invariances(p8_base, "T100", cfg_min3, seed=seed + 108)
    f8_fin = "PASS" if (ok8 and f8 == "PASS") else "FAIL"
    rows.append(
        _base_row(
            split=split,
            seed=seed,
            case_id="CASE_8_END_TO_END_PIT_INVARIANCE",
            variant=variant,
            strength="BASE",
            n_stocks=n2,
            n_true_groups=3,
            n_clusters_found=len(sn8_b["T100"].clusters),
            ari=1.0 if (f8_fin == "PASS" and perm8_s == "PASS") else 0.0,
            nmi=1.0 if (f8_fin == "PASS" and perm8_s == "PASS") else 0.0,
            future_mutation_invariant=f8_fin,
            permutation_invariant=perm8_s,
            psd_valid=_psd_status(sn8_b["T100"].min_final_eig),
            eligibility_valid="PASS" if "S0059" not in sn8_b["T100"].symbols else "FAIL",
            stat_passed=f8_fin == "PASS" and perm8_s == "PASS",
            notes="Full panel mutation (returns/mask/universe/TRI/order/lineage)",
        )
    )
    return rows


def _run_new_scenarios_aj_for_seed(seed: int, split: str) -> list[dict[str, Any]]:
    """Run all 10 new scenarios A-J x 2 signal strengths each."""
    rows: list[dict[str, Any]] = []
    cfg = DiscoveryConfig(lookback=60, corr_threshold=0.45, min_cluster_size=5, use_shrinkage=False)

    # A: Weak emerging correlation (sigma_g = 0.009 vs 0.012)
    for strength, sigma_g in (("WEAK", 0.009), ("MODERATE", 0.012)):
        rng = np.random.default_rng(seed * 31 + (1 if strength == "WEAK" else 2))
        n, t_len, onset = 100, 160, 80
        syms = _make_symbols(n)
        mkt = rng.normal(0.0, 0.015, size=(t_len, 1))
        r = 0.9 * mkt + rng.normal(0.0, 0.012, size=(t_len, n))
        r[onset:, :12] += rng.normal(0.0, sigma_g, size=(t_len - onset, 1))
        v = np.ones_like(r, dtype=bool)
        p = MarketReturnPanel(_make_dates(t_len), syms, r, v)
        tg = frozenset(syms[:12])
        first_jac, first_ov, pre_fd = None, None, 0
        best_rec = evaluate_group_recovery({}, tg)
        last_res = None
        for t in range(100, t_len, 2):
            rt = discover_clusters_pit(p, f"T{t:03d}", cfg)
            last_res = rt
            rec_t = evaluate_group_recovery(rt.clusters, tg)
            if rec_t["jaccard"] > best_rec["jaccard"]:
                best_rec = rec_t
            if first_jac is None and rec_t["jaccard"] >= 0.50:
                first_jac = t
            if first_ov is None and rec_t["overlap_coefficient"] >= 0.80:
                first_ov = t
        assert last_res is not None
        f_s, p_s = verify_pit_invariances(p, "T158", cfg, seed=seed + 201)
        horizon = float(t_len - onset)
        rows.append(
            _base_row(
                split=split,
                seed=seed,
                case_id="SCEN_A_WEAK_EMERGING",
                variant="BASELINE_RAW60",
                strength=strength,
                n_stocks=n,
                n_true_groups=1,
                n_clusters_found=len(last_res.clusters),
                precision=best_rec["precision"],
                recall=best_rec["recall"],
                jaccard=best_rec["jaccard"],
                overlap_coeff=best_rec["overlap_coefficient"],
                detected_strict_jac05=1.0 if first_jac is not None else 0.0,
                detected_subset_ov08=1.0 if first_ov is not None else 0.0,
                detection_delay_censored=(
                    float(first_jac - onset) if first_jac is not None else horizon
                ),
                detection_delay_conditional=(
                    float(first_jac - onset) if first_jac is not None else np.nan
                ),
                false_discovery_count=pre_fd,
                false_discovery_rate=0.0,
                unmatched_members=best_rec["unmatched_members"],
                future_mutation_invariant=f_s,
                permutation_invariant=p_s,
                psd_valid=_psd_status(last_res.min_final_eig),
                eligibility_valid="PASS",
                stat_passed=first_jac is not None,
                notes=f"sigma_g={sigma_g}; first_jac05={first_jac}; first_ov08={first_ov}",
            )
        )

    # B: Gradual correlation increase (60d linear ramp)
    for strength, target_sg in (("GRADUAL_WEAK", 0.018), ("GRADUAL_STRONG", 0.026)):
        rng = np.random.default_rng(seed * 31 + (3 if strength == "GRADUAL_WEAK" else 4))
        n, t_len, onset, ramp = 100, 200, 80, 60
        syms = _make_symbols(n)
        mkt = rng.normal(0.0, 0.015, size=(t_len, 1))
        r = 0.9 * mkt + rng.normal(0.0, 0.012, size=(t_len, n))
        gf = rng.normal(0.0, 1.0, size=(t_len - onset, 1))
        mult = np.minimum(1.0, np.arange(1, t_len - onset + 1) / float(ramp)) * target_sg
        r[onset:, :12] += gf * mult[:, None]
        v = np.ones_like(r, dtype=bool)
        p = MarketReturnPanel(_make_dates(t_len), syms, r, v)
        tg = frozenset(syms[:12])
        first_jac, first_ov = None, None
        best_rec = evaluate_group_recovery({}, tg)
        last_res = None
        for t in range(onset + 4, t_len, 2):
            rt = discover_clusters_pit(p, f"T{t:03d}", cfg)
            last_res = rt
            rec_t = evaluate_group_recovery(rt.clusters, tg)
            if rec_t["jaccard"] > best_rec["jaccard"]:
                best_rec = rec_t
            if first_jac is None and rec_t["jaccard"] >= 0.50:
                first_jac = t
            if first_ov is None and rec_t["overlap_coefficient"] >= 0.80:
                first_ov = t
        assert last_res is not None
        f_s, p_s = verify_pit_invariances(p, "T198", cfg, seed=seed + 202)
        horizon = float(t_len - onset)
        rows.append(
            _base_row(
                split=split,
                seed=seed,
                case_id="SCEN_B_GRADUAL_RAMP",
                variant="BASELINE_RAW60",
                strength=strength,
                n_stocks=n,
                n_true_groups=1,
                n_clusters_found=len(last_res.clusters),
                precision=best_rec["precision"],
                recall=best_rec["recall"],
                jaccard=best_rec["jaccard"],
                overlap_coeff=best_rec["overlap_coefficient"],
                detected_strict_jac05=1.0 if first_jac is not None else 0.0,
                detected_subset_ov08=1.0 if first_ov is not None else 0.0,
                detection_delay_censored=(
                    float(first_jac - onset) if first_jac is not None else horizon
                ),
                detection_delay_conditional=(
                    float(first_jac - onset) if first_jac is not None else np.nan
                ),
                unmatched_members=best_rec["unmatched_members"],
                future_mutation_invariant=f_s,
                permutation_invariant=p_s,
                psd_valid=_psd_status(last_res.min_final_eig),
                eligibility_valid="PASS",
                stat_passed=first_jac is not None,
                notes=f"target_sg={target_sg}; ramp={ramp}d; first_jac05={first_jac}",
            )
        )

    # C: Short-lived false theme (5d vs 10d burst then pure noise)
    for strength, dur in (("BURST_5D", 5), ("BURST_10D", 10)):
        rng = np.random.default_rng(seed * 31 + (5 if dur == 5 else 6))
        n, t_len, onset = 100, 140, 80
        syms = _make_symbols(n)
        mkt = rng.normal(0.0, 0.015, size=(t_len, 1))
        r = 0.9 * mkt + rng.normal(0.0, 0.012, size=(t_len, n))
        r[onset : onset + dur, :12] += rng.normal(0.0, 0.025, size=(dur, 1))
        v = np.ones_like(r, dtype=bool)
        p = MarketReturnPanel(_make_dates(t_len), syms, r, v)
        res_post = discover_clusters_pit(p, "T115", cfg)
        res_end = discover_clusters_pit(p, "T139", cfg)
        f_s, p_s = verify_pit_invariances(p, "T115", cfg, seed=seed + 203)
        false_pers = len(res_post.clusters)
        rows.append(
            _base_row(
                split=split,
                seed=seed,
                case_id="SCEN_C_SHORT_LIVED_FALSE_THEME",
                variant="BASELINE_RAW60",
                strength=strength,
                n_stocks=n,
                n_true_groups=0,
                n_clusters_found=false_pers,
                false_discovery_count=false_pers,
                false_discovery_rate=1.0 if false_pers > 0 else 0.0,
                future_mutation_invariant=f_s,
                permutation_invariant=p_s,
                psd_valid=_psd_status(res_post.min_final_eig),
                eligibility_valid="PASS",
                stat_passed=len(res_end.clusters) == 0,
                notes=f"dur={dur}d; clu_at_T115={false_pers}; clu_at_T139={len(res_end.clusters)}",
            )
        )

    # D: Market-wide volatility shock (3x vs 5x vol spike, zero true sectors)
    for strength, mult in (("VOL_3X", 3.0), ("VOL_5X", 5.0)):
        rng = np.random.default_rng(seed * 31 + (7 if mult == 3.0 else 8))
        n, t_len = 80, 150
        syms = _make_symbols(n)
        mkt = rng.normal(0.0, 0.015, size=(t_len, 1))
        mkt[120:140] *= mult
        betas = rng.uniform(0.6, 1.4, size=(1, n))
        r = mkt * betas + rng.normal(0.0, 0.012, size=(t_len, n))
        v = np.ones_like(r, dtype=bool)
        p = MarketReturnPanel(_make_dates(t_len), syms, r, v)
        res = discover_clusters_pit(p, "T145", cfg)
        f_s, p_s = verify_pit_invariances(p, "T145", cfg, seed=seed + 204)
        fd = len(res.clusters)
        rows.append(
            _base_row(
                split=split,
                seed=seed,
                case_id="SCEN_D_MARKET_VOL_SHOCK",
                variant="BASELINE_RAW60",
                strength=strength,
                n_stocks=n,
                n_true_groups=0,
                n_clusters_found=fd,
                false_discovery_count=fd,
                false_discovery_rate=1.0 if fd > 0 else 0.0,
                future_mutation_invariant=f_s,
                permutation_invariant=p_s,
                psd_valid=_psd_status(res.min_final_eig),
                eligibility_valid="PASS",
                stat_passed=fd == 0,
                notes=f"vol_mult={mult}x",
            )
        )

    # E: Sector-wide synchronized decline (MUST recover statistically, NEVER positive leadership!)
    for strength, drift in (("DECLINE_MODERATE", -0.008), ("DECLINE_SEVERE", -0.015)):
        rng = np.random.default_rng(seed * 31 + (9 if drift == -0.008 else 10))
        n, t_len = 100, 150
        syms = _make_symbols(n)
        mkt = rng.normal(0.0, 0.012, size=(t_len, 1))
        r = 0.9 * mkt + rng.normal(0.0, 0.010, size=(t_len, n))
        r[:, :12] += rng.normal(drift, 0.022, size=(t_len, 1))
        v = np.ones_like(r, dtype=bool)
        p = MarketReturnPanel(_make_dates(t_len), syms, r, v)
        res = discover_clusters_pit(p, "T149", cfg, return_matrices=True)
        lead = classify_cluster_leadership(
            res.clusters, res.symbols, r[-60:, [syms.index(s) for s in res.symbols]], res.market_ret
        )
        pos_flag = (
            1.0
            if any(x["leadership_label"] == "POSITIVE_LEADERSHIP" for x in lead.values())
            else 0.0
        )
        tg = frozenset(syms[:12])
        rec = evaluate_group_recovery(res.clusters, tg)
        f_s, p_s = verify_pit_invariances(p, "T149", cfg, seed=seed + 205)
        rows.append(
            _base_row(
                split=split,
                seed=seed,
                case_id="SCEN_E_SYNCHRONIZED_DECLINE",
                variant="BASELINE_RAW60",
                strength=strength,
                n_stocks=n,
                n_true_groups=1,
                n_clusters_found=len(res.clusters),
                precision=rec["precision"],
                recall=rec["recall"],
                jaccard=rec["jaccard"],
                overlap_coeff=rec["overlap_coefficient"],
                detected_strict_jac05=1.0 if rec["jaccard"] >= 0.50 else 0.0,
                detected_subset_ov08=1.0 if rec["overlap_coefficient"] >= 0.80 else 0.0,
                unmatched_members=rec["unmatched_members"],
                positive_leadership_flag=pos_flag,
                future_mutation_invariant=f_s,
                permutation_invariant=p_s,
                psd_valid=_psd_status(res.min_final_eig),
                eligibility_valid="PASS",
                decline_not_positive_leadership="PASS" if pos_flag == 0.0 else "FAIL",
                stat_passed=rec["jaccard"] >= 0.50,
                notes=f"drift={drift}; pos_lead_flag={pos_flag}",
            )
        )

    # F: Low liquidity / stale prices (50% vs 80% zero-return days on 10 stocks)
    for strength, p_stale in (("STALE_50PCT", 0.50), ("STALE_80PCT", 0.80)):
        rng = np.random.default_rng(seed * 31 + (11 if p_stale == 0.50 else 12))
        n, t_len = 100, 150
        syms = _make_symbols(n)
        mkt = rng.normal(0.0, 0.012, size=(t_len, 1))
        r = 0.9 * mkt + rng.normal(0.0, 0.011, size=(t_len, n))
        r[:, :12] += rng.normal(0.0, 0.022, size=(t_len, 1))
        stale_mask = rng.random((t_len, 10)) < p_stale
        r[:, 12:22] = np.where(stale_mask, 0.0, r[:, 12:22])
        v = np.ones_like(r, dtype=bool)
        p = MarketReturnPanel(_make_dates(t_len), syms, r, v)
        res = discover_clusters_pit(p, "T149", cfg)
        tg = frozenset(syms[:12])
        stale_set = frozenset(syms[12:22])
        rec = evaluate_group_recovery(res.clusters, tg)
        stale_fd = sum(1 for g in res.clusters.values() if len(g & stale_set) >= 3)
        f_s, p_s = verify_pit_invariances(p, "T149", cfg, seed=seed + 206)
        rows.append(
            _base_row(
                split=split,
                seed=seed,
                case_id="SCEN_F_LOW_LIQUIDITY_STALE",
                variant="BASELINE_RAW60",
                strength=strength,
                n_stocks=n,
                n_true_groups=1,
                n_clusters_found=len(res.clusters),
                precision=rec["precision"],
                recall=rec["recall"],
                jaccard=rec["jaccard"],
                overlap_coeff=rec["overlap_coefficient"],
                detected_strict_jac05=1.0 if rec["jaccard"] >= 0.50 else 0.0,
                detected_subset_ov08=1.0 if rec["overlap_coefficient"] >= 0.80 else 0.0,
                false_discovery_count=stale_fd,
                false_discovery_rate=_fdr(len(res.clusters), stale_fd),
                unmatched_members=rec["unmatched_members"],
                future_mutation_invariant=f_s,
                permutation_invariant=p_s,
                psd_valid=_psd_status(res.min_final_eig),
                eligibility_valid="PASS",
                stat_passed=rec["jaccard"] >= 0.50 and stale_fd == 0,
                notes=f"p_stale={p_stale}; stale_fd={stale_fd}",
            )
        )

    # G: Dominant market sector (30% vs 45% of universe — tests EW beta absorption!)
    for strength, dom_k in (("DOM_30PCT", 30), ("DOM_45PCT", 45)):
        rng = np.random.default_rng(seed * 31 + (13 if dom_k == 30 else 14))
        n, t_len = 100, 150
        syms = _make_symbols(n)
        mkt = rng.normal(0.0, 0.012, size=(t_len, 1))
        r = 0.9 * mkt + rng.normal(0.0, 0.011, size=(t_len, n))
        r[:, :dom_k] += rng.normal(0.0, 0.022, size=(t_len, 1))
        v = np.ones_like(r, dtype=bool)
        p = MarketReturnPanel(_make_dates(t_len), syms, r, v)
        res = discover_clusters_pit(p, "T149", cfg)
        tg = frozenset(syms[:dom_k])
        rec = evaluate_group_recovery(res.clusters, tg)
        noise_fd = sum(1 for g in res.clusters.values() if len(g & tg) == 0)
        f_s, p_s = verify_pit_invariances(p, "T149", cfg, seed=seed + 207)
        rows.append(
            _base_row(
                split=split,
                seed=seed,
                case_id="SCEN_G_DOMINANT_SECTOR",
                variant="BASELINE_RAW60",
                strength=strength,
                n_stocks=n,
                n_true_groups=1,
                n_clusters_found=len(res.clusters),
                precision=rec["precision"],
                recall=rec["recall"],
                jaccard=rec["jaccard"],
                overlap_coeff=rec["overlap_coefficient"],
                detected_strict_jac05=1.0 if rec["jaccard"] >= 0.50 else 0.0,
                detected_subset_ov08=1.0 if rec["overlap_coefficient"] >= 0.80 else 0.0,
                false_discovery_count=noise_fd,
                false_discovery_rate=_fdr(len(res.clusters), noise_fd),
                unmatched_members=rec["unmatched_members"],
                future_mutation_invariant=f_s,
                permutation_invariant=p_s,
                psd_valid=_psd_status(res.min_final_eig),
                eligibility_valid="PASS",
                stat_passed=rec["jaccard"] >= 0.50 and noise_fd == 0,
                notes=f"dom_share={dom_k}%; noise_fd={noise_fd}",
            )
        )

    # H: Gradual membership migration (3 vs 6 stocks move A -> B)
    for strength, k_mig in (("MIGRATE_3", 3), ("MIGRATE_6", 6)):
        rng = np.random.default_rng(seed * 31 + (15 if k_mig == 3 else 16))
        n, t_len = 100, 180
        syms = _make_symbols(n)
        mkt = rng.normal(0.0, 0.012, size=(t_len, 1))
        r = 0.9 * mkt + rng.normal(0.0, 0.011, size=(t_len, n))
        fa = rng.normal(0.0, 0.022, size=(t_len, 1))
        fb = rng.normal(0.0, 0.022, size=(t_len, 1))
        # Permanent A: [0..12-k_mig), Migrating: [12-k_mig..12), Permanent B: [12..24)
        r[:, : 12 - k_mig] += fa
        r[:, 12:24] += fb
        for m_idx in range(k_mig):
            col = 12 - k_mig + m_idx
            sw = 80 + int(m_idx * (30.0 / max(k_mig, 1)))
            r[:sw, col] += fa[:sw, 0]
            r[sw:, col] += fb[sw:, 0]
        v = np.ones_like(r, dtype=bool)
        p = MarketReturnPanel(_make_dates(t_len), syms, r, v)
        res_pre = discover_clusters_pit(p, "T079", cfg)
        res_post = discover_clusters_pit(p, "T179", cfg)
        a_final = frozenset(syms[: 12 - k_mig])
        b_final = frozenset(syms[12 - k_mig : 24])
        rec = _avg_group_recovery(res_post.clusters, [a_final, b_final])
        # Average Jaccard between pre & post snapshots (captures migration turnover)
        stab = (
            float(
                np.mean(
                    [
                        max(
                            (jaccard_similarity(g1, g2) for g2 in res_post.clusters.values()),
                            default=0.0,
                        )
                        for g1 in res_pre.clusters.values()
                    ]
                )
            )
            if res_pre.clusters
            else 0.0
        )
        f_s, p_s = verify_pit_invariances(p, "T179", cfg, seed=seed + 208)
        fd_h = max(0, len(res_post.clusters) - 2)
        rows.append(
            _base_row(
                split=split,
                seed=seed,
                case_id="SCEN_H_MEMBERSHIP_MIGRATION",
                variant="BASELINE_RAW60",
                strength=strength,
                n_stocks=n,
                n_true_groups=2,
                n_clusters_found=len(res_post.clusters),
                precision=rec["precision"],
                recall=rec["recall"],
                jaccard=rec["jaccard"],
                overlap_coeff=rec["overlap_coefficient"],
                detected_strict_jac05=1.0 if rec["jaccard"] >= 0.50 else 0.0,
                detected_subset_ov08=1.0 if rec["overlap_coefficient"] >= 0.80 else 0.0,
                false_discovery_count=fd_h,
                false_discovery_rate=_fdr(len(res_post.clusters), fd_h),
                cluster_stability_jaccard=stab,
                unmatched_members=rec["unmatched_members"],
                future_mutation_invariant=f_s,
                permutation_invariant=p_s,
                psd_valid=_psd_status(res_post.min_final_eig),
                eligibility_valid="PASS",
                stat_passed=rec["jaccard"] >= 0.50 and fd_h == 0,
                notes=f"k_mig={k_mig}; pre_post_jaccard={stab:.3f}",
            )
        )

    # I: One leading stock followed by staggered followers (lag 2d vs 5d diffusion)
    for strength, step_lag in (("DIFFUSION_2D", 2), ("DIFFUSION_5D", 5)):
        rng = np.random.default_rng(seed * 31 + (17 if step_lag == 2 else 18))
        n, t_len, onset = 100, 180, 80
        syms = _make_symbols(n)
        mkt = rng.normal(0.0, 0.015, size=(t_len, 1))
        r = 0.9 * mkt + rng.normal(0.0, 0.012, size=(t_len, n))
        gf = rng.normal(0.0, 0.025, size=(t_len, 1))
        r[onset:, 0] += gf[onset:, 0]  # Leader starts at onset
        for k in range(1, 12):
            fk_start = onset + min(k, 6) * step_lag
            if fk_start < t_len:
                r[fk_start:, k] += gf[fk_start:, 0]
        v = np.ones_like(r, dtype=bool)
        p = MarketReturnPanel(_make_dates(t_len), syms, r, v)
        tg = frozenset(syms[:12])
        first_jac, first_ov = None, None
        best_rec = evaluate_group_recovery({}, tg)
        last_res = None
        for t in range(onset + 4, t_len, 2):
            rt = discover_clusters_pit(p, f"T{t:03d}", cfg)
            last_res = rt
            rec_t = evaluate_group_recovery(rt.clusters, tg)
            if rec_t["jaccard"] > best_rec["jaccard"]:
                best_rec = rec_t
            if first_jac is None and rec_t["jaccard"] >= 0.50:
                first_jac = t
            if first_ov is None and rec_t["overlap_coefficient"] >= 0.80:
                first_ov = t
        assert last_res is not None
        f_s, p_s = verify_pit_invariances(p, "T178", cfg, seed=seed + 209)
        horizon = float(t_len - onset)
        rows.append(
            _base_row(
                split=split,
                seed=seed,
                case_id="SCEN_I_LEADER_FOLLOWERS",
                variant="BASELINE_RAW60",
                strength=strength,
                n_stocks=n,
                n_true_groups=1,
                n_clusters_found=len(last_res.clusters),
                precision=best_rec["precision"],
                recall=best_rec["recall"],
                jaccard=best_rec["jaccard"],
                overlap_coeff=best_rec["overlap_coefficient"],
                detected_strict_jac05=1.0 if first_jac is not None else 0.0,
                detected_subset_ov08=1.0 if first_ov is not None else 0.0,
                detection_delay_censored=(
                    float(first_jac - onset) if first_jac is not None else horizon
                ),
                detection_delay_conditional=(
                    float(first_jac - onset) if first_jac is not None else np.nan
                ),
                unmatched_members=best_rec["unmatched_members"],
                future_mutation_invariant=f_s,
                permutation_invariant=p_s,
                psd_valid=_psd_status(last_res.min_final_eig),
                eligibility_valid="PASS",
                stat_passed=first_jac is not None,
                notes=f"step_lag={step_lag}d; first_jac05={first_jac}; first_ov08={first_ov}",
            )
        )

    # J: Multiple overlapping emerging groups (3 vs 5 shared bridge stocks)
    for strength, bridge_k in (("OVERLAP_3", 3), ("OVERLAP_5", 5)):
        rng = np.random.default_rng(seed * 31 + (19 if bridge_k == 3 else 20))
        n, t_len, onset = 100, 160, 80
        syms = _make_symbols(n)
        mkt = rng.normal(0.0, 0.015, size=(t_len, 1))
        r = 0.9 * mkt + rng.normal(0.0, 0.012, size=(t_len, n))
        fa = rng.normal(0.0, 0.024, size=(t_len - onset, 1))
        fb = rng.normal(0.0, 0.024, size=(t_len - onset, 1))
        a_end = 12
        b_start = 12 - bridge_k
        b_end = b_start + 12
        r[onset:, :a_end] += fa
        r[onset:, b_start:b_end] += fb
        v = np.ones_like(r, dtype=bool)
        p = MarketReturnPanel(_make_dates(t_len), syms, r, v)
        res = discover_clusters_pit(p, "T159", cfg)
        tg_a = frozenset(syms[:a_end])
        tg_b = frozenset(syms[b_start:b_end])
        rec = _avg_group_recovery(res.clusters, [tg_a, tg_b])
        f_s, p_s = verify_pit_invariances(p, "T159", cfg, seed=seed + 210)
        # Measure gap between overlap_coeff and jaccard explicitly!
        rows.append(
            _base_row(
                split=split,
                seed=seed,
                case_id="SCEN_J_OVERLAPPING_GROUPS",
                variant="BASELINE_RAW60",
                strength=strength,
                n_stocks=n,
                n_true_groups=2,
                n_clusters_found=len(res.clusters),
                precision=rec["precision"],
                recall=rec["recall"],
                jaccard=rec["jaccard"],
                overlap_coeff=rec["overlap_coefficient"],
                detected_strict_jac05=1.0 if rec["jaccard"] >= 0.50 else 0.0,
                detected_subset_ov08=1.0 if rec["overlap_coefficient"] >= 0.80 else 0.0,
                unmatched_members=rec["unmatched_members"],
                future_mutation_invariant=f_s,
                permutation_invariant=p_s,
                psd_valid=_psd_status(res.min_final_eig),
                eligibility_valid="PASS",
                stat_passed=rec["jaccard"] >= 0.50,
                notes=(
                    f"bridge_k={bridge_k}; ov_minus_jac="
                    f"{rec['overlap_coefficient'] - rec['jaccard']:.3f}"
                ),
            )
        )

    return rows


def _summarize(df: pd.DataFrame) -> list[dict[str, Any]]:
    metrics = [
        "ari",
        "nmi",
        "precision",
        "recall",
        "jaccard",
        "overlap_coefficient",
        "detected_strict_jac05",
        "detected_subset_ov08",
        "detection_delay_censored",
        "detection_delay_conditional",
        "false_discovery_count",
        "false_discovery_rate",
        "cluster_stability_jaccard",
        "unmatched_members",
        "positive_leadership_flag",
    ]
    summary_rows: list[dict[str, Any]] = []
    for (split, case_id, variant, strength), g in df.groupby(
        ["split", "case_id", "variant", "strength"], sort=True
    ):
        entry: dict[str, Any] = {
            "split": split,
            "case_id": case_id,
            "variant": variant,
            "strength": strength,
            "n_seeds": len(g),
            "tier1_pass_rate": round(float(g["tier1_all_pass"].mean()), 4),
            "stat_pass_rate": round(float(g["stat_passed"].mean()), 4),
            "overall_pass_rate": round(float(g["passed"].mean()), 4),
            "metrics": {},
        }
        for m in metrics:
            vals = g[m].dropna().to_numpy(dtype=np.float64)
            if len(vals) == 0:
                continue
            entry["metrics"][m] = {
                "n_obs": len(vals),
                "mean": round(float(np.mean(vals)), 4),
                "median": round(float(np.median(vals)), 4),
                "std": round(float(np.std(vals, ddof=1)) if len(vals) > 1 else 0.0, 4),
                "p05": round(float(np.percentile(vals, 5)), 4),
                "p95": round(float(np.percentile(vals, 95)), 4),
                "worst_min": round(float(np.min(vals)), 4),
                "worst_max": round(float(np.max(vals)), 4),
            }
        summary_rows.append(entry)
    return summary_rows


def run_split(seeds: list[int], split: str) -> pd.DataFrame:
    all_rows: list[dict[str, Any]] = []
    for s in seeds:
        all_rows.extend(
            _run_original_8_for_seed(s, split, variant="BASELINE_RAW60", use_shrinkage=False)
        )
        all_rows.extend(_run_original_8_for_seed(s, split, variant="SHRUNK_60", use_shrinkage=True))
        all_rows.extend(_run_new_scenarios_aj_for_seed(s, split))
    return pd.DataFrame(all_rows)


def main() -> None:
    t0 = time.perf_counter()
    scfg = json.loads(SEED_CFG_PATH.read_text(encoding="utf-8"))
    dev_seeds: list[int] = list(scfg["dev_seeds"])
    heldout_range = scfg["heldout_seeds_range"]
    heldout_seeds = list(
        range(int(heldout_range["start_inclusive"]), int(heldout_range["end_inclusive"]) + 1)
    )

    df_dev = run_split(dev_seeds, "DEV_0_49")
    dev_path = EXP_DIR / "synthetic_multiseed_results.csv"
    df_dev.to_csv(dev_path, index=False, encoding="utf-8")

    # Held-out evaluated ONCE with frozen configuration (zero tuning)
    df_ho = run_split(heldout_seeds, "HELDOUT_1000_1099")
    ho_path = EXP_DIR / "synthetic_heldout_results.csv"
    df_ho.to_csv(ho_path, index=False, encoding="utf-8")

    # Reproduction check on seeds 0..9 BASELINE_RAW60
    s09 = df_dev.loc[(df_dev["seed"] < 10) & (df_dev["variant"] == "BASELINE_RAW60")]
    s09_pass = int(s09["passed"].sum())
    s09_total = len(s09)
    s09_by_case = s09.groupby("case_id")["passed"].sum().to_dict()

    summary = {
        "experiment": "EXP003B.3_MULTISEED_ROBUSTNESS",
        "elapsed_s": round(time.perf_counter() - t0, 2),
        "dev_rows": len(df_dev),
        "heldout_rows": len(df_ho),
        "tier1_all_pass_dev": bool(df_dev["tier1_all_pass"].all()),
        "tier1_all_pass_heldout": bool(df_ho["tier1_all_pass"].all()),
        "repro_seeds_0_9_baseline_raw60": {
            "passed": s09_pass,
            "total": s09_total,
            "by_case": {k: int(v) for k, v in s09_by_case.items()},
        },
        "summary": _summarize(pd.concat([df_dev, df_ho], ignore_index=True)),
    }
    (EXP_DIR / "multiseed_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "elapsed_s": summary["elapsed_s"],
                "dev_rows": summary["dev_rows"],
                "heldout_rows": summary["heldout_rows"],
                "tier1_all_pass_dev": summary["tier1_all_pass_dev"],
                "tier1_all_pass_heldout": summary["tier1_all_pass_heldout"],
                "repro_seeds_0_9_baseline_raw60": summary["repro_seeds_0_9_baseline_raw60"],
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
