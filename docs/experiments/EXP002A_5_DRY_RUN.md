# EXP002A.5 — Stage B Acquisition Dry-Run 實測報告

- **執行日期**：2026-12-24（Asia/Taipei）
- **模式**：**100% 離線 `DRY_RUN`（`http_requests_executed = 0`）**
- **嚴格邊界**：未執行正式全量下載、未建立正式 TRI、未執行 EXP002B、零 2026 holdout 行情
- **產出清單**：
  - [outputs/exp002a_5_stage_b/stage_b_request_manifest.json](file:///home/tsshih/mygits/quant/outputs/exp002a_5_stage_b/stage_b_request_manifest.json)
  - [data/exp002a_stage_b/manifest/stage_b_request_manifest.json](file:///home/tsshih/mygits/quant/data/exp002a_stage_b/manifest/stage_b_request_manifest.json)
  - [data/exp002a_stage_b/state/provider_coverage.json](file:///home/tsshih/mygits/quant/data/exp002a_stage_b/state/provider_coverage.json)

---

## 1. Dry-Run 執行摘要

| 項目 | 實測結果 |
|---|---|
| `http_requests_executed` | **`0`** |
| `finmind_auth_mode` | `anonymous`（執行時亦可透過 `FINMIND_TOKEN` 切換為 `token` 模式） |
| 總必填證券數 | **`963` symbols**（動態讀取，無 hardcode） |
| ┗ `UNIVERSE_CONSTITUENT` | **`961`**（`included_in_research_ranking=true`） |
| ┗ `BENCHMARK` | **`1`**（`"0050"`，`included_in_research_ranking=false`） |
| ┗ `SETTLEMENT_ONLY`（必修） | **`1`**（`"2887I"`，`2025-07-24..2025-12-31`，`included_in_research_ranking=false`） |
| 總必填 API 請求數 | **`1,954`**（`duplicates_dropped = 0`，`unique_request_ids = 1,954`，`unique_dedup_keys = 1,954`） |
| ┗ 官方批次（TWSE `19` + TPEx `9`） | **`28`** |
| ┗ FinMind（`split` `1` + `dividend` `963` + `capred` `962`） | **`1,926`** |
| `cache_hits` / `pending_requests` | `0` / `1,954` |
| `validate` 結果 | **`valid: true`**（`errors: []`） |

---

## 2. 結算相依與 Stage A 覆蓋核對

| 類別 | 標的 | 角色 / 父標的 | 查詢區間 | Stage A 列數 | 缺失交易日 |
|---|---|---|---|---:|---:|
| 必修 | `2448` | `UNIVERSE_CONSTITUENT` | `2017-01-01..2025-12-31` | `974` | `1,220`（`2021-01-06` 合併終止後自然缺列） |
| 必修 | `3714` | `UNIVERSE_CONSTITUENT`（承接 `2448`） | `2017-01-01..2025-12-31` | `1,212` | `982`（`2021-01-06` 掛牌前自然缺列） |
| 必修 | `2888` | `UNIVERSE_CONSTITUENT` | `2017-01-01..2025-12-31` | `2,076` | `118`（`2025-07-24` 合併終止後自然缺列） |
| 必修 | `2887` | `UNIVERSE_CONSTITUENT`（承接 `2888`） | `2017-01-01..2025-12-31` | `2,194` | **`0`** |
| **必修** | **`2887I`** | **`SETTLEMENT_ONLY`（`2888`）** | **`2025-07-24..2025-12-31`** | **`110`** | **`0`**（全數 `TRADING`） |
| 選配 | `2883B` | `SETTLEMENT_ONLY`（`2823`） | `2021-12-30..2025-12-31` | `971` | `0` |
| 選配 | `3716` | `SETTLEMENT_ONLY`（`1701`） | `2024-09-02..2025-12-31` | `325` | `0` |
| 選配 | `3717` | `SETTLEMENT_ONLY`（`6288`） | `2025-08-15..2025-12-31` | `94` | `0` |

- **必填 `963` 檔 Stage A 總列數**：**`1,989,583`**（`1,987,284` 普通股 ＋ `2,189` `0050` ＋ `110` `2887I`）。
- **選配 `3` 檔額外 Stage A 列數**：`+1,390` 列（合計 `1,990,973` 列）；額外 `+6` 個 FinMind 請求（匿名 `+1.2 min` / Token `+0.6 min`，額外原始負載估算 `~0.04 MB`）。

---

## 3. 儲存空間、網路傳輸與耗時估算（區分 SI / IEC、層級）

| 項目 | 層級 | 屬性 | 類別 | Bytes | 十進位 MB (SI) | 二進位 MiB (IEC) | 十進位 GB / 二進位 GiB |
|---|---|---|---|---:|---:|---:|---|
| Stage B 原始未壓縮負載 | `raw` | 網路傳輸 / 未壓縮負載 | `estimated` | `16,816,000` | `16.82 MB` | `16.04 MiB` | `0.0168 GB` / `0.0157 GiB` |
| Stage B 原始 gzip 歸檔 | `raw` | 磁碟佔用 | `estimated` | `3,363,200` | `3.36 MB` | `3.21 MiB` | `0.0034 GB` / `0.0031 GiB` |
| Stage B 公司行動 Parquet | `processed` | 磁碟佔用 | `estimated` | `25,000,000` | `25.00 MB` | `23.84 MiB` | `0.0250 GB` / `0.0233 GiB` |
| Stage B 衍生 TRI Parquet（`1,989,583 × 96B`） | `derived` | 磁碟佔用 | `estimated` | `190,999,968` | `191.00 MB` | `182.15 MiB` | `0.1910 GB` / `0.1779 GiB` |
| **Stage B 磁碟小計** | `raw+proc+derived` | 磁碟佔用 | `estimated` | `219,363,168` | **`219.36 MB`** | **`209.20 MiB`** | `0.2194 GB` / `0.2043 GiB` |

### Rate Limit 與下載耗時估算

| Provider / 模式 | 限速規則 | 請求數 | 預估耗時 |
|---|---|---:|---|
| `twse` | `>= 1.0s` / req | `19` | `~0.47 min` |
| `tpex` | `>= 1.0s` / req | `9` | `~0.23 min` |
| **`finmind` 匿名** | `300 req/hr`（`12.0s` 間隔） | `1,926` | **Stage B 全程約 `385.9 min`（`6.43 小時`）** |
| **`finmind` 免費 Token（建議）** | `600 req/hr`（`6.0s` 間隔） | `1,926` | **Stage B 全程約 `193.3 min`（`3.22 小時`）** |

> 註：加上 `+6` 個選配請求時，總計 `1,960` 次請求（匿名 `~6.45 小時` / Token `~3.23 小時`）。

---

## 4. `status` 與 `validate` 離線實測輸出

- **`stage_b_cli status`**：
  - `initialized: true`、`total_requests: 1954`、`completed_requests: 0`、`remaining_requests: 1954`、`completion_pct: 0.0`
  - `by_status`: `NOT_FETCHED: 1954`, `SUCCEEDED_NON_EMPTY: 0`, `SUCCEEDED_EMPTY: 0`, `FAILED: 0`, `QUARANTINED: 0`
  - `archived_raw_bytes: 0`、`archived_gzip_disk_bytes: 0`
- **`stage_b_cli validate`**：
  - `valid: true`、`manifest_request_count: 1954`、`unique_request_ids: 1954`、`unique_dedup_keys: 1954`、`verified_cached_files: 0`、`corrupt_cached_files: 0`、`errors: []`
- **Mock 與 Failure Recovery 測試（[test_exp002a_5_stage_b_acquisition.py](file:///home/tsshih/mygits/quant/tests/experiments/test_exp002a_5_stage_b_acquisition.py)）**：
  - 涵蓋動態範圍／前導零／角色隔離、Stage A 與 2026 守衛、重複請求去重、獨立 rate limiter、HTTP 429 `Retry-After` 與指數退避、中斷（`KeyboardInterrupt`）與安全續傳快取重用、無效 JSON／HTML／截斷回應／schema 漂移、非 200 空回應 vs 權威空回應區分、損毀 gzip 自動隔離與重抓、Token 零洩漏與全套 CLI 子命令（實際測試結果見最終總結）。

---

## 5. 放行前建議

1. 待 Session B 確認 **EXP002A.5 Dry-Run 與 `stage_b_request_manifest.json`**（`963` symbols / `1,954` reqs / `2887I` 涵蓋 `2025-07-24..2025-12-31`）無誤後，方啟動正式 Stage B 下載（建議搭配免費 `FINMIND_TOKEN` 以縮短至 `~3.22h`）。
2. 下游建置 TRI 與終端結算時，須嚴格遵守 [EXP002A_4B_TERMINAL_SPEC.md](file:///home/tsshih/mygits/quant/docs/audit/EXP002A_4B_TERMINAL_SPEC.md) 與版本化 [terminal_event_revisions.csv](file:///home/tsshih/mygits/quant/docs/audit/terminal_event_revisions.csv)，並維持 `2887I` 與 `0050` 嚴格隔離於普通股排名之外。
