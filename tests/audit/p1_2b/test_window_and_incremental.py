"""Independent Window Independence (Section 5) and Full vs Incremental (Section 6) audit tests.

Covers:
- Section 5: 20-day, 60-day, 120-day interval return invariance across different historical
  start dates, constant TRI rebasing factor, corporate actions prior to lookback window.
- Section 6: Isolated temporary directory comparison of full replay vs incremental batches
  including batch-boundary events, overlapping downloads, duplicates, historical corrections
  (revision=1 AND same-revision higher-authority source AND historical price revision),
  out-of-order arrivals, late-arriving dividends, interrupted updates, missing intervals,
  and unsynced-symbol corporate action coverage detection.
"""

from __future__ import annotations

import random
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from twquant.data.adjustments import (
    compute_adjusted_and_total_return_series,
    compute_incremental_adjusted_and_total_return,
)
from twquant.data.calendar import TaiwanTradingCalendar
from twquant.data.corporate_actions import (
    CorporateActionEventType,
    CorporateActionValidationStatus,
    ValuationMetricStatus,
    compute_event_id,
)
from twquant.data.loader import PointInTimeDataLoader
from twquant.data.providers import DataProviderError, InMemoryDataProvider
from twquant.data.schemas import DatasetName, StorageTier
from twquant.data.storage import ParquetDuckDBStorage
from twquant.data.sync import DataSyncPipeline
from twquant.domain import TAIPEI_TZ


def _tpe(d: date, hh: int = 13, mm: int = 30) -> datetime:
    return datetime(d.year, d.month, d.day, hh, mm, tzinfo=TAIPEI_TZ)


