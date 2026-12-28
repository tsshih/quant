"""EXP002A.6B — Independent Acquisition Pipeline, Coverage, and Financial Readiness Audit Tests.

Strictly isolated & read-only:
- NEVER modifies, deletes, or overwrites Session A's production cache, fetch state,
  provider coverage, or manifest under ``data/exp002a_stage_b/`` or ``outputs/exp002a_5_stage_b/``.
- Uses exclusively read-only inspection of manifest/universe inputs plus isolated ``tmp_path``
  directories, injectable mock transports, and deterministic fake clocks.
- Does NOT trigger any live network requests.

Audit coverage:
1. Independent manifest audit (963 unique symbols, 1,954 unique requests, historical union
   reconciliation, 0050 leading-zero preservation, 2887I settlement-only isolation,
   Stage A redownload prohibition, 2026 holdout isolation, request range & capabilities).
2. Adversarial acquisition correctness (all 16 required failure/attack vectors, explicitly
   characterizing both verified defenses and discovered audit defects).
3. Coverage correctness (all 8 required coverage scenarios, including verifying that unfetched /
   failed / quarantined / partial / market-mismatched / incomplete-settlement data never
   silently imply "no corporate actions").
4. Financial data readiness (cash/stock dividend, split/reverse split, capital reduction,
   rights issue, par value changes, merger settlement dependencies, historical event revisions).
"""

from __future__ import annotations

import gzip
import hashlib
import json
from collections import Counter
from collections.abc import Callable, Mapping
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from experiments.exp002a_universe.stage_b_acquisition import (
    DEFAULT_STAGE_A_DIR,
    DEFAULT_STAGE_B_DIR,
    DEFAULT_UNION_CSV,
    FINMIND_DATA_URL,
    MAX_AUTHORIZED_STAGE_B_DATE,
    STAGE_B_START_DATE,
    InvalidEmptyResponseError,
    RawHttpResponse,
    RequestStatus,
    SchemaDriftError,
    SecurityRole,
    StageBAcquisitionPipeline,
    build_stage_b_manifest,
    load_stage_b_scope,
    validate_manifest_document,
    validate_stage_b_payload,
)

from twquant.data.corporate_actions import (
    CorporateActionValidationStatus,
    convert_stock_dividend_twd_to_share_ratio,
    deduplicate_corporate_actions,
    infer_split_ratio_from_reference_prices,
)
from twquant.data.coverage import (
    FULL_CORPORATE_ACTION_CAPABILITIES,
    CoverageRecord,
    CoverageStatus,
    evaluate_symbol_coverage,
)
from twquant.data.providers import FinMindProvider
from twquant.domain import TAIPEI_TZ

_PROD_MANIFEST_PATH = DEFAULT_STAGE_B_DIR / "manifest" / "stage_b_request_manifest.json"
_STRICT_UNIVERSE_PATH = Path("outputs/exp002a_2_historical/monthly_universe_strict.parquet")
_ALT_UNIVERSE_PATH = Path("outputs/exp002a_2_historical/monthly_universe_alternative.parquet")
_TERMINATION_EVIDENCE_PATH = Path("docs/audit/historical_termination_evidence.csv")
_TERMINAL_REVISIONS_PATH = Path("docs/audit/terminal_event_revisions.csv")
_SECURITY_MASTER_PATH = DEFAULT_STAGE_A_DIR / "security_master.parquet"


class _FakeClock:
    def __init__(self, start: float = 0.0) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += max(0.0, float(seconds))


class _ScriptedTransport:
    def __init__(self, fn: Callable[[dict[str, Any], int], RawHttpResponse]) -> None:
        self._fn = fn
        self.calls: list[dict[str, Any]] = []

    def fetch(
        self,
        url: str,
        *,
        params: Mapping[str, str],
        headers: Mapping[str, str],
        timeout: float = 30.0,
    ) -> RawHttpResponse:
        call = {
            "url": url,
            "params": dict(params),
            "headers": dict(headers),
            "timeout": timeout,
        }
        self.calls.append(call)
        return self._fn(call, len(self.calls))


def _write_mini_union(path: Path, symbols: list[tuple[str, bool]] | None = None) -> Path:
    rows = (
        [{"symbol": s, "is_benchmark": bm} for s, bm in symbols]
        if symbols is not None
        else [
            {"symbol": "0050", "is_benchmark": True},
            {"symbol": "2330", "is_benchmark": False},
            {"symbol": "2888", "is_benchmark": False},
            {"symbol": "2887", "is_benchmark": False},
            {"symbol": "2448", "is_benchmark": False},
            {"symbol": "3714", "is_benchmark": False},
        ]
    )
    pd.DataFrame(rows).to_csv(path, index=False)
    return path


def _valid_payload(url: str, params: Mapping[str, str]) -> bytes:
    if "TWT49U" in url:
        return json.dumps(
            {
                "stat": "OK",
                "fields": ["f"] * 15,
                "data": [["113年03月18日", "2330", "台積電"] + ["0"] * 12],
            }
        ).encode("utf-8")
    if "TWTAUU" in url:
        return json.dumps(
            {
                "stat": "OK",
                "fields": ["f"] * 11,
                "data": [["113/08/26", "3481", "群創"] + ["0"] * 8],
            }
        ).encode("utf-8")
    if "TWTB8U" in url:
        return json.dumps(
            {
                "stat": "OK",
                "fields": ["f"] * 9,
                "data": [["109/08/17", "8070", "長華"] + ["0"] * 6],
            }
        ).encode("utf-8")
    if "exDailyQ_result.php" in url:
        return json.dumps(
            {
                "stat": "ok",
                "tables": [
                    {
                        "fields": ["f"] * 21,
                        "data": [["113/01/19", "6488"] + ["0"] * 19],
                    }
                ],
            }
        ).encode("utf-8")
    ds = params.get("dataset", "")
    if ds == "TaiwanStockSplitPrice":
        return json.dumps(
            {
                "status": 200,
                "msg": "success",
                "data": [
                    {
                        "date": "2025-06-18",
                        "stock_id": "0050",
                        "type": "分割",
                        "before_price": 188.65,
                        "after_price": 47.16,
                    }
                ],
            }
        ).encode("utf-8")
    sym = params.get("data_id", "2330")
    return json.dumps(
        {"status": 200, "msg": "success", "data": [{"date": "2024-03-18", "stock_id": sym}]}
    ).encode("utf-8")


# =============================================================================
# Section 1: Independent Manifest Audit (Read-Only on Production Artifacts)
# =============================================================================


