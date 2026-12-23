"""Independent 50-digit Decimal reconstruction audit of EXP001 factors and forward labels.

Zero production financial calculation functions (``twquant.data.adjustments``) are used
to produce expected values. All expected factor values and open-to-open holding returns
are reconstructed directly from raw processed daily OHLC prices and corporate actions
using the independent 50-digit Decimal chronological investor ledger.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal, getcontext
from pathlib import Path

import pandas as pd
import pytest

from tests.audit.p1_2b_final.independent_ledger import (
    LedgerBar,
    LedgerEvent,
    run_close_to_close_ledger,
    run_open_to_open_ledger,
)
from twquant.data.schemas import DatasetName
from twquant.data.storage import ParquetDuckDBStorage, StorageTier

getcontext().prec = 50

BASELINE_DIR = Path("outputs/exp001_momentum/baseline_2024_2025")
DATA_DIR = Path("data")
RESEARCH_MARKETS = frozenset({"TWSE", "TPEX"})
ALLOWED_CA_STATUS = frozenset({"VERIFIED", "INFERRED_FROM_REFERENCE_PRICE"})
SUPPORTED_CA_TYPES = frozenset(
    {"CASH_DIVIDEND", "STOCK_DIVIDEND", "STOCK_SPLIT", "REVERSE_SPLIT", "CAPITAL_REDUCTION"}
)


def _to_dec(val: object) -> Decimal | None:
    if val is None or pd.isna(val):
        return None
    return Decimal(str(val))


@pytest.fixture(scope="module")
def raw_ledger_inputs() -> tuple[
    dict[str, list[LedgerBar]],
    dict[str, list[LedgerEvent]],
    dict[str, dict[date, Decimal | None]],
]:
    """Load raw processed market data (storage read only) and run independent Decimal ledger."""
    storage = ParquetDuckDBStorage(DATA_DIR)
    dp = storage.read(DatasetName.DAILY_PRICES, tier=StorageTier.PROCESSED)
    ca = storage.read(DatasetName.CORPORATE_ACTIONS, tier=StorageTier.PROCESSED)

    dp["date"] = pd.to_datetime(dp["date"]).dt.date
    ca["ex_date"] = pd.to_datetime(ca["ex_date"]).dt.date

    dp_rs = (
        dp[dp["market"].isin(RESEARCH_MARKETS) & dp["research_eligible"].astype(bool)]
        .sort_values(["symbol", "date"])
        .reset_index(drop=True)
    )

    bars_by_sym: dict[str, list[LedgerBar]] = {}
    for sym, grp in dp_rs.groupby("symbol"):
        bars_by_sym[str(sym)] = [
            LedgerBar(
                trading_date=r.date,
                open_price=_to_dec(r.open),
                high_price=_to_dec(r.high),
                low_price=_to_dec(r.low),
                close_price=_to_dec(r.close),
                is_suspended=bool(r.is_halted)
                or str(r.trading_status).upper() in {"HALTED", "SUSPENDED"},
            )
            for r in grp.itertuples(index=False)
        ]

    events_by_sym: dict[str, list[LedgerEvent]] = {}
    for sym, grp in ca.groupby("symbol"):
        evs: list[LedgerEvent] = []
        for r in grp.itertuples(index=False):
            st_val = str(r.validation_status).upper() if pd.notna(r.validation_status) else ""
            ev_type = str(r.action_type).upper()
            is_sup = st_val in ALLOWED_CA_STATUS and ev_type in SUPPORTED_CA_TYPES
            evs.append(
                LedgerEvent(
                    ex_date=r.ex_date,
                    event_type=ev_type,
                    cash_per_entitled_share=_to_dec(r.cash_per_old_share),
                    share_multiplier=_to_dec(r.shares_after_per_old_share),
                    is_supported=is_sup,
                    is_invalid=(st_val == "INVALID"),
                )
            )
        events_by_sym[str(sym)] = evs

    tri_by_sym: dict[str, dict[date, Decimal | None]] = {}
    for sym, bars in bars_by_sym.items():
        rows = run_close_to_close_ledger(bars, events_by_sym.get(sym, []))
        tri_by_sym[sym] = {r.trading_date: (r.tri if r.is_valid else None) for r in rows}

    return bars_by_sym, events_by_sym, tri_by_sym


@pytest.fixture(scope="module")
def baseline_factors() -> pd.DataFrame:
    return pd.read_parquet(BASELINE_DIR / "factors.parquet")


@pytest.fixture(scope="module")
def baseline_labels() -> pd.DataFrame:
    return pd.read_parquet(BASELINE_DIR / "forward_returns.parquet")


def test_all_valid_factors_match_independent_decimal_ledger(
    raw_ledger_inputs: tuple[
        dict[str, list[LedgerBar]],
        dict[str, list[LedgerEvent]],
        dict[str, dict[date, Decimal | None]],
    ],
    baseline_factors: pd.DataFrame,
) -> None:
    """Every valid MOM_20/60/120 value matches independent 50-digit Decimal TRI ratio."""
    _, _, tri_by_sym = raw_ledger_inputs
    valid = baseline_factors[baseline_factors["is_valid"].astype(bool)]
    assert len(valid) == 4496

    max_abs_err = Decimal("0")
    for row in valid.itertuples(index=False):
        t0 = tri_by_sym[row.symbol].get(row.start_date)
        t1 = tri_by_sym[row.symbol].get(row.date)
        assert t0 is not None and t1 is not None, (
            f"Independent ledger marked TRI invalid for {row.symbol} {row.start_date}->{row.date}"
        )
        expected = (t1 / t0) - Decimal("1")
        actual = Decimal(str(row.value))
        err = abs(expected - actual)
        if err > max_abs_err:
            max_abs_err = err
        assert err <= Decimal("1e-12"), (
            f"Factor mismatch {row.symbol} {row.factor_name} {row.date}: "
            f"expected={expected}, actual={actual}, err={err}"
        )

    assert max_abs_err <= Decimal("1e-14")


def test_all_forward_labels_match_independent_open_to_open_ledger(
    raw_ledger_inputs: tuple[
        dict[str, list[LedgerBar]],
        dict[str, list[LedgerEvent]],
        dict[str, dict[date, Decimal | None]],
    ],
    baseline_labels: pd.DataFrame,
) -> None:
    """Every stored forward return (valid AND invalid, stocks AND 0050) matches ledger."""
    bars_by_sym, events_by_sym, _ = raw_ledger_inputs
    has_dates = baseline_labels[
        baseline_labels["entry_date"].notna() & baseline_labels["exit_date"].notna()
    ]

    checked_valid = 0
    max_abs_err = Decimal("0")
    for row in has_dates.itertuples(index=False):
        res = run_open_to_open_ledger(
            bars_by_sym.get(row.symbol, []),
            events_by_sym.get(row.symbol, []),
            entry_date=row.entry_date,
            exit_date=row.exit_date,
        )
        if row.is_valid:
            assert res.is_valid, (
                f"Production marked VALID but ledger rejected ({res.status}): "
                f"{row.symbol} h={row.horizon} {row.entry_date}->{row.exit_date}"
            )
            assert res.net_return is not None
            err = abs(res.net_return - Decimal(str(row.forward_return)))
            if err > max_abs_err:
                max_abs_err = err
            assert err <= Decimal("1e-12")
            checked_valid += 1
        else:
            assert not res.is_valid, (
                f"Production rejected ({row.exclusion_reason}) but ledger VALID: "
                f"{row.symbol} h={row.horizon} {row.entry_date}->{row.exit_date}"
            )

    assert checked_valid == 10716
    assert max_abs_err <= Decimal("1e-14")


def test_factor_and_label_pit_and_scope_invariants(
    baseline_factors: pd.DataFrame,
    baseline_labels: pd.DataFrame,
) -> None:
    """Verify strict market scope, ETF exclusion, IPO/delisting/CA boundaries, and timestamps."""
    # ETF 0050 excluded from stock factor universe
    assert "0050" not in set(baseline_factors["symbol"].unique())
    assert set(baseline_factors["security_type"].unique()) == {"common_stock"}
    assert set(baseline_factors["market"].unique()) <= RESEARCH_MARKETS

    vf = baseline_factors[baseline_factors["is_valid"].astype(bool)]
    assert (vf["start_date"] < vf["date"]).all()
    assert (vf["as_of"].dt.hour == 13).all() and (vf["as_of"].dt.minute == 30).all()

    # 1563 IPO boundary (listed 2024-05-13): zero rows before listing; first valid MOM_20 2024-06-11
    f1563 = baseline_factors[baseline_factors["symbol"] == "1563"]
    assert f1563["date"].min() == date(2024, 5, 13)
    f1563_m20_valid = f1563[(f1563["factor_name"] == "MOM_20") & f1563["is_valid"]]
    assert f1563_m20_valid["date"].min() == date(2024, 6, 11)

    # 1701 delisting boundary (delisted 2024-09-02, last trade 2024-08-20)
    f1701 = baseline_factors[baseline_factors["symbol"] == "1701"]
    assert f1701["date"].max() < date(2024, 9, 2)
    assert f1701[f1701["is_valid"]]["date"].max() == date(2024, 8, 20)

    # 2888 rights issue (2024-07-11) & 3481 capital reduction (2024-08-26): never valid on/after
    f2888_after = baseline_factors[
        (baseline_factors["symbol"] == "2888") & (baseline_factors["date"] >= date(2024, 7, 11))
    ]
    assert not f2888_after["is_valid"].any()
    f3481_after = baseline_factors[
        (baseline_factors["symbol"] == "3481") & (baseline_factors["date"] >= date(2024, 8, 26))
    ]
    assert not f3481_after["is_valid"].any()

    # Label timestamp strict causality: decision < entry < exit & signal_as_of < avail
    vl = baseline_labels[baseline_labels["is_valid"].astype(bool)]
    assert (vl["date"] < vl["entry_date"]).all()
    assert (vl["entry_date"] < vl["exit_date"]).all()
    assert (vl["signal_as_of"] < vl["label_available_at"]).all()

    # Unsupported CA crossing labels strictly rejected
    l2888_cross = baseline_labels[
        (baseline_labels["symbol"] == "2888")
        & (baseline_labels["horizon"] == 5)
        & (baseline_labels["date"] == date(2024, 7, 8))
    ].iloc[0]
    assert not bool(l2888_cross["is_valid"])
    assert l2888_cross["exclusion_reason"] == "UNSUPPORTED_CORPORATE_ACTION"

    l3481_cross = baseline_labels[
        (baseline_labels["symbol"] == "3481")
        & (baseline_labels["horizon"] == 10)
        & (baseline_labels["date"] == date(2024, 8, 12))
    ].iloc[0]
    assert not bool(l3481_cross["is_valid"])
    assert l3481_cross["exclusion_reason"] == "UNSUPPORTED_CORPORATE_ACTION"

    # Ex-dividend on entry_date (2330 ex-div 2024-03-18) must NOT be double-applied
    l2330_entry_ex = baseline_labels[
        (baseline_labels["symbol"] == "2330")
        & (baseline_labels["horizon"] == 1)
        & (baseline_labels["date"] == date(2024, 3, 15))
    ].iloc[0]
    assert bool(l2330_entry_ex["is_valid"])
    assert pd.isna(l2330_entry_ex["applied_event_ids"])

    # Ex-dividend on exit_date (2330 entry 2024-03-15 -> exit 2024-03-18) MUST be applied
    l2330_exit_ex = baseline_labels[
        (baseline_labels["symbol"] == "2330")
        & (baseline_labels["horizon"] == 1)
        & (baseline_labels["date"] == date(2024, 3, 14))
    ].iloc[0]
    assert bool(l2330_exit_ex["is_valid"])
    assert "ca_fcc694a665d9a83b" in str(l2330_exit_ex["applied_event_ids"])
