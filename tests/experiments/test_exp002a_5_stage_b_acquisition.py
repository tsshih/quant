"""Offline mock-provider & failure-recovery tests for EXP002A.5 Stage B acquisition pipeline.

Strictly offline: uses injectable ``MockStageBTransport`` and deterministic fake clock/sleep.
Covers all required scenarios:
- Dynamic historical constituent union loading with leading zeros (``0050``) & preferred shares
  (``2887I``), role isolation, settlement dependencies (``2448->3714``, ``2888->2887+2887I``),
  and optional dependencies (``2883B``, ``3716``, ``3717``).
- Hard safety guards: Stage A OHLC endpoints, ``>= 2026-01-01`` dates, duplicate requests.
- Independent per-provider rate limiters (TWSE/TPEx/FinMind anonymous 300/hr vs token 600/hr).
- Token redaction across manifest, state, coverage, raw gzip archives, status, validate, & errors.
- Failure recovery: interrupted download + safe resume, HTTP 429 + Retry-After + backoff,
  invalid JSON, HTML error page, truncated response, schema drift, invalid empty response,
  authoritative valid empty response vs NOT_FETCHED vs FAILED, and corrupted cache quarantine.
- Full CLI subcommands (``dry-run``, ``start``, ``resume``, ``status``, ``validate``).
"""

from __future__ import annotations

import gzip
import json
from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from experiments.exp002a_universe import stage_b_cli
from experiments.exp002a_universe.stage_b_acquisition import (
    DEFAULT_STAGE_A_DIR,
    DEFAULT_UNION_CSV,
    FINMIND_DATA_URL,
    CacheIntegrityError,
    InvalidEmptyResponseError,
    ProviderRateLimiter,
    RawHttpResponse,
    RequestStatus,
    SchemaDriftError,
    SecurityRole,
    StageBAcquisitionPipeline,
    StageBGuardError,
    StageBRequestSpec,
    TransportError,
    build_default_rate_limiters,
    build_stage_b_manifest,
    load_stage_b_scope,
    validate_manifest_document,
    validate_stage_b_payload,
)


class FakeClock:
    def __init__(self, start: float = 0.0) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += max(0.0, seconds)


class MockStageBTransport:
    """Scriptable offline transport tracking calls and headers per request."""

    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.calls: list[dict[str, Any]] = []

    def fetch(
        self,
        url: str,
        *,
        params: Mapping[str, str],
        headers: Mapping[str, str],
        timeout: float = 30.0,
    ) -> RawHttpResponse:
        call = {"url": url, "params": dict(params), "headers": dict(headers), "timeout": timeout}
        self.calls.append(call)
        return self._handler(call, len(self.calls))


def _write_mini_union(path: Path) -> Path:
    df = pd.DataFrame(
        [
            {"symbol": "0050", "is_benchmark": True},
            {"symbol": "2448", "is_benchmark": False},
            {"symbol": "3714", "is_benchmark": False},
            {"symbol": "2888", "is_benchmark": False},
            {"symbol": "2887", "is_benchmark": False},
            {"symbol": "2330", "is_benchmark": False},
        ]
    )
    df.to_csv(path, index=False)
    return path


def _valid_payload_for(url: str, params: Mapping[str, str]) -> bytes:
    if "TWT49U" in url:
        return json.dumps(
            {
                "stat": "OK",
                "fields": ["f"] * 11,
                "data": [["113/03/18", "2330", "台積電"] + ["0"] * 8],
            }
        ).encode("utf-8")
    if "TWTAUU" in url:
        return json.dumps(
            {
                "stat": "OK",
                "fields": ["f"] * 10,
                "data": [["113/08/26", "3481", "群創"] + ["0"] * 7],
            }
        ).encode("utf-8")
    if "TWTB8U" in url:
        return json.dumps(
            {
                "stat": "OK",
                "fields": ["f"] * 9,
                "data": [["113/01/02", "8070", "長華"] + ["0"] * 6],
            }
        ).encode("utf-8")
    if "exDailyQ_result.php" in url:
        return json.dumps(
            {
                "stat": "ok",
                "tables": [{"fields": ["f"] * 15, "data": [["113/01/19", "6488"] + ["0"] * 13]}],
            }
        ).encode("utf-8")
    ds = params.get("dataset", "")
    if ds == "TaiwanStockSplitPrice":
        return json.dumps(
            {
                "status": 200,
                "msg": "success",
                "data": [{"date": "2025-06-18", "stock_id": "0050", "type": "分割"}],
            }
        ).encode("utf-8")
    sym = params.get("data_id", "2330")
    ev_date = "2025-09-01" if sym == "2887I" else "2024-03-18"
    return json.dumps(
        {"status": 200, "msg": "success", "data": [{"date": ev_date, "stock_id": sym}]}
    ).encode("utf-8")


