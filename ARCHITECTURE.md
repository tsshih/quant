# TWQuant V0.1 Architecture

本文件記錄 TWQuant V0.1 台股量化研究與回測框架之系統架構、模組邊界、依賴方向、時間語意、設計決策、規格檢查結果與資料取得風險。

---

## 1. 核心設計原則與優先順序

1. **Financial and accounting correctness**：現金、持倉股數、手續費、證交稅、應收現金股利與淨值必須嚴格守恆；禁止負現金、放空與使用還原價成交。
2. **Prevention of look-ahead and survivorship bias**：所有資料讀取皆受 `as_of` 與 `available_at <= as_of` 約束；決策時間、下單時間與成交時間於型別層強制分離。
3. **Clear module boundaries**：以 `typing.Protocol` 定義介面，由回測引擎協調、於入口依賴注入，避免隱性全域狀態。
4. **Testability and reproducibility**：固定 seed 的合成資料 fixtures、不可變設定與領域物件、設定檔雜湊（SHA-256），確保完全離線且可重現的單元測試。
5. **Extensibility**：資料供應商、因子、策略、投組建構、風控、費用與滑價模型皆可插拔替換，不需修改回測引擎。
6. **Performance optimization**：在正確性與介面清晰確立後，再針對熱路徑進行向量化或 DuckDB/PyArrow 查詢最佳化（不於 P0 過早最佳化）。

---

## 2. 模組責任與依賴方向

### 2.1 套件結構（src-layout，截至 P1.2A）

```text
src/twquant/
├── __init__.py            # 公開套件版本與核心匯出（掛載 NullHandler，無副作用）
├── cli.py                 # P1.2A Typer CLI（download, update, inventory, validate-data, inspect）
├── config.py              # Pydantic v2 嚴格設定模型與 YAML safe_load 載入器
├── domain.py              # 不可變核心領域型別與時間語意不變量（O(1) CoW 隔離）
├── interfaces.py          # 第 4 節模組邊界之 Protocol 介面與分析容器
├── logging.py             # 標準 logging 基礎設施（Asia/Taipei 時間戳）
└── data/                  # P1 資料層（Parquet + DuckDB + PIT Loader）
    ├── __init__.py
    ├── schemas.py         # 標準資料集名稱、TradingStatus、主鍵、時區契約與密鑰遮罩
    ├── calendar.py        # TaiwanTradingCalendar（官方 FMTQIK 交易日、市場交易日 lookback）
    ├── storage.py         # ParquetDuckDBStorage（RAW 原樣保留、PROCESSED 冪等 upsert、watermarks）
    ├── providers.py       # FinMind / TWSE / TPEx / OfficialSecurityMaster / InMemoryDataProvider（含退避重試與來源能力矩陣）
    ├── sync.py            # DataSyncPipeline（原樣 RAW、冪等 PROCESSED、按標的批次與水位增量更新）
    ├── validator.py       # DataValidator（OHLC、±Inf、VWAP 單位、停牌、IPO/下市界線、PIT 與缺口）
    └── loader.py          # PointInTimeDataLoader（離線 DuckDB 查詢與防存活者偏差）
```

> 仍不為 P2～P6 未實作模組預建空目錄或假實作；後續階段再依既有介面擴充 `universe/`, `factors/`, `strategies/`, `portfolio/`, `execution/`, `analysis/`, `reporting/`, `backtest/`。

### 2.2 依賴方向（Dependency Direction）

```mermaid
flowchart TD
    CLI["Entrypoints / CLI (P6)"] --> Engine["backtest.engine (P4)"]
    CLI --> Config["twquant.config (P0)"]
    CLI --> Logging["twquant.logging (P0)"]

    Engine --> Interfaces["twquant.interfaces (P0)"]
    Engine --> Domain["twquant.domain (P0)"]

    Data["data (P1)"] --> Interfaces
    Universe["universe (P2)"] --> Interfaces
    Factors["factors (P2)"] --> Interfaces
    Strategies["strategies (P3)"] --> Interfaces
    Portfolio["portfolio (P3-P4)"] --> Interfaces
    Execution["execution (P4)"] --> Interfaces
    Analysis["analysis (P2, P5)"] --> Interfaces
    Reporting["reporting (P5)"] --> Interfaces

    Interfaces --> Domain
    Config -.-> Domain
```

**依賴規則**：
- `domain.py` 為最底層，不依賴任何業務實作或 I/O 模組，僅依賴標準函式庫與 `pandas`。
- `interfaces.py` 僅依賴 `domain.py` 與標準型別／`pandas`，定義各邊界合約。
- `config.py` 僅依賴 `pydantic`、`PyYAML` 與標準函式庫，與具體實作解耦。
- `strategies` 僅接收 `scores: pd.Series` 與 `holdings: Sequence[str]`，**無權存取** `PortfolioState`、`ExecutionSimulator` 或未來標籤 `forward_returns`。
- `analysis` 獨立於 `strategies` 與 `backtest.engine`；未來報酬標籤（`forward_returns`）僅在 `analysis` 層計算與傳遞。
- `reporting` 僅讀取 `BacktestResult` 與 metadata 產出報表，不反向依賴策略或回測引擎。

