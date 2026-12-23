# TWQuant Phase 1.2B 最終獨立數值驗證報告（FINAL NUMERICAL）

- **複稽核日期**：2026-12-22
- **受稽核模組**：[adjustments.py](file:///home/tsshih/mygits/quant/src/twquant/data/adjustments.py)、[corporate_actions.py](file:///home/tsshih/mygits/quant/src/twquant/data/corporate_actions.py)、[loader.py](file:///home/tsshih/mygits/quant/src/twquant/data/loader.py)
- **全新獨立參考引擎**：[independent_ledger.py](file:///home/tsshih/mygits/quant/tests/audit/p1_2b_final/independent_ledger.py)（50 位十進位 `Decimal` 投資人逐日帳本，零呼叫任何生產計算函式）
- **測試套件**：[tests/audit/p1_2b_final/](file:///home/tsshih/mygits/quant/tests/audit/p1_2b_final)

---

## 1. 獨立參考模型檢視與共享假設剖析（Section 3）

### 1.1 前次參考引擎（`tests/audit/p1_2b/reference_engine.py`）之審視
前次稽核已實作雙 50 位 `Decimal` 參考引擎（`scalar_decimal_reference` 與 `investor_portfolio_reference`），但其僅涵蓋**收盤對收盤（close-to-close）**總報酬指數，未獨立建構**開盤對開盤（open-to-open）**投資人逐日帳本，也未驗證 `tr_open_entry` 與 `tr_open_exit`。

### 1.2 本次全新獨立投資人帳本（`independent_ledger.py`）
本次複稽核新建完全獨立於生產碼之逐日經濟帳本（精度 = 50 位有效數字），直接由原始 OHLC 價格與獨立詮釋的公司行動條款追蹤：
- 持有股數（`held_shares`）、股利享有權（entitlement strictly determined by shares held entering `ex_date`）
- 現金發放累積（`cash_accum`，停牌無有效收盤價時保持未再投資現金，絕不虛構中間再投資價格）
- 股數轉換（分割／反分割／股票股利／已驗證減資）與收盤毛額再投資（`shares += cash / close_t`）
- 進場與出場價值（`entry_value`, `exit_value`），明確區分進場日開盤後除權息（不含當日事件）與出場日開盤含權息（含 `(entry_date, exit_date]` 事件）
- 不支援事件（`RIGHTS_ISSUE`、缺條款 `CAPITAL_REDUCTION`）與無效事件（`INVALID`）之獨立阻斷與分類

### 1.3 與生產模型之共通經濟約定（Explicit Economic Conventions）
1. **毛額除息日收盤再投資約定（Gross Ex-Date Close Reinvestment）**：研究用總報酬指數不扣股利稅與交易費，現金股利於除息日（若除息日停牌或休市則於其後首個有效交易日）收盤以收盤價毛額再投資。此為研究標籤標準口徑，與未來 P4 投組帳務（原始價成交＋應收股利於 `payment_date` 入帳）嚴格分離。
2. **同日複合事件口徑**：同一 `ex_date` 之現金與股數事件共享進入該日之持股數基礎（避免同日配息＋拆股重複放大）。

---

## 2. 獨立確定性隨機測試結果（Section 10 — 2,500 組新情境）

- **隨機種子**：`FINAL_AUDIT_SEED = 20261223`（與開發端 `20261222` 及前次稽核 `20261221` 皆不同）
- **情境總數**：**2,500 組**（含 **1,355 組**多日停牌對抗情境、**595 組**含不支援事件情境、每次皆隨機打亂公司行動輸入順序）
- **事件總數**：**11,033 筆**（涵蓋現金股利、正向分割 2x–5x、反分割 1/2–1/5、股票股利、同日複合事件、不支援現增／缺條款減資）
- **執行耗時**：`43.75 s`
- **數值容忍度**：IEEE-754 `float64` 對 50 位 `Decimal`：`atol = 1e-11, rtol = 1e-11`（對接近零之報酬率優先採絕對誤差 `atol`）
- **失敗經濟不變量數**：**`0` / 2,500**（最小可重現反例：**無**）

### 2.1 有效數值驗算 vs 拒絕／不支援分類（嚴格分列，不將拒絕計為數值通過）

| 檢核軌道 | 有效數值通過筆數（Valid Numerical Passes） | 正確拒絕／不支援筆數（Rejected / Unsupported Classified） | 最大絕對誤差（Max Abs Error） | 最大相對誤差（Max Rel Error） | 容忍門檻 | 判定 |
|---|---:|---:|---:|---:|---:|---|
| 收盤對收盤 `total_return_index` | **19,676** | **5,421** | `9.95e-14` | **`9.02e-16`** | `1e-11` | **PASS** |
| 單日報酬 `daily_total_return` | **19,676** | **5,421** | **`4.44e-16`** | `2.17e-13`* | `1e-11` (abs) | **PASS** |
| 前向分割還原價 `adj_close` | **19,676** | **5,421** | `2.27e-13` | **`4.46e-16`** | `1e-11` | **PASS** |
| 直接函式 `compute_open_to_open_holding_return()` | **1,902** | **598** | **`3.89e-16`** | **`4.26e-16`** | `1e-11` | **PASS** |
| 分離指數比值 `tr_open_exit / tr_open_entry` | **1,269** | — | **`7.56e-16`** | **`8.33e-16`** | `1e-11` | **PASS** |

> *註：`daily_total_return` 之相對誤差係針對 $|r| \ge 10^{-3}$ 觀測值統計；全體 19,676 筆之最大絕對誤差僅 `4.44e-16`（約 2 ULP of IEEE-754 `float64`），遠優於 `1e-11` 門檻。所有 `5,421` 筆收盤不支援／停牌列與 `598` 筆開盤對開盤不支援／停牌查詢皆準確回傳 `is_valid=False` 與 `NaN`，無任何誤報為 `VALID`。

---

## 3. 開盤對開盤表示法與 `tr_open_entry` 數學安全邊界（Section 4）

### 3.1 `tr_open_entry = TRI_t * open_t / close_t` 之資訊暴露檢核
展開代數式：
$$\text{tr\_open\_entry}_t = \text{TRI}_t \cdot \frac{O_t}{P_t} = \text{TRI}_{t-1} \cdot \frac{O_t}{P_{t-1}} \cdot \left(S_t + \frac{C_t}{P_t}\right)$$
- **當 $C_t > 0$（除息日）時**：單一純量 `tr_open_entry_t` **顯式相依於當日收盤價 $P_t$**（已於 `test_open_to_open_tr_open_single_column_cannot_be_used_for_ex_date_exit` 實測證實：改動 `close_1` 由 `100.0 → 96.0` 會使 `tr_open_entry[1]` 變動超過 `0.1`）。
- **為何歷史前瞻標籤比值仍完全安全**：計算 $\text{tr\_open\_exit}_{t+h} / \text{tr\_open\_entry}_t$ 時，分子含因子 $\text{TRI}_t / P_t$，與分母 $\text{TRI}_t \cdot O_t / P_t$ 中的 $\text{TRI}_t / P_t$ **精確對消**，使比值對 $P_t$ 完全不敏感（實測 `102.0 / 95.0` 誤差 `< 1e-13`）。
- **為何開盤時點不致洩漏**：`daily_prices` 與 `total_return_prices` 的 `available_at` 皆為當日收盤 `13:30+08:00`，於 `as_of = 09:00+08:00` 查詢時 `PointInTimeDataLoader.view()` 會阻擋當日列（已由 `test_pit_single_dependency_mutations_and_intraday_open_guard` 驗證）。
- **為何嚴禁以單一欄位 `tr_open[t+h] / tr_open[t]` 計算**：因 `tr_open == tr_open_entry`，當出場日 $t+h$ 為除息日且 $O_{t+h} \ne P_{t+h}$ 時，單欄比值會把出場日股利誤乘 $O_{t+h}/P_{t+h}$（已實測於 `O_1=95, P_1=100, C_1=5` 產生 `-25.00 bps` 系統偏差）。經全庫 `grep` 檢查，`src/twquant/` 中**無任何下游程式碼誤用 `tr_open[t+h]/tr_open[t]`**（僅 `docs/data/PRICE_ADJUSTMENT.md:21` 摘要句仍寫 `forward return labels (tr_open)`，建議更新措辭）。

### 3.2 各使用場景安全性判定表

| 使用場景 | `tr_open_entry` / `tr_open_exit` | `compute_open_to_open_holding_return()` | 安全判定與限制 |
|---|---|---|---|
| **歷史研究前瞻標籤（Forward Labels）** | 僅限成對使用 `tr_open_exit[t+h] / tr_open_entry[t]` | **建議首選**（且不跨不支援事件者不受前段歷史中斷影響） | **SAFE**（唯 `as_of` 參數須修復 `AUDIT-1.2B-FINAL-002`） |
| **日終因子特徵計算（EOD Features, `>=13:30`）** | 可安全存取（`available_at=13:30`），但收盤動能應優先使用 `total_return_index` | 隔離於 `MarketDataView` 之外，不可用於特徵輸入 | **SAFE** |
| **盤中查詢（Intraday, `09:00–13:29`）** | **不適用**（當日列 `13:30` 才可用，且除息日數值相依於未發生之 $P_t$） | **不適用** | **UNSAFE / BLOCKED BY PIT** |
| **開盤時刻查詢（Opening Time, `09:00`）** | **不適用**（同上） | **不適用** | **UNSAFE / BLOCKED BY PIT** |
| **事件驅動回測撮合（Backtest Execution）** | **嚴禁使用**（P4 須採原始 `daily_prices` 開盤價＋`CorporateAction` 應收股利帳務） | **嚴禁使用** | **PROHIBITED BY DESIGN** |

---

## 4. 全量對增量與多視窗獨立性驗證（Section 9）

於 180 個合成交易日（含第 40 日現金股利 3.0、第 90 日 1 拆 2 分割、第 135 日現金股利 1.5）驗證：
- **日更增量（1 日/批 × 60 批）vs 全量**：最大誤差 `< 1e-12`（**PASS**）
- **週更增量（5 日/批 × 36 批）vs 全量**：最大誤差 `< 1e-12`（**PASS**）
- **亂序批次＋重疊區間＋缺段補齊＋中斷復原 vs 全量**：最大誤差 `< 1e-12`（**PASS**）
- **歷史價格修正（第 20 日 `+2.5`）增量 vs 全量**：最大誤差 `< 1e-12`（**PASS**）
- **持有期視窗獨立性（`h = 1, 5, 10, 20, 60, 120` 交易日，由第 0 日 vs 第 30 日起算）**：收盤對收盤報酬、直接開盤對開盤報酬與 `tr_open_exit / tr_open_entry` 三軌完全一致（誤差 `< 1e-12`，**PASS**）
- **已發現之例外缺陷**：尾端停牌日新事件與 `base_index` 變更（`AUDIT-1.2B-FINAL-006`）及全量重建未清除改判不合格殘留列（`AUDIT-1.2B-FINAL-008`）。

---

## 5. 真實 9 檔台股資料集獨立帳本複驗（Section 11 — 與合成驗證嚴格分列）

> **資料範圍聲明**：本節全程針對本機實際儲存之 `./data/processed/*`（`daily_prices v0002`、`corporate_actions v0003`、`security_master v0003`、`total_return_prices v0003`、`valuations v0002`）以獨立 50 位 `Decimal` 帳本從原始價與事件條款逐日重建比對，**完全獨立於合成驗證**。

### 5.1 原始價格不可變性檢核
- `daily_prices`（`research_eligible=True`, 2,793 列）對照 `total_return_prices.raw_{open,high,low,close}`：**`0 / 2,793` 筆差異**（100% 不可變）。

### 5.2 全體 9 檔逐標的獨立帳本對帳總表

| 標的 | 市場 | 合格列數 | 有效列數 | 中斷／無效列數 | 事件數 | 覆蓋狀態 | 最大日報酬誤差 | 最大 TRI 誤差 | 最大 `tr_open_entry` 誤差 | 最大 `tr_open_exit` 誤差 | 判定 |
|---|---|---:|---:|---:|---:|---|---:|---:|---:|---:|---|
| `0050` | TWSE (ETF) | 397 | 397 | 0 | 5 | `COMPLETE` | `2.15e-16` | `9.95e-14` | `1.14e-13` | `1.14e-13` | **EXACT** |
| `1563` | TWSE | 159 | 159 | 0 | 1 | `COMPLETE` | `2.43e-16` | `4.26e-14` | `4.26e-14` | `4.26e-14` | **EXACT** |
| `1701` | TWSE (下市) | 152 | 152 | 0 | 1 | `COMPLETE` | `2.00e-16` | `7.11e-14` | `7.11e-14` | `8.53e-14` | **EXACT** |
| `2317` | TWSE | 242 | 242 | 0 | 1 | `COMPLETE` | `1.37e-16` | `4.83e-13` | `5.12e-13` | `5.12e-13` | **EXACT** |
| `2330` | TWSE | 402 | 402 | 0 | 6 | `COMPLETE` | `1.67e-16` | `3.41e-13` | `3.41e-13` | `3.41e-13` | **EXACT** |
| `2884` | TWSE | 402 | 402 | 0 | 4 | `COMPLETE` | `2.22e-16` | `1.42e-13` | `1.71e-13` | `1.42e-13` | **EXACT** |
| `2888` | TWSE (下市) | 242 | 125 | 117 | 1 | `COMPLETE` | `2.72e-16` | `1.71e-13` | `1.56e-13` | `1.56e-13` | **EXACT (現增阻斷)** |
| `3481` | TWSE | 395 | 148 | 247 | 2 | `COMPLETE` | `2.71e-16` | `1.56e-13` | `1.56e-13` | `1.56e-13` | **EXACT (減資阻斷)** |
| `6488` | TPEX | 402 | 402 | 0 | 4 | `COMPLETE` | `1.11e-16` | `1.42e-13` | `1.56e-13` | `1.56e-13` | **EXACT** |

### 5.3 真實事件窗（收盤對收盤 ＋ 除息出場開盤對開盤 ＋ 除息進場開盤對開盤）獨立重建抽要

全部 25 筆真實公司行動（23 筆支援事件＋2 筆不支援事件）皆經獨立 50 位 `Decimal` 帳本重建比對：
- **23 筆支援事件之收盤對收盤、除息日出場開盤對開盤（直接與 `tr_open_exit/tr_open_entry`）及除息日進場開盤對開盤**：最大誤差 **`2.99e-16`**（100% 精確吻合）。
- **代表事件驗證表**：

| 標的 | 事件日期（交易日區間） | 類型 | 收盤對收盤報酬（系統） | 出場於除息開盤（帳本） | 進場於除息開盤（帳本） | 最大絕對誤差 | 官方／公開來源佐證 |
|---|---|---|---|---:|---:|---:|---|
| `2317` | `2024-07-02` (`07-01→07-02`) | 現金股利 `5.40` | `-2.824074%` (`VALID`) | `+1.116279%` | `-3.301887%` | `1.44e-16` | TWSE `TWT49U`（前次即時驗證）＋ 公開除息紀錄（5.4 元，07-02 除息） |
| `1563` | `2024-07-18` (`07-17→07-18`) | 現金股利 `1.802099` | `-0.275245%` (`VALID`) | `+1.401536%` | `-1.131542%` | `5.38e-17` | TWSE `TWT49U`（前次即時驗證 `1.802098`） |
| `1701` | `2024-07-25` (`07-23→07-26` 颱風) | 現金股利 `0.500027` | `-0.443340%` (`VALID`) | `+1.121197%` | `-0.226757%` | `1.28e-16` | TWSE `TWT49U`（前次即時驗證 `0.500026`，凱米颱風順延） |
| `0050` | `2025-06-18` (`06-10→06-18` 停牌) | 1 拆 4 分割 (`S=4.0`) | `+0.864034%` (`VALID`) | `+2.758248%` | `0.000000%` | `2.29e-16` | 元大投信 1 拆 4 公告（06-11..06-17 停牌） |
| `2884` | `2024-07-25` (`07-23→07-26` 颱風) | 現金 `1.20`＋配股 `1.020033` | `-3.554039%` (`VALID`) | `-5.436651%` | `+2.268431%` | `4.86e-17` | TWSE `TWT49U`（`ref=28.03`, `權+息=1.761697`） |
| `6488` | `2025-07-16` (`07-15→07-16`) | TPEx 現金股利 `6.00` | `+5.967742%` (`VALID`) | `+1.444623%` | `+11.129032%` | `2.78e-17` | TPEx `exDailyQ_result.php`（前次即時驗證） |
| `2888` | `2024-07-11` (`07-10→07-11`) | `RIGHTS_ISSUE`（現增 `8.3` 元、`7.935%`） | `NaN` (`UNSUPPORTED`) | 阻斷 (`UNSUPPORTED`) | `-2.092050%`* | `1.11e-16` | TWSE `TWT49U` ＋ 公開現增紀錄（發行價 8.3 元、每仟股認 79.35 股） |
| `3481` | `2024-08-26` (`08-14→08-26` 停牌) | `CAPITAL_REDUCTION`（缺條款） | `NaN` (`UNSUPPORTED`) | 阻斷 (`UNSUPPORTED`) | `0.000000%`* | `0.00e+00` | TWSE `TWTAUU`（`14.55→15.17`, 退還股款）＋ 群創公告 |
| `3481` | `2025-05-22` (`05-21→05-22`) | 減資後現金股利 `1.00` | `NaN` (`UNSUPPORTED` 延續) | `+0.711744%`* | `0.000000%`* | `2.26e-17` | 直接 `compute_open_to_open_holding_return()` 不跨減資日可精確計算 |

> *註：不跨不支援事件日之純事後開盤對開盤區間（如 `2888` `07-11→07-12`、`3481` `2025-05-21→05-22`），直接函式 `compute_open_to_open_holding_return()` 可精確計算且與獨立帳本一致，而連續 `total_return_prices` 依 `AUDIT-1.2B-012` 設計保守維持 `NaN`。

### 5.4 真實每日估值與官方證據狀態
- **已由官方即時交叉驗證（40/40 精確一致）**：`2330`、`2884`、`3481`、`6488`（40 個隨機交易日對照 TWSE `BWIBBU` 與 TPEx `peQryDate`）＋ `0050` ETF（`NOT_APPLICABLE`），詳見保留之 [P1_2B_REAL_EVENT_VERIFICATION.md](file:///home/tsshih/mygits/quant/docs/audit/P1_2B_REAL_EVENT_VERIFICATION.md)。
- **新增 4 檔普通股估值（`2317`, `1563`, `1701`, `2888`，共 795 列）**：本機結構、歷史市場資格（`1563` 上市前 83 日已隔離、僅留上市後 159 列）與狀態分布（`VALID`: 2,023、`INVALID_DENOMINATOR`: 373、`DY ZERO`: 520）皆通過離線驗證；因本次稽核於離線沙盒執行，**此 4 檔之官方 `BWIBBU` 逐筆數值對照標記為 `NOT VERIFIED`（離線環境無法直連交易所 API）**。
- **實盤反分割事件**：本機 `./data` 仍為 `0` 筆，標記為 **`NOT VERIFIED`**（僅完成合成與推論公式驗證）。
- **真實面額變更佐證（`4763` 材料*-KY）**：透過公開資訊查核確認 `4763` 於 2025-05-22 股東常會決議面額由新台幣 10 元變更為 1 元（1 拆 10），新股上市買賣日為 **2025-06-30**，證實 `AUDIT-1.2B-FINAL-001` 所建構之單一快照面額回溯風險係真實台股市場情境。
