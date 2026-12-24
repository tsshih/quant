"""Unit & regression tests for EXP002A.4 Historical Universe PIT Remediation.

Covers:
- AUDIT-EXP002A2-001 (P1): Consistent UTC nanosecond timestamp comparison across
  datetime64[s/ms/us/ns], UTC, Asia/Taipei, naive (Asia/Taipei), mixed object,
  NaT exclusion, and pre-1970 negative epoch safety.
- AUDIT-EXP002A2-002 (P1): PIT-first revision resolution in sym_ev_index (future
  revisions and future out-of-scope revisions never alter historical listing age,
  eligibility, turnover, ranking, or selection).
- AUDIT-EXP002A2-003 (P2): Mutually exclusive exclusion accounting for both strict
  and alternative liquidity/suspension policies.
- AUDIT-EXP002A2-004 (P3): Dynamic Stage B union row estimation and explicit
  MB/MiB/GB/GiB, measured/estimated, raw/processed/derived, network/disk separation.
- AUDIT-EXP002A2-005 (P3): Same-issuer long-suspension continuity vs ticker-reuse
  protection (name change, predecessor delisting, missing name, gap > 250, TPEx->TWSE).
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

import numpy as np
import pandas as pd
import pytest
from experiments.exp002a_universe.planner import build_acquisition_plan_and_estimate
from experiments.exp002a_universe.universe import (
    HistoricalUniverseConfig,
    _compute_continuous_evidence_sessions_with_diag,
    _series_to_utc_ns,
    _timestamp_to_utc_ns,
    build_historical_universe,
)

from twquant.domain import TAIPEI_TZ


def _business_calendar(start: date, count: int) -> list[date]:
    out: list[date] = []
    cur = start
    while len(out) < count:
        if cur.weekday() < 5:
            out.append(cur)
        cur += timedelta(days=1)
    return out


def _make_price_rows(
    dates: list[date],
    symbol: str,
    *,
    market: str = "TWSE",
    name: str = "測試股",
    close: float = 50.0,
    turnover: float = 100_000_000.0,
    status: str = "TRADING",
    avail_time: time = time(13, 30),
    source: str = "twse_mi_index",
) -> list[dict[str, object]]:
    return [
        {
            "date": d,
            "symbol": symbol,
            "market": market,
            "name": name,
            "open": close,
            "high": close,
            "low": close,
            "close": close,
            "volume": turnover / max(close, 1.0),
            "turnover": turnover,
            "trading_status": status,
            "source": source,
            "available_at": datetime.combine(d, avail_time, tzinfo=TAIPEI_TZ),
        }
        for d in dates
    ]


def _make_sm_row(
    symbol: str,
    *,
    market: str = "TWSE",
    name: str = "測試股",
    security_type: str = "common_stock",
    listing_date: date | None = None,
    delisting_date: date | None = None,
    effective_date: date | None = date(2020, 1, 2),
    available_at: datetime | None = datetime(2020, 1, 2, 8, 0, tzinfo=TAIPEI_TZ),
    source: str = "twse_t187ap03_L",
) -> dict[str, object]:
    return {
        "symbol": symbol,
        "market": market,
        "name": name,
        "security_type": security_type,
        "industry": "半導體業",
        "listing_date": listing_date,
        "delisting_date": delisting_date,
        "effective_date": effective_date,
        "available_at": available_at,
        "source": source,
    }


def _last_month_key(cal: list[date]) -> str:
    d = cal[-1]
    return f"{d.year:04d}-{d.month:02d}"


# =============================================================================
# AUDIT-EXP002A2-001: Timestamp unit consistency & timezone / NaT / pre-1970
# =============================================================================


def test_series_to_utc_ns_units_timezones_nat_and_pre1970() -> None:
    as_of = datetime(2024, 6, 28, 18, 0, tzinfo=TAIPEI_TZ)
    as_of_ns = _timestamp_to_utc_ns(as_of)

    # Exact UTC instant corresponding to 2024-06-28 18:00+08:00 is 2024-06-28 10:00Z
    eq_utc = pd.Timestamp("2024-06-28T10:00:00Z")
    assert _timestamp_to_utc_ns(eq_utc) == as_of_ns

    # Naive local datetime interpreted as Asia/Taipei (NOT UTC!)
    eq_naive = datetime(2024, 6, 28, 18, 0)
    assert _timestamp_to_utc_ns(eq_naive) == as_of_ns

    # Check us, ns, s, ms tz-aware series produce IDENTICAL UTC epoch nanoseconds
    base_ts = [
        pd.Timestamp("2024-06-28T18:00:00+08:00"),
        pd.Timestamp("2024-06-28T18:00:01+08:00"),
        pd.NaT,
        pd.Timestamp("1965-03-15T09:00:00+08:00"),
    ]
    for unit in ("s", "ms", "us", "ns"):
        s_tpe = pd.Series(base_ts).dt.as_unit(unit)
        s_utc = s_tpe.dt.tz_convert("UTC").dt.as_unit(unit)
        ns_t, val_t = _series_to_utc_ns(s_tpe)
        ns_u, val_u = _series_to_utc_ns(s_utc)
        np.testing.assert_array_equal(val_t, np.array([True, True, False, True]))
        np.testing.assert_array_equal(val_u, np.array([True, True, False, True]))
        np.testing.assert_array_equal(ns_t, ns_u)
        assert ns_t[0] == as_of_ns
        assert ns_t[1] == as_of_ns + 1_000_000_000
        assert ns_t[3] < 0  # Pre-1970 negative epoch preserved as VALID!
        assert val_t[3] is np.True_
        assert ns_t[3] <= as_of_ns

    # Mixed object series (UTC, Asia/Taipei, naive Taipei, ISO string, None, NaT)
    mixed = pd.Series(
        [
            datetime(2024, 6, 28, 10, 0, tzinfo=UTC),
            datetime(2024, 6, 28, 18, 0, tzinfo=TAIPEI_TZ),
            datetime(2024, 6, 28, 18, 0),  # naive -> Asia/Taipei
            "2024-06-28T18:00:01+08:00",
            None,
            pd.NaT,
            "not-a-timestamp",
        ],
        dtype=object,
    )
    ns_m, val_m = _series_to_utc_ns(mixed)
    np.testing.assert_array_equal(val_m, np.array([True, True, True, True, False, False, False]))
    assert ns_m[0] == as_of_ns
    assert ns_m[1] == as_of_ns
    assert ns_m[2] == as_of_ns
    assert ns_m[3] == as_of_ns + 1_000_000_000

    # Naive datetime64 series localized to Asia/Taipei
    naive_s = pd.Series(
        pd.to_datetime(["2024-06-28 18:00:00", "2024-06-28 18:00:01", pd.NaT])
    ).dt.as_unit("us")
    ns_n, val_n = _series_to_utc_ns(naive_s)
    np.testing.assert_array_equal(val_n, np.array([True, True, False]))
    assert ns_n[0] == as_of_ns
    assert ns_n[1] == as_of_ns + 1_000_000_000


def test_audit_2a2_001_pit_blocks_us_precision_future_and_nat() -> None:
    cal = _business_calendar(date(2023, 1, 2), 290)
    sel_d = cal[-1]
    mk = _last_month_key(cal)
    px_rows = _make_price_rows(cal, "2330", name="台積電", close=500.0, turnover=2e9)
    sm_df = pd.DataFrame([_make_sm_row("2330", name="台積電", listing_date=date(2000, 1, 1))])
    cfg = HistoricalUniverseConfig(minimum_listing_sessions=252)

    base_df = pd.DataFrame(px_rows)
    base_df["available_at"] = pd.to_datetime(base_df["available_at"]).dt.as_unit("us")
    base_res = build_historical_universe(base_df, cal, sm_df, cfg, target_months=[mk])
    assert base_res.membership_df["symbol"].tolist() == ["2330"]

    # Case 1: Late-arriving revision 1 microsecond AFTER 18:00 cutoff (us precision!)
    late_row = {
        **px_rows[-1],
        "close": 1.0,
        "turnover": 1.0,
        "available_at": datetime(sel_d.year, sel_d.month, sel_d.day, 18, 0, 0, 1, tzinfo=TAIPEI_TZ),
    }
    # Case 2: NaT revision must NEVER bypass PIT guard
    nat_row = {**px_rows[-1], "close": 2.0, "turnover": 2.0, "available_at": pd.NaT}
    # Case 3: Exact equality available_at == as_of IS visible (higher avail_ns wins ties)
    mut_df = pd.concat([base_df, pd.DataFrame([late_row, nat_row])], ignore_index=True)
    mut_df["available_at"] = pd.to_datetime(mut_df["available_at"], utc=True).dt.as_unit("us")

    mut_res = build_historical_universe(mut_df, cal, sm_df, cfg, target_months=[mk])
    pd.testing.assert_frame_equal(base_res.membership_df, mut_res.membership_df)

    # Exact equality == as_of IS visible (verify with higher-authority or same-source newer rev)
    eq_row = {
        **px_rows[-1],
        "close": 510.0,
        "turnover": 2.1e9,
        "available_at": datetime(sel_d.year, sel_d.month, sel_d.day, 18, 0, 0, tzinfo=TAIPEI_TZ),
    }
    eq_df = pd.concat([base_df, pd.DataFrame([eq_row])], ignore_index=True)
    eq_df["available_at"] = pd.to_datetime(eq_df["available_at"], utc=True).dt.as_unit("us")
    eq_res = build_historical_universe(eq_df, cal, sm_df, cfg, target_months=[mk])
    assert eq_res.membership_df["latest_raw_close"].iloc[0] == pytest.approx(510.0)


# =============================================================================
# AUDIT-EXP002A2-002: PIT-first revision resolution in sym_ev_index
# =============================================================================


def test_audit_2a2_002_future_revisions_do_not_corrupt_listing_age_or_selection() -> None:
    cal = _business_calendar(date(2023, 1, 2), 320)
    mk = _last_month_key(cal)
    sel_d = cal[-1]
    future_avail = datetime.combine(sel_d + timedelta(days=10), time(18, 0), tzinfo=TAIPEI_TZ)

    # Board-transfer stock: traded on TPEX for first 250 sessions, then TWSE for last 70 sessions.
    # Official listing_date in master is the TWSE transfer date (only 70 sessions ago).
    tpex_dates = cal[:250]
    twse_dates = cal[250:]
    px_rows = _make_price_rows(tpex_dates, "6446", market="TPEX", name="藥華藥", close=300.0) + (
        _make_price_rows(twse_dates, "6446", market="TWSE", name="藥華藥", close=300.0)
    )
    sm_df = pd.DataFrame(
        [
            _make_sm_row(
                "6446",
                market="TWSE",
                name="藥華藥",
                listing_date=twse_dates[0],
            )
        ]
    )
    cfg = HistoricalUniverseConfig(minimum_listing_sessions=252)

    base_df = pd.DataFrame(px_rows)
    base_res = build_historical_universe(base_df, cal, sm_df, cfg, target_months=[mk])
    assert base_res.membership_df["symbol"].tolist() == ["6446"]
    assert int(base_res.membership_df["listing_sessions_est"].iloc[0]) == 320

    # Inject future revisions on 200 historical TPEX rows AND future out-of-scope EMERGING
    # revisions on 50 historical rows — NONE may affect selection at as_of!
    fut_revs = []
    for row in px_rows[:200]:
        fut_revs.append({**row, "close": 1.0, "turnover": 1.0, "available_at": future_avail})
    for row in px_rows[200:250]:
        fut_revs.append({**row, "market": "EMERGING", "available_at": future_avail})

    mut_tail = pd.concat([base_df, pd.DataFrame(fut_revs)], ignore_index=True)
    mut_head = pd.concat([pd.DataFrame(fut_revs), base_df], ignore_index=True)
    res_tail = build_historical_universe(mut_tail, cal, sm_df, cfg, target_months=[mk])
    res_head = build_historical_universe(mut_head, cal, sm_df, cfg, target_months=[mk])

    pd.testing.assert_frame_equal(base_res.membership_df, res_tail.membership_df)
    pd.testing.assert_frame_equal(base_res.membership_df, res_head.membership_df)


# =============================================================================
# AUDIT-EXP002A2-003: Mutually exclusive accounting (strict & alternative)
# =============================================================================


def test_audit_2a2_003_mutually_exclusive_accounting_strict_and_alternative() -> None:
    cal = _business_calendar(date(2023, 1, 2), 290)
    mk = _last_month_key(cal)
    px_rows: list[dict[str, object]] = []
    sm_rows: list[dict[str, object]] = []

    # 1. Healthy selected stock
    px_rows += _make_price_rows(cal, "2330", name="台積電", close=500.0, turnover=5e8)
    sm_rows.append(_make_sm_row("2330", name="台積電", listing_date=date(2000, 1, 1)))

    # 2. Stock suspended 1 day inside lookback window (strict excludes SUSPENDED_IN_LOOKBACK_WINDOW;
    #    alternative keeps it because traded_days=19 >= 18)
    s_rows = _make_price_rows(cal, "1102", name="亞泥", close=40.0, turnover=2e8)
    s_rows[-5]["trading_status"] = "SUSPENDED"
    s_rows[-5]["turnover"] = 0.0
    px_rows += s_rows
    sm_rows.append(_make_sm_row("1102", name="亞泥", listing_date=date(2000, 1, 1)))

    # 3. Stock suspended 4 days inside window (alt -> INSUFFICIENT_TRADED_SESSIONS)
    s4_rows = _make_price_rows(cal, "1103", name="嘉泥", close=20.0, turnover=2e8)
    for idx in (-3, -4, -5, -6):
        s4_rows[idx]["trading_status"] = "SUSPENDED"
        s4_rows[idx]["turnover"] = 0.0
    px_rows += s4_rows
    sm_rows.append(_make_sm_row("1103", name="嘉泥", listing_date=date(2000, 1, 1)))

    # 4. Stock suspended on selection date
    sel_susp = _make_price_rows(cal, "1104", name="環泥", close=25.0, turnover=2e8)
    sel_susp[-1]["trading_status"] = "SUSPENDED"
    px_rows += sel_susp
    sm_rows.append(_make_sm_row("1104", name="環泥", listing_date=date(2000, 1, 1)))

    # 5. Missing price history inside window (only 15 rows in window)
    px_rows += _make_price_rows(cal[-15:], "1108", name="幸福", close=15.0, turnover=2e8)
    sm_rows.append(_make_sm_row("1108", name="幸福", listing_date=date(2000, 1, 1)))

    # 6. ETF
    px_rows += _make_price_rows(cal, "0050", name="元大台灣50", close=150.0, turnover=2e9)
    sm_rows.append(_make_sm_row("0050", name="元大台灣50", security_type="etf"))

    px_df = pd.DataFrame(px_rows)
    sm_df = pd.DataFrame(sm_rows)

    excl_cols = [
        "selected_constituents",
        "excluded_etfs",
        "excluded_preferred_shares",
        "excluded_non_equity_products",
        "excluded_delisted",
        "excluded_out_of_scope_market",
        "excluded_insufficient_listing_history",
        "excluded_unknown_listing_age",
        "excluded_insufficient_price_history",
        "excluded_suspended_in_window",
        "excluded_suspended_on_selection_date",
        "excluded_insufficient_traded_sessions",
        "excluded_missing_turnover",
        "excluded_price_threshold",
        "excluded_liquidity_threshold",
        "excluded_rank_cutoff",
    ]

    for cfg in (
        HistoricalUniverseConfig(policy_name="strict"),
        HistoricalUniverseConfig.alternative_suspension_policy(),
    ):
        res = build_historical_universe(px_df, cal, sm_df, cfg, target_months=[mk])
        assert res.validation_summary["all_months_mutually_exclusive_accounting"] is True
        cov = res.coverage_summary_df
        assert len(cov) == 1
        assert int(cov[excl_cols].sum(axis=1).iloc[0]) == int(
            cov["total_observed_securities"].iloc[0]
        )
        if cfg.policy_name == "strict":
            assert int(cov["excluded_suspended_in_window"].iloc[0]) == 2
            assert int(cov["excluded_insufficient_price_history"].iloc[0]) == 1
        else:
            assert int(cov["excluded_insufficient_traded_sessions"].iloc[0]) == 1
            assert "1102" in set(res.membership_df["symbol"])


# =============================================================================
# AUDIT-EXP002A2-004: Dynamic Stage B union rows & explicit storage/transfer units
# =============================================================================


def test_audit_2a2_004_dynamic_stage_b_estimate_and_unit_separation() -> None:
    stage_a_summary = {
        "measurement_source": "reconstructed_from_raw_manifest",
        "total_sessions": 2194,
        "warmup_sessions": 492,
        "research_sessions": 1702,
        "daily_price_rows": 4_426_308,
        "raw_uncompressed_bytes": 2_882_000_000,
        "raw_disk_bytes": 665_460_472,
        "processed_daily_parquet_bytes": 99_766_989,
    }
    _, est = build_acquisition_plan_and_estimate(
        universe_size=200,
        actual_constituent_union_size=123,
        strict_union_size=120,
        alternative_union_size=122,
        actual_stage_a_summary=stage_a_summary,
        actual_union_stage_a_rows=234_567,
        actual_union_symbol_count_with_benchmark=124,
    )
    ext = est["extrapolated_stage_b_and_horizon_estimates"]
    exp_obs = ext["expected_observations"]
    assert exp_obs["stage_b_union_total_return_rows"] == 234_567
    assert (
        exp_obs["stage_b_union_total_return_rows_source"] == "measured_stage_a_union_daily_prices"
    )
    assert exp_obs["stage_b_union_symbol_count_with_benchmark"] == 124

    bd = ext["storage_and_transfer_breakdown"]
    assert "unit_definitions" in bd
    raw_u = bd["stage_a_raw_uncompressed_payload"]
    assert raw_u["classification"] == "measured"
    assert raw_u["layer"] == "raw"
    assert "network_transfer" in raw_u["kind"]
    assert raw_u["mb_decimal"] == pytest.approx(2882.0, abs=0.01)
    assert raw_u["mib_binary"] == pytest.approx(2_882_000_000 / (1024**2), abs=0.01)
    assert raw_u["gb_decimal"] == pytest.approx(2.882, abs=0.001)
    assert raw_u["gib_binary"] == pytest.approx(2_882_000_000 / (1024**3), abs=0.001)

    raw_gz = bd["stage_a_raw_gzip_disk"]
    assert raw_gz["classification"] == "measured"
    assert raw_gz["kind"] == "disk_usage"
    assert raw_gz["mb_decimal"] == pytest.approx(665.46, abs=0.01)
    assert raw_gz["mib_binary"] == pytest.approx(665_460_472 / (1024**2), abs=0.01)

    tri_est = bd["stage_b_derived_tri_parquet_disk_est"]
    assert tri_est["classification"] == "estimated"
    assert tri_est["layer"] == "derived"


# =============================================================================
# AUDIT-EXP002A2-005: Same-issuer long suspension vs ticker-reuse protection
# =============================================================================


def test_audit_2a2_005_long_halt_vs_ticker_reuse_continuity() -> None:
    # 1. Same issuer long suspension: 120-session gap with IDENTICAL non-empty name
    pos_long_halt = np.concatenate([np.arange(0, 200), np.arange(320, 420)])
    names_same = np.array(["同公司"] * len(pos_long_halt))
    cnt, first_p, had_brk, bridged = _compute_continuous_evidence_sessions_with_diag(
        pos_long_halt,
        sel_pos_exclusive=420,
        min_allowed_cal_pos=0,
        max_gap_sessions=60,
        names=names_same,
        same_issuer_max_halt_gap_sessions=250,
    )
    assert cnt == 300
    assert first_p == 0
    assert had_brk is False
    assert bridged is True

    # 2. Same symbol, DIFFERENT issuer across 120-session gap (e.g. 凱柏實業 -> 天方能源)
    names_diff = np.array(["凱柏實業"] * 200 + ["天方能源"] * 100)
    cnt2, first_p2, had_brk2, bridged2 = _compute_continuous_evidence_sessions_with_diag(
        pos_long_halt,
        sel_pos_exclusive=420,
        min_allowed_cal_pos=0,
        max_gap_sessions=60,
        names=names_diff,
        same_issuer_max_halt_gap_sessions=250,
    )
    assert cnt2 == 100
    assert first_p2 == 320
    assert had_brk2 is True
    assert bridged2 is False

    # 3. Missing/empty name at gap boundary -> conservative break
    names_missing = np.array(["同公司"] * 199 + [""] + ["同公司"] * 100)
    cnt3, first_p3, had_brk3, bridged3 = _compute_continuous_evidence_sessions_with_diag(
        pos_long_halt,
        sel_pos_exclusive=420,
        min_allowed_cal_pos=0,
        max_gap_sessions=60,
        names=names_missing,
        same_issuer_max_halt_gap_sessions=250,
    )
    assert cnt3 == 100
    assert first_p3 == 320
    assert had_brk3 is True
    assert bridged3 is False

    # 4. Gap exceeding same_issuer_max_halt_gap_sessions (260 > 250) -> conservative break
    pos_too_long = np.concatenate([np.arange(0, 200), np.arange(460, 560)])
    cnt4, first_p4, had_brk4, bridged4 = _compute_continuous_evidence_sessions_with_diag(
        pos_too_long,
        sel_pos_exclusive=560,
        min_allowed_cal_pos=0,
        max_gap_sessions=60,
        names=np.array(["同公司"] * len(pos_too_long)),
        same_issuer_max_halt_gap_sessions=250,
    )
    assert cnt4 == 100
    assert first_p4 == 460
    assert had_brk4 is True
    assert bridged4 is False

    # 5. End-to-end: predecessor delisting_date hard-cuts even with identical name
    cal = _business_calendar(date(2022, 1, 3), 450)
    mk = _last_month_key(cal)
    pre_dates = cal[:200]
    post_dates = cal[320:]
    px_rows = _make_price_rows(pre_dates, "3073", name="舊發行人", close=20.0) + _make_price_rows(
        post_dates, "3073", name="新發行人", close=30.0
    )
    # Same-name predecessor with explicit official delisting_date must ALSO hard-cut
    px_rows_same_nm = _make_price_rows(pre_dates, "2432", name="某公司", close=20.0) + (
        _make_price_rows(post_dates, "2432", name="某公司", close=30.0)
    )
    # Same-issuer long halt with NO delisting_date and SAME name -> KNOWN_ELIGIBLE + bridged tag
    px_rows_halt = _make_price_rows(pre_dates, "4712", name="南璋", close=20.0) + _make_price_rows(
        post_dates, "4712", name="南璋", close=20.0
    )
    # Missing-IPO TPEx -> TWSE board transfer remains continuous
    px_rows_xfer = _make_price_rows(
        cal[:300], "6472", market="TPEX", name="保瑞", close=100.0
    ) + _make_price_rows(cal[300:], "6472", market="TWSE", name="保瑞", close=100.0)

    sm_df = pd.DataFrame(
        [
            _make_sm_row(
                "2432",
                name="某公司",
                listing_date=cal[0],
                delisting_date=pre_dates[-1],
                effective_date=pre_dates[-1],
                available_at=datetime.combine(pre_dates[-1], time(18, 0), tzinfo=TAIPEI_TZ),
            ),
            _make_sm_row(
                "2432",
                name="某公司",
                listing_date=post_dates[0],
                delisting_date=None,
                effective_date=post_dates[0],
                available_at=datetime.combine(post_dates[0], time(18, 0), tzinfo=TAIPEI_TZ),
            ),
            _make_sm_row("6472", market="TWSE", name="保瑞", listing_date=cal[300]),
        ]
    )
    px_all = pd.DataFrame(px_rows + px_rows_same_nm + px_rows_halt + px_rows_xfer)
    cfg = HistoricalUniverseConfig(minimum_listing_sessions=252)
    res = build_historical_universe(px_all, cal, sm_df, cfg, target_months=[mk])

    rk = res.rankings_df.set_index("symbol")
    ex = res.exclusions_df.set_index("symbol")

    assert "4712" in rk.index
    assert "LONG_HALT_BRIDGED" in str(rk.loc["4712", "listing_age_provenance"])
    assert "6472" in rk.index
    assert int(rk.loc["6472", "listing_sessions_est"]) == 450
    assert ex.loc["3073", "exclusion_reason"] == "UNKNOWN_LISTING_AGE"
    assert "CONTINUITY_BREAK_UNCERTAIN_IDENTITY" in str(ex.loc["3073", "detail"])
    assert ex.loc["2432", "exclusion_reason"] == "INSUFFICIENT_LISTING_HISTORY"
