# TWQuant P0/P1 獨立稽核問題清單（ISSUES）

本文件列出 P0 與 P1 階段獨立稽核發現之全部缺陷，依嚴重程度分類（P0–P3），不修改任何生產程式碼，並附可重現之證據與回歸測試要求。

## 嚴重度統計總覽

| 嚴重度 | 定義 | 數量 | 問題編號 |
|---|---|---|---|
| **P0 — Critical** | 財務正確性、未來資料洩漏、資料毀損或歷史資料根本無效 | **6** | ISSUE-001 ~ ISSUE-006 |
| **P1 — High** | 重大正確性、可靠性或架構阻塞問題 | **8** | ISSUE-007 ~ ISSUE-014 |
| **P2 — Medium** | 可維護性、效能擴展性或驗證不完整 | **4** | ISSUE-015 ~ ISSUE-018 |
| **P3 — Low** | 次要改進、工作目錄衛生與文件細節 | **1** | ISSUE-019 |

---

## P0 — Critical

### ISSUE-001
- **Severity**: P0 (Critical — Look-ahead Bias / 未來資料洩漏)
- **File and line number**: [loader.py](file:///home/tsshih/mygits/quant/src/twquant/data/loader.py#L42-L64), [loader.py](file:///home/tsshih/mygits/quant/src/twquant/data/loader.py#L228-L241)
- **Description**: `PointInTimeDataLoader._load_pit_security_master()` 與 `snapshot()` 在歷史查詢時，直接把未來的 `delisting_date` 欄位原封不動暴露於 `MarketDataView.security_master` 與 `MarketSnapshot.bars`。在歷史時間點 $t$，市場不可能預知某檔股票數日或數年後將下市；此外若日後回填歷史列的 `delisting_date`，會導致歷史點時查詢結果被未來中繼資料變更污染。
- **Evidence**:
  - 獨立稽核測試 `tests/audit/test_financial_bias.py::test_pit_loader_must_not_expose_future_delisting_date` 失敗：
    `AssertionError: Look-ahead leak: view(2024-01-04) exposed future delisting_date=2024-01-08 for 2475`
  - 既有單元測試 `tests/unit/test_data_loader.py:85` 本身即把未來下市日 `delisting_date = days[16]` 寫入 `effective_date = days[0]` 的列中，但未斷言 `delisting_date` 在 `days[5]` 必須遮蔽。
- **Reproduction steps**:
  ```bash
  uv run pytest tests/audit/test_financial_bias.py::test_pit_loader_must_not_expose_future_delisting_date -v
  ```
- **Expected behavior**: 在 `as_of` 早於下市公告／生效時間前，`view.security_master` 與 `snapshot.bars` 中該標的之 `delisting_date` 必須為 `None`/`NaT`（或僅透過具 `available_at` 的下市事件列於公告後呈現），絕不可洩漏未來下市日；且 `delisting_date == as_of.date()` 之開關語意須明確定義。
- **Actual behavior**: 在 `2024-01-04` 查詢時，`view.security_master` 與 `snapshot.bars` 均直接顯示 `delisting_date = datetime.date(2024, 1, 8)`。
- **Recommended fix**: 在 `_load_pit_security_master(as_of)` 中將 `delisting_date > as_of.date()`（或尚未達下市公告日）的欄位值遮蔽為 `None`；更好做法是在 schema 強制下市資訊只能以具正確 `effective_date` 與 `available_at` 的新版本列記錄，不可回寫歷史列。
- **Required regression test**: `tests/audit/test_financial_bias.py::test_pit_loader_must_not_expose_future_delisting_date` 及「修改未來下市日不影響歷史 `view.security_master` 與 `snapshot.bars`」之突變測試。

---

### ISSUE-002
- **Severity**: P0 (Critical — Look-ahead Guard Bypass / 防前視守衛缺失)
- **File and line number**: [domain.py](file:///home/tsshih/mygits/quant/src/twquant/domain.py#L251-L304)（特別是 `L271-272`, `L293-294`）
- **Description**: `MarketDataView.__post_init__` 存在三項防前視與隔離缺口：
  1. 完全未對 `security_master` 檢查 `effective_date <= as_of.date()`、`listing_date <= as_of.date()`、`available_at <= as_of` 或未來 `delisting_date`。
  2. `prices` 與 `total_return_prices` 的 `available_at` 檢查設為 `required=False`；當呼叫端傳入無 `available_at` 欄位之 DataFrame 且 `as_of` 為盤中開盤前（如 `09:00`）時，當日收盤價可直接通過 `date <= as_of.date()` 檢查而洩漏未來收盤價。
  3. 雖為 `@dataclass(frozen=True)`，但未對內含 `pd.DataFrame` 做防禦性拷貝（defensive copy），下游因子若就地修改 `view.prices` 或 `view.fundamentals` 將污染同批次其他因子。
- **Evidence**:
  - `tests/audit/test_financial_bias.py::test_market_data_view_must_reject_future_security_master` 失敗：`Failed: DID NOT RAISE ValueError`。
- **Reproduction steps**:
  ```bash
  uv run pytest tests/audit/test_financial_bias.py::test_market_data_view_must_reject_future_security_master -v
  ```
- **Expected behavior**: `MarketDataView` 建構時必須拒絕任何 `effective_date > as_of.date()`、`listing_date > as_of.date()` 或 `available_at > as_of`（或 `available_at` 為 `NaT`）的 `security_master`，並保護內部資料免受呼叫端或下游就地修改。
- **Actual behavior**: 帶有 `effective_date=2025-01-02`、`available_at=2025-01-02 09:00+08:00` 的 `security_master` 在 `as_of=2024-01-05` 建構時完全未報錯。
- **Recommended fix**: 在 `MarketDataView.__post_init__` 加入 `security_master` 的 `effective_date`/`listing_date`/`delisting_date`/`available_at` 時間邊界驗證；要求 `prices`/`total_return_prices` 在 `as_of` 早於收盤時必須提供 `available_at`；對輸入 DataFrame 做淺拷貝／防就地修改保護（或提供唯讀存取介面）。
- **Required regression test**: `tests/audit/test_financial_bias.py::test_market_data_view_must_reject_future_security_master` 及盤中無 `available_at` 收盤價拒收測試。

---

### ISSUE-003
- **Severity**: P0 (Critical — Look-ahead Guard Bypass)
- **File and line number**: [domain.py](file:///home/tsshih/mygits/quant/src/twquant/domain.py#L216-L243)
- **Description**: `MarketSnapshot.__post_init__` 僅檢查標量 `self.available_at <= self.as_of` 與 `bars.index.is_unique`，完全未驗證 `bars` DataFrame 內部的 `date` 與 `available_at` 欄位。
- **Evidence**:
  - `tests/audit/test_financial_bias.py::test_market_snapshot_must_reject_future_bars` 失敗：`Failed: DID NOT RAISE ValueError`。
- **Reproduction steps**:
  ```bash
  uv run pytest tests/audit/test_financial_bias.py::test_market_snapshot_must_reject_future_bars -v
  ```
- **Expected behavior**: 若 `bars` 含 `date` 欄位，每列皆須滿足 `date <= trading_date`（且 `<= as_of.date()`）；若含 `available_at` 欄位，每列皆須為 timezone-aware 且滿足 `available_at <= as_of`（不得含 `NaT`）。
- **Actual behavior**: `trading_date=2024-01-05`、`as_of=2024-01-05 13:30+08:00` 的 `MarketSnapshot` 靜默接受 `date=2024-01-10`、`available_at=2024-01-10 13:30+08:00` 之未來行情列。
- **Recommended fix**: 在 `MarketSnapshot.__post_init__` 呼叫 `_validate_date_column_not_after(self.bars, min(self.trading_date, self.as_of.date()), ...)` 與 `_validate_available_at_column(self.bars, self.as_of, ..., required=False)`（若存在 `available_at` 則強制驗證）。
- **Required regression test**: `tests/audit/test_financial_bias.py::test_market_snapshot_must_reject_future_bars`。

---

### ISSUE-004
- **Severity**: P0 (Critical — Silent Timezone Corruption / 時間戳靜默偏移 +8 小時)
- **File and line number**: [schemas.py](file:///home/tsshih/mygits/quant/src/twquant/data/schemas.py#L224-L236)（特別是 `L235`）
- **Description**: `normalize_dataframe_types()` 在處理非 `DatetimeTZDtype` 的 timestamp 欄位時，呼叫 `pd.to_datetime(series, utc=True, errors="raise").dt.tz_convert(TAIPEI_TZ)`。此舉會將任何 **naive `datetime` 或無時區字串**靜默視為 **UTC** 並強制加 8 小時轉為 `Asia/Taipei`，直接違反 `ARCHITECTURE.md` 第 3 節（「傳入 naive `datetime` 一律拋出 `ValueError`，禁止隱性假設為本地或 UTC 時間」），並會導致公告時間或行情可用時間靜默偏移 8 小時（例如台股收盤 `13:30` 變成 `21:30`，或 date-only `"2024-03-29"` 變成 `2024-03-29 08:00+08:00`）。
- **Evidence**:
  - 獨立診斷 Probe A 與稽核測試 `tests/audit/test_data_correctness.py::test_normalize_dataframe_types_rejects_naive_timestamps` 失敗：
    `Naive 13:30 normalized to: 2024-01-02 21:30:00+08:00`（未拋出 `ValueError`，反而靜默偏移 +8 小時）。
- **Reproduction steps**:
  ```bash
  uv run pytest tests/audit/test_data_correctness.py::test_normalize_dataframe_types_rejects_naive_timestamps -v
  ```
- **Expected behavior**: 遇到任何無時區資訊的 `datetime`、naive `datetime64[ns]` 或無時區偏移的字串（除顯式 date-only 欄位外），必須拋出 `ValueError`，不得靜默當作 UTC。
- **Actual behavior**: 靜默將 naive `2024-01-02 13:30:00` 視為 UTC，輸出 `2024-01-02 21:30:00+08:00`。
- **Recommended fix**: 在 `normalize_dataframe_types` 逐一或向量化檢查每個非空元素／字串皆具明確時區資訊，對 naive `datetime` 與無時區字串拋出 `ValueError`；`RAW` 層對 `published_at` 應保留原始值（避免把 date-only 字串偷轉成 `08:00+08:00`）。
- **Required regression test**: `tests/audit/test_data_correctness.py::test_normalize_dataframe_types_rejects_naive_timestamps`。

---

### ISSUE-005
- **Severity**: P0 (Critical — Data Corruption in `FinMindProvider._parse_security_master` / 證券主檔資料毀損)
- **File and line number**: [providers.py](file:///home/tsshih/mygits/quant/src/twquant/data/providers.py#L514-L540), [sync.py](file:///home/tsshih/mygits/quant/src/twquant/data/sync.py#L143-L199)
- **Description**: `FinMindProvider._parse_security_master()` 存在三項致命缺陷：
  1. 將 FinMind `TaiwanStockInfo` 的 `date` 欄位（該表之最新資料更新日）直接誤當作 `listing_date`（IPO 上市日），導致所有老牌股票（如 `2330`）上市日被改寫為最近更新日，在 P2 套用 `min_listing_days: 252` 時將全數被錯誤過濾。
  2. `row.get("security_type", "common_stock")` 在 FinMind `TaiwanStockInfo` 中不存在 `security_type` 鍵，導致 `0050`（ETF）、權證、特別股、DR 全部被誤分類為 `common_stock`，嚴重污染普通股股票池。
  3. 將 `available_at` 寫死為 `pd.NaT`，而 `DataSyncPipeline._prepare_processed()` 未處理 `SECURITY_MASTER`（亦未處理 `CORPORATE_ACTIONS`），導致經 `FinMindProvider` 同步之主檔與公司行動在 `PointInTimeDataLoader`（`WHERE available_at <= ?`）查詢時永遠回傳 **0 筆**。
- **Evidence**:
  - `tests/audit/test_data_correctness.py::test_finmind_security_master_preserves_etf_type_and_usable_available_at` 失敗：
    `AssertionError: FinMindProvider misclassified 0050 ETF as 'common_stock'`。
- **Reproduction steps**:
  ```bash
  uv run pytest tests/audit/test_data_correctness.py::test_finmind_security_master_preserves_etf_type_and_usable_available_at -v
  ```
- **Expected behavior**: 不可將快照更新日冒充為 IPO `listing_date`（未知須留 `None` 並自 TWSE/TPEx 上市基本資料補齊）；須正確辨識 `etf` / `common_stock` / `preferred` / `warrant` / `dr`（例如結合 `industry_category == "ETF"` 與 TWSE/TPEx ISIN 證券類別表）；並定義合法 PIT `available_at` 規則。
- **Actual behavior**: `0050` 被標記為 `common_stock`，`listing_date` 被填為 `2024-12-20`，`available_at` 為 `NaT`。
- **Recommended fix**: 整合 TWSE/TPEx 官方 ISIN 證券基本資料表取得真實上市日與證券類別；修正 `FinMindProvider._parse_security_master` 不得誤填 `listing_date` 與 `security_type`；在 `DataSyncPipeline` 實作 `security_master` 與 `corporate_actions` 的 `available_at` 解析或明確驗證報錯。
- **Required regression test**: `tests/audit/test_data_correctness.py::test_finmind_security_master_preserves_etf_type_and_usable_available_at` 並新增 `listing_date` 與 `loader.view()` 整合測試。

---

### ISSUE-006
- **Severity**: P0 (Critical — Missing Real Market Data & Core P1 Datasets / 缺少真實資料與核心資料集實作)
- **File and line number**: [providers.py](file:///home/tsshih/mygits/quant/src/twquant/data/providers.py#L259-L265), [providers.py](file:///home/tsshih/mygits/quant/src/twquant/data/providers.py#L451-L478), [providers.py](file:///home/tsshih/mygits/quant/src/twquant/data/providers.py#L543-L708), [PROGRESS.md](file:///home/tsshih/mygits/quant/PROGRESS.md#L12)
- **Description**: `PROGRESS.md` 宣告 P1 完成，但對照 `SPEC.md` 第 6 節仍有大規模核心缺漏：
  1. 本機 `./data` 完全不存在，0 筆真實市場資料落地或驗證（包含 `2330`, `0050`, `2317`, `7749`, 下市股, 停牌股）。
  2. **月營收（`TaiwanStockMonthRevenue`）** 完全未實作（預設四因子之一 `revenue_yoy`，權重 0.3）。
  3. **資產負債表（`TaiwanStockBalanceSheet`）** 完全未實作（P2 `ROE` 需「期初期末平均權益」）。
  4. **含權息總報酬（`total_return_prices`）與 `0050` 含息資料** 在所有 Provider 與管線皆未實作。
  5. **股票股利、分割、減資、資本公積配息、下市結算** 完全未實作（`FinMindProvider._parse_dividends` 僅讀 `CashEarningsDistribution` 且寫死 `share_ratio=1.0`）。
  6. **漲跌停價（`limit_up`, `limit_down`）** 與 **交易日曆（`trading_calendar`）下載** 在所有 Provider 皆未實作。
- **Evidence**:
  - `ls ./data` → `No such file or directory`。
  - `FinMindProvider._DATASET_MAP` 僅有 5 個鍵（無月營收、無資產負債表、無總報酬、無交易日曆）；`TWSEProvider` / `TPExProvider` 僅支援 `daily_prices`。
- **Reproduction steps**: 檢視 `src/twquant/data/providers.py` 第 259–265、451–478、566、660 行及執行 `ls -la ./data`。
- **Expected behavior**: 完成 SPEC 第 6 節所述必要資料集之 Provider 抓取、總報酬構建、交易日曆來源，並在真實歷史資料上驗證覆蓋範圍與缺口；若部分資料受限於免費方案，應在 `PROGRESS.md` 明列為未完成／阻塞，而非宣告 P1 全部完成。
- **Actual behavior**: 僅以合成/Mock 測試即宣告 P1 `Completed`，核心真實資料管線尚未打通。
- **Recommended fix**: 補齊月營收、資產負債表、公司行動（含配股／公積配息／分割／減資）、前向累積 `total_return_prices` 建構器、交易日曆與 `limit_up`/`limit_down` 擷取，並執行至少一段真實歷史期間（涵蓋 `2330`, `0050`, `2317`, `7749`, 下市與停牌股）的端到端下載與驗證。
- **Required regression test**: 新增各新增資料集解析單元測試、公司行動→前向總報酬一致性測試，以及真實資料抽樣核對腳本（與 TWSE/TPEx/MOPS 對帳）。

---

## P1 — High

### ISSUE-007
- **Severity**: P1 (High — Architectural Interface Blocker for P2)
- **File and line number**: [interfaces.py](file:///home/tsshih/mygits/quant/src/twquant/interfaces.py#L129-L132), [loader.py](file:///home/tsshih/mygits/quant/src/twquant/data/loader.py#L217-L259)
- **Description**: `UniverseFilter.apply(self, snapshot: MarketSnapshot) -> pd.Index` 僅接收單日 `MarketSnapshot`，而 `PointInTimeDataLoader.snapshot()` 僅回傳當日 `bars`（未含過去 20 日滾動平均成交金額，亦無歷史交易日數）。但 `configs/default.yaml` 要求 `min_avg_turnover: 50000000`（`turnover_window: 20`）與 `min_listing_days: 252`。此介面不匹配將迫使 P2 破壞 Protocol 合約或讓 `UniverseFilter` 繞過介面直接讀取底層儲存。
- **Evidence**: `interfaces.py:132` 簽名為 `def apply(self, snapshot: MarketSnapshot) -> pd.Index: ...`；`loader.py:217-259` 僅查詢 `WHERE date = ?` 單日行情。
- **Reproduction steps**: 檢視 `configs/default.yaml:9-14`、`src/twquant/interfaces.py:129-132` 與 `src/twquant/data/loader.py:217-259`。
- **Expected behavior**: `UniverseFilter` 必須能無 I/O、無未來洩漏地取得計算 `turnover_window` 均量與 `min_listing_days` 所需之 PIT 歷史資料（改以 `MarketDataView` 作為輸入，或在 `MarketSnapshot` 明確定義由 Loader PIT 預計算之滾動流動性欄位）。
- **Actual behavior**: `MarketSnapshot` 無法獨立提供 20 日均成交金額與上市交易日數。
- **Recommended fix**: 在進入 P2 前修訂 `UniverseFilter.apply(view: MarketDataView)`（或擴充 `MarketSnapshot` 與 `PointInTimeDataLoader.snapshot()` 契約，清楚規範 PIT 滾動欄位與日曆語意）。
- **Required regression test**: 新增 `UniverseFilter` 契約測試，驗證僅依賴傳入物件即可正確計算 20 日平均成交金額與上市天數且不觸發任何外部 I/O。

---

### ISSUE-008
- **Severity**: P1 (High — Architectural Gap Blocking P2 Factors)
- **File and line number**: [domain.py](file:///home/tsshih/mygits/quant/src/twquant/domain.py#L246-L315), [loader.py](file:///home/tsshih/mygits/quant/src/twquant/data/loader.py#L155-L215)
- **Description**: `DatasetName.VALUATIONS`（`pe`, `pb`, `dividend_yield`）由 `FinMindProvider` 獨立抓取並寫入 `valuations` 資料集，但 `MarketDataView` 沒有 `valuations` 欄位，`PointInTimeDataLoader.view()` 也完全沒有載入 `valuations`。P2 預設因子 `pe` 與 `pb` 將無法只透過 `MarketDataView` 取得估值資料。
- **Evidence**:
  - `tests/audit/test_architecture_and_contracts.py::test_market_data_view_exposes_valuations_for_phase2_pe_pb_factors` 失敗。
- **Reproduction steps**:
  ```bash
  uv run pytest tests/audit/test_architecture_and_contracts.py::test_market_data_view_exposes_valuations_for_phase2_pe_pb_factors -v
  ```
- **Expected behavior**: `MarketDataView` 應包含受 PIT 驗證的 `valuations: pd.DataFrame | None = None`（或系統統一將估值併入明確契約），並由 `PointInTimeDataLoader.view()` 依 `date <= as_of.date() AND available_at <= as_of` 載入。
- **Actual behavior**: `MarketDataView` 無 `valuations` 屬性，`loader.view()` 完全忽略儲存中的 `valuations` 資料集。
- **Recommended fix**: 在 `MarketDataView` 新增 `valuations` 欄位與 PIT 驗證，並在 `PointInTimeDataLoader.view()` 載入（套用相同 `lookback_days` 與 `available_at <= as_of` 過濾）。
- **Required regression test**: `tests/audit/test_architecture_and_contracts.py::test_market_data_view_exposes_valuations_for_phase2_pe_pb_factors` 及 PIT 估值截止時間測試。

---

### ISSUE-009
- **Severity**: P1 (High — Schema/Loader Contract Mismatch & Wrong `view.available_at`)
- **File and line number**: [schemas.py](file:///home/tsshih/mygits/quant/src/twquant/data/schemas.py#L55), [loader.py](file:///home/tsshih/mygits/quant/src/twquant/data/loader.py#L173-L204)
- **Description**:
  1. `DATASET_SCHEMAS[DAILY_PRICES].required_columns` 不含 `available_at`，故直接透過 `storage.write()` 寫入且通過 `DataValidator` 的 `daily_prices` 在 `PointInTimeDataLoader.view()` 會直接因 DuckDB `BinderException` 崩潰。
  2. `PointInTimeDataLoader.view()` 計算 `latest_avail` 僅參考 `prices["available_at"].max()`，忽略 `fundamentals`、`total_return_prices` 與 `corporate_actions`；若今日盤前公告新財報（`09:00`）而最新價格為昨日收盤（`T-1 13:30`），`view.available_at` 會錯報為 `T-1 13:30`（早於內含財報的 `available_at`）。
- **Evidence**:
  - 獨立診斷 Probe I 實測崩潰：`BinderException: Binder Error: Referenced column "available_at" not found in FROM clause!`
- **Reproduction steps**: 透過 `storage.write("daily_prices", df_without_available_at)` 寫入僅含 `required_columns` 的表，再呼叫 `PointInTimeDataLoader(storage, cal).view(as_of)`。
- **Expected behavior**: `PROCESSED` 層所有需 PIT 查詢的資料集應統一將 `available_at` 列為必要欄位（並由 `DataValidator` 強制檢查），且 `view.available_at` 應取所有已載入表之最大 `available_at`（上限為 `as_of`）。
- **Actual behavior**: `loader.view()` 直接拋出 DuckDB SQL `BinderException`，且 `view.available_at` 可能小於內含基本面之 `available_at`。
- **Recommended fix**: 將 `available_at` 納入 `PROCESSED` 層 schema 與 `DataValidator` 必要檢查，並彙總 `prices` / `total_return_prices` / `fundamentals` / `valuations` / `corporate_actions` / `security_master` 之最大 `available_at`。
- **Required regression test**: 新增驗證 `view.available_at >= max(all_included_available_at)` 及缺少 `available_at` 時 `DataValidator` 報錯之測試。

---

### ISSUE-010
- **Severity**: P1 (High — Off-by-One / Empty Result on `lookback_days`)
- **File and line number**: [loader.py](file:///home/tsshih/mygits/quant/src/twquant/data/loader.py#L165-L171)
- **Description**: `PointInTimeDataLoader.view(as_of, lookback_days=N)` 使用 `self._calendar.shift_trading_days(cutoff.date(), -(lookback_days - 1))` 推算 `min_date`。當 `cutoff.date()` 為非交易日（週六、週日或假日）或當日收盤前（如 `09:00`，當日收盤價尚未可用）時：
  - `lookback_days=1` 算出 `min_date = 週六`，查詢 `date >= 週六 AND date <= 週六` 直接回傳 **0 筆**。
  - `lookback_days=N` ($N \ge 2$) 則少回傳 1 個交易日（僅 $N-1$ 日），在 P2 動能因子（`N 日需 N+1 筆價格`）會導致缺值或錯算。
- **Evidence**:
  - `tests/audit/test_data_correctness.py::test_loader_lookback_on_non_trading_day_returns_latest_trading_day` 失敗：`assert 0 == 1`。
- **Reproduction steps**:
  ```bash
  uv run pytest tests/audit/test_data_correctness.py::test_loader_lookback_on_non_trading_day_returns_latest_trading_day -v
  ```
- **Expected behavior**: 先決定「截至 `as_of` 最新已收盤（可用）的交易日 `anchor_day`」（若 `as_of` 在非交易日或當日收盤前則回退至 `previous_trading_day`），再從 `anchor_day` 往回推 `-(lookback_days - 1)` 個交易日，確保精確回傳 `lookback_days` 個可用交易日。
- **Actual behavior**: 週六查詢 `lookback_days=1` 回傳空表。
- **Recommended fix**: 在計算 `min_date` 前先求 `anchor_day`（若 `not calendar.is_trading_day(cutoff.date())` 或 `cutoff < calendar.market_close(cutoff.date())`，取 `calendar.previous_trading_day(cutoff.date())`），再 `shift_trading_days(anchor_day, -(lookback_days - 1))`。
- **Required regression test**: `tests/audit/test_data_correctness.py::test_loader_lookback_on_non_trading_day_returns_latest_trading_day` 及盤中 `09:00` 查詢 `lookback_days=5` 回傳 5 日測試。

---

### ISSUE-011
- **Severity**: P1 (High — Provider Edge-Case Bug & Unhandled Parse Crash)
- **File and line number**: [providers.py](file:///home/tsshih/mygits/quant/src/twquant/data/providers.py#L355), [providers.py](file:///home/tsshih/mygits/quant/src/twquant/data/providers.py#L385), [providers.py](file:///home/tsshih/mygits/quant/src/twquant/data/providers.py#L480-L512)
- **Description**:
  1. `FinMindProvider.fetch()` 第 355 行寫作 `tuple(symbols) if symbols else (None,)`，傳入空串列 `symbols=[]` 時將意外發送無 `data_id` 的全市場 HTTP 請求（消耗配額並傳回非預期全市場資料），與 `InMemoryDataProvider` 語意衝突。
  2. `_parse_daily_prices` 第 385 行 `int(parse_tw_number(row["Trading_Volume"]))`（以及 `TWSEProvider` 第 610 行、`TPExProvider` 第 685 行）在成交量為 `None`/`"--"`/`NaN` 時會拋出未捕獲之 `ValueError`，未封裝為 `DataProviderError` 或正確處理。
  3. `_parse_fundamentals` 未呼叫 `normalize_dataframe_types()`，與其他解析器行為不一致。
- **Evidence**:
  - `tests/audit/test_data_correctness.py::test_finmind_empty_symbol_list_must_not_fetch_entire_market` 失敗：`AssertionError: symbols=[] unexpectedly issued HTTP calls: [{'dataset': 'TaiwanStockPrice', 'start_date': '2024-01-02', 'end_date': '2024-01-02'}]`。
- **Reproduction steps**:
  ```bash
  uv run pytest tests/audit/test_data_correctness.py::test_finmind_empty_symbol_list_must_not_fetch_entire_market -v
  ```
- **Expected behavior**: `symbols is None` 代表全市場、`symbols == []` 必須直接回傳空表且不發出 HTTP 請求；無效成交量字串須明確處理或轉為 `DataProviderError`。
- **Actual behavior**: `symbols=[]` 送出全市場請求。
- **Recommended fix**: 區分 `symbols is None` 與 `len(symbols) == 0`；對 `NaN` 成交量明確處理；統一於 `_parse_fundamentals` 呼叫型別正規化。
- **Required regression test**: `tests/audit/test_data_correctness.py::test_finmind_empty_symbol_list_must_not_fetch_entire_market`。

---

### ISSUE-012
- **Severity**: P1 (High — Silent Error Swallowing & Outdated Hardcoded TPEx Endpoint)
- **File and line number**: [providers.py](file:///home/tsshih/mygits/quant/src/twquant/data/providers.py#L604-L605), [providers.py](file:///home/tsshih/mygits/quant/src/twquant/data/providers.py#L645-L708)
- **Description**:
  1. `TWSEProvider.fetch()` 第 604 行 `if payload.get("stat") != "OK": continue` 將所有交易所錯誤（IP 限流、系統維護、格式異動）靜默吞掉並回傳空 DataFrame，無法區分「該月無資料」與「抓取失敗」，將造成增量同步靜默缺洞。
  2. `TPExProvider` 硬編碼舊版 `st43_result.php` 端點與 `aaData` 鍵（櫃買中心已改版新版 API），完全未檢驗回應狀態（缺 `aaData` 直接回空表），且缺少 `min_request_interval_sec` 節流（即使 `evaluate_data_sources()` 自己註明需 3–5 秒間隔）。
- **Evidence**:
  - `tests/audit/test_data_correctness.py::test_twse_provider_raises_on_api_error_instead_of_silently_empty` 失敗：`Failed: DID NOT RAISE DataProviderError`。
- **Reproduction steps**:
  ```bash
  uv run pytest tests/audit/test_data_correctness.py::test_twse_provider_raises_on_api_error_instead_of_silently_empty -v
  ```
- **Expected behavior**: 僅對明確的「查無資料」狀態回傳空列，其餘異常狀態一律拋出 `DataProviderError`；TPEx 端點須與現行官方 API 對齊並具備可設定節流機制。
- **Actual behavior**: 服務錯誤靜默回傳 0 筆。
- **Recommended fix**: 明確白名單「無資料」狀態字串（如 TWSE 之 `很抱歉，沒有符合條件的資料!`），其餘非 `"OK"` 一律拋出 `DataProviderError`；更新 TPEx 端點並加入與 `TWSEProvider` 一致之節流與回應結構檢驗。
- **Required regression test**: `tests/audit/test_data_correctness.py::test_twse_provider_raises_on_api_error_instead_of_silently_empty` 及 TPEx 錯誤回應與節流測試。

---

### ISSUE-013
- **Severity**: P1 (High — Incomplete Financial Data Validation / 驗證器嚴重漏檢)
- **File and line number**: [validator.py](file:///home/tsshih/mygits/quant/src/twquant/data/validator.py#L217-L265), [validator.py](file:///home/tsshih/mygits/quant/src/twquant/data/validator.py#L310-L415)
- **Description**: `DataValidator` 存在多項高風險漏檢：
  1. 未檢查 `np.isfinite()`：`high = +Inf` 或 `tr_close = +Inf` 皆滿足 `> 0` 與 `low <= open/close <= high`，直接通過驗證（`passed=True`）。
  2. 未檢查成交量（股）與成交金額（TWD）單位合理性：若 TPEx 張／千元未正規化造成 1,000 倍誤差，`turnover / volume` 遠離 `[low, high]` 區間，驗證器仍完全放行。
  3. 停牌列（`is_halted=True`）未檢查矛盾資料（例如 `volume > 0` 或 `close` 為 `NaN` / `<= 0`）。
  4. `historical_trading_day_gaps` 僅檢查全市場日期**聯集**（`set(valid_dates)`），只要有 1 檔股票有該日資料，其餘 1,999 檔全缺也不會觸發任何警告。
  5. 完全未實作 `SECURITY_MASTER`（如 `delisting_date < listing_date`、非法 `market`、缺 `available_at`）、`CORPORATE_ACTIONS`（如 `payment_date < ex_date`、負股利、`share_ratio <= 0`、缺 `available_at`）與 `VALUATIONS` 之專屬資料檢查。
- **Evidence**:
  - `tests/audit/test_data_correctness.py::test_validator_rejects_infinite_prices_and_unit_mismatch` 失敗：`AssertionError: DataValidator passed +Inf high price and 1000x turnover/volume error`。
- **Reproduction steps**:
  ```bash
  uv run pytest tests/audit/test_data_correctness.py::test_validator_rejects_infinite_prices_and_unit_mismatch -v
  ```
- **Expected behavior**: 所有數值欄位拒絕 `±Inf`；有成交量之列檢查 `low <= turnover / volume <= high`（允許合理四捨五入容差）；檢查停牌列一致性、單股覆蓋缺口，並補齊 `security_master` / `corporate_actions` / `valuations` 驗證規則。
- **Actual behavior**: `+Inf` 價格與 1,000 倍單位錯誤回報 0 errors (`passed=True`)。
- **Recommended fix**: 在 `DataValidator` 新增有限數值檢查、VWAP 單位一致性檢核、停牌一致性檢核、單股缺日統計，以及 `security_master` / `corporate_actions` / `valuations` 專屬檢核函式。
- **Required regression test**: `tests/audit/test_data_correctness.py::test_validator_rejects_infinite_prices_and_unit_mismatch` 及各資料集異常案例測試。

---

### ISSUE-014
- **Severity**: P1 (High — `RAW` Tier Integrity & Lack of True Incremental Watermark / Recovery)
- **File and line number**: [sync.py](file:///home/tsshih/mygits/quant/src/twquant/data/sync.py#L114-L126), [providers.py](file:///home/tsshih/mygits/quant/src/twquant/data/providers.py#L356-L358)
- **Description**:
  1. `DataSyncPipeline.sync_dataset()` 對 `StorageTier.RAW` 呼叫 `upsert_incremental()`，於寫入 `RAW` 前即執行型別正規化與 `drop_duplicates(keep="last")`，若外部供應商回傳重複衝突列或原始格式異常，在 `RAW` 層即遭靜默銷毀，喪失原始資料稽核與重算能力。
  2. `DataSyncPipeline` 沒有自動讀取已落地最新日期並僅抓取增量區間（含重疊緩衝）的 `update()` 方法；每次呼叫都需手動傳 `start_date`，若傳全區間會重複抓取整個歷史區間、耗盡 FinMind 600 req/hr 配額。
  3. 多標的抓取時（`FinMindProvider.fetch(symbols=[...])`）全部暫存於記憶體 `all_rows`，若在第 1,500 檔逾時或遭限流，前面已抓完的 1,499 檔全數遺失。
- **Evidence**:
  - `tests/audit/test_data_correctness.py::test_raw_tier_preserves_raw_provider_rows_without_silent_dedup` 失敗：`assert 1 == 2`。
- **Reproduction steps**:
  ```bash
  uv run pytest tests/audit/test_data_correctness.py::test_raw_tier_preserves_raw_provider_rows_without_silent_dedup -v
  ```
- **Expected behavior**: `RAW` 層應原樣保留供應商回傳紀錄（不做靜默去重與強制轉型），去重與正規化應僅發生在 `RAW -> PROCESSED`；增量同步應支援依既有最新日期自動推算續抓視窗並支援批次斷點寫入。
- **Actual behavior**: `RAW` 層在儲存前即丟棄重複衝突列；且缺乏自動增量水位計算與批次續傳。
- **Recommended fix**: `RAW` 層改以不正規化、不去重之不可變快照（或按批次/日期分檔）落地；為 `DataSyncPipeline` 新增 `update_dataset()`（依 `PROCESSED` 最大日期減去重疊視窗續抓）及按標的批次寫入 checkpoint。
- **Required regression test**: `tests/audit/test_data_correctness.py::test_raw_tier_preserves_raw_provider_rows_without_silent_dedup` 及增量水位不重抓歷史區間測試。

---

## P2 — Medium

### ISSUE-015
- **Severity**: P2 (Medium — Scalability & Storage Amplification at 2,000 Stocks × 10 Years)
- **File and line number**: [storage.py](file:///home/tsshih/mygits/quant/src/twquant/data/storage.py#L90-L99), [storage.py](file:///home/tsshih/mygits/quant/src/twquant/data/storage.py#L255-L375), [schemas.py](file:///home/tsshih/mygits/quant/src/twquant/data/schemas.py#L213-L254)
- **Description**: 針對目標負載（2,000 檔 × 10 年 ≈ 500 萬列日行情），現行 `ParquetDuckDBStorage` 有三大擴展性瓶頸：
  1. `compute_dataframe_sha256()` 將整份 DataFrame 排序並序列化為記憶體內 **CSV 字串**再編碼 UTF-8，且 `upsert_incremental()` 呼叫兩次（upsert 內一次 + `write()` 內再一次）。
  2. `normalize_dataframe_types()` 在每次 `write()`、`read()` 與 `query_dataset()` 對 `date` 與 `string` 欄位執行 Python `.map()` 迴圈。
  3. 單檔非分區版本複製：每次增量新增 1 個交易日（2,000 列）皆重寫整份 500 萬列 Parquet 並保留舊版（`v0001.parquet`, `v0002.parquet`, ...），1 年每日更新將使磁碟空間膨脹約 250 倍。
  4. `query_dataset()` 每次查詢皆重建 `duckdb.connect(":memory:")` 並重新掃描 Parquet，P2–P4 每日回測迴圈（2,500 次呼叫）將放大查詢開銷。
- **Evidence**: 實測基準結果詳見 [P0_P1_AUDIT.md](file:///home/tsshih/mygits/quant/docs/audit/P0_P1_AUDIT.md) 第 6 節（625k 列單次增量更新 20.1s、no-op 10.3s；500 萬列單次初始寫入即耗時 92.2s、磁碟 86.88 MB，每次增量更新磁碟翻倍）。
- **Reproduction steps**: 執行獨立基準測試腳本量測 50k / 625k / 5M 列之 `write`、`read`、`upsert_incremental` 與 `loader.view`。
- **Expected behavior**: 500 萬列下增量更新 1 日應在數秒內完成，無需將全表序列化為 CSV 字串兩次，且應具分區或壓實策略避免每日翻倍磁碟膨脹。
- **Actual behavior**: 500 萬列初始寫入 92.2s、增量更新耗時數分鐘且磁碟每次複製完整 86.88 MB。
- **Recommended fix**: 改以 PyArrow 串流分塊雜湊（或 DuckDB/Arrow 直接算 hash，且 `upsert_incremental` 不重複計算 hash 與排序）；向量化 `normalize_dataframe_types`（避免 `.map()`）；導入按年分區 Parquet（`year=YYYY/`）與可重用唯讀 DuckDB 連線（僅於必要時實作，避免過早最佳化）。
- **Required regression test**: 新增大型合成資料（如 500k 列）效能回歸基準測試，確認雜湊與排序僅執行一次。

---

### ISSUE-016
- **Severity**: P2 (Medium — Concrete Storage/Calendar Coupling & Unused `cache` Tier)
- **File and line number**: [loader.py](file:///home/tsshih/mygits/quant/src/twquant/data/loader.py#L29-L31), [sync.py](file:///home/tsshih/mygits/quant/src/twquant/data/sync.py#L70-L74), [validator.py](file:///home/tsshih/mygits/quant/src/twquant/data/validator.py#L488), [storage.py](file:///home/tsshih/mygits/quant/src/twquant/data/storage.py#L114-L116)
- **Description**:
  1. `PointInTimeDataLoader`、`DataSyncPipeline` 與 `DataValidator` 皆直接型別註記並依賴具體類別 `ParquetDuckDBStorage` 與 `TaiwanTradingCalendar`（呼叫了未定義於 `DataStorage` / `TradingCalendar` Protocol 的方法如 `query_dataset`、`upsert_incremental`、`list_datasets`、`get_version_record`、`shift_trading_days`、`market_close`），導致無法以其他 `DataStorage` 實作（例如 `config.py` 允許之 `storage: "memory"`）替換。
  2. `StorageTier.CACHE` 僅建立空目錄 `<data.path>/cache/`，全專案沒有任何快取寫入、讀取或版本失效機制。
- **Evidence**: `src/twquant/interfaces.py:72-91` 僅定義 `write`/`read`/`list_versions`，與 `loader.py` / `sync.py` 實際需求不符；全域搜尋 `StorageTier.CACHE` 僅出現於 `schemas.py:37` 定義。
- **Reproduction steps**: 檢視 `interfaces.py:72-104` 與 `loader.py:29-31`、`sync.py:70-74`。
- **Expected behavior**: Protocol 合約與實際使用一致；若保留 `StorageTier.CACHE` 則應定義明確快取鍵與版本失效規則（例如綁定 `content_sha256`），或於文件中明確標記待後續階段實作。
- **Actual behavior**: 資料層核心協調類別無法接受符合 `DataStorage` Protocol 的通用實作，且 `cache` 層為空殼。
- **Recommended fix**: 擴充或拆分 `QueryableDataStorage` / `VersionedDataStorage` Protocol，並在 `TaiwanTradingCalendar` / `TradingCalendar` 對齊 `shift_trading_days` 與開收盤時間方法；明確界定 `cache` 層生命週期與失效鍵。
- **Required regression test**: 以非 `ParquetDuckDBStorage` 的記憶體 `DataStorage` 實作驗證可替換性測試。

---

### ISSUE-017
- **Severity**: P2 (Medium — Synthetic Fixture Schema Violation)
- **File and line number**: [synthetic_market.py](file:///home/tsshih/mygits/quant/tests/fixtures/synthetic_market.py#L94-L101), [synthetic_market.py](file:///home/tsshih/mygits/quant/tests/fixtures/synthetic_market.py#L354-L366)
- **Description**: `generate_synthetic_market()` 所產生的 `security_master` DataFrame 缺少 `DATASET_SCHEMAS[SECURITY_MASTER]` 規定的必要欄位 `effective_date` 與 `available_at`，且 `SyntheticMarketBundle.build_view()` 直接回傳 `self.security_master.copy()` 而未執行任何 PIT 過濾。
- **Evidence**:
  - `tests/audit/test_architecture_and_contracts.py::test_synthetic_fixture_security_master_conforms_to_canonical_schema` 失敗：
    `AssertionError: synthetic_market.security_master fails validator: ["Missing required column(s): ['effective_date', 'available_at']"]`。
- **Reproduction steps**:
  ```bash
  uv run pytest tests/audit/test_architecture_and_contracts.py::test_synthetic_fixture_security_master_conforms_to_canonical_schema -v
  ```
- **Expected behavior**: 合成 fixture 產生的所有表皆應通過 `DataValidator` 驗證，且 `build_view()` 亦應維持 PIT 一致性。
- **Actual behavior**: `synthetic_market.security_master` 無法通過 `DataValidator`。
- **Recommended fix**: 在 `generate_synthetic_market()` 為 `security_master` 補齊 `effective_date` 與 `available_at`，並加入至少 1 檔合成下市股與 1 筆財報重編列，提升基礎測試覆蓋度。
- **Required regression test**: `tests/audit/test_architecture_and_contracts.py::test_synthetic_fixture_security_master_conforms_to_canonical_schema`。

---

### ISSUE-018
- **Severity**: P2 (Medium — Documentation / Metadata Discrepancy)
- **File and line number**: [providers.py](file:///home/tsshih/mygits/quant/src/twquant/data/providers.py#L194-L224), [providers.py](file:///home/tsshih/mygits/quant/src/twquant/data/providers.py#L566-L570), [providers.py](file:///home/tsshih/mygits/quant/src/twquant/data/providers.py#L660-L664)
- **Description**: `evaluate_data_sources()` 中 `twse` 的 `supported_datasets` 列出 `daily_prices`, `valuations`, `corporate_actions`, `trading_calendar`，`tpex` 列出 `daily_prices`, `valuations`, `corporate_actions`；但 `TWSEProvider.fetch()` 與 `TPExProvider.fetch()` 實際程式碼僅支援 `daily_prices`，呼叫其餘資料集一律拋出 `DataProviderError`。
- **Evidence**: `providers.py:194-199` vs `providers.py:566-570`；`providers.py:220-224` vs `providers.py:660-664`。
- **Reproduction steps**: 比對 `evaluate_data_sources()` 輸出之 `supported_datasets` 與 `TWSEProvider().fetch("trading_calendar", ...)` 行為。
- **Expected behavior**: `DataSourceAssessment` 應明確區分「供應商官方提供之資料集」與「本框架 Provider 已實作之資料集」，避免誤導呼叫端與稽核人員。
- **Actual behavior**: `supported_datasets` 欄位令人誤以為 `TWSEProvider` / `TPExProvider` 已實作 3–4 個資料集。
- **Recommended fix**: 將 `supported_datasets` 拆分為 `vendor_available_datasets` 與 `implemented_datasets`（或與實際 Provider 能力對齊）。
- **Required regression test**: 針對每個 `DataSourceAssessment`，自動驗證所有宣稱 `implemented_datasets` 不會因「unsupported dataset」拋出錯誤。

---

## P3 — Low

### ISSUE-019
- **Severity**: P3 (Low — Repository Hygiene, Environment Warning & SQL Surface)
- **File and line number**: `src/twquant/.domain.py.swp`, [CLAUDE.md](file:///home/tsshih/mygits/quant/CLAUDE.md#L1), [storage.py](file:///home/tsshih/mygits/quant/src/twquant/data/storage.py#L397-L415)
- **Description**:
  1. 工作目錄遺留未追蹤的 Vim swap 檔 `src/twquant/.domain.py.swp`，且 `.gitignore` 未忽略 `*.swp` / `*.swo`。
  2. `CLAUDE.md` 指示 `source venv/bin/activate`，而 `uv` 使用 `.venv/`，導致每次執行 `uv run` 都輸出 `warning: VIRTUAL_ENV=venv does not match the project environment path .venv`。
  3. `ParquetDuckDBStorage.query_dataset()` 直接以 f-string 拼接 `where_sql` 與 `order_by`（雖目前僅內部呼叫，但若日後暴露給外部查詢參數須防 SQL injection）。
- **Evidence**: `git status -s` 輸出 `?? src/twquant/.domain.py.swp`；執行 `source venv/bin/activate && uv run pytest -q` 出現上述 `VIRTUAL_ENV` 警告。
- **Reproduction steps**: 執行 `git status -s` 與 `source venv/bin/activate && uv run pytest -q`。
- **Expected behavior**: 工作目錄不含編輯器暫存檔、`.gitignore` 忽略 `*.swp`，環境指引一致無警告。
- **Actual behavior**: 遺留 `.domain.py.swp` 且每次 `uv run` 出現警告。
- **Recommended fix**: 移除 `src/twquant/.domain.py.swp`、於 `.gitignore` 加入 `*.swp` / `*.swo`、統一環境文件說明（呼叫 `./venv/bin/uv run` 或 `unset VIRTUAL_ENV`），並於 `query_dataset` docstring 註記 `where_sql`/`order_by` 僅接受受信任之內部 SQL 片段。
- **Required regression test**: 無需單元測試（可於 CI 檢查 `git status` 無暫存檔）。
