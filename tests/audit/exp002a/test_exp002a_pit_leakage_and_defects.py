"""Independent PIT leakage, mutation invariance, and positive regression tests for EXP002A.

Covers:
- Clean input permutation invariance, future price/metadata/IPO/delisting isolation,
  deterministic tie-breaking, and missing-vs-zero turnover separation.
- Positive regression verification for remediated findings EXP002A-AUD-001, 003, 005, 006
  (converted from historical pre-fix bug-reproduction tests during EXP002A.4 Final Audit;
  full classification documented in ``docs/audit/EXP002A_4_TEST_RECONCILIATION.md``).
- Historical snapshot forensic checks on immutable pilot artifacts (EXP002A-AUD-002, 004, 007).
"""

from __future__ import annotations

import gzip
import json
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from experiments.exp002a_universe.universe import (
    HistoricalUniverseConfig,
    _assess_listing_sessions_pit,
    build_historical_universe,
)

from twquant.domain import TAIPEI_TZ

PROC_DIR = Path("data/exp002a_pilot/processed")
RAW_ROOT = Path("data/exp002a_pilot/raw")
PILOT_OUT = Path("outputs/exp002a_universe/pilot_2024_06")


@pytest.fixture(scope="module")
def pilot_inputs() -> tuple[pd.DataFrame, pd.DataFrame, list[date], HistoricalUniverseConfig]:
    px = pd.read_parquet(PROC_DIR / "daily_prices.parquet")
    sm = pd.read_parquet(PROC_DIR / "security_master.parquet")
    cal = pd.read_parquet(PROC_DIR / "trading_calendar.parquet")
    cal_dates = sorted(pd.to_datetime(cal["date"]).dt.date.unique().tolist())
    return px, sm, cal_dates, HistoricalUniverseConfig()


def test_pit_leakage_and_clean_permutation_invariance(
    pilot_inputs: tuple[pd.DataFrame, pd.DataFrame, list[date], HistoricalUniverseConfig],
) -> None:
    """Future prices, metadata, IPOs, delistings, and clean row shuffling cannot alter 2024-06."""
    px, sm, cal_dates, cfg = pilot_inputs
    base = build_historical_universe(px, cal_dates, sm, cfg, target_months=["2024-06"])

    # 1. Clean input permutation invariance
    rng = np.random.default_rng(20261223)
    px_shuf = px.iloc[rng.permutation(len(px))].reset_index(drop=True)
    sm_shuf = sm.iloc[rng.permutation(len(sm))].reset_index(drop=True)
    res_shuf = build_historical_universe(
        px_shuf, list(reversed(cal_dates)), sm_shuf, cfg, target_months=["2024-06"]
    )
    assert base.membership_df.equals(res_shuf.membership_df)
    assert base.rankings_df.equals(res_shuf.rankings_df)

    # 2. Future price mutation (2024-07-01)
    px_fut = px.copy()
    fut_mask = pd.to_datetime(px_fut["date"]).dt.date > date(2024, 6, 28)
    px_fut.loc[fut_mask, "close"] = 0.01
    px_fut.loc[fut_mask, "turnover"] = 9.0e15
    res_fut = build_historical_universe(px_fut, cal_dates, sm, cfg, target_months=["2024-06"])
    assert base.membership_df.equals(res_fut.membership_df)

    # 3. Future security metadata mutation (2330 -> ETF on 2024-07-01)
    sm_fut_meta = pd.concat(
        [
            sm,
            pd.DataFrame(
                [
                    {
                        "symbol": "2330",
                        "name": "台積電",
                        "market": "TWSE",
                        "security_type": "etf",
                        "industry": "ETF",
                        "par_value_twd": None,
                        "par_value_provenance": "UNKNOWN",
                        "listing_date": date(1994, 9, 5),
                        "delisting_date": None,
                        "effective_date": date(2024, 7, 1),
                        "available_at": datetime(2024, 7, 1, 9, 0, tzinfo=TAIPEI_TZ),
                        "source": "future_meta_test",
                    }
                ]
            ),
        ],
        ignore_index=True,
    )
    res_fut_meta = build_historical_universe(
        px, cal_dates, sm_fut_meta, cfg, target_months=["2024-06"]
    )
    assert base.membership_df.equals(res_fut_meta.membership_df)

    # 4. Future IPO insertion (2024-07-01)
    sm_fut_ipo = pd.concat(
        [
            sm,
            pd.DataFrame(
                [
                    {
                        "symbol": "9999",
                        "name": "未來新股",
                        "market": "TWSE",
                        "security_type": "common_stock",
                        "industry": "半導體業",
                        "par_value_twd": 10.0,
                        "par_value_provenance": "CURRENT_SNAPSHOT",
                        "listing_date": date(2024, 7, 1),
                        "delisting_date": None,
                        "effective_date": date(2024, 7, 1),
                        "available_at": datetime(2024, 7, 1, 9, 0, tzinfo=TAIPEI_TZ),
                        "source": "future_ipo_test",
                    }
                ]
            ),
        ],
        ignore_index=True,
    )
    res_fut_ipo = build_historical_universe(
        px, cal_dates, sm_fut_ipo, cfg, target_months=["2024-06"]
    )
    assert base.membership_df.equals(res_fut_ipo.membership_df)

    # 5. Future delisting mutation (2330 delists 2024-07-01)
    sm_fut_delist = sm.copy()
    sm_fut_delist.loc[sm_fut_delist["symbol"] == "2330", "delisting_date"] = date(2024, 7, 1)
    res_fut_delist = build_historical_universe(
        px, cal_dates, sm_fut_delist, cfg, target_months=["2024-06"]
    )
    assert base.membership_df.equals(res_fut_delist.membership_df)


