"""Bi-temporal, revision-aware PIT industry classification prototype (EXP003B.1).

Hard guarantees:
- Strictly separates 4 distinct timestamps:
  1. Economic effective interval: ``[effective_from, effective_to)``
  2. Publication / announcement time: ``announcement_at`` / ``available_at``
  3. Vendor / server revision time: ``vendor_revised_at``
  4. Local retrieval time: ``retrieved_at``
- All timestamps are enforced timezone-aware (``Asia/Taipei``) and compared in
  exact UTC epoch nanoseconds (immune to pandas/pyarrow ``us`` vs ``ns`` bugs).
- Unknown ``available_at`` (``None`` / ``NaT``) is NEVER defaulted to known and is
  strictly invisible to PIT membership lookups.
- MOPS ``t21sc03`` sources may NEVER use the reporting month-end as ``available_at``
  (monthly revenue filings are published in the following month).
- Default PIT lookups exclude ``CURRENT_SNAPSHOT_ONLY``, ``RETROSPECTIVELY_REVISED``,
  and ``UNKNOWN`` statuses unless explicitly requested for audit diagnostics.
"""

from __future__ import annotations

import calendar
import re
from collections.abc import Iterable, Mapping
from datetime import date, datetime, time
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

TAIPEI_TZ = ZoneInfo("Asia/Taipei")

VerificationStatus = Literal[
    "VERIFIED_HISTORICAL",
    "PARTIALLY_VERIFIED",
    "CURRENT_SNAPSHOT_ONLY",
    "RETROSPECTIVELY_REVISED",
    "UNKNOWN",
]

GroupType = Literal[
    "L1_OFFICIAL_INDUSTRY",
    "L2_SUB_INDUSTRY",
    "L3_MARKET_THEME",
]

ALLOWED_VERIFICATION_STATUSES: frozenset[str] = frozenset(
    {
        "VERIFIED_HISTORICAL",
        "PARTIALLY_VERIFIED",
        "CURRENT_SNAPSHOT_ONLY",
        "RETROSPECTIVELY_REVISED",
        "UNKNOWN",
    }
)

DEFAULT_PIT_ALLOWED_STATUSES: frozenset[str] = frozenset(
    {
        "VERIFIED_HISTORICAL",
        "PARTIALLY_VERIFIED",
    }
)

ALLOWED_GROUP_TYPES: frozenset[str] = frozenset(
    {
        "L1_OFFICIAL_INDUSTRY",
        "L2_SUB_INDUSTRY",
        "L3_MARKET_THEME",
    }
)

MANDATORY_SCHEMA_COLUMNS: tuple[str, ...] = (
    "symbol",
    "issuer_id",
    "market",
    "group_id",
    "group_name",
    "group_type",
    "effective_from",
    "effective_to",
    "available_at",
    "announcement_at",
    "vendor_revised_at",
    "retrieved_at",
    "source",
    "source_document_id",
    "revision",
    "confidence",
    "verification_status",
    "is_primary",
    "notes",
)

_MOPS_MONTH_RE = re.compile(r"(?:_|^)(\d{4})-(\d{2})(?:_|$)")


class ClassificationIntegrityError(ValueError):
    """Raised on PIT schema, revision, duplicate, or overlapping interval violations."""


def to_taipei_timestamp(val: Any, *, field_name: str = "timestamp") -> pd.Timestamp | None:
    """Convert value to timezone-aware ``Asia/Taipei`` Timestamp (ns); reject naive datetimes."""
    if val is None or val is pd.NaT:
        return None
    if isinstance(val, float) and np.isnan(val):
        return None
    if isinstance(val, pd.Timestamp):
        if pd.isna(val):
            return None
        if val.tzinfo is None:
            raise ValueError(f"{field_name} must be timezone-aware, got naive Timestamp: {val!r}")
        return val.tz_convert(TAIPEI_TZ).as_unit("ns")
    if isinstance(val, datetime):
        if pd.isna(val):
            return None
        if val.tzinfo is None:
            raise ValueError(f"{field_name} must be timezone-aware, got naive datetime: {val!r}")
        return pd.Timestamp(val).tz_convert(TAIPEI_TZ).as_unit("ns")
    if isinstance(val, str):
        s = val.strip()
        if not s or s.lower() in {"nat", "none", "nan", "unknown"}:
            return None
        ts = pd.Timestamp(s)
        if pd.isna(ts):
            return None
        if ts.tzinfo is None:
            raise ValueError(
                f"{field_name} must include timezone offset, got naive string: {val!r}"
            )
        return ts.tz_convert(TAIPEI_TZ).as_unit("ns")
    if isinstance(val, date):
        raise ValueError(
            f"{field_name} requires a timezone-aware datetime/Timestamp, got bare date: {val!r}"
        )
    raise ValueError(f"Unsupported value for {field_name}: {val!r}")


