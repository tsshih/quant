"""Pluggable Taiwan equity data providers, parsers, and verified source capability matrix.

All HTTP providers accept an injectable ``HttpClient`` so unit tests remain 100% offline.
Authentication tokens are never logged, persisted in metadata, or embedded in error URLs.
"""

from __future__ import annotations

import json
import logging
import math
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Protocol, runtime_checkable

import pandas as pd

from twquant.data.corporate_actions import (
    CorporateActionEventType,
    CorporateActionValidationStatus,
    classify_valuation_metric,
    compute_event_id,
    convert_stock_dividend_twd_to_share_ratio,
    format_raw_valuation_value,
    infer_split_ratio_from_reference_prices,
    normalize_corporate_actions_frame,
    parse_tw_par_value,
)
from twquant.data.coverage import FINMIND_CORPORATE_ACTION_CAPABILITIES
from twquant.data.schemas import (
    MARKET_OPEN_TIME,
    DatasetName,
    TradingStatus,
    get_dataset_schema,
    normalize_dataframe_types,
    sanitize_metadata_params,
)
from twquant.domain import TAIPEI_TZ, Currency

_RETRYABLE_HTTP_STATUS = frozenset({429, 500, 502, 503, 504})

# Official TWSE "no matching data" status strings (distinct from API/service errors)
_TWSE_EMPTY_STATUSES = frozenset(
    {
        "很抱歉，沒有符合條件的資料!",  # noqa: RUF001
        "很抱歉，沒有符合條件的資料！",  # noqa: RUF001
        "查詢日期大於今日，請重新查詢!",  # noqa: RUF001
        "查詢日期小於99年1月4日，請重新查詢!",  # noqa: RUF001
    }
)


class DataProviderError(RuntimeError):
    """Raised when a data provider fails to fetch or parse requested market data."""


@runtime_checkable
class HttpClient(Protocol):
    """Minimal injectable HTTP JSON client boundary for offline testability."""

    def get_json(
        self,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float = 30.0,
    ) -> Any: ...


def _redact_url_for_log(url: str, params: Mapping[str, str] | None) -> str:
    """Format URL + query parameters with all auth/secret parameters stripped."""
    if not params:
        return url
    safe_params = sanitize_metadata_params(params)
    if not safe_params:
        return url
    query = urllib.parse.urlencode(safe_params)
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}{query}"


