"""Versioned Parquet storage with DuckDB SQL querying and idempotent incremental upserts."""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any

import duckdb
import pandas as pd
import pyarrow.parquet as pq

from twquant.data.coverage import CoverageRecord
from twquant.data.schemas import (
    DatasetSchema,
    StorageTier,
    get_dataset_schema,
    normalize_dataframe_types,
    resolve_primary_keys,
    sanitize_metadata_params,
)
from twquant.domain import TAIPEI_TZ

_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_MANIFEST_FILENAME = "_manifest.json"
_COVERAGE_FILENAME = "_coverage.json"
_WATERMARKS_FILENAME = "_watermarks.json"


@dataclass(frozen=True)
class VersionRecord:
    """Immutable manifest entry describing one stored Parquet version."""

    version: str
    file: str
    content_sha256: str
    row_count: int
    created_at: str
    metadata: Mapping[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "file": self.file,
            "content_sha256": self.content_sha256,
            "row_count": self.row_count,
            "created_at": self.created_at,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> VersionRecord:
        return cls(
            version=str(raw["version"]),
            file=str(raw["file"]),
            content_sha256=str(raw["content_sha256"]),
            row_count=int(raw["row_count"]),
            created_at=str(raw["created_at"]),
            metadata=MappingProxyType(dict(raw.get("metadata", {}))),
        )


@dataclass(frozen=True)
class UpsertOutcome:
    """Result of an idempotent incremental write into storage."""

    dataset: str
    tier: StorageTier
    version: str
    written: bool
    row_count: int
    content_sha256: str


def _validate_identifier(value: str, label: str) -> str:
    if not isinstance(value, str) or not _SAFE_NAME_RE.match(value):
        raise ValueError(f"Invalid {label}: {value!r} (only [A-Za-z0-9_.-] permitted)")
    return value


def _sort_deterministic(df: pd.DataFrame, primary_keys: Sequence[str]) -> pd.DataFrame:
    if df.empty:
        return df.copy()
    sort_cols = [col for col in primary_keys if col in df.columns]
    if not sort_cols:
        sort_cols = sorted(df.columns.tolist())
    return df.sort_values(by=sort_cols, kind="mergesort", na_position="last").reset_index(drop=True)


def compute_dataframe_sha256(
    df: pd.DataFrame,
    primary_keys: Sequence[str] = (),
    *,
    preserve_row_order: bool = False,
) -> str:
    """Compute a deterministic SHA-256 content hash for a DataFrame."""
    ordered_cols = sorted(df.columns.tolist())
    canonical = (
        df[ordered_cols].reset_index(drop=True)
        if preserve_row_order
        else _sort_deterministic(df[ordered_cols], primary_keys)
    )
    csv_payload = canonical.to_csv(index=False, date_format="%Y-%m-%dT%H:%M:%S.%f%z")
    hasher = hashlib.sha256()
    hasher.update(",".join(ordered_cols).encode("utf-8"))
    hasher.update(b"\n")
    hasher.update(csv_payload.encode("utf-8"))
    return hasher.hexdigest()


class ParquetDuckDBStorage:
    """Offline Parquet persistence layer with raw/processed/cache tiers and DuckDB queries.

    Implements the ``twquant.interfaces.DataStorage`` Protocol.
    """

    def __init__(
        self,
        base_path: str | Path,
        *,
        default_tier: StorageTier = StorageTier.PROCESSED,
    ) -> None:
        self._base_path = Path(base_path)
        self._default_tier = StorageTier(default_tier)
        for tier in StorageTier:
            (self._base_path / tier.value).mkdir(parents=True, exist_ok=True)

    @property
    def base_path(self) -> Path:
        return self._base_path

    def _dataset_dir(self, dataset: str, tier: StorageTier) -> Path:
        safe_ds = _validate_identifier(dataset, "dataset")
        return self._base_path / tier.value / safe_ds

    def _manifest_path(self, dataset: str, tier: StorageTier) -> Path:
        return self._dataset_dir(dataset, tier) / _MANIFEST_FILENAME

    def _load_manifest(self, dataset: str, tier: StorageTier) -> list[VersionRecord]:
        manifest_file = self._manifest_path(dataset, tier)
        if not manifest_file.is_file():
            return []
        payload = json.loads(manifest_file.read_text(encoding="utf-8"))
        return [VersionRecord.from_dict(item) for item in payload.get("versions", [])]

    def _save_manifest(
        self,
        dataset: str,
        tier: StorageTier,
        records: Sequence[VersionRecord],
    ) -> None:
        ds_dir = self._dataset_dir(dataset, tier)
        ds_dir.mkdir(parents=True, exist_ok=True)
        manifest_file = ds_dir / _MANIFEST_FILENAME
        tmp_file = ds_dir / f"{_MANIFEST_FILENAME}.tmp"
        payload = {
            "dataset": dataset,
            "tier": tier.value,
            "versions": [rec.to_dict() for rec in records],
        }
        tmp_file.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(tmp_file, manifest_file)

    def _next_version_id(self, records: Sequence[VersionRecord]) -> str:
        existing = {rec.version for rec in records}
        idx = len(records) + 1
        while f"v{idx:04d}" in existing:
            idx += 1
        return f"v{idx:04d}"

    def resolve_parquet_path(
        self,
        dataset: str,
        *,
        version: str | None = None,
        tier: StorageTier | str | None = None,
    ) -> Path:
        """Return the Parquet file path for a stored dataset version."""
        resolved_tier = StorageTier(tier) if tier is not None else self._default_tier
        records = self._load_manifest(dataset, resolved_tier)
        if not records:
            raise FileNotFoundError(
                f"Dataset {dataset!r} has no stored versions in tier {resolved_tier.value!r}"
            )
        if version is None:
            selected = records[-1]
        else:
            matches = [rec for rec in records if rec.version == version]
            if not matches:
                raise FileNotFoundError(
                    f"Version {version!r} not found for dataset {dataset!r} "
                    f"in tier {resolved_tier.value!r}"
                )
            selected = matches[0]
        return self._dataset_dir(dataset, resolved_tier) / selected.file

    def get_version_record(
        self,
        dataset: str,
        *,
        version: str | None = None,
        tier: StorageTier | str | None = None,
    ) -> VersionRecord:
        """Return the manifest VersionRecord for the latest or requested version."""
        resolved_tier = StorageTier(tier) if tier is not None else self._default_tier
        records = self._load_manifest(dataset, resolved_tier)
        if not records:
            raise FileNotFoundError(
                f"Dataset {dataset!r} has no stored versions in tier {resolved_tier.value!r}"
            )
        if version is None:
            return records[-1]
        for rec in records:
            if rec.version == version:
                return rec
        raise FileNotFoundError(
            f"Version {version!r} not found for dataset {dataset!r} in tier {resolved_tier.value!r}"
        )

    def list_versions(
        self,
        dataset: str,
        *,
        tier: StorageTier | str | None = None,
    ) -> tuple[str, ...]:
        """Return stored version IDs in chronological creation order."""
        resolved_tier = StorageTier(tier) if tier is not None else self._default_tier
        return tuple(rec.version for rec in self._load_manifest(dataset, resolved_tier))

    def list_datasets(self, *, tier: StorageTier | str | None = None) -> tuple[str, ...]:
        """Return sorted dataset names that currently have stored manifests in ``tier``."""
        resolved_tier = StorageTier(tier) if tier is not None else self._default_tier
        tier_dir = self._base_path / resolved_tier.value
        if not tier_dir.is_dir():
            return ()
        names = [
            child.name
            for child in sorted(tier_dir.iterdir())
            if child.is_dir() and (child / _MANIFEST_FILENAME).is_file()
        ]
        return tuple(names)

    def get_columns(
        self,
        dataset: str,
        *,
        version: str | None = None,
        tier: StorageTier | str | None = None,
    ) -> tuple[str, ...]:
        """Return stored Parquet column names without loading table rows."""
        parquet_path = self.resolve_parquet_path(dataset, version=version, tier=tier)
        return tuple(pq.read_schema(parquet_path).names)

    def dataset_storage_bytes(
        self,
        dataset: str,
        *,
        tier: StorageTier | str | None = None,
    ) -> int:
        """Return total on-disk bytes for a dataset in the given tier (or across all tiers)."""
        tiers = (StorageTier(tier),) if tier is not None else tuple(StorageTier)
        total = 0
        for t in tiers:
            ds_dir = self._dataset_dir(dataset, t)
            if ds_dir.is_dir():
                for child in ds_dir.rglob("*"):
                    if child.is_file():
                        total += child.stat().st_size
        return total

    def read_watermarks(
        self,
        dataset: str,
        *,
        tier: StorageTier | str | None = None,
    ) -> dict[str, dict[str, Any]]:
        """Read per-symbol ingestion watermarks for ``dataset``."""
        resolved_tier = StorageTier(tier) if tier is not None else self._default_tier
        wm_path = self._dataset_dir(dataset, resolved_tier) / _WATERMARKS_FILENAME
        if not wm_path.is_file():
            return {}
        payload = json.loads(wm_path.read_text(encoding="utf-8"))
        raw_wm = payload.get("watermarks", {})
        return {str(k): dict(v) for k, v in raw_wm.items()} if isinstance(raw_wm, dict) else {}

    def write_watermarks(
        self,
        dataset: str,
        watermarks: Mapping[str, Mapping[str, Any]],
        *,
        tier: StorageTier | str | None = None,
    ) -> None:
        """Atomically persist per-symbol ingestion watermarks (stripped of secrets)."""
        resolved_tier = StorageTier(tier) if tier is not None else self._default_tier
        ds_dir = self._dataset_dir(dataset, resolved_tier)
        ds_dir.mkdir(parents=True, exist_ok=True)
        wm_path = ds_dir / _WATERMARKS_FILENAME
        tmp_path = ds_dir / f"{_WATERMARKS_FILENAME}.tmp"
        sanitized = {str(k): sanitize_metadata_params(v) for k, v in sorted(watermarks.items())}
        payload = {
            "dataset": dataset,
            "tier": resolved_tier.value,
            "updated_at": datetime.now(tz=TAIPEI_TZ).isoformat(timespec="seconds"),
            "watermarks": sanitized,
        }
        tmp_path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(tmp_path, wm_path)

    def write_raw_snapshot(
        self,
        dataset: str,
        data: pd.DataFrame,
        *,
        metadata: Mapping[str, Any] | None = None,
    ) -> UpsertOutcome:
        """Preserve original raw provider rows verbatim (no normalization, no deduplication).

        Idempotent on identical raw payload content: skips creating a new Parquet file
        when the raw snapshot SHA-256 matches the latest stored raw version.
        """
        if not isinstance(data, pd.DataFrame):
            raise TypeError(f"data must be a pandas.DataFrame, got {type(data).__name__}")

        raw_df = data.copy().reset_index(drop=True)
        content_hash = compute_dataframe_sha256(raw_df, preserve_row_order=True)
        records = self._load_manifest(dataset, StorageTier.RAW)

        if records and records[-1].content_sha256 == content_hash:
            latest = records[-1]
            return UpsertOutcome(
                dataset=dataset,
                tier=StorageTier.RAW,
                version=latest.version,
                written=False,
                row_count=latest.row_count,
                content_sha256=latest.content_sha256,
            )

        version_id = self._next_version_id(records)
        ds_dir = self._dataset_dir(dataset, StorageTier.RAW)
        ds_dir.mkdir(parents=True, exist_ok=True)
        filename = f"{version_id}.parquet"
        target_path = ds_dir / filename
        tmp_path = ds_dir / f".{filename}.tmp"

        raw_df.to_parquet(tmp_path, engine="pyarrow", index=False)
        os.replace(tmp_path, target_path)

        created_at = datetime.now(tz=TAIPEI_TZ).isoformat(timespec="seconds")
        record = VersionRecord(
            version=version_id,
            file=filename,
            content_sha256=content_hash,
            row_count=len(raw_df),
            created_at=created_at,
            metadata=MappingProxyType(sanitize_metadata_params(metadata)),
        )
        records.append(record)
        self._save_manifest(dataset, StorageTier.RAW, records)
        return UpsertOutcome(
            dataset=dataset,
            tier=StorageTier.RAW,
            version=version_id,
            written=True,
            row_count=len(raw_df),
            content_sha256=content_hash,
        )

    def write(
        self,
        dataset: str,
        data: pd.DataFrame,
        *,
        version: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        tier: StorageTier | str | None = None,
        force_new_version: bool = False,
    ) -> str:
        """Write a dataset snapshot to Parquet (idempotent if identical to latest version)."""
        if not isinstance(data, pd.DataFrame):
            raise TypeError(f"data must be a pandas.DataFrame, got {type(data).__name__}")
        resolved_tier = StorageTier(tier) if tier is not None else self._default_tier
        schema = get_dataset_schema(dataset)
        normalized = (
            data.copy()
            if resolved_tier == StorageTier.RAW
            else normalize_dataframe_types(data, schema)
        )
        pkeys = resolve_primary_keys(dataset, normalized.columns)
        sorted_df = _sort_deterministic(normalized, pkeys)
        content_hash = compute_dataframe_sha256(sorted_df, pkeys)

        records = self._load_manifest(dataset, resolved_tier)
        if (
            not force_new_version
            and version is None
            and records
            and records[-1].content_sha256 == content_hash
        ):
            return records[-1].version

        version_id = (
            _validate_identifier(version, "version")
            if version is not None
            else self._next_version_id(records)
        )
        if any(rec.version == version_id for rec in records):
            existing = next(rec for rec in records if rec.version == version_id)
            if existing.content_sha256 == content_hash:
                return existing.version
            raise ValueError(
                f"Version {version_id!r} already exists for {dataset!r} with different content"
            )

        ds_dir = self._dataset_dir(dataset, resolved_tier)
        ds_dir.mkdir(parents=True, exist_ok=True)
        filename = f"{version_id}.parquet"
        target_path = ds_dir / filename
        tmp_path = ds_dir / f".{filename}.tmp"

        sorted_df.to_parquet(tmp_path, engine="pyarrow", index=False)
        os.replace(tmp_path, target_path)

        created_at = datetime.now(tz=TAIPEI_TZ).isoformat(timespec="seconds")
        record = VersionRecord(
            version=version_id,
            file=filename,
            content_sha256=content_hash,
            row_count=len(sorted_df),
            created_at=created_at,
            metadata=MappingProxyType(sanitize_metadata_params(metadata)),
        )
        records.append(record)
        self._save_manifest(dataset, resolved_tier, records)
        return version_id

    def upsert_incremental(
        self,
        dataset: str,
        incoming: pd.DataFrame,
        *,
        primary_keys: Sequence[str] | None = None,
        metadata: Mapping[str, Any] | None = None,
        tier: StorageTier | str | None = None,
    ) -> UpsertOutcome:
        """Merge ``incoming`` into latest version by primary keys; skip write if unchanged."""
        if not isinstance(incoming, pd.DataFrame):
            raise TypeError(f"incoming must be a pandas.DataFrame, got {type(incoming).__name__}")

        resolved_tier = StorageTier(tier) if tier is not None else self._default_tier
        schema = get_dataset_schema(dataset)
        pkeys = (
            tuple(primary_keys)
            if primary_keys is not None
            else resolve_primary_keys(dataset, incoming.columns)
        )

        normalized_in = (
            incoming.copy()
            if resolved_tier == StorageTier.RAW
            else normalize_dataframe_types(incoming, schema)
        )
        records = self._load_manifest(dataset, resolved_tier)

        if records:
            existing = self.read(dataset, version=records[-1].version, tier=resolved_tier)
            if normalized_in.empty:
                merged = existing
            elif existing.empty:
                merged = normalized_in
            else:
                merged = pd.concat([existing, normalized_in], ignore_index=True)
                if pkeys:
                    missing_keys = [k for k in pkeys if k not in merged.columns]
                    if missing_keys:
                        raise ValueError(
                            f"Cannot upsert {dataset!r}: missing primary key column(s) "
                            f"{missing_keys}"
                        )
                    merged = merged.drop_duplicates(subset=list(pkeys), keep="last")
        else:
            merged = (
                normalized_in.drop_duplicates(subset=list(pkeys), keep="last")
                if pkeys and not normalized_in.empty
                else normalized_in
            )

        sorted_merged = _sort_deterministic(merged, pkeys)
        merged = (
            sorted_merged
            if resolved_tier == StorageTier.RAW
            else normalize_dataframe_types(sorted_merged, schema)
        )
        new_hash = compute_dataframe_sha256(merged, pkeys)

        if records and records[-1].content_sha256 == new_hash:
            latest = records[-1]
            return UpsertOutcome(
                dataset=dataset,
                tier=resolved_tier,
                version=latest.version,
                written=False,
                row_count=latest.row_count,
                content_sha256=latest.content_sha256,
            )

        version_id = self.write(
            dataset,
            merged,
            metadata=metadata,
            tier=resolved_tier,
        )
        return UpsertOutcome(
            dataset=dataset,
            tier=resolved_tier,
            version=version_id,
            written=True,
            row_count=len(merged),
            content_sha256=new_hash,
        )

    def read(
        self,
        dataset: str,
        *,
        version: str | None = None,
        tier: StorageTier | str | None = None,
    ) -> pd.DataFrame:
        """Read a dataset snapshot offline from Parquet."""
        resolved_tier = StorageTier(tier) if tier is not None else self._default_tier
        parquet_path = self.resolve_parquet_path(dataset, version=version, tier=resolved_tier)
        df = pd.read_parquet(parquet_path, engine="pyarrow")
        if resolved_tier == StorageTier.RAW:
            return df
        schema = get_dataset_schema(dataset)
        return normalize_dataframe_types(df, schema)

    def query_dataset(
        self,
        dataset: str,
        *,
        where_sql: str | None = None,
        params: Sequence[Any] | None = None,
        columns: Sequence[str] | None = None,
        order_by: str | None = None,
        version: str | None = None,
        tier: StorageTier | str | None = None,
    ) -> pd.DataFrame:
        """Query a stored Parquet dataset offline using an ephemeral DuckDB connection."""
        parquet_path = self.resolve_parquet_path(dataset, version=version, tier=tier)
        if columns:
            col_list = ", ".join(f'"{_validate_identifier(c, "column")}"' for c in columns)
        else:
            col_list = "*"

        sql = f"SELECT {col_list} FROM read_parquet(?)"
        bind_params: list[Any] = [str(parquet_path)]
        if where_sql:
            sql += f" WHERE {where_sql}"
        if order_by:
            sql += f" ORDER BY {order_by}"
        if params:
            bind_params.extend(params)

        with duckdb.connect(":memory:") as conn:
            conn.execute("SET TimeZone = 'Asia/Taipei'")
            result = conn.execute(sql, bind_params).df()

        schema: DatasetSchema | None = get_dataset_schema(dataset)
        return normalize_dataframe_types(result, schema)

    def query_sql(
        self,
        sql: str,
        params: Sequence[Any] | None = None,
    ) -> pd.DataFrame:
        """Execute a custom read-only DuckDB SQL query in an isolated memory session."""
        with duckdb.connect(":memory:") as conn:
            conn.execute("SET TimeZone = 'Asia/Taipei'")
            if params is not None:
                return conn.execute(sql, list(params)).df()
            return conn.execute(sql).df()

    def _coverage_path(self, dataset: str, tier: StorageTier) -> Path:
        return self._dataset_dir(dataset, tier) / _COVERAGE_FILENAME

    def read_coverage(
        self,
        dataset: str,
        *,
        tier: StorageTier | str | None = None,
    ) -> list[CoverageRecord] | None:
        """Read stored coverage records, returning ``None`` if never recorded (legacy)."""
        resolved_tier = StorageTier(tier) if tier is not None else self._default_tier
        path = self._coverage_path(dataset, resolved_tier)
        if not path.is_file():
            return None
        raw = json.loads(path.read_text(encoding="utf-8"))
        entries = raw.get("records", []) if isinstance(raw, Mapping) else raw
        return [CoverageRecord.from_dict(item) for item in entries]

    def append_coverage(
        self,
        dataset: str,
        records: Sequence[CoverageRecord],
        *,
        tier: StorageTier | str | None = None,
    ) -> None:
        """Atomically persist coverage records to ``_coverage.json``."""
        if not records:
            return
        resolved_tier = StorageTier(tier) if tier is not None else self._default_tier
        existing = self.read_coverage(dataset, tier=resolved_tier) or []
        merged = list(existing)
        existing_dicts = {json.dumps(r.to_dict(), sort_keys=True) for r in existing}
        for rec in records:
            key = json.dumps(rec.to_dict(), sort_keys=True)
            if key not in existing_dicts:
                merged.append(rec)
                existing_dicts.add(key)

        ds_dir = self._dataset_dir(dataset, resolved_tier)
        ds_dir.mkdir(parents=True, exist_ok=True)
        path = self._coverage_path(dataset, resolved_tier)
        tmp_path = ds_dir / f".{_COVERAGE_FILENAME}.tmp"
        payload = {
            "dataset": dataset,
            "tier": resolved_tier.value,
            "records": [r.to_dict() for r in merged],
        }
        tmp_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp_path, path)
