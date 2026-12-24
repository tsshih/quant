"""Final independent re-audit: 2,500 randomized & 9-symbol real market verification (Sec 10-11)."""

from __future__ import annotations

import random
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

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
    compute_open_to_open_holding_return,
    compute_tri_window_return,
)
from twquant.data.calendar import TaiwanTradingCalendar
from twquant.data.corporate_actions import (
    CorporateActionValidationStatus,
    compute_event_id,
)
from twquant.data.loader import PointInTimeDataLoader
from twquant.data.schemas import DatasetName, StorageTier
from twquant.data.storage import ParquetDuckDBStorage
from twquant.domain import TAIPEI_TZ, Currency

FINAL_AUDIT_SEED = 20261223
SCENARIO_COUNT = 2500


def _tpe(y: int, m: int, d: int, hh: int = 13, mm: int = 30) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=TAIPEI_TZ)


def test_2500_randomized_scenarios_against_independent_chronological_ledger() -> None:
    """Run 2,500 deterministic randomized scenarios (seed=20261223) with adversarial edge cases.

    Separately tracks valid numerical checks vs unsupported/rejected classifications so
    rejected scenarios are NEVER counted as numerical passes.
    """
    rng = random.Random(FINAL_AUDIT_SEED)
    base_day = date(2024, 1, 2)

    valid_tri_obs = 0
    rejected_tri_obs = 0
    valid_open_direct = 0
    rejected_open_direct = 0
    valid_open_index_ratio = 0
    total_events = 0

    max_abs_tri = 0.0
    max_rel_tri = 0.0
    max_abs_daily_ret = 0.0
    max_abs_open_direct = 0.0
    max_rel_open_direct = 0.0
    max_abs_open_ratio = 0.0
    max_rel_open_ratio = 0.0

    for sc in range(SCENARIO_COUNT):
        n_days = rng.randint(6, 14)
        dates = [base_day + timedelta(days=i) for i in range(n_days)]
        price = Decimal(str(round(rng.uniform(8.0, 600.0), 2)))

        # Decide suspension runs (adversarial multi-day suspensions)
        halted_indices: set[int] = set()
        if rng.random() < 0.55:
            h_start = rng.randint(1, n_days - 3)
            h_len = rng.randint(1, min(3, n_days - h_start - 1))
            halted_indices = set(range(h_start, h_start + h_len))

        # Generate raw bars and corporate actions
        ledger_bars: list[LedgerBar] = []
        dp_rows: list[dict[str, Any]] = []
        ledger_events: list[LedgerEvent] = []
        ca_rows: list[dict[str, Any]] = []

        inject_unsup = rng.random() < 0.25
        unsup_idx = rng.randint(1, n_days - 2) if inject_unsup else -1

        for idx, d in enumerate(dates):
            # Possibly emit events on idx >= 1
            day_share_mult = Decimal("1")
            day_cash_tot = Decimal("0")
            if idx >= 1:
                if idx == unsup_idx:
                    ev_t = rng.choice(["RIGHTS_ISSUE", "CAPITAL_REDUCTION"])
                    val_st = (
                        CorporateActionValidationStatus.UNSUPPORTED_EVENT_TYPE.value
                        if ev_t == "RIGHTS_ISSUE"
                        else CorporateActionValidationStatus.UNSUPPORTED_MISSING_TERMS.value
                    )
                    ledger_events.append(LedgerEvent(d, ev_t, None, None, is_supported=False))
                    ca_rows.append(
                        {
                            "event_id": compute_event_id("9999", ev_t, d),
                            "symbol": "9999",
                            "event_type": ev_t,
                            "action_type": ev_t,
                            "announcement_at": _tpe(d.year, d.month, d.day, 9, 0),
                            "available_at": _tpe(d.year, d.month, d.day, 9, 0),
                            "effective_date": d,
                            "ex_date": d,
                            "payment_date": None,
                            "cash_per_old_share": float("nan"),
                            "shares_after_per_old_share": float("nan"),
                            "cash_per_share": float("nan"),
                            "share_ratio": float("nan"),
                            "currency": Currency.TWD.value,
                            "source": "finmind",
                            "source_event_id": f"sc{sc}:{idx}:u",
                            "revision": 0,
                            "validation_status": val_st,
                            "notes": None,
                        }
                    )
                    total_events += 1
                else:
                    if rng.random() < 0.30:
                        c_amt = Decimal(str(round(rng.uniform(0.1, float(price) * 0.08), 4)))
                        day_cash_tot += c_amt
                        ledger_events.append(LedgerEvent(d, "CASH_DIVIDEND", c_amt, Decimal("1")))
                        ca_rows.append(
                            {
                                "event_id": compute_event_id("9999", "CASH_DIVIDEND", d),
                                "symbol": "9999",
                                "event_type": "CASH_DIVIDEND",
                                "action_type": "CASH_DIVIDEND",
                                "announcement_at": _tpe(d.year, d.month, d.day, 9, 0),
                                "available_at": _tpe(d.year, d.month, d.day, 9, 0),
                                "effective_date": d,
                                "ex_date": d,
                                "payment_date": None,
                                "cash_per_old_share": float(c_amt),
                                "shares_after_per_old_share": 1.0,
                                "cash_per_share": float(c_amt),
                                "share_ratio": 1.0,
                                "currency": Currency.TWD.value,
                                "source": "finmind",
                                "source_event_id": f"sc{sc}:{idx}:c",
                                "revision": 0,
                                "validation_status": "VERIFIED",
                                "notes": None,
                            }
                        )
                        total_events += 1
                    if rng.random() < 0.18:
                        kind = rng.choice(["STOCK_SPLIT", "REVERSE_SPLIT", "STOCK_DIVIDEND"])
                        if kind == "STOCK_SPLIT":
                            mult = Decimal(str(rng.choice([2, 3, 4, 5])))
                        elif kind == "REVERSE_SPLIT":
                            mult = Decimal("1") / Decimal(str(rng.choice([2, 4, 5])))
                        else:
                            mult = Decimal("1") + Decimal(str(round(rng.uniform(0.01, 0.25), 6)))
                        day_share_mult *= mult
                        ledger_events.append(LedgerEvent(d, kind, Decimal("0"), mult))
                        ca_rows.append(
                            {
                                "event_id": compute_event_id("9999", kind, d),
                                "symbol": "9999",
                                "event_type": kind,
                                "action_type": kind,
                                "announcement_at": _tpe(d.year, d.month, d.day, 9, 0),
                                "available_at": _tpe(d.year, d.month, d.day, 9, 0),
                                "effective_date": d,
                                "ex_date": d,
                                "payment_date": None,
                                "cash_per_old_share": 0.0,
                                "shares_after_per_old_share": float(mult),
                                "cash_per_share": 0.0,
                                "share_ratio": float(mult),
                                "currency": Currency.TWD.value,
                                "source": "finmind",
                                "source_event_id": f"sc{sc}:{idx}:s",
                                "revision": 0,
                                "validation_status": "VERIFIED",
                                "notes": None,
                            }
                        )
                        total_events += 1

            # Mechanically adjust price for realistic ex-price path
            price = max(Decimal("1.00"), (price - day_cash_tot) / day_share_mult)
            if idx in halted_indices:
                ledger_bars.append(LedgerBar(d, None, None, None, None, is_suspended=True))
                dp_rows.append(
                    {
                        "date": d,
                        "symbol": "9999",
                        "open": float("nan"),
                        "high": float("nan"),
                        "low": float("nan"),
                        "close": float("nan"),
                        "volume": 0,
                        "turnover": 0.0,
                        "is_halted": True,
                        "trading_status": "SUSPENDED",
                        "currency": Currency.TWD.value,
                        "market": "TWSE",
                        "research_eligible": True,
                        "available_at": _tpe(d.year, d.month, d.day, 13, 30),
                    }
                )
            else:
                open_p = max(
                    Decimal("0.50"),
                    (price * Decimal(str(round(rng.uniform(0.96, 1.04), 4)))).quantize(
                        Decimal("0.01")
                    ),
                )
                close_p = max(
                    Decimal("0.50"),
                    (price * Decimal(str(round(rng.uniform(0.95, 1.05), 4)))).quantize(
                        Decimal("0.01")
                    ),
                )
                price = close_p
                hi_p = max(open_p, close_p)
                lo_p = min(open_p, close_p)
                ledger_bars.append(LedgerBar(d, open_p, hi_p, lo_p, close_p, is_suspended=False))
                dp_rows.append(
                    {
                        "date": d,
                        "symbol": "9999",
                        "open": float(open_p),
                        "high": float(hi_p),
                        "low": float(lo_p),
                        "close": float(close_p),
                        "volume": 100_000,
                        "turnover": float(close_p) * 100_000.0,
                        "is_halted": False,
                        "trading_status": "TRADING",
                        "currency": Currency.TWD.value,
                        "market": "TWSE",
                        "research_eligible": True,
                        "available_at": _tpe(d.year, d.month, d.day, 13, 30),
                    }
                )

        # Permute corporate actions randomly before feeding to production
        rng.shuffle(ca_rows)
        dp_df = pd.DataFrame(dp_rows)
        ca_df = pd.DataFrame(ca_rows) if ca_rows else None

        prod_tr = compute_adjusted_and_total_return_series(dp_df, ca_df)
        ref_cc = run_close_to_close_ledger(ledger_bars, ledger_events, allow_segment_recovery=True)

        for row_i, ref_row in enumerate(ref_cc):
            p_row = prod_tr.iloc[row_i]
            assert int(p_row["tri_segment_id"]) == ref_row.segment_id
            if ref_row.is_valid:
                assert bool(p_row["is_adjustment_valid"])
                assert ref_row.tri is not None
                ref_tri_f = float(ref_row.tri)
                abs_tri = abs(float(p_row["total_return_index"]) - ref_tri_f)
                rel_tri = abs_tri / max(abs(ref_tri_f), 1e-12)
                max_abs_tri = max(max_abs_tri, abs_tri)
                max_rel_tri = max(max_rel_tri, rel_tri)
                assert rel_tri < 1e-11
                if ref_row.daily_return is None:
                    # Restarted segment opening bar MUST NOT fabricate daily return or exit index
                    assert pd.isna(p_row["daily_total_return"])
                    assert pd.isna(p_row["tr_open_exit"])
                else:
                    ref_ret_f = float(ref_row.daily_return)
                    abs_ret = abs(float(p_row["daily_total_return"]) - ref_ret_f)
                    max_abs_daily_ret = max(max_abs_daily_ret, abs_ret)
                    assert abs_ret < 1e-11
                valid_tri_obs += 1
            else:
                assert not bool(p_row["is_adjustment_valid"])
                assert int(p_row["tri_segment_id"]) == -1
                assert pd.isna(p_row["total_return_index"])
                assert pd.isna(p_row["daily_total_return"])
                rejected_tri_obs += 1

        # Test random open-to-open pair (entry_idx <= exit_idx)
        entry_i = rng.randint(0, n_days - 2)
        exit_i = rng.randint(entry_i, n_days - 1)
        d_ent, d_ext = dates[entry_i], dates[exit_i]

        hp_prod = compute_open_to_open_holding_return(
            dp_df, ca_df, symbol="9999", entry_date=d_ent, exit_date=d_ext
        )
        hp_ref = run_open_to_open_ledger(
            ledger_bars, ledger_events, entry_date=d_ent, exit_date=d_ext
        )

        if hp_ref.is_valid:
            assert hp_prod.is_valid
            assert hp_ref.gross_return is not None and hp_ref.net_return is not None
            abs_err = abs(hp_prod.net_return - float(hp_ref.net_return))
            rel_err = abs(hp_prod.gross_return - float(hp_ref.gross_return)) / float(
                hp_ref.gross_return
            )
            max_abs_open_direct = max(max_abs_open_direct, abs_err)
            max_rel_open_direct = max(max_rel_open_direct, rel_err)
            assert abs_err < 1e-11
            assert rel_err < 1e-11
            valid_open_direct += 1

            # Also check tr_open_exit / tr_open_entry when d_ent < d_ext and both TRI rows
            # belong to the SAME valid segment (never divide across distinct segments!)
            if (
                d_ent < d_ext
                and bool(prod_tr.iloc[entry_i]["is_adjustment_valid"])
                and bool(prod_tr.iloc[exit_i]["is_adjustment_valid"])
                and int(prod_tr.iloc[entry_i]["tri_segment_id"])
                == int(prod_tr.iloc[exit_i]["tri_segment_id"])
                >= 0
            ):
                ratio_gross = float(prod_tr.iloc[exit_i]["tr_open_exit"]) / float(
                    prod_tr.iloc[entry_i]["tr_open_entry"]
                )
                abs_r = abs((ratio_gross - 1.0) - float(hp_ref.net_return))
                rel_r = abs(ratio_gross - float(hp_ref.gross_return)) / float(hp_ref.gross_return)
                max_abs_open_ratio = max(max_abs_open_ratio, abs_r)
                max_rel_open_ratio = max(max_rel_open_ratio, rel_r)
                assert abs_r < 1e-11
                assert rel_r < 1e-11
                valid_open_index_ratio += 1
        else:
            assert not hp_prod.is_valid
            assert np.isnan(hp_prod.net_return)
            # If both endpoints are valid TRI rows in different segments, compute_tri_window_return
            # MUST explicitly block cross-segment division with CROSS_SEGMENT_DISCONTINUITY.
            if (
                d_ent < d_ext
                and bool(prod_tr.iloc[entry_i]["is_adjustment_valid"])
                and bool(prod_tr.iloc[exit_i]["is_adjustment_valid"])
            ):
                r_x, ok_x, reason_x = compute_tri_window_return(
                    prod_tr.iloc[entry_i]["total_return_index"],
                    prod_tr.iloc[exit_i]["total_return_index"],
                    prod_tr.iloc[entry_i]["tri_segment_id"],
                    prod_tr.iloc[exit_i]["tri_segment_id"],
                )
                assert not ok_x
                assert np.isnan(r_x)
                assert reason_x == HoldingPeriodReturnStatus.CROSS_SEGMENT_DISCONTINUITY.value
            rejected_open_direct += 1

    assert valid_tri_obs > 10_000
    assert rejected_tri_obs > 800
    assert valid_open_direct > 1_500
    assert rejected_open_direct > 200
    assert total_events > 5_000


