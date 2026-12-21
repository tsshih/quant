"""Independent P1 data correctness, storage, sync, provider, and validation audit tests.

All datasets constructed in this file are strictly synthetic (never real TWSE/TPEx/MOPS data).
"""

from __future__ import annotations

import urllib.request
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from twquant.data.calendar import TaiwanTradingCalendar
from twquant.data.loader import PointInTimeDataLoader
from twquant.data.providers import (
    DataProviderError,
    FinMindProvider,
    InMemoryDataProvider,
    TPExProvider,
    TWSEProvider,
    parse_roc_date,
)
from twquant.data.schemas import (
    DatasetName,
    get_dataset_schema,
    normalize_dataframe_types,
)
from twquant.data.storage import ParquetDuckDBStorage, compute_dataframe_sha256
from twquant.data.sync import DataSyncPipeline
from twquant.data.validator import DataValidator, ValidationSeverity
from twquant.domain import TAIPEI_TZ, Currency

# Representative Taiwan symbol set requested by audit scope (synthetic values only)
AUDIT_SYMBOLS = ("2330", "0050", "2317", "7749", "2475", "3034")


def _tpe(day: date, hour: int = 13, minute: int = 30) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=TAIPEI_TZ)


def _build_handcrafted_prices() -> tuple[tuple[date, ...], pd.DataFrame]:
    """Hand-built synthetic prices (expected values NOT produced by production code)."""
    days = (
        date(2024, 1, 2),
        date(2024, 1, 3),
        date(2024, 1, 4),
        date(2024, 1, 5),
        date(2024, 1, 8),
    )
    rows: list[dict[str, Any]] = []
    base = {
        "2330": 590.0,
        "0050": 135.0,
        "2317": 104.0,
        "7749": 88.0,  # synthetic TPEx / later-IPO symbol
        "2475": 12.0,  # synthetic delisted stock
        "3034": 420.0,  # synthetic historically suspended stock
    }
    for d_idx, day in enumerate(days):
        for sym in AUDIT_SYMBOLS:
            # 2475 delisted after 2024-01-04
            if sym == "2475" and day > date(2024, 1, 4):
                continue
            # 7749 IPO on 2024-01-04
            if sym == "7749" and day < date(2024, 1, 4):
                continue
            # 3034 suspended on 2024-01-04
            if sym == "3034" and day == date(2024, 1, 4):
                rows.append(
                    {
                        "date": day,
                        "symbol": sym,
                        "open": float("nan"),
                        "high": float("nan"),
                        "low": float("nan"),
                        "close": base[sym] + d_idx - 1,
                        "volume": 0,
                        "turnover": 0.0,
                        "is_halted": True,
                        "currency": Currency.TWD.value,
                        "available_at": _tpe(day, 13, 30),
                    }
                )
                continue

            o = base[sym] + d_idx
            h = o + 3.0
            low = o - 2.0
            c = o + 1.0
            vol = 100_000 * (d_idx + 1)
            rows.append(
                {
                    "date": day,
                    "symbol": sym,
                    "open": o,
                    "high": h,
                    "low": low,
                    "close": c,
                    "volume": vol,
                    "turnover": round(c * vol, 2),
                    "is_halted": False,
                    "currency": Currency.TWD.value,
                    "available_at": _tpe(day, 13, 30),
                }
            )
    return days, pd.DataFrame(rows)


class _StubHttp:
    def __init__(self, responses: list[Any]) -> None:
        self._responses = list(responses)
        self.calls: list[tuple[str, dict[str, str]]] = []

    def get_json(
        self,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float = 30.0,
    ) -> Any:
        self.calls.append((url, dict(params or {})))
        if not self._responses:
            raise AssertionError("Unexpected extra HTTP call")
        resp = self._responses.pop(0)
        if isinstance(resp, Exception):
            raise resp
        return resp


