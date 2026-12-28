"""EXP002A.7.1 — Read-only full offline revalidation of Stage B raw archives.

Strictly READ-ONLY against ``data/exp002a_stage_b/`` and ``data/exp002a_historical/``.
Never modifies raw cache, manifest, fetch_state.jsonl, or provider_coverage.json,
and never issues any network request.

Outputs written exclusively under ``outputs/exp002a_7_1_revalidation/``:
- ``offline_revalidation_summary.json``
- ``offline_revalidation_results.csv``
- ``coverage_reconciliation.csv``
- ``refetch_manifest.json``
"""

from __future__ import annotations

import csv
import gzip
import hashlib
import json
from collections import Counter
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from experiments.exp002a_universe.stage_b_acquisition import (
    DEFAULT_STAGE_A_DIR,
    DEFAULT_STAGE_B_DIR,
    DEFAULT_UNION_CSV,
    MAX_AUTHORIZED_STAGE_B_DATE,
    STAGE_B_START_DATE,
    InvalidEmptyResponseError,
    RequestStatus,
    SchemaDriftError,
    StageBAcquisitionPipeline,
    StageBRequestSpec,
    _parse_roc_or_iso_date,
    stage_b_coverage_to_records,
    validate_manifest_document,
    validate_stage_b_payload,
)
from twquant.data.coverage import evaluate_symbol_coverage
from twquant.domain import TAIPEI_TZ

DEFAULT_REVAL_OUTPUT_DIR = Path("outputs/exp002a_7_1_revalidation")

_CORE_CAPABILITIES: tuple[str, ...] = (
    "CASH_DIVIDEND",
    "STOCK_DIVIDEND",
    "STOCK_SPLIT",
    "REVERSE_SPLIT",
    "CAPITAL_REDUCTION",
    "RIGHTS_ISSUE",
    "PAR_VALUE_CHANGE",
)


def _snapshot_tree_fingerprint(root: Path, *, pattern: str = "*") -> dict[str, Any]:
    """Compute a deterministic read-only fingerprint of files under ``root``."""
    if not root.is_dir():
        return {"exists": False, "file_count": 0, "total_bytes": 0, "tree_sha256": None}
    h = hashlib.sha256()
    count = 0
    total_bytes = 0
    for fp in sorted(p for p in root.rglob(pattern) if p.is_file()):
        st = fp.stat()
        rel = fp.relative_to(root).as_posix()
        h.update(f"{rel}|{st.st_size}|{st.st_mtime_ns}\n".encode())
        count += 1
        total_bytes += st.st_size
    return {
        "exists": True,
        "file_count": count,
        "total_bytes": total_bytes,
        "tree_sha256": h.hexdigest(),
    }


def _snapshot_raw_content_sha(raw_dir: Path) -> dict[str, Any]:
    """Hash every raw file's exact bytes so immutability is cryptographically proven."""
    if not raw_dir.is_dir():
        return {"exists": False, "file_count": 0, "total_bytes": 0, "content_sha256": None}
    h = hashlib.sha256()
    count = 0
    total_bytes = 0
    for fp in sorted(p for p in raw_dir.rglob("*") if p.is_file()):
        data = fp.read_bytes()
        rel = fp.relative_to(raw_dir).as_posix()
        fh = hashlib.sha256(data).hexdigest()
        h.update(f"{rel}|{len(data)}|{fh}\n".encode())
        count += 1
        total_bytes += len(data)
    return {
        "exists": True,
        "file_count": count,
        "total_bytes": total_bytes,
        "content_sha256": h.hexdigest(),
    }


