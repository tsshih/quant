"""Unit tests for core domain data structures and temporal/look-ahead invariants."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pandas as pd
import pytest

from twquant.domain import (
    TAIPEI_TZ,
    BacktestResult,
    CorporateAction,
    CorporateActionType,
    Currency,
    Fill,
    FillStatus,
    MarketDataView,
    MarketSnapshot,
    Order,
    OrderSide,
    OrderType,
    PortfolioState,
    Position,
    ensure_taipei_datetime,
)


def _tpe(year: int, month: int, day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=TAIPEI_TZ)


def test_ensure_taipei_datetime_rejects_naive_and_normalizes_utc() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        ensure_taipei_datetime(datetime(2024, 1, 2, 13, 30), "as_of")

    utc_dt = datetime(2024, 1, 2, 5, 30, tzinfo=UTC)
    converted = ensure_taipei_datetime(utc_dt, "as_of")
    assert converted.tzinfo == TAIPEI_TZ
    assert converted.hour == 13
    assert converted.minute == 30


def test_order_and_fill_separate_decision_order_and_execution_times() -> None:
    decision_time = _tpe(2024, 1, 2, 13, 30)
    order_time = _tpe(2024, 1, 2, 13, 35)
    exec_time = _tpe(2024, 1, 3, 9, 0)

    order = Order(
        order_id="ORD-001",
        symbol="9001",
        side=OrderSide.BUY,
        shares=1000,
        decision_time=decision_time,
        order_time=order_time,
        reference_price=100.0,
    )
    assert order.currency == Currency.TWD
    assert order.order_time >= order.decision_time

    fill = Fill(
        fill_id="FILL-001",
        order_id=order.order_id,
        symbol=order.symbol,
        side=OrderSide.BUY,
        status=FillStatus.FILLED,
        requested_shares=1000,
        filled_shares=1000,
        price=101.0,
        decision_time=decision_time,
        order_time=order_time,
        execution_time=exec_time,
        commission=86.0,
        tax=0.0,
        slippage_cost=50.5,
    )
    assert fill.gross_amount == pytest.approx(101_000.0)
    assert fill.total_fees == pytest.approx(86.0)
    assert fill.net_cash_flow == pytest.approx(-101_086.0)


def test_order_rejects_order_time_before_decision_time() -> None:
    with pytest.raises(ValueError, match="order_time"):
        Order(
            order_id="ORD-BAD",
            symbol="9001",
            side=OrderSide.BUY,
            shares=1000,
            decision_time=_tpe(2024, 1, 2, 13, 30),
            order_time=_tpe(2024, 1, 2, 13, 29),
        )


def test_fill_blocks_same_bar_lookahead_execution() -> None:
    t_close = _tpe(2024, 1, 2, 13, 30)
    with pytest.raises(ValueError, match="look-ahead"):
        Fill(
            fill_id="FILL-LOOKAHEAD",
            order_id="ORD-001",
            symbol="9001",
            side=OrderSide.BUY,
            status=FillStatus.FILLED,
            requested_shares=1000,
            filled_shares=1000,
            price=100.0,
            decision_time=t_close,
            order_time=t_close,
            execution_time=t_close,
        )


def test_fill_rejection_requires_reason_and_zero_shares() -> None:
    decision_time = _tpe(2024, 1, 2, 13, 30)
    exec_time = _tpe(2024, 1, 3, 9, 0)

    with pytest.raises(ValueError, match="rejection_reason"):
        Fill(
            fill_id="FILL-REJ-BAD",
            order_id="ORD-002",
            symbol="9002",
            side=OrderSide.BUY,
            status=FillStatus.REJECTED,
            requested_shares=1000,
            filled_shares=0,
            price=0.0,
            decision_time=decision_time,
            order_time=decision_time,
            execution_time=exec_time,
        )

    rej = Fill(
        fill_id="FILL-REJ-OK",
        order_id="ORD-002",
        symbol="9002",
        side=OrderSide.BUY,
        status=FillStatus.REJECTED,
        requested_shares=1000,
        filled_shares=0,
        price=0.0,
        decision_time=decision_time,
        order_time=decision_time,
        execution_time=exec_time,
        rejection_reason="stock_halted",
    )
    assert rej.net_cash_flow == 0.0


def test_limit_order_requires_limit_price() -> None:
    with pytest.raises(ValueError, match="limit_price"):
        Order(
            order_id="ORD-LIM",
            symbol="9001",
            side=OrderSide.BUY,
            shares=1000,
            decision_time=_tpe(2024, 1, 2, 13, 30),
            order_time=_tpe(2024, 1, 2, 13, 30),
            order_type=OrderType.LIMIT,
        )


def test_position_and_portfolio_state_accounting_and_no_shared_defaults() -> None:
    val_time = _tpe(2024, 1, 2, 13, 30)
    pos = Position(
        symbol="9001",
        shares=2000,
        avg_cost=100.0,
        market_price=110.0,
        valuation_time=val_time,
    )
    assert pos.market_value == pytest.approx(220_000.0)
    assert pos.cost_basis == pytest.approx(200_000.0)
    assert pos.unrealized_pnl == pytest.approx(20_000.0)

    state = PortfolioState(
        valuation_time=val_time,
        cash=500_000.0,
        receivables=10_000.0,
        positions={"9001": pos},
    )
    assert state.market_value == pytest.approx(220_000.0)
    assert state.nav == pytest.approx(730_000.0)
    assert state.gross_exposure == pytest.approx(220_000.0 / 730_000.0)

    # Immutable mapping prevents accidental mutation
    with pytest.raises(TypeError):
        state.positions["9002"] = pos  # type: ignore[index]

    # Default positions instances are not shared mutable dicts
    empty_a = PortfolioState(valuation_time=val_time, cash=100_000.0)
    empty_b = PortfolioState(valuation_time=val_time, cash=200_000.0)
    assert len(empty_a.positions) == 0
    assert len(empty_b.positions) == 0

    # Negative cash and short shares are rejected
    with pytest.raises(ValueError, match="cash"):
        PortfolioState(valuation_time=val_time, cash=-1.0)
    with pytest.raises(ValueError, match="shares"):
        Position(
            symbol="9001",
            shares=-1000,
            avg_cost=100.0,
            market_price=100.0,
            valuation_time=val_time,
        )


def test_market_snapshot_enforces_availability_cutoff() -> None:
    bars = pd.DataFrame({"close": [100.0]}, index=pd.Index(["9001"], name="symbol"))
    as_of = _tpe(2024, 1, 2, 13, 30)
    future_avail = _tpe(2024, 1, 3, 9, 0)

    with pytest.raises(ValueError, match="available_at"):
        MarketSnapshot(
            trading_date=date(2024, 1, 2),
            as_of=as_of,
            available_at=future_avail,
            bars=bars,
        )


def test_market_data_view_rejects_future_prices_and_unannounced_fundamentals() -> None:
    as_of = _tpe(2024, 1, 5, 13, 30)

    future_prices = pd.DataFrame(
        {
            "date": [date(2024, 1, 5), date(2024, 1, 8)],
            "symbol": ["9001", "9001"],
            "close": [100.0, 102.0],
        }
    )
    with pytest.raises(ValueError, match="look-ahead"):
        MarketDataView(as_of=as_of, available_at=as_of, prices=future_prices)

    valid_prices = pd.DataFrame(
        {
            "date": [date(2024, 1, 5)],
            "symbol": ["9001"],
            "close": [100.0],
        }
    )
    future_fundamentals = pd.DataFrame(
        {
            "symbol": ["9001"],
            "field": ["roe"],
            "period_end": [date(2023, 12, 31)],
            "published_at": [_tpe(2024, 1, 8, 13, 30)],
            "available_at": [_tpe(2024, 1, 9, 9, 0)],
            "value": [0.15],
            "revision": [0],
        }
    )
    with pytest.raises(ValueError, match="look-ahead"):
        MarketDataView(
            as_of=as_of,
            available_at=as_of,
            prices=valid_prices,
            fundamentals=future_fundamentals,
        )

    missing_avail_fundamentals = pd.DataFrame(
        {
            "symbol": ["9001"],
            "field": ["roe"],
            "period_end": [date(2023, 12, 31)],
            "available_at": [pd.NaT],
            "value": [0.15],
        }
    )
    with pytest.raises(ValueError, match="null/NaT"):
        MarketDataView(
            as_of=as_of,
            available_at=as_of,
            prices=valid_prices,
            fundamentals=missing_avail_fundamentals,
        )


def test_corporate_action_and_backtest_result_invariants() -> None:
    avail = _tpe(2024, 1, 2, 9, 0)
    action = CorporateAction(
        symbol="9001",
        action_type=CorporateActionType.CASH_DIVIDEND,
        ex_date=date(2024, 1, 15),
        payment_date=date(2024, 1, 22),
        available_at=avail,
        cash_per_share=5.0,
    )
    assert action.currency == Currency.TWD

    with pytest.raises(ValueError, match="payment_date"):
        CorporateAction(
            symbol="9001",
            action_type=CorporateActionType.CASH_DIVIDEND,
            ex_date=date(2024, 1, 15),
            payment_date=date(2024, 1, 10),
            available_at=avail,
            cash_per_share=5.0,
        )

    res = BacktestResult(
        experiment_name="synthetic_smoke",
        config_hash="abc123",
        start_date=date(2024, 1, 2),
        end_date=date(2024, 1, 31),
        generated_at=_tpe(2024, 1, 31, 14, 0),
        initial_capital=1_000_000.0,
        daily_nav=pd.DataFrame({"date": [date(2024, 1, 2)], "nav": [1_000_000.0]}),
        positions=pd.DataFrame(),
        is_synthetic=True,
    )
    assert res.is_synthetic is True
    assert res.orders == ()
    assert res.fills == ()


def test_sell_fill_and_partial_fill_accounting() -> None:
    decision_time = _tpe(2024, 1, 2, 13, 30)
    order_time = _tpe(2024, 1, 2, 13, 35)
    exec_time = _tpe(2024, 1, 3, 9, 0)

    sell_fill = Fill(
        fill_id="FILL-SELL-1",
        order_id="ORD-SELL-1",
        symbol="9001",
        side=OrderSide.SELL,
        status=FillStatus.PARTIALLY_FILLED,
        requested_shares=2000,
        filled_shares=1000,
        price=105.0,
        decision_time=decision_time,
        order_time=order_time,
        execution_time=exec_time,
        commission=90.0,
        tax=315.0,
        rejection_reason="insufficient_volume_remainder_cancelled",
    )
    assert sell_fill.gross_amount == pytest.approx(105_000.0)
    assert sell_fill.total_fees == pytest.approx(405.0)
    assert sell_fill.net_cash_flow == pytest.approx(104_595.0)

    with pytest.raises(ValueError, match="rejection_reason"):
        Fill(
            fill_id="FILL-PARTIAL-BAD",
            order_id="ORD-SELL-2",
            symbol="9001",
            side=OrderSide.SELL,
            status=FillStatus.PARTIALLY_FILLED,
            requested_shares=2000,
            filled_shares=1000,
            price=105.0,
            decision_time=decision_time,
            order_time=order_time,
            execution_time=exec_time,
        )


def test_market_snapshot_duplicate_symbols_and_view_symbols_helper() -> None:
    as_of = _tpe(2024, 1, 5, 13, 30)
    dup_bars = pd.DataFrame(
        {"close": [100.0, 101.0]},
        index=pd.Index(["9001", "9001"], name="symbol"),
    )
    with pytest.raises(ValueError, match="unique"):
        MarketSnapshot(
            trading_date=date(2024, 1, 5),
            as_of=as_of,
            available_at=as_of,
            bars=dup_bars,
        )

    prices = pd.DataFrame(
        {
            "date": [date(2024, 1, 5), date(2024, 1, 5)],
            "symbol": ["9003", "9001"],
            "close": [80.0, 100.0],
        }
    )
    view = MarketDataView(as_of=as_of, available_at=as_of, prices=prices)
    assert list(view.symbols()) == ["9001", "9003"]

    naive_fund = pd.DataFrame(
        {
            "symbol": ["9001"],
            "field": ["roe"],
            "period_end": [date(2023, 12, 31)],
            "available_at": [datetime(2024, 1, 4, 9, 0)],
            "value": [0.15],
        }
    )
    with pytest.raises(ValueError, match="timezone-aware"):
        MarketDataView(
            as_of=as_of,
            available_at=as_of,
            prices=prices,
            fundamentals=naive_fund,
        )
