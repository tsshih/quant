"""Command-line interface for TWQuant Phase 1.2A real market data operations.

Provides:
- ``twquant download``: fetch official calendar, security master, and daily prices
- ``twquant update``: watermark-driven incremental updates
- ``twquant inventory``: dataset inventory, size, coverage, and validation status
- ``twquant validate-data``: comprehensive offline data quality & PIT validation
- ``twquant inspect``: point-in-time inspection strictly via PointInTimeDataLoader -> MarketDataView
"""

from __future__ import annotations

import os
from datetime import date, datetime
from pathlib import Path
from typing import Annotated

import pandas as pd
import typer

from twquant.data.calendar import TaiwanTradingCalendar
from twquant.data.loader import PointInTimeDataLoader
from twquant.data.providers import (
    FinMindProvider,
    HttpClient,
    OfficialSecurityMasterProvider,
    TPExProvider,
    TWSEProvider,
    UrllibHttpClient,
)
from twquant.data.schemas import DatasetName, StorageTier
from twquant.data.storage import ParquetDuckDBStorage
from twquant.data.sync import DataSyncPipeline
from twquant.data.validator import DataValidator, ValidationStatus
from twquant.domain import TAIPEI_TZ, ensure_taipei_datetime
from twquant.interfaces import DataProvider

app = typer.Typer(
    name="twquant",
    help="TWQuant V0.1 Taiwan equity market data & research CLI.",
    no_args_is_help=True,
)


def _format_bytes(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.2f} MB"


def _parse_symbols_csv(symbols: str | None) -> list[str] | None:
    if symbols is None:
        return None
    parsed = [part.strip() for part in symbols.split(",") if part.strip()]
    return parsed


def _load_calendar_from_storage(storage: ParquetDuckDBStorage) -> TaiwanTradingCalendar:
    if storage.list_versions(DatasetName.TRADING_CALENDAR.value, tier=StorageTier.PROCESSED):
        cal_df = storage.read(DatasetName.TRADING_CALENDAR.value, tier=StorageTier.PROCESSED)
        if not cal_df.empty:
            return TaiwanTradingCalendar.from_dataframe(cal_df)
    return TaiwanTradingCalendar()


def _build_price_provider(
    provider_name: str,
    *,
    token: str | None,
    throttle_sec: float | None,
    http_client: HttpClient | None = None,
) -> DataProvider:
    client = http_client if http_client is not None else UrllibHttpClient()
    key = provider_name.strip().lower()
    if key == "finmind":
        interval = 0.5 if throttle_sec is None else throttle_sec
        return FinMindProvider(
            token=token,
            http_client=client,
            min_request_interval_sec=interval,
        )
    if key == "twse":
        interval = 3.0 if throttle_sec is None else throttle_sec
        return TWSEProvider(http_client=client, min_request_interval_sec=interval)
    if key == "tpex":
        interval = 3.0 if throttle_sec is None else throttle_sec
        return TPExProvider(http_client=client, min_request_interval_sec=interval)
    raise typer.BadParameter(
        f"Unsupported provider {provider_name!r}; expected one of: finmind, twse, tpex"
    )


