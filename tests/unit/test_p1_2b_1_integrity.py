"""Independent Phase 1.2B.1 regression test suite.

Covers all Section 9 requirements using hand-calculated independent expected values
(never calling production calculation helpers to construct reference expectations):
- Coverage state machine: NOT_FETCHED, COMPLETE (with zero events vs non-authoritative),
  PARTIAL (capability gaps & date interval gaps), FAILED, UNKNOWN (legacy), overlapping intervals
- Derived readiness gating (total_return_prices never marks unverified coverage as VALID)
- Point-in-time derived data: future mutation, historical event revision, late-arriving events,
  unknown available_at (NaT), and derived PIT cache invalidation
- Shared historical market membership: EMERGING -> TWSE and TPEX -> TWSE transitions on both
  daily_prices and valuations, pre-listing and post-delisting valuation isolation
- Strict research scope enforcement on view() + snapshot() + MarketSnapshot, explicit non-strict
  mode, legacy schema bypass prevention, and explicit reclassification migration
- Unified physical primary keys (event_id, revision, source) and cross-provider deduplication
- Incremental invalidation: historical price corrections, earlier out-of-order arrivals, missing
  historical interval backfills, same-revision content/provider changes, and broken-state
  persistence across halts
"""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from twquant.data.adjustments import (
    PriceAdjustmentStatus,
    compute_adjusted_and_total_return_series,
    compute_incremental_adjusted_and_total_return,
)
from twquant.data.calendar import TaiwanTradingCalendar
from twquant.data.corporate_actions import (
    CorporateActionEventType,
    CorporateActionValidationStatus,
    ValuationMetricStatus,
    compute_event_id,
    deduplicate_corporate_actions,
)
from twquant.data.coverage import (
    FULL_CORPORATE_ACTION_CAPABILITIES,
    CoverageRecord,
    CoverageStatus,
    compute_missing_intervals,
    evaluate_symbol_coverage,
    merge_date_intervals,
)
from twquant.data.loader import PointInTimeDataLoader
from twquant.data.market_membership import (
    classify_valuations_eligibility,
    resolve_historical_market_membership,
)
from twquant.data.providers import InMemoryDataProvider
from twquant.data.schemas import DatasetName, StorageTier
from twquant.data.storage import ParquetDuckDBStorage
from twquant.data.sync import (
    DataSyncPipeline,
    classify_daily_prices_eligibility,
    reclassify_dataset_market_eligibility,
)
from twquant.data.validator import DataValidator, ValidationSeverity
from twquant.domain import TAIPEI_TZ, Currency, MarketSnapshot


def _tpe(y: int, m: int, d: int, hh: int = 13, mm: int = 30, ss: int = 0) -> datetime:
    return datetime(y, m, d, hh, mm, ss, tzinfo=TAIPEI_TZ)


def _prices_df(
    symbol: str,
    rows: list[tuple[date, float]],
    *,
    market: str | None = "TWSE",
    research_eligible: bool | None = True,
) -> pd.DataFrame:
    records: list[dict[str, Any]] = []
    for d, close in rows:
        is_nan = pd.isna(close)
        rec: dict[str, Any] = {
            "date": d,
            "symbol": symbol,
            "open": float("nan") if is_nan else float(close),
            "high": float("nan") if is_nan else float(close),
            "low": float("nan") if is_nan else float(close),
            "close": float("nan") if is_nan else float(close),
            "volume": 0 if is_nan else 100_000,
            "turnover": 0.0 if is_nan else float(close) * 100_000.0,
            "is_halted": bool(is_nan),
            "trading_status": "NO_TRADE" if is_nan else "TRADING",
            "currency": Currency.TWD.value,
            "available_at": _tpe(d.year, d.month, d.day, 13, 30),
        }
        if market is not None:
            rec["market"] = market
        if research_eligible is not None:
            rec["research_eligible"] = research_eligible
        records.append(rec)
    return pd.DataFrame(records)


def _action_row(
    symbol: str,
    event_type: str,
    ex_date: date,
    *,
    cash: float | None = 0.0,
    ratio: float | None = 1.0,
    available_at: datetime | Any,
    announcement_at: datetime | Any = pd.NaT,
    revision: int = 0,
    source: str = "finmind",
    validation_status: str = CorporateActionValidationStatus.VERIFIED.value,
) -> dict[str, Any]:
    return {
        "event_id": compute_event_id(symbol, event_type, ex_date),
        "symbol": symbol,
        "event_type": event_type,
        "action_type": event_type,
        "announcement_at": announcement_at,
        "available_at": available_at,
        "effective_date": ex_date,
        "ex_date": ex_date,
        "payment_date": None,
        "cash_per_old_share": cash,
        "shares_after_per_old_share": ratio,
        "cash_per_share": cash,
        "share_ratio": ratio,
        "currency": Currency.TWD.value,
        "source": source,
        "source_event_id": f"{symbol}:{ex_date.isoformat()}:{event_type}:{source}:r{revision}",
        "revision": revision,
        "validation_status": validation_status,
        "notes": None,
    }


def _valuation_df(
    symbol: str,
    rows: list[tuple[date, float, float, float]],
    *,
    market: str | None = None,
    research_eligible: bool | None = None,
) -> pd.DataFrame:
    records: list[dict[str, Any]] = []
    for d, pe, pb, dy in rows:
        rec: dict[str, Any] = {
            "date": d,
            "symbol": symbol,
            "pe": pe,
            "pb": pb,
            "dividend_yield": dy,
            "pe_status": ValuationMetricStatus.VALID.value,
            "pb_status": ValuationMetricStatus.VALID.value,
            "dividend_yield_status": ValuationMetricStatus.VALID.value,
            "source": "finmind",
            "available_at": _tpe(d.year, d.month, d.day, 13, 30),
        }
        if market is not None:
            rec["market"] = market
        if research_eligible is not None:
            rec["research_eligible"] = research_eligible
        records.append(rec)
    return pd.DataFrame(records)


