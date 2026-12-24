"""Point-in-time momentum factor calculation for EXP001.

Strictly consumes ``PointInTimeDataLoader.view(as_of, lookback_days=...)`` so
factor calculations can NEVER access future observations or forward labels.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum

import numpy as np
import pandas as pd

from twquant.data.adjustments import PriceAdjustmentStatus, compute_tri_window_return
from twquant.data.calendar import TaiwanTradingCalendar
from twquant.data.coverage import (
    FULL_CORPORATE_ACTION_CAPABILITIES,
    CoverageAssessment,
    CoverageRecord,
    evaluate_symbol_coverage,
)
from twquant.data.loader import PointInTimeDataLoader
from twquant.data.schemas import DEFAULT_RESEARCH_MARKETS
from twquant.domain import MarketDataView


class FactorExclusionReason(StrEnum):
    """Explicit exclusion codes for non-computable momentum observations."""

    EXCLUDED_NON_COMMON_STOCK = "EXCLUDED_NON_COMMON_STOCK"
    OUT_OF_RESEARCH_MARKET = "OUT_OF_RESEARCH_MARKET"
    INSUFFICIENT_LOOKBACK = "INSUFFICIENT_LOOKBACK"
    INSUFFICIENT_LISTING_HISTORY = "INSUFFICIENT_LISTING_HISTORY"
    SUSPENDED_AT_ENDPOINT = "SUSPENDED_AT_ENDPOINT"
    SUSPENDED_AT_START_ENDPOINT = "SUSPENDED_AT_START_ENDPOINT"
    SUSPENDED_INSIDE_WINDOW = "SUSPENDED_INSIDE_WINDOW"
    MISSING_ENDPOINT_DATA = "MISSING_ENDPOINT_DATA"
    MISSING_START_ENDPOINT_DATA = "MISSING_START_ENDPOINT_DATA"
    MISSING_INTERNAL_SESSION = "MISSING_INTERNAL_SESSION"
    UNVERIFIED_CORPORATE_ACTIONS = "UNVERIFIED_CORPORATE_ACTIONS"
    UNSUPPORTED_CORPORATE_ACTION = "UNSUPPORTED_CORPORATE_ACTION"
    CROSS_SEGMENT_DISCONTINUITY = "CROSS_SEGMENT_DISCONTINUITY"
    INVALID_CORPORATE_ACTION = "INVALID_CORPORATE_ACTION"
    INVALID_ADJUSTMENT_STATUS = "INVALID_ADJUSTMENT_STATUS"
    TOTAL_RETURN_DATASET_MISSING = "TOTAL_RETURN_DATASET_MISSING"


@dataclass(frozen=True)
class MomentumFactorResult:
    """Output bundle from point-in-time momentum factor generation."""

    factors_df: pd.DataFrame
    universe_exclusions_df: pd.DataFrame
    daily_universe_counts_df: pd.DataFrame


def factor_column_name(window: int) -> str:
    """Return canonical momentum factor name (e.g., ``MOM_20``)."""
    return f"MOM_{window}"


def _to_date(val: object) -> date:
    if isinstance(val, datetime | pd.Timestamp):
        return val.date()
    if isinstance(val, date):
        return val
    return pd.Timestamp(val).date()


def _is_confirmed_suspension_row(row: Mapping[str, object]) -> bool:
    if bool(row.get("is_halted", False)):
        return True
    status = str(row.get("trading_status", "") or "").strip().upper()
    return status == "SUSPENDED"


def compute_momentum_from_view(
    view: MarketDataView,
    calendar: TaiwanTradingCalendar,
    *,
    windows: Sequence[int] = (20, 60, 120),
    security_types: Sequence[str] = ("common_stock",),
    research_markets: Sequence[str] = DEFAULT_RESEARCH_MARKETS,
    coverage_records: Sequence[CoverageRecord] | None = None,
    has_coverage_metadata: bool = False,
    allow_verified_suspension_inside_window: bool = True,
) -> tuple[list[dict[str, object]], list[dict[str, object]], dict[str, object]]:
    """Compute PIT momentum factors for a single decision timestamp strictly from ``view``.

    Never reads outside ``view`` (no storage/provider I/O, no future labels).
    """
    decision_date = calendar.latest_available_trading_day(view.as_of)
    if decision_date is None:
        raise ValueError(
            f"No available trading session at or before as_of={view.as_of.isoformat()}"
        )

    allowed_types = {str(t).strip().lower() for t in security_types}
    allowed_markets = {str(m).strip().upper() for m in research_markets}

    sec_master = view.security_master
    if sec_master is None or sec_master.empty:
        return (
            [],
            [],
            {
                "date": decision_date,
                "as_of": view.as_of,
                "total_active_securities": 0,
                "eligible_common_stocks": 0,
                "excluded_non_common_stocks": 0,
            },
        )

    active_common: list[dict[str, object]] = []
    universe_exclusions: list[dict[str, object]] = []

    for row in sec_master.to_dict(orient="records"):
        sym = str(row["symbol"]).strip()
        sec_type = str(row.get("security_type") or "").strip().lower()
        mkt = str(row.get("market") or "").strip().upper()
        raw_list = row.get("listing_date")
        listing_d = None if (raw_list is None or pd.isna(raw_list)) else _to_date(raw_list)

        if mkt not in allowed_markets:
            universe_exclusions.append(
                {
                    "date": decision_date,
                    "symbol": sym,
                    "security_type": sec_type,
                    "market": mkt,
                    "exclusion_reason": FactorExclusionReason.OUT_OF_RESEARCH_MARKET.value,
                }
            )
            continue
        if sec_type not in allowed_types:
            universe_exclusions.append(
                {
                    "date": decision_date,
                    "symbol": sym,
                    "security_type": sec_type,
                    "market": mkt,
                    "exclusion_reason": FactorExclusionReason.EXCLUDED_NON_COMMON_STOCK.value,
                }
            )
            continue
        active_common.append(
            {
                "symbol": sym,
                "security_type": sec_type,
                "market": mkt,
                "listing_date": listing_d,
            }
        )

    active_common.sort(key=lambda item: str(item["symbol"]))

    # Index view.prices and view.total_return_prices by (symbol, date)
    prices_by_sym: dict[str, dict[date, dict[str, object]]] = {}
    if not view.prices.empty:
        for rec in view.prices.to_dict(orient="records"):
            sym = str(rec["symbol"]).strip()
            d = _to_date(rec["date"])
            prices_by_sym.setdefault(sym, {})[d] = rec

    tr_df = view.total_return_prices
    tr_by_sym: dict[str, dict[date, dict[str, object]]] = {}
    if tr_df is not None and not tr_df.empty:
        for rec in tr_df.to_dict(orient="records"):
            sym = str(rec["symbol"]).strip()
            d = _to_date(rec["date"])
            tr_by_sym.setdefault(sym, {})[d] = rec

    factor_rows: list[dict[str, object]] = []

    for meta in active_common:
        sym = str(meta["symbol"])
        mkt = str(meta["market"])
        sec_type = str(meta["security_type"])
        listing_d: date | None = meta["listing_date"]  # type: ignore[assignment]
        sym_tr = tr_by_sym.get(sym, {})
        sym_px = prices_by_sym.get(sym, {})

        for window in windows:
            fname = factor_column_name(window)
            base_row: dict[str, object] = {
                "date": decision_date,
                "as_of": view.as_of,
                "symbol": sym,
                "factor_name": fname,
                "window": int(window),
                "start_date": None,
                "tri_start": np.nan,
                "tri_end": np.nan,
                "value": np.nan,
                "is_valid": False,
                "exclusion_reason": None,
                "had_verified_suspension": False,
                "market": mkt,
                "security_type": sec_type,
            }

            if tr_df is None:
                base_row["exclusion_reason"] = (
                    FactorExclusionReason.TOTAL_RETURN_DATASET_MISSING.value
                )
                factor_rows.append(base_row)
                continue

            # 1. Resolve exact N-trading-session start date (requires N+1 sessions: t-N .. t)
            try:
                t_start = calendar.shift_trading_days(decision_date, -int(window))
            except ValueError:
                base_row["exclusion_reason"] = FactorExclusionReason.INSUFFICIENT_LOOKBACK.value
                factor_rows.append(base_row)
                continue
            base_row["start_date"] = t_start

            # 2. Check end observation at decision_date
            end_tr = sym_tr.get(decision_date)
            end_px = sym_px.get(decision_date)
            if end_tr is None:
                if end_px is not None and _is_confirmed_suspension_row(end_px):
                    base_row["exclusion_reason"] = FactorExclusionReason.SUSPENDED_AT_ENDPOINT.value
                else:
                    base_row["exclusion_reason"] = FactorExclusionReason.MISSING_ENDPOINT_DATA.value
                factor_rows.append(base_row)
                continue

            end_status = str(end_tr.get("adjustment_status") or "").strip().upper()
            if end_status == PriceAdjustmentStatus.UNSUPPORTED_CORPORATE_ACTION.value:
                base_row["exclusion_reason"] = (
                    FactorExclusionReason.UNSUPPORTED_CORPORATE_ACTION.value
                )
                factor_rows.append(base_row)
                continue
            if end_status == PriceAdjustmentStatus.INVALID_EVENT.value:
                base_row["exclusion_reason"] = FactorExclusionReason.INVALID_CORPORATE_ACTION.value
                factor_rows.append(base_row)
                continue
            if end_status == PriceAdjustmentStatus.UNVERIFIED_CORPORATE_ACTIONS.value:
                base_row["exclusion_reason"] = (
                    FactorExclusionReason.UNVERIFIED_CORPORATE_ACTIONS.value
                )
                factor_rows.append(base_row)
                continue
            if end_status in {
                PriceAdjustmentStatus.MISSING_PRICE.value,
                PriceAdjustmentStatus.MISSING_EX_DATE_PRICE.value,
            }:
                if end_px is not None and _is_confirmed_suspension_row(end_px):
                    base_row["exclusion_reason"] = FactorExclusionReason.SUSPENDED_AT_ENDPOINT.value
                else:
                    base_row["exclusion_reason"] = FactorExclusionReason.MISSING_ENDPOINT_DATA.value
                factor_rows.append(base_row)
                continue

            # 3. Check start observation at t_start
            start_tr = sym_tr.get(t_start)
            start_px = sym_px.get(t_start)
            if start_tr is None:
                if listing_d is not None and t_start < listing_d:
                    base_row["exclusion_reason"] = (
                        FactorExclusionReason.INSUFFICIENT_LISTING_HISTORY.value
                    )
                elif start_px is not None and _is_confirmed_suspension_row(start_px):
                    base_row["exclusion_reason"] = (
                        FactorExclusionReason.SUSPENDED_AT_START_ENDPOINT.value
                    )
                else:
                    base_row["exclusion_reason"] = (
                        FactorExclusionReason.MISSING_START_ENDPOINT_DATA.value
                    )
                factor_rows.append(base_row)
                continue

            start_status = str(start_tr.get("adjustment_status") or "").strip().upper()
            if start_status == PriceAdjustmentStatus.UNSUPPORTED_CORPORATE_ACTION.value:
                base_row["exclusion_reason"] = (
                    FactorExclusionReason.UNSUPPORTED_CORPORATE_ACTION.value
                )
                factor_rows.append(base_row)
                continue
            if start_status == PriceAdjustmentStatus.INVALID_EVENT.value:
                base_row["exclusion_reason"] = FactorExclusionReason.INVALID_CORPORATE_ACTION.value
                factor_rows.append(base_row)
                continue
            if start_status == PriceAdjustmentStatus.UNVERIFIED_CORPORATE_ACTIONS.value:
                base_row["exclusion_reason"] = (
                    FactorExclusionReason.UNVERIFIED_CORPORATE_ACTIONS.value
                )
                factor_rows.append(base_row)
                continue
            if start_status in {
                PriceAdjustmentStatus.MISSING_PRICE.value,
                PriceAdjustmentStatus.MISSING_EX_DATE_PRICE.value,
            }:
                if start_px is not None and _is_confirmed_suspension_row(start_px):
                    base_row["exclusion_reason"] = (
                        FactorExclusionReason.SUSPENDED_AT_START_ENDPOINT.value
                    )
                else:
                    base_row["exclusion_reason"] = (
                        FactorExclusionReason.MISSING_START_ENDPOINT_DATA.value
                    )
                factor_rows.append(base_row)
                continue

            # 4. Validate corporate-action coverage across complete half-open (t_start, t]
            if has_coverage_metadata:
                assessment: CoverageAssessment = evaluate_symbol_coverage(
                    coverage_records,
                    dataset="corporate_actions",
                    symbol=sym,
                    required_start=t_start,
                    required_end=decision_date,
                    required_capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
                    has_legacy_rows_without_metadata=False,
                )
                if not assessment.covers_interval(t_start, decision_date):
                    base_row["exclusion_reason"] = (
                        FactorExclusionReason.UNVERIFIED_CORPORATE_ACTIONS.value
                    )
                    factor_rows.append(base_row)
                    continue

            # 5. Validate unbroken return continuity & distinguish verified suspensions vs
            # unknown missing market sessions across all exchange trading sessions in [t_start, t]
            session_window = calendar.trading_days(t_start, decision_date)
            if len(session_window) != int(window) + 1:
                base_row["exclusion_reason"] = FactorExclusionReason.INSUFFICIENT_LOOKBACK.value
                factor_rows.append(base_row)
                continue

            window_error: str | None = None
            had_verified_susp = False
            for inner_d in session_window[1:-1]:
                inner_tr = sym_tr.get(inner_d)
                inner_px = sym_px.get(inner_d)
                if inner_tr is None:
                    if inner_px is not None and _is_confirmed_suspension_row(inner_px):
                        had_verified_susp = True
                        if not allow_verified_suspension_inside_window:
                            window_error = FactorExclusionReason.SUSPENDED_INSIDE_WINDOW.value
                            break
                    else:
                        window_error = FactorExclusionReason.MISSING_INTERNAL_SESSION.value
                        break
                    continue

                inner_status = str(inner_tr.get("adjustment_status") or "").strip().upper()
                if inner_status == PriceAdjustmentStatus.UNSUPPORTED_CORPORATE_ACTION.value:
                    window_error = FactorExclusionReason.UNSUPPORTED_CORPORATE_ACTION.value
                    break
                if inner_status == PriceAdjustmentStatus.INVALID_EVENT.value:
                    window_error = FactorExclusionReason.INVALID_CORPORATE_ACTION.value
                    break
                if inner_status == PriceAdjustmentStatus.UNVERIFIED_CORPORATE_ACTIONS.value:
                    window_error = FactorExclusionReason.UNVERIFIED_CORPORATE_ACTIONS.value
                    break
                if inner_status in {
                    PriceAdjustmentStatus.MISSING_PRICE.value,
                    PriceAdjustmentStatus.MISSING_EX_DATE_PRICE.value,
                }:
                    if inner_px is not None and _is_confirmed_suspension_row(inner_px):
                        had_verified_susp = True
                        if not allow_verified_suspension_inside_window:
                            window_error = FactorExclusionReason.SUSPENDED_INSIDE_WINDOW.value
                            break
                    else:
                        window_error = FactorExclusionReason.MISSING_INTERNAL_SESSION.value
                        break
                elif inner_status != PriceAdjustmentStatus.VALID.value or not bool(
                    inner_tr.get("is_adjustment_valid", False)
                ):
                    window_error = FactorExclusionReason.INVALID_ADJUSTMENT_STATUS.value
                    break

            if window_error is not None:
                base_row["exclusion_reason"] = window_error
                factor_rows.append(base_row)
                continue

            # 6. Validate endpoint validity flags & finite positive TRI
            end_valid = (
                end_status == PriceAdjustmentStatus.VALID.value
                and bool(end_tr.get("is_adjustment_valid", False))
                and bool(end_tr.get("research_eligible", True))
                and str(end_tr.get("market") or "").strip().upper() in allowed_markets
            )
            start_valid = (
                start_status == PriceAdjustmentStatus.VALID.value
                and bool(start_tr.get("is_adjustment_valid", False))
                and bool(start_tr.get("research_eligible", True))
                and str(start_tr.get("market") or "").strip().upper() in allowed_markets
            )
            if not (end_valid and start_valid):
                base_row["exclusion_reason"] = FactorExclusionReason.INVALID_ADJUSTMENT_STATUS.value
                factor_rows.append(base_row)
                continue

            raw_tri_start = start_tr.get("total_return_index")
            raw_tri_end = end_tr.get("total_return_index")
            if raw_tri_start is None or raw_tri_end is None:
                base_row["exclusion_reason"] = FactorExclusionReason.INVALID_ADJUSTMENT_STATUS.value
                factor_rows.append(base_row)
                continue
            if "tri_segment_id" in start_tr or "tri_segment_id" in end_tr:
                val_ret, seg_ok, seg_err = compute_tri_window_return(
                    raw_tri_start,
                    raw_tri_end,
                    start_tr.get("tri_segment_id"),
                    end_tr.get("tri_segment_id"),
                )
                if not seg_ok:
                    base_row["exclusion_reason"] = (
                        FactorExclusionReason.CROSS_SEGMENT_DISCONTINUITY.value
                        if seg_err == "CROSS_SEGMENT_DISCONTINUITY"
                        else FactorExclusionReason.INVALID_ADJUSTMENT_STATUS.value
                    )
                    factor_rows.append(base_row)
                    continue
                tri_start = float(raw_tri_start)
                tri_end = float(raw_tri_end)
            else:
                tri_start = float(raw_tri_start)
                tri_end = float(raw_tri_end)
                if not (
                    np.isfinite(tri_start)
                    and np.isfinite(tri_end)
                    and tri_start > 0
                    and tri_end > 0
                ):
                    base_row["exclusion_reason"] = (
                        FactorExclusionReason.INVALID_ADJUSTMENT_STATUS.value
                    )
                    factor_rows.append(base_row)
                    continue
                val_ret = tri_end / tri_start - 1.0

            base_row["tri_start"] = tri_start
            base_row["tri_end"] = tri_end
            base_row["value"] = val_ret
            base_row["is_valid"] = True
            base_row["exclusion_reason"] = None
            base_row["had_verified_suspension"] = had_verified_susp
            factor_rows.append(base_row)

    summary_row = {
        "date": decision_date,
        "as_of": view.as_of,
        "total_active_securities": len(active_common) + len(universe_exclusions),
        "eligible_common_stocks": len(active_common),
        "excluded_non_common_stocks": len(universe_exclusions),
    }
    return factor_rows, universe_exclusions, summary_row


def generate_momentum_factors(
    loader: PointInTimeDataLoader,
    calendar: TaiwanTradingCalendar,
    decision_dates: Sequence[date],
    *,
    windows: Sequence[int] = (20, 60, 120),
    security_types: Sequence[str] = ("common_stock",),
    research_markets: Sequence[str] = DEFAULT_RESEARCH_MARKETS,
    coverage_records: Sequence[CoverageRecord] | None = None,
    has_coverage_metadata: bool = False,
    allow_verified_suspension_inside_window: bool = True,
) -> MomentumFactorResult:
    """Compute PIT momentum factors across ``decision_dates`` via ``PointInTimeDataLoader``."""
    max_lookback = max(int(w) for w in windows) + 1
    all_factor_rows: list[dict[str, object]] = []
    all_excl_rows: list[dict[str, object]] = []
    daily_counts: list[dict[str, object]] = []

    for d in sorted(decision_dates):
        as_of = calendar.market_close(d)
        view = loader.view(as_of, lookback_days=max_lookback)
        f_rows, e_rows, cnt_row = compute_momentum_from_view(
            view,
            calendar,
            windows=windows,
            security_types=security_types,
            research_markets=research_markets,
            coverage_records=coverage_records,
            has_coverage_metadata=has_coverage_metadata,
            allow_verified_suspension_inside_window=allow_verified_suspension_inside_window,
        )
        all_factor_rows.extend(f_rows)
        all_excl_rows.extend(e_rows)
        daily_counts.append(cnt_row)

    factor_cols = [
        "date",
        "as_of",
        "symbol",
        "factor_name",
        "window",
        "start_date",
        "tri_start",
        "tri_end",
        "value",
        "is_valid",
        "exclusion_reason",
        "had_verified_suspension",
        "market",
        "security_type",
    ]
    excl_cols = ["date", "symbol", "security_type", "market", "exclusion_reason"]
    cnt_cols = [
        "date",
        "as_of",
        "total_active_securities",
        "eligible_common_stocks",
        "excluded_non_common_stocks",
    ]

    factors_df = (
        pd.DataFrame(all_factor_rows, columns=factor_cols)
        .sort_values(["date", "factor_name", "symbol"], kind="mergesort")
        .reset_index(drop=True)
        if all_factor_rows
        else pd.DataFrame(columns=factor_cols)
    )
    universe_exclusions_df = (
        pd.DataFrame(all_excl_rows, columns=excl_cols)
        .sort_values(["date", "symbol"], kind="mergesort")
        .reset_index(drop=True)
        if all_excl_rows
        else pd.DataFrame(columns=excl_cols)
    )
    daily_counts_df = (
        pd.DataFrame(daily_counts, columns=cnt_cols)
        .sort_values(["date"], kind="mergesort")
        .reset_index(drop=True)
        if daily_counts
        else pd.DataFrame(columns=cnt_cols)
    )
    return MomentumFactorResult(
        factors_df=factors_df,
        universe_exclusions_df=universe_exclusions_df,
        daily_universe_counts_df=daily_counts_df,
    )
