# EXP002A.2 — Stage B Corporate Action Acquisition Plan（基於實際 84 個月聯集）

> **狀態**：**規劃完成，尚未執行 Stage B**（依指示停於 Stage B 之前）。
> **資料來源**：實際 84 個月歷史宇宙（`2019-01`～`2025-12`），見 [historical_constituent_union.csv](../../outputs/exp002a_2_historical/historical_constituent_union.csv)、[stage_b_acquisition_plan.json](../../outputs/exp002a_2_historical/stage_b_acquisition_plan.json) 與 [resource_estimate.json](../../outputs/exp002a_2_historical/resource_estimate.json)。

---

## 1. Pilot 推估 vs 實際 84 個月聯集修正

| 項目 | EXP002A Pilot 推估 | **EXP002A.2 實測值** | 差異 |
|---|---:|---:|---|
| 歷史成分股聯集（不含 0050） | `340` ～ `480` 檔（中位數 `410`） | **`961` 檔** | **約 2.3× 擴大**（月均換手率 `19.89%`） |
| 含基準 `0050` 標的總數 | `411` 檔 | **`962` 檔** | — |
| 含 TWSE 下市 / TPEx 提前終止 | 未量化 | **`15` TWSE + `9` TPEx = `24` 檔** | 須保留並處理下市終端規則 |
| Stage A 總交易日 | 推估 `2,192` | **`2,194`**（暖機 `493` + 研究 `1,701`） | 已 100% 完成 |
| Stage A raw 未壓縮 / gzip 磁碟 | 推估 `~3.2 GB` / `~0.50 GB` | **`2.88 GB` / `665.5 MB`** | 實測壓縮比 `0.2309` |
| Stage A processed Parquet | 推估 `~220 MB` | **`95.1 MiB`**（`22.54 bytes/row`） | 比預期更精簡 |

---

## 2. Stage B 請求數與時長估算（無重複 OHLC 下載）

因為 Stage A 已完整取得 `2017-01-03`～`2025-12-31` 全市場原始 OHLCV，Stage B **完全不需重抓日行情**，只需針對 `961 + 1 (0050) = 962` 檔聯集補齊公司事件與覆蓋紀錄（`2017-01-01`～`2025-12-31`，涵蓋完整 warm-up、持有期間與退場窗口）：

| 資料集 | 來源 / 端點 | 粒度 | 預估請求數 | 認證需求 |
|---|---|---|---:|---|
| TWSE 除權息歷史 | `TWSE TWT49U` | 1 req/年（全上市） | `9` | 免 |
| TWSE 減資歷史 | `TWSE TWTAUU` | 1 req/年（全上市） | `9` | 免 |
| TWSE 面額變更歷史 | `TWSE TWTB8U` | 1 req（2017–2025） | `1` | 免 |
| TPEx 除權息歷史 | `TPEx exDailyQ_result.php` | 1 req/年（全上櫃） | `9` | 免 |
| **官方批次小計** | — | — | **`28`** | 免 |
| 股票分割（全市場） | `FinMind TaiwanStockSplitPrice` | 1 req（2017–2025） | `1` | 免 |
| 現金／股票股利與增資 | `FinMind TaiwanStockDividend` | 1 req/檔（`961 + 0050`） | `962` | 免（限速） |
| 減資參考價 | `FinMind TaiwanStockCapitalReductionReferencePrice` | 1 req/檔（`961`） | `961` | 免（限速） |
| **FinMind 小計** | — | — | **`1,924`** | 免 / 免費註冊 token |
| **Stage B 總計** | — | — | **`1,952`** | — |

### 執行選項比較

| 選項 | 成本 | Stage B 預估時間 | 預估總磁碟（A+B） | 備註 |
|---|---:|---:|---:|---|
| **A：全免費匿名**（FinMind `300 req/hr`） | `$0` | **`~6.4 小時`**（`385.5 min`） | `~916 MiB` | 無須帳號，支援斷點續傳 |
| **B：免費註冊 Token（建議）**（FinMind `600 req/hr`） | `$0` | **`~3.2 小時`**（`193.1 min`） | `~916 MiB` | 速度加倍；token 不寫入程式/log |
| **C：商業 PIT 資料庫（僅評估）** | 商業授權 | — | — | 除非實證顯示缺口嚴重影響結論，暫緩評估 |

---

## 3. 儲存與風險控管要點

- **預估 Stage B 新增空間**：
  - 聯集 `total_return_prices` 約 `1,728,915` 列（約 `158 MiB`）+ 公司事件與覆蓋紀錄約 `24 MiB` = **`~182 MiB`**。
  - A + B 合計（含原始 gzip raw 歸檔 `~638 MiB` + processed Parquet `~277 MiB`）：**`~916 MiB`**（不足 1 GB）。
- **覆蓋率與斷點設計（不可跳過）**：
  - 每檔成分股須寫入 `DataCoverage` 清單，涵蓋 `2017-01-01`～`2025-12-31`（確認空陣列回應 vs 未抓取）。
  - 針對 `24` 檔歷史下市／終止掛牌證券，確認最後交易日與下市／併購事件，避免 `UNSUPPORTED_CORPORATE_ACTION` 或 `UNVERIFIED_CORPORATE_ACTIONS` 悄悄污染動能因子或前瞻報酬。
  - 在執行 Stage B 之前，應先確認 Session B 對 **EXP002A.1 `tri_segment_id` 獨立稽核**（5 個舊版契約測試與新增 segment 稽核測試）之最終結論，確保 Stage B 建立在已簽核的 TRI segment 契約之上。