def _cov_record(
    symbol: str | None,
    start: date,
    end: date,
    *,
    status: CoverageStatus = CoverageStatus.COMPLETE,
    capabilities: tuple[str, ...] = FULL_CORPORATE_ACTION_CAPABILITIES,
    row_count: int = 0,
    is_empty_authoritative: bool = True,
    provider: str = "finmind",
    dataset: str = DatasetName.CORPORATE_ACTIONS.value,
) -> CoverageRecord:
    return CoverageRecord(
        dataset=dataset,
        symbol=symbol,
        start_date=start,
        end_date=end,
        provider=provider,
        capabilities=capabilities,
        status=status,
        retrieved_at=_tpe(2024, 12, 31, 18, 0),
        data_version="v0001",
        row_count=row_count,
        is_empty_authoritative=is_empty_authoritative,
    )


# =============================================================================
# 1. Coverage State Machine & Derived Readiness Gating (AUDIT-1.2B-001)
# =============================================================================


def test_coverage_missing_symbol_blocks_total_return_as_unverified() -> None:
    """Missing corporate_actions coverage (NOT_FETCHED) must NEVER mark returns VALID."""
    d0, d1, d2 = date(2024, 7, 1), date(2024, 7, 2), date(2024, 7, 3)
    prices = _prices_df("2317", [(d0, 216.0), (d1, 204.5), (d2, 203.0)])
    # Only symbol 2330 was fetched; 2317 was never fetched
    records = [_cov_record("2330", date(2024, 1, 1), date(2024, 12, 31), row_count=4)]
    assessment = evaluate_symbol_coverage(
        records,
        dataset=DatasetName.CORPORATE_ACTIONS.value,
        symbol="2317",
        required_start=d0,
        required_end=d2,
        required_capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
    )
    assert assessment.status == CoverageStatus.NOT_FETCHED
    assert not assessment.is_complete

    derived = compute_adjusted_and_total_return_series(
        prices,
        pd.DataFrame(),
        coverage_assessments={"2317": assessment},
    )
    assert (
        derived["adjustment_status"] == PriceAdjustmentStatus.UNVERIFIED_CORPORATE_ACTIONS.value
    ).all()
    assert not derived["is_adjustment_valid"].any()
    assert derived["daily_total_return"].isna().all()
    assert derived["total_return_index"].isna().all()


def test_coverage_complete_with_zero_events_vs_non_authoritative_empty() -> None:
    """Authoritative empty fetch yields COMPLETE/VALID; non-authoritative empty yields UNKNOWN."""
    d0, d1 = date(2024, 6, 3), date(2024, 6, 4)
    prices = _prices_df("9901", [(d0, 100.0), (d1, 105.0)])

    auth_empty = [
        _cov_record("9901", d0, d1, row_count=0, is_empty_authoritative=True),
    ]
    ass_ok = evaluate_symbol_coverage(
        auth_empty,
        dataset=DatasetName.CORPORATE_ACTIONS.value,
        symbol="9901",
        required_start=d0,
        required_end=d1,
        required_capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
    )
    assert ass_ok.status == CoverageStatus.COMPLETE
    assert ass_ok.is_complete

    tr_ok = compute_adjusted_and_total_return_series(
        prices, pd.DataFrame(), coverage_assessments={"9901": ass_ok}
    )
    assert tr_ok["is_adjustment_valid"].all()
    # Independent hand calculation: 105 / 100 - 1 = 0.05, TRI = 100 -> 105
    assert float(tr_ok.loc[1, "daily_total_return"]) == pytest.approx(0.05, abs=1e-12)
    assert float(tr_ok.loc[1, "total_return_index"]) == pytest.approx(105.0, abs=1e-12)

    non_auth_empty = [
        _cov_record("9901", d0, d1, row_count=0, is_empty_authoritative=False),
    ]
    ass_unk = evaluate_symbol_coverage(
        non_auth_empty,
        dataset=DatasetName.CORPORATE_ACTIONS.value,
        symbol="9901",
        required_start=d0,
        required_end=d1,
        required_capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
    )
    assert ass_unk.status == CoverageStatus.UNKNOWN
    assert not ass_unk.is_complete

    tr_unk = compute_adjusted_and_total_return_series(
        prices, pd.DataFrame(), coverage_assessments={"9901": ass_unk}
    )
    assert not tr_unk["is_adjustment_valid"].any()
    assert (
        tr_unk["adjustment_status"] == PriceAdjustmentStatus.UNVERIFIED_CORPORATE_ACTIONS.value
    ).all()


def test_coverage_partial_event_type_capabilities_not_marked_complete() -> None:
    """Syncing only CASH_DIVIDEND must yield PARTIAL with missing capabilities, never COMPLETE."""
    d0, d1 = date(2024, 6, 3), date(2024, 6, 4)
    prices = _prices_df("2330", [(d0, 100.0), (d1, 102.0)])
    partial_cap_records = [
        _cov_record(
            "2330",
            d0,
            d1,
            capabilities=("CASH_DIVIDEND",),
            row_count=1,
            is_empty_authoritative=True,
        )
    ]
    assessment = evaluate_symbol_coverage(
        partial_cap_records,
        dataset=DatasetName.CORPORATE_ACTIONS.value,
        symbol="2330",
        required_start=d0,
        required_end=d1,
        required_capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
    )
    assert assessment.status == CoverageStatus.PARTIAL
    assert "STOCK_SPLIT" in assessment.missing_capabilities
    assert "RIGHTS_ISSUE" in assessment.missing_capabilities
    assert "CAPITAL_REDUCTION" in assessment.missing_capabilities

    derived = compute_adjusted_and_total_return_series(
        prices, pd.DataFrame(), coverage_assessments={"2330": assessment}
    )
    assert not derived["is_adjustment_valid"].any()
    assert (
        derived["adjustment_status"] == PriceAdjustmentStatus.UNVERIFIED_CORPORATE_ACTIONS.value
    ).all()


