# TWQuant Data Pipeline Architecture (Phase 1.2A)

## 1. End-to-End Pipeline Flow

```mermaid
flowchart LR
    P["DataProvider\n(FinMind / TWSE / TPEx)"] --> RAW["StorageTier.RAW\nVerbatim Parquet Snapshot\n(No dedup / No coercion)"]
    RAW --> NORM["DataSyncPipeline._prepare_processed\n(Canonical Schema + Asia/Taipei PIT)"]
    NORM --> PROC["StorageTier.PROCESSED\nDeduplicated Parquet + _watermarks.json"]
    PROC --> VAL["DataValidator\n(OHLC, Units, Finite, PIT, Boundaries, Gaps)"]
    PROC --> LOADER["PointInTimeDataLoader\n(Offline DuckDB SQL on Parquet)"]
    LOADER --> VIEW["MarketDataView / MarketSnapshot\n(O(1) CoW Isolation, available_at <= as_of)"]
```

---

## 2. Raw vs Processed Storage Contracts

- **RAW Tier (`<data_path>/raw/<dataset>/`)**:
  - Persisted via `ParquetDuckDBStorage.write_raw_snapshot()`.
  - Preserves original provider rows **verbatim** without `drop_duplicates()` or forced schema normalization, retaining provider anomalies/duplicates for forensic auditing (`ISSUE-014`).
  - Idempotent on identical raw payload SHA-256 (`preserve_row_order=True`): re-downloading identical raw payloads does not create redundant raw Parquet files.
  - Every `_manifest.json` entry records: `provider`, `dataset`, sanitized `request_params` (all `token`/`secret`/`api_key` keys stripped), `fetched_at` (`Asia/Taipei`), `source_version`, `content_sha256`, `row_count`, `date_min`, `date_max`, `symbol_count`, and `ingestion_status` (`success` / `empty`).
- **PROCESSED Tier (`<data_path>/processed/<dataset>/`)**:
  - Persisted atomically via `ParquetDuckDBStorage.upsert_incremental()` (temp file + `os.replace`).
  - Enforces canonical dtypes (`Asia/Taipei` tz-aware timestamps, string symbols preserving leading zeros, integer share volumes, float TWD prices/turnover) and primary-key deduplication.
  - Skips creating new versions when merged content SHA-256 is unchanged (`written=False`).

---

## 3. Incremental Update & Watermark Mechanics

- Per-symbol and dataset-level watermarks are stored atomically in `<data_path>/processed/<dataset>/_watermarks.json`.
- `DataSyncPipeline.update_dataset()` computes each symbol's incremental fetch window as `max(default_start_date, last_synced_date - overlap_days)` through `end_date`, avoiding full-history re-downloads while capturing recent corrections.
- **Failure Safety**:
  - Watermarks advance **only after** `PROCESSED` Parquet persistence succeeds.
  - `sync_dataset(..., batch_size=N)` checkpoints each completed symbol batch independently so mid-download failures retain earlier batches without advancing failed symbols' watermarks.
  - `UrllibHttpClient` applies bounded exponential backoff retry on HTTP `429`/`5xx` and transient network errors while redacting secrets from error URLs.
  - Genuine empty API responses (`ingestion_status="empty"`) are distinguished from network/API/parsing failures (`DataProviderError`).

---

## 4. Trading Status & Missing Data Classification

| Condition | Representation in `daily_prices` | Validator Behavior |
|---|---|---|
| Normal trading day (`volume > 0`) | `is_halted=False`, `trading_status="TRADING"` | Strict OHLC, finite, and VWAP unit checks |
| Zero volume with positive reference close | `is_halted=True`, `trading_status="ZERO_VOLUME"` | Must have `volume == 0` and `turnover == 0` |
| Zero volume with no intraday prints (e.g. TWSE `'--'` / FinMind `0.0` on halt day `2888` `2024-08-22`) | `open/high/low/close=NaN`, `volume=0`, `is_halted=True`, `trading_status="UNKNOWN"` (until verified against exchange halt notice) | Raw OHLC is NEVER forward-filled or coerced to `0.0` |
| Missing provider row on an active market trading day (e.g. `1701` conversion halt `2024-08-21..30`) | No fabricated row inserted | Flagged as `missing_symbol_trading_days` warning; NEVER silently labeled `SUSPENDED` |
| Market holiday / typhoon closure | Excluded by official `TWSE FMTQIK` trading calendar | Not flagged as missing stock data; records on non-trading days fail `non_trading_day_records` error |

---

## 5. CLI Operations

```bash
# Download official calendar, security master, and representative 2024 real data
uv run twquant download --symbols 2330,0050 --start 2024-01-01 --end 2024-12-31

# Incremental watermark-based update
uv run twquant update

# Inspect local dataset inventory, sizes, and validation status
uv run twquant inventory

# Run full offline validation
uv run twquant validate-data --start 2024-01-01 --end 2024-12-31

# Point-in-time inspection strictly via PointInTimeDataLoader -> MarketDataView
uv run twquant inspect --symbol 2330 --as-of 2024-06-28T18:00:00+08:00 --lookback 20
```
