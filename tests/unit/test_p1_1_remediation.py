"""Phase 1.1 regression tests for ISSUE-001..005, 007..010, and 017."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from tests.fixtures.synthetic_market import generate_synthetic_market
from twquant.data.calendar import TaiwanTradingCalendar
from twquant.data.loader import PointInTimeDataLoader
from twquant.data.providers import FinMindProvider, InMemoryDataProvider
from twquant.data.schemas import (
    DatasetName,
    normalize_timestamp_series,
)
from twquant.data.storage import ParquetDuckDBStorage
from twquant.data.sync import DataSyncPipeline
from twquant.data.validator import DataValidator, ValidationSeverity
from twquant.domain import (
    TAIPEI_TZ,
    Currency,
    MarketDataView,
    MarketSnapshot,
)
from twquant.interfaces import UniverseFilter


def _tpe(day: date, hour: int = 13, minute: int = 30, second: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, second, tzinfo=TAIPEI_TZ)


class _StubHttp:
    def __init__(self, responses: list[Any]) -> None:
        self._responses = list(responses)

    def get_json(
        self,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float = 30.0,
    ) -> Any:
        return self._responses.pop(0)


# ---------------------------------------------------------------------------
# ISSUE-001: Future delisting leakage & announcement vs effective time
# ---------------------------------------------------------------------------


@pytest.mark.synthetic
def test_future_delisting_mutation_does_not_affect_historical_view_or_snapshot(
    tmp_path: Path,
) -> None:
    days = (date(2024, 1, 2), date(2024, 1, 3), date(2024, 1, 4), date(2024, 1, 5))
    cal = TaiwanTradingCalendar.from_trading_days(days)

    def _seed(root: Path, delist_date: date) -> PointInTimeDataLoader:
        storage = ParquetDuckDBStorage(root)
        prices = pd.DataFrame(
            [
                {
                    "date": d,
                    "symbol": "2475",
                    "open": 10.0,
                    "high": 10.5,
                    "low": 9.8,
                    "close": 10.2,
                    "volume": 50_000,
                    "turnover": 510_000.0,
                    "is_halted": False,
                    "currency": Currency.TWD.value,
                    "available_at": _tpe(d, 13, 30),
                }
                for d in days
            ]
        )
        sec = pd.DataFrame(
            [
                {
                    "symbol": "2475",
                    "market": "TWSE",
                    "security_type": "common_stock",
                    "industry": "Optoelectronics",
                    "listing_date": date(2001, 1, 2),
                    "delisting_date": delist_date,
                    "effective_date": date(2024, 1, 2),
                    "available_at": _tpe(date(2024, 1, 2), 9, 0),
                }
            ]
        )
        storage.write(DatasetName.DAILY_PRICES.value, prices)
        storage.write(DatasetName.SECURITY_MASTER.value, sec)
        return PointInTimeDataLoader(storage, cal, is_synthetic=True)

    loader_a = _seed(tmp_path / "a", date(2024, 1, 8))
    loader_b = _seed(tmp_path / "b", date(2024, 6, 1))

    t_hist = _tpe(date(2024, 1, 4), 13, 30)
    va, vb = loader_a.view(t_hist), loader_b.view(t_hist)
    sa, sb = loader_a.snapshot(t_hist), loader_b.snapshot(t_hist)

    assert va.security_master is not None and vb.security_master is not None
    pd.testing.assert_frame_equal(va.security_master, vb.security_master)
    assert pd.isna(va.security_master.loc[0, "delisting_date"])
    pd.testing.assert_frame_equal(sa.bars, sb.bars)
    assert pd.isna(sa.bars.loc["2475", "delisting_date"])


@pytest.mark.synthetic
def test_delisting_date_exposed_only_after_explicit_announcement_timestamp(tmp_path: Path) -> None:
    days = (date(2024, 1, 2), date(2024, 1, 3), date(2024, 1, 4), date(2024, 1, 8))
    cal = TaiwanTradingCalendar.from_trading_days(days)
    storage = ParquetDuckDBStorage(tmp_path / "data")

    prices = pd.DataFrame(
        [
            {
                "date": d,
                "symbol": "2475",
                "open": 10.0,
                "high": 10.5,
                "low": 9.8,
                "close": 10.2,
                "volume": 50_000,
                "turnover": 510_000.0,
                "is_halted": False,
                "currency": Currency.TWD.value,
                "available_at": _tpe(d, 13, 30),
            }
            for d in days[:3]
        ]
    )
    sec = pd.DataFrame(
        [
            {
                "symbol": "2475",
                "market": "TWSE",
                "security_type": "common_stock",
                "industry": "Optoelectronics",
                "listing_date": date(2001, 1, 2),
                "delisting_date": date(2024, 1, 8),
                "effective_date": date(2024, 1, 2),
                "available_at": _tpe(date(2024, 1, 2), 9, 0),
                "delisting_announced_at": _tpe(date(2024, 1, 4), 9, 0),
            }
        ]
    )
    storage.write(DatasetName.DAILY_PRICES.value, prices)
    storage.write(DatasetName.SECURITY_MASTER.value, sec)
    loader = PointInTimeDataLoader(storage, cal, is_synthetic=True)

    # Before announcement (2024-01-03): delisting_date MUST be masked
    v_before = loader.view(_tpe(date(2024, 1, 3), 13, 30))
    assert v_before.security_master is not None
    assert pd.isna(v_before.security_master.loc[0, "delisting_date"])

    # At/after announcement (2024-01-04 09:00) but before effective delisting (2024-01-08):
    # stock is still active AND announced delisting_date is legitimately visible
    v_after_ann = loader.view(_tpe(date(2024, 1, 4), 13, 30))
    assert v_after_ann.security_master is not None
    assert v_after_ann.security_master.loc[0, "delisting_date"] == date(2024, 1, 8)

    # On effective delisting_date (2024-01-08): excluded from active universe
    v_delisted = loader.view(_tpe(date(2024, 1, 8), 13, 30))
    assert v_delisted.security_master is not None
    assert v_delisted.security_master.empty


# ---------------------------------------------------------------------------
# ISSUE-002 & ISSUE-003: Domain validation & O(1) CoW DataFrame mutation safety
# ---------------------------------------------------------------------------


def test_market_data_view_rejects_intraday_close_without_available_at_and_future_delisting() -> (
    None
):
    # Pre-close query (09:00) with same-day bar lacking available_at must raise
    pre_close = _tpe(date(2024, 1, 5), 9, 0)
    prices_no_avail = pd.DataFrame({"date": [date(2024, 1, 5)], "symbol": ["2330"], "close": [590]})
    with pytest.raises(ValueError, match="intraday look-ahead"):
        MarketDataView(as_of=pre_close, available_at=pre_close, prices=prices_no_avail)

    # Unannounced future delisting_date in security_master must be rejected
    as_of = _tpe(date(2024, 1, 5), 13, 30)
    prices_ok = pd.DataFrame(
        {
            "date": [date(2024, 1, 5)],
            "symbol": ["2475"],
            "close": [10.0],
            "available_at": [as_of],
        }
    )
    leaked_sm = pd.DataFrame(
        [
            {
                "symbol": "2475",
                "market": "TWSE",
                "security_type": "common_stock",
                "industry": "Tech",
                "listing_date": date(2015, 1, 5),
                "delisting_date": date(2024, 2, 1),
                "effective_date": date(2024, 1, 2),
                "available_at": _tpe(date(2024, 1, 2), 9, 0),
            }
        ]
    )
    with pytest.raises(ValueError, match="delisting_date"):
        MarketDataView(
            as_of=as_of,
            available_at=as_of,
            prices=prices_ok,
            security_master=leaked_sm,
        )


def test_dataframe_mutation_safety_for_view_and_snapshot() -> None:
    as_of = _tpe(date(2024, 1, 5), 13, 30)
    orig_prices = pd.DataFrame(
        {
            "date": [date(2024, 1, 5)],
            "symbol": ["2330"],
            "close": [590.0],
            "available_at": [as_of],
        }
    )
    view = MarketDataView(as_of=as_of, available_at=as_of, prices=orig_prices)

    # 1. Caller mutates original DataFrame after construction -> view is unaffected
    orig_prices.loc[0, "close"] = 9999.0
    orig_prices.loc[0, "date"] = date(2099, 1, 1)
    assert view.prices.loc[0, "close"] == pytest.approx(590.0)
    assert view.prices.loc[0, "date"] == date(2024, 1, 5)

    # 2. Downstream consumer mutates returned view.prices -> next read is unaffected
    consumer_df = view.prices
    consumer_df.loc[0, "close"] = -1.0
    consumer_df["injected"] = True
    assert view.prices.loc[0, "close"] == pytest.approx(590.0)
    assert "injected" not in view.prices.columns

    # 3. Same isolation guarantee for MarketSnapshot.bars
    orig_bars = pd.DataFrame(
        {"date": [date(2024, 1, 5)], "close": [590.0], "available_at": [as_of]},
        index=pd.Index(["2330"], name="symbol"),
    )
    snap = MarketSnapshot(
        trading_date=date(2024, 1, 5),
        as_of=as_of,
        available_at=as_of,
        bars=orig_bars,
    )
    orig_bars.loc["2330", "close"] = 1.0
    snap_df = snap.bars
    snap_df.loc["2330", "close"] = 2.0
    assert snap.bars.loc["2330", "close"] == pytest.approx(590.0)


# ---------------------------------------------------------------------------
# ISSUE-004: Timezone handling (no silent UTC +8h shift)
# ---------------------------------------------------------------------------


def test_timezone_normalization_prevents_eight_hour_shift() -> None:
    # 1. Naive datetime, naive datetime64, naive ISO string, and date-only are all rejected
    for bad_input in (
        pd.Series([datetime(2024, 1, 2, 13, 30)]),
        pd.Series(pd.to_datetime(["2024-01-02 13:30:00"])),
        pd.Series(["2024-01-02 13:30:00"]),
        pd.Series(["2024-01-02"]),
        pd.Series([date(2024, 1, 2)]),
    ):
        with pytest.raises(ValueError, match=r"timezone-aware|date-only"):
            normalize_timestamp_series(bad_input, "available_at")

    # 2. Explicit provider source_tz=TAIPEI_TZ localizes 13:30 WITHOUT shifting +8h to 21:30
    naive_local = pd.Series([datetime(2024, 1, 2, 13, 30)])
    localized = normalize_timestamp_series(naive_local, "available_at", source_tz=TAIPEI_TZ)
    assert localized.iloc[0].to_pydatetime() == _tpe(date(2024, 1, 2), 13, 30)

    # 3. UTC instant 05:30Z accurately converts to 13:30+08:00
    utc_series = pd.Series([datetime(2024, 1, 2, 5, 30, tzinfo=UTC)])
    converted = normalize_timestamp_series(utc_series, "available_at")
    assert converted.iloc[0].to_pydatetime() == _tpe(date(2024, 1, 2), 13, 30)

    # 4. Asia/Taipei instant stays unchanged
    tpe_series = pd.Series([_tpe(date(2024, 1, 2), 13, 30)])
    preserved = normalize_timestamp_series(tpe_series, "available_at")
    assert preserved.iloc[0].to_pydatetime() == _tpe(date(2024, 1, 2), 13, 30)

    # 5. Unknown timestamps stay NaT
    unknown = pd.Series([None, pd.NaT])
    norm_unknown = normalize_timestamp_series(unknown, "available_at")
    assert norm_unknown.isna().all()
    assert norm_unknown.dt.tz == TAIPEI_TZ


def test_sync_date_only_fundamental_published_at_not_shifted_to_0800(tmp_path: Path) -> None:
    cal = TaiwanTradingCalendar(holidays=(date(2024, 1, 1),))
    storage = ParquetDuckDBStorage(tmp_path / "data")
    fund_raw = pd.DataFrame(
        [
            {
                "symbol": "2330",
                "field": "roe",
                "period_end": date(2023, 12, 31),
                "published_at": "2024-03-29",  # date-only string
                "available_at": pd.NaT,
                "value": 0.25,
                "revision": 0,
            }
        ]
    )
    pipe = DataSyncPipeline(
        InMemoryDataProvider({DatasetName.FUNDAMENTALS.value: fund_raw}),
        storage,
        cal,
    )
    pipe.sync_dataset(DatasetName.FUNDAMENTALS, start_date=date(2023, 1, 1))
    processed = storage.read(DatasetName.FUNDAMENTALS.value)
    # Local Taiwan midnight (00:00+08:00), NOT 08:00+08:00 from silent UTC shift
    assert processed.loc[0, "published_at"].to_pydatetime() == _tpe(date(2024, 3, 29), 0, 0)
    assert processed.loc[0, "available_at"].to_pydatetime() == _tpe(date(2024, 4, 1), 9, 0)


# ---------------------------------------------------------------------------
# ISSUE-005: FinMind security_master correctness & unknown metadata diagnostics
# ---------------------------------------------------------------------------


def test_finmind_security_master_classification_leading_zeros_and_no_fabricated_ipo(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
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
                    },
                    {
                        "industry_category": "半導體業",
                        "stock_id": "2330",
                        "stock_name": "台積電",
                        "type": "twse",
                        "date": "2024-12-20",
                    },
                    {
                        "industry_category": "金融保險業",
                        "stock_id": "2881A",
                        "stock_name": "富邦特",
                        "type": "twse",
                        "date": "2024-12-20",
                    },
                    {
                        "industry_category": "認購權證",
                        "stock_id": "030001",
                        "stock_name": "某權證",
                        "type": "twse",
                        "date": "2024-12-20",
                    },
                    {
                        "industry_category": "",
                        "stock_id": "99999",
                        "stock_name": "神秘標的",
                        "type": "tpex",
                        "date": "2024-12-20",
                    },
                ],
            }
        ]
    )
    provider = FinMindProvider(http_client=http)
    parsed = provider.fetch(DatasetName.SECURITY_MASTER.value, start_date=date(2024, 1, 2))
    by_sym = parsed.set_index("symbol")

    # Preserve leading zeros
    assert "0050" in by_sym.index
    assert "030001" in by_sym.index

    # Accurate classification (no ETF/preferred/warrant/ambiguous misclassified as common_stock)
    assert by_sym.loc["0050", "security_type"] == "etf"
    assert by_sym.loc["2330", "security_type"] == "common_stock"
    assert by_sym.loc["2881A", "security_type"] == "preferred"
    assert by_sym.loc["030001", "security_type"] == "warrant"
    assert by_sym.loc["99999", "security_type"] == "unknown"

    # FinMind snapshot date MUST NOT be fabricated into IPO listing_date
    assert by_sym["listing_date"].isna().all()
    assert (by_sym["effective_date"] == date(2024, 12, 20)).all()

    # Sync through DataSyncPipeline applies conservative next-trading-day open available_at
    cal = TaiwanTradingCalendar()
    storage = ParquetDuckDBStorage(tmp_path / "data")
    pipe = DataSyncPipeline(
        InMemoryDataProvider({DatasetName.SECURITY_MASTER.value: parsed}),
        storage,
        cal,
    )
    pipe.sync_dataset(DatasetName.SECURITY_MASTER, start_date=date(2024, 1, 2))

    # Validator emits explicit diagnostics for missing listing_date & unknown security_type
    report = DataValidator(cal).validate_storage(storage)
    warn_checks = {i.check for i in report.issues if i.severity == ValidationSeverity.WARNING}
    assert "missing_listing_date" in warn_checks
    assert "unknown_security_type" in warn_checks

    # Loader at 2024-12-23 09:00+08:00 (next trading day after Fri 2024-12-20) does NOT silently
    # drop all rows to an empty universe, and logs diagnostic warning for unknown listing_date.
    storage.write(
        DatasetName.DAILY_PRICES.value,
        pd.DataFrame(
            [
                {
                    "date": date(2024, 12, 23),
                    "symbol": "2330",
                    "open": 1000.0,
                    "high": 1010.0,
                    "low": 995.0,
                    "close": 1005.0,
                    "volume": 10_000_000,
                    "turnover": 10_050_000_000.0,
                    "is_halted": False,
                    "currency": "TWD",
                    "available_at": _tpe(date(2024, 12, 23), 13, 30),
                }
            ]
        ),
    )
    loader = PointInTimeDataLoader(storage, cal, is_synthetic=True)
    with caplog.at_level(logging.WARNING, logger="twquant.data.loader"):
        view = loader.view(_tpe(date(2024, 12, 23), 13, 30))
    assert view.security_master is not None
    assert "2330" in set(view.security_master["symbol"])
    assert "0050" in set(view.security_master["symbol"])
    assert any("unknown listing_date" in rec.message for rec in caplog.records)

    # Before effective_date / available_at (2024-12-20): NOT retroactively available
    view_before = loader.view(_tpe(date(2024, 12, 20), 13, 30))
    assert view_before.security_master is not None
    assert view_before.security_master.empty


# ---------------------------------------------------------------------------
# ISSUE-007 & ISSUE-008: UniverseFilter(MarketDataView) & PIT Valuations
# ---------------------------------------------------------------------------


@pytest.mark.synthetic
def test_universe_filter_uses_market_data_view_without_db_access_and_loads_pit_valuations(
    tmp_path: Path,
) -> None:
    bundle = generate_synthetic_market(seed=42, num_days=25)
    cal = TaiwanTradingCalendar.from_trading_days(bundle.trading_days)
    storage = ParquetDuckDBStorage(tmp_path / "data")
    storage.write(DatasetName.DAILY_PRICES.value, bundle.prices)
    storage.write(DatasetName.SECURITY_MASTER.value, bundle.security_master)
    storage.write(DatasetName.VALUATIONS.value, bundle.valuations)

    loader = PointInTimeDataLoader(storage, cal, is_synthetic=True)
    as_of = _tpe(bundle.trading_days[21], 13, 30)
    view = loader.view(as_of, lookback_days=20)

    # ISSUE-008: Valuations loaded PIT and strictly capped at as_of
    assert view.valuations is not None
    assert not view.valuations.empty
    assert view.valuations["date"].max() == bundle.trading_days[21]
    assert view.valuations["date"].nunique() == 20
    assert {"pe", "pb", "dividend_yield"}.issubset(view.valuations.columns)

    # ISSUE-007: Sample UniverseFilter operates ONLY on MarketDataView (no storage/provider/DB)
    class _ViewOnlyUniverseFilter:
        def apply(self, mv: MarketDataView) -> pd.Index:
            assert mv.security_master is not None
            sm = mv.security_master.set_index("symbol")
            common = sm[
                (sm["security_type"] == "common_stock")
                & (sm["market"].isin(["TWSE", "TPEX"]))
                & (sm["listing_date"].notna())
                & (sm["listing_date"].map(lambda d: (mv.as_of.date() - d).days >= 252))
            ].index
            avg_turn = mv.prices.groupby("symbol")["turnover"].mean()
            latest_close = mv.prices.sort_values("date").groupby("symbol")["close"].last()
            eligible = [
                sym
                for sym in common
                if avg_turn.get(sym, 0.0) >= 1_000_000.0 and latest_close.get(sym, 0.0) >= 10.0
            ]
            return pd.Index(sorted(eligible), name="symbol")

    uf = _ViewOnlyUniverseFilter()
    assert isinstance(uf, UniverseFilter)
    selected = uf.apply(view)
    assert "0050" not in selected  # ETF excluded
    assert "9001" in selected


# ---------------------------------------------------------------------------
# ISSUE-009: Schema / Validator / Storage / Loader alignment & view.available_at
# ---------------------------------------------------------------------------


def test_schema_validator_loader_available_at_alignment_and_view_max_available_at(
    tmp_path: Path,
) -> None:
    # 1. Missing available_at on daily_prices fails DataValidator AND raises ValueError in Loader
    prices_no_avail = pd.DataFrame(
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
            }
        ]
    )
    issues, _ = DataValidator().validate_dataframe(DatasetName.DAILY_PRICES, prices_no_avail)
    assert any(
        i.check == "required_columns" and i.severity == ValidationSeverity.ERROR for i in issues
    )

    storage = ParquetDuckDBStorage(tmp_path / "missing_col")
    storage.write(DatasetName.DAILY_PRICES.value, prices_no_avail)
    loader_bad = PointInTimeDataLoader(storage, TaiwanTradingCalendar())
    with pytest.raises(ValueError, match="missing required PIT column"):
        loader_bad.view(_tpe(date(2024, 1, 2), 13, 30))

    # 2. view.available_at reflects newer fundamentals / corporate_actions than prices
    st2 = ParquetDuckDBStorage(tmp_path / "max_avail")
    st2.write(
        DatasetName.DAILY_PRICES.value,
        pd.DataFrame(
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
                    "available_at": _tpe(date(2024, 1, 2), 13, 30),
                }
            ]
        ),
    )
    # Fundamental announced on 2024-01-03 09:00 (newer than 2024-01-02 13:30 price!)
    st2.write(
        DatasetName.FUNDAMENTALS.value,
        pd.DataFrame(
            [
                {
                    "symbol": "2330",
                    "field": "roe",
                    "period_end": date(2023, 9, 30),
                    "published_at": _tpe(date(2024, 1, 2), 16, 0),
                    "available_at": _tpe(date(2024, 1, 3), 9, 0),
                    "value": 0.25,
                    "revision": 0,
                }
            ]
        ),
    )
    loader2 = PointInTimeDataLoader(st2, TaiwanTradingCalendar())
    view_pre_open = loader2.view(_tpe(date(2024, 1, 3), 9, 0))
    assert view_pre_open.available_at == _tpe(date(2024, 1, 3), 9, 0)


# ---------------------------------------------------------------------------
# ISSUE-010: Lookback boundary conditions (61 sessions, intraday, holidays, halts)
# ---------------------------------------------------------------------------


@pytest.mark.synthetic
def test_lookback_semantics_across_intraday_holiday_suspension_and_61_sessions(
    tmp_path: Path,
) -> None:
    # Build 70 market trading sessions (excluding 2024-01-01 New Year holiday)
    cal_rule = TaiwanTradingCalendar(holidays=(date(2024, 1, 1),))
    all_days = cal_rule.trading_days(date(2023, 12, 1), date(2024, 4, 30))[:70]
    cal = TaiwanTradingCalendar.from_trading_days(all_days)
    storage = ParquetDuckDBStorage(tmp_path / "data")

    rows: list[dict[str, Any]] = []
    for i, d in enumerate(all_days):
        avail = _tpe(d, 13, 30)
        rows.append(
            {
                "date": d,
                "symbol": "2330",
                "open": 500.0 + i,
                "high": 502.0 + i,
                "low": 499.0 + i,
                "close": 501.0 + i,
                "volume": 10_000,
                "turnover": (501.0 + i) * 10_000,
                "is_halted": False,
                "currency": "TWD",
                "available_at": avail,
            }
        )
        # Stock 3034 suspended (missing row) on day index 65; must NOT shift market window!
        if i != 65:
            rows.append(
                {
                    "date": d,
                    "symbol": "3034",
                    "open": 300.0 + i,
                    "high": 302.0 + i,
                    "low": 299.0 + i,
                    "close": 301.0 + i,
                    "volume": 5_000,
                    "turnover": (301.0 + i) * 5_000,
                    "is_halted": False,
                    "currency": "TWD",
                    "available_at": avail,
                }
            )
    storage.write(DatasetName.DAILY_PRICES.value, pd.DataFrame(rows))
    loader = PointInTimeDataLoader(storage, cal, is_synthetic=True)

    # 1. After market close: 60-day return requests 61 valid market sessions
    day68 = all_days[68]
    v_61 = loader.view(_tpe(day68, 13, 30), lookback_days=61)
    assert v_61.prices["date"].nunique() == 61
    assert v_61.prices["date"].min() == all_days[8]
    assert v_61.prices["date"].max() == day68
    # Individual stock 3034 has 60 rows (missing suspended day 65), market window stays 61 sessions
    assert len(v_61.prices[v_61.prices["symbol"] == "3034"]) == 60

    # 2. Pre-close (09:00) & intraday (11:15) on trading day anchor on previous trading session
    v_pre = loader.view(_tpe(day68, 9, 0), lookback_days=5)
    v_intra = loader.view(_tpe(day68, 11, 15), lookback_days=5)
    assert v_pre.prices["date"].nunique() == 5
    assert v_pre.prices["date"].max() == all_days[67]
    assert v_intra.prices["date"].max() == all_days[67]

    # 3. Market holiday (2024-01-01) anchors on prior trading day (2023-12-29)
    v_hol = loader.view(_tpe(date(2024, 1, 1), 13, 30), lookback_days=3)
    assert v_hol.prices["date"].nunique() == 3
    assert v_hol.prices["date"].max() == date(2023, 12, 29)

    # 4. Insufficient historical data: day index 4 with lookback_days=61 returns all 5 sessions
    v_short = loader.view(_tpe(all_days[4], 13, 30), lookback_days=61)
    assert v_short.prices["date"].nunique() == 5

    # 5. Query earlier than earliest trading session returns clean empty dataset
    v_empty = loader.view(_tpe(all_days[0] - timedelta(days=5), 13, 30), lookback_days=5)
    assert v_empty.prices.empty
    assert len(v_empty.symbols()) == 0


# ---------------------------------------------------------------------------
# ISSUE-017: Synthetic fixture full schema conformance
# ---------------------------------------------------------------------------


@pytest.mark.synthetic
def test_all_synthetic_fixture_tables_pass_validator() -> None:
    bundle = generate_synthetic_market(seed=42)
    cal = TaiwanTradingCalendar.from_trading_days(bundle.trading_days)
    validator = DataValidator(calendar=cal)

    for ds, frame in (
        (DatasetName.DAILY_PRICES, bundle.prices),
        (DatasetName.TOTAL_RETURN_PRICES, bundle.total_return_prices),
        (DatasetName.FUNDAMENTALS, bundle.fundamentals),
        (DatasetName.VALUATIONS, bundle.valuations),
        (DatasetName.SECURITY_MASTER, bundle.security_master),
    ):
        issues, _ = validator.validate_dataframe(ds, frame)
        errors = [i for i in issues if i.severity == ValidationSeverity.ERROR]
        assert errors == [], f"Synthetic {ds.value} failed validation: {errors}"

    # Verify build_view also exposes valuations and respects PIT cutoff
    v = bundle.build_view(_tpe(bundle.trading_days[10], 13, 30))
    assert v.valuations is not None
    assert v.valuations["date"].max() == bundle.trading_days[10]
    assert v.security_master is not None
    assert not v.security_master.empty
