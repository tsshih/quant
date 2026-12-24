"""Focused golden and methodology regression tests for EXP001C.

Covers every methodological repair:
- EXP001-AUD-001 (realized cross-section threshold & asymmetric missing labels)
- EXP001-AUD-002 (missing entire quantile group, identical date masks, spread identity,
  synchronized non-overlapping wealth)
- EXP001-AUD-003 (Native vs Common sample intersection & decision-date common quantile mask)
- EXP001-AUD-004 (date-aligned benchmark & missing benchmark isolation)
- EXP001-AUD-005 (configurable diagnostic cross-section thresholds, zero hardcoded n>=3)
- EXP001-AUD-007 (calendar-aware rolling IC across missing gaps & consecutive-day turnover)
- EXP001B FP ranking consistency (canonicalize_for_ranking, permutation invariance, raw intact)
- Future-label mutation isolation & end-to-end reproducibility
"""

from __future__ import annotations

import itertools
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest
from experiments.exp001_momentum.factors import MomentumFactorResult
from experiments.exp001_momentum.run import (
    ExperimentDataConfig,
    ExperimentFactorsConfig,
    ExperimentIdentityConfig,
    ExperimentLabelsConfig,
)
from experiments.exp001b_optimized.batch_loader import STATUS_VALID, PITPanelBundle
from experiments.exp001b_optimized.engine import VectorizedFactorOutputs, VectorizedLabelOutputs
from experiments.exp001c_research.methodology import (
    build_sample_eligibility_masks,
    canonicalize_for_ranking,
    compute_benchmark_aligned_comparison,
    compute_calendar_aware_rolling_ic,
    compute_consistent_diagnostics,
    compute_corrected_quantile_returns,
    compute_ic_native_and_common,
    compute_synchronized_non_overlapping_wealth,
    spearman_corr_canonical,
)
from experiments.exp001c_research.run import (
    Exp001CAnalysisConfig,
    Exp001CConfig,
    Exp001COutputConfig,
    run_exp001c,
)

from twquant.data.calendar import TaiwanTradingCalendar
from twquant.data.corporate_actions import normalize_corporate_actions_frame
from twquant.data.coverage import (
    FULL_CORPORATE_ACTION_CAPABILITIES,
    CoverageRecord,
    CoverageStatus,
)
from twquant.data.providers import FinMindProvider
from twquant.data.schemas import DatasetName
from twquant.data.storage import ParquetDuckDBStorage
from twquant.data.sync import DataSyncPipeline
from twquant.domain import TAIPEI_TZ


def _dt(d: date, hh: int = 13, mm: int = 30) -> datetime:
    return datetime(d.year, d.month, d.day, hh, mm, tzinfo=TAIPEI_TZ)


def _gen_days(start: date, count: int) -> list[date]:
    out: list[date] = []
    cur = start
    while len(out) < count:
        if cur.weekday() < 5:
            out.append(cur)
        cur += timedelta(days=1)
    return out


