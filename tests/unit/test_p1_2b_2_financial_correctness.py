"""Independent Phase 1.2B.2 financial correctness, provider semantics, and randomized tests.

Covers all mandatory requirements from Phase 1.2B.2 Sections 3, 5, 6, 7, and 8:
- Section 3: Open-to-open golden cases A through K (AUDIT-1.2B-004)
- Section 5: Sequential corporate action golden cases A through I (AUDIT-1.2B-007)
- Section 6: Provider financial semantics — distinct cash/stock dates, par-value handling,
  historical par-value changes, and capital reduction symbols=None capability propagation
  (AUDIT-1.2B-009)
- Section 7: 7-state valuation semantics across FinMind/TWSE/TPEx/unknown, raw value
  preservation, and safe PIT loading of INVALID corporate actions (AUDIT-1.2B-010)
- Section 8: >= 1,000 deterministic randomized scenarios verified against an independent
  50-digit Decimal scalar reference (zero reuse of production composition logic)
"""

from __future__ import annotations

import random
from datetime import date, datetime, timedelta
from decimal import Decimal, getcontext
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from twquant.data.adjustments import (
    HoldingPeriodReturnStatus,
    PriceAdjustmentStatus,
    compose_chronological_events,
    compute_adjusted_and_total_return_series,
    compute_incremental_adjusted_and_total_return,
    compute_open_to_open_holding_return,
)
from twquant.data.calendar import TaiwanTradingCalendar
from twquant.data.corporate_actions import (
    CorporateActionEventType,
    CorporateActionValidationStatus,
    ValuationMetricStatus,
    classify_valuation_metric,
    compute_event_id,
    convert_stock_dividend_twd_to_share_ratio,
    parse_tw_par_value,
)
from twquant.data.coverage import (
    FULL_CORPORATE_ACTION_CAPABILITIES,
    CoverageStatus,
    evaluate_symbol_coverage,
)
from twquant.data.loader import PointInTimeDataLoader
from twquant.data.providers import DataProviderError, FinMindProvider, TPExProvider, TWSEProvider
from twquant.data.schemas import DatasetName, StorageTier
from twquant.data.storage import ParquetDuckDBStorage
from twquant.data.sync import DataSyncPipeline
from twquant.domain import TAIPEI_TZ, Currency, MarketDataView


def _tpe(y: int, m: int, d: int, hh: int = 13, mm: int = 30) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=TAIPEI_TZ)


def _bars_df(
    symbol: str,
    rows: list[tuple[date, float | None, float | None, bool]],
    *,
    market: str = "TWSE",
) -> pd.DataFrame:
    """Build price bars from ``(date, open, close, is_halted)`` tuples."""
    recs: list[dict[str, Any]] = []
    for d, o, c, halted in rows:
        o_val = float("nan") if o is None else float(o)
        c_val = float("nan") if c is None else float(c)
        hi = float("nan") if (o is None or c is None) else max(o_val, c_val)
        lo = float("nan") if (o is None or c is None) else min(o_val, c_val)
        recs.append(
            {
                "date": d,
                "symbol": symbol,
                "open": o_val,
                "high": hi,
                "low": lo,
                "close": c_val,
                "volume": 0 if halted else 100_000,
                "turnover": 0.0 if (halted or c is None) else c_val * 100_000.0,
                "is_halted": halted,
                "trading_status": "SUSPENDED"
                if halted
                else ("NO_TRADE" if c is None else "TRADING"),
                "currency": Currency.TWD.value,
                "market": market,
                "research_eligible": True,
                "available_at": _tpe(d.year, d.month, d.day, 13, 30),
            }
        )
    return pd.DataFrame(recs)


def _ca_row(
    symbol: str,
    event_type: str,
    ex_date: date,
    *,
    cash: float | None = 0.0,
    ratio: float | None = 1.0,
    available_at: datetime | None = None,
    revision: int = 0,
    source: str = "finmind",
    validation_status: str = CorporateActionValidationStatus.VERIFIED.value,
    notes: str | None = None,
) -> dict[str, Any]:
    avail = (
        available_at
        if available_at is not None
        else _tpe(ex_date.year, ex_date.month, ex_date.day, 9, 0)
    )
    return {
        "event_id": compute_event_id(symbol, event_type, ex_date),
        "symbol": symbol,
        "event_type": event_type,
        "action_type": event_type,
        "announcement_at": avail,
        "available_at": avail,
        "effective_date": ex_date,
        "ex_date": ex_date,
        "payment_date": None,
        "cash_per_old_share": cash,
        "shares_after_per_old_share": ratio,
        "cash_per_share": cash,
        "share_ratio": ratio,
        "currency": Currency.TWD.value,
        "source": source,
        "source_event_id": f"{symbol}:{ex_date.isoformat()}:{event_type}:r{revision}",
        "revision": revision,
        "validation_status": validation_status,
        "notes": notes,
    }


# =============================================================================
# Independent 50-digit Decimal Reference (Zero Production Code Reuse)
# =============================================================================