### 2.3 模組責任合約

| 模組 | 主要介面（`twquant.interfaces`） | 責任摘要 |
|---|---|---|
| `config` | `load_config(path) -> AppConfig` | 載入與驗證 YAML 設定、拒絕未知欄位與不合理參數、產出設定 hash |
| `domain` | `MarketSnapshot`, `MarketDataView`, `Position`, `PortfolioState`, `Order`, `Fill`, `BacktestResult`, `CorporateAction` | 定義強型別不可變領域容器與財務／時間不變量 |
| `data` | `DataProvider`, `DataStorage`, `TradingCalendar`, `MarketDataLoader` | 下載原始資料、版本化落地、交易日曆與 `as_of` 時間隔離檢視 |
| `universe` | `UniverseFilter` | 依 PIT `MarketDataView` 篩選合格普通股 `pd.Index`（支援 20 日均成交金額、252 日上市天數、最新收盤價與歷史上市狀態，禁止直連 Provider/Storage/DuckDB） |
| `factors` | `Factor`, `FactorEngine` | 以 `MarketDataView` 計算單因子，在合格股票內標準化與加權 |
| `strategies` | `Strategy` | 依分數與既有持股輸出有序目標名單（含保留排名規則） |
| `portfolio` | `PortfolioConstructor`, `RiskModel`, `AccountingEngine` | 目標權重配置、集中度／現金限制與帳務／公司行動更新 |
| `execution` | `FeeModel`, `SlippageModel`, `ExecutionSimulator` | 依市場快照模擬成交、部分成交或拒單並記錄原因 |
| `analysis` | `FactorAnalyzer`, `PerformanceEvaluator` | 單因子 IC／分組分析（使用未來標籤）與投組績效評估 |
| `reporting` | `ReportGenerator` | 讀取回測結果與 metadata 輸出 HTML 報告 |
| `backtest` | `BacktestEngine` | 依日序協調上述元件執行完整回測 |

---

## 3. 時間語意（Time Semantics）與時區契約

所有領域與處理層時間戳皆強制使用 **`Asia/Taipei` (`UTC+08:00`)** 的 timezone-aware `datetime`：

### 3.1 明確時區處理規則（`normalize_timestamp_series` / `ensure_taipei_datetime`）

| 輸入類型 | 處理規則 |
|---|---|
| **Naive `datetime` / naive `datetime64` / 無時區偏移字串** | 預設一律拋出 `ValueError`，**嚴禁靜默視為 UTC（避免本地時間偏移 +8 小時）**。僅於供應商邊界顯式宣告 `source_tz` 合約時方得在地化轉換。 |
| **UTC `datetime`（含 `Z` / `+00:00`）** | 視為明確絕對時刻，精確轉換為 `Asia/Taipei`（`+08:00`）。 |
| **`Asia/Taipei` `datetime`（`+08:00`）** | 原樣保留，零偏移。 |
| **Date-only 值（`datetime.date` / `YYYY-MM-DD`）** | 於日期欄位維持 `datetime.date`；於 `timestamp_columns` 直接拒絕。基本面 date-only `published_at` 於 `DataSyncPipeline` 轉為本地台灣午夜 `00:00:00+08:00` 並將 `available_at` 推延至**下一交易日開盤 `09:00:00+08:00`**。 |
| **Unknown（`None` / `pd.NaT`）** | 保留為具 `Asia/Taipei` 型別之 `pd.NaT`，絕不虛構或回填為 `period_end`，於 PIT 查詢時嚴格排除。 |

### 3.2 時間語意區分

框架嚴格區分資料時間與交易生命週期時間：

1. **`effective_at` / `effective_date`（事件生效時間）**：證券主檔異動、產業分類調整、下市日（`delisting_date`）或公司行動於市場生效之日期／時間。
   - `delisting_date` 定義為**下市生效日**：`as_of.date() < delisting_date` 時標的屬歷史活躍成員；`as_of.date() >= delisting_date` 起排除於活躍名單。
   - 未來 `delisting_date > as_of.date()` 在未具明確公告時間戳（`delisting_announced_at <= as_of` / `delisting_available_at <= as_of`）前，於 `PointInTimeDataLoader` 一律採保守遮蔽政策設為 `None`，且 `MarketDataView` / `MarketSnapshot` 直接拒絕未經公告之未來 `delisting_date`。
