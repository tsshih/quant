"""Independent unit, numerical, PIT isolation, and reproducibility tests for EXP001."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest
from experiments.exp001_momentum.analysis import (
    assign_cross_sectional_quantiles,
    average_ranks,
    compute_daily_ic,
    compute_non_overlapping_cumulative_returns,
    compute_quantile_returns,
    pearson_corr,
    spearman_corr,
    summarize_ic,
)
from experiments.exp001_momentum.factors import (
    FactorExclusionReason,
    compute_momentum_from_view,
    generate_momentum_factors,
)
from experiments.exp001_momentum.labels import (
    LabelExclusionReason,
    compute_forward_return_labels,
)
from experiments.exp001_momentum.run import (
    Exp001Config,
    ExperimentAnalysisConfig,
    ExperimentDataConfig,
    ExperimentFactorsConfig,
    ExperimentIdentityConfig,
    ExperimentLabelsConfig,
    ExperimentOutputConfig,
    run_experiment,
)

from twquant.data.calendar import TaiwanTradingCalendar
from twquant.data.corporate_actions import (
    CorporateActionEventType,
    CorporateActionValidationStatus,
    compute_event_id,
    normalize_corporate_actions_frame,
)
from twquant.data.coverage import (
    FULL_CORPORATE_ACTION_CAPABILITIES,
    CoverageRecord,
    CoverageStatus,
)
from twquant.data.loader import PointInTimeDataLoader
from twquant.data.providers import FinMindProvider
from twquant.data.schemas import DatasetName
from twquant.data.storage import ParquetDuckDBStorage
from twquant.data.sync import DataSyncPipeline
from twquant.domain import TAIPEI_TZ


def _dt(d: date, hh: int = 13, mm: int = 30) -> datetime:
    return datetime(d.year, d.month, d.day, hh, mm, tzinfo=TAIPEI_TZ)


def _generate_trading_days(start: date, count: int) -> list[date]:
    days: list[date] = []
    cur = start
    while len(days) < count:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)
    return days


def _make_price_row(
    sym: str,
    d: date,
    open_: float | None,
    close_: float | None,
    *,
    market: str = "TWSE",
    research_eligible: bool = True,
    is_halted: bool = False,
) -> dict[str, Any]:
    is_nan = close_ is None or (isinstance(close_, float) and np.isnan(close_))
    o = float("nan") if open_ is None else float(open_)
    c = float("nan") if close_ is None else float(close_)
    hi = float("nan") if is_nan else max(o, c)
    lo = float("nan") if is_nan else min(o, c)
    return {
        "date": d,
        "symbol": sym,
        "open": o,
        "high": hi,
        "low": lo,
        "close": c,
        "volume": 0 if is_nan else 10000,
        "turnover": 0.0 if is_nan else 10000.0 * c,
        "is_halted": is_halted or is_nan,
        "trading_status": "SUSPENDED" if (is_halted or is_nan) else "TRADING",
        "market": market,
        "research_eligible": research_eligible,
        "eligibility_reason": "ELIGIBLE_RESEARCH_MARKET" if research_eligible else "PRE_LISTING",
        "available_at": _dt(d, 13, 30),
    }


def _make_sm_row(
    sym: str,
    *,
    security_type: str = "common_stock",
    market: str = "TWSE",
    listing_date: date | None = date(2020, 1, 1),
    delisting_date: date | None = None,
) -> dict[str, Any]:
    eff = listing_date or date(2020, 1, 1)
    return {
        "symbol": sym,
        "name": f"Stock_{sym}",
        "security_type": security_type,
        "market": market,
        "industry": "Tech",
        "listing_date": listing_date,
        "delisting_date": delisting_date,
        "par_value_twd": 10.0,
        "par_value_provenance": "HISTORICAL_VERIFIED",
        "effective_date": eff,
        "available_at": _dt(eff, 9, 0),
    }


def _seed_golden_storage(
    tmp_path: Path,
    trading_days: list[date],
    price_rows: list[dict[str, Any]],
    sm_rows: list[dict[str, Any]],
    ca_rows: list[dict[str, Any]] | None = None,
) -> tuple[ParquetDuckDBStorage, TaiwanTradingCalendar]:
    storage = ParquetDuckDBStorage(tmp_path / "data")
    cal_df = pd.DataFrame(
        {
            "date": trading_days,
            "is_trading_day": [True] * len(trading_days),
            "holiday_name": [None] * len(trading_days),
            "session_type": ["REGULAR"] * len(trading_days),
        }
    )
    storage.write(DatasetName.TRADING_CALENDAR.value, cal_df, metadata={"source": "twse"})
    storage.write(
        DatasetName.SECURITY_MASTER.value, pd.DataFrame(sm_rows), metadata={"source": "twse"}
    )
    storage.write(
        DatasetName.DAILY_PRICES.value, pd.DataFrame(price_rows), metadata={"source": "finmind"}
    )

    if ca_rows:
        ca_df = normalize_corporate_actions_frame(pd.DataFrame(ca_rows))
    else:
        ca_df = normalize_corporate_actions_frame(pd.DataFrame())
    storage.write(DatasetName.CORPORATE_ACTIONS.value, ca_df, metadata={"source": "finmind"})

    syms = sorted({str(r["symbol"]) for r in sm_rows})
    cov_records = [
        CoverageRecord(
            dataset=DatasetName.CORPORATE_ACTIONS.value,
            symbol=s,
            start_date=trading_days[0],
            end_date=trading_days[-1],
            provider="finmind",
            capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
            status=CoverageStatus.COMPLETE,
            row_count=sum(1 for r in (ca_rows or []) if str(r["symbol"]) == s),
            is_empty_authoritative=True,
            retrieved_at=_dt(trading_days[-1], 18, 0),
            data_version="v0001",
        )
        for s in syms
    ]
    storage.append_coverage(DatasetName.CORPORATE_ACTIONS.value, cov_records)

    calendar = TaiwanTradingCalendar.from_trading_days(trading_days)
    pipeline = DataSyncPipeline(FinMindProvider(), storage, calendar)
    pipeline.build_total_return_prices(incremental=False, require_coverage=True)
    return storage, calendar


# ---------------------------------------------------------------------------
# 1. Momentum Factor Golden Tests: 20, 60, 120 sessions, insufficient history,
#    missing sessions vs verified suspension, unsupported action discontinuity
# ---------------------------------------------------------------------------


def test_momentum_20_60_120_golden_and_insufficient_history(tmp_path: Path) -> None:
    days = _generate_trading_days(date(2024, 1, 2), 125)
    # Deterministic geometric progression: price(i) = 100 * (1.005 ** i) ->
    # exact MOM_N = (1.005 ** N) - 1 for every valid day i >= N.
    # Also include ETF "0050" to verify it is excluded from common-stock ranking,
    # and late-listed stock "1563" IPO on day 40 to test INSUFFICIENT_LISTING_HISTORY.
    price_rows: list[dict[str, Any]] = []
    for i, d in enumerate(days):
        px = 100.0 * (1.005**i)
        price_rows.append(_make_price_row("2330", d, px, px))
        price_rows.append(_make_price_row("0050", d, 150.0 + i, 150.0 + i))
        if i >= 40:
            price_rows.append(_make_price_row("1563", d, 50.0 + i, 50.0 + i))

    sm_rows = [
        _make_sm_row("2330", security_type="common_stock", listing_date=date(2000, 1, 1)),
        _make_sm_row("0050", security_type="etf", listing_date=date(2003, 6, 30)),
        _make_sm_row("1563", security_type="common_stock", listing_date=days[40]),
    ]
    storage, cal = _seed_golden_storage(tmp_path, days, price_rows, sm_rows)
    loader = PointInTimeDataLoader(storage, cal, strict_research_scope=True)

    # Check exact boundaries:
    # - day 19: < 21 sessions -> MOM_20 INSUFFICIENT_LOOKBACK
    # - day 20: 21 sessions -> MOM_20 VALID, MOM_60 INSUFFICIENT_LOOKBACK
    # - day 60: 61 sessions -> MOM_20 & MOM_60 VALID, MOM_120 INSUFFICIENT_LOOKBACK;
    #           1563 listed on day 40 -> 21 sessions (day 40..60) -> MOM_20 VALID,
    #           MOM_60 INSUFFICIENT_LISTING_HISTORY!
    # - day 120: 121 sessions -> MOM_20, MOM_60, MOM_120 all VALID for 2330!
    check_dates = [days[19], days[20], days[60], days[120]]
    res = generate_momentum_factors(
        loader,
        cal,
        check_dates,
        windows=(20, 60, 120),
        coverage_records=storage.read_coverage(DatasetName.CORPORATE_ACTIONS.value),
        has_coverage_metadata=True,
    )
    fdf = res.factors_df

    # 0050 ETF must NOT appear in common-stock factors_df; appears in universe_exclusions_df
    assert "0050" not in set(fdf["symbol"])
    assert set(res.universe_exclusions_df["symbol"]) == {"0050"}
    assert (
        res.universe_exclusions_df["exclusion_reason"]
        == FactorExclusionReason.EXCLUDED_NON_COMMON_STOCK.value
    ).all()

    def _row(d: date, sym: str, fn: str) -> pd.Series:
        sub = fdf[(fdf["date"] == d) & (fdf["symbol"] == sym) & (fdf["factor_name"] == fn)]
        assert len(sub) == 1
        return sub.iloc[0]

    # Day 19: insufficient calendar lookback for MOM_20
    r19 = _row(days[19], "2330", "MOM_20")
    assert not r19["is_valid"]
    assert r19["exclusion_reason"] == FactorExclusionReason.INSUFFICIENT_LOOKBACK.value

    # Day 20: exact 20-session momentum (21 sessions)
    r20 = _row(days[20], "2330", "MOM_20")
    assert r20["is_valid"]
    assert float(r20["value"]) == pytest.approx(1.005**20 - 1.0, rel=1e-12)
    assert (
        _row(days[20], "2330", "MOM_60")["exclusion_reason"]
        == FactorExclusionReason.INSUFFICIENT_LOOKBACK.value
    )

    # Day 60: exact 60-session momentum for 2330; 1563 has MOM_20 VALID & MOM_60 listing boundary
    r60 = _row(days[60], "2330", "MOM_60")
    assert r60["is_valid"]
    assert float(r60["value"]) == pytest.approx(1.005**60 - 1.0, rel=1e-12)
    assert (
        _row(days[60], "2330", "MOM_120")["exclusion_reason"]
        == FactorExclusionReason.INSUFFICIENT_LOOKBACK.value
    )
    r60_1563_m20 = _row(days[60], "1563", "MOM_20")
    assert r60_1563_m20["is_valid"]
    assert float(r60_1563_m20["value"]) == pytest.approx((50.0 + 60) / (50.0 + 40) - 1.0, rel=1e-12)
    r60_1563_m60 = _row(days[60], "1563", "MOM_60")
    assert not r60_1563_m60["is_valid"]
    assert (
        r60_1563_m60["exclusion_reason"] == FactorExclusionReason.INSUFFICIENT_LISTING_HISTORY.value
    )

    # Day 120: exact 120-session momentum (121 sessions)
    r120 = _row(days[120], "2330", "MOM_120")
    assert r120["is_valid"]
    assert float(r120["value"]) == pytest.approx(1.005**120 - 1.0, rel=1e-12)


def test_missing_trading_session_vs_verified_suspension_and_unsupported_action(
    tmp_path: Path,
) -> None:
    days = _generate_trading_days(date(2024, 1, 2), 26)
    price_rows: list[dict[str, Any]] = []
    for i, d in enumerate(days):
        px = 100.0 + float(i)
        # Stock A ("1001"): confirmed suspension row on day 10 (is_halted=True)
        if i == 10:
            price_rows.append(_make_price_row("1001", d, None, None, is_halted=True))
        else:
            price_rows.append(_make_price_row("1001", d, px, px))

        # Stock B ("1002"): unknown missing trading day on day 10 (row completely absent)
        if i != 10:
            price_rows.append(_make_price_row("1002", d, px, px))

        # Stock C ("1003"): unsupported RIGHTS_ISSUE on day 12 -> must NEVER be bridged
        price_rows.append(_make_price_row("1003", d, px, px))

    sm_rows = [
        _make_sm_row("1001"),
        _make_sm_row("1002"),
        _make_sm_row("1003"),
    ]
    ca_rows = [
        {
            "event_id": compute_event_id(
                "1003", CorporateActionEventType.RIGHTS_ISSUE.value, days[12]
            ),
            "symbol": "1003",
            "event_type": CorporateActionEventType.RIGHTS_ISSUE.value,
            "announcement_at": _dt(days[10], 9, 0),
            "available_at": _dt(days[10], 9, 0),
            "effective_date": days[12],
            "ex_date": days[12],
            "payment_date": None,
            "cash_per_old_share": np.nan,
            "shares_after_per_old_share": np.nan,
            "source": "finmind",
            "source_event_id": "fm:1003:ri",
            "revision": 0,
            "validation_status": CorporateActionValidationStatus.UNSUPPORTED_EVENT_TYPE.value,
            "notes": "rights_issue",
        }
    ]
    storage, cal = _seed_golden_storage(tmp_path, days, price_rows, sm_rows, ca_rows)
    loader = PointInTimeDataLoader(storage, cal, strict_research_scope=True)

    res = generate_momentum_factors(
        loader,
        cal,
        [days[22]],
        windows=(20,),
        coverage_records=storage.read_coverage(DatasetName.CORPORATE_ACTIONS.value),
        has_coverage_metadata=True,
    )
    fdf = res.factors_df

    r_susp = fdf[fdf["symbol"] == "1001"].iloc[0]
    assert r_susp["is_valid"] is True or bool(r_susp["is_valid"]) is True
    assert bool(r_susp["had_verified_suspension"]) is True
    assert float(r_susp["value"]) == pytest.approx(122.0 / 102.0 - 1.0, rel=1e-12)

    r_miss = fdf[fdf["symbol"] == "1002"].iloc[0]
    assert bool(r_miss["is_valid"]) is False
    assert r_miss["exclusion_reason"] == FactorExclusionReason.MISSING_INTERNAL_SESSION.value
    assert pd.isna(r_miss["value"])

    r_unsup = fdf[fdf["symbol"] == "1003"].iloc[0]
    assert bool(r_unsup["is_valid"]) is False
    assert r_unsup["exclusion_reason"] == FactorExclusionReason.UNSUPPORTED_CORPORATE_ACTION.value
    assert pd.isna(r_unsup["value"])


# ---------------------------------------------------------------------------
# 2. Forward Open-to-Open Holding-Period Labels & Indexing
# ---------------------------------------------------------------------------


def test_open_to_open_labels_indexing_dividends_and_calendar_boundary() -> None:
    days = _generate_trading_days(date(2024, 6, 3), 8)
    # Signal T = days[0]: entry T+1 = days[1] (ex-dividend date! Cash=5), exit T+2 = days[2] (h=1)
    # Buyer entering at days[1] open=95 does NOT receive days[1] dividend -> 100/95 - 1!
    # Signal T = days[0], h=5 -> exit T+6 = days[6]
    # Signal T = days[0] vs days[6] (boundary):
    # Signal T=days[0], h=1: entry=days[1] open=95 (ex-div 5), exit=days[2] open=100 -> 100/95-1
    # Signal T=days[0], h=2: entry=days[1] open=95, exit=days[3] open=96 (ex-div 4 on days[3])
    #   Holder exits on ex-date days[3] open=96 + cash=4 -> (96 + 4) / 95 - 1 = 100/95 - 1!
    prices = pd.DataFrame(
        [
            _make_price_row("2330", days[0], 100.0, 100.0),
            _make_price_row("2330", days[1], 95.0, 98.0),
            _make_price_row("2330", days[2], 100.0, 100.0),
            _make_price_row("2330", days[3], 96.0, 97.0),
            _make_price_row("2330", days[4], 99.0, 99.0),
            _make_price_row("2330", days[5], 101.0, 101.0),
            _make_price_row("2330", days[6], 105.0, 105.0),
            _make_price_row("2330", days[7], 108.0, 108.0),
        ]
    )
    ca = normalize_corporate_actions_frame(
        pd.DataFrame(
            [
                {
                    "event_id": compute_event_id(
                        "2330", CorporateActionEventType.CASH_DIVIDEND.value, days[1]
                    ),
                    "symbol": "2330",
                    "event_type": CorporateActionEventType.CASH_DIVIDEND.value,
                    "announcement_at": _dt(days[0], 9, 0),
                    "available_at": _dt(days[0], 9, 0),
                    "effective_date": days[1],
                    "ex_date": days[1],
                    "payment_date": None,
                    "cash_per_old_share": 5.0,
                    "shares_after_per_old_share": 1.0,
                    "source": "twse",
                    "source_event_id": "twse:2330:1",
                    "revision": 0,
                    "validation_status": CorporateActionValidationStatus.VERIFIED.value,
                    "notes": "golden_entry_ex_div",
                },
                {
                    "event_id": compute_event_id(
                        "2330", CorporateActionEventType.CASH_DIVIDEND.value, days[3]
                    ),
                    "symbol": "2330",
                    "event_type": CorporateActionEventType.CASH_DIVIDEND.value,
                    "announcement_at": _dt(days[0], 9, 0),
                    "available_at": _dt(days[0], 9, 0),
                    "effective_date": days[3],
                    "ex_date": days[3],
                    "payment_date": None,
                    "cash_per_old_share": 4.0,
                    "shares_after_per_old_share": 1.0,
                    "source": "twse",
                    "source_event_id": "twse:2330:3",
                    "revision": 0,
                    "validation_status": CorporateActionValidationStatus.VERIFIED.value,
                    "notes": "golden_exit_ex_div",
                },
            ]
        )
    )
    cal = TaiwanTradingCalendar.from_trading_days(days)
    labels = compute_forward_return_labels(
        prices,
        ca,
        cal,
        decision_symbol_pairs=[(days[0], "2330"), (days[6], "2330"), (days[7], "2330")],
        horizons=(1, 2, 5),
        strict_research_scope=True,
    )

    # T = days[0], h=1: entry=days[1] (ex-div excluded!), exit=days[2] -> 100/95 - 1
    r_h1 = labels[(labels["date"] == days[0]) & (labels["horizon"] == 1)].iloc[0]
    assert r_h1["entry_date"] == days[1]
    assert r_h1["exit_date"] == days[2]
    assert bool(r_h1["is_valid"]) is True
    assert float(r_h1["forward_return"]) == pytest.approx(100.0 / 95.0 - 1.0, rel=1e-12)

    # T = days[0], h=2: entry=days[1] open=95, exit=days[3] open=96 + div 4 -> (96+4)/95 - 1
    r_h2 = labels[(labels["date"] == days[0]) & (labels["horizon"] == 2)].iloc[0]
    assert r_h2["entry_date"] == days[1]
    assert r_h2["exit_date"] == days[3]
    assert bool(r_h2["is_valid"]) is True
    assert float(r_h2["forward_return"]) == pytest.approx((96.0 + 4.0) / 95.0 - 1.0, rel=1e-12)

    # T = days[6], h=5: exit exceeds calendar -> CALENDAR_BOUNDARY_EXIT (never shifted!)
    r_bnd = labels[(labels["date"] == days[6]) & (labels["horizon"] == 5)].iloc[0]
    assert bool(r_bnd["is_valid"]) is False
    assert r_bnd["exclusion_reason"] == LabelExclusionReason.CALENDAR_BOUNDARY_EXIT.value

    # T = days[7], h=1: entry exceeds calendar -> CALENDAR_BOUNDARY_ENTRY
    r_ebnd = labels[(labels["date"] == days[7]) & (labels["horizon"] == 1)].iloc[0]
    assert bool(r_ebnd["is_valid"]) is False
    assert r_ebnd["exclusion_reason"] == LabelExclusionReason.CALENDAR_BOUNDARY_ENTRY.value


# ---------------------------------------------------------------------------
# 3. Cross-Sectional IC & Quantile Golden Math Tests
# ---------------------------------------------------------------------------


def test_ic_perfect_positive_negative_constant_ties_and_min_sample_size() -> None:
    # Exact average ranks for ties: [10, 20, 20, 30, 40] -> [1, 2.5, 2.5, 4, 5]
    np.testing.assert_allclose(average_ranks(np.array([10, 20, 20, 30, 40])), [1, 2.5, 2.5, 4, 5])

    # Perfect positive & negative Rank IC
    assert spearman_corr([1, 2, 3, 4, 5], [10, 20, 35, 80, 100]) == pytest.approx(1.0, abs=1e-12)
    assert spearman_corr([1, 2, 3, 4, 5], [100, 80, 35, 20, 10]) == pytest.approx(-1.0, abs=1e-12)

    # Constant factor or label -> NaN
    assert np.isnan(pearson_corr([5, 5, 5, 5, 5], [1, 2, 3, 4, 5]))
    assert np.isnan(spearman_corr([5, 5, 5, 5, 5], [1, 2, 3, 4, 5]))
    assert np.isnan(spearman_corr([1, 2, 3, 4, 5], [2, 2, 2, 2, 2]))

    # Hand-calculated tied Spearman IC:
    # x = [10, 20, 20, 30, 40] -> rx = [1.0, 2.5, 2.5, 4.0, 5.0], dx = [-2, -0.5, -0.5, 1, 2]
    # y = [1,  3,  2,  4,  5]  -> ry = [1.0, 3.0, 2.0, 4.0, 5.0], dy = [-2,  0.0, -1.0, 1, 2]
    # sum(dx*dy) = 4 + 0 + 0.5 + 1 + 4 = 9.5
    # sum(dx^2) = 4 + 0.25 + 0.25 + 1 + 4 = 9.5; sum(dy^2) = 4 + 0 + 1 + 1 + 4 = 10.0
    # expected = 9.5 / sqrt(9.5 * 10.0) = sqrt(9.5 / 10.0) = sqrt(0.95)
    expected_tied_ic = float(np.sqrt(0.95))
    assert spearman_corr([10, 20, 20, 30, 40], [1, 3, 2, 4, 5]) == pytest.approx(
        expected_tied_ic, rel=1e-12
    )

    # Cross-sectional daily_ic min_cross_section_size=5 enforcement
    d1, d2, d3 = date(2024, 6, 3), date(2024, 6, 4), date(2024, 6, 5)
    f_rows = [
        # d1: 5 stocks, perfect positive rank correlation
        *[
            {
                "date": d1,
                "symbol": f"S{i}",
                "factor_name": "MOM_20",
                "value": float(i),
                "is_valid": True,
            }
            for i in range(1, 6)
        ],
        # d2: only 4 stocks (< 5) -> INSUFFICIENT_SAMPLE_SIZE
        *[
            {
                "date": d2,
                "symbol": f"S{i}",
                "factor_name": "MOM_20",
                "value": float(i),
                "is_valid": True,
            }
            for i in range(1, 5)
        ],
        # d3: 5 stocks, constant factor -> CONSTANT_INPUT
        *[
            {"date": d3, "symbol": f"S{i}", "factor_name": "MOM_20", "value": 1.0, "is_valid": True}
            for i in range(1, 6)
        ],
    ]
    l_rows = [
        *[
            {
                "date": d,
                "symbol": f"S{i}",
                "horizon": 5,
                "forward_return": 0.01 * i,
                "is_valid": True,
                "is_benchmark": False,
            }
            for d in (d1, d2, d3)
            for i in range(1, 6)
        ]
    ]
    ic_df = compute_daily_ic(
        pd.DataFrame(f_rows),
        pd.DataFrame(l_rows),
        min_cross_section_size=5,
        factor_names=("MOM_20",),
        horizons=(5,),
    )
    assert ic_df.loc[ic_df["date"] == d1, "ic_status"].iloc[0] == "VALID"
    assert float(ic_df.loc[ic_df["date"] == d1, "spearman_ic"].iloc[0]) == pytest.approx(1.0)
    assert ic_df.loc[ic_df["date"] == d2, "ic_status"].iloc[0] == "INSUFFICIENT_SAMPLE_SIZE"
    assert pd.isna(ic_df.loc[ic_df["date"] == d2, "spearman_ic"].iloc[0])
    assert ic_df.loc[ic_df["date"] == d3, "ic_status"].iloc[0] == "CONSTANT_INPUT"
    assert pd.isna(ic_df.loc[ic_df["date"] == d3, "spearman_ic"].iloc[0])

    summary = summarize_ic(ic_df, factor_names=("MOM_20",), horizons=(5,))
    assert int(summary.iloc[0]["valid_eval_date_count"]) == 1
    assert int(summary.iloc[0]["valid_obs_count"]) == 5


def test_quantile_assignment_2_3_5_and_label_independence() -> None:
    s5 = pd.Series([10.0, 20.0, 30.0, 40.0, 50.0], index=["A", "B", "C", "D", "E"])
    for k in (2, 3, 5):
        grps, status = assign_cross_sectional_quantiles(s5, n_groups=k, min_cross_section_size=5)
        assert status == "VALID"
        assert set(int(g) for g in grps.tolist()) == set(range(1, k + 1))

    # Constant factor -> QUANTILE_TIE_DEGENERATE (never creates empty or duplicated groups)
    s_const = pd.Series([1.0, 1.0, 1.0, 1.0, 1.0], index=["A", "B", "C", "D", "E"])
    grps_c, status_c = assign_cross_sectional_quantiles(
        s_const, n_groups=2, min_cross_section_size=5
    )
    assert status_c == "QUANTILE_TIE_DEGENERATE"
    assert grps_c.empty

    # Anti-lookahead: mutating future label availability for "E" MUST NOT change Q1/Q2 membership!
    d1 = date(2024, 6, 3)
    f_df = pd.DataFrame(
        [
            {"date": d1, "symbol": sym, "factor_name": "MOM_20", "value": val, "is_valid": True}
            for sym, val in s5.items()
        ]
    )
    l_full = pd.DataFrame(
        [
            {
                "date": d1,
                "symbol": sym,
                "horizon": 5,
                "forward_return": 0.01 * idx,
                "is_valid": True,
                "is_benchmark": False,
            }
            for idx, sym in enumerate(["A", "B", "C", "D", "E"], start=1)
        ]
    )
    l_missing_e = l_full.copy()
    l_missing_e.loc[l_missing_e["symbol"] == "E", ["is_valid", "forward_return"]] = [False, np.nan]

    q_full, _ = compute_quantile_returns(
        f_df, l_full, n_groups=2, min_cross_section_size=5, factor_names=("MOM_20",), horizons=(5,)
    )
    q_miss, _ = compute_quantile_returns(
        f_df,
        l_missing_e,
        n_groups=2,
        min_cross_section_size=5,
        factor_names=("MOM_20",),
        horizons=(5,),
    )
    # Exact same Q1 and Q2 members regardless of future label availability!
    assert q_full["members"].tolist() == q_miss["members"].tolist()
    q2_miss = q_miss[q_miss["quantile_group"] == 2].iloc[0]
    assert int(q2_miss["assigned_count"]) == 2
    assert int(q2_miss["valid_label_count"]) == 1
    assert int(q2_miss["missing_label_count"]) == 1
    assert float(q2_miss["missing_label_rate"]) == pytest.approx(0.5)

    # Non-overlapping rebalance skips intermediate dates within horizon=5
    cal_days = _generate_trading_days(date(2024, 6, 3), 12)
    multi_q = pd.concat(
        [q_full.assign(date=cal_days[i]) for i in range(10)],
        ignore_index=True,
    )
    cum = compute_non_overlapping_cumulative_returns(
        multi_q, cal_days, factor_name="MOM_20", horizon=5
    )
    # With 10 daily dates and h=5, only indices 0 and 5 are disjoint rebalance steps (2 steps/grp)
    assert set(cum["date"].unique().tolist()) == {cal_days[0], cal_days[5]}


# ---------------------------------------------------------------------------
# 4. Future Data Mutation, Factor/Label Isolation & End-to-End Reproducibility
# ---------------------------------------------------------------------------


def test_future_data_mutation_and_factor_label_isolation(tmp_path: Path) -> None:
    days = _generate_trading_days(date(2024, 1, 2), 30)
    price_rows = [_make_price_row("2330", d, 100.0 + i, 100.0 + i) for i, d in enumerate(days)]
    sm_rows = [_make_sm_row("2330")]

    storage, cal = _seed_golden_storage(tmp_path, days, price_rows, sm_rows)
    loader = PointInTimeDataLoader(storage, cal, strict_research_scope=True)

    # Confirm MarketDataView exposes ZERO forward labels
    view_t = loader.view(cal.market_close(days[22]), lookback_days=21)
    assert not hasattr(view_t, "forward_returns")
    assert not hasattr(view_t, "labels")
    rows_before, _, _ = compute_momentum_from_view(
        view_t,
        cal,
        windows=(20,),
        coverage_records=storage.read_coverage(DatasetName.CORPORATE_ACTIONS.value),
        has_coverage_metadata=True,
    )
    val_before = float(rows_before[0]["value"])

    # Mutate future prices AFTER days[22] and insert a future stock split announced AFTER days[22]
    mutated_prices = pd.DataFrame(price_rows)
    mutated_prices.loc[mutated_prices["date"] > days[22], ["open", "high", "low", "close"]] = 999.0
    storage.write(DatasetName.DAILY_PRICES.value, mutated_prices, metadata={"source": "finmind"})
    future_ca = normalize_corporate_actions_frame(
        pd.DataFrame(
            [
                {
                    "event_id": compute_event_id(
                        "2330", CorporateActionEventType.STOCK_SPLIT.value, days[25]
                    ),
                    "symbol": "2330",
                    "event_type": CorporateActionEventType.STOCK_SPLIT.value,
                    "announcement_at": _dt(days[24], 9, 0),
                    "available_at": _dt(days[24], 9, 0),
                    "effective_date": days[25],
                    "ex_date": days[25],
                    "payment_date": None,
                    "cash_per_old_share": 0.0,
                    "shares_after_per_old_share": 4.0,
                    "source": "twse",
                    "source_event_id": "twse:2330:split",
                    "revision": 0,
                    "validation_status": CorporateActionValidationStatus.VERIFIED.value,
                    "notes": "future_split",
                }
            ]
        )
    )
    storage.write(DatasetName.CORPORATE_ACTIONS.value, future_ca, metadata={"source": "twse"})
    DataSyncPipeline(FinMindProvider(), storage, cal).build_total_return_prices(
        incremental=False, require_coverage=True
    )

    view_t_after = loader.view(cal.market_close(days[22]), lookback_days=21)
    rows_after, _, _ = compute_momentum_from_view(
        view_t_after,
        cal,
        windows=(20,),
        coverage_records=storage.read_coverage(DatasetName.CORPORATE_ACTIONS.value),
        has_coverage_metadata=True,
    )
    val_after = float(rows_after[0]["value"])
    assert val_after == pytest.approx(val_before, abs=0.0)


def test_reproducible_end_to_end_experiment_run(tmp_path: Path) -> None:
    days = _generate_trading_days(date(2024, 1, 2), 30)
    syms = ["1001", "1002", "1003", "1004", "1005", "1006"]
    price_rows: list[dict[str, Any]] = []
    for s_idx, sym in enumerate(syms, start=1):
        drift = 1.0 + 0.002 * s_idx
        for i, d in enumerate(days):
            px = 50.0 * (drift**i)
            price_rows.append(_make_price_row(sym, d, px, px))
    # Add 0050 benchmark ETF
    for i, d in enumerate(days):
        price_rows.append(_make_price_row("0050", d, 100.0 + i, 100.0 + i))

    sm_rows = [_make_sm_row(s, security_type="common_stock") for s in syms] + [
        _make_sm_row("0050", security_type="etf")
    ]
    _seed_golden_storage(tmp_path, days, price_rows, sm_rows)

    cfg = Exp001Config(
        experiment=ExperimentIdentityConfig(name="exp001_test", seed=42),
        data=ExperimentDataConfig(
            path=str(tmp_path / "data"),
            benchmark_symbol="0050",
            start_date=days[18],
            end_date=days[-1],
        ),
        factors=ExperimentFactorsConfig(windows=[20]),
        labels=ExperimentLabelsConfig(horizons=[1, 5]),
        analysis=ExperimentAnalysisConfig(min_cross_section_size=5, quantiles=2),
        output=ExperimentOutputConfig(base_dir=str(tmp_path / "outputs")),
    )

    out1 = run_experiment(cfg, run_id_override="run_a", generate_report=True)
    out2 = run_experiment(cfg, run_id_override="run_b", generate_report=False)

    # All required artifacts exist
    for fname in (
        "config.yaml",
        "metadata.json",
        "factors.parquet",
        "forward_returns.parquet",
        "daily_ic.parquet",
        "quantile_returns.parquet",
        "summary.csv",
        "exclusions.csv",
        "report.html",
    ):
        assert (out1 / fname).is_file(), f"Missing artifact: {fname}"

    # Verify standalone offline HTML contains embedded plotly & Traditional Chinese title
    html_text = (out1 / "report.html").read_text(encoding="utf-8")
    assert "EXP001" in html_text
    assert "plotly" in html_text.lower()
    assert "不含交易成本" in html_text

    # Bit-for-bit reproducibility across identical runs
    for pq in (
        "factors.parquet",
        "forward_returns.parquet",
        "daily_ic.parquet",
        "quantile_returns.parquet",
    ):
        df1 = pd.read_parquet(out1 / pq)
        df2 = pd.read_parquet(out2 / pq)
        pd.testing.assert_frame_equal(df1, df2)
    for csv_f in ("summary.csv", "exclusions.csv"):
        assert (out1 / csv_f).read_text(encoding="utf-8") == (out2 / csv_f).read_text(
            encoding="utf-8"
        )

    # With monotonically increasing drift across S1..S6, MOM_20 & forward returns have +1.0 Rank IC
    sum_df = pd.read_csv(out1 / "summary.csv")
    assert float(sum_df[sum_df["horizon"] == 1]["mean_rank_ic"].iloc[0]) == pytest.approx(
        1.0, abs=1e-12
    )
