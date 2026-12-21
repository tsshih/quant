"""Idempotent incremental ingestion pipeline (Provider -> RAW -> PROCESSED + watermarks)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any

import numpy as np
import pandas as pd

from twquant.data.calendar import TaiwanTradingCalendar
from twquant.data.providers import evaluate_data_sources
from twquant.data.schemas import (
    DEFAULT_RESEARCH_MARKETS,
    DatasetName,
    StorageTier,
    TradingStatus,
    get_dataset_schema,
    normalize_dataframe_types,
    resolve_fundamental_available_at,
    sanitize_metadata_params,
)
from twquant.data.storage import ParquetDuckDBStorage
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

    allowed_markets = {str(m).upper() for m in research_markets}

    # Index security_master records by symbol sorted chronologically by effective_date
    sm_by_sym: dict[str, list[dict[str, Any]]] = {}
    if security_master is not None and not security_master.empty:
        sm_sorted = security_master.sort_values(by=["symbol", "effective_date"], kind="mergesort")
        for rec in sm_sorted.to_dict(orient="records"):
            sym = str(rec["symbol"]).strip()
            sm_by_sym.setdefault(sym, []).append(rec)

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

        sm_records = sm_by_sym.get(sym, [])
        if not sm_records:
            existing_mkt = (
                str(getattr(row, "market", "")).strip().upper()
                if has_existing_market and not pd.isna(getattr(row, "market", None))
                else ""
            )
            mkt = existing_mkt or "UNKNOWN"
            if mkt in allowed_markets:
                if ohlc_bad:
                    markets_out.append(mkt)
                    eligible_out.append(False)
                    exclusion_out.append("quarantined_invalid_ohlc")
                    quarantine_out.append("ohlc_sanity_violation")
                    status_out.append(cur_status)
                else:
                    markets_out.append(mkt)
                    eligible_out.append(True)
                    exclusion_out.append(None)
                    quarantine_out.append(None)
                    status_out.append(cur_status)
            else:
                markets_out.append(mkt)
                eligible_out.append(False)
                exclusion_out.append("unknown_market_membership")
                quarantine_out.append("out_of_scope_ohlc_anomaly" if ohlc_bad else None)
                status_out.append(cur_status)
            continue

        # Find latest matching historical interval in security_master for row_date
        matched: dict[str, Any] | None = None
        for rec in sm_records:
            eff = rec.get("effective_date")
            lst = rec.get("listing_date")
            delist = rec.get("delisting_date")
            eff_ok = eff is None or pd.isna(eff) or eff <= row_date
            lst_ok = lst is None or pd.isna(lst) or lst <= row_date
            delist_ok = delist is None or pd.isna(delist) or row_date < delist
            if eff_ok and lst_ok and delist_ok:
                matched = rec

        if matched is not None:
            mkt = str(matched.get("market") or "UNKNOWN").strip().upper()
            if mkt in allowed_markets:
                if ohlc_bad:
                    markets_out.append(mkt)
                    eligible_out.append(False)
                    exclusion_out.append("quarantined_invalid_ohlc")
                    quarantine_out.append("ohlc_sanity_violation")
                    status_out.append(cur_status)
                else:
                    markets_out.append(mkt)
                    eligible_out.append(True)
                    exclusion_out.append(None)
                    quarantine_out.append(None)
                    status_out.append(cur_status)
            else:
                markets_out.append(mkt)
                eligible_out.append(False)
                exclusion_out.append(f"out_of_research_scope_market:{mkt}")
                quarantine_out.append("out_of_scope_ohlc_anomaly" if ohlc_bad else None)
                status_out.append(cur_status)
            continue

        # Check if post-delisting relative to latest security_master record
        delist_dates = [
            rec["delisting_date"]
            for rec in sm_records
            if rec.get("delisting_date") is not None and not pd.isna(rec.get("delisting_date"))
        ]
        if delist_dates and row_date >= max(delist_dates):
            mkt = str(sm_records[-1].get("market") or "UNKNOWN").strip().upper()
            markets_out.append(mkt)
            eligible_out.append(False)
            exclusion_out.append("post_delisting_observation")
            quarantine_out.append("post_delisting_observation")
            status_out.append(TradingStatus.DELISTED.value)
            continue

        # Otherwise pre-listing observation with NO supporting historical market record:
        # DO NOT assume Emerging Market without evidence; classify market='UNKNOWN'.
        markets_out.append("UNKNOWN")
        eligible_out.append(False)
        exclusion_out.append("pre_listing_unverified_market")
        quarantine_out.append("pre_listing_ohlc_anomaly" if ohlc_bad else None)
        status_out.append(TradingStatus.NOT_LISTED.value)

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
        raw_df = self._provider.fetch(
            ds_name,
            start_date=start_date,
            end_date=end_date,
            symbols=symbols,
        )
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

        # Advance watermarks ONLY after processed write succeeds
        self._advance_watermarks(
            ds_name,
            processed_df,
            requested_end=end_date,
            requested_symbols=symbols,
            fetched_at=fetched_at,
            ingestion_status=ingestion_status,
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
                prev_str = watermarks.get(sym_str, {}).get("last_synced_date")
                prev_d = date.fromisoformat(str(prev_str)) if prev_str else None
                candidates = [d for d in (prev_d, max_d) if d is not None]
                new_d = max(candidates) if candidates else None
                watermarks[sym_str] = {
                    "last_synced_date": new_d.isoformat() if new_d else None,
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