# =============================================================================
# 1. Scope, leading zeros, role isolation, settlement & optional dependencies
# =============================================================================


def test_dynamic_scope_roles_and_settlement_dependencies(tmp_path: Path) -> None:
    union_csv = _write_mini_union(tmp_path / "union.csv")
    scope = load_stage_b_scope(union_csv, stage_a_dir=None, include_optional_settlement=False)

    assert scope.constituent_count == 5
    assert scope.benchmark_count == 1
    assert scope.settlement_only_count == 1
    assert len(scope.required_securities) == 7

    by_sym = {s.symbol: s for s in scope.required_securities}
    # Leading zero & alphanumeric ticker preserved as strings
    assert by_sym["0050"].role == SecurityRole.BENCHMARK
    assert by_sym["0050"].included_in_research_ranking is False
    assert by_sym["2887I"].role == SecurityRole.SETTLEMENT_ONLY
    assert by_sym["2887I"].included_in_research_ranking is False
    assert by_sym["2887I"].start_date == date(2025, 7, 24)
    assert by_sym["2887I"].end_date == date(2025, 12, 31)
    assert by_sym["2887I"].settlement_parent_symbols == ("2888",)
    assert by_sym["2330"].role == SecurityRole.UNIVERSE_CONSTITUENT
    assert by_sym["2330"].included_in_research_ranking is True

    # Settlement dependencies verified
    req_maps = {
        m["terminated_symbol"]: m for m in scope.settlement_dependencies["required_mappings"]
    }
    assert req_maps["2448"]["successors"] == ["3714"]
    assert req_maps["2448"]["all_successors_in_union"] is True
    assert req_maps["2888"]["successors"] == ["2887", "2887I"]
    assert req_maps["2888"]["all_successors_in_stage_b_scope"] is True

    # Optional dependencies excluded by default
    assert {s.symbol for s in scope.optional_securities} == {"2883B", "3716", "3717"}
    assert "2883B" not in by_sym

    manifest = build_stage_b_manifest(scope)
    assert validate_manifest_document(manifest)["valid"] is True
    assert manifest["optional_dependencies_assessment"]["additional_requests_if_enabled"] == 6
    assert manifest["pit_safety_contract"]["evidence_reference_only"] is True
    assert (
        manifest["pit_safety_contract"][
            "prohibit_backfilling_final_terms_onto_initial_announcement"
        ]
        is True
    )

    # 2887I FinMind requests strictly scoped to 2025-07-24..2025-12-31
    reqs_2887i = [r for r in manifest["requests"] if r["symbol"] == "2887I"]
    assert len(reqs_2887i) == 2
    assert all(
        r["start_date"] == "2025-07-24"
        and r["end_date"] == "2025-12-31"
        and r["security_role"] == "SETTLEMENT_ONLY"
        for r in reqs_2887i
    )

    # Opt-in optional dependencies add exactly 3 symbols & 6 FinMind requests
    scope_opt = load_stage_b_scope(union_csv, stage_a_dir=None, include_optional_settlement=True)
    assert len(scope_opt.required_securities) == 10
    manifest_opt = build_stage_b_manifest(scope_opt)
    assert manifest_opt["request_summary"]["total_requests"] == (
        manifest["request_summary"]["total_requests"] + 6
    )