2. **`published_at`（公開公告時間）**：財報、月營收或事件正式對外公告時間；未知時保持 `NaT`，絕不以 `period_end` 代填。
3. **`available_at`（資料可用時間）**：該筆行情、估值、財報、主檔或公司行動可供決策使用的最早時間。
   - 若僅有公告／快照日期（如 date-only 基本面或 FinMind `TaiwanStockInfo` 快照更新日 `effective_date`），採保守政策設為**下一交易日開盤 `09:00:00+08:00`**（絕不往前追溯生效）。
   - `PROCESSED` 層所有 PIT 表（`daily_prices`、`total_return_prices`、`valuations`、`fundamentals`、`security_master`、`corporate_actions`）均將 `available_at` 列為必要欄位；`MarketDataView.available_at` 取所有已載入資料集之最大 `available_at`（上限為 `as_of`）。
4. **`as_of` / `decision_time`（查詢與決策時間）**：策略計算訊號與決定目標持股的點時截止點，通常為交易日 $T$ 收盤（`13:30:00+08:00`）。盤中（`< 13:30:00+08:00`）若當日行情缺少 `available_at` 欄位，`MarketDataView` 與 `MarketSnapshot` 直接拒絕以防前視當日收盤價。
5. **`order_time`（下單時間）**：依據決策產出待執行訂單的時間，強制滿足 `order_time >= decision_time`。
6. **`execution_time`（成交／拒單時間）**：模擬撮合發生時間，於 V0.1 預設為 $T+1$ 開盤（`09:00:00+08:00`）。`Fill` 強制滿足 **`decision_time <= order_time < execution_time`**，於型別層直接杜絕同收盤前視成交。
7. **`valuation_time`（估值時間）**：`Position` 與 `PortfolioState` 依當下市價計算淨值（NAV）的時間，通常為交易日收盤（`13:30:00+08:00`）。

### 3.3 `MarketDataView` / `MarketSnapshot` 所有權、可變性、空資料與 Lookback 語意

- **所有權與防突變（O(1) Copy-on-Write）**：`MarketDataView`（`prices`, `total_return_prices`, `fundamentals`, `valuations`, `security_master`）與 `MarketSnapshot`（`bars`）於建構與每次屬性讀取時，在 pandas >= 3.0 皆以 `df.copy(deep=False)` 產生 O(1) Copy-on-Write 淺層控制代碼（底層緩衝區唯讀共享，無全歷史深拷貝開銷；pandas 2.x 未啟用 CoW 時自動退回深拷貝）。呼叫端或下游因子就地修改 DataFrame 絕無法污染已驗證之領域物件。
- **空資料集一致性**：`MarketDataView.prices` 永遠為 `pd.DataFrame`（查無資料時為保留欄位結構之空表）；可選表（`total_return_prices`, `fundamentals`, `valuations`, `security_master`）在儲存層不存在時為 `None`，在儲存層存在但 `as_of` 篩選結果為 0 列時為空 `pd.DataFrame`。所有表皆為空時 `view.available_at == view.as_of`。
- **研究範圍隔離與三層資料語意（Raw / Processed / Research-Eligible）**：
  - 預設研究市場範圍為 `DEFAULT_RESEARCH_MARKETS = ("TWSE", "TPEX")`。
  - `StorageTier.RAW` 原樣保留供應商回傳紀錄（禁止靜默刪除或修改異常 OHLC）；`StorageTier.PROCESSED` 完整保留所有紀錄並依歷史 `security_master`（支援多列市場轉板如 `EMERGING -> TWSE`、`TPEX -> TWSE`）標註 `market`、`research_eligible`、`exclusion_reason`、`quarantine_reason` 與 6 態 `trading_status`（`TRADING`, `SUSPENDED`, `NO_TRADE`, `NOT_LISTED`, `DELISTED`, `UNKNOWN`）。無佐證之上市前紀錄標註為 `market="UNKNOWN"`、`research_eligible=False`、`trading_status="NOT_LISTED"`（絕不假設必屬興櫃）。
  - `PointInTimeDataLoader` 於查詢層過濾 `research_eligible = TRUE` 且 `market IN research_markets`，`MarketDataView` 於領域建構層再次驗證拒絕任何 `research_eligible=False` 或範圍外市場觀測值，確保因子 lookback 窗口絕不混入上市前或興櫃價格（不將此防線完全延後至 `UniverseFilter`）。