def _legacy_validate_payload(dataset: str, raw_bytes: bytes) -> tuple[bool, str, int]:
    """Reproduce pre-EXP002A.7.1 validator semantics for exact before/after comparison."""
    try:
        payload = json.loads(raw_bytes.decode("utf-8"))
    except Exception as exc:
        return False, f"json_error:{exc}", 0
    if not isinstance(payload, dict):
        return False, "not_object", 0
    if dataset in ("twse_twt49u", "twse_twtauu", "twse_twtb8u"):
        stat = str(payload.get("stat", "")).strip()
        if stat == "OK":
            data = payload.get("data")
            fields = payload.get("fields")
            if not isinstance(data, list) or not isinstance(fields, list):
                return False, "missing_data_or_fields", 0
            if data:
                min_cols = (
                    11 if dataset == "twse_twt49u" else (10 if dataset == "twse_twtauu" else 1)
                )
                if not isinstance(data[0], list) or len(data[0]) < min_cols:
                    return False, "row0_drift", 0
                return True, RequestStatus.SUCCEEDED_NON_EMPTY.value, len(data)
            return True, RequestStatus.SUCCEEDED_EMPTY.value, 0
        return False, f"twse_stat:{stat}", 0
    if dataset == "tpex_exdailyq":
        tables = payload.get("tables")
        if not isinstance(tables, list):
            return False, "missing_tables", 0
        if not tables:
            return True, RequestStatus.SUCCEEDED_EMPTY.value, 0
        rows = tables[0].get("data") if isinstance(tables[0], dict) else None
        if not isinstance(rows, list):
            return False, "missing_rows", 0
        if not rows:
            return True, RequestStatus.SUCCEEDED_EMPTY.value, 0
        if not isinstance(rows[0], list) or len(rows[0]) < 15:
            return False, "row0_drift", 0
        return True, RequestStatus.SUCCEEDED_NON_EMPTY.value, len(rows)
    if dataset.startswith("finmind_"):
        if "status" not in payload or "data" not in payload:
            return False, "missing_status_or_data", 0
        if (
            payload.get("status") not in (200, "200")
            or "success" not in str(payload.get("msg", "")).lower()
        ):
            return False, "non_success", 0
        data = payload.get("data")
        if not isinstance(data, list):
            return False, "data_not_list", 0
        if not data:
            return True, RequestStatus.SUCCEEDED_EMPTY.value, 0
        return True, RequestStatus.SUCCEEDED_NON_EMPTY.value, len(data)
    return False, f"unknown_dataset:{dataset}", 0


def _build_symbol_market_history(
    stage_a_dir: Path,
    target_symbols: set[str],
) -> tuple[dict[str, list[tuple[date, date, str]]], dict[str, str]]:
    """Derive contiguous historical market segments per symbol from Stage A daily prices."""
    px_path = stage_a_dir / "daily_prices.parquet"
    if not px_path.is_file():
        return {}, {}
    df = pd.read_parquet(px_path, columns=["date", "symbol", "market"])
    df["symbol"] = df["symbol"].astype(str).str.strip()
    df = df[df["symbol"].isin(target_symbols)].copy()
    df["market"] = df["market"].astype(str).str.strip().str.upper()
    df["_d"] = pd.to_datetime(df["date"]).dt.date
    df = df.sort_values(["symbol", "_d"], kind="mergesort")

    segments_by_sym: dict[str, list[tuple[date, date, str]]] = {}
    summary_by_sym: dict[str, str] = {}
    for sym, grp in df.groupby("symbol", sort=True):
        sym_s = str(sym)
        dates = grp["_d"].tolist()
        markets = grp["market"].tolist()
        segs: list[tuple[date, date, str]] = []
        if dates:
            cur_s = dates[0]
            cur_e = dates[0]
            cur_m = markets[0]
            for d_val, m_val in zip(dates[1:], markets[1:], strict=True):
                if m_val == cur_m:
                    cur_e = d_val
                else:
                    segs.append((cur_s, cur_e, cur_m))
                    cur_s = d_val
                    cur_e = d_val
                    cur_m = m_val
            segs.append((cur_s, cur_e, cur_m))
        segments_by_sym[sym_s] = segs
        uniq_mkts = sorted({m for _, _, m in segs if m in {"TWSE", "TPEX"}})
        if len(uniq_mkts) > 1:
            summary_by_sym[sym_s] = "BOARD_TRANSFER"
        elif len(uniq_mkts) == 1:
            summary_by_sym[sym_s] = uniq_mkts[0]
        else:
            summary_by_sym[sym_s] = "UNKNOWN"
    return segments_by_sym, summary_by_sym


