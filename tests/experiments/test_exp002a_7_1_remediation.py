"""EXP002A.7.1 — Comprehensive unit & regression tests for Stage B remediation.

Covers every defect identified in Session B's EXP002A.6B independent audit:
- AUDIT-EXP002A6B-001: Exact provider success semantics (TPEx stat, FinMind exact msg)
- AUDIT-EXP002A6B-002: Context-aware symbol & economic-date validation (incl. payment date)
- AUDIT-EXP002A6B-003: Partial JSONL tail isolation & safe append in fetch_state.jsonl
- AUDIT-EXP002A6B-004: Fresh start() state rotation preserving raw cache & status consistency
- AUDIT-EXP002A6B-005: Full-row validation (data[1..N]) & twse_twtb8u min_cols >= 9
- AUDIT-EXP002A6B-006: Manifest query parameter date validation (ISO/compact/ROC + holdout)
- AUDIT-EXP002A6B-007: FinMind HTTP 200 JSON status=402 retry + RFC 7231 HTTP-date Retry-After
- AUDIT-EXP002A6B-008: Stale / narrowed manifest detection
- AUDIT-EXP002A6B-009: Separated validation contract flags
- AUDIT-EXP002A6B-010: Market-aware coverage matching (incl. board transfer & unknown market)
- AUDIT-EXP002A6B-011: PIT quarantine fixtures (0050 div/split, 3481 capred, 6548 2.5x, 2888 rev)
"""

from __future__ import annotations

import email.utils
import json
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from experiments.exp002a_universe.stage_b_acquisition import (
    FINMIND_DATA_URL,
    TPEX_EXDAILYQ_URL,
    InvalidEmptyResponseError,
    RawHttpResponse,
    RequestStatus,
    SchemaDriftError,
    StageBAcquisitionPipeline,
    StageBGuardError,
    StageBRequestSpec,
    _parse_retry_after_header,
    stage_b_coverage_to_records,
    validate_manifest_document,
    validate_stage_b_payload,
)

from twquant.data.adjustments import (
    INVALID_TRI_SEGMENT_ID,
    HoldingPeriodReturnStatus,
    PriceAdjustmentStatus,
    compute_adjusted_and_total_return_series,
    compute_open_to_open_holding_return,
)
from twquant.data.corporate_actions import (
    CorporateActionPitStatus,
    CorporateActionValidationStatus,
    deduplicate_corporate_actions,
    infer_split_ratio_from_reference_prices,
    partition_corporate_actions_by_pit,
)
from twquant.data.coverage import (
    CoverageRecord,
    CoverageStatus,
    evaluate_symbol_coverage,
)
from twquant.data.providers import FinMindProvider
from twquant.domain import TAIPEI_TZ


class _FakeClock:
    def __init__(self, start: float = 0.0) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += max(0.0, seconds)


class _ScriptedTransport:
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
        call = {"url": url, "params": dict(params), "headers": dict(headers)}
        self.calls.append(call)
        return self._handler(call, len(self.calls))


def _write_union(path: Path, rows: list[tuple[str, bool]] | None = None) -> Path:
    data = rows or [("0050", True), ("2330", False)]
    pd.DataFrame([{"symbol": s, "is_benchmark": b} for s, b in data]).to_csv(path, index=False)
    return path


def _ok_payload(url: str, params: Mapping[str, str]) -> bytes:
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
    ev_d = "2025-09-01" if sym == "2887I" else "2024-03-18"
    return json.dumps(
        {"status": 200, "msg": "success", "data": [{"date": ev_d, "stock_id": sym}]}
    ).encode("utf-8")


# =============================================================================
# 001: Exact provider success semantics
# =============================================================================


@pytest.mark.parametrize("bad_msg", ["unsuccessful", "not successful", "error", "", "partial"])
def test_001_finmind_rejects_non_exact_success_messages(bad_msg: str) -> None:
    payload = json.dumps({"status": 200, "msg": bad_msg, "data": []}).encode("utf-8")
    with pytest.raises(InvalidEmptyResponseError, match="non-success"):
        validate_stage_b_payload("finmind_dividend", payload)