def _make_synthetic_bundle(
    days: list[date],
    symbols: list[str],
    f_vals: np.ndarray,  # [F, T, S]
    f_valid: np.ndarray,  # [F, T, S]
    l_vals: np.ndarray,  # [H, T, S]
    l_valid: np.ndarray,  # [H, T, S]
    *,
    factor_names: tuple[str, ...] = ("MOM_20", "MOM_60"),
    horizons: tuple[int, ...] = (5,),
    bm_returns: dict[tuple[int, int], float | None] | None = None,
) -> tuple[PITPanelBundle, VectorizedFactorOutputs, VectorizedLabelOutputs]:
    t_len = len(days)
    s_len = len(symbols)
    cal = TaiwanTradingCalendar.from_trading_days(days)
    all_days = tuple(days)

    panel = PITPanelBundle(
        cache_key=("unit", t_len, s_len),
        calendar=cal,
        all_trading_days=all_days,
        decision_dates=all_days,
        decision_indices=np.arange(t_len, dtype=np.int64),
        symbols=tuple(symbols),
        symbol_to_idx={s: i for i, s in enumerate(symbols)},
        date_to_idx={d: i for i, d in enumerate(all_days)},
        research_markets=("TWSE", "TPEX"),
        strict_research_scope=True,
        active_common_mask=np.ones((t_len, s_len), dtype=bool),
        excluded_non_common_mask=np.zeros((t_len, s_len), dtype=bool),
        out_of_market_mask=np.zeros((t_len, s_len), dtype=bool),
        pit_listing_date=np.full((t_len, s_len), date(2020, 1, 1), dtype=object),
        pit_market=np.full((t_len, s_len), "TWSE", dtype=object),
        pit_security_type=np.full((t_len, s_len), "common_stock", dtype=object),
        px_present=np.ones((t_len, s_len), dtype=bool),
        px_open=np.full((t_len, s_len), 100.0),
        px_close=np.full((t_len, s_len), 100.0),
        px_suspended=np.zeros((t_len, s_len), dtype=bool),
        has_total_return_dataset=True,
        materialized_tr_globally_compatible=True,
        tr_tri=np.full((t_len, s_len), 100.0),
        tr_open_entry=np.full((t_len, s_len), 100.0),
        tr_open_exit=np.full((t_len, s_len), 100.0),
        tr_status=np.full((t_len, s_len), STATUS_VALID, dtype=np.int8),
        tr_is_valid=np.ones((t_len, s_len), dtype=bool),
        has_tri_segment_id=False,
        tr_segment_id=np.zeros((t_len, s_len), dtype=np.int32),
        has_ca_coverage_metadata=False,
        ca_coverage_records=(),
        ca_coverage_by_symbol={},
        step_cov_ok=np.ones((t_len, s_len), dtype=bool),
        pit_tr_dirty=np.zeros((t_len, s_len), dtype=bool),
        pit_ca_late_for_labels=np.zeros((t_len, s_len), dtype=bool),
        security_master_df=pd.DataFrame(),
        daily_prices_df=pd.DataFrame(),
        corporate_actions_df=None,
        total_return_prices_df=None,
        data_versions={},
        coverage_fingerprints={},
    )

    # Minimal tidy factors & labels frames (including benchmark rows if given)
    f_rows = [
        {
            "date": days[t],
            "symbol": symbols[s],
            "factor_name": factor_names[f],
            "value": float(f_vals[f, t, s]),
            "is_valid": bool(f_valid[f, t, s]),
            "exclusion_reason": None if f_valid[f, t, s] else "INSUFFICIENT_LOOKBACK",
        }
        for f in range(len(factor_names))
        for t in range(t_len)
        for s in range(s_len)
    ]
    l_rows: list[dict[str, Any]] = [
        {
            "date": days[t],
            "symbol": symbols[s],
            "is_benchmark": False,
            "horizon": int(horizons[h]),
            "entry_date": days[min(t + 1, t_len - 1)],
            "exit_date": days[min(t + 1, t_len - 1)],
            "forward_return": float(l_vals[h, t, s]),
            "is_valid": bool(l_valid[h, t, s]),
            "exclusion_reason": None if l_valid[h, t, s] else "MISSING_EXIT_PRICE",
        }
        for h in range(len(horizons))
        for t in range(t_len)
        for s in range(s_len)
    ]
    if bm_returns is not None:
        for (h_i, t_i), val in bm_returns.items():
            ok = val is not None and np.isfinite(val)
            l_rows.append(
                {
                    "date": days[t_i],
                    "symbol": "0050",
                    "is_benchmark": True,
                    "horizon": int(horizons[h_i]),
                    "entry_date": days[min(t_i + 1, t_len - 1)],
                    "exit_date": days[min(t_i + 1, t_len - 1)],
                    "forward_return": float(val) if ok else np.nan,
                    "is_valid": ok,
                    "exclusion_reason": None if ok else "MISSING_EXIT_PRICE",
                }
            )

    factor_out = VectorizedFactorOutputs(
        result=MomentumFactorResult(
            factors_df=pd.DataFrame(f_rows),
            universe_exclusions_df=pd.DataFrame(
                columns=["date", "symbol", "security_type", "market", "exclusion_reason"]
            ),
            daily_universe_counts_df=pd.DataFrame(),
        ),
        factor_names=factor_names,
        values_3d=f_vals,
        valid_3d=f_valid,
        pit_fallback_dates=0,
        pit_fallback_cells=0,
    )
    label_out = VectorizedLabelOutputs(
        labels_df=pd.DataFrame(l_rows),
        horizons=horizons,
        returns_3d=l_vals,
        valid_3d=l_valid,
        vectorized_valid_count=int(l_valid.sum()),
        vectorized_excluded_count=int((~l_valid).sum()),
        scalar_fallback_count=0,
    )
    return panel, factor_out, label_out


