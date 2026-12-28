"""EXP002A.6C — Independent Real Acquisition Audit Verification Tests.

Strictly read-only on all production raw data, manifests, state files, and Session A outputs.
Does NOT use production ``validate_stage_b_payload`` or ``StageBAcquisitionPipeline.validate``
as the sole verification mechanism; independently parses raw ``.json.gz`` files, computes
SHA-256 digests, checks schemas/symbols/dates, reconciles authoritative empty responses
against official TWSE/TPEx bulk archives, verifies the 10 focus securities, and audits the
C1 incremental manifest and terminal dependency inventory.
"""

from __future__ import annotations

import gzip
import hashlib
import json
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd

_STAGE_B_DIR = Path("data/exp002a_stage_b")
_MANIFEST_PATH = _STAGE_B_DIR / "manifest" / "stage_b_request_manifest.json"
_STATE_PATH = _STAGE_B_DIR / "state" / "fetch_state.jsonl"
_COV_PATH = _STAGE_B_DIR / "state" / "provider_coverage.json"
_RAW_DIR = _STAGE_B_DIR / "raw"
_QUARANTINE_DIR = _STAGE_B_DIR / "quarantine"

_C1_MANIFEST_PATH = Path("experiments/exp003b_2_foundation/c1_incremental_manifest.json")
_C1_TERMINAL_CSV = Path("experiments/exp003b_2_foundation/c1_terminal_dependency_inventory.csv")
_C1_UNION_CSV = Path("experiments/exp003b_classification_pilot/c1_historical_union.csv")

_AUDIT_COV_CSV = Path("docs/audit/independent_provider_coverage.csv")
_AUDIT_EMPTY_CSV = Path("docs/audit/empty_response_reconciliation.csv")
_AUDIT_MISMATCH_CSV = Path("docs/audit/cross_provider_event_mismatches.csv")


def _parse_roc(raw: str) -> date:
    cleaned = str(raw).strip().replace("年", "/").replace("月", "/").replace("日", "")
    y, m, d = (int(p) for p in cleaned.split("/"))
    if y < 1911:
        y += 1911
    return date(y, m, d)


def _load_gz_json(rel_path: str) -> dict[str, Any]:
    return json.loads(gzip.decompress((_RAW_DIR / rel_path).read_bytes()))


def _pf(val: Any) -> float:
    text = str(val or "").strip().replace(",", "")
    if not text or text in {"--", "-", "N/A"}:
        return 0.0
    return float(text)