def _independent_decimal_close_and_open_reference(
    bars: list[tuple[date, Decimal | None, Decimal | None, bool]],
    events: list[tuple[date, str, Decimal | None, Decimal | None, bool]],
    *,
    entry_date: date,
    exit_date: date,
) -> tuple[dict[date, Decimal | None], Decimal | None]:
    """Independent 50-digit Decimal reference for close-to-close TRI & open-to-open return.

    Events tuple: ``(ex_date, event_type, cash_per_entering_share, share_ratio, is_supported)``.
    Completely independent of production ``compose_chronological_events`` and ``adjustments.py``.
    """
    getcontext().prec = 50
    by_day_events: dict[date, list[tuple[str, Decimal | None, Decimal | None, bool]]] = {}
    for ev_d, ev_t, cash, ratio, sup in events:
        by_day_events.setdefault(ev_d, []).append((ev_t, cash, ratio, sup))

    # 1. Close-to-close TRI (base 100) via direct investor share-and-cash tracking
    #    Supports segmented recovery (EXP002A.1) when allow_segment_recovery=True.
    tri_by_date: dict[date, Decimal | None] = {}
    seg_by_date: dict[date, int] = {}
    prev_close_date: date | None = None
    shares_cc: Decimal | None = None
    cur_seg = -1
    awaiting_restart = False

    for d, _o, c, halted in bars:
        if halted or c is None or c <= 0:
            tri_by_date[d] = None
            seg_by_date[d] = -1
            continue
        if prev_close_date is None or awaiting_restart:
            if prev_close_date is not None and awaiting_restart:
                # Check whether an unsupported event occurred in (prev_close_date, d]
                ev_dates_r = sorted(ed for ed in by_day_events if prev_close_date < ed <= d)
                has_unsup_r = any(
                    not sup or cash is None or ratio is None
                    for ed in ev_dates_r
                    for _, cash, ratio, sup in by_day_events[ed]
                )
                if has_unsup_r:
                    tri_by_date[d] = None
                    seg_by_date[d] = -1
                    prev_close_date = d
                    continue
            cur_seg += 1
            awaiting_restart = False
            shares_cc = Decimal("100") / c
            tri_by_date[d] = Decimal("100")
            seg_by_date[d] = cur_seg
            prev_close_date = d
            continue

        assert shares_cc is not None
        uninvested_cash = Decimal("0")
        ev_dates = sorted(ed for ed in by_day_events if prev_close_date < ed <= d)
        hit_unsup = False
        for ed in ev_dates:
            day_evs = by_day_events[ed]
            if any(not sup or cash is None or ratio is None for _, cash, ratio, sup in day_evs):
                hit_unsup = True
                break
            # Same-day events share the share count entering ed
            day_cash = sum((cash for _, cash, _, _ in day_evs if cash is not None), Decimal("0"))
            day_ratio = Decimal("1")
            for _, _, ratio, _ in day_evs:
                assert ratio is not None
                day_ratio *= ratio
            uninvested_cash += shares_cc * day_cash
            shares_cc = shares_cc * day_ratio

        if hit_unsup:
            awaiting_restart = True
            shares_cc = None
            tri_by_date[d] = None
            seg_by_date[d] = -1
            prev_close_date = d
            continue

        # Gross reinvestment of accumulated cash at valid close c
        shares_cc = shares_cc + uninvested_cash / c
        tri_by_date[d] = shares_cc * c
        seg_by_date[d] = cur_seg
        prev_close_date = d

    # 2. Open-to-open holding period return over (entry_date, exit_date]
    bar_map = {d: (o, c, halted) for d, o, c, halted in bars}
    if entry_date not in bar_map or exit_date not in bar_map:
        return tri_by_date, None
    eo, _ec, e_halted = bar_map[entry_date]
    xo, _xc, x_halted = bar_map[exit_date]
    if e_halted or eo is None or eo <= 0:
        return tri_by_date, None
    if entry_date == exit_date:
        return tri_by_date, Decimal("1")
    if x_halted or xo is None or xo <= 0:
        return tri_by_date, None

    shares_oo = Decimal("1") / eo
    anchor = entry_date
    mid_dates = sorted(d for d in bar_map if entry_date < d < exit_date)
    for md in mid_dates:
        _mo, mc, m_halted = bar_map[md]
        if m_halted or mc is None or mc <= 0:
            continue
        uninvested = Decimal("0")
        for ed in sorted(ed for ed in by_day_events if anchor < ed <= md):
            day_evs = by_day_events[ed]
            if any(not sup or cash is None or ratio is None for _, cash, ratio, sup in day_evs):
                return tri_by_date, None
            day_cash = sum((cash for _, cash, _, _ in day_evs if cash is not None), Decimal("0"))
            day_ratio = Decimal("1")
            for _, _, ratio, _ in day_evs:
                assert ratio is not None
                day_ratio *= ratio
            uninvested += shares_oo * day_cash
            shares_oo *= day_ratio
        shares_oo += uninvested / mc
        anchor = md

    exit_cash = Decimal("0")
    for ed in sorted(ed for ed in by_day_events if anchor < ed <= exit_date):
        day_evs = by_day_events[ed]
        if any(not sup or cash is None or ratio is None for _, cash, ratio, sup in day_evs):
            return tri_by_date, None
        day_cash = sum((cash for _, cash, _, _ in day_evs if cash is not None), Decimal("0"))
        day_ratio = Decimal("1")
        for _, _, ratio, _ in day_evs:
            assert ratio is not None
            day_ratio *= ratio
        exit_cash += shares_oo * day_cash
        shares_oo *= day_ratio

    oo_gross = shares_oo * xo + exit_cash
    return tri_by_date, oo_gross


# =============================================================================
# Section 3: Open-to-Open Golden Cases A through K (AUDIT-1.2B-004)
# =============================================================================


