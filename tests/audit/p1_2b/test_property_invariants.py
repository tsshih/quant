"""Property-based financial invariant audit tests (>= 1,000 deterministic randomized scenarios).

Verifies all 12 Section 3 financial invariants against both independent Decimal references
and records maximum absolute/relative numerical errors.
"""

from __future__ import annotations

import random
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

import numpy as np
import pandas as pd
import pytest

from tests.audit.p1_2b.reference_engine import (
    RefEvent,
    RefPriceBar,
    investor_portfolio_reference,
    scalar_decimal_reference,
)
from twquant.data.adjustments import compute_adjusted_and_total_return_series
from twquant.data.corporate_actions import (
    CorporateActionEventType,
    CorporateActionValidationStatus,
    compute_event_id,
    deduplicate_corporate_actions,
)
from twquant.domain import TAIPEI_TZ

NUM_SCENARIOS = 1_000
RNG_SEED = 20261221


def _build_scenario(
    rng: random.Random,
    scenario_id: int,
    *,
    n_days: int = 12,
) -> tuple[pd.DataFrame, pd.DataFrame, list[RefPriceBar], list[RefEvent]]:
    """Generate one deterministic valid multi-day price and corporate action scenario."""
    sym = f"S{scenario_id:04d}"
    start_d = date(2024, 1, 2)
    days = [start_d + timedelta(days=i) for i in range(n_days)]

    price = round(rng.uniform(10.0, 1200.0), 2)
    price_rows: list[dict[str, Any]] = []
    ca_rows: list[dict[str, Any]] = []
    ref_bars: list[RefPriceBar] = []
    ref_events: list[RefEvent] = []

    for i, d in enumerate(days):
        if i == 0:
            curr_close = price
        else:
            # Random market move in [-9%, +9%]
            mkt_mult = rng.uniform(0.91, 1.09)
            day_share_ratio = 1.0
            day_cash = 0.0

            # Decide corporate actions on day i (about 35% of days have 1 or 2 events)
            roll = rng.random()
            if roll < 0.14:
                # Cash dividend: 0.5% to 12% of prior price
                cash = round(price * rng.uniform(0.005, 0.12), 4)
                day_cash += cash
                ca_rows.append(
                    _action_row(
                        sym, CorporateActionEventType.CASH_DIVIDEND.value, d, cash=cash, ratio=1.0
                    )
                )
                ref_events.append(
                    RefEvent(d, "CASH_DIVIDEND", cash_per_old_share=Decimal(str(cash)))
                )
            elif roll < 0.21:
                # Forward stock split
                k = rng.choice([2, 3, 4, 5, 10])
                day_share_ratio *= float(k)
                ca_rows.append(
                    _action_row(
                        sym, CorporateActionEventType.STOCK_SPLIT.value, d, cash=0.0, ratio=float(k)
                    )
                )
                ref_events.append(
                    RefEvent(d, "STOCK_SPLIT", shares_after_per_old_share=Decimal(str(k)))
                )
            elif roll < 0.26:
                # Reverse split
                k = rng.choice([2, 4, 5, 10])
                ratio = 1.0 / float(k)
                day_share_ratio *= ratio
                ca_rows.append(
                    _action_row(
                        sym, CorporateActionEventType.REVERSE_SPLIT.value, d, cash=0.0, ratio=ratio
                    )
                )
                ref_events.append(
                    RefEvent(d, "REVERSE_SPLIT", shares_after_per_old_share=Decimal(str(ratio)))
                )
            elif roll < 0.31:
                # Stock dividend
                bonus = round(rng.uniform(0.01, 0.25), 6)
                ratio = 1.0 + bonus
                day_share_ratio *= ratio
                ca_rows.append(
                    _action_row(
                        sym, CorporateActionEventType.STOCK_DIVIDEND.value, d, cash=0.0, ratio=ratio
                    )
                )
                ref_events.append(
                    RefEvent(d, "STOCK_DIVIDEND", shares_after_per_old_share=Decimal(str(ratio)))
                )
            elif roll < 0.36:
                # Combined same-day cash dividend + stock dividend (Taiwan standard)
                cash = round(price * rng.uniform(0.01, 0.08), 4)
                bonus = round(rng.uniform(0.01, 0.15), 6)
                ratio = 1.0 + bonus
                day_cash += cash
                day_share_ratio *= ratio
                ca_rows.append(
                    _action_row(
                        sym, CorporateActionEventType.CASH_DIVIDEND.value, d, cash=cash, ratio=1.0
                    )
                )
                ca_rows.append(
                    _action_row(
                        sym, CorporateActionEventType.STOCK_DIVIDEND.value, d, cash=0.0, ratio=ratio
                    )
                )
                ref_events.append(
                    RefEvent(d, "CASH_DIVIDEND", cash_per_old_share=Decimal(str(cash)))
                )
                ref_events.append(
                    RefEvent(d, "STOCK_DIVIDEND", shares_after_per_old_share=Decimal(str(ratio)))
                )
            elif roll < 0.39:
                # Verified capital reduction with cash refund + share reduction
                cash = round(price * rng.uniform(0.05, 0.20), 4)
                ratio = round(rng.uniform(0.50, 0.90), 4)
                day_cash += cash
                day_share_ratio *= ratio
                ca_rows.append(
                    _action_row(
                        sym,
                        CorporateActionEventType.CAPITAL_REDUCTION.value,
                        d,
                        cash=cash,
                        ratio=ratio,
                    )
                )
                ref_events.append(
                    RefEvent(
                        d,
                        "CAPITAL_REDUCTION",
                        cash_per_old_share=Decimal(str(cash)),
                        shares_after_per_old_share=Decimal(str(ratio)),
                    )
                )

            ex_ref = max(0.5, (price - day_cash) / day_share_ratio)
            curr_close = round(max(0.1, ex_ref * mkt_mult), 4)
            price = curr_close

        o_p = round(curr_close * rng.uniform(0.98, 1.02), 4)
        h_p = round(max(o_p, curr_close) * rng.uniform(1.0, 1.02), 4)
        l_p = round(min(o_p, curr_close) * rng.uniform(0.98, 1.0), 4)
        price_rows.append(
            {
                "date": d,
                "symbol": sym,
                "open": o_p,
                "high": h_p,
                "low": l_p,
                "close": curr_close,
                "volume": 100_000,
                "turnover": curr_close * 100_000,
                "currency": "TWD",
                "market": "TWSE",
                "research_eligible": True,
                "available_at": datetime(d.year, d.month, d.day, 13, 30, tzinfo=TAIPEI_TZ),
            }
        )
        ref_bars.append(
            RefPriceBar(
                d,
                Decimal(str(o_p)),
                Decimal(str(h_p)),
                Decimal(str(l_p)),
                Decimal(str(curr_close)),
            )
        )

    ca_df = pd.DataFrame(ca_rows) if ca_rows else pd.DataFrame()
    return pd.DataFrame(price_rows), ca_df, ref_bars, ref_events


