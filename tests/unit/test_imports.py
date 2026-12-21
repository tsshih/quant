"""Tests for package structure, public exports, and import hygiene."""

from __future__ import annotations

import logging

import twquant
from twquant import (
    TAIPEI_TZ,
    AppConfig,
    BacktestResult,
    Fill,
    MarketDataView,
    MarketSnapshot,
    Order,
    PortfolioState,
    Position,
    __version__,
    config,
    configure_logging,
    domain,
    get_logger,
    interfaces,
    load_config,
)
from twquant import logging as twquant_logging


def test_public_exports_and_version() -> None:
    assert __version__ == "0.1.0"
    assert twquant.TAIPEI_TZ is TAIPEI_TZ
    assert AppConfig is config.AppConfig
    assert load_config is config.load_config
    assert MarketSnapshot is domain.MarketSnapshot
    assert MarketDataView is domain.MarketDataView
    assert Position is domain.Position
    assert PortfolioState is domain.PortfolioState
    assert Order is domain.Order
    assert Fill is domain.Fill
    assert BacktestResult is domain.BacktestResult
    assert configure_logging is twquant_logging.configure_logging
    assert get_logger is twquant_logging.get_logger


def test_interfaces_module_exports_section_4_contracts() -> None:
    expected = [
        "DataProvider",
        "DataStorage",
        "TradingCalendar",
        "MarketDataLoader",
        "UniverseFilter",
        "Factor",
        "FactorEngine",
        "Strategy",
        "PortfolioConstructor",
        "RiskModel",
        "AccountingEngine",
        "FeeModel",
        "SlippageModel",
        "ExecutionSimulator",
        "FactorAnalyzer",
        "PerformanceEvaluator",
        "ReportGenerator",
        "BacktestEngine",
    ]
    for name in expected:
        assert hasattr(interfaces, name), f"Missing interface contract: {name}"


def test_package_import_attaches_null_handler() -> None:
    pkg_logger = logging.getLogger("twquant")
    assert any(isinstance(h, logging.NullHandler) for h in pkg_logger.handlers)