- **驗證狀態聚合（`ValidationStatus`）**：`DataValidator` 分別回報 `raw_row_count`、`row_count`、`eligible_row_count`、`excluded_row_count`、`quarantined_row_count`、`error_count`、`warning_count`、`status`（`PASS` / `WARN` / `FAIL` / `NOT_VERIFIED`）與 `research_ready`。已隔離之範圍外歷史異常保留為可見 `WARNING` 而不誤判有效上市資料不可用；研究資格內資料之任何 OHLC 違反仍強制判定 `ERROR` / `FAIL` / `research_ready=False`。
- **上市年齡下界與停牌語意**：若官方下市表缺少原始 `listing_date`，保留為 `None` 並由 `assess_listing_age_eligibility()` 依已觀測合格交易日數下界區分 `KNOWN_ELIGIBLE`、`KNOWN_INELIGIBLE` 與 `UNKNOWN`（絕不以首筆行情日冒充 IPO 日）。缺漏交易日與零成交量 `NaN` OHLC 僅在具已確認官方 `trading_halts` 紀錄時方歸類為 `SUSPENDED` / `confirmed_suspension_no_bar`，禁止僅憑缺資料推論停牌或合成 OHLC。
- **標準成交量與成交金額口徑**：`volume`（`int`）與 `turnover`（`float`，TWD）採全市場每日成交股數（`成交股數`）與成交金額（`成交金額(元)`），對齊 TWSE `STOCK_DAY` 與 TPEx `afterTrading/dailyQuotes`（與 FinMind 100% 精確一致）。
- **公司行動、三軌價格表示與每日估值（Phase 1.2B）**：
  - 模組分離：`src/twquant/data/corporate_actions.py`（純函式正規化、跨來源去重、PIT 修訂解析與同日事件排序）與 `src/twquant/data/adjustments.py`（純函式前向分割還原價與前向總報酬指數計算）完全獨立於 Provider、Storage 與 CLI。
  - 三軌價格嚴格分離：(1) 原始價（`daily_prices`，永不修改）；(2) 前向分割還原價（`adj_open/high/low/close`，僅調整股數變動，不納入現金股利）；(3) 前向總報酬指數（`total_return_index` / `tr_close`，預設起點 `100.0`，除息日毛額再投資口徑，與 P4 投資組合應收股利帳務分離）。
  - **分段總報酬指數（EXP002A.1，`tri_segment_id`）**：`total_return_prices` 新增整數 `tri_segment_id`（`twquant_tri_v2_segmented`）。明確不支援公司行動（`UNSUPPORTED_CORPORATE_ACTION`，如缺條款減資、現增、合併）於當日標記 `tri_segment_id=-1`、`is_adjustment_valid=False`、`NaN`，並允許於下一可信交易日（具 `COMPLETE` 覆蓋且無新不支援／無效事件）遞增段號以 `100.0` 重啟（`daily_total_return=NaN`、`tr_open_exit=NaN`，絕不虛構首日報酬）；未解決不確定性（`UNVERIFIED_CORPORATE_ACTIONS`、`INVALID_EVENT`）仍禁止自動恢復。所有跨段區間計算（`compute_tri_window_return`、動能因子與前瞻標籤）一律阻斷（`CROSS_SEGMENT_DISCONTINUITY`），絕不對不同段號之 TRI 相除。詳見 [docs/experiments/EXP002A_1_TRI_SEGMENTS.md](docs/experiments/EXP002A_1_TRI_SEGMENTS.md)。
  - 每日估值（`valuations`）明確區分 `VALID`、`ZERO`、`NEGATIVE`（保留負 PE）、`MISSING`、`INVALID_DENOMINATOR`（TWSE `'-'` 與 FinMind `PER=0.0` 正規化為 `NaN`）與 `NOT_APPLICABLE`（ETF），並與 `total_return_prices` 同受研究市場範圍隔離與 `available_at <= as_of` 約束。詳見 [docs/data/CORPORATE_ACTIONS.md](docs/data/CORPORATE_ACTIONS.md) 與 [docs/data/PRICE_ADJUSTMENT.md](docs/data/PRICE_ADJUSTMENT.md)。
- **`lookback_days=N` 市場交易日語意**：定義為截至 `as_of` 最新可用之 **`N` 個市場交易日**（依 `TaiwanTradingCalendar.latest_available_trading_day(as_of)` 與 `latest_trading_days(anchor, N)` 計算）：
  - 交易日收盤後（`>= 13:30+08:00`）：以當日為 `anchor_day`；60 日報酬請求 `lookback_days=61` 可精確取得 61 個有效市場交易日。
  - 交易日開盤前／盤中（`< 13:30+08:00`）、週末、國定假日：自動回退至前一交易日為 `anchor_day`。
  - 歷史不足 `N` 日時回傳全部可用交易日（不崩潰）；早於日曆首日時回傳空表。
  - **單股停牌不視為市場缺日**：市場交易日窗口嚴格由交易日曆界定，不因個別股票停牌而往外延長窗口。

---

## 4. 規格檢查結果、設計決策與合理假設

