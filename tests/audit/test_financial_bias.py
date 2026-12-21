"""Independent financial bias audit tests (Look-ahead, Survivorship, Mutation, Revision, etc.).

All test data in this module is strictly synthetic and isolated in temporary directories.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest

from twquant.data.calendar import TaiwanTradingCalendar
from twquant.data.loader import PointInTimeDataLoader
from twquant.data.schemas import DatasetName, resolve_fundamental_available_at
from twquant.data.storage import ParquetDuckDBStorage
from twquant.domain import (
    TAIPEI_TZ,
    CorporateAction,
    CorporateActionType,
    Currency,
    MarketDataView,
    MarketSnapshot,
)


def _tpe(
    year: int,
    month: int,
    day: int,
    hour: int = 13,
    minute: int = 30,
    second: int = 0,
    microsecond: int = 0,
) -> datetime:
    return datetime(year, month, day, hour, minute, second, microsecond, tzinfo=TAIPEI_TZ)


def _seed_isolated_market(
    tmp_path: Path,
    *,
    mutate_future: bool = False,
) -> tuple[ParquetDuckDBStorage, TaiwanTradingCalendar]:
    """Build an isolated multi-dataset market for PIT & future-mutation invariance tests."""
    days = (
        date(2024, 1, 2),
        date(2024, 1, 3),
        date(2024, 1, 4),
        date(2024, 1, 5),
        date(2024, 1, 8),
        date(2024, 1, 9),
        date(2024, 1, 10),
    )
    cal = TaiwanTradingCalendar.from_trading_days(days)
    storage = ParquetDuckDBStorage(tmp_path)

    # Prices: 2330 (active), 0050 (benchmark), 2475 (delisted on 2024-01-08), 7749 (IPO 2024-01-08)
    future_price_bump = 9999.0 if mutate_future else 0.0
    price_rows = []
    tr_rows = []
    for i, d in enumerate(days):
        # 2330 has cash dividend 10 TWD on ex_date=2024-01-09 (announced 2024-01-08 09:00)
        raw_close = 590.0 + i + (future_price_bump if d >= date(2024, 1, 8) else 0.0)
        if d == date(2024, 1, 9):
            raw_close -= 10.0 if not mutate_future else 50.0
        # Forward-compounded TR index (unaffected by future corporate actions before ex_date)
        tr_factor = 1.0 if d < date(2024, 1, 9) else (1.02 if not mutate_future else 1.15)
        avail = _tpe(d.year, d.month, d.day, 13, 30)
        price_rows.append(
            {
                "date": d,
                "symbol": "2330",
                "open": raw_close - 1.0,
                "high": raw_close + 2.0,
                "low": raw_close - 2.0,
                "close": raw_close,
                "volume": 20_000_000,
                "turnover": raw_close * 20_000_000,
                "is_halted": False,
                "currency": Currency.TWD.value,
                "available_at": avail,
            }
        )
        tr_rows.append(
            {
                "date": d,
                "symbol": "2330",
                "tr_close": round(raw_close * tr_factor, 4),
                "currency": Currency.TWD.value,
                "available_at": avail,
            }
        )

        # 3034 suspended on 2024-01-04 (missing open/high/low, MUST NOT be backfilled from future)
        if d == date(2024, 1, 4):
            price_rows.append(
                {
                    "date": d,
                    "symbol": "3034",
                    "open": float("nan"),
                    "high": float("nan"),
                    "low": float("nan"),
                    "close": float("nan"),
                    "volume": 0,
                    "turnover": 0.0,
                    "is_halted": True,
                    "currency": Currency.TWD.value,
                    "available_at": avail,
                }
            )
        else:
            p3034 = 400.0 + i + (future_price_bump if d >= date(2024, 1, 8) else 0.0)
            price_rows.append(
                {
                    "date": d,
                    "symbol": "3034",
                    "open": p3034,
                    "high": p3034 + 1.0,
                    "low": p3034 - 1.0,
                    "close": p3034,
                    "volume": 100_000,
                    "turnover": p3034 * 100_000,
                    "is_halted": False,
                    "currency": Currency.TWD.value,
                    "available_at": avail,
                }
            )

        if d <= date(2024, 1, 5):
            price_rows.append(
                {
                    "date": d,
                    "symbol": "2475",
                    "open": 10.0,
                    "high": 10.5,
                    "low": 9.8,
                    "close": 10.2,
                    "volume": 50_000,
                    "turnover": 510_000.0,
                    "is_halted": False,
                    "currency": Currency.TWD.value,
                    "available_at": avail,
                }
            )
        if d >= date(2024, 1, 8):
            price_rows.append(
                {
                    "date": d,
                    "symbol": "7749",
                    "open": 80.0 + future_price_bump,
                    "high": 82.0 + future_price_bump,
                    "low": 79.0 + future_price_bump,
                    "close": 81.0 + future_price_bump,
                    "volume": 80_000,
                    "turnover": (81.0 + future_price_bump) * 80_000,
                    "is_halted": False,
                    "currency": Currency.TWD.value,
                    "available_at": avail,
                }
            )

    storage.write(DatasetName.DAILY_PRICES.value, pd.DataFrame(price_rows))
    storage.write(DatasetName.TOTAL_RETURN_PRICES.value, pd.DataFrame(tr_rows))

    # Fundamentals + Monthly Revenue + Revisions + Unknown available_at
    fund_rows = [
        # Original Q3 ROE available 2024-01-03 09:00
        {
            "symbol": "2330",
            "field": "roe",
            "period_end": date(2023, 9, 30),
            "published_at": _tpe(2024, 1, 2, 16, 0),
            "available_at": _tpe(2024, 1, 3, 9, 0),
            "value": 0.25,
            "revision": 0,
        },
        # Future restatement revision=1 available 2024-01-08 09:00
        {
            "symbol": "2330",
            "field": "roe",
            "period_end": date(2023, 9, 30),
            "published_at": _tpe(2024, 1, 5, 17, 0),
            "available_at": _tpe(2024, 1, 8, 9, 0),
            "value": 0.99 if mutate_future else 0.27,
            "revision": 1,
        },
        # Monthly revenue available 2024-01-09 09:00 (after 2024-01-08 filing)
        {
            "symbol": "2330",
            "field": "revenue_yoy",
            "period_end": date(2023, 12, 31),
            "published_at": _tpe(2024, 1, 8, 15, 0),
            "available_at": _tpe(2024, 1, 9, 9, 0),
            "value": 0.88 if mutate_future else 0.12,
            "revision": 0,
        },
        # Unknown publication date -> MUST NEVER leak
        {
            "symbol": "2330",
            "field": "pe_unknown_pub",
            "period_end": date(2023, 9, 30),
            "published_at": pd.NaT,
            "available_at": pd.NaT,
            "value": 15.0,
            "revision": 0,
        },
    ]
    storage.write(DatasetName.FUNDAMENTALS.value, pd.DataFrame(fund_rows))

    # Corporate actions: future dividend announced on 2024-01-08 09:00
    ca_rows = [
        {
            "symbol": "2330",
            "action_type": CorporateActionType.CASH_DIVIDEND.value,
            "ex_date": date(2024, 1, 9),
            "payment_date": date(2024, 1, 10),
            "cash_per_share": 50.0 if mutate_future else 10.0,
            "share_ratio": 1.0,
            "currency": Currency.TWD.value,
            "available_at": _tpe(2024, 1, 8, 9, 0),
        }
    ]
    storage.write(DatasetName.CORPORATE_ACTIONS.value, pd.DataFrame(ca_rows))

    # Security master: 2330 (reclassified 01-08), 2475 (delisted 01-08), 7749 (IPO 01-08)
    sec_rows = [
        {
            "symbol": "2330",
            "market": "TWSE",
            "security_type": "common_stock",
            "industry": "Semiconductor",
            "listing_date": date(1994, 9, 5),
            "delisting_date": None,
            "effective_date": date(2024, 1, 2),
            "available_at": _tpe(2024, 1, 2, 9, 0),
        },
        {
            "symbol": "2330",
            "market": "TWSE",
            "security_type": "common_stock",
            "industry": "MutatedFutureIndustry" if mutate_future else "Foundry",
            "listing_date": date(1994, 9, 5),
            "delisting_date": None,
            "effective_date": date(2024, 1, 8),
            "available_at": _tpe(2024, 1, 8, 9, 0),
        },
        {
            "symbol": "2475",
            "market": "TWSE",
            "security_type": "common_stock",
            "industry": "Optoelectronics",
            "listing_date": date(2001, 1, 2),
            # Note: delisting_date is in the future relative to 2024-01-04
            "delisting_date": date(2024, 1, 8),
            "effective_date": date(2024, 1, 2),
            "available_at": _tpe(2024, 1, 2, 9, 0),
        },
        {
            "symbol": "7749",
            "market": "TPEX",
            "security_type": "common_stock",
            "industry": "Biotech",
            "listing_date": date(2024, 1, 8),
            "delisting_date": None,
            "effective_date": date(2024, 1, 8),
            "available_at": _tpe(2024, 1, 8, 9, 0),
        },
    ]
    storage.write(DatasetName.SECURITY_MASTER.value, pd.DataFrame(sec_rows))
    return storage, cal


# ---------------------------------------------------------------------------
# A. Look-ahead Bias & F. Timestamp Boundary
# ---------------------------------------------------------------------------


@pytest.mark.synthetic
def test_timestamp_boundary_before_at_after_available_at_and_utc_equivalence(
    tmp_path: Path,
) -> None:
    storage, cal = _seed_isolated_market(tmp_path / "m")
    loader = PointInTimeDataLoader(storage, cal, is_synthetic=True)

    # 2330 revenue_yoy has available_at = 2024-01-09 09:00:00.000000+08:00
    exact_avail = _tpe(2024, 1, 9, 9, 0, 0, 0)
    just_before = exact_avail - timedelta(microseconds=1)
    just_after = exact_avail + timedelta(microseconds=1)
    exact_utc = exact_avail.astimezone(UTC)

    v_before = loader.view(just_before)
    assert v_before.fundamentals is not None
    assert "revenue_yoy" not in set(v_before.fundamentals["field"])

    v_exact = loader.view(exact_avail)
    assert v_exact.fundamentals is not None
    rev_exact = v_exact.fundamentals[v_exact.fundamentals["field"] == "revenue_yoy"]
    assert len(rev_exact) == 1
    assert rev_exact["value"].iloc[0] == pytest.approx(0.12)

    v_utc = loader.view(exact_utc)
    assert v_utc.fundamentals is not None
    assert "revenue_yoy" in set(v_utc.fundamentals["field"])

    v_after = loader.view(just_after)
    assert v_after.fundamentals is not None
    assert "revenue_yoy" in set(v_after.fundamentals["field"])

    # Unknown published_at/available_at NEVER leaks even after all dates
    assert "pe_unknown_pub" not in set(v_after.fundamentals["field"])


def test_date_only_filing_available_only_on_next_trading_day() -> None:
    cal = TaiwanTradingCalendar(holidays=(date(2024, 1, 1),))
    # Published on Friday 2023-12-29 (date-only); 2024-01-01 is holiday -> 2024-01-02 09:00+08:00
    avail = resolve_fundamental_available_at(date(2023, 12, 29), cal)
    assert avail == _tpe(2024, 1, 2, 9, 0)
    assert avail > _tpe(2023, 12, 29, 23, 59, 59)


# ---------------------------------------------------------------------------
# B. Survivorship Bias & D. Data Revision Bias
# ---------------------------------------------------------------------------


@pytest.mark.synthetic
def test_survivorship_bias_historical_membership_retains_delisted_and_excludes_future_ipo(
    tmp_path: Path,
) -> None:
    storage, cal = _seed_isolated_market(tmp_path / "m")
    loader = PointInTimeDataLoader(storage, cal, is_synthetic=True)

    # On 2024-01-04: 2475 (later delisted) MUST be present; 7749 (future IPO) MUST be absent
    v_hist = loader.view(_tpe(2024, 1, 4, 13, 30))
    assert v_hist.security_master is not None
    hist_syms = set(v_hist.security_master["symbol"])
    assert "2475" in hist_syms
    assert "7749" not in hist_syms

    # On 2024-01-09: 7749 is listed; 2475 is delisted (no longer active)
    v_later = loader.view(_tpe(2024, 1, 9, 13, 30))
    assert v_later.security_master is not None
    later_syms = set(v_later.security_master["symbol"])
    assert "7749" in later_syms
    assert "2475" not in later_syms


@pytest.mark.synthetic
def test_data_revision_bias_historical_query_uses_original_not_future_restatement(
    tmp_path: Path,
) -> None:
    storage, cal = _seed_isolated_market(tmp_path / "m")
    loader = PointInTimeDataLoader(storage, cal, is_synthetic=True)

    # Before revision=1 (available 2024-01-08 09:00): must see revision=0 (0.25)
    v_before = loader.view(_tpe(2024, 1, 5, 13, 30))
    assert v_before.fundamentals is not None
    roe_before = v_before.fundamentals[
        (v_before.fundamentals["symbol"] == "2330") & (v_before.fundamentals["field"] == "roe")
    ]
    assert len(roe_before) == 1
    assert roe_before["revision"].iloc[0] == 0
    assert roe_before["value"].iloc[0] == pytest.approx(0.25)

    # After revision=1: must see revision=1 (0.27)
    v_after = loader.view(_tpe(2024, 1, 8, 13, 30))
    assert v_after.fundamentals is not None
    roe_after = v_after.fundamentals[
        (v_after.fundamentals["symbol"] == "2330") & (v_after.fundamentals["field"] == "roe")
    ]
    assert len(roe_after) == 1
    assert roe_after["revision"].iloc[0] == 1
    assert roe_after["value"].iloc[0] == pytest.approx(0.27)


# ---------------------------------------------------------------------------
# C. Future Data Mutation (with positive visibility verification at later date)
# ---------------------------------------------------------------------------


@pytest.mark.synthetic
def test_future_data_mutation_leaves_historical_pit_unchanged_and_visible_later(
    tmp_path: Path,
) -> None:
    st_base, cal = _seed_isolated_market(tmp_path / "base", mutate_future=False)
    st_mut, _ = _seed_isolated_market(tmp_path / "mutated", mutate_future=True)

    loader_base = PointInTimeDataLoader(st_base, cal, is_synthetic=True)
    loader_mut = PointInTimeDataLoader(st_mut, cal, is_synthetic=True)

    # Historical query: 2024-01-05 13:30 (strictly before all 2024-01-08+ mutations)
    t_hist = _tpe(2024, 1, 5, 13, 30)
    vb_hist = loader_base.view(t_hist)
    vm_hist = loader_mut.view(t_hist)

    pd.testing.assert_frame_equal(vb_hist.prices, vm_hist.prices)
    assert vb_hist.total_return_prices is not None and vm_hist.total_return_prices is not None
    pd.testing.assert_frame_equal(vb_hist.total_return_prices, vm_hist.total_return_prices)
    assert vb_hist.fundamentals is not None and vm_hist.fundamentals is not None
    pd.testing.assert_frame_equal(vb_hist.fundamentals, vm_hist.fundamentals)
    assert vb_hist.security_master is not None and vm_hist.security_master is not None
    pd.testing.assert_frame_equal(vb_hist.security_master, vm_hist.security_master)
    assert vb_hist.corporate_actions == vm_hist.corporate_actions

    # Later query: 2024-01-10 13:30 MUST visibly reflect ALL 5 mutations (proves no stale cache)
    t_later = _tpe(2024, 1, 10, 13, 30)
    vb_later = loader_base.view(t_later)
    vm_later = loader_mut.view(t_later)

    # 1. Future prices changed
    assert not vb_later.prices["close"].equals(vm_later.prices["close"])
    # 2. Future financial revision changed
    assert vb_later.fundamentals is not None and vm_later.fundamentals is not None
    b_roe = vb_later.fundamentals[vb_later.fundamentals["field"] == "roe"]["value"].iloc[0]
    m_roe = vm_later.fundamentals[vm_later.fundamentals["field"] == "roe"]["value"].iloc[0]
    assert b_roe != m_roe
    # 3. Future monthly revenue changed
    b_rev = vb_later.fundamentals[vb_later.fundamentals["field"] == "revenue_yoy"]["value"].iloc[0]
    m_rev = vm_later.fundamentals[vm_later.fundamentals["field"] == "revenue_yoy"]["value"].iloc[0]
    assert b_rev != m_rev
    # 4. Future corporate action changed
    assert vb_later.corporate_actions[0].cash_per_share == pytest.approx(10.0)
    assert vm_later.corporate_actions[0].cash_per_share == pytest.approx(50.0)
    # 5. Future security metadata (industry) changed
    assert vb_later.security_master is not None and vm_later.security_master is not None
    b_ind = vb_later.security_master.set_index("symbol").loc["2330", "industry"]
    m_ind = vm_later.security_master.set_index("symbol").loc["2330", "industry"]
    assert b_ind == "Foundry"
    assert m_ind == "MutatedFutureIndustry"


# ---------------------------------------------------------------------------
# E. Adjusted Price Bias & G. Missing Data
# ---------------------------------------------------------------------------


@pytest.mark.synthetic
def test_adjusted_price_separation_and_no_future_missing_data_backfill(tmp_path: Path) -> None:
    st_base, cal = _seed_isolated_market(tmp_path / "base", mutate_future=False)
    st_mut, _ = _seed_isolated_market(tmp_path / "mut", mutate_future=True)

    loader_base = PointInTimeDataLoader(st_base, cal, is_synthetic=True)
    loader_mut = PointInTimeDataLoader(st_mut, cal, is_synthetic=True)

    # E. Raw historical prices on 2024-01-05 are identical despite 50 TWD future dividend mutation
    t_hist = _tpe(2024, 1, 5, 13, 30)
    vb = loader_base.view(t_hist)
    vm = loader_mut.view(t_hist)
    raw_base = vb.prices[(vb.prices["symbol"] == "2330") & (vb.prices["date"] == date(2024, 1, 5))]
    raw_mut = vm.prices[(vm.prices["symbol"] == "2330") & (vm.prices["date"] == date(2024, 1, 5))]
    assert raw_base["close"].iloc[0] == pytest.approx(raw_mut["close"].iloc[0])

    # G. Missing halted prices on 2024-01-04 for 3034 are NEVER filled from 2024-01-05+ prices
    v_later = loader_base.view(_tpe(2024, 1, 10, 13, 30))
    row_halt = v_later.prices[
        (v_later.prices["symbol"] == "3034") & (v_later.prices["date"] == date(2024, 1, 4))
    ]
    assert len(row_halt) == 1
    assert pd.isna(row_halt["open"].iloc[0])
    assert pd.isna(row_halt["close"].iloc[0])


# ---------------------------------------------------------------------------
# Defect-exposing Financial Bias Tests (strict assertions — NO lowered criteria)
# ---------------------------------------------------------------------------


@pytest.mark.synthetic
def test_pit_loader_must_not_expose_future_delisting_date(tmp_path: Path) -> None:
    """Audit ISSUE-001: Query at 2024-01-04 must NOT leak 2475's future delisting_date."""
    storage, cal = _seed_isolated_market(tmp_path / "m")
    loader = PointInTimeDataLoader(storage, cal, is_synthetic=True)

    t_hist = _tpe(2024, 1, 4, 13, 30)
    view = loader.view(t_hist)
    assert view.security_master is not None
    delist_in_view = view.security_master.set_index("symbol").loc["2475", "delisting_date"]
    assert delist_in_view is None or pd.isna(delist_in_view), (
        f"Look-ahead leak: view(2024-01-04) exposed future delisting_date={delist_in_view} for 2475"
    )

    snap = loader.snapshot(t_hist)
    delist_in_snap = snap.bars.loc["2475", "delisting_date"]
    assert delist_in_snap is None or pd.isna(delist_in_snap), (
        f"Look-ahead leak: snapshot(2024-01-04) exposed future delisting_date={delist_in_snap}"
    )


