"""EXP002A.6 — Offline Stage B Acquisition Coverage & Integrity Reporter.

Produces:
- ``outputs/exp002a_6_stage_b/stage_b_acquisition_summary.json``
- ``outputs/exp002a_6_stage_b/stage_b_coverage_summary.csv``
- ``outputs/exp002a_6_stage_b/stage_b_failed_requests.csv``
- ``outputs/exp002a_6_stage_b/stage_b_event_inventory.csv``

Strictly read-only with respect to ``data/exp002a_stage_b/`` and
``data/exp002a_historical/``. Never prints or persists any secret tokens.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from experiments.exp002a_universe.stage_b_acquisition import (
    DEFAULT_STAGE_B_DIR,
    DEFAULT_TERMINAL_REVISIONS_CSV,
    MAX_AUTHORIZED_STAGE_B_DATE,
    RequestStatus,
    validate_manifest_document,
    validate_stage_b_payload,
)
from twquant.domain import TAIPEI_TZ

DEFAULT_REPORT_OUT_DIR = Path("outputs/exp002a_6_stage_b")
DEFAULT_STAGE_A_ROOT = Path("data/exp002a_historical")
DEFAULT_BASELINE_FP = DEFAULT_REPORT_OUT_DIR / "stage_a_baseline_fingerprint.json"

_DATE_KEYS_FINMIND = ("date", "CashExDividendTradingDate", "StockExDividendTradingDate")


def _parse_roc_to_iso(val: Any) -> str | None:
    text = str(val or "").strip().replace("年", "/").replace("月", "/").replace("日", "")
    parts = text.split("/")
    if len(parts) != 3:
        return None
    try:
        y = int(parts[0]) + 1911
        m = int(parts[1])
        d = int(parts[2])
        return date(y, m, d).isoformat()
    except ValueError:
        return None


def _extract_payload_dates_and_symbols(
    dataset: str, payload: dict[str, Any]
) -> tuple[list[str], list[str], int]:
    """Return ``(iso_dates, symbols, row_count)`` from a validated raw provider JSON payload."""
    dates: list[str] = []
    syms: list[str] = []
    row_count = 0

    if dataset in ("twse_twt49u", "twse_twtauu", "twse_twtb8u"):
        rows = payload.get("data") or []
        row_count = len(rows)
        for rec in rows:
            if not isinstance(rec, list) or not rec:
                continue
            d_iso = _parse_roc_to_iso(rec[0])
            if d_iso:
                dates.append(d_iso)
            if len(rec) > 1 and str(rec[1]).strip():
                syms.append(str(rec[1]).strip())
    elif dataset == "tpex_exdailyq":
        tables = payload.get("tables") or []
        rows = (tables[0].get("data") or []) if tables and isinstance(tables[0], dict) else []
        row_count = len(rows)
        for rec in rows:
            if not isinstance(rec, list) or not rec:
                continue
            d_iso = _parse_roc_to_iso(rec[0])
            if d_iso:
                dates.append(d_iso)
            if len(rec) > 1 and str(rec[1]).strip():
                syms.append(str(rec[1]).strip())
    elif dataset.startswith("finmind_"):
        rows = payload.get("data") or []
        row_count = len(rows)
        for rec in rows:
            if not isinstance(rec, dict):
                continue
            for dk in _DATE_KEYS_FINMIND:
                dv = str(rec.get(dk) or "").strip()
                if len(dv) >= 10 and dv[4] == "-" and dv[7] == "-":
                    dates.append(dv[:10])
                    break
            sid = str(rec.get("stock_id") or "").strip()
            if sid:
                syms.append(sid)

    return dates, syms, row_count


def _verify_stage_a_unchanged(stage_a_root: Path, baseline_fp_path: Path) -> dict[str, Any]:
    if not baseline_fp_path.is_file():
        return {"checked": False, "unchanged": None, "reason": "baseline fingerprint missing"}

    base = json.loads(baseline_fp_path.read_text(encoding="utf-8"))
    raw_root = stage_a_root / "raw"
    proc_root = stage_a_root / "processed"
    raw_files = sorted(p for p in raw_root.rglob("*") if p.is_file())
    raw_bytes = sum(p.stat().st_size for p in raw_files)
    raw_manifests = {
        str(p.relative_to(raw_root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in raw_files
        if p.name == "_manifest.jsonl"
    }
    proc_files = sorted(p for p in proc_root.rglob("*.parquet") if p.is_file())
    proc_hashes = {
        str(p.relative_to(proc_root)): {
            "bytes": p.stat().st_size,
            "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
        }
        for p in proc_files
    }
    mismatches: list[str] = []
    if len(raw_files) != base["stage_a_raw_file_count"]:
        mismatches.append(f"raw_file_count:{base['stage_a_raw_file_count']}->{len(raw_files)}")
    if raw_bytes != base["stage_a_raw_total_bytes"]:
        mismatches.append(f"raw_bytes:{base['stage_a_raw_total_bytes']}->{raw_bytes}")
    if raw_manifests != base["stage_a_raw_manifest_hashes"]:
        mismatches.append("raw_manifest_hashes_changed")
    if proc_hashes != base["stage_a_processed_parquet_hashes"]:
        mismatches.append("processed_parquet_hashes_changed")
    return {
        "checked": True,
        "unchanged": len(mismatches) == 0,
        "raw_file_count": len(raw_files),
        "raw_total_bytes": raw_bytes,
        "processed_parquet_count": len(proc_hashes),
        "mismatches": mismatches,
    }


def generate_stage_b_report(
    *,
    stage_b_dir: Path = DEFAULT_STAGE_B_DIR,
    output_dir: Path = DEFAULT_REPORT_OUT_DIR,
    stage_a_root: Path = DEFAULT_STAGE_A_ROOT,
    baseline_fp_path: Path = DEFAULT_BASELINE_FP,
    terminal_revisions_csv: Path = DEFAULT_TERMINAL_REVISIONS_CSV,
) -> dict[str, Any]:
    """Audit ``data/exp002a_stage_b/`` and emit all four EXP002A.6 structured artifacts."""
    output_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = stage_b_dir / "manifest" / "stage_b_request_manifest.json"
    state_path = stage_b_dir / "state" / "fetch_state.jsonl"
    raw_dir = stage_b_dir / "raw"

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    m_val = validate_manifest_document(manifest)

    # Parse full state history for retry/quarantine stats & latest status
    latest_state: dict[str, dict[str, Any]] = {}
    state_event_counts: dict[str, int] = {}
    total_attempts = 0
    retry_requests = 0
    if state_path.is_file():
        for line in state_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            rec = json.loads(line)
            rid = str(rec.get("request_id", ""))
            st = str(rec.get("status", ""))
            state_event_counts[st] = state_event_counts.get(st, 0) + 1
            att = int(rec.get("attempts") or 0)
            total_attempts += att
            if att > 1:
                retry_requests += 1
            if rid:
                latest_state[rid] = rec

    # Inspect every manifest request and validate cached gzip archives
    coverage_rows: list[dict[str, Any]] = []
    failed_rows: list[dict[str, Any]] = []
    event_inv_rows: list[dict[str, Any]] = []
    seen_response_shas: dict[str, list[str]] = {}
    corrupt_gz_ids: list[str] = []
    sha_mismatch_ids: list[str] = []
    schema_drift_ids: list[str] = []
    unexpected_2026_hits: list[dict[str, Any]] = []
    fetched_timestamps: list[str] = []
    total_raw_bytes = 0
    total_gzip_bytes = 0
    by_status: dict[str, int] = {s.value: 0 for s in RequestStatus}
    by_provider_status: dict[str, dict[str, int]] = {}
    by_dataset_status: dict[str, dict[str, int]] = {}

    for req in manifest.get("requests") or []:
        rid = str(req["request_id"])
        prov = str(req["provider"])
        ds = str(req["dataset"])
        sym = req.get("symbol")
        sym_str = str(sym) if sym is not None else ""
        role = str(req.get("security_role") or "")
        rec = latest_state.get(rid)
        st = (
            str(rec.get("status", RequestStatus.NOT_FETCHED.value))
            if rec
            else (RequestStatus.NOT_FETCHED.value)
        )
        by_status[st] = by_status.get(st, 0) + 1
        by_provider_status.setdefault(prov, {})
        by_provider_status[prov][st] = by_provider_status[prov].get(st, 0) + 1
        by_dataset_status.setdefault(ds, {})
        by_dataset_status[ds][st] = by_dataset_status[ds].get(st, 0) + 1

        raw_b = 0
        gz_b = 0
        row_cnt = 0
        is_empty_auth = False
        sha_val = ""
        fetched_at = ""
        min_d = ""
        max_d = ""
        count_2026 = 0
        integrity_ok = True

        if rec:
            fetched_at = str(rec.get("fetched_at") or "")
            if fetched_at:
                fetched_timestamps.append(fetched_at)
            row_cnt = int(rec.get("row_count") or 0)
            is_empty_auth = bool(rec.get("is_empty_authoritative", False))
            sha_val = str(rec.get("sha256") or "")
            raw_b = int(rec.get("raw_bytes") or 0)
            gz_b = int(rec.get("gzip_bytes") or 0)

        if st in (RequestStatus.SUCCEEDED_NON_EMPTY.value, RequestStatus.SUCCEEDED_EMPTY.value):
            total_raw_bytes += raw_b
            total_gzip_bytes += gz_b
            gz_path = raw_dir / ds / f"{rid}.json.gz"
            if not gz_path.is_file():
                integrity_ok = False
                corrupt_gz_ids.append(rid)
            else:
                try:
                    raw_bytes = gzip.decompress(gz_path.read_bytes())
                except (OSError, EOFError):
                    integrity_ok = False
                    corrupt_gz_ids.append(rid)
                    raw_bytes = b""
                if raw_bytes:
                    actual_sha = hashlib.sha256(raw_bytes).hexdigest()
                    if actual_sha != sha_val:
                        integrity_ok = False
                        sha_mismatch_ids.append(rid)
                    seen_response_shas.setdefault(actual_sha, []).append(rid)
                    try:
                        validate_stage_b_payload(
                            ds,
                            raw_bytes,
                            expected_symbol=sym_str or None,
                            min_date=req.get("start_date"),
                            max_date=req.get("end_date"),
                            market_scope=role,
                        )
                        payload = json.loads(raw_bytes.decode("utf-8"))
                        p_dates, p_syms, p_cnt = _extract_payload_dates_and_symbols(ds, payload)
                        row_cnt = p_cnt
                        if p_dates:
                            min_d = min(p_dates)
                            max_d = max(p_dates)
                            future_d = [
                                d for d in p_dates if d > MAX_AUTHORIZED_STAGE_B_DATE.isoformat()
                            ]
                            count_2026 = len(future_d)
                            if count_2026 > 0:
                                unexpected_2026_hits.append(
                                    {
                                        "request_id": rid,
                                        "dataset": ds,
                                        "symbol": sym_str,
                                        "count_2026": count_2026,
                                        "sample_dates": sorted(set(future_d))[:5],
                                    }
                                )
                        event_inv_rows.append(
                            {
                                "request_id": rid,
                                "provider": prov,
                                "dataset": ds,
                                "symbol": sym_str,
                                "security_role": role,
                                "status": st,
                                "row_count": p_cnt,
                                "unique_symbols_in_payload": len(set(p_syms)),
                                "min_event_date": min_d,
                                "max_event_date": max_d,
                                "records_after_2025_12_31": count_2026,
                            }
                        )
                    except Exception:
                        integrity_ok = False
                        schema_drift_ids.append(rid)

        elif st in (RequestStatus.FAILED.value, RequestStatus.QUARANTINED.value):
            failed_rows.append(
                {
                    "request_id": rid,
                    "provider": prov,
                    "dataset": ds,
                    "symbol": sym_str,
                    "security_role": role,
                    "status": st,
                    "http_status": rec.get("http_status") if rec else None,
                    "attempts": rec.get("attempts") if rec else 0,
                    "error": rec.get("error") if rec else "",
                    "fetched_at": fetched_at,
                }
            )

        coverage_rows.append(
            {
                "request_id": rid,
                "provider": prov,
                "dataset": ds,
                "symbol": sym_str,
                "security_role": role,
                "start_date": req["start_date"],
                "end_date": req["end_date"],
                "capabilities": "|".join(req.get("capabilities") or ()),
                "request_status": st,
                "is_empty_authoritative": is_empty_auth,
                "row_count": row_cnt,
                "raw_bytes": raw_b,
                "gzip_bytes": gz_b,
                "sha256": sha_val,
                "min_event_date": min_d,
                "max_event_date": max_d,
                "records_after_2025_12_31": count_2026,
                "integrity_ok": integrity_ok,
                "fetched_at": fetched_at,
                "schema_version": req.get("schema_version", ""),
            }
        )

    cov_df = pd.DataFrame(coverage_rows)
    fail_df = pd.DataFrame(failed_rows)
    inv_df = pd.DataFrame(event_inv_rows)
    cov_df.to_csv(output_dir / "stage_b_coverage_summary.csv", index=False)
    fail_df.to_csv(output_dir / "stage_b_failed_requests.csv", index=False)
    inv_df.to_csv(output_dir / "stage_b_event_inventory.csv", index=False)

    # Duplicate response SHA-256 (excluding identical authoritative empty responses)
    non_empty_sha_dups = {
        sha: rids
        for sha, rids in seen_response_shas.items()
        if len(rids) > 1
        and any(
            latest_state.get(r, {}).get("status") == RequestStatus.SUCCEEDED_NON_EMPTY.value
            for r in rids
        )
    }

    # Special symbol spotlight (0050, 2888, 2887I, 3481, 2448, 2330)
    spotlight_syms = ("0050", "2330", "2448", "2887", "2887I", "2888", "3481", "3714")
    spotlight: dict[str, Any] = {}
    cov_by_sym = cov_df.loc[cov_df["symbol"].isin(spotlight_syms)]
    for s in spotlight_syms:
        sub = cov_by_sym.loc[cov_by_sym["symbol"] == s]
        spotlight[s] = sub[
            [
                "request_id",
                "dataset",
                "security_role",
                "request_status",
                "row_count",
                "is_empty_authoritative",
                "min_event_date",
                "max_event_date",
                "records_after_2025_12_31",
            ]
        ].to_dict(orient="records")

    # Separate terminal merger evidence inventory (distinct from corporate action provider coverage)
    terminal_evidence_summary: dict[str, Any] = {"available": False}
    if terminal_revisions_csv.is_file():
        tr_df = pd.read_csv(terminal_revisions_csv, dtype={"symbol": str})
        terminal_evidence_summary = {
            "available": True,
            "source_file": str(terminal_revisions_csv),
            "separate_from_corporate_action_provider_coverage": True,
            "total_revision_rows": len(tr_df),
            "unique_symbols": int(tr_df["symbol"].nunique()),
            "in_research_period_symbols": int(
                tr_df.loc[
                    tr_df["period_classification"] == "IN_RESEARCH_PERIOD", "symbol"
                ].nunique()
            ),
            "holdout_2026_symbols": int(
                tr_df.loc[
                    tr_df["period_classification"] == "OUTSIDE_RESEARCH_PERIOD_2026_HOLDOUT",
                    "symbol",
                ].nunique()
            ),
        }

    # Elapsed time from earliest to latest fetched_at in state
    elapsed_wall_s = 0.0
    if len(fetched_timestamps) >= 2:
        ts_objs = sorted(datetime.fromisoformat(t) for t in fetched_timestamps)
        elapsed_wall_s = round((ts_objs[-1] - ts_objs[0]).total_seconds(), 2)

    stage_a_check = _verify_stage_a_unchanged(stage_a_root, baseline_fp_path)

    total_reqs = len(manifest.get("requests") or [])
    completed_reqs = (
        by_status[RequestStatus.SUCCEEDED_NON_EMPTY.value]
        + by_status[RequestStatus.SUCCEEDED_EMPTY.value]
    )
    summary = {
        "schema_version": "exp002a_6_stage_b_summary_v1",
        "generated_at": datetime.now(tz=TAIPEI_TZ).isoformat(),
        "manifest_validation": m_val,
        "scope_summary": manifest.get("scope_summary"),
        "request_progress": {
            "total_requests": total_reqs,
            "completed_requests": completed_reqs,
            "remaining_requests": total_reqs - completed_reqs,
            "completion_pct": round(100.0 * completed_reqs / max(1, total_reqs), 2),
            "by_status": by_status,
            "by_provider": by_provider_status,
            "by_dataset": by_dataset_status,
            "total_attempts": total_attempts,
            "retry_requests": retry_requests,
            "state_event_counts": state_event_counts,
        },
        "transfer_and_disk": {
            "elapsed_wall_seconds_observed": elapsed_wall_s,
            "raw_uncompressed_bytes": total_raw_bytes,
            "raw_uncompressed_mb_decimal": round(total_raw_bytes / 1_000_000.0, 3),
            "raw_uncompressed_mib_binary": round(total_raw_bytes / (1024.0 * 1024.0), 3),
            "raw_gzip_disk_bytes": total_gzip_bytes,
            "raw_gzip_disk_mb_decimal": round(total_gzip_bytes / 1_000_000.0, 3),
            "raw_gzip_disk_mib_binary": round(total_gzip_bytes / (1024.0 * 1024.0), 3),
            "compression_ratio": (
                round(total_gzip_bytes / total_raw_bytes, 4) if total_raw_bytes > 0 else None
            ),
        },
        "integrity_checks": {
            "duplicate_manifest_request_ids": m_val["request_count"] - m_val["unique_request_ids"],
            "duplicate_manifest_dedup_keys": m_val["request_count"] - m_val["unique_dedup_keys"],
            "non_empty_duplicate_response_shas": non_empty_sha_dups,
            "corrupt_gzip_ids": corrupt_gz_ids,
            "sha256_mismatch_ids": sha_mismatch_ids,
            "schema_drift_ids": schema_drift_ids,
            "unexpected_2026_hits": unexpected_2026_hits,
            "leading_zero_0050_present": "0050" in set(cov_df["symbol"].tolist()),
            "preferred_2887I_present": "2887I" in set(cov_df["symbol"].tolist()),
            "stage_a_unchanged_check": stage_a_check,
        },
        "special_symbol_spotlight": spotlight,
        "terminal_merger_evidence_separate": terminal_evidence_summary,
    }
    (output_dir / "stage_b_acquisition_summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="EXP002A.6 Stage B Coverage & Integrity Reporter")
    parser.add_argument("--stage-b-dir", type=Path, default=DEFAULT_STAGE_B_DIR)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_REPORT_OUT_DIR)
    parser.add_argument("--stage-a-root", type=Path, default=DEFAULT_STAGE_A_ROOT)
    parser.add_argument("--baseline-fp", type=Path, default=DEFAULT_BASELINE_FP)
    args = parser.parse_args(argv)
    summary = generate_stage_b_report(
        stage_b_dir=args.stage_b_dir,
        output_dir=args.output_dir,
        stage_a_root=args.stage_a_root,
        baseline_fp_path=args.baseline_fp,
    )
    print(json.dumps(summary["request_progress"], indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
