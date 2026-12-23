"""Runnable CLI entrypoint for EXP001 — Cross-Sectional Momentum Factor Research.

Usage:
    uv run python -m experiments.exp001_momentum.run \
        --config experiments/exp001_momentum/config.yaml
"""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import resource
import subprocess
import sys
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from experiments.exp001_momentum.analysis import (
    SUPPORTED_QUANTILE_COUNTS,
    compute_daily_ic,
    compute_factor_diagnostics,
    compute_quantile_returns,
    summarize_ic,
)
from experiments.exp001_momentum.factors import factor_column_name, generate_momentum_factors
from experiments.exp001_momentum.labels import load_and_compute_forward_labels
from twquant.data.calendar import TaiwanTradingCalendar
from twquant.data.coverage import compute_coverage_sha256
from twquant.data.loader import PointInTimeDataLoader
from twquant.data.schemas import DatasetName
from twquant.data.storage import ParquetDuckDBStorage, StorageTier
from twquant.domain import TAIPEI_TZ


class ExperimentIdentityConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = "exp001_momentum"
    seed: int = 42
    run_id: str | None = None


class ExperimentDataConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = "./data"
    research_markets: list[str] = Field(default_factory=lambda: ["TWSE", "TPEX"])
    strict_research_scope: bool = True
    benchmark_symbol: str | None = "0050"
    start_date: date | None = None
    end_date: date | None = None


class ExperimentUniverseConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    security_types: list[str] = Field(default_factory=lambda: ["common_stock"])
    exclude_etf: bool = True
    min_listing_days: int | None = None
    min_price: float | None = None
    min_avg_turnover: float | None = None


class ExperimentFactorsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    windows: list[int] = Field(default_factory=lambda: [20, 60, 120])
    allow_verified_suspension_inside_window: bool = True

    @field_validator("windows")
    @classmethod
    def _validate_windows(cls, v: list[int]) -> list[int]:
        if not v or any(w <= 0 for w in v):
            raise ValueError("factors.windows must contain positive integers")
        return sorted(set(v))


class ExperimentLabelsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    horizons: list[int] = Field(default_factory=lambda: [1, 5, 10, 20])

    @field_validator("horizons")
    @classmethod
    def _validate_horizons(cls, v: list[int]) -> list[int]:
        if not v or any(h <= 0 for h in v):
            raise ValueError("labels.horizons must contain positive integers")
        return sorted(set(v))


class ExperimentAnalysisConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    min_cross_section_size: int = 5
    quantiles: int = 2
    supported_quantiles: list[int] = Field(default_factory=lambda: [2, 3, 5])
    rolling_ic_window: int = 20

    @field_validator("quantiles")
    @classmethod
    def _validate_quantiles(cls, v: int) -> int:
        if v not in SUPPORTED_QUANTILE_COUNTS:
            raise ValueError(
                f"analysis.quantiles must be one of {sorted(SUPPORTED_QUANTILE_COUNTS)}, got {v}"
            )
        return v

    @field_validator("min_cross_section_size")
    @classmethod
    def _validate_min_cs(cls, v: int) -> int:
        if v < 2:
            raise ValueError("analysis.min_cross_section_size must be >= 2")
        return v


class ExperimentOutputConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_dir: str = "./outputs/exp001_momentum"


class Exp001Config(BaseModel):
    model_config = ConfigDict(extra="forbid")

    experiment: ExperimentIdentityConfig = Field(default_factory=ExperimentIdentityConfig)
    data: ExperimentDataConfig = Field(default_factory=ExperimentDataConfig)
    universe: ExperimentUniverseConfig = Field(default_factory=ExperimentUniverseConfig)
    factors: ExperimentFactorsConfig = Field(default_factory=ExperimentFactorsConfig)
    labels: ExperimentLabelsConfig = Field(default_factory=ExperimentLabelsConfig)
    analysis: ExperimentAnalysisConfig = Field(default_factory=ExperimentAnalysisConfig)
    output: ExperimentOutputConfig = Field(default_factory=ExperimentOutputConfig)


def load_experiment_config(path: str | Path) -> Exp001Config:
    """Load and validate an EXP001 YAML configuration file."""
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Expected mapping in config file {path}")
    return Exp001Config.model_validate(raw)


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


