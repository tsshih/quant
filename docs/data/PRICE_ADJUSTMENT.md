# TWQuant Price Adjustment & Forward Total Return Index Specification (Phase 1.2B)

- **Module**: `src/twquant/data/adjustments.py` (pure functions; zero storage/provider/CLI I/O)
- **Stored Derived Dataset**: `DatasetName.TOTAL_RETURN_PRICES` (`./data/processed/total_return_prices/`)

---

## 1. Three Separated Price Representations

TWQuant strictly maintains three distinct financial price representations:

1. **Raw Prices (`daily_prices`: `open`, `high`, `low`, `close`)**:
   - Preserved **100% unchanged** in `RAW` and `PROCESSED` tiers.
   - Required for future P4 order execution, lot-size sizing, tick-size rules, and limit-up/limit-down checks.
2. **Forward Split-Adjusted Prices (`adj_open`, `adj_high`, `adj_low`, `adj_close`)**:
   - Adjusts strictly for **share-count changes** (`STOCK_SPLIT`, `REVERSE_SPLIT`, `STOCK_DIVIDEND`, and verified `CAPITAL_REDUCTION` share ratios), excluding cash dividend reinvestment.
   - Uses **forward cumulative share scaling** so future splits never retroactively rewrite historical adjusted prices:
     $$\text{cum\_share\_factor}_t = \text{cum\_share\_factor}_{t-1} \times S_t, \qquad \text{adj\_price}_t = \text{raw\_price}_t \times \text{cum\_share\_factor}_t$$
3. **Forward Gross Total Return Index (`total_return_index` / `tr_close`, default base = `100.0`)**:
   - Captures price appreciation, share-count adjustments, AND gross cash distributions on an **ex-date reinvestment convention**.
   - Used for P2 momentum/return factors, forward return labels (`tr_open`), and P5 `0050` total-return benchmark comparisons.

---

## 2. Exact Financial Formulas (Updated Phase 1.2B.2)

### 2.1 Chronological Event Composition (`compose_chronological_events`, `AUDIT-1.2B-007`)

On trading session $t$ following the symbol's previous valid trading session $t-1$ (with raw close $P_{t-1} > 0$), collect all PIT-eligible corporate actions whose effective ex-date lies in the half-open interval $(d_{t-1}, d_t]$ and group them by distinct chronological date $d_1 < d_2 < \dots < d_m$:

- Start with running share multiplier $S^{(0)} = 1$ (shares currently held per 1 share held at $d_{t-1}$ close) and accumulated cash per prior-close share $C^{(0)} = 0$.
- For each distinct date $d_k$:
  - All events on the **same date $d_k$** share the same pre-event share basis (entering shares = $S^{(k-1)}$):
    $$c_{d_k} = \sum_{i \in d_k} \text{cash\_per\_old\_share}_i, \qquad s_{d_k} = \prod_{i \in d_k} \text{shares\_after\_per\_old\_share}_i$$
  - Cash on $d_k$ is credited per currently held share **before** applying $d_k$'s share conversion (preventing double conversion on same-day combined events while ensuring earlier splits on $d_a < d_b$ properly scale later dividends on $d_b$ across multi-day suspensions):
    $$C^{(k)} = C^{(k-1)} + S^{(k-1)} \cdot c_{d_k}, \qquad S^{(k)} = S^{(k-1)} \cdot s_{d_k}$$
- **Reinvestment Policy During Suspension**: When multiple dividends occur across suspended sessions with no valid market price, intermediate cash accumulates uninvested without fabricating intermediate reinvestment prices and is reinvested gross at the first valid resumption close $P_t$.

Let $S_t = S^{(m)}$ and $C_t = C^{(m)}$:

1. **Single-Period Close-to-Close Gross Return** (old-share wealth conservation):
   $$R^{\text{gross}}_t = \frac{P_t \cdot S_t + C_t}{P_{t-1}}$$
2. **Daily Total Return**:
   $$r_t = R^{\text{gross}}_t - 1$$
3. **Forward Gross Total Return Index** ($\text{TRI}_{t_0} = 100.0$):
   $$\text{TRI}_t = \text{TRI}_{t-1} \times R^{\text{gross}}_t$$

### 2.2 Open-to-Open Holding-Period Returns (`AUDIT-1.2B-004`)

A single `tr_open` series cannot simultaneously represent **post-ex open entry** (buyer entering at ex-date open $O_t$ does **not** receive $C_t$ and pays already post-split $O_t$) and **cum-ex open exit** (holder from $t-1$ close exiting at $O_t$ **does** retain $C_t$ and split shares) whenever $C_t > 0$ and $O_t \ne P_t$. TWQuant therefore provides both:

