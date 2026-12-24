"""Canonical dataset names, schemas, primary keys, and PIT timestamp rules for TWQuant."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, tzinfo
from enum import StrEnum
from typing import Any

import pandas as pd

from twquant.domain import TAIPEI_TZ, Currency, ensure_taipei_datetime
from twquant.interfaces import TradingCalendar

MARKET_OPEN_TIME = time(9, 0, 0)
MARKET_CLOSE_TIME = time(13, 30, 0)

_SENSITIVE_KEY_TOKENS = ("token", "secret", "password", "passwd", "api_key", "apikey", "auth")


DEFAULT_RESEARCH_MARKETS: tuple[str, ...] = ("TWSE", "TPEX")


class TradingStatus(StrEnum):
    """Canonical daily trading status taxonomy (never infers suspension from missing rows)."""

    TRADING = "TRADING"
    SUSPENDED = "SUSPENDED"
    NO_TRADE = "NO_TRADE"
    NOT_LISTED = "NOT_LISTED"
    DELISTED = "DELISTED"
    UNKNOWN = "UNKNOWN"


class ListingAgeEligibility(StrEnum):
    """Evidence-based minimum listing age classification without fabricating IPO dates."""

    KNOWN_ELIGIBLE = "KNOWN_ELIGIBLE"
    KNOWN_INELIGIBLE = "KNOWN_INELIGIBLE"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class ListingAgeAssessment:
    """Result of evidence-based listing age evaluation at ``as_of_date``."""

    symbol: str
    as_of_date: date
    min_listing_days: int
    eligibility: ListingAgeEligibility
    official_listing_date: date | None
    observed_listed_sessions: int
    exact_listing_sessions: int | None


def assess_listing_age_eligibility(
    symbol: str,
    as_of_date: date,
    *,
    listing_date: date | None,
    observed_listed_sessions: int,
    min_listing_days: int,
    calendar: TradingCalendar | None = None,
) -> ListingAgeAssessment:
    """Classify listing-age eligibility using official listing_date or observed lower bound.

    Rules (never fabricates IPO dates or substitutes first price date as listing_date):
    - If ``listing_date`` is known: compute exact trading sessions (using ``calendar`` if
      provided, else calendar days) between ``listing_date`` and ``as_of_date`` ->
      ``KNOWN_ELIGIBLE`` if ``>= min_listing_days`` else ``KNOWN_INELIGIBLE``.
    - If ``listing_date`` is ``None`` (unavailable from official programmatic source):
      ``observed_listed_sessions`` acts strictly as a lower bound on true listing age.
      If ``observed_listed_sessions >= min_listing_days`` -> ``KNOWN_ELIGIBLE``;
      otherwise -> ``UNKNOWN`` (cannot prove ineligibility without official IPO date).
    """
    if min_listing_days < 0:
        raise ValueError(f"min_listing_days must be >= 0, got {min_listing_days}")
    if observed_listed_sessions < 0:
        raise ValueError(f"observed_listed_sessions must be >= 0, got {observed_listed_sessions}")

    if listing_date is not None and not pd.isna(listing_date):
        if listing_date > as_of_date:
            exact_sessions = 0
        elif calendar is not None:
            exact_sessions = len(calendar.trading_days(listing_date, as_of_date))
        else:
            exact_sessions = (as_of_date - listing_date).days
        elig = (
            ListingAgeEligibility.KNOWN_ELIGIBLE
            if exact_sessions >= min_listing_days
            else ListingAgeEligibility.KNOWN_INELIGIBLE
        )
        return ListingAgeAssessment(
            symbol=symbol,
            as_of_date=as_of_date,
            min_listing_days=min_listing_days,
            eligibility=elig,
            official_listing_date=listing_date,
            observed_listed_sessions=observed_listed_sessions,
            exact_listing_sessions=exact_sessions,
        )

    elig = (
        ListingAgeEligibility.KNOWN_ELIGIBLE
        if observed_listed_sessions >= min_listing_days
        else ListingAgeEligibility.UNKNOWN
    )
    return ListingAgeAssessment(
        symbol=symbol,
        as_of_date=as_of_date,
        min_listing_days=min_listing_days,
        eligibility=elig,
        official_listing_date=None,
        observed_listed_sessions=observed_listed_sessions,
        exact_listing_sessions=None,
    )


def sanitize_metadata_params(params: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return a copy of ``params`` with authentication/secret keys stripped."""
    if not params:
        return {}
    cleaned: dict[str, Any] = {}
    for key, val in params.items():
        key_lower = str(key).lower()
        if any(tok in key_lower for tok in _SENSITIVE_KEY_TOKENS):
            continue
        if isinstance(val, Mapping):
            cleaned[str(key)] = sanitize_metadata_params(val)
        elif isinstance(val, date | datetime):
            cleaned[str(key)] = val.isoformat()
        elif isinstance(val, list | tuple):
            cleaned[str(key)] = [
                v.isoformat() if isinstance(v, date | datetime) else v for v in val
            ]
        else:
            cleaned[str(key)] = val
    return cleaned