class TestIndependentManifestAudit:
    """Independent read-only verification of the Stage B request manifest."""

    def test_manifest_counts_963_symbols_1954_requests_and_historical_union(self) -> None:
        assert _PROD_MANIFEST_PATH.is_file(), "Production Stage B manifest missing"
        assert DEFAULT_UNION_CSV.is_file(), "Historical constituent union CSV missing"
        assert _STRICT_UNIVERSE_PATH.is_file(), "Strict monthly universe Parquet missing"
        assert _ALT_UNIVERSE_PATH.is_file(), "Alternative monthly universe Parquet missing"

        manifest = json.loads(_PROD_MANIFEST_PATH.read_text(encoding="utf-8"))
        securities = manifest["securities"]
        requests = manifest["requests"]

        # 1. Exact 963 unique symbols and 1,954 unique requests
        sec_symbols = [str(s["symbol"]) for s in securities]
        assert len(sec_symbols) == 963
        assert len(set(sec_symbols)) == 963

        req_ids = [str(r["request_id"]) for r in requests]
        dedup_keys = [str(r["dedup_key"]) for r in requests]
        assert len(requests) == 1954
        assert len(set(req_ids)) == 1954
        assert len(set(dedup_keys)) == 1954

        # 2. Exact role breakdown: 961 UNIVERSE_CONSTITUENT + 1 BENCHMARK + 1 SETTLEMENT_ONLY
        role_counts = Counter(s["role"] for s in securities)
        assert role_counts == {
            SecurityRole.UNIVERSE_CONSTITUENT.value: 961,
            SecurityRole.BENCHMARK.value: 1,
            SecurityRole.SETTLEMENT_ONLY.value: 1,
        }

        # 3. Historical union correctness directly against monthly universe parquets
        strict_df = pd.read_parquet(_STRICT_UNIVERSE_PATH, columns=["symbol"])
        alt_df = pd.read_parquet(_ALT_UNIVERSE_PATH, columns=["symbol"])
        strict_syms = set(strict_df["symbol"].astype(str).str.strip().unique())
        alt_syms = set(alt_df["symbol"].astype(str).str.strip().unique())
        expected_constituents = strict_syms | alt_syms
        assert len(expected_constituents) == 961

        union_df = pd.read_csv(DEFAULT_UNION_CSV, dtype={"symbol": str})
        union_df["symbol"] = union_df["symbol"].astype(str).str.strip()
        csv_constituents = set(union_df.loc[~union_df["is_benchmark"], "symbol"])
        csv_benchmarks = set(union_df.loc[union_df["is_benchmark"], "symbol"])
        assert csv_constituents == expected_constituents
        assert csv_benchmarks == {"0050"}

        manifest_constituents = {
            s["symbol"] for s in securities if s["role"] == SecurityRole.UNIVERSE_CONSTITUENT.value
        }
        assert manifest_constituents == expected_constituents

        # All 24 terminated symbols from EXP002A.4B evidence are present in Stage B scope
        term_df = pd.read_csv(_TERMINATION_EVIDENCE_PATH, dtype={"symbol": str})
        term_syms = set(term_df["symbol"].astype(str).str.strip())
        assert len(term_syms) == 24
        assert term_syms.issubset(set(sec_symbols))

        # Request dataset breakdown: 9+9+1+9 official bulk + 1 split + 963 div + 962 capred = 1,954
        ds_counts = Counter(r["dataset"] for r in requests)
        assert ds_counts == {
            "twse_twt49u": 9,
            "twse_twtauu": 9,
            "twse_twtb8u": 1,
            "tpex_exdailyq": 9,
            "finmind_split": 1,
            "finmind_dividend": 963,
            "finmind_capred": 962,
        }

    def test_0050_leading_zero_and_2887i_settlement_only_isolation(self) -> None:
        manifest = json.loads(_PROD_MANIFEST_PATH.read_text(encoding="utf-8"))
        sec_by_sym = {s["symbol"]: s for s in manifest["securities"]}
        reqs = manifest["requests"]

        # 0050 preserved verbatim with leading zeros, role=BENCHMARK, excluded from ranking
        assert "0050" in sec_by_sym
        assert "50" not in sec_by_sym
        assert sec_by_sym["0050"]["role"] == SecurityRole.BENCHMARK.value
        assert sec_by_sym["0050"]["included_in_research_ranking"] is False
        reqs_0050 = [r for r in reqs if r["symbol"] == "0050"]
        assert len(reqs_0050) == 1
        assert reqs_0050[0]["dataset"] == "finmind_dividend"
        assert reqs_0050[0]["params"]["data_id"] == "0050"
        assert reqs_0050[0]["security_role"] == SecurityRole.BENCHMARK.value

        # 2887I isolated as SETTLEMENT_ONLY, excluded from ranking (2025-07-24..2025-12-31)
        assert "2887I" in sec_by_sym
        s_2887i = sec_by_sym["2887I"]
        assert s_2887i["role"] == SecurityRole.SETTLEMENT_ONLY.value
        assert s_2887i["included_in_research_ranking"] is False
        assert s_2887i["start_date"] == "2025-07-24"
        assert s_2887i["end_date"] == "2025-12-31"
        assert s_2887i["settlement_parent_symbols"] == ["2888"]
        assert s_2887i["stage_a_price_rows"] == 110
        assert s_2887i["stage_a_missing_sessions"] == 0

        reqs_2887i = [r for r in reqs if r["symbol"] == "2887I"]
        assert {r["dataset"] for r in reqs_2887i} == {"finmind_dividend", "finmind_capred"}
        for r in reqs_2887i:
            assert r["security_role"] == SecurityRole.SETTLEMENT_ONLY.value
            assert r["start_date"] == "2025-07-24"
            assert r["end_date"] == "2025-12-31"
            assert r["params"]["start_date"] == "2025-07-24"
            assert r["params"]["end_date"] == "2025-12-31"
            assert r["params"]["data_id"] == "2887I"

        # Ranking exclusion list contains ONLY 0050 and 2887I
        excluded_from_ranking = [
            s["symbol"] for s in manifest["securities"] if not s["included_in_research_ranking"]
        ]
        assert sorted(excluded_from_ranking) == ["0050", "2887I"]

    def test_no_stage_a_redownload_no_2026_holdout_and_valid_ranges_and_capabilities(self) -> None:
        manifest = json.loads(_PROD_MANIFEST_PATH.read_text(encoding="utf-8"))
        assert validate_manifest_document(manifest)["valid"] is True

        forbidden_stage_a = (
            "mi_index",
            "dailyquotes",
            "fmtqik",
            "taiwanstockprice",
            "tradingstock",
            "stock_day",
            "bwibbu",
            "taiwanstockper",
        )
        forbidden_secret_keys = {
            "token",
            "api_key",
            "apikey",
            "authorization",
            "secret",
            "password",
        }

        for r in manifest["requests"]:
            blob = f"{r['endpoint_url']} {r['dataset']} {json.dumps(r['params'])}".lower()
            for kw in forbidden_stage_a:
                assert kw not in blob, (
                    f"Forbidden Stage A endpoint keyword {kw!r} in {r['request_id']}"
                )

            # Strict date bounds <= 2025-12-31 and >= 2017-01-01 in both metadata and query params
            s_d = date.fromisoformat(r["start_date"])
            e_d = date.fromisoformat(r["end_date"])
            assert STAGE_B_START_DATE <= s_d <= e_d <= MAX_AUTHORIZED_STAGE_B_DATE

            for k, v in r["params"].items():
                assert k.lower() not in forbidden_secret_keys
                assert "2026" not in str(v), f"2026 leaked into params of {r['request_id']}"
                assert not str(v).startswith("115/"), f"ROC 115 (2026) leaked in {r['request_id']}"

            # Non-empty capabilities on every request
            assert len(r["capabilities"]) >= 1

        # Verify manifest regenerates deterministically from union CSV (ignoring timestamp)
        scope = load_stage_b_scope(DEFAULT_UNION_CSV, stage_a_dir=DEFAULT_STAGE_A_DIR)
        rebuilt = build_stage_b_manifest(scope)
        assert rebuilt["scope_summary"] == manifest["scope_summary"]
        assert rebuilt["request_summary"] == manifest["request_summary"]
        assert [r["request_id"] for r in rebuilt["requests"]] == [
            r["request_id"] for r in manifest["requests"]
        ]
        assert [r["dedup_key"] for r in rebuilt["requests"]] == [
            r["dedup_key"] for r in manifest["requests"]
        ]