def test_001_finmind_accepts_exact_success_and_ok() -> None:
    for ok_msg in ("success", "Success", "OK", "ok"):
        res = validate_stage_b_payload(
            "finmind_dividend",
            json.dumps({"status": 200, "msg": ok_msg, "data": []}).encode("utf-8"),
        )
        assert res.status == RequestStatus.SUCCEEDED_EMPTY
        assert res.is_empty_authoritative is True


@pytest.mark.parametrize(
    "bad_tpex",
    [
        {"stat": "error", "tables": []},
        {"stat": "fail", "tables": []},
        {"tables": []},  # Missing stat
        {"stat": "ok", "error": "rate limit", "tables": []},
    ],
)
def test_001_tpex_rejects_error_or_missing_stat_empty_tables(bad_tpex: dict[str, Any]) -> None:
    with pytest.raises(InvalidEmptyResponseError):
        validate_stage_b_payload("tpex_exdailyq", json.dumps(bad_tpex).encode("utf-8"))


# =============================================================================
# 002 & 005: Full-row, symbol identity, economic date, twtb8u min_cols >= 9
# =============================================================================


def test_002_symbol_mismatch_and_out_of_range_economic_dates_rejected() -> None:
    # Wrong stock_id in row[1] (NOT row[0])
    wrong_sid = json.dumps(
        {
            "status": 200,
            "msg": "success",
            "data": [
                {"date": "2024-03-18", "stock_id": "2330"},
                {"date": "2024-06-13", "stock_id": "2317"},
            ],
        }
    ).encode("utf-8")
    with pytest.raises(SchemaDriftError, match="stock_id mismatch"):
        validate_stage_b_payload(
            "finmind_dividend",
            wrong_sid,
            expected_symbol="2330",
            min_date="2017-01-01",
            max_date="2025-12-31",
        )

    # 2026 economic ex-date rejected
    future_ex = json.dumps(
        {
            "status": 200,
            "msg": "success",
            "data": [
                {
                    "date": "2025-12-20",
                    "stock_id": "2330",
                    "CashExDividendTradingDate": "2026-01-15",
                }
            ],
        }
    ).encode("utf-8")
    with pytest.raises(SchemaDriftError, match="2026 holdout"):
        validate_stage_b_payload(
            "finmind_dividend",
            future_ex,
            expected_symbol="2330",
            min_date="2017-01-01",
            max_date="2025-12-31",
        )

    # Legitimate Dec-2025 ex-date with Jan-2026 CashDividendPaymentDate ACCEPTED
    legit_pay = json.dumps(
        {
            "status": 200,
            "msg": "success",
            "data": [
                {
                    "date": "2025-12-17",
                    "stock_id": "2330",
                    "AnnouncementDate": "2025-12-01",
                    "CashExDividendTradingDate": "2025-12-11",
                    "CashDividendPaymentDate": "2026-01-08",
                }
            ],
        }
    ).encode("utf-8")
    res = validate_stage_b_payload(
        "finmind_dividend",
        legit_pay,
        expected_symbol="2330",
        min_date="2017-01-01",
        max_date="2025-12-31",
    )
    assert res.status == RequestStatus.SUCCEEDED_NON_EMPTY
    assert res.row_count == 1


