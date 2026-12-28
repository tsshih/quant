"""Part G: C1 1,785-symbol terminal dependency audit & dry-run manifest (EXP003B.2).

100% offline, read-only against Stage A/B & EXP003B.1 CSVs, ZERO FinMind API usage.
Dynamically verifies (zero hardcoded counts):
- C1 union symbols
- Incremental ordinary stocks vs Stage B 963 manifest
- Additional settlement dependencies (2883B, 3716, 3717)
- ALL pre-2026 delisted / terminated symbols inside C1 (both 20 in EXP002A.4B and 34 incremental)
  checking exact holding-month crossing & documented successor dependencies.

Outputs under ``experiments/exp003b_2_foundation/``:
- ``c1_terminal_dependency_inventory.csv``
- ``c1_incremental_manifest.json``
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[2]
EXP_DIR = Path(__file__).resolve().parent

C1_UNION_CSV = REPO_ROOT / "experiments/exp003b_classification_pilot/c1_historical_union.csv"
C1_INC_CSV = (
    REPO_ROOT / "experiments/exp003b_classification_pilot/c1_incremental_stage_b_symbols.csv"
)
STAGE_B_MANIFEST_PATH = REPO_ROOT / "data/exp002a_stage_b/manifest/stage_b_request_manifest.json"
STAGE_B_COV_CSV = REPO_ROOT / "outputs/exp002a_6_stage_b/stage_b_coverage_summary.csv"
EXP002A4B_EVIDENCE_CSV = REPO_ROOT / "docs/audit/historical_termination_evidence.csv"
DAILY_PRICES_PATH = REPO_ROOT / "data/exp002a_historical/processed/daily_prices.parquet"
SECURITY_MASTER_PATH = REPO_ROOT / "data/exp002a_historical/processed/security_master.parquet"

MAX_AUTHORIZED_DATE = date(2025, 12, 31)

# Secondary-verified termination metadata for the 10 incremental C1 symbols whose
# last C1 holding month crosses their final trading date (requires official MOPS/TWSE/TPEx
# PDF filing verification before EXP003B execution — marked accordingly!).
KNOWN_INC_CROSSING_EVENTS: dict[str, dict[str, str]] = {
    "1262": {
        "termination_type": "CASH_ACQUISITION_PRIVATIZATION",
        "delisting_date": "2019-10-14",
        "successor_symbols": "",
        "successor_in_stage_b_or_c1": "N/A_CASH_ONLY",
        "verification_status": "SECONDARY_SOURCE_NEEDS_OFFICIAL_FILING",
        "notes": (
            "Reverse triangular merger privatization; NT$40.00 cash/share (verify official terms)"
        ),
    },
    "1704": {
        "termination_type": "CASH_ACQUISITION_PRIVATIZATION",
        "delisting_date": "2019-01-30",
        "successor_symbols": "",
        "successor_in_stage_b_or_c1": "N/A_CASH_ONLY",
        "verification_status": "SECONDARY_SOURCE_NEEDS_OFFICIAL_FILING",
        "notes": "KKR privatization cash share swap (NT$53.10 ex-div / NT$56.00 cum-div; verify)",
    },
    "1902": {
        "termination_type": "CASH_ACQUISITION_PRIVATIZATION",
        "delisting_date": "2020-06-01",
        "successor_symbols": "",
        "successor_in_stage_b_or_c1": "N/A_CASH_ONLY",
        "verification_status": "SECONDARY_SOURCE_NEEDS_OFFICIAL_FILING",
        "notes": (
            "Taiwan Pulp & Paper cash share-swap privatization by 新誠資產管理 "
            "(NT$20.80 cash/share, effective 2020-06-01); zero listed successor; "
            "verify official MOPS/TWSE filing"
        ),
    },
    "3089": {
        "termination_type": "FORCED_DELISTING_HALT",
        "delisting_date": "2024-03-04",
        "successor_symbols": "",
        "successor_in_stage_b_or_c1": "N/A_FORCED_DELISTING",
        "verification_status": "VERIFIED_TPEX_NOTICE_UNRESOLVED_RECOVERY",
        "notes": (
            "TPEx forced termination after 6m halt; EXP002A.4B -> UNRESOLVED_TERMINAL_VALUE (NaN)"
        ),
    },
    "3698": {
        "termination_type": "STOCK_FOR_STOCK_HOLDCO_MERGER",
        "delisting_date": "2021-01-06",
        "successor_symbols": "3714",
        "successor_in_stage_b_or_c1": "YES_IN_STAGE_B_963",
        "verification_status": "SECONDARY_SOURCE_NEEDS_OFFICIAL_FILING",
        "notes": (
            "Lextar + Epistar (2448) -> Ennostar 3714 (1 -> 0.275 x 3714, "
            "effective 2021-01-06; 3714 already in Stage B 963; verify official filing)"
        ),
    },
    "4141": {
        "termination_type": "CASH_ACQUISITION_MERGER",
        "delisting_date": "2022-05-03",
        "successor_symbols": "",
        "successor_in_stage_b_or_c1": "N/A_CASH_ONLY",
        "verification_status": "SECONDARY_SOURCE_NEEDS_OFFICIAL_FILING",
        "notes": (
            "Albaugh LLC reverse triangular merger; NT$26.23 cash/share (verify official terms)"
        ),
    },
    "4152": {
        "termination_type": "CASH_OR_PRIVATIZATION_SWAP",
        "delisting_date": "2021-10-08",
        "successor_symbols": "",
        "successor_in_stage_b_or_c1": "N/A_UNLISTED_PREFERRED_OR_CASH",
        "verification_status": "SECONDARY_SOURCE_NEEDS_OFFICIAL_FILING",
        "notes": (
            "TLC privatization (cash NT$100/sh option or unlisted pref); verify official notice"
        ),
    },
    "4944": {
        "termination_type": "STOCK_FOR_STOCK_MERGER",
        "delisting_date": "2023-11-01",
        "successor_symbols": "6488",
        "successor_in_stage_b_or_c1": "YES_IN_STAGE_B_963",
        "verification_status": "VERIFIED_TPEX_NOTICE_LINKED_TO_6488",
        "notes": "Acquired by GlobalWafers 6488 (1 -> 0.02 x 6488); 6488 already in Stage B 963",
    },
    "5305": {
        "termination_type": "CASH_ACQUISITION_MERGER",
        "delisting_date": "2020-11-30",
        "successor_symbols": "",
        "successor_in_stage_b_or_c1": "N/A_CASH_ONLY",
        "verification_status": "SECONDARY_SOURCE_NEEDS_OFFICIAL_FILING",
        "notes": (
            "Diodes Inc. cash acquisition share swap; verify exact official TWD cash consideration"
        ),
    },
    "5383": {
        "termination_type": "STOCK_FOR_STOCK_MERGER",
        "delisting_date": "2024-05-31",
        "successor_symbols": "3653",
        "successor_in_stage_b_or_c1": "YES_IN_STAGE_B_963",
        "verification_status": "VERIFIED_TPEX_NOTICE_LINKED_TO_3653",
        "notes": "Acquired by Jentech 3653 (22.2422 -> 1 x 3653); 3653 already in Stage B 963",
    },
}


def _next_month_str(ym: str) -> str:
    y, m = int(ym[:4]), int(ym[5:7])
    ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
    return f"{ny:04d}-{nm:02d}"


def run_c1_audit(output_dir: Path = EXP_DIR) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)

    c1_union = pd.read_csv(C1_UNION_CSV, dtype={"symbol": str})
    c1_inc = pd.read_csv(C1_INC_CSV, dtype={"symbol": str})
    sb_manifest = json.loads(STAGE_B_MANIFEST_PATH.read_text(encoding="utf-8"))
    sb_cov = pd.read_csv(STAGE_B_COV_CSV, dtype={"symbol": str})
    ev_df = pd.read_csv(EXP002A4B_EVIDENCE_CSV, dtype={"symbol": str})

    dp = pd.read_parquet(DAILY_PRICES_PATH, columns=["date", "symbol", "name", "market"])
    max_dp = max(dp["date"].tolist())
    if max_dp > MAX_AUTHORIZED_DATE:
        raise ValueError(f"2026 holdout guard violated: {max_dp}")
    dp["symbol"] = dp["symbol"].astype(str).str.strip()
    dp_last = (
        dp.sort_values("date").groupby("symbol", sort=False).last()[["date", "name", "market"]]
    )
    dp_counts = dp["symbol"].value_counts().to_dict()

    sm = pd.read_parquet(SECURITY_MASTER_PATH)
    sm["symbol"] = sm["symbol"].astype(str).str.strip()
    sm_delist_map = (
        sm.loc[sm["delisting_date"].notna()]
        .sort_values("delisting_date")
        .drop_duplicates("symbol", keep="last")
        .set_index("symbol")["delisting_date"]
        .astype(str)
        .to_dict()
    )

    # Dynamic set reconciliation (ZERO hardcoded counts)
    sb_syms = {str(s["symbol"]).strip() for s in sb_manifest["securities"]}
    c1_syms = set(c1_union["symbol"].astype(str).str.strip())
    inc_syms = c1_syms - sb_syms
    assert inc_syms == set(c1_inc["symbol"].astype(str).str.strip())

    # Dynamic settlement dependencies from manifest optional_dependencies
    opt_deps = sb_manifest["settlement_dependencies"]["optional_dependencies"]
    settlement_syms_to_add: list[dict[str, Any]] = []
    for dep in opt_deps:
        ssym = str(dep["symbol"]).strip()
        if ssym not in sb_syms:
            settlement_syms_to_add.append(
                {
                    "symbol": ssym,
                    "role": "SETTLEMENT_ONLY",
                    "start_date": dep["start_date"],
                    "end_date": dep["end_date"],
                    "stage_a_price_rows": int(dep["stage_a_price_rows"]),
                    "parent_symbols": dep.get("settlement_parent_symbols", []),
                    "required_finmind_datasets": ["finmind_dividend", "finmind_capred"],
                    "estimated_requests": 2,
                    "notes": dep.get("notes", ""),
                }
            )

    settle_sym_set = {d["symbol"] for d in settlement_syms_to_add}
    all_additional_unique = sorted(inc_syms | settle_sym_set)

    # Audit ALL pre-2026 delisted symbols in C1 union (20 in EXP002A.4B + 34 incremental)
    ev_syms = set(ev_df["symbol"].astype(str).str.strip())
    ev_map = ev_df.drop_duplicates("symbol", keep="last").set_index("symbol").to_dict("index")
    c1_delisted = c1_union.loc[c1_union["is_pre2026_delisted"]].copy().sort_values("symbol")

    inv_rows: list[dict[str, Any]] = []
    extra_untracked_successors: list[str] = []
    for r in c1_delisted.itertuples(index=False):
        sym = str(r.symbol).strip()
        last_hold_ym = _next_month_str(str(r.last_month))
        li = dp_last.loc[sym] if sym in dp_last.index else None
        last_trade = str(li["date"]) if li is not None else ""
        name = str(li["name"]) if li is not None else ""
        mkt = str(li["market"]) if li is not None else str(r.markets_observed)
        crossed = bool(last_trade and last_trade[:7] <= last_hold_ym)
        in_4b = sym in ev_syms
        sm_dd = sm_delist_map.get(sym, "")
        if sm_dd and sm_dd >= "2026-01-01":
            sm_dd = ""  # mask 2026

        if in_4b:
            evr = ev_map[sym]
            term_type = str(evr.get("termination_type", "EXP002A4B_AUDITED"))
            del_date = str(evr.get("effective_date", sm_dd))
            succ = str(evr.get("successor_symbol", "") or "")
            succ_cov = "IN_EXP002A4B_AUDIT"
            ver_st = str(evr.get("verification_status", "VERIFIED_EXP002A4B"))
            notes = f"Already audited in EXP002A.4B (last_trade={last_trade})"
        elif sym in KNOWN_INC_CROSSING_EVENTS:
            km = KNOWN_INC_CROSSING_EVENTS[sym]
            term_type = km["termination_type"]
            del_date = km["delisting_date"]
            succ = km["successor_symbols"]
            succ_cov = km["successor_in_stage_b_or_c1"]
            ver_st = km["verification_status"]
            notes = km["notes"]
            if succ and succ != "UNKNOWN":
                for s_leg in succ.split(";"):
                    s_leg = s_leg.strip()
                    if (
                        s_leg
                        and s_leg not in sb_syms
                        and s_leg not in inc_syms
                        and s_leg not in settle_sym_set
                    ):
                        extra_untracked_successors.append(s_leg)
        else:
            term_type = "UNVERIFIED_NON_CROSSING" if not crossed else "UNVERIFIED_CROSSING"
            del_date = sm_dd
            succ = "UNKNOWN"
            succ_cov = (
                "NOT_CROSSING_C1_HOLDING_NEEDS_AUDIT" if not crossed else "BLOCKER_NEEDS_AUDIT"
            )
            ver_st = "UNVERIFIED_NON_CROSSING_NEEDS_OFFICIAL_AUDIT"
            notes = (
                "C1 holding month ended before final trade date; still verify no 20d spillover "
                "or prior merger announcement"
                if not crossed
                else "Direct holding-month crossing; official filing required"
            )

        inv_rows.append(
            {
                "symbol": sym,
                "name": name,
                "market": mkt,
                "c1_group": "STAGE_B_EXISTING" if in_4b else "C1_INCREMENTAL",
                "c1_active_months": int(r.active_months),
                "c1_last_selection_month": str(r.last_month),
                "c1_last_holding_month": last_hold_ym,
                "last_trading_date": last_trade,
                "delisting_date_pre2026": del_date,
                "crossed_c1_holding_month": crossed,
                "in_exp002a4b_evidence": in_4b,
                "termination_type": term_type,
                "successor_symbols": succ,
                "successor_coverage_status": succ_cov,
                "verification_status": ver_st,
                "notes": notes,
            }
        )

    inv_df = pd.DataFrame(inv_rows)
    inv_csv_path = output_dir / "c1_terminal_dependency_inventory.csv"
    inv_df.to_csv(inv_csv_path, index=False, encoding="utf-8")

    # Build dry-run incremental request manifest (NO execution)
    requests_list: list[dict[str, Any]] = []
    for sym in sorted(inc_syms):
        for ds, caps in (
            ("finmind_dividend", ["CASH_DIVIDEND", "STOCK_DIVIDEND", "RIGHTS_ISSUE"]),
            ("finmind_capred", ["CAPITAL_REDUCTION"]),
        ):
            requests_list.append(
                {
                    "request_id": f"{ds}_{sym}_2017_2025",
                    "provider": "finmind",
                    "dataset": ds,
                    "symbol": sym,
                    "security_role": "C1_INCREMENTAL_DETECTION",
                    "start_date": "2017-01-01",
                    "end_date": "2025-12-31",
                    "capabilities": caps,
                }
            )
    for dep in settlement_syms_to_add:
        sym = dep["symbol"]
        for ds, caps in (
            ("finmind_dividend", ["CASH_DIVIDEND", "STOCK_DIVIDEND", "RIGHTS_ISSUE"]),
            ("finmind_capred", ["CAPITAL_REDUCTION"]),
        ):
            requests_list.append(
                {
                    "request_id": f"{ds}_{sym}_{dep['start_date']}_{dep['end_date']}",
                    "provider": "finmind",
                    "dataset": ds,
                    "symbol": sym,
                    "security_role": "SETTLEMENT_ONLY",
                    "start_date": dep["start_date"],
                    "end_date": dep["end_date"],
                    "capabilities": caps,
                }
            )

    sb_est = sb_manifest["storage_and_transfer_estimates"]
    sb_fm_reqs = int(sb_manifest["request_summary"]["finmind_requests"])
    add_fm_reqs = len(requests_list)
    scale = add_fm_reqs / float(max(1, sb_fm_reqs))

    manifest = {
        "schema_version": "exp003b_2_c1_incremental_manifest_v1",
        "mode": "DRY_RUN_PLANNING_ONLY_NO_DOWNLOAD",
        "authorized_date_range": {
            "start_date": "2017-01-01",
            "end_date": "2025-12-31",
            "holdout_2026_blocked": True,
        },
        "dynamic_reconciliation": {
            "c1_union_symbols": len(c1_syms),
            "stage_b_existing_manifest_symbols": len(sb_syms),
            "overlap_c1_and_stage_b": len(c1_syms & sb_syms),
            "stage_b_only_symbols": sorted(sb_syms - c1_syms),
            "incremental_ordinary_symbols": len(inc_syms),
            "additional_settlement_dependency_symbols": [
                d["symbol"] for d in settlement_syms_to_add
            ],
            "additional_settlement_dependency_count": len(settlement_syms_to_add),
            "total_additional_unique_securities": len(all_additional_unique),
            "estimated_additional_finmind_requests": add_fm_reqs,
            "reusable_official_bulk_requests": int(
                sb_manifest["request_summary"]["official_bulk_requests"]
            ),
            "reusable_market_wide_finmind_split": int(
                sb_manifest["request_summary"]["by_dataset"]["finmind_split"]
            ),
        },
        "terminal_dependency_audit": {
            "total_c1_pre2026_delisted_symbols": len(inv_df),
            "already_in_exp002a4b_evidence": int(inv_df["in_exp002a4b_evidence"].sum()),
            "incremental_pre2026_delisted_symbols": int((~inv_df["in_exp002a4b_evidence"]).sum()),
            "incremental_crossing_c1_holding_month": int(
                ((~inv_df["in_exp002a4b_evidence"]) & inv_df["crossed_c1_holding_month"]).sum()
            ),
            "incremental_non_crossing_needing_audit": int(
                ((~inv_df["in_exp002a4b_evidence"]) & (~inv_df["crossed_c1_holding_month"])).sum()
            ),
            "extra_untracked_public_successors_found": sorted(set(extra_untracked_successors)),
            "note": (
                "Known stock-for-stock successors of the 10 crossing incremental symbols "
                "(3698->3714 [1:0.275], 4944->6488 [1:0.02], 5383->3653 [22.2422:1]) "
                "are ALREADY in Stage B 963 manifest. 1902 is secondary-verified cash "
                "privatization (NT$20.80/sh, zero listed successor); confirm via official filing."
            ),
        },
        "resource_estimates": {
            "additional_stage_a_price_rows": int(
                sum(dp_counts.get(s, 0) for s in inc_syms)
                + sum(d["stage_a_price_rows"] for d in settlement_syms_to_add)
            ),
            "raw_uncompressed_mb_est": round(
                float(sb_est["stage_b_raw_uncompressed_payload_est"]["bytes"])
                * scale
                / 1_000_000.0,
                2,
            ),
            "raw_gzip_mb_est": round(
                float(sb_est["stage_b_raw_gzip_disk_est"]["bytes"]) * scale / 1_000_000.0,
                2,
            ),
            "runtime_minutes_anon_300_per_hr": round(add_fm_reqs * 12.0 / 60.0, 2),
            "runtime_hours_anon_300_per_hr": round(add_fm_reqs * 12.0 / 3600.0, 2),
            "runtime_minutes_token_600_per_hr": round(add_fm_reqs * 6.0 / 60.0, 2),
            "runtime_hours_token_600_per_hr": round(add_fm_reqs * 6.0 / 3600.0, 2),
        },
        "settlement_dependencies_added": settlement_syms_to_add,
        "requests": requests_list,
    }
    manifest_path = output_dir / "c1_incremental_manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    # Sanity read of coverage snapshot count for reporting
    _ = len(sb_cov)
    return manifest


def main() -> None:
    m = run_c1_audit()
    print(
        json.dumps(
            {
                "dynamic_reconciliation": m["dynamic_reconciliation"],
                "terminal_dependency_audit": m["terminal_dependency_audit"],
                "resource_estimates": m["resource_estimates"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
