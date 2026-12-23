"""Focused Phase 1.2B.3 regression tests for AUDIT-1.2B-FINAL-001 through FINAL-008.

Covers edge cases complementing the preserved independent audit suite under
``tests/audit/p1_2b_final/``.
"""

from __future__ import annotations

import itertools
import logging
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
    compute_open_to_open_holding_return,
)
from twquant.data.calendar import TaiwanTradingCalendar
from twquant.data.corporate_actions import (
    CorporateActionEventType,
    CorporateActionValidationStatus,
    compute_event_id,
    deduplicate_corporate_actions,
    normalize_corporate_actions_frame,
)
from twquant.data.coverage import (
    FULL_CORPORATE_ACTION_CAPABILITIES,
    CoverageRecord,
    CoverageStatus,
    evaluate_symbol_coverage,
)
from twquant.data.loader import PointInTimeDataLoader
from twquant.data.providers import FinMindProvider
from twquant.data.schemas import DatasetName, get_dataset_schema, normalize_dataframe_types
from twquant.data.storage import ParquetDuckDBStorage, StorageTier
from twquant.data.sync import DataSyncPipeline, reclassify_dataset_market_eligibility
from twquant.data.validator import DataValidator
from twquant.domain import TAIPEI_TZ


def _pipeline(storage: ParquetDuckDBStorage) -> DataSyncPipeline:
    return DataSyncPipeline(FinMindProvider(), storage, TaiwanTradingCalendar())


def _norm_tr(df: pd.DataFrame) -> pd.DataFrame:
    return normalize_dataframe_types(df, get_dataset_schema(DatasetName.TOTAL_RETURN_PRICES))


def _dt(y: int, m: int, d: int, hh: int = 13, mm: int = 30) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=TAIPEI_TZ)


def _make_price_row(
    sym: str,
    d: date,
    open_: float | None,
    close_: float | None,
    *,
    avail: datetime | None = None,
    market: str = "TWSE",
    research_eligible: bool = True,
    is_halted: bool = False,
) -> dict[str, Any]:
    is_nan = close_ is None or (isinstance(close_, float) and np.isnan(close_))
    o = float("nan") if open_ is None else float(open_)
    c = float("nan") if close_ is None else float(close_)
    hi = float("nan") if is_nan else max(o, c)
    lo = float("nan") if is_nan else min(o, c)
    return {
        "date": d,
        "symbol": sym,
        "open": o,
        "high": hi,
        "low": lo,
        "close": c,
        "volume": 0 if is_nan else 1000,
        "turnover": 0.0 if is_nan else 1000.0 * c,
        "is_halted": is_halted or is_nan,
        "trading_status": "SUSPENDED" if (is_halted or is_nan) else "TRADING",
        "market": market,
        "research_eligible": research_eligible,
        "eligibility_reason": "ELIGIBLE_RESEARCH_MARKET" if research_eligible else "PRE_LISTING",
        "available_at": avail or _dt(d.year, d.month, d.day, 13, 30),
    }


def _complete_coverage_record(
    sym: str,
    start: date,
    end: date,
    *,
    row_count: int = 0,
    provider: str = "finmind",
) -> CoverageRecord:
    return CoverageRecord(
        dataset=DatasetName.CORPORATE_ACTIONS.value,
        symbol=sym,
        start_date=start,
        end_date=end,
        provider=provider,
        capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
        status=CoverageStatus.COMPLETE,
        row_count=row_count,
        is_empty_authoritative=True,
        retrieved_at=_dt(2024, 12, 31, 18, 0),
        data_version="v0001",
    )


