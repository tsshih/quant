"""Unit tests for DataValidator covering duplicates, nulls, units, OHLC, PIT, and gaps."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import pandas as pd
import pytest

from tests.fixtures.synthetic_market import SyntheticMarketBundle
from twquant.data.calendar import TaiwanTradingCalendar
from twquant.data.providers import InMemoryDataProvider
from twquant.data.schemas import DatasetName
from twquant.data.storage import ParquetDuckDBStorage
from twquant.data.sync import DataSyncPipeline
from twquant.data.validator import DataValidator, ValidationSeverity
from twquant.domain import TAIPEI_TZ


@pytest.mark.synthetic
def test_validator_passes_clean_synthetic_storage_and_reports_source_gaps(
    tmp_path: Path,
    synthetic_market: SyntheticMarketBundle,
) -> None:
    cal = TaiwanTradingCalendar.from_trading_days(synthetic_market.trading_days)
    storage = ParquetDuckDBStorage(tmp_path / "data")
    provider = InMemoryDataProvider(
        {
            DatasetName.DAILY_PRICES.value: synthetic_market.prices,
            DatasetName.TOTAL_RETURN_PRICES.value: synthetic_market.total_return_prices,
            DatasetName.FUNDAMENTALS.value: synthetic_market.fundamentals,
        },
        provider_name="finmind",
    )
    pipeline = DataSyncPipeline(provider=provider, storage=storage, calendar=cal)
    for ds in (
        DatasetName.DAILY_PRICES,
        DatasetName.TOTAL_RETURN_PRICES,
        DatasetName.FUNDAMENTALS,
    ):
        pipeline.sync_dataset(
            ds,
            start_date=date(2023, 1, 1),
            end_date=synthetic_market.trading_days[-1],
            source_version="synthetic-seed42",
        )

    validator = DataValidator(calendar=cal)
    report = validator.validate_storage(
        storage,
        expected_start_date=synthetic_market.trading_days[0],
        expected_end_date=synthetic_market.trading_days[-1],
    )
    assert report.passed is True
    assert report.error_count == 0
    assert len(report.coverage) == 3
    assert all(cov.source == "finmind" and cov.fetched_at is not None for cov in report.coverage)
    assert any("Delisted" in gap for gap in report.source_gaps)


def test_validator_detects_duplicates_ohlc_units_and_missing_trading_days() -> None:
    cal = TaiwanTradingCalendar.from_trading_days(
        (date(2024, 1, 2), date(2024, 1, 3), date(2024, 1, 4))
    )
    avail = datetime(2024, 1, 2, 13, 30, tzinfo=TAIPEI_TZ)
    bad_prices = pd.DataFrame(
        [
            # Duplicate row 1 + OHLC violation (high < open)
            {
                "date": date(2024, 1, 2),
                "symbol": "9001",
                "open": 105.0,
                "high": 100.0,
                "low": 99.0,
                "close": 101.0,
                "volume": 1000,
                "turnover": 101_000.0,
                "is_halted": False,
                "currency": "USD",  # wrong currency
                "available_at": avail,
            },
            # Duplicate primary key (2024-01-02, 9001) + negative volume
            {
                "date": date(2024, 1, 2),
                "symbol": "9001",
                "open": 100.0,
                "high": 102.0,
                "low": 99.0,
                "close": 101.0,
                "volume": -100,
                "turnover": 101_000.0,
                "is_halted": False,
                "currency": "TWD",
                "available_at": avail,
            },
        ]
    )
    validator = DataValidator(calendar=cal)
    issues, coverage = validator.validate_dataframe(
        DatasetName.DAILY_PRICES,
        bad_prices,
        expected_start_date=date(2024, 1, 2),
        expected_end_date=date(2024, 1, 4),
    )

    checks = {issue.check for issue in issues}
    assert "duplicate_primary_keys" in checks
    assert "ohlc_sanity" in checks
    assert "currency_unit" in checks
    assert "volume_unit" in checks
    assert "historical_trading_day_gaps" in checks
    assert coverage.missing_trading_days == (date(2024, 1, 3), date(2024, 1, 4))


def test_validator_catches_fundamental_pit_violations() -> None:
    bad_fund = pd.DataFrame(
        [
            # Missing available_at
            {
                "symbol": "9001",
                "field": "roe",
                "period_end": date(2023, 12, 31),
                "published_at": pd.NaT,
                "available_at": pd.NaT,
                "value": 0.15,
                "revision": 0,
            },
            # Illegal period_end backfill (available_at on period_end)
            {
                "symbol": "9002",
                "field": "roe",
                "period_end": date(2023, 12, 31),
                "published_at": datetime(2023, 12, 31, 13, 30, tzinfo=TAIPEI_TZ),
                "available_at": datetime(2023, 12, 31, 13, 30, tzinfo=TAIPEI_TZ),
                "value": 0.12,
                "revision": 0,
            },
            # available_at precedes published_at
            {
                "symbol": "9003",
                "field": "roe",
                "period_end": date(2023, 12, 31),
                "published_at": datetime(2024, 3, 20, 14, 0, tzinfo=TAIPEI_TZ),
                "available_at": datetime(2024, 3, 19, 9, 0, tzinfo=TAIPEI_TZ),
                "value": 0.10,
                "revision": 0,
            },
        ]
    )
    bad_fund["published_at"] = pd.to_datetime(bad_fund["published_at"], utc=True).dt.tz_convert(
        TAIPEI_TZ
    )
    bad_fund["available_at"] = pd.to_datetime(bad_fund["available_at"], utc=True).dt.tz_convert(
        TAIPEI_TZ
    )

    validator = DataValidator()
    issues, _ = validator.validate_dataframe(DatasetName.FUNDAMENTALS, bad_fund)
    error_checks = {i.check for i in issues if i.severity == ValidationSeverity.ERROR}
    assert "pit_missing_available_at" in error_checks
    assert "pit_period_end_backfill" in error_checks
    assert "pit_available_before_published" in error_checks