# =============================================================================
# Section 2: Adversarial Acquisition Correctness Tests (All 16 Vectors)
# =============================================================================


class TestAdversarialAcquisitionCorrectness:
    """Adversarial offline tests probing all 16 acquisition failure and attack vectors."""

    def test_01_http_200_with_error_message_known_defenses_and_edge_gaps(self) -> None:
        # Defense works for standard FinMind non-200 JSON status (402/400/500)
        with pytest.raises(InvalidEmptyResponseError):
            validate_stage_b_payload(
                "finmind_dividend",
                json.dumps(
                    {"status": 402, "msg": "Your requests exceed upper limit", "data": []}
                ).encode(),
            )
        # Defense works for TWSE error stat
        with pytest.raises(SchemaDriftError):
            validate_stage_b_payload(
                "twse_twt49u",
                json.dumps({"stat": "ERROR: system maintenance", "data": []}).encode(),
            )
        # Defense works for HTML error page under HTTP 200
        with pytest.raises(SchemaDriftError, match="HTML"):
            validate_stage_b_payload(
                "twse_twt49u", b"<!DOCTYPE html><html>503 Service Unavailable</html>"
            )

        # AUDIT-EXP002A6B-001 (P1): TPEx HTTP 200 with stat="error" and tables=[] is MISCLASSIFIED
        # as SUCCEEDED_EMPTY (authoritative empty!) because payload["stat"] is never checked
        tpex_err = validate_stage_b_payload(
            "tpex_exdailyq",
            json.dumps({"stat": "error", "msg": "service unavailable", "tables": []}).encode(),
        )
        assert tpex_err.status == RequestStatus.SUCCEEDED_EMPTY
        assert tpex_err.is_empty_authoritative is True

        # AUDIT-EXP002A6B-001 (P1): FinMind substring check `"success" not in msg.lower()` matches
        # negative messages like "not successful" / "unsuccessful"!
        fm_neg = validate_stage_b_payload(
            "finmind_dividend",
            json.dumps(
                {"status": 200, "msg": "request unsuccessful: backend timeout", "data": []}
            ).encode(),
        )
        assert fm_neg.status == RequestStatus.SUCCEEDED_EMPTY
        assert fm_neg.is_empty_authoritative is True

    def test_02_http_200_with_empty_response(self) -> None:
        # 0-byte and whitespace-only bodies rejected
        with pytest.raises(InvalidEmptyResponseError):
            validate_stage_b_payload("finmind_dividend", b"")
        with pytest.raises(InvalidEmptyResponseError):
            validate_stage_b_payload("twse_twt49u", b"   \n\t  ")
        # Empty JSON object `{}` rejected for all providers
        with pytest.raises(InvalidEmptyResponseError):
            validate_stage_b_payload("twse_twt49u", b"{}")
        with pytest.raises(SchemaDriftError):
            validate_stage_b_payload("tpex_exdailyq", b"{}")
        with pytest.raises(SchemaDriftError):
            validate_stage_b_payload("finmind_dividend", b"{}")

    def test_03_incorrect_symbol_response_not_detected_by_stage_b_validator(
        self, tmp_path: Path
    ) -> None:
        # AUDIT-EXP002A6B-002 (P1): validate_stage_b_payload has signature (dataset, raw_bytes) and
        # does NOT receive req.symbol, so a provider returning stock_id="9999" for data_id="2330"
        # is accepted and archived as SUCCEEDED_NON_EMPTY + COMPLETE coverage!
        union_csv = _write_mini_union(tmp_path / "union.csv")
        clock = _FakeClock()

        def wrong_sym_handler(call: dict[str, Any], n: int) -> RawHttpResponse:
            return RawHttpResponse(
                200,
                json.dumps(
                    {
                        "status": 200,
                        "msg": "success",
                        "data": [{"date": "2024-03-18", "stock_id": "9999"}],
                    }
                ).encode("utf-8"),
            )

        pipe = StageBAcquisitionPipeline(
            stage_b_dir=tmp_path / "sb",
            union_csv=union_csv,
            stage_a_dir=None,
            output_dir=tmp_path / "out",
            transport=_ScriptedTransport(wrong_sym_handler),
            max_retries=0,
            clock=clock,
            sleep_fn=clock.sleep,
        )
        pipe.dry_run(providers_filter=["finmind"])
        res = pipe.run(
            resume=False,
            request_ids=["finmind_dividend_2330"],
            providers_filter=["finmind"],
        )
        assert res["succeeded_non_empty"] == 1  # Defect: wrong symbol silently accepted!
        cov = json.loads(pipe.coverage_path.read_text(encoding="utf-8"))
        entry = next(e for e in cov["entries"] if e["request_id"] == "finmind_dividend_2330")
        assert entry["coverage_status"] == CoverageStatus.COMPLETE.value

    def test_04_incorrect_date_range_and_2026_holdout_leak_in_response_or_params(
        self, tmp_path: Path
    ) -> None:
        # AUDIT-EXP002A6B-002 (P1): Response containing 2026 holdout rows or out-of-window dates
        # is NOT rejected by validate_stage_b_payload (no date range validation on payload rows).
        union_csv = _write_mini_union(tmp_path / "union.csv")
        clock = _FakeClock()

        def holdout_2026_handler(call: dict[str, Any], n: int) -> RawHttpResponse:
            return RawHttpResponse(
                200,
                json.dumps(
                    {
                        "status": 200,
                        "msg": "success",
                        "data": [{"date": "2026-06-15", "stock_id": "2330"}],
                    }
                ).encode("utf-8"),
            )

        pipe = StageBAcquisitionPipeline(
            stage_b_dir=tmp_path / "sb",
            union_csv=union_csv,
            stage_a_dir=None,
            output_dir=tmp_path / "out",
            transport=_ScriptedTransport(holdout_2026_handler),
            max_retries=0,
            clock=clock,
            sleep_fn=clock.sleep,
        )
        pipe.dry_run(providers_filter=["finmind"])
        res = pipe.run(
            resume=False,
            request_ids=["finmind_dividend_2330"],
            providers_filter=["finmind"],
        )
        assert res["succeeded_non_empty"] == 1  # Defect: 2026 row archived without error!

        # AUDIT-EXP002A6B-006 (P2): validate_manifest_document checks outer start_date/end_date
        # but NOT query params start_date/end_date/startDate/endDate/d/ed.
        tampered_manifest = {
            "securities": [],
            "requests": [
                {
                    "request_id": "tampered_2026_params",
                    "dedup_key": "k_tampered",
                    "provider": "finmind",
                    "dataset": "finmind_dividend",
                    "endpoint_url": FINMIND_DATA_URL,
                    "params": {
                        "dataset": "TaiwanStockDividend",
                        "data_id": "2330",
                        "start_date": "2017-01-01",
                        "end_date": "2026-12-31",
                    },
                    "start_date": "2017-01-01",
                    "end_date": "2025-12-31",
                }
            ],
        }
        assert validate_manifest_document(tampered_manifest)["valid"] is True

    def test_05_truncated_json(self) -> None:
        with pytest.raises(SchemaDriftError, match="truncated"):
            validate_stage_b_payload(
                "finmind_dividend", b'{"status": 200, "msg": "success", "data": [{"date":'
            )
        with pytest.raises(SchemaDriftError, match="truncated"):
            validate_stage_b_payload("twse_twt49u", b'{"stat": "OK", "fields": ["a"], "data": [[')
        with pytest.raises(SchemaDriftError, match="truncated"):
            validate_stage_b_payload("tpex_exdailyq", b'{"tables": [{"data": [["113/01/02"')

    def test_06_07_08_invalid_gzip_corrupted_cache_and_sha256_mismatch(
        self, tmp_path: Path
    ) -> None:
        union_csv = _write_mini_union(tmp_path / "union.csv")
        clock = _FakeClock()
        transport = _ScriptedTransport(
            lambda call, n: RawHttpResponse(200, _valid_payload(call["url"], call["params"]))
        )
        pipe = StageBAcquisitionPipeline(
            stage_b_dir=tmp_path / "sb",
            union_csv=union_csv,
            stage_a_dir=None,
            output_dir=tmp_path / "out",
            transport=transport,
            max_retries=0,
            clock=clock,
            sleep_fn=clock.sleep,
        )
        pipe.dry_run(providers_filter=["finmind"])
        r0 = pipe.run(resume=False, providers_filter=["finmind"])
        assert r0["failed"] == 0

        gz_files = sorted((tmp_path / "sb" / "raw" / "finmind_dividend").glob("*.json.gz"))
        assert len(gz_files) >= 3

        # 6. Invalid gzip bytes
        gz_files[0].write_bytes(b"NOT_A_VALID_GZIP_STREAM_0123456789")
        # 7. Valid gzip wrapping corrupted JSON (corrupted cache)
        gz_files[1].write_bytes(gzip.compress(b'{"status": 200, "msg": "success", "data": [BROKEN'))
        # 8. Valid gzip wrapping valid schema JSON with different content (SHA-256 mismatch)
        gz_files[2].write_bytes(
            gzip.compress(json.dumps({"status": 200, "msg": "success", "data": []}).encode())
        )

        val_bad = pipe.validate()
        assert val_bad["valid"] is False
        assert val_bad["corrupt_cached_files"] == 3
        assert any("Corrupt gzip" in e for e in val_bad["errors"])
        assert any("SHA-256 mismatch" in e for e in val_bad["errors"])

        # Resume detects all 3 corruptions, quarantines them, and refetches cleanly
        r_fix = pipe.run(resume=True, providers_filter=["finmind"])
        assert r_fix["quarantined_and_refetched"] == 3
        assert r_fix["requests_executed"] == 3
        assert len(list((tmp_path / "sb" / "quarantine").glob("*.corrupt.gz"))) == 3
        assert pipe.validate()["valid"] is True

    def test_09_provider_schema_drift_row0_vs_row1_and_twtb8u_min_cols(self) -> None:
        # Row 0 schema drift is caught for FinMind / TPEx / TWSE TWT49U & TWTAUU
        with pytest.raises(SchemaDriftError):
            validate_stage_b_payload(
                "finmind_dividend",
                json.dumps({"status": 200, "msg": "success", "data": [{"wrong": 1}]}).encode(),
            )
        with pytest.raises(SchemaDriftError):
            validate_stage_b_payload("tpex_exdailyq", json.dumps({"aaData": []}).encode())
        with pytest.raises(SchemaDriftError):
            validate_stage_b_payload(
                "twse_twt49u",
                json.dumps(
                    {"stat": "OK", "fields": ["a", "b"], "data": [["only_2_cols", "x"]]}
                ).encode(),
            )

        # AUDIT-EXP002A6B-005 (P2): Only data[0] is inspected; malformed rows at index >= 1 pass!
        drifted_row1 = validate_stage_b_payload(
            "finmind_dividend",
            json.dumps(
                {
                    "status": 200,
                    "msg": "success",
                    "data": [
                        {"date": "2024-03-18", "stock_id": "2330"},
                        {"missing_all_keys": True},
                        "corrupt_non_dict_row",
                    ],
                }
            ).encode(),
        )
        assert drifted_row1.status == RequestStatus.SUCCEEDED_NON_EMPTY
        assert drifted_row1.row_count == 3

        # AUDIT-EXP002A6B-005 (P2): twse_twtb8u enforces min_cols=1 despite 9 real columns!
        drifted_twtb8u = validate_stage_b_payload(
            "twse_twtb8u",
            json.dumps({"stat": "OK", "fields": ["only_one"], "data": [["x"]]}).encode(),
        )
        assert drifted_twtb8u.status == RequestStatus.SUCCEEDED_NON_EMPTY

    def test_10_http_429_retry_after_numeric_vs_http_date_and_402_json_body(
        self, tmp_path: Path
    ) -> None:
        union_csv = _write_mini_union(tmp_path / "union.csv")

        # 10a. Numeric Retry-After honored on HTTP 429
        clk1 = _FakeClock()
        attempts_1 = {"n": 0}

        def h_429_num(call: dict[str, Any], n: int) -> RawHttpResponse:
            attempts_1["n"] += 1
            if attempts_1["n"] == 1:
                return RawHttpResponse(429, b"rate limited", headers={"Retry-After": "25"})
            return RawHttpResponse(200, _valid_payload(call["url"], call["params"]))

        p1 = StageBAcquisitionPipeline(
            stage_b_dir=tmp_path / "sb1",
            union_csv=union_csv,
            stage_a_dir=None,
            output_dir=tmp_path / "out1",
            transport=_ScriptedTransport(h_429_num),
            max_retries=2,
            backoff_base_seconds=1.0,
            clock=clk1,
            sleep_fn=clk1.sleep,
        )
        p1.dry_run(providers_filter=["finmind"])
        r1 = p1.run(resume=False, max_requests=1, providers_filter=["finmind"])
        assert r1["succeeded_non_empty"] == 1
        assert clk1.sleeps == [25.0]

        # 10b. AUDIT-EXP002A6B-007 (P2): HTTP 200 with FinMind JSON status=402 quota exhaustion
        # does NOT retry (immediately fails after 1 attempt) because validate_stage_b_payload raises
        # non-retryable InvalidEmptyResponseError instead of TransportError(retryable=True).
        clk2 = _FakeClock()
        p2 = StageBAcquisitionPipeline(
            stage_b_dir=tmp_path / "sb2",
            union_csv=union_csv,
            stage_a_dir=None,
            output_dir=tmp_path / "out2",
            transport=_ScriptedTransport(
                lambda call, n: RawHttpResponse(
                    200,
                    json.dumps(
                        {"status": 402, "msg": "Your requests exceed upper limit", "data": []}
                    ).encode(),
                )
            ),
            max_retries=3,
            backoff_base_seconds=1.0,
            clock=clk2,
            sleep_fn=clk2.sleep,
        )
        p2.dry_run(providers_filter=["finmind"])
        r2 = p2.run(resume=False, max_requests=1, providers_filter=["finmind"])
        assert r2["failed"] == 1
        st2 = next(iter(p2._load_state().values()))
        assert st2["attempts"] == 1  # Zero retries despite max_retries=3!

    def test_11_12_13_interrupted_download_partial_write_and_restart_resume(
        self, tmp_path: Path
    ) -> None:
        union_csv = _write_mini_union(tmp_path / "union.csv")
        clock = _FakeClock()

        # 11. Interrupted download (KeyboardInterrupt) + clean resume
        interrupted = {"flag": False}

        def h_interrupt(call: dict[str, Any], n: int) -> RawHttpResponse:
            if n == 3 and not interrupted["flag"]:
                interrupted["flag"] = True
                raise KeyboardInterrupt("simulated SIGTERM/SIGINT")
            return RawHttpResponse(200, _valid_payload(call["url"], call["params"]))

        p = StageBAcquisitionPipeline(
            stage_b_dir=tmp_path / "sb_int",
            union_csv=union_csv,
            stage_a_dir=None,
            output_dir=tmp_path / "out_int",
            transport=_ScriptedTransport(h_interrupt),
            max_retries=0,
            clock=clock,
            sleep_fn=clock.sleep,
        )
        p.dry_run(providers_filter=["finmind"])
        r1 = p.run(resume=False, providers_filter=["finmind"])
        assert r1["interrupted"] is True
        assert r1["succeeded_non_empty"] == 2
        r2 = p.run(resume=True, providers_filter=["finmind"])
        assert r2["interrupted"] is False
        assert r2["cache_reused"] == 2
        assert r2["failed"] == 0
        assert p.validate()["valid"] is True

        # 12. AUDIT-EXP002A6B-003 (P1): Partial write (truncated JSONL line without trailing '\n')
        # in fetch_state.jsonl concatenates with and CORRUPTS the next resumed record on append!
        p_pw = StageBAcquisitionPipeline(
            stage_b_dir=tmp_path / "sb_pw",
            union_csv=union_csv,
            stage_a_dir=None,
            output_dir=tmp_path / "out_pw",
            transport=_ScriptedTransport(
                lambda call, n: RawHttpResponse(200, _valid_payload(call["url"], call["params"]))
            ),
            max_retries=0,
            clock=clock,
            sleep_fn=clock.sleep,
        )
        p_pw.dry_run(providers_filter=["finmind"])
        p_pw.run(resume=False, max_requests=2, providers_filter=["finmind"])
        # Simulate crash leaving partial line without newline
        with p_pw.state_path.open("a", encoding="utf-8") as fh:
            fh.write('{"request_id": "finmind_dividend_2887I", "status": "SUCCEEDED')
        # Resume executes 1 request and appends directly onto the corrupted trailing line!
        p_pw.run(resume=True, max_requests=1, providers_filter=["finmind"])
        reloaded = p_pw._load_state()
        # The 3rd request succeeded on HTTP + wrote raw .json.gz, yet is LOST from _load_state()!
        assert len(reloaded) == 2

        # 13. AUDIT-EXP002A6B-004 (P1): Restart (`resume=False`) does NOT truncate JSONL,
        # causing provider_coverage.json and status() to diverge when max_requests < total.
        p_rs = StageBAcquisitionPipeline(
            stage_b_dir=tmp_path / "sb_rs",
            union_csv=union_csv,
            stage_a_dir=None,
            output_dir=tmp_path / "out_rs",
            transport=_ScriptedTransport(
                lambda call, n: RawHttpResponse(200, _valid_payload(call["url"], call["params"]))
            ),
            max_retries=0,
            clock=clock,
            sleep_fn=clock.sleep,
        )
        p_rs.dry_run(providers_filter=["finmind"])
        p_rs.run(resume=False, providers_filter=["finmind"])  # complete all requests
        total_fm = p_rs.status()["total_requests"]
        p_rs.run(resume=False, max_requests=1, providers_filter=["finmind"])  # restart with 1
        cov_after = json.loads(p_rs.coverage_path.read_text(encoding="utf-8"))["summary"]
        status_after = p_rs.status()
        # provider_coverage.json says COMPLETE=1/NOT_FETCHED=N-1, while status() says N!
        assert cov_after.get("COMPLETE") == 1
        assert cov_after.get("NOT_FETCHED") == total_fm - 1
        assert status_after["completed_requests"] == total_fm

    def test_14_duplicate_requests_deduplication_and_manifest_guard(self, tmp_path: Path) -> None:
        # Duplicate symbols in union CSV are deduplicated cleanly in scope & manifest
        union_csv = _write_mini_union(
            tmp_path / "dup_union.csv",
            [
                ("0050", True),
                ("0050", True),
                ("2330", False),
                ("2330", False),
            ],
        )
        scope = load_stage_b_scope(union_csv, stage_a_dir=None)
        assert scope.constituent_count == 1
        assert scope.benchmark_count == 1
        manifest = build_stage_b_manifest(scope)
        assert validate_manifest_document(manifest)["valid"] is True
        assert len({r["request_id"] for r in manifest["requests"]}) == len(manifest["requests"])

        # Injected duplicate request_id or dedup_key is rejected by validate_manifest_document
        r = manifest["requests"][0]
        bad = validate_manifest_document({"securities": [], "requests": [r, r]})
        assert bad["valid"] is False
        assert any("Duplicate request_id" in e for e in bad["errors"])
        assert any("Duplicate dedup_key" in e for e in bad["errors"])

    def test_15_stale_manifest_not_detected_after_union_or_filter_change(
        self, tmp_path: Path
    ) -> None:
        # AUDIT-EXP002A6B-008 (P2): _load_or_build_manifest(rebuild=False) reuses an existing
        # manifest unconditionally without checking union_csv SHA-256, include_optional_settlement,
        # or whether the cached manifest was built with a narrower providers_filter!
        union_csv = _write_mini_union(tmp_path / "union.csv")
        clock = _FakeClock()
        p = StageBAcquisitionPipeline(
            stage_b_dir=tmp_path / "sb_stale",
            union_csv=union_csv,
            stage_a_dir=None,
            output_dir=tmp_path / "out_stale",
            transport=_ScriptedTransport(
                lambda call, n: RawHttpResponse(200, _valid_payload(call["url"], call["params"]))
            ),
            max_retries=0,
            clock=clock,
            sleep_fn=clock.sleep,
        )
        # First dry_run with narrow provider filter writes partial 19-request manifest
        p.dry_run(providers_filter=["twse"])
        assert p.status()["total_requests"] == 19

        # Union CSV is updated with a brand-new constituent 2317
        _write_mini_union(
            union_csv,
            [
                ("0050", True),
                ("2330", False),
                ("2317", False),
            ],
        )
        # Subsequent run(resume=True) silently runs the stale 19-request TWSE manifest!
        res = p.run(resume=True)
        assert res["target_requests"] == 19

    def test_16_provider_authentication_failure_401_403_and_token_redaction(
        self, tmp_path: Path
    ) -> None:
        secret = "FINMIND_AUDIT_SECRET_TOKEN_XYZ_999"
        union_csv = _write_mini_union(tmp_path / "union.csv")
        clock = _FakeClock()

        for http_code in (401, 403):
            sb_dir = tmp_path / f"sb_auth_{http_code}"
            p = StageBAcquisitionPipeline(
                stage_b_dir=sb_dir,
                union_csv=union_csv,
                stage_a_dir=None,
                output_dir=tmp_path / f"out_auth_{http_code}",
                finmind_token=secret,
                transport=_ScriptedTransport(
                    lambda call, n, code=http_code: RawHttpResponse(
                        code,
                        json.dumps({"status": code, "msg": f"Invalid token {secret}"}).encode(),
                    )
                ),
                max_retries=2,
                clock=clock,
                sleep_fn=clock.sleep,
            )
            p.dry_run(providers_filter=["finmind"])
            res = p.run(resume=False, max_requests=1, providers_filter=["finmind"])
            assert res["failed"] == 1
            st = next(iter(p._load_state().values()))
            assert st["status"] == RequestStatus.FAILED.value
            assert st["http_status"] == http_code
            assert st["attempts"] == 1  # Does NOT waste retries on 401/403
            assert st["is_empty_authoritative"] is False
            # Token never leaked to any disk artifact
            for fp in sb_dir.rglob("*"):
                if fp.is_file():
                    assert secret.encode("utf-8") not in fp.read_bytes()


