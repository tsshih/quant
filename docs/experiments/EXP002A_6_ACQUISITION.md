# EXP002A.6 — Stage B Production Data Acquisition 完成報告

- **完成時間**：`2026-12-28T17:19:42+08:00`（Asia/Taipei）
- **授權範圍**：Stage B 公司行動原始資料全量取得（`2017-01-01`..`2025-12-31`，`963` symbols / **`1,954` requests**）
- **嚴格邊界**：未執行正式 TRI 全量建構、未執行 EXP002B 因子研究、零 2026 holdout 行情、Stage A（`data/exp002a_historical/`）完全唯讀未修改、零輸出／儲存 Token。
- **結構化產物**：
  - [stage_b_acquisition_summary.json](file:///home/tsshih/mygits/quant/outputs/exp002a_6_stage_b/stage_b_acquisition_summary.json)
  - [stage_b_coverage_summary.csv](file:///home/tsshih/mygits/quant/outputs/exp002a_6_stage_b/stage_b_coverage_summary.csv)（`1,954` 列）
  - [stage_b_failed_requests.csv](file:///home/tsshih/mygits/quant/outputs/exp002a_6_stage_b/stage_b_failed_requests.csv)（`0` 列）
  - [stage_b_event_inventory.csv](file:///home/tsshih/mygits/quant/outputs/exp002a_6_stage_b/stage_b_event_inventory.csv)（`1,954` 列，共 `25,244` 筆原始公司事件紀錄）
  - [stage_a_baseline_fingerprint.json](file:///home/tsshih/mygits/quant/outputs/exp002a_6_stage_b/stage_a_baseline_fingerprint.json)

---

## 1. Preflight 檢查結果

| 檢查項目 | 實測結果 | 狀態 |
|---|---|---|
| Manifest 證券數 | `961` `UNIVERSE_CONSTITUENT` + `1` `BENCHMARK` (`"0050"`) + `1` `SETTLEMENT_ONLY` (`"2887I"`) ＝ **`963`** | **PASS** |
| Manifest 請求數 | **`1,954`**（`unique_request_ids=1954`, `unique_dedup_keys=1954`） | **PASS** |
| 日期邊界 | `2017-01-01`..`2025-12-31`（零 2026 holdout 請求） | **PASS** |
| 禁止重抓 Stage A OHLC | 硬性守衛通過（`0` 個 `MI_INDEX`/`dailyQuotes`/`FMTQIK`/`TaiwanStockPrice` 請求） | **PASS** |
| 磁碟可用空間 | `877 GB` 可用（`/` 使用率 `9%`） | **PASS** |
| FinMind 認證模式 | **`anonymous`**（`FINMIND_TOKEN` 未設定，`.env` 不存在；限速 `300 req/hr`） | **OK** |
| Stage A 基線指紋 | `4,505` raw files（`667,255,784` bytes）、`12` processed parquet files 已快照存檔 | **PASS** |

---

## 2. Live Provider Smoke Test（全快取重用，零重複下載）

- **TWSE / TPEx 官方批次煙霧測試**（`4` reqs，`2.38s`）：`twse_twt49u_2024`、`twse_twtauu_2024`、`twse_twtb8u_2017_2025`、`tpex_exdailyq_2024` — **`4 / 4` `SUCCEEDED_NON_EMPTY`、`0` failed**。
- **FinMind 煙霧測試**（`12` reqs，`132.35s`）：`finmind_split_2017_2025`（含 `25` 筆、`0050` `2025-06-18` 1:4 分割 `188.65 -> 47.16`）、`finmind_dividend_{2330,0050,2888,2887I,2448,3481}`、`finmind_capred_{2330,2888,2887I,2448,3481}` — **`12 / 12` 成功（`7` non-empty、`5` authoritative empty、`0` failed）**。
- **Cache Hit 重用驗證**：TWSE/TPEx 正式階段重用 **`4 / 4`**；FinMind 正式背景佇列重用 **`12 / 12`**（合計 **`16 / 16` smoke test 100% 命中快取，零重複下載**）。

---

## 3. 全量 Stage B 下載最終統計（`100.00%` 完成）

| Provider | 總請求 | 已完成 | 剩餘 | `SUCCEEDED_NON_EMPTY` | `SUCCEEDED_EMPTY` | `FAILED` | `QUARANTINED` | 狀態 |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| **`twse`** | `19` | **`19`** | `0` | `19` | `0` | `0` | `0` | **100% 完成** |
| **`tpex`** | `9` | **`9`** | `0` | `9` | `0` | `0` | `0` | **100% 完成** |
| **`finmind`** | `1,926` | **`1,926`** | `0` | `1,088` | `838` | `0` | `0` | **100% 完成** |
| **合計** | **`1,954`** | **`1,954`** | **`0`** | **`1,116`** | **`838`** | **`0`** | **`0`** | **`100.00%` PASS** |

### 3.1 實測下載耗時、傳輸量、磁碟佔用與重試統計

| 指標 | 實測數值 | 備註 |
|---|---|---|
| TWSE + TPEx 官方批次耗時 | `2.38s`（smoke）＋ `31.12s`（剩餘 24 筆） | `cache_reused = 4` |
| FinMind 煙霧測試耗時 | `132.35s`（`12` 筆） | 匿名 `300 req/hr` |
| FinMind 主佇列耗時 | **`23,088.08s`（`6h 24m 48s`）** | `1,914` executed + `12` reused；`rate_limiter_wait = 22,261.136s` |
| 跨日總觀測 wall span | `355,112.28s` | 含 `2026-12-24`～`2026-12-28` 系統休眠／暫停間隔；實際程序於喚醒後自動無縫完成 |
| 實際傳輸未壓縮原始資料 | **`9,374,898` bytes（`9.375 MB` / `8.941 MiB`）** | 比 dry-run 估算 `16.82 MB` 更精簡 |
| 實際 gzip 磁碟佔用 | **`1,462,037` bytes（`1.462 MB` / `1.394 MiB`）** | 實測壓縮比 **`0.1560`** |
| API 嘗試總數 / 重試請求數 | **`1,958` attempts / `4` retries** | `finmind_dividend_{6156,6283,6284,6806}` 第 2 次皆成功（`HTTP 200`） |
| 離線 `stage_b_cli validate` | **`valid: true`** | **`1,954 / 1,954`** 快取檔通過 gzip + SHA-256 + schema，`0` corrupt、`0` errors |
| Stage A 完整性檢核 | **`unchanged: true`** | `4,505` raw files / `667,255,784` bytes / `12` parquets，`0` mismatches |

---

## 4. 三項最終就緒判定

| 驗收面向 | 最終判定 | 判定依據 |
|---|---|---|
| **1. Raw acquisition readiness** | **GO** | `1,954 / 1,954`（`100.00%`）完成；`0` failed、`0` quarantined、`0` corrupt、`0` SHA-256 mismatch、`0` schema drift、`0` 2026 紀錄；`0050` 與 `2887I` 完整保留；Stage A 100% 未變更。 |
| **2. Corporate action normalization readiness** | **GO** | 全部 7 種 dataset 共 `25,244` 筆真實原始紀錄皆通過 schema 驗證，且已完整區分 `1,116` non-empty 與 `838` 權威空回應；下一步可進入正規化、跨源去重與 `TWSE TWTB8U` 歷史面額變更交叉檢核（`AUDIT-1.2B-FINAL-001`）。 |
| **3. TRI construction readiness** | **CONDITIONAL GO** | Raw 取得已 100% 就緒；啟動正式全量 TRI 建構前仍須完成：(1) 公司行動正規化與 `DataCoverage` 寫入；(2) 依 `EXP002A.3` 契約審核 8 檔存續合併主體（`2887, 2327, 2883, 2890, 2375, 4958, 6271, 2363`）之 `MERGER` / `identity_continuity_verified`；(3) 維持原股與新設投控（`3714/3715/3716/3717`）及 `2887I` 嚴格獨立不串接。 |
