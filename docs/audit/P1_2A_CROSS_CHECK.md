# Phase 1.2A Independent Real Data Cross-Check Report

- **Execution Date**: 2026-12-21
- **Random Seed for Date Sampling**: `seed = 42` (`numpy.random.default_rng(42)`)
- **Primary Stored Source**: FinMind `TaiwanStockPrice` (loaded offline from `./data/processed/daily_prices/v0001.parquet`)
- **Independent Official Reference Sources** (fetched fresh from official exchange APIs — NOT derived from the stored FinMind payload):
  - **TWSE Official**: `https://www.twse.com.tw/exchangeReport/STOCK_DAY` (`2330`, `2317`, `0050`, `1563`, `2888`, `1701`)
  - **TPEx Official**: `https://www.tpex.org.tw/www/zh-tw/afterTrading/tradingStock` (`6488`)
- **Sample Size**: **10 eligible trading dates per symbol (70 total symbol-date comparisons)**, explicitly forcing inclusion of exceptional boundary dates:
  - `1563` TWSE IPO day: **`2024-05-13`**
  - `2888` trading suspension day: **`2024-08-22`**
  - `1701` final trading day before delisting: **`2024-08-20`**

---

## 1. Cross-Check Summary Table

| Symbol | Market | Official Reference Source | Sampled Dates | OHLC Exact Match | Volume Exact Match | Turnover Exact Match | Discrepancies |
|---|---|---|---:|---:|---:|---:|---:|
| `2330` | TWSE | TWSE `STOCK_DAY` | 10 | **10 / 10** | **10 / 10** | **10 / 10** | 0 |
| `2317` | TWSE | TWSE `STOCK_DAY` | 10 | **10 / 10** | **10 / 10** | **10 / 10** | 0 |
| `0050` | TWSE | TWSE `STOCK_DAY` | 10 | **10 / 10** | **10 / 10** | **10 / 10** | 0 |
| `1563` | TWSE | TWSE `STOCK_DAY` | 10 *(incl. IPO `2024-05-13`)* | **10 / 10** | **10 / 10** | **10 / 10** | 0 |
| `2888` | TWSE | TWSE `STOCK_DAY` | 10 *(incl. halt `2024-08-22`)* | **10 / 10** | **10 / 10** | **10 / 10** | 0 |
| `1701` | TWSE | TWSE `STOCK_DAY` | 10 *(incl. last day `2024-08-20`)* | **10 / 10** | **10 / 10** | **10 / 10** | 0 |
| `6488` | TPEX | TPEx `tradingStock` | 10 | **10 / 10** | 0 / 10 | 0 / 10 | 10 *(explained below)* |
| **Total** | — | — | **70** | **70 / 70 (100%)** | **60 / 70** | **60 / 70** | **10 (TPEx `6488` volume/turnover scope & rounding)** |

---

## 2. Sampled Dates (Reproducible with `seed=42`)

- **`2330`**: `2024-01-11`, `2024-01-17`, `2024-07-02`, `2024-07-08`, `2024-07-10`, `2024-07-12`, `2024-07-29`, `2024-08-02`, `2024-08-12`, `2024-08-26`
- **`2317`**: `2024-03-05`, `2024-03-14`, `2024-03-15`, `2024-03-29`, `2024-08-08`, `2024-08-12`, `2024-08-16`, `2024-08-29`, `2024-09-02`, `2024-09-05`
- **`0050`**: `2024-03-08`, `2024-03-13`, `2024-03-27`, `2024-10-04`, `2024-10-11`, `2024-10-23`, `2024-10-30`, `2024-11-07`, `2024-11-08`, `2024-11-14`
- **`1563`**: `2024-05-13` *(IPO)*, `2024-05-16`, `2024-05-23`, `2024-08-01`, `2024-08-05`, `2024-08-15`, `2024-12-03`, `2024-12-09`, `2024-12-12`, `2024-12-19`
- **`2888`**: `2024-02-21`, `2024-02-22`, `2024-02-29`, `2024-07-04`, `2024-07-10`, `2024-07-12`, `2024-07-15`, `2024-07-16`, `2024-08-01`, `2024-08-22` *(halt)*
- **`1701`**: `2024-03-19`, `2024-03-20`, `2024-03-29`, `2024-06-24`, `2024-06-26`, `2024-06-27`, `2024-08-02`, `2024-08-09`, `2024-08-13`, `2024-08-20` *(last trade)*
- **`6488`**: `2024-03-07`, `2024-05-07`, `2024-05-10`, `2024-05-21`, `2024-05-23`, `2024-05-24`, `2024-05-27`, `2024-05-30`, `2024-12-09`, `2024-12-12`

