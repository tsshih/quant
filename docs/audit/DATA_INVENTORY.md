# TWQuant P0/P1 資料集清冊（DATA INVENTORY）

- **稽核日期**：2026-12-21
- **工作區路徑**：`/home/tsshih/mygits/quant`
- **設定檔資料路徑**：`configs/default.yaml` → `data.path: ./data`（`provider: finmind`, `storage: parquet`）
- **核心結論**：工作區內**不存在 `./data` 目錄，亦無任何已下載或落地之真實市場資料（Parquet / DuckDB / CSV）**。所有真實市場資料集之實際覆蓋率、缺值率、重複率與官方來源交叉比對結果皆標示為 **`NOT VERIFIED`**。本清冊嚴格區分「真實市場資料」與「合成測試 Fixtures」，絕不將合成資料統計混充為真實市場驗證結果。

---

## 1. 真實市場資料集清冊（Real Market Data — Local `./data`）

> 依據 `SPEC.md` 第 6 節與 `src/twquant/data/schemas.py` 定義之標準資料集，檢查本機 `./data/{raw,processed,cache}/` 實際落地狀況：

| 資料集名稱 (`DatasetName`) | 規劃來源 | 起始日期 | 結束日期 | 標的數 | 紀錄筆數 | 缺值比例 | 重複筆數 | 驗證狀態與已知限制 |
|---|---|---|---|---|---|---|---|---|
| `daily_prices` | FinMind / TWSE / TPEx | NOT VERIFIED | NOT VERIFIED | NOT VERIFIED | 0（檔案不存在） | NOT VERIFIED | NOT VERIFIED | **NOT VERIFIED**。本機 `./data` 不存在；Provider 未擷取 `limit_up` / `limit_down`；停牌與無成交（`volume=0`）未區分。 |
| `total_return_prices`（含 `0050` 含息） | 未實作 | NOT VERIFIED | NOT VERIFIED | NOT VERIFIED | 0（檔案不存在） | NOT VERIFIED | NOT VERIFIED | **NOT VERIFIED**。**所有 Provider 均未實作**，亦無從公司行動建立前向累積總報酬序列之管線。 |
| `security_master` | FinMind (`TaiwanStockInfo`) | NOT VERIFIED | NOT VERIFIED | NOT VERIFIED | 0（檔案不存在） | NOT VERIFIED | NOT VERIFIED | **NOT VERIFIED**。`FinMindProvider._parse_security_master()` 將資料更新日誤植為 `listing_date`、將 ETF/特別股誤標為 `common_stock`、且 `available_at=NaT` 導致 `PointInTimeDataLoader` 讀出 0 筆；免費來源缺歷史已下市公司與歷史產業異動。 |
| `corporate_actions` | FinMind (`TaiwanStockDividend`) | NOT VERIFIED | NOT VERIFIED | NOT VERIFIED | 0（檔案不存在） | NOT VERIFIED | NOT VERIFIED | **NOT VERIFIED**。`FinMindProvider._parse_dividends()` 僅解析盈餘現金股利（忽略資本公積配息、股票股利、分割、減資、下市結算），且 `available_at=NaT` 導致 `PointInTimeDataLoader` 讀出 0 筆。 |
| `fundamentals`（季報） | FinMind (`TaiwanStockFinancialStatements`) | NOT VERIFIED | NOT VERIFIED | NOT VERIFIED | 0（檔案不存在） | NOT VERIFIED | NOT VERIFIED | **NOT VERIFIED**。僅映射損益表（缺少資產負債表 `TaiwanStockBalanceSheet`，無法計算 ROE 權益分母）；FinMind 不提供真實公告時間戳 `published_at` 與歷史財報重編版本（`available_at` 全為 `NaT`）。 |
| `fundamentals`（月營收） | **未實作** | NOT VERIFIED | NOT VERIFIED | NOT VERIFIED | 0（檔案不存在） | NOT VERIFIED | NOT VERIFIED | **NOT VERIFIED**。`TaiwanStockMonthRevenue` **完全未納入任何 Provider 或 Schema 實作**，直接阻塞預設因子 `revenue_yoy`。 |
| `valuations`（PE / PB / 殖利率） | FinMind (`TaiwanStockPER`) | NOT VERIFIED | NOT VERIFIED | NOT VERIFIED | 0（檔案不存在） | NOT VERIFIED | NOT VERIFIED | **NOT VERIFIED**。本機無檔案；且 `MarketDataView` 與 `PointInTimeDataLoader.view()` **完全未載入此資料集**。 |
| `trading_calendar` | **未實作** | NOT VERIFIED | NOT VERIFIED | N/A | 0（檔案不存在） | NOT VERIFIED | NOT VERIFIED | **NOT VERIFIED**。無任何 Provider 實作交易日曆下載（`evaluate_data_sources()` 宣稱 `twse` 支援，但 `TWSEProvider` 實際僅支援 `daily_prices`）；亦無內建 2015 年起之台股國定假日、颱風停班休市與歷史週六補行開市表。 |

---

## 2. 抽樣標的官方資料交叉比對狀態（TWSE / TPEx / MOPS）

> 稽核範圍指定標的之真實市場交叉比對狀態（因本機無真實落地資料且離線稽核環境無法連線官方端點）：