def test_open_to_open_golden_cases_a_through_k() -> None:
    """Verify all 11 open-to-open holding-period golden cases A-K independently."""
    d0 = date(2024, 6, 3)
    d1 = date(2024, 6, 4)
    d2 = date(2024, 6, 5)
    d3 = date(2024, 6, 6)

    # Case A: Entry on ex-dividend date (prev_close=100, open=95, cash=5, close=100, next_open=100)
    prices_a = _bars_df(
        "A", [(d0, 100.0, 100.0, False), (d1, 95.0, 100.0, False), (d2, 100.0, 100.0, False)]
    )
    ca_a = pd.DataFrame([_ca_row("A", CorporateActionEventType.CASH_DIVIDEND.value, d1, cash=5.0)])
    res_a = compute_open_to_open_holding_return(
        prices_a, ca_a, symbol="A", entry_date=d1, exit_date=d2
    )
    assert res_a.is_valid
    assert res_a.net_return == pytest.approx(100.0 / 95.0 - 1.0, rel=1e-13)
    assert res_a.applied_event_ids == ()
    # Also matches tr_open_exit[d2] / tr_open_entry[d1] - 1
    tr_a = compute_adjusted_and_total_return_series(prices_a, ca_a)
    assert float(tr_a.loc[2, "tr_open_exit"] / tr_a.loc[1, "tr_open_entry"] - 1.0) == pytest.approx(
        100.0 / 95.0 - 1.0, rel=1e-13
    )

    # Case B: Exit on ex-dividend date (entry_open=100, exit_open=95, cash=5 -> gross=1.0)
    res_b = compute_open_to_open_holding_return(
        prices_a, ca_a, symbol="A", entry_date=d0, exit_date=d1
    )
    assert res_b.is_valid
    assert res_b.gross_return == pytest.approx(1.0, rel=1e-13)
    assert res_b.net_return == pytest.approx(0.0, abs=1e-13)
    assert float(tr_a.loc[1, "tr_open_exit"] / tr_a.loc[0, "tr_open_entry"]) == pytest.approx(
        1.0, rel=1e-13
    )

    # Case C: Dividend strictly inside holding period (d0 O=100 -> d1 div=5 C=98 -> d2 O=100)
    # Independent calc: buy 1/100 shares at d0 open=100; at d1 close=98 reinvest 5/100 cash ->
    # shares = 0.01 * (98 + 5) / 98 = 1.03 / 98; exit d2 open=100 -> gross = 103 / 98
    prices_c = _bars_df(
        "C", [(d0, 100.0, 102.0, False), (d1, 96.0, 98.0, False), (d2, 100.0, 101.0, False)]
    )
    ca_c = pd.DataFrame([_ca_row("C", CorporateActionEventType.CASH_DIVIDEND.value, d1, cash=5.0)])
    res_c = compute_open_to_open_holding_return(
        prices_c, ca_c, symbol="C", entry_date=d0, exit_date=d2
    )
    assert res_c.is_valid
    assert res_c.gross_return == pytest.approx(103.0 / 98.0, rel=1e-13)
    tr_c = compute_adjusted_and_total_return_series(prices_c, ca_c)
    assert float(tr_c.loc[2, "tr_open_exit"] / tr_c.loc[0, "tr_open_entry"]) == pytest.approx(
        103.0 / 98.0, rel=1e-13
    )

    # Case D: Split on entry date (d1 open=50 already post-4x-split; d2 open=55 -> +10%, not 4.4x)
    prices_d = _bars_df(
        "D", [(d0, 200.0, 200.0, False), (d1, 50.0, 52.0, False), (d2, 55.0, 55.0, False)]
    )
    ca_d = pd.DataFrame([_ca_row("D", CorporateActionEventType.STOCK_SPLIT.value, d1, ratio=4.0)])
    res_d = compute_open_to_open_holding_return(
        prices_d, ca_d, symbol="D", entry_date=d1, exit_date=d2
    )
    assert res_d.is_valid
    assert res_d.gross_return == pytest.approx(55.0 / 50.0, rel=1e-13)
    assert res_d.applied_event_ids == ()

    # Case E: Split on exit date (d0 open=200 -> d1 open=50 with 4x split -> gross=1.0)
    res_e = compute_open_to_open_holding_return(
        prices_d, ca_d, symbol="D", entry_date=d0, exit_date=d1
    )
    assert res_e.is_valid
    assert res_e.gross_return == pytest.approx(1.0, rel=1e-13)

    # Case F: Multiple events inside holding period (d1 split 2x, d2 div 3 during halt, d3 open 97)
    # Enter d0 open=200 -> d1 split 2x -> d2 div 3/post-split share (= 6/orig) -> exit d3 open=97:
    # exit d3 open=97: (2 * 97 + 2 * 3) / 200 = 1.0
    prices_f = _bars_df(
        "F",
        [
            (d0, 200.0, 200.0, False),
            (d1, None, None, True),
            (d2, None, None, True),
            (d3, 97.0, 97.0, False),
        ],
    )
    ca_f = pd.DataFrame(
        [
            _ca_row("F", CorporateActionEventType.STOCK_SPLIT.value, d1, ratio=2.0),
            _ca_row("F", CorporateActionEventType.CASH_DIVIDEND.value, d2, cash=3.0),
        ]
    )
    res_f = compute_open_to_open_holding_return(
        prices_f, ca_f, symbol="F", entry_date=d0, exit_date=d3
    )
    assert res_f.is_valid
    assert res_f.gross_return == pytest.approx(1.0, rel=1e-13)

    # Case G: Missing entry or exit price
    prices_g = _bars_df(
        "G", [(d0, None, 100.0, False), (d1, 100.0, 100.0, False), (d2, None, 100.0, False)]
    )
    res_g_entry = compute_open_to_open_holding_return(
        prices_g, None, symbol="G", entry_date=d0, exit_date=d1
    )
    assert not res_g_entry.is_valid
    assert res_g_entry.status == HoldingPeriodReturnStatus.MISSING_ENTRY_PRICE.value
    assert pd.isna(res_g_entry.gross_return)
    res_g_exit = compute_open_to_open_holding_return(
        prices_g, None, symbol="G", entry_date=d1, exit_date=d2
    )
    assert not res_g_exit.is_valid
    assert res_g_exit.status == HoldingPeriodReturnStatus.MISSING_EXIT_PRICE.value

    # Case H: Entry or exit during suspension
    prices_h = _bars_df(
        "H", [(d0, None, None, True), (d1, 100.0, 100.0, False), (d2, None, None, True)]
    )
    res_h_entry = compute_open_to_open_holding_return(
        prices_h, None, symbol="H", entry_date=d0, exit_date=d1
    )
    assert not res_h_entry.is_valid
    assert res_h_entry.status == HoldingPeriodReturnStatus.SUSPENDED_ENTRY.value
    res_h_exit = compute_open_to_open_holding_return(
        prices_h, None, symbol="H", entry_date=d1, exit_date=d2
    )
    assert not res_h_exit.is_valid
    assert res_h_exit.status == HoldingPeriodReturnStatus.SUSPENDED_EXIT.value

    # Case I: Unsupported event inside holding period -> NaN; BEFORE entry_date -> does NOT pollute!
    prices_i = _bars_df(
        "I",
        [
            (d0, 100.0, 100.0, False),
            (d1, 90.0, 90.0, False),
            (d2, 92.0, 92.0, False),
            (d3, 96.6, 96.6, False),
        ],
    )
    ca_i = pd.DataFrame(
        [
            _ca_row(
                "I",
                CorporateActionEventType.RIGHTS_ISSUE.value,
                d1,
                cash=None,
                ratio=None,
                validation_status=CorporateActionValidationStatus.UNSUPPORTED_EVENT_TYPE.value,
            )
        ]
    )
    res_i_inside = compute_open_to_open_holding_return(
        prices_i, ca_i, symbol="I", entry_date=d0, exit_date=d2
    )
    assert not res_i_inside.is_valid
    assert res_i_inside.status == HoldingPeriodReturnStatus.UNSUPPORTED_CORPORATE_ACTION.value
    assert pd.isna(res_i_inside.gross_return)
    res_i_after = compute_open_to_open_holding_return(
        prices_i, ca_i, symbol="I", entry_date=d2, exit_date=d3
    )
    assert res_i_after.is_valid
    assert res_i_after.net_return == pytest.approx(96.6 / 92.0 - 1.0, rel=1e-13)

    # Case J: Zero-length holding period (entry == exit -> 1.0 / 0.0; exit < entry raises)
    res_j = compute_open_to_open_holding_return(
        prices_c, ca_c, symbol="C", entry_date=d1, exit_date=d1
    )
    assert res_j.is_valid
    assert res_j.gross_return == 1.0 and res_j.net_return == 0.0
    with pytest.raises(ValueError, match="exit_date"):
        compute_open_to_open_holding_return(prices_c, ca_c, symbol="C", entry_date=d2, exit_date=d1)

    # Case K: Different lookback windows with identical entry/exit observations -> identical result
    d_pre = date(2024, 5, 31)
    d_post = date(2024, 6, 7)
    prices_wide = _bars_df(
        "C",
        [
            (d_pre, 80.0, 82.0, False),
            (d0, 100.0, 102.0, False),
            (d1, 96.0, 98.0, False),
            (d2, 100.0, 101.0, False),
            (d_post, 120.0, 125.0, False),
        ],
    )
    res_wide = compute_open_to_open_holding_return(
        prices_wide, ca_c, symbol="C", entry_date=d0, exit_date=d2
    )
    assert res_wide.gross_return == res_c.gross_return
    assert res_wide.net_return == res_c.net_return

    # Future holding-period labels MUST NOT be exposed on MarketDataView
    assert not hasattr(MarketDataView, "forward_returns")
    assert not hasattr(MarketDataView, "future_labels")


