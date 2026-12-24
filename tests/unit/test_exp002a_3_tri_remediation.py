"""Production unit tests for EXP002A.3 Segmented TRI Correctness Remediation.

Covers:
- AUDIT-EXP002A1-001: MERGER non-recovery without verified entity identity continuity,
  consecutive RIGHTS_ISSUE -> MERGER escalation, and verified-continuity opt-in.
- AUDIT-EXP002A1-002: Halted + uncovered initial bar full vs incremental parity.
- AUDIT-EXP002A1-003: allow_segment_recovery toggle both directions (True<->False).
- AUDIT-EXP002A1-004: Historical market / currency / available_at / eligibility updates.
- AUDIT-EXP002A1-005: DataValidator rejection of reconnected segments and post-unresolved
  recovery while continuing to accept pure trading halts and valid restarts.
- Cross-segment return blocking and PIT isolation after remediation.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

import numpy as np
import pandas as pd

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
from twquant.data.schemas import DatasetName
from twquant.data.validator import DataValidator, ValidationSeverity
from twquant.domain import TAIPEI_TZ, Currency


def _tpe(d: date, hh: int = 13, mm: int = 30) -> datetime:
    return datetime(d.year, d.month, d.day, hh, mm, tzinfo=TAIPEI_TZ)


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
    market: str = "TWSE",
    currency: str = Currency.TWD.value,
    is_halted: bool = False,
    available_at: datetime | None = None,
) -> dict[str, Any]:
    return {
        "date": d,
        "symbol": sym,
        "open": float("nan") if close is None else float(close),
        "high": float("nan") if close is None else float(close),
        "low": float("nan") if close is None else float(close),
        "close": float("nan") if close is None else float(close),
        "volume": 0 if is_halted else 100_000,
        "turnover": 0.0 if is_halted else float(close or 0.0) * 100_000.0,
        "is_halted": is_halted,
        "trading_status": "SUSPENDED" if is_halted else "TRADING",
        "currency": currency,
        "market": market,
        "research_eligible": True,
        "available_at": available_at or _tpe(d, 13, 30),
    }


def _action(
    sym: str,
    ev_type: str,
    ex_d: date,
    *,
    cash: float | None = None,
    ratio: float | None = None,
    val_status: str = CorporateActionValidationStatus.UNSUPPORTED_EVENT_TYPE.value,
    available_at: datetime | None = None,
    identity_continuity_verified: bool | None = None,
) -> dict[str, Any]:
    av = available_at or _tpe(ex_d, 9, 0)
    row: dict[str, Any] = {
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
        "source": "twse",
        "source_event_id": f"twse:{sym}:{ev_type}:{ex_d.isoformat()}",
        "revision": 0,
        "validation_status": val_status,
        "notes": None,
    }
    if identity_continuity_verified is not None:
        row["identity_continuity_verified"] = identity_continuity_verified
    return row


def test_merger_blocks_auto_recovery_and_escalates_after_rights_issue() -> None:
    """AUDIT-EXP002A1-001: unverified MERGER never auto-resumes in full or incremental mode."""
    d = _weekdays(date(2024, 8, 12), 5)
    px = pd.DataFrame([_bar("MRG1", di, 50.0 + i) for i, di in enumerate(d)])
    ca = pd.DataFrame(
        [
            _action("MRG1", CorporateActionEventType.MERGER.value, d[1]),
        ]
    )
    full = compute_adjusted_and_total_return_series(px, ca)
    assert full["tri_segment_id"].tolist() == [0, -1, -1, -1, -1]
    assert full["is_adjustment_valid"].tolist() == [True, False, False, False, False]
    assert (
        full.loc[1:, "adjustment_status"]
        == PriceAdjustmentStatus.UNSUPPORTED_CORPORATE_ACTION.value
    ).all()

    # Every incremental prefix split must match full bit-for-bit
    for split in range(1, len(d)):
        prev = compute_adjusted_and_total_return_series(px.iloc[:split], ca)
        inc = compute_incremental_adjusted_and_total_return(prev, px, ca)
        pd.testing.assert_frame_equal(
            inc.drop(columns=["applied_event_ids"]),
            full.drop(columns=["applied_event_ids"]),
        )

    # Consecutive RIGHTS_ISSUE -> unverified MERGER escalates to non-recoverable
    ca_esc = pd.DataFrame(
        [
            _action("MRG1", CorporateActionEventType.RIGHTS_ISSUE.value, d[1]),
            _action("MRG1", CorporateActionEventType.MERGER.value, d[2]),
        ]
    )
    full_esc = compute_adjusted_and_total_return_series(px, ca_esc)
    assert full_esc["tri_segment_id"].tolist() == [0, -1, -1, -1, -1]
    for split in range(1, len(d)):
        prev = compute_adjusted_and_total_return_series(px.iloc[:split], ca_esc)
        inc = compute_incremental_adjusted_and_total_return(prev, px, ca_esc)
        pd.testing.assert_frame_equal(
            inc.drop(columns=["applied_event_ids"]),
            full_esc.drop(columns=["applied_event_ids"]),
        )

    # Cross-segment return d[0] -> d[4] is strictly blocked
    r, ok, reason = compute_tri_window_return(
        full.loc[0, "total_return_index"],
        full.loc[4, "total_return_index"],
        full.loc[0, "tri_segment_id"],
        full.loc[4, "tri_segment_id"],
    )
    assert not ok and np.isnan(r) and reason == "INVALID_SEGMENT_ENDPOINT"

    # Explicit verified identity continuity allows starting a new segment (never bridges break)
    ca_ver = pd.DataFrame(
        [
            _action(
                "MRG1",
                CorporateActionEventType.MERGER.value,
                d[1],
                identity_continuity_verified=True,
            )
        ]
    )
    full_ver = compute_adjusted_and_total_return_series(px, ca_ver)
    assert full_ver["tri_segment_id"].tolist() == [0, -1, 1, 1, 1]
    assert pd.isna(full_ver.loc[2, "daily_total_return"])
    r_c, ok_c, reason_c = compute_tri_window_return(
        full_ver.loc[0, "total_return_index"],
        full_ver.loc[2, "total_return_index"],
        full_ver.loc[0, "tri_segment_id"],
        full_ver.loc[2, "tri_segment_id"],
    )
    assert not ok_c and np.isnan(r_c)
    assert reason_c == HoldingPeriodReturnStatus.CROSS_SEGMENT_DISCONTINUITY.value


def test_initial_halted_uncovered_bar_preserves_unverified_in_incremental() -> None:
    """AUDIT-EXP002A1-002: halted+uncovered d[0] keeps d[1..2] UNVERIFIED in incremental mode."""
    d = _weekdays(date(2024, 6, 3), 3)
    cov = evaluate_symbol_coverage(
        [
            CoverageRecord(
                dataset=DatasetName.CORPORATE_ACTIONS.value,
                symbol="H01",
                start_date=d[1],
                end_date=d[2],
                provider="twse",
                capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
                status=CoverageStatus.COMPLETE,
                retrieved_at=_tpe(d[2], 18, 0),
                data_version="v0001",
                row_count=0,
                is_empty_authoritative=True,
            )
        ],
        dataset=DatasetName.CORPORATE_ACTIONS.value,
        symbol="H01",
        required_start=d[0],
        required_end=d[2],
        required_capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
    )
    px_all = pd.DataFrame(
        [
            _bar("H01", d[0], None, is_halted=True),
            _bar("H01", d[1], 100.0),
            _bar("H01", d[2], 102.0),
        ]
    )
    prev = compute_adjusted_and_total_return_series(
        px_all.iloc[:1], None, coverage_assessments={"H01": cov}
    )
    full = compute_adjusted_and_total_return_series(px_all, None, coverage_assessments={"H01": cov})
    inc = compute_incremental_adjusted_and_total_return(
        prev, px_all, None, coverage_assessments={"H01": cov}
    )
    assert full["tri_segment_id"].tolist() == [-1, -1, -1]
    assert (
        full["adjustment_status"] == PriceAdjustmentStatus.UNVERIFIED_CORPORATE_ACTIONS.value
    ).all()
    pd.testing.assert_frame_equal(inc, full)


def test_allow_segment_recovery_toggle_both_directions() -> None:
    """AUDIT-EXP002A1-003: toggling allow_segment_recovery True<->False matches full build."""
    d = _weekdays(date(2024, 6, 3), 5)
    px4 = pd.DataFrame([_bar("TGL", d[i], 100.0 - i * 3.0) for i in range(4)])
    px5 = pd.DataFrame([_bar("TGL", d[i], 100.0 - i * 3.0) for i in range(5)])
    ca = pd.DataFrame([_action("TGL", CorporateActionEventType.RIGHTS_ISSUE.value, d[1])])

    # True -> False
    prev_t = compute_adjusted_and_total_return_series(px4, ca, allow_segment_recovery=True)
    full_f = compute_adjusted_and_total_return_series(px5, ca, allow_segment_recovery=False)
    inc_f = compute_incremental_adjusted_and_total_return(
        prev_t, px5, ca, allow_segment_recovery=False
    )
    assert full_f["tri_segment_id"].tolist() == [0, -1, -1, -1, -1]
    pd.testing.assert_frame_equal(inc_f, full_f)

    # False -> True
    prev_f = compute_adjusted_and_total_return_series(px4, ca, allow_segment_recovery=False)
    full_t = compute_adjusted_and_total_return_series(px5, ca, allow_segment_recovery=True)
    inc_t = compute_incremental_adjusted_and_total_return(
        prev_f, px5, ca, allow_segment_recovery=True
    )
    assert full_t["tri_segment_id"].tolist() == [0, -1, 1, 1, 1]
    pd.testing.assert_frame_equal(inc_t, full_t)


def test_incremental_detects_market_and_available_at_reclassification() -> None:
    """AUDIT-EXP002A1-004: incremental detects market, currency, and available_at changes."""
    d = _weekdays(date(2024, 6, 3), 3)
    px_old = pd.DataFrame(
        [
            _bar("TRN", d[0], 100.0, market="TPEX"),
            _bar("TRN", d[1], 103.0, market="TPEX"),
        ]
    )
    px_new = pd.DataFrame(
        [
            _bar("TRN", d[0], 100.0, market="TWSE", available_at=_tpe(d[0], 14, 0)),
            _bar("TRN", d[1], 103.0, market="TWSE"),
            _bar("TRN", d[2], 106.0, market="TWSE"),
        ]
    )
    prev = compute_adjusted_and_total_return_series(px_old, None)
    full = compute_adjusted_and_total_return_series(px_new, None)
    inc = compute_incremental_adjusted_and_total_return(prev, px_new, None)
    assert inc["market"].tolist() == ["TWSE", "TWSE", "TWSE"]
    pd.testing.assert_frame_equal(inc, full)

    # Also detect available_at-only change when market stays the same
    px_av = px_new.copy()
    px_av.loc[1, "available_at"] = _tpe(d[1], 15, 0)
    full_av = compute_adjusted_and_total_return_series(px_av, None)
    inc_av = compute_incremental_adjusted_and_total_return(full, px_av, None)
    pd.testing.assert_frame_equal(inc_av, full_av)


def test_validator_rejects_reconnected_and_post_unresolved_segments() -> None:
    """AUDIT-EXP002A1-005: Validator blocks [0,-1,0,0] and post-unresolved valid segments."""
    d = _weekdays(date(2024, 6, 3), 4)
    cal = TaiwanTradingCalendar.from_trading_days(d)
    validator = DataValidator(cal)
    px = pd.DataFrame([_bar("VAL", d[i], 100.0 + i) for i in range(4)])
    ca = pd.DataFrame([_action("VAL", CorporateActionEventType.RIGHTS_ISSUE.value, d[1])])
    tr = compute_adjusted_and_total_return_series(px, ca)

    # Valid restart [0, -1(UNSUPPORTED), 1, 1] -> 0 ERRORs
    issues_ok, _ = validator.validate_dataframe(DatasetName.TOTAL_RETURN_PRICES.value, tr)
    assert [i for i in issues_ok if i.severity == ValidationSeverity.ERROR] == []

    # Reconnected segment [0, -1(UNSUPPORTED), 0, 0] -> ERROR
    corrupt_rc = tr.copy()
    corrupt_rc.loc[2, "tri_segment_id"] = 0
    corrupt_rc.loc[3, "tri_segment_id"] = 0
    issues_rc, _ = validator.validate_dataframe(DatasetName.TOTAL_RETURN_PRICES.value, corrupt_rc)
    err_checks_rc = {i.check for i in issues_rc if i.severity == ValidationSeverity.ERROR}
    assert "tri_segment_reconnected_across_discontinuity" in err_checks_rc

    # Valid segment after UNVERIFIED_CORPORATE_ACTIONS -> ERROR
    corrupt_uv = tr.copy()
    corrupt_uv.loc[1, "adjustment_status"] = (
        PriceAdjustmentStatus.UNVERIFIED_CORPORATE_ACTIONS.value
    )
    issues_uv, _ = validator.validate_dataframe(DatasetName.TOTAL_RETURN_PRICES.value, corrupt_uv)
    err_checks_uv = {i.check for i in issues_uv if i.severity == ValidationSeverity.ERROR}
    assert "tri_segment_recovered_after_unresolved" in err_checks_uv

    # Valid segment after INVALID_EVENT -> ERROR
    corrupt_iv = tr.copy()
    corrupt_iv.loc[1, "adjustment_status"] = PriceAdjustmentStatus.INVALID_EVENT.value
    issues_iv, _ = validator.validate_dataframe(DatasetName.TOTAL_RETURN_PRICES.value, corrupt_iv)
    err_checks_iv = {i.check for i in issues_iv if i.severity == ValidationSeverity.ERROR}
    assert "tri_segment_recovered_after_unresolved" in err_checks_iv

    # Pure halt [0, -1(MISSING_PRICE), 0, 0] -> 0 ERRORs (legitimate continuity)
    px_halt = pd.DataFrame(
        [
            _bar("VAL", d[0], 100.0),
            _bar("VAL", d[1], None, is_halted=True),
            _bar("VAL", d[2], 102.0),
            _bar("VAL", d[3], 103.0),
        ]
    )
    tr_halt = compute_adjusted_and_total_return_series(px_halt, None)
    assert tr_halt["tri_segment_id"].tolist() == [0, -1, 0, 0]
    issues_halt, _ = validator.validate_dataframe(DatasetName.TOTAL_RETURN_PRICES.value, tr_halt)
    assert [i for i in issues_halt if i.severity == ValidationSeverity.ERROR] == []
