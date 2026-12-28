"""Corporate action normalization, deduplication, revision resolution, and event ordering.

All functions in this module are pure and independently testable (zero storage,
provider, or CLI I/O). Financial adjustment calculations live in
``twquant.data.adjustments``.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, time
from enum import StrEnum
from typing import Any

import numpy as np
import pandas as pd

from twquant.domain import Currency, ensure_taipei_datetime

MARKET_OPEN_TIME = time(9, 0, 0)


class CorporateActionEventType(StrEnum):
    """Normalized corporate action event types."""

    CASH_DIVIDEND = "CASH_DIVIDEND"
    STOCK_DIVIDEND = "STOCK_DIVIDEND"
    STOCK_SPLIT = "STOCK_SPLIT"
    REVERSE_SPLIT = "REVERSE_SPLIT"
    CAPITAL_REDUCTION = "CAPITAL_REDUCTION"
    RIGHTS_ISSUE = "RIGHTS_ISSUE"
    MERGER = "MERGER"
    OTHER = "OTHER"


class CorporateActionValidationStatus(StrEnum):
    """Verification & calculation-support status of a corporate action record."""

    VERIFIED = "VERIFIED"
    INFERRED_FROM_REFERENCE_PRICE = "INFERRED_FROM_REFERENCE_PRICE"
    UNSUPPORTED_MISSING_TERMS = "UNSUPPORTED_MISSING_TERMS"
    UNSUPPORTED_EVENT_TYPE = "UNSUPPORTED_EVENT_TYPE"
    INVALID = "INVALID"


class CorporateActionPitStatus(StrEnum):
    """Explicit PIT verification status separating raw existence from historical visibility."""

    VERIFIED_PIT = "VERIFIED_PIT"
    UNVERIFIED_MISSING_ANNOUNCEMENT_AT = "UNVERIFIED_MISSING_ANNOUNCEMENT_AT"
    INFERRED_AVAILABLE_AT = "INFERRED_AVAILABLE_AT"
    UNKNOWN_AVAILABLE_AT = "UNKNOWN_AVAILABLE_AT"


@dataclass(frozen=True)
class CorporateActionPitPartition:
    """Result of partitioning raw corporate actions by PIT availability without silent drops.

    Fixes AUDIT-EXP002A6B-011:
    - ``pit_verified``: events with ``available_at IS NOT NULL`` and ``available_at <= as_of``.
    - ``pit_unverified_quarantined``: raw economic events lacking ``available_at`` (kept with
      ``available_at = pd.NaT``, NEVER fabricated, ``pit_quarantined = True``,
      ``return_computable = False``) so downstream returns are quarantined instead of treating
      missing PIT evidence as zero corporate actions.
    - ``future_excluded_count``: events strictly after ``as_of`` (never exposed).
    """

    pit_verified: pd.DataFrame
    pit_unverified_quarantined: pd.DataFrame
    future_excluded_count: int
    diagnostics: dict[str, Any]


class ValuationMetricStatus(StrEnum):
    """Explicit classification of a valuation metric observation (PE / PB / DY)."""

    VALID = "VALID"
    ZERO = "ZERO"
    NEGATIVE = "NEGATIVE"
    MISSING = "MISSING"
    INVALID_DENOMINATOR = "INVALID_DENOMINATOR"
    NOT_APPLICABLE = "NOT_APPLICABLE"
    UNKNOWN = "UNKNOWN"


# Event types supported by the pure split-adjustment & gross TRI formulas
# when all required numerical terms are present and valid.
SUPPORTED_ADJUSTMENT_EVENT_TYPES: frozenset[str] = frozenset(
    {
        CorporateActionEventType.CASH_DIVIDEND.value,
        CorporateActionEventType.STOCK_DIVIDEND.value,
        CorporateActionEventType.STOCK_SPLIT.value,
        CorporateActionEventType.REVERSE_SPLIT.value,
        CorporateActionEventType.CAPITAL_REDUCTION.value,
    }
)

# Canonical deterministic ordering for multiple same-day events affecting one symbol.
# Because all cash amounts are normalized to a pre-event (old-share) basis and all
# share ratios are multiplicative factors (shares_after / shares_before), the combined
# wealth identity ``close_t * prod(share_ratios) + sum(cash_per_old_share)`` is invariant,
# while canonical ordering ensures deterministic logging, audit trails, and serialization.
EVENT_ORDER_PRIORITY: Mapping[str, int] = {
    CorporateActionEventType.STOCK_SPLIT.value: 10,
    CorporateActionEventType.REVERSE_SPLIT.value: 20,
    CorporateActionEventType.CAPITAL_REDUCTION.value: 30,
    CorporateActionEventType.STOCK_DIVIDEND.value: 40,
    CorporateActionEventType.CASH_DIVIDEND.value: 50,
    CorporateActionEventType.RIGHTS_ISSUE.value: 60,
    CorporateActionEventType.MERGER.value: 70,
    CorporateActionEventType.OTHER.value: 80,
}

# Provider authority ranking when deduplicating identical events from multiple feeds
# (lower number = higher authority).
_SOURCE_PRIORITY: Mapping[str, int] = {
    "twse": 1,
    "tpex": 1,
    "twse_official": 1,
    "tpex_official": 1,
    "mops": 2,
    "issuer_official": 2,
    "finmind": 3,
}

_LEGACY_TYPE_MAP: Mapping[str, str] = {
    "SPLIT": CorporateActionEventType.STOCK_SPLIT.value,
    "DELISTING": CorporateActionEventType.OTHER.value,
}


def normalize_event_type(raw_type: str | None) -> str:
    """Map raw or legacy corporate action type labels to canonical ``CorporateActionEventType``."""
    if raw_type is None or pd.isna(raw_type):
        return CorporateActionEventType.OTHER.value
    cleaned = str(raw_type).strip().upper()
    if cleaned in _LEGACY_TYPE_MAP:
        return _LEGACY_TYPE_MAP[cleaned]
    try:
        return CorporateActionEventType(cleaned).value
    except ValueError:
        return CorporateActionEventType.OTHER.value


def compute_event_id(
    symbol: str,
    event_type: str,
    ex_date: date | None,
    effective_date: date | None = None,
    source_event_id: str | None = None,
) -> str:
    """Compute a deterministic canonical event identifier.

    Uses ``(symbol, event_type, ex_date_or_effective_date)`` as the core economic identity
    so duplicate feeds for the same corporate action collapse cleanly unless explicitly
    distinguished by distinct economic dates.
    """
    anchor = ex_date or effective_date
    anchor_str = anchor.isoformat() if anchor is not None else "unknown"
    key = f"{symbol.strip()}|{normalize_event_type(event_type)}|{anchor_str}"
    if anchor is None and source_event_id and str(source_event_id).strip():
        # Include source_event_id only when anchor date is unknown so multi-provider
        # records of the exact same economic event share the same event_id.
        key = f"{key}|{str(source_event_id).strip()}"
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
    return f"ca_{digest}"


def is_event_supported_for_adjustment(
    event_type: str,
    validation_status: str,
    cash_per_old_share: float | None,
    shares_after_per_old_share: float | None,
) -> bool:
    """Return True iff the event has verified/inferred numeric terms safe for adjustment math."""
    norm_type = normalize_event_type(event_type)
    if norm_type not in SUPPORTED_ADJUSTMENT_EVENT_TYPES:
        return False
    if validation_status not in {
        CorporateActionValidationStatus.VERIFIED.value,
        CorporateActionValidationStatus.INFERRED_FROM_REFERENCE_PRICE.value,
    }:
        return False
    if cash_per_old_share is None or pd.isna(cash_per_old_share):
        return False
    if shares_after_per_old_share is None or pd.isna(shares_after_per_old_share):
        return False
    cash = float(cash_per_old_share)
    ratio = float(shares_after_per_old_share)
    if not (np.isfinite(cash) and np.isfinite(ratio)):
        return False
    return cash >= 0.0 and ratio > 0.0


def _to_date_or_none(val: Any) -> date | None:
    if val is None or pd.isna(val):
        return None
    if isinstance(val, pd.Timestamp):
        return val.date()
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    text = str(val).strip()
    if not text:
        return None
    return date.fromisoformat(text[:10])


def normalize_corporate_actions_frame(
    df: pd.DataFrame,
    *,
    default_source: str = "unknown",
) -> pd.DataFrame:
    """Normalize a corporate actions DataFrame to the rich Phase 1.2B canonical contract.

    Preserves backward compatibility with legacy columns (``action_type``,
    ``cash_per_share``, ``share_ratio``) while populating ``event_id``, ``event_type``,
    ``announcement_at``, ``effective_date``, ``cash_per_old_share``,
    ``shares_after_per_old_share``, ``source``, ``source_event_id``, ``revision``,
    and ``validation_status``.
    """
    canonical_cols = [
        "event_id",
        "symbol",
        "event_type",
        "action_type",
        "announcement_at",
        "available_at",
        "effective_date",
        "ex_date",
        "payment_date",
        "cash_per_old_share",
        "shares_after_per_old_share",
        "cash_per_share",
        "share_ratio",
        "currency",
        "source",
        "source_event_id",
        "revision",
        "validation_status",
        "notes",
    ]
    if df.empty:
        return pd.DataFrame(columns=canonical_cols)

    has_continuity_col = "identity_continuity_verified" in df.columns
    if has_continuity_col:
        canonical_cols = [*canonical_cols, "identity_continuity_verified"]
    rows: list[dict[str, Any]] = []
    for rec in df.to_dict(orient="records"):
        symbol = str(rec["symbol"]).strip()
        raw_type = rec.get("event_type") or rec.get("action_type")
        event_type = normalize_event_type(raw_type)
        # Preserve legacy action_type compatible with CorporateActionType enum
        action_type = str(rec.get("action_type") or event_type).strip().upper()
        if action_type == "SPLIT":
            action_type = CorporateActionEventType.STOCK_SPLIT.value

        ex_d = _to_date_or_none(rec.get("ex_date"))
        eff_d = _to_date_or_none(rec.get("effective_date")) or ex_d
        pay_d = _to_date_or_none(rec.get("payment_date"))

        raw_cash = rec.get("cash_per_old_share")
        if raw_cash is None or pd.isna(raw_cash):
            raw_cash = rec.get("cash_per_share")
        cash_val = float("nan") if (raw_cash is None or pd.isna(raw_cash)) else float(raw_cash)

        raw_ratio = rec.get("shares_after_per_old_share")
        if raw_ratio is None or pd.isna(raw_ratio):
            raw_ratio = rec.get("share_ratio")
        ratio_val = float("nan") if (raw_ratio is None or pd.isna(raw_ratio)) else float(raw_ratio)

        source = str(rec.get("source") or default_source).strip()
        src_event_id = rec.get("source_event_id")
        src_event_id_str = (
            None if (src_event_id is None or pd.isna(src_event_id)) else str(src_event_id).strip()
        )
        ev_id = rec.get("event_id")
        event_id = (
            str(ev_id).strip()
            if (ev_id is not None and not pd.isna(ev_id) and str(ev_id).strip())
            else compute_event_id(symbol, event_type, ex_d, eff_d, src_event_id_str)
        )

        raw_rev = rec.get("revision", 0)
        revision = 0 if (raw_rev is None or pd.isna(raw_rev)) else int(raw_rev)

        raw_val_status = rec.get("validation_status")
        if (
            raw_val_status is not None
            and not pd.isna(raw_val_status)
            and str(raw_val_status).strip()
        ):
            val_status = str(raw_val_status).strip().upper()
        elif event_type not in SUPPORTED_ADJUSTMENT_EVENT_TYPES:
            val_status = CorporateActionValidationStatus.UNSUPPORTED_EVENT_TYPE.value
        elif np.isnan(cash_val) or np.isnan(ratio_val):
            val_status = CorporateActionValidationStatus.UNSUPPORTED_MISSING_TERMS.value
        elif cash_val < 0.0 or ratio_val <= 0.0:
            val_status = CorporateActionValidationStatus.INVALID.value
        else:
            val_status = CorporateActionValidationStatus.VERIFIED.value

        ann_at = rec.get("announcement_at")
        if ann_at is None or pd.isna(ann_at):
            ann_at = pd.NaT

        avail_at = rec.get("available_at")
        if avail_at is None or pd.isna(avail_at):
            avail_at = pd.NaT

        currency = str(rec.get("currency") or Currency.TWD.value).strip()
        notes = rec.get("notes")
        notes_str = None if (notes is None or pd.isna(notes)) else str(notes)

        row_dict: dict[str, Any] = {
            "event_id": event_id,
            "symbol": symbol,
            "event_type": event_type,
            "action_type": action_type,
            "announcement_at": ann_at,
            "available_at": avail_at,
            "effective_date": eff_d,
            "ex_date": ex_d,
            "payment_date": pay_d,
            "cash_per_old_share": cash_val,
            "shares_after_per_old_share": ratio_val,
            "cash_per_share": cash_val,
            "share_ratio": ratio_val,
            "currency": currency,
            "source": source,
            "source_event_id": src_event_id_str,
            "revision": revision,
            "validation_status": val_status,
            "notes": notes_str,
        }
        if has_continuity_col:
            raw_cont = rec.get("identity_continuity_verified")
            row_dict["identity_continuity_verified"] = (
                bool(raw_cont) if (raw_cont is not None and not pd.isna(raw_cont)) else False
            )
        rows.append(row_dict)

    out = pd.DataFrame(rows, columns=canonical_cols)
    return out


def _deduplicate_normalized_frame(work: pd.DataFrame) -> pd.DataFrame:
    """Deterministically deduplicate an already PIT-filtered normalized corporate actions frame."""
    if work.empty:
        return work.reset_index(drop=True)

    work = work.copy()
    work["_source_rank"] = work["source"].map(lambda s: _SOURCE_PRIORITY.get(str(s).lower(), 99))
    work["_avail_sort"] = work["available_at"].map(
        lambda ts: (
            ensure_taipei_datetime(
                ts.to_pydatetime() if isinstance(ts, pd.Timestamp) else ts, "available_at"
            ).timestamp()
            if (ts is not None and not pd.isna(ts))
            else float("-inf")
        )
    )
    work["_source_name"] = work["source"].fillna("").astype(str).str.lower()
    work["_source_event_id_sort"] = work["source_event_id"].fillna("").astype(str)

    logger = logging.getLogger(__name__)
    for ev_id, grp in work.groupby("event_id", sort=False):
        if len(grp) < 2:
            continue
        max_rev = grp["revision"].max()
        top_rev = grp[grp["revision"] == max_rev]
        best_rank = top_rev["_source_rank"].min()
        tied = top_rev[top_rev["_source_rank"] == best_rank]
        if len(tied) >= 2:
            cash_vals = tied["cash_per_old_share"].dropna().tolist()
            ratio_vals = tied["shares_after_per_old_share"].dropna().tolist()
            cash_diff = (max(cash_vals) - min(cash_vals)) > 1e-9 if len(cash_vals) >= 2 else False
            ratio_diff = (
                (max(ratio_vals) - min(ratio_vals)) > 1e-9 if len(ratio_vals) >= 2 else False
            )
            if cash_diff or ratio_diff:
                logger.warning(
                    "Material conflict among equally ranked corporate action sources for "
                    "event_id=%s rev=%s sources=%s cash=%s ratio=%s; resolving via deterministic "
                    "total order (available_at, source, source_event_id)",
                    ev_id,
                    max_rev,
                    sorted(tied["_source_name"].unique().tolist()),
                    cash_vals,
                    ratio_vals,
                )

    work = work.sort_values(
        by=[
            "event_id",
            "revision",
            "_source_rank",
            "_avail_sort",
            "_source_name",
            "_source_event_id_sort",
        ],
        ascending=[True, True, False, True, True, True],
        kind="mergesort",
    )
    deduped = work.drop_duplicates(subset=["event_id"], keep="last").copy()

    deduped["_order_prio"] = deduped["event_type"].map(
        lambda t: EVENT_ORDER_PRIORITY.get(str(t), 99)
    )
    deduped["_date_sort"] = deduped["ex_date"].map(
        lambda d: d.isoformat() if isinstance(d, date) else "9999-12-31"
    )
    deduped = deduped.sort_values(
        by=["symbol", "_date_sort", "_order_prio", "event_id"],
        ascending=[True, True, True, True],
        kind="mergesort",
    )
    return deduped.drop(
        columns=[
            "_source_rank",
            "_avail_sort",
            "_source_name",
            "_source_event_id_sort",
            "_order_prio",
            "_date_sort",
        ]
    ).reset_index(drop=True)


def partition_corporate_actions_by_pit(
    df: pd.DataFrame,
    *,
    as_of: datetime | None = None,
) -> CorporateActionPitPartition:
    """Partition corporate actions into PIT-verified vs missing-announcement quarantined events.

    Never fabricates ``available_at`` timestamps and never leaks future events
    (``available_at > as_of`` or quarantined events whose ``ex_date > as_of.date()``).
    """
    extra_cols = ["pit_status", "pit_quarantined", "return_computable"]
    if df.empty:
        empty = normalize_corporate_actions_frame(df)
        for col in extra_cols:
            empty[col] = pd.Series(dtype=object)
        return CorporateActionPitPartition(
            pit_verified=empty.copy(),
            pit_unverified_quarantined=empty.copy(),
            future_excluded_count=0,
            diagnostics={
                "input_rows": 0,
                "verified_rows": 0,
                "quarantined_unverified_rows": 0,
                "future_excluded_rows": 0,
            },
        )

    work = normalize_corporate_actions_frame(df)
    cutoff = ensure_taipei_datetime(as_of, "as_of") if as_of is not None else None
    cutoff_date = cutoff.date() if cutoff is not None else None

    verified_idx: list[int] = []
    quarantined_idx: list[int] = []
    future_excluded = 0

    for idx, row in work.iterrows():
        raw_ts = row["available_at"]
        if raw_ts is None or pd.isna(raw_ts):
            ev_d = row["ex_date"] if row["ex_date"] is not None else row["effective_date"]
            if cutoff_date is not None and isinstance(ev_d, date) and ev_d > cutoff_date:
                future_excluded += 1
                continue
            quarantined_idx.append(int(idx))
            continue
        dt = raw_ts.to_pydatetime() if isinstance(raw_ts, pd.Timestamp) else raw_ts
        norm_dt = ensure_taipei_datetime(dt, "available_at")
        if cutoff is None or norm_dt <= cutoff:
            verified_idx.append(int(idx))
        else:
            future_excluded += 1

    ver_df = (
        _deduplicate_normalized_frame(work.loc[verified_idx])
        if verified_idx
        else work.iloc[0:0].copy()
    )
    if not ver_df.empty:
        ver_df["pit_status"] = CorporateActionPitStatus.VERIFIED_PIT.value
        ver_df["pit_quarantined"] = False
        ver_df["return_computable"] = [
            is_event_supported_for_adjustment(
                str(r["event_type"]),
                str(r["validation_status"]),
                r["cash_per_old_share"],
                r["shares_after_per_old_share"],
            )
            for _, r in ver_df.iterrows()
        ]
    else:
        for col in extra_cols:
            ver_df[col] = pd.Series(dtype=object)

    # Deduplicate quarantined rows while excluding any event_id resolved by a PIT-verified row
    verified_ids = set(ver_df["event_id"].astype(str).tolist()) if not ver_df.empty else set()
    quar_raw = work.loc[quarantined_idx] if quarantined_idx else work.iloc[0:0].copy()
    if not quar_raw.empty and verified_ids:
        quar_raw = quar_raw[~quar_raw["event_id"].astype(str).isin(verified_ids)].copy()
    quar_df = (
        _deduplicate_normalized_frame(quar_raw) if not quar_raw.empty else work.iloc[0:0].copy()
    )
    if not quar_df.empty:
        quar_df["pit_status"] = CorporateActionPitStatus.UNVERIFIED_MISSING_ANNOUNCEMENT_AT.value
        quar_df["pit_quarantined"] = True
        quar_df["return_computable"] = False
    else:
        for col in extra_cols:
            quar_df[col] = pd.Series(dtype=object)

    return CorporateActionPitPartition(
        pit_verified=ver_df,
        pit_unverified_quarantined=quar_df,
        future_excluded_count=future_excluded,
        diagnostics={
            "input_rows": len(work),
            "verified_rows": len(ver_df),
            "quarantined_unverified_rows": len(quar_df),
            "future_excluded_rows": future_excluded,
        },
    )


def deduplicate_corporate_actions(
    df: pd.DataFrame,
    *,
    as_of: datetime | None = None,
    preserve_unverified_pit: bool = False,
) -> pd.DataFrame:
    """Resolve PIT revisions and deduplicate multi-provider corporate actions.

    Rules:
    1. When ``as_of`` is given, restrict PIT-verified events strictly to
       ``available_at IS NOT NULL`` and ``available_at <= as_of`` (future events and
       future revisions are invisible).
    2. When ``preserve_unverified_pit=False`` (default), unknown ``available_at`` (NaT)
       rows are excluded to preserve strict P1.2B/P1.2B.3 PIT contracts.
       When ``preserve_unverified_pit=True`` (AUDIT-EXP002A6B-011), missing-announcement
       raw economic events are retained with ``available_at=NaT``,
       ``pit_status="UNVERIFIED_MISSING_ANNOUNCEMENT_AT"``, ``pit_quarantined=True``,
       and ``return_computable=False`` so downstream pipelines quarantine affected returns
       instead of treating missing PIT metadata as zero corporate actions.
    3. For each economic event ``event_id`` (same ``(symbol, event_type, ex_date)``),
       retain the highest known ``revision``; when multiple providers report the same
       revision, prefer official sources (``twse``/``tpex`` > ``mops`` > ``finmind``)
       and later ``available_at`` deterministically.
    4. Sort output deterministically by ``(symbol, ex_date, event_order_priority, event_id)``.
    """
    if df.empty:
        return df.copy()

    if preserve_unverified_pit:
        part = partition_corporate_actions_by_pit(df, as_of=as_of)
        frames = [f for f in (part.pit_verified, part.pit_unverified_quarantined) if not f.empty]
        if not frames:
            return part.pit_verified.copy()
        combined = pd.concat(frames, ignore_index=True)
        combined["_order_prio"] = combined["event_type"].map(
            lambda t: EVENT_ORDER_PRIORITY.get(str(t), 99)
        )
        combined["_date_sort"] = combined["ex_date"].map(
            lambda d: d.isoformat() if isinstance(d, date) else "9999-12-31"
        )
        return (
            combined.sort_values(
                by=["symbol", "_date_sort", "_order_prio", "event_id"],
                ascending=[True, True, True, True],
                kind="mergesort",
            )
            .drop(columns=["_order_prio", "_date_sort"])
            .reset_index(drop=True)
        )

    work = normalize_corporate_actions_frame(df)

    # Always exclude unknown availability timestamps (NaT/None) — even when as_of is None
    # (AUDIT-1.2B-002: unknown availability must never silently become historically available).
    cutoff = ensure_taipei_datetime(as_of, "as_of") if as_of is not None else None
    valid_mask: list[bool] = []
    for raw_ts in work["available_at"]:
        if raw_ts is None or pd.isna(raw_ts):
            valid_mask.append(False)
            continue
        dt = raw_ts.to_pydatetime() if isinstance(raw_ts, pd.Timestamp) else raw_ts
        norm_dt = ensure_taipei_datetime(dt, "available_at")
        valid_mask.append(cutoff is None or norm_dt <= cutoff)
    work = work[valid_mask].copy()
    return _deduplicate_normalized_frame(work)


def infer_split_ratio_from_reference_prices(
    before_price: float,
    after_price: float,
    raw_type: str,
) -> tuple[str, float | None, str]:
    """Infer exact integer forward/reverse split ratio from exchange reference prices.

    Only returns a non-null ratio when the implied integer multiplier reproduces
    ``after_price`` within Taiwan exchange tick rounding (``<= 0.05`` TWD and
    relative error ``<= 0.002``). Otherwise marks ``UNSUPPORTED_MISSING_TERMS`` so
    ambiguous price jumps are never guessed.

    Returns ``(event_type, shares_after_per_old_share, validation_status)``.
    """
    is_reverse = "反" in raw_type or "REVERSE" in raw_type.upper()
    event_type = (
        CorporateActionEventType.REVERSE_SPLIT.value
        if is_reverse
        else CorporateActionEventType.STOCK_SPLIT.value
    )
    if (
        not np.isfinite(before_price)
        or not np.isfinite(after_price)
        or before_price <= 0.0
        or after_price <= 0.0
    ):
        return event_type, None, CorporateActionValidationStatus.UNSUPPORTED_MISSING_TERMS.value

    if is_reverse:
        implied_k = after_price / before_price
        k = round(implied_k)
        if k >= 2:
            expected_after = before_price * k
            if abs(expected_after - after_price) <= 0.05 and abs(implied_k - k) / k <= 0.002:
                return (
                    event_type,
                    1.0 / float(k),
                    CorporateActionValidationStatus.INFERRED_FROM_REFERENCE_PRICE.value,
                )
        return event_type, None, CorporateActionValidationStatus.UNSUPPORTED_MISSING_TERMS.value

    implied_k = before_price / after_price
    k = round(implied_k)
    if k >= 2:
        expected_after = before_price / k
        if abs(expected_after - after_price) <= 0.05 and abs(implied_k - k) / k <= 0.002:
            return (
                event_type,
                float(k),
                CorporateActionValidationStatus.INFERRED_FROM_REFERENCE_PRICE.value,
            )
    return event_type, None, CorporateActionValidationStatus.UNSUPPORTED_MISSING_TERMS.value


def parse_tw_par_value(raw_value: Any) -> float | None:
    """Parse official TWSE/TPEx common-stock par value in TWD without fabricating defaults.

    Examples:
    - ``"新台幣                 10.0000元"`` -> ``10.0``
    - ``"新台幣                  5.0000元"`` -> ``5.0``
    - ``"新台幣                  1.0000元"`` -> ``1.0``
    - ``"無面額"`` (no-par stock) -> ``None``
    - ``"美元 0.0100元"`` (foreign currency par) -> ``None``
    """
    if raw_value is None or pd.isna(raw_value):
        return None
    if isinstance(raw_value, bool):
        return None
    if isinstance(raw_value, int | float):
        val = float(raw_value)
        return val if (np.isfinite(val) and val > 0.0) else None

    text = str(raw_value).strip()
    if not text or "無面額" in text or "不適用" in text:
        return None
    # Reject non-TWD foreign par values explicitly (never divide TWD dividends by USD/HKD par)
    foreign_tokens = ("美元", "美金", "港幣", "日圓", "歐元", "人民幣", "USD", "HKD", "JPY", "EUR")
    if any(tok in text.upper() or tok in text for tok in foreign_tokens):
        return None

    cleaned = text.replace("新台幣", "").replace("NT$", "").replace("TWD", "").replace("元", "")
    cleaned = cleaned.replace(",", "").strip()
    if not cleaned:
        return None
    try:
        val = float(cleaned)
    except ValueError:
        return None
    return val if (np.isfinite(val) and val > 0.0) else None


def convert_stock_dividend_twd_to_share_ratio(
    stock_div_twd: float,
    *,
    par_value_twd: float | None,
    has_unresolved_par_change: bool = False,
) -> tuple[float, str, str]:
    """Convert Taiwan stock dividend (TWD par-value distribution per old share) to share ratio.

    Fixes AUDIT-1.2B-009: NEVER assumes a hardcoded 10.0 TWD par value without authoritative
    evidence. Returns ``(shares_after_per_old_share, validation_status, note)``.
    """
    if not np.isfinite(stock_div_twd) or stock_div_twd <= 0.0:
        return (
            float("nan"),
            CorporateActionValidationStatus.INVALID.value,
            f"invalid_non_positive_stock_dividend_twd={stock_div_twd}",
        )
    if has_unresolved_par_change:
        return (
            float("nan"),
            CorporateActionValidationStatus.UNSUPPORTED_MISSING_TERMS.value,
            f"unsupported_ambiguous_historical_par_change;raw_stock_twd={stock_div_twd}",
        )
    if par_value_twd is None or not np.isfinite(par_value_twd) or par_value_twd <= 0.0:
        return (
            float("nan"),
            CorporateActionValidationStatus.UNSUPPORTED_MISSING_TERMS.value,
            f"unsupported_unknown_par_value;raw_stock_twd={stock_div_twd}",
        )
    ratio = 1.0 + (float(stock_div_twd) / float(par_value_twd))
    return (
        ratio,
        CorporateActionValidationStatus.VERIFIED.value,
        f"par_value_verified_twd={float(par_value_twd)};raw_stock_twd={stock_div_twd}",
    )


def format_raw_valuation_value(raw_value: Any) -> str | None:
    """Preserve the original provider valuation token as a canonical string (or None)."""
    if raw_value is None:
        return None
    if isinstance(raw_value, float) and np.isnan(raw_value):
        return None
    if pd.isna(raw_value):
        return None
    return str(raw_value).strip()


def classify_valuation_metric(
    raw_value: Any,
    *,
    metric: str,
    source: str = "unknown",
    security_type: str | None = None,
) -> tuple[float, str]:
    """Classify a single valuation observation (PE / PB / dividend_yield) with 7 explicit states.

    Fixes AUDIT-1.2B-010:
    - Explicitly distinguishes ``VALID``, ``ZERO``, ``NEGATIVE``, ``MISSING``,
      ``INVALID_DENOMINATOR``, ``NOT_APPLICABLE``, and ``UNKNOWN``.
    - Never silently converts missing / sentinel values to ``0.0``.
    - Preserves financially meaningful negative values (e.g. negative PE/PB) with ``NEGATIVE``.
    - Tags ETF / ETN / Warrant ``pe``/``pb`` as ``NOT_APPLICABLE`` when unavailable/sentinel/0.
    - Across **ALL** providers (FinMind, TWSE, TPEx, custom/unknown), numeric ``0.0`` for
      ``pe`` or ``pb`` is mathematically impossible under positive price & finite positive
      denominator and is uniformly normalized to ``(NaN, INVALID_DENOMINATOR)`` — never
      misclassified as a valid ``ZERO`` valuation.
    - For ``dividend_yield``, numeric ``0.0`` is a financially valid zero yield ``(0.0, ZERO)``.
    - Unrecognized non-numeric vendor tokens (outside known missing/sentinel sets) are
      explicitly flagged ``(NaN, UNKNOWN)`` rather than silently collapsed into ``MISSING``.
    """
    metric_norm = str(metric or "").strip().lower()
    src_norm = str(source or "unknown").strip().lower()
    sec_lower = (security_type or "").strip().lower()
    _non_equity_val_types = {"etf", "etn", "warrant"}

    _missing_tokens = {"", "none", "null", "nan"}
    _sentinel_tokens = {"-", "--", "n/a", "na"}

    if sec_lower in _non_equity_val_types and metric_norm in {"pe", "pb"}:
        if raw_value is None or pd.isna(raw_value):
            return float("nan"), ValuationMetricStatus.NOT_APPLICABLE.value
        if isinstance(raw_value, str) and raw_value.strip().lower() in (
            _missing_tokens | _sentinel_tokens | {"0", "0.0", "0.00"}
        ):
            return float("nan"), ValuationMetricStatus.NOT_APPLICABLE.value
        if isinstance(raw_value, int | float) and (not np.isfinite(raw_value) or raw_value == 0.0):
            return float("nan"), ValuationMetricStatus.NOT_APPLICABLE.value

    if raw_value is None or pd.isna(raw_value):
        return float("nan"), ValuationMetricStatus.MISSING.value

    if isinstance(raw_value, bool):
        return float("nan"), ValuationMetricStatus.UNKNOWN.value

    if isinstance(raw_value, str):
        cleaned = raw_value.strip().replace(",", "")
        lowered = cleaned.lower()
        if lowered in _missing_tokens:
            return float("nan"), ValuationMetricStatus.MISSING.value
        if lowered in _sentinel_tokens:
            if metric_norm in {"pe", "pb"}:
                return float("nan"), ValuationMetricStatus.INVALID_DENOMINATOR.value
            # TWSE/TPEx '-' on dividend_yield indicates unavailable/missing distribution metric
            return float("nan"), ValuationMetricStatus.MISSING.value
        try:
            val = float(cleaned)
        except ValueError:
            return float("nan"), ValuationMetricStatus.UNKNOWN.value
    else:
        val = float(raw_value)

    if not np.isfinite(val):
        if metric_norm in {"pe", "pb"}:
            return float("nan"), ValuationMetricStatus.INVALID_DENOMINATOR.value
        return float("nan"), ValuationMetricStatus.UNKNOWN.value

    if metric_norm not in {"pe", "pb", "dividend_yield"}:
        return float("nan"), ValuationMetricStatus.UNKNOWN.value

    if val == 0.0:
        # Provider-agnostic financial invariant (AUDIT-1.2B-010):
        # PE == 0 or PB == 0 is impossible for positive price & finite denominator;
        # FinMind encodes TWSE '-' as 0.0 and any other provider returning 0.0 is also invalid.
        if metric_norm in {"pe", "pb"}:
            return float("nan"), ValuationMetricStatus.INVALID_DENOMINATOR.value
        # For dividend_yield, 0.0 is a financially valid zero dividend yield across all providers
        # (TWSE '0.00', TPEx '0.00', FinMind 0.0) — NOT missing!
        _ = src_norm  # documented uniform zero-yield convention across twse/tpex/finmind
        return 0.0, ValuationMetricStatus.ZERO.value

    if val < 0.0:
        return val, ValuationMetricStatus.NEGATIVE.value

    return val, ValuationMetricStatus.VALID.value
