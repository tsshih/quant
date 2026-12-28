"""Dual Universe & C1 incremental Stage B acquisition planner (EXP003B.1).

100% offline, read-only against Stage A/B assets, zero FinMind API usage.
Does NOT hardcode 824 — dynamically computes the exact set difference between:
- Detection Universe ``C1_BROAD_LIQ_10M`` historical 84-month union
- Existing Stage B manifest ``963`` symbols (``stage_b_request_manifest.json``)

Outputs (all strictly under ``experiments/exp003b_classification_pilot/``):
- ``c1_historical_union.csv``
- ``c1_incremental_stage_b_symbols.csv``
- ``c1_acquisition_estimate.json``
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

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
STAGE_B_MANIFEST_PATH = REPO_ROOT / "data/exp002a_stage_b/manifest/stage_b_request_manifest.json"
STAGE_B_COV_CSV_PATH = REPO_ROOT / "outputs/exp002a_6_stage_b/stage_b_coverage_summary.csv"

MAX_AUTHORIZED_DATE = date(2025, 12, 31)
KNOWN_NON_COMMON_MISSING_SM = frozenset({"00769B", "00797B"})

SELECTION_MONTHS: list[str] = [
    f"{y:04d}-{m:02d}"
    for y in range(2018, 2026)
    for m in range(1, 13)
    if (y, m) >= (2018, 12) and (y, m) <= (2025, 11)
]


def _to_date_val(val: Any) -> date | None:
    if val is None or pd.isna(val):
        return None
    if isinstance(val, pd.Timestamp):
        return val.date()
    if isinstance(val, date):
        return val
    s = str(val).strip()
    if not s or s.lower() in {"nat", "none", "nan"}:
        return None
    return date.fromisoformat(s[:10])


def _size_breakdown(n_bytes: float) -> dict[str, Any]:
    b = round(n_bytes)
    return {
        "bytes": b,
        "mb_decimal": round(b / 1_000_000.0, 2),
        "mib_binary": round(b / 1_048_576.0, 2),
        "gb_decimal": round(b / 1_000_000_000.0, 4),
        "gib_binary": round(b / 1_073_741_824.0, 4),
    }


def run_c1_stage_b_plan(output_dir: Path = EXP_DIR) -> dict[str, Any]:
    """Compute exact C1 historical union, Stage B 963 manifest diff, and cost estimates."""
    output_dir.mkdir(parents=True, exist_ok=True)

    daily_prices = pd.read_parquet(DAILY_PRICES_PATH)
    security_master = pd.read_parquet(SECURITY_MASTER_PATH)
    trading_calendar = pd.read_parquet(TRADING_CALENDAR_PATH)
    strict_top200_ref = pd.read_parquet(STRICT_TOP200_PATH)
    sb_manifest = json.loads(STAGE_B_MANIFEST_PATH.read_text(encoding="utf-8"))
    sb_cov = pd.read_csv(STAGE_B_COV_CSV_PATH, dtype={"symbol": str})

    # Hard zero-2026 guard
    max_dp = max(_to_date_val(v) for v in daily_prices["date"].drop_duplicates() if v is not None)
    max_cal = max(
        _to_date_val(v) for v in trading_calendar["date"].drop_duplicates() if v is not None
    )
    max_hm = str(strict_top200_ref["holding_month"].max())
    if max_dp > MAX_AUTHORIZED_DATE or max_cal > MAX_AUTHORIZED_DATE or max_hm > "2025-12":
        raise ValueError(
            f"2026 holdout guard violated: dp={max_dp}, cal={max_cal}, strict_hm={max_hm}"
        )

    calendar_dates = sorted(
        d
        for d in trading_calendar.loc[trading_calendar["is_trading_day"], "date"]
        .map(_to_date_val)
        .tolist()
        if d is not None
    )

    # Single-pass eligible base universe (same EXP002A engine)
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
        policy_name="exp003b1_dual_universe_base",
    )
    base_res = build_historical_universe(
        daily_prices_df=daily_prices,
        calendar_dates=calendar_dates,
        security_master_df=security_master,
        config=base_cfg,
        target_months=SELECTION_MONTHS,
    )
    df_base = base_res.membership_df.copy()
    df_base["symbol"] = df_base["symbol"].astype(str).str.strip()
    df_base["market"] = df_base["market"].astype(str).str.strip().str.upper()

    # Slice Detection Universe (C1) and Trading Universe (A_TOP200_STRICT)
    c1_mask = (
        (df_base["latest_raw_close"] >= 10.0)
        & (df_base["average_turnover_20d"] >= 10_000_000.0)
        & (df_base["window_traded_sessions"] >= 18)
    )
    u_c1 = df_base.loc[c1_mask].copy()

    c3_mask = (
        (df_base["latest_raw_close"] >= 10.0)
        & (df_base["average_turnover_20d"] >= 50_000_000.0)
        & (df_base["window_suspended_sessions"] == 0)
    )
    u_a = (
        df_base.loc[c3_mask]
        .sort_values(
            ["month", "average_turnover_20d", "symbol"],
            ascending=[True, False, True],
            kind="mergesort",
        )
        .groupby("month", sort=False)
        .head(200)
        .copy()
    )

    # Mandatory golden parity check vs EXP002A.4 strict Top 200
    got_pairs = set(
        zip(u_a["month"].astype(str), u_a["symbol"].astype(str).str.strip(), strict=True)
    )
    ref_pairs = set(
        zip(
            strict_top200_ref["month"].astype(str),
            strict_top200_ref["symbol"].astype(str).str.strip(),
            strict=True,
        )
    )
    if got_pairs != ref_pairs or len(u_a) != len(strict_top200_ref):
        raise RuntimeError(
            f"A_TOP200_STRICT parity failure: got={len(got_pairs)}, ref={len(ref_pairs)}"
        )

    # Stage A row counts & pre-2026 delisted identification (zero 2026 leakage)
    dp_syms_series = daily_prices["symbol"].astype(str).str.strip()
    dp_row_counts: dict[str, int] = dp_syms_series.value_counts().to_dict()
    dp_last_date = (
        daily_prices.assign(_s=dp_syms_series).groupby("_s", sort=False)["date"].max()
    ).map(_to_date_val)
    dp_mkts = (
        daily_prices.assign(_s=dp_syms_series, _m=daily_prices["market"].astype(str).str.upper())
        .groupby("_s", sort=False)["_m"]
        .agg(lambda s: "|".join(sorted(set(s))))
        .to_dict()
    )

    sm_cs = security_master.loc[security_master["security_type"] == "common_stock"].copy()
    sm_cs["symbol"] = sm_cs["symbol"].astype(str).str.strip()
    sm_delist_pre2026 = set(
        sm_cs.loc[
            sm_cs["delisting_date"].map(
                lambda v: (d := _to_date_val(v)) is not None and d <= MAX_AUTHORIZED_DATE
            ),
            "symbol",
        ]
    )
    missing_sm_common = {
        s
        for s in (set(dp_row_counts) - set(security_master["symbol"].astype(str).str.strip()))
        if s not in KNOWN_NON_COMMON_MISSING_SM
    }
    tpex_cs = set(sm_cs.loc[sm_cs["market"] == "TPEX", "symbol"])
    tpex_ceased = {
        str(s).strip()
        for s, d in dp_last_date.items()
        if str(s).strip() in tpex_cs and d is not None and d < date(2025, 11, 1)
    }
    delisted_pre2026 = sm_delist_pre2026 | missing_sm_common | tpex_ceased

    # Stage B manifest (963 symbols) & existing coverage status map
    sb_securities: list[dict[str, Any]] = sb_manifest["securities"]
    sb_sym_set = {str(s["symbol"]).strip() for s in sb_securities}
    sb_role_map = {str(s["symbol"]).strip(): str(s["role"]) for s in sb_securities}

    cov_div: dict[str, str] = {}
    cov_cap: dict[str, str] = {}
    for row in sb_cov.itertuples(index=False):
        if pd.isna(row.symbol):
            continue
        s = str(row.symbol).strip()
        if row.dataset == "finmind_dividend":
            cov_div[s] = str(row.request_status)
        elif row.dataset == "finmind_capred":
            cov_cap[s] = str(row.request_status)

    u_a_union = set(u_a["symbol"].unique())
    u_b_union = set(df_base["symbol"].unique())
    u_c1_union = set(u_c1["symbol"].unique())

    # Build c1_historical_union.csv
    union_rows: list[dict[str, Any]] = []
    for sym, g in u_c1.groupby("symbol", sort=True):
        s = str(sym).strip()
        mkts = dp_mkts.get(s, "|".join(sorted(set(g["market"]))))
        in_sb = s in sb_sym_set
        div_st = cov_div.get(s, "NOT_IN_STAGE_B_MANIFEST")
        cap_st = cov_cap.get(s, "NOT_IN_STAGE_B_MANIFEST")
        union_rows.append(
            {
                "symbol": s,
                "first_month": str(g["month"].min()),
                "last_month": str(g["month"].max()),
                "active_months": int(g["month"].nunique()),
                "markets_observed": mkts,
                "had_board_transfer": "|" in mkts,
                "stage_a_price_rows": int(dp_row_counts.get(s, 0)),
                "is_pre2026_delisted": s in delisted_pre2026,
                "in_a_top200_union": s in u_a_union,
                "in_stage_b_963_manifest": in_sb,
                "stage_b_role": sb_role_map.get(s, "INCREMENTAL_C1_DETECTION"),
                "existing_stage_b_dividend_status": div_st,
                "existing_stage_b_capred_status": cap_st,
                "incremental_acquisition_needed": not in_sb,
            }
        )
    union_df = pd.DataFrame(union_rows)

    # Dynamic set difference (ZERO hardcoded 824)
    inc_df = (
        union_df.loc[union_df["incremental_acquisition_needed"]]
        .assign(
            required_finmind_datasets="finmind_dividend|finmind_capred",
            estimated_additional_requests=2,
        )
        .loc[
            :,
            [
                "symbol",
                "first_month",
                "last_month",
                "active_months",
                "markets_observed",
                "had_board_transfer",
                "stage_a_price_rows",
                "is_pre2026_delisted",
                "required_finmind_datasets",
                "estimated_additional_requests",
            ],
        ]
        .reset_index(drop=True)
    )

    overlap_syms = sorted(u_c1_union & sb_sym_set)
    sb_only_syms = sorted(sb_sym_set - u_c1_union)

    # Verify settlement optional dependencies under C1 (2883B/2823, 3716/1701, 3717/6288)
    opt_deps = sb_manifest["settlement_dependencies"]["optional_dependencies"]
    opt_checks: list[dict[str, Any]] = []
    for dep in opt_deps:
        parents = [str(p).strip() for p in dep.get("settlement_parent_symbols", [])]
        parent_stats: dict[str, Any] = {}
        for p in parents:
            sub = u_c1.loc[u_c1["symbol"] == p]
            parent_stats[p] = {
                "c1_active_months": int(sub["month"].nunique()),
                "c1_first_month": str(sub["month"].min()) if not sub.empty else "",
                "c1_last_month": str(sub["month"].max()) if not sub.empty else "",
                "a_last_month": (
                    str(u_a.loc[u_a["symbol"] == p, "month"].max())
                    if (u_a["symbol"] == p).any()
                    else ""
                ),
            }
        opt_checks.append(
            {
                "settlement_symbol": str(dep["symbol"]).strip(),
                "start_date": dep["start_date"],
                "end_date": dep["end_date"],
                "stage_a_price_rows": int(dep["stage_a_price_rows"]),
                "parent_c1_activity": parent_stats,
                "notes": dep.get("notes", ""),
            }
        )

    # Derive per-request raw payload & Parquet scaling empirically from Stage B manifest
    sb_est = sb_manifest["storage_and_transfer_estimates"]
    sb_fm_reqs = int(sb_manifest["request_summary"]["finmind_requests"])
    sb_total_raw_bytes = float(sb_est["stage_b_raw_uncompressed_payload_est"]["bytes"])
    sb_total_gz_bytes = float(sb_est["stage_b_raw_gzip_disk_est"]["bytes"])
    sb_total_ca_parquet = float(sb_est["stage_b_processed_corporate_actions_parquet_est"]["bytes"])
    sb_total_tri_parquet = float(sb_est["stage_b_derived_tri_parquet_est"]["bytes"])
    sb_stage_a_rows = int(
        sb_manifest["settlement_dependencies"]["stage_a_summary"]["required_scope_rows"]
    )

    # Note: official bulk requests (28) and market-wide split (1) are 100% reusable!
    reusable_official_bulk = int(sb_manifest["request_summary"]["official_bulk_requests"])
    reusable_fm_split = int(sb_manifest["request_summary"]["by_dataset"]["finmind_split"])
    reusable_per_sym_fm = sb_fm_reqs - reusable_fm_split

    add_sym_count = len(inc_df)
    add_fm_reqs = int(inc_df["estimated_additional_requests"].sum())
    add_stage_a_rows = int(inc_df["stage_a_price_rows"].sum())

    # Conservative linear scaling from Stage B manifest benchmarks
    req_scale = add_fm_reqs / float(max(1, sb_fm_reqs))
    row_scale = add_stage_a_rows / float(max(1, sb_stage_a_rows))

    # Runtime at documented FinMind rates (12s anon / 6s free token)
    anon_min = round(add_fm_reqs * 12.0 / 60.0, 2)
    token_min = round(add_fm_reqs * 6.0 / 60.0, 2)

    # Count already-completed FinMind requests in current Stage B coverage snapshot
    already_done_div = int(
        (
            (sb_cov["dataset"] == "finmind_dividend")
            & (sb_cov["request_status"].isin(["SUCCEEDED_NON_EMPTY", "SUCCEEDED_EMPTY"]))
        ).sum()
    )
    already_done_cap = int(
        (
            (sb_cov["dataset"] == "finmind_capred")
            & (sb_cov["request_status"].isin(["SUCCEEDED_NON_EMPTY", "SUCCEEDED_EMPTY"]))
        ).sum()
    )
    pending_existing_fm = int(
        ((sb_cov["provider"] == "finmind") & (sb_cov["request_status"] == "NOT_FETCHED")).sum()
    )

    estimate: dict[str, Any] = {
        "experiment": "EXP003B.1",
        "dual_universe_architecture": {
            "detection_universe": "C1_BROAD_LIQ_10M",
            "trading_universe": "A_TOP200_STRICT",
            "market_reference_universe": "B_ELIGIBLE_ORDINARY",
            "selection_months": len(SELECTION_MONTHS),
            "holding_months_range": "2019-01..2025-12",
            "zero_2026_holdout_verified": True,
            "a_top200_strict_parity_exact_match": True,
            "a_top200_strict_rows": len(u_a),
        },
        "universe_symbol_counts": {
            "a_top200_union": len(u_a_union),
            "c1_broad_liq_10m_union": len(u_c1_union),
            "b_eligible_ordinary_union": len(u_b_union),
            "stage_b_manifest_total_symbols": len(sb_sym_set),
            "overlap_c1_and_stage_b": len(overlap_syms),
            "stage_b_only_symbols": sb_only_syms,
            "incremental_symbols_needed": add_sym_count,
            "incremental_pre2026_delisted_count": int(inc_df["is_pre2026_delisted"].sum()),
            "incremental_board_transfer_count": int(inc_df["had_board_transfer"].sum()),
        },
        "reusable_existing_coverage": {
            "official_bulk_requests_reusable": reusable_official_bulk,
            "finmind_market_wide_split_reusable": reusable_fm_split,
            "existing_stage_b_per_symbol_finmind_requests": reusable_per_sym_fm,
            "snapshot_already_completed_finmind_dividend": already_done_div,
            "snapshot_already_completed_finmind_capred": already_done_cap,
            "snapshot_still_not_fetched_in_existing_stage_b": pending_existing_fm,
            "note": (
                "Snapshot read-only from outputs/exp002a_6_stage_b/stage_b_coverage_summary.csv; "
                "Session A may have progressed further since snapshot timestamp."
            ),
        },
        "incremental_requirements": {
            "additional_symbols": add_sym_count,
            "additional_api_requests_finmind": add_fm_reqs,
            "additional_finmind_dividend_requests": add_sym_count,
            "additional_finmind_capred_requests": add_sym_count,
            "additional_official_bulk_requests": 0,
            "additional_stage_a_price_rows": add_stage_a_rows,
            "combined_stage_a_price_rows_c1_plus_stage_b": sb_stage_a_rows + add_stage_a_rows,
        },
        "additional_disk_usage_estimated": {
            "unit_basis": "SI decimal (MB/GB = 10^6/10^9) and IEC binary (MiB/GiB = 1024^2/1024^3)",
            "scaling_note": (
                "Raw/gzip/CA-parquet scaled by FinMind request ratio; derived TRI parquet scaled "
                "by Stage A price row ratio relative to Stage B manifest benchmark."
            ),
            "raw_uncompressed_payload": _size_breakdown(sb_total_raw_bytes * req_scale),
            "raw_gzip_disk": _size_breakdown(sb_total_gz_bytes * req_scale),
            "processed_corporate_actions_parquet": _size_breakdown(sb_total_ca_parquet * req_scale),
            "derived_tri_parquet": _size_breakdown(sb_total_tri_parquet * row_scale),
            "total_additional_disk_est": _size_breakdown(
                sb_total_gz_bytes * req_scale
                + sb_total_ca_parquet * req_scale
                + sb_total_tri_parquet * row_scale
            ),
        },
        "additional_runtime_estimated": {
            "finmind_anonymous_300_req_per_hr": {
                "min_interval_seconds": 12.0,
                "minutes": anon_min,
                "hours": round(anon_min / 60.0, 2),
            },
            "finmind_free_token_600_req_per_hr": {
                "min_interval_seconds": 6.0,
                "minutes": token_min,
                "hours": round(token_min / 60.0, 2),
            },
            "note": (
                "Estimate covers incremental requests ONLY (does NOT include Session A's "
                "remaining existing Stage B queue or network retries)."
            ),
        },
        "settlement_dependency_check_under_c1": opt_checks,
        "outputs": {
            "c1_historical_union_csv": str(output_dir / "c1_historical_union.csv"),
            "c1_incremental_stage_b_symbols_csv": str(
                output_dir / "c1_incremental_stage_b_symbols.csv"
            ),
            "c1_acquisition_estimate_json": str(output_dir / "c1_acquisition_estimate.json"),
        },
    }

    union_df.to_csv(output_dir / "c1_historical_union.csv", index=False, encoding="utf-8")
    inc_df.to_csv(output_dir / "c1_incremental_stage_b_symbols.csv", index=False, encoding="utf-8")
    (output_dir / "c1_acquisition_estimate.json").write_text(
        json.dumps(estimate, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return estimate


def main() -> None:
    est = run_c1_stage_b_plan()
    print(
        json.dumps(
            {
                "universe_symbol_counts": est["universe_symbol_counts"],
                "additional_api_requests_finmind": est["incremental_requirements"][
                    "additional_api_requests_finmind"
                ],
                "additional_runtime_estimated": est["additional_runtime_estimated"],
                "outputs": est["outputs"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
