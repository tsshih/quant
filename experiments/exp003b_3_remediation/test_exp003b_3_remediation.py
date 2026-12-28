"""Comprehensive regression & artifact validation suite for EXP003B.3.

Covers:
1. All 10 mandatory P1 Theme Database PIT regression tests (incl. exact external audit repro)
2. End-to-end PIT clustering integration test (returns, masks, universe, TRI segments, order)
3. Synthetic reporting integrity (no hardcoded PASS; NOT_TESTED never counted as PASS)
4. Scenarios A-J unit checks (decline != positive leadership, overlap vs Jaccard)
5. Multi-seed, held-out, detection delay, performance & terminal audit artifact validation
"""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest

from experiments.exp003b_2_foundation.part_b_theme_database import (
    ProspectiveThemeDatabase,
    ThemeDatabaseError,
)
from experiments.exp003b_2_foundation.part_c_d_e_dynamic_clustering import (
    DiscoveryConfig,
    MarketReturnPanel,
    classify_cluster_leadership,
    compute_ewma_corr_detailed,
    discover_clusters_pit,
    evaluate_group_recovery,
    run_pit_tracking_pipeline,
    verify_pit_invariances,
)

EXP_DIR = Path(__file__).resolve().parent
EXP_3B2_DIR = EXP_DIR.parent / "exp003b_2_foundation"
TAIPEI_TZ = ZoneInfo("Asia/Taipei")


def _mk_db(tmp_path: Path, name: str = "db") -> ProspectiveThemeDatabase:
    return ProspectiveThemeDatabase(db_dir=tmp_path / name)


def _setup_repro_db(tmp_path: Path) -> ProspectiveThemeDatabase:
    """Exact external audit reproduction fixture:
    - 2021-01-01 criteria v1 threshold = 0.70
    - 2021-01-02 member M1 confidence = 0.80 (evidence EV1 valid throughout)
    """
    db = _mk_db(tmp_path)
    t_init = datetime(2021, 1, 1, 9, 0, 0, tzinfo=TAIPEI_TZ)
    db.register_theme(
        theme_id="L3_TEST",
        theme_code="TEST",
        name_zh="測試",
        name_en="Test",
        created_at=t_init,
        inclusion_criteria="v1",
        exclusion_criteria="none",
        evidence_requirements="filing",
        confidence_threshold=0.70,
        review_frequency="QUARTERLY",
        expiration_policy="365d",
    )
    db.register_evidence(
        evidence_id="EV1",
        evidence_type="MOPS_FILING",
        source_url="https://mops.twse.com.tw/ev1",
        published_at=datetime(2021, 1, 2, 8, 0, 0, tzinfo=TAIPEI_TZ),
        captured_at=datetime(2021, 1, 2, 8, 30, 0, tzinfo=TAIPEI_TZ),
        expires_at=datetime(2023, 1, 1, 0, 0, 0, tzinfo=TAIPEI_TZ),
        excerpt_hash="h1",
        license_class="PUBLIC_FILING",
        is_primary_filing=True,
    )
    db.add_membership(
        theme_id="L3_TEST",
        symbol="M1",
        issuer_id="ISS_M1",
        effective_from=date(2021, 1, 2),
        available_at=datetime(2021, 1, 2, 9, 0, 0, tzinfo=TAIPEI_TZ),
        evidence_ids=["EV1"],
        confidence=0.80,
        source="mops",
    )
    return db


# ---------------------------------------------------------------------------
# 1. All 10 Mandatory P1 Theme Database PIT Regression Tests
# ---------------------------------------------------------------------------