def _to_date_only(val: Any, *, field_name: str = "date") -> date | None:
    if val is None or (isinstance(val, float) and np.isnan(val)):
        return None
    if isinstance(val, pd.Timestamp):
        return None if pd.isna(val) else val.date()
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    s = str(val).strip()
    if not s or s.lower() in {"nat", "none", "nan", "unknown"}:
        return None
    return date.fromisoformat(s[:10])


def _series_to_utc_ns(series: pd.Series, *, field_name: str) -> tuple[np.ndarray, np.ndarray]:
    """Convert tz-aware Series to ``(utc_ns_int64, valid_bool)`` safely across pandas units."""
    n = len(series)
    ns_out = np.zeros(n, dtype=np.int64)
    valid_out = np.zeros(n, dtype=bool)
    for i, val in enumerate(series.tolist()):
        ts = to_taipei_timestamp(val, field_name=field_name)
        if ts is not None:
            ns_out[i] = ts.tz_convert("UTC").as_unit("ns").value
            valid_out[i] = True
    return ns_out, valid_out


def _scalar_as_of_to_utc_ns_and_date(as_of: datetime | pd.Timestamp | str) -> tuple[int, date]:
    ts = to_taipei_timestamp(as_of, field_name="as_of")
    if ts is None:
        raise ValueError("as_of must not be null/NaT")
    return ts.tz_convert("UTC").as_unit("ns").value, ts.date()


def _extract_mops_report_month_end(source_document_id: str) -> date | None:
    """Extract YYYY-MM from document IDs like ``mops_t21sc03_sii_2019-01_0``."""
    m = _MOPS_MONTH_RE.search(str(source_document_id))
    if not m:
        return None
    yr, mo = int(m.group(1)), int(m.group(2))
    if not (1 <= mo <= 12):
        return None
    last_day = calendar.monthrange(yr, mo)[1]
    return date(yr, mo, last_day)


