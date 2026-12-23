"""Independent equivalence, PIT regression, cache invalidation, and scale tests for EXP001B."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest
from experiments.exp001_momentum.run import (
    Exp001Config,
    ExperimentAnalysisConfig,
    ExperimentDataConfig,
    ExperimentFactorsConfig,
    ExperimentIdentityConfig,
    ExperimentLabelsConfig,
    ExperimentOutputConfig,
    run_experiment,
)
from experiments.exp001b_optimized.batch_loader import BatchPITDataLoader
from experiments.exp001b_optimized.benchmark import _benchmark_synthetic_vectorized_core
from experiments.exp001b_optimized.compare import compare_experiment_outputs
from experiments.exp001b_optimized.run import (
    Exp001BConfig,
    Exp001BOutputConfig,
    run_exp001b,
)

from twquant.data.calendar import TaiwanTradingCalendar
from twquant.data.corporate_actions import (
    CorporateActionEventType,
    CorporateActionValidationStatus,
    compute_event_id,
    normalize_corporate_actions_frame,
)
from twquant.data.coverage import (
    FULL_CORPORATE_ACTION_CAPABILITIES,
    CoverageRecord,
    CoverageStatus,
)
from twquant.data.providers import FinMindProvider
from twquant.data.schemas import DatasetName
from twquant.data.storage import ParquetDuckDBStorage
from twquant.data.sync import DataSyncPipeline, reclassify_dataset_market_eligibility
from twquant.domain import TAIPEI_TZ


def _dt(d: date, hh: int = 13, mm: int = 30) -> datetime:
    return datetime(d.year, d.month, d.day, hh, mm, tzinfo=TAIPEI_TZ)


def _gen_days(start: date, count: int) -> list[date]:
    days: list[date] = []
    cur = start
    while len(days) < count:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)
    return days


def _px_row(
    sym: str,
    d: date,
    open_: float | None,
    close_: float | None,
    *,
    market: str = "TWSE",
    research_eligible: bool = True,
    is_halted: bool = False,
    avail: datetime | None = None,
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
        "volume": 0 if is_nan else 5000,
        "turnover": 0.0 if is_nan else 5000.0 * c,
        "is_halted": is_halted or is_nan,
        "trading_status": "SUSPENDED" if (is_halted or is_nan) else "TRADING",
        "market": market,
        "research_eligible": research_eligible,
        "eligibility_reason": "ELIGIBLE_RESEARCH_MARKET" if research_eligible else "PRE_LISTING",
        "available_at": avail or _dt(d, 13, 30),
    }


def _sm_row(
    sym: str,
    *,
    security_type: str = "common_stock",
    market: str = "TWSE",
    listing_date: date | None = date(2020, 1, 1),
    delisting_date: date | None = None,
    effective_date: date | None = None,
    available_at: datetime | None = None,
) -> dict[str, Any]:
    eff = effective_date or listing_date or date(2020, 1, 1)
    return {
        "symbol": sym,
        "name": f"Sym_{sym}",
        "security_type": security_type,
        "market": market,
        "industry": "Tech",
        "listing_date": listing_date,
        "delisting_date": delisting_date,
        "par_value_twd": 10.0,
        "par_value_provenance": "HISTORICAL_VERIFIED",
        "effective_date": eff,
        "available_at": available_at or _dt(eff, 9, 0),
    }


def _seed_store(
    tmp_path: Path,
    days: list[date],
    price_rows: list[dict[str, Any]],
    sm_rows: list[dict[str, Any]],
    ca_rows: list[dict[str, Any]] | None = None,
    *,
    covered_symbols: list[str] | None = None,
) -> tuple[ParquetDuckDBStorage, TaiwanTradingCalendar]:
    storage = ParquetDuckDBStorage(tmp_path / "data")
    cal_df = pd.DataFrame(
        {
            "date": days,
            "is_trading_day": [True] * len(days),
            "holiday_name": [None] * len(days),
            "session_type": ["REGULAR"] * len(days),
        }
    )
    storage.write(DatasetName.TRADING_CALENDAR.value, cal_df, metadata={"source": "twse"})
    storage.write(
        DatasetName.SECURITY_MASTER.value, pd.DataFrame(sm_rows), metadata={"source": "twse"}
    )
    storage.write(
        DatasetName.DAILY_PRICES.value, pd.DataFrame(price_rows), metadata={"source": "finmind"}
    )
    ca_df = (
        normalize_corporate_actions_frame(pd.DataFrame(ca_rows))
        if ca_rows
        else normalize_corporate_actions_frame(pd.DataFrame())
    )
    storage.write(DatasetName.CORPORATE_ACTIONS.value, ca_df, metadata={"source": "finmind"})

    cov_syms = (
        covered_symbols
        if covered_symbols is not None
        else sorted({str(r["symbol"]) for r in sm_rows})
    )
    if cov_syms:
        storage.append_coverage(
            DatasetName.CORPORATE_ACTIONS.value,
            [
                CoverageRecord(
                    dataset=DatasetName.CORPORATE_ACTIONS.value,
                    symbol=s,
                    start_date=days[0],
                    end_date=days[-1],
                    provider="finmind",
                    capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
                    status=CoverageStatus.COMPLETE,
                    row_count=sum(1 for r in (ca_rows or []) if str(r["symbol"]) == s),
                    is_empty_authoritative=True,
                    retrieved_at=_dt(days[-1], 18, 0),
                    data_version="v0001",
                )
                for s in cov_syms
            ],
        )

    cal = TaiwanTradingCalendar.from_trading_days(days)
    DataSyncPipeline(FinMindProvider(), storage, cal).build_total_return_prices(
        incremental=False, require_coverage=True
    )
    return storage, cal


def _run_both_and_compare(
    tmp_path: Path,
    *,
    start_date: date,
    end_date: date,
    windows: tuple[int, ...] = (20,),
    horizons: tuple[int, ...] = (1, 5),
    tag: str = "run",
) -> tuple[Path, Path, bool, dict[str, Any]]:
    cfg_a = Exp001Config(
        experiment=ExperimentIdentityConfig(name="exp001_ref", seed=42),
        data=ExperimentDataConfig(
            path=str(tmp_path / "data"),
            benchmark_symbol="0050",
            start_date=start_date,
            end_date=end_date,
        ),
        factors=ExperimentFactorsConfig(windows=list(windows)),
        labels=ExperimentLabelsConfig(horizons=list(horizons)),
        analysis=ExperimentAnalysisConfig(min_cross_section_size=5, quantiles=2),
        output=ExperimentOutputConfig(base_dir=str(tmp_path / "out_ref")),
    )
    cfg_b = Exp001BConfig(
        experiment=ExperimentIdentityConfig(name="exp001b_opt", seed=42),
        data=ExperimentDataConfig(
            path=str(tmp_path / "data"),
            benchmark_symbol="0050",
            start_date=start_date,
            end_date=end_date,
        ),
        factors=ExperimentFactorsConfig(windows=list(windows)),
        labels=ExperimentLabelsConfig(horizons=list(horizons)),
        analysis=ExperimentAnalysisConfig(min_cross_section_size=5, quantiles=2),
        output=Exp001BOutputConfig(base_dir=str(tmp_path / "out_opt")),
    )
    out_a = run_experiment(cfg_a, run_id_override=tag, generate_report=False)
    res_b = run_exp001b(cfg_b, run_id_override=tag, generate_report=False)
    passed, _df, payload = compare_experiment_outputs(out_a, res_b.output_dir)
    return out_a, res_b.output_dir, passed, payload


# ---------------------------------------------------------------------------
# 1. Exact equivalence across dividends, splits, halts, unsupported CA,
#    missing coverage, and historical market transitions
# ---------------------------------------------------------------------------


def test_exp001b_exact_equivalence_with_dividends_splits_halts_unsupported_and_transitions(
    tmp_path: Path,
) -> None:
    days = _gen_days(date(2024, 1, 2), 34)
    syms = ["1001", "1002", "1003", "1004", "1005", "1006", "1007"]
    price_rows: list[dict[str, Any]] = []

    for s_idx, sym in enumerate(syms, start=1):
        drift = 1.0 + 0.0025 * s_idx
        for i, d in enumerate(days):
            px = 60.0 * (drift**i)
            # 1001: cash dividend on day 24 (ex-date drop of 3.0)
            if sym == "1001" and i >= 24:
                px = max(10.0, px - 3.0)
            # 1002: 2-for-1 stock split on day 25
            if sym == "1002" and i >= 25:
                px = px / 2.0
            # 1003: confirmed suspension on day 12 (inside 20-day window)
            if sym == "1003" and i == 12:
                price_rows.append(_px_row(sym, d, None, None, is_halted=True))
                continue
            # 1004: unsupported RIGHTS_ISSUE on day 23 (discontinuity!)
            # 1005: historical market transition EMERGING -> TWSE on day 10
            if sym == "1005":
                elig = i >= 10
                mkt = "TWSE" if i >= 10 else "EMERGING"
                price_rows.append(
                    _px_row(sym, d, px, px * 1.001, market=mkt, research_eligible=elig)
                )
                continue
            # 1007: missing corporate action coverage -> UNVERIFIED_CORPORATE_ACTIONS
            price_rows.append(_px_row(sym, d, px, px * 1.001))

    # Benchmark ETF 0050
    for i, d in enumerate(days):
        price_rows.append(_px_row("0050", d, 120.0 + 0.5 * i, 120.2 + 0.5 * i))

    sm_rows = [
        _sm_row("1001"),
        _sm_row("1002"),
        _sm_row("1003"),
        _sm_row("1004"),
        _sm_row(
            "1005",
            market="EMERGING",
            listing_date=date(2020, 1, 1),
            effective_date=date(2020, 1, 1),
        ),
        _sm_row("1005", market="TWSE", listing_date=days[10], effective_date=days[10]),
        _sm_row("1006"),
        _sm_row("1007"),
        _sm_row("0050", security_type="etf"),
    ]
    ca_rows = [
        {
            "event_id": compute_event_id(
                "1001", CorporateActionEventType.CASH_DIVIDEND.value, days[24]
            ),
            "symbol": "1001",
            "event_type": CorporateActionEventType.CASH_DIVIDEND.value,
            "announcement_at": _dt(days[20], 9, 0),
            "available_at": _dt(days[20], 9, 0),
            "effective_date": days[24],
            "ex_date": days[24],
            "payment_date": None,
            "cash_per_old_share": 3.0,
            "shares_after_per_old_share": 1.0,
            "source": "twse",
            "source_event_id": "twse:1001:div",
            "revision": 0,
            "validation_status": CorporateActionValidationStatus.VERIFIED.value,
            "notes": "cash_div",
        },
        {
            "event_id": compute_event_id(
                "1002", CorporateActionEventType.STOCK_SPLIT.value, days[25]
            ),
            "symbol": "1002",
            "event_type": CorporateActionEventType.STOCK_SPLIT.value,
            "announcement_at": _dt(days[20], 9, 0),
            "available_at": _dt(days[20], 9, 0),
            "effective_date": days[25],
            "ex_date": days[25],
            "payment_date": None,
            "cash_per_old_share": 0.0,
            "shares_after_per_old_share": 2.0,
            "source": "twse",
            "source_event_id": "twse:1002:split",
            "revision": 0,
            "validation_status": CorporateActionValidationStatus.VERIFIED.value,
            "notes": "split",
        },
        {
            "event_id": compute_event_id(
                "1004", CorporateActionEventType.RIGHTS_ISSUE.value, days[23]
            ),
            "symbol": "1004",
            "event_type": CorporateActionEventType.RIGHTS_ISSUE.value,
            "announcement_at": _dt(days[19], 9, 0),
            "available_at": _dt(days[19], 9, 0),
            "effective_date": days[23],
            "ex_date": days[23],
            "payment_date": None,
            "cash_per_old_share": np.nan,
            "shares_after_per_old_share": np.nan,
            "source": "finmind",
            "source_event_id": "fm:1004:ri",
            "revision": 0,
            "validation_status": CorporateActionValidationStatus.UNSUPPORTED_EVENT_TYPE.value,
            "notes": "rights_issue",
        },
    ]
    # Deliberately omit "1007" from corporate_actions coverage!
    _seed_store(
        tmp_path,
        days,
        price_rows,
        sm_rows,
        ca_rows,
        covered_symbols=["1001", "1002", "1003", "1004", "1005", "1006", "0050"],
    )

    _, _, passed, payload = _run_both_and_compare(
        tmp_path, start_date=days[18], end_date=days[-1], windows=(20,), horizons=(1, 5)
    )
    assert passed is True, f"Mismatches found: {payload['failed_items']}"
    assert payload["global_max_abs_diff"] < 1e-12


# ---------------------------------------------------------------------------
# 2. PIT Regression Tests: Future price mutation, future CA mutation,
#    future event revision, late event publication, query window independence,
#    historical eligibility change & version-aware cache invalidation
# ---------------------------------------------------------------------------


def test_exp001b_pit_future_mutations_revisions_late_events_and_cache_invalidation(
    tmp_path: Path,
) -> None:
    days = _gen_days(date(2024, 1, 2), 32)
    syms = ["2001", "2002", "2003", "2004", "2005"]
    price_rows = [
        _px_row(s, d, 50.0 + i + s_i, 50.2 + i + s_i)
        for s_i, s in enumerate(syms)
        for i, d in enumerate(days)
    ] + [_px_row("0050", d, 100.0 + i, 100.0 + i) for i, d in enumerate(days)]

    sm_rows = [_sm_row(s) for s in syms] + [_sm_row("0050", security_type="etf")]
    # Initial revision 0 cash dividend for 2001 on days[15] (cash=2.0, available on days[14])
    eid_2001 = compute_event_id("2001", CorporateActionEventType.CASH_DIVIDEND.value, days[15])
    ca_v0 = [
        {
            "event_id": eid_2001,
            "symbol": "2001",
            "event_type": CorporateActionEventType.CASH_DIVIDEND.value,
            "announcement_at": _dt(days[14], 9, 0),
            "available_at": _dt(days[14], 9, 0),
            "effective_date": days[15],
            "ex_date": days[15],
            "payment_date": None,
            "cash_per_old_share": 2.0,
            "shares_after_per_old_share": 1.0,
            "source": "twse",
            "source_event_id": "twse:2001:rev0",
            "revision": 0,
            "validation_status": CorporateActionValidationStatus.VERIFIED.value,
            "notes": "rev0",
        }
    ]
    storage, cal = _seed_store(tmp_path, days, price_rows, sm_rows, ca_v0)

    # Record EXP001B MOM_20 at historical decision date days[22] BEFORE any future mutations
    shared_loader = BatchPITDataLoader(storage)
    cfg_b = Exp001BConfig(
        experiment=ExperimentIdentityConfig(name="exp001b_pit", seed=42),
        data=ExperimentDataConfig(
            path=str(tmp_path / "data"),
            benchmark_symbol="0050",
            start_date=days[20],
            end_date=days[22],
        ),
        factors=ExperimentFactorsConfig(windows=[20]),
        labels=ExperimentLabelsConfig(horizons=[1]),
        analysis=ExperimentAnalysisConfig(min_cross_section_size=5, quantiles=2),
        output=Exp001BOutputConfig(base_dir=str(tmp_path / "out_pit")),
    )
    res_before = run_exp001b(
        cfg_b, run_id_override="before", generate_report=False, batch_loader=shared_loader
    )
    f_before = pd.read_parquet(res_before.output_dir / "factors.parquet")
    val_2001_before = float(
        f_before[(f_before["date"] == days[22]) & (f_before["symbol"] == "2001")]["value"].iloc[0]
    )
    val_2002_before = float(
        f_before[(f_before["date"] == days[22]) & (f_before["symbol"] == "2002")]["value"].iloc[0]
    )

    # Now inject ALL FOUR PIT hazards strictly AFTER days[22]:
    # (1) Mutate future prices AFTER days[22]
    dp_mut = pd.DataFrame(price_rows)
    dp_mut.loc[dp_mut["date"] > days[22], ["open", "high", "low", "close"]] = 888.0
    storage.write(DatasetName.DAILY_PRICES.value, dp_mut, metadata={"source": "finmind"})

    # (2) Future revision 1 of days[15] dividend published AFTER days[22] (days[24] 09:00)
    # (3) Late-published dividend for 2002 on days[18] published AFTER days[22] (days[25] 09:00)
    # (4) Future split for 2003 on days[27] announced on days[26]
    ca_mut = [
        *ca_v0,
        {
            "event_id": eid_2001,
            "symbol": "2001",
            "event_type": CorporateActionEventType.CASH_DIVIDEND.value,
            "announcement_at": _dt(days[24], 9, 0),
            "available_at": _dt(days[24], 9, 0),
            "effective_date": days[15],
            "ex_date": days[15],
            "payment_date": None,
            "cash_per_old_share": 9.0,  # revised AFTER days[22]!
            "shares_after_per_old_share": 1.0,
            "source": "twse",
            "source_event_id": "twse:2001:rev1",
            "revision": 1,
            "validation_status": CorporateActionValidationStatus.VERIFIED.value,
            "notes": "rev1_future",
        },
        {
            "event_id": compute_event_id(
                "2002", CorporateActionEventType.CASH_DIVIDEND.value, days[18]
            ),
            "symbol": "2002",
            "event_type": CorporateActionEventType.CASH_DIVIDEND.value,
            "announcement_at": _dt(days[25], 9, 0),
            "available_at": _dt(days[25], 9, 0),  # late publication AFTER days[22]!
            "effective_date": days[18],
            "ex_date": days[18],
            "payment_date": None,
            "cash_per_old_share": 5.0,
            "shares_after_per_old_share": 1.0,
            "source": "twse",
            "source_event_id": "twse:2002:late",
            "revision": 0,
            "validation_status": CorporateActionValidationStatus.VERIFIED.value,
            "notes": "late_event",
        },
        {
            "event_id": compute_event_id(
                "2003", CorporateActionEventType.STOCK_SPLIT.value, days[27]
            ),
            "symbol": "2003",
            "event_type": CorporateActionEventType.STOCK_SPLIT.value,
            "announcement_at": _dt(days[26], 9, 0),
            "available_at": _dt(days[26], 9, 0),
            "effective_date": days[27],
            "ex_date": days[27],
            "payment_date": None,
            "cash_per_old_share": 0.0,
            "shares_after_per_old_share": 4.0,
            "source": "twse",
            "source_event_id": "twse:2003:split",
            "revision": 0,
            "validation_status": CorporateActionValidationStatus.VERIFIED.value,
            "notes": "future_split",
        },
    ]
    storage.write(
        DatasetName.CORPORATE_ACTIONS.value,
        normalize_corporate_actions_frame(pd.DataFrame(ca_mut)),
        metadata={"source": "twse"},
    )
    DataSyncPipeline(FinMindProvider(), storage, cal).build_total_return_prices(
        incremental=False, require_coverage=True
    )

    # Re-run with the SAME shared_loader: version-aware cache MUST invalidate & PIT fallback MUST
    # protect days[22] from future revision, late event, and future price/split mutations!
    res_after = run_exp001b(
        cfg_b, run_id_override="after", generate_report=False, batch_loader=shared_loader
    )
    assert res_after.metadata["telemetry"]["factor_pit_fallback_dates"] >= 1
    f_after = pd.read_parquet(res_after.output_dir / "factors.parquet")
    val_2001_after = float(
        f_after[(f_after["date"] == days[22]) & (f_after["symbol"] == "2001")]["value"].iloc[0]
    )
    val_2002_after = float(
        f_after[(f_after["date"] == days[22]) & (f_after["symbol"] == "2002")]["value"].iloc[0]
    )
    assert val_2001_after == pytest.approx(val_2001_before, abs=1e-12)
    assert val_2002_after == pytest.approx(val_2002_before, abs=1e-12)

    # Verify full equivalence against EXP001 across the mutated dataset (days[20..30])
    _, _, passed_mut, payload_mut = _run_both_and_compare(
        tmp_path, start_date=days[20], end_date=days[30], windows=(20,), horizons=(1,), tag="mut"
    )
    assert passed_mut is True, f"PIT mismatch vs reference: {payload_mut['failed_items']}"

    # Verify query window independence: [days[22]..days[22]] equals [days[20]..days[30]]
    cfg_narrow = cfg_b.model_copy(
        update={
            "data": cfg_b.data.model_copy(update={"start_date": days[22], "end_date": days[22]})
        }
    )
    res_narrow = run_exp001b(
        cfg_narrow, run_id_override="narrow", generate_report=False, batch_loader=shared_loader
    )
    f_narrow = pd.read_parquet(res_narrow.output_dir / "factors.parquet")
    f_wide_d22 = f_after[f_after["date"] == days[22]].reset_index(drop=True)
    pd.testing.assert_frame_equal(f_narrow, f_wide_d22, check_exact=False, rtol=1e-12, atol=1e-12)

    # Verify historical eligibility change invalidates cache & matches reference
    sm_mod = pd.DataFrame(sm_rows)
    sm_mod.loc[sm_mod["symbol"] == "2005", "listing_date"] = days[25]
    sm_mod.loc[sm_mod["symbol"] == "2005", "effective_date"] = days[25]
    storage.write(DatasetName.SECURITY_MASTER.value, sm_mod, metadata={"source": "twse"})
    reclassify_dataset_market_eligibility(storage, DatasetName.DAILY_PRICES.value)
    DataSyncPipeline(FinMindProvider(), storage, cal).build_total_return_prices(
        incremental=False, require_coverage=True
    )
    res_reclass = run_exp001b(
        cfg_narrow, run_id_override="reclass", generate_report=False, batch_loader=shared_loader
    )
    f_reclass = pd.read_parquet(res_reclass.output_dir / "factors.parquet")
    assert "2005" not in set(f_reclass["symbol"])
    shared_loader.close()


# ---------------------------------------------------------------------------
# 3. Synthetic scalability core smoke check & telemetry verification
# ---------------------------------------------------------------------------


def test_exp001b_synthetic_scalability_core_and_telemetry() -> None:
    res = _benchmark_synthetic_vectorized_core(20, 150, windows=(20, 60), horizons=(1, 5), seed=42)
    assert res["measured"] is True
    assert res["total_vectorized_core_seconds"] < 5.0
    assert res["full_engine_with_tidy_df_seconds"] is not None
