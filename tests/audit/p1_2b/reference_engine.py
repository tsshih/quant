"""Independent golden reference engines for Phase 1.2B financial correctness audit.

Zero reuse of production adjustment, event composition, or return calculation code.
Implements two completely independent reference models using high-precision Decimal
arithmetic (50 significant digits):

1. ``scalar_decimal_reference``:
   Pure chronological, event-by-event scalar formula implementation.
2. ``investor_portfolio_reference``:
   Economic investor simulation starting with ``base_index`` TWD invested at Day 0 close,
   receiving share changes and gross cash distributions chronologically, and reinvesting
   cash distributions at ex-date close according to the documented gross TRI convention.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, getcontext

getcontext().prec = 50

SUPPORTED_TYPES = frozenset(
    {
        "CASH_DIVIDEND",
        "STOCK_DIVIDEND",
        "STOCK_SPLIT",
        "REVERSE_SPLIT",
        "CAPITAL_REDUCTION",
    }
)


@dataclass(frozen=True)
class RefPriceBar:
    """Minimal immutable price observation for independent reference calculations."""

    trading_date: date
    open_price: Decimal | None
    high_price: Decimal | None
    low_price: Decimal | None
    close_price: Decimal | None


@dataclass(frozen=True)
class RefEvent:
    """Minimal immutable corporate action for independent reference calculations."""

    ex_date: date
    event_type: str
    cash_per_old_share: Decimal | None = Decimal("0")
    shares_after_per_old_share: Decimal | None = Decimal("1")
    supported: bool = True


@dataclass(frozen=True)
class RefDayResult:
    """Chronological daily output from an independent reference engine."""

    trading_date: date
    raw_close: Decimal | None
    share_factor: Decimal | None
    cum_share_factor: Decimal | None
    cash_per_prior_share: Decimal | None
    adj_close: Decimal | None
    gross_return: Decimal | None
    daily_return: Decimal | None
    tri: Decimal | None
    valid: bool
    reason: str


def _d(value: float | int | str | Decimal) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _is_valid_event(ev: RefEvent) -> bool:
    if not ev.supported:
        return False
    if ev.event_type not in SUPPORTED_TYPES:
        return False
    if ev.cash_per_old_share is None or ev.shares_after_per_old_share is None:
        return False
    return ev.cash_per_old_share >= Decimal("0") and ev.shares_after_per_old_share > Decimal("0")


def scalar_decimal_reference(
    bars: list[RefPriceBar],
    events: list[RefEvent],
    *,
    base_index: Decimal = Decimal("100"),
) -> list[RefDayResult]:
    """Reference 1: Chronological scalar Decimal implementation.

    Applies corporate actions effective in ``(prev_valid_date, bar.trading_date]``
    in chronological date order. On the same ``ex_date``, cash amounts are on the same
    pre-event share basis (additive) and share ratios multiply. Across distinct dates
    within a multi-day suspension gap ``(d_prev, d_curr]``, an earlier split on ``d_a``
    scales the share count before a later dividend on ``d_b > d_a``.
    """
    ordered_bars = sorted(bars, key=lambda b: b.trading_date)
    ordered_events = sorted(events, key=lambda e: e.ex_date)

    results: list[RefDayResult] = []
    prev_valid_date: date | None = None
    prev_valid_close: Decimal | None = None
    cum_share_factor = Decimal("1")
    prev_tri: Decimal | None = None
    broken_reason: str | None = None

    for bar in ordered_bars:
        if prev_valid_date is not None:
            interval = [
                e for e in ordered_events if prev_valid_date < e.ex_date <= bar.trading_date
            ]
        else:
            interval = []

        # Missing/non-positive close on trading day
        if bar.close_price is None or bar.close_price <= Decimal("0"):
            reason = "MISSING_EX_DATE_PRICE" if interval else (broken_reason or "MISSING_PRICE")
            results.append(
                RefDayResult(
                    trading_date=bar.trading_date,
                    raw_close=bar.close_price,
                    share_factor=None if interval else Decimal("1"),
                    cum_share_factor=cum_share_factor if broken_reason is None else None,
                    cash_per_prior_share=None if interval else Decimal("0"),
                    adj_close=None,
                    gross_return=None,
                    daily_return=None,
                    tri=None,
                    valid=False,
                    reason=reason,
                )
            )
            continue

        # First valid observation
        if prev_valid_close is None:
            results.append(
                RefDayResult(
                    trading_date=bar.trading_date,
                    raw_close=bar.close_price,
                    share_factor=Decimal("1"),
                    cum_share_factor=Decimal("1"),
                    cash_per_prior_share=Decimal("0"),
                    adj_close=bar.close_price,
                    gross_return=Decimal("1"),
                    daily_return=Decimal("0"),
                    tri=base_index,
                    valid=True,
                    reason="VALID",
                )
            )
            prev_valid_date = bar.trading_date
            prev_valid_close = bar.close_price
            prev_tri = base_index
            continue

        # Evaluate interval events chronologically grouped by ex_date
        if broken_reason is None:
            for ev in interval:
                if not _is_valid_event(ev):
                    broken_reason = "UNSUPPORTED_OR_INVALID"
                    break

        if broken_reason is not None:
            results.append(
                RefDayResult(
                    trading_date=bar.trading_date,
                    raw_close=bar.close_price,
                    share_factor=None,
                    cum_share_factor=None,
                    cash_per_prior_share=None,
                    adj_close=None,
                    gross_return=None,
                    daily_return=None,
                    tri=None,
                    valid=False,
                    reason=broken_reason,
                )
            )
            prev_valid_date = bar.trading_date
            prev_valid_close = bar.close_price
            continue

        # Group interval events by distinct ex_date chronologically
        interval_share_mult = Decimal("1")
        interval_cash_per_prior_share = Decimal("0")
        unique_dates = sorted({e.ex_date for e in interval})
        for ex_d in unique_dates:
            day_events = [e for e in interval if e.ex_date == ex_d]
            day_share_mult = Decimal("1")
            day_cash_per_day_old_share = Decimal("0")
            for ev in day_events:
                assert ev.shares_after_per_old_share is not None
                assert ev.cash_per_old_share is not None
                day_share_mult *= ev.shares_after_per_old_share
                day_cash_per_day_old_share += ev.cash_per_old_share
            # Cash received on ex_d is paid on shares held entering ex_d (= interval_share_mult)
            interval_cash_per_prior_share += interval_share_mult * day_cash_per_day_old_share
            interval_share_mult *= day_share_mult

        cum_share_factor *= interval_share_mult
        gross_ret = (
            bar.close_price * interval_share_mult + interval_cash_per_prior_share
        ) / prev_valid_close
        assert prev_tri is not None
        tri = prev_tri * gross_ret

        results.append(
            RefDayResult(
                trading_date=bar.trading_date,
                raw_close=bar.close_price,
                share_factor=interval_share_mult,
                cum_share_factor=cum_share_factor,
                cash_per_prior_share=interval_cash_per_prior_share,
                adj_close=bar.close_price * cum_share_factor,
                gross_return=gross_ret,
                daily_return=gross_ret - Decimal("1"),
                tri=tri,
                valid=True,
                reason="VALID",
            )
        )
        prev_valid_date = bar.trading_date
        prev_valid_close = bar.close_price
        prev_tri = tri

    return results


def investor_portfolio_reference(
    bars: list[RefPriceBar],
    events: list[RefEvent],
    *,
    initial_capital: Decimal = Decimal("100"),
) -> list[RefDayResult]:
    """Reference 2: Hypothetical investor holding shares and reinvesting gross cash at close.

    Tracks actual fractional share balance ``shares`` and pending ``cash_balance``:
    - On first valid trading day ``t0``, invests ``initial_capital`` at ``close[t0]``:
      ``shares = initial_capital / close[t0]``, ``cash = 0``.
    - Across each chronological corporate action effective on ``ex_d``:
      ``cash += shares * day_cash_per_old_share`` and ``shares *= day_share_mult``.
    - On the first valid trading day ``t`` on or after ``ex_d``, reinvests gross ``cash``
      into shares at ``close[t]``: ``shares += cash / close[t]``, ``cash = 0``.
    - End-of-day portfolio wealth equals ``shares * close[t]`` == exact forward gross TRI.
    """
    ordered_bars = sorted(bars, key=lambda b: b.trading_date)
    ordered_events = sorted(events, key=lambda e: e.ex_date)

    results: list[RefDayResult] = []
    shares: Decimal | None = None
    prev_wealth: Decimal | None = None
    prev_valid_date: date | None = None
    cum_share_factor = Decimal("1")
    broken_reason: str | None = None

    for bar in ordered_bars:
        if prev_valid_date is not None:
            interval = [
                e for e in ordered_events if prev_valid_date < e.ex_date <= bar.trading_date
            ]
        else:
            interval = []

        if bar.close_price is None or bar.close_price <= Decimal("0"):
            reason = "MISSING_EX_DATE_PRICE" if interval else (broken_reason or "MISSING_PRICE")
            results.append(
                RefDayResult(
                    trading_date=bar.trading_date,
                    raw_close=bar.close_price,
                    share_factor=None if interval else Decimal("1"),
                    cum_share_factor=cum_share_factor if broken_reason is None else None,
                    cash_per_prior_share=None if interval else Decimal("0"),
                    adj_close=None,
                    gross_return=None,
                    daily_return=None,
                    tri=None,
                    valid=False,
                    reason=reason,
                )
            )
            continue

        if shares is None:
            shares = initial_capital / bar.close_price
            prev_wealth = initial_capital
            prev_valid_date = bar.trading_date
            results.append(
                RefDayResult(
                    trading_date=bar.trading_date,
                    raw_close=bar.close_price,
                    share_factor=Decimal("1"),
                    cum_share_factor=Decimal("1"),
                    cash_per_prior_share=Decimal("0"),
                    adj_close=bar.close_price,
                    gross_return=Decimal("1"),
                    daily_return=Decimal("0"),
                    tri=initial_capital,
                    valid=True,
                    reason="VALID",
                )
            )
            continue

        if broken_reason is None:
            for ev in interval:
                if not _is_valid_event(ev):
                    broken_reason = "UNSUPPORTED_OR_INVALID"
                    break

        if broken_reason is not None:
            results.append(
                RefDayResult(
                    trading_date=bar.trading_date,
                    raw_close=bar.close_price,
                    share_factor=None,
                    cum_share_factor=None,
                    cash_per_prior_share=None,
                    adj_close=None,
                    gross_return=None,
                    daily_return=None,
                    tri=None,
                    valid=False,
                    reason=broken_reason,
                )
            )
            prev_valid_date = bar.trading_date
            continue

        # Investor receives events chronologically by ex_date
        starting_shares = shares
        pending_cash = Decimal("0")
        unique_dates = sorted({e.ex_date for e in interval})
        for ex_d in unique_dates:
            day_events = [e for e in interval if e.ex_date == ex_d]
            day_share_mult = Decimal("1")
            day_cash_rate = Decimal("0")
            for ev in day_events:
                assert ev.shares_after_per_old_share is not None
                assert ev.cash_per_old_share is not None
                day_share_mult *= ev.shares_after_per_old_share
                day_cash_rate += ev.cash_per_old_share
            pending_cash += shares * day_cash_rate
            shares = shares * day_share_mult

        net_share_mult = shares / starting_shares
        cash_per_start_share = pending_cash / starting_shares
        cum_share_factor *= net_share_mult

        # Reinvest gross cash at ex-date close
        if pending_cash > Decimal("0"):
            shares = shares + (pending_cash / bar.close_price)

        wealth = shares * bar.close_price
        assert prev_wealth is not None
        gross_ret = wealth / prev_wealth

        results.append(
            RefDayResult(
                trading_date=bar.trading_date,
                raw_close=bar.close_price,
                share_factor=net_share_mult,
                cum_share_factor=cum_share_factor,
                cash_per_prior_share=cash_per_start_share,
                adj_close=bar.close_price * cum_share_factor,
                gross_return=gross_ret,
                daily_return=gross_ret - Decimal("1"),
                tri=wealth,
                valid=True,
                reason="VALID",
            )
        )
        prev_wealth = wealth
        prev_valid_date = bar.trading_date

    return results
