"""Offline Point-in-Time MarketDataLoader backed by Parquet + DuckDB."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime

import pandas as pd

from twquant.data.calendar import TaiwanTradingCalendar
from twquant.data.schemas import DEFAULT_RESEARCH_MARKETS, DatasetName, StorageTier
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
    ) -> None:
        self._storage = storage
        self._calendar = calendar
        self._tier = StorageTier(tier)
        self._is_synthetic = is_synthetic
        self._research_markets = tuple(str(m).upper() for m in research_markets)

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

        actions: list[CorporateAction] = []
        for row in df.itertuples(index=False):
            avail = row.available_at
            avail_dt = avail.to_pydatetime() if isinstance(avail, pd.Timestamp) else avail
            pay_date = (
                None
                if (row.payment_date is None or pd.isna(row.payment_date))
                else row.payment_date
            )
            actions.append(
                CorporateAction(
                    symbol=str(row.symbol),
                    action_type=CorporateActionType(str(row.action_type)),
                    ex_date=row.ex_date,
                    payment_date=pay_date,
                    available_at=avail_dt.astimezone(TAIPEI_TZ),
                    cash_per_share=float(row.cash_per_share),
                    share_ratio=float(row.share_ratio),
                    currency=Currency(str(row.currency)),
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
            tr_prices = self._query_dated_pit_table(
                DatasetName.TOTAL_RETURN_PRICES, cutoff, min_date, max_date, empty_window
            )

        valuations: pd.DataFrame | None = None
        if self._has_dataset(DatasetName.VALUATIONS):
            valuations = self._query_dated_pit_table(
                DatasetName.VALUATIONS, cutoff, min_date, max_date, empty_window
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
        )

    def snapshot(self, as_of: datetime) -> MarketSnapshot:
        """Return a cross-sectional ``MarketSnapshot`` for ``as_of.date()``."""
        cutoff = ensure_taipei_datetime(as_of, "as_of")
        trading_day = cutoff.date()

        cols = self._require_columns(DatasetName.DAILY_PRICES, ("date", "available_at"))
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
        )