# =============================================================================
# Section 3: Coverage Correctness Tests (All 8 Required Scenarios)
# =============================================================================


class TestCoverageCorrectness:
    """Verify unfetched/failed/quarantined data never silently imply no corporate actions."""

    def test_01_never_fetched_and_02_partial_fetch_and_03_failed_requests(
        self, tmp_path: Path
    ) -> None:
        union_csv = _write_mini_union(tmp_path / "union.csv")
        clock = _FakeClock()

        def mixed_handler(call: dict[str, Any], n: int) -> RawHttpResponse:
            if call["params"].get("data_id") == "0050":
                return RawHttpResponse(500, b"internal server error")
            return RawHttpResponse(200, _valid_payload(call["url"], call["params"]))

        p = StageBAcquisitionPipeline(
            stage_b_dir=tmp_path / "sb_cov",
            union_csv=union_csv,
            stage_a_dir=None,
            output_dir=tmp_path / "out_cov",
            transport=_ScriptedTransport(mixed_handler),
            max_retries=0,
            clock=clock,
            sleep_fn=clock.sleep,
        )
        p.dry_run(providers_filter=["finmind"])
        # Fetch only first 2 requests (split + 0050 dividend fails), leaving rest NOT_FETCHED
        p.run(resume=False, max_requests=2, providers_filter=["finmind"])

        cov = json.loads(p.coverage_path.read_text(encoding="utf-8"))
        by_id = {e["request_id"]: e for e in cov["entries"]}

        # 1. Never fetched -> NOT_FETCHED (never COMPLETE, is_empty_authoritative=False)
        assert by_id["finmind_dividend_2330"]["request_status"] == RequestStatus.NOT_FETCHED.value
        assert by_id["finmind_dividend_2330"]["coverage_status"] == CoverageStatus.NOT_FETCHED.value
        assert by_id["finmind_dividend_2330"]["is_empty_authoritative"] is False

        # 2. Failed request -> FAILED (never COMPLETE, is_empty_authoritative=False)
        assert by_id["finmind_dividend_0050"]["request_status"] == RequestStatus.FAILED.value
        assert by_id["finmind_dividend_0050"]["coverage_status"] == CoverageStatus.FAILED.value
        assert by_id["finmind_dividend_0050"]["is_empty_authoritative"] is False

        # 3. Partial fetch across dataset: some COMPLETE, some FAILED, rest NOT_FETCHED
        assert cov["summary"].get("COMPLETE", 0) == 1
        assert cov["summary"].get("FAILED", 0) == 1
        assert cov["summary"].get("NOT_FETCHED", 0) == len(cov["entries"]) - 2

        # AUDIT-EXP002A6B-009 (P1): pipeline.validate() returns valid=True even when requests are
        # FAILED or NOT_FETCHED (validate only checks SHA-256 of SUCCEEDED files, NOT readiness!).
        assert p.validate()["valid"] is True

    def test_04_valid_empty_response_vs_non_authoritative_empty(self) -> None:
        ts = datetime(2025, 12, 31, 18, 0, tzinfo=TAIPEI_TZ)

        # Authoritative empty (COMPLETE, row_count=0, is_empty_authoritative=True)
        auth_empty = CoverageRecord(
            dataset="corporate_actions",
            symbol="2887I",
            start_date=date(2025, 7, 24),
            end_date=date(2025, 12, 31),
            provider="finmind",
            capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
            status=CoverageStatus.COMPLETE,
            row_count=0,
            is_empty_authoritative=True,
            retrieved_at=ts,
        )
        assess_ok = evaluate_symbol_coverage(
            [auth_empty],
            dataset="corporate_actions",
            symbol="2887I",
            required_start=date(2025, 7, 24),
            required_end=date(2025, 12, 31),
            required_capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
        )
        assert assess_ok.status == CoverageStatus.COMPLETE
        assert assess_ok.is_complete is True

        # Non-authoritative empty -> MUST NOT be COMPLETE (returns UNKNOWN)
        non_auth_empty = CoverageRecord(
            dataset="corporate_actions",
            symbol="2887I",
            start_date=date(2025, 7, 24),
            end_date=date(2025, 12, 31),
            provider="finmind",
            capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
            status=CoverageStatus.COMPLETE,
            row_count=0,
            is_empty_authoritative=False,
            retrieved_at=ts,
        )
        assess_bad = evaluate_symbol_coverage(
            [non_auth_empty],
            dataset="corporate_actions",
            symbol="2887I",
            required_start=date(2025, 7, 24),
            required_end=date(2025, 12, 31),
            required_capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
        )
        assert assess_bad.status == CoverageStatus.UNKNOWN
        assert assess_bad.is_complete is False

    def test_05_missing_historical_intervals_and_06_incorrect_provider_capability(self) -> None:
        ts = datetime(2025, 12, 31, 18, 0, tzinfo=TAIPEI_TZ)

        # 5. Missing historical interval (2017-2020 + 2022-2025 covered, 2021 missing) -> PARTIAL
        recs_gap = [
            CoverageRecord(
                dataset="corporate_actions",
                symbol="2330",
                start_date=date(2017, 1, 1),
                end_date=date(2020, 12, 31),
                provider="finmind",
                capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
                status=CoverageStatus.COMPLETE,
                row_count=8,
                is_empty_authoritative=False,
                retrieved_at=ts,
            ),
            CoverageRecord(
                dataset="corporate_actions",
                symbol="2330",
                start_date=date(2022, 1, 1),
                end_date=date(2025, 12, 31),
                provider="finmind",
                capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
                status=CoverageStatus.COMPLETE,
                row_count=16,
                is_empty_authoritative=False,
                retrieved_at=ts,
            ),
        ]
        assess_gap = evaluate_symbol_coverage(
            recs_gap,
            dataset="corporate_actions",
            symbol="2330",
            required_start=date(2017, 1, 1),
            required_end=date(2025, 12, 31),
            required_capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
        )
        assert assess_gap.status == CoverageStatus.PARTIAL
        assert assess_gap.missing_intervals == ((date(2021, 1, 1), date(2021, 12, 31)),)
        assert assess_gap.covers_interval(date(2020, 12, 31), date(2022, 1, 3)) is False

        # 6a. Partial capabilities (dividends only, missing splits & capred) -> PARTIAL
        rec_partial_cap = CoverageRecord(
            dataset="corporate_actions",
            symbol="2330",
            start_date=date(2017, 1, 1),
            end_date=date(2025, 12, 31),
            provider="finmind",
            capabilities=("CASH_DIVIDEND", "STOCK_DIVIDEND"),
            status=CoverageStatus.COMPLETE,
            row_count=30,
            is_empty_authoritative=False,
            retrieved_at=ts,
        )
        assess_cap = evaluate_symbol_coverage(
            [rec_partial_cap],
            dataset="corporate_actions",
            symbol="2330",
            required_start=date(2017, 1, 1),
            required_end=date(2025, 12, 31),
            required_capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
        )
        assert assess_cap.status == CoverageStatus.PARTIAL
        assert set(assess_cap.missing_capabilities) == {
            "CAPITAL_REDUCTION",
            "REVERSE_SPLIT",
            "RIGHTS_ISSUE",
            "STOCK_SPLIT",
        }

        # 6b. AUDIT-EXP002A6B-010 (P1): Market-scoped exchange bulk record (`twse_twtauu`,
        # security_role="ALL_TWSE", symbol=None) has NO market field in CoverageRecord.
        # If bridged directly with symbol=None, evaluate_symbol_coverage FALSELY marks TPEx
        # stock 6488 COMPLETE for CAPITAL_REDUCTION despite TWTAUU covering ZERO TPEx!
        twse_bulk_capred = CoverageRecord(
            dataset="corporate_actions",
            symbol=None,
            start_date=date(2017, 1, 1),
            end_date=date(2025, 12, 31),
            provider="twse",
            capabilities=("CAPITAL_REDUCTION",),
            status=CoverageStatus.COMPLETE,
            row_count=242,
            is_empty_authoritative=False,
            retrieved_at=ts,
        )
        false_tpex = evaluate_symbol_coverage(
            [twse_bulk_capred],
            dataset="corporate_actions",
            symbol="6488",  # TPEx stock!
            required_start=date(2017, 1, 1),
            required_end=date(2025, 12, 31),
            required_capabilities=("CAPITAL_REDUCTION",),
        )
        assert false_tpex.status == CoverageStatus.COMPLETE  # Cross-market false coverage!

    def test_07_quarantined_data_coverage_and_validate_blind_spot(self, tmp_path: Path) -> None:
        union_csv = _write_mini_union(tmp_path / "union.csv")
        clock = _FakeClock()
        p = StageBAcquisitionPipeline(
            stage_b_dir=tmp_path / "sb_q",
            union_csv=union_csv,
            stage_a_dir=None,
            output_dir=tmp_path / "out_q",
            transport=_ScriptedTransport(
                lambda call, n: RawHttpResponse(200, _valid_payload(call["url"], call["params"]))
            ),
            max_retries=0,
            clock=clock,
            sleep_fn=clock.sleep,
        )
        p.dry_run(providers_filter=["finmind"])
        p.run(resume=False, providers_filter=["finmind"])

        # Corrupt one file, then run resume with max_requests=0 so it quarantines without refetching
        gz = sorted((tmp_path / "sb_q" / "raw" / "finmind_dividend").glob("*.json.gz"))[0]
        gz.write_bytes(b"CORRUPTED_BINARY_PAYLOAD")
        p.run(resume=True, max_requests=0, providers_filter=["finmind"])

        cov = json.loads(p.coverage_path.read_text(encoding="utf-8"))
        q_entries = [
            e for e in cov["entries"] if e["request_status"] == RequestStatus.QUARANTINED.value
        ]
        assert len(q_entries) == 1
        # Quarantined entry is NOT marked COMPLETE (mapped to FAILED)
        assert q_entries[0]["coverage_status"] == CoverageStatus.FAILED.value
        assert q_entries[0]["is_empty_authoritative"] is False
        # AUDIT-EXP002A6B-009 (P1): validate() skips QUARANTINED entries and returns valid=True!
        assert p.validate()["valid"] is True

    def test_08_incomplete_settlement_dependency_coverage(self) -> None:
        # 2888 -> 0.6720*2887 + 0.175*2887I requires BOTH 2887 and 2887I to be COMPLETE.
        # If 2887 is COMPLETE but 2887I is NOT_FETCHED or FAILED, settlement is NOT complete.
        ts = datetime(2025, 12, 31, 18, 0, tzinfo=TAIPEI_TZ)
        records = [
            CoverageRecord(
                dataset="corporate_actions",
                symbol="2887",
                start_date=date(2017, 1, 1),
                end_date=date(2025, 12, 31),
                provider="finmind",
                capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
                status=CoverageStatus.COMPLETE,
                row_count=9,
                is_empty_authoritative=False,
                retrieved_at=ts,
            ),
            CoverageRecord(
                dataset="corporate_actions",
                symbol="2887I",
                start_date=date(2025, 7, 24),
                end_date=date(2025, 12, 31),
                provider="finmind",
                capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
                status=CoverageStatus.FAILED,
                row_count=0,
                is_empty_authoritative=False,
                retrieved_at=ts,
            ),
        ]
        assess_2887 = evaluate_symbol_coverage(
            records,
            dataset="corporate_actions",
            symbol="2887",
            required_start=date(2017, 1, 1),
            required_end=date(2025, 12, 31),
            required_capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
        )
        assess_2887i = evaluate_symbol_coverage(
            records,
            dataset="corporate_actions",
            symbol="2887I",
            required_start=date(2025, 7, 24),
            required_end=date(2025, 12, 31),
            required_capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
        )
        assert assess_2887.is_complete is True
        assert assess_2887i.status == CoverageStatus.FAILED
        assert assess_2887i.is_complete is False

        # Verify manifest explicitly models mandatory vs optional settlement dependencies
        manifest = json.loads(_PROD_MANIFEST_PATH.read_text(encoding="utf-8"))
        req_maps = {
            m["terminated_symbol"]: m
            for m in manifest["settlement_dependencies"]["required_mappings"]
        }
        assert req_maps["2448"]["all_successors_in_stage_b_scope"] is True
        assert req_maps["2888"]["all_successors_in_stage_b_scope"] is True
        assert req_maps["2888"]["required_2887I_window"]["stage_a_missing_sessions"] == 0


