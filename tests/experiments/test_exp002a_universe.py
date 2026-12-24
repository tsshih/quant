"""Independent regression tests for EXP002A Historical Universe Construction & Pilot."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
from experiments.exp002a_universe.market_wide import (
    classify_security_type_strict,
    parse_official_security_master_payloads,
    parse_tpex_daily_quotes_payload,
    parse_twse_mi_index_payload,
)
from experiments.exp002a_universe.run import (
    Exp002AConfig,
    Exp002ADataConfig,
    Exp002APilotConfig,
    run_exp002a,
)
from experiments.exp002a_universe.universe import (
    HistoricalUniverseConfig,
    build_historical_universe,
    compute_monthly_selection_schedule,
)

from twquant.data.schemas import TradingStatus
from twquant.domain import MARKET_CLOSE_TIME, TAIPEI_TZ


def _make_weekdays(start: date, count: int, holidays: set[date] | None = None) -> list[date]:
    hols = holidays or set()
    out: list[date] = []
    cur = start
    while len(out) < count:
        if cur.weekday() < 5 and cur not in hols:
            out.append(cur)
        cur += timedelta(days=1)
    return out


def _make_price_rows(
    dates: list[date],
    symbol: str,
    *,
    market: str = "TWSE",
    close: float = 100.0,
    turnover: float = 100_000_000.0,
    volume: float = 1_000_000.0,
    status: str = TradingStatus.TRADING.value,
    name: str | None = None,
) -> list[dict[str, object]]:
    return [
        {
            "date": d,
            "symbol": symbol,
            "name": name or f"Stock {symbol}",
            "market": market,
            "open": close,
            "high": close,
            "low": close,
            "close": close,
            "volume": volume,
            "turnover": turnover,
            "trading_status": status,
            "available_at": datetime.combine(d, MARKET_CLOSE_TIME, tzinfo=TAIPEI_TZ),
        }
        for d in dates
    ]


def _make_sm_row(
    symbol: str,
    *,
    market: str = "TWSE",
    security_type: str = "common_stock",
    listing_date: date | None = date(2020, 1, 2),
    delisting_date: date | None = None,
    effective_date: date = date(2020, 1, 2),
    industry: str = "半導體業",
    name: str | None = None,
) -> dict[str, object]:
    return {
        "symbol": symbol,
        "name": name or f"Stock {symbol}",
        "market": market,
        "security_type": security_type,
        "industry": industry,
        "listing_date": listing_date,
        "delisting_date": delisting_date,
        "effective_date": effective_date,
        "available_at": datetime.combine(effective_date, datetime.min.time(), tzinfo=TAIPEI_TZ),
        "source": "synthetic",
    }


def test_monthly_selection_schedule_and_next_session_eligibility() -> None:
    """Selection date is the last exchange session of each month; effective next session."""
    # Make June 28 a holiday so June 27 becomes the last trading session of 2024-06
    cal = _make_weekdays(date(2024, 5, 1), 50, holidays={date(2024, 6, 28)})
    periods = compute_monthly_selection_schedule(cal, target_months=["2024-06"])
    assert len(periods) == 1
    p = periods[0]
    assert p.month_key == "2024-06"
    assert p.selection_date == date(2024, 6, 27)
    assert p.effective_start_date == date(2024, 7, 1)
    assert p.as_of == datetime(2024, 6, 27, 18, 0, tzinfo=TAIPEI_TZ)


def test_ipo_delisting_ticker_reuse_and_future_mutation_isolation() -> None:
    """Verify 252-session IPO boundary, PIT delisting masking, ticker reuse, and zero leakage."""
    cal = _make_weekdays(date(2023, 5, 1), 310)
    periods = compute_monthly_selection_schedule(cal, target_months=["2024-06"])
    sel_date = periods[0].selection_date
    sel_idx = cal.index(sel_date)
    win20 = cal[sel_idx - 19 : sel_idx + 1]
    future_dates = cal[sel_idx + 1 : sel_idx + 6]

    # Exact IPO boundary: 252 sessions vs 251 sessions
    ipo_252 = cal[sel_idx - 251]  # inclusive count = 252
    ipo_251 = cal[sel_idx - 250]  # inclusive count = 251

    rows: list[dict[str, object]] = []
    # 1001: exactly 252 sessions -> ELIGIBLE
    rows += _make_price_rows(win20 + future_dates, "1001", close=50.0, turnover=200_000_000.0)
    # 1002: 251 sessions -> INSUFFICIENT_LISTING_HISTORY
    rows += _make_price_rows(win20 + future_dates, "1002", close=50.0, turnover=300_000_000.0)
    # 1003: delisted AFTER sel_date (future delisting!) -> MUST remain ELIGIBLE at sel_date
    rows += _make_price_rows(win20 + future_dates, "1003", close=40.0, turnover=150_000_000.0)
    # 1004: delisted ON sel_date -> EXCLUDED_DELISTED
    rows += _make_price_rows(win20, "1004", close=40.0, turnover=180_000_000.0)
    # 0050: ETF -> EXCLUDED_ETF; 2881A: preferred -> EXCLUDED_PREFERRED_SHARE
    rows += _make_price_rows(win20, "0050", close=180.0, turnover=900_000_000.0, name="元大台灣50")
    rows += _make_price_rows(win20, "2881A", close=60.0, turnover=900_000_000.0, name="富邦特")
    # 1005: missing official IPO date, only 20 observed sessions -> UNKNOWN_LISTING_AGE
    rows += _make_price_rows(win20, "1005", close=30.0, turnover=250_000_000.0)
    # 1006: missing official IPO date, BUT 260 observed sessions in tape -> KNOWN_ELIGIBLE!
    rows += _make_price_rows(
        cal[sel_idx - 259 : sel_idx + 1], "1006", close=30.0, turnover=120_000_000.0
    )

    sm = pd.DataFrame(
        [
            _make_sm_row("1001", listing_date=ipo_252, effective_date=ipo_252),
            _make_sm_row("1002", listing_date=ipo_251, effective_date=ipo_251),
            _make_sm_row(
                "1003",
                listing_date=cal[0],
                delisting_date=future_dates[1],
                effective_date=cal[0],
            ),
            _make_sm_row(
                "1004", listing_date=cal[0], delisting_date=sel_date, effective_date=cal[0]
            ),
            _make_sm_row("0050", security_type="etf", listing_date=cal[0], effective_date=cal[0]),
            _make_sm_row(
                "2881A", security_type="preferred_stock", listing_date=cal[0], effective_date=cal[0]
            ),
            _make_sm_row("1005", listing_date=None, effective_date=cal[0]),
            _make_sm_row("1006", listing_date=None, effective_date=cal[0]),
        ]
    )
    px = pd.DataFrame(rows)
    cfg = HistoricalUniverseConfig(universe_size=200, minimum_listing_sessions=252)

    res_base = build_historical_universe(px, cal, sm, cfg, target_months=["2024-06"])
    selected_syms = res_base.membership_df["symbol"].tolist()
    assert selected_syms == ["1001", "1003", "1006"]  # Fewer than 200 -> retained without relaxing!
    assert bool(res_base.coverage_summary_df.iloc[0]["is_provisional"]) is True

    excl_map = dict(
        zip(
            res_base.exclusions_df["symbol"],
            res_base.exclusions_df["exclusion_reason"],
            strict=True,
        )
    )
    assert excl_map["1002"] == "INSUFFICIENT_LISTING_HISTORY"
    assert excl_map["1004"] == "EXCLUDED_DELISTED"
    assert excl_map["0050"] == "EXCLUDED_ETF"
    assert excl_map["2881A"] == "EXCLUDED_PREFERRED_SHARE"
    assert excl_map["1005"] == "UNKNOWN_LISTING_AGE"

    # Future data mutation test: mutate future prices/turnovers & add future delisting on 1001
    px_mut = px.copy()
    fut_mask = pd.to_datetime(px_mut["date"]).dt.date > sel_date
    px_mut.loc[fut_mask, "close"] = 1.0
    px_mut.loc[fut_mask, "turnover"] = 999_999_999_999.0
    sm_mut = sm.copy()
    sm_mut.loc[sm_mut["symbol"] == "1001", "delisting_date"] = future_dates[0]

    res_mut = build_historical_universe(px_mut, cal, sm_mut, cfg, target_months=["2024-06"])
    pd.testing.assert_frame_equal(res_base.membership_df, res_mut.membership_df)
    pd.testing.assert_frame_equal(res_base.rankings_df, res_mut.rankings_df)


def test_market_transition_missing_sessions_zero_turnover_and_tie_breaking() -> None:
    """Verify TPEx->TWSE transition, incomplete window rejection, NO_TRADE zero, and ties."""
    cal = _make_weekdays(date(2023, 5, 1), 310)
    sel_date = compute_monthly_selection_schedule(cal, target_months=["2024-06"])[0].selection_date
    sel_idx = cal.index(sel_date)
    win20 = cal[sel_idx - 19 : sel_idx + 1]

    rows: list[dict[str, object]] = []
    # 2001: TPEx -> TWSE transition mid-window (first 10 days TPEX, last 10 days TWSE) -> ELIGIBLE!
    rows += _make_price_rows(win20[:10], "2001", market="TPEX", close=25.0, turnover=80_000_000.0)
    rows += _make_price_rows(win20[10:], "2001", market="TWSE", close=25.0, turnover=80_000_000.0)

    # 2002 & 2003: Exact tie on 20-session average turnover (100M) -> 2002 MUST rank before 2003
    rows += _make_price_rows(win20, "2003", close=50.0, turnover=100_000_000.0)
    rows += _make_price_rows(win20, "2002", close=50.0, turnover=100_000_000.0)

    # 2004: 19 normal sessions (60M) + 1 confirmed NO_TRADE (0.0) -> avg = 57M >= 50M -> ELIGIBLE!
    rows += _make_price_rows(win20[:-1], "2004", close=20.0, turnover=60_000_000.0)
    rows += _make_price_rows(
        [win20[-1]],
        "2004",
        close=20.0,
        turnover=0.0,
        volume=0.0,
        status=TradingStatus.NO_TRADE.value,
    )

    # 2005: Only 19 observed sessions (1 missing day!) -> MUST NOT silently average 19 days!
    rows += _make_price_rows(win20[1:], "2005", close=50.0, turnover=500_000_000.0)

    # 2006: 20 sessions, but 1 day has NaN turnover -> MISSING_TURNOVER
    r2006 = _make_price_rows(win20, "2006", close=50.0, turnover=500_000_000.0)
    r2006[5]["turnover"] = float("nan")
    rows += r2006

    # 2007: 1 confirmed SUSPENDED session in window -> SUSPENDED_IN_LOOKBACK_WINDOW
    r2007 = _make_price_rows(win20, "2007", close=50.0, turnover=500_000_000.0)
    r2007[3]["trading_status"] = TradingStatus.SUSPENDED.value
    rows += r2007

    # 2008: Raw close 9.95 < 10.0 despite huge turnover -> BELOW_MIN_RAW_CLOSE
    rows += _make_price_rows(win20, "2008", close=9.95, turnover=500_000_000.0)

    sm = pd.DataFrame(
        [
            _make_sm_row("2001", market="TPEX", listing_date=cal[0], effective_date=cal[0]),
            _make_sm_row("2001", market="TWSE", listing_date=win20[10], effective_date=win20[10]),
            *[
                _make_sm_row(s, listing_date=cal[0], effective_date=cal[0])
                for s in ("2002", "2003", "2004", "2005", "2006", "2007", "2008")
            ],
        ]
    )
    px = pd.DataFrame(rows)
    cfg = HistoricalUniverseConfig(universe_size=200, minimum_listing_sessions=252)

    res1 = build_historical_universe(px, cal, sm, cfg, target_months=["2024-06"])
    # Permutation invariance: reverse input rows and assert exact equality
    res2 = build_historical_universe(
        px.iloc[::-1].reset_index(drop=True),
        cal,
        sm.iloc[::-1].reset_index(drop=True),
        cfg,
        target_months=["2024-06"],
    )
    pd.testing.assert_frame_equal(res1.membership_df, res2.membership_df)

    # Order: 2002 (100M, sym<'2003'), 2003 (100M), 2001 (80M, transitioned!), 2004 (57M w/ NO_TRADE)
    assert res1.membership_df["symbol"].tolist() == ["2002", "2003", "2001", "2004"]
    r2001 = res1.membership_df[res1.membership_df["symbol"] == "2001"].iloc[0]
    assert r2001["market"] == "TWSE"
    assert bool(r2001["had_market_transition_in_window"]) is True
    r2004 = res1.membership_df[res1.membership_df["symbol"] == "2004"].iloc[0]
    assert np.isclose(float(r2004["average_turnover_20d"]), 57_000_000.0)
    assert int(r2004["window_no_trade_sessions"]) == 1

    excl = dict(
        zip(res1.exclusions_df["symbol"], res1.exclusions_df["exclusion_reason"], strict=True)
    )
    assert excl["2005"] == "INSUFFICIENT_PRICE_HISTORY"
    assert excl["2006"] == "MISSING_TURNOVER"
    assert excl["2007"] == "SUSPENDED_IN_LOOKBACK_WINDOW"
    assert excl["2008"] == "BELOW_MIN_RAW_CLOSE"


def test_parsers_classifier_and_historical_ticker_reuse_master() -> None:
    """Verify TWSE/TPEx parsers, strict classifier, and ticker-reuse master logic."""
    assert classify_security_type_strict("2330", "台積電") == "common_stock"
    assert classify_security_type_strict("0050", "元大台灣50") == "etf"
    assert (
        classify_security_type_strict("2881A", "富邦特", master_security_type="common_stock")
        == "preferred_stock"
    )
    assert classify_security_type_strict("910322", "康師傅-DR") == "tdr"
    assert classify_security_type_strict("01001T", "土銀富邦R1") == "reit"
    assert classify_security_type_strict("020000", "富邦特選蘋果N") == "etn"
    assert classify_security_type_strict("700123", "元大權證") == "warrant"

    sm = parse_official_security_master_payloads(
        twse_listed=[
            {
                "公司代號": "2301",
                "公司簡稱": "光寶科",
                "上市日期": "19951117",
                "產業別": "25",
                "普通股每股面額": "新台幣 10.0000元",
            },
            {
                "公司代號": "2432",
                "公司簡稱": "倚天酷碁-創",
                "上市日期": "20230531",
                "產業別": "25",
                "普通股每股面額": "新台幣 10.0000元",
            },
        ],
        twse_etf=[],
        twse_delisted=[
            {"Code": "2301", "Company": "光寶電子", "DelistingDate": "091/11/04"},
            {"Code": "2432", "Company": "倚天資訊", "DelistingDate": "097/09/01"},
            {"Code": "1701", "Company": "中化", "DelistingDate": "113/09/02"},
        ],
        tpex_listed=[],
    )
    # 2301 active surviving merger must remain delisting_date=None
    r2301 = sm[sm["symbol"] == "2301"]
    assert len(r2301) == 1
    assert pd.isna(r2301.iloc[0]["delisting_date"])
    # 2432 ticker reuse must preserve BOTH old delisted predecessor and active re-listed entity
    r2432 = sm[sm["symbol"] == "2432"].sort_values("effective_date")
    assert len(r2432) == 2
    assert r2432.iloc[0]["delisting_date"] == date(2008, 9, 1)
    assert r2432.iloc[1]["listing_date"] == date(2023, 5, 31)
    assert pd.isna(r2432.iloc[1]["delisting_date"])
    # 1701 delisted must NOT have a fabricated listing_date
    r1701 = sm[sm["symbol"] == "1701"].iloc[0]
    assert pd.isna(r1701["listing_date"])
    assert r1701["delisting_date"] == date(2024, 9, 2)

    # Verify TWSE MI_INDEX & TPEx dailyQuotes parsing (including confirmed NO_TRADE zero volume)
    twse_df, _ = parse_twse_mi_index_payload(
        {
            "stat": "OK",
            "tables": [
                {
                    "fields": [
                        "證券代號",
                        "證券名稱",
                        "成交股數",
                        "成交筆數",
                        "成交金額",
                        "開盤價",
                        "最高價",
                        "最低價",
                        "收盤價",
                    ],
                    "data": [
                        ["2330", "台積電", "1,000", "10", "966,000", "960", "970", "955", "966"],
                        ["9999", "零量股", "0", "0", "0", "--", "--", "--", "--"],
                    ],
                }
            ],
        },
        date(2024, 6, 28),
    )
    assert len(twse_df) == 2
    assert (
        twse_df.loc[twse_df["symbol"] == "9999", "trading_status"].iloc[0]
        == TradingStatus.NO_TRADE.value
    )
    assert float(twse_df.loc[twse_df["symbol"] == "9999", "turnover"].iloc[0]) == 0.0

    tpex_df, stats = parse_tpex_daily_quotes_payload(
        {
            "stat": "ok",
            "tables": [
                {
                    "fields": [
                        "代號",
                        "名稱",
                        "收盤",
                        "漲跌",
                        "開盤",
                        "最高",
                        "最低",
                        "均價",
                        "成交股數",
                        "成交金額(元)",
                        "成交筆數",
                    ],
                    "data": [
                        [
                            "6488",
                            "環球晶",
                            "539.00",
                            "+1.00",
                            "540",
                            "542",
                            "536",
                            "539.8",
                            "1,625,741",
                            "877,670,954",
                            "500",
                        ],
                        [
                            "700001",
                            "權證測試",
                            "1.20",
                            "+0.1",
                            "1.1",
                            "1.2",
                            "1.1",
                            "1.15",
                            "10,000",
                            "11,500",
                            "2",
                        ],
                    ],
                }
            ],
        },
        date(2024, 6, 28),
        exclude_warrants=True,
    )
    assert len(tpex_df) == 1
    assert stats["warrant_rows_skipped"] == 1
    assert float(tpex_df.iloc[0]["turnover"]) == 877_670_954.0


def test_dry_run_and_offline_reconstruction_reproducibility(tmp_path: Path) -> None:
    """Verify dry-run zero-network plan and bit-for-bit identical offline reconstruction."""
    pilot_dir = tmp_path / "pilot_data"
    out_base = tmp_path / "outputs"
    proc_dir = pilot_dir / "processed"
    proc_dir.mkdir(parents=True, exist_ok=True)

    cal = _make_weekdays(date(2023, 5, 1), 310)
    sel_date = compute_monthly_selection_schedule(cal, target_months=["2024-06"])[0].selection_date
    sel_idx = cal.index(sel_date)
    win20 = cal[sel_idx - 19 : sel_idx + 1]

    pd.DataFrame({"date": cal, "is_trading_day": True, "source": "synthetic"}).to_parquet(
        proc_dir / "trading_calendar.parquet", index=False
    )
    pd.DataFrame(
        [
            _make_sm_row("2330", listing_date=cal[0], effective_date=cal[0]),
            _make_sm_row("6488", market="TPEX", listing_date=cal[0], effective_date=cal[0]),
        ]
    ).to_parquet(proc_dir / "security_master.parquet", index=False)
    pd.DataFrame(
        _make_price_rows(win20, "2330", close=966.0, turnover=40_000_000_000.0)
        + _make_price_rows(win20, "6488", market="TPEX", close=539.0, turnover=1_000_000_000.0)
    ).to_parquet(proc_dir / "daily_prices.parquet", index=False)

    cfg = Exp002AConfig(
        data=Exp002ADataConfig(
            pilot_data_dir=str(pilot_dir),
            existing_exp001_data_dir=str(tmp_path / "nonexistent"),
            output_base_dir=str(out_base),
        ),
        pilot=Exp002APilotConfig(target_month="2024-06"),
    )

    # 1. Dry-run (zero HTTP)
    dry = run_exp002a(cfg, mode="dry-run", run_id_override="dry_test", write_outputs=True)
    assert (dry.output_dir / "acquisition_plan.json").exists()
    assert (dry.output_dir / "resource_estimate.json").exists()
    assert (
        dry.acquisition_plan["two_stage_pipeline"]["stage_a_market_wide_tape"][
            "eliminates_redundant_stage_b_ohlc"
        ]
        is True
    )

    # 2. Offline reconstruction run twice -> identical SHA-256 & outputs
    off1 = run_exp002a(cfg, mode="offline", run_id_override="off1", write_outputs=True)
    off2 = run_exp002a(cfg, mode="offline", run_id_override="off2", write_outputs=True)
    assert off1.validation["membership_sha256"] == off2.validation["membership_sha256"]
    assert off1.validation["all_invariants_passed"] is True
    assert off1.universe_result is not None
    assert off1.universe_result.membership_df["symbol"].tolist() == ["2330", "6488"]
    for req_file in (
        "metadata.json",
        "config.yaml",
        "universe_membership.parquet",
        "universe_rankings.csv",
        "universe_exclusions.csv",
        "coverage_summary.csv",
        "acquisition_plan.json",
        "resource_estimate.json",
        "validation.json",
    ):
        assert (off1.output_dir / req_file).exists(), f"Missing output {req_file}"