以下記錄審查 `SPEC.md` 時發現的潛在矛盾、模糊處及對應的設計決策：

### 4.1 規格模糊處與假設

1. **`portfolio.leverage` 與 `portfolio.cash_reserve` 的關係**
   - 觀察：SPEC 第 1 節排除槓桿，但預設設定包含 `leverage: 1.0` 與 `cash_reserve: 0.0`。
   - 決策：`PortfolioConfig` 限制 `0.0 < leverage <= 1.0`（禁止 > 1.0 槓桿）及 `0.0 <= cash_reserve < 1.0`。若使用者調整 `cash_reserve > 0` 而維持 `leverage = 1.0`，設定層不報錯；於 P3 投組建構時定義最大可投資曝險為 `min(leverage, 1.0 - cash_reserve)`。
2. **`factors.items[*].window` 與可擴充因子名稱**
   - 觀察：預設設定中 `mom_60` 有 `window: 60`，但 `revenue_yoy`、`roe`、`pe` 未設 `window`。
   - 決策：`FactorItemConfig.window` 為 `int | None = None`，若有提供則嚴格檢查 `> 0`。`FactorItemConfig.name` 保留為非空字串而非封閉 Enum，以符合「新增因子不改回測引擎」的擴充性；各因子對 `window` 是否必填由 P2 因子工廠於建構時檢查。
3. **`factors.winsorize` 型別定義**
   - 觀察：預設設定為 `winsorize: null`，未明定非空格式。
   - 決策：支援 `None`、對稱分位數浮點數 `float`（嚴格要求 `0.0 < v < 0.5`，代表雙尾截斷比例），或結構化 `WinsorizeConfig(method, lower, upper)`（`extra="forbid"`）。不允許模糊數值（如 `>= 0.5` 的單一浮點數），避免分位數與倍數標準差混淆。
4. **整張（`lot_size`）與零股（Odd-Lot）設定**
   - 觀察：SPEC 第 8 節要求整張與零股分開設定成交假設，但第 5 節預設 YAML 僅有 `execution.lot_size: 1000`。
   - 決策：`ExecutionConfig` 支援選擇性巢狀欄位 `odd_lot: OddLotConfig`（預設 `enabled=False`，含 `price_proxy`、`min_commission`、`slippage`），確保 `configs/default.yaml` 完全相容且拒絕未知鍵。
5. **`backtest.end_date` 順序檢查**
   - 觀察：`end_date` 可為 `null`（代表最新完整可用交易日）。
   - 決策：當 `end_date` 非 `None` 時檢查 `end_date >= start_date`，拒絕倒置日期（`end_date < start_date`）。
6. **`execution.price` 防前視限制**
   - 決策：V0.1 僅允許 `execution.price == "next_open"`，於設定層即阻斷同日收盤成交設定。
7. **數值精度與貨幣單位**
   - 決策：所有股數使用 `int`（禁止小數股），價格、金額與費用使用有限 `float`（拒絕 `NaN`/`Inf`），並顯式標註 `Currency.TWD`。P4 帳務層再統一規定台股手續費無條件捨去／四捨五入至整數元與證交稅取整規則。
8. **Python 環境與 `uv` 工具鏈**
   - 觀察：工作區既有 `CLAUDE.md` 指定使用 `venv/`，而 `SPEC.md` 要求使用 `uv`、`uv.lock` 與 `uv sync`。
   - 決策：保留現有 `venv/` 不刪除，並透過 `uv` 維護 `pyproject.toml` 與 `uv.lock`；`.gitignore` 同時忽略 `venv/` 與 `.venv/`，確保 `uv sync` 與 `uv run` 命令皆可完整執行。

---

## 5. 技術風險與台股資料取得限制（P1～P6 預警）

1. **存活者偏差與下市櫃結算資料缺口（Survivorship & Delisting Risk）**
   - 免費公開資料源常遺漏歷史已下市櫃公司或缺少下市最終結算方式（現金收購、換股合併、破產歸零）。
   - 對策：P1 須記錄上市／下市日期與來源覆蓋範圍；P4 遇到缺少下市處置資訊時須明確報錯或標記未結算，禁止靜默忽略或沿用最後收盤價。
2. **基本面 Point-in-Time（PIT）公告時間與財報重編**
   - 台灣月營收法定公告期限為次月 10 日（遇假日順延），季報為 5/15、8/14、11/14、3/31。部分資料源僅提供財報期末日 `period_end` 或覆寫重編後數字。
   - 對策：`MarketDataView` 強制要求每筆基本面均具非空 `available_at <= as_of`；若來源無法提供公告日，於 P1 明確列為阻塞／限制，不得以期末日回填。