def _make_cash_div_row(
    sym: str,
    ex_d: date,
    cash: float,
    *,
    avail: datetime | None = None,
    source: str = "finmind",
    revision: int = 0,
    source_event_id: str | None = None,
) -> dict[str, Any]:
    eid = compute_event_id(sym, CorporateActionEventType.CASH_DIVIDEND.value, ex_d)
    return {
        "event_id": eid,
        "symbol": sym,
        "event_type": CorporateActionEventType.CASH_DIVIDEND.value,
        "announcement_at": avail or _dt(ex_d.year, ex_d.month, ex_d.day, 9, 0),
        "available_at": avail or _dt(ex_d.year, ex_d.month, ex_d.day, 9, 0),
        "effective_date": ex_d,
        "ex_date": ex_d,
        "payment_date": None,
        "cash_per_old_share": cash,
        "shares_after_per_old_share": 1.0,
        "source": source,
        "source_event_id": source_event_id or f"{source}:{sym}:{ex_d.isoformat()}",
        "revision": revision,
        "validation_status": CorporateActionValidationStatus.VERIFIED.value,
        "notes": "unit_test",
    }


# ---------------------------------------------------------------------------
# FINAL-001: Historical par value provenance & explicit par_values guard
# ---------------------------------------------------------------------------


def test_final_001_historical_verified_par_value_vs_current_snapshot_and_explicit_override(
    tmp_path: Path,
) -> None:
    storage = ParquetDuckDBStorage(tmp_path / "data")
    sm_df = pd.DataFrame(
        [
            {
                "symbol": "6531",
                "name": "VerifiedPar",
                "security_type": "COMMON_STOCK",
                "market": "TWSE",
                "industry": "Semiconductor",
                "listing_date": date(2020, 1, 1),
                "delisting_date": None,
                "par_value_twd": 5.0,
                "par_value_provenance": "HISTORICAL_VERIFIED",
                "effective_date": date(2020, 1, 1),
                "available_at": _dt(2020, 1, 1, 9, 0),
            },
            {
                "symbol": "6532",
                "name": "SnapshotOnlyPar",
                "security_type": "COMMON_STOCK",
                "market": "TWSE",
                "industry": "Semiconductor",
                "listing_date": date(2020, 1, 1),
                "delisting_date": None,
                "par_value_twd": 5.0,
                "par_value_provenance": "CURRENT_SNAPSHOT",
                "effective_date": date(2020, 1, 1),
                "available_at": _dt(2020, 1, 1, 9, 0),
            },
        ]
    )
    storage.write(DatasetName.SECURITY_MASTER.value, sm_df, metadata={"source": "twse"})

    pipeline = _pipeline(storage)
    missing_terms = CorporateActionValidationStatus.UNSUPPORTED_MISSING_TERMS.value
    ca_raw = normalize_corporate_actions_frame(
        pd.DataFrame(
            [
                {
                    "event_id": compute_event_id(
                        "6531", CorporateActionEventType.STOCK_DIVIDEND.value, date(2024, 7, 1)
                    ),
                    "symbol": "6531",
                    "event_type": CorporateActionEventType.STOCK_DIVIDEND.value,
                    "announcement_at": _dt(2024, 6, 1, 9, 0),
                    "available_at": _dt(2024, 6, 1, 9, 0),
                    "effective_date": date(2024, 7, 1),
                    "ex_date": date(2024, 7, 1),
                    "payment_date": None,
                    "cash_per_old_share": 0.0,
                    "shares_after_per_old_share": np.nan,
                    "source": "finmind",
                    "source_event_id": "fm:6531:2024",
                    "revision": 0,
                    "validation_status": missing_terms,
                    "notes": "unsupported_unknown_par_value;raw_stock_twd=0.50000000",
                },
                {
                    "event_id": compute_event_id(
                        "6532", CorporateActionEventType.STOCK_DIVIDEND.value, date(2024, 7, 1)
                    ),
                    "symbol": "6532",
                    "event_type": CorporateActionEventType.STOCK_DIVIDEND.value,
                    "announcement_at": _dt(2024, 6, 1, 9, 0),
                    "available_at": _dt(2024, 6, 1, 9, 0),
                    "effective_date": date(2024, 7, 1),
                    "ex_date": date(2024, 7, 1),
                    "payment_date": None,
                    "cash_per_old_share": 0.0,
                    "shares_after_per_old_share": np.nan,
                    "source": "finmind",
                    "source_event_id": "fm:6532:2024",
                    "revision": 0,
                    "validation_status": missing_terms,
                    "notes": "unsupported_unknown_par_value;raw_stock_twd=0.50000000",
                },
            ]
        )
    )
    resolved = pipeline._resolve_stock_dividend_par_values(ca_raw)
    r6531 = resolved[resolved["symbol"] == "6531"].iloc[0]
    r6532 = resolved[resolved["symbol"] == "6532"].iloc[0]
    assert r6531["validation_status"] == CorporateActionValidationStatus.VERIFIED.value
    assert float(r6531["shares_after_per_old_share"]) == pytest.approx(1.1, rel=1e-12)
    assert (
        r6532["validation_status"]
        == CorporateActionValidationStatus.UNSUPPORTED_MISSING_TERMS.value
    )
    assert pd.isna(r6532["shares_after_per_old_share"])

    # Explicit FinMindProvider(par_values=...) must NOT bypass a known later 面額變更 split
    div_df = FinMindProvider._parse_dividends(
        [
            {
                "date": "2024-06-15",
                "stock_id": "4763",
                "StockEarningsDistribution": 1.5,
                "StockStatutorySurplus": 0.0,
                "StockExDividendTradingDate": "2024-07-10",
                "CashEarningsDistribution": 0.0,
                "CashStatutorySurplus": 0.0,
            }
        ],
        par_values={"4763": 1.0},
    )
    split_df = FinMindProvider._parse_splits(
        [
            {
                "date": "2025-06-30",
                "stock_id": "4763",
                "type": "面額變更",
                "before_price": 800.0,
                "after_price": 80.0,
            }
        ]
    )
    checked = pipeline._resolve_stock_dividend_par_values(
        pd.concat([div_df, split_df], ignore_index=True)
    )
    div_row = checked[checked["event_type"] == CorporateActionEventType.STOCK_DIVIDEND.value].iloc[
        0
    ]
    assert (
        div_row["validation_status"]
        == CorporateActionValidationStatus.UNSUPPORTED_MISSING_TERMS.value
    )
    assert pd.isna(div_row["shares_after_per_old_share"])


