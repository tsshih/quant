# EXP003B.3 — Theme Database & Dynamic Clustering PIT Correctness Resolution

## 1. Executive Summary

EXP003B.2 external review identified two Point-in-Time (PIT) correctness defects:

1. **P1 — Theme Database criteria PIT leakage** in [part_b_theme_database.py](file:///home/tsshih/mygits/quant/experiments/exp003b_2_foundation/part_b_theme_database.py): `_resolve_active()` previously read the mutable latest `theme_registry.confidence_threshold`, causing future `revise_theme_criteria()` calls to retroactively alter historical `get_theme_members()` / `get_symbol_themes()` results.
2. **P2 — Synthetic invariance test reporting** in [part_c_d_e_dynamic_clustering.py](file:///home/tsshih/mygits/quant/experiments/exp003b_2_foundation/part_c_d_e_dynamic_clustering.py): Cases 1–7 previously wrote hardcoded `True` constants for `future_mutation_invariant` and `permutation_invariant`, and Case 8 truncated future rows *outside* the clustering engine before invocation.

Both defects are **fully remediated** and verified by automated regression tests (10/10 Theme DB PIT tests + end-to-end full-panel clustering mutation tests + tri-state `"PASS" / "FAIL" / "NOT_TESTED"` reporting).

---

## 2. External Audit Reproduction (Before Fix)

| Date | Event | Value |
| --- | --- | --- |
| `2021-01-01` | Criteria v1 registered (`available_at = 2021-01-01T09:00+08:00`) | `confidence_threshold = 0.70` |
| `2021-01-02` | Member `M1` added (`available_at = 2021-01-02T09:00+08:00`, evidence `EV1`) | `confidence = 0.80` |
| `2021-06-01` | Historical query `get_theme_members("L3_TEST", "2021-06-01T18:00+08:00")` | Expected `["M1"]` |
| `2022-01-01` | Criteria v2 registered (`available_at = 2022-01-01T09:00+08:00`) | `confidence_threshold = 0.90` |
| `2021-06-01` | Re-query *after* adding 2022 criteria v2 | **Before fix**: `[]` (leaked 0.90!). **After fix**: `["M1"]` |

---

## 3. Root Causes & Architectural Remediation

### 3.1 Bi-Temporal Criteria Resolution (`resolve_theme_criteria`)

Added `ProspectiveThemeDatabase.resolve_theme_criteria(theme_id, as_of)`:

1. Parse `as_of` as timezone-aware `Asia/Taipei` timestamp (`as_of_ns`, `target_d = as_of.date()`).
2. Check `theme_created_at <= as_of`; if the theme did not exist yet, return `None` (no future theme leakage).
3. Filter `self._criteria` strictly by:
   - `available_at is not None` and `available_at <= as_of`
   - `effective_from is not None` and `effective_from <= target_d`
4. Select the winning criteria revision maximizing `(effective_from, criteria_version, available_at_utc_ns)`.
5. Never read mutable `theme_registry.confidence_threshold` during any historical query.

### 3.2 Seven Distinct Timestamps Enforced

| Timestamp Dimension | Table / Field | PIT Gate Rule |
| --- | --- | --- |
| Theme registration time | `theme_registry.theme_created_at` | Theme invisible across all query & snapshot APIs prior to creation |
| Criteria availability time | `theme_criteria_revisions.available_at` | Criteria invisible until known; `None` excluded |
| Economic effective time | `effective_from` / `effective_to` | Membership/criteria active iff `effective_from <= as_of.date() < effective_to` |
| Evidence availability | `theme_evidence_registry.available_at` (plus `published_at`, `captured_at`) | New column added; defaults to `max(published_at, captured_at)` when omitted; explicit `None` stays invisible; requires at least one PIT-valid evidence item |
| Membership availability | `theme_membership_revisions.available_at` | Rows with `None` or `> as_of` excluded before latest-revision selection |
| Evidence expiration | `theme_evidence_registry.expires_at` | Expired evidence (`expires_at < as_of`) rejected unless `include_expired_evidence=True` |
| Revocation / correction availability | `event_type in {REMOVE, REVOKE}` revision `available_at` | Future revocations/corrections filtered out prior to `max(revision)` |

### 3.3 Query & Snapshot API Fixes

- `get_theme_members(theme_id, as_of)`: returns empty DataFrame when `theme_created_at > as_of`; resolves criteria strictly via `resolve_theme_criteria()`.
- `get_symbol_themes(symbol, as_of)`: delegates to fixed `_resolve_active()` (no mutable threshold leakage; evidence availability enforced).
- `get_membership_history(..., as_of=...)`: excludes rows belonging to themes created after `as_of`.
- `export_snapshot(snapshot_id, snapshot_dir, as_of)`: exports **only** themes with `theme_created_at <= as_of`, overwrites each exported theme's summary threshold/version with its PIT-resolved criteria as of `as_of` (preventing post-`as_of` threshold leakage in `theme_registry.parquet`), and filters criteria, evidence, and memberships strictly by `<= as_of`.
- `validate_snapshot(snapshot_dir)`: additionally validates zero post-`as_of` themes, zero post-`as_of`/null criteria, and zero post-`as_of`/null evidence rows (`captured_at`, `published_at`, `available_at`).
- `_load_if_exists()` & `_normalize_loaded_rows()`: normalizes all reloaded Parquet date/timestamp columns to `date | None` and ISO `str | None` (never `NaN` / `pd.NaT`), guaranteeing exact persist-and-reload equivalence.
- `add_membership()`: records the PIT-resolved `criteria_version` at `available_at` instead of mutating to latest global version.
- Refreshed prototype database (`data/exp003b_2_foundation/theme_db` + `SNAP_INIT_V1`) matches the updated schema (`valid=True`, `theme_count=9`, `evidence_count=0`, `membership_revision_count=0`).

### 3.4 Dynamic Clustering End-to-End PIT Interface & Honest Reporting

- Added `MarketReturnPanel(dates, symbols, returns, valid_mask, universe_mask, tri_segment_ids)` and `DiscoveryConfig`.
- Added `discover_clusters_pit(panel, as_of_date, config)` which accepts the **full** historical panel and internally slices `<= as_of_date`, applies `universe_mask[as_of_date]`, and masks observations from earlier TRI segments (`tri_segment_ids[t, j] != tri_segment_ids[as_of_date, j]`).
- Added `run_pit_tracking_pipeline(panel, rebalance_dates, as_of_date, config)` to verify full-panel invariance including forward-only `ClusterLineageTracker` lineage rows.
- Added `verify_pit_invariances(panel, as_of_date, config, run_future_check=..., run_permutation_check=...)` returning strict tri-state strings `"PASS"`, `"FAIL"`, or `"NOT_TESTED"`. Unexecuted checks are never reported as `"PASS"`.
- Replaced all hardcoded `True` constants in `run_all_synthetic_cases()` (`cluster_synthetic_results.csv`). All 8 cases now execute genuine end-to-end future-mutation (returns, valid masks, universe membership, TRI segment IDs, symbol order) and permutation checks inside the engine.

---

## 4. Regression Test Coverage (`test_exp003b_3_remediation.py`)

| Test ID | Scenario Verified | Status |
| --- | --- | --- |
| `test_p1_01_future_threshold_increase_no_leak` | Exact 2021/2022 audit repro (0.70 -> 0.90) | PASS |
| `test_p1_02_future_threshold_decrease_no_leak` | Future loosening (0.70 -> 0.50) cannot backfill `M_LOW` | PASS |
| `test_p1_03_future_evidence_invisible_before_available` | Membership rejected until supporting evidence available | PASS |
| `test_p1_04_late_evidence_publication_and_capture_gap` | Effective availability = `max(published_at, captured_at)` | PASS |
| `test_p1_05_future_revocation_no_leak` | Future `REVOKE` invisible prior to `available_at` | PASS |
| `test_p1_06_retroactive_revision_no_leak` | Retroactive downgrade preserves historical confidence `0.80` | PASS |
| `test_p1_07_future_theme_registration_no_leak` | Future theme absent from queries, history & snapshot | PASS |
| `test_p1_08_unknown_timestamp_excluded` | Unknown evidence or membership `available_at` excluded | PASS |
| `test_p1_09_multiple_criteria_revisions_resolution` | Non-monotonic v1 (0.70) -> v2 (0.90) -> v3 (0.75) resolution | PASS |
| `test_p1_10_persist_reload_and_snapshot_equivalence` | Exact Parquet reload parity, no threshold leak in snapshot, tamper check | PASS |
| `test_e2e_pit_clustering_full_panel_mutation` | Full panel mutation (returns, masks, universe, TRI, order, lineage) | PASS |
| `test_not_tested_reporting_and_ewma_psd` | `run_future_check=False` reports `"NOT_TESTED"`, EWMA PSD verified | PASS |
| `test_decline_leadership_and_overlap_vs_jaccard` | Synchronized decline != positive leadership; subset overlap vs Jaccard | PASS |

---

## 5. Verdict

**Theme Database PIT correctness: `GO`** (all identified P1 leakage paths closed, bi-temporal resolution enforced across all query & snapshot APIs, verified by 10/10 regression tests and Parquet reload parity).