@pytest.mark.synthetic
def test_raw_vs_normalized_units_and_roc_dates() -> None:
    twse_http = _StubHttp(
        [
            {
                "stat": "OK",
                "data": [
                    [
                        "113/01/02",
                        "25,123,000",
                        "14,897,939,000",
                        "590.00",
                        "595.00",
                        "589.00",
                        "593.00",
                    ],
                ],
            }
        ]
    )
    df_twse = TWSEProvider(http_client=twse_http).fetch(
        DatasetName.DAILY_PRICES.value,
        start_date=date(2024, 1, 2),
        end_date=date(2024, 1, 2),
        symbols=["2330"],
    )
    assert df_twse.loc[0, "date"] == date(2024, 1, 2)
    assert df_twse.loc[0, "volume"] == 25_123_000
    assert df_twse.loc[0, "turnover"] == pytest.approx(14_897_939_000.0)
    assert df_twse.loc[0, "currency"] == "TWD"

    # TPEx lots (張) -> shares (股) and thousand-TWD -> TWD
    tpex_http = _StubHttp(
        [
            {
                "aaData": [
                    ["113/01/02", "1,200", "105,600", "87.50", "89.00", "87.00", "88.00"],
                ]
            }
        ]
    )
    df_tpex = TPExProvider(http_client=tpex_http, volume_in_lots=True).fetch(
        DatasetName.DAILY_PRICES.value,
        start_date=date(2024, 1, 2),
        end_date=date(2024, 1, 2),
        symbols=["7749"],
    )
    assert df_tpex.loc[0, "volume"] == 1_200_000
    assert df_tpex.loc[0, "turnover"] == pytest.approx(105_600_000.0)


@pytest.mark.synthetic
def test_storage_write_read_roundtrip_consistency(tmp_path: Path) -> None:
    _, prices = _build_handcrafted_prices()
    storage = ParquetDuckDBStorage(tmp_path / "data")
    storage.write(DatasetName.DAILY_PRICES.value, prices, metadata={"source": "synthetic"})
    loaded = storage.read(DatasetName.DAILY_PRICES.value)

    expected = prices.sort_values(["date", "symbol"]).reset_index(drop=True)
    assert len(loaded) == len(expected)
    assert list(loaded["symbol"]) == list(expected["symbol"])
    assert list(loaded["date"]) == list(expected["date"])
    assert loaded["volume"].dtype == "int64"
    assert loaded["is_halted"].dtype == "bool"
    assert loaded["available_at"].dt.tz == TAIPEI_TZ
    pd.testing.assert_series_equal(loaded["close"], expected["close"], check_names=True)
    # Halted bar retains NaN open/high/low (not coerced to 0)
    halted = loaded[(loaded["symbol"] == "3034") & (loaded["date"] == date(2024, 1, 4))]
    assert len(halted) == 1
    assert bool(halted["is_halted"].iloc[0]) is True
    assert pd.isna(halted["open"].iloc[0])


@pytest.mark.synthetic
def test_full_download_equals_incremental_overlapping_updates(tmp_path: Path) -> None:
    days, prices = _build_handcrafted_prices()
    cal = TaiwanTradingCalendar.from_trading_days(days)
    provider = InMemoryDataProvider({DatasetName.DAILY_PRICES.value: prices})

    # Path A: single full download
    full_storage = ParquetDuckDBStorage(tmp_path / "full")
    DataSyncPipeline(provider, full_storage, cal).sync_dataset(
        DatasetName.DAILY_PRICES,
        start_date=days[0],
        end_date=days[-1],
    )
    df_full = full_storage.read(DatasetName.DAILY_PRICES.value)

    # Path B: chunked overlapping incremental downloads
    inc_storage = ParquetDuckDBStorage(tmp_path / "inc")
    inc_pipe = DataSyncPipeline(provider, inc_storage, cal)
    inc_pipe.sync_dataset(DatasetName.DAILY_PRICES, start_date=days[0], end_date=days[2])
    inc_pipe.sync_dataset(DatasetName.DAILY_PRICES, start_date=days[1], end_date=days[3])
    inc_pipe.sync_dataset(DatasetName.DAILY_PRICES, start_date=days[3], end_date=days[-1])
    df_inc = inc_storage.read(DatasetName.DAILY_PRICES.value)

    pd.testing.assert_frame_equal(df_full, df_inc)
    assert (
        full_storage.get_version_record(DatasetName.DAILY_PRICES.value).content_sha256
        == inc_storage.get_version_record(DatasetName.DAILY_PRICES.value).content_sha256
    )


@pytest.mark.synthetic
def test_idempotent_update_writes_no_extra_versions_or_duplicates(tmp_path: Path) -> None:
    days, prices = _build_handcrafted_prices()
    cal = TaiwanTradingCalendar.from_trading_days(days)
    provider = InMemoryDataProvider({DatasetName.DAILY_PRICES.value: prices})
    storage = ParquetDuckDBStorage(tmp_path / "data")
    pipe = DataSyncPipeline(provider, storage, cal)

    r1 = pipe.sync_dataset(DatasetName.DAILY_PRICES, start_date=days[0], end_date=days[-1])
    r2 = pipe.sync_dataset(DatasetName.DAILY_PRICES, start_date=days[0], end_date=days[-1])

    assert r1.processed_written is True
    assert r2.processed_written is False
    assert r2.raw_written is False
    assert r1.processed_version == r2.processed_version
    assert storage.list_versions(DatasetName.DAILY_PRICES.value) == ("v0001",)