def test_coverage_overlapping_intervals_missing_gaps_failed_and_legacy_unknown() -> None:
    """Verify interval merging, middle-gap detection, FAILED override, and legacy UNKNOWN."""
    # Overlapping & adjacent intervals merge cleanly into full coverage
    merged = merge_date_intervals(
        [
            (date(2024, 1, 1), date(2024, 4, 15)),
            (date(2024, 4, 1), date(2024, 6, 30)),
            (date(2024, 7, 1), date(2024, 12, 31)),
        ]
    )
    assert merged == ((date(2024, 1, 1), date(2024, 12, 31)),)
    assert compute_missing_intervals(date(2024, 1, 1), date(2024, 12, 31), merged) == ()

    # Missing gap [2024-06-05..2024-06-06] -> PARTIAL + marks gap & later rows invalid
    records_gap = [
        _cov_record("2330", date(2024, 6, 3), date(2024, 6, 4), row_count=0),
        _cov_record("2330", date(2024, 6, 7), date(2024, 6, 10), row_count=0),
    ]
    ass_gap = evaluate_symbol_coverage(
        records_gap,
        dataset=DatasetName.CORPORATE_ACTIONS.value,
        symbol="2330",
        required_start=date(2024, 6, 3),
        required_end=date(2024, 6, 10),
        required_capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
    )
    assert ass_gap.status == CoverageStatus.PARTIAL
    assert ass_gap.missing_intervals == ((date(2024, 6, 5), date(2024, 6, 6)),)

    prices = _prices_df(
        "2330",
        [
            (date(2024, 6, 3), 100.0),
            (date(2024, 6, 4), 102.0),
            (date(2024, 6, 5), 104.0),
            (date(2024, 6, 7), 106.0),
        ],
    )
    derived = compute_adjusted_and_total_return_series(
        prices, pd.DataFrame(), coverage_assessments={"2330": ass_gap}
    )
    # Days 0..1 covered -> VALID (0.02); Day 2 uncovered -> UNVERIFIED; Day 3 stays broken
    assert bool(derived.loc[0, "is_adjustment_valid"]) is True
    assert bool(derived.loc[1, "is_adjustment_valid"]) is True
    assert float(derived.loc[1, "daily_total_return"]) == pytest.approx(0.02, abs=1e-12)
    assert (
        derived.loc[2, "adjustment_status"]
        == PriceAdjustmentStatus.UNVERIFIED_CORPORATE_ACTIONS.value
    )
    assert bool(derived.loc[2, "is_adjustment_valid"]) is False
    assert (
        derived.loc[3, "adjustment_status"]
        == PriceAdjustmentStatus.UNVERIFIED_CORPORATE_ACTIONS.value
    )
    assert bool(derived.loc[3, "is_adjustment_valid"]) is False

    # Failed fetch over required window -> FAILED
    records_failed = [
        _cov_record(
            "2330",
            date(2024, 6, 3),
            date(2024, 6, 10),
            status=CoverageStatus.FAILED,
            row_count=0,
            is_empty_authoritative=False,
        ),
    ]
    ass_fail = evaluate_symbol_coverage(
        records_failed,
        dataset=DatasetName.CORPORATE_ACTIONS.value,
        symbol="2330",
        required_start=date(2024, 6, 3),
        required_end=date(2024, 6, 10),
        required_capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
    )
    assert ass_fail.status == CoverageStatus.FAILED

    # Legacy dataset (records=None) with existing rows -> UNKNOWN (never fabricated as COMPLETE)
    ass_legacy = evaluate_symbol_coverage(
        None,
        dataset=DatasetName.CORPORATE_ACTIONS.value,
        symbol="2330",
        required_start=date(2024, 6, 3),
        required_end=date(2024, 6, 10),
        required_capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
        has_legacy_rows_without_metadata=True,
    )
    assert ass_legacy.status == CoverageStatus.UNKNOWN
    assert not ass_legacy.is_complete


def test_validator_readiness_separates_raw_price_from_unverified_total_return(
    tmp_path: Path,
) -> None:
    """Valid raw prices must not imply valid total returns when CA coverage is missing."""
    days = [date(2024, 7, 1), date(2024, 7, 2), date(2024, 7, 3)]
    cal = TaiwanTradingCalendar.from_trading_days(days)
    storage = ParquetDuckDBStorage(tmp_path)

    prices = _prices_df("2317", [(days[0], 216.0), (days[1], 204.5), (days[2], 203.0)])
    storage.write(DatasetName.DAILY_PRICES.value, prices, tier=StorageTier.PROCESSED)
    # Write a legacy/corrupted total_return_prices table claiming 2317 is VALID without CA coverage
    tr_bad = compute_adjusted_and_total_return_series(prices, pd.DataFrame())
    storage.write(
        DatasetName.TOTAL_RETURN_PRICES.value,
        tr_bad,
        tier=StorageTier.PROCESSED,
        metadata={"source": "twquant_adjustments"},
    )
    # Record corporate_actions coverage ONLY for 2330 (not 2317)
    storage.append_coverage(
        DatasetName.CORPORATE_ACTIONS.value,
        [_cov_record("2330", days[0], days[-1], row_count=0)],
        tier=StorageTier.PROCESSED,
    )

    report = DataValidator(calendar=cal).validate_storage(storage)
    assert report.raw_price_ready is True
    assert report.total_return_ready is False
    assert report.adjusted_price_ready is False
    assert any(
        i.dataset == DatasetName.TOTAL_RETURN_PRICES.value
        and i.check == "unverified_corporate_actions_coverage"
        and i.severity == ValidationSeverity.ERROR
        for i in report.issues
    )


# =============================================================================
# 2. Point-in-Time Derived Data & Cache Invalidation (AUDIT-1.2B-002)
# =============================================================================