def test_deterministic_tie_breaking_and_missing_vs_zero_turnover() -> None:
    """Verify symbol ASC tie-breaking and strict distinction between missing and 0.0 turnover."""
    cal_dates = [date(2024, 1, d) for d in range(1, 21)]
    sm = pd.DataFrame(
        [
            {
                "symbol": sym,
                "name": f"Stock{sym}",
                "market": "TWSE",
                "security_type": "common_stock",
                "industry": "半導體業",
                "listing_date": date(2020, 1, 1),
                "delisting_date": None,
                "effective_date": date(2020, 1, 1),
                "available_at": datetime(2020, 1, 1, 9, 0, tzinfo=TAIPEI_TZ),
                "source": "synthetic",
            }
            for sym in ("2002", "2001", "2003", "2004")
        ]
    )
    rows: list[dict[str, object]] = []
    for idx, d in enumerate(cal_dates):
        for sym in ("2002", "2001", "2003", "2004"):
            if sym == "2003" and idx == 5:
                continue  # Missing session -> MUST be rejected (not averaged over 19 days!)
            turn = 0.0 if (sym == "2004" and idx == 5) else 100_000_000.0
            status = "NO_TRADE" if (sym == "2004" and idx == 5) else "TRADING"
            rows.append(
                {
                    "date": d,
                    "symbol": sym,
                    "name": f"Stock{sym}",
                    "market": "TWSE",
                    "open": 50.0,
                    "high": 51.0,
                    "low": 49.0,
                    "close": 50.0,
                    "volume": 0.0 if status == "NO_TRADE" else 2_000_000.0,
                    "turnover": turn,
                    "trading_status": status,
                    "is_halted": False,
                    "available_at": datetime(d.year, d.month, d.day, 13, 30, tzinfo=TAIPEI_TZ),
                    "source": "synthetic",
                }
            )
    px = pd.DataFrame(rows)
    cfg = HistoricalUniverseConfig(
        universe_size=2, minimum_listing_sessions=10, turnover_lookback_sessions=20
    )
    res = build_historical_universe(px, cal_dates, sm, cfg, target_months=["2024-01"])

    # Tie between 2001 and 2002 (both 100M) -> 2001 ranks #1, 2002 ranks #2
    assert res.membership_df["symbol"].tolist() == ["2001", "2002"]
    # 2004 (19 days * 100M + 1 NO_TRADE day * 0) / 20 = 95M -> eligible at rank #3
    r2004 = res.rankings_df[res.rankings_df["symbol"] == "2004"].iloc[0]
    assert abs(float(r2004["average_turnover_20d"]) - 95_000_000.0) < 1e-6
    # 2003 (only 19 observed sessions) -> strictly rejected
    e2003 = res.exclusions_df[res.exclusions_df["symbol"] == "2003"].iloc[0]
    assert e2003["exclusion_reason"] == "INSUFFICIENT_PRICE_HISTORY"


