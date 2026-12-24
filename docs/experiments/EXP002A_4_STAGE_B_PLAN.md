# EXP002A.4 — Stage B Corporate Action Acquisition Plan（更新版：動態實測列數與單位分離）

> **狀態**：**規劃更新完成，尚未執行 Stage B**（依指示停於 Stage B 之前；未下載 2026 holdout）。
> **資料來源**：EXP002A.4 離線重建後之 [historical_constituent_union.csv](file:///home/tsshih/mygits/quant/outputs/exp002a_2_historical/historical_constituent_union.csv)、[stage_b_acquisition_plan.json](file:///home/tsshih/mygits/quant/outputs/exp002a_2_historical/stage_b_acquisition_plan.json) 與 [resource_estimate.json](file:///home/tsshih/mygits/quant/outputs/exp002a_2_historical/resource_estimate.json)。

---

## 1. Before / After：Stage B 資源估算修正（`AUDIT-EXP002A2-004`）

| 項目 | EXP002A.2 舊版 | **EXP002A.4 動態實測版** | 差異 / 修正說明 |
|---|---:|---:|---|
| 歷史成分股聯集（不含 `0050`） | `961` 檔 | **`961` 檔**（動態產生） | 嚴格版與替代版完全一致 |
| 含基準 `0050` 標的總數 | `962` 檔 | **`962` 檔**（動態產生） | 保留前導零 `"0050"` |
| `stage_b_union_total_return_rows` | `1,728,915`（`* 0.82` 粗估） | **`1,989,473`**（`measured_stage_a_union_daily_prices`） | **`+260,558` 列（`+15.07%`）**；平均覆蓋率 **`94.26%`** |
| ┗ 其中 961 檔普通股列數 | — | `1,987,284` | 與獨立稽核漏讀 `0050` 所得數值完全吻合 |
| ┗ 其中 `0050` 基準列數 | — | `2,189` | `2025-06-11..06-17` 4 拆 1 停牌自然缺 5 列 |
| 單位混用問題 | `*_mb` 實為 MiB，文件混寫 MB | **明確分離 `MB/GB` (SI) 與 `MiB/GiB` (IEC)** | 同步分離 `measured/estimated`、`raw/processed/derived`、`network/disk` |

---

## 2. 儲存空間與網路傳輸明細（區分十進位 / 二進位、實測 / 估算、層級）

| 項目 | 層級 (`layer`) | 屬性 | 類別 (`classification`) | 精確 Bytes | 十進位 MB (SI) | 二進位 MiB (IEC) | 十進位 GB / 二進位 GiB |
|---|---|---|---|---:|---:|---:|---|
| Stage A 原始未壓縮負載 | `raw` | 網路傳輸 / 未壓縮負載 | **`measured`** | `2,881,925,700` | `2,881.93 MB` | `2,748.42 MiB` | `2.8819 GB` / `2.6840 GiB` |
| Stage A 原始 gzip 歸檔 | `raw` | 磁碟佔用 | **`measured`** | `665,460,472` | `665.46 MB` | `634.63 MiB` | `0.6655 GB` / `0.6198 GiB` |
| Stage A processed 日行情 Parquet | `processed` | 磁碟佔用 | **`measured`** | `99,766,989` | `99.77 MB` | `95.15 MiB` | `0.0998 GB` / `0.0929 GiB` |
| Stage B 原始未壓縮負載 | `raw` | 網路傳輸 / 未壓縮負載 | **`estimated`** | `20,000,000` | `20.00 MB` | `19.07 MiB` | `0.0200 GB` / `0.0186 GiB` |
| Stage B 原始 gzip 歸檔 | `raw` | 磁碟佔用 | **`estimated`** | `4,000,000` | `4.00 MB` | `3.81 MiB` | `0.0040 GB` / `0.0037 GiB` |
| Stage B derived TRI Parquet | `derived` | 磁碟佔用（`1,989,473 × 96B`） | **`estimated`** | `190,989,408` | `190.99 MB` | `182.14 MiB` | `0.1910 GB` / `0.1779 GiB` |
| Stage B processed 公司事件 Parquet | `processed` | 磁碟佔用 | **`estimated`** | `25,000,000` | `25.00 MB` | `23.84 MiB` | `0.0250 GB` / `0.0233 GiB` |
| **A+B 總未壓縮負載（合計）** | `raw` | 網路傳輸 / 未壓縮負載 | **`estimated_composite`** | `2,901,925,700` | `2,901.93 MB` | `2,767.49 MiB` | `2.9019 GB` / `2.7026 GiB` |
| **A+B 建議磁碟總空間（含 gzip raw）** | `raw+processed+derived` | 磁碟佔用 | **`estimated_composite`** | `985,216,869` | **`985.22 MB`** | **`939.58 MiB`** | **`0.9852 GB` / `0.9176 GiB`** |

> 註：`resource_estimate.json` 中既有的舊版 `storage_requirements_mb` 欄位為向後相容保留（數值為二進位 MiB），並已加上 `note_unit` 明示；所有新報表與規劃皆以 `storage_and_transfer_breakdown` 為準。

---

## 3. Stage B API 請求數與耗時估算（無重複 OHLC 下載）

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

| 選項 | 成本 | 預估耗時 | 建議磁碟空間（A+B） | 備註 |
|---|---:|---:|---:|---|
| **A：全免費匿名**（`300 req/hr`） | `$0` | `~6.4 小時`（`385.5 min`） | `985.22 MB` / `939.58 MiB` | 無須帳號，支援斷點續傳 |
| **B：免費註冊 Token（建議）**（`600 req/hr`） | `$0` | `~3.2 小時`（`193.1 min`） | `985.22 MB` / `939.58 MiB` | 速度加倍；token 嚴禁寫入程式/log |
| **C：商業 PIT 資料庫（僅評估）** | 商業授權 | — | — | 暫緩評估 |

---

## 4. Stage B 執行前先決條件狀態

1. **EXP002A.3 Segmented TRI 修復**：**DONE**（5 項 `AUDIT-EXP002A1-001`..`005` 已修復並通過獨立稽核）。
2. **EXP002A.4 Historical Universe PIT 修復**：**DONE**（`AUDIT-EXP002A2-001`..`005` 已完成修復與離線重建對帳）。
3. **待 Stage B 執行階段落實事項**：
   - 為 962 檔標的寫入完整 `DataCoverage` 清單（`2017-01-01`～`2025-12-31`，嚴格區分權威空陣列回應與未抓取）。
   - 依 `TWTB8U` 完成歷史面額變更交叉驗證（`AUDIT-1.2B-FINAL-001`）。
   - 針對 `24` 檔歷史下市／提前終止證券（含 `2448` 晶電、`2888` 新光金 2 檔持有月中途終止股與 `9` 檔無官方下市表之 TPEx 標的）明定終端結算與 `MERGER` 處置規則。
   - 若未來獨立稽核腳本要對齊 `962` 檔總列數，`tests/audit/exp002a/test_exp002a_2_historical_audit.py` 的 `pd.read_csv()` 應加上 `dtype={"symbol": str}` 以保留 `"0050"` 前導零（本輪依規則未修改 `tests/audit/*`）。