def test_p1_01_future_threshold_increase_no_leak(tmp_path: Path) -> None:
    db = _setup_repro_db(tmp_path)
    as_of_2021 = datetime(2021, 6, 1, 18, 0, 0, tzinfo=TAIPEI_TZ)
    before = db.get_theme_members("L3_TEST", as_of_2021)["symbol"].tolist()
    assert before == ["M1"]

    # Add 2022 criteria raising threshold to 0.90
    db.revise_theme_criteria(
        theme_id="L3_TEST",
        criteria_version=2,
        effective_from=date(2022, 1, 1),
        available_at=datetime(2022, 1, 1, 9, 0, 0, tzinfo=TAIPEI_TZ),
        inclusion_criteria="v2 strict",
        exclusion_criteria="none",
        evidence_requirements="filing",
        confidence_threshold=0.90,
        review_frequency="QUARTERLY",
        expiration_policy="365d",
    )
    after = db.get_theme_members("L3_TEST", as_of_2021)["symbol"].tolist()
    assert after == before == ["M1"]
    assert db.get_symbol_themes("M1", as_of_2021)["theme_id"].tolist() == ["L3_TEST"]
    # On 2022-02-01, v2 threshold=0.90 IS active -> M1 (0.80) filtered out
    assert db.get_theme_members("L3_TEST", datetime(2022, 2, 1, 18, 0, 0, tzinfo=TAIPEI_TZ)).empty


def test_p1_02_future_threshold_decrease_no_leak(tmp_path: Path) -> None:
    db = _setup_repro_db(tmp_path)
    # Member M_LOW with confidence=0.60 (< v1 0.70)
    db.add_membership(
        theme_id="L3_TEST",
        symbol="M_LOW",
        issuer_id="ISS_LOW",
        effective_from=date(2021, 1, 2),
        available_at=datetime(2021, 1, 2, 9, 0, 0, tzinfo=TAIPEI_TZ),
        evidence_ids=["EV1"],
        confidence=0.60,
        source="mops",
    )
    as_of_2021 = datetime(2021, 6, 1, 18, 0, 0, tzinfo=TAIPEI_TZ)
    assert "M_LOW" not in db.get_theme_members("L3_TEST", as_of_2021)["symbol"].tolist()

    # Future criteria lowers threshold to 0.50
    db.revise_theme_criteria(
        theme_id="L3_TEST",
        criteria_version=2,
        effective_from=date(2022, 1, 1),
        available_at=datetime(2022, 1, 1, 9, 0, 0, tzinfo=TAIPEI_TZ),
        inclusion_criteria="v2 loose",
        exclusion_criteria="none",
        evidence_requirements="filing",
        confidence_threshold=0.50,
        review_frequency="QUARTERLY",
        expiration_policy="365d",
    )
    assert "M_LOW" not in db.get_theme_members("L3_TEST", as_of_2021)["symbol"].tolist()
    assert (
        "M_LOW"
        in db.get_theme_members("L3_TEST", datetime(2022, 2, 1, 18, 0, 0, tzinfo=TAIPEI_TZ))[
            "symbol"
        ].tolist()
    )


def test_p1_03_future_evidence_invisible_before_available(tmp_path: Path) -> None:
    db = _setup_repro_db(tmp_path)
    db.register_evidence(
        evidence_id="EV_FUT",
        evidence_type="MOPS_FILING",
        source_url="https://mops.twse.com.tw/ev_fut",
        published_at=datetime(2021, 9, 1, 12, 0, 0, tzinfo=TAIPEI_TZ),
        captured_at=datetime(2021, 9, 1, 13, 0, 0, tzinfo=TAIPEI_TZ),
        excerpt_hash="hf",
        license_class="PUBLIC_FILING",
    )
    db.add_membership(
        theme_id="L3_TEST",
        symbol="M_FUT",
        issuer_id="ISS_FUT",
        effective_from=date(2021, 1, 10),
        available_at=datetime(2021, 1, 10, 18, 0, 0, tzinfo=TAIPEI_TZ),
        evidence_ids=["EV_FUT"],
        confidence=0.90,
        source="mops",
    )
    # Before EV_FUT is available, M_FUT must NOT be active!
    assert (
        "M_FUT"
        not in db.get_theme_members("L3_TEST", datetime(2021, 6, 1, 18, 0, 0, tzinfo=TAIPEI_TZ))[
            "symbol"
        ].tolist()
    )
    assert (
        "M_FUT"
        in db.get_theme_members("L3_TEST", datetime(2021, 9, 2, 18, 0, 0, tzinfo=TAIPEI_TZ))[
            "symbol"
        ].tolist()
    )


