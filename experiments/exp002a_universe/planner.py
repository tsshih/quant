"""Two-stage historical acquisition planner, resource estimator, and TRI segment analysis."""

from __future__ import annotations

from datetime import date
from typing import Any

# Conservative historical trading-session counts for Taiwan (TWSE official calendar avg ~243/yr)
EST_WARMUP_TRADING_SESSIONS_2017_2018 = 492
EST_RESEARCH_TRADING_SESSIONS_2019_2025 = 1700
EST_TOTAL_TRADING_SESSIONS_2017_2025 = (
    EST_WARMUP_TRADING_SESSIONS_2017_2018 + EST_RESEARCH_TRADING_SESSIONS_2019_2025
)
EST_CALENDAR_MONTHS_2017_2025 = 108  # 9 years * 12 months
EST_YEARS_2017_2025 = 9


def _format_size_entry(
    num_bytes: int,
    *,
    classification: str,
    kind: str,
    layer: str,
) -> dict[str, Any]:
    b = int(num_bytes)
    return {
        "bytes": b,
        "mb_decimal": round(b / 1_000_000.0, 2),
        "mib_binary": round(b / (1024.0 * 1024.0), 2),
        "gb_decimal": round(b / 1_000_000_000.0, 4),
        "gib_binary": round(b / (1024.0 * 1024.0 * 1024.0), 4),
        "classification": classification,
        "kind": kind,
        "layer": layer,
    }


