"""Reusable dataset coverage tracking and readiness assessment (Phase 1.2B.1).

Designed for reuse across ``corporate_actions``, ``daily_prices``, ``valuations``,
and future Phase 1.2C ``fundamentals`` (monthly revenue, quarterly financial statements).

Key invariants:
- Explicitly distinguishes ``COMPLETE``, ``PARTIAL``, ``NOT_FETCHED``, ``FAILED``,
  and ``UNKNOWN`` coverage states.
- An empty successful provider response is distinguishable from ``NOT_FETCHED`` only
  when ``is_empty_authoritative=True`` is explicitly recorded.
- A single observed row NEVER implies complete historical coverage.
- Partial provider capabilities (e.g. dividends only, missing splits/rights/capital
  reductions) NEVER imply that all required event types were checked.
- Never fabricates coverage metadata for legacy datasets lacking ``_coverage.json``.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum
from typing import Any

from twquant.domain import ensure_taipei_datetime


class CoverageStatus(StrEnum):
    """Dataset coverage state for a requested (dataset, symbol, interval, capabilities)."""

    COMPLETE = "COMPLETE"
    PARTIAL = "PARTIAL"
    NOT_FETCHED = "NOT_FETCHED"
    FAILED = "FAILED"
    UNKNOWN = "UNKNOWN"


# Standard corporate action capabilities required for full total-return verification.
FULL_CORPORATE_ACTION_CAPABILITIES: tuple[str, ...] = (
    "CASH_DIVIDEND",
    "STOCK_DIVIDEND",
    "STOCK_SPLIT",
    "REVERSE_SPLIT",
    "CAPITAL_REDUCTION",
    "RIGHTS_ISSUE",
)

# Capabilities supported by FinMind TaiwanStockDividend + TaiwanStockSplitPrice +
# TaiwanStockCapitalReductionReferencePrice (includes RIGHTS_ISSUE detection via
# TotalNumberOfCashCapitalIncrease / CashIncreaseSubscriptionRate when present,
# and TWSE TWT49U rights cross-check).
FINMIND_CORPORATE_ACTION_CAPABILITIES: tuple[str, ...] = (
    "CASH_DIVIDEND",
    "STOCK_DIVIDEND",
    "STOCK_SPLIT",
    "REVERSE_SPLIT",
    "CAPITAL_REDUCTION",
    "RIGHTS_ISSUE",
)


@dataclass(frozen=True)
class CoverageRecord:
    """Single recorded fetch/sync coverage entry persisted in ``_coverage.json``."""

    dataset: str
    symbol: str | None
    start_date: date
    end_date: date
    provider: str
    capabilities: tuple[str, ...]
    status: CoverageStatus
    row_count: int
    is_empty_authoritative: bool
    retrieved_at: datetime
    data_version: str | None = None
    notes: str | None = None
    market: str | None = None
    source_request_id: str | None = None

    def __post_init__(self) -> None:
        if self.end_date < self.start_date:
            raise ValueError(
                f"CoverageRecord end_date ({self.end_date}) < start_date ({self.start_date})"
            )
        if self.row_count < 0:
            raise ValueError(f"CoverageRecord row_count must be >= 0, got {self.row_count}")
        object.__setattr__(
            self,
            "retrieved_at",
            ensure_taipei_datetime(self.retrieved_at, "retrieved_at"),
        )
        object.__setattr__(
            self,
            "capabilities",
            tuple(sorted({str(c).strip().upper() for c in self.capabilities if str(c).strip()})),
        )
        object.__setattr__(self, "status", CoverageStatus(self.status))
        if self.symbol is not None:
            object.__setattr__(self, "symbol", str(self.symbol).strip())
        if self.market is not None:
            mkt = str(self.market).strip().upper()
            object.__setattr__(self, "market", mkt if mkt else None)
        if self.source_request_id is not None:
            req_id = str(self.source_request_id).strip()
            object.__setattr__(self, "source_request_id", req_id if req_id else None)

    def to_dict(self) -> dict[str, Any]:
        return {
            "dataset": self.dataset,
            "symbol": self.symbol,
            "start_date": self.start_date.isoformat(),
            "end_date": self.end_date.isoformat(),
            "provider": self.provider,
            "capabilities": list(self.capabilities),
            "status": self.status.value,
            "row_count": self.row_count,
            "is_empty_authoritative": self.is_empty_authoritative,
            "retrieved_at": self.retrieved_at.isoformat(),
            "data_version": self.data_version,
            "notes": self.notes,
            "market": self.market,
            "source_request_id": self.source_request_id,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> CoverageRecord:
        return cls(
            dataset=str(payload["dataset"]),
            symbol=None if payload.get("symbol") is None else str(payload["symbol"]),
            start_date=date.fromisoformat(str(payload["start_date"])),
            end_date=date.fromisoformat(str(payload["end_date"])),
            provider=str(payload["provider"]),
            capabilities=tuple(payload.get("capabilities") or ()),
            status=CoverageStatus(str(payload["status"])),
            row_count=int(payload.get("row_count", 0)),
            is_empty_authoritative=bool(payload.get("is_empty_authoritative", False)),
            retrieved_at=datetime.fromisoformat(str(payload["retrieved_at"])),
            data_version=payload.get("data_version"),
            notes=payload.get("notes"),
            market=None if payload.get("market") is None else str(payload["market"]),
            source_request_id=(
                None
                if payload.get("source_request_id") is None
                else str(payload["source_request_id"])
            ),
        )


@dataclass(frozen=True)
class CoverageAssessment:
    """Evaluated coverage readiness for a specific (dataset, symbol, interval, capabilities)."""

    dataset: str
    symbol: str
    required_start: date
    required_end: date
    required_capabilities: tuple[str, ...]
    status: CoverageStatus
    covered_intervals: tuple[tuple[date, date], ...]
    missing_intervals: tuple[tuple[date, date], ...]
    missing_capabilities: tuple[str, ...]
    reason: str

    @property
    def is_complete(self) -> bool:
        """Return True iff the required window and capabilities are completely verified."""
        return self.status == CoverageStatus.COMPLETE

    def covers_date(self, target_date: date) -> bool:
        """Return True iff ``target_date`` is covered across all required capabilities.

        ``covered_intervals`` is computed as the intersection across all required
        capabilities, so membership guarantees every required capability was verified
        on ``target_date``.
        """
        if self.status == CoverageStatus.COMPLETE:
            return self.required_start <= target_date <= self.required_end
        return any(s <= target_date <= e for s, e in self.covered_intervals)

    def covers_interval(
        self,
        start_exclusive: date | None,
        end_inclusive: date,
    ) -> bool:
        """Return True iff every calendar day in ``(start_exclusive, end_inclusive]`` is covered.

        Fixes AUDIT-1.2B-FINAL-003: ensures non-trading days (such as typhoon closures or
        individual stock suspensions) inside ``(previous_valid_date, current_date]`` cannot
        harbor an uncovered corporate-action gap while endpoints appear covered.
        """
        if start_exclusive is None:
            return self.covers_date(end_inclusive)
        interval_start = start_exclusive + timedelta(days=1)
        if interval_start > end_inclusive:
            return True
        if self.status == CoverageStatus.COMPLETE:
            return self.required_start <= interval_start and end_inclusive <= self.required_end
        return (
            len(compute_missing_intervals(interval_start, end_inclusive, self.covered_intervals))
            == 0
        )


def merge_date_intervals(
    intervals: Iterable[tuple[date, date]],
) -> tuple[tuple[date, date], ...]:
    """Merge overlapping or adjacent inclusive ``[start, end]`` date intervals."""
    normalized = sorted((s, e) for s, e in intervals if e >= s)
    if not normalized:
        return ()
    merged: list[tuple[date, date]] = [normalized[0]]
    for start, end in normalized[1:]:
        prev_s, prev_e = merged[-1]
        if start <= prev_e + timedelta(days=1):
            merged[-1] = (prev_s, max(prev_e, end))
        else:
            merged.append((start, end))
    return tuple(merged)


def intersect_date_intervals(
    intervals_a: Sequence[tuple[date, date]],
    intervals_b: Sequence[tuple[date, date]],
) -> tuple[tuple[date, date], ...]:
    """Return the exact intersection of two sorted merged inclusive interval sequences."""
    out: list[tuple[date, date]] = []
    i = 0
    j = 0
    while i < len(intervals_a) and j < len(intervals_b):
        s = max(intervals_a[i][0], intervals_b[j][0])
        e = min(intervals_a[i][1], intervals_b[j][1])
        if s <= e:
            out.append((s, e))
        if intervals_a[i][1] < intervals_b[j][1]:
            i += 1
        else:
            j += 1
    return tuple(out)


def compute_missing_intervals(
    required_start: date,
    required_end: date,
    covered_intervals: Sequence[tuple[date, date]],
) -> tuple[tuple[date, date], ...]:
    """Return sorted uncovered inclusive ``[start, end]`` sub-intervals within required bounds."""
    if required_end < required_start:
        return ()
    merged = merge_date_intervals(
        (max(required_start, s), min(required_end, e))
        for s, e in covered_intervals
        if e >= required_start and s <= required_end
    )
    if not merged:
        return ((required_start, required_end),)

    missing: list[tuple[date, date]] = []
    cursor = required_start
    for s, e in merged:
        if cursor < s:
            missing.append((cursor, s - timedelta(days=1)))
        cursor = max(cursor, e + timedelta(days=1))
    if cursor <= required_end:
        missing.append((cursor, required_end))
    return tuple(missing)


def compute_coverage_sha256(records: Sequence[CoverageRecord] | None) -> str:
    """Compute a deterministic hash of coverage records for cache invalidation keys."""
    if records is None:
        return "none"
    serialized = json.dumps(
        [r.to_dict() for r in records],
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()[:16]


_EXPLICIT_EXCHANGE_MARKETS: frozenset[str] = frozenset({"TWSE", "TPEX", "EMERGING"})


def _effective_record_intervals(
    record: CoverageRecord,
    *,
    symbol: str,
    required_start: date,
    required_end: date,
    symbol_market_segs: Sequence[tuple[date, date, str]],
) -> tuple[tuple[date, date], ...]:
    """Return clipped inclusive intervals where ``record`` validly covers ``symbol``.

    Market-awareness contract (AUDIT-EXP002A6B-010):
    - Symbol-specific records (``record.symbol == symbol``) always apply over their span.
    - Bulk records (``record.symbol is None``) with ``market == "ALL_MARKET"`` apply broadly.
    - Bulk records with exchange market (``TWSE``/``TPEX``/``EMERGING``) apply ONLY across
      intervals where the symbol belonged to that exact exchange.
    - Bulk records with missing (``None``) or ``"UNKNOWN"`` market NEVER default to
      ``ALL_MARKET`` and contribute zero coverage.
    """
    if record.end_date < required_start or record.start_date > required_end:
        return ()
    rec_s = max(required_start, record.start_date)
    rec_e = min(required_end, record.end_date)
    if rec_e < rec_s:
        return ()

    if record.symbol is not None:
        return ((rec_s, rec_e),) if record.symbol == symbol else ()

    mkt = record.market
    if mkt == "ALL_MARKET":
        return ((rec_s, rec_e),)
    if mkt in _EXPLICIT_EXCHANGE_MARKETS:
        matched: list[tuple[date, date]] = []
        for seg_s, seg_e, seg_m in symbol_market_segs:
            if seg_m != mkt:
                continue
            ov_s = max(rec_s, seg_s)
            ov_e = min(rec_e, seg_e)
            if ov_s <= ov_e:
                matched.append((ov_s, ov_e))
        return merge_date_intervals(matched)
    # Missing or UNKNOWN bulk market MUST NEVER implicitly cover any symbol.
    return ()


def evaluate_symbol_coverage(
    records: Sequence[CoverageRecord] | None,
    *,
    dataset: str,
    symbol: str,
    required_start: date,
    required_end: date,
    required_capabilities: Sequence[str] = (),
    has_legacy_rows_without_metadata: bool = False,
    symbol_market: str | None = None,
    market_intervals: Sequence[tuple[date, date, str]] | None = None,
) -> CoverageAssessment:
    """Evaluate market-aware coverage for a symbol across ``[required_start, required_end]``.

    Semantics:
    - ``records is None`` (no coverage metadata file exists): returns ``UNKNOWN`` if
      legacy rows exist without metadata, else ``NOT_FETCHED`` (never fabricates coverage).
    - Symbol-specific records (``r.symbol == symbol``) apply directly.
    - Bulk records (``r.symbol is None``) require explicit market matching:
      ``ALL_MARKET`` covers all symbols; exchange-scoped records (``TWSE``/``TPEX``/
      ``EMERGING``) match only overlapping date segments from ``market_intervals`` or
      ``symbol_market``; missing/``UNKNOWN`` bulk market NEVER defaults to ``ALL_MARKET``.
    - Empty responses (``row_count == 0``) establish coverage ONLY when
      ``is_empty_authoritative=True`` and ``status == CoverageStatus.COMPLETE``.
    - When ``required_capabilities`` is non-empty, EVERY required capability must cover
      ``[required_start, required_end]`` to attain ``COMPLETE``; partial capability coverage
      yields ``PARTIAL`` with explicit ``missing_capabilities``.
    - A ``FAILED`` record overlapping uncovered dates reports ``FAILED`` (unless a later
      ``COMPLETE`` record supersedes that interval).
    """
    sym = symbol.strip()
    req_caps = tuple(
        sorted({str(c).strip().upper() for c in required_capabilities if str(c).strip()})
    )

    if records is None:
        status = (
            CoverageStatus.UNKNOWN
            if has_legacy_rows_without_metadata
            else CoverageStatus.NOT_FETCHED
        )
        reason = (
            "legacy_dataset_missing_coverage_metadata"
            if has_legacy_rows_without_metadata
            else "dataset_coverage_never_recorded"
        )
        return CoverageAssessment(
            dataset=dataset,
            symbol=sym,
            required_start=required_start,
            required_end=required_end,
            required_capabilities=req_caps,
            status=status,
            covered_intervals=(),
            missing_intervals=((required_start, required_end),),
            missing_capabilities=req_caps,
            reason=reason,
        )

    sym_mkt_segs: list[tuple[date, date, str]] = []
    if market_intervals is not None:
        for seg_s, seg_e, seg_m in market_intervals:
            m_norm = str(seg_m or "").strip().upper()
            if seg_e >= seg_s and m_norm:
                sym_mkt_segs.append((seg_s, seg_e, m_norm))
    elif symbol_market is not None and str(symbol_market).strip():
        sym_mkt_segs.append((required_start, required_end, str(symbol_market).strip().upper()))

    matching_with_intervals: list[tuple[CoverageRecord, tuple[tuple[date, date], ...]]] = []
    saw_unknown_market_bulk = False
    for r in records:
        if r.dataset != dataset:
            continue
        if r.symbol is None and (r.market is None or r.market == "UNKNOWN"):
            if r.end_date >= required_start and r.start_date <= required_end:
                saw_unknown_market_bulk = True
            continue
        eff_ivs = _effective_record_intervals(
            r,
            symbol=sym,
            required_start=required_start,
            required_end=required_end,
            symbol_market_segs=sym_mkt_segs,
        )
        if eff_ivs:
            matching_with_intervals.append((r, eff_ivs))

    if not matching_with_intervals:
        if saw_unknown_market_bulk:
            return CoverageAssessment(
                dataset=dataset,
                symbol=sym,
                required_start=required_start,
                required_end=required_end,
                required_capabilities=req_caps,
                status=CoverageStatus.UNKNOWN,
                covered_intervals=(),
                missing_intervals=((required_start, required_end),),
                missing_capabilities=req_caps,
                reason="bulk_coverage_missing_market_scope",
            )
        return CoverageAssessment(
            dataset=dataset,
            symbol=sym,
            required_start=required_start,
            required_end=required_end,
            required_capabilities=req_caps,
            status=CoverageStatus.NOT_FETCHED,
            covered_intervals=(),
            missing_intervals=((required_start, required_end),),
            missing_capabilities=req_caps,
            reason=f"symbol {sym!r} has never been fetched for {dataset!r}",
        )

    matching = [r for r, _ in matching_with_intervals]

    # Filter records that legitimately establish coverage (complete + authoritative if empty)
    authoritative_complete = [
        (r, ivs)
        for r, ivs in matching_with_intervals
        if r.status == CoverageStatus.COMPLETE and (r.row_count > 0 or r.is_empty_authoritative)
    ]
    non_auth_empty = [
        r
        for r in matching
        if r.status == CoverageStatus.COMPLETE and r.row_count == 0 and not r.is_empty_authoritative
    ]
    failed_records = [
        (r, ivs) for r, ivs in matching_with_intervals if r.status == CoverageStatus.FAILED
    ]

    if req_caps:
        cap_intervals: dict[str, tuple[tuple[date, date], ...]] = {}
        missing_caps: list[str] = []
        for cap in req_caps:
            merged_cap = merge_date_intervals(
                iv for r, ivs in authoritative_complete if cap in r.capabilities for iv in ivs
            )
            cap_intervals[cap] = merged_cap
            if compute_missing_intervals(required_start, required_end, merged_cap):
                missing_caps.append(cap)

        # Effective covered intervals = intersection across ALL required capabilities
        eff_covered: tuple[tuple[date, date], ...] | None = None
        for cap in req_caps:
            if eff_covered is None:
                eff_covered = cap_intervals[cap]
            else:
                eff_covered = intersect_date_intervals(eff_covered, cap_intervals[cap])
        covered = eff_covered or ()
        missing_cap_tuple = tuple(missing_caps)
    else:
        covered = merge_date_intervals(iv for _, ivs in authoritative_complete for iv in ivs)
        missing_cap_tuple = ()

    missing_intervals = compute_missing_intervals(required_start, required_end, covered)

    if not missing_intervals and not missing_cap_tuple:
        return CoverageAssessment(
            dataset=dataset,
            symbol=sym,
            required_start=required_start,
            required_end=required_end,
            required_capabilities=req_caps,
            status=CoverageStatus.COMPLETE,
            covered_intervals=covered,
            missing_intervals=(),
            missing_capabilities=(),
            reason="complete_coverage_verified",
        )

    # Check whether any uncovered gap overlaps a FAILED fetch record
    has_overlapping_failure = any(
        any(fs <= me and fe >= ms for fs, fe in ivs for ms, me in missing_intervals)
        for _, ivs in failed_records
    )
    if has_overlapping_failure and not covered:
        return CoverageAssessment(
            dataset=dataset,
            symbol=sym,
            required_start=required_start,
            required_end=required_end,
            required_capabilities=req_caps,
            status=CoverageStatus.FAILED,
            covered_intervals=covered,
            missing_intervals=missing_intervals,
            missing_capabilities=missing_cap_tuple,
            reason="fetch_failed_for_required_interval",
        )

    if not covered and non_auth_empty and not authoritative_complete:
        return CoverageAssessment(
            dataset=dataset,
            symbol=sym,
            required_start=required_start,
            required_end=required_end,
            required_capabilities=req_caps,
            status=CoverageStatus.UNKNOWN,
            covered_intervals=(),
            missing_intervals=missing_intervals,
            missing_capabilities=missing_cap_tuple,
            reason="empty_response_not_authoritative_for_complete_coverage",
        )

    if (
        not covered
        and not authoritative_complete
        and any(r.status == CoverageStatus.UNKNOWN for r in matching)
    ):
        return CoverageAssessment(
            dataset=dataset,
            symbol=sym,
            required_start=required_start,
            required_end=required_end,
            required_capabilities=req_caps,
            status=CoverageStatus.UNKNOWN,
            covered_intervals=(),
            missing_intervals=missing_intervals,
            missing_capabilities=missing_cap_tuple,
            reason="coverage_status_unknown",
        )

    # Otherwise PARTIAL (either partial intervals, partial capabilities, or partial + failure)
    reasons: list[str] = []
    if missing_intervals:
        reasons.append(f"missing_intervals={len(missing_intervals)}")
    if missing_cap_tuple:
        reasons.append(f"missing_capabilities={list(missing_cap_tuple)}")
    if has_overlapping_failure:
        reasons.append("overlapping_failed_fetch")
    return CoverageAssessment(
        dataset=dataset,
        symbol=sym,
        required_start=required_start,
        required_end=required_end,
        required_capabilities=req_caps,
        status=CoverageStatus.PARTIAL
        if (covered or authoritative_complete)
        else CoverageStatus.FAILED
        if has_overlapping_failure
        else CoverageStatus.PARTIAL,
        covered_intervals=covered,
        missing_intervals=missing_intervals,
        missing_capabilities=missing_cap_tuple,
        reason=";".join(reasons) if reasons else "partial_coverage",
    )
