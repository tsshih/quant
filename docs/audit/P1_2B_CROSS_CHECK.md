# Phase 1.2B Independent Real Data Cross-Check Report

- **Verification Date**: 2026-12-21
- **Stored Primary Source**: `./data/processed/{corporate_actions,total_return_prices,valuations}` (FinMind ingestion + pure `twquant.data.adjustments` calculation)
- **Independent Official Reference Sources** (fetched fresh from official exchange APIs & issuer announcements):
  - **TWSE `TWT49U`** (除權息計算結果表): `https://www.twse.com.tw/rwd/zh/exRight/TWT49U`
  - **TWSE `TWTAUU`** (減資恢復買賣參考價): `https://www.twse.com.tw/rwd/zh/reducation/TWTAUU`
  - **TWSE `BWIBBU`** (每日本益比／殖利率／股價淨值比): `https://www.twse.com.tw/rwd/zh/afterTrading/BWIBBU`
  - **TPEx `exDailyQ_result.php`** (上櫃除權息日報): `https://www.tpex.org.tw/web/stock/exright/dailyquo/exDailyQ_result.php`
  - **TPEx `peQryDate`** (上櫃每日本益比／殖利率／股價淨值比): `https://www.tpex.org.tw/www/zh-tw/afterTrading/peQryDate`
  - **Yuanta Funds Official Announcement** (`0050` June 2025 1-for-4 split: last pre-split trade `2025-06-10`, suspension `2025-06-11..06-17`, resumption `2025-06-18`)

---

## 1. Corporate Actions & Event-Window Return Cross-Check (18 Real Events)

All expected returns below were manually reconstructed from official exchange `before_price`, post-event raw `close`, and independently verified official dividend/split terms:
$$\text{Expected Return} = \frac{\text{Close}_{\text{after}} \times S + C}{\text{Close}_{\text{before}}} - 1$$