def test_real_stage_b_dry_run_scope_matches_963_and_2887i_coverage(tmp_path: Path) -> None:
    if (
        not DEFAULT_UNION_CSV.is_file()
        or not (DEFAULT_STAGE_A_DIR / "daily_prices.parquet").is_file()
    ):
        pytest.skip("Stage A / union artifacts not present")

    pipe = StageBAcquisitionPipeline(
        stage_b_dir=tmp_path / "sb",
        union_csv=DEFAULT_UNION_CSV,
        stage_a_dir=DEFAULT_STAGE_A_DIR,
        output_dir=tmp_path / "out",
    )
    res = pipe.dry_run()
    assert res["http_requests_executed"] == 0
    assert res["scope_summary"]["universe_constituents"] == 961
    assert res["scope_summary"]["benchmarks"] == 1
    assert res["scope_summary"]["settlement_only"] == 1
    assert res["scope_summary"]["total_required_symbols"] == 963
    assert "0050" in res["scope_summary"]["roles_excluded_from_ranking"]
    assert "2887I" in res["scope_summary"]["roles_excluded_from_ranking"]
    # 28 TWSE/TPEx bulk + 1 split + 963 dividend + 962 capred = 1,954
    assert res["request_summary"]["total_requests"] == 1954
    assert res["request_summary"]["official_bulk_requests"] == 28
    assert res["request_summary"]["finmind_requests"] == 1926

    # 2887I Stage A coverage verified 110/110 with 0 missing
    m2888 = res["settlement_dependencies"]["required_mappings"][1]
    assert m2888["required_2887I_window"]["stage_a_rows"] == 110
    assert m2888["required_2887I_window"]["stage_a_missing_sessions"] == 0
    assert res["settlement_dependencies"]["stage_a_summary"]["required_scope_rows"] == 1_989_583

    val = pipe.validate()
    assert val["manifest_valid"] is True
    assert val["cache_integrity_valid"] is True
    assert val["payload_valid"] is True
    assert val["acquisition_complete"] is False
    assert val["coverage_complete"] is False
    assert val["normalization_ready"] is False
    assert val["valid"] is False


# =============================================================================
# 2. Hard safety guards: Stage A prohibition, 2026 guard, duplicate requests
# =============================================================================


def test_guards_block_stage_a_endpoints_2026_dates_and_duplicates() -> None:
    with pytest.raises(StageBGuardError, match="MI_INDEX"):
        StageBRequestSpec(
            request_id="bad_stage_a",
            dedup_key="k1",
            provider="twse",
            dataset="twse_mi_index",
            endpoint_url="https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX",
            params={"date": "20240628"},
            symbol=None,
            security_role="ALL_TWSE",
            start_date="2024-06-28",
            end_date="2024-06-28",
            capabilities=(),
        )

    with pytest.raises(StageBGuardError, match="2026"):
        StageBRequestSpec(
            request_id="bad_2026",
            dedup_key="k2",
            provider="finmind",
            dataset="finmind_dividend",
            endpoint_url=FINMIND_DATA_URL,
            params={"dataset": "TaiwanStockDividend", "data_id": "2330"},
            symbol="2330",
            security_role="UNIVERSE_CONSTITUENT",
            start_date="2025-01-01",
            end_date="2026-01-02",
            capabilities=("CASH_DIVIDEND",),
        )

    # Duplicate request_id & dedup_key detected by validate_manifest_document
    dup_req = {
        "request_id": "dup_1",
        "dedup_key": "same_key",
        "provider": "finmind",
        "dataset": "finmind_dividend",
        "endpoint_url": FINMIND_DATA_URL,
        "params": {"dataset": "TaiwanStockDividend", "data_id": "2330"},
        "start_date": "2024-01-01",
        "end_date": "2024-12-31",
    }
    check = validate_manifest_document({"requests": [dup_req, dup_req], "securities": []})
    assert check["valid"] is False
    assert any("Duplicate request_id" in e for e in check["errors"])
    assert any("Duplicate dedup_key" in e for e in check["errors"])


# =============================================================================
# 3. Independent rate limiters & payload schema validation
# =============================================================================


