"""Independent chronological investor ledger reference (50-digit Decimal).

Completely independent of ``twquant.data.adjustments`` and
``twquant.data.corporate_actions``. Uses raw price observations and independently
interpreted corporate action terms to reconstruct exact economic returns for:
- Close-to-close Total Return Index (base=100) and forward split-adjusted prices
- Open-to-open holding-period returns over ``(entry_date, exit_date]``
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, getcontext

getcontext().prec = 50

SUPPORTED_EVENT_TYPES = frozenset(
    {
        "CASH_DIVIDEND",
        "STOCK_DIVIDEND",
        "STOCK_SPLIT",
        "REVERSE_SPLIT",
        "CAPITAL_REDUCTION",
    }
)


@dataclass(frozen=True)
class LedgerBar:
    """Raw market observation for the independent economic ledger."""

    trading_date: date
    open_price: Decimal | None
    high_price: Decimal | None
    low_price: Decimal | None
    close_price: Decimal | None
    is_suspended: bool = False


@dataclass(frozen=True)
class LedgerEvent:
    """Independently interpreted corporate action event."""

    ex_date: date
    event_type: str
    cash_per_entitled_share: Decimal | None = Decimal("0")
    share_multiplier: Decimal | None = Decimal("1")
    is_supported: bool = True
    is_invalid: bool = False


@dataclass(frozen=True)
class LedgerCloseRow:
    """Daily close-to-close ledger state."""

    trading_date: date
    held_shares: Decimal | None
    cum_share_factor: Decimal | None
    adj_close: Decimal | None
    daily_return: Decimal | None
    tri: Decimal | None
    tr_open_entry: Decimal | None
    tr_open_exit: Decimal | None
    is_valid: bool
    status: str
    segment_id: int = -1


@dataclass(frozen=True)
class LedgerOpenHoldingResult:
    """Economic open-to-open holding-period ledger outcome."""

    entry_date: date
    exit_date: date
    entry_value: Decimal | None
    exit_value: Decimal | None
    gross_return: Decimal | None
    net_return: Decimal | None
    is_valid: bool
    status: str


def _event_ok(ev: LedgerEvent) -> tuple[bool, str]:
    if ev.is_invalid:
        return False, "INVALID"
    if not ev.is_supported or ev.event_type not in SUPPORTED_EVENT_TYPES:
        return False, "UNSUPPORTED"
    if ev.cash_per_entitled_share is None or ev.share_multiplier is None:
        return False, "UNSUPPORTED"
    if ev.cash_per_entitled_share < Decimal("0") or ev.share_multiplier <= Decimal("0"):
        return False, "INVALID"
    return True, "VALID"


def _apply_chronological_events_to_ledger(
    held_shares: Decimal,
    events: list[LedgerEvent],
) -> tuple[Decimal, Decimal, bool, str]:
    """Advance ``(held_shares, accumulated_cash)`` across chronological event dates.

    - Groups events by distinct ``ex_date`` in strictly ascending order.
    - Same-day events share the share count entering that date (no double conversion).
    - Earlier splits on ``d_a < d_b`` increase the shares entitled to ``d_b`` dividends.
    - Cash accumulates uninvested during suspensions (zero fabricated intermediate prices).
    """
    if not events:
        return held_shares, Decimal("0"), True, "VALID"

    by_day: dict[date, list[LedgerEvent]] = {}
    for ev in events:
        by_day.setdefault(ev.ex_date, []).append(ev)

    shares = held_shares
    cash_accum = Decimal("0")
    for d in sorted(by_day):
        day_evs = by_day[d]
        saw_unsupported = False
        for ev in day_evs:
            ok, reason = _event_ok(ev)
            if not ok:
                if reason == "INVALID":
                    return Decimal("0"), Decimal("0"), False, "INVALID"
                saw_unsupported = True
        if saw_unsupported:
            return Decimal("0"), Decimal("0"), False, "UNSUPPORTED"

        day_cash_per_share = sum(
            (ev.cash_per_entitled_share for ev in day_evs if ev.cash_per_entitled_share),
            Decimal("0"),
        )
        day_mult = Decimal("1")
        for ev in day_evs:
            assert ev.share_multiplier is not None
            day_mult *= ev.share_multiplier

        # Entitlement is determined by shares held entering date d
        cash_accum += shares * day_cash_per_share
        shares = shares * day_mult

    return shares, cash_accum, True, "VALID"


def run_close_to_close_ledger(
    bars: list[LedgerBar],
    events: list[LedgerEvent],
    *,
    initial_capital: Decimal = Decimal("100"),
    allow_segment_recovery: bool = True,
) -> list[LedgerCloseRow]:
    """Run an independent chronological close-to-close investor ledger.

    Supports both the EXP002A.1 segmented TRI contract (``allow_segment_recovery=True``)
    and the legacy permanent-invalidation contract (``allow_segment_recovery=False``).

    Under the segmented contract:
    - Each symbol starts segment ``0`` on its first trustworthy trading bar
      (``tri=initial_capital``, ``daily_return=0``).
    - A known ``UNSUPPORTED`` corporate action (other than unverified ``MERGER`` identity breaks
      when explicitly disallowed by caller) closes the active investor cohort
      (``is_valid=False, segment_id=-1``). On the next trustworthy bar (valid close, no
      unsupported/invalid event), a new investor cohort starts ``segment_id += 1`` with
      ``tri=initial_capital``, ``daily_return=None``, and ``tr_open_exit=None``.
    - ``INVALID`` financial terms represent unresolved data corruption and NEVER auto-resume.
    """
    ordered = sorted(bars, key=lambda b: b.trading_date)
    out: list[LedgerCloseRow] = []

    shares: Decimal | None = None
    prev_valid_date: date | None = None
    prev_wealth: Decimal | None = None
    cum_share = Decimal("1")
    current_segment_id = -1
    awaiting_restart = False
    unresolved_status: str | None = None

    for bar in ordered:
        interval = (
            [e for e in events if prev_valid_date < e.ex_date <= bar.trading_date]
            if prev_valid_date is not None
            else []
        )

        if bar.close_price is None or bar.close_price <= Decimal("0"):
            st = "MISSING_EX_DATE_PRICE" if interval else (unresolved_status or "MISSING_PRICE")
            out.append(
                LedgerCloseRow(
                    trading_date=bar.trading_date,
                    held_shares=None,
                    cum_share_factor=(
                        cum_share if (unresolved_status is None and not awaiting_restart) else None
                    ),
                    adj_close=None,
                    daily_return=None,
                    tri=None,
                    tr_open_entry=None,
                    tr_open_exit=None,
                    is_valid=False,
                    status=st,
                    segment_id=-1,
                )
            )
            continue

        if unresolved_status is not None:
            out.append(
                LedgerCloseRow(
                    trading_date=bar.trading_date,
                    held_shares=None,
                    cum_share_factor=None,
                    adj_close=None,
                    daily_return=None,
                    tri=None,
                    tr_open_entry=None,
                    tr_open_exit=None,
                    is_valid=False,
                    status=unresolved_status,
                    segment_id=-1,
                )
            )
            prev_valid_date = bar.trading_date
            continue

        if shares is None and not awaiting_restart:
            current_segment_id = 0
            shares = initial_capital / bar.close_price
            prev_wealth = initial_capital
            prev_valid_date = bar.trading_date
            open_idx = (
                initial_capital * (bar.open_price / bar.close_price)
                if (bar.open_price is not None and bar.open_price > Decimal("0"))
                else None
            )
            out.append(
                LedgerCloseRow(
                    trading_date=bar.trading_date,
                    held_shares=shares,
                    cum_share_factor=Decimal("1"),
                    adj_close=bar.close_price,
                    daily_return=Decimal("0"),
                    tri=initial_capital,
                    tr_open_entry=open_idx,
                    tr_open_exit=open_idx,
                    is_valid=True,
                    status="VALID",
                    segment_id=current_segment_id,
                )
            )
            continue

        if awaiting_restart:
            # Verify whether the candidate restart bar itself carries any unsupported/invalid event
            _, _, ev_ok, ev_reason = _apply_chronological_events_to_ledger(Decimal("1"), interval)
            if not ev_ok:
                if ev_reason == "INVALID":
                    unresolved_status = "INVALID"
                    awaiting_restart = False
                out.append(
                    LedgerCloseRow(
                        trading_date=bar.trading_date,
                        held_shares=None,
                        cum_share_factor=None,
                        adj_close=None,
                        daily_return=None,
                        tri=None,
                        tr_open_entry=None,
                        tr_open_exit=None,
                        is_valid=False,
                        status=ev_reason,
                        segment_id=-1,
                    )
                )
                prev_valid_date = bar.trading_date
                shares = None
                prev_wealth = None
                continue

            # Start brand-new investor cohort (new segment) at bar close; no prior-day return
            current_segment_id += 1
            awaiting_restart = False
            cum_share = Decimal("1")
            shares = initial_capital / bar.close_price
            prev_wealth = initial_capital
            prev_valid_date = bar.trading_date
            open_entry_idx = (
                initial_capital * (bar.open_price / bar.close_price)
                if (bar.open_price is not None and bar.open_price > Decimal("0"))
                else None
            )
            out.append(
                LedgerCloseRow(
                    trading_date=bar.trading_date,
                    held_shares=shares,
                    cum_share_factor=Decimal("1"),
                    adj_close=bar.close_price,
                    daily_return=None,
                    tri=initial_capital,
                    tr_open_entry=open_entry_idx,
                    tr_open_exit=None,
                    is_valid=True,
                    status="VALID",
                    segment_id=current_segment_id,
                )
            )
            continue

        assert shares is not None
        starting_shares = shares
        post_ev_shares, cash_received, ok, reason = _apply_chronological_events_to_ledger(
            shares, interval
        )
        if not ok:
            if reason == "UNSUPPORTED" and allow_segment_recovery:
                awaiting_restart = True
            else:
                unresolved_status = reason
                awaiting_restart = False
            out.append(
                LedgerCloseRow(
                    trading_date=bar.trading_date,
                    held_shares=None,
                    cum_share_factor=None,
                    adj_close=None,
                    daily_return=None,
                    tri=None,
                    tr_open_entry=None,
                    tr_open_exit=None,
                    is_valid=False,
                    status=reason,
                    segment_id=-1,
                )
            )
            prev_valid_date = bar.trading_date
            shares = None
            prev_wealth = None
            cum_share = Decimal("1")
            continue

        # Exit value at today's open (before close reinvestment): post_ev_shares * open + cash
        tr_open_exit = (
            post_ev_shares * bar.open_price + cash_received
            if (bar.open_price is not None and bar.open_price > Decimal("0"))
            else None
        )

        # Gross reinvestment at today's valid close
        shares = post_ev_shares + (cash_received / bar.close_price)
        wealth = shares * bar.close_price
        assert prev_wealth is not None
        gross_ret = wealth / prev_wealth
        cum_share *= post_ev_shares / starting_shares

        # Entry index at today's post-ex open (shares * open_price = wealth * open / close)
        tr_open_entry = (
            shares * bar.open_price
            if (bar.open_price is not None and bar.open_price > Decimal("0"))
            else None
        )

        out.append(
            LedgerCloseRow(
                trading_date=bar.trading_date,
                held_shares=shares,
                cum_share_factor=cum_share,
                adj_close=bar.close_price * cum_share,
                daily_return=gross_ret - Decimal("1"),
                tri=wealth,
                tr_open_entry=tr_open_entry,
                tr_open_exit=tr_open_exit,
                is_valid=True,
                status="VALID",
                segment_id=current_segment_id,
            )
        )
        prev_wealth = wealth
        prev_valid_date = bar.trading_date

    return out


def run_open_to_open_ledger(
    bars: list[LedgerBar],
    events: list[LedgerEvent],
    *,
    entry_date: date,
    exit_date: date,
    initial_capital: Decimal = Decimal("100"),
) -> LedgerOpenHoldingResult:
    """Run an independent chronological open-to-open investor ledger over ``(entry, exit]``."""
    if exit_date < entry_date:
        raise ValueError("exit_date < entry_date")

    by_date = {b.trading_date: b for b in bars}
    entry_bar = by_date.get(entry_date)
    if entry_bar is None:
        return LedgerOpenHoldingResult(
            entry_date, exit_date, None, None, None, None, False, "MISSING_ENTRY_PRICE"
        )
    if entry_bar.is_suspended:
        return LedgerOpenHoldingResult(
            entry_date, exit_date, None, None, None, None, False, "SUSPENDED_ENTRY"
        )
    if entry_bar.open_price is None or entry_bar.open_price <= Decimal("0"):
        return LedgerOpenHoldingResult(
            entry_date, exit_date, None, None, None, None, False, "MISSING_ENTRY_PRICE"
        )

    if entry_date == exit_date:
        return LedgerOpenHoldingResult(
            entry_date,
            exit_date,
            initial_capital,
            initial_capital,
            Decimal("1"),
            Decimal("0"),
            True,
            "VALID",
        )

    exit_bar = by_date.get(exit_date)
    if exit_bar is None:
        return LedgerOpenHoldingResult(
            entry_date, exit_date, initial_capital, None, None, None, False, "MISSING_EXIT_PRICE"
        )
    if exit_bar.is_suspended:
        return LedgerOpenHoldingResult(
            entry_date, exit_date, initial_capital, None, None, None, False, "SUSPENDED_EXIT"
        )
    if exit_bar.open_price is None or exit_bar.open_price <= Decimal("0"):
        return LedgerOpenHoldingResult(
            entry_date, exit_date, initial_capital, None, None, None, False, "MISSING_EXIT_PRICE"
        )

    # Investor buys post-ex at entry_date open (zero entitlement to entry_date events)
    shares = initial_capital / entry_bar.open_price
    anchor = entry_date

    # Intermediate trading sessions strictly inside (entry_date, exit_date)
    mid_dates = sorted(d for d in by_date if entry_date < d < exit_date)
    for d_mid in mid_dates:
        mid_bar = by_date[d_mid]
        if mid_bar.is_suspended or mid_bar.close_price is None or mid_bar.close_price <= Decimal(0):
            # Suspended / missing close: hold shares and defer events until valid close/exit
            continue
        mid_evs = [e for e in events if anchor < e.ex_date <= d_mid]
        if mid_evs:
            shares, cash_mid, ok, reason = _apply_chronological_events_to_ledger(shares, mid_evs)
            if not ok:
                return LedgerOpenHoldingResult(
                    entry_date, exit_date, initial_capital, None, None, None, False, reason
                )
            # Reinvest gross cash at intermediate close
            shares = shares + (cash_mid / mid_bar.close_price)
        anchor = d_mid

    # Final leg: events in (anchor, exit_date] settled at exit_date open (cum-ex)
    exit_evs = [e for e in events if anchor < e.ex_date <= exit_date]
    shares, cash_exit, ok, reason = _apply_chronological_events_to_ledger(shares, exit_evs)
    if not ok:
        return LedgerOpenHoldingResult(
            entry_date, exit_date, initial_capital, None, None, None, False, reason
        )

    exit_value = shares * exit_bar.open_price + cash_exit
    gross_ret = exit_value / initial_capital
    return LedgerOpenHoldingResult(
        entry_date=entry_date,
        exit_date=exit_date,
        entry_value=initial_capital,
        exit_value=exit_value,
        gross_return=gross_ret,
        net_return=gross_ret - Decimal("1"),
        is_valid=True,
        status="VALID",
    )
