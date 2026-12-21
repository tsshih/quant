"""Unit tests for ParquetDuckDBStorage and idempotent DataSyncPipeline."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from tests.fixtures.synthetic_market import SyntheticMarketBundle
from twquant.data.calendar import TaiwanTradingCalendar
from twquant.data.providers import InMemoryDataProvider
from twquant.data.schemas import DatasetName, StorageTier
from twquant.data.storage import ParquetDuckDBStorage
from twquant.data.sync import DataSyncPipeline, compute_required_fetch_start
from twquant.domain import TAIPEI_TZ
from twquant.interfaces import DataStorage


@pytest.mark.synthetic
def test_storage_protocol_tiers_parquet_roundtrip_and_duckdb_query(
    tmp_path: Path,
    synthetic_market: SyntheticMarketBundle,
) -> None:
    storage = ParquetDuckDBStorage(tmp_path / "data")
    assert isinstance(storage, DataStorage)

    for tier in StorageTier:
        assert (tmp_path / "data" / tier.value).is_dir()

    v1 = storage.write(
        DatasetName.DAILY_PRICES.value,
        synthetic_market.prices,
        metadata={"source": "synthetic", "source_version": "seed42"},
    )
    assert v1 == "v0001"
    assert storage.list_versions(DatasetName.DAILY_PRICES.value) == ("v0001",)

    # Re-writing identical data is idempotent (no v0002 created)
    v1_again = storage.write(DatasetName.DAILY_PRICES.value, synthetic_market.prices)
    assert v1_again == "v0001"
    assert storage.list_versions(DatasetName.DAILY_PRICES.value) == ("v0001",)

    # Offline Parquet read preserves types & Asia/Taipei timezone
    loaded = storage.read(DatasetName.DAILY_PRICES.value)
    assert len(loaded) == len(synthetic_market.prices)
    assert loaded["available_at"].dt.tz == TAIPEI_TZ
    assert loaded["volume"].dtype == "int64"

    # Offline DuckDB parameterized SQL query directly on Parquet
    queried = storage.query_dataset(
        DatasetName.DAILY_PRICES.value,
        where_sql="symbol = ? AND date <= ?",
        params=["9001", synthetic_market.trading_days[4]],
        order_by="date ASC",
    )
    assert len(queried) == 5
    assert set(queried["symbol"].unique()) == {"9001"}
    assert queried["available_at"].dt.tz == TAIPEI_TZ


@pytest.mark.synthetic
def test_incremental_sync_is_idempotent_and_deduplicates_overlaps(
    tmp_path: Path,
    synthetic_market: SyntheticMarketBundle,
) -> None:
    cal = TaiwanTradingCalendar.from_trading_days(synthetic_market.trading_days)
    storage = ParquetDuckDBStorage(tmp_path / "data")
    provider = InMemoryDataProvider(
        {DatasetName.DAILY_PRICES.value: synthetic_market.prices},
        provider_name="synthetic",
    )
    pipeline = DataSyncPipeline(provider=provider, storage=storage, calendar=cal)

    days = synthetic_market.trading_days
    # 1. Initial sync of first 15 trading days
    res1 = pipeline.sync_dataset(
        DatasetName.DAILY_PRICES,
        start_date=days[0],
        end_date=days[14],
        source_version="test-v1",
    )
    assert res1.raw_written is True
    assert res1.processed_written is True
    assert res1.processed_version == "v0001"
    assert res1.processed_rows == 15 * 6

    # 2. Repeat identical incremental sync -> MUST NOT write new files or duplicate rows
    res2 = pipeline.sync_dataset(
        DatasetName.DAILY_PRICES,
        start_date=days[0],
        end_date=days[14],
        source_version="test-v1",
    )
    assert res2.raw_written is False
    assert res2.processed_written is False
    assert res2.raw_version == res1.raw_version
    assert res2.processed_version == res1.processed_version
    assert storage.list_versions(DatasetName.DAILY_PRICES.value, tier=StorageTier.PROCESSED) == (
        "v0001",
    )
    parquet_files = list(
        (tmp_path / "data" / "processed" / DatasetName.DAILY_PRICES.value).glob("*.parquet")
    )
    assert len(parquet_files) == 1

    # 3. Overlapping incremental sync (days 10..24) merges cleanly without duplicates
    res3 = pipeline.sync_dataset(
        DatasetName.DAILY_PRICES,
        start_date=days[10],
        end_date=days[-1],
        source_version="test-v1",
    )
    assert res3.processed_written is True
    assert res3.processed_version == "v0002"
    assert res3.processed_rows == len(days) * 6

    final_df = storage.read(DatasetName.DAILY_PRICES.value)
    assert len(final_df) == len(days) * 6
    assert not final_df.duplicated(subset=["date", "symbol"]).any()

    # 4. Re-running overlapping slice again -> no-op
    res4 = pipeline.sync_dataset(
        DatasetName.DAILY_PRICES,
        start_date=days[10],
        end_date=days[-1],
        source_version="test-v1",
    )
    assert res4.processed_written is False
    assert res4.processed_version == "v0002"


def test_sync_resolves_date_only_fundamental_and_preserves_unknown_as_nat(tmp_path: Path) -> None:
    cal = TaiwanTradingCalendar(holidays=(date(2024, 1, 1),))
    storage = ParquetDuckDBStorage(tmp_path / "data")
    fund_raw = pd.DataFrame(
        [
            {
                "symbol": "9001",
                "field": "roe",
                "period_end": date(2023, 12, 31),
                # Date-only Friday -> next trading day Monday 2024-04-01
                "published_at": "2024-03-29",
                "available_at": pd.NaT,
                "value": 0.18,
                "revision": 0,
            },
            {
                "symbol": "9002",
                "field": "roe",
                "period_end": date(2023, 12, 31),
                "published_at": None,  # unknown -> must stay NaT, NOT 2023-12-31
                "available_at": pd.NaT,
                "value": 0.12,
                "revision": 0,
            },
        ]
    )
    provider = InMemoryDataProvider({DatasetName.FUNDAMENTALS.value: fund_raw})
    pipeline = DataSyncPipeline(provider=provider, storage=storage, calendar=cal)

    pipeline.sync_dataset(
        DatasetName.FUNDAMENTALS,
        start_date=date(2023, 1, 1),
        end_date=date(2024, 12, 31),
    )

    processed = storage.read(DatasetName.FUNDAMENTALS.value)
    row_9001 = processed[processed["symbol"] == "9001"].iloc[0]
    row_9002 = processed[processed["symbol"] == "9002"].iloc[0]
    assert row_9001["available_at"].to_pydatetime() == cal.market_open(date(2024, 4, 1))
    assert pd.isna(row_9002["available_at"])


def test_compute_required_fetch_start_includes_price_and_fundamental_lookback() -> None:
    cal = TaiwanTradingCalendar()
    price_start, fund_start = compute_required_fetch_start(
        date(2015, 1, 5),
        cal,
        price_lookback_trading_days=120,
        fundamental_lookback_calendar_days=460,
    )
    assert price_start < date(2014, 8, 1)
    assert fund_start < date(2013, 10, 15)
