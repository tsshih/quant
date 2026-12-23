"""Strict numerical equivalence comparison between EXP001 (reference) and EXP001B (optimized).

Compares EVERY required intermediate and final output strictly by explicit keys
(never relying solely on row order):
- Eligible symbols per date, historical market membership, eligibility masks
- Factor values (rtol=1e-10, atol=1e-12), factor NaN masks, factor exclusion reasons
- Forward return values (rtol=1e-10, atol=1e-12), forward return NaN masks, label exclusion reasons
- Cross-sectional sample counts, daily Pearson IC, daily Spearman Rank IC
- Quantile group membership (exact string equality), quantile returns, spreads
- Summary metrics across all 12 factor-horizon combinations

Usage:
    uv run python -m experiments.exp001b_optimized.compare \
        --ref outputs/exp001_momentum/baseline_2024_2025 \
        --opt outputs/exp001b_optimized/optimized_2024_2025
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from experiments.exp001_momentum.analysis import spearman_corr

DEFAULT_RTOL = 1e-10
DEFAULT_ATOL = 1e-12


@dataclass(frozen=True)
class ComparisonItem:
    dataset: str
    metric: str
    passed: bool
    matched_rows: int
    mismatched_rows: int
    max_abs_diff: float | None
    max_rel_diff: float | None
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "dataset": self.dataset,
            "metric": self.metric,
            "passed": self.passed,
            "matched_rows": self.matched_rows,
            "mismatched_rows": self.mismatched_rows,
            "max_abs_diff": self.max_abs_diff,
            "max_rel_diff": self.max_rel_diff,
            "notes": self.notes,
        }


def _norm_key_col(series: pd.Series) -> pd.Series:
    if pd.api.types.is_datetime64_any_dtype(series):
        return series.dt.date
    return series


def _align_by_keys(
    ref_df: pd.DataFrame,
    opt_df: pd.DataFrame,
    keys: list[str],
    dataset_name: str,
) -> tuple[pd.DataFrame, ComparisonItem]:
    r = ref_df.copy()
    o = opt_df.copy()
    for k in keys:
        r[k] = _norm_key_col(r[k])
        o[k] = _norm_key_col(o[k])

    merged = r.merge(o, on=keys, how="outer", suffixes=("_ref", "_opt"), indicator=True)
    only_ref = int((merged["_merge"] == "left_only").sum())
    only_opt = int((merged["_merge"] == "right_only").sum())
    both = int((merged["_merge"] == "both").sum())
    passed = (only_ref == 0) and (only_opt == 0) and (len(r) == len(o) == both)
    item = ComparisonItem(
        dataset=dataset_name,
        metric=f"key_alignment({','.join(keys)})",
        passed=passed,
        matched_rows=both,
        mismatched_rows=only_ref + only_opt,
        max_abs_diff=None,
        max_rel_diff=None,
        notes=f"ref_rows={len(r)}, opt_rows={len(o)}, only_ref={only_ref}, only_opt={only_opt}",
    )
    return merged[merged["_merge"] == "both"].copy(), item


def _compare_exact_col(
    merged: pd.DataFrame,
    col: str,
    dataset_name: str,
    *,
    treat_na_equal: bool = True,
) -> ComparisonItem:
    s_ref = merged[f"{col}_ref"]
    s_opt = merged[f"{col}_opt"]
    if treat_na_equal:
        both_na = s_ref.isna() & s_opt.isna()
        eq = both_na | (
            (~s_ref.isna()) & (~s_opt.isna()) & (s_ref.astype(str) == s_opt.astype(str))
        )
    else:
        eq = s_ref == s_opt
    n_match = int(eq.sum())
    n_mis = int((~eq).sum())
    notes = ""
    if n_mis > 0:
        bad = merged.loc[~eq, [f"{col}_ref", f"{col}_opt"]].head(3).to_dict(orient="records")
        notes = f"sample_mismatches={bad}"
    return ComparisonItem(
        dataset=dataset_name,
        metric=f"exact({col})",
        passed=(n_mis == 0),
        matched_rows=n_match,
        mismatched_rows=n_mis,
        max_abs_diff=None,
        max_rel_diff=None,
        notes=notes,
    )


def _compare_float_col(
    merged: pd.DataFrame,
    col: str,
    dataset_name: str,
    *,
    rtol: float = DEFAULT_RTOL,
    atol: float = DEFAULT_ATOL,
) -> list[ComparisonItem]:
    a = merged[f"{col}_ref"].to_numpy(dtype=np.float64)
    b = merged[f"{col}_opt"].to_numpy(dtype=np.float64)

    nan_a = np.isnan(a)
    nan_b = np.isnan(b)
    nan_match = nan_a == nan_b
    nan_mis = int((~nan_match).sum())
    nan_item = ComparisonItem(
        dataset=dataset_name,
        metric=f"nan_mask({col})",
        passed=(nan_mis == 0),
        matched_rows=int(nan_match.sum()),
        mismatched_rows=nan_mis,
        max_abs_diff=None,
        max_rel_diff=None,
        notes=f"ref_nan={int(nan_a.sum())}, opt_nan={int(nan_b.sum())}",
    )

    both_fin = np.isfinite(a) & np.isfinite(b)
    if both_fin.any():
        af = a[both_fin]
        bf = b[both_fin]
        abs_diff = np.abs(af - bf)
        denom = np.maximum(np.abs(af), 1e-15)
        rel_diff = abs_diff / denom
        close = np.isclose(af, bf, rtol=rtol, atol=atol)
        val_mis = int((~close).sum())
        max_abs = float(np.max(abs_diff))
        max_rel = float(np.max(rel_diff))
    else:
        val_mis = 0
        max_abs = 0.0
        max_rel = 0.0

    val_item = ComparisonItem(
        dataset=dataset_name,
        metric=f"float({col})",
        passed=(val_mis == 0 and nan_mis == 0),
        matched_rows=int(both_fin.sum()) - val_mis,
        mismatched_rows=val_mis,
        max_abs_diff=max_abs,
        max_rel_diff=max_rel,
        notes=f"finite_pairs={int(both_fin.sum())}, rtol={rtol}, atol={atol}",
    )
    return [nan_item, val_item]


def compare_experiment_outputs(
    ref_dir: str | Path,
    opt_dir: str | Path,
    *,
    rtol: float = DEFAULT_RTOL,
    atol: float = DEFAULT_ATOL,
) -> tuple[bool, pd.DataFrame, dict[str, Any]]:
    """Run exhaustive key-aligned numerical equivalence checks between EXP001 and EXP001B."""
    r_path = Path(ref_dir)
    o_path = Path(opt_dir)
    items: list[ComparisonItem] = []

    # 1. Factors: eligible symbols per date, market, security_type, values, NaN masks, exclusions
    f_ref = pd.read_parquet(r_path / "factors.parquet")
    f_opt = pd.read_parquet(o_path / "factors.parquet")
    f_m, f_key_item = _align_by_keys(f_ref, f_opt, ["date", "factor_name", "symbol"], "factors")
    items.append(f_key_item)
    for col in (
        "market",
        "security_type",
        "is_valid",
        "exclusion_reason",
        "had_verified_suspension",
    ):
        items.append(_compare_exact_col(f_m, col, "factors"))
    for col in ("value", "tri_start", "tri_end"):
        items.extend(_compare_float_col(f_m, col, "factors", rtol=rtol, atol=atol))

    # 2. Forward returns: entry/exit dates, validity, exclusions, gross/forward return & NaN masks
    l_ref = pd.read_parquet(r_path / "forward_returns.parquet")
    l_opt = pd.read_parquet(o_path / "forward_returns.parquet")
    l_m, l_key_item = _align_by_keys(
        l_ref, l_opt, ["date", "is_benchmark", "horizon", "symbol"], "forward_returns"
    )
    items.append(l_key_item)
    for col in ("entry_date", "exit_date", "is_valid", "exclusion_reason", "applied_event_ids"):
        items.append(_compare_exact_col(l_m, col, "forward_returns"))
    for col in ("entry_open", "exit_open", "gross_return", "forward_return"):
        items.extend(_compare_float_col(l_m, col, "forward_returns", rtol=rtol, atol=atol))

    # 3. Daily IC: sample counts, status, coverage, Pearson IC, Spearman Rank IC
    ic_ref = pd.read_parquet(r_path / "daily_ic.parquet")
    ic_opt = pd.read_parquet(o_path / "daily_ic.parquet")
    ic_m, ic_key_item = _align_by_keys(
        ic_ref, ic_opt, ["date", "factor_name", "horizon"], "daily_ic"
    )
    items.append(ic_key_item)
    for col in ("n_universe", "n_valid_factor", "n_valid_label", "n_valid_pair", "ic_status"):
        items.append(_compare_exact_col(ic_m, col, "daily_ic"))
    for col in ("coverage", "pearson_ic", "spearman_ic"):
        items.extend(_compare_float_col(ic_m, col, "daily_ic", rtol=rtol, atol=atol))

    # 4. Quantile returns: group membership (exact!), counts, mean/median returns, spreads
    q_ref = pd.read_parquet(r_path / "quantile_returns.parquet")
    q_opt = pd.read_parquet(o_path / "quantile_returns.parquet")
    q_m, q_key_item = _align_by_keys(
        q_ref, q_opt, ["date", "factor_name", "horizon", "quantile_group"], "quantile_returns"
    )
    items.append(q_key_item)
    for col in ("members", "assigned_count", "valid_label_count", "missing_label_count"):
        items.append(_compare_exact_col(q_m, col, "quantile_returns"))
    for col in (
        "missing_label_rate",
        "mean_forward_return",
        "median_forward_return",
        "top_minus_bottom_spread",
    ):
        items.extend(_compare_float_col(q_m, col, "quantile_returns", rtol=rtol, atol=atol))

    # 5. Summary metrics (all 12 combinations)
    s_ref = pd.read_csv(r_path / "summary.csv")
    s_opt = pd.read_csv(o_path / "summary.csv")
    s_m, s_key_item = _align_by_keys(s_ref, s_opt, ["factor_name", "horizon"], "summary")
    items.append(s_key_item)
    for col in (
        "valid_obs_count",
        "valid_eval_date_count",
        "total_decision_dates",
        "min_cross_section_size",
        "max_cross_section_size",
    ):
        items.append(_compare_exact_col(s_m, col, "summary"))
    for col in (
        "mean_ic",
        "mean_rank_ic",
        "std_rank_ic",
        "rank_icir",
        "positive_rank_ic_ratio",
        "mean_cross_section_size",
        "mean_coverage",
    ):
        items.extend(_compare_float_col(s_m, col, "summary", rtol=rtol, atol=atol))

    # 6. Exclusions breakdown
    e_ref = pd.read_csv(r_path / "exclusions.csv")
    e_opt = pd.read_csv(o_path / "exclusions.csv")
    e_m, e_key_item = _align_by_keys(
        e_ref, e_opt, ["stage", "item", "symbol", "reason", "diagnostic_category"], "exclusions"
    )
    items.append(e_key_item)
    items.append(_compare_exact_col(e_m, "count", "exclusions"))

    # 7. Automated IEEE-754 1-ULP tie-breaking diagnosis (strictly read-only; never alters files)
    # Checks whether any raw spearman_ic mismatch vanishes when forward_return values within 1e-14
    # of 0.0 (e.g. (1.0/479.0)*479.0 - 1.0 == -1.11e-16) are snapped to exact 0.0.
    tie_diag: dict[str, Any] = {"raw_spearman_mismatches": 0, "explained_by_zero_return_ulp": 0}
    ic_sp_bad = ic_m[
        ic_m["spearman_ic_ref"].notna()
        & ic_m["spearman_ic_opt"].notna()
        & (~np.isclose(ic_m["spearman_ic_ref"], ic_m["spearman_ic_opt"], rtol=rtol, atol=atol))
    ]
    if not ic_sp_bad.empty:
        tie_diag["raw_spearman_mismatches"] = len(ic_sp_bad)
        explained = 0
        examples: list[dict[str, Any]] = []
        f_ref_norm = f_ref.copy()
        f_ref_norm["date"] = _norm_key_col(f_ref_norm["date"])
        l_ref_norm = l_ref[~l_ref["is_benchmark"].astype(bool)].copy()
        l_ref_norm["date"] = _norm_key_col(l_ref_norm["date"])
        for row in ic_sp_bad.itertuples(index=False):
            d_c = row.date
            fn_c = row.factor_name
            h_c = int(row.horizon)
            fv = f_ref_norm[
                (f_ref_norm["date"] == d_c)
                & (f_ref_norm["factor_name"] == fn_c)
                & f_ref_norm["is_valid"].astype(bool)
            ][["symbol", "value"]]
            lv = l_ref_norm[
                (l_ref_norm["date"] == d_c)
                & (l_ref_norm["horizon"] == h_c)
                & l_ref_norm["is_valid"].astype(bool)
            ][["symbol", "entry_open", "exit_open", "forward_return"]]
            pm = fv.merge(lv, on="symbol", how="inner")
            ret_snap = np.where(
                np.abs(pm["forward_return"].to_numpy(dtype=np.float64)) < 1e-14,
                0.0,
                pm["forward_return"].to_numpy(dtype=np.float64),
            )
            sp_snapped = spearman_corr(pm["value"].to_numpy(dtype=np.float64), ret_snap)
            if np.isclose(sp_snapped, float(row.spearman_ic_opt), rtol=rtol, atol=atol):
                explained += 1
                ulp_rows = pm[
                    (pm["forward_return"] != 0.0) & (np.abs(pm["forward_return"]) < 1e-14)
                ]
                examples.append(
                    {
                        "date": str(d_c),
                        "factor_name": str(fn_c),
                        "horizon": h_c,
                        "spearman_ic_ref_raw": float(row.spearman_ic_ref),
                        "spearman_ic_ref_zero_snapped": float(sp_snapped),
                        "spearman_ic_opt": float(row.spearman_ic_opt),
                        "ulp_symbols": ulp_rows[
                            ["symbol", "entry_open", "exit_open", "forward_return"]
                        ].to_dict(orient="records"),
                    }
                )
        tie_diag["explained_by_zero_return_ulp"] = explained
        tie_diag["all_spearman_diffs_explained_by_ref_ulp_tie"] = explained == len(ic_sp_bad)
        tie_diag["examples"] = examples

    comp_df = pd.DataFrame([it.to_dict() for it in items])
    all_passed = bool(comp_df["passed"].all())
    float_rows = comp_df[comp_df["max_abs_diff"].notna()]
    summary_payload: dict[str, Any] = {
        "all_passed": all_passed,
        "ref_dir": str(r_path),
        "opt_dir": str(o_path),
        "rtol": rtol,
        "atol": atol,
        "total_checks": len(items),
        "passed_checks": int(comp_df["passed"].sum()),
        "failed_checks": int((~comp_df["passed"]).sum()),
        "global_max_abs_diff": (
            float(float_rows["max_abs_diff"].max()) if not float_rows.empty else 0.0
        ),
        "global_max_rel_diff": (
            float(float_rows["max_rel_diff"].max()) if not float_rows.empty else 0.0
        ),
        "failed_items": [it.to_dict() for it in items if not it.passed],
        "ieee754_tie_artifact_diagnosis": tie_diag,
    }
    return all_passed, comp_df, summary_payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Compare EXP001 reference outputs against EXP001B optimized outputs"
    )
    parser.add_argument(
        "--ref",
        type=str,
        default="outputs/exp001_momentum/baseline_2024_2025",
        help="EXP001 reference output directory.",
    )
    parser.add_argument(
        "--opt",
        type=str,
        default="outputs/exp001b_optimized/optimized_2024_2025",
        help="EXP001B optimized output directory.",
    )
    parser.add_argument("--rtol", type=float, default=DEFAULT_RTOL)
    parser.add_argument("--atol", type=float, default=DEFAULT_ATOL)
    args = parser.parse_args(argv)

    all_passed, comp_df, payload = compare_experiment_outputs(
        args.ref, args.opt, rtol=args.rtol, atol=args.atol
    )
    opt_path = Path(args.opt)
    if opt_path.is_dir():
        comp_df.to_csv(opt_path / "numerical_comparison.csv", index=False)
        (opt_path / "comparison.json").write_text(
            json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True),
            encoding="utf-8",
        )

    print(
        f"Equivalence check: {'PASS' if all_passed else 'FAIL'} "
        f"({payload['passed_checks']}/{payload['total_checks']} checks passed, "
        f"max_abs_diff={payload['global_max_abs_diff']:.3e}, "
        f"max_rel_diff={payload['global_max_rel_diff']:.3e})"
    )
    if not all_passed:
        print("FAILED ITEMS:")
        for fi in payload["failed_items"]:
            print(" ", fi)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
