"""Independent statistical, methodological, and common-sample audit tests for EXP001.

Verifies:
- 50-digit Decimal daily Pearson IC and Spearman Rank IC (average ties, constant input)
- Exact reconciliation of summary.csv and exclusions.csv against parquet tables
- Quantile assignment independence from future label availability
- Reproducible evidence for audit findings EXP001-AUD-001 through EXP001-AUD-008
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal, getcontext
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from experiments.exp001_momentum.analysis import (
    compute_non_overlapping_cumulative_returns,
    compute_quantile_returns,
)

getcontext().prec = 50

BASELINE_DIR = Path("outputs/exp001_momentum/baseline_2024_2025")


def _dec_avg_ranks(vals: list[Decimal]) -> list[Decimal]:
    n = len(vals)
    indexed = sorted(enumerate(vals), key=lambda item: item[1])
    ranks = [Decimal(0)] * n
    i = 0
    while i < n:
        j = i + 1
        while j < n and indexed[j][1] == indexed[i][1]:
            j += 1
        avg = (Decimal(i + 1) + Decimal(j)) / Decimal(2)
        for k in range(i, j):
            ranks[indexed[k][0]] = avg
        i = j
    return ranks


def _dec_pearson(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 2 or len(xs) != len(ys):
        return None
    dx = [Decimal(str(v)) for v in xs]
    dy = [Decimal(str(v)) for v in ys]
    if min(dx) == max(dx) or min(dy) == max(dy):
        return None
    n = Decimal(len(dx))
    mx = sum(dx) / n
    my = sum(dy) / n
    num = sum((a - mx) * (b - my) for a, b in zip(dx, dy, strict=True))
    sx = sum((a - mx) ** 2 for a in dx)
    sy = sum((b - my) ** 2 for b in dy)
    denom = (sx * sy).sqrt()
    if denom == 0:
        return None
    return float(num / denom)


def _dec_spearman(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 2 or len(xs) != len(ys):
        return None
    dx = [Decimal(str(v)) for v in xs]
    dy = [Decimal(str(v)) for v in ys]
    if min(dx) == max(dx) or min(dy) == max(dy):
        return None
    rx = _dec_avg_ranks(dx)
    ry = _dec_avg_ranks(dy)
    return _dec_pearson([float(v) for v in rx], [float(v) for v in ry])


@pytest.fixture(scope="module")
def baseline_tables() -> dict[str, pd.DataFrame]:
    return {
        "factors": pd.read_parquet(BASELINE_DIR / "factors.parquet"),
        "labels": pd.read_parquet(BASELINE_DIR / "forward_returns.parquet"),
        "daily_ic": pd.read_parquet(BASELINE_DIR / "daily_ic.parquet"),
        "quantiles": pd.read_parquet(BASELINE_DIR / "quantile_returns.parquet"),
        "summary": pd.read_csv(BASELINE_DIR / "summary.csv"),
        "exclusions": pd.read_csv(BASELINE_DIR / "exclusions.csv", dtype={"symbol": str}),
    }


def test_independent_decimal_ic_and_summary_reconciliation(
    baseline_tables: dict[str, pd.DataFrame],
) -> None:
    """Independently verify all 1,726 valid daily ICs and all 12 rows of summary.csv."""
    fac = baseline_tables["factors"]
    lbl = baseline_tables["labels"]
    dic = baseline_tables["daily_ic"]
    summary = baseline_tables["summary"]

    stock_lbl = lbl[~lbl["is_benchmark"].astype(bool)]
    max_err = 0.0
    valid_count = 0

    for (fn, h), grp in dic.groupby(["factor_name", "horizon"]):
        f_sub = fac[(fac["factor_name"] == fn) & fac["is_valid"] & fac["value"].notna()]
        l_sub = stock_lbl[
            (stock_lbl["horizon"] == h)
            & stock_lbl["is_valid"]
            & stock_lbl["forward_return"].notna()
        ]
        f_by_d = {d: g.set_index("symbol")["value"] for d, g in f_sub.groupby("date")}
        l_by_d = {d: g.set_index("symbol")["forward_return"] for d, g in l_sub.groupby("date")}
        for row in grp.itertuples(index=False):
            fs = f_by_d.get(row.date)
            ls = l_by_d.get(row.date)
            common = (
                sorted(set(fs.index) & set(ls.index)) if (fs is not None and ls is not None) else []
            )
            if len(common) < 5:
                assert row.ic_status != "VALID"
            else:
                p = _dec_pearson(fs.loc[common].tolist(), ls.loc[common].tolist())
                s = _dec_spearman(fs.loc[common].tolist(), ls.loc[common].tolist())
                assert p is not None and s is not None
                assert row.ic_status == "VALID"
                max_err = max(max_err, abs(p - row.pearson_ic), abs(s - row.spearman_ic))
                valid_count += 1

    assert valid_count == 1726
    assert max_err < 1e-14

    for row in summary.itertuples(index=False):
        sub = dic[
            (dic["factor_name"] == row.factor_name)
            & (dic["horizon"] == row.horizon)
            & (dic["ic_status"] == "VALID")
        ]
        assert len(sub) == row.valid_eval_date_count
        assert int(sub["n_valid_pair"].sum()) == row.valid_obs_count
        assert abs(sub["pearson_ic"].mean() - row.mean_ic) < 1e-12
        assert abs(sub["spearman_ic"].mean() - row.mean_rank_ic) < 1e-12
        assert abs(sub["spearman_ic"].std(ddof=1) - row.std_rank_ic) < 1e-12
        assert (
            abs((sub["spearman_ic"].mean() / sub["spearman_ic"].std(ddof=1)) - row.rank_icir)
            < 1e-12
        )
        assert abs((sub["spearman_ic"] > 0).mean() - row.positive_rank_ic_ratio) < 1e-12


def test_quantile_membership_strictly_independent_of_future_horizons(
    baseline_tables: dict[str, pd.DataFrame],
) -> None:
    """Group membership on any decision date must be identical across h=1,5,10,20."""
    qr = baseline_tables["quantiles"]
    for fn in ("MOM_20", "MOM_60", "MOM_120"):
        ref = qr[(qr["factor_name"] == fn) & (qr["horizon"] == 1)][
            ["date", "quantile_group", "members"]
        ].reset_index(drop=True)
        for h in (5, 10, 20):
            cur = qr[(qr["factor_name"] == fn) & (qr["horizon"] == h)][
                ["date", "quantile_group", "members"]
            ].reset_index(drop=True)
            assert ref.equals(cur)


def test_audit_001_quantile_subthreshold_dropout_flips_mom120_h20_spread(
    baseline_tables: dict[str, pd.DataFrame],
) -> None:
    """Reproduce EXP001-AUD-001 (P1): 42/71 sub-threshold days flip MOM_120 h=20 spread sign."""
    qr = baseline_tables["quantiles"]
    sub = qr[(qr["factor_name"] == "MOM_120") & (qr["horizon"] == 20)]
    q1 = sub[sub["quantile_group"] == 1].set_index("date")
    q2 = sub[sub["quantile_group"] == 2].set_index("date")

    total_valid_labels = q1["valid_label_count"] + q2["valid_label_count"]
    mask_ge5 = total_valid_labels >= 5
    mask_lt5 = total_valid_labels < 5

    # Exact date counts
    assert len(q1) == 71
    assert int(mask_ge5.sum()) == 29
    assert int(mask_lt5.sum()) == 42
    assert int((q1["valid_label_count"] == 1).sum()) == 33

    # Sign reversal between threshold-compliant (29d) and pooled (71d) spread
    reported_spread = float(q1["top_minus_bottom_spread"].mean())
    valid_cs_spread = float(q1.loc[mask_ge5, "top_minus_bottom_spread"].mean())
    sub_cs_spread = float(q1.loc[mask_lt5, "top_minus_bottom_spread"].mean())

    assert reported_spread > 0.038  # +3.887% reported
    assert valid_cs_spread < -0.004  # -0.498% on n_valid_pair >= 5 (matches negative Rank IC!)
    assert sub_cs_spread > 0.068  # +6.915% on sub-threshold dropout days


def test_audit_002_quantile_summary_and_cumulative_curve_date_misalignment() -> None:
    """Reproduce EXP001-AUD-002 (P1): unmatched observation dates break mean(Q2)-mean(Q1)=spread."""
    d1, d2 = date(2024, 1, 2), date(2024, 1, 3)
    factors = pd.DataFrame(
        [
            {"date": d, "symbol": sym, "factor_name": "MOM_20", "value": val, "is_valid": True}
            for d in (d1, d2)
            for sym, val in [("A", 1.0), ("B", 2.0), ("C", 3.0), ("D", 4.0), ("E", 5.0)]
        ]
    )
    # On d1, Q1 (A,B,C) has 100% label dropout while Q2 (D,E) returns +20%.
    # On d2, Q1 returns +10% and Q2 returns 0% (true matched-date spread = -10%).
    labels = pd.DataFrame(
        [
            {
                "date": d1,
                "symbol": sym,
                "horizon": 1,
                "is_benchmark": False,
                "forward_return": np.nan,
                "is_valid": False,
            }
            for sym in ("A", "B", "C")
        ]
        + [
            {
                "date": d1,
                "symbol": sym,
                "horizon": 1,
                "is_benchmark": False,
                "forward_return": 0.20,
                "is_valid": True,
            }
            for sym in ("D", "E")
        ]
        + [
            {
                "date": d2,
                "symbol": sym,
                "horizon": 1,
                "is_benchmark": False,
                "forward_return": 0.10,
                "is_valid": True,
            }
            for sym in ("A", "B", "C")
        ]
        + [
            {
                "date": d2,
                "symbol": sym,
                "horizon": 1,
                "is_benchmark": False,
                "forward_return": 0.00,
                "is_valid": True,
            }
            for sym in ("D", "E")
        ]
    )

    daily_q, summary_q = compute_quantile_returns(
        factors, labels, n_groups=2, min_cross_section_size=5
    )
    q1_row = summary_q[summary_q["group_label"] == "Q1"].iloc[0]
    q2_row = summary_q[summary_q["group_label"] == "Q2"].iloc[0]

    # Confirmed defect: Q1 averages 1 date, Q2 averages 2 dates -> violates Q2-Q1 == spread
    assert int(q1_row["valid_dates"]) == 1
    assert int(q2_row["valid_dates"]) == 2
    assert int(q1_row["valid_spread_dates"]) == 1
    assert abs(float(q2_row["mean_forward_return"]) - float(q1_row["mean_forward_return"])) < 1e-12
    assert abs(float(q1_row["mean_top_minus_bottom_spread"]) - (-0.10)) < 1e-12

    # Confirmed defect in non-overlapping cumulative curve: Q2 compounds d1+d2 while Q1 only d2
    cum = compute_non_overlapping_cumulative_returns(
        daily_q, [d1, d2], factor_name="MOM_20", horizon=1
    )
    q1_dates = cum[cum["group_label"] == "Q1"]["date"].tolist()
    q2_dates = cum[cum["group_label"] == "Q2"]["date"].tolist()
    assert q1_dates == [d2]
    assert q2_dates == [d1, d2]


def test_audit_003_common_sample_inverts_factor_ranking_on_all_horizons(
    baseline_tables: dict[str, pd.DataFrame],
) -> None:
    """Verify EXP001-AUD-003 (P2): identical-sample comparison flips MOM_120 > MOM_60 > MOM_20."""
    fac = baseline_tables["factors"]
    lbl = baseline_tables["labels"]
    stock_lbl = lbl[~lbl["is_benchmark"].astype(bool)]

    vf = fac[fac["is_valid"] & fac["value"].notna()]
    piv_f = vf.pivot(index=["date", "symbol"], columns="factor_name", values="value").dropna()

    expected_dates = {1: 67, 5: 59, 10: 49, 20: 29}
    for h, exp_n in expected_dates.items():
        vl = stock_lbl[
            (stock_lbl["horizon"] == h)
            & stock_lbl["is_valid"]
            & stock_lbl["forward_return"].notna()
        ].set_index(["date", "symbol"])["forward_return"]
        joined = piv_f.join(vl, how="inner").dropna()

        ics: dict[str, list[float]] = {"MOM_20": [], "MOM_60": [], "MOM_120": []}
        for _d, grp in joined.groupby(level="date"):
            if len(grp) < 5:
                continue
            y = grp["forward_return"].tolist()
            for fn in ("MOM_20", "MOM_60", "MOM_120"):
                val = _dec_spearman(grp[fn].tolist(), y)
                assert val is not None
                ics[fn].append(val)

        assert len(ics["MOM_20"]) == exp_n
        m20 = float(np.mean(ics["MOM_20"]))
        m60 = float(np.mean(ics["MOM_60"]))
        m120 = float(np.mean(ics["MOM_120"]))
        # Complete reversal across ALL four holding horizons!
        assert m120 > m60 > m20, (
            f"h={h}: expected MOM_120 > MOM_60 > MOM_20, got {m120}, {m60}, {m20}"
        )


def test_audit_004_benchmark_0050_regime_misalignment(
    baseline_tables: dict[str, pd.DataFrame],
) -> None:
    """Verify EXP001-AUD-004 (P2): full 0050 (+2.80%) diverges from MOM_120 dates (-1.91%)."""
    lbl = baseline_tables["labels"]
    dic = baseline_tables["daily_ic"]
    bm20 = lbl[
        lbl["is_benchmark"].astype(bool)
        & (lbl["horizon"] == 20)
        & lbl["is_valid"].astype(bool)
        & lbl["forward_return"].notna()
    ].set_index("date")["forward_return"]

    full_mean = float(bm20.mean())
    m120_dates = dic[
        (dic["factor_name"] == "MOM_120") & (dic["horizon"] == 20) & (dic["ic_status"] == "VALID")
    ]["date"].tolist()
    aligned_mean = float(bm20.reindex(m120_dates).dropna().mean())

    assert full_mean > 0.027  # +2.795% full 2024-2025
    assert aligned_mean < -0.019  # -1.910% on MOM_120 h=20 eval dates (4.71pp gap)


def test_audit_005_and_008_exclusions_and_correlation_threshold_reconciliation(
    baseline_tables: dict[str, pd.DataFrame],
) -> None:
    """Verify exclusions.csv totals and correlation n>=3 vs n>=5 divergence (EXP001-AUD-005/008)."""
    fac = baseline_tables["factors"]
    lbl = baseline_tables["labels"]
    excl = baseline_tables["exclusions"]

    # Stock exclusions match 100%, while 76 benchmark 0050 exclusions are omitted
    assert int((~fac["is_valid"]).sum()) == int(excl[excl["stage"] == "factor"]["count"].sum())
    stock_lbl = lbl[~lbl["is_benchmark"].astype(bool)]
    assert int((~stock_lbl["is_valid"]).sum()) == int(excl[excl["stage"] == "label"]["count"].sum())
    bm_lbl = lbl[lbl["is_benchmark"].astype(bool)]
    assert int((~bm_lbl["is_valid"]).sum()) == 76

    # Factor correlation divergence between n>=3 (prod, includes 2025) and n>=5 (IC regime)
    vf = fac[fac["is_valid"] & fac["value"].notna()]
    piv_f = vf.pivot(index=["date", "symbol"], columns="factor_name", values="value").dropna()
    c_ge3: list[float] = []
    c_ge5: list[float] = []
    for _d, grp in piv_f[["MOM_60", "MOM_120"]].groupby(level="date"):
        if len(grp) >= 3:
            r = _dec_spearman(grp["MOM_60"].tolist(), grp["MOM_120"].tolist())
            assert r is not None
            c_ge3.append(r)
            if len(grp) >= 5:
                c_ge5.append(r)

    assert len(c_ge3) == 282
    assert len(c_ge5) == 71
    assert abs(float(np.mean(c_ge3)) - 0.571) < 0.002
    assert abs(float(np.mean(c_ge5)) - 0.847) < 0.002


def test_audit_007_and_008_blackout_gaps_and_median_semantics(
    baseline_tables: dict[str, pd.DataFrame],
) -> None:
    """Verify EXP001-AUD-007 (52D/73D blackout gaps) and EXP001-AUD-008 (median semantics)."""
    qr = baseline_tables["quantiles"]
    dic = baseline_tables["daily_ic"]
    fac = baseline_tables["factors"]

    cal_dates = sorted(fac["date"].dropna().unique().tolist())
    cal_idx = {d: i for i, d in enumerate(cal_dates)}

    # EXP001-AUD-007a: MOM_120 quantile dates jump 52 trading days (2024-08-20 -> 2024-11-07)
    m120_q_dates = (
        qr[(qr["factor_name"] == "MOM_120") & (qr["horizon"] == 1) & (qr["quantile_group"] == 2)]
        .sort_values("date")["date"]
        .tolist()
    )
    q_gaps = [
        cal_idx[m120_q_dates[i]] - cal_idx[m120_q_dates[i - 1]]
        for i in range(1, len(m120_q_dates))
        if cal_idx[m120_q_dates[i]] - cal_idx[m120_q_dates[i - 1]] > 1
    ]
    assert q_gaps == [52]

    # EXP001-AUD-007b: MOM_120 h=20 valid IC dates jump 73 trading days (2024-07-18 -> 2024-11-07)
    m120_ic_dates = (
        dic[
            (dic["factor_name"] == "MOM_120")
            & (dic["horizon"] == 20)
            & (dic["ic_status"] == "VALID")
        ]
        .sort_values("date")["date"]
        .tolist()
    )
    ic_gaps = [
        cal_idx[m120_ic_dates[i]] - cal_idx[m120_ic_dates[i - 1]]
        for i in range(1, len(m120_ic_dates))
        if cal_idx[m120_ic_dates[i]] - cal_idx[m120_ic_dates[i - 1]] > 1
    ]
    assert ic_gaps == [73]

    # EXP001-AUD-008: mean(daily medians) != median(daily means) in quantile summary
    sub = qr[(qr["factor_name"] == "MOM_20") & (qr["horizon"] == 20) & (qr["quantile_group"] == 1)]
    mean_of_daily_meds = float(sub["median_forward_return"].mean())
    median_of_daily_means = float(sub["mean_forward_return"].median())
    assert abs(mean_of_daily_meds - median_of_daily_means) > 0.01
