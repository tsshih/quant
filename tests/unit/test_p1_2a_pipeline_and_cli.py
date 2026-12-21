"""Offline Phase 1.2A unit tests: real response fixtures, sync watermarks, validation, and CLI."""

from __future__ import annotations

import json
import urllib.error
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from typer.testing import CliRunner

from twquant.cli import app as cli_app
from twquant.data.calendar import TaiwanTradingCalendar
from twquant.data.loader import PointInTimeDataLoader
from twquant.data.providers import (
    DataProviderError,
    FinMindProvider,
    InMemoryDataProvider,
    OfficialSecurityMasterProvider,
    TPExProvider,
    TWSEProvider,
    UrllibHttpClient,
    evaluate_data_sources,
)
from twquant.data.schemas import DatasetName, TradingStatus, sanitize_metadata_params
from twquant.data.storage import ParquetDuckDBStorage
from twquant.data.sync import DataSyncPipeline
from twquant.data.validator import DataValidator, ValidationSeverity
from twquant.domain import TAIPEI_TZ, Currency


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
            raise AssertionError(f"Unexpected HTTP call: {url} {params}")
        resp = self._responses.pop(0)
        if isinstance(resp, Exception):
            raise resp
        return resp


def _tpe(day: date, hour: int = 13, minute: int = 30) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=TAIPEI_TZ)


# ---------------------------------------------------------------------------
# 1. Real recorded provider response fixtures & schema-change / error handling
# ---------------------------------------------------------------------------


def test_real_recorded_finmind_2888_suspension_and_twse_tpex_modern_fixtures() -> None:
    """Recorded real-world payloads: FinMind 2888 2024-08-22 0.0 bar, TWSE FMTQIK, TPEx modern."""
    fm_http = _StubHttp(
        [
            {
                "msg": "success",
                "status": 200,
                "data": [
                    {
                        "date": "2024-08-21",
                        "stock_id": "2888",
                        "Trading_Volume": 990559660,
                        "Trading_money": 12264376989,
                        "open": 12.45,
                        "max": 12.65,
                        "min": 12.15,
                        "close": 12.45,
                    },
                    {
                        "date": "2024-08-22",
                        "stock_id": "2888",
                        "Trading_Volume": 0,
                        "Trading_money": 0,
                        "open": 0.0,
                        "max": 0.0,
                        "min": 0.0,
                        "close": 0.0,
                    },
                ],
            }
        ]
    )
    fm_df = FinMindProvider(http_client=fm_http).fetch(
        DatasetName.DAILY_PRICES.value,
        start_date=date(2024, 8, 21),
        end_date=date(2024, 8, 22),
        symbols=["2888"],
    )
    assert fm_df.loc[0, "trading_status"] == TradingStatus.TRADING.value
    # FinMind 0.0 no-trade bar must be normalized to NaN close (never 0.0!)
    assert pd.isna(fm_df.loc[1, "close"])
    assert pd.isna(fm_df.loc[1, "open"])
    assert bool(fm_df.loc[1, "is_halted"]) is True
    assert fm_df.loc[1, "trading_status"] == TradingStatus.UNKNOWN.value

    # Real recorded modern TPEx tradingStock JSON fixture (6488 GlobalWafers 2024-01-02)
    tpex_http = _StubHttp(
        [
            {
                "stat": "ok",
                "code": "6488",
                "name": "環球晶",
                "tables": [
                    {
                        "title": "個股日成交資訊",
                        "data": [
                            [
                                "113/01/02",
                                "1,451",
                                "844,991",
                                "588.00",
                                "592.00",
                                "578.00",
                                "580.00",
                                "-7.00",
                                "2,665",
                            ]
                        ],
                    }
                ],
            }
        ]
    )
    sleeps: list[float] = []
    tpex_df = TPExProvider(
        http_client=tpex_http,
        min_request_interval_sec=0.0,
        sleep_fn=sleeps.append,
    ).fetch(
        DatasetName.DAILY_PRICES.value,
        start_date=date(2024, 1, 2),
        end_date=date(2024, 1, 2),
        symbols=["6488"],
    )
    assert tpex_df.loc[0, "date"] == date(2024, 1, 2)
    assert tpex_df.loc[0, "volume"] == 1_451_000
    assert tpex_df.loc[0, "turnover"] == pytest.approx(844_991_000.0)
    assert tpex_df.loc[0, "close"] == pytest.approx(580.0)


