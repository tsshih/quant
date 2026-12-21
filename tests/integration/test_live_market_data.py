"""Explicitly opt-in live market data integration tests (skipped unless --run-live)."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import pytest

from twquant.data import (
    DatasetName,
    DataSyncPipeline,
    FinMindProvider,
    OfficialSecurityMasterProvider,
    ParquetDuckDBStorage,
    PointInTimeDataLoader,
    TaiwanTradingCalendar,
    TPExProvider,
    TWSEProvider,
    UrllibHttpClient,
)
from twquant.domain import TAIPEI_TZ


@pytest.mark.live
def test_live_finmind_vs_twse_and_tpex_single_month_cross_check(tmp_path: Path) -> None:
    """Verify live FinMind 2330 & 6488 against official TWSE/TPEx endpoints."""
    http = UrllibHttpClient()
    fm = FinMindProvider(http_client=http, min_request_interval_sec=0.3)
    twse = TWSEProvider(http_client=http, min_request_interval_sec=0.5)
    tpex = TPExProvider(http_client=http, min_request_interval_sec=0.5)

    start, end = date(2024, 1, 2), date(2024, 1, 5)
    fm_2330 = fm.fetch(DatasetName.DAILY_PRICES.value, start, end, symbols=["2330"])
    tw_2330 = twse.fetch(DatasetName.DAILY_PRICES.value, start, end, symbols=["2330"])
    assert len(fm_2330) == len(tw_2330) > 0
    assert fm_2330.iloc[0]["close"] == pytest.approx(tw_2330.iloc[0]["close"])
    assert int(fm_2330.iloc[0]["volume"]) == int(tw_2330.iloc[0]["volume"])

    fm_6488 = fm.fetch(DatasetName.DAILY_PRICES.value, start, end, symbols=["6488"])
    tp_6488 = tpex.fetch(DatasetName.DAILY_PRICES.value, start, end, symbols=["6488"])
    assert len(fm_6488) == len(tp_6488) > 0
    assert fm_6488.iloc[0]["close"] == pytest.approx(tp_6488.iloc[0]["close"])

    # Live calendar & security master roundtrip into Parquet + PIT loader
    storage = ParquetDuckDBStorage(tmp_path / "data")
    cal_pipe = DataSyncPipeline(twse, storage, TaiwanTradingCalendar())
    cal_pipe.sync_dataset(DatasetName.TRADING_CALENDAR, start_date=start, end_date=end)
    cal = TaiwanTradingCalendar.from_dataframe(storage.read(DatasetName.TRADING_CALENDAR.value))

    sec_pipe = DataSyncPipeline(OfficialSecurityMasterProvider(twse, tpex), storage, cal)
    sec_pipe.sync_dataset(
        DatasetName.SECURITY_MASTER,
        start_date=start,
        end_date=end,
        symbols=["2330", "0050", "6488", "1701"],
    )
    price_pipe = DataSyncPipeline(fm, storage, cal)
    price_pipe.sync_dataset(
        DatasetName.DAILY_PRICES, start_date=start, end_date=end, symbols=["2330", "0050"]
    )
    loader = PointInTimeDataLoader(storage, cal)
    view = loader.view(datetime(2024, 1, 5, 13, 30, tzinfo=TAIPEI_TZ), lookback_days=4)
    assert view.prices["date"].nunique() == 4
    assert view.security_master is not None
    assert view.security_master.set_index("symbol").loc["0050", "security_type"] == "etf"
