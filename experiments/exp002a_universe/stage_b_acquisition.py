"""EXP002A.5 — Isolated Stage B Corporate Action Acquisition Pipeline.

Implements a resumable, auditable, dry-run-first acquisition pipeline for Stage B
corporate actions covering:
- Dynamic historical constituent union (read with ``dtype={"symbol": str}``; never hardcoded)
- Benchmark security (``0050``, role=``BENCHMARK``)
- Mandatory settlement-only dependency (``2887I``, ``2025-07-24..2025-12-31``,
  role=``SETTLEMENT_ONLY``) required to settle ``2888 -> 2887 + 2887I``
- Separately tracked optional settlement dependencies (``2883B``, ``3716``, ``3717``)

Key safety invariants:
- Hard-blocks Stage A OHLC endpoints (no redundant daily price downloads).
- Hard-blocks any date after ``2025-12-31`` (2026 holdout isolation).
- FinMind API token is passed exclusively via in-memory ``Authorization: Bearer`` header
  and NEVER written to logs, exceptions, manifests, gzip payloads, state, or coverage files.
- Distinguishes ``NOT_FETCHED``, ``SUCCEEDED_NON_EMPTY``, ``SUCCEEDED_EMPTY``
  (authoritative empty only), ``FAILED``, and ``QUARANTINED``.
- Preserves raw response bytes verbatim in atomic ``.json.gz`` archives with SHA-256 checks.
- Supports per-provider independent rate limiting, HTTP 429 ``Retry-After`` cooldown,
  exponential backoff, safe interruption recovery, cache reuse, and corruption quarantine.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

import pandas as pd

from twquant.data.coverage import CoverageStatus
from twquant.data.schemas import sanitize_metadata_params
from twquant.domain import TAIPEI_TZ

logger = logging.getLogger(__name__)

# Hard authorized boundary (strictly blocks 2026 holdout)
STAGE_B_START_DATE = date(2017, 1, 1)
MAX_AUTHORIZED_STAGE_B_DATE = date(2025, 12, 31)
STAGE_B_MANIFEST_SCHEMA_VERSION = "exp002a_5_stage_b_manifest_v1"
STAGE_B_REQUEST_SCHEMA_VERSION = "stage_b_req_v1"
STAGE_B_STATE_SCHEMA_VERSION = "stage_b_state_v1"
STAGE_B_COVERAGE_SCHEMA_VERSION = "stage_b_coverage_v1"

# Default isolated paths (NEVER modifies ./data, data/exp002a_historical, or outputs/exp002a_2_*)
DEFAULT_UNION_CSV = Path("outputs/exp002a_2_historical/historical_constituent_union.csv")
DEFAULT_STAGE_A_DIR = Path("data/exp002a_historical/processed")
DEFAULT_STAGE_B_DIR = Path("data/exp002a_stage_b")
DEFAULT_OUTPUT_DIR = Path("outputs/exp002a_5_stage_b")
DEFAULT_TERMINATION_EVIDENCE_CSV = Path("docs/audit/historical_termination_evidence.csv")
DEFAULT_TERMINAL_REVISIONS_CSV = Path("docs/audit/terminal_event_revisions.csv")

# Verified Stage B endpoints (corporate actions ONLY)
TWSE_TWT49U_URL = "https://www.twse.com.tw/rwd/zh/exRight/TWT49U"
TWSE_TWTAUU_URL = "https://www.twse.com.tw/rwd/zh/reducation/TWTAUU"
TWSE_TWTB8U_URL = "https://www.twse.com.tw/rwd/zh/change/TWTB8U"
TPEX_EXDAILYQ_URL = "https://www.tpex.org.tw/web/stock/exright/dailyquo/exDailyQ_result.php"
FINMIND_DATA_URL = "https://api.finmindtrade.com/api/v4/data"

# Forbidden Stage A OHLC / calendar keywords (MUST NEVER be requested in Stage B)
_FORBIDDEN_STAGE_A_KEYWORDS: tuple[str, ...] = (
    "MI_INDEX",
    "dailyQuotes",
    "FMTQIK",
    "TaiwanStockPrice",
    "tradingStock",
)

# Official TWSE "no matching data" stat substrings (valid empty response, NOT an API failure)
_TWSE_VALID_EMPTY_STATS: tuple[str, ...] = (
    "很抱歉，沒有符合條件的資料",  # noqa: RUF001
    "查詢日期大於今日",
    "查詢日期小於",
    "沒有符合條件",
)

# Retryable HTTP status codes
_RETRYABLE_HTTP_STATUS = frozenset({429, 500, 502, 503, 504})

# Default rate limits
FINMIND_ANON_REQ_PER_HOUR = 300
FINMIND_TOKEN_REQ_PER_HOUR = 600
DEFAULT_TWSE_MIN_INTERVAL_S = 1.0
DEFAULT_TPEX_MIN_INTERVAL_S = 1.0

# Settlement-only dependencies established by EXP002A.4B Terminal Event Audit
MANDATORY_SETTLEMENT_DEPENDENCIES: tuple[dict[str, Any], ...] = (
    {
        "symbol": "2887I",
        "start_date": date(2025, 7, 24),
        "end_date": date(2025, 12, 31),
        "parent_symbols": ("2888",),
        "notes": (
            "Taishin Financial Series I preferred share (台新辛特) issued in "
            "2888 -> 0.6720*2887 + 0.175*2887I merger effective 2025-07-24; "
            "required for exact 2025-07 mid-month settlement."
        ),
    },
)

OPTIONAL_SETTLEMENT_DEPENDENCIES: tuple[dict[str, Any], ...] = (
    {
        "symbol": "2883B",
        "start_date": date(2021, 12, 30),
        "end_date": date(2025, 12, 31),
        "parent_symbols": ("2823",),
        "notes": (
            "KGI/CDF Series B preferred share for 2823 -> 0.80*2883 + 0.73*2883B + "
            "NT$11.50 merger (last selected 2021-09, 55 sessions before halt)."
        ),
    },
    {
        "symbol": "3716",
        "start_date": date(2024, 9, 2),
        "end_date": date(2025, 12, 31),
        "parent_symbols": ("1701",),
        "notes": (
            "CCPC Holding (中化控股) successor to 1701 (last selected 2023-02, "
            "360 sessions before halt)."
        ),
    },
    {
        "symbol": "3717",
        "start_date": date(2025, 8, 15),
        "end_date": date(2025, 12, 31),
        "parent_symbols": ("6288",),
        "notes": (
            "EOI Holding (聯嘉投控) successor to 6288 (last selected 2023-05, "
            "529 sessions before halt)."
        ),
    },
)

# Estimated payload sizes (bytes) for dry-run resource planning
_EST_RAW_BYTES_BY_DATASET: dict[str, int] = {
    "twse_twt49u": 180_000,
    "twse_twtauu": 8_000,
    "twse_twtb8u": 4_000,
    "tpex_exdailyq": 180_000,
    "finmind_split": 20_000,
    "finmind_dividend": 12_000,
    "finmind_capred": 2_000,
}
_EST_GZIP_RATIO = 0.20


class SecurityRole(StrEnum):
    """Explicit security role separating research ranking from settlement/benchmark use."""

    UNIVERSE_CONSTITUENT = "UNIVERSE_CONSTITUENT"
    BENCHMARK = "BENCHMARK"
    SETTLEMENT_ONLY = "SETTLEMENT_ONLY"


class RequestStatus(StrEnum):
    """Execution status of an individual Stage B manifest request."""

    NOT_FETCHED = "NOT_FETCHED"
    SUCCEEDED_NON_EMPTY = "SUCCEEDED_NON_EMPTY"
    SUCCEEDED_EMPTY = "SUCCEEDED_EMPTY"
    FAILED = "FAILED"
    QUARANTINED = "QUARANTINED"


class StageBGuardError(ValueError):
    """Raised when a Stage B safety guard is violated (Stage A endpoint, 2026 date, dup)."""


class SchemaDriftError(RuntimeError):
    """Raised when provider JSON structure drifts from the documented schema."""


class InvalidEmptyResponseError(RuntimeError):
    """Raised when an empty response lacks authoritative success semantics."""


class CacheIntegrityError(RuntimeError):
    """Raised when a cached gzip payload fails decompression, SHA-256, or schema checks."""


class TransportError(RuntimeError):
    """Transport or HTTP status error carrying structured retry metadata."""

    def __init__(
        self,
        message: str,
        *,
        http_status: int | None = None,
        retry_after_seconds: float | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.http_status = http_status
        self.retry_after_seconds = retry_after_seconds
        self.retryable = retryable


def redact_secrets(text: str, secrets: Sequence[str] = ()) -> str:
    """Strip secret tokens from logs, exceptions, and persisted diagnostic strings."""
    cleaned = str(text)
    for secret in secrets:
        if secret:
            cleaned = cleaned.replace(secret, "[REDACTED]")
    return cleaned


def sanitize_params(params: Mapping[str, Any]) -> dict[str, str]:
    """Return stringified query params with auth/token keys stripped."""
    safe = sanitize_metadata_params(params)
    return {str(k): str(v) for k, v in safe.items()}


def _assert_authorized_date(d: date, label: str) -> None:
    if d > MAX_AUTHORIZED_STAGE_B_DATE:
        raise StageBGuardError(
            f"{label}={d.isoformat()} exceeds authorized Stage B cutoff "
            f"{MAX_AUTHORIZED_STAGE_B_DATE.isoformat()} (2026 holdout forbidden)"
        )


def _assert_not_stage_a_endpoint(url: str, dataset: str, params: Mapping[str, Any]) -> None:
    haystack = f"{url} {dataset} {json.dumps(sanitize_params(params), ensure_ascii=False)}"
    for kw in _FORBIDDEN_STAGE_A_KEYWORDS:
        if kw.lower() in haystack.lower():
            raise StageBGuardError(
                f"Forbidden Stage A OHLC/calendar endpoint keyword {kw!r} detected in Stage B "
                f"request (dataset={dataset!r}, url={url!r})"
            )


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def _atomic_write_json(path: Path, obj: Any) -> None:
    raw = json.dumps(obj, indent=2, ensure_ascii=False).encode("utf-8")
    _atomic_write_bytes(path, raw)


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


def _to_roc_date(d: date) -> str:
    return f"{d.year - 1911}/{d.month:02d}/{d.day:02d}"


@dataclass(frozen=True)
class StageBScopeSecurity:
    """Single security in the Stage B corporate-action acquisition scope."""

    symbol: str
    role: SecurityRole
    start_date: date
    end_date: date
    included_in_research_ranking: bool
    settlement_parent_symbols: tuple[str, ...] = ()
    stage_a_price_rows: int | None = None
    stage_a_missing_sessions: int | None = None
    notes: str = ""

    def __post_init__(self) -> None:
        sym = str(self.symbol).strip()
        if not sym:
            raise ValueError("StageBScopeSecurity.symbol must be non-empty")
        object.__setattr__(self, "symbol", sym)
        role = SecurityRole(self.role)
        object.__setattr__(self, "role", role)
        if self.end_date < self.start_date:
            raise ValueError(f"{sym}: end_date {self.end_date} < start_date {self.start_date}")
        _assert_authorized_date(self.start_date, f"{sym}.start_date")
        _assert_authorized_date(self.end_date, f"{sym}.end_date")
        if role != SecurityRole.UNIVERSE_CONSTITUENT and self.included_in_research_ranking:
            raise StageBGuardError(
                f"Security {sym!r} with role={role.value} MUST NOT have "
                "included_in_research_ranking=True"
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "role": self.role.value,
            "start_date": self.start_date.isoformat(),
            "end_date": self.end_date.isoformat(),
            "included_in_research_ranking": self.included_in_research_ranking,
            "settlement_parent_symbols": list(self.settlement_parent_symbols),
            "stage_a_price_rows": self.stage_a_price_rows,
            "stage_a_missing_sessions": self.stage_a_missing_sessions,
            "notes": self.notes,
        }


@dataclass(frozen=True)
class StageBRequestSpec:
    """Single deterministic, deduplicated API request in the Stage B manifest."""

    request_id: str
    dedup_key: str
    provider: str
    dataset: str
    endpoint_url: str
    params: dict[str, str]
    symbol: str | None
    security_role: str
    start_date: str
    end_date: str
    capabilities: tuple[str, ...]
    schema_version: str = STAGE_B_REQUEST_SCHEMA_VERSION
    estimated_raw_bytes: int = 0

    def __post_init__(self) -> None:
        _assert_not_stage_a_endpoint(self.endpoint_url, self.dataset, self.params)
        _assert_authorized_date(date.fromisoformat(self.start_date), f"{self.request_id}.start")
        _assert_authorized_date(date.fromisoformat(self.end_date), f"{self.request_id}.end")
        sanitized = sanitize_params(self.params)
        object.__setattr__(self, "params", sanitized)
        if self.symbol is not None:
            object.__setattr__(self, "symbol", str(self.symbol).strip())

    def to_dict(self) -> dict[str, Any]:
        return asdict(self) | {"capabilities": list(self.capabilities)}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> StageBRequestSpec:
        return cls(
            request_id=str(data["request_id"]),
            dedup_key=str(data["dedup_key"]),
            provider=str(data["provider"]),
            dataset=str(data["dataset"]),
            endpoint_url=str(data["endpoint_url"]),
            params={str(k): str(v) for k, v in (data.get("params") or {}).items()},
            symbol=None if data.get("symbol") is None else str(data["symbol"]),
            security_role=str(data["security_role"]),
            start_date=str(data["start_date"]),
            end_date=str(data["end_date"]),
            capabilities=tuple(str(c) for c in (data.get("capabilities") or ())),
            schema_version=str(data.get("schema_version") or STAGE_B_REQUEST_SCHEMA_VERSION),
            estimated_raw_bytes=int(data.get("estimated_raw_bytes") or 0),
        )


@dataclass(frozen=True)
class StageBScope:
    """Complete dynamic Stage B scope with settlement checks and PIT contract."""

    required_securities: tuple[StageBScopeSecurity, ...]
    optional_securities: tuple[StageBScopeSecurity, ...]
    constituent_count: int
    benchmark_count: int
    settlement_only_count: int
    include_optional_settlement: bool
    settlement_dependencies: dict[str, Any]
    pit_safety_contract: dict[str, Any]
    union_csv_path: str
    stage_a_dir: str | None


def _inspect_stage_a_symbol_coverage(
    stage_a_dir: Path | None,
    symbol_windows: Mapping[str, tuple[date, date]],
) -> tuple[dict[str, dict[str, Any]], int | None, int | None]:
    """Read Stage A processed Parquet strictly read-only to verify symbol coverage."""
    if stage_a_dir is None:
        return {}, None, None
    px_path = stage_a_dir / "daily_prices.parquet"
    cal_path = stage_a_dir / "trading_calendar.parquet"
    if not px_path.is_file():
        return {}, None, None

    px_df = pd.read_parquet(px_path, columns=["date", "symbol"])
    px_df["symbol"] = px_df["symbol"].astype(str).str.strip()
    px_df["_d"] = pd.to_datetime(px_df["date"]).dt.date
    counts_by_sym = px_df["symbol"].value_counts().to_dict()
    total_all_market_rows = len(px_df)

    cal_dates: list[date] = []
    if cal_path.is_file():
        cal_df = pd.read_parquet(cal_path, columns=["date"])
        cal_dates = sorted(pd.to_datetime(cal_df["date"]).dt.date.unique().tolist())

    sym_dates_map: dict[str, set[date]] = {}
    if symbol_windows and cal_dates:
        sub = px_df.loc[px_df["symbol"].isin(set(symbol_windows.keys()))]
        for sym, grp in sub.groupby("symbol", sort=False):
            sym_dates_map[str(sym)] = set(grp["_d"].tolist())

    stats: dict[str, dict[str, Any]] = {}
    for sym, (w_start, w_end) in symbol_windows.items():
        n_rows = int(counts_by_sym.get(sym, 0))
        missing: int | None = None
        if cal_dates:
            expected = {d for d in cal_dates if w_start <= d <= w_end}
            observed = {d for d in sym_dates_map.get(sym, set()) if w_start <= d <= w_end}
            missing = len(expected - observed)
        stats[sym] = {"rows": n_rows, "missing_sessions": missing}

    total_required_rows = sum(stats[s]["rows"] for s in symbol_windows)
    return stats, total_all_market_rows, total_required_rows


def load_stage_b_scope(
    union_csv: Path = DEFAULT_UNION_CSV,
    *,
    stage_a_dir: Path | None = DEFAULT_STAGE_A_DIR,
    include_optional_settlement: bool = False,
    start_date: date = STAGE_B_START_DATE,
    end_date: date = MAX_AUTHORIZED_STAGE_B_DATE,
) -> StageBScope:
    """Dynamically construct Stage B acquisition scope from ``historical_constituent_union.csv``.

    Guarantees:
    - Reads ``symbol`` strictly as ``str`` so leading zeros (``"0050"``) and alphanumeric
      preferred-share tickers (``"2887I"``, ``"2883B"``) are preserved verbatim.
    - NEVER hardcodes historical constituent count.
    - Explicitly assigns ``UNIVERSE_CONSTITUENT``, ``BENCHMARK``, and ``SETTLEMENT_ONLY``.
    - Enforces ``included_in_research_ranking=False`` for ``BENCHMARK`` and ``SETTLEMENT_ONLY``.
    """
    _assert_authorized_date(start_date, "start_date")
    _assert_authorized_date(end_date, "end_date")
    if end_date < start_date:
        raise ValueError(f"end_date ({end_date}) < start_date ({start_date})")
    if not union_csv.is_file():
        raise FileNotFoundError(f"Historical constituent union CSV not found: {union_csv}")

    union_df = pd.read_csv(union_csv, dtype={"symbol": str})
    if "symbol" not in union_df.columns:
        raise ValueError(f"Missing 'symbol' column in {union_csv}")

    union_df["symbol"] = union_df["symbol"].astype(str).str.strip()
    if "is_benchmark" in union_df.columns:
        is_bm_col = (
            union_df["is_benchmark"].astype(str).str.strip().str.lower().isin({"true", "1", "yes"})
        )
    else:
        is_bm_col = union_df["symbol"] == "0050"

    constituent_syms = sorted(union_df.loc[~is_bm_col, "symbol"].unique().tolist())
    benchmark_syms = sorted(union_df.loc[is_bm_col, "symbol"].unique().tolist())
    if not constituent_syms:
        raise ValueError(f"No UNIVERSE_CONSTITUENT symbols found in {union_csv}")
    union_sym_set = set(constituent_syms) | set(benchmark_syms)

    # Gather date windows for Stage A verification
    all_windows: dict[str, tuple[date, date]] = {s: (start_date, end_date) for s in union_sym_set}
    for dep in MANDATORY_SETTLEMENT_DEPENDENCIES:
        all_windows[dep["symbol"]] = (dep["start_date"], dep["end_date"])
    for dep in OPTIONAL_SETTLEMENT_DEPENDENCIES:
        all_windows[dep["symbol"]] = (dep["start_date"], dep["end_date"])

    stage_a_stats, stage_a_all_rows, _ = _inspect_stage_a_symbol_coverage(stage_a_dir, all_windows)

    required: list[StageBScopeSecurity] = []
    for sym in constituent_syms:
        st = stage_a_stats.get(sym, {})
        required.append(
            StageBScopeSecurity(
                symbol=sym,
                role=SecurityRole.UNIVERSE_CONSTITUENT,
                start_date=start_date,
                end_date=end_date,
                included_in_research_ranking=True,
                stage_a_price_rows=st.get("rows"),
                stage_a_missing_sessions=st.get("missing_sessions"),
            )
        )
    for sym in benchmark_syms:
        st = stage_a_stats.get(sym, {})
        required.append(
            StageBScopeSecurity(
                symbol=sym,
                role=SecurityRole.BENCHMARK,
                start_date=start_date,
                end_date=end_date,
                included_in_research_ranking=False,
                stage_a_price_rows=st.get("rows"),
                stage_a_missing_sessions=st.get("missing_sessions"),
                notes="Benchmark reference ETF; excluded from cross-sectional stock ranking.",
            )
        )

    mandatory_settlement_syms: list[str] = []
    for dep in MANDATORY_SETTLEMENT_DEPENDENCIES:
        sym = str(dep["symbol"]).strip()
        if sym in union_sym_set:
            continue
        st = stage_a_stats.get(sym, {})
        required.append(
            StageBScopeSecurity(
                symbol=sym,
                role=SecurityRole.SETTLEMENT_ONLY,
                start_date=dep["start_date"],
                end_date=min(dep["end_date"], end_date),
                included_in_research_ranking=False,
                settlement_parent_symbols=tuple(dep["parent_symbols"]),
                stage_a_price_rows=st.get("rows"),
                stage_a_missing_sessions=st.get("missing_sessions"),
                notes=str(dep["notes"]),
            )
        )
        mandatory_settlement_syms.append(sym)

    optional_list: list[StageBScopeSecurity] = []
    for dep in OPTIONAL_SETTLEMENT_DEPENDENCIES:
        sym = str(dep["symbol"]).strip()
        if sym in union_sym_set:
            continue
        st = stage_a_stats.get(sym, {})
        sec = StageBScopeSecurity(
            symbol=sym,
            role=SecurityRole.SETTLEMENT_ONLY,
            start_date=dep["start_date"],
            end_date=min(dep["end_date"], end_date),
            included_in_research_ranking=False,
            settlement_parent_symbols=tuple(dep["parent_symbols"]),
            stage_a_price_rows=st.get("rows"),
            stage_a_missing_sessions=st.get("missing_sessions"),
            notes=str(dep["notes"]),
        )
        optional_list.append(sec)
        if include_optional_settlement:
            required.append(sec)

    required_sym_set = {s.symbol for s in required}
    req_stage_a_rows = (
        sum(int(s.stage_a_price_rows or 0) for s in required) if stage_a_stats else None
    )
    opt_stage_a_rows = (
        sum(int(s.stage_a_price_rows or 0) for s in optional_list) if stage_a_stats else None
    )

    settlement_dependencies: dict[str, Any] = {
        "required_mappings": [
            {
                "terminated_symbol": "2448",
                "successors": ["3714"],
                "ratios": {"3714": "0.5"},
                "effective_date": "2021-01-06",
                "all_successors_in_union": "3714" in union_sym_set,
                "all_successors_in_stage_b_scope": "3714" in required_sym_set,
                "stage_a_coverage": {
                    "2448": stage_a_stats.get("2448"),
                    "3714": stage_a_stats.get("3714"),
                },
            },
            {
                "terminated_symbol": "2888",
                "successors": ["2887", "2887I"],
                "ratios": {"2887": "0.6720", "2887I": "0.175"},
                "effective_date": "2025-07-24",
                "all_successors_in_union": ("2887" in union_sym_set) and ("2887I" in union_sym_set),
                "all_successors_in_stage_b_scope": ("2887" in required_sym_set)
                and ("2887I" in required_sym_set),
                "required_2887I_window": {
                    "start_date": "2025-07-24",
                    "end_date": "2025-12-31",
                    "stage_a_rows": (stage_a_stats.get("2887I") or {}).get("rows"),
                    "stage_a_missing_sessions": (stage_a_stats.get("2887I") or {}).get(
                        "missing_sessions"
                    ),
                },
                "stage_a_coverage": {
                    "2888": stage_a_stats.get("2888"),
                    "2887": stage_a_stats.get("2887"),
                    "2887I": stage_a_stats.get("2887I"),
                },
            },
        ],
        "optional_dependencies": [s.to_dict() for s in optional_list],
        "stage_a_summary": {
            "all_market_rows": stage_a_all_rows,
            "required_scope_rows": req_stage_a_rows,
            "optional_dependencies_rows": opt_stage_a_rows,
        },
        "include_optional_settlement": include_optional_settlement,
    }

    pit_safety_contract: dict[str, Any] = {
        "evidence_reference_only": True,
        "termination_evidence_csv": str(DEFAULT_TERMINATION_EVIDENCE_CSV),
        "terminal_revisions_csv": str(DEFAULT_TERMINAL_REVISIONS_CSV),
        "prohibit_backfilling_final_terms_onto_initial_announcement": True,
        "require_event_revision_history": True,
        "note": (
            "historical_termination_evidence.csv is read-only audit evidence. "
            "Final merger exchange ratios, cash amounts, and delisting schedules MUST NOT "
            "be assigned to the initial announcement available_at timestamp. "
            "Downstream terminal settlement MUST consume immutable versioned revisions "
            "(e.g., terminal_event_revisions.csv) keyed by (event_id, revision, available_at)."
        ),
    }

    return StageBScope(
        required_securities=tuple(required),
        optional_securities=tuple(optional_list),
        constituent_count=len(constituent_syms),
        benchmark_count=len(benchmark_syms),
        settlement_only_count=sum(1 for s in required if s.role == SecurityRole.SETTLEMENT_ONLY),
        include_optional_settlement=include_optional_settlement,
        settlement_dependencies=settlement_dependencies,
        pit_safety_contract=pit_safety_contract,
        union_csv_path=str(union_csv),
        stage_a_dir=str(stage_a_dir) if stage_a_dir is not None else None,
    )


def _make_request_spec(
    *,
    request_id: str,
    provider: str,
    dataset: str,
    endpoint_url: str,
    params: Mapping[str, str],
    symbol: str | None,
    security_role: str,
    start_date: date,
    end_date: date,
    capabilities: tuple[str, ...],
) -> StageBRequestSpec:
    safe_params = sanitize_params(params)
    dedup_raw = json.dumps(
        {
            "provider": provider,
            "dataset": dataset,
            "endpoint_url": endpoint_url,
            "params": dict(sorted(safe_params.items())),
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    dedup_key = hashlib.sha256(dedup_raw.encode("utf-8")).hexdigest()[:24]
    return StageBRequestSpec(
        request_id=request_id,
        dedup_key=dedup_key,
        provider=provider,
        dataset=dataset,
        endpoint_url=endpoint_url,
        params=safe_params,
        symbol=symbol,
        security_role=security_role,
        start_date=start_date.isoformat(),
        end_date=end_date.isoformat(),
        capabilities=capabilities,
        schema_version=STAGE_B_REQUEST_SCHEMA_VERSION,
        estimated_raw_bytes=_EST_RAW_BYTES_BY_DATASET.get(dataset, 8_000),
    )


def build_stage_b_manifest(
    scope: StageBScope,
    *,
    providers_filter: Sequence[str] | None = None,
    generated_at: datetime | None = None,
) -> dict[str, Any]:
    """Dynamically build the deduplicated Stage B API request manifest and estimates."""
    allowed_providers = (
        frozenset(p.strip().lower() for p in providers_filter if p.strip())
        if providers_filter
        else None
    )
    gen_ts = (generated_at or datetime.now(tz=TAIPEI_TZ)).isoformat()

    min_start = min(s.start_date for s in scope.required_securities)
    max_end = max(s.end_date for s in scope.required_securities)
    years = list(range(min_start.year, max_end.year + 1))

    candidates: list[StageBRequestSpec] = []

    # 1. Official TWSE / TPEx market-wide bulk corporate action endpoints
    for yr in years:
        y_start = max(min_start, date(yr, 1, 1))
        y_end = min(max_end, date(yr, 12, 31))
        candidates.append(
            _make_request_spec(
                request_id=f"twse_twt49u_{yr}",
                provider="twse",
                dataset="twse_twt49u",
                endpoint_url=TWSE_TWT49U_URL,
                params={
                    "startDate": y_start.strftime("%Y%m%d"),
                    "endDate": y_end.strftime("%Y%m%d"),
                    "response": "json",
                },
                symbol=None,
                security_role="ALL_TWSE",
                start_date=y_start,
                end_date=y_end,
                capabilities=("CASH_DIVIDEND", "STOCK_DIVIDEND", "RIGHTS_ISSUE"),
            )
        )
        candidates.append(
            _make_request_spec(
                request_id=f"twse_twtauu_{yr}",
                provider="twse",
                dataset="twse_twtauu",
                endpoint_url=TWSE_TWTAUU_URL,
                params={
                    "startDate": y_start.strftime("%Y%m%d"),
                    "endDate": y_end.strftime("%Y%m%d"),
                    "response": "json",
                },
                symbol=None,
                security_role="ALL_TWSE",
                start_date=y_start,
                end_date=y_end,
                capabilities=("CAPITAL_REDUCTION",),
            )
        )
        candidates.append(
            _make_request_spec(
                request_id=f"tpex_exdailyq_{yr}",
                provider="tpex",
                dataset="tpex_exdailyq",
                endpoint_url=TPEX_EXDAILYQ_URL,
                params={
                    "l": "zh-tw",
                    "d": _to_roc_date(y_start),
                    "ed": _to_roc_date(y_end),
                },
                symbol=None,
                security_role="ALL_TPEX",
                start_date=y_start,
                end_date=y_end,
                capabilities=("CASH_DIVIDEND", "STOCK_DIVIDEND", "RIGHTS_ISSUE"),
            )
        )

    candidates.append(
        _make_request_spec(
            request_id=f"twse_twtb8u_{min_start.year}_{max_end.year}",
            provider="twse",
            dataset="twse_twtb8u",
            endpoint_url=TWSE_TWTB8U_URL,
            params={
                "startDate": min_start.strftime("%Y%m%d"),
                "endDate": max_end.strftime("%Y%m%d"),
                "response": "json",
            },
            symbol=None,
            security_role="ALL_TWSE",
            start_date=min_start,
            end_date=max_end,
            capabilities=("PAR_VALUE_CHANGE",),
        )
    )

    # 2. FinMind market-wide splits
    candidates.append(
        _make_request_spec(
            request_id=f"finmind_split_{min_start.year}_{max_end.year}",
            provider="finmind",
            dataset="finmind_split",
            endpoint_url=FINMIND_DATA_URL,
            params={
                "dataset": "TaiwanStockSplitPrice",
                "start_date": min_start.isoformat(),
                "end_date": max_end.isoformat(),
            },
            symbol=None,
            security_role="ALL_MARKET",
            start_date=min_start,
            end_date=max_end,
            capabilities=("STOCK_SPLIT", "REVERSE_SPLIT", "PAR_VALUE_CHANGE"),
        )
    )

    # 3. FinMind per-symbol dividends & capital reductions
    for sec in sorted(scope.required_securities, key=lambda x: (x.role.value, x.symbol)):
        candidates.append(
            _make_request_spec(
                request_id=f"finmind_dividend_{sec.symbol}",
                provider="finmind",
                dataset="finmind_dividend",
                endpoint_url=FINMIND_DATA_URL,
                params={
                    "dataset": "TaiwanStockDividend",
                    "data_id": sec.symbol,
                    "start_date": sec.start_date.isoformat(),
                    "end_date": sec.end_date.isoformat(),
                },
                symbol=sec.symbol,
                security_role=sec.role.value,
                start_date=sec.start_date,
                end_date=sec.end_date,
                capabilities=("CASH_DIVIDEND", "STOCK_DIVIDEND", "RIGHTS_ISSUE"),
            )
        )
        # ETFs do not have TaiwanStockCapitalReductionReferencePrice requests by default
        if sec.role != SecurityRole.BENCHMARK:
            candidates.append(
                _make_request_spec(
                    request_id=f"finmind_capred_{sec.symbol}",
                    provider="finmind",
                    dataset="finmind_capred",
                    endpoint_url=FINMIND_DATA_URL,
                    params={
                        "dataset": "TaiwanStockCapitalReductionReferencePrice",
                        "data_id": sec.symbol,
                        "start_date": sec.start_date.isoformat(),
                        "end_date": sec.end_date.isoformat(),
                    },
                    symbol=sec.symbol,
                    security_role=sec.role.value,
                    start_date=sec.start_date,
                    end_date=sec.end_date,
                    capabilities=("CAPITAL_REDUCTION",),
                )
            )

    # Deduplicate deterministically and filter by provider if requested
    seen_ids: set[str] = set()
    seen_keys: set[str] = set()
    requests: list[StageBRequestSpec] = []
    duplicates_dropped = 0
    for req in candidates:
        if allowed_providers is not None and req.provider.lower() not in allowed_providers:
            continue
        if req.request_id in seen_ids or req.dedup_key in seen_keys:
            duplicates_dropped += 1
            continue
        seen_ids.add(req.request_id)
        seen_keys.add(req.dedup_key)
        requests.append(req)

    by_provider: dict[str, int] = {}
    by_dataset: dict[str, int] = {}
    by_role: dict[str, int] = {}
    est_raw_bytes_total = 0
    for req in requests:
        by_provider[req.provider] = by_provider.get(req.provider, 0) + 1
        by_dataset[req.dataset] = by_dataset.get(req.dataset, 0) + 1
        by_role[req.security_role] = by_role.get(req.security_role, 0) + 1
        est_raw_bytes_total += req.estimated_raw_bytes

    est_gzip_bytes_total = round(est_raw_bytes_total * _EST_GZIP_RATIO)
    est_stage_b_ca_parquet_bytes = 25_000_000
    stage_a_req_rows = scope.settlement_dependencies["stage_a_summary"].get("required_scope_rows")
    est_tri_bytes = int(stage_a_req_rows) * 96 if stage_a_req_rows is not None else 0

    finmind_reqs = by_provider.get("finmind", 0)
    official_reqs = sum(v for k, v in by_provider.items() if k != "finmind")
    anon_seconds = official_reqs * 1.5 + (finmind_reqs / FINMIND_ANON_REQ_PER_HOUR) * 3600.0
    token_seconds = official_reqs * 1.5 + (finmind_reqs / FINMIND_TOKEN_REQ_PER_HOUR) * 3600.0

    # Optional dependency incremental cost (excluded unless include_optional_settlement=True)
    opt_excluded = [
        s
        for s in scope.optional_securities
        if s.symbol not in {r.symbol for r in scope.required_securities}
    ]
    opt_extra_requests = len(opt_excluded) * 2
    opt_extra_raw_bytes = len(opt_excluded) * (
        _EST_RAW_BYTES_BY_DATASET["finmind_dividend"] + _EST_RAW_BYTES_BY_DATASET["finmind_capred"]
    )
    opt_extra_stage_a_rows = sum(int(s.stage_a_price_rows or 0) for s in opt_excluded)

    return {
        "schema_version": STAGE_B_MANIFEST_SCHEMA_VERSION,
        "generated_at": gen_ts,
        "mode": "DRY_RUN_PREPARATION_ONLY",
        "authorized_date_range": {
            "start_date": min_start.isoformat(),
            "end_date": max_end.isoformat(),
            "max_authorized_date": MAX_AUTHORIZED_STAGE_B_DATE.isoformat(),
            "holdout_2026_blocked": True,
        },
        "stage_a_ohlc_redownload_blocked": True,
        "token_storage_policy": "IN_MEMORY_HEADER_ONLY_NEVER_PERSISTED",
        "scope_summary": {
            "total_required_symbols": len(scope.required_securities),
            "universe_constituents": scope.constituent_count,
            "benchmarks": scope.benchmark_count,
            "settlement_only": scope.settlement_only_count,
            "include_optional_settlement": scope.include_optional_settlement,
            "union_csv_path": scope.union_csv_path,
            "stage_a_dir": scope.stage_a_dir,
            "roles_excluded_from_ranking": [
                s.symbol for s in scope.required_securities if not s.included_in_research_ranking
            ],
        },
        "request_summary": {
            "total_requests": len(requests),
            "official_bulk_requests": official_reqs,
            "finmind_requests": finmind_reqs,
            "duplicates_dropped": duplicates_dropped,
            "by_provider": dict(sorted(by_provider.items())),
            "by_dataset": dict(sorted(by_dataset.items())),
            "by_security_role": dict(sorted(by_role.items())),
        },
        "rate_limit_and_runtime_estimates": {
            "twse": {
                "min_interval_seconds": DEFAULT_TWSE_MIN_INTERVAL_S,
                "requests": by_provider.get("twse", 0),
                "estimated_minutes": round(by_provider.get("twse", 0) * 1.5 / 60.0, 2),
            },
            "tpex": {
                "min_interval_seconds": DEFAULT_TPEX_MIN_INTERVAL_S,
                "requests": by_provider.get("tpex", 0),
                "estimated_minutes": round(by_provider.get("tpex", 0) * 1.5 / 60.0, 2),
            },
            "finmind_anonymous": {
                "requests_per_hour": FINMIND_ANON_REQ_PER_HOUR,
                "min_interval_seconds": 3600.0 / FINMIND_ANON_REQ_PER_HOUR,
                "requests": finmind_reqs,
                "estimated_total_stage_b_minutes": round(anon_seconds / 60.0, 1),
                "estimated_total_stage_b_hours": round(anon_seconds / 3600.0, 2),
            },
            "finmind_free_token": {
                "requests_per_hour": FINMIND_TOKEN_REQ_PER_HOUR,
                "min_interval_seconds": 3600.0 / FINMIND_TOKEN_REQ_PER_HOUR,
                "requests": finmind_reqs,
                "estimated_total_stage_b_minutes": round(token_seconds / 60.0, 1),
                "estimated_total_stage_b_hours": round(token_seconds / 3600.0, 2),
            },
        },
        "storage_and_transfer_estimates": {
            "unit_definitions": {
                "decimal_MB": "1,000,000 bytes (SI)",
                "binary_MiB": "1,048,576 bytes (1024^2, IEC)",
                "decimal_GB": "1,000,000,000 bytes (SI)",
                "binary_GiB": "1,073,741,824 bytes (1024^3, IEC)",
            },
            "stage_b_raw_uncompressed_payload_est": _format_size_entry(
                est_raw_bytes_total,
                classification="estimated",
                kind="network_transfer_payload_uncompressed",
                layer="raw",
            ),
            "stage_b_raw_gzip_disk_est": _format_size_entry(
                est_gzip_bytes_total,
                classification="estimated",
                kind="disk_usage",
                layer="raw",
            ),
            "stage_b_processed_corporate_actions_parquet_est": _format_size_entry(
                est_stage_b_ca_parquet_bytes,
                classification="estimated",
                kind="disk_usage",
                layer="processed",
            ),
            "stage_b_derived_tri_parquet_est": _format_size_entry(
                est_tri_bytes,
                classification="estimated",
                kind="disk_usage",
                layer="derived",
            ),
        },
        "optional_dependencies_assessment": {
            "symbols": [s.symbol for s in opt_excluded],
            "additional_requests_if_enabled": opt_extra_requests,
            "additional_stage_a_rows": opt_extra_stage_a_rows,
            "additional_raw_payload_est": _format_size_entry(
                opt_extra_raw_bytes,
                classification="estimated",
                kind="network_transfer_payload_uncompressed",
                layer="raw",
            ),
            "additional_minutes_anon_finmind": round(
                (opt_extra_requests / FINMIND_ANON_REQ_PER_HOUR) * 60.0, 2
            ),
            "additional_minutes_token_finmind": round(
                (opt_extra_requests / FINMIND_TOKEN_REQ_PER_HOUR) * 60.0, 2
            ),
            "enforced_in_default_scope": False,
        },
        "settlement_dependencies": scope.settlement_dependencies,
        "pit_safety_contract": scope.pit_safety_contract,
        "securities": [s.to_dict() for s in scope.required_securities],
        "requests": [r.to_dict() for r in requests],
    }


def validate_manifest_document(manifest: Mapping[str, Any]) -> dict[str, Any]:
    """Verify structural, PIT, dedup, role, and secret-redaction invariants on a manifest."""
    errors: list[str] = []
    requests_raw = manifest.get("requests") or []
    seen_ids: set[str] = set()
    seen_keys: set[str] = set()
    forbidden_param_keys = {"token", "api_key", "apikey", "authorization", "secret", "password"}

    for idx, r in enumerate(requests_raw):
        rid = str(r.get("request_id", ""))
        dkey = str(r.get("dedup_key", ""))
        url = str(r.get("endpoint_url", ""))
        ds = str(r.get("dataset", ""))
        params = r.get("params") or {}

        if rid in seen_ids:
            errors.append(f"Duplicate request_id: {rid}")
        seen_ids.add(rid)
        if dkey in seen_keys:
            errors.append(f"Duplicate dedup_key: {dkey} ({rid})")
        seen_keys.add(dkey)

        try:
            _assert_not_stage_a_endpoint(url, ds, params)
            _assert_authorized_date(date.fromisoformat(str(r["start_date"])), f"{rid}.start_date")
            _assert_authorized_date(date.fromisoformat(str(r["end_date"])), f"{rid}.end_date")
        except (StageBGuardError, KeyError, ValueError) as exc:
            errors.append(f"Request[{idx}] {rid}: {exc}")

        bad_keys = [k for k in params if str(k).strip().lower() in forbidden_param_keys]
        if bad_keys:
            errors.append(f"Request {rid} contains forbidden secret param keys: {bad_keys}")

    # Verify non-constituent roles are excluded from ranking
    for sec in manifest.get("securities") or []:
        role = str(sec.get("role", ""))
        if role != SecurityRole.UNIVERSE_CONSTITUENT.value and bool(
            sec.get("included_in_research_ranking")
        ):
            errors.append(
                f"Security {sec.get('symbol')!r} role={role} leaked into research ranking!"
            )

    return {
        "valid": len(errors) == 0,
        "request_count": len(requests_raw),
        "unique_request_ids": len(seen_ids),
        "unique_dedup_keys": len(seen_keys),
        "errors": errors,
    }


@dataclass(frozen=True)
class RawHttpResponse:
    """Raw HTTP response retaining verbatim bytes for SHA-256 and gzip archiving."""

    status_code: int
    body_bytes: bytes
    headers: Mapping[str, str] = field(default_factory=dict)


@runtime_checkable
class StageBTransport(Protocol):
    """Injectable raw-byte HTTP transport enabling 100% offline failure-recovery tests."""

    def fetch(
        self,
        url: str,
        *,
        params: Mapping[str, str],
        headers: Mapping[str, str],
        timeout: float = 30.0,
    ) -> RawHttpResponse: ...


class UrllibStageBTransport:
    """Standard-library raw-byte HTTP transport with secret-safe error reporting."""

    def __init__(self, *, user_agent: str = "TWQuant-StageB/0.1") -> None:
        self._user_agent = user_agent

    def fetch(
        self,
        url: str,
        *,
        params: Mapping[str, str],
        headers: Mapping[str, str],
        timeout: float = 30.0,
    ) -> RawHttpResponse:
        full_url = url
        if params:
            query = urllib.parse.urlencode(params)
            sep = "&" if "?" in url else "?"
            full_url = f"{url}{sep}{query}"

        req_headers = {"User-Agent": self._user_agent}
        req_headers.update(headers)
        secrets = [str(v).replace("Bearer ", "") for k, v in headers.items() if "auth" in k.lower()]

        request = urllib.request.Request(full_url, headers=req_headers)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as resp:
                body = resp.read()
                hdrs = {str(k).lower(): str(v) for k, v in resp.headers.items()}
                return RawHttpResponse(status_code=int(resp.status), body_bytes=body, headers=hdrs)
        except urllib.error.HTTPError as exc:
            body = exc.read() if exc.fp is not None else b""
            hdrs = {str(k).lower(): str(v) for k, v in (exc.headers or {}).items()}
            retry_after_raw = hdrs.get("retry-after")
            retry_after: float | None = None
            if retry_after_raw is not None:
                try:
                    retry_after = float(retry_after_raw)
                except ValueError:
                    retry_after = None
            msg = redact_secrets(f"HTTP {exc.code} for {url}: {exc.reason}", secrets)
            if exc.code in _RETRYABLE_HTTP_STATUS:
                raise TransportError(
                    msg,
                    http_status=int(exc.code),
                    retry_after_seconds=retry_after,
                    retryable=True,
                ) from exc
            return RawHttpResponse(status_code=int(exc.code), body_bytes=body, headers=hdrs)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            msg = redact_secrets(f"Network error for {url}: {exc}", secrets)
            raise TransportError(msg, retryable=True) from exc


class ProviderRateLimiter:
    """Independent per-provider rate limiter with cooldown support and injectable clock."""

    def __init__(
        self,
        *,
        provider: str,
        min_interval_seconds: float,
        clock: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.provider = provider
        self.min_interval_seconds = max(0.0, float(min_interval_seconds))
        self._clock = clock
        self._sleep = sleep_fn
        self._next_allowed_at: float = 0.0
        self.total_wait_seconds: float = 0.0
        self.acquire_count: int = 0

    def acquire(self) -> float:
        now = self._clock()
        wait = max(0.0, self._next_allowed_at - now)
        if wait > 0.0:
            self._sleep(wait)
            self.total_wait_seconds += wait
            now = self._clock()
        self._next_allowed_at = now + self.min_interval_seconds
        self.acquire_count += 1
        return wait

    def apply_cooldown(self, delay_seconds: float) -> None:
        target = self._clock() + max(0.0, float(delay_seconds))
        if target > self._next_allowed_at:
            self._next_allowed_at = target


def build_default_rate_limiters(
    *,
    finmind_has_token: bool,
    clock: Callable[[], float] = time.monotonic,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, ProviderRateLimiter]:
    """Construct independent limiters for TWSE, TPEx, and FinMind."""
    fm_rph = FINMIND_TOKEN_REQ_PER_HOUR if finmind_has_token else FINMIND_ANON_REQ_PER_HOUR
    return {
        "twse": ProviderRateLimiter(
            provider="twse",
            min_interval_seconds=DEFAULT_TWSE_MIN_INTERVAL_S,
            clock=clock,
            sleep_fn=sleep_fn,
        ),
        "tpex": ProviderRateLimiter(
            provider="tpex",
            min_interval_seconds=DEFAULT_TPEX_MIN_INTERVAL_S,
            clock=clock,
            sleep_fn=sleep_fn,
        ),
        "finmind": ProviderRateLimiter(
            provider="finmind",
            min_interval_seconds=3600.0 / float(fm_rph),
            clock=clock,
            sleep_fn=sleep_fn,
        ),
    }


@dataclass(frozen=True)
class PayloadValidationResult:
    """Validated result distinguishing non-empty success from authoritative empty success."""

    status: RequestStatus
    row_count: int
    is_empty_authoritative: bool
    schema_note: str = ""


def validate_stage_b_payload(dataset: str, raw_bytes: bytes) -> PayloadValidationResult:
    """Strictly validate raw response bytes against provider-specific schemas.

    Distinguishes:
    - ``SUCCEEDED_NON_EMPTY``: valid schema with ``row_count > 0``
    - ``SUCCEEDED_EMPTY``: documented authoritative empty response (``row_count == 0``)
    Raises ``SchemaDriftError`` or ``InvalidEmptyResponseError`` on malformed, HTML,
    truncated, drifted, or non-authoritative empty responses.
    """
    if not raw_bytes or not raw_bytes.strip():
        raise InvalidEmptyResponseError(f"{dataset}: empty response body (0 bytes)")

    text_head = raw_bytes[:128].decode("utf-8", errors="ignore").lstrip().lower()
    if text_head.startswith(("<!doctype", "<html", "<head", "<body", "<script")):
        raise SchemaDriftError(f"{dataset}: HTML error page returned instead of JSON")

    try:
        text = raw_bytes.decode("utf-8")
        payload = json.loads(text)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SchemaDriftError(f"{dataset}: invalid or truncated JSON ({exc})") from exc

    if not isinstance(payload, Mapping):
        raise SchemaDriftError(f"{dataset}: expected JSON object, got {type(payload).__name__}")

    if dataset in ("twse_twt49u", "twse_twtauu", "twse_twtb8u"):
        stat = str(payload.get("stat", "")).strip()
        if stat == "OK":
            data = payload.get("data")
            fields = payload.get("fields")
            if not isinstance(data, list) or not isinstance(fields, list):
                raise SchemaDriftError(f"{dataset}: stat=OK missing list 'data' or 'fields'")
            if data:
                min_cols = (
                    11 if dataset == "twse_twt49u" else (10 if dataset == "twse_twtauu" else 1)
                )
                sample = data[0]
                if not isinstance(sample, list) or len(sample) < min_cols:
                    raise SchemaDriftError(
                        f"{dataset}: row schema drift (expected list len >= {min_cols})"
                    )
                return PayloadValidationResult(
                    status=RequestStatus.SUCCEEDED_NON_EMPTY,
                    row_count=len(data),
                    is_empty_authoritative=False,
                    schema_note="twse_ok",
                )
            return PayloadValidationResult(
                status=RequestStatus.SUCCEEDED_EMPTY,
                row_count=0,
                is_empty_authoritative=True,
                schema_note="twse_ok_empty_list",
            )
        if any(tok in stat for tok in _TWSE_VALID_EMPTY_STATS):
            return PayloadValidationResult(
                status=RequestStatus.SUCCEEDED_EMPTY,
                row_count=0,
                is_empty_authoritative=True,
                schema_note="twse_official_empty_stat",
            )
        if not stat:
            raise InvalidEmptyResponseError(f"{dataset}: missing 'stat' field")
        raise SchemaDriftError(f"{dataset}: unexpected TWSE stat={stat!r}")

    if dataset == "tpex_exdailyq":
        if "tables" not in payload:
            raise SchemaDriftError(
                "tpex_exdailyq: missing 'tables' key (possible legacy aaData schema drift)"
            )
        tables = payload.get("tables")
        if not isinstance(tables, list):
            raise SchemaDriftError("tpex_exdailyq: 'tables' must be a list")
        if not tables:
            return PayloadValidationResult(
                status=RequestStatus.SUCCEEDED_EMPTY,
                row_count=0,
                is_empty_authoritative=True,
                schema_note="tpex_empty_tables",
            )
        t0 = tables[0]
        if not isinstance(t0, Mapping) or "data" not in t0:
            raise SchemaDriftError("tpex_exdailyq: tables[0] missing 'data' key")
        rows = t0.get("data")
        if not isinstance(rows, list):
            raise SchemaDriftError("tpex_exdailyq: tables[0].data must be a list")
        if not rows:
            return PayloadValidationResult(
                status=RequestStatus.SUCCEEDED_EMPTY,
                row_count=0,
                is_empty_authoritative=True,
                schema_note="tpex_ok_empty_data",
            )
        sample = rows[0]
        if not isinstance(sample, list) or len(sample) < 15:
            raise SchemaDriftError("tpex_exdailyq: row schema drift (expected list len >= 15)")
        return PayloadValidationResult(
            status=RequestStatus.SUCCEEDED_NON_EMPTY,
            row_count=len(rows),
            is_empty_authoritative=False,
            schema_note="tpex_tables_ok",
        )

    if dataset.startswith("finmind_"):
        if "status" not in payload or "data" not in payload:
            raise SchemaDriftError(f"{dataset}: missing 'status' or 'data' field")
        status_val = payload.get("status")
        msg = str(payload.get("msg", "")).strip()
        data = payload.get("data")
        if status_val not in (200, "200") or "success" not in msg.lower():
            raise InvalidEmptyResponseError(
                f"{dataset}: non-success FinMind envelope status={status_val!r}, msg={msg!r}"
            )
        if not isinstance(data, list):
            raise SchemaDriftError(f"{dataset}: FinMind 'data' field must be a list")
        if not data:
            return PayloadValidationResult(
                status=RequestStatus.SUCCEEDED_EMPTY,
                row_count=0,
                is_empty_authoritative=True,
                schema_note="finmind_200_success_empty",
            )
        sample = data[0]
        if not isinstance(sample, Mapping):
            raise SchemaDriftError(f"{dataset}: FinMind data[0] must be an object")
        req_keys = (
            {"date", "stock_id"} if dataset != "finmind_split" else {"date", "stock_id", "type"}
        )
        missing_keys = sorted(req_keys - set(sample.keys()))
        if missing_keys:
            raise SchemaDriftError(f"{dataset}: FinMind row missing keys {missing_keys}")
        return PayloadValidationResult(
            status=RequestStatus.SUCCEEDED_NON_EMPTY,
            row_count=len(data),
            is_empty_authoritative=False,
            schema_note="finmind_200_ok",
        )

    raise SchemaDriftError(f"Unknown Stage B dataset: {dataset!r}")


class StageBAcquisitionPipeline:
    """Isolated, resumable Stage B raw-acquisition orchestrator."""

    def __init__(
        self,
        *,
        stage_b_dir: Path = DEFAULT_STAGE_B_DIR,
        union_csv: Path = DEFAULT_UNION_CSV,
        stage_a_dir: Path | None = DEFAULT_STAGE_A_DIR,
        output_dir: Path = DEFAULT_OUTPUT_DIR,
        finmind_token: str | None = None,
        include_optional_settlement: bool = False,
        transport: StageBTransport | None = None,
        rate_limiters: Mapping[str, ProviderRateLimiter] | None = None,
        max_retries: int = 3,
        backoff_base_seconds: float = 1.0,
        max_backoff_seconds: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.stage_b_dir = Path(stage_b_dir)
        self.union_csv = Path(union_csv)
        self.stage_a_dir = Path(stage_a_dir) if stage_a_dir is not None else None
        self.output_dir = Path(output_dir)
        self._finmind_token = finmind_token.strip() if finmind_token else None
        self.include_optional_settlement = bool(include_optional_settlement)
        self._transport = transport or UrllibStageBTransport()
        self._sleep = sleep_fn
        self._clock = clock
        self._max_retries = max(0, int(max_retries))
        self._backoff_base = max(0.0, float(backoff_base_seconds))
        self._max_backoff = max(self._backoff_base, float(max_backoff_seconds))
        self.rate_limiters: dict[str, ProviderRateLimiter] = (
            dict(rate_limiters)
            if rate_limiters is not None
            else build_default_rate_limiters(
                finmind_has_token=bool(self._finmind_token),
                clock=clock,
                sleep_fn=sleep_fn,
            )
        )

        # Isolated directory layout
        self.manifest_path = self.stage_b_dir / "manifest" / "stage_b_request_manifest.json"
        self.raw_dir = self.stage_b_dir / "raw"
        self.state_path = self.stage_b_dir / "state" / "fetch_state.jsonl"
        self.coverage_path = self.stage_b_dir / "state" / "provider_coverage.json"
        self.quarantine_dir = self.stage_b_dir / "quarantine"

    def _raw_path_for(self, req: StageBRequestSpec) -> Path:
        return self.raw_dir / req.dataset / f"{req.request_id}.json.gz"

    def _secrets(self) -> tuple[str, ...]:
        return (self._finmind_token,) if self._finmind_token else ()

    def _load_state(self) -> dict[str, dict[str, Any]]:
        latest: dict[str, dict[str, Any]] = {}
        if not self.state_path.is_file():
            return latest
        for line in self.state_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            rid = str(rec.get("request_id", ""))
            if rid:
                latest[rid] = rec
        return latest

    def _append_state(self, record: Mapping[str, Any]) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        safe_line = redact_secrets(json.dumps(dict(record), ensure_ascii=False), self._secrets())
        with self.state_path.open("a", encoding="utf-8") as fh:
            fh.write(safe_line + "\n")
            fh.flush()
            os.fsync(fh.fileno())

    def _quarantine_file(self, path: Path, request_id: str, reason: str) -> Path | None:
        if not path.is_file():
            return None
        self.quarantine_dir.mkdir(parents=True, exist_ok=True)
        ts_tag = datetime.now(tz=TAIPEI_TZ).strftime("%Y%m%dT%H%M%S")
        dest = self.quarantine_dir / f"{request_id}.{ts_tag}.corrupt.gz"
        os.replace(path, dest)
        logger.warning(
            "Quarantined corrupt raw file for %s -> %s (%s)",
            request_id,
            dest,
            redact_secrets(reason, self._secrets()),
        )
        return dest

    def _verify_cached_entry(
        self,
        req: StageBRequestSpec,
        state_rec: Mapping[str, Any],
    ) -> PayloadValidationResult:
        raw_path = self._raw_path_for(req)
        if not raw_path.is_file():
            raise CacheIntegrityError(f"Missing cached file: {raw_path}")
        try:
            raw_bytes = gzip.decompress(raw_path.read_bytes())
        except (OSError, EOFError) as exc:
            raise CacheIntegrityError(f"Corrupt gzip archive for {req.request_id}: {exc}") from exc
        actual_sha = hashlib.sha256(raw_bytes).hexdigest()
        expected_sha = str(state_rec.get("sha256") or "")
        if not expected_sha or actual_sha != expected_sha:
            raise CacheIntegrityError(
                f"SHA-256 mismatch for {req.request_id}: "
                f"expected={expected_sha}, actual={actual_sha}"
            )
        try:
            return validate_stage_b_payload(req.dataset, raw_bytes)
        except (SchemaDriftError, InvalidEmptyResponseError) as exc:
            raise CacheIntegrityError(
                f"Cached schema check failed for {req.request_id}: {exc}"
            ) from exc

    def _write_manifest(self, manifest: Mapping[str, Any]) -> None:
        _atomic_write_json(self.manifest_path, manifest)
        if self.output_dir:
            _atomic_write_json(self.output_dir / "stage_b_request_manifest.json", manifest)

    def _load_or_build_manifest(
        self,
        *,
        providers_filter: Sequence[str] | None = None,
        rebuild: bool = False,
    ) -> dict[str, Any]:
        if self.manifest_path.is_file() and not rebuild:
            return json.loads(self.manifest_path.read_text(encoding="utf-8"))
        scope = load_stage_b_scope(
            self.union_csv,
            stage_a_dir=self.stage_a_dir,
            include_optional_settlement=self.include_optional_settlement,
        )
        manifest = build_stage_b_manifest(scope, providers_filter=providers_filter)
        check = validate_manifest_document(manifest)
        if not check["valid"]:
            raise StageBGuardError(f"Generated invalid manifest: {check['errors']}")
        self._write_manifest(manifest)
        return manifest

    def _rebuild_coverage(
        self,
        manifest: Mapping[str, Any],
        state: Mapping[str, Mapping[str, Any]],
    ) -> dict[str, Any]:
        entries: list[dict[str, Any]] = []
        status_counts: dict[str, int] = {}
        for r_dict in manifest.get("requests") or []:
            rid = str(r_dict["request_id"])
            rec = state.get(rid)
            req_status = (
                RequestStatus(str(rec.get("status", RequestStatus.NOT_FETCHED.value)))
                if rec
                else RequestStatus.NOT_FETCHED
            )
            if req_status in (RequestStatus.SUCCEEDED_NON_EMPTY, RequestStatus.SUCCEEDED_EMPTY):
                cov_status = CoverageStatus.COMPLETE.value
            elif req_status in (RequestStatus.FAILED, RequestStatus.QUARANTINED):
                cov_status = CoverageStatus.FAILED.value
            else:
                cov_status = CoverageStatus.NOT_FETCHED.value
            status_counts[cov_status] = status_counts.get(cov_status, 0) + 1
            entries.append(
                {
                    "request_id": rid,
                    "provider": r_dict["provider"],
                    "dataset": r_dict["dataset"],
                    "symbol": r_dict["symbol"],
                    "security_role": r_dict["security_role"],
                    "start_date": r_dict["start_date"],
                    "end_date": r_dict["end_date"],
                    "capabilities": list(r_dict.get("capabilities") or ()),
                    "request_status": req_status.value,
                    "coverage_status": cov_status,
                    "row_count": int(rec.get("row_count", 0)) if rec else 0,
                    "is_empty_authoritative": bool(rec.get("is_empty_authoritative", False))
                    if rec
                    else False,
                    "retrieved_at": rec.get("fetched_at") if rec else None,
                    "schema_version": r_dict.get("schema_version", STAGE_B_REQUEST_SCHEMA_VERSION),
                }
            )
        doc = {
            "schema_version": STAGE_B_COVERAGE_SCHEMA_VERSION,
            "updated_at": datetime.now(tz=TAIPEI_TZ).isoformat(),
            "summary": status_counts,
            "entries": entries,
        }
        _atomic_write_json(self.coverage_path, doc)
        return doc

    def dry_run(
        self,
        *,
        providers_filter: Sequence[str] | None = None,
        rebuild_manifest: bool = True,
    ) -> dict[str, Any]:
        """Generate manifest and inspect cache & estimates with ZERO network requests."""
        manifest = self._load_or_build_manifest(
            providers_filter=providers_filter,
            rebuild=rebuild_manifest,
        )
        state = self._load_state()
        cache_hits = 0
        pending = 0
        for r_dict in manifest.get("requests") or []:
            rid = str(r_dict["request_id"])
            rec = state.get(rid)
            if rec and rec.get("status") in (
                RequestStatus.SUCCEEDED_NON_EMPTY.value,
                RequestStatus.SUCCEEDED_EMPTY.value,
            ):
                cache_hits += 1
            else:
                pending += 1

        self._rebuild_coverage(manifest, state)
        return {
            "mode": "DRY_RUN",
            "http_requests_executed": 0,
            "manifest_path": str(self.manifest_path),
            "output_manifest_path": str(self.output_dir / "stage_b_request_manifest.json"),
            "stage_b_dir": str(self.stage_b_dir),
            "finmind_auth_mode": "token" if self._finmind_token else "anonymous",
            "scope_summary": manifest["scope_summary"],
            "request_summary": manifest["request_summary"],
            "cache_hits": cache_hits,
            "pending_requests": pending,
            "rate_limit_and_runtime_estimates": manifest["rate_limit_and_runtime_estimates"],
            "storage_and_transfer_estimates": manifest["storage_and_transfer_estimates"],
            "optional_dependencies_assessment": manifest["optional_dependencies_assessment"],
            "settlement_dependencies": manifest["settlement_dependencies"],
        }

    def run(
        self,
        *,
        resume: bool = True,
        max_requests: int | None = None,
        providers_filter: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """Execute or resume Stage B raw acquisition with retry, backoff, and SHA-256."""
        manifest = self._load_or_build_manifest(providers_filter=providers_filter, rebuild=False)
        state = self._load_state() if resume else {}
        allowed_providers = (
            frozenset(p.strip().lower() for p in providers_filter if p.strip())
            if providers_filter
            else None
        )

        executed = 0
        reused = 0
        succeeded_non_empty = 0
        succeeded_empty = 0
        failed = 0
        quarantined = 0
        interrupted = False

        try:
            for r_dict in manifest.get("requests") or []:
                req = StageBRequestSpec.from_dict(r_dict)
                if allowed_providers is not None and req.provider.lower() not in allowed_providers:
                    continue

                prev = state.get(req.request_id)
                if (
                    resume
                    and prev is not None
                    and prev.get("status")
                    in (
                        RequestStatus.SUCCEEDED_NON_EMPTY.value,
                        RequestStatus.SUCCEEDED_EMPTY.value,
                    )
                ):
                    try:
                        self._verify_cached_entry(req, prev)
                        reused += 1
                        continue
                    except CacheIntegrityError as exc:
                        self._quarantine_file(self._raw_path_for(req), req.request_id, str(exc))
                        quarantined += 1
                        q_rec = {
                            "request_id": req.request_id,
                            "provider": req.provider,
                            "dataset": req.dataset,
                            "symbol": req.symbol,
                            "status": RequestStatus.QUARANTINED.value,
                            "error": redact_secrets(str(exc), self._secrets()),
                            "fetched_at": datetime.now(tz=TAIPEI_TZ).isoformat(),
                            "schema_version": STAGE_B_STATE_SCHEMA_VERSION,
                        }
                        self._append_state(q_rec)
                        state[req.request_id] = q_rec

                if max_requests is not None and executed >= max_requests:
                    break

                executed += 1
                rec = self._execute_single_request(req)
                self._append_state(rec)
                state[req.request_id] = rec

                st = rec["status"]
                if st == RequestStatus.SUCCEEDED_NON_EMPTY.value:
                    succeeded_non_empty += 1
                elif st == RequestStatus.SUCCEEDED_EMPTY.value:
                    succeeded_empty += 1
                else:
                    failed += 1
        except KeyboardInterrupt:
            interrupted = True
            logger.warning("Stage B acquisition interrupted cleanly; state flushed for resume.")
        finally:
            self._rebuild_coverage(manifest, state)

        return {
            "mode": "RESUME" if resume else "START",
            "interrupted": interrupted,
            "requests_executed": executed,
            "cache_reused": reused,
            "succeeded_non_empty": succeeded_non_empty,
            "succeeded_empty": succeeded_empty,
            "failed": failed,
            "quarantined_and_refetched": quarantined,
            "rate_limiter_wait_seconds": {
                k: round(v.total_wait_seconds, 3) for k, v in self.rate_limiters.items()
            },
        }

    def _execute_single_request(self, req: StageBRequestSpec) -> dict[str, Any]:
        limiter = self.rate_limiters.get(req.provider)
        headers: dict[str, str] = {}
        if req.provider == "finmind" and self._finmind_token:
            headers["Authorization"] = f"Bearer {self._finmind_token}"

        last_error = ""
        last_http_status: int | None = None
        attempts = 0
        for attempt in range(self._max_retries + 1):
            attempts = attempt + 1
            if limiter is not None:
                limiter.acquire()
            try:
                resp = self._transport.fetch(req.endpoint_url, params=req.params, headers=headers)
                last_http_status = resp.status_code
                if resp.status_code in _RETRYABLE_HTTP_STATUS:
                    ra_raw = resp.headers.get("retry-after") or resp.headers.get("Retry-After")
                    ra_val: float | None = None
                    if ra_raw is not None:
                        try:
                            ra_val = float(ra_raw)
                        except ValueError:
                            ra_val = None
                    raise TransportError(
                        f"HTTP {resp.status_code} for {req.request_id}",
                        http_status=resp.status_code,
                        retry_after_seconds=ra_val,
                        retryable=True,
                    )
                if resp.status_code != 200:
                    raise InvalidEmptyResponseError(
                        f"Non-200 HTTP status={resp.status_code} for {req.request_id}"
                    )

                validation = validate_stage_b_payload(req.dataset, resp.body_bytes)
                raw_sha = hashlib.sha256(resp.body_bytes).hexdigest()
                gz_bytes = gzip.compress(resp.body_bytes, compresslevel=6, mtime=0)
                gz_path = self._raw_path_for(req)
                _atomic_write_bytes(gz_path, gz_bytes)
                return {
                    "request_id": req.request_id,
                    "dedup_key": req.dedup_key,
                    "provider": req.provider,
                    "dataset": req.dataset,
                    "symbol": req.symbol,
                    "security_role": req.security_role,
                    "status": validation.status.value,
                    "http_status": resp.status_code,
                    "attempts": attempts,
                    "row_count": validation.row_count,
                    "is_empty_authoritative": validation.is_empty_authoritative,
                    "raw_bytes": len(resp.body_bytes),
                    "gzip_bytes": len(gz_bytes),
                    "sha256": raw_sha,
                    "raw_path": str(gz_path),
                    "schema_note": validation.schema_note,
                    "schema_version": req.schema_version,
                    "fetched_at": datetime.now(tz=TAIPEI_TZ).isoformat(),
                    "error": None,
                }
            except TransportError as exc:
                last_http_status = exc.http_status
                last_error = redact_secrets(str(exc), self._secrets())
                if exc.retryable and attempt < self._max_retries:
                    backoff = min(self._max_backoff, self._backoff_base * (2**attempt))
                    delay = max(backoff, float(exc.retry_after_seconds or 0.0))
                    if limiter is not None:
                        limiter.apply_cooldown(delay)
                    else:
                        self._sleep(delay)
                    continue
                break
            except (SchemaDriftError, InvalidEmptyResponseError) as exc:
                last_error = redact_secrets(str(exc), self._secrets())
                break

        return {
            "request_id": req.request_id,
            "dedup_key": req.dedup_key,
            "provider": req.provider,
            "dataset": req.dataset,
            "symbol": req.symbol,
            "security_role": req.security_role,
            "status": RequestStatus.FAILED.value,
            "http_status": last_http_status,
            "attempts": attempts,
            "row_count": 0,
            "is_empty_authoritative": False,
            "raw_bytes": 0,
            "gzip_bytes": 0,
            "sha256": None,
            "raw_path": None,
            "schema_note": "error",
            "schema_version": req.schema_version,
            "fetched_at": datetime.now(tz=TAIPEI_TZ).isoformat(),
            "error": last_error,
        }

    def status(self) -> dict[str, Any]:
        """Summarize current Stage B download progress without making any HTTP calls."""
        if not self.manifest_path.is_file():
            return {
                "initialized": False,
                "stage_b_dir": str(self.stage_b_dir),
                "message": "Manifest not generated yet. Run dry-run first.",
            }
        manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        state = self._load_state()
        by_status: dict[str, int] = {s.value: 0 for s in RequestStatus}
        by_provider: dict[str, dict[str, int]] = {}
        disk_gzip_bytes = 0
        raw_bytes = 0
        for r_dict in manifest.get("requests") or []:
            rid = str(r_dict["request_id"])
            prov = str(r_dict["provider"])
            rec = state.get(rid)
            st = (
                str(rec.get("status", RequestStatus.NOT_FETCHED.value))
                if rec
                else (RequestStatus.NOT_FETCHED.value)
            )
            by_status[st] = by_status.get(st, 0) + 1
            by_provider.setdefault(prov, {})
            by_provider[prov][st] = by_provider[prov].get(st, 0) + 1
            if rec:
                disk_gzip_bytes += int(rec.get("gzip_bytes") or 0)
                raw_bytes += int(rec.get("raw_bytes") or 0)

        total = len(manifest.get("requests") or [])
        completed = (
            by_status[RequestStatus.SUCCEEDED_NON_EMPTY.value]
            + by_status[RequestStatus.SUCCEEDED_EMPTY.value]
        )
        return {
            "initialized": True,
            "stage_b_dir": str(self.stage_b_dir),
            "manifest_path": str(self.manifest_path),
            "total_requests": total,
            "completed_requests": completed,
            "remaining_requests": total - completed,
            "completion_pct": round(100.0 * completed / max(1, total), 2),
            "by_status": by_status,
            "by_provider": by_provider,
            "archived_raw_bytes": raw_bytes,
            "archived_gzip_disk_bytes": disk_gzip_bytes,
        }

    def validate(self, *, secrets_to_check: Sequence[str] = ()) -> dict[str, Any]:
        """Offline integrity validation of manifest, archives, SHA-256, roles, and secrets."""
        errors: list[str] = []
        if not self.manifest_path.is_file():
            return {
                "valid": False,
                "errors": [f"Manifest missing: {self.manifest_path}"],
            }

        manifest_text = self.manifest_path.read_text(encoding="utf-8")
        manifest = json.loads(manifest_text)
        m_check = validate_manifest_document(manifest)
        errors.extend(m_check["errors"])

        check_secrets = tuple(s for s in (*self._secrets(), *secrets_to_check) if s)
        for sec in check_secrets:
            if sec in manifest_text:
                errors.append("Secret token leaked into manifest!")
            if self.state_path.is_file() and sec in self.state_path.read_text(encoding="utf-8"):
                errors.append("Secret token leaked into fetch_state.jsonl!")
            if self.coverage_path.is_file() and sec in self.coverage_path.read_text(
                encoding="utf-8"
            ):
                errors.append("Secret token leaked into provider_coverage.json!")

        state = self._load_state()
        verified_files = 0
        corrupt_files = 0
        for r_dict in manifest.get("requests") or []:
            req = StageBRequestSpec.from_dict(r_dict)
            rec = state.get(req.request_id)
            if not rec:
                continue
            if rec.get("status") not in (
                RequestStatus.SUCCEEDED_NON_EMPTY.value,
                RequestStatus.SUCCEEDED_EMPTY.value,
            ):
                continue
            try:
                self._verify_cached_entry(req, rec)
                verified_files += 1
            except CacheIntegrityError as exc:
                corrupt_files += 1
                errors.append(redact_secrets(str(exc), check_secrets))

        return {
            "valid": len(errors) == 0,
            "manifest_request_count": m_check["request_count"],
            "unique_request_ids": m_check["unique_request_ids"],
            "unique_dedup_keys": m_check["unique_dedup_keys"],
            "verified_cached_files": verified_files,
            "corrupt_cached_files": corrupt_files,
            "errors": errors,
        }
