"""Unit tests verifying synthetic market fixtures (reproducibility, units, scenarios)."""

from __future__ import annotations

import pandas as pd
import pytest

from tests.fixtures.synthetic_market import (
    DELAYED_FILING_DAY_INDEX,
    DELAYED_FILING_SYMBOL,
    DIVIDEND_CASH_PER_SHARE,
    DIVIDEND_EX_DAY_INDEX,
    DIVIDEND_SYMBOL,
    GAP_DAY_INDEX,
    GAP_RETURN,
    GAP_SYMBOL,
    HALT_DAY_INDICES,
    HALT_SYMBOL,
    MARKET_CLOSE_TIME,
    MARKET_OPEN_TIME,
    NORMAL_FILING_DAY_INDEX,
    SYNTHETIC_COMMON_SYMBOLS,
    SyntheticMarketBundle,
    generate_synthetic_market,
    taipei_dt,
)
from twquant.config import AppConfig
from twquant.domain import TAIPEI_TZ, Currency


@pytest.mark.synthetic
def test_synthetic_fixture_reproducibility() -> None:
    bundle_a = generate_synthetic_market(seed=42)
    bundle_b = generate_synthetic_market(seed=42)
    bundle_diff = generate_synthetic_market(seed=99)

    pd.testing.assert_frame_equal(bundle_a.prices, bundle_b.prices)
    pd.testing.assert_frame_equal(bundle_a.total_return_prices, bundle_b.total_return_prices)
    pd.testing.assert_frame_equal(bundle_a.fundamentals, bundle_b.fundamentals)
    pd.testing.assert_frame_equal(bundle_a.security_master, bundle_b.security_master)
    assert bundle_a.corporate_actions == bundle_b.corporate_actions
    assert not bundle_a.prices["close"].equals(bundle_diff.prices["close"])


@pytest.mark.synthetic
def test_synthetic_fixture_dimensions_types_and_units(
    synthetic_market: SyntheticMarketBundle,
    synthetic_config: AppConfig,
) -> None:
    assert synthetic_market.is_synthetic is True
    assert synthetic_config.experiment.synthetic is True
    assert len(SYNTHETIC_COMMON_SYMBOLS) >= 5
    assert len(synthetic_market.trading_days) >= 20
    assert synthetic_market.currency == Currency.TWD

    prices = synthetic_market.prices
    assert set(SYNTHETIC_COMMON_SYMBOLS).issubset(set(prices["symbol"].unique()))
    assert prices["volume"].dtype == "int64"
    assert prices["is_halted"].dtype == "bool"
    assert (prices["currency"] == "TWD").all()
    assert prices["available_at"].dt.tz == TAIPEI_TZ

    # Active (non-halted) bars must satisfy OHLC sanity & positive board-lot volumes
    active = prices[~prices["is_halted"]]
    assert (active["open"] > 0).all()
    assert (active["high"] >= active[["open", "close"]].max(axis=1)).all()
    assert (active["low"] <= active[["open", "close"]].min(axis=1)).all()
    assert (active["volume"] > 0).all()
    assert (active["volume"] % 1000 == 0).all()
    assert (active["turnover"] > 0).all()


@pytest.mark.synthetic
def test_synthetic_fixture_contains_halt_gap_dividend_and_delayed_filing(
    synthetic_market: SyntheticMarketBundle,
) -> None:
    prices = synthetic_market.prices
    tr = synthetic_market.total_return_prices
    days = synthetic_market.trading_days

    # 1. Halt scenario: zero volume/turnover, NaN intraday open/high/low
    halt_dates = {days[i] for i in HALT_DAY_INDICES}
    halted_rows = prices[(prices["symbol"] == HALT_SYMBOL) & (prices["date"].isin(halt_dates))]
    assert len(halted_rows) == len(HALT_DAY_INDICES)
    assert halted_rows["is_halted"].all()
    assert (halted_rows["volume"] == 0).all()
    assert (halted_rows["turnover"] == 0.0).all()
    assert halted_rows["open"].isna().all()

    # 2. Overnight price gap scenario
    gap_prev = prices[
        (prices["symbol"] == GAP_SYMBOL) & (prices["date"] == days[GAP_DAY_INDEX - 1])
    ]["close"].iloc[0]
    gap_open = prices[(prices["symbol"] == GAP_SYMBOL) & (prices["date"] == days[GAP_DAY_INDEX])][
        "open"
    ].iloc[0]
    assert (gap_open / gap_prev - 1.0) == pytest.approx(GAP_RETURN, abs=1e-3)

    # 3. Cash dividend scenario: raw price drops while total-return price preserves value
    ex_day = days[DIVIDEND_EX_DAY_INDEX]
    prev_day = days[DIVIDEND_EX_DAY_INDEX - 1]
    raw_prev = prices[(prices["symbol"] == DIVIDEND_SYMBOL) & (prices["date"] == prev_day)][
        "close"
    ].iloc[0]
    raw_ex = prices[(prices["symbol"] == DIVIDEND_SYMBOL) & (prices["date"] == ex_day)][
        "close"
    ].iloc[0]
    tr_prev = tr[(tr["symbol"] == DIVIDEND_SYMBOL) & (tr["date"] == prev_day)]["tr_close"].iloc[0]
    tr_ex = tr[(tr["symbol"] == DIVIDEND_SYMBOL) & (tr["date"] == ex_day)]["tr_close"].iloc[0]
    assert len(synthetic_market.corporate_actions) == 1
    assert synthetic_market.corporate_actions[0].cash_per_share == DIVIDEND_CASH_PER_SHARE
    # Raw price drops approximately by cash dividend while TR ratio reflects only market move
    assert (tr_ex / tr_prev) > (raw_ex / raw_prev) + 0.03

    # 4. Delayed announcement PIT isolation
    before_delayed_as_of = taipei_dt(days[NORMAL_FILING_DAY_INDEX + 2], MARKET_CLOSE_TIME)
    view_before = synthetic_market.build_view(before_delayed_as_of)
    assert view_before.is_synthetic is True
    assert view_before.fundamentals is not None
    visible_before = set(view_before.fundamentals["symbol"].unique())
    assert DELAYED_FILING_SYMBOL not in visible_before
    assert "9001" in visible_before

    after_delayed_as_of = taipei_dt(days[DELAYED_FILING_DAY_INDEX + 1], MARKET_OPEN_TIME)
    view_after = synthetic_market.build_view(after_delayed_as_of)
    assert view_after.fundamentals is not None
    assert DELAYED_FILING_SYMBOL in set(view_after.fundamentals["symbol"].unique())


@pytest.mark.synthetic
def test_synthetic_snapshot_construction(synthetic_market: SyntheticMarketBundle) -> None:
    day = synthetic_market.trading_days[DIVIDEND_EX_DAY_INDEX]
    snapshot = synthetic_market.build_snapshot(day)
    assert snapshot.is_synthetic is True
    assert snapshot.trading_date == day
    assert snapshot.available_at <= snapshot.as_of
    assert len(snapshot.corporate_actions) == 1
    assert snapshot.corporate_actions[0].symbol == DIVIDEND_SYMBOL