# ---------------------------------------------------------------------------
# FINAL-002: Open-to-open holding return PIT cutoff on daily_prices
# ---------------------------------------------------------------------------


def test_final_002_open_to_open_as_of_cutoff_entry_intraday_and_after_close() -> None:
    prices = pd.DataFrame(
        [
            _make_price_row("2330", date(2024, 6, 3), 100.0, 102.0),
            _make_price_row("2330", date(2024, 6, 4), 105.0, 106.0),
        ]
    )
    # Before entry bar is available -> MISSING_ENTRY_PRICE
    res_before_entry = compute_open_to_open_holding_return(
        prices,
        None,
        symbol="2330",
        entry_date=date(2024, 6, 3),
        exit_date=date(2024, 6, 4),
        as_of=_dt(2024, 6, 3, 10, 0),
    )
    assert res_before_entry.is_valid is False
    assert res_before_entry.status == "MISSING_ENTRY_PRICE"

    # Intraday on exit date (before 13:30 close availability) -> MISSING_EXIT_PRICE
    res_intraday_exit = compute_open_to_open_holding_return(
        prices,
        None,
        symbol="2330",
        entry_date=date(2024, 6, 3),
        exit_date=date(2024, 6, 4),
        as_of=_dt(2024, 6, 4, 10, 0),
    )
    assert res_intraday_exit.is_valid is False
    assert res_intraday_exit.status == "MISSING_EXIT_PRICE"

    # At exit bar available_at -> VALID exact return
    res_after_close = compute_open_to_open_holding_return(
        prices,
        None,
        symbol="2330",
        entry_date=date(2024, 6, 3),
        exit_date=date(2024, 6, 4),
        as_of=_dt(2024, 6, 4, 13, 30),
    )
    assert res_after_close.is_valid is True
    assert res_after_close.gross_return == pytest.approx(105.0 / 100.0, rel=1e-12)


# ---------------------------------------------------------------------------
# FINAL-003: Complete interval coverage across (prev_valid_date, current_date]
# ---------------------------------------------------------------------------


