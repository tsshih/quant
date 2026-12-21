"""Core typed, immutable domain data structures and temporal invariants for TWQuant."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import StrEnum
from types import MappingProxyType
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

TAIPEI_TZ = ZoneInfo("Asia/Taipei")
_EMPTY_MAPPING: Mapping[str, Any] = MappingProxyType({})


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
    SPLIT = "SPLIT"
    CAPITAL_REDUCTION = "CAPITAL_REDUCTION"
    DELISTING = "DELISTING"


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
) -> None:
    if df.empty:
        return
    if "date" in df.columns:
        raw_dates = df["date"]
    elif isinstance(df.index, pd.MultiIndex) and "date" in df.index.names:
        raw_dates = df.index.get_level_values("date")
    else:
        return

    if pd.isna(raw_dates).any():
        raise ValueError(f"{label} contains missing date values")

    parsed_dates = pd.to_datetime(raw_dates).dt.date
    max_date = parsed_dates.max()
    if max_date > cutoff_date:
        raise ValueError(
            f"{label} contains future date {max_date} after as_of date {cutoff_date} "
            "(look-ahead violation)"
        )


def _validate_available_at_column(
    df: pd.DataFrame,
    cutoff: datetime,
    label: str,
    *,
    required: bool,
) -> None:
    if df.empty:
        return
    if "available_at" not in df.columns:
        if required:
            raise ValueError(f"{label} must contain an 'available_at' column for PIT enforcement")
        return

    series = df["available_at"]
    if series.isna().any():
        raise ValueError(
            f"{label}.available_at contains null/NaT values "
            "(unknown publication timestamps must not be silently filled)"
        )

    if isinstance(series.dtype, pd.DatetimeTZDtype):
        normalized = series.dt.tz_convert(TAIPEI_TZ)
        max_ts = normalized.max().to_pydatetime()
        if max_ts > cutoff:
            raise ValueError(
                f"{label}.available_at contains future timestamp {max_ts.isoformat()} "
                f"after as_of {cutoff.isoformat()} (look-ahead violation)"
            )
        return

    if pd.api.types.is_datetime64_ns_dtype(series.dtype):
        raise ValueError(f"{label}.available_at must be timezone-aware, got naive datetime64")

    for raw_ts in series:
        ts_dt = raw_ts.to_pydatetime() if isinstance(raw_ts, pd.Timestamp) else raw_ts
        normalized_dt = ensure_taipei_datetime(ts_dt, f"{label}.available_at")
        if normalized_dt > cutoff:
            raise ValueError(
                f"{label}.available_at contains future timestamp {normalized_dt.isoformat()} "
                f"after as_of {cutoff.isoformat()} (look-ahead violation)"
            )


@dataclass(frozen=True)
class CorporateAction:
    """Single corporate action event with explicit availability timestamp."""

    symbol: str
    action_type: CorporateActionType
    ex_date: date
    available_at: datetime
    payment_date: date | None = None
    cash_per_share: float = 0.0
    share_ratio: float = 1.0
    currency: Currency = Currency.TWD
    metadata: Mapping[str, Any] = field(default_factory=lambda: _EMPTY_MAPPING)

    def __post_init__(self) -> None:
        object.__setattr__(self, "symbol", _validate_non_empty_str(self.symbol, "symbol"))
        object.__setattr__(
            self,
            "available_at",
            ensure_taipei_datetime(self.available_at, "available_at"),
        )
        if not isinstance(self.ex_date, date) or isinstance(self.ex_date, datetime):
            raise TypeError("ex_date must be a datetime.date")
        if self.payment_date is not None:
            if not isinstance(self.payment_date, date) or isinstance(self.payment_date, datetime):
                raise TypeError("payment_date must be a datetime.date or None")
            if self.payment_date < self.ex_date:
                raise ValueError("payment_date must be on or after ex_date")
        object.__setattr__(
            self,
            "cash_per_share",
            _validate_finite_float(self.cash_per_share, "cash_per_share", min_value=0.0),
        )
        object.__setattr__(
            self,
            "share_ratio",
            _validate_finite_float(self.share_ratio, "share_ratio", strictly_positive=True),
        )
        object.__setattr__(self, "metadata", MappingProxyType(dict(self.metadata)))


@dataclass(frozen=True)
class MarketSnapshot:
    """Cross-sectional market state at a single Asia/Taipei observation time."""

    trading_date: date
    as_of: datetime
    available_at: datetime
    bars: pd.DataFrame
    currency: Currency = Currency.TWD
    corporate_actions: tuple[CorporateAction, ...] = ()
    is_synthetic: bool = False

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
        if not isinstance(self.bars, pd.DataFrame):
            raise TypeError("MarketSnapshot.bars must be a pandas.DataFrame")
        if not self.bars.empty and not self.bars.index.is_unique:
            raise ValueError("MarketSnapshot.bars index (symbol) must be unique")

        actions = tuple(self.corporate_actions)
        for action in actions:
            if action.available_at > as_of:
                raise ValueError(
                    f"CorporateAction for {action.symbol} available_at "
                    f"({action.available_at.isoformat()}) > snapshot as_of ({as_of.isoformat()})"
                )
        object.__setattr__(self, "corporate_actions", actions)


@dataclass(frozen=True)
class MarketDataView:
    """Point-in-time market & fundamental view strictly capped at ``as_of``."""

    as_of: datetime
    available_at: datetime
    prices: pd.DataFrame
    total_return_prices: pd.DataFrame | None = None
    fundamentals: pd.DataFrame | None = None
    security_master: pd.DataFrame | None = None
    corporate_actions: tuple[CorporateAction, ...] = ()
    currency: Currency = Currency.TWD
    is_synthetic: bool = False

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
        if not isinstance(self.prices, pd.DataFrame):
            raise TypeError("MarketDataView.prices must be a pandas.DataFrame")

        _validate_date_column_not_after(self.prices, as_of.date(), "MarketDataView.prices")
        _validate_available_at_column(self.prices, as_of, "MarketDataView.prices", required=False)

        if self.total_return_prices is not None:
            if not isinstance(self.total_return_prices, pd.DataFrame):
                raise TypeError("MarketDataView.total_return_prices must be a pandas.DataFrame")
            _validate_date_column_not_after(
                self.total_return_prices,
                as_of.date(),
                "MarketDataView.total_return_prices",
            )
            _validate_available_at_column(
                self.total_return_prices,
                as_of,
                "MarketDataView.total_return_prices",
                required=False,
            )

        if self.fundamentals is not None:
            if not isinstance(self.fundamentals, pd.DataFrame):
                raise TypeError("MarketDataView.fundamentals must be a pandas.DataFrame")
            _validate_available_at_column(
                self.fundamentals,
                as_of,
                "MarketDataView.fundamentals",
                required=True,
            )

        if self.security_master is not None and not isinstance(self.security_master, pd.DataFrame):
            raise TypeError("MarketDataView.security_master must be a pandas.DataFrame")

        actions = tuple(self.corporate_actions)
        for action in actions:
            if action.available_at > as_of:
                raise ValueError(
                    f"CorporateAction for {action.symbol} available_at "
                    f"({action.available_at.isoformat()}) > view as_of ({as_of.isoformat()})"
                )
        object.__setattr__(self, "corporate_actions", actions)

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
