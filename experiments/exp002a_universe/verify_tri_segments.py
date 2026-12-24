"""Reproducible isolated real-data verification for EXP002A.1 Segmented Total Return Series.

Copies existing local processed data into an isolated directory
(``./data/exp002a_1_segmented_isolated``), rebuilds ``total_return_prices`` with
``tri_segment_id`` WITHOUT modifying ``./data`` or original EXP001 baseline outputs,
and compares before vs after coverage and numerical parity on ``2888``, ``3481``, and
all 7 unaffected symbols.
"""

from __future__ import annotations

import json
import shutil
from datetime import date, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from experiments.exp001b_optimized.batch_loader import BatchPITDataLoader
from experiments.exp001b_optimized.engine import (
    compute_forward_returns_vectorized,
    compute_momentum_vectorized,
)
from twquant.data.adjustments import (
    HoldingPeriodReturnStatus,
    compute_open_to_open_holding_return,
)
from twquant.data.calendar import TaiwanTradingCalendar
from twquant.data.schemas import DatasetName, StorageTier
from twquant.data.storage import ParquetDuckDBStorage
from twquant.data.sync import migrate_total_return_prices_to_segmented
from twquant.data.validator import DataValidator
from twquant.domain import TAIPEI_TZ

DATASETS_TO_COPY = (
    "trading_calendar",
    "security_master",
    "daily_prices",
    "corporate_actions",
)


def _copy_isolated_data(src_root: Path, dst_root: Path) -> None:
    if dst_root.exists():
        shutil.rmtree(dst_root)
    (dst_root / "processed").mkdir(parents=True, exist_ok=True)
    for ds in DATASETS_TO_COPY:
        src_ds = src_root / "processed" / ds
        dst_ds = dst_root / "processed" / ds
        if src_ds.is_dir():
            shutil.copytree(src_ds, dst_ds)


def _load_latest_parquet(root: Path, ds: str) -> pd.DataFrame:
    ds_dir = root / "processed" / ds
    files = sorted(ds_dir.glob("v*.parquet"))
    if not files:
        raise FileNotFoundError(f"No parquet files found under {ds_dir}")
    return pd.read_parquet(files[-1])


def _count_valid_windows(factors_df: pd.DataFrame, sym: str, window: int) -> int:
    sub = factors_df[(factors_df["symbol"] == sym) & (factors_df["window"] == window)]
    return int(sub["is_valid"].sum()) if not sub.empty else 0


def _count_cross_seg_windows(factors_df: pd.DataFrame, sym: str, window: int) -> int:
    sub = factors_df[(factors_df["symbol"] == sym) & (factors_df["window"] == window)]
    if sub.empty:
        return 0
    return int(
        (
            sub["exclusion_reason"].isin(
                ["CROSS_SEGMENT_DISCONTINUITY", "UNSUPPORTED_CORPORATE_ACTION"]
            )
        ).sum()
    )


