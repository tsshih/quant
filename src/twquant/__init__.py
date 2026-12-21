"""TWQuant V0.1: Taiwan equity quantitative research and backtesting framework."""

from __future__ import annotations

import logging as _stdlib_logging

from twquant.config import AppConfig, ConfigError, load_config
from twquant.domain import (
    TAIPEI_TZ,
    BacktestResult,
    CorporateAction,
    CorporateActionType,
    Currency,
    Fill,
    FillStatus,
    Market,
    MarketDataView,
    MarketSnapshot,
    Order,
    OrderSide,
    OrderStatus,
    OrderType,
    PortfolioState,
    Position,
)
from twquant.logging import configure_logging, get_logger

__version__ = "0.1.0"

# Attach NullHandler per Python library logging best practices (no import side effects).
_stdlib_logging.getLogger(__name__).addHandler(_stdlib_logging.NullHandler())

__all__ = [
    "TAIPEI_TZ",
    "AppConfig",
    "BacktestResult",
    "ConfigError",
    "CorporateAction",
    "CorporateActionType",
    "Currency",
    "Fill",
    "FillStatus",
    "Market",
    "MarketDataView",
    "MarketSnapshot",
    "Order",
    "OrderSide",
    "OrderStatus",
    "OrderType",
    "PortfolioState",
    "Position",
    "__version__",
    "configure_logging",
    "get_logger",
    "load_config",
]
