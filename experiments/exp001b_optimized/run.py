"""Runnable CLI entrypoint for EXP001B — Optimized Cross-Sectional Momentum Pipeline.

Usage:
    uv run python -m experiments.exp001b_optimized.run \
        --config experiments/exp001b_optimized/config.yaml
"""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import resource
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import yaml
from pydantic import BaseModel, ConfigDict, Field

from experiments.exp001_momentum.report import generate_html_report
from experiments.exp001_momentum.run import (
    ExperimentAnalysisConfig,
    ExperimentDataConfig,
    ExperimentFactorsConfig,
    ExperimentIdentityConfig,
    ExperimentLabelsConfig,
)
from experiments.exp001b_optimized.batch_loader import BatchPITDataLoader
from experiments.exp001b_optimized.engine import (
    compute_analysis_vectorized,
    compute_forward_returns_vectorized,
    compute_momentum_vectorized,
)
from twquant.data.storage import ParquetDuckDBStorage
from twquant.domain import TAIPEI_TZ


class Exp001BOutputConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_dir: str = "./outputs/exp001b_optimized"
    baseline_reference_dir: str = "./outputs/exp001_momentum/baseline_2024_2025"


class Exp001BUniverseConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    security_types: list[str] = Field(default_factory=lambda: ["common_stock"])
    exclude_etf: bool = True
    min_listing_days: int | None = None
    min_price: float | None = None
    min_avg_turnover: float | None = None


class Exp001BConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    experiment: ExperimentIdentityConfig = Field(
        default_factory=lambda: ExperimentIdentityConfig(name="exp001b_optimized")
    )
    data: ExperimentDataConfig = Field(default_factory=ExperimentDataConfig)
    universe: Exp001BUniverseConfig = Field(default_factory=Exp001BUniverseConfig)
    factors: ExperimentFactorsConfig = Field(default_factory=ExperimentFactorsConfig)
    labels: ExperimentLabelsConfig = Field(default_factory=ExperimentLabelsConfig)
    analysis: ExperimentAnalysisConfig = Field(default_factory=ExperimentAnalysisConfig)
    output: Exp001BOutputConfig = Field(default_factory=Exp001BOutputConfig)


def load_exp001b_config(path: str | Path) -> Exp001BConfig:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Expected mapping in config file {path}")
    return Exp001BConfig.model_validate(raw)


def _get_git_commit() -> str:
    try:
        res = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
            timeout=5,
        )
        return res.stdout.strip()
    except Exception:
        return "unknown"


def _collect_dependency_versions() -> dict[str, str]:
    pkgs = ("twquant", "numpy", "pandas", "pyarrow", "duckdb", "pydantic", "pyyaml", "plotly")
    versions: dict[str, str] = {"python": sys.version.split()[0]}
    for pkg in pkgs:
        try:
            versions[pkg] = importlib.metadata.version(pkg)
        except importlib.metadata.PackageNotFoundError:
            versions[pkg] = "not_installed"
    return versions


def _build_dataset_overview_from_panel(
    panel_sm: pd.DataFrame, panel_dp: pd.DataFrame, panel_tr: pd.DataFrame | None
) -> pd.DataFrame:
    rows: list[dict[str, object]] = []
    for rec in panel_sm.sort_values("symbol").to_dict(orient="records"):
        sym = str(rec["symbol"]).strip()
        dp_s = panel_dp[panel_dp["symbol"] == sym]
        tr_s = (
            panel_tr[panel_tr["symbol"] == sym]
            if (panel_tr is not None and not panel_tr.empty)
            else pd.DataFrame()
        )
        tr_valid = (
            tr_s[tr_s["is_adjustment_valid"].astype(bool)]
            if ("is_adjustment_valid" in tr_s.columns and not tr_s.empty)
            else pd.DataFrame()
        )
        rows.append(
            {
                "symbol": sym,
                "name": rec.get("name"),
                "security_type": rec.get("security_type"),
                "market": rec.get("market"),
                "listing_date": rec.get("listing_date"),
                "delisting_date": rec.get("delisting_date"),
                "eligible_price_rows": len(dp_s),
                "valid_tri_rows": len(tr_valid),
                "invalid_tri_rows": len(tr_s) - len(tr_valid),
                "first_eligible_date": dp_s["date"].min() if not dp_s.empty else None,
                "last_eligible_date": dp_s["date"].max() if not dp_s.empty else None,
            }
        )
    return pd.DataFrame(rows)


@dataclass(frozen=True)
class Exp001BRunResult:
    output_dir: Path
    metadata: dict[str, Any]
    stage_timings_df: pd.DataFrame
    summary_df: pd.DataFrame