@app.command("download")
def download_cmd(
    symbols: Annotated[
        str,
        typer.Option(
            "--symbols", help="Comma-separated Taiwan stock/ETF symbols (e.g. 2330,0050)."
        ),
    ],
    start: Annotated[str, typer.Option("--start", help="Start date in YYYY-MM-DD format.")],
    end: Annotated[str | None, typer.Option("--end", help="End date in YYYY-MM-DD format.")] = None,
    provider: Annotated[
        str, typer.Option("--provider", help="Price provider: finmind|twse|tpex")
    ] = "finmind",
    data_path: Annotated[Path, typer.Option("--data-path", help="Local data root path.")] = Path(
        "./data"
    ),
    include_calendar: Annotated[
        bool,
        typer.Option(
            "--include-calendar/--no-include-calendar",
            help="Also download official TWSE FMTQIK trading calendar.",
        ),
    ] = True,
    include_security_master: Annotated[
        bool,
        typer.Option(
            "--include-security-master/--no-include-security-master",
            help="Also download official TWSE/TPEx security master metadata.",
        ),
    ] = True,
    include_actions: Annotated[
        bool,
        typer.Option(
            "--include-actions/--no-include-actions",
            help="Also download corporate actions (dividends, splits, capital reductions).",
        ),
    ] = False,
    include_valuations: Annotated[
        bool,
        typer.Option(
            "--include-valuations/--no-include-valuations",
            help="Also download daily PE, PB, and dividend yield valuations.",
        ),
    ] = False,
    build_total_return: Annotated[
        bool,
        typer.Option(
            "--build-total-return/--no-build-total-return",
            help="Build forward split-adjusted prices and Total Return Index after sync.",
        ),
    ] = False,
    batch_size: Annotated[
        int | None,
        typer.Option("--batch-size", help="Optional per-batch symbol checkpoint size."),
    ] = None,
    token_env: Annotated[
        str,
        typer.Option(
            "--token-env",
            help="Environment variable name for optional FinMind token (never persisted).",
        ),
    ] = "FINMIND_TOKEN",
    throttle: Annotated[
        float | None,
        typer.Option("--throttle", help="Minimum seconds between provider HTTP requests."),
    ] = None,
) -> None:
    """Download real market calendar, security master, and daily prices into raw & processed."""
    start_date = date.fromisoformat(start)
    end_date = date.fromisoformat(end) if end else datetime.now(tz=TAIPEI_TZ).date()
    sym_list = _parse_symbols_csv(symbols) or []
    token = os.environ.get(token_env) or None

    storage = ParquetDuckDBStorage(data_path)
    http_client = UrllibHttpClient()
    twse_official = TWSEProvider(
        http_client=http_client,
        min_request_interval_sec=0.5 if throttle is None else throttle,
    )
    tpex_official = TPExProvider(
        http_client=http_client,
        min_request_interval_sec=0.5 if throttle is None else throttle,
    )

    if include_calendar:
        cal_pipe = DataSyncPipeline(twse_official, storage, TaiwanTradingCalendar())
        cal_res = cal_pipe.sync_dataset(
            DatasetName.TRADING_CALENDAR,
            start_date=start_date,
            end_date=end_date,
            source_version="twse_fmtqik_v1",
        )
        typer.echo(
            f"[trading_calendar] source={cal_res.source} rows={cal_res.processed_rows} "
            f"written={cal_res.processed_written} version={cal_res.processed_version}"
        )

    calendar = _load_calendar_from_storage(storage)

    if include_security_master:
        sec_provider = OfficialSecurityMasterProvider(twse_official, tpex_official)
        sec_pipe = DataSyncPipeline(sec_provider, storage, calendar)
        sec_res = sec_pipe.sync_dataset(
            DatasetName.SECURITY_MASTER,
            start_date=start_date,
            end_date=end_date,
            symbols=sym_list,
            source_version="twse_tpex_openapi_v1",
        )
        typer.echo(
            f"[security_master] source={sec_res.source} rows={sec_res.processed_rows} "
            f"written={sec_res.processed_written} version={sec_res.processed_version}"
        )

    price_provider = _build_price_provider(
        provider,
        token=token,
        throttle_sec=throttle,
        http_client=http_client,
    )
    price_pipe = DataSyncPipeline(price_provider, storage, calendar)
    price_res = price_pipe.sync_dataset(
        DatasetName.DAILY_PRICES,
        start_date=start_date,
        end_date=end_date,
        symbols=sym_list,
        source_version=f"{price_provider.name}_v1",
        batch_size=batch_size,
    )
    typer.echo(
        f"[daily_prices] source={price_res.source} fetched={price_res.rows_fetched} "
        f"stored={price_res.processed_rows} written={price_res.processed_written} "
        f"version={price_res.processed_version}"
    )

    if include_actions:
        ca_res = price_pipe.sync_dataset(
            DatasetName.CORPORATE_ACTIONS,
            start_date=start_date,
            end_date=end_date,
            symbols=sym_list,
            source_version=f"{price_provider.name}_ca_v1",
        )
        typer.echo(
            f"[corporate_actions] source={ca_res.source} fetched={ca_res.rows_fetched} "
            f"stored={ca_res.processed_rows} written={ca_res.processed_written} "
            f"version={ca_res.processed_version}"
        )

    if include_valuations:
        val_res = price_pipe.sync_dataset(
            DatasetName.VALUATIONS,
            start_date=start_date,
            end_date=end_date,
            symbols=sym_list,
            source_version=f"{price_provider.name}_val_v1",
            batch_size=batch_size,
        )
        typer.echo(
            f"[valuations] source={val_res.source} fetched={val_res.rows_fetched} "
            f"stored={val_res.processed_rows} written={val_res.processed_written} "
            f"version={val_res.processed_version}"
        )

    if build_total_return:
        tr_res = price_pipe.build_total_return_prices(incremental=False, require_coverage=True)
        typer.echo(
            f"[total_return_prices] source={tr_res.source} rows={tr_res.processed_rows} "
            f"written={tr_res.processed_written} version={tr_res.processed_version}"
        )


