"""Cross-sectional IC, quantile analysis, and factor diagnostics for EXP001.

Strict methodological invariants:
- Daily cross-sectional correlations ONLY (never pool dates & symbols globally).
- Average rank for ties; return ``NaN`` when either series is constant or ``n < 2``.
- Quantile group membership depends EXCLUSIVELY on valid factor values known at
  decision date ``t`` (NEVER on future label availability).
- Non-overlapping rebalance cumulative curves (never naively compound overlapping
  multi-day forward returns).
- All group returns are research statistics without execution costs.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

import numpy as np
import pandas as pd

SUPPORTED_QUANTILE_COUNTS: frozenset[int] = frozenset({2, 3, 5})


def average_ranks(values: np.ndarray) -> np.ndarray:
    """Compute 1-based average ranks with exact tie handling (equivalent to scipy rankdata)."""
    arr = np.asarray(values, dtype=np.float64)
    n = arr.size
    if n == 0:
        return np.empty(0, dtype=np.float64)
    order = np.argsort(arr, kind="mergesort")
    sorted_vals = arr[order]
    ranks = np.empty(n, dtype=np.float64)
    i = 0
    while i < n:
        j = i + 1
        while j < n and sorted_vals[j] == sorted_vals[i]:
            j += 1
        avg_rank = 0.5 * ((i + 1) + j)
        ranks[order[i:j]] = avg_rank
        i = j
    return ranks


def pearson_corr(x: Sequence[float] | np.ndarray, y: Sequence[float] | np.ndarray) -> float:
    """Compute exact Pearson correlation; returns ``NaN`` if ``n < 2`` or either input constant."""
    ax = np.asarray(x, dtype=np.float64)
    ay = np.asarray(y, dtype=np.float64)
    if ax.size != ay.size or ax.size < 2:
        return float("nan")
    mask = np.isfinite(ax) & np.isfinite(ay)
    ax = ax[mask]
    ay = ay[mask]
    if ax.size < 2:
        return float("nan")
    dx = ax - float(np.mean(ax))
    dy = ay - float(np.mean(ay))
    # Constant-vector check using exact min==max to avoid float cancellation artifacts
    if float(np.min(ax)) == float(np.max(ax)) or float(np.min(ay)) == float(np.max(ay)):
        return float("nan")
    denom = float(np.sqrt(np.sum(dx * dx) * np.sum(dy * dy)))
    if not np.isfinite(denom) or denom <= 0.0:
        return float("nan")
    val = float(np.sum(dx * dy) / denom)
    return float(np.clip(val, -1.0, 1.0))


def spearman_corr(x: Sequence[float] | np.ndarray, y: Sequence[float] | np.ndarray) -> float:
    """Compute exact Spearman rank correlation using average ranks for ties."""
    ax = np.asarray(x, dtype=np.float64)
    ay = np.asarray(y, dtype=np.float64)
    if ax.size != ay.size or ax.size < 2:
        return float("nan")
    mask = np.isfinite(ax) & np.isfinite(ay)
    ax = ax[mask]
    ay = ay[mask]
    if ax.size < 2:
        return float("nan")
    if float(np.min(ax)) == float(np.max(ax)) or float(np.min(ay)) == float(np.max(ay)):
        return float("nan")
    return pearson_corr(average_ranks(ax), average_ranks(ay))


def assign_cross_sectional_quantiles(
    factor_values: pd.Series,
    n_groups: int,
    *,
    min_cross_section_size: int = 5,
) -> tuple[pd.Series, str]:
    """Assign cross-sectional quantile groups ``1..n_groups`` strictly from decision-date factors.

    ``factor_values`` must be indexed by ``symbol`` and contain ONLY observations known at
    decision date ``t`` (never filtered by future label availability).
    Returns ``(group_series, status)`` where ``status`` is ``"VALID"``,
    ``"INSUFFICIENT_SAMPLE_SIZE"``, or ``"QUANTILE_TIE_DEGENERATE"``.
    """
    if n_groups not in SUPPORTED_QUANTILE_COUNTS:
        supported = sorted(SUPPORTED_QUANTILE_COUNTS)
        raise ValueError(f"Unsupported n_groups={n_groups}; supported values: {supported}")

    clean = factor_values.dropna()
    clean = clean[np.isfinite(clean.to_numpy(dtype=np.float64))]
    n = len(clean)
    min_required = max(int(min_cross_section_size), int(n_groups))
    if n < min_required:
        return pd.Series(dtype="Int64"), "INSUFFICIENT_SAMPLE_SIZE"

    vals = clean.to_numpy(dtype=np.float64)
    if float(np.min(vals)) == float(np.max(vals)):
        return pd.Series(dtype="Int64"), "QUANTILE_TIE_DEGENERATE"

    ranks = average_ranks(vals)
    # Deterministic tie-preserving bucket mapping: Q1 (lowest) .. QK (highest).
    groups = np.minimum(n_groups, np.floor((ranks - 1.0) * n_groups / n).astype(int) + 1)
    distinct = set(int(g) for g in groups)
    expected = set(range(1, n_groups + 1))
    if distinct != expected:
        return pd.Series(dtype="Int64"), "QUANTILE_TIE_DEGENERATE"

    return pd.Series(groups, index=clean.index, dtype="Int64", name="quantile_group"), "VALID"


def compute_daily_ic(
    factors_df: pd.DataFrame,
    labels_df: pd.DataFrame,
    *,
    min_cross_section_size: int = 5,
    factor_names: Sequence[str] | None = None,
    horizons: Sequence[int] | None = None,
) -> pd.DataFrame:
    """Calculate daily cross-sectional Pearson IC and Spearman Rank IC per factor & horizon."""
    stock_labels = (
        labels_df[~labels_df["is_benchmark"].astype(bool)].copy()
        if ("is_benchmark" in labels_df.columns and not labels_df.empty)
        else labels_df.copy()
    )

    f_names = (
        list(factor_names)
        if factor_names is not None
        else sorted(factors_df["factor_name"].dropna().unique().tolist())
    )
    h_list = (
        [int(h) for h in horizons]
        if horizons is not None
        else sorted(int(h) for h in stock_labels["horizon"].dropna().unique().tolist())
    )
    all_dates = sorted(factors_df["date"].dropna().unique().tolist())

    # Pre-index factor and label slices for deterministic, fast lookup
    factor_by_df: dict[tuple[date, str], pd.DataFrame] = {}
    if not factors_df.empty:
        for (d, fn), grp in factors_df.groupby(["date", "factor_name"], sort=False):
            factor_by_df[(d, str(fn))] = grp

    label_by_dh: dict[tuple[date, int], pd.DataFrame] = {}
    if not stock_labels.empty:
        for (d, h), grp in stock_labels.groupby(["date", "horizon"], sort=False):
            label_by_dh[(d, int(h))] = grp

    rows: list[dict[str, object]] = []
    for fn in f_names:
        for h in h_list:
            for d in all_dates:
                f_grp = factor_by_df.get((d, fn))
                l_grp = label_by_dh.get((d, h))
                n_univ = len(f_grp) if f_grp is not None else 0
                if f_grp is None or f_grp.empty:
                    rows.append(
                        {
                            "date": d,
                            "factor_name": fn,
                            "horizon": h,
                            "n_universe": 0,
                            "n_valid_factor": 0,
                            "n_valid_label": 0,
                            "n_valid_pair": 0,
                            "coverage": np.nan,
                            "pearson_ic": np.nan,
                            "spearman_ic": np.nan,
                            "ic_status": "NO_UNIVERSE",
                        }
                    )
                    continue

                f_valid = f_grp[f_grp["is_valid"].astype(bool) & f_grp["value"].notna()][
                    ["symbol", "value"]
                ]
                n_valid_f = len(f_valid)

                if l_grp is None or l_grp.empty:
                    n_valid_l = 0
                    merged = pd.DataFrame(columns=["symbol", "value", "forward_return"])
                else:
                    l_valid = l_grp[
                        l_grp["is_valid"].astype(bool) & l_grp["forward_return"].notna()
                    ][["symbol", "forward_return"]]
                    n_valid_l = len(l_valid)
                    merged = f_valid.merge(l_valid, on="symbol", how="inner")

                n_pair = len(merged)
                cov = (n_pair / n_univ) if n_univ > 0 else np.nan

                if n_pair < min_cross_section_size:
                    p_ic = float("nan")
                    s_ic = float("nan")
                    status = "INSUFFICIENT_SAMPLE_SIZE"
                else:
                    fv = merged["value"].to_numpy(dtype=np.float64)
                    lv = merged["forward_return"].to_numpy(dtype=np.float64)
                    if float(np.min(fv)) == float(np.max(fv)) or float(np.min(lv)) == float(
                        np.max(lv)
                    ):
                        p_ic = float("nan")
                        s_ic = float("nan")
                        status = "CONSTANT_INPUT"
                    else:
                        p_ic = pearson_corr(fv, lv)
                        s_ic = spearman_corr(fv, lv)
                        status = (
                            "VALID" if (np.isfinite(p_ic) and np.isfinite(s_ic)) else "INVALID_CORR"
                        )

                rows.append(
                    {
                        "date": d,
                        "factor_name": fn,
                        "horizon": h,
                        "n_universe": n_univ,
                        "n_valid_factor": n_valid_f,
                        "n_valid_label": n_valid_l,
                        "n_valid_pair": n_pair,
                        "coverage": cov,
                        "pearson_ic": p_ic,
                        "spearman_ic": s_ic,
                        "ic_status": status,
                    }
                )

    cols = [
        "date",
        "factor_name",
        "horizon",
        "n_universe",
        "n_valid_factor",
        "n_valid_label",
        "n_valid_pair",
        "coverage",
        "pearson_ic",
        "spearman_ic",
        "ic_status",
    ]
    if not rows:
        return pd.DataFrame(columns=cols)
    return (
        pd.DataFrame(rows, columns=cols)
        .sort_values(["factor_name", "horizon", "date"], kind="mergesort")
        .reset_index(drop=True)
    )


def summarize_ic(
    daily_ic_df: pd.DataFrame,
    *,
    factor_names: Sequence[str],
    horizons: Sequence[int],
) -> pd.DataFrame:
    """Summarize daily cross-sectional IC across ALL factor-horizon combinations."""
    rows: list[dict[str, object]] = []
    for fn in factor_names:
        for h in horizons:
            sub = daily_ic_df[
                (daily_ic_df["factor_name"] == fn) & (daily_ic_df["horizon"] == int(h))
            ]
            valid = sub[sub["ic_status"] == "VALID"]
            n_eval_dates = len(valid)
            total_dates = len(sub)
            total_valid_obs = int(valid["n_valid_pair"].sum()) if n_eval_dates > 0 else 0

            if n_eval_dates > 0:
                p_vals = valid["pearson_ic"].to_numpy(dtype=np.float64)
                s_vals = valid["spearman_ic"].to_numpy(dtype=np.float64)
                mean_ic = float(np.mean(p_vals))
                mean_rank_ic = float(np.mean(s_vals))
                std_rank_ic = float(np.std(s_vals, ddof=1)) if n_eval_dates >= 2 else float("nan")
                rank_icir = (
                    float(mean_rank_ic / std_rank_ic)
                    if (np.isfinite(std_rank_ic) and std_rank_ic > 0.0)
                    else float("nan")
                )
                pos_ratio = float(np.mean(s_vals > 0.0))
                mean_cs = float(valid["n_valid_pair"].mean())
                min_cs = int(valid["n_valid_pair"].min())
                max_cs = int(valid["n_valid_pair"].max())
                mean_cov = float(valid["coverage"].mean())
                eff_non_overlap = float(n_eval_dates) / float(h)
            else:
                mean_ic = float("nan")
                mean_rank_ic = float("nan")
                std_rank_ic = float("nan")
                rank_icir = float("nan")
                pos_ratio = float("nan")
                mean_cs = float("nan")
                min_cs = 0
                max_cs = 0
                mean_cov = float(sub["coverage"].mean()) if not sub.empty else float("nan")
                eff_non_overlap = 0.0

            rows.append(
                {
                    "factor_name": fn,
                    "horizon": int(h),
                    "mean_ic": mean_ic,
                    "mean_rank_ic": mean_rank_ic,
                    "std_rank_ic": std_rank_ic,
                    "rank_icir": rank_icir,
                    "positive_rank_ic_ratio": pos_ratio,
                    "valid_obs_count": total_valid_obs,
                    "valid_eval_date_count": n_eval_dates,
                    "total_decision_dates": total_dates,
                    "mean_cross_section_size": mean_cs,
                    "min_cross_section_size": min_cs,
                    "max_cross_section_size": max_cs,
                    "mean_coverage": mean_cov,
                    "approx_non_overlapping_windows": eff_non_overlap,
                }
            )

    return pd.DataFrame(rows)


def compute_quantile_returns(
    factors_df: pd.DataFrame,
    labels_df: pd.DataFrame,
    *,
    n_groups: int = 2,
    min_cross_section_size: int = 5,
    factor_names: Sequence[str] | None = None,
    horizons: Sequence[int] | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Compute cross-sectional quantile forward returns and top-minus-bottom spreads.

    Group membership is determined STRICTLY from decision-date factor values BEFORE
    looking at forward label availability.
    Returns ``(daily_quantile_df, quantile_summary_df)``.
    """
    if n_groups not in SUPPORTED_QUANTILE_COUNTS:
        supported = sorted(SUPPORTED_QUANTILE_COUNTS)
        raise ValueError(f"Unsupported n_groups={n_groups}; supported values: {supported}")

    stock_labels = (
        labels_df[~labels_df["is_benchmark"].astype(bool)].copy()
        if ("is_benchmark" in labels_df.columns and not labels_df.empty)
        else labels_df.copy()
    )
    f_names = (
        list(factor_names)
        if factor_names is not None
        else sorted(factors_df["factor_name"].dropna().unique().tolist())
    )
    h_list = (
        [int(h) for h in horizons]
        if horizons is not None
        else sorted(int(h) for h in stock_labels["horizon"].dropna().unique().tolist())
    )
    all_dates = sorted(factors_df["date"].dropna().unique().tolist())

    factor_by_df: dict[tuple[date, str], pd.DataFrame] = {}
    if not factors_df.empty:
        for (d, fn), grp in factors_df.groupby(["date", "factor_name"], sort=False):
            factor_by_df[(d, str(fn))] = grp

    label_by_dh: dict[tuple[date, int], pd.DataFrame] = {}
    if not stock_labels.empty:
        for (d, h), grp in stock_labels.groupby(["date", "horizon"], sort=False):
            label_by_dh[(d, int(h))] = grp

    # Step 1: Assign quantile membership strictly from decision-date factors (zero label access!)
    assignments_by_df: dict[tuple[date, str], tuple[pd.Series, str]] = {}
    for fn in f_names:
        for d in all_dates:
            f_grp = factor_by_df.get((d, fn))
            if f_grp is None or f_grp.empty:
                assignments_by_df[(d, fn)] = (pd.Series(dtype="Int64"), "NO_UNIVERSE")
                continue
            valid_f = f_grp[f_grp["is_valid"].astype(bool) & f_grp["value"].notna()]
            f_series = pd.Series(
                valid_f["value"].to_numpy(dtype=np.float64),
                index=valid_f["symbol"].astype(str).tolist(),
            )
            assignments_by_df[(d, fn)] = assign_cross_sectional_quantiles(
                f_series,
                n_groups=n_groups,
                min_cross_section_size=min_cross_section_size,
            )

    # Step 2: Join locked group assignments with forward returns per horizon
    daily_rows: list[dict[str, object]] = []
    for fn in f_names:
        for h in h_list:
            for d in all_dates:
                grp_series, assign_status = assignments_by_df[(d, fn)]
                if assign_status != "VALID":
                    continue
                l_grp = label_by_dh.get((d, h))
                l_map: dict[str, tuple[bool, float]] = {}
                if l_grp is not None and not l_grp.empty:
                    for row in l_grp.itertuples(index=False):
                        sym = str(row.symbol).strip()
                        ok = bool(row.is_valid) and pd.notna(row.forward_return)
                        val = float(row.forward_return) if ok else float("nan")
                        l_map[sym] = (ok, val)

                group_means: dict[int, float] = {}
                per_date_entries: list[dict[str, object]] = []
                for g in range(1, n_groups + 1):
                    members = [str(s) for s in grp_series[grp_series == g].index.tolist()]
                    assigned_cnt = len(members)
                    valid_rets = [
                        l_map[s][1] for s in members if s in l_map and l_map[s][0] is True
                    ]
                    valid_cnt = len(valid_rets)
                    missing_cnt = assigned_cnt - valid_cnt
                    missing_rate = (missing_cnt / assigned_cnt) if assigned_cnt > 0 else np.nan
                    mean_ret = float(np.mean(valid_rets)) if valid_cnt > 0 else float("nan")
                    med_ret = float(np.median(valid_rets)) if valid_cnt > 0 else float("nan")
                    group_means[g] = mean_ret
                    per_date_entries.append(
                        {
                            "date": d,
                            "factor_name": fn,
                            "horizon": h,
                            "n_groups": n_groups,
                            "quantile_group": g,
                            "group_label": f"Q{g}",
                            "assigned_count": assigned_cnt,
                            "valid_label_count": valid_cnt,
                            "missing_label_count": missing_cnt,
                            "missing_label_rate": missing_rate,
                            "mean_forward_return": mean_ret,
                            "median_forward_return": med_ret,
                            "top_minus_bottom_spread": np.nan,
                            "members": ",".join(sorted(members)),
                        }
                    )

                top_m = group_means.get(n_groups, float("nan"))
                bot_m = group_means.get(1, float("nan"))
                spread = (
                    float(top_m - bot_m)
                    if (np.isfinite(top_m) and np.isfinite(bot_m))
                    else float("nan")
                )
                for entry in per_date_entries:
                    entry["top_minus_bottom_spread"] = spread
                    daily_rows.append(entry)

    daily_cols = [
        "date",
        "factor_name",
        "horizon",
        "n_groups",
        "quantile_group",
        "group_label",
        "assigned_count",
        "valid_label_count",
        "missing_label_count",
        "missing_label_rate",
        "mean_forward_return",
        "median_forward_return",
        "top_minus_bottom_spread",
        "members",
    ]
    daily_q_df = (
        pd.DataFrame(daily_rows, columns=daily_cols)
        .sort_values(["factor_name", "horizon", "date", "quantile_group"], kind="mergesort")
        .reset_index(drop=True)
        if daily_rows
        else pd.DataFrame(columns=daily_cols)
    )

    # Summarize per (factor_name, horizon, quantile_group)
    sum_rows: list[dict[str, object]] = []
    for fn in f_names:
        for h in h_list:
            sub_fh = daily_q_df[
                (daily_q_df["factor_name"] == fn) & (daily_q_df["horizon"] == int(h))
            ]
            for g in range(1, n_groups + 1):
                sub_g = sub_fh[sub_fh["quantile_group"] == g]
                valid_means = sub_g["mean_forward_return"].dropna()
                valid_meds = sub_g["median_forward_return"].dropna()
                valid_spreads = sub_g["top_minus_bottom_spread"].dropna()
                assigned_total = int(sub_g["assigned_count"].sum()) if not sub_g.empty else 0
                valid_obs = int(sub_g["valid_label_count"].sum()) if not sub_g.empty else 0
                missing_obs = int(sub_g["missing_label_count"].sum()) if not sub_g.empty else 0
                sum_rows.append(
                    {
                        "factor_name": fn,
                        "horizon": int(h),
                        "n_groups": n_groups,
                        "quantile_group": g,
                        "group_label": f"Q{g}",
                        "valid_dates": len(valid_means),
                        "assigned_obs_count": assigned_total,
                        "valid_label_obs_count": valid_obs,
                        "missing_label_obs_count": missing_obs,
                        "missing_label_rate": (
                            float(missing_obs / assigned_total) if assigned_total > 0 else np.nan
                        ),
                        "mean_forward_return": (
                            float(valid_means.mean()) if not valid_means.empty else np.nan
                        ),
                        "median_forward_return": (
                            float(valid_meds.mean()) if not valid_meds.empty else np.nan
                        ),
                        "mean_top_minus_bottom_spread": (
                            float(valid_spreads.mean()) if not valid_spreads.empty else np.nan
                        ),
                        "median_top_minus_bottom_spread": (
                            float(valid_spreads.median()) if not valid_spreads.empty else np.nan
                        ),
                        "valid_spread_dates": len(valid_spreads),
                    }
                )

    summary_q_df = pd.DataFrame(sum_rows)
    return daily_q_df, summary_q_df