def build_acquisition_plan_and_estimate(
    *,
    pilot_measurements: dict[str, Any] | None = None,
    universe_size: int = 200,
    estimated_constituent_union_low: int = 340,
    estimated_constituent_union_high: int = 480,
    actual_constituent_union_size: int | None = None,
    strict_union_size: int | None = None,
    alternative_union_size: int | None = None,
    actual_stage_a_summary: dict[str, Any] | None = None,
    actual_union_stage_a_rows: int | None = None,
    actual_union_symbol_count_with_benchmark: int | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Generate ``acquisition_plan.json`` and ``resource_estimate.json``.

    Strictly separates measured values (``measured_live_network`` or
    ``reconstructed_from_raw_manifest``) from ``fallback_defaults`` and extrapolated
    estimates (EXP002A-AUD-004 / EXP002A-AUD-006).
    """
    pm = pilot_measurements or {}
    sa = actual_stage_a_summary or {}

    if sa and sa.get("measurement_source"):
        measurement_source = str(sa["measurement_source"])
    elif pm.get("measurement_source"):
        measurement_source = str(pm["measurement_source"])
    elif pm and int(pm.get("requests_executed") or 0) > 0:
        measurement_source = "measured_live_network"
    elif pm:
        measurement_source = "reconstructed_from_raw_manifest"
    else:
        measurement_source = "fallback_defaults"

    # Use actual measured metrics when present; fallback defaults clearly tagged
    def _pick(key: str, default: float) -> float:
        for src in (sa, pm):
            val = src.get(key)
            if val is not None:
                try:
                    fval = float(val)
                    if fval > 0.0:
                        return fval
                except (TypeError, ValueError):
                    pass
        return default

    twse_raw_bytes = _pick("twse_daily_mean_raw_bytes", 224_584.0)
    tpex_raw_bytes = _pick("tpex_daily_mean_raw_bytes", 1_776_091.0)
    has_actual_stage_a = bool(sa and sa.get("total_sessions"))
    hist_scale_factor = 1.0 if has_actual_stage_a else 0.78

    twse_gz_ratio = _pick(
        "twse_gzip_compression_ratio",
        _pick("raw_gzip_compression_ratio", 0.16),
    )
    tpex_gz_ratio = _pick(
        "tpex_gzip_compression_ratio",
        _pick("raw_gzip_compression_ratio", 0.14),
    )
    processed_bytes_per_row = _pick("processed_parquet_bytes_per_row", 48.0)

    twse_latency_s = _pick("twse_daily_mean_latency_s", 0.25)
    tpex_latency_s = _pick("tpex_daily_mean_latency_s", 0.95)
    throttle_s = float(
        sa.get("request_interval_seconds") or pm.get("request_interval_seconds") or 0.55
    )

    n_sessions = int(sa.get("total_sessions") or EST_TOTAL_TRADING_SESSIONS_2017_2025)
    n_warmup = int(sa.get("warmup_sessions") or EST_WARMUP_TRADING_SESSIONS_2017_2018)
    n_research = int(sa.get("research_sessions") or EST_RESEARCH_TRADING_SESSIONS_2019_2025)
    avg_non_warrant_rows_per_day = int(
        _pick("mean_non_warrant_rows_per_day", _pick("pilot_mean_non_warrant_rows_per_day", 2160.0))
    )

    if actual_constituent_union_size is not None and actual_constituent_union_size > 0:
        union_mid = int(actual_constituent_union_size)
        union_low = int(strict_union_size or union_mid)
        union_high = int(alternative_union_size or union_mid)
        if union_low > union_high:
            union_low, union_high = union_high, union_low
        union_source = "actual_84_month_historical_universe"
    else:
        union_low = estimated_constituent_union_low
        union_high = estimated_constituent_union_high
        union_mid = int((union_low + union_high) // 2)
        union_source = "pilot_extrapolated_estimate"

    # Stage A request counts
    stage_a_calendar_reqs = int(sa.get("calendar_requests") or EST_CALENDAR_MONTHS_2017_2025)
    stage_a_twse_daily_reqs = n_sessions
    stage_a_tpex_daily_reqs = n_sessions
    stage_a_master_reqs = int(sa.get("security_master_requests") or 5)
    stage_a_total_reqs = (
        stage_a_calendar_reqs
        + stage_a_twse_daily_reqs
        + stage_a_tpex_daily_reqs
        + stage_a_master_reqs
    )

    # Stage B request counts (ZERO redundant OHLC downloads because Stage A already has full OHLCV!)
    stage_b_twse_exright_reqs = EST_YEARS_2017_2025  # TWT49U 1/yr
    stage_b_twse_capred_reqs = EST_YEARS_2017_2025  # TWTAUU 1/yr
    stage_b_twse_par_reqs = 1  # TWTB8U 2017-2025
    stage_b_tpex_exright_reqs = EST_YEARS_2017_2025  # exDailyQ_result.php 1/yr
    stage_b_finmind_split_reqs = 1  # TaiwanStockSplitPrice market-wide
    stage_b_finmind_div_reqs = union_mid + 1  # union + 0050 benchmark
    stage_b_finmind_capred_reqs = union_mid  # TaiwanStockCapitalReductionReferencePrice per symbol
    stage_b_official_bulk_reqs = (
        stage_b_twse_exright_reqs
        + stage_b_twse_capred_reqs
        + stage_b_twse_par_reqs
        + stage_b_tpex_exright_reqs
    )
    stage_b_finmind_reqs = (
        stage_b_finmind_split_reqs + stage_b_finmind_div_reqs + stage_b_finmind_capred_reqs
    )
    stage_b_total_reqs = stage_b_official_bulk_reqs + stage_b_finmind_reqs

    # Storage estimates (strictly separating measured vs estimated, raw/processed/derived,
    # network transfer vs disk usage, decimal MB/GB vs binary MiB/GiB)
    if has_actual_stage_a and sa.get("raw_uncompressed_bytes"):
        measured_raw_uncomp_bytes = int(sa["raw_uncompressed_bytes"])
        measured_raw_gzip_bytes = int(sa.get("raw_disk_bytes") or 0)
        est_stage_b_raw_uncomp_bytes = 20_000_000
        est_stage_b_raw_gzip_bytes = 4_000_000
        raw_uncompressed_bytes = measured_raw_uncomp_bytes + est_stage_b_raw_uncomp_bytes
        raw_gzip_bytes = measured_raw_gzip_bytes + est_stage_b_raw_gzip_bytes
        processed_daily_bytes = int(sa.get("processed_daily_parquet_bytes") or 0)
        expected_all_market_rows = int(
            sa.get("daily_price_rows") or (n_sessions * avg_non_warrant_rows_per_day)
        )
        stage_a_storage_class = "measured"
    else:
        measured_raw_uncomp_bytes = int(
            n_sessions * (twse_raw_bytes + tpex_raw_bytes) * hist_scale_factor
        )
        measured_raw_gzip_bytes = int(
            n_sessions
            * (twse_raw_bytes * twse_gz_ratio + tpex_raw_bytes * tpex_gz_ratio)
            * hist_scale_factor
        )
        est_stage_b_raw_uncomp_bytes = 40_000_000
        est_stage_b_raw_gzip_bytes = 8_000_000
        raw_uncompressed_bytes = measured_raw_uncomp_bytes + est_stage_b_raw_uncomp_bytes
        raw_gzip_bytes = measured_raw_gzip_bytes + est_stage_b_raw_gzip_bytes
        expected_all_market_rows = n_sessions * avg_non_warrant_rows_per_day
        processed_daily_bytes = int(expected_all_market_rows * processed_bytes_per_row)
        stage_a_storage_class = "estimated"

    if actual_union_stage_a_rows is not None and actual_union_stage_a_rows >= 0:
        expected_union_tri_rows = int(actual_union_stage_a_rows)
        union_rows_source = "measured_stage_a_union_daily_prices"
    else:
        expected_union_tri_rows = int(union_mid * n_sessions * 0.82)
        union_rows_source = "estimated_fallback_82pct_coverage"

    union_with_bm_count = (
        int(actual_union_symbol_count_with_benchmark)
        if actual_union_symbol_count_with_benchmark is not None
        else union_mid + 1
    )
    processed_tri_bytes = int(expected_union_tri_rows * 96)
    processed_ca_bytes = 25_000_000
    processed_total_bytes = processed_daily_bytes + processed_tri_bytes + processed_ca_bytes
    est_total_network_bytes = int(measured_raw_uncomp_bytes + est_stage_b_raw_uncomp_bytes)
    storage_and_transfer_breakdown = {
        "unit_definitions": {
            "decimal_MB": "1,000,000 bytes (SI)",
            "binary_MiB": "1,048,576 bytes (1024^2, IEC)",
            "decimal_GB": "1,000,000,000 bytes (SI)",
            "binary_GiB": "1,073,741,824 bytes (1024^3, IEC)",
        },
        "stage_a_raw_uncompressed_payload": _format_size_entry(
            measured_raw_uncomp_bytes,
            classification=stage_a_storage_class,
            kind="network_transfer_payload_uncompressed",
            layer="raw",
        ),
        "stage_a_raw_gzip_disk": _format_size_entry(
            measured_raw_gzip_bytes,
            classification=stage_a_storage_class,
            kind="disk_usage",
            layer="raw",
        ),
        "stage_a_processed_daily_parquet_disk": _format_size_entry(
            processed_daily_bytes,
            classification=stage_a_storage_class,
            kind="disk_usage",
            layer="processed",
        ),
        "stage_b_raw_uncompressed_payload_est": _format_size_entry(
            est_stage_b_raw_uncomp_bytes,
            classification="estimated",
            kind="network_transfer_payload_uncompressed",
            layer="raw",
        ),
        "stage_b_raw_gzip_disk_est": _format_size_entry(
            est_stage_b_raw_gzip_bytes,
            classification="estimated",
            kind="disk_usage",
            layer="raw",
        ),
        "stage_b_derived_tri_parquet_disk_est": _format_size_entry(
            processed_tri_bytes,
            classification="estimated",
            kind="disk_usage",
            layer="derived",
        ),
        "stage_b_processed_corporate_actions_parquet_disk_est": _format_size_entry(
            processed_ca_bytes,
            classification="estimated",
            kind="disk_usage",
            layer="processed",
        ),
        "total_uncompressed_payload_a_plus_b_est": _format_size_entry(
            est_total_network_bytes,
            classification="estimated_composite",
            kind="network_transfer_payload_uncompressed",
            layer="raw",
        ),
        "total_recommended_disk_with_gzip_raw": _format_size_entry(
            raw_gzip_bytes + processed_total_bytes,
            classification="estimated_composite",
            kind="disk_usage",
            layer="raw+processed+derived",
        ),
    }

    # Duration estimates (Stage B FinMind rate-limited by req/hr)
    if has_actual_stage_a and sa.get("stage_a_wall_seconds"):
        stage_a_seconds = float(sa["stage_a_wall_seconds"])
    else:
        stage_a_seconds = (
            stage_a_calendar_reqs * (0.20 + throttle_s)
            + stage_a_twse_daily_reqs * (twse_latency_s + throttle_s)
            + stage_a_tpex_daily_reqs * (tpex_latency_s + throttle_s)
            + 10.0
        )
    stage_b_free_anon_seconds = (
        stage_b_official_bulk_reqs * 1.5 + (stage_b_finmind_reqs / 300.0) * 3600.0
    )
    stage_b_free_auth_seconds = (
        stage_b_official_bulk_reqs * 1.5 + (stage_b_finmind_reqs / 600.0) * 3600.0
    )

    acquisition_plan: dict[str, Any] = {
        "schema_version": "exp002a_plan_v2",
        "generated_on": date.today().isoformat(),
        "union_source": union_source,
        "research_periods": {
            "warmup": {
                "start": "2017-01-01",
                "end": "2018-12-31",
                "purpose": "252-session listing age verification & 120-session momentum warm-up",
                "trading_sessions": n_warmup,
            },
            "primary_research": {
                "start": "2019-01-01",
                "end": "2025-12-31",
                "purpose": "Primary multi-year dynamic 200-stock momentum research (84 months)",
                "trading_sessions": n_research,
            },
            "out_of_sample_reserved": {
                "start": "2026-01-01",
                "end": None,
                "policy": "RESERVED_OOS_DO_NOT_USE_FOR_PARAMETER_SELECTION",
            },
        },
        "two_stage_pipeline": {
            "stage_a_market_wide_tape": {
                "description": (
                    "Official all-market daily quotes, trading calendar, and security masters "
                    "to reconstruct survivorship-free monthly historical universes."
                ),
                "status": "COMPLETED" if has_actual_stage_a else "PLANNED",
                "datasets": [
                    {
                        "name": "trading_calendar",
                        "provider": "TWSE FMTQIK",
                        "granularity": "1 req/month",
                        "requests": stage_a_calendar_reqs,
                        "auth_required": False,
                    },
                    {
                        "name": "twse_all_market_daily_quotes",
                        "provider": "TWSE MI_INDEX (type=ALLBUT0999)",
                        "granularity": (
                            "1 req/trading_day (complete OHLCV + TWD turnover + bid/ask)"
                        ),
                        "requests": stage_a_twse_daily_reqs,
                        "auth_required": False,
                    },
                    {
                        "name": "tpex_all_market_daily_quotes",
                        "provider": "TPEx dailyQuotes",
                        "granularity": (
                            "1 req/trading_day (complete OHLCV + exact shares/TWD + bid/ask)"
                        ),
                        "requests": stage_a_tpex_daily_reqs,
                        "auth_required": False,
                    },
                    {
                        "name": "security_master_snapshots",
                        "provider": (
                            "TWSE t187ap03_L + t187ap47_L + suspendListing + "
                            "TPEx mopsfin_t187ap03_O + FinMind TaiwanStockInfo"
                        ),
                        "granularity": "5 bulk JSON snapshots",
                        "requests": stage_a_master_reqs,
                        "auth_required": False,
                    },
                ],
                "total_requests": stage_a_total_reqs,
                "eliminates_redundant_stage_b_ohlc": True,
            },
            "stage_b_constituent_union_actions": {
                "description": (
                    "Actual union of monthly selected constituents across 2019-2025 "
                    "(never fed back into monthly selection!) plus benchmark 0050 for "
                    "corporate action ingestion covering warm-up + active + exit windows."
                ),
                "status": "PLANNED_NOT_EXECUTED",
                "union_source": union_source,
                "unique_constituents_count": union_mid,
                "strict_union_count": strict_union_size,
                "alternative_union_count": alternative_union_size,
                "datasets": [
                    {
                        "name": "twse_exright_history",
                        "provider": "TWSE TWT49U",
                        "granularity": "1 req/year (all TWSE)",
                        "estimated_requests": stage_b_twse_exright_reqs,
                        "auth_required": False,
                    },
                    {
                        "name": "twse_capital_reduction_history",
                        "provider": "TWSE TWTAUU",
                        "granularity": "1 req/year (all TWSE)",
                        "estimated_requests": stage_b_twse_capred_reqs,
                        "auth_required": False,
                    },
                    {
                        "name": "twse_par_value_changes",
                        "provider": "TWSE TWTB8U",
                        "granularity": "1 req for 2017-2025",
                        "estimated_requests": stage_b_twse_par_reqs,
                        "auth_required": False,
                    },
                    {
                        "name": "tpex_exright_history",
                        "provider": "TPEx exDailyQ_result.php",
                        "granularity": "1 req/year (all TPEx)",
                        "estimated_requests": stage_b_tpex_exright_reqs,
                        "auth_required": False,
                    },
                    {
                        "name": "finmind_splits_market_wide",
                        "provider": "FinMind TaiwanStockSplitPrice",
                        "granularity": "1 req for 2017-2025 (all market)",
                        "estimated_requests": stage_b_finmind_split_reqs,
                        "auth_required": False,
                    },
                    {
                        "name": "finmind_constituent_dividends_and_rights",
                        "provider": "FinMind TaiwanStockDividend",
                        "granularity": "1 req/symbol (union + 0050)",
                        "estimated_requests": stage_b_finmind_div_reqs,
                        "auth_required": False,
                        "rate_limit_note": "300 req/hr anon; 600 req/hr free account token",
                    },
                    {
                        "name": "finmind_constituent_capital_reductions",
                        "provider": "FinMind TaiwanStockCapitalReductionReferencePrice",
                        "granularity": "1 req/symbol (union)",
                        "estimated_requests": stage_b_finmind_capred_reqs,
                        "auth_required": False,
                        "rate_limit_note": "300 req/hr anon; 600 req/hr free account token",
                    },
                ],
                "total_requests": stage_b_total_reqs,
                "benchmark_symbol": "0050",
            },
        },
        "acquisition_options": [
            {
                "option": "A_FULLY_FREE_NO_AUTH",
                "summary": (
                    "Official TWSE/TPEx bulk corporate actions + anonymous FinMind (300 req/hr)"
                ),
                "cost_usd": 0,
                "stage_b_requests": stage_b_total_reqs,
                "estimated_stage_b_hours": round(stage_b_free_anon_seconds / 3600.0, 2),
                "total_requests_a_plus_b": stage_a_total_reqs + stage_b_total_reqs,
                "pros": [
                    "Zero cost",
                    "No credentials required",
                    "Survivorship-free daily exchange tapes already acquired in Stage A",
                ],
                "gaps": [
                    (
                        "FinMind anonymous 300 req/hr limit "
                        f"(~{stage_b_free_anon_seconds / 3600:.2f}h for Stage B)"
                    ),
                    "Capital reduction/rights issue terms require MOPS supplementary verification",
                ],
            },
            {
                "option": "B_AUTHENTICATED_FREE_API_RECOMMENDED",
                "summary": (
                    "Official TWSE/TPEx bulk corporate actions + free registered FinMind token "
                    "(600 req/hr)"
                ),
                "cost_usd": 0,
                "stage_b_requests": stage_b_total_reqs,
                "estimated_stage_b_hours": round(stage_b_free_auth_seconds / 3600.0, 2),
                "total_requests_a_plus_b": stage_a_total_reqs + stage_b_total_reqs,
                "pros": [
                    "Zero cost",
                    f"2x faster Stage B ingestion (~{stage_b_free_auth_seconds / 3600:.2f}h)",
                    "Preserves full official exchange daily tapes from Stage A",
                ],
                "gaps": [
                    "No historical FinMind revision audit log",
                    "No historical industry reclassification history",
                ],
            },
            {
                "option": "C_COMMERCIAL_PIT_VENDOR_EVALUATION_ONLY",
                "summary": "Commercial Taiwan equity PIT database (e.g., TEJ) — NOT subscribed",
                "cost_usd": "Commercial license (TBD; not subscribed)",
                "material_gaps_addressed": [
                    "Complete historical TPEx delisted IPO dates prior to 2017",
                    "Complete structured capital reduction / rights issue / merger terms",
                    "Historical industry classification effective-date series",
                    "Historical MOPS announcement & revision timestamps",
                ],
                "recommendation": (
                    "Defer unless EXP002 research confirms material coverage loss from "
                    "unsupported events or pre-2017 delisted gaps."
                ),
            },
        ],
    }

    resource_estimate: dict[str, Any] = {
        "schema_version": "exp002a_resource_estimate_v2",
        "measurement_source": measurement_source,
        "actual_measured_values": {
            "source": measurement_source,
            "stage_a_summary": sa if sa else None,
            "pilot_measurements": pm if pm else None,
        },
        # Backward-compatible key retained for existing tooling
        "actual_pilot_measurements": {
            "source": measurement_source,
            **pm,
        },
        "extrapolated_stage_b_and_horizon_estimates": {
            "horizon": "2017-01-01 to 2025-12-31 (2017-2018 warmup + 2019-2025 research)",
            "union_source": union_source,
            "trading_sessions": {
                "warmup_2017_2018": n_warmup,
                "research_2019_2025": n_research,
                "total_2017_2025": n_sessions,
            },
            "securities": {
                "all_market_daily_non_warrant": avg_non_warrant_rows_per_day,
                "monthly_universe_cap": universe_size,
                "historical_constituent_union_range": [union_low, union_high],
                "historical_constituent_union_count": union_mid,
                "strict_union_count": strict_union_size,
                "alternative_union_count": alternative_union_size,
                "benchmark_symbol": "0050",
            },
            "expected_observations": {
                "stage_a_all_market_daily_rows": expected_all_market_rows,
                "stage_b_union_total_return_rows": expected_union_tri_rows,
                "stage_b_union_total_return_rows_source": union_rows_source,
                "stage_b_union_symbol_count_with_benchmark": union_with_bm_count,
                "stage_b_union_avg_row_coverage_ratio": round(
                    expected_union_tri_rows / max(1, union_with_bm_count * n_sessions), 4
                ),
            },
            "storage_and_transfer_breakdown": storage_and_transfer_breakdown,
            "api_requests": {
                "stage_a_total": stage_a_total_reqs,
                "stage_b_official_bulk": stage_b_official_bulk_reqs,
                "stage_b_finmind_per_symbol": stage_b_finmind_reqs,
                "stage_b_total": stage_b_total_reqs,
                "grand_total": stage_a_total_reqs + stage_b_total_reqs,
            },
            "estimated_download_duration_minutes": {
                "stage_a_actual_or_est": round(stage_a_seconds / 60.0, 1),
                "stage_b_free_anonymous_finmind": round(stage_b_free_anon_seconds / 60.0, 1),
                "stage_b_free_token_finmind": round(stage_b_free_auth_seconds / 60.0, 1),
            },
            "storage_requirements_mb": {
                "note_unit": (
                    "Legacy keys below report binary MiB (1,048,576 bytes). "
                    "Use storage_and_transfer_breakdown for exact MB/MiB/GB/GiB "
                    "and measured vs estimated separation."
                ),
                "raw_uncompressed_total_mb": round(raw_uncompressed_bytes / (1024 * 1024), 1),
                "raw_gzip_archived_total_mb": round(raw_gzip_bytes / (1024 * 1024), 1),
                "processed_parquet_daily_mb": round(processed_daily_bytes / (1024 * 1024), 1),
                "processed_parquet_tri_and_ca_mb": round(
                    (processed_tri_bytes + processed_ca_bytes) / (1024 * 1024), 1
                ),
                "processed_parquet_total_mb": round(processed_total_bytes / (1024 * 1024), 1),
                "total_recommended_disk_with_gzip_raw_mb": round(
                    (raw_gzip_bytes + processed_total_bytes) / (1024 * 1024), 1
                ),
            },
            "rate_limit_constraints": {
                "twse_rwd": (
                    "Per-host post-response throttling >= 0.55s + bounded exponential backoff"
                ),
                "tpex_www": (
                    "Per-host post-response throttling >= 0.55s (~1.0-1.4s natural latency)"
                ),
                "finmind_free_anon": (
                    "300 requests/hour per IP (data_id required for dividends/capred)"
                ),
                "finmind_free_token": "600 requests/hour per free registered account",
            },
        },
        # Backward-compatible alias
        "extrapolated_2017_2025_estimates": {
            "horizon": "2017-01-01 to 2025-12-31 (2017-2018 warmup + 2019-2025 research)",
            "estimated_trading_sessions": {
                "warmup_2017_2018": n_warmup,
                "research_2019_2025": n_research,
                "total_2017_2025": n_sessions,
            },
            "expected_securities": {
                "all_market_daily_non_warrant": avg_non_warrant_rows_per_day,
                "monthly_universe_cap": universe_size,
                "historical_constituent_union_range": [union_low, union_high],
                "historical_constituent_union_midpoint": union_mid,
            },
            "api_requests": {
                "stage_a_total": stage_a_total_reqs,
                "stage_b_official_bulk": stage_b_official_bulk_reqs,
                "stage_b_finmind_per_symbol": stage_b_finmind_reqs,
                "grand_total": stage_a_total_reqs + stage_b_total_reqs,
            },
            "estimated_download_duration_minutes": {
                "stage_a_official_throttled": round(stage_a_seconds / 60.0, 1),
                "stage_b_free_anonymous_finmind": round(stage_b_free_anon_seconds / 60.0, 1),
                "stage_b_free_token_finmind": round(stage_b_free_auth_seconds / 60.0, 1),
            },
            "storage_requirements_mb": {
                "raw_uncompressed_mb": round(raw_uncompressed_bytes / (1024 * 1024), 1),
                "raw_gzip_archived_mb": round(raw_gzip_bytes / (1024 * 1024), 1),
                "processed_parquet_daily_mb": round(processed_daily_bytes / (1024 * 1024), 1),
                "processed_parquet_tri_and_ca_mb": round(
                    (processed_tri_bytes + processed_ca_bytes) / (1024 * 1024), 1
                ),
                "processed_parquet_total_mb": round(processed_total_bytes / (1024 * 1024), 1),
                "total_recommended_disk_with_gzip_raw_mb": round(
                    (raw_gzip_bytes + processed_total_bytes) / (1024 * 1024), 1
                ),
            },
        },
    }

    return acquisition_plan, resource_estimate