@app.command("update")
def update_cmd(
    symbols: Annotated[
        str | None,
        typer.Option(
            "--symbols",
            help="Optional comma-separated symbols to update (defaults to watermarked symbols).",
        ),
    ] = None,
    end: Annotated[
        str | None,
        typer.Option(
            "--end",
            help="End date in YYYY-MM-DD format (defaults to latest watermark date or today).",
        ),
    ] = None,
    start: Annotated[
        str | None,
        typer.Option("--start", help="Fallback start date when no watermark exists."),
    ] = None,
    overlap_days: Annotated[
        int,
        typer.Option(
            "--overlap-days",
            help="Overlap window in calendar days to catch recent corrections.",
        ),
    ] = 2,
    provider: Annotated[
        str, typer.Option("--provider", help="Price provider: finmind|twse|tpex")
    ] = "finmind",
    data_path: Annotated[Path, typer.Option("--data-path", help="Local data root path.")] = Path(
        "./data"
    ),
    token_env: Annotated[
        str,
        typer.Option("--token-env", help="Environment variable name for optional FinMind token."),
    ] = "FINMIND_TOKEN",
    throttle: Annotated[
        float | None, typer.Option("--throttle", help="Request throttle seconds.")
    ] = None,
) -> None:
    """Incrementally update stored datasets using per-symbol watermarks."""
    storage = ParquetDuckDBStorage(data_path)
    watermarks = storage.read_watermarks(DatasetName.DAILY_PRICES.value, tier=StorageTier.PROCESSED)
    sym_list = _parse_symbols_csv(symbols)

    if end is not None:
        end_date = date.fromisoformat(end)
    else:
        wm_dates = [
            date.fromisoformat(str(entry["last_synced_date"]))
            for entry in watermarks.values()
            if entry.get("last_synced_date")
        ]
        end_date = max(wm_dates) if wm_dates else datetime.now(tz=TAIPEI_TZ).date()

    default_start = date.fromisoformat(start) if start else None
    token = os.environ.get(token_env) or None
    calendar = _load_calendar_from_storage(storage)

    price_provider = _build_price_provider(
        provider,
        token=token,
        throttle_sec=throttle,
    )
    pipe = DataSyncPipeline(price_provider, storage, calendar)
    res = pipe.update_dataset(
        DatasetName.DAILY_PRICES,
        end_date=end_date,
        symbols=sym_list,
        default_start_date=default_start,
        overlap_days=overlap_days,
        source_version=f"{price_provider.name}_v1",
    )
    typer.echo(
        f"[update daily_prices] source={res.source} fetched={res.rows_fetched} "
        f"stored={res.processed_rows} raw_written={res.raw_written} "
        f"processed_written={res.processed_written} version={res.processed_version}"
    )