def test_provider_schema_changes_empty_responses_and_error_payloads() -> None:
    # 1. TWSE genuine empty-data status returns empty DataFrame without error
    twse_empty = TWSEProvider(
        http_client=_StubHttp([{"stat": "很抱歉，沒有符合條件的資料!"}])  # noqa: RUF001
    ).fetch(
        DatasetName.DAILY_PRICES.value,
        start_date=date(2024, 1, 2),
        end_date=date(2024, 1, 2),
        symbols=["1563"],
    )
    assert twse_empty.empty

    # 2. TWSE schema change (< 7 columns) raises DataProviderError
    with pytest.raises(DataProviderError, match="schema mismatch"):
        TWSEProvider(
            http_client=_StubHttp([{"stat": "OK", "data": [["113/01/02", "1000"]]}])
        ).fetch(
            DatasetName.DAILY_PRICES.value,
            start_date=date(2024, 1, 2),
            end_date=date(2024, 1, 2),
            symbols=["2330"],
        )

    # 3. TPEx missing tables/aaData or error stat raises DataProviderError
    with pytest.raises(DataProviderError, match="missing expected"):
        TPExProvider(http_client=_StubHttp([{"unexpected_key": []}])).fetch(
            DatasetName.DAILY_PRICES.value,
            start_date=date(2024, 1, 2),
            end_date=date(2024, 1, 2),
            symbols=["6488"],
        )

    with pytest.raises(DataProviderError, match="API error"):
        TPExProvider(http_client=_StubHttp([{"stat": "error", "tables": []}])).fetch(
            DatasetName.DAILY_PRICES.value,
            start_date=date(2024, 1, 2),
            end_date=date(2024, 1, 2),
            symbols=["6488"],
        )

    # 4. Corrupt non-numeric volume raises DataProviderError (not raw ValueError)
    with pytest.raises(DataProviderError, match=r"Unable to parse|non-finite"):
        FinMindProvider(
            http_client=_StubHttp(
                [
                    {
                        "status": 200,
                        "data": [
                            {
                                "date": "2024-01-02",
                                "stock_id": "2330",
                                "Trading_Volume": "--",
                                "Trading_money": "0",
                                "open": 590.0,
                                "max": 593.0,
                                "min": 589.0,
                                "close": 593.0,
                            }
                        ],
                    }
                ]
            )
        ).fetch(
            DatasetName.DAILY_PRICES.value,
            start_date=date(2024, 1, 2),
            end_date=date(2024, 1, 2),
            symbols=["2330"],
        )


def test_twse_official_trading_calendar_captures_typhoon_closures_and_security_master() -> None:
    # FMTQIK July 2024 omitting 2024-07-24 & 2024-07-25 (Typhoon Gaemi closures!)
    fmtqik_http = _StubHttp(
        [
            {
                "stat": "OK",
                "data": [
                    ["113/07/22", "1", "1", "1", "22000", "0"],
                    ["113/07/23", "1", "1", "1", "22100", "100"],
                    # 07/24 and 07/25 omitted (typhoon market closure)
                    ["113/07/26", "1", "1", "1", "21800", "-300"],
                ],
            }
        ]
    )
    cal_df = TWSEProvider(http_client=fmtqik_http).fetch(
        DatasetName.TRADING_CALENDAR.value,
        start_date=date(2024, 7, 22),
        end_date=date(2024, 7, 26),
    )
    cal = TaiwanTradingCalendar.from_dataframe(cal_df)
    assert cal.is_trading_day(date(2024, 7, 23)) is True
    assert cal.is_trading_day(date(2024, 7, 24)) is False
    assert cal.is_trading_day(date(2024, 7, 25)) is False
    assert cal.next_trading_day(date(2024, 7, 23)) == date(2024, 7, 26)
    assert cal.previous_trading_day(date(2024, 7, 26)) == date(2024, 7, 23)

    # Official TWSE + TPEx composite security master (common stock + ETF + delisted + TPEx)
    twse_http = _StubHttp(
        [
            [
                {
                    "公司代號": "1563",
                    "公司簡稱": "巧新",
                    "產業別": "05",
                    "上市日期": "20240513",
                }
            ],
            [
                {
                    "基金代號": "0050",
                    "基金簡稱": "元大台灣50",
                    "上市日期": "0920630",
                }
            ],
            [
                {
                    "DelistingDate": "113/09/02",
                    "Company": "中化",
                    "Code": "1701",
                }
            ],
        ]
    )
    tpex_http = _StubHttp(
        [
            [
                {
                    "SecuritiesCompanyCode": "6488",
                    "CompanyAbbreviation": "環球晶",
                    "SecuritiesIndustryCode": "24",
                    "DateOfListing": "20150925",
                }
            ]
        ]
    )
    sec_df = OfficialSecurityMasterProvider(
        TWSEProvider(http_client=twse_http),
        TPExProvider(http_client=tpex_http),
    ).fetch(
        DatasetName.SECURITY_MASTER.value,
        start_date=date(2024, 1, 1),
        symbols=["1563", "0050", "1701", "6488"],
    )
    by_sym = sec_df.set_index("symbol")
    assert by_sym.loc["1563", "listing_date"] == date(2024, 5, 13)
    assert by_sym.loc["0050", "security_type"] == "etf"
    assert by_sym.loc["0050", "listing_date"] == date(2003, 6, 30)
    assert by_sym.loc["1701", "delisting_date"] == date(2024, 9, 2)
    assert pd.isna(by_sym.loc["1701", "listing_date"])
    assert by_sym.loc["6488", "market"] == "TPEX"
    assert by_sym.loc["6488", "listing_date"] == date(2015, 9, 25)


