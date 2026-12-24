"""Data quality, PIT integrity, unit consistency, boundary, and research-readiness validator."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum
from typing import Any

import numpy as np
import pandas as pd

from twquant.data.coverage import (
    FULL_CORPORATE_ACTION_CAPABILITIES,
    CoverageStatus,
    evaluate_symbol_coverage,
)
from twquant.data.providers import evaluate_data_sources
from twquant.data.schemas import (
    DEFAULT_RESEARCH_MARKETS,
    DatasetName,
    StorageTier,
    get_dataset_schema,
    resolve_primary_keys,
)
from twquant.data.storage import ParquetDuckDBStorage, VersionRecord
from twquant.domain import TAIPEI_TZ
from twquant.interfaces import TradingCalendar

_VALID_MARKETS = frozenset({"TWSE", "TPEX", "EMERGING"})


class ValidationSeverity(StrEnum):
    """Severity level of a data quality finding."""

    ERROR = "ERROR"
    WARNING = "WARNING"
    INFO = "INFO"


class ValidationStatus(StrEnum):
    """Aggregated dataset/report status with explicit non-hiding semantics.

    - ``PASS``: Zero errors and zero warnings; research-ready.
    - ``WARN``: Zero research-blocking errors, with visible warnings / excluded or
      quarantined out-of-scope diagnostics; research-ready for eligible records.
    - ``FAIL``: One or more ``ERROR`` violations affecting schema, PIT integrity, or
      research-eligible records; NOT research-ready.
    - ``NOT_VERIFIED``: Dataset missing, empty, or lacking required verification context.
    """

    PASS = "PASS"
    WARN = "WARN"
    FAIL = "FAIL"
    NOT_VERIFIED = "NOT_VERIFIED"


@dataclass(frozen=True)
class ValidationIssue:
    """Single structured data validation finding."""

    dataset: str
    check: str
    severity: ValidationSeverity
    message: str
    affected_rows: int = 0
    sample_keys: tuple[str, ...] = ()


@dataclass(frozen=True)
class DatasetCoverageSummary:
    """Three-layer provenance, record reconciliation, and readiness summary."""

    dataset: str
    version: str | None
    source: str | None
    source_version: str | None
    fetched_at: str | None
    row_count: int
    symbol_count: int
    min_date: date | None
    max_date: date | None
    missing_trading_days: tuple[date, ...] = ()
    raw_row_count: int | None = None
    eligible_row_count: int = 0
    excluded_row_count: int = 0
    quarantined_row_count: int = 0
    error_count: int = 0
    warning_count: int = 0
    status: ValidationStatus = ValidationStatus.PASS
    research_ready: bool = True


@dataclass(frozen=True)
class ValidationReport:
    """Complete validation output separating raw, processed, and research-eligible layers."""

    passed: bool
    issues: tuple[ValidationIssue, ...]
    coverage: tuple[DatasetCoverageSummary, ...]
    source_gaps: tuple[str, ...]
    validated_at: datetime
    status: ValidationStatus = ValidationStatus.PASS
    research_ready: bool = True
    raw_price_ready: bool = False
    adjusted_price_ready: bool = False
    total_return_ready: bool = False
    valuation_ready: bool = False

    @property
    def error_count(self) -> int:
        return sum(1 for issue in self.issues if issue.severity == ValidationSeverity.ERROR)

    @property
    def warning_count(self) -> int:
        return sum(1 for issue in self.issues if issue.severity == ValidationSeverity.WARNING)


def _aggregate_status(
    *,
    error_count: int,
    warning_count: int,
    row_count: int,
    has_missing_dataset: bool = False,
) -> tuple[ValidationStatus, bool]:
    if has_missing_dataset or error_count > 0:
        return ValidationStatus.FAIL, False
    if row_count == 0:
        return ValidationStatus.NOT_VERIFIED, False
    if warning_count > 0:
        return ValidationStatus.WARN, True
    return ValidationStatus.PASS, True


class DataValidator:
    """Validates duplicates, nulls, units, OHLC, finite values, boundaries, PIT, and gaps."""

    def __init__(
        self,
        calendar: TradingCalendar | None = None,
        *,
        research_markets: Sequence[str] = DEFAULT_RESEARCH_MARKETS,
    ) -> None:
        self._calendar = calendar
        self._research_markets = tuple(str(m).upper() for m in research_markets)

    def validate_dataframe(
        self,
        dataset: str | DatasetName,
        df: pd.DataFrame,
        *,
        version_record: VersionRecord | None = None,
        raw_row_count: int | None = None,
        expected_start_date: date | None = None,
        expected_end_date: date | None = None,
        security_master: pd.DataFrame | None = None,
        trading_halts: pd.DataFrame | None = None,
    ) -> tuple[list[ValidationIssue], DatasetCoverageSummary]:
        """Validate a single DataFrame against its canonical schema and domain rules."""
        ds_name = str(dataset)
        schema = get_dataset_schema(ds_name)
        issues: list[ValidationIssue] = []

        # 1. Provenance check (source, source_version, fetched_at)
        source = str(version_record.metadata.get("source")) if version_record else None
        source_version = (
            str(version_record.metadata.get("source_version"))
            if version_record and version_record.metadata.get("source_version") is not None
            else None
        )
        fetched_at = (
            str(version_record.metadata.get("fetched_at"))
            if version_record and version_record.metadata.get("fetched_at") is not None
            else None
        )
        if version_record is not None:
            if not version_record.metadata.get("source"):
                issues.append(
                    ValidationIssue(
                        dataset=ds_name,
                        check="provenance_source",
                        severity=ValidationSeverity.WARNING,
                        message="Manifest metadata is missing 'source' provenance field",
                    )
                )
            if not version_record.metadata.get("fetched_at"):
                issues.append(
                    ValidationIssue(
                        dataset=ds_name,
                        check="provenance_fetched_at",
                        severity=ValidationSeverity.WARNING,
                        message="Manifest metadata is missing 'fetched_at' download timestamp",
                    )
                )

        # 2. Required columns
        if schema is not None:
            missing_cols = [col for col in schema.required_columns if col not in df.columns]
            if missing_cols:
                issues.append(
                    ValidationIssue(
                        dataset=ds_name,
                        check="required_columns",
                        severity=ValidationSeverity.ERROR,
                        message=f"Missing required column(s): {missing_cols}",
                    )
                )
                return issues, DatasetCoverageSummary(
                    dataset=ds_name,
                    version=version_record.version if version_record else None,
                    source=source,
                    source_version=source_version,
                    fetched_at=fetched_at,
                    row_count=len(df),
                    raw_row_count=raw_row_count,
                    symbol_count=0,
                    min_date=None,
                    max_date=None,
                    error_count=1,
                    warning_count=sum(
                        1 for i in issues if i.severity == ValidationSeverity.WARNING
                    ),
                    status=ValidationStatus.FAIL,
                    research_ready=False,
                )

        # 3. Duplicate primary keys (unified physical key contract via resolve_primary_keys)
        if schema is not None and not df.empty:
            pkeys = list(resolve_primary_keys(ds_name, df.columns))
            if pkeys:
                dup_mask = df.duplicated(subset=pkeys, keep=False)
                if dup_mask.any():
                    samples = tuple(
                        str(tuple(row))
                        for row in df.loc[dup_mask, pkeys].head(5).itertuples(index=False)
                    )
                    issues.append(
                        ValidationIssue(
                            dataset=ds_name,
                            check="duplicate_primary_keys",
                            severity=ValidationSeverity.ERROR,
                            message=f"Duplicate rows detected on primary key {pkeys}",
                            affected_rows=int(dup_mask.sum()),
                            sample_keys=samples,
                        )
                    )

        # 4. Symbol string format (including leading-zero preservation) & timezone checks
        if "symbol" in df.columns and not df.empty:
            if pd.api.types.is_numeric_dtype(df["symbol"].dtype):
                issues.append(
                    ValidationIssue(
                        dataset=ds_name,
                        check="symbol_leading_zero_type",
                        severity=ValidationSeverity.ERROR,
                        message=(
                            "symbol column must be string dtype to preserve leading zeros "
                            "(e.g. '0050'), got numeric dtype"
                        ),
                        affected_rows=len(df),
                    )
                )
            bad_sym = df["symbol"].isna() | (df["symbol"].astype(str).str.strip() == "")
            if bad_sym.any():
                issues.append(
                    ValidationIssue(
                        dataset=ds_name,
                        check="symbol_format",
                        severity=ValidationSeverity.ERROR,
                        message="Found null or blank stock symbol values",
                        affected_rows=int(bad_sym.sum()),
                    )
                )

        if "currency" in df.columns and not df.empty:
            bad_ccy = df["currency"].isna() | (df["currency"].astype(str) != "TWD")
            if bad_ccy.any():
                issues.append(
                    ValidationIssue(
                        dataset=ds_name,
                        check="currency_unit",
                        severity=ValidationSeverity.ERROR,
                        message="Non-TWD or missing currency values found",
                        affected_rows=int(bad_ccy.sum()),
                    )
                )

        if schema is not None and not df.empty:
            for ts_col in schema.timestamp_columns:
                if ts_col in df.columns:
                    series = df[ts_col]
                    if not series.isna().all() and not isinstance(series.dtype, pd.DatetimeTZDtype):
                        issues.append(
                            ValidationIssue(
                                dataset=ds_name,
                                check=f"timezone_{ts_col}",
                                severity=ValidationSeverity.ERROR,
                                message=f"Timestamp column {ts_col!r} must be timezone-aware",
                                affected_rows=len(df),
                            )
                        )

        # 5. Dataset-specific financial, unit, finite, boundary & PIT checks
        if ds_name == DatasetName.DAILY_PRICES.value and not df.empty:
            self._check_available_at_non_null(ds_name, df, issues)
            self._check_daily_prices(ds_name, df, issues)
            if security_master is not None and not security_master.empty:
                self._check_price_listing_boundaries(
                    ds_name,
                    df,
                    security_master,
                    issues,
                    expected_start_date=expected_start_date,
                    expected_end_date=expected_end_date,
                    trading_halts=trading_halts,
                )
        elif ds_name == DatasetName.TOTAL_RETURN_PRICES.value and not df.empty:
            self._check_available_at_non_null(ds_name, df, issues)
            self._check_total_return_prices(ds_name, df, issues)
        elif ds_name == DatasetName.FUNDAMENTALS.value and not df.empty:
            self._check_fundamentals_pit(ds_name, df, issues)
        elif ds_name == DatasetName.VALUATIONS.value and not df.empty:
            self._check_available_at_non_null(ds_name, df, issues)
            self._check_valuations(ds_name, df, issues, security_master=security_master)
        elif ds_name == DatasetName.SECURITY_MASTER.value and not df.empty:
            self._check_security_master(ds_name, df, issues)
        elif ds_name == DatasetName.CORPORATE_ACTIONS.value and not df.empty:
            self._check_available_at_non_null(ds_name, df, issues)
            self._check_corporate_actions(ds_name, df, issues)

        # 6. Historical coverage & market calendar gap checks
        date_col = (
            "date"
            if "date" in df.columns
            else ("period_end" if "period_end" in df.columns else None)
        )
        min_d: date | None = None
        max_d: date | None = None
        missing_days: tuple[date, ...] = ()
        if date_col is not None and not df.empty:
            valid_dates = [
                d.date() if isinstance(d, datetime | pd.Timestamp) else d
                for d in df[date_col].dropna().tolist()
            ]
            if valid_dates:
                min_d = min(valid_dates)
                max_d = max(valid_dates)
                if (
                    date_col == "date"
                    and self._calendar is not None
                    and ds_name
                    in {
                        DatasetName.DAILY_PRICES.value,
                        DatasetName.TOTAL_RETURN_PRICES.value,
                    }
                ):
                    non_trading = sorted(
                        {d for d in valid_dates if not self._calendar.is_trading_day(d)}
                    )
                    if non_trading:
                        issues.append(
                            ValidationIssue(
                                dataset=ds_name,
                                check="non_trading_day_records",
                                severity=ValidationSeverity.ERROR,
                                message=(
                                    f"Found {len(non_trading)} observation date(s) outside "
                                    "official trading calendar"
                                ),
                                affected_rows=len(non_trading),
                                sample_keys=tuple(d.isoformat() for d in non_trading[:5]),
                            )
                        )
                    range_start = expected_start_date or min_d
                    range_end = expected_end_date or max_d
                    if range_end >= range_start:
                        expected_days = set(self._calendar.trading_days(range_start, range_end))
                        observed_days = set(valid_dates)
                        missing_days = tuple(sorted(expected_days - observed_days))
                        if missing_days:
                            issues.append(
                                ValidationIssue(
                                    dataset=ds_name,
                                    check="historical_trading_day_gaps",
                                    severity=ValidationSeverity.WARNING,
                                    message=(
                                        f"Missing {len(missing_days)} market trading day(s) in "
                                        f"[{range_start}, {range_end}]"
                                    ),
                                    affected_rows=len(missing_days),
                                    sample_keys=tuple(d.isoformat() for d in missing_days[:5]),
                                )
                            )

        # Compute three-layer record reconciliation
        if not df.empty and "research_eligible" in df.columns:
            eligible_count = int(df["research_eligible"].astype(bool).sum())
            excluded_count = len(df) - eligible_count
        else:
            eligible_count = len(df)
            excluded_count = 0

        if not df.empty and "quarantine_reason" in df.columns:
            quarantined_count = int(df["quarantine_reason"].notna().sum())
        else:
            quarantined_count = 0

        err_count = sum(1 for i in issues if i.severity == ValidationSeverity.ERROR)
        warn_count = sum(1 for i in issues if i.severity == ValidationSeverity.WARNING)
        status, ready = _aggregate_status(
            error_count=err_count,
            warning_count=warn_count,
            row_count=len(df),
        )

        sym_count = int(df["symbol"].nunique()) if "symbol" in df.columns else 0
        coverage = DatasetCoverageSummary(
            dataset=ds_name,
            version=version_record.version if version_record else None,
            source=source,
            source_version=source_version,
            fetched_at=fetched_at,
            row_count=len(df),
            raw_row_count=raw_row_count,
            eligible_row_count=eligible_count,
            excluded_row_count=excluded_count,
            quarantined_row_count=quarantined_count,
            error_count=err_count,
            warning_count=warn_count,
            status=status,
            research_ready=ready,
            symbol_count=sym_count,
            min_date=min_d,
            max_date=max_d,
            missing_trading_days=missing_days,
        )
        return issues, coverage

    @staticmethod
    def _check_finite_numeric_columns(
        ds_name: str,
        df: pd.DataFrame,
        columns: Sequence[str],
        issues: list[ValidationIssue],
    ) -> None:
        for col in columns:
            if col not in df.columns:
                continue
            vals = pd.to_numeric(df[col], errors="coerce").dropna()
            if vals.empty:
                continue
            inf_mask = ~np.isfinite(vals.to_numpy(dtype="float64"))
            if inf_mask.any():
                issues.append(
                    ValidationIssue(
                        dataset=ds_name,
                        check="non_finite_values",
                        severity=ValidationSeverity.ERROR,
                        message=f"Column {col!r} contains infinite (+Inf/-Inf) values",
                        affected_rows=int(inf_mask.sum()),
                    )
                )

    def _is_out_of_scope_row_mask(self, df: pd.DataFrame) -> pd.Series:
        """Identify rows explicitly classified as out-of-research-scope historical markets."""
        if "market" not in df.columns or "exclusion_reason" not in df.columns:
            return pd.Series(False, index=df.index)
        allowed = set(self._research_markets)
        out_mkt = ~df["market"].fillna("UNKNOWN").astype(str).str.upper().isin(allowed)
        out_reason = (
            df["exclusion_reason"]
            .fillna("")
            .astype(str)
            .map(
                lambda r: (
                    r == "pre_listing_unverified_market"
                    or r.startswith("out_of_research_scope_market:")
                    or r == "unknown_market_membership"
                )
            )
        )
        return out_mkt & out_reason

    def _check_daily_prices(
        self,
        ds_name: str,
        df: pd.DataFrame,
        issues: list[ValidationIssue],
    ) -> None:
        self._check_finite_numeric_columns(
            ds_name,
            df,
            ("open", "high", "low", "close", "turnover", "limit_up", "limit_down"),
            issues,
        )

        is_halted = (
            df["is_halted"].astype(bool)
            if "is_halted" in df.columns
            else pd.Series(False, index=df.index)
        )
        active = df[~is_halted]
        halted = df[is_halted]

        if not halted.empty:
            bad_halt = (halted["volume"].fillna(0) > 0) | (halted["turnover"].fillna(0.0) > 0.0)
            if bad_halt.any():
                issues.append(
                    ValidationIssue(
                        dataset=ds_name,
                        check="halted_nonzero_volume",
                        severity=ValidationSeverity.ERROR,
                        message="Halted/suspended bars must have volume == 0 and turnover == 0",
                        affected_rows=int(bad_halt.sum()),
                    )
                )

        null_active = (
            active[["open", "high", "low", "close", "volume", "turnover"]].isna().any(axis=1)
        )
        if null_active.any():
            issues.append(
                ValidationIssue(
                    dataset=ds_name,
                    check="missing_values",
                    severity=ValidationSeverity.ERROR,
                    message="Active (non-halted) daily bars contain missing OHLCV/turnover values",
                    affected_rows=int(null_active.sum()),
                )
            )

        bad_vol = df["volume"].isna() | (df["volume"] < 0)
        if bad_vol.any():
            issues.append(
                ValidationIssue(
                    dataset=ds_name,
                    check="volume_unit",
                    severity=ValidationSeverity.ERROR,
                    message="Volume (shares) must be non-negative and non-null",
                    affected_rows=int(bad_vol.sum()),
                )
            )
        bad_turnover = df["turnover"].isna() | (df["turnover"] < 0)
        if bad_turnover.any():
            issues.append(
                ValidationIssue(
                    dataset=ds_name,
                    check="turnover_unit",
                    severity=ValidationSeverity.ERROR,
                    message="Turnover (TWD) must be non-negative and non-null",
                    affected_rows=int(bad_turnover.sum()),
                )
            )

        # OHLC sanity: split strictly between in-scope listed rows (ERROR) and
        # excluded out-of-scope historical market rows (visible WARNING + quarantine)
        complete = active.dropna(subset=["open", "high", "low", "close"])
        if not complete.empty:
            finite_mask = (
                np.isfinite(complete["open"])
                & np.isfinite(complete["high"])
                & np.isfinite(complete["low"])
                & np.isfinite(complete["close"])
            )
            finite_bars = complete[finite_mask]

            non_pos = (
                (finite_bars["open"] <= 0)
                | (finite_bars["high"] <= 0)
                | (finite_bars["low"] <= 0)
                | (finite_bars["close"] <= 0)
            )
            if non_pos.any():
                issues.append(
                    ValidationIssue(
                        dataset=ds_name,
                        check="positive_prices",
                        severity=ValidationSeverity.ERROR,
                        message="Active bars must have strictly positive OHLC prices",
                        affected_rows=int(non_pos.sum()),
                    )
                )

            ohlc_bad = (
                (finite_bars["low"] > finite_bars["high"])
                | (finite_bars["open"] < finite_bars["low"])
                | (finite_bars["open"] > finite_bars["high"])
                | (finite_bars["close"] < finite_bars["low"])
                | (finite_bars["close"] > finite_bars["high"])
            )
            if ohlc_bad.any():
                out_of_scope = self._is_out_of_scope_row_mask(finite_bars)
                in_scope_bad = ohlc_bad & ~out_of_scope
                out_scope_bad = ohlc_bad & out_of_scope

                if in_scope_bad.any():
                    samples = tuple(
                        f"{row.date}:{row.symbol}"
                        for row in finite_bars.loc[in_scope_bad, ["date", "symbol"]]
                        .head(5)
                        .itertuples(index=False)
                    )
                    issues.append(
                        ValidationIssue(
                            dataset=ds_name,
                            check="ohlc_sanity",
                            severity=ValidationSeverity.ERROR,
                            message=(
                                "Research-eligible OHLC inequality violated "
                                "(low <= open/close <= high)"
                            ),
                            affected_rows=int(in_scope_bad.sum()),
                            sample_keys=samples,
                        )
                    )
                if out_scope_bad.any():
                    samples = tuple(
                        f"{row.date}:{row.symbol}"
                        for row in finite_bars.loc[out_scope_bad, ["date", "symbol"]]
                        .head(5)
                        .itertuples(index=False)
                    )
                    issues.append(
                        ValidationIssue(
                            dataset=ds_name,
                            check="excluded_out_of_scope_ohlc_anomaly",
                            severity=ValidationSeverity.WARNING,
                            message=(
                                "Excluded out-of-research-scope historical rows contain OHLC "
                                "anomalies (quarantined and blocked from MarketDataView)"
                            ),
                            affected_rows=int(out_scope_bad.sum()),
                            sample_keys=samples,
                        )
                    )

            traded = finite_bars[
                (finite_bars["volume"] > 0)
                & (finite_bars["turnover"].notna())
                & np.isfinite(finite_bars["turnover"])
                & (finite_bars["low"] > 0)
            ]
            if not traded.empty:
                implied_vwap = traded["turnover"] / traded["volume"]
                lower_bound = traded["low"] * 0.90 - 0.10
                upper_bound = traded["high"] * 1.10 + 0.10
                unit_mismatch = (implied_vwap < lower_bound) | (implied_vwap > upper_bound)
                if unit_mismatch.any():
                    samples = tuple(
                        f"{row.date}:{row.symbol}"
                        for row in traded.loc[unit_mismatch, ["date", "symbol"]]
                        .head(5)
                        .itertuples(index=False)
                    )
                    issues.append(
                        ValidationIssue(
                            dataset=ds_name,
                            check="volume_turnover_unit_mismatch",
                            severity=ValidationSeverity.ERROR,
                            message=(
                                "Implied VWAP (turnover / volume) falls outside [low, high] "
                                "tolerance; likely share/lot or TWD/thousand-TWD unit mismatch"
                            ),
                            affected_rows=int(unit_mismatch.sum()),
                            sample_keys=samples,
                        )
                    )

        if "limit_up" in df.columns and "limit_down" in df.columns:
            limits = df.dropna(subset=["limit_up", "limit_down"])
            bad_limits = (limits["limit_down"] <= 0) | (limits["limit_down"] > limits["limit_up"])
            if bad_limits.any():
                issues.append(
                    ValidationIssue(
                        dataset=ds_name,
                        check="price_limits",
                        severity=ValidationSeverity.ERROR,
                        message="Invalid limit_down/limit_up price bounds",
                        affected_rows=int(bad_limits.sum()),
                    )
                )

    def _check_price_listing_boundaries(
        self,
        ds_name: str,
        prices: pd.DataFrame,
        security_master: pd.DataFrame,
        issues: list[ValidationIssue],
        *,
        expected_start_date: date | None,
        expected_end_date: date | None,
        trading_halts: pd.DataFrame | None = None,
    ) -> None:
        sm_by_sym: dict[str, list[dict[str, Any]]] = {}
        for rec in security_master.to_dict(orient="records"):
            sm_by_sym.setdefault(str(rec["symbol"]).strip(), []).append(rec)

        halts_by_sym: dict[str, list[tuple[date, date]]] = {}
        if trading_halts is not None and not trading_halts.empty:
            for rec in trading_halts.to_dict(orient="records"):
                sym = str(rec["symbol"]).strip()
                hs = rec.get("halt_start")
                he = rec.get("halt_end")
                if hs is not None and not pd.isna(hs):
                    hs_d = hs.date() if isinstance(hs, datetime | pd.Timestamp) else hs
                    if he is None or pd.isna(he):
                        he_d = hs_d
                    elif isinstance(he, datetime | pd.Timestamp):
                        he_d = he.date()
                    else:
                        he_d = he
                    halts_by_sym.setdefault(sym, []).append((hs_d, he_d))

        pre_ipo_keys: list[str] = []
        post_delist_keys: list[str] = []
        missing_sym_samples: list[str] = []
        confirmed_halt_samples: list[str] = []
        total_missing_sym_days = 0
        total_confirmed_halt_days = 0

        all_price_dates = [
            d.date() if isinstance(d, datetime | pd.Timestamp) else d
            for d in prices["date"].dropna().tolist()
        ]
        dataset_min_d = min(all_price_dates) if all_price_dates else None
        dataset_max_d = max(all_price_dates) if all_price_dates else None

        for sym, grp in prices.groupby("symbol"):
            sym_str = str(sym)
            sm_rows = sm_by_sym.get(sym_str)
            if not sm_rows:
                continue
            listing_dates = [
                (
                    r["listing_date"].date()
                    if isinstance(r["listing_date"], datetime | pd.Timestamp)
                    else r["listing_date"]
                )
                for r in sm_rows
                if r.get("listing_date") is not None and not pd.isna(r.get("listing_date"))
            ]
            delist_dates = [
                (
                    r["delisting_date"].date()
                    if isinstance(r["delisting_date"], datetime | pd.Timestamp)
                    else r["delisting_date"]
                )
                for r in sm_rows
                if r.get("delisting_date") is not None and not pd.isna(r.get("delisting_date"))
            ]
            # Earliest known listing date (only applies if all rows have known listing_date
            # or no earlier row has unknown listing_date)
            all_have_listing = len(listing_dates) == len(sm_rows)
            listing_d = min(listing_dates) if (all_have_listing and listing_dates) else None
            # Final delisting date applies only if every historical segment is terminated
            all_have_delist = len(delist_dates) == len(sm_rows)
            delist_d = max(delist_dates) if (all_have_delist and delist_dates) else None
            dates = [
                d.date() if isinstance(d, datetime | pd.Timestamp) else d
                for d in grp["date"].dropna().tolist()
            ]
            if listing_d is not None and not pd.isna(listing_d):
                for d in dates:
                    if d < listing_d:
                        pre_ipo_keys.append(f"{d.isoformat()}:{sym_str}")
            if delist_d is not None and not pd.isna(delist_d):
                for d in dates:
                    if d >= delist_d:
                        post_delist_keys.append(f"{d.isoformat()}:{sym_str}")

            if self._calendar is not None and dates:
                if expected_start_date is not None:
                    win_start = expected_start_date
                elif listing_d is not None and dataset_min_d is not None:
                    win_start = max(dataset_min_d, listing_d)
                else:
                    win_start = min(dates)

                if expected_end_date is not None:
                    win_end = expected_end_date
                elif delist_d is not None and dataset_max_d is not None:
                    win_end = min(dataset_max_d, delist_d - timedelta(days=1))
                else:
                    win_end = max(dates)

                if listing_d is not None and not pd.isna(listing_d):
                    win_start = max(win_start, listing_d)
                if delist_d is not None and not pd.isna(delist_d):
                    win_end = min(win_end, delist_d - timedelta(days=1))
                if win_end >= win_start:
                    expected_sym_days = set(self._calendar.trading_days(win_start, win_end))
                    missing = sorted(expected_sym_days - set(dates))
                    sym_halts = halts_by_sym.get(sym_str, [])
                    for m in missing:
                        is_confirmed = any(hs <= m <= he for hs, he in sym_halts)
                        if is_confirmed:
                            total_confirmed_halt_days += 1
                            if len(confirmed_halt_samples) < 5:
                                confirmed_halt_samples.append(f"{m.isoformat()}:{sym_str}")
                        else:
                            total_missing_sym_days += 1
                            if len(missing_sym_samples) < 5:
                                missing_sym_samples.append(f"{m.isoformat()}:{sym_str}")

        if pre_ipo_keys:
            issues.append(
                ValidationIssue(
                    dataset=ds_name,
                    check="pre_ipo_observation",
                    severity=ValidationSeverity.WARNING,
                    message=(
                        "Found daily_prices rows prior to official listing_date "
                        "(excluded from TWSE/TPEx research scope; preserved in raw/processed)"
                    ),
                    affected_rows=len(pre_ipo_keys),
                    sample_keys=tuple(pre_ipo_keys[:5]),
                )
            )
        if post_delist_keys:
            issues.append(
                ValidationIssue(
                    dataset=ds_name,
                    check="post_delisting_observation",
                    severity=ValidationSeverity.ERROR,
                    message="Found daily_prices rows on or after official delisting_date",
                    affected_rows=len(post_delist_keys),
                    sample_keys=tuple(post_delist_keys[:5]),
                )
            )
        if total_confirmed_halt_days > 0:
            issues.append(
                ValidationIssue(
                    dataset=ds_name,
                    check="confirmed_suspension_no_bar",
                    severity=ValidationSeverity.INFO,
                    message=(
                        f"{total_confirmed_halt_days} symbol-date(s) absent from daily_prices "
                        "matched confirmed official suspension/cessation records "
                        "(no synthetic OHLC)"
                    ),
                    affected_rows=total_confirmed_halt_days,
                    sample_keys=tuple(confirmed_halt_samples),
                )
            )
        if total_missing_sym_days > 0:
            issues.append(
                ValidationIssue(
                    dataset=ds_name,
                    check="missing_symbol_trading_days",
                    severity=ValidationSeverity.WARNING,
                    message=(
                        f"Found {total_missing_sym_days} unconfirmed symbol-date missing "
                        "observation(s) within active listing bounds "
                        "(not silently treated as suspended)"
                    ),
                    affected_rows=total_missing_sym_days,
                    sample_keys=tuple(missing_sym_samples),
                )
            )

    @staticmethod
    def _check_available_at_non_null(
        ds_name: str,
        df: pd.DataFrame,
        issues: list[ValidationIssue],
    ) -> None:
        if "available_at" not in df.columns:
            return
        missing = df["available_at"].isna()
        if missing.any():
            issues.append(
                ValidationIssue(
                    dataset=ds_name,
                    check="pit_missing_available_at",
                    severity=ValidationSeverity.ERROR,
                    message=(
                        f"{ds_name}.available_at contains null/NaT values "
                        "(unknown availability must not silently become historically available)"
                    ),
                    affected_rows=int(missing.sum()),
                )
            )

    @staticmethod
    def _check_security_master(
        ds_name: str,
        df: pd.DataFrame,
        issues: list[ValidationIssue],
    ) -> None:
        DataValidator._check_available_at_non_null(ds_name, df, issues)
        missing_eff = df["effective_date"].isna()
        if missing_eff.any():
            issues.append(
                ValidationIssue(
                    dataset=ds_name,
                    check="missing_effective_date",
                    severity=ValidationSeverity.ERROR,
                    message="security_master.effective_date contains null values",
                    affected_rows=int(missing_eff.sum()),
                )
            )
        if "market" in df.columns:
            bad_mkt = ~df["market"].astype(str).str.upper().isin(_VALID_MARKETS)
            if bad_mkt.any():
                issues.append(
                    ValidationIssue(
                        dataset=ds_name,
                        check="invalid_market",
                        severity=ValidationSeverity.WARNING,
                        message="security_master contains unrecognized market code(s)",
                        affected_rows=int(bad_mkt.sum()),
                    )
                )
        both_dates = df.dropna(subset=["listing_date", "delisting_date"])
        if not both_dates.empty:
            inverted = both_dates["delisting_date"] < both_dates["listing_date"]
            if inverted.any():
                issues.append(
                    ValidationIssue(
                        dataset=ds_name,
                        check="delisting_before_listing",
                        severity=ValidationSeverity.ERROR,
                        message="security_master has delisting_date earlier than listing_date",
                        affected_rows=int(inverted.sum()),
                    )
                )
        missing_listing = df["listing_date"].isna()
        if missing_listing.any():
            samples = tuple(df.loc[missing_listing, "symbol"].astype(str).head(5).tolist())
            issues.append(
                ValidationIssue(
                    dataset=ds_name,
                    check="missing_listing_date",
                    severity=ValidationSeverity.WARNING,
                    message=(
                        "security_master contains rows with unavailable listing_date "
                        "(not fabricated; use evidence-based minimum listing age lower bounds)"
                    ),
                    affected_rows=int(missing_listing.sum()),
                    sample_keys=samples,
                )
            )
        unknown_sec = df["security_type"].isna() | (
            df["security_type"].astype(str).str.lower() == "unknown"
        )
        if unknown_sec.any():
            samples = tuple(df.loc[unknown_sec, "symbol"].astype(str).head(5).tolist())
            issues.append(
                ValidationIssue(
                    dataset=ds_name,
                    check="unknown_security_type",
                    severity=ValidationSeverity.WARNING,
                    message=(
                        "security_master contains rows with unknown security_type "
                        "(cannot be assumed to be common_stock)"
                    ),
                    affected_rows=int(unknown_sec.sum()),
                    sample_keys=samples,
                )
            )

    @staticmethod
    def _check_corporate_actions(
        ds_name: str,
        df: pd.DataFrame,
        issues: list[ValidationIssue],
    ) -> None:
        DataValidator._check_finite_numeric_columns(
            ds_name, df, ("cash_per_share", "share_ratio"), issues
        )
        unsupported_mask = pd.Series(False, index=df.index)
        if "validation_status" in df.columns:
            unsupported_mask = (
                df["validation_status"]
                .astype(str)
                .str.upper()
                .isin({"UNSUPPORTED_MISSING_TERMS", "UNSUPPORTED_EVENT_TYPE"})
            )
            if unsupported_mask.any():
                samples = tuple(
                    f"{r.ex_date}:{r.symbol}:{getattr(r, 'event_type', r.action_type)}"
                    for r in df[unsupported_mask].head(5).itertuples(index=False)
                )
                issues.append(
                    ValidationIssue(
                        dataset=ds_name,
                        check="unsupported_corporate_action",
                        severity=ValidationSeverity.WARNING,
                        message=(
                            "corporate_actions contains unsupported/incomplete event(s) "
                            "(preserved in storage; derived returns explicitly flagged)"
                        ),
                        affected_rows=int(unsupported_mask.sum()),
                        sample_keys=samples,
                    )
                )

        supported_df = df[~unsupported_mask]
        if not supported_df.empty:
            neg_cash = supported_df["cash_per_share"].isna() | (supported_df["cash_per_share"] < 0)
            if neg_cash.any():
                issues.append(
                    ValidationIssue(
                        dataset=ds_name,
                        check="negative_cash_dividend",
                        severity=ValidationSeverity.ERROR,
                        message="corporate_actions.cash_per_share must be >= 0",
                        affected_rows=int(neg_cash.sum()),
                    )
                )
            bad_ratio = supported_df["share_ratio"].isna() | (supported_df["share_ratio"] <= 0)
            if bad_ratio.any():
                issues.append(
                    ValidationIssue(
                        dataset=ds_name,
                        check="invalid_share_ratio",
                        severity=ValidationSeverity.ERROR,
                        message="corporate_actions.share_ratio must be > 0",
                        affected_rows=int(bad_ratio.sum()),
                    )
                )
        both = df.dropna(subset=["ex_date", "payment_date"])
        if not both.empty:
            inverted = both["payment_date"] < both["ex_date"]
            if inverted.any():
                issues.append(
                    ValidationIssue(
                        dataset=ds_name,
                        check="payment_before_ex_date",
                        severity=ValidationSeverity.ERROR,
                        message="corporate_actions.payment_date precedes ex_date",
                        affected_rows=int(inverted.sum()),
                    )
                )

    @staticmethod
    def _check_valuations(
        ds_name: str,
        df: pd.DataFrame,
        issues: list[ValidationIssue],
        *,
        security_master: pd.DataFrame | None = None,
    ) -> None:
        DataValidator._check_finite_numeric_columns(
            ds_name, df, ("pe", "pb", "dividend_yield"), issues
        )
        if "pb" in df.columns:
            neg_pb = df["pb"].dropna() < 0
            if neg_pb.any():
                issues.append(
                    ValidationIssue(
                        dataset=ds_name,
                        check="negative_pb_observation",
                        severity=ValidationSeverity.WARNING,
                        message="valuations.pb contains negative book-value multiple(s)",
                        affected_rows=int(neg_pb.sum()),
                    )
                )
        if "dividend_yield" in df.columns:
            neg_dy = df["dividend_yield"].dropna() < 0
            if neg_dy.any():
                issues.append(
                    ValidationIssue(
                        dataset=ds_name,
                        check="negative_dividend_yield",
                        severity=ValidationSeverity.ERROR,
                        message="valuations.dividend_yield must be >= 0 when present",
                        affected_rows=int(neg_dy.sum()),
                    )
                )
        if "pe_status" in df.columns:
            inv_denom = df["pe_status"].astype(str).str.upper() == "INVALID_DENOMINATOR"
            if inv_denom.any():
                issues.append(
                    ValidationIssue(
                        dataset=ds_name,
                        check="valuation_invalid_denominator",
                        severity=ValidationSeverity.INFO,
                        message=(
                            "valuations contains PE observations with non-positive/invalid "
                            "denominator (normalized to NaN, not zero)"
                        ),
                        affected_rows=int(inv_denom.sum()),
                    )
                )
        if security_master is not None and not security_master.empty:
            sm_by_sym: dict[str, list[dict[str, Any]]] = {}
            for rec in security_master.to_dict(orient="records"):
                sm_by_sym.setdefault(str(rec["symbol"]).strip(), []).append(rec)
            leaked_pre_ipo: list[str] = []
            leaked_post_delist: list[str] = []
            has_elig = "research_eligible" in df.columns
            for row in df.itertuples(index=False):
                if has_elig and not bool(getattr(row, "research_eligible", True)):
                    continue
                sym = str(row.symbol).strip()
                sm_rows = sm_by_sym.get(sym)
                if not sm_rows:
                    continue
                obs_d = (
                    row.date.date() if isinstance(row.date, datetime | pd.Timestamp) else row.date
                )
                l_dates = [
                    r["listing_date"].date()
                    if isinstance(r["listing_date"], datetime | pd.Timestamp)
                    else r["listing_date"]
                    for r in sm_rows
                    if r.get("listing_date") is not None and not pd.isna(r.get("listing_date"))
                ]
                d_dates = [
                    r["delisting_date"].date()
                    if isinstance(r["delisting_date"], datetime | pd.Timestamp)
                    else r["delisting_date"]
                    for r in sm_rows
                    if r.get("delisting_date") is not None and not pd.isna(r.get("delisting_date"))
                ]
                if len(l_dates) == len(sm_rows) and l_dates and obs_d < min(l_dates):
                    leaked_pre_ipo.append(f"{obs_d.isoformat()}:{sym}")
                if len(d_dates) == len(sm_rows) and d_dates and obs_d >= max(d_dates):
                    leaked_post_delist.append(f"{obs_d.isoformat()}:{sym}")
            if leaked_pre_ipo:
                issues.append(
                    ValidationIssue(
                        dataset=ds_name,
                        check="valuation_pre_ipo_eligible_leak",
                        severity=ValidationSeverity.ERROR,
                        message="Research-eligible valuations contain rows prior to listing_date",
                        affected_rows=len(leaked_pre_ipo),
                        sample_keys=tuple(leaked_pre_ipo[:5]),
                    )
                )
            if leaked_post_delist:
                issues.append(
                    ValidationIssue(
                        dataset=ds_name,
                        check="valuation_post_delisting_eligible_leak",
                        severity=ValidationSeverity.ERROR,
                        message="Research-eligible valuations contain rows on/after delisting_date",
                        affected_rows=len(leaked_post_delist),
                        sample_keys=tuple(leaked_post_delist[:5]),
                    )
                )

    @staticmethod
    def _check_total_return_prices(
        ds_name: str,
        df: pd.DataFrame,
        issues: list[ValidationIssue],
    ) -> None:
        DataValidator._check_finite_numeric_columns(ds_name, df, ("tr_close",), issues)
        flagged_mask = pd.Series(False, index=df.index)
        if "is_adjustment_valid" in df.columns:
            flagged_mask = ~df["is_adjustment_valid"].astype(bool)
            if flagged_mask.any():
                samples = tuple(
                    f"{r.date}:{r.symbol}:{getattr(r, 'adjustment_status', 'INVALID')}"
                    for r in df[flagged_mask].head(5).itertuples(index=False)
                )
                issues.append(
                    ValidationIssue(
                        dataset=ds_name,
                        check="total_return_adjustment_discontinuity",
                        severity=ValidationSeverity.WARNING,
                        message=(
                            "total_return_prices contains rows flagged for unsupported corporate "
                            "actions or missing prices (no artificial return computed)"
                        ),
                        affected_rows=int(flagged_mask.sum()),
                        sample_keys=samples,
                    )
                )
        valid_rows = df[~flagged_mask]
        if not valid_rows.empty:
            bad = valid_rows["tr_close"].isna() | (valid_rows["tr_close"] <= 0)
            if bad.any():
                issues.append(
                    ValidationIssue(
                        dataset=ds_name,
                        check="total_return_positive",
                        severity=ValidationSeverity.ERROR,
                        message=(
                            "total_return_prices.tr_close must be strictly positive and non-null"
                        ),
                        affected_rows=int(bad.sum()),
                    )
                )

        # Segmented TRI integrity checks (EXP002A.1)
        if "tri_segment_id" not in df.columns:
            issues.append(
                ValidationIssue(
                    dataset=ds_name,
                    check="legacy_unsegmented_total_return_prices",
                    severity=ValidationSeverity.WARNING,
                    message=(
                        "total_return_prices lacks 'tri_segment_id' (legacy pre-EXP002A.1 schema; "
                        "rebuild via DataSyncPipeline.build_total_return_prices(incremental=False))"
                    ),
                    affected_rows=len(df),
                )
            )
            return

        seg_num = pd.to_numeric(df["tri_segment_id"], errors="coerce")
        if "is_adjustment_valid" in df.columns:
            valid_mask = df["is_adjustment_valid"].astype(bool)
            bad_valid_seg = valid_mask & (seg_num.isna() | (seg_num < 0))
            if bad_valid_seg.any():
                issues.append(
                    ValidationIssue(
                        dataset=ds_name,
                        check="tri_segment_valid_row_invalid_id",
                        severity=ValidationSeverity.ERROR,
                        message="Valid TRI rows must have non-negative integer tri_segment_id",
                        affected_rows=int(bad_valid_seg.sum()),
                    )
                )
            bad_invalid_seg = (~valid_mask) & seg_num.notna() & (seg_num >= 0)
            if bad_invalid_seg.any():
                issues.append(
                    ValidationIssue(
                        dataset=ds_name,
                        check="tri_segment_invalid_row_nonnegative_id",
                        severity=ValidationSeverity.ERROR,
                        message="Invalid TRI rows must use tri_segment_id = -1",
                        affected_rows=int(bad_invalid_seg.sum()),
                    )
                )

        # Monotonicity, uniqueness, discontinuity isolation, and no fabricated restart return
        non_monotonic_syms: list[str] = []
        reconnected_syms: list[str] = []
        recovered_after_unresolved_syms: list[str] = []
        fabricated_restart_rows = 0
        unresolved_statuses = {"UNVERIFIED_CORPORATE_ACTIONS", "INVALID_EVENT"}
        if "symbol" in df.columns and "date" in df.columns:
            ordered = df.assign(_seg_num=seg_num).sort_values(["symbol", "date"], kind="mergesort")
            has_adj_status = "adjustment_status" in ordered.columns
            has_daily_ret = "daily_total_return" in ordered.columns
            for sym, grp in ordered.groupby("symbol", sort=False):
                sym_str = str(sym)
                last_valid_seg: int | None = None
                saw_discontinuity_since_valid = False
                saw_unresolved = False
                seen_segs: set[int] = set()
                seg_list = grp["_seg_num"].tolist()
                status_list = (
                    grp["adjustment_status"].astype(str).tolist()
                    if has_adj_status
                    else [""] * len(seg_list)
                )
                ret_list = (
                    grp["daily_total_return"].tolist() if has_daily_ret else [None] * len(seg_list)
                )
                for seg_raw, adj_st, d_ret in zip(seg_list, status_list, ret_list, strict=True):
                    if pd.notna(seg_raw) and int(seg_raw) >= 0:
                        sv = int(seg_raw)
                        if saw_unresolved:
                            recovered_after_unresolved_syms.append(sym_str)
                        if (
                            saw_discontinuity_since_valid
                            and last_valid_seg is not None
                            and sv <= last_valid_seg
                        ):
                            reconnected_syms.append(sym_str)
                        if last_valid_seg is not None and sv < last_valid_seg:
                            non_monotonic_syms.append(sym_str)
                        if sv not in seen_segs:
                            seen_segs.add(sv)
                            if sv > 0 and has_daily_ret and pd.notna(d_ret):
                                fabricated_restart_rows += 1
                        last_valid_seg = sv
                        saw_discontinuity_since_valid = False
                    elif adj_st == "UNSUPPORTED_CORPORATE_ACTION":
                        saw_discontinuity_since_valid = True
                    elif adj_st in unresolved_statuses:
                        saw_unresolved = True
                    # MISSING_PRICE / MISSING_EX_DATE_PRICE preserve continuity flags
        if non_monotonic_syms:
            uniq_nm = list(dict.fromkeys(non_monotonic_syms))
            issues.append(
                ValidationIssue(
                    dataset=ds_name,
                    check="tri_segment_non_monotonic",
                    severity=ValidationSeverity.ERROR,
                    message=(
                        "tri_segment_id must be monotonically non-decreasing within each symbol"
                    ),
                    affected_rows=len(uniq_nm),
                    sample_keys=tuple(uniq_nm[:10]),
                )
            )
        if reconnected_syms:
            uniq_rc = list(dict.fromkeys(reconnected_syms))
            issues.append(
                ValidationIssue(
                    dataset=ds_name,
                    check="tri_segment_reconnected_across_discontinuity",
                    severity=ValidationSeverity.ERROR,
                    message=(
                        "tri_segment_id must strictly increase after an "
                        "UNSUPPORTED_CORPORATE_ACTION discontinuity (cannot reconnect segments)"
                    ),
                    affected_rows=len(uniq_rc),
                    sample_keys=tuple(uniq_rc[:10]),
                )
            )
        if recovered_after_unresolved_syms:
            uniq_ru = list(dict.fromkeys(recovered_after_unresolved_syms))
            issues.append(
                ValidationIssue(
                    dataset=ds_name,
                    check="tri_segment_recovered_after_unresolved",
                    severity=ValidationSeverity.ERROR,
                    message=(
                        "Valid TRI segment must not follow UNVERIFIED_CORPORATE_ACTIONS or "
                        "INVALID_EVENT rows"
                    ),
                    affected_rows=len(uniq_ru),
                    sample_keys=tuple(uniq_ru[:10]),
                )
            )
        if fabricated_restart_rows > 0:
            issues.append(
                ValidationIssue(
                    dataset=ds_name,
                    check="tri_segment_fabricated_restart_return",
                    severity=ValidationSeverity.ERROR,
                    message=(
                        "First observation of a restarted segment (tri_segment_id > 0) must not "
                        "have a fabricated daily_total_return"
                    ),
                    affected_rows=fabricated_restart_rows,
                )
            )

    @staticmethod
    def _check_fundamentals_pit(
        ds_name: str,
        df: pd.DataFrame,
        issues: list[ValidationIssue],
    ) -> None:
        DataValidator._check_finite_numeric_columns(ds_name, df, ("value",), issues)
        missing_avail = df["available_at"].isna()
        if missing_avail.any():
            issues.append(
                ValidationIssue(
                    dataset=ds_name,
                    check="pit_missing_available_at",
                    severity=ValidationSeverity.ERROR,
                    message=(
                        "Fundamental records missing available_at timestamp "
                        "(unknown publication date must not be substituted with period_end)"
                    ),
                    affected_rows=int(missing_avail.sum()),
                )
            )

        valid_avail = df.dropna(subset=["available_at", "period_end"])
        if not valid_avail.empty and isinstance(
            valid_avail["available_at"].dtype, pd.DatetimeTZDtype
        ):
            avail_dates = valid_avail["available_at"].dt.tz_convert(TAIPEI_TZ).dt.date
            period_ends = valid_avail["period_end"].map(
                lambda d: d.date() if isinstance(d, datetime | pd.Timestamp) else d
            )
            illegal_backfill = avail_dates <= period_ends
            if illegal_backfill.any():
                issues.append(
                    ValidationIssue(
                        dataset=ds_name,
                        check="pit_period_end_backfill",
                        severity=ValidationSeverity.ERROR,
                        message=(
                            "available_at date is on or before period_end "
                            "(prohibited look-ahead / period_end substitution)"
                        ),
                        affected_rows=int(illegal_backfill.sum()),
                    )
                )

        if "published_at" in df.columns:
            both = df.dropna(subset=["available_at", "published_at"])
            if (
                not both.empty
                and isinstance(both["available_at"].dtype, pd.DatetimeTZDtype)
                and isinstance(both["published_at"].dtype, pd.DatetimeTZDtype)
            ):
                inverted = both["available_at"] < both["published_at"]
                if inverted.any():
                    issues.append(
                        ValidationIssue(
                            dataset=ds_name,
                            check="pit_available_before_published",
                            severity=ValidationSeverity.ERROR,
                            message="available_at precedes published_at",
                            affected_rows=int(inverted.sum()),
                        )
                    )

    def validate_storage(
        self,
        storage: ParquetDuckDBStorage,
        *,
        datasets: Sequence[str] | None = None,
        tier: StorageTier = StorageTier.PROCESSED,
        expected_start_date: date | None = None,
        expected_end_date: date | None = None,
    ) -> ValidationReport:
        """Validate stored Parquet datasets and report raw/processed/eligible readiness."""
        target_datasets = (
            tuple(datasets) if datasets is not None else storage.list_datasets(tier=tier)
        )
        all_issues: list[ValidationIssue] = []
        coverages: list[DatasetCoverageSummary] = []
        sources_seen: set[str] = set()

        sec_master_df: pd.DataFrame | None = None
        if storage.list_versions(DatasetName.SECURITY_MASTER.value, tier=tier):
            sec_master_df = storage.read(DatasetName.SECURITY_MASTER.value, tier=tier)

        halts_df: pd.DataFrame | None = None
        if storage.list_versions(DatasetName.TRADING_HALTS.value, tier=tier):
            halts_df = storage.read(DatasetName.TRADING_HALTS.value, tier=tier)

        missing_any = False
        for ds in target_datasets:
            versions = storage.list_versions(ds, tier=tier)
            if not versions:
                missing_any = True
                all_issues.append(
                    ValidationIssue(
                        dataset=ds,
                        check="dataset_missing",
                        severity=ValidationSeverity.ERROR,
                        message=f"Dataset {ds!r} has no stored versions in tier {tier.value!r}",
                    )
                )
                continue
            record = storage.get_version_record(ds, tier=tier)
            if record.metadata.get("source"):
                sources_seen.add(str(record.metadata["source"]).lower())

            raw_count: int | None = None
            raw_versions = storage.list_versions(ds, tier=StorageTier.RAW)
            if raw_versions:
                raw_count = sum(
                    storage.get_version_record(ds, version=v, tier=StorageTier.RAW).row_count
                    for v in raw_versions
                )

            df = storage.read(ds, tier=tier)
            ds_issues, ds_cov = self.validate_dataframe(
                ds,
                df,
                version_record=record,
                raw_row_count=raw_count,
                expected_start_date=expected_start_date,
                expected_end_date=expected_end_date,
                security_master=(
                    sec_master_df
                    if ds in {DatasetName.DAILY_PRICES.value, DatasetName.VALUATIONS.value}
                    else None
                ),
                trading_halts=halts_df if ds == DatasetName.DAILY_PRICES.value else None,
            )

            # Cross-dataset readiness gate for total_return_prices (AUDIT-1.2B-001 & FINAL-004):
            # 1. Verify every symbol marked is_adjustment_valid=True has COMPLETE corporate_actions
            #    coverage whenever coverage/watermarks are tracked OR corporate_actions was never
            #    fetched for a twquant_adjustments derived table.
            # 2. Never mark total_return_ready=True if UNVERIFIED_CORPORATE_ACTIONS rows exist
            #    or zero valid TRI observations exist.
            if ds == DatasetName.TOTAL_RETURN_PRICES.value and not df.empty:
                ca_ds = DatasetName.CORPORATE_ACTIONS.value
                ca_cov_records = storage.read_coverage(ca_ds, tier=tier)
                ca_wm = storage.read_watermarks(ca_ds, tier=tier)
                has_ca_ds = bool(storage.list_versions(ca_ds, tier=tier))
                is_derived_tr = str(ds_cov.source or "") == "twquant_adjustments"
                should_check_cov = (
                    ca_cov_records is not None or bool(ca_wm) or (is_derived_tr and not has_ca_ds)
                )
                tr_readiness_blocked = False

                if should_check_cov:
                    valid_tr = (
                        df[df["is_adjustment_valid"].astype(bool)]
                        if "is_adjustment_valid" in df.columns
                        else df
                    )
                    unverified_valid_syms: list[str] = []
                    for sym, grp in valid_tr.groupby("symbol"):
                        sym_str = str(sym).strip()
                        valid_d = [
                            d.date() if isinstance(d, datetime | pd.Timestamp) else d
                            for d in grp["date"].dropna().tolist()
                        ]
                        if not valid_d:
                            continue
                        assess = evaluate_symbol_coverage(
                            ca_cov_records,
                            dataset=ca_ds,
                            symbol=sym_str,
                            required_start=min(valid_d),
                            required_end=max(valid_d),
                            required_capabilities=FULL_CORPORATE_ACTION_CAPABILITIES,
                            has_legacy_rows_without_metadata=has_ca_ds and (sym_str in ca_wm),
                        )
                        if assess.status != CoverageStatus.COMPLETE:
                            unverified_valid_syms.append(f"{sym_str}({assess.status.value})")
                    if unverified_valid_syms:
                        tr_readiness_blocked = True
                        ds_issues.append(
                            ValidationIssue(
                                dataset=ds,
                                check="unverified_corporate_actions_coverage",
                                severity=ValidationSeverity.ERROR,
                                message=(
                                    "total_return_prices marks symbol(s) as VALID without "
                                    "COMPLETE corporate_actions coverage"
                                ),
                                affected_rows=len(unverified_valid_syms),
                                sample_keys=tuple(unverified_valid_syms[:10]),
                            )
                        )

                if "adjustment_status" in df.columns:
                    unver_mask = (
                        df["adjustment_status"].astype(str) == "UNVERIFIED_CORPORATE_ACTIONS"
                    )
                    if unver_mask.any():
                        tr_readiness_blocked = True
                        unver_syms = sorted(
                            df.loc[unver_mask, "symbol"].astype(str).unique().tolist()
                        )
                        ds_issues.append(
                            ValidationIssue(
                                dataset=ds,
                                check="unverified_total_return_observations",
                                severity=ValidationSeverity.WARNING,
                                message=(
                                    "total_return_prices contains observation(s) flagged "
                                    "UNVERIFIED_CORPORATE_ACTIONS due to incomplete coverage"
                                ),
                                affected_rows=int(unver_mask.sum()),
                                sample_keys=tuple(unver_syms[:10]),
                            )
                        )

                if "is_adjustment_valid" in df.columns:
                    valid_count = int(df["is_adjustment_valid"].astype(bool).sum())
                    if valid_count == 0:
                        tr_readiness_blocked = True
                        ds_issues.append(
                            ValidationIssue(
                                dataset=ds,
                                check="no_valid_total_return_observations",
                                severity=ValidationSeverity.WARNING,
                                message=(
                                    "total_return_prices contains 0 valid TRI observations; "
                                    "total_return_ready is False"
                                ),
                                affected_rows=len(df),
                            )
                        )

                if tr_readiness_blocked:
                    err_cnt = sum(1 for i in ds_issues if i.severity == ValidationSeverity.ERROR)
                    warn_cnt = sum(1 for i in ds_issues if i.severity == ValidationSeverity.WARNING)
                    st_new, _ = _aggregate_status(
                        error_count=err_cnt,
                        warning_count=warn_cnt,
                        row_count=ds_cov.row_count,
                    )
                    ds_cov = DatasetCoverageSummary(
                        dataset=ds_cov.dataset,
                        version=ds_cov.version,
                        source=ds_cov.source,
                        source_version=ds_cov.source_version,
                        fetched_at=ds_cov.fetched_at,
                        row_count=ds_cov.row_count,
                        symbol_count=ds_cov.symbol_count,
                        min_date=ds_cov.min_date,
                        max_date=ds_cov.max_date,
                        missing_trading_days=ds_cov.missing_trading_days,
                        raw_row_count=ds_cov.raw_row_count,
                        eligible_row_count=ds_cov.eligible_row_count,
                        excluded_row_count=ds_cov.excluded_row_count,
                        quarantined_row_count=ds_cov.quarantined_row_count,
                        error_count=err_cnt,
                        warning_count=warn_cnt,
                        status=st_new,
                        research_ready=False,
                    )

            all_issues.extend(ds_issues)
            coverages.append(ds_cov)

        source_gaps: list[str] = []
        for assessment in evaluate_data_sources():
            if not sources_seen or assessment.source in sources_seen:
                for gap in assessment.known_gaps:
                    source_gaps.append(f"[{assessment.source}] {gap}")

        err_total = sum(1 for i in all_issues if i.severity == ValidationSeverity.ERROR)
        warn_total = sum(1 for i in all_issues if i.severity == ValidationSeverity.WARNING)
        if missing_any or err_total > 0:
            overall_status, overall_ready = ValidationStatus.FAIL, False
        elif not coverages or any(c.status == ValidationStatus.NOT_VERIFIED for c in coverages):
            overall_status, overall_ready = ValidationStatus.NOT_VERIFIED, False
        elif warn_total > 0:
            overall_status, overall_ready = ValidationStatus.WARN, True
        else:
            overall_status, overall_ready = ValidationStatus.PASS, True

        cov_by_ds = {c.dataset: c for c in coverages}
        raw_price_ready = bool(
            (dp_c := cov_by_ds.get(DatasetName.DAILY_PRICES.value)) is not None
            and dp_c.research_ready
        )
        tr_c = cov_by_ds.get(DatasetName.TOTAL_RETURN_PRICES.value)
        has_tr_unverified_rows = any(
            i.dataset == DatasetName.TOTAL_RETURN_PRICES.value
            and i.check == "unverified_corporate_actions_coverage"
            for i in all_issues
        )
        total_return_ready = bool(
            raw_price_ready
            and tr_c is not None
            and tr_c.research_ready
            and not has_tr_unverified_rows
        )
        adjusted_price_ready = total_return_ready
        val_c = cov_by_ds.get(DatasetName.VALUATIONS.value)
        valuation_ready = bool(val_c is not None and val_c.research_ready)

        return ValidationReport(
            passed=err_total == 0,
            issues=tuple(all_issues),
            coverage=tuple(coverages),
            source_gaps=tuple(source_gaps),
            validated_at=datetime.now(tz=TAIPEI_TZ),
            status=overall_status,
            research_ready=overall_ready,
            raw_price_ready=raw_price_ready,
            adjusted_price_ready=adjusted_price_ready,
            total_return_ready=total_return_ready,
            valuation_ready=valuation_ready,
        )
