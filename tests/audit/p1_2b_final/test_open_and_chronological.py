"""Final independent re-audit: Open-to-open return & chronological composition (Sections 4 & 5)."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

import numpy as np
import pandas as pd
import pytest

from tests.audit.p1_2b_final.independent_ledger import (
    LedgerBar,
    LedgerEvent,
    run_close_to_close_ledger,
    run_open_to_open_ledger,
)
from twquant.data.adjustments import (
    HoldingPeriodReturnStatus,
    PriceAdjustmentStatus,
    compose_chronological_events,
    compute_adjusted_and_total_return_series,
    compute_open_to_open_holding_return,
)
from twquant.data.corporate_actions import (
    CorporateActionEventType,
    CorporateActionValidationStatus,
    compute_event_id,
    deduplicate_corporate_actions,
)
from twquant.domain import TAIPEI_TZ, Currency, MarketDataView


def _tpe(y: int, m: int, d: int, hh: int = 13, mm: int = 30) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=TAIPEI_TZ)


def _bars_df(
    symbol: str,
    rows: list[tuple[date, float | None, float | None, bool]],
    *,
    market: str = "TWSE",
) -> pd.DataFrame:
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
    available_at: datetime | Any = None,
    revision: int = 0,
    source: str = "finmind",
    validation_status: str = CorporateActionValidationStatus.VERIFIED.value,
) -> dict[str, Any]:
    avail = (
        _tpe(ex_date.year, ex_date.month, ex_date.day, 9, 0)
        if available_at is None
        else available_at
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
        "source_event_id": f"{symbol}:{ex_date.isoformat()}:{event_type}:{source}:r{revision}",
        "revision": revision,
        "validation_status": validation_status,
        "notes": None,
    }


def test_open_to_open_comprehensive_matrix_against_independent_ledger() -> None:
    """Verify all Section 4 open-to-open cases against the independent Decimal ledger."""
    d0, d1, d2, d3, d4 = (
        date(2024, 6, 3),
        date(2024, 6, 4),
        date(2024, 6, 5),
        date(2024, 6, 6),
        date(2024, 6, 7),
    )

    # 1. Dividend on BOTH entry (d1) and exit (d3) + intervening dividend (d2)
    bars_raw = [
        (d0, 100.0, 100.0, False),
        (d1, 95.0, 98.0, False),
        (d2, 96.0, 97.0, False),
        (d3, 94.0, 99.0, False),
        (d4, 101.0, 102.0, False),
    ]
    ca_df = pd.DataFrame(
        [
            _ca_row("2330", CorporateActionEventType.CASH_DIVIDEND.value, d1, cash=5.0),
            _ca_row("2330", CorporateActionEventType.CASH_DIVIDEND.value, d2, cash=2.0),
            _ca_row("2330", CorporateActionEventType.CASH_DIVIDEND.value, d3, cash=3.0),
        ]
    )
    ledger_bars = [
        LedgerBar(d, Decimal(str(o)), Decimal(str(c)), Decimal(str(o)), Decimal(str(c)), h)
        for d, o, c, h in bars_raw
    ]
    ledger_evs = [
        LedgerEvent(d1, "CASH_DIVIDEND", Decimal("5"), Decimal("1")),
        LedgerEvent(d2, "CASH_DIVIDEND", Decimal("2"), Decimal("1")),
        LedgerEvent(d3, "CASH_DIVIDEND", Decimal("3"), Decimal("1")),
    ]
    dp = _bars_df("2330", bars_raw)
    tr = compute_adjusted_and_total_return_series(dp, ca_df)

    # Entry d1 -> Exit d3: exclude d1 div, reinvest d2 div at close (97), include d3 div at exit
    hp = compute_open_to_open_holding_return(dp, ca_df, symbol="2330", entry_date=d1, exit_date=d3)
    ref_hp = run_open_to_open_ledger(ledger_bars, ledger_evs, entry_date=d1, exit_date=d3)
    assert hp.is_valid and ref_hp.is_valid
    assert ref_hp.gross_return is not None
    assert hp.gross_return == pytest.approx(float(ref_hp.gross_return), rel=1e-13, abs=1e-13)
    ratio_idx = float(tr.loc[tr["date"] == d3, "tr_open_exit"].iloc[0]) / float(
        tr.loc[tr["date"] == d1, "tr_open_entry"].iloc[0]
    )
    assert ratio_idx == pytest.approx(float(ref_hp.gross_return), rel=1e-13, abs=1e-13)

    # Entry d1 (div) -> Exit d4 (multiple intervening divs d2, d3)
    hp14 = compute_open_to_open_holding_return(
        dp, ca_df, symbol="2330", entry_date=d1, exit_date=d4
    )
    ref14 = run_open_to_open_ledger(ledger_bars, ledger_evs, entry_date=d1, exit_date=d4)
    assert hp14.is_valid and ref14.gross_return is not None
    assert hp14.gross_return == pytest.approx(float(ref14.gross_return), rel=1e-13, abs=1e-13)

    # 2. Combined dividend + split on entry (d1) and on exit (d2)
    bars_cs = [
        (d0, 200.0, 200.0, False),
        (d1, 96.0, 99.0, False),  # 2x split + 4 cash on d1
        (d2, 48.0, 50.0, False),  # 2x split + 3 cash on d2
    ]
    ca_cs = pd.DataFrame(
        [
            _ca_row("2330", CorporateActionEventType.STOCK_SPLIT.value, d1, ratio=2.0),
            _ca_row("2330", CorporateActionEventType.CASH_DIVIDEND.value, d1, cash=4.0),
            _ca_row("2330", CorporateActionEventType.STOCK_SPLIT.value, d2, ratio=2.0),
            _ca_row("2330", CorporateActionEventType.CASH_DIVIDEND.value, d2, cash=3.0),
        ]
    )
    dp_cs = _bars_df("2330", bars_cs)
    hp_cs = compute_open_to_open_holding_return(
        dp_cs, ca_cs, symbol="2330", entry_date=d1, exit_date=d2
    )
    # Buying at d1 post-ex open 96 -> d2: 2x split (2*48=96) + 3 cash = 99 -> gross = 99/96
    assert hp_cs.is_valid
    assert hp_cs.gross_return == pytest.approx(99.0 / 96.0, rel=1e-13, abs=1e-13)

    # 3. Missing open price, missing close price on entry, zero-length holding period, suspension
    dp_edge = _bars_df(
        "2330",
        [
            (d0, None, 100.0, False),  # missing open
            (d1, 100.0, None, False),  # valid open, missing close
            (d2, 110.0, 110.0, False),
            (d3, None, None, True),  # suspended
        ],
    )
    r_miss_open = compute_open_to_open_holding_return(
        dp_edge, None, symbol="2330", entry_date=d0, exit_date=d2
    )
    assert not r_miss_open.is_valid
    assert r_miss_open.status == HoldingPeriodReturnStatus.MISSING_ENTRY_PRICE.value

    # Valid entry open with missing entry close still works directly (110/100 = 1.1)
    r_miss_close = compute_open_to_open_holding_return(
        dp_edge, None, symbol="2330", entry_date=d1, exit_date=d2
    )
    assert r_miss_close.is_valid
    assert r_miss_close.gross_return == pytest.approx(1.1)

    r_zero = compute_open_to_open_holding_return(
        dp_edge, None, symbol="2330", entry_date=d2, exit_date=d2
    )
    assert r_zero.is_valid and r_zero.gross_return == 1.0 and r_zero.net_return == 0.0

    r_susp_exit = compute_open_to_open_holding_return(
        dp_edge, None, symbol="2330", entry_date=d2, exit_date=d3
    )
    assert not r_susp_exit.is_valid
    assert r_susp_exit.status == HoldingPeriodReturnStatus.SUSPENDED_EXIT.value

    # 4. Mutating unrelated prices outside [entry, exit] must NOT change holding-period return
    dp_mut = dp.copy()
    dp_mut.loc[dp_mut["date"] == d0, ["open", "close"]] = [12.34, 56.78]
    dp_mut.loc[dp_mut["date"] == d4, ["open", "close"]] = [999.99, 888.88]
    hp_mut = compute_open_to_open_holding_return(
        dp_mut, ca_df, symbol="2330", entry_date=d1, exit_date=d3
    )
    assert hp_mut.gross_return == hp.gross_return
    assert hp_mut.net_return == hp.net_return

    # 5. Window boundary independence for tr_open_exit / tr_open_entry
    tr_sub = compute_adjusted_and_total_return_series(dp[dp["date"] >= d1].copy(), ca_df)
    ratio_sub = float(tr_sub.loc[tr_sub["date"] == d3, "tr_open_exit"].iloc[0]) / float(
        tr_sub.loc[tr_sub["date"] == d1, "tr_open_entry"].iloc[0]
    )
    assert ratio_sub == pytest.approx(ratio_idx, rel=1e-13, abs=1e-13)

    # 6. Future-label isolation: MarketDataView exposes no forward label fields
    assert "forward_returns" not in MarketDataView.__dataclass_fields__


def test_open_to_open_tr_open_single_column_cannot_be_used_for_ex_date_exit() -> None:
    """Confirm single tr_open == tr_open_entry cannot compute ex-date exit via tr_open ratio.

    Also verifies opening-time/intraday semantics (Section 4):
    - On an ex-dividend day (C_t > 0), ``tr_open_entry_t = TRI_t * O_t / P_t`` depends on
      ``P_t`` (closing price at 13:30), so it CANNOT be known at 09:00 open; however, in
      ``tr_open_exit[t+h] / tr_open_entry[t]``, ``TRI_t / P_t`` cancels out identically so
      historical holding-period returns remain strictly invariant to ``P_t``.
    """
    d0, d1, d2 = date(2024, 6, 3), date(2024, 6, 4), date(2024, 6, 5)
    dp = _bars_df(
        "2330",
        [(d0, 100.0, 100.0, False), (d1, 95.0, 100.0, False), (d2, 102.0, 103.0, False)],
    )
    ca = pd.DataFrame([_ca_row("2330", CorporateActionEventType.CASH_DIVIDEND.value, d1, cash=5.0)])
    tr = compute_adjusted_and_total_return_series(dp, ca)
    # Correct separated formula on exit-at-ex-date: (95 + 5) / 100 - 1 = 0.0
    correct_ret = float(tr.loc[1, "tr_open_exit"]) / float(tr.loc[0, "tr_open_entry"]) - 1.0
    assert correct_ret == pytest.approx(0.0, abs=1e-15)
    # Naive tr_open[1]/tr_open[0]-1 is biased by -25 bps when exit day is ex-div with O_1 != P_1
    naive_ret = float(tr.loc[1, "tr_open"]) / float(tr.loc[0, "tr_open"]) - 1.0
    assert abs(naive_ret - correct_ret) == pytest.approx(0.0025, abs=1e-12)

    # Mutate close_1 (d1 close) from 100.0 -> 96.0 while keeping open_1=95.0 & open_2=102.0 fixed:
    dp_close_mut = _bars_df(
        "2330",
        [(d0, 100.0, 100.0, False), (d1, 95.0, 96.0, False), (d2, 102.0, 103.0, False)],
    )
    tr_mut = compute_adjusted_and_total_return_series(dp_close_mut, ca)
    # Standalone tr_open_entry[1] changes with close_1 (unsafe for 09:00 intraday queries)
    assert abs(float(tr.loc[1, "tr_open_entry"]) - float(tr_mut.loc[1, "tr_open_entry"])) > 0.1
    # Yet the ratio tr_open_exit[2] / tr_open_entry[1] cancels close_1 completely (= 102 / 95)
    r_orig = float(tr.loc[2, "tr_open_exit"]) / float(tr.loc[1, "tr_open_entry"])
    r_mut = float(tr_mut.loc[2, "tr_open_exit"]) / float(tr_mut.loc[1, "tr_open_entry"])
    assert r_orig == pytest.approx(102.0 / 95.0, rel=1e-13)
    assert r_mut == pytest.approx(102.0 / 95.0, rel=1e-13)


def test_audit_new_002_open_to_open_as_of_must_filter_future_prices() -> None:
    """AUDIT-1.2B-FINAL-002: compute_open_to_open_holding_return(as_of=...) ignores price PIT!

    When ``as_of`` precedes ``exit_date``'s price ``available_at``, the function must NOT
    silently compute a VALID return using future prices beyond ``as_of``.
    """
    d0, d1, d2 = date(2024, 6, 3), date(2024, 6, 4), date(2024, 6, 5)
    dp = _bars_df(
        "2330",
        [(d0, 100.0, 100.0, False), (d1, 105.0, 105.0, False), (d2, 110.0, 110.0, False)],
    )
    res = compute_open_to_open_holding_return(
        dp,
        None,
        symbol="2330",
        entry_date=d0,
        exit_date=d2,
        as_of=_tpe(2024, 6, 4, 13, 30),  # d2 close/bar is in the FUTURE!
    )
    # Expected PIT behavior: d2 bar should be invisible at as_of=2024-06-04 13:30
    assert not res.is_valid
    assert res.status == HoldingPeriodReturnStatus.MISSING_EXIT_PRICE.value


def test_chronological_composition_order_permutation_and_suspensions() -> None:
    """Verify Section 5 chronological corporate action composition scenarios & invariants."""
    d0, d1, d2, d3 = (
        date(2024, 6, 3),
        date(2024, 6, 4),
        date(2024, 6, 5),
        date(2024, 6, 6),
    )

    # 1. Reverse split (0.2x) on d1 followed by cash dividend (10.0) on d2 during suspension
    # Entering d1 with 1 share -> after d1 have 0.2 sh -> on d2 cash = 0.2 * 10 = 2.0/old sh
    ev_rev_then_div = [
        _ca_row("2330", CorporateActionEventType.REVERSE_SPLIT.value, d1, ratio=0.2),
        _ca_row("2330", CorporateActionEventType.CASH_DIVIDEND.value, d2, cash=10.0),
    ]
    sf1, cash1, st1, _ = compose_chronological_events(ev_rev_then_div)
    sf2, cash2, st2, _ = compose_chronological_events(list(reversed(ev_rev_then_div)))
    assert st1 == PriceAdjustmentStatus.VALID.value
    assert sf1 == pytest.approx(0.2) and cash1 == pytest.approx(2.0)
    assert sf1 == sf2 and cash1 == cash2 and st1 == st2  # permutation invariance

    # 2. Multiple dividends during suspension with no fabricated intermediate reinvestment price
    # d0 close=100; d1 halt (div=2); d2 halt (div=3); d3 resume close=95 -> cash=5, r=(95+5)/100-1=0
    dp_halt = _bars_df(
        "2330",
        [
            (d0, 100.0, 100.0, False),
            (d1, None, None, True),
            (d2, None, None, True),
            (d3, 95.0, 95.0, False),
        ],
    )
    ca_halt = pd.DataFrame(
        [
            _ca_row("2330", CorporateActionEventType.CASH_DIVIDEND.value, d1, cash=2.0),
            _ca_row("2330", CorporateActionEventType.CASH_DIVIDEND.value, d2, cash=3.0),
        ]
    )
    tr_halt = compute_adjusted_and_total_return_series(dp_halt, ca_halt)
    ref_halt = run_close_to_close_ledger(
        [
            LedgerBar(d0, Decimal("100"), Decimal("100"), Decimal("100"), Decimal("100")),
            LedgerBar(d1, None, None, None, None, True),
            LedgerBar(d2, None, None, None, None, True),
            LedgerBar(d3, Decimal("95"), Decimal("95"), Decimal("95"), Decimal("95")),
        ],
        [
            LedgerEvent(d1, "CASH_DIVIDEND", Decimal("2"), Decimal("1")),
            LedgerEvent(d2, "CASH_DIVIDEND", Decimal("3"), Decimal("1")),
        ],
    )
    assert tr_halt.loc[1, "adjustment_status"] == PriceAdjustmentStatus.MISSING_EX_DATE_PRICE.value
    assert tr_halt.loc[2, "adjustment_status"] == PriceAdjustmentStatus.MISSING_EX_DATE_PRICE.value
    assert pd.isna(tr_halt.loc[1, "total_return_index"])
    assert pd.isna(tr_halt.loc[2, "total_return_index"])
    assert tr_halt.loc[3, "total_return_index"] == pytest.approx(float(ref_halt[3].tri), rel=1e-13)
    assert tr_halt.loc[3, "cash_distribution"] == pytest.approx(5.0)

    # 3. Same-day mixed (split 4x + stock div 1.1x + cash div 4.0): cash converted ONCE
    same_day = [
        _ca_row("2330", CorporateActionEventType.CASH_DIVIDEND.value, d1, cash=4.0),
        _ca_row("2330", CorporateActionEventType.STOCK_DIVIDEND.value, d1, ratio=1.1),
        _ca_row("2330", CorporateActionEventType.STOCK_SPLIT.value, d1, ratio=4.0),
    ]
    sf_sd, cash_sd, st_sd, _ = compose_chronological_events(same_day)
    assert st_sd == PriceAdjustmentStatus.VALID.value
    assert sf_sd == pytest.approx(4.4)
    assert cash_sd == pytest.approx(4.0)

    # 4. Unsupported event on d1 followed by supported event on d2 -> entire interval UNSUPPORTED
    unsup_then_sup = [
        _ca_row(
            "2330",
            CorporateActionEventType.RIGHTS_ISSUE.value,
            d1,
            cash=float("nan"),
            ratio=float("nan"),
            validation_status=CorporateActionValidationStatus.UNSUPPORTED_EVENT_TYPE.value,
        ),
        _ca_row("2330", CorporateActionEventType.CASH_DIVIDEND.value, d2, cash=2.0),
    ]
    sf_u, cash_u, st_u, _ = compose_chronological_events(unsup_then_sup)
    assert np.isnan(sf_u) and np.isnan(cash_u)
    assert st_u == PriceAdjustmentStatus.UNSUPPORTED_CORPORATE_ACTION.value

    # 5. Multiple providers describing the same event (official beats finmind; rev1 beats rev0)
    multi = pd.DataFrame(
        [
            _ca_row(
                "2330",
                CorporateActionEventType.CASH_DIVIDEND.value,
                d1,
                cash=3.0,
                source="finmind",
                revision=0,
            ),
            _ca_row(
                "2330",
                CorporateActionEventType.CASH_DIVIDEND.value,
                d1,
                cash=3.5,
                source="twse",
                revision=0,
            ),
        ]
    )
    dedup_fwd = deduplicate_corporate_actions(multi)
    dedup_rev = deduplicate_corporate_actions(multi.iloc[::-1].reset_index(drop=True))
    assert len(dedup_fwd) == 1 and dedup_fwd.iloc[0]["source"] == "twse"
    assert dedup_fwd.iloc[0]["cash_per_old_share"] == pytest.approx(3.5)
    assert dedup_rev.iloc[0]["source"] == "twse"

    # 6. Historical correction (rev=1) arriving late on d4 invisible at d2, visible at d4
    hist_corr = pd.DataFrame(
        [
            _ca_row(
                "2330",
                CorporateActionEventType.CASH_DIVIDEND.value,
                d1,
                cash=3.0,
                revision=0,
                available_at=_tpe(2024, 5, 1, 9, 0),
            ),
            _ca_row(
                "2330",
                CorporateActionEventType.CASH_DIVIDEND.value,
                d1,
                cash=5.0,
                revision=1,
                available_at=_tpe(2024, 6, 7, 9, 0),
            ),
        ]
    )
    d_early = deduplicate_corporate_actions(hist_corr, as_of=_tpe(2024, 6, 5, 18, 0))
    d_late = deduplicate_corporate_actions(hist_corr, as_of=_tpe(2024, 6, 7, 18, 0))
    assert d_early.iloc[0]["cash_per_old_share"] == pytest.approx(3.0)
    assert d_late.iloc[0]["cash_per_old_share"] == pytest.approx(5.0)

    # 7. Unconfirmed / NaT availability excluded
    unconfirmed = pd.DataFrame(
        [
            _ca_row(
                "2330",
                CorporateActionEventType.CASH_DIVIDEND.value,
                d1,
                cash=5.0,
                available_at=pd.NaT,
            )
        ]
    )
    assert deduplicate_corporate_actions(unconfirmed).empty


def test_audit_new_007_deduplicate_equal_rank_source_tie_must_be_permutation_invariant() -> None:
    """AUDIT-1.2B-FINAL-007: Equal-rank providers at same rev/available_at depend on row order."""
    d1 = date(2024, 6, 4)
    ts = _tpe(2024, 5, 1, 9, 0)
    r_a = _ca_row(
        "2330",
        CorporateActionEventType.CASH_DIVIDEND.value,
        d1,
        cash=3.5,
        source="vendor_a",
        revision=0,
        available_at=ts,
    )
    r_b = _ca_row(
        "2330",
        CorporateActionEventType.CASH_DIVIDEND.value,
        d1,
        cash=4.0,
        source="vendor_b",
        revision=0,
        available_at=ts,
    )
    res_ab = deduplicate_corporate_actions(pd.DataFrame([r_a, r_b]))
    res_ba = deduplicate_corporate_actions(pd.DataFrame([r_b, r_a]))
    assert res_ab.iloc[0]["source"] == res_ba.iloc[0]["source"]
    assert res_ab.iloc[0]["cash_per_old_share"] == res_ba.iloc[0]["cash_per_old_share"]