# ---------------------------------------------------------------------------
# 1. AUD-001 & AUD-002: Subthreshold dropout, missing entire group,
#    identical date mask, spread identity, synchronized non-overlapping wealth,
#    asymmetric missing labels & min_group_coverage, membership isolation
# ---------------------------------------------------------------------------


def test_quantile_subthreshold_missing_group_identity_and_sync_wealth() -> None:
    days = _gen_days(date(2024, 6, 3), 4)
    syms = ["A", "B", "C", "D", "E"]
    # Ranks every day: A(1), B(2), C(3) -> Q1; D(4), E(5) -> Q2
    f_vals = np.broadcast_to(np.array([1.0, 2.0, 3.0, 4.0, 5.0]), (1, 4, 5)).copy()
    f_valid = np.ones((1, 4, 5), dtype=bool)

    # d0: ENTIRE Q1 (A,B,C) missing labels, Q2=+20% -> MISSING_QUANTILE_GROUP (excluded!)
    # d1: Only 4 valid labels (A,B missing -> C=-50% in Q1, D=+10%, E=+10% in Q2)
    #     -> n_valid_pair=3 < 5 -> INSUFFICIENT_REALIZED_CROSS_SECTION (excluded!)
    # d2: All 5 valid -> Q1 mean = +10%, Q2 mean = 0% -> spread = -10% (VALID)
    # d3: All 5 valid -> Q1 mean = +4%,  Q2 mean = +8% -> spread = +4% (VALID)
    l_vals = np.array(
        [
            [
                [np.nan, np.nan, np.nan, 0.20, 0.20],  # d0: missing Q1
                [np.nan, np.nan, -0.50, 0.10, 0.10],  # d1: subthreshold n=3 < 5
                [0.10, 0.10, 0.10, 0.00, 0.00],  # d2: valid (Q1=+10%, Q2=0%, sp=-10%)
                [0.04, 0.04, 0.04, 0.08, 0.08],  # d3: valid (Q1=+4%,  Q2=+8%, sp=+4%)
            ]
        ],
        dtype=np.float64,
    )
    l_valid = np.isfinite(l_vals)

    panel, f_out, l_out = _make_synthetic_bundle(
        days, syms, f_vals, f_valid, l_vals, l_valid, factor_names=("MOM_20",), horizons=(1,)
    )
    masks = build_sample_eligibility_masks(panel, f_out, l_out, min_cross_section_size=5)
    dq, sq = compute_corrected_quantile_returns(
        panel, f_out, l_out, masks, n_groups=2, min_cross_section_size=5
    )

    nat_dq = dq[dq["sample_mode"] == "native"]
    # Verify exact exclusion reasons for d0 and d1
    assert nat_dq[nat_dq["date"] == days[0]]["eval_exclusion_reason"].iloc[0] == (
        "MISSING_QUANTILE_GROUP"
    )
    assert nat_dq[nat_dq["date"] == days[1]]["eval_exclusion_reason"].iloc[0] == (
        "INSUFFICIENT_REALIZED_CROSS_SECTION"
    )
    assert bool(nat_dq[nat_dq["date"] == days[2]]["is_eval_valid"].iloc[0]) is True
    assert bool(nat_dq[nat_dq["date"] == days[3]]["is_eval_valid"].iloc[0]) is True

    # Verify quantile membership NEVER changed despite missing labels on d0/d1
    q1_members = set(nat_dq[nat_dq["quantile_group"] == 1]["members"].unique())
    q2_members = set(nat_dq[nat_dq["quantile_group"] == 2]["members"].unique())
    assert q1_members == {"A,B,C"}
    assert q2_members == {"D,E"}

    # Verify identical evaluation dates & exact spread identity on d2 & d3 ONLY:
    # Q1 mean = (0.10 + 0.04)/2 = 0.07; Q2 mean = (0.00 + 0.08)/2 = 0.04; spread = -0.03
    nat_sq = sq[sq["sample_mode"] == "native"]
    r_q1 = nat_sq[nat_sq["quantile_group"] == 1].iloc[0]
    r_q2 = nat_sq[nat_sq["quantile_group"] == 2].iloc[0]
    assert int(r_q1["valid_eval_dates"]) == int(r_q2["valid_eval_dates"]) == 2
    assert int(r_q1["excluded_subthreshold_dates"]) == 2
    assert float(r_q1["mean_forward_return"]) == pytest.approx(0.07, abs=1e-12)
    assert float(r_q2["mean_forward_return"]) == pytest.approx(0.04, abs=1e-12)
    assert float(r_q2["mean_top_minus_bottom_spread"]) == pytest.approx(-0.03, abs=1e-12)
    assert float(r_q2["mean_forward_return"]) - float(r_q1["mean_forward_return"]) == pytest.approx(
        float(r_q2["mean_top_minus_bottom_spread"]), abs=1e-14
    )

    # Verify synchronized non-overlapping wealth uses identical date sequence (d2, d3) for Q1 & Q2!
    w_df = compute_synchronized_non_overlapping_wealth(
        dq, days, sample_mode="native", factor_name="MOM_20", horizon=1, n_groups=2
    )
    w_q1 = w_df[w_df["group_label"] == "Q1"]
    w_q2 = w_df[w_df["group_label"] == "Q2"]
    assert w_q1["date"].tolist() == w_q2["date"].tolist() == [days[2], days[3]]
    assert float(w_q1.iloc[-1]["cumulative_wealth"]) == pytest.approx(1.10 * 1.04, rel=1e-12)
    assert float(w_q2.iloc[-1]["cumulative_wealth"]) == pytest.approx(1.00 * 1.08, rel=1e-12)

    # Asymmetric missing labels with configurable min_group_coverage=0.80:
    # 6 stocks (Q1=3, Q2=3); Q1 has 2/3 valid (66.7% < 80%), total=5 -> BELOW_MIN_GROUP_COVERAGE
    syms6 = ["A", "B", "C", "D", "E", "F"]
    f6 = np.broadcast_to(np.array([1.0, 2.0, 3.0, 4.0, 5.0, 6.0]), (1, 1, 6)).copy()
    l6 = np.array([[[np.nan, 0.05, 0.05, 0.02, 0.02, 0.02]]])
    p6, fo6, lo6 = _make_synthetic_bundle(
        [days[0]],
        syms6,
        f6,
        np.ones((1, 1, 6), dtype=bool),
        l6,
        np.isfinite(l6),
        factor_names=("MOM_20",),
        horizons=(1,),
    )
    m6 = build_sample_eligibility_masks(p6, fo6, lo6, min_cross_section_size=5)
    dq6, _ = compute_corrected_quantile_returns(
        p6, fo6, lo6, m6, n_groups=2, min_cross_section_size=5, min_group_coverage=0.80
    )
    assert dq6[dq6["sample_mode"] == "native"]["eval_exclusion_reason"].iloc[0] == (
        "BELOW_MIN_GROUP_COVERAGE"
    )


