# EXP003B.3 — C1 Official-Calendar Open-to-Open Terminal Dependency Audit

## 1. Executive Summary

Upgraded [part_g_c1_manifest_audit.py](file:///home/tsshih/mygits/quant/experiments/exp003b_2_foundation/part_g_c1_manifest_audit.py) and implemented [run_terminal_audit.py](file:///home/tsshih/mygits/quant/experiments/exp003b_3_remediation/run_terminal_audit.py) to replace EXP003B.2's coarse month-level check with an **exact official trading calendar Open-to-Open exposure audit** across all **54** pre-2026 delisted/terminated C1 securities (`20` in `STAGE_B_EXISTING` + `34` in `C1_INCREMENTAL`), strictly offline and read-only (`<= 2025-12-31`, zero FinMind calls, zero 2026 holdout access).

Timing convention audited across every trading day `T` in **all** active C1 holding months (`19,407` total `(symbol, signal_day)` pairs):

```text
Signal = T close
Entry  = T+1 open
Exit   = T+1+H open     for H in {1, 5, 10, 20}
```

### Key Findings

- **Zero newly exposed non-crossing symbols**: All `27` previously non-crossing securities (`24` incremental + `3` existing) remain strictly non-crossing at `H = 1, 5, 10, 20` (`newly_exposed_h20_symbols = []`).
- **Exact calendar crossing counts**: `27 / 54` terminated symbols cross their `last_trading_date` across **every** horizon (`H=1: 27`, `H=5: 27`, `H=10: 27`, `H=20: 27`), comprising `17` existing (`EXP002A.4B`) + `10` incremental securities.
- **Aggregate exposure across all 54 symbols**: `227` post-termination signal days, `54` / `158` / `288` / `530` exit-after-last-trade signal days at `H = 1 / 5 / 10 / 20`, `31` entry missing-open days, and `26` `H=20` exit missing-open days. Zero `2025-12-31` right-censored exits among the 54 pre-2026 terminated securities.
- **Zero new untracked public successors**: `extra_untracked_public_successors_found = []`. The dry-run manifest remains `1,785` C1 union symbols, `824` incremental ordinary + `3` settlement dependencies (`2883B`, `3716`, `3717`) = `827` unique additional securities / `1,654` estimated FinMind requests.

---

## 2. Focus Symbols Audit (`1902`, `3698`, `4944`, `5383`, `5820`, `4945`)

| Symbol | Name | Last Hold Mo | Last Trade Date | Post-Term Sig Days | Entry > LT | Exit > LT (H1/H5/H10/H20) | Margin After H20 | Termination Type & Secondary Research Note | Successor Coverage |
| --- | --- | --- | --- | ---: | ---: | --- | ---: | --- | --- |
| `1902` | 台紙 | `2020-05` | `2020-05-25` | 4 | 1 | `2 / 6 / 11 / 21` | `-25d` | `CASH_ACQUISITION_PRIVATIZATION` — 新誠資產管理 NT$20.80 cash/sh, eff. `2020-06-01` (needs official filing) | `N/A_CASH_ONLY` |
| `3698` | 隆達 | `2020-12` | `2020-12-23` | 6 | 1 | `2 / 6 / 11 / 21` | `-27d` | `STOCK_FOR_STOCK_HOLDCO_MERGER` — `1 -> 0.275 × 3714` Ennostar, eff. `2021-01-06` (needs official filing) | `YES_IN_STAGE_B_963` |
| `4944` | 兆遠 | `2023-10` | `2023-10-25` | 4 | 1 | `2 / 6 / 11 / 16` | `-25d` | `STOCK_FOR_STOCK_MERGER` — `1 -> 0.02 × 6488` GlobalWafers, eff. `2023-11-01` | `YES_IN_STAGE_B_963` |
| `5383` | 金利 | `2024-05` | `2024-05-22` | 7 | 1 | `2 / 6 / 11 / 21` | `-28d` | `STOCK_FOR_STOCK_MERGER` — `22.2422 -> 1 × 3653` Jentech, eff. `2024-05-31` | `YES_IN_STAGE_B_963` |
| `5820` | 日盛金 | `2022-11` | `2022-10-31` | 22 | 1 | `2 / 6 / 11 / 21` | `-43d` | `EXP002A4B_AUDITED` — Fubon merger (`2881`), last trade right before Nov 2022 holding month | `IN_EXP002A4B_AUDIT` |
| `4945` | 陞達科技 | `2025-07` | `2025-09-01` | 0 | 0 | `0 / 0 / 0 / 0` | **`+1d`** | `UNVERIFIED_NON_CROSSING` — tightest margin among non-crossing symbols (only 1 trading day!) | `NOT_CROSSING_C1_HOLDING_NEEDS_AUDIT` |

> Note: `4944` shows `exit_after_last_trade_h20 = 16` (rather than `21`) because October 2023 was shortened by National Day holidays, yielding 16 trading days up to `2023-10-25`.

---

## 3. All 10 Incremental Crossing Symbols

| Symbol | Name | Last Hold Mo | Last Trade Date | Post-Term Sig | Entry > LT | Exit > LT (H20) | Termination Type | Successor | Coverage Status |
| --- | --- | --- | --- | ---: | ---: | ---: | --- | --- | --- |
| `1262` | 綠悅-KY | `2019-10` | `2019-10-07` | 16 | 1 | 21 | `CASH_ACQUISITION_PRIVATIZATION` | — | `N/A_CASH_ONLY` |
| `1704` | 榮化 | `2019-01` | `2019-01-23` | 5 | 1 | 16 | `CASH_ACQUISITION_PRIVATIZATION` | — | `N/A_CASH_ONLY` |
| `1902` | 台紙 | `2020-05` | `2020-05-25` | 4 | 1 | 21 | `CASH_ACQUISITION_PRIVATIZATION` | — | `N/A_CASH_ONLY` |
| `3089` | 億杰 | `2023-07` | `2023-07-19` | 8 | 1 | 13 | `FORCED_DELISTING_HALT` | — | `N/A_FORCED_DELISTING` |
| `3698` | 隆達 | `2020-12` | `2020-12-23` | 6 | 1 | 21 | `STOCK_FOR_STOCK_HOLDCO_MERGER` | `3714` | `YES_IN_STAGE_B_963` |
| `4141` | 龍燈-KY | `2022-04` | `2022-04-26` | 3 | 1 | 21 | `CASH_ACQUISITION_MERGER` | — | `N/A_CASH_ONLY` |
| `4152` | 台微體 | `2021-09` | `2021-09-29` | 1 | 1 | 21 | `CASH_OR_PRIVATIZATION_SWAP` | — | `N/A_UNLISTED_PREFERRED_OR_CASH` |
| `4944` | 兆遠 | `2023-10` | `2023-10-25` | 4 | 1 | 16 | `STOCK_FOR_STOCK_MERGER` | `6488` | `YES_IN_STAGE_B_963` |
| `5305` | 敦南 | `2020-11` | `2020-11-23` | 5 | 1 | 21 | `CASH_ACQUISITION_MERGER` | — | `N/A_CASH_ONLY` |
| `5383` | 金利 | `2024-05` | `2024-05-22` | 7 | 1 | 21 | `STOCK_FOR_STOCK_MERGER` | `3653` | `YES_IN_STAGE_B_963` |

---

## 4. Non-Crossing Margin & Temporary Missing-Open Diagnostics (27 Symbols)

### 4.1 Five Tightest Margins After `H=20` Exit

| Symbol | Name | Last Hold Mo | Last Trade Date | Days After HM End | Margin After H20 Exit |
| --- | --- | --- | --- | ---: | ---: |
| `4945` | 陞達科技 | `2025-07` | `2025-09-01` | 22 | **`+1`** |
| `5480` | 統盟 | `2019-01` | `2019-03-20` | 26 | `+5` |
| `4180` | 安成藥 | `2019-05` | `2019-07-29` | 40 | `+19` |
| `1507` | 永大 | `2022-01` | `2022-04-13` | 45 | `+24` |
| `4144` | 康聯-KY | `2020-07` | `2020-10-21` | 55 | `+34` |

### 4.2 Non-Crossing Symbols with Temporary Missing/Halted Open Prices

Although zero non-crossing symbols cross their terminal date, **5** incremental non-crossing symbols exhibit temporary missing or zero Open prices inside forward `H=1..20` windows (trading halts / limit-locked / no-trade days):

| Symbol | Name | Entry Missing Open Days | Exit Missing Open Days (`H=20`) |
| --- | --- | ---: | ---: |
| `1787` | 福盈科 | 0 | 1 |
| `3144` | 新揚科 | 0 | 1 |
| `4144` | 康聯-KY | 1 | 0 |
| `4180` | 安成藥 | 1 | 0 |
| `8497` | 格威傳媒 | 1 | 5 |

Production execution code must handle missing entry/exit Open prices causally (skip entry or defer exit to the first valid subsequent session Open — never forward-fill prior Close).

---

## 5. Manifest Reconciliation & Verdict

| Metric | Value | Source |
| --- | ---: | --- |
| C1 union symbols | `1,785` | Dynamic set audit (`part_g_c1_manifest_audit.py`) |
| Stage B existing manifest | `963` | `stage_b_request_manifest.json` (`961` overlap; `0050`, `2887I` Stage-B-only) |
| Incremental ordinary symbols | `824` | `c1_incremental_stage_b_symbols.csv` |
| Additional settlement dependencies | `3` | `2883B`, `3716`, `3717` |
| Total additional unique securities | `827` | `DRY_RUN_PLANNING_ONLY_NO_DOWNLOAD` |
| Estimated additional FinMind requests | `1,654` | `2 × 827` (`28` official bulk + `1` FinMind split reusable) |
| Extra untracked public successors found | `0` | `[]` |

Full per-symbol table saved in [c1_terminal_window_impact.csv](file:///home/tsshih/mygits/quant/experiments/exp003b_3_remediation/c1_terminal_window_impact.csv) and machine-readable summary in [terminal_audit_diagnostics.json](file:///home/tsshih/mygits/quant/experiments/exp003b_3_remediation/terminal_audit_diagnostics.json).

**C1 acquisition readiness: `CONDITIONAL GO`** — Zero new untracked public successors and zero newly exposed non-crossing symbols at `H=20`; execution remains gated on (1) Session A/B completing existing Stage B 963 acquisition, and (2) pulling official MOPS/TWSE/TPEx PDF filings to upgrade the secondary-verified cash/swap terms for `1262`, `1704`, `1902`, `3698`, `4141`, `4152`, and `5305` (plus documenting `3089` as `UNRESOLVED_TERMINAL_VALUE`).