def _action_row(
    sym: str,
    event_type: str,
    ex_date: date,
    *,
    cash: float,
    ratio: float,
    source: str = "twse",
) -> dict[str, Any]:
    return {
        "event_id": compute_event_id(sym, event_type, ex_date),
        "symbol": sym,
        "event_type": event_type,
        "action_type": event_type,
        "announcement_at": pd.NaT,
        "available_at": datetime(ex_date.year, ex_date.month, ex_date.day, 9, 0, tzinfo=TAIPEI_TZ),
        "effective_date": ex_date,
        "ex_date": ex_date,
        "payment_date": None,
        "cash_per_old_share": cash,
        "shares_after_per_old_share": ratio,
        "cash_per_share": cash,
        "share_ratio": ratio,
        "currency": "TWD",
        "source": source,
        "source_event_id": f"{sym}:{ex_date.isoformat()}:{event_type}:{source}",
        "revision": 0,
        "validation_status": CorporateActionValidationStatus.VERIFIED.value,
        "notes": None,
    }


def test_1000_randomized_scenarios_match_both_independent_references() -> None:
    """1,000 valid randomized scenarios: positive gross return, TRI compounding, raw immutability,
    and exact agreement with both Decimal scalar and investor portfolio references.
    """
    rng = random.Random(RNG_SEED)
    max_abs_ret_err = 0.0
    max_rel_tri_err = 0.0
    max_abs_tri_err = 0.0
    total_obs = 0

    for sid in range(NUM_SCENARIOS):
        prices_df, ca_df, ref_bars, ref_events = _build_scenario(rng, sid, n_days=10)
        prices_snapshot = prices_df.copy(deep=True)
        ca_snapshot = ca_df.copy(deep=True)

        prod = compute_adjusted_and_total_return_series(
            prices_df, ca_df if not ca_df.empty else None, base_index=100.0
        )

        # Invariant 12: Raw price immutability (input frames never mutated)
        pd.testing.assert_frame_equal(prices_df, prices_snapshot)
        if not ca_df.empty:
            pd.testing.assert_frame_equal(ca_df, ca_snapshot)
        np.testing.assert_array_equal(prod["raw_close"].to_numpy(), prices_df["close"].to_numpy())

        # Invariant 1: Positive gross return & positive TRI for valid positive inputs
        gross_returns = 1.0 + prod["daily_total_return"].to_numpy()
        assert np.all(gross_returns > 0.0)
        assert np.all(prod["total_return_index"].to_numpy() > 0.0)

        # Invariant 7: TRI compounding consistency (TRI_t == 100 * prod_{j=1..t} (1 + r_j))
        compounded = 100.0 * np.cumprod(gross_returns)
        assert np.allclose(
            prod["total_return_index"].to_numpy(), compounded, rtol=1e-12, atol=1e-12
        )

        # Cross-check against BOTH independent Decimal references
        ref1 = scalar_decimal_reference(ref_bars, ref_events, base_index=Decimal("100"))
        ref2 = investor_portfolio_reference(ref_bars, ref_events, initial_capital=Decimal("100"))

        for idx, (r1, r2) in enumerate(zip(ref1, ref2, strict=True)):
            assert r1.tri is not None and r2.tri is not None
            assert r1.daily_return is not None and r2.daily_return is not None
            assert abs(r1.tri - r2.tri) < Decimal("1e-35")

            prod_ret = float(prod.loc[idx, "daily_total_return"])
            prod_tri = float(prod.loc[idx, "total_return_index"])
            ref_ret = float(r1.daily_return)
            ref_tri = float(r1.tri)

            abs_ret_err = abs(prod_ret - ref_ret)
            abs_tri_err = abs(prod_tri - ref_tri)
            rel_tri_err = abs_tri_err / max(abs(ref_tri), 1e-30)

            max_abs_ret_err = max(max_abs_ret_err, abs_ret_err)
            max_abs_tri_err = max(max_abs_tri_err, abs_tri_err)
            max_rel_tri_err = max(max_rel_tri_err, rel_tri_err)
            total_obs += 1

    assert total_obs == NUM_SCENARIOS * 10
    assert max_abs_ret_err < 1e-12, f"max_abs_ret_err={max_abs_ret_err}"
    assert max_rel_tri_err < 1e-12, f"max_rel_tri_err={max_rel_tri_err}"


