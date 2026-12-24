"""Golden financial reference tests & Phase 1.2B regression tests.

Covers all Section 10 Golden Reference Cases (A through G) using independently
hand-calculated expected values, plus:
- Future corporate action mutation & announced-future-event non-contamination
- Multi-provider event deduplication (no double counting)
- Point-in-time event revision resolution
- Missing ex-date prices (typhoon closure postponement & halt day)
- Unsupported event handling (capital reduction without terms, rights issue, merger)
- Verified capital reduction exact math (Innolux 3481 12% cash refund verification)
- Incremental vs full recalculation parity (including late-arriving revisions)
- Same-day event ordering invariance
- Research-market scope isolation & strict legacy-bypass prevention
- Daily valuation status semantics (VALID, ZERO, NEGATIVE, MISSING, INVALID_DENOMINATOR, N/A)
- Offline CLI inspection tests (inspect-actions, inspect-prices, inspect-valuations)
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from typer.testing import CliRunner

from twquant.cli import app
from twquant.data.adjustments import (
    PriceAdjustmentStatus,
    compute_adjusted_and_total_return_series,
    compute_incremental_adjusted_and_total_return,
    compute_single_day_gross_return,
    compute_tri_window_return,
)
from twquant.data.calendar import TaiwanTradingCalendar
from twquant.data.corporate_actions import (
    CorporateActionEventType,
    CorporateActionValidationStatus,
    ValuationMetricStatus,
    classify_valuation_metric,
    compute_event_id,
    deduplicate_corporate_actions,
    infer_split_ratio_from_reference_prices,
)
from twquant.data.loader import PointInTimeDataLoader
from twquant.data.providers import FinMindProvider, TPExProvider, TWSEProvider
from twquant.data.schemas import DatasetName, StorageTier
from twquant.data.storage import ParquetDuckDBStorage
from twquant.data.sync import DataSyncPipeline
from twquant.data.validator import DataValidator, ValidationSeverity, ValidationStatus
from twquant.domain import TAIPEI_TZ, MarketDataView


def _make_prices(
    symbol: str,
    dates_and_closes: list[tuple[date, float]],
    *,
    market: str = "TWSE",
    research_eligible: bool = True,
) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    for d, c in dates_and_closes:
        is_nan = pd.isna(c)
        rows.append(
            {
                "date": d,
                "symbol": symbol,
                "open": float("nan") if is_nan else c,
                "high": float("nan") if is_nan else c,
                "low": float("nan") if is_nan else c,
                "close": float("nan") if is_nan else float(c),
                "volume": 0 if is_nan else 100_000,
                "turnover": 0.0 if is_nan else float(c) * 100_000,
                "currency": "TWD",
                "market": market,
                "research_eligible": research_eligible,
                "available_at": datetime(d.year, d.month, d.day, 13, 30, tzinfo=TAIPEI_TZ),
            }
        )
    return pd.DataFrame(rows)


def _make_action(
    symbol: str,
    event_type: str,
    ex_date: date,
    *,
    cash: float | None = 0.0,
    ratio: float | None = 1.0,
    available_at: datetime | None = None,
    announcement_at: datetime | None = None,
    payment_date: date | None = None,
    source: str = "twse",
    revision: int = 0,
    validation_status: str = CorporateActionValidationStatus.VERIFIED.value,
) -> dict[str, Any]:
    avail = available_at or datetime(
        ex_date.year, ex_date.month, ex_date.day, 9, 0, tzinfo=TAIPEI_TZ
    )
    return {
        "event_id": compute_event_id(symbol, event_type, ex_date),
        "symbol": symbol,
        "event_type": event_type,
        "action_type": event_type,
        "announcement_at": announcement_at if announcement_at is not None else pd.NaT,
        "available_at": avail,
        "effective_date": ex_date,
        "ex_date": ex_date,
        "payment_date": payment_date,
        "cash_per_old_share": float("nan") if cash is None else float(cash),
        "shares_after_per_old_share": float("nan") if ratio is None else float(ratio),
        "cash_per_share": float("nan") if cash is None else float(cash),
        "share_ratio": float("nan") if ratio is None else float(ratio),
        "currency": "TWD",
        "source": source,
        "source_event_id": f"{symbol}:{ex_date.isoformat()}:{event_type}:{revision}",
        "revision": revision,
        "validation_status": validation_status,
        "notes": None,
    }


# =====================================================================
# GOLDEN FINANCIAL REFERENCE TESTS (Cases A through G)
# Independent hand-calculated expected values (NOT from production code)
# =====================================================================


def test_golden_case_a_no_corporate_action() -> None:
    """Case A: 100 -> 105, no corporate action -> expected gross return = 1.05."""
    d0, d1 = date(2024, 6, 3), date(2024, 6, 4)
    prices = _make_prices("TEST", [(d0, 100.0), (d1, 105.0)])
    res = compute_adjusted_and_total_return_series(prices, None, base_index=100.0)

    assert len(res) == 2
    assert res.loc[1, "raw_close"] == pytest.approx(105.0)
    assert res.loc[1, "adj_close"] == pytest.approx(105.0)
    assert 1.0 + res.loc[1, "daily_total_return"] == pytest.approx(1.05, rel=1e-12)
    assert res.loc[1, "total_return_index"] == pytest.approx(105.0, rel=1e-12)
    # Raw DataFrame untouched
    assert prices.loc[1, "close"] == pytest.approx(105.0)


def test_golden_case_b_cash_dividend() -> None:
    """Case B: 100 -> 95, cash dividend = 5 -> expected gross return = 1.00."""
    d0, d1 = date(2024, 6, 3), date(2024, 6, 4)
    prices = _make_prices("TEST", [(d0, 100.0), (d1, 95.0)])
    actions = pd.DataFrame(
        [
            _make_action(
                "TEST", CorporateActionEventType.CASH_DIVIDEND.value, d1, cash=5.0, ratio=1.0
            )
        ]
    )
    res = compute_adjusted_and_total_return_series(prices, actions, base_index=100.0)

    assert res.loc[1, "raw_close"] == pytest.approx(95.0)
    assert res.loc[1, "adj_close"] == pytest.approx(95.0)  # split-adjusted excludes cash dividend
    assert res.loc[1, "cash_distribution"] == pytest.approx(5.0)
    assert 1.0 + res.loc[1, "daily_total_return"] == pytest.approx(1.00, rel=1e-12)
    assert res.loc[1, "total_return_index"] == pytest.approx(100.0, rel=1e-12)


def test_golden_case_c_stock_split() -> None:
    """Case C: 200 -> 50, split ratio = 4 -> expected gross return = 1.00."""
    d0, d1 = date(2025, 6, 10), date(2025, 6, 18)
    prices = _make_prices("TEST", [(d0, 200.0), (d1, 50.0)])
    actions = pd.DataFrame(
        [_make_action("TEST", CorporateActionEventType.STOCK_SPLIT.value, d1, cash=0.0, ratio=4.0)]
    )
    res = compute_adjusted_and_total_return_series(prices, actions, base_index=100.0)

    assert res.loc[1, "raw_close"] == pytest.approx(50.0)
    assert res.loc[1, "share_adj_factor"] == pytest.approx(4.0)
    assert res.loc[1, "adj_close"] == pytest.approx(200.0)
    assert 1.0 + res.loc[1, "daily_total_return"] == pytest.approx(1.00, rel=1e-12)
    assert res.loc[1, "total_return_index"] == pytest.approx(100.0, rel=1e-12)


def test_golden_case_d_reverse_split() -> None:
    """Case D: 10 -> 100, share ratio = 0.1 -> expected gross return = 1.00."""
    d0, d1 = date(2024, 12, 10), date(2024, 12, 11)
    prices = _make_prices("TEST", [(d0, 10.0), (d1, 100.0)])
    actions = pd.DataFrame(
        [
            _make_action(
                "TEST", CorporateActionEventType.REVERSE_SPLIT.value, d1, cash=0.0, ratio=0.1
            )
        ]
    )
    res = compute_adjusted_and_total_return_series(prices, actions, base_index=100.0)

    assert res.loc[1, "raw_close"] == pytest.approx(100.0)
    assert res.loc[1, "adj_close"] == pytest.approx(10.0)
    assert 1.0 + res.loc[1, "daily_total_return"] == pytest.approx(1.00, rel=1e-12)
    assert res.loc[1, "total_return_index"] == pytest.approx(100.0, rel=1e-12)


def test_golden_case_e_stock_dividend() -> None:
    """Case E: 110 -> 100, stock dividend share ratio = 1.1 -> expected gross return = 1.00."""
    d0, d1 = date(2024, 7, 23), date(2024, 7, 26)
    prices = _make_prices("TEST", [(d0, 110.0), (d1, 100.0)])
    actions = pd.DataFrame(
        [
            _make_action(
                "TEST", CorporateActionEventType.STOCK_DIVIDEND.value, d1, cash=0.0, ratio=1.1
            )
        ]
    )
    res = compute_adjusted_and_total_return_series(prices, actions, base_index=100.0)

    assert res.loc[1, "raw_close"] == pytest.approx(100.0)
    assert res.loc[1, "adj_close"] == pytest.approx(110.0)
    assert 1.0 + res.loc[1, "daily_total_return"] == pytest.approx(1.00, rel=1e-12)
    assert res.loc[1, "total_return_index"] == pytest.approx(100.0, rel=1e-12)


def test_golden_case_f_combined_dividend_and_split() -> None:
    """Case F: 100 -> 24, ratio = 4, cash per old share = 4 -> gross return = 1.00."""
    d0, d1 = date(2024, 7, 1), date(2024, 7, 2)
    prices = _make_prices("TEST", [(d0, 100.0), (d1, 24.0)])
    actions = pd.DataFrame(
        [
            _make_action(
                "TEST", CorporateActionEventType.CASH_DIVIDEND.value, d1, cash=4.0, ratio=1.0
            ),
            _make_action(
                "TEST", CorporateActionEventType.STOCK_SPLIT.value, d1, cash=0.0, ratio=4.0
            ),
        ]
    )
    res = compute_adjusted_and_total_return_series(prices, actions, base_index=100.0)

    assert res.loc[1, "raw_close"] == pytest.approx(24.0)
    assert res.loc[1, "share_adj_factor"] == pytest.approx(4.0)
    assert res.loc[1, "cash_distribution"] == pytest.approx(4.0)
    assert res.loc[1, "adj_close"] == pytest.approx(96.0)
    assert 1.0 + res.loc[1, "daily_total_return"] == pytest.approx(1.00, rel=1e-12)
    assert res.loc[1, "total_return_index"] == pytest.approx(100.0, rel=1e-12)


def test_golden_case_g_multiday_total_return_index() -> None:
    """Case G: 100 -> 95 -> 100, cash dividend = 5 on day 2, start TRI = 100.
    Expected final TRI = 105.26315789473684.
    """
    d0, d1, d2 = date(2024, 6, 3), date(2024, 6, 4), date(2024, 6, 5)
    prices = _make_prices("TEST", [(d0, 100.0), (d1, 95.0), (d2, 100.0)])
    actions = pd.DataFrame(
        [
            _make_action(
                "TEST", CorporateActionEventType.CASH_DIVIDEND.value, d1, cash=5.0, ratio=1.0
            )
        ]
    )
    res = compute_adjusted_and_total_return_series(prices, actions, base_index=100.0)

    assert res.loc[0, "total_return_index"] == pytest.approx(100.0, rel=1e-14)
    assert res.loc[1, "total_return_index"] == pytest.approx(100.0, rel=1e-14)
    assert res.loc[2, "total_return_index"] == pytest.approx(105.26315789473684, rel=1e-14)


# =====================================================================
# PIT, DEDUPLICATION, REVISION, ORDERING, MISSING, UNSUPPORTED, SCOPE
# =====================================================================


def test_future_event_mutation_and_announced_future_event_non_contamination() -> None:
    """1. Adding/mutating a future corporate action leaves historical as_of results identical.
    2. An announced future event (available_at <= as_of, ex_date > as_of.date()) is visible
       as information but MUST NOT affect realized returns before its ex_date.
    """
    days = [date(2024, 6, 3), date(2024, 6, 4), date(2024, 6, 5), date(2024, 6, 6)]
    prices = _make_prices(
        "2330", [(days[0], 100.0), (days[1], 102.0), (days[2], 101.0), (days[3], 97.0)]
    )

    as_of_hist = datetime(2024, 6, 4, 18, 0, tzinfo=TAIPEI_TZ)

    # Announced on June 3 for future ex_date June 6
    announced_future = _make_action(
        "2330",
        CorporateActionEventType.CASH_DIVIDEND.value,
        days[3],
        cash=4.0,
        available_at=datetime(2024, 6, 3, 18, 0, tzinfo=TAIPEI_TZ),
    )
    # Unannounced mutation arriving later on June 5
    future_split = _make_action(
        "2330",
        CorporateActionEventType.STOCK_SPLIT.value,
        days[3],
        cash=0.0,
        ratio=4.0,
        available_at=datetime(2024, 6, 5, 18, 0, tzinfo=TAIPEI_TZ),
    )

    tr_base = compute_adjusted_and_total_return_series(prices, None, as_of=as_of_hist)
    tr_with_announced = compute_adjusted_and_total_return_series(
        prices, pd.DataFrame([announced_future]), as_of=as_of_hist
    )
    tr_with_mutated = compute_adjusted_and_total_return_series(
        prices, pd.DataFrame([announced_future, future_split]), as_of=as_of_hist
    )

    pd.testing.assert_frame_equal(tr_base, tr_with_announced)
    pd.testing.assert_frame_equal(tr_base, tr_with_mutated)
    # Verify announced future event IS visible in deduplicate_corporate_actions at as_of_hist
    visible = deduplicate_corporate_actions(
        pd.DataFrame([announced_future, future_split]), as_of=as_of_hist
    )
    assert len(visible) == 1
    assert visible.loc[0, "ex_date"] == days[3]


def test_event_duplication_across_providers_never_double_counted() -> None:
    """Identical corporate action reported by FinMind and TWSE is deduplicated (official wins)."""
    d0, d1 = date(2024, 3, 15), date(2024, 3, 18)
    prices = _make_prices("2330", [(d0, 753.0), (d1, 764.0)])
    ca_df = pd.DataFrame(
        [
            _make_action(
                "2330",
                CorporateActionEventType.CASH_DIVIDEND.value,
                d1,
                cash=3.50,
                source="finmind",
                available_at=datetime(2024, 3, 1, 18, 54, tzinfo=TAIPEI_TZ),
            ),
            _make_action(
                "2330",
                CorporateActionEventType.CASH_DIVIDEND.value,
                d1,
                cash=3.499789,
                source="twse",
                available_at=datetime(2024, 3, 1, 18, 54, tzinfo=TAIPEI_TZ),
            ),
        ]
    )
    deduped = deduplicate_corporate_actions(ca_df)
    assert len(deduped) == 1
    assert deduped.loc[0, "source"] == "twse"
    assert deduped.loc[0, "cash_per_old_share"] == pytest.approx(3.499789)

    res = compute_adjusted_and_total_return_series(prices, ca_df)
    # NOT 3.50 + 3.499789 = 6.999789!
    assert res.loc[1, "cash_distribution"] == pytest.approx(3.499789)


def test_event_revision_pit_isolation_in_storage_and_loader(tmp_path: Path) -> None:
    """Earlier as_of sees revision=0; later as_of sees revision=1 (no future revision leak)."""
    d0, d1 = date(2024, 6, 3), date(2024, 6, 4)
    cal = TaiwanTradingCalendar.from_trading_days([date(2024, 5, 2), d0, d1])
    storage = ParquetDuckDBStorage(tmp_path)

    rev0 = _make_action(
        "2330",
        CorporateActionEventType.CASH_DIVIDEND.value,
        d1,
        cash=3.0,
        revision=0,
        source="finmind",
        available_at=datetime(2024, 5, 1, 18, 0, tzinfo=TAIPEI_TZ),
    )
    rev1 = _make_action(
        "2330",
        CorporateActionEventType.CASH_DIVIDEND.value,
        d1,
        cash=3.5,
        revision=1,
        source="finmind",
        available_at=datetime(2024, 5, 10, 18, 0, tzinfo=TAIPEI_TZ),
    )

    storage.upsert_incremental(
        DatasetName.DAILY_PRICES.value, _make_prices("2330", [(d0, 100.0), (d1, 96.5)])
    )
    storage.upsert_incremental(DatasetName.CORPORATE_ACTIONS.value, pd.DataFrame([rev0]))
    storage.upsert_incremental(DatasetName.CORPORATE_ACTIONS.value, pd.DataFrame([rev1]))

    # Both revisions preserved in PROCESSED Parquet
    stored_ca = storage.read(DatasetName.CORPORATE_ACTIONS.value, tier=StorageTier.PROCESSED)
    assert len(stored_ca) == 2

    loader = PointInTimeDataLoader(storage, cal)
    v_early = loader.view(datetime(2024, 5, 5, 18, 0, tzinfo=TAIPEI_TZ))
    assert len(v_early.corporate_actions) == 1
    assert v_early.corporate_actions[0].revision == 0
    assert v_early.corporate_actions[0].cash_per_old_share == pytest.approx(3.0)

    v_late = loader.view(datetime(2024, 5, 15, 18, 0, tzinfo=TAIPEI_TZ))
    assert len(v_late.corporate_actions) == 1
    assert v_late.corporate_actions[0].revision == 1
    assert v_late.corporate_actions[0].cash_per_old_share == pytest.approx(3.5)


def test_missing_ex_date_price_typhoon_postponement_and_halt_day() -> None:
    """1. Ex-date falling on typhoon closure applies cleanly on next trading day (2884 pattern).
    2. Halted NaN close on ex-date flags MISSING_EX_DATE_PRICE without losing the pending event.
    """
    # Typhoon closure on 2024-07-24 & 2024-07-25 -> trades 07-23 and 07-26
    prices_typhoon = _make_prices("2884", [(date(2024, 7, 23), 29.80), (date(2024, 7, 26), 27.00)])
    ca_typhoon = pd.DataFrame(
        [
            _make_action(
                "2884",
                CorporateActionEventType.CASH_DIVIDEND.value,
                date(2024, 7, 25),
                cash=1.20,
                ratio=1.0,
            ),
            _make_action(
                "2884",
                CorporateActionEventType.STOCK_DIVIDEND.value,
                date(2024, 7, 25),
                cash=0.0,
                ratio=1.020033197,
            ),
        ]
    )
    res = compute_adjusted_and_total_return_series(prices_typhoon, ca_typhoon)
    expected_gross = (27.00 * 1.020033197 + 1.20) / 29.80
    assert 1.0 + res.loc[1, "daily_total_return"] == pytest.approx(expected_gross, rel=1e-12)
    assert res.loc[1, "adjustment_status"] == PriceAdjustmentStatus.VALID.value

    # Halt (NaN close) on ex-date, then resumes next day
    d0, d1, d2 = date(2024, 8, 1), date(2024, 8, 2), date(2024, 8, 5)
    prices_halt = _make_prices("9001", [(d0, 100.0), (d1, float("nan")), (d2, 95.0)])
    ca_halt = pd.DataFrame(
        [_make_action("9001", CorporateActionEventType.CASH_DIVIDEND.value, d1, cash=5.0)]
    )
    res_halt = compute_adjusted_and_total_return_series(prices_halt, ca_halt)
    assert res_halt.loc[1, "adjustment_status"] == PriceAdjustmentStatus.MISSING_EX_DATE_PRICE.value
    assert pd.isna(res_halt.loc[1, "daily_total_return"])
    # Resumption on d2 captures the pending d1 dividend relative to d0=100.0 -> (95+5)/100 = 1.00
    assert res_halt.loc[2, "adjustment_status"] == PriceAdjustmentStatus.VALID.value
    assert 1.0 + res_halt.loc[2, "daily_total_return"] == pytest.approx(1.00, rel=1e-12)


def test_unsupported_corporate_actions_and_verified_capital_reduction() -> None:
    """Unsupported events (incomplete capital reduction, rights issue, merger) flag
    UNSUPPORTED_CORPORATE_ACTION and emit NaN returns instead of artificial price jumps.
    Verified capital reduction with explicit terms computes exact wealth-preserving return.
    """
    d0, d1, d2 = date(2024, 8, 14), date(2024, 8, 26), date(2024, 8, 27)
    prices = _make_prices("3481", [(d0, 14.55), (d1, 16.65), (d2, 15.90)])

    # A. Incomplete capital reduction (like TWTAUU / FinMind without terms)
    ca_incomplete = pd.DataFrame(
        [
            _make_action(
                "3481",
                CorporateActionEventType.CAPITAL_REDUCTION.value,
                d1,
                cash=None,
                ratio=None,
                validation_status=CorporateActionValidationStatus.UNSUPPORTED_MISSING_TERMS.value,
            )
        ]
    )
    res_inc = compute_adjusted_and_total_return_series(prices, ca_incomplete)
    assert res_inc.loc[0, "adjustment_status"] == PriceAdjustmentStatus.VALID.value
    assert int(res_inc.loc[0, "tri_segment_id"]) == 0
    assert (
        res_inc.loc[1, "adjustment_status"]
        == PriceAdjustmentStatus.UNSUPPORTED_CORPORATE_ACTION.value
    )
    assert bool(res_inc.loc[1, "is_adjustment_valid"]) is False
    assert int(res_inc.loc[1, "tri_segment_id"]) == -1
    assert pd.isna(res_inc.loc[1, "daily_total_return"])
    assert pd.isna(res_inc.loc[1, "total_return_index"])
    # Segmented contract (EXP002A.1): d2 starts segment 1 at 100.0 without fabricated return
    assert res_inc.loc[2, "adjustment_status"] == PriceAdjustmentStatus.VALID.value
    assert bool(res_inc.loc[2, "is_adjustment_valid"]) is True
    assert int(res_inc.loc[2, "tri_segment_id"]) == 1
    assert res_inc.loc[2, "total_return_index"] == pytest.approx(100.0)
    assert pd.isna(res_inc.loc[2, "daily_total_return"])
    assert pd.isna(res_inc.loc[2, "tr_open_exit"])
    _, cross_ok, cross_reason = compute_tri_window_return(
        res_inc.loc[0, "total_return_index"],
        res_inc.loc[2, "total_return_index"],
        res_inc.loc[0, "tri_segment_id"],
        res_inc.loc[2, "tri_segment_id"],
    )
    assert cross_ok is False
    assert cross_reason == "CROSS_SEGMENT_DISCONTINUITY"
    assert res_inc.loc[1, "raw_close"] == pytest.approx(16.65)  # Raw untouched

    # Legacy permanent-invalidation mode remains explicitly opt-in
    res_legacy = compute_adjusted_and_total_return_series(
        prices, ca_incomplete, allow_segment_recovery=False
    )
    assert pd.isna(res_legacy.loc[2, "total_return_index"])
    assert not bool(res_legacy.loc[2, "is_adjustment_valid"])

    # B. Rights issue -> UNSUPPORTED_CORPORATE_ACTION
    ca_rights = pd.DataFrame(
        [
            _make_action(
                "3481",
                CorporateActionEventType.RIGHTS_ISSUE.value,
                d1,
                cash=0.0,
                ratio=1.0,
                validation_status=CorporateActionValidationStatus.UNSUPPORTED_EVENT_TYPE.value,
            )
        ]
    )
    res_rights = compute_adjusted_and_total_return_series(prices, ca_rights)
    assert (
        res_rights.loc[1, "adjustment_status"]
        == PriceAdjustmentStatus.UNSUPPORTED_CORPORATE_ACTION.value
    )

    # C. Verified capital reduction with explicit terms (3481: 1.20 TWD refund, 0.88 share ratio)
    ca_verified = pd.DataFrame(
        [
            _make_action(
                "3481",
                CorporateActionEventType.CAPITAL_REDUCTION.value,
                d1,
                cash=1.20,
                ratio=0.88,
                validation_status=CorporateActionValidationStatus.VERIFIED.value,
            )
        ]
    )
    res_ver = compute_adjusted_and_total_return_series(prices, ca_verified)
    expected_gross = (16.65 * 0.88 + 1.20) / 14.55  # 15.852 / 14.55 = 1.089484536...
    assert res_ver.loc[1, "adjustment_status"] == PriceAdjustmentStatus.VALID.value
    assert 1.0 + res_ver.loc[1, "daily_total_return"] == pytest.approx(expected_gross, rel=1e-12)


def test_incremental_vs_full_recalculation_parity_and_late_revision() -> None:
    """Incremental calculation matches full calculation bit-for-bit, including late revisions."""
    days = [date(2024, 6, 3) + timedelta(days=i) for i in range(6)]
    prices_full = _make_prices(
        "2330",
        [
            (days[0], 100.0),
            (days[1], 102.0),
            (days[2], 98.0),
            (days[3], 101.0),
            (days[4], 50.5),
            (days[5], 52.0),
        ],
    )
    ca_initial = pd.DataFrame(
        [_make_action("2330", CorporateActionEventType.CASH_DIVIDEND.value, days[2], cash=4.0)]
    )
    ca_with_split = pd.concat(
        [
            ca_initial,
            pd.DataFrame(
                [
                    _make_action(
                        "2330", CorporateActionEventType.STOCK_SPLIT.value, days[4], ratio=2.0
                    )
                ]
            ),
        ],
        ignore_index=True,
    )

    # Compute first 4 days, then extend incrementally to 6 days with new split on day 4
    first_chunk = compute_adjusted_and_total_return_series(prices_full.iloc[:4], ca_initial)
    inc_result = compute_incremental_adjusted_and_total_return(
        first_chunk, prices_full, ca_with_split
    )
    full_result = compute_adjusted_and_total_return_series(prices_full, ca_with_split)
    pd.testing.assert_frame_equal(inc_result, full_result)

    # Now arrive a late revision for day 2 dividend (cash 4.0 -> 4.5, revision=1)
    ca_revised = pd.concat(
        [
            ca_with_split,
            pd.DataFrame(
                [
                    _make_action(
                        "2330",
                        CorporateActionEventType.CASH_DIVIDEND.value,
                        days[2],
                        cash=4.5,
                        revision=1,
                    )
                ]
            ),
        ],
        ignore_index=True,
    )
    inc_revised = compute_incremental_adjusted_and_total_return(inc_result, prices_full, ca_revised)
    full_revised = compute_adjusted_and_total_return_series(prices_full, ca_revised)
    pd.testing.assert_frame_equal(inc_revised, full_revised)


def test_event_ordering_invariance_and_market_scope_isolation() -> None:
    """1. Input row order of same-day combined events does not alter results.
    2. Out-of-scope market observations are excluded from derived series, and
       strict_research_scope=True blocks legacy frames lacking eligibility metadata.
    """
    d0, d1 = date(2024, 7, 1), date(2024, 7, 2)
    prices = pd.concat(
        [
            _make_prices("2884", [(d0, 100.0), (d1, 24.0)], market="TWSE", research_eligible=True),
            _make_prices(
                "1563", [(d0, 70.0), (d1, 71.0)], market="UNKNOWN", research_eligible=False
            ),
        ],
        ignore_index=True,
    )
    ev_cash = _make_action("2884", CorporateActionEventType.CASH_DIVIDEND.value, d1, cash=4.0)
    ev_split = _make_action("2884", CorporateActionEventType.STOCK_SPLIT.value, d1, ratio=4.0)

    res_a = compute_adjusted_and_total_return_series(prices, pd.DataFrame([ev_cash, ev_split]))
    res_b = compute_adjusted_and_total_return_series(prices, pd.DataFrame([ev_split, ev_cash]))
    pd.testing.assert_frame_equal(res_a, res_b)
    assert set(res_a["symbol"]) == {"2884"}  # 1563 UNKNOWN/ineligible excluded!

    # Strict mode rejects legacy DataFrame lacking research_eligible/market
    legacy_prices = prices.drop(columns=["market", "research_eligible"])
    with pytest.raises(ValueError, match="missing required research-scope metadata"):
        compute_adjusted_and_total_return_series(
            legacy_prices, None, require_eligibility_metadata=True
        )
    with pytest.raises(ValueError, match="lacks required research-scope metadata"):
        MarketDataView(
            as_of=datetime(2024, 7, 2, 18, 0, tzinfo=TAIPEI_TZ),
            available_at=datetime(2024, 7, 2, 13, 30, tzinfo=TAIPEI_TZ),
            prices=legacy_prices,
            strict_research_scope=True,
        )


def test_valuation_status_semantics_and_provider_parsers() -> None:
    """Verify valuation status distinctions across FinMind, TWSE, and TPEx parsers."""
    # Missing, Zero, Negative PE (preserved!), Invalid Denominator, ETF Not Applicable
    assert classify_valuation_metric(None, metric="pe") == (
        pytest.approx(float("nan"), nan_ok=True),
        ValuationMetricStatus.MISSING.value,
    )
    v_zero, st_zero = classify_valuation_metric(0.0, metric="dividend_yield", source="finmind")
    assert v_zero == 0.0 and st_zero == ValuationMetricStatus.ZERO.value

    v_neg, st_neg = classify_valuation_metric(-12.5, metric="pe", source="custom")
    assert v_neg == pytest.approx(-12.5) and st_neg == ValuationMetricStatus.NEGATIVE.value

    v_fm_zero_pe, st_fm_zero_pe = classify_valuation_metric(0.0, metric="pe", source="finmind")
    assert (
        pd.isna(v_fm_zero_pe) and st_fm_zero_pe == ValuationMetricStatus.INVALID_DENOMINATOR.value
    )

    v_twse_dash, st_twse_dash = classify_valuation_metric("-", metric="pe", source="twse")
    assert pd.isna(v_twse_dash) and st_twse_dash == ValuationMetricStatus.INVALID_DENOMINATOR.value

    v_etf, st_etf = classify_valuation_metric(None, metric="pe", security_type="etf")
    assert pd.isna(v_etf) and st_etf == ValuationMetricStatus.NOT_APPLICABLE.value

    # Split ratio inference (0050 1-for-4, 00632R 7-for-1 reverse, ambiguous rejected)
    t_fwd, r_fwd, st_fwd = infer_split_ratio_from_reference_prices(188.65, 47.16, "分割")
    assert t_fwd == CorporateActionEventType.STOCK_SPLIT.value
    assert r_fwd == pytest.approx(4.0)
    assert st_fwd == CorporateActionValidationStatus.INFERRED_FROM_REFERENCE_PRICE.value

    t_rev, r_rev, st_rev = infer_split_ratio_from_reference_prices(3.28, 22.96, "反分割")
    assert t_rev == CorporateActionEventType.REVERSE_SPLIT.value
    assert r_rev == pytest.approx(1.0 / 7.0)
    assert st_rev == CorporateActionValidationStatus.INFERRED_FROM_REFERENCE_PRICE.value

    _, r_amb, st_amb = infer_split_ratio_from_reference_prices(100.0, 37.12, "分割")
    assert r_amb is None
    assert st_amb == CorporateActionValidationStatus.UNSUPPORTED_MISSING_TERMS.value

    # FinMind Taiwan stock dividend par-value conversion (2884 0.20033197 TWD with verified
    # 10.0 TWD par -> 1.020033197; without par-value evidence -> UNSUPPORTED_MISSING_TERMS!)
    raw_2884_div = [
        {
            "stock_id": "2884",
            "year": "112年",
            "CashEarningsDistribution": 1.2,
            "CashStatutorySurplus": 0.0,
            "CashExDividendTradingDate": "2024-07-25",
            "CashDividendPaymentDate": "2024-08-29",
            "StockEarningsDistribution": 0.20033197,
            "StockStatutorySurplus": 0.0,
            "StockExDividendTradingDate": "2024-07-25",
            "AnnouncementDate": "2024-07-08",
            "AnnouncementTime": "18:00:33",
        }
    ]
    div_df = FinMindProvider._parse_dividends(raw_2884_div, par_values={"2884": 10.0})
    assert len(div_df) == 2
    cash_row = div_df[div_df["event_type"] == "CASH_DIVIDEND"].iloc[0]
    stock_row = div_df[div_df["event_type"] == "STOCK_DIVIDEND"].iloc[0]
    assert cash_row["cash_per_old_share"] == pytest.approx(1.2)
    assert stock_row["shares_after_per_old_share"] == pytest.approx(1.020033197)
    assert stock_row["validation_status"] == CorporateActionValidationStatus.VERIFIED.value

    div_df_no_par = FinMindProvider._parse_dividends(raw_2884_div)
    stock_no_par = div_df_no_par[div_df_no_par["event_type"] == "STOCK_DIVIDEND"].iloc[0]
    assert pd.isna(stock_no_par["shares_after_per_old_share"])
    assert (
        stock_no_par["validation_status"]
        == CorporateActionValidationStatus.UNSUPPORTED_MISSING_TERMS.value
    )

    # TPEx exDailyQ bonus_per_1000 parsing & TWSE BWIBBU '-' parsing
    class _StubHttp:
        def __init__(self, payload: Any) -> None:
            self._payload = payload

        def get_json(
            self, url: str, params: Any = None, headers: Any = None, timeout: float = 30.0
        ) -> Any:
            return self._payload

    tpex_ca = TPExProvider(
        http_client=_StubHttp(
            {
                "tables": [
                    {
                        "data": [
                            [
                                "113/07/18",
                                "6488",
                                "環球晶",
                                "576.00",
                                "565.00",
                                "0",
                                "11.0",
                                "11.0",
                                "除息",
                                "621",
                                "509",
                                "565",
                                "565",
                                "11.00000000",
                                "50.00000000",
                            ]
                        ]
                    }
                ]
            }
        )
    ).fetch_ex_right_dividend(date(2024, 7, 1), date(2024, 7, 31), ["6488"])
    assert len(tpex_ca) == 2
    assert tpex_ca[tpex_ca["event_type"] == "STOCK_DIVIDEND"].iloc[0][
        "shares_after_per_old_share"
    ] == pytest.approx(1.05)

    twse_val = TWSEProvider(
        http_client=_StubHttp(
            {"stat": "OK", "data": [["113年06月03日", "0.00", 111, "-", "0.55", "113/1"]]}
        )
    ).fetch_valuations(date(2024, 6, 3), date(2024, 6, 3), ["3481"])
    assert pd.isna(twse_val.loc[0, "pe"])
    assert twse_val.loc[0, "pe_status"] == ValuationMetricStatus.INVALID_DENOMINATOR.value
    assert twse_val.loc[0, "dividend_yield"] == 0.0
    assert twse_val.loc[0, "dividend_yield_status"] == ValuationMetricStatus.ZERO.value


def test_cli_inspect_actions_prices_valuations_and_validation_offline(tmp_path: Path) -> None:
    """Offline end-to-end test of CLI inspect-actions, inspect-prices, inspect-valuations."""
    d0, d1, d2 = date(2024, 6, 3), date(2024, 6, 4), date(2024, 6, 5)
    cal_df = pd.DataFrame(
        [
            {"date": d0, "is_trading_day": True, "market": "TWSE", "note": ""},
            {"date": d1, "is_trading_day": True, "market": "TWSE", "note": ""},
            {"date": d2, "is_trading_day": True, "market": "TWSE", "note": ""},
        ]
    )
    meta = {
        "source": "stub",
        "source_version": "v1",
        "fetched_at": datetime(2024, 6, 5, 18, 0, tzinfo=TAIPEI_TZ).isoformat(),
    }
    storage = ParquetDuckDBStorage(tmp_path)
    storage.upsert_incremental(DatasetName.TRADING_CALENDAR.value, cal_df, metadata=meta)
    storage.upsert_incremental(
        DatasetName.DAILY_PRICES.value,
        _make_prices("2330", [(d0, 100.0), (d1, 95.0), (d2, 100.0)]),
        metadata=meta,
    )
    storage.upsert_incremental(
        DatasetName.CORPORATE_ACTIONS.value,
        pd.DataFrame(
            [_make_action("2330", CorporateActionEventType.CASH_DIVIDEND.value, d1, cash=5.0)]
        ),
        metadata=meta,
    )
    storage.upsert_incremental(
        DatasetName.VALUATIONS.value,
        pd.DataFrame(
            [
                {
                    "date": d0,
                    "symbol": "2330",
                    "pe": 25.0,
                    "pb": 6.0,
                    "dividend_yield": 1.5,
                    "pe_status": ValuationMetricStatus.VALID.value,
                    "pb_status": ValuationMetricStatus.VALID.value,
                    "dividend_yield_status": ValuationMetricStatus.VALID.value,
                    "market": "TWSE",
                    "research_eligible": True,
                    "source": "stub",
                    "available_at": datetime(2024, 6, 3, 13, 30, tzinfo=TAIPEI_TZ),
                }
            ]
        ),
        metadata=meta,
    )

    cal = TaiwanTradingCalendar.from_trading_days([d0, d1, d2])
    pipe = DataSyncPipeline(FinMindProvider(), storage, cal)
    pipe.build_total_return_prices(incremental=False)

    runner = CliRunner()
    res_act = runner.invoke(
        app, ["inspect-actions", "--symbol", "2330", "--data-path", str(tmp_path)]
    )
    assert res_act.exit_code == 0, res_act.output
    assert "CASH_DIVIDEND" in res_act.output

    res_px = runner.invoke(
        app,
        [
            "inspect-prices",
            "--symbol",
            "2330",
            "--start",
            "2024-06-03",
            "--end",
            "2024-06-05",
            "--data-path",
            str(tmp_path),
        ],
    )
    assert res_px.exit_code == 0, res_px.output
    assert "105.263158" in res_px.output
    assert "VALID" in res_px.output

    res_val = runner.invoke(
        app, ["inspect-valuations", "--symbol", "2330", "--data-path", str(tmp_path)]
    )
    assert res_val.exit_code == 0, res_val.output
    assert "25.0" in res_val.output

    # Validator passes cleanly
    validator = DataValidator(calendar=cal)
    report = validator.validate_storage(storage)
    assert report.passed is True
    assert report.status == ValidationStatus.PASS
    assert report.research_ready is True
    assert not any(i.severity == ValidationSeverity.ERROR for i in report.issues)
    assert compute_single_day_gross_return(100.0, 95.0, cash_per_old_share=5.0) == pytest.approx(
        1.0
    )