3. **台股公司行動複雜度（配股、現金減資、彌補虧損減資）**
   - 台股常見現金減資與股票股利，與美股單純拆股不同。
   - 對策：`MarketDataView` 將原始交易價 `prices` 與含權息報酬價 `total_return_prices` 明確分離；P4 一律使用原始價成交並透過 `CorporateAction` 調整股數、應收現金與帳務。
4. **資料來源限流、授權與格式變動**
   - FinMind 免費方案具每小時請求上限，且部分進階資料集受方案限制；TWSE／TPEx 官方 API 具請求頻率限制與民國年／歷史格式變動。
   - 對策：P1 採原始層（raw）與處理層（processed）Parquet 分離落地，實作冪等增量更新與版本紀錄，測試全程離線化。
5. **歷史交易制度變遷**
   - 台股漲跌幅限制於 **2015-06-01** 由 ±7% 放寬至 ±10%（正好落於預設起始日 `2015-01-01` 之後）；盤中零股交易於 **2020-10-26** 才上線。
   - 對策：P4 漲跌停判斷優先採用資料源提供之當日漲跌停價而非寫死 ±10%；盤中零股上線前若啟用零股模擬須註明代理價格假設。
6. **證券類別稅率差異**
   - 普通股賣出證交稅為 `0.3%`，ETF（如 `0050`）為 `0.1%`；基準報酬與個股交易成本口徑須於 P5 報告中明確揭露。

---

## 6. P1 資料層設計與來源評估（FinMind / TWSE / TPEx）

### 6.1 儲存分層與冪等增量更新

- 本地目錄劃分為 `<data.path>/{raw,processed,cache}/<dataset>/`，每個資料集維護 `_manifest.json`（記錄 `version`、`content_sha256`、`row_count`、`created_at` 及 `source`/`source_version`/`fetched_at`）與版本化 `.parquet`。
- `ParquetDuckDBStorage.write_raw_snapshot()` 於 `StorageTier.RAW` 原樣保留供應商回傳列（不執行去重與強制型別轉型，並自動過濾所有認證密鑰參數），同時維持同內容雜湊冪等；`upsert_incremental()` 於 `StorageTier.PROCESSED` 依標準主鍵去重並以 `_watermarks.json` 追蹤各標的同步水位（僅於寫入成功後推進水位）。完整管線與來源能力矩陣見 [docs/data/DATA_PIPELINE.md](docs/data/DATA_PIPELINE.md) 與 [docs/data/DATA_SOURCES.md](docs/data/DATA_SOURCES.md)。
- `FinMindProvider._parse_security_master()` 明確區分快照更新日 `effective_date` 與 IPO `listing_date`（絕不以 `date` 冒充 `listing_date`），完整保留前導零（如 `"0050"`）並保守分類 `etf`、`etn`、`preferred`、`warrant`、`dr`、`fund_or_reit`、`common_stock` 與 `unknown`；缺漏之 `listing_date` 與 `unknown` 類別會由 `DataValidator` 與 `PointInTimeDataLoader` 輸出診斷警告，而非靜默清空股票池。
- 查詢時透過暫時性記憶體內 `duckdb.connect(":memory:")` 直接讀取目標版本 Parquet 並設定 `TimeZone = 'Asia/Taipei'`，避免持久化 `.duckdb` 檔案鎖定衝突且支援完全離線讀取。`PointInTimeDataLoader` 先透過 PyArrow metadata 檢查必要 PIT 欄位存在性再執行查詢，避免洩漏底層 DuckDB `BinderException`。

### 6.2 FinMind / TWSE / TPEx 評估摘要（同步建置於 `evaluate_data_sources()`）

| 來源 | 歷史範圍 | API 速率限制 | 授權與使用條款 | 主要缺口與阻塞項 |
|---|---|---|---|---|
| **FinMind** | 日行情、月營收多數可達 2015 年以前；季報與估值深度依個股與方案而異 | 匿名 ~300 次/時；免費註冊 Token **600 次/時**；更高額度需付費方案 | Python Client 為 Apache-2.0；資料源自 TWSE/TPEx（芬麥數據），免費方案限個人研究，商業轉發須授權 | 1) 免費端點缺乏完整已下市櫃股票與下市結算價；2) `TaiwanStockFinancialStatements` 之 `date` 為財報期末日 `period_end` 而非公告日（實作上嚴禁代填 `available_at`）；3) 財報重編多為覆寫而非完整 PIT 版本 |
| **TWSE 官方** | `STOCK_DAY` 可查個股歷史月行情，OpenAPI 提供近期彙整表 | 無正式公開配額，連續高頻抓取會遭 IP 限流／封鎖（建議間隔 >= 3–5 秒） | 臺灣證券交易所公開資訊／政府開放資料條款，商業再散布須授權 | 1) 僅含上市股票（不含上櫃）；2) 現行端點偏向活躍上市名單，歷史下市股票易缺漏；3) 採民國年與偶發欄位變動；4) 不直接提供含公告時間戳的 PIT 季報重編 |
| **TPEx 官方** | 上櫃日行情涵蓋 2015+，歷史端點曾改版 | 無正式公開配額，快速抓取會限流（建議間隔 >= 3–5 秒） | 櫃買中心公開資料條款 | 1) 僅含上櫃股票（需與 TWSE 合併）；2) 歷史下市上櫃標的與結算資訊缺口；3) 舊版端點成交量為「張」且成交金額為「千元」，須顯式正規化為「股」與「元」 |

