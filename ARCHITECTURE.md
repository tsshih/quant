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

### 2.1 P0 套件結構（src-layout）

```text
src/twquant/
├── __init__.py       # 公開套件版本與核心匯出（掛載 NullHandler，無副作用）
├── config.py         # Pydantic v2 嚴格設定模型與 YAML safe_load 載入器
├── domain.py         # 不可變核心領域型別與時間語意不變量
├── interfaces.py     # 第 4 節模組邊界之 Protocol 介面與分析容器
└── logging.py        # 標準 logging 基礎設施（Asia/Taipei 時間戳）
```

> 依 SPEC P0 合約，不預先建立 P1～P6 的空目錄或假實作 CLI；後續階段再依既有介面擴充 `data/`, `universe/`, `factors/`, `strategies/`, `portfolio/`, `execution/`, `analysis/`, `reporting/`, `backtest/`, `cli.py`。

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
| `universe` | `UniverseFilter` | 依當下快照篩選合格普通股 `pd.Index` |
| `factors` | `Factor`, `FactorEngine` | 以 `MarketDataView` 計算單因子，在合格股票內標準化與加權 |
| `strategies` | `Strategy` | 依分數與既有持股輸出有序目標名單（含保留排名規則） |
| `portfolio` | `PortfolioConstructor`, `RiskModel`, `AccountingEngine` | 目標權重配置、集中度／現金限制與帳務／公司行動更新 |
| `execution` | `FeeModel`, `SlippageModel`, `ExecutionSimulator` | 依市場快照模擬成交、部分成交或拒單並記錄原因 |
| `analysis` | `FactorAnalyzer`, `PerformanceEvaluator` | 單因子 IC／分組分析（使用未來標籤）與投組績效評估 |
| `reporting` | `ReportGenerator` | 讀取回測結果與 metadata 輸出 HTML 報告 |
| `backtest` | `BacktestEngine` | 依日序協調上述元件執行完整回測 |

---

## 3. 時間語意（Time Semantics）

所有領域時間戳皆強制使用 **`Asia/Taipei` (`UTC+08:00`)** 的 timezone-aware `datetime`：
- 傳入 naive `datetime`（無 `tzinfo`）一律拋出 `ValueError`，禁止隱性假設為本地或 UTC 時間。
- 傳入其他時區的 aware `datetime` 會安全正規化至 `Asia/Taipei`。

框架嚴格區分五種時間點：

1. **`available_at`（資料可用時間）**：該筆行情、財報、營收或公司行動公告可供交易決策使用的最早時間。
   - 若基本面僅有公告日期（無精確時間），依 SPEC 第 6 節須推延至「下一個交易日」才可用（例如下一個交易日開盤 `09:00:00+08:00`）。
   - 未知公告日時禁止以 `period_end` 替代。
   - `MarketSnapshot` 與 `MarketDataView` 強制檢查 `available_at <= as_of`，且 `fundamentals` 每一列皆須具備非空 `available_at <= as_of`。
2. **`decision_time`（決策時間 / `as_of`）**：策略計算訊號與決定目標持股的時間，通常為交易日 $T$ 收盤（`13:30:00+08:00`）。
3. **`order_time`（下單時間）**：依據決策產出待執行訂單的時間，強制滿足 `order_time >= decision_time`。
4. **`execution_time`（成交／拒單時間）**：模擬撮合發生時間，於 V0.1 預設為 $T+1$ 開盤（`09:00:00+08:00`）。`Fill` 強制滿足 **`decision_time <= order_time < execution_time`**，於型別層直接杜絕同收盤前視成交。
5. **`valuation_time`（估值時間）**：`Position` 與 `PortfolioState` 依當下市價計算淨值（NAV）的時間，通常為交易日收盤（`13:30:00+08:00`）。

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