def test_data_source_assessment_implemented_datasets_aligned() -> None:
    """ISSUE-018: Every declared implemented_dataset must not fail with unsupported dataset."""
    assessments = {a.source: a for a in evaluate_data_sources()}
    assert assessments["twse"].implemented_datasets == (
        "daily_prices",
        "trading_calendar",
        "security_master",
    )
    assert assessments["tpex"].implemented_datasets == ("daily_prices", "security_master")
    for a in assessments.values():
        assert a.docs_url.startswith("https://")
        assert len(a.endpoints) >= 1
        assert set(a.implemented_datasets).issubset(set(a.vendor_available_datasets))


def test_http_client_exponential_backoff_and_token_redaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleeps: list[float] = []
    attempts = 0

    def _always_429(req: Any, timeout: float = 30.0) -> Any:
        nonlocal attempts
        attempts += 1
        raise urllib.error.HTTPError(
            req.full_url,
            429,
            "Too Many Requests",
            hdrs={},
            fp=None,  # type: ignore[arg-type]
        )

    monkeypatch.setattr("urllib.request.urlopen", _always_429)
    client = UrllibHttpClient(
        max_retries=2,
        backoff_base_sec=0.5,
        max_backoff_sec=4.0,
        sleep_fn=sleeps.append,
    )
    with pytest.raises(DataProviderError) as exc_info:
        client.get_json(
            "https://api.finmindtrade.com/api/v4/data",
            params={"dataset": "TaiwanStockPrice", "token": "SUPER_SECRET_TOKEN"},
        )
    assert attempts == 3
    assert sleeps == [0.5, 1.0]
    assert "SUPER_SECRET_TOKEN" not in str(exc_info.value)
    assert sanitize_metadata_params({"token": "abc", "symbols": ["2330"]}) == {"symbols": ["2330"]}


# ---------------------------------------------------------------------------
# 2. Incremental watermarks, batch recovery, IPO/delisting validation
# ---------------------------------------------------------------------------


