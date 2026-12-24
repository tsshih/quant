"""Independent targeted audit of EXP002A.1 Segmented Total Return Series.

Zero reuse of production segment construction logic. All expected TRI, daily returns,
segment IDs, momentum windows, and forward returns are independently reconstructed
from raw OHLC prices and corporate actions using 50-digit Decimal arithmetic.

Covers:
1. Segment contract & numerical reconstruction (multiple discontinuities, adjacent
   unsupported events, historical revisions, event during suspension, missing event
   coverage, supported dividend after recovery, historical market eligibility changes,
   window independence, full vs incremental parity, PIT future mutation).
2. Independent real-data verification on ./data/exp002a_1_segmented_isolated for
   2888, 3481, and all 7 unaffected securities across MOM_20, MOM_60, MOM_120,
   Forward 1D, Forward 5D, Forward 10D, and Forward 20D.
3. Newly discovered production defects (preserved as explicit failing tests for Session A).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal, getcontext
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest
from experiments.exp001_momentum.factors import compute_momentum_from_view
from experiments.exp001b_optimized.batch_loader import BatchPITDataLoader
from experiments.exp001b_optimized.engine import (
    compute_forward_returns_vectorized,
    compute_momentum_vectorized,
)

from tests.audit.p1_2b_final.independent_ledger import (
    LedgerBar,
    LedgerEvent,
    run_close_to_close_ledger,
    run_open_to_open_ledger,
)
from twquant.data.adjustments import (
    HoldingPeriodReturnStatus,
    PriceAdjustmentStatus,
    compute_adjusted_and_total_return_series,
    compute_incremental_adjusted_and_total_return,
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
from twquant.data.validator import DataValidator, ValidationSeverity
from twquant.domain import TAIPEI_TZ, Currency

getcontext().prec = 50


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
    market: str = "TWSE",
    eligible: bool = True,
    available_at: datetime | None = None,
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
    source: str = "twse",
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


def _cov(sym: str, start: date, end: date, *, row_count: int = 0) -> CoverageRecord:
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
        "name": f"Audit {sym}",
        "market": market,
        "security_type": "common_stock",
        "industry": "電子工業",
        "listing_date": listing_date,
        "delisting_date": None,
        "effective_date": listing_date,
        "available_at": _tpe(listing_date.year, listing_date.month, listing_date.day, 9, 0),
    }


def _compare_prod_against_ledger(
    prod: pd.DataFrame,
    bars: list[LedgerBar],
    events: list[LedgerEvent],
    *,
    base_index: Decimal = Decimal("100"),
    allow_segment_recovery: bool = True,
) -> None:
    ref = run_close_to_close_ledger(
        bars,
        events,
        initial_capital=base_index,
        allow_segment_recovery=allow_segment_recovery,
    )
    assert len(prod) == len(ref)
    for i, rr in enumerate(ref):
        pr = prod.iloc[i]
        assert int(pr["tri_segment_id"]) == rr.segment_id, (
            f"row {i} ({rr.trading_date}) seg prod={pr['tri_segment_id']} ref={rr.segment_id}"
        )
        assert bool(pr["is_adjustment_valid"]) is rr.is_valid
        if rr.is_valid:
            assert rr.tri is not None
            assert float(pr["total_return_index"]) == pytest.approx(
                float(rr.tri), rel=1e-12, abs=1e-12
            )
            if rr.daily_return is None:
                assert pd.isna(pr["daily_total_return"])
                assert pd.isna(pr["tr_open_exit"])
            else:
                assert float(pr["daily_total_return"]) == pytest.approx(
                    float(rr.daily_return), rel=1e-12, abs=1e-12
                )
            if rr.tr_open_entry is not None:
                assert float(pr["tr_open_entry"]) == pytest.approx(
                    float(rr.tr_open_entry), rel=1e-12, abs=1e-12
                )
            if rr.tr_open_exit is not None:
                assert float(pr["tr_open_exit"]) == pytest.approx(
                    float(rr.tr_open_exit), rel=1e-12, abs=1e-12
                )
        else:
            assert pd.isna(pr["total_return_index"])
            assert pd.isna(pr["daily_total_return"])


# =============================================================================
# Section 3: Independent Numerical Reconstruction Scenarios
# =============================================================================


def test_independent_multiple_and_adjacent_discontinuities_and_post_recovery_dividend() -> None:
    """Verify multiple discontinuities, adjacent breaks, halt-day break, and post-recovery div."""
    d = _weekdays(date(2024, 3, 4), 13)
    # 0: 100 (seg 0)
    # 1: 104 (seg 0)
    # 2: 92 + RIGHTS_ISSUE (seg -1)
    # 3: 89 + CAPITAL_REDUCTION missing terms (adjacent break -> seg -1, no skip!)
    # 4: 85 (starts seg 1, TRI=100, daily_ret=NaN)
    # 5: 80 + CASH_DIVIDEND 4.0 (inside seg 1: gross = (80+4)/85)
    # 6: halted + CAPITAL_REDUCTION missing terms (MISSING_EX_DATE_PRICE, seg -1)
    # 7: 72 (resumption consumes pending unsupported -> UNSUPPORTED, seg -1)
    # 8: halted (no event -> MISSING_PRICE, seg -1)
    # 9: 75 (starts seg 2, TRI=100, daily_ret=NaN)
    # 10: 78 (inside seg 2)
    # 11: 38 + STOCK_SPLIT 2.0 (inside seg 2: gross = (38*2)/78)
    # 12: 40 (inside seg 2)
    specs: list[tuple[date, float | None, float | None]] = [
        (d[0], 99.0, 100.0),
        (d[1], 101.0, 104.0),
        (d[2], 93.0, 92.0),
        (d[3], 90.0, 89.0),
        (d[4], 84.0, 85.0),
        (d[5], 81.0, 80.0),
        (d[6], None, None),
        (d[7], 73.0, 72.0),
        (d[8], None, None),
        (d[9], 74.0, 75.0),
        (d[10], 76.0, 78.0),
        (d[11], 39.0, 38.0),
        (d[12], 39.5, 40.0),
    ]
    px = pd.DataFrame(
        [_bar("AUD", dt, cl, open_p=op, is_halted=(cl is None)) for dt, op, cl in specs]
    )
    ca = pd.DataFrame(
        [
            _action(
                "AUD",
                CorporateActionEventType.RIGHTS_ISSUE.value,
                d[2],
                cash=None,
                ratio=None,
                val_status=CorporateActionValidationStatus.UNSUPPORTED_EVENT_TYPE.value,
            ),
            _action(
                "AUD",
                CorporateActionEventType.CAPITAL_REDUCTION.value,
                d[3],
                cash=None,
                ratio=None,
                val_status=CorporateActionValidationStatus.UNSUPPORTED_MISSING_TERMS.value,
            ),
            _action("AUD", CorporateActionEventType.CASH_DIVIDEND.value, d[5], cash=4.0, ratio=1.0),
            _action(
                "AUD",
                CorporateActionEventType.CAPITAL_REDUCTION.value,
                d[6],
                cash=None,
                ratio=None,
                val_status=CorporateActionValidationStatus.UNSUPPORTED_MISSING_TERMS.value,
            ),
            _action("AUD", CorporateActionEventType.STOCK_SPLIT.value, d[11], cash=0.0, ratio=2.0),
        ]
    )
    bars = [
        LedgerBar(
            dt,
            None if op is None else Decimal(str(op)),
            None if cl is None else Decimal(str(max(op or cl, cl))),
            None if cl is None else Decimal(str(min(op or cl, cl))),
            None if cl is None else Decimal(str(cl)),
            is_suspended=(cl is None),
        )
        for dt, op, cl in specs
    ]
    evs = [
        LedgerEvent(d[2], "RIGHTS_ISSUE", None, None, is_supported=False),
        LedgerEvent(d[3], "CAPITAL_REDUCTION", None, None, is_supported=False),
        LedgerEvent(d[5], "CASH_DIVIDEND", Decimal("4"), Decimal("1")),
        LedgerEvent(d[6], "CAPITAL_REDUCTION", None, None, is_supported=False),
        LedgerEvent(d[11], "STOCK_SPLIT", Decimal("0"), Decimal("2")),
    ]

    prod = compute_adjusted_and_total_return_series(px, ca)
    assert prod["tri_segment_id"].tolist() == [0, 0, -1, -1, 1, 1, -1, -1, -1, 2, 2, 2, 2]
    _compare_prod_against_ledger(prod, bars, evs)

    # Every cross-segment pair MUST be blocked; every same-segment pair MUST match exact Decimal
    for i in range(len(d)):
        for j in range(i + 1, len(d)):
            r, ok, reason = compute_tri_window_return(
                prod.loc[i, "total_return_index"],
                prod.loc[j, "total_return_index"],
                prod.loc[i, "tri_segment_id"],
                prod.loc[j, "tri_segment_id"],
            )
            si = int(prod.loc[i, "tri_segment_id"])
            sj = int(prod.loc[j, "tri_segment_id"])
            if si >= 0 and sj >= 0 and si == sj:
                assert ok and reason is None
            else:
                assert not ok and np.isnan(r)
                if si >= 0 and sj >= 0 and si != sj:
                    assert reason == HoldingPeriodReturnStatus.CROSS_SEGMENT_DISCONTINUITY.value

    # Incremental build across every prefix split point must match full bit-for-bit
    for split in range(1, len(d)):
        prev_df = compute_adjusted_and_total_return_series(px.iloc[:split], ca)
        inc_df = compute_incremental_adjusted_and_total_return(prev_df, px, ca)
        pd.testing.assert_frame_equal(
            inc_df.drop(columns=["applied_event_ids"]),
            prod.drop(columns=["applied_event_ids"]),
        )


def test_independent_historical_revisions_and_window_independence() -> None:
    """Verify historical revisions (supported<->unsupported<->invalid) and window independence."""
    d = _weekdays(date(2024, 4, 1), 8)
    px = pd.DataFrame([_bar("REV", di, 100.0 + i * 3.0) for i, di in enumerate(d)])

    # 1. Unsupported on d[2] revised to VERIFIED capital reduction -> segments collapse [0..0]
    ca_unsup = pd.DataFrame(
        [
            _action(
                "REV",
                CorporateActionEventType.CAPITAL_REDUCTION.value,
                d[2],
                cash=None,
                ratio=None,
                val_status=CorporateActionValidationStatus.UNSUPPORTED_MISSING_TERMS.value,
                revision=0,
            )
        ]
    )
    ca_verified = pd.concat(
        [
            ca_unsup,
            pd.DataFrame(
                [
                    _action(
                        "REV",
                        CorporateActionEventType.CAPITAL_REDUCTION.value,
                        d[2],
                        cash=2.0,
                        ratio=0.8,
                        val_status=CorporateActionValidationStatus.VERIFIED.value,
                        revision=1,
                        available_at=_tpe(d[5].year, d[5].month, d[5].day, 18, 0),
                    )
                ]
            ),
        ],
        ignore_index=True,
    )
    prev_seg = compute_adjusted_and_total_return_series(px, ca_unsup)
    full_ver = compute_adjusted_and_total_return_series(px, ca_verified)
    inc_ver = compute_incremental_adjusted_and_total_return(prev_seg, px, ca_verified)
    assert prev_seg["tri_segment_id"].tolist() == [0, 0, -1, 1, 1, 1, 1, 1]
    assert full_ver["tri_segment_id"].tolist() == [0] * 8
    pd.testing.assert_frame_equal(
        inc_ver.drop(columns=["applied_event_ids"]),
        full_ver.drop(columns=["applied_event_ids"]),
    )

    # 2. Unsupported revised to INVALID -> permanently unresolved, never auto-resumes
    ca_inv = pd.concat(
        [
            ca_unsup,
            pd.DataFrame(
                [
                    _action(
                        "REV",
                        CorporateActionEventType.CAPITAL_REDUCTION.value,
                        d[2],
                        cash=-1.0,
                        ratio=1.0,
                        val_status=CorporateActionValidationStatus.INVALID.value,
                        revision=1,
                    )
                ]
            ),
        ],
        ignore_index=True,
    )
    full_inv = compute_adjusted_and_total_return_series(px, ca_inv)
    inc_inv = compute_incremental_adjusted_and_total_return(prev_seg, px, ca_inv)
    assert full_inv["tri_segment_id"].tolist() == [0, 0, -1, -1, -1, -1, -1, -1]
    assert (
        full_inv.loc[2:, "adjustment_status"] == PriceAdjustmentStatus.INVALID_EVENT.value
    ).all()
    pd.testing.assert_frame_equal(
        inc_inv.drop(columns=["applied_event_ids"]),
        full_inv.drop(columns=["applied_event_ids"]),
    )

    # 3. Window independence: within segment 1 (d[3]..d[7]), starting the series at d[3]
    # produces bit-for-bit identical TRI ratios and open-to-open holding returns.
    sub_px = px.iloc[3:].reset_index(drop=True)
    sub_tr = compute_adjusted_and_total_return_series(sub_px, ca_unsup)
    for k in range(1, len(sub_tr)):
        r_full = float(prev_seg.loc[3 + k, "total_return_index"]) / float(
            prev_seg.loc[3, "total_return_index"]
        )
        r_sub = float(sub_tr.loc[k, "total_return_index"]) / float(
            sub_tr.loc[0, "total_return_index"]
        )
        assert r_full == pytest.approx(r_sub, rel=1e-14, abs=1e-14)


def test_independent_missing_coverage_and_market_eligibility_and_pit_mutation(
    tmp_path: Path,
) -> None:
    """Verify missing coverage never auto-resumes, eligibility isolation, and PIT safety."""
    d = _weekdays(date(2024, 5, 6), 10)
    # Historical market eligibility change: EMERGING on d[0..1], TWSE on d[2..9]
    px = pd.DataFrame(
        [
            _bar("ELG", d[i], 50.0 + i, market="EMERGING" if i < 2 else "TWSE", eligible=(i >= 2))
            for i in range(10)
        ]
    )
    # Missing coverage gap on d[5] (after unsupported break on d[4]) -> MUST NOT recover on d[6..9]
    ca_brk = pd.DataFrame(
        [
            _action(
                "ELG",
                CorporateActionEventType.RIGHTS_ISSUE.value,
                d[4],
                cash=None,
                ratio=None,
                val_status=CorporateActionValidationStatus.UNSUPPORTED_EVENT_TYPE.value,
                available_at=_tpe(d[4].year, d[4].month, d[4].day, 9, 0),
            )
        ]
    )
    cov_gap = evaluate_symbol_coverage(
        [_cov("ELG", d[2], d[4]), _cov("ELG", d[6], d[9])],
        dataset=DatasetName.CORPORATE_ACTIONS.value,
        symbol="ELG",
        required_start=d[2],
        required_end=d[9],
        required_capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
    )
    tr_gap = compute_adjusted_and_total_return_series(
        px,
        ca_brk,
        coverage_assessments={"ELG": cov_gap},
        require_eligibility_metadata=True,
    )
    assert len(tr_gap) == 8  # d[0..1] EMERGING rows strictly excluded
    assert tr_gap["date"].iloc[0] == d[2]
    assert tr_gap["tri_segment_id"].tolist() == [0, 0, -1, -1, -1, -1, -1, -1]
    assert (
        tr_gap.loc[3:, "adjustment_status"]
        == PriceAdjustmentStatus.UNVERIFIED_CORPORATE_ACTIONS.value
    ).all()

    # PIT future mutation: mutating future prices/events after as_of MUST NOT alter historical view
    cal = TaiwanTradingCalendar.from_trading_days(d)
    st = ParquetDuckDBStorage(tmp_path / "pit_mut")
    st.write(
        DatasetName.TRADING_CALENDAR.value,
        pd.DataFrame({"date": d, "is_trading_day": True}),
        tier=StorageTier.PROCESSED,
    )
    st.write(
        DatasetName.SECURITY_MASTER.value,
        pd.DataFrame([_sm_row("ELG", d[2])]),
        tier=StorageTier.PROCESSED,
    )
    st.write(DatasetName.DAILY_PRICES.value, px, tier=StorageTier.PROCESSED)
    st.write(DatasetName.CORPORATE_ACTIONS.value, ca_brk, tier=StorageTier.PROCESSED)
    st.append_coverage(
        DatasetName.CORPORATE_ACTIONS.value,
        [_cov("ELG", d[2], d[9], row_count=1)],
        tier=StorageTier.PROCESSED,
    )
    migrate_total_return_prices_to_segmented(st, cal)

    loader = PointInTimeDataLoader(st, cal, strict_research_scope=True)
    as_of_hist = _tpe(d[6].year, d[6].month, d[6].day, 18, 0)
    tr_before_mut = loader.view(as_of_hist, lookback_days=6).total_return_prices.copy()

    # Inject a future unsupported event on d[8] (available_at on d[8]) and mutate d[9] close
    px_mut = px.copy()
    px_mut.loc[9, "close"] = 999.0
    ca_mut = pd.concat(
        [
            ca_brk,
            pd.DataFrame(
                [
                    _action(
                        "ELG",
                        CorporateActionEventType.CAPITAL_REDUCTION.value,
                        d[8],
                        cash=None,
                        ratio=None,
                        val_status=CorporateActionValidationStatus.UNSUPPORTED_MISSING_TERMS.value,
                        available_at=_tpe(d[8].year, d[8].month, d[8].day, 9, 0),
                    )
                ]
            ),
        ],
        ignore_index=True,
    )
    st.write(DatasetName.DAILY_PRICES.value, px_mut, tier=StorageTier.PROCESSED)
    st.write(DatasetName.CORPORATE_ACTIONS.value, ca_mut, tier=StorageTier.PROCESSED)
    migrate_total_return_prices_to_segmented(st, cal)

    tr_after_mut = loader.view(as_of_hist, lookback_days=6).total_return_prices.copy()
    pd.testing.assert_frame_equal(tr_before_mut, tr_after_mut)


# =============================================================================
# Section 4: Independent Real-Data Verification (Isolated 2888 & 3481 + 7 others)
# =============================================================================


def test_real_isolated_segmented_dataset_independent_full_verification() -> None:
    """Independently verify isolated segmented dataset for 2888, 3481, and all 7 other symbols.

    Checks:
    - Raw price immutability vs original ./data
    - Independent 50-digit Decimal TRI reconstruction for every row of all 9 symbols
    - Restored TRI observations (+115 for 2888, +246 for 3481)
    - Restored MOM_20, MOM_60, MOM_120 windows & exact Decimal recomputation
    - Zero valid cross-segment MOM_20/60/120 windows & Forward 1D/5D/10D/20D labels
    - Exact Forward 1D/5D/10D/20D reconciliation against independent open-to-open ledger
    - 3481 post-recovery 2025-05-22 dividend exact verification
    - Bit-for-bit parity on all 7 unaffected securities
    """
    orig_dir = Path("./data")
    iso_dir = Path("./data/exp002a_1_segmented_isolated")
    if not (iso_dir / "processed" / "total_return_prices" / "_manifest.json").is_file():
        pytest.skip("Isolated EXP002A.1 dataset not present")

    orig_storage = ParquetDuckDBStorage(orig_dir)
    iso_storage = ParquetDuckDBStorage(iso_dir)

    dp_orig = orig_storage.read(DatasetName.DAILY_PRICES.value, tier=StorageTier.PROCESSED)
    dp_iso = iso_storage.read(DatasetName.DAILY_PRICES.value, tier=StorageTier.PROCESSED)
    ca_iso = iso_storage.read(DatasetName.CORPORATE_ACTIONS.value, tier=StorageTier.PROCESSED)
    tr_orig = orig_storage.read(DatasetName.TOTAL_RETURN_PRICES.value, tier=StorageTier.PROCESSED)
    tr_iso = iso_storage.read(DatasetName.TOTAL_RETURN_PRICES.value, tier=StorageTier.PROCESSED)
    cal = TaiwanTradingCalendar.from_dataframe(
        iso_storage.read(DatasetName.TRADING_CALENDAR.value, tier=StorageTier.PROCESSED)
    )

    # 1. Raw price immutability
    pd.testing.assert_frame_equal(dp_orig, dp_iso)
    dp_elig = (
        dp_iso[dp_iso["research_eligible"].astype(bool)]
        .sort_values(["date", "symbol"])
        .reset_index(drop=True)
    )
    tr_s = tr_iso.sort_values(["date", "symbol"]).reset_index(drop=True)
    assert len(dp_elig) == len(tr_s) == 2793
    for col_dp, col_tr in (
        ("open", "raw_open"),
        ("high", "raw_high"),
        ("low", "raw_low"),
        ("close", "raw_close"),
    ):
        a = dp_elig[col_dp].to_numpy(dtype=float)
        b = tr_s[col_tr].to_numpy(dtype=float)
        assert np.all((np.isnan(a) & np.isnan(b)) | (a == b))

    # 2. Independent 50-digit Decimal reconstruction for ALL 9 symbols
    ledger_by_sym: dict[str, tuple[list[LedgerBar], list[LedgerEvent], dict[date, Any]]] = {}
    for sym in sorted(tr_s["symbol"].unique()):
        s_dp = dp_elig[dp_elig["symbol"] == sym].sort_values("date").reset_index(drop=True)
        s_tr = tr_s[tr_s["symbol"] == sym].sort_values("date").reset_index(drop=True)
        s_ca = ca_iso[ca_iso["symbol"] == sym]

        lbars = [
            LedgerBar(
                r.date,
                None if pd.isna(r.open) else Decimal(str(r.open)),
                None if pd.isna(r.high) else Decimal(str(r.high)),
                None if pd.isna(r.low) else Decimal(str(r.low)),
                None if pd.isna(r.close) else Decimal(str(r.close)),
                is_suspended=bool(r.is_halted),
            )
            for r in s_dp.itertuples(index=False)
        ]
        levs = [
            LedgerEvent(
                r.ex_date,
                str(r.event_type),
                None if pd.isna(r.cash_per_old_share) else Decimal(str(r.cash_per_old_share)),
                None
                if pd.isna(r.shares_after_per_old_share)
                else Decimal(str(r.shares_after_per_old_share)),
                is_supported=str(r.validation_status)
                in {"VERIFIED", "INFERRED_FROM_REFERENCE_PRICE"},
            )
            for r in s_ca.itertuples(index=False)
        ]
        ref_rows = run_close_to_close_ledger(lbars, levs, allow_segment_recovery=True)
        _compare_prod_against_ledger(s_tr, lbars, levs, allow_segment_recovery=True)
        ledger_by_sym[sym] = (lbars, levs, {r.trading_date: r for r in ref_rows})

    # 3. Verify exact restored TRI observation counts & unaffected security immutability
    tr_orig_s = tr_orig.sort_values(["date", "symbol"]).reset_index(drop=True)
    for sym, exp_before, exp_after in (
        ("2888", 125, 240),
        ("3481", 148, 394),
        ("0050", 397, 397),
        ("1563", 159, 159),
        ("1701", 152, 152),
        ("2317", 242, 242),
        ("2330", 402, 402),
        ("2884", 402, 402),
        ("6488", 402, 402),
    ):
        leg_s = tr_orig_s[tr_orig_s["symbol"] == sym].reset_index(drop=True)
        seg_s = tr_s[tr_s["symbol"] == sym].reset_index(drop=True)
        assert int(leg_s["is_adjustment_valid"].astype(bool).sum()) == exp_before
        assert int(seg_s["is_adjustment_valid"].astype(bool).sum()) == exp_after

        # Previously-valid rows must match bit-for-bit (0.0 diff)
        prev_v = leg_s["is_adjustment_valid"].astype(bool)
        assert (
            np.max(
                np.abs(
                    seg_s.loc[prev_v, "total_return_index"].to_numpy(float)
                    - leg_s.loc[prev_v, "total_return_index"].to_numpy(float)
                )
            )
            == 0.0
        )

    # 4. Run vectorized MOM_20/60/120 & Forward 1D/5D/10D/20D on isolated dataset and verify
    #    every single valid observation for 2888 & 3481 against our independent Decimal ledger!
    bl = BatchPITDataLoader(iso_storage)
    panel = bl.load_panel(start_date=None, end_date=None, strict_research_scope=True)
    f_out = compute_momentum_vectorized(panel, windows=(20, 60, 120), storage=iso_storage)
    l_out = compute_forward_returns_vectorized(
        panel, horizons=(1, 5, 10, 20), benchmark_symbol="0050"
    )
    f_df = f_out.result.factors_df
    l_df = l_out.labels_df

    # Check exact MOM_20, MOM_60, MOM_120 counts for 2888 and 3481
    expected_mom_counts = {
        ("2888", 20): 199,
        ("2888", 60): 120,
        ("2888", 120): 5,
        ("3481", 20): 354,
        ("3481", 60): 274,
        ("3481", 120): 154,
    }
    for (sym, win), exp_cnt in expected_mom_counts.items():
        sub = f_df[(f_df["symbol"] == sym) & (f_df["window"] == win)]
        assert int(sub["is_valid"].sum()) == exp_cnt
        # Independently verify EVERY valid momentum value against Decimal ledger
        _, _, ref_map = ledger_by_sym[sym]
        for row in sub[sub["is_valid"]].itertuples(index=False):
            r_start = ref_map[row.start_date]
            r_end = ref_map[row.date]
            assert r_start.is_valid and r_end.is_valid
            assert r_start.segment_id == r_end.segment_id >= 0
            assert r_start.tri is not None and r_end.tri is not None
            exp_mom = float(r_end.tri / r_start.tri - Decimal("1"))
            assert float(row.value) == pytest.approx(exp_mom, rel=1e-12, abs=1e-12)

    # Check ZERO valid cross-segment MOM windows & Forward 1/5/10/20D labels across breaks
    for sym, break_d in (("2888", date(2024, 7, 11)), ("3481", date(2024, 8, 26))):
        s_f = f_df[f_df["symbol"] == sym]
        cross_f = s_f[
            s_f["start_date"].notna() & (s_f["start_date"] <= break_d) & (s_f["date"] >= break_d)
        ]
        assert len(cross_f) == 203
        assert int(cross_f["is_valid"].sum()) == 0

        s_l = l_df[(l_df["symbol"] == sym) & (~l_df["is_benchmark"])]
        cross_l = s_l[
            s_l["entry_date"].notna()
            & s_l["exit_date"].notna()
            & (s_l["entry_date"] < break_d)
            & (s_l["exit_date"] >= break_d)
        ]
        assert len(cross_l) == 36
        assert int(cross_l["is_valid"].sum()) == 0

        # Independently verify EVERY valid Forward 1D/5D/10D/20D label against Decimal open ledger
        lbars, levs, _ = ledger_by_sym[sym]
        for h in (1, 5, 10, 20):
            sh = s_l[(s_l["horizon"] == h) & (s_l["is_valid"])]
            for row in sh.itertuples(index=False):
                ref_hp = run_open_to_open_ledger(
                    lbars, levs, entry_date=row.entry_date, exit_date=row.exit_date
                )
                assert ref_hp.is_valid and ref_hp.net_return is not None
                assert float(row.forward_return) == pytest.approx(
                    float(ref_hp.net_return), rel=1e-12, abs=1e-12
                )

    # Also spot-check PIT view path equivalence with vectorized path on 3481 after recovery
    loader_iso = PointInTimeDataLoader(iso_storage, cal, strict_research_scope=True)
    for check_d in (date(2024, 9, 10), date(2025, 5, 22), date(2025, 6, 30)):
        v = loader_iso.view(cal.market_close(check_d), lookback_days=125)
        ref_rows, _, _ = compute_momentum_from_view(v, cal, windows=(20, 60, 120))
        ref_3481 = {r["window"]: r for r in ref_rows if r["symbol"] == "3481"}
        for w in (20, 60, 120):
            vec_r = f_df[
                (f_df["symbol"] == "3481") & (f_df["date"] == check_d) & (f_df["window"] == w)
            ].iloc[0]
            assert bool(vec_r["is_valid"]) == bool(ref_3481[w]["is_valid"])
            if bool(vec_r["is_valid"]):
                assert float(vec_r["value"]) == pytest.approx(
                    float(ref_3481[w]["value"]), rel=1e-13, abs=1e-13
                )
            else:
                assert vec_r["exclusion_reason"] == ref_3481[w]["exclusion_reason"]


# =============================================================================
# Section 5: Newly Discovered Production Defects (Preserved Failing for Session A)
# =============================================================================


def test_audit_seg_001_merger_must_not_auto_resume_without_identity_continuity() -> None:
    """AUDIT-EXP002A1-001 (P1): MERGER must NOT auto-resume a segment without identity proof.

    A MERGER event can represent entity absorption, reverse merger, or ticker continuity
    change. Treating MERGER identically to RIGHTS_ISSUE / CAPITAL_REDUCTION by silently
    opening segment 1 on the next trading day violates the contract requirement that
    securities involved in mergers require verified identity continuity or explicit
    separation.
    """
    d = _weekdays(date(2024, 8, 14), 4)
    px = pd.DataFrame(
        [
            _bar("MRG", d[0], 15.0),
            _bar("MRG", d[1], 17.0),
            _bar("MRG", d[2], 16.5),
            _bar("MRG", d[3], 17.2),
        ]
    )
    ca = pd.DataFrame(
        [
            _action(
                "MRG",
                CorporateActionEventType.MERGER.value,
                d[1],
                cash=None,
                ratio=None,
                val_status=CorporateActionValidationStatus.UNSUPPORTED_EVENT_TYPE.value,
            )
        ]
    )
    tr = compute_adjusted_and_total_return_series(px, ca)
    assert int(tr.loc[1, "tri_segment_id"]) == -1
    assert not bool(tr.loc[1, "is_adjustment_valid"])
    # Without explicit verified identity continuity, d[2] and d[3] MUST NOT auto-resume
    assert not bool(tr.loc[2, "is_adjustment_valid"]), (
        "MERGER silently auto-resumed into segment 1 without verified identity continuity"
    )
    assert int(tr.loc[2, "tri_segment_id"]) == -1


def test_audit_seg_002_incremental_parity_when_initial_bar_is_halted_and_uncovered() -> None:
    """AUDIT-EXP002A1-002 (P1): Incremental TRI silently recovers after halted+uncovered d[0].

    When d[0] is halted (NaN close) and uncovered (UNVERIFIED_CORPORATE_ACTIONS), full
    recomputation sets unresolved_broken_status='UNVERIFIED_CORPORATE_ACTIONS' and keeps
    d[1] invalid (seg=-1, TRI=NaN). Incremental recomputation fails to propagate
    unresolved_broken_status when valid_close_rows is empty (init_state=None), silently
    marking d[1] VALID / seg=0 / TRI=100.0!
    """
    d0, d1 = date(2024, 6, 3), date(2024, 6, 4)
    cov = evaluate_symbol_coverage(
        [_cov("HALT", d1, d1)],
        dataset=DatasetName.CORPORATE_ACTIONS.value,
        symbol="HALT",
        required_start=d0,
        required_end=d1,
        required_capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
    )
    px0 = pd.DataFrame([_bar("HALT", d0, None, is_halted=True)])
    px01 = pd.DataFrame([_bar("HALT", d0, None, is_halted=True), _bar("HALT", d1, 100.0)])

    prev = compute_adjusted_and_total_return_series(px0, None, coverage_assessments={"HALT": cov})
    full = compute_adjusted_and_total_return_series(px01, None, coverage_assessments={"HALT": cov})
    inc = compute_incremental_adjusted_and_total_return(
        prev, px01, None, coverage_assessments={"HALT": cov}
    )

    assert not bool(full.loc[1, "is_adjustment_valid"])
    assert (
        full.loc[1, "adjustment_status"] == PriceAdjustmentStatus.UNVERIFIED_CORPORATE_ACTIONS.value
    )
    # Incremental MUST match full bit-for-bit (must NOT silently flip d1 to VALID!)
    assert bool(inc.loc[1, "is_adjustment_valid"]) == bool(full.loc[1, "is_adjustment_valid"]), (
        f"Incremental silently recovered from UNVERIFIED_CORPORATE_ACTIONS on halted d0: "
        f"inc status={inc.loc[1, 'adjustment_status']}, "
        f"full status={full.loc[1, 'adjustment_status']}"
    )
    assert int(inc.loc[1, "tri_segment_id"]) == int(full.loc[1, "tri_segment_id"])


def test_audit_seg_003_incremental_parity_on_allow_segment_recovery_toggle() -> None:
    """AUDIT-EXP002A1-003 (P2): Incremental ignores allow_segment_recovery mode change."""
    d = _weekdays(date(2024, 6, 3), 4)
    px3 = pd.DataFrame([_bar("TOG", d[i], 100.0 - i * 4.0) for i in range(3)])
    px4 = pd.DataFrame([_bar("TOG", d[i], 100.0 - i * 4.0) for i in range(4)])
    ca = pd.DataFrame(
        [
            _action(
                "TOG",
                CorporateActionEventType.RIGHTS_ISSUE.value,
                d[1],
                cash=None,
                ratio=None,
                val_status=CorporateActionValidationStatus.UNSUPPORTED_EVENT_TYPE.value,
            )
        ]
    )
    prev_seg = compute_adjusted_and_total_return_series(px3, ca, allow_segment_recovery=True)
    full_legacy = compute_adjusted_and_total_return_series(px4, ca, allow_segment_recovery=False)
    inc_legacy = compute_incremental_adjusted_and_total_return(
        prev_seg, px4, ca, allow_segment_recovery=False
    )
    assert inc_legacy["tri_segment_id"].tolist() == full_legacy["tri_segment_id"].tolist()
    assert inc_legacy["adjustment_status"].tolist() == full_legacy["adjustment_status"].tolist()


def test_audit_seg_004_incremental_parity_on_historical_market_reclassification() -> None:
    """AUDIT-EXP002A1-004 (P2): Incremental leaves stale market label after TPEX->TWSE change."""
    d = _weekdays(date(2024, 6, 3), 3)
    px_tpex = pd.DataFrame(
        [_bar("MKT", d[0], 100.0, market="TPEX"), _bar("MKT", d[1], 105.0, market="TPEX")]
    )
    px_twse = pd.DataFrame(
        [
            _bar("MKT", d[0], 100.0, market="TWSE"),
            _bar("MKT", d[1], 105.0, market="TWSE"),
            _bar("MKT", d[2], 110.0, market="TWSE"),
        ]
    )
    prev = compute_adjusted_and_total_return_series(px_tpex, None)
    full = compute_adjusted_and_total_return_series(px_twse, None)
    inc = compute_incremental_adjusted_and_total_return(prev, px_twse, None)
    assert inc["market"].tolist() == full["market"].tolist(), (
        f"Stale historical market in incremental output: {inc['market'].tolist()} != "
        f"{full['market'].tolist()}"
    )


def test_audit_seg_005_validator_must_reject_reconnected_segment_across_break() -> None:
    """AUDIT-EXP002A1-005 (P2): DataValidator fails to reject [0, -1, 0, 0] reconnected segment.

    If a corrupted dataset reuses tri_segment_id=0 after an UNSUPPORTED_CORPORATE_ACTION
    break (e.g. [0, -1, 0, 0]), valid segment values are still monotonically non-decreasing
    ([0, 0, 0]), so DataValidator emits 0 ERRORs instead of rejecting the reconnected
    unrelated historical periods!
    """
    d = _weekdays(date(2024, 6, 3), 4)
    px = pd.DataFrame([_bar("REC", d[i], 100.0 - i * 2.0) for i in range(4)])
    ca = pd.DataFrame(
        [
            _action(
                "REC",
                CorporateActionEventType.RIGHTS_ISSUE.value,
                d[1],
                cash=None,
                ratio=None,
                val_status=CorporateActionValidationStatus.UNSUPPORTED_EVENT_TYPE.value,
            )
        ]
    )
    tr = compute_adjusted_and_total_return_series(px, ca)
    assert tr["tri_segment_id"].tolist() == [0, -1, 1, 1]

    # Corrupt segment IDs after the break back to 0 (reconnecting unrelated historical periods)
    corrupted = tr.copy()
    corrupted.loc[2, "tri_segment_id"] = 0
    corrupted.loc[3, "tri_segment_id"] = 0

    cal = TaiwanTradingCalendar.from_trading_days(d)
    validator = DataValidator(cal)
    issues, _ = validator.validate_dataframe(DatasetName.TOTAL_RETURN_PRICES.value, corrupted)
    errors = [i for i in issues if i.severity == ValidationSeverity.ERROR]
    assert len(errors) > 0, (
        "DataValidator failed to emit ERROR when tri_segment_id=0 was reconnected across an "
        "UNSUPPORTED_CORPORATE_ACTION break ([0, -1, 0, 0])"
    )
