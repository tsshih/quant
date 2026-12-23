"""Consolidated reproducible runner for EXP001C (built on EXP001B optimized numerical core).

Usage:
    uv run python -m experiments.exp001c_research.run \
        --config experiments/exp001c_research/config.yaml
"""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import resource
import statistics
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
from pydantic import BaseModel, ConfigDict, Field, field_validator

from experiments.exp001_momentum.analysis import SUPPORTED_QUANTILE_COUNTS
from experiments.exp001_momentum.run import (
    ExperimentDataConfig,
    ExperimentFactorsConfig,
    ExperimentIdentityConfig,
    ExperimentLabelsConfig,
)
from experiments.exp001b_optimized.batch_loader import BatchPITDataLoader
from experiments.exp001b_optimized.engine import (
    compute_forward_returns_vectorized,
    compute_momentum_vectorized,
)
from experiments.exp001b_optimized.run import (
    Exp001BUniverseConfig,
    _build_dataset_overview_from_panel,
)
from experiments.exp001c_research.methodology import (
    DEFAULT_ZERO_RETURN_RANK_EPS,
    build_sample_eligibility_masks,
    compute_benchmark_aligned_comparison,
    compute_consistent_diagnostics,
    compute_corrected_quantile_returns,
    compute_ic_native_and_common,
)
from experiments.exp001c_research.report import generate_exp001c_html_report
from twquant.data.storage import ParquetDuckDBStorage
from twquant.domain import TAIPEI_TZ


class Exp001CAnalysisConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    min_cross_section_size: int = 5
    min_group_realized_count: int = 1
    min_group_coverage: float = 0.0
    quantiles: int = 2
    supported_quantiles: list[int] = Field(default_factory=lambda: [2, 3, 5])
    rolling_ic_window: int = 20
    rolling_ic_min_periods: int = 5
    diagnostics_min_cross_section_size: int = 5
    zero_return_rank_eps: float = DEFAULT_ZERO_RETURN_RANK_EPS

    @field_validator("quantiles")
    @classmethod
    def _val_q(cls, v: int) -> int:
        if v not in SUPPORTED_QUANTILE_COUNTS:
            raise ValueError(f"quantiles must be in {sorted(SUPPORTED_QUANTILE_COUNTS)}, got {v}")
        return v

    @field_validator("min_group_coverage")
    @classmethod
    def _val_cov(cls, v: float) -> float:
        if not (0.0 <= v <= 1.0):
            raise ValueError(f"min_group_coverage must be in [0, 1], got {v}")
        return v


class Exp001COutputConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_dir: str = "./outputs/exp001c_research"
    exp001_reference_dir: str = "./outputs/exp001_momentum/baseline_2024_2025"
    exp001b_reference_dir: str = "./outputs/exp001b_optimized/optimized_2024_2025"


class Exp001CConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    experiment: ExperimentIdentityConfig = Field(
        default_factory=lambda: ExperimentIdentityConfig(name="exp001c_research")
    )
    data: ExperimentDataConfig = Field(default_factory=ExperimentDataConfig)
    universe: Exp001BUniverseConfig = Field(default_factory=Exp001BUniverseConfig)
    factors: ExperimentFactorsConfig = Field(default_factory=ExperimentFactorsConfig)
    labels: ExperimentLabelsConfig = Field(default_factory=ExperimentLabelsConfig)
    analysis: Exp001CAnalysisConfig = Field(default_factory=Exp001CAnalysisConfig)
    output: Exp001COutputConfig = Field(default_factory=Exp001COutputConfig)


def load_exp001c_config(path: str | Path) -> Exp001CConfig:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Expected mapping in config file {path}")
    return Exp001CConfig.model_validate(raw)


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


def _collect_deps() -> dict[str, str]:
    pkgs = ("twquant", "numpy", "pandas", "pyarrow", "duckdb", "pydantic", "pyyaml", "plotly")
    out: dict[str, str] = {"python": sys.version.split()[0]}
    for pkg in pkgs:
        try:
            out[pkg] = importlib.metadata.version(pkg)
        except importlib.metadata.PackageNotFoundError:
            out[pkg] = "not_installed"
    return out