def _build_dataset_overview(
    storage: ParquetDuckDBStorage,
) -> pd.DataFrame:
    sm = storage.read(DatasetName.SECURITY_MASTER.value, tier=StorageTier.PROCESSED)
    dp = storage.read(DatasetName.DAILY_PRICES.value, tier=StorageTier.PROCESSED)
    tr = (
        storage.read(DatasetName.TOTAL_RETURN_PRICES.value, tier=StorageTier.PROCESSED)
        if storage.list_versions(DatasetName.TOTAL_RETURN_PRICES.value, tier=StorageTier.PROCESSED)
        else pd.DataFrame()
    )

    rows: list[dict[str, object]] = []
    for rec in sm.sort_values("symbol").to_dict(orient="records"):
        sym = str(rec["symbol"]).strip()
        dp_s = dp[dp["symbol"].astype(str).str.strip() == sym]
        dp_elig = (
            dp_s[dp_s["research_eligible"].astype(bool)]
            if "research_eligible" in dp_s.columns
            else dp_s
        )
        tr_s = tr[tr["symbol"].astype(str).str.strip() == sym] if not tr.empty else pd.DataFrame()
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
                "daily_price_rows": len(dp_s),
                "eligible_price_rows": len(dp_elig),
                "excluded_price_rows": int(len(dp_s) - len(dp_elig)),
                "valid_tri_rows": len(tr_valid),
                "invalid_tri_rows": int(len(tr_s) - len(tr_valid)),
                "first_eligible_date": dp_elig["date"].min() if not dp_elig.empty else None,
                "last_eligible_date": dp_elig["date"].max() if not dp_elig.empty else None,
            }
        )
    return pd.DataFrame(rows)