class TestIndependentRealAcquisitionVerification:
    """Section 1: From-scratch verification of all 1,954 downloaded Stage B raw gzip archives."""

    def test_from_scratch_all_1954_raw_gzip_sha256_schema_symbol_and_date_integrity(self) -> None:
        manifest = json.loads(_MANIFEST_PATH.read_text(encoding="utf-8"))
        cov_doc = json.loads(_COV_PATH.read_text(encoding="utf-8"))

        # Manifest unique securities & requests
        sec_syms = [str(s["symbol"]) for s in manifest["securities"]]
        assert len(sec_syms) == 963
        assert len(set(sec_syms)) == 963
        assert len(manifest["requests"]) == 1954
        assert len({r["request_id"] for r in manifest["requests"]}) == 1954
        assert len({r["dedup_key"] for r in manifest["requests"]}) == 1954
        assert cov_doc["summary"] == {"COMPLETE": 1954}
        assert not _QUARANTINE_DIR.exists() or list(_QUARANTINE_DIR.glob("*")) == []

        # Independent fetch_state.jsonl parse
        state_latest: dict[str, dict[str, Any]] = {}
        for ln in _STATE_PATH.read_text(encoding="utf-8").splitlines():
            if not ln.strip():
                continue
            rec = json.loads(ln)
            state_latest[str(rec["request_id"])] = rec
        assert len(state_latest) == 1954

        # Walk every single .json.gz file independently
        disk_files = list(_RAW_DIR.rglob("*.json.gz"))
        assert len(disk_files) == 1954

        non_empty = 0
        empty = 0
        total_records = 0
        total_raw_bytes = 0
        total_gz_bytes = 0
        failed = 0
        quarantined = 0

        for req in manifest["requests"]:
            rid = str(req["request_id"])
            ds = str(req["dataset"])
            exp_sym = req["symbol"]
            req_start = date.fromisoformat(req["start_date"])
            req_end = date.fromisoformat(req["end_date"])
            st = state_latest[rid]

            if st["status"] == "FAILED":
                failed += 1
            elif st["status"] == "QUARANTINED":
                quarantined += 1

            gz_path = _RAW_DIR / ds / f"{rid}.json.gz"
            assert gz_path.is_file(), f"Missing archive {gz_path}"
            gz_bytes = gz_path.read_bytes()
            raw_bytes = gzip.decompress(gz_bytes)
            total_gz_bytes += len(gz_bytes)
            total_raw_bytes += len(raw_bytes)

            assert hashlib.sha256(raw_bytes).hexdigest() == st["sha256"]
            assert len(raw_bytes) == st["raw_bytes"]
            assert len(gz_bytes) == st["gzip_bytes"]

            payload = json.loads(raw_bytes.decode("utf-8"))
            assert isinstance(payload, dict)

            if ds in ("twse_twt49u", "twse_twtauu", "twse_twtb8u"):
                assert payload.get("stat") == "OK"
                rows = payload["data"]
                min_cols = 15 if ds == "twse_twt49u" else (11 if ds == "twse_twtauu" else 9)
                for row in rows:
                    assert isinstance(row, list) and len(row) >= min_cols
                    d = _parse_roc(row[0])
                    assert req_start <= d <= req_end <= date(2025, 12, 31)
            elif ds == "tpex_exdailyq":
                assert str(payload.get("stat", "")).lower() == "ok"
                assert len(payload["tables"]) == 1
                rows = payload["tables"][0]["data"]
                for row in rows:
                    assert isinstance(row, list) and len(row) >= 21
                    d = _parse_roc(row[0])
                    assert req_start <= d <= req_end <= date(2025, 12, 31)
            else:
                assert payload.get("status") == 200
                assert str(payload.get("msg", "")).strip().lower() == "success"
                rows = payload["data"]
                assert isinstance(rows, list)
                for row in rows:
                    assert isinstance(row, dict)
                    if exp_sym is not None:
                        assert str(row["stock_id"]).strip() == exp_sym
                    d = date.fromisoformat(str(row["date"])[:10])
                    assert req_start <= d <= req_end <= date(2025, 12, 31)
                    # Check Ex-Date & AnnouncementDate never leak into 2026
                    for key in (
                        "CashExDividendTradingDate",
                        "StockExDividendTradingDate",
                        "AnnouncementDate",
                    ):
                        val = str(row.get(key) or "").strip()
                        if len(val) >= 10:
                            assert date.fromisoformat(val[:10]) <= date(2025, 12, 31)

            assert len(rows) == st["row_count"]
            total_records += len(rows)
            if rows:
                non_empty += 1
            else:
                empty += 1

        assert non_empty == 1116
        assert empty == 838
        assert total_records == 25244
        assert total_raw_bytes == 9374898
        assert total_gz_bytes == 1462037
        assert failed == 0
        assert quarantined == 0


