"""CLI entrypoint for EXP002A — Historical Universe Construction and Data Acquisition Pilot.

Supports three explicit modes:
- ``dry-run``: Builds acquisition plan & resource estimate with zero HTTP requests.
- ``pilot``: Executes the bounded 2024-06 real-market pilot into an isolated pilot data
  directory, builds the 2024-06-28 universe (effective 2024-07-01), validates, and outputs.
- ``offline``: Reconstructs the exact universe 100% offline from cached pilot storage.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import resource
import subprocess
import sys
import time
from bisect import bisect_right
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import yaml
from pydantic import BaseModel, ConfigDict, Field

from experiments.exp002a_universe.market_wide import (
    MarketWidePilotStore,
    reconstruct_manifest_telemetry,
)
from experiments.exp002a_universe.planner import build_acquisition_plan_and_estimate
from experiments.exp002a_universe.universe import (
    HistoricalUniverseConfig,
    HistoricalUniverseResult,
    build_historical_universe,
)
from twquant.domain import TAIPEI_TZ


class Exp002AIdentityConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = "exp002a_universe"
    run_id: str | None = "pilot_2024_06"
    seed: int = 42


class Exp002ADataConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pilot_data_dir: str = "./data/exp002a_pilot"
    existing_exp001_data_dir: str = "./data"
    output_base_dir: str = "./outputs/exp002a_universe"


class Exp002AHorizonConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    warmup_start: str = "2017-01-01"
    warmup_end: str = "2018-12-31"
    research_start: str = "2019-01-01"
    research_end: str = "2025-12-31"
    oos_reserved_start: str = "2026-01-01"


class Exp002APilotConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_month: str = "2024-06"
    calendar_start: str = "2023-05-01"
    calendar_end: str = "2024-07-31"
    price_lookback_buffer_days: int = 45
    include_effective_next_session: bool = True
    max_http_requests: int = 80
    request_interval_seconds: float = 0.45
    gzip_raw_snapshots: bool = True
    include_finmind_info_enrichment: bool = True


class Exp002AConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    experiment: Exp002AIdentityConfig = Field(default_factory=Exp002AIdentityConfig)
    data: Exp002ADataConfig = Field(default_factory=Exp002ADataConfig)
    research_horizon: Exp002AHorizonConfig = Field(default_factory=Exp002AHorizonConfig)
    universe: HistoricalUniverseConfig = Field(default_factory=HistoricalUniverseConfig)
    pilot: Exp002APilotConfig = Field(default_factory=Exp002APilotConfig)


def load_exp002a_config(path: str | Path) -> Exp002AConfig:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Expected mapping in config {path}")
    return Exp002AConfig.model_validate(raw)


def _get_git_commit() -> str:
    try:
        res = subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True, timeout=5
        )
        return res.stdout.strip()
    except Exception:
        return "unknown"


def _collect_deps() -> dict[str, str]:
    pkgs = ("twquant", "numpy", "pandas", "pyarrow", "duckdb", "pydantic", "pyyaml")
    out = {"python": sys.version.split()[0]}
    for p in pkgs:
        try:
            out[p] = importlib.metadata.version(p)
        except importlib.metadata.PackageNotFoundError:
            out[p] = "not_installed"
    return out


def _compute_membership_sha256(membership_df: pd.DataFrame) -> str:
    if membership_df.empty:
        return hashlib.sha256(b"empty").hexdigest()
    cols = [
        c
        for c in (
            "month",
            "selection_date",
            "effective_start_date",
            "rank",
            "symbol",
            "market",
            "latest_raw_close",
            "average_turnover_20d",
        )
        if c in membership_df.columns
    ]
    payload = membership_df[cols].to_csv(index=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _cross_check_against_exp001_local(
    pilot_px_df: pd.DataFrame,
    existing_data_dir: Path,
    selection_date: date,
) -> dict[str, Any]:
    """Cross-check pilot market-wide quotes against existing verified EXP001 local data."""
    dp_dir = existing_data_dir / "processed" / "daily_prices"
    if not dp_dir.exists() or pilot_px_df.empty:
        return {"available": False, "matches": []}
    parquet_files = sorted(dp_dir.glob("v*.parquet"))
    if not parquet_files:
        return {"available": False, "matches": []}

    ref_df = pd.read_parquet(parquet_files[-1])
    ref_df["_date"] = pd.to_datetime(ref_df["date"]).dt.date
    ref_sel = ref_df.loc[ref_df["_date"] == selection_date].copy()
    if ref_sel.empty:
        return {"available": False, "matches": []}

    p_sel = pilot_px_df.copy()
    p_sel["_date"] = pd.to_datetime(p_sel["date"]).dt.date
    p_sel = p_sel.loc[p_sel["_date"] == selection_date]

    matches: list[dict[str, Any]] = []
    all_exact = True
    for rec in ref_sel.sort_values("symbol").to_dict(orient="records"):
        sym = str(rec["symbol"]).strip()
        p_row = p_sel.loc[p_sel["symbol"] == sym]
        if p_row.empty:
            all_exact = False
            matches.append({"symbol": sym, "status": "MISSING_IN_PILOT"})
            continue
        pr = p_row.iloc[0]
        close_diff = abs(float(pr["close"]) - float(rec["close"]))
        vol_diff = abs(float(pr["volume"]) - float(rec["volume"]))
        turn_diff = abs(float(pr["turnover"]) - float(rec["turnover"]))
        exact = close_diff < 1e-6 and vol_diff < 1e-6 and turn_diff < 1e-3
        if not exact:
            all_exact = False
        matches.append(
            {
                "symbol": sym,
                "market": str(pr["market"]),
                "pilot_close": float(pr["close"]),
                "ref_close": float(rec["close"]),
                "close_abs_diff": close_diff,
                "pilot_volume": float(pr["volume"]),
                "ref_volume": float(rec["volume"]),
                "volume_abs_diff": vol_diff,
                "pilot_turnover": float(pr["turnover"]),
                "ref_turnover": float(rec["turnover"]),
                "turnover_abs_diff": turn_diff,
                "exact_match": exact,
            }
        )
    return {
        "available": True,
        "selection_date": selection_date.isoformat(),
        "symbols_checked": len(matches),
        "all_exact_match": all_exact,
        "matches": matches,
    }


def _select_pilot_price_dates(
    calendar_dates: list[date],
    target_month: str,
    lookback_sessions: int,
    include_next_session: bool,
) -> tuple[list[date], date, date | None]:
    """Select exact minimal trading dates needed for the bounded target-month pilot."""
    yr_s, mo_s = target_month.split("-")
    yr, mo = int(yr_s), int(mo_s)
    month_dates = [d for d in calendar_dates if d.year == yr and d.month == mo]
    if not month_dates:
        raise ValueError(f"No trading dates found for target_month={target_month!r}")
    sel_date = month_dates[-1]
    sel_pos = bisect_right(calendar_dates, sel_date)
    start_pos = max(0, sel_pos - lookback_sessions)
    end_pos = min(len(calendar_dates), sel_pos + (1 if include_next_session else 0))
    eff_next = calendar_dates[sel_pos] if sel_pos < len(calendar_dates) else None
    return calendar_dates[start_pos:end_pos], sel_date, eff_next


@dataclass(frozen=True)
class Exp002ARunResult:
    output_dir: Path
    mode: str
    metadata: dict[str, Any]
    universe_result: HistoricalUniverseResult | None
    acquisition_plan: dict[str, Any]
    resource_estimate: dict[str, Any]
    validation: dict[str, Any]


def run_exp002a(
    config: Exp002AConfig,
    *,
    mode: str = "pilot",
    run_id_override: str | None = None,
    write_outputs: bool = True,
) -> Exp002ARunResult:
    """Execute EXP002A in ``dry-run``, ``pilot``, or ``offline`` mode."""
    if mode not in ("dry-run", "pilot", "offline"):
        raise ValueError(f"Unsupported mode {mode!r}; expected 'dry-run', 'pilot', or 'offline'")

    np.random.seed(config.experiment.seed)
    executed_at = datetime.now(tz=TAIPEI_TZ)
    run_id = run_id_override or config.experiment.run_id or executed_at.strftime("%Y%m%dT%H%M%S")
    out_dir = Path(config.data.output_base_dir) / run_id

    wall0 = time.perf_counter()
    cpu0 = time.process_time()

    universe_result: HistoricalUniverseResult | None = None
    pilot_measurements: dict[str, Any] = {}
    validation: dict[str, Any] = {"mode": mode}

    if mode in ("pilot", "offline"):
        offline_only = mode == "offline"
        store = MarketWidePilotStore(
            config.data.pilot_data_dir,
            max_http_requests=config.pilot.max_http_requests,
            request_interval_seconds=config.pilot.request_interval_seconds,
            gzip_raw_snapshots=config.pilot.gzip_raw_snapshots,
        )
        t_acq0 = time.perf_counter()
        if offline_only and (store.processed_dir / "daily_prices.parquet").exists():
            cal_df, sm_df, px_df = store.load_processed_tables()
            cal_dates = sorted(pd.to_datetime(cal_df["date"]).dt.date.unique().tolist())
            price_dates, sel_date, eff_next = _select_pilot_price_dates(
                cal_dates,
                config.pilot.target_month,
                config.universe.turnover_lookback_sessions,
                config.pilot.include_effective_next_session,
            )
        else:
            cal_df = store.sync_trading_calendar(
                date.fromisoformat(config.pilot.calendar_start),
                date.fromisoformat(config.pilot.calendar_end),
                offline_only=offline_only,
            )
            sm_df = store.sync_security_master(
                include_finmind_info=config.pilot.include_finmind_info_enrichment,
                offline_only=offline_only,
            )
            cal_dates = sorted(pd.to_datetime(cal_df["date"]).dt.date.unique().tolist())
            price_dates, sel_date, eff_next = _select_pilot_price_dates(
                cal_dates,
                config.pilot.target_month,
                config.universe.turnover_lookback_sessions,
                config.pilot.include_effective_next_session,
            )
            px_df = store.sync_market_wide_daily_prices(
                price_dates,
                exclude_tpex_warrants=True,
                offline_only=offline_only,
            )
        acq_sec = time.perf_counter() - t_acq0

        t_uni0 = time.perf_counter()
        universe_result = build_historical_universe(
            px_df,
            cal_dates,
            sm_df,
            config.universe,
            target_months=[config.pilot.target_month],
        )
        uni_sec = time.perf_counter() - t_uni0

        # Measure actual disk sizes of raw and processed pilot files
        raw_files = [
            p for p in store.raw_dir.rglob("*") if p.is_file() and not p.name.startswith("_")
        ]
        raw_disk_bytes = sum(p.stat().st_size for p in raw_files)
        proc_files = [p for p in store.processed_dir.glob("*.parquet") if p.is_file()]
        proc_disk_bytes = sum(p.stat().st_size for p in proc_files)
        px_disk_bytes = (
            (store.processed_dir / "daily_prices.parquet").stat().st_size
            if (store.processed_dir / "daily_prices.parquet").exists()
            else 0
        )

        telem = store.telemetry.to_summary_dict()
        manifest_telem = reconstruct_manifest_telemetry(store.raw_dir)
        is_live_full = (
            int(telem.get("requests_executed") or 0) > 0
            and int(telem.get("requests_from_cache") or 0) == 0
        )
        if is_live_full:
            measurement_source = "measured_live_network"
            gz_ratio = (
                round(raw_disk_bytes / int(telem["raw_bytes_downloaded"]), 4)
                if int(telem["raw_bytes_downloaded"]) > 0 and config.pilot.gzip_raw_snapshots
                else None
            )
            twse_mean_b = telem.get("twse_daily_mean_raw_bytes")
            tpex_mean_b = telem.get("tpex_daily_mean_raw_bytes")
            twse_mean_lat = telem.get("twse_daily_mean_latency_s")
            tpex_mean_lat = telem.get("tpex_daily_mean_latency_s")
        elif int(manifest_telem.get("manifest_entries") or 0) > 0:
            measurement_source = "reconstructed_from_raw_manifest"
            gz_ratio = manifest_telem.get("raw_gzip_compression_ratio")
            twse_mean_b = manifest_telem.get("twse_daily_mean_raw_bytes") or telem.get(
                "twse_daily_mean_raw_bytes"
            )
            tpex_mean_b = manifest_telem.get("tpex_daily_mean_raw_bytes") or telem.get(
                "tpex_daily_mean_raw_bytes"
            )
            twse_mean_lat = manifest_telem.get("twse_daily_mean_latency_s")
            tpex_mean_lat = manifest_telem.get("tpex_daily_mean_latency_s")
        else:
            measurement_source = "fallback_defaults"
            gz_ratio = None
            twse_mean_b = telem.get("twse_daily_mean_raw_bytes")
            tpex_mean_b = telem.get("tpex_daily_mean_raw_bytes")
            twse_mean_lat = None
            tpex_mean_lat = None

        rows_per_day = round(len(px_df) / max(1, len(price_dates)), 1) if not px_df.empty else 0.0
        bytes_per_row = round(px_disk_bytes / max(1, len(px_df)), 2) if not px_df.empty else None

        pilot_measurements = {
            "measurement_source": measurement_source,
            "target_month": config.pilot.target_month,
            "selection_date": sel_date.isoformat(),
            "effective_start_date": eff_next.isoformat() if eff_next else None,
            "calendar_trading_days_loaded": len(cal_dates),
            "price_trading_days_loaded": len(price_dates),
            "daily_price_rows_processed": len(px_df),
            "pilot_mean_non_warrant_rows_per_day": rows_per_day,
            "security_master_rows": len(sm_df),
            "raw_files_count": len(raw_files),
            "raw_disk_bytes": raw_disk_bytes,
            "raw_disk_mb": round(raw_disk_bytes / (1024 * 1024), 3),
            "processed_parquet_disk_bytes": proc_disk_bytes,
            "processed_parquet_disk_mb": round(proc_disk_bytes / (1024 * 1024), 3),
            "processed_parquet_bytes_per_row": bytes_per_row,
            "raw_gzip_compression_ratio": gz_ratio,
            "acquisition_wall_seconds": round(acq_sec, 4),
            "universe_construction_wall_seconds": round(uni_sec, 4),
            **telem,
            "twse_daily_mean_raw_bytes": twse_mean_b,
            "tpex_daily_mean_raw_bytes": tpex_mean_b,
            "twse_daily_mean_latency_s": twse_mean_lat,
            "tpex_daily_mean_latency_s": tpex_mean_lat,
        }

        cross_check = _cross_check_against_exp001_local(
            px_df, Path(config.data.existing_exp001_data_dir), sel_date
        )
        membership_sha256 = _compute_membership_sha256(universe_result.membership_df)
        validation = {
            "mode": mode,
            "selection_date": sel_date.isoformat(),
            "effective_start_date": eff_next.isoformat() if eff_next else None,
            "membership_sha256": membership_sha256,
            "universe_invariants": universe_result.validation_summary,
            "exp001_local_cross_check": cross_check,
            "all_invariants_passed": all(
                bool(v)
                for k, v in universe_result.validation_summary.items()
                if k.startswith("all_")
            ),
        }

    acquisition_plan, resource_estimate = build_acquisition_plan_and_estimate(
        pilot_measurements=pilot_measurements if pilot_measurements else None,
        universe_size=config.universe.universe_size,
    )

    rss_mb = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 4)
    wall_sec = round(time.perf_counter() - wall0, 4)
    cpu_sec = round(time.process_time() - cpu0, 4)

    metadata: dict[str, Any] = {
        "experiment": config.experiment.name,
        "run_id": run_id,
        "mode": mode,
        "executed_at": executed_at.isoformat(),
        "git_commit": _get_git_commit(),
        "seed": config.experiment.seed,
        "runtime_seconds": wall_sec,
        "cpu_seconds": cpu_sec,
        "peak_rss_mb": rss_mb,
        "dependencies": _collect_deps(),
        "pilot_measurements": pilot_measurements,
        "config": config.model_dump(mode="json"),
    }

    if write_outputs:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "config.yaml").write_text(
            yaml.safe_dump(config.model_dump(mode="json"), sort_keys=False, allow_unicode=True),
            encoding="utf-8",
        )
        (out_dir / "metadata.json").write_text(
            json.dumps(metadata, indent=2, ensure_ascii=False, sort_keys=True), encoding="utf-8"
        )
        (out_dir / "acquisition_plan.json").write_text(
            json.dumps(acquisition_plan, indent=2, ensure_ascii=False, sort_keys=True),
            encoding="utf-8",
        )
        (out_dir / "resource_estimate.json").write_text(
            json.dumps(resource_estimate, indent=2, ensure_ascii=False, sort_keys=True),
            encoding="utf-8",
        )
        (out_dir / "validation.json").write_text(
            json.dumps(validation, indent=2, ensure_ascii=False, sort_keys=True), encoding="utf-8"
        )

        if universe_result is not None:
            universe_result.membership_df.to_parquet(
                out_dir / "universe_membership.parquet", engine="pyarrow", index=False
            )
            universe_result.rankings_df.to_csv(out_dir / "universe_rankings.csv", index=False)
            universe_result.exclusions_df.to_csv(out_dir / "universe_exclusions.csv", index=False)
            universe_result.coverage_summary_df.to_csv(
                out_dir / "coverage_summary.csv", index=False
            )
        else:
            # Dry-run writes empty schema-consistent placeholders cleanly
            pd.DataFrame().to_parquet(
                out_dir / "universe_membership.parquet", engine="pyarrow", index=False
            )
            for fname in (
                "universe_rankings.csv",
                "universe_exclusions.csv",
                "coverage_summary.csv",
            ):
                (out_dir / fname).write_text("", encoding="utf-8")

    return Exp002ARunResult(
        output_dir=out_dir,
        mode=mode,
        metadata=metadata,
        universe_result=universe_result,
        acquisition_plan=acquisition_plan,
        resource_estimate=resource_estimate,
        validation=validation,
    )


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="EXP002A — Historical Universe Construction and Data Acquisition Pilot"
    )
    parser.add_argument(
        "--config",
        type=str,
        default="experiments/exp002a_universe/config.yaml",
        help="Path to EXP002A YAML configuration file",
    )
    parser.add_argument(
        "--mode",
        type=str,
        choices=("dry-run", "pilot", "offline"),
        default="pilot",
        help=(
            "Execution mode: dry-run (plan only), pilot (bounded real fetch), "
            "offline (cached rebuild)"
        ),
    )
    parser.add_argument(
        "--run-id",
        type=str,
        default=None,
        help="Optional run identifier overriding config.experiment.run_id",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    cfg = load_exp002a_config(args.config)
    res = run_exp002a(cfg, mode=args.mode, run_id_override=args.run_id, write_outputs=True)

    print(f"EXP002A completed [mode={res.mode}] -> {res.output_dir}")
    print(f"  runtime_seconds : {res.metadata['runtime_seconds']:.3f}s")
    print(f"  peak_rss_mb     : {res.metadata['peak_rss_mb']:.2f} MB")
    if res.universe_result is not None and not res.universe_result.coverage_summary_df.empty:
        row = res.universe_result.coverage_summary_df.iloc[0]
        print(
            f"  selection_date  : {row['selection_date']} (effective {row['effective_start_date']})"
        )
        print(f"  is_provisional  : {row['is_provisional']}")
        print(f"  observed_total  : {int(row['total_observed_securities'])}")
        print(f"  eligible_stocks : {int(row['eligible_ordinary_stocks'])}")
        print(
            f"  selected_stocks : {int(row['selected_constituents'])} "
            f"(TWSE={int(row['selected_twse_count'])}, TPEx={int(row['selected_tpex_count'])})"
        )
        print(f"  membership_sha  : {res.validation.get('membership_sha256', '')[:16]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
