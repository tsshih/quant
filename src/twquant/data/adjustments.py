"""Pure financial calculation engine for split-adjusted prices and forward Total Return Index.

Architecture guarantees:
- Independently testable pure functions (no provider, storage, DuckDB, or CLI I/O).
- Raw OHLC prices are NEVER modified.
- Produces three separated financial representations:
  1. Raw prices (``raw_open``, ``raw_high``, ``raw_low``, ``raw_close``)
  2. Forward split-adjusted prices (``adj_open``, ``adj_high``, ``adj_low``, ``adj_close``)
  3. Forward gross Total Return Index (``total_return_index`` / ``tr_close``, base=100.0)
- Forward-only indexing guarantees future corporate actions NEVER retroactively alter
  historical adjusted prices or total return index values.
- Unsupported or incomplete corporate actions (e.g. capital reductions without verified
  terms, rights issues, mergers) NEVER silently produce artificial returns; instead they
  propagate explicit data-quality flags (``adjustment_status``, ``is_adjustment_valid``)
  and emit ``NaN`` returns/index across the discontinuity.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from typing import Any

import numpy as np
import pandas as pd

from twquant.data.corporate_actions import (
    EVENT_ORDER_PRIORITY,
    CorporateActionEventType,
    CorporateActionValidationStatus,
    deduplicate_corporate_actions,
    is_event_supported_for_adjustment,
)
from twquant.data.coverage import CoverageAssessment
from twquant.domain import DEFAULT_RESEARCH_MARKETS, Currency, ensure_taipei_datetime

DEFAULT_TRI_BASE: float = 100.0


class PriceAdjustmentStatus(StrEnum):
    """Row-level data quality flag propagated into derived adjusted/TRI series."""

    VALID = "VALID"
    MISSING_PRICE = "MISSING_PRICE"
    MISSING_EX_DATE_PRICE = "MISSING_EX_DATE_PRICE"
    UNSUPPORTED_CORPORATE_ACTION = "UNSUPPORTED_CORPORATE_ACTION"
    UNVERIFIED_CORPORATE_ACTIONS = "UNVERIFIED_CORPORATE_ACTIONS"
    INVALID_EVENT = "INVALID_EVENT"


class HoldingPeriodReturnStatus(StrEnum):
    """Explicit outcome status for open-to-open holding-period return calculation."""

    VALID = "VALID"
    MISSING_ENTRY_PRICE = "MISSING_ENTRY_PRICE"
    MISSING_EXIT_PRICE = "MISSING_EXIT_PRICE"
    SUSPENDED_ENTRY = "SUSPENDED_ENTRY"
    SUSPENDED_EXIT = "SUSPENDED_EXIT"
    UNSUPPORTED_CORPORATE_ACTION = "UNSUPPORTED_CORPORATE_ACTION"
    UNVERIFIED_CORPORATE_ACTIONS = "UNVERIFIED_CORPORATE_ACTIONS"
    INVALID_EVENT = "INVALID_EVENT"


@dataclass(frozen=True)
class HoldingPeriodReturnResult:
    """Result of an independently computed open-to-open holding-period return.

    Holding-period semantics (AUDIT-1.2B-004):
    - Entry at ``entry_date`` market open (post-ex): excludes ``entry_date`` dividends
      and does NOT re-apply ``entry_date`` splits.
    - Exit at ``exit_date`` market open (cum-ex): includes ``exit_date`` dividends and
      converts held shares across ``exit_date`` splits.
    - Corporate actions strictly inside ``(entry_date, exit_date]`` are composed
      chronologically; intermediate cash dividends are reinvested gross at each
      intermediate ex-date close (never fabricating reinvestment prices during halts).
    """

    symbol: str
    entry_date: date
    exit_date: date
    entry_open: float
    exit_open: float
    gross_return: float
    net_return: float
    status: str
    is_valid: bool
    applied_event_ids: tuple[str, ...] = ()
    notes: str | None = None


DERIVED_PRICE_COLUMNS: tuple[str, ...] = (
    "date",
    "symbol",
    "raw_open",
    "raw_high",
    "raw_low",
    "raw_close",
    "share_adj_factor",
    "cum_share_factor",
    "cash_distribution",
    "adj_open",
    "adj_high",
    "adj_low",
    "adj_close",
    "daily_total_return",
    "total_return_index",
    "tr_open",
    "tr_open_entry",
    "tr_open_exit",
    "tr_close",
    "return_factor",
    "currency",
    "market",
    "research_eligible",
    "adjustment_status",
    "is_adjustment_valid",
    "applied_event_ids",
    "available_at",
)


def _to_date(val: Any) -> date:
    if isinstance(val, pd.Timestamp):
        return val.date()
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    return date.fromisoformat(str(val)[:10])


def _filter_research_eligible_prices(
    daily_prices: pd.DataFrame,
    *,
    research_markets: Sequence[str],
    require_eligibility_metadata: bool,
) -> pd.DataFrame:
    """Enforce research-market isolation identical to daily_prices / MarketDataView."""
    if daily_prices.empty:
        return daily_prices.copy()

    has_elig = "research_eligible" in daily_prices.columns
    has_mkt = "market" in daily_prices.columns
    if require_eligibility_metadata and not (has_elig and has_mkt):
        raise ValueError(
            "daily_prices is missing required research-scope metadata "
            "('research_eligible' and 'market'); legacy datasets cannot silently bypass "
            "research-scope validation"
        )

    mask = pd.Series(True, index=daily_prices.index)
    if has_elig:
        mask &= daily_prices["research_eligible"].astype(bool)
    if has_mkt and research_markets:
        allowed = {str(m).upper() for m in research_markets}
        mask &= daily_prices["market"].astype(str).str.upper().isin(allowed)
    return daily_prices[mask].copy()


def compute_single_day_gross_return(
    close_prev: float,
    close_curr: float,
    *,
    shares_after_per_old_share: float = 1.0,
    cash_per_old_share: float = 0.0,
) -> float:
    """Compute exact single-period gross total return on an old-share basis.

    Formula:
        gross_return_t = (close_t * shares_after_per_old_share + cash_per_old_share) / close_prev

    Assumes ``cash_per_old_share`` is already expressed per pre-event (old) share.
    """
    if not np.isfinite(close_prev) or close_prev <= 0.0:
        raise ValueError(f"close_prev must be finite and > 0, got {close_prev}")
    if not np.isfinite(close_curr) or close_curr < 0.0:
        raise ValueError(f"close_curr must be finite and >= 0, got {close_curr}")
    if not np.isfinite(shares_after_per_old_share) or shares_after_per_old_share <= 0.0:
        raise ValueError(
            f"shares_after_per_old_share must be finite and > 0, got {shares_after_per_old_share}"
        )
    if not np.isfinite(cash_per_old_share) or cash_per_old_share < 0.0:
        raise ValueError(f"cash_per_old_share must be finite and >= 0, got {cash_per_old_share}")
    return (close_curr * shares_after_per_old_share + cash_per_old_share) / close_prev


def compose_chronological_events(
    events: Sequence[Mapping[str, Any]],
) -> tuple[float, float, str, list[str]]:
    """Chronologically compose corporate actions effective in ``(prev_valid_date, curr_date]``.

    Fixes AUDIT-1.2B-007 by distinguishing same-day events from multi-day sequential events
    (e.g., split on day ``d_a`` followed by cash dividend on day ``d_b > d_a`` during a
    multi-day suspension):
    - Events are grouped by effective ``ex_date`` in strictly ascending date order and
      ordered deterministically within each date by ``(EVENT_ORDER_PRIORITY, event_id)``.
    - Within the **same** ``ex_date``, all events share the same pre-event share basis
      (entering shares = ``running_share_factor`` per original share held at
      ``prev_valid_date`` close):
        * ``day_cash = sum(cash_per_old_share)`` (no double conversion with same-day split)
        * ``day_share_factor = prod(shares_after_per_old_share)``
        * ``combined_cash += running_share_factor * day_cash``
        * ``running_share_factor *= day_share_factor``
    - Across **different** dates ``d_a < d_b``, a share conversion on ``d_a`` scales the
      currently held share count before ``d_b``'s cash distribution is credited, while
      uninvested cash during a suspension never fabricates an intermediate reinvestment price.
    - Any ``INVALID`` or unsupported event immediately aborts composition and returns the
      corresponding error/unsupported status with ``NaN`` factors.
    """
    if not events:
        return 1.0, 0.0, PriceAdjustmentStatus.VALID.value, []

    # Group events by chronological ex_date (fallback to effective_date, or date.min if absent)
    by_date: dict[date, list[Mapping[str, Any]]] = {}
    for ev in events:
        raw_d = ev.get("ex_date") or ev.get("effective_date")
        ev_d = _to_date(raw_d) if (raw_d is not None and not pd.isna(raw_d)) else date.min
        by_date.setdefault(ev_d, []).append(ev)

    running_share_factor = 1.0
    combined_cash_per_prior_share = 0.0
    event_ids: list[str] = []

    for ev_date in sorted(by_date):
        day_events = sorted(
            by_date[ev_date],
            key=lambda e: (
                EVENT_ORDER_PRIORITY.get(str(e.get("event_type") or "OTHER"), 99),
                str(e.get("event_id") or ""),
            ),
        )
        day_share_factor = 1.0
        day_cash_per_entering_share = 0.0

        # Validate all events on this date first (INVALID takes precedence over UNSUPPORTED)
        day_unsupported = False
        for ev in day_events:
            ev_id = str(ev.get("event_id") or "")
            if ev_id:
                event_ids.append(ev_id)
            ev_type = str(ev.get("event_type") or CorporateActionEventType.OTHER.value)
            val_status = str(ev.get("validation_status") or "")
            cash = ev.get("cash_per_old_share")
            ratio = ev.get("shares_after_per_old_share")

            if val_status == CorporateActionValidationStatus.INVALID.value:
                return (
                    float("nan"),
                    float("nan"),
                    PriceAdjustmentStatus.INVALID_EVENT.value,
                    event_ids,
                )
            if not is_event_supported_for_adjustment(ev_type, val_status, cash, ratio):
                day_unsupported = True

        if day_unsupported:
            return (
                float("nan"),
                float("nan"),
                PriceAdjustmentStatus.UNSUPPORTED_CORPORATE_ACTION.value,
                event_ids,
            )

        for ev in day_events:
            day_share_factor *= float(ev["shares_after_per_old_share"])
            day_cash_per_entering_share += float(ev["cash_per_old_share"])

        # Credit this date's cash per currently held share BEFORE updating shares for future dates
        combined_cash_per_prior_share += running_share_factor * day_cash_per_entering_share
        running_share_factor *= day_share_factor

    return (
        running_share_factor,
        combined_cash_per_prior_share,
        PriceAdjustmentStatus.VALID.value,
        event_ids,
    )


def _combine_interval_events(
    events: Sequence[Mapping[str, Any]],
) -> tuple[float, float, str, list[str]]:
    """Internal alias delegating to ``compose_chronological_events``."""
    return compose_chronological_events(events)


def _compute_symbol_series(
    sym_prices: pd.DataFrame,
    sym_events: list[dict[str, Any]],
    *,
    base_index: float,
    initial_state: dict[str, Any] | None = None,
    coverage_assessment: CoverageAssessment | None = None,
) -> list[dict[str, Any]]:
    """Compute forward split-adjusted prices and forward gross TRI for one symbol."""
    ordered_prices = sym_prices.sort_values("date", kind="mergesort")

    # Index events by their effective ex_date (sorted canonically)
    prepared_events: list[tuple[date, dict[str, Any]]] = []
    for ev in sym_events:
        d = ev.get("ex_date") or ev.get("effective_date")
        if d is None or pd.isna(d):
            continue
        prepared_events.append((_to_date(d), ev))

    if initial_state is not None:
        prev_valid_date: date | None = initial_state["prev_valid_date"]
        prev_valid_close: float | None = initial_state["prev_valid_close"]
        cum_share_factor: float = float(initial_state["cum_share_factor"])
        prev_tri: float | None = initial_state["prev_tri"]
        series_broken_status: str | None = initial_state["series_broken_status"]
    else:
        prev_valid_date = None
        prev_valid_close = None
        cum_share_factor = 1.0
        prev_tri = None
        series_broken_status = None

    has_market = "market" in ordered_prices.columns
    has_elig = "research_eligible" in ordered_prices.columns
    has_currency = "currency" in ordered_prices.columns
    has_avail = "available_at" in ordered_prices.columns

    out_rows: list[dict[str, Any]] = []

    for row in ordered_prices.itertuples(index=False):
        row_date = _to_date(row.date)
        sym = str(row.symbol).strip()
        raw_o = float(row.open) if not pd.isna(row.open) else float("nan")
        raw_h = float(row.high) if not pd.isna(row.high) else float("nan")
        raw_l = float(row.low) if not pd.isna(row.low) else float("nan")
        raw_c = float(row.close) if not pd.isna(row.close) else float("nan")
        raw_mkt = getattr(row, "market", None) if has_market else None
        mkt: str | None = None if raw_mkt is None or pd.isna(raw_mkt) else str(raw_mkt)
        elig = bool(getattr(row, "research_eligible", True)) if has_elig else True
        ccy = (
            str(getattr(row, "currency", Currency.TWD.value))
            if has_currency
            else Currency.TWD.value
        )
        avail = getattr(row, "available_at", pd.NaT) if has_avail else pd.NaT

        # Case 0: Incomplete corporate action coverage across (prev_valid_date, row_date]
        # (AUDIT-1.2B-FINAL-003: checks non-trading/suspension calendar days inside interval)
        if coverage_assessment is not None and not coverage_assessment.covers_interval(
            prev_valid_date, row_date
        ):
            series_broken_status = PriceAdjustmentStatus.UNVERIFIED_CORPORATE_ACTIONS.value
            out_rows.append(
                {
                    "date": row_date,
                    "symbol": sym,
                    "raw_open": raw_o,
                    "raw_high": raw_h,
                    "raw_low": raw_l,
                    "raw_close": raw_c,
                    "share_adj_factor": float("nan"),
                    "cum_share_factor": float("nan"),
                    "cash_distribution": float("nan"),
                    "adj_open": float("nan"),
                    "adj_high": float("nan"),
                    "adj_low": float("nan"),
                    "adj_close": float("nan"),
                    "daily_total_return": float("nan"),
                    "total_return_index": float("nan"),
                    "tr_open": float("nan"),
                    "tr_open_entry": float("nan"),
                    "tr_open_exit": float("nan"),
                    "tr_close": float("nan"),
                    "return_factor": float("nan"),
                    "currency": ccy,
                    "market": mkt,
                    "research_eligible": elig,
                    "adjustment_status": PriceAdjustmentStatus.UNVERIFIED_CORPORATE_ACTIONS.value,
                    "is_adjustment_valid": False,
                    "applied_event_ids": None,
                    "available_at": avail,
                }
            )
            if np.isfinite(raw_c) and raw_c > 0.0:
                prev_valid_date = row_date
                prev_valid_close = raw_c
            continue

        # Events effective in (prev_valid_date, row_date]
        if prev_valid_date is not None:
            interval_events = [
                ev for ev_d, ev in prepared_events if prev_valid_date < ev_d <= row_date
            ]
        else:
            # First trading day of the series: do NOT apply historical actions dated on or
            # before the start bar to compute a non-existent prior-day return.
            interval_events = []

        # Case 1: Missing/NaN close on this trading day (e.g. halt day)
        if not np.isfinite(raw_c) or raw_c <= 0.0:
            has_ex_event = len(interval_events) > 0
            status = (
                PriceAdjustmentStatus.MISSING_EX_DATE_PRICE.value
                if has_ex_event
                else (series_broken_status or PriceAdjustmentStatus.MISSING_PRICE.value)
            )
            ev_ids_str = ",".join(
                str(e.get("event_id", "")) for e in interval_events if e.get("event_id")
            )
            out_rows.append(
                {
                    "date": row_date,
                    "symbol": sym,
                    "raw_open": raw_o,
                    "raw_high": raw_h,
                    "raw_low": raw_l,
                    "raw_close": raw_c,
                    "share_adj_factor": float("nan") if has_ex_event else 1.0,
                    "cum_share_factor": cum_share_factor
                    if series_broken_status is None
                    else float("nan"),
                    "cash_distribution": float("nan") if has_ex_event else 0.0,
                    "adj_open": float("nan"),
                    "adj_high": float("nan"),
                    "adj_low": float("nan"),
                    "adj_close": float("nan"),
                    "daily_total_return": float("nan"),
                    "total_return_index": float("nan"),
                    "tr_open": float("nan"),
                    "tr_open_entry": float("nan"),
                    "tr_open_exit": float("nan"),
                    "tr_close": float("nan"),
                    "return_factor": float("nan"),
                    "currency": ccy,
                    "market": mkt,
                    "research_eligible": elig,
                    "adjustment_status": status,
                    "is_adjustment_valid": False,
                    "applied_event_ids": ev_ids_str or None,
                    "available_at": avail,
                }
            )
            # Notice: prev_valid_date and prev_valid_close are intentionally NOT updated,
            # so any event in (prev_valid_date, next_valid_date] will still be captured
            # when trading resumes with a valid price!
            continue

        # Case 2: First valid price bar of the series
        if prev_valid_close is None:
            tri_close = float(base_index)
            tri_open = (
                float(base_index) * (raw_o / raw_c)
                if (np.isfinite(raw_o) and raw_o > 0.0)
                else float("nan")
            )
            out_rows.append(
                {
                    "date": row_date,
                    "symbol": sym,
                    "raw_open": raw_o,
                    "raw_high": raw_h,
                    "raw_low": raw_l,
                    "raw_close": raw_c,
                    "share_adj_factor": 1.0,
                    "cum_share_factor": 1.0,
                    "cash_distribution": 0.0,
                    "adj_open": raw_o,
                    "adj_high": raw_h,
                    "adj_low": raw_l,
                    "adj_close": raw_c,
                    "daily_total_return": 0.0,
                    "total_return_index": tri_close,
                    "tr_open": tri_open,
                    "tr_open_entry": tri_open,
                    "tr_open_exit": tri_open,
                    "tr_close": tri_close,
                    "return_factor": tri_close / raw_c,
                    "currency": ccy,
                    "market": mkt,
                    "research_eligible": elig,
                    "adjustment_status": PriceAdjustmentStatus.VALID.value,
                    "is_adjustment_valid": True,
                    "applied_event_ids": None,
                    "available_at": avail,
                }
            )
            prev_valid_date = row_date
            prev_valid_close = raw_c
            cum_share_factor = 1.0
            prev_tri = tri_close
            continue

        # Case 3: Subsequent valid trading day
        share_factor, cash_dist, ev_status, ev_ids = _combine_interval_events(interval_events)
        ev_ids_str = ",".join(ev_ids) if ev_ids else None

        if ev_status != PriceAdjustmentStatus.VALID.value:
            # Propagate discontinuity: do NOT compute artificial return across unsupported event
            series_broken_status = ev_status

        if series_broken_status is not None:
            out_rows.append(
                {
                    "date": row_date,
                    "symbol": sym,
                    "raw_open": raw_o,
                    "raw_high": raw_h,
                    "raw_low": raw_l,
                    "raw_close": raw_c,
                    "share_adj_factor": share_factor,
                    "cum_share_factor": float("nan"),
                    "cash_distribution": cash_dist,
                    "adj_open": float("nan"),
                    "adj_high": float("nan"),
                    "adj_low": float("nan"),
                    "adj_close": float("nan"),
                    "daily_total_return": float("nan"),
                    "total_return_index": float("nan"),
                    "tr_open": float("nan"),
                    "tr_open_entry": float("nan"),
                    "tr_open_exit": float("nan"),
                    "tr_close": float("nan"),
                    "return_factor": float("nan"),
                    "currency": ccy,
                    "market": mkt,
                    "research_eligible": elig,
                    "adjustment_status": series_broken_status,
                    "is_adjustment_valid": False,
                    "applied_event_ids": ev_ids_str,
                    "available_at": avail,
                }
            )
            prev_valid_date = row_date
            prev_valid_close = raw_c
            continue

        # Valid supported transition: compute exact forward split-adjusted price and gross TRI
        cum_share_factor = cum_share_factor * share_factor
        gross_ret = compute_single_day_gross_return(
            prev_valid_close,
            raw_c,
            shares_after_per_old_share=share_factor,
            cash_per_old_share=cash_dist,
        )
        assert prev_tri is not None
        tri_close = prev_tri * gross_ret
        if np.isfinite(raw_o) and raw_o > 0.0:
            # Post-ex open entry index (AUDIT-1.2B-004): buyer entering at ex-date open
            # pays the already post-ex price and does NOT receive today's dividend C_t.
            # Window-independent ratio: tr_open_entry / TRI_t = raw_o / raw_c.
            tri_open_entry = tri_close * (raw_o / raw_c)
            # Cum-ex open exit index: holder from prior close exiting at today's open
            # retains entitlement to all corporate actions in (prev_valid_date, row_date].
            gross_open_exit_ret = compute_single_day_gross_return(
                prev_valid_close,
                raw_o,
                shares_after_per_old_share=share_factor,
                cash_per_old_share=cash_dist,
            )
            tri_open_exit = prev_tri * gross_open_exit_ret
        else:
            tri_open_entry = float("nan")
            tri_open_exit = float("nan")

        out_rows.append(
            {
                "date": row_date,
                "symbol": sym,
                "raw_open": raw_o,
                "raw_high": raw_h,
                "raw_low": raw_l,
                "raw_close": raw_c,
                "share_adj_factor": share_factor,
                "cum_share_factor": cum_share_factor,
                "cash_distribution": cash_dist,
                "adj_open": raw_o * cum_share_factor if np.isfinite(raw_o) else float("nan"),
                "adj_high": raw_h * cum_share_factor if np.isfinite(raw_h) else float("nan"),
                "adj_low": raw_l * cum_share_factor if np.isfinite(raw_l) else float("nan"),
                "adj_close": raw_c * cum_share_factor,
                "daily_total_return": gross_ret - 1.0,
                "total_return_index": tri_close,
                "tr_open": tri_open_entry,
                "tr_open_entry": tri_open_entry,
                "tr_open_exit": tri_open_exit,
                "tr_close": tri_close,
                "return_factor": tri_close / raw_c,
                "currency": ccy,
                "market": mkt,
                "research_eligible": elig,
                "adjustment_status": PriceAdjustmentStatus.VALID.value,
                "is_adjustment_valid": True,
                "applied_event_ids": ev_ids_str,
                "available_at": avail,
            }
        )
        prev_valid_date = row_date
        prev_valid_close = raw_c
        prev_tri = tri_close

    return out_rows


def compute_adjusted_and_total_return_series(
    daily_prices: pd.DataFrame,
    corporate_actions: pd.DataFrame | None = None,
    *,
    base_index: float = DEFAULT_TRI_BASE,
    as_of: datetime | None = None,
    research_markets: Sequence[str] = DEFAULT_RESEARCH_MARKETS,
    require_eligibility_metadata: bool = False,
    coverage_assessments: Mapping[str, CoverageAssessment] | None = None,
) -> pd.DataFrame:
    """Compute forward split-adjusted prices and forward gross Total Return Index.

    Parameters
    ----------
    daily_prices:
        Canonical daily price bars (raw OHLC prices are NEVER mutated).
    corporate_actions:
        Normalized corporate actions table (deduplicated & PIT-resolved internally).
    base_index:
        Starting value for the forward Total Return Index (default ``100.0``).
    as_of:
        Optional PIT cutoff timestamp. Restricts both prices and corporate action
        visibility/revisions to ``available_at <= as_of`` and ``date <= as_of.date()``.
        Announced future events (``available_at <= as_of`` with ``ex_date > as_of.date()``)
        do NOT affect realized returns before their effective trading date.
    research_markets:
        Allowed research markets (default ``("TWSE", "TPEX")``).
    require_eligibility_metadata:
        When True, raises ``ValueError`` if ``daily_prices`` lacks ``research_eligible``
        or ``market`` columns, preventing legacy datasets from silently bypassing
        research-scope isolation.
    """
    if not np.isfinite(base_index) or base_index <= 0.0:
        raise ValueError(f"base_index must be finite and > 0, got {base_index}")

    if daily_prices.empty:
        return pd.DataFrame(columns=list(DERIVED_PRICE_COLUMNS))

    work_prices = _filter_research_eligible_prices(
        daily_prices,
        research_markets=research_markets,
        require_eligibility_metadata=require_eligibility_metadata,
    )
    if work_prices.empty:
        return pd.DataFrame(columns=list(DERIVED_PRICE_COLUMNS))

    if as_of is not None:
        cutoff = ensure_taipei_datetime(as_of, "as_of")
        cutoff_date = cutoff.date()
        date_mask = work_prices["date"].map(lambda d: _to_date(d) <= cutoff_date)
        work_prices = work_prices[date_mask].copy()
        if "available_at" in work_prices.columns and not work_prices.empty:
            avail_mask = work_prices["available_at"].map(
                lambda ts: (
                    ts is not None
                    and not pd.isna(ts)
                    and ensure_taipei_datetime(
                        ts.to_pydatetime() if isinstance(ts, pd.Timestamp) else ts,
                        "available_at",
                    )
                    <= cutoff
                )
            )
            work_prices = work_prices[avail_mask].copy()

    if work_prices.empty:
        return pd.DataFrame(columns=list(DERIVED_PRICE_COLUMNS))

    events_by_sym: dict[str, list[dict[str, Any]]] = {}
    if corporate_actions is not None and not corporate_actions.empty:
        deduped_ca = deduplicate_corporate_actions(corporate_actions, as_of=as_of)
        for rec in deduped_ca.to_dict(orient="records"):
            sym = str(rec["symbol"]).strip()
            events_by_sym.setdefault(sym, []).append(rec)

    all_rows: list[dict[str, Any]] = []
    for sym, grp in work_prices.groupby("symbol", sort=True):
        sym_str = str(sym).strip()
        cov_assess = coverage_assessments.get(sym_str) if coverage_assessments is not None else None
        all_rows.extend(
            _compute_symbol_series(
                grp,
                events_by_sym.get(sym_str, []),
                base_index=base_index,
                coverage_assessment=cov_assess,
            )
        )

    if not all_rows:
        return pd.DataFrame(columns=list(DERIVED_PRICE_COLUMNS))

    out = pd.DataFrame(all_rows, columns=list(DERIVED_PRICE_COLUMNS))
    out = out.sort_values(by=["date", "symbol"], kind="mergesort").reset_index(drop=True)
    return out


_BROKEN_STATUSES: frozenset[str] = frozenset(
    {
        PriceAdjustmentStatus.UNSUPPORTED_CORPORATE_ACTION.value,
        PriceAdjustmentStatus.UNVERIFIED_CORPORATE_ACTIONS.value,
        PriceAdjustmentStatus.INVALID_EVENT.value,
    }
)


def _float_equal_nan(a: Any, b: Any, tol: float = 1e-12) -> bool:
    a_na = a is None or pd.isna(a)
    b_na = b is None or pd.isna(b)
    if a_na and b_na:
        return True
    if a_na or b_na:
        return False
    return abs(float(a) - float(b)) <= tol


def _find_earliest_dirty_index(
    prev_df: pd.DataFrame,
    full_sym_prices: pd.DataFrame,
    sym_events: list[dict[str, Any]],
    coverage_assessment: CoverageAssessment | None,
    *,
    base_index: float = DEFAULT_TRI_BASE,
) -> int | None:
    """Detect the earliest row index in ``prev_df`` affected by any input change.

    Detects:
    - Earlier out-of-order price arrival (before ``prev_df.date[0]``)
    - Missing historical intervals backfilled or removed inside ``prev_df``
    - Historical OHLC price corrections
    - Corporate action revisions, late-arriving events (including on trailing halted days),
      same-revision provider overrides, or changed event terms on any date within ``prev_df``
    - Corporate action coverage status changes across ``(prev_valid_date, d_cur]``
    - Calculation parameter changes such as ``base_index`` (AUDIT-1.2B-FINAL-006)

    Returns ``None`` if ``prev_df`` is 100% consistent with ``full_sym_prices`` and
    ``sym_events`` up through ``prev_df.date[-1]``; otherwise returns the earliest
    affected positional index (``0`` triggers full symbol recomputation).
    """
    ordered_prices = full_sym_prices.sort_values("date", kind="mergesort").reset_index(drop=True)
    if "tr_open_entry" not in prev_df.columns or "tr_open_exit" not in prev_df.columns:
        return 0
    prev_dates = [_to_date(d) for d in prev_df["date"].tolist()]
    if not prev_dates:
        return 0

    # Check whether base_index changed relative to the first valid bar in prev_df (FINAL-006)
    if "is_adjustment_valid" in prev_df.columns and "total_return_index" in prev_df.columns:
        valid_prev = prev_df[prev_df["is_adjustment_valid"].astype(bool)]
        if not valid_prev.empty:
            first_tri = valid_prev.iloc[0]["total_return_index"]
            if pd.notna(first_tri) and not _float_equal_nan(first_tri, base_index):
                return 0

    last_prev_date = prev_dates[-1]

    hist_prices = ordered_prices[
        ordered_prices["date"].map(lambda d, cut=last_prev_date: _to_date(d) <= cut)
    ].reset_index(drop=True)
    hist_dates = [_to_date(d) for d in hist_prices["date"].tolist()]

    # Compare date sequences element-by-element to locate earliest insertion/deletion
    min_len = min(len(prev_dates), len(hist_dates))
    for i in range(min_len):
        if prev_dates[i] != hist_dates[i]:
            return i
    if len(prev_dates) != len(hist_dates):
        return min_len

    # Prepare resolved events indexed by ex_date
    prepared_events: list[tuple[date, dict[str, Any]]] = []
    for ev in sym_events:
        d_raw = ev.get("ex_date") or ev.get("effective_date")
        if d_raw is not None and not pd.isna(d_raw):
            prepared_events.append((_to_date(d_raw), ev))

    # Walk aligned rows comparing raw OHLC, coverage, and resolved corporate actions
    prev_valid_date: date | None = None
    for i in range(len(prev_df)):
        p_row = hist_prices.iloc[i]
        e_row = prev_df.iloc[i]
        d_cur = hist_dates[i]

        # 1. Check historical OHLC corrections
        for p_col, e_col in (
            ("open", "raw_open"),
            ("high", "raw_high"),
            ("low", "raw_low"),
            ("close", "raw_close"),
        ):
            if e_col in prev_df.columns and not _float_equal_nan(
                p_row.get(p_col), e_row.get(e_col)
            ):
                return i

        # 2. Check coverage readiness changes over complete interval (prev_valid_date, d_cur]
        if coverage_assessment is not None:
            is_covered = coverage_assessment.covers_interval(prev_valid_date, d_cur)
            was_unverified = (
                str(e_row.get("adjustment_status", ""))
                == PriceAdjustmentStatus.UNVERIFIED_CORPORATE_ACTIONS.value
            )
            if (not is_covered and not was_unverified) or (is_covered and was_unverified):
                return i

        # 3. Check resolved corporate actions for (prev_valid_date, d_cur]
        raw_c = float(p_row["close"]) if not pd.isna(p_row["close"]) else float("nan")
        if prev_valid_date is not None:
            interval_events = [
                ev for ev_d, ev in prepared_events if prev_valid_date < ev_d <= d_cur
            ]
            stored_ids = e_row.get("applied_event_ids")
            stored_ids_norm = (
                None
                if (stored_ids is None or pd.isna(stored_ids) or not str(stored_ids))
                else str(stored_ids)
            )
            if np.isfinite(raw_c) and raw_c > 0.0:
                sf, cd, ev_st, ev_ids = _combine_interval_events(interval_events)
                exp_ids = ",".join(ev_ids) if ev_ids else None
                if stored_ids_norm != exp_ids:
                    return i
                if not _float_equal_nan(sf, e_row.get("share_adj_factor")):
                    return i
                if not _float_equal_nan(cd, e_row.get("cash_distribution")):
                    return i
                if (
                    ev_st != PriceAdjustmentStatus.VALID.value
                    and str(e_row.get("adjustment_status", "")) != ev_st
                ):
                    return i
            else:
                # Halted / missing-price bar (AUDIT-1.2B-FINAL-006): check new events on halt days
                exp_ids = (
                    ",".join(
                        str(e.get("event_id", "")) for e in interval_events if e.get("event_id")
                    )
                    or None
                )
                if stored_ids_norm != exp_ids:
                    return i
                has_ex_event = len(interval_events) > 0
                was_missing_ex = (
                    str(e_row.get("adjustment_status", ""))
                    == PriceAdjustmentStatus.MISSING_EX_DATE_PRICE.value
                )
                if has_ex_event != was_missing_ex:
                    return i

        if np.isfinite(raw_c) and raw_c > 0.0:
            prev_valid_date = d_cur

    return None


def compute_incremental_adjusted_and_total_return(
    existing_derived: pd.DataFrame,
    all_daily_prices: pd.DataFrame,
    corporate_actions: pd.DataFrame | None = None,
    *,
    base_index: float = DEFAULT_TRI_BASE,
    as_of: datetime | None = None,
    research_markets: Sequence[str] = DEFAULT_RESEARCH_MARKETS,
    require_eligibility_metadata: bool = False,
    coverage_assessments: Mapping[str, CoverageAssessment] | None = None,
) -> pd.DataFrame:
    """Incrementally extend an existing derived series with authoritative invalidation.

    Fixes AUDIT-1.2B-005: detects earliest affected date per symbol across historical
    price corrections, missing interval backfills, out-of-order earlier arrivals,
    corporate action revisions, same-revision higher-authority provider overrides,
    and coverage changes. Recomputes from the preceding valid checkpoint (or falls back
    to full symbol recomputation whenever preceding state is unavailable/unclean),
    guaranteeing bit-for-bit parity with ``compute_adjusted_and_total_return_series()``.
    """
    if existing_derived.empty:
        return compute_adjusted_and_total_return_series(
            all_daily_prices,
            corporate_actions,
            base_index=base_index,
            as_of=as_of,
            research_markets=research_markets,
            require_eligibility_metadata=require_eligibility_metadata,
            coverage_assessments=coverage_assessments,
        )

    work_prices = _filter_research_eligible_prices(
        all_daily_prices,
        research_markets=research_markets,
        require_eligibility_metadata=require_eligibility_metadata,
    )
    if work_prices.empty:
        return pd.DataFrame(columns=list(DERIVED_PRICE_COLUMNS))

    if as_of is not None:
        cutoff = ensure_taipei_datetime(as_of, "as_of")
        cutoff_date = cutoff.date()
        work_prices = work_prices[
            work_prices["date"].map(lambda d: _to_date(d) <= cutoff_date)
        ].copy()
        if "available_at" in work_prices.columns and not work_prices.empty:
            work_prices = work_prices[
                work_prices["available_at"].map(
                    lambda ts: (
                        ts is not None
                        and not pd.isna(ts)
                        and ensure_taipei_datetime(
                            ts.to_pydatetime() if isinstance(ts, pd.Timestamp) else ts,
                            "available_at",
                        )
                        <= cutoff
                    )
                )
            ].copy()

    events_by_sym: dict[str, list[dict[str, Any]]] = {}
    if corporate_actions is not None and not corporate_actions.empty:
        deduped_ca = deduplicate_corporate_actions(corporate_actions, as_of=as_of)
        for rec in deduped_ca.to_dict(orient="records"):
            events_by_sym.setdefault(str(rec["symbol"]).strip(), []).append(rec)

    existing_by_sym: dict[str, pd.DataFrame] = {
        str(sym).strip(): grp.sort_values("date", kind="mergesort").reset_index(drop=True)
        for sym, grp in existing_derived.groupby("symbol", sort=False)
    }

    frames: list[pd.DataFrame] = []
    for sym, grp in work_prices.groupby("symbol", sort=True):
        sym_str = str(sym).strip()
        sym_events = events_by_sym.get(sym_str, [])
        cov_assess = coverage_assessments.get(sym_str) if coverage_assessments is not None else None
        prev_df = existing_by_sym.get(sym_str)

        if prev_df is None or prev_df.empty:
            rows = _compute_symbol_series(
                grp, sym_events, base_index=base_index, coverage_assessment=cov_assess
            )
            if rows:
                frames.append(pd.DataFrame(rows, columns=list(DERIVED_PRICE_COLUMNS)))
            continue

        earliest_dirty = _find_earliest_dirty_index(
            prev_df, grp, sym_events, cov_assess, base_index=base_index
        )

        # Prefix of prev_df that remains 100% valid
        clean_prefix = prev_df if earliest_dirty is None else prev_df.iloc[:earliest_dirty].copy()

        # If dirty at index 0 or clean_prefix has no valid bar, full symbol recomputation
        if clean_prefix.empty:
            rows = _compute_symbol_series(
                grp, sym_events, base_index=base_index, coverage_assessment=cov_assess
            )
            if rows:
                frames.append(pd.DataFrame(rows, columns=list(DERIVED_PRICE_COLUMNS)))
            continue

        last_clean_date = _to_date(clean_prefix["date"].iloc[-1])
        tail_prices = grp[grp["date"].map(lambda d, cut=last_clean_date: _to_date(d) > cut)].copy()
        if tail_prices.empty:
            frames.append(clean_prefix)
            continue

        # Scan ALL rows of clean_prefix for broken status (fixes AUDIT-1.2B-005 halt bug)
        broken_rows = clean_prefix[
            clean_prefix["adjustment_status"].astype(str).isin(_BROKEN_STATUSES)
        ]
        broken_status = (
            str(broken_rows["adjustment_status"].iloc[0]) if not broken_rows.empty else None
        )

        valid_close_rows = clean_prefix[
            clean_prefix["raw_close"].notna() & (clean_prefix["raw_close"] > 0)
        ]
        if valid_close_rows.empty:
            init_state = None
        else:
            last_valid = valid_close_rows.iloc[-1]
            # If series is not broken yet last_valid has NaN TRI, fall back safely to full recompute
            if broken_status is None and pd.isna(last_valid["total_return_index"]):
                rows = _compute_symbol_series(
                    grp, sym_events, base_index=base_index, coverage_assessment=cov_assess
                )
                if rows:
                    frames.append(pd.DataFrame(rows, columns=list(DERIVED_PRICE_COLUMNS)))
                continue
            init_state = {
                "prev_valid_date": _to_date(last_valid["date"]),
                "prev_valid_close": float(last_valid["raw_close"]),
                "cum_share_factor": (
                    float(last_valid["cum_share_factor"])
                    if pd.notna(last_valid["cum_share_factor"])
                    else 1.0
                ),
                "prev_tri": (
                    float(last_valid["total_return_index"])
                    if pd.notna(last_valid["total_return_index"])
                    else None
                ),
                "series_broken_status": broken_status,
            }

        tail_rows = _compute_symbol_series(
            tail_prices,
            sym_events,
            base_index=base_index,
            initial_state=init_state,
            coverage_assessment=cov_assess,
        )
        if tail_rows:
            frames.append(
                pd.concat(
                    [clean_prefix, pd.DataFrame(tail_rows, columns=list(DERIVED_PRICE_COLUMNS))],
                    ignore_index=True,
                )
            )
        else:
            frames.append(clean_prefix)

    if not frames:
        return pd.DataFrame(columns=list(DERIVED_PRICE_COLUMNS))
    out = pd.concat(frames, ignore_index=True)
    return out.sort_values(by=["date", "symbol"], kind="mergesort").reset_index(drop=True)


def _is_bar_suspended(row: pd.Series) -> bool:
    """Return True if a price bar explicitly indicates trading suspension / halt."""
    if bool(row.get("is_halted", False)):
        return True
    status = str(row.get("trading_status", "") or "").strip().upper()
    return status == "SUSPENDED"


def compute_open_to_open_holding_return(
    daily_prices: pd.DataFrame,
    corporate_actions: pd.DataFrame | None,
    *,
    symbol: str,
    entry_date: date,
    exit_date: date,
    as_of: datetime | None = None,
    research_markets: Sequence[str] = DEFAULT_RESEARCH_MARKETS,
    require_eligibility_metadata: bool = False,
    coverage_assessment: CoverageAssessment | None = None,
) -> HoldingPeriodReturnResult:
    """Compute exact gross open-to-open holding-period return over ``(entry_date, exit_date]``.

    Authoritative implementation for AUDIT-1.2B-004 (strictly isolated from ``MarketDataView``
    so future research labels never contaminate point-in-time factor inputs):
    - Entry at ``entry_date`` market open (post-ex): excludes any dividend on ``entry_date``
      and does NOT re-apply any split on ``entry_date`` (open price is already post-split).
    - Exit at ``exit_date`` market open (cum-ex): retains dividend entitlement and share
      conversions for all corporate actions in ``(entry_date, exit_date]``.
    - Intermediate cash dividends on trading days ``entry_date < d < exit_date`` are
      reinvested gross at each intermediate ex-date close ``P_d``; during multi-day
      suspensions without valid close prices, cash accumulates uninvested without
      fabricating intermediate reinvestment prices and events compose chronologically.
    - Completely window-independent: widening or narrowing ``daily_prices`` outside
      ``[entry_date, exit_date]`` produces bit-for-bit identical results.
    """
    if exit_date < entry_date:
        raise ValueError(f"exit_date ({exit_date}) must be >= entry_date ({entry_date})")

    sym = str(symbol).strip()
    cutoff = ensure_taipei_datetime(as_of, "as_of") if as_of is not None else None
    work_prices = _filter_research_eligible_prices(
        daily_prices,
        research_markets=research_markets,
        require_eligibility_metadata=require_eligibility_metadata,
    )
    if not work_prices.empty:
        work_prices = work_prices[work_prices["symbol"].astype(str).str.strip() == sym].copy()

    # Enforce PIT cutoff consistently on daily_prices as well as corporate_actions (FINAL-002)
    if cutoff is not None and not work_prices.empty:
        cutoff_day = cutoff.date()
        work_prices = work_prices[
            work_prices["date"].map(lambda d, cut=cutoff_day: _to_date(d) <= cut)
        ].copy()
        if "available_at" in work_prices.columns and not work_prices.empty:
            avail_ts = pd.to_datetime(work_prices["available_at"], utc=True)
            cutoff_utc = pd.Timestamp(cutoff).tz_convert("UTC")
            work_prices = work_prices[avail_ts.notna() & (avail_ts <= cutoff_utc)].copy()

    bars_by_date: dict[date, pd.Series] = {}
    if not work_prices.empty:
        work_prices = work_prices.sort_values("date", kind="mergesort")
        for _, r in work_prices.iterrows():
            bars_by_date[_to_date(r["date"])] = r

    entry_bar = bars_by_date.get(entry_date)
    if entry_bar is None:
        return HoldingPeriodReturnResult(
            symbol=sym,
            entry_date=entry_date,
            exit_date=exit_date,
            entry_open=float("nan"),
            exit_open=float("nan"),
            gross_return=float("nan"),
            net_return=float("nan"),
            status=HoldingPeriodReturnStatus.MISSING_ENTRY_PRICE.value,
            is_valid=False,
            notes="entry_date bar missing or excluded from research scope",
        )

    entry_open = float(entry_bar["open"]) if pd.notna(entry_bar.get("open")) else float("nan")
    if _is_bar_suspended(entry_bar):
        return HoldingPeriodReturnResult(
            symbol=sym,
            entry_date=entry_date,
            exit_date=exit_date,
            entry_open=entry_open,
            exit_open=float("nan"),
            gross_return=float("nan"),
            net_return=float("nan"),
            status=HoldingPeriodReturnStatus.SUSPENDED_ENTRY.value,
            is_valid=False,
            notes="cannot enter during trading suspension",
        )
    if not np.isfinite(entry_open) or entry_open <= 0.0:
        return HoldingPeriodReturnResult(
            symbol=sym,
            entry_date=entry_date,
            exit_date=exit_date,
            entry_open=entry_open,
            exit_open=float("nan"),
            gross_return=float("nan"),
            net_return=float("nan"),
            status=HoldingPeriodReturnStatus.MISSING_ENTRY_PRICE.value,
            is_valid=False,
            notes="entry_date open price missing or non-positive",
        )

    # Zero-length holding period (entry_date == exit_date): no events in empty (d, d]
    if entry_date == exit_date:
        return HoldingPeriodReturnResult(
            symbol=sym,
            entry_date=entry_date,
            exit_date=exit_date,
            entry_open=entry_open,
            exit_open=entry_open,
            gross_return=1.0,
            net_return=0.0,
            status=HoldingPeriodReturnStatus.VALID.value,
            is_valid=True,
            applied_event_ids=(),
            notes="zero_length_holding_period",
        )

    exit_bar = bars_by_date.get(exit_date)
    if exit_bar is None:
        return HoldingPeriodReturnResult(
            symbol=sym,
            entry_date=entry_date,
            exit_date=exit_date,
            entry_open=entry_open,
            exit_open=float("nan"),
            gross_return=float("nan"),
            net_return=float("nan"),
            status=HoldingPeriodReturnStatus.MISSING_EXIT_PRICE.value,
            is_valid=False,
            notes="exit_date bar missing or excluded from research scope",
        )

    exit_open = float(exit_bar["open"]) if pd.notna(exit_bar.get("open")) else float("nan")
    if _is_bar_suspended(exit_bar):
        return HoldingPeriodReturnResult(
            symbol=sym,
            entry_date=entry_date,
            exit_date=exit_date,
            entry_open=entry_open,
            exit_open=exit_open,
            gross_return=float("nan"),
            net_return=float("nan"),
            status=HoldingPeriodReturnStatus.SUSPENDED_EXIT.value,
            is_valid=False,
            notes="cannot exit during trading suspension",
        )
    if not np.isfinite(exit_open) or exit_open <= 0.0:
        return HoldingPeriodReturnResult(
            symbol=sym,
            entry_date=entry_date,
            exit_date=exit_date,
            entry_open=entry_open,
            exit_open=exit_open,
            gross_return=float("nan"),
            net_return=float("nan"),
            status=HoldingPeriodReturnStatus.MISSING_EXIT_PRICE.value,
            is_valid=False,
            notes="exit_date open price missing or non-positive",
        )

    # Verify complete corporate action coverage across (entry_date, exit_date] (FINAL-003)
    if coverage_assessment is not None and not coverage_assessment.covers_interval(
        entry_date, exit_date
    ):
        return HoldingPeriodReturnResult(
            symbol=sym,
            entry_date=entry_date,
            exit_date=exit_date,
            entry_open=entry_open,
            exit_open=exit_open,
            gross_return=float("nan"),
            net_return=float("nan"),
            status=HoldingPeriodReturnStatus.UNVERIFIED_CORPORATE_ACTIONS.value,
            is_valid=False,
            notes=f"incomplete corporate_actions coverage: {coverage_assessment.status.value}",
        )

    # Deduplicate corporate actions strictly respecting as_of (and always excluding NaT)
    prepared_events: list[tuple[date, dict[str, Any]]] = []
    if corporate_actions is not None and not corporate_actions.empty:
        deduped = deduplicate_corporate_actions(corporate_actions, as_of=as_of)
        if not deduped.empty:
            sym_ca = deduped[deduped["symbol"].astype(str).str.strip() == sym]
            for ev in sym_ca.to_dict(orient="records"):
                raw_d = ev.get("ex_date") or ev.get("effective_date")
                if raw_d is None or pd.isna(raw_d):
                    continue
                ev_d = _to_date(raw_d)
                if entry_date < ev_d <= exit_date:
                    prepared_events.append((ev_d, ev))

    # Start with 1.0 unit of capital invested at entry_open on entry_date (post-ex)
    shares = 1.0 / entry_open
    prev_anchor = entry_date
    applied_ids: list[str] = []

    # Process intermediate trading sessions strictly inside (entry_date, exit_date)
    intermediate_dates = sorted(d for d in bars_by_date if entry_date < d < exit_date)
    for d_mid in intermediate_dates:
        mid_bar = bars_by_date[d_mid]
        mid_close = float(mid_bar["close"]) if pd.notna(mid_bar.get("close")) else float("nan")
        if _is_bar_suspended(mid_bar) or not np.isfinite(mid_close) or mid_close <= 0.0:
            # Suspended / missing close: do NOT advance anchor or fabricate reinvestment price
            continue

        mid_events = [ev for ev_d, ev in prepared_events if prev_anchor < ev_d <= d_mid]
        if mid_events:
            sf, cash_per_share, ev_status, ev_ids = compose_chronological_events(mid_events)
            applied_ids.extend(ev_ids)
            if ev_status != PriceAdjustmentStatus.VALID.value:
                hp_status = (
                    HoldingPeriodReturnStatus.INVALID_EVENT.value
                    if ev_status == PriceAdjustmentStatus.INVALID_EVENT.value
                    else HoldingPeriodReturnStatus.UNSUPPORTED_CORPORATE_ACTION.value
                )
                return HoldingPeriodReturnResult(
                    symbol=sym,
                    entry_date=entry_date,
                    exit_date=exit_date,
                    entry_open=entry_open,
                    exit_open=exit_open,
                    gross_return=float("nan"),
                    net_return=float("nan"),
                    status=hp_status,
                    is_valid=False,
                    applied_event_ids=tuple(applied_ids),
                    notes=f"discontinuity on intermediate date {d_mid.isoformat()}",
                )
            cash_received = shares * cash_per_share
            shares = shares * sf + cash_received / mid_close
        prev_anchor = d_mid

    # Final leg: compose remaining events in (prev_anchor, exit_date] and exit at exit_open
    exit_events = [ev for ev_d, ev in prepared_events if prev_anchor < ev_d <= exit_date]
    sf_exit, cash_exit, ev_status_exit, ev_ids_exit = compose_chronological_events(exit_events)
    applied_ids.extend(ev_ids_exit)
    if ev_status_exit != PriceAdjustmentStatus.VALID.value:
        hp_status = (
            HoldingPeriodReturnStatus.INVALID_EVENT.value
            if ev_status_exit == PriceAdjustmentStatus.INVALID_EVENT.value
            else HoldingPeriodReturnStatus.UNSUPPORTED_CORPORATE_ACTION.value
        )
        return HoldingPeriodReturnResult(
            symbol=sym,
            entry_date=entry_date,
            exit_date=exit_date,
            entry_open=entry_open,
            exit_open=exit_open,
            gross_return=float("nan"),
            net_return=float("nan"),
            status=hp_status,
            is_valid=False,
            applied_event_ids=tuple(applied_ids),
            notes=f"discontinuity on exit leg through {exit_date.isoformat()}",
        )

    gross_ret = shares * (exit_open * sf_exit + cash_exit)
    return HoldingPeriodReturnResult(
        symbol=sym,
        entry_date=entry_date,
        exit_date=exit_date,
        entry_open=entry_open,
        exit_open=exit_open,
        gross_return=gross_ret,
        net_return=gross_ret - 1.0,
        status=HoldingPeriodReturnStatus.VALID.value,
        is_valid=True,
        applied_event_ids=tuple(applied_ids),
    )
