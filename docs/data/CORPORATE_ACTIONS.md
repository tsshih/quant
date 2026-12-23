# TWQuant Corporate Actions Data Contract & Semantics (Phase 1.2B)

- **Module**: `src/twquant/data/corporate_actions.py` (pure normalization, deduplication, revision resolution, and event ordering; zero I/O)
- **Canonical Dataset**: `DatasetName.CORPORATE_ACTIONS` (`./data/{raw,processed}/corporate_actions/`)

---

## 1. Supported & Ingested Event Types

| Event Type (`CorporateActionEventType`) | Ingested & Stored | Adjustment Calculation Supported | Required Terms & Conditions |
|---|---|---|---|
| `CASH_DIVIDEND` | Yes | **Yes** | `cash_per_old_share >= 0`, `shares_after_per_old_share = 1.0`, `VERIFIED` |
| `STOCK_DIVIDEND` | Yes | **Yes** | `shares_after_per_old_share > 0` (verified unit conversion), `VERIFIED` |
| `STOCK_SPLIT` | Yes | **Yes** | Explicit or tick-verified integer multiplier (`>= 2`) via `INFERRED_FROM_REFERENCE_PRICE` / `VERIFIED` |
| `REVERSE_SPLIT` | Yes | **Yes** | Explicit or tick-verified integer divisor (`1 / k`, `k >= 2`) |
| `CAPITAL_REDUCTION` | Yes | **Conditional** | **Supported ONLY** when explicit `cash_per_old_share` & `shares_after_per_old_share` are provided and `VERIFIED`. Historical API records lacking terms (TWSE `TWTAUU` / FinMind `TaiwanStockCapitalReductionReferencePrice`) are stored with `NaN` terms and `UNSUPPORTED_MISSING_TERMS` — never fabricated from rounded reference prices. |
| `RIGHTS_ISSUE` | Yes | **No (`UNSUPPORTED_EVENT_TYPE`)** | Preserved verbatim; derived series explicitly flagged `UNSUPPORTED_CORPORATE_ACTION` |
| `MERGER` | Yes | **No (`UNSUPPORTED_EVENT_TYPE`)** | Preserved verbatim; derived series explicitly flagged `UNSUPPORTED_CORPORATE_ACTION` |
| `OTHER` | Yes | **No (`UNSUPPORTED_EVENT_TYPE`)** | Preserved verbatim; derived series explicitly flagged `UNSUPPORTED_CORPORATE_ACTION` |

---

## 2. Canonical Field Schema, Units & Nullability

| Field | Type | Unit / Convention | Nullable | Description |
|---|---|---|---|---|
| `event_id` | `str` | `ca_<16hex>` | No | Deterministic SHA-256 hash of `(symbol, event_type, ex_date)` so duplicate feeds collapse cleanly |
| `symbol` | `str` | Taiwan code (preserves leading zeros, e.g. `"0050"`) | No | Security identifier |
| `event_type` | `str` | `CorporateActionEventType` | No | Normalized canonical event category |
| `announcement_at` | `datetime (Asia/Taipei)` | Exact exchange/MOPS timestamp | **Yes (`NaT`)** | Official announcement timestamp when published; NEVER fabricated |
| `available_at` | `datetime (Asia/Taipei)` | PIT availability cutoff | No (in `PROCESSED`) | Exact `announcement_at` if timestamped; next trading day `09:00+08:00` if date-only; conservative `ex_date 09:00+08:00` fallback when `announcement_at` is unavailable (documented in `notes`) |
| `effective_date` | `date` | Calendar date | No | Date the event takes effect in exchange trading |
| `ex_date` | `date` | Calendar date | No | Ex-dividend / ex-rights / resumption date |
| `payment_date` | `date` | Calendar date | **Yes** | Cash payment settlement date (kept strictly for future P4 portfolio accounting, NOT used to delay gross ex-date TRI) |
| `cash_per_old_share` | `float` | **TWD per pre-event (old) share** | Yes (unsupported only) | Cash distribution or capital-reduction refund per 1 old share |
| `shares_after_per_old_share` | `float` | **Post-event shares per 1 old share** | Yes (unsupported only) | Share multiplier (`1.0` = unchanged, `4.0` = 1-for-4 split, `0.1` = 10-for-1 reverse split, `1.020033` = stock dividend) |
| `source` | `str` | Provider name (`twse`, `tpex`, `finmind`) | No | Data provenance |
| `source_event_id` | `str` | Provider-local identifier | Yes | Traceability back to raw payload |
| `revision` | `int` | Non-negative integer (`0, 1, ...`) | No | Revision sequence; stored under primary key `(event_id, revision, source)` |
| `validation_status` | `str` | `CorporateActionValidationStatus` | No | `VERIFIED`, `INFERRED_FROM_REFERENCE_PRICE`, `UNSUPPORTED_MISSING_TERMS`, `UNSUPPORTED_EVENT_TYPE`, `INVALID` |