@pytest.mark.synthetic
def test_loader_reads_updated_version_without_stale_cache(tmp_path: Path) -> None:
    days, prices = _build_handcrafted_prices()
    cal = TaiwanTradingCalendar.from_trading_days(days)
    storage = ParquetDuckDBStorage(tmp_path / "data")
    loader = PointInTimeDataLoader(storage=storage, calendar=cal, is_synthetic=True)

    # Initial write: days[0..2]
    storage.write(DatasetName.DAILY_PRICES.value, prices[prices["date"] <= days[2]])
    v1 = loader.view(_tpe(days[4]))
    assert v1.prices["date"].max() == days[2]

    # Incremental update adds days[3..4]; same loader instance must see new version immediately
    storage.upsert_incremental(DatasetName.DAILY_PRICES.value, prices[prices["date"] >= days[3]])
    v2 = loader.view(_tpe(days[4]))
    assert v2.prices["date"].max() == days[4]
    assert len(v2.prices) == len(prices)


@pytest.mark.synthetic
def test_offline_data_loading_makes_zero_network_calls(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _forbid_network(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Offline data loading attempted network access")

    monkeypatch.setattr(urllib.request, "urlopen", _forbid_network)

    days, prices = _build_handcrafted_prices()
    cal = TaiwanTradingCalendar.from_trading_days(days)
    storage = ParquetDuckDBStorage(tmp_path / "data")
    storage.write(DatasetName.DAILY_PRICES.value, prices)

    loader = PointInTimeDataLoader(storage=storage, calendar=cal, is_synthetic=True)
    view = loader.view(_tpe(days[2]))
    snap = loader.snapshot(_tpe(days[2]))
    assert not view.prices.empty
    assert "2330" in snap.bars.index


@pytest.mark.synthetic
def test_empty_dataset_handling_across_storage_sync_and_validator(tmp_path: Path) -> None:
    empty_prices = pd.DataFrame(
        columns=[
            "date",
            "symbol",
            "open",
            "high",
            "low",
            "close",
            "volume",
            "turnover",
            "is_halted",
            "currency",
            "available_at",
        ]
    )
    cal = TaiwanTradingCalendar()
    storage = ParquetDuckDBStorage(tmp_path / "data")
    provider = InMemoryDataProvider({DatasetName.DAILY_PRICES.value: empty_prices})
    pipe = DataSyncPipeline(provider, storage, cal)

    res = pipe.sync_dataset(
        DatasetName.DAILY_PRICES,
        start_date=date(2024, 1, 2),
        end_date=date(2024, 1, 5),
    )
    assert res.rows_fetched == 0
    assert res.processed_rows == 0
    read_back = storage.read(DatasetName.DAILY_PRICES.value)
    assert read_back.empty

    report = DataValidator(cal).validate_storage(storage)
    assert report.passed is True


@pytest.mark.synthetic
def test_partial_download_recovery_via_symbol_batches(tmp_path: Path) -> None:
    days, prices = _build_handcrafted_prices()
    cal = TaiwanTradingCalendar.from_trading_days(days)
    storage = ParquetDuckDBStorage(tmp_path / "data")

    class _FlakyProvider:
        def __init__(self) -> None:
            self.fail_second_batch = True

        @property
        def name(self) -> str:
            return "flaky_vendor"

        def fetch(
            self,
            dataset: str,
            start_date: date,
            end_date: date | None = None,
            symbols: Sequence[str] | None = None,
        ) -> pd.DataFrame:
            if self.fail_second_batch and symbols and "2317" in symbols:
                self.fail_second_batch = False
                raise DataProviderError("simulated mid-download timeout")
            return InMemoryDataProvider({dataset: prices}).fetch(
                dataset, start_date, end_date, symbols
            )

    flaky = _FlakyProvider()
    pipe = DataSyncPipeline(flaky, storage, cal)

    # Batch 1 succeeds
    pipe.sync_dataset(
        DatasetName.DAILY_PRICES,
        start_date=days[0],
        end_date=days[-1],
        symbols=["2330", "0050"],
    )
    # Batch 2 fails once
    with pytest.raises(DataProviderError, match="timeout"):
        pipe.sync_dataset(
            DatasetName.DAILY_PRICES,
            start_date=days[0],
            end_date=days[-1],
            symbols=["2317", "7749", "2475", "3034"],
        )
    # Previously persisted batch 1 remains intact
    partial = storage.read(DatasetName.DAILY_PRICES.value)
    assert set(partial["symbol"].unique()) == {"2330", "0050"}

    # Retry batch 2 succeeds and recovers full dataset cleanly without duplicates
    pipe.sync_dataset(
        DatasetName.DAILY_PRICES,
        start_date=days[0],
        end_date=days[-1],
        symbols=["2317", "7749", "2475", "3034"],
    )
    recovered = storage.read(DatasetName.DAILY_PRICES.value)
    assert len(recovered) == len(prices)
    assert not recovered.duplicated(subset=["date", "symbol"]).any()


@pytest.mark.synthetic
def test_deterministic_hash_and_output_under_shuffled_row_order(tmp_path: Path) -> None:
    _, prices = _build_handcrafted_prices()
    shuffled = prices.sample(frac=1.0, random_state=99).reset_index(drop=True)

    pkeys = ("date", "symbol")
    assert compute_dataframe_sha256(prices, pkeys) == compute_dataframe_sha256(shuffled, pkeys)

    s1 = ParquetDuckDBStorage(tmp_path / "s1")
    s2 = ParquetDuckDBStorage(tmp_path / "s2")
    s1.write(DatasetName.DAILY_PRICES.value, prices)
    s2.write(DatasetName.DAILY_PRICES.value, shuffled)
    pd.testing.assert_frame_equal(
        s1.read(DatasetName.DAILY_PRICES.value),
        s2.read(DatasetName.DAILY_PRICES.value),
    )


def test_invalid_inputs_rejected(tmp_path: Path) -> None:
    storage = ParquetDuckDBStorage(tmp_path / "data")
    with pytest.raises(ValueError, match="Invalid dataset"):
        storage.write("../escape", pd.DataFrame({"a": [1]}))

    with pytest.raises(ValueError, match="ROC"):
        parse_roc_date("0/01/01")

    cal = TaiwanTradingCalendar()
    with pytest.raises(ValueError, match="end_date"):
        cal.trading_days(date(2024, 1, 10), date(2024, 1, 5))

    loader = PointInTimeDataLoader(storage, cal)
    with pytest.raises(ValueError, match="lookback_days"):
        loader.view(datetime(2024, 1, 5, 13, 30, tzinfo=TAIPEI_TZ), lookback_days=0)


# ---------------------------------------------------------------------------
# Defect-exposing audit tests (strict assertions — NO lowered criteria)
# ---------------------------------------------------------------------------


def test_normalize_dataframe_types_rejects_naive_timestamps() -> None:
    """Audit ISSUE-004: Naive timestamps must raise ValueError, never silently shift +8h as UTC."""
    df_naive = pd.DataFrame(
        [
            {
                "date": date(2024, 1, 2),
                "symbol": "2330",
                "open": 590.0,
                "high": 595.0,
                "low": 589.0,
                "close": 593.0,
                "volume": 1000,
                "turnover": 593_000.0,
                "available_at": datetime(2024, 1, 2, 13, 30),  # naive datetime!
            }
        ]
    )
    with pytest.raises(ValueError, match="timezone-aware"):
        normalize_dataframe_types(df_naive, get_dataset_schema(DatasetName.DAILY_PRICES))


def test_finmind_empty_symbol_list_must_not_fetch_entire_market() -> None:
    """Audit ISSUE-011: Explicit empty symbols=[] must return empty DataFrame without HTTP calls."""
    http = _StubHttp([{"status": 200, "data": []}])
    provider = FinMindProvider(http_client=http)
    df = provider.fetch(
        DatasetName.DAILY_PRICES.value,
        start_date=date(2024, 1, 2),
        end_date=date(2024, 1, 2),
        symbols=[],
    )
    assert df.empty
    assert len(http.calls) == 0, f"symbols=[] unexpectedly issued HTTP calls: {http.calls}"


def test_twse_provider_raises_on_api_error_instead_of_silently_empty() -> None:
    """Audit ISSUE-012: TWSE non-OK error status must raise DataProviderError, not silent empty."""
    http = _StubHttp([{"stat": "ERROR: service temporarily unavailable"}])
    provider = TWSEProvider(http_client=http)
    with pytest.raises(DataProviderError):
        provider.fetch(
            DatasetName.DAILY_PRICES.value,
            start_date=date(2024, 1, 2),
            end_date=date(2024, 1, 2),
            symbols=["2330"],
        )


def test_loader_lookback_on_non_trading_day_returns_latest_trading_day(tmp_path: Path) -> None:
    """Audit ISSUE-010: view(Saturday, lookback_days=1) must return Friday's bar, not 0 rows."""
    days, prices = _build_handcrafted_prices()
    cal = TaiwanTradingCalendar.from_trading_days(days)
    storage = ParquetDuckDBStorage(tmp_path / "data")
    storage.write(DatasetName.DAILY_PRICES.value, prices)

    loader = PointInTimeDataLoader(storage=storage, calendar=cal, is_synthetic=True)
    # 2024-01-06 is Saturday; previous trading day is Friday 2024-01-05
    sat_view = loader.view(datetime(2024, 1, 6, 13, 30, tzinfo=TAIPEI_TZ), lookback_days=1)
    assert sat_view.prices["date"].nunique() == 1
    assert sat_view.prices["date"].iloc[0] == date(2024, 1, 5)


def test_validator_rejects_infinite_prices_and_unit_mismatch() -> None:
    """Audit ISSUE-013: DataValidator must flag +Inf prices and 1000x volume/turnover mismatch."""
    bad = pd.DataFrame(
        [
            {
                "date": date(2024, 1, 2),
                "symbol": "2330",
                "open": 590.0,
                "high": float("inf"),
                "low": 589.0,
                "close": 593.0,
                "volume": 1000,
                "turnover": 593.0,  # implies avg price 0.593 TWD vs close 593 TWD (1000x off)
                "is_halted": False,
                "currency": "TWD",
                "available_at": _tpe(date(2024, 1, 2), 13, 30),
            }
        ]
    )
    issues, _ = DataValidator().validate_dataframe(DatasetName.DAILY_PRICES, bad)
    errors = [i for i in issues if i.severity == ValidationSeverity.ERROR]
    assert len(errors) >= 1, "DataValidator passed +Inf high price and 1000x turnover/volume error"


def test_finmind_security_master_preserves_etf_type_and_usable_available_at(tmp_path: Path) -> None:
    """Audit ISSUE-005: FinMind TaiwanStockInfo must not misclassify 0050 ETF or drop all rows."""
    http = _StubHttp(
        [
            {
                "status": 200,
                "data": [
                    {
                        "industry_category": "ETF",
                        "stock_id": "0050",
                        "stock_name": "元大台灣50",
                        "type": "twse",
                        "date": "2024-12-20",
                    }
                ],
            }
        ]
    )
    provider = FinMindProvider(http_client=http)
    df = provider.fetch(DatasetName.SECURITY_MASTER.value, start_date=date(2024, 1, 2))
    assert df.loc[0, "security_type"].lower() != "common_stock", (
        "FinMindProvider misclassified 0050 ETF as 'common_stock'"
    )


def test_raw_tier_preserves_raw_provider_rows_without_silent_dedup(tmp_path: Path) -> None:
    """Audit ISSUE-014: RAW tier must preserve provider anomalies/duplicates for forensics."""
    raw_with_dup = pd.DataFrame(
        [
            {
                "date": date(2024, 1, 2),
                "symbol": "2330",
                "open": 590.0,
                "high": 595.0,
                "low": 589.0,
                "close": 593.0,
                "volume": 1000,
                "turnover": 593_000.0,
                "is_halted": False,
                "currency": "TWD",
            },
            {
                "date": date(2024, 1, 2),
                "symbol": "2330",
                "open": 590.0,
                "high": 595.0,
                "low": 589.0,
                "close": 594.0,  # conflicting duplicate row from provider
                "volume": 1000,
                "turnover": 594_000.0,
                "is_halted": False,
                "currency": "TWD",
            },
        ]
    )
    cal = TaiwanTradingCalendar.from_trading_days((date(2024, 1, 2),))
    storage = ParquetDuckDBStorage(tmp_path / "data")
    pipe = DataSyncPipeline(
        InMemoryDataProvider({DatasetName.DAILY_PRICES.value: raw_with_dup}),
        storage,
        cal,
    )
    pipe.sync_dataset(
        DatasetName.DAILY_PRICES, start_date=date(2024, 1, 2), end_date=date(2024, 1, 2)
    )
    raw_stored = storage.read(DatasetName.DAILY_PRICES.value, tier="raw")
    assert len(raw_stored) == 2, (
        "DataSyncPipeline silently deduplicated StorageTier.RAW; raw anomalies are lost"
    )
