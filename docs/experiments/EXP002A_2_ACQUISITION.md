# EXP002A.2 — Stage A Historical Market-Wide Data Acquisition Report

- **執行日期**：2026-12-23 ～ 2026-12-24（Asia/Taipei）
- **授權區間**：`2017-01-01` ～ `2025-12-31`（嚴格禁止下載 `2026` 樣本外資料）
- **獨立資料目錄**：`data/exp002a_historical/`（未覆蓋 `./data`、`data/exp002a_pilot/` 或 `data/exp002a_1_segmented_isolated/`）
- **獨立輸出目錄**：`outputs/exp002a_2_historical/`
- **Git Commit 基準**：`5fdfd3632afda0f72a57c5cbfe46ea86662af2bb`

---

## 1. 安全機制與快取完整性強化（EXP002A-AUD-004 / 006 / 007）

在啟動全量 9 年歷史抓取前，已於 [market_wide.py](../../experiments/exp002a_universe/market_wide.py) 完成以下防護：

1. **快取 SHA-256 驗證與損毀隔離**：每次讀取快取 `.json.gz` 皆解壓縮、比對 `_manifest.jsonl` SHA-256、驗證 JSON 與 schema；離線模式遇損毀直接拋出 `CacheIntegrityError`，線上模式則搬移至 `raw/_quarantine/` 並重新抓取。
2. **HTML / 錯誤頁偵測與合法空回應區分**：`validate_raw_payload()` 拒絕 HTML/WAF 回應與非預期 `stat`，並將國定假日等合法空回應標記為 `EMPTY_VALID`（不視為 API 失敗）。
3. **獨立 Host 後置節流（Per-Host Post-Response Throttling）**：TWSE（`www.twse.com.tw`）與 TPEx（`www.tpex.org.tw`）各採獨立鎖與回應完成時間戳，嚴格維持單一 Host `concurrency = 1` 與 `>= 0.55s` 間隔。
4. **有界重試與原子寫入**：瞬態網路／schema 異常最多重試 4 次（指數退避 `1.5s * 2^attempt`）；所有原始 `.json.gz` 與年度／合併 Parquet 皆以 `.tmp -> replace()` 原子寫入。
5. **Manifest 實測 Telemetry 重建**：每次實際請求寫入 `latency_s`、`raw_bytes`、`disk_bytes`、`sha256`、`response_status`，`reconstruct_manifest_telemetry()` 可於離線重跑時真實還原壓縮率與延遲，明確標記 `measurement_source`（`reconstructed_from_raw_manifest` / `measured_live_network` / `fallback_defaults`）。
6. **硬性日期邊界**：`MAX_AUTHORIZED_STAGE_A_DATE = 2025-12-31`，任何 `>= 2026-01-01` 日期皆拋出 `ValueError`。

---

## 2. 跨年份 Schema 驗證批次（Pre-Flight Validation）

在全量下載前先執行 `historical.py --mode validate-batch`，涵蓋官方 `FMTQIK` 交易日曆（`2017-01`～`2025-12` 共 108 個請求）、5 份證券主檔與 16 個代表交易日（`2017-01-03`、`2017-06-15`、`2017-12-29`、`2018-06-15`、`2018-12-28`、`2019-06-14`、`2020-03-19`、`2020-12-31`、`2021-05-17`、`2022-06-15`、`2023-06-15`、`2024-06-05`、`2024-06-28`、`2025-06-16`、`2025-11-28`、`2025-12-31`）：

- 完整報告：[validate_batch_report.json](../../outputs/exp002a_2_historical/validate_batch_report.json)
- `2017–2020` TPEx 17 欄 schema 與 `2024–2025` 19 欄 schema 皆依欄位名稱穩定解析，無負值或異常 OHLC。
- **盤面停牌 vs 無成交辨識實證**（無硬編碼股票代碼）：
  - `2024-06-05` `5347` 世界（TPEx）：`vol=0, turnover=0, close=null, bid=0.0, ask=0.0` → **`SUSPENDED`**（`EXCHANGE_TAPE_HALT_NO_BOOK`）
  - `2024-06-05` `1102` 亞泥（TWSE）：`vol=0, turnover=0, close=null, bid=null, ask=null` → **`SUSPENDED`**（`EXCHANGE_TAPE_HALT_NO_BOOK`）
  - `2024-06-28` `8077` 洛碁（TPEx）：`vol=0, turnover=0, close=null, bid=61.0, ask=65.5` → **`NO_TRADE`**（`EXCHANGE_TAPE_ZERO_VOLUME_WITH_BOOK`）
- 產業代碼 `'91'` 已正確正規化為 `存託憑證`（`has_code_91_unmapped: false`），FinMind 與官方標籤對齊完成。
- 批次結果：`145` 次實際請求、`0` 重試、`0` 失敗、`183.54s`。

---

## 3. 全量 Stage A 抓取實測結果

執行命令：`./venv/bin/uv run python -m experiments.exp002a_universe.historical --mode acquire-stage-a --interval 0.55`

