"""Corrected research sample contract, quantile analysis, common-sample IC, benchmark alignment,
calendar-aware diagnostics, and deterministic rank-only zero canonicalization for EXP001C.

Resolves:
- EXP001-AUD-001: Enforces realized cross-section threshold & per-group validity in quantiles.
- EXP001-AUD-002: Uses identical cross-group evaluation date masks for Q1..QK means, spreads,
  and synchronized non-overlapping cumulative wealth curves so
  ``mean(top - bottom) == mean(top) - mean(bottom)`` holds exactly.
- EXP001-AUD-003: Computes both Native Sample and Common Sample (explicit date & symbol intersection
  across all factors; zero-lookahead decision-date common factor mask for quantile assignment).
- EXP001-AUD-004: Computes date-aligned 0050 benchmark returns & high/low excess returns alongside
  unconditional benchmark statistics without altering non-benchmark IC/quantile outputs.
- EXP001-AUD-005: Eliminates hardcoded ``n >= 3`` thresholds across correlation, autocorrelation,
  and turnover diagnostics; applies configurable ``diagnostics_min_cross_section_size``.
- EXP001-AUD-007: Reindexes rolling Rank IC on the full exchange trading calendar (preventing
  rolling windows from bridging multi-month unobserved gaps) and separates consecutive trading-day
  turnover from gap-spanning transitions.
- EXP001-AUD-008: Clarifies summary median column naming and adds ``benchmark_label`` exclusions.
- EXP001B FP Ranking Consistency: Applies deterministic, permutation-invariant, rank-only zero
  canonicalization (``|x| <= zero_return_rank_eps -> 0.0``) without altering raw return values.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

import numpy as np
import pandas as pd

from experiments.exp001_momentum.analysis import (
    SUPPORTED_QUANTILE_COUNTS,
    average_ranks,
    pearson_corr,
)
from experiments.exp001b_optimized.batch_loader import PITPanelBundle
from experiments.exp001b_optimized.engine import VectorizedFactorOutputs, VectorizedLabelOutputs

DEFAULT_ZERO_RETURN_RANK_EPS = 1e-12


def canonicalize_for_ranking(
    values: Sequence[float] | np.ndarray,
    *,
    zero_eps: float = DEFAULT_ZERO_RETURN_RANK_EPS,
) -> np.ndarray:
    """Return a rank-only copy where near-zero IEEE-754 artifacts map to exact ``0.0``.

    Properties:
    - Order-independent and 100% permutation-invariant (maps only the single point
      ``[-zero_eps, +zero_eps] -> 0.0``, never performs order-dependent pairwise clustering).
    - Preserves all economically distinct non-zero returns (e.g., ``1e-6``, ``1e-4``) untouched.
    - Never modifies the caller's original return array.
    """
    arr = np.array(values, dtype=np.float64, copy=True)
    if zero_eps > 0.0 and arr.size > 0:
        near_zero = np.isfinite(arr) & (np.abs(arr) <= zero_eps)
        arr[near_zero] = 0.0
    return arr


def spearman_corr_canonical(
    x: Sequence[float] | np.ndarray,
    y: Sequence[float] | np.ndarray,
    *,
    zero_eps: float = DEFAULT_ZERO_RETURN_RANK_EPS,
) -> float:
    """Exact Spearman rank correlation with average ties and rank-only zero canonicalization."""
    ax = np.asarray(x, dtype=np.float64)
    ay = np.asarray(y, dtype=np.float64)
    if ax.size != ay.size or ax.size < 2:
        return float("nan")
    mask = np.isfinite(ax) & np.isfinite(ay)
    ax = canonicalize_for_ranking(ax[mask], zero_eps=zero_eps)
    ay = canonicalize_for_ranking(ay[mask], zero_eps=zero_eps)
    if ax.size < 2:
        return float("nan")
    if float(np.min(ax)) == float(np.max(ax)) or float(np.min(ay)) == float(np.max(ay)):
        return float("nan")
    return pearson_corr(average_ranks(ax), average_ranks(ay))


@dataclass(frozen=True)
class SampleEligibilityMasks:
    """Explicit research sample contract separating decision-date vs ex-post masks."""

    # Decision-date masks (strictly zero future label access!)
    historical_universe_mask: np.ndarray  # [T_dec, S]
    decision_factor_mask: np.ndarray  # [F, T_dec, S]
    common_decision_factor_mask: np.ndarray  # [T_dec, S] (all factors valid at t)

    # Ex-post label availability masks
    forward_label_mask: np.ndarray  # [H, T_dec, S]
    benchmark_label_mask: np.ndarray  # [H, T_dec]

    # Ex-post evaluation masks
    native_valid_pair_mask: np.ndarray  # [F, H, T_dec, S]
    common_valid_pair_mask: np.ndarray  # [H, T_dec, S] (all factors & label valid)
    native_eval_date_mask: np.ndarray  # [F, H, T_dec] (n_valid_pair >= min_cs)
    common_eval_date_mask: np.ndarray  # [H, T_dec] (n_common_valid_pair >= min_cs)


def build_sample_eligibility_masks(
    panel: PITPanelBundle,
    factor_out: VectorizedFactorOutputs,
    label_out: VectorizedLabelOutputs,
    *,
    min_cross_section_size: int = 5,
    benchmark_symbol: str | None = "0050",
) -> SampleEligibilityMasks:
    """Build explicit decision-date and ex-post evaluation sample masks."""
    dec_idx = panel.decision_indices
    t_dec = len(dec_idx)
    f_len = len(factor_out.factor_names)
    h_len = len(label_out.horizons)

    hist_univ = panel.active_common_mask[dec_idx].copy()  # [T_dec, S]
    dec_f_mask = factor_out.valid_3d & np.isfinite(factor_out.values_3d) & hist_univ[None, :, :]
    common_dec_f = np.all(dec_f_mask, axis=0) if f_len > 0 else np.zeros_like(hist_univ)

    fwd_l_mask = label_out.valid_3d & np.isfinite(label_out.returns_3d) & hist_univ[None, :, :]

    # Extract benchmark label mask aligned by (horizon, decision_date)
    bm_mask = np.zeros((h_len, t_dec), dtype=bool)
    if benchmark_symbol and not label_out.labels_df.empty and "is_benchmark" in label_out.labels_df:
        bm_df = label_out.labels_df[label_out.labels_df["is_benchmark"].astype(bool)]
        dec_date_to_pos = {d: i for i, d in enumerate(panel.decision_dates)}
        h_to_idx = {h: i for i, h in enumerate(label_out.horizons)}
        for row in bm_df.itertuples(index=False):
            if bool(row.is_valid) and pd.notna(row.forward_return):
                d_pos = dec_date_to_pos.get(row.date)
                h_i = h_to_idx.get(int(row.horizon))
                if d_pos is not None and h_i is not None:
                    bm_mask[h_i, d_pos] = True

    native_pair = dec_f_mask[:, None, :, :] & fwd_l_mask[None, :, :, :]  # [F, H, T_dec, S]
    common_pair = common_dec_f[None, :, :] & fwd_l_mask  # [H, T_dec, S]

    native_eval_d = native_pair.sum(axis=3) >= min_cross_section_size  # [F, H, T_dec]
    common_eval_d = common_pair.sum(axis=2) >= min_cross_section_size  # [H, T_dec]

    return SampleEligibilityMasks(
        historical_universe_mask=hist_univ,
        decision_factor_mask=dec_f_mask,
        common_decision_factor_mask=common_dec_f,
        forward_label_mask=fwd_l_mask,
        benchmark_label_mask=bm_mask,
        native_valid_pair_mask=native_pair,
        common_valid_pair_mask=common_pair,
        native_eval_date_mask=native_eval_d,
        common_eval_date_mask=common_eval_d,
    )


def compute_ic_native_and_common(
    panel: PITPanelBundle,
    factor_out: VectorizedFactorOutputs,
    label_out: VectorizedLabelOutputs,
    masks: SampleEligibilityMasks,
    *,
    min_cross_section_size: int = 5,
    zero_return_rank_eps: float = DEFAULT_ZERO_RETURN_RANK_EPS,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Compute daily IC and summary tables for BOTH Native Sample and Common Sample modes."""
    dec_dates = panel.decision_dates
    t_dec = len(dec_dates)
    f_names = factor_out.factor_names
    horizons = label_out.horizons
    n_univ_arr = masks.historical_universe_mask.sum(axis=1).astype(np.int64)

    f_vals = factor_out.values_3d
    l_vals = label_out.returns_3d

    daily_frames: list[pd.DataFrame] = []
    for sample_mode in ("native", "common"):
        for f_i, fn in enumerate(f_names):
            fm = (
                masks.decision_factor_mask[f_i]
                if sample_mode == "native"
                else masks.common_decision_factor_mask
            )
            fv_mat = f_vals[f_i]
            n_vf_arr = fm.sum(axis=1).astype(np.int64)

            for h_i, h in enumerate(horizons):
                lm = masks.forward_label_mask[h_i]
                lv_mat = l_vals[h_i]
                pair_mask = (
                    masks.native_valid_pair_mask[f_i, h_i]
                    if sample_mode == "native"
                    else masks.common_valid_pair_mask[h_i]
                )
                n_vl_arr = lm.sum(axis=1).astype(np.int64)
                n_pair_arr = pair_mask.sum(axis=1).astype(np.int64)

                p_ic_arr = np.full(t_dec, np.nan, dtype=np.float64)
                s_ic_arr = np.full(t_dec, np.nan, dtype=np.float64)
                status_arr = np.full(t_dec, "INSUFFICIENT_SAMPLE_SIZE", dtype=object)
                status_arr[n_univ_arr == 0] = "NO_UNIVERSE"

                elig_d = np.flatnonzero((n_univ_arr > 0) & (n_pair_arr >= min_cross_section_size))
                for d_pos in elig_d:
                    m = pair_mask[d_pos]
                    x = fv_mat[d_pos, m]
                    y = lv_mat[d_pos, m]
                    x_can = canonicalize_for_ranking(x, zero_eps=zero_return_rank_eps)
                    y_can = canonicalize_for_ranking(y, zero_eps=zero_return_rank_eps)
                    if float(np.min(x)) == float(np.max(x)) or float(np.min(y)) == float(np.max(y)):
                        status_arr[d_pos] = "CONSTANT_INPUT"
                        continue
                    if float(np.min(x_can)) == float(np.max(x_can)) or float(
                        np.min(y_can)
                    ) == float(np.max(y_can)):
                        status_arr[d_pos] = "CONSTANT_INPUT"
                        continue
                    p_v = pearson_corr(x, y)
                    s_v = spearman_corr_canonical(x, y, zero_eps=zero_return_rank_eps)
                    p_ic_arr[d_pos] = p_v
                    s_ic_arr[d_pos] = s_v
                    status_arr[d_pos] = (
                        "VALID" if (np.isfinite(p_v) and np.isfinite(s_v)) else "INVALID_CORR"
                    )

                with np.errstate(divide="ignore", invalid="ignore"):
                    cov_arr = np.where(n_univ_arr > 0, n_pair_arr / n_univ_arr, np.nan)

                daily_frames.append(
                    pd.DataFrame(
                        {
                            "sample_mode": sample_mode,
                            "date": dec_dates,
                            "factor_name": fn,
                            "horizon": h,
                            "n_universe": n_univ_arr,
                            "n_valid_factor": n_vf_arr,
                            "n_valid_label": n_vl_arr,
                            "n_valid_pair": n_pair_arr,
                            "coverage": cov_arr,
                            "pearson_ic": p_ic_arr,
                            "spearman_ic": s_ic_arr,
                            "ic_status": status_arr,
                        }
                    )
                )

    daily_ic_df = (
        pd.concat(daily_frames, ignore_index=True)
        .sort_values(["sample_mode", "factor_name", "horizon", "date"], kind="mergesort")
        .reset_index(drop=True)
        if daily_frames
        else pd.DataFrame()
    )

    def _summarize_mode(mode: str, native_ref: pd.DataFrame | None = None) -> pd.DataFrame:
        rows: list[dict[str, object]] = []
        sub_mode = daily_ic_df[daily_ic_df["sample_mode"] == mode]
        for fn in f_names:
            for h in horizons:
                sub = sub_mode[(sub_mode["factor_name"] == fn) & (sub_mode["horizon"] == int(h))]
                val = sub[sub["ic_status"] == "VALID"]
                n_dates = len(val)
                tot_dates = len(sub)
                tot_obs = int(val["n_valid_pair"].sum()) if n_dates > 0 else 0
                if n_dates > 0:
                    pv = val["pearson_ic"].to_numpy(dtype=np.float64)
                    sv = val["spearman_ic"].to_numpy(dtype=np.float64)
                    mean_ic = float(np.mean(pv))
                    mean_ric = float(np.mean(sv))
                    std_ric = float(np.std(sv, ddof=1)) if n_dates >= 2 else float("nan")
                    icir = (
                        float(mean_ric / std_ric)
                        if (np.isfinite(std_ric) and std_ric > 0.0)
                        else float("nan")
                    )
                    pos_ratio = float(np.mean(sv > 0.0))
                    mean_cs = float(val["n_valid_pair"].mean())
                    min_cs = int(val["n_valid_pair"].min())
                    max_cs = int(val["n_valid_pair"].max())
                    mean_cov = float(val["coverage"].mean())
                    eff_start = val["date"].min()
                    eff_end = val["date"].max()
                    approx_non_ov = float(n_dates) / float(h)
                else:
                    mean_ic = mean_ric = std_ric = icir = pos_ratio = mean_cs = float("nan")
                    min_cs = max_cs = 0
                    mean_cov = float(sub["coverage"].mean()) if not sub.empty else float("nan")
                    eff_start = eff_end = None
                    approx_non_ov = 0.0

                row_d: dict[str, object] = {
                    "sample_mode": mode,
                    "factor_name": fn,
                    "horizon": int(h),
                    "mean_ic": mean_ic,
                    "mean_rank_ic": mean_ric,
                    "std_rank_ic": std_ric,
                    "rank_icir": icir,
                    "positive_rank_ic_ratio": pos_ratio,
                    "valid_obs_count": tot_obs,
                    "valid_eval_date_count": n_dates,
                    "total_decision_dates": tot_dates,
                    "mean_cross_section_size": mean_cs,
                    "min_cross_section_size": min_cs,
                    "max_cross_section_size": max_cs,
                    "mean_coverage": mean_cov,
                    "approx_non_overlapping_windows": approx_non_ov,
                    "effective_start_date": eff_start,
                    "effective_end_date": eff_end,
                }
                if native_ref is not None:
                    nr = native_ref[
                        (native_ref["factor_name"] == fn) & (native_ref["horizon"] == int(h))
                    ]
                    if not nr.empty:
                        nat_dates = int(nr.iloc[0]["valid_eval_date_count"])
                        nat_obs = int(nr.iloc[0]["valid_obs_count"])
                        row_d["coverage_loss_dates"] = nat_dates - n_dates
                        row_d["coverage_loss_obs_pct"] = (
                            float((nat_obs - tot_obs) / nat_obs) if nat_obs > 0 else float("nan")
                        )
                rows.append(row_d)
        return pd.DataFrame(rows)

    native_summary = _summarize_mode("native")
    common_summary = _summarize_mode("common", native_ref=native_summary)
    return daily_ic_df, native_summary, common_summary