def test_watermark_incremental_update_and_failed_batch_does_not_advance_watermark(
    tmp_path: Path,
) -> None:
    days = (date(2024, 1, 2), date(2024, 1, 3), date(2024, 1, 4), date(2024, 1, 5))
    cal = TaiwanTradingCalendar.from_trading_days(days)
    storage = ParquetDuckDBStorage(tmp_path / "data")

    all_rows = pd.DataFrame(
        [
            {
                "date": d,
                "symbol": sym,
                "open": 100.0 + i,
                "high": 102.0 + i,
                "low": 99.0 + i,
                "close": 101.0 + i,
                "volume": 10_000,
                "turnover": (101.0 + i) * 10_000,
                "is_halted": False,
                "trading_status": TradingStatus.TRADING.value,
                "currency": Currency.TWD.value,
            }
            for sym in ("2330", "0050")
            for i, d in enumerate(days)
        ]
    )

    class _TrackingFlakyProvider:
        def __init__(self) -> None:
            self.calls: list[tuple[date, date | None, tuple[str, ...] | None]] = []
            self.fail_symbol: str | None = None

        @property
        def name(self) -> str:
            return "finmind"

        def fetch(
            self,
            dataset: str,
            start_date: date,
            end_date: date | None = None,
            symbols: Sequence[str] | None = None,
        ) -> pd.DataFrame:
            self.calls.append((start_date, end_date, tuple(symbols) if symbols else None))
            if self.fail_symbol and symbols and self.fail_symbol in symbols:
                raise DataProviderError("simulated rate limit on batch 2")
            return InMemoryDataProvider({dataset: all_rows}).fetch(
                dataset, start_date, end_date, symbols
            )

    provider = _TrackingFlakyProvider()
    pipe = DataSyncPipeline(provider, storage, cal)

    # Initial batch sync where batch 2 ("0050") fails: batch 1 ("2330") persists and advances
    # its watermark, while "0050" watermark MUST NOT advance.
    provider.fail_symbol = "0050"
    with pytest.raises(DataProviderError, match="rate limit"):
        pipe.sync_dataset(
            DatasetName.DAILY_PRICES,
            start_date=days[0],
            end_date=days[2],
            symbols=["2330", "0050"],
            batch_size=1,
        )
    wm_after_fail = storage.read_watermarks(DatasetName.DAILY_PRICES.value)
    assert wm_after_fail["2330"]["last_synced_date"] == "2024-01-04"
    assert "0050" not in wm_after_fail

    # Retry succeeds and watermarks advance cleanly; then incremental update only requests overlap
    provider.fail_symbol = None
    pipe.update_dataset(
        DatasetName.DAILY_PRICES,
        end_date=days[3],
        symbols=["2330", "0050"],
        default_start_date=days[0],
        overlap_days=1,
    )
    # 2330 requested from 2024-01-03 (watermark 01-04 minus 1d), NOT 2024-01-02!
    update_calls = provider.calls[2:]
    assert any(c[0] == date(2024, 1, 3) and c[2] == ("2330",) for c in update_calls)
    assert any(c[0] == date(2024, 1, 2) and c[2] == ("0050",) for c in update_calls)

    final_df = storage.read(DatasetName.DAILY_PRICES.value)
    assert len(final_df) == 8
    wm_final = storage.read_watermarks(DatasetName.DAILY_PRICES.value)
    assert wm_final["2330"]["last_synced_date"] == "2024-01-05"
    assert wm_final["0050"]["last_synced_date"] == "2024-01-05"


def test_validator_ipo_delisting_boundaries_and_missing_classification() -> None:
    days = (date(2024, 5, 10), date(2024, 5, 13), date(2024, 5, 14), date(2024, 5, 15))
    cal = TaiwanTradingCalendar.from_trading_days(days)
    sec = pd.DataFrame(
        [
            {
                "symbol": "1563",
                "market": "TWSE",
                "security_type": "common_stock",
                "industry": "05",
                "listing_date": date(2024, 5, 13),
                "delisting_date": date(2024, 5, 15),
                "effective_date": date(2024, 5, 13),
                "available_at": _tpe(date(2024, 5, 13), 9, 0),
            }
        ]
    )
    prices = pd.DataFrame(
        [
            # Pre-IPO row (2024-05-10 < 2024-05-13) -> WARNING
            {
                "date": date(2024, 5, 10),
                "symbol": "1563",
                "open": 75.0,
                "high": 76.0,
                "low": 74.0,
                "close": 75.5,
                "volume": 10_000,
                "turnover": 755_000.0,
                "is_halted": False,
                "currency": "TWD",
                "available_at": _tpe(date(2024, 5, 10), 13, 30),
            },
            # Missing 2024-05-14 within active listing bounds -> WARNING (NOT silently suspended)
            # Post-delisting row (2024-05-15 >= 2024-05-15) -> ERROR
            {
                "date": date(2024, 5, 15),
                "symbol": "1563",
                "open": 80.0,
                "high": 81.0,
                "low": 79.0,
                "close": 80.5,
                "volume": 10_000,
                "turnover": 805_000.0,
                "is_halted": False,
                "currency": "TWD",
                "available_at": _tpe(date(2024, 5, 15), 13, 30),
            },
        ]
    )
    issues, _ = DataValidator(calendar=cal).validate_dataframe(
        DatasetName.DAILY_PRICES,
        prices,
        security_master=sec,
        expected_start_date=days[0],
        expected_end_date=days[-1],
    )
    by_check = {i.check: i.severity for i in issues}
    assert by_check["pre_ipo_observation"] == ValidationSeverity.WARNING
    assert by_check["post_delisting_observation"] == ValidationSeverity.ERROR
    assert by_check["missing_symbol_trading_days"] == ValidationSeverity.WARNING


