"""Independent PIT regression tests & deliverable integrity checks (EXP003B.1).

Covers all 12 mandatory PIT regression scenarios:
1. Future industry mutation
2. Future classification revisions (incl. superseding downgrade to UNKNOWN)
3. Unknown publication timestamp (never defaulted; MOPS month-end rejected)
4. Classification effective before announcement (retroactive effective_from)
5. Delisting (masked before announcement, excluded on/after effective_to)
6. Relisting (gap empty, relisted span active after relisting available_at)
7. Board transfer (6446 TPEx -> TWSE continuous issuer_id)
8. Ticker reuse (2432 predecessor vs successor isolated by issuer_id)
9. Duplicate memberships (raises ClassificationIntegrityError)
10. Overlapping validity intervals (L1 primary raises; L2/L3 multi-theme allowed)
11. 2023 classification structural break (2023-07-02 vs 2023-07-03)
12. Missing source document / RETROSPECTIVELY_REVISED / UNKNOWN exclusion

Plus live pilot manifest/SHA-256/quarantine audit, dynamic C1 vs Stage B 963 diff,
and all 11 required deliverables & 5 readiness verdict checks.
"""

from __future__ import annotations

import gzip
import hashlib
import json
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from experiments.exp003b_classification_pilot.pit_classification import (
    ClassificationIntegrityError,
    PITClassificationStore,
    default_taipei_ts,
    make_revision_record,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
EXP_DIR = Path(__file__).resolve().parent
PILOT_DATA_DIR = REPO_ROOT / "data/exp003b_1_pilot"
MANIFEST_PATH = PILOT_DATA_DIR / "manifest/pilot_fetch_manifest.jsonl"
PARQUET_PATH = PILOT_DATA_DIR / "processed/industry_membership_revisions.parquet"
STAGE_B_MANIFEST_PATH = REPO_ROOT / "data/exp002a_stage_b/manifest/stage_b_request_manifest.json"


# ---------------------------------------------------------------------------
# 1. Future industry mutation
# ---------------------------------------------------------------------------


def test_01_future_industry_mutation_invariance() -> None:
    base_rows = [
        make_revision_record(
            symbol="2340",
            issuer_id="TW_ISS_2340",
            market="TWSE",
            group_id="L1_TW_OPTO",
            group_name="光電業",
            group_type="L1_OFFICIAL_INDUSTRY",
            effective_from=date(2017, 1, 1),
            effective_to=None,
            available_at=default_taipei_ts(2017, 1, 1, 9, 0, 0),
            source="twse_official_notice",
            source_document_id="twse_init_2017",
        )
    ]
    mutated_rows = [
        *base_rows,
        make_revision_record(
            symbol="2340",
            issuer_id="TW_ISS_2340",
            market="TWSE",
            group_id="L1_TW_OPTO",
            group_name="光電業",
            group_type="L1_OFFICIAL_INDUSTRY",
            effective_from=date(2017, 1, 1),
            effective_to=date(2022, 6, 1),
            available_at=default_taipei_ts(2022, 5, 16, 18, 0, 0),
            announcement_at=default_taipei_ts(2022, 5, 16, 17, 0, 0),
            source="twse_official_notice",
            source_document_id="twse_adj_2022",
            revision=2,
        ),
        make_revision_record(
            symbol="2340",
            issuer_id="TW_ISS_2340",
            market="TWSE",
            group_id="L1_TW_SEMI",
            group_name="半導體業",
            group_type="L1_OFFICIAL_INDUSTRY",
            effective_from=date(2022, 6, 1),
            effective_to=None,
            available_at=default_taipei_ts(2022, 5, 16, 18, 0, 0),
            announcement_at=default_taipei_ts(2022, 5, 16, 17, 0, 0),
            source="twse_official_notice",
            source_document_id="twse_adj_2022",
            revision=1,
        ),
    ]
    s_base = PITClassificationStore(pd.DataFrame(base_rows))
    s_mut = PITClassificationStore(pd.DataFrame(mutated_rows))

    # Historical query before 2022-05-16 must be identical
    as_of_hist = default_taipei_ts(2021, 12, 30, 18, 0, 0)
    m_base = s_base.get_membership("2340", as_of_hist)
    m_mut = s_mut.get_membership("2340", as_of_hist)
    assert m_base["group_id"].tolist() == ["L1_TW_OPTO"]
    assert m_mut["group_id"].tolist() == ["L1_TW_OPTO"]
    assert m_base.equals(m_mut)

    # Announced (2022-05-20) but not yet effective (2022-06-01) -> still L1_TW_OPTO
    assert s_mut.get_membership("2340", default_taipei_ts(2022, 5, 20, 18, 0, 0))[
        "group_id"
    ].tolist() == ["L1_TW_OPTO"]
    # Effective date onward -> switches to L1_TW_SEMI
    assert s_mut.get_membership("2340", default_taipei_ts(2022, 6, 1, 9, 0, 0))[
        "group_id"
    ].tolist() == ["L1_TW_SEMI"]


# ---------------------------------------------------------------------------
# 2. Future classification revisions (incl. superseding downgrade)
# ---------------------------------------------------------------------------


def test_02_future_classification_revisions_and_superseding_downgrade() -> None:
    rows = [
        make_revision_record(
            symbol="9991",
            issuer_id="TW_ISS_9991",
            market="TWSE",
            group_id="L1_TW_A",
            group_name="產業A",
            group_type="L1_OFFICIAL_INDUSTRY",
            effective_from=date(2020, 1, 1),
            effective_to=None,
            available_at=default_taipei_ts(2020, 1, 10, 18, 0, 0),
            source="manual_verified",
            source_document_id="doc_r1",
            revision=1,
            confidence=0.9,
            verification_status="VERIFIED_HISTORICAL",
        ),
        # Revision 2 narrows interval and downgrades status to UNKNOWN (should supersede rev 1)
        make_revision_record(
            symbol="9991",
            issuer_id="TW_ISS_9991",
            market="TWSE",
            group_id="L1_TW_A",
            group_name="產業A",
            group_type="L1_OFFICIAL_INDUSTRY",
            effective_from=date(2020, 1, 1),
            effective_to=date(2021, 1, 1),
            available_at=default_taipei_ts(2021, 6, 1, 18, 0, 0),
            source="manual_verified",
            source_document_id="doc_r2",
            revision=2,
            confidence=0.2,
            verification_status="UNKNOWN",
        ),
    ]
    store = PITClassificationStore(pd.DataFrame(rows))
    assert store.get_membership("9991", default_taipei_ts(2021, 5, 31, 18, 0, 0))[
        "group_id"
    ].tolist() == ["L1_TW_A"]
    # Once rev 2 is available, rev 1 must NOT be resurrected
    assert store.get_membership("9991", default_taipei_ts(2021, 6, 2, 18, 0, 0)).empty


# ---------------------------------------------------------------------------
# 3. Unknown publication timestamp & anti-month-end rule
# ---------------------------------------------------------------------------


def test_03_unknown_publication_timestamp_and_naive_and_month_end_guards() -> None:
    rows = [
        make_revision_record(
            symbol="9992",
            issuer_id="TW_ISS_9992",
            market="TPEX",
            group_id="L1_TW_SEMI",
            group_name="半導體業",
            group_type="L1_OFFICIAL_INDUSTRY",
            effective_from=date(2020, 1, 1),
            effective_to=None,
            available_at=None,
            source="manual_unverified",
            source_document_id="doc_unknown_pub",
            verification_status="VERIFIED_HISTORICAL",
        )
    ]
    store = PITClassificationStore(pd.DataFrame(rows))
    assert store.get_membership("9992", default_taipei_ts(2025, 12, 31, 23, 59, 59)).empty
    assert store.get_group_members("L1_TW_SEMI", default_taipei_ts(2025, 12, 31, 23, 59, 59)).empty
    # Hidden from default history, visible only when explicitly requested
    assert store.get_classification_history("9992").empty
    assert len(store.get_classification_history("9992", include_unknown_availability=True)) == 1

    # Naive timestamp rejected
    with pytest.raises(ValueError, match="timezone offset"):
        make_bad = make_revision_record(
            symbol="9992",
            issuer_id="TW_ISS_9992",
            market="TPEX",
            group_id="L1_TW_SEMI",
            group_name="半導體業",
            group_type="L1_OFFICIAL_INDUSTRY",
            effective_from=date(2020, 1, 1),
            effective_to=None,
            available_at="2020-01-31 18:00:00",
            source="manual_unverified",
            source_document_id="doc_naive",
        )
        PITClassificationStore(pd.DataFrame([make_bad]))

    # MOPS t21sc03 month-end available_at strictly forbidden
    with pytest.raises(ClassificationIntegrityError, match="month-end"):
        bad_mops = make_revision_record(
            symbol="2330",
            issuer_id="TW_ISS_2330",
            market="TWSE",
            group_id="L1_TW_SEMI",
            group_name="半導體業",
            group_type="L1_OFFICIAL_INDUSTRY",
            effective_from=date(2019, 1, 1),
            effective_to=date(2019, 2, 1),
            available_at=default_taipei_ts(2019, 1, 31, 23, 59, 59),
            source="mops_t21sc03",
            source_document_id="mops_t21sc03_sii_2019-01_0",
        )
        PITClassificationStore(pd.DataFrame([bad_mops]))


# ---------------------------------------------------------------------------
# 4. Classification effective before announcement (retroactive)
# ---------------------------------------------------------------------------


def test_04_effective_before_announcement_is_pit_safe() -> None:
    rows = [
        make_revision_record(
            symbol="9993",
            issuer_id="TW_ISS_9993",
            market="TWSE",
            group_id="L1_TW_NEW",
            group_name="新產業",
            group_type="L1_OFFICIAL_INDUSTRY",
            effective_from=date(2021, 1, 1),  # retroactive effective date
            effective_to=None,
            announcement_at=default_taipei_ts(2021, 3, 15, 17, 0, 0),
            available_at=default_taipei_ts(2021, 3, 15, 23, 59, 59),
            source="twse_official_notice",
            source_document_id="doc_retro",
        )
    ]
    store = PITClassificationStore(pd.DataFrame(rows))
    assert store.get_membership("9993", default_taipei_ts(2021, 2, 1, 18, 0, 0)).empty
    assert store.get_membership("9993", default_taipei_ts(2021, 3, 15, 23, 59, 58)).empty
    assert store.get_membership("9993", default_taipei_ts(2021, 3, 15, 23, 59, 59))[
        "group_id"
    ].tolist() == ["L1_TW_NEW"]


# ---------------------------------------------------------------------------
# 5. Delisting & 6. Relisting
# ---------------------------------------------------------------------------


def test_05_delisting_masked_before_announcement() -> None:
    rows = [
        make_revision_record(
            symbol="2888",
            issuer_id="TW_ISS_2888",
            market="TWSE",
            group_id="L1_TW_FIN",
            group_name="金融保險業",
            group_type="L1_OFFICIAL_INDUSTRY",
            effective_from=date(2017, 1, 1),
            effective_to=None,
            available_at=default_taipei_ts(2017, 1, 1, 9, 0, 0),
            source="twse_official_notice",
            source_document_id="init_2888",
            revision=1,
        ),
        make_revision_record(
            symbol="2888",
            issuer_id="TW_ISS_2888",
            market="TWSE",
            group_id="L1_TW_FIN",
            group_name="金融保險業",
            group_type="L1_OFFICIAL_INDUSTRY",
            effective_from=date(2017, 1, 1),
            effective_to=date(2025, 7, 24),
            announcement_at=default_taipei_ts(2025, 6, 27, 18, 0, 0),
            available_at=default_taipei_ts(2025, 6, 27, 23, 59, 59),
            source="twse_official_notice",
            source_document_id="delist_2888",
            revision=2,
        ),
    ]
    store = PITClassificationStore(pd.DataFrame(rows))
    assert not store.get_membership("2888", default_taipei_ts(2025, 6, 26, 18, 0, 0)).empty
    assert not store.get_membership("2888", default_taipei_ts(2025, 7, 23, 18, 0, 0)).empty
    assert store.get_membership("2888", default_taipei_ts(2025, 7, 24, 9, 0, 0)).empty


def test_06_relisting_gap_is_empty() -> None:
    rows = [
        make_revision_record(
            symbol="8888",
            issuer_id="TW_ISS_8888",
            market="TPEX",
            group_id="L1_TW_BIO",
            group_name="生技醫療業",
            group_type="L1_OFFICIAL_INDUSTRY",
            effective_from=date(2018, 1, 1),
            effective_to=date(2020, 6, 1),
            available_at=default_taipei_ts(2018, 1, 1, 9, 0, 0),
            source="tpex_official_notice",
            source_document_id="leg1",
        ),
        make_revision_record(
            symbol="8888",
            issuer_id="TW_ISS_8888",
            market="TWSE",
            group_id="L1_TW_BIO",
            group_name="生技醫療業",
            group_type="L1_OFFICIAL_INDUSTRY",
            effective_from=date(2022, 3, 1),
            effective_to=None,
            available_at=default_taipei_ts(2022, 2, 15, 18, 0, 0),
            source="twse_official_notice",
            source_document_id="leg2",
        ),
    ]
    store = PITClassificationStore(pd.DataFrame(rows))
    assert not store.get_membership("8888", default_taipei_ts(2020, 5, 31, 18, 0, 0)).empty
    assert store.get_membership("8888", default_taipei_ts(2021, 6, 1, 18, 0, 0)).empty
    m_re = store.get_membership("8888", default_taipei_ts(2022, 3, 1, 9, 0, 0))
    assert m_re["market"].tolist() == ["TWSE"]
    assert m_re["issuer_id"].tolist() == ["TW_ISS_8888"]


# ---------------------------------------------------------------------------
# 7. Board transfer & 8. Ticker reuse
# ---------------------------------------------------------------------------


def test_07_board_transfer_preserves_issuer_continuity() -> None:
    rows = [
        make_revision_record(
            symbol="6446",
            issuer_id="TW_ISS_6446_PHARMA",
            market="TPEX",
            group_id="L1_TW_BIO",
            group_name="生技醫療業",
            group_type="L1_OFFICIAL_INDUSTRY",
            effective_from=date(2016, 10, 25),
            effective_to=date(2024, 1, 25),
            available_at=default_taipei_ts(2016, 10, 25, 9, 0, 0),
            source="tpex_official_notice",
            source_document_id="6446_tpex",
        ),
        make_revision_record(
            symbol="6446",
            issuer_id="TW_ISS_6446_PHARMA",
            market="TWSE",
            group_id="L1_TW_BIO",
            group_name="生技醫療業",
            group_type="L1_OFFICIAL_INDUSTRY",
            effective_from=date(2024, 1, 25),
            effective_to=None,
            available_at=default_taipei_ts(2024, 1, 10, 18, 0, 0),
            source="twse_official_notice",
            source_document_id="6446_twse",
        ),
    ]
    store = PITClassificationStore(pd.DataFrame(rows))
    pre = store.get_membership("6446", default_taipei_ts(2023, 6, 30, 18, 0, 0))
    post = store.get_membership("6446", default_taipei_ts(2024, 2, 1, 18, 0, 0))
    assert pre["market"].tolist() == ["TPEX"]
    assert post["market"].tolist() == ["TWSE"]
    assert pre["issuer_id"].tolist() == post["issuer_id"].tolist() == ["TW_ISS_6446_PHARMA"]
    assert pre["group_id"].tolist() == post["group_id"].tolist() == ["L1_TW_BIO"]


def test_08_ticker_reuse_isolated_by_issuer_id() -> None:
    rows = [
        make_revision_record(
            symbol="2432",
            issuer_id="TW_ISS_2432_ETEN",
            market="TWSE",
            group_id="L1_TW_TELECOM",
            group_name="通信網路業",
            group_type="L1_OFFICIAL_INDUSTRY",
            effective_from=date(2002, 8, 26),
            effective_to=date(2008, 9, 1),
            available_at=default_taipei_ts(2002, 8, 26, 9, 0, 0),
            source="twse_suspendListing",
            source_document_id="eten_2008",
        ),
        make_revision_record(
            symbol="2432",
            issuer_id="TW_ISS_2432_ACER_GADGET",
            market="TWSE",
            group_id="L1_TW_PC",
            group_name="電腦及週邊設備業",
            group_type="L1_OFFICIAL_INDUSTRY",
            effective_from=date(2023, 5, 31),
            effective_to=None,
            available_at=default_taipei_ts(2023, 5, 31, 9, 0, 0),
            source="twse_official_notice",
            source_document_id="acer_gadget_2023",
        ),
    ]
    store = PITClassificationStore(pd.DataFrame(rows))
    old = store.get_membership("2432", default_taipei_ts(2007, 6, 1, 18, 0, 0))
    gap = store.get_membership("2432", default_taipei_ts(2019, 1, 15, 18, 0, 0))
    new = store.get_membership("2432", default_taipei_ts(2023, 6, 15, 18, 0, 0))
    assert old["issuer_id"].tolist() == ["TW_ISS_2432_ETEN"]
    assert gap.empty
    assert new["issuer_id"].tolist() == ["TW_ISS_2432_ACER_GADGET"]


# ---------------------------------------------------------------------------
# 9. Duplicate memberships & 10. Overlapping validity intervals
# ---------------------------------------------------------------------------


def test_09_duplicate_memberships_raise() -> None:
    rec = make_revision_record(
        symbol="2330",
        issuer_id="TW_ISS_2330",
        market="TWSE",
        group_id="L1_TW_SEMI",
        group_name="半導體業",
        group_type="L1_OFFICIAL_INDUSTRY",
        effective_from=date(2017, 1, 1),
        effective_to=None,
        available_at=default_taipei_ts(2017, 1, 1, 9, 0, 0),
        source="twse_official_notice",
        source_document_id="d1",
    )
    with pytest.raises(ClassificationIntegrityError, match="Duplicate revision"):
        PITClassificationStore(pd.DataFrame([rec, rec]))

    # Different effective_from same active (issuer_id, group_id) raises at query time
    rec2 = dict(rec, effective_from=date(2018, 1, 1))
    s = PITClassificationStore(pd.DataFrame([rec, rec2]))
    with pytest.raises(ClassificationIntegrityError, match="Duplicate active"):
        s.get_membership("2330", default_taipei_ts(2019, 1, 1, 18, 0, 0))


def test_10_overlapping_l1_raises_while_multi_theme_l3_allowed() -> None:
    l1_rows = [
        make_revision_record(
            symbol="1101",
            issuer_id="TW_ISS_1101",
            market="TWSE",
            group_id="L1_TW_CEMENT",
            group_name="水泥工業",
            group_type="L1_OFFICIAL_INDUSTRY",
            effective_from=date(2017, 1, 1),
            effective_to=date(2024, 1, 1),
            available_at=default_taipei_ts(2017, 1, 1, 9, 0, 0),
            source="twse_official_notice",
            source_document_id="a",
        ),
        make_revision_record(
            symbol="1101",
            issuer_id="TW_ISS_1101",
            market="TWSE",
            group_id="L1_TW_OTHER",
            group_name="其他業",
            group_type="L1_OFFICIAL_INDUSTRY",
            effective_from=date(2020, 1, 1),
            effective_to=None,
            available_at=default_taipei_ts(2020, 1, 1, 9, 0, 0),
            source="twse_official_notice",
            source_document_id="b",
        ),
    ]
    s_l1 = PITClassificationStore(pd.DataFrame(l1_rows))
    with pytest.raises(ClassificationIntegrityError, match="Overlapping active L1 primary"):
        s_l1.get_membership("1101", default_taipei_ts(2021, 1, 1, 18, 0, 0))

    # L3 multi-theme overlap is explicitly valid
    l3_rows = [
        make_revision_record(
            symbol="2330",
            issuer_id="TW_ISS_2330",
            market="TWSE",
            group_id="L3_ADVANCED_PACKAGING",
            group_name="先進封裝",
            group_type="L3_MARKET_THEME",
            effective_from=date(2027, 1, 4),
            effective_to=None,
            available_at=default_taipei_ts(2027, 1, 4, 18, 0, 0),
            source="prospective_snapshot",
            source_document_id="snap1",
            is_primary=False,
        ),
        make_revision_record(
            symbol="2330",
            issuer_id="TW_ISS_2330",
            market="TWSE",
            group_id="L3_SILICON_PHOTONICS",
            group_name="矽光子",
            group_type="L3_MARKET_THEME",
            effective_from=date(2027, 1, 4),
            effective_to=None,
            available_at=default_taipei_ts(2027, 1, 4, 18, 0, 0),
            source="prospective_snapshot",
            source_document_id="snap1",
            is_primary=False,
        ),
    ]
    s_l3 = PITClassificationStore(pd.DataFrame(l3_rows))
    m_l3 = s_l3.get_membership("2330", default_taipei_ts(2027, 1, 5, 18, 0, 0))
    assert set(m_l3["group_id"]) == {"L3_ADVANCED_PACKAGING", "L3_SILICON_PHOTONICS"}


# ---------------------------------------------------------------------------
# 11. 2023 structural break & 12. Missing / revised source document
# ---------------------------------------------------------------------------


def test_11_2023_structural_break_boundary() -> None:
    rows = [
        make_revision_record(
            symbol="8454",
            issuer_id="TW_ISS_8454",
            market="TWSE",
            group_id="L1_TW_TRADE",
            group_name="貿易百貨",
            group_type="L1_OFFICIAL_INDUSTRY",
            effective_from=date(2017, 1, 1),
            effective_to=date(2023, 7, 3),
            available_at=default_taipei_ts(2017, 1, 1, 9, 0, 0),
            source="twse_official_notice",
            source_document_id="pre2023",
        ),
        make_revision_record(
            symbol="8454",
            issuer_id="TW_ISS_8454",
            market="TWSE",
            group_id="L1_TW_DIGITAL_CLOUD",
            group_name="數位雲端",
            group_type="L1_OFFICIAL_INDUSTRY",
            effective_from=date(2023, 7, 3),
            effective_to=None,
            announcement_at=default_taipei_ts(2023, 5, 15, 17, 0, 0),
            available_at=default_taipei_ts(2023, 5, 15, 23, 59, 59),
            source="twse_official_notice",
            source_document_id="twse_2023_overhaul",
        ),
    ]
    store = PITClassificationStore(pd.DataFrame(rows))
    assert store.get_membership("8454", default_taipei_ts(2023, 7, 2, 18, 0, 0))[
        "group_name"
    ].tolist() == ["貿易百貨"]
    assert store.get_membership("8454", default_taipei_ts(2023, 7, 3, 9, 0, 0))[
        "group_name"
    ].tolist() == ["數位雲端"]


def test_12_missing_source_and_retrospectively_revised_excluded() -> None:
    rows = [
        make_revision_record(
            symbol="2330",
            issuer_id="TW_ISS_2330",
            market="TWSE",
            group_id="L1_TW_SEMI",
            group_name="半導體業",
            group_type="L1_OFFICIAL_INDUSTRY",
            effective_from=date(2019, 1, 1),
            effective_to=date(2019, 2, 1),
            available_at=default_taipei_ts(2019, 2, 15, 23, 59, 59),
            source="mops_t21sc03",
            source_document_id="mops_t21sc03_sii_2019-01_0",
            confidence=0.15,
            verification_status="RETROSPECTIVELY_REVISED",
        ),
        make_revision_record(
            symbol="2317",
            issuer_id="TW_ISS_2317",
            market="TWSE",
            group_id="L1_TW_UNKNOWN",
            group_name="UNKNOWN",
            group_type="L1_OFFICIAL_INDUSTRY",
            effective_from=date(2019, 1, 1),
            effective_to=date(2019, 2, 1),
            available_at=default_taipei_ts(2019, 2, 15, 23, 59, 59),
            source="missing_doc",
            source_document_id="",
            confidence=0.0,
            verification_status="UNKNOWN",
        ),
    ]
    store = PITClassificationStore(pd.DataFrame(rows))
    assert store.get_membership("2330", default_taipei_ts(2019, 3, 1, 18, 0, 0)).empty
    assert store.get_membership("2317", default_taipei_ts(2019, 3, 1, 18, 0, 0)).empty


# ---------------------------------------------------------------------------
# 13. Live Pilot Manifest, SHA-256 & Quarantine Audit
# ---------------------------------------------------------------------------


def test_13_live_pilot_budget_sha256_and_quarantine() -> None:
    assert MANIFEST_PATH.exists()
    rows = [
        json.loads(line)
        for line in MANIFEST_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(rows) <= 20
    ok_rows = [r for r in rows if r.get("http_status") == 200]
    assert len(ok_rows) >= 16
    for r in ok_rows:
        fpath = PILOT_DATA_DIR / r["raw_relpath"]
        assert fpath.exists()
        raw = gzip.decompress(fpath.read_bytes())
        assert hashlib.sha256(raw).hexdigest() == r["sha256"]

    assert PARQUET_PATH.exists()
    store = PITClassificationStore.from_parquet(PARQUET_PATH)
    # Default PIT lookup MUST return empty for retrospectively revised MOPS pilot rows
    assert store.get_membership("2330", default_taipei_ts(2025, 12, 31, 23, 59, 59)).empty
    assert store.get_membership("2601", default_taipei_ts(2025, 12, 31, 23, 59, 59)).empty
    # Zero 2025-12 leakage at 2025-12-31
    df = store.dataframe
    cutoff = default_taipei_ts(2025, 12, 31, 23, 59, 59)
    dec25 = df[df["source_document_id"].str.contains("2025-12")]
    assert dec25["available_at"].isna().all() or (dec25["available_at"] > cutoff).all()
    assert (df["verification_status"] == "RETROSPECTIVELY_REVISED").all()


# ---------------------------------------------------------------------------
# 14. Dynamic C1 vs Stage B 963 Diff Integrity
# ---------------------------------------------------------------------------


def test_14_c1_vs_stage_b_manifest_diff_integrity() -> None:
    u_df = pd.read_csv(EXP_DIR / "c1_historical_union.csv", dtype={"symbol": str})
    i_df = pd.read_csv(EXP_DIR / "c1_incremental_stage_b_symbols.csv", dtype={"symbol": str})
    est = json.loads((EXP_DIR / "c1_acquisition_estimate.json").read_text(encoding="utf-8"))
    sb = json.loads(STAGE_B_MANIFEST_PATH.read_text(encoding="utf-8"))

    sb_syms = {str(s["symbol"]).strip() for s in sb["securities"]}
    assert "0050" in sb_syms
    assert "2887I" in sb_syms

    c1_syms = set(u_df["symbol"].astype(str).str.strip())
    inc_syms = set(i_df["symbol"].astype(str).str.strip())
    assert c1_syms - sb_syms == inc_syms
    assert len(inc_syms) == est["universe_symbol_counts"]["incremental_symbols_needed"]
    assert est["dual_universe_architecture"]["a_top200_strict_parity_exact_match"] is True
    assert est["dual_universe_architecture"]["zero_2026_holdout_verified"] is True


# ---------------------------------------------------------------------------
# 15. Deliverables & Required Content Completeness
# ---------------------------------------------------------------------------


def test_15_all_deliverables_and_verdicts_present() -> None:
    required_files = [
        "EXP003B_1_PILOT.md",
        "EXP003B_1_CLASSIFICATION_AUDIT.md",
        "EXP003B_1_PIT_VALIDATION.md",
        "EXP003B_1_EVALUATION_ADDENDUM.md",
        "EXP003B_1_THEME_ARCHITECTURE.md",
        "EXP003B_1_ACQUISITION_PLAN.md",
        "pilot_industry_coverage.csv",
        "pilot_classification_changes.csv",
        "c1_historical_union.csv",
        "c1_incremental_stage_b_symbols.csv",
        "c1_acquisition_estimate.json",
        "README.md",
    ]
    for fn in required_files:
        p = EXP_DIR / fn
        assert p.exists(), f"Missing deliverable: {fn}"
        assert p.stat().st_size > 400, f"Deliverable unexpectedly small: {fn}"

    plan = (EXP_DIR / "EXP003B_1_ACQUISITION_PLAN.md").read_text(encoding="utf-8")
    for token in [
        "Historical MOPS source readiness",
        "L1 PIT reconstruction readiness",
        "Full classification acquisition readiness",
        "Detection Universe readiness",
        "L3 prospective data collection readiness",
        "NO-GO",
        "CONDITIONAL GO",
        "GO",
    ]:
        assert token in plan

    theme = (EXP_DIR / "EXP003B_1_THEME_ARCHITECTURE.md").read_text(encoding="utf-8")
    for t in [
        "CYBERSECURITY",
        "SILICON_PHOTONICS",
        "OPTICAL_COMMUNICATION",
        "THERMAL_MANAGEMENT",
        "ADVANCED_PACKAGING",
        "ROBOTICS",
        "MEMORY",
        "AI_SERVER",
        "LEO_SATELLITE",
    ]:
        assert t in theme

    eval_add = (EXP_DIR / "EXP003B_1_EVALUATION_ADDENDUM.md").read_text(encoding="utf-8")
    for m in [
        "Peak Lead Time",
        "Onset Lead Time",
        "Detection Delay",
        "Return Capture Ratio",
        "Pre-breakout Precision",
        "False Alert Rate",
        "Missed Episode Rate",
        "Cooldown",
        "Right Censoring",
    ]:
        assert m in eval_add