# ---------------------------------------------------------------------------
# 2. AUD-003 & AUD-004: Native vs Common Sample & Benchmark Date Alignment
# ---------------------------------------------------------------------------


def test_native_vs_common_sample_and_benchmark_alignment_with_missing_bm() -> None:
    days = _gen_days(date(2024, 6, 3), 4)
    syms = ["A", "B", "C", "D", "E"]
    # Factor 0 (MOM_20) valid on all 4 days; Factor 1 (MOM_60) valid ONLY on d2 & d3.
    # On d0, d1: MOM_20 has +1.0 Rank IC; on d2, d3: MOM_20 has -1.0, MOM_60 has +1.0!
    f_vals = np.array(
        [
            [  # MOM_20
                [1, 2, 3, 4, 5],
                [1, 2, 3, 4, 5],
                [5, 4, 3, 2, 1],
                [5, 4, 3, 2, 1],
            ],
            [  # MOM_60
                [np.nan] * 5,
                [np.nan] * 5,
                [1, 2, 3, 4, 5],
                [1, 2, 3, 4, 5],
            ],
        ],
        dtype=np.float64,
    )
    f_valid = np.isfinite(f_vals)
    l_vals = np.broadcast_to(np.array([0.01, 0.02, 0.03, 0.04, 0.05]), (1, 4, 5)).copy()
    l_valid = np.ones((1, 4, 5), dtype=bool)
    # Benchmark 0050: d0=+10%, d1=+10%, d2=-5%, d3=MISSING!
    bm_map = {(0, 0): 0.10, (0, 1): 0.10, (0, 2): -0.05, (0, 3): None}

    panel, f_out, l_out = _make_synthetic_bundle(
        days,
        syms,
        f_vals,
        f_valid,
        l_vals,
        l_valid,
        factor_names=("MOM_20", "MOM_60"),
        horizons=(5,),
        bm_returns=bm_map,
    )
    masks = build_sample_eligibility_masks(panel, f_out, l_out, min_cross_section_size=5)
    _ic_df, nat_sum, com_sum = compute_ic_native_and_common(
        panel, f_out, l_out, masks, min_cross_section_size=5
    )

    # Native MOM_20 averages [+1, +1, -1, -1] = 0.0 (4d);
    # Common MOM_20 averages [-1, -1] = -1.0 (2d)
    assert float(
        nat_sum[nat_sum["factor_name"] == "MOM_20"]["mean_rank_ic"].iloc[0]
    ) == pytest.approx(0.0)
    assert int(nat_sum[nat_sum["factor_name"] == "MOM_20"]["valid_eval_date_count"].iloc[0]) == 4
    assert float(
        com_sum[com_sum["factor_name"] == "MOM_20"]["mean_rank_ic"].iloc[0]
    ) == pytest.approx(-1.0)
    assert float(
        com_sum[com_sum["factor_name"] == "MOM_60"]["mean_rank_ic"].iloc[0]
    ) == pytest.approx(1.0)
    assert int(com_sum[com_sum["factor_name"] == "MOM_20"]["valid_eval_date_count"].iloc[0]) == 2
    assert int(com_sum[com_sum["factor_name"] == "MOM_20"]["coverage_loss_dates"].iloc[0]) == 2

    # Benchmark alignment: d3 missing benchmark must NOT drop d3 from non-benchmark quantile stats,
    # MUST drop d3 ONLY from paired benchmark comparison!
    dq, sq = compute_corrected_quantile_returns(panel, f_out, l_out, masks, n_groups=2)
    assert (
        int(
            sq[(sq["sample_mode"] == "native") & (sq["factor_name"] == "MOM_60")][
                "valid_eval_dates"
            ].iloc[0]
        )
        == 2
    )

    bm_df = compute_benchmark_aligned_comparison(
        dq, l_out.labels_df, factor_names=("MOM_20", "MOM_60"), horizons=(5,), n_groups=2
    )
    m60_bm = bm_df[(bm_df["sample_mode"] == "native") & (bm_df["factor_name"] == "MOM_60")].iloc[0]
    # Unconditional 0050 mean = (+10% + 10% - 5%) / 3 = +5%
    assert float(m60_bm["unconditional_benchmark_mean"]) == pytest.approx(0.05, abs=1e-12)
    # Aligned MOM_60 benchmark = ONLY d2 = -5% (d3 missing -> benchmark_missing_dates == 1)
    assert float(m60_bm["aligned_benchmark_mean"]) == pytest.approx(-0.05, abs=1e-12)
    assert int(m60_bm["benchmark_matched_dates"]) == 1
    assert int(m60_bm["benchmark_missing_dates"]) == 1
    # High quantile on d2 (D=4%, E=5% -> 4.5%) minus aligned benchmark (-5%) = +9.5%
    assert float(m60_bm["high_quantile_excess_return"]) == pytest.approx(0.095, abs=1e-12)