class DatasetName(StrEnum):
    """Canonical dataset identifiers across raw, processed, and cache tiers."""

    DAILY_PRICES = "daily_prices"
    TOTAL_RETURN_PRICES = "total_return_prices"
    SECURITY_MASTER = "security_master"
    CORPORATE_ACTIONS = "corporate_actions"
    FUNDAMENTALS = "fundamentals"
    VALUATIONS = "valuations"
    TRADING_CALENDAR = "trading_calendar"
    TRADING_HALTS = "trading_halts"


class StorageTier(StrEnum):
    """Local data storage tiers required by SPEC Section 6."""

    RAW = "raw"
    PROCESSED = "processed"
    CACHE = "cache"


@dataclass(frozen=True)
class DatasetSchema:
    """Schema metadata defining required columns, primary keys, and temporal columns."""

    name: DatasetName
    primary_keys: tuple[str, ...]
    required_columns: tuple[str, ...]
    date_columns: tuple[str, ...] = ()
    timestamp_columns: tuple[str, ...] = ()
    string_columns: tuple[str, ...] = ()
    int_columns: tuple[str, ...] = ()
    float_columns: tuple[str, ...] = ()
    bool_columns: tuple[str, ...] = ()


DATASET_SCHEMAS: dict[DatasetName, DatasetSchema] = {
    DatasetName.DAILY_PRICES: DatasetSchema(
        name=DatasetName.DAILY_PRICES,
        primary_keys=("date", "symbol"),
        required_columns=(
            "date",
            "symbol",
            "open",
            "high",
            "low",
            "close",
            "volume",
            "turnover",
            "available_at",
        ),
        date_columns=("date",),
        timestamp_columns=("available_at",),
        string_columns=(
            "symbol",
            "currency",
            "trading_status",
            "market",
            "exclusion_reason",
            "quarantine_reason",
        ),
        int_columns=("volume",),
        float_columns=("open", "high", "low", "close", "turnover", "limit_up", "limit_down"),
        bool_columns=("is_halted", "research_eligible"),
    ),
    DatasetName.TOTAL_RETURN_PRICES: DatasetSchema(
        name=DatasetName.TOTAL_RETURN_PRICES,
        primary_keys=("date", "symbol"),
        required_columns=("date", "symbol", "tr_close", "available_at"),
        date_columns=("date",),
        timestamp_columns=("available_at",),
        string_columns=(
            "symbol",
            "currency",
            "market",
            "adjustment_status",
            "applied_event_ids",
        ),
        int_columns=("tri_segment_id",),
        float_columns=(
            "raw_open",
            "raw_high",
            "raw_low",
            "raw_close",
            "share_adj_factor",
            "cum_share_factor",
            "cash_distribution",
            "adj_open",
            "adj_high",
            "adj_low",
            "adj_close",
            "daily_total_return",
            "total_return_index",
            "tr_open",
            "tr_open_entry",
            "tr_open_exit",
            "tr_close",
            "return_factor",
        ),
        bool_columns=("research_eligible", "is_adjustment_valid"),
    ),
    DatasetName.SECURITY_MASTER: DatasetSchema(
        name=DatasetName.SECURITY_MASTER,
        primary_keys=("symbol", "effective_date"),
        required_columns=(
            "symbol",
            "market",
            "security_type",
            "industry",
            "listing_date",
            "delisting_date",
            "effective_date",
            "available_at",
        ),
        date_columns=("listing_date", "delisting_date", "effective_date"),
        timestamp_columns=("available_at", "delisting_announced_at", "delisting_available_at"),
        string_columns=(
            "symbol",
            "name",
            "market",
            "security_type",
            "industry",
            "par_value_provenance",
        ),
        float_columns=("par_value_twd",),
        bool_columns=("is_synthetic",),
    ),
    DatasetName.CORPORATE_ACTIONS: DatasetSchema(
        name=DatasetName.CORPORATE_ACTIONS,
        primary_keys=("symbol", "ex_date", "action_type"),
        required_columns=(
            "symbol",
            "action_type",
            "ex_date",
            "payment_date",
            "cash_per_share",
            "share_ratio",
            "currency",
            "available_at",
        ),
        date_columns=("ex_date", "effective_date", "payment_date"),
        timestamp_columns=("announcement_at", "available_at"),
        string_columns=(
            "event_id",
            "symbol",
            "event_type",
            "action_type",
            "currency",
            "source",
            "source_event_id",
            "validation_status",
            "notes",
        ),
        int_columns=("revision",),
        float_columns=(
            "cash_per_old_share",
            "shares_after_per_old_share",
            "cash_per_share",
            "share_ratio",
        ),
    ),
    DatasetName.FUNDAMENTALS: DatasetSchema(
        name=DatasetName.FUNDAMENTALS,
        primary_keys=("symbol", "field", "period_end", "revision"),
        required_columns=(
            "symbol",
            "field",
            "period_end",
            "published_at",
            "available_at",
            "value",
            "revision",
        ),
        date_columns=("period_end",),
        timestamp_columns=("published_at", "available_at"),
        string_columns=("symbol", "field"),
        int_columns=("revision",),
        float_columns=("value",),
    ),
    DatasetName.VALUATIONS: DatasetSchema(
        name=DatasetName.VALUATIONS,
        primary_keys=("date", "symbol"),
        required_columns=("date", "symbol", "pe", "pb", "dividend_yield", "available_at"),
        date_columns=("date",),
        timestamp_columns=("available_at",),
        string_columns=(
            "symbol",
            "raw_pe",
            "raw_pb",
            "raw_dividend_yield",
            "pe_status",
            "pb_status",
            "dividend_yield_status",
            "market",
            "exclusion_reason",
            "source",
        ),
        float_columns=("pe", "pb", "dividend_yield"),
        bool_columns=("research_eligible",),
    ),
    DatasetName.TRADING_CALENDAR: DatasetSchema(
        name=DatasetName.TRADING_CALENDAR,
        primary_keys=("date",),
        required_columns=("date", "is_trading_day"),
        date_columns=("date",),
        string_columns=("market", "note"),
        bool_columns=("is_trading_day",),
    ),
    DatasetName.TRADING_HALTS: DatasetSchema(
        name=DatasetName.TRADING_HALTS,
        primary_keys=("symbol", "halt_start"),
        required_columns=("symbol", "halt_start", "halt_end", "reason", "source", "available_at"),
        date_columns=("halt_start", "halt_end"),
        timestamp_columns=("available_at",),
        string_columns=("symbol", "reason", "source"),
    ),
}