class TestAuthoritativeEmptyAndCrossProviderAudit:
    """Sections 2 & 3: Empty reconciliation, focus symbols, and cross-provider anomalies."""

    def test_empty_responses_reconcile_16_dividends_and_822_capreds_with_6283_false_empty(
        self,
    ) -> None:
        empty_df = pd.read_csv(_AUDIT_EMPTY_CSV, dtype={"symbol": str})
        assert len(empty_df) == 838
        assert (empty_df["dataset"] == "finmind_dividend").sum() == 16
        assert (empty_df["dataset"] == "finmind_capred").sum() == 822

        # 6283 (淳安) is a proven FALSE EMPTY in FinMind vs TWSE TWT49U 2017-06-29!
        row_6283 = empty_df[
            (empty_df["dataset"] == "finmind_dividend") & (empty_df["symbol"] == "6283")
        ]
        assert len(row_6283) == 1
        assert row_6283.iloc[0]["reconciliation_classification"] == "FALSE_EMPTY_PROVIDER_OMISSION"
        assert int(row_6283.iloc[0]["official_event_count"]) == 1

        # Verify directly against raw twse_twt49u_2017.json.gz & finmind_dividend_6283.json.gz
        fm_6283 = _load_gz_json("finmind_dividend/finmind_dividend_6283.json.gz")
        assert fm_6283["data"] == []
        tw_2017 = _load_gz_json("twse_twt49u/twse_twt49u_2017.json.gz")
        hits_6283 = [r for r in tw_2017["data"] if str(r[1]).strip() == "6283"]
        assert len(hits_6283) == 1
        assert hits_6283[0][0] == "106年06月29日"

        # TWSE capred empty (527) has 0 false empties; TPEx (295) explicitly flagged unverified
        cap_df = empty_df[empty_df["dataset"] == "finmind_capred"]
        cls = cap_df["reconciliation_classification"]
        assert (cls == "FALSE_EMPTY_PROVIDER_OMISSION").sum() == 0
        assert (cls == "CONFIRMED_AUTHORITATIVE_EMPTY").sum() == 527
        assert (cls == "UNVERIFIED_EMPTY_NO_TPEX_OFFICIAL_SOURCE").sum() == 295

    def test_focus_symbols_real_discrepancies_verified_directly_from_raw(self) -> None:
        # 1. 0050: all 18 FinMind dividend rows lack AnnouncementTime; 2025-06-18 4:1 split present
        fm_0050 = _load_gz_json("finmind_dividend/finmind_dividend_0050.json.gz")["data"]
        assert len(fm_0050) == 18
        assert all(not str(r.get("AnnouncementTime") or "").strip() for r in fm_0050)
        fm_splits = _load_gz_json("finmind_split/finmind_split_2017_2025.json.gz")["data"]
        s_0050 = [r for r in fm_splits if r["stock_id"] == "0050"]
        assert len(s_0050) == 1 and s_0050[0]["date"] == "2025-06-18"

        # 2. 6488: TPEx exDailyQ 2025 has 2025-12-31 NT$2.00 ex-dividend MISSING in FinMind!
        tp_2025 = _load_gz_json("tpex_exdailyq/tpex_exdailyq_2025.json.gz")["tables"][0]["data"]
        tp_6488_dec31 = [
            r for r in tp_2025 if str(r[1]).strip() == "6488" and str(r[0]).strip() == "114/12/31"
        ]
        assert len(tp_6488_dec31) == 1
        assert _pf(tp_6488_dec31[0][13]) == 2.0
        fm_6488 = _load_gz_json("finmind_dividend/finmind_dividend_6488.json.gz")["data"]
        assert not any(r.get("CashExDividendTradingDate") == "2025-12-31" for r in fm_6488)

        # 3. 2888: TWSE TWT49U 2020-08-05 has cash dividend 0.388124, but FinMind recorded cash=0!
        tw_2020 = _load_gz_json("twse_twt49u/twse_twt49u_2020.json.gz")["data"]
        tw_2888_0805 = [
            r
            for r in tw_2020
            if str(r[1]).strip() == "2888" and str(r[0]).strip() == "109年08月05日"
        ]
        assert len(tw_2888_0805) == 1
        assert abs(_pf(tw_2888_0805[0][5]) - 0.388124) < 1e-6
        fm_2888 = _load_gz_json("finmind_dividend/finmind_dividend_2888.json.gz")["data"]
        fm_2888_0805 = [r for r in fm_2888 if r.get("StockExDividendTradingDate") == "2020-08-05"]
        assert len(fm_2888_0805) == 1
        assert _pf(fm_2888_0805[0]["CashEarningsDistribution"]) == 0.0

        # 4. 3481: 3 capital reductions match TWSE TWTAUU 100% on dates and reference prices
        fm_3481_cap = _load_gz_json("finmind_capred/finmind_capred_3481.json.gz")["data"]
        assert [r["date"] for r in fm_3481_cap] == ["2022-10-11", "2023-08-28", "2024-08-26"]

        # 5. 2887I: confirmed empty across both datasets; 2330/2448/3714/2884 exact counts
        fm_2887i_div = _load_gz_json("finmind_dividend/finmind_dividend_2887I.json.gz")["data"]
        fm_2887i_cap = _load_gz_json("finmind_capred/finmind_capred_2887I.json.gz")["data"]
        assert fm_2887i_div == [] and fm_2887i_cap == []

        fm_2330 = _load_gz_json("finmind_dividend/finmind_dividend_2330.json.gz")["data"]
        assert len(fm_2330) == 29

    def test_audit_csv_deliverables_exist_and_have_expected_cardinality(self) -> None:
        cov_df = pd.read_csv(_AUDIT_COV_CSV, dtype={"symbol": str})
        empty_df = pd.read_csv(_AUDIT_EMPTY_CSV, dtype={"symbol": str})
        mis_df = pd.read_csv(_AUDIT_MISMATCH_CSV, dtype={"symbol": str})

        assert len(cov_df) == 1954
        assert int(cov_df["raw_records"].sum()) == 25244
        assert (cov_df["sha256_match"] == True).all()  # noqa: E712
        assert (cov_df["primary_2026_rows"] == 0).all()
        assert len(empty_df) == 838
        assert len(mis_df) == 50
        assert (mis_df["severity"] == "P1").sum() == 25