1. **Separated Open Valuation Series** in `total_return_prices`:
   - **Entry-side open index (`tr_open_entry`, and canonical `tr_open = tr_open_entry`)** — 100% window-independent:
     $$\text{tr\_open\_entry}_t = \text{TRI}_t \cdot \frac{O_t}{P_t}$$
   - **Exit-side open index (`tr_open_exit`)**:
     $$\text{tr\_open\_exit}_t = \text{TRI}_{t-1} \cdot \frac{O_t \cdot S_t + C_t}{P_{t-1}}$$
   - For any valid holding period $t_1 < t_2$, the algebraic identity holds exactly:
     $$\frac{\text{tr\_open\_exit}_{t_2}}{\text{tr\_open\_entry}_{t_1}} = R^{\text{gross}}_{\text{open}}(t_1 \to t_2)$$
2. **Authoritative Holding-Period Function (`compute_open_to_open_holding_return()`, Phase 1.2B.2 & 1.2B.3)**:
   - Directly computes exact gross and net open-to-open returns from actual raw `open`/`close` prices and chronological corporate actions strictly inside **`(entry_date, exit_date]`**, handling ex-date entry, ex-date exit, intermediate close reinvestment, multi-day suspensions, missing/halted entry/exit bars, unsupported events, zero-length periods, and window independence.
   - **Consistent `as_of` PIT Cutoff (`AUDIT-1.2B-FINAL-002`)**: When `as_of` is provided, applies the exact same cutoff consistently to **both** `daily_prices` (`date <= as_of.date()` and `available_at IS NOT NULL AND available_at <= as_of`) and `corporate_actions` / revisions, returning an explicit invalid status (`MISSING_ENTRY_PRICE` / `MISSING_EXIT_PRICE`) rather than reading future observations.
   - **Complete Interval Coverage (`AUDIT-1.2B-FINAL-003`)**: When `coverage_assessment` is provided, verifies `coverage_assessment.covers_interval(entry_date, exit_date)` across all calendar days in `(entry_date, exit_date]` including non-trading/suspension dates.
   - Kept strictly isolated from `MarketDataView` so future research labels never enter point-in-time factor inputs.

### Dividend Reinvestment & Accounting Separation
- **Gross Research Return Convention**: Cash distributions $C_t$ are recognized gross (pre-tax, zero withholding/fee assumptions) and reinvested at ex-date close $P_t$.
- **Separation from P4 Portfolio Accounting**: Portfolio backtesting in Phase 4 MUST execute on raw prices (`daily_prices`), track cash dividend receivables on `ex_date`, settle cash on `payment_date`, and NEVER double-count dividends by mixing `total_return_prices` with cash dividend inflows.

---

## 3. Edge Cases & Data-Quality Flag Propagation

| Edge Case | Handling Policy | Derived Row Flags |
|---|---|---|
| **Ex-date on market closure** (e.g., `2884` `2024-07-25` Typhoon Gaemi closure) | Interval rule $(d_{t-1}, d_t]$ automatically applies the action on the first subsequent trading session (`2024-07-26`). | `adjustment_status = VALID`, `is_adjustment_valid = True` |
| **Suspension period before resumption** (e.g., `0050` `2025-06-11..06-17` before `2025-06-18` split) | Interval $(2025\text{-}06\text{-}10, 2025\text{-}06\text{-}18]$ captures the split cleanly across the suspension gap. | `adjustment_status = VALID`, `is_adjustment_valid = True` |
| **Trading halt (`NaN` close) with no corporate action** (e.g., `2888` `2024-08-22`) | Emits `NaN` adjusted/TRI row without advancing `(prev_valid_date, prev_valid_close)`; resumes cleanly on next valid day. | `adjustment_status = MISSING_PRICE`, `is_adjustment_valid = False` |
| **Trading halt (`NaN` close) on ex-date** | Emits `NaN` row flagged `MISSING_EX_DATE_PRICE`; preserves pending action for resumption day. | `adjustment_status = MISSING_EX_DATE_PRICE`, `is_adjustment_valid = False` |
| **Unsupported / incomplete corporate action** (e.g., `3481` `2024-08-26` `CAPITAL_REDUCTION` with `UNSUPPORTED_MISSING_TERMS`, `RIGHTS_ISSUE`, `MERGER`) | **Updated EXP002A.1 (`twquant_tri_v2_segmented`)**: **NEVER** computes an artificial unadjusted return or bridges the discontinuity. Marks the event bar `UNSUPPORTED_CORPORATE_ACTION`, `tri_segment_id = -1`, `is_adjustment_valid = False`, `NaN` while preserving `raw_close` untouched. The next trustworthy bar (valid price + `COMPLETE` coverage + no new unsupported/invalid event) increments `tri_segment_id` (`0 -> 1 -> ...`), initializes `total_return_index = 100.0`, and keeps `daily_total_return = NaN` and `tr_open_exit = NaN`. Cross-segment windows are strictly blocked (`CROSS_SEGMENT_DISCONTINUITY`). Unresolved `UNVERIFIED_CORPORATE_ACTIONS` and `INVALID_EVENT` NEVER auto-resume. Legacy permanent-invalidation mode remains available via `allow_segment_recovery=False`. See [EXP002A_1_TRI_SEGMENTS.md](../experiments/EXP002A_1_TRI_SEGMENTS.md). | `tri_segment_id = -1` on break; `>= 0` on valid segments |
| **Research-market isolation** | Excludes `research_eligible == False` or out-of-scope market rows (`1563` 83 pre-IPO rows excluded). `require_eligibility_metadata=True` blocks legacy frames lacking eligibility columns. | Out-of-scope rows never enter `total_return_prices` |