---

## 3. Provider-Specific Unit Conversions & Date Semantics (Verified Live, Phase 1.2B.2)

1. **FinMind `TaiwanStockDividend` (`StockEarningsDistribution` + `StockStatutorySurplus`)**:
   - **NOT a share ratio!** Reported in **TWD par value per share**.
   - **No Hardcoded 10 TWD Par Assumption & Historical Provenance Guard (`AUDIT-1.2B-009`, `AUDIT-1.2B-FINAL-001`)**: `FinMindProvider._parse_dividends()` NEVER assumes a hardcoded `10.0` TWD par value. `security_master` tracks `par_value_provenance` (`CURRENT_SNAPSHOT`, `HISTORICAL_VERIFIED`, `UNKNOWN`), with TWSE `t187ap03_L` / TPEx `mopsfin_t187ap03_O` active snapshots explicitly tagged `CURRENT_SNAPSHOT`. Conversion (`1.0 + raw_stock_twd / par_value_twd`) via `convert_stock_dividend_twd_to_share_ratio()` is executed **only** when authoritative historical par value applies: single-row `CURRENT_SNAPSHOT` non-10 TWD par values (e.g., `4763` post-change `1.0` TWD backdated to `listing_date`) NEVER silently verify earlier historical stock dividends without `HISTORICAL_VERIFIED` provenance or a multi-row historical par schedule. Furthermore, even explicit `FinMindProvider(par_values=...)` conversions are checked by `DataSyncPipeline._resolve_stock_dividend_par_values()` and demoted to `UNSUPPORTED_MISSING_TERMS` (`NaN`) whenever a known subsequent `面額變更` split lacks a historical par schedule.
   - **Distinct Cash & Stock Ex-Dates (`AUDIT-1.2B-009`)**: `CashExDividendTradingDate` and `StockExDividendTradingDate` are strictly separated. Missing `StockExDividendTradingDate` NEVER falls back to `CashExDividendTradingDate`; incomplete/pending ex-dates are preserved explicitly as `UNSUPPORTED_MISSING_TERMS` (`NaN`), never `VERIFIED`.
   - Verified live on **`2884` (玉山金) `2024-07-25`** (`par_value_twd = 10.0` from TWSE `t187ap03_L`): `StockEarningsDistribution = 0.20033197` → `shares_after_per_old_share = 1.020033197`, matching official TWSE `TWT49U` reference price `28.03` and `權值+息值 = 1.761697` to 6 decimal places. Variable par values verified live: `6531` (`5.0` TWD), `4763` (`1.0` TWD).
2. **TPEx Official `exDailyQ_result.php` (`每仟股無償配股`)**:
   - Reported directly as bonus shares per 1,000 old shares (par-value independent).
   - Conversion: `shares_after_per_old_share = 1.0 + bonus_per_1000 / 1000.0`.