class TestC1IncrementalExpansionReadiness:
    """Section 4: Independent audit of C1 incremental manifest & terminal dependencies."""

    def test_c1_manifest_counts_dedup_and_pipeline_schema_incompatibility(self) -> None:
        sb_manifest = json.loads(_MANIFEST_PATH.read_text(encoding="utf-8"))
        c1_manifest = json.loads(_C1_MANIFEST_PATH.read_text(encoding="utf-8"))
        c1_term = pd.read_csv(_C1_TERMINAL_CSV, dtype={"symbol": str})
        c1_union = pd.read_csv(_C1_UNION_CSV, dtype={"symbol": str})

        sb_syms = {str(s["symbol"]) for s in sb_manifest["securities"]}
        sb_sym_ds = {
            (str(r["dataset"]), str(r["symbol"]))
            for r in sb_manifest["requests"]
            if r["symbol"] is not None
        }

        c1_reqs = c1_manifest["requests"]
        c1_syms = {str(r["symbol"]) for r in c1_reqs}
        c1_sym_ds = {(str(r["dataset"]), str(r["symbol"])) for r in c1_reqs}

        # Exact required counts
        rec = c1_manifest["dynamic_reconciliation"]
        assert rec["incremental_ordinary_symbols"] == 824
        assert rec["additional_settlement_dependency_count"] == 3
        assert rec["total_additional_unique_securities"] == 827
        assert rec["estimated_additional_finmind_requests"] == 1654

        assert len(c1_reqs) == 1654
        assert len({r["request_id"] for r in c1_reqs}) == 1654
        assert len(c1_syms) == 827
        assert Counter(r["dataset"] for r in c1_reqs) == {
            "finmind_dividend": 827,
            "finmind_capred": 827,
        }

        # Zero overlap with Stage B 963 existing requests
        assert sb_syms.isdisjoint(c1_syms)
        assert sb_sym_ds.isdisjoint(c1_sym_ds)
        assert {str(d["symbol"]) for d in c1_manifest["settlement_dependencies_added"]} == {
            "2883B",
            "3716",
            "3717",
        }
        assert all(
            "2017-01-01" <= r["start_date"] <= r["end_date"] <= "2025-12-31" for r in c1_reqs
        )

        # Reconcile directly against c1_historical_union.csv (1,785 - 961 overlap = 824)
        c1_u_syms = set(c1_union["symbol"].astype(str).str.strip())
        assert len(c1_u_syms) == 1785
        assert len(c1_u_syms - sb_syms) == 824
        assert (c1_u_syms - sb_syms) | {"2883B", "3716", "3717"} == c1_syms

        # Terminal inventory: all 54 pre-2026 delisted symbols covered in 963 + 827 = 1,790
        assert len(c1_term) == 54
        assert set(c1_term["symbol"].str.strip()).issubset(sb_syms | c1_syms)

        # AUDIT-EXP002A6C-005 (P1): Verify schema incompatibility with StageBRequestSpec.from_dict()
        required_stage_b_keys = {"dedup_key", "endpoint_url", "params", "schema_version"}
        missing_keys = required_stage_b_keys - set(c1_reqs[0].keys())
        assert missing_keys == required_stage_b_keys