---

## 4. Point-in-Time Guarantee, Coverage Gating, Rebuild Semantics & Incremental Invalidation (Phases 1.2B.1–1.2B.3)

1. **Complete-Interval Coverage Gating & Strict Readiness (`AUDIT-1.2B-001`, `FINAL-003`, `FINAL-004`)**:
   - Before marking any symbol's derived returns `VALID`, `compute_adjusted_and_total_return_series()` and `DataSyncPipeline.build_total_return_prices()` verify `CoverageAssessment.covers_interval(prev_valid_date, row_date)` across every calendar day in `(prev_valid_date, row_date]` (including holidays and suspensions) across all `FULL_CORPORATE_ACTION_CAPABILITIES`.
   - Never-fetched `corporate_actions` is enforced unconditionally across CLI (`download --build-total-return`, `build-total-return`), `DataSyncPipeline`, `PointInTimeDataLoader`, and `DataValidator`, flagging rows `UNVERIFIED_CORPORATE_ACTIONS` (`is_adjustment_valid=False`, `NaN`) and setting `total_return_ready = False` whenever unverified rows exist or `valid_row_count == 0`. See [DATA_COVERAGE.md](DATA_COVERAGE.md).
2. **Authoritative Point-in-Time Calculation Path & Dependency Validation (`AUDIT-1.2B-002`, `FINAL-005`)**:
   - `PointInTimeDataLoader.view(as_of)` unconditionally verifies `_is_materialized_tr_pit_compatible(cutoff, max_date)` against **all** dependencies (`daily_prices_version`, `security_master_version`, `corporate_actions_version`, `corporate_actions_coverage_sha256`, `research_markets`) and checks for late-arriving historical `daily_prices` rows (`date <= max_date AND date < cutoff.date() AND (available_at IS NULL OR available_at > cutoff)`), never bypassing checks when `corporate_actions` is absent.
   - Whenever compatibility is not strictly provable, `view(as_of)` computes `total_return_prices` authoritatively on the fly from PIT-filtered raw prices and PIT-filtered corporate actions (`available_at <= as_of`), cached per loader instance under a full dependency-versioned key.
   - `deduplicate_corporate_actions()` unconditionally excludes `available_at IS NULL/NaT` rows so unknown availability timestamps can never silently enter historical or latest returns.
3. **Conservative Incremental Invalidation (`AUDIT-1.2B-005`, `FINAL-006`)**:
   - `compute_incremental_adjusted_and_total_return()` inspects `_find_earliest_dirty_index()` across `base_index` consistency, exact date sequence alignment, OHLC values (catching historical price corrections, earlier out-of-order arrivals, missing-price repairs, and missing interval backfills), complete-interval coverage readiness, and resolved per-bar event outputs on **both valid trading bars and trailing halted (`NaN` close) bars**.
   - It scans the entire clean prefix for broken statuses (`UNSUPPORTED_CORPORATE_ACTION`, `INVALID_EVENT`, `UNVERIFIED_CORPORATE_ACTIONS`) so broken-series states persist identically across subsequent trading halts, guaranteeing bit-for-bit parity with full recomputation.
4. **Atomic Full & Partial Rebuild Semantics (`AUDIT-1.2B-FINAL-008`)**:
   - `DataSyncPipeline.build_total_return_prices()` persists via atomic `storage.write()` (not `upsert_incremental()`), so full rebuilds completely remove obsolete, deleted, or newly reclassified out-of-scope rows (including empty 0-row rebuilds) and refresh dependency metadata (`force_new_version=True` when dependency versions/coverage change), while optional partial rebuilds (`symbols=[...]`) replace only the requested symbol scope and preserve all other symbols untouched without ever modifying `StorageTier.RAW`.
5. **Phase 1.2B.2 & 1.2B.3 Verification**:
   - All 33 original Phase 1.2B audit tests, all 22 final independent audit tests (`tests/audit/p1_2b_final/`), and all 32 earlier P0–P1.2A audit tests pass (`87/87` audit tests, plus 2,500 independent chronological ledger randomized scenarios with `0` invariant failures); see [docs/audit/P1_2B_2_RESOLUTION.md](../audit/P1_2B_2_RESOLUTION.md) and [docs/audit/P1_2B_3_RESOLUTION.md](../audit/P1_2B_3_RESOLUTION.md).
