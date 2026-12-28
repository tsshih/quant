"""Idempotent incremental ingestion pipeline (Provider -> RAW -> PROCESSED + watermarks)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any

import numpy as np
import pandas as pd

from twquant.data.adjustments import (
    DEFAULT_TRI_BASE,
    TRI_SEGMENT_SCHEMA_VERSION,
    compute_adjusted_and_total_return_series,
    compute_incremental_adjusted_and_total_return,
)
from twquant.data.calendar import TaiwanTradingCalendar
from twquant.data.corporate_actions import (
    CorporateActionEventType,
    CorporateActionValidationStatus,
    convert_stock_dividend_twd_to_share_ratio,
    normalize_corporate_actions_frame,
    parse_tw_par_value,
)
from twquant.data.coverage import (
    FINMIND_CORPORATE_ACTION_CAPABILITIES,
    FULL_CORPORATE_ACTION_CAPABILITIES,
    CoverageAssessment,
    CoverageRecord,
    CoverageStatus,
    compute_coverage_sha256,
    evaluate_symbol_coverage,
)
from twquant.data.market_membership import (
    _prepare_security_master_index,
    classify_valuations_eligibility,
    resolve_symbol_market_on_date,
)
from twquant.data.providers import evaluate_data_sources
from twquant.data.schemas import (
    DEFAULT_RESEARCH_MARKETS,
    DatasetName,
    StorageTier,
    TradingStatus,
    get_dataset_schema,
    normalize_dataframe_types,
    resolve_fundamental_available_at,
    resolve_primary_keys,
    sanitize_metadata_params,
)
from twquant.data.storage import ParquetDuckDBStorage, UpsertOutcome, compute_dataframe_sha256
from twquant.domain import TAIPEI_TZ, ensure_taipei_datetime
from twquant.interfaces import DataProvider


@dataclass(frozen=True)
class SyncResult:
    """Audit summary returned after syncing or updating a single dataset."""

    dataset: str
    source: str
    source_version: str
    fetched_at: datetime
    rows_fetched: int
    raw_version: str
    raw_written: bool
    processed_version: str
    processed_written: bool
    processed_rows: int
    ingestion_status: str = "success"
    known_source_gaps: tuple[str, ...] = ()


def compute_required_fetch_start(
    backtest_start: date,
    calendar: TaiwanTradingCalendar,
    *,
    price_lookback_trading_days: int = 120,
    fundamental_lookback_calendar_days: int = 460,
) -> tuple[date, date]:
    """Compute earlier fetch start dates for prices and fundamentals per SPEC Section 6."""
    if price_lookback_trading_days < 0:
        raise ValueError("price_lookback_trading_days must be >= 0")
    if fundamental_lookback_calendar_days < 0:
        raise ValueError("fundamental_lookback_calendar_days must be >= 0")

    price_start = calendar.shift_trading_days(backtest_start, -price_lookback_trading_days)
    fundamental_start = backtest_start - timedelta(days=fundamental_lookback_calendar_days)
    return price_start, fundamental_start


def _extract_date_bounds(df: pd.DataFrame) -> tuple[str | None, str | None]:
    if df.empty:
        return None, None
    for col in ("date", "ex_date", "period_end", "effective_date"):
        if col in df.columns:
            valid = [
                d.date() if isinstance(d, datetime | pd.Timestamp) else d
                for d in df[col].dropna().tolist()
            ]
            if valid:
                return min(valid).isoformat(), max(valid).isoformat()
    return None, None


def _is_ohlc_anomalous(
    *,
    is_halted: bool,
    open_p: Any,
    high_p: Any,
    low_p: Any,
    close_p: Any,
) -> bool:
    if is_halted:
        return False
    vals = (open_p, high_p, low_p, close_p)
    if any(v is None or pd.isna(v) for v in vals):
        return False
    floats = [float(v) for v in vals]
    if not all(np.isfinite(x) and x > 0.0 for x in floats):
        return True
    o, h, low, c = floats
    return bool(low > h or o < low or o > h or c < low or c > h)


def classify_daily_prices_eligibility(
    prices_df: pd.DataFrame,
    security_master: pd.DataFrame | None,
    *,
    trading_halts: pd.DataFrame | None = None,
    research_markets: Sequence[str] = DEFAULT_RESEARCH_MARKETS,
) -> pd.DataFrame:
    """Classify historical market membership, research eligibility, and quarantine diagnostics.

    Rules (no hardcoded symbols or dates; never deletes or modifies raw OHLC values):
    - Supports multi-row historical market transitions in ``security_master`` (e.g.
      EMERGING -> TWSE or TPEX -> TWSE).
    - Observations prior to a symbol's earliest known ``listing_date`` with no supporting
      historical ``security_master`` record are marked ``market='UNKNOWN'`` (never assumed
      to be Emerging Market without evidence) and ``research_eligible=False``.
    - Observations in out-of-scope markets (e.g. ``EMERGING``) are preserved in processed
      storage with ``research_eligible=False`` and explicit ``exclusion_reason``.
    - OHLC anomalies are preserved verbatim and flagged via ``quarantine_reason``; in-scope
      listed OHLC violations also fail ``DataValidator`` with ``ERROR``.
    - Confirmed ``trading_halts`` records upgrade zero-volume halted bars to ``SUSPENDED``
      without ever inferring suspension from missing rows or synthesizing OHLC prices.
    """
    result = prices_df.copy()
    if result.empty:
        for col in ("market", "exclusion_reason", "quarantine_reason"):
            if col not in result.columns:
                result[col] = pd.Series(dtype="object")
        if "research_eligible" not in result.columns:
            result["research_eligible"] = pd.Series(dtype="bool")
        return result

    allowed_markets = frozenset(str(m).upper() for m in research_markets)
    sm_by_sym = _prepare_security_master_index(security_master)

    # Index confirmed official suspension intervals by symbol
    halts_by_sym: dict[str, list[tuple[date, date]]] = {}
    if trading_halts is not None and not trading_halts.empty:
        for rec in trading_halts.to_dict(orient="records"):
            sym = str(rec["symbol"]).strip()
            h_start = rec.get("halt_start")
            h_end = rec.get("halt_end")
            if h_start is not None and not pd.isna(h_start):
                hs = h_start.date() if isinstance(h_start, datetime | pd.Timestamp) else h_start
                if h_end is None or pd.isna(h_end):
                    he = hs
                elif isinstance(h_end, datetime | pd.Timestamp):
                    he = h_end.date()
                else:
                    he = h_end
                halts_by_sym.setdefault(sym, []).append((hs, he))

    markets_out: list[str] = []
    eligible_out: list[bool] = []
    exclusion_out: list[str | None] = []
    quarantine_out: list[str | None] = []
    status_out: list[str] = []

    has_existing_market = "market" in result.columns
    has_existing_status = "trading_status" in result.columns
    has_is_halted = "is_halted" in result.columns

    for row in result.itertuples(index=False):
        raw_d = row.date
        row_date = raw_d.date() if isinstance(raw_d, datetime | pd.Timestamp) else raw_d
        sym = str(row.symbol).strip()
        is_halted = bool(getattr(row, "is_halted", False)) if has_is_halted else False
        cur_status = (
            str(getattr(row, "trading_status", TradingStatus.TRADING.value))
            if has_existing_status and not pd.isna(getattr(row, "trading_status", None))
            else (TradingStatus.UNKNOWN.value if is_halted else TradingStatus.TRADING.value)
        )
        ohlc_bad = _is_ohlc_anomalous(
            is_halted=is_halted,
            open_p=getattr(row, "open", None),
            high_p=getattr(row, "high", None),
            low_p=getattr(row, "low", None),
            close_p=getattr(row, "close", None),
        )

        # Apply confirmed official trading halt status ONLY when explicitly supported
        if is_halted and sym in halts_by_sym:
            for hs, he in halts_by_sym[sym]:
                if hs <= row_date <= he:
                    cur_status = TradingStatus.SUSPENDED.value
                    break

        existing_mkt = (
            str(getattr(row, "market", "")).strip()
            if has_existing_market and not pd.isna(getattr(row, "market", None))
            else None
        )
        resolved = resolve_symbol_market_on_date(
            sym,
            row_date,
            sm_by_sym.get(sym, ()),
            allowed_markets=allowed_markets,
            existing_market=existing_mkt,
        )

        if resolved.research_eligible:
            if ohlc_bad:
                markets_out.append(resolved.market)
                eligible_out.append(False)
                exclusion_out.append("quarantined_invalid_ohlc")
                quarantine_out.append("ohlc_sanity_violation")
                status_out.append(cur_status)
            else:
                markets_out.append(resolved.market)
                eligible_out.append(True)
                exclusion_out.append(None)
                quarantine_out.append(None)
                status_out.append(cur_status)
        else:
            markets_out.append(resolved.market)
            eligible_out.append(False)
            exclusion_out.append(resolved.exclusion_reason)
            if resolved.listing_status == "PRE_LISTING":
                quarantine_out.append("pre_listing_ohlc_anomaly" if ohlc_bad else None)
                status_out.append(TradingStatus.NOT_LISTED.value)
            elif resolved.listing_status == "POST_DELISTING":
                quarantine_out.append("post_delisting_observation")
                status_out.append(TradingStatus.DELISTED.value)
            else:
                quarantine_out.append("out_of_scope_ohlc_anomaly" if ohlc_bad else None)
                status_out.append(cur_status)

    result["market"] = markets_out
    result["research_eligible"] = eligible_out
    result["exclusion_reason"] = exclusion_out
    result["quarantine_reason"] = quarantine_out
    result["trading_status"] = status_out
    return result


class DataSyncPipeline:
    """Coordinates verbatim RAW preservation, PROCESSED normalization, and watermark updates."""

    def __init__(
        self,
        provider: DataProvider,
        storage: ParquetDuckDBStorage,
        calendar: TaiwanTradingCalendar,
    ) -> None:
        self._provider = provider
        self._storage = storage
        self._calendar = calendar

    def sync_dataset(
        self,
        dataset: str | DatasetName,
        *,
        start_date: date,
        end_date: date | None = None,
        symbols: Sequence[str] | None = None,
        source_version: str = "v1",
        batch_size: int | None = None,
    ) -> SyncResult:
        """Fetch and incrementally sync ``dataset`` into RAW (verbatim) and PROCESSED tiers.

        - RAW tier preserves original provider rows verbatim (zero silent deduplication).
        - PROCESSED tier normalizes, deduplicates by primary keys, and skips writing if unchanged.
        - Per-symbol watermarks advance ONLY after PROCESSED write succeeds.
        - When ``batch_size`` is set with ``symbols``, persists each batch checkpoint so partial
          failures preserve already-completed batches and never advance failed watermarks.
        """
        ds_name = str(dataset)
        if batch_size is not None and batch_size <= 0:
            raise ValueError(f"batch_size must be positive, got {batch_size}")

        if batch_size is not None and symbols is not None and len(symbols) > batch_size:
            last_result: SyncResult | None = None
            total_fetched = 0
            any_raw_written = False
            any_proc_written = False
            for idx in range(0, len(symbols), batch_size):
                chunk = tuple(symbols[idx : idx + batch_size])
                last_result = self._sync_single_request(
                    ds_name,
                    start_date=start_date,
                    end_date=end_date,
                    symbols=chunk,
                    source_version=source_version,
                )
                total_fetched += last_result.rows_fetched
                any_raw_written = any_raw_written or last_result.raw_written
                any_proc_written = any_proc_written or last_result.processed_written
            assert last_result is not None
            return SyncResult(
                dataset=last_result.dataset,
                source=last_result.source,
                source_version=last_result.source_version,
                fetched_at=last_result.fetched_at,
                rows_fetched=total_fetched,
                raw_version=last_result.raw_version,
                raw_written=any_raw_written,
                processed_version=last_result.processed_version,
                processed_written=any_proc_written,
                processed_rows=last_result.processed_rows,
                ingestion_status=last_result.ingestion_status,
                known_source_gaps=last_result.known_source_gaps,
            )

        return self._sync_single_request(
            ds_name,
            start_date=start_date,
            end_date=end_date,
            symbols=symbols,
            source_version=source_version,
        )

    def update_dataset(
        self,
        dataset: str | DatasetName,
        *,
        end_date: date,
        symbols: Sequence[str] | None = None,
        default_start_date: date | None = None,
        overlap_days: int = 2,
        source_version: str = "v1",
    ) -> SyncResult:
        """Run watermark-driven incremental update avoiding full-history re-downloads.

        - Inspects per-symbol watermarks in ``_watermarks.json``.
        - For each symbol, fetches only from ``max(default_start, watermark - overlap_days)``
          through ``end_date`` (or skips fetch if already current and ``overlap_days == 0``).
        - Advances watermarks atomically ONLY for symbols whose processed write succeeds.
        """
        ds_name = str(dataset)
        if overlap_days < 0:
            raise ValueError(f"overlap_days must be >= 0, got {overlap_days}")

        watermarks = self._storage.read_watermarks(ds_name, tier=StorageTier.PROCESSED)
        target_symbols = (
            list(symbols)
            if symbols is not None
            else sorted(k for k in watermarks if k != "__dataset__")
        )

        # Dataset-level (non-symbol) update (e.g. trading_calendar or no symbol watermarks yet)
        if not target_symbols:
            ds_wm = watermarks.get("__dataset__", {})
            last_str = ds_wm.get("last_synced_date")
            if last_str:
                fetch_start = date.fromisoformat(str(last_str)) - timedelta(days=overlap_days)
                if default_start_date is not None:
                    fetch_start = max(default_start_date, fetch_start)
            else:
                fetch_start = default_start_date if default_start_date is not None else end_date
            fetch_start = min(fetch_start, end_date)
            return self._sync_single_request(
                ds_name,
                start_date=fetch_start,
                end_date=end_date,
                symbols=None,
                source_version=source_version,
            )

        # Group symbols by required incremental start date to minimize provider requests
        groups: dict[date, list[str]] = {}
        for sym in target_symbols:
            sym_wm = watermarks.get(sym, {})
            last_str = sym_wm.get("last_synced_date")
            if last_str:
                last_d = date.fromisoformat(str(last_str))
                fetch_start = last_d - timedelta(days=overlap_days)
                if default_start_date is not None:
                    fetch_start = max(default_start_date, fetch_start)
            else:
                fetch_start = default_start_date if default_start_date is not None else end_date
            fetch_start = min(fetch_start, end_date)
            groups.setdefault(fetch_start, []).append(sym)

        total_fetched = 0
        any_raw_written = False
        any_proc_written = False
        last_result: SyncResult | None = None
        for group_start, group_syms in sorted(groups.items()):
            last_result = self._sync_single_request(
                ds_name,
                start_date=group_start,
                end_date=end_date,
                symbols=tuple(group_syms),
                source_version=source_version,
            )
            total_fetched += last_result.rows_fetched
            any_raw_written = any_raw_written or last_result.raw_written
            any_proc_written = any_proc_written or last_result.processed_written

        assert last_result is not None
        return SyncResult(
            dataset=last_result.dataset,
            source=last_result.source,
            source_version=last_result.source_version,
            fetched_at=last_result.fetched_at,
            rows_fetched=total_fetched,
            raw_version=last_result.raw_version,
            raw_written=any_raw_written,
            processed_version=last_result.processed_version,
            processed_written=any_proc_written,
            processed_rows=last_result.processed_rows,
            ingestion_status=last_result.ingestion_status,
            known_source_gaps=last_result.known_source_gaps,
        )

    def _provider_capabilities(
        self,
        ds_name: str,
        symbols: Sequence[str] | None,
    ) -> tuple[str, ...]:
        """Resolve provider capabilities for coverage tracking without over-claiming."""
        if ds_name == DatasetName.CORPORATE_ACTIONS.value:
            last_caps = getattr(self._provider, "last_fetch_capabilities", None)
            if last_caps is not None:
                return tuple(last_caps)
        cap_fn = getattr(self._provider, "coverage_capabilities", None)
        if callable(cap_fn):
            return tuple(cap_fn(ds_name, symbols=symbols))
        if ds_name == DatasetName.CORPORATE_ACTIONS.value:
            if self._provider.name.lower() == "finmind":
                if symbols is None:
                    return (
                        "CASH_DIVIDEND",
                        "STOCK_DIVIDEND",
                        "STOCK_SPLIT",
                        "REVERSE_SPLIT",
                        "RIGHTS_ISSUE",
                    )
                return FINMIND_CORPORATE_ACTION_CAPABILITIES
            return FULL_CORPORATE_ACTION_CAPABILITIES
        return (ds_name.upper(),)

    def _record_coverage(
        self,
        ds_name: str,
        *,
        start_date: date,
        end_date: date,
        symbols: Sequence[str] | None,
        processed_df: pd.DataFrame | None,
        status: CoverageStatus,
        retrieved_at: datetime,
        data_version: str | None,
        notes: str | None = None,
    ) -> None:
        caps = self._provider_capabilities(ds_name, symbols)
        is_empty_auth = bool(getattr(self._provider, "empty_response_is_authoritative", True))
        target_syms: Sequence[str | None] = (
            tuple(str(s).strip() for s in symbols) if symbols is not None else (None,)
        )

        prov_lower = self._provider.name.strip().lower()
        bulk_market: str | None = None
        if prov_lower in ("twse", "twse_official"):
            bulk_market = "TWSE"
        elif prov_lower in ("tpex", "tpex_official"):
            bulk_market = "TPEX"
        elif prov_lower == "finmind":
            bulk_market = "ALL_MARKET"

        cov_records: list[CoverageRecord] = []
        for sym in target_syms:
            if processed_df is None or processed_df.empty:
                rc = 0
            elif sym is not None and "symbol" in processed_df.columns:
                rc = int((processed_df["symbol"].astype(str) == sym).sum())
            else:
                rc = len(processed_df)
            cov_records.append(
                CoverageRecord(
                    dataset=ds_name,
                    symbol=sym,
                    start_date=start_date,
                    end_date=end_date,
                    provider=self._provider.name,
                    capabilities=caps,
                    status=status,
                    row_count=rc,
                    is_empty_authoritative=(
                        is_empty_auth if status == CoverageStatus.COMPLETE else False
                    ),
                    retrieved_at=retrieved_at,
                    data_version=data_version,
                    notes=notes,
                    market=bulk_market if sym is None else None,
                )
            )
        self._storage.append_coverage(ds_name, cov_records, tier=StorageTier.PROCESSED)

    def _sync_single_request(
        self,
        ds_name: str,
        *,
        start_date: date,
        end_date: date | None,
        symbols: Sequence[str] | None,
        source_version: str,
    ) -> SyncResult:
        fetched_at = datetime.now(tz=TAIPEI_TZ)
        resolved_end = end_date if end_date is not None else fetched_at.date()
        try:
            raw_df = self._provider.fetch(
                ds_name,
                start_date=start_date,
                end_date=end_date,
                symbols=symbols,
            )
        except Exception as exc:
            self._record_coverage(
                ds_name,
                start_date=start_date,
                end_date=max(start_date, resolved_end),
                symbols=symbols,
                processed_df=None,
                status=CoverageStatus.FAILED,
                retrieved_at=fetched_at,
                data_version=None,
                notes=f"fetch_error:{type(exc).__name__}",
            )
            raise
        ingestion_status = "empty" if raw_df.empty else "success"
        date_min, date_max = _extract_date_bounds(raw_df)
        sym_count = int(raw_df["symbol"].nunique()) if "symbol" in raw_df.columns else 0

        request_params = sanitize_metadata_params(
            {
                "start_date": start_date.isoformat(),
                "end_date": end_date.isoformat() if end_date is not None else None,
                "symbols": list(symbols) if symbols is not None else None,
            }
        )
        provenance: dict[str, Any] = {
            "source": self._provider.name,
            "provider": self._provider.name,
            "dataset": ds_name,
            "source_version": source_version,
            "fetched_at": fetched_at.isoformat(timespec="seconds"),
            "request_params": request_params,
            "requested_start_date": start_date.isoformat(),
            "requested_end_date": end_date.isoformat() if end_date is not None else None,
            "ingestion_status": ingestion_status,
            "date_min": date_min,
            "date_max": date_max,
            "symbol_count": sym_count,
        }

        # Preserve raw provider payload verbatim (no silent dedup, no forced normalization)
        raw_outcome = self._storage.write_raw_snapshot(
            ds_name,
            raw_df,
            metadata=provenance,
        )

        processed_df = self._prepare_processed(ds_name, raw_df)
        processed_outcome = self._storage.upsert_incremental(
            ds_name,
            processed_df,
            metadata={**provenance, "raw_version": raw_outcome.version},
            tier=StorageTier.PROCESSED,
        )

        # Advance watermarks & coverage ONLY after processed write succeeds
        self._advance_watermarks(
            ds_name,
            processed_df,
            requested_start=start_date,
            requested_end=end_date,
            requested_symbols=symbols,
            fetched_at=fetched_at,
            ingestion_status=ingestion_status,
        )
        self._record_coverage(
            ds_name,
            start_date=start_date,
            end_date=max(start_date, resolved_end),
            symbols=symbols,
            processed_df=processed_df,
            status=CoverageStatus.COMPLETE,
            retrieved_at=fetched_at,
            data_version=processed_outcome.version,
        )

        gaps = tuple(
            gap
            for assessment in evaluate_data_sources()
            if assessment.source == self._provider.name.lower()
            for gap in assessment.known_gaps
        )

        return SyncResult(
            dataset=ds_name,
            source=self._provider.name,
            source_version=source_version,
            fetched_at=fetched_at,
            rows_fetched=len(raw_df),
            raw_version=raw_outcome.version,
            raw_written=raw_outcome.written,
            processed_version=processed_outcome.version,
            processed_written=processed_outcome.written,
            processed_rows=processed_outcome.row_count,
            ingestion_status=ingestion_status,
            known_source_gaps=gaps,
        )

    def _advance_watermarks(
        self,
        ds_name: str,
        processed_df: pd.DataFrame,
        *,
        requested_start: date | None = None,
        requested_end: date | None,
        requested_symbols: Sequence[str] | None,
        fetched_at: datetime,
        ingestion_status: str,
    ) -> None:
        watermarks = self._storage.read_watermarks(ds_name, tier=StorageTier.PROCESSED)
        updated_iso = fetched_at.isoformat(timespec="seconds")

        date_cols = ("date", "ex_date", "period_end", "effective_date")
        date_col = next((c for c in date_cols if c in processed_df.columns), None)
        if "symbol" in processed_df.columns and not processed_df.empty:
            for sym, grp in processed_df.groupby("symbol"):
                sym_str = str(sym)
                max_d: date | None = None
                if date_col is not None:
                    valid_d = [
                        d.date() if isinstance(d, datetime | pd.Timestamp) else d
                        for d in grp[date_col].dropna().tolist()
                    ]
                    if valid_d:
                        max_d = max(valid_d)
                prev_entry = watermarks.get(sym_str, {})
                prev_str = prev_entry.get("last_synced_date")
                prev_d = date.fromisoformat(str(prev_str)) if prev_str else None
                candidates = [d for d in (prev_d, max_d) if d is not None]
                new_d = max(candidates) if candidates else None
                prev_qs = prev_entry.get("synced_start_date")
                prev_qe = prev_entry.get("synced_end_date")
                qs_d = (
                    min(date.fromisoformat(str(prev_qs)), requested_start)
                    if (prev_qs and requested_start)
                    else (
                        requested_start or (date.fromisoformat(str(prev_qs)) if prev_qs else None)
                    )
                )
                qe_d = (
                    max(date.fromisoformat(str(prev_qe)), requested_end)
                    if (prev_qe and requested_end)
                    else (requested_end or (date.fromisoformat(str(prev_qe)) if prev_qe else None))
                )
                watermarks[sym_str] = {
                    "last_synced_date": new_d.isoformat() if new_d else None,
                    "synced_start_date": qs_d.isoformat() if qs_d else None,
                    "synced_end_date": qe_d.isoformat() if qe_d else None,
                    "last_updated_at": updated_iso,
                    "provider": self._provider.name,
                    "status": ingestion_status,
                }
        else:
            max_d = None
            if date_col is not None and not processed_df.empty:
                valid_d = [
                    d.date() if isinstance(d, datetime | pd.Timestamp) else d
                    for d in processed_df[date_col].dropna().tolist()
                ]
                if valid_d:
                    max_d = max(valid_d)
            if max_d is None and requested_end is not None and ingestion_status == "empty":
                # Keep previous watermark if empty; record status without advancing blindly
                prev_d_str = watermarks.get("__dataset__", {}).get("last_synced_date")
                watermarks["__dataset__"] = {
                    "last_synced_date": prev_d_str,
                    "last_updated_at": updated_iso,
                    "provider": self._provider.name,
                    "status": ingestion_status,
                }
            elif max_d is not None:
                prev_str = watermarks.get("__dataset__", {}).get("last_synced_date")
                prev_d = date.fromisoformat(str(prev_str)) if prev_str else None
                new_d = max(prev_d, max_d) if prev_d else max_d
                watermarks["__dataset__"] = {
                    "last_synced_date": new_d.isoformat(),
                    "last_updated_at": updated_iso,
                    "provider": self._provider.name,
                    "status": ingestion_status,
                }

        # Record requested symbols that returned 0 rows without advancing their date watermark
        if requested_symbols:
            seen_syms = (
                set(processed_df["symbol"].astype(str).unique())
                if "symbol" in processed_df.columns and not processed_df.empty
                else set()
            )
            for sym in requested_symbols:
                sym_str = str(sym)
                if sym_str not in seen_syms and sym_str not in watermarks:
                    watermarks[sym_str] = {
                        "last_synced_date": None,
                        "last_updated_at": updated_iso,
                        "provider": self._provider.name,
                        "status": "empty",
                    }

        self._storage.write_watermarks(ds_name, watermarks, tier=StorageTier.PROCESSED)

    def _resolve_stock_dividend_par_values(self, df: pd.DataFrame) -> pd.DataFrame:
        """Resolve pending TWD stock dividends against authoritative ``security_master`` par values.

        Fixes AUDIT-1.2B-009:
        - NEVER assumes a hardcoded 10 TWD par value.
        - Upgrades a ``STOCK_DIVIDEND`` row flagged ``unsupported_unknown_par_value`` ONLY when
          ``security_master`` supplies a verified ``par_value_twd`` for ``(symbol, ex_date)``
          AND no later par-value-change split (``面額``) invalidates a single-snapshot par value.
        - Preserves ``NaN`` and ``UNSUPPORTED_MISSING_TERMS`` when par value is missing,
          no-par (``無面額``), foreign-currency, or historically ambiguous.
        """
        if df.empty or "notes" not in df.columns:
            return df

        # Collect known par-value change dates (e.g. '面額變更' splits) across current + stored CA
        # Run BEFORE checking security_master so explicit FinMindProvider(par_values=...)
        # can NEVER bypass known historical par-value transitions (AUDIT-1.2B-FINAL-001).
        par_change_dates: dict[str, list[date]] = {}
        ca_sources: list[pd.DataFrame] = [df]
        if self._storage.list_versions(
            DatasetName.CORPORATE_ACTIONS.value, tier=StorageTier.PROCESSED
        ):
            ca_sources.append(
                self._storage.read(DatasetName.CORPORATE_ACTIONS.value, tier=StorageTier.PROCESSED)
            )
        for src_df in ca_sources:
            if src_df.empty or "notes" not in src_df.columns:
                continue
            for row in src_df.itertuples(index=False):
                note_s = str(getattr(row, "notes", "") or "")
                ev_t = str(getattr(row, "event_type", "") or "")
                if ev_t in {
                    CorporateActionEventType.STOCK_SPLIT.value,
                    CorporateActionEventType.REVERSE_SPLIT.value,
                } and ("面額" in note_s or "par_value_change" in note_s.lower()):
                    ex_raw = getattr(row, "ex_date", None) or getattr(row, "effective_date", None)
                    if ex_raw is not None and not pd.isna(ex_raw):
                        ex_d = (
                            ex_raw.date() if isinstance(ex_raw, datetime | pd.Timestamp) else ex_raw
                        )
                        sym_k = str(getattr(row, "symbol", "")).strip()
                        par_change_dates.setdefault(sym_k, []).append(ex_d)

        # Index security_master par values + provenance by symbol sorted by effective_date
        sm_par_by_sym: dict[str, list[tuple[date | None, float | None, str]]] = {}
        if self._storage.list_versions(
            DatasetName.SECURITY_MASTER.value, tier=StorageTier.PROCESSED
        ):
            sec_master = self._storage.read(
                DatasetName.SECURITY_MASTER.value, tier=StorageTier.PROCESSED
            )
            if not sec_master.empty and "par_value_twd" in sec_master.columns:
                has_prov_col = "par_value_provenance" in sec_master.columns
                for row in sec_master.itertuples(index=False):
                    sym_k = str(getattr(row, "symbol", "")).strip()
                    eff_raw = getattr(row, "effective_date", None)
                    eff_d = (
                        None
                        if (eff_raw is None or pd.isna(eff_raw))
                        else (
                            eff_raw.date()
                            if isinstance(eff_raw, datetime | pd.Timestamp)
                            else eff_raw
                        )
                    )
                    pv = parse_tw_par_value(getattr(row, "par_value_twd", None))
                    raw_prov = getattr(row, "par_value_provenance", None) if has_prov_col else None
                    prov = (
                        str(raw_prov).strip().upper()
                        if (
                            raw_prov is not None and not pd.isna(raw_prov) and str(raw_prov).strip()
                        )
                        else ("CURRENT_SNAPSHOT" if pv is not None else "UNKNOWN")
                    )
                    sm_par_by_sym.setdefault(sym_k, []).append((eff_d, pv, prov))
                for sym_k in sm_par_by_sym:
                    sm_par_by_sym[sym_k].sort(key=lambda tup: tup[0] or date.min)

        out = df.copy()
        for idx, row in out.iterrows():
            if str(row.get("event_type", "")) != CorporateActionEventType.STOCK_DIVIDEND.value:
                continue
            note_s = str(row.get("notes") or "")
            if "raw_stock_twd=" not in note_s:
                continue
            raw_twd: float | None = None
            for part in note_s.split(";"):
                if part.startswith("raw_stock_twd="):
                    try:
                        raw_twd = float(part.split("=", 1)[1])
                    except ValueError:
                        raw_twd = None
                    break
            if raw_twd is None:
                continue

            sym_k = str(row.get("symbol", "")).strip()
            ex_raw = row.get("ex_date") or row.get("effective_date")
            if ex_raw is None or pd.isna(ex_raw):
                continue
            ex_d = ex_raw.date() if isinstance(ex_raw, datetime | pd.Timestamp) else ex_raw

            entries = sm_par_by_sym.get(sym_k, [])
            eligible_entries = [e for e in entries if e[0] is None or e[0] <= ex_d]
            matched_par = eligible_entries[-1][1] if eligible_entries else None
            matched_prov = eligible_entries[-1][2] if eligible_entries else "UNKNOWN"

            later_changes = [d for d in par_change_dates.get(sym_k, []) if d > ex_d]
            distinct_pars = {pv for _, pv, _ in entries if pv is not None}
            has_multi_row_par_history = len(distinct_pars) >= 2 and any(
                (e[0] is not None and e[0] <= ex_d) for e in entries
            )
            has_hist_par_schedule_across_change = has_multi_row_par_history and any(
                (e[0] is not None and e[0] > ex_d) for e in entries
            )
            has_unresolved_change = bool(later_changes) and not has_hist_par_schedule_across_change

            # Subcase B (AUDIT-1.2B-FINAL-001): Even if already marked VERIFIED via explicit
            # par_values, a known later par-value change without historical schedule MUST demote!
            if has_unresolved_change:
                out.at[idx, "shares_after_per_old_share"] = float("nan")
                out.at[idx, "share_ratio"] = float("nan")
                out.at[idx, "cash_per_old_share"] = float("nan")
                out.at[idx, "cash_per_share"] = float("nan")
                out.at[idx, "validation_status"] = (
                    CorporateActionValidationStatus.UNSUPPORTED_MISSING_TERMS.value
                )
                out.at[idx, "notes"] = (
                    f"unsupported_ambiguous_historical_par_change;raw_stock_twd={raw_twd}"
                )
                continue

            if (
                str(row.get("validation_status", ""))
                != CorporateActionValidationStatus.UNSUPPORTED_MISSING_TERMS.value
            ):
                continue
            if "unsupported_unknown_par_value" not in note_s:
                continue

            # Subcase A (AUDIT-1.2B-FINAL-001): A single CURRENT_SNAPSHOT non-10 TWD par value
            # (e.g. 4763 current par=1.0 backdated to listing_date) MUST NOT silently verify an
            # earlier historical stock dividend without HISTORICAL_VERIFIED provenance or
            # multi-row historical par schedule.
            is_unverified_nonstandard_snapshot = (
                matched_par is not None
                and abs(matched_par - 10.0) > 1e-9
                and matched_prov != "HISTORICAL_VERIFIED"
                and not has_multi_row_par_history
            )
            if is_unverified_nonstandard_snapshot:
                out.at[idx, "notes"] = (
                    f"unsupported_unverified_snapshot_par_value;raw_stock_twd={raw_twd}"
                )
                continue

            ratio, new_status, conv_note = convert_stock_dividend_twd_to_share_ratio(
                raw_twd,
                par_value_twd=matched_par,
                has_unresolved_par_change=False,
            )
            if new_status == CorporateActionValidationStatus.VERIFIED.value:
                out.at[idx, "shares_after_per_old_share"] = ratio
                out.at[idx, "share_ratio"] = ratio
                out.at[idx, "cash_per_old_share"] = 0.0
                out.at[idx, "cash_per_share"] = 0.0
                out.at[idx, "validation_status"] = new_status
                out.at[idx, "notes"] = conv_note
        return out

    def _prepare_processed(self, dataset: str, raw_df: pd.DataFrame) -> pd.DataFrame:
        schema = get_dataset_schema(dataset)
        df = raw_df.copy()
        if df.empty:
            return normalize_dataframe_types(df, schema)

        if dataset in {
            DatasetName.DAILY_PRICES.value,
            DatasetName.TOTAL_RETURN_PRICES.value,
            DatasetName.VALUATIONS.value,
        }:
            if "available_at" not in df.columns or df["available_at"].isna().any():
                inferred = df["date"].map(
                    lambda d: self._calendar.market_close(
                        d.date() if isinstance(d, datetime | pd.Timestamp) else d
                    )
                )
                if "available_at" not in df.columns:
                    df["available_at"] = inferred
                else:
                    df["available_at"] = df["available_at"].where(
                        ~df["available_at"].isna(), inferred
                    )
            if dataset == DatasetName.DAILY_PRICES.value and self._storage.list_versions(
                DatasetName.SECURITY_MASTER.value, tier=StorageTier.PROCESSED
            ):
                sec_master = self._storage.read(
                    DatasetName.SECURITY_MASTER.value, tier=StorageTier.PROCESSED
                )
                halts_df: pd.DataFrame | None = None
                if self._storage.list_versions(
                    DatasetName.TRADING_HALTS.value, tier=StorageTier.PROCESSED
                ):
                    halts_df = self._storage.read(
                        DatasetName.TRADING_HALTS.value, tier=StorageTier.PROCESSED
                    )
                df = classify_daily_prices_eligibility(
                    df,
                    sec_master,
                    trading_halts=halts_df,
                )
            elif dataset == DatasetName.VALUATIONS.value and self._storage.list_versions(
                DatasetName.SECURITY_MASTER.value, tier=StorageTier.PROCESSED
            ):
                sec_master = self._storage.read(
                    DatasetName.SECURITY_MASTER.value, tier=StorageTier.PROCESSED
                )
                df = classify_valuations_eligibility(df, sec_master)

        elif dataset == DatasetName.CORPORATE_ACTIONS.value:
            df = normalize_corporate_actions_frame(df, default_source=self._provider.name)
            df = self._resolve_stock_dividend_par_values(df)
            resolved_ca_avail: list[datetime | None] = []
            notes_out: list[str | None] = []
            for row in df.itertuples(index=False):
                existing_avail = getattr(row, "available_at", None)
                ann = getattr(row, "announcement_at", None)
                note = getattr(row, "notes", None)
                note_str = None if (note is None or pd.isna(note)) else str(note)
                if existing_avail is not None and not pd.isna(existing_avail):
                    av = (
                        existing_avail.to_pydatetime()
                        if isinstance(existing_avail, pd.Timestamp)
                        else existing_avail
                    )
                    resolved_ca_avail.append(ensure_taipei_datetime(av, "available_at"))
                    notes_out.append(note_str)
                elif ann is not None and not pd.isna(ann):
                    ann_dt = ann.to_pydatetime() if isinstance(ann, pd.Timestamp) else ann
                    if ann_dt.hour == 0 and ann_dt.minute == 0 and ann_dt.second == 0:
                        next_d = self._calendar.next_trading_day(ann_dt.date())
                        resolved_ca_avail.append(self._calendar.market_open(next_d))
                    else:
                        resolved_ca_avail.append(ensure_taipei_datetime(ann_dt, "announcement_at"))
                    notes_out.append(note_str)
                else:
                    ex_d = getattr(row, "ex_date", None) or getattr(row, "effective_date", None)
                    if ex_d is None or pd.isna(ex_d):
                        resolved_ca_avail.append(None)
                        notes_out.append(note_str)
                    else:
                        d_obj = ex_d.date() if isinstance(ex_d, datetime | pd.Timestamp) else ex_d
                        resolved_ca_avail.append(self._calendar.market_open(d_obj))
                        suffix = "availability_policy=EX_DATE_OPEN_FALLBACK_NO_ANNOUNCEMENT"
                        notes_out.append(f"{note_str};{suffix}" if note_str else suffix)
            df["available_at"] = pd.Series(
                [pd.Timestamp(v) if v is not None else pd.NaT for v in resolved_ca_avail],
                index=df.index,
                dtype=pd.DatetimeTZDtype(unit="us", tz=TAIPEI_TZ),
            )
            df["notes"] = notes_out

        elif dataset == DatasetName.FUNDAMENTALS.value:
            resolved_pub: list[datetime | None] = []
            resolved_avail: list[datetime | None] = []
            for row in df.itertuples(index=False):
                pub = getattr(row, "published_at", None)
                existing_avail = getattr(row, "available_at", None)
                has_existing_avail = existing_avail is not None and not pd.isna(existing_avail)

                if pub is None or pd.isna(pub):
                    resolved_pub.append(None)
                    if has_existing_avail:
                        av = (
                            existing_avail.to_pydatetime()
                            if isinstance(existing_avail, pd.Timestamp)
                            else existing_avail
                        )
                        resolved_avail.append(ensure_taipei_datetime(av, "available_at"))
                    else:
                        resolved_avail.append(None)
                    continue

                if isinstance(pub, str):
                    stripped = pub.strip()
                    if len(stripped) == 10:
                        pub_date = date.fromisoformat(stripped)
                        resolved_pub.append(
                            datetime.combine(pub_date, time(0, 0, 0), tzinfo=TAIPEI_TZ)
                        )
                        if has_existing_avail:
                            av = (
                                existing_avail.to_pydatetime()
                                if isinstance(existing_avail, pd.Timestamp)
                                else existing_avail
                            )
                            resolved_avail.append(ensure_taipei_datetime(av, "available_at"))
                        else:
                            resolved_avail.append(
                                resolve_fundamental_available_at(
                                    pub_date, self._calendar, is_date_only=True
                                )
                            )
                    else:
                        pub_dt = ensure_taipei_datetime(
                            datetime.fromisoformat(stripped), "published_at"
                        )
                        resolved_pub.append(pub_dt)
                        if has_existing_avail:
                            av = (
                                existing_avail.to_pydatetime()
                                if isinstance(existing_avail, pd.Timestamp)
                                else existing_avail
                            )
                            resolved_avail.append(ensure_taipei_datetime(av, "available_at"))
                        else:
                            resolved_avail.append(
                                resolve_fundamental_available_at(pub_dt, self._calendar)
                            )
                elif isinstance(pub, date) and not isinstance(pub, datetime):
                    resolved_pub.append(datetime.combine(pub, time(0, 0, 0), tzinfo=TAIPEI_TZ))
                    if has_existing_avail:
                        av = (
                            existing_avail.to_pydatetime()
                            if isinstance(existing_avail, pd.Timestamp)
                            else existing_avail
                        )
                        resolved_avail.append(ensure_taipei_datetime(av, "available_at"))
                    else:
                        resolved_avail.append(
                            resolve_fundamental_available_at(pub, self._calendar, is_date_only=True)
                        )
                else:
                    pub_dt = ensure_taipei_datetime(
                        pub.to_pydatetime() if isinstance(pub, pd.Timestamp) else pub,
                        "published_at",
                    )
                    resolved_pub.append(pub_dt)
                    if has_existing_avail:
                        av = (
                            existing_avail.to_pydatetime()
                            if isinstance(existing_avail, pd.Timestamp)
                            else existing_avail
                        )
                        resolved_avail.append(ensure_taipei_datetime(av, "available_at"))
                    else:
                        resolved_avail.append(
                            resolve_fundamental_available_at(pub_dt, self._calendar)
                        )

            df["published_at"] = pd.Series(
                [pd.Timestamp(v) if v is not None else pd.NaT for v in resolved_pub],
                index=df.index,
                dtype=pd.DatetimeTZDtype(unit="us", tz=TAIPEI_TZ),
            )
            df["available_at"] = pd.Series(
                [pd.Timestamp(v) if v is not None else pd.NaT for v in resolved_avail],
                index=df.index,
                dtype=pd.DatetimeTZDtype(unit="us", tz=TAIPEI_TZ),
            )

        elif dataset == DatasetName.SECURITY_MASTER.value:
            if "available_at" not in df.columns:
                df["available_at"] = pd.Series(
                    pd.NaT,
                    index=df.index,
                    dtype=pd.DatetimeTZDtype(unit="us", tz=TAIPEI_TZ),
                )
            resolved_sm_avail: list[datetime | None] = []
            for row in df.itertuples(index=False):
                existing_avail = getattr(row, "available_at", None)
                if existing_avail is not None and not pd.isna(existing_avail):
                    av = (
                        existing_avail.to_pydatetime()
                        if isinstance(existing_avail, pd.Timestamp)
                        else existing_avail
                    )
                    resolved_sm_avail.append(ensure_taipei_datetime(av, "available_at"))
                    continue
                eff = getattr(row, "effective_date", None)
                if eff is None or pd.isna(eff):
                    resolved_sm_avail.append(None)
                else:
                    eff_day = eff.date() if isinstance(eff, datetime | pd.Timestamp) else eff
                    next_day = self._calendar.next_trading_day(eff_day)
                    resolved_sm_avail.append(self._calendar.market_open(next_day))
            df["available_at"] = pd.Series(
                [pd.Timestamp(v) if v is not None else pd.NaT for v in resolved_sm_avail],
                index=df.index,
                dtype=pd.DatetimeTZDtype(unit="us", tz=TAIPEI_TZ),
            )

        return normalize_dataframe_types(df, schema)

    def _evaluate_corporate_actions_coverage(
        self,
        daily_prices: pd.DataFrame,
        *,
        required_capabilities: Sequence[str] = FULL_CORPORATE_ACTION_CAPABILITIES,
        require_coverage: bool | None = None,
    ) -> tuple[dict[str, CoverageAssessment] | None, str]:
        """Evaluate corporate_actions coverage for every symbol in ``daily_prices``.

        Fixes AUDIT-1.2B-FINAL-004:
        - When ``require_coverage is True``: ALWAYS requires verified ``_coverage.json``.
        - When ``require_coverage is None`` (default): enforces coverage whenever
          ``_coverage.json`` exists, ``_watermarks.json`` exists, OR ``corporate_actions``
          has NEVER been fetched (``not has_ca_rows``) — preventing never-fetched corporate
          actions from silently producing ``VALID`` total returns.
        - When ``require_coverage is False``: explicit opt-out for pure synthetic fixtures.
        """
        ca_ds = DatasetName.CORPORATE_ACTIONS.value
        cov_records = self._storage.read_coverage(ca_ds, tier=StorageTier.PROCESSED)
        ca_wm = self._storage.read_watermarks(ca_ds, tier=StorageTier.PROCESSED)
        cov_sha = compute_coverage_sha256(cov_records)
        has_ca_rows = bool(self._storage.list_versions(ca_ds, tier=StorageTier.PROCESSED))

        if require_coverage is False and cov_records is None and not ca_wm:
            return None, cov_sha
        if require_coverage is None and cov_records is None and not ca_wm and has_ca_rows:
            return None, cov_sha

        assessments: dict[str, CoverageAssessment] = {}
        if daily_prices.empty:
            return assessments, cov_sha

        for sym, grp in daily_prices.groupby("symbol"):
            sym_str = str(sym).strip()
            valid_dates = [
                d.date() if isinstance(d, datetime | pd.Timestamp) else d
                for d in grp["date"].dropna().tolist()
            ]
            if not valid_dates:
                continue
            req_s, req_e = min(valid_dates), max(valid_dates)
            if cov_records is not None:
                assessments[sym_str] = evaluate_symbol_coverage(
                    cov_records,
                    dataset=ca_ds,
                    symbol=sym_str,
                    required_start=req_s,
                    required_end=req_e,
                    required_capabilities=required_capabilities,
                    has_legacy_rows_without_metadata=False,
                )
            else:
                has_legacy = has_ca_rows and (sym_str in ca_wm)
                assessments[sym_str] = evaluate_symbol_coverage(
                    None,
                    dataset=ca_ds,
                    symbol=sym_str,
                    required_start=req_s,
                    required_end=req_e,
                    required_capabilities=required_capabilities,
                    has_legacy_rows_without_metadata=has_legacy,
                )
        return assessments, cov_sha

    def build_total_return_prices(
        self,
        *,
        base_index: float = DEFAULT_TRI_BASE,
        incremental: bool = True,
        symbols: Sequence[str] | None = None,
        research_markets: Sequence[str] = DEFAULT_RESEARCH_MARKETS,
        source_version: str = "twquant_tri_v1",
        require_coverage: bool | None = None,
        strict_research_scope: bool = False,
        required_ca_capabilities: Sequence[str] = FULL_CORPORATE_ACTION_CAPABILITIES,
    ) -> SyncResult:
        """Compute and persist ``total_return_prices`` with atomic replacement & coverage gating.

        Fixes AUDIT-1.2B-FINAL-004 & AUDIT-1.2B-FINAL-008:
        - Enforces coverage whenever ``corporate_actions`` was never fetched or coverage is
          tracked (and unconditionally when ``require_coverage=True``).
        - Uses atomic ``storage.write()`` (NOT ``upsert_incremental()``) so full rebuilds
          completely remove obsolete/reclassified/deleted derived rows (including empty rebuilds),
          while partial-symbol rebuilds (``symbols=[...]``) replace only the requested symbols
          and preserve all other stored symbols untouched.
        """
        ds_name = DatasetName.TOTAL_RETURN_PRICES.value
        if not self._storage.list_versions(
            DatasetName.DAILY_PRICES.value, tier=StorageTier.PROCESSED
        ):
            raise ValueError("Cannot build total_return_prices: daily_prices is not stored")

        dp_rec = self._storage.get_version_record(
            DatasetName.DAILY_PRICES.value, tier=StorageTier.PROCESSED
        )
        daily_prices_all = self._storage.read(
            DatasetName.DAILY_PRICES.value, tier=StorageTier.PROCESSED
        )
        sym_scope: set[str] | None = (
            {str(s).strip() for s in symbols if str(s).strip()} if symbols is not None else None
        )
        if sym_scope is not None:
            daily_prices = daily_prices_all[
                daily_prices_all["symbol"].astype(str).str.strip().isin(sym_scope)
            ].copy()
        else:
            daily_prices = daily_prices_all

        ca_df: pd.DataFrame | None = None
        ca_ver: str | None = None
        if self._storage.list_versions(
            DatasetName.CORPORATE_ACTIONS.value, tier=StorageTier.PROCESSED
        ):
            ca_ver = self._storage.get_version_record(
                DatasetName.CORPORATE_ACTIONS.value, tier=StorageTier.PROCESSED
            ).version
            ca_df = self._storage.read(
                DatasetName.CORPORATE_ACTIONS.value, tier=StorageTier.PROCESSED
            )

        sm_ver: str | None = None
        if self._storage.list_versions(
            DatasetName.SECURITY_MASTER.value, tier=StorageTier.PROCESSED
        ):
            sm_ver = self._storage.get_version_record(
                DatasetName.SECURITY_MASTER.value, tier=StorageTier.PROCESSED
            ).version

        coverage_assessments, cov_sha = self._evaluate_corporate_actions_coverage(
            daily_prices,
            required_capabilities=required_ca_capabilities,
            require_coverage=require_coverage,
        )

        existing_tr_all: pd.DataFrame | None = None
        if self._storage.list_versions(ds_name, tier=StorageTier.PROCESSED):
            existing_tr_all = self._storage.read(ds_name, tier=StorageTier.PROCESSED)

        existing_tr_scope: pd.DataFrame | None = None
        if incremental and existing_tr_all is not None and not existing_tr_all.empty:
            if sym_scope is not None:
                existing_tr_scope = existing_tr_all[
                    existing_tr_all["symbol"].astype(str).str.strip().isin(sym_scope)
                ].copy()
            else:
                existing_tr_scope = existing_tr_all

        if existing_tr_scope is not None and not existing_tr_scope.empty:
            derived = compute_incremental_adjusted_and_total_return(
                existing_tr_scope,
                daily_prices,
                ca_df,
                base_index=base_index,
                research_markets=research_markets,
                require_eligibility_metadata=strict_research_scope,
                coverage_assessments=coverage_assessments,
            )
        else:
            derived = compute_adjusted_and_total_return_series(
                daily_prices,
                ca_df,
                base_index=base_index,
                research_markets=research_markets,
                require_eligibility_metadata=strict_research_scope,
                coverage_assessments=coverage_assessments,
            )

        schema = get_dataset_schema(ds_name)
        normalized_scope = normalize_dataframe_types(derived, schema)

        # Atomic replacement: full rebuild replaces entire dataset; partial rebuild replaces ONLY
        # requested symbols while preserving all symbols outside sym_scope untouched (FINAL-008).
        if sym_scope is not None and existing_tr_all is not None and not existing_tr_all.empty:
            preserved = existing_tr_all[
                ~existing_tr_all["symbol"].astype(str).str.strip().isin(sym_scope)
            ].copy()
            if preserved.empty:
                final_df = normalized_scope
            elif normalized_scope.empty:
                final_df = normalize_dataframe_types(preserved, schema)
            else:
                final_df = normalize_dataframe_types(
                    pd.concat([preserved, normalized_scope], ignore_index=True), schema
                )
        else:
            final_df = normalized_scope

        now_dt = datetime.now(tz=TAIPEI_TZ)
        unverified_syms = (
            sorted(
                s for s, a in coverage_assessments.items() if a.status != CoverageStatus.COMPLETE
            )
            if coverage_assessments is not None
            else []
        )
        meta: dict[str, Any] = {
            "source": "twquant_adjustments",
            "provider": "twquant_adjustments",
            "dataset": ds_name,
            "source_version": source_version,
            "tri_schema_version": TRI_SEGMENT_SCHEMA_VERSION,
            "fetched_at": now_dt.isoformat(),
            "base_index": base_index,
            "incremental": incremental,
            "partial_symbols": sorted(sym_scope) if sym_scope is not None else None,
            "research_markets": list(research_markets),
            "daily_prices_version": dp_rec.version,
            "corporate_actions_version": ca_ver,
            "security_master_version": sm_ver,
            "corporate_actions_coverage_sha256": cov_sha,
            "unverified_coverage_symbols": unverified_syms,
            "ingestion_status": "empty" if final_df.empty else "success",
        }
        # Idempotent atomic full replacement via storage.write(): skips writing only when BOTH
        # content SHA-256 and all dependency version metadata match the latest stored version.
        dep_keys = (
            "tri_schema_version",
            "daily_prices_version",
            "corporate_actions_version",
            "security_master_version",
            "corporate_actions_coverage_sha256",
            "research_markets",
            "base_index",
        )
        pkeys = resolve_primary_keys(ds_name, final_df.columns)
        new_sha = compute_dataframe_sha256(final_df, primary_keys=pkeys)
        existing_rec = (
            self._storage.get_version_record(ds_name, tier=StorageTier.PROCESSED)
            if self._storage.list_versions(ds_name, tier=StorageTier.PROCESSED)
            else None
        )
        if (
            existing_rec is not None
            and existing_rec.content_sha256 == new_sha
            and all(existing_rec.metadata.get(k) == meta.get(k) for k in dep_keys)
        ):
            proc_version = existing_rec.version
            proc_written = False
            proc_rows = existing_rec.row_count
        else:
            proc_version = self._storage.write(
                ds_name,
                final_df,
                metadata=meta,
                tier=StorageTier.PROCESSED,
                force_new_version=True,
            )
            proc_written = True
            proc_rows = len(final_df)

        return SyncResult(
            dataset=ds_name,
            source="twquant_adjustments",
            source_version=source_version,
            fetched_at=now_dt,
            rows_fetched=len(normalized_scope),
            raw_version="",
            raw_written=False,
            processed_version=proc_version,
            processed_written=proc_written,
            processed_rows=proc_rows,
            ingestion_status="empty" if final_df.empty else "success",
        )


def reclassify_dataset_market_eligibility(
    storage: ParquetDuckDBStorage,
    dataset: str | DatasetName,
    *,
    research_markets: Sequence[str] = DEFAULT_RESEARCH_MARKETS,
) -> UpsertOutcome:
    """Explicit migration path to backfill historical market & research_eligible metadata."""
    ds_name = DatasetName(dataset).value if isinstance(dataset, DatasetName) else str(dataset)
    if not storage.list_versions(ds_name, tier=StorageTier.PROCESSED):
        raise ValueError(f"Cannot reclassify {ds_name!r}: no processed versions exist")
    if not storage.list_versions(DatasetName.SECURITY_MASTER.value, tier=StorageTier.PROCESSED):
        raise ValueError("Cannot reclassify market eligibility: security_master is not stored")

    df = storage.read(ds_name, tier=StorageTier.PROCESSED)
    sec_master = storage.read(DatasetName.SECURITY_MASTER.value, tier=StorageTier.PROCESSED)
    rec = storage.get_version_record(ds_name, tier=StorageTier.PROCESSED)

    if ds_name == DatasetName.DAILY_PRICES.value:
        halts_df = (
            storage.read(DatasetName.TRADING_HALTS.value, tier=StorageTier.PROCESSED)
            if storage.list_versions(DatasetName.TRADING_HALTS.value, tier=StorageTier.PROCESSED)
            else None
        )
        reclassified = classify_daily_prices_eligibility(
            df, sec_master, trading_halts=halts_df, research_markets=research_markets
        )
    elif ds_name == DatasetName.VALUATIONS.value:
        reclassified = classify_valuations_eligibility(
            df, sec_master, research_markets=research_markets
        )
    else:
        raise ValueError(
            f"Unsupported dataset for market eligibility reclassification: {ds_name!r}"
        )

    new_meta = {
        **dict(rec.metadata),
        "reclassified_at": datetime.now(tz=TAIPEI_TZ).isoformat(timespec="seconds"),
        "research_markets": list(research_markets),
    }
    return storage.upsert_incremental(
        ds_name, reclassified, metadata=new_meta, tier=StorageTier.PROCESSED
    )


def migrate_total_return_prices_to_segmented(
    storage: ParquetDuckDBStorage,
    calendar: TaiwanTradingCalendar,
    *,
    provider: DataProvider | None = None,
    base_index: float = DEFAULT_TRI_BASE,
    research_markets: Sequence[str] = DEFAULT_RESEARCH_MARKETS,
    symbols: Sequence[str] | None = None,
    require_coverage: bool = True,
    strict_research_scope: bool = True,
) -> SyncResult:
    """Explicit migration/rebuild path upgrading legacy ``total_return_prices`` to segmented TRI.

    Performs an atomic full rebuild (or scoped partial rebuild when ``symbols`` is given)
    without modifying ``StorageTier.RAW`` or silently reinterpreting legacy tables in place.
    """
    from twquant.data.providers import InMemoryDataProvider

    dummy_provider = provider if provider is not None else InMemoryDataProvider({})
    pipeline = DataSyncPipeline(dummy_provider, storage, calendar)
    return pipeline.build_total_return_prices(
        base_index=base_index,
        incremental=False,
        symbols=symbols,
        research_markets=research_markets,
        require_coverage=require_coverage,
        strict_research_scope=strict_research_scope,
    )
