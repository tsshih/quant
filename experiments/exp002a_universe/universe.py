"""Point-in-time historical monthly universe construction engine (EXP002A / EXP002A.2).

Implements:
- Strict exchange-session liquidity filtering (with both strict and alternative
  configurable trading-suspension policies using a fixed lookback denominator).
- Continuous economic issuer listing-age verification across board transitions
  (e.g., TPEx -> TWSE, Innovation -> Main) without letting ticker reuse bleed
  predecessor sessions into a new issuer.
- Deterministic total-order duplicate precedence and conflict diagnostics guaranteeing
  input row permutation invariance.
- Fast pre-indexed slicing for multi-year (84-month) all-market datasets.
"""

from __future__ import annotations

import json
from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Any, Literal

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, field_validator

from experiments.exp002a_universe.market_wide import (
    classify_security_type_strict,
    normalize_industry_label,
)
from twquant.data.schemas import TradingStatus
from twquant.domain import TAIPEI_TZ

SELECTION_CUTOFF_TIME = time(18, 0)

# Deterministic source precedence (lower integer = higher authority)
_PRICE_SOURCE_PRIORITY: dict[str, int] = {
    "twse_mi_index": 0,
    "tpex_daily_quotes": 0,
    "twse_official": 1,
    "tpex_official": 1,
    "finmind": 2,
    "synthetic": 3,
}

_MASTER_SOURCE_PRIORITY: dict[str, int] = {
    "twse_t187ap03_L": 0,
    "tpex_mopsfin_t187ap03_O": 0,
    "twse_t187ap47_L": 0,
    "twse_suspendListing": 1,
    "twse_suspendListing_historical_predecessor": 2,
    "finmind_info_enrichment": 3,
    "synthetic": 4,
}


def _price_source_rank(src: Any) -> int:
    s = str(src or "").strip()
    if s in _PRICE_SOURCE_PRIORITY:
        return _PRICE_SOURCE_PRIORITY[s]
    sl = s.lower()
    if "twse" in sl or "tpex" in sl:
        return 1
    if "finmind" in sl:
        return 2
    return 4


def _master_source_rank(src: Any) -> int:
    s = str(src or "").strip()
    if s in _MASTER_SOURCE_PRIORITY:
        return _MASTER_SOURCE_PRIORITY[s]
    sl = s.lower()
    if "twse" in sl or "tpex" in sl:
        return 1
    if "finmind" in sl:
        return 3
    return 5


class LiquidityPolicyConfig(BaseModel):
    """Configurable trading-suspension and missing-data liquidity policy (EXP002A-AUD-002)."""

    model_config = ConfigDict(extra="forbid")

    policy_name: str = "strict"
    lookback_sessions: int = 20
    min_average_turnover: float = 50_000_000.0
    min_traded_sessions: int | None = None
    exclude_suspended_on_selection_date: bool = True
    exclude_suspended_in_window: bool = True
    confirmed_suspension_turnover: float = 0.0
    unknown_missing_policy: Literal["exclude"] = "exclude"
    max_continuity_gap_sessions: int = 60
    same_issuer_max_halt_gap_sessions: int = 250

    @field_validator(
        "lookback_sessions",
        "max_continuity_gap_sessions",
        "same_issuer_max_halt_gap_sessions",
    )
    @classmethod
    def _positive_int(cls, v: int) -> int:
        if v <= 0:
            raise ValueError("integer policy threshold must be > 0")
        return v

    @field_validator("min_traded_sessions")
    @classmethod
    def _valid_min_traded(cls, v: int | None) -> int | None:
        if v is not None and v <= 0:
            raise ValueError("min_traded_sessions must be > 0 when set")
        return v

    @field_validator("min_average_turnover", "confirmed_suspension_turnover")
    @classmethod
    def _non_negative(cls, v: float) -> float:
        if v < 0.0:
            raise ValueError("turnover threshold/value must be >= 0")
        return float(v)


class HistoricalUniverseConfig(BaseModel):
    """Validated configuration for dynamic monthly historical universe construction."""

    model_config = ConfigDict(extra="forbid")

    markets: list[str] = Field(default_factory=lambda: ["TWSE", "TPEX"])
    security_types: list[str] = Field(default_factory=lambda: ["common_stock"])
    universe_size: int = 200
    minimum_listing_sessions: int = 252
    minimum_raw_close: float = 10.0
    minimum_average_turnover: float = 50_000_000.0
    turnover_lookback_sessions: int = 20
    ranking_metric: str = "average_turnover"
    ranking_direction: str = "descending"
    refresh_frequency: str = "monthly"
    benchmark: str = "0050"
    exclude_suspended_in_window: bool = True
    exclude_suspended_on_selection_date: bool = True
    min_traded_sessions: int | None = None
    confirmed_suspension_turnover: float = 0.0
    unknown_missing_policy: Literal["exclude"] = "exclude"
    max_continuity_gap_sessions: int = 60
    same_issuer_max_halt_gap_sessions: int = 250
    policy_name: str = "strict"
    liquidity: LiquidityPolicyConfig | None = None

    def effective_liquidity(self) -> LiquidityPolicyConfig:
        """Resolve effective liquidity/suspension settings without losing backward compat."""
        if self.liquidity is not None:
            return self.liquidity
        return LiquidityPolicyConfig(
            policy_name=self.policy_name,
            lookback_sessions=self.turnover_lookback_sessions,
            min_average_turnover=self.minimum_average_turnover,
            min_traded_sessions=self.min_traded_sessions,
            exclude_suspended_on_selection_date=self.exclude_suspended_on_selection_date,
            exclude_suspended_in_window=self.exclude_suspended_in_window,
            confirmed_suspension_turnover=self.confirmed_suspension_turnover,
            unknown_missing_policy=self.unknown_missing_policy,
            max_continuity_gap_sessions=self.max_continuity_gap_sessions,
            same_issuer_max_halt_gap_sessions=self.same_issuer_max_halt_gap_sessions,
        )

    @classmethod
    def alternative_suspension_policy(cls, **overrides: Any) -> HistoricalUniverseConfig:
        """Construct the documented EXP002A.2 alternative suspension policy."""
        params: dict[str, Any] = {
            "policy_name": "alternative_min18_traded",
            "exclude_suspended_in_window": False,
            "exclude_suspended_on_selection_date": True,
            "min_traded_sessions": 18,
            "confirmed_suspension_turnover": 0.0,
            "unknown_missing_policy": "exclude",
        }
        params.update(overrides)
        return cls(**params)

    @field_validator("markets")
    @classmethod
    def _upper_markets(cls, v: list[str]) -> list[str]:
        cleaned = [str(m).strip().upper() for m in v if str(m).strip()]
        if not cleaned:
            raise ValueError("markets must be non-empty")
        return cleaned

    @field_validator(
        "universe_size",
        "minimum_listing_sessions",
        "turnover_lookback_sessions",
        "max_continuity_gap_sessions",
        "same_issuer_max_halt_gap_sessions",
    )
    @classmethod
    def _positive_int(cls, v: int) -> int:
        if v <= 0:
            raise ValueError("integer threshold must be > 0")
        return v

    @field_validator(
        "minimum_raw_close",
        "minimum_average_turnover",
        "confirmed_suspension_turnover",
    )
    @classmethod
    def _non_negative_float(cls, v: float) -> float:
        if v < 0.0:
            raise ValueError("numeric threshold must be >= 0")
        return float(v)

    @field_validator("ranking_direction")
    @classmethod
    def _valid_direction(cls, v: str) -> str:
        val = v.strip().lower()
        if val not in ("descending", "ascending"):
            raise ValueError("ranking_direction must be 'descending' or 'ascending'")
        return val


@dataclass(frozen=True)
class SelectionPeriod:
    """One monthly selection date and its next-session effective application window."""

    month_key: str
    selection_date: date
    as_of: datetime
    effective_start_date: date | None
    effective_end_date: date | None


@dataclass(frozen=True)
class HistoricalUniverseResult:
    """Structured outputs produced by ``build_historical_universe()``."""

    membership_df: pd.DataFrame
    rankings_df: pd.DataFrame
    exclusions_df: pd.DataFrame
    coverage_summary_df: pd.DataFrame
    validation_summary: dict[str, Any]


