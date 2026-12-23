"""Final independent re-audit: Provider par-value, coverage, PIT/cache, & incremental (Sec 6-9)."""

from __future__ import annotations

import shutil
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from tests.audit.p1_2b_final.independent_ledger import (
    LedgerBar,
    LedgerEvent,
    run_close_to_close_ledger,
)
from twquant.data.adjustments import (
    PriceAdjustmentStatus,
    compute_adjusted_and_total_return_series,
    compute_incremental_adjusted_and_total_return,
    compute_open_to_open_holding_return,
)
from twquant.data.calendar import TaiwanTradingCalendar
from twquant.data.corporate_actions import (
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
from twquant.data.providers import DataProviderError, FinMindProvider, InMemoryDataProvider
from twquant.data.schemas import DatasetName, StorageTier
from twquant.data.storage import ParquetDuckDBStorage
from twquant.data.sync import DataSyncPipeline, reclassify_dataset_market_eligibility
from twquant.data.validator import DataValidator
from twquant.domain import TAIPEI_TZ, Currency


def _tpe(y: int, m: int, d: int, hh: int = 13, mm: int = 30, us: int = 0) -> datetime:
    return datetime(y, m, d, hh, mm, 0, us, tzinfo=TAIPEI_TZ)


def _dp_rows(
    symbol: str, rows: list[tuple[date, float, float]], *, market: str = "TWSE"
) -> pd.DataFrame:
    recs: list[dict[str, Any]] = []
    for d, o, c in rows:
        is_nan = pd.isna(c)
        recs.append(
            {
                "date": d,
                "symbol": symbol,
                "open": float("nan") if pd.isna(o) else float(o),
                "high": float("nan") if is_nan else max(float(o), float(c)),
                "low": float("nan") if is_nan else min(float(o), float(c)),
                "close": float("nan") if is_nan else float(c),
                "volume": 0 if is_nan else 100_000,
                "turnover": 0.0 if is_nan else float(c) * 100_000.0,
                "is_halted": bool(is_nan),
                "trading_status": "SUSPENDED" if is_nan else "TRADING",
                "currency": Currency.TWD.value,
                "market": market,
                "research_eligible": True,
                "available_at": _tpe(d.year, d.month, d.day, 13, 30),
            }
        )
    return pd.DataFrame(recs)


def _cov_rec(
    symbol: str | None,
    start: date,
    end: date,
    *,
    status: CoverageStatus = CoverageStatus.COMPLETE,
    caps: tuple[str, ...] = FULL_CORPORATE_ACTION_CAPABILITIES,
    row_count: int = 0,
    is_empty_authoritative: bool = True,
    provider: str = "finmind",
) -> CoverageRecord:
    return CoverageRecord(
        dataset=DatasetName.CORPORATE_ACTIONS.value,
        symbol=symbol,
        start_date=start,
        end_date=end,
        provider=provider,
        capabilities=caps,
        status=status,
        row_count=row_count,
        is_empty_authoritative=is_empty_authoritative,
        retrieved_at=_tpe(2024, 12, 31, 18, 0),
        data_version="v0001",
    )


# =============================================================================
# Section 6: Provider & Par-Value Re-Audit
# =============================================================================


def test_par_value_10_to_1_transition_with_multi_row_history_and_missing_history(
    tmp_path: Path,
) -> None:
    """Verify multi-row historical par works while missing par stays UNSUPPORTED."""
    days = [date(2023, 7, 10), date(2024, 6, 3), date(2024, 7, 10)]
    cal = TaiwanTradingCalendar.from_trading_days(days)

    # 1. Multi-row historical SM (10 -> 1 on 2024-06-01): 2023 div uses 10, 2024 div uses 1
    st1 = ParquetDuckDBStorage(tmp_path / "multi_sm")
    sm_multi = pd.DataFrame(
        [
            {
                "symbol": "9901",
                "name": "SynthPar",
                "market": "TWSE",
                "security_type": "common_stock",
                "industry": "Tech",
                "listing_date": date(2015, 1, 1),
                "delisting_date": None,
                "effective_date": date(2015, 1, 1),
                "available_at": _tpe(2015, 1, 1, 9, 0),
                "par_value_twd": 10.0,
            },
            {
                "symbol": "9901",
                "name": "SynthPar",
                "market": "TWSE",
                "security_type": "common_stock",
                "industry": "Tech",
                "listing_date": date(2015, 1, 1),
                "delisting_date": None,
                "effective_date": date(2024, 6, 1),
                "available_at": _tpe(2024, 6, 1, 9, 0),
                "par_value_twd": 1.0,
            },
        ]
    )
    st1.write("security_master", sm_multi, tier=StorageTier.PROCESSED)
    raw_divs = FinMindProvider._parse_dividends(
        [
            {
                "stock_id": "9901",
                "year": "111年",
                "CashEarningsDistribution": 0.0,
                "CashStatutorySurplus": 0.0,
                "CashExDividendTradingDate": "",
                "StockEarningsDistribution": 1.0,
                "StockStatutorySurplus": 0.0,
                "StockExDividendTradingDate": "2023-07-10",
                "AnnouncementDate": "2023-06-01",
                "AnnouncementTime": "17:00:00",
            },
            {
                "stock_id": "9901",
                "year": "112年",
                "CashEarningsDistribution": 0.0,
                "CashStatutorySurplus": 0.0,
                "CashExDividendTradingDate": "",
                "StockEarningsDistribution": 0.1,
                "StockStatutorySurplus": 0.0,
                "StockExDividendTradingDate": "2024-07-10",
                "AnnouncementDate": "2024-06-15",
                "AnnouncementTime": "17:00:00",
            },
        ]
    )
    raw_split = FinMindProvider._parse_splits(
        [
            {
                "stock_id": "9901",
                "date": "2024-06-01",
                "type": "面額變更",
                "before_price": 1000.0,
                "after_price": 100.0,
            }
        ]
    )
    pipe1 = DataSyncPipeline(
        InMemoryDataProvider(
            {"corporate_actions": pd.concat([raw_divs, raw_split], ignore_index=True)},
            provider_name="finmind",
        ),
        st1,
        cal,
    )
    pipe1.sync_dataset(
        "corporate_actions",
        start_date=date(2023, 1, 1),
        end_date=date(2024, 12, 31),
        symbols=["9901"],
    )
    ca1 = st1.read("corporate_actions", tier=StorageTier.PROCESSED)
    r2023 = ca1[
        (ca1["event_type"] == "STOCK_DIVIDEND") & (ca1["ex_date"] == date(2023, 7, 10))
    ].iloc[0]
    r2024 = ca1[
        (ca1["event_type"] == "STOCK_DIVIDEND") & (ca1["ex_date"] == date(2024, 7, 10))
    ].iloc[0]
    assert r2023["shares_after_per_old_share"] == pytest.approx(1.1)  # 1 + 1.0/10.0
    assert r2024["shares_after_per_old_share"] == pytest.approx(1.1)  # 1 + 0.1/1.0

    # 2. Missing historical par-value evidence (no par_value_twd in SM) must stay UNSUPPORTED
    st2 = ParquetDuckDBStorage(tmp_path / "no_par")
    sm_no_par = sm_multi.iloc[[0]].copy()
    sm_no_par["par_value_twd"] = float("nan")
    st2.write("security_master", sm_no_par, tier=StorageTier.PROCESSED)
    pipe2 = DataSyncPipeline(
        InMemoryDataProvider({"corporate_actions": raw_divs}, provider_name="finmind"), st2, cal
    )
    pipe2.sync_dataset(
        "corporate_actions",
        start_date=date(2023, 1, 1),
        end_date=date(2024, 12, 31),
        symbols=["9901"],
    )
    ca2 = st2.read("corporate_actions", tier=StorageTier.PROCESSED)
    assert all(
        s == CorporateActionValidationStatus.UNSUPPORTED_MISSING_TERMS.value
        for s in ca2["validation_status"]
    )
    assert ca2["shares_after_per_old_share"].isna().all()


def test_audit_new_001_current_snapshot_par_value_must_not_silently_verify_pre_change_dividend(
    tmp_path: Path,
) -> None:
    """AUDIT-1.2B-FINAL-001: Single current-snapshot par_value_twd=1.0 backdated to listing_date
    contaminates earlier 2024 stock dividend (when par was 10.0 TWD) whenever the later par-change
    split (e.g. 2025-06-30) lies outside the synced corporate_actions window!

    Real Taiwan example: 4763 材料*-KY had par=10.0 TWD on 2024-09-12 (stock_div=1.4978205387 TWD
    -> true ratio = 1.14978205387), then underwent 面額變更 10->1 on 2025-06-30. TWSE t187ap03_L
    returns ONLY current par=1.0 with effective_date=listing_date (2015-11-09). Syncing 2024
    corporate_actions silently marks 2024-09-12 as VERIFIED with ratio 2.49782 (10x error)!
    """
    days = [date(2024, 9, 11), date(2024, 9, 12)]
    cal = TaiwanTradingCalendar.from_trading_days(days)
    st = ParquetDuckDBStorage(tmp_path)
    # Exactly what TWSEProvider._fetch_security_master writes from t187ap03_L today:
    sm_twse_snapshot = pd.DataFrame(
        [
            {
                "symbol": "4763",
                "name": "材料*-KY",
                "market": "TWSE",
                "security_type": "common_stock",
                "industry": "21",
                "listing_date": date(2015, 11, 9),
                "delisting_date": None,
                "effective_date": date(2015, 11, 9),
                "available_at": _tpe(2015, 11, 9, 9, 0),
                "par_value_twd": 1.0,  # CURRENT snapshot par value!
            }
        ]
    )
    st.write("security_master", sm_twse_snapshot, tier=StorageTier.PROCESSED)
    raw_4763_2024 = FinMindProvider._parse_dividends(
        [
            {
                "stock_id": "4763",
                "year": "112年後半年度",
                "CashEarningsDistribution": 6.49055551,
                "CashStatutorySurplus": 0.0,
                "CashExDividendTradingDate": "2024-09-12",
                "StockEarningsDistribution": 1.4978205387,
                "StockStatutorySurplus": 0.0,
                "StockExDividendTradingDate": "2024-09-12",
                "AnnouncementDate": "2024-08-15",
                "AnnouncementTime": "17:00:00",
            }
        ]
    )
    pipe = DataSyncPipeline(
        InMemoryDataProvider({"corporate_actions": raw_4763_2024}, provider_name="finmind"),
        st,
        cal,
    )
    pipe.sync_dataset(
        "corporate_actions",
        start_date=date(2024, 1, 1),
        end_date=date(2024, 12, 31),
        symbols=["4763"],
    )
    ca = st.read("corporate_actions", tier=StorageTier.PROCESSED)
    stock_row = ca[ca["event_type"] == "STOCK_DIVIDEND"].iloc[0]
    # A current-snapshot par != 10 (or any unverified historical par) must NOT silently produce
    # a 10x wrong VERIFIED ratio (2.49782 instead of 1.14978)!
    assert stock_row[
        "validation_status"
    ] != CorporateActionValidationStatus.VERIFIED.value or stock_row[
        "shares_after_per_old_share"
    ] == pytest.approx(1.14978205387, rel=1e-4)


def test_audit_new_001b_explicit_par_values_bypasses_same_fetch_par_change_guard(
    tmp_path: Path,
) -> None:
    """AUDIT-1.2B-FINAL-001 (Subcase B): Passing explicit ``par_values`` into ``FinMindProvider``
    immediately marks pre-change stock dividends ``VERIFIED`` inside ``_parse_dividends()``,
    causing ``DataSyncPipeline._resolve_stock_dividend_par_values()`` to skip them EVEN WHEN
    a later ``面額變更`` split is returned in the exact same fetch!
    """

    class _StubHttp:
        def get_json(
            self, url: str, params: Any = None, headers: Any = None, timeout: float = 30.0
        ) -> Any:
            ds = (params or {}).get("dataset")
            if ds == "TaiwanStockDividend":
                return {
                    "status": 200,
                    "data": [
                        {
                            "stock_id": "4763",
                            "date": "2024-09-12",
                            "year": "112年",
                            "CashEarningsDistribution": 0.0,
                            "CashStatutorySurplus": 0.0,
                            "CashExDividendTradingDate": "",
                            "StockEarningsDistribution": 1.4978,
                            "StockStatutorySurplus": 0.0,
                            "StockExDividendTradingDate": "2024-09-12",
                            "AnnouncementDate": "2024-08-15",
                            "AnnouncementTime": "17:00:00",
                        }
                    ],
                }
            if ds == "TaiwanStockSplitPrice":
                return {
                    "status": 200,
                    "data": [
                        {
                            "stock_id": "4763",
                            "date": "2025-06-30",
                            "type": "面額變更",
                            "before_price": 900.0,
                            "after_price": 90.0,
                        }
                    ],
                }
            return {"status": 200, "data": []}

    cal = TaiwanTradingCalendar.from_trading_days([date(2024, 9, 12), date(2025, 6, 30)])
    st = ParquetDuckDBStorage(tmp_path)
    st.write(
        "security_master",
        pd.DataFrame(
            [
                {
                    "symbol": "4763",
                    "name": "材料*-KY",
                    "market": "TWSE",
                    "security_type": "common_stock",
                    "industry": "21",
                    "listing_date": date(2015, 11, 9),
                    "delisting_date": None,
                    "effective_date": date(2015, 11, 9),
                    "available_at": _tpe(2015, 11, 9, 9, 0),
                    "par_value_twd": 1.0,
                }
            ]
        ),
        tier=StorageTier.PROCESSED,
    )
    fm = FinMindProvider(http_client=_StubHttp(), par_values={"4763": 1.0})
    pipe = DataSyncPipeline(fm, st, cal)
    pipe.sync_dataset(
        "corporate_actions",
        start_date=date(2024, 1, 1),
        end_date=date(2025, 7, 1),
        symbols=["4763"],
    )
    ca = st.read("corporate_actions", tier=StorageTier.PROCESSED)
    sd = ca[ca["event_type"] == "STOCK_DIVIDEND"].iloc[0]
    assert sd["validation_status"] != CorporateActionValidationStatus.VERIFIED.value


def test_finmind_symbols_none_vs_explicit_capability_semantics(tmp_path: Path) -> None:
    """Verify symbols=None rejected capital reduction yields PARTIAL vs explicit COMPLETE."""

    class _StubHttp:
        def get_json(
            self, url: str, params: Any = None, headers: Any = None, timeout: float = 30.0
        ) -> Any:
            ds = (params or {}).get("dataset")
            if ds == "TaiwanStockCapitalReductionReferencePrice" and "data_id" not in (
                params or {}
            ):
                raise DataProviderError("HTTP 400 Bad Request: data_id required")
            return {"status": 200, "data": []}

    days = [date(2024, 6, 3), date(2024, 6, 4)]
    cal = TaiwanTradingCalendar.from_trading_days(days)

    # symbols=None -> PARTIAL (missing CAPITAL_REDUCTION)
    st_none = ParquetDuckDBStorage(tmp_path / "none")
    pipe_none = DataSyncPipeline(FinMindProvider(http_client=_StubHttp()), st_none, cal)
    pipe_none.sync_dataset("corporate_actions", start_date=days[0], end_date=days[1], symbols=None)
    cov_none = evaluate_symbol_coverage(
        st_none.read_coverage("corporate_actions"),
        dataset="corporate_actions",
        symbol="2330",
        required_start=days[0],
        required_end=days[1],
        required_capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
    )
    assert cov_none.status == CoverageStatus.PARTIAL
    assert "CAPITAL_REDUCTION" in cov_none.missing_capabilities

    # explicit symbols=["2330"] -> COMPLETE (empty authoritative)
    st_exp = ParquetDuckDBStorage(tmp_path / "explicit")
    pipe_exp = DataSyncPipeline(FinMindProvider(http_client=_StubHttp()), st_exp, cal)
    pipe_exp.sync_dataset(
        "corporate_actions", start_date=days[0], end_date=days[1], symbols=["2330"]
    )
    cov_exp = evaluate_symbol_coverage(
        st_exp.read_coverage("corporate_actions"),
        dataset="corporate_actions",
        symbol="2330",
        required_start=days[0],
        required_end=days[1],
        required_capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
    )
    assert cov_exp.status == CoverageStatus.COMPLETE


# =============================================================================
# Section 7: Data Coverage & Readiness Re-Audit
# =============================================================================


def test_coverage_state_machine_all_scenarios() -> None:
    """Verify no manifest, empty auth/non-auth, partial caps, gaps, overlaps, adjacent, failed."""
    d_s, d_m1, d_m2, d_e = date(2024, 1, 1), date(2024, 4, 15), date(2024, 4, 1), date(2024, 12, 31)

    # No manifest + no legacy rows -> NOT_FETCHED; with legacy rows -> UNKNOWN
    assert (
        evaluate_symbol_coverage(
            None,
            dataset="corporate_actions",
            symbol="2330",
            required_start=d_s,
            required_end=d_e,
            required_capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
            has_legacy_rows_without_metadata=False,
        ).status
        == CoverageStatus.NOT_FETCHED
    )
    assert (
        evaluate_symbol_coverage(
            None,
            dataset="corporate_actions",
            symbol="2330",
            required_start=d_s,
            required_end=d_e,
            required_capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
            has_legacy_rows_without_metadata=True,
        ).status
        == CoverageStatus.UNKNOWN
    )

    # Empty authoritative -> COMPLETE; empty non-authoritative -> UNKNOWN
    assert (
        evaluate_symbol_coverage(
            [_cov_rec("2330", d_s, d_e, row_count=0, is_empty_authoritative=True)],
            dataset="corporate_actions",
            symbol="2330",
            required_start=d_s,
            required_end=d_e,
            required_capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
        ).status
        == CoverageStatus.COMPLETE
    )
    assert (
        evaluate_symbol_coverage(
            [_cov_rec("2330", d_s, d_e, row_count=0, is_empty_authoritative=False)],
            dataset="corporate_actions",
            symbol="2330",
            required_start=d_s,
            required_end=d_e,
            required_capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
        ).status
        == CoverageStatus.UNKNOWN
    )

    # Dividends-only does NOT imply COMPLETE coverage of splits/cap-red/rights
    div_only = evaluate_symbol_coverage(
        [_cov_rec("2330", d_s, d_e, caps=("CASH_DIVIDEND", "STOCK_DIVIDEND"), row_count=2)],
        dataset="corporate_actions",
        symbol="2330",
        required_start=d_s,
        required_end=d_e,
        required_capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
    )
    assert div_only.status == CoverageStatus.PARTIAL
    assert set(div_only.missing_capabilities) == {
        "STOCK_SPLIT",
        "REVERSE_SPLIT",
        "CAPITAL_REDUCTION",
        "RIGHTS_ISSUE",
    }

    # Overlapping + adjacent intervals merge to COMPLETE
    merged = evaluate_symbol_coverage(
        [
            _cov_rec("2330", d_s, d_m1, row_count=1),
            _cov_rec("2330", d_m2, date(2024, 6, 30), row_count=1),
            _cov_rec("2330", date(2024, 7, 1), d_e, row_count=0, is_empty_authoritative=True),
        ],
        dataset="corporate_actions",
        symbol="2330",
        required_start=d_s,
        required_end=d_e,
        required_capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
    )
    assert merged.status == CoverageStatus.COMPLETE

    # Failed fetch -> FAILED
    failed = evaluate_symbol_coverage(
        [_cov_rec("2330", d_s, d_e, status=CoverageStatus.FAILED, is_empty_authoritative=False)],
        dataset="corporate_actions",
        symbol="2330",
        required_start=d_s,
        required_end=d_e,
        required_capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
    )
    assert failed.status == CoverageStatus.FAILED


def test_audit_new_003_coverage_gap_on_non_trading_ex_date_must_not_mark_resumption_valid() -> None:
    """AUDIT-1.2B-FINAL-003: Coverage gap on a non-trading calendar day (e.g. typhoon closure)
    inside ``(prev_valid_date, row_date]`` is silently ignored by ``covers_date(row_date)``!
    """
    d_prev, d_res = date(2024, 7, 23), date(2024, 7, 26)
    cov_gap = evaluate_symbol_coverage(
        [_cov_rec("2330", d_prev, d_prev), _cov_rec("2330", d_res, d_res)],
        dataset="corporate_actions",
        symbol="2330",
        required_start=d_prev,
        required_end=d_res,
        required_capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
    )
    assert cov_gap.status == CoverageStatus.PARTIAL
    assert cov_gap.missing_intervals == ((date(2024, 7, 24), date(2024, 7, 25)),)

    dp = _dp_rows("2330", [(d_prev, 100.0, 100.0), (d_res, 95.0, 95.0)])
    tr = compute_adjusted_and_total_return_series(dp, None, coverage_assessments={"2330": cov_gap})
    hp = compute_open_to_open_holding_return(
        dp, None, symbol="2330", entry_date=d_prev, exit_date=d_res, coverage_assessment=cov_gap
    )
    # 2024-07-24..25 is UNCOVERED (a typhoon ex-date like 2884/1701 2024-07-25 could be missed!).
    # Neither TRI nor open-to-open return should be marked VALID across an uncovered calendar gap!
    assert (
        tr.loc[1, "adjustment_status"] == PriceAdjustmentStatus.UNVERIFIED_CORPORATE_ACTIONS.value
    )
    assert not hp.is_valid


def test_audit_new_004_all_unverified_total_return_dataset_must_not_report_total_return_ready(
    tmp_path: Path,
) -> None:
    """AUDIT-1.2B-FINAL-004: A total_return_prices dataset with 0 VALID rows (100%
    UNVERIFIED_CORPORATE_ACTIONS / NaN) still reports ``research_ready=True`` and
    ``total_return_ready=True`` in ``DataValidator.validate_storage()``!
    """
    days = [date(2024, 6, 3), date(2024, 6, 4)]
    cal = TaiwanTradingCalendar.from_trading_days(days)
    st = ParquetDuckDBStorage(tmp_path)
    dp = _dp_rows("2330", [(days[0], 100.0, 100.0), (days[1], 102.0, 102.0)])
    st.write("daily_prices", dp, tier=StorageTier.PROCESSED)
    pipe = DataSyncPipeline(InMemoryDataProvider({}), st, cal)
    pipe.build_total_return_prices(incremental=False, require_coverage=True)

    tr = st.read("total_return_prices", tier=StorageTier.PROCESSED)
    assert (
        tr["adjustment_status"] == PriceAdjustmentStatus.UNVERIFIED_CORPORATE_ACTIONS.value
    ).all()
    rep = DataValidator(cal).validate_storage(st)
    # An entirely unverified derived dataset must NOT claim total_return_ready=True!
    assert not rep.total_return_ready


def test_audit_new_004b_never_fetched_corporate_actions_must_not_produce_valid_ready_tri(
    tmp_path: Path,
) -> None:
    """AUDIT-1.2B-FINAL-004 (Subcase B): When ``corporate_actions`` has NEVER been fetched
    (no ``_coverage.json`` and no ``_watermarks.json``), default ``build_total_return_prices()``
    (``require_coverage=False``, also used by CLI ``download --build-total-return`` and
    ``build-total-return``) silently marks all rows ``VALID``, and ``DataValidator`` reports
    ``total_return_ready=True`` with 0 errors!
    """
    days = [date(2024, 7, 1), date(2024, 7, 2)]
    cal = TaiwanTradingCalendar.from_trading_days(days)
    st = ParquetDuckDBStorage(tmp_path)
    dp = _dp_rows("2317", [(days[0], 215.0, 216.0), (days[1], 212.0, 204.5)])
    st.write(
        "daily_prices",
        dp,
        tier=StorageTier.PROCESSED,
        metadata={"source": "finmind", "fetched_at": _tpe(2024, 7, 2, 18, 0).isoformat()},
    )
    pipe = DataSyncPipeline(InMemoryDataProvider({}), st, cal)
    pipe.build_total_return_prices(incremental=False)  # default CLI path!
    rep = DataValidator(cal).validate_storage(st)
    assert not rep.total_return_ready


# =============================================================================
# Section 8: Point-in-Time & Cache Dependency Audit
# =============================================================================


def test_pit_five_path_equivalence_and_microsecond_boundaries(tmp_path: Path) -> None:
    """Compare raw PIT ref, query-time recalc, materialized TRI, warm cache, cold cache."""
    days = [date(2024, 6, 3), date(2024, 6, 4), date(2024, 6, 5), date(2024, 6, 6)]
    cal = TaiwanTradingCalendar.from_trading_days(days)
    st = ParquetDuckDBStorage(tmp_path)
    dp = _dp_rows(
        "2330",
        [
            (days[0], 100.0, 100.0),
            (days[1], 95.0, 96.0),
            (days[2], 97.0, 98.0),
            (days[3], 99.0, 100.0),
        ],
    )
    avail_rev0 = _tpe(2024, 5, 1, 9, 0)
    avail_rev1 = _tpe(2024, 6, 6, 10, 0, us=500_000)
    ev_id = compute_event_id("2330", "CASH_DIVIDEND", days[1])
    ca = pd.DataFrame(
        [
            {
                "event_id": ev_id,
                "symbol": "2330",
                "event_type": "CASH_DIVIDEND",
                "action_type": "CASH_DIVIDEND",
                "announcement_at": avail_rev0,
                "available_at": avail_rev0,
                "effective_date": days[1],
                "ex_date": days[1],
                "payment_date": None,
                "cash_per_old_share": 4.0,
                "shares_after_per_old_share": 1.0,
                "cash_per_share": 4.0,
                "share_ratio": 1.0,
                "currency": "TWD",
                "source": "finmind",
                "source_event_id": "r0",
                "revision": 0,
                "validation_status": "VERIFIED",
                "notes": None,
            },
            {
                "event_id": ev_id,
                "symbol": "2330",
                "event_type": "CASH_DIVIDEND",
                "action_type": "CASH_DIVIDEND",
                "announcement_at": avail_rev1,
                "available_at": avail_rev1,
                "effective_date": days[1],
                "ex_date": days[1],
                "payment_date": None,
                "cash_per_old_share": 6.0,
                "shares_after_per_old_share": 1.0,
                "cash_per_share": 6.0,
                "share_ratio": 1.0,
                "currency": "TWD",
                "source": "finmind",
                "source_event_id": "r1",
                "revision": 1,
                "validation_status": "VERIFIED",
                "notes": None,
            },
        ]
    )
    st.write("daily_prices", dp, tier=StorageTier.PROCESSED)
    st.write("corporate_actions", ca, tier=StorageTier.PROCESSED)
    st.append_coverage("corporate_actions", [_cov_rec("2330", days[0], days[-1], row_count=2)])
    pipe = DataSyncPipeline(InMemoryDataProvider({}), st, cal)
    pipe.build_total_return_prices(incremental=False)

    # Independent ledger for rev0 (cash=4.0) and rev1 (cash=6.0)
    lbars = [
        LedgerBar(d, Decimal(str(o)), Decimal(str(c)), Decimal(str(o)), Decimal(str(c)))
        for d, o, c in [
            (days[0], 100.0, 100.0),
            (days[1], 95.0, 96.0),
            (days[2], 97.0, 98.0),
            (days[3], 99.0, 100.0),
        ]
    ]
    ref_rev0 = run_close_to_close_ledger(
        lbars[:3], [LedgerEvent(days[1], "CASH_DIVIDEND", Decimal("4"), Decimal("1"))]
    )
    ref_rev1 = run_close_to_close_ledger(
        lbars, [LedgerEvent(days[1], "CASH_DIVIDEND", Decimal("6"), Decimal("1"))]
    )

    loader = PointInTimeDataLoader(st, cal, strict_research_scope=True)
    # 1 microsecond BEFORE rev1: must use on-the-fly PIT recalc (rev0)
    t_before = _tpe(2024, 6, 6, 10, 0, us=499_999)
    assert not loader._is_materialized_tr_pit_compatible(t_before, t_before.date())
    v_cold = loader.view(t_before)
    v_warm = loader.view(t_before)
    pd.testing.assert_frame_equal(v_cold.total_return_prices, v_warm.total_return_prices)
    assert float(v_cold.total_return_prices.iloc[1]["total_return_index"]) == pytest.approx(
        float(ref_rev0[1].tri), rel=1e-13
    )

    # Exactly AT and 1 microsecond AFTER rev1: compatible with materialized TRI (rev1)
    for ts in (_tpe(2024, 6, 6, 10, 0, us=500_000), _tpe(2024, 6, 6, 10, 0, us=500_001)):
        assert loader._is_materialized_tr_pit_compatible(ts, ts.date())
        v_mat = loader.view(ts)
        # Compare materialized path against direct on-the-fly PIT computation
        df_otf = loader._compute_pit_total_return_prices(ts, None, ts.date(), False)
        assert float(v_mat.total_return_prices.iloc[1]["total_return_index"]) == pytest.approx(
            float(ref_rev1[1].tri), rel=1e-13
        )
        assert float(df_otf.iloc[1]["total_return_index"]) == pytest.approx(
            float(ref_rev1[1].tri), rel=1e-13
        )

    # Dependency invalidation: mutate historical price -> must invalidate materialized TRI & cache
    dp_corr = dp.copy()
    dp_corr.loc[0, "close"] = 102.0
    dp_corr.loc[0, "high"] = 102.0
    st.write("daily_prices", dp_corr, tier=StorageTier.PROCESSED)
    assert not loader._is_materialized_tr_pit_compatible(_tpe(2024, 6, 6, 18, 0), date(2024, 6, 6))
    v_after_price_mut = loader.view(_tpe(2024, 6, 6, 18, 0))
    assert float(v_after_price_mut.total_return_prices.iloc[0]["raw_close"]) == pytest.approx(102.0)


def test_audit_new_005_materialized_tr_must_invalidate_on_sm_and_no_ca_dp_mutation(
    tmp_path: Path,
) -> None:
    """AUDIT-1.2B-FINAL-005: _is_materialized_tr_pit_compatible() misses TWO invalidation paths:
    1) Mutating ``security_master`` (v0001 -> v0002) never invalidates materialized TRI despite
       ``security_master_version`` being stored in metadata and claimed in the docstring.
    2) When ``corporate_actions`` is absent (or deleted), line 392 returns True unconditionally,
       failing to check ``daily_prices_version`` and serving stale TRI after price mutation!
    """
    days = [date(2024, 6, 3), date(2024, 6, 4)]
    cal = TaiwanTradingCalendar.from_trading_days(days)

    # Subcase A: security_master mutation with corporate_actions present
    st_a = ParquetDuckDBStorage(tmp_path / "sm_mut")
    sm1 = pd.DataFrame(
        [
            {
                "symbol": "2330",
                "name": "TSMC",
                "market": "TWSE",
                "security_type": "common_stock",
                "industry": "Semi",
                "listing_date": date(1994, 9, 5),
                "delisting_date": None,
                "effective_date": date(1994, 9, 5),
                "available_at": _tpe(1994, 9, 5, 9, 0),
                "par_value_twd": 10.0,
            }
        ]
    )
    dp = _dp_rows("2330", [(days[0], 100.0, 100.0), (days[1], 105.0, 105.0)])
    ca_empty = pd.DataFrame(
        columns=[
            "event_id",
            "symbol",
            "event_type",
            "action_type",
            "announcement_at",
            "available_at",
            "effective_date",
            "ex_date",
            "payment_date",
            "cash_per_old_share",
            "shares_after_per_old_share",
            "cash_per_share",
            "share_ratio",
            "currency",
            "source",
            "source_event_id",
            "revision",
            "validation_status",
            "notes",
        ]
    )
    st_a.write("security_master", sm1, tier=StorageTier.PROCESSED)
    st_a.write("daily_prices", dp, tier=StorageTier.PROCESSED)
    st_a.write("corporate_actions", ca_empty, tier=StorageTier.PROCESSED)
    st_a.append_coverage("corporate_actions", [_cov_rec("2330", days[0], days[1])])
    DataSyncPipeline(InMemoryDataProvider({}), st_a, cal).build_total_return_prices(
        incremental=False
    )
    loader_a = PointInTimeDataLoader(st_a, cal)
    sm2 = sm1.copy()
    sm2.loc[0, "par_value_twd"] = 1.0
    st_a.write("security_master", sm2, tier=StorageTier.PROCESSED)
    assert not loader_a._is_materialized_tr_pit_compatible(_tpe(2024, 6, 4, 18, 0), days[1])

    # Subcase B: corporate_actions absent + daily_prices mutated
    st_b = ParquetDuckDBStorage(tmp_path / "no_ca")
    st_b.write("daily_prices", dp, tier=StorageTier.PROCESSED)
    DataSyncPipeline(InMemoryDataProvider({}), st_b, cal).build_total_return_prices(
        incremental=False
    )
    dp2 = dp.copy()
    dp2.loc[1, "close"] = 120.0
    dp2.loc[1, "high"] = 120.0
    st_b.write("daily_prices", dp2, tier=StorageTier.PROCESSED)
    loader_b = PointInTimeDataLoader(st_b, cal)
    v_b = loader_b.view(_tpe(2024, 6, 4, 18, 0))
    assert float(v_b.total_return_prices.iloc[1]["raw_close"]) == pytest.approx(120.0)


# =============================================================================
# Section 9: Full vs Incremental & Window Independence (1, 5, 10, 20, 60, 120 days)
# =============================================================================


def _norm_tr_for_compare(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy().reset_index(drop=True)
    if "applied_event_ids" in out.columns:
        out["applied_event_ids"] = out["applied_event_ids"].fillna("").astype(str)
    return out


def test_full_vs_incremental_daily_weekly_random_overlapping_backfill_and_horizons() -> None:
    """Verify full vs incremental parity across daily/weekly/random/overlapping/backfill/correction
    updates and holding-period window independence for h in (1, 5, 10, 20, 60, 120) trading days.
    """
    # Build 180 synthetic trading days (Mon-Fri)
    trading_days: list[date] = []
    cur = date(2024, 1, 2)
    while len(trading_days) < 180:
        if cur.weekday() < 5:
            trading_days.append(cur)
        cur = date.fromordinal(cur.toordinal() + 1)

    rows: list[tuple[date, float, float]] = []
    price = 100.0
    for idx, d in enumerate(trading_days):
        if idx == 40:
            price = price - 3.0  # ex-div
        elif idx == 90:
            price = price / 2.0  # 2x split
        elif idx == 135:
            price = price - 1.5  # ex-div
        o = round(price * (1.0 + 0.002 * ((idx % 5) - 2)), 2)
        c = round(price * (1.0 + 0.003 * ((idx % 7) - 3)), 2)
        price = c
        rows.append((d, o, c))

    dp = _dp_rows("2330", rows)
    ca = pd.DataFrame(
        [
            {
                "event_id": compute_event_id("2330", "CASH_DIVIDEND", trading_days[40]),
                "symbol": "2330",
                "event_type": "CASH_DIVIDEND",
                "action_type": "CASH_DIVIDEND",
                "announcement_at": _tpe(2024, 2, 1, 9, 0),
                "available_at": _tpe(2024, 2, 1, 9, 0),
                "effective_date": trading_days[40],
                "ex_date": trading_days[40],
                "payment_date": None,
                "cash_per_old_share": 3.0,
                "shares_after_per_old_share": 1.0,
                "cash_per_share": 3.0,
                "share_ratio": 1.0,
                "currency": "TWD",
                "source": "finmind",
                "source_event_id": "e1",
                "revision": 0,
                "validation_status": "VERIFIED",
                "notes": None,
            },
            {
                "event_id": compute_event_id("2330", "STOCK_SPLIT", trading_days[90]),
                "symbol": "2330",
                "event_type": "STOCK_SPLIT",
                "action_type": "STOCK_SPLIT",
                "announcement_at": _tpe(2024, 4, 1, 9, 0),
                "available_at": _tpe(2024, 4, 1, 9, 0),
                "effective_date": trading_days[90],
                "ex_date": trading_days[90],
                "payment_date": None,
                "cash_per_old_share": 0.0,
                "shares_after_per_old_share": 2.0,
                "cash_per_share": 0.0,
                "share_ratio": 2.0,
                "currency": "TWD",
                "source": "finmind",
                "source_event_id": "e2",
                "revision": 0,
                "validation_status": "VERIFIED",
                "notes": None,
            },
            {
                "event_id": compute_event_id("2330", "CASH_DIVIDEND", trading_days[135]),
                "symbol": "2330",
                "event_type": "CASH_DIVIDEND",
                "action_type": "CASH_DIVIDEND",
                "announcement_at": _tpe(2024, 6, 1, 9, 0),
                "available_at": _tpe(2024, 6, 1, 9, 0),
                "effective_date": trading_days[135],
                "ex_date": trading_days[135],
                "payment_date": None,
                "cash_per_old_share": 1.5,
                "shares_after_per_old_share": 1.0,
                "cash_per_share": 1.5,
                "share_ratio": 1.0,
                "currency": "TWD",
                "source": "finmind",
                "source_event_id": "e3",
                "revision": 0,
                "validation_status": "VERIFIED",
                "notes": None,
            },
        ]
    )

    full = compute_adjusted_and_total_return_series(dp, ca)

    # 1. Daily incremental updates (first 60 days)
    inc_daily = pd.DataFrame()
    for end_i in range(1, 61):
        inc_daily = compute_incremental_adjusted_and_total_return(
            inc_daily, dp.iloc[:end_i].copy(), ca
        )
    pd.testing.assert_frame_equal(
        _norm_tr_for_compare(inc_daily),
        _norm_tr_for_compare(full.iloc[:60]),
        check_exact=False,
        check_dtype=False,
        rtol=1e-12,
        atol=1e-12,
    )

    # 2. Weekly incremental updates (step=5)
    inc_weekly = pd.DataFrame()
    for end_i in range(5, len(dp) + 5, 5):
        sub = dp.iloc[: min(end_i, len(dp))].copy()
        inc_weekly = compute_incremental_adjusted_and_total_return(inc_weekly, sub, ca)
    pd.testing.assert_frame_equal(
        _norm_tr_for_compare(inc_weekly),
        _norm_tr_for_compare(full),
        check_exact=False,
        check_dtype=False,
        rtol=1e-12,
        atol=1e-12,
    )

    # 3. Randomly ordered / overlapping batches + missing-interval backfill + interrupted recovery
    batches = [dp.iloc[80:130], dp.iloc[0:50], dp.iloc[40:95], dp.iloc[120:180]]
    accum = pd.DataFrame()
    inc_rand = pd.DataFrame()
    for batch in batches:
        accum = (
            pd.concat([accum, batch], ignore_index=True)
            .drop_duplicates(subset=["date", "symbol"])
            .sort_values("date")
            .reset_index(drop=True)
        )
        inc_rand = compute_incremental_adjusted_and_total_return(inc_rand, accum, ca)
    pd.testing.assert_frame_equal(
        _norm_tr_for_compare(inc_rand),
        _norm_tr_for_compare(full),
        check_exact=False,
        check_dtype=False,
        rtol=1e-12,
        atol=1e-12,
    )

    # 4. Historical price correction
    dp_corr = dp.copy()
    dp_corr.loc[20, "close"] = float(dp_corr.loc[20, "close"]) + 2.5
    dp_corr.loc[20, "high"] = max(float(dp_corr.loc[20, "high"]), float(dp_corr.loc[20, "close"]))
    inc_corr = compute_incremental_adjusted_and_total_return(inc_weekly, dp_corr, ca)
    full_corr = compute_adjusted_and_total_return_series(dp_corr, ca)
    pd.testing.assert_frame_equal(
        _norm_tr_for_compare(inc_corr),
        _norm_tr_for_compare(full_corr),
        check_exact=False,
        check_dtype=False,
        rtol=1e-12,
        atol=1e-12,
    )

    # 5. Holding-period window independence for h in (1, 5, 10, 20, 60, 120)
    sub_start_idx = 30
    sub_tr = compute_adjusted_and_total_return_series(dp.iloc[sub_start_idx:].copy(), ca)
    anchor_idx = 45
    for h in (1, 5, 10, 20, 60, 120):
        d_entry = trading_days[anchor_idx]
        d_exit = trading_days[anchor_idx + h]
        # Close-to-close return full vs sub-window
        cc_full = (
            float(full.loc[full["date"] == d_exit, "total_return_index"].iloc[0])
            / float(full.loc[full["date"] == d_entry, "total_return_index"].iloc[0])
            - 1.0
        )
        cc_sub = (
            float(sub_tr.loc[sub_tr["date"] == d_exit, "total_return_index"].iloc[0])
            / float(sub_tr.loc[sub_tr["date"] == d_entry, "total_return_index"].iloc[0])
            - 1.0
        )
        assert cc_full == pytest.approx(cc_sub, rel=1e-12, abs=1e-12)

        # Open-to-open: direct vs full tr_open_exit/tr_open_entry vs sub ratio
        hp_direct = compute_open_to_open_holding_return(
            dp, ca, symbol="2330", entry_date=d_entry, exit_date=d_exit
        )
        oo_full = (
            float(full.loc[full["date"] == d_exit, "tr_open_exit"].iloc[0])
            / float(full.loc[full["date"] == d_entry, "tr_open_entry"].iloc[0])
            - 1.0
        )
        oo_sub = (
            float(sub_tr.loc[sub_tr["date"] == d_exit, "tr_open_exit"].iloc[0])
            / float(sub_tr.loc[sub_tr["date"] == d_entry, "tr_open_entry"].iloc[0])
            - 1.0
        )
        assert hp_direct.is_valid
        assert hp_direct.net_return == pytest.approx(oo_full, rel=1e-12, abs=1e-12)
        assert oo_full == pytest.approx(oo_sub, rel=1e-12, abs=1e-12)


def test_audit_new_008_full_rebuild_must_remove_stale_ineligible_rows(tmp_path: Path) -> None:
    """AUDIT-1.2B-FINAL-008: ``build_total_return_prices(incremental=False)`` calls
    ``upsert_incremental()`` instead of ``write()``, so rows that become ``research_eligible=False``
    after a ``security_master`` correction & reclassification persist forever in
    ``total_return_prices`` even after a full rebuild!
    """
    d0, d1 = date(2024, 7, 1), date(2024, 7, 2)
    cal = TaiwanTradingCalendar.from_trading_days([d0, d1])
    st = ParquetDuckDBStorage(tmp_path)
    sm_old = pd.DataFrame(
        [
            {
                "symbol": "1563",
                "name": "巧新",
                "market": "TWSE",
                "security_type": "common_stock",
                "industry": "12",
                "listing_date": d0,
                "delisting_date": None,
                "effective_date": d0,
                "available_at": _tpe(2024, 7, 1, 9, 0),
                "par_value_twd": 10.0,
            }
        ]
    )
    dp = _dp_rows("1563", [(d0, 70.0, 70.0), (d1, 72.0, 72.0)])
    st.write("security_master", sm_old, tier=StorageTier.PROCESSED)
    st.write("daily_prices", dp, tier=StorageTier.PROCESSED)
    pipe = DataSyncPipeline(InMemoryDataProvider({}), st, cal)
    pipe.build_total_return_prices(incremental=False)
    assert len(st.read("total_return_prices")) == 2

    # Correct listing_date from d0 to d1, reclassify daily_prices, and run FULL rebuild
    sm_new = sm_old.copy()
    sm_new["listing_date"] = d1
    sm_new["effective_date"] = d1
    st.write("security_master", sm_new, tier=StorageTier.PROCESSED)
    reclassify_dataset_market_eligibility(st, "daily_prices")
    assert int(st.read("daily_prices")["research_eligible"].sum()) == 1

    pipe.build_total_return_prices(incremental=False)
    tr_rebuilt = st.read("total_return_prices")
    # Expected: stale pre-IPO row d0 MUST be removed by full rebuild!
    assert len(tr_rebuilt) == 1
    assert tr_rebuilt["date"].tolist() == [d1]


def test_audit_new_006_incremental_halt_day_event_and_base_index_change() -> None:
    """AUDIT-1.2B-FINAL-006: _find_earliest_dirty_index() skips halt rows (NaN close) and ignores
    base_index changes, causing incremental != full divergence on trailing halt events & base_index.
    """
    d0, d1 = date(2024, 6, 3), date(2024, 6, 4)
    dp = _dp_rows("2330", [(d0, 100.0, 100.0), (d1, float("nan"), float("nan"))])
    tr_before = compute_adjusted_and_total_return_series(dp, None)
    ca_late = pd.DataFrame(
        [
            {
                "event_id": compute_event_id("2330", "CASH_DIVIDEND", d1),
                "symbol": "2330",
                "event_type": "CASH_DIVIDEND",
                "action_type": "CASH_DIVIDEND",
                "announcement_at": _tpe(2024, 6, 4, 9, 0),
                "available_at": _tpe(2024, 6, 4, 9, 0),
                "effective_date": d1,
                "ex_date": d1,
                "payment_date": None,
                "cash_per_old_share": 5.0,
                "shares_after_per_old_share": 1.0,
                "cash_per_share": 5.0,
                "share_ratio": 1.0,
                "currency": "TWD",
                "source": "finmind",
                "source_event_id": "x1",
                "revision": 0,
                "validation_status": "VERIFIED",
                "notes": None,
            }
        ]
    )
    tr_inc = compute_incremental_adjusted_and_total_return(tr_before, dp, ca_late)
    tr_full = compute_adjusted_and_total_return_series(dp, ca_late)
    assert tr_inc.loc[1, "adjustment_status"] == tr_full.loc[1, "adjustment_status"]
    assert tr_inc.loc[1, "applied_event_ids"] == tr_full.loc[1, "applied_event_ids"]

    # Also test base_index change (100 -> 1000)
    dp_ok = _dp_rows("2330", [(d0, 100.0, 100.0), (d1, 105.0, 105.0)])
    tr_100 = compute_adjusted_and_total_return_series(dp_ok, None, base_index=100.0)
    tr_inc_1000 = compute_incremental_adjusted_and_total_return(
        tr_100, dp_ok, None, base_index=1000.0
    )
    tr_full_1000 = compute_adjusted_and_total_return_series(dp_ok, None, base_index=1000.0)
    assert float(tr_inc_1000.loc[0, "total_return_index"]) == pytest.approx(
        float(tr_full_1000.loc[0, "total_return_index"])
    )


def test_deleted_processed_dataset_detected_by_validator(tmp_path: Path) -> None:
    """Verify deleting a processed dataset is detected as ERROR by DataValidator."""
    days = [date(2024, 6, 3), date(2024, 6, 4)]
    cal = TaiwanTradingCalendar.from_trading_days(days)
    st = ParquetDuckDBStorage(tmp_path)
    dp = _dp_rows("2330", [(days[0], 100.0, 100.0), (days[1], 102.0, 102.0)])
    st.write("daily_prices", dp, tier=StorageTier.PROCESSED)
    shutil.rmtree(tmp_path / "processed" / "daily_prices")
    rep = DataValidator(cal).validate_storage(st, datasets=["daily_prices"])
    assert not rep.passed
    assert not rep.raw_price_ready


def test_pit_single_dependency_mutations_and_intraday_open_guard(tmp_path: Path) -> None:
    """Verify Section 8 single-dependency invalidations & Section 4 intraday 09:00 guard.

    Tests invalidation when mutating one dependency at a time:
    - Coverage manifest expansion (UNVERIFIED -> VALID)
    - Provider precedence override (twse overrides finmind at same revision=0)
    - Market research scope switch (TWSE+TPEX -> TWSE only)
    - Intraday 09:00 query blocks same-day tr_open_entry (available_at=13:30)
    """
    days = [date(2024, 6, 3), date(2024, 6, 4)]
    cal = TaiwanTradingCalendar.from_trading_days(days)
    st = ParquetDuckDBStorage(tmp_path)

    dp = pd.concat(
        [
            _dp_rows("2330", [(days[0], 100.0, 100.0), (days[1], 95.0, 96.0)], market="TWSE"),
            _dp_rows("6488", [(days[0], 500.0, 500.0), (days[1], 505.0, 510.0)], market="TPEX"),
        ],
        ignore_index=True,
    )
    ev_id = compute_event_id("2330", "CASH_DIVIDEND", days[1])
    ca_fm = pd.DataFrame(
        [
            {
                "event_id": ev_id,
                "symbol": "2330",
                "event_type": "CASH_DIVIDEND",
                "action_type": "CASH_DIVIDEND",
                "announcement_at": _tpe(2024, 5, 1, 9, 0),
                "available_at": _tpe(2024, 5, 1, 9, 0),
                "effective_date": days[1],
                "ex_date": days[1],
                "payment_date": None,
                "cash_per_old_share": 4.0,
                "shares_after_per_old_share": 1.0,
                "cash_per_share": 4.0,
                "share_ratio": 1.0,
                "currency": "TWD",
                "source": "finmind",
                "source_event_id": "fm0",
                "revision": 0,
                "validation_status": "VERIFIED",
                "notes": None,
            }
        ]
    )
    st.write("daily_prices", dp, tier=StorageTier.PROCESSED)
    st.write("corporate_actions", ca_fm, tier=StorageTier.PROCESSED)
    # Initial coverage covers ONLY 2330 (6488 NOT_FETCHED)
    st.append_coverage("corporate_actions", [_cov_rec("2330", days[0], days[1], row_count=1)])
    DataSyncPipeline(InMemoryDataProvider({}), st, cal).build_total_return_prices(
        incremental=False, require_coverage=True
    )

    loader = PointInTimeDataLoader(st, cal, strict_research_scope=True)

    # 1. Intraday 09:00 on d1 must NOT expose d1 tr_open_entry (available_at=13:30)
    v_open = loader.view(_tpe(2024, 6, 4, 9, 0))
    assert v_open.total_return_prices is not None
    assert days[1] not in set(v_open.total_return_prices["date"])

    # 2. Coverage manifest mutation (add COMPLETE coverage for 6488) -> invalidates materialized TRI
    v_before_cov = loader.view(_tpe(2024, 6, 4, 18, 0))
    assert v_before_cov.total_return_prices is not None
    r6488_before = v_before_cov.total_return_prices[
        v_before_cov.total_return_prices["symbol"] == "6488"
    ]
    assert not r6488_before["is_adjustment_valid"].any()

    st.append_coverage("corporate_actions", [_cov_rec("6488", days[0], days[1], row_count=0)])
    assert not loader._is_materialized_tr_pit_compatible(_tpe(2024, 6, 4, 18, 0), days[1])
    v_after_cov = loader.view(_tpe(2024, 6, 4, 18, 0))
    assert v_after_cov.total_return_prices is not None
    r6488_after = v_after_cov.total_return_prices[
        v_after_cov.total_return_prices["symbol"] == "6488"
    ]
    assert r6488_after["is_adjustment_valid"].all()

    # 3. Provider precedence mutation (twse rev=0 cash=5.0 overrides finmind rev=0 cash=4.0)
    ca_twse = ca_fm.copy()
    ca_twse.loc[0, "source"] = "twse"
    ca_twse.loc[0, "cash_per_old_share"] = 5.0
    ca_twse.loc[0, "cash_per_share"] = 5.0
    ca_twse.loc[0, "source_event_id"] = "twse0"
    st.upsert_incremental("corporate_actions", ca_twse, tier=StorageTier.PROCESSED)
    v_after_prov = loader.view(_tpe(2024, 6, 4, 18, 0))
    assert v_after_prov.total_return_prices is not None
    r2330_d1 = v_after_prov.total_return_prices[
        (v_after_prov.total_return_prices["symbol"] == "2330")
        & (v_after_prov.total_return_prices["date"] == days[1])
    ].iloc[0]
    assert float(r2330_d1["cash_distribution"]) == pytest.approx(5.0)
    assert float(r2330_d1["total_return_index"]) == pytest.approx(101.0)  # (96+5)/100*100

    # 4. Market research scope switch (TWSE only excludes 6488 TPEX)
    loader_twse = PointInTimeDataLoader(
        st, cal, research_markets=("TWSE",), strict_research_scope=True
    )
    assert not loader_twse._is_materialized_tr_pit_compatible(_tpe(2024, 6, 4, 18, 0), days[1])
    v_twse = loader_twse.view(_tpe(2024, 6, 4, 18, 0))
    assert v_twse.total_return_prices is not None
    assert set(v_twse.total_return_prices["symbol"].unique()) == {"2330"}
