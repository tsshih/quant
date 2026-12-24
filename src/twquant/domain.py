"""Core typed, immutable domain data structures and temporal invariants for TWQuant."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, time
from enum import StrEnum
from types import MappingProxyType
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

TAIPEI_TZ = ZoneInfo("Asia/Taipei")
MARKET_CLOSE_TIME = time(13, 30, 0)
_EMPTY_MAPPING: Mapping[str, Any] = MappingProxyType({})
_SNAPSHOT_DF_FIELDS = frozenset({"bars"})
_VIEW_DF_FIELDS = frozenset(
    {"prices", "total_return_prices", "fundamentals", "valuations", "security_master"}
)


def _shallow_cow_handle(df: pd.DataFrame) -> pd.DataFrame:
    """Return an isolated DataFrame handle without unnecessary full-history deep copy.

    On pandas >= 3.0 (or pandas 2.x with Copy-on-Write enabled), ``copy(deep=False)``
    is O(1) and shares immutable underlying buffers until a write occurs. On legacy
    pandas 2.x without CoW, falls back to ``copy(deep=True)`` to guarantee isolation.
    """
    major = int(pd.__version__.split(".", 1)[0])
    if major >= 3 or bool(getattr(pd.options.mode, "copy_on_write", False)):
        return df.copy(deep=False)
    return df.copy(deep=True)


class Currency(StrEnum):
    """Supported settlement and valuation currencies."""

    TWD = "TWD"


class Market(StrEnum):
    """Taiwan equity listing venues."""

    TWSE = "TWSE"
    TPEX = "TPEX"


class OrderSide(StrEnum):
    """Order direction (V0.1 supports long-only buy/sell)."""

    BUY = "BUY"
    SELL = "SELL"


class OrderType(StrEnum):
    """Order execution type."""

    MARKET = "MARKET"
    LIMIT = "LIMIT"


class OrderStatus(StrEnum):
    """Lifecycle status of an Order."""

    PENDING = "PENDING"
    FILLED = "FILLED"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    REJECTED = "REJECTED"
    CANCELLED = "CANCELLED"


class FillStatus(StrEnum):
    """Execution outcome of an Order."""

    FILLED = "FILLED"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    REJECTED = "REJECTED"


class CorporateActionType(StrEnum):
    """Corporate action event categories affecting shares, cash, or listing status."""

    CASH_DIVIDEND = "CASH_DIVIDEND"
    STOCK_DIVIDEND = "STOCK_DIVIDEND"
    STOCK_SPLIT = "STOCK_SPLIT"
    REVERSE_SPLIT = "REVERSE_SPLIT"
    SPLIT = "SPLIT"  # Legacy alias retained for P0/P1 backward compatibility
    CAPITAL_REDUCTION = "CAPITAL_REDUCTION"
    RIGHTS_ISSUE = "RIGHTS_ISSUE"
    MERGER = "MERGER"
    DELISTING = "DELISTING"
    OTHER = "OTHER"


def ensure_taipei_datetime(dt: datetime, field_name: str) -> datetime:
    """Validate that ``dt`` is timezone-aware and normalize it to Asia/Taipei."""
    if not isinstance(dt, datetime):
        raise TypeError(f"{field_name} must be a datetime instance, got {type(dt).__name__}")
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware (naive datetime is prohibited)")
    return dt.astimezone(TAIPEI_TZ)


def _validate_non_empty_str(value: str, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")
    return value.strip()


def _validate_int(value: int, field_name: str, *, min_value: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{field_name} must be an integer, got {type(value).__name__}")
    if min_value is not None and value < min_value:
        raise ValueError(f"{field_name} must be >= {min_value}, got {value}")
    return value


def _validate_finite_float(
    value: float,
    field_name: str,
    *,
    min_value: float | None = None,
    strictly_positive: bool = False,
) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise TypeError(f"{field_name} must be a finite number, got {type(value).__name__}")
    numeric = float(value)
    if not math.isfinite(numeric):
        raise ValueError(f"{field_name} must be finite, got {value}")
    if strictly_positive and numeric <= 0.0:
        raise ValueError(f"{field_name} must be > 0, got {numeric}")
    if min_value is not None and numeric < min_value:
        raise ValueError(f"{field_name} must be >= {min_value}, got {numeric}")
    return numeric


def _validate_date_column_not_after(
    df: pd.DataFrame,
    cutoff_date: date,
    label: str,
    *,
    column: str = "date",
    allow_null: bool = False,
) -> None:
    if df.empty:
        return
    if column in df.columns:
        raw_dates = df[column]
    elif column == "date" and isinstance(df.index, pd.MultiIndex) and "date" in df.index.names:
        raw_dates = df.index.get_level_values("date")
    else:
        return

    if pd.isna(raw_dates).any():
        if not allow_null:
            raise ValueError(f"{label} contains missing {column} values")
        raw_dates = raw_dates.dropna()
        if len(raw_dates) == 0:
            return

    parsed_dates = pd.to_datetime(raw_dates).dt.date
    max_date = parsed_dates.max()
    if max_date > cutoff_date:
        raise ValueError(
            f"{label} contains future {column} {max_date} after as_of date {cutoff_date} "
            "(look-ahead violation)"
        )


def _validate_intraday_bar_availability(
    df: pd.DataFrame,
    cutoff: datetime,
    label: str,
) -> None:
    """Reject same-day daily bars lacking 'available_at' when queried before market close."""
    if df.empty or "available_at" in df.columns:
        return
    if "date" in df.columns:
        raw_dates = df["date"]
    elif isinstance(df.index, pd.MultiIndex) and "date" in df.index.names:
        raw_dates = df.index.get_level_values("date")
    else:
        return
    if cutoff.time() >= MARKET_CLOSE_TIME:
        return
    parsed_dates = pd.to_datetime(raw_dates.dropna()).dt.date
    if (parsed_dates == cutoff.date()).any():
        raise ValueError(
            f"{label} contains same-day observation on {cutoff.date()} without 'available_at' "
            f"before market close ({cutoff.isoformat()}); potential intraday look-ahead violation"
        )


def _validate_available_at_column(
    df: pd.DataFrame,
    cutoff: datetime,
    label: str,
    *,
    column: str = "available_at",
    required: bool,
) -> None:
    if df.empty:
        return
    if column not in df.columns:
        if required:
            raise ValueError(f"{label} must contain an '{column}' column for PIT enforcement")
        return

    series = df[column]
    if series.isna().any():
        raise ValueError(
            f"{label}.{column} contains null/NaT values "
            "(unknown availability timestamps must not be silently filled)"
        )

    if isinstance(series.dtype, pd.DatetimeTZDtype):
        normalized = series.dt.tz_convert(TAIPEI_TZ)
        max_ts = normalized.max().to_pydatetime()
        if max_ts > cutoff:
            raise ValueError(
                f"{label}.{column} contains future timestamp {max_ts.isoformat()} "
                f"after as_of {cutoff.isoformat()} (look-ahead violation)"
            )
        return

    if pd.api.types.is_datetime64_any_dtype(series.dtype):
        raise ValueError(f"{label}.{column} must be timezone-aware, got naive datetime64")

    for raw_ts in series:
        ts_dt = raw_ts.to_pydatetime() if isinstance(raw_ts, pd.Timestamp) else raw_ts
        normalized_dt = ensure_taipei_datetime(ts_dt, f"{label}.{column}")
        if normalized_dt > cutoff:
            raise ValueError(
                f"{label}.{column} contains future timestamp {normalized_dt.isoformat()} "
                f"after as_of {cutoff.isoformat()} (look-ahead violation)"
            )


DEFAULT_RESEARCH_MARKETS: tuple[str, ...] = ("TWSE", "TPEX")


def _validate_research_scope_prices(
    df: pd.DataFrame,
    allowed_markets: tuple[str, ...],
    label: str,
    *,
    strict_require_metadata: bool = False,
) -> None:
    """Prevent out-of-scope or quarantined observations from entering MarketDataView."""
    if df.empty:
        return
    if strict_require_metadata and (
        "research_eligible" not in df.columns
        or "market" not in df.columns
        or df["research_eligible"].isna().any()
        or df["market"].isna().any()
    ):
        raise ValueError(
            f"{label} lacks required research-scope metadata ('research_eligible', 'market'); "
            "legacy datasets cannot silently bypass research-scope validation"
        )
    if "research_eligible" in df.columns:
        ineligible = ~df["research_eligible"].astype(bool)
        if ineligible.any():
            raise ValueError(
                f"{label} contains {int(ineligible.sum())} non-research-eligible / quarantined "
                "observation(s); out-of-scope data must not enter MarketDataView"
            )
    if "market" in df.columns and allowed_markets:
        allowed_set = {m.upper() for m in allowed_markets}
        non_null_mkt = df["market"].dropna().astype(str).str.upper()
        bad_mkt = non_null_mkt[~non_null_mkt.isin(allowed_set)]
        if not bad_mkt.empty:
            bad_vals = sorted(set(bad_mkt.tolist()))
            raise ValueError(
                f"{label} contains out-of-scope market(s) {bad_vals} outside allowed "
                f"research_markets={list(allowed_markets)}"
            )


def _validate_delisting_dates_not_leaked(
    df: pd.DataFrame,
    cutoff: datetime,
    label: str,
) -> None:
    """Reject future delisting_date unless backed by an explicit announcement timestamp <= as_of."""
    if df.empty or "delisting_date" not in df.columns:
        return
    delist_series = df["delisting_date"]
    non_null_mask = ~delist_series.isna()
    if not non_null_mask.any():
        return

    announce_col = next(
        (c for c in ("delisting_available_at", "delisting_announced_at") if c in df.columns),
        None,
    )
    cutoff_date = cutoff.date()
    for idx in df.index[non_null_mask]:
        raw_delist = df.at[idx, "delisting_date"]
        delist_date = (
            raw_delist.date() if isinstance(raw_delist, datetime | pd.Timestamp) else raw_delist
        )
        if not isinstance(delist_date, date):
            delist_date = pd.Timestamp(str(delist_date)).date()
        if delist_date <= cutoff_date:
            continue

        if announce_col is None:
            raise ValueError(
                f"{label} exposes future delisting_date {delist_date} at as_of "
                f"{cutoff.isoformat()} without prior announcement timestamp (look-ahead violation)"
            )
        raw_ann = df.at[idx, announce_col]
        if raw_ann is None or pd.isna(raw_ann):
            raise ValueError(
                f"{label} exposes future delisting_date {delist_date} with null {announce_col} "
                "(look-ahead violation)"
            )
        ann_dt = raw_ann.to_pydatetime() if isinstance(raw_ann, pd.Timestamp) else raw_ann
        norm_ann = ensure_taipei_datetime(ann_dt, f"{label}.{announce_col}")
        if norm_ann > cutoff:
            raise ValueError(
                f"{label} exposes future delisting_date {delist_date} whose {announce_col} "
                f"({norm_ann.isoformat()}) is after as_of {cutoff.isoformat()} "
                "(look-ahead violation)"
            )


@dataclass(frozen=True)
class CorporateAction:
    """Single corporate action event with explicit availability timestamp."""

    symbol: str
    action_type: CorporateActionType
    ex_date: date
    available_at: datetime
    payment_date: date | None = None
    cash_per_share: float | None = 0.0
    share_ratio: float | None = 1.0
    currency: Currency = Currency.TWD
    metadata: Mapping[str, Any] = field(default_factory=lambda: _EMPTY_MAPPING)
    event_id: str | None = None
    announcement_at: datetime | None = None
    effective_date: date | None = None
    source: str | None = None
    source_event_id: str | None = None
    revision: int = 0
    validation_status: str = "VERIFIED"

    @property
    def cash_per_old_share(self) -> float | None:
        return self.cash_per_share

    @property
    def shares_after_per_old_share(self) -> float | None:
        return self.share_ratio

    def __post_init__(self) -> None:
        object.__setattr__(self, "symbol", _validate_non_empty_str(self.symbol, "symbol"))
        object.__setattr__(
            self,
            "available_at",
            ensure_taipei_datetime(self.available_at, "available_at"),
        )
        if self.announcement_at is not None:
            object.__setattr__(
                self,
                "announcement_at",
                ensure_taipei_datetime(self.announcement_at, "announcement_at"),
            )
        if not isinstance(self.ex_date, date) or isinstance(self.ex_date, datetime):
            raise TypeError("ex_date must be a datetime.date")
        if self.effective_date is not None:
            if not isinstance(self.effective_date, date) or isinstance(
                self.effective_date, datetime
            ):
                raise TypeError("effective_date must be a datetime.date or None")
        else:
            object.__setattr__(self, "effective_date", self.ex_date)
        if self.payment_date is not None:
            if not isinstance(self.payment_date, date) or isinstance(self.payment_date, datetime):
                raise TypeError("payment_date must be a datetime.date or None")
            if self.payment_date < self.ex_date:
                raise ValueError("payment_date must be on or after ex_date")
        val_status_upper = str(self.validation_status).upper()
        allow_missing_terms = val_status_upper in {
            "UNSUPPORTED_MISSING_TERMS",
            "UNSUPPORTED_EVENT_TYPE",
            "INVALID",
        }
        is_invalid_record = val_status_upper == "INVALID"
        if self.cash_per_share is None:
            if not allow_missing_terms:
                raise ValueError("cash_per_share cannot be None for supported corporate action")
        else:
            object.__setattr__(
                self,
                "cash_per_share",
                _validate_finite_float(
                    self.cash_per_share,
                    "cash_per_share",
                    min_value=None if is_invalid_record else 0.0,
                ),
            )
        if self.share_ratio is None:
            if not allow_missing_terms:
                raise ValueError("share_ratio cannot be None for supported corporate action")
        else:
            object.__setattr__(
                self,
                "share_ratio",
                _validate_finite_float(
                    self.share_ratio,
                    "share_ratio",
                    strictly_positive=not is_invalid_record,
                ),
            )
        object.__setattr__(self, "revision", _validate_int(self.revision, "revision", min_value=0))
        object.__setattr__(self, "metadata", MappingProxyType(dict(self.metadata)))


@dataclass(frozen=True)
class MarketSnapshot:
    """Cross-sectional market state at a single Asia/Taipei observation time.

    Ownership & mutability:
    - ``bars`` is stored as an O(1) Copy-on-Write shallow handle on construction and
      returned via an O(1) Copy-on-Write shallow handle on attribute access, so neither
      caller mutations nor downstream consumer mutations can silently invalidate the
      validated snapshot without incurring unnecessary full-history deep copies.
    """

    trading_date: date
    as_of: datetime
    available_at: datetime
    bars: pd.DataFrame
    currency: Currency = Currency.TWD
    corporate_actions: tuple[CorporateAction, ...] = ()
    is_synthetic: bool = False
    research_markets: tuple[str, ...] = DEFAULT_RESEARCH_MARKETS
    strict_research_scope: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.trading_date, date) or isinstance(self.trading_date, datetime):
            raise TypeError("trading_date must be a datetime.date")
        as_of = ensure_taipei_datetime(self.as_of, "as_of")
        available_at = ensure_taipei_datetime(self.available_at, "available_at")
        object.__setattr__(self, "as_of", as_of)
        object.__setattr__(self, "available_at", available_at)

        if available_at > as_of:
            raise ValueError(
                f"MarketSnapshot.available_at ({available_at.isoformat()}) must be <= "
                f"as_of ({as_of.isoformat()})"
            )
        bars_raw = object.__getattribute__(self, "bars")
        if not isinstance(bars_raw, pd.DataFrame):
            raise TypeError("MarketSnapshot.bars must be a pandas.DataFrame")
        if not bars_raw.empty and not bars_raw.index.is_unique:
            raise ValueError("MarketSnapshot.bars index (symbol) must be unique")

        effective_date_cap = min(self.trading_date, as_of.date())
        _validate_date_column_not_after(bars_raw, effective_date_cap, "MarketSnapshot.bars")
        _validate_available_at_column(bars_raw, as_of, "MarketSnapshot.bars", required=False)
        _validate_intraday_bar_availability(bars_raw, as_of, "MarketSnapshot.bars")
        _validate_date_column_not_after(
            bars_raw,
            effective_date_cap,
            "MarketSnapshot.bars",
            column="listing_date",
            allow_null=True,
        )
        _validate_delisting_dates_not_leaked(bars_raw, as_of, "MarketSnapshot.bars")
        allowed_mkts = tuple(str(m).upper() for m in self.research_markets)
        object.__setattr__(self, "research_markets", allowed_mkts)
        _validate_research_scope_prices(
            bars_raw,
            allowed_mkts,
            "MarketSnapshot.bars",
            strict_require_metadata=self.strict_research_scope,
        )
        object.__setattr__(self, "bars", _shallow_cow_handle(bars_raw))

        actions = tuple(self.corporate_actions)
        for action in actions:
            if action.available_at > as_of:
                raise ValueError(
                    f"CorporateAction for {action.symbol} available_at "
                    f"({action.available_at.isoformat()}) > snapshot as_of ({as_of.isoformat()})"
                )
        object.__setattr__(self, "corporate_actions", actions)

    def __getattribute__(self, name: str) -> Any:
        val = object.__getattribute__(self, name)
        if name in _SNAPSHOT_DF_FIELDS and isinstance(val, pd.DataFrame):
            return _shallow_cow_handle(val)
        return val


@dataclass(frozen=True)
class MarketDataView:
    """Point-in-time market, valuation, and fundamental view strictly capped at ``as_of``.

    Ownership & mutability:
    - All DataFrame fields are captured and exposed through O(1) Copy-on-Write shallow
      handles (no full-history deep copy on pandas >= 3.0), preventing external or
      downstream in-place mutations from invalidating previously validated PIT state.
    - Empty dataset semantics: ``prices`` is always a DataFrame (possibly empty when no
      bars exist at or before ``as_of``); optional datasets are ``None`` when absent
      from storage or an empty DataFrame when present with zero rows matching ``as_of``.
    """

    as_of: datetime
    available_at: datetime
    prices: pd.DataFrame
    total_return_prices: pd.DataFrame | None = None
    fundamentals: pd.DataFrame | None = None
    valuations: pd.DataFrame | None = None
    security_master: pd.DataFrame | None = None
    corporate_actions: tuple[CorporateAction, ...] = ()
    currency: Currency = Currency.TWD
    is_synthetic: bool = False
    research_markets: tuple[str, ...] = DEFAULT_RESEARCH_MARKETS
    strict_research_scope: bool = False

    def __post_init__(self) -> None:
        as_of = ensure_taipei_datetime(self.as_of, "as_of")
        available_at = ensure_taipei_datetime(self.available_at, "available_at")
        object.__setattr__(self, "as_of", as_of)
        object.__setattr__(self, "available_at", available_at)

        if available_at > as_of:
            raise ValueError(
                f"MarketDataView.available_at ({available_at.isoformat()}) must be <= "
                f"as_of ({as_of.isoformat()})"
            )

        prices_raw = object.__getattribute__(self, "prices")
        if not isinstance(prices_raw, pd.DataFrame):
            raise TypeError("MarketDataView.prices must be a pandas.DataFrame")
        _validate_date_column_not_after(prices_raw, as_of.date(), "MarketDataView.prices")
        _validate_available_at_column(prices_raw, as_of, "MarketDataView.prices", required=False)
        _validate_intraday_bar_availability(prices_raw, as_of, "MarketDataView.prices")
        allowed_mkts = tuple(str(m).upper() for m in self.research_markets)
        object.__setattr__(self, "research_markets", allowed_mkts)
        _validate_research_scope_prices(
            prices_raw,
            allowed_mkts,
            "MarketDataView.prices",
            strict_require_metadata=self.strict_research_scope,
        )
        object.__setattr__(self, "prices", _shallow_cow_handle(prices_raw))

        tr_raw = object.__getattribute__(self, "total_return_prices")
        if tr_raw is not None:
            if not isinstance(tr_raw, pd.DataFrame):
                raise TypeError("MarketDataView.total_return_prices must be a pandas.DataFrame")
            _validate_date_column_not_after(
                tr_raw, as_of.date(), "MarketDataView.total_return_prices"
            )
            _validate_available_at_column(
                tr_raw, as_of, "MarketDataView.total_return_prices", required=False
            )
            _validate_intraday_bar_availability(tr_raw, as_of, "MarketDataView.total_return_prices")
            _validate_research_scope_prices(
                tr_raw,
                allowed_mkts,
                "MarketDataView.total_return_prices",
                strict_require_metadata=self.strict_research_scope,
            )
            if not tr_raw.empty and "tri_segment_id" in tr_raw.columns:
                seg_vals = pd.to_numeric(tr_raw["tri_segment_id"], errors="coerce")
                if "is_adjustment_valid" in tr_raw.columns:
                    val_mask = tr_raw["is_adjustment_valid"].astype(bool)
                    if (val_mask & (seg_vals.isna() | (seg_vals < 0))).any():
                        raise ValueError(
                            "MarketDataView.total_return_prices has is_adjustment_valid=True "
                            "with missing or negative tri_segment_id"
                        )
                    if ((~val_mask) & seg_vals.notna() & (seg_vals >= 0)).any():
                        raise ValueError(
                            "MarketDataView.total_return_prices has is_adjustment_valid=False "
                            "with non-negative tri_segment_id"
                        )
            object.__setattr__(self, "total_return_prices", _shallow_cow_handle(tr_raw))

        fund_raw = object.__getattribute__(self, "fundamentals")
        if fund_raw is not None:
            if not isinstance(fund_raw, pd.DataFrame):
                raise TypeError("MarketDataView.fundamentals must be a pandas.DataFrame")
            _validate_available_at_column(
                fund_raw, as_of, "MarketDataView.fundamentals", required=True
            )
            _validate_date_column_not_after(
                fund_raw,
                as_of.date(),
                "MarketDataView.fundamentals",
                column="period_end",
                allow_null=False,
            )
            object.__setattr__(self, "fundamentals", _shallow_cow_handle(fund_raw))

        val_raw = object.__getattribute__(self, "valuations")
        if val_raw is not None:
            if not isinstance(val_raw, pd.DataFrame):
                raise TypeError("MarketDataView.valuations must be a pandas.DataFrame")
            _validate_date_column_not_after(val_raw, as_of.date(), "MarketDataView.valuations")
            _validate_available_at_column(
                val_raw, as_of, "MarketDataView.valuations", required=True
            )
            _validate_research_scope_prices(
                val_raw,
                allowed_mkts,
                "MarketDataView.valuations",
                strict_require_metadata=self.strict_research_scope,
            )
            object.__setattr__(self, "valuations", _shallow_cow_handle(val_raw))

        sm_raw = object.__getattribute__(self, "security_master")
        if sm_raw is not None:
            if not isinstance(sm_raw, pd.DataFrame):
                raise TypeError("MarketDataView.security_master must be a pandas.DataFrame")
            _validate_available_at_column(
                sm_raw, as_of, "MarketDataView.security_master", required=True
            )
            _validate_date_column_not_after(
                sm_raw,
                as_of.date(),
                "MarketDataView.security_master",
                column="effective_date",
                allow_null=False,
            )
            _validate_date_column_not_after(
                sm_raw,
                as_of.date(),
                "MarketDataView.security_master",
                column="listing_date",
                allow_null=True,
            )
            _validate_delisting_dates_not_leaked(sm_raw, as_of, "MarketDataView.security_master")
            object.__setattr__(self, "security_master", _shallow_cow_handle(sm_raw))

        actions = tuple(self.corporate_actions)
        for action in actions:
            if action.available_at > as_of:
                raise ValueError(
                    f"CorporateAction for {action.symbol} available_at "
                    f"({action.available_at.isoformat()}) > view as_of ({as_of.isoformat()})"
                )
        object.__setattr__(self, "corporate_actions", actions)

    def __getattribute__(self, name: str) -> Any:
        val = object.__getattribute__(self, name)
        if name in _VIEW_DF_FIELDS and isinstance(val, pd.DataFrame):
            return _shallow_cow_handle(val)
        return val

    def symbols(self) -> pd.Index:
        """Return sorted unique symbols present in the raw price table."""
        if self.prices.empty:
            return pd.Index([], name="symbol", dtype="object")
        if "symbol" in self.prices.columns:
            unique_syms = sorted(self.prices["symbol"].astype(str).unique().tolist())
            return pd.Index(unique_syms, name="symbol", dtype="object")
        if isinstance(self.prices.index, pd.MultiIndex) and "symbol" in self.prices.index.names:
            unique_syms = sorted(
                self.prices.index.get_level_values("symbol").astype(str).unique().tolist()
            )
            return pd.Index(unique_syms, name="symbol", dtype="object")
        return pd.Index([], name="symbol", dtype="object")


@dataclass(frozen=True)
class Position:
    """Single long equity holding valued at ``valuation_time``."""

    symbol: str
    shares: int
    avg_cost: float
    market_price: float
    valuation_time: datetime
    currency: Currency = Currency.TWD
    is_halted: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "symbol", _validate_non_empty_str(self.symbol, "symbol"))
        object.__setattr__(self, "shares", _validate_int(self.shares, "shares", min_value=0))
        object.__setattr__(
            self,
            "avg_cost",
            _validate_finite_float(self.avg_cost, "avg_cost", min_value=0.0),
        )
        object.__setattr__(
            self,
            "market_price",
            _validate_finite_float(self.market_price, "market_price", min_value=0.0),
        )
        object.__setattr__(
            self,
            "valuation_time",
            ensure_taipei_datetime(self.valuation_time, "valuation_time"),
        )

    @property
    def market_value(self) -> float:
        """Current mark-to-market value in ``currency``."""
        return self.shares * self.market_price

    @property
    def cost_basis(self) -> float:
        """Total acquisition cost basis in ``currency``."""
        return self.shares * self.avg_cost

    @property
    def unrealized_pnl(self) -> float:
        """Unrealized profit or loss in ``currency``."""
        return self.market_value - self.cost_basis


@dataclass(frozen=True)
class PortfolioState:
    """Complete point-in-time account valuation (cash, receivables, positions)."""

    valuation_time: datetime
    cash: float
    positions: Mapping[str, Position] = field(default_factory=lambda: _EMPTY_MAPPING)
    receivables: float = 0.0
    currency: Currency = Currency.TWD

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "valuation_time",
            ensure_taipei_datetime(self.valuation_time, "valuation_time"),
        )
        object.__setattr__(
            self,
            "cash",
            _validate_finite_float(self.cash, "cash", min_value=0.0),
        )
        object.__setattr__(
            self,
            "receivables",
            _validate_finite_float(self.receivables, "receivables", min_value=0.0),
        )

        copied_positions: dict[str, Position] = {}
        for sym, pos in self.positions.items():
            if not isinstance(pos, Position):
                raise TypeError(f"positions[{sym!r}] must be a Position")
            if pos.symbol != sym:
                raise ValueError(
                    f"positions key {sym!r} does not match Position.symbol {pos.symbol!r}"
                )
            if pos.currency != self.currency:
                raise ValueError(
                    f"Position {sym} currency {pos.currency} does not match "
                    f"PortfolioState currency {self.currency}"
                )
            copied_positions[sym] = pos
        object.__setattr__(self, "positions", MappingProxyType(copied_positions))

    @property
    def market_value(self) -> float:
        """Aggregate market value across all held positions."""
        return sum(pos.market_value for pos in self.positions.values())

    @property
    def nav(self) -> float:
        """Net Asset Value: cash + dividend receivables + equity market value."""
        return self.cash + self.receivables + self.market_value

    @property
    def gross_exposure(self) -> float:
        """Equity market value divided by NAV (0.0 if NAV is zero)."""
        total_nav = self.nav
        return self.market_value / total_nav if total_nav > 0.0 else 0.0

    @property
    def position_weights(self) -> dict[str, float]:
        """Current mark-to-market portfolio weights by symbol."""
        total_nav = self.nav
        if total_nav <= 0.0:
            return {sym: 0.0 for sym in self.positions}
        return {sym: pos.market_value / total_nav for sym, pos in self.positions.items()}


@dataclass(frozen=True)
class Order:
    """Trade instruction separating signal decision time from order creation time."""

    order_id: str
    symbol: str
    side: OrderSide
    shares: int
    decision_time: datetime
    order_time: datetime
    order_type: OrderType = OrderType.MARKET
    limit_price: float | None = None
    reference_price: float | None = None
    currency: Currency = Currency.TWD
    status: OrderStatus = OrderStatus.PENDING
    reason: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "order_id", _validate_non_empty_str(self.order_id, "order_id"))
        object.__setattr__(self, "symbol", _validate_non_empty_str(self.symbol, "symbol"))
        object.__setattr__(self, "shares", _validate_int(self.shares, "shares", min_value=1))

        decision_time = ensure_taipei_datetime(self.decision_time, "decision_time")
        order_time = ensure_taipei_datetime(self.order_time, "order_time")
        object.__setattr__(self, "decision_time", decision_time)
        object.__setattr__(self, "order_time", order_time)
        if order_time < decision_time:
            raise ValueError(
                f"Order.order_time ({order_time.isoformat()}) must be >= "
                f"Order.decision_time ({decision_time.isoformat()})"
            )

        if self.limit_price is not None:
            object.__setattr__(
                self,
                "limit_price",
                _validate_finite_float(self.limit_price, "limit_price", strictly_positive=True),
            )
        if self.order_type == OrderType.LIMIT and self.limit_price is None:
            raise ValueError("LIMIT order must specify a positive limit_price")

        if self.reference_price is not None:
            object.__setattr__(
                self,
                "reference_price",
                _validate_finite_float(
                    self.reference_price, "reference_price", strictly_positive=True
                ),
            )


@dataclass(frozen=True)
class Fill:
    """Execution result (filled, partially filled, or rejected) strictly after decision time."""

    fill_id: str
    order_id: str
    symbol: str
    side: OrderSide
    status: FillStatus
    requested_shares: int
    filled_shares: int
    price: float
    decision_time: datetime
    order_time: datetime
    execution_time: datetime
    commission: float = 0.0
    tax: float = 0.0
    slippage_cost: float = 0.0
    currency: Currency = Currency.TWD
    rejection_reason: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "fill_id", _validate_non_empty_str(self.fill_id, "fill_id"))
        object.__setattr__(self, "order_id", _validate_non_empty_str(self.order_id, "order_id"))
        object.__setattr__(self, "symbol", _validate_non_empty_str(self.symbol, "symbol"))
        object.__setattr__(
            self,
            "requested_shares",
            _validate_int(self.requested_shares, "requested_shares", min_value=1),
        )
        object.__setattr__(
            self,
            "filled_shares",
            _validate_int(self.filled_shares, "filled_shares", min_value=0),
        )
        if self.filled_shares > self.requested_shares:
            raise ValueError(
                f"Fill.filled_shares ({self.filled_shares}) cannot exceed "
                f"requested_shares ({self.requested_shares})"
            )

        object.__setattr__(
            self,
            "price",
            _validate_finite_float(self.price, "price", min_value=0.0),
        )
        object.__setattr__(
            self,
            "commission",
            _validate_finite_float(self.commission, "commission", min_value=0.0),
        )
        object.__setattr__(
            self,
            "tax",
            _validate_finite_float(self.tax, "tax", min_value=0.0),
        )
        object.__setattr__(
            self,
            "slippage_cost",
            _validate_finite_float(self.slippage_cost, "slippage_cost", min_value=0.0),
        )

        decision_time = ensure_taipei_datetime(self.decision_time, "decision_time")
        order_time = ensure_taipei_datetime(self.order_time, "order_time")
        execution_time = ensure_taipei_datetime(self.execution_time, "execution_time")
        object.__setattr__(self, "decision_time", decision_time)
        object.__setattr__(self, "order_time", order_time)
        object.__setattr__(self, "execution_time", execution_time)

        if order_time < decision_time:
            raise ValueError(
                f"Fill.order_time ({order_time.isoformat()}) must be >= "
                f"decision_time ({decision_time.isoformat()})"
            )
        if execution_time <= decision_time:
            raise ValueError(
                f"Fill.execution_time ({execution_time.isoformat()}) must be strictly after "
                f"decision_time ({decision_time.isoformat()}) to prevent same-bar look-ahead"
            )
        if execution_time < order_time:
            raise ValueError(
                f"Fill.execution_time ({execution_time.isoformat()}) must be >= "
                f"order_time ({order_time.isoformat()})"
            )

        if self.status == FillStatus.REJECTED:
            if self.filled_shares != 0:
                raise ValueError("REJECTED fill must have filled_shares == 0")
            if not self.rejection_reason or not self.rejection_reason.strip():
                raise ValueError("REJECTED fill must provide a non-empty rejection_reason")
        elif self.status == FillStatus.FILLED:
            if self.filled_shares != self.requested_shares:
                raise ValueError("FILLED status requires filled_shares == requested_shares")
            if self.price <= 0.0:
                raise ValueError("FILLED status requires price > 0")
        elif self.status == FillStatus.PARTIALLY_FILLED:
            if not (0 < self.filled_shares < self.requested_shares):
                raise ValueError(
                    "PARTIALLY_FILLED status requires 0 < filled_shares < requested_shares"
                )
            if self.price <= 0.0:
                raise ValueError("PARTIALLY_FILLED status requires price > 0")
            if not self.rejection_reason or not self.rejection_reason.strip():
                raise ValueError(
                    "PARTIALLY_FILLED fill must provide a non-empty rejection_reason "
                    "explaining the unfilled remainder"
                )

    @property
    def gross_amount(self) -> float:
        """Notional traded value before commission and transaction tax."""
        return self.filled_shares * self.price

    @property
    def total_fees(self) -> float:
        """Total direct transaction charges (commission + tax)."""
        return self.commission + self.tax

    @property
    def net_cash_flow(self) -> float:
        """Signed cash impact on the portfolio account."""
        if self.filled_shares == 0:
            return 0.0
        if self.side == OrderSide.BUY:
            return -(self.gross_amount + self.total_fees)
        return self.gross_amount - self.total_fees


@dataclass(frozen=True)
class BacktestResult:
    """Immutable backtest run output with audit metadata and synthetic marker."""

    experiment_name: str
    config_hash: str
    start_date: date
    end_date: date
    generated_at: datetime
    initial_capital: float
    daily_nav: pd.DataFrame
    positions: pd.DataFrame
    orders: tuple[Order, ...] = ()
    fills: tuple[Fill, ...] = ()
    factor_scores: pd.DataFrame | None = None
    metrics: Mapping[str, float] = field(default_factory=lambda: _EMPTY_MAPPING)
    metadata: Mapping[str, Any] = field(default_factory=lambda: _EMPTY_MAPPING)
    currency: Currency = Currency.TWD
    is_synthetic: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "experiment_name",
            _validate_non_empty_str(self.experiment_name, "experiment_name"),
        )
        object.__setattr__(
            self,
            "config_hash",
            _validate_non_empty_str(self.config_hash, "config_hash"),
        )
        if not isinstance(self.start_date, date) or isinstance(self.start_date, datetime):
            raise TypeError("start_date must be a datetime.date")
        if not isinstance(self.end_date, date) or isinstance(self.end_date, datetime):
            raise TypeError("end_date must be a datetime.date")
        if self.end_date < self.start_date:
            raise ValueError("BacktestResult.end_date must be >= start_date")

        object.__setattr__(
            self,
            "generated_at",
            ensure_taipei_datetime(self.generated_at, "generated_at"),
        )
        object.__setattr__(
            self,
            "initial_capital",
            _validate_finite_float(self.initial_capital, "initial_capital", strictly_positive=True),
        )
        if not isinstance(self.daily_nav, pd.DataFrame):
            raise TypeError("BacktestResult.daily_nav must be a pandas.DataFrame")
        if not isinstance(self.positions, pd.DataFrame):
            raise TypeError("BacktestResult.positions must be a pandas.DataFrame")
        if self.factor_scores is not None and not isinstance(self.factor_scores, pd.DataFrame):
            raise TypeError("BacktestResult.factor_scores must be a pandas.DataFrame or None")

        object.__setattr__(self, "orders", tuple(self.orders))
        object.__setattr__(self, "fills", tuple(self.fills))
        object.__setattr__(self, "metrics", MappingProxyType(dict(self.metrics)))
        object.__setattr__(self, "metadata", MappingProxyType(dict(self.metadata)))