| Symbol | Event Transition | Event Type(s) | Raw Close Before -> After | Verified $S$ | Verified $C$ (TWD) | Expected Return | Calculated Return | Abs Diff | Official Source Evidence | Status |
|---|---|---|---|---:|---:|---:|---:|---:|---|---|
| `2330` | `2024-03-15 -> 2024-03-18` | `CASH_DIVIDEND` | `753.00 -> 764.00` | `1.00000000` | `3.499790` | `+1.92560288%` | `+1.92560288%` | `0.00e+00` | TWSE `TWT49U` (`3.499789`) | **VERIFIED** |
| `2330` | `2024-06-12 -> 2024-06-13` | `CASH_DIVIDEND` | `909.00 -> 919.00` | `1.00000000` | `3.499790` | `+1.48512538%` | `+1.48512538%` | `0.00e+00` | TWSE `TWT49U` (`3.499789`) | **VERIFIED** |
| `2330` | `2024-09-11 -> 2024-09-12` | `CASH_DIVIDEND` | `901.00 -> 940.00` | `1.00000000` | `4.000138` | `+4.77249037%` | `+4.77249037%` | `0.00e+00` | TWSE `TWT49U` (`4.000138`) | **VERIFIED** |
| `2330` | `2024-12-11 -> 2024-12-12` | `CASH_DIVIDEND` | `1045.00 -> 1060.00` | `1.00000000` | `3.999637` | `+1.81814709%` | `+1.81814709%` | `0.00e+00` | TWSE `TWT49U` (`3.999637`) | **VERIFIED** |
| `2330` | `2025-03-17 -> 2025-03-18` | `CASH_DIVIDEND` | `970.00 -> 971.00` | `1.00000000` | `4.500020` | `+0.56701241%` | `+0.56701241%` | `0.00e+00` | TWSE `TWT49U` (`4.500020`) | **VERIFIED** |
| `2330` | `2025-06-11 -> 2025-06-12` | `CASH_DIVIDEND` | `1065.00 -> 1045.00` | `1.00000000` | `4.500020` | `-1.45539714%` | `-1.45539714%` | `0.00e+00` | TWSE `TWT49U` (`4.500020`) | **VERIFIED** |
| `0050` | `2024-01-16 -> 2024-01-17` | `CASH_DIVIDEND` (ETF) | `131.65 -> 127.45` | `1.00000000` | `3.000000` | `-0.91150779%` | `-0.91150779%` | `0.00e+00` | TWSE `TWT49U` (`3.000000`) | **VERIFIED** |
| `0050` | `2024-07-15 -> 2024-07-16` | `CASH_DIVIDEND` (ETF) | `196.70 -> 196.85` | `1.00000000` | `1.000000` | `+0.58464667%` | `+0.58464667%` | `0.00e+00` | TWSE `TWT49U` (`1.000000`) | **VERIFIED** |
| `0050` | `2025-01-16 -> 2025-01-17` | `CASH_DIVIDEND` (ETF) | `198.05 -> 196.30` | `1.00000000` | `2.700000` | `+0.47967685%` | `+0.47967685%` | `0.00e+00` | TWSE `TWT49U` (`2.700000`) | **VERIFIED** |
| **`0050`** | **`2025-06-10 -> 2025-06-18`** | **`STOCK_SPLIT` (1-for-4)** | **`188.65 -> 47.57`** | **`4.00000000`** | **`0.000000`** | **`+0.86403393%`** | **`+0.86403393%`** | **`0.00e+00`** | Yuanta Official 1-for-4 Split + FinMind SplitPrice (`188.65 -> 47.16`) | **VERIFIED** |
| `0050` | `2025-07-18 -> 2025-07-21` | `CASH_DIVIDEND` (ETF) | `51.45 -> 50.90` | `1.00000000` | `0.360000` | `-0.36929057%` | `-0.36929057%` | `0.00e+00` | TWSE `TWT49U` (`0.360000`) | **VERIFIED** |
| **`2884`** | **`2024-07-23 -> 2024-07-26`** *(ex-date `07-25` typhoon)* | **`CASH_DIVIDEND` + `STOCK_DIVIDEND`** | **`29.80 -> 27.00`** | **`1.02003320`** | **`1.200000`** | **`-3.55403920%`** | **`-3.55403920%`** | **`0.00e+00`** | TWSE `TWT49U` (`ref=28.03`, `權+息=1.761697` exact to 6th dec!) | **VERIFIED** |
| **`2884`** | **`2025-07-21 -> 2025-07-22`** | **`CASH_DIVIDEND` + `STOCK_DIVIDEND`** | **`34.20 -> 33.20`** | **`1.01001513`** | **`1.200000`** | **`+1.55702422%`** | **`+1.55702422%`** | **`0.00e+00`** | TWSE `TWT49U` (`ref=32.67`, `權+息=1.527222` exact to 6th dec!) | **VERIFIED** |
| `6488` | `2024-01-18 -> 2024-01-19` | `CASH_DIVIDEND` (TPEx) | `580.00 -> 582.00` | `1.00000000` | `8.000000` | `+1.72413793%` | `+1.72413793%` | `0.00e+00` | TPEx `exDailyQ_result.php` (`8.00`) | **VERIFIED** |
| `6488` | `2024-07-17 -> 2024-07-18` | `CASH_DIVIDEND` (TPEx) | `576.00 -> 565.00` | `1.00000000` | `11.000000` | `+0.00000000%` | `+0.00000000%` | `0.00e+00` | TPEx `exDailyQ_result.php` (`11.00`) | **VERIFIED** |
| `6488` | `2025-01-09 -> 2025-01-10` | `CASH_DIVIDEND` (TPEx) | `369.00 -> 355.50` | `1.00000000` | `5.000000` | `-2.30352304%` | `-2.30352304%` | `0.00e+00` | TPEx `exDailyQ_result.php` (`5.00`) | **VERIFIED** |
| `6488` | `2025-07-15 -> 2025-07-16` | `CASH_DIVIDEND` (TPEx) | `310.00 -> 322.50` | `1.00000000` | `6.000000` | `+5.96774194%` | `+5.96774194%` | `0.00e+00` | TPEx `exDailyQ_result.php` (`6.00`) | **VERIFIED** |
| **`3481`** | **`2024-08-14 -> 2024-08-26`** | **`CAPITAL_REDUCTION`** *(12% cash refund)* | **`14.55 -> 16.65`** | `NaN` *(API omits; official `0.88`)* | `NaN` *(API omits; official `1.20`)* | `+8.94845361%` *(manual w/ official terms)* | **`NaN`** (`UNSUPPORTED_CORPORATE_ACTION`) | N/A *(intentionally blocked)* | TWSE `TWTAUU` (`ref=15.17`, `退還股款`; terms verified in unit test) | **VERIFIED (BLOCKED BY DESIGN)** |