def test_pit_future_mutation_revision_late_event_nat_and_cache_invalidation(
    tmp_path: Path,
) -> None:
    """Verify PIT total returns against future mutations, revisions, late events, NaT, and cache."""
    days = [date(2024, 6, 3), date(2024, 6, 4), date(2024, 6, 5), date(2024, 6, 6)]
    cal = TaiwanTradingCalendar.from_trading_days(days)
    storage = ParquetDuckDBStorage(tmp_path)

    # Prices: d0=100, d1=95 (ex-date), d2=96, d3=90 (later ex-date)
    prices = _prices_df(
        "2330", [(days[0], 100.0), (days[1], 95.0), (days[2], 96.0), (days[3], 90.0)]
    )
    # Initial revision=0 cash=5.0 available at d0 16:00; revision=1 cash=7.0 available at d2 16:00
    ca_initial = pd.DataFrame(
        [
            _action_row(
                "2330",
                CorporateActionEventType.CASH_DIVIDEND.value,
                days[1],
                cash=5.0,
                available_at=_tpe(2024, 6, 3, 16, 0),
                revision=0,
            ),
            _action_row(
                "2330",
                CorporateActionEventType.CASH_DIVIDEND.value,
                days[1],
                cash=7.0,
                available_at=_tpe(2024, 6, 5, 16, 0),
                revision=1,
            ),
        ]
    )
    provider = InMemoryDataProvider(
        datasets={
            DatasetName.DAILY_PRICES.value: prices,
            DatasetName.CORPORATE_ACTIONS.value: ca_initial,
        },
        provider_name="finmind",
    )
    pipe = DataSyncPipeline(provider, storage, cal)
    pipe.sync_dataset(
        DatasetName.DAILY_PRICES, start_date=days[0], end_date=days[-1], symbols=["2330"]
    )
    pipe.sync_dataset(
        DatasetName.CORPORATE_ACTIONS, start_date=days[0], end_date=days[-1], symbols=["2330"]
    )
    # Also store a row with truly unknown available_at=NaT directly (must NEVER be applied)
    storage.upsert_incremental(
        DatasetName.CORPORATE_ACTIONS.value,
        pd.DataFrame(
            [
                _action_row(
                    "2330",
                    CorporateActionEventType.CASH_DIVIDEND.value,
                    days[2],
                    cash=50.0,
                    available_at=pd.NaT,
                    revision=0,
                )
            ]
        ),
        tier=StorageTier.PROCESSED,
    )
    pipe.build_total_return_prices(incremental=False, require_coverage=True)

    loader = PointInTimeDataLoader(storage, cal, is_synthetic=True, strict_research_scope=True)

    # Query 1: as_of d1 13:30 (before rev=1 at d2 16:00) -> MUST use rev=0 (cash=5.0)
    # Independent hand calc: (95 + 5) / 100 - 1 = 0.00, TRI = 100.0
    v_before_rev = loader.view(_tpe(2024, 6, 4, 13, 30))
    assert v_before_rev.total_return_prices is not None
    r_d1_before = v_before_rev.total_return_prices.loc[
        v_before_rev.total_return_prices["date"] == days[1]
    ].iloc[0]
    assert float(r_d1_before["cash_distribution"]) == pytest.approx(5.0, abs=1e-12)
    assert float(r_d1_before["daily_total_return"]) == pytest.approx(0.0, abs=1e-12)
    assert float(r_d1_before["total_return_index"]) == pytest.approx(100.0, abs=1e-12)

    # Query 2: as_of d2 17:00 (after rev=1 at d2 16:00) -> MUST use rev=1 (cash=7.0)
    # AND NaT event on d2 (cash=50.0) MUST NOT be applied!
    # Independent hand calc:
    #   d1: (95 + 7) / 100 = 1.02 -> daily_return = 0.02, TRI = 102.0
    #   d2: 96 / 95 -> daily_return = 1/95, TRI = 102.0 * (96/95) = 103.07368421052632
    v_after_rev = loader.view(_tpe(2024, 6, 5, 17, 0))
    assert v_after_rev.total_return_prices is not None
    r_d1_after = v_after_rev.total_return_prices.loc[
        v_after_rev.total_return_prices["date"] == days[1]
    ].iloc[0]
    r_d2_after = v_after_rev.total_return_prices.loc[
        v_after_rev.total_return_prices["date"] == days[2]
    ].iloc[0]
    assert float(r_d1_after["cash_distribution"]) == pytest.approx(7.0, abs=1e-12)
    assert float(r_d1_after["daily_total_return"]) == pytest.approx(0.02, abs=1e-12)
    assert float(r_d2_after["cash_distribution"]) == pytest.approx(0.0, abs=1e-12)
    assert float(r_d2_after["total_return_index"]) == pytest.approx(102.0 * 96.0 / 95.0, rel=1e-12)

    # Query 3: Late-arriving event mutation on d3 (ex_date=d3, available_at=d3 18:00)
    # Insert into storage on the same loader instance to test both late PIT and cache invalidation
    v_d3_before_mutation = loader.view(_tpe(2024, 6, 6, 13, 30))
    assert v_d3_before_mutation.total_return_prices is not None
    tri_d3_before = float(
        v_d3_before_mutation.total_return_prices.loc[
            v_d3_before_mutation.total_return_prices["date"] == days[3], "total_return_index"
        ].iloc[0]
    )
    # Without d3 dividend: 90/96 * (102 * 96/95) = 102 * 90 / 95 = 96.63157894736842
    assert tri_d3_before == pytest.approx(102.0 * 90.0 / 95.0, rel=1e-12)

    late_event = pd.DataFrame(
        [
            _action_row(
                "2330",
                CorporateActionEventType.CASH_DIVIDEND.value,
                days[3],
                cash=6.0,
                available_at=_tpe(2024, 6, 6, 18, 0),
                revision=0,
            )
        ]
    )
    storage.upsert_incremental(
        DatasetName.CORPORATE_ACTIONS.value, late_event, tier=StorageTier.PROCESSED
    )

    # Same loader instance at d3 13:30 (BEFORE late event available_at=18:00) -> STILL unchanged!
    v_d3_still_before = loader.view(_tpe(2024, 6, 6, 13, 30))
    assert v_d3_still_before.total_return_prices is not None
    assert float(
        v_d3_still_before.total_return_prices.loc[
            v_d3_still_before.total_return_prices["date"] == days[3], "total_return_index"
        ].iloc[0]
    ) == pytest.approx(tri_d3_before, rel=1e-12)

    # Same loader at d3 18:00 (after late available_at) -> cache invalidated, cash=6.0 applied
    # Independent hand calc: d3 gross = (90 + 6)/96 = 1.0 -> TRI stays 102 * 96 / 95!
    v_d3_after_late = loader.view(_tpe(2024, 6, 6, 18, 0))
    assert v_d3_after_late.total_return_prices is not None
    r_d3_late = v_d3_after_late.total_return_prices.loc[
        v_d3_after_late.total_return_prices["date"] == days[3]
    ].iloc[0]
    assert float(r_d3_late["cash_distribution"]) == pytest.approx(6.0, abs=1e-12)
    assert float(r_d3_late["daily_total_return"]) == pytest.approx(0.0, abs=1e-12)
    assert float(r_d3_late["total_return_index"]) == pytest.approx(102.0 * 96.0 / 95.0, rel=1e-12)