def _extract_official_symbols(
    stage_b_dir: Path,
    requests: list[dict[str, Any]],
) -> dict[str, dict[str, set[str]]]:
    """Build symbol-hit sets from official bulk archives for empty-response cross-checking."""
    hits: dict[str, dict[str, set[str]]] = {
        "twse_twt49u": {"symbols": set()},
        "twse_twtauu": {"symbols": set()},
        "twse_twtb8u": {"symbols": set()},
        "tpex_exdailyq": {"symbols": set()},
    }
    for r in requests:
        ds = str(r["dataset"])
        if ds not in hits:
            continue
        rid = str(r["request_id"])
        gz = stage_b_dir / "raw" / ds / f"{rid}.json.gz"
        if not gz.is_file():
            continue
        payload = json.loads(gzip.decompress(gz.read_bytes()).decode("utf-8"))
        if ds.startswith("twse_"):
            for row in payload.get("data") or []:
                if isinstance(row, list) and len(row) >= 2:
                    hits[ds]["symbols"].add(str(row[1]).strip())
        elif ds == "tpex_exdailyq":
            tables = payload.get("tables") or []
            if tables and isinstance(tables[0], dict):
                for row in tables[0].get("data") or []:
                    if isinstance(row, list) and len(row) >= 2:
                        hits[ds]["symbols"].add(str(row[1]).strip())
    return hits