def test_audit_001_tpex_to_twse_transfer_retains_multiyear_listing_evidence(
    pilot_inputs: tuple[pd.DataFrame, pd.DataFrame, list[date], HistoricalUniverseConfig],
) -> None:
    """Positive regression for EXP002A-AUD-001 (P1): continuous tape overrides board-transfer date.

    Previously an obsolete pre-fix bug-repro asserting KNOWN_INELIGIBLE; converted after
    EXP002A.2/EXP002A.4 verified continuous TPEx->TWSE listing preservation.
    """
    _, _, cal_dates, _ = pilot_inputs

    # With 1,500 verified in-scope trading sessions (e.g. 6446 藥華藥 on TPEx since 2016),
    # a post-transfer TWSE listing date (2024-01-25) MUST NOT evict the stock.
    status, sess, prov = _assess_listing_sessions_pit(
        official_listing_date=date(2024, 1, 25),
        evidence_observed_sessions=1500,
        calendar_dates=cal_dates,
        selection_date=date(2024, 6, 28),
        minimum_listing_sessions=252,
    )
    assert status == "KNOWN_ELIGIBLE"
    assert sess == 1500
    assert prov == "EVIDENCE_CONTINUOUS_LISTING_OVERRIDES_BOARD_TRANSFER"

    # Historical frozen pilot artifact record (pre-fix baseline kept read-only)
    excl = pd.read_csv(PILOT_OUT / "universe_exclusions.csv", dtype={"symbol": str})
    for sym in ("6446", "6472", "4736", "8476"):
        row = excl[excl["symbol"] == sym].iloc[0]
        assert row["exclusion_reason"] == "INSUFFICIENT_LISTING_HISTORY"


def test_audit_002_suspended_filter_dead_code_and_5347_halt_leakthrough(
    pilot_inputs: tuple[pd.DataFrame, pd.DataFrame, list[date], HistoricalUniverseConfig],
) -> None:
    """Forensic verification of frozen pre-fix pilot artifact (EXP002A-AUD-002)."""
    px, _, _, _ = pilot_inputs
    # Frozen pilot parquet predates EXP002A.2 SUSPENDED parser fix
    assert "SUSPENDED" not in set(px["trading_status"].unique())

    # 5347 世界先進 (Rank #32, Selected) & 1102 亞泥 (Rank #234) halted on 2024-06-05
    px_d = px.assign(_d=pd.to_datetime(px["date"]).dt.date)
    h5347 = px_d[(px_d["symbol"] == "5347") & (px_d["_d"] == date(2024, 6, 5))].iloc[0]
    assert bool(h5347["is_halted"]) is True
    assert h5347["trading_status"] == "NO_TRADE"
    assert pd.isna(h5347["close"]) and float(h5347["turnover"]) == 0.0

    mem = pd.read_parquet(PILOT_OUT / "universe_membership.parquet")
    assert "5347" in set(mem["symbol"])


def test_audit_003_duplicate_symbol_date_preserves_permutation_invariance(
    pilot_inputs: tuple[pd.DataFrame, pd.DataFrame, list[date], HistoricalUniverseConfig],
) -> None:
    """Positive regression for EXP002A-AUD-003 (P1): duplicate (symbol, date) is order-invariant.

    Previously an obsolete pre-fix bug-repro asserting divergent membership for append vs prepend;
    converted to assert bit-identical deterministic resolution and conflict logging.
    """
    px, sm, cal_dates, cfg = pilot_inputs
    dup = px[
        (px["symbol"] == "1101") & (pd.to_datetime(px["date"]).dt.date == date(2024, 6, 28))
    ].copy()
    dup["turnover"] = 100.0

    res_a = build_historical_universe(
        pd.concat([px, dup], ignore_index=True), cal_dates, sm, cfg, target_months=["2024-06"]
    )
    res_b = build_historical_universe(
        pd.concat([dup, px], ignore_index=True), cal_dates, sm, cfg, target_months=["2024-06"]
    )
    pd.testing.assert_frame_equal(res_a.membership_df, res_b.membership_df)
    pd.testing.assert_frame_equal(res_a.rankings_df, res_b.rankings_df)
    assert "1101" in set(res_a.membership_df["symbol"])
    diag = res_a.validation_summary["duplicate_and_conflict_diagnostics"]
    assert diag["conflicting_price_keys"] >= 1