def test_005_malformed_later_rows_and_twtb8u_min_cols_rejected() -> None:
    # HTML and partial/truncated JSON
    with pytest.raises(SchemaDriftError, match="HTML"):
        validate_stage_b_payload("finmind_dividend", b"<!doctype html><html>503</html>")
    with pytest.raises(SchemaDriftError, match="truncated"):
        validate_stage_b_payload("finmind_capred", b'{"status":200,"msg":"success","data":[{"d')

    # Malformed later row in FinMind
    bad_later = json.dumps(
        {
            "status": 200,
            "msg": "success",
            "data": [
                {"date": "2024-03-18", "stock_id": "2330"},
                {"date": "2024-06-13"},  # missing stock_id
            ],
        }
    ).encode("utf-8")
    with pytest.raises(SchemaDriftError, match=r"row\[1\]"):
        validate_stage_b_payload("finmind_dividend", bad_later)

    # TWTB8U with < 9 columns rejected (tightened from 1 -> 9)
    short_twtb8u = json.dumps(
        {
            "stat": "OK",
            "fields": ["f"] * 5,
            "data": [["113/01/02", "8070", "長華", "10", "10"]],
        }
    ).encode("utf-8")
    with pytest.raises(SchemaDriftError, match="expected len >= 9"):
        validate_stage_b_payload("twse_twtb8u", short_twtb8u)

    # TWTB8U with valid 9 cols but malformed row[1] rejected
    bad_twtb8u_r1 = json.dumps(
        {
            "stat": "OK",
            "fields": ["f"] * 9,
            "data": [
                ["113/01/02", "8070", "長華"] + ["0"] * 6,
                ["113/01/03", "8070"],
            ],
        }
    ).encode("utf-8")
    with pytest.raises(SchemaDriftError, match=r"row\[1\]"):
        validate_stage_b_payload("twse_twtb8u", bad_twtb8u_r1)


# =============================================================================
# 003 & 004: Partial JSONL tail isolation & fresh start() state rotation
# =============================================================================


def test_003_partial_jsonl_tail_is_isolated_before_append(tmp_path: Path) -> None:
    union_csv = _write_union(tmp_path / "union.csv")
    pipe = StageBAcquisitionPipeline(
        stage_b_dir=tmp_path / "sb",
        union_csv=union_csv,
        stage_a_dir=None,
        output_dir=tmp_path / "out",
    )
    pipe.state_path.parent.mkdir(parents=True, exist_ok=True)
    good_line = json.dumps({"request_id": "req_1", "status": "SUCCEEDED_EMPTY"})
    # Truncated partial line with NO trailing newline
    pipe.state_path.write_text(good_line + '\n{"request_id": "req_2", "sta', encoding="utf-8")

    # _load_state_with_diagnostics detects the truncated tail
    st, corrupt = pipe._load_state_with_diagnostics()
    assert "req_1" in st
    assert len(corrupt) == 1

    # Appending a new record MUST isolate the partial tail and keep both req_1 and req_3 intact
    pipe._append_state({"request_id": "req_3", "status": "SUCCEEDED_NON_EMPTY"})
    st_after, corrupt_after = pipe._load_state_with_diagnostics()
    assert set(st_after.keys()) == {"req_1", "req_3"}
    assert corrupt_after == []
    assert list(pipe.quarantine_dir.glob("fetch_state_corrupt_tail.*.txt"))


def test_004_fresh_start_rotates_state_and_keeps_status_coverage_synced(tmp_path: Path) -> None:
    union_csv = _write_union(tmp_path / "union.csv")
    clock = _FakeClock()
    pipe = StageBAcquisitionPipeline(
        stage_b_dir=tmp_path / "sb",
        union_csv=union_csv,
        stage_a_dir=None,
        output_dir=tmp_path / "out",
        transport=_ScriptedTransport(
            lambda call, n: RawHttpResponse(200, _ok_payload(call["url"], call["params"]))
        ),
        max_retries=0,
        clock=clock,
        sleep_fn=clock.sleep,
    )
    pipe.dry_run(providers_filter=["finmind"])
    r1 = pipe.run(resume=False, providers_filter=["finmind"])
    assert r1["failed"] == 0
    raw_files_before = sorted(p.name for p in (tmp_path / "sb" / "raw").rglob("*.json.gz"))
    assert len(raw_files_before) > 0

    # Fresh start with max_requests=1 rotates old fetch_state.jsonl; raw cache files preserved
    r2 = pipe.run(resume=False, max_requests=1, providers_filter=["finmind"])
    assert r2["requests_executed"] == 1
    assert pipe.status()["completed_requests"] == 1
    cov = json.loads(pipe.coverage_path.read_text(encoding="utf-8"))
    assert cov["summary"].get("COMPLETE", 0) == 1
    assert list((tmp_path / "sb" / "state").glob("fetch_state.archived.*.jsonl"))
    raw_files_after = sorted(p.name for p in (tmp_path / "sb" / "raw").rglob("*.json.gz"))
    assert raw_files_before == raw_files_after