def test_deduplicate_corporate_actions_always_drops_nat_available_at() -> None:
    """Unknown available_at (NaT) must NEVER become silently available even when as_of=None."""
    ca = pd.DataFrame(
        [
            _action_row(
                "2330",
                CorporateActionEventType.CASH_DIVIDEND.value,
                date(2024, 6, 13),
                cash=3.5,
                available_at=pd.NaT,
            ),
            _action_row(
                "2330",
                CorporateActionEventType.CASH_DIVIDEND.value,
                date(2024, 9, 12),
                cash=4.0,
                available_at=_tpe(2024, 8, 13, 18, 0),
            ),
        ]
    )
    deduped = deduplicate_corporate_actions(ca, as_of=None)
    assert len(deduped) == 1
    assert deduped.iloc[0]["ex_date"] == date(2024, 9, 12)


# =============================================================================
# 3. Shared Historical Market Membership & Valuations Isolation (AUDIT-1.2B-003)
# =============================================================================


def test_shared_historical_market_transitions_and_pre_post_listing_valuation_isolation(
    tmp_path: Path,
) -> None:
    """Verify EMERGING->TWSE, TPEX->TWSE, pre-IPO, and post-delisting on prices and valuations."""
    sm = pd.DataFrame(
        [
            # Stock 1563: EMERGING [2024-01-01..2024-05-13), then TWSE [2024-05-13..)
            {
                "symbol": "1563",
                "name": "巧新",
                "security_type": "COMMON_STOCK",
                "market": "EMERGING",
                "industry": "Auto",
                "listing_date": date(2024, 1, 1),
                "delisting_date": date(2024, 5, 13),
                "effective_from": date(2024, 1, 1),
                "effective_to": date(2024, 5, 13),
                "available_at": _tpe(2024, 1, 1, 9, 0),
            },
            {
                "symbol": "1563",
                "name": "巧新",
                "security_type": "COMMON_STOCK",
                "market": "TWSE",
                "industry": "Auto",
                "listing_date": date(2024, 5, 13),
                "delisting_date": None,
                "effective_from": date(2024, 5, 13),
                "effective_to": None,
                "available_at": _tpe(2024, 5, 13, 9, 0),
            },
            # Stock 6789: TPEX [2024-01-01..2024-07-01), then TWSE [2024-07-01..2024-09-01)
            {
                "symbol": "6789",
                "name": "轉上市範例",
                "security_type": "COMMON_STOCK",
                "market": "TPEX",
                "industry": "Tech",
                "listing_date": date(2024, 1, 1),
                "delisting_date": date(2024, 7, 1),
                "effective_from": date(2024, 1, 1),
                "effective_to": date(2024, 7, 1),
                "available_at": _tpe(2024, 1, 1, 9, 0),
            },
            {
                "symbol": "6789",
                "name": "轉上市範例",
                "security_type": "COMMON_STOCK",
                "market": "TWSE",
                "industry": "Tech",
                "listing_date": date(2024, 7, 1),
                "delisting_date": date(2024, 9, 1),
                "effective_from": date(2024, 7, 1),
                "effective_to": date(2024, 9, 1),
                "available_at": _tpe(2024, 7, 1, 9, 0),
            },
            # Stock 7777: TWSE listing 2024-06-01 only (no prior EMERGING record)
            {
                "symbol": "7777",
                "name": "新上市",
                "security_type": "COMMON_STOCK",
                "market": "TWSE",
                "industry": "Tech",
                "listing_date": date(2024, 6, 1),
                "delisting_date": None,
                "effective_from": date(2024, 6, 1),
                "effective_to": None,
                "available_at": _tpe(2024, 6, 1, 9, 0),
            },
        ]
    )

    test_dates = [
        ("1563", date(2024, 4, 10)),  # EMERGING (ineligible)
        ("1563", date(2024, 5, 13)),  # TWSE (eligible)
        ("6789", date(2024, 6, 28)),  # TPEX (eligible)
        ("6789", date(2024, 7, 1)),  # TWSE (eligible)
        ("6789", date(2024, 9, 2)),  # Post-delisting (ineligible)
        ("7777", date(2024, 5, 20)),  # Pre-IPO with no prior record -> UNKNOWN (ineligible)
        ("7777", date(2024, 6, 3)),  # TWSE (eligible)
    ]

    prices_in = pd.concat(
        [
            _prices_df(sym, [(d, 50.0)], market=None, research_eligible=None)
            for sym, d in test_dates
        ],
        ignore_index=True,
    )
    vals_in = pd.concat(
        [_valuation_df(sym, [(d, 15.0, 2.0, 3.0)]) for sym, d in test_dates],
        ignore_index=True,
    )

    p_cls = classify_daily_prices_eligibility(prices_in, sm)
    v_cls = classify_valuations_eligibility(vals_in, sm)
    direct_cls = resolve_historical_market_membership(vals_in, sm)

    # daily_prices and valuations MUST agree on market, research_eligible, exclusion_reason
    for i, (sym, d) in enumerate(test_dates):
        assert p_cls.loc[i, "market"] == v_cls.loc[i, "market"] == direct_cls.loc[i, "market"], (
            f"Mismatch on {sym} {d}"
        )
        assert (
            bool(p_cls.loc[i, "research_eligible"])
            == bool(v_cls.loc[i, "research_eligible"])
            == bool(direct_cls.loc[i, "research_eligible"])
        )

    assert p_cls.loc[0, "market"] == "EMERGING" and not bool(p_cls.loc[0, "research_eligible"])
    assert p_cls.loc[1, "market"] == "TWSE" and bool(p_cls.loc[1, "research_eligible"])
    assert p_cls.loc[2, "market"] == "TPEX" and bool(p_cls.loc[2, "research_eligible"])
    assert p_cls.loc[3, "market"] == "TWSE" and bool(p_cls.loc[3, "research_eligible"])
    assert not bool(p_cls.loc[4, "research_eligible"])
    assert p_cls.loc[4, "exclusion_reason"] == "post_delisting_observation"
    assert p_cls.loc[5, "market"] == "UNKNOWN" and not bool(p_cls.loc[5, "research_eligible"])
    assert p_cls.loc[5, "exclusion_reason"] == "pre_listing_unverified_market"
    assert p_cls.loc[6, "market"] == "TWSE" and bool(p_cls.loc[6, "research_eligible"])

    # DataValidator MUST catch pre-IPO or post-delisting valuations marked eligible
    leaked_vals = v_cls.copy()
    leaked_vals.loc[4, "research_eligible"] = True
    leaked_vals.loc[5, "research_eligible"] = True
    leaked_vals.loc[5, "market"] = "TWSE"

    val_issues, _val_cov = DataValidator().validate_dataframe(
        DatasetName.VALUATIONS,
        leaked_vals,
        security_master=sm,
    )
    checks = {i.check for i in val_issues if i.severity == ValidationSeverity.ERROR}
    assert "valuation_pre_ipo_eligible_leak" in checks
    assert "valuation_post_delisting_eligible_leak" in checks