def run_verification(
    *,
    src_data_dir: Path = Path("./data"),
    isolated_data_dir: Path = Path("./data/exp002a_1_segmented_isolated"),
    output_dir: Path = Path("./outputs/exp002a_1_tri_segments"),
) -> dict[str, Any]:
    """Execute isolated before/after segmented TRI verification on real 9-symbol data."""
    _copy_isolated_data(src_data_dir, isolated_data_dir)

    # Load legacy (pre-EXP002A.1) TRI from original ./data (read-only)
    legacy_tr = _load_latest_parquet(src_data_dir, DatasetName.TOTAL_RETURN_PRICES.value)
    legacy_tr["date"] = pd.to_datetime(legacy_tr["date"]).dt.date
    legacy_tr["symbol"] = legacy_tr["symbol"].astype(str).str.strip()

    # Load legacy EXP001 baseline factors (read-only) if present
    baseline_factors_path = Path("outputs/exp001_momentum/baseline_2024_2025/factors.parquet")
    legacy_factors = (
        pd.read_parquet(baseline_factors_path) if baseline_factors_path.is_file() else None
    )
    if legacy_factors is not None:
        legacy_factors["date"] = pd.to_datetime(legacy_factors["date"]).dt.date
        legacy_factors["symbol"] = legacy_factors["symbol"].astype(str).str.strip()

    # Rebuild segmented TRI inside isolated copy
    iso_storage = ParquetDuckDBStorage(isolated_data_dir)
    cal_df = iso_storage.read(DatasetName.TRADING_CALENDAR.value, tier=StorageTier.PROCESSED)
    cal = TaiwanTradingCalendar.from_dataframe(cal_df)

    sync_res = migrate_total_return_prices_to_segmented(
        iso_storage,
        cal,
        require_coverage=True,
        strict_research_scope=True,
    )

    validator = DataValidator(cal)
    val_report = validator.validate_storage(
        iso_storage, datasets=(DatasetName.TOTAL_RETURN_PRICES.value,)
    )

    seg_tr = iso_storage.read(DatasetName.TOTAL_RETURN_PRICES.value, tier=StorageTier.PROCESSED)
    seg_tr["date"] = pd.to_datetime(seg_tr["date"]).dt.date
    seg_tr["symbol"] = seg_tr["symbol"].astype(str).str.strip()

    # Run EXP001B vectorized factors & forward returns on isolated segmented dataset
    batch_loader = BatchPITDataLoader(iso_storage)
    panel = batch_loader.load_panel(start_date=None, end_date=None, strict_research_scope=True)
    f_out = compute_momentum_vectorized(panel, windows=(20, 60, 120), storage=iso_storage)
    l_out = compute_forward_returns_vectorized(
        panel, horizons=(1, 5, 10, 20), benchmark_symbol="0050"
    )
    seg_factors = f_out.result.factors_df.copy()
    seg_factors["date"] = pd.to_datetime(seg_factors["date"]).dt.date
    seg_labels = l_out.labels_df.copy()
    seg_labels["date"] = pd.to_datetime(seg_labels["date"]).dt.date

    # Compute per-symbol before/after statistics & unaffected numerical parity
    symbols = sorted(seg_tr["symbol"].unique().tolist())
    per_symbol: dict[str, dict[str, Any]] = {}
    unaffected_max_tri_diff = 0.0
    unaffected_max_ret_diff = 0.0

    for sym in symbols:
        leg_s = legacy_tr[legacy_tr["symbol"] == sym].sort_values("date").reset_index(drop=True)
        seg_s = seg_tr[seg_tr["symbol"] == sym].sort_values("date").reset_index(drop=True)

        leg_valid = int(leg_s["is_adjustment_valid"].astype(bool).sum())
        seg_valid = int(seg_s["is_adjustment_valid"].astype(bool).sum())
        recovered = seg_valid - leg_valid
        seg_ids = sorted(int(x) for x in seg_s["tri_segment_id"].unique().tolist())

        # Verify bit-for-bit numerical equality on ALL previously-valid observations
        merged = leg_s.merge(seg_s, on=["date", "symbol"], suffixes=("_leg", "_seg"))
        both_prev_valid = merged["is_adjustment_valid_leg"].astype(bool)
        if both_prev_valid.any():
            assert merged.loc[both_prev_valid, "is_adjustment_valid_seg"].astype(bool).all()
            tri_diff = float(
                np.max(
                    np.abs(
                        merged.loc[both_prev_valid, "total_return_index_seg"].to_numpy(float)
                        - merged.loc[both_prev_valid, "total_return_index_leg"].to_numpy(float)
                    )
                )
            )
            ret_mask = (
                both_prev_valid
                & merged["daily_total_return_leg"].notna()
                & merged["daily_total_return_seg"].notna()
            )
            ret_diff = (
                float(
                    np.max(
                        np.abs(
                            merged.loc[ret_mask, "daily_total_return_seg"].to_numpy(float)
                            - merged.loc[ret_mask, "daily_total_return_leg"].to_numpy(float)
                        )
                    )
                )
                if ret_mask.any()
                else 0.0
            )
            unaffected_max_tri_diff = max(unaffected_max_tri_diff, tri_diff)
            unaffected_max_ret_diff = max(unaffected_max_ret_diff, ret_diff)
        else:
            tri_diff = 0.0
            ret_diff = 0.0

        mom_stats: dict[str, dict[str, int]] = {}
        for w in (20, 60, 120):
            after_v = _count_valid_windows(seg_factors, sym, w)
            before_v = (
                _count_valid_windows(legacy_factors, sym, w) if legacy_factors is not None else -1
            )
            cross_inv = _count_cross_seg_windows(seg_factors, sym, w)
            mom_stats[f"MOM_{w}"] = {
                "before_valid": before_v,
                "after_valid": after_v,
                "recovered": after_v - before_v if before_v >= 0 else 0,
                "invalid_cross_or_unsupported": cross_inv,
            }

        per_symbol[sym] = {
            "total_rows": len(seg_s),
            "segment_ids": seg_ids,
            "valid_tri_before": leg_valid,
            "valid_tri_after": seg_valid,
            "recovered_tri_rows": recovered,
            "unaffected_max_abs_tri_diff": tri_diff,
            "unaffected_max_abs_daily_ret_diff": ret_diff,
            "momentum_windows": mom_stats,
        }

    # Explicit cross-break checks for 2888 (2024-07-11) & 3481 (2024-08-26)
    dp_iso = iso_storage.read(DatasetName.DAILY_PRICES.value, tier=StorageTier.PROCESSED)
    ca_iso = iso_storage.read(DatasetName.CORPORATE_ACTIONS.value, tier=StorageTier.PROCESSED)

    # Confirm zero MOM windows cross the unsupported breaks as valid
    cross_checks: dict[str, Any] = {}
    for sym, break_d in (("2888", date(2024, 7, 11)), ("3481", date(2024, 8, 26))):
        s_f = seg_factors[seg_factors["symbol"] == sym].copy()
        s_f["start_date"] = pd.to_datetime(s_f["start_date"]).dt.date
        spanning = s_f[
            s_f["start_date"].notna() & (s_f["start_date"] <= break_d) & (s_f["date"] >= break_d)
        ]
        valid_spanning = int(spanning["is_valid"].sum())
        assert valid_spanning == 0, (
            f"Found {valid_spanning} invalidly valid windows spanning {break_d}!"
        )

        s_l = seg_labels[(seg_labels["symbol"] == sym) & (~seg_labels["is_benchmark"])].copy()
        s_l["entry_date"] = pd.to_datetime(s_l["entry_date"]).dt.date
        s_l["exit_date"] = pd.to_datetime(s_l["exit_date"]).dt.date
        spanning_l = s_l[
            s_l["entry_date"].notna()
            & s_l["exit_date"].notna()
            & (s_l["entry_date"] < break_d)
            & (s_l["exit_date"] >= break_d)
        ]
        valid_spanning_l = int(spanning_l["is_valid"].sum())
        assert valid_spanning_l == 0, (
            f"Found {valid_spanning_l} invalidly valid labels spanning {break_d}!"
        )

        cross_checks[sym] = {
            "break_date": break_d.isoformat(),
            "momentum_windows_spanning_break": len(spanning),
            "valid_momentum_windows_spanning_break": valid_spanning,
            "forward_labels_spanning_break": len(spanning_l),
            "valid_forward_labels_spanning_break": valid_spanning_l,
        }

    # Verify 3481 2025-05-22 cash dividend (1.0 TWD) inside segment 1 matches direct open/close math
    tr_3481 = seg_tr[seg_tr["symbol"] == "3481"].sort_values("date").reset_index(drop=True)
    div_idx = int(tr_3481.index[tr_3481["date"] == date(2025, 5, 22)][0])
    r_prev = tr_3481.iloc[div_idx - 1]
    r_div = tr_3481.iloc[div_idx]
    expected_div_ret = (float(r_div["raw_close"]) + 1.0) / float(r_prev["raw_close"]) - 1.0
    actual_div_ret = float(r_div["daily_total_return"])
    assert int(r_prev["tri_segment_id"]) == 1 and int(r_div["tri_segment_id"]) == 1
    assert abs(actual_div_ret - expected_div_ret) < 1e-12

    hp_3481_div = compute_open_to_open_holding_return(
        dp_iso, ca_iso, symbol="3481", entry_date=date(2025, 5, 21), exit_date=date(2025, 5, 23)
    )
    assert hp_3481_div.is_valid
    hp_3481_cross = compute_open_to_open_holding_return(
        dp_iso, ca_iso, symbol="3481", entry_date=date(2024, 8, 14), exit_date=date(2024, 8, 27)
    )
    assert not hp_3481_cross.is_valid
    assert hp_3481_cross.status == HoldingPeriodReturnStatus.UNSUPPORTED_CORPORATE_ACTION.value

    hp_2888_cross = compute_open_to_open_holding_return(
        dp_iso, ca_iso, symbol="2888", entry_date=date(2024, 7, 10), exit_date=date(2024, 7, 12)
    )
    assert not hp_2888_cross.is_valid
    assert hp_2888_cross.status == HoldingPeriodReturnStatus.UNSUPPORTED_CORPORATE_ACTION.value

    result: dict[str, Any] = {
        "verified_at": datetime.now(tz=TAIPEI_TZ).isoformat(),
        "isolated_data_dir": str(isolated_data_dir),
        "source_data_dir_untouched": str(src_data_dir),
        "rebuilt_version": sync_res.processed_version,
        "rebuilt_rows": sync_res.processed_rows,
        "validator_error_count": val_report.error_count,
        "validator_warning_count": val_report.warning_count,
        "validator_total_return_ready": val_report.total_return_ready,
        "unaffected_global_max_abs_tri_diff": unaffected_max_tri_diff,
        "unaffected_global_max_abs_daily_ret_diff": unaffected_max_ret_diff,
        "cross_break_checks": cross_checks,
        "symbol_3481_seg1_dividend_check": {
            "ex_date": "2025-05-22",
            "segment_id": int(r_div["tri_segment_id"]),
            "prev_close": float(r_prev["raw_close"]),
            "div_close": float(r_div["raw_close"]),
            "cash_dividend": 1.0,
            "expected_daily_return": expected_div_ret,
            "actual_daily_return": actual_div_ret,
            "abs_diff": abs(actual_div_ret - expected_div_ret),
            "open_to_open_valid_inside_seg1": hp_3481_div.is_valid,
            "open_to_open_net_return": hp_3481_div.net_return,
        },
        "per_symbol": per_symbol,
    }

    output_dir.mkdir(parents=True, exist_ok=True)
    out_file = output_dir / "real_data_verification.json"
    out_file.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    return result


if __name__ == "__main__":
    summary = run_verification()
    print(json.dumps(summary, indent=2, ensure_ascii=False))