def _generate_long_series(
    n_days: int = 240,
    seed: int = 12345,
) -> tuple[list[date], pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Generate a deterministic 240-trading-day multi-symbol dataset with rich corporate actions."""
    rng = random.Random(seed)
    days: list[date] = []
    cur = date(2024, 1, 2)
    while len(days) < n_days:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)

    price_rows: list[dict[str, Any]] = []
    ca_rows: list[dict[str, Any]] = []
    val_rows: list[dict[str, Any]] = []

    for sym, init_p, mkt in [
        ("2330", 600.0, "TWSE"),
        ("0050", 140.0, "TWSE"),
        ("6488", 520.0, "TPEX"),
    ]:
        p = init_p
        for idx, d in enumerate(days):
            s_ratio = 1.0
            cash = 0.0
            if idx == 25:
                cash = round(p * 0.02, 4)
                ca_rows.append(
                    _ca_row(
                        sym, CorporateActionEventType.CASH_DIVIDEND.value, d, cash=cash, ratio=1.0
                    )
                )
            elif idx == 55 and sym == "0050":
                s_ratio = 4.0
                ca_rows.append(
                    _ca_row(sym, CorporateActionEventType.STOCK_SPLIT.value, d, cash=0.0, ratio=4.0)
                )
            elif idx == 95:
                cash = round(p * 0.03, 4)
                s_ratio = 1.05 if sym == "2330" else 1.0
                ca_rows.append(
                    _ca_row(
                        sym, CorporateActionEventType.CASH_DIVIDEND.value, d, cash=cash, ratio=1.0
                    )
                )
                if s_ratio > 1.0:
                    ca_rows.append(
                        _ca_row(
                            sym,
                            CorporateActionEventType.STOCK_DIVIDEND.value,
                            d,
                            cash=0.0,
                            ratio=s_ratio,
                        )
                    )
            elif idx == 150:
                cash = round(p * 0.025, 4)
                ca_rows.append(
                    _ca_row(
                        sym, CorporateActionEventType.CASH_DIVIDEND.value, d, cash=cash, ratio=1.0
                    )
                )
            elif idx == 190 and sym == "6488":
                s_ratio = 0.5
                ca_rows.append(
                    _ca_row(
                        sym, CorporateActionEventType.REVERSE_SPLIT.value, d, cash=0.0, ratio=0.5
                    )
                )

            if idx > 0:
                ex_ref = max(1.0, (p - cash) / s_ratio)
                p = round(ex_ref * rng.uniform(0.97, 1.035), 4)

            price_rows.append(
                {
                    "date": d,
                    "symbol": sym,
                    "open": round(p * 0.998, 4),
                    "high": round(p * 1.01, 4),
                    "low": round(p * 0.99, 4),
                    "close": p,
                    "volume": 500_000,
                    "turnover": round(p * 500_000, 2),
                    "is_halted": False,
                    "trading_status": "TRADING",
                    "currency": "TWD",
                    "market": mkt,
                    "research_eligible": True,
                    "available_at": _tpe(d, 13, 30),
                }
            )
            val_rows.append(
                {
                    "date": d,
                    "symbol": sym,
                    "pe": round(15.0 + rng.uniform(-2.0, 5.0), 2),
                    "pb": round(2.5 + rng.uniform(-0.3, 0.8), 2),
                    "dividend_yield": round(rng.uniform(1.0, 4.5), 2),
                    "pe_status": ValuationMetricStatus.VALID.value,
                    "pb_status": ValuationMetricStatus.VALID.value,
                    "dividend_yield_status": ValuationMetricStatus.VALID.value,
                    "market": mkt,
                    "research_eligible": True,
                    "source": "finmind",
                    "available_at": _tpe(d, 13, 30),
                }
            )

    return days, pd.DataFrame(price_rows), pd.DataFrame(ca_rows), pd.DataFrame(val_rows)


def _ca_row(
    sym: str,
    ev_type: str,
    ex_d: date,
    *,
    cash: float,
    ratio: float,
    source: str = "finmind",
    revision: int = 0,
    available_at: datetime | None = None,
) -> dict[str, Any]:
    avail = available_at or _tpe(ex_d, 9, 0)
    return {
        "event_id": compute_event_id(sym, ev_type, ex_d),
        "symbol": sym,
        "event_type": ev_type,
        "action_type": ev_type,
        "announcement_at": avail,
        "available_at": avail,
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


# =====================================================================
# SECTION 5: WINDOW INDEPENDENCE
# =====================================================================


def test_window_independence_20_60_120_day_returns_and_constant_rebasing() -> None:
    """Overlapping 20-day, 60-day, and 120-day returns MUST be identical regardless of
    how much earlier price and corporate action history precedes the input window.
    TRI absolute levels must differ strictly by a constant rebasing factor.
    """
    days, prices_full, ca_full, _ = _generate_long_series(n_days=240)
    tr_full = compute_adjusted_and_total_return_series(prices_full, ca_full, base_index=100.0)

    # Test multiple truncated start dates (before/after splits & dividends, and right ON an ex-date)
    for start_idx in (30, 55, 70, 100):
        start_d = days[start_idx]
        prices_sub = prices_full[prices_full["date"] >= start_d].copy()
        # Pass FULL corporate_actions history (including events BEFORE start_d!)
        tr_sub = compute_adjusted_and_total_return_series(prices_sub, ca_full, base_index=100.0)

        for sym in ("2330", "0050", "6488"):
            f_sym = tr_full[(tr_full["symbol"] == sym) & (tr_full["date"] >= start_d)].reset_index(
                drop=True
            )
            s_sym = tr_sub[tr_sub["symbol"] == sym].reset_index(drop=True)
            assert len(f_sym) == len(s_sym)

            # 1. Constant rebasing ratio on TRI across the entire overlap
            ratios = f_sym["total_return_index"].to_numpy() / s_sym["total_return_index"].to_numpy()
            expected_rebase = f_sym.loc[0, "total_return_index"] / 100.0
            assert np.allclose(ratios, expected_rebase, rtol=1e-12, atol=1e-12), (
                f"TRI rebasing ratio drifted for {sym} start_idx={start_idx}"
            )

            # 2. Constant rebasing ratio on split-adjusted adj_close
            adj_ratios = f_sym["adj_close"].to_numpy() / s_sym["adj_close"].to_numpy()
            expected_adj_rebase = f_sym.loc[0, "cum_share_factor"]
            assert np.allclose(adj_ratios, expected_adj_rebase, rtol=1e-12, atol=1e-12)

            # 3. Exact 20-day, 60-day, and 120-day interval returns
            tri_f = f_sym["total_return_index"].to_numpy()
            tri_s = s_sym["total_return_index"].to_numpy()
            for horizon in (20, 60, 120):
                if len(tri_f) <= horizon:
                    continue
                ret_f = tri_f[horizon:] / tri_f[:-horizon] - 1.0
                ret_s = tri_s[horizon:] / tri_s[:-horizon] - 1.0
                max_diff = float(np.max(np.abs(ret_f - ret_s)))
                assert max_diff < 1e-12, (
                    f"{horizon}-day return mismatch for {sym} start_idx={start_idx}: "
                    f"max_diff={max_diff}"
                )


# =====================================================================
# SECTION 6: FULL VS INCREMENTAL COMPUTATION
# =====================================================================


def test_full_vs_incremental_batches_overlapping_duplicates_late_div_and_interrupted(
    tmp_path: Path,
) -> None:
    """Compare full replay against incremental batches with:
    - Events crossing batch boundaries
    - Overlapping downloads & duplicate events
    - Late-arriving cash dividend
    - Historical revision (revision=1)
    - Interrupted update & retry recovery
    """
    days, prices, ca, vals = _generate_long_series(n_days=90, seed=777)
    cal = TaiwanTradingCalendar.from_trading_days(days)

    # Add a late-arriving dividend on day 25 (available later) and a revision on day 25 for 2330
    ca_with_rev = pd.concat(
        [
            ca,
            pd.DataFrame(
                [
                    _ca_row(
                        "2330",
                        CorporateActionEventType.CASH_DIVIDEND.value,
                        days[25],
                        cash=15.0,
                        ratio=1.0,
                        revision=1,
                        available_at=_tpe(days[70], 18, 0),
                    )
                ]
            ),
        ],
        ignore_index=True,
    )

    # Path A: Full replay in isolated directory
    st_full = ParquetDuckDBStorage(tmp_path / "full")
    prov_full = InMemoryDataProvider(
        {
            DatasetName.DAILY_PRICES.value: prices,
            DatasetName.CORPORATE_ACTIONS.value: ca_with_rev,
            DatasetName.VALUATIONS.value: vals,
        },
        provider_name="finmind",
    )
    pipe_full = DataSyncPipeline(prov_full, st_full, cal)
    pipe_full.sync_dataset(DatasetName.DAILY_PRICES, start_date=days[0], end_date=days[-1])
    pipe_full.sync_dataset(DatasetName.CORPORATE_ACTIONS, start_date=days[0], end_date=days[-1])
    pipe_full.sync_dataset(DatasetName.VALUATIONS, start_date=days[0], end_date=days[-1])
    pipe_full.build_total_return_prices(incremental=False)

    # Path B: Incremental batches with overlaps, duplicates, interruption, and late revision
    st_inc = ParquetDuckDBStorage(tmp_path / "inc")

    class _InterruptibleProvider:
        def __init__(self, datasets: dict[str, pd.DataFrame]) -> None:
            self._inner = InMemoryDataProvider(datasets, provider_name="finmind")
            self.fail_once = False

        @property
        def name(self) -> str:
            return "finmind"

        def fetch(
            self,
            dataset: str,
            start_date: date,
            end_date: date | None = None,
            symbols: Sequence[str] | None = None,
        ) -> pd.DataFrame:
            if self.fail_once:
                self.fail_once = False
                raise DataProviderError("simulated interrupted update")
            return self._inner.fetch(dataset, start_date, end_date, symbols)

    # Batch 1: days[0..30], initially missing day 25 dividend for 0050 (late-arriving!)
    ca_batch1 = ca[~((ca["symbol"] == "0050") & (ca["ex_date"] == days[25]))].copy()
    prov_b1 = _InterruptibleProvider(
        {
            DatasetName.DAILY_PRICES.value: prices,
            DatasetName.CORPORATE_ACTIONS.value: ca_batch1,
            DatasetName.VALUATIONS.value: vals,
        }
    )
    pipe_b1 = DataSyncPipeline(prov_b1, st_inc, cal)
    pipe_b1.sync_dataset(DatasetName.DAILY_PRICES, start_date=days[0], end_date=days[30])
    pipe_b1.sync_dataset(DatasetName.CORPORATE_ACTIONS, start_date=days[0], end_date=days[30])
    pipe_b1.sync_dataset(DatasetName.VALUATIONS, start_date=days[0], end_date=days[30])
    pipe_b1.build_total_return_prices(incremental=True)

    # Batch 2: Overlapping days[20..60] (crosses 0050 day-55 split) + duplicate ingestion
    # First simulate an interrupted update that fails before persisting
    prov_b2 = _InterruptibleProvider(
        {
            DatasetName.DAILY_PRICES.value: prices,
            DatasetName.CORPORATE_ACTIONS.value: ca,  # includes 0050 late-arriving day 25 div
            DatasetName.VALUATIONS.value: vals,
        }
    )
    prov_b2.fail_once = True
    pipe_b2 = DataSyncPipeline(prov_b2, st_inc, cal)
    with pytest.raises(DataProviderError, match="interrupted"):
        pipe_b2.sync_dataset(DatasetName.DAILY_PRICES, start_date=days[20], end_date=days[60])

    # Retry succeeds + duplicate re-sync
    pipe_b2.sync_dataset(DatasetName.DAILY_PRICES, start_date=days[20], end_date=days[60])
    pipe_b2.sync_dataset(DatasetName.DAILY_PRICES, start_date=days[20], end_date=days[60])
    pipe_b2.sync_dataset(DatasetName.CORPORATE_ACTIONS, start_date=days[0], end_date=days[60])
    pipe_b2.sync_dataset(DatasetName.VALUATIONS, start_date=days[20], end_date=days[60])
    pipe_b2.build_total_return_prices(incremental=True)

    # Batch 3: days[50..89] with historical revision=1 for 2330 day 25
    prov_b3 = _InterruptibleProvider(
        {
            DatasetName.DAILY_PRICES.value: prices,
            DatasetName.CORPORATE_ACTIONS.value: ca_with_rev,
            DatasetName.VALUATIONS.value: vals,
        }
    )
    pipe_b3 = DataSyncPipeline(prov_b3, st_inc, cal)
    pipe_b3.sync_dataset(DatasetName.DAILY_PRICES, start_date=days[50], end_date=days[-1])
    pipe_b3.sync_dataset(DatasetName.CORPORATE_ACTIONS, start_date=days[0], end_date=days[-1])
    pipe_b3.sync_dataset(DatasetName.VALUATIONS, start_date=days[50], end_date=days[-1])
    pipe_b3.build_total_return_prices(incremental=True)

    # Compare every dataset bit-for-bit
    for ds in (
        DatasetName.DAILY_PRICES.value,
        DatasetName.CORPORATE_ACTIONS.value,
        DatasetName.VALUATIONS.value,
        DatasetName.TOTAL_RETURN_PRICES.value,
    ):
        df_f = st_full.read(ds, tier=StorageTier.PROCESSED)
        df_i = st_inc.read(ds, tier=StorageTier.PROCESSED)
        pd.testing.assert_frame_equal(df_f, df_i)

    # Compare PointInTimeDataLoader views at end of window
    lf = PointInTimeDataLoader(st_full, cal)
    li = PointInTimeDataLoader(st_inc, cal)
    vf = lf.view(_tpe(days[-1], 18, 0))
    vi = li.view(_tpe(days[-1], 18, 0))
    pd.testing.assert_frame_equal(vf.prices, vi.prices)
    assert vf.total_return_prices is not None and vi.total_return_prices is not None
    pd.testing.assert_frame_equal(vf.total_return_prices, vi.total_return_prices)
    assert vf.valuations is not None and vi.valuations is not None
    pd.testing.assert_frame_equal(vf.valuations, vi.valuations)
    assert vf.corporate_actions == vi.corporate_actions


def test_incremental_must_recompute_on_higher_authority_same_revision_and_price_gap_backfill() -> (
    None
):
    """Audit P1 defect probe: ``compute_incremental_adjusted_and_total_return`` MUST match
    full recalculation when:
    1. A higher-authority source (twse) arrives with revision=0 replacing an earlier finmind
       record for the same event_id (different cash amount).
    2. A missing historical price interval (middle gap) or historical price correction arrives.
    """
    days = [date(2024, 6, 3) + timedelta(days=i) for i in range(6)]
    prices_full = pd.DataFrame(
        [
            {
                "date": d,
                "symbol": "2330",
                "open": c,
                "high": c,
                "low": c,
                "close": c,
                "volume": 100_000,
                "turnover": c * 100_000,
                "currency": "TWD",
                "market": "TWSE",
                "research_eligible": True,
                "available_at": _tpe(d, 13, 30),
            }
            for d, c in zip(days, [100.0, 102.0, 98.0, 101.0, 103.0, 105.0], strict=True)
        ]
    )

    # Subcase 1: FinMind rev=0 cash=4.0 initially -> later TWSE official rev=0 cash=4.5 arrives
    ca_fm = pd.DataFrame(
        [
            _ca_row(
                "2330",
                CorporateActionEventType.CASH_DIVIDEND.value,
                days[2],
                cash=4.0,
                ratio=1.0,
                source="finmind",
                revision=0,
            )
        ]
    )
    ca_both = pd.concat(
        [
            ca_fm,
            pd.DataFrame(
                [
                    _ca_row(
                        "2330",
                        CorporateActionEventType.CASH_DIVIDEND.value,
                        days[2],
                        cash=4.5,
                        ratio=1.0,
                        source="twse",
                        revision=0,
                    )
                ]
            ),
        ],
        ignore_index=True,
    )
    derived_initial = compute_adjusted_and_total_return_series(prices_full.iloc[:4], ca_fm)
    inc_src_override = compute_incremental_adjusted_and_total_return(
        derived_initial, prices_full, ca_both
    )
    full_src_override = compute_adjusted_and_total_return_series(prices_full, ca_both)
    pd.testing.assert_frame_equal(inc_src_override, full_src_override)

    # Subcase 2: Missing interval (days[1] missing initially, later backfilled!)
    prices_with_gap = prices_full.drop(index=[1]).reset_index(drop=True)
    derived_gap = compute_adjusted_and_total_return_series(prices_with_gap.iloc[:3], ca_fm)
    inc_backfilled = compute_incremental_adjusted_and_total_return(derived_gap, prices_full, ca_fm)
    full_backfilled = compute_adjusted_and_total_return_series(prices_full, ca_fm)
    pd.testing.assert_frame_equal(inc_backfilled, full_backfilled)


def test_real_stored_data_corporate_actions_coverage_for_total_return_prices() -> None:
    """Audit P0 real-data defect probe: Every symbol marked adjustment_status='VALID' in stored
    ./data/processed/total_return_prices MUST have corporate_actions coverage synced in
    ./data/processed/corporate_actions/_watermarks.json (so dividends like 2317 2024-07-02 5.4 TWD
    are never silently omitted while flagged VALID).
    """
    data_dir = Path("./data")
    if not (data_dir / "processed" / "total_return_prices" / "_manifest.json").is_file():
        pytest.skip("Local ./data dataset not present")

    storage = ParquetDuckDBStorage(data_dir)
    tr = storage.read(DatasetName.TOTAL_RETURN_PRICES.value, tier=StorageTier.PROCESSED)
    ca_wm = storage.read_watermarks(DatasetName.CORPORATE_ACTIONS.value, tier=StorageTier.PROCESSED)

    valid_tr_syms = sorted(tr[tr["is_adjustment_valid"]]["symbol"].unique().tolist())
    unsynced = [s for s in valid_tr_syms if s not in ca_wm]
    assert not unsynced, (
        f"Stored total_return_prices marks symbols {unsynced} as VALID even though "
        f"corporate_actions was NEVER synced for them (e.g., 2317 misses its 5.4 TWD "
        f"2024-07-02 cash dividend -> silent -2.50% return corruption!)"
    )