@app.command("inventory")
def inventory_cmd(
    data_path: Annotated[Path, typer.Option("--data-path", help="Local data root path.")] = Path(
        "./data"
    ),
) -> None:
    """Display inventory of locally stored datasets, sizes, coverage, and validation status."""
    storage = ParquetDuckDBStorage(data_path)
    datasets = storage.list_datasets(tier=StorageTier.PROCESSED)
    if not datasets:
        typer.echo(f"No processed datasets found in {data_path}")
        raise typer.Exit(code=0)

    calendar = _load_calendar_from_storage(storage)
    validator = DataValidator(calendar=calendar)
    report = validator.validate_storage(storage)
    cov_by_ds = {cov.dataset: cov for cov in report.coverage}

    header = (
        f"{'DATASET':<18} {'PROVIDER':<18} {'RAW':>6} {'PROC':>6} {'ELIG':>6} "
        f"{'EXCL':>5} {'QUAR':>5} {'ERR':>4} {'WARN':>4} {'DATE_RANGE':<23} "
        f"{'SIZE':>9} {'STATUS':<12} {'READY':<5}"
    )
    typer.echo(header)
    typer.echo("-" * len(header))

    for ds in datasets:
        rec = storage.get_version_record(ds, tier=StorageTier.PROCESSED)
        cov = cov_by_ds.get(ds)
        provider_name = str(rec.metadata.get("source") or "unknown")
        raw_str = str(cov.raw_row_count) if (cov and cov.raw_row_count is not None) else "N/A"
        proc_rows = cov.row_count if cov else rec.row_count
        elig_rows = cov.eligible_row_count if cov else proc_rows
        excl_rows = cov.excluded_row_count if cov else 0
        quar_rows = cov.quarantined_row_count if cov else 0
        err_cnt = cov.error_count if cov else 0
        warn_cnt = cov.warning_count if cov else 0
        if cov and cov.min_date and cov.max_date:
            date_range = f"{cov.min_date.isoformat()}..{cov.max_date.isoformat()}"
        else:
            date_range = "N/A"
        size_str = _format_bytes(storage.dataset_storage_bytes(ds))
        status_str = cov.status.value if cov else ValidationStatus.NOT_VERIFIED.value
        ready_str = "YES" if (cov and cov.research_ready) else "NO"

        typer.echo(
            f"{ds:<18} {provider_name:<18} {raw_str:>6} {proc_rows:>6} {elig_rows:>6} "
            f"{excl_rows:>5} {quar_rows:>5} {err_cnt:>4} {warn_cnt:>4} {date_range:<23} "
            f"{size_str:>9} {status_str:<12} {ready_str:<5}"
        )

    typer.echo(
        f"\nOverall status={report.status.value} research_ready={report.research_ready} "
        f"errors={report.error_count} warnings={report.warning_count}"
    )
    typer.echo(
        f"Readiness: raw_price={report.raw_price_ready} "
        f"adjusted_price={report.adjusted_price_ready} "
        f"total_return={report.total_return_ready} "
        f"valuation={report.valuation_ready}"
    )


