"""EXP002A.1 regression tests: Segmented Total Return Series (tri_segment_id).

Covers all Section 6 Golden Cases, PIT isolation, incremental consistency, coverage
gating, validator/MarketDataView enforcement, legacy migration, and integration with
EXP001B vectorized engine & EXP001C research methodology.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest
from experiments.exp001_momentum.factors import FactorExclusionReason, compute_momentum_from_view
from experiments.exp001b_optimized.batch_loader import BatchPITDataLoader
from experiments.exp001b_optimized.engine import (
    compute_forward_returns_vectorized,
    compute_momentum_vectorized,
)

from twquant.data.adjustments import (
    INVALID_TRI_SEGMENT_ID,
    TRI_SEGMENT_SCHEMA_VERSION,
    HoldingPeriodReturnStatus,
    PriceAdjustmentStatus,
    compute_adjusted_and_total_return_series,
    compute_incremental_adjusted_and_total_return,
    compute_open_to_open_holding_return,
    compute_tri_window_return,
)
from twquant.data.calendar import TaiwanTradingCalendar
from twquant.data.corporate_actions import (
    CorporateActionEventType,
    CorporateActionValidationStatus,
    compute_event_id,
)
from twquant.data.coverage import (
    FULL_CORPORATE_ACTION_CAPABILITIES,
    CoverageRecord,
    CoverageStatus,
    evaluate_symbol_coverage,
)
from twquant.data.loader import PointInTimeDataLoader
from twquant.data.schemas import DatasetName, StorageTier
from twquant.data.storage import ParquetDuckDBStorage
from twquant.data.sync import migrate_total_return_prices_to_segmented
from twquant.data.validator import DataValidator
from twquant.domain import TAIPEI_TZ, Currency, MarketDataView


def _tpe(y: int, m: int, d: int, hh: int = 13, mm: int = 30) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=TAIPEI_TZ)


def _weekdays(start: date, count: int) -> list[date]:
    out: list[date] = []
    cur = start
    while len(out) < count:
        if cur.weekday() < 5:
            out.append(cur)
        cur += timedelta(days=1)
    return out


def _bar(
    sym: str,
    d: date,
    close: float | None,
    *,
    open_p: float | None = None,
    is_halted: bool = False,
    available_at: datetime | None = None,
    market: str = "TWSE",
    eligible: bool = True,
) -> dict[str, Any]:
    op = close if (open_p is None and close is not None) else open_p
    av = available_at or _tpe(d.year, d.month, d.day, 13, 30)
    return {
        "date": d,
        "symbol": sym,
        "open": float("nan") if op is None else float(op),
        "high": float("nan") if close is None else float(max(close, op or close)),
        "low": float("nan") if close is None else float(min(close, op or close)),
        "close": float("nan") if close is None else float(close),
        "volume": 0 if is_halted else 100_000,
        "turnover": 0.0 if is_halted else float(close or 0.0) * 100_000.0,
        "is_halted": is_halted,
        "trading_status": "SUSPENDED" if is_halted else "TRADING",
        "currency": Currency.TWD.value,
        "market": market,
        "research_eligible": eligible,
        "available_at": av,
    }


def _action(
    sym: str,
    ev_type: str,
    ex_d: date,
    *,
    cash: float | None = 0.0,
    ratio: float | None = 1.0,
    val_status: str = CorporateActionValidationStatus.VERIFIED.value,
    available_at: datetime | None = None,
    revision: int = 0,
    source: str = "finmind",
) -> dict[str, Any]:
    av = available_at or _tpe(ex_d.year, ex_d.month, ex_d.day, 9, 0)
    return {
        "event_id": compute_event_id(sym, ev_type, ex_d),
        "symbol": sym,
        "event_type": ev_type,
        "action_type": ev_type,
        "announcement_at": av,
        "available_at": av,
        "effective_date": ex_d,
        "ex_date": ex_d,
        "payment_date": None,
        "cash_per_old_share": float("nan") if cash is None else float(cash),
        "shares_after_per_old_share": float("nan") if ratio is None else float(ratio),
        "cash_per_share": float("nan") if cash is None else float(cash),
        "share_ratio": float("nan") if ratio is None else float(ratio),
        "currency": Currency.TWD.value,
        "source": source,
        "source_event_id": f"{source}:{sym}:{ev_type}:{ex_d.isoformat()}:r{revision}",
        "revision": revision,
        "validation_status": val_status,
        "notes": None,
    }


def _complete_cov(sym: str, start: date, end: date, *, row_count: int = 0) -> CoverageRecord:
    return CoverageRecord(
        dataset=DatasetName.CORPORATE_ACTIONS.value,
        symbol=sym,
        start_date=start,
        end_date=end,
        provider="twse",
        capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
        status=CoverageStatus.COMPLETE,
        retrieved_at=_tpe(end.year, end.month, end.day, 18, 0),
        data_version="v0001",
        row_count=row_count,
        is_empty_authoritative=True,
    )


def _sm_row(sym: str, listing_date: date, *, market: str = "TWSE") -> dict[str, Any]:
    return {
        "symbol": sym,
        "name": f"Test {sym}",
        "market": market,
        "security_type": "common_stock",
        "industry": "半導體業",
        "listing_date": listing_date,
        "delisting_date": None,
        "effective_date": listing_date,
        "available_at": _tpe(listing_date.year, listing_date.month, listing_date.day, 9, 0),
    }


def test_golden_case_a_segmented_tri_exact_numbers() -> None:
    """Section 6 Golden Case A: 100 -> 105 -> unsupported -> 86 (seg 1, TRI=100) -> 88."""
    d = _weekdays(date(2024, 6, 3), 5)
    prices = pd.DataFrame(
        [
            _bar("2888", d[0], 100.0),
            _bar("2888", d[1], 105.0),
            _bar("2888", d[2], 90.0),
            _bar("2888", d[3], 86.0),
            _bar("2888", d[4], 88.0),
        ]
    )
    ca = pd.DataFrame(
        [
            _action(
                "2888",
                CorporateActionEventType.CAPITAL_REDUCTION.value,
                d[2],
                cash=None,
                ratio=None,
                val_status=CorporateActionValidationStatus.UNSUPPORTED_MISSING_TERMS.value,
            )
        ]
    )

    tr = compute_adjusted_and_total_return_series(prices, ca)
    assert tr["tri_segment_id"].tolist() == [0, 0, -1, 1, 1]
    assert tr["is_adjustment_valid"].tolist() == [True, True, False, True, True]

    assert float(tr.loc[0, "total_return_index"]) == pytest.approx(100.0, abs=1e-12)
    assert float(tr.loc[1, "total_return_index"]) == pytest.approx(105.0, abs=1e-12)
    assert pd.isna(tr.loc[2, "total_return_index"])
    assert (
        tr.loc[2, "adjustment_status"] == PriceAdjustmentStatus.UNSUPPORTED_CORPORATE_ACTION.value
    )
    assert float(tr.loc[2, "raw_close"]) == pytest.approx(90.0)

    # Day 4 starts segment 1 at 100.0 with NO fabricated daily_total_return or tr_open_exit
    assert float(tr.loc[3, "total_return_index"]) == pytest.approx(100.0, abs=1e-12)
    assert pd.isna(tr.loc[3, "daily_total_return"])
    assert pd.isna(tr.loc[3, "tr_open_exit"])
    assert float(tr.loc[3, "tr_open_entry"]) == pytest.approx(100.0, abs=1e-12)

    # Day 5 inside segment 1
    expected_d5 = 100.0 * (88.0 / 86.0)
    assert float(tr.loc[4, "total_return_index"]) == pytest.approx(102.32558139534884, rel=1e-13)
    assert float(tr.loc[4, "total_return_index"]) == pytest.approx(expected_d5, rel=1e-13)
    assert float(tr.loc[4, "daily_total_return"]) == pytest.approx(88.0 / 86.0 - 1.0, rel=1e-13)

    # Day 2 -> Day 5 MUST be invalid (cross-segment)
    ret_2_5, ok_2_5, reason_2_5 = compute_tri_window_return(
        tr.loc[1, "total_return_index"],
        tr.loc[4, "total_return_index"],
        tr.loc[1, "tri_segment_id"],
        tr.loc[4, "tri_segment_id"],
    )
    assert not ok_2_5
    assert np.isnan(ret_2_5)
    assert reason_2_5 == HoldingPeriodReturnStatus.CROSS_SEGMENT_DISCONTINUITY.value

    # Day 4 -> Day 5 MUST equal 88 / 86 - 1
    ret_4_5, ok_4_5, reason_4_5 = compute_tri_window_return(
        tr.loc[3, "total_return_index"],
        tr.loc[4, "total_return_index"],
        tr.loc[3, "tri_segment_id"],
        tr.loc[4, "tri_segment_id"],
    )
    assert ok_4_5
    assert reason_4_5 is None
    assert ret_4_5 == pytest.approx(88.0 / 86.0 - 1.0, rel=1e-13)


def test_multiple_consecutive_suspension_and_dividend_recovery_cases() -> None:
    """Test multiple breaks, consecutive breaks, halt-day break, missing post-break, and div."""
    d = _weekdays(date(2024, 6, 3), 10)

    # 1. Multiple unsupported events -> seg 0, -1, 1, -1, 2 (unique monotonic IDs)
    px_multi = pd.DataFrame([_bar("M", di, 100.0 + i) for i, di in enumerate(d[:6])])
    ca_multi = pd.DataFrame(
        [
            _action(
                "M",
                CorporateActionEventType.RIGHTS_ISSUE.value,
                d[1],
                cash=None,
                ratio=None,
                val_status=CorporateActionValidationStatus.UNSUPPORTED_EVENT_TYPE.value,
            ),
            _action(
                "M",
                CorporateActionEventType.CAPITAL_REDUCTION.value,
                d[3],
                cash=None,
                ratio=None,
                val_status=CorporateActionValidationStatus.UNSUPPORTED_MISSING_TERMS.value,
            ),
        ]
    )
    tr_multi = compute_adjusted_and_total_return_series(px_multi, ca_multi)
    assert tr_multi["tri_segment_id"].tolist() == [0, -1, 1, -1, 2, 2]
    assert pd.isna(tr_multi.loc[2, "daily_total_return"])
    assert pd.isna(tr_multi.loc[4, "daily_total_return"])
    assert float(tr_multi.loc[5, "total_return_index"]) == pytest.approx(
        100.0 * (105.0 / 104.0), rel=1e-13
    )

    # 2. Consecutive entity-preserving unsupported events -> both -1, single increment to seg 1
    ca_consec = pd.DataFrame(
        [
            _action(
                "M",
                CorporateActionEventType.RIGHTS_ISSUE.value,
                d[2],
                cash=None,
                ratio=None,
                val_status=CorporateActionValidationStatus.UNSUPPORTED_EVENT_TYPE.value,
            ),
            _action(
                "M",
                CorporateActionEventType.CAPITAL_REDUCTION.value,
                d[3],
                cash=None,
                ratio=None,
                val_status=CorporateActionValidationStatus.UNSUPPORTED_MISSING_TERMS.value,
            ),
        ]
    )
    tr_consec = compute_adjusted_and_total_return_series(px_multi, ca_consec)
    assert tr_consec["tri_segment_id"].tolist() == [0, 0, -1, -1, 1, 1]
    assert float(tr_consec.loc[4, "total_return_index"]) == pytest.approx(100.0)
    assert pd.isna(tr_consec.loc[4, "daily_total_return"])

    # 2b. Unverified MERGER breaks identity continuity -> MUST NOT auto-resume (AUDIT-EXP002A1-001)
    ca_merger = pd.DataFrame(
        [
            _action(
                "M",
                CorporateActionEventType.RIGHTS_ISSUE.value,
                d[2],
                cash=None,
                ratio=None,
                val_status=CorporateActionValidationStatus.UNSUPPORTED_EVENT_TYPE.value,
            ),
            _action(
                "M",
                CorporateActionEventType.MERGER.value,
                d[3],
                cash=None,
                ratio=None,
                val_status=CorporateActionValidationStatus.UNSUPPORTED_EVENT_TYPE.value,
            ),
        ]
    )
    tr_merger = compute_adjusted_and_total_return_series(px_multi, ca_merger)
    assert tr_merger["tri_segment_id"].tolist() == [0, 0, -1, -1, -1, -1]
    assert (~tr_merger.loc[2:, "is_adjustment_valid"]).all()

    # 3. Unsupported event during suspension + supported dividend after recovery
    px_susp = pd.DataFrame(
        [
            _bar("S", d[0], 100.0),
            _bar("S", d[1], None, is_halted=True),
            _bar("S", d[2], 80.0),
            _bar("S", d[3], 82.0),
            _bar("S", d[4], 79.0),  # ex-dividend 5.0 inside segment 1!
        ]
    )
    ca_susp = pd.DataFrame(
        [
            _action(
                "S",
                CorporateActionEventType.CAPITAL_REDUCTION.value,
                d[1],
                cash=None,
                ratio=None,
                val_status=CorporateActionValidationStatus.UNSUPPORTED_MISSING_TERMS.value,
            ),
            _action("S", CorporateActionEventType.CASH_DIVIDEND.value, d[4], cash=5.0),
        ]
    )
    tr_susp = compute_adjusted_and_total_return_series(px_susp, ca_susp)
    assert tr_susp["tri_segment_id"].tolist() == [0, -1, -1, 1, 1]
    assert tr_susp.loc[1, "adjustment_status"] == PriceAdjustmentStatus.MISSING_EX_DATE_PRICE.value
    assert (
        tr_susp.loc[2, "adjustment_status"]
        == PriceAdjustmentStatus.UNSUPPORTED_CORPORATE_ACTION.value
    )
    assert float(tr_susp.loc[3, "total_return_index"]) == pytest.approx(100.0)
    assert pd.isna(tr_susp.loc[3, "daily_total_return"])
    # Day 5 gross return inside segment 1: (79 + 5) / 82
    assert float(tr_susp.loc[4, "total_return_index"]) == pytest.approx(
        100.0 * (84.0 / 82.0), rel=1e-13
    )

    # 4. Missing price immediately after unsupported event -> waits for valid bar
    px_miss = pd.DataFrame(
        [
            _bar("P", d[0], 100.0),
            _bar("P", d[1], 95.0),
            _bar("P", d[2], None, is_halted=True),
            _bar("P", d[3], 90.0),
            _bar("P", d[4], 99.0),
        ]
    )
    ca_miss = pd.DataFrame(
        [
            _action(
                "P",
                CorporateActionEventType.RIGHTS_ISSUE.value,
                d[1],
                cash=None,
                ratio=None,
                val_status=CorporateActionValidationStatus.UNSUPPORTED_EVENT_TYPE.value,
            )
        ]
    )
    tr_miss = compute_adjusted_and_total_return_series(px_miss, ca_miss)
    assert tr_miss["tri_segment_id"].tolist() == [0, -1, -1, 1, 1]
    assert tr_miss.loc[2, "adjustment_status"] == PriceAdjustmentStatus.MISSING_PRICE.value
    assert float(tr_miss.loc[4, "total_return_index"]) == pytest.approx(110.0, rel=1e-13)


def test_unresolved_coverage_and_invalid_event_do_not_auto_resume() -> None:
    """Missing CA coverage or INVALID_EVENT must NOT auto-resume a new segment."""
    d = _weekdays(date(2024, 6, 3), 5)
    px = pd.DataFrame([_bar("U", di, 100.0 + i) for i, di in enumerate(d)])

    # A. Missing coverage on d[2] before recovery -> stays UNVERIFIED_CORPORATE_ACTIONS
    ca_unsup = pd.DataFrame(
        [
            _action(
                "U",
                CorporateActionEventType.RIGHTS_ISSUE.value,
                d[1],
                cash=None,
                ratio=None,
                val_status=CorporateActionValidationStatus.UNSUPPORTED_EVENT_TYPE.value,
            )
        ]
    )
    cov_gap = evaluate_symbol_coverage(
        [_complete_cov("U", d[0], d[1]), _complete_cov("U", d[3], d[4])],
        dataset=DatasetName.CORPORATE_ACTIONS.value,
        symbol="U",
        required_start=d[0],
        required_end=d[4],
        required_capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
    )
    tr_gap = compute_adjusted_and_total_return_series(
        px, ca_unsup, coverage_assessments={"U": cov_gap}
    )
    assert tr_gap["tri_segment_id"].tolist() == [0, -1, -1, -1, -1]
    assert (
        tr_gap.loc[2:, "adjustment_status"]
        == PriceAdjustmentStatus.UNVERIFIED_CORPORATE_ACTIONS.value
    ).all()

    # B. Invalid event terms (negative dividend) -> stays INVALID_EVENT (no auto-resume)
    ca_inv = pd.DataFrame(
        [
            _action(
                "U",
                CorporateActionEventType.CASH_DIVIDEND.value,
                d[1],
                cash=-2.0,
                ratio=1.0,
                val_status=CorporateActionValidationStatus.INVALID.value,
            )
        ]
    )
    tr_inv = compute_adjusted_and_total_return_series(px, ca_inv)
    assert tr_inv["tri_segment_id"].tolist() == [0, -1, -1, -1, -1]
    assert (tr_inv.loc[1:, "adjustment_status"] == PriceAdjustmentStatus.INVALID_EVENT.value).all()


def test_incremental_parity_add_remove_and_pit_isolation(tmp_path: Path) -> None:
    """Verify full == incremental parity on add/remove/multi-break and PIT as_of isolation."""
    d = _weekdays(date(2024, 6, 3), 8)
    px = pd.DataFrame([_bar("2888", di, 100.0 + i * 2.0) for i, di in enumerate(d)])

    # 1. Add unsupported event retroactively -> incremental matches full bit-for-bit
    full_clean = compute_adjusted_and_total_return_series(px.iloc[:5], pd.DataFrame())
    ca_late_unsup = pd.DataFrame(
        [
            _action(
                "2888",
                CorporateActionEventType.RIGHTS_ISSUE.value,
                d[2],
                cash=None,
                ratio=None,
                available_at=_tpe(d[5].year, d[5].month, d[5].day, 18, 0),
                val_status=CorporateActionValidationStatus.UNSUPPORTED_EVENT_TYPE.value,
            )
        ]
    )
    inc_added = compute_incremental_adjusted_and_total_return(full_clean, px, ca_late_unsup)
    full_added = compute_adjusted_and_total_return_series(px, ca_late_unsup)
    pd.testing.assert_frame_equal(
        inc_added.drop(columns=["applied_event_ids"]),
        full_added.drop(columns=["applied_event_ids"]),
    )
    assert inc_added["tri_segment_id"].tolist() == full_added["tri_segment_id"].tolist()
    assert [None if pd.isna(v) else str(v) for v in inc_added["applied_event_ids"]] == [
        None if pd.isna(v) else str(v) for v in full_added["applied_event_ids"]
    ]

    # 2. Remove unsupported event retroactively -> incremental matches full bit-for-bit
    inc_removed = compute_incremental_adjusted_and_total_return(full_added, px, pd.DataFrame())
    full_removed = compute_adjusted_and_total_return_series(px, pd.DataFrame())
    pd.testing.assert_frame_equal(
        inc_removed.drop(columns=["applied_event_ids"]),
        full_removed.drop(columns=["applied_event_ids"]),
    )
    assert inc_removed["tri_segment_id"].tolist() == full_removed["tri_segment_id"].tolist()
    assert [None if pd.isna(v) else str(v) for v in inc_removed["applied_event_ids"]] == [
        None if pd.isna(v) else str(v) for v in full_removed["applied_event_ids"]
    ]

    # 3. PIT isolation via PointInTimeDataLoader.view(): before available_at, break is invisible!
    cal = TaiwanTradingCalendar.from_trading_days(d)
    storage = ParquetDuckDBStorage(tmp_path / "pit_seg")
    storage.write(
        DatasetName.TRADING_CALENDAR.value,
        pd.DataFrame({"date": d, "is_trading_day": True}),
        tier=StorageTier.PROCESSED,
    )
    storage.write(
        DatasetName.SECURITY_MASTER.value,
        pd.DataFrame([_sm_row("2888", d[0])]),
        tier=StorageTier.PROCESSED,
    )
    storage.write(DatasetName.DAILY_PRICES.value, px, tier=StorageTier.PROCESSED)
    storage.write(DatasetName.CORPORATE_ACTIONS.value, ca_late_unsup, tier=StorageTier.PROCESSED)
    storage.append_coverage(
        DatasetName.CORPORATE_ACTIONS.value,
        [_complete_cov("2888", d[0], d[-1], row_count=1)],
        tier=StorageTier.PROCESSED,
    )
    migrate_total_return_prices_to_segmented(storage, cal)

    loader = PointInTimeDataLoader(storage, cal, strict_research_scope=True)
    # Query at d[4] close (BEFORE d[5] 18:00 when late unsupported event became available)
    v_before = loader.view(_tpe(d[4].year, d[4].month, d[4].day, 18, 0), lookback_days=5)
    tr_before = v_before.total_return_prices.sort_values("date").reset_index(drop=True)
    assert (tr_before["tri_segment_id"] == 0).all()
    assert tr_before["is_adjustment_valid"].all()

    # Query at d[6] close (AFTER d[5] 18:00)
    v_after = loader.view(_tpe(d[6].year, d[6].month, d[6].day, 18, 0), lookback_days=7)
    tr_after = v_after.total_return_prices.sort_values("date").reset_index(drop=True)
    assert tr_after["tri_segment_id"].tolist() == [0, 0, -1, 1, 1, 1, 1]


def test_momentum_60_and_open_to_open_across_and_after_break(tmp_path: Path) -> None:
    """60-session momentum crossing break is NaN; entirely in seg 1 is exact & valid."""
    d = _weekdays(date(2024, 1, 2), 90)
    closes = [100.0 + i * 0.5 for i in range(90)]
    px = pd.DataFrame([_bar("3481", d[i], closes[i]) for i in range(90)])
    # Unsupported event at index 10 -> index 11 starts segment 1 at TRI=100.0
    ca = pd.DataFrame(
        [
            _action(
                "3481",
                CorporateActionEventType.CAPITAL_REDUCTION.value,
                d[10],
                cash=None,
                ratio=None,
                val_status=CorporateActionValidationStatus.UNSUPPORTED_MISSING_TERMS.value,
            )
        ]
    )

    cal = TaiwanTradingCalendar.from_trading_days(d)
    storage = ParquetDuckDBStorage(tmp_path / "mom_seg")
    storage.write(
        DatasetName.TRADING_CALENDAR.value,
        pd.DataFrame({"date": d, "is_trading_day": True}),
        tier=StorageTier.PROCESSED,
    )
    storage.write(
        DatasetName.SECURITY_MASTER.value,
        pd.DataFrame([_sm_row("3481", d[0])]),
        tier=StorageTier.PROCESSED,
    )
    storage.write(DatasetName.DAILY_PRICES.value, px, tier=StorageTier.PROCESSED)
    storage.write(DatasetName.CORPORATE_ACTIONS.value, ca, tier=StorageTier.PROCESSED)
    storage.append_coverage(
        DatasetName.CORPORATE_ACTIONS.value,
        [_complete_cov("3481", d[0], d[-1], row_count=1)],
        tier=StorageTier.PROCESSED,
    )
    migrate_total_return_prices_to_segmented(storage, cal)

    # 1. Reference view path (EXP001 compute_momentum_from_view)
    loader = PointInTimeDataLoader(storage, cal, strict_research_scope=True)
    # Index 65 -> lookback 60 starts at index 5 (seg 0) and ends at index 65 (seg 1) -> INVALID!
    v_cross = loader.view(_tpe(d[65].year, d[65].month, d[65].day, 18, 0), lookback_days=61)
    f_cross, _, _ = compute_momentum_from_view(v_cross, cal, windows=(60,))
    assert not bool(f_cross[0]["is_valid"])
    assert (
        f_cross[0]["exclusion_reason"] == FactorExclusionReason.UNSUPPORTED_CORPORATE_ACTION.value
    )

    # Index 75 -> lookback 60 starts at index 15 (seg 1) and ends at index 75 (seg 1) -> VALID!
    v_after = loader.view(_tpe(d[75].year, d[75].month, d[75].day, 18, 0), lookback_days=61)
    f_after, _, _ = compute_momentum_from_view(v_after, cal, windows=(60,))
    assert bool(f_after[0]["is_valid"])
    assert float(f_after[0]["value"]) == pytest.approx(closes[75] / closes[15] - 1.0, rel=1e-12)

    # 2. Vectorized EXP001B path matches reference identically
    batch = BatchPITDataLoader(storage)
    panel = batch.load_panel(start_date=d[60], end_date=d[80])
    f_vec = compute_momentum_vectorized(panel, windows=(60,), storage=storage)
    df_f = f_vec.result.factors_df
    r_cross = df_f[df_f["date"] == d[65]].iloc[0]
    r_after = df_f[df_f["date"] == d[75]].iloc[0]
    assert not bool(r_cross["is_valid"])
    assert bool(r_after["is_valid"])
    assert float(r_after["value"]) == pytest.approx(closes[75] / closes[15] - 1.0, rel=1e-12)

    l_vec = compute_forward_returns_vectorized(panel, horizons=(5,), benchmark_symbol=None)
    assert l_vec.labels_df.loc[l_vec.labels_df["date"] == d[70], "is_valid"].iloc[0]

    # 3. Direct open-to-open crossing break is INVALID; inside segment 1 is exact
    hp_cross = compute_open_to_open_holding_return(
        px, ca, symbol="3481", entry_date=d[8], exit_date=d[13]
    )
    assert not hp_cross.is_valid
    assert hp_cross.status == HoldingPeriodReturnStatus.UNSUPPORTED_CORPORATE_ACTION.value

    hp_after = compute_open_to_open_holding_return(
        px, ca, symbol="3481", entry_date=d[11], exit_date=d[15]
    )
    assert hp_after.is_valid
    assert hp_after.net_return == pytest.approx(closes[15] / closes[11] - 1.0, rel=1e-12)


def test_validator_market_data_view_and_legacy_migration(tmp_path: Path) -> None:
    """Verify MarketDataView, DataValidator segment checks, and legacy dataset warning."""
    d = _weekdays(date(2024, 6, 3), 4)
    px = pd.DataFrame([_bar("2330", di, 100.0 + i) for i, di in enumerate(d)])
    tr_ok = compute_adjusted_and_total_return_series(px, pd.DataFrame())

    # 1. MarketDataView rejects invalid tri_segment_id vs is_adjustment_valid
    tr_bad = tr_ok.copy()
    tr_bad.loc[0, "tri_segment_id"] = INVALID_TRI_SEGMENT_ID
    with pytest.raises(ValueError, match="tri_segment_id"):
        MarketDataView(
            as_of=_tpe(d[-1].year, d[-1].month, d[-1].day, 18, 0),
            available_at=_tpe(d[-1].year, d[-1].month, d[-1].day, 18, 0),
            prices=px,
            total_return_prices=tr_bad,
            strict_research_scope=True,
        )

    # 2. DataValidator warns on legacy table without tri_segment_id
    cal = TaiwanTradingCalendar.from_trading_days(d)
    validator = DataValidator(cal)
    tr_legacy = tr_ok.drop(columns=["tri_segment_id"])
    leg_issues, _ = validator.validate_dataframe(DatasetName.TOTAL_RETURN_PRICES.value, tr_legacy)
    assert any(i.check == "legacy_unsegmented_total_return_prices" for i in leg_issues)

    # 3. DataValidator errors on non-monotonic segment IDs and fabricated restart return
    tr_non_mono = tr_ok.copy()
    tr_non_mono.loc[0, "tri_segment_id"] = 2
    tr_non_mono.loc[1, "tri_segment_id"] = 1
    tr_non_mono.loc[1, "daily_total_return"] = 0.01
    bad_issues, _ = validator.validate_dataframe(DatasetName.TOTAL_RETURN_PRICES.value, tr_non_mono)
    checks = {i.check for i in bad_issues}
    assert "tri_segment_non_monotonic" in checks
    assert "tri_segment_fabricated_restart_return" in checks

    # 4. Loader rejects legacy table lacking tri_schema_version (forces authoritative PIT rebuild)
    storage = ParquetDuckDBStorage(tmp_path / "legacy_mig")
    storage.write(
        DatasetName.TRADING_CALENDAR.value,
        pd.DataFrame({"date": d, "is_trading_day": True}),
        tier=StorageTier.PROCESSED,
    )
    storage.write(
        DatasetName.SECURITY_MASTER.value,
        pd.DataFrame([_sm_row("2330", d[0])]),
        tier=StorageTier.PROCESSED,
    )
    storage.write(DatasetName.DAILY_PRICES.value, px, tier=StorageTier.PROCESSED)
    storage.write(
        DatasetName.TOTAL_RETURN_PRICES.value,
        tr_legacy,
        metadata={"source": "twquant_adjustments", "daily_prices_version": "v0001"},
        tier=StorageTier.PROCESSED,
    )
    loader = PointInTimeDataLoader(storage, cal, strict_research_scope=True)
    assert not loader._is_materialized_tr_pit_compatible(
        _tpe(d[-1].year, d[-1].month, d[-1].day, 18, 0), d[-1]
    )

    migrate_total_return_prices_to_segmented(storage, cal, require_coverage=False)
    rec = storage.get_version_record(
        DatasetName.TOTAL_RETURN_PRICES.value, tier=StorageTier.PROCESSED
    )
    assert rec.metadata["tri_schema_version"] == TRI_SEGMENT_SCHEMA_VERSION
    assert "tri_segment_id" in storage.get_columns(
        DatasetName.TOTAL_RETURN_PRICES.value, tier=StorageTier.PROCESSED
    )