def run_experiment(
    config: Exp001Config,
    *,
    run_id_override: str | None = None,
    generate_report: bool = True,
) -> Path:
    """Execute EXP001 end-to-end and persist all reproducible artifacts."""
    np.random.seed(config.experiment.seed)
    executed_at = datetime.now(tz=TAIPEI_TZ)
    run_id = (
        run_id_override
        or config.experiment.run_id
        or executed_at.strftime("%Y%m%dT%H%M%S_%z").replace("+", "p")
    )

    t0 = time.perf_counter()

    storage = ParquetDuckDBStorage(config.data.path)
    cal_df = storage.read(DatasetName.TRADING_CALENDAR.value, tier=StorageTier.PROCESSED)
    calendar = TaiwanTradingCalendar.from_dataframe(cal_df)

    all_cal_days = calendar.trading_days(
        cal_df["date"].min().date()
        if isinstance(cal_df["date"].min(), datetime | pd.Timestamp)
        else cal_df["date"].min(),
        cal_df["date"].max().date()
        if isinstance(cal_df["date"].max(), datetime | pd.Timestamp)
        else cal_df["date"].max(),
    )
    start_d = config.data.start_date or all_cal_days[0]
    end_d = config.data.end_date or all_cal_days[-1]
    decision_dates = calendar.trading_days(start_d, end_d)

    # Read corporate_actions coverage records once for factor & label interval verification
    ca_cov_records = storage.read_coverage(
        DatasetName.CORPORATE_ACTIONS.value, tier=StorageTier.PROCESSED
    )
    has_ca_ds = bool(
        storage.list_versions(DatasetName.CORPORATE_ACTIONS.value, tier=StorageTier.PROCESSED)
    )
    has_ca_cov = ca_cov_records is not None or not has_ca_ds

    loader = PointInTimeDataLoader(
        storage,
        calendar,
        research_markets=tuple(config.data.research_markets),
        strict_research_scope=config.data.strict_research_scope,
    )

    # 1. Strict PIT Momentum Factor Calculation (ZERO access to forward labels!)
    t_fac0 = time.perf_counter()
    factor_result = generate_momentum_factors(
        loader,
        calendar,
        decision_dates,
        windows=config.factors.windows,
        security_types=config.universe.security_types,
        research_markets=tuple(config.data.research_markets),
        coverage_records=ca_cov_records,
        has_coverage_metadata=has_ca_cov,
        allow_verified_suspension_inside_window=(
            config.factors.allow_verified_suspension_inside_window
        ),
    )
    factor_sec = time.perf_counter() - t_fac0

    # 2. Isolated Forward Holding-Period Labels (via verified compute_open_to_open_holding_return)
    t_lbl0 = time.perf_counter()
    decision_symbol_pairs = (
        list(
            factor_result.factors_df[["date", "symbol"]]
            .drop_duplicates()
            .itertuples(index=False, name=None)
        )
        if not factor_result.factors_df.empty
        else []
    )
    labels_df = load_and_compute_forward_labels(
        storage,
        calendar,
        decision_symbol_pairs,
        horizons=config.labels.horizons,
        research_markets=tuple(config.data.research_markets),
        strict_research_scope=config.data.strict_research_scope,
        benchmark_symbol=config.data.benchmark_symbol,
        benchmark_dates=decision_dates,
    )
    label_sec = time.perf_counter() - t_lbl0

    factor_names = [factor_column_name(w) for w in config.factors.windows]
    horizons = list(config.labels.horizons)

    # 3. Daily Cross-Sectional IC & Summary across all 12 factor-horizon combinations
    t_ana0 = time.perf_counter()
    daily_ic_df = compute_daily_ic(
        factor_result.factors_df,
        labels_df,
        min_cross_section_size=config.analysis.min_cross_section_size,
        factor_names=factor_names,
        horizons=horizons,
    )
    summary_df = summarize_ic(
        daily_ic_df,
        factor_names=factor_names,
        horizons=horizons,
    )

    # 4. Quantile Analysis (membership strictly from decision-date factor values)
    daily_quantile_df, quantile_summary_df = compute_quantile_returns(
        factor_result.factors_df,
        labels_df,
        n_groups=config.analysis.quantiles,
        min_cross_section_size=config.analysis.min_cross_section_size,
        factor_names=factor_names,
        horizons=horizons,
    )

    # 5. Factor Diagnostics & Post-Hoc Exclusion Attribution
    sm_full = storage.read(DatasetName.SECURITY_MASTER.value, tier=StorageTier.PROCESSED)
    dp_full = storage.read(DatasetName.DAILY_PRICES.value, tier=StorageTier.PROCESSED)
    diagnostics = compute_factor_diagnostics(
        factor_result.factors_df,
        labels_df,
        daily_ic_df,
        daily_quantile_df,
        factor_result.universe_exclusions_df,
        factor_names=factor_names,
        horizons=horizons,
        n_groups=config.analysis.quantiles,
        security_master_full=sm_full,
        daily_prices_full=dp_full,
        calendar_dates=all_cal_days,
    )

    dataset_overview_df = _build_dataset_overview(storage)
    analysis_sec = time.perf_counter() - t_ana0

    elapsed_sec = time.perf_counter() - t0
    rss_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    peak_rss_mb = round(rss_kb / 1024.0, 4)

    # Collect dataset versions & coverage fingerprints
    data_versions: dict[str, dict[str, Any]] = {}
    coverage_fingerprints: dict[str, str | None] = {}
    for ds in (
        DatasetName.TRADING_CALENDAR,
        DatasetName.SECURITY_MASTER,
        DatasetName.DAILY_PRICES,
        DatasetName.CORPORATE_ACTIONS,
        DatasetName.TOTAL_RETURN_PRICES,
        DatasetName.VALUATIONS,
    ):
        if storage.list_versions(ds.value, tier=StorageTier.PROCESSED):
            rec = storage.get_version_record(ds.value, tier=StorageTier.PROCESSED)
            data_versions[ds.value] = {
                "version": rec.version,
                "row_count": rec.row_count,
                "content_sha256": rec.content_sha256,
                "created_at": rec.created_at,
            }
        cov_recs = storage.read_coverage(ds.value, tier=StorageTier.PROCESSED)
        coverage_fingerprints[ds.value] = (
            compute_coverage_sha256(cov_recs) if cov_recs is not None else None
        )

    out_dir = Path(config.output.base_dir) / run_id
    out_dir.mkdir(parents=True, exist_ok=True)

    metadata: dict[str, Any] = {
        "experiment": config.experiment.name,
        "run_id": run_id,
        "executed_at": executed_at.isoformat(timespec="seconds"),
        "git_commit": _get_git_commit(),
        "seed": config.experiment.seed,
        "date_range": {
            "start_date": decision_dates[0].isoformat() if decision_dates else None,
            "end_date": decision_dates[-1].isoformat() if decision_dates else None,
            "trading_day_count": len(decision_dates),
        },
        "data_versions": data_versions,
        "coverage_fingerprints": coverage_fingerprints,
        "config": config.model_dump(mode="json"),
        "dependencies": _collect_dependency_versions(),
        "runtime_seconds": round(elapsed_sec, 4),
        "stage_runtime_seconds": {
            "factors_pit": round(factor_sec, 4),
            "labels_open_to_open": round(label_sec, 4),
            "analysis_and_diagnostics": round(analysis_sec, 4),
        },
        "peak_memory_mb": peak_rss_mb,
        "max_rss_mb": peak_rss_mb,
        "diagnostics": diagnostics.diagnostics_dict,
    }

    # Persist all 9 required output artifacts
    (out_dir / "config.yaml").write_text(
        yaml.safe_dump(config.model_dump(mode="json"), sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    (out_dir / "metadata.json").write_text(
        json.dumps(metadata, indent=2, ensure_ascii=False, sort_keys=True),
        encoding="utf-8",
    )
    factor_result.factors_df.to_parquet(out_dir / "factors.parquet", engine="pyarrow", index=False)
    labels_df.to_parquet(out_dir / "forward_returns.parquet", engine="pyarrow", index=False)
    daily_ic_df.to_parquet(out_dir / "daily_ic.parquet", engine="pyarrow", index=False)
    daily_quantile_df.to_parquet(
        out_dir / "quantile_returns.parquet", engine="pyarrow", index=False
    )
    summary_df.to_csv(out_dir / "summary.csv", index=False)
    diagnostics.exclusions_df.to_csv(out_dir / "exclusions.csv", index=False)

    if generate_report:
        from experiments.exp001_momentum.report import generate_html_report

        generate_html_report(
            out_dir / "report.html",
            metadata=metadata,
            dataset_overview_df=dataset_overview_df,
            factors_df=factor_result.factors_df,
            daily_ic_df=daily_ic_df,
            summary_df=summary_df,
            daily_quantile_df=daily_quantile_df,
            quantile_summary_df=quantile_summary_df,
            diagnostics=diagnostics,
            factor_names=factor_names,
            horizons=horizons,
            calendar_dates=all_cal_days,
            min_cross_section_size=config.analysis.min_cross_section_size,
            n_groups=config.analysis.quantiles,
            rolling_ic_window=config.analysis.rolling_ic_window,
        )

    return out_dir


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="EXP001 — Cross-Sectional Momentum Factor Research"
    )
    parser.add_argument(
        "--config",
        type=str,
        default="experiments/exp001_momentum/config.yaml",
        help="Path to EXP001 YAML configuration file.",
    )
    parser.add_argument(
        "--run-id",
        type=str,
        default=None,
        help="Optional explicit run identifier for output directory.",
    )
    parser.add_argument(
        "--quantiles",
        type=int,
        default=None,
        choices=[2, 3, 5],
        help="Optional override for number of quantile groups (2, 3, or 5).",
    )
    parser.add_argument(
        "--min-cross-section-size",
        type=int,
        default=None,
        help="Optional override for minimum daily cross-sectional sample size.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(argv)
    cfg = load_experiment_config(args.config)
    if args.quantiles is not None:
        cfg = cfg.model_copy(
            update={
                "analysis": cfg.analysis.model_copy(update={"quantiles": args.quantiles}),
            }
        )
    if args.min_cross_section_size is not None:
        cfg = cfg.model_copy(
            update={
                "analysis": cfg.analysis.model_copy(
                    update={"min_cross_section_size": args.min_cross_section_size}
                ),
            }
        )

    out_dir = run_experiment(cfg, run_id_override=args.run_id)
    summary_df = pd.read_csv(out_dir / "summary.csv")
    print(f"EXP001 completed. Artifacts written to: {out_dir}")
    print(summary_df.to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