def test_real_nine_symbol_dataset_independent_ledger_reverification() -> None:
    """Independently verify all 9 real local symbols against the 50-digit Decimal ledger."""
    data_root = Path("./data")
    if not (data_root / "processed" / "total_return_prices" / "_manifest.json").is_file():
        pytest.skip("Local ./data dataset not present")

    storage = ParquetDuckDBStorage(data_root)
    dp = storage.read(DatasetName.DAILY_PRICES.value, tier=StorageTier.PROCESSED)
    ca = storage.read(DatasetName.CORPORATE_ACTIONS.value, tier=StorageTier.PROCESSED)
    tr = storage.read(DatasetName.TOTAL_RETURN_PRICES.value, tier=StorageTier.PROCESSED)
    cal = TaiwanTradingCalendar.from_dataframe(
        storage.read(DatasetName.TRADING_CALENDAR.value, tier=StorageTier.PROCESSED)
    )

    expected_symbols = {"0050", "1563", "1701", "2317", "2330", "2884", "2888", "3481", "6488"}
    assert set(tr["symbol"].unique()) == expected_symbols

    # Verify raw prices untouched across RAW / PROCESSED / total_return_prices
    dp_elig = dp[dp["research_eligible"].astype(bool)].copy()
    assert len(dp_elig) == len(tr)

    # Stored ./data/processed/total_return_prices may be legacy unsegmented (no tri_segment_id)
    # or segmented (has tri_segment_id); match the stored schema explicitly without guessing.
    stored_is_segmented = "tri_segment_id" in tr.columns

    # Reconstruct every symbol's close-to-close TRI & open-to-open windows via independent ledger
    for sym in sorted(expected_symbols):
        s_dp = dp_elig[dp_elig["symbol"] == sym].sort_values("date").reset_index(drop=True)
        s_tr = tr[tr["symbol"] == sym].sort_values("date").reset_index(drop=True)
        s_ca = ca[ca["symbol"] == sym]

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
        ref_rows = run_close_to_close_ledger(
            lbars, levs, allow_segment_recovery=stored_is_segmented
        )
        assert len(ref_rows) == len(s_tr)
        for i, rr in enumerate(ref_rows):
            pr = s_tr.iloc[i]
            if stored_is_segmented:
                assert int(pr["tri_segment_id"]) == rr.segment_id
            if rr.is_valid:
                assert bool(pr["is_adjustment_valid"])
                assert rr.tri is not None
                assert float(pr["total_return_index"]) == pytest.approx(
                    float(rr.tri), rel=1e-12, abs=1e-12
                )
            else:
                assert not bool(pr["is_adjustment_valid"])
                assert pd.isna(pr["total_return_index"])

    # Verify PIT loader view for 2888 under EXP002A.1 segmented contract:
    # - 2024-07-11 (rights issue) MUST remain UNSUPPORTED_CORPORATE_ACTION / seg=-1 / TRI=NaN
    # - 2024-07-12 opens segment 1 (TRI=100.0, daily_total_return=NaN, tr_open_exit=NaN)
    # - 2024-08-01 is VALID in segment 1, and cross-segment (2024-07-10 -> 2024-08-01) is blocked
    loader = PointInTimeDataLoader(storage, cal, strict_research_scope=True)
    v_2888 = loader.view(_tpe(2024, 8, 1, 18, 0), lookback_days=61)
    tr_2888 = (
        v_2888.total_return_prices[v_2888.total_return_prices["symbol"] == "2888"]
        .sort_values("date")
        .reset_index(drop=True)
    )
    row_pre = tr_2888[tr_2888["date"] == date(2024, 7, 10)].iloc[0]
    row_brk = tr_2888[tr_2888["date"] == date(2024, 7, 11)].iloc[0]
    row_rst = tr_2888[tr_2888["date"] == date(2024, 7, 12)].iloc[0]
    row_end = tr_2888[tr_2888["date"] == date(2024, 8, 1)].iloc[0]

    assert int(row_pre["tri_segment_id"]) == 0 and bool(row_pre["is_adjustment_valid"])
    assert int(row_brk["tri_segment_id"]) == -1 and not bool(row_brk["is_adjustment_valid"])
    assert row_brk["adjustment_status"] == PriceAdjustmentStatus.UNSUPPORTED_CORPORATE_ACTION.value
    assert pd.isna(row_brk["total_return_index"])

    assert int(row_rst["tri_segment_id"]) == 1 and bool(row_rst["is_adjustment_valid"])
    assert float(row_rst["total_return_index"]) == pytest.approx(100.0, abs=1e-12)
    assert pd.isna(row_rst["daily_total_return"])
    assert pd.isna(row_rst["tr_open_exit"])

    assert int(row_end["tri_segment_id"]) == 1 and bool(row_end["is_adjustment_valid"])
    assert row_end["adjustment_status"] == PriceAdjustmentStatus.VALID.value

    ret_cross, ok_cross, reason_cross = compute_tri_window_return(
        row_pre["total_return_index"],
        row_end["total_return_index"],
        row_pre["tri_segment_id"],
        row_end["tri_segment_id"],
    )
    assert not ok_cross and np.isnan(ret_cross)
    assert reason_cross == HoldingPeriodReturnStatus.CROSS_SEGMENT_DISCONTINUITY.value

    hp_2888 = compute_open_to_open_holding_return(
        dp, ca, symbol="2888", entry_date=date(2024, 7, 10), exit_date=date(2024, 7, 12)
    )
    assert not hp_2888.is_valid
    assert hp_2888.status == "UNSUPPORTED_CORPORATE_ACTION"

    hp_3481 = compute_open_to_open_holding_return(
        dp, ca, symbol="3481", entry_date=date(2024, 8, 14), exit_date=date(2024, 8, 27)
    )
    assert not hp_3481.is_valid
    assert hp_3481.status == "UNSUPPORTED_CORPORATE_ACTION"