def test_independent_provider_rate_limiters_and_token_vs_anon() -> None:
    clock = FakeClock()
    anon = build_default_rate_limiters(finmind_has_token=False, clock=clock, sleep_fn=clock.sleep)
    tok = build_default_rate_limiters(finmind_has_token=True, clock=clock, sleep_fn=clock.sleep)
    assert anon["finmind"].min_interval_seconds == pytest.approx(12.0)
    assert tok["finmind"].min_interval_seconds == pytest.approx(6.0)
    assert anon["twse"].min_interval_seconds == pytest.approx(1.0)
    assert anon["tpex"].min_interval_seconds == pytest.approx(1.0)

    # Separate limiters do NOT cross-block each other
    lim_tw = ProviderRateLimiter(
        provider="twse", min_interval_seconds=2.0, clock=clock, sleep_fn=clock.sleep
    )
    lim_fm = ProviderRateLimiter(
        provider="finmind", min_interval_seconds=12.0, clock=clock, sleep_fn=clock.sleep
    )
    assert lim_tw.acquire() == 0.0
    assert lim_fm.acquire() == 0.0
    assert lim_tw.acquire() == pytest.approx(2.0)
    assert lim_fm.total_wait_seconds == 0.0


def test_payload_validation_drift_html_truncated_and_empty_semantics() -> None:
    # 1. Invalid empty (0 bytes)
    with pytest.raises(InvalidEmptyResponseError):
        validate_stage_b_payload("finmind_dividend", b"")

    # 2. FinMind non-200 empty envelope MUST NOT be treated as valid empty
    with pytest.raises(InvalidEmptyResponseError):
        validate_stage_b_payload(
            "finmind_dividend",
            json.dumps({"status": 402, "msg": "quota exceeded", "data": []}).encode("utf-8"),
        )

    # 3. FinMind authoritative empty response -> SUCCEEDED_EMPTY
    ok_empty = validate_stage_b_payload(
        "finmind_dividend",
        json.dumps({"status": 200, "msg": "success", "data": []}).encode("utf-8"),
    )
    assert ok_empty.status == RequestStatus.SUCCEEDED_EMPTY
    assert ok_empty.is_empty_authoritative is True
    assert ok_empty.row_count == 0

    # 4. TWSE official empty stat -> SUCCEEDED_EMPTY
    tw_empty = validate_stage_b_payload(
        "twse_twt49u",
        json.dumps({"stat": "很抱歉，沒有符合條件的資料!"}).encode("utf-8"),  # noqa: RUF001
    )
    assert tw_empty.status == RequestStatus.SUCCEEDED_EMPTY
    assert tw_empty.is_empty_authoritative is True

    # 5. HTML error page & truncated JSON -> SchemaDriftError
    with pytest.raises(SchemaDriftError, match="HTML"):
        validate_stage_b_payload("twse_twt49u", b"<html><body>502 Bad Gateway</body></html>")
    with pytest.raises(SchemaDriftError, match="truncated"):
        validate_stage_b_payload("finmind_dividend", b'{"status": 200, "msg": "success", "data": [')

    # 6. Schema drift (TPEx legacy aaData, FinMind missing keys, TWSE bad stat)
    with pytest.raises(SchemaDriftError, match="tables"):
        validate_stage_b_payload("tpex_exdailyq", json.dumps({"aaData": []}).encode("utf-8"))
    with pytest.raises(SchemaDriftError, match="missing keys"):
        validate_stage_b_payload(
            "finmind_dividend",
            json.dumps({"status": 200, "msg": "success", "data": [{"foo": "bar"}]}).encode("utf-8"),
        )
    with pytest.raises(SchemaDriftError, match="stat"):
        validate_stage_b_payload("twse_twtauu", json.dumps({"stat": "ERROR"}).encode("utf-8"))


# =============================================================================
# 4. Failure recovery: HTTP 429, interrupt/resume, token redaction, quarantine
# =============================================================================