def test_final_003_coverage_covers_interval_adjacent_overlapping_gaps_and_empty() -> None:
    # Adjacent intervals with zero events (authoritative empty)
    adj_records = [
        _complete_coverage_record("2330", date(2024, 7, 1), date(2024, 7, 24), row_count=0),
        _complete_coverage_record("2330", date(2024, 7, 25), date(2024, 7, 31), row_count=0),
    ]
    adj_assess = evaluate_symbol_coverage(
        adj_records,
        dataset=DatasetName.CORPORATE_ACTIONS.value,
        symbol="2330",
        required_start=date(2024, 7, 1),
        required_end=date(2024, 7, 31),
        required_capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
    )
    assert adj_assess.status == CoverageStatus.COMPLETE
    assert adj_assess.covers_interval(date(2024, 7, 23), date(2024, 7, 26)) is True

    # Overlapping intervals
    ov_records = [
        _complete_coverage_record("2330", date(2024, 7, 1), date(2024, 7, 25), row_count=0),
        _complete_coverage_record("2330", date(2024, 7, 24), date(2024, 7, 31), row_count=0),
    ]
    ov_assess = evaluate_symbol_coverage(
        ov_records,
        dataset=DatasetName.CORPORATE_ACTIONS.value,
        symbol="2330",
        required_start=date(2024, 7, 1),
        required_end=date(2024, 7, 31),
        required_capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
    )
    assert ov_assess.covers_interval(date(2024, 7, 23), date(2024, 7, 26)) is True

    # Single missing non-trading day (2024-07-25) between covered trading days
    gap_records = [
        _complete_coverage_record("2330", date(2024, 7, 1), date(2024, 7, 24), row_count=0),
        _complete_coverage_record("2330", date(2024, 7, 26), date(2024, 7, 31), row_count=0),
    ]
    gap_assess = evaluate_symbol_coverage(
        gap_records,
        dataset=DatasetName.CORPORATE_ACTIONS.value,
        symbol="2330",
        required_start=date(2024, 7, 1),
        required_end=date(2024, 7, 31),
        required_capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
    )
    assert gap_assess.covers_date(date(2024, 7, 23)) is True
    assert gap_assess.covers_date(date(2024, 7, 26)) is True
    assert gap_assess.covers_interval(date(2024, 7, 23), date(2024, 7, 26)) is False


# ---------------------------------------------------------------------------
# FINAL-004: Readiness distinguishes documented unsupported vs unverified / 0 valid
# ---------------------------------------------------------------------------