### 6.3 Phase 1.2B.1 資料完整性、PIT 衍生計算與覆蓋度架構

- **可重用覆蓋度管理（`src/twquant/data/coverage.py`、`docs/data/DATA_COVERAGE.md`）**：
  - 於 `<data.path>/processed/<dataset>/_coverage.json` 原子性追蹤 `(dataset, symbol, start_date, end_date, provider, capabilities, status, retrieved_at, data_version, row_count, is_empty_authoritative)`，明確區分 `COMPLETE`、`PARTIAL`、`NOT_FETCHED`、`FAILED` 與 `UNKNOWN`（既有舊資料集絕不偽造覆蓋度）。
  - 衍生報酬管線於標記 `VALID` 前必檢核公司行動覆蓋度；未驗證覆蓋度之標的改標記 `UNVERIFIED_CORPORATE_ACTIONS`（`is_adjustment_valid=False`、`NaN`），並於 `ValidationReport` 分別輸出 `raw_price_ready`、`adjusted_price_ready`、`total_return_ready` 與 `valuation_ready`。
- **權威性 PIT 衍生計算路徑（`PointInTimeDataLoader`）**：
  - `view(as_of)` 先檢驗預先計算之 `total_return_prices` 是否與當前相依版本（`daily_prices_version`、`corporate_actions_version`、`corporate_actions_coverage_sha256`、`research_markets`）完全相容，且不存在 `available_at IS NULL`、未來修訂或遲到事件影響 `<= max_date`；只要無法嚴格證明相容，即改由 PIT 過濾後之原始價與事件即時計算，並以完整相依版本鍵快取。
- **共用歷史市場別解析器（`src/twquant/data/market_membership.py`）**：
  - 抽離單一真實來源之 `resolve_symbol_market_on_date()` / `resolve_historical_market_membership()`，由 `daily_prices`、`valuations` 及未來 Phase 1.2C `fundamentals` 共用，嚴格依觀測日期判定 `[listing_date, delisting_date)` 與多列市場轉換（`EMERGING -> TWSE`、`TPEX -> TWSE`），禁止僅依最新 `security_master` 列回推歷史市場別。
- **嚴格研究範圍與明確遷移路徑**：
  - `MarketDataView`、`MarketSnapshot`、`PointInTimeDataLoader.view()` 與 `snapshot()` 一致強制 `strict_research_scope`（檢查非空 `research_eligible` 與 `market` 欄位）；提供 `reclassify_dataset_market_eligibility()` 作為舊資料集明確遷移升級路徑。
- **統一主鍵與實體／經濟去重分離（`resolve_primary_keys()`）**：
  - `corporate_actions` 於 `schemas.py`、`storage.write()`、`storage.upsert_incremental()` 與 `validator.py` 統一使用實體主鍵 `("event_id", "revision", "source")`，允許多供應商與多修訂版並存；財務計算端一律經 `deduplicate_corporate_actions(df, as_of)` 剔除 `available_at=NaT` 並依最高修訂與來源權威度擇一，確保單一經濟事件僅計入一次。
- **保守增量失效（`compute_incremental_adjusted_and_total_return()`）**：
  - `_find_earliest_dirty_index()` 逐列比對日期序列、OHLC 數值、覆蓋度狀態及已解析事件輸出，並掃描整個 clean prefix 延續中斷狀態（如 `UNSUPPORTED_CORPORATE_ACTION` 跨停牌日），確保增量計算與全量重算完全一致。

### 6.4 Phase 1.2B.2 財務計算正確性與供應商語意

- **開盤對開盤持有期報酬分離（`AUDIT-1.2B-004`）**：
  - 於 `total_return_prices` 明確分離 `tr_open_entry = TRI_t * (O_t / P_t)`（除息後開盤進場指數、具視窗獨立性，亦為 `tr_open` 預設值）與 `tr_open_exit = TRI_{t-1} * (O_t * S_t + C_t) / P_{t-1}`（含權息開盤出場指數）。
  - 提供純函式 `compute_open_to_open_holding_return()`，嚴格依 `(entry_date, exit_date]` 事件區間與實際開／收盤價計算精確開盤對開盤含息報酬，並與 `MarketDataView` 嚴格隔離（禁止將未來標籤暴露於 PIT 因子輸入介面）。
