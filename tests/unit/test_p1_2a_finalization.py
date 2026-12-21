"""Independent regression tests for Phase 1.2A Finalization requirements.

Covers:
- Pre-listing data exclusion without hardcoded symbols or dates
- Historical market transitions (EMERGING -> TWSE and TPEX -> TWSE)
- Research-scope filtering enforced by both PointInTimeDataLoader and MarketDataView
- Verbatim raw record preservation (no silent deletion or OHLC mutation)
- Quarantine and exclusion diagnostics vs eligible OHLC violation failure
- ValidationStatus aggregation (PASS / WARN / FAIL / NOT_VERIFIED)
- Unknown listing dates and evidence-based minimum listing age lower bounds
- Confirmed suspension events vs unconfirmed missing bars and NO_TRADE/UNKNOWN status
- Newly-listed lookback isolation (10 eligible rows + >60 out-of-scope rows, lookback=61)
- TPEx canonical dailyQuotes exact share/TWD parsing (offline fixture)
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from twquant.data.calendar import TaiwanTradingCalendar
from twquant.data.loader import PointInTimeDataLoader
from twquant.data.providers import TPExProvider
from twquant.data.schemas import (
    DatasetName,
    ListingAgeEligibility,
    StorageTier,
    TradingStatus,
    assess_listing_age_eligibility,
)
from twquant.data.storage import ParquetDuckDBStorage
from twquant.data.sync import DataSyncPipeline, classify_daily_prices_eligibility
from twquant.data.validator import DataValidator, ValidationSeverity, ValidationStatus
from twquant.domain import TAIPEI_TZ, MarketDataView


class _StaticProvider:
    """Offline stub DataProvider serving fixed DataFrames per dataset."""

    def __init__(self, name: str, datasets: dict[DatasetName, pd.DataFrame]) -> None:
        self._name = name
        self._datasets = datasets

    @property
    def name(self) -> str:
        return self._name

    def supported_datasets(self) -> set[DatasetName]:
        return set(self._datasets)

    def fetch(
        self,
        dataset: DatasetName,
        start_date: date,
        end_date: date,
        symbols: list[str] | None = None,
    ) -> pd.DataFrame:
        df = self._datasets[dataset].copy()
        if symbols is not None and "symbol" in df.columns:
            df = df[df["symbol"].isin(symbols)].copy()
        if "date" in df.columns:
            df = df[(df["date"] >= start_date) & (df["date"] <= end_date)].copy()
        return df.reset_index(drop=True)


class _FakeHttpClient:
    """Offline HTTP stub returning a pre-recorded JSON payload."""

    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def get_json(
        self,
        url: str,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        return self._payload


def _weekday_sessions(start: date, count: int) -> list[date]:
    days: list[date] = []
    cur = start
    while len(days) < count:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)
    return days


def _make_price_row(
    d: date,
    symbol: str,
    *,
    open_: float | None = 100.0,
    high: float | None = 102.0,
    low: float | None = 99.0,
    close: float | None = 101.0,
    volume: int = 100_000,
    turnover: float = 10_100_000.0,
    is_halted: bool = False,
    trading_status: str = TradingStatus.TRADING.value,
) -> dict[str, Any]:
    return {
        "date": d,
        "symbol": symbol,
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "volume": volume,
        "turnover": turnover,
        "is_halted": is_halted,
        "trading_status": trading_status,
        "available_at": datetime(d.year, d.month, d.day, 13, 30, tzinfo=TAIPEI_TZ),
        "source": "stub",
    }


def _make_sec_row(
    symbol: str,
    *,
    market: str = "TWSE",
    security_type: str = "common_stock",
    listing_date: date | None = date(2020, 1, 2),
    delisting_date: date | None = None,
    effective_date: date | None = None,
    available_at: datetime | None = None,
) -> dict[str, Any]:
    eff_d = effective_date or listing_date or date(2020, 1, 2)
    avail = available_at or datetime(eff_d.year, eff_d.month, eff_d.day, 0, 0, tzinfo=TAIPEI_TZ)
    return {
        "symbol": symbol,
        "name": f"Corp {symbol}",
        "security_type": security_type,
        "market": market,
        "industry": "24",
        "listing_date": listing_date,
        "delisting_date": delisting_date,
        "effective_date": eff_d,
        "available_at": avail,
        "source": "official_stub",
    }


def test_pre_listing_exclusion_raw_preservation_and_quarantine_diagnostics(
    tmp_path: Path,
) -> None:
    """Pre-listing rows for any symbol are excluded (never assumed EMERGING),
    anomalous pre-listing OHLC is preserved verbatim in RAW/PROCESSED and quarantined,
    and eligible listed rows remain research-ready.
    """
    sessions = _weekday_sessions(date(2024, 1, 2), 15)
    ipo_date = sessions[5]  # 5 pre-listing sessions, 10 listed sessions

    # Arbitrary symbol 9901 (proving zero hardcoding of 1563 or 2024-05-13)
    price_rows: list[dict[str, Any]] = []
    for idx, d in enumerate(sessions):
        if idx == 2:
            # Pre-listing anomalous OHLC (open > high, like prior-day VWAP)
            price_rows.append(
                _make_price_row(
                    d, "9901", open_=73.57, high=73.4, low=72.0, close=73.0, turnover=7_300_000.0
                )
            )
        else:
            price_rows.append(_make_price_row(d, "9901"))
    # Control stock 9902 listed throughout
    for d in sessions:
        price_rows.append(_make_price_row(d, "9902"))

    prices_df = pd.DataFrame(price_rows)
    sec_df = pd.DataFrame(
        [
            _make_sec_row("9901", market="TWSE", listing_date=ipo_date),
            _make_sec_row("9902", market="TWSE", listing_date=date(2015, 1, 5)),
        ]
    )

    storage = ParquetDuckDBStorage(tmp_path)
    calendar = TaiwanTradingCalendar.from_trading_days(sessions)
    provider = _StaticProvider(
        "stub",
        {DatasetName.SECURITY_MASTER: sec_df, DatasetName.DAILY_PRICES: prices_df},
    )
    pipe = DataSyncPipeline(provider, storage, calendar)
    pipe.sync_dataset(DatasetName.SECURITY_MASTER, start_date=sessions[0], end_date=sessions[-1])
    pipe.sync_dataset(DatasetName.DAILY_PRICES, start_date=sessions[0], end_date=sessions[-1])

    # 1. Raw records preserved verbatim without deletion or OHLC mutation
    raw_df = storage.read(DatasetName.DAILY_PRICES.value, tier=StorageTier.RAW)
    proc_df = storage.read(DatasetName.DAILY_PRICES.value, tier=StorageTier.PROCESSED)
    assert len(raw_df) == 30
    assert len(proc_df) == 30
    anomalous_raw = raw_df[(raw_df["symbol"] == "9901") & (raw_df["date"] == sessions[2])]
    anomalous_proc = proc_df[(proc_df["symbol"] == "9901") & (proc_df["date"] == sessions[2])]
    assert float(anomalous_raw["open"].iloc[0]) == pytest.approx(73.57)
    assert float(anomalous_raw["high"].iloc[0]) == pytest.approx(73.4)
    assert float(anomalous_proc["open"].iloc[0]) == pytest.approx(73.57)
    assert float(anomalous_proc["high"].iloc[0]) == pytest.approx(73.4)

    # 2. Pre-listing rows classified as UNKNOWN (not assumed EMERGING) and excluded
    pre_rows = proc_df[(proc_df["symbol"] == "9901") & (proc_df["date"] < ipo_date)]
    assert len(pre_rows) == 5
    assert set(pre_rows["market"]) == {"UNKNOWN"}
    assert set(pre_rows["research_eligible"]) == {False}
    assert set(pre_rows["trading_status"]) == {TradingStatus.NOT_LISTED.value}
    assert set(pre_rows["exclusion_reason"]) == {"pre_listing_unverified_market"}
    assert anomalous_proc["quarantine_reason"].iloc[0] == "pre_listing_ohlc_anomaly"

    # 3. Validation reports separate counts, keeps anomaly visible as WARNING, READY=True
    validator = DataValidator(calendar=calendar)
    report = validator.validate_storage(
        storage, expected_start_date=sessions[0], expected_end_date=sessions[-1]
    )
    cov = next(c for c in report.coverage if c.dataset == DatasetName.DAILY_PRICES.value)
    assert cov.raw_row_count == 30
    assert cov.row_count == 30
    assert cov.eligible_row_count == 25
    assert cov.excluded_row_count == 5
    assert cov.quarantined_row_count == 1
    assert cov.error_count == 0
    assert cov.status == ValidationStatus.WARN
    assert cov.research_ready is True
    assert any(
        i.check == "excluded_out_of_scope_ohlc_anomaly"
        and i.severity == ValidationSeverity.WARNING
        and i.affected_rows == 1
        for i in report.issues
    )


def test_historical_market_transitions_emerging_to_twse_and_tpex_to_twse() -> None:
    """Multi-row security_master supports historical market transitions:
    - EMERGING -> TWSE: EMERGING rows classified accurately as EMERGING and excluded;
      TWSE rows are research-eligible.
    - TPEX -> TWSE: both TPEX and TWSE rows remain research-eligible with accurate market labels.
    """
    sessions = _weekday_sessions(date(2024, 1, 2), 12)
    transition_date = sessions[6]

    prices_df = pd.DataFrame(
        [_make_price_row(d, "9101") for d in sessions]
        + [_make_price_row(d, "9102") for d in sessions]
    )
    sec_df = pd.DataFrame(
        [
            # 9101: EMERGING -> TWSE transition
            _make_sec_row(
                "9101",
                market="EMERGING",
                listing_date=sessions[0],
                delisting_date=transition_date,
                available_at=datetime(2024, 1, 2, 0, 0, tzinfo=TAIPEI_TZ),
            ),
            _make_sec_row(
                "9101",
                market="TWSE",
                listing_date=transition_date,
                delisting_date=None,
                available_at=datetime(
                    transition_date.year,
                    transition_date.month,
                    transition_date.day,
                    0,
                    0,
                    tzinfo=TAIPEI_TZ,
                ),
            ),
            # 9102: TPEX -> TWSE transition (both within default TWSE+TPEX scope)
            _make_sec_row(
                "9102",
                market="TPEX",
                listing_date=sessions[0],
                delisting_date=transition_date,
                available_at=datetime(2024, 1, 2, 0, 0, tzinfo=TAIPEI_TZ),
            ),
            _make_sec_row(
                "9102",
                market="TWSE",
                listing_date=transition_date,
                delisting_date=None,
                available_at=datetime(
                    transition_date.year,
                    transition_date.month,
                    transition_date.day,
                    0,
                    0,
                    tzinfo=TAIPEI_TZ,
                ),
            ),
        ]
    )

    classified = classify_daily_prices_eligibility(prices_df, sec_df)

    # 9101: first 6 sessions EMERGING (excluded), last 6 TWSE (eligible)
    s9101_pre = classified[
        (classified["symbol"] == "9101") & (classified["date"] < transition_date)
    ]
    s9101_post = classified[
        (classified["symbol"] == "9101") & (classified["date"] >= transition_date)
    ]
    assert list(s9101_pre["market"]) == ["EMERGING"] * 6
    assert list(s9101_pre["research_eligible"]) == [False] * 6
    assert set(s9101_pre["exclusion_reason"]) == {"out_of_research_scope_market:EMERGING"}
    assert list(s9101_post["market"]) == ["TWSE"] * 6
    assert list(s9101_post["research_eligible"]) == [True] * 6

    # 9102: first 6 sessions TPEX (eligible), last 6 TWSE (eligible)
    s9102_pre = classified[
        (classified["symbol"] == "9102") & (classified["date"] < transition_date)
    ]
    s9102_post = classified[
        (classified["symbol"] == "9102") & (classified["date"] >= transition_date)
    ]
    assert list(s9102_pre["market"]) == ["TPEX"] * 6
    assert list(s9102_pre["research_eligible"]) == [True] * 6
    assert list(s9102_post["market"]) == ["TWSE"] * 6
    assert list(s9102_post["research_eligible"]) == [True] * 6

    # Validator must NOT falsely flag 9102's earlier TPEX rows as pre-IPO
    validator = DataValidator(calendar=TaiwanTradingCalendar.from_trading_days(sessions))
    issues, cov = validator.validate_dataframe(
        DatasetName.DAILY_PRICES.value,
        classified,
        security_master=sec_df,
        expected_start_date=sessions[0],
        expected_end_date=sessions[-1],
    )
    assert not any(i.check == "pre_ipo_observation" for i in issues)
    assert cov.eligible_row_count == 18
    assert cov.excluded_row_count == 6
    assert cov.status == ValidationStatus.PASS
    assert cov.research_ready is True


def test_eligible_ohlc_violation_still_fails_research_readiness() -> None:
    """An OHLC violation inside research-eligible listed data MUST still fail validation."""
    sessions = _weekday_sessions(date(2024, 1, 2), 5)
    rows = [_make_price_row(d, "2330") for d in sessions]
    rows[2]["low"] = 105.0  # low > high inside eligible TWSE data

    prices_df = pd.DataFrame(rows)
    sec_df = pd.DataFrame([_make_sec_row("2330", market="TWSE", listing_date=date(1994, 9, 5))])
    classified = classify_daily_prices_eligibility(prices_df, sec_df)

    validator = DataValidator(calendar=TaiwanTradingCalendar.from_trading_days(sessions))
    issues, cov = validator.validate_dataframe(
        DatasetName.DAILY_PRICES.value,
        classified,
        security_master=sec_df,
    )
    assert cov.status == ValidationStatus.FAIL
    assert cov.research_ready is False
    assert cov.error_count >= 1
    assert any(i.check == "ohlc_sanity" and i.severity == ValidationSeverity.ERROR for i in issues)


def test_market_data_view_rejects_out_of_scope_and_ineligible_rows() -> None:
    """MarketDataView itself enforces research-scope isolation
    (not deferred solely to UniverseFilter).
    """
    as_of = datetime(2024, 6, 28, 18, 0, tzinfo=TAIPEI_TZ)
    avail = datetime(2024, 6, 28, 13, 30, tzinfo=TAIPEI_TZ)
    base_sec = pd.DataFrame([_make_sec_row("9901", market="TWSE", listing_date=date(2024, 6, 1))])

    # Case A: research_eligible=False row injected directly into MarketDataView
    ineligible_prices = pd.DataFrame(
        [
            {
                **_make_price_row(date(2024, 5, 10), "9901"),
                "market": "UNKNOWN",
                "research_eligible": False,
                "exclusion_reason": "pre_listing_unverified_market",
                "quarantine_reason": None,
            }
        ]
    )
    with pytest.raises(ValueError, match="non-research-eligible"):
        MarketDataView(
            as_of=as_of,
            available_at=avail,
            prices=ineligible_prices,
            security_master=base_sec,
        )

    # Case B: EMERGING market row even if research_eligible column omitted
    emerging_prices = pd.DataFrame(
        [
            {
                **_make_price_row(date(2024, 5, 10), "9901"),
                "market": "EMERGING",
            }
        ]
    )
    with pytest.raises(ValueError, match="out-of-scope"):
        MarketDataView(
            as_of=as_of,
            available_at=avail,
            prices=emerging_prices,
            security_master=base_sec,
        )


def test_newly_listed_lookback_61_cannot_leak_out_of_scope_history(tmp_path: Path) -> None:
    """Mandatory scenario: newly listed security has ONLY 10 eligible TWSE listed
    observations and >60 (65) historical out-of-scope pre-listing observations.
    Requesting lookback_days=61 MUST return ONLY the 10 eligible listed observations
    and zero out-of-scope prices.
    """
    sessions = _weekday_sessions(date(2024, 1, 2), 75)
    ipo_idx = 65  # 65 out-of-scope historical sessions, 10 eligible TWSE sessions
    ipo_date = sessions[ipo_idx]
    query_date = sessions[-1]
    as_of = datetime(query_date.year, query_date.month, query_date.day, 18, 0, tzinfo=TAIPEI_TZ)

    price_rows: list[dict[str, Any]] = []
    for idx, d in enumerate(sessions):
        # Newly listed stock 8801: 65 pre-listing rows (including anomalous OHLC) + 10 listed rows
        if idx < ipo_idx:
            price_rows.append(
                _make_price_row(
                    d,
                    "8801",
                    open_=55.0 if idx % 10 != 0 else 60.0,  # anomalous open > high every 10th day
                    high=56.0,
                    low=54.0,
                    close=55.5,
                    turnover=5_550_000.0,
                )
            )
        else:
            price_rows.append(
                _make_price_row(
                    d, "8801", open_=80.0, high=82.0, low=79.0, close=81.0, turnover=8_100_000.0
                )
            )
        # Benchmark listed stock 2330 present all 75 sessions
        price_rows.append(_make_price_row(d, "2330"))

    sec_df = pd.DataFrame(
        [
            _make_sec_row("8801", market="TWSE", listing_date=ipo_date),
            _make_sec_row("2330", market="TWSE", listing_date=date(1994, 9, 5)),
        ]
    )

    storage = ParquetDuckDBStorage(tmp_path)
    calendar = TaiwanTradingCalendar.from_trading_days(sessions)
    provider = _StaticProvider(
        "stub",
        {
            DatasetName.SECURITY_MASTER: sec_df,
            DatasetName.DAILY_PRICES: pd.DataFrame(price_rows),
        },
    )
    pipe = DataSyncPipeline(provider, storage, calendar)
    pipe.sync_dataset(DatasetName.SECURITY_MASTER, start_date=sessions[0], end_date=sessions[-1])
    pipe.sync_dataset(DatasetName.DAILY_PRICES, start_date=sessions[0], end_date=sessions[-1])

    loader = PointInTimeDataLoader(storage, calendar)
    view = loader.view(as_of=as_of, lookback_days=61)

    # Benchmark 2330 receives all 61 market sessions
    s2330 = view.prices[view.prices["symbol"] == "2330"]
    assert len(s2330) == 61

    # Newly listed 8801 receives ONLY its 10 eligible listed observations — ZERO pre-listing rows
    s8801 = view.prices[view.prices["symbol"] == "8801"].sort_values("date")
    assert len(s8801) == 10
    assert s8801["date"].min() == ipo_date
    assert s8801["date"].max() == query_date
    assert set(s8801["market"]) == {"TWSE"}
    assert set(s8801["research_eligible"]) == {True}

    # Snapshot prior to IPO must also exclude 8801's pre-listing observation
    pre_ipo_day = sessions[ipo_idx - 1]
    pre_snap = loader.snapshot(
        as_of=datetime(
            pre_ipo_day.year, pre_ipo_day.month, pre_ipo_day.day, 18, 0, tzinfo=TAIPEI_TZ
        )
    )
    assert "8801" not in pre_snap.bars.index
    assert "2330" in pre_snap.bars.index


def test_unknown_listing_date_and_evidence_based_listing_age_bounds() -> None:
    """Unknown listing_date is preserved (never fabricated) and evaluated via
    evidence-based minimum listing age lower bounds (KNOWN_ELIGIBLE / KNOWN_INELIGIBLE / UNKNOWN).
    """
    calendar = TaiwanTradingCalendar.from_trading_days(_weekday_sessions(date(2023, 1, 3), 320))
    all_days = calendar.trading_days(date(2023, 1, 3), date(2024, 5, 1))
    as_of_date = all_days[299]  # 300th trading day

    # 1. Known listing_date with >= 252 trading days -> KNOWN_ELIGIBLE
    known_old = assess_listing_age_eligibility(
        symbol="2330",
        as_of_date=as_of_date,
        listing_date=all_days[0],
        observed_listed_sessions=300,
        min_listing_days=252,
        calendar=calendar,
    )
    assert known_old.eligibility == ListingAgeEligibility.KNOWN_ELIGIBLE
    assert known_old.exact_listing_sessions == 300
    assert known_old.observed_listed_sessions == 300

    # 2. Known listing_date with < 252 trading days -> KNOWN_INELIGIBLE
    known_new = assess_listing_age_eligibility(
        symbol="1563",
        as_of_date=as_of_date,
        listing_date=all_days[250],
        observed_listed_sessions=50,
        min_listing_days=252,
        calendar=calendar,
    )
    assert known_new.eligibility == ListingAgeEligibility.KNOWN_INELIGIBLE
    assert known_new.exact_listing_sessions == 50

    # 3. Unknown listing_date, but observed eligible history proves >= 252 days -> KNOWN_ELIGIBLE
    unknown_proven = assess_listing_age_eligibility(
        symbol="2888",
        as_of_date=as_of_date,
        listing_date=None,
        observed_listed_sessions=290,
        min_listing_days=252,
        calendar=calendar,
    )
    assert unknown_proven.eligibility == ListingAgeEligibility.KNOWN_ELIGIBLE
    assert unknown_proven.exact_listing_sessions is None
    assert unknown_proven.observed_listed_sessions == 290

    # 4. Unknown listing_date with insufficient observed span (e.g. only 152 days) -> UNKNOWN
    unknown_insufficient = assess_listing_age_eligibility(
        symbol="1701",
        as_of_date=as_of_date,
        listing_date=None,
        observed_listed_sessions=152,
        min_listing_days=252,
        calendar=calendar,
    )
    assert unknown_insufficient.eligibility == ListingAgeEligibility.UNKNOWN
    assert unknown_insufficient.exact_listing_sessions is None
    assert unknown_insufficient.observed_listed_sessions == 152


def test_confirmed_suspension_vs_unconfirmed_missing_and_no_synthetic_ohlc() -> None:
    """Distinguish confirmed suspension events from unconfirmed missing bars and
    NO_TRADE / UNKNOWN trading states without synthesizing OHLC values.
    """
    sessions = _weekday_sessions(date(2024, 8, 15), 10)
    calendar = TaiwanTradingCalendar.from_trading_days(sessions)

    # Stock 1701: missing sessions[4..6] (3 trading days) prior to delisting
    # Stock 2888: zero-volume NaN-OHLC bar on sessions[5], valid zero-volume bar on sessions[6]
    price_rows: list[dict[str, Any]] = []
    for idx, d in enumerate(sessions):
        if idx not in {4, 5, 6}:
            price_rows.append(_make_price_row(d, "1701"))
        if idx == 5:
            # Zero-volume, NaN OHLC (exchange halt style)
            price_rows.append(
                _make_price_row(
                    d,
                    "2888",
                    open_=np.nan,
                    high=np.nan,
                    low=np.nan,
                    close=np.nan,
                    volume=0,
                    turnover=0.0,
                    is_halted=True,
                    trading_status=TradingStatus.UNKNOWN.value,
                )
            )
        elif idx == 6:
            # Valid OHLC but zero volume -> NO_TRADE
            price_rows.append(
                _make_price_row(
                    d,
                    "2888",
                    volume=0,
                    turnover=0.0,
                    is_halted=False,
                    trading_status=TradingStatus.NO_TRADE.value,
                )
            )
        else:
            price_rows.append(_make_price_row(d, "2888"))

    prices_df = pd.DataFrame(price_rows)
    sec_df = pd.DataFrame(
        [
            _make_sec_row(
                "1701",
                market="TWSE",
                listing_date=None,
                delisting_date=sessions[-1] + timedelta(days=2),
            ),
            _make_sec_row("2888", market="TWSE", listing_date=None, delisting_date=None),
        ]
    )

    # A. WITHOUT confirmed trading_halts:
    # - 1701 missing bars -> WARNING missing_symbol_trading_days (NOT silently treated as suspended)
    # - 2888 zero-volume NaN bar -> trading_status=UNKNOWN (not inferred as SUSPENDED),
    #   NaN OHLC preserved without synthesis
    unconfirmed = classify_daily_prices_eligibility(prices_df, sec_df, trading_halts=None)
    row_2888_d5 = unconfirmed[
        (unconfirmed["symbol"] == "2888") & (unconfirmed["date"] == sessions[5])
    ]
    assert row_2888_d5["trading_status"].iloc[0] == TradingStatus.UNKNOWN.value
    assert pd.isna(row_2888_d5["close"].iloc[0])  # No synthetic OHLC

    validator = DataValidator(calendar=calendar)
    issues_no_halts, _ = validator.validate_dataframe(
        DatasetName.DAILY_PRICES.value,
        unconfirmed,
        security_master=sec_df,
        trading_halts=None,
        expected_start_date=sessions[0],
        expected_end_date=sessions[-1],
    )
    assert any(
        i.check == "missing_symbol_trading_days"
        and i.severity == ValidationSeverity.WARNING
        and i.affected_rows == 3
        for i in issues_no_halts
    )
    assert not any(i.check == "confirmed_suspension_no_bar" for i in issues_no_halts)

    # B. WITH confirmed official trading_halts:
    # - 1701 missing bars -> INFO confirmed_suspension_no_bar, still NO synthetic bars
    # - 2888 zero-volume NaN bar -> upgraded to TradingStatus.SUSPENDED, NaN OHLC still preserved
    halts_df = pd.DataFrame(
        [
            {
                "symbol": "1701",
                "halt_start": sessions[4],
                "halt_end": sessions[6],
                "reason": "share_conversion_trading_cessation",
                "available_at": datetime(2024, 8, 1, 18, 0, tzinfo=TAIPEI_TZ),
                "source": "twse_official",
            },
            {
                "symbol": "2888",
                "halt_start": sessions[5],
                "halt_end": sessions[5],
                "reason": "material_announcement_halt",
                "available_at": datetime(2024, 8, 21, 18, 0, tzinfo=TAIPEI_TZ),
                "source": "twse_official",
            },
        ]
    )
    confirmed = classify_daily_prices_eligibility(prices_df, sec_df, trading_halts=halts_df)
    assert len(confirmed) == len(prices_df)  # Zero synthetic bars inserted for 1701
    row_2888_d5_conf = confirmed[
        (confirmed["symbol"] == "2888") & (confirmed["date"] == sessions[5])
    ]
    assert row_2888_d5_conf["trading_status"].iloc[0] == TradingStatus.SUSPENDED.value
    assert pd.isna(row_2888_d5_conf["close"].iloc[0])  # Still no synthetic OHLC

    issues_with_halts, _ = validator.validate_dataframe(
        DatasetName.DAILY_PRICES.value,
        confirmed,
        security_master=sec_df,
        trading_halts=halts_df,
        expected_start_date=sessions[0],
        expected_end_date=sessions[-1],
    )
    assert any(
        i.check == "confirmed_suspension_no_bar"
        and i.severity == ValidationSeverity.INFO
        and i.affected_rows == 3
        for i in issues_with_halts
    )
    assert not any(i.check == "missing_symbol_trading_days" for i in issues_with_halts)


def test_tpex_daily_quotes_canonical_exact_shares_and_twd_parsing() -> None:
    """TPExProvider.fetch_daily_quotes parses official TPEx dailyQuotes total-market
    exact shares and exact TWD (reconciling FinMind 6488 2024-03-07 to the single share/TWD).
    """
    official_payload = {
        "stat": "ok",
        "date": "20240307",
        "tables": [
            {
                "title": "上櫃股票每日收盤行情(不含定價)",
                "fields": [
                    "代號",
                    "名稱",
                    "收盤",
                    "漲跌",
                    "開盤",
                    "最高",
                    "最低",
                    "均價",
                    "成交股數",
                    "成交金額(元)",
                    "成交筆數",
                ],
                "data": [
                    [
                        "6488",
                        "環球晶",
                        "593.00",
                        "+12.00",
                        "590.00",
                        "599.00",
                        "584.00",
                        "592.54",
                        "4,106,759",
                        "2,433,409,981",
                        "4,821",
                    ],
                    [
                        "00679B",
                        "元大美債20年",
                        "31.10",
                        "+0.10",
                        "31.05",
                        "31.15",
                        "31.00",
                        "31.08",
                        "50,000,000",
                        "1,554,000,000",
                        "12,000",
                    ],
                ],
            }
        ],
    }
    provider = TPExProvider(http_client=_FakeHttpClient(official_payload))  # type: ignore[arg-type]
    df = provider.fetch_daily_quotes(date(2024, 3, 7), symbols=["6488"])
    assert len(df) == 1
    row = df.iloc[0]
    assert row["symbol"] == "6488"
    assert row["date"] == date(2024, 3, 7)
    assert row["open"] == pytest.approx(590.0)
    assert row["high"] == pytest.approx(599.0)
    assert row["low"] == pytest.approx(584.0)
    assert row["close"] == pytest.approx(593.0)
    assert int(row["volume"]) == 4_106_759
    assert float(row["turnover"]) == pytest.approx(2_433_409_981.0)
    assert row["market"] == "TPEX"


def test_validation_status_aggregation_not_verified_on_empty() -> None:
    """Empty dataset reports NOT_VERIFIED and research_ready=False without hiding gaps."""
    validator = DataValidator()
    empty_df = pd.DataFrame(
        columns=[
            "date",
            "symbol",
            "open",
            "high",
            "low",
            "close",
            "volume",
            "turnover",
            "available_at",
            "source",
        ]
    )
    _, cov = validator.validate_dataframe(DatasetName.DAILY_PRICES.value, empty_df)
    assert cov.status == ValidationStatus.NOT_VERIFIED
    assert cov.research_ready is False
    assert cov.row_count == 0
    assert cov.eligible_row_count == 0