def get_dataset_schema(dataset: str | DatasetName) -> DatasetSchema | None:
    """Look up the canonical DatasetSchema if ``dataset`` is a standard TWQuant dataset."""
    try:
        key = DatasetName(dataset)
    except ValueError:
        return None
    return DATASET_SCHEMAS[key]


def resolve_primary_keys(
    dataset: str | DatasetName,
    columns: Sequence[str] | None = None,
) -> tuple[str, ...]:
    """Resolve physical storage & validation primary keys consistently across modules.

    Fixes AUDIT-1.2B-006: aligns ``storage.write``, ``storage.upsert_incremental``, and
    ``DataValidator`` on a single physical key contract:
    - For ``corporate_actions`` with versioned columns (``event_id`` and ``revision``),
      physical uniqueness is ``('event_id', 'revision', 'source')`` (or
      ``('event_id', 'revision')`` if ``source`` is absent), allowing multiple providers
      and historical PIT revisions to coexist in storage while economic deduplication is
      enforced deterministically via ``deduplicate_corporate_actions(df, as_of=as_of)``.
    - Legacy ``corporate_actions`` DataFrames lacking ``event_id``/``revision`` fall back
      to ``('symbol', 'ex_date', 'action_type')``.
    """
    schema = get_dataset_schema(dataset)
    if schema is None:
        return ()
    if schema.name == DatasetName.CORPORATE_ACTIONS:
        if columns is None:
            return ("event_id", "revision", "source")
        col_set = set(columns)
        if "event_id" in col_set and "revision" in col_set:
            return (
                ("event_id", "revision", "source")
                if "source" in col_set
                else ("event_id", "revision")
            )
    return schema.primary_keys