# ---------------------------------------------------------------------------
# 3. AUD-005 & AUD-007: Configurable thresholds, calendar-aware rolling IC,
#    and consecutive trading-session turnover
# ---------------------------------------------------------------------------


def test_configurable_diagnostics_thresholds_rolling_gap_and_consecutive_turnover() -> None:
    days = _gen_days(date(2024, 6, 3), 30)
    syms = ["A", "B", "C", "D", "E"]
    # Days 0..4: 5 valid stocks (corr = +1.0); Days 5..24: ONLY 3 valid stocks (corr = -1.0, gap!);
    # Days 25..29: 5 valid stocks again (corr = +1.0, shifted top group).
    f_vals = np.full((2, 30, 5), np.nan, dtype=np.float64)
    for t in list(range(0, 5)) + list(range(25, 30)):
        f_vals[0, t, :] = [1, 2, 3, 4, 5] if t < 25 else [5, 4, 3, 2, 1]
        f_vals[1, t, :] = f_vals[0, t, :]
    for t in range(5, 25):
        f_vals[0, t, :3] = [1, 2, 3]
        f_vals[1, t, :3] = [3, 2, 1]
    f_valid = np.isfinite(f_vals)
    l_vals = np.broadcast_to(np.array([0.01, 0.02, 0.03, 0.04, 0.05]), (1, 30, 5)).copy()
    l_valid = np.ones((1, 30, 5), dtype=bool)

    panel, f_out, l_out = _make_synthetic_bundle(
        days,
        syms,
        f_vals,
        f_valid,
        l_vals,
        l_valid,
        factor_names=("MOM_20", "MOM_60"),
        horizons=(1,),
    )
    masks = build_sample_eligibility_masks(panel, f_out, l_out, min_cross_section_size=5)
    ic_df, _, _ = compute_ic_native_and_common(panel, f_out, l_out, masks, min_cross_section_size=5)
    dq, _ = compute_corrected_quantile_returns(panel, f_out, l_out, masks, n_groups=2)

    # With diagnostics_min_cross_section_size=5, the 20 n=3 gap days are excluded -> corr == +1.0!
    diag5 = compute_consistent_diagnostics(
        panel,
        f_out,
        l_out,
        masks,
        ic_df,
        dq,
        min_cross_section_size=5,
        diagnostics_min_cross_section_size=5,
        n_groups=2,
    )
    assert float(diag5.factor_correlation_matrix.loc["MOM_20", "MOM_60"]) == pytest.approx(1.0)
    assert int(diag5.factor_correlation_dates.loc["MOM_20", "MOM_60"]) == 10

    # Top-group turnover MUST NOT count the 21-session gap jump (day 4 -> day 25) as daily turnover!
    t_row = diag5.top_group_turnover_df[
        (diag5.top_group_turnover_df["sample_mode"] == "native")
        & (diag5.top_group_turnover_df["factor_name"] == "MOM_20")
    ].iloc[0]
    assert int(t_row["gap_spanning_transitions_excluded"]) == 1
    assert int(t_row["max_unobserved_gap_sessions"]) == 21
    assert int(t_row["consecutive_session_transitions"]) == 8  # (0->1..3->4) + (25->26..28->29)
    assert float(t_row["mean_consecutive_daily_turnover"]) == pytest.approx(0.0)

    # Calendar-aware rolling IC (window=10, min_periods=5):
    # On day 25 (after 20-day gap), trailing 10-day calendar window has ONLY 1 valid day (day 25)
    # -> rolling_mean_rank_ic MUST be NaN (never mixes day 0..4 into day 25)!
    roll = compute_calendar_aware_rolling_ic(
        ic_df, days, sample_mode="native", factor_name="MOM_20", horizon=1, window=10, min_periods=5
    )
    assert pd.isna(roll.loc[roll["date"] == days[25], "rolling_mean_rank_ic"].iloc[0])
    assert pd.isna(roll.loc[roll["date"] == days[15], "rolling_mean_rank_ic"].iloc[0])
    # By day 29 (5 consecutive valid days 25..29, all -1.0), rolling mean == -1.0!
    assert float(
        roll.loc[roll["date"] == days[29], "rolling_mean_rank_ic"].iloc[0]
    ) == pytest.approx(-1.0)


