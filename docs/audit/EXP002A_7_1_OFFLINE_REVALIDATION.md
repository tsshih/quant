# EXP002A.7.1 — Stage B 全量離線重驗報告（100% Read-Only）

- **執行日期**：2026-12-28
- **執行腳本**：[`experiments/exp002a_universe/stage_b_revalidate.py`](file:///home/tsshih/mygits/quant/experiments/exp002a_universe/stage_b_revalidate.py)
- **網路請求數**：`0`（完全離線，未重新下載任何資料）
- **隔離輸出目錄**：[`outputs/exp002a_7_1_revalidation/`](file:///home/tsshih/mygits/quant/outputs/exp002a_7_1_revalidation/)
  - `offline_revalidation_summary.json`
  - `offline_revalidation_results.csv`
  - `coverage_reconciliation.csv`
  - `refetch_manifest.json`

---

## 1. 原始資料不可變性驗證（Before / After Fingerprints）

| 資料區 | 檔案數 | 總位元組 | SHA-256 指紋 | 狀態 |
| --- | ---: | ---: | --- | --- |
| `data/exp002a_historical/processed/` (Stage A) | 12 | 217,924,175 | `a99ab6eded0837e30597310fd92732d6c7fae77113c6d7a0c155adfe6b220c96` | **unchanged: true** |
| `data/exp002a_stage_b/raw/` (Stage B `.json.gz`) | 1,954 | 1,462,037 | `587357637e4af49533de2c5bba96c41460e83203b72707888eee62db3cbfb614` | **unchanged: true** |
| `data/exp002a_stage_b/manifest/` | — | — | 前後一致 | **unchanged: true** |
| `data/exp002a_stage_b/state/` | — | — | 前後一致 | **unchanged: true** |

---

## 2. 1,954 份原始檔案嚴格重驗總覽（Old vs New Validator）

- **Manifest 驗證**：`1,954` unique `request_id`、`1,954` unique `dedup_key`、`0` errors（含 query param ISO/compact/ROC 日期 `<= 2025-12-31` 驗證）
- **驗證紀錄總數**：`25,244` raw corporate action records
- **分離式 `pipeline.validate()` 結果**：
  - `manifest_valid`: `true`
  - `cache_integrity_valid`: `true`（`missing_cached_files=0`, `corrupt_cached_files=0`, `corrupt_state_lines=0`）
  - `payload_valid`: `true`（`payload_errors=[]`）
  - `acquisition_complete`: `true`（`1,116` `SUCCEEDED_NON_EMPTY` + `838` `SUCCEEDED_EMPTY`, `0` `NOT_FETCHED`, `0` `FAILED`, `0` `QUARANTINED`）
  - `coverage_complete`: `true`
  - `normalization_ready`: `true`
  - `valid`: `true`

### 重分類統計（`reclassification_counts`）

| 分類 | 請求數 | 說明 |
| --- | ---: | --- |
| `unchanged_valid` | 1,953 | 通過新版全列 schema、symbol 身分、經濟日期與跨源空值交叉檢查 |
| `unverified_empty` | 1 | `finmind_dividend_6283`：HTTP 200 `msg="success", data=[]`，但官方 `twse_twt49u_2017` 存在事件 |
| `newly_invalid` | 0 | — |
| `newly_quarantined` | 0 | — |
| `requires_refetch` | 0 | `refetch_manifest.json` 內 `requests: []` |

---

## 3. 2026 Holdout 邊界與日期語意分離檢查

- **2026 經濟事件日期違規數**（`date`、`CashExDividendTradingDate`、`StockExDividendTradingDate`、`TWSE`/`TPEx` 除權息/減資/變更面額日期）：**`0`**
- **合法的 2026 現金股利發放日（`CashDividendPaymentDate`）**：**`12` 筆**（均屬 2025-12 除息交易日、2026-01 交割發放，嚴格不得視為 holdout 洩漏或誤殺）：
  - `2330` (ex `2025-12-11` -> pay `2026-01-08`)
  - `2474` (ex `2025-12-23` -> pay `2026-01-21`)
  - `2753` (ex `2025-12-24` -> pay `2026-01-22`)
  - `3680` (ex `2025-12-11` -> pay `2026-01-09`)
  - `4912` (ex `2025-12-23` -> pay `2026-01-22`)
  - `5306` (ex `2025-12-22` -> pay `2026-01-16`)
  - `6121` (ex `2025-12-17` -> pay `2026-01-21`)
  - `6438` (ex `2025-12-11` -> pay `2026-01-08`)
  - `6548` (ex `2025-12-18` -> pay `2026-01-14`)
  - `8070` (ex `2025-12-18` -> pay `2026-01-16`)
  - `8299` (ex `2025-12-16` -> pay `2026-01-13`)
  - `8467` (ex `2025-12-19` -> pay `2026-01-16`)

---

## 4. 838 份空回應重分類與真實跨源異常

| 空回應重分類 | 筆數 | 說明 |
| --- | ---: | --- |
| `AUTHORITATIVE_EMPTY_CROSSCHECKED` | 547 | provider envelope 合法空值，且官方對應表亦無事件 |
| `AUTHORITATIVE_ENVELOPE_EMPTY_NO_OFFICIAL_TPEX_CAPRED` | 290 | TPEx 標的 `finmind_capred` 合法空回應，但 TPEx 缺乏官方減資端點可供交叉核對 |
| `CONFLICT_OFFICIAL_EXRIGHT_HAS_EVENT` | **1** | **`finmind_dividend_6283`**（淳安，TWSE） |

### 真實發現：`finmind_dividend_6283` 跨源矛盾
- **FinMind raw** (`finmind_dividend_6283.json.gz`): `{"msg":"success","status":200,"data":[]}`
- **TWSE official raw** (`twse_twt49u_2017.json.gz`): `['106年06月29日', '6283', '淳安', '60.50', '57.14', '3.357143', '權息', '62.80', '51.50', '57.10', '57.14', '6283,20170629']`
- **意涵**：證明即使 HTTP 200 且 JSON envelope 為 `status=200, msg="success", data=[]`，仍不可單獨保證「經濟上無公司行動事件」；EXP002A.7.2 正規化與跨源對帳階段必須將官方 `TWT49U` / `exDailyQ` 與 FinMind 合併對帳並標記單邊缺漏。

---

## 5. Market-Aware 覆蓋率對帳矩陣（963 檔標的）

透過 `stage_b_coverage_to_records()` 與 Stage A 歷史市場分段（`TWSE`: 621 檔、`TPEX`: 326 檔、`BOARD_TRANSFER`: 16 檔）：

### 5.1 綜合覆蓋（FinMind + TWSE + TPEx，需求視窗 `2017-01-01..2025-12-31` / `2887I`: `2025-07-24..2025-12-31`）

| 角色 \| 市場類別 \| 狀態 | 標的數 | 備註 |
| --- | ---: | --- |
| `UNIVERSE_CONSTITUENT \| TWSE \| COMPLETE` | 619 | 全部核心 capability 覆蓋完整 |
| `UNIVERSE_CONSTITUENT \| TPEX \| COMPLETE` | 326 | 含 FinMind `capred`（但官方無 TPEx `capred` 交叉驗證） |
| `UNIVERSE_CONSTITUENT \| BOARD_TRANSFER \| COMPLETE` | 16 | 轉板標的於兩交易所皆有 FinMind 覆蓋 |
| `SETTLEMENT_ONLY \| TWSE \| COMPLETE` | 1 | `2887I`（`2025-07-24..2025-12-31`） |
| `BENCHMARK \| TWSE \| PARTIAL` | 1 | `0050` ETF 依設計排除 `finmind_capred_0050`，僅 `twse_twtauu` 覆蓋減資 |

### 5.2 僅官方端點覆蓋（標的實際掛牌交易區間 `[observed_span_start, observed_span_end]`）

| 指標 | `TWSE` (621) | `TPEX` (326) | `BOARD_TRANSFER` (16) |
| --- | --- | --- | --- |
| 官方股利 (`TWT49U` / `exDailyQ`) | **621 COMPLETE** | **326 COMPLETE** | 14 COMPLETE, **2 PARTIAL** (`1795`, `6589`) |
| 官方減資 (`TWTAUU` only) | **621 COMPLETE** | **326 PARTIAL** (無官方端點) | **16 PARTIAL** (上櫃期間無官方端點) |

- `1795` 與 `6589` 為上櫃轉上市標的，兩市場交易紀錄之間存在停牌轉換空窗期；新版 market-aware 覆蓋檢查**拒絕跨越未知市場空窗期**假造 `COMPLETE`。
- 另驗證：`evaluate_symbol_coverage()` 若未傳入 `symbol_market` / `market_intervals`，對於 `symbol=None` 的官方 bulk 紀錄一律回傳 `NOT_FETCHED` / `UNKNOWN`，絕不預設為 `ALL_MARKET`。

---

## 6. Refetch Manifest 結論

- [`outputs/exp002a_7_1_revalidation/refetch_manifest.json`](file:///home/tsshih/mygits/quant/outputs/exp002a_7_1_revalidation/refetch_manifest.json)：`total_refetch_required: 0`、`requests: []`。
- 現有 1,954 份 `.json.gz` 檔案本身無損壞、無 schema 飄移、無錯誤 envelope、無跨標的污染、無 2026 經濟事件違規，**無需重新下載**。
- `finmind_dividend_6283` 的空值缺漏已留存於 `offline_revalidation_summary.json` 之 `empty_crosscheck_anomalies`，交由 EXP002A.7.2 透過 `twse_twt49u_2017` 官方資料對帳與補齊。