def test_p1_04_late_evidence_publication_and_capture_gap(tmp_path: Path) -> None:
    db = _setup_repro_db(tmp_path)
    db.register_evidence(
        evidence_id="EV_LATE",
        evidence_type="MOPS_FILING",
        source_url="https://mops.twse.com.tw/ev_late",
        published_at=datetime(2021, 4, 1, 10, 0, 0, tzinfo=TAIPEI_TZ),
        captured_at=datetime(2021, 6, 15, 10, 0, 0, tzinfo=TAIPEI_TZ),
        excerpt_hash="hl",
        license_class="PUBLIC_FILING",
    )
    db.add_membership(
        theme_id="L3_TEST",
        symbol="M_LATE",
        issuer_id="ISS_LATE",
        effective_from=date(2021, 4, 1),
        available_at=datetime(2021, 4, 1, 12, 0, 0, tzinfo=TAIPEI_TZ),
        evidence_ids=["EV_LATE"],
        confidence=0.85,
        source="mops",
    )
    # Available only after max(published_at, captured_at) = 2021-06-15 10:00
    assert (
        "M_LATE"
        not in db.get_theme_members("L3_TEST", datetime(2021, 6, 1, 18, 0, 0, tzinfo=TAIPEI_TZ))[
            "symbol"
        ].tolist()
    )
    assert (
        "M_LATE"
        in db.get_theme_members("L3_TEST", datetime(2021, 6, 16, 18, 0, 0, tzinfo=TAIPEI_TZ))[
            "symbol"
        ].tolist()
    )


def test_p1_05_future_revocation_no_leak(tmp_path: Path) -> None:
    db = _setup_repro_db(tmp_path)
    db.revise_membership(
        theme_id="L3_TEST",
        symbol="M1",
        issuer_id="ISS_M1",
        effective_from=date(2021, 1, 2),
        available_at=datetime(2021, 10, 1, 9, 0, 0, tzinfo=TAIPEI_TZ),
        evidence_ids=["EV1"],
        source="audit",
        event_type="REVOKE",
    )
    assert db.get_theme_members("L3_TEST", datetime(2021, 6, 1, 18, 0, 0, tzinfo=TAIPEI_TZ))[
        "symbol"
    ].tolist() == ["M1"]
    assert db.get_theme_members("L3_TEST", datetime(2021, 10, 2, 18, 0, 0, tzinfo=TAIPEI_TZ)).empty


def test_p1_06_retroactive_revision_no_leak(tmp_path: Path) -> None:
    db = _setup_repro_db(tmp_path)
    # Retroactive confidence downgrade effective 2021-01-02 but known only on 2021-12-01
    db.revise_membership(
        theme_id="L3_TEST",
        symbol="M1",
        issuer_id="ISS_M1",
        effective_from=date(2021, 1, 2),
        available_at=datetime(2021, 12, 1, 9, 0, 0, tzinfo=TAIPEI_TZ),
        evidence_ids=["EV1"],
        source="correction",
        confidence=0.40,
    )
    df_jun = db.get_theme_members("L3_TEST", datetime(2021, 6, 1, 18, 0, 0, tzinfo=TAIPEI_TZ))
    assert df_jun["symbol"].tolist() == ["M1"]
    assert float(df_jun["confidence"].iloc[0]) == 0.80
    assert db.get_theme_members("L3_TEST", datetime(2021, 12, 2, 18, 0, 0, tzinfo=TAIPEI_TZ)).empty