# =============================================================================
# 006: Manifest query parameter date validation
# =============================================================================


def test_006_manifest_rejects_2026_and_out_of_window_query_params() -> None:
    # ROC 115/01/02 = 2026-01-02 inside TPEx query params
    with pytest.raises(StageBGuardError, match="2026 holdout"):
        StageBRequestSpec(
            request_id="bad_roc_2026",
            dedup_key="k1",
            provider="tpex",
            dataset="tpex_exdailyq",
            endpoint_url=TPEX_EXDAILYQ_URL,
            params={"l": "zh-tw", "d": "114/01/01", "ed": "115/01/02"},
            symbol=None,
            security_role="ALL_TPEX",
            start_date="2025-01-01",
            end_date="2025-12-31",
            capabilities=("CASH_DIVIDEND",),
        )

    # validate_manifest_document catches hidden 2026 param even if outer dates look safe
    bad_manifest = {
        "requests": [
            {
                "request_id": "fm_sneaky_2026",
                "dedup_key": "k2",
                "provider": "finmind",
                "dataset": "finmind_dividend",
                "endpoint_url": FINMIND_DATA_URL,
                "params": {
                    "dataset": "TaiwanStockDividend",
                    "data_id": "2330",
                    "start_date": "2024-01-01",
                    "end_date": "2026-03-01",
                },
                "start_date": "2024-01-01",
                "end_date": "2024-12-31",
            }
        ],
        "securities": [],
    }
    res = validate_manifest_document(bad_manifest)
    assert res["valid"] is False
    assert any("2026 holdout" in e for e in res["errors"])


# =============================================================================
# 007: FinMind JSON status=402 retry + HTTP-date Retry-After
# =============================================================================


def test_007_finmind_json_402_retries_with_cooldown_and_parses_http_date() -> None:
    now_utc = datetime(2025, 12, 1, 12, 0, 0, tzinfo=UTC)
    http_date = email.utils.format_datetime(now_utc + timedelta(seconds=45), usegmt=True)
    assert _parse_retry_after_header(http_date, now_utc=now_utc) == pytest.approx(45.0, abs=1.0)
    assert _parse_retry_after_header("12.5", now_utc=now_utc) == pytest.approx(12.5)
    assert _parse_retry_after_header("not-a-date", now_utc=now_utc) is None


def test_007_finmind_http_200_json_402_triggers_retry_and_recovers(tmp_path: Path) -> None:
    union_csv = _write_union(tmp_path / "union.csv")
    clock = _FakeClock()
    seen: dict[str, int] = {}

    def handler(call: dict[str, Any], n: int) -> RawHttpResponse:
        key = f"{call['params'].get('dataset')}|{call['params'].get('data_id', '')}"
        seen[key] = seen.get(key, 0) + 1
        if key == "TaiwanStockSplitPrice|" and seen[key] == 1:
            return RawHttpResponse(
                200,
                json.dumps(
                    {"status": 402, "msg": "Requests reach the upper limit", "data": []}
                ).encode(),
            )
        return RawHttpResponse(200, _ok_payload(call["url"], call["params"]))

    pipe = StageBAcquisitionPipeline(
        stage_b_dir=tmp_path / "sb",
        union_csv=union_csv,
        stage_a_dir=None,
        output_dir=tmp_path / "out",
        transport=_ScriptedTransport(handler),
        max_retries=2,
        backoff_base_seconds=1.0,
        clock=clock,
        sleep_fn=clock.sleep,
    )
    pipe.dry_run(providers_filter=["finmind"])
    res = pipe.run(resume=False, max_requests=1, providers_filter=["finmind"])
    assert res["succeeded_non_empty"] == 1
    assert res["failed"] == 0
    st = next(iter(pipe._load_state().values()))
    assert st["attempts"] == 2
    assert any(s >= 60.0 for s in clock.sleeps)