3. **FinMind `TaiwanStockSplitPrice` (`分割` / `面額變更` / `反分割`)**:
   - Publishes `before_price` and `after_price` without an explicit ratio field.
   - `infer_split_ratio_from_reference_prices()` accepts an integer forward split `k >= 2` or reverse split `1 / k` ONLY when `|before_price / k - after_price| <= 0.05` TWD (exchange tick rounding) AND relative error `<= 0.002`; tagged `INFERRED_FROM_REFERENCE_PRICE`. Ambiguous price changes are tagged `UNSUPPORTED_MISSING_TERMS`.
4. **FinMind `TaiwanStockCapitalReductionReferencePrice` & `symbols=None` Capability Tracking**:
   - Verified live that FinMind returns `HTTP 400 Bad Request` when `data_id` is omitted (`symbols=None`). `FinMindProvider._fetch_all_corporate_actions()` attempts the all-market call rather than silently skipping it; on capability rejection it logs a warning and removes `"CAPITAL_REDUCTION"` from `last_fetch_capabilities` so `DataCoverage` records `PARTIAL` (`missing_capabilities=("CAPITAL_REDUCTION",)`), distinct from a successful 0-row empty response (`COMPLETE`).
5. **Preserved `INVALID` Records & 7-State Valuation Semantics (`AUDIT-1.2B-010`)**:
   - `CorporateAction` and `PointInTimeDataLoader` safely represent preserved `INVALID` records (e.g., negative cash or non-positive ratio) without crashing PIT queries, while `adjustments.py` flags `INVALID_EVENT` (`NaN`).
   - `classify_valuation_metric()` enforces 7 explicit statuses (`VALID`, `ZERO`, `NEGATIVE`, `MISSING`, `INVALID_DENOMINATOR`, `NOT_APPLICABLE`, `UNKNOWN`), normalizing `pe == 0.0` / `pb == 0.0` to `(NaN, INVALID_DENOMINATOR)` across **all** providers, preserving `dividend_yield == 0.0` as `(0.0, ZERO)` and negative PE/PB as `NEGATIVE`, and retaining original `raw_pe`, `raw_pb`, `raw_dividend_yield` strings.

---

## 4. Deduplication, Revisions & Same-Day Event Ordering

- **Multi-Provider Deduplication & Deterministic Tie-Breaking (`AUDIT-1.2B-FINAL-007`)**: `deduplicate_corporate_actions(df, as_of=as_of)` filters to `available_at <= as_of` (unconditionally excluding `NaT`), groups by canonical `event_id`, keeps the latest `revision` available at `as_of`, and sorts under a total deterministic order `["event_id", "revision", "_source_rank", "_avail_sort", "_source_name", "_source_event_id_sort"]` (`twse`/`tpex` > `mops`/`issuer_official` > `finmind`, then deterministic lexicographical `source` and `source_event_id` tie-breakers) guaranteeing 100% permutation invariance. When equally ranked sources at the same revision conflict materially on cash or share terms, a `WARNING` diagnostic is logged. Duplicate events from multiple providers are **never double-counted**.
- **Same-Day Combined Events**: Separate rows are emitted for distinct event types (e.g. `CASH_DIVIDEND` + `STOCK_DIVIDEND` on `2884` `2024-07-25`). Canonical ordering priority is `STOCK_SPLIT -> REVERSE_SPLIT -> CAPITAL_REDUCTION -> STOCK_DIVIDEND -> CASH_DIVIDEND -> RIGHTS_ISSUE -> MERGER -> OTHER`.
- **Point-in-Time Guarantees**:
  - Events are invisible before `available_at`.
  - Announced future events (`available_at <= as_of`, `ex_date > as_of.date()`) are visible in `MarketDataView.corporate_actions` as information but do NOT affect realized returns before their effective trading day.
  - Historical revisions are preserved under `(event_id, revision, source)` in `PROCESSED` Parquet so an earlier `as_of` never sees a later revision.
  - **Known Limitation**: FinMind `TaiwanStockDividend` does not expose a full historical revision log (only current filing values); revision PIT isolation is fully enforced in storage/loader for any multi-revision feed.