def resolve_fundamental_available_at(
    published_at: date | datetime | None,
    calendar: TradingCalendar,
    *,
    is_date_only: bool = False,
) -> datetime | None:
    """Resolve PIT ``available_at`` for a fundamental record per SPEC Section 6.

    Rules:
    - Unknown publication timestamp (``None`` / ``NaT``) returns ``None`` and MUST NEVER
      fall back to ``period_end``.
    - Date-only publication (``datetime.date`` or ``is_date_only=True``) becomes available
      at market open (09:00 Asia/Taipei) on the **next trading day**.
    - Timezone-aware ``datetime`` publication is normalized to Asia/Taipei.
    """
    if published_at is None or pd.isna(published_at):
        return None

    if isinstance(published_at, pd.Timestamp):
        if pd.isna(published_at):
            return None
        published_at = published_at.to_pydatetime()

    if isinstance(published_at, datetime):
        if is_date_only:
            next_day = calendar.next_trading_day(published_at.date())
            return datetime.combine(next_day, MARKET_OPEN_TIME, tzinfo=TAIPEI_TZ)
        return ensure_taipei_datetime(published_at, "published_at")

    if isinstance(published_at, date):
        next_day = calendar.next_trading_day(published_at)
        return datetime.combine(next_day, MARKET_OPEN_TIME, tzinfo=TAIPEI_TZ)

    raise TypeError(f"Unsupported published_at type: {type(published_at).__name__}")


def _to_date_or_none(value: object) -> date | None:
    if value is None or pd.isna(value):
        return None
    if isinstance(value, pd.Timestamp):
        return value.date()
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return pd.Timestamp(str(value)).date()