def normalize_and_validate_revisions(df: pd.DataFrame) -> pd.DataFrame:
    """Validate and normalize a revisions DataFrame against the EXP003B.1 PIT contract."""
    missing = [c for c in MANDATORY_SCHEMA_COLUMNS if c not in df.columns]
    if missing:
        raise ClassificationIntegrityError(f"Missing mandatory columns: {missing}")

    if df.empty:
        return df.loc[:, list(MANDATORY_SCHEMA_COLUMNS)].copy()

    out = df.loc[:, list(MANDATORY_SCHEMA_COLUMNS)].copy().reset_index(drop=True)

    # Strings preserving leading zeros & suffixes
    for col in (
        "symbol",
        "issuer_id",
        "market",
        "group_id",
        "group_name",
        "group_type",
        "source",
        "source_document_id",
        "verification_status",
        "notes",
    ):
        out[col] = out[col].fillna("").astype(str).str.strip()

    out["market"] = out["market"].str.upper()

    if (out["symbol"] == "").any():
        raise ClassificationIntegrityError("symbol must be non-empty")
    if (out["issuer_id"] == "").any():
        raise ClassificationIntegrityError("issuer_id must be non-empty")
    if (out["group_id"] == "").any():
        raise ClassificationIntegrityError("group_id must be non-empty")

    bad_gt = sorted(set(out["group_type"]) - ALLOWED_GROUP_TYPES)
    if bad_gt:
        raise ClassificationIntegrityError(f"Invalid group_type values: {bad_gt}")

    bad_vs = sorted(set(out["verification_status"]) - ALLOWED_VERIFICATION_STATUSES)
    if bad_vs:
        raise ClassificationIntegrityError(f"Invalid verification_status values: {bad_vs}")

    out["revision"] = pd.to_numeric(out["revision"], errors="raise").astype(np.int32)
    if (out["revision"] < 1).any():
        raise ClassificationIntegrityError("revision must be >= 1")

    out["confidence"] = pd.to_numeric(out["confidence"], errors="raise").astype(np.float32)
    if ((out["confidence"] < 0.0) | (out["confidence"] > 1.0) | out["confidence"].isna()).any():
        raise ClassificationIntegrityError("confidence must be finite within [0.0, 1.0]")

    out["is_primary"] = out["is_primary"].fillna(False).astype(bool)

    # Date intervals: half-open [effective_from, effective_to)
    eff_from_list = [_to_date_only(v, field_name="effective_from") for v in out["effective_from"]]
    eff_to_list = [_to_date_only(v, field_name="effective_to") for v in out["effective_to"]]
    for i, (ef, et) in enumerate(zip(eff_from_list, eff_to_list, strict=True)):
        if ef is None:
            raise ClassificationIntegrityError(f"Row {i}: effective_from must not be null")
        if et is not None and et < ef:
            raise ClassificationIntegrityError(
                f"Row {i}: effective_to ({et}) < effective_from ({ef})"
            )
    out["effective_from"] = eff_from_list
    out["effective_to"] = eff_to_list

    # Timezone-aware timestamps (strictly separated semantics)
    for ts_col in ("available_at", "announcement_at", "vendor_revised_at", "retrieved_at"):
        parsed = [to_taipei_timestamp(v, field_name=ts_col) for v in out[ts_col].tolist()]
        out[ts_col] = pd.Series(
            [p if p is not None else pd.NaT for p in parsed],
            index=out.index,
            dtype="datetime64[ns, Asia/Taipei]",
        )

    # Enforce MOPS t21sc03 anti-month-end-available_at rule
    for i, row in out.iterrows():
        if row["source"].startswith("mops_t21sc03") and pd.notna(row["available_at"]):
            month_end = _extract_mops_report_month_end(row["source_document_id"])
            if month_end is not None and row["available_at"].date() <= month_end:
                raise ClassificationIntegrityError(
                    f"Row {i} ({row['source_document_id']}): MOPS t21sc03 available_at "
                    f"({row['available_at']}) must be strictly after reporting month-end "
                    f"({month_end}); using month-end as available_at is forbidden."
                )

    # Unique revision primary key: (issuer_id, group_id, effective_from, revision)
    dup_pk = out.duplicated(
        subset=["issuer_id", "group_id", "effective_from", "revision"], keep=False
    )
    if dup_pk.any():
        sample = out.loc[
            dup_pk, ["symbol", "issuer_id", "group_id", "effective_from", "revision"]
        ].head(5)
        raise ClassificationIntegrityError(
            "Duplicate revision primary keys (issuer_id, group_id, effective_from, revision):\n"
            + sample.to_string(index=False)
        )

    return out