def test_market_data_view_must_reject_future_security_master() -> None:
    """Audit ISSUE-002: MarketDataView must reject security_master rows after as_of."""
    as_of = _tpe(2024, 1, 5, 13, 30)
    prices = pd.DataFrame({"date": [date(2024, 1, 5)], "symbol": ["2330"], "close": [590.0]})
    future_sm = pd.DataFrame(
        [
            {
                "symbol": "7749",
                "market": "TPEX",
                "security_type": "common_stock",
                "industry": "Biotech",
                "listing_date": date(2025, 1, 2),
                "delisting_date": None,
                "effective_date": date(2025, 1, 2),
                "available_at": _tpe(2025, 1, 2, 9, 0),
            }
        ]
    )
    with pytest.raises(ValueError, match=r"look-ahead|available_at|future"):
        MarketDataView(
            as_of=as_of,
            available_at=as_of,
            prices=prices,
            security_master=future_sm,
        )


def test_market_snapshot_must_reject_future_bars() -> None:
    """Audit ISSUE-003: MarketSnapshot must reject bars containing future dates or available_at."""
    as_of = _tpe(2024, 1, 5, 13, 30)
    future_bars = pd.DataFrame(
        {
            "date": [date(2024, 1, 10)],
            "close": [999.0],
            "available_at": [_tpe(2024, 1, 10, 13, 30)],
        },
        index=pd.Index(["2330"], name="symbol"),
    )
    with pytest.raises(ValueError, match=r"look-ahead|available_at|future|date"):
        MarketSnapshot(
            trading_date=date(2024, 1, 5),
            as_of=as_of,
            available_at=as_of,
            bars=future_bars,
        )


def test_market_data_view_blocks_future_corporate_action_correctly() -> None:
    """Sanity check: MarketDataView DOES block future CorporateAction.available_at > as_of."""
    as_of = _tpe(2024, 1, 5, 13, 30)
    prices = pd.DataFrame({"date": [date(2024, 1, 5)], "symbol": ["2330"], "close": [590.0]})
    future_ca = CorporateAction(
        symbol="2330",
        action_type=CorporateActionType.CASH_DIVIDEND,
        ex_date=date(2024, 1, 9),
        payment_date=date(2024, 1, 10),
        available_at=_tpe(2024, 1, 8, 9, 0),
        cash_per_share=10.0,
    )
    with pytest.raises(ValueError, match="available_at"):
        MarketDataView(
            as_of=as_of,
            available_at=as_of,
            prices=prices,
            corporate_actions=(future_ca,),
        )