---

## 3. Documented Discrepancies & Root Causes

### 3.1 TPEx `6488` Volume & Turnover Differences (All 10 Sampled Dates; OHLC 10/10 Exact)

| Date | OHLC Match | FinMind Volume (shares) | TPEx `tradingStock` Volume (shares) | Vol Diff | FinMind Turnover (TWD) | TPEx `tradingStock` Turnover (TWD) | Turnover Diff (TWD) | Root Cause Category |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| `2024-03-07` | Exact | 4,106,759 | 3,671,000 | +435,759 | 2,433,409,981 | 2,182,274,000 | +251,135,981 | Block/after-hours/odd-lot scope difference |
| `2024-05-07` | Exact | 2,231,927 | 2,232,000 | -73 | 1,171,676,452 | 1,171,676,000 | +452 | Thousand-unit rounding (`tradingStock` reports 千股 / 千元) |
| `2024-05-10` | Exact | 1,501,271 | 1,466,000 | +35,271 | 766,852,447 | 749,020,000 | +17,832,447 | Block/after-hours/odd-lot scope difference |
| `2024-05-21` | Exact | 1,051,107 | 1,051,000 | +107 | 542,724,538 | 542,725,000 | -462 | Thousand-unit rounding |
| `2024-05-23` | Exact | 791,147 | 791,000 | +147 | 410,499,683 | 410,500,000 | -317 | Thousand-unit rounding |
| `2024-05-24` | Exact | 1,347,236 | 1,347,000 | +236 | 701,477,269 | 701,477,000 | +269 | Thousand-unit rounding |
| `2024-05-27` | Exact | 1,183,969 | 962,000 | +221,969 | 623,290,656 | 505,964,000 | +117,326,656 | Block/after-hours/odd-lot scope difference |
| `2024-05-30` | Exact | 1,212,382 | 1,212,000 | +382 | 632,464,745 | 632,465,000 | -255 | Thousand-unit rounding |
| `2024-12-09` | Exact | 1,629,362 | 1,629,000 | +362 | 682,685,863 | 682,686,000 | -137 | Thousand-unit rounding |
| `2024-12-12` | Exact | 1,366,352 | 1,332,000 | +34,352 | 555,159,405 | 541,355,000 | +13,804,405 | Block/after-hours/odd-lot scope difference |

**Root Cause Analysis**:
1. **Thousand-unit rounding (6/10 dates, diff < 500 shares / < 500 TWD)**: TPEx's per-stock `tradingStock` API reports volume in thousand-share lots (`千股`) and turnover in thousand-TWD (`千元`), whereas FinMind reports exact share counts and exact TWD from TPEx's full daily close quote feed.
2. **Block / Odd-lot / After-hours trade inclusion (4/10 dates: `03-07`, `05-10`, `05-27`, `12-12`)**: TPEx `tradingStock` excludes block trades (`鉅額交易`) and certain non-regular session trades, whereas FinMind's `TaiwanStockPrice` reflects total daily volume/turnover including block & odd-lot trades.
3. **Implication for Research**: Both sources agree **100% on OHLC prices**; for liquidity screening (`min_avg_turnover`), FinMind's exact total-market TWD turnover matches TWSE `STOCK_DAY` 100% and avoids TPEx `tradingStock` thousand-unit truncation.

### 3.2 Additional Cross-Source Boundary Findings
- **`1563` Pre-IPO Emerging Market Bars**: FinMind includes 83 pre-IPO rows (`2024-01-02..2024-05-10`, 18 with Emerging Market OHLC violations), whereas official TWSE `STOCK_DAY` begins strictly on IPO date `2024-05-13`. All 10 post-IPO sampled dates match TWSE 100%.
- **`2888` Suspension Bar (`2024-08-22`)**: Official TWSE `STOCK_DAY` emits `'--'` for OHLC and `0` volume/turnover; raw FinMind emits `0.0` for OHLC and `0` volume/turnover. After `FinMindProvider` normalization (`0.0` no-trade close -> `NaN`), both sources match 100%.
- **`1701` Delisting Boundary (`2024-09-02`)**: Both FinMind and official TWSE `STOCK_DAY` end identically on `2024-08-20` (with 8 conversion-halt days `08-21..08-30` absent from both).