def test_audit_004_resource_estimate_cached_rerun_corruption() -> None:
    """Forensic verification of frozen pre-fix pilot resource_estimate.json (EXP002A-AUD-004)."""
    est = json.loads((PILOT_OUT / "resource_estimate.json").read_text(encoding="utf-8"))
    actual = est["actual_pilot_measurements"]
    extrap = est["extrapolated_2017_2025_estimates"]

    # Stored pilot resource_estimate.json came from 100%-cached run yet claims measured_directly
    assert actual["source"] == "measured_directly_during_pilot"
    assert actual["requests_executed"] == 0
    assert actual["requests_from_cache"] == 62
    assert actual["twse_daily_mean_latency_s"] is None
    assert actual["tpex_daily_mean_latency_s"] is None
    # Silently fell back to hardcoded 0.25s / 0.95s -> 85.5 min instead of cold ~101 min
    assert extrap["estimated_download_duration_minutes"]["stage_a_official_throttled"] == 85.5

    # Compute true 62-file gzip compression ratio from archived raw files
    all_gz = [p for p in RAW_ROOT.rglob("*.json.gz") if p.is_file()]
    assert len(all_gz) == 62
    disk_bytes = sum(p.stat().st_size for p in all_gz)
    uncomp_bytes = sum(len(gzip.decompress(p.read_bytes())) for p in all_gz)
    true_ratio = disk_bytes / uncomp_bytes
    assert abs(true_ratio - 0.2227) < 0.001
    # Stored ratio is inflated to 0.2405 due to excluding 20 non-daily files from denominator
    assert actual["raw_gzip_compression_ratio"] == 0.2405


def test_audit_005_ticker_reuse_blocks_predecessor_evidence_bleed() -> None:
    """Positive regression for EXP002A-AUD-005 (P2): ticker reuse never bleeds predecessor sessions.

    Previously an obsolete pre-fix bug-repro asserting the new issuer inherited 310 sessions;
    converted to assert strict isolation at predecessor delisting_date (30 sessions -> UNKNOWN).
    """
    old_dates = [date(2017, 1, 1) + pd.Timedelta(days=i) for i in range(280)]
    new_dates = [date(2023, 5, 31) + pd.Timedelta(days=i) for i in range(30)]
    cal_dates = sorted(old_dates + new_dates)

    sm_reuse = pd.DataFrame(
        [
            {
                "symbol": "2432",
                "name": "倚天資訊",
                "market": "TWSE",
                "security_type": "common_stock",
                "industry": "電腦及週邊設備業",
                "listing_date": None,
                "delisting_date": date(2018, 9, 1),
                "effective_date": date(2017, 1, 1),
                "available_at": datetime(2017, 1, 1, 9, 0, tzinfo=TAIPEI_TZ),
                "source": "twse_suspendListing",
            },
            {
                "symbol": "2432",
                "name": "倚天酷碁-創",
                "market": "TWSE",
                "security_type": "common_stock",
                "industry": "電腦及週邊設備業",
                "listing_date": None,  # new issuer later delisted -> absent from active master
                "delisting_date": date(2025, 12, 1),
                "effective_date": date(2023, 5, 31),
                "available_at": datetime(2023, 5, 31, 9, 0, tzinfo=TAIPEI_TZ),
                "source": "twse_suspendListing",
            },
        ]
    )
    px_rows = [
        {
            "date": d,
            "symbol": "2432",
            "name": "倚天資訊" if d.year == 2017 else "倚天酷碁-創",
            "market": "TWSE",
            "open": 50.0,
            "high": 51.0,
            "low": 49.0,
            "close": 50.0,
            "volume": 2_000_000.0,
            "turnover": 100_000_000.0,
            "trading_status": "TRADING",
            "is_halted": False,
            "available_at": datetime(d.year, d.month, d.day, 13, 30, tzinfo=TAIPEI_TZ),
            "source": "synthetic",
        }
        for d in cal_dates
    ]
    cfg = HistoricalUniverseConfig(
        universe_size=5, minimum_listing_sessions=252, turnover_lookback_sessions=20
    )
    res = build_historical_universe(
        pd.DataFrame(px_rows), cal_dates, sm_reuse, cfg, target_months=["2023-06"]
    )
    # New issuer only traded 30 sessions after predecessor delisting (2018-09-01) -> rejected
    assert res.membership_df.empty
    e2432 = res.exclusions_df[res.exclusions_df["symbol"] == "2432"].iloc[0]
    assert e2432["exclusion_reason"] == "UNKNOWN_LISTING_AGE"
    assert int(e2432["listing_sessions_est"]) == 30