def _timestamp_to_utc_ns(ts: datetime | pd.Timestamp | str) -> int:
    """Convert a scalar timestamp to UTC epoch nanoseconds (unit-explicit, pre-1970 safe).

    Naive datetimes are interpreted in ``Asia/Taipei`` (canonical market timezone).
    Never depends on implicit pandas datetime dtype units (``s``/``ms``/``us``/``ns``).
    """
    t = pd.Timestamp(ts)
    if pd.isna(t):
        raise ValueError("Cannot convert NaT/NaN timestamp to UTC nanoseconds")
    if t.tzinfo is None:
        t = t.tz_localize(TAIPEI_TZ)
    return int(t.tz_convert("UTC").as_unit("ns").value)


def _series_to_utc_ns(series: pd.Series) -> tuple[np.ndarray, np.ndarray]:
    """Convert a timestamp Series to ``(utc_ns_int64, is_valid_bool)``.

    Explicitly normalizes all datetime resolutions (``s``/``ms``/``us``/``ns``) to UTC
    nanoseconds so comparisons against ``_timestamp_to_utc_ns(as_of)`` are exact.
    - Tz-aware dtypes use a vectorized ``tz_convert("UTC").as_unit("ns")`` fast path.
    - Naive ``datetime64`` dtypes are localized as ``Asia/Taipei`` before UTC conversion.
    - Mixed object/string series handle heterogeneous UTC / ``Asia/Taipei`` / naive values.
    - ``NaT`` / ``None`` / unparseable entries yield ``is_valid=False`` (never pass PIT guard).
    - Pre-1970 valid timestamps yield negative epoch nanoseconds with ``is_valid=True``.
    """
    n = len(series)
    if n == 0:
        return np.empty(0, dtype=np.int64), np.empty(0, dtype=bool)

    invalid_sentinel = np.iinfo(np.int64).min
    dtype = series.dtype

    if isinstance(dtype, pd.DatetimeTZDtype):
        ts_utc = series.dt.tz_convert("UTC").dt.as_unit("ns")
        valid = ts_utc.notna().to_numpy(dtype=bool)
        raw_vals = ts_utc.to_numpy(dtype="datetime64[ns]").view(np.int64)
        ns_arr = np.where(valid, raw_vals, invalid_sentinel).astype(np.int64, copy=False)
        return ns_arr, valid

    if pd.api.types.is_datetime64_any_dtype(dtype):
        ts_loc = series.dt.tz_localize(TAIPEI_TZ).dt.tz_convert("UTC").dt.as_unit("ns")
        valid = ts_loc.notna().to_numpy(dtype=bool)
        raw_vals = ts_loc.to_numpy(dtype="datetime64[ns]").view(np.int64)
        ns_arr = np.where(valid, raw_vals, invalid_sentinel).astype(np.int64, copy=False)
        return ns_arr, valid

    # Mixed object / string path: convert element-by-element to preserve per-row timezones
    ns_out = np.full(n, invalid_sentinel, dtype=np.int64)
    valid_out = np.zeros(n, dtype=bool)
    for i, val in enumerate(series.tolist()):
        if val is None:
            continue
        try:
            if pd.isna(val):
                continue
        except (TypeError, ValueError):
            pass
        try:
            t = pd.Timestamp(val)
            if pd.isna(t):
                continue
            if t.tzinfo is None:
                t = t.tz_localize(TAIPEI_TZ)
            ns_out[i] = int(t.tz_convert("UTC").as_unit("ns").value)
            valid_out[i] = True
        except (TypeError, ValueError):
            continue
    return ns_out, valid_out


def _to_date(val: Any) -> date | None:
    if val is None or pd.isna(val):
        return None
    if isinstance(val, pd.Timestamp):
        return val.date()
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    text = str(val).strip()
    if not text or text.lower() in ("nat", "none", "nan"):
        return None
    return date.fromisoformat(text[:10])


def compute_monthly_selection_schedule(
    calendar_dates: Sequence[date],
    *,
    target_months: Sequence[str] | None = None,
) -> list[SelectionPeriod]:
    """Identify the last exchange trading session of each month and its next-session effective date.

    If ``target_months`` (e.g. ``["2024-06"]``) is supplied, returns only those months
    while still computing ``effective_start_date`` from the full ``calendar_dates``.
    """
    ordered = sorted({_to_date(d) for d in calendar_dates if _to_date(d) is not None})
    if not ordered:
        return []

    last_by_month: dict[str, tuple[int, date]] = {}
    for idx, d in enumerate(ordered):
        mk = f"{d.year:04d}-{d.month:02d}"
        last_by_month[mk] = (idx, d)

    month_keys = sorted(last_by_month.keys())
    target_set = set(target_months) if target_months is not None else None
    periods: list[SelectionPeriod] = []

    for pos, mk in enumerate(month_keys):
        if target_set is not None and mk not in target_set:
            continue
        sel_idx, sel_date = last_by_month[mk]
        eff_start = ordered[sel_idx + 1] if (sel_idx + 1) < len(ordered) else None
        if pos + 1 < len(month_keys):
            _, next_sel = last_by_month[month_keys[pos + 1]]
            eff_end = next_sel
        else:
            eff_end = ordered[-1] if eff_start is not None else None
        periods.append(
            SelectionPeriod(
                month_key=mk,
                selection_date=sel_date,
                as_of=datetime.combine(sel_date, SELECTION_CUTOFF_TIME, tzinfo=TAIPEI_TZ),
                effective_start_date=eff_start,
                effective_end_date=eff_end,
            )
        )
    return periods