**Notes on Precision & Conventions**:
- **8th-decimal rounding on `2330` cash dividends**: FinMind reports `3.49978969` (8 decimals) while TWSE `TWT49U` truncates display to 6 decimals (`3.499789`), a `6.9e-7` TWD (`< 0.0000001%`) display truncation difference.
- **Gross Ex-Date Reinvestment vs Net-of-Tax**: Calculated returns assume gross dividend reinvestment at ex-date close without dividend income tax or NHI supplementary premium (2.11%), consistent with standard institutional Taiwan gross total-return benchmarks.
- **`3481` Capital Reduction**: Without programmatic terms from TWSE `TWTAUU` / FinMind, our engine blocks artificial unadjusted returns (`+14.43%` fake jump avoided) and flags `UNSUPPORTED_CORPORATE_ACTION`. In unit test `test_unsupported_corporate_actions_and_verified_capital_reduction`, supplying the independently verified terms (`cash=1.20, ratio=0.88`) yields exact `+8.94845361%` (`diff = 0.00e+00`) and reproduces TWSE's `15.17` reference price (`(14.55 - 1.20) / 0.88 = 15.17045`).

---

## 2. Independent Daily Valuation Cross-Check (11 Sampled Observations)

| Date | Symbol | Official Source | Official PE (Status) | FinMind Stored PE (Status) | Official PB | FinMind Stored PB | Official DY (%) | FinMind Stored DY (%) | Match |
|---|---|---|---|---|---:|---:|---:|---:|---|
| `2024-06-03` | `2330` | TWSE `BWIBBU` | `25.61 (VALID)` | `25.61 (VALID)` | `6.03` | `6.03` | `1.54` | `1.54` | **EXACT** |
| `2024-06-04` | `2330` | TWSE `BWIBBU` | `25.39 (VALID)` | `25.39 (VALID)` | `5.98` | `5.98` | `1.55` | `1.55` | **EXACT** |
| `2024-06-05` | `2330` | TWSE `BWIBBU` | `25.85 (VALID)` | `25.85 (VALID)` | `6.09` | `6.09` | `1.52` | `1.52` | **EXACT** |
| `2024-06-06` | `2330` | TWSE `BWIBBU` | `27.06 (VALID)` | `27.06 (VALID)` | `6.38` | `6.38` | `1.45` | `1.45` | **EXACT** |
| `2024-06-07` | `2330` | TWSE `BWIBBU` | `26.60 (VALID)` | `26.60 (VALID)` | `6.27` | `6.27` | `1.48` | `1.48` | **EXACT** |
| `2024-06-03` | `3481` | TWSE `BWIBBU` | `NaN (INVALID_DENOMINATOR)` | `NaN (INVALID_DENOMINATOR)` | `0.55` | `0.55` | `0.00` (`ZERO`) | `0.00` (`ZERO`) | **EXACT** |
| `2024-06-04` | `3481` | TWSE `BWIBBU` | `NaN (INVALID_DENOMINATOR)` | `NaN (INVALID_DENOMINATOR)` | `0.53` | `0.53` | `0.00` (`ZERO`) | `0.00` (`ZERO`) | **EXACT** |
| `2024-06-05` | `3481` | TWSE `BWIBBU` | `NaN (INVALID_DENOMINATOR)` | `NaN (INVALID_DENOMINATOR)` | `0.53` | `0.53` | `0.00` (`ZERO`) | `0.00` (`ZERO`) | **EXACT** |
| `2024-06-06` | `3481` | TWSE `BWIBBU` | `NaN (INVALID_DENOMINATOR)` | `NaN (INVALID_DENOMINATOR)` | `0.53` | `0.53` | `0.00` (`ZERO`) | `0.00` (`ZERO`) | **EXACT** |
| `2024-06-07` | `3481` | TWSE `BWIBBU` | `NaN (INVALID_DENOMINATOR)` | `NaN (INVALID_DENOMINATOR)` | `0.54` | `0.54` | `0.00` (`ZERO`) | `0.00` (`ZERO`) | **EXACT** |
| `2024-06-03` | `6488` | TPEx `peQryDate` | `12.72 (VALID)` | `12.72 (VALID)` | `3.26` | `3.26` | `3.56` | `3.56` | **EXACT** |