def test_algebraic_invariants_neutrality_scale_ordering_dedup_and_isolation() -> None:
    """Verify invariants 2, 3, 4, 5, 6, 8, 9, 10, 11 across randomized trials."""
    rng = random.Random(RNG_SEED + 1)
    d0, d1, d2 = date(2024, 6, 3), date(2024, 6, 4), date(2024, 6, 5)

    for trial in range(200):
        p0 = round(rng.uniform(15.0, 900.0), 2)
        p1_raw = round(p0 * rng.uniform(0.92, 1.08), 4)
        p2_raw = round(p1_raw * rng.uniform(0.92, 1.08), 4)

        # Invariant 2: No-action returns equal raw price returns
        df_no_act = pd.DataFrame(
            [
                _price_row("NOACT", d0, p0),
                _price_row("NOACT", d1, p1_raw),
                _price_row("NOACT", d2, p2_raw),
            ]
        )
        res_no_act = compute_adjusted_and_total_return_series(df_no_act, None)
        assert res_no_act.loc[1, "daily_total_return"] == pytest.approx(
            p1_raw / p0 - 1.0, abs=1e-14
        )
        assert res_no_act.loc[2, "daily_total_return"] == pytest.approx(
            p2_raw / p1_raw - 1.0, abs=1e-14
        )

        # Invariant 3: Pure split neutrality
        k = rng.choice([2, 3, 4, 5, 8, 10])
        df_split = pd.DataFrame([_price_row("SPL", d0, p0), _price_row("SPL", d1, p0 / k)])
        ca_split = pd.DataFrame(
            [
                _action_row(
                    "SPL", CorporateActionEventType.STOCK_SPLIT.value, d1, cash=0.0, ratio=float(k)
                )
            ]
        )
        res_split = compute_adjusted_and_total_return_series(df_split, ca_split)
        assert res_split.loc[1, "daily_total_return"] == pytest.approx(0.0, abs=1e-14)

        # Invariant 4: Reverse split neutrality
        rk = rng.choice([2, 4, 5, 10])
        df_rev = pd.DataFrame([_price_row("REV", d0, p0), _price_row("REV", d1, p0 * rk)])
        ca_rev = pd.DataFrame(
            [
                _action_row(
                    "REV",
                    CorporateActionEventType.REVERSE_SPLIT.value,
                    d1,
                    cash=0.0,
                    ratio=1.0 / rk,
                )
            ]
        )
        res_rev = compute_adjusted_and_total_return_series(df_rev, ca_rev)
        assert res_rev.loc[1, "daily_total_return"] == pytest.approx(0.0, abs=1e-14)

        # Invariant 5: Dividend neutrality under mechanical price adjustment
        cash = round(p0 * rng.uniform(0.01, 0.25), 4)
        df_div = pd.DataFrame([_price_row("DIV", d0, p0), _price_row("DIV", d1, p0 - cash)])
        ca_div = pd.DataFrame(
            [
                _action_row(
                    "DIV", CorporateActionEventType.CASH_DIVIDEND.value, d1, cash=cash, ratio=1.0
                )
            ]
        )
        res_div = compute_adjusted_and_total_return_series(df_div, ca_div)
        assert res_div.loc[1, "daily_total_return"] == pytest.approx(0.0, abs=1e-14)

        # Invariant 6: Price and cash scale invariance (multiplying prices & cash by alpha > 0)
        alpha = rng.uniform(0.01, 500.0)
        p1_div = round((p0 - cash) * rng.uniform(0.95, 1.05), 6)
        df_s1 = pd.DataFrame([_price_row("SC", d0, p0), _price_row("SC", d1, p1_div)])
        ca_s1 = pd.DataFrame(
            [
                _action_row(
                    "SC", CorporateActionEventType.CASH_DIVIDEND.value, d1, cash=cash, ratio=1.0
                )
            ]
        )
        df_s2 = pd.DataFrame(
            [_price_row("SC", d0, p0 * alpha), _price_row("SC", d1, p1_div * alpha)]
        )
        ca_s2 = pd.DataFrame(
            [
                _action_row(
                    "SC",
                    CorporateActionEventType.CASH_DIVIDEND.value,
                    d1,
                    cash=cash * alpha,
                    ratio=1.0,
                )
            ]
        )
        r_s1 = compute_adjusted_and_total_return_series(df_s1, ca_s1)
        r_s2 = compute_adjusted_and_total_return_series(df_s2, ca_s2)
        assert r_s1.loc[1, "daily_total_return"] == pytest.approx(
            r_s2.loc[1, "daily_total_return"], abs=1e-13
        )
        assert r_s1.loc[1, "total_return_index"] == pytest.approx(
            r_s2.loc[1, "total_return_index"], rel=1e-13
        )

        # Invariant 8 & 11: Same-day event composition correctness & ordering determinism
        bonus_ratio = 1.0 + round(rng.uniform(0.02, 0.2), 6)
        ev_a = _action_row(
            "ORD", CorporateActionEventType.CASH_DIVIDEND.value, d1, cash=cash, ratio=1.0
        )
        ev_b = _action_row(
            "ORD", CorporateActionEventType.STOCK_DIVIDEND.value, d1, cash=0.0, ratio=bonus_ratio
        )
        ev_c = _action_row(
            "ORD", CorporateActionEventType.STOCK_SPLIT.value, d1, cash=0.0, ratio=2.0
        )
        df_ord = pd.DataFrame(
            [_price_row("ORD", d0, p0), _price_row("ORD", d1, p1_div / (2.0 * bonus_ratio))]
        )
        r_abc = compute_adjusted_and_total_return_series(df_ord, pd.DataFrame([ev_a, ev_b, ev_c]))
        r_cba = compute_adjusted_and_total_return_series(df_ord, pd.DataFrame([ev_c, ev_b, ev_a]))
        pd.testing.assert_frame_equal(r_abc, r_cba)
        expected_gross = ((p1_div / (2.0 * bonus_ratio)) * (2.0 * bonus_ratio) + cash) / p0
        assert 1.0 + r_abc.loc[1, "daily_total_return"] == pytest.approx(expected_gross, rel=1e-13)

        # Invariant 9: Duplicate ingestion idempotency
        ca_dup = pd.DataFrame([ev_a, ev_a, ev_b, ev_b, ev_c])
        r_dup = compute_adjusted_and_total_return_series(df_ord, ca_dup)
        pd.testing.assert_frame_equal(r_abc, r_dup)
        assert len(deduplicate_corporate_actions(ca_dup)) == 3

        # Invariant 10: No cross-symbol contamination
        if trial < 50:
            df_multi = pd.concat([df_no_act, df_split, df_div], ignore_index=True)
            ca_multi = pd.concat([ca_split, ca_div], ignore_index=True)
            res_multi = compute_adjusted_and_total_return_series(df_multi, ca_multi)
            for sym, expected_df in [("NOACT", res_no_act), ("SPL", res_split), ("DIV", res_div)]:
                sub = res_multi[res_multi["symbol"] == sym].reset_index(drop=True)
                num_cols = [c for c in sub.columns if c != "applied_event_ids"]
                pd.testing.assert_frame_equal(sub[num_cols], expected_df[num_cols])
                assert sub["applied_event_ids"].fillna("").tolist() == (
                    expected_df["applied_event_ids"].fillna("").tolist()
                )


def _price_row(sym: str, d: date, close: float) -> dict[str, Any]:
    return {
        "date": d,
        "symbol": sym,
        "open": close,
        "high": close,
        "low": close,
        "close": close,
        "volume": 100_000,
        "turnover": close * 100_000,
        "currency": "TWD",
        "market": "TWSE",
        "research_eligible": True,
        "available_at": datetime(d.year, d.month, d.day, 13, 30, tzinfo=TAIPEI_TZ),
    }