def _resolve_pit_security_master(
    security_master_df: pd.DataFrame | None,
    *,
    selection_date: date,
    as_of: datetime,
    conflict_log: list[dict[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Build deterministic point-in-time security metadata map with future delistings masked.

    Guarantees input row permutation invariance via full total-order ``mergesort``
    and explicit source precedence, while recording same-``effective_date`` conflicts.
    Also preserves ``prior_delisting_dates`` so ticker-reuse sessions belonging to a
    delisted predecessor can never leak into a new issuer sharing the same symbol.
    """
    if security_master_df is None or security_master_df.empty:
        return {}

    sm = security_master_df.copy()
    sm["symbol"] = sm["symbol"].astype(str).str.strip()
    if "market" in sm.columns:
        sm["_mkt_norm"] = sm["market"].fillna("").astype(str).str.strip().str.upper()
    else:
        sm["_mkt_norm"] = ""
    if "source" in sm.columns:
        sm["_src_norm"] = sm["source"].fillna("").astype(str).str.strip()
    else:
        sm["_src_norm"] = ""
    sm["_src_rank"] = [_master_source_rank(s) for s in sm["_src_norm"].tolist()]
    sm["_eff_date"] = (
        [_to_date(v) for v in sm["effective_date"].tolist()]
        if "effective_date" in sm.columns
        else [None] * len(sm)
    )
    sm["_eff_key"] = [d.isoformat() if d is not None else "" for d in sm["_eff_date"]]

    if "available_at" in sm.columns:
        avail_ns, avail_valid = _series_to_utc_ns(sm["available_at"])
        as_of_ns = _timestamp_to_utc_ns(as_of)
        sm["_avail_key"] = avail_ns
        sm = sm.loc[avail_valid & (avail_ns <= as_of_ns)].copy()
    else:
        sm["_avail_key"] = 0

    if "effective_date" in sm.columns and not sm.empty:
        sm = sm.loc[[d is None or d <= selection_date for d in sm["_eff_date"].tolist()]].copy()

    if sm.empty:
        return {}

    # Total-order deterministic sort: higher authority source LAST so it wins updates on same date
    for col, tmp in (
        ("listing_date", "_lst_k"),
        ("delisting_date", "_del_k"),
        ("security_type", "_st_k"),
        ("industry", "_ind_k"),
        ("name", "_nm_k"),
    ):
        if col in sm.columns:
            sm[tmp] = sm[col].fillna("").astype(str).str.strip()
        else:
            sm[tmp] = ""

    # Sort chronologically by effective_date ASC; within same effective_date, sort lower-authority
    # sources first (-_src_rank ASC -> rank 3 before rank 0) so highest-authority source wins!
    sm["_src_apply_order"] = -sm["_src_rank"]
    sm = sm.sort_values(
        by=[
            "symbol",
            "_eff_key",
            "_src_apply_order",
            "_avail_key",
            "_mkt_norm",
            "_src_norm",
            "_st_k",
            "_ind_k",
            "_nm_k",
            "_lst_k",
            "_del_k",
        ],
        kind="mergesort",
    )

    out: dict[str, dict[str, Any]] = {}
    seen_same_eff: dict[tuple[str, str], dict[str, Any]] = {}

    for rec in sm.to_dict(orient="records"):
        sym = str(rec.get("symbol", "")).strip()
        if not sym:
            continue
        eff_key = str(rec.get("_eff_key") or "")
        lst = _to_date(rec.get("listing_date"))
        raw_delist = _to_date(rec.get("delisting_date"))
        # CRITICAL PIT GUARD: mask future delistings so they cannot leak into selection_date
        delist = raw_delist if (raw_delist is not None and raw_delist <= selection_date) else None
        mkt = str(rec.get("_mkt_norm") or "").upper()
        stype = str(rec.get("security_type") or "").strip().lower()
        ind = normalize_industry_label(rec.get("industry") or "UNKNOWN")
        name = str(rec.get("name") or "").strip()
        src = str(rec.get("_src_norm") or "")

        # Record conflict diagnostics if multiple rows share (symbol, effective_date)
        eff_pair = (sym, eff_key)
        prev_eff = seen_same_eff.get(eff_pair)
        if prev_eff is not None and conflict_log is not None:
            diffs: list[str] = []
            if prev_eff["market"] != mkt and mkt and prev_eff["market"]:
                diffs.append(f"market:{prev_eff['market']}->{mkt}")
            if prev_eff["security_type"] != stype and stype and prev_eff["security_type"]:
                diffs.append(f"security_type:{prev_eff['security_type']}->{stype}")
            if prev_eff["listing_date"] != lst:
                diffs.append(f"listing_date:{prev_eff['listing_date']}->{lst}")
            if prev_eff["delisting_date"] != delist:
                diffs.append(f"delisting_date:{prev_eff['delisting_date']}->{delist}")
            if diffs:
                conflict_log.append(
                    {
                        "type": "security_master_same_effective_date",
                        "symbol": sym,
                        "effective_date": eff_key,
                        "prev_source": prev_eff["source"],
                        "winner_source": src,
                        "diffs": diffs,
                    }
                )
        seen_same_eff[eff_pair] = {
            "market": mkt,
            "security_type": stype,
            "listing_date": lst,
            "delisting_date": delist,
            "source": src,
        }

        prev = out.get(sym)
        prior_delists: list[date] = list(prev["prior_delisting_dates"]) if prev else []
        if delist is not None and delist < selection_date and delist not in prior_delists:
            prior_delists.append(delist)

        # Preserve earliest verified official listing_date across continuous market transitions
        # (e.g. TPEX -> TWSE), but NEVER carry listing_date across a historical ticker reuse
        # where the prior issuer had already delisted before the new issuer's listing_date.
        is_active_relist = False
        if prev is not None:
            prev_delist = prev.get("delisting_date")
            if prev_delist is not None and lst is not None and lst > prev_delist:
                is_active_relist = True
            elif (
                not is_active_relist
                and prev.get("listing_date") is not None
                and (lst is None or prev["listing_date"] < lst)
            ):
                lst = prev["listing_date"]
            # If the new row is a lower-authority enrichment row without delisting info,
            # do not erase a known delisting on the exact same issuer unless active relist
            if (
                delist is None
                and prev_delist is not None
                and not is_active_relist
                and _master_source_rank(src) > _master_source_rank(prev.get("source"))
            ):
                delist = prev_delist
            if not name:
                name = prev["name"]
            if ind == "UNKNOWN":
                ind = prev["industry"]
            if not mkt:
                mkt = prev["market"]
            if not stype:
                stype = prev["security_type"]

        # Track whether the symbol has a known active predecessor delisting before this issuer
        reused_after_delist: date | None = None
        if prev is not None and prev.get("reused_after_delist_date") is not None:
            reused_after_delist = prev["reused_after_delist_date"]
        if is_active_relist and prev is not None and prev.get("delisting_date") is not None:
            prev_d = prev["delisting_date"]
            if reused_after_delist is None or prev_d > reused_after_delist:
                reused_after_delist = prev_d

        out[sym] = {
            "symbol": sym,
            "name": name,
            "market": mkt,
            "security_type": stype,
            "industry": ind,
            "listing_date": lst,
            "delisting_date": delist,
            "prior_delisting_dates": prior_delists,
            "reused_after_delist_date": reused_after_delist,
            "source": src,
        }
    return out


def _compute_continuous_evidence_sessions_with_diag(
    cal_positions: np.ndarray,
    *,
    sel_pos_exclusive: int,
    min_allowed_cal_pos: int,
    max_gap_sessions: int,
    names: Sequence[str] | np.ndarray | None = None,
    same_issuer_max_halt_gap_sessions: int | None = None,
) -> tuple[int, int | None, bool, bool]:
    """Count continuous eligible market sessions ending at or before ``sel_pos_exclusive - 1``.

    Returns ``(continuous_count, segment_first_cal_pos, had_break, bridged_long_halt)``.
    - Restricts positions strictly to ``[min_allowed_cal_pos, sel_pos_exclusive)`` so
      sessions belonging to a delisted predecessor under the same ticker never bleed in.
    - Walks backwards from the latest observed session:
      * Gaps ``<= max_gap_sessions`` are continuous (normal halts & TPEx->TWSE transfers).
      * Gaps ``max_gap_sessions < gap <= same_issuer_max_halt_gap_sessions`` are bridged
        ONLY when PIT-observed issuer names at both gap boundaries are non-empty and
        identical (preserving single-issuer long suspensions while breaking on ticker
        reuse / name change / missing name).
      * Gaps exceeding ``same_issuer_max_halt_gap_sessions`` (or when names are absent)
        break continuity conservatively.
    """
    if cal_positions.size == 0:
        return 0, None, False, False

    hi = int(np.searchsorted(cal_positions, sel_pos_exclusive, side="left"))
    lo = int(np.searchsorted(cal_positions, min_allowed_cal_pos, side="left"))
    if hi <= lo:
        return 0, None, lo > 0, False

    arr = cal_positions[lo:hi]
    if arr.size == 1:
        return 1, int(arr[0]), lo > 0, False

    eff_long_cap = (
        int(same_issuer_max_halt_gap_sessions)
        if same_issuer_max_halt_gap_sessions is not None
        and same_issuer_max_halt_gap_sessions > max_gap_sessions
        else None
    )
    name_slice = names[lo:hi] if names is not None else None
    bridged_long_halt = False
    seg_start = 0

    for k in range(arr.size - 2, -1, -1):
        gap = int(arr[k + 1] - arr[k])
        if gap <= max_gap_sessions:
            continue
        if eff_long_cap is not None and gap <= eff_long_cap and name_slice is not None:
            left_nm = str(name_slice[k] if name_slice[k] is not None else "").strip()
            right_nm = str(name_slice[k + 1] if name_slice[k + 1] is not None else "").strip()
            if left_nm and right_nm and left_nm == right_nm:
                bridged_long_halt = True
                continue
        seg_start = k + 1
        return int(arr.size - seg_start), int(arr[seg_start]), True, bridged_long_halt

    return int(arr.size), int(arr[0]), lo > 0, bridged_long_halt


def _compute_continuous_evidence_sessions(
    cal_positions: np.ndarray,
    *,
    sel_pos_exclusive: int,
    min_allowed_cal_pos: int,
    max_gap_sessions: int,
    names: Sequence[str] | np.ndarray | None = None,
    same_issuer_max_halt_gap_sessions: int | None = None,
) -> tuple[int, int | None, bool]:
    """Count continuous eligible market sessions ending at or before ``sel_pos_exclusive - 1``.

    Backward-compatible 3-tuple wrapper around
    ``_compute_continuous_evidence_sessions_with_diag()``.
    """
    cnt, first_pos, had_break, _ = _compute_continuous_evidence_sessions_with_diag(
        cal_positions,
        sel_pos_exclusive=sel_pos_exclusive,
        min_allowed_cal_pos=min_allowed_cal_pos,
        max_gap_sessions=max_gap_sessions,
        names=names,
        same_issuer_max_halt_gap_sessions=same_issuer_max_halt_gap_sessions,
    )
    return cnt, first_pos, had_break


def _assess_listing_sessions_pit(
    *,
    official_listing_date: date | None,
    evidence_observed_sessions: int,
    calendar_dates: Sequence[date],
    selection_date: date,
    minimum_listing_sessions: int,
    segment_first_date: date | None = None,
) -> tuple[str, int | None, str]:
    """Return ``(eligibility_status, listing_sessions_estimate, provenance)``.

    EXP002A-AUD-001 repair:
    Continuous TWSE+TPEx exchange tape evidence within the same economic issuer segment
    is treated as cumulative eligible listing history. A later board-transfer date in
    ``t187ap03_L`` (e.g., TPEx -> TWSE or Innovation -> Main board) MUST NOT reset a
    security's listing age to zero!

    Statuses:
    - ``KNOWN_ELIGIBLE``: Proven >= ``minimum_listing_sessions`` eligible exchange sessions.
    - ``KNOWN_INELIGIBLE``: Proven < ``minimum_listing_sessions`` eligible exchange sessions.
    - ``UNKNOWN``: Neither official IPO date nor observed history suffices to prove eligibility.
    """
    sel_pos = bisect_right(calendar_dates, selection_date)

    # 1. Cumulative continuous in-scope tape evidence proves >= threshold regardless of board move
    if evidence_observed_sessions >= minimum_listing_sessions:
        if official_listing_date is not None and calendar_dates:
            if official_listing_date > selection_date:
                # Future board-transfer date (e.g. post-selection TPEx -> TWSE transfer!)
                return (
                    "KNOWN_ELIGIBLE",
                    evidence_observed_sessions,
                    "EVIDENCE_CONTINUOUS_LISTING_OVERRIDES_BOARD_TRANSFER",
                )
            if official_listing_date >= calendar_dates[0]:
                start_pos = bisect_left(calendar_dates, official_listing_date)
                official_sessions = max(0, sel_pos - start_pos)
                if official_sessions < minimum_listing_sessions:
                    return (
                        "KNOWN_ELIGIBLE",
                        evidence_observed_sessions,
                        "EVIDENCE_CONTINUOUS_LISTING_OVERRIDES_BOARD_TRANSFER",
                    )
                return (
                    "KNOWN_ELIGIBLE",
                    max(official_sessions, evidence_observed_sessions),
                    "OFFICIAL_IPO_EXACT",
                )
            return (
                "KNOWN_ELIGIBLE",
                max(sel_pos, evidence_observed_sessions),
                "OFFICIAL_IPO_LOWER_BOUND",
            )
        return "KNOWN_ELIGIBLE", evidence_observed_sessions, "EVIDENCE_LOWER_BOUND"

    # 2. Fewer than threshold continuous sessions observed on tape
    if official_listing_date is not None:
        # Detect board transfer when observed in-scope tape predates official_listing_date
        if segment_first_date is not None and segment_first_date < official_listing_date:
            if calendar_dates and segment_first_date > calendar_dates[0]:
                seg_start_pos = bisect_left(calendar_dates, segment_first_date)
                cum_sessions = max(0, sel_pos - seg_start_pos)
                status = (
                    "KNOWN_ELIGIBLE"
                    if cum_sessions >= minimum_listing_sessions
                    else "KNOWN_INELIGIBLE"
                )
                return status, cum_sessions, "EVIDENCE_BOARD_TRANSFER_CUMULATIVE_EXACT"
            return (
                "UNKNOWN",
                evidence_observed_sessions,
                "UNKNOWN_BOARD_TRANSFER_INSUFFICIENT_HISTORY",
            )

        if official_listing_date > selection_date:
            return "KNOWN_INELIGIBLE", 0, "OFFICIAL_IPO_PRE_LISTING"
        if calendar_dates and official_listing_date >= calendar_dates[0]:
            start_pos = bisect_left(calendar_dates, official_listing_date)
            exact_sessions = max(0, sel_pos - start_pos)
            status = (
                "KNOWN_ELIGIBLE"
                if exact_sessions >= minimum_listing_sessions
                else "KNOWN_INELIGIBLE"
            )
            return status, exact_sessions, "OFFICIAL_IPO_EXACT"
        # Official listing_date predates calendar_dates[0]
        if sel_pos >= minimum_listing_sessions:
            return "KNOWN_ELIGIBLE", sel_pos, "OFFICIAL_IPO_LOWER_BOUND"
        return "UNKNOWN", sel_pos, "CALENDAR_TOO_SHORT"

    # 3. Official listing_date is None and tape evidence < minimum_listing_sessions
    return "UNKNOWN", evidence_observed_sessions, "UNKNOWN_MISSING_IPO"


def build_historical_universe(
    daily_prices_df: pd.DataFrame,
    calendar_dates: Sequence[date],
    security_master_df: pd.DataFrame | None,
    config: HistoricalUniverseConfig,
    *,
    target_months: Sequence[str] | None = None,
) -> HistoricalUniverseResult:
    """Construct point-in-time monthly dynamic universes from market-wide daily quotes.

    Guarantees:
    - Strict PIT isolation: prices with ``date > selection_date`` or ``available_at > as_of``
      and future delistings (``delisting_date > selection_date``) are invisible.
    - Cumulative continuous TWSE+TPEx listing age across board transfers, isolated from
      historical ticker-reuse predecessors.
    - Configurable strict vs alternative suspension policies using fixed lookback denominator.
    - Input row permutation invariance via deterministic total-order ``mergesort``.
    - Never silently relaxes filters when fewer than ``universe_size`` securities qualify.
    """
    ordered_cal = sorted({_to_date(d) for d in calendar_dates if _to_date(d) is not None})
    cal_pos_map: dict[date, int] = {d: i for i, d in enumerate(ordered_cal)}
    periods = compute_monthly_selection_schedule(ordered_cal, target_months=target_months)
    allowed_markets = frozenset(config.markets)
    allowed_sec_types = frozenset(t.strip().lower() for t in config.security_types)
    liq = config.effective_liquidity()
    lookback_n = liq.lookback_sessions
    min_avg_turn = liq.min_average_turnover

    if daily_prices_df.empty or not periods:
        return HistoricalUniverseResult(
            membership_df=pd.DataFrame(),
            rankings_df=pd.DataFrame(),
            exclusions_df=pd.DataFrame(),
            coverage_summary_df=pd.DataFrame(),
            validation_summary={
                "selection_dates": 0,
                "provisional_months": 0,
                "policy_name": liq.policy_name,
            },
        )

    # Pre-normalize prices ONCE outside the monthly loop
    px = daily_prices_df.copy()
    if pd.api.types.is_datetime64_any_dtype(px["date"]):
        px_dates = px["date"].dt.date
    else:
        px_dates = pd.Series([_to_date(v) for v in px["date"].tolist()], index=px.index)
    px["_date"] = px_dates
    px["_cal_pos"] = px["_date"].map(cal_pos_map)
    px["symbol"] = px["symbol"].astype(str).str.strip()
    px["market"] = px["market"].astype(str).str.strip().str.upper()

    if "source" in px.columns:
        px["_src_norm"] = px["source"].fillna("").astype(str).str.strip()
    else:
        px["_src_norm"] = ""
    px["_src_rank"] = [_price_source_rank(s) for s in px["_src_norm"].tolist()]
    px["_in_scope"] = px["market"].isin(allowed_markets)

    if "trading_status" in px.columns:
        px["_status_norm"] = px["trading_status"].fillna("").astype(str).str.strip().str.upper()
    else:
        px["_status_norm"] = TradingStatus.TRADING.value

    px["_close_num"] = pd.to_numeric(px["close"], errors="coerce")
    px["_turn_num"] = pd.to_numeric(px["turnover"], errors="coerce")
    px["_vol_num"] = (
        pd.to_numeric(px["volume"], errors="coerce")
        if "volume" in px.columns
        else pd.Series(np.nan, index=px.index)
    )
    if "name" in px.columns:
        px["_name_norm"] = px["name"].fillna("").astype(str).str.strip()
    else:
        px["_name_norm"] = ""

    has_avail = "available_at" in px.columns
    if has_avail:
        avail_ns_arr, avail_valid_arr = _series_to_utc_ns(px["available_at"])
        px["_avail_ns"] = avail_ns_arr
        px["_avail_valid"] = avail_valid_arr
    else:
        px["_avail_ns"] = 0
        px["_avail_valid"] = True

    # Keep only rows with valid date for date-sorted slicing
    px = px.loc[px["_date"].notna()].copy()
    px["_date_int"] = [int(d.strftime("%Y%m%d")) for d in px["_date"].tolist()]

    # Total-order deterministic sort by (_date_int ASC, _in_scope DESC, _src_rank ASC, ...)
    # so duplicate resolution is 100% invariant to input row permutation.
    px = px.sort_values(
        by=[
            "_date_int",
            "symbol",
            "_in_scope",
            "_src_rank",
            "market",
            "_avail_ns",
            "_src_norm",
            "_turn_num",
            "_close_num",
            "_vol_num",
            "_status_norm",
            "_name_norm",
        ],
        ascending=[True, True, False, True, True, False, True, False, False, False, True, True],
        na_position="last",
        kind="mergesort",
    ).reset_index(drop=True)

    # Global duplicate & conflict diagnostics on daily prices (for auditability)
    dup_mask = px.duplicated(subset=["_date_int", "symbol"], keep=False)
    duplicate_price_rows = int(dup_mask.sum())
    price_conflict_samples: list[dict[str, Any]] = []
    conflicting_price_keys = 0
    if duplicate_price_rows > 0:
        dup_df = px.loc[
            dup_mask,
            ["_date", "symbol", "market", "_src_norm", "_close_num", "_turn_num", "_status_norm"],
        ]
        for (d_val, sym_val), grp in dup_df.groupby(["_date", "symbol"], sort=True):
            c_vals = grp["_close_num"].round(6).fillna(-1.0).nunique()
            t_vals = grp["_turn_num"].round(2).fillna(-1.0).nunique()
            s_vals = grp["_status_norm"].nunique()
            if c_vals > 1 or t_vals > 1 or s_vals > 1:
                conflicting_price_keys += 1
                if len(price_conflict_samples) < 25:
                    price_conflict_samples.append(
                        {
                            "date": d_val.isoformat(),
                            "symbol": str(sym_val),
                            "rows": len(grp),
                            "winner_market": str(grp.iloc[0]["market"]),
                            "winner_source": str(grp.iloc[0]["_src_norm"]),
                            "markets": grp["market"].tolist(),
                            "sources": grp["_src_norm"].tolist(),
                        }
                    )

    date_int_arr = px["_date_int"].to_numpy(dtype=np.int64)
    # PIT-first listing-evidence index (AUDIT-EXP002A2-002):
    # Separate globally unique (symbol, _date_int) keys (fast vectorized path) from
    # duplicate (symbol, _date_int) keys (resolved strictly AFTER per-month PIT filter
    # so future revisions can NEVER erase historical sessions or alter market scope).
    cal_valid_px = px.loc[px["_cal_pos"].notna()]
    global_dup_key_mask = cal_valid_px.duplicated(subset=["symbol", "_date_int"], keep=False)

    unique_in_scope = cal_valid_px.loc[(~global_dup_key_mask) & cal_valid_px["_in_scope"]]
    sym_ev_index: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = {}
    if not unique_in_scope.empty:
        sym_sorted = unique_in_scope.sort_values(by=["symbol", "_cal_pos"], kind="mergesort")
        syms_arr = sym_sorted["symbol"].to_numpy()
        cpos_arr = sym_sorted["_cal_pos"].to_numpy(dtype=np.int64)
        av_arr = sym_sorted["_avail_ns"].to_numpy(dtype=np.int64)
        avv_arr = sym_sorted["_avail_valid"].to_numpy(dtype=bool)
        nm_arr = sym_sorted["_name_norm"].to_numpy()
        change_idx = np.flatnonzero(syms_arr[1:] != syms_arr[:-1]) + 1
        starts = np.concatenate(([0], change_idx))
        ends = np.concatenate((change_idx, [len(syms_arr)]))
        for s_i, e_i in zip(starts, ends, strict=True):
            sym_ev_index[str(syms_arr[s_i])] = (
                cpos_arr[s_i:e_i],
                av_arr[s_i:e_i],
                avv_arr[s_i:e_i],
                nm_arr[s_i:e_i],
            )

    # Duplicate keys keep ALL rows (already in deterministic total-order sort order from px)
    # so each selection month performs: PIT filter -> revision dedup -> in-scope check.
    dup_ev_by_sym: dict[str, pd.DataFrame] = {}
    if bool(global_dup_key_mask.any()):
        dup_rows = cal_valid_px.loc[
            global_dup_key_mask,
            [
                "symbol",
                "_date_int",
                "_cal_pos",
                "_avail_ns",
                "_avail_valid",
                "_in_scope",
                "_name_norm",
            ],
        ]
        for sym_k, grp in dup_rows.groupby("symbol", sort=False):
            dup_ev_by_sym[str(sym_k)] = grp

    membership_rows: list[dict[str, Any]] = []
    ranking_rows: list[dict[str, Any]] = []
    exclusion_rows: list[dict[str, Any]] = []
    coverage_rows: list[dict[str, Any]] = []
    sm_conflict_log: list[dict[str, Any]] = []

    provisional_months = 0
    total_selected = 0

    for period in periods:
        sel_date = period.selection_date
        sel_date_int = int(sel_date.strftime("%Y%m%d"))
        as_of = period.as_of
        as_of_ns = _timestamp_to_utc_ns(as_of)

        # 1. Exact lookback window of exchange trading sessions ending on sel_date
        sel_pos = bisect_right(ordered_cal, sel_date)
        window_start_pos = sel_pos - lookback_n
        if window_start_pos < 0:
            window_dates: list[date] = ordered_cal[:sel_pos]
            window_calendar_complete = False
        else:
            window_dates = ordered_cal[window_start_pos:sel_pos]
            window_calendar_complete = len(window_dates) == lookback_n
        win_start_int = int(window_dates[0].strftime("%Y%m%d")) if window_dates else sel_date_int
        window_date_set = set(window_dates)

        # 2. Fast searchsorted slice for window & selection date + strict PIT available_at check
        w_lo = int(np.searchsorted(date_int_arr, win_start_int, side="left"))
        w_hi = int(np.searchsorted(date_int_arr, sel_date_int, side="right"))
        win_slice = px.iloc[w_lo:w_hi]
        if has_avail:
            win_slice = win_slice.loc[
                win_slice["_avail_valid"] & (win_slice["_avail_ns"] <= as_of_ns)
            ]
        win_px = win_slice.loc[win_slice["_date"].isin(window_date_set)]

        s_lo = int(np.searchsorted(date_int_arr, sel_date_int, side="left"))
        sel_slice = px.iloc[s_lo:w_hi]
        if has_avail:
            sel_slice = sel_slice.loc[
                sel_slice["_avail_valid"] & (sel_slice["_avail_ns"] <= as_of_ns)
            ]
        sel_day_px = sel_slice

        # 3. PIT security master (future delistings masked; deterministic total-order!)
        sm_pit = _resolve_pit_security_master(
            security_master_df,
            selection_date=sel_date,
            as_of=as_of,
            conflict_log=sm_conflict_log if len(sm_conflict_log) < 100 else None,
        )

        # 4. Observed securities on selection_date (or appearing inside window)
        observed_syms = sorted(
            set(sel_day_px["symbol"].unique().tolist()) | set(win_px["symbol"].unique().tolist())
        )

        # 5. Deterministic selection-date rows (already total-order sorted -> keep="first")
        sel_by_sym: dict[str, dict[str, Any]] = {}
        if not sel_day_px.empty:
            for rec in sel_day_px.drop_duplicates(subset=["symbol"], keep="first").to_dict(
                orient="records"
            ):
                sel_by_sym[str(rec["symbol"])] = rec

        # 6. Per-symbol window stats over in-scope markets (preserving TPEX -> TWSE continuity!)
        win_in_scope = win_px.loc[win_px["_in_scope"]]
        win_stats: dict[str, dict[str, Any]] = {}
        if not win_in_scope.empty:
            # Already total-order sorted -> keep="first" guarantees deterministic winner
            win_dedup = win_in_scope.drop_duplicates(subset=["symbol", "_date_int"], keep="first")
            statuses = win_dedup["_status_norm"]
            turn_arr = win_dedup["_turn_num"].to_numpy(dtype=float, na_value=np.nan)
            close_arr = win_dedup["_close_num"].to_numpy(dtype=float, na_value=np.nan)

            is_susp = (statuses == TradingStatus.SUSPENDED.value).to_numpy()
            is_no_trade = (statuses == TradingStatus.NO_TRADE.value).to_numpy()
            is_unknown = (statuses == TradingStatus.UNKNOWN.value).to_numpy()
            turn_valid = np.isfinite(turn_arr)
            # Traded session: TRADING status with finite turnover & positive close
            is_traded = (
                (statuses == TradingStatus.TRADING.value).to_numpy()
                & turn_valid
                & np.isfinite(close_arr)
                & (close_arr > 0.0)
            )
            # Turnover contribution:
            # - Confirmed SUSPENDED rows contribute configured confirmed_suspension_turnover (0.0)
            # - Valid non-suspended non-unknown rows contribute their actual turnover
            turn_contrib = np.where(
                is_susp,
                liq.confirmed_suspension_turnover,
                np.where(turn_valid & (~is_unknown), turn_arr, 0.0),
            )
            # Known/accounted turnover day: valid turnover (non-unknown) OR confirmed suspended
            is_accounted_day = (turn_valid & (~is_unknown)) | is_susp

            agg_frame = pd.DataFrame(
                {
                    "symbol": win_dedup["symbol"].to_numpy(),
                    "_date_int": win_dedup["_date_int"].to_numpy(),
                    "market": win_dedup["market"].to_numpy(),
                    "name": win_dedup["_name_norm"].to_numpy(),
                    "turn_valid": turn_valid.astype(np.int64),
                    "accounted_day": is_accounted_day.astype(np.int64),
                    "turn_contrib": turn_contrib,
                    "is_susp": is_susp.astype(np.int64),
                    "is_no_trade": is_no_trade.astype(np.int64),
                    "is_unknown": is_unknown.astype(np.int64),
                    "is_traded": is_traded.astype(np.int64),
                }
            )
            grouped = agg_frame.groupby("symbol", sort=False).agg(
                observed_days=("_date_int", "nunique"),
                valid_turnover_days=("turn_valid", "sum"),
                accounted_days=("accounted_day", "sum"),
                turnover_sum=("turn_contrib", "sum"),
                suspended_days=("is_susp", "sum"),
                no_trade_days=("is_no_trade", "sum"),
                unknown_days=("is_unknown", "sum"),
                traded_days=("is_traded", "sum"),
                n_markets=("market", "nunique"),
                last_name=("name", "last"),
            )
            for sym_k, row in grouped.iterrows():
                win_stats[str(sym_k)] = row.to_dict()

        # Counters for per-selection-date diagnostics
        c_etf = 0
        c_pref = 0
        c_non_equity = 0
        c_delisted = 0
        c_out_of_market = 0
        c_insuff_listing = 0
        c_unknown_listing = 0
        c_insuff_price = 0
        c_missing_turnover = 0
        c_suspended_win = 0
        c_suspended_sel = 0
        c_insuff_traded = 0
        c_below_price = 0
        c_below_liquidity = 0

        eligible_candidates: list[dict[str, Any]] = []

        for sym in observed_syms:
            sm_rec = sm_pit.get(sym)
            sel_rec = sel_by_sym.get(sym)
            wstat = win_stats.get(sym)

            raw_name = (
                (sel_rec.get("_name_norm") if sel_rec else None)
                or (sm_rec.get("name") if sm_rec else None)
                or (wstat.get("last_name") if wstat else "")
                or ""
            )
            name = str(raw_name).strip()
            market_on_sel = (
                str(sel_rec["market"]).upper()
                if sel_rec is not None
                else (
                    str(sm_rec["market"]).upper()
                    if sm_rec is not None and sm_rec.get("market")
                    else "UNKNOWN"
                )
            )
            industry = sm_rec["industry"] if sm_rec is not None else "UNKNOWN"
            master_sec_type = sm_rec["security_type"] if sm_rec is not None else None
            sec_type = classify_security_type_strict(
                sym, name, master_security_type=master_sec_type
            )

            def _record_excl(
                reason: str,
                *,
                detail: str = "",
                raw_close: float | None = None,
                avg_turn: float | None = None,
                lst_status: str = "NOT_EVALUATED",
                lst_sessions: int | None = None,
                _month: str = period.month_key,
                _sel: str = sel_date.isoformat(),
                _eff: str | None = (
                    period.effective_start_date.isoformat() if period.effective_start_date else None
                ),
                _sym: str = sym,
                _name: str = name,
                _mkt: str = market_on_sel,
                _stype: str = sec_type,
                _ind: str = industry,
            ) -> None:
                exclusion_rows.append(
                    {
                        "month": _month,
                        "selection_date": _sel,
                        "effective_start_date": _eff,
                        "symbol": _sym,
                        "name": _name,
                        "market": _mkt,
                        "security_type": _stype,
                        "industry": _ind,
                        "exclusion_reason": reason,
                        "detail": detail,
                        "latest_raw_close": raw_close,
                        "average_turnover_20d": avg_turn,
                        "listing_age_status": lst_status,
                        "listing_sessions_est": lst_sessions,
                    }
                )

            # Filter 1: Security type classification
            if sec_type not in allowed_sec_types:
                if sec_type == "etf":
                    c_etf += 1
                    _record_excl("EXCLUDED_ETF")
                elif sec_type == "preferred_stock":
                    c_pref += 1
                    _record_excl("EXCLUDED_PREFERRED_SHARE")
                else:
                    c_non_equity += 1
                    _record_excl("EXCLUDED_NON_EQUITY_PRODUCT", detail=sec_type)
                continue

            # Filter 2: Historical market membership & delisting
            if (
                sm_rec is not None
                and sm_rec.get("delisting_date") is not None
                and sm_rec["delisting_date"] <= sel_date
            ):
                c_delisted += 1
                _record_excl(
                    "EXCLUDED_DELISTED",
                    detail=f"delisting_date={sm_rec['delisting_date'].isoformat()}",
                )
                continue

            if market_on_sel not in allowed_markets:
                c_out_of_market += 1
                _record_excl("OUT_OF_SCOPE_MARKET", detail=market_on_sel)
                continue

            # Filter 3: Continuous economic issuer listing age (AUD-001 & AUD-005)
            official_ipo = sm_rec["listing_date"] if sm_rec is not None else None
            min_allowed_cal_pos = 0
            if sm_rec is not None and sm_rec.get("reused_after_delist_date") is not None:
                min_allowed_cal_pos = bisect_right(ordered_cal, sm_rec["reused_after_delist_date"])
            elif sm_rec is not None and sm_rec.get("prior_delisting_dates"):
                # Predecessor delisted before selection_date while symbol active -> isolate
                last_prior = max(sm_rec["prior_delisting_dates"])
                min_allowed_cal_pos = bisect_right(ordered_cal, last_prior)

            ev_tuple = sym_ev_index.get(sym)
            dup_grp = dup_ev_by_sym.get(sym)
            if ev_tuple is not None:
                cpos_s, av_s, avv_s, nm_s = ev_tuple
                if has_avail:
                    pit_mask = avv_s & (av_s <= as_of_ns)
                    pit_cpos = cpos_s[pit_mask]
                    pit_names = nm_s[pit_mask]
                else:
                    pit_cpos = cpos_s
                    pit_names = nm_s
            else:
                pit_cpos = np.empty(0, dtype=np.int64)
                pit_names = np.empty(0, dtype=object)

            if dup_grp is not None:
                # Strict PIT order: 1) PIT visibility -> 2) deterministic dedup -> 3) in-scope
                dg = (
                    dup_grp.loc[dup_grp["_avail_valid"] & (dup_grp["_avail_ns"] <= as_of_ns)]
                    if has_avail
                    else dup_grp
                )
                if not dg.empty:
                    dg_dedup = dg.drop_duplicates(subset=["_date_int"], keep="first")
                    dg_in = dg_dedup.loc[dg_dedup["_in_scope"]]
                    if not dg_in.empty:
                        d_cpos = dg_in["_cal_pos"].to_numpy(dtype=np.int64)
                        d_names = dg_in["_name_norm"].to_numpy()
                        if pit_cpos.size == 0:
                            order_idx = np.argsort(d_cpos, kind="mergesort")
                            pit_cpos = d_cpos[order_idx]
                            pit_names = d_names[order_idx]
                        else:
                            comb_cpos = np.concatenate((pit_cpos, d_cpos))
                            comb_names = np.concatenate((pit_names, d_names))
                            order_idx = np.argsort(comb_cpos, kind="mergesort")
                            pit_cpos = comb_cpos[order_idx]
                            pit_names = comb_names[order_idx]

            had_ev_break = False
            bridged_long_halt = False
            if pit_cpos.size > 0:
                ev_sessions, seg_first_pos, had_ev_break, bridged_long_halt = (
                    _compute_continuous_evidence_sessions_with_diag(
                        pit_cpos,
                        sel_pos_exclusive=sel_pos,
                        min_allowed_cal_pos=min_allowed_cal_pos,
                        max_gap_sessions=liq.max_continuity_gap_sessions,
                        names=pit_names,
                        same_issuer_max_halt_gap_sessions=liq.same_issuer_max_halt_gap_sessions,
                    )
                )
                seg_first_date = ordered_cal[seg_first_pos] if seg_first_pos is not None else None
            else:
                ev_sessions = 0
                seg_first_date = None

            lst_status, lst_sessions, lst_prov = _assess_listing_sessions_pit(
                official_listing_date=official_ipo,
                evidence_observed_sessions=ev_sessions,
                calendar_dates=ordered_cal,
                selection_date=sel_date,
                minimum_listing_sessions=config.minimum_listing_sessions,
                segment_first_date=seg_first_date,
            )
            if bridged_long_halt:
                lst_prov = f"{lst_prov}+LONG_HALT_BRIDGED"
            elif had_ev_break and lst_status == "UNKNOWN" and official_ipo is None:
                lst_prov = f"{lst_prov}+CONTINUITY_BREAK_UNCERTAIN_IDENTITY"
            if lst_status == "KNOWN_INELIGIBLE":
                c_insuff_listing += 1
                _record_excl(
                    "INSUFFICIENT_LISTING_HISTORY",
                    detail=(
                        f"sessions={lst_sessions} < {config.minimum_listing_sessions} ({lst_prov})"
                    ),
                    lst_status=lst_status,
                    lst_sessions=lst_sessions,
                )
                continue
            if lst_status == "UNKNOWN":
                c_unknown_listing += 1
                _record_excl(
                    "UNKNOWN_LISTING_AGE",
                    detail=f"evidence_sessions={lst_sessions} ({lst_prov})",
                    lst_status=lst_status,
                    lst_sessions=lst_sessions,
                )
                continue

            # Filter 4: Exact lookback window completeness, suspension policy & selection-date close
            if not window_calendar_complete or wstat is None:
                c_insuff_price += 1
                _record_excl(
                    "INSUFFICIENT_PRICE_HISTORY",
                    detail="incomplete_calendar_or_missing_window",
                    lst_status=lst_status,
                    lst_sessions=lst_sessions,
                )
                continue

            obs_days = int(wstat["observed_days"])
            accounted_days = int(wstat["accounted_days"])
            susp_days = int(wstat["suspended_days"])
            no_trade_days = int(wstat["no_trade_days"])
            unknown_days = int(wstat["unknown_days"])
            traded_days = int(wstat["traded_days"])

            sel_status = str(sel_rec["_status_norm"]) if sel_rec is not None else "MISSING"
            if (
                liq.exclude_suspended_on_selection_date
                and sel_status == TradingStatus.SUSPENDED.value
            ):
                c_suspended_sel += 1
                _record_excl(
                    "SUSPENDED_ON_SELECTION_DATE",
                    detail="selection_date_status=SUSPENDED",
                    lst_status=lst_status,
                    lst_sessions=lst_sessions,
                )
                continue

            if liq.exclude_suspended_in_window and susp_days > 0:
                c_suspended_win += 1
                _record_excl(
                    "SUSPENDED_IN_LOOKBACK_WINDOW",
                    detail=f"suspended_days={susp_days}",
                    lst_status=lst_status,
                    lst_sessions=lst_sessions,
                )
                continue

            if obs_days < lookback_n:
                c_insuff_price += 1
                _record_excl(
                    "INSUFFICIENT_PRICE_HISTORY",
                    detail=f"observed_days={obs_days} < {lookback_n}",
                    lst_status=lst_status,
                    lst_sessions=lst_sessions,
                )
                continue

            if unknown_days > 0 and liq.unknown_missing_policy == "exclude":
                c_missing_turnover += 1
                _record_excl(
                    "UNKNOWN_TRADING_STATUS",
                    detail=f"unknown_days={unknown_days}",
                    lst_status=lst_status,
                    lst_sessions=lst_sessions,
                )
                continue

            if accounted_days < lookback_n:
                c_missing_turnover += 1
                _record_excl(
                    "MISSING_TURNOVER",
                    detail=f"accounted_days={accounted_days} < {lookback_n}",
                    lst_status=lst_status,
                    lst_sessions=lst_sessions,
                )
                continue

            if liq.min_traded_sessions is not None and traded_days < liq.min_traded_sessions:
                c_insuff_traded += 1
                _record_excl(
                    "INSUFFICIENT_TRADED_SESSIONS",
                    detail=f"traded_days={traded_days} < {liq.min_traded_sessions}",
                    lst_status=lst_status,
                    lst_sessions=lst_sessions,
                )
                continue

            # Fixed denominator = lookback_n (20 market sessions)
            avg_turnover = float(wstat["turnover_sum"]) / float(lookback_n)

            # Selection-date raw close check (no forward-fill!)
            latest_close = (
                float(sel_rec["_close_num"])
                if sel_rec is not None
                and sel_rec.get("_close_num") is not None
                and not pd.isna(sel_rec.get("_close_num"))
                else float("nan")
            )
            if not np.isfinite(latest_close) or latest_close <= 0.0:
                c_insuff_price += 1
                _record_excl(
                    "MISSING_LATEST_CLOSE",
                    detail=f"selection_date_status={sel_status}",
                    avg_turn=avg_turnover,
                    lst_status=lst_status,
                    lst_sessions=lst_sessions,
                )
                continue

            # Filter 5: Absolute raw close threshold
            if latest_close < config.minimum_raw_close:
                c_below_price += 1
                _record_excl(
                    "BELOW_MIN_RAW_CLOSE",
                    detail=f"close={latest_close:.2f} < {config.minimum_raw_close:.2f}",
                    raw_close=latest_close,
                    avg_turn=avg_turnover,
                    lst_status=lst_status,
                    lst_sessions=lst_sessions,
                )
                continue

            # Filter 6: 20-session average TWD turnover threshold
            if avg_turnover < min_avg_turn:
                c_below_liquidity += 1
                _record_excl(
                    "BELOW_MIN_AVG_TURNOVER",
                    detail=f"avg_turnover={avg_turnover:,.0f} < {min_avg_turn:,.0f}",
                    raw_close=latest_close,
                    avg_turn=avg_turnover,
                    lst_status=lst_status,
                    lst_sessions=lst_sessions,
                )
                continue

            eligible_candidates.append(
                {
                    "month": period.month_key,
                    "selection_date": sel_date.isoformat(),
                    "effective_start_date": (
                        period.effective_start_date.isoformat()
                        if period.effective_start_date
                        else None
                    ),
                    "effective_end_date": (
                        period.effective_end_date.isoformat() if period.effective_end_date else None
                    ),
                    "as_of": as_of.isoformat(),
                    "symbol": sym,
                    "name": name,
                    "market": market_on_sel,
                    "had_market_transition_in_window": int(wstat["n_markets"]) > 1,
                    "security_type": sec_type,
                    "industry": industry,
                    "listing_date": official_ipo.isoformat() if official_ipo else None,
                    "listing_age_status": lst_status,
                    "listing_age_provenance": lst_prov,
                    "listing_sessions_est": lst_sessions,
                    "latest_raw_close": latest_close,
                    "average_turnover_20d": avg_turnover,
                    "window_sessions_observed": obs_days,
                    "window_traded_sessions": traded_days,
                    "window_suspended_sessions": susp_days,
                    "window_no_trade_sessions": no_trade_days,
                    "policy_name": liq.policy_name,
                }
            )

        # Deterministic ranking with explicit symbol ASC tie-breaker
        reverse_metric = config.ranking_direction == "descending"
        eligible_candidates.sort(
            key=lambda r: (
                -r["average_turnover_20d"] if reverse_metric else r["average_turnover_20d"],
                r["symbol"],
            )
        )

        is_provisional = c_unknown_listing > 0 or not window_calendar_complete
        if is_provisional:
            provisional_months += 1

        selected_industries: dict[str, int] = {}
        selected_count = 0
        rank_cutoff_count = 0

        for rank_idx, cand in enumerate(eligible_candidates, start=1):
            selected = rank_idx <= config.universe_size
            cand_row = {
                **cand,
                "rank": rank_idx,
                "selected": selected,
                "is_provisional": is_provisional,
            }
            ranking_rows.append(cand_row)
            if selected:
                selected_count += 1
                total_selected += 1
                membership_rows.append(cand_row)
                ind_key = cand["industry"] or "UNKNOWN"
                selected_industries[ind_key] = selected_industries.get(ind_key, 0) + 1
            else:
                rank_cutoff_count += 1
                exclusion_rows.append(
                    {
                        "month": period.month_key,
                        "selection_date": sel_date.isoformat(),
                        "effective_start_date": (
                            period.effective_start_date.isoformat()
                            if period.effective_start_date
                            else None
                        ),
                        "symbol": cand["symbol"],
                        "name": cand["name"],
                        "market": cand["market"],
                        "security_type": cand["security_type"],
                        "industry": cand["industry"],
                        "exclusion_reason": "RANK_BEYOND_UNIVERSE_SIZE",
                        "detail": f"rank={rank_idx} > {config.universe_size}",
                        "latest_raw_close": cand["latest_raw_close"],
                        "average_turnover_20d": cand["average_turnover_20d"],
                        "listing_age_status": cand["listing_age_status"],
                        "listing_sessions_est": cand["listing_sessions_est"],
                    }
                )

        sorted_ind = dict(sorted(selected_industries.items(), key=lambda kv: (-kv[1], kv[0])))
        coverage_rows.append(
            {
                "month": period.month_key,
                "selection_date": sel_date.isoformat(),
                "effective_start_date": (
                    period.effective_start_date.isoformat() if period.effective_start_date else None
                ),
                "policy_name": liq.policy_name,
                "is_provisional": is_provisional,
                "total_observed_securities": len(observed_syms),
                "eligible_ordinary_stocks": len(eligible_candidates),
                "selected_constituents": selected_count,
                "excluded_etfs": c_etf,
                "excluded_preferred_shares": c_pref,
                "excluded_non_equity_products": c_non_equity,
                "excluded_delisted": c_delisted,
                "excluded_out_of_scope_market": c_out_of_market,
                "excluded_insufficient_listing_history": c_insuff_listing,
                "excluded_unknown_listing_age": c_unknown_listing,
                "excluded_insufficient_price_history": c_insuff_price,
                "excluded_suspended_in_window": c_suspended_win,
                "excluded_suspended_on_selection_date": c_suspended_sel,
                "excluded_insufficient_traded_sessions": c_insuff_traded,
                "excluded_missing_turnover": c_missing_turnover,
                "excluded_price_threshold": c_below_price,
                "excluded_liquidity_threshold": c_below_liquidity,
                "excluded_rank_cutoff": rank_cutoff_count,
                "selected_twse_count": sum(
                    1 for c in eligible_candidates[: config.universe_size] if c["market"] == "TWSE"
                ),
                "selected_tpex_count": sum(
                    1 for c in eligible_candidates[: config.universe_size] if c["market"] == "TPEX"
                ),
                "industry_composition_json": json.dumps(sorted_ind, ensure_ascii=False),
            }
        )

    membership_df = pd.DataFrame(membership_rows)
    rankings_df = pd.DataFrame(ranking_rows)
    exclusions_df = pd.DataFrame(exclusion_rows)
    coverage_df = pd.DataFrame(coverage_rows)

    accounting_cols = [
        "selected_constituents",
        "excluded_etfs",
        "excluded_preferred_shares",
        "excluded_non_equity_products",
        "excluded_delisted",
        "excluded_out_of_scope_market",
        "excluded_insufficient_listing_history",
        "excluded_unknown_listing_age",
        "excluded_insufficient_price_history",
        "excluded_suspended_in_window",
        "excluded_suspended_on_selection_date",
        "excluded_insufficient_traded_sessions",
        "excluded_missing_turnover",
        "excluded_price_threshold",
        "excluded_liquidity_threshold",
        "excluded_rank_cutoff",
    ]
    all_mutually_exclusive = (
        bool(
            (
                coverage_df[accounting_cols].sum(axis=1) == coverage_df["total_observed_securities"]
            ).all()
        )
        if not coverage_df.empty
        else True
    )

    validation_summary = {
        "policy_name": liq.policy_name,
        "selection_dates": len(periods),
        "provisional_months": provisional_months,
        "total_selected_member_rows": total_selected,
        "unique_selected_symbols": (
            int(membership_df["symbol"].nunique()) if not membership_df.empty else 0
        ),
        "all_selected_common_stocks": (
            bool((membership_df["security_type"] == "common_stock").all())
            if not membership_df.empty
            else True
        ),
        "all_selected_in_allowed_markets": (
            bool(membership_df["market"].isin(allowed_markets).all())
            if not membership_df.empty
            else True
        ),
        "all_selected_meet_min_close": (
            bool((membership_df["latest_raw_close"] >= config.minimum_raw_close).all())
            if not membership_df.empty
            else True
        ),
        "all_selected_meet_min_turnover": (
            bool((membership_df["average_turnover_20d"] >= min_avg_turn).all())
            if not membership_df.empty
            else True
        ),
        "all_selected_full_window": (
            bool((membership_df["window_sessions_observed"] == lookback_n).all())
            if not membership_df.empty
            else True
        ),
        "all_months_mutually_exclusive_accounting": all_mutually_exclusive,
        "duplicate_and_conflict_diagnostics": {
            "duplicate_price_rows": duplicate_price_rows,
            "conflicting_price_keys": conflicting_price_keys,
            "price_conflict_samples": price_conflict_samples,
            "security_master_same_effective_date_conflicts": len(sm_conflict_log),
            "security_master_conflict_samples": sm_conflict_log[:25],
        },
    }

    return HistoricalUniverseResult(
        membership_df=membership_df,
        rankings_df=rankings_df,
        exclusions_df=exclusions_df,
        coverage_summary_df=coverage_df,
        validation_summary=validation_summary,
    )