# =============================================================================
# 008 & 009: Stale manifest detection & separated validation contract flags
# =============================================================================


def test_008_stale_or_narrowed_manifest_raises_guard_error(tmp_path: Path) -> None:
    union_csv = _write_union(tmp_path / "union.csv")
    clock = _FakeClock()
    pipe = StageBAcquisitionPipeline(
        stage_b_dir=tmp_path / "sb",
        union_csv=union_csv,
        stage_a_dir=None,
        output_dir=tmp_path / "out",
        transport=_ScriptedTransport(
            lambda call, n: RawHttpResponse(200, _ok_payload(call["url"], call["params"]))
        ),
        clock=clock,
        sleep_fn=clock.sleep,
    )
    pipe.dry_run(providers_filter=["twse"])

    # Calling run() without matching providers_filter rejects narrowed manifest
    with pytest.raises(StageBGuardError, match="Narrowed/stale manifest"):
        pipe.run(resume=True)

    # Updating union.csv triggers SHA-256 stale manifest error
    _write_union(union_csv, [("0050", True), ("2330", False), ("2317", False)])
    with pytest.raises(StageBGuardError, match="union_csv SHA-256 changed"):
        pipe.run(resume=True, providers_filter=["twse"])


def test_009_separated_validation_flags_on_partial_and_complete_runs(tmp_path: Path) -> None:
    union_csv = _write_union(tmp_path / "union.csv")
    clock = _FakeClock()
    pipe = StageBAcquisitionPipeline(
        stage_b_dir=tmp_path / "sb",
        union_csv=union_csv,
        stage_a_dir=None,
        output_dir=tmp_path / "out",
        transport=_ScriptedTransport(
            lambda call, n: RawHttpResponse(200, _ok_payload(call["url"], call["params"]))
        ),
        max_retries=0,
        clock=clock,
        sleep_fn=clock.sleep,
    )
    pipe.dry_run(providers_filter=["finmind"])
    pipe.run(resume=False, max_requests=1, providers_filter=["finmind"])

    v_partial = pipe.validate(providers_filter=["finmind"])
    assert v_partial["manifest_valid"] is True
    assert v_partial["cache_integrity_valid"] is True
    assert v_partial["payload_valid"] is True
    assert v_partial["acquisition_complete"] is False
    assert v_partial["coverage_complete"] is False
    assert v_partial["normalization_ready"] is False
    assert v_partial["valid"] is False

    pipe.run(resume=True, providers_filter=["finmind"])
    v_done = pipe.validate(providers_filter=["finmind"])
    assert v_done["manifest_valid"] is True
    assert v_done["cache_integrity_valid"] is True
    assert v_done["payload_valid"] is True
    assert v_done["acquisition_complete"] is True
    assert v_done["coverage_complete"] is True
    assert v_done["normalization_ready"] is True
    assert v_done["valid"] is True

    # Calling validate() without providers_filter MUST flag narrowed manifest
    v_narrow = pipe.validate()
    assert v_narrow["manifest_valid"] is False
    assert v_narrow["valid"] is False
    assert v_narrow["stale_manifest_errors"]


# =============================================================================
# 010: Market-aware coverage matching (incl. board transfer & unknown market)
# =============================================================================