def compute_non_overlapping_cumulative_returns(
    daily_quantile_df: pd.DataFrame,
    calendar_dates: Sequence[date],
    *,
    factor_name: str,
    horizon: int,
) -> pd.DataFrame:
    """Compute documented non-overlapping rebalance cumulative return series per quantile group.

    Selects disjoint rebalance dates spaced by ``horizon`` trading sessions along the exchange
    calendar so holding periods ``(T+1 open -> T+1+h open)`` NEVER overlap.
    Explicitly represents research statistics WITHOUT execution costs.
    """
    sub = daily_quantile_df[
        (daily_quantile_df["factor_name"] == factor_name)
        & (daily_quantile_df["horizon"] == int(horizon))
    ].copy()
    if sub.empty:
        return pd.DataFrame(
            columns=["date", "group_label", "period_return", "cumulative_wealth", "rebalance_step"]
        )

    cal_idx = {d: i for i, d in enumerate(sorted(calendar_dates))}
    avail_dates = sorted(sub["date"].unique().tolist())
    # Pick non-overlapping decision dates spaced by >= horizon trading sessions
    chosen_dates: list[date] = []
    last_idx: int | None = None
    for d in avail_dates:
        idx = cal_idx.get(d)
        if idx is None:
            continue
        if last_idx is None or (idx - last_idx) >= int(horizon):
            chosen_dates.append(d)
            last_idx = idx

    sub_non_ov = sub[sub["date"].isin(chosen_dates)].sort_values(
        ["quantile_group", "date"], kind="mergesort"
    )
    rows: list[dict[str, object]] = []
    for grp_label, gdf in sub_non_ov.groupby("group_label", sort=True):
        wealth = 1.0
        step = 0
        for row in gdf.itertuples(index=False):
            ret = float(row.mean_forward_return)
            if not np.isfinite(ret):
                continue
            step += 1
            wealth *= 1.0 + ret
            rows.append(
                {
                    "date": row.date,
                    "group_label": str(grp_label),
                    "period_return": ret,
                    "cumulative_wealth": wealth,
                    "rebalance_step": step,
                }
            )
    return pd.DataFrame(rows)