def test_final_004_readiness_distinguishes_documented_unsupported_vs_unverified_and_zero_valid(
    tmp_path: Path,
) -> None:
    storage = ParquetDuckDBStorage(tmp_path / "data")
    dp = pd.DataFrame(
        [
            _make_price_row("2888", date(2024, 6, 3), 10.0, 10.0),
            _make_price_row("2888", date(2024, 6, 4), 10.2, 10.2),
            _make_price_row("2888", date(2024, 6, 5), 10.1, 10.1),
        ]
    )
    storage.write(DatasetName.DAILY_PRICES.value, dp, metadata={"source": "finmind"})
    unsup_type = CorporateActionValidationStatus.UNSUPPORTED_EVENT_TYPE.value
    ca = normalize_corporate_actions_frame(
        pd.DataFrame(
            [
                {
                    "event_id": compute_event_id(
                        "2888", CorporateActionEventType.RIGHTS_ISSUE.value, date(2024, 6, 5)
                    ),
                    "symbol": "2888",
                    "event_type": CorporateActionEventType.RIGHTS_ISSUE.value,
                    "announcement_at": _dt(2024, 6, 1, 9, 0),
                    "available_at": _dt(2024, 6, 1, 9, 0),
                    "effective_date": date(2024, 6, 5),
                    "ex_date": date(2024, 6, 5),
                    "payment_date": None,
                    "cash_per_old_share": np.nan,
                    "shares_after_per_old_share": np.nan,
                    "source": "finmind",
                    "source_event_id": "fm:2888:ri",
                    "revision": 0,
                    "validation_status": unsup_type,
                    "notes": "rights_issue",
                }
            ]
        )
    )
    storage.write(DatasetName.CORPORATE_ACTIONS.value, ca, metadata={"source": "finmind"})
    storage.append_coverage(
        DatasetName.CORPORATE_ACTIONS.value,
        [_complete_coverage_record("2888", date(2024, 6, 1), date(2024, 6, 10), row_count=1)],
    )

    pipeline = _pipeline(storage)
    pipeline.build_total_return_prices(incremental=False, require_coverage=True)
    report = DataValidator(calendar=TaiwanTradingCalendar()).validate_storage(storage)
    # 2 valid preceding rows + 1 documented unsupported rights issue under COMPLETE coverage
    assert report.total_return_ready is True
    assert report.adjusted_price_ready is True

    # Now construct a dataset with 0 valid rows (all halted / missing price) -> must NOT be ready
    storage_zero = ParquetDuckDBStorage(tmp_path / "data_zero")
    dp_zero = pd.DataFrame([_make_price_row("2888", date(2024, 6, 5), None, None, is_halted=True)])
    storage_zero.write(DatasetName.DAILY_PRICES.value, dp_zero, metadata={"source": "finmind"})
    storage_zero.write(DatasetName.CORPORATE_ACTIONS.value, ca, metadata={"source": "finmind"})
    storage_zero.append_coverage(
        DatasetName.CORPORATE_ACTIONS.value,
        [_complete_coverage_record("2888", date(2024, 6, 1), date(2024, 6, 10), row_count=1)],
    )
    _pipeline(storage_zero).build_total_return_prices(incremental=False, require_coverage=True)
    report_zero = DataValidator(calendar=TaiwanTradingCalendar()).validate_storage(storage_zero)
    assert report_zero.total_return_ready is False
    assert report_zero.adjusted_price_ready is False

    # CLI build-total-return enforces require_coverage=True when corporate_actions was never fetched
    from typer.testing import CliRunner

    from twquant.cli import app

    storage_cli = ParquetDuckDBStorage(tmp_path / "data_cli")
    storage_cli.write(DatasetName.DAILY_PRICES.value, dp, metadata={"source": "finmind"})
    res = CliRunner().invoke(app, ["build-total-return", "--data-path", str(tmp_path / "data_cli")])
    assert res.exit_code == 0, res.output
    tr_cli = storage_cli.read(DatasetName.TOTAL_RETURN_PRICES.value, tier=StorageTier.PROCESSED)
    assert (
        tr_cli["adjustment_status"] == PriceAdjustmentStatus.UNVERIFIED_CORPORATE_ACTIONS.value
    ).all()
    report_cli = DataValidator(calendar=TaiwanTradingCalendar()).validate_storage(storage_cli)
    assert report_cli.total_return_ready is False
    assert report_cli.adjusted_price_ready is False


# ---------------------------------------------------------------------------
# FINAL-005: _is_materialized_tr_pit_compatible dependency checks
# ---------------------------------------------------------------------------