@app.command("validate-data")
def validate_data_cmd(
    data_path: Annotated[Path, typer.Option("--data-path", help="Local data root path.")] = Path(
        "./data"
    ),
    start: Annotated[
        str | None, typer.Option("--start", help="Expected start date YYYY-MM-DD.")
    ] = None,
    end: Annotated[str | None, typer.Option("--end", help="Expected end date YYYY-MM-DD.")] = None,
) -> None:
    """Run offline validation on locally stored processed datasets."""
    storage = ParquetDuckDBStorage(data_path)
    datasets = storage.list_datasets(tier=StorageTier.PROCESSED)
    if not datasets:
        typer.echo(f"No processed datasets found in {data_path}")
        raise typer.Exit(code=1)

    calendar = _load_calendar_from_storage(storage)
    validator = DataValidator(calendar=calendar)
    report = validator.validate_storage(
        storage,
        expected_start_date=date.fromisoformat(start) if start else None,
        expected_end_date=date.fromisoformat(end) if end else None,
    )

    typer.echo(
        f"Validation passed={report.passed} status={report.status.value} "
        f"research_ready={report.research_ready} errors={report.error_count} "
        f"warnings={report.warning_count} datasets={len(report.coverage)}"
    )
    typer.echo(
        f"Readiness: raw_price={report.raw_price_ready} "
        f"adjusted_price={report.adjusted_price_ready} "
        f"total_return={report.total_return_ready} "
        f"valuation={report.valuation_ready}"
    )
    for cov in report.coverage:
        typer.echo(
            f"  [SUMMARY] {cov.dataset}: status={cov.status.value} ready={cov.research_ready} "
            f"raw={cov.raw_row_count} processed={cov.row_count} eligible={cov.eligible_row_count} "
            f"excluded={cov.excluded_row_count} quarantined={cov.quarantined_row_count} "
            f"errors={cov.error_count} warnings={cov.warning_count}"
        )
    for issue in report.issues:
        samples = f" samples={list(issue.sample_keys)}" if issue.sample_keys else ""
        typer.echo(
            f"  [{issue.severity.value}] {issue.dataset}.{issue.check} "
            f"(rows={issue.affected_rows}): {issue.message}{samples}"
        )
    if not report.passed:
        raise typer.Exit(code=1)


@app.command("inspect")
def inspect_cmd(
    symbol: Annotated[str, typer.Option("--symbol", help="Taiwan stock/ETF symbol (e.g. '2330').")],
    as_of: Annotated[
        str,
        typer.Option(
            "--as-of",
            help="Timezone-aware ISO timestamp (e.g. '2024-06-28T18:00:00+08:00').",
        ),
    ],
    lookback: Annotated[
        int, typer.Option("--lookback", help="Market trading sessions lookback.")
    ] = 20,
    data_path: Annotated[Path, typer.Option("--data-path", help="Local data root path.")] = Path(
        "./data"
    ),
) -> None:
    """Inspect point-in-time data strictly via PointInTimeDataLoader and MarketDataView."""
    parsed_as_of = ensure_taipei_datetime(datetime.fromisoformat(as_of), "as_of")
    storage = ParquetDuckDBStorage(data_path)
    calendar = _load_calendar_from_storage(storage)
    loader = PointInTimeDataLoader(storage=storage, calendar=calendar, is_synthetic=False)
    view = loader.view(parsed_as_of, lookback_days=lookback)

    sym_str = symbol.strip()
    sessions_count = view.prices["date"].nunique() if not view.prices.empty else 0
    typer.echo(f"symbol={sym_str}")
    typer.echo(f"as_of={view.as_of.isoformat()}")
    typer.echo(f"available_at={view.available_at.isoformat()}")
    typer.echo(f"market_sessions_in_view={sessions_count}")

    if view.security_master is not None and not view.security_master.empty:
        sm_sym = view.security_master[view.security_master["symbol"] == sym_str]
        if not sm_sym.empty:
            row = sm_sym.iloc[0]
            typer.echo(
                f"security_master: market={row.get('market')} type={row.get('security_type')} "
                f"industry={row.get('industry')} listing_date={row.get('listing_date')} "
                f"delisting_date={row.get('delisting_date')}"
            )
        else:
            typer.echo("security_master: <not active at as_of>")

    sym_prices = (
        view.prices[view.prices["symbol"] == sym_str].reset_index(drop=True)
        if not view.prices.empty
        else pd.DataFrame()
    )
    typer.echo(f"rows_for_symbol={len(sym_prices)}")
    if not sym_prices.empty:
        preferred_cols = (
            "date",
            "open",
            "high",
            "low",
            "close",
            "volume",
            "turnover",
            "trading_status",
        )
        cols = [c for c in preferred_cols if c in sym_prices.columns]
        typer.echo(sym_prices[cols].to_string(index=False))


