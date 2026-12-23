# Phase 1.2B.2 Numerical Comparison & Randomized Validation Report

- **Date**: 2026-12-22
- **Scope**: Before/After numerical verification of `AUDIT-1.2B-004` (open-to-open returns), `AUDIT-1.2B-007` (sequential multi-day corporate actions across suspensions), 1,200 deterministic randomized scenarios against an independent 50-digit `Decimal` reference, and real local market data (`./data`) cross-checks.
- **Reference Implementation**: Independent 50-digit `decimal.Decimal` scalar investor reference in [test_p1_2b_2_financial_correctness.py](file:///home/tsshih/mygits/quant/tests/unit/test_p1_2b_2_financial_correctness.py) (zero shared production event-composition or return code), plus the preserved independent dual-Decimal reference in [reference_engine.py](file:///home/tsshih/mygits/quant/tests/audit/p1_2b/reference_engine.py).

---

## 1. Before vs After Repair: Audit Defect Probes

| Defect / Case | Input Scenario | Independent Reference | Before Phase 1.2B.2 | After Phase 1.2B.2 | Max Abs Error | Status |
|---|---|---:|---:|---:|---:|---|
| **AUDIT-1.2B-004** (Ex-date open entry) | `P_0=100`, `d1` ex-div `C=5`, `O_1=95`, `P_1=100`, `O_2=100` | `+5.26315789%` (`100/95 - 1`) | `+5.00000000%` (`-26.32 bps` error) | **`+5.26315789%`** (both `compute_open_to_open_holding_return` & `tr_open_exit[2]/tr_open_entry[1] - 1` & `tr_open[2]/tr_open[1] - 1`) | `< 1.11e-16` | **PASS** |
| **AUDIT-1.2B-004** (Ex-date open exit) | `O_0=100`, `d1` ex-div `C=5`, `O_1=95`, `P_1=100` | `0.00000000%` (`gross=1.0`) | Ambiguous single `tr_open` | **`0.00000000%`** (both `compute_open_to_open_holding_return` & `tr_open_exit[1]/tr_open_entry[0] - 1`) | `0.00e+00` | **PASS** |
| **AUDIT-1.2B-007** (Case M2: Split then Dividend across halt) | `P_0=200`, `d1` halt + `2x` split, `d2` halt + `C=3`/post-split share, resume `P_3=97` | `0.00000000%` (`(2*97 + 2*3)/200 - 1`) | `-1.50000000%` (`-150.00 bps` error) | **`0.00000000%`** (`cash_distribution=6.0`, `share_adj_factor=2.0`) | `0.00e+00` | **PASS** |
| **Order Reversal** (Dividend then Split across halt) | `P_0=200`, `d1` halt + `C=3`, `d2` halt + `2x` split, resume `P_3=98.5` | `0.00000000%` (`(2*98.5 + 1*3)/200 - 1`) | Undifferentiated from split-then-div | **`0.00000000%`** (`cash_distribution=3.0`, `share_adj_factor=2.0`) | `0.00e+00` | **PASS** |

---

## 2. Open-to-Open Holding-Period Golden Suite (Cases A–K)

| Case | Scenario | Independent Expected Value | Production Output | Status |
|---|---|---|---|---|
| **A** | Entry on ex-dividend date (`O_1=95`, `C_1=5`, `O_2=100`) | `net = 100/95 - 1 = +5.26315789%` | `+5.26315789%` (`applied_event_ids=()`) | **PASS** |
| **B** | Exit on ex-dividend date (`O_0=100`, `O_1=95`, `C_1=5`) | `gross = 1.0`, `net = 0.0%` | `gross = 1.0`, `net = 0.0%` | **PASS** |
| **C** | Dividend strictly inside holding period (`O_0=100`, `d1` `C=5, P_1=98`, `O_2=100`) | `gross = 103 / 98 = 1.05102041` | `1.05102041` (matches `tr_open_exit/tr_open_entry`) | **PASS** |
| **D** | Split on entry date (`d1` 4x split, `O_1=50`, `O_2=55`) | `gross = 55 / 50 = 1.10` (no double split) | `1.10` (`applied_event_ids=()`) | **PASS** |
| **E** | Split on exit date (`O_0=200`, `d1` 4x split, `O_1=50`) | `gross = (50 * 4) / 200 = 1.0` | `1.0` | **PASS** |
| **F** | Multi-day split + dividend across suspension inside `(entry, exit]` | `gross = (2 * 97 + 2 * 3) / 200 = 1.0` | `1.0` | **PASS** |
| **G** | Missing entry or exit open price | `NaN`, `MISSING_ENTRY_PRICE` / `MISSING_EXIT_PRICE` | Exact status & `NaN` | **PASS** |
| **H** | Entry or exit during suspension | `NaN`, `SUSPENDED_ENTRY` / `SUSPENDED_EXIT` | Exact status & `NaN` | **PASS** |
| **I** | Unsupported event inside `(entry, exit]` vs before `entry` | Inside: `UNSUPPORTED_CORPORATE_ACTION` (`NaN`); Prior: unaffected (`VALID`) | Exact match | **PASS** |
| **J** | Zero-length holding period (`entry == exit`) & inverted dates | `gross = 1.0`, `net = 0.0`; `exit < entry` raises `ValueError` | Exact match | **PASS** |
| **K** | Different lookback windows with identical entry/exit bars | Bit-for-bit identical return; no future labels on `MarketDataView` | Exact match (`diff = 0.00e+00`) | **PASS** |

---

## 3. Sequential Corporate Action Golden Suite (Cases A–I)

All 9 sequential cases in `test_sequential_events_golden_cases_a_through_i` passed with max absolute error `0.00e+00` (and bit-for-bit incremental == full parity):
- **A**: Split `2x` (`d1`) → Cash `3` (`d2`) across suspension → `cash_distribution = 6.0`, `r = 0.0%`.
- **B**: Cash `3` (`d1`) → Split `2x` (`d2`) across suspension → `cash_distribution = 3.0`, `r = 0.0%` (verifies economic order sensitivity).
- **C**: Multiple sequential splits `1:2` → `1:3` across suspension → `share_adj_factor = 6.0`, `r = 0.0%`.
- **D**: Split `4x` → Reverse split `0.5x` → net `2.0x`, `r = 0.0%`.
- **E**: Multi-dividend across suspension (`d1` div `2` → `d2` split `2x` → `d3` div `1.5`, no fabricated intermediate reinvestment price) → `cash_distribution = 5.0`, `r = 0.0%`.
- **F**: Same-day cash (`4`) + split (`4x`) → `cash_distribution = 4.0`, `share_adj_factor = 4.0` (zero double conversion).
- **G**: Unsupported capital reduction followed by suspension → `UNSUPPORTED_CORPORATE_ACTION` persists across suspension & resumption.
- **H & I**: Late revision (`rev=1`, cash `3 → 5` after `2x` split → `10.0` per original share) + missing observations across event dates → exact `TRI = 102.0 * 99/97` with `pd.testing.assert_frame_equal(inc, full)`.

---

## 4. Deterministic Randomized Numerical Validation (1,200 Scenarios)

- **Seed**: `20261222`
- **Total Scenarios**: **1,200** (including **667** multi-day suspension scenarios, **340** unsupported-event scenarios, and **6,537** randomly permuted corporate actions across cash dividends, splits, reverse splits, same-day cash+stock dividends, and unsupported rights issues)
- **Numerical Tolerance**: `rtol = 1e-11`, `atol = 1e-11` (IEEE-754 `float64` vs 50-digit `Decimal`)
- **Failed Invariants**: **0 / 1,200**

| Series / Metric | Valid Observations Checked | Max Absolute Error | Max Relative Error | Tolerance | Verdict |
|---|---:|---:|---:|---:|---|
| Close-to-close `total_return_index` (vs 50-digit Decimal) | **8,456** | `1.8190e-12` | **`8.2128e-16`** | `1e-11` | **PASS** |
| Direct `compute_open_to_open_holding_return()` (vs 50-digit Decimal) | **1,111** | `7.1054e-15` | **`4.6392e-16`** | `1e-11` | **PASS** |
| Index ratio `tr_open_exit / tr_open_entry` (vs 50-digit Decimal) | **604** | `3.5527e-15` | **`8.1295e-16`** | `1e-11` | **PASS** |

---

## 5. Real Local Market Data Open-to-Open Verification (`./data`)

Verified across stored `./data` (post-rebuild `total_return_prices v0003`) comparing direct `compute_open_to_open_holding_return()` against `tr_open_exit[exit_date] / tr_open_entry[entry_date] - 1`:

| Symbol | Entry → Exit | Event Context | Entry Open | Exit Open | Direct Holding Return | `tr_open_exit / tr_open_entry - 1` | Abs Diff | Status |
|---|---|---|---:|---:|---:|---:|---:|---|
| **2317** | `2024-07-01 → 2024-07-02` | Exit on `5.40` cash ex-date | `215.0` | `212.0` | `+1.116279%` | `+1.116279%` | `2.22e-16` | **VALID** |
| **2317** | `2024-07-02 → 2024-07-03` | Entry on `5.40` cash ex-date | `212.0` | `205.0` | `-3.301887%` | `-3.301887%` | `1.11e-16` | **VALID** |
| **2330** | `2024-06-12 → 2024-06-13` | Exit on `3.50` cash ex-date | `888.0` | `923.0` | `+4.335562%` | `+4.335562%` | `0.00e+00` | **VALID** |
| **2330** | `2024-06-13 → 2024-06-14` | Entry on `3.50` cash ex-date | `923.0` | `916.0` | `-0.758397%` | `-0.758397%` | `2.22e-16` | **VALID** |
| **2884** | `2024-07-23 → 2024-07-26` | Exit on combined cash+stock across typhoon | `29.80` | `26.45` | `-5.436651%` | `-5.436651%` | `0.00e+00` | **VALID** |
| **2884** | `2024-07-26 → 2024-07-29` | Entry on combined cash+stock ex-date | `26.45` | `27.05` | `+2.268431%` | `+2.268431%` | `0.00e+00` | **VALID** |
| **0050** | `2025-06-10 → 2025-06-18` | Exit on 1-for-4 split across suspension | `184.9` | `47.5` | `+2.758248%` | `+2.758248%` | `2.22e-16` | **VALID** |
| **0050** | `2025-06-18 → 2025-06-19` | Entry on 1-for-4 split date | `47.5` | `47.5` | `0.000000%` | `0.000000%` | `0.00e+00` | **VALID** |
| **2888** | `2024-07-10 → 2024-07-12` | Across `2024-07-11` unsupported rights issue | `11.00` | `11.70` | `NaN` | `NaN` | N/A | **UNSUPPORTED_CORPORATE_ACTION** |
| **3481** | `2024-08-14 → 2024-08-27` | Across `2024-08-26` unsupported capital reduction | `14.75` | `16.65` | `NaN` | `NaN` | N/A | **UNSUPPORTED_CORPORATE_ACTION** |