def normalize_timestamp_series(
    series: pd.Series,
    col_name: str,
    *,
    source_tz: tzinfo | None = None,
) -> pd.Series:
    """Normalize a timestamp Series to Asia/Taipei without silently assuming UTC.

    Timezone contract:
    - Unknown values (``None`` / ``NaT``) are preserved as ``pd.NaT`` in Asia/Taipei dtype.
    - Timezone-aware values (UTC, Asia/Taipei, or other offsets) are converted to Asia/Taipei.
    - Naive ``datetime`` / ``datetime64`` / strings WITHOUT timezone offset are REJECTED
      with ``ValueError`` unless the caller explicitly declares a provider ``source_tz``.
    - Date-only ``datetime.date`` objects are rejected on timestamp columns (date-only values
      must be resolved explicitly via ``resolve_fundamental_available_at`` or date columns).
    """
    target_dtype = pd.DatetimeTZDtype(unit="us", tz=TAIPEI_TZ)
    if series.empty or series.isna().all():
        return pd.Series(pd.NaT, index=series.index, dtype=target_dtype)

    if isinstance(series.dtype, pd.DatetimeTZDtype):
        return series.dt.tz_convert(TAIPEI_TZ)

    if pd.api.types.is_datetime64_any_dtype(series.dtype):
        if source_tz is None:
            raise ValueError(
                f"Timestamp column {col_name!r} must be timezone-aware, got naive {series.dtype} "
                "(naive timestamps are never silently interpreted as UTC)"
            )
        return series.dt.tz_localize(source_tz).dt.tz_convert(TAIPEI_TZ)

    normalized_values: list[pd.Timestamp | Any] = []
    for raw in series:
        if raw is None or pd.isna(raw):
            normalized_values.append(pd.NaT)
            continue
        if isinstance(raw, pd.Timestamp):
            if raw.tzinfo is None:
                if source_tz is None:
                    raise ValueError(
                        f"Timestamp column {col_name!r} must be timezone-aware, got naive "
                        f"Timestamp {raw!r} (never silently interpreted as UTC)"
                    )
                normalized_values.append(raw.tz_localize(source_tz).tz_convert(TAIPEI_TZ))
            else:
                normalized_values.append(raw.tz_convert(TAIPEI_TZ))
            continue
        if isinstance(raw, datetime):
            if raw.tzinfo is None or raw.utcoffset() is None:
                if source_tz is None:
                    raise ValueError(
                        f"Timestamp column {col_name!r} must be timezone-aware, got naive "
                        f"datetime {raw!r} (never silently interpreted as UTC)"
                    )
                normalized_values.append(
                    pd.Timestamp(raw.replace(tzinfo=source_tz)).tz_convert(TAIPEI_TZ)
                )
            else:
                normalized_values.append(pd.Timestamp(raw.astimezone(TAIPEI_TZ)))
            continue
        if isinstance(raw, date):
            raise ValueError(
                f"Timestamp column {col_name!r} received date-only value {raw!r}; "
                "must be timezone-aware datetime or resolved via calendar availability policy"
            )
        if isinstance(raw, str):
            text = raw.strip()
            if not text:
                normalized_values.append(pd.NaT)
                continue
            ts = pd.Timestamp(text)
            if ts.tzinfo is None:
                if source_tz is None:
                    raise ValueError(
                        f"Timestamp column {col_name!r} must be timezone-aware, got naive "
                        f"timestamp string {raw!r} (never silently interpreted as UTC)"
                    )
                normalized_values.append(ts.tz_localize(source_tz).tz_convert(TAIPEI_TZ))
            else:
                normalized_values.append(ts.tz_convert(TAIPEI_TZ))
            continue
        raise TypeError(
            f"Unsupported value type in timestamp column {col_name!r}: {type(raw).__name__}"
        )

    return pd.Series(normalized_values, index=series.index, dtype=target_dtype)


def normalize_dataframe_types(
    df: pd.DataFrame,
    schema: DatasetSchema | None,
    *,
    source_tz: tzinfo | None = None,
) -> pd.DataFrame:
    """Normalize date, Asia/Taipei timestamp, string, and numeric columns on read/write."""
    result = df.copy()
    if schema is None or result.empty:
        return result

    for col in schema.date_columns:
        if col in result.columns:
            result[col] = result[col].map(_to_date_or_none)

    for col in schema.timestamp_columns:
        if col in result.columns:
            result[col] = normalize_timestamp_series(result[col], col, source_tz=source_tz)

    for col in schema.string_columns:
        if col in result.columns:
            result[col] = result[col].map(
                lambda x: None if (x is None or pd.isna(x)) else str(x).strip()
            )

    for col in schema.int_columns:
        if col in result.columns and not result[col].isna().any():
            result[col] = result[col].astype("int64")

    for col in schema.float_columns:
        if col in result.columns:
            result[col] = pd.to_numeric(result[col], errors="coerce").astype("float64")

    for col in schema.bool_columns:
        if col in result.columns and not result[col].isna().any():
            result[col] = result[col].astype("bool")

    if "currency" in result.columns and result["currency"].isna().all():
        result["currency"] = Currency.TWD.value

    return result