| 標的代號 | 類別 / 角色 | 本機真實資料筆數 | 官方來源（TWSE / TPEx / MOPS）交叉比對 | 狀態 |
|---|---|---|---|---|
| `2330` | 台積電（TWSE 權值股） | 0 | 未取得真實下載檔，無法交叉核對 OHLCV、除息、季報公告日與月營收 | **NOT VERIFIED** |
| `0050` | 元大台灣 50（TWSE 基準 ETF） | 0 | 未取得真實下載檔，無法核對含息報酬序列與 `security_type=etf` 分類（另已於程式碼確認 `FinMindProvider` 會誤標為 `common_stock`） | **NOT VERIFIED** |
| `2317` | 鴻海（TWSE 權值股，曾現金減資） | 0 | 未取得真實下載檔，無法核對 2018 年現金減資與除權息還原分離 | **NOT VERIFIED** |
| `7749` | 上櫃 / 較晚掛牌標的 | 0 | 未取得真實下載檔，無法核對上櫃掛牌日期與單位正規化（張→股、千元→元） | **NOT VERIFIED** |
| 已下市股票（至少 1 檔） | 存活者偏差驗證標的 | 0 | 未取得真實下市股歷史行情與下市結算處置資料 | **NOT VERIFIED** |
| 歷史停牌股票（至少 1 檔） | 停牌處理驗證標的 | 0 | 未取得真實停牌日紀錄（如變更交易、重大訊息暫停交易），無法核對真實交易所回傳格式與零成交區分 | **NOT VERIFIED** |

---

## 3. 合成測試資料集清冊（Synthetic Fixtures Only — 僅供單元測試與契約驗證）

> 以下資料由 `tests/fixtures/synthetic_market.py` (`generate_synthetic_market(seed=42)`) 在記憶體中隨機產生，**絕非真實市場行情**，僅用於驗證型別、儲存往返與基本時間隔離邏輯。

| 合成資料表 | 來源 | 起始日期 | 結束日期 | 標的數 | 紀錄筆數 | 缺值比例（全欄位儲存格） | 主鍵重複筆數 | 已知限制 |
|---|---|---|---|---|---|---|---|---|
| `synthetic.prices` | `generate_synthetic_market(seed=42)` | `2024-01-02` | `2024-02-05` | 6 (`9001`–`9005`, `0050`) | 150 | 0.36%（僅 `9002` 停牌 2 日之 `open/high/low` 為 `NaN`，共 6/1,650 格） | 0 | 僅 25 個工作日（未排除真實台股休市日）、無 `limit_up`/`limit_down`、無下市股。 |
| `synthetic.total_return_prices` | `generate_synthetic_market(seed=42)` | `2024-01-02` | `2024-02-05` | 6 | 150 | 0.00% | 0 | 僅含 `9001` 單次現金股利 5 元，不含股票股利、分割、減資。 |
| `synthetic.fundamentals` | `generate_synthetic_market(seed=42)` | `period_end=2023-12-31` | `available_at=2024-01-23` | 5 (`9001`–`9005`) | 15 | 0.00% | 0 | 僅 1 期（`revision=0`）、無財報重編、無月營收多期歷史、不含未知公告日測試列。 |
| `synthetic.security_master` | `generate_synthetic_market(seed=42)` | `listing_date=2015-01-05` | `delisting_date=None` | 6 | 6 | 14.29%（`delisting_date` 全為 `None`） | 0 | **不符合 `DATASET_SCHEMAS[SECURITY_MASTER]`**：缺少 `effective_date` 與 `available_at` 欄位（`DataValidator` 驗證直接報錯）；無下市股與產業異動。 |
| `synthetic.corporate_actions` | `generate_synthetic_market(seed=42)` | `ex_date=2024-01-23` | `payment_date=2024-01-30` | 1 (`9001`) | 1 | 0.00% | 0 | 僅涵蓋 1 筆 `CASH_DIVIDEND`。 |

---

## 4. 資料來源覆蓋與架構缺口總結

1. **零真實資料落地**：`PROGRESS.md` 標記 P1 為 `Completed`，但尚未下載或驗證任何一筆真實台股資料（`./data` 不存在）。
2. **Provider 實作遠落後於 SPEC 第 6 節與文件宣稱**：
   - `FinMindProvider` 僅映射 5 個端點，缺少月營收、資產負債表、總報酬序列、漲跌停價、股票股利／分割／減資／下市，且 `TaiwanStockInfo` 解析存在資料毀損。
   - `TWSEProvider` 與 `TPExProvider` 實際僅支援 `daily_prices`（與 `evaluate_data_sources()` 宣稱矛盾），且 `TPExProvider` 硬編碼已過時之 `st43_result.php` 端點。
3. **點時（PIT）基本面資料源缺口仍為實質阻塞**：免費 FinMind 季報無真實 `published_at` 時間戳與財報重編歷史；若直接套用現行 `FinMindProvider` + `DataSyncPipeline` + `PointInTimeDataLoader`，所有 FinMind 季報的 `available_at` 均為 `NaT`，在 PIT 查詢時會被全部過濾而回傳 **0 筆基本面資料**。
