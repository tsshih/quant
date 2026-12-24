"""EXP002A.2 — Historical Universe Corrections & Full Stage A Acquisition Runner.

Dedicated isolated paths (NEVER modifies EXP001 ``./data`` or pilot ``./data/exp002a_pilot``):
- Data dir   : ``./data/exp002a_historical``
- Output dir : ``./outputs/exp002a_2_historical``

Strict authorized date boundary:
- Stage A acquisition : ``2017-01-01`` through ``2025-12-31`` (hard-rejects ``>= 2026-01-01``)
- Monthly universes   : 84 holding months ``2019-01`` through ``2025-12``
                        (selection months ``2018-12`` through ``2025-11``; NO ``2026-01``!)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import resource
import subprocess
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from experiments.exp002a_universe.market_wide import (
    MAX_AUTHORIZED_STAGE_A_DATE,
    MarketWidePilotStore,
    classify_security_type_strict,
    reconstruct_manifest_telemetry,
)
from experiments.exp002a_universe.planner import build_acquisition_plan_and_estimate
from experiments.exp002a_universe.universe import (
    HistoricalUniverseConfig,
    HistoricalUniverseResult,
    build_historical_universe,
)
from twquant.domain import TAIPEI_TZ

HIST_START = date(2017, 1, 1)
HIST_END = MAX_AUTHORIZED_STAGE_A_DATE  # 2025-12-31
DEFAULT_DATA_DIR = Path("data/exp002a_historical")
DEFAULT_OUTPUT_DIR = Path("outputs/exp002a_2_historical")
PILOT_OUTPUT_DIR = Path("outputs/exp002a_universe/pilot_2024_06")
EXP001_DATA_DIR = Path("data")


def _selection_months_for_84_portfolios() -> list[str]:
    """Return 84 selection months ``2018-12``..``2025-11`` (holdings ``2019-01``..``2025-12``)."""
    months: list[str] = ["2018-12"]
    for yr in range(2019, 2026):
        end_m = 11 if yr == 2025 else 12
        for mo in range(1, end_m + 1):
            months.append(f"{yr:04d}-{mo:02d}")
    assert len(months) == 84
    assert months[0] == "2018-12" and months[-1] == "2025-11"
    return months


def _holding_month_from_selection(sel_month: str) -> str:
    yr_s, mo_s = sel_month.split("-")
    yr, mo = int(yr_s), int(mo_s)
    if mo == 12:
        return f"{yr + 1:04d}-01"
    return f"{yr:04d}-{mo + 1:02d}"


def _git_commit() -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True, timeout=5
        ).stdout.strip()
    except Exception:
        return "unknown"


def _sha256_df(df: pd.DataFrame, cols: list[str]) -> str:
    if df.empty:
        return hashlib.sha256(b"empty").hexdigest()
    present = [c for c in cols if c in df.columns]
    return hashlib.sha256(df[present].to_csv(index=False).encode("utf-8")).hexdigest()


def _select_validation_batch_dates(cal_dates: list[date]) -> list[date]:
    """Pick a representative chronological batch spanning 2017..2025 for schema verification."""
    targets = [
        date(2017, 1, 3),
        date(2017, 6, 15),
        date(2017, 12, 29),
        date(2018, 6, 15),
        date(2018, 12, 28),
        date(2019, 6, 14),
        date(2020, 3, 19),
        date(2020, 12, 31),
        date(2021, 5, 17),
        date(2022, 6, 15),
        date(2023, 6, 15),
        date(2024, 6, 5),  # Verified 5347 & 1102 trading halts
        date(2024, 6, 28),  # Pilot reference date & 8077 NO_TRADE with order book
        date(2025, 6, 16),
        date(2025, 11, 28),
        date(2025, 12, 31),
    ]
    cal_set = set(cal_dates)
    picked: list[date] = []
    for t in targets:
        if t in cal_set:
            picked.append(t)
        else:
            # Closest prior trading day
            priors = [d for d in cal_dates if d <= t]
            if priors:
                picked.append(priors[-1])
    return sorted(set(picked))


def run_validate_batch(
    data_dir: Path = DEFAULT_DATA_DIR,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    request_interval_seconds: float = 0.55,
) -> dict[str, Any]:
    """Stage 1 check: fetch 2017-2025 calendar, security masters, and sample dates."""
    output_dir.mkdir(parents=True, exist_ok=True)
    store = MarketWidePilotStore(
        data_dir,
        max_http_requests=250,
        request_interval_seconds=request_interval_seconds,
        gzip_raw_snapshots=True,
    )
    t0 = time.perf_counter()
    print("[validate-batch] Syncing official TWSE FMTQIK calendar 2017-01..2025-12...", flush=True)
    cal_df = store.sync_trading_calendar(HIST_START, HIST_END)
    cal_dates = sorted(pd.to_datetime(cal_df["date"]).dt.date.unique().tolist())
    assert all(d <= HIST_END for d in cal_dates), "Unauthorized >= 2026 date in calendar!"

    print("[validate-batch] Syncing official TWSE/TPEx security masters...", flush=True)
    sm_df = store.sync_security_master(include_finmind_info=True)

    sample_dates = _select_validation_batch_dates(cal_dates)
    print(
        f"[validate-batch] Fetching {len(sample_dates)} chronological validation dates...",
        flush=True,
    )
    px_df = store.sync_market_wide_daily_prices(
        sample_dates,
        exclude_tpex_warrants=True,
        enforce_max_date=HIST_END,
    )

    # Verify schema & key empirical checks
    per_date_summary: list[dict[str, Any]] = []
    px_dates_col = (
        pd.to_datetime(px_df["date"]).dt.date if not px_df.empty else pd.Series([], dtype=object)
    )
    for d in sample_dates:
        sub = px_df.loc[px_dates_col == d]
        tw = sub.loc[sub["market"] == "TWSE"]
        tp = sub.loc[sub["market"] == "TPEX"]
        per_date_summary.append(
            {
                "date": d.isoformat(),
                "twse_rows": len(tw),
                "tpex_rows": len(tp),
                "twse_susp": int((tw["trading_status"] == "SUSPENDED").sum())
                if not tw.empty
                else 0,
                "tpex_susp": int((tp["trading_status"] == "SUSPENDED").sum())
                if not tp.empty
                else 0,
                "twse_no_trade": int((tw["trading_status"] == "NO_TRADE").sum())
                if not tw.empty
                else 0,
                "tpex_no_trade": int((tp["trading_status"] == "NO_TRADE").sum())
                if not tp.empty
                else 0,
                "twse_unknown": int((tw["trading_status"] == "UNKNOWN").sum())
                if not tw.empty
                else 0,
                "tpex_unknown": int((tp["trading_status"] == "UNKNOWN").sum())
                if not tp.empty
                else 0,
                "twse_neg_or_bad_ohlc": int(
                    (
                        (tw["close"].notna() & (tw["close"] <= 0))
                        | (tw["high"].notna() & tw["low"].notna() & (tw["high"] < tw["low"]))
                    ).sum()
                )
                if not tw.empty
                else 0,
                "tpex_neg_or_bad_ohlc": int(
                    (
                        (tp["close"].notna() & (tp["close"] <= 0))
                        | (tp["high"].notna() & tp["low"].notna() & (tp["high"] < tp["low"]))
                    ).sum()
                )
                if not tp.empty
                else 0,
            }
        )

    # Check halt parsing on 2024-06-05 and NO_TRADE on 2024-06-28
    halt_check: dict[str, Any] = {}
    for d_str, syms in (("2024-06-05", ("5347", "1102")), ("2024-06-28", ("8077", "2330", "6488"))):
        sub = px_df.loc[px_dates_col == date.fromisoformat(d_str)]
        halt_check[d_str] = {}
        for s in syms:
            r = sub.loc[sub["symbol"] == s]
            if not r.empty:
                row = r.iloc[0]
                halt_check[d_str][s] = {
                    "market": str(row["market"]),
                    "close": None if pd.isna(row["close"]) else float(row["close"]),
                    "volume": None if pd.isna(row["volume"]) else float(row["volume"]),
                    "turnover": None if pd.isna(row["turnover"]) else float(row["turnover"]),
                    "last_bid_price": (
                        None if pd.isna(row["last_bid_price"]) else float(row["last_bid_price"])
                    ),
                    "last_ask_price": (
                        None if pd.isna(row["last_ask_price"]) else float(row["last_ask_price"])
                    ),
                    "trading_status": str(row["trading_status"]),
                    "trading_status_evidence": str(row["trading_status_evidence"]),
                }

    # Check industry normalization
    ind_vals = (
        sorted(sm_df["industry"].dropna().astype(str).unique().tolist()) if not sm_df.empty else []
    )

    # Check SHA-256 offline cache verification on a single cached file (quick smoke check)
    store_verify = MarketWidePilotStore(data_dir, max_http_requests=0, verify_cache_sha256=True)
    store_verify._fetch_or_load_raw(
        category="twse_mi_index",
        key=sample_dates[0].strftime("%Y%m%d"),
        url="unused",
        offline_only=True,
    )

    elapsed = round(time.perf_counter() - t0, 2)
    report = {
        "executed_at": datetime.now(tz=TAIPEI_TZ).isoformat(),
        "elapsed_seconds": elapsed,
        "calendar_start": cal_dates[0].isoformat() if cal_dates else None,
        "calendar_end": cal_dates[-1].isoformat() if cal_dates else None,
        "calendar_trading_days": len(cal_dates),
        "max_date_le_2025_12_31": bool(cal_dates and cal_dates[-1] <= HIST_END),
        "calendar_by_year": {
            str(yr): sum(1 for d in cal_dates if d.year == yr) for yr in range(2017, 2026)
        },
        "security_master_rows": len(sm_df),
        "security_master_unique_industries": len(ind_vals),
        "security_master_sample_industries": ind_vals[:20],
        "has_code_91_unmapped": "91" in ind_vals,
        "sample_dates_count": len(sample_dates),
        "per_date_summary": per_date_summary,
        "halt_and_no_trade_check": halt_check,
        "cache_sha256_verified": True,
        "telemetry": store.telemetry.to_summary_dict(),
    }
    (output_dir / "validate_batch_report.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    print(
        f"[validate-batch] Done in {elapsed:.1f}s -> {output_dir / 'validate_batch_report.json'}",
        flush=True,
    )
    return report


def run_acquire_stage_a(
    data_dir: Path = DEFAULT_DATA_DIR,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    request_interval_seconds: float = 0.55,
    parallel_hosts: bool = True,
) -> dict[str, Any]:
    """Execute full Stage A historical market-wide acquisition (2017-01-01..2025-12-31)."""
    output_dir.mkdir(parents=True, exist_ok=True)
    store = MarketWidePilotStore(
        data_dir,
        max_http_requests=6000,
        request_interval_seconds=request_interval_seconds,
        gzip_raw_snapshots=True,
        verify_cache_sha256=True,
        max_validation_retries=4,
        retry_backoff_base_seconds=1.5,
    )
    t0 = time.perf_counter()
    cpu0 = time.process_time()

    print("[acquire-stage-a] Ensuring calendar 2017-01..2025-12 & security masters...", flush=True)
    cal_df = store.sync_trading_calendar(HIST_START, HIST_END)
    cal_dates = sorted(pd.to_datetime(cal_df["date"]).dt.date.unique().tolist())
    if not cal_dates or cal_dates[-1] > HIST_END:
        raise ValueError(f"Calendar violates authorized cutoff {HIST_END.isoformat()}")

    sm_df = store.sync_security_master(include_finmind_info=True)
    print(
        f"[acquire-stage-a] Calendar={len(cal_dates)} trading sessions "
        f"({cal_dates[0]}..{cal_dates[-1]}), security_master={len(sm_df)} rows. "
        f"Starting dual-host resumable sync (parallel_hosts={parallel_hosts}, "
        f"throttle={request_interval_seconds}s/host)...",
        flush=True,
    )

    sync_res = store.sync_market_wide_daily_prices_historical(
        cal_dates,
        exclude_tpex_warrants=True,
        offline_only=False,
        max_date=HIST_END,
        parallel_hosts=parallel_hosts,
        progress_every=50,
    )

    wall_s = round(time.perf_counter() - t0, 2)
    cpu_s = round(time.process_time() - cpu0, 2)
    rss_mb = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 2)

    manifest_telem = reconstruct_manifest_telemetry(store.raw_dir)
    manifest = {
        "schema_version": "exp002a_2_acquisition_manifest_v1",
        "executed_at": datetime.now(tz=TAIPEI_TZ).isoformat(),
        "git_commit": _git_commit(),
        "data_dir": str(data_dir),
        "authorized_start_date": HIST_START.isoformat(),
        "authorized_end_date": HIST_END.isoformat(),
        "strict_no_2026_guard": True,
        "parallel_hosts": parallel_hosts,
        "request_interval_seconds_per_host": request_interval_seconds,
        "wall_seconds": wall_s,
        "cpu_seconds": cpu_s,
        "peak_rss_mb": rss_mb,
        "calendar_trading_days": len(cal_dates),
        "security_master_rows": len(sm_df),
        "consolidated_daily_price_rows": int(sync_res["consolidated_rows"]),
        "year_summaries": sync_res["years"],
        "failed_dates": sync_res["failed_dates"],
        "session_telemetry": sync_res["telemetry"],
        "manifest_reconstructed_telemetry": manifest_telem,
    }
    (output_dir / "acquisition_manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    if sync_res["years"]:
        pd.DataFrame(sync_res["years"]).to_csv(output_dir / "acquisition_summary.csv", index=False)
    print(
        f"[acquire-stage-a] COMPLETE in {wall_s:.1f}s ({wall_s / 60:.1f} min) | "
        f"rows={sync_res['consolidated_rows']:,} | failures={len(sync_res['failed_dates'])} | "
        f"live_reqs={sync_res['telemetry']['requests_executed']} | "
        f"cache_hits={sync_res['telemetry']['requests_from_cache']}",
        flush=True,
    )
    return manifest


def _compute_data_quality_tables(
    px_df: pd.DataFrame,
    cal_dates: list[date],
    sm_df: pd.DataFrame,
) -> tuple[pd.DataFrame, pd.DataFrame, dict[str, Any]]:
    """Compute Section 9 annual and monthly data-quality & completeness tables."""
    expected_by_year: dict[int, int] = {}
    expected_by_month: dict[str, int] = {}
    for d in cal_dates:
        expected_by_year[d.year] = expected_by_year.get(d.year, 0) + 1
        mk = f"{d.year:04d}-{d.month:02d}"
        expected_by_month[mk] = expected_by_month.get(mk, 0) + 1

    cal_set = set(cal_dates)
    px = px_df.copy()
    px["_date"] = pd.to_datetime(px["date"]).dt.date
    px["_year"] = [d.year for d in px["_date"].tolist()]
    px["_month"] = [f"{d.year:04d}-{d.month:02d}" for d in px["_date"].tolist()]
    px["_sym"] = px["symbol"].astype(str).str.strip()
    px["_mkt"] = px["market"].astype(str).str.strip().str.upper()

    sm_sym_set = (
        set(sm_df["symbol"].astype(str).str.strip().unique().tolist()) if not sm_df.empty else set()
    )
    sm_with_ipo = (
        set(
            sm_df.loc[sm_df["listing_date"].notna(), "symbol"]
            .astype(str)
            .str.strip()
            .unique()
            .tolist()
        )
        if not sm_df.empty and "listing_date" in sm_df.columns
        else set()
    )
    sm_sec_type_map: dict[str, str] = {}
    if not sm_df.empty:
        for rec in (
            sm_df[["symbol", "security_type"]].dropna(subset=["symbol"]).to_dict(orient="records")
        ):
            s = str(rec["symbol"]).strip()
            if s not in sm_sec_type_map:
                sm_sec_type_map[s] = str(rec["security_type"]).strip().lower()

    # Vectorized flags
    o = pd.to_numeric(px["open"], errors="coerce")
    h = pd.to_numeric(px["high"], errors="coerce")
    low = pd.to_numeric(px["low"], errors="coerce")
    c = pd.to_numeric(px["close"], errors="coerce")
    turn = pd.to_numeric(px["turnover"], errors="coerce")
    status = px["trading_status"].astype(str).str.upper()

    # Valid OHLC check ONLY on active TRADING rows (never confuse halts/NO_TRADE with bad OHLC!)
    is_trading = status == "TRADING"
    px["_invalid_ohlc"] = (
        (c.notna() & (c <= 0))
        | (o.notna() & (o <= 0))
        | (h.notna() & (h <= 0))
        | (low.notna() & (low <= 0))
        | (is_trading & h.notna() & low.notna() & (h < low))
        | (is_trading & h.notna() & o.notna() & (h < o))
        | (is_trading & h.notna() & c.notna() & (h < c))
        | (is_trading & low.notna() & o.notna() & (low > o))
        | (is_trading & low.notna() & c.notna() & (low > c))
    )
    px["_invalid_turnover"] = (turn.notna() & (turn < 0)) | (is_trading & turn.isna())
    px["_is_susp"] = status == "SUSPENDED"
    px["_is_no_trade"] = status == "NO_TRADE"
    px["_is_unknown_status"] = status == "UNKNOWN"
    px["_dup_key"] = px.duplicated(subset=["_date", "_sym", "_mkt"], keep=False)

    # Unique symbol classification & missing listing metadata
    uniq_syms = px[["_sym", "name"]].drop_duplicates(subset=["_sym"], keep="last")
    unknown_class_syms = {
        str(r["_sym"])
        for r in uniq_syms.to_dict(orient="records")
        if classify_security_type_strict(
            str(r["_sym"]),
            str(r["name"] or ""),
            master_security_type=sm_sec_type_map.get(str(r["_sym"])),
        )
        == "other_non_equity"
    }
    missing_ipo_common_syms = {
        str(r["_sym"])
        for r in uniq_syms.to_dict(orient="records")
        if classify_security_type_strict(
            str(r["_sym"]),
            str(r["name"] or ""),
            master_security_type=sm_sec_type_map.get(str(r["_sym"])),
        )
        == "common_stock"
        and str(r["_sym"]) not in sm_with_ipo
    }
    px["_missing_meta"] = ~px["_sym"].isin(sm_sym_set)
    px["_missing_ipo_common"] = px["_sym"].isin(missing_ipo_common_syms)
    px["_unknown_class"] = px["_sym"].isin(unknown_class_syms)

    # Annual summary
    annual_rows: list[dict[str, Any]] = []
    missing_twse_all: list[str] = []
    missing_tpex_all: list[str] = []
    for yr in sorted(expected_by_year.keys()):
        exp_dates = {d for d in cal_dates if d.year == yr}
        sub = px.loc[px["_year"] == yr]
        tw_dates = set(sub.loc[sub["_mkt"] == "TWSE", "_date"].unique().tolist())
        tp_dates = set(sub.loc[sub["_mkt"] == "TPEX", "_date"].unique().tolist())
        miss_tw = sorted(d.isoformat() for d in exp_dates - tw_dates)
        miss_tp = sorted(d.isoformat() for d in exp_dates - tp_dates)
        missing_twse_all.extend(miss_tw)
        missing_tpex_all.extend(miss_tp)
        annual_rows.append(
            {
                "year": yr,
                "expected_market_sessions": len(exp_dates),
                "retrieved_twse_sessions": len(tw_dates),
                "retrieved_tpex_sessions": len(tp_dates),
                "missing_twse_sessions": len(miss_tw),
                "missing_tpex_sessions": len(miss_tp),
                "total_observations": len(sub),
                "unique_securities": int(sub["_sym"].nunique()),
                "duplicate_rows": int(sub["_dup_key"].sum()),
                "invalid_ohlc_rows": int(sub["_invalid_ohlc"].sum()),
                "invalid_turnover_rows": int(sub["_invalid_turnover"].sum()),
                "suspended_rows": int(sub["_is_susp"].sum()),
                "no_trade_rows": int(sub["_is_no_trade"].sum()),
                "unknown_status_rows": int(sub["_is_unknown_status"].sum()),
                "rows_missing_security_master": int(sub["_missing_meta"].sum()),
                "common_stock_missing_ipo_rows": int(sub["_missing_ipo_common"].sum()),
                "unknown_class_rows": int(sub["_unknown_class"].sum()),
                "missing_twse_dates": ",".join(miss_tw),
                "missing_tpex_dates": ",".join(miss_tp),
            }
        )

    # Monthly summary
    monthly_rows: list[dict[str, Any]] = []
    for mk in sorted(expected_by_month.keys()):
        exp_dates = {d for d in cal_dates if f"{d.year:04d}-{d.month:02d}" == mk}
        sub = px.loc[px["_month"] == mk]
        tw_dates = set(sub.loc[sub["_mkt"] == "TWSE", "_date"].unique().tolist())
        tp_dates = set(sub.loc[sub["_mkt"] == "TPEX", "_date"].unique().tolist())
        miss_tw = sorted(d.isoformat() for d in exp_dates - tw_dates)
        miss_tp = sorted(d.isoformat() for d in exp_dates - tp_dates)
        monthly_rows.append(
            {
                "month": mk,
                "expected_market_sessions": len(exp_dates),
                "retrieved_twse_sessions": len(tw_dates),
                "retrieved_tpex_sessions": len(tp_dates),
                "missing_twse_sessions": len(miss_tw),
                "missing_tpex_sessions": len(miss_tp),
                "total_observations": len(sub),
                "unique_securities": int(sub["_sym"].nunique()),
                "duplicate_rows": int(sub["_dup_key"].sum()),
                "invalid_ohlc_rows": int(sub["_invalid_ohlc"].sum()),
                "invalid_turnover_rows": int(sub["_invalid_turnover"].sum()),
                "suspended_rows": int(sub["_is_susp"].sum()),
                "no_trade_rows": int(sub["_is_no_trade"].sum()),
                "unknown_status_rows": int(sub["_is_unknown_status"].sum()),
                "missing_twse_dates": ",".join(miss_tw),
                "missing_tpex_dates": ",".join(miss_tp),
            }
        )

    unexpected_non_cal_dates = sorted(
        d.isoformat() for d in set(px["_date"].unique().tolist()) - cal_set
    )
    summary = {
        "total_rows": len(px),
        "unique_securities_total": int(px["_sym"].nunique()),
        "total_missing_twse_sessions": len(missing_twse_all),
        "total_missing_tpex_sessions": len(missing_tpex_all),
        "missing_twse_dates": missing_twse_all,
        "missing_tpex_dates": missing_tpex_all,
        "unexpected_non_calendar_dates": unexpected_non_cal_dates,
        "total_duplicate_rows": int(px["_dup_key"].sum()),
        "total_invalid_ohlc_rows": int(px["_invalid_ohlc"].sum()),
        "total_invalid_turnover_rows": int(px["_invalid_turnover"].sum()),
        "total_suspended_rows": int(px["_is_susp"].sum()),
        "total_no_trade_rows": int(px["_is_no_trade"].sum()),
        "total_unknown_status_rows": int(px["_is_unknown_status"].sum()),
        "common_stock_missing_ipo_symbols_count": len(missing_ipo_common_syms),
        "unknown_classification_symbols_count": len(unknown_class_syms),
        "max_date_observed": max(px["_date"]).isoformat() if not px.empty else None,
        "min_date_observed": min(px["_date"]).isoformat() if not px.empty else None,
    }
    return pd.DataFrame(annual_rows), pd.DataFrame(monthly_rows), summary


def _compute_membership_turnover_series(membership_df: pd.DataFrame) -> dict[str, dict[str, Any]]:
    """Compute month-over-month additions, removals, and one-way turnover."""
    if membership_df.empty:
        return {}
    out: dict[str, dict[str, Any]] = {}
    prev_set: set[str] | None = None
    for mk in sorted(membership_df["month"].unique().tolist()):
        cur_set = set(
            membership_df.loc[membership_df["month"] == mk, "symbol"].astype(str).tolist()
        )
        if prev_set is None:
            out[mk] = {
                "added": len(cur_set),
                "removed": 0,
                "retained": 0,
                "one_way_turnover": None,
            }
        else:
            added = len(cur_set - prev_set)
            removed = len(prev_set - cur_set)
            retained = len(cur_set & prev_set)
            denom = max(1, len(prev_set))
            out[mk] = {
                "added": added,
                "removed": removed,
                "retained": retained,
                "one_way_turnover": round(removed / denom, 4),
            }
        prev_set = cur_set
    return out


def _cross_check_multi_year_against_exp001(
    px_df: pd.DataFrame,
    existing_data_dir: Path = EXP001_DATA_DIR,
) -> dict[str, Any]:
    """Cross-check overlapping 2024-2025 dates against existing verified EXP001 local dataset."""
    dp_dir = existing_data_dir / "processed" / "daily_prices"
    if not dp_dir.exists() or px_df.empty:
        return {"available": False}
    parquet_files = sorted(dp_dir.glob("v*.parquet"))
    if not parquet_files:
        return {"available": False}

    ref_df = pd.read_parquet(parquet_files[-1])
    ref_df["_date"] = pd.to_datetime(ref_df["date"]).dt.date
    ref_df["_sym"] = ref_df["symbol"].astype(str).str.strip()
    ref_df["_mkt"] = ref_df["market"].astype(str).str.strip().str.upper()
    ref_in = ref_df.loc[ref_df["_mkt"].isin({"TWSE", "TPEX"})].copy()

    hist_sub = px_df.loc[
        px_df["symbol"].astype(str).str.strip().isin(set(ref_in["_sym"].unique()))
    ].copy()
    hist_sub["_date"] = pd.to_datetime(hist_sub["date"]).dt.date
    hist_sub["_sym"] = hist_sub["symbol"].astype(str).str.strip()

    merged = ref_in.merge(
        hist_sub[["_date", "_sym", "market", "close", "volume", "turnover", "trading_status"]],
        on=["_date", "_sym"],
        suffixes=("_exp001", "_stage_a"),
        how="inner",
    )
    if merged.empty:
        return {"available": False}

    close_diff = (
        merged["close_exp001"].astype(float) - merged["close_stage_a"].astype(float)
    ).abs()
    vol_diff = (
        merged["volume_exp001"].astype(float) - merged["volume_stage_a"].astype(float)
    ).abs()
    turn_diff = (
        merged["turnover_exp001"].astype(float) - merged["turnover_stage_a"].astype(float)
    ).abs()
    both_valid = merged["close_exp001"].notna() & merged["close_stage_a"].notna()
    exact_close = (close_diff < 1e-6) | (~both_valid)
    exact_vol = (vol_diff < 1e-6) | (~both_valid)
    exact_turn = (turn_diff < 1e-3) | (~both_valid)
    mismatches = merged.loc[both_valid & ((~exact_close) | (~exact_vol) | (~exact_turn))]
    return {
        "available": True,
        "rows_compared": len(merged),
        "rows_both_valid_close": int(both_valid.sum()),
        "exact_close_matches": int(exact_close.sum()),
        "exact_volume_matches": int(exact_vol.sum()),
        "exact_turnover_matches": int(exact_turn.sum()),
        "mismatch_rows": len(mismatches),
        "mismatch_samples": [
            {
                "date": r["_date"].isoformat(),
                "symbol": r["_sym"],
                "market": r["market_stage_a"],
                "close_exp001": float(r["close_exp001"]),
                "close_stage_a": float(r["close_stage_a"]),
                "vol_exp001": float(r["volume_exp001"]),
                "vol_stage_a": float(r["volume_stage_a"]),
                "turn_exp001": float(r["turnover_exp001"]),
                "turn_stage_a": float(r["turnover_stage_a"]),
            }
            for r in mismatches.head(15).to_dict(orient="records")
        ],
    }


def _reconcile_2024_06_pilot(
    strict_res: HistoricalUniverseResult,
    alt_res: HistoricalUniverseResult,
    pilot_dir: Path = PILOT_OUTPUT_DIR,
) -> pd.DataFrame:
    """Reconcile all 26 pilot UNKNOWN_LISTING_AGE symbols + audited names & #198-#205 boundary."""
    p_excl_path = pilot_dir / "universe_exclusions.csv"
    p_rank_path = pilot_dir / "universe_rankings.csv"
    focus_syms: set[str] = {
        "6806",
        "5371",
        "2809",
        "6446",
        "6472",
        "5347",
        "1102",
        "6423",
        "4736",
        "8476",
        "6873",
        "1101",
        "2613",
        "1402",
    }
    pilot_status: dict[str, dict[str, Any]] = {}
    if p_excl_path.exists():
        pe = pd.read_csv(p_excl_path, dtype={"symbol": str})
        for r in pe.to_dict(orient="records"):
            sym = str(r["symbol"]).strip()
            pilot_status[sym] = {
                "pilot_selected": False,
                "pilot_rank": None,
                "pilot_status": str(r.get("exclusion_reason", "")),
                "pilot_listing_status": str(r.get("listing_age_status", "")),
                "pilot_listing_sessions": r.get("listing_sessions_est"),
                "pilot_avg_turnover_20d": r.get("average_turnover_20d"),
                "pilot_close": r.get("latest_raw_close"),
            }
            if str(r.get("exclusion_reason", "")) == "UNKNOWN_LISTING_AGE":
                focus_syms.add(sym)
    if p_rank_path.exists():
        pr = pd.read_csv(p_rank_path, dtype={"symbol": str})
        for r in pr.to_dict(orient="records"):
            sym = str(r["symbol"]).strip()
            rk = int(r["rank"]) if pd.notna(r.get("rank")) else None
            pilot_status[sym] = {
                "pilot_selected": bool(r.get("selected", False)),
                "pilot_rank": rk,
                "pilot_status": "SELECTED" if bool(r.get("selected", False)) else "RANK_BEYOND_200",
                "pilot_listing_status": str(r.get("listing_age_status", "")),
                "pilot_listing_sessions": r.get("listing_sessions_est"),
                "pilot_avg_turnover_20d": r.get("average_turnover_20d"),
                "pilot_close": r.get("latest_raw_close"),
            }
            if rk is not None and 198 <= rk <= 205:
                focus_syms.add(sym)

    def _lookup_2024_06(res: HistoricalUniverseResult) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        rk_df = res.rankings_df.loc[res.rankings_df["month"] == "2024-06"]
        for r in rk_df.to_dict(orient="records"):
            sym = str(r["symbol"]).strip()
            out[sym] = {
                "selected": bool(r["selected"]),
                "rank": int(r["rank"]),
                "status": "SELECTED" if bool(r["selected"]) else "RANK_BEYOND_200",
                "name": str(r.get("name", "")),
                "market": str(r.get("market", "")),
                "listing_date": r.get("listing_date"),
                "listing_age_status": str(r.get("listing_age_status", "")),
                "listing_age_provenance": str(r.get("listing_age_provenance", "")),
                "listing_sessions_est": r.get("listing_sessions_est"),
                "avg_turnover_20d": r.get("average_turnover_20d"),
                "latest_raw_close": r.get("latest_raw_close"),
            }
        ex_df = res.exclusions_df.loc[res.exclusions_df["month"] == "2024-06"]
        for r in ex_df.to_dict(orient="records"):
            sym = str(r["symbol"]).strip()
            if sym not in out:
                out[sym] = {
                    "selected": False,
                    "rank": None,
                    "status": str(r.get("exclusion_reason", "")),
                    "name": str(r.get("name", "")),
                    "market": str(r.get("market", "")),
                    "listing_date": None,
                    "listing_age_status": str(r.get("listing_age_status", "")),
                    "listing_age_provenance": str(r.get("detail", "")),
                    "listing_sessions_est": r.get("listing_sessions_est"),
                    "avg_turnover_20d": r.get("average_turnover_20d"),
                    "latest_raw_close": r.get("latest_raw_close"),
                }
        return out

    s_map = _lookup_2024_06(strict_res)
    a_map = _lookup_2024_06(alt_res)

    rows: list[dict[str, Any]] = []
    for sym in sorted(focus_syms):
        p = pilot_status.get(sym, {})
        s = s_map.get(sym, {})
        a = a_map.get(sym, {})
        rows.append(
            {
                "symbol": sym,
                "name": s.get("name") or a.get("name") or "",
                "market": s.get("market") or a.get("market") or "",
                "pilot_status": p.get("pilot_status", "ABSENT"),
                "pilot_rank": p.get("pilot_rank"),
                "pilot_selected": p.get("pilot_selected"),
                "pilot_listing_status": p.get("pilot_listing_status", ""),
                "pilot_listing_sessions": p.get("pilot_listing_sessions"),
                "strict_2024_06_status": s.get("status", "ABSENT"),
                "strict_2024_06_rank": s.get("rank"),
                "strict_2024_06_selected": s.get("selected"),
                "strict_listing_age_status": s.get("listing_age_status", ""),
                "strict_listing_provenance": s.get("listing_age_provenance", ""),
                "strict_listing_sessions": s.get("listing_sessions_est"),
                "strict_avg_turnover_20d": s.get("avg_turnover_20d"),
                "strict_close": s.get("latest_raw_close"),
                "alt_2024_06_status": a.get("status", "ABSENT"),
                "alt_2024_06_rank": a.get("rank"),
                "alt_2024_06_selected": a.get("selected"),
                "changed_vs_pilot_strict": p.get("pilot_selected") != s.get("selected")
                or p.get("pilot_status") != s.get("status"),
                "diff_strict_vs_alt": s.get("selected") != a.get("selected")
                or s.get("status") != a.get("status"),
            }
        )
    return pd.DataFrame(rows)