def test_p1_07_future_theme_registration_no_leak(tmp_path: Path) -> None:
    db = _setup_repro_db(tmp_path)
    db.register_theme(
        theme_id="L3_FUTURE",
        theme_code="FUTURE",
        name_zh="未來",
        name_en="Future",
        created_at=datetime(2022, 6, 1, 9, 0, 0, tzinfo=TAIPEI_TZ),
        inclusion_criteria="future",
        exclusion_criteria="none",
        evidence_requirements="filing",
        confidence_threshold=0.70,
        review_frequency="QUARTERLY",
        expiration_policy="365d",
    )
    db.add_membership(
        theme_id="L3_FUTURE",
        symbol="M1",
        issuer_id="ISS_M1",
        effective_from=date(2022, 6, 1),
        available_at=datetime(2022, 6, 1, 10, 0, 0, tzinfo=TAIPEI_TZ),
        evidence_ids=["EV1"],
        confidence=0.90,
        source="mops",
    )
    as_of_2021 = datetime(2021, 6, 1, 18, 0, 0, tzinfo=TAIPEI_TZ)
    assert db.get_theme_members("L3_FUTURE", as_of_2021).empty
    assert db.resolve_theme_criteria("L3_FUTURE", as_of_2021) is None
    assert "L3_FUTURE" not in db.get_symbol_themes("M1", as_of_2021)["theme_id"].tolist()
    assert "L3_FUTURE" not in db.get_membership_history(as_of=as_of_2021)["theme_id"].tolist()
    snap = tmp_path / "snap_2021"
    db.export_snapshot("SNAP_2021", snap, as_of_2021)
    assert ProspectiveThemeDatabase.validate_snapshot(snap)["valid"] is True
    snap_themes = pd.read_parquet(snap / "theme_registry.parquet")
    assert "L3_FUTURE" not in snap_themes["theme_id"].tolist()


def test_p1_08_unknown_timestamp_excluded(tmp_path: Path) -> None:
    db = _setup_repro_db(tmp_path)
    # Unknown evidence available_at
    db.register_evidence(
        evidence_id="EV_UNK",
        evidence_type="MOPS_FILING",
        source_url="https://mops.twse.com.tw/ev_unk",
        captured_at=datetime(2021, 2, 1, 9, 0, 0, tzinfo=TAIPEI_TZ),
        available_at=None,
        excerpt_hash="hu",
        license_class="PUBLIC_FILING",
    )
    db.add_membership(
        theme_id="L3_TEST",
        symbol="M_UNK_EV",
        issuer_id="ISS_UNK_EV",
        effective_from=date(2021, 2, 1),
        available_at=datetime(2021, 2, 1, 10, 0, 0, tzinfo=TAIPEI_TZ),
        evidence_ids=["EV_UNK"],
        confidence=0.95,
        source="mops",
    )
    db.add_membership(
        theme_id="L3_TEST",
        symbol="M_UNK_MEM",
        issuer_id="ISS_UNK_MEM",
        effective_from=date(2021, 2, 1),
        available_at=None,
        evidence_ids=["EV1"],
        confidence=0.95,
        source="mops",
    )
    members = db.get_theme_members("L3_TEST", datetime(2021, 6, 1, 18, 0, 0, tzinfo=TAIPEI_TZ))[
        "symbol"
    ].tolist()
    assert members == ["M1"]


def test_p1_09_multiple_criteria_revisions_resolution(tmp_path: Path) -> None:
    db = _setup_repro_db(tmp_path)
    # v2 announced early (2021-03-01) but effective 2021-07-01 (threshold 0.90)
    db.revise_theme_criteria(
        theme_id="L3_TEST",
        criteria_version=2,
        effective_from=date(2021, 7, 1),
        available_at=datetime(2021, 3, 1, 9, 0, 0, tzinfo=TAIPEI_TZ),
        inclusion_criteria="v2",
        exclusion_criteria="none",
        evidence_requirements="filing",
        confidence_threshold=0.90,
        review_frequency="QUARTERLY",
        expiration_policy="365d",
    )
    # v3 announced later (2021-08-01) effective 2021-09-01 (threshold 0.75)
    db.revise_theme_criteria(
        theme_id="L3_TEST",
        criteria_version=3,
        effective_from=date(2021, 9, 1),
        available_at=datetime(2021, 8, 1, 9, 0, 0, tzinfo=TAIPEI_TZ),
        inclusion_criteria="v3",
        exclusion_criteria="none",
        evidence_requirements="filing",
        confidence_threshold=0.75,
        review_frequency="QUARTERLY",
        expiration_policy="365d",
    )
    # June: v1 (0.70) active -> M1 (0.80) IN
    assert (
        db.resolve_theme_criteria("L3_TEST", datetime(2021, 6, 1, 18, 0, 0, tzinfo=TAIPEI_TZ))[
            "criteria_version"
        ]
        == 1
    )
    assert db.get_theme_members("L3_TEST", datetime(2021, 6, 1, 18, 0, 0, tzinfo=TAIPEI_TZ))[
        "symbol"
    ].tolist() == ["M1"]
    # July: v2 (0.90) active -> M1 (0.80) OUT
    assert (
        db.resolve_theme_criteria("L3_TEST", datetime(2021, 7, 15, 18, 0, 0, tzinfo=TAIPEI_TZ))[
            "criteria_version"
        ]
        == 2
    )
    assert db.get_theme_members("L3_TEST", datetime(2021, 7, 15, 18, 0, 0, tzinfo=TAIPEI_TZ)).empty
    # Sept: v3 (0.75) active -> M1 (0.80) BACK IN
    assert (
        db.resolve_theme_criteria("L3_TEST", datetime(2021, 9, 15, 18, 0, 0, tzinfo=TAIPEI_TZ))[
            "criteria_version"
        ]
        == 3
    )
    assert db.get_theme_members("L3_TEST", datetime(2021, 9, 15, 18, 0, 0, tzinfo=TAIPEI_TZ))[
        "symbol"
    ].tolist() == ["M1"]