def _reconcile_against_reference(
    cur_factors: pd.DataFrame,
    cur_labels: pd.DataFrame,
    cur_native_sum: pd.DataFrame,
    cur_q_sum: pd.DataFrame,
    ref_dir: Path,
    ref_label: str,
) -> dict[str, Any]:
    """Verify financial factor/label numerical equivalence & explain methodology diffs."""
    if not ref_dir.is_dir():
        return {"reference": ref_label, "available": False, "path": str(ref_dir)}

    f_ref = pd.read_parquet(ref_dir / "factors.parquet")
    l_ref = pd.read_parquet(ref_dir / "forward_returns.parquet")

    # Factor value equivalence
    fm = f_ref.merge(
        cur_factors, on=["date", "factor_name", "symbol"], how="outer", suffixes=("_ref", "_cur")
    )
    f_fin = fm["value_ref"].notna() & fm["value_cur"].notna()
    f_nan_match = bool((fm["value_ref"].isna() == fm["value_cur"].isna()).all())
    f_max_abs = (
        float(np.max(np.abs(fm.loc[f_fin, "value_ref"] - fm.loc[f_fin, "value_cur"])))
        if f_fin.any()
        else 0.0
    )

    # Forward return equivalence
    lm = l_ref.merge(
        cur_labels,
        on=["date", "is_benchmark", "horizon", "symbol"],
        how="outer",
        suffixes=("_ref", "_cur"),
    )
    l_fin = lm["forward_return_ref"].notna() & lm["forward_return_cur"].notna()
    l_nan_match = bool((lm["forward_return_ref"].isna() == lm["forward_return_cur"].isna()).all())
    l_max_abs = (
        float(
            np.max(
                np.abs(lm.loc[l_fin, "forward_return_ref"] - lm.loc[l_fin, "forward_return_cur"])
            )
        )
        if l_fin.any()
        else 0.0
    )

    # Summary Rank IC & Spread diff tracking
    s_ref = pd.read_csv(ref_dir / "summary.csv")
    sm = s_ref.merge(cur_native_sum, on=["factor_name", "horizon"], suffixes=("_ref", "_cur"))
    ric_diff_max = float(np.max(np.abs(sm["mean_rank_ic_ref"] - sm["mean_rank_ic_cur"])))
    pic_diff_max = float(np.max(np.abs(sm["mean_ic_ref"] - sm["mean_ic_cur"])))

    # Specific check: MOM_120 / FWD_20D spread before vs after AUD-001 correction
    q_ref_df = pd.read_parquet(ref_dir / "quantile_returns.parquet")
    m120_ref_sp = q_ref_df[
        (q_ref_df["factor_name"] == "MOM_120")
        & (q_ref_df["horizon"] == 20)
        & (q_ref_df["quantile_group"] == 2)
    ]["top_minus_bottom_spread"].mean()
    m120_cur_row = cur_q_sum[
        (cur_q_sum["sample_mode"] == "native")
        & (cur_q_sum["factor_name"] == "MOM_120")
        & (cur_q_sum["horizon"] == 20)
        & (cur_q_sum["quantile_group"] == 2)
    ]
    m120_cur_sp = (
        float(m120_cur_row.iloc[0]["mean_top_minus_bottom_spread"])
        if not m120_cur_row.empty
        else float("nan")
    )

    return {
        "reference": ref_label,
        "available": True,
        "path": str(ref_dir),
        "factors_row_count_match": len(f_ref) == len(cur_factors),
        "factors_nan_mask_exact_match": f_nan_match,
        "factors_max_abs_diff": f_max_abs,
        "factors_equivalent": f_nan_match and f_max_abs <= 1e-12,
        "forward_returns_row_count_match": len(l_ref) == len(cur_labels),
        "forward_returns_nan_mask_exact_match": l_nan_match,
        "forward_returns_max_abs_diff": l_max_abs,
        "forward_returns_equivalent": l_nan_match and l_max_abs <= 1e-12,
        "native_mean_pearson_ic_max_abs_diff": pic_diff_max,
        "native_mean_rank_ic_max_abs_diff": ric_diff_max,
        "mom120_h20_spread_ref_unfiltered": (float(m120_ref_sp) if pd.notna(m120_ref_sp) else None),
        "mom120_h20_spread_exp001c_corrected": (m120_cur_sp if np.isfinite(m120_cur_sp) else None),
    }


@dataclass(frozen=True)
class Exp001CRunResult:
    output_dir: Path
    metadata: dict[str, Any]
    native_summary_df: pd.DataFrame
    common_summary_df: pd.DataFrame
    quantile_summary_df: pd.DataFrame
    benchmark_aligned_df: pd.DataFrame
    comparison_payload: dict[str, Any]