@dataclass(frozen=True)
class FactorDiagnosticsBundle:
    """Complete factor & dataset diagnostics for reporting and persistence."""

    factor_correlation_matrix: pd.DataFrame
    rank_autocorrelation_df: pd.DataFrame
    top_group_turnover_df: pd.DataFrame
    subperiod_ic_df: pd.DataFrame
    exclusions_df: pd.DataFrame
    sample_size_distribution_df: pd.DataFrame
    benchmark_summary_df: pd.DataFrame
    diagnostics_dict: dict[str, Any]


def compute_factor_diagnostics(
    factors_df: pd.DataFrame,
    labels_df: pd.DataFrame,
    daily_ic_df: pd.DataFrame,
    daily_quantile_df: pd.DataFrame,
    universe_exclusions_df: pd.DataFrame,
    *,
    factor_names: Sequence[str],
    horizons: Sequence[int],
    n_groups: int = 2,
    security_master_full: pd.DataFrame | None = None,
    daily_prices_full: pd.DataFrame | None = None,
    calendar_dates: Sequence[date] | None = None,
) -> FactorDiagnosticsBundle:
    """Compute factor correlations, autocorrelation, turnover, subperiods, and exclusions."""
    # 1. Cross-sectional factor correlation matrix (mean of daily Spearman correlations)
    corr_data: dict[str, dict[str, float]] = {fn: {} for fn in factor_names}
    valid_factors = factors_df[factors_df["is_valid"].astype(bool) & factors_df["value"].notna()]
    pivot_f = (
        valid_factors.pivot_table(
            index=["date", "symbol"], columns="factor_name", values="value", aggfunc="first"
        )
        if not valid_factors.empty
        else pd.DataFrame(columns=list(factor_names))
    )
    for f1 in factor_names:
        for f2 in factor_names:
            if f1 == f2:
                corr_data[f1][f2] = 1.0
                continue
            if f1 not in pivot_f.columns or f2 not in pivot_f.columns:
                corr_data[f1][f2] = float("nan")
                continue
            daily_corrs: list[float] = []
            for _d, grp in pivot_f[[f1, f2]].dropna().groupby(level="date"):
                if len(grp) >= 3:
                    c = spearman_corr(
                        grp[f1].to_numpy(dtype=np.float64), grp[f2].to_numpy(dtype=np.float64)
                    )
                    if np.isfinite(c):
                        daily_corrs.append(c)
            corr_data[f1][f2] = float(np.mean(daily_corrs)) if daily_corrs else float("nan")
    factor_corr_df = pd.DataFrame(corr_data, index=list(factor_names), columns=list(factor_names))

    # 2. Rank autocorrelation (lag 1 & lag 5 trading sessions)
    autocorr_rows: list[dict[str, object]] = []
    cal_list = (
        sorted(calendar_dates)
        if calendar_dates is not None
        else sorted(factors_df["date"].dropna().unique().tolist())
    )
    for fn in factor_names:
        sub_f = valid_factors[valid_factors["factor_name"] == fn]
        by_date: dict[date, pd.Series] = {}
        for d, grp in sub_f.groupby("date", sort=False):
            by_date[d] = pd.Series(
                grp["value"].to_numpy(dtype=np.float64), index=grp["symbol"].astype(str)
            )
        for lag in (1, 5):
            lag_corrs: list[float] = []
            for idx in range(lag, len(cal_list)):
                d_cur = cal_list[idx]
                d_prev = cal_list[idx - lag]
                s_cur = by_date.get(d_cur)
                s_prev = by_date.get(d_prev)
                if s_cur is None or s_prev is None:
                    continue
                common = s_cur.index.intersection(s_prev.index)
                if len(common) >= 3:
                    c = spearman_corr(
                        s_cur.loc[common].to_numpy(dtype=np.float64),
                        s_prev.loc[common].to_numpy(dtype=np.float64),
                    )
                    if np.isfinite(c):
                        lag_corrs.append(c)
            autocorr_rows.append(
                {
                    "factor_name": fn,
                    "lag_trading_days": lag,
                    "mean_rank_autocorrelation": (
                        float(np.mean(lag_corrs)) if lag_corrs else float("nan")
                    ),
                    "valid_pairs": len(lag_corrs),
                }
            )
    rank_autocorr_df = pd.DataFrame(autocorr_rows)

    # 3. Top-group membership turnover (using horizon=min(horizons) since group membership is
    # identical across horizons for a given (date, factor_name))
    turnover_rows: list[dict[str, object]] = []
    ref_h = int(min(horizons)) if horizons else 1
    for fn in factor_names:
        top_sub = daily_quantile_df[
            (daily_quantile_df["factor_name"] == fn)
            & (daily_quantile_df["horizon"] == ref_h)
            & (daily_quantile_df["quantile_group"] == n_groups)
        ].sort_values("date")
        prev_set: set[str] | None = None
        daily_turnovers: list[float] = []
        for row in top_sub.itertuples(index=False):
            cur_set = {s for s in str(row.members or "").split(",") if s}
            if prev_set is not None and (cur_set or prev_set):
                denom = max(len(cur_set), len(prev_set))
                t_val = 1.0 - (len(cur_set & prev_set) / denom)
                daily_turnovers.append(t_val)
            prev_set = cur_set
        turnover_rows.append(
            {
                "factor_name": fn,
                "n_groups": n_groups,
                "top_group": f"Q{n_groups}",
                "mean_daily_turnover": (
                    float(np.mean(daily_turnovers)) if daily_turnovers else float("nan")
                ),
                "median_daily_turnover": (
                    float(np.median(daily_turnovers)) if daily_turnovers else float("nan")
                ),
                "transitions": len(daily_turnovers),
            }
        )
    top_turnover_df = pd.DataFrame(turnover_rows)

    # 4. Subperiod IC statistics (2024H1, 2024H2, 2025)
    subperiod_rows: list[dict[str, object]] = []
    if not daily_ic_df.empty:

        def _subperiod_label(d: date) -> str:
            if d.year == 2024:
                return "2024H1" if d.month <= 6 else "2024H2"
            return str(d.year)

        ic_with_sp = daily_ic_df.copy()
        ic_with_sp["subperiod"] = ic_with_sp["date"].map(_subperiod_label)
        for sp in sorted(ic_with_sp["subperiod"].unique().tolist()):
            for fn in factor_names:
                for h in horizons:
                    sub = ic_with_sp[
                        (ic_with_sp["subperiod"] == sp)
                        & (ic_with_sp["factor_name"] == fn)
                        & (ic_with_sp["horizon"] == int(h))
                    ]
                    val = sub[sub["ic_status"] == "VALID"]
                    n_val = len(val)
                    subperiod_rows.append(
                        {
                            "subperiod": sp,
                            "factor_name": fn,
                            "horizon": int(h),
                            "valid_eval_dates": n_val,
                            "total_dates": len(sub),
                            "mean_ic": float(val["pearson_ic"].mean()) if n_val > 0 else np.nan,
                            "mean_rank_ic": (
                                float(val["spearman_ic"].mean()) if n_val > 0 else np.nan
                            ),
                            "mean_cross_section_size": (
                                float(val["n_valid_pair"].mean()) if n_val > 0 else np.nan
                            ),
                        }
                    )
    subperiod_df = pd.DataFrame(subperiod_rows)

    # 5. Exclusion diagnostics (with post-hoc attribution for delisting / dataset boundary)
    delist_by_sym: dict[str, date] = {}
    if security_master_full is not None and not security_master_full.empty:
        for row in security_master_full.itertuples(index=False):
            dl = getattr(row, "delisting_date", None)
            if dl is not None and pd.notna(dl):
                delist_by_sym[str(row.symbol).strip()] = (
                    dl.date() if isinstance(dl, pd.Timestamp) else dl
                )

    max_px_date_by_sym: dict[str, date] = {}
    if daily_prices_full is not None and not daily_prices_full.empty:
        for sym, grp in daily_prices_full.groupby(daily_prices_full["symbol"].astype(str)):
            max_px_date_by_sym[str(sym).strip()] = grp["date"].max()

    excl_rows: list[dict[str, object]] = []
    # 5a. Universe-level exclusions (e.g. ETF 0050)
    if not universe_exclusions_df.empty:
        for (reason, sym), grp in universe_exclusions_df.groupby(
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

    # 5b. Factor-level exclusions
    invalid_f = factors_df[~factors_df["is_valid"].astype(bool)].copy()
    if not invalid_f.empty:

        def _attr_factor_cat(row: pd.Series) -> str:
            reason = str(row["exclusion_reason"])
            sym = str(row["symbol"]).strip()
            d = row["date"]
            if reason == "MISSING_ENDPOINT_DATA":
                dl = delist_by_sym.get(sym)
                max_d = max_px_date_by_sym.get(sym)
                if (
                    dl is not None
                    and max_d is not None
                    and max_d < d < dl
                    and (dl - max_d).days <= 30
                ):
                    return "PRE_DELISTING_TRADING_CESSATION"
                if max_d is not None and d > max_d:
                    return "HISTORICAL_DATA_BOUNDARY"
                return "MISSING_MARKET_DATA"
            if reason in {"INSUFFICIENT_LOOKBACK", "INSUFFICIENT_LISTING_HISTORY"}:
                return "INSUFFICIENT_LOOKBACK"
            if reason in {"UNSUPPORTED_CORPORATE_ACTION", "INVALID_CORPORATE_ACTION"}:
                return "UNSUPPORTED_CORPORATE_ACTION"
            return reason

        invalid_f["diagnostic_category"] = invalid_f.apply(_attr_factor_cat, axis=1)
        for (fn, sym, reason, diag_cat), grp in invalid_f.groupby(
            ["factor_name", "symbol", "exclusion_reason", "diagnostic_category"], sort=True
        ):
            excl_rows.append(
                {
                    "stage": "factor",
                    "item": str(fn),
                    "symbol": str(sym),
                    "reason": str(reason),
                    "diagnostic_category": str(diag_cat),
                    "count": len(grp),
                    "min_date": grp["date"].min(),
                    "max_date": grp["date"].max(),
                }
            )

    # 5c. Label-level exclusions (common stocks only)
    stock_labels = (
        labels_df[~labels_df["is_benchmark"].astype(bool)]
        if ("is_benchmark" in labels_df.columns and not labels_df.empty)
        else labels_df
    )
    invalid_l = stock_labels[~stock_labels["is_valid"].astype(bool)].copy()
    if not invalid_l.empty:

        def _attr_label_cat(row: pd.Series) -> str:
            reason = str(row["exclusion_reason"])
            sym = str(row["symbol"]).strip()
            exit_d = row["exit_date"]
            entry_d = row["entry_date"]
            dl = delist_by_sym.get(sym)
            max_d = max_px_date_by_sym.get(sym)
            if reason in {"MISSING_EXIT_PRICE", "MISSING_ENTRY_PRICE"}:
                target_d = exit_d if reason == "MISSING_EXIT_PRICE" else entry_d
                if dl is not None and target_d is not None and target_d >= dl:
                    return "DELISTED_BEFORE_EXECUTION"
                if (
                    dl is not None
                    and max_d is not None
                    and target_d is not None
                    and max_d < target_d < dl
                    and (dl - max_d).days <= 30
                ):
                    return "PRE_DELISTING_TRADING_CESSATION"
                if max_d is not None and target_d is not None and target_d > max_d:
                    return "HISTORICAL_DATA_BOUNDARY"
                return reason
            if reason in {"CALENDAR_BOUNDARY_ENTRY", "CALENDAR_BOUNDARY_EXIT"}:
                return "HISTORICAL_DATA_BOUNDARY"
            return reason

        invalid_l["diagnostic_category"] = invalid_l.apply(_attr_label_cat, axis=1)
        for (h, sym, reason, diag_cat), grp in invalid_l.groupby(
            ["horizon", "symbol", "exclusion_reason", "diagnostic_category"], sort=True
        ):
            excl_rows.append(
                {
                    "stage": "label",
                    "item": f"FWD_{int(h)}D",
                    "symbol": str(sym),
                    "reason": str(reason),
                    "diagnostic_category": str(diag_cat),
                    "count": len(grp),
                    "min_date": grp["date"].min(),
                    "max_date": grp["date"].max(),
                }
            )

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

    # 6. Daily cross-sectional sample-size distribution per factor & horizon
    dist_rows: list[dict[str, object]] = []
    for fn in factor_names:
        for h in horizons:
            sub = daily_ic_df[
                (daily_ic_df["factor_name"] == fn) & (daily_ic_df["horizon"] == int(h))
            ]
            vc = sub["n_valid_pair"].value_counts().sort_index()
            for n_val, cnt in vc.items():
                dist_rows.append(
                    {
                        "factor_name": fn,
                        "horizon": int(h),
                        "n_valid_pair": int(n_val),
                        "date_count": int(cnt),
                    }
                )
    sample_size_dist_df = pd.DataFrame(dist_rows)

    # 7. Benchmark (0050) forward return summary (completely separate from stock rankings)
    bm_rows: list[dict[str, object]] = []
    if "is_benchmark" in labels_df.columns:
        bm_df = labels_df[labels_df["is_benchmark"].astype(bool)]
        if not bm_df.empty:
            bm_sym = str(bm_df["symbol"].iloc[0])
            for h in horizons:
                sub_bm = bm_df[bm_df["horizon"] == int(h)]
                val_bm = sub_bm[sub_bm["is_valid"].astype(bool) & sub_bm["forward_return"].notna()]
                bm_rows.append(
                    {
                        "benchmark_symbol": bm_sym,
                        "horizon": int(h),
                        "valid_dates": len(val_bm),
                        "total_dates": len(sub_bm),
                        "mean_forward_return": (
                            float(val_bm["forward_return"].mean()) if not val_bm.empty else np.nan
                        ),
                        "median_forward_return": (
                            float(val_bm["forward_return"].median()) if not val_bm.empty else np.nan
                        ),
                    }
                )
    benchmark_summary_df = pd.DataFrame(bm_rows)

    diagnostics_dict: dict[str, Any] = {
        "factor_exclusion_totals_by_category": (
            exclusions_df[exclusions_df["stage"] == "factor"]
            .groupby("diagnostic_category")["count"]
            .sum()
            .to_dict()
            if not exclusions_df.empty
            else {}
        ),
        "label_exclusion_totals_by_category": (
            exclusions_df[exclusions_df["stage"] == "label"]
            .groupby("diagnostic_category")["count"]
            .sum()
            .to_dict()
            if not exclusions_df.empty
            else {}
        ),
    }
    return FactorDiagnosticsBundle(
        factor_correlation_matrix=factor_corr_df,
        rank_autocorrelation_df=rank_autocorr_df,
        top_group_turnover_df=top_turnover_df,
        subperiod_ic_df=subperiod_df,
        exclusions_df=exclusions_df,
        sample_size_distribution_df=sample_size_dist_df,
        benchmark_summary_df=benchmark_summary_df,
        diagnostics_dict=diagnostics_dict,
    )
