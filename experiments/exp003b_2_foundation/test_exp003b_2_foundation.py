"""Isolated verification suite for EXP003B.2 deliverables & prototypes."""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest

from experiments.exp003b_2_foundation.part_b_theme_database import (
    INITIAL_9_THEMES,
    ProspectiveThemeDatabase,
    ThemeDatabaseError,
)
from experiments.exp003b_2_foundation.part_c_d_e_dynamic_clustering import (
    adjusted_rand_index,
    hungarian_max_weight_assignment,
    normalized_mutual_info,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
EXP_DIR = Path(__file__).resolve().parent
DATA_DIR = REPO_ROOT / "data/exp003b_2_foundation"
TAIPEI_TZ = ZoneInfo("Asia/Taipei")


# ---------------------------------------------------------------------------
# Part A — Official Probe & Source Inventory
# ---------------------------------------------------------------------------


def test_part_a_budget_and_inventory_schema() -> None:
    mpath = DATA_DIR / "manifest/official_probe_manifest.jsonl"
    assert mpath.exists()
    rows = [
        json.loads(line) for line in mpath.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    assert len(rows) <= 40
    # Zero MOPS t21sc03 & zero FinMind requests allowed in Part A
    for r in rows:
        assert "mopsov.twse.com.tw" not in r["source_url"]
        assert "finmind" not in r["source_url"].lower()

    inv_path = EXP_DIR / "official_industry_source_inventory.csv"
    assert inv_path.exists()
    inv = pd.read_csv(inv_path)
    required_cols = {
        "source_id",
        "market",
        "document_name",
        "source_url",
        "publication_date",
        "effective_date",
        "coverage_start",
        "coverage_end",
        "document_type",
        "revision_availability",
        "verification_status",
        "license_notes",
    }
    assert required_cols.issubset(inv.columns)
    assert len(inv) >= 15
    mops_row = inv.loc[inv["source_id"] == "mops_t21sc03_html"]
    assert len(mops_row) == 1
    assert "NO_GO" in mops_row["verification_status"].iloc[0]


# ---------------------------------------------------------------------------
# Part B — Prospective L3 Theme Database (All 9+ Methods & Edge Cases)
# ---------------------------------------------------------------------------


def test_part_b_registry_and_initial_empty_snapshot() -> None:
    reg = pd.read_csv(EXP_DIR / "theme_registry.csv")
    assert len(reg) == 9
    expected_codes = {t["theme_code"] for t in INITIAL_9_THEMES}
    assert set(reg["theme_code"]) == expected_codes

    snap_dir = DATA_DIR / "theme_db/snapshots/SNAP_INIT_V1"
    val = ProspectiveThemeDatabase.validate_snapshot(snap_dir)
    assert val["valid"] is True
    assert val["theme_count"] == 9
    assert val["evidence_count"] == 0
    assert val["membership_revision_count"] == 0


def test_part_b_full_api_and_edge_cases(tmp_path: Path) -> None:
    db = ProspectiveThemeDatabase(db_dir=tmp_path / "theme_db")
    t0 = datetime(2027, 1, 4, 9, 0, 0, tzinfo=TAIPEI_TZ)

    # register_theme & revise_theme_criteria
    db.register_theme(
        theme_id="L3_AI_SERVER",
        theme_code="AI_SERVER",
        name_zh="AI 伺服器",
        name_en="AI Server",
        created_at=t0,
        inclusion_criteria="Verified AI server revenue",
        exclusion_criteria="Rumors",
        evidence_requirements="Filing",
        confidence_threshold=0.70,
        review_frequency="QUARTERLY",
        expiration_policy="180d",
    )
    db.register_theme(
        theme_id="L3_THERMAL_MANAGEMENT",
        theme_code="THERMAL_MANAGEMENT",
        name_zh="散熱",
        name_en="Thermal Management",
        created_at=t0,
        inclusion_criteria="Verified liquid cooling revenue",
        exclusion_criteria="Rumors",
        evidence_requirements="Filing",
        confidence_threshold=0.70,
        review_frequency="QUARTERLY",
        expiration_policy="270d",
    )
    db.revise_theme_criteria(
        theme_id="L3_AI_SERVER",
        criteria_version=2,
        effective_from=date(2027, 4, 1),
        available_at=datetime(2027, 3, 31, 18, 0, 0, tzinfo=TAIPEI_TZ),
        inclusion_criteria=">= 5% disclosed AI server revenue",
        exclusion_criteria="Rumors",
        evidence_requirements="Primary filing only",
        confidence_threshold=0.75,
        review_frequency="QUARTERLY",
        expiration_policy="180d",
    )

    # Register valid evidence & expiring evidence
    db.register_evidence(
        evidence_id="EV_FILING_01",
        evidence_type="MOPS_FILING",
        source_url="https://mops.twse.com.tw/example/1",
        published_at=datetime(2027, 1, 10, 17, 0, 0, tzinfo=TAIPEI_TZ),
        captured_at=datetime(2027, 1, 10, 18, 0, 0, tzinfo=TAIPEI_TZ),
        expires_at=datetime(2027, 7, 10, 23, 59, 59, tzinfo=TAIPEI_TZ),
        excerpt_hash="abc123",
        license_class="PUBLIC_FILING",
        is_primary_filing=True,
    )
    db.register_evidence(
        evidence_id="EV_PR_02",
        evidence_type="COMPANY_PRESS_RELEASE",
        source_url="https://example.com/pr/2",
        captured_at=datetime(2027, 1, 12, 12, 0, 0, tzinfo=TAIPEI_TZ),
        excerpt_hash="def456",
        license_class="PUBLIC_OFFICIAL",
        is_primary_filing=False,
    )

    # Forbidden: restricted source, empty evidence, orphan evidence, historical backfill
    with pytest.raises(ThemeDatabaseError, match="Restricted"):
        db.register_evidence(
            evidence_id="EV_BAD",
            evidence_type="FINANCIAL_MEDIA",
            source_url="https://restricted.example",
            captured_at=t0,
            excerpt_hash="000",
            license_class="RESTRICTED_DO_NOT_SCRAPE",
        )
    with pytest.raises(ThemeDatabaseError, match="non-empty"):
        db.add_membership(
            theme_id="L3_AI_SERVER",
            symbol="SYN1",
            issuer_id="ISS_SYN1",
            effective_from=date(2027, 1, 10),
            available_at=datetime(2027, 1, 10, 18, 0, 0, tzinfo=TAIPEI_TZ),
            evidence_ids=[],
            confidence=0.9,
            source="test",
        )
    with pytest.raises(ThemeDatabaseError, match="Unknown evidence_ids"):
        db.add_membership(
            theme_id="L3_AI_SERVER",
            symbol="SYN1",
            issuer_id="ISS_SYN1",
            effective_from=date(2027, 1, 10),
            available_at=datetime(2027, 1, 10, 18, 0, 0, tzinfo=TAIPEI_TZ),
            evidence_ids=["NO_SUCH_EV"],
            confidence=0.9,
            source="test",
        )
    with pytest.raises(ThemeDatabaseError, match="backfilling"):
        db.add_membership(
            theme_id="L3_AI_SERVER",
            symbol="SYN1",
            issuer_id="ISS_SYN1",
            effective_from=date(2026, 1, 1),
            available_at=datetime(2027, 1, 10, 18, 0, 0, tzinfo=TAIPEI_TZ),
            evidence_ids=["EV_FILING_01"],
            confidence=0.9,
            source="test",
        )

    # One-to-many membership (SYN1 in both AI_SERVER and THERMAL_MANAGEMENT)
    db.add_membership(
        theme_id="L3_AI_SERVER",
        symbol="SYN1",
        issuer_id="ISS_SYN1",
        effective_from=date(2027, 1, 10),
        available_at=datetime(2027, 1, 10, 18, 0, 0, tzinfo=TAIPEI_TZ),
        evidence_ids=["EV_FILING_01"],
        confidence=0.9,
        source="mops_filing",
    )
    db.add_membership(
        theme_id="L3_THERMAL_MANAGEMENT",
        symbol="SYN1",
        issuer_id="ISS_SYN1",
        effective_from=date(2027, 1, 10),
        available_at=datetime(2027, 1, 10, 18, 0, 0, tzinfo=TAIPEI_TZ),
        evidence_ids=["EV_PR_02"],
        confidence=0.8,
        source="official_pr",
    )

    # Unknown availability record (must stay invisible)
    db.add_membership(
        theme_id="L3_AI_SERVER",
        symbol="SYN_UNK",
        issuer_id="ISS_UNK",
        effective_from=date(2027, 1, 10),
        available_at=None,
        evidence_ids=["EV_PR_02"],
        confidence=0.8,
        source="unknown_pub",
    )

    # Late info & conflicting source record
    db.add_membership(
        theme_id="L3_AI_SERVER",
        symbol="SYN_CONF",
        issuer_id="ISS_CONF",
        effective_from=date(2027, 1, 10),
        available_at=datetime(2027, 2, 1, 18, 0, 0, tzinfo=TAIPEI_TZ),
        evidence_ids=["EV_PR_02"],
        confidence=0.8,
        source="conflicting_source",
        conflict_flag=True,
    )

    # Query on 2027-01-15: SYN1 in 2 themes; SYN_UNK invisible; SYN_CONF not yet available
    t_jan15 = datetime(2027, 1, 15, 18, 0, 0, tzinfo=TAIPEI_TZ)
    assert set(db.get_symbol_themes("SYN1", t_jan15)["theme_id"]) == {
        "L3_AI_SERVER",
        "L3_THERMAL_MANAGEMENT",
    }
    assert db.get_theme_members("L3_AI_SERVER", t_jan15)["symbol"].tolist() == ["SYN1"]
    assert len(db.get_membership_history(symbol="SYN_UNK")) == 0
    assert len(db.get_membership_history(symbol="SYN_UNK", include_unknown_availability=True)) == 1

    # Conflicting source excluded by default, visible with allow_conflicted=True
    t_feb05 = datetime(2027, 2, 5, 18, 0, 0, tzinfo=TAIPEI_TZ)
    assert "SYN_CONF" not in db.get_theme_members("L3_AI_SERVER", t_feb05)["symbol"].tolist()
    assert (
        "SYN_CONF"
        in db.get_theme_members("L3_AI_SERVER", t_feb05, allow_conflicted=True)["symbol"].tolist()
    )

    # Evidence expiration: after 2027-07-10, EV_FILING_01 expires -> SYN1 dropped from AI_SERVER
    t_aug01 = datetime(2027, 8, 1, 18, 0, 0, tzinfo=TAIPEI_TZ)
    assert "SYN1" not in db.get_theme_members("L3_AI_SERVER", t_aug01)["symbol"].tolist()
    assert (
        "SYN1"
        in db.get_theme_members("L3_AI_SERVER", t_aug01, include_expired_evidence=True)[
            "symbol"
        ].tolist()
    )

    # Revoke SYN1 from THERMAL_MANAGEMENT
    db.revise_membership(
        theme_id="L3_THERMAL_MANAGEMENT",
        symbol="SYN1",
        issuer_id="ISS_SYN1",
        effective_from=date(2027, 1, 10),
        available_at=datetime(2027, 3, 1, 18, 0, 0, tzinfo=TAIPEI_TZ),
        evidence_ids=["EV_PR_02"],
        source="revocation_notice",
        event_type="REVOKE",
        notes="Revoked after audit",
    )
    assert db.get_theme_members("L3_THERMAL_MANAGEMENT", t_feb05)["symbol"].tolist() == ["SYN1"]
    assert db.get_theme_members(
        "L3_THERMAL_MANAGEMENT", datetime(2027, 3, 2, 18, 0, 0, tzinfo=TAIPEI_TZ)
    ).empty

    # Remove membership (closes interval)
    db.add_membership(
        theme_id="L3_THERMAL_MANAGEMENT",
        symbol="SYN2",
        issuer_id="ISS_SYN2",
        effective_from=date(2027, 2, 1),
        available_at=datetime(2027, 2, 1, 18, 0, 0, tzinfo=TAIPEI_TZ),
        evidence_ids=["EV_PR_02"],
        confidence=0.85,
        source="official_pr",
    )
    db.remove_membership(
        theme_id="L3_THERMAL_MANAGEMENT",
        symbol="SYN2",
        issuer_id="ISS_SYN2",
        effective_from=date(2027, 2, 1),
        effective_to=date(2027, 4, 1),
        available_at=datetime(2027, 3, 20, 18, 0, 0, tzinfo=TAIPEI_TZ),
        evidence_ids=["EV_PR_02"],
        source="official_pr",
        reason="Product discontinued",
    )
    assert db.get_theme_members(
        "L3_THERMAL_MANAGEMENT", datetime(2027, 3, 25, 18, 0, 0, tzinfo=TAIPEI_TZ)
    )["symbol"].tolist() == ["SYN2"]
    assert db.get_theme_members(
        "L3_THERMAL_MANAGEMENT", datetime(2027, 4, 1, 9, 0, 0, tzinfo=TAIPEI_TZ)
    ).empty

    # Export snapshot & detect tampering
    snap_dir = tmp_path / "snap_v1"
    db.export_snapshot("SNAP_TEST_V1", snap_dir, t_feb05)
    v = ProspectiveThemeDatabase.validate_snapshot(snap_dir)
    assert v["valid"] is True
    # Tamper with file -> SHA-256 mismatch must raise
    ev_fp = snap_dir / "theme_evidence_registry.parquet"
    ev_fp.write_bytes(ev_fp.read_bytes() + b"tamper")
    with pytest.raises(ThemeDatabaseError, match="SHA-256 mismatch"):
        ProspectiveThemeDatabase.validate_snapshot(snap_dir)


# ---------------------------------------------------------------------------
# Parts C, D, E — Synthetic Clustering, Hungarian, ARI/NMI, Scale
# ---------------------------------------------------------------------------


def test_part_c_d_e_synthetic_results_and_math() -> None:
    # Sanity test exact ARI / NMI / Hungarian
    assert np.isclose(adjusted_rand_index([0, 0, 1, 1], [1, 1, 0, 0]), 1.0)
    assert np.isclose(normalized_mutual_info([0, 0, 1, 1], [1, 1, 0, 0]), 1.0)
    sim = np.array([[0.9, 0.1], [0.2, 0.8]])
    assert sorted(hungarian_max_weight_assignment(sim)) == [(0, 0), (1, 1)]

    df = pd.read_csv(EXP_DIR / "cluster_synthetic_results.csv")
    assert len(df) == 8
    assert bool(df["passed"].all())
    assert (df["future_mutation_invariant"] == "PASS").all()
    assert (df["permutation_invariant"] == "PASS").all()

    diag = json.loads(
        (EXP_DIR / "cluster_performance_diagnostics.json").read_text(encoding="utf-8")
    )
    bench_ns = [r["n_stocks"] for r in diag["scale_benchmark"]]
    assert bench_ns == [200, 1000, 1800]
    assert all(r["wall_time_s"] < 10.0 for r in diag["scale_benchmark"])


# ---------------------------------------------------------------------------
# Part G — Dynamic C1 Incremental Manifest & Terminal Inventory
# ---------------------------------------------------------------------------


def test_part_g_c1_manifest_and_inventory() -> None:
    m = json.loads((EXP_DIR / "c1_incremental_manifest.json").read_text(encoding="utf-8"))
    dr = m["dynamic_reconciliation"]
    assert dr["c1_union_symbols"] == 1785
    assert dr["incremental_ordinary_symbols"] == 824
    assert dr["additional_settlement_dependency_count"] == 3
    assert set(dr["additional_settlement_dependency_symbols"]) == {"2883B", "3716", "3717"}
    assert dr["total_additional_unique_securities"] == 827
    assert dr["estimated_additional_finmind_requests"] == 1654
    assert len(m["requests"]) == 1654

    inv = pd.read_csv(EXP_DIR / "c1_terminal_dependency_inventory.csv", dtype={"symbol": str})
    assert len(inv) == 54
    assert int(inv["in_exp002a4b_evidence"].sum()) == 20
    assert int((~inv["in_exp002a4b_evidence"]).sum()) == 34
    assert int(((~inv["in_exp002a4b_evidence"]) & inv["crossed_c1_holding_month"]).sum()) == 10


# ---------------------------------------------------------------------------
# Part H — Deliverables & Final Readiness Verdicts
# ---------------------------------------------------------------------------


def test_part_h_all_deliverables_and_verdicts() -> None:
    required = [
        "EXP003B_2_HISTORICAL_SOURCE_AUDIT.md",
        "EXP003B_2_THEME_DATABASE.md",
        "EXP003B_2_DYNAMIC_CLUSTER_SPEC.md",
        "EXP003B_2_CLUSTER_TRACKING_SPEC.md",
        "EXP003B_2_SYNTHETIC_VALIDATION.md",
        "EXP003B_2_PERFORMANCE.md",
        "EXP003B_2_C1_ACQUISITION_PLAN.md",
        "official_industry_source_inventory.csv",
        "theme_registry.csv",
        "cluster_synthetic_results.csv",
        "c1_incremental_manifest.json",
        "c1_terminal_dependency_inventory.csv",
        "README.md",
    ]
    for fn in required:
        p = EXP_DIR / fn
        assert p.exists(), f"Missing deliverable: {fn}"
        assert p.stat().st_size > 400, f"Deliverable too small: {fn}"

    plan = (EXP_DIR / "EXP003B_2_C1_ACQUISITION_PLAN.md").read_text(encoding="utf-8")
    for token in [
        "L1 historical reconstruction readiness",
        "L3 prospective collection readiness",
        "Dynamic cluster implementation readiness",
        "C1 incremental acquisition readiness",
        "Early detection research readiness",
        "GO",
        "CONDITIONAL GO",
    ]:
        assert token in plan