def test_final_005_materialized_tr_invalidation_for_every_dependency(tmp_path: Path) -> None:
    storage = ParquetDuckDBStorage(tmp_path / "data")
    dp = pd.DataFrame(
        [
            _make_price_row("2330", date(2024, 6, 3), 100.0, 100.0),
            _make_price_row("2330", date(2024, 6, 4), 102.0, 102.0),
        ]
    )
    sm = pd.DataFrame(
        [
            {
                "symbol": "2330",
                "name": "TSMC",
                "security_type": "COMMON_STOCK",
                "market": "TWSE",
                "industry": "Semiconductor",
                "listing_date": date(1994, 9, 5),
                "delisting_date": None,
                "par_value_twd": 10.0,
                "par_value_provenance": "HISTORICAL_VERIFIED",
                "effective_date": date(1994, 9, 5),
                "available_at": _dt(1994, 9, 5, 9, 0),
            }
        ]
    )
    ca = pd.DataFrame([_make_cash_div_row("2330", date(2024, 6, 4), 2.0)])
    storage.write(DatasetName.DAILY_PRICES.value, dp, metadata={"source": "finmind"})
    storage.write(DatasetName.SECURITY_MASTER.value, sm, metadata={"source": "twse"})
    storage.write(DatasetName.CORPORATE_ACTIONS.value, ca, metadata={"source": "finmind"})
    storage.append_coverage(
        DatasetName.CORPORATE_ACTIONS.value,
        [_complete_coverage_record("2330", date(2024, 6, 1), date(2024, 6, 10), row_count=1)],
    )
    _pipeline(storage).build_total_return_prices(incremental=False, require_coverage=True)

    loader = PointInTimeDataLoader(storage, calendar=TaiwanTradingCalendar())
    # Baseline: compatible at close of 2024-06-04 AND intraday on 2024-06-04 (today's bar only)
    assert loader._is_materialized_tr_pit_compatible(_dt(2024, 6, 4, 18, 0), date(2024, 6, 4))
    assert loader._is_materialized_tr_pit_compatible(_dt(2024, 6, 4, 10, 0), date(2024, 6, 4))

    # (e) research_markets mismatch -> incompatible
    loader_tpex = PointInTimeDataLoader(
        storage, calendar=TaiwanTradingCalendar(), research_markets=("TPEX",)
    )
    assert not loader_tpex._is_materialized_tr_pit_compatible(
        _dt(2024, 6, 4, 18, 0), date(2024, 6, 4)
    )

    # (d) coverage fingerprint change -> incompatible
    storage.append_coverage(
        DatasetName.CORPORATE_ACTIONS.value,
        [_complete_coverage_record("2330", date(2024, 6, 11), date(2024, 6, 30), row_count=0)],
    )
    assert not loader._is_materialized_tr_pit_compatible(_dt(2024, 6, 4, 18, 0), date(2024, 6, 4))

    # Rebuild so baseline is compatible again, then test (f) late historical daily_prices row
    _pipeline(storage).build_total_return_prices(incremental=False, require_coverage=True)
    assert loader._is_materialized_tr_pit_compatible(_dt(2024, 6, 4, 18, 0), date(2024, 6, 4))

    dp_late = pd.DataFrame(
        [
            _make_price_row(
                "2330", date(2024, 6, 3), 100.0, 100.0, avail=_dt(2024, 6, 5, 9, 0)
            ),  # late historical bar
            _make_price_row("2330", date(2024, 6, 4), 102.0, 102.0),
        ]
    )
    storage.write(DatasetName.DAILY_PRICES.value, dp_late, metadata={"source": "finmind"})
    _pipeline(storage).build_total_return_prices(incremental=False, require_coverage=True)
    # At cutoff 2024-06-04 18:00, 2024-06-03 has available_at 2024-06-05 > cutoff -> incompatible!
    assert not loader._is_materialized_tr_pit_compatible(_dt(2024, 6, 4, 18, 0), date(2024, 6, 4))


# ---------------------------------------------------------------------------
# FINAL-006: Incremental invalidation on trailing halt, base_index & status change
# ---------------------------------------------------------------------------


