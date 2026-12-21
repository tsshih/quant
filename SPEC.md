# TWQuant V0.1 台股量化研究與回測框架

本文件定義完整 V0.1。首次交付僅完成 P0。之後每輪依指定階段實作，更新 PROGRESS.md，保留既有測試與公開介面。

## 1. 目標與範圍

以台股上市櫃普通股做多為主，支援日、週、月頻橫截面選股、單因子研究、多因子排序、組合回測及 HTML 報告。所有策略參數均為待驗證假設。排除實盤下單、串流、當沖、槓桿、放空、衍生品、Web Dashboard、ML 訓練及自動調參。未來模型可輸出相同的每股分數介面。

## 2. 階段與驗收

| 階段 | 交付與驗收 |
|---|---|
| P0 | 可安裝骨架、設定、型別、介面、合成 fixtures、離線測試及文件，詳見下節 |
| P1 | Provider、Storage、Loader、交易日曆、資料驗證。重複增量更新不重複寫入，可離線讀取，列出來源缺口 |
| P2 | Universe、Factor Engine、Factor Analysis。用手算案例驗證因子、方向、分組、IC 與時間隔離 |
| P3 | Strategy、Portfolio Construction、Risk。驗證保留排名、缺額、集中度及剩餘現金 |
| P4 | 事件回測、成交、帳務。逐筆比對人工 golden ledger |
| P5 | 績效、基準及 HTML。用已知淨值序列驗算指標與圖表 |
| P6 | 真實資料端到端驗證、重現性、耗時與記憶體量測、使用文件。報告實際覆蓋區間及限制 |

每階段更新 README 與 PROGRESS.md，提供可執行範例，跑完整已建測試及 lint。資料不足時明列阻塞項，不得虛構資料或跳過驗收後宣告完成。

## 3. P0 實作合約

- Linux / WSL，Python 3.11+，uv、pyproject.toml、src/twquant、pytest、Ruff。使用 Pydantic v2、PyYAML safe_load、pandas、NumPy、標準 logging。後續按需加入 DuckDB、PyArrow、Plotly、Typer。Notebook 僅供實驗。
- 建立 configs/default.yaml、src/twquant/{config,domain,interfaces}.py、tests/{unit,fixtures}、README.md、ARCHITECTURE.md、PROGRESS.md。忽略本機資料、輸出、密鑰與環境目錄。保留 uv.lock。
- 提供 twquant.config.load_config(path) -> AppConfig。各層拒絕未知欄位。檢查日期順序、正數窗口與資金、費率及曝險範圍、非負有限權重且總和近似 1、因子 ID 唯一、exit_rank >= top_k、top_k <= max_positions。例外指出欄位。不得靜默修正。
- 定義具型別的 MarketSnapshot、MarketDataView、Position、PortfolioState、Order、Fill、BacktestResult。區分決策、下單、成交及估值時間。指定股數、價格、幣別與資料可用時間。避免共享可變預設值。
- 以 Protocol 或 ABC 定義第 4 節邊界。P0 只寫介面及必要資料容器。設定載入、型別與測試須可實際執行。無須為未實作功能建立空目錄或假成功 CLI。
- 固定 seed，產生至少 5 檔、20 個交易日的合成行情，含停牌、跳空、配息及延後公告。測試使用縮短窗口，標記 synthetic。確認重建一致、型別與單位正確。
- 測試預設 YAML、錯誤設定、時間欄位、fixture 重現性及套件匯入。測試不依賴網路、token 或本機行情。README 示範下列命令。

~~~bash
uv sync
uv run python -c "from twquant.config import load_config; print(load_config('configs/default.yaml'))"
uv run pytest -q
uv run ruff check .
uv run ruff format --check .
~~~

## 4. 模組邊界

由 backtest.engine 協調，具體實作在入口注入。資料供應商可替換，新增因子或策略不改回測引擎。避免隱藏全域狀態。

