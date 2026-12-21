"""Abstract Protocol interfaces and result containers for TWQuant module boundaries.

These contracts correspond directly to SPEC Section 4 and enforce composition over
inheritance, strict point-in-time isolation, and separation between research signals,
portfolio accounting, execution, and reporting.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any, Protocol, runtime_checkable

import pandas as pd

from twquant.domain import (
    BacktestResult,
    CorporateAction,
    Fill,
    MarketDataView,
    MarketSnapshot,
    Order,
    PortfolioState,
)

_EMPTY_MAPPING: Mapping[str, Any] = MappingProxyType({})


# ---------------------------------------------------------------------------
# Analysis Data Containers (P0 contract containers only)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FactorAnalysisResult:
    """Output container for single-factor research evaluation (independent of portfolio)."""

    factor_name: str
    ic_series: pd.DataFrame
    quantile_returns: pd.DataFrame
    summary: Mapping[str, float] = field(default_factory=lambda: _EMPTY_MAPPING)
    correlation_matrix: pd.DataFrame | None = None
    metadata: Mapping[str, Any] = field(default_factory=lambda: _EMPTY_MAPPING)
    is_synthetic: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.factor_name, str) or not self.factor_name.strip():
            raise ValueError("factor_name must be a non-empty string")
        object.__setattr__(self, "summary", MappingProxyType(dict(self.summary)))
        object.__setattr__(self, "metadata", MappingProxyType(dict(self.metadata)))


# ---------------------------------------------------------------------------
# Data Layer Boundaries
# ---------------------------------------------------------------------------


@runtime_checkable
class DataProvider(Protocol):
    """External or local raw market data fetcher (replaceable across vendors)."""

    @property
    def name(self) -> str: ...

    def fetch(
        self,
        dataset: str,
        start_date: date,
        end_date: date | None = None,
        symbols: Sequence[str] | None = None,
    ) -> pd.DataFrame: ...


@runtime_checkable
class DataStorage(Protocol):
    """Versioned persistence layer for raw, processed, and cached datasets."""

    def write(
        self,
        dataset: str,
        data: pd.DataFrame,
        *,
        version: str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> str: ...

    def read(
        self,
        dataset: str,
        *,
        version: str | None = None,
    ) -> pd.DataFrame: ...

    def list_versions(self, dataset: str) -> tuple[str, ...]: ...


@runtime_checkable
class TradingCalendar(Protocol):
    """Taiwan market trading calendar boundary."""

    def is_trading_day(self, day: date) -> bool: ...

    def trading_days(self, start_date: date, end_date: date) -> tuple[date, ...]: ...

    def next_trading_day(self, day: date) -> date: ...

    def previous_trading_day(self, day: date) -> date: ...


@runtime_checkable
class MarketDataLoader(Protocol):
    """Point-in-time reader returning only information available at ``as_of``."""

    def view(
        self,
        as_of: datetime,
        *,
        lookback_days: int | None = None,
    ) -> MarketDataView: ...

    def snapshot(self, as_of: datetime) -> MarketSnapshot: ...


# ---------------------------------------------------------------------------
# Universe & Factor Boundaries
# ---------------------------------------------------------------------------


@runtime_checkable
class UniverseFilter(Protocol):
    """Cross-sectional investable universe filter operating strictly on a PIT MarketDataView.

    Implementations must compute screening criteria (e.g. 20-day average turnover,
    252 trading-day listing age, latest close price, and historical listing status)
    solely from ``view`` without directly accessing DataProvider, DataStorage, or DuckDB.
    """

    def apply(self, view: MarketDataView) -> pd.Index: ...


@runtime_checkable
class Factor(Protocol):
    """Single cross-sectional factor computing symbol-indexed scores from a PIT view."""

    @property
    def name(self) -> str: ...

    @property
    def lookback(self) -> int: ...

    @property
    def higher_is_better(self) -> bool: ...

    def compute(self, view: MarketDataView) -> pd.Series: ...


@runtime_checkable
class FactorEngine(Protocol):
    """Standardizes and combines factors strictly within eligible symbols."""

    def score(
        self,
        view: MarketDataView,
        eligible_symbols: pd.Index,
    ) -> pd.Series: ...


# ---------------------------------------------------------------------------
# Strategy, Portfolio & Risk Boundaries
# ---------------------------------------------------------------------------


@runtime_checkable
class Strategy(Protocol):
    """Pure ranking selection boundary; must not read accounting or execute orders."""

    def select(
        self,
        scores: pd.Series,
        holdings: Sequence[str],
    ) -> tuple[str, ...]: ...


@runtime_checkable
class PortfolioConstructor(Protocol):
    """Converts ordered target symbols into target weights."""

    def construct(
        self,
        selected: Sequence[str],
        snapshot: MarketSnapshot,
    ) -> Mapping[str, float]: ...


@runtime_checkable
class RiskModel(Protocol):
    """Applies single-name, industry, exposure, and cash constraints."""

    def apply(
        self,
        target_weights: Mapping[str, float],
        snapshot: MarketSnapshot,
        current_state: PortfolioState,
    ) -> Mapping[str, float]: ...


@runtime_checkable
class AccountingEngine(Protocol):
    """Updates cash, receivables, positions, and NAV from corporate actions and fills."""

    def apply_corporate_actions(
        self,
        state: PortfolioState,
        actions: Sequence[CorporateAction],
        valuation_time: datetime,
    ) -> PortfolioState: ...

    def apply_fills(
        self,
        state: PortfolioState,
        fills: Sequence[Fill],
        valuation_time: datetime,
    ) -> PortfolioState: ...

    def mark_to_market(
        self,
        state: PortfolioState,
        snapshot: MarketSnapshot,
    ) -> PortfolioState: ...


# ---------------------------------------------------------------------------
# Execution Boundaries
# ---------------------------------------------------------------------------


@runtime_checkable
class FeeModel(Protocol):
    """Pluggable brokerage commission and securities transaction tax model."""

    def calculate_commission(
        self,
        order: Order,
        filled_shares: int,
        fill_price: float,
    ) -> float: ...

    def calculate_tax(
        self,
        order: Order,
        filled_shares: int,
        fill_price: float,
    ) -> float: ...


@runtime_checkable
class SlippageModel(Protocol):
    """Pluggable adverse execution slippage model."""

    def adjust_price(
        self,
        order: Order,
        reference_price: float,
        snapshot: MarketSnapshot,
    ) -> float: ...


@runtime_checkable
class ExecutionSimulator(Protocol):
    """Simulates order fills, partial fills, and rejections against a market snapshot."""

    def execute(
        self,
        orders: Sequence[Order],
        snapshot: MarketSnapshot,
        portfolio_state: PortfolioState,
    ) -> tuple[Fill, ...]: ...


# ---------------------------------------------------------------------------
# Analysis, Reporting & Backtest Coordinator Boundaries
# ---------------------------------------------------------------------------


@runtime_checkable
class FactorAnalyzer(Protocol):
    """Evaluates factor predictive power using forward return labels (research only)."""

    def analyze(
        self,
        factor_scores: pd.DataFrame,
        forward_returns: pd.DataFrame,
    ) -> FactorAnalysisResult: ...


@runtime_checkable
class PerformanceEvaluator(Protocol):
    """Computes risk/return metrics from a completed BacktestResult."""

    def evaluate(
        self,
        result: BacktestResult,
        benchmark_returns: pd.Series | None = None,
    ) -> Mapping[str, float]: ...


@runtime_checkable
class ReportGenerator(Protocol):
    """Renders static HTML reports from saved BacktestResult without re-running strategy."""

    def generate(self, result: BacktestResult, output_path: Path) -> Path: ...


@runtime_checkable
class BacktestEngine(Protocol):
    """Top-level coordinator injected with concrete implementations at entrypoints."""

    def run(self) -> BacktestResult: ...