def test_010_market_aware_coverage_prevents_cross_market_false_complete() -> None:
    ts = datetime(2025, 12, 31, 18, 0, tzinfo=TAIPEI_TZ)
    twse_capred = CoverageRecord(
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
        market="TWSE",
        source_request_id="twse_twtauu_2017_2025",
    )
    tpex_div = CoverageRecord(
        dataset="corporate_actions",
        symbol=None,
        start_date=date(2017, 1, 1),
        end_date=date(2025, 12, 31),
        provider="tpex",
        capabilities=("CASH_DIVIDEND", "STOCK_DIVIDEND"),
        status=CoverageStatus.COMPLETE,
        row_count=8124,
        is_empty_authoritative=False,
        retrieved_at=ts,
        market="TPEX",
        source_request_id="tpex_exdailyq_2017_2025",
    )
    legacy_no_market = CoverageRecord(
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
        market=None,
    )

    # TPEx stock 6488 MUST NOT receive coverage from ALL_TWSE
    a_6488 = evaluate_symbol_coverage(
        [twse_capred],
        dataset="corporate_actions",
        symbol="6488",
        required_start=date(2017, 1, 1),
        required_end=date(2025, 12, 31),
        required_capabilities=("CAPITAL_REDUCTION",),
        symbol_market="TPEX",
    )
    assert a_6488.is_complete is False
    assert a_6488.status == CoverageStatus.NOT_FETCHED

    # TWSE stock 2330 MUST NOT receive coverage from ALL_TPEX
    a_2330_tpex = evaluate_symbol_coverage(
        [tpex_div],
        dataset="corporate_actions",
        symbol="2330",
        required_start=date(2017, 1, 1),
        required_end=date(2025, 12, 31),
        required_capabilities=("CASH_DIVIDEND",),
        symbol_market="TWSE",
    )
    assert a_2330_tpex.is_complete is False

    # Missing market=None MUST NEVER default to ALL_MARKET
    a_unknown = evaluate_symbol_coverage(
        [legacy_no_market],
        dataset="corporate_actions",
        symbol="6488",
        required_start=date(2017, 1, 1),
        required_end=date(2025, 12, 31),
        required_capabilities=("CAPITAL_REDUCTION",),
        symbol_market="TPEX",
    )
    assert a_unknown.is_complete is False
    assert a_unknown.status == CoverageStatus.UNKNOWN

    # Board transfer (TPEx 2017..2020-05-10 -> TWSE 2020-05-11..2025): partial on TWSE-only
    segs = [
        (date(2017, 1, 1), date(2020, 5, 10), "TPEX"),
        (date(2020, 5, 11), date(2025, 12, 31), "TWSE"),
    ]
    a_xfer_capred = evaluate_symbol_coverage(
        [twse_capred, tpex_div],
        dataset="corporate_actions",
        symbol="6446",
        required_start=date(2017, 1, 1),
        required_end=date(2025, 12, 31),
        required_capabilities=("CAPITAL_REDUCTION",),
        market_intervals=segs,
    )
    assert a_xfer_capred.status == CoverageStatus.PARTIAL
    assert a_xfer_capred.covered_intervals == ((date(2020, 5, 11), date(2025, 12, 31)),)
    assert a_xfer_capred.missing_intervals == ((date(2017, 1, 1), date(2020, 5, 10)),)

    # Bridge helper preserves market & source_request_id
    bridged = stage_b_coverage_to_records(
        {
            "entries": [
                {
                    "request_id": "twse_twtauu_2024",
                    "provider": "twse",
                    "dataset": "twse_twtauu",
                    "symbol": None,
                    "security_role": "ALL_TWSE",
                    "start_date": "2024-01-01",
                    "end_date": "2024-12-31",
                    "capabilities": ["CAPITAL_REDUCTION"],
                    "request_status": "SUCCEEDED_NON_EMPTY",
                    "coverage_status": "COMPLETE",
                    "row_count": 20,
                    "is_empty_authoritative": False,
                    "retrieved_at": ts.isoformat(),
                }
            ]
        }
    )
    assert len(bridged) == 1
    assert bridged[0].market == "TWSE"
    assert bridged[0].source_request_id == "twse_twtauu_2024"


# =============================================================================
# 011: PIT quarantine fixtures (0050 div/split, 3481 capred, 6548 2.5x, 2888 rev)
# =============================================================================


def _price_rows(sym: str, pts: list[tuple[date, float, float]]) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "date": d,
                "symbol": sym,
                "open": o,
                "high": max(o, c),
                "low": min(o, c),
                "close": c,
                "volume": 1000,
                "turnover": 1000.0 * c,
                "market": "TWSE",
                "research_eligible": True,
                "available_at": datetime(d.year, d.month, d.day, 13, 30, tzinfo=TAIPEI_TZ),
            }
            for d, o, c in pts
        ]
    )


