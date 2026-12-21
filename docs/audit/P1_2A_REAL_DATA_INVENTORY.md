# Phase 1.2A Real Market Data Inventory (`./data`)

- **Ingestion Timestamp**: `2026-12-21T16:23:18+08:00`
- **Target Period**: `2024-01-01` through `2024-12-31` (leap year: 366 calendar days, **242 official TWSE trading days**)
- **Local Storage Path**: `./data` (gitignored; NOT committed to repository)

---

## 1. Stored Dataset Inventory (`uv run twquant inventory`)

| Dataset | Provider | Symbols | Rows | Date Range | Last Update (`Asia/Taipei`) | Storage Size (Raw + Processed) | Validation Status |
|---|---|---:|---:|---|---|---:|---|
| `daily_prices` | `finmind` | 7 | 1,604 | `2024-01-02..2024-12-31` | `2026-12-21T16:23:18+08:00` | 133.9 KB | **FAIL** *(18 pre-IPO Emerging Market OHLC anomalies on `1563`; 0 post-IPO listed errors)* |
| `security_master` | `twse_tpex_official` | 7 | 7 | N/A (`listing_date` / `delisting_date`) | `2026-12-21T16:23:16+08:00` | 14.9 KB | **WARN** *(2 delisted symbols `1701`, `2888` lack IPO `listing_date` in official delisted table)* |
| `trading_calendar` | `twse` (`FMTQIK`) | 0 | 366 | `2024-01-01..2024-12-31` | `2026-12-21T16:23:10+08:00` | 11.3 KB | **PASS** |
| **Total** | — | **7** | **1,977** | `2024-01-01..2024-12-31` | — | **160.1 KB** | — |

---

## 2. Representative Symbols Breakdown

| Symbol | Name | Market | Security Type | Official Listing Date | Official Delisting Date | 2024 Price Rows | Observed Date Span | Halted / No-Trade Rows | Role in Verification |
|---|---|---|---|---|---|---:|---|---:|---|
| `2330` | 台積電 | TWSE | `common_stock` | `1994-09-05` | `None` | 242 | `2024-01-02..2024-12-31` | 0 | Large-cap TWSE benchmark stock |
| `2317` | 鴻海 | TWSE | `common_stock` | `1991-06-18` | `None` | 242 | `2024-01-02..2024-12-31` | 0 | Large-cap TWSE stock |
| `0050` | 元大台灣50 | TWSE | `etf` | `2003-06-30` | `None` | 242 | `2024-01-02..2024-12-31` | 0 | Leading-zero ETF classification |
| `6488` | 環球晶 | TPEX | `common_stock` | `2015-09-25` | `None` | 242 | `2024-01-02..2024-12-31` | 0 | Verified TPEx OTC stock |
| `1563` | 巧新 | TWSE | `common_stock` | **`2024-05-13`** | `None` | 242 *(83 pre-IPO + 159 listed)* | `2024-01-02..2024-12-31` | 0 | 2024 TWSE IPO (exposes FinMind pre-IPO Emerging bars) |
| `2888` | 新光金 | TWSE | `common_stock` | `None` *(delisted 2025)* | `2025-07-24` | 242 | `2024-01-02..2024-12-31` | **1** (`2024-08-22`) | 2024 trading suspension (merger halt `2024-08-22`) + future delisting masking |
| `1701` | 中化 | TWSE | `common_stock` | `None` *(delisted 2024)* | **`2024-09-02`** | 152 | `2024-01-02..2024-08-20` | 0 *(8 missing conversion-halt days `08-21..08-30`)* | 2024 TWSE delisting & pre-delisting trading stop |

---

## 3. Operational Performance Measurements

| Operation | Command / Benchmark | Measured Result |
|---|---|---|
| Initial real 2024 download (calendar + security master + 7 symbols) | `uv run twquant download --symbols ... --start 2024-01-01 --end 2024-12-31 --throttle 0.5` | **11.54 s** wall time (`1,604` price rows, `366` calendar rows, `7` security master rows) |
| Idempotent incremental update (`overlap_days=2`) | `uv run twquant update --throttle 0.3` | **2.67 s** wall time (`14` overlap rows fetched, `processed_written=False`, stayed at `v0001`) |
| Offline PIT query latency (`lookback_days=20`, 20 sampled dates) | `PointInTimeDataLoader.view(as_of, lookback_days=20)` | **mean 47.13 ms**, **p50 46.02 ms**, **max 59.50 ms** |
| Total local storage footprint | `raw/` + `processed/` Parquet & manifests | **160.1 KB** |

---

## 4. Remaining Limitations (Deferred to Phase 1.2B)

- Only the 7 representative 2024 symbols are downloaded (full-market 2015–present backfill is intentionally excluded from P1.2A).
- `total_return_prices` (including `0050` total return), `valuations`, `corporate_actions`, `fundamentals` (monthly revenue + quarterly balance sheet/income statements), and `limit_up`/`limit_down` are NOT yet downloaded (`ISSUE-006` remains open for Phase 1.2B).
- Official historical `listing_date` for already-delisted TWSE companies (`1701`, `2888`) is omitted by `suspendListingCsvAndHtml` and honestly kept as `None`.