def compute_corrected_quantile_returns(
    panel: PITPanelBundle,
    factor_out: VectorizedFactorOutputs,
    label_out: VectorizedLabelOutputs,
    masks: SampleEligibilityMasks,
    *,
    n_groups: int = 2,
    min_cross_section_size: int = 5,
    min_group_realized_count: int = 1,
    min_group_coverage: float = 0.0,
    zero_return_rank_eps: float = DEFAULT_ZERO_RETURN_RANK_EPS,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Corrected quantile return analysis resolving EXP001-AUD-001 and EXP001-AUD-002.

    1. Group membership is assigned STRICTLY at decision date ``t`` using ONLY decision-date
       factor values (native ``decision_factor_mask`` or common ``common_decision_factor_mask``),
       NEVER moving stocks based on future label availability.
    2. Ex-post evaluation enforces:
       - ``realized_total_valid_pairs >= min_cross_section_size``
       - Every group ``Q1..QK`` has ``valid_label_count >= min_group_realized_count``
       - Every group ``Q1..QK`` has ``(valid_label_count / assigned_count) >= min_group_coverage``
    3. All comparable summary statistics (``Q1..QK`` means, ``top_minus_bottom_spread``, and
       synchronized cumulative wealth) use the **exact same** ``is_eval_valid`` date mask,
       guaranteeing ``mean(top - bottom) == mean(top) - mean(bottom)``.
    """
    if n_groups not in SUPPORTED_QUANTILE_COUNTS:
        supported = sorted(SUPPORTED_QUANTILE_COUNTS)
        raise ValueError(f"Unsupported n_groups={n_groups}; supported values: {supported}")

    dec_dates = panel.decision_dates
    f_names = factor_out.factor_names
    horizons = label_out.horizons
    syms_arr = np.array(panel.symbols, dtype=object)

    f_vals = factor_out.values_3d
    l_vals = label_out.returns_3d
    min_q_req = max(int(min_cross_section_size), int(n_groups))
    expected_grp_set = set(range(1, n_groups + 1))

    daily_rows: list[dict[str, object]] = []
    summary_rows: list[dict[str, object]] = []

    for sample_mode in ("native", "common"):
        for f_i, fn in enumerate(f_names):
            fm = (
                masks.decision_factor_mask[f_i]
                if sample_mode == "native"
                else masks.common_decision_factor_mask
            )
            fv_mat = f_vals[f_i]
            valid_q_dates = np.flatnonzero(fm.sum(axis=1) >= min_q_req)

            # Step 1: Lock decision-date quantile membership (ZERO future label access!)
            locked: list[tuple[int, dict[int, np.ndarray], dict[int, str]]] = []
            for d_pos in valid_q_dates:
                s_idx_valid = np.flatnonzero(fm[d_pos])
                raw_vals = fv_mat[d_pos, s_idx_valid]
                can_vals = canonicalize_for_ranking(raw_vals, zero_eps=zero_return_rank_eps)
                if float(np.min(can_vals)) == float(np.max(can_vals)):
                    continue
                ranks = average_ranks(can_vals)
                n_cur = can_vals.size
                grps = np.minimum(
                    n_groups, np.floor((ranks - 1.0) * n_groups / n_cur).astype(int) + 1
                )
                if set(int(g) for g in grps) != expected_grp_set:
                    continue
                grp_sidx = {g: s_idx_valid[grps == g] for g in range(1, n_groups + 1)}
                grp_mem = {
                    g: ",".join(sorted(str(syms_arr[i]) for i in grp_sidx[g]))
                    for g in range(1, n_groups + 1)
                }
                locked.append((int(d_pos), grp_sidx, grp_mem))

            # Step 2: Ex-post evaluation across horizons using locked group assignments
            for h_i, h in enumerate(horizons):
                lm = masks.forward_label_mask[h_i]
                lv_mat = l_vals[h_i]

                fh_rows: list[dict[str, object]] = []
                for d_pos, grp_sidx, grp_mem in locked:
                    d_cur = dec_dates[d_pos]
                    group_means: dict[int, float] = {}
                    group_valid_cnts: dict[int, int] = {}
                    group_covs: dict[int, float] = {}
                    per_date_entries: list[dict[str, object]] = []
                    total_valid_pairs = 0

                    for g in range(1, n_groups + 1):
                        g_sidx = grp_sidx[g]
                        assigned_cnt = int(g_sidx.size)
                        v_mask = lm[d_pos, g_sidx]
                        valid_cnt = int(v_mask.sum())
                        missing_cnt = assigned_cnt - valid_cnt
                        cov_rate = valid_cnt / assigned_cnt if assigned_cnt > 0 else 0.0
                        missing_rate = missing_cnt / assigned_cnt if assigned_cnt > 0 else np.nan
                        total_valid_pairs += valid_cnt
                        group_valid_cnts[g] = valid_cnt
                        group_covs[g] = cov_rate

                        if valid_cnt > 0:
                            rets = lv_mat[d_pos, g_sidx[v_mask]]
                            mean_ret = float(np.mean(rets))
                            within_med_ret = float(np.median(rets))
                        else:
                            mean_ret = float("nan")
                            within_med_ret = float("nan")
                        group_means[g] = mean_ret
                        per_date_entries.append(
                            {
                                "sample_mode": sample_mode,
                                "date": d_cur,
                                "factor_name": fn,
                                "horizon": int(h),
                                "n_groups": n_groups,
                                "quantile_group": g,
                                "group_label": f"Q{g}",
                                "assigned_count": assigned_cnt,
                                "valid_label_count": valid_cnt,
                                "missing_label_count": missing_cnt,
                                "missing_label_rate": missing_rate,
                                "realized_total_valid_pairs": 0,  # filled below
                                "is_eval_valid": False,  # filled below
                                "eval_exclusion_reason": None,  # filled below
                                "mean_forward_return": mean_ret,
                                "within_group_median_return": within_med_ret,
                                "top_minus_bottom_spread": np.nan,
                                "members": grp_mem[g],
                            }
                        )

                    # Enforce realized sample validity across ALL groups simultaneously
                    all_groups_have_min = all(
                        group_valid_cnts[g] >= min_group_realized_count
                        for g in range(1, n_groups + 1)
                    )
                    all_groups_have_cov = all(
                        group_covs[g] >= min_group_coverage for g in range(1, n_groups + 1)
                    )
                    meets_cs = total_valid_pairs >= min_cross_section_size

                    if not all_groups_have_min:
                        eval_valid = False
                        eval_reason: str | None = "MISSING_QUANTILE_GROUP"
                    elif not meets_cs:
                        eval_valid = False
                        eval_reason = "INSUFFICIENT_REALIZED_CROSS_SECTION"
                    elif not all_groups_have_cov:
                        eval_valid = False
                        eval_reason = "BELOW_MIN_GROUP_COVERAGE"
                    else:
                        eval_valid = True
                        eval_reason = None

                    top_m = group_means[n_groups]
                    bot_m = group_means[1]
                    spread = (
                        float(top_m - bot_m)
                        if (np.isfinite(top_m) and np.isfinite(bot_m))
                        else float("nan")
                    )

                    for entry in per_date_entries:
                        entry["realized_total_valid_pairs"] = total_valid_pairs
                        entry["is_eval_valid"] = eval_valid
                        entry["eval_exclusion_reason"] = eval_reason
                        entry["top_minus_bottom_spread"] = spread
                        fh_rows.append(entry)
                        daily_rows.append(entry)

                # Summarize over the EXACT common is_eval_valid date mask across all groups!
                fh_df = pd.DataFrame(fh_rows) if fh_rows else pd.DataFrame()
                for g in range(1, n_groups + 1):
                    if fh_df.empty:
                        summary_rows.append(
                            {
                                "sample_mode": sample_mode,
                                "factor_name": fn,
                                "horizon": int(h),
                                "n_groups": n_groups,
                                "quantile_group": g,
                                "group_label": f"Q{g}",
                                "total_assigned_dates": 0,
                                "valid_eval_dates": 0,
                                "excluded_subthreshold_dates": 0,
                                "assigned_obs_eval": 0,
                                "valid_label_obs_eval": 0,
                                "missing_label_obs_eval": 0,
                                "missing_label_rate_eval": np.nan,
                                "missing_label_rate_all_assigned": np.nan,
                                "mean_forward_return": np.nan,
                                "median_of_daily_mean_return": np.nan,
                                "mean_of_daily_median_return": np.nan,
                                "mean_top_minus_bottom_spread": np.nan,
                                "median_top_minus_bottom_spread": np.nan,
                                "unfiltered_mean_spread_all_assigned": np.nan,
                            }
                        )
                        continue

                    sub_g_all = fh_df[fh_df["quantile_group"] == g]
                    sub_g_eval = sub_g_all[sub_g_all["is_eval_valid"].astype(bool)]
                    tot_dates = len(sub_g_all)
                    eval_dates = len(sub_g_eval)
                    excl_dates = tot_dates - eval_dates

                    ass_all = int(sub_g_all["assigned_count"].sum())
                    miss_all = int(sub_g_all["missing_label_count"].sum())
                    ass_eval = int(sub_g_eval["assigned_count"].sum()) if eval_dates > 0 else 0
                    val_eval = int(sub_g_eval["valid_label_count"].sum()) if eval_dates > 0 else 0
                    miss_eval = (
                        int(sub_g_eval["missing_label_count"].sum()) if eval_dates > 0 else 0
                    )

                    eval_means = sub_g_eval["mean_forward_return"].to_numpy(dtype=np.float64)
                    eval_wmeds = sub_g_eval["within_group_median_return"].to_numpy(dtype=np.float64)
                    eval_spreads = sub_g_eval["top_minus_bottom_spread"].to_numpy(dtype=np.float64)
                    unfilt_sp = sub_g_all["top_minus_bottom_spread"].dropna()

                    summary_rows.append(
                        {
                            "sample_mode": sample_mode,
                            "factor_name": fn,
                            "horizon": int(h),
                            "n_groups": n_groups,
                            "quantile_group": g,
                            "group_label": f"Q{g}",
                            "total_assigned_dates": tot_dates,
                            "valid_eval_dates": eval_dates,
                            "excluded_subthreshold_dates": excl_dates,
                            "assigned_obs_eval": ass_eval,
                            "valid_label_obs_eval": val_eval,
                            "missing_label_obs_eval": miss_eval,
                            "missing_label_rate_eval": (
                                float(miss_eval / ass_eval) if ass_eval > 0 else np.nan
                            ),
                            "missing_label_rate_all_assigned": (
                                float(miss_all / ass_all) if ass_all > 0 else np.nan
                            ),
                            "mean_forward_return": (
                                float(np.mean(eval_means)) if eval_dates > 0 else np.nan
                            ),
                            "median_of_daily_mean_return": (
                                float(np.median(eval_means)) if eval_dates > 0 else np.nan
                            ),
                            "mean_of_daily_median_return": (
                                float(np.mean(eval_wmeds)) if eval_dates > 0 else np.nan
                            ),
                            "mean_top_minus_bottom_spread": (
                                float(np.mean(eval_spreads)) if eval_dates > 0 else np.nan
                            ),
                            "median_top_minus_bottom_spread": (
                                float(np.median(eval_spreads)) if eval_dates > 0 else np.nan
                            ),
                            "unfiltered_mean_spread_all_assigned": (
                                float(unfilt_sp.mean()) if not unfilt_sp.empty else np.nan
                            ),
                        }
                    )

    daily_q_df = (
        pd.DataFrame(daily_rows)
        .sort_values(
            ["sample_mode", "factor_name", "horizon", "date", "quantile_group"], kind="mergesort"
        )
        .reset_index(drop=True)
        if daily_rows
        else pd.DataFrame()
    )
    summary_q_df = pd.DataFrame(summary_rows)
    return daily_q_df, summary_q_df


def compute_synchronized_non_overlapping_wealth(
    daily_quantile_df: pd.DataFrame,
    calendar_dates: Sequence[date],
    *,
    sample_mode: str,
    factor_name: str,
    horizon: int,
    n_groups: int,
) -> pd.DataFrame:
    """Compute non-overlapping cumulative wealth using an IDENTICAL schedule for all groups.

    Resolves EXP001-AUD-002: selects disjoint rebalance dates spaced by ``>= horizon`` trading
    sessions ONLY from ``is_eval_valid == True`` dates where EVERY group ``Q1..QK`` has a
    finite realized return. All groups compound over the exact same date sequence.
    """
    sub = daily_quantile_df[
        (daily_quantile_df["sample_mode"] == sample_mode)
        & (daily_quantile_df["factor_name"] == factor_name)
        & (daily_quantile_df["horizon"] == int(horizon))
        & (daily_quantile_df["is_eval_valid"].astype(bool))
    ].copy()
    if sub.empty:
        return pd.DataFrame(
            columns=["date", "group_label", "period_return", "cumulative_wealth", "rebalance_step"]
        )

    # Confirm all n_groups have finite returns on every candidate date
    pivot = sub.pivot(index="date", columns="quantile_group", values="mean_forward_return")
    expected_cols = list(range(1, n_groups + 1))
    if not all(c in pivot.columns for c in expected_cols):
        return pd.DataFrame(
            columns=["date", "group_label", "period_return", "cumulative_wealth", "rebalance_step"]
        )
    valid_pivot = pivot[expected_cols].dropna(how="any")
    if valid_pivot.empty:
        return pd.DataFrame(
            columns=["date", "group_label", "period_return", "cumulative_wealth", "rebalance_step"]
        )

    cal_idx = {d: i for i, d in enumerate(sorted(calendar_dates))}
    chosen_dates: list[date] = []
    last_idx: int | None = None
    for d in sorted(valid_pivot.index.tolist()):
        idx = cal_idx.get(d)
        if idx is None:
            continue
        if last_idx is None or (idx - last_idx) >= int(horizon):
            chosen_dates.append(d)
            last_idx = idx

    rows: list[dict[str, object]] = []
    for g in expected_cols:
        wealth = 1.0
        for step, d in enumerate(chosen_dates, start=1):
            ret = float(valid_pivot.loc[d, g])
            wealth *= 1.0 + ret
            rows.append(
                {
                    "date": d,
                    "group_label": f"Q{g}",
                    "period_return": ret,
                    "cumulative_wealth": wealth,
                    "rebalance_step": step,
                }
            )
    return pd.DataFrame(rows)


def compute_benchmark_aligned_comparison(
    daily_quantile_df: pd.DataFrame,
    labels_df: pd.DataFrame,
    *,
    factor_names: Sequence[str],
    horizons: Sequence[int],
    n_groups: int = 2,
    benchmark_symbol: str | None = "0050",
) -> pd.DataFrame:
    """Compute date-aligned benchmark returns & high/low quantile excess returns (EXP001-AUD-004).

    Never alters non-benchmark IC or quantile statistics; when a benchmark return is missing
    on an evaluation date, excludes that date ONLY from the paired benchmark comparison.
    """
    bm_df = (
        labels_df[labels_df["is_benchmark"].astype(bool)].copy()
        if ("is_benchmark" in labels_df.columns and not labels_df.empty)
        else pd.DataFrame()
    )
    bm_sym = (
        str(bm_df["symbol"].iloc[0])
        if not bm_df.empty
        else (str(benchmark_symbol) if benchmark_symbol else "N/A")
    )

    bm_by_h: dict[int, pd.DataFrame] = {}
    uncond_stats: dict[int, tuple[float, float, int]] = {}
    for h in horizons:
        sub_bm = bm_df[bm_df["horizon"] == int(h)] if not bm_df.empty else pd.DataFrame()
        valid_bm = (
            sub_bm[sub_bm["is_valid"].astype(bool) & sub_bm["forward_return"].notna()]
            if not sub_bm.empty
            else pd.DataFrame()
        )
        bm_by_h[int(h)] = (
            valid_bm[["date", "forward_return"]].rename(
                columns={"forward_return": "benchmark_return"}
            )
            if not valid_bm.empty
            else pd.DataFrame(columns=["date", "benchmark_return"])
        )
        uncond_stats[int(h)] = (
            float(valid_bm["forward_return"].mean()) if not valid_bm.empty else float("nan"),
            float(valid_bm["forward_return"].median()) if not valid_bm.empty else float("nan"),
            len(valid_bm),
        )

    rows: list[dict[str, object]] = []
    for sample_mode in ("native", "common"):
        for fn in factor_names:
            for h in horizons:
                u_mean, u_med, u_cnt = uncond_stats[int(h)]
                eval_q = daily_quantile_df[
                    (daily_quantile_df["sample_mode"] == sample_mode)
                    & (daily_quantile_df["factor_name"] == fn)
                    & (daily_quantile_df["horizon"] == int(h))
                    & (daily_quantile_df["is_eval_valid"].astype(bool))
                ]
                top_df = eval_q[eval_q["quantile_group"] == n_groups][
                    ["date", "mean_forward_return"]
                ].rename(columns={"mean_forward_return": "high_q_return"})
                bot_df = eval_q[eval_q["quantile_group"] == 1][
                    ["date", "mean_forward_return"]
                ].rename(columns={"mean_forward_return": "low_q_return"})

                paired_q = top_df.merge(bot_df, on="date", how="inner")
                total_eval_d = len(paired_q)
                merged = paired_q.merge(bm_by_h[int(h)], on="date", how="inner")
                matched_d = len(merged)
                missing_bm_d = total_eval_d - matched_d

                if matched_d > 0:
                    bm_mean = float(merged["benchmark_return"].mean())
                    bm_med = float(merged["benchmark_return"].median())
                    hi_mean = float(merged["high_q_return"].mean())
                    lo_mean = float(merged["low_q_return"].mean())
                    hi_exc = float((merged["high_q_return"] - merged["benchmark_return"]).mean())
                    lo_exc = float((merged["low_q_return"] - merged["benchmark_return"]).mean())
                    eff_s = merged["date"].min()
                    eff_e = merged["date"].max()
                else:
                    bm_mean = bm_med = hi_mean = lo_mean = hi_exc = lo_exc = float("nan")
                    eff_s = eff_e = None

                rows.append(
                    {
                        "sample_mode": sample_mode,
                        "benchmark_symbol": bm_sym,
                        "factor_name": fn,
                        "horizon": int(h),
                        "unconditional_benchmark_mean": u_mean,
                        "unconditional_benchmark_median": u_med,
                        "unconditional_benchmark_dates": u_cnt,
                        "aligned_benchmark_mean": bm_mean,
                        "aligned_benchmark_median": bm_med,
                        "high_quantile_mean": hi_mean,
                        "low_quantile_mean": lo_mean,
                        "high_quantile_excess_return": hi_exc,
                        "low_quantile_excess_return": lo_exc,
                        "benchmark_matched_dates": matched_d,
                        "benchmark_missing_dates": missing_bm_d,
                        "effective_start_date": eff_s,
                        "effective_end_date": eff_e,
                    }
                )
    return pd.DataFrame(rows)


def compute_calendar_aware_rolling_ic(
    daily_ic_df: pd.DataFrame,
    calendar_dates: Sequence[date],
    *,
    sample_mode: str,
    factor_name: str,
    horizon: int,
    window: int = 20,
    min_periods: int = 5,
) -> pd.DataFrame:
    """Compute exchange-calendar-aware rolling mean Rank IC (EXP001-AUD-007).

    Reindexes daily Rank IC onto the full exchange trading calendar (preserving ``NaN``
    on missing/subthreshold dates) BEFORE computing the rolling window so long unobserved
    gaps NEVER bridge across months.
    """
    sub = daily_ic_df[
        (daily_ic_df["sample_mode"] == sample_mode)
        & (daily_ic_df["factor_name"] == factor_name)
        & (daily_ic_df["horizon"] == int(horizon))
    ]
    cal_idx = pd.Index(sorted(calendar_dates), name="date")
    if sub.empty:
        return pd.DataFrame(
            {"date": cal_idx, "spearman_ic": np.nan, "rolling_mean_rank_ic": np.nan}
        )

    valid = sub[sub["ic_status"] == "VALID"].set_index("date")["spearman_ic"]
    reindexed = valid.reindex(cal_idx)
    rolled = reindexed.rolling(window=int(window), min_periods=int(min_periods)).mean()
    # Mask rolling output on days where the day itself had no valid IC so gaps render as breaks
    rolled_masked = rolled.where(reindexed.notna(), np.nan)
    return pd.DataFrame(
        {
            "date": cal_idx,
            "spearman_ic": reindexed.to_numpy(dtype=np.float64),
            "rolling_mean_rank_ic": rolled_masked.to_numpy(dtype=np.float64),
        }
    )


@dataclass(frozen=True)
class Exp001CDiagnostics:
    """Consistent diagnostics honoring configurable thresholds and calendar gap semantics."""

    factor_correlation_matrix: pd.DataFrame
    factor_correlation_dates: pd.DataFrame
    rank_autocorrelation_df: pd.DataFrame
    top_group_turnover_df: pd.DataFrame
    subperiod_ic_df: pd.DataFrame
    pairwise_common_ic_df: pd.DataFrame
    exclusions_df: pd.DataFrame
    sample_size_dist_df: pd.DataFrame
    diagnostics_dict: dict[str, Any]


def compute_consistent_diagnostics(
    panel: PITPanelBundle,
    factor_out: VectorizedFactorOutputs,
    label_out: VectorizedLabelOutputs,
    masks: SampleEligibilityMasks,
    daily_ic_df: pd.DataFrame,
    daily_quantile_df: pd.DataFrame,
    *,
    min_cross_section_size: int = 5,
    diagnostics_min_cross_section_size: int = 5,
    n_groups: int = 2,
    zero_return_rank_eps: float = DEFAULT_ZERO_RETURN_RANK_EPS,
) -> Exp001CDiagnostics:
    """Compute diagnostics without hardcoded ``n >= 3`` thresholds or cross-gap turnover bias."""
    f_names = factor_out.factor_names
    horizons = label_out.horizons
    f_vals = factor_out.values_3d
    f_mask = masks.decision_factor_mask
    t_dec = len(panel.decision_dates)
    dec_idx = panel.decision_indices
    min_diag = int(diagnostics_min_cross_section_size)

    # 1. Cross-sectional Factor Correlation Matrix (honoring configurable min_diag threshold!)
    corr_data: dict[str, dict[str, float]] = {fn: {} for fn in f_names}
    corr_cnts: dict[str, dict[int, int]] = {fn: {} for fn in f_names}
    for i, f1 in enumerate(f_names):
        for j, f2 in enumerate(f_names):
            if i == j:
                valid_d = int((f_mask[i].sum(axis=1) >= min_diag).sum())
                corr_data[f1][f2] = 1.0 if valid_d > 0 else float("nan")
                corr_cnts[f1][f2] = valid_d
                continue
            both_m = f_mask[i] & f_mask[j]
            elig = np.flatnonzero(both_m.sum(axis=1) >= min_diag)
            cs: list[float] = []
            for d_pos in elig:
                m = both_m[d_pos]
                c = spearman_corr_canonical(
                    f_vals[i, d_pos, m], f_vals[j, d_pos, m], zero_eps=zero_return_rank_eps
                )
                if np.isfinite(c):
                    cs.append(c)
            corr_data[f1][f2] = float(np.mean(cs)) if cs else float("nan")
            corr_cnts[f1][f2] = len(cs)
    corr_df = pd.DataFrame(corr_data, index=list(f_names), columns=list(f_names))
    corr_cnt_df = pd.DataFrame(corr_cnts, index=list(f_names), columns=list(f_names))

    # 2. Rank Autocorrelation (lag-1 and lag-5 exact exchange trading sessions, n >= min_diag!)
    autocorr_rows: list[dict[str, object]] = []
    idx_to_pos = {int(ti): pos for pos, ti in enumerate(dec_idx)}
    for f_i, fn in enumerate(f_names):
        for lag in (1, 5):
            lag_corrs: list[float] = []
            for d_pos in range(t_dec):
                prev_ti = int(dec_idx[d_pos]) - lag
                prev_pos = idx_to_pos.get(prev_ti)
                if prev_pos is None:
                    continue
                both_m = f_mask[f_i, d_pos] & f_mask[f_i, prev_pos]
                if int(both_m.sum()) >= min_diag:
                    c = spearman_corr_canonical(
                        f_vals[f_i, d_pos, both_m],
                        f_vals[f_i, prev_pos, both_m],
                        zero_eps=zero_return_rank_eps,
                    )
                    if np.isfinite(c):
                        lag_corrs.append(c)
            autocorr_rows.append(
                {
                    "factor_name": fn,
                    "lag_trading_days": lag,
                    "min_cross_section_size": min_diag,
                    "mean_rank_autocorrelation": (
                        float(np.mean(lag_corrs)) if lag_corrs else float("nan")
                    ),
                    "valid_pairs": len(lag_corrs),
                }
            )
    rank_autocorr_df = pd.DataFrame(autocorr_rows)

    # 3. Top-Group Membership Turnover: distinguish consecutive trading sessions vs gap jumps!
    cal_idx = {d: i for i, d in enumerate(panel.all_trading_days)}
    ref_h = int(min(horizons)) if horizons else 1
    turnover_rows: list[dict[str, object]] = []
    for sample_mode in ("native", "common"):
        for fn in f_names:
            top_sub = daily_quantile_df[
                (daily_quantile_df["sample_mode"] == sample_mode)
                & (daily_quantile_df["factor_name"] == fn)
                & (daily_quantile_df["horizon"] == ref_h)
                & (daily_quantile_df["quantile_group"] == n_groups)
            ].sort_values("date")

            consec_turnovers: list[float] = []
            gap_transitions = 0
            max_gap_sessions = 0
            prev_set: set[str] | None = None
            prev_cal_i: int | None = None
            for row in top_sub.itertuples(index=False):
                cur_set = {s for s in str(row.members or "").split(",") if s}
                cur_cal_i = cal_idx.get(row.date)
                if prev_set is not None and prev_cal_i is not None and cur_cal_i is not None:
                    delta = cur_cal_i - prev_cal_i
                    if delta == 1:
                        denom = max(len(cur_set), len(prev_set))
                        if denom > 0:
                            consec_turnovers.append(1.0 - (len(cur_set & prev_set) / denom))
                    elif delta > 1:
                        gap_transitions += 1
                        max_gap_sessions = max(max_gap_sessions, delta)
                prev_set = cur_set
                prev_cal_i = cur_cal_i

            turnover_rows.append(
                {
                    "sample_mode": sample_mode,
                    "factor_name": fn,
                    "n_groups": n_groups,
                    "top_group": f"Q{n_groups}",
                    "consecutive_session_transitions": len(consec_turnovers),
                    "mean_consecutive_daily_turnover": (
                        float(np.mean(consec_turnovers)) if consec_turnovers else float("nan")
                    ),
                    "median_consecutive_daily_turnover": (
                        float(np.median(consec_turnovers)) if consec_turnovers else float("nan")
                    ),
                    "gap_spanning_transitions_excluded": gap_transitions,
                    "max_unobserved_gap_sessions": max_gap_sessions,
                }
            )
    turnover_df = pd.DataFrame(turnover_rows)

    # 4. Pairwise Common Sample IC (e.g., MOM_20 ∩ MOM_60) for deeper Simpson's Paradox context
    pair_common_rows: list[dict[str, object]] = []
    if len(f_names) >= 2:
        for i in range(len(f_names)):
            for j in range(i + 1, len(f_names)):
                f1, f2 = f_names[i], f_names[j]
                pair_label = f"{f1}_∩_{f2}"
                fm_pair = f_mask[i] & f_mask[j]
                for h_i, h in enumerate(horizons):
                    pm = fm_pair & masks.forward_label_mask[h_i]
                    elig = np.flatnonzero(pm.sum(axis=1) >= min_cross_section_size)
                    ic1_list: list[float] = []
                    ic2_list: list[float] = []
                    for d_pos in elig:
                        m = pm[d_pos]
                        y = label_out.returns_3d[h_i, d_pos, m]
                        c1 = spearman_corr_canonical(
                            f_vals[i, d_pos, m], y, zero_eps=zero_return_rank_eps
                        )
                        c2 = spearman_corr_canonical(
                            f_vals[j, d_pos, m], y, zero_eps=zero_return_rank_eps
                        )
                        if np.isfinite(c1) and np.isfinite(c2):
                            ic1_list.append(c1)
                            ic2_list.append(c2)
                    pair_common_rows.append(
                        {
                            "pair": pair_label,
                            "factor_a": f1,
                            "factor_b": f2,
                            "horizon": int(h),
                            "valid_eval_dates": len(ic1_list),
                            "factor_a_mean_rank_ic": (
                                float(np.mean(ic1_list)) if ic1_list else float("nan")
                            ),
                            "factor_b_mean_rank_ic": (
                                float(np.mean(ic2_list)) if ic2_list else float("nan")
                            ),
                        }
                    )
    pairwise_common_df = pd.DataFrame(pair_common_rows)

    # 5. Subperiod IC (Native & Common across 2024H1, 2024H2, 2025)
    subperiod_rows: list[dict[str, object]] = []
    if not daily_ic_df.empty:

        def _sp(d: date) -> str:
            if d.year == 2024:
                return "2024H1" if d.month <= 6 else "2024H2"
            return str(d.year)

        ic_sp = daily_ic_df.copy()
        ic_sp["subperiod"] = ic_sp["date"].map(_sp)
        for sample_mode in ("native", "common"):
            for sp in sorted(ic_sp["subperiod"].unique().tolist()):
                for fn in f_names:
                    for h in horizons:
                        sub = ic_sp[
                            (ic_sp["sample_mode"] == sample_mode)
                            & (ic_sp["subperiod"] == sp)
                            & (ic_sp["factor_name"] == fn)
                            & (ic_sp["horizon"] == int(h))
                        ]
                        val = sub[sub["ic_status"] == "VALID"]
                        n_v = len(val)
                        subperiod_rows.append(
                            {
                                "sample_mode": sample_mode,
                                "subperiod": sp,
                                "factor_name": fn,
                                "horizon": int(h),
                                "valid_eval_dates": n_v,
                                "total_dates": len(sub),
                                "mean_ic": float(val["pearson_ic"].mean()) if n_v > 0 else np.nan,
                                "mean_rank_ic": (
                                    float(val["spearman_ic"].mean()) if n_v > 0 else np.nan
                                ),
                                "mean_cross_section_size": (
                                    float(val["n_valid_pair"].mean()) if n_v > 0 else np.nan
                                ),
                            }
                        )
    subperiod_df = pd.DataFrame(subperiod_rows)

    # 6. Complete Exclusions Breakdown including ``benchmark_label`` (EXP001-AUD-008)
    delist_by_sym: dict[str, date] = {}
    if not panel.security_master_df.empty:
        for row in panel.security_master_df.itertuples(index=False):
            dl = getattr(row, "delisting_date", None)
            if dl is not None and pd.notna(dl):
                delist_by_sym[str(row.symbol).strip()] = (
                    dl.date() if isinstance(dl, pd.Timestamp) else dl
                )
    max_px_by_sym: dict[str, date] = {}
    if not panel.daily_prices_df.empty:
        for sym, grp in panel.daily_prices_df.groupby("symbol"):
            max_px_by_sym[str(sym).strip()] = grp["date"].max()

    excl_rows: list[dict[str, object]] = []
    if not factor_out.result.universe_exclusions_df.empty:
        for (reason, sym), grp in factor_out.result.universe_exclusions_df.groupby(
            ["exclusion_reason", "symbol"], sort=True
        ):
            excl_rows.append(
                {
                    "stage": "universe",
                    "item": "universe_membership",
                    "symbol": str(sym),
                    "reason": str(reason),
                    "diagnostic_category": "NON_COMMON_STOCK_OR_MARKET",
                    "count": len(grp),
                    "min_date": grp["date"].min(),
                    "max_date": grp["date"].max(),
                }
            )

    invalid_f = factor_out.result.factors_df[
        ~factor_out.result.factors_df["is_valid"].astype(bool)
    ].copy()
    if not invalid_f.empty:

        def _f_cat(row: pd.Series) -> str:
            reason = str(row["exclusion_reason"])
            sym = str(row["symbol"]).strip()
            d = row["date"]
            if reason == "MISSING_ENDPOINT_DATA":
                dl = delist_by_sym.get(sym)
                mx = max_px_by_sym.get(sym)
                if dl is not None and mx is not None and mx < d < dl and (dl - mx).days <= 30:
                    return "PRE_DELISTING_TRADING_CESSATION"
                if mx is not None and d > mx:
                    return "HISTORICAL_DATA_BOUNDARY"
                return "MISSING_MARKET_DATA"
            if reason in {"INSUFFICIENT_LOOKBACK", "INSUFFICIENT_LISTING_HISTORY"}:
                return "INSUFFICIENT_LOOKBACK"
            if reason in {"UNSUPPORTED_CORPORATE_ACTION", "INVALID_CORPORATE_ACTION"}:
                return "UNSUPPORTED_CORPORATE_ACTION"
            return reason

        invalid_f["diagnostic_category"] = invalid_f.apply(_f_cat, axis=1)
        for (fn, sym, reason, dcat), grp in invalid_f.groupby(
            ["factor_name", "symbol", "exclusion_reason", "diagnostic_category"], sort=True
        ):
            excl_rows.append(
                {
                    "stage": "factor",
                    "item": str(fn),
                    "symbol": str(sym),
                    "reason": str(reason),
                    "diagnostic_category": str(dcat),
                    "count": len(grp),
                    "min_date": grp["date"].min(),
                    "max_date": grp["date"].max(),
                }
            )

    def _append_label_exclusions(lbl_sub: pd.DataFrame, stage_name: str) -> None:
        inv_l = lbl_sub[~lbl_sub["is_valid"].astype(bool)].copy()
        if inv_l.empty:
            return

        def _l_cat(row: pd.Series) -> str:
            reason = str(row["exclusion_reason"])
            sym = str(row["symbol"]).strip()
            target_d = row["exit_date"] if reason == "MISSING_EXIT_PRICE" else row["entry_date"]
            dl = delist_by_sym.get(sym)
            mx = max_px_by_sym.get(sym)
            if reason in {"MISSING_EXIT_PRICE", "MISSING_ENTRY_PRICE"}:
                if dl is not None and target_d is not None and target_d >= dl:
                    return "DELISTED_BEFORE_EXECUTION"
                if (
                    dl is not None
                    and mx is not None
                    and target_d is not None
                    and mx < target_d < dl
                    and (dl - mx).days <= 30
                ):
                    return "PRE_DELISTING_TRADING_CESSATION"
                if mx is not None and target_d is not None and target_d > mx:
                    return "HISTORICAL_DATA_BOUNDARY"
                return reason
            if reason in {"CALENDAR_BOUNDARY_ENTRY", "CALENDAR_BOUNDARY_EXIT"}:
                return "HISTORICAL_DATA_BOUNDARY"
            return reason

        inv_l["diagnostic_category"] = inv_l.apply(_l_cat, axis=1)
        for (h, sym, reason, dcat), grp in inv_l.groupby(
            ["horizon", "symbol", "exclusion_reason", "diagnostic_category"], sort=True
        ):
            excl_rows.append(
                {
                    "stage": stage_name,
                    "item": f"FWD_{int(h)}D",
                    "symbol": str(sym),
                    "reason": str(reason),
                    "diagnostic_category": str(dcat),
                    "count": len(grp),
                    "min_date": grp["date"].min(),
                    "max_date": grp["date"].max(),
                }
            )

    if not label_out.labels_df.empty:
        is_bm = label_out.labels_df["is_benchmark"].astype(bool)
        _append_label_exclusions(label_out.labels_df[~is_bm], "label")
        _append_label_exclusions(label_out.labels_df[is_bm], "benchmark_label")

    exclusions_df = pd.DataFrame(
        excl_rows,
        columns=[
            "stage",
            "item",
            "symbol",
            "reason",
            "diagnostic_category",
            "count",
            "min_date",
            "max_date",
        ],
    )

    # 7. Cross-sectional sample size distribution
    dist_rows: list[dict[str, object]] = []
    for sample_mode in ("native", "common"):
        for fn in f_names:
            for h in horizons:
                sub = daily_ic_df[
                    (daily_ic_df["sample_mode"] == sample_mode)
                    & (daily_ic_df["factor_name"] == fn)
                    & (daily_ic_df["horizon"] == int(h))
                ]
                for n_val, cnt in sub["n_valid_pair"].value_counts().sort_index().items():
                    dist_rows.append(
                        {
                            "sample_mode": sample_mode,
                            "factor_name": fn,
                            "horizon": int(h),
                            "n_valid_pair": int(n_val),
                            "date_count": int(cnt),
                        }
                    )
    dist_df = pd.DataFrame(dist_rows)

    diag_dict: dict[str, Any] = {
        "diagnostics_min_cross_section_size": min_diag,
        "zero_return_rank_eps": zero_return_rank_eps,
        "exclusion_totals_by_stage": (
            exclusions_df.groupby("stage")["count"].sum().to_dict()
            if not exclusions_df.empty
            else {}
        ),
    }
    return Exp001CDiagnostics(
        factor_correlation_matrix=corr_df,
        factor_correlation_dates=corr_cnt_df,
        rank_autocorrelation_df=rank_autocorr_df,
        top_group_turnover_df=turnover_df,
        subperiod_ic_df=subperiod_df,
        pairwise_common_ic_df=pairwise_common_df,
        exclusions_df=exclusions_df,
        sample_size_dist_df=dist_df,
        diagnostics_dict=diag_dict,
    )