def test_011_fixture_0050_dividend_and_split_quarantined_without_fabrication() -> None:
    # 1. 0050 cash dividend with missing AnnouncementDate/Time -> available_at=NaT
    raw_0050_div = FinMindProvider._parse_dividends(
        [
            {
                "date": "2024-07-16",
                "stock_id": "0050",
                "CashEarningsDistribution": 1.0,
                "CashStatutorySurplus": 0.0,
                "CashExDividendTradingDate": "2024-07-16",
                "StockEarningsDistribution": 0.0,
                "StockStatutorySurplus": 0.0,
                "AnnouncementDate": "",
                "AnnouncementTime": "",
            }
        ]
    )
    part_div = partition_corporate_actions_by_pit(
        raw_0050_div, as_of=datetime(2025, 12, 31, 18, 0, tzinfo=TAIPEI_TZ)
    )
    assert len(part_div.pit_verified) == 0
    assert len(part_div.pit_unverified_quarantined) == 1
    q_row = part_div.pit_unverified_quarantined.iloc[0]
    assert pd.isna(q_row["available_at"])  # NEVER fabricated
    assert q_row["pit_status"] == CorporateActionPitStatus.UNVERIFIED_MISSING_ANNOUNCEMENT_AT.value
    assert bool(q_row["pit_quarantined"]) is True
    assert bool(q_row["return_computable"]) is False

    # Quarantine propagates into total return series (does NOT produce fake zero-event VALID drop)
    dp_div = _price_rows(
        "0050",
        [(date(2024, 7, 15), 196.0, 196.0), (date(2024, 7, 16), 195.0, 195.0)],
    )
    tr_q = compute_adjusted_and_total_return_series(
        dp_div, raw_0050_div, quarantine_unverified_pit=True
    )
    r_ex = tr_q.loc[tr_q["date"] == date(2024, 7, 16)].iloc[0]
    assert r_ex["adjustment_status"] == PriceAdjustmentStatus.UNVERIFIED_CORPORATE_ACTIONS.value
    assert bool(r_ex["is_adjustment_valid"]) is False
    assert int(r_ex["tri_segment_id"]) == INVALID_TRI_SEGMENT_ID
    assert pd.isna(r_ex["daily_total_return"])

    # Same protection in open-to-open holding return
    hp_q = compute_open_to_open_holding_return(
        dp_div,
        raw_0050_div,
        symbol="0050",
        entry_date=date(2024, 7, 15),
        exit_date=date(2024, 7, 16),
        quarantine_unverified_pit=True,
    )
    assert hp_q.is_valid is False
    assert hp_q.status == HoldingPeriodReturnStatus.UNVERIFIED_CORPORATE_ACTIONS.value

    # 2. 0050 4-for-1 split (188.65 -> 47.16) with NaT prevents fake -75% crash return
    split_0050 = pd.DataFrame(
        [
            {
                "symbol": "0050",
                "event_type": "STOCK_SPLIT",
                "ex_date": date(2025, 6, 18),
                "available_at": pd.NaT,
                "cash_per_old_share": 0.0,
                "shares_after_per_old_share": 4.0,
                "validation_status": (
                    CorporateActionValidationStatus.INFERRED_FROM_REFERENCE_PRICE.value
                ),
                "source": "finmind",
            }
        ]
    )
    dp_split = _price_rows(
        "0050",
        [(date(2025, 6, 17), 188.65, 188.65), (date(2025, 6, 18), 47.16, 47.16)],
    )
    tr_split = compute_adjusted_and_total_return_series(
        dp_split, split_0050, quarantine_unverified_pit=True
    )
    r_sp = tr_split.loc[tr_split["date"] == date(2025, 6, 18)].iloc[0]
    assert bool(r_sp["is_adjustment_valid"]) is False
    assert r_sp["adjustment_status"] == PriceAdjustmentStatus.UNVERIFIED_CORPORATE_ACTIONS.value