# ---------------------------------------------------------------------------
# 3. Offline CLI tests (inventory, validate-data, inspect via PIT Loader)
# ---------------------------------------------------------------------------


def test_cli_inventory_validate_and_inspect_use_production_pit_loader(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    days = (date(2024, 6, 26), date(2024, 6, 27), date(2024, 6, 28), date(2024, 7, 1))
    storage = ParquetDuckDBStorage(data_dir)
    cal_df = pd.DataFrame(
        [{"date": d, "is_trading_day": True, "market": "TWSE", "note": "regular"} for d in days]
    )
    storage.write(
        DatasetName.TRADING_CALENDAR.value,
        cal_df,
        metadata={"source": "twse", "fetched_at": "2024-07-01T14:00:00+08:00"},
    )
    storage.write(
        DatasetName.SECURITY_MASTER.value,
        pd.DataFrame(
            [
                {
                    "symbol": "2330",
                    "name": "台積電",
                    "market": "TWSE",
                    "security_type": "common_stock",
                    "industry": "24",
                    "listing_date": date(1994, 9, 5),
                    "delisting_date": None,
                    "effective_date": date(1994, 9, 5),
                    "available_at": _tpe(date(1994, 9, 5), 9, 0),
                }
            ]
        ),
        metadata={"source": "twse_tpex_official", "fetched_at": "2024-07-01T14:00:00+08:00"},
    )
    storage.write(
        DatasetName.DAILY_PRICES.value,
        pd.DataFrame(
            [
                {
                    "date": d,
                    "symbol": "2330",
                    "open": 950.0 + i,
                    "high": 960.0 + i,
                    "low": 945.0 + i,
                    "close": 955.0 + i,
                    "volume": 40_000_000,
                    "turnover": (955.0 + i) * 40_000_000,
                    "is_halted": False,
                    "trading_status": TradingStatus.TRADING.value,
                    "currency": "TWD",
                    "available_at": _tpe(d, 13, 30),
                }
                for i, d in enumerate(days)
            ]
        ),
        metadata={"source": "finmind", "fetched_at": "2024-07-01T14:00:00+08:00"},
    )

    runner = CliRunner()

    inv_res = runner.invoke(cli_app, ["inventory", "--data-path", str(data_dir)])
    assert inv_res.exit_code == 0, inv_res.output
    assert "daily_prices" in inv_res.output
    assert "PASS" in inv_res.output

    val_res = runner.invoke(
        cli_app,
        [
            "validate-data",
            "--data-path",
            str(data_dir),
            "--start",
            "2024-06-26",
            "--end",
            "2024-07-01",
        ],
    )
    assert val_res.exit_code == 0, val_res.output
    assert "Validation passed=True" in val_res.output

    # inspect MUST cap at 2024-06-28 and NOT leak 2024-07-01!
    insp_res = runner.invoke(
        cli_app,
        [
            "inspect",
            "--symbol",
            "2330",
            "--as-of",
            "2024-06-28T18:00:00+08:00",
            "--lookback",
            "2",
            "--data-path",
            str(data_dir),
        ],
    )
    assert insp_res.exit_code == 0, insp_res.output
    assert "rows_for_symbol=2" in insp_res.output
    assert "2024-06-28" in insp_res.output
    assert "2024-07-01" not in insp_res.output

    # Also verify manifest JSON contains no token keys
    manifest_text = (data_dir / "processed" / "daily_prices" / "_manifest.json").read_text(
        encoding="utf-8"
    )
    manifest_obj = json.loads(manifest_text)
    assert "token" not in json.dumps(manifest_obj).lower()
    # Direct loader sanity check
    loader = PointInTimeDataLoader(storage, TaiwanTradingCalendar.from_dataframe(cal_df))
    view = loader.view(_tpe(date(2024, 6, 28), 18, 0), lookback_days=2)
    assert len(view.prices) == 2
