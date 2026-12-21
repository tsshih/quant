# TWQuant V0.1 獨立技術與金融資料稽核報告（P0 & P1）

- **稽核角色**：獨立資深量化開發者、軟體架構師與金融資料工程師
- **稽核日期**：2026-12-21
- **稽核基準**：[SPEC.md](file:///home/tsshih/mygits/quant/SPEC.md)、[ARCHITECTURE.md](file:///home/tsshih/mygits/quant/ARCHITECTURE.md)、[PROGRESS.md](file:///home/tsshih/mygits/quant/PROGRESS.md)、[README.md](file:///home/tsshih/mygits/quant/README.md) 與實際程式碼／測試
- **稽核原則**：不修改任何生產程式碼、不降低驗收標準、不虛構資料或統計；嚴格區分「合成資料驗證（Synthetic）」與「真實市場資料驗證（Real Market）」。
- **關聯交付物**：
  - 資料集清冊：[docs/audit/DATA_INVENTORY.md](file:///home/tsshih/mygits/quant/docs/audit/DATA_INVENTORY.md)
  - 缺陷追蹤清單（19 項）：[docs/audit/ISSUES.md](file:///home/tsshih/mygits/quant/docs/audit/ISSUES.md)
  - 獨立稽核測試套件：[tests/audit/](file:///home/tsshih/mygits/quant/tests/audit)

---

## 0. 執行摘要與最終放行決策

### 最終決策：**NO GO（不建議進入 Phase 2）**

**結論理由**：
- **P0 基礎工程品質良好（大致 PASS，少數防前視守衛與介面缺口須修補）**：模組分層清晰、無循環依賴、領域物件與外部供應商完全解耦、Pydantic v2 設定驗證嚴格且離線測試乾淨。
- **P1 宣告完成但實質未達標（存在 6 項 P0 致命缺陷與 8 項 P1 高嚴重度阻塞）**：
  1. **防前視洩漏漏洞（P0）**：`PointInTimeDataLoader` 在歷史查詢時直接將未來下市日期 `delisting_date` 暴露於 `view.security_master` 與 `snapshot.bars`（`ISSUE-001`）；`MarketDataView` 完全未檢查 `security_master` 未來日期（`ISSUE-002`）；`MarketSnapshot` 完全未檢查 `bars` 未來日期與 `available_at`（`ISSUE-003`）。
  2. **時區與主檔資料毀損（P0）**：`normalize_dataframe_types()` 將 naive `datetime` 靜默視為 UTC 並偏移 **+8 小時**（`ISSUE-004`）；`FinMindProvider._parse_security_master()` 將資料更新日誤當 IPO `listing_date`、將 `0050` ETF 誤標為 `common_stock`，且 `available_at=NaT` 導致 PIT Loader 回傳 0 筆（`ISSUE-005`）。
  3. **零真實市場資料驗證且缺少核心 P1 資料集（P0）**：本機 `./data` 不存在，無任何真實行情落地與官方（TWSE/TPEx/MOPS）交叉比對；月營收（`revenue_yoy`）、資產負債表（`ROE`）、含權息總報酬（含 `0050` 含息）、股票股利／分割／減資／下市、漲跌停價與交易日曆下載皆未實作（`ISSUE-006`）。
  4. **直接阻塞 Phase 2 的介面合約缺口（P1）**：`MarketDataView` 未暴露 `valuations`（阻塞 P2 `PE`/`PB` 因子，`ISSUE-008`）；`UniverseFilter.apply(snapshot: MarketSnapshot)` 僅接收單日快照，無法計算 `min_avg_turnover`（20 日均成交金額）與 `min_listing_days`（252 日）（`ISSUE-007`）；`lookback_days` 在非交易日／盤中少回傳交易日（`ISSUE-010`）。

---

## 1. SPEC.md 需求逐項驗收矩陣

> 嚴格區分 **合成資料驗證（Synthetic）** 與 **真實市場資料驗證（Real Market）**。

| 階段 | SPEC.md 需求項目 | 驗證方式 | 狀態 | 說明與證據 |
|---|---|---|---|---|
| **P0** | Linux/WSL、Python 3.11+、`uv`、`pyproject.toml`、`src/twquant`、`pytest`、Ruff、保留 `uv.lock` | 實際環境執行 | **PASS** | Python 3.12.3、`uv 0.14.0`、`uv sync` / `ruff check` / `ruff format --check` 通過（唯 `CLAUDE.md` 與 `uv` 環境指引有次要警告 `ISSUE-019`）。 |
| **P0** | `configs/default.yaml` 符合第 5 節預設值、`load_config(path) -> AppConfig` 嚴格拒絕未知欄位與不合理參數 | 單元測試（離線） | **PASS** | `tests/unit/test_config.py` 26 項測試全數通過；涵蓋各層 `extra="forbid"`、權重總和不靜默修正、日期順序、`exit_rank >= top_k`、`top_k <= max_positions`、`execution.price == "next_open"`。 |
| **P0** | 具型別領域物件（`MarketSnapshot`, `MarketDataView`, `Position`, `PortfolioState`, `Order`, `Fill`, `BacktestResult`）、時間分離與無共享可變預設 | 單元＋獨立稽核測試（Synthetic） | **PARTIAL** | `Order`/`Fill`/`Position`/`PortfolioState`/`BacktestResult` 時間與財務不變量嚴謹；但 `MarketDataView` 未驗 `security_master` 且未隔離 DataFrame 突變（`ISSUE-002`），`MarketSnapshot` 未驗 `bars` 日期／可用時間（`ISSUE-003`）。 |
| **P0** | 第 4 節 Protocol 介面邊界定義、無空目錄或假 CLI | 靜態分析＋測試 | **PARTIAL** | 18 個 Protocol 完整定義、無空目錄與假 CLI；但 `UniverseFilter.apply(snapshot)` 與 P2 20 日均量需求不相容（`ISSUE-007`），`DataStorage` Protocol 與 P1 具體儲存類別脫節（`ISSUE-016`）。 |
| **P0** | 固定 seed 合成行情（≥5 檔、≥20 日，含停牌、跳空、配息、延後公告） | 合成資料驗證（Synthetic） | **PARTIAL** | 重現性與停牌／跳空／配息／延後公告皆成立；但 `synthetic_market.security_master` 缺少 `effective_date` / `available_at` 導致 `DataValidator` 報錯（`ISSUE-017`）。 |
| **P1** | 評估 FinMind、TWSE、TPEx 歷史範圍、API 限制與授權 | 程式碼與文件檢視 | **PARTIAL** | `ARCHITECTURE.md` 與 `evaluate_data_sources()` 有完整文字評估，但皆屬靜態宣告、未經實測端點驗證，且 `supported_datasets` 與實際程式碼不一致（`ISSUE-018`）。 |
| **P1** | 保存 `raw`、`processed`、`cache`，Parquet 落地，DuckDB 查詢 | 合成資料驗證（Synthetic） | **PARTIAL** | `raw`/`processed` Parquet + DuckDB 離線查詢運作正常；但 `RAW` 層遭靜默去重與正規化（`ISSUE-014`），`cache` 層完全空殼未實作（`ISSUE-016`）。 |
| **P1** | 資料目標自 2015 年起，另抓足交易日及財報回溯期 | 真實市場資料（Real Market） | **NOT VERIFIED** | 僅實作 `compute_required_fetch_start()` 輔助函式；本機無 `./data`，未下載任何 2014–2026 真實歷史資料（`ISSUE-006`）。 |
| **P1** | `Asia/Taipei`、symbol 字串、價格金額 TWD、volume 股數、主鍵 `(date, symbol)`、原始價與含權息分開 | 合成＋稽核測試（Synthetic） | **FAIL** | `normalize_dataframe_types()` 將 naive `datetime` 靜默當 UTC 偏移 +8 小時（`ISSUE-004`）；所有 Provider 未實作 `total_return_prices` 與 `0050` 含息建構（`ISSUE-006`）。 |
| **P1** | 保存歷史上市櫃、下市、產業異動、證券類型、停牌、漲跌停價、日曆、配息、分割、減資、估值、月營收、季度財報及 `0050` 含息 | 程式碼審查＋資料清冊 | **FAIL** | 僅有部分 schema 定義；Provider 層缺少月營收、資產負債表、總報酬、`0050` 含息、股票股利／分割／減資／下市、漲跌停價、交易日曆下載；`FinMindProvider._parse_security_master()` 存在資料毀損（`ISSUE-005`, `ISSUE-006`）。 |
| **P1** | 基本面 PIT 欄位、`date-only` 下一交易日可用、未知公告日不代填 `period_end`、`available_at <= as_of` 取當時版本 | 合成資料驗證（Synthetic） | **PARTIAL** | 合成測試上 `resolve_fundamental_available_at`、版本重編與 `NaT` 隔離皆通過；但真實 FinMind 季報無公告日導致 PIT 讀取為 0 筆，且 `security_master` 洩漏未來 `delisting_date`（`ISSUE-001`）。 |
| **P1** | 使用當時上市名單含後來下市者（防存活者偏差） | 合成資料驗證（Synthetic） | **PARTIAL** | 合成測試上歷史名單能保留後來下市標的並排除未來 IPO；但未來 `delisting_date` 直接洩漏於歷史查詢（`ISSUE-001`），且真實下市資料為 `NOT VERIFIED`。 |
| **P1** | 重複增量更新不重複寫入、可離線讀取 | 合成資料驗證（Synthetic） | **PASS**（Synthetic） / **NOT VERIFIED**（Real） | 合成資料上重複執行 `sync_dataset` 與 `upsert_incremental` 不產生新檔與重複列，離線讀取不觸發網路；但缺乏自動水位續抓與批次斷點續傳（`ISSUE-014`）。 |
| **P1** | 資料驗證（重複、缺值、單位、OHLC、來源版本、下載時間、歷史缺口） | 合成＋稽核測試（Synthetic） | **FAIL** | `DataValidator` 放行 `+Inf` 價格與 1,000 倍量價單位錯誤、僅檢查全市場日期聯集缺口、缺 `security_master`/`corporate_actions`/`valuations` 專屬檢核（`ISSUE-013`）。 |

---

## 2. 架構審查（Architecture Review）

### 2.1 整體架構評估

| 審查項目 | 評估結果 | 詳細發現 |
|---|---|---|
| 模組職責（Module Responsibilities） | 良好 | `config`、`domain`、`interfaces`、`logging`、`data/{schemas,calendar,storage,providers,sync,validator,loader}` 職責劃分清晰，無過度抽象。 |
| 依賴方向（Dependency Direction） | 良好 | AST 靜態分析證實：`domain` 零內部依賴；`interfaces` 僅依賴 `domain`；`data/*` 單向依賴 `domain` 與 `interfaces`。 |
| 循環依賴（Circular Dependencies） | **PASS（0 個）** | 獨立測試 `test_no_circular_dependencies_in_twquant` 驗證全套件 13 個模組 **0 循環依賴**。 |
| 關注點分離（Separation of Concerns） | 部分缺口 | `loader`、`sync`、`validator` 直接綁定具體類別 `ParquetDuckDBStorage` 與 `TaiwanTradingCalendar`，未完全透過 `DataStorage`/`TradingCalendar` Protocol 解耦（`ISSUE-016`）。 |
| 介面設計（Interface Design） | **有阻塞（P1）** | `UniverseFilter.apply(snapshot: MarketSnapshot)` 缺歷史窗口資料（`ISSUE-007`）；`MarketDataView` 缺 `valuations` 欄位（`ISSUE-008`）；`DataStorage` Protocol 缺少實際使用的查詢／版本方法（`ISSUE-016`）。 |
| 設定管理（Configuration Management） | 優良 | Pydantic v2 `extra="forbid"`, `frozen=True`, `allow_inf_nan=False` 與 SHA-256 `config_hash()` 設計紮實。小缺點：`data.storage="memory"` 被設定層允許但無對應實作；缺乏由 `AppConfig` 建構 Provider/Storage 的工廠。 |
| 型別安全（Type Safety） | 良好 | 具 `py.typed` 標記與嚴格型別註記，唯未在開發依賴納入 `mypy`/`pyright` 靜態檢查。 |
| 錯誤處理（Error Handling） | **部分不足（P1）** | `TWSEProvider` 與 `TPExProvider` 靜默吞掉 API 錯誤（`ISSUE-012`）；`FinMindProvider`/`TWSEProvider`/`TPExProvider` 對 `NaN` 成交量未捕獲 `ValueError`（`ISSUE-011`）；`loader.view()` 對無 `available_at` 欄位之合法 schema 直接拋出底層 DuckDB `BinderException`（`ISSUE-009`）。 |
| 可測試性（Testability） | 優良 | HTTP Client 採 `HttpClient` Protocol 注入、所有單元測試完全離線、支援 `tmp_path` 隔離。 |
| 可擴展性（Extensibility） | 良好 | `DataProvider`、`Factor`、`Strategy` 等皆以 `Protocol` 定義。 |
| 不必要抽象（Unnecessary Abstractions） | 良好 | 無過度設計；唯 `StorageTier.CACHE` 建立空目錄但零實作（`ISSUE-016`）。 |
| 隱藏可變狀態（Hidden Mutable State） | 輕微風險 | 無模組級全域可變狀態；`FinMindProvider`/`TWSEProvider` 實例屬性 `_last_request_ts` 非執行緒安全（單執行緒可接受）；`MarketDataView`/`MarketSnapshot` 持有可變 `pd.DataFrame` 參考未做隔離拷貝（`ISSUE-002`）。 |
| 硬編碼參數（Hardcoded Parameters） | 中等風險 | `MARKET_OPEN_TIME=09:00`、`MARKET_CLOSE_TIME=13:30`（可接受）；`TPExProvider.DAILY_QUOTE_URL` 硬編碼已改版之 `st43_result.php` 且無節流（`ISSUE-012`）；`compute_required_fetch_start` 預設回溯 120 交易日／460 日曆日合理但應與 `AppConfig` 聯動。 |
| 文件與實作一致性 | **有落差（P2）** | `evaluate_data_sources()` 宣稱 `TWSEProvider`/`TPExProvider` 支援 3–4 個資料集，實際程式碼僅支援 `daily_prices`（`ISSUE-018`）；`ARCHITECTURE.md` 宣稱所有 naive `datetime` 一律拋 `ValueError`，但 `normalize_dataframe_types()` 違反此約定（`ISSUE-004`）；`PROGRESS.md` 宣告 P1 完成但無真實資料落地（`ISSUE-006`）。 |

### 2.2 四項核心架構問答驗證

1. **能否在不修改下游商業邏輯下新增 Data Provider？**
   - **PARTIAL PASS**：獨立測試 `test_new_data_provider_can_be_plugged_without_modifying_downstream` 證明自訂 `DataProvider` 可直接接上 `DataSyncPipeline` → `ParquetDuckDBStorage` → `PointInTimeDataLoader`。但仍缺少依 `config.data.provider` 路由的 Provider Registry，且 `DataSyncPipeline._prepare_processed()` 仍未針對 `SECURITY_MASTER` 與 `CORPORATE_ACTIONS` 提供通用 `available_at` 處理邏輯。
2. **未來 Factors 能否在不直接存取 Storage 或 Provider API 下實作？**
   - **FAIL（部分阻塞）**：`momentum`、`volatility`、`roe`、`revenue_yoy` 可從 `MarketDataView.prices` / `total_return_prices` / `fundamentals` 取得，但 **`pe` 與 `pb` 因子無法取得 `DatasetName.VALUATIONS`**（`MarketDataView` 無 `valuations` 欄位且 `PointInTimeDataLoader.view()` 未載入，`ISSUE-008`）；此外若 P2 `UniverseFilter` 需 20 日均量，`MarketSnapshot` 亦無法提供（`ISSUE-007`）。
3. **`MarketDataView` 能否防止未授權的未來資料存取？**
   - **FAIL**：雖可阻擋未來 `prices.date`、`fundamentals.available_at` 與未來 `CorporateAction.available_at`，但 **無法阻擋未來 `security_master`**（`ISSUE-002`）、**無法阻擋盤中 `as_of` 下缺少 `available_at` 欄位之當日收盤價**（`ISSUE-002`）、**無法阻擋 `PointInTimeDataLoader` 傳入之未來 `delisting_date`**（`ISSUE-001`），且無法防止下游就地修改 DataFrame。
4. **Domain 物件是否獨立於外部資料供應商？**
   - **PASS**：`test_domain_objects_independent_of_providers_storage_and_io` 證實 `src/twquant/domain.py` 僅匯入 Python 標準函式庫與 `pandas`，零耦合於 FinMind、TWSE、TPEx、DuckDB、PyArrow 或 YAML。

---

## 3. 資料層審查（Data Layer Review）

詳細資料集清冊見 [docs/audit/DATA_INVENTORY.md](file:///home/tsshih/mygits/quant/docs/audit/DATA_INVENTORY.md)。逐項核對結果如下：

- **資料來源覆蓋 & 歷史可用性**：**FAIL / NOT VERIFIED** — 本機無真實資料；缺少月營收、資產負債表、含權息總報酬、`0050` 含息、漲跌停價、交易日曆下載、配股／分割／減資／下市結算（`ISSUE-006`）。
- **Schema 一致性**：**PARTIAL** — 7 個標準 `DatasetSchema` 定義清楚，但 `daily_prices` 未將 `available_at` 列入 `required_columns` 卻被 `loader.view()` 硬性查詢（`ISSUE-009`）；`synthetic_market.security_master` 不符 schema（`ISSUE-017`）。
- **主鍵唯一性 & 重複紀錄**：**PASS（Processed 合成測試） / FAIL（RAW 層）** — `ParquetDuckDBStorage.upsert_incremental()` 依主鍵去重，但 `RAW` 層不應靜默去重（`ISSUE-014`）。
- **缺值 & 缺失交易日**：**PARTIAL** — 停牌列 `NaN` 保留且不回填；但 `DataValidator` 僅檢核全市場日期聯集而非單股缺口（`ISSUE-013`）。
- **OHLC 正確性 & 成交量／成交金額單位**：**FAIL** — `DataValidator` 放行 `+Inf` 價格且未核對 `turnover / volume` 是否落在 `[low, high]` 區間（無法抓出 1,000 倍張／股單位錯誤，`ISSUE-013`）。
- **股票代號格式**：**PASS（合成測試）** — 正規化為去空白字串。
- **時區一致性**：**FAIL（P0）** — `normalize_dataframe_types()` 將 naive `datetime` 靜默視為 UTC 偏移 +8 小時（`ISSUE-004`）。
- **IPO 與下市日期**：**FAIL（P0）** — `FinMindProvider._parse_security_master()` 以資料更新日覆寫 `listing_date`（`ISSUE-005`）；`PointInTimeDataLoader` 洩漏未來 `delisting_date`（`ISSUE-001`）。
- **停牌處理**：**PARTIAL** — `is_halted` 與 `NaN` OHLC 設計方向正確，但 FinMind/TWSE/TPEx 僅憑 `volume == 0 and open in {NaN, 0}` 推斷，未區分「正式停牌」與「低流動性零成交」，且 `DataValidator` 未檢核停牌列矛盾值（`ISSUE-013`）。
- **公司行動 & 原始價／含權息分離**：**PARTIAL / FAIL** — `daily_prices` 與 `total_return_prices` 結構上分離，但實際僅解析盈餘現金股利，忽略資本公積配息、股票股利、分割、減資、下市，且無總報酬序列建構管線（`ISSUE-006`）。
- **財報／月營收公告日期 & 歷史重編**：**PARTIAL（合成） / NOT VERIFIED（真實）** — 合成情境下版本重編與延後公告邏輯正確；但月營收未實作、真實 FinMind 季報無公告日與重編版本。
- **資料來源追蹤與版本控管（Provenance & Versioning）**：**PASS（基礎機制）** — `_manifest.json` 記錄 `version`、`content_sha256`、`row_count`、`created_at` 與 `source`/`source_version`/`fetched_at`。

---

## 4. 獨立資料正確性與金融偏差測試結果

本稽核於 `tests/audit/` 新增 **32 項獨立測試**（完全隔離於 `tmp_path`，不修改既有資料，亦不使用生產實作生成預期值）：

| 測試模組 | 總數 | 通過 | 失敗（揭露真實缺陷） | 揭露問題編號 |
|---|---:|---:|---:|---|
| [test_architecture_and_contracts.py](file:///home/tsshih/mygits/quant/tests/audit/test_architecture_and_contracts.py) | 5 | 3 | **2** | ISSUE-008, ISSUE-017 |
| [test_data_correctness.py](file:///home/tsshih/mygits/quant/tests/audit/test_data_correctness.py) | 17 | 10 | **7** | ISSUE-004, ISSUE-005, ISSUE-010, ISSUE-011, ISSUE-012, ISSUE-013, ISSUE-014 |
| [test_financial_bias.py](file:///home/tsshih/mygits/quant/tests/audit/test_financial_bias.py) | 10 | 7 | **3** | ISSUE-001, ISSUE-002, ISSUE-003 |
| **獨立稽核測試合計** | **32** | **20** | **12** | **12 項可自動重現缺陷** |

### 金融偏差測試（A–G）摘要（合成隔離資料）

| 項目 | 測試項目 | 結果（Synthetic） | 結果（Real Market） | 關鍵觀察 |
|---|---|---|---|---|
| **A** | Look-ahead Bias（前視偏差） | **FAIL** | NOT VERIFIED | 財報／營收 `available_at` 過濾正常，但 `security_master` 洩漏未來 `delisting_date`（`ISSUE-001`），且 `MarketDataView`/`MarketSnapshot` 守衛存在破口（`ISSUE-002`, `ISSUE-003`）。 |
| **B** | Survivorship Bias（存活者偏差） | **PARTIAL** | NOT VERIFIED | 合成歷史名單能保留後續下市股 `2475` 並排除未來 IPO `7749`，但同時暴露未來下市日（`ISSUE-001`）；真實市場下市股資料尚未取得。 |
| **C** | Future Data Mutation（未來資料突變） | **PASS（價格/財報/營收/配息/產業異動） / FAIL（下市日回填）** | NOT VERIFIED | 突變未來價格、財報重編、月營收、股利金額與未來產業異動後，歷史 `view(2024-01-05)` 位元一致不變，且 `view(2024-01-10)` 確實可見所有 5 項突變（確認非快取假象）；但若回填歷史列之未來 `delisting_date` 則會污染歷史查詢（`ISSUE-001`）。 |
| **D** | Data Revision Bias（資料重編偏差） | **PASS（Synthetic）** | NOT VERIFIED | `revision=0`（0.25）與未來重編 `revision=1`（0.27）能依 `available_at` 正確隔離；真實 FinMind 來源覆寫重編故無法於真實資料驗證。 |
| **E** | Adjusted Price Bias（還原價偏差） | **PASS（結構分離）** | NOT VERIFIED | 未來股利突變（10 元→50 元）不影響歷史原始價；但缺乏前向總報酬建構器與防止誤寫入「向後還原價」的檢查。 |
| **F** | Timestamp Boundary（微秒邊界與跨時區） | **PASS（Synthetic）** | NOT VERIFIED | `available_at - 1μs` 不可見、`== available_at` 與等價 UTC 時間可見、`+1μs` 可見；僅日期公告正確推遲至次交易日 `09:00+08:00`。 |
| **G** | Missing Data（缺值防未來回填） | **PASS（Synthetic）** | NOT VERIFIED | 停牌日缺值保持 `NaN` 絕不向後／向前以未來觀察值填補；未知公告日基本面（`NaT`）於任何時間點皆不洩漏。 |

---

## 5. 測試品質與覆蓋率審查（Test Quality Review）

### 5.1 指令執行實測結果

| 指令 | 結果 | 摘要 |
|---|---|---|
| `uv sync` | **PASS** | `Resolved 21 packages in 2ms, Checked 19 packages in 5ms`（搭配 `source venv/bin/activate` 會印出 `VIRTUAL_ENV` 警告）。 |
| `uv run ruff check .` | **PASS** | `All checks passed!`（含 `tests/audit/`）。 |
| `uv run ruff format --check .` | **PASS** | `38 files already formatted`（含 `tests/audit/`）。 |
| `uv run pytest tests/unit -v` | **PASS** | 既有單元測試 **66 passed in 1.75s**。 |
| `uv run pytest -v`（含 `tests/audit/`） | **FAIL（預期揭露缺陷）** | **86 passed, 12 failed in 7.33s**（12 項失敗全數對應 `ISSUES.md` 中實證缺陷）。 |

### 5.2 既有單元測試（`tests/unit/`）行覆蓋率分析

> 環境未安裝 `pytest-cov`/`coverage`，本稽核以 Python 3.12 `sys.settrace` + AST 可執行行分析實測 `tests/unit/` 對 `src/twquant/` 之行覆蓋率：

| 模組檔案 | 已執行行 / 可執行行 | 行覆蓋率 | 主要未覆蓋路徑 |
|---|---:|---:|---|
| `src/twquant/__init__.py` | 8 / 8 | 100.0% | 無 |
| `src/twquant/logging.py` | 41 / 42 | 97.6% | `TaipeiFormatter.formatTime` 無 `datefmt` 分支 |
| `src/twquant/config.py` | 163 / 171 | 95.3% | `mad` winsorize 負值驗證、空白 `path`、重複 `markets` |
| `src/twquant/interfaces.py` | 68 / 72 | 94.4% | `FactorAnalysisResult` 空 `factor_name` 驗證 |
| `src/twquant/data/validator.py` | 162 / 181 | 89.5% | `limit_up`/`limit_down` 驗證、空表／缺 `provenance` metadata、`total_return_prices` 異常路徑 |
| `src/twquant/data/loader.py` | 80 / 90 | 88.9% | 空 `security_master`/`fundamentals`/`corporate_actions`、非正面 `lookback_days`、無 `calendar` |
| `src/twquant/data/sync.py` | 67 / 76 | 88.2% | 負 lookback 參數、空 DataFrame 同步、ISO datetime 字串 `published_at` |
| `src/twquant/data/schemas.py` | 83 / 95 | 87.4% | `pd.Timestamp` / `is_date_only=True` 分支、非法型別錯誤 |
| `src/twquant/data/storage.py` | 180 / 208 | 86.5% | `query_sql()`、`resolve_parquet_path` 錯誤分支、重複 version 衝突、`upsert_incremental` 缺主鍵錯誤 |
| `src/twquant/domain.py` | 331 / 385 | 86.0% | `MarketDataView.total_return_prices` 未來日期驗證、多項 `TypeError`/`ValueError` 防護分支 |
| `src/twquant/data/calendar.py` | 87 / 102 | 85.3% | 規則型 `trading_days()` 迴圈、`previous_trading_day` 邊界錯誤、`shift_trading_days` 非整數 |
| `src/twquant/data/providers.py` | 208 / 298 | **69.8%** | `UrllibHttpClient`（完全未測）、`FinMindProvider` 的 `_throttle`、`_parse_valuations`、`_parse_dividends`、`_parse_security_master`（**完全未測！故 `ISSUE-005` 漏網**） |
| **總計** | **1,487 / 1,737** | **85.6%** | |

### 5.3 測試品質問題診斷

1. **關鍵生產路徑完全未測**：`FinMindProvider._parse_valuations()`、`_parse_dividends()`、`_parse_security_master()` 與節流 `_throttle()` 在既有單元測試中 **0% 覆蓋**，直接導致 `ISSUE-005`（ETF 誤分類、更新日覆寫上市日、`available_at=NaT`）完全未被發現。
2. **斷言偏弱與盲點**：`test_pit_loader_preserves_delisted_stocks_and_industry_history_without_survivorship_bias` 只檢查 `"9099" in sec_day5.index` 與 `industry`，未斷言 `delisting_date` 不可洩漏（漏掉 `ISSUE-001`）；`test_sync_resolves_date_only_fundamental_and_preserves_unknown_as_nat` 未檢查 `published_at` 是否被錯誤偏移至 `08:00+08:00`（漏掉 `ISSUE-004`）。
3. **過度依賴 Synthetic / Stub**：所有 P1 Provider 測試 100% 使用 `_StubHttpClient` 或 `InMemoryDataProvider`，無任何真實 API 回應樣本（golden JSON fixtures）或真實市場紀錄對帳。
4. **缺少獨立反例與邊界測試**：未測試 `available_at ± 1μs`、未來資料突變不變性、非交易日 `lookback_days`、`symbols=[]`、API 非 OK 錯誤、`+Inf` 價格與單位倍數錯置。

---

## 6. 效能與擴展性審查（Performance & Scalability Review）

因無真實落地資料，本稽核以獨立合成日行情基準腳本（壁鐘時間與 `tracemalloc` 分離量測，避免追蹤開銷扭曲計時）實測三個規模，直至目標負載（**2,000 檔 × 10 年 ≈ 2,500 交易日 = 5,000,000 列**）：

| 負載規模 | 初始寫入 (`write`) | 完整讀取 (`read`) | 增量更新 +1 日 (`upsert_incremental`) | 冪等空更新 (no-op upsert) | PIT `view(lookback=60)` | PIT `view(full)` | PIT `snapshot(1d)` | 單版磁碟 / 雙版磁碟 | 峰值進程 RSS |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **Small** (200 × 1y = 50k 列) | 0.799 s | 0.053 s | 1.648 s | 0.817 s | 0.061 s (12k 列) | 0.081 s (25.2k 列) | 0.029 s (200 列) | 1.50 / 3.01 MB | 328.2 MB |
| **Medium** (500 × 5y = 625k 列) | 9.888 s | 0.507 s | 20.124 s | 10.268 s | 0.099 s (30k 列) | 0.705 s (313k 列) | 0.036 s (500 列) | 11.29 / 22.58 MB | 731.8 MB |
| **Target** (2,000 × 10y = 5M 列) | **92.225 s** | **7.121 s** | **184.534 s** | 未完測（預估 ~92 s） | **0.321 s** (120k 列) | **5.516 s** (2.5M 列) | **0.046 s** (2k 列) | **86.88 / 173.78 MB** | **1,495.3 MB** |

### 明確擴展性瓶頸（對應 `ISSUE-015`）

1. **增量更新耗時 ~3.1 分鐘（僅新增 2,000 列）**：`upsert_incremental()` 對 500 萬列資料先後在 `upsert_incremental` 與內部呼叫的 `write()` 中各跑一次全表排序 + `normalize_dataframe_types`（Python `.map()` 迴圈）+ `compute_dataframe_sha256`（將 500 萬列轉為數百 MB 記憶體內 CSV 字串並編碼 UTF-8）。
2. **無分區全檔複製造成 250 倍磁碟膨脹**：每次增量新增 1 天就複製一份 86.88 MB 的 `vXXXX.parquet`；一年每日更新將累積約 **21.7 GB**（僅 `daily_prices` 單一 `processed` 層，尚未計入 `raw` 與其他資料集）。
3. **回測迴圈 PIT 查詢放大**：雖然單日 `snapshot()` 僅 46 ms（2,500 日約 115 秒，可接受），但 `view(lookback=60)` 僅查 `daily_prices` 單表就需 321 ms（實際回測還需加上 `total_return_prices`、`fundamentals`、`valuations`、`security_master`、`corporate_actions`，且每次都重建 `duckdb.connect(":memory:")` 與執行 Python `.map()` 正規化）；若不指定 `lookback_days`，520 次週頻呼叫 `view()` 單 `daily_prices` 就需 ~47 分鐘。

---

## 7. 未解決假設、未驗證需求與進入 Phase 2 之必要解鎖條件

### 7.1 阻塞 Phase 2 的關鍵問題（必須於進入 P2 前修復）

1. **修補所有 P0 未來資料洩漏與時區／主檔毀損**：`ISSUE-001`（遮蔽未來 `delisting_date`）、`ISSUE-002`（`MarketDataView` 驗證 `security_master` 與防突變）、`ISSUE-003`（`MarketSnapshot` 驗證 `bars`）、`ISSUE-004`（`normalize_dataframe_types` 拒絕 naive datetime）、`ISSUE-005`（修正 `FinMindProvider._parse_security_master`）。
2. **解除 P2 介面與資料缺口阻塞**：
   - `ISSUE-008`：於 `MarketDataView` 與 `PointInTimeDataLoader.view()` 納入 `valuations`（或明確統一估值介面）。
   - `ISSUE-007`：拍板 `UniverseFilter` 介面（如何無 I/O 取得 20 日均成交金額與 `min_listing_days`）。
   - `ISSUE-010`：修正非交易日／盤中 `lookback_days` 少算交易日缺陷。
   - `ISSUE-006`（最小 P1 閉環）：補齊月營收、資產負債表、完整公司行動與前向 `total_return_prices`（含 `0050` 含息）、交易日曆與漲跌停價擷取，並完成至少一組真實市場歷史資料下載、落地與抽樣對帳。
3. **強化驗證器與供應商錯誤處理**：修補 `ISSUE-009`, `ISSUE-011`, `ISSUE-012`, `ISSUE-013`, `ISSUE-014`。

### 7.2 尚未驗證之需求與未決假設

- **未驗證（NOT VERIFIED）**：
  - 2015–2026 真實台股日行情、月營收、季報、估值、`0050` 含息、下市股與停牌股之實際覆蓋區間、缺值率與 TWSE/TPEx/MOPS 交叉核對。
  - 真實免費／付費資料源中「季度財報公告時間戳（`published_at`）」與「下市結算價」的取得方案（目前僅註記為風險，尚未決定是否爬 MOPS 公告時間表或採用付費 PIT 資料源）。
- **未決假設**：
  - `delisting_date` 語意是「最後交易日」還是「正式下市生效日」（影響 `d >= as_of_date` vs `d > as_of_date`）。
  - `min_listing_days: 252` 是指 252 個「交易日」還是「日曆日」。
  - 「正式停牌」與「低流動性零成交（`volume == 0`）」之資料欄位區分準則。
  - 若 FinMind 免費季報無 `published_at`，P2 研究階段是否要求接入 MOPS 公告日或法定申報截止日（次季 5/15、8/14、11/14、3/31）作為保守下界（須明訂於 `SPEC.md` 不可偷渡）。

---

## 8. 最終放行判定

| 判定項目 | 結果 |
|---|---|
| **Phase 0 基礎架構** | **CONDITIONAL PASS**（修補 `ISSUE-002`, `ISSUE-003`, `ISSUE-007`, `ISSUE-008`, `ISSUE-017` 後即完備） |
| **Phase 1 資料層** | **FAIL**（6 項 P0、8 項 P1 未解決，且零真實資料落地與驗證） |
| **Phase 2 准入決策** | **NO GO** |

> 建議先開啟一輪 **P1 Remediation Sprint**，修復 `ISSUE-001`～`ISSUE-014`、讓 `tests/audit/` 全部 32 項獨立稽核測試轉綠，並於本機落地真實抽樣資料（涵蓋 `2330`, `0050`, `2317`, `7749`, 至少 1 檔已下市股與 1 檔停牌股）完成官方交叉對帳後，再行進入 Phase 2。