class UrllibHttpClient:
    """Standard-library HTTP JSON client with bounded exponential backoff retry."""

    def __init__(
        self,
        *,
        user_agent: str = "TWQuant/0.1",
        max_retries: int = 3,
        backoff_base_sec: float = 1.0,
        max_backoff_sec: float = 16.0,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self._user_agent = user_agent
        self._max_retries = max(0, int(max_retries))
        self._backoff_base = max(0.0, float(backoff_base_sec))
        self._max_backoff = max(self._backoff_base, float(max_backoff_sec))
        self._sleep = sleep_fn

    def get_json(
        self,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float = 30.0,
    ) -> Any:
        full_url = url
        if params:
            query = urllib.parse.urlencode(params)
            sep = "&" if "?" in url else "?"
            full_url = f"{url}{sep}{query}"

        safe_url = _redact_url_for_log(url, params)
        req_headers = {"User-Agent": self._user_agent}
        if headers:
            req_headers.update(headers)

        last_exc: Exception | None = None
        for attempt in range(self._max_retries + 1):
            request = urllib.request.Request(full_url, headers=req_headers)
            try:
                with urllib.request.urlopen(request, timeout=timeout) as response:
                    raw_bytes = response.read()
                try:
                    return json.loads(raw_bytes.decode("utf-8"))
                except json.JSONDecodeError as exc:
                    raise DataProviderError(f"Invalid JSON payload from {safe_url}: {exc}") from exc
            except urllib.error.HTTPError as exc:
                last_exc = exc
                if exc.code in _RETRYABLE_HTTP_STATUS and attempt < self._max_retries:
                    delay = min(self._max_backoff, self._backoff_base * (2**attempt))
                    self._sleep(delay)
                    continue
                raise DataProviderError(
                    f"HTTP {exc.code} error for {safe_url}: {exc.reason}"
                ) from exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_exc = exc
                if attempt < self._max_retries:
                    delay = min(self._max_backoff, self._backoff_base * (2**attempt))
                    self._sleep(delay)
                    continue
                raise DataProviderError(f"Network request failed for {safe_url}: {exc}") from exc

        raise DataProviderError(f"HTTP request failed for {safe_url}: {last_exc}")


def parse_roc_date(raw: str) -> date:
    """Convert Taiwan ROC calendar date (e.g. ``'113/01/02'`` or ``'0920630'``) into ``date``."""
    if not isinstance(raw, str):
        raise ValueError(f"ROC date must be a string, got {type(raw).__name__}")
    cleaned = raw.strip().rstrip("*")
    if "/" in cleaned:
        parts = cleaned.split("/")
        if len(parts) != 3:
            raise ValueError(f"Invalid ROC date format: {raw!r} (expected YYY/MM/DD)")
        roc_year, month, day = (int(part) for part in parts)
        if roc_year <= 0:
            raise ValueError(f"ROC year must be positive, got {roc_year}")
        return date(roc_year + 1911, month, day)
    if len(cleaned) == 7 and cleaned.isdigit():
        roc_year = int(cleaned[:3])
        month = int(cleaned[3:5])
        day = int(cleaned[5:7])
        if roc_year <= 0:
            raise ValueError(f"ROC year must be positive, got {roc_year}")
        return date(roc_year + 1911, month, day)
    raise ValueError(f"Invalid ROC date format: {raw!r} (expected YYY/MM/DD or YYYMMDD)")


def parse_compact_gregorian_date(raw: Any) -> date | None:
    """Parse ``YYYYMMDD`` or ``YYYY-MM-DD`` or ``YYYMMDD`` into ``datetime.date`` or ``None``."""
    if raw is None or pd.isna(raw):
        return None
    cleaned = str(raw).strip()
    if not cleaned or cleaned in {"-", "--", "N/A"}:
        return None
    if len(cleaned) == 8 and cleaned.isdigit():
        return date(int(cleaned[:4]), int(cleaned[4:6]), int(cleaned[6:8]))
    if len(cleaned) == 7 and cleaned.isdigit():
        return parse_roc_date(cleaned)
    if "/" in cleaned:
        first = cleaned.split("/")[0]
        if len(first) <= 3:
            return parse_roc_date(cleaned)
        return date.fromisoformat(cleaned.replace("/", "-")[:10])
    return date.fromisoformat(cleaned[:10])


def parse_tw_number(raw: Any) -> float:
    """Parse Taiwan exchange numeric strings (with commas or missing markers) into float."""
    if raw is None or pd.isna(raw):
        return float("nan")
    if isinstance(raw, int | float) and not isinstance(raw, bool):
        return float(raw)
    cleaned = str(raw).strip().replace(",", "")
    if cleaned in {"", "--", "---", "X", "N/A", "nan", "None"}:
        return float("nan")
    try:
        return float(cleaned)
    except ValueError as exc:
        raise DataProviderError(f"Unable to parse Taiwan numeric field: {raw!r}") from exc


def _parse_volume_shares(raw: Any, *, multiplier: int = 1) -> int:
    """Parse share volume strictly, raising DataProviderError on invalid/NaN values."""
    val = parse_tw_number(raw)
    if not math.isfinite(val):
        raise DataProviderError(f"Invalid non-finite volume value: {raw!r}")
    if val < 0:
        raise DataProviderError(f"Negative volume value: {raw!r}")
    return round(val * multiplier)


def _empty_daily_prices_df() -> pd.DataFrame:
    return pd.DataFrame(
        columns=[
            "date",
            "symbol",
            "open",
            "high",
            "low",
            "close",
            "volume",
            "turnover",
            "is_halted",
            "trading_status",
            "currency",
        ]
    )


def _classify_bar_status(
    *,
    volume: int,
    open_p: float,
    close_p: float,
) -> tuple[bool, str, float]:
    """Return ``(is_halted, trading_status, normalized_close)`` without fabricating suspensions.

    - Active trading (``volume > 0``): ``(False, TRADING, close_p)``.
    - Zero volume with missing/zero OHLC (e.g. TWSE ``'--'`` or FinMind ``0.0`` on halt day
      such as 2888 on 2024-08-22): ``(True, UNKNOWN, NaN)`` (close=0.0 is normalized to NaN
      to avoid -100% phantom crash; formal suspension requires an exchange suspension notice).
    - Zero volume with positive reference close: ``(True, ZERO_VOLUME, close_p)``.
    """
    if volume > 0:
        return False, TradingStatus.TRADING.value, close_p
    open_missing = pd.isna(open_p) or open_p == 0.0
    close_missing = pd.isna(close_p) or close_p == 0.0
    if open_missing and close_missing:
        return True, TradingStatus.UNKNOWN.value, float("nan")
    if open_missing:
        return True, TradingStatus.NO_TRADE.value, close_p
    return False, TradingStatus.NO_TRADE.value, close_p


@dataclass(frozen=True)
class DataSourceAssessment:
    """Documented capabilities, limits, licensing, and gaps of a Taiwan data vendor.

    Explicitly separates ``vendor_available_datasets`` (what the external vendor offers)
    from ``implemented_datasets`` (what TWQuant's provider currently implements).
    """

    source: str
    docs_url: str
    endpoints: tuple[str, ...]
    auth_required: str
    verified_live: bool
    historical_range: str
    rate_limit: str
    license_notes: str
    vendor_available_datasets: tuple[str, ...]
    implemented_datasets: tuple[str, ...]
    known_gaps: tuple[str, ...]

    @property
    def supported_datasets(self) -> tuple[str, ...]:
        """Backward-compatible alias returning currently implemented datasets."""
        return self.implemented_datasets


def evaluate_data_sources() -> tuple[DataSourceAssessment, ...]:
    """Return verified evaluation of FinMind, TWSE, and TPEx per SPEC Section 6 & ISSUE-018."""
    return (
        DataSourceAssessment(
            source="finmind",
            docs_url="https://finmind.github.io/tutor/TaiwanMarket/Technical/",
            endpoints=("https://api.finmindtrade.com/api/v4/data",),
            auth_required="Optional API token (anonymous ~300 req/hr; free account 600 req/hr)",
            verified_live=True,
            historical_range=(
                "Daily prices & trading calendar verified live for 2024 (including 2024 delisted "
                "1701 & 2358, TPEx 6488, ETF 0050); long-history depth (2015+) varies by symbol "
                "and plan tier."
            ),
            rate_limit=(
                "Anonymous ~300 req/hr; free registered token 600 req/hr; higher quotas "
                "require paid Sponsor tiers."
            ),
            license_notes=(
                "FinMind Python client is Apache-2.0; underlying market data originates from "
                "TWSE/TPEx via FinMind Data Co. Free tier is for personal research only; "
                "commercial redistribution requires exchange/vendor licensing."
            ),
            vendor_available_datasets=(
                DatasetName.DAILY_PRICES.value,
                DatasetName.TRADING_CALENDAR.value,
                DatasetName.CORPORATE_ACTIONS.value,
                DatasetName.FUNDAMENTALS.value,
                DatasetName.VALUATIONS.value,
                DatasetName.SECURITY_MASTER.value,
            ),
            implemented_datasets=(
                DatasetName.DAILY_PRICES.value,
                DatasetName.TRADING_CALENDAR.value,
                DatasetName.CORPORATE_ACTIONS.value,
                DatasetName.FUNDAMENTALS.value,
                DatasetName.VALUATIONS.value,
                DatasetName.SECURITY_MASTER.value,
            ),
            known_gaps=(
                "TaiwanStockInfo 'date' is the current catalog snapshot date, NOT IPO listing_date "
                "(must supplement IPO & delisted metadata from official TWSE/TPEx endpoints).",
                "TaiwanStockPrice may include pre-IPO Emerging Market (興櫃) bars before official "
                "TWSE listing_date (verified live on 1563 before 2024-05-13).",
                "On zero-volume/suspended days (verified live on 2888 2024-08-22), FinMind encodes "
                "OHLC as 0.0 instead of '--'/NaN; provider normalizes 0.0 no-trade prices to NaN.",
                "TaiwanStockFinancialStatements exposes period_end ('date') rather than filing "
                "published_at timestamp; period_end MUST NOT be substituted for available_at.",
                "Delisted stock settlement proceeds, capital reduction details, and financial "
                "restatement history are incomplete on free endpoints.",
            ),
        ),
        DataSourceAssessment(
            source="twse",
            docs_url="https://openapi.twse.com.tw/",
            endpoints=(
                "https://www.twse.com.tw/exchangeReport/STOCK_DAY",
                "https://www.twse.com.tw/exchangeReport/FMTQIK",
                "https://openapi.twse.com.tw/v1/opendata/t187ap03_L",
                "https://openapi.twse.com.tw/v1/opendata/t187ap47_L",
                "https://openapi.twse.com.tw/v1/company/suspendListingCsvAndHtml",
            ),
            auth_required="None (public free JSON APIs)",
            verified_live=True,
            historical_range=(
                "STOCK_DAY & FMTQIK verified live across 2024 (including typhoon closures and "
                "2024 delisted stocks 1701, 2358); OpenAPI metadata provides current listed "
                "stocks, ETFs (with official listing_date), and historical delisted table."
            ),
            rate_limit=(
                "No formal published quota; aggressive polling triggers IP throttling / temporary "
                "blocks (recommended >= 3s delay between sequential requests)."
            ),
            license_notes=(
                "Official Taiwan Stock Exchange public data / Taiwan Open Government Data terms; "
                "commercial redistribution requires TWSE data feed licensing."
            ),
            vendor_available_datasets=(
                DatasetName.DAILY_PRICES.value,
                DatasetName.TRADING_CALENDAR.value,
                DatasetName.SECURITY_MASTER.value,
                DatasetName.VALUATIONS.value,
                DatasetName.CORPORATE_ACTIONS.value,
            ),
            implemented_datasets=(
                DatasetName.DAILY_PRICES.value,
                DatasetName.TRADING_CALENDAR.value,
                DatasetName.SECURITY_MASTER.value,
            ),
            known_gaps=(
                "Covers TWSE listed securities only (excludes TPEx OTC equities).",
                "suspendListingCsvAndHtml provides delisting_date & symbol but omits original "
                "IPO listing_date (kept as None, never fabricated).",
                "Historical multi-year trading suspension archive requires separate exchange "
                "announcements; OpenAPI TWTAWU exposes recent/active halts only.",
                "Does not directly supply consolidated PIT fundamental restatements.",
            ),
        ),
        DataSourceAssessment(
            source="tpex",
            docs_url="https://www.tpex.org.tw/openapi/",
            endpoints=(
                "https://www.tpex.org.tw/www/zh-tw/afterTrading/tradingStock",
                "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O",
            ),
            auth_required="None (public free JSON APIs)",
            verified_live=True,
            historical_range=(
                "Modern tradingStock JSON endpoint and mopsfin_t187ap03_O verified live for 2024 "
                "(e.g. 6488 GlobalWafers with exact DateOfListing=2015-09-25)."
            ),
            rate_limit=(
                "No formal published quota; rapid polling triggers throttling "
                "(recommended >= 3s delay between requests)."
            ),
            license_notes=(
                "Official Taipei Exchange public data; subject to TPEx data usage & "
                "redistribution policies."
            ),
            vendor_available_datasets=(
                DatasetName.DAILY_PRICES.value,
                DatasetName.SECURITY_MASTER.value,
                DatasetName.VALUATIONS.value,
                DatasetName.CORPORATE_ACTIONS.value,
            ),
            implemented_datasets=(
                DatasetName.DAILY_PRICES.value,
                DatasetName.SECURITY_MASTER.value,
            ),
            known_gaps=(
                "Covers TPEx OTC securities only (must be merged with TWSE for full universe).",
                "tradingStock reports volume in lots (張 = 1,000 shares) and turnover in thousand "
                "TWD (千元), introducing up to ~500 TWD rounding difference vs exact TWD turnover.",
                "mopsfin_t187ap03_O covers currently listed TPEx companies; historical delisted "
                "OTC companies require separate TPEx delisting bulletins.",
                "Does not directly supply consolidated PIT quarterly filing timestamps.",
            ),
        ),
    )


class FinMindProvider:
    """FinMind v4 REST API DataProvider with injectable HTTP client and safe empty handling."""

    BASE_URL = "https://api.finmindtrade.com/api/v4/data"

    _DATASET_MAP: Mapping[str, str] = {
        DatasetName.DAILY_PRICES.value: "TaiwanStockPrice",
        DatasetName.TRADING_CALENDAR.value: "TaiwanStockTradingDate",
        DatasetName.VALUATIONS.value: "TaiwanStockPER",
        DatasetName.CORPORATE_ACTIONS.value: "TaiwanStockDividend",
        DatasetName.SECURITY_MASTER.value: "TaiwanStockInfo",
        DatasetName.FUNDAMENTALS.value: "TaiwanStockFinancialStatements",
    }

    def __init__(
        self,
        *,
        token: str | None = None,
        http_client: HttpClient | None = None,
        min_request_interval_sec: float = 0.0,
        sleep_fn: Callable[[float], None] = time.sleep,
        par_values: Mapping[str, float | None] | None = None,
    ) -> None:
        self._token = token
        self._http = http_client if http_client is not None else UrllibHttpClient()
        self._min_interval = max(0.0, float(min_request_interval_sec))
        self._sleep = sleep_fn
        self._last_request_ts: float | None = None
        self._par_values: dict[str, float | None] = (
            {str(k).strip(): v for k, v in par_values.items()} if par_values is not None else {}
        )
        self._last_fetch_capabilities: tuple[str, ...] | None = None

    @property
    def name(self) -> str:
        return "finmind"

    @property
    def last_fetch_capabilities(self) -> tuple[str, ...] | None:
        """Exact capabilities verified on the most recent ``fetch()`` call."""
        return self._last_fetch_capabilities

    def _throttle(self) -> None:
        if self._min_interval <= 0.0:
            return
        now = time.monotonic()
        if self._last_request_ts is not None:
            elapsed = now - self._last_request_ts
            if elapsed < self._min_interval:
                self._sleep(self._min_interval - elapsed)
        self._last_request_ts = time.monotonic()

    def _request_rows(
        self,
        finmind_dataset: str,
        start_date: date,
        end_date: date | None,
        symbol: str | None = None,
    ) -> list[dict[str, Any]]:
        self._throttle()
        params: dict[str, str] = {
            "dataset": finmind_dataset,
            "start_date": start_date.isoformat(),
        }
        if end_date is not None:
            params["end_date"] = end_date.isoformat()
        if symbol is not None:
            params["data_id"] = symbol
        if self._token:
            params["token"] = self._token

        payload = self._http.get_json(self.BASE_URL, params=params)
        if not isinstance(payload, Mapping):
            raise DataProviderError(f"Unexpected FinMind response type: {type(payload).__name__}")
        status = payload.get("status")
        if status != 200:
            msg = payload.get("msg", "unknown error")
            raise DataProviderError(f"FinMind API error (status={status}): {msg}")
        rows = payload.get("data", [])
        if not isinstance(rows, list):
            raise DataProviderError("FinMind response 'data' field must be a list")
        return rows

    def fetch(
        self,
        dataset: str,
        start_date: date,
        end_date: date | None = None,
        symbols: Sequence[str] | None = None,
    ) -> pd.DataFrame:
        """Fetch raw FinMind records and normalize to TWQuant canonical columns.

        Semantics for ``symbols`` (ISSUE-011):
        - ``symbols is None``: fetch all symbols / market-wide dataset.
        - ``symbols == []`` (explicit empty sequence): return empty DataFrame with 0 HTTP calls.
        """
        if end_date is not None and end_date < start_date:
            raise ValueError(f"end_date ({end_date}) must be >= start_date ({start_date})")
        if dataset not in self._DATASET_MAP:
            raise DataProviderError(
                f"FinMindProvider does not support dataset {dataset!r}; "
                f"supported: {sorted(self._DATASET_MAP)}"
            )

        if symbols is not None and len(symbols) == 0:
            return self._empty_for_dataset(dataset)

        fm_dataset = self._DATASET_MAP[dataset]
        if dataset == DatasetName.TRADING_CALENDAR.value:
            all_rows = self._request_rows(fm_dataset, start_date, end_date, None)
            return self._parse_trading_calendar(all_rows, start_date, end_date)
        if dataset == DatasetName.CORPORATE_ACTIONS.value:
            return self._fetch_all_corporate_actions(start_date, end_date, symbols)

        target_symbols: Sequence[str | None] = tuple(symbols) if symbols is not None else (None,)
        all_rows = []
        for sym in target_symbols:
            all_rows.extend(self._request_rows(fm_dataset, start_date, end_date, sym))

        if dataset == DatasetName.DAILY_PRICES.value:
            return self._parse_daily_prices(all_rows)
        if dataset == DatasetName.VALUATIONS.value:
            return self._parse_valuations(all_rows)
        if dataset == DatasetName.FUNDAMENTALS.value:
            return self._parse_fundamentals(all_rows)
        return self._parse_security_master(all_rows)

    def _fetch_all_corporate_actions(
        self,
        start_date: date,
        end_date: date | None,
        symbols: Sequence[str] | None,
    ) -> pd.DataFrame:
        """Fetch FinMind dividends, splits/reverse-splits, and capital reductions.

        Fixes AUDIT-1.2B-009:
        - When ``symbols is None``, attempts all-market capital reduction fetch
          (``TaiwanStockCapitalReductionReferencePrice``) instead of silently skipping it.
          If FinMind rejects ``data_id=None`` (HTTP 400 on free tier), logs a warning and
          removes ``CAPITAL_REDUCTION`` from ``last_fetch_capabilities`` so ``DataCoverage``
          explicitly records ``PARTIAL`` instead of falsely asserting ``COMPLETE`` coverage.
        """
        logger = logging.getLogger(__name__)
        verified_caps = list(FINMIND_CORPORATE_ACTION_CAPABILITIES)

        target_symbols: Sequence[str | None] = tuple(symbols) if symbols is not None else (None,)
        div_rows: list[dict[str, Any]] = []
        for sym in target_symbols:
            div_rows.extend(self._request_rows("TaiwanStockDividend", start_date, end_date, sym))
        frames: list[pd.DataFrame] = [
            self._parse_dividends(div_rows, par_values=self._par_values or None)
        ]

        sym_filter = {str(s).strip() for s in symbols} if symbols is not None else None
        split_rows = self._request_rows("TaiwanStockSplitPrice", start_date, end_date, None)
        if sym_filter is not None:
            split_rows = [r for r in split_rows if str(r.get("stock_id", "")).strip() in sym_filter]
        if split_rows:
            frames.append(self._parse_splits(split_rows))

        cap_rows: list[dict[str, Any]] = []
        if symbols is not None:
            for sym in symbols:
                cap_rows.extend(
                    self._request_rows(
                        "TaiwanStockCapitalReductionReferencePrice", start_date, end_date, sym
                    )
                )
        else:
            try:
                cap_rows.extend(
                    self._request_rows(
                        "TaiwanStockCapitalReductionReferencePrice", start_date, end_date, None
                    )
                )
            except DataProviderError as exc:
                logger.warning(
                    "FinMind all-market TaiwanStockCapitalReductionReferencePrice unsupported "
                    "for symbols=None (%s); omitting CAPITAL_REDUCTION from verified capabilities",
                    exc,
                )
                verified_caps = [c for c in verified_caps if c != "CAPITAL_REDUCTION"]

        self._last_fetch_capabilities = tuple(verified_caps)
        if cap_rows:
            frames.append(self._parse_capital_reductions(cap_rows))

        non_empty = [f for f in frames if not f.empty]
        if not non_empty:
            return normalize_corporate_actions_frame(pd.DataFrame(), default_source=self.name)
        combined = pd.concat(non_empty, ignore_index=True)
        return normalize_dataframe_types(
            combined, get_dataset_schema(DatasetName.CORPORATE_ACTIONS)
        )

    @staticmethod
    def _empty_for_dataset(dataset: str) -> pd.DataFrame:
        if dataset == DatasetName.DAILY_PRICES.value:
            return _empty_daily_prices_df()
        schema = get_dataset_schema(dataset)
        if schema is not None:
            return pd.DataFrame(columns=list(schema.required_columns))
        return pd.DataFrame()

    @staticmethod
    def _parse_trading_calendar(
        rows: Sequence[Mapping[str, Any]],
        start_date: date,
        end_date: date | None,
    ) -> pd.DataFrame:
        trading_set: set[date] = set()
        for row in rows:
            raw_d = row.get("date")
            if raw_d:
                trading_set.add(date.fromisoformat(str(raw_d)[:10]))
        resolved_end = end_date if end_date is not None else (max(trading_set, default=start_date))
        return _build_calendar_frame(trading_set, start_date, resolved_end, market="TWSE")

    @staticmethod
    def _parse_daily_prices(rows: Sequence[Mapping[str, Any]]) -> pd.DataFrame:
        if not rows:
            return _empty_daily_prices_df()
        parsed: list[dict[str, Any]] = []
        for row in rows:
            try:
                vol = _parse_volume_shares(row["Trading_Volume"])
                turnover = parse_tw_number(row["Trading_money"])
                open_p = parse_tw_number(row["open"])
                high_p = parse_tw_number(row["max"])
                low_p = parse_tw_number(row["min"])
                close_p = parse_tw_number(row["close"])
                row_date = date.fromisoformat(str(row["date"])[:10])
                symbol = str(row["stock_id"]).strip()
            except KeyError as exc:
                raise DataProviderError(
                    f"FinMind daily_prices missing required field {exc}"
                ) from exc

            is_halted, status, norm_close = _classify_bar_status(
                volume=vol,
                open_p=open_p,
                close_p=close_p,
            )
            no_intraday = is_halted and (pd.isna(open_p) or open_p == 0.0)
            parsed.append(
                {
                    "date": row_date,
                    "symbol": symbol,
                    "open": float("nan") if no_intraday else open_p,
                    "high": float("nan") if no_intraday else high_p,
                    "low": float("nan") if no_intraday else low_p,
                    "close": norm_close,
                    "volume": vol,
                    "turnover": 0.0 if vol == 0 else turnover,
                    "is_halted": is_halted,
                    "trading_status": status,
                    "currency": Currency.TWD.value,
                }
            )
        return normalize_dataframe_types(
            pd.DataFrame(parsed), get_dataset_schema(DatasetName.DAILY_PRICES)
        )

    @staticmethod
    def _parse_valuations(rows: Sequence[Mapping[str, Any]]) -> pd.DataFrame:
        """Parse FinMind TaiwanStockPER preserving raw values and 7-state classifications."""
        cols = [
            "date",
            "symbol",
            "pe",
            "pb",
            "dividend_yield",
            "raw_pe",
            "raw_pb",
            "raw_dividend_yield",
            "pe_status",
            "pb_status",
            "dividend_yield_status",
            "source",
        ]
        if not rows:
            return pd.DataFrame(columns=cols)
        parsed: list[dict[str, Any]] = []
        for row in rows:
            raw_pe = row.get("PER")
            raw_pb = row.get("PBR")
            raw_dy = row.get("dividend_yield")
            pe_val, pe_status = classify_valuation_metric(raw_pe, metric="pe", source="finmind")
            pb_val, pb_status = classify_valuation_metric(raw_pb, metric="pb", source="finmind")
            dy_val, dy_status = classify_valuation_metric(
                raw_dy, metric="dividend_yield", source="finmind"
            )
            parsed.append(
                {
                    "date": date.fromisoformat(str(row["date"])[:10]),
                    "symbol": str(row["stock_id"]).strip(),
                    "pe": pe_val,
                    "pb": pb_val,
                    "dividend_yield": dy_val,
                    "raw_pe": format_raw_valuation_value(raw_pe),
                    "raw_pb": format_raw_valuation_value(raw_pb),
                    "raw_dividend_yield": format_raw_valuation_value(raw_dy),
                    "pe_status": pe_status,
                    "pb_status": pb_status,
                    "dividend_yield_status": dy_status,
                    "source": "finmind",
                }
            )
        return normalize_dataframe_types(
            pd.DataFrame(parsed, columns=cols), get_dataset_schema(DatasetName.VALUATIONS)
        )

    @staticmethod
    def _parse_announcement_ts(row: Mapping[str, Any]) -> datetime | None:
        ann_d = str(row.get("AnnouncementDate") or "").strip()
        if not ann_d or ann_d.lower() == "none":
            return None
        ann_t = str(row.get("AnnouncementTime") or "").strip()
        parsed_d = date.fromisoformat(ann_d[:10])
        if ann_t and ":" in ann_t:
            parts = ann_t.split(":")
            hh = int(parts[0])
            mm = int(parts[1]) if len(parts) > 1 else 0
            ss = int(parts[2]) if len(parts) > 2 else 0
            return datetime(
                parsed_d.year, parsed_d.month, parsed_d.day, hh, mm, ss, tzinfo=TAIPEI_TZ
            )
        return datetime(parsed_d.year, parsed_d.month, parsed_d.day, 0, 0, 0, tzinfo=TAIPEI_TZ)

    @staticmethod
    def _parse_dividends(
        rows: Sequence[Mapping[str, Any]],
        *,
        par_values: Mapping[str, float | None] | None = None,
    ) -> pd.DataFrame:
        """Parse FinMind TaiwanStockDividend into normalized corporate action rows.

        Fixes AUDIT-1.2B-009:
        - Preserves distinct ``CashExDividendTradingDate`` and ``StockExDividendTradingDate``;
          NEVER substitutes a cash ex-dividend date for a missing stock ex-rights date
          (pending/missing ex-dates are preserved explicitly as ``UNSUPPORTED_MISSING_TERMS``).
        - NEVER hardcodes a 10 TWD par-value assumption when converting Taiwan TWD stock
          dividends (``StockEarningsDistribution`` + ``StockStatutorySurplus``). Converts
          ONLY when authoritative ``par_value_twd`` is provided (via row field or
          ``par_values`` mapping, or later resolved against ``security_master`` in
          ``DataSyncPipeline``); otherwise preserves ``NaN`` with ``UNSUPPORTED_MISSING_TERMS``.
        """
        if not rows:
            return normalize_corporate_actions_frame(pd.DataFrame(), default_source="finmind")
        parsed: list[dict[str, Any]] = []
        for row in rows:
            sym = str(row["stock_id"]).strip()
            ann_dt = FinMindProvider._parse_announcement_ts(row)
            has_exact_ann_time = bool(str(row.get("AnnouncementTime") or "").strip())
            avail_ts: datetime | Any = (
                ann_dt if (ann_dt is not None and has_exact_ann_time) else pd.NaT
            )

            filing_raw = str(row.get("date") or "").strip()
            filing_d = date.fromisoformat(filing_raw[:10]) if len(filing_raw) >= 10 else None

            cash_earn = parse_tw_number(row.get("CashEarningsDistribution", 0.0))
            cash_surplus = parse_tw_number(row.get("CashStatutorySurplus", 0.0))
            total_cash = (0.0 if pd.isna(cash_earn) else float(cash_earn)) + (
                0.0 if pd.isna(cash_surplus) else float(cash_surplus)
            )
            cash_ex_raw = str(row.get("CashExDividendTradingDate") or "").strip()
            pay_raw = str(row.get("CashDividendPaymentDate") or "").strip()
            pay_d = date.fromisoformat(pay_raw[:10]) if len(pay_raw) >= 10 else None

            stock_earn = parse_tw_number(row.get("StockEarningsDistribution", 0.0))
            stock_surplus = parse_tw_number(row.get("StockStatutorySurplus", 0.0))
            total_stock_twd = (0.0 if pd.isna(stock_earn) else float(stock_earn)) + (
                0.0 if pd.isna(stock_surplus) else float(stock_surplus)
            )
            stock_ex_raw = str(row.get("StockExDividendTradingDate") or "").strip()
            year_tag = str(row.get("year") or "").strip()

            # Resolve authoritative par value if explicitly provided (never hardcoded 10.0)
            row_par = parse_tw_par_value(row.get("par_value_twd"))
            if row_par is None and par_values is not None:
                row_par = parse_tw_par_value(par_values.get(sym))

            # 1. Cash dividend (uses ONLY CashExDividendTradingDate)
            if total_cash > 0.0:
                if len(cash_ex_raw) >= 10:
                    ex_d = date.fromisoformat(cash_ex_raw[:10])
                    parsed.append(
                        {
                            "event_id": compute_event_id(
                                sym, CorporateActionEventType.CASH_DIVIDEND.value, ex_d
                            ),
                            "symbol": sym,
                            "event_type": CorporateActionEventType.CASH_DIVIDEND.value,
                            "action_type": CorporateActionEventType.CASH_DIVIDEND.value,
                            "announcement_at": ann_dt if ann_dt is not None else pd.NaT,
                            "available_at": avail_ts,
                            "effective_date": ex_d,
                            "ex_date": ex_d,
                            "payment_date": pay_d,
                            "cash_per_old_share": total_cash,
                            "shares_after_per_old_share": 1.0,
                            "cash_per_share": total_cash,
                            "share_ratio": 1.0,
                            "currency": Currency.TWD.value,
                            "source": "finmind",
                            "source_event_id": f"{sym}:{ex_d.isoformat()}:{year_tag}:cash",
                            "revision": 0,
                            "validation_status": CorporateActionValidationStatus.VERIFIED.value,
                            "notes": f"year={year_tag}" if year_tag else None,
                        }
                    )
                elif filing_d is not None:
                    # Preserve pending/incomplete event explicitly without fabricating ex_date
                    parsed.append(
                        {
                            "event_id": compute_event_id(
                                sym,
                                CorporateActionEventType.CASH_DIVIDEND.value,
                                filing_d,
                                source_event_id=f"{sym}:pending_cash:{filing_d.isoformat()}:{year_tag}",
                            ),
                            "symbol": sym,
                            "event_type": CorporateActionEventType.CASH_DIVIDEND.value,
                            "action_type": CorporateActionEventType.CASH_DIVIDEND.value,
                            "announcement_at": ann_dt if ann_dt is not None else pd.NaT,
                            "available_at": avail_ts,
                            "effective_date": filing_d,
                            "ex_date": filing_d,
                            "payment_date": pay_d,
                            "cash_per_old_share": float("nan"),
                            "shares_after_per_old_share": float("nan"),
                            "cash_per_share": float("nan"),
                            "share_ratio": float("nan"),
                            "currency": Currency.TWD.value,
                            "source": "finmind",
                            "source_event_id": (
                                f"{sym}:pending_cash:{filing_d.isoformat()}:{year_tag}"
                            ),
                            "revision": 0,
                            "validation_status": (
                                CorporateActionValidationStatus.UNSUPPORTED_MISSING_TERMS.value
                            ),
                            "notes": (
                                f"pending_or_missing_cash_ex_date;raw_cash_twd={total_cash}"
                                + (f";year={year_tag}" if year_tag else "")
                            ),
                        }
                    )

            # 2. Stock dividend (uses ONLY StockExDividendTradingDate; NEVER borrows cash_ex_raw)
            if total_stock_twd > 0.0:
                if len(stock_ex_raw) >= 10:
                    ex_d = date.fromisoformat(stock_ex_raw[:10])
                    share_ratio, val_status, conv_note = convert_stock_dividend_twd_to_share_ratio(
                        total_stock_twd, par_value_twd=row_par
                    )
                    parsed.append(
                        {
                            "event_id": compute_event_id(
                                sym, CorporateActionEventType.STOCK_DIVIDEND.value, ex_d
                            ),
                            "symbol": sym,
                            "event_type": CorporateActionEventType.STOCK_DIVIDEND.value,
                            "action_type": CorporateActionEventType.STOCK_DIVIDEND.value,
                            "announcement_at": ann_dt if ann_dt is not None else pd.NaT,
                            "available_at": avail_ts,
                            "effective_date": ex_d,
                            "ex_date": ex_d,
                            "payment_date": None,
                            "cash_per_old_share": 0.0
                            if val_status == CorporateActionValidationStatus.VERIFIED.value
                            else float("nan"),
                            "shares_after_per_old_share": share_ratio,
                            "cash_per_share": 0.0
                            if val_status == CorporateActionValidationStatus.VERIFIED.value
                            else float("nan"),
                            "share_ratio": share_ratio,
                            "currency": Currency.TWD.value,
                            "source": "finmind",
                            "source_event_id": f"{sym}:{ex_d.isoformat()}:{year_tag}:stock",
                            "revision": 0,
                            "validation_status": val_status,
                            "notes": conv_note + (f";year={year_tag}" if year_tag else ""),
                        }
                    )
                elif filing_d is not None:
                    # Missing StockExDividendTradingDate: NEVER borrow CashExDividendTradingDate!
                    parsed.append(
                        {
                            "event_id": compute_event_id(
                                sym,
                                CorporateActionEventType.STOCK_DIVIDEND.value,
                                filing_d,
                                source_event_id=f"{sym}:pending_stock:{filing_d.isoformat()}:{year_tag}",
                            ),
                            "symbol": sym,
                            "event_type": CorporateActionEventType.STOCK_DIVIDEND.value,
                            "action_type": CorporateActionEventType.STOCK_DIVIDEND.value,
                            "announcement_at": ann_dt if ann_dt is not None else pd.NaT,
                            "available_at": avail_ts,
                            "effective_date": filing_d,
                            "ex_date": filing_d,
                            "payment_date": None,
                            "cash_per_old_share": float("nan"),
                            "shares_after_per_old_share": float("nan"),
                            "cash_per_share": float("nan"),
                            "share_ratio": float("nan"),
                            "currency": Currency.TWD.value,
                            "source": "finmind",
                            "source_event_id": (
                                f"{sym}:pending_stock:{filing_d.isoformat()}:{year_tag}"
                            ),
                            "revision": 0,
                            "validation_status": (
                                CorporateActionValidationStatus.UNSUPPORTED_MISSING_TERMS.value
                            ),
                            "notes": (
                                f"pending_or_missing_stock_ex_date;raw_stock_twd={total_stock_twd}"
                                + (f";year={year_tag}" if year_tag else "")
                            ),
                        }
                    )

            # 3. Rights issue (uses ONLY StockExDividendTradingDate; NEVER borrows cash_ex_raw)
            cap_inc_shares = parse_tw_number(row.get("TotalNumberOfCashCapitalIncrease", 0.0))
            sub_rate = parse_tw_number(row.get("CashIncreaseSubscriptionRate", 0.0))
            sub_price = parse_tw_number(row.get("CashIncreaseSubscriptionpRrice", 0.0))
            has_rights_issue = (not pd.isna(cap_inc_shares) and float(cap_inc_shares) > 0.0) or (
                not pd.isna(sub_rate) and float(sub_rate) > 0.0
            )
            if has_rights_issue:
                if len(stock_ex_raw) >= 10:
                    ex_d = date.fromisoformat(stock_ex_raw[:10])
                    parsed.append(
                        {
                            "event_id": compute_event_id(
                                sym, CorporateActionEventType.RIGHTS_ISSUE.value, ex_d
                            ),
                            "symbol": sym,
                            "event_type": CorporateActionEventType.RIGHTS_ISSUE.value,
                            "action_type": CorporateActionEventType.RIGHTS_ISSUE.value,
                            "announcement_at": ann_dt if ann_dt is not None else pd.NaT,
                            "available_at": avail_ts,
                            "effective_date": ex_d,
                            "ex_date": ex_d,
                            "payment_date": None,
                            "cash_per_old_share": float("nan"),
                            "shares_after_per_old_share": float("nan"),
                            "cash_per_share": float("nan"),
                            "share_ratio": float("nan"),
                            "currency": Currency.TWD.value,
                            "source": "finmind",
                            "source_event_id": f"{sym}:{ex_d.isoformat()}:{year_tag}:rights",
                            "revision": 0,
                            "validation_status": (
                                CorporateActionValidationStatus.UNSUPPORTED_EVENT_TYPE.value
                            ),
                            "notes": (
                                f"rights_issue;sub_rate={sub_rate};sub_price={sub_price};"
                                f"total_new_shares={cap_inc_shares}"
                            ),
                        }
                    )
                elif filing_d is not None:
                    parsed.append(
                        {
                            "event_id": compute_event_id(
                                sym,
                                CorporateActionEventType.RIGHTS_ISSUE.value,
                                filing_d,
                                source_event_id=f"{sym}:pending_rights:{filing_d.isoformat()}:{year_tag}",
                            ),
                            "symbol": sym,
                            "event_type": CorporateActionEventType.RIGHTS_ISSUE.value,
                            "action_type": CorporateActionEventType.RIGHTS_ISSUE.value,
                            "announcement_at": ann_dt if ann_dt is not None else pd.NaT,
                            "available_at": avail_ts,
                            "effective_date": filing_d,
                            "ex_date": filing_d,
                            "payment_date": None,
                            "cash_per_old_share": float("nan"),
                            "shares_after_per_old_share": float("nan"),
                            "cash_per_share": float("nan"),
                            "share_ratio": float("nan"),
                            "currency": Currency.TWD.value,
                            "source": "finmind",
                            "source_event_id": (
                                f"{sym}:pending_rights:{filing_d.isoformat()}:{year_tag}"
                            ),
                            "revision": 0,
                            "validation_status": (
                                CorporateActionValidationStatus.UNSUPPORTED_MISSING_TERMS.value
                            ),
                            "notes": (
                                f"pending_or_missing_rights_ex_date;sub_rate={sub_rate};"
                                f"sub_price={sub_price};total_new_shares={cap_inc_shares}"
                            ),
                        }
                    )

        if not parsed:
            return normalize_corporate_actions_frame(pd.DataFrame(), default_source="finmind")
        return normalize_dataframe_types(
            normalize_corporate_actions_frame(pd.DataFrame(parsed), default_source="finmind"),
            get_dataset_schema(DatasetName.CORPORATE_ACTIONS),
        )

    @staticmethod
    def _parse_splits(rows: Sequence[Mapping[str, Any]]) -> pd.DataFrame:
        """Parse FinMind TaiwanStockSplitPrice (ETF splits, reverse splits, par-value splits)."""
        if not rows:
            return normalize_corporate_actions_frame(pd.DataFrame(), default_source="finmind")
        parsed: list[dict[str, Any]] = []
        for row in rows:
            sym = str(row["stock_id"]).strip()
            ex_d = date.fromisoformat(str(row["date"])[:10])
            raw_type = str(row.get("type") or "").strip()
            before_p = parse_tw_number(row.get("before_price"))
            after_p = parse_tw_number(row.get("after_price"))
            ev_type, ratio, val_status = infer_split_ratio_from_reference_prices(
                float(before_p) if not pd.isna(before_p) else float("nan"),
                float(after_p) if not pd.isna(after_p) else float("nan"),
                raw_type,
            )
            parsed.append(
                {
                    "event_id": compute_event_id(sym, ev_type, ex_d),
                    "symbol": sym,
                    "event_type": ev_type,
                    "action_type": ev_type,
                    "announcement_at": pd.NaT,
                    "available_at": pd.NaT,
                    "effective_date": ex_d,
                    "ex_date": ex_d,
                    "payment_date": None,
                    "cash_per_old_share": 0.0,
                    "shares_after_per_old_share": ratio if ratio is not None else float("nan"),
                    "cash_per_share": 0.0,
                    "share_ratio": ratio if ratio is not None else float("nan"),
                    "currency": Currency.TWD.value,
                    "source": "finmind",
                    "source_event_id": f"{sym}:{ex_d.isoformat()}:{raw_type}",
                    "revision": 0,
                    "validation_status": val_status,
                    "notes": f"raw_type={raw_type};before_price={before_p};after_price={after_p}",
                }
            )
        return normalize_dataframe_types(
            normalize_corporate_actions_frame(pd.DataFrame(parsed), default_source="finmind"),
            get_dataset_schema(DatasetName.CORPORATE_ACTIONS),
        )

    @staticmethod
    def _parse_capital_reductions(rows: Sequence[Mapping[str, Any]]) -> pd.DataFrame:
        """Parse FinMind TaiwanStockCapitalReductionReferencePrice without fabricating terms."""
        if not rows:
            return normalize_corporate_actions_frame(pd.DataFrame(), default_source="finmind")
        parsed: list[dict[str, Any]] = []
        for row in rows:
            sym = str(row["stock_id"]).strip()
            eff_d = date.fromisoformat(str(row["date"])[:10])
            before_p = parse_tw_number(row.get("ClosingPriceonTheLastTradingDay"))
            after_p = parse_tw_number(row.get("PostReductionReferencePrice"))
            reason = str(row.get("ReasonforCapitalReduction") or "").strip()
            parsed.append(
                {
                    "event_id": compute_event_id(
                        sym, CorporateActionEventType.CAPITAL_REDUCTION.value, eff_d
                    ),
                    "symbol": sym,
                    "event_type": CorporateActionEventType.CAPITAL_REDUCTION.value,
                    "action_type": CorporateActionEventType.CAPITAL_REDUCTION.value,
                    "announcement_at": pd.NaT,
                    "available_at": pd.NaT,
                    "effective_date": eff_d,
                    "ex_date": eff_d,
                    "payment_date": None,
                    "cash_per_old_share": float("nan"),
                    "shares_after_per_old_share": float("nan"),
                    "cash_per_share": float("nan"),
                    "share_ratio": float("nan"),
                    "currency": Currency.TWD.value,
                    "source": "finmind",
                    "source_event_id": f"{sym}:{eff_d.isoformat()}:cap_red",
                    "revision": 0,
                    "validation_status": (
                        CorporateActionValidationStatus.UNSUPPORTED_MISSING_TERMS.value
                    ),
                    "notes": f"reason={reason};before_price={before_p};after_price={after_p}",
                }
            )
        return normalize_dataframe_types(
            normalize_corporate_actions_frame(pd.DataFrame(parsed), default_source="finmind"),
            get_dataset_schema(DatasetName.CORPORATE_ACTIONS),
        )

    @staticmethod
    def _parse_fundamentals(rows: Sequence[Mapping[str, Any]]) -> pd.DataFrame:
        """Parse FinMind financial statements WITHOUT substituting period_end for published_at."""
        if not rows:
            return pd.DataFrame(
                columns=[
                    "symbol",
                    "field",
                    "period_end",
                    "published_at",
                    "available_at",
                    "value",
                    "revision",
                ]
            )
        parsed: list[dict[str, Any]] = []
        for row in rows:
            pub_raw = row.get("published_at") or row.get("announcement_date")
            parsed.append(
                {
                    "symbol": str(row["stock_id"]).strip(),
                    "field": str(row["type"]).strip(),
                    "period_end": date.fromisoformat(str(row["date"])[:10]),
                    "published_at": pub_raw if pub_raw else None,
                    "available_at": pd.NaT,
                    "value": parse_tw_number(row.get("value")),
                    "revision": int(row.get("revision", 0)),
                }
            )
        return normalize_dataframe_types(
            pd.DataFrame(parsed), get_dataset_schema(DatasetName.FUNDAMENTALS)
        )

    @staticmethod
    def _classify_security_type(row: Mapping[str, Any], symbol: str, industry: str) -> str:
        """Conservatively classify Taiwan security type from FinMind TaiwanStockInfo fields."""
        explicit = row.get("security_type")
        if explicit is not None and str(explicit).strip():
            return str(explicit).strip().lower()

        ind_lower = industry.lower()
        stock_name = str(row.get("stock_name", "")).strip()

        if "etf" in ind_lower or "指數股票型" in industry:
            return "etf"
        if "etn" in ind_lower or "指數投資證券" in industry:
            return "etn"
        if (
            "權證" in industry
            or "warrant" in ind_lower
            or (len(symbol) == 6 and symbol[0] in {"0", "7"})
        ):
            return "warrant"
        if "存託憑證" in industry or "tdr" in ind_lower or ind_lower == "dr":
            return "dr"
        if (
            "特別股" in industry
            or "特別股" in stock_name
            or (len(symbol) == 5 and symbol[:4].isdigit() and symbol[4].isalpha())
        ):
            return "preferred"
        if (
            "reit" in ind_lower
            or "不動產投資信託" in industry
            or "受益證券" in industry
            or "受益憑證" in industry
            or "基金" in industry
        ):
            return "fund_or_reit"
        if symbol.startswith("00"):
            return "etf"
        if len(symbol) == 4 and symbol.isdigit() and industry:
            return "common_stock"
        return "unknown"

    @staticmethod
    def _parse_security_master(rows: Sequence[Mapping[str, Any]]) -> pd.DataFrame:
        """Parse FinMind TaiwanStockInfo without fabricating IPO listing_date or security_type."""
        if not rows:
            return pd.DataFrame(
                columns=[
                    "symbol",
                    "name",
                    "market",
                    "security_type",
                    "industry",
                    "listing_date",
                    "delisting_date",
                    "effective_date",
                    "available_at",
                ]
            )
        parsed: list[dict[str, Any]] = []
        for row in rows:
            symbol = str(row["stock_id"]).strip()
            raw_type = str(row.get("type", "")).strip().lower()
            market_map = {
                "twse": "TWSE",
                "tpex": "TPEX",
                "emerging": "EMERGING",
                "rotc": "EMERGING",
            }
            market = market_map.get(raw_type, raw_type.upper() if raw_type else "UNKNOWN")
            industry = str(row.get("industry_category", "")).strip()
            security_type = FinMindProvider._classify_security_type(row, symbol, industry)

            raw_eff = row.get("date")
            eff_date = date.fromisoformat(str(raw_eff)[:10]) if raw_eff else None

            raw_listing = row.get("listing_date") or row.get("ipo_date")
            listing_date = date.fromisoformat(str(raw_listing)[:10]) if raw_listing else None

            raw_delist = row.get("delisting_date")
            delisting_date = date.fromisoformat(str(raw_delist)[:10]) if raw_delist else None

            raw_avail = row.get("available_at")
            parsed.append(
                {
                    "symbol": symbol,
                    "name": str(row.get("stock_name", "")).strip(),
                    "market": market,
                    "security_type": security_type,
                    "industry": industry,
                    "listing_date": listing_date,
                    "delisting_date": delisting_date,
                    "effective_date": eff_date,
                    "available_at": raw_avail if raw_avail is not None else pd.NaT,
                }
            )
        return normalize_dataframe_types(
            pd.DataFrame(parsed), get_dataset_schema(DatasetName.SECURITY_MASTER)
        )


class TWSEProvider:
    """Official TWSE JSON provider for daily_prices, trading_calendar, and security_master."""

    STOCK_DAY_URL = "https://www.twse.com.tw/exchangeReport/STOCK_DAY"
    FMTQIK_URL = "https://www.twse.com.tw/exchangeReport/FMTQIK"
    EX_RIGHT_URL = "https://www.twse.com.tw/rwd/zh/exRight/TWT49U"
    CAP_RED_URL = "https://www.twse.com.tw/rwd/zh/reducation/TWTAUU"
    VALUATIONS_URL = "https://www.twse.com.tw/rwd/zh/afterTrading/BWIBBU"
    LISTED_INFO_URL = "https://openapi.twse.com.tw/v1/opendata/t187ap03_L"
    ETF_INFO_URL = "https://openapi.twse.com.tw/v1/opendata/t187ap47_L"
    DELISTED_URL = "https://openapi.twse.com.tw/v1/company/suspendListingCsvAndHtml"

    def __init__(
        self,
        *,
        http_client: HttpClient | None = None,
        min_request_interval_sec: float = 0.0,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self._http = http_client if http_client is not None else UrllibHttpClient()
        self._min_interval = max(0.0, float(min_request_interval_sec))
        self._sleep = sleep_fn
        self._last_request_ts: float | None = None

    @property
    def name(self) -> str:
        return "twse"

    def _throttle(self) -> None:
        if self._min_interval <= 0.0:
            return
        now = time.monotonic()
        if self._last_request_ts is not None:
            elapsed = now - self._last_request_ts
            if elapsed < self._min_interval:
                self._sleep(self._min_interval - elapsed)
        self._last_request_ts = time.monotonic()

    def fetch(
        self,
        dataset: str,
        start_date: date,
        end_date: date | None = None,
        symbols: Sequence[str] | None = None,
    ) -> pd.DataFrame:
        resolved_end = end_date if end_date is not None else start_date
        if resolved_end < start_date:
            raise ValueError(f"end_date ({resolved_end}) must be >= start_date ({start_date})")

        if dataset == DatasetName.TRADING_CALENDAR.value:
            return self._fetch_trading_calendar(start_date, resolved_end)
        if dataset == DatasetName.SECURITY_MASTER.value:
            return self._fetch_security_master(start_date, symbols)
        if dataset == DatasetName.VALUATIONS.value:
            if symbols is None:
                raise ValueError("TWSEProvider requires explicit symbols for BWIBBU queries")
            if len(symbols) == 0:
                return pd.DataFrame(
                    columns=[
                        "date",
                        "symbol",
                        "pe",
                        "pb",
                        "dividend_yield",
                        "pe_status",
                        "pb_status",
                        "dividend_yield_status",
                        "source",
                    ]
                )
            return self.fetch_valuations(start_date, resolved_end, symbols)
        if dataset != DatasetName.DAILY_PRICES.value:
            supported = [
                DatasetName.DAILY_PRICES.value,
                DatasetName.TRADING_CALENDAR.value,
                DatasetName.SECURITY_MASTER.value,
                DatasetName.VALUATIONS.value,
            ]
            raise DataProviderError(
                f"TWSEProvider does not support dataset {dataset!r}; supported: {supported}"
            )
        if symbols is None:
            raise ValueError("TWSEProvider requires explicit symbols for STOCK_DAY queries")
        if len(symbols) == 0:
            return _empty_daily_prices_df()

        return self._fetch_daily_prices(start_date, resolved_end, symbols)

    def _fetch_daily_prices(
        self,
        start_date: date,
        end_date: date,
        symbols: Sequence[str],
    ) -> pd.DataFrame:
        months = _iter_month_starts(start_date, end_date)
        parsed_rows: list[dict[str, Any]] = []
        for sym in symbols:
            for month_start in months:
                self._throttle()
                payload = self._http.get_json(
                    self.STOCK_DAY_URL,
                    params={
                        "response": "json",
                        "date": month_start.strftime("%Y%m%d"),
                        "stockNo": sym,
                    },
                )
                if not isinstance(payload, Mapping):
                    raise DataProviderError("Unexpected TWSE STOCK_DAY response format")
                stat = str(payload.get("stat", "")).strip()
                if stat != "OK":
                    if stat in _TWSE_EMPTY_STATUSES:
                        continue
                    raise DataProviderError(
                        f"TWSE STOCK_DAY API error for {sym} ({month_start}): stat={stat!r}"
                    )
                for rec in payload.get("data", []):
                    if len(rec) < 7:
                        raise DataProviderError(
                            f"TWSE STOCK_DAY schema mismatch for {sym}: "
                            f"expected >=7 cols, got {len(rec)}"
                        )
                    row_date = parse_roc_date(str(rec[0]))
                    if not (start_date <= row_date <= end_date):
                        continue
                    volume = _parse_volume_shares(rec[1])
                    turnover = parse_tw_number(rec[2])
                    open_p = parse_tw_number(rec[3])
                    high_p = parse_tw_number(rec[4])
                    low_p = parse_tw_number(rec[5])
                    close_p = parse_tw_number(rec[6])
                    is_halted, status, norm_close = _classify_bar_status(
                        volume=volume,
                        open_p=open_p,
                        close_p=close_p,
                    )
                    parsed_rows.append(
                        {
                            "date": row_date,
                            "symbol": str(sym).strip(),
                            "open": open_p,
                            "high": high_p,
                            "low": low_p,
                            "close": norm_close,
                            "volume": volume,
                            "turnover": 0.0 if volume == 0 else turnover,
                            "is_halted": is_halted,
                            "trading_status": status,
                            "currency": Currency.TWD.value,
                        }
                    )

        if not parsed_rows:
            return _empty_daily_prices_df()
        return normalize_dataframe_types(
            pd.DataFrame(parsed_rows), get_dataset_schema(DatasetName.DAILY_PRICES)
        )

    def _fetch_trading_calendar(self, start_date: date, end_date: date) -> pd.DataFrame:
        """Fetch official TWSE monthly market sessions via FMTQIK (includes typhoon closures)."""
        months = _iter_month_starts(start_date, end_date)
        trading_set: set[date] = set()
        for month_start in months:
            self._throttle()
            payload = self._http.get_json(
                self.FMTQIK_URL,
                params={"response": "json", "date": month_start.strftime("%Y%m%d")},
            )
            if not isinstance(payload, Mapping):
                raise DataProviderError("Unexpected TWSE FMTQIK response format")
            stat = str(payload.get("stat", "")).strip()
            if stat != "OK":
                if stat in _TWSE_EMPTY_STATUSES:
                    continue
                raise DataProviderError(f"TWSE FMTQIK API error ({month_start}): stat={stat!r}")
            for rec in payload.get("data", []):
                row_date = parse_roc_date(str(rec[0]))
                if start_date <= row_date <= end_date:
                    trading_set.add(row_date)
        return _build_calendar_frame(trading_set, start_date, end_date, market="TWSE")

    def fetch_ex_right_dividend(
        self,
        start_date: date,
        end_date: date,
        symbols: Sequence[str] | None = None,
    ) -> pd.DataFrame:
        """Fetch official TWSE ex-dividend/ex-rights calculation table (TWT49U)."""
        sym_filter = {str(s).strip() for s in symbols} if symbols is not None else None
        self._throttle()
        payload = self._http.get_json(
            self.EX_RIGHT_URL,
            params={
                "startDate": start_date.strftime("%Y%m%d"),
                "endDate": end_date.strftime("%Y%m%d"),
                "response": "json",
            },
        )
        if not isinstance(payload, Mapping):
            raise DataProviderError("Unexpected TWSE TWT49U response format")
        stat = str(payload.get("stat", "")).strip()
        if stat != "OK":
            if stat in _TWSE_EMPTY_STATUSES:
                return pd.DataFrame()
            raise DataProviderError(f"TWSE TWT49U API error: stat={stat!r}")
        rows: list[dict[str, Any]] = []
        for rec in payload.get("data", []):
            if len(rec) < 11:
                continue
            sym = str(rec[1]).strip()
            if sym_filter is not None and sym not in sym_filter:
                continue
            ex_d = parse_roc_date(
                str(rec[0]).replace("年", "/").replace("月", "/").replace("日", "")
            )
            rows.append(
                {
                    "ex_date": ex_d,
                    "symbol": sym,
                    "name": str(rec[2]).strip(),
                    "before_price": parse_tw_number(rec[3]),
                    "after_price": parse_tw_number(rec[4]),
                    "dividend_value": parse_tw_number(rec[5]),
                    "kind": str(rec[6]).strip(),
                    "reference_price": parse_tw_number(rec[10]),
                    "source": "twse",
                }
            )
        return pd.DataFrame(rows)

    def fetch_capital_reductions(
        self,
        start_date: date,
        end_date: date,
        symbols: Sequence[str] | None = None,
    ) -> pd.DataFrame:
        """Fetch official TWSE capital reduction reference table (TWTAUU)."""
        sym_filter = {str(s).strip() for s in symbols} if symbols is not None else None
        self._throttle()
        payload = self._http.get_json(
            self.CAP_RED_URL,
            params={
                "startDate": start_date.strftime("%Y%m%d"),
                "endDate": end_date.strftime("%Y%m%d"),
                "response": "json",
            },
        )
        if not isinstance(payload, Mapping):
            raise DataProviderError("Unexpected TWSE TWTAUU response format")
        stat = str(payload.get("stat", "")).strip()
        if stat != "OK":
            if stat in _TWSE_EMPTY_STATUSES:
                return normalize_corporate_actions_frame(pd.DataFrame(), default_source="twse")
            raise DataProviderError(f"TWSE TWTAUU API error: stat={stat!r}")
        parsed: list[dict[str, Any]] = []
        for rec in payload.get("data", []):
            if len(rec) < 10:
                continue
            sym = str(rec[1]).strip()
            if sym_filter is not None and sym not in sym_filter:
                continue
            eff_d = parse_roc_date(str(rec[0]))
            before_p = parse_tw_number(rec[3])
            after_p = parse_tw_number(rec[4])
            reason = str(rec[9]).strip()
            parsed.append(
                {
                    "event_id": compute_event_id(
                        sym, CorporateActionEventType.CAPITAL_REDUCTION.value, eff_d
                    ),
                    "symbol": sym,
                    "event_type": CorporateActionEventType.CAPITAL_REDUCTION.value,
                    "action_type": CorporateActionEventType.CAPITAL_REDUCTION.value,
                    "announcement_at": pd.NaT,
                    "available_at": pd.NaT,
                    "effective_date": eff_d,
                    "ex_date": eff_d,
                    "payment_date": None,
                    "cash_per_old_share": float("nan"),
                    "shares_after_per_old_share": float("nan"),
                    "cash_per_share": float("nan"),
                    "share_ratio": float("nan"),
                    "currency": Currency.TWD.value,
                    "source": "twse",
                    "source_event_id": f"{sym}:{eff_d.isoformat()}:twtauu",
                    "revision": 0,
                    "validation_status": (
                        CorporateActionValidationStatus.UNSUPPORTED_MISSING_TERMS.value
                    ),
                    "notes": f"reason={reason};before_price={before_p};after_price={after_p}",
                }
            )
        if not parsed:
            return normalize_corporate_actions_frame(pd.DataFrame(), default_source="twse")
        return normalize_dataframe_types(
            normalize_corporate_actions_frame(pd.DataFrame(parsed), default_source="twse"),
            get_dataset_schema(DatasetName.CORPORATE_ACTIONS),
        )

    def fetch_valuations(
        self,
        start_date: date,
        end_date: date,
        symbols: Sequence[str],
    ) -> pd.DataFrame:
        """Fetch official TWSE daily PE, PB, and dividend yield (BWIBBU)."""
        cols = [
            "date",
            "symbol",
            "pe",
            "pb",
            "dividend_yield",
            "raw_pe",
            "raw_pb",
            "raw_dividend_yield",
            "pe_status",
            "pb_status",
            "dividend_yield_status",
            "source",
        ]
        months = _iter_month_starts(start_date, end_date)
        parsed_rows: list[dict[str, Any]] = []
        for sym in symbols:
            for month_start in months:
                self._throttle()
                payload = self._http.get_json(
                    self.VALUATIONS_URL,
                    params={
                        "date": month_start.strftime("%Y%m%d"),
                        "stockNo": sym,
                        "response": "json",
                    },
                )
                if not isinstance(payload, Mapping):
                    raise DataProviderError("Unexpected TWSE BWIBBU response format")
                stat = str(payload.get("stat", "")).strip()
                if stat != "OK":
                    if stat in _TWSE_EMPTY_STATUSES:
                        continue
                    raise DataProviderError(
                        f"TWSE BWIBBU API error for {sym} ({month_start}): stat={stat!r}"
                    )
                for rec in payload.get("data", []):
                    if len(rec) < 5:
                        continue
                    row_date = parse_roc_date(
                        str(rec[0]).replace("年", "/").replace("月", "/").replace("日", "")
                    )
                    if not (start_date <= row_date <= end_date):
                        continue
                    dy_val, dy_status = classify_valuation_metric(
                        rec[1], metric="dividend_yield", source="twse"
                    )
                    pe_val, pe_status = classify_valuation_metric(
                        rec[3], metric="pe", source="twse"
                    )
                    pb_val, pb_status = classify_valuation_metric(
                        rec[4], metric="pb", source="twse"
                    )
                    parsed_rows.append(
                        {
                            "date": row_date,
                            "symbol": str(sym).strip(),
                            "pe": pe_val,
                            "pb": pb_val,
                            "dividend_yield": dy_val,
                            "raw_pe": format_raw_valuation_value(rec[3]),
                            "raw_pb": format_raw_valuation_value(rec[4]),
                            "raw_dividend_yield": format_raw_valuation_value(rec[1]),
                            "pe_status": pe_status,
                            "pb_status": pb_status,
                            "dividend_yield_status": dy_status,
                            "source": "twse",
                        }
                    )
        if not parsed_rows:
            return pd.DataFrame(columns=cols)
        return normalize_dataframe_types(
            pd.DataFrame(parsed_rows, columns=cols), get_dataset_schema(DatasetName.VALUATIONS)
        )

    def _fetch_security_master(
        self,
        start_date: date,
        symbols: Sequence[str] | None,
    ) -> pd.DataFrame:
        """Fetch official TWSE stocks, ETFs, and delisted records with real IPO/delist dates."""
        if symbols is not None and len(symbols) == 0:
            return pd.DataFrame(
                columns=[
                    "symbol",
                    "name",
                    "market",
                    "security_type",
                    "industry",
                    "listing_date",
                    "delisting_date",
                    "effective_date",
                    "available_at",
                ]
            )

        sym_filter = {str(s).strip() for s in symbols} if symbols is not None else None
        records: dict[str, dict[str, Any]] = {}

        # 1. Official TWSE listed common stocks (t187ap03_L)
        self._throttle()
        listed_raw = self._http.get_json(self.LISTED_INFO_URL)
        if not isinstance(listed_raw, list):
            raise DataProviderError("Unexpected TWSE t187ap03_L response format (expected list)")
        for row in listed_raw:
            sym = str(row.get("公司代號", "")).strip()
            if not sym or (sym_filter is not None and sym not in sym_filter):
                continue
            ipo = parse_compact_gregorian_date(row.get("上市日期"))
            eff = ipo if ipo is not None else start_date
            parsed_par = parse_tw_par_value(row.get("普通股每股面額"))
            records[sym] = {
                "symbol": sym,
                "name": str(row.get("公司簡稱") or row.get("公司名稱") or "").strip(),
                "market": "TWSE",
                "security_type": "common_stock",
                "industry": str(row.get("產業別", "")).strip(),
                "par_value_twd": parsed_par,
                "par_value_provenance": "CURRENT_SNAPSHOT" if parsed_par is not None else "UNKNOWN",
                "listing_date": ipo,
                "delisting_date": None,
                "effective_date": eff,
                "available_at": datetime.combine(eff, MARKET_OPEN_TIME, tzinfo=TAIPEI_TZ),
            }

        # 2. Official TWSE listed ETFs (t187ap47_L)
        self._throttle()
        etf_raw = self._http.get_json(self.ETF_INFO_URL)
        if not isinstance(etf_raw, list):
            raise DataProviderError("Unexpected TWSE t187ap47_L response format (expected list)")
        for row in etf_raw:
            sym = str(row.get("基金代號", "")).strip()
            if not sym or (sym_filter is not None and sym not in sym_filter):
                continue
            ipo = parse_compact_gregorian_date(row.get("上市日期"))
            eff = ipo if ipo is not None else start_date
            records[sym] = {
                "symbol": sym,
                "name": str(row.get("基金簡稱") or row.get("基金中文名稱") or "").strip(),
                "market": "TWSE",
                "security_type": "etf",
                "industry": "ETF",
                "listing_date": ipo,
                "delisting_date": None,
                "effective_date": eff,
                "available_at": datetime.combine(eff, MARKET_OPEN_TIME, tzinfo=TAIPEI_TZ),
            }

        # 3. Official TWSE delisted companies (suspendListingCsvAndHtml)
        self._throttle()
        delist_raw = self._http.get_json(self.DELISTED_URL)
        if not isinstance(delist_raw, list):
            raise DataProviderError(
                "Unexpected TWSE suspendListingCsvAndHtml response format (expected list)"
            )
        for row in delist_raw:
            sym = str(row.get("Code", "")).strip()
            if not sym or (sym_filter is not None and sym not in sym_filter):
                continue
            delist_date = parse_compact_gregorian_date(row.get("DelistingDate"))
            if sym in records:
                records[sym]["delisting_date"] = delist_date
            else:
                eff = min(start_date, delist_date) if delist_date is not None else start_date
                records[sym] = {
                    "symbol": sym,
                    "name": str(row.get("Company", "")).strip(),
                    "market": "TWSE",
                    "security_type": "common_stock",
                    "industry": "",
                    "listing_date": None,  # Omitted by endpoint; never fabricated
                    "delisting_date": delist_date,
                    "effective_date": eff,
                    "available_at": datetime.combine(eff, MARKET_OPEN_TIME, tzinfo=TAIPEI_TZ),
                }

        if not records:
            return pd.DataFrame(
                columns=[
                    "symbol",
                    "name",
                    "market",
                    "security_type",
                    "industry",
                    "listing_date",
                    "delisting_date",
                    "effective_date",
                    "available_at",
                ]
            )
        return normalize_dataframe_types(
            pd.DataFrame(list(records.values())),
            get_dataset_schema(DatasetName.SECURITY_MASTER),
        )


class TPExProvider:
    """Official TPEx OTC JSON provider (dailyQuotes, tradingStock, and mopsfin_t187ap03_O)."""

    DAILY_QUOTE_URL = "https://www.tpex.org.tw/www/zh-tw/afterTrading/tradingStock"
    DAILY_QUOTES_FULL_URL = "https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes"
    EX_RIGHT_URL = "https://www.tpex.org.tw/web/stock/exright/dailyquo/exDailyQ_result.php"
    VALUATIONS_URL = "https://www.tpex.org.tw/www/zh-tw/afterTrading/peQryDate"
    LISTED_INFO_URL = "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O"

    def __init__(
        self,
        *,
        http_client: HttpClient | None = None,
        volume_in_lots: bool = True,
        min_request_interval_sec: float = 0.0,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self._http = http_client if http_client is not None else UrllibHttpClient()
        self._volume_in_lots = volume_in_lots
        self._min_interval = max(0.0, float(min_request_interval_sec))
        self._sleep = sleep_fn
        self._last_request_ts: float | None = None

    @property
    def name(self) -> str:
        return "tpex"

    def _throttle(self) -> None:
        if self._min_interval <= 0.0:
            return
        now = time.monotonic()
        if self._last_request_ts is not None:
            elapsed = now - self._last_request_ts
            if elapsed < self._min_interval:
                self._sleep(self._min_interval - elapsed)
        self._last_request_ts = time.monotonic()

    def fetch(
        self,
        dataset: str,
        start_date: date,
        end_date: date | None = None,
        symbols: Sequence[str] | None = None,
    ) -> pd.DataFrame:
        resolved_end = end_date if end_date is not None else start_date
        if resolved_end < start_date:
            raise ValueError(f"end_date ({resolved_end}) must be >= start_date ({start_date})")

        if dataset == DatasetName.SECURITY_MASTER.value:
            return self._fetch_security_master(start_date, symbols)
        if dataset != DatasetName.DAILY_PRICES.value:
            raise DataProviderError(
                f"TPExProvider does not support dataset {dataset!r}; "
                f"supported: {[DatasetName.DAILY_PRICES.value, DatasetName.SECURITY_MASTER.value]}"
            )
        if symbols is None:
            raise ValueError("TPExProvider requires explicit symbols for daily queries")
        if len(symbols) == 0:
            return _empty_daily_prices_df()

        return self._fetch_daily_prices(start_date, resolved_end, symbols)

    def _fetch_daily_prices(
        self,
        start_date: date,
        end_date: date,
        symbols: Sequence[str],
    ) -> pd.DataFrame:
        months = _iter_month_starts(start_date, end_date)
        parsed_rows: list[dict[str, Any]] = []
        for sym in symbols:
            for month_start in months:
                self._throttle()
                payload = self._http.get_json(
                    self.DAILY_QUOTE_URL,
                    params={
                        "code": sym,
                        "date": month_start.strftime("%Y/%m/%d"),
                        "response": "json",
                    },
                )
                if not isinstance(payload, Mapping):
                    raise DataProviderError("Unexpected TPEx tradingStock response format")

                raw_rows = self._extract_daily_rows(payload, sym, month_start)
                for rec in raw_rows:
                    if len(rec) < 7:
                        raise DataProviderError(
                            f"TPEx tradingStock schema mismatch for {sym}: expected >=7 cols"
                        )
                    row_date = parse_roc_date(str(rec[0]))
                    if not (start_date <= row_date <= end_date):
                        continue
                    shares = _parse_volume_shares(
                        rec[1],
                        multiplier=1000 if self._volume_in_lots else 1,
                    )
                    raw_turnover = parse_tw_number(rec[2])
                    turnover_twd = raw_turnover * 1000.0 if self._volume_in_lots else raw_turnover
                    open_p = parse_tw_number(rec[3])
                    high_p = parse_tw_number(rec[4])
                    low_p = parse_tw_number(rec[5])
                    close_p = parse_tw_number(rec[6])
                    is_halted, status, norm_close = _classify_bar_status(
                        volume=shares,
                        open_p=open_p,
                        close_p=close_p,
                    )
                    parsed_rows.append(
                        {
                            "date": row_date,
                            "symbol": str(sym).strip(),
                            "open": open_p,
                            "high": high_p,
                            "low": low_p,
                            "close": norm_close,
                            "volume": shares,
                            "turnover": 0.0 if shares == 0 else turnover_twd,
                            "is_halted": is_halted,
                            "trading_status": status,
                            "currency": Currency.TWD.value,
                        }
                    )

        if not parsed_rows:
            return _empty_daily_prices_df()
        return normalize_dataframe_types(
            pd.DataFrame(parsed_rows), get_dataset_schema(DatasetName.DAILY_PRICES)
        )

    @staticmethod
    def _extract_daily_rows(
        payload: Mapping[str, Any],
        sym: str,
        month_start: date,
    ) -> Sequence[Sequence[Any]]:
        # Modern TPEx API schema: {"stat": "ok", "tables": [{"data": [...]}]}
        if "tables" in payload:
            stat = str(payload.get("stat", "")).strip().lower()
            if stat and stat not in {"ok", "no data"}:
                raise DataProviderError(
                    f"TPEx tradingStock API error for {sym} ({month_start}): stat={stat!r}"
                )
            tables = payload.get("tables")
            if not isinstance(tables, list):
                raise DataProviderError("TPEx response 'tables' must be a list")
            if not tables:
                return ()
            data = tables[0].get("data", [])
            if not isinstance(data, list):
                raise DataProviderError("TPEx response tables[0]['data'] must be a list")
            return data

        # Legacy TPEx fixture schema: {"aaData": [...]}
        if "aaData" in payload:
            aa_data = payload["aaData"]
            if not isinstance(aa_data, list):
                raise DataProviderError("TPEx response 'aaData' must be a list")
            return aa_data

        raise DataProviderError(
            f"TPEx response missing expected 'tables' or 'aaData' key for {sym} ({month_start})"
        )

    def fetch_daily_quotes(
        self,
        trading_day: date,
        symbols: Sequence[str] | None = None,
    ) -> pd.DataFrame:
        """Fetch canonical total-market TPEx dailyQuotes (exact shares & exact TWD incl. block).

        Unlike ``tradingStock`` (which reports rounded 千股/千元 and excludes block trades per
        official TPEx footnote '以上資料不含上櫃股票鉅額交易'), ``dailyQuotes`` reports exact
        ``成交股數`` and ``成交金額(元)`` matching TWQuant's canonical total-market semantics.
        """
        if symbols is not None and len(symbols) == 0:
            return _empty_daily_prices_df()
        sym_filter = {str(s).strip() for s in symbols} if symbols is not None else None
        self._throttle()
        payload = self._http.get_json(
            self.DAILY_QUOTES_FULL_URL,
            params={"date": trading_day.strftime("%Y/%m/%d"), "response": "json"},
        )
        if not isinstance(payload, Mapping) or "tables" not in payload:
            raise DataProviderError(f"Unexpected TPEx dailyQuotes response for {trading_day}")
        tables = payload.get("tables") or []
        if not tables:
            return _empty_daily_prices_df()
        parsed_rows: list[dict[str, Any]] = []
        for rec in tables[0].get("data", []):
            if len(rec) < 10:
                continue
            sym = str(rec[0]).strip()
            if sym_filter is not None and sym not in sym_filter:
                continue
            close_p = parse_tw_number(rec[2])
            open_p = parse_tw_number(rec[4])
            high_p = parse_tw_number(rec[5])
            low_p = parse_tw_number(rec[6])
            shares = _parse_volume_shares(rec[8], multiplier=1)
            turnover_twd = parse_tw_number(rec[9])
            is_halted, status, norm_close = _classify_bar_status(
                volume=shares,
                open_p=open_p,
                close_p=close_p,
            )
            parsed_rows.append(
                {
                    "date": trading_day,
                    "symbol": sym,
                    "open": open_p,
                    "high": high_p,
                    "low": low_p,
                    "close": norm_close,
                    "volume": shares,
                    "turnover": 0.0 if shares == 0 else turnover_twd,
                    "is_halted": is_halted,
                    "trading_status": status,
                    "market": "TPEX",
                    "currency": Currency.TWD.value,
                }
            )
        if not parsed_rows:
            return _empty_daily_prices_df()
        return normalize_dataframe_types(
            pd.DataFrame(parsed_rows), get_dataset_schema(DatasetName.DAILY_PRICES)
        )

    def fetch_ex_right_dividend(
        self,
        start_date: date,
        end_date: date,
        symbols: Sequence[str] | None = None,
    ) -> pd.DataFrame:
        """Fetch official TPEx ex-dividend/ex-rights table (exDailyQ_result.php)."""
        sym_filter = {str(s).strip() for s in symbols} if symbols is not None else None
        roc_start = f"{start_date.year - 1911}/{start_date.month:02d}/{start_date.day:02d}"
        roc_end = f"{end_date.year - 1911}/{end_date.month:02d}/{end_date.day:02d}"
        self._throttle()
        payload = self._http.get_json(
            self.EX_RIGHT_URL,
            params={"l": "zh-tw", "d": roc_start, "ed": roc_end},
        )
        if not isinstance(payload, Mapping) or "tables" not in payload:
            raise DataProviderError("Unexpected TPEx exDailyQ response format")
        tables = payload.get("tables") or []
        if not tables:
            return normalize_corporate_actions_frame(pd.DataFrame(), default_source="tpex")
        parsed: list[dict[str, Any]] = []
        for rec in tables[0].get("data", []):
            if len(rec) < 15:
                continue
            sym = str(rec[1]).strip()
            if sym_filter is not None and sym not in sym_filter:
                continue
            ex_d = parse_roc_date(str(rec[0]))
            cash_val = parse_tw_number(rec[13])
            bonus_per_1000 = parse_tw_number(rec[14])
            if not pd.isna(cash_val) and float(cash_val) > 0.0:
                parsed.append(
                    {
                        "event_id": compute_event_id(
                            sym, CorporateActionEventType.CASH_DIVIDEND.value, ex_d
                        ),
                        "symbol": sym,
                        "event_type": CorporateActionEventType.CASH_DIVIDEND.value,
                        "action_type": CorporateActionEventType.CASH_DIVIDEND.value,
                        "announcement_at": pd.NaT,
                        "available_at": pd.NaT,
                        "effective_date": ex_d,
                        "ex_date": ex_d,
                        "payment_date": None,
                        "cash_per_old_share": float(cash_val),
                        "shares_after_per_old_share": 1.0,
                        "cash_per_share": float(cash_val),
                        "share_ratio": 1.0,
                        "currency": Currency.TWD.value,
                        "source": "tpex",
                        "source_event_id": f"{sym}:{ex_d.isoformat()}:tpex_cash",
                        "revision": 0,
                        "validation_status": CorporateActionValidationStatus.VERIFIED.value,
                        "notes": f"before_price={rec[3]};after_price={rec[4]}",
                    }
                )
            if not pd.isna(bonus_per_1000) and float(bonus_per_1000) > 0.0:
                ratio = 1.0 + float(bonus_per_1000) / 1000.0
                parsed.append(
                    {
                        "event_id": compute_event_id(
                            sym, CorporateActionEventType.STOCK_DIVIDEND.value, ex_d
                        ),
                        "symbol": sym,
                        "event_type": CorporateActionEventType.STOCK_DIVIDEND.value,
                        "action_type": CorporateActionEventType.STOCK_DIVIDEND.value,
                        "announcement_at": pd.NaT,
                        "available_at": pd.NaT,
                        "effective_date": ex_d,
                        "ex_date": ex_d,
                        "payment_date": None,
                        "cash_per_old_share": 0.0,
                        "shares_after_per_old_share": ratio,
                        "cash_per_share": 0.0,
                        "share_ratio": ratio,
                        "currency": Currency.TWD.value,
                        "source": "tpex",
                        "source_event_id": f"{sym}:{ex_d.isoformat()}:tpex_stock",
                        "revision": 0,
                        "validation_status": CorporateActionValidationStatus.VERIFIED.value,
                        "notes": (
                            f"bonus_per_1000={bonus_per_1000};before_price={rec[3]};"
                            f"after_price={rec[4]}"
                        ),
                    }
                )
        if not parsed:
            return normalize_corporate_actions_frame(pd.DataFrame(), default_source="tpex")
        return normalize_dataframe_types(
            normalize_corporate_actions_frame(pd.DataFrame(parsed), default_source="tpex"),
            get_dataset_schema(DatasetName.CORPORATE_ACTIONS),
        )

    def fetch_valuations(
        self,
        trading_day: date,
        symbols: Sequence[str] | None = None,
    ) -> pd.DataFrame:
        """Fetch official TPEx daily PE, PB, and dividend yield (peQryDate)."""
        cols = [
            "date",
            "symbol",
            "pe",
            "pb",
            "dividend_yield",
            "raw_pe",
            "raw_pb",
            "raw_dividend_yield",
            "pe_status",
            "pb_status",
            "dividend_yield_status",
            "source",
        ]
        if symbols is not None and len(symbols) == 0:
            return pd.DataFrame(columns=cols)
        sym_filter = {str(s).strip() for s in symbols} if symbols is not None else None
        self._throttle()
        payload = self._http.get_json(
            self.VALUATIONS_URL,
            params={"date": trading_day.strftime("%Y/%m/%d"), "response": "json"},
        )
        if not isinstance(payload, Mapping) or "tables" not in payload:
            raise DataProviderError(f"Unexpected TPEx peQryDate response for {trading_day}")
        tables = payload.get("tables") or []
        if not tables:
            return pd.DataFrame(columns=cols)
        parsed_rows: list[dict[str, Any]] = []
        for rec in tables[0].get("data", []):
            if len(rec) < 7:
                continue
            sym = str(rec[0]).strip()
            if sym_filter is not None and sym not in sym_filter:
                continue
            pe_val, pe_status = classify_valuation_metric(rec[2], metric="pe", source="tpex")
            dy_val, dy_status = classify_valuation_metric(
                rec[5], metric="dividend_yield", source="tpex"
            )
            pb_val, pb_status = classify_valuation_metric(rec[6], metric="pb", source="tpex")
            parsed_rows.append(
                {
                    "date": trading_day,
                    "symbol": sym,
                    "pe": pe_val,
                    "pb": pb_val,
                    "dividend_yield": dy_val,
                    "raw_pe": format_raw_valuation_value(rec[2]),
                    "raw_pb": format_raw_valuation_value(rec[6]),
                    "raw_dividend_yield": format_raw_valuation_value(rec[5]),
                    "pe_status": pe_status,
                    "pb_status": pb_status,
                    "dividend_yield_status": dy_status,
                    "source": "tpex",
                }
            )
        if not parsed_rows:
            return pd.DataFrame(columns=cols)
        return normalize_dataframe_types(
            pd.DataFrame(parsed_rows, columns=cols), get_dataset_schema(DatasetName.VALUATIONS)
        )

    def _fetch_security_master(
        self,
        start_date: date,
        symbols: Sequence[str] | None,
    ) -> pd.DataFrame:
        """Fetch official TPEx listed OTC company metadata (mopsfin_t187ap03_O)."""
        if symbols is not None and len(symbols) == 0:
            return pd.DataFrame(
                columns=[
                    "symbol",
                    "name",
                    "market",
                    "security_type",
                    "industry",
                    "listing_date",
                    "delisting_date",
                    "effective_date",
                    "available_at",
                ]
            )
        sym_filter = {str(s).strip() for s in symbols} if symbols is not None else None
        self._throttle()
        raw = self._http.get_json(self.LISTED_INFO_URL)
        if not isinstance(raw, list):
            raise DataProviderError("Unexpected TPEx mopsfin_t187ap03_O response format")
        parsed: list[dict[str, Any]] = []
        for row in raw:
            sym = str(row.get("SecuritiesCompanyCode", "")).strip()
            if not sym or (sym_filter is not None and sym not in sym_filter):
                continue
            ipo = parse_compact_gregorian_date(row.get("DateOfListing"))
            eff = ipo if ipo is not None else start_date
            parsed_tpex_par = parse_tw_par_value(row.get("ParValueOfCommonStock"))
            parsed.append(
                {
                    "symbol": sym,
                    "name": str(
                        row.get("CompanyAbbreviation") or row.get("CompanyName") or ""
                    ).strip(),
                    "market": "TPEX",
                    "security_type": "common_stock",
                    "industry": str(row.get("SecuritiesIndustryCode", "")).strip(),
                    "par_value_twd": parsed_tpex_par,
                    "par_value_provenance": (
                        "CURRENT_SNAPSHOT" if parsed_tpex_par is not None else "UNKNOWN"
                    ),
                    "listing_date": ipo,
                    "delisting_date": None,
                    "effective_date": eff,
                    "available_at": datetime.combine(eff, MARKET_OPEN_TIME, tzinfo=TAIPEI_TZ),
                }
            )
        if not parsed:
            return pd.DataFrame(
                columns=[
                    "symbol",
                    "name",
                    "market",
                    "security_type",
                    "industry",
                    "listing_date",
                    "delisting_date",
                    "effective_date",
                    "available_at",
                ]
            )
        return normalize_dataframe_types(
            pd.DataFrame(parsed), get_dataset_schema(DatasetName.SECURITY_MASTER)
        )


class OfficialSecurityMasterProvider:
    """Combines official TWSE (stocks, ETFs, delisted) and TPEx (OTC stocks) security masters."""

    def __init__(
        self,
        twse: TWSEProvider,
        tpex: TPExProvider,
    ) -> None:
        self._twse = twse
        self._tpex = tpex

    @property
    def name(self) -> str:
        return "twse_tpex_official"

    def fetch(
        self,
        dataset: str,
        start_date: date,
        end_date: date | None = None,
        symbols: Sequence[str] | None = None,
    ) -> pd.DataFrame:
        if dataset != DatasetName.SECURITY_MASTER.value:
            raise DataProviderError(
                "OfficialSecurityMasterProvider supports only "
                f"{DatasetName.SECURITY_MASTER.value!r}"
            )
        if symbols is not None and len(symbols) == 0:
            return self._twse.fetch(dataset, start_date, end_date, symbols=[])
        df_twse = self._twse.fetch(dataset, start_date, end_date, symbols=symbols)
        df_tpex = self._tpex.fetch(dataset, start_date, end_date, symbols=symbols)
        frames = [df for df in (df_twse, df_tpex) if not df.empty]
        if not frames:
            return df_twse
        merged = pd.concat(frames, ignore_index=True)
        merged = merged.drop_duplicates(subset=["symbol", "effective_date"], keep="first")
        return normalize_dataframe_types(merged, get_dataset_schema(DatasetName.SECURITY_MASTER))


class InMemoryDataProvider:
    """Offline DataProvider backed by in-memory DataFrames (for tests and local pipelines)."""

    def __init__(
        self,
        datasets: Mapping[str, pd.DataFrame],
        *,
        provider_name: str = "synthetic",
    ) -> None:
        self._name = provider_name
        self._datasets = {k: v.copy() for k, v in datasets.items()}

    @property
    def name(self) -> str:
        return self._name

    def fetch(
        self,
        dataset: str,
        start_date: date,
        end_date: date | None = None,
        symbols: Sequence[str] | None = None,
    ) -> pd.DataFrame:
        if end_date is not None and end_date < start_date:
            raise ValueError(f"end_date ({end_date}) must be >= start_date ({start_date})")
        if dataset not in self._datasets:
            raise DataProviderError(f"Dataset {dataset!r} not present in InMemoryDataProvider")

        df = self._datasets[dataset].copy()
        if df.empty:
            return df

        if symbols is not None and "symbol" in df.columns:
            sym_set = {str(s) for s in symbols}
            df = df[df["symbol"].astype(str).isin(sym_set)]

        date_col = next(
            (c for c in ("date", "ex_date", "period_end", "effective_date") if c in df.columns),
            None,
        )
        if date_col is not None and not df.empty:
            parsed_dates = df[date_col].map(
                lambda x: x.date() if isinstance(x, datetime | pd.Timestamp) else x
            )
            mask = parsed_dates >= start_date
            if end_date is not None:
                mask &= parsed_dates <= end_date
            df = df[mask]

        return df.reset_index(drop=True)


def _iter_month_starts(start_date: date, end_date: date) -> tuple[date, ...]:
    months: list[date] = []
    year, month = start_date.year, start_date.month
    while (year, month) <= (end_date.year, end_date.month):
        months.append(date(year, month, 1))
        if month == 12:
            year += 1
            month = 1
        else:
            month += 1
    return tuple(months)


def _build_calendar_frame(
    trading_days: set[date],
    start_date: date,
    end_date: date,
    *,
    market: str,
) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    current = start_date
    while current <= end_date:
        is_open = current in trading_days
        if is_open:
            note = "weekend_makeup_session" if current.weekday() >= 5 else "regular_trading_day"
        else:
            note = "weekend" if current.weekday() >= 5 else "holiday_or_market_closure"
        rows.append(
            {
                "date": current,
                "is_trading_day": is_open,
                "market": market,
                "note": note,
            }
        )
        current += timedelta(days=1)
    return normalize_dataframe_types(
        pd.DataFrame(rows), get_dataset_schema(DatasetName.TRADING_CALENDAR)
    )
