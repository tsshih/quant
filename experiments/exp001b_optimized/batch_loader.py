"""Batch Point-in-Time (PIT) panel loader for EXP001B.

Optimization principles:
- Reuses ONE persistent in-memory DuckDB connection per loader instance (vs ~3,600+
  ephemeral connections in the per-date EXP001 reference loop).
- Projects ONLY required columns from ONLY the 5 required datasets
  (``trading_calendar``, ``security_master``, ``daily_prices``, ``corporate_actions``,
  ``total_return_prices``), skipping unused ``valuations`` and ``fundamentals``.
- Caches immutable loaded panels keyed by exact dataset versions + coverage SHA-256
  fingerprint + research market scope (version-aware invalidation).
- Strictly preserves 100% PIT semantics:
  * Historical ``security_master`` resolution per date ``t`` using
    ``effective_date <= t`` and ``available_at <= market_close(t)``, masking future
    ``delisting_date > t`` unless explicitly announced ``<= market_close(t)``.
  * Detects late-arriving historical ``daily_prices``, late-arriving/revised
    ``corporate_actions``, ``NaT available_at``, or materialized ``total_return_prices``
    dependency mismatches, and marks exact ``(symbol, date)`` pairs that require
    exact per-date PIT recalculation rather than assuming latest data == historical PIT.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

import duckdb
import numpy as np
import pandas as pd

from twquant.data.adjustments import (
    INVALID_TRI_SEGMENT_ID,
    TRI_SEGMENT_SCHEMA_VERSION,
    PriceAdjustmentStatus,
)
from twquant.data.calendar import TaiwanTradingCalendar
from twquant.data.coverage import (
    FULL_CORPORATE_ACTION_CAPABILITIES,
    CoverageAssessment,
    CoverageRecord,
    compute_coverage_sha256,
    evaluate_symbol_coverage,
)
from twquant.data.schemas import DEFAULT_RESEARCH_MARKETS, DatasetName, StorageTier
from twquant.data.storage import ParquetDuckDBStorage
from twquant.domain import ensure_taipei_datetime

# Compact integer status codes for dense [T, S] total_return_prices panel
STATUS_ABSENT = 0
STATUS_VALID = 1
STATUS_MISSING_PRICE = 2
STATUS_MISSING_EX_DATE_PRICE = 3
STATUS_UNSUPPORTED_CA = 4
STATUS_INVALID_EVENT = 5
STATUS_UNVERIFIED_CA = 6
STATUS_OTHER_INVALID = 7

_STATUS_STR_TO_CODE: dict[str, int] = {
    PriceAdjustmentStatus.VALID.value: STATUS_VALID,
    PriceAdjustmentStatus.MISSING_PRICE.value: STATUS_MISSING_PRICE,
    PriceAdjustmentStatus.MISSING_EX_DATE_PRICE.value: STATUS_MISSING_EX_DATE_PRICE,
    PriceAdjustmentStatus.UNSUPPORTED_CORPORATE_ACTION.value: STATUS_UNSUPPORTED_CA,
    PriceAdjustmentStatus.INVALID_EVENT.value: STATUS_INVALID_EVENT,
    PriceAdjustmentStatus.UNVERIFIED_CORPORATE_ACTIONS.value: STATUS_UNVERIFIED_CA,
}


def _to_date(val: object) -> date:
    if isinstance(val, datetime | pd.Timestamp):
        return val.date()
    if isinstance(val, date):
        return val
    return pd.Timestamp(val).date()


def _to_taipei_dt(val: object) -> datetime | None:
    if val is None or pd.isna(val):
        return None
    dt_obj = val.to_pydatetime() if isinstance(val, pd.Timestamp) else val
    if not isinstance(dt_obj, datetime):
        return None
    return ensure_taipei_datetime(dt_obj, "available_at")


@dataclass
class BatchLoadTelemetry:
    """Instrumentation counters for batch loading verification."""

    duckdb_connections_created: int = 0
    sql_queries_executed: int = 0
    parquet_reads: int = 0
    cache_hits: int = 0
    cache_misses: int = 0


@dataclass(frozen=True)
class PITPanelBundle:
    """Immutable, version-checked dense ``[T, S]`` PIT panel bundle."""

    cache_key: tuple[object, ...]
    calendar: TaiwanTradingCalendar
    all_trading_days: tuple[date, ...]
    decision_dates: tuple[date, ...]
    decision_indices: np.ndarray  # int64 indices into all_trading_days
    symbols: tuple[str, ...]
    symbol_to_idx: dict[str, int]
    date_to_idx: dict[date, int]
    research_markets: tuple[str, ...]
    strict_research_scope: bool

    # Historical PIT security master resolved at every trading day t (as_of = market_close(t))
    active_common_mask: np.ndarray  # [T, S] bool
    excluded_non_common_mask: np.ndarray  # [T, S] bool
    out_of_market_mask: np.ndarray  # [T, S] bool
    pit_listing_date: np.ndarray  # [T, S] object (date | None)
    pit_market: np.ndarray  # [T, S] object (str | None)
    pit_security_type: np.ndarray  # [T, S] object (str | None)

    # Dense [T, S] research-eligible daily_prices panels
    px_present: np.ndarray  # [T, S] bool
    px_open: np.ndarray  # [T, S] float64
    px_close: np.ndarray  # [T, S] float64
    px_suspended: np.ndarray  # [T, S] bool (is_halted OR trading_status == 'SUSPENDED')

    # Dense [T, S] materialized total_return_prices panels
    has_total_return_dataset: bool
    materialized_tr_globally_compatible: bool
    tr_tri: np.ndarray  # [T, S] float64
    tr_open_entry: np.ndarray  # [T, S] float64
    tr_open_exit: np.ndarray  # [T, S] float64
    tr_status: np.ndarray  # [T, S] int8 (STATUS_*)
    tr_is_valid: np.ndarray  # [T, S] bool
    has_tri_segment_id: bool
    tr_segment_id: np.ndarray  # [T, S] int32 (-1 for invalid/absent, >= 0 for valid segments)

    # Per-step corporate action coverage: step_cov_ok[t, s] == covers_interval(days[t-1], days[t])
    has_ca_coverage_metadata: bool
    ca_coverage_records: tuple[CoverageRecord, ...]
    ca_coverage_by_symbol: dict[str, CoverageAssessment]
    step_cov_ok: np.ndarray  # [T, S] bool

    # Exact PIT dirty flags: True where (t, s) cannot trust materialized TRI and MUST use
    # exact per-(t, s) PIT recomputation (late prices, late/revised CA, NaT available_at, etc.)
    pit_tr_dirty: np.ndarray  # [T, S] bool
    pit_ca_late_for_labels: np.ndarray  # [T, S] bool

    # Compact raw tables retained for scalar fallback, diagnostics, and metadata
    security_master_df: pd.DataFrame
    daily_prices_df: pd.DataFrame
    corporate_actions_df: pd.DataFrame | None
    total_return_prices_df: pd.DataFrame | None
    data_versions: dict[str, dict[str, Any]]
    coverage_fingerprints: dict[str, str | None]
    telemetry: BatchLoadTelemetry = field(default_factory=BatchLoadTelemetry)


class BatchPITDataLoader:
    """Version-aware, single-connection DuckDB batch PIT loader."""

    def __init__(
        self,
        storage: ParquetDuckDBStorage,
        *,
        tier: StorageTier = StorageTier.PROCESSED,
    ) -> None:
        self._storage = storage
        self._tier = StorageTier(tier)
        self._conn: duckdb.DuckDBPyConnection | None = None
        self._cache: dict[tuple[object, ...], PITPanelBundle] = {}
        self.telemetry = BatchLoadTelemetry()

    def _get_conn(self) -> duckdb.DuckDBPyConnection:
        if self._conn is None:
            self._conn = duckdb.connect(":memory:")
            self._conn.execute("SET TimeZone = 'Asia/Taipei'")
            self.telemetry.duckdb_connections_created += 1
        return self._conn

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def _query_parquet(
        self,
        dataset: DatasetName,
        columns: Sequence[str] | None = None,
        where_sql: str | None = None,
        params: Sequence[Any] | None = None,
        order_by: str | None = None,
    ) -> pd.DataFrame:
        parquet_path = self._storage.resolve_parquet_path(dataset.value, tier=self._tier)
        col_sql = ", ".join(f'"{c}"' for c in columns) if columns else "*"
        sql = f"SELECT {col_sql} FROM read_parquet(?)"
        bind: list[Any] = [str(parquet_path)]
        if where_sql:
            sql += f" WHERE {where_sql}"
        if order_by:
            sql += f" ORDER BY {order_by}"
        if params:
            bind.extend(params)
        conn = self._get_conn()
        self.telemetry.sql_queries_executed += 1
        self.telemetry.parquet_reads += 1
        return conn.execute(sql, bind).df()

    def _has_dataset(self, dataset: DatasetName) -> bool:
        return bool(self._storage.list_versions(dataset.value, tier=self._tier))

    def _build_cache_key(
        self,
        *,
        start_date: date | None,
        end_date: date | None,
        research_markets: tuple[str, ...],
        strict_research_scope: bool,
        security_types: tuple[str, ...],
    ) -> tuple[object, ...]:
        versions: list[tuple[str, str | None]] = []
        for ds in (
            DatasetName.TRADING_CALENDAR,
            DatasetName.SECURITY_MASTER,
            DatasetName.DAILY_PRICES,
            DatasetName.CORPORATE_ACTIONS,
            DatasetName.TOTAL_RETURN_PRICES,
        ):
            ver = (
                self._storage.get_version_record(ds.value, tier=self._tier).version
                if self._has_dataset(ds)
                else None
            )
            versions.append((ds.value, ver))
        ca_cov = self._storage.read_coverage(DatasetName.CORPORATE_ACTIONS.value, tier=self._tier)
        cov_sha = compute_coverage_sha256(ca_cov) if ca_cov is not None else None
        return (
            tuple(versions),
            cov_sha,
            start_date,
            end_date,
            research_markets,
            strict_research_scope,
            security_types,
        )

    def load_panel(
        self,
        *,
        start_date: date | None = None,
        end_date: date | None = None,
        research_markets: Sequence[str] = DEFAULT_RESEARCH_MARKETS,
        strict_research_scope: bool = True,
        security_types: Sequence[str] = ("common_stock",),
        use_cache: bool = True,
    ) -> PITPanelBundle:
        """Load and validate dense ``[T, S]`` PIT panel bundle with version-aware caching."""
        norm_markets = tuple(sorted({str(m).strip().upper() for m in research_markets}))
        norm_types = tuple(sorted({str(t).strip().lower() for t in security_types}))

        cache_key = self._build_cache_key(
            start_date=start_date,
            end_date=end_date,
            research_markets=norm_markets,
            strict_research_scope=strict_research_scope,
            security_types=norm_types,
        )
        if use_cache and cache_key in self._cache:
            self.telemetry.cache_hits += 1
            return self._cache[cache_key]
        self.telemetry.cache_misses += 1

        # 1. Load trading calendar (projected to needed columns)
        cal_df = self._query_parquet(
            DatasetName.TRADING_CALENDAR,
            columns=("date", "is_trading_day"),
            order_by="date ASC",
        )
        calendar = TaiwanTradingCalendar.from_dataframe(cal_df)
        all_days = calendar.trading_days(
            _to_date(cal_df["date"].min()),
            _to_date(cal_df["date"].max()),
        )
        t_count = len(all_days)
        date_to_idx = {d: i for i, d in enumerate(all_days)}
        close_times = [calendar.market_close(d) for d in all_days]

        eff_start = start_date or all_days[0]
        eff_end = end_date or all_days[-1]
        decision_dates = calendar.trading_days(eff_start, eff_end)
        decision_indices = np.array([date_to_idx[d] for d in decision_dates], dtype=np.int64)

        # 2. Load security_master (projected)
        sm_cols_avail = set(
            self._storage.get_columns(DatasetName.SECURITY_MASTER.value, tier=self._tier)
        )
        sm_req = [
            "symbol",
            "name",
            "security_type",
            "market",
            "listing_date",
            "delisting_date",
            "effective_date",
            "available_at",
        ]
        for opt_c in ("delisting_available_at", "delisting_announced_at"):
            if opt_c in sm_cols_avail:
                sm_req.append(opt_c)
        sm_select = [c for c in sm_req if c in sm_cols_avail]
        sm_df = self._query_parquet(
            DatasetName.SECURITY_MASTER,
            columns=sm_select,
            order_by="symbol ASC, effective_date ASC",
        )
        if not sm_df.empty:
            sm_df["symbol"] = sm_df["symbol"].astype(str).str.strip()

        symbols = tuple(sorted(sm_df["symbol"].unique().tolist())) if not sm_df.empty else ()
        s_count = len(symbols)
        symbol_to_idx = {s: i for i, s in enumerate(symbols)}

        # 3. Resolve historical PIT security_master at every trading session t
        active_common_mask = np.zeros((t_count, s_count), dtype=bool)
        excluded_non_common_mask = np.zeros((t_count, s_count), dtype=bool)
        out_of_market_mask = np.zeros((t_count, s_count), dtype=bool)
        pit_listing_date = np.full((t_count, s_count), None, dtype=object)
        pit_market = np.full((t_count, s_count), None, dtype=object)
        pit_security_type = np.full((t_count, s_count), None, dtype=object)

        allowed_markets_set = set(norm_markets)
        allowed_types_set = set(norm_types)

        if not sm_df.empty and t_count > 0:
            for sym, grp in sm_df.groupby("symbol", sort=False):
                s_idx = symbol_to_idx[str(sym)]
                recs: list[tuple[date, datetime, date | None, date | None, str, str]] = []
                for row in grp.to_dict(orient="records"):
                    eff_raw = row.get("effective_date")
                    av_dt = _to_taipei_dt(row.get("available_at"))
                    if eff_raw is None or pd.isna(eff_raw) or av_dt is None:
                        continue
                    eff_d = _to_date(eff_raw)
                    list_raw = row.get("listing_date")
                    list_d = None if (list_raw is None or pd.isna(list_raw)) else _to_date(list_raw)
                    del_raw = row.get("delisting_date")
                    del_d = None if (del_raw is None or pd.isna(del_raw)) else _to_date(del_raw)
                    mkt = str(row.get("market") or "").strip().upper()
                    stype = str(row.get("security_type") or "").strip().lower()
                    recs.append((eff_d, av_dt, list_d, del_d, mkt, stype))
                if not recs:
                    continue
                recs.sort(key=lambda r: r[0])

                # Fast sweep over trading sessions t = 0..T-1
                # Typical symbol has 1-2 security_master rows -> O(T * k) is ~0.05ms/symbol
                for t_idx in range(t_count):
                    d_cur = all_days[t_idx]
                    as_of_cur = close_times[t_idx]
                    matched = None
                    for rec in recs:
                        if rec[0] <= d_cur and rec[1] <= as_of_cur:
                            matched = rec
                    if matched is None:
                        continue
                    _eff_d, _av_dt, list_d, del_d, mkt, stype = matched
                    # Survivorship-bias-free active membership filter (matches loader.py:123-129)
                    if list_d is not None and list_d > d_cur:
                        continue
                    if del_d is not None and del_d <= d_cur:
                        continue
                    pit_listing_date[t_idx, s_idx] = list_d
                    pit_market[t_idx, s_idx] = mkt
                    pit_security_type[t_idx, s_idx] = stype
                    if mkt not in allowed_markets_set:
                        out_of_market_mask[t_idx, s_idx] = True
                    elif stype not in allowed_types_set:
                        excluded_non_common_mask[t_idx, s_idx] = True
                    else:
                        active_common_mask[t_idx, s_idx] = True

        # 4. Load daily_prices (projected + predicate pushdown for strict research scope)
        dp_cols_avail = set(
            self._storage.get_columns(DatasetName.DAILY_PRICES.value, tier=self._tier)
        )
        if strict_research_scope and (
            "research_eligible" not in dp_cols_avail or "market" not in dp_cols_avail
        ):
            raise ValueError(
                "Dataset 'daily_prices' lacks required research-scope columns "
                "('research_eligible', 'market'); strict_research_scope cannot be bypassed"
            )
        dp_want = [
            "date",
            "symbol",
            "open",
            "high",
            "low",
            "close",
            "is_halted",
            "trading_status",
            "market",
            "research_eligible",
            "available_at",
        ]
        dp_select = [c for c in dp_want if c in dp_cols_avail]
        dp_clauses = ["available_at IS NOT NULL"]
        dp_params: list[Any] = []
        if "research_eligible" in dp_cols_avail:
            dp_clauses.append("research_eligible = TRUE")
        if "market" in dp_cols_avail and norm_markets:
            placeholders = ", ".join("?" for _ in norm_markets)
            dp_clauses.append(f"UPPER(market) IN ({placeholders})")
            dp_params.extend(norm_markets)
        dp_df = self._query_parquet(
            DatasetName.DAILY_PRICES,
            columns=dp_select,
            where_sql=" AND ".join(dp_clauses),
            params=dp_params,
            order_by="date ASC, symbol ASC",
        )

        px_present = np.zeros((t_count, s_count), dtype=bool)
        px_open = np.full((t_count, s_count), np.nan, dtype=np.float64)
        px_close = np.full((t_count, s_count), np.nan, dtype=np.float64)
        px_suspended = np.zeros((t_count, s_count), dtype=bool)
        pit_tr_dirty = np.zeros((t_count, s_count), dtype=bool)
        pit_ca_late_for_labels = np.zeros((t_count, s_count), dtype=bool)

        if not dp_df.empty:
            dp_df["symbol"] = dp_df["symbol"].astype(str).str.strip()
            dp_df["date"] = dp_df["date"].map(_to_date)
            d_indices = dp_df["date"].map(date_to_idx)
            s_indices = dp_df["symbol"].map(symbol_to_idx)
            valid_loc = d_indices.notna() & s_indices.notna()
            if valid_loc.any():
                sub_dp = dp_df[valid_loc]
                ti = d_indices[valid_loc].to_numpy(dtype=np.int64)
                si = s_indices[valid_loc].to_numpy(dtype=np.int64)
                px_present[ti, si] = True
                px_open[ti, si] = sub_dp["open"].to_numpy(dtype=np.float64)
                px_close[ti, si] = sub_dp["close"].to_numpy(dtype=np.float64)
                halted_arr = (
                    sub_dp["is_halted"].fillna(False).astype(bool).to_numpy()
                    if "is_halted" in sub_dp.columns
                    else np.zeros(len(sub_dp), dtype=bool)
                )
                status_susp = (
                    sub_dp["trading_status"].fillna("").astype(str).str.strip().str.upper()
                    == "SUSPENDED"
                    if "trading_status" in sub_dp.columns
                    else pd.Series(False, index=sub_dp.index)
                ).to_numpy(dtype=bool)
                px_suspended[ti, si] = halted_arr | status_susp

                # Detect late-arriving historical daily_prices (available_at > market_close(date)):
                # for any decision date t in [t_bar, t_avail - 1], bar was unavailable at close(t).
                av_series = pd.to_datetime(sub_dp["available_at"], utc=True)
                bar_close_utc = pd.Series([close_times[int(idx)] for idx in ti], index=sub_dp.index)
                bar_close_utc = pd.to_datetime(bar_close_utc, utc=True)
                late_mask = (av_series > bar_close_utc).to_numpy(dtype=bool)
                if late_mask.any():
                    for pos in np.flatnonzero(late_mask):
                        t_bar = int(ti[pos])
                        s_bar = int(si[pos])
                        av_dt = _to_taipei_dt(sub_dp["available_at"].iloc[pos])
                        if av_dt is None:
                            pit_tr_dirty[t_bar:, s_bar] = True
                            pit_ca_late_for_labels[t_bar:, s_bar] = True
                            continue
                        for t_k in range(t_bar, t_count):
                            if close_times[t_k] < av_dt:
                                pit_tr_dirty[t_k, s_bar] = True
                                pit_ca_late_for_labels[t_k, s_bar] = True
                            else:
                                break

        # 5. Load corporate_actions & coverage metadata
        has_ca = self._has_dataset(DatasetName.CORPORATE_ACTIONS)
        ca_df: pd.DataFrame | None = None
        if has_ca:
            ca_df = self._query_parquet(
                DatasetName.CORPORATE_ACTIONS,
                order_by="ex_date ASC, symbol ASC",
            )
            if not ca_df.empty:
                ca_df["symbol"] = ca_df["symbol"].astype(str).str.strip()
                if "ex_date" in ca_df.columns:
                    ca_df["ex_date"] = ca_df["ex_date"].map(
                        lambda x: None if (x is None or pd.isna(x)) else _to_date(x)
                    )
                if "effective_date" in ca_df.columns:
                    ca_df["effective_date"] = ca_df["effective_date"].map(
                        lambda x: None if (x is None or pd.isna(x)) else _to_date(x)
                    )

        ca_cov_list = self._storage.read_coverage(
            DatasetName.CORPORATE_ACTIONS.value, tier=self._tier
        )
        has_ca_cov_meta = ca_cov_list is not None or not has_ca
        ca_cov_tuple = tuple(ca_cov_list) if ca_cov_list is not None else ()
        cov_sha = compute_coverage_sha256(ca_cov_list) if ca_cov_list is not None else None

        ca_cov_by_sym: dict[str, CoverageAssessment] = {}
        step_cov_ok = np.ones((t_count, s_count), dtype=bool)
        if has_ca_cov_meta and t_count > 0:
            for sym in symbols:
                s_idx = symbol_to_idx[sym]
                assess = evaluate_symbol_coverage(
                    ca_cov_list,
                    dataset=DatasetName.CORPORATE_ACTIONS.value,
                    symbol=sym,
                    required_start=all_days[0],
                    required_end=all_days[-1],
                    required_capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
                    has_legacy_rows_without_metadata=False,
                )
                ca_cov_by_sym[sym] = assess
                step_cov_ok[0, s_idx] = assess.covers_date(all_days[0])
                for t_idx in range(1, t_count):
                    step_cov_ok[t_idx, s_idx] = assess.covers_interval(
                        all_days[t_idx - 1], all_days[t_idx]
                    )

        # Detect any late-arriving / revised / NaT corporate actions so affected (t, s) pairs
        # use exact PIT recomputation instead of materialized latest TRI!
        if ca_df is not None and not ca_df.empty:
            ex_col = "ex_date" if "ex_date" in ca_df.columns else "effective_date"
            for row in ca_df.to_dict(orient="records"):
                sym = str(row.get("symbol") or "").strip()
                s_idx_opt = symbol_to_idx.get(sym)
                if s_idx_opt is None:
                    continue
                ex_d = row.get(ex_col)
                if ex_d is None or pd.isna(ex_d):
                    continue
                ex_date_obj = _to_date(ex_d)
                av_dt = _to_taipei_dt(row.get("available_at"))
                # Find earliest trading day t_ex >= ex_date_obj
                t_ex = 0
                while t_ex < t_count and all_days[t_ex] < ex_date_obj:
                    t_ex += 1
                if t_ex >= t_count:
                    continue
                if av_dt is None:
                    # Unknown available_at: materialized TRI may be incompatible for all t >= t_ex
                    pit_tr_dirty[t_ex:, s_idx_opt] = True
                    pit_ca_late_for_labels[t_ex:, s_idx_opt] = True
                    continue
                if av_dt > close_times[t_ex]:
                    # Event/revision became available AFTER ex_date close -> for every t where
                    # close(t) < av_dt, materialized latest TRI leaks this late event/revision!
                    for t_k in range(t_ex, t_count):
                        if close_times[t_k] < av_dt:
                            pit_tr_dirty[t_k, s_idx_opt] = True
                            pit_ca_late_for_labels[t_k, s_idx_opt] = True
                        else:
                            break

        # 6. Load materialized total_return_prices and verify exact dependency compatibility
        has_tr = self._has_dataset(DatasetName.TOTAL_RETURN_PRICES)
        tr_df: pd.DataFrame | None = None
        tr_tri = np.full((t_count, s_count), np.nan, dtype=np.float64)
        tr_open_entry = np.full((t_count, s_count), np.nan, dtype=np.float64)
        tr_open_exit = np.full((t_count, s_count), np.nan, dtype=np.float64)
        tr_status = np.full((t_count, s_count), STATUS_ABSENT, dtype=np.int8)
        tr_is_valid = np.zeros((t_count, s_count), dtype=bool)
        tr_segment_id = np.full((t_count, s_count), INVALID_TRI_SEGMENT_ID, dtype=np.int32)
        has_tri_segment_id = False
        tr_globally_compat = False

        if has_tr:
            tr_rec = self._storage.get_version_record(
                DatasetName.TOTAL_RETURN_PRICES.value, tier=self._tier
            )
            tr_meta = tr_rec.metadata
            dp_ver = self._storage.get_version_record(
                DatasetName.DAILY_PRICES.value, tier=self._tier
            ).version
            sm_ver = self._storage.get_version_record(
                DatasetName.SECURITY_MASTER.value, tier=self._tier
            ).version
            ca_ver = (
                self._storage.get_version_record(
                    DatasetName.CORPORATE_ACTIONS.value, tier=self._tier
                ).version
                if has_ca
                else None
            )
            stored_mkts = tuple(
                sorted({str(m).strip().upper() for m in (tr_meta.get("research_markets") or ())})
            )
            tr_cols_avail = set(
                self._storage.get_columns(DatasetName.TOTAL_RETURN_PRICES.value, tier=self._tier)
            )
            has_tri_segment_id = "tri_segment_id" in tr_cols_avail
            if str(tr_meta.get("source") or "") == "twquant_adjustments":
                tr_globally_compat = (
                    has_tri_segment_id
                    and tr_meta.get("tri_schema_version") == TRI_SEGMENT_SCHEMA_VERSION
                    and tr_meta.get("daily_prices_version") == dp_ver
                    and tr_meta.get("security_master_version") == sm_ver
                    and tr_meta.get("corporate_actions_version") == ca_ver
                    and tr_meta.get("corporate_actions_coverage_sha256") == cov_sha
                    and stored_mkts == norm_markets
                )
            else:
                tr_globally_compat = True

            if not tr_globally_compat:
                pit_tr_dirty[:, :] = True

            if strict_research_scope and (
                "research_eligible" not in tr_cols_avail or "market" not in tr_cols_avail
            ):
                raise ValueError(
                    "Dataset 'total_return_prices' lacks required research-scope columns "
                    "('research_eligible', 'market')"
                )
            tr_want = [
                "date",
                "symbol",
                "total_return_index",
                "tr_open_entry",
                "tr_open_exit",
                "tr_open",
                "tri_segment_id",
                "adjustment_status",
                "is_adjustment_valid",
                "research_eligible",
                "market",
                "available_at",
            ]
            tr_select = [c for c in tr_want if c in tr_cols_avail]
            tr_clauses = ["available_at IS NOT NULL"]
            tr_params: list[Any] = []
            if "research_eligible" in tr_cols_avail:
                tr_clauses.append("research_eligible = TRUE")
            if "market" in tr_cols_avail and norm_markets:
                placeholders = ", ".join("?" for _ in norm_markets)
                tr_clauses.append(f"UPPER(market) IN ({placeholders})")
                tr_params.extend(norm_markets)
            tr_df = self._query_parquet(
                DatasetName.TOTAL_RETURN_PRICES,
                columns=tr_select,
                where_sql=" AND ".join(tr_clauses),
                params=tr_params,
                order_by="date ASC, symbol ASC",
            )
            if not tr_df.empty:
                tr_df["symbol"] = tr_df["symbol"].astype(str).str.strip()
                tr_df["date"] = tr_df["date"].map(_to_date)
                tdi = tr_df["date"].map(date_to_idx)
                tsi = tr_df["symbol"].map(symbol_to_idx)
                t_ok = tdi.notna() & tsi.notna()
                if t_ok.any():
                    sub_tr = tr_df[t_ok]
                    ti = tdi[t_ok].to_numpy(dtype=np.int64)
                    si = tsi[t_ok].to_numpy(dtype=np.int64)
                    tr_tri[ti, si] = sub_tr["total_return_index"].to_numpy(dtype=np.float64)
                    if "tr_open_entry" in sub_tr.columns:
                        tr_open_entry[ti, si] = sub_tr["tr_open_entry"].to_numpy(dtype=np.float64)
                    elif "tr_open" in sub_tr.columns:
                        tr_open_entry[ti, si] = sub_tr["tr_open"].to_numpy(dtype=np.float64)
                    if "tr_open_exit" in sub_tr.columns:
                        tr_open_exit[ti, si] = sub_tr["tr_open_exit"].to_numpy(dtype=np.float64)
                    status_strs = (
                        sub_tr["adjustment_status"]
                        .fillna("")
                        .astype(str)
                        .str.strip()
                        .str.upper()
                        .tolist()
                    )
                    tr_status[ti, si] = np.array(
                        [_STATUS_STR_TO_CODE.get(s, STATUS_OTHER_INVALID) for s in status_strs],
                        dtype=np.int8,
                    )
                    tr_is_valid[ti, si] = (
                        sub_tr["is_adjustment_valid"].fillna(False).astype(bool).to_numpy()
                        if "is_adjustment_valid" in sub_tr.columns
                        else (tr_status[ti, si] == STATUS_VALID)
                    )
                    if "tri_segment_id" in sub_tr.columns:
                        seg_vals = (
                            pd.to_numeric(sub_tr["tri_segment_id"], errors="coerce")
                            .fillna(INVALID_TRI_SEGMENT_ID)
                            .astype(np.int32)
                            .to_numpy()
                        )
                        tr_segment_id[ti, si] = seg_vals

        # 7. Record dataset versions & coverage fingerprints for reproducibility metadata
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
            if self._has_dataset(ds):
                rec = self._storage.get_version_record(ds.value, tier=self._tier)
                data_versions[ds.value] = {
                    "version": rec.version,
                    "row_count": rec.row_count,
                    "content_sha256": rec.content_sha256,
                    "created_at": rec.created_at,
                }
            cov_r = self._storage.read_coverage(ds.value, tier=self._tier)
            coverage_fingerprints[ds.value] = (
                compute_coverage_sha256(cov_r) if cov_r is not None else None
            )

        bundle = PITPanelBundle(
            cache_key=cache_key,
            calendar=calendar,
            all_trading_days=all_days,
            decision_dates=decision_dates,
            decision_indices=decision_indices,
            symbols=symbols,
            symbol_to_idx=symbol_to_idx,
            date_to_idx=date_to_idx,
            research_markets=norm_markets,
            strict_research_scope=strict_research_scope,
            active_common_mask=active_common_mask,
            excluded_non_common_mask=excluded_non_common_mask,
            out_of_market_mask=out_of_market_mask,
            pit_listing_date=pit_listing_date,
            pit_market=pit_market,
            pit_security_type=pit_security_type,
            px_present=px_present,
            px_open=px_open,
            px_close=px_close,
            px_suspended=px_suspended,
            has_total_return_dataset=has_tr,
            materialized_tr_globally_compatible=tr_globally_compat,
            tr_tri=tr_tri,
            tr_open_entry=tr_open_entry,
            tr_open_exit=tr_open_exit,
            tr_status=tr_status,
            tr_is_valid=tr_is_valid,
            has_tri_segment_id=has_tri_segment_id,
            tr_segment_id=tr_segment_id,
            has_ca_coverage_metadata=has_ca_cov_meta,
            ca_coverage_records=ca_cov_tuple,
            ca_coverage_by_symbol=ca_cov_by_sym,
            step_cov_ok=step_cov_ok,
            pit_tr_dirty=pit_tr_dirty,
            pit_ca_late_for_labels=pit_ca_late_for_labels,
            security_master_df=sm_df,
            daily_prices_df=dp_df,
            corporate_actions_df=ca_df,
            total_return_prices_df=tr_df,
            data_versions=data_versions,
            coverage_fingerprints=coverage_fingerprints,
            telemetry=self.telemetry,
        )
        if use_cache:
            self._cache[cache_key] = bundle
        return bundle
