"""Shared historical market membership and research-eligibility resolver (Phase 1.2B.1).

Single source of truth used consistently by ``daily_prices``, ``valuations``, and future
Phase 1.2C ``fundamentals``. Never classifies historical rows using only the latest
``security_master`` record.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

import pandas as pd

from twquant.data.corporate_actions import ValuationMetricStatus
from twquant.domain import DEFAULT_RESEARCH_MARKETS, ensure_taipei_datetime


@dataclass(frozen=True)
class HistoricalMarketClassification:
    """Resolved historical market membership for one (symbol, observation_date)."""

    market: str
    security_type: str
    research_eligible: bool
    exclusion_reason: str | None
    listing_status: str  # ACTIVE | PRE_LISTING | POST_DELISTING | OUT_OF_SCOPE_MARKET | UNKNOWN


def _to_date_or_none(value: Any) -> date | None:
    if value is None or pd.isna(value):
        return None
    if isinstance(value, pd.Timestamp):
        return value.date()
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    return date.fromisoformat(text[:10])


def _prepare_security_master_index(
    security_master: pd.DataFrame | None,
    *,
    as_of: datetime | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Group chronologically ordered historical security_master segments by symbol."""
    if security_master is None or security_master.empty:
        return {}

    sm = security_master.copy()
    if as_of is not None:
        cutoff = ensure_taipei_datetime(as_of, "as_of")
        cutoff_date = cutoff.date()
        if "available_at" in sm.columns:
            avail_ok = sm["available_at"].map(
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
            sm = sm[avail_ok].copy()
        if "effective_date" in sm.columns and not sm.empty:
            eff_ok = sm["effective_date"].map(
                lambda d: (d_val := _to_date_or_none(d)) is None or d_val <= cutoff_date
            )
            sm = sm[eff_ok].copy()

    if sm.empty:
        return {}

    sort_cols = ["symbol", "effective_date"] if "effective_date" in sm.columns else ["symbol"]
    sm_sorted = sm.sort_values(by=sort_cols, kind="mergesort")
    sm_by_sym: dict[str, list[dict[str, Any]]] = {}
    for rec in sm_sorted.to_dict(orient="records"):
        sym = str(rec["symbol"]).strip()
        sm_by_sym.setdefault(sym, []).append(rec)
    return sm_by_sym


def resolve_symbol_market_on_date(
    symbol: str,
    obs_date: date,
    sm_records: Sequence[dict[str, Any]],
    *,
    allowed_markets: frozenset[str],
    existing_market: str | None = None,
) -> HistoricalMarketClassification:
    """Resolve historical market membership and research eligibility for one symbol-date.

    Rules (no hardcoded symbols or dates):
    - Supports multi-row historical market transitions (e.g. EMERGING -> TWSE, TPEX -> TWSE).
    - Observations prior to the earliest known ``listing_date`` with no matching historical
      segment are marked ``market='UNKNOWN'`` (never assumed to be Emerging Market without
      supporting evidence), ``research_eligible=False``, ``listing_status='PRE_LISTING'``.
    - Observations on or after ``delisting_date`` with no active subsequent segment are
      marked ``research_eligible=False``, ``listing_status='POST_DELISTING'``.
    - Unknown ``listing_date`` (``None``) retains active status prior to ``delisting_date``
      so delisted historical issuers missing programmatic IPO dates are not silently dropped.
    """
    _ = symbol
    if not sm_records:
        mkt = (existing_market or "").strip().upper() or "UNKNOWN"
        if mkt in allowed_markets:
            return HistoricalMarketClassification(
                market=mkt,
                security_type="unknown",
                research_eligible=True,
                exclusion_reason=None,
                listing_status="ACTIVE",
            )
        return HistoricalMarketClassification(
            market=mkt,
            security_type="unknown",
            research_eligible=False,
            exclusion_reason="unknown_market_membership",
            listing_status="UNKNOWN",
        )

    matched: dict[str, Any] | None = None
    for rec in sm_records:
        eff = _to_date_or_none(rec.get("effective_date"))
        lst = _to_date_or_none(rec.get("listing_date"))
        delist = _to_date_or_none(rec.get("delisting_date"))
        eff_ok = eff is None or eff <= obs_date
        lst_ok = lst is None or lst <= obs_date
        delist_ok = delist is None or obs_date < delist
        if eff_ok and lst_ok and delist_ok:
            matched = rec

    if matched is not None:
        mkt = str(matched.get("market") or "UNKNOWN").strip().upper()
        sec_type = str(matched.get("security_type") or "unknown").strip().lower()
        if mkt in allowed_markets:
            return HistoricalMarketClassification(
                market=mkt,
                security_type=sec_type,
                research_eligible=True,
                exclusion_reason=None,
                listing_status="ACTIVE",
            )
        return HistoricalMarketClassification(
            market=mkt,
            security_type=sec_type,
            research_eligible=False,
            exclusion_reason=f"out_of_research_scope_market:{mkt}",
            listing_status="OUT_OF_SCOPE_MARKET",
        )

    # No active segment covered obs_date -> distinguish pre-listing vs post-delisting
    listing_dates = [
        d for rec in sm_records if (d := _to_date_or_none(rec.get("listing_date"))) is not None
    ]
    delist_dates = [
        d for rec in sm_records if (d := _to_date_or_none(rec.get("delisting_date"))) is not None
    ]
    latest_sec_type = str(sm_records[-1].get("security_type") or "unknown").strip().lower()
    latest_mkt = str(sm_records[-1].get("market") or "UNKNOWN").strip().upper()

    if listing_dates and obs_date < min(listing_dates):
        return HistoricalMarketClassification(
            market="UNKNOWN",
            security_type=latest_sec_type,
            research_eligible=False,
            exclusion_reason="pre_listing_unverified_market",
            listing_status="PRE_LISTING",
        )

    if delist_dates and len(delist_dates) == len(sm_records) and obs_date >= max(delist_dates):
        return HistoricalMarketClassification(
            market=latest_mkt,
            security_type=latest_sec_type,
            research_eligible=False,
            exclusion_reason="post_delisting_observation",
            listing_status="POST_DELISTING",
        )

    # Effective date later than obs_date without earlier listing evidence
    return HistoricalMarketClassification(
        market="UNKNOWN",
        security_type=latest_sec_type,
        research_eligible=False,
        exclusion_reason="pre_effective_unverified_market",
        listing_status="PRE_LISTING",
    )


def resolve_historical_market_membership(
    df: pd.DataFrame,
    security_master: pd.DataFrame | None,
    *,
    date_col: str = "date",
    research_markets: Sequence[str] = DEFAULT_RESEARCH_MARKETS,
    as_of: datetime | None = None,
) -> pd.DataFrame:
    """Attach historical ``market``, ``research_eligible``, ``exclusion_reason``, and
    ``security_type`` to any dated symbol DataFrame (prices, valuations, fundamentals).
    """
    result = df.copy()
    if result.empty:
        for col in ("market", "exclusion_reason"):
            if col not in result.columns:
                result[col] = pd.Series(dtype="object")
        if "research_eligible" not in result.columns:
            result["research_eligible"] = pd.Series(dtype="bool")
        return result

    allowed_markets = frozenset(str(m).upper() for m in research_markets)
    sm_by_sym = _prepare_security_master_index(security_master, as_of=as_of)
    has_existing_market = "market" in result.columns

    markets_out: list[str] = []
    eligible_out: list[bool] = []
    exclusion_out: list[str | None] = []
    sec_type_out: list[str] = []
    status_out: list[str] = []

    for row in result.itertuples(index=False):
        obs_d = _to_date_or_none(getattr(row, date_col))
        sym = str(row.symbol).strip()
        existing_mkt = (
            str(getattr(row, "market", "")).strip()
            if has_existing_market and not pd.isna(getattr(row, "market", None))
            else None
        )
        if obs_d is None:
            markets_out.append("UNKNOWN")
            eligible_out.append(False)
            exclusion_out.append("missing_observation_date")
            sec_type_out.append("unknown")
            status_out.append("UNKNOWN")
            continue

        resolved = resolve_symbol_market_on_date(
            sym,
            obs_d,
            sm_by_sym.get(sym, ()),
            allowed_markets=allowed_markets,
            existing_market=existing_mkt,
        )
        markets_out.append(resolved.market)
        eligible_out.append(resolved.research_eligible)
        exclusion_out.append(resolved.exclusion_reason)
        sec_type_out.append(resolved.security_type)
        status_out.append(resolved.listing_status)

    result["market"] = markets_out
    result["research_eligible"] = eligible_out
    result["exclusion_reason"] = exclusion_out
    result["_resolved_security_type"] = sec_type_out
    result["_resolved_listing_status"] = status_out
    return result


def classify_valuations_eligibility(
    valuations_df: pd.DataFrame,
    security_master: pd.DataFrame | None,
    *,
    research_markets: Sequence[str] = DEFAULT_RESEARCH_MARKETS,
    as_of: datetime | None = None,
) -> pd.DataFrame:
    """Classify daily valuations using the shared historical market membership resolver.

    Fixes AUDIT-1.2B-003: prevents pre-IPO, post-delisting, and pre-transition valuations
    from leaking into TWSE/TPEx research views by matching each valuation date against
    historical ``security_master`` intervals instead of blindly using the latest row.
    """
    resolved = resolve_historical_market_membership(
        valuations_df,
        security_master,
        date_col="date",
        research_markets=research_markets,
        as_of=as_of,
    )
    if resolved.empty:
        return resolved.drop(
            columns=["_resolved_security_type", "_resolved_listing_status"], errors="ignore"
        )

    has_pe_st = "pe_status" in resolved.columns
    has_pb_st = "pb_status" in resolved.columns
    if has_pe_st or has_pb_st:
        pe_statuses = (
            resolved["pe_status"].tolist()
            if has_pe_st
            else [ValuationMetricStatus.MISSING.value] * len(resolved)
        )
        pb_statuses = (
            resolved["pb_status"].tolist()
            if has_pb_st
            else [ValuationMetricStatus.MISSING.value] * len(resolved)
        )
        sec_types = resolved["_resolved_security_type"].tolist()
        pe_vals = (
            resolved["pe"].tolist() if "pe" in resolved.columns else [float("nan")] * len(resolved)
        )
        pb_vals = (
            resolved["pb"].tolist() if "pb" in resolved.columns else [float("nan")] * len(resolved)
        )
        for idx, sec_type in enumerate(sec_types):
            if sec_type == "etf":
                if pd.isna(pe_vals[idx]):
                    pe_statuses[idx] = ValuationMetricStatus.NOT_APPLICABLE.value
                if pd.isna(pb_vals[idx]):
                    pb_statuses[idx] = ValuationMetricStatus.NOT_APPLICABLE.value
        if has_pe_st:
            resolved["pe_status"] = pe_statuses
        if has_pb_st:
            resolved["pb_status"] = pb_statuses

    return resolved.drop(
        columns=["_resolved_security_type", "_resolved_listing_status"], errors="ignore"
    )