# =============================================================================
# 4. Strict Research Scope & Legacy Migration (AUDIT-1.2B-008)
# =============================================================================


def test_strict_snapshot_scope_non_strict_mode_and_reclassification_migration(
    tmp_path: Path,
) -> None:
    """Verify strict scope in view/snapshot/MarketSnapshot, non-strict mode, and migration."""
    d0, d1 = date(2024, 6, 3), date(2024, 6, 4)
    cal = TaiwanTradingCalendar.from_trading_days([d0, d1])
    storage = ParquetDuckDBStorage(tmp_path)

    # Direct MarketSnapshot strict enforcement
    legacy_prices = _prices_df(
        "2330", [(d0, 100.0)], market=None, research_eligible=None
    ).set_index("symbol")
    with pytest.raises(ValueError, match="research_eligible"):
        MarketSnapshot(
            trading_date=d0,
            as_of=_tpe(2024, 6, 3, 13, 30),
            available_at=_tpe(2024, 6, 3, 13, 30),
            bars=legacy_prices,
            strict_research_scope=True,
        )
    # Explicit non-strict MarketSnapshot allows legacy metadata-less DataFrame
    snap_non_strict = MarketSnapshot(
        trading_date=d0,
        as_of=_tpe(2024, 6, 3, 13, 30),
        available_at=_tpe(2024, 6, 3, 13, 30),
        bars=legacy_prices,
        strict_research_scope=False,
    )
    assert len(snap_non_strict.bars) == 1

    # Out-of-scope market rejected in MarketSnapshot even when research_eligible=True
    emg_prices = _prices_df(
        "1563", [(d0, 50.0)], market="EMERGING", research_eligible=True
    ).set_index("symbol")
    with pytest.raises(ValueError, match="out-of-scope"):
        MarketSnapshot(
            trading_date=d0,
            as_of=_tpe(2024, 6, 3, 13, 30),
            available_at=_tpe(2024, 6, 3, 13, 30),
            bars=emg_prices,
            strict_research_scope=True,
        )

    # Loader strict mode blocks legacy daily_prices + valuations in BOTH view() and snapshot()
    storage.write(
        DatasetName.DAILY_PRICES.value,
        _prices_df("2330", [(d0, 100.0), (d1, 102.0)], market=None, research_eligible=None),
        tier=StorageTier.PROCESSED,
    )
    storage.write(
        DatasetName.VALUATIONS.value,
        _valuation_df("2330", [(d0, 20.0, 5.0, 2.0), (d1, 20.4, 5.1, 1.96)]),
        tier=StorageTier.PROCESSED,
    )
    storage.write(
        DatasetName.SECURITY_MASTER.value,
        pd.DataFrame(
            [
                {
                    "symbol": "2330",
                    "name": "台積電",
                    "security_type": "COMMON_STOCK",
                    "market": "TWSE",
                    "industry": "Semiconductor",
                    "listing_date": date(1994, 9, 5),
                    "delisting_date": None,
                    "effective_date": date(1994, 9, 5),
                    "available_at": _tpe(1994, 9, 5, 9, 0),
                }
            ]
        ),
        tier=StorageTier.PROCESSED,
    )

    strict_loader = PointInTimeDataLoader(
        storage, cal, is_synthetic=True, strict_research_scope=True
    )
    with pytest.raises(ValueError, match="research_eligible"):
        strict_loader.view(_tpe(2024, 6, 4, 13, 30))
    with pytest.raises(ValueError, match="research_eligible"):
        strict_loader.snapshot(_tpe(2024, 6, 4, 13, 30))

    # Explicit non-strict loader succeeds on legacy tables
    non_strict_loader = PointInTimeDataLoader(
        storage, cal, is_synthetic=True, strict_research_scope=False
    )
    assert len(non_strict_loader.snapshot(_tpe(2024, 6, 4, 13, 30)).bars) == 1

    # Explicit reclassification migration upgrades legacy datasets cleanly so strict mode passes
    reclassify_dataset_market_eligibility(storage, DatasetName.DAILY_PRICES)
    reclassify_dataset_market_eligibility(storage, DatasetName.VALUATIONS)

    migrated_view = strict_loader.view(_tpe(2024, 6, 4, 13, 30))
    migrated_snap = strict_loader.snapshot(_tpe(2024, 6, 4, 13, 30))
    assert len(migrated_view.prices) == 2
    assert migrated_view.valuations is not None and len(migrated_view.valuations) == 2
    assert len(migrated_snap.bars) == 1