def test_p1_10_persist_reload_and_snapshot_equivalence(tmp_path: Path) -> None:
    db = _setup_repro_db(tmp_path)
    db.revise_theme_criteria(
        theme_id="L3_TEST",
        criteria_version=2,
        effective_from=date(2022, 1, 1),
        available_at=datetime(2022, 1, 1, 9, 0, 0, tzinfo=TAIPEI_TZ),
        inclusion_criteria="v2",
        exclusion_criteria="none",
        evidence_requirements="filing",
        confidence_threshold=0.90,
        review_frequency="QUARTERLY",
        expiration_policy="365d",
    )
    as_of_2021 = datetime(2021, 6, 1, 18, 0, 0, tzinfo=TAIPEI_TZ)
    reloaded = ProspectiveThemeDatabase(db_dir=tmp_path / "db")
    pd.testing.assert_frame_equal(
        db.get_theme_members("L3_TEST", as_of_2021),
        reloaded.get_theme_members("L3_TEST", as_of_2021),
    )
    pd.testing.assert_frame_equal(
        db.get_symbol_themes("M1", as_of_2021),
        reloaded.get_symbol_themes("M1", as_of_2021),
    )
    # Snapshot must NOT leak 2022 threshold into theme_registry.parquet
    snap = tmp_path / "snap_eq"
    db.export_snapshot("SNAP_EQ", snap, as_of_2021)
    assert ProspectiveThemeDatabase.validate_snapshot(snap)["valid"] is True
    snap_reg = pd.read_parquet(snap / "theme_registry.parquet")
    assert (
        float(snap_reg.loc[snap_reg["theme_id"] == "L3_TEST", "confidence_threshold"].iloc[0])
        == 0.70
    )
    assert (
        int(snap_reg.loc[snap_reg["theme_id"] == "L3_TEST", "latest_criteria_version"].iloc[0]) == 1
    )

    # Tampered criteria snapshot must fail validation
    crit_fp = snap / "theme_criteria_revisions.parquet"
    df_bad = pd.read_parquet(crit_fp)
    df_bad["available_at"] = "2025-01-01T00:00:00+08:00"
    df_bad.to_parquet(crit_fp, index=False)
    with pytest.raises(ThemeDatabaseError, match="SHA-256 mismatch"):
        ProspectiveThemeDatabase.validate_snapshot(snap)


# ---------------------------------------------------------------------------
# 2. End-to-End PIT Clustering & Honest Reporting Tests
# ---------------------------------------------------------------------------


