"""Offline unit tests for PointInTimeDataLoader (PIT revisions, delistings, industry changes)."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import pandas as pd
import pytest

from tests.fixtures.synthetic_market import (
    DELAYED_FILING_DAY_INDEX,
    DELAYED_FILING_SYMBOL,
    DIVIDEND_EX_DAY_INDEX,
    DIVIDEND_SYMBOL,
    MARKET_CLOSE_TIME,
    MARKET_OPEN_TIME,
    NORMAL_FILING_DAY_INDEX,
    SyntheticMarketBundle,
    taipei_dt,
)
from twquant.data.calendar import TaiwanTradingCalendar
from twquant.data.loader import PointInTimeDataLoader
from twquant.data.schemas import DatasetName
from twquant.data.storage import ParquetDuckDBStorage
from twquant.domain import TAIPEI_TZ
from twquant.interfaces import MarketDataLoader


def _seed_storage(tmp_path: Path, bundle: SyntheticMarketBundle) -> ParquetDuckDBStorage:
    storage = ParquetDuckDBStorage(tmp_path / "data")
    storage.write(DatasetName.DAILY_PRICES.value, bundle.prices)
    storage.write(DatasetName.TOTAL_RETURN_PRICES.value, bundle.total_return_prices)

    # Augment fundamentals with a future restatement (revision=1) AND an unknown-available_at row
    days = bundle.trading_days
    extra_fund = pd.DataFrame(
        [
            {
                "symbol": "9001",
                "field": "roe",
                "period_end": date(2023, 12, 31),
                "published_at": taipei_dt(days[17], MARKET_CLOSE_TIME),
                "available_at": taipei_dt(days[18], MARKET_OPEN_TIME),
                "value": 0.99,  # restated value available only from day 18
                "revision": 1,
            },
            {
                "symbol": "9005",
                "field": "roe",
                "period_end": date(2023, 12, 31),
                "published_at": pd.NaT,
                "available_at": pd.NaT,  # unknown announcement -> must never leak into view
                "value": 0.77,
                "revision": 1,
            },
        ]
    )
    fund_all = pd.concat([bundle.fundamentals, extra_fund], ignore_index=True)
    storage.write(DatasetName.FUNDAMENTALS.value, fund_all)

    # Security master with a later-delisted stock ("9099") and an industry reclassification
    sec_rows = []
    for row in bundle.security_master.itertuples(index=False):
        sec_rows.append(
            {
                "symbol": row.symbol,
                "market": row.market,
                "security_type": row.security_type,
                "industry": row.industry,
                "listing_date": row.listing_date,
                "delisting_date": row.delisting_date,
                "effective_date": days[0],
                "available_at": taipei_dt(days[0], MARKET_OPEN_TIME),
                "is_synthetic": True,
            }
        )
    sec_rows.extend(
        [
            {
                "symbol": "9099",
                "market": "TWSE",
                "security_type": "common_stock",
                "industry": "LegacyTech",
                "listing_date": date(2015, 1, 5),
                "delisting_date": days[16],  # delisted on day 16
                "effective_date": days[0],
                "available_at": taipei_dt(days[0], MARKET_OPEN_TIME),
                "is_synthetic": True,
            },
            {
                "symbol": "9099",
                "market": "TWSE",
                "security_type": "common_stock",
                "industry": "AIHardware",  # industry change effective day 10
                "listing_date": date(2015, 1, 5),
                "delisting_date": days[16],
                "effective_date": days[10],
                "available_at": taipei_dt(days[10], MARKET_OPEN_TIME),
                "is_synthetic": True,
            },
        ]
    )
    storage.write(DatasetName.SECURITY_MASTER.value, pd.DataFrame(sec_rows))

    ca_df = pd.DataFrame(
        [
            {
                "symbol": ca.symbol,
                "action_type": ca.action_type.value,
                "ex_date": ca.ex_date,
                "payment_date": ca.payment_date,
                "cash_per_share": ca.cash_per_share,
                "share_ratio": ca.share_ratio,
                "currency": ca.currency.value,
                "available_at": ca.available_at,
            }
            for ca in bundle.corporate_actions
        ]
    )
    storage.write(DatasetName.CORPORATE_ACTIONS.value, ca_df)
    return storage


@pytest.mark.synthetic
def test_pit_loader_enforces_revisions_delayed_filings_and_lookback(
    tmp_path: Path,
    synthetic_market: SyntheticMarketBundle,
) -> None:
    storage = _seed_storage(tmp_path, synthetic_market)
    cal = TaiwanTradingCalendar.from_trading_days(synthetic_market.trading_days)
    loader = PointInTimeDataLoader(storage=storage, calendar=cal, is_synthetic=True)
    assert isinstance(loader, MarketDataLoader)

    days = synthetic_market.trading_days

    # Reject naive datetime
    with pytest.raises(ValueError, match="timezone-aware"):
        loader.view(datetime(2024, 1, 10, 13, 30))

    # Day 6 close: normal filings visible, delayed filer (day 15) & revision=1 (day 18) NOT visible
    as_of_early = taipei_dt(days[NORMAL_FILING_DAY_INDEX + 3], MARKET_CLOSE_TIME)
    view_early = loader.view(as_of_early, lookback_days=5)

    assert view_early.is_synthetic is True
    assert view_early.prices["date"].nunique() == 5
    assert view_early.prices["date"].max() == days[NORMAL_FILING_DAY_INDEX + 3]
    assert view_early.total_return_prices is not None
    assert "0050" in set(view_early.total_return_prices["symbol"].unique())

    assert view_early.fundamentals is not None
    assert DELAYED_FILING_SYMBOL not in set(view_early.fundamentals["symbol"].unique())
    roe_9001_early = view_early.fundamentals[
        (view_early.fundamentals["symbol"] == "9001") & (view_early.fundamentals["field"] == "roe")
    ]
    assert len(roe_9001_early) == 1
    assert roe_9001_early.iloc[0]["revision"] == 0
    assert roe_9001_early.iloc[0]["value"] == pytest.approx(0.10)

    # Unknown available_at row on 9005 (revision=1) must NOT appear at any as_of
    roe_9005 = view_early.fundamentals[
        (view_early.fundamentals["symbol"] == "9005") & (view_early.fundamentals["field"] == "roe")
    ]
    assert list(roe_9005["revision"]) == [0]

    # Day 19 close: delayed filer AND revision=1 restatement ARE now visible
    as_of_late = taipei_dt(days[19], MARKET_CLOSE_TIME)
    view_late = loader.view(as_of_late)
    assert view_late.fundamentals is not None
    assert DELAYED_FILING_SYMBOL in set(view_late.fundamentals["symbol"].unique())
    assert DELAYED_FILING_DAY_INDEX < 19
    roe_9001_late = view_late.fundamentals[
        (view_late.fundamentals["symbol"] == "9001") & (view_late.fundamentals["field"] == "roe")
    ]
    assert len(roe_9001_late) == 1
    assert roe_9001_late.iloc[0]["revision"] == 1
    assert roe_9001_late.iloc[0]["value"] == pytest.approx(0.99)


@pytest.mark.synthetic
def test_pit_loader_preserves_delisted_stocks_and_industry_history_without_survivorship_bias(
    tmp_path: Path,
    synthetic_market: SyntheticMarketBundle,
) -> None:
    storage = _seed_storage(tmp_path, synthetic_market)
    cal = TaiwanTradingCalendar.from_trading_days(synthetic_market.trading_days)
    loader = PointInTimeDataLoader(storage=storage, calendar=cal, is_synthetic=True)
    days = synthetic_market.trading_days

    # Day 5 (before industry change on day 10 and delisting on day 16): 9099 is active as LegacyTech
    view_day5 = loader.view(taipei_dt(days[5], MARKET_CLOSE_TIME))
    assert view_day5.security_master is not None
    sec_day5 = view_day5.security_master.set_index("symbol")
    assert "9099" in sec_day5.index
    assert sec_day5.loc["9099", "industry"] == "LegacyTech"

    # Day 12 (after industry change, still before delisting): 9099 is active as AIHardware
    view_day12 = loader.view(taipei_dt(days[12], MARKET_CLOSE_TIME))
    assert view_day12.security_master is not None
    sec_day12 = view_day12.security_master.set_index("symbol")
    assert "9099" in sec_day12.index
    assert sec_day12.loc["9099", "industry"] == "AIHardware"

    # Day 20 (after delisting on day 16): 9099 is no longer in active PIT security_master
    view_day20 = loader.view(taipei_dt(days[20], MARKET_CLOSE_TIME))
    assert view_day20.security_master is not None
    assert "9099" not in set(view_day20.security_master["symbol"])


@pytest.mark.synthetic
def test_pit_loader_snapshot_joins_metadata_and_corporate_actions(
    tmp_path: Path,
    synthetic_market: SyntheticMarketBundle,
) -> None:
    storage = _seed_storage(tmp_path, synthetic_market)
    cal = TaiwanTradingCalendar.from_trading_days(synthetic_market.trading_days)
    loader = PointInTimeDataLoader(storage=storage, calendar=cal, is_synthetic=True)
    ex_day = synthetic_market.trading_days[DIVIDEND_EX_DAY_INDEX]

    snapshot = loader.snapshot(datetime.combine(ex_day, MARKET_CLOSE_TIME, tzinfo=TAIPEI_TZ))
    assert snapshot.trading_date == ex_day
    assert snapshot.is_synthetic is True
    assert "industry" in snapshot.bars.columns
    assert snapshot.bars.loc["9001", "market"] == "TWSE"
    assert len(snapshot.corporate_actions) == 1
    assert snapshot.corporate_actions[0].symbol == DIVIDEND_SYMBOL