| 模組 | 合約 |
|---|---|
| data | Provider.fetch → 原始資料，Storage 管理版本，Loader.view(as_of) → 僅含當時已知資料的 MarketDataView |
| universe | apply(view) → pd.Index 股票代號（僅依賴 PIT MarketDataView，不可直連 Provider/Storage/DuckDB） |
| factors | Factor(name, lookback, higher_is_better).compute(view) → 以 symbol 索引的 pd.Series。Engine 在合格股票內標準化和加權 |
| strategies | select(scores, holdings) → 有序目標名單，不讀帳務或執行下單 |
| portfolio | construct(selected, snapshot) → 目標權重。risk 套用限制。accounting 依成交及公司行動更新帳戶 |
| execution | simulator 接收訂單及市場事件，輸出成交、拒單與原因。費率及滑價可替換 |
| analysis | 因子研究獨立於投組。未來標籤只供分析，策略無權讀取 |
| reporting | 讀取結果與 metadata，產生 HTML，不重跑策略 |

## 5. 預設設定檔

~~~yaml
experiment: {name: multifactor_v1, seed: 42}
data: {provider: finmind, storage: parquet, path: ./data}
backtest:
  start_date: "2015-01-01"
  end_date: null
  initial_capital: 1000000
  benchmark: "0050"
  rebalance: weekly
universe:
  markets: [TWSE, TPEX]
  min_listing_days: 252
  min_price: 10
  min_avg_turnover: 50000000
  turnover_window: 20
factors:
  normalization: percentile_rank
  missing_policy: exclude
  winsorize: null
  items:
    - {id: mom_60, name: momentum, window: 60, weight: 0.3}
    - {id: revenue_yoy, name: revenue_yoy, weight: 0.3}
    - {id: roe, name: roe, weight: 0.2}
    - {id: pe, name: pe, weight: 0.2}
strategy: {type: ranking, top_k: 10, exit_rank: 15}
portfolio:
  weighting: equal
  max_positions: 10
  max_position_weight: 0.10
  max_industry_weight: 0.30
  cash_reserve: 0.0
  leverage: 1.0
execution:
  price: next_open
  lot_size: 1000
  commission_rate: 0.001425
  commission_discount: 0.6
  min_commission: 20
  sell_tax: 0.003
  slippage: 0.0005
analysis:
  forward_periods: [1, 5, 10, 20, 60]
  quantiles: 5
  annualization_days: 252
  risk_free_rate: 0.0
~~~

費率為模擬參數。正式研究前確認交易期間、證券類別、券商折扣、最低費及取整規則。end_date 為 null 表示最新完整可用交易日，記錄解析日期。

## 6. P1 資料合約

評估 FinMind、TWSE、TPEx 歷史範圍、API 限制與授權。保存 raw、processed、cache，Parquet 落地，DuckDB 查詢。資料目標自 2015 年起，另抓足交易日及財報回溯期。

- Asia/Taipei，symbol 字串（保留前導零如 `0050`），價格與金額 TWD，volume 股數。日行情長表主鍵 date、symbol，欄位 open、high、low、close、volume、turnover、`available_at`。原始價和含權息報酬資料分開。
- 保存歷史上市櫃、下市、產業異動、證券類型、停牌、漲跌停價、日曆、配息、分割、減資、估值、月營收、季度財報及 0050 含息資料。`MarketDataView` 須暴露受 PIT 驗證之 `valuations`，供 PE/PB 因子無 I/O 讀取。
- 時間契約明確區分 `effective_at`（或 `effective_date`）、`published_at`、`available_at` 與 `as_of`。禁止將無時區（naive）本地時間靜默視為 UTC。基本面保存 symbol、field、period_end、published_at、available_at、value、revision。只有公告日期時下一交易日才可用。未知公告日不得以期末日代替。按 available_at <= as_of 取當時版本，禁止未來回填。
- 使用當時上市名單含後來下市者；未達公告時間之未來 `delisting_date` 必須遮蔽，不可提前暴露於歷史查詢；`delisting_date` 定義為下市生效日（當日及之後排除於活躍名單）。`lookback_days=N` 定義為截至 `as_of` 最新可用之 N 個市場交易日（盤中、週末、假日回退至前一交易日，單股停牌不延長市場交易日窗口）。檢查重複、缺值、單位、OHLC 合理性、來源版本及下載時間。歷史缺口需反映於報告。