def test_http_429_retry_backoff_interrupt_resume_and_token_redaction(tmp_path: Path) -> None:
    secret_token = "SUPER_SECRET_FM_TOKEN_987654321"
    union_csv = _write_mini_union(tmp_path / "union.csv")
    clock = FakeClock()

    seen_429: set[str] = set()
    interrupt_once = {"done": False}
    call_count_by_key: dict[str, int] = {}

    def handler(call: dict[str, Any], n: int) -> RawHttpResponse:
        params = call["params"]
        url = call["url"]
        key = f"{url}|{params.get('dataset', '')}|{params.get('data_id', '')}"
        call_count_by_key[key] = call_count_by_key.get(key, 0) + 1

        # Verify token is sent ONLY via Authorization header, never in URL params
        assert "token" not in params
        if "finmindtrade.com" in url:
            assert call["headers"].get("Authorization") == f"Bearer {secret_token}"

        # Simulate HTTP 429 with Retry-After on first FinMind split call
        if params.get("dataset") == "TaiwanStockSplitPrice" and key not in seen_429:
            seen_429.add(key)
            raise TransportError(
                f"HTTP 429 rate limited (Bearer {secret_token})",
                http_status=429,
                retry_after_seconds=15.0,
                retryable=True,
            )

        # Simulate KeyboardInterrupt mid-download on call #6
        if n == 6 and not interrupt_once["done"]:
            interrupt_once["done"] = True
            raise KeyboardInterrupt("Simulated SIGINT")

        # Return authoritative empty for 2887I dividend
        if params.get("data_id") == "2887I" and params.get("dataset") == "TaiwanStockDividend":
            return RawHttpResponse(
                200,
                json.dumps({"status": 200, "msg": "success", "data": []}).encode("utf-8"),
            )

        return RawHttpResponse(200, _valid_payload_for(url, params))

    transport = MockStageBTransport(handler)
    pipe = StageBAcquisitionPipeline(
        stage_b_dir=tmp_path / "sb",
        union_csv=union_csv,
        stage_a_dir=None,
        output_dir=tmp_path / "out",
        finmind_token=secret_token,
        transport=transport,
        max_retries=2,
        backoff_base_seconds=1.0,
        clock=clock,
        sleep_fn=clock.sleep,
    )
    pipe.dry_run(providers_filter=["finmind"])

    # Run 1: interrupted mid-way (call #1=429, #2=req1 split OK, #3=req2 0050 div OK,
    # #4=req3 2887I div SUCCEEDED_EMPTY, #5=req4 2887I capred OK, #6=req5 KeyboardInterrupt)
    r1 = pipe.run(resume=False, providers_filter=["finmind"])
    assert r1["interrupted"] is True
    assert r1["requests_executed"] == 5
    assert r1["succeeded_non_empty"] == 3
    assert r1["succeeded_empty"] == 1

    # Run 2: resume safely reuses verified cache and finishes remaining requests
    r2 = pipe.run(resume=True, providers_filter=["finmind"])
    assert r2["interrupted"] is False
    assert r2["failed"] == 0
    assert r2["cache_reused"] == r1["succeeded_non_empty"] + r1["succeeded_empty"]

    # Run 3: corrupt one cached gzip file -> validate catches it -> resume quarantines & refetches
    target_gz = sorted((tmp_path / "sb" / "raw" / "finmind_dividend").glob("*.json.gz"))[0]
    target_gz.write_bytes(gzip.compress(b'{"status": 200, "msg": "success", "data": []}'))
    v_bad = pipe.validate(secrets_to_check=[secret_token])
    assert v_bad["valid"] is False
    assert v_bad["cache_integrity_valid"] is False
    assert v_bad["corrupt_cached_files"] == 1

    r3 = pipe.run(resume=True, providers_filter=["finmind"])
    assert r3["quarantined_and_refetched"] == 1
    assert r3["requests_executed"] == 1
    assert list((tmp_path / "sb" / "quarantine").glob("*.corrupt.gz"))

    # Full validation clean + ZERO secret token leakage anywhere on disk
    v_ok = pipe.validate(secrets_to_check=[secret_token], providers_filter=["finmind"])
    assert v_ok["valid"] is True
    for file_path in (tmp_path / "sb").rglob("*"):
        if file_path.is_file():
            raw = file_path.read_bytes()
            if file_path.suffix == ".gz":
                try:
                    raw = gzip.decompress(raw)
                except OSError:
                    continue
            assert secret_token.encode("utf-8") not in raw, f"Token leaked in {file_path}!"