class PITClassificationStore:
    """Revision-aware bi-temporal industry/theme classification lookup store."""

    def __init__(self, revisions_df: pd.DataFrame) -> None:
        self._df = normalize_and_validate_revisions(revisions_df)
        if self._df.empty:
            self._avail_ns = np.zeros(0, dtype=np.int64)
            self._avail_valid = np.zeros(0, dtype=bool)
        else:
            self._avail_ns, self._avail_valid = _series_to_utc_ns(
                self._df["available_at"], field_name="available_at"
            )

    @property
    def dataframe(self) -> pd.DataFrame:
        return self._df.copy()

    @classmethod
    def from_parquet(cls, path: Path) -> PITClassificationStore:
        return cls(pd.read_parquet(path))

    def to_parquet(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".parquet.tmp")
        self._df.to_parquet(tmp, index=False)
        tmp.replace(path)

    def _resolve_visible_latest_revisions(
        self,
        as_of_ns: int,
        *,
        allowed_statuses: frozenset[str] | None = None,
        min_confidence: float = 0.0,
    ) -> pd.DataFrame:
        """Filter to known ``available_at <= as_of`` and resolve max ``revision`` per key."""
        if self._df.empty:
            return self._df.copy()

        mask = self._avail_valid & (self._avail_ns <= as_of_ns)
        visible = self._df.loc[mask].copy()
        if visible.empty:
            return visible

        # Keep latest revision per (issuer_id, group_id, effective_from) BEFORE status filtering
        # so a later revision with status UNKNOWN/RETROSPECTIVELY_REVISED properly supersedes
        # an earlier revision rather than silently resurrecting stale records.
        visible = visible.sort_values(
            ["issuer_id", "group_id", "effective_from", "revision"],
            ascending=[True, True, True, False],
            kind="mergesort",
        ).drop_duplicates(subset=["issuer_id", "group_id", "effective_from"], keep="first")

        statuses = DEFAULT_PIT_ALLOWED_STATUSES if allowed_statuses is None else allowed_statuses
        if statuses is not None:
            visible = visible.loc[visible["verification_status"].isin(statuses)]
        if min_confidence > 0.0:
            visible = visible.loc[visible["confidence"] >= float(min_confidence)]
        return visible.reset_index(drop=True)

    @staticmethod
    def _filter_active_on_date(df: pd.DataFrame, target_date: date) -> pd.DataFrame:
        if df.empty:
            return df
        active = [
            (ef <= target_date) and (et is None or target_date < et)
            for ef, et in zip(df["effective_from"], df["effective_to"], strict=True)
        ]
        return df.loc[active].reset_index(drop=True)

    @staticmethod
    def _check_active_integrity(active: pd.DataFrame, *, strict_no_overlap: bool) -> None:
        if active.empty or not strict_no_overlap:
            return

        # 1. Duplicate active membership for same (issuer_id, group_id)
        dup_ig = active.duplicated(subset=["issuer_id", "group_id"], keep=False)
        if dup_ig.any():
            sample = active.loc[
                dup_ig, ["symbol", "issuer_id", "group_id", "effective_from", "effective_to"]
            ]
            raise ClassificationIntegrityError(
                f"Duplicate active memberships detected:\n{sample.to_string(index=False)}"
            )

        # 2. L1 primary overlap within same issuer_id
        l1_prim = active.loc[
            (active["group_type"] == "L1_OFFICIAL_INDUSTRY") & (active["is_primary"])
        ]
        if not l1_prim.empty:
            dup_issuer = l1_prim.duplicated(subset=["issuer_id"], keep=False)
            if dup_issuer.any():
                sample = l1_prim.loc[
                    dup_issuer,
                    ["symbol", "issuer_id", "group_id", "effective_from", "effective_to"],
                ]
                raise ClassificationIntegrityError(
                    "Overlapping active L1 primary intervals for issuer_id:\n"
                    + sample.to_string(index=False)
                )
            # 3. Simultaneous conflicting L1 primary records on the same symbol (ticker collision)
            dup_sym = l1_prim.duplicated(subset=["symbol"], keep=False)
            if dup_sym.any():
                sample = l1_prim.loc[
                    dup_sym,
                    ["symbol", "issuer_id", "group_id", "effective_from", "effective_to"],
                ]
                raise ClassificationIntegrityError(
                    "Overlapping active L1 primary intervals on same symbol:\n"
                    + sample.to_string(index=False)
                )

    def get_membership(
        self,
        symbol: str,
        as_of: datetime | pd.Timestamp | str,
        *,
        group_type: str | None = None,
        min_confidence: float = 0.0,
        allowed_statuses: Iterable[str] | None = None,
        strict_no_overlap: bool = True,
    ) -> pd.DataFrame:
        """Return active PIT memberships for ``symbol`` as of ``as_of``."""
        as_of_ns, target_date = _scalar_as_of_to_utc_ns_and_date(as_of)
        sym = str(symbol).strip()
        statuses = frozenset(allowed_statuses) if allowed_statuses is not None else None
        resolved = self._resolve_visible_latest_revisions(
            as_of_ns, allowed_statuses=statuses, min_confidence=min_confidence
        )
        resolved = resolved.loc[resolved["symbol"] == sym]
        if group_type is not None:
            resolved = resolved.loc[resolved["group_type"] == group_type]
        active = self._filter_active_on_date(resolved, target_date)
        self._check_active_integrity(active, strict_no_overlap=strict_no_overlap)
        return active.sort_values(["group_type", "group_id"]).reset_index(drop=True)

    def get_group_members(
        self,
        group_id: str,
        as_of: datetime | pd.Timestamp | str,
        *,
        min_confidence: float = 0.0,
        allowed_statuses: Iterable[str] | None = None,
        strict_no_overlap: bool = True,
    ) -> pd.DataFrame:
        """Return all active PIT constituent memberships for ``group_id`` as of ``as_of``."""
        as_of_ns, target_date = _scalar_as_of_to_utc_ns_and_date(as_of)
        gid = str(group_id).strip()
        statuses = frozenset(allowed_statuses) if allowed_statuses is not None else None
        resolved = self._resolve_visible_latest_revisions(
            as_of_ns, allowed_statuses=statuses, min_confidence=min_confidence
        )
        # Validate integrity across the whole snapshot for affected symbols/issuers when checking
        # L1 overlap so conflicts across groups cannot hide inside a single-group filter.
        active_all = self._filter_active_on_date(resolved, target_date)
        in_group = active_all.loc[active_all["group_id"] == gid]
        if strict_no_overlap and not in_group.empty:
            affected_issuers = set(in_group["issuer_id"])
            self._check_active_integrity(
                active_all.loc[active_all["issuer_id"].isin(affected_issuers)],
                strict_no_overlap=True,
            )
        return in_group.sort_values(["symbol", "issuer_id"]).reset_index(drop=True)

    def get_classification_history(
        self,
        symbol: str,
        *,
        as_of: datetime | pd.Timestamp | str | None = None,
        include_unknown_availability: bool = False,
    ) -> pd.DataFrame:
        """Return full revision history for ``symbol`` (optionally capped at ``as_of``)."""
        if self._df.empty:
            return self._df.copy()
        sym = str(symbol).strip()
        mask = self._df["symbol"].to_numpy() == sym
        if as_of is not None:
            as_of_ns, _ = _scalar_as_of_to_utc_ns_and_date(as_of)
            avail_ok = self._avail_valid & (self._avail_ns <= as_of_ns)
            if include_unknown_availability:
                mask = mask & (avail_ok | (~self._avail_valid))
            else:
                mask = mask & avail_ok
        elif not include_unknown_availability:
            mask = mask & self._avail_valid

        hist = self._df.loc[mask].copy()
        return hist.sort_values(
            ["effective_from", "group_type", "group_id", "issuer_id", "revision"],
            ascending=[True, True, True, True, True],
            kind="mergesort",
        ).reset_index(drop=True)