# =============================================================================
# Section 5: Sequential Event Golden Cases A through I (AUDIT-1.2B-007)
# =============================================================================


def test_sequential_events_golden_cases_a_through_i() -> None:
    """Verify sequential corporate action composition cases A-I & incremental/full parity."""
    d0 = date(2024, 6, 3)
    d1 = date(2024, 6, 4)
    d2 = date(2024, 6, 5)
    d3 = date(2024, 6, 6)
    d4 = date(2024, 6, 7)

    # Case A: Split (d1, 2x) then dividend (d2, 3/post-split share) during halt, resume d3=97
    prices_a = _bars_df(
        "SEQA",
        [
            (d0, 200.0, 200.0, False),
            (d1, None, None, True),
            (d2, None, None, True),
            (d3, 97.0, 97.0, False),
        ],
    )
    ca_a = pd.DataFrame(
        [
            _ca_row("SEQA", CorporateActionEventType.STOCK_SPLIT.value, d1, ratio=2.0),
            _ca_row("SEQA", CorporateActionEventType.CASH_DIVIDEND.value, d2, cash=3.0),
        ]
    )
    res_a = compute_adjusted_and_total_return_series(prices_a, ca_a)
    assert float(res_a.loc[3, "share_adj_factor"]) == pytest.approx(2.0, abs=1e-13)
    assert float(res_a.loc[3, "cash_distribution"]) == pytest.approx(6.0, abs=1e-13)
    assert float(res_a.loc[3, "daily_total_return"]) == pytest.approx(0.0, abs=1e-13)
    assert float(res_a.loc[3, "total_return_index"]) == pytest.approx(100.0, abs=1e-13)

    # Case B: Dividend (d1, 3) followed by split (d2, 2x) -> cash is 3 (NOT 6!); order matters!
    # Final value on d3 close=98.5: 2 * 98.5 + 1 * 3 = 200 -> 0% return!
    prices_b = _bars_df(
        "SEQB",
        [
            (d0, 200.0, 200.0, False),
            (d1, None, None, True),
            (d2, None, None, True),
            (d3, 98.5, 98.5, False),
        ],
    )
    ca_b = pd.DataFrame(
        [
            _ca_row("SEQB", CorporateActionEventType.CASH_DIVIDEND.value, d1, cash=3.0),
            _ca_row("SEQB", CorporateActionEventType.STOCK_SPLIT.value, d2, ratio=2.0),
        ]
    )
    res_b = compute_adjusted_and_total_return_series(prices_b, ca_b)
    assert float(res_b.loc[3, "cash_distribution"]) == pytest.approx(3.0, abs=1e-13)
    assert float(res_b.loc[3, "daily_total_return"]) == pytest.approx(0.0, abs=1e-13)

    # Case C: Multiple sequential splits across suspension (1:2 then 1:3 = 6x; 300 -> 50 => 0%)
    prices_c = _bars_df(
        "SEQC",
        [
            (d0, 300.0, 300.0, False),
            (d1, None, None, True),
            (d2, None, None, True),
            (d3, 50.0, 50.0, False),
        ],
    )
    ca_c = pd.DataFrame(
        [
            _ca_row("SEQC", CorporateActionEventType.STOCK_SPLIT.value, d1, ratio=2.0),
            _ca_row("SEQC", CorporateActionEventType.STOCK_SPLIT.value, d2, ratio=3.0),
        ]
    )
    res_c = compute_adjusted_and_total_return_series(prices_c, ca_c)
    assert float(res_c.loc[3, "share_adj_factor"]) == pytest.approx(6.0, abs=1e-13)
    assert float(res_c.loc[3, "daily_total_return"]) == pytest.approx(0.0, abs=1e-13)

    # Case D: Split (4x) followed by reverse split (0.5x) -> net 2x (100 -> 50 => 0%)
    prices_d = _bars_df(
        "SEQD",
        [
            (d0, 100.0, 100.0, False),
            (d1, None, None, True),
            (d2, None, None, True),
            (d3, 50.0, 50.0, False),
        ],
    )
    ca_d = pd.DataFrame(
        [
            _ca_row("SEQD", CorporateActionEventType.STOCK_SPLIT.value, d1, ratio=4.0),
            _ca_row("SEQD", CorporateActionEventType.REVERSE_SPLIT.value, d2, ratio=0.5),
        ]
    )
    res_d = compute_adjusted_and_total_return_series(prices_d, ca_d)
    assert float(res_d.loc[3, "share_adj_factor"]) == pytest.approx(2.0, abs=1e-13)
    assert float(res_d.loc[3, "daily_total_return"]) == pytest.approx(0.0, abs=1e-13)

    # Case E: Multiple dividends across suspension with split between them (no fake reinvest price)
    # Start 1 share @ 100: d1 div 2 (+2) -> d2 split 2x (2 sh) -> d3 div 1.5/sh (+3)
    # Total cash = 2 + 3 = 5; resume d4 close = 47.5 -> 2*47.5 + 5 = 100 -> 0% return!
    prices_e = _bars_df(
        "SEQE",
        [
            (d0, 100.0, 100.0, False),
            (d1, None, None, True),
            (d2, None, None, True),
            (d3, None, None, True),
            (d4, 47.5, 47.5, False),
        ],
    )
    ca_e = pd.DataFrame(
        [
            _ca_row("SEQE", CorporateActionEventType.CASH_DIVIDEND.value, d1, cash=2.0),
            _ca_row("SEQE", CorporateActionEventType.STOCK_SPLIT.value, d2, ratio=2.0),
            _ca_row("SEQE", CorporateActionEventType.CASH_DIVIDEND.value, d3, cash=1.5),
        ]
    )
    res_e = compute_adjusted_and_total_return_series(prices_e, ca_e)
    assert float(res_e.loc[4, "cash_distribution"]) == pytest.approx(5.0, abs=1e-13)
    assert float(res_e.loc[4, "daily_total_return"]) == pytest.approx(0.0, abs=1e-13)

    # Case F: Same-day dividend (4) and split (4x) on d1: NO double conversion (cash=4, NOT 16!)
    sf_f, cash_f, st_f, _ = compose_chronological_events(
        [
            _ca_row("SEQF", CorporateActionEventType.STOCK_SPLIT.value, d1, ratio=4.0),
            _ca_row("SEQF", CorporateActionEventType.CASH_DIVIDEND.value, d1, cash=4.0),
        ]
    )
    assert st_f == PriceAdjustmentStatus.VALID.value
    assert sf_f == pytest.approx(4.0) and cash_f == pytest.approx(4.0)

    # Case G: Unsupported event followed by suspension -> discontinuity persists cleanly
    prices_g = _bars_df(
        "SEQG",
        [
            (d0, 100.0, 100.0, False),
            (d1, 95.0, 95.0, False),
            (d2, None, None, True),
            (d3, 96.0, 96.0, False),
        ],
    )
    ca_g = pd.DataFrame(
        [
            _ca_row(
                "SEQG",
                CorporateActionEventType.CAPITAL_REDUCTION.value,
                d1,
                cash=None,
                ratio=None,
                validation_status=CorporateActionValidationStatus.UNSUPPORTED_MISSING_TERMS.value,
            )
        ]
    )
    res_g = compute_adjusted_and_total_return_series(prices_g, ca_g)
    assert int(res_g.loc[0, "tri_segment_id"]) == 0
    assert (
        res_g.loc[1, "adjustment_status"]
        == PriceAdjustmentStatus.UNSUPPORTED_CORPORATE_ACTION.value
    )
    assert int(res_g.loc[1, "tri_segment_id"]) == -1
    assert not bool(res_g.loc[1, "is_adjustment_valid"])
    assert res_g.loc[2, "adjustment_status"] == PriceAdjustmentStatus.MISSING_PRICE.value
    assert int(res_g.loc[2, "tri_segment_id"]) == -1
    assert not bool(res_g.loc[2, "is_adjustment_valid"])
    # Next trustworthy bar after halt resumes in segment 1 at TRI=100.0 with NaN daily return
    assert res_g.loc[3, "adjustment_status"] == PriceAdjustmentStatus.VALID.value
    assert bool(res_g.loc[3, "is_adjustment_valid"]) is True
    assert int(res_g.loc[3, "tri_segment_id"]) == 1
    assert float(res_g.loc[3, "total_return_index"]) == pytest.approx(100.0)
    assert pd.isna(res_g.loc[3, "daily_total_return"])
    # Legacy permanent invalidation mode remains explicitly available
    res_g_legacy = compute_adjusted_and_total_return_series(
        prices_g, ca_g, allow_segment_recovery=False
    )
    assert (
        res_g_legacy.loc[1:, "adjustment_status"]
        == PriceAdjustmentStatus.UNSUPPORTED_CORPORATE_ACTION.value
    ).all()
    assert not res_g_legacy.loc[1:, "is_adjustment_valid"].any()

    # Case H & I: Late revision of earlier sequential event + missing bars across event dates
    # Verify incremental recomputation == full recomputation bit-for-bit!
    prices_missing = _bars_df(
        "SEQH", [(d0, 200.0, 200.0, False), (d3, 97.0, 97.0, False), (d4, 99.0, 99.0, False)]
    )
    ca_h_base = pd.DataFrame(
        [
            _ca_row("SEQH", CorporateActionEventType.STOCK_SPLIT.value, d1, ratio=2.0),
            _ca_row("SEQH", CorporateActionEventType.CASH_DIVIDEND.value, d2, cash=3.0),
        ]
    )
    prev_h = compute_adjusted_and_total_return_series(prices_missing.iloc[:2].copy(), ca_h_base)
    ca_revised = pd.concat(
        [
            ca_h_base,
            pd.DataFrame(
                [
                    _ca_row(
                        "SEQH",
                        CorporateActionEventType.CASH_DIVIDEND.value,
                        d2,
                        cash=5.0,  # revised from 3.0 to 5.0 -> 2 * 5.0 = 10.0 per orig share!
                        available_at=_tpe(2024, 6, 7, 16, 0),
                        revision=1,
                    )
                ]
            ),
        ],
        ignore_index=True,
    )
    inc_h = compute_incremental_adjusted_and_total_return(prev_h, prices_missing, ca_revised)
    full_h = compute_adjusted_and_total_return_series(prices_missing, ca_revised)
    # Independent hand calc: d3 gross = (2*97 + 2*5)/200 = 204/200 = 1.02; d4 = 99/97
    assert float(inc_h.loc[1, "cash_distribution"]) == pytest.approx(10.0, abs=1e-13)
    assert float(inc_h.loc[1, "total_return_index"]) == pytest.approx(102.0, abs=1e-13)
    assert float(inc_h.loc[2, "total_return_index"]) == pytest.approx(
        102.0 * 99.0 / 97.0, rel=1e-13
    )
    pd.testing.assert_frame_equal(inc_h, full_h)