| 指標 | 實測數值 | 備註 |
|---|---|---|
| 交易日區間 | `2017-01-03` ～ `2025-12-31` | `max_date_le_2025_12_31 = true` |
| 官方交易日數 | `2,194` 天 | Warm-up `2017–2018` = `493`；研究期 `2019–2025` = `1,701` |
| TWSE / TPEx 完整性 | `2,194/2,194` & `2,194/2,194` | **0 遺漏交易日** |
| 總處理筆數（非權證） | `4,426,308` 筆 | `2,538` 檔不重複證券 |
| 略過 TPEx 權證列 | `14,682,787` 筆 | **原始 JSON 完整保留於 raw gzip** |
| 實際 HTTP 請求（本次抓取） | `4,356` 次 | 另 `145` 次命中驗證批次快取（總計 **`4,501`** 檔） |
| 重試 / 失敗 / 損毀隔離 | `2` / **`0`** / **`0`** | 完整無缺口 |
| 執行耗時（雙 Host 循序） | `3,344.93s`（**`55.7 min`**） | CPU `312.92s`，Peak RSS `1,138.11 MB` |
| 原始未壓縮 / gzip 磁碟 | `2,881.9 MB` / **`665.5 MB`** | 實測 gzip 壓縮比 **`0.2309`**（TWSE `0.2983` / TPEx `0.2194`） |
| 合併 Parquet 磁碟 | **`99.8 MB`**（`95.1 MiB`） | 實測 **`22.54 bytes/row`** |
| 實測平均延遲（4,501 manifest） | TWSE `0.4103s` / TPEx `0.9761s` | 單 Host `>= 0.55s` 後置間隔 |

---

## 4. 年度完整性與品質診斷（2017–2025）

詳見 [annual_coverage.csv](../../outputs/exp002a_2_historical/annual_coverage.csv) 與 [monthly_coverage.csv](../../outputs/exp002a_2_historical/monthly_coverage.csv)：

| 年度 | 預期/取得交易日 | 遺漏 | 總筆數 | 證券數 | 重複 | 無效 OHLC | 無效成交值 | `SUSPENDED` | `NO_TRADE` | `UNKNOWN` | 缺主檔列 | 缺 IPO 普通股列 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 2017 | 246 / 246 | 0 | 430,453 | 1,806 | 0 | 0 | 0 | 84 | 5,336 | 2,008 | 6,239 | 27,509 |
| 2018 | 247 / 247 | 0 | 452,589 | 1,901 | 0 | 0 | 0 | 155 | 6,970 | 2,205 | 4,257 | 24,254 |
| 2019 | 242 / 242 | 0 | 470,004 | 2,013 | 0 | 0 | 0 | 85 | 6,703 | 2,546 | 2,563 | 19,894 |
| 2020 | 245 / 245 | 0 | 490,037 | 2,054 | 0 | 0 | 0 | 122 | 6,411 | 1,902 | 432 | 16,714 |
| 2021 | 244 / 244 | 0 | 495,972 | 2,076 | 0 | 0 | 0 | 62 | 6,261 | 1,857 | 0 | 13,338 |
| 2022 | 246 / 246 | 0 | 509,383 | 2,126 | 0 | 0 | 0 | 46 | 7,068 | 3,020 | 0 | 10,337 |
| 2023 | 239 / 239 | 0 | 503,192 | 2,157 | 0 | 0 | 0 | 23 | 4,746 | 2,417 | 0 | 7,355 |
| 2024 | 242 / 242 | 0 | 524,742 | 2,235 | 0 | 0 | 0 | 41 | 3,836 | 1,899 | 0 | 5,152 |
| 2025 | 243 / 243 | 0 | 549,936 | 2,343 | 0 | 0 | 0 | 55 | 4,983 | 3,413 | 0 | 3,409 |
| **合計** | **2,194 / 2,194** | **0** | **4,426,308** | **2,538** | **0** | **0** | **0** | **673** | **52,314** | **21,267** | **13,491** | **127,962** |

- **與 EXP001 已驗證本地資料跨年交叉比對（2024–2025）**：比對 **`2,793`** 筆重疊觀察（含 `2,792` 筆雙有效收盤），**收盤價、成交量、成交金額 `2,793 / 2,793` 完全精確吻合（`0` 不一致）**。
- **證券分類缺失數**：`unknown_classification_symbols_count = 0`。
- **缺主檔列說明（`2017–2020`，`30` 檔 TPEx 歷史下市／併購股）**：包含 `4947` 昂寶-KY、`5317` 凱美、`8287` 英格爾、`1333` 恩得利、`3562` 頂晶科、`3452` 益通等。因直接採用官方 TPEx `dailyQuotes` 全市場日行情，這些歷史下市股皆完整保留於行情與歷史宇宙選樣池內。

---

## 5. 已知資料限制

1. **停牌證據來源限制**：目前免費公開端點缺乏跨 9 年官方逐日停牌歷史歸檔表（`TWTAWU` 僅涵蓋部分期間），因此 `SUSPENDED` 係以「成交量=0、成交值=0、無收盤且買賣揭示價皆空/0」的交易所原始委託簿狀態辨識（`EXCHANGE_TAPE_HALT_NO_BOOK`），未與官方停牌公告逐筆對帳。
2. **TPEx 下市主檔缺口**：TWSE 有官方 `suspendListingCsvAndHtml`（266 檔），但 TPEx 缺乏等效公開批次下市清單，因此 `2017–2020` 有 30 檔已下市 TPEx 證券不在 `security_master` 中；`common_stock` 缺官方 IPO 日期者共 `124` 檔。
3. **產業分類非 PIT**：現行 OpenAPI 產業別為最新快照，未包含歷史產業重新分類生效日。