def test_e2e_pit_clustering_full_panel_mutation() -> None:
    rng = np.random.default_rng(7)
    t_len, n = 140, 60
    dates = [f"T{t:03d}" for t in range(t_len)]
    syms = [f"S{i:04d}" for i in range(n)]
    mkt = rng.normal(0.0, 0.012, size=(t_len, 1))
    r = 0.9 * mkt + rng.normal(0.0, 0.01, size=(t_len, n))
    for g in range(3):
        r[:, g * 15 : (g + 1) * 15] += rng.normal(0.0, 0.02, size=(t_len, 1))
    v = np.ones_like(r, dtype=bool)
    u = np.ones_like(r, dtype=bool)
    u[:, 55:] = False
    u[91:, 55:] = True  # stocks 55..59 enter universe only AFTER T090
    seg = np.zeros_like(r, dtype=np.int64)
    seg[100:, 5] = 1  # TRI break AFTER T090

    panel_base = MarketReturnPanel(dates, syms, r, v, universe_mask=u, tri_segment_ids=seg)
    cfg = DiscoveryConfig(lookback=60, corr_threshold=0.45, min_cluster_size=3)
    snaps_b, rows_b = run_pit_tracking_pipeline(panel_base, ["T070", "T090", "T120"], "T090", cfg)

    # Mutate EVERYTHING strictly after T090 + permute symbol order
    r_m = r.copy()
    r_m[91:] = rng.normal(0.0, 0.30, size=(t_len - 91, n))
    v_m = v.copy()
    v_m[91:] = rng.random((t_len - 91, n)) > 0.5
    u_m = u.copy()
    u_m[91:] = False
    seg_m = seg.copy()
    seg_m[91:] = 9
    perm = rng.permutation(n)
    panel_mut = MarketReturnPanel(
        dates,
        [syms[i] for i in perm],
        r_m[:, perm],
        v_m[:, perm],
        universe_mask=u_m[:, perm],
        tri_segment_ids=seg_m[:, perm],
    )
    snaps_m, rows_m = run_pit_tracking_pipeline(panel_mut, ["T070", "T090", "T120"], "T090", cfg)

    assert list(snaps_b.keys()) == list(snaps_m.keys()) == ["T070", "T090"]
    for d in snaps_b:
        assert snaps_b[d].symbols == snaps_m[d].symbols
        assert np.array_equal(snaps_b[d].labels, snaps_m[d].labels)
        assert snaps_b[d].clusters == snaps_m[d].clusters
    assert "S0055" not in snaps_b["T090"].symbols
    assert "S0005" in snaps_b["T090"].symbols
    assert rows_b == rows_m


def test_not_tested_reporting_and_ewma_psd() -> None:
    rng = np.random.default_rng(11)
    r = rng.normal(0.0, 0.015, size=(90, 20))
    p = MarketReturnPanel(
        [f"T{t:03d}" for t in range(90)], [f"S{i:02d}" for i in range(20)], r, np.ones_like(r, bool)
    )
    cfg = DiscoveryConfig(lookback=60, estimator="ewma", half_life=10.0, use_shrinkage=True)
    fut_s, perm_s = verify_pit_invariances(
        p, "T089", cfg, run_future_check=False, run_permutation_check=True
    )
    assert fut_s == "NOT_TESTED"
    assert perm_s == "PASS"

    # Verify EWMA PSD repair & shrinkage
    corr, _mr, min_fin, _rep, lam, _tc, _tp = compute_ewma_corr_detailed(
        r[-60:], half_life=5.0, min_eff_obs=8.0, use_shrinkage=True, verify_psd=True
    )
    assert corr.shape == (20, 20)
    assert min_fin >= -1e-6
    assert 0.0 <= lam <= 1.0


def test_decline_leadership_and_overlap_vs_jaccard() -> None:
    rng = np.random.default_rng(19)
    n, t_len = 60, 80
    syms = [f"S{i:03d}" for i in range(n)]
    mkt = rng.normal(0.0, 0.01, size=(t_len, 1))
    r = 0.9 * mkt + rng.normal(0.0, 0.008, size=(t_len, n))
    # Strong synchronized decline in first 12 stocks
    r[:, :12] += rng.normal(-0.015, 0.025, size=(t_len, 1))
    p = MarketReturnPanel([f"T{t:03d}" for t in range(t_len)], syms, r, np.ones_like(r, bool))
    cfg = DiscoveryConfig(lookback=60, corr_threshold=0.45, min_cluster_size=5)
    res = discover_clusters_pit(p, "T079", cfg, return_matrices=True)
    lead = classify_cluster_leadership(
        res.clusters, res.symbols, r[-60:, [syms.index(s) for s in res.symbols]], res.market_ret
    )
    assert all(x["leadership_label"] != "POSITIVE_LEADERSHIP" for x in lead.values())

    # Subset-only detection must show high overlap_coefficient but LOW Jaccard/recall
    true_grp = frozenset(syms[:12])
    subset_only = {0: frozenset(syms[:3])}
    rec = evaluate_group_recovery(subset_only, true_grp)
    assert rec["overlap_coefficient"] == 1.0
    assert rec["jaccard"] == 0.25
    assert rec["recall"] == 0.25