def run_exp001b(
    config: Exp001BConfig,
    *,
    run_id_override: str | None = None,
    generate_report: bool = True,
    batch_loader: BatchPITDataLoader | None = None,
    use_cache: bool = True,
    write_outputs: bool = True,
) -> Exp001BRunResult:
    """Execute the optimized EXP001B pipeline end-to-end and persist all artifacts."""
    np.random.seed(config.experiment.seed)
    executed_at = datetime.now(tz=TAIPEI_TZ)
    run_id = (
        run_id_override
        or config.experiment.run_id
        or executed_at.strftime("%Y%m%dT%H%M%S_%z").replace("+", "p")
    )

    wall0 = time.perf_counter()
    cpu0 = time.process_time()

    storage = ParquetDuckDBStorage(config.data.path)
    owns_loader = batch_loader is None
    loader = batch_loader if batch_loader is not None else BatchPITDataLoader(storage)

    try:
        # Stage 1: Batch PIT panel load (single DuckDB conn, projected columns, version-aware cache)
        t_load0 = time.perf_counter()
        cpu_load0 = time.process_time()
        panel = loader.load_panel(
            start_date=config.data.start_date,
            end_date=config.data.end_date,
            research_markets=tuple(config.data.research_markets),
            strict_research_scope=config.data.strict_research_scope,
            security_types=tuple(config.universe.security_types),
            use_cache=use_cache,
        )
        load_wall = time.perf_counter() - t_load0
        load_cpu = time.process_time() - cpu_load0

        # Stage 2: Vectorized momentum factors (+ exact PIT fallback on dirty cells)
        t_fac0 = time.perf_counter()
        cpu_fac0 = time.process_time()
        factor_out = compute_momentum_vectorized(
            panel,
            windows=config.factors.windows,
            allow_verified_suspension_inside_window=(
                config.factors.allow_verified_suspension_inside_window
            ),
            storage=storage,
        )
        fac_wall = time.perf_counter() - t_fac0
        fac_cpu = time.process_time() - cpu_fac0

        # Stage 3: Hybrid vectorized tr_open_exit / tr_open_entry - 1 + scalar fallback labels
        t_lbl0 = time.perf_counter()
        cpu_lbl0 = time.process_time()
        label_out = compute_forward_returns_vectorized(
            panel,
            horizons=config.labels.horizons,
            benchmark_symbol=config.data.benchmark_symbol,
        )
        lbl_wall = time.perf_counter() - t_lbl0
        lbl_cpu = time.process_time() - cpu_lbl0

        # Stage 4: Vectorized cross-sectional IC, quantiles, and diagnostics
        t_ana0 = time.perf_counter()
        cpu_ana0 = time.process_time()
        daily_ic_df, summary_df, daily_q_df, q_sum_df, diagnostics = compute_analysis_vectorized(
            panel,
            factor_out,
            label_out,
            min_cross_section_size=config.analysis.min_cross_section_size,
            n_groups=config.analysis.quantiles,
            include_full_diagnostics=True,
        )
        assert diagnostics is not None
        ana_wall = time.perf_counter() - t_ana0
        ana_cpu = time.process_time() - cpu_ana0

        out_dir = Path(config.output.base_dir) / run_id
        rep_wall = 0.0
        rep_cpu = 0.0
        io_wall = 0.0
        io_cpu = 0.0

        rss_mb = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 4)

        stage_rows = [
            {
                "stage": "batch_pit_load",
                "wall_seconds": round(load_wall, 6),
                "cpu_seconds": round(load_cpu, 6),
            },
            {
                "stage": "factors_vectorized",
                "wall_seconds": round(fac_wall, 6),
                "cpu_seconds": round(fac_cpu, 6),
            },
            {
                "stage": "labels_hybrid_vectorized",
                "wall_seconds": round(lbl_wall, 6),
                "cpu_seconds": round(lbl_cpu, 6),
            },
            {
                "stage": "analysis_and_diagnostics",
                "wall_seconds": round(ana_wall, 6),
                "cpu_seconds": round(ana_cpu, 6),
            },
        ]

        metadata: dict[str, Any] = {
            "experiment": config.experiment.name,
            "run_id": run_id,
            "executed_at": executed_at.isoformat(timespec="seconds"),
            "git_commit": _get_git_commit(),
            "seed": config.experiment.seed,
            "date_range": {
                "start_date": panel.decision_dates[0].isoformat() if panel.decision_dates else None,
                "end_date": panel.decision_dates[-1].isoformat() if panel.decision_dates else None,
                "trading_day_count": len(panel.decision_dates),
            },
            "data_versions": panel.data_versions,
            "coverage_fingerprints": panel.coverage_fingerprints,
            "config": config.model_dump(mode="json"),
            "dependencies": _collect_dependency_versions(),
            "telemetry": {
                "duckdb_connections_created": loader.telemetry.duckdb_connections_created,
                "sql_queries_executed": loader.telemetry.sql_queries_executed,
                "parquet_reads": loader.telemetry.parquet_reads,
                "cache_hits": loader.telemetry.cache_hits,
                "cache_misses": loader.telemetry.cache_misses,
                "factor_pit_fallback_dates": factor_out.pit_fallback_dates,
                "factor_pit_fallback_cells": factor_out.pit_fallback_cells,
                "label_vectorized_valid": label_out.vectorized_valid_count,
                "label_vectorized_excluded": label_out.vectorized_excluded_count,
                "label_scalar_fallback": label_out.scalar_fallback_count,
            },
            "diagnostics": diagnostics.diagnostics_dict,
        }

        if write_outputs:
            t_io0 = time.perf_counter()
            cpu_io0 = time.process_time()
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "config.yaml").write_text(
                yaml.safe_dump(config.model_dump(mode="json"), sort_keys=False, allow_unicode=True),
                encoding="utf-8",
            )
            factor_out.result.factors_df.to_parquet(
                out_dir / "factors.parquet", engine="pyarrow", index=False
            )
            label_out.labels_df.to_parquet(
                out_dir / "forward_returns.parquet", engine="pyarrow", index=False
            )
            daily_ic_df.to_parquet(out_dir / "daily_ic.parquet", engine="pyarrow", index=False)
            daily_q_df.to_parquet(
                out_dir / "quantile_returns.parquet", engine="pyarrow", index=False
            )
            summary_df.to_csv(out_dir / "summary.csv", index=False)
            diagnostics.exclusions_df.to_csv(out_dir / "exclusions.csv", index=False)
            io_wall = time.perf_counter() - t_io0
            io_cpu = time.process_time() - cpu_io0

            if generate_report:
                t_rep0 = time.perf_counter()
                cpu_rep0 = time.process_time()
                overview_df = _build_dataset_overview_from_panel(
                    panel.security_master_df, panel.daily_prices_df, panel.total_return_prices_df
                )
                metadata["runtime_seconds"] = round(time.perf_counter() - wall0, 4)
                metadata["peak_memory_mb"] = rss_mb
                generate_html_report(
                    out_dir / "report.html",
                    metadata=metadata,
                    dataset_overview_df=overview_df,
                    factors_df=factor_out.result.factors_df,
                    daily_ic_df=daily_ic_df,
                    summary_df=summary_df,
                    daily_quantile_df=daily_q_df,
                    quantile_summary_df=q_sum_df,
                    diagnostics=diagnostics,
                    factor_names=factor_out.factor_names,
                    horizons=label_out.horizons,
                    calendar_dates=panel.all_trading_days,
                    min_cross_section_size=config.analysis.min_cross_section_size,
                    n_groups=config.analysis.quantiles,
                    rolling_ic_window=config.analysis.rolling_ic_window,
                )
                rep_wall = time.perf_counter() - t_rep0
                rep_cpu = time.process_time() - cpu_rep0

        total_wall = time.perf_counter() - wall0
        total_cpu = time.process_time() - cpu0
        stage_rows.extend(
            [
                {
                    "stage": "artifact_io",
                    "wall_seconds": round(io_wall, 6),
                    "cpu_seconds": round(io_cpu, 6),
                },
                {
                    "stage": "report_html",
                    "wall_seconds": round(rep_wall, 6),
                    "cpu_seconds": round(rep_cpu, 6),
                },
                {
                    "stage": "total_end_to_end",
                    "wall_seconds": round(total_wall, 6),
                    "cpu_seconds": round(total_cpu, 6),
                },
            ]
        )
        stage_timings_df = pd.DataFrame(stage_rows)
        metadata["runtime_seconds"] = round(total_wall, 6)
        metadata["cpu_seconds"] = round(total_cpu, 6)
        metadata["peak_memory_mb"] = rss_mb
        metadata["max_rss_mb"] = rss_mb
        metadata["stage_runtime_seconds"] = {
            row["stage"]: row["wall_seconds"] for row in stage_rows
        }

        if write_outputs:
            stage_timings_df.to_csv(out_dir / "stage_timings.csv", index=False)
            (out_dir / "metadata.json").write_text(
                json.dumps(metadata, indent=2, ensure_ascii=False, sort_keys=True),
                encoding="utf-8",
            )

        return Exp001BRunResult(
            output_dir=out_dir,
            metadata=metadata,
            stage_timings_df=stage_timings_df,
            summary_df=summary_df,
        )
    finally:
        if owns_loader:
            loader.close()


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="EXP001B — Optimized Cross-Sectional Momentum Pipeline"
    )
    parser.add_argument(
        "--config",
        type=str,
        default="experiments/exp001b_optimized/config.yaml",
        help="Path to EXP001B YAML configuration file.",
    )
    parser.add_argument("--run-id", type=str, default=None, help="Explicit run identifier.")
    parser.add_argument("--no-report", action="store_true", help="Skip HTML report generation.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_arg_parser().parse_args(argv)
    cfg = load_exp001b_config(args.config)
    res = run_exp001b(
        cfg,
        run_id_override=args.run_id,
        generate_report=not args.no_report,
    )
    print(f"EXP001B completed in {res.metadata['runtime_seconds']:.3f}s -> {res.output_dir}")
    print(res.stage_timings_df.to_string(index=False))
    print(res.summary_df.to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
