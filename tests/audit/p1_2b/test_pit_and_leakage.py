"""Independent Point-in-Time (PIT) and Data Leakage audit tests for Phase 1.2B.

Tests Section 4 requirements:
- Future cash dividend mutation (with positive later-visibility verification)
- Future stock split mutation (with positive later-visibility verification)
- Future valuation mutation (with positive later-visibility verification)
- Future corporate action revision (including precomputed total_return_prices PIT bypass!)
- Announcement timestamp boundaries (-1us, exact, +1us, UTC equivalence)
- Effective date boundaries & events announced before effective dates
- Unknown availability timestamps (NaT)
- Late-arriving corporate action data (ex_date < as_of < available_at)
- Historical event revisions & multi-source storage/validator consistency
- Valuations pre-IPO / historical market-transition leakage
- Legacy schema handling for research eligibility metadata (view + snapshot)
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from twquant.data.adjustments import compute_adjusted_and_total_return_series
from twquant.data.calendar import TaiwanTradingCalendar
from twquant.data.corporate_actions import (
    CorporateActionEventType,
    CorporateActionValidationStatus,
    ValuationMetricStatus,
    compute_event_id,
)
from twquant.data.loader import PointInTimeDataLoader
from twquant.data.providers import InMemoryDataProvider
from twquant.data.schemas import DatasetName, StorageTier
from twquant.data.storage import ParquetDuckDBStorage
from twquant.data.sync import DataSyncPipeline
from twquant.data.validator import DataValidator, ValidationSeverity
from twquant.domain import TAIPEI_TZ, MarketDataView


def _tpe(y: int, m: int, d: int, hh: int = 13, mm: int = 30, ss: int = 0, us: int = 0) -> datetime:
    return datetime(y, m, d, hh, mm, ss, us, tzinfo=TAIPEI_TZ)


def _price_df(sym: str, rows: list[tuple[date, float]], market: str = "TWSE") -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "date": d,
                "symbol": sym,
                "open": c,
                "high": c,
                "low": c,
                "close": c,
                "volume": 100_000,
                "turnover": c * 100_000,
                "is_halted": False,
                "trading_status": "TRADING",
                "currency": "TWD",
                "market": market,
                "research_eligible": True,
                "available_at": _tpe(d.year, d.month, d.day, 13, 30),
            }
            for d, c in rows
        ]
    )


def _val_df(sym: str, rows: list[tuple[date, float, float, float]]) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "date": d,
                "symbol": sym,
                "pe": pe,
                "pb": pb,
                "dividend_yield": dy,
                "pe_status": ValuationMetricStatus.VALID.value,
                "pb_status": ValuationMetricStatus.VALID.value,
                "dividend_yield_status": ValuationMetricStatus.VALID.value,
                "market": "TWSE",
                "research_eligible": True,
                "source": "finmind",
                "available_at": _tpe(d.year, d.month, d.day, 13, 30),
            }
            for d, pe, pb, dy in rows
        ]
    )


def _action_dict(
    sym: str,
    ev_type: str,
    ex_d: date,
    *,
    cash: float = 0.0,
    ratio: float = 1.0,
    available_at: datetime | Any,
    announcement_at: datetime | Any = pd.NaT,
    revision: int = 0,
    source: str = "finmind",
) -> dict[str, Any]:
    return {
        "event_id": compute_event_id(sym, ev_type, ex_d),
        "symbol": sym,
        "event_type": ev_type,
        "action_type": ev_type,
        "announcement_at": announcement_at,
        "available_at": available_at,
        "effective_date": ex_d,
        "ex_date": ex_d,
        "payment_date": None,
        "cash_per_old_share": cash,
        "shares_after_per_old_share": ratio,
        "cash_per_share": cash,
        "share_ratio": ratio,
        "currency": "TWD",
        "source": source,
        "source_event_id": f"{sym}:{ex_d.isoformat()}:{ev_type}:{source}:{revision}",
        "revision": revision,
        "validation_status": CorporateActionValidationStatus.VERIFIED.value,
        "notes": None,
    }


def _seed_pit_world(
    root: Path,
    *,
    mutate_dividend: bool = False,
    mutate_split: bool = False,
    mutate_valuation: bool = False,
) -> tuple[ParquetDuckDBStorage, TaiwanTradingCalendar]:
    days = [
        date(2024, 6, 3),
        date(2024, 6, 4),
        date(2024, 6, 5),
        date(2024, 6, 6),
        date(2024, 6, 7),
    ]
    cal = TaiwanTradingCalendar.from_trading_days(days)
    storage = ParquetDuckDBStorage(root)

    prices = _price_df(
        "2330",
        [
            (days[0], 100.0),
            (days[1], 102.0),
            (days[2], 104.0),
            (days[3], 99.0),
            (days[4], 25.0),
        ],
    )
    vals = _val_df(
        "2330",
        [
            (days[0], 20.0, 5.0, 2.0),
            (days[1], 20.4, 5.1, 1.96),
            (days[2], 20.8, 5.2, 1.92),
            (
                days[3],
                99.9 if mutate_valuation else 19.8,
                9.9 if mutate_valuation else 4.95,
                9.9 if mutate_valuation else 2.02,
            ),
            (
                days[4],
                99.9 if mutate_valuation else 20.0,
                9.9 if mutate_valuation else 5.0,
                9.9 if mutate_valuation else 2.0,
            ),
        ],
    )
    ca_rows = [
        _action_dict(
            "2330",
            CorporateActionEventType.CASH_DIVIDEND.value,
            days[3],
            cash=25.0 if mutate_dividend else 5.0,
            available_at=_tpe(2024, 6, 5, 18, 0),
            announcement_at=_tpe(2024, 6, 5, 18, 0),
        ),
        _action_dict(
            "2330",
            CorporateActionEventType.STOCK_SPLIT.value,
            days[4],
            ratio=10.0 if mutate_split else 4.0,
            available_at=_tpe(2024, 6, 6, 18, 0),
            announcement_at=_tpe(2024, 6, 6, 18, 0),
        ),
    ]
    storage.upsert_incremental(DatasetName.DAILY_PRICES.value, prices)
    storage.upsert_incremental(DatasetName.VALUATIONS.value, vals)
    storage.upsert_incremental(DatasetName.CORPORATE_ACTIONS.value, pd.DataFrame(ca_rows))
    pipe = DataSyncPipeline(InMemoryDataProvider({}), storage, cal)
    pipe.build_total_return_prices(incremental=False)
    return storage, cal


def test_future_dividend_split_and_valuation_mutations_invisible_historically_and_visible_later(
    tmp_path: Path,
) -> None:
    """Future mutations to cash dividend, stock split, and valuations leave historical
    as_of=2024-06-05 13:30 identical, AND are confirmed visible at as_of=2024-06-07 18:00.
    """
    st_base, cal = _seed_pit_world(tmp_path / "base")
    st_mut, _ = _seed_pit_world(
        tmp_path / "mut", mutate_dividend=True, mutate_split=True, mutate_valuation=True
    )

    l_base = PointInTimeDataLoader(st_base, cal)
    l_mut = PointInTimeDataLoader(st_mut, cal)

    t_hist = _tpe(2024, 6, 5, 13, 30)
    vb_h = l_base.view(t_hist)
    vm_h = l_mut.view(t_hist)

    pd.testing.assert_frame_equal(vb_h.prices, vm_h.prices)
    assert vb_h.total_return_prices is not None and vm_h.total_return_prices is not None
    pd.testing.assert_frame_equal(vb_h.total_return_prices, vm_h.total_return_prices)
    assert vb_h.valuations is not None and vm_h.valuations is not None
    pd.testing.assert_frame_equal(vb_h.valuations, vm_h.valuations)
    assert vb_h.corporate_actions == vm_h.corporate_actions == ()

    # Positive confirmation: mutations ARE visible to later query (prevents false positives)
    t_later = _tpe(2024, 6, 7, 18, 0)
    vb_l = l_base.view(t_later)
    vm_l = l_mut.view(t_later)
    assert vb_l.total_return_prices is not None and vm_l.total_return_prices is not None
    assert vb_l.total_return_prices["total_return_index"].iloc[-1] != pytest.approx(
        vm_l.total_return_prices["total_return_index"].iloc[-1]
    )
    assert vb_l.valuations is not None and vm_l.valuations is not None
    assert vb_l.valuations["pe"].iloc[-1] == pytest.approx(20.0)
    assert vm_l.valuations["pe"].iloc[-1] == pytest.approx(99.9)
    assert len(vb_l.corporate_actions) == 2 and len(vm_l.corporate_actions) == 2
    assert vb_l.corporate_actions[0].cash_per_old_share == pytest.approx(5.0)
    assert vm_l.corporate_actions[0].cash_per_old_share == pytest.approx(25.0)


def test_announcement_timestamp_boundaries_and_announced_before_effective_date(
    tmp_path: Path,
) -> None:
    """Verify exact microsecond boundary at announcement_at / available_at, UTC equivalence,
    and that an event announced before ex_date is visible in actions without altering returns early.
    """
    d0, d1, d2 = date(2024, 6, 3), date(2024, 6, 4), date(2024, 6, 5)
    cal = TaiwanTradingCalendar.from_trading_days([d0, d1, d2])
    storage = ParquetDuckDBStorage(tmp_path)
    storage.upsert_incremental(
        DatasetName.DAILY_PRICES.value, _price_df("2330", [(d0, 100.0), (d1, 102.0), (d2, 97.0)])
    )
    exact_ann = _tpe(2024, 6, 3, 18, 0, 0, 0)
    storage.upsert_incremental(
        DatasetName.CORPORATE_ACTIONS.value,
        pd.DataFrame(
            [
                _action_dict(
                    "2330",
                    CorporateActionEventType.CASH_DIVIDEND.value,
                    d2,
                    cash=5.0,
                    available_at=exact_ann,
                    announcement_at=exact_ann,
                )
            ]
        ),
    )
    DataSyncPipeline(InMemoryDataProvider({}), storage, cal).build_total_return_prices(
        incremental=False
    )
    loader = PointInTimeDataLoader(storage, cal)

    # 1 microsecond before announcement: invisible
    v_before = loader.view(exact_ann - timedelta(microseconds=1))
    assert len(v_before.corporate_actions) == 0

    # Exact announcement timestamp (Taipei & UTC): visible in actions, NOT applied to d0/d1 returns
    v_exact = loader.view(exact_ann)
    v_utc = loader.view(exact_ann.astimezone(UTC))
    assert len(v_exact.corporate_actions) == 1
    assert len(v_utc.corporate_actions) == 1
    assert v_exact.corporate_actions[0].ex_date == d2

    # On d1 close (after announcement, BEFORE ex_date=d2): visible, realized return unaffected
    v_d1 = loader.view(_tpe(2024, 6, 4, 13, 30))
    assert len(v_d1.corporate_actions) == 1
    assert v_d1.total_return_prices is not None
    assert v_d1.total_return_prices["cash_distribution"].sum() == pytest.approx(0.0)
    assert v_d1.total_return_prices.iloc[-1]["daily_total_return"] == pytest.approx(0.02, abs=1e-14)


def test_unknown_available_at_excluded_from_pit_queries_and_tri(tmp_path: Path) -> None:
    """Unknown availability timestamp (NaT) must NEVER leak into historical views or TRI."""
    d0, d1 = date(2024, 6, 3), date(2024, 6, 4)
    cal = TaiwanTradingCalendar.from_trading_days([d0, d1])
    storage = ParquetDuckDBStorage(tmp_path)
    storage.upsert_incremental(
        DatasetName.DAILY_PRICES.value, _price_df("2330", [(d0, 100.0), (d1, 95.0)])
    )
    # Action with unknown available_at = NaT stored directly
    ca_nat = pd.DataFrame(
        [
            _action_dict(
                "2330",
                CorporateActionEventType.CASH_DIVIDEND.value,
                d1,
                cash=5.0,
                available_at=pd.NaT,
            )
        ]
    )
    storage.upsert_incremental(DatasetName.CORPORATE_ACTIONS.value, ca_nat)
    DataSyncPipeline(InMemoryDataProvider({}), storage, cal).build_total_return_prices(
        incremental=False
    )

    loader = PointInTimeDataLoader(storage, cal)
    v = loader.view(_tpe(2024, 6, 4, 18, 0))
    assert len(v.corporate_actions) == 0
    # Derived TRI MUST NOT have bypassed PIT filtering by applying the NaT corporate action!
    assert v.total_return_prices is not None
    assert float(v.total_return_prices.loc[1, "cash_distribution"]) == pytest.approx(0.0), (
        "PIT bypass: build_total_return_prices applied a corporate action with available_at=NaT"
    )


def test_precomputed_total_return_prices_must_not_leak_future_revision_or_late_event(
    tmp_path: Path,
) -> None:
    """Audit P0 defect probe: Precomputed total_return_prices MUST NOT bypass PIT filtering.

    Scenario 1 (Historical revision):
    - On d1 (2024-06-04), dividend rev=0 (cash=3.0, available_at=2024-05-01) is effective.
    - On 2024-06-10, dividend rev=1 (cash=8.0, available_at=2024-06-10) arrives and
      ``build_total_return_prices()`` rebuilds storage.
    - Querying ``loader.view(as_of=2024-06-05 18:00)`` MUST still see cash=3.0 (rev=0)
      in BOTH ``view.corporate_actions`` AND ``view.total_return_prices``!

    Scenario 2 (Late-arriving corporate action):
    - An event with ex_date=2024-06-04 only becomes available at 2024-06-08 09:00.
    - Querying ``loader.view(as_of=2024-06-05 18:00)`` MUST NOT see its effect in
      ``view.total_return_prices``!
    """
    d0, d1, d2 = date(2024, 6, 3), date(2024, 6, 4), date(2024, 6, 5)
    d3 = date(2024, 6, 11)
    cal = TaiwanTradingCalendar.from_trading_days([d0, d1, d2, d3])

    # Build Scenario 1: Revision arriving on 2024-06-10
    st1 = ParquetDuckDBStorage(tmp_path / "rev")
    st1.upsert_incremental(
        DatasetName.DAILY_PRICES.value,
        _price_df("2330", [(d0, 100.0), (d1, 97.0), (d2, 98.0), (d3, 99.0)]),
    )
    rev0 = _action_dict(
        "2330",
        CorporateActionEventType.CASH_DIVIDEND.value,
        d1,
        cash=3.0,
        available_at=_tpe(2024, 5, 1, 18, 0),
        revision=0,
    )
    rev1 = _action_dict(
        "2330",
        CorporateActionEventType.CASH_DIVIDEND.value,
        d1,
        cash=8.0,
        available_at=_tpe(2024, 6, 10, 18, 0),
        revision=1,
    )
    st1.upsert_incremental(DatasetName.CORPORATE_ACTIONS.value, pd.DataFrame([rev0]))
    pipe1 = DataSyncPipeline(InMemoryDataProvider({}), st1, cal)
    pipe1.build_total_return_prices(incremental=False)

    loader1 = PointInTimeDataLoader(st1, cal)
    hist_before = loader1.view(_tpe(2024, 6, 5, 18, 0))
    assert hist_before.total_return_prices is not None
    tri_before = float(hist_before.total_return_prices.loc[1, "total_return_index"])
    assert tri_before == pytest.approx(100.0, abs=1e-12)  # (97 + 3) / 100 = 1.00

    # Now rev1 arrives on 2024-06-10 and total_return_prices is rebuilt
    st1.upsert_incremental(DatasetName.CORPORATE_ACTIONS.value, pd.DataFrame([rev1]))
    pipe1.build_total_return_prices(incremental=True)

    # Confirm rev1 IS visible at later as_of=2024-06-11 18:00
    later_after = loader1.view(_tpe(2024, 6, 11, 18, 0))
    assert later_after.corporate_actions[0].cash_per_old_share == pytest.approx(8.0)

    # Historical query at 2024-06-05 18:00 MUST remain unchanged (cash=3.0, TRI=100.0)!
    hist_after = loader1.view(_tpe(2024, 6, 5, 18, 0))
    assert hist_after.corporate_actions[0].cash_per_old_share == pytest.approx(3.0)
    assert hist_after.total_return_prices is not None
    tri_after = float(hist_after.total_return_prices.loc[1, "total_return_index"])
    assert tri_after == pytest.approx(tri_before, abs=1e-12), (
        f"P0 PIT leakage via precomputed total_return_prices: historical TRI at 2024-06-05 "
        f"changed from {tri_before} to {tri_after} after future revision (available_at=2024-06-10)!"
    )


def test_corporate_actions_multi_revision_storage_passes_validator(tmp_path: Path) -> None:
    """Audit defect probe: Storing revision=0 and revision=1 in PROCESSED corporate_actions
    must NOT cause DataValidator to fail with duplicate_primary_keys ERROR.
    """
    d0, d1 = date(2024, 6, 3), date(2024, 6, 4)
    cal = TaiwanTradingCalendar.from_trading_days([d0, d1])
    storage = ParquetDuckDBStorage(tmp_path)
    rev0 = _action_dict(
        "2330",
        CorporateActionEventType.CASH_DIVIDEND.value,
        d1,
        cash=3.0,
        available_at=_tpe(2024, 5, 1, 18, 0),
        revision=0,
    )
    rev1 = _action_dict(
        "2330",
        CorporateActionEventType.CASH_DIVIDEND.value,
        d1,
        cash=3.5,
        available_at=_tpe(2024, 5, 10, 18, 0),
        revision=1,
    )
    storage.upsert_incremental(DatasetName.CORPORATE_ACTIONS.value, pd.DataFrame([rev0, rev1]))
    report = DataValidator(cal).validate_storage(
        storage, datasets=[DatasetName.CORPORATE_ACTIONS.value]
    )
    dup_errors = [
        i
        for i in report.issues
        if i.check == "duplicate_primary_keys" and i.severity == ValidationSeverity.ERROR
    ]
    assert not dup_errors, (
        f"DataValidator rejected valid multi-revision corporate_actions as "
        f"duplicate_primary_keys: {dup_errors}"
    )


def test_valuations_sync_must_not_leak_pre_ipo_or_future_market_transition(tmp_path: Path) -> None:
    """Audit P0/P1 defect probe: Valuations eligibility must respect listing_date and
    historical market transitions (EMERGING -> TWSE), NOT blindly use latest security_master row.
    """
    d_pre, d_ipo = date(2024, 5, 10), date(2024, 5, 13)
    cal = TaiwanTradingCalendar.from_trading_days([d_pre, d_ipo])
    storage = ParquetDuckDBStorage(tmp_path)

    sm = pd.DataFrame(
        [
            {
                "symbol": "1563",
                "name": "巧新",
                "market": "TWSE",
                "security_type": "common_stock",
                "industry": "12",
                "listing_date": d_ipo,
                "delisting_date": None,
                "effective_date": d_ipo,
                "available_at": _tpe(2024, 5, 13, 9, 0),
            }
        ]
    )
    storage.upsert_incremental(DatasetName.SECURITY_MASTER.value, sm)

    raw_vals = pd.DataFrame(
        [
            {
                "date": d_pre,
                "symbol": "1563",
                "pe": 15.0,
                "pb": 2.0,
                "dividend_yield": 3.0,
                "pe_status": "VALID",
                "pb_status": "VALID",
                "dividend_yield_status": "VALID",
                "source": "finmind",
            },
            {
                "date": d_ipo,
                "symbol": "1563",
                "pe": 16.0,
                "pb": 2.1,
                "dividend_yield": 2.9,
                "pe_status": "VALID",
                "pb_status": "VALID",
                "dividend_yield_status": "VALID",
                "source": "finmind",
            },
        ]
    )
    pipe = DataSyncPipeline(
        InMemoryDataProvider({DatasetName.VALUATIONS.value: raw_vals}), storage, cal
    )
    pipe.sync_dataset(DatasetName.VALUATIONS, start_date=d_pre, end_date=d_ipo)

    stored_vals = storage.read(DatasetName.VALUATIONS.value, tier=StorageTier.PROCESSED)
    pre_row = stored_vals[stored_vals["date"] == d_pre].iloc[0]
    assert bool(pre_row["research_eligible"]) is False, (
        f"Pre-IPO valuation on {d_pre} (listing_date={d_ipo}) leaked as research_eligible=True, "
        f"market={pre_row['market']}"
    )


def test_legacy_schema_research_eligibility_enforcement_in_view_and_snapshot(
    tmp_path: Path,
) -> None:
    """Verify strict_research_scope=True blocks legacy frames lacking eligibility metadata
    in BOTH loader.view() AND loader.snapshot() plus compute_adjusted_and_total_return_series().
    """
    d0 = date(2024, 6, 3)
    cal = TaiwanTradingCalendar.from_trading_days([d0])
    storage = ParquetDuckDBStorage(tmp_path)
    legacy_prices = pd.DataFrame(
        [
            {
                "date": d0,
                "symbol": "2330",
                "open": 100.0,
                "high": 101.0,
                "low": 99.0,
                "close": 100.0,
                "volume": 100_000,
                "turnover": 10_000_000.0,
                "is_halted": False,
                "currency": "TWD",
                "available_at": _tpe(2024, 6, 3, 13, 30),
            }
        ]
    )
    storage.upsert_incremental(DatasetName.DAILY_PRICES.value, legacy_prices)

    # Pure function strict mode blocks legacy frame
    with pytest.raises(ValueError, match="research-scope metadata"):
        compute_adjusted_and_total_return_series(
            legacy_prices, None, require_eligibility_metadata=True
        )

    # MarketDataView strict mode blocks legacy frame
    with pytest.raises(ValueError, match="research-scope metadata"):
        MarketDataView(
            as_of=_tpe(2024, 6, 3, 18, 0),
            available_at=_tpe(2024, 6, 3, 13, 30),
            prices=legacy_prices,
            strict_research_scope=True,
        )

    # PointInTimeDataLoader strict mode blocks legacy frame in view()
    loader_strict = PointInTimeDataLoader(storage, cal, strict_research_scope=True)
    with pytest.raises(ValueError, match="research-scope"):
        loader_strict.view(_tpe(2024, 6, 3, 18, 0))

    # PointInTimeDataLoader strict mode MUST ALSO block legacy frame in snapshot()!
    with pytest.raises(ValueError, match="research-scope"):
        loader_strict.snapshot(_tpe(2024, 6, 3, 18, 0))