# =============================================================================
# Section 6: Provider Financial Semantics (AUDIT-1.2B-009)
# =============================================================================


def test_provider_distinct_cash_stock_dates_par_value_and_capital_reduction_coverage(
    tmp_path: Path,
) -> None:
    """Verify AUDIT-1.2B-009 fixes across FinMind, TWSE/TPEx par values, and DataCoverage."""
    # 1. Par-value parser handles TWSE/TPEx strings, variable par, no-par, and foreign currencies
    assert parse_tw_par_value("新台幣                 10.0000元") == pytest.approx(10.0)
    assert parse_tw_par_value("新台幣                  5.0000元") == pytest.approx(5.0)
    assert parse_tw_par_value("新台幣                  1.0000元") == pytest.approx(1.0)
    assert parse_tw_par_value("無面額") is None
    assert parse_tw_par_value("美元 0.0100元") is None

    # 2. Variable par-value conversion (5 TWD par: 1.0 TWD stock div -> 1.20, NOT 1.10!)
    r_5, st_5, _ = convert_stock_dividend_twd_to_share_ratio(1.0, par_value_twd=5.0)
    assert r_5 == pytest.approx(1.20) and st_5 == CorporateActionValidationStatus.VERIFIED.value
    r_unk, st_unk, _ = convert_stock_dividend_twd_to_share_ratio(1.0, par_value_twd=None)
    assert (
        pd.isna(r_unk) and st_unk == CorporateActionValidationStatus.UNSUPPORTED_MISSING_TERMS.value
    )

    # 3. Missing StockExDividendTradingDate MUST NOT borrow CashExDividendTradingDate!
    raw_div_split_dates = [
        {
            "stock_id": "6531",
            "date": "2024-06-15",
            "year": "112年",
            "CashEarningsDistribution": 7.0,
            "CashStatutorySurplus": 0.0,
            "CashExDividendTradingDate": "2024-06-20",
            "CashDividendPaymentDate": "2024-07-18",
            "StockEarningsDistribution": 1.0,
            "StockStatutorySurplus": 0.0,
            "StockExDividendTradingDate": "",  # missing / pending!
            "AnnouncementDate": "2024-06-01",
            "AnnouncementTime": "17:00:00",
        }
    ]
    parsed = FinMindProvider._parse_dividends(raw_div_split_dates, par_values={"6531": 5.0})
    cash_r = parsed[parsed["event_type"] == "CASH_DIVIDEND"].iloc[0]
    stock_r = parsed[parsed["event_type"] == "STOCK_DIVIDEND"].iloc[0]
    assert cash_r["ex_date"] == date(2024, 6, 20)
    assert cash_r["validation_status"] == CorporateActionValidationStatus.VERIFIED.value
    assert stock_r["ex_date"] != date(2024, 6, 20)  # NEVER substituted with cash ex-date!
    assert (
        stock_r["validation_status"]
        == CorporateActionValidationStatus.UNSUPPORTED_MISSING_TERMS.value
    )
    assert pd.isna(stock_r["shares_after_per_old_share"])

    # 4. Historical par-value change protection during DataSyncPipeline sync:
    # Stock 4763 has a single-snapshot security_master (par=1.0 after 2025 par-value change)
    # and earlier 2023 stock dividend + 2025 '面額變更' split -> MUST stay UNSUPPORTED_MISSING_TERMS
    class _StubFinMindHttp:
        def __init__(self, *, reject_capred_all_market: bool) -> None:
            self._reject = reject_capred_all_market

        def get_json(
            self, url: str, params: Any = None, headers: Any = None, timeout: float = 30.0
        ) -> Any:
            ds = (params or {}).get("dataset")
            has_id = "data_id" in (params or {})
            if ds == "TaiwanStockDividend":
                return {
                    "status": 200,
                    "data": [
                        {
                            "stock_id": "4763",
                            "date": "2023-10-09",
                            "year": "111年",
                            "CashEarningsDistribution": 0.0,
                            "CashStatutorySurplus": 0.0,
                            "CashExDividendTradingDate": "",
                            "StockEarningsDistribution": 1.4,
                            "StockStatutorySurplus": 0.0,
                            "StockExDividendTradingDate": "2023-10-03",
                            "AnnouncementDate": "2023-09-15",
                            "AnnouncementTime": "17:00:00",
                        }
                    ],
                }
            if ds == "TaiwanStockSplitPrice":
                return {
                    "status": 200,
                    "data": [
                        {
                            "stock_id": "4763",
                            "date": "2025-06-30",
                            "type": "面額變更",
                            "before_price": 900.0,
                            "after_price": 90.0,
                        }
                    ],
                }
            if ds == "TaiwanStockCapitalReductionReferencePrice":
                if not has_id and self._reject:
                    raise DataProviderError("HTTP 400 Bad Request: data_id required")
                return {"status": 200, "data": []}
            return {"status": 200, "data": []}

    cal = TaiwanTradingCalendar.from_trading_days(
        [date(2023, 10, 3), date(2024, 6, 3), date(2025, 6, 30)]
    )
    storage_amb = ParquetDuckDBStorage(tmp_path / "amb")
    storage_amb.write(
        DatasetName.SECURITY_MASTER.value,
        pd.DataFrame(
            [
                {
                    "symbol": "4763",
                    "name": "材料-KY",
                    "market": "TWSE",
                    "security_type": "common_stock",
                    "industry": "Chemical",
                    "par_value_twd": 1.0,  # single current snapshot AFTER 2025 par change!
                    "listing_date": date(2015, 11, 9),
                    "delisting_date": None,
                    "effective_date": date(2015, 11, 9),
                    "available_at": _tpe(2015, 11, 9, 9, 0),
                }
            ]
        ),
        tier=StorageTier.PROCESSED,
    )
    fm_reject = FinMindProvider(http_client=_StubFinMindHttp(reject_capred_all_market=True))
    pipe_amb = DataSyncPipeline(fm_reject, storage_amb, cal)
    # All-market sync (symbols=None): FinMind rejects all-market capred -> PARTIAL coverage!
    pipe_amb.sync_dataset(
        DatasetName.CORPORATE_ACTIONS,
        start_date=date(2023, 1, 1),
        end_date=date(2025, 7, 1),
        symbols=None,
    )
    ca_stored = storage_amb.read(DatasetName.CORPORATE_ACTIONS.value, tier=StorageTier.PROCESSED)
    st_row = ca_stored[ca_stored["event_type"] == "STOCK_DIVIDEND"].iloc[0]
    assert (
        st_row["validation_status"]
        == CorporateActionValidationStatus.UNSUPPORTED_MISSING_TERMS.value
    )
    assert pd.isna(st_row["shares_after_per_old_share"])

    cov_recs = storage_amb.read_coverage(
        DatasetName.CORPORATE_ACTIONS.value, tier=StorageTier.PROCESSED
    )
    ass_partial = evaluate_symbol_coverage(
        cov_recs,
        dataset=DatasetName.CORPORATE_ACTIONS.value,
        symbol="4763",
        required_start=date(2023, 1, 1),
        required_end=date(2025, 7, 1),
        required_capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
    )
    assert ass_partial.status == CoverageStatus.PARTIAL
    assert "CAPITAL_REDUCTION" in ass_partial.missing_capabilities

    # When symbols=None SUCCEEDS with empty capred list -> COMPLETE coverage (vs unsupported)
    storage_ok = ParquetDuckDBStorage(tmp_path / "ok")
    fm_ok = FinMindProvider(http_client=_StubFinMindHttp(reject_capred_all_market=False))
    DataSyncPipeline(fm_ok, storage_ok, cal).sync_dataset(
        DatasetName.CORPORATE_ACTIONS,
        start_date=date(2023, 1, 1),
        end_date=date(2025, 7, 1),
        symbols=None,
    )
    cov_ok = storage_ok.read_coverage(
        DatasetName.CORPORATE_ACTIONS.value, tier=StorageTier.PROCESSED
    )
    ass_ok = evaluate_symbol_coverage(
        cov_ok,
        dataset=DatasetName.CORPORATE_ACTIONS.value,
        symbol="4763",
        required_start=date(2023, 1, 1),
        required_end=date(2025, 7, 1),
        required_capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
    )
    assert ass_ok.status == CoverageStatus.COMPLETE
    assert ass_ok.missing_capabilities == ()


