"""Official trading calendar & Open-to-Open C1 terminal dependency audit (EXP003B.3).

100% offline, read-only against Stage A/B & EXP003B.1/3B.2 artifacts.
ZERO FinMind API calls. ZERO 2026 holdout access.

Audits ALL 54 pre-2026 delisted/terminated C1 symbols (20 existing + 34 incremental)
using exact official trading calendar dates and Open-to-Open execution timing:
    Signal = T close
    Entry  = T+1 open
    Exit   = T+1+H open   for H in (1, 5, 10, 20)

Enumerates every trading day T across ALL active C1 holding months (not only month-end!)
to identify:
- Direct termination crossings across H=1, 5, 10, 20
- Exact cross-month forward exposure for the 24 previously non-crossing symbols
- Right-censored 2025-12-31 exits
- Temporary missing/halted Open prices inside forward windows
- Successor coverage reconciliation vs Stage B 963 & C1 1,785

Writes:
- ``c1_terminal_window_impact.csv``
- ``terminal_audit_diagnostics.json``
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
INV_CSV_PATH = REPO_ROOT / "experiments/exp003b_2_foundation/c1_terminal_dependency_inventory.csv"
MANIFEST_PATH = REPO_ROOT / "experiments/exp003b_2_foundation/c1_incremental_manifest.json"
MAX_AUTHORIZED_DATE = date(2025, 12, 31)

SELECTION_MONTHS: list[str] = [
    f"{y:04d}-{m:02d}"
    for y in range(2018, 2026)
    for m in range(1, 13)
    if (y, m) >= (2018, 12) and (y, m) <= (2025, 11)
]
HORIZONS: tuple[int, ...] = (1, 5, 10, 20)


def _to_date(val: Any) -> date | None:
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


def _next_month_str(ym: str) -> str:
    y, m = int(ym[:4]), int(ym[5:7])
    ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
    return f"{ny:04d}-{nm:02d}"


def run_terminal_audit(output_dir: Path = EXP_DIR) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)

    # Refresh EXP003B.2 manifest/inventory first so 1902/3698 research notes stay consistent
    from experiments.exp003b_2_foundation.part_g_c1_manifest_audit import run_c1_audit

    manifest = run_c1_audit()
    inv = pd.read_csv(INV_CSV_PATH, dtype={"symbol": str})
    inv["symbol"] = inv["symbol"].astype(str).str.strip()

    daily_prices = pd.read_parquet(DAILY_PRICES_PATH)
    security_master = pd.read_parquet(SECURITY_MASTER_PATH)
    trading_calendar = pd.read_parquet(TRADING_CALENDAR_PATH)

    # Hard 2026 holdout guard
    max_dp = max(_to_date(v) for v in daily_prices["date"].drop_duplicates() if v is not None)
    max_cal = max(_to_date(v) for v in trading_calendar["date"].drop_duplicates() if v is not None)
    if max_dp > MAX_AUTHORIZED_DATE or max_cal > MAX_AUTHORIZED_DATE:
        raise ValueError(f"2026 holdout guard violated: dp={max_dp}, cal={max_cal}")

    tdays = sorted(
        d
        for d in trading_calendar.loc[trading_calendar["is_trading_day"], "date"]
        .map(_to_date)
        .tolist()
        if d is not None
    )
    t_idx_map = {d: i for i, d in enumerate(tdays)}
    by_ym: dict[str, list[tuple[int, date]]] = {}
    for idx, d in enumerate(tdays):
        by_ym.setdefault(f"{d.year:04d}-{d.month:02d}", []).append((idx, d))

    # Reconstruct exact 84-month C1 active holding months per symbol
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
        policy_name="exp003b3_c1_terminal_audit",
    )
    base_res = build_historical_universe(
        daily_prices_df=daily_prices,
        calendar_dates=tdays,
        security_master_df=security_master,
        config=base_cfg,
        target_months=SELECTION_MONTHS,
    )
    df_base = base_res.membership_df.copy()
    df_base["symbol"] = df_base["symbol"].astype(str).str.strip()
    c1_mask = (
        (df_base["latest_raw_close"] >= 10.0)
        & (df_base["average_turnover_20d"] >= 10_000_000.0)
        & (df_base["window_traded_sessions"] >= 18)
    )
    u_c1 = df_base.loc[c1_mask, ["month", "symbol"]].copy()
    sym_holding_months: dict[str, list[str]] = {}
    for sym, g in u_c1.groupby("symbol", sort=False):
        sym_holding_months[str(sym)] = sorted({_next_month_str(str(m)) for m in g["month"]})

    # Map valid Open > 0 trading dates for all 54 terminated symbols
    target_syms = set(inv["symbol"])
    dp_sub = daily_prices.copy()
    dp_sub["symbol"] = dp_sub["symbol"].astype(str).str.strip()
    dp_sub = dp_sub.loc[dp_sub["symbol"].isin(target_syms)].copy()
    dp_sub["d"] = dp_sub["date"].map(_to_date)
    valid_open_map: dict[str, set[date]] = {}
    for sym, g in dp_sub.groupby("symbol", sort=False):
        ok = g["open"].notna() & (g["open"] > 0)
        valid_open_map[str(sym)] = {d for d in g.loc[ok, "d"] if d is not None}

    out_rows: list[dict[str, Any]] = []
    for r in inv.itertuples(index=False):
        sym = str(r.symbol)
        hms = sym_holding_months.get(sym, [])
        last_hm = str(r.c1_last_holding_month)
        lt = _to_date(r.last_trading_date)
        assert lt is not None
        lt_idx = t_idx_map.get(lt, -1)
        valid_opens = valid_open_map.get(sym, set())

        total_sig = 0
        last_hm_sig = 0
        post_term_sig = 0
        entry_after_lt = 0
        entry_miss_open = 0
        exit_after_lt = {h: 0 for h in HORIZONS}
        exit_miss_open = {h: 0 for h in HORIZONS}
        right_cens = {h: 0 for h in HORIZONS}

        for hm in hms:
            for tidx, td in by_ym.get(hm, []):
                total_sig += 1
                if hm == last_hm:
                    last_hm_sig += 1
                if td > lt:
                    post_term_sig += 1
                    continue

                e_idx = tidx + 1
                if e_idx >= len(tdays):
                    # Right-censored at 2025-12-31
                    pass
                elif tdays[e_idx] > lt:
                    entry_after_lt += 1
                elif tdays[e_idx] not in valid_opens:
                    entry_miss_open += 1

                for h in HORIZONS:
                    x_idx = tidx + 1 + h
                    if x_idx >= len(tdays):
                        right_cens[h] += 1
                    elif tdays[x_idx] > lt:
                        exit_after_lt[h] += 1
                    elif tdays[x_idx] not in valid_opens:
                        exit_miss_open[h] += 1

        # Margin from last holding month's final signal day's H=20 exit to last_trading_date
        last_hm_days = by_ym.get(last_hm, [])
        last_t_idx = last_hm_days[-1][0] if last_hm_days else -1
        last_h20_exit_idx = last_t_idx + 1 + 20 if last_t_idx >= 0 else -1
        margin_after_h20 = (
            lt_idx - last_h20_exit_idx if (lt_idx >= 0 and last_h20_exit_idx >= 0) else -999
        )
        # Trading days between last holding month's end and last_trading_date
        margin_after_hm_end = lt_idx - last_t_idx if (lt_idx >= 0 and last_t_idx >= 0) else -999

        # Was last_trading_date crossed under exact Open-to-Open window?
        crossed_h = {h: bool(post_term_sig > 0 or exit_after_lt[h] > 0) for h in HORIZONS}
        has_temp_miss = bool(entry_miss_open > 0 or any(exit_miss_open[h] > 0 for h in HORIZONS))
        # Newly exposed compared to month-level check?
        old_cross = bool(r.crossed_c1_holding_month)
        newly_exposed_h20 = bool(crossed_h[20] and not old_cross)

        out_rows.append(
            {
                "symbol": sym,
                "name": str(r.name),
                "market": str(r.market),
                "c1_group": str(r.c1_group),
                "active_holding_months": len(hms),
                "c1_last_selection_month": str(r.c1_last_selection_month),
                "c1_last_holding_month": last_hm,
                "last_trading_date": str(lt),
                "delisting_date_pre2026": (
                    "" if pd.isna(r.delisting_date_pre2026) else str(r.delisting_date_pre2026)
                ),
                "old_month_crossed": old_cross,
                "total_signal_days": total_sig,
                "last_hm_signal_days": last_hm_sig,
                "post_termination_signal_days": post_term_sig,
                "entry_after_last_trade_days": entry_after_lt,
                "entry_missing_open_days": entry_miss_open,
                "exit_after_last_trade_h1": exit_after_lt[1],
                "exit_after_last_trade_h5": exit_after_lt[5],
                "exit_after_last_trade_h10": exit_after_lt[10],
                "exit_after_last_trade_h20": exit_after_lt[20],
                "exit_missing_open_h1": exit_miss_open[1],
                "exit_missing_open_h5": exit_miss_open[5],
                "exit_missing_open_h10": exit_miss_open[10],
                "exit_missing_open_h20": exit_miss_open[20],
                "right_censored_2025_h1": right_cens[1],
                "right_censored_2025_h5": right_cens[5],
                "right_censored_2025_h10": right_cens[10],
                "right_censored_2025_h20": right_cens[20],
                "margin_days_after_hm_end": margin_after_hm_end,
                "margin_days_after_h20_exit": margin_after_h20,
                "crossed_calendar_h1": crossed_h[1],
                "crossed_calendar_h5": crossed_h[5],
                "crossed_calendar_h10": crossed_h[10],
                "crossed_calendar_h20": crossed_h[20],
                "newly_exposed_vs_month_check": newly_exposed_h20,
                "has_temp_missing_open_in_window": has_temp_miss,
                "termination_type": str(r.termination_type),
                "successor_symbols": (
                    "" if pd.isna(r.successor_symbols) else str(r.successor_symbols)
                ),
                "successor_coverage_status": str(r.successor_coverage_status),
                "verification_status": str(r.verification_status),
            }
        )

    df_out = pd.DataFrame(out_rows).sort_values("symbol").reset_index(drop=True)
    csv_path = output_dir / "c1_terminal_window_impact.csv"
    df_out.to_csv(csv_path, index=False, encoding="utf-8")

    # Summary diagnostics
    prev_non_cross = df_out.loc[(~df_out["old_month_crossed"])]
    diag = {
        "experiment": "EXP003B.3_C1_TERMINAL_AUDIT",
        "total_terminated_symbols": len(df_out),
        "stage_b_existing_count": int((df_out["c1_group"] == "STAGE_B_EXISTING").sum()),
        "c1_incremental_count": int((df_out["c1_group"] == "C1_INCREMENTAL").sum()),
        "old_month_crossed_total": int(df_out["old_month_crossed"].sum()),
        "old_month_non_crossed_total": int((~df_out["old_month_crossed"]).sum()),
        "calendar_crossed_h1": int(df_out["crossed_calendar_h1"].sum()),
        "calendar_crossed_h5": int(df_out["crossed_calendar_h5"].sum()),
        "calendar_crossed_h10": int(df_out["crossed_calendar_h10"].sum()),
        "calendar_crossed_h20": int(df_out["crossed_calendar_h20"].sum()),
        "newly_exposed_h20_symbols": df_out.loc[
            df_out["newly_exposed_vs_month_check"], "symbol"
        ].tolist(),
        "prev_non_crossed_with_temp_missing_open": prev_non_cross.loc[
            prev_non_cross["has_temp_missing_open_in_window"],
            ["symbol", "name", "entry_missing_open_days", "exit_missing_open_h20"],
        ].to_dict("records"),
        "tightest_margin_prev_non_crossed": prev_non_cross.sort_values("margin_days_after_h20_exit")
        .head(5)[
            [
                "symbol",
                "name",
                "c1_last_holding_month",
                "last_trading_date",
                "margin_days_after_hm_end",
                "margin_days_after_h20_exit",
            ]
        ]
        .to_dict("records"),
        "focus_symbols": df_out.loc[
            df_out["symbol"].isin(["1902", "3698", "4944", "5383", "5820", "4945"])
        ][
            [
                "symbol",
                "name",
                "c1_last_holding_month",
                "last_trading_date",
                "post_termination_signal_days",
                "entry_after_last_trade_days",
                "exit_after_last_trade_h1",
                "exit_after_last_trade_h5",
                "exit_after_last_trade_h10",
                "exit_after_last_trade_h20",
                "margin_days_after_h20_exit",
                "termination_type",
                "successor_symbols",
                "successor_coverage_status",
            ]
        ].to_dict("records"),
        "dynamic_manifest_reconciliation": manifest["dynamic_reconciliation"],
        "extra_untracked_public_successors_found": manifest["terminal_dependency_audit"][
            "extra_untracked_public_successors_found"
        ],
    }
    (output_dir / "terminal_audit_diagnostics.json").write_text(
        json.dumps(diag, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return diag


def main() -> None:
    d = run_terminal_audit()
    print(json.dumps(d, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
