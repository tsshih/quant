# EXP002A.5 — Stage B Corporate Action Acquisition Pipeline 規格書

- **日期**：2026-12-24（Asia/Taipei）
- **狀態**：**Pipeline 實作與 Dry-Run 驗證完成（尚未執行正式全量下載、未建立正式 TRI、未執行 EXP002B、零 2026 holdout 行情）**
- **相關模組與產物**：
  - 核心管線：[stage_b_acquisition.py](file:///home/tsshih/mygits/quant/experiments/exp002a_universe/stage_b_acquisition.py)
  - CLI 入口：[stage_b_cli.py](file:///home/tsshih/mygits/quant/experiments/exp002a_universe/stage_b_cli.py)
  - 離線測試：[test_exp002a_5_stage_b_acquisition.py](file:///home/tsshih/mygits/quant/tests/experiments/test_exp002a_5_stage_b_acquisition.py)
  - Dry-run 清單：[stage_b_request_manifest.json](file:///home/tsshih/mygits/quant/outputs/exp002a_5_stage_b/stage_b_request_manifest.json)
  - 實測 Dry-run 報告：[EXP002A_5_DRY_RUN.md](file:///home/tsshih/mygits/quant/docs/experiments/EXP002A_5_DRY_RUN.md)

---

## 1. 下載範圍與 Security Role 契約（整合 EXP002A.4B）

管線直接讀取 [historical_constituent_union.csv](file:///home/tsshih/mygits/quant/outputs/exp002a_2_historical/historical_constituent_union.csv)（強制 `dtype={"symbol": str}`，**絕不 hardcode 成分股數量**），完整保留前導零（如 `"0050"`）與英數字特別股代碼（如 `"2887I"`, `"2883B"`）。

| 角色 (`SecurityRole`) | 目前動態筆數 | `included_in_research_ranking` | 查詢區間 | 說明 |
|---|---:|---|---|---|
| **`UNIVERSE_CONSTITUENT`** | `961`（動態自 CSV） | **`true`** | `2017-01-01`..`2025-12-31` | 84 個月歷史成分股聯集，參與選股、流動性與因子排名 |
| **`BENCHMARK`** | `1`（`"0050"`） | **`false`** | `2017-01-01`..`2025-12-31` | 基準 ETF；排除於普通股排名，不發 `capred` 請求 |
| **`SETTLEMENT_ONLY`**（必修） | `1`（`"2887I"`） | **`false`** | `2025-07-24`..`2025-12-31` | 台新辛特特別股；僅供 `2888` 終端結算估值，**嚴禁進入選股池或任何排名** |
| **必修合計** | **`963` symbols** | — | — | **硬性守衛**：非 `UNIVERSE_CONSTITUENT` 設為 `included_in_research_ranking=true` 時立即拋出 `StageBGuardError` |

### 1.1 必修結算相依（已核對 Stage A 覆蓋）

| 終止標的 | 後繼證券映射 | 轉換比例 / 生效日 | 既有 Stage A 日行情覆蓋 |
|---|---|---|---|
| `2448` 晶電 | `2448 -> 3714`（富采） | `0.5`（`2021-01-06`） | `2448`: `974` 列；`3714`: `1,212` 列（已在 `961` 聯集內） |
| `2888` 新光金 | `2888 -> 2887 + 2887I`（台新新光金 + 台新辛特） | `0.6720 * 2887 + 0.175 * 2887I`（`2025-07-24`） | `2888`: `2,076` 列；`2887`: `2,194` 列（在 `961` 聯集）；**`2887I`: `110 / 110` 交易日（`2025-07-24..2025-12-31`，零缺日、全數 `TRADING`）** |

### 1.2 選配結算相依（預設排除，可透過 `--include-optional-settlement` 啟用）

| 代號 | 父標的 | 查詢區間 | Stage A 列數 / 缺日 | 額外請求數 | 額外原始負載估算 | 額外時間（匿名 / Token） |
|---|---|---|---:|---:|---:|---|
| `2883B` | `2823` 中壽 | `2021-12-30`..`2025-12-31` | `971` / `0` | `+2` | `14 KB` | `+0.4m` / `+0.2m` |
| `3716` | `1701` 中化 | `2024-09-02`..`2025-12-31` | `325` / `0` | `+2` | `14 KB` | `+0.4m` / `+0.2m` |
| `3717` | `6288` 聯嘉 | `2025-08-15`..`2025-12-31` | `94` / `0` | `+2` | `14 KB` | `+0.4m` / `+0.2m` |
| **選配合計** | — | — | **`+1,390` 列** | **`+6` reqs** | **`~0.04 MB` (`42,000 B`)** | **`+1.2m` / `+0.6m`** |

> 預設不納入正式必修範圍（三檔對應父標的於最後入選月底至終止日皆相隔 `55`～`529` 交易日，未跨越持有月前瞻窗口）。

---

## 2. PIT 安全契約（Terminal Evidence vs Revision History）

Manifest 內建不可變 `pit_safety_contract` 欄位：
- [historical_termination_evidence.csv](file:///home/tsshih/mygits/quant/docs/audit/historical_termination_evidence.csv) **僅供事後稽核證據參考**。
- **嚴禁將最終合併條件（如換股比例、現金對價、終止排程）回填套用至初始公告之 `available_at`**。
- 下游終端結算層必須消費具備不可變修訂歷史的資料表（例如 [terminal_event_revisions.csv](file:///home/tsshih/mygits/quant/docs/audit/terminal_event_revisions.csv)，49 列，主鍵 `(event_id, revision, available_at)`）。

---

## 3. 安全防護、儲存隔離與容錯設計

1. **禁止重抓 Stage A 行情**：硬性阻擋含 `MI_INDEX`、`dailyQuotes`、`FMTQIK`、`TaiwanStockPrice`、`tradingStock` 之請求。
2. **禁止 2026 holdout**：任何請求 `start_date` 或 `end_date > 2025-12-31` 立即拋出 `StageBGuardError`。
3. **隔離資料目錄**（`data/exp002a_stage_b/`，絕不觸碰 `./data`、`data/exp002a_historical/`、`outputs/exp002a_2_historical/`）：
   - `manifest/stage_b_request_manifest.json`
   - `raw/<dataset>/<request_id>.json.gz`（atomic write `.tmp` + `os.replace`，保存未修改原始回應位元組）
   - `state/fetch_state.jsonl`（每筆完成即 `flush + fsync`，支援中斷續傳）
   - `state/provider_coverage.json`（對齊 `CoverageStatus`：`COMPLETE` / `FAILED` / `NOT_FETCHED`）
   - `quarantine/`（損毀／SHA-256 不符／schema 漂移快取自動隔離並重抓）
4. **Token 零洩漏保證**：FinMind token 僅從環境變數（預設 `FINMIND_TOKEN`）讀入記憶體並透過 `Authorization: Bearer` header 傳送；**絕不寫入 URL、log、例外訊息、manifest、gzip archive、state JSONL 或 coverage JSON**。
5. **各 Provider 獨立 Rate Limiter**：
   - `twse`：`>= 1.0s` / req（官方批次 `19` reqs）
   - `tpex`：`>= 1.0s` / req（官方批次 `9` reqs）
   - `finmind`：匿名 `300 req/hr`（`12.0s` 間隔） / 免費 Token `600 req/hr`（`6.0s` 間隔）
   - 支援 `HTTP 429` `Retry-After` 冷卻與指數退避（`backoff_base * 2^attempt`，封頂 `max_backoff_seconds`）。
6. **嚴格區分回應狀態 (`RequestStatus`)**：
   - `SUCCEEDED_NON_EMPTY`：合法 JSON + schema + `row_count > 0`
   - `SUCCEEDED_EMPTY`：僅限具權威成功語意之空回應（FinMind `status==200 & "success" in msg & data==[]`；TWSE 官方空結果 `stat`；TPEx 合法 `tables` 空 `data`），記錄 `is_empty_authoritative=True`
   - `FAILED`：HTTP 錯誤、HTML 錯誤頁、截斷／非法 JSON、schema 漂移、非 200 空回應（**絕不誤標為 `SUCCEEDED_EMPTY`**）
   - `NOT_FETCHED`：尚未執行之請求
   - `QUARANTINED`：本地快取驗證失敗已移入 `quarantine/` 待重抓

---

## 4. API 端點與請求清單結構

| Provider | Dataset | Endpoint | 粒度 | 必填請求數 |
|---|---|---|---|---:|
| `twse` | `twse_twt49u` | `https://www.twse.com.tw/rwd/zh/exRight/TWT49U` | 1 req/年（2017–2025） | `9` |
| `twse` | `twse_twtauu` | `https://www.twse.com.tw/rwd/zh/reducation/TWTAUU` | 1 req/年（2017–2025） | `9` |
| `twse` | `twse_twtb8u` | `https://www.twse.com.tw/rwd/zh/change/TWTB8U` | 1 req（2017–2025） | `1` |
| `tpex` | `tpex_exdailyq` | `https://www.tpex.org.tw/web/stock/exright/dailyquo/exDailyQ_result.php` | 1 req/年（民國年 `d`/`ed`） | `9` |
| `finmind` | `finmind_split` | `https://api.finmindtrade.com/api/v4/data` (`TaiwanStockSplitPrice`) | 1 req（全市場 2017–2025） | `1` |
| `finmind` | `finmind_dividend` | `https://api.finmindtrade.com/api/v4/data` (`TaiwanStockDividend`) | 1 req/檔（`961 + 0050 + 2887I`） | `963` |
| `finmind` | `finmind_capred` | `https://api.finmindtrade.com/api/v4/data` (`TaiwanStockCapitalReductionReferencePrice`) | 1 req/檔（`961 + 2887I`） | `962` |
| **總計** | — | — | — | **`1,954`** |

---

## 5. CLI 使用範例

```bash
# 1. Dry-run（僅產生 manifest 與資源估算，0 次 HTTP 請求）
./venv/bin/uv run python -m experiments.exp002a_universe.stage_b_cli dry-run \
  --union-csv outputs/exp002a_2_historical/historical_constituent_union.csv \
  --stage-a-dir data/exp002a_historical/processed \
  --stage-b-dir data/exp002a_stage_b \
  --output-dir outputs/exp002a_5_stage_b

# （選配：納入 2883B, 3716, 3717 時加上 --include-optional-settlement）

# 2. Start（正式獲准後啟動；token 由環境變數 FINMIND_TOKEN 讀取）
FINMIND_TOKEN="<your_token>" ./venv/bin/uv run python -m experiments.exp002a_universe.stage_b_cli start \
  --stage-b-dir data/exp002a_stage_b \
  --output-dir outputs/exp002a_5_stage_b

# 3. Resume（中斷後安全續傳，自動重用通過 SHA-256 驗證之 gzip 快取）
FINMIND_TOKEN="<your_token>" ./venv/bin/uv run python -m experiments.exp002a_universe.stage_b_cli resume \
  --stage-b-dir data/exp002a_stage_b \
  --output-dir outputs/exp002a_5_stage_b

# 4. Status（離線查詢下載進度、各狀態計數、磁碟佔用）
./venv/bin/uv run python -m experiments.exp002a_universe.stage_b_cli status \
  --stage-b-dir data/exp002a_stage_b

# 5. Validate（離線稽核 manifest 唯一性、2026/Stage A 守衛、角色隔離、SHA-256 與 token 衛生）
./venv/bin/uv run python -m experiments.exp002a_universe.stage_b_cli validate \
  --stage-b-dir data/exp002a_stage_b
```