def _resolve_default_as_of(as_of: str | None, end: str | None = None) -> datetime:
    if as_of is not None:
        return ensure_taipei_datetime(datetime.fromisoformat(as_of), "as_of")
    if end is not None:
        d = date.fromisoformat(end)
        return datetime(d.year, d.month, d.day, 23, 59, 59, tzinfo=TAIPEI_TZ)
    return datetime.now(tz=TAIPEI_TZ)


@app.command("build-total-return")
def build_total_return_cmd(
    data_path: Annotated[Path, typer.Option("--data-path", help="Local data root path.")] = Path(
        "./data"
    ),
    base_index: Annotated[
        float, typer.Option("--base-index", help="Starting value for forward Total Return Index.")
    ] = 100.0,
    full_rebuild: Annotated[
        bool,
        typer.Option(
            "--full-rebuild/--incremental",
            help="Recompute from scratch instead of incremental continuation.",
        ),
    ] = False,
) -> None:
    """Build or incrementally update forward split-adjusted prices and Total Return Index."""
    storage = ParquetDuckDBStorage(data_path)
    calendar = _load_calendar_from_storage(storage)
    pipe = DataSyncPipeline(FinMindProvider(), storage, calendar)
    res = pipe.build_total_return_prices(
        base_index=base_index, incremental=not full_rebuild, require_coverage=True
    )
    typer.echo(
        f"[total_return_prices] source={res.source} rows={res.processed_rows} "
        f"written={res.processed_written} version={res.processed_version}"
    )


@app.command("inspect-actions")
def inspect_actions_cmd(
    symbol: Annotated[str, typer.Option("--symbol", help="Taiwan stock/ETF symbol (e.g. '2330').")],
    as_of: Annotated[
        str | None,
        typer.Option("--as-of", help="Optional timezone-aware ISO timestamp cutoff."),
    ] = None,
    data_path: Annotated[Path, typer.Option("--data-path", help="Local data root path.")] = Path(
        "./data"
    ),
) -> None:
    """Inspect point-in-time corporate actions via PointInTimeDataLoader and MarketDataView."""
    cutoff = _resolve_default_as_of(as_of)
    storage = ParquetDuckDBStorage(data_path)
    calendar = _load_calendar_from_storage(storage)
    loader = PointInTimeDataLoader(storage=storage, calendar=calendar, is_synthetic=False)
    view = loader.view(cutoff)

    sym_str = symbol.strip()
    actions = [a for a in view.corporate_actions if a.symbol == sym_str]
    typer.echo(f"symbol={sym_str}")
    typer.echo(f"as_of={view.as_of.isoformat()}")
    typer.echo(f"actions_count={len(actions)}")
    if not actions:
        return
    rows = [
        {
            "event_id": a.event_id,
            "ex_date": a.ex_date,
            "effective_date": a.effective_date,
            "event_type": a.action_type.value,
            "cash_per_old_share": a.cash_per_old_share,
            "shares_after_per_old_share": a.shares_after_per_old_share,
            "payment_date": a.payment_date,
            "announcement_at": a.announcement_at.isoformat() if a.announcement_at else None,
            "available_at": a.available_at.isoformat(),
            "source": a.source,
            "revision": a.revision,
            "validation_status": a.validation_status,
        }
        for a in actions
    ]
    typer.echo(pd.DataFrame(rows).to_string(index=False))