def run_exp001c(
    config: Exp001CConfig,
    *,
    run_id_override: str | None = None,
    generate_report: bool = True,
    batch_loader: BatchPITDataLoader | None = None,
    use_cache: bool = True,
    write_outputs: bool = True,
) -> Exp001CRunResult:
    """Execute EXP001C end-to-end reusing EXP001B's optimized numerical foundation."""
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
        # 1. Batch PIT panel loading (reused directly from EXP001B)
        t0 = time.perf_counter()
        panel = loader.load_panel(
            start_date=config.data.start_date,
            end_date=config.data.end_date,
            research_markets=tuple(config.data.research_markets),
            strict_research_scope=config.data.strict_research_scope,
            security_types=tuple(config.universe.security_types),
            use_cache=use_cache,
        )
        load_sec = time.perf_counter() - t0

        # 2. Vectorized PIT momentum factors (reused directly from EXP001B)
        t0 = time.perf_counter()
        factor_out = compute_momentum_vectorized(
            panel,
            windows=config.factors.windows,
            allow_verified_suspension_inside_window=(
                config.factors.allow_verified_suspension_inside_window
            ),
            storage=storage,
        )
        fac_sec = time.perf_counter() - t0

        # 3. Hybrid vectorized open-to-open forward returns (reused directly from EXP001B)
        t0 = time.perf_counter()
        label_out = compute_forward_returns_vectorized(
            panel,
            horizons=config.labels.horizons,
            benchmark_symbol=config.data.benchmark_symbol,
        )
        lbl_sec = time.perf_counter() - t0

        # 4. Corrected Research Sample Contract, Native/Common IC, Quantiles & Benchmark
        t0 = time.perf_counter()
        masks = build_sample_eligibility_masks(
            panel,
            factor_out,
            label_out,
            min_cross_section_size=config.analysis.min_cross_section_size,
            benchmark_symbol=config.data.benchmark_symbol,
        )
        daily_ic_df, native_sum_df, common_sum_df = compute_ic_native_and_common(
            panel,
            factor_out,
            label_out,
            masks,
            min_cross_section_size=config.analysis.min_cross_section_size,
            zero_return_rank_eps=config.analysis.zero_return_rank_eps,
        )
        daily_q_df, summary_q_df = compute_corrected_quantile_returns(
            panel,
            factor_out,
            label_out,
            masks,
            n_groups=config.analysis.quantiles,
            min_cross_section_size=config.analysis.min_cross_section_size,
            min_group_realized_count=config.analysis.min_group_realized_count,
            min_group_coverage=config.analysis.min_group_coverage,
            zero_return_rank_eps=config.analysis.zero_return_rank_eps,
        )
        # Attach corrected quantile spread onto native_summary & common_summary for completeness
        top_q = summary_q_df[summary_q_df["quantile_group"] == config.analysis.quantiles][
            [
                "sample_mode",
                "factor_name",
                "horizon",
                "valid_eval_dates",
                "mean_top_minus_bottom_spread",
                "median_top_minus_bottom_spread",
            ]
        ].rename(
            columns={
                "valid_eval_dates": "valid_quantile_eval_dates",
                "mean_top_minus_bottom_spread": "mean_quantile_spread",
                "median_top_minus_bottom_spread": "median_quantile_spread",
            }
        )
        native_sum_df = native_sum_df.merge(
            top_q[top_q["sample_mode"] == "native"].drop(columns=["sample_mode"]),
            on=["factor_name", "horizon"],
            how="left",
        )
        common_sum_df = common_sum_df.merge(
            top_q[top_q["sample_mode"] == "common"].drop(columns=["sample_mode"]),
            on=["factor_name", "horizon"],
            how="left",
        )

        benchmark_aligned_df = compute_benchmark_aligned_comparison(
            daily_q_df,
            label_out.labels_df,
            factor_names=factor_out.factor_names,
            horizons=label_out.horizons,
            n_groups=config.analysis.quantiles,
            benchmark_symbol=config.data.benchmark_symbol,
        )
        diagnostics = compute_consistent_diagnostics(
            panel,
            factor_out,
            label_out,
            masks,
            daily_ic_df,
            daily_q_df,
            min_cross_section_size=config.analysis.min_cross_section_size,
            diagnostics_min_cross_section_size=config.analysis.diagnostics_min_cross_section_size,
            n_groups=config.analysis.quantiles,
            zero_return_rank_eps=config.analysis.zero_return_rank_eps,
        )
        ana_sec = time.perf_counter() - t0

        # Verify spread aggregation identity: mean(Q_top - Q_bottom) == mean(Q_top) - mean(Q_bottom)
        identity_max_err = 0.0
        for smode in ("native", "common"):
            for fn in factor_out.factor_names:
                for h in label_out.horizons:
                    sub_s = summary_q_df[
                        (summary_q_df["sample_mode"] == smode)
                        & (summary_q_df["factor_name"] == fn)
                        & (summary_q_df["horizon"] == int(h))
                    ]
                    if sub_s.empty:
                        continue
                    r_bot = sub_s[sub_s["quantile_group"] == 1].iloc[0]
                    r_top = sub_s[sub_s["quantile_group"] == config.analysis.quantiles].iloc[0]
                    if pd.notna(r_top["mean_forward_return"]) and pd.notna(
                        r_bot["mean_forward_return"]
                    ):
                        diff_m = float(r_top["mean_forward_return"]) - float(
                            r_bot["mean_forward_return"]
                        )
                        sp_m = float(r_top["mean_top_minus_bottom_spread"])
                        identity_max_err = max(identity_max_err, abs(diff_m - sp_m))

        # 5. Automated reconciliation against EXP001 and EXP001B
        t0 = time.perf_counter()
        comp_payload: dict[str, Any] = {
            "spread_identity_max_abs_error": identity_max_err,
            "spread_identity_exact": identity_max_err < 1e-14,
            "reconciled_at": executed_at.isoformat(timespec="seconds"),
            "vs_exp001": _reconcile_against_reference(
                factor_out.result.factors_df,
                label_out.labels_df,
                native_sum_df,
                summary_q_df,
                Path(config.output.exp001_reference_dir),
                "EXP001",
            ),
            "vs_exp001b": _reconcile_against_reference(
                factor_out.result.factors_df,
                label_out.labels_df,
                native_sum_df,
                summary_q_df,
                Path(config.output.exp001b_reference_dir),
                "EXP001B",
            ),
        }
        rec_sec = time.perf_counter() - t0

        out_dir = Path(config.output.base_dir) / run_id
        rss_mb = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 4)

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
            "dependencies": _collect_deps(),
            "telemetry": {
                "duckdb_connections_created": loader.telemetry.duckdb_connections_created,
                "sql_queries_executed": loader.telemetry.sql_queries_executed,
                "parquet_reads": loader.telemetry.parquet_reads,
                "factor_pit_fallback_dates": factor_out.pit_fallback_dates,
                "label_vectorized_valid": label_out.vectorized_valid_count,
                "label_vectorized_excluded": label_out.vectorized_excluded_count,
                "label_scalar_fallback": label_out.scalar_fallback_count,
            },
            "diagnostics": diagnostics.diagnostics_dict,
            "spread_identity_max_abs_error": identity_max_err,
        }

        io_sec = 0.0
        rep_sec = 0.0
        if write_outputs:
            t0 = time.perf_counter()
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
            native_sum_df.to_csv(out_dir / "native_summary.csv", index=False)
            common_sum_df.to_csv(out_dir / "common_summary.csv", index=False)
            benchmark_aligned_df.to_csv(out_dir / "benchmark_aligned.csv", index=False)
            diagnostics.exclusions_df.to_csv(out_dir / "exclusions.csv", index=False)
            (out_dir / "comparison.json").write_text(
                json.dumps(comp_payload, indent=2, ensure_ascii=False, sort_keys=True),
                encoding="utf-8",
            )
            io_sec = time.perf_counter() - t0

            if generate_report:
                t0 = time.perf_counter()
                overview_df = _build_dataset_overview_from_panel(
                    panel.security_master_df, panel.daily_prices_df, panel.total_return_prices_df
                )
                metadata["runtime_seconds"] = round(time.perf_counter() - wall0, 4)
                metadata["peak_memory_mb"] = rss_mb
                generate_exp001c_html_report(
                    out_dir / "report.html",
                    metadata=metadata,
                    dataset_overview_df=overview_df,
                    factors_df=factor_out.result.factors_df,
                    daily_ic_df=daily_ic_df,
                    native_summary_df=native_sum_df,
                    common_summary_df=common_sum_df,
                    daily_quantile_df=daily_q_df,
                    quantile_summary_df=summary_q_df,
                    benchmark_aligned_df=benchmark_aligned_df,
                    diagnostics=diagnostics,
                    factor_names=factor_out.factor_names,
                    horizons=label_out.horizons,
                    calendar_dates=panel.all_trading_days,
                    min_cross_section_size=config.analysis.min_cross_section_size,
                    diagnostics_min_cross_section_size=(
                        config.analysis.diagnostics_min_cross_section_size
                    ),
                    n_groups=config.analysis.quantiles,
                    rolling_ic_window=config.analysis.rolling_ic_window,
                    rolling_ic_min_periods=config.analysis.rolling_ic_min_periods,
                )
                rep_sec = time.perf_counter() - t0

        total_wall = time.perf_counter() - wall0
        total_cpu = time.process_time() - cpu0
        metadata["runtime_seconds"] = round(total_wall, 6)
        metadata["cpu_seconds"] = round(total_cpu, 6)
        metadata["peak_memory_mb"] = rss_mb
        metadata["max_rss_mb"] = rss_mb
        metadata["stage_runtime_seconds"] = {
            "batch_pit_load": round(load_sec, 6),
            "factors_vectorized": round(fac_sec, 6),
            "labels_hybrid_vectorized": round(lbl_sec, 6),
            "methodology_analysis": round(ana_sec, 6),
            "reconciliation": round(rec_sec, 6),
            "artifact_io": round(io_sec, 6),
            "report_html": round(rep_sec, 6),
            "total_end_to_end": round(total_wall, 6),
        }

        if write_outputs:
            (out_dir / "metadata.json").write_text(
                json.dumps(metadata, indent=2, ensure_ascii=False, sort_keys=True),
                encoding="utf-8",
            )

        return Exp001CRunResult(
            output_dir=out_dir,
            metadata=metadata,
            native_summary_df=native_sum_df,
            common_summary_df=common_sum_df,
            quantile_summary_df=summary_q_df,
            benchmark_aligned_df=benchmark_aligned_df,
            comparison_payload=comp_payload,
        )
    finally:
        if owns_loader:
            loader.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="EXP001C — Corrected Research Methodology & Consolidated Momentum Baseline"
    )
    parser.add_argument(
        "--config",
        type=str,
        default="experiments/exp001c_research/config.yaml",
    )
    parser.add_argument("--run-id", type=str, default=None)
    parser.add_argument("--reps", type=int, default=1, help="Number of measured repetitions.")
    parser.add_argument("--no-report", action="store_true")
    args = parser.parse_args(argv)

    cfg = load_exp001c_config(args.config)
    walls: list[float] = []
    last_res: Exp001CRunResult | None = None
    for rep in range(max(1, args.reps)):
        res = run_exp001c(
            cfg,
            run_id_override=args.run_id,
            generate_report=not args.no_report,
            use_cache=False,
            write_outputs=(rep == max(1, args.reps) - 1),
        )
        walls.append(float(res.metadata["runtime_seconds"]))
        last_res = res

    assert last_res is not None
    if len(walls) >= 2:
        med = statistics.median(walls)
        print(
            f"EXP001C ({len(walls)} reps): min={min(walls):.3f}s median={med:.3f}s "
            f"max={max(walls):.3f}s peak_rss={last_res.metadata['peak_memory_mb']:.2f}MB"
        )
        last_res.metadata["benchmark_repetitions"] = {
            "reps": len(walls),
            "walls_seconds": [round(w, 6) for w in walls],
            "min_wall_seconds": round(min(walls), 6),
            "median_wall_seconds": round(med, 6),
            "max_wall_seconds": round(max(walls), 6),
        }
        (last_res.output_dir / "metadata.json").write_text(
            json.dumps(last_res.metadata, indent=2, ensure_ascii=False, sort_keys=True),
            encoding="utf-8",
        )
    else:
        print(
            f"EXP001C completed in {last_res.metadata['runtime_seconds']:.3f}s -> "
            f"{last_res.output_dir}"
        )

    print("=== NATIVE SUMMARY ===")
    print(last_res.native_summary_df.to_string(index=False))
    print("=== COMMON SUMMARY ===")
    print(last_res.common_summary_df.to_string(index=False))
    print("=== BENCHMARK ALIGNED (NATIVE) ===")
    print(
        last_res.benchmark_aligned_df[
            last_res.benchmark_aligned_df["sample_mode"] == "native"
        ].to_string(index=False)
    )
    print("=== COMPARISON ===")
    print(json.dumps(last_res.comparison_payload, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
