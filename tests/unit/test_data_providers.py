"""Offline unit tests for FinMind, TWSE, TPEx providers and data source assessments."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import Any

import pandas as pd
import pytest

from twquant.data.providers import (
    DataProviderError,
    FinMindProvider,
    InMemoryDataProvider,
    TPExProvider,
    TWSEProvider,
    evaluate_data_sources,
    parse_roc_date,
    parse_tw_number,
)
from twquant.data.schemas import DatasetName
from twquant.interfaces import DataProvider


class _StubHttpClient:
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
        return self._responses.pop(0)


def test_roc_date_and_number_parsers() -> None:
    assert parse_roc_date("113/01/02") == date(2024, 1, 2)
    assert parse_roc_date("104/06/01*") == date(2015, 6, 1)
    with pytest.raises(ValueError, match="ROC"):
        parse_roc_date("2024-01-02")

    assert parse_tw_number("1,234,567") == 1_234_567.0
    assert pd.isna(parse_tw_number("--"))
    assert pd.isna(parse_tw_number("X"))


def test_finmind_provider_parses_prices_and_never_substitutes_period_end_for_published_at() -> None:
    http = _StubHttpClient(
        [
            {
                "status": 200,
                "data": [
                    {
                        "date": "2024-01-02",
                        "stock_id": "2330",
                        "Trading_Volume": 25000000,
                        "Trading_money": 14800000000,
                        "open": 590.0,
                        "max": 595.0,
                        "min": 589.0,
                        "close": 593.0,
                    },
                    {
                        "date": "2024-01-03",
                        "stock_id": "9002",
                        "Trading_Volume": 0,
                        "Trading_money": 0,
                        "open": 0.0,
                        "max": 0.0,
                        "min": 0.0,
                        "close": 50.0,
                    },
                ],
            },
            {
                "status": 200,
                "data": [
                    {
                        "date": "2023-12-31",
                        "stock_id": "2330",
                        "type": "ROE",
                        "value": 0.28,
                    }
                ],
            },
            {"status": 402, "msg": "hourly quota exceeded"},
        ]
    )
    provider = FinMindProvider(token="dummy-offline-token", http_client=http)
    assert isinstance(provider, DataProvider)

    prices = provider.fetch(
        DatasetName.DAILY_PRICES.value,
        start_date=date(2024, 1, 2),
        end_date=date(2024, 1, 3),
        symbols=["2330"],
    )
    assert len(prices) == 2
    assert prices.iloc[0]["symbol"] == "2330"
    assert prices.iloc[0]["volume"] == 25_000_000
    assert bool(prices.iloc[1]["is_halted"]) is True
    assert pd.isna(prices.iloc[1]["open"])

    # FinMind statement 'date' is period_end, NOT published_at/available_at
    fund = provider.fetch(
        DatasetName.FUNDAMENTALS.value,
        start_date=date(2023, 1, 1),
        end_date=date(2024, 1, 3),
        symbols=["2330"],
    )
    assert fund.iloc[0]["period_end"] == date(2023, 12, 31)
    assert pd.isna(fund.iloc[0]["published_at"])
    assert pd.isna(fund.iloc[0]["available_at"])

    # API error raises explicitly (never silently empty)
    with pytest.raises(DataProviderError, match="quota exceeded"):
        provider.fetch(DatasetName.DAILY_PRICES.value, start_date=date(2024, 1, 2))


def test_twse_and_tpex_providers_parse_roc_dates_and_units() -> None:
    twse_http = _StubHttpClient(
        [
            {
                "stat": "OK",
                "data": [
                    [
                        "113/01/02",
                        "1,000,000",
                        "593,000,000",
                        "590.00",
                        "595.00",
                        "589.00",
                        "593.00",
                    ],
                    ["113/01/03", "0", "0", "--", "--", "--", "593.00"],
                ],
            }
        ]
    )
    twse = TWSEProvider(http_client=twse_http)
    assert isinstance(twse, DataProvider)
    twse_df = twse.fetch(
        DatasetName.DAILY_PRICES.value,
        start_date=date(2024, 1, 2),
        end_date=date(2024, 1, 3),
        symbols=["2330"],
    )
    assert list(twse_df["date"]) == [date(2024, 1, 2), date(2024, 1, 3)]
    assert twse_df.iloc[0]["volume"] == 1_000_000
    assert bool(twse_df.iloc[1]["is_halted"]) is True

    tpex_http = _StubHttpClient(
        [
            {
                "aaData": [
                    ["113/01/02", "250", "12,500", "49.50", "51.00", "49.00", "50.00"],
                ]
            }
        ]
    )
    tpex = TPExProvider(http_client=tpex_http, volume_in_lots=True)
    assert isinstance(tpex, DataProvider)
    tpex_df = tpex.fetch(
        DatasetName.DAILY_PRICES.value,
        start_date=date(2024, 1, 2),
        end_date=date(2024, 1, 2),
        symbols=["6488"],
    )
    assert tpex_df.iloc[0]["date"] == date(2024, 1, 2)
    assert tpex_df.iloc[0]["volume"] == 250_000  # 250 lots -> 250,000 shares
    assert tpex_df.iloc[0]["turnover"] == pytest.approx(12_500_000.0)


def test_in_memory_provider_and_data_source_assessments() -> None:
    provider = InMemoryDataProvider(
        {
            DatasetName.DAILY_PRICES.value: pd.DataFrame(
                {"date": [date(2024, 1, 2)], "symbol": ["9001"], "close": [100.0]}
            )
        }
    )
    assert isinstance(provider, DataProvider)
    assert len(provider.fetch(DatasetName.DAILY_PRICES.value, date(2024, 1, 2))) == 1

    assessments = evaluate_data_sources()
    sources = {a.source for a in assessments}
    assert sources == {"finmind", "twse", "tpex"}
    for assessment in assessments:
        assert len(assessment.known_gaps) >= 3
        assert assessment.rate_limit
        assert assessment.license_notes