# =============================================================================
# 5. Unified Physical Keys & Cross-Provider Deduplication (AUDIT-1.2B-006)
# =============================================================================


def test_cross_provider_multi_revision_storage_validator_and_single_economic_count(
    tmp_path: Path,
) -> None:
    """Multiple providers/revisions coexist via write/upsert, pass validator, and count once."""
    d0, d1 = date(2024, 6, 12), date(2024, 6, 13)
    storage = ParquetDuckDBStorage(tmp_path)

    ev_finmind_r0 = _action_row(
        "2330",
        CorporateActionEventType.CASH_DIVIDEND.value,
        d1,
        cash=3.49,
        available_at=_tpe(2024, 6, 1, 18, 0),
        revision=0,
        source="finmind",
    )
    ev_twse_r0 = _action_row(
        "2330",
        CorporateActionEventType.CASH_DIVIDEND.value,
        d1,
        cash=3.50,
        available_at=_tpe(2024, 6, 1, 18, 0),
        revision=0,
        source="twse_official",
    )
    ev_finmind_r1 = _action_row(
        "2330",
        CorporateActionEventType.CASH_DIVIDEND.value,
        d1,
        cash=3.50,
        available_at=_tpe(2024, 6, 5, 18, 0),
        revision=1,
        source="finmind",
    )

    # Test BOTH write() and upsert_incremental() preserve all 3 physical versions
    storage.write(
        DatasetName.CORPORATE_ACTIONS.value,
        pd.DataFrame([ev_finmind_r0, ev_twse_r0]),
        tier=StorageTier.PROCESSED,
    )
    storage.upsert_incremental(
        DatasetName.CORPORATE_ACTIONS.value,
        pd.DataFrame([ev_finmind_r1]),
        tier=StorageTier.PROCESSED,
    )
    stored = storage.read(DatasetName.CORPORATE_ACTIONS.value, tier=StorageTier.PROCESSED)
    assert len(stored) == 3

    ca_issues, _ca_cov = DataValidator().validate_dataframe(DatasetName.CORPORATE_ACTIONS, stored)
    assert not any(i.severity == ValidationSeverity.ERROR for i in ca_issues)

    # Economic deduplication at d1: highest revision=1 (cash=3.50) counted ONCE (NOT 3.49+3.50+3.50)
    # At 2024-06-02 (before rev=1): twse_official beats finmind at same rev=0 -> cash=3.50 ONCE
    dedup_early = deduplicate_corporate_actions(stored, as_of=_tpe(2024, 6, 2, 18, 0))
    assert len(dedup_early) == 1
    assert dedup_early.iloc[0]["source"] == "twse_official"
    assert float(dedup_early.iloc[0]["cash_per_old_share"]) == pytest.approx(3.50, abs=1e-12)

    prices = _prices_df("2330", [(d0, 100.0), (d1, 96.5)])
    derived = compute_adjusted_and_total_return_series(prices, stored)
    # Independent hand calc: (96.5 + 3.50) / 100.0 - 1 = 0.0 (NOT double-counted!)
    assert float(derived.loc[1, "cash_distribution"]) == pytest.approx(3.50, abs=1e-12)
    assert float(derived.loc[1, "daily_total_return"]) == pytest.approx(0.0, abs=1e-12)


# =============================================================================
# 6. Incremental Invalidation & Full Equivalence (AUDIT-1.2B-005)
# =============================================================================