def test_final_006_incremental_invalidation_trailing_halt_base_index_and_missing_status() -> None:
    prices_v1 = pd.DataFrame(
        [
            _make_price_row("2330", date(2024, 6, 3), 100.0, 100.0),
            _make_price_row("2330", date(2024, 6, 4), None, None, is_halted=True),
        ]
    )
    tr_v1 = compute_adjusted_and_total_return_series(prices_v1, None, base_index=100.0)
    assert tr_v1.iloc[1]["adjustment_status"] == PriceAdjustmentStatus.MISSING_PRICE.value

    # 1. Trailing halt bar receives a cash dividend -> must invalidate & match full
    ca_halt = pd.DataFrame([_make_cash_div_row("2330", date(2024, 6, 4), 5.0)])
    full_halt = compute_adjusted_and_total_return_series(prices_v1, ca_halt, base_index=100.0)
    inc_halt = compute_incremental_adjusted_and_total_return(
        tr_v1, prices_v1, ca_halt, base_index=100.0
    )
    pd.testing.assert_frame_equal(
        _norm_tr(inc_halt), _norm_tr(full_halt), check_exact=False, rtol=1e-12, atol=1e-12
    )
    assert (
        inc_halt.iloc[1]["adjustment_status"] == PriceAdjustmentStatus.MISSING_EX_DATE_PRICE.value
    )

    # 2. base_index change 100.0 -> 500.0 -> must invalidate & match full
    full_base = compute_adjusted_and_total_return_series(prices_v1, None, base_index=500.0)
    inc_base = compute_incremental_adjusted_and_total_return(
        tr_v1, prices_v1, None, base_index=500.0
    )
    pd.testing.assert_frame_equal(
        _norm_tr(inc_base), _norm_tr(full_base), check_exact=False, rtol=1e-12, atol=1e-12
    )
    assert float(inc_base.iloc[0]["total_return_index"]) == pytest.approx(500.0)

    # 3. Missing-price bar later repaired to valid close 102.0 -> must invalidate & match full
    prices_v2 = pd.DataFrame(
        [
            _make_price_row("2330", date(2024, 6, 3), 100.0, 100.0),
            _make_price_row("2330", date(2024, 6, 4), 102.0, 102.0),
        ]
    )
    full_rep = compute_adjusted_and_total_return_series(prices_v2, None, base_index=100.0)
    inc_rep = compute_incremental_adjusted_and_total_return(
        tr_v1, prices_v2, None, base_index=100.0
    )
    pd.testing.assert_frame_equal(
        _norm_tr(inc_rep), _norm_tr(full_rep), check_exact=False, rtol=1e-12, atol=1e-12
    )
    assert inc_rep.iloc[1]["adjustment_status"] == PriceAdjustmentStatus.VALID.value


# ---------------------------------------------------------------------------
# FINAL-007: Deterministic deduplication permutation invariance & conflict warning
# ---------------------------------------------------------------------------


def test_final_007_deduplicate_permutation_invariance_and_conflict_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    avail = _dt(2024, 6, 1, 9, 0)
    rows = [
        _make_cash_div_row(
            "2330", date(2024, 6, 10), 3.0, avail=avail, source="vendor_alpha", source_event_id="a1"
        ),
        _make_cash_div_row(
            "2330", date(2024, 6, 10), 3.5, avail=avail, source="vendor_beta", source_event_id="b1"
        ),
        _make_cash_div_row(
            "2330", date(2024, 6, 10), 4.0, avail=avail, source="vendor_gamma", source_event_id="g1"
        ),
    ]
    winners: list[tuple[str, float]] = []
    with caplog.at_level(logging.WARNING, logger="twquant.data.corporate_actions"):
        for perm in itertools.permutations(rows):
            dedup = deduplicate_corporate_actions(pd.DataFrame(list(perm)))
            assert len(dedup) == 1
            winners.append(
                (str(dedup.iloc[0]["source"]), float(dedup.iloc[0]["cash_per_old_share"]))
            )

    # All 6 permutations must produce the exact same winner
    assert len(set(winners)) == 1
    assert any("Material conflict" in rec.message for rec in caplog.records)


# ---------------------------------------------------------------------------
# FINAL-008: Full, empty & partial rebuild semantics preserve RAW tier
# ---------------------------------------------------------------------------