def run_build_historical_universe(
    data_dir: Path = DEFAULT_DATA_DIR,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
) -> dict[str, Any]:
    """Build 84 historical monthly universes (strict + alternative) & emit all 11 deliverables."""
    output_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()
    cpu0 = time.process_time()

    store = MarketWidePilotStore(data_dir, max_http_requests=0)
    print(f"[build-universe] Loading processed tables from {store.processed_dir}...", flush=True)
    cal_df, sm_df, px_df = store.load_processed_tables()
    cal_dates = sorted(pd.to_datetime(cal_df["date"]).dt.date.unique().tolist())
    assert cal_dates[-1] <= HIST_END, f"Calendar exceeds {HIST_END.isoformat()}: {cal_dates[-1]}"

    sel_months = _selection_months_for_84_portfolios()
    strict_cfg = HistoricalUniverseConfig(
        policy_name="strict",
        exclude_suspended_in_window=True,
        exclude_suspended_on_selection_date=True,
        min_traded_sessions=None,
        confirmed_suspension_turnover=0.0,
        unknown_missing_policy="exclude",
    )
    alt_cfg = HistoricalUniverseConfig.alternative_suspension_policy()

    print("[build-universe] Building 84 strict monthly universes (2019-01..2025-12)...", flush=True)
    strict_res = build_historical_universe(
        px_df, cal_dates, sm_df, strict_cfg, target_months=sel_months
    )
    print(
        "[build-universe] Building 84 alternative monthly universes (min_traded=18)...", flush=True
    )
    alt_res = build_historical_universe(px_df, cal_dates, sm_df, alt_cfg, target_months=sel_months)

    # Annotate holding_month (2019-01..2025-12) on outputs
    for res in (strict_res, alt_res):
        if not res.membership_df.empty:
            res.membership_df["holding_month"] = [
                _holding_month_from_selection(m) for m in res.membership_df["month"].tolist()
            ]
        if not res.coverage_summary_df.empty:
            res.coverage_summary_df["holding_month"] = [
                _holding_month_from_selection(m) for m in res.coverage_summary_df["month"].tolist()
            ]

    # Strict boundary assertion: ZERO 2026 holding months!
    holding_months_strict = sorted(
        strict_res.coverage_summary_df["holding_month"].unique().tolist()
    )
    assert len(holding_months_strict) == 84
    assert holding_months_strict[0] == "2019-01"
    assert holding_months_strict[-1] == "2025-12"
    assert all(not hm.startswith("2026") for hm in holding_months_strict)

    # Membership turnover + delisted historical constituent tracking
    sm_delist_map: dict[str, date] = {}
    if not sm_df.empty and "delisting_date" in sm_df.columns:
        for r in sm_df.loc[sm_df["delisting_date"].notna(), ["symbol", "delisting_date"]].to_dict(
            orient="records"
        ):
            s = str(r["symbol"]).strip()
            d_val = pd.to_datetime(r["delisting_date"]).date()
            if s not in sm_delist_map or d_val > sm_delist_map[s]:
                sm_delist_map[s] = d_val

    to_strict = _compute_membership_turnover_series(strict_res.membership_df)
    to_alt = _compute_membership_turnover_series(alt_res.membership_df)

    # Merge summary tables with turnover & strict-vs-alt diff counts
    summary_rows: list[dict[str, Any]] = []
    policy_comp_rows: list[dict[str, Any]] = []
    alt_cov_map = {
        str(r["month"]): r for r in alt_res.coverage_summary_df.to_dict(orient="records")
    }
    for sr in strict_res.coverage_summary_df.to_dict(orient="records"):
        mk = str(sr["month"])
        ar = alt_cov_map.get(mk, {})
        s_syms = set(
            strict_res.membership_df.loc[strict_res.membership_df["month"] == mk, "symbol"]
            .astype(str)
            .tolist()
        )
        a_syms = set(
            alt_res.membership_df.loc[alt_res.membership_df["month"] == mk, "symbol"]
            .astype(str)
            .tolist()
        )
        sel_delisted_s = sum(1 for sym in s_syms if sym in sm_delist_map)
        sel_delisted_a = sum(1 for sym in a_syms if sym in sm_delist_map)
        ts = to_strict.get(mk, {})
        ta = to_alt.get(mk, {})
        summary_rows.append(
            {
                **sr,
                "added_vs_prev_month": ts.get("added"),
                "removed_vs_prev_month": ts.get("removed"),
                "one_way_turnover": ts.get("one_way_turnover"),
                "selected_eventually_delisted_count": sel_delisted_s,
                "alt_selected_constituents": ar.get("selected_constituents"),
                "alt_eligible_ordinary_stocks": ar.get("eligible_ordinary_stocks"),
                "alt_one_way_turnover": ta.get("one_way_turnover"),
                "alt_eventually_delisted_count": sel_delisted_a,
                "strict_only_count": len(s_syms - a_syms),
                "alt_only_count": len(a_syms - s_syms),
            }
        )
        policy_comp_rows.append(
            {
                "selection_month": mk,
                "holding_month": sr["holding_month"],
                "selection_date": sr["selection_date"],
                "strict_eligible": sr["eligible_ordinary_stocks"],
                "alt_eligible": ar.get("eligible_ordinary_stocks"),
                "strict_selected": sr["selected_constituents"],
                "alt_selected": ar.get("selected_constituents"),
                "strict_excluded_suspended_win": sr.get("excluded_suspended_in_window"),
                "alt_excluded_insuff_traded": ar.get("excluded_insufficient_traded_sessions"),
                "common_count": len(s_syms & a_syms),
                "strict_only_count": len(s_syms - a_syms),
                "alt_only_count": len(a_syms - s_syms),
                "strict_only_symbols": ",".join(sorted(s_syms - a_syms)),
                "alt_only_symbols": ",".join(sorted(a_syms - s_syms)),
            }
        )

    monthly_summary_df = pd.DataFrame(summary_rows)
    policy_comp_df = pd.DataFrame(policy_comp_rows)

    # Historical constituent union (+ benchmark 0050)
    s_grp = (
        strict_res.membership_df.groupby("symbol")
        .agg(
            months_selected_strict=("holding_month", "nunique"),
            first_selected_strict=("holding_month", "min"),
            last_selected_strict=("holding_month", "max"),
            last_name_s=("name", "last"),
            last_market_s=("market", "last"),
            last_industry_s=("industry", "last"),
        )
        .to_dict(orient="index")
    )
    a_grp = (
        alt_res.membership_df.groupby("symbol")
        .agg(
            months_selected_alt=("holding_month", "nunique"),
            first_selected_alt=("holding_month", "min"),
            last_selected_alt=("holding_month", "max"),
            last_name_a=("name", "last"),
            last_market_a=("market", "last"),
            last_industry_a=("industry", "last"),
        )
        .to_dict(orient="index")
    )
    all_union_syms = sorted(set(s_grp.keys()) | set(a_grp.keys()) | {"0050"})
    union_rows: list[dict[str, Any]] = []
    for sym in all_union_syms:
        sd = s_grp.get(sym, {})
        ad = a_grp.get(sym, {})
        is_bm = sym == "0050"
        first_m = min(
            [m for m in (sd.get("first_selected_strict"), ad.get("first_selected_alt")) if m],
            default=None,
        )
        last_m = max(
            [m for m in (sd.get("last_selected_strict"), ad.get("last_selected_alt")) if m],
            default=None,
        )
        union_rows.append(
            {
                "symbol": sym,
                "name": sd.get("last_name_s")
                or ad.get("last_name_a")
                or ("元大台灣50" if is_bm else ""),
                "market": sd.get("last_market_s")
                or ad.get("last_market_a")
                or ("TWSE" if is_bm else ""),
                "industry": sd.get("last_industry_s")
                or ad.get("last_industry_a")
                or ("ETF" if is_bm else ""),
                "is_benchmark": is_bm,
                "in_strict_union": sym in s_grp,
                "in_alternative_union": sym in a_grp,
                "months_selected_strict": int(sd.get("months_selected_strict") or 0),
                "months_selected_alt": int(ad.get("months_selected_alt") or 0),
                "first_holding_month": first_m,
                "last_holding_month": last_m,
                "delisting_date_in_master": (
                    sm_delist_map[sym].isoformat() if sym in sm_delist_map else None
                ),
            }
        )
    union_df = pd.DataFrame(union_rows)

    # Data quality annual & monthly tables
    print("[build-universe] Computing annual & monthly data quality diagnostics...", flush=True)
    annual_cov_df, monthly_cov_df, dq_summary = _compute_data_quality_tables(
        px_df, cal_dates, sm_df
    )

    # Reconcile 2024-06 pilot
    print("[build-universe] Reconciling 2024-06 pilot...", flush=True)
    pilot_rec_df = _reconcile_2024_06_pilot(strict_res, alt_res)

    # Multi-year cross-check against EXP001 local verified dataset
    exp001_xcheck = _cross_check_multi_year_against_exp001(px_df, EXP001_DATA_DIR)

    # Verify board-transfer symbols (e.g. 6446, 6472, 4736, 8476, 6873) in 2024-06
    board_transfer_check: dict[str, Any] = {}
    for sym in ("6446", "6472", "4736", "8476", "6873"):
        rec_s = strict_res.rankings_df.loc[
            (strict_res.rankings_df["month"] == "2024-06")
            & (strict_res.rankings_df["symbol"] == sym)
        ]
        if not rec_s.empty:
            r = rec_s.iloc[0]
            board_transfer_check[sym] = {
                "selected": bool(r["selected"]),
                "rank": int(r["rank"]),
                "market": str(r["market"]),
                "listing_date": None if pd.isna(r["listing_date"]) else r["listing_date"],
                "listing_age_status": str(r["listing_age_status"]),
                "listing_age_provenance": str(r["listing_age_provenance"]),
                "listing_sessions_est": int(r["listing_sessions_est"]),
                "avg_turnover_20d": float(r["average_turnover_20d"]),
            }
        else:
            ex_s = strict_res.exclusions_df.loc[
                (strict_res.exclusions_df["month"] == "2024-06")
                & (strict_res.exclusions_df["symbol"] == sym)
            ]
            board_transfer_check[sym] = (
                {
                    "selected": False,
                    "exclusion_reason": str(ex_s.iloc[0]["exclusion_reason"]),
                    "detail": str(ex_s.iloc[0]["detail"]),
                }
                if not ex_s.empty
                else {"selected": False, "exclusion_reason": "NOT_OBSERVED"}
            )

    # Build actual Stage A summary & Stage B resource estimate from REAL constituent union!
    manifest_telem = reconstruct_manifest_telemetry(store.raw_dir)
    acq_manifest_path = output_dir / "acquisition_manifest.json"
    acq_manifest = (
        json.loads(acq_manifest_path.read_text(encoding="utf-8"))
        if acq_manifest_path.exists()
        else {}
    )
    proc_daily_path = store.processed_dir / "daily_prices.parquet"
    proc_daily_bytes = proc_daily_path.stat().st_size if proc_daily_path.exists() else 0
    n_warmup = sum(1 for d in cal_dates if d.year in (2017, 2018))
    n_research = sum(1 for d in cal_dates if 2019 <= d.year <= 2025)
    stage_a_summary = {
        "measurement_source": manifest_telem.get(
            "measurement_source", "reconstructed_from_raw_manifest"
        ),
        "total_sessions": len(cal_dates),
        "warmup_sessions": n_warmup,
        "research_sessions": n_research,
        "calendar_requests": 108,
        "security_master_requests": 5,
        "daily_price_rows": len(px_df),
        "mean_non_warrant_rows_per_day": round(len(px_df) / max(1, len(cal_dates)), 1),
        "raw_uncompressed_bytes": int(manifest_telem.get("raw_bytes_total_manifest") or 0),
        "raw_disk_bytes": int(manifest_telem.get("raw_disk_bytes_manifest") or 0),
        "raw_gzip_compression_ratio": manifest_telem.get("raw_gzip_compression_ratio"),
        "twse_gzip_compression_ratio": manifest_telem.get("twse_gzip_compression_ratio"),
        "tpex_gzip_compression_ratio": manifest_telem.get("tpex_gzip_compression_ratio"),
        "twse_daily_mean_raw_bytes": manifest_telem.get("twse_daily_mean_raw_bytes"),
        "tpex_daily_mean_raw_bytes": manifest_telem.get("tpex_daily_mean_raw_bytes"),
        "twse_daily_mean_latency_s": manifest_telem.get("twse_daily_mean_latency_s"),
        "tpex_daily_mean_latency_s": manifest_telem.get("tpex_daily_mean_latency_s"),
        "processed_daily_parquet_bytes": proc_daily_bytes,
        "processed_parquet_bytes_per_row": round(proc_daily_bytes / max(1, len(px_df)), 2),
        "stage_a_wall_seconds": acq_manifest.get("wall_seconds"),
        "request_interval_seconds": acq_manifest.get("request_interval_seconds_per_host", 0.55),
    }

    strict_union_n = len(s_grp)
    alt_union_n = len(a_grp)
    combined_non_bm_union_n = len(set(s_grp.keys()) | set(a_grp.keys()))
    union_sym_set = set(union_df["symbol"].astype(str).str.strip().tolist())
    actual_union_stage_a_rows = int(
        px_df["symbol"].astype(str).str.strip().isin(union_sym_set).sum()
    )

    acq_plan, res_est = build_acquisition_plan_and_estimate(
        universe_size=200,
        actual_constituent_union_size=combined_non_bm_union_n,
        strict_union_size=strict_union_n,
        alternative_union_size=alt_union_n,
        actual_stage_a_summary=stage_a_summary,
        actual_union_stage_a_rows=actual_union_stage_a_rows,
        actual_union_symbol_count_with_benchmark=len(union_sym_set),
    )

    # Save ALL 11 required deliverables + bonus strict/alt comparison files
    strict_res.membership_df.to_parquet(
        output_dir / "monthly_universe.parquet", engine="pyarrow", index=False
    )
    strict_res.membership_df.to_parquet(
        output_dir / "monthly_universe_strict.parquet", engine="pyarrow", index=False
    )
    alt_res.membership_df.to_parquet(
        output_dir / "monthly_universe_alternative.parquet", engine="pyarrow", index=False
    )
    monthly_summary_df.to_csv(output_dir / "monthly_universe_summary.csv", index=False)
    policy_comp_df.to_csv(output_dir / "policy_comparison.csv", index=False)
    union_df.to_csv(output_dir / "historical_constituent_union.csv", index=False)
    strict_res.exclusions_df.to_csv(output_dir / "universe_exclusions.csv", index=False)
    annual_cov_df.to_csv(output_dir / "annual_coverage.csv", index=False)
    monthly_cov_df.to_csv(output_dir / "monthly_coverage.csv", index=False)
    pilot_rec_df.to_csv(output_dir / "pilot_reconciliation.csv", index=False)
    (output_dir / "resource_estimate.json").write_text(
        json.dumps(res_est, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    (output_dir / "stage_b_acquisition_plan.json").write_text(
        json.dumps(acq_plan, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    # Ensure acquisition_manifest.json & acquisition_summary.csv exist even in offline rerun
    if not acq_manifest_path.exists():
        acq_manifest_path.write_text(
            json.dumps(
                {
                    "schema_version": "exp002a_2_acquisition_manifest_v1",
                    "note": "reconstructed offline from processed tables & raw manifest",
                    "stage_a_summary": stage_a_summary,
                },
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
    if not (output_dir / "acquisition_summary.csv").exists():
        annual_cov_df.to_csv(output_dir / "acquisition_summary.csv", index=False)

    wall_s = round(time.perf_counter() - t0, 2)
    cpu_s = round(time.process_time() - cpu0, 2)
    rss_mb = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 2)

    mem_cols = [
        "holding_month",
        "month",
        "selection_date",
        "effective_start_date",
        "rank",
        "symbol",
        "market",
        "latest_raw_close",
        "average_turnover_20d",
    ]
    validation = {
        "schema_version": "exp002a_2_validation_v1",
        "executed_at": datetime.now(tz=TAIPEI_TZ).isoformat(),
        "git_commit": _git_commit(),
        "build_wall_seconds": wall_s,
        "build_cpu_seconds": cpu_s,
        "peak_rss_mb": rss_mb,
        "holding_months_count": len(holding_months_strict),
        "first_holding_month": holding_months_strict[0],
        "last_holding_month": holding_months_strict[-1],
        "zero_2026_holdings": all(not hm.startswith("2026") for hm in holding_months_strict),
        "strict_membership_sha256": _sha256_df(strict_res.membership_df, mem_cols),
        "alternative_membership_sha256": _sha256_df(alt_res.membership_df, mem_cols),
        "strict_validation_summary": strict_res.validation_summary,
        "alternative_validation_summary": alt_res.validation_summary,
        "constituent_union_summary": {
            "strict_unique_common_stocks": strict_union_n,
            "alternative_unique_common_stocks": alt_union_n,
            "combined_unique_common_stocks": combined_non_bm_union_n,
            "benchmark_symbol": "0050",
            "total_rows_with_benchmark": len(union_df),
            "eventually_delisted_in_union": int(union_df["delisting_date_in_master"].notna().sum()),
        },
        "data_quality_summary": dq_summary,
        "exp001_multi_year_cross_check": exp001_xcheck,
        "board_transfer_check_2024_06": board_transfer_check,
        "all_strict_invariants_passed": all(
            bool(v) for k, v in strict_res.validation_summary.items() if k.startswith("all_")
        ),
        "all_alternative_invariants_passed": all(
            bool(v) for k, v in alt_res.validation_summary.items() if k.startswith("all_")
        ),
    }
    (output_dir / "validation.json").write_text(
        json.dumps(validation, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    print(
        f"[build-universe] COMPLETE in {wall_s:.1f}s | 84 months (2019-01..2025-12) | "
        f"strict_union={strict_union_n}, alt_union={alt_union_n}, "
        f"combined={combined_non_bm_union_n} (+0050) | "
        f"invariants_strict={validation['all_strict_invariants_passed']}, "
        f"invariants_alt={validation['all_alternative_invariants_passed']}",
        flush=True,
    )
    return validation


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="EXP002A.2 Historical Stage A & Universe Runner")
    parser.add_argument(
        "--mode",
        choices=("validate-batch", "acquire-stage-a", "build-universe"),
        required=True,
    )
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--interval", type=float, default=0.55)
    parser.add_argument("--sequential-hosts", action="store_true")
    args = parser.parse_args(argv)

    if args.mode == "validate-batch":
        run_validate_batch(args.data_dir, args.output_dir, request_interval_seconds=args.interval)
    elif args.mode == "acquire-stage-a":
        run_acquire_stage_a(
            args.data_dir,
            args.output_dir,
            request_interval_seconds=args.interval,
            parallel_hosts=not args.sequential_hosts,
        )
    elif args.mode == "build-universe":
        run_build_historical_universe(args.data_dir, args.output_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