def test_audit_006_provider_revision_guard_and_sm_same_effective_date_determinism(
    pilot_inputs: tuple[pd.DataFrame, pd.DataFrame, list[date], HistoricalUniverseConfig],
) -> None:
    """Positive regression for EXP002A-AUD-003/006: post-cutoff blocked & master order-invariant.

    Previously asserted opposite membership when reversing same-effective-date master rows;
    converted to assert bit-identical deterministic output and conflict logging.
    """
    px, sm, cal_dates, cfg = pilot_inputs
    base = build_historical_universe(px, cal_dates, sm, cfg, target_months=["2024-06"])

    # 1. Post-cutoff provider correction (available_at = 2024-07-05) MUST be invisible on 2024-06-28
    rev = px[
        (px["symbol"] == "1101") & (pd.to_datetime(px["date"]).dt.date == date(2024, 6, 28))
    ].copy()
    rev["turnover"] = 1.0
    rev["available_at"] = datetime(2024, 7, 5, 18, 0, tzinfo=TAIPEI_TZ)
    res_rev = build_historical_universe(
        pd.concat([px, rev], ignore_index=True), cal_dates, sm, cfg, target_months=["2024-06"]
    )
    assert base.membership_df.equals(res_rev.membership_df)

    # 2. Same (symbol, effective_date) in security_master MUST resolve deterministically
    sm_pair = pd.DataFrame(
        [
            {
                "symbol": "2330",
                "name": "台積電",
                "market": "TWSE",
                "security_type": "common_stock",
                "industry": "半導體業",
                "listing_date": date(1994, 9, 5),
                "delisting_date": None,
                "effective_date": date(2017, 1, 1),
                "available_at": datetime(2017, 1, 1, 9, 0, tzinfo=TAIPEI_TZ),
                "source": "src_a",
            },
            {
                "symbol": "2330",
                "name": "台積電",
                "market": "TWSE",
                "security_type": "etf",
                "industry": "ETF",
                "listing_date": date(1994, 9, 5),
                "delisting_date": None,
                "effective_date": date(2017, 1, 1),
                "available_at": datetime(2017, 1, 1, 9, 0, tzinfo=TAIPEI_TZ),
                "source": "src_b",
            },
        ]
    )
    res_fwd = build_historical_universe(px, cal_dates, sm_pair, cfg, target_months=["2024-06"])
    res_rev_sm = build_historical_universe(
        px, cal_dates, sm_pair.iloc[::-1].reset_index(drop=True), cfg, target_months=["2024-06"]
    )
    pd.testing.assert_frame_equal(res_fwd.membership_df, res_rev_sm.membership_df)
    pd.testing.assert_frame_equal(res_fwd.exclusions_df, res_rev_sm.exclusions_df)
    diag = res_fwd.validation_summary["duplicate_and_conflict_diagnostics"]
    assert diag["security_master_same_effective_date_conflicts"] >= 1


def test_audit_007_offline_resource_estimate_and_doc_cutoff_discrepancies() -> None:
    """Forensic verification of frozen pre-fix pilot offline estimate & #200/#201/#202 ranks."""
    off_est = json.loads(
        Path("outputs/exp002a_universe/pilot_2024_06_offline/resource_estimate.json").read_text(
            encoding="utf-8"
        )
    )
    assert off_est["actual_pilot_measurements"]["source"] == "measured_directly_during_pilot"
    assert off_est["actual_pilot_measurements"]["requests_from_cache"] == 0
    assert off_est["actual_pilot_measurements"]["raw_gzip_compression_ratio"] == 0.15
    assert (
        off_est["extrapolated_2017_2025_estimates"]["storage_requirements_mb"][
            "raw_gzip_archived_mb"
        ]
        == 497.0
    )

    # Verify rank #200 is 1101 台泥 (5.639億) and rank #201 is 2613 中櫃 (5.635億), NOT 1402 (#202)
    rnk = pd.read_csv(PILOT_OUT / "universe_rankings.csv", dtype={"symbol": str})
    assert rnk.iloc[199]["symbol"] == "1101"
    assert rnk.iloc[200]["symbol"] == "2613"
    assert rnk.iloc[201]["symbol"] == "1402"
    assert abs(float(rnk.iloc[199]["average_turnover_20d"]) - 563_930_648.35) < 1e-3
    assert abs(float(rnk.iloc[200]["average_turnover_20d"]) - 563_548_205.40) < 1e-3