# ---------------------------------------------------------------------------
# 3. Artifact Schema & Completeness Validation (run after benchmarks)
# ---------------------------------------------------------------------------


def test_exp003b3_all_artifacts_and_invariants() -> None:
    required_csv_json = [
        "seed_config.json",
        "synthetic_multiseed_results.csv",
        "synthetic_heldout_results.csv",
        "multiseed_summary.json",
        "detection_delay_comparison.csv",
        "false_positive_comparison.csv",
        "detection_delay_calibration.json",
        "performance_benchmark_results.json",
        "c1_terminal_window_impact.csv",
        "terminal_audit_diagnostics.json",
    ]
    for fn in required_csv_json:
        assert (EXP_DIR / fn).exists(), f"Missing artifact: {fn}"

    df_dev = pd.read_csv(EXP_DIR / "synthetic_multiseed_results.csv")
    df_ho = pd.read_csv(EXP_DIR / "synthetic_heldout_results.csv")
    assert set(df_dev["seed"].unique()) == set(range(50))
    assert set(df_ho["seed"].unique()) == set(range(1000, 1100))
    # All 4 deterministic software invariants must be 100% PASS on every single seed & scenario
    for df in (df_dev, df_ho):
        assert (df["future_mutation_invariant"] == "PASS").all()
        assert (df["permutation_invariant"] == "PASS").all()
        assert (df["psd_valid"] == "PASS").all()
        assert (df["eligibility_valid"] == "PASS").all()
        # Decline scenario: 100% non-positive leadership on SEVERE (-0.015/d)
        sev = df.loc[
            (df["case_id"] == "SCEN_E_SYNCHRONIZED_DECLINE") & (df["strength"] == "DECLINE_SEVERE")
        ]
        assert (sev["decline_not_positive_leadership"] == "PASS").all()
        # Moderate (-0.008/d, sigma=0.022): occasional realized 20d counter-trend bounce allowed
        mod = df.loc[
            (df["case_id"] == "SCEN_E_SYNCHRONIZED_DECLINE")
            & (df["strength"] == "DECLINE_MODERATE")
        ]
        assert (mod["decline_not_positive_leadership"] == "PASS").mean() >= 0.95

    df_delay = pd.read_csv(EXP_DIR / "detection_delay_comparison.csv")
    assert len(set(df_delay["estimator"])) == 7
    assert {"DEV_0_49", "HELDOUT_1000_1099"}.issubset(set(df_delay["split"]))
    assert {"BUDGET_1PCT", "BUDGET_5PCT", "COMMON_045"}.issubset(set(df_delay["budget"]))

    perf = json.loads((EXP_DIR / "performance_benchmark_results.json").read_text(encoding="utf-8"))
    assert len(perf["results"]) == 15  # 3 sizes x 5 regimes
    assert perf["environment"]["omp_num_threads"] == "1"

    term = pd.read_csv(EXP_DIR / "c1_terminal_window_impact.csv", dtype={"symbol": str})
    assert len(term) == 54
    assert int((term["c1_group"] == "STAGE_B_EXISTING").sum()) == 20
    assert int((term["c1_group"] == "C1_INCREMENTAL").sum()) == 34
    assert (term["last_trading_date"] <= "2025-12-31").all()

    # Check 3B.2 manifest stayed intact & dry-run
    m = json.loads((EXP_3B2_DIR / "c1_incremental_manifest.json").read_text(encoding="utf-8"))
    assert m["mode"] == "DRY_RUN_PLANNING_ONLY_NO_DOWNLOAD"
    assert m["dynamic_reconciliation"]["total_additional_unique_securities"] == 827