def test_final_008_full_empty_and_partial_rebuild_semantics_preserve_raw(tmp_path: Path) -> None:
    storage = ParquetDuckDBStorage(tmp_path / "data")
    raw_snap = storage.write_raw_snapshot(
        DatasetName.DAILY_PRICES.value,
        pd.DataFrame([{"raw_col": "verbatim_raw_payload", "symbol": "2330"}]),
        metadata={"provider": "finmind", "symbols": ["2330", "6488"]},
    )

    sm = pd.DataFrame(
        [
            {
                "symbol": "2330",
                "name": "TSMC",
                "security_type": "COMMON_STOCK",
                "market": "TWSE",
                "industry": "Semiconductor",
                "listing_date": date(1994, 9, 5),
                "delisting_date": None,
                "par_value_twd": 10.0,
                "par_value_provenance": "HISTORICAL_VERIFIED",
                "effective_date": date(1994, 9, 5),
                "available_at": _dt(1994, 9, 5, 9, 0),
            },
            {
                "symbol": "6488",
                "name": "GlobalWafers",
                "security_type": "COMMON_STOCK",
                "market": "TPEX",
                "industry": "Semiconductor",
                "listing_date": date(2015, 9, 25),
                "delisting_date": None,
                "par_value_twd": 10.0,
                "par_value_provenance": "HISTORICAL_VERIFIED",
                "effective_date": date(2015, 9, 25),
                "available_at": _dt(2015, 9, 25, 9, 0),
            },
        ]
    )
    dp = pd.DataFrame(
        [
            _make_price_row("2330", date(2024, 6, 3), 100.0, 100.0, market="TWSE"),
            _make_price_row("2330", date(2024, 6, 4), 105.0, 105.0, market="TWSE"),
            _make_price_row("6488", date(2024, 6, 3), 500.0, 500.0, market="TPEX"),
            _make_price_row("6488", date(2024, 6, 4), 510.0, 510.0, market="TPEX"),
        ]
    )
    storage.write(DatasetName.SECURITY_MASTER.value, sm, metadata={"source": "twse"})
    storage.write(DatasetName.DAILY_PRICES.value, dp, metadata={"source": "finmind"})
    storage.append_coverage(
        DatasetName.CORPORATE_ACTIONS.value,
        [
            _complete_coverage_record("2330", date(2024, 6, 1), date(2024, 6, 10), row_count=0),
            _complete_coverage_record("6488", date(2024, 6, 1), date(2024, 6, 10), row_count=0),
        ],
    )

    pipeline = _pipeline(storage)
    pipeline.build_total_return_prices(incremental=False, require_coverage=True)
    tr_init = storage.read(DatasetName.TOTAL_RETURN_PRICES.value, tier=StorageTier.PROCESSED)
    assert len(tr_init) == 4
    tr_6488_before = tr_init[tr_init["symbol"] == "6488"].sort_values("date").reset_index(drop=True)

    # 1. Partial-symbol rebuild (symbols=["2330"]) after correcting 2330 close preserves 6488
    dp_mod = dp.copy()
    dp_mod.loc[(dp_mod["symbol"] == "2330") & (dp_mod["date"] == date(2024, 6, 4)), "close"] = 110.0
    dp_mod.loc[(dp_mod["symbol"] == "2330") & (dp_mod["date"] == date(2024, 6, 4)), "high"] = 110.0
    storage.write(DatasetName.DAILY_PRICES.value, dp_mod, metadata={"source": "finmind"})

    pipeline.build_total_return_prices(incremental=False, symbols=["2330"], require_coverage=True)
    tr_partial = storage.read(DatasetName.TOTAL_RETURN_PRICES.value, tier=StorageTier.PROCESSED)
    tr_2330_after = tr_partial[tr_partial["symbol"] == "2330"].sort_values("date")
    tr_6488_after = (
        tr_partial[tr_partial["symbol"] == "6488"].sort_values("date").reset_index(drop=True)
    )
    assert float(tr_2330_after.iloc[1]["total_return_index"]) == pytest.approx(110.0)
    pd.testing.assert_frame_equal(tr_6488_after, tr_6488_before)

    # 2. Reclassify ALL rows out of scope -> full rebuild yields empty 0-row table
    sm_future = sm.copy()
    sm_future["listing_date"] = date(2025, 1, 1)
    sm_future["effective_date"] = date(2025, 1, 1)
    storage.write(DatasetName.SECURITY_MASTER.value, sm_future, metadata={"source": "twse"})
    reclassify_dataset_market_eligibility(storage, DatasetName.DAILY_PRICES.value)

    pipeline.build_total_return_prices(incremental=False, require_coverage=True)
    tr_empty = storage.read(DatasetName.TOTAL_RETURN_PRICES.value, tier=StorageTier.PROCESSED)
    assert tr_empty.empty

    # 3. RAW snapshot remains completely untouched
    raw_after = storage.read(
        DatasetName.DAILY_PRICES.value, version=raw_snap.version, tier=StorageTier.RAW
    )
    assert len(raw_after) == 1
    assert raw_after.iloc[0]["raw_col"] == "verbatim_raw_payload"
