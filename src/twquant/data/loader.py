"""Offline Point-in-Time MarketDataLoader backed by Parquet + DuckDB."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime

import pandas as pd

from twquant.data.adjustments import (
    DEFAULT_TRI_BASE,
    TRI_SEGMENT_SCHEMA_VERSION,
    compute_adjusted_and_total_return_series,
)
from twquant.data.calendar import TaiwanTradingCalendar
from twquant.data.corporate_actions import deduplicate_corporate_actions
from twquant.data.coverage import (
    FULL_CORPORATE_ACTION_CAPABILITIES,
    CoverageAssessment,
    compute_coverage_sha256,
    evaluate_symbol_coverage,
)
from twquant.data.schemas import (
    DEFAULT_RESEARCH_MARKETS,
    DatasetName,
    StorageTier,
    get_dataset_schema,
    normalize_dataframe_types,
)
from twquant.data.storage import ParquetDuckDBStorage
from twquant.domain import (
    TAIPEI_TZ,
    CorporateAction,
    CorporateActionType,
    Currency,
    MarketDataView,
    MarketSnapshot,
    ensure_taipei_datetime,
)
from twquant.logging import get_logger

_logger = get_logger("data.loader")


class PointInTimeDataLoader:
    """Offline loader strictly enforcing ``available_at <= as_of`` and PIT universe history.

    Implements ``twquant.interfaces.MarketDataLoader``.
    """

    def __init__(
        self,
        storage: ParquetDuckDBStorage,
        calendar: TaiwanTradingCalendar | None = None,
        *,
        tier: StorageTier = StorageTier.PROCESSED,
        is_synthetic: bool = False,
        research_markets: Sequence[str] = DEFAULT_RESEARCH_MARKETS,
        strict_research_scope: bool = False,
    ) -> None:
        self._storage = storage
        self._calendar = calendar
        self._tier = StorageTier(tier)
        self._is_synthetic = is_synthetic
        self._research_markets = tuple(str(m).upper() for m in research_markets)
        self._strict_research_scope = strict_research_scope
        # Per-instance bounded PIT cache keyed by dependency versions (no global state)
        self._pit_tr_cache: dict[tuple[object, ...], pd.DataFrame] = {}

    def _has_dataset(self, dataset: DatasetName) -> bool:
        return bool(self._storage.list_versions(dataset.value, tier=self._tier))

    def _require_columns(self, dataset: DatasetName, required: Sequence[str]) -> tuple[str, ...]:
        columns = self._storage.get_columns(dataset.value, tier=self._tier)
        missing = [col for col in required if col not in columns]
        if missing:
            raise ValueError(
                f"Dataset {dataset.value!r} in tier {self._tier.value!r} is missing required "
                f"PIT column(s) {missing}; validate and sync via DataSyncPipeline before loading"
            )
        return columns

    def _load_pit_security_master(self, as_of: datetime) -> pd.DataFrame | None:
        if not self._has_dataset(DatasetName.SECURITY_MASTER):
            return None

        self._require_columns(
            DatasetName.SECURITY_MASTER,
            ("symbol", "effective_date", "available_at", "listing_date", "delisting_date"),
        )
        df = self._storage.query_dataset(
            DatasetName.SECURITY_MASTER.value,
            where_sql=(
                "effective_date IS NOT NULL AND effective_date <= ? "
                "AND available_at IS NOT NULL AND available_at <= ?"
            ),
            params=[as_of.date(), as_of],
            order_by="symbol ASC, effective_date ASC",
            tier=self._tier,
        )
        if df.empty:
            return df

        # Latest effective record per symbol as of as_of (preserves historical industry).
        latest = df.drop_duplicates(subset=["symbol"], keep="last").reset_index(drop=True)

        as_of_date = as_of.date()

        # Survivorship-bias-free active membership filter:
        # - Exclude stocks whose known IPO listing_date is strictly in the future (> as_of_date).
        # - Retain stocks with unknown listing_date (None) with a diagnostic warning rather than
        #   silently producing an empty universe.
        # - Retain stocks delisted strictly AFTER as_of_date (delisting_date > as_of_date);
        #   on or after effective delisting_date (delisting_date <= as_of_date), exclude.
        unknown_listing_count = int(latest["listing_date"].isna().sum())
        if unknown_listing_count > 0:
            _logger.warning(
                "PIT security_master at %s contains %d symbol(s) with unknown listing_date; "
                "retained with listing_date=None for explicit downstream handling",
                as_of.isoformat(),
                unknown_listing_count,
            )

        listed_mask = latest["listing_date"].map(
            lambda d: d is None or pd.isna(d) or d <= as_of_date
        )
        not_yet_delisted_mask = latest["delisting_date"].map(
            lambda d: d is None or pd.isna(d) or d > as_of_date
        )
        active = latest[listed_mask & not_yet_delisted_mask].reset_index(drop=True)

        # Prevent future delisting_date look-ahead leakage (ISSUE-001):
        # Mask any delisting_date > as_of_date to None unless backed by an explicit
        # delisting announcement timestamp <= as_of.
        if not active.empty and "delisting_date" in active.columns:
            announce_col = next(
                (
                    c
                    for c in ("delisting_available_at", "delisting_announced_at")
                    if c in active.columns
                ),
                None,
            )
            masked_delist: list[date | None] = []
            for row in active.itertuples(index=False):
                delist = getattr(row, "delisting_date", None)
                if delist is None or pd.isna(delist):
                    masked_delist.append(None)
                    continue
                if delist <= as_of_date:
                    masked_delist.append(delist)
                    continue
                # delist > as_of_date: only expose if explicitly announced at or before as_of
                if announce_col is not None:
                    ann = getattr(row, announce_col, None)
                    if ann is not None and not pd.isna(ann):
                        ann_dt = ann.to_pydatetime() if isinstance(ann, pd.Timestamp) else ann
                        if ensure_taipei_datetime(ann_dt, announce_col) <= as_of:
                            masked_delist.append(delist)
                            continue
                masked_delist.append(None)
            active["delisting_date"] = masked_delist

        return active

    def _load_pit_fundamentals(self, as_of: datetime) -> pd.DataFrame | None:
        if not self._has_dataset(DatasetName.FUNDAMENTALS):
            return None

        self._require_columns(
            DatasetName.FUNDAMENTALS,
            ("symbol", "field", "period_end", "available_at", "revision"),
        )
        # Explicitly exclude NULL available_at (unknown publication dates) and future records.
        df = self._storage.query_dataset(
            DatasetName.FUNDAMENTALS.value,
            where_sql="available_at IS NOT NULL AND available_at <= ?",
            params=[as_of],
            order_by="symbol ASC, field ASC, period_end ASC, revision ASC",
            tier=self._tier,
        )
        if df.empty:
            return df

        # Retain latest known revision available at or before as_of (no future restatements).
        return df.drop_duplicates(
            subset=["symbol", "field", "period_end"], keep="last"
        ).reset_index(drop=True)

    def _load_pit_corporate_actions(
        self,
        as_of: datetime,
        *,
        ex_date_eq: date | None = None,
    ) -> tuple[CorporateAction, ...]:
        if not self._has_dataset(DatasetName.CORPORATE_ACTIONS):
            return ()

        self._require_columns(
            DatasetName.CORPORATE_ACTIONS,
            ("symbol", "action_type", "ex_date", "available_at"),
        )
        if ex_date_eq is not None:
            df = self._storage.query_dataset(
                DatasetName.CORPORATE_ACTIONS.value,
                where_sql="ex_date = ? AND available_at IS NOT NULL AND available_at <= ?",
                params=[ex_date_eq, as_of],
                order_by="ex_date ASC, symbol ASC",
                tier=self._tier,
            )
        else:
            df = self._storage.query_dataset(
                DatasetName.CORPORATE_ACTIONS.value,
                where_sql="available_at IS NOT NULL AND available_at <= ?",
                params=[as_of],
                order_by="ex_date ASC, symbol ASC",
                tier=self._tier,
            )
        if df.empty:
            return ()

        # Deduplicate multi-provider records and resolve latest PIT revision <= as_of
        df = deduplicate_corporate_actions(df, as_of=as_of)
        if df.empty:
            return ()

        actions: list[CorporateAction] = []
        for row in df.itertuples(index=False):
            avail = row.available_at
            avail_dt = avail.to_pydatetime() if isinstance(avail, pd.Timestamp) else avail
            pay_date = (
                None
                if (row.payment_date is None or pd.isna(row.payment_date))
                else row.payment_date
            )
            ann_raw = getattr(row, "announcement_at", None)
            ann_dt = (
                None
                if (ann_raw is None or pd.isna(ann_raw))
                else (
                    ann_raw.to_pydatetime() if isinstance(ann_raw, pd.Timestamp) else ann_raw
                ).astimezone(TAIPEI_TZ)
            )
            eff_raw = getattr(row, "effective_date", None)
            eff_d = None if (eff_raw is None or pd.isna(eff_raw)) else eff_raw
            cash_raw = getattr(row, "cash_per_share", None)
            cash_val = None if (cash_raw is None or pd.isna(cash_raw)) else float(cash_raw)
            ratio_raw = getattr(row, "share_ratio", None)
            ratio_val = None if (ratio_raw is None or pd.isna(ratio_raw)) else float(ratio_raw)
            act_type_str = str(getattr(row, "action_type", getattr(row, "event_type", "OTHER")))
            try:
                act_enum = CorporateActionType(act_type_str)
            except ValueError:
                act_enum = CorporateActionType.OTHER
            actions.append(
                CorporateAction(
                    symbol=str(row.symbol),
                    action_type=act_enum,
                    ex_date=row.ex_date,
                    payment_date=pay_date,
                    available_at=avail_dt.astimezone(TAIPEI_TZ),
                    cash_per_share=cash_val,
                    share_ratio=ratio_val,
                    currency=Currency(str(row.currency)),
                    event_id=getattr(row, "event_id", None),
                    announcement_at=ann_dt,
                    effective_date=eff_d,
                    source=getattr(row, "source", None),
                    source_event_id=getattr(row, "source_event_id", None),
                    revision=int(getattr(row, "revision", 0) or 0),
                    validation_status=str(getattr(row, "validation_status", "VERIFIED")),
                )
            )
        return tuple(actions)

    def _resolve_lookback_bounds(
        self,
        cutoff: datetime,
        lookback_days: int | None,
    ) -> tuple[date | None, date | None, bool]:
        """Resolve ``(min_date, max_date, empty_window)`` for market-session lookback.

        ``lookback_days=N`` is defined as the most recent ``N`` eligible market trading
        sessions available at ``cutoff`` (after-close includes today; pre-close/intraday,
        weekends, and holidays anchor on the prior trading session). Individual stock
        suspensions do not extend the market session window.
        """
        if lookback_days is None:
            return None, cutoff.date(), False
        if self._calendar is None:
            raise ValueError("TradingCalendar is required when lookback_days is specified")

        anchor_day = self._calendar.latest_available_trading_day(cutoff)
        if anchor_day is None:
            return None, None, True

        sessions = self._calendar.latest_trading_days(anchor_day, lookback_days)
        if not sessions:
            return None, None, True
        return sessions[0], anchor_day, False

    def _query_dated_pit_table(
        self,
        dataset: DatasetName,
        cutoff: datetime,
        min_date: date | None,
        max_date: date | None,
        empty_window: bool,
        *,
        enforce_research_scope: bool = False,
    ) -> pd.DataFrame:
        cols = self._require_columns(dataset, ("date", "available_at"))
        if empty_window or max_date is None:
            return self._storage.query_dataset(
                dataset.value,
                where_sql="1 = 0",
                tier=self._tier,
            )

        clauses: list[str] = []
        params: list[object] = []
        if min_date is not None:
            clauses.append("date >= ?")
            params.append(min_date)
        clauses.append("date <= ?")
        params.append(max_date)
        clauses.append("available_at IS NOT NULL AND available_at <= ?")
        params.append(cutoff)

        if enforce_research_scope:
            if self._strict_research_scope and (
                "research_eligible" not in cols or "market" not in cols
            ):
                raise ValueError(
                    f"Dataset {dataset.value!r} lacks required research-scope columns "
                    "('research_eligible', 'market'); legacy datasets cannot silently bypass "
                    "research-scope validation"
                )
            if "research_eligible" in cols:
                clauses.append("research_eligible = TRUE")
            if "market" in cols and self._research_markets:
                placeholders = ", ".join("?" for _ in self._research_markets)
                clauses.append(f"UPPER(market) IN ({placeholders})")
                params.extend(self._research_markets)

        return self._storage.query_dataset(
            dataset.value,
            where_sql=" AND ".join(clauses),
            params=params,
            order_by="date ASC, symbol ASC",
            tier=self._tier,
        )

    @staticmethod
    def _collect_max_available_at(
        cutoff: datetime,
        frames: Sequence[pd.DataFrame | None],
        actions: Sequence[CorporateAction],
    ) -> datetime:
        """Compute view.available_at across ALL included datasets (capped at as_of)."""
        candidates: list[datetime] = []
        for frame in frames:
            if frame is not None and not frame.empty and "available_at" in frame.columns:
                max_val = frame["available_at"].dropna().max()
                if max_val is not None and not pd.isna(max_val):
                    dt = max_val.to_pydatetime() if isinstance(max_val, pd.Timestamp) else max_val
                    candidates.append(ensure_taipei_datetime(dt, "available_at"))
        for action in actions:
            candidates.append(action.available_at)
        if not candidates:
            return cutoff
        return min(cutoff, max(candidates))

    def _is_materialized_tr_pit_compatible(
        self,
        cutoff: datetime,
        max_date: date | None,
    ) -> bool:
        """Check whether materialized ``total_return_prices`` is strictly PIT-safe at ``cutoff``.

        Returns False (forcing authoritative on-the-fly PIT calculation) whenever:
        - Materialized metadata does not match current ``daily_prices``, ``corporate_actions``,
          ``security_master``, ``corporate_actions_coverage_sha256``, or ``research_markets``.
        - ``corporate_actions`` contains ANY row with ``available_at IS NULL``.
        - ``corporate_actions`` contains ANY row with ``available_at > cutoff`` whose
          ``ex_date <= max_date`` (future revision or late-arriving event that may have
          contaminated a latest-version materialized table).
        - ``corporate_actions`` contains ANY late-arriving event whose ``available_at`` is
          after ``ex_date`` market close and ``ex_date <= max_date``.
        """
        if not self._has_dataset(DatasetName.TOTAL_RETURN_PRICES):
            return False

        tr_rec = self._storage.get_version_record(
            DatasetName.TOTAL_RETURN_PRICES.value, tier=self._tier
        )
        meta = tr_rec.metadata
        has_ca = self._has_dataset(DatasetName.CORPORATE_ACTIONS)

        if str(meta.get("source", "")) != "twquant_adjustments":
            if not has_ca:
                # Manually supplied non-derived table without corporate_actions dataset
                return True
            ca_check = self._storage.read(DatasetName.CORPORATE_ACTIONS.value, tier=self._tier)
            # Legacy P0/P1 fixture schema without ex_date uses materialized table; otherwise PIT
            return not ca_check.empty and "ex_date" not in ca_check.columns

        # For twquant_adjustments tables, ALWAYS verify ALL dependencies regardless of whether
        # corporate_actions exists (AUDIT-1.2B-FINAL-005).
        dp_ver = (
            self._storage.get_version_record(
                DatasetName.DAILY_PRICES.value, tier=self._tier
            ).version
            if self._has_dataset(DatasetName.DAILY_PRICES)
            else None
        )
        if meta.get("daily_prices_version") != dp_ver:
            return False

        sm_ver = (
            self._storage.get_version_record(
                DatasetName.SECURITY_MASTER.value, tier=self._tier
            ).version
            if self._has_dataset(DatasetName.SECURITY_MASTER)
            else None
        )
        if meta.get("security_master_version") != sm_ver:
            return False

        ca_ver = (
            self._storage.get_version_record(
                DatasetName.CORPORATE_ACTIONS.value, tier=self._tier
            ).version
            if has_ca
            else None
        )
        if meta.get("corporate_actions_version") != ca_ver:
            return False

        cov_records = self._storage.read_coverage(
            DatasetName.CORPORATE_ACTIONS.value, tier=self._tier
        )
        if meta.get("corporate_actions_coverage_sha256") != compute_coverage_sha256(cov_records):
            return False

        # Require segmented TRI schema for twquant_adjustments materialized tables (EXP002A.1):
        # never silently reinterpret legacy unsegmented datasets lacking tri_segment_id.
        tr_cols = set(
            self._storage.get_columns(DatasetName.TOTAL_RETURN_PRICES.value, tier=self._tier)
        )
        if (
            "tri_segment_id" not in tr_cols
            or meta.get("tri_schema_version") != TRI_SEGMENT_SCHEMA_VERSION
        ):
            return False

        stored_mkts = tuple(str(m).upper() for m in (meta.get("research_markets") or ()))
        if stored_mkts != self._research_markets:
            return False

        if max_date is None:
            return True

        # Check for late-arriving historical daily_prices rows (strictly before cutoff.date())
        # affecting <= max_date (today's not-yet-closed intraday bar is filtered by available_at)
        if self._has_dataset(DatasetName.DAILY_PRICES):
            dp_cols = self._storage.get_columns(DatasetName.DAILY_PRICES.value, tier=self._tier)
            if "date" in dp_cols and "available_at" in dp_cols:
                late_dp = self._storage.query_dataset(
                    DatasetName.DAILY_PRICES.value,
                    where_sql=(
                        "date <= ? AND date < ? AND (available_at IS NULL OR available_at > ?)"
                    ),
                    params=[max_date, cutoff.date(), cutoff],
                    tier=self._tier,
                )
                if not late_dp.empty:
                    return False

        if not has_ca:
            return True

        # Check for NaT available_at OR future revision / late event affecting <= max_date
        ca_all = self._storage.read(DatasetName.CORPORATE_ACTIONS.value, tier=self._tier)
        if ca_all.empty:
            return True
        if "ex_date" not in ca_all.columns:
            return True
        if "available_at" not in ca_all.columns or ca_all["available_at"].isna().any():
            return False

        for row in ca_all.itertuples(index=False):
            ex_d = getattr(row, "ex_date", None)
            if ex_d is None or pd.isna(ex_d):
                continue
            ex_date_obj = ex_d.date() if isinstance(ex_d, datetime | pd.Timestamp) else ex_d
            if ex_date_obj > max_date:
                continue
            raw_av = getattr(row, "available_at", None)
            if raw_av is None or pd.isna(raw_av):
                return False
            av_dt = ensure_taipei_datetime(
                raw_av.to_pydatetime() if isinstance(raw_av, pd.Timestamp) else raw_av,
                "available_at",
            )
            if av_dt > cutoff:
                return False
        return True

    def _compute_pit_total_return_prices(
        self,
        cutoff: datetime,
        min_date: date | None,
        max_date: date | None,
        empty_window: bool,
    ) -> pd.DataFrame:
        """Authoritative PIT calculation path for ``total_return_prices`` (AUDIT-1.2B-002)."""
        schema = get_dataset_schema(DatasetName.TOTAL_RETURN_PRICES)
        if empty_window or max_date is None:
            return normalize_dataframe_types(
                compute_adjusted_and_total_return_series(pd.DataFrame(), None),
                schema,
            )

        dp_ver = (
            self._storage.get_version_record(
                DatasetName.DAILY_PRICES.value, tier=self._tier
            ).version
            if self._has_dataset(DatasetName.DAILY_PRICES)
            else None
        )
        ca_ver = (
            self._storage.get_version_record(
                DatasetName.CORPORATE_ACTIONS.value, tier=self._tier
            ).version
            if self._has_dataset(DatasetName.CORPORATE_ACTIONS)
            else None
        )
        sm_ver = (
            self._storage.get_version_record(
                DatasetName.SECURITY_MASTER.value, tier=self._tier
            ).version
            if self._has_dataset(DatasetName.SECURITY_MASTER)
            else None
        )
        cov_records = self._storage.read_coverage(
            DatasetName.CORPORATE_ACTIONS.value, tier=self._tier
        )
        cov_sha = compute_coverage_sha256(cov_records)
        cache_key = (
            TRI_SEGMENT_SCHEMA_VERSION,
            int(cutoff.timestamp() * 1_000_000),
            min_date,
            max_date,
            dp_ver,
            ca_ver,
            sm_ver,
            cov_sha,
            self._research_markets,
            self._strict_research_scope,
        )
        cached = self._pit_tr_cache.get(cache_key)
        if cached is not None:
            return cached

        # 1. Select eligible raw daily_prices up to max_date with available_at <= cutoff
        hist_prices = self._query_dated_pit_table(
            DatasetName.DAILY_PRICES,
            cutoff,
            None,
            max_date,
            False,
            enforce_research_scope=True,
        )
        if hist_prices.empty:
            out = normalize_dataframe_types(
                compute_adjusted_and_total_return_series(hist_prices, None),
                schema,
            )
            return out

        # 2. Select corporate_actions available at cutoff
        ca_df: pd.DataFrame | None = None
        if self._has_dataset(DatasetName.CORPORATE_ACTIONS):
            ca_df = self._storage.query_dataset(
                DatasetName.CORPORATE_ACTIONS.value,
                where_sql="available_at IS NOT NULL AND available_at <= ?",
                params=[cutoff],
                order_by="ex_date ASC, symbol ASC",
                tier=self._tier,
            )

        # 3. Evaluate corporate action coverage readiness (consistent with sync.py FINAL-004):
        # enforce whenever coverage/watermarks exist OR corporate_actions was never fetched.
        coverage_assessments: dict[str, CoverageAssessment] | None = None
        ca_wm = self._storage.read_watermarks(DatasetName.CORPORATE_ACTIONS.value, tier=self._tier)
        has_ca_ds = self._has_dataset(DatasetName.CORPORATE_ACTIONS)
        if cov_records is not None or ca_wm or not has_ca_ds:
            coverage_assessments = {}
            for sym, grp in hist_prices.groupby("symbol"):
                sym_str = str(sym).strip()
                valid_d = [
                    d.date() if isinstance(d, datetime | pd.Timestamp) else d
                    for d in grp["date"].dropna().tolist()
                ]
                if not valid_d:
                    continue
                coverage_assessments[sym_str] = evaluate_symbol_coverage(
                    cov_records,
                    dataset=DatasetName.CORPORATE_ACTIONS.value,
                    symbol=sym_str,
                    required_start=min(valid_d),
                    required_end=max(valid_d),
                    required_capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
                    has_legacy_rows_without_metadata=has_ca_ds and (sym_str in ca_wm),
                )

        # 4. Authoritative pure PIT calculation
        base_idx = DEFAULT_TRI_BASE
        if self._has_dataset(DatasetName.TOTAL_RETURN_PRICES):
            meta_base = self._storage.get_version_record(
                DatasetName.TOTAL_RETURN_PRICES.value, tier=self._tier
            ).metadata.get("base_index")
            if meta_base is not None:
                base_idx = float(meta_base)

        derived = compute_adjusted_and_total_return_series(
            hist_prices,
            ca_df,
            base_index=base_idx,
            as_of=cutoff,
            research_markets=self._research_markets,
            require_eligibility_metadata=self._strict_research_scope,
            coverage_assessments=coverage_assessments,
        )
        if min_date is not None and not derived.empty:
            derived = derived[derived["date"] >= min_date].reset_index(drop=True)

        normalized = normalize_dataframe_types(derived, schema)
        if len(self._pit_tr_cache) >= 64:
            self._pit_tr_cache.clear()
        self._pit_tr_cache[cache_key] = normalized
        return normalized

    def view(
        self,
        as_of: datetime,
        *,
        lookback_days: int | None = None,
    ) -> MarketDataView:
        """Return a PIT-validated ``MarketDataView`` strictly capped at ``as_of``."""
        cutoff = ensure_taipei_datetime(as_of, "as_of")
        if lookback_days is not None and (isinstance(lookback_days, bool) or lookback_days <= 0):
            raise ValueError(f"lookback_days must be positive, got {lookback_days}")

        min_date, max_date, empty_window = self._resolve_lookback_bounds(cutoff, lookback_days)

        prices = self._query_dated_pit_table(
            DatasetName.DAILY_PRICES,
            cutoff,
            min_date,
            max_date,
            empty_window,
            enforce_research_scope=True,
        )

        tr_prices: pd.DataFrame | None = None
        if self._has_dataset(DatasetName.TOTAL_RETURN_PRICES):
            if self._is_materialized_tr_pit_compatible(cutoff, max_date):
                tr_prices = self._query_dated_pit_table(
                    DatasetName.TOTAL_RETURN_PRICES,
                    cutoff,
                    min_date,
                    max_date,
                    empty_window,
                    enforce_research_scope=True,
                )
            else:
                tr_prices = self._compute_pit_total_return_prices(
                    cutoff, min_date, max_date, empty_window
                )

        valuations: pd.DataFrame | None = None
        if self._has_dataset(DatasetName.VALUATIONS):
            valuations = self._query_dated_pit_table(
                DatasetName.VALUATIONS,
                cutoff,
                min_date,
                max_date,
                empty_window,
                enforce_research_scope=True,
            )

        fundamentals = self._load_pit_fundamentals(cutoff)
        security_master = self._load_pit_security_master(cutoff)
        corporate_actions = self._load_pit_corporate_actions(cutoff)

        latest_avail = self._collect_max_available_at(
            cutoff,
            (prices, tr_prices, fundamentals, valuations, security_master),
            corporate_actions,
        )

        return MarketDataView(
            as_of=cutoff,
            available_at=latest_avail,
            prices=prices,
            total_return_prices=tr_prices,
            fundamentals=fundamentals,
            valuations=valuations,
            security_master=security_master,
            corporate_actions=corporate_actions,
            currency=Currency.TWD,
            is_synthetic=self._is_synthetic,
            research_markets=self._research_markets,
            strict_research_scope=self._strict_research_scope,
        )

    def snapshot(self, as_of: datetime) -> MarketSnapshot:
        """Return a cross-sectional ``MarketSnapshot`` for ``as_of.date()``."""
        cutoff = ensure_taipei_datetime(as_of, "as_of")
        trading_day = cutoff.date()

        cols = self._require_columns(DatasetName.DAILY_PRICES, ("date", "available_at"))
        if self._strict_research_scope and (
            "research_eligible" not in cols or "market" not in cols
        ):
            raise ValueError(
                f"Dataset {DatasetName.DAILY_PRICES.value!r} lacks required research-scope "
                "columns ('research_eligible', 'market'); legacy datasets cannot silently bypass "
                "research-scope validation in snapshot()"
            )
        clauses = ["date = ?", "available_at IS NOT NULL AND available_at <= ?"]
        params: list[object] = [trading_day, cutoff]
        if "research_eligible" in cols:
            clauses.append("research_eligible = TRUE")
        if "market" in cols and self._research_markets:
            placeholders = ", ".join("?" for _ in self._research_markets)
            clauses.append(f"UPPER(market) IN ({placeholders})")
            params.extend(self._research_markets)

        day_prices = self._storage.query_dataset(
            DatasetName.DAILY_PRICES.value,
            where_sql=" AND ".join(clauses),
            params=params,
            order_by="symbol ASC",
            tier=self._tier,
        )
        if day_prices.empty:
            raise ValueError(
                f"No daily_prices available for trading_date={trading_day} "
                f"at as_of={cutoff.isoformat()}"
            )

        sec_master = self._load_pit_security_master(cutoff)
        if sec_master is not None and not sec_master.empty:
            meta_cols = [
                c
                for c in (
                    "symbol",
                    "market",
                    "security_type",
                    "industry",
                    "listing_date",
                    "delisting_date",
                )
                if c in sec_master.columns and (c == "symbol" or c not in day_prices.columns)
            ]
            bars = day_prices.merge(sec_master[meta_cols], on="symbol", how="left")
        else:
            bars = day_prices

        bars = bars.set_index("symbol")
        actions = self._load_pit_corporate_actions(cutoff, ex_date_eq=trading_day)
        latest_avail = self._collect_max_available_at(
            cutoff,
            (day_prices, sec_master),
            actions,
        )

        return MarketSnapshot(
            trading_date=trading_day,
            as_of=cutoff,
            available_at=latest_avail,
            bars=bars,
            currency=Currency.TWD,
            corporate_actions=actions,
            is_synthetic=self._is_synthetic,
            research_markets=self._research_markets,
            strict_research_scope=self._strict_research_scope,
        )