def run_offline_revalidation(
    *,
    stage_b_dir: Path = DEFAULT_STAGE_B_DIR,
    stage_a_dir: Path = DEFAULT_STAGE_A_DIR,
    union_csv: Path = DEFAULT_UNION_CSV,
    output_dir: Path = DEFAULT_REVAL_OUTPUT_DIR,
) -> dict[str, Any]:
    """Execute complete read-only EXP002A.7.1 offline revalidation of Stage B archives."""
    output_dir.mkdir(parents=True, exist_ok=True)
    raw_dir = stage_b_dir / "raw"

    # 1. Pre-run immutability snapshots
    stage_a_before = _snapshot_tree_fingerprint(stage_a_dir)
    stage_b_raw_before = _snapshot_raw_content_sha(raw_dir)
    stage_b_meta_before = _snapshot_tree_fingerprint(stage_b_dir / "manifest")
    stage_b_state_before = _snapshot_tree_fingerprint(stage_b_dir / "state")

    pipeline = StageBAcquisitionPipeline(
        stage_b_dir=stage_b_dir,
        union_csv=union_csv,
        stage_a_dir=stage_a_dir,
        output_dir=output_dir,
    )
    manifest = json.loads(pipeline.manifest_path.read_text(encoding="utf-8"))
    manifest_check = validate_manifest_document(manifest)
    state, corrupt_state_entries = pipeline._load_state_with_diagnostics()
    cov_doc = json.loads(pipeline.coverage_path.read_text(encoding="utf-8"))
    requests: list[dict[str, Any]] = list(manifest.get("requests") or [])

    official_hits = _extract_official_symbols(stage_b_dir, requests)
    req_symbols = {
        str(s["symbol"]).strip()
        for s in (manifest.get("securities") or [])
        if s.get("symbol") is not None
    }
    mkt_segs_by_sym, mkt_class_by_sym = _build_symbol_market_history(stage_a_dir, req_symbols)

    # 2. Revalidate every single raw file (1,954 requests)
    rows_out: list[dict[str, Any]] = []
    reclass_counts: Counter[str] = Counter()
    empty_reclass_counts: Counter[str] = Counter()
    empty_crosscheck_anomalies: list[dict[str, Any]] = []
    refetch_requests: list[dict[str, Any]] = []
    total_records_verified = 0
    payment_dates_in_2026: list[dict[str, Any]] = []
    economic_dates_in_2026: list[dict[str, Any]] = []

    for r_dict in requests:
        req = StageBRequestSpec.from_dict(r_dict)
        rec = state.get(req.request_id)
        gz_path = raw_dir / req.dataset / f"{req.request_id}.json.gz"

        old_ok = False
        old_status = "MISSING"
        old_rows = 0
        new_ok = False
        new_status = "MISSING"
        new_rows = 0
        new_error = ""
        sha_ok = False
        is_empty_auth = False
        empty_class = "NOT_EMPTY"
        reval_class = "requires_refetch"

        if not gz_path.is_file() or rec is None:
            new_error = "missing_raw_archive_or_state"
            reval_class = "requires_refetch"
        else:
            try:
                raw_bytes = gzip.decompress(gz_path.read_bytes())
                actual_sha = hashlib.sha256(raw_bytes).hexdigest()
                sha_ok = actual_sha == str(rec.get("sha256") or "")
            except (OSError, EOFError) as exc:
                raw_bytes = b""
                new_error = f"corrupt_gzip:{exc}"
                reval_class = "newly_quarantined"

            if raw_bytes:
                old_ok, old_status, old_rows = _legacy_validate_payload(req.dataset, raw_bytes)
                try:
                    new_res = validate_stage_b_payload(
                        req.dataset,
                        raw_bytes,
                        expected_symbol=req.symbol,
                        min_date=req.start_date,
                        max_date=req.end_date,
                        market_scope=req.security_role,
                    )
                    new_ok = True
                    new_status = new_res.status.value
                    new_rows = new_res.row_count
                    is_empty_auth = new_res.is_empty_authoritative
                    total_records_verified += new_rows
                except (SchemaDriftError, InvalidEmptyResponseError) as exc:
                    new_ok = False
                    new_status = "INVALID"
                    new_error = str(exc)

                if new_ok and sha_ok:
                    if new_status == RequestStatus.SUCCEEDED_EMPTY.value:
                        sym_s = req.symbol or ""
                        mkt_cls = mkt_class_by_sym.get(sym_s, "UNKNOWN")
                        if req.dataset == "finmind_capred":
                            if sym_s in official_hits["twse_twtauu"]["symbols"]:
                                empty_class = "CONFLICT_OFFICIAL_TWTAUU_HAS_EVENT"
                                empty_crosscheck_anomalies.append(
                                    {
                                        "request_id": req.request_id,
                                        "symbol": sym_s,
                                        "market_class": mkt_cls,
                                        "dataset": req.dataset,
                                        "reason": "finmind_capred_empty_but_twse_twtauu_non_empty",
                                    }
                                )
                                reval_class = "unverified_empty"
                            elif mkt_cls == "TPEX":
                                empty_class = "AUTHORITATIVE_ENVELOPE_EMPTY_NO_OFFICIAL_TPEX_CAPRED"
                                reval_class = "unchanged_valid"
                            else:
                                empty_class = "AUTHORITATIVE_EMPTY_CROSSCHECKED"
                                reval_class = "unchanged_valid"
                        elif req.dataset == "finmind_dividend":
                            in_twse = sym_s in official_hits["twse_twt49u"]["symbols"]
                            in_tpex = sym_s in official_hits["tpex_exdailyq"]["symbols"]
                            if in_twse or in_tpex:
                                empty_class = "CONFLICT_OFFICIAL_EXRIGHT_HAS_EVENT"
                                empty_crosscheck_anomalies.append(
                                    {
                                        "request_id": req.request_id,
                                        "symbol": sym_s,
                                        "market_class": mkt_cls,
                                        "dataset": req.dataset,
                                        "in_twse_twt49u": in_twse,
                                        "in_tpex_exdailyq": in_tpex,
                                        "reason": "finmind_dividend_empty_but_official_non_empty",
                                    }
                                )
                                reval_class = "unverified_empty"
                            else:
                                empty_class = "AUTHORITATIVE_EMPTY_CROSSCHECKED"
                                reval_class = "unchanged_valid"
                        else:
                            empty_class = "AUTHORITATIVE_EMPTY"
                            reval_class = "unchanged_valid"
                        empty_reclass_counts[empty_class] += 1
                    else:
                        reval_class = "unchanged_valid"
                elif not sha_ok:
                    reval_class = "newly_quarantined"
                    new_error = f"sha256_mismatch;{new_error}".strip(";")
                else:
                    reval_class = "newly_invalid"

                # Track legitimate 2026 payment dates vs any forbidden 2026 economic dates
                if req.dataset == "finmind_dividend":
                    payload = json.loads(raw_bytes.decode("utf-8"))
                    for row in payload.get("data") or []:
                        if not isinstance(row, dict):
                            continue
                        pay_raw = str(row.get("CashDividendPaymentDate") or "").strip()
                        if pay_raw:
                            pd_val = _parse_roc_or_iso_date(pay_raw)
                            if pd_val is not None and pd_val > MAX_AUTHORIZED_STAGE_B_DATE:
                                payment_dates_in_2026.append(
                                    {
                                        "request_id": req.request_id,
                                        "symbol": req.symbol,
                                        "ex_date": row.get("CashExDividendTradingDate"),
                                        "board_date": row.get("date"),
                                        "payment_date": pay_raw,
                                    }
                                )
                        for ek in (
                            "date",
                            "CashExDividendTradingDate",
                            "StockExDividendTradingDate",
                        ):
                            ev_raw = str(row.get(ek) or "").strip()
                            if ev_raw:
                                ed_val = _parse_roc_or_iso_date(ev_raw)
                                if ed_val is not None and ed_val > MAX_AUTHORIZED_STAGE_B_DATE:
                                    economic_dates_in_2026.append(
                                        {
                                            "request_id": req.request_id,
                                            "symbol": req.symbol,
                                            "field": ek,
                                            "value": ev_raw,
                                        }
                                    )

        reclass_counts[reval_class] += 1
        if reval_class in ("newly_invalid", "newly_quarantined", "requires_refetch"):
            refetch_requests.append(
                {
                    "request_id": req.request_id,
                    "dataset": req.dataset,
                    "symbol": req.symbol,
                    "reason": new_error or reval_class,
                    "reval_class": reval_class,
                }
            )

        rows_out.append(
            {
                "request_id": req.request_id,
                "provider": req.provider,
                "dataset": req.dataset,
                "symbol": req.symbol or "",
                "security_role": req.security_role,
                "start_date": req.start_date,
                "end_date": req.end_date,
                "sha256_ok": sha_ok,
                "old_valid": old_ok,
                "old_status": old_status,
                "old_rows": old_rows,
                "new_valid": new_ok,
                "new_status": new_status,
                "new_rows": new_rows,
                "is_empty_authoritative": is_empty_auth,
                "empty_reclassification": empty_class,
                "reval_class": reval_class,
                "error": new_error,
            }
        )

    # 3. Separated validate() report on existing read-only Stage B directory
    pipe_validation = pipeline.validate()

    # 4. Market-aware coverage reconciliation across all 963 symbols
    cov_records = stage_b_coverage_to_records(cov_doc)
    cov_rows: list[dict[str, Any]] = []
    cov_by_role_mkt: Counter[str] = Counter()
    for sec in sorted(
        manifest.get("securities") or [],
        key=lambda x: (str(x.get("role", "")), str(x.get("symbol", ""))),
    ):
        sym = str(sec["symbol"]).strip()
        role = str(sec["role"]).strip()
        req_start = date.fromisoformat(str(sec.get("start_date", STAGE_B_START_DATE.isoformat())))
        req_end = date.fromisoformat(
            str(sec.get("end_date", MAX_AUTHORIZED_STAGE_B_DATE.isoformat()))
        )
        segs = mkt_segs_by_sym.get(sym, [])
        mkt_cls = mkt_class_by_sym.get(sym, "UNKNOWN")
        # For combined check across requested [req_start, req_end], plus official-only check
        # across the symbol's actual observed exchange-listed span (avoiding Jan 1-2 holiday noise).
        eff_start = segs[0][0] if segs else req_start
        eff_end = segs[-1][1] if segs else req_end
        combined_assess = evaluate_symbol_coverage(
            cov_records,
            dataset="corporate_actions",
            symbol=sym,
            required_start=req_start,
            required_end=req_end,
            required_capabilities=_CORE_CAPABILITIES,
            market_intervals=segs if segs else None,
        )
        official_only_recs = [r for r in cov_records if r.provider in ("twse", "tpex")]
        official_capred = evaluate_symbol_coverage(
            official_only_recs,
            dataset="corporate_actions",
            symbol=sym,
            required_start=eff_start,
            required_end=eff_end,
            required_capabilities=("CAPITAL_REDUCTION",),
            market_intervals=segs if segs else None,
        )
        official_div = evaluate_symbol_coverage(
            official_only_recs,
            dataset="corporate_actions",
            symbol=sym,
            required_start=eff_start,
            required_end=eff_end,
            required_capabilities=("CASH_DIVIDEND", "STOCK_DIVIDEND"),
            market_intervals=segs if segs else None,
        )
        cov_by_role_mkt[f"{role}|{mkt_cls}|{combined_assess.status.value}"] += 1
        cov_rows.append(
            {
                "symbol": sym,
                "security_role": role,
                "market_class": mkt_cls,
                "market_segment_count": len(segs),
                "required_start": req_start.isoformat(),
                "required_end": req_end.isoformat(),
                "observed_span_start": eff_start.isoformat(),
                "observed_span_end": eff_end.isoformat(),
                "combined_status": combined_assess.status.value,
                "combined_missing_capabilities": ";".join(combined_assess.missing_capabilities),
                "official_dividend_status": official_div.status.value,
                "official_capred_status": official_capred.status.value,
            }
        )

    # 5. Post-run immutability verification
    stage_a_after = _snapshot_tree_fingerprint(stage_a_dir)
    stage_b_raw_after = _snapshot_raw_content_sha(raw_dir)
    stage_b_meta_after = _snapshot_tree_fingerprint(stage_b_dir / "manifest")
    stage_b_state_after = _snapshot_tree_fingerprint(stage_b_dir / "state")

    immutability = {
        "stage_a_unchanged": stage_a_before == stage_a_after,
        "stage_b_raw_unchanged": stage_b_raw_before == stage_b_raw_after,
        "stage_b_manifest_unchanged": stage_b_meta_before == stage_b_meta_after,
        "stage_b_state_unchanged": stage_b_state_before == stage_b_state_after,
        "stage_a_fingerprint": stage_a_after,
        "stage_b_raw_fingerprint": stage_b_raw_after,
    }

    # 6. Persist isolated outputs
    results_csv = output_dir / "offline_revalidation_results.csv"
    with results_csv.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows_out[0].keys()))
        writer.writeheader()
        writer.writerows(rows_out)

    cov_csv = output_dir / "coverage_reconciliation.csv"
    with cov_csv.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(cov_rows[0].keys()))
        writer.writeheader()
        writer.writerows(cov_rows)

    refetch_doc = {
        "schema_version": "exp002a_7_1_refetch_manifest_v1",
        "generated_at": datetime.now(tz=TAIPEI_TZ).isoformat(),
        "total_refetch_required": len(refetch_requests),
        "requests": refetch_requests,
    }
    (output_dir / "refetch_manifest.json").write_text(
        json.dumps(refetch_doc, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    # Summarize cross-market official coverage
    official_capred_by_mkt = Counter(
        f"{r['market_class']}|{r['official_capred_status']}" for r in cov_rows
    )
    official_div_by_mkt = Counter(
        f"{r['market_class']}|{r['official_dividend_status']}" for r in cov_rows
    )
    combined_by_status = Counter(r["combined_status"] for r in cov_rows)

    summary = {
        "schema_version": "exp002a_7_1_offline_revalidation_v1",
        "generated_at": datetime.now(tz=TAIPEI_TZ).isoformat(),
        "read_only": True,
        "network_requests_executed": 0,
        "manifest_validation": manifest_check,
        "pipeline_validation": pipe_validation,
        "corrupt_state_lines": len(corrupt_state_entries),
        "total_manifest_requests": len(requests),
        "total_raw_records_verified": total_records_verified,
        "reclassification_counts": dict(sorted(reclass_counts.items())),
        "empty_response_total": sum(empty_reclass_counts.values()),
        "empty_response_reclassification": dict(sorted(empty_reclass_counts.items())),
        "empty_crosscheck_anomalies": empty_crosscheck_anomalies,
        "economic_dates_after_2025_12_31": economic_dates_in_2026,
        "legitimate_settlement_payment_dates_in_2026_count": len(payment_dates_in_2026),
        "legitimate_settlement_payment_dates_in_2026": payment_dates_in_2026,
        "refetch_required_count": len(refetch_requests),
        "market_aware_coverage_summary": {
            "total_symbols": len(cov_rows),
            "combined_by_status": dict(sorted(combined_by_status.items())),
            "by_role_market_combined_status": dict(sorted(cov_by_role_mkt.items())),
            "official_dividend_by_market_class": dict(sorted(official_div_by_mkt.items())),
            "official_capred_by_market_class": dict(sorted(official_capred_by_mkt.items())),
            "board_transfer_symbols_count": sum(
                1 for r in cov_rows if r["market_class"] == "BOARD_TRANSFER"
            ),
            "tpex_symbols_count": sum(1 for r in cov_rows if r["market_class"] == "TPEX"),
            "twse_symbols_count": sum(1 for r in cov_rows if r["market_class"] == "TWSE"),
        },
        "immutability_verification": immutability,
        "note_on_legacy_coverage_sync": (
            "Legacy provider_coverage.json predates market/source_request_id fields; "
            "stage_b_coverage_to_records() derives canonical market from security_role "
            "read-only without mutating provider_coverage.json."
        ),
    }
    (output_dir / "offline_revalidation_summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return summary


if __name__ == "__main__":
    result = run_offline_revalidation()
    print(json.dumps(result, indent=2, ensure_ascii=False))