def make_revision_record(
    *,
    symbol: str,
    issuer_id: str,
    market: str,
    group_id: str,
    group_name: str,
    group_type: str,
    effective_from: date,
    effective_to: date | None,
    available_at: datetime | pd.Timestamp | str | None,
    announcement_at: datetime | pd.Timestamp | str | None = None,
    vendor_revised_at: datetime | pd.Timestamp | str | None = None,
    retrieved_at: datetime | pd.Timestamp | str | None = None,
    source: str,
    source_document_id: str,
    revision: int = 1,
    confidence: float = 1.0,
    verification_status: str = "VERIFIED_HISTORICAL",
    is_primary: bool = True,
    notes: str = "",
) -> Mapping[str, Any]:
    """Convenience constructor matching the canonical 19-column schema."""
    return {
        "symbol": str(symbol).strip(),
        "issuer_id": str(issuer_id).strip(),
        "market": str(market).strip().upper(),
        "group_id": str(group_id).strip(),
        "group_name": str(group_name).strip(),
        "group_type": str(group_type).strip(),
        "effective_from": effective_from,
        "effective_to": effective_to,
        "available_at": available_at,
        "announcement_at": announcement_at,
        "vendor_revised_at": vendor_revised_at,
        "retrieved_at": retrieved_at,
        "source": str(source).strip(),
        "source_document_id": str(source_document_id).strip(),
        "revision": int(revision),
        "confidence": float(confidence),
        "verification_status": str(verification_status).strip(),
        "is_primary": bool(is_primary),
        "notes": str(notes),
    }


def conservative_month_end_cutoff(report_month: str) -> pd.Timestamp:
    """Return statutory post-month-end filing cutoff (next month 15th 23:59:59+08:00)."""
    y_str, m_str = report_month.split("-")
    y, m = int(y_str), int(m_str)
    ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
    return pd.Timestamp(datetime(ny, nm, 15, 23, 59, 59, tzinfo=TAIPEI_TZ)).as_unit("ns")


def conservative_report_start(report_month: str) -> date:
    y_str, m_str = report_month.split("-")
    return date(int(y_str), int(m_str), 1)


def conservative_next_month_start(report_month: str) -> date:
    y_str, m_str = report_month.split("-")
    y, m = int(y_str), int(m_str)
    ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
    return date(ny, nm, 1)


def default_taipei_ts(
    y: int, m: int, d: int, hh: int = 23, mm: int = 59, ss: int = 59
) -> pd.Timestamp:
    return pd.Timestamp(
        datetime.combine(date(y, m, d), time(hh, mm, ss), tzinfo=TAIPEI_TZ)
    ).as_unit("ns")
