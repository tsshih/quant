"""Forward open-to-open holding-period return labels for EXP001.

Strictly separated from factor input views (``MarketDataView``). Computes exact
open-to-open holding-period returns from T+1 open to T+1+h open via the verified
production function ``compute_open_to_open_holding_return()``.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from datetime import date, datetime
from enum import StrEnum

import numpy as np
import pandas as pd

from twquant.data.adjustments import compute_open_to_open_holding_return
from twquant.data.calendar import TaiwanTradingCalendar
from twquant.data.coverage import (
    FULL_CORPORATE_ACTION_CAPABILITIES,
    CoverageRecord,
    evaluate_symbol_coverage,
)
from twquant.data.schemas import DEFAULT_RESEARCH_MARKETS, DatasetName
from twquant.data.storage import ParquetDuckDBStorage, StorageTier
from twquant.domain import ensure_taipei_datetime


class LabelExclusionReason(StrEnum):
    """Explicit exclusion codes for forward holding-period labels."""

    CALENDAR_BOUNDARY_ENTRY = "CALENDAR_BOUNDARY_ENTRY"
    CALENDAR_BOUNDARY_EXIT = "CALENDAR_BOUNDARY_EXIT"
    BEFORE_EVALUATION_CUTOFF = "BEFORE_EVALUATION_CUTOFF"


def compute_forward_return_labels(
    daily_prices: pd.DataFrame,
    corporate_actions: pd.DataFrame | None,
    calendar: TaiwanTradingCalendar,
    decision_symbol_pairs: Sequence[tuple[date, str]],
    *,
    horizons: Sequence[int] = (1, 5, 10, 20),
    evaluation_as_of: datetime | None = None,
    research_markets: Sequence[str] = DEFAULT_RESEARCH_MARKETS,
    strict_research_scope: bool = True,
    coverage_records: Sequence[CoverageRecord] | None = None,
    has_coverage_metadata: bool = False,
    benchmark_symbol: str | None = None,
    benchmark_dates: Sequence[date] | None = None,
) -> pd.DataFrame:
    """Compute open-to-open forward holding-period returns for ``(T+1 open -> T+1+h open)``.

    Uses ``compute_open_to_open_holding_return()`` exclusively (never naive ``tr_open``
    ratios and never shifting execution dates when entry/exit bars are missing).
    """
    eval_cutoff = (
        ensure_taipei_datetime(evaluation_as_of, "evaluation_as_of")
        if evaluation_as_of is not None
        else None
    )

    # Pre-split and date-sort price & action frames by symbol so each call to
    # compute_open_to_open_holding_return() receives only the exact [entry_date, exit_date]
    # window (mathematically identical due to window-independence, ~20x faster).
    px_by_sym: dict[str, tuple[list[date], pd.DataFrame]] = {}
    if not daily_prices.empty:
        sym_series = daily_prices["symbol"].astype(str).str.strip()
        for sym, grp in daily_prices.groupby(sym_series, sort=False):
            g_sorted = grp.sort_values("date", kind="mergesort").reset_index(drop=True)
            d_list = [
                d.date() if isinstance(d, datetime | pd.Timestamp) else d
                for d in g_sorted["date"].tolist()
            ]
            px_by_sym[str(sym)] = (d_list, g_sorted)

    ca_by_sym: dict[str, tuple[list[date], pd.DataFrame]] = {}
    if corporate_actions is not None and not corporate_actions.empty:
        ca_sym_series = corporate_actions["symbol"].astype(str).str.strip()
        for sym, grp in corporate_actions.groupby(ca_sym_series, sort=False):
            ex_col = "ex_date" if "ex_date" in grp.columns else "effective_date"
            g_ca = grp.copy()
            g_ca["_anchor_d"] = g_ca[ex_col].map(
                lambda x: x.date() if isinstance(x, datetime | pd.Timestamp) else x
            )
            g_ca = g_ca.sort_values("_anchor_d", kind="mergesort").reset_index(drop=True)
            ca_dates = g_ca["_anchor_d"].tolist()
            ca_by_sym[str(sym)] = (ca_dates, g_ca.drop(columns=["_anchor_d"]))

    # Assemble unique (decision_date, symbol, is_benchmark) evaluation targets
    targets: list[tuple[date, str, bool]] = []
    seen: set[tuple[date, str, bool]] = set()
    for d, sym in decision_symbol_pairs:
        key = (d, str(sym).strip(), False)
        if key not in seen:
            seen.add(key)
            targets.append(key)

    if benchmark_symbol:
        bm_sym = str(benchmark_symbol).strip()
        bm_dates = (
            list(benchmark_dates)
            if benchmark_dates is not None
            else sorted({d for d, _ in decision_symbol_pairs})
        )
        for d in bm_dates:
            key = (d, bm_sym, True)
            if key not in seen:
                seen.add(key)
                targets.append(key)

    targets.sort(key=lambda item: (item[0], item[2], item[1]))

    empty_px = daily_prices.iloc[0:0].copy()
    empty_ca = corporate_actions.iloc[0:0].copy() if corporate_actions is not None else None

    rows: list[dict[str, object]] = []
    for decision_date, sym, is_benchmark in targets:
        signal_as_of = calendar.market_close(decision_date)
        try:
            entry_date = calendar.shift_trading_days(decision_date, 1)
        except ValueError:
            entry_date = None

        sym_px_entry = px_by_sym.get(sym)
        sym_ca_entry = ca_by_sym.get(sym)

        for horizon in horizons:
            h = int(horizon)
            base_row: dict[str, object] = {
                "date": decision_date,
                "signal_as_of": signal_as_of,
                "symbol": sym,
                "is_benchmark": is_benchmark,
                "horizon": h,
                "entry_date": entry_date,
                "exit_date": None,
                "label_available_at": None,
                "entry_open": np.nan,
                "exit_open": np.nan,
                "gross_return": np.nan,
                "forward_return": np.nan,
                "is_valid": False,
                "exclusion_reason": None,
                "applied_event_ids": None,
            }
            if entry_date is None:
                base_row["exclusion_reason"] = LabelExclusionReason.CALENDAR_BOUNDARY_ENTRY.value
                rows.append(base_row)
                continue

            try:
                exit_date = calendar.shift_trading_days(entry_date, h)
            except ValueError:
                base_row["exclusion_reason"] = LabelExclusionReason.CALENDAR_BOUNDARY_EXIT.value
                rows.append(base_row)
                continue

            base_row["exit_date"] = exit_date
            exit_avail = calendar.market_close(exit_date)
            base_row["label_available_at"] = exit_avail

            # Label evaluation cutoff: never use information after evaluation_as_of
            # nor after the documented exit_date market close availability timestamp.
            if eval_cutoff is not None and eval_cutoff < exit_avail:
                label_as_of = eval_cutoff
            else:
                label_as_of = exit_avail

            cov_assess = None
            if has_coverage_metadata:
                cov_assess = evaluate_symbol_coverage(
                    coverage_records,
                    dataset=DatasetName.CORPORATE_ACTIONS.value,
                    symbol=sym,
                    required_start=entry_date,
                    required_end=exit_date,
                    required_capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
                    has_legacy_rows_without_metadata=False,
                )

            if sym_px_entry is None:
                win_px = empty_px
            else:
                d_list, g_sorted = sym_px_entry
                lo = bisect_left(d_list, entry_date)
                hi = bisect_right(d_list, exit_date)
                win_px = g_sorted.iloc[lo:hi]

            if sym_ca_entry is None:
                win_ca = empty_ca
            else:
                ca_dates, ca_sorted = sym_ca_entry
                ca_lo = bisect_right(ca_dates, entry_date)
                ca_hi = bisect_right(ca_dates, exit_date)
                win_ca = ca_sorted.iloc[ca_lo:ca_hi] if ca_lo < ca_hi else empty_ca

            res = compute_open_to_open_holding_return(
                win_px,
                win_ca,
                symbol=sym,
                entry_date=entry_date,
                exit_date=exit_date,
                as_of=label_as_of,
                research_markets=research_markets,
                require_eligibility_metadata=strict_research_scope,
                coverage_assessment=cov_assess,
            )
            base_row["entry_open"] = res.entry_open if res.entry_open is not None else np.nan
            base_row["exit_open"] = res.exit_open if res.exit_open is not None else np.nan
            base_row["gross_return"] = res.gross_return if res.gross_return is not None else np.nan
            base_row["forward_return"] = res.net_return if res.net_return is not None else np.nan
            base_row["is_valid"] = bool(res.is_valid)
            base_row["exclusion_reason"] = None if res.is_valid else str(res.status)
            base_row["applied_event_ids"] = (
                ",".join(res.applied_event_ids) if res.applied_event_ids else None
            )
            rows.append(base_row)

    cols = [
        "date",
        "signal_as_of",
        "symbol",
        "is_benchmark",
        "horizon",
        "entry_date",
        "exit_date",
        "label_available_at",
        "entry_open",
        "exit_open",
        "gross_return",
        "forward_return",
        "is_valid",
        "exclusion_reason",
        "applied_event_ids",
    ]
    if not rows:
        return pd.DataFrame(columns=cols)
    return (
        pd.DataFrame(rows, columns=cols)
        .sort_values(["date", "is_benchmark", "horizon", "symbol"], kind="mergesort")
        .reset_index(drop=True)
    )


def load_and_compute_forward_labels(
    storage: ParquetDuckDBStorage,
    calendar: TaiwanTradingCalendar,
    decision_symbol_pairs: Sequence[tuple[date, str]],
    *,
    horizons: Sequence[int] = (1, 5, 10, 20),
    evaluation_as_of: datetime | None = None,
    research_markets: Sequence[str] = DEFAULT_RESEARCH_MARKETS,
    strict_research_scope: bool = True,
    benchmark_symbol: str | None = None,
    benchmark_dates: Sequence[date] | None = None,
) -> pd.DataFrame:
    """Load processed prices/actions/coverage from ``storage`` and compute forward labels."""
    daily_prices = storage.read(DatasetName.DAILY_PRICES.value, tier=StorageTier.PROCESSED)
    corporate_actions = (
        storage.read(DatasetName.CORPORATE_ACTIONS.value, tier=StorageTier.PROCESSED)
        if storage.list_versions(DatasetName.CORPORATE_ACTIONS.value, tier=StorageTier.PROCESSED)
        else None
    )
    cov_records = storage.read_coverage(
        DatasetName.CORPORATE_ACTIONS.value, tier=StorageTier.PROCESSED
    )
    has_cov = cov_records is not None or corporate_actions is None
    return compute_forward_return_labels(
        daily_prices,
        corporate_actions,
        calendar,
        decision_symbol_pairs,
        horizons=horizons,
        evaluation_as_of=evaluation_as_of,
        research_markets=research_markets,
        strict_research_scope=strict_research_scope,
        coverage_records=cov_records,
        has_coverage_metadata=has_cov,
        benchmark_symbol=benchmark_symbol,
        benchmark_dates=benchmark_dates,
    )