# =============================================================================
# Section 7: Valuation Semantics & INVALID CorporateAction Loading (AUDIT-1.2B-010)
# =============================================================================


def test_valuation_7_states_all_providers_raw_preservation_and_invalid_ca_pit_load(
    tmp_path: Path,
) -> None:
    """Verify 7 valuation states across all providers, raw preservation, and INVALID CA load."""
    # 1. Zero PE / PB MUST be INVALID_DENOMINATOR across ALL providers (never ZERO!)
    for src in ("finmind", "twse", "tpex", "unknown", "custom"):
        for metric in ("pe", "pb"):
            v, st = classify_valuation_metric(0.0, metric=metric, source=src)
            assert pd.isna(v) and st == ValuationMetricStatus.INVALID_DENOMINATOR.value, (
                src,
                metric,
            )
        # Zero dividend_yield is a valid ZERO across ALL providers (never MISSING!)
        v_dy, st_dy = classify_valuation_metric(0.0, metric="dividend_yield", source=src)
        assert v_dy == 0.0 and st_dy == ValuationMetricStatus.ZERO.value

    # 2. All 7 explicit statuses verified
    assert classify_valuation_metric(18.5, metric="pe", source="twse") == (18.5, "VALID")
    assert classify_valuation_metric(0.0, metric="dividend_yield", source="tpex") == (0.0, "ZERO")
    assert classify_valuation_metric(-8.2, metric="pe", source="finmind") == (-8.2, "NEGATIVE")
    assert pd.isna(classify_valuation_metric(None, metric="pe", source="finmind")[0])
    assert classify_valuation_metric(None, metric="pe", source="finmind")[1] == "MISSING"
    assert classify_valuation_metric("-", metric="pb", source="twse")[1] == "INVALID_DENOMINATOR"
    assert (
        classify_valuation_metric("0.00", metric="pe", security_type="etf")[1] == "NOT_APPLICABLE"
    )
    assert classify_valuation_metric("待公布", metric="pe", source="twse")[1] == "UNKNOWN"
    assert classify_valuation_metric("ERR*", metric="dividend_yield", source="tpex")[1] == "UNKNOWN"

    # 3. Raw provider value preservation across FinMind, TWSE, and TPEx
    fm_vals = FinMindProvider._parse_valuations(
        [{"date": "2024-06-03", "stock_id": "3481", "PER": 0.0, "PBR": 0.55, "dividend_yield": 0.0}]
    )
    assert fm_vals.loc[0, "raw_pe"] == "0.0" and pd.isna(fm_vals.loc[0, "pe"])
    assert fm_vals.loc[0, "pe_status"] == ValuationMetricStatus.INVALID_DENOMINATOR.value
    assert fm_vals.loc[0, "raw_dividend_yield"] == "0.0"
    assert fm_vals.loc[0, "dividend_yield_status"] == ValuationMetricStatus.ZERO.value

    class _StubValHttp:
        def __init__(self, payload: Any) -> None:
            self._payload = payload

        def get_json(
            self, url: str, params: Any = None, headers: Any = None, timeout: float = 30.0
        ) -> Any:
            return self._payload

    twse_vals = TWSEProvider(
        http_client=_StubValHttp(
            {"stat": "OK", "data": [["113年06月03日", "0.00", 111, "-", "0.55", "113/1"]]}
        )
    ).fetch_valuations(date(2024, 6, 3), date(2024, 6, 3), ["3481"])
    assert twse_vals.loc[0, "raw_pe"] == "-" and pd.isna(twse_vals.loc[0, "pe"])
    assert twse_vals.loc[0, "raw_pb"] == "0.55" and twse_vals.loc[0, "pb"] == pytest.approx(0.55)
    assert twse_vals.loc[0, "raw_dividend_yield"] == "0.00"

    tpex_vals = TPExProvider(
        http_client=_StubValHttp(
            {"tables": [{"data": [["6488", "環球晶", "0.00", "2.0", "113", "0.00", "4.10"]]}]}
        )
    ).fetch_valuations(date(2024, 6, 3), ["6488"])
    assert tpex_vals.loc[0, "raw_pe"] == "0.00" and pd.isna(tpex_vals.loc[0, "pe"])
    assert tpex_vals.loc[0, "pe_status"] == ValuationMetricStatus.INVALID_DENOMINATOR.value
    assert tpex_vals.loc[0, "raw_pb"] == "4.10" and tpex_vals.loc[0, "pb"] == pytest.approx(4.10)

    # 4. PointInTimeDataLoader safely loads INVALID corporate actions without crashing
    d0, d1 = date(2024, 6, 3), date(2024, 6, 4)
    cal = TaiwanTradingCalendar.from_trading_days([d0, d1])
    storage = ParquetDuckDBStorage(tmp_path / "inv_ca")
    storage.write(
        DatasetName.DAILY_PRICES.value,
        _bars_df("2330", [(d0, 100.0, 100.0, False), (d1, 95.0, 95.0, False)]),
        tier=StorageTier.PROCESSED,
    )
    storage.write(
        DatasetName.CORPORATE_ACTIONS.value,
        pd.DataFrame(
            [
                _ca_row(
                    "2330",
                    CorporateActionEventType.CASH_DIVIDEND.value,
                    d1,
                    cash=-1.0,
                    ratio=1.0,
                    available_at=_tpe(2024, 6, 3, 18, 0),
                    validation_status=CorporateActionValidationStatus.INVALID.value,
                )
            ]
        ),
        tier=StorageTier.PROCESSED,
    )
    loader = PointInTimeDataLoader(storage, cal, is_synthetic=True, strict_research_scope=True)
    view = loader.view(_tpe(2024, 6, 4, 18, 0))
    assert len(view.corporate_actions) == 1
    assert (
        view.corporate_actions[0].validation_status == CorporateActionValidationStatus.INVALID.value
    )
    assert view.corporate_actions[0].cash_per_share == pytest.approx(-1.0)
    snap = loader.snapshot(_tpe(2024, 6, 4, 18, 0))
    assert len(snap.corporate_actions) == 1