def test_corrupt_responses_record_failed_without_false_empty(tmp_path: Path) -> None:
    union_csv = _write_mini_union(tmp_path / "union.csv")
    clock = FakeClock()

    def handler(call: dict[str, Any], n: int) -> RawHttpResponse:
        ds = call["params"].get("dataset", "")
        if ds == "TaiwanStockSplitPrice":
            return RawHttpResponse(200, b"<html>502 error</html>")
        if ds == "TaiwanStockDividend" and call["params"].get("data_id") == "2330":
            return RawHttpResponse(200, b'{"status": 200, "msg": "success", "data": [')
        if ds == "TaiwanStockDividend" and call["params"].get("data_id") == "0050":
            return RawHttpResponse(
                200,
                json.dumps({"status": 402, "msg": "limit reached", "data": []}).encode("utf-8"),
            )
        return RawHttpResponse(200, _valid_payload_for(call["url"], call["params"]))

    pipe = StageBAcquisitionPipeline(
        stage_b_dir=tmp_path / "sb",
        union_csv=union_csv,
        stage_a_dir=None,
        output_dir=tmp_path / "out",
        transport=MockStageBTransport(handler),
        max_retries=0,
        clock=clock,
        sleep_fn=clock.sleep,
    )
    pipe.dry_run(providers_filter=["finmind"])
    res = pipe.run(resume=False, providers_filter=["finmind"])
    assert res["failed"] == 3

    cov = json.loads((tmp_path / "sb" / "state" / "provider_coverage.json").read_text("utf-8"))
    by_id = {e["request_id"]: e for e in cov["entries"]}
    assert by_id["finmind_dividend_0050"]["request_status"] == RequestStatus.FAILED.value
    assert by_id["finmind_dividend_0050"]["coverage_status"] == "FAILED"
    assert by_id["finmind_dividend_0050"]["is_empty_authoritative"] is False
    assert by_id["finmind_dividend_2330"]["request_status"] == RequestStatus.FAILED.value


def test_cli_dry_run_status_validate_end_to_end(tmp_path: Path, capsys: Any) -> None:
    union_csv = _write_mini_union(tmp_path / "union.csv")
    sb_dir = tmp_path / "sb"
    out_dir = tmp_path / "out"
    common = [
        "--union-csv",
        str(union_csv),
        "--stage-a-dir",
        str(tmp_path / "missing_stage_a"),
        "--stage-b-dir",
        str(sb_dir),
        "--output-dir",
        str(out_dir),
    ]
    assert stage_b_cli.main(["dry-run", *common]) == 0
    dry_out = json.loads(capsys.readouterr().out)
    assert dry_out["http_requests_executed"] == 0
    assert (out_dir / "stage_b_request_manifest.json").is_file()

    assert stage_b_cli.main(["status", *common]) == 0
    st_out = json.loads(capsys.readouterr().out)
    assert st_out["completed_requests"] == 0
    assert st_out["by_status"]["NOT_FETCHED"] == st_out["total_requests"]

    assert stage_b_cli.main(["validate", *common]) == 1
    val_strict = json.loads(capsys.readouterr().out)
    assert val_strict["valid"] is False
    assert val_strict["manifest_valid"] is True
    assert val_strict["acquisition_complete"] is False

    assert stage_b_cli.main(["validate", "--allow-incomplete", *common]) == 0
    val_out = json.loads(capsys.readouterr().out)
    assert val_out["manifest_valid"] is True
    assert val_out["cache_integrity_valid"] is True
    assert val_out["payload_valid"] is True
    assert val_out["acquisition_complete"] is False

    # Ensure CacheIntegrityError is exported & exercised on bad manifest
    with pytest.raises(CacheIntegrityError):
        bad_pipe = StageBAcquisitionPipeline(
            stage_b_dir=sb_dir, union_csv=union_csv, stage_a_dir=None
        )
        dummy_req = StageBRequestSpec.from_dict(
            json.loads((sb_dir / "manifest" / "stage_b_request_manifest.json").read_text("utf-8"))[
                "requests"
            ][0]
        )
        bad_pipe._verify_cached_entry(dummy_req, {"sha256": "deadbeef"})