- **跨日連續公司行動時間序列組合（`AUDIT-1.2B-007`）**：
  - `compose_chronological_events()` 依 `ex_date` 嚴格升序分組：同日事件共享進入當日之持股數基礎（避免同日配息＋拆股重複轉換），跨不同日期（如停牌期間先拆股後配息）則由前期股數轉換放大後期現金股利，停牌期間現金未再投資而不偽造中間再投資價格。
- **供應商日期、面額與能力語意（`AUDIT-1.2B-009`）**：
  - `FinMindProvider._parse_dividends()` 嚴格區分 `CashExDividendTradingDate` 與 `StockExDividendTradingDate`（絕不以除息日替代缺漏之除權日），並移除硬編碼 `/10.0` 面額假設，改由官方 TWSE `t187ap03_L` / TPEx `mopsfin_t187ap03_O` 解析 `par_value_twd`（搭配歷史 `面額變更` 歧義防呆）。
  - `FinMindProvider._fetch_all_corporate_actions()` 於 `symbols=None` 嘗試抓取減資資料，若 API 拒收（免費方案 HTTP 400）則明確自 `last_fetch_capabilities` 移除 `CAPITAL_REDUCTION` 並傳遞至 `_coverage.json` 標為 `PARTIAL`，絕不與成功空回應混淆。
- **七態估值分類與異常事件安全載入（`AUDIT-1.2B-010`）**：
  - `ValuationMetricStatus` 支援 7 態（`VALID`、`ZERO`、`NEGATIVE`、`MISSING`、`INVALID_DENOMINATOR`、`NOT_APPLICABLE`、`UNKNOWN`）；跨所有供應商將 `pe == 0.0` / `pb == 0.0` 統一正規化為 `(NaN, INVALID_DENOMINATOR)`，保留 `dividend_yield == 0.0` 為 `ZERO`、負數 PE/PB 為 `NEGATIVE`，並於 `raw_pe`/`raw_pb`/`raw_dividend_yield` 保留原始供應商字元；`CorporateAction` 與 `PointInTimeDataLoader` 安全承載已保存之 `INVALID` 公司行動而不崩潰。

### 6.5 Phase 1.2B.3 最終定向正確性修復（`AUDIT-1.2B-FINAL-001` ~ `008`）

- **歷史面額來源標記與防呆強化（`FINAL-001`）**：`security_master` 新增 `par_value_provenance`（`CURRENT_SNAPSHOT` / `HISTORICAL_VERIFIED` / `UNKNOWN`），單一 `CURRENT_SNAPSHOT` 非 10 元面額（如 `4763`）不得靜默驗證歷史股票股利；顯式 `par_values` 亦必經 `DataSyncPipeline._resolve_stock_dividend_par_values()` 交叉檢核後續 `面額變更` 分割。
- **開盤對開盤 PIT 一致性（`FINAL-002`）**：`compute_open_to_open_holding_return(as_of=...)` 同步對 `daily_prices` 執行 `date <= as_of.date()` 與 `available_at <= as_of` 截斷，避免未來價格洩漏。
- **完整區間覆蓋與嚴格就緒閘道（`FINAL-003`、`FINAL-004`）**：新增 `CoverageAssessment.covers_interval(start_exclusive, end_inclusive)` 檢驗 `(prev_valid_date, row_date]` 與 `(entry_date, exit_date]` 內所有日曆日（含休市與停牌日）；CLI、Pipeline、Loader 與 Validator 對從未抓取之 `corporate_actions` 及 0 筆有效列／含 `UNVERIFIED_CORPORATE_ACTIONS` 之衍生表強制阻斷 `total_return_ready`。
- **預計算失效、增量邊界與確定性去重（`FINAL-005`、`FINAL-006`、`FINAL-007`）**：`_is_materialized_tr_pit_compatible()` 不再因缺乏 `corporate_actions` 而跳過檢查，一律驗證 `daily_prices_version`、`security_master_version`、`corporate_actions_version`、`corporate_actions_coverage_sha256`、`research_markets` 與歷史遲到價格；`_find_earliest_dirty_index()` 同步偵測尾端停牌日新事件與 `base_index` 變更；`deduplicate_corporate_actions()` 以 `(source, source_event_id)` 確保排列不變性並於同級來源實質衝突時記錄 `WARNING`。
- **原子性全量／局部重建（`FINAL-008`）**：`build_total_return_prices()` 改採 `storage.write(..., force_new_version=True)` 原子取代（不再以 `upsert_incremental()` 保留已剔除或重分類之陳舊列），並支援 `symbols=[...]` 局部重建而不觸碰 `StorageTier.RAW`。