# =============================================================================
# Section 8: >= 1,000 Deterministic Randomized Numerical Scenarios (Decimal Ref)
# =============================================================================


def test_1200_randomized_sequential_suspension_and_open_to_open_scenarios() -> None:
    """Verify 1,200 randomized scenarios against an independent 50-digit Decimal reference."""
    rng = random.Random(20261222)
    n_scenarios = 1200
    max_abs_tri_err = 0.0
    max_rel_tri_err = 0.0
    max_abs_oo_err = 0.0
    max_rel_oo_err = 0.0
    valid_oo_checked = 0
    valid_tri_checked = 0

    for sc in range(n_scenarios):
        n_days = rng.randint(6, 12)
        start_offset = rng.randint(0, 40)
        start_day = date(2024, 1, 2) + timedelta(days=start_offset)
        dates = [start_day + timedelta(days=i) for i in range(n_days)]

        # Build price series with optional multi-day suspensions in the middle
        bars_ref: list[tuple[date, Decimal | None, Decimal | None, bool]] = []
        bars_prod: list[tuple[date, float | None, float | None, bool]] = []
        cur_p = Decimal(str(round(rng.uniform(20.0, 500.0), 2)))

        # Pick 0..2 interior suspended days (never day 0 or last day so we have valid entry/exit)
        halt_indices: set[int] = set()
        if n_days >= 6 and rng.random() < 0.55:
            h_start = rng.randint(1, n_days - 3)
            h_len = rng.randint(1, min(2, n_days - 2 - h_start))
            halt_indices = set(range(h_start, h_start + h_len))

        for i, d in enumerate(dates):
            if i in halt_indices:
                bars_ref.append((d, None, None, True))
                bars_prod.append((d, None, None, True))
                continue
            ret_open = Decimal(str(round(rng.uniform(-0.04, 0.04), 4)))
            ret_close = Decimal(str(round(rng.uniform(-0.04, 0.04), 4)))
            o_p = max(
                Decimal("1.00"), (cur_p * (Decimal("1") + ret_open)).quantize(Decimal("0.01"))
            )
            c_p = max(Decimal("1.00"), (o_p * (Decimal("1") + ret_close)).quantize(Decimal("0.01")))
            bars_ref.append((d, o_p, c_p, False))
            bars_prod.append((d, float(o_p), float(c_p), False))
            cur_p = c_p

        # Build randomized sequential & same-day events (incl. suspensions & unsupported events)
        events_ref: list[tuple[date, str, Decimal | None, Decimal | None, bool]] = []
        events_prod: list[dict[str, Any]] = []
        sym = f"R{sc:04d}"

        for i in range(1, n_days):
            d = dates[i]
            roll = rng.random()
            if roll < 0.25:
                cash = Decimal(str(round(rng.uniform(0.2, 8.0), 2)))
                events_ref.append((d, "CASH_DIVIDEND", cash, Decimal("1"), True))
                events_prod.append(
                    _ca_row(sym, CorporateActionEventType.CASH_DIVIDEND.value, d, cash=float(cash))
                )
            elif roll < 0.40:
                ratio = Decimal(str(rng.choice([2, 3, 4, 0.5, 0.25])))
                ev_t = (
                    CorporateActionEventType.STOCK_SPLIT.value
                    if ratio > 1
                    else CorporateActionEventType.REVERSE_SPLIT.value
                )
                events_ref.append((d, ev_t, Decimal("0"), ratio, True))
                events_prod.append(_ca_row(sym, ev_t, d, ratio=float(ratio)))
            elif roll < 0.52:
                # Same-day combined cash + stock dividend
                cash = Decimal(str(round(rng.uniform(0.5, 4.0), 2)))
                ratio = Decimal(str(round(rng.uniform(1.02, 1.25), 4)))
                events_ref.append((d, "CASH_DIVIDEND", cash, Decimal("1"), True))
                events_ref.append((d, "STOCK_DIVIDEND", Decimal("0"), ratio, True))
                events_prod.append(
                    _ca_row(sym, CorporateActionEventType.CASH_DIVIDEND.value, d, cash=float(cash))
                )
                events_prod.append(
                    _ca_row(
                        sym, CorporateActionEventType.STOCK_DIVIDEND.value, d, ratio=float(ratio)
                    )
                )
            elif roll < 0.56:
                # Unsupported event (5% chance)
                events_ref.append((d, "RIGHTS_ISSUE", None, None, False))
                events_prod.append(
                    _ca_row(
                        sym,
                        CorporateActionEventType.RIGHTS_ISSUE.value,
                        d,
                        cash=None,
                        ratio=None,
                        validation_status=CorporateActionValidationStatus.UNSUPPORTED_EVENT_TYPE.value,
                    )
                )

        # Permute event input order randomly to test permutation invariance!
        rng.shuffle(events_prod)

        # Pick valid non-halted entry_date <= exit_date
        valid_days = [d for d, o, _, h in bars_ref if not h and o is not None]
        entry_idx = rng.randint(0, len(valid_days) - 1)
        exit_idx = rng.randint(entry_idx, len(valid_days) - 1)
        entry_d = valid_days[entry_idx]
        exit_d = valid_days[exit_idx]

        ref_tri_map, ref_oo_gross = _independent_decimal_close_and_open_reference(
            bars_ref, events_ref, entry_date=entry_d, exit_date=exit_d
        )

        p_df = _bars_df(sym, bars_prod)
        ca_df = pd.DataFrame(events_prod) if events_prod else pd.DataFrame()
        prod_tr = compute_adjusted_and_total_return_series(p_df, ca_df)

        # Check close-to-close TRI on every day
        for _, row in prod_tr.iterrows():
            d_row = row["date"]
            ref_val = ref_tri_map[d_row]
            if ref_val is None:
                assert not bool(row["is_adjustment_valid"])
                assert pd.isna(row["total_return_index"])
            else:
                assert bool(row["is_adjustment_valid"])
                prod_val = float(row["total_return_index"])
                ref_f = float(ref_val)
                abs_err = abs(prod_val - ref_f)
                rel_err = abs_err / max(abs(ref_f), 1e-15)
                max_abs_tri_err = max(max_abs_tri_err, abs_err)
                max_rel_tri_err = max(max_rel_tri_err, rel_err)
                valid_tri_checked += 1
                assert np.isclose(prod_val, ref_f, rtol=1e-11, atol=1e-11)

        # Check open-to-open holding period return
        oo_res = compute_open_to_open_holding_return(
            p_df, ca_df, symbol=sym, entry_date=entry_d, exit_date=exit_d
        )
        if ref_oo_gross is None:
            assert not oo_res.is_valid
            assert pd.isna(oo_res.gross_return)
        else:
            assert oo_res.is_valid
            ref_oo_f = float(ref_oo_gross)
            abs_err = abs(oo_res.gross_return - ref_oo_f)
            rel_err = abs_err / max(abs(ref_oo_f), 1e-15)
            max_abs_oo_err = max(max_abs_oo_err, abs_err)
            max_rel_oo_err = max(max_rel_oo_err, rel_err)
            valid_oo_checked += 1
            assert np.isclose(oo_res.gross_return, ref_oo_f, rtol=1e-11, atol=1e-11)

            # When full series is valid at both entry & exit and entry < exit,
            # tr_open_exit[exit] / tr_open_entry[entry] MUST also equal oo_res.gross_return!
            if (
                entry_d < exit_d
                and ref_tri_map[entry_d] is not None
                and ref_tri_map[exit_d] is not None
            ):
                r_en = prod_tr.loc[prod_tr["date"] == entry_d].iloc[0]
                r_ex = prod_tr.loc[prod_tr["date"] == exit_d].iloc[0]
                ratio_idx = float(r_ex["tr_open_exit"] / r_en["tr_open_entry"])
                assert np.isclose(ratio_idx, ref_oo_f, rtol=1e-11, atol=1e-11)

    assert valid_tri_checked >= 5000
    assert valid_oo_checked >= 900
    assert max_rel_tri_err < 1e-11
    assert max_rel_oo_err < 1e-11
