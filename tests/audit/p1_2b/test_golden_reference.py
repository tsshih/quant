"""Independent Golden Reference Tests (Cases A through O + tr_open ex-date audit).

Compares production ``compute_adjusted_and_total_return_series`` against TWO
independent Decimal reference engines:
1. Scalar chronological Decimal reference (``scalar_decimal_reference``)
2. Economic investor share-holding & gross-reinvestment portfolio reference
   (``investor_portfolio_reference``)
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

import numpy as np
import pandas as pd
import pytest

from tests.audit.p1_2b.reference_engine import (
    RefEvent,
    RefPriceBar,
    investor_portfolio_reference,
    scalar_decimal_reference,
)
from twquant.data.adjustments import (
    HoldingPeriodReturnStatus,
    PriceAdjustmentStatus,
    compute_adjusted_and_total_return_series,
    compute_tri_window_return,
)
from twquant.data.corporate_actions import (
    CorporateActionEventType,
    CorporateActionValidationStatus,
    compute_event_id,
)
from twquant.domain import TAIPEI_TZ


def _make_prices(
    symbol: str,
    rows_spec: list[tuple[date, float | None] | tuple[date, float | None, float | None]],
) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    for item in rows_spec:
        if len(item) == 2:
            d, c = item
            o = c
        else:
            d, o, c = item
        c_val = float("nan") if c is None else float(c)
        o_val = float("nan") if o is None else float(o)
        hi = float("nan") if (c is None or o is None) else max(o_val, c_val)
        lo = float("nan") if (c is None or o is None) else min(o_val, c_val)
        rows.append(
            {
                "date": d,
                "symbol": symbol,
                "open": o_val,
                "high": hi,
                "low": lo,
                "close": c_val,
                "volume": 0 if c is None else 100_000,
                "turnover": 0.0 if c is None else c_val * 100_000,
                "currency": "TWD",
                "market": "TWSE",
                "research_eligible": True,
                "available_at": datetime(d.year, d.month, d.day, 13, 30, tzinfo=TAIPEI_TZ),
            }
        )
    return pd.DataFrame(rows)


def _make_action(
    symbol: str,
    event_type: str,
    ex_date: date,
    *,
    cash: float | None = 0.0,
    ratio: float | None = 1.0,
    validation_status: str = CorporateActionValidationStatus.VERIFIED.value,
) -> dict[str, Any]:
    return {
        "event_id": compute_event_id(symbol, event_type, ex_date),
        "symbol": symbol,
        "event_type": event_type,
        "action_type": event_type,
        "announcement_at": pd.NaT,
        "available_at": datetime(ex_date.year, ex_date.month, ex_date.day, 9, 0, tzinfo=TAIPEI_TZ),
        "effective_date": ex_date,
        "ex_date": ex_date,
        "payment_date": None,
        "cash_per_old_share": float("nan") if cash is None else float(cash),
        "shares_after_per_old_share": float("nan") if ratio is None else float(ratio),
        "cash_per_share": float("nan") if cash is None else float(cash),
        "share_ratio": float("nan") if ratio is None else float(ratio),
        "currency": "TWD",
        "source": "twse",
        "source_event_id": f"{symbol}:{ex_date.isoformat()}:{event_type}",
        "revision": 0,
        "validation_status": validation_status,
        "notes": None,
    }


def _assert_matches_both_references(
    prod_df: pd.DataFrame,
    ref_bars: list[RefPriceBar],
    ref_events: list[RefEvent],
    *,
    rtol: float = 1e-12,
    atol: float = 1e-12,
    allow_segment_recovery: bool = True,
) -> None:
    ref1 = scalar_decimal_reference(
        ref_bars,
        ref_events,
        base_index=Decimal("100"),
        allow_segment_recovery=allow_segment_recovery,
    )
    ref2 = investor_portfolio_reference(
        ref_bars,
        ref_events,
        initial_capital=Decimal("100"),
        allow_segment_recovery=allow_segment_recovery,
    )

    assert len(ref1) == len(ref2) == len(prod_df)
    for idx, (r1, r2) in enumerate(zip(ref1, ref2, strict=True)):
        # Both independent references must agree to extreme precision
        assert r1.valid == r2.valid
        assert r1.segment_id == r2.segment_id
        if r1.valid:
            assert r1.tri is not None and r2.tri is not None
            assert abs(r1.tri - r2.tri) < Decimal("1e-35")
            if r1.daily_return is None:
                assert r2.daily_return is None
            else:
                assert r2.daily_return is not None
                assert abs(r1.daily_return - r2.daily_return) < Decimal("1e-35")

        row = prod_df.iloc[idx]
        assert bool(row["is_adjustment_valid"]) is r1.valid
        if "tri_segment_id" in prod_df.columns:
            assert int(row["tri_segment_id"]) == r1.segment_id
        if r1.valid:
            assert r1.tri is not None and r1.adj_close is not None
            if r1.daily_return is None:
                assert pd.isna(row["daily_total_return"]), (
                    f"day {idx} restarted segment start must have NaN daily_total_return, "
                    f"got {row['daily_total_return']}"
                )
                assert pd.isna(row["tr_open_exit"]), (
                    f"day {idx} restarted segment start must have NaN tr_open_exit"
                )
            else:
                assert np.isclose(
                    float(row["daily_total_return"]), float(r1.daily_return), rtol=rtol, atol=atol
                ), (
                    f"day {idx} daily_total_return prod={row['daily_total_return']} "
                    f"ref={r1.daily_return}"
                )
            assert np.isclose(
                float(row["total_return_index"]), float(r1.tri), rtol=rtol, atol=atol
            ), f"day {idx} TRI prod={row['total_return_index']} ref={r1.tri}"
            assert np.isclose(float(row["adj_close"]), float(r1.adj_close), rtol=rtol, atol=atol), (
                f"day {idx} adj_close prod={row['adj_close']} ref={r1.adj_close}"
            )
        else:
            assert pd.isna(row["daily_total_return"])
            assert pd.isna(row["total_return_index"])


def test_case_a_normal_price_appreciation() -> None:
    """Case A: 100 -> 105, expected return = 5%."""
    d0, d1 = date(2024, 6, 3), date(2024, 6, 4)
    prices = _make_prices("A", [(d0, 100.0), (d1, 105.0)])
    prod = compute_adjusted_and_total_return_series(prices, None)
    bars = [
        RefPriceBar(d0, Decimal("100"), Decimal("100"), Decimal("100"), Decimal("100")),
        RefPriceBar(d1, Decimal("105"), Decimal("105"), Decimal("105"), Decimal("105")),
    ]
    _assert_matches_both_references(prod, bars, [])
    assert prod.loc[1, "daily_total_return"] == pytest.approx(0.05, abs=1e-14)
    assert prod.loc[1, "total_return_index"] == pytest.approx(105.0, abs=1e-14)


def test_case_b_cash_dividend() -> None:
    """Case B: 100 -> 95, cash dividend = 5, expected return = 0%."""
    d0, d1 = date(2024, 6, 3), date(2024, 6, 4)
    prices = _make_prices("B", [(d0, 100.0), (d1, 95.0)])
    ca = pd.DataFrame(
        [_make_action("B", CorporateActionEventType.CASH_DIVIDEND.value, d1, cash=5.0)]
    )
    prod = compute_adjusted_and_total_return_series(prices, ca)
    bars = [
        RefPriceBar(d0, Decimal("100"), Decimal("100"), Decimal("100"), Decimal("100")),
        RefPriceBar(d1, Decimal("95"), Decimal("95"), Decimal("95"), Decimal("95")),
    ]
    evs = [RefEvent(d1, "CASH_DIVIDEND", cash_per_old_share=Decimal("5"))]
    _assert_matches_both_references(prod, bars, evs)
    assert prod.loc[1, "daily_total_return"] == pytest.approx(0.0, abs=1e-14)


def test_case_c_cash_dividend_plus_appreciation() -> None:
    """Case C: 100 -> 98, cash dividend = 5, expected return = 3%."""
    d0, d1 = date(2024, 6, 3), date(2024, 6, 4)
    prices = _make_prices("C", [(d0, 100.0), (d1, 98.0)])
    ca = pd.DataFrame(
        [_make_action("C", CorporateActionEventType.CASH_DIVIDEND.value, d1, cash=5.0)]
    )
    prod = compute_adjusted_and_total_return_series(prices, ca)
    bars = [
        RefPriceBar(d0, Decimal("100"), Decimal("100"), Decimal("100"), Decimal("100")),
        RefPriceBar(d1, Decimal("98"), Decimal("98"), Decimal("98"), Decimal("98")),
    ]
    evs = [RefEvent(d1, "CASH_DIVIDEND", cash_per_old_share=Decimal("5"))]
    _assert_matches_both_references(prod, bars, evs)
    assert prod.loc[1, "daily_total_return"] == pytest.approx(0.03, abs=1e-14)


def test_case_d_stock_split() -> None:
    """Case D: 200 -> 50, share ratio = 4, expected return = 0%."""
    d0, d1 = date(2024, 6, 3), date(2024, 6, 4)
    prices = _make_prices("D", [(d0, 200.0), (d1, 50.0)])
    ca = pd.DataFrame(
        [_make_action("D", CorporateActionEventType.STOCK_SPLIT.value, d1, ratio=4.0)]
    )
    prod = compute_adjusted_and_total_return_series(prices, ca)
    bars = [
        RefPriceBar(d0, Decimal("200"), Decimal("200"), Decimal("200"), Decimal("200")),
        RefPriceBar(d1, Decimal("50"), Decimal("50"), Decimal("50"), Decimal("50")),
    ]
    evs = [RefEvent(d1, "STOCK_SPLIT", shares_after_per_old_share=Decimal("4"))]
    _assert_matches_both_references(prod, bars, evs)
    assert prod.loc[1, "daily_total_return"] == pytest.approx(0.0, abs=1e-14)


def test_case_e_stock_split_plus_appreciation() -> None:
    """Case E: 200 -> 55, share ratio = 4, expected return = 10%."""
    d0, d1 = date(2024, 6, 3), date(2024, 6, 4)
    prices = _make_prices("E", [(d0, 200.0), (d1, 55.0)])
    ca = pd.DataFrame(
        [_make_action("E", CorporateActionEventType.STOCK_SPLIT.value, d1, ratio=4.0)]
    )
    prod = compute_adjusted_and_total_return_series(prices, ca)
    bars = [
        RefPriceBar(d0, Decimal("200"), Decimal("200"), Decimal("200"), Decimal("200")),
        RefPriceBar(d1, Decimal("55"), Decimal("55"), Decimal("55"), Decimal("55")),
    ]
    evs = [RefEvent(d1, "STOCK_SPLIT", shares_after_per_old_share=Decimal("4"))]
    _assert_matches_both_references(prod, bars, evs)
    assert prod.loc[1, "daily_total_return"] == pytest.approx(0.10, abs=1e-14)


def test_case_f_reverse_split() -> None:
    """Case F: 10 -> 100, share ratio = 0.1, expected return = 0%."""
    d0, d1 = date(2024, 6, 3), date(2024, 6, 4)
    prices = _make_prices("F", [(d0, 10.0), (d1, 100.0)])
    ca = pd.DataFrame(
        [_make_action("F", CorporateActionEventType.REVERSE_SPLIT.value, d1, ratio=0.1)]
    )
    prod = compute_adjusted_and_total_return_series(prices, ca)
    bars = [
        RefPriceBar(d0, Decimal("10"), Decimal("10"), Decimal("10"), Decimal("10")),
        RefPriceBar(d1, Decimal("100"), Decimal("100"), Decimal("100"), Decimal("100")),
    ]
    evs = [RefEvent(d1, "REVERSE_SPLIT", shares_after_per_old_share=Decimal("0.1"))]
    _assert_matches_both_references(prod, bars, evs)
    assert prod.loc[1, "daily_total_return"] == pytest.approx(0.0, abs=1e-14)


def test_case_g_stock_dividend() -> None:
    """Case G: 110 -> 100, share ratio = 1.1, expected return = 0%."""
    d0, d1 = date(2024, 6, 3), date(2024, 6, 4)
    prices = _make_prices("G", [(d0, 110.0), (d1, 100.0)])
    ca = pd.DataFrame(
        [_make_action("G", CorporateActionEventType.STOCK_DIVIDEND.value, d1, ratio=1.1)]
    )
    prod = compute_adjusted_and_total_return_series(prices, ca)
    bars = [
        RefPriceBar(d0, Decimal("110"), Decimal("110"), Decimal("110"), Decimal("110")),
        RefPriceBar(d1, Decimal("100"), Decimal("100"), Decimal("100"), Decimal("100")),
    ]
    evs = [RefEvent(d1, "STOCK_DIVIDEND", shares_after_per_old_share=Decimal("1.1"))]
    _assert_matches_both_references(prod, bars, evs)
    assert prod.loc[1, "daily_total_return"] == pytest.approx(0.0, abs=1e-14)


def test_case_h_combined_event() -> None:
    """Case H: 100 -> 24, share ratio = 4, cash per old share = 4, expected return = 0%."""
    d0, d1 = date(2024, 6, 3), date(2024, 6, 4)
    prices = _make_prices("H", [(d0, 100.0), (d1, 24.0)])
    ca = pd.DataFrame(
        [
            _make_action("H", CorporateActionEventType.STOCK_SPLIT.value, d1, ratio=4.0),
            _make_action("H", CorporateActionEventType.CASH_DIVIDEND.value, d1, cash=4.0),
        ]
    )
    prod = compute_adjusted_and_total_return_series(prices, ca)
    bars = [
        RefPriceBar(d0, Decimal("100"), Decimal("100"), Decimal("100"), Decimal("100")),
        RefPriceBar(d1, Decimal("24"), Decimal("24"), Decimal("24"), Decimal("24")),
    ]
    evs = [
        RefEvent(d1, "STOCK_SPLIT", shares_after_per_old_share=Decimal("4")),
        RefEvent(d1, "CASH_DIVIDEND", cash_per_old_share=Decimal("4")),
    ]
    _assert_matches_both_references(prod, bars, evs)
    assert prod.loc[1, "daily_total_return"] == pytest.approx(0.0, abs=1e-14)


def test_case_i_multiday_cash_dividend() -> None:
    """Case I: 100 -> 95 -> 100, cash dividend = 5 on day 2, expected TRI = 105.26315789473684."""
    d0, d1, d2 = date(2024, 6, 3), date(2024, 6, 4), date(2024, 6, 5)
    prices = _make_prices("I", [(d0, 100.0), (d1, 95.0), (d2, 100.0)])
    ca = pd.DataFrame(
        [_make_action("I", CorporateActionEventType.CASH_DIVIDEND.value, d1, cash=5.0)]
    )
    prod = compute_adjusted_and_total_return_series(prices, ca)
    bars = [
        RefPriceBar(d0, Decimal("100"), Decimal("100"), Decimal("100"), Decimal("100")),
        RefPriceBar(d1, Decimal("95"), Decimal("95"), Decimal("95"), Decimal("95")),
        RefPriceBar(d2, Decimal("100"), Decimal("100"), Decimal("100"), Decimal("100")),
    ]
    evs = [RefEvent(d1, "CASH_DIVIDEND", cash_per_old_share=Decimal("5"))]
    _assert_matches_both_references(prod, bars, evs)
    assert prod.loc[2, "total_return_index"] == pytest.approx(105.26315789473684, abs=1e-13)


def test_case_j_multiple_sequential_cash_dividends() -> None:
    """Case J: Multiple sequential cash dividends with reinvestment compounding."""
    days = [
        date(2024, 3, 15),
        date(2024, 3, 18),
        date(2024, 6, 12),
        date(2024, 6, 13),
        date(2024, 6, 14),
    ]
    closes = [100.0, 96.0, 108.0, 104.0, 110.0]
    prices = _make_prices("J", list(zip(days, closes, strict=True)))
    ca = pd.DataFrame(
        [
            _make_action("J", CorporateActionEventType.CASH_DIVIDEND.value, days[1], cash=4.0),
            _make_action("J", CorporateActionEventType.CASH_DIVIDEND.value, days[3], cash=6.0),
        ]
    )
    prod = compute_adjusted_and_total_return_series(prices, ca)
    bars = [
        RefPriceBar(d, Decimal(str(c)), Decimal(str(c)), Decimal(str(c)), Decimal(str(c)))
        for d, c in zip(days, closes, strict=True)
    ]
    evs = [
        RefEvent(days[1], "CASH_DIVIDEND", cash_per_old_share=Decimal("4")),
        RefEvent(days[3], "CASH_DIVIDEND", cash_per_old_share=Decimal("6")),
    ]
    _assert_matches_both_references(prod, bars, evs)


def test_case_k_multiple_sequential_stock_splits() -> None:
    """Case K: Multiple sequential stock splits (1-for-2 then 1-for-5 -> cumulative 10x)."""
    days = [date(2024, 1, 2), date(2024, 1, 3), date(2024, 1, 4), date(2024, 1, 5)]
    closes = [400.0, 210.0, 42.0, 44.1]
    prices = _make_prices("K", list(zip(days, closes, strict=True)))
    ca = pd.DataFrame(
        [
            _make_action("K", CorporateActionEventType.STOCK_SPLIT.value, days[1], ratio=2.0),
            _make_action("K", CorporateActionEventType.STOCK_SPLIT.value, days[2], ratio=5.0),
        ]
    )
    prod = compute_adjusted_and_total_return_series(prices, ca)
    bars = [
        RefPriceBar(d, Decimal(str(c)), Decimal(str(c)), Decimal(str(c)), Decimal(str(c)))
        for d, c in zip(days, closes, strict=True)
    ]
    evs = [
        RefEvent(days[1], "STOCK_SPLIT", shares_after_per_old_share=Decimal("2")),
        RefEvent(days[2], "STOCK_SPLIT", shares_after_per_old_share=Decimal("5")),
    ]
    _assert_matches_both_references(prod, bars, evs)
    assert prod.loc[3, "cum_share_factor"] == pytest.approx(10.0, abs=1e-14)
    assert prod.loc[3, "adj_close"] == pytest.approx(441.0, abs=1e-12)


def test_case_l_same_day_cash_and_stock_dividends() -> None:
    """Case L: Same-day cash dividend and stock dividend (Taiwan 2884 pattern)."""
    d0, d1, d2 = date(2024, 7, 23), date(2024, 7, 26), date(2024, 7, 29)
    prices = _make_prices("L", [(d0, 30.0), (d1, 26.5), (d2, 27.5)])
    ca = pd.DataFrame(
        [
            _make_action(
                "L", CorporateActionEventType.CASH_DIVIDEND.value, date(2024, 7, 25), cash=1.5
            ),
            _make_action(
                "L", CorporateActionEventType.STOCK_DIVIDEND.value, date(2024, 7, 25), ratio=1.05
            ),
        ]
    )
    prod = compute_adjusted_and_total_return_series(prices, ca)
    bars = [
        RefPriceBar(d0, Decimal("30"), Decimal("30"), Decimal("30"), Decimal("30")),
        RefPriceBar(d1, Decimal("26.5"), Decimal("26.5"), Decimal("26.5"), Decimal("26.5")),
        RefPriceBar(d2, Decimal("27.5"), Decimal("27.5"), Decimal("27.5"), Decimal("27.5")),
    ]
    evs = [
        RefEvent(date(2024, 7, 25), "CASH_DIVIDEND", cash_per_old_share=Decimal("1.5")),
        RefEvent(date(2024, 7, 25), "STOCK_DIVIDEND", shares_after_per_old_share=Decimal("1.05")),
    ]
    _assert_matches_both_references(prod, bars, evs)


def test_case_m_suspended_trading_across_single_corporate_action() -> None:
    """Case M1: Multi-day trading suspension across a 1-for-4 stock split (0050 pattern)."""
    days = [
        date(2025, 6, 10),
        date(2025, 6, 11),
        date(2025, 6, 12),
        date(2025, 6, 18),
        date(2025, 6, 19),
    ]
    closes: list[float | None] = [200.0, None, None, 51.0, 52.0]
    prices = _make_prices("M1", list(zip(days, closes, strict=True)))
    ca = pd.DataFrame(
        [
            _make_action(
                "M1", CorporateActionEventType.STOCK_SPLIT.value, date(2025, 6, 18), ratio=4.0
            )
        ]
    )
    prod = compute_adjusted_and_total_return_series(prices, ca)
    bars = [
        RefPriceBar(
            d,
            None if c is None else Decimal(str(c)),
            None if c is None else Decimal(str(c)),
            None if c is None else Decimal(str(c)),
            None if c is None else Decimal(str(c)),
        )
        for d, c in zip(days, closes, strict=True)
    ]
    evs = [RefEvent(date(2025, 6, 18), "STOCK_SPLIT", shares_after_per_old_share=Decimal("4"))]
    _assert_matches_both_references(prod, bars, evs)
    assert prod.loc[1, "adjustment_status"] == PriceAdjustmentStatus.MISSING_PRICE.value
    assert prod.loc[3, "daily_total_return"] == pytest.approx(0.02, abs=1e-14)


def test_case_m2_suspended_trading_across_sequential_split_then_dividend() -> None:
    """Case M2 (Audit P1-2B): Split on d_a then cash dividend on d_b > d_a during suspension.

    Holding 1 share at close=200 on d0:
    - On d1 (suspended): 1-for-2 split -> investor now holds 2 post-split shares.
    - On d2 (resumption): cash dividend = 3.0 TWD per share entering d2 (= 6.0 per d0 share).
    - If d2 close = 97.0, investor wealth = 2 * 97.0 + 2 * 3.0 = 200.0 (0% return).
    Production ``_combine_interval_events`` sums cash (3.0) without scaling by prior split (2x).
    """
    d0, d1, d2 = date(2024, 6, 3), date(2024, 6, 4), date(2024, 6, 5)
    prices = _make_prices("M2", [(d0, 200.0), (d1, None), (d2, 97.0)])
    ca = pd.DataFrame(
        [
            _make_action("M2", CorporateActionEventType.STOCK_SPLIT.value, d1, ratio=2.0),
            _make_action("M2", CorporateActionEventType.CASH_DIVIDEND.value, d2, cash=3.0),
        ]
    )
    prod = compute_adjusted_and_total_return_series(prices, ca)
    bars = [
        RefPriceBar(d0, Decimal("200"), Decimal("200"), Decimal("200"), Decimal("200")),
        RefPriceBar(d1, None, None, None, None),
        RefPriceBar(d2, Decimal("97"), Decimal("97"), Decimal("97"), Decimal("97")),
    ]
    evs = [
        RefEvent(d1, "STOCK_SPLIT", shares_after_per_old_share=Decimal("2")),
        RefEvent(d2, "CASH_DIVIDEND", cash_per_old_share=Decimal("3")),
    ]
    _assert_matches_both_references(prod, bars, evs)


def test_case_n_missing_event_day_price() -> None:
    """Case N: Missing price on ex-date flags MISSING_EX_DATE_PRICE and applies on resumption."""
    d0, d1, d2 = date(2024, 8, 1), date(2024, 8, 2), date(2024, 8, 5)
    prices = _make_prices("N", [(d0, 100.0), (d1, None), (d2, 95.0)])
    ca = pd.DataFrame(
        [_make_action("N", CorporateActionEventType.CASH_DIVIDEND.value, d1, cash=5.0)]
    )
    prod = compute_adjusted_and_total_return_series(prices, ca)
    bars = [
        RefPriceBar(d0, Decimal("100"), Decimal("100"), Decimal("100"), Decimal("100")),
        RefPriceBar(d1, None, None, None, None),
        RefPriceBar(d2, Decimal("95"), Decimal("95"), Decimal("95"), Decimal("95")),
    ]
    evs = [RefEvent(d1, "CASH_DIVIDEND", cash_per_old_share=Decimal("5"))]
    _assert_matches_both_references(prod, bars, evs)
    assert prod.loc[1, "adjustment_status"] == PriceAdjustmentStatus.MISSING_EX_DATE_PRICE.value
    assert prod.loc[2, "adjustment_status"] == PriceAdjustmentStatus.VALID.value


@pytest.mark.parametrize(
    ("ev_type", "cash", "ratio", "val_status", "expected_status"),
    [
        (
            CorporateActionEventType.CAPITAL_REDUCTION.value,
            None,
            None,
            CorporateActionValidationStatus.UNSUPPORTED_MISSING_TERMS.value,
            PriceAdjustmentStatus.UNSUPPORTED_CORPORATE_ACTION.value,
        ),
        (
            CorporateActionEventType.RIGHTS_ISSUE.value,
            0.0,
            1.0,
            CorporateActionValidationStatus.UNSUPPORTED_EVENT_TYPE.value,
            PriceAdjustmentStatus.UNSUPPORTED_CORPORATE_ACTION.value,
        ),
        (
            CorporateActionEventType.MERGER.value,
            0.0,
            1.0,
            CorporateActionValidationStatus.UNSUPPORTED_EVENT_TYPE.value,
            PriceAdjustmentStatus.UNSUPPORTED_CORPORATE_ACTION.value,
        ),
        (
            CorporateActionEventType.CASH_DIVIDEND.value,
            -5.0,
            1.0,
            CorporateActionValidationStatus.INVALID.value,
            PriceAdjustmentStatus.INVALID_EVENT.value,
        ),
    ],
)
def test_case_o_unsupported_or_invalid_corporate_actions(
    ev_type: str,
    cash: float | None,
    ratio: float | None,
    val_status: str,
    expected_status: str,
) -> None:
    """Case O: Unsupported/invalid actions explicitly flag status and enforce segmented contract.

    Contract (EXP002A.1):
    - Event day d1 ALWAYS remains invalid (is_adjustment_valid=False, tri_segment_id=-1,
      TRI=NaN, raw_close immutable).
    - Known UNSUPPORTED corporate actions (CAPITAL_REDUCTION missing terms, RIGHTS_ISSUE):
      next trustworthy bar d2 opens a new segment (tri_segment_id=1, TRI=100.0,
      daily_total_return=NaN, tr_open_exit=NaN), and cross-segment d0->d2 return is blocked.
    - MERGER without verified corporate identity continuity MUST NOT silently resume as a
      verified same-entity segment (preserved as audit finding check).
    - INVALID financial terms (negative cash dividend) NEVER auto-resume (d2 remains
      INVALID_EVENT, tri_segment_id=-1, TRI=NaN).
    """
    d0, d1, d2 = date(2024, 8, 14), date(2024, 8, 26), date(2024, 8, 27)
    prices = _make_prices("O", [(d0, 15.0), (d1, 17.0), (d2, 16.5)])
    ca = pd.DataFrame(
        [_make_action("O", ev_type, d1, cash=cash, ratio=ratio, validation_status=val_status)]
    )
    prod = compute_adjusted_and_total_return_series(prices, ca)
    bars = [
        RefPriceBar(d0, Decimal("15"), Decimal("15"), Decimal("15"), Decimal("15")),
        RefPriceBar(d1, Decimal("17"), Decimal("17"), Decimal("17"), Decimal("17")),
        RefPriceBar(d2, Decimal("16.5"), Decimal("16.5"), Decimal("16.5"), Decimal("16.5")),
    ]
    is_invalid = val_status == CorporateActionValidationStatus.INVALID.value
    # MERGER breaks corporate entity identity continuity unless explicitly verified ->
    # do NOT allow silent auto-recovery into a new segment on the same ticker.
    allow_recovery_ref = ev_type != CorporateActionEventType.MERGER.value
    evs = [
        RefEvent(
            d1,
            ev_type,
            cash_per_old_share=None,
            shares_after_per_old_share=None,
            supported=False,
            is_invalid=is_invalid,
        )
    ]
    _assert_matches_both_references(prod, bars, evs, allow_segment_recovery=allow_recovery_ref)
    assert prod.loc[1, "adjustment_status"] == expected_status
    assert bool(prod.loc[1, "is_adjustment_valid"]) is False
    assert int(prod.loc[1, "tri_segment_id"]) == -1
    assert prod.loc[1, "raw_close"] == pytest.approx(17.0)

    # Cross-segment return d0 -> d2 MUST ALWAYS be invalid regardless of recovery
    ret_cross, ok_cross, reason_cross = compute_tri_window_return(
        prod.loc[0, "total_return_index"],
        prod.loc[2, "total_return_index"],
        prod.loc[0, "tri_segment_id"],
        prod.loc[2, "tri_segment_id"],
    )
    assert not ok_cross
    assert np.isnan(ret_cross)
    if not is_invalid and allow_recovery_ref:
        assert reason_cross == HoldingPeriodReturnStatus.CROSS_SEGMENT_DISCONTINUITY.value
        assert int(prod.loc[2, "tri_segment_id"]) == 1
        assert float(prod.loc[2, "total_return_index"]) == pytest.approx(100.0, abs=1e-12)
        assert pd.isna(prod.loc[2, "daily_total_return"])
        assert pd.isna(prod.loc[2, "tr_open_exit"])
    else:
        assert int(prod.loc[2, "tri_segment_id"]) == -1
        assert bool(prod.loc[2, "is_adjustment_valid"]) is False
        assert pd.isna(prod.loc[2, "total_return_index"])


def test_tr_open_ex_date_open_to_open_return_accuracy() -> None:
    """Audit defect probe: Buying at ex-date OPEN (O_t=95) gets NO ex-date dividend (C_t=5).

    If close_prev=100, ex-date open=95, ex-date close=100, next-day open=100:
    True return from ex-date open (95) to next-day open (100) is 100/95 - 1 = +5.26315789%,
    NOT +5.00% (which production tr_open produces by crediting C_t=5 to tr_open[t]).
    """
    d0, d1, d2 = date(2024, 6, 3), date(2024, 6, 4), date(2024, 6, 5)
    prices = _make_prices("OPEN", [(d0, 100.0, 100.0), (d1, 95.0, 100.0), (d2, 100.0, 100.0)])
    ca = pd.DataFrame(
        [_make_action("OPEN", CorporateActionEventType.CASH_DIVIDEND.value, d1, cash=5.0)]
    )
    prod = compute_adjusted_and_total_return_series(prices, ca)

    # Investor entering at d1 OPEN (ex-dividend) pays 95 and exits at d2 OPEN for 100 (+5.263158%)
    expected_ex_open_to_next_open = 100.0 / 95.0 - 1.0
    actual_ratio_return = float(prod.loc[2, "tr_open"] / prod.loc[1, "tr_open"] - 1.0)
    assert actual_ratio_return == pytest.approx(expected_ex_open_to_next_open, rel=1e-12), (
        f"tr_open open-to-open return on ex-date entry corrupted: "
        f"got {actual_ratio_return:.8%}, expected {expected_ex_open_to_next_open:.8%}"
    )
