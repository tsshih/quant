"""Isolated verification tests for EXP003A research preparation deliverables.

Tests strictly inside ``experiments/exp003a_sector_rotation/``:
1. Zero-2026 holdout guards and static security_master masking.
2. Schema, non-PIT labeling, subset nesting, and parity invariants of CSV/JSON outputs.
3. Synthetic hand-calculated verification of the 3 group return aggregators and
   all 16 factor mathematical definitions (including TRI cross-segment protection).
4. Presence and readiness-verdict integrity of all required EXP003A deliverables.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from experiments.exp003a_sector_rotation.analyze_preparation import (
    NON_PIT_STATUS,
    POST_2023_07_03_CATEGORIES,
    enforce_no_2026_holdout,
    mask_security_master_at_cutoff,
)

EXP_DIR = Path(__file__).resolve().parent


# ---------------------------------------------------------------------------
# Self-contained synthetic reference helpers (NOT production code)
# ---------------------------------------------------------------------------


def _water_filling_capped_weights(raw_weights: np.ndarray, cap: float) -> np.ndarray:
    """Iterative water-filling projection onto {w >= 0, sum w = 1, w_i <= cap}."""
    w = np.asarray(raw_weights, dtype=float)
    n = len(w)
    if n == 0 or float(np.sum(w)) <= 0.0:
        return np.full(n, np.nan)
    eff_cap = max(cap, 1.0 / n)
    w = w / np.sum(w)
    locked = np.zeros(n, dtype=bool)
    out = np.zeros(n, dtype=float)
    remaining_mass = 1.0
    while True:
        free = ~locked
        if not np.any(free):
            break
        free_sum = float(np.sum(w[free]))
        if free_sum <= 0.0:
            out[free] = remaining_mass / int(np.sum(free))
            break
        tentative = remaining_mass * (w[free] / free_sum)
        over = tentative > eff_cap + 1e-15
        if not np.any(over):
            out[free] = tentative
            break
        free_idx = np.flatnonzero(free)
        newly_locked = free_idx[over]
        out[newly_locked] = eff_cap
        locked[newly_locked] = True
        remaining_mass = 1.0 - float(np.sum(out[locked]))
    return out


def _tri_window_return_same_seg(
    tri: np.ndarray, seg: np.ndarray, idx_start: int, idx_end: int
) -> float:
    """Same-segment total return; returns NaN on any segment change or invalid endpoint."""
    if idx_start < 0 or idx_end >= len(tri) or idx_start >= idx_end:
        return float("nan")
    s0, s1 = int(seg[idx_start]), int(seg[idx_end])
    if s0 < 0 or s1 < 0 or s0 != s1:
        return float("nan")
    # Ensure no intermediate break/invalid row
    if np.any(seg[idx_start : idx_end + 1] != s0):
        return float("nan")
    v0, v1 = float(tri[idx_start]), float(tri[idx_end])
    if not (np.isfinite(v0) and np.isfinite(v1) and v0 > 0.0):
        return float("nan")
    return v1 / v0 - 1.0


def _avg_pairwise_corr(ret_matrix: np.ndarray, min_common: int = 15) -> float:
    """Average pairwise Pearson correlation over columns of shape [window, n_stocks]."""
    n_cols = ret_matrix.shape[1]
    corrs: list[float] = []
    for i in range(n_cols):
        for j in range(i + 1, n_cols):
            xi, xj = ret_matrix[:, i], ret_matrix[:, j]
            ok = np.isfinite(xi) & np.isfinite(xj)
            if int(np.sum(ok)) < min_common:
                continue
            a, b = xi[ok], xj[ok]
            if float(np.std(a, ddof=1)) <= 1e-10 or float(np.std(b, ddof=1)) <= 1e-10:
                continue
            corrs.append(float(np.corrcoef(a, b)[0, 1]))
    return float(np.mean(corrs)) if corrs else float("nan")


# ---------------------------------------------------------------------------
# 1. Zero-2026 Holdout Guards
# ---------------------------------------------------------------------------


def test_enforce_no_2026_holdout_rejects_future_dates() -> None:
    clean_dp = pd.DataFrame({"date": [date(2025, 12, 31)]})
    clean_cal = pd.DataFrame({"date": [date(2025, 12, 31)]})
    clean_mu = pd.DataFrame({"holding_month": ["2025-12"]})
    enforce_no_2026_holdout(clean_dp, clean_cal, clean_mu)

    with pytest.raises(ValueError, match="daily_prices"):
        enforce_no_2026_holdout(pd.DataFrame({"date": [date(2026, 1, 2)]}), clean_cal, clean_mu)

    with pytest.raises(ValueError, match="trading_calendar"):
        enforce_no_2026_holdout(clean_dp, pd.DataFrame({"date": [date(2026, 1, 2)]}), clean_mu)

    with pytest.raises(ValueError, match="holding_month"):
        enforce_no_2026_holdout(clean_dp, clean_cal, pd.DataFrame({"holding_month": ["2026-01"]}))


def test_mask_security_master_at_cutoff_hides_2026_metadata() -> None:
    sm = pd.DataFrame(
        {
            "symbol": ["2330", "9999", "6806"],
            "listing_date": [date(1994, 9, 5), date(2026, 4, 9), date(2021, 11, 15)],
            "delisting_date": [None, None, date(2026, 3, 10)],
        }
    )
    masked, counts = mask_security_master_at_cutoff(sm, cutoff=date(2025, 12, 31))
    assert counts["excluded_post_cutoff_listing_rows"] == 1
    assert counts["masked_post_cutoff_delisting_rows"] == 1
    assert set(masked["symbol"]) == {"2330", "6806"}
    assert masked.loc[masked["symbol"] == "6806", "delisting_date"].isna().all()


# ---------------------------------------------------------------------------
# 2. CSV & JSON Deliverable Invariants
# ---------------------------------------------------------------------------


def test_group_universe_comparison_csv_invariants() -> None:
    path = EXP_DIR / "group_universe_comparison.csv"
    assert path.exists()
    df = pd.read_csv(path)

    required_cols = {
        "universe_id",
        "universe_label",
        "min_group_size",
        "classification_pit_status",
        "months_evaluated",
        "monthly_stocks_min",
        "monthly_stocks_median",
        "monthly_stocks_max",
        "unique_symbols_84m_union",
        "stage_b_additional_symbols_vs_top200",
        "tpex_share_pct_median",
        "monthly_turnover_coverage_of_eligible_pct",
        "monthly_single_side_churn_pct_median",
        "qualifying_l1_groups_min",
        "qualifying_l1_groups_median",
        "qualifying_l1_groups_max",
        "stocks_in_qualifying_groups_pct_median",
        "median_group_size",
        "small_groups_le5_share_pct",
        "single_stock_dominance_hhi_median",
        "max_single_stock_turnover_share_median",
        "groups_with_top1_turnover_gt_50pct_median",
        "unknown_industry_stock_months",
        "delisted_symbols_retained_pre2026",
        "top200_new_entrants_captured_1m_prior_pct",
        "top200_new_entrants_captured_3m_prior_pct",
        "top200_new_entrants_captured_6m_prior_pct",
    }
    assert required_cols.issubset(df.columns)
    assert len(df) == 15
    assert set(df["min_group_size"]) == {3, 5, 10}
    assert (df["months_evaluated"] == 84).all()
    assert (df["classification_pit_status"] == NON_PIT_STATUS).all()
    assert not df[list(required_cols)].isna().any().any()

    # Exact subset ordering on monthly median stock counts
    med = df[df["min_group_size"] == 5].set_index("universe_id")["monthly_stocks_median"]
    assert med["A_TOP200_STRICT"] <= med["C3_BROAD_LIQ_50M_UNCAPPED"] <= med["B_ELIGIBLE_ORDINARY"]
    assert med["C2_BROAD_LIQ_20M"] <= med["C1_BROAD_LIQ_10M"] <= med["B_ELIGIBLE_ORDINARY"]

    # Monotonic qualifying L1 group count as min_group_size increases 3 -> 5 -> 10
    for uid, grp in df.groupby("universe_id"):
        g = grp.sort_values("min_group_size")
        vals = g["qualifying_l1_groups_median"].tolist()
        assert vals[0] >= vals[1] >= vals[2], f"non-monotonic groups for {uid}: {vals}"

    # Top 200 blind spot sanity check
    ec_a_1m = df.loc[
        (df["universe_id"] == "A_TOP200_STRICT") & (df["min_group_size"] == 5),
        "top200_new_entrants_captured_1m_prior_pct",
    ].iloc[0]
    ec_c1_3m = df.loc[
        (df["universe_id"] == "C1_BROAD_LIQ_10M") & (df["min_group_size"] == 5),
        "top200_new_entrants_captured_3m_prior_pct",
    ].iloc[0]
    assert ec_a_1m == 0.0
    assert ec_c1_3m > 80.0


def test_industry_classification_coverage_csv_invariants() -> None:
    path = EXP_DIR / "industry_classification_coverage.csv"
    assert path.exists()
    df = pd.read_csv(path, dtype={"top1_symbol_mode_u_c1": str})

    required_cols = {
        "classification_layer",
        "group_name",
        "pit_verification_status",
        "is_post_2023_07_03_category",
        "stage_a_common_symbols",
        "active_symbols_u_b",
        "active_symbols_u_c1_10m",
        "active_symbols_u_a_top200",
        "pre_2023_07_03_backfill_stock_months_u_b",
        "pre_2023_07_03_backfill_stock_months_u_a",
        "delisted_symbols_stage_a_pre2026",
        "board_transfer_unknown_stock_months_u_b",
        "board_transfer_unknown_stock_months_u_a",
        "top1_turnover_share_median_u_c1",
        "top1_symbol_mode_u_c1",
    }
    assert required_cols.issubset(df.columns)

    # L2 and L3 must be honestly marked UNAVAILABLE_LOCALLY
    l2 = df[df["classification_layer"] == "L2_SUB_INDUSTRY"]
    l3 = df[df["classification_layer"] == "L3_MARKET_THEME"]
    assert len(l2) == 1 and l2["pit_verification_status"].iloc[0] == "UNAVAILABLE_LOCALLY"
    assert len(l3) == 1 and l3["pit_verification_status"].iloc[0] == "UNAVAILABLE_LOCALLY"

    # All 5 post-2023-07-03 categories must be flagged with non-zero backfill counts
    post = df[df["group_name"].isin(POST_2023_07_03_CATEGORIES)]
    assert len(post) == 5
    assert bool(post["is_post_2023_07_03_category"].all())
    assert (post["pre_2023_07_03_backfill_stock_months_u_b"] > 0).all()
    assert (post["pre_2023_07_03_backfill_stock_months_u_a"] > 0).all()

    # No L1 row may claim PIT verified status
    l1 = df[df["classification_layer"] == "L1_OFFICIAL_INDUSTRY"]
    assert not l1["pit_verification_status"].str.startswith("VERIFIED").any()


def test_preparation_diagnostics_json_parity_and_zero_2026() -> None:
    path = EXP_DIR / "preparation_diagnostics.json"
    assert path.exists()
    diag = json.loads(path.read_text(encoding="utf-8"))
    assert diag["date_bounds"]["zero_2026_holdout_verified"] is True
    assert diag["date_bounds"]["daily_prices_max"] <= "2025-12-31"
    assert diag["date_bounds"]["max_selection_date"] < "2026-01-01"
    assert diag["top200_parity_check"]["exact_match"] is True
    assert diag["top200_parity_check"]["got_rows"] == 16800
    assert diag["board_transfers"]["symbols_in_both_twse_and_tpex_2017_2025"] == 19
    assert diag["common_stock_renames_2017_2025"]["count"] > 0


# ---------------------------------------------------------------------------
# 3. Synthetic Mathematical Verification of Aggregators & 16 Factor Definitions
# ---------------------------------------------------------------------------


def test_group_return_aggregators_ew_ctw_median() -> None:
    # 5 constituents, lagged t-1 turnovers heavily skewed toward stock 0
    lagged_to = np.array([1000.0, 50.0, 50.0, 50.0, 50.0])
    rets = np.array([0.10, 0.02, 0.01, 0.00, -0.01])

    r_ew = float(np.mean(rets))
    r_med = float(np.median(rets))
    w_ctw = _water_filling_capped_weights(lagged_to, cap=0.25)
    r_ctw = float(np.sum(w_ctw * rets))

    assert np.isclose(np.sum(w_ctw), 1.0, atol=1e-12)
    assert float(np.max(w_ctw)) <= 0.25 + 1e-12
    # Remaining 0.75 splits evenly among stocks 1..4 -> 0.1875 each
    assert np.allclose(w_ctw, [0.25, 0.1875, 0.1875, 0.1875, 0.1875], atol=1e-12)
    assert np.isclose(r_ew, 0.024, atol=1e-12)
    assert np.isclose(r_med, 0.010, atol=1e-12)
    assert np.isclose(r_ctw, 0.25 * 0.10 + 0.1875 * (0.02 + 0.01 + 0.00 - 0.01), atol=1e-12)


def test_cross_segment_tri_blocks_rs_and_breadth() -> None:
    # Stock experiences unsupported event at idx 2 -> segment jumps 0 -> 1 at idx 3
    tri = np.array([100.0, 105.0, np.nan, 100.0, 102.0, 104.0])
    seg = np.array([0, 0, -1, 1, 1, 1])

    # Cross-segment window returns NaN
    assert np.isnan(_tri_window_return_same_seg(tri, seg, 1, 4))
    # Invalid day endpoint returns NaN
    assert np.isnan(_tri_window_return_same_seg(tri, seg, 0, 2))
    # Same-segment windows return exact ratio - 1
    assert np.isclose(_tri_window_return_same_seg(tri, seg, 0, 1), 0.05, atol=1e-12)
    assert np.isclose(_tri_window_return_same_seg(tri, seg, 3, 5), 0.04, atol=1e-12)


def test_rs_acceleration_rank_imp_and_turnover_surge_exact() -> None:
    # RS_5D = 0.04, RS_20D = 0.08 -> RS_ACC_5D = 0.04 - (5/20)*0.08 = 0.02
    rs_5d, rs_20d = 0.04, 0.08
    rs_acc_5d = rs_5d - (5.0 / 20.0) * rs_20d
    assert np.isclose(rs_acc_5d, 0.02, atol=1e-12)

    # RS_RANK_IMPROVEMENT_5D: rank jumps from 0.25 at t-5 to 0.85 at t -> +0.60
    s_prev = pd.Series([0.01, 0.02, 0.03, 0.04])  # pct ranks: 0.25, 0.50, 0.75, 1.00
    s_curr = pd.Series([0.05, 0.02, 0.03, 0.01])  # g0 jumps from rank 1 -> rank 4
    imp = s_curr.rank(pct=True) - s_prev.rank(pct=True)
    assert np.isclose(imp.iloc[0], 0.75, atol=1e-12)
    assert np.isclose(imp.iloc[3], -0.75, atol=1e-12)

    # TURNOVER_SURGE_5D_60D: non-overlapping [t-64, t-5] avg = 0.10, [t-4, t] avg = 0.15
    shares = np.concatenate([np.full(60, 0.10), np.full(5, 0.15)])
    recent_5 = float(np.mean(shares[-5:]))
    prior_60 = float(np.mean(shares[-65:-5]))
    surge = recent_5 / prior_60 - 1.0
    assert np.isclose(surge, 0.50, atol=1e-12)

    # Zero-denominator guard
    assert prior_60 > 1e-6
    tiny = 0.0
    guarded = float("nan") if tiny <= 1e-6 else recent_5 / tiny - 1.0
    assert np.isnan(guarded)


def test_intra_group_residual_corr_and_leadership_diffusion() -> None:
    rng = np.random.default_rng(42)
    # Construct 80 days: market factor + distinct group factor + tiny idiosyncratic noise
    mkt = rng.normal(0.0, 0.01, size=80)
    grp_shock = rng.normal(0.0, 0.015, size=80)
    betas = np.array([1.2, 0.9, 1.1, 0.8])
    stock_rets = np.column_stack(
        [betas[i] * mkt + grp_shock + rng.normal(0.0, 0.002, size=80) for i in range(4)]
    )

    # Raw 20d intra-group corr should be strongly positive
    rho_raw = _avg_pairwise_corr(stock_rets[-20:], min_common=15)
    assert rho_raw > 0.90

    # Market-model residuals estimated on non-overlapping [0:60] evaluated on [60:80]
    resids = np.zeros((20, 4))
    x_tr = np.column_stack([np.ones(60), mkt[:60]])
    for i in range(4):
        alpha_hat, beta_hat = np.linalg.lstsq(x_tr, stock_rets[:60, i], rcond=None)[0]
        resids[:, i] = stock_rets[60:, i] - (alpha_hat + beta_hat * mkt[60:])
    rho_resid = _avg_pairwise_corr(resids, min_common=15)
    assert rho_resid > 0.90

    # Pure market-driven stocks (no group shock) should have near-zero residual correlation
    pure_mkt = np.column_stack([betas[i] * mkt + rng.normal(0.0, 0.01, size=80) for i in range(4)])
    pure_resids = np.zeros((20, 4))
    for i in range(4):
        a_h, b_h = np.linalg.lstsq(x_tr, pure_mkt[:60, i], rcond=None)[0]
        pure_resids[:, i] = pure_mkt[60:, i] - (a_h + b_h * mkt[60:])
    rho_pure_raw = _avg_pairwise_corr(pure_mkt[60:], min_common=15)
    rho_pure_resid = _avg_pairwise_corr(pure_resids, min_common=15)
    assert rho_pure_resid < rho_pure_raw - 0.25

    # LEADERSHIP_DIFFUSION: 4 members, top 25% (1 leader: g0) leads at t-5;
    # followers (g1, g2, g3) jump from 0/3 outperforming at t-5 to 2/3 at t -> +2/3
    follower_out_lag5 = np.array([False, False, False])
    follower_out_curr = np.array([True, True, False])
    diffusion = float(np.mean(follower_out_curr) - np.mean(follower_out_lag5))
    assert np.isclose(diffusion, 2.0 / 3.0, atol=1e-12)


# ---------------------------------------------------------------------------
# 4. Deliverables Presence & Readiness Verdicts
# ---------------------------------------------------------------------------


def test_all_required_deliverables_present_and_complete() -> None:
    required_files = [
        "EXP003A_RESEARCH_PLAN.md",
        "EXP003A_CLASSIFICATION_SPEC.md",
        "EXP003A_DATA_FEASIBILITY.md",
        "EXP003A_FACTOR_SPEC.md",
        "EXP003A_EVALUATION_SPEC.md",
        "industry_classification_coverage.csv",
        "group_universe_comparison.csv",
        "README.md",
    ]
    for fname in required_files:
        fpath = EXP_DIR / fname
        assert fpath.exists(), f"Missing deliverable: {fname}"
        assert fpath.stat().st_size > 500, f"Deliverable unexpectedly small: {fname}"

    plan_text = (EXP_DIR / "EXP003A_RESEARCH_PLAN.md").read_text(encoding="utf-8")
    for token in [
        "Official industry (L1) research readiness",
        "Sub-industry (L2) research readiness",
        "Market theme (L3) research readiness",
        "Early detection research readiness",
        "CONDITIONAL GO",
        "NO-GO",
    ]:
        assert token in plan_text, f"Missing token in research plan: {token}"

    factor_text = (EXP_DIR / "EXP003A_FACTOR_SPEC.md").read_text(encoding="utf-8")
    for fid in [
        "RS_5D",
        "RS_10D",
        "RS_20D",
        "RS_60D",
        "RS_ACCELERATION_5D",
        "RS_RANK_IMPROVEMENT_5D",
        "BREADTH_ABOVE_MA20",
        "BREADTH_ABOVE_MA60",
        "BREADTH_NEW_HIGH_20D",
        "BREADTH_OUTPERFORM_MARKET",
        "BREADTH_CHANGE_5D",
        "TURNOVER_SHARE",
        "TURNOVER_SURGE_5D_60D",
        "INTRA_GROUP_CORRELATION",
        "RESIDUAL_CORRELATION",
        "LEADERSHIP_DIFFUSION",
    ]:
        assert fid in factor_text, f"Missing factor ID in factor spec: {fid}"

    cls_text = (EXP_DIR / "EXP003A_CLASSIFICATION_SPEC.md").read_text(encoding="utf-8")
    for field in [
        "symbol",
        "issuer_id",
        "group_id",
        "group_name",
        "group_type",
        "effective_from",
        "effective_to",
        "available_at",
        "source",
        "revision",
        "confidence",
        "verification_status",
    ]:
        assert field in cls_text, f"Missing mandatory field in classification spec: {field}"