def test_011_fixtures_3481_capred_6548_par_change_and_2888_merger_revisions() -> None:
    # 3. 3481 capital reduction (missing numeric terms + NaT)
    cap_3481 = FinMindProvider._parse_capital_reductions(
        [
            {
                "date": "2024-08-26",
                "stock_id": "3481",
                "ClosingPriceonTheLastTradingDay": 14.55,
                "PostReductionReferencePrice": 15.17,
                "ReasonforCapitalReduction": "Cash refund",
            }
        ]
    )
    dedup_3481 = deduplicate_corporate_actions(
        cap_3481,
        as_of=datetime(2025, 12, 31, 18, 0, tzinfo=TAIPEI_TZ),
        preserve_unverified_pit=True,
    )
    assert len(dedup_3481) == 1
    assert bool(dedup_3481.iloc[0]["pit_quarantined"]) is True
    assert (
        dedup_3481.iloc[0]["validation_status"]
        == CorporateActionValidationStatus.UNSUPPORTED_MISSING_TERMS.value
    )

    # 4. 6548 non-integer 2.5x par value change (90.6 -> 36.24)
    ev_type, ratio, val_st = infer_split_ratio_from_reference_prices(90.6, 36.24, "面額變更")
    assert ev_type == "STOCK_SPLIT"
    assert ratio is None
    assert val_st == CorporateActionValidationStatus.UNSUPPORTED_MISSING_TERMS.value
    par_6548 = pd.DataFrame(
        [
            {
                "symbol": "6548",
                "event_type": ev_type,
                "ex_date": date(2022, 9, 5),
                "available_at": pd.NaT,
                "cash_per_old_share": 0.0,
                "shares_after_per_old_share": float("nan"),
                "validation_status": val_st,
                "source": "finmind",
            }
        ]
    )
    part_6548 = partition_corporate_actions_by_pit(
        par_6548, as_of=datetime(2025, 12, 31, 18, 0, tzinfo=TAIPEI_TZ)
    )
    assert len(part_6548.pit_unverified_quarantined) == 1
    assert bool(part_6548.pit_unverified_quarantined.iloc[0]["return_computable"]) is False

    # 5. 2888 merger 3-revision PIT sequence respects as_of strictly
    rev_2888 = pd.DataFrame(
        [
            {
                "symbol": "2888",
                "event_type": "MERGER",
                "ex_date": date(2025, 7, 24),
                "available_at": datetime(2024, 8, 22, 18, 0, tzinfo=TAIPEI_TZ),
                "revision": 1,
                "source": "mops",
                "notes": "0.6022*2887",
                "validation_status": CorporateActionValidationStatus.UNSUPPORTED_EVENT_TYPE.value,
            },
            {
                "symbol": "2888",
                "event_type": "MERGER",
                "ex_date": date(2025, 7, 24),
                "available_at": datetime(2024, 9, 11, 18, 0, tzinfo=TAIPEI_TZ),
                "revision": 2,
                "source": "mops",
                "notes": "0.6720*2887+0.175*2887I",
                "validation_status": CorporateActionValidationStatus.UNSUPPORTED_EVENT_TYPE.value,
            },
            {
                "symbol": "2888",
                "event_type": "MERGER",
                "ex_date": date(2025, 7, 24),
                "available_at": datetime(2025, 7, 1, 18, 0, tzinfo=TAIPEI_TZ),
                "revision": 3,
                "source": "mops",
                "notes": "final_effective_schedule",
                "validation_status": CorporateActionValidationStatus.UNSUPPORTED_EVENT_TYPE.value,
            },
        ]
    )
    p1 = partition_corporate_actions_by_pit(
        rev_2888, as_of=datetime(2024, 9, 1, 18, 0, tzinfo=TAIPEI_TZ)
    )
    assert len(p1.pit_verified) == 1
    assert int(p1.pit_verified.iloc[0]["revision"]) == 1
    assert p1.future_excluded_count == 2

    p2 = partition_corporate_actions_by_pit(
        rev_2888, as_of=datetime(2024, 10, 1, 18, 0, tzinfo=TAIPEI_TZ)
    )
    assert int(p2.pit_verified.iloc[0]["revision"]) == 2
    assert p2.future_excluded_count == 1
