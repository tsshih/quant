# TWQuant V0.1 Phase 1.2B 獨立金融正確性稽核報告

- **稽核日期**：2026-12-21
- **稽核角色**：獨立資深量化研究員、金融資料工程師與數值軟體稽核師
- **稽核範圍**：Phase 1.2B 公司行動（Corporate Actions）、前向分割還原價（Adjusted Prices）、前向毛總報酬指數（Total Return Index）、每日估值（Daily Valuations）、Point-in-Time 隔離、視窗獨立性、全量對增量一致性，以及真實台股市場資料與官方交易所交叉查核。
- **稽核紀律**：
  - 未修改任何生產程式碼（`src/` 零異動）、未推進至 Phase 1.2C、未刪除／跳過／弱化任何既有測試。
  - 不假設既有實作報告（`P1_2B_VALIDATION.md`、`P1_2B_CROSS_CHECK.md`）正確，全程獨立重讀程式碼、重算數值並即時向官方 TWSE／TPEx API 重新查核。
- **配套獨立交付物**：
  - 數值比對與性質測試報告：[P1_2B_NUMERICAL_COMPARISON.md](file:///home/tsshih/mygits/quant/docs/audit/P1_2B_NUMERICAL_COMPARISON.md)
  - 真實市場事件與每日估值驗證報告：[P1_2B_REAL_EVENT_VERIFICATION.md](file:///home/tsshih/mygits/quant/docs/audit/P1_2B_REAL_EVENT_VERIFICATION.md)
  - 完整問題清單（13 項，含 P0×4、P1×6、P2×2、P3×1）：[P1_2B_ISSUES.md](file:///home/tsshih/mygits/quant/docs/audit/P1_2B_ISSUES.md)
  - 獨立稽核測試套件（33 項測試，含雙 Decimal 參考引擎）：[tests/audit/p1_2b/](file:///home/tsshih/mygits/quant/tests/audit/p1_2b)

---

## 0. 執行摘要與最終放行決策（Section 11）

### 分項就緒度獨立決策

| 評估能力項目 | 獨立放行決策 | 關鍵阻塞與條件說明 |
|---|---|---|
| **1. Phase 1.2C 基本面資料整合** | **CONDITIONAL GO** | P1.2A 與 P0 回歸基礎穩固（142/142 既有測試全數通過），且純數值核心在有效資料下精確至 `~1e-16`；但**必須先修復 `AUDIT-1.2B-001`、`002`、`003`、`006`、`008`（並使 `tests/audit/p1_2b/` 9 項失敗測試轉綠）**，方可將 P1.2C 基本面與 2015+ 多年度回補接入同一管線，避免將覆蓋漏抓與 PIT 繞過放大至全市場。 |
| **2. 價格型因子研究（Price-Based Factor Research）** | **NO GO** | 受 **3 項 P0 缺陷**直接阻斷：(1) 本機實盤 `total_return_prices` 中 **4/9 檔標的（`2317`, `1563`, `1701`, `2888`）** 因未同步公司行動而漏除息（`-222` 至 `-251 bps` 誤差）或漏攔截現增除權，卻全部靜默標為 `VALID`（`AUDIT-1.2B-001`）；(2) 預先計算之 `total_return_prices` 在面對歷史修訂、遲到事件與 `NaT` 可用時間時直接繞過 `PointInTimeDataLoader` 的 PIT 過濾（`AUDIT-1.2B-002`）；(3) `tr_open` 於除息日開盤進場之開盤對開盤前瞻標籤存在 `-26.32 bps` 單日系統性誤差（`AUDIT-1.2B-004`）。 |
| **3. 估值型因子研究（Valuation-Based Factor Research）** | **NO GO** | 雖然本機 4 檔已儲存標的之 40 筆隨機日期抽樣與官方 TWSE `BWIBBU` / TPEx `peQryDate` **40/40 精確吻合**，但：(1) `valuations` 同步管線直接取用 `security_master` 最新列，對上市前興櫃期與市場轉板標的會發生 P0 前視與範圍外洩漏（`AUDIT-1.2B-003`）；(2) 本機估值僅覆蓋 4/8 檔非 ETF 標的；(3) 非 FinMind 來源 `PE=0`/`PB=0` 誤分類為 `ZERO`（`AUDIT-1.2B-010`）。 |
| **4. 完整歷史回測（Full Historical Backtesting）** | **NO GO** | 除上述 P0/P1 缺陷外，尚缺 2015+ 多年度全市場資料、PIT 月營收與季報（P1.2C `ISSUE-006`）、TPEx 下市櫃檔案、歷史停牌紀錄、漲跌停價、減資明確條款來源及 P2–P5 引擎實作。 |

---

## 1. 逐項需求驗收總表（Requirements Verification Matrix）

| 稽核構面 | 具體檢核項目 | 狀態 | 證據與對應問題編號 |
|---|---|---|---|
| **1. 實作審查** | 公司行動資料模型與欄位語意 | **PARTIAL** | Canonical schema 清晰，但 `schemas.py` 主鍵與 `storage.py` 主鍵衝突（`AUDIT-1.2B-006`）；`INVALID` 狀態會讓 `loader.view()` 崩潰（`AUDIT-1.2B-010`）。 |
| **1. 實作審查** | 現金股利、股票股利、正向／反分割單位與方向 | **PARTIAL** | 現金（TWD/舊股）、正向／反分割、TPEx `每仟股無償配股` 正確；但 FinMind 股票股利硬編碼 10 元面額並標 `VERIFIED`，且缺除權日時錯誤回退至除息日（`AUDIT-1.2B-009`）。 |
| **1. 實作審查** | 減資與不支援事件處理 | **PASS** | 缺條款減資（`3481`）、現增、合併皆原樣保存並顯式傳播 `UNSUPPORTED_CORPORATE_ACTION` / `NaN`；唯 `FinMindProvider.fetch(..., symbols=None)` 靜默跳過減資（`AUDIT-1.2B-009`）。 |
| **1. 實作審查** | 除息日／發放日語意與原始 OHLC 不可變性 | **PASS** | `payment_date` 僅保存供 P4 帳務使用、不延遲除息日毛額 TRI；實盤 2,876 列 RAW vs PROCESSED vs `total_return_prices.raw_*` 驗證 **0 筆異動**。 |
| **1. 實作審查** | 同日／跨日事件組合、去重與歷史修訂 | **FAIL** | 同日組合與多來源去重正確；但跨停牌多日「先分割後配息」漏乘分割倍率（`AUDIT-1.2B-007`），且儲存多修訂會觸發 `DataValidator` 主鍵報錯（`AUDIT-1.2B-006`）。 |
| **1. 實作審查** | 還原價、`total_return_index` 與 `tr_open` 計算 | **FAIL** | 收盤對收盤 TRI 精確；但 `tr_open` 將除息日現金計入開盤進場值，導致開盤對開盤前瞻標籤錯誤（`AUDIT-1.2B-004`, P0）。 |
| **2. 獨立黃金參考** | Cases A–O（含雙 50 位 Decimal 參考模型） | **PARTIAL** | Cases A–L、M1、N、O 全部精確吻合（`< 1e-13`）；**Case M2（跨停牌先分割後配息）FAIL（`-150 bps`）** 及 **`tr_open` 探針 FAIL（`-26.32 bps`）**。 |
| **3. 性質測試** | 1,000 組隨機情境與 12 項金融不變量 | **PASS** | 1,000 組（10,000 日觀測、3,958 事件）最大日報酬誤差 `4.16e-16`、最大 TRI 相對誤差 `8.74e-16`，12 項不變量全數通過。 |
| **4. PIT 與資料洩漏** | 未來股利／分割／估值突變與公告時間邊界 | **PASS** | 未來事件與估值突變不影響歷史查詢且於較晚查詢確認可見；微秒邊界與 UTC 等價通過。 |
| **4. PIT 與資料洩漏** | 衍生 `total_return_prices` 防 PIT 繞過（歷史修訂／遲到事件／`NaT`） | **FAIL** | **P0 洩漏（`AUDIT-1.2B-002`）**：預先計算表於歷史修訂抵達後直接將過去 TRI 由 `100.0` 改寫為 `105.0`，且 `available_at=NaT` 事件遭套用。 |
| **4. PIT 與資料洩漏** | `valuations` 市場範圍隔離與舊版 schema `strict_research_scope` | **FAIL** | **P0 洩漏（`AUDIT-1.2B-003`）**：`valuations` 漏擋上市前／轉板資料；`loader.snapshot()` 繞過 `strict_research_scope=True`（`AUDIT-1.2B-008`）。 |
| **5. 視窗獨立性** | 20 / 60 / 120 日區間報酬與常數基期縮放 | **PARTIAL** | 正常連續序列 20/60/120 日報酬誤差 `< 1e-12`、TRI 嚴格常數倍縮放；但除息日起算 `tr_open` 不一致（`AUDIT-1.2B-004`）且歷史不支援事件永久抹殺後續年度單日報酬（`AUDIT-1.2B-012`）。 |
| **6. 全量對增量** | 跨批事件、重疊、重複、中斷、遲到股利、歷史修正與缺段補齊 | **FAIL** | 基本批次與 `revision=1` 一致；但**官方同版號覆蓋（`twse` 覆蓋 `finmind`）與歷史價格缺段補齊均未觸發重算**，與全量結果分歧（`AUDIT-1.2B-005`）。 |
| **7. 真實市場事件** | `2330`, `0050`(配息+2025分割), `6488`(TPEx), `2884`(配股), `3481`(減資) | **FAIL** | 已同步 5 檔之 17 筆支援事件與 1 筆阻斷減資皆與官方吻合；**但本機其餘 4 檔（`2317`, `1563`, `1701`, `2888`）未同步公司行動卻標示 `VALID`，造成 4/9 檔實盤報酬毀損（`AUDIT-1.2B-001`, P0）**；實盤**反分割為 `NOT VERIFIED`**（0 筆）。 |
| **8. 每日估值稽核** | 每檔 ≥10 個隨機合格交易日對照 TWSE/TPEx 官方（40 筆） | **PARTIAL** | 4 檔已儲存標的 40/40 數值與狀態（含 `3481` 虧損轉盈與 `0050` ETF 不適用）**100% 吻合官方**；但本機缺其餘 4 檔普通股估值，且 `valuations` 同步存在上市前洩漏（`AUDIT-1.2B-003`）與非 FinMind 零 PE/PB 歸類缺陷（`AUDIT-1.2B-010`）。 |
| **9. 回歸與程式碼品質** | 既有 P0/P1.2A/P1.2B 測試、Ruff、新稽核測試、耗時與記憶體量測 | **PARTIAL** | 既有 142 測試（含原 32 項 `tests/audit`）全數 PASS、Ruff 0 錯誤；新 P1.2B 獨立稽核測試 24 PASS / **9 FAIL**（9 項皆忠實重現上述生產缺陷）。 |

---

## 2. 實作審查核心發現摘要（Section 1）

完整 13 項問題明細（含檔案行號、重現命令、財務影響與修復建議）請見 [P1_2B_ISSUES.md](file:///home/tsshih/mygits/quant/docs/audit/P1_2B_ISSUES.md)。本節彙整最關鍵之架構與數值缺陷：

1. **實盤總報酬覆蓋盲區（`AUDIT-1.2B-001`, P0）**：`build_total_return_prices()` 與 `DataValidator` 未核對 `corporate_actions` 同步水位，導致僅在 P1.2A 下載價格的 `2317`, `1563`, `1701`, `2888` 被直接當作「無除權息」計算並標為 `VALID`，實證漏計 3 筆 2024 現金股利（`-221.74` 至 `-250.64 bps`）及 1 筆現金增資除權。
2. **預計算衍生表繞過 PIT 隔離（`AUDIT-1.2B-002`, P0）**：`total_return_prices` 以 `as_of=None` 離線覆寫儲存且沿用 `daily_prices.available_at`，使未來修訂、遲到公司行動與 `NaT` 事件皆能穿透 `PointInTimeDataLoader.view(as_of)`。
3. **每日估值欠缺歷史上市／轉板隔離（`AUDIT-1.2B-003`, P0）**：`sync.py` 僅套用 `security_master` 最新列分類 `valuations`，直接破壞 P1.2A Finalization 建立的「上市前興櫃隔離」防線。
4. **`tr_open` 混淆進場與出場口徑（`AUDIT-1.2B-004`, P0）**：除息日開盤買進並不享有除息日股利，將 $+C_t$ 納入 `tr_open_t` 會使 P2 開盤對開盤前瞻標籤產生系統性偏差。
5. **其他 P1/P2 結構問題**：增量計算漏判官方同版號覆蓋與歷史價格缺段補齊（`AUDIT-1.2B-005`）；`schemas.py` 與 `storage.py` 對 `corporate_actions` 主鍵定義打架使多版本紀錄通不過 `DataValidator`（`AUDIT-1.2B-006`）；停牌跨多日事件漏乘前置分割倍率（`AUDIT-1.2B-007`）；`snapshot()` 漏檢 `strict_research_scope`（`AUDIT-1.2B-008`）；FinMind 除權日回退、10 元面額假設與 `symbols=None` 靜默跳過減資（`AUDIT-1.2B-009`）；`INVALID` 事件讓 `loader.view()` 崩潰與非 FinMind 零 PE/PB 歸類錯誤（`AUDIT-1.2B-010`）；`twquant update` 未聯動更新公司行動／估值／TRI（`AUDIT-1.2B-011`）；中斷後永久 `NaN` 與純 Python 迴圈擴展性（`AUDIT-1.2B-012`）。

---

## 3. 回歸測試、程式碼品質與效能／記憶體基準量測（Section 9）

### 3.1 指令執行與測試結果

| 檢核指令 | 結果 | 詳細輸出 |
|---|---|---|
| `uv sync --offline` | **PASS** | `Resolved 27 packages in 1ms; Checked 25 packages in 1ms` |
| `uv run ruff check .` | **PASS** | `All checks passed!`（0 errors） |
| `uv run ruff format --check .` | **PASS** | `64 files already formatted` |
| 既有單元與既有稽核測試（`tests/unit` + 原 `tests/audit/test_*.py`） | **PASS** | **`142 passed, 0 failed`**（原 32/32 `tests/audit` 全數保留且通過，P1.2A 行為完全保留） |
| `uv run pytest tests/audit -v`（含新 P1.2B 套件） | **56 PASS / 9 FAIL** | 原 32/32 PASS；新 P1.2B 獨立稽核測試 24 PASS / **9 FAIL**（9 項失敗皆精準對應上述 P0/P1 缺陷） |
| `uv run pytest -v`（全專案離線套件） | **166 PASS / 9 FAIL / 1 SKIP** | 1 筆 skip 為預設停用之 `--run-live` 即時網路整合測試；無任何測試被刪除、跳過、xfail 或弱化 |

### 3.2 運算耗時與記憶體基準量測（不修改／不最佳化生產碼）

| 測試工作負載 | 資料規模 | 執行耗時（Wall Time） | Python Traced 峰值記憶體 | 評估 |
|---|---|---:|---:|---|
| 本機實盤全量 TRI 建構（`compute_adjusted_and_total_return_series`） | 9 檔、2,793 合格列、21 事件 | `0.5094 s` | `5.59 MB` | 小樣本可接受 |
| 本機實盤 PIT 查詢（`loader.view(..., lookback_days=120)`） | 595 列（DuckDB + PyArrow） | `0.2463 s` | `1.04 MB` | 單次查詢輕量 |
| 擴展合成壓力基準（50 檔 × 252 交易日） | 12,600 列、5,520 事件 | `3.3900 s` | `30.38 MB` | **擴展警訊**：線性推估全市場 1,800 檔 × 10 年（450 萬列）約需 ~20 分鐘（`AUDIT-1.2B-012` / `ISSUE-015`） |

---

## 4. 建議修復優先順序（進入 Phase 1.2C 與 Phase 2 前）

1. **第一優先（解除全部 P0 阻斷）**：
   - 修復 `AUDIT-1.2B-001`（公司行動覆蓋率強制核對並補同步本機 `2317`, `1563`, `1701`, `2888`）。
   - 修復 `AUDIT-1.2B-002`（`PointInTimeDataLoader.view(as_of)` 嚴格防止預計算 `total_return_prices` 洩漏未來修訂／遲到事件／`NaT` 事件）。
   - 修復 `AUDIT-1.2B-003`（`valuations` 套用完整歷史 `security_master` 上市／下市／轉板分類）。
   - 修復 `AUDIT-1.2B-004`（明確區分開盤進場與出場總報酬指數或修正前瞻標籤計算契約）。
2. **第二優先（完成 P1 穩健性修復）**：
   - 修復 `AUDIT-1.2B-005`（增量重算改採輸入內容雜湊比對與缺段偵測）、`AUDIT-1.2B-006`（統一 `corporate_actions` 主鍵）、`AUDIT-1.2B-007`（跨日停牌事件逐日累計股數倍率）、`AUDIT-1.2B-008`（`snapshot()` / `MarketSnapshot` 嚴格市場隔離）、`AUDIT-1.2B-009`（FinMind 配股日期／面額／減資防護）、`AUDIT-1.2B-010`（`INVALID` 隔離與零 PE/PB 統一分類）。
3. **第三優先（驗收關卡）**：
   - 補納至少一筆真實台股反分割事件完成實盤驗證，並確認 `uv run pytest -v`（含全部 `tests/audit/p1_2b/` 33 項測試）與 `uv run twquant validate-data` 全數通過後，再正式啟動 Phase 1.2C。