def test_incremental_invalidation_all_mutation_classes() -> None:
    """Verify incremental recomputation matches full & independent formulas across mutations."""
    d0, d1, d2, d3, d4 = (
        date(2024, 6, 3),
        date(2024, 6, 4),
        date(2024, 6, 5),
        date(2024, 6, 6),
        date(2024, 6, 7),
    )

    # Scenario A: Historical price correction on d1 (105 -> 110) must invalidate d1..d3
    p_v1 = _prices_df("2330", [(d0, 100.0), (d1, 105.0), (d2, 100.0), (d3, 102.0)])
    ca_v1 = pd.DataFrame(
        [
            _action_row(
                "2330",
                CorporateActionEventType.CASH_DIVIDEND.value,
                d2,
                cash=5.0,
                available_at=_tpe(2024, 6, 1, 18, 0),
            )
        ]
    )
    prev = compute_adjusted_and_total_return_series(p_v1, ca_v1)

    p_v2 = _prices_df("2330", [(d0, 100.0), (d1, 110.0), (d2, 100.0), (d3, 102.0)])
    inc_price_corr = compute_incremental_adjusted_and_total_return(prev, p_v2, ca_v1)
    full_price_corr = compute_adjusted_and_total_return_series(p_v2, ca_v1)

    # Independent hand calc for p_v2:
    # d1: 110/100 = 1.10 -> TRI=110.0
    # d2: (100+5)/110 = 105/110 -> TRI=105.0
    # d3: 102/100 = 1.02 -> TRI=105.0 * 1.02 = 107.1
    assert float(inc_price_corr.loc[1, "total_return_index"]) == pytest.approx(110.0, abs=1e-12)
    assert float(inc_price_corr.loc[2, "total_return_index"]) == pytest.approx(105.0, abs=1e-12)
    assert float(inc_price_corr.loc[3, "total_return_index"]) == pytest.approx(107.1, abs=1e-12)
    np.testing.assert_allclose(
        inc_price_corr["total_return_index"].to_numpy(dtype=float),
        full_price_corr["total_return_index"].to_numpy(dtype=float),
        rtol=1e-12,
        atol=1e-12,
    )

    # Scenario B: Earlier out-of-order price arrival (d_early < d0) invalidates from index 0
    d_early = date(2024, 5, 31)
    p_with_early = _prices_df(
        "2330", [(d_early, 80.0), (d0, 100.0), (d1, 110.0), (d2, 100.0), (d3, 102.0)]
    )
    inc_early = compute_incremental_adjusted_and_total_return(inc_price_corr, p_with_early, ca_v1)
    full_early = compute_adjusted_and_total_return_series(p_with_early, ca_v1)
    # Independent hand calc: d_early=80 (TRI=100), d0=100 (TRI=125), d1=110 (TRI=137.5),
    # d2=(100+5)/110 -> TRI=137.5*105/110=131.25, d3=102/100 -> TRI=133.875
    assert float(inc_early.loc[4, "total_return_index"]) == pytest.approx(133.875, abs=1e-12)
    np.testing.assert_allclose(
        inc_early["total_return_index"].to_numpy(dtype=float),
        full_early["total_return_index"].to_numpy(dtype=float),
        rtol=1e-12,
        atol=1e-12,
    )

    # Scenario C: Same revision=0 with changed cash amount (5.0 -> 10.0) must invalidate & recompute
    ca_changed_content = pd.DataFrame(
        [
            _action_row(
                "2330",
                CorporateActionEventType.CASH_DIVIDEND.value,
                d2,
                cash=10.0,
                available_at=_tpe(2024, 6, 1, 18, 0),
                revision=0,
            )
        ]
    )
    inc_content = compute_incremental_adjusted_and_total_return(
        inc_price_corr, p_v2, ca_changed_content
    )
    # Independent hand calc: d2=(100+10)/110 = 1.0 -> TRI=110.0; d3=102/100 -> TRI=112.2
    assert float(inc_content.loc[2, "total_return_index"]) == pytest.approx(110.0, abs=1e-12)
    assert float(inc_content.loc[3, "total_return_index"]) == pytest.approx(112.2, abs=1e-12)

    # Scenario D: Segmented recovery after unsupported event + halt day (EXP002A.1)
    # and legacy permanent invalidation when allow_segment_recovery=False
    p_broken_1 = _prices_df("2888", [(d0, 11.85), (d1, 11.80), (d2, float("nan"))])
    ca_rights = pd.DataFrame(
        [
            _action_row(
                "2888",
                CorporateActionEventType.RIGHTS_ISSUE.value,
                d1,
                cash=None,
                ratio=None,
                available_at=_tpe(2024, 6, 1, 18, 0),
                validation_status=CorporateActionValidationStatus.UNSUPPORTED_EVENT_TYPE.value,
            )
        ]
    )
    prev_broken = compute_adjusted_and_total_return_series(p_broken_1, ca_rights)
    p_broken_2 = _prices_df(
        "2888", [(d0, 11.85), (d1, 11.80), (d2, float("nan")), (d3, 12.10), (d4, 12.30)]
    )
    inc_broken = compute_incremental_adjusted_and_total_return(prev_broken, p_broken_2, ca_rights)
    full_broken = compute_adjusted_and_total_return_series(p_broken_2, ca_rights)

    assert list(inc_broken["adjustment_status"]) == list(full_broken["adjustment_status"])
    assert list(inc_broken["tri_segment_id"]) == list(full_broken["tri_segment_id"])
    assert inc_broken.loc[0, "tri_segment_id"] == 0
    assert (
        inc_broken.loc[1, "adjustment_status"]
        == PriceAdjustmentStatus.UNSUPPORTED_CORPORATE_ACTION.value
    )
    assert inc_broken.loc[1, "tri_segment_id"] == -1
    assert inc_broken.loc[2, "adjustment_status"] == PriceAdjustmentStatus.MISSING_PRICE.value
    assert inc_broken.loc[2, "tri_segment_id"] == -1
    assert inc_broken.loc[3, "adjustment_status"] == PriceAdjustmentStatus.VALID.value
    assert inc_broken.loc[3, "tri_segment_id"] == 1
    assert float(inc_broken.loc[3, "total_return_index"]) == pytest.approx(100.0, abs=1e-12)
    assert pd.isna(inc_broken.loc[3, "daily_total_return"])
    assert inc_broken.loc[4, "tri_segment_id"] == 1
    assert float(inc_broken.loc[4, "total_return_index"]) == pytest.approx(
        100.0 * (12.30 / 12.10), abs=1e-12
    )

    # Legacy mode (allow_segment_recovery=False) still persists broken state across halt days
    prev_legacy = compute_adjusted_and_total_return_series(
        p_broken_1, ca_rights, allow_segment_recovery=False
    )
    inc_legacy = compute_incremental_adjusted_and_total_return(
        prev_legacy, p_broken_2, ca_rights, allow_segment_recovery=False
    )
    full_legacy = compute_adjusted_and_total_return_series(
        p_broken_2, ca_rights, allow_segment_recovery=False
    )
    assert list(inc_legacy["adjustment_status"]) == list(full_legacy["adjustment_status"])
    assert (
        inc_legacy.loc[1:, "adjustment_status"]
        == PriceAdjustmentStatus.UNSUPPORTED_CORPORATE_ACTION.value
    ).all()
    assert not inc_legacy.loc[1:, "is_adjustment_valid"].any()
    assert inc_legacy.loc[1:, "total_return_index"].isna().all()