@app.command("inspect-prices")
def inspect_prices_cmd(
    symbol: Annotated[str, typer.Option("--symbol", help="Taiwan stock/ETF symbol (e.g. '0050').")],
    start: Annotated[
        str | None, typer.Option("--start", help="Optional display start date YYYY-MM-DD.")
    ] = None,
    end: Annotated[
        str | None, typer.Option("--end", help="Optional display end date YYYY-MM-DD.")
    ] = None,
    as_of: Annotated[
        str | None,
        typer.Option("--as-of", help="Optional timezone-aware ISO timestamp cutoff."),
    ] = None,
    data_path: Annotated[Path, typer.Option("--data-path", help="Local data root path.")] = Path(
        "./data"
    ),
) -> None:
    """Inspect raw close, split-adjusted price, and forward Total Return Index via PIT loader."""
    cutoff = _resolve_default_as_of(as_of, end=end)
    storage = ParquetDuckDBStorage(data_path)
    calendar = _load_calendar_from_storage(storage)
    loader = PointInTimeDataLoader(storage=storage, calendar=calendar, is_synthetic=False)
    view = loader.view(cutoff)

    sym_str = symbol.strip()
    typer.echo(f"symbol={sym_str}")
    typer.echo(f"as_of={view.as_of.isoformat()}")
    if view.total_return_prices is None or view.total_return_prices.empty:
        typer.echo("total_return_prices: <unavailable; run 'twquant build-total-return'>")
        return

    df = view.total_return_prices[view.total_return_prices["symbol"] == sym_str].copy()
    if start is not None:
        s_d = date.fromisoformat(start)
        df = df[df["date"] >= s_d]
    if end is not None:
        e_d = date.fromisoformat(end)
        df = df[df["date"] <= e_d]
    df = df.sort_values("date").reset_index(drop=True)
    typer.echo(f"rows_for_symbol={len(df)}")
    if df.empty:
        return
    preferred_cols = (
        "date",
        "raw_close",
        "share_adj_factor",
        "cash_distribution",
        "adj_close",
        "daily_total_return",
        "total_return_index",
        "adjustment_status",
    )
    cols = [c for c in preferred_cols if c in df.columns]
    typer.echo(df[cols].to_string(index=False))


@app.command("inspect-valuations")
def inspect_valuations_cmd(
    symbol: Annotated[str, typer.Option("--symbol", help="Taiwan stock/ETF symbol (e.g. '2330').")],
    start: Annotated[
        str | None, typer.Option("--start", help="Optional display start date YYYY-MM-DD.")
    ] = None,
    end: Annotated[
        str | None, typer.Option("--end", help="Optional display end date YYYY-MM-DD.")
    ] = None,
    as_of: Annotated[
        str | None,
        typer.Option("--as-of", help="Optional timezone-aware ISO timestamp cutoff."),
    ] = None,
    data_path: Annotated[Path, typer.Option("--data-path", help="Local data root path.")] = Path(
        "./data"
    ),
) -> None:
    """Inspect point-in-time daily PE, PB, and dividend yield via PIT loader."""
    cutoff = _resolve_default_as_of(as_of, end=end)
    storage = ParquetDuckDBStorage(data_path)
    calendar = _load_calendar_from_storage(storage)
    loader = PointInTimeDataLoader(storage=storage, calendar=calendar, is_synthetic=False)
    view = loader.view(cutoff)

    sym_str = symbol.strip()
    typer.echo(f"symbol={sym_str}")
    typer.echo(f"as_of={view.as_of.isoformat()}")
    if view.valuations is None or view.valuations.empty:
        typer.echo("valuations: <unavailable>")
        return

    df = view.valuations[view.valuations["symbol"] == sym_str].copy()
    if start is not None:
        s_d = date.fromisoformat(start)
        df = df[df["date"] >= s_d]
    if end is not None:
        e_d = date.fromisoformat(end)
        df = df[df["date"] <= e_d]
    df = df.sort_values("date").reset_index(drop=True)
    typer.echo(f"rows_for_symbol={len(df)}")
    if df.empty:
        return
    preferred_cols = (
        "date",
        "pe",
        "pe_status",
        "pb",
        "pb_status",
        "dividend_yield",
        "dividend_yield_status",
        "available_at",
    )
    cols = [c for c in preferred_cols if c in df.columns]
    typer.echo(df[cols].to_string(index=False))