# =============================================================================
# Section 4: Financial Data Readiness & Normalization Sufficiency Tests
# =============================================================================


class TestFinancialDataReadiness:
    """Verify what Stage B raw feeds can and cannot support for downstream TRI/normalization."""

    def test_cash_dividend_missing_announcement_time_dropped_by_pit_dedup(self) -> None:
        # Real FinMind ETF dividend rows (e.g., 0050) have empty AnnouncementDate/AnnouncementTime!
        # FinMindProvider._parse_dividends emits available_at=NaT; deduplicate drops it
        # DROPS completely (AUDIT-1.2B-002)!
        rows_0050 = [
            {
                "date": "2024-07-16",
                "stock_id": "0050",
                "year": "113",
                "CashEarningsDistribution": 1.0,
                "CashStatutorySurplus": 0.0,
                "CashExDividendTradingDate": "2024-07-16",
                "CashDividendPaymentDate": "2024-08-09",
                "StockEarningsDistribution": 0.0,
                "StockStatutorySurplus": 0.0,
                "StockExDividendTradingDate": "",
                "AnnouncementDate": "",
                "AnnouncementTime": "",
            }
        ]
        parsed = FinMindProvider._parse_dividends(rows_0050)
        assert len(parsed) == 1
        assert parsed.loc[0, "validation_status"] == CorporateActionValidationStatus.VERIFIED.value
        assert pd.isna(parsed.loc[0, "available_at"])

        # AUDIT-EXP002A6B-011 (P1): Without an explicit PIT availability resolution rule from
        # official TWSE/TPEx ex-dividend schedules, deduplicate_corporate_actions drops 100% of
        # 0050 cash dividends (and all splits/capreds that have available_at=NaT)!
        deduped = deduplicate_corporate_actions(
            parsed, as_of=datetime(2025, 12, 31, 18, 0, tzinfo=TAIPEI_TZ)
        )
        assert len(deduped) == 0

    def test_non_integer_par_value_change_6548_flagged_unsupported_missing_terms(self) -> None:
        # Real 6548 (TPEx) par change on 2022-09-05: 90.6 -> 36.24 (2.5x: TWD 1.0 -> 0.4)
        ev_type, ratio, status = infer_split_ratio_from_reference_prices(90.6, 36.24, "面額變更")
        assert ev_type == "STOCK_SPLIT"
        # Integer-only inference refuses 2.5x safely, marking UNSUPPORTED_MISSING_TERMS
        assert ratio is None
        assert status == CorporateActionValidationStatus.UNSUPPORTED_MISSING_TERMS.value

        # Contrast integer splits: 0050 4-for-1 (188.65->47.16) & 2327 4-for-1 (546->136.5)
        _, r_0050, s_0050 = infer_split_ratio_from_reference_prices(188.65, 47.16, "分割")
        assert r_0050 == 4.0
        assert s_0050 == CorporateActionValidationStatus.INFERRED_FROM_REFERENCE_PRICE.value

        _, r_2327, s_2327 = infer_split_ratio_from_reference_prices(546.0, 136.5, "面額變更")
        assert r_2327 == 4.0
        assert s_2327 == CorporateActionValidationStatus.INFERRED_FROM_REFERENCE_PRICE.value

    def test_capital_reduction_and_rights_issue_not_directly_calculable_from_stage_b_raw(
        self,
    ) -> None:
        # Capital reduction from FinMind/TWTAUU lacks explicit share_ratio & cash_return
        capred_rows = [
            {
                "date": "2024-08-26",
                "stock_id": "3481",
                "ClosingPriceonTheLastTradingDay": 14.55,
                "PostReductionReferencePrice": 15.17,
                "ReasonforCapitalReduction": "Cash refund",
            }
        ]
        parsed_cap = FinMindProvider._parse_capital_reductions(capred_rows)
        assert len(parsed_cap) == 1
        assert (
            parsed_cap.loc[0, "validation_status"]
            == CorporateActionValidationStatus.UNSUPPORTED_MISSING_TERMS.value
        )
        assert pd.isna(parsed_cap.loc[0, "cash_per_old_share"])
        assert pd.isna(parsed_cap.loc[0, "shares_after_per_old_share"])

        # Rights issue parsed as UNSUPPORTED_EVENT_TYPE (preserved, never silently dropped)
        rights_rows = [
            {
                "date": "2019-09-15",
                "stock_id": "2888",
                "year": "不適用",
                "CashEarningsDistribution": 0.0,
                "CashStatutorySurplus": 0.0,
                "CashExDividendTradingDate": "",
                "StockEarningsDistribution": 0.0,
                "StockStatutorySurplus": 0.0,
                "StockExDividendTradingDate": "2019-09-09",
                "TotalNumberOfCashCapitalIncrease": 75_000_000.0,
                "CashIncreaseSubscriptionRate": 0.460087991,
                "CashIncreaseSubscriptionpRrice": 45.0,
                "AnnouncementDate": "2019-09-02",
                "AnnouncementTime": "11:53:14",
            }
        ]
        parsed_rights = FinMindProvider._parse_dividends(rights_rows)
        assert len(parsed_rights) == 1
        assert parsed_rights.loc[0, "event_type"] == "RIGHTS_ISSUE"
        assert (
            parsed_rights.loc[0, "validation_status"]
            == CorporateActionValidationStatus.UNSUPPORTED_EVENT_TYPE.value
        )

    def test_stock_dividend_par_value_ambiguity_and_security_master_gaps(self) -> None:
        # Stock dividend with unresolved historical par change MUST NOT assume current par!
        ratio, status, note = convert_stock_dividend_twd_to_share_ratio(
            1.0, par_value_twd=2.5, has_unresolved_par_change=True
        )
        assert pd.isna(ratio)
        assert status == CorporateActionValidationStatus.UNSUPPORTED_MISSING_TERMS.value
        assert "ambiguous_historical_par_change" in note

        # Read-only verification against real Stage A security_master:
        # Non-10 TWD par stocks & missing-par delisted/TPEx stocks exist in the 963 Stage B scope!
        if _SECURITY_MASTER_PATH.is_file() and DEFAULT_UNION_CSV.is_file():
            sm = pd.read_parquet(_SECURITY_MASTER_PATH)
            sm["symbol"] = sm["symbol"].astype(str).str.strip()
            union_df = pd.read_csv(DEFAULT_UNION_CSV, dtype={"symbol": str})
            scope_syms = set(union_df["symbol"].astype(str).str.strip()) | {"2887I"}
            sm_u = sm[sm["symbol"].isin(scope_syms)]
            par_by_sym = sm_u.groupby("symbol")["par_value_twd"].apply(
                lambda s: s.dropna().unique().tolist()
            )
            non_10 = {k: v for k, v in par_by_sym.items() if any(x != 10.0 for x in v)}
            missing_par = [s for s in scope_syms if not par_by_sym.get(s, [])]
            assert len(non_10) >= 10, "Expected non-10 TWD par stocks in 963 scope"
            assert len(missing_par) >= 20, "Expected missing-par delisted/TPEx stocks in 963 scope"

    def test_terminal_event_revisions_csv_preserves_versioned_pit_history(self) -> None:
        assert _TERMINAL_REVISIONS_PATH.is_file()
        rev_df = pd.read_csv(_TERMINAL_REVISIONS_PATH, dtype={"symbol": str})
        assert len(rev_df) == 49
        assert rev_df["symbol"].nunique() == 24
        # 2888 has 3-revision PIT sequence (rev 1: 0.6022 -> rev 2: +2887I -> rev 3)
        r2888 = rev_df[rev_df["symbol"] == "2888"].sort_values("revision")
        assert len(r2888) >= 3
        assert list(r2888["revision"]) == list(range(1, len(r2888) + 1))
        assert r2888["available_at"].notna().all()

    def test_downloaded_official_bulk_raw_archives_read_only_sha256_and_date_integrity(
        self,
    ) -> None:
        # Pure read-only check on official bulk files (already completed by Session A).
        # Never writes, modifies, or deletes anything in data/exp002a_stage_b/.
        state_path = DEFAULT_STAGE_B_DIR / "state" / "fetch_state.jsonl"
        raw_dir = DEFAULT_STAGE_B_DIR / "raw"
        if not state_path.is_file():
            pytest.skip("No Session A fetch_state.jsonl present yet")

        latest: dict[str, dict[str, Any]] = {}
        for ln in state_path.read_text(encoding="utf-8").splitlines():
            if not ln.strip():
                continue
            try:
                rec = json.loads(ln)
            except json.JSONDecodeError:
                continue
            rid = str(rec.get("request_id", ""))
            if rid:
                latest[rid] = rec

        official_datasets = {"twse_twt49u", "twse_twtauu", "twse_twtb8u", "tpex_exdailyq"}
        checked = 0
        for rid, rec in latest.items():
            if rec.get("dataset") not in official_datasets:
                continue
            if rec.get("status") not in (
                RequestStatus.SUCCEEDED_NON_EMPTY.value,
                RequestStatus.SUCCEEDED_EMPTY.value,
            ):
                continue
            gz_path = raw_dir / str(rec["dataset"]) / f"{rid}.json.gz"
            assert gz_path.is_file(), f"Missing raw archive for {rid}"
            raw_bytes = gzip.decompress(gz_path.read_bytes())
            assert hashlib.sha256(raw_bytes).hexdigest() == rec["sha256"]
            res = validate_stage_b_payload(str(rec["dataset"]), raw_bytes)
            assert res.status.value == rec["status"]
            assert res.row_count == rec["row_count"]
            checked += 1

        # All 28 official bulk requests verified if completed
        if checked > 0:
            assert checked <= 28