# ---------------------------------------------------------------------------
# 4. Ranking Numerical Stability & Permutation Invariance
# ---------------------------------------------------------------------------


def test_ranking_zero_canonicalization_stability_and_permutation_invariance() -> None:
    raw = np.array([0.0, -1.1102230246251565e-16, 2.220446049250313e-16, 1e-5, -1e-5])
    raw_copy = raw.copy()
    can = canonicalize_for_ranking(raw, zero_eps=1e-12)
    # Raw array untouched; near-zero ULP artifacts map to exact 0.0; 1e-5 preserved!
    np.testing.assert_array_equal(raw, raw_copy)
    np.testing.assert_array_equal(can[:3], [0.0, 0.0, 0.0])
    assert can[3] == 1e-5
    assert can[4] == -1e-5

    # Spearman IC with -1.11e-16 artifact matches exact 0.0 across ALL 120 permutations!
    x_base = [10.0, 20.0, 30.0, 40.0, 50.0]
    y_ulp = [-0.03, -1.1102230246251565e-16, 0.0, 0.02, 0.05]
    y_exact = [-0.03, 0.0, 0.0, 0.02, 0.05]
    expected_ic = spearman_corr_canonical(x_base, y_exact)
    assert spearman_corr_canonical(x_base, y_ulp) == pytest.approx(expected_ic, abs=1e-15)

    for perm in itertools.permutations(range(5)):
        xp = [x_base[i] for i in perm]
        yp = [y_ulp[i] for i in perm]
        assert spearman_corr_canonical(xp, yp) == pytest.approx(expected_ic, abs=1e-15)