## 7. P2～P3 研究規則

- 合格普通股按設定篩選。動能用 20、60、120 日含息報酬，N 日需 N+1 筆價格。20 日波動用日報酬樣本標準差。另支援 PE、PB、月營收 YoY/MoM、近四季淨利除以期初期末平均權益的 ROE。PE、PB 及比率分母非正時視為無效。
- 缺值預設整檔排除。可選縮尾，再做百分位、Z-score 或不標準化。低波動、低 PE、低 PB 優先。百分位依方向排名，最高偏好得最高分，同值平均排名。加權總分降序，同分按代號升序。
- 每期計算 Pearson IC、Spearman Rank IC、平均、樣本標準差、ICIR、正值比例、覆蓋率、換手與因子相關矩陣。h 日標籤由下一交易日開盤至再過 h 個交易日開盤，含權息。缺少有效價格或截面為常數要標示無法計算。
- Q1 最低、Q5 最高，報告分組均值、累積曲線及 Q5−Q1。累積用非重疊批次或獨立子組合，列明方法。研究價差與可交易績效分列。
- 每期最後交易日收盤後保留仍合格且名次 <= exit_rank 的持股，依序補至 top_k。等權後套用個股、產業、現金限制，超額留現金。停牌持倉仍計入曝險。

## 8. P4 模擬與驗證

日初處理到期公司行動 → 執行上期訂單 → 更新帳戶 → 收盤估值 → 若換股則計算分數及目標、建立待執行訂單 → 記錄 NAV。

- T 收盤決策，股數以當時可知資訊決定，T+1 原始開盤價加不利滑價模擬。先賣後買，按可用資金及交易單位縮減或拒單。記錄未成交原因，日終取消未成交餘額。不可負現金或放空。
- 整張與零股分開設定成交假設。無足夠零股行情時註明代理價格。高價股超預算不得強買。停牌、無報價及鎖死漲停買單或跌停賣單保守不成交。
- 現金股利分離應收及入帳，調整分割、減資與下市結算。禁止還原價成交或重計權息。缺少下市處置資料時明確報錯或標示未結算。
- Golden test 用人工逐日帳本核對至少 5 檔股票、20 個交易日的股數、費用、現金、應收與 NAV，涵蓋買賣、跳空、停牌、除息及拒單。預期值不可由待測引擎生成。
- 回歸測試修改未來價格、財報或新增未來上市股票，歷史訊號應不變。驗證公告前不可讀、訊號不可同收盤成交、相同輸入重跑結果一致。

## 9. P5～P6 評估與操作

- 同期比較 0050 配息再投入、合格股票池等權、單因子策略。揭露成本口徑。
- 計算總報酬、CAGR、年化波動、Sharpe、Sortino、最大回撤、Calmar、已平倉勝率、Profit Factor、換手率、交易成本、曝險、Alpha、Beta。文件定義年化、無風險利率、平倉配對、零分母與缺值。
- Plotly HTML 含淨值、回撤、月報酬熱圖、年度比較、滾動 Sharpe 與波動、換手、產業與持股分布、IC、分組及因子相關圖。
- outputs/<experiment_id>/ 保存 config.yaml、metadata.json、metrics.json、report.html，及 daily_nav、positions、orders、trades、factor_scores 的 Parquet。記錄 Git commit、執行時間、資料版本、設定 hash、seed、環境、覆蓋率及限制。
- 最終 CLI 如下。select 僅產生目標名單，明列基準日及持倉來源。未提供持倉視為空倉。

~~~bash
uv run twquant download --start 2014-01-01
uv run twquant update
uv run twquant validate-data
uv run twquant analyze-factor --factor mom_60
uv run twquant backtest --config configs/default.yaml
uv run twquant select --config configs/default.yaml
~~~
