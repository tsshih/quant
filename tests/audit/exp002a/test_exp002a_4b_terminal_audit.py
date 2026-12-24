"""EXP002A.4B independent audit verification tests for historical terminations and terminal returns.

Strictly read-only with respect to production code, Stage A data, and EXP002A.2/4 universe outputs.
Verifies:
1. Completeness & schema invariants of ``docs/audit/historical_termination_evidence.csv`` (24 syms).
2. Exact reconciliation of in-period ``last_trading_date`` and ``last_trading_close_twd`` against
   Stage A ``daily_prices.parquet`` and official TWSE ``security_master.parquet`` delisting dates.
3. Strict 2026 holdout isolation (no 2026 prices ingested; 4 holdout symbols tagged
   ``OUTSIDE_RESEARCH_PERIOD``).
4. TERMINAL-001: Exact independent recomputation of ``docs/audit/terminal_event_impact.csv``
   under the official EXP001C open-to-open contract (signal T close -> entry T+1 open ->
   exit T+1+H open) with 7-state classification across both strict and alternative universes.
5. TERMINAL-001: Golden Decimal open-to-open terminal-return contract verification for
   ``2448`` (2020-12) and ``2888`` (2025-07), proving ``2887I`` is P1 required in Stage B.
6. TERMINAL-002: Versioned ``docs/audit/terminal_event_revisions.csv`` PIT visibility switching
   (e.g., 2888 before/after 2024-09-11T20:00:00+08:00, 2809/5820/5317 adjustments, 2026 mask).
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pandas as pd
import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
EVIDENCE_CSV = REPO_ROOT / "docs" / "audit" / "historical_termination_evidence.csv"
REVISIONS_CSV = REPO_ROOT / "docs" / "audit" / "terminal_event_revisions.csv"
IMPACT_CSV = REPO_ROOT / "docs" / "audit" / "terminal_event_impact.csv"
DATA_DIR = REPO_ROOT / "data" / "exp002a_historical" / "processed"
OUT_DIR = REPO_ROOT / "outputs" / "exp002a_2_historical"

EXPECTED_24_SYMBOLS = {
    "1589",
    "1701",
    "2314",
    "2358",
    "2448",
    "2456",
    "2809",
    "2823",
    "2888",
    "3202",
    "3454",
    "4803",
    "4947",
    "5264",
    "5317",
    "5349",
    "5820",
    "6238",
    "6251",
    "6288",
    "6452",
    "6457",
    "6806",
    "8406",
}
EXPECTED_TPEX_9 = {"3202", "4803", "4947", "5317", "5349", "5820", "6238", "6457", "8406"}
EXPECTED_HOLDOUT_4 = {"1589", "2314", "3454", "6806"}
VALID_STATUSES = {"VERIFIED", "PARTIALLY_VERIFIED", "UNVERIFIED", "OUTSIDE_RESEARCH_PERIOD"}


@pytest.fixture(scope="module")
def stage_a_artifacts():
    px = pd.read_parquet(DATA_DIR / "daily_prices.parquet")
    px["date"] = pd.to_datetime(px["date"])
    cal = pd.read_parquet(DATA_DIR / "trading_calendar.parquet")
    cal["date"] = pd.to_datetime(cal["date"])
    sm = pd.read_parquet(DATA_DIR / "security_master.parquet")
    union = pd.read_csv(OUT_DIR / "historical_constituent_union.csv", dtype={"symbol": str})
    mu_strict = pd.read_parquet(OUT_DIR / "monthly_universe_strict.parquet")
    mu_alt = pd.read_parquet(OUT_DIR / "monthly_universe_alternative.parquet")
    return {
        "px": px,
        "cal": cal,
        "sm": sm,
        "union": union,
        "mu_strict": mu_strict,
        "mu_alt": mu_alt,
    }


def _resolve_visible_revision(rev_df: pd.DataFrame, symbol: str, as_of_iso: str) -> dict | None:
    """Pure PIT revision resolver: max revision with available_at <= as_of."""
    as_of_utc = pd.Timestamp(as_of_iso).tz_convert("UTC")
    sub = rev_df[rev_df["symbol"] == symbol].copy()
    sub["_avail_utc"] = pd.to_datetime(sub["available_at"], utc=True)
    vis = sub[sub["_avail_utc"] <= as_of_utc].sort_values("revision")
    if vis.empty:
        return None
    return vis.iloc[-1].to_dict()


def test_evidence_csv_completeness_schema_and_holdout_isolation(stage_a_artifacts):
    assert EVIDENCE_CSV.exists(), f"Missing {EVIDENCE_CSV}"
    ev = pd.read_csv(EVIDENCE_CSV, dtype=str, keep_default_na=False)

    required_cols = {
        "symbol",
        "historical_issuer_identity",
        "market",
        "period_classification",
        "last_trading_date",
        "last_trading_close_twd",
        "suspension_date",
        "delisting_date",
        "announcement_date",
        "information_available_at",
        "termination_reason",
        "successor_symbol",
        "share_exchange_ratio",
        "cash_consideration_twd",
        "settlement_date",
        "official_source_url",
        "verification_status",
    }
    assert required_cols.issubset(set(ev.columns))
    assert len(ev) == 24
    assert set(ev["symbol"]) == EXPECTED_24_SYMBOLS
    assert set(ev.loc[ev["market"] == "TPEX", "symbol"]) == EXPECTED_TPEX_9
    assert set(ev["verification_status"]).issubset(VALID_STATUSES)

    holdout = ev[ev["verification_status"] == "OUTSIDE_RESEARCH_PERIOD"]
    assert set(holdout["symbol"]) == EXPECTED_HOLDOUT_4
    assert (holdout["last_trading_close_twd"] == "UNKNOWN").all()
    assert (holdout["delisting_date"] >= "2026-01-01").all()

    for _, row in ev.iterrows():
        url = row["official_source_url"]
        assert ("twse.com.tw" in url) or ("tpex.org.tw" in url), (
            f"{row['symbol']} lacks official URL"
        )
        assert row["historical_issuer_identity"].strip() != ""
        assert row["information_available_at"].endswith("+08:00")

    for distressed in ("2358", "6452", "3202", "4803"):
        r = ev[ev["symbol"] == distressed].iloc[0]
        assert r["cash_consideration_twd"] == "UNKNOWN"
        assert r["settlement_date"] == "UNKNOWN"
        assert r["successor_symbol"] == "NONE"


def test_evidence_reconciles_with_stage_a_prices_and_security_master(stage_a_artifacts):
    ev = pd.read_csv(EVIDENCE_CSV, dtype=str, keep_default_na=False)
    px = stage_a_artifacts["px"]
    union = stage_a_artifacts["union"]
    cal = stage_a_artifacts["cal"]

    max_cal = cal["date"].max()
    assert max_cal == pd.Timestamp("2025-12-31")
    u_syms = set(union.loc[~union["is_benchmark"], "symbol"])
    px_u = px[px["symbol"].isin(u_syms) & px["close"].notna() & (px["close"] > 0)]
    last_px = px_u.sort_values("date").groupby("symbol").tail(1).set_index("symbol")

    detected = set()
    for _, u in union[~union["is_benchmark"]].iterrows():
        sym = u["symbol"]
        has_dl = (
            pd.notna(u["delisting_date_in_master"])
            and str(u["delisting_date_in_master"]).strip() != ""
        )
        if has_dl or last_px.loc[sym, "date"] < max_cal:
            detected.add(sym)
    assert detected == EXPECTED_24_SYMBOLS

    for _, row in ev.iterrows():
        sym = row["symbol"]
        u_row = union[union["symbol"] == sym].iloc[0]
        if row["market"] == "TWSE":
            assert str(u_row["delisting_date_in_master"]) == row["delisting_date"]
        if row["period_classification"] == "IN_RESEARCH_PERIOD":
            act_date = last_px.loc[sym, "date"].strftime("%Y-%m-%d")
            act_close = f"{last_px.loc[sym, 'close']:.2f}"
            assert row["last_trading_date"] == act_date, f"{sym} last_trading_date mismatch"
            assert row["last_trading_close_twd"] == act_close, f"{sym} last_close mismatch"
            assert row["last_trading_date"] < row["suspension_date"] < row["delisting_date"]


def test_terminal_event_impact_csv_open_to_open_independent_recomputation(stage_a_artifacts):
    """TERMINAL-001: Verify exact open-to-open (T+1 open -> T+1+H open) 7-state impact counts."""
    assert IMPACT_CSV.exists(), f"Missing {IMPACT_CSV}"
    imp = pd.read_csv(IMPACT_CSV, dtype={"symbol": str}, keep_default_na=False)
    assert len(imp) == 48
    assert (imp["return_contract"] == "EXP001C_OPEN_TO_OPEN_T1_TO_T1H").all()

    px = stage_a_artifacts["px"]
    cal_dates = stage_a_artifacts["cal"]["date"].sort_values().reset_index(drop=True)
    date_to_idx = {d: i for i, d in enumerate(cal_dates)}
    last_open_map = (
        px[px["symbol"].isin(EXPECTED_24_SYMBOLS) & px["open"].notna() & (px["open"] > 0)]
        .groupby("symbol")["date"]
        .max()
        .to_dict()
    )

    for policy, mu in [
        ("strict", stage_a_artifacts["mu_strict"]),
        ("alternative", stage_a_artifacts["mu_alt"]),
    ]:
        mu = mu.copy()
        mu["effective_start_date"] = pd.to_datetime(mu["effective_start_date"])
        mu["effective_end_date"] = pd.to_datetime(mu["effective_end_date"])
        mu["selection_date"] = pd.to_datetime(mu["selection_date"])
        month_dates = {
            hm: cal_dates[
                (cal_dates >= grp["effective_start_date"].iloc[0])
                & (cal_dates <= grp["effective_end_date"].iloc[0])
            ].tolist()
            for hm, grp in mu.groupby("holding_month")
        }

        sub_imp = imp[imp["policy"] == policy].set_index("symbol")
        assert set(sub_imp.index) == EXPECTED_24_SYMBOLS

        # Aggregate EXP001C open-to-open invariants
        assert int(sub_imp["mid_month_terminated_months"].sum()) == 2
        assert int(sub_imp["post_termination_missing_slots"].sum()) == 20
        assert int(sub_imp["affected_obs_o2o_fwd_1d"].sum()) == 4
        assert int(sub_imp["affected_obs_o2o_fwd_5d"].sum()) == 12
        assert int(sub_imp["affected_obs_o2o_fwd_10d"].sum()) == 22
        assert int(sub_imp["affected_obs_o2o_fwd_20d"].sum()) == 42
        assert int(sub_imp["all_horizons_entry_unavailable_on_last_trade"].sum()) == 8
        assert int(sub_imp["all_horizons_entry_unavailable_post_term"].sum()) == 80
        assert int(sub_imp["all_horizons_exit_settlement_pending"].sum()) == 44
        assert int(sub_imp["all_horizons_exit_settlement_completed"].sum()) == 28
        assert int(sub_imp["all_horizons_exit_successor_missing_in_stage_b_962"].sum()) == 14
        assert int(sub_imp["all_horizons_exit_unresolved_terminal"].sum()) == 0
        assert int(sub_imp["all_horizons_exit_right_censored"].sum()) == 0
        assert int(sub_imp["unknown_settlement_exposure_slots"].sum()) == 0
        assert int(sub_imp["unknown_settlement_exposure_o2o_fwd20"].sum()) == 0

        # Per-symbol exact open-to-open verification
        for sym in EXPECTED_24_SYMBOLS:
            sel = mu[mu["symbol"] == sym]
            lt = last_open_map[sym]
            lt_idx = date_to_idx[lt]
            is_holdout = sym in EXPECTED_HOLDOUT_4
            all_slots = [d for hm in sel["holding_month"] for d in month_dates[hm]]
            miss_slots = [d for d in all_slots if d > lt]
            obs_slots = [d for d in all_slots if d <= lt]
            r = sub_imp.loc[sym]

            assert int(r["selected_holding_months"]) == len(sel)
            assert int(r["selected_security_date_slots"]) == len(all_slots)
            assert int(r["post_termination_missing_slots"]) == len(miss_slots)
            for h in (1, 5, 10, 20):
                exp_o2o = (
                    0
                    if is_holdout
                    else sum(
                        1
                        for d in obs_slots
                        if (date_to_idx[d] + 1 > lt_idx) or (date_to_idx[d] + 1 + h > lt_idx)
                    )
                )
                assert int(r[f"affected_obs_o2o_fwd_{h}d"]) == exp_o2o, (
                    f"{policy}/{sym}/+{h}D open-to-open mismatch"
                )


def test_case_studies_2448_and_2888_golden_open_to_open_decimal_returns(stage_a_artifacts):
    """TERMINAL-001: Verify exact open-to-open Decimal benchmarks for 2448 & 2888."""
    px = stage_a_artifacts["px"].set_index(["symbol", "date"])

    def dec_open(sym: str, dt: str) -> Decimal:
        val = px.loc[(sym, pd.Timestamp(dt)), "open"]
        return Decimal(f"{val:.2f}")

    # --- 2448 晶電 -> 0.5 * 3714 富采 (Signal T=2020-11-30 -> Entry 2020-12-01 open) ---
    o_2448_entry = dec_open("2448", "2020-12-01")
    o_3714_d0 = dec_open("3714", "2021-01-06")  # limit-up locked day 1
    o_3714_d1 = dec_open("3714", "2021-01-07")  # first unlocked day
    assert o_2448_entry == Decimal("38.20")
    assert o_3714_d0 == Decimal("91.00")
    assert o_3714_d1 == Decimal("91.20")

    r3714_d0 = px.loc[("3714", pd.Timestamp("2021-01-06"))]
    assert r3714_d0["open"] == r3714_d0["high"] == r3714_d0["low"] == r3714_d0["close"] == 91.0

    # Daily signal T=2020-12-07 -> entry 2020-12-08 open (41.75) -> +20D exit 2021-01-06 open
    o_2448_1208 = dec_open("2448", "2020-12-08")
    ret_2448_settled_d0 = (Decimal("0.5") * o_3714_d0) / o_2448_1208 - Decimal("1")
    assert abs(ret_2448_settled_d0 - Decimal("0.08982036")) < Decimal("1e-7")

    # Daily signal T=2020-12-08 -> entry 2020-12-09 open (43.45) -> +20D exit 2021-01-07 open
    o_2448_1209 = dec_open("2448", "2020-12-09")
    ret_2448_settled_d1 = (Decimal("0.5") * o_3714_d1) / o_2448_1209 - Decimal("1")
    assert abs(ret_2448_settled_d1 - Decimal("0.04948216")) < Decimal("1e-7")

    # --- 2888 新光金 -> 0.6720 * 2887 + 0.175 * 2887I (T=2025-06-30 -> Entry 2025-07-01 open) ---
    o_2888_entry = dec_open("2888", "2025-07-01")
    assert o_2888_entry == Decimal("11.50")

    r_com = Decimal("0.6720")
    r_pref = Decimal("0.175")

    # Confirm 2887I day-1 (2025-07-24) was limit-down locked (O==H==L==C==9.00)
    r2887i_d0 = px.loc[("2887I", pd.Timestamp("2025-07-24"))]
    assert r2887i_d0["open"] == r2887i_d0["high"] == r2887i_d0["low"] == r2887i_d0["close"] == 9.0

    # Selection-date +20D open-to-open: entry 2025-07-01 open -> exit 2025-07-29 open (unlocked!)
    val_o_0729 = r_com * dec_open("2887", "2025-07-29") + r_pref * dec_open("2887I", "2025-07-29")
    ret_o_0729 = val_o_0729 / o_2888_entry - Decimal("1")
    assert val_o_0729 == Decimal("12.61015")
    assert abs(ret_o_0729 - Decimal("0.09653478")) < Decimal("1e-7")

    # Full-month open-to-open: entry 2025-07-01 open -> next month 1st day 2025-08-01 open
    val_o_0801 = r_com * dec_open("2887", "2025-08-01") + r_pref * dec_open("2887I", "2025-08-01")
    ret_o_0801 = val_o_0801 / o_2888_entry - Decimal("1")
    assert val_o_0801 == Decimal("12.45090")
    assert abs(ret_o_0801 - Decimal("0.08268696")) < Decimal("1e-7")

    # Omitting 2887I preferred leg flips sign negative (proves 2887I is P1 required in Stage B)
    wrong_common_only = (r_com * dec_open("2887", "2025-07-29")) / o_2888_entry - Decimal("1")
    assert wrong_common_only < Decimal("0")


def test_terminal_event_revisions_pit_visibility_and_2888_switching():
    """TERMINAL-002: Verify versioned PIT switching & non-leakage across all 24 symbols."""
    assert REVISIONS_CSV.exists(), f"Missing {REVISIONS_CSV}"
    rev = pd.read_csv(REVISIONS_CSV, dtype=str, keep_default_na=False)
    rev["revision"] = rev["revision"].astype(int)

    required_cols = {
        "event_id",
        "symbol",
        "revision",
        "announcement_at",
        "available_at",
        "effective_date",
        "settlement_date",
        "successor_legs",
        "exchange_ratios",
        "verification_status",
        "official_source",
    }
    assert required_cols.issubset(set(rev.columns))
    assert set(rev["symbol"]) == EXPECTED_24_SYMBOLS

    # Monotonic revision numbers and monotonic available_at per event_id
    for eid, grp in rev.groupby("event_id"):
        g = grp.sort_values("revision")
        assert g["revision"].tolist() == list(range(1, len(g) + 1)), f"{eid} non-contiguous revs"
        ts = pd.to_datetime(g["available_at"], utc=True).tolist()
        assert ts == sorted(ts), f"{eid} available_at not monotonic"

    # --- 2888 新光金 exact PIT version switching ---
    # Before 2024-08-22 end-of-day: invisible
    assert _resolve_visible_revision(rev, "2888", "2024-08-22T18:00:00+08:00") is None

    # On 2024-08-23 and right before 2024-09-11 20:00: ONLY Rev 1 (0.6022, NO 2887I!)
    for ts_iso in ("2024-08-23T09:00:00+08:00", "2024-09-11T19:59:59+08:00"):
        r1 = _resolve_visible_revision(rev, "2888", ts_iso)
        assert r1 is not None and r1["revision"] == 1
        assert r1["successor_legs"] == "2887:COMMON_STOCK"
        assert r1["exchange_ratios"] == "0.6022"
        assert "2887I" not in r1["successor_legs"]

    # At exact 2024-09-11 20:00+08:00: switches to Rev 2 (0.6720 + 0.175*2887I, eff UNKNOWN)
    r2 = _resolve_visible_revision(rev, "2888", "2024-09-11T20:00:00+08:00")
    assert r2 is not None and r2["revision"] == 2
    assert r2["successor_legs"] == "2887:COMMON_STOCK;2887I:PREFERRED_STOCK"
    assert r2["exchange_ratios"] == "0.6720;0.175"
    assert r2["effective_date"] == "UNKNOWN"

    # After 2025-06-27 TWSE official notice: switches to Rev 3 (schedule fixed)
    r3 = _resolve_visible_revision(rev, "2888", "2025-06-28T09:00:00+08:00")
    assert r3 is not None and r3["revision"] == 3
    assert r3["last_trading_date"] == "2025-07-11"
    assert r3["effective_date"] == "2025-07-24"

    # --- Other 3 symbols with material consideration revisions ---
    # 2809 京城銀: 1.15 before 2025-07-25 -> 1.2375 after
    assert (
        _resolve_visible_revision(rev, "2809", "2025-01-15T18:00:00+08:00")["exchange_ratios"]
        == "1.15;26.75"
    )
    assert (
        _resolve_visible_revision(rev, "2809", "2025-07-26T09:00:00+08:00")["exchange_ratios"]
        == "1.2375;26.75"
    )

    # 5820 日盛金: 12.41 before 2022-06-17 -> 11.71 after
    assert (
        _resolve_visible_revision(rev, "5820", "2022-01-15T18:00:00+08:00")[
            "cash_consideration_twd"
        ]
        == "12.41"
    )
    assert (
        _resolve_visible_revision(rev, "5820", "2022-06-18T09:00:00+08:00")[
            "cash_consideration_twd"
        ]
        == "11.71"
    )

    # 5317 凱美: 1.165 before 2019-08-17 -> 1.1541 after
    assert (
        _resolve_visible_revision(rev, "5317", "2019-05-01T18:00:00+08:00")["exchange_ratios"]
        == "1.165"
    )
    assert (
        _resolve_visible_revision(rev, "5317", "2019-08-18T09:00:00+08:00")["exchange_ratios"]
        == "1.1541"
    )

    # --- 2026 Holdout isolation at 2025-12-31T23:59:59+08:00 ---
    for sym in ("1589", "2314", "6806"):
        assert _resolve_visible_revision(rev, sym, "2025-12-31T23:59:59+08:00") is None
    # 3454 Rev 1 announced 2025-12-01T20:30+08:00 (visible), Rev 2 2026-02-23 (invisible)
    r3454 = _resolve_visible_revision(rev, "3454", "2025-12-31T23:59:59+08:00")
    assert r3454 is not None and r3454["revision"] == 1 and r3454["last_trading_date"] == "UNKNOWN"