# ---------------------------------------------------------------------------
# 5. Future-Label Mutation Isolation & End-to-End Reproducibility
# ---------------------------------------------------------------------------


def test_exp001c_future_label_mutation_and_end_to_end_reproducibility(tmp_path: Path) -> None:
    days = _gen_days(date(2024, 1, 2), 30)
    syms = ["1001", "1002", "1003", "1004", "1005", "1006"]
    price_rows: list[dict[str, Any]] = []
    for s_idx, sym in enumerate(syms, start=1):
        drift = 1.0 + 0.002 * s_idx
        for i, d in enumerate(days):
            px = 50.0 * (drift**i)
            price_rows.append(
                {
                    "date": d,
                    "symbol": sym,
                    "open": px,
                    "high": px,
                    "low": px,
                    "close": px,
                    "volume": 5000,
                    "turnover": 5000.0 * px,
                    "is_halted": False,
                    "trading_status": "TRADING",
                    "market": "TWSE",
                    "research_eligible": True,
                    "eligibility_reason": "ELIGIBLE_RESEARCH_MARKET",
                    "available_at": _dt(d, 13, 30),
                }
            )
    for i, d in enumerate(days):
        price_rows.append(
            {
                "date": d,
                "symbol": "0050",
                "open": 100.0 + i,
                "high": 100.0 + i,
                "low": 100.0 + i,
                "close": 100.0 + i,
                "volume": 5000,
                "turnover": 5000.0 * (100.0 + i),
                "is_halted": False,
                "trading_status": "TRADING",
                "market": "TWSE",
                "research_eligible": True,
                "eligibility_reason": "ELIGIBLE_RESEARCH_MARKET",
                "available_at": _dt(d, 13, 30),
            }
        )

    sm_rows = [
        {
            "symbol": s,
            "name": s,
            "security_type": "etf" if s == "0050" else "common_stock",
            "market": "TWSE",
            "industry": "Tech",
            "listing_date": date(2020, 1, 1),
            "delisting_date": None,
            "par_value_twd": 10.0,
            "par_value_provenance": "HISTORICAL_VERIFIED",
            "effective_date": date(2020, 1, 1),
            "available_at": _dt(date(2020, 1, 1), 9, 0),
        }
        for s in [*syms, "0050"]
    ]

    storage = ParquetDuckDBStorage(tmp_path / "data")
    storage.write(
        DatasetName.TRADING_CALENDAR.value,
        pd.DataFrame(
            {
                "date": days,
                "is_trading_day": [True] * len(days),
                "holiday_name": [None] * len(days),
                "session_type": ["REGULAR"] * len(days),
            }
        ),
        metadata={"source": "twse"},
    )
    storage.write(
        DatasetName.SECURITY_MASTER.value, pd.DataFrame(sm_rows), metadata={"source": "twse"}
    )
    storage.write(
        DatasetName.DAILY_PRICES.value, pd.DataFrame(price_rows), metadata={"source": "finmind"}
    )
    storage.write(
        DatasetName.CORPORATE_ACTIONS.value,
        normalize_corporate_actions_frame(pd.DataFrame()),
        metadata={"source": "finmind"},
    )
    storage.append_coverage(
        DatasetName.CORPORATE_ACTIONS.value,
        [
            CoverageRecord(
                dataset=DatasetName.CORPORATE_ACTIONS.value,
                symbol=s,
                start_date=days[0],
                end_date=days[-1],
                provider="finmind",
                capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
                status=CoverageStatus.COMPLETE,
                row_count=0,
                is_empty_authoritative=True,
                retrieved_at=_dt(days[-1], 18, 0),
                data_version="v0001",
            )
            for s in [*syms, "0050"]
        ],
    )
    cal = TaiwanTradingCalendar.from_trading_days(days)
    DataSyncPipeline(FinMindProvider(), storage, cal).build_total_return_prices(
        incremental=False, require_coverage=True
    )

    cfg = Exp001CConfig(
        experiment=ExperimentIdentityConfig(name="exp001c_test", seed=42),
        data=ExperimentDataConfig(
            path=str(tmp_path / "data"),
            benchmark_symbol="0050",
            start_date=days[20],
            end_date=days[25],
        ),
        factors=ExperimentFactorsConfig(windows=[20]),
        labels=ExperimentLabelsConfig(horizons=[1, 5]),
        analysis=Exp001CAnalysisConfig(min_cross_section_size=5, quantiles=2),
        output=Exp001COutputConfig(
            base_dir=str(tmp_path / "out"),
            exp001_reference_dir=str(tmp_path / "nonexistent_1"),
            exp001b_reference_dir=str(tmp_path / "nonexistent_b"),
        ),
    )
    r1 = run_exp001c(cfg, run_id_override="r1", generate_report=True)
    r2 = run_exp001c(cfg, run_id_override="r2", generate_report=False)

    # All 12 required outputs exist
    for fname in (
        "metadata.json",
        "config.yaml",
        "factors.parquet",
        "forward_returns.parquet",
        "daily_ic.parquet",
        "quantile_returns.parquet",
        "native_summary.csv",
        "common_summary.csv",
        "benchmark_aligned.csv",
        "exclusions.csv",
        "comparison.json",
        "report.html",
    ):
        assert (r1.output_dir / fname).is_file(), f"Missing {fname}"

    # Bit-for-bit reproducibility
    for pq in (
        "factors.parquet",
        "forward_returns.parquet",
        "daily_ic.parquet",
        "quantile_returns.parquet",
    ):
        pd.testing.assert_frame_equal(
            pd.read_parquet(r1.output_dir / pq), pd.read_parquet(r2.output_dir / pq)
        )
    for csv_f in (
        "native_summary.csv",
        "common_summary.csv",
        "benchmark_aligned.csv",
        "exclusions.csv",
    ):
        assert (r1.output_dir / csv_f).read_text() == (r2.output_dir / csv_f).read_text()

    # Future-label mutation after days[23]: factors & membership on days[20..23] stay identical!
    q_before = pd.read_parquet(r1.output_dir / "quantile_returns.parquet")
    f_before = pd.read_parquet(r1.output_dir / "factors.parquet")

    dp_mut = pd.DataFrame(price_rows)
    dp_mut.loc[dp_mut["date"] > days[23], ["open", "high", "low", "close"]] = 1.0
    storage.write(DatasetName.DAILY_PRICES.value, dp_mut, metadata={"source": "finmind"})
    DataSyncPipeline(FinMindProvider(), storage, cal).build_total_return_prices(
        incremental=False, require_coverage=True
    )
    r_mut = run_exp001c(cfg, run_id_override="r_mut", generate_report=False)
    f_mut = pd.read_parquet(r_mut.output_dir / "factors.parquet")
    q_mut = pd.read_parquet(r_mut.output_dir / "quantile_returns.parquet")

    pd.testing.assert_frame_equal(
        f_before[f_before["date"] <= days[23]].reset_index(drop=True),
        f_mut[f_mut["date"] <= days[23]].reset_index(drop=True),
    )
    assert (
        q_before[q_before["date"] <= days[23]]["members"].tolist()
        == q_mut[q_mut["date"] <= days[23]]["members"].tolist()
    )
