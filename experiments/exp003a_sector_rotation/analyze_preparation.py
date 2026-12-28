"""Offline reproducible diagnostics for EXP003A research preparation.

Generates strictly isolated artifacts inside ``experiments/exp003a_sector_rotation/``:
- ``industry_classification_coverage.csv``
- ``group_universe_comparison.csv``
- ``preparation_diagnostics.json``

Hard guarantees:
- Read-only access to ``data/exp002a_historical/processed/`` and
  ``outputs/exp002a_2_historical/monthly_universe_strict.parquet``.
- Zero 2026 holdout price, calendar, or static metadata leakage.
- Zero external HTTP requests or FinMind API quota usage.
- Zero modification to production code, audit tests, or Session A/B files.
- Reuses ``experiments.exp002a_universe.universe.build_historical_universe`` in a
  single pass (no duplicate market data pipeline).
- Explicitly marks local industry classifications as non-PIT snapshots.
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from experiments.exp002a_universe.universe import (
    HistoricalUniverseConfig,
    build_historical_universe,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
EXP_DIR = Path(__file__).resolve().parent

DAILY_PRICES_PATH = REPO_ROOT / "data/exp002a_historical/processed/daily_prices.parquet"
SECURITY_MASTER_PATH = REPO_ROOT / "data/exp002a_historical/processed/security_master.parquet"
TRADING_CALENDAR_PATH = REPO_ROOT / "data/exp002a_historical/processed/trading_calendar.parquet"
STRICT_TOP200_PATH = REPO_ROOT / "outputs/exp002a_2_historical/monthly_universe_strict.parquet"

MAX_AUTHORIZED_DATE = date(2025, 12, 31)
MAX_AUTHORIZED_HOLDING_MONTH = "2025-12"
POST_2023_CUTOFF_STR = "2023-07-03"

NON_PIT_STATUS = "NON_PIT_SNAPSHOT_PROXY_FOR_STRUCTURAL_DIAGNOSTICS_ONLY"
NON_PIT_L1_LAYER_STATUS = "UNVERIFIED_SNAPSHOT_DIAGNOSTIC_ONLY"
POST_2023_07_03_CATEGORIES = frozenset({"綠能環保", "數位雲端", "運動休閒", "居家生活", "觀光餐旅"})
KNOWN_NON_COMMON_MISSING_SM = frozenset({"00769B", "00797B"})

# 84 selection months: 2018-12 .. 2025-11 -> holding months 2019-01 .. 2025-12
SELECTION_MONTHS: list[str] = [
    f"{y:04d}-{m:02d}"
    for y in range(2018, 2026)
    for m in range(1, 13)
    if (y, m) >= (2018, 12) and (y, m) <= (2025, 11)
]
assert len(SELECTION_MONTHS) == 84

MIN_GROUP_SIZES: tuple[int, ...] = (3, 5, 10)

UNIVERSE_ORDER: list[tuple[str, str]] = [
    ("A_TOP200_STRICT", "Monthly Top 200 strict (price>=10, TO>=50M, 0 susp)"),
    ("B_ELIGIBLE_ORDINARY", "All PIT-eligible ordinary stocks (age>=252d, uncapped)"),
    ("C1_BROAD_LIQ_10M", "Broad liquid (price>=10, TO>=10M, traded>=18, uncapped)"),
    ("C2_BROAD_LIQ_20M", "Broad liquid (price>=10, TO>=20M, traded>=18, uncapped)"),
    (
        "C3_BROAD_LIQ_50M_UNCAPPED",
        "Liquid uncapped (price>=10, TO>=50M, 0 susp, uncapped)",
    ),
]


def _to_date_val(val: Any) -> date | None:
    if val is None or (isinstance(val, float) and np.isnan(val)):
        return None
    if isinstance(val, pd.Timestamp):
        return None if pd.isna(val) else val.date()
    if isinstance(val, date):
        return val
    s = str(val).strip()
    if not s or s.lower() in {"nat", "none", "nan"}:
        return None
    return date.fromisoformat(s[:10])


def enforce_no_2026_holdout(
    daily_prices_df: pd.DataFrame,
    trading_calendar_df: pd.DataFrame,
    strict_top200_df: pd.DataFrame | None = None,
    *,
    max_date: date = MAX_AUTHORIZED_DATE,
    max_holding_month: str = MAX_AUTHORIZED_HOLDING_MONTH,
) -> None:
    """Raise ValueError immediately if any 2026 holdout row is detected."""
    dp_dates = [_to_date_val(v) for v in daily_prices_df["date"].drop_duplicates().tolist()]
    dp_valid = [d for d in dp_dates if d is not None]
    if dp_valid and max(dp_valid) > max_date:
        raise ValueError(
            f"2026 holdout guard triggered: daily_prices max date {max(dp_valid)} > {max_date}"
        )

    cal_dates = [_to_date_val(v) for v in trading_calendar_df["date"].drop_duplicates().tolist()]
    cal_valid = [d for d in cal_dates if d is not None]
    if cal_valid and max(cal_valid) > max_date:
        raise ValueError(
            f"2026 holdout guard triggered: trading_calendar max date {max(cal_valid)} > {max_date}"
        )

    if strict_top200_df is not None and not strict_top200_df.empty:
        max_hm = str(strict_top200_df["holding_month"].max())
        if max_hm > max_holding_month:
            raise ValueError(
                f"2026 holdout guard triggered: strict_top200 max holding_month "
                f"{max_hm} > {max_holding_month}"
            )


def mask_security_master_at_cutoff(
    security_master_df: pd.DataFrame,
    *,
    cutoff: date = MAX_AUTHORIZED_DATE,
) -> tuple[pd.DataFrame, dict[str, int]]:
    """Exclude rows listed after cutoff and mask post-cutoff delisting dates."""
    sm = security_master_df.copy()
    listing_dates = sm["listing_date"].map(_to_date_val)
    delisting_dates = sm["delisting_date"].map(_to_date_val)

    post_listing_mask = listing_dates.map(lambda d: d is not None and d > cutoff)
    post_delisting_mask = delisting_dates.map(lambda d: d is not None and d > cutoff)

    counts = {
        "original_rows": len(sm),
        "excluded_post_cutoff_listing_rows": int(post_listing_mask.sum()),
        "masked_post_cutoff_delisting_rows": int(post_delisting_mask.sum()),
    }

    sm = sm.loc[~post_listing_mask].copy()
    sm.loc[post_delisting_mask.loc[sm.index], "delisting_date"] = None
    counts["retained_rows"] = len(sm)
    return sm, counts


def _normalize_ind_series(series: pd.Series) -> pd.Series:
    return (
        series.fillna("UNKNOWN")
        .astype(str)
        .str.strip()
        .replace({"": "UNKNOWN", "None": "UNKNOWN", "nan": "UNKNOWN", "NaN": "UNKNOWN"})
    )


def _slice_universes(df_base: pd.DataFrame) -> dict[str, pd.DataFrame]:
    """Deterministically slice all 5 universes per month from single-pass Universe B."""
    base = df_base.copy()
    base["symbol"] = base["symbol"].astype(str).str.strip()
    base["industry"] = _normalize_ind_series(base["industry"])
    base["market"] = base["market"].astype(str).str.strip().str.upper()

    u_b = base.sort_values(["month", "symbol"]).reset_index(drop=True)

    c1_mask = (
        (base["latest_raw_close"] >= 10.0)
        & (base["average_turnover_20d"] >= 10_000_000.0)
        & (base["window_traded_sessions"] >= 18)
    )
    u_c1 = base.loc[c1_mask].sort_values(["month", "symbol"]).reset_index(drop=True)

    c2_mask = (
        (base["latest_raw_close"] >= 10.0)
        & (base["average_turnover_20d"] >= 20_000_000.0)
        & (base["window_traded_sessions"] >= 18)
    )
    u_c2 = base.loc[c2_mask].sort_values(["month", "symbol"]).reset_index(drop=True)

    c3_mask = (
        (base["latest_raw_close"] >= 10.0)
        & (base["average_turnover_20d"] >= 50_000_000.0)
        & (base["window_suspended_sessions"] == 0)
    )
    u_c3 = base.loc[c3_mask].sort_values(["month", "symbol"]).reset_index(drop=True)

    u_a = (
        u_c3.sort_values(
            ["month", "average_turnover_20d", "symbol"],
            ascending=[True, False, True],
            kind="mergesort",
        )
        .groupby("month", sort=False)
        .head(200)
        .reset_index(drop=True)
    )

    return {
        "A_TOP200_STRICT": u_a,
        "B_ELIGIBLE_ORDINARY": u_b,
        "C1_BROAD_LIQ_10M": u_c1,
        "C2_BROAD_LIQ_20M": u_c2,
        "C3_BROAD_LIQ_50M_UNCAPPED": u_c3,
    }


def _verify_top200_parity(u_a: pd.DataFrame, strict_ref: pd.DataFrame) -> dict[str, Any]:
    """Verify exact 100% (month, symbol) parity against EXP002A.4 strict Top 200."""
    got_pairs = set(
        zip(u_a["month"].astype(str), u_a["symbol"].astype(str).str.strip(), strict=True)
    )
    ref_pairs = set(
        zip(
            strict_ref["month"].astype(str),
            strict_ref["symbol"].astype(str).str.strip(),
            strict=True,
        )
    )
    only_got = sorted(got_pairs - ref_pairs)
    only_ref = sorted(ref_pairs - got_pairs)

    parity = {
        "got_rows": len(u_a),
        "ref_rows": len(strict_ref),
        "got_unique_pairs": len(got_pairs),
        "ref_unique_pairs": len(ref_pairs),
        "only_in_sliced_count": len(only_got),
        "only_in_ref_count": len(only_ref),
        "only_in_sliced_sample": only_got[:10],
        "only_in_ref_sample": only_ref[:10],
        "exact_match": len(only_got) == 0 and len(only_ref) == 0 and len(u_a) == len(strict_ref),
    }
    if not parity["exact_match"]:
        raise RuntimeError(
            "MANDATORY PARITY FAILURE: A_TOP200_STRICT does not match "
            f"monthly_universe_strict.parquet: only_got={len(only_got)}, only_ref={len(only_ref)}"
        )
    return parity


def _identify_pre2026_delisted_common(
    daily_prices_df: pd.DataFrame,
    masked_sm_df: pd.DataFrame,
    last_cal_date: date,
) -> tuple[set[str], dict[str, Any]]:
    """Identify pre-2026 delisted/terminated common stocks without using 2026 metadata."""
    sm_syms = set(masked_sm_df["symbol"].astype(str).str.strip())
    sm_cs = masked_sm_df[masked_sm_df["security_type"] == "common_stock"].copy()
    sm_cs["symbol"] = sm_cs["symbol"].astype(str).str.strip()
    sm_cs["industry_norm"] = _normalize_ind_series(sm_cs["industry"])
    sm_cs["delist_d"] = sm_cs["delisting_date"].map(_to_date_val)

    twse_delisted_rows = sm_cs[
        (sm_cs["source"] == "twse_suspendListing")
        & sm_cs["delist_d"].map(lambda d: d is not None and d <= MAX_AUTHORIZED_DATE)
    ]
    twse_delisted_syms = set(twse_delisted_rows["symbol"])
    twse_delisted_unknown = int((twse_delisted_rows["industry_norm"] == "UNKNOWN").sum())
    twse_delisted_mapped = int((twse_delisted_rows["industry_norm"] != "UNKNOWN").sum())

    # Active common stocks in daily_prices whose last seen date precedes last 2025 session
    dp_syms = set(daily_prices_df["symbol"].astype(str).str.strip().unique())
    missing_sm_syms = sorted(dp_syms - sm_syms)
    missing_sm_common = {s for s in missing_sm_syms if s not in KNOWN_NON_COMMON_MISSING_SM}

    # TPEx common stocks in security_master that ceased trading well before 2025-12-31
    # (no official TPEx bulk delisting table available locally).
    tpex_cs_syms = set(sm_cs[sm_cs["market"] == "TPEX"]["symbol"])
    dp_last = daily_prices_df.groupby("symbol", sort=False)["date"].max().map(_to_date_val)
    tpex_terminated_in_sm = {
        str(s).strip()
        for s, d in dp_last.items()
        if str(s).strip() in tpex_cs_syms and d is not None and d < date(2025, 11, 1)
    }

    # Also include TWSE common stocks listed in sm with delisting_date <= 2025-12-31
    sm_delisted_any = set(
        sm_cs[sm_cs["delist_d"].map(lambda d: d is not None and d <= MAX_AUTHORIZED_DATE)]["symbol"]
    )

    all_pre2026_delisted = (
        twse_delisted_syms | missing_sm_common | tpex_terminated_in_sm | sm_delisted_any
    )

    # Build authoritative Stage A common-stock -> industry map (masked as of 2025-12-31)
    # Prefer official active master records over suspendListing when industry is mapped.
    meta = {
        "twse_suspend_listing_pre2026_rows": len(twse_delisted_rows),
        "twse_suspend_listing_pre2026_unique_symbols": len(twse_delisted_syms),
        "twse_suspend_listing_unknown_industry_rows": twse_delisted_unknown,
        "twse_suspend_listing_mapped_industry_rows": twse_delisted_mapped,
        "missing_sm_total_symbols": len(missing_sm_syms),
        "missing_sm_non_common_excluded": sorted(
            KNOWN_NON_COMMON_MISSING_SM & set(missing_sm_syms)
        ),
        "missing_sm_tpex_common_symbols": len(missing_sm_common),
        "tpex_sm_terminated_before_2025_11_symbols": len(tpex_terminated_in_sm),
        "all_pre2026_delisted_common_symbols": len(all_pre2026_delisted),
        "last_calendar_date": last_cal_date.isoformat(),
    }
    return all_pre2026_delisted, meta


def _compute_early_capture_rates(
    universes: dict[str, pd.DataFrame],
    ordered_months: list[str],
) -> dict[str, dict[str, float]]:
    """Measure % of new Top-200 entrants already present in universe U at t-1, t-3, t-6."""
    month_sets: dict[str, list[set[str]]] = {}
    for uid, df in universes.items():
        by_m = df.groupby("month")["symbol"].apply(lambda s: set(s.astype(str).str.strip()))
        month_sets[uid] = [by_m.get(m, set()) for m in ordered_months]

    u_a_sets = month_sets["A_TOP200_STRICT"]
    entrants: list[tuple[int, str]] = []
    for idx in range(1, len(ordered_months)):
        new_in_top200 = u_a_sets[idx] - u_a_sets[idx - 1]
        for sym in new_in_top200:
            entrants.append((idx, sym))

    results: dict[str, dict[str, float]] = {}
    for uid, _ in UNIVERSE_ORDER:
        u_sets = month_sets[uid]
        row: dict[str, float] = {"total_new_entrants": float(len(entrants))}
        for lag in (1, 3, 6):
            eligible = [(i, s) for i, s in entrants if i - lag >= 0]
            captured = sum(1 for i, s in eligible if s in u_sets[i - lag])
            row[f"lag_{lag}m_eligible"] = float(len(eligible))
            row[f"lag_{lag}m_captured"] = float(captured)
            row[f"lag_{lag}m_pct"] = round(100.0 * captured / len(eligible), 2) if eligible else 0.0
        results[uid] = row
    return results


def _compute_universe_comparison(
    universes: dict[str, pd.DataFrame],
    ordered_months: list[str],
    delisted_pre2026: set[str],
    early_capture: dict[str, dict[str, float]],
) -> pd.DataFrame:
    """Build 15-row group_universe_comparison.csv (5 universes x 3 min_group_size)."""
    u_b = universes["B_ELIGIBLE_ORDINARY"]
    b_turnover_by_month = u_b.groupby("month")["average_turnover_20d"].sum().to_dict()

    rows: list[dict[str, Any]] = []
    for uid, ulabel in UNIVERSE_ORDER:
        df = universes[uid]
        by_m_syms = df.groupby("month")["symbol"].apply(lambda s: set(s.astype(str).str.strip()))

        monthly_counts = [len(by_m_syms.get(m, set())) for m in ordered_months]
        union_syms = set(df["symbol"].astype(str).str.strip().unique())
        union_size = len(union_syms)
        delisted_retained = len(union_syms & delisted_pre2026)
        unknown_ind_stock_months = int((df["industry"] == "UNKNOWN").sum())

        # TPEx share & turnover coverage of eligible Universe B
        tpex_shares: list[float] = []
        to_cov_pcts: list[float] = []
        for m in ordered_months:
            sub = df[df["month"] == m]
            if not sub.empty:
                tpex_shares.append(100.0 * float((sub["market"] == "TPEX").mean()))
            b_to = float(b_turnover_by_month.get(m, 0.0))
            if b_to > 0.0:
                to_cov_pcts.append(100.0 * float(sub["average_turnover_20d"].sum()) / b_to)

        # Monthly single-side churn: |S_t \ S_{t-1}| / max(1, |S_t|)
        churns: list[float] = []
        for i in range(1, len(ordered_months)):
            s_prev = by_m_syms.get(ordered_months[i - 1], set())
            s_curr = by_m_syms.get(ordered_months[i], set())
            if s_curr:
                added = len(s_curr - s_prev)
                removed = len(s_prev - s_curr)
                avg_n = 0.5 * (len(s_prev) + len(s_curr))
                if avg_n > 0:
                    churns.append(100.0 * 0.5 * (added + removed) / avg_n)

        # Pre-compute monthly (group -> constituent turnovers) excluding UNKNOWN
        known_df = df[df["industry"] != "UNKNOWN"]
        grp_stats_by_month: dict[str, list[tuple[int, float, float]]] = {}
        for (m, _ind), g in known_df.groupby(["month", "industry"], sort=False):
            n = len(g)
            to_vals = g["average_turnover_20d"].to_numpy(dtype=float)
            to_sum = float(np.sum(to_vals))
            if to_sum > 0.0:
                w = to_vals / to_sum
                hhi = float(np.sum(w * w))
                top1 = float(np.max(w))
            else:
                hhi = 1.0 / max(1, n)
                top1 = 1.0 / max(1, n)
            grp_stats_by_month.setdefault(str(m), []).append((n, hhi, top1))

        for min_sz in MIN_GROUP_SIZES:
            q_counts: list[int] = []
            stock_cov_pcts: list[float] = []
            all_q_sizes: list[int] = []
            small_le5_pcts: list[float] = []
            all_hhis: list[float] = []
            all_top1s: list[float] = []
            gt50_counts: list[int] = []

            for i, m in enumerate(ordered_months):
                total_n = monthly_counts[i]
                q_grps = [t for t in grp_stats_by_month.get(m, []) if t[0] >= min_sz]
                q_counts.append(len(q_grps))
                covered_stocks = sum(t[0] for t in q_grps)
                if total_n > 0:
                    stock_cov_pcts.append(100.0 * covered_stocks / total_n)
                if q_grps:
                    small_le5 = sum(1 for t in q_grps if t[0] <= 5)
                    small_le5_pcts.append(100.0 * small_le5 / len(q_grps))
                    gt50_counts.append(sum(1 for t in q_grps if t[2] > 0.50))
                    for n, hhi, top1 in q_grps:
                        all_q_sizes.append(n)
                        all_hhis.append(hhi)
                        all_top1s.append(top1)
                else:
                    gt50_counts.append(0)

            ec = early_capture[uid]
            rows.append(
                {
                    "universe_id": uid,
                    "universe_label": ulabel,
                    "min_group_size": min_sz,
                    "classification_pit_status": NON_PIT_STATUS,
                    "months_evaluated": len(ordered_months),
                    "monthly_stocks_min": int(min(monthly_counts)),
                    "monthly_stocks_median": round(float(np.median(monthly_counts)), 1),
                    "monthly_stocks_max": int(max(monthly_counts)),
                    "unique_symbols_84m_union": int(union_size),
                    "stage_b_additional_symbols_vs_top200": int(union_size - 961),
                    "tpex_share_pct_median": round(float(np.median(tpex_shares)), 2),
                    "monthly_turnover_coverage_of_eligible_pct": round(
                        float(np.median(to_cov_pcts)), 2
                    ),
                    "monthly_single_side_churn_pct_median": round(float(np.median(churns)), 2),
                    "qualifying_l1_groups_min": int(min(q_counts)),
                    "qualifying_l1_groups_median": round(float(np.median(q_counts)), 1),
                    "qualifying_l1_groups_max": int(max(q_counts)),
                    "stocks_in_qualifying_groups_pct_median": round(
                        float(np.median(stock_cov_pcts)), 2
                    ),
                    "median_group_size": round(float(np.median(all_q_sizes)), 1)
                    if all_q_sizes
                    else 0.0,
                    "small_groups_le5_share_pct": round(float(np.median(small_le5_pcts)), 2)
                    if small_le5_pcts
                    else 0.0,
                    "single_stock_dominance_hhi_median": round(float(np.median(all_hhis)), 4)
                    if all_hhis
                    else 0.0,
                    "max_single_stock_turnover_share_median": round(float(np.median(all_top1s)), 4)
                    if all_top1s
                    else 0.0,
                    "groups_with_top1_turnover_gt_50pct_median": round(
                        float(np.median(gt50_counts)), 1
                    ),
                    "unknown_industry_stock_months": unknown_ind_stock_months,
                    "delisted_symbols_retained_pre2026": int(delisted_retained),
                    "top200_new_entrants_captured_1m_prior_pct": ec["lag_1m_pct"],
                    "top200_new_entrants_captured_3m_prior_pct": ec["lag_3m_pct"],
                    "top200_new_entrants_captured_6m_prior_pct": ec["lag_6m_pct"],
                }
            )

    return pd.DataFrame(rows)


def _compute_classification_coverage(
    universes: dict[str, pd.DataFrame],
    ordered_months: list[str],
    masked_sm_df: pd.DataFrame,
    delisted_pre2026: set[str],
    board_transfer_syms: set[str],
    missing_sm_common_syms: set[str],
) -> tuple[pd.DataFrame, list[dict[str, Any]]]:
    """Build industry_classification_coverage.csv (3 layer summaries + all L1 industries)."""
    u_a = universes["A_TOP200_STRICT"]
    u_c1 = universes["C1_BROAD_LIQ_10M"]
    u_b = universes["B_ELIGIBLE_ORDINARY"]

    # Map each Stage A common stock to a single snapshot L1 label (preferring non-UNKNOWN)
    sm_cs = masked_sm_df[masked_sm_df["security_type"] == "common_stock"].copy()
    sm_cs["symbol"] = sm_cs["symbol"].astype(str).str.strip()
    sm_cs["industry_norm"] = _normalize_ind_series(sm_cs["industry"])
    sm_cs["_ind_known"] = sm_cs["industry_norm"] != "UNKNOWN"
    sm_cs["_src_rank"] = (
        sm_cs["source"]
        .map(
            {
                "twse_t187ap03_L": 0,
                "tpex_mopsfin_t187ap03_O": 0,
                "twse_suspendListing": 1,
                "twse_suspendListing_historical_predecessor": 2,
                "finmind_info_enrichment": 3,
            }
        )
        .fillna(9)
    )
    sm_cs_dedup = sm_cs.sort_values(
        ["symbol", "_ind_known", "_src_rank"],
        ascending=[True, False, True],
        kind="mergesort",
    ).drop_duplicates(subset=["symbol"], keep="first")
    stage_a_ind_map: dict[str, str] = dict(
        zip(sm_cs_dedup["symbol"], sm_cs_dedup["industry_norm"], strict=True)
    )
    for s in missing_sm_common_syms:
        stage_a_ind_map.setdefault(s, "UNKNOWN")

    all_inds = sorted(
        set(stage_a_ind_map.values())
        | set(u_b["industry"].unique())
        | set(u_c1["industry"].unique())
        | set(u_a["industry"].unique())
    )

    def _monthly_size_stats(df: pd.DataFrame, ind: str) -> tuple[int, float, int]:
        counts_by_m = df[df["industry"] == ind].groupby("month")["symbol"].nunique().to_dict()
        vals = [int(counts_by_m.get(m, 0)) for m in ordered_months]
        return int(min(vals)), round(float(np.median(vals)), 1), int(max(vals))

    def _top1_stats_c1(ind: str) -> tuple[float, str]:
        sub = u_c1[u_c1["industry"] == ind]
        if sub.empty:
            return 0.0, ""
        shares: list[float] = []
        top_syms: Counter[str] = Counter()
        for _m, g in sub.groupby("month", sort=False):
            to_sum = float(g["average_turnover_20d"].sum())
            if to_sum <= 0.0:
                continue
            idx_max = g["average_turnover_20d"].idxmax()
            top_row = g.loc[idx_max]
            shares.append(float(top_row["average_turnover_20d"]) / to_sum)
            top_syms[str(top_row["symbol"])] += 1
        med_share = round(float(np.median(shares)), 4) if shares else 0.0
        mode_sym = top_syms.most_common(1)[0][0] if top_syms else ""
        return med_share, mode_sym

    # L1 detail rows
    detail_rows: list[dict[str, Any]] = []
    bt_unk_b_total = int(
        ((u_b["industry"] == "UNKNOWN") & u_b["symbol"].isin(board_transfer_syms)).sum()
    )
    bt_unk_a_total = int(
        ((u_a["industry"] == "UNKNOWN") & u_a["symbol"].isin(board_transfer_syms)).sum()
    )
    pre2023_b_total = 0
    pre2023_a_total = 0

    for ind in all_inds:
        is_post_2023 = ind in POST_2023_07_03_CATEGORIES
        sa_syms = {s for s, v in stage_a_ind_map.items() if v == ind}
        b_syms = set(u_b[u_b["industry"] == ind]["symbol"].unique())
        c1_syms = set(u_c1[u_c1["industry"] == ind]["symbol"].unique())
        a_syms = set(u_a[u_a["industry"] == ind]["symbol"].unique())

        delisted_in_ind = len(sa_syms & delisted_pre2026)
        pre_b = (
            int(((u_b["industry"] == ind) & (u_b["selection_date"] < POST_2023_CUTOFF_STR)).sum())
            if is_post_2023
            else 0
        )
        pre_a = (
            int(((u_a["industry"] == ind) & (u_a["selection_date"] < POST_2023_CUTOFF_STR)).sum())
            if is_post_2023
            else 0
        )
        pre2023_b_total += pre_b
        pre2023_a_total += pre_a

        bt_b = bt_unk_b_total if ind == "UNKNOWN" else 0
        bt_a = bt_unk_a_total if ind == "UNKNOWN" else 0

        a_min, a_med, a_max = _monthly_size_stats(u_a, ind)
        c1_min, c1_med, c1_max = _monthly_size_stats(u_c1, ind)
        b_min, b_med, b_max = _monthly_size_stats(u_b, ind)
        top1_med, top1_sym = _top1_stats_c1(ind)

        notes_parts: list[str] = []
        if is_post_2023:
            notes_parts.append("Post-2023-07-03 TWSE/TPEx category backfilled into pre-2023 rows")
        if ind == "UNKNOWN":
            notes_parts.append(
                f"Includes board transfers ({bt_a} stock-mo in Top200, {bt_b} in U_B) and "
                "unmapped delisted TWSE/TPEx stocks"
            )
        if ind == "電子工業":
            notes_parts.append("Legacy pre-2007/finmind_info_enrichment label; audit mapping")
        if ind == "化學生技醫療":
            notes_parts.append("Legacy pre-2007 label; 1 delisted/enrichment record")
        if top1_med >= 0.50 and c1_med >= 3.0:
            notes_parts.append(f"High single-stock turnover concentration (mode={top1_sym})")

        detail_rows.append(
            {
                "classification_layer": "L1_OFFICIAL_INDUSTRY",
                "group_name": ind,
                "pit_verification_status": (
                    "MISSING_OR_BOARD_TRANSFER_UNMAPPED"
                    if ind == "UNKNOWN"
                    else NON_PIT_L1_LAYER_STATUS
                ),
                "is_post_2023_07_03_category": bool(is_post_2023),
                "stage_a_common_symbols": len(sa_syms),
                "active_symbols_u_b": len(b_syms),
                "active_symbols_u_c1_10m": len(c1_syms),
                "active_symbols_u_a_top200": len(a_syms),
                "pre_2023_07_03_backfill_stock_months_u_b": pre_b,
                "pre_2023_07_03_backfill_stock_months_u_a": pre_a,
                "delisted_symbols_stage_a_pre2026": int(delisted_in_ind),
                "board_transfer_unknown_stock_months_u_b": bt_b,
                "board_transfer_unknown_stock_months_u_a": bt_a,
                "monthly_min_size_u_a": a_min,
                "monthly_median_size_u_a": a_med,
                "monthly_max_size_u_a": a_max,
                "monthly_min_size_u_c1": c1_min,
                "monthly_median_size_u_c1": c1_med,
                "monthly_max_size_u_c1": c1_max,
                "monthly_min_size_u_b": b_min,
                "monthly_median_size_u_b": b_med,
                "monthly_max_size_u_b": b_max,
                "top1_turnover_share_median_u_c1": top1_med,
                "top1_symbol_mode_u_c1": top1_sym,
                "notes": "; ".join(notes_parts),
            }
        )

    detail_rows.sort(key=lambda r: (-r["active_symbols_u_b"], r["group_name"]))

    summary_rows: list[dict[str, Any]] = [
        {
            "classification_layer": "L1_OFFICIAL_INDUSTRY",
            "group_name": "ALL_L1_SUMMARY",
            "pit_verification_status": NON_PIT_L1_LAYER_STATUS,
            "is_post_2023_07_03_category": False,
            "stage_a_common_symbols": len(stage_a_ind_map),
            "active_symbols_u_b": int(u_b["symbol"].nunique()),
            "active_symbols_u_c1_10m": int(u_c1["symbol"].nunique()),
            "active_symbols_u_a_top200": int(u_a["symbol"].nunique()),
            "pre_2023_07_03_backfill_stock_months_u_b": int(pre2023_b_total),
            "pre_2023_07_03_backfill_stock_months_u_a": int(pre2023_a_total),
            "delisted_symbols_stage_a_pre2026": len(set(stage_a_ind_map) & delisted_pre2026),
            "board_transfer_unknown_stock_months_u_b": bt_unk_b_total,
            "board_transfer_unknown_stock_months_u_a": bt_unk_a_total,
            "monthly_min_size_u_a": int(u_a.groupby("month")["symbol"].nunique().min()),
            "monthly_median_size_u_a": round(
                float(u_a.groupby("month")["symbol"].nunique().median()), 1
            ),
            "monthly_max_size_u_a": int(u_a.groupby("month")["symbol"].nunique().max()),
            "monthly_min_size_u_c1": int(u_c1.groupby("month")["symbol"].nunique().min()),
            "monthly_median_size_u_c1": round(
                float(u_c1.groupby("month")["symbol"].nunique().median()), 1
            ),
            "monthly_max_size_u_c1": int(u_c1.groupby("month")["symbol"].nunique().max()),
            "monthly_min_size_u_b": int(u_b.groupby("month")["symbol"].nunique().min()),
            "monthly_median_size_u_b": round(
                float(u_b.groupby("month")["symbol"].nunique().median()), 1
            ),
            "monthly_max_size_u_b": int(u_b.groupby("month")["symbol"].nunique().max()),
            "top1_turnover_share_median_u_c1": 0.0,
            "top1_symbol_mode_u_c1": "",
            "notes": (
                f"{len(all_inds)} distinct L1 labels incl. UNKNOWN; non-PIT snapshot ONLY. "
                "Requires MOPS t21sc03 / TWSE & TPEx reclassification audit before EXP003B."
            ),
        },
        {
            "classification_layer": "L2_SUB_INDUSTRY",
            "group_name": "ALL_L2_SUMMARY",
            "pit_verification_status": "UNAVAILABLE_LOCALLY",
            "is_post_2023_07_03_category": False,
            "stage_a_common_symbols": 0,
            "active_symbols_u_b": 0,
            "active_symbols_u_c1_10m": 0,
            "active_symbols_u_a_top200": 0,
            "pre_2023_07_03_backfill_stock_months_u_b": 0,
            "pre_2023_07_03_backfill_stock_months_u_a": 0,
            "delisted_symbols_stage_a_pre2026": 0,
            "board_transfer_unknown_stock_months_u_b": 0,
            "board_transfer_unknown_stock_months_u_a": 0,
            "monthly_min_size_u_a": 0,
            "monthly_median_size_u_a": 0.0,
            "monthly_max_size_u_a": 0,
            "monthly_min_size_u_c1": 0,
            "monthly_median_size_u_c1": 0.0,
            "monthly_max_size_u_c1": 0,
            "monthly_min_size_u_b": 0,
            "monthly_median_size_u_b": 0.0,
            "monthly_max_size_u_b": 0,
            "top1_turnover_share_median_u_c1": 0.0,
            "top1_symbol_mode_u_c1": "",
            "notes": (
                "No local PIT sub-industry data. ic.tpex.org.tw is current snapshot only "
                "(no historical revision log, survivorship bias); TEJ requires paid license."
            ),
        },
        {
            "classification_layer": "L3_MARKET_THEME",
            "group_name": "ALL_L3_SUMMARY",
            "pit_verification_status": "UNAVAILABLE_LOCALLY",
            "is_post_2023_07_03_category": False,
            "stage_a_common_symbols": 0,
            "active_symbols_u_b": 0,
            "active_symbols_u_c1_10m": 0,
            "active_symbols_u_a_top200": 0,
            "pre_2023_07_03_backfill_stock_months_u_b": 0,
            "pre_2023_07_03_backfill_stock_months_u_a": 0,
            "delisted_symbols_stage_a_pre2026": 0,
            "board_transfer_unknown_stock_months_u_b": 0,
            "board_transfer_unknown_stock_months_u_a": 0,
            "monthly_min_size_u_a": 0,
            "monthly_median_size_u_a": 0.0,
            "monthly_max_size_u_a": 0,
            "monthly_min_size_u_c1": 0,
            "monthly_median_size_u_c1": 0.0,
            "monthly_max_size_u_c1": 0,
            "monthly_min_size_u_b": 0,
            "monthly_median_size_u_b": 0.0,
            "monthly_max_size_u_b": 0,
            "top1_turnover_share_median_u_c1": 0.0,
            "top1_symbol_mode_u_c1": "",
            "notes": (
                "No local PIT market theme data. Retail concept lists have severe hindsight "
                "and survivorship bias; 2026 theme backfilling strictly prohibited."
            ),
        },
    ]

    mega_cap_dominated = [
        {
            "group_name": r["group_name"],
            "top1_turnover_share_median_u_c1": r["top1_turnover_share_median_u_c1"],
            "top1_symbol_mode_u_c1": r["top1_symbol_mode_u_c1"],
            "monthly_median_size_u_c1": r["monthly_median_size_u_c1"],
            "monthly_median_size_u_a": r["monthly_median_size_u_a"],
        }
        for r in detail_rows
        if r["group_name"] != "UNKNOWN"
        and r["monthly_median_size_u_c1"] >= 3.0
        and r["top1_turnover_share_median_u_c1"] >= 0.35
    ]
    mega_cap_dominated.sort(key=lambda x: -x["top1_turnover_share_median_u_c1"])

    return pd.DataFrame(summary_rows + detail_rows), mega_cap_dominated


def run_preparation_analysis(output_dir: Path = EXP_DIR) -> dict[str, Any]:
    """Execute full offline EXP003A preparation diagnostics and write CSV/JSON outputs."""
    output_dir.mkdir(parents=True, exist_ok=True)

    daily_prices = pd.read_parquet(DAILY_PRICES_PATH)
    security_master = pd.read_parquet(SECURITY_MASTER_PATH)
    trading_calendar = pd.read_parquet(TRADING_CALENDAR_PATH)
    strict_top200_ref = pd.read_parquet(STRICT_TOP200_PATH)

    # 1. Hard zero-2026 holdout guard
    enforce_no_2026_holdout(daily_prices, trading_calendar, strict_top200_ref)

    # 2. Mask security_master strictly at 2025-12-31 for all static inventory stats
    masked_sm, sm_mask_counts = mask_security_master_at_cutoff(
        security_master, cutoff=MAX_AUTHORIZED_DATE
    )

    calendar_dates = sorted(
        d
        for d in trading_calendar.loc[trading_calendar["is_trading_day"], "date"]
        .map(_to_date_val)
        .tolist()
        if d is not None
    )
    last_cal_date = calendar_dates[-1]

    # 3. Single-pass base eligible ordinary stock universe (EXP002A engine reuse)
    base_cfg = HistoricalUniverseConfig(
        markets=["TWSE", "TPEX"],
        security_types=["common_stock"],
        universe_size=5000,
        minimum_listing_sessions=252,
        minimum_raw_close=0.0,
        minimum_average_turnover=0.0,
        turnover_lookback_sessions=20,
        exclude_suspended_on_selection_date=True,
        exclude_suspended_in_window=False,
        min_traded_sessions=None,
        policy_name="exp003a_base_eligible_ordinary",
    )
    base_result = build_historical_universe(
        daily_prices_df=daily_prices,
        calendar_dates=calendar_dates,
        security_master_df=security_master,
        config=base_cfg,
        target_months=SELECTION_MONTHS,
    )
    df_base = base_result.membership_df
    if df_base.empty:
        raise RuntimeError("Base eligible ordinary universe is unexpectedly empty.")

    # Verify selection dates never enter 2026
    max_sel_date = str(df_base["selection_date"].max())
    if max_sel_date >= "2026-01-01":
        raise ValueError(f"Selection date leaked into 2026: {max_sel_date}")

    # 4. Deterministic slicing & mandatory golden parity check
    universes = _slice_universes(df_base)
    parity = _verify_top200_parity(universes["A_TOP200_STRICT"], strict_top200_ref)

    # 5. Stage A structural diagnostics (renames, board transfers, delisted stocks)
    dp_syms_all = set(daily_prices["symbol"].astype(str).str.strip().unique())
    sm_syms_masked = set(masked_sm["symbol"].astype(str).str.strip().unique())
    missing_sm_common = {
        s for s in (dp_syms_all - sm_syms_masked) if s not in KNOWN_NON_COMMON_MISSING_SM
    }
    # Use raw security_master ONLY to exclude non-common ETFs/ETNs/warrants from rename check
    non_common_syms = (
        set(
            masked_sm.loc[masked_sm["security_type"] != "common_stock", "symbol"]
            .astype(str)
            .str.strip()
            .unique()
        )
        | KNOWN_NON_COMMON_MISSING_SM
    )
    dp_cs = daily_prices[~daily_prices["symbol"].astype(str).str.strip().isin(non_common_syms)]
    # Exclude symbols that only appeared in post-2025 listing rows (already absent from dp)
    dp_cs_names = (
        dp_cs[dp_cs["name"].notna() & (dp_cs["name"].astype(str).str.strip() != "")]
        .groupby("symbol")["name"]
        .nunique()
    )
    renamed_cs_syms = sorted(dp_cs_names[dp_cs_names > 1].index.astype(str).tolist())
    rename_examples: list[dict[str, Any]] = []
    for sym in renamed_cs_syms[:12]:
        sub = dp_cs[dp_cs["symbol"].astype(str).str.strip() == sym].sort_values("date")
        dedup = sub.drop_duplicates("name", keep="first")[["date", "name"]]
        rename_examples.append(
            {
                "symbol": sym,
                "changes": [
                    {"first_seen": str(_to_date_val(r.date)), "name": str(r.name)}
                    for r in dedup.itertuples(index=False)
                ],
            }
        )

    mkt_counts = daily_prices.groupby("symbol")["market"].nunique()
    board_transfer_syms = sorted(mkt_counts[mkt_counts > 1].index.astype(str).tolist())
    board_transfer_set = set(board_transfer_syms)

    delisted_pre2026, delisted_meta = _identify_pre2026_delisted_common(
        daily_prices, masked_sm, last_cal_date
    )

    # 6. Early-capture diagnostic for Top-200 new entrants
    early_capture = _compute_early_capture_rates(universes, SELECTION_MONTHS)

    # 7. Check exact subset counts between C3 and C2 (documenting NO_TRADE difference)
    c3_df = universes["C3_BROAD_LIQ_50M_UNCAPPED"]
    c2_df = universes["C2_BROAD_LIQ_20M"]
    c3_minus_c2_stock_months = 0
    for m in SELECTION_MONTHS:
        s_c3 = set(c3_df.loc[c3_df["month"] == m, "symbol"])
        s_c2 = set(c2_df.loc[c2_df["month"] == m, "symbol"])
        c3_minus_c2_stock_months += len(s_c3 - s_c2)

    # 8. Build CSV deliverables
    universe_comp_df = _compute_universe_comparison(
        universes, SELECTION_MONTHS, delisted_pre2026, early_capture
    )
    classification_cov_df, mega_cap_dominated = _compute_classification_coverage(
        universes,
        SELECTION_MONTHS,
        masked_sm,
        delisted_pre2026,
        board_transfer_set,
        missing_sm_common,
    )

    # 9. Non-PIT backfill breakdown across universes
    backfill_by_cat: dict[str, dict[str, int]] = {}
    for cat in sorted(POST_2023_07_03_CATEGORIES):
        backfill_by_cat[cat] = {
            uid: int(
                ((df["industry"] == cat) & (df["selection_date"] < POST_2023_CUTOFF_STR)).sum()
            )
            for uid, df in universes.items()
        }

    # Monthly count correlation / summary for base universe
    u_a = universes["A_TOP200_STRICT"]
    u_b = universes["B_ELIGIBLE_ORDINARY"]
    u_c1 = universes["C1_BROAD_LIQ_10M"]

    diagnostics: dict[str, Any] = {
        "experiment": "EXP003A",
        "classification_pit_status": NON_PIT_STATUS,
        "date_bounds": {
            "daily_prices_min": str(_to_date_val(daily_prices["date"].min())),
            "daily_prices_max": str(_to_date_val(daily_prices["date"].max())),
            "trading_calendar_sessions": len(calendar_dates),
            "selection_months_count": len(SELECTION_MONTHS),
            "selection_month_min": SELECTION_MONTHS[0],
            "selection_month_max": SELECTION_MONTHS[-1],
            "max_selection_date": max_sel_date,
            "zero_2026_holdout_verified": True,
        },
        "security_master_masking": sm_mask_counts,
        "top200_parity_check": parity,
        "base_universe_validation": {
            "selection_dates": int(base_result.validation_summary.get("selection_dates", 0)),
            "provisional_months": int(base_result.validation_summary.get("provisional_months", 0)),
        },
        "board_transfers": {
            "symbols_in_both_twse_and_tpex_2017_2025": len(board_transfer_syms),
            "symbols": board_transfer_syms,
            "unknown_industry_stock_months_u_a": int(
                ((u_a["industry"] == "UNKNOWN") & u_a["symbol"].isin(board_transfer_set)).sum()
            ),
            "unknown_industry_symbols_u_a": int(
                u_a.loc[
                    (u_a["industry"] == "UNKNOWN") & u_a["symbol"].isin(board_transfer_set),
                    "symbol",
                ].nunique()
            ),
            "unknown_industry_stock_months_u_c1": int(
                ((u_c1["industry"] == "UNKNOWN") & u_c1["symbol"].isin(board_transfer_set)).sum()
            ),
            "unknown_industry_stock_months_u_b": int(
                ((u_b["industry"] == "UNKNOWN") & u_b["symbol"].isin(board_transfer_set)).sum()
            ),
            "unknown_industry_symbols_u_b": int(
                u_b.loc[
                    (u_b["industry"] == "UNKNOWN") & u_b["symbol"].isin(board_transfer_set),
                    "symbol",
                ].nunique()
            ),
        },
        "common_stock_renames_2017_2025": {
            "count": len(renamed_cs_syms),
            "examples": rename_examples,
        },
        "delisted_pre2026_diagnostics": delisted_meta,
        "non_pit_2023_07_03_backfill_stock_months": backfill_by_cat,
        "early_capture_top200_new_entrants": early_capture,
        "c3_minus_c2_stock_months_due_to_no_trade_filter": int(c3_minus_c2_stock_months),
        "mega_cap_dominated_industries_u_c1": mega_cap_dominated,
        "outputs": {
            "industry_classification_coverage_csv": str(
                output_dir / "industry_classification_coverage.csv"
            ),
            "group_universe_comparison_csv": str(output_dir / "group_universe_comparison.csv"),
            "preparation_diagnostics_json": str(output_dir / "preparation_diagnostics.json"),
        },
    }

    cov_path = output_dir / "industry_classification_coverage.csv"
    comp_path = output_dir / "group_universe_comparison.csv"
    diag_path = output_dir / "preparation_diagnostics.json"

    classification_cov_df.to_csv(cov_path, index=False, encoding="utf-8")
    universe_comp_df.to_csv(comp_path, index=False, encoding="utf-8")
    diag_path.write_text(json.dumps(diagnostics, ensure_ascii=False, indent=2), encoding="utf-8")

    return diagnostics


def main() -> None:
    diag = run_preparation_analysis()
    print(
        json.dumps(
            {
                "zero_2026_holdout_verified": diag["date_bounds"]["zero_2026_holdout_verified"],
                "top200_parity_exact_match": diag["top200_parity_check"]["exact_match"],
                "top200_rows": diag["top200_parity_check"]["got_rows"],
                "board_transfer_symbols": diag["board_transfers"][
                    "symbols_in_both_twse_and_tpex_2017_2025"
                ],
                "renamed_common_stocks": diag["common_stock_renames_2017_2025"]["count"],
                "c3_minus_c2_stock_months": diag["c3_minus_c2_stock_months_due_to_no_trade_filter"],
                "outputs": diag["outputs"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
