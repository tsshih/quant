"""Unit tests verifying Protocol contracts in twquant.interfaces."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Any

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
from twquant.interfaces import (
    AccountingEngine,
    BacktestEngine,
    DataProvider,
    DataStorage,
    ExecutionSimulator,
    Factor,
    FactorAnalysisResult,
    FactorAnalyzer,
    FactorEngine,
    FeeModel,
    MarketDataLoader,
    PerformanceEvaluator,
    PortfolioConstructor,
    ReportGenerator,
    RiskModel,
    SlippageModel,
    Strategy,
    TradingCalendar,
    UniverseFilter,
)


class _DummyProvider:
    @property
    def name(self) -> str:
        return "synthetic"

    def fetch(
        self,
        dataset: str,
        start_date: date,
        end_date: date | None = None,
        symbols: Sequence[str] | None = None,
    ) -> pd.DataFrame:
        return pd.DataFrame()


class _DummyStorage:
    def write(
        self,
        dataset: str,
        data: pd.DataFrame,
        *,
        version: str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> str:
        return version or "v1"

    def read(self, dataset: str, *, version: str | None = None) -> pd.DataFrame:
        return pd.DataFrame()

    def list_versions(self, dataset: str) -> tuple[str, ...]:
        return ("v1",)


class _DummyCalendar:
    def is_trading_day(self, day: date) -> bool:
        return day.weekday() < 5

    def trading_days(self, start_date: date, end_date: date) -> tuple[date, ...]:
        return (start_date,)

    def next_trading_day(self, day: date) -> date:
        return day

    def previous_trading_day(self, day: date) -> date:
        return day


class _DummyLoader:
    def view(self, as_of: datetime, *, lookback_days: int | None = None) -> MarketDataView:
        return MarketDataView(as_of=as_of, available_at=as_of, prices=pd.DataFrame())

    def snapshot(self, as_of: datetime) -> MarketSnapshot:
        return MarketSnapshot(
            trading_date=as_of.date(),
            as_of=as_of,
            available_at=as_of,
            bars=pd.DataFrame(),
        )


class _DummyUniverse:
    def apply(self, snapshot: MarketSnapshot) -> pd.Index:
        return snapshot.bars.index


class _DummyFactor:
    @property
    def name(self) -> str:
        return "momentum"

    @property
    def lookback(self) -> int:
        return 5

    @property
    def higher_is_better(self) -> bool:
        return True

    def compute(self, view: MarketDataView) -> pd.Series:
        return pd.Series(dtype="float64")


class _DummyFactorEngine:
    def score(self, view: MarketDataView, eligible_symbols: pd.Index) -> pd.Series:
        return pd.Series(0.0, index=eligible_symbols)


class _DummyStrategy:
    def select(self, scores: pd.Series, holdings: Sequence[str]) -> tuple[str, ...]:
        return tuple(str(sym) for sym in scores.index)


class _DummyConstructor:
    def construct(
        self,
        selected: Sequence[str],
        snapshot: MarketSnapshot,
    ) -> Mapping[str, float]:
        if not selected:
            return {}
        w = 1.0 / len(selected)
        return {sym: w for sym in selected}


class _DummyRisk:
    def apply(
        self,
        target_weights: Mapping[str, float],
        snapshot: MarketSnapshot,
        current_state: PortfolioState,
    ) -> Mapping[str, float]:
        return dict(target_weights)


class _DummyAccounting:
    def apply_corporate_actions(
        self,
        state: PortfolioState,
        actions: Sequence[CorporateAction],
        valuation_time: datetime,
    ) -> PortfolioState:
        return state

    def apply_fills(
        self,
        state: PortfolioState,
        fills: Sequence[Fill],
        valuation_time: datetime,
    ) -> PortfolioState:
        return state

    def mark_to_market(
        self,
        state: PortfolioState,
        snapshot: MarketSnapshot,
    ) -> PortfolioState:
        return state


class _DummyFeeModel:
    def calculate_commission(self, order: Order, filled_shares: int, fill_price: float) -> float:
        return 20.0

    def calculate_tax(self, order: Order, filled_shares: int, fill_price: float) -> float:
        return 0.0


class _DummySlippageModel:
    def adjust_price(
        self,
        order: Order,
        reference_price: float,
        snapshot: MarketSnapshot,
    ) -> float:
        return reference_price


class _DummyExecution:
    def execute(
        self,
        orders: Sequence[Order],
        snapshot: MarketSnapshot,
        portfolio_state: PortfolioState,
    ) -> tuple[Fill, ...]:
        return ()


class _DummyFactorAnalyzer:
    def analyze(
        self,
        factor_scores: pd.DataFrame,
        forward_returns: pd.DataFrame,
    ) -> FactorAnalysisResult:
        return FactorAnalysisResult(
            factor_name="mom_5",
            ic_series=pd.DataFrame(),
            quantile_returns=pd.DataFrame(),
            is_synthetic=True,
        )


class _DummyEvaluator:
    def evaluate(
        self,
        result: BacktestResult,
        benchmark_returns: pd.Series | None = None,
    ) -> Mapping[str, float]:
        return {"total_return": 0.0}


class _DummyReporter:
    def generate(self, result: BacktestResult, output_path: Path) -> Path:
        return output_path


class _DummyEngine:
    def run(self) -> BacktestResult:
        raise NotImplementedError


def test_structural_protocol_compliance() -> None:
    assert isinstance(_DummyProvider(), DataProvider)
    assert isinstance(_DummyStorage(), DataStorage)
    assert isinstance(_DummyCalendar(), TradingCalendar)
    assert isinstance(_DummyLoader(), MarketDataLoader)
    assert isinstance(_DummyUniverse(), UniverseFilter)
    assert isinstance(_DummyFactor(), Factor)
    assert isinstance(_DummyFactorEngine(), FactorEngine)
    assert isinstance(_DummyStrategy(), Strategy)
    assert isinstance(_DummyConstructor(), PortfolioConstructor)
    assert isinstance(_DummyRisk(), RiskModel)
    assert isinstance(_DummyAccounting(), AccountingEngine)
    assert isinstance(_DummyFeeModel(), FeeModel)
    assert isinstance(_DummySlippageModel(), SlippageModel)
    assert isinstance(_DummyExecution(), ExecutionSimulator)
    assert isinstance(_DummyFactorAnalyzer(), FactorAnalyzer)
    assert isinstance(_DummyEvaluator(), PerformanceEvaluator)
    assert isinstance(_DummyReporter(), ReportGenerator)
    assert isinstance(_DummyEngine(), BacktestEngine)
