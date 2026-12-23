# TWQuant V0.1 Phase 1.2B 最終獨立複稽核報告（FINAL AUDIT）

- **複稽核日期**：2026-12-22
- **稽核角色**：獨立金融與軟體稽核師（Second-Pass Independent Financial & Software Auditor）
- **稽核對象**：TWQuant Phase 1.2B 完整實作（含 Phase 1.2B.1 資料完整性與 PIT 修復、Phase 1.2B.2 財務計算正確性與供應商語意修復）
- **受稽核 Git Commit 與工作樹狀態**：
  - `HEAD`：`7022c56c9c9ee79130e5576a0947e3f8bc5b1aa3`（`main`，與 `origin/main` 同步）
  - 工作樹狀態：包含 Phase 1.2B / 1.2B.1 / 1.2B.2 尚未提交之 13 個修改追蹤檔（`src/twquant/{cli,domain}.py`、`src/twquant/data/{__init__,loader,providers,schemas,storage,sync,validator}.py` 及 4 份文件）與新增模組（`adjustments.py`、`corporate_actions.py`、`coverage.py`、`market_membership.py`）、文件及測試。
  - **稽核合規確認**：本次複稽核**零修改 `src/` 生產程式碼**、**零推進 Phase 1.2C/P2**、**零修改本機 `./data` 市場資料**、**零刪除／跳過／xfail／弱化任何既有測試**；既有 `tests/audit/p1_2b/*.py`（6 檔）雜湊與前次稽核完全一致。
- **配套獨立交付物**：
  - 問題重評與新發現缺陷清單：[P1_2B_FINAL_ISSUES.md](file:///home/tsshih/mygits/quant/docs/audit/P1_2B_FINAL_ISSUES.md)
  - 獨立帳本數值驗證與 9 檔實盤複驗報告：[P1_2B_FINAL_NUMERICAL.md](file:///home/tsshih/mygits/quant/docs/audit/P1_2B_FINAL_NUMERICAL.md)
  - 分項最終放行決策與就緒度矩陣：[P1_2B_FINAL_READINESS.md](file:///home/tsshih/mygits/quant/docs/audit/P1_2B_FINAL_READINESS.md)
  - 新增獨立複稽核測試套件（22 項測試，含全新 50 位 `Decimal` 獨立投資人帳本）：[tests/audit/p1_2b_final/](file:///home/tsshih/mygits/quant/tests/audit/p1_2b_final)

---

## 1. 執行摘要

經過獨立二次深度複稽核，開發端在 Phase 1.2B.1 與 Phase 1.2B.2 中**確實解決了絕大多數核心金融數學與本機資料毀損問題**：
- 原先 9 項失敗之 Phase 1.2B 獨立稽核測試已 **100% 轉綠（`33/33 PASS`）**，既有單元測試（`126/126 PASS`）與 P0–P1.2A 稽核測試（`32/32 PASS`）零回歸。
- 全新 50 位 `Decimal` 獨立投資人帳本（`seed=20261223`，**2,500 組**對抗隨機情境、**11,033 筆**隨機排列事件、**19,676 筆**有效收盤觀測、**1,902 筆**有效開盤對開盤查詢）與生產端純計算引擎精確吻合至機器精度（最大 TRI 相對誤差 `9.02e-16`、最大單日報酬絕對誤差 `4.44e-16`、最大開盤對開盤相對誤差 `4.26e-16`、失敗不變量 **`0`**）。
- 本機全部 **9 檔真實台股標的**（`0050`, `1563`, `1701`, `2317`, `2330`, `2884`, `2888`, `3481`, `6488`，2,793 筆合格列、25 筆公司行動）經獨立帳本逐日重建皆精確吻合（最大日報酬誤差 `2.72e-16`），原始 OHLC 100% 不可變（`0 / 2,793` 差異），且 `2888` 現金增資與 `3481` 缺條款減資皆嚴格阻斷。

**然而，「通過既有稽核測試」並不等同於系統已無財務正確性盲點。** 本次二次深度稽核透過對抗性邊界測試與程式碼路徑審查，在原始 13 項問題的修復邊界外新發現 **9 項未覆蓋缺陷**（**P1 × 6、P2 × 2、P3 × 1**，已於 `tests/audit/p1_2b_final/` 寫成 10 項精準重現失敗之回歸測試）：
1. **歷史面額快照回溯與顯式 `par_values` 繞過（`AUDIT-1.2B-FINAL-001`, P1）**：單一今日快照 `par_value_twd`（如 `4763` 變更後之 `1.0` 元）回溯掛載至 `listing_date`，當 `面額變更` 落於同步區間外會將歷史 10 元面額配股放大 10 倍標為 `VERIFIED`；且顯式傳入 `FinMindProvider(par_values=...)` 會直接繞過同批次 `面額變更` 檢核。
2. **`compute_open_to_open_holding_return(as_of=...)` 漏濾未來價格（`AUDIT-1.2B-FINAL-002`, P1）**：僅對 `corporate_actions` 套用 `as_of`，未過濾 `daily_prices`。
3. **非交易日覆蓋缺口盲點（`AUDIT-1.2B-FINAL-003`, P1）**：僅檢查交易日當日 `covers_date(row_date)`，忽略區間內颱風休市／停牌日之日曆覆蓋縫隙。
4. **預設 CLI 無公司行動覆蓋或 100% 未驗證表仍回報 `total_return_ready=True`（`AUDIT-1.2B-FINAL-004`, P1）**：`build_total_return_prices()` 預設 `require_coverage=False`（CLI 未開啟）且 `DataValidator` 於從未下載 `corporate_actions` 時跳過覆蓋檢核；即令全表 `UNVERIFIED_CORPORATE_ACTIONS`（0 有效列），`DataValidator` 仍回報 `total_return_ready=True`。
5. **預計算 TRI 相容性檢核漏檢 `security_master_version` 與無 `corporate_actions` 路徑（`AUDIT-1.2B-FINAL-005`, P1）**：修改 `security_master` 不會使預計算 TRI 失效；無 `corporate_actions` 時修改 `daily_prices` 仍回傳陳舊預計算 TRI。
6. **全量重建 `build_total_return_prices(incremental=False)` 誤用 `upsert_incremental()`（`AUDIT-1.2B-FINAL-008`, P1）**：導致重分類後改判不合格（上市前）之殘留列永久滯留於 `total_return_prices` 且可通過 PIT 查詢。
7. **次要缺陷（P2/P3）**：尾端停牌日新事件與 `base_index` 變更之增量分歧（`AUDIT-1.2B-FINAL-006`）、同優先級供應商去重受列順序影響（`AUDIT-1.2B-FINAL-007`）、本機 `valuations v0002`／`corporate_actions v0003` 尚未以 1.2B.2 parser 重同步補齊 `raw_*` 欄位（`AUDIT-1.2B-FINAL-009`）。

---

## 2. 原始 13 項問題複評統計（Section 2）

| 複評狀態 | 數量 | 對應原始編號 |
|---|---:|---|
| **`VERIFIED_FIXED`** | **5** | `AUDIT-1.2B-003`、`006`、`007`、`008`、`010` |
| **`PARTIALLY_FIXED`** | **5** | `AUDIT-1.2B-001`、`002`、`004`、`005`、`009` |
| **`DEFERRED_ACCEPTABLE`** | **3** | `AUDIT-1.2B-011`、`012`、`013` |
| **`NOT_FIXED` / `NOT_VERIFIED`** | **0** | — |

各問題詳細證據、源碼行號與對應殘餘測試見 [P1_2B_FINAL_ISSUES.md](file:///home/tsshih/mygits/quant/docs/audit/P1_2B_FINAL_ISSUES.md)。

---

## 3. 各構面深度複稽核摘要（Sections 4–11）

### 3.1 開盤對開盤報酬與 `tr_open_entry` 資訊隔離（Section 4）
- **公式與視窗獨立性**：`tr_open_exit[t+h] / tr_open_entry[t]` 與 `compute_open_to_open_holding_return()` 在除息日進場、除息日出場、區間內多筆股利、同日進出場除息、分割進出場、複合事件、缺開盤／缺收盤、零長度持有期、停牌進出、區間外價格突變與不同查詢視窗下皆精確吻合獨立帳本。
- **開盤時點安全邊界**：代數展開證實除息日 `tr_open_entry_t = TRI_{t-1} * (O_t / P_{t-1}) * (S_t + C_t / P_t)` 相依於當日收盤價 $P_t$，故**僅適用於日終查詢（`>=13:30`）與成對歷史前瞻標籤**（比值中 `TRI_t / P_t` 完全對消），**不可用於盤中／開盤時點查詢（PIT loader 已於 `09:00` 阻擋）或回測撮合**。
- **下游誤用檢查**：全庫 `grep` 確認 `src/twquant/` 無任何程式碼以單一欄位 `tr_open[t+h] / tr_open[t]` 計算持有期報酬；`MarketDataView` 亦未暴露任何未來標籤欄位。
- **殘餘缺陷**：`compute_open_to_open_holding_return(as_of=...)` 未對 `daily_prices` 執行 `as_of` 過濾（`AUDIT-1.2B-FINAL-002`）。

### 3.2 時間序列公司行動組合（Section 5）
- `compose_chronological_events()` 嚴格依 `ex_date` 升序分組，驗證「先拆股後配息」、「先配息後拆股」、「連續拆股」、「反分割後配息」、「停牌期間多筆股利（零虛構中間再投資價）」、「同日複合事件現金僅換算一次」、「不支援後接支援事件全段阻斷」、「歷史修訂／遲到事件／`NaT` 排除」全數正確。
- **殘餘缺陷**：`deduplicate_corporate_actions()` 於同版號、同 `_source_rank`、同 `available_at` 之跨供應商平手情境受輸入列順序影響（`AUDIT-1.2B-FINAL-007`）。

### 3.3 供應商語意與面額歷史有效性（Section 6）
- 除息日與除權日嚴格分離（移除 `or cash_ex_raw`）；TPEx `每仟股無償配股` 與官方 TWSE/TPEx `par_value_twd` 解析正確；無面額（`無面額`）與外幣面額（`美元`）皆回傳 `None`；`symbols=None` 減資 API 遭拒時精確記錄 `PARTIAL`（`missing_capabilities=('CAPITAL_REDUCTION',)`）並與顯式標的 `COMPLETE` 區隔。
- 合成 10 元 → 1 元面額轉換測試在**具備多列歷史 `security_master`** 時正確（2023 用 10 元、2024 用 1 元），缺失面額證據時正確保持 `UNSUPPORTED_MISSING_TERMS`。
- **殘餘缺陷**：真實 TWSE/TPEx OpenAPI 僅提供今日單一快照且被回溯寫入 `effective_date=listing_date`，導致歷史面額變更前之配股在分割落於區間外時遭污染；且顯式傳入 `FinMindProvider(par_values=...)` 會直接繞過同批次 `面額變更` 防呆（`AUDIT-1.2B-FINAL-001`）。

### 3.4 資料覆蓋度與就緒度閘道（Section 7）
- 狀態機（`COMPLETE`、`PARTIAL`、`NOT_FETCHED`、`FAILED`、`UNKNOWN`）、權威空回應 vs 非權威空回應、能力交集（僅同步股利絕不推論涵蓋分割／減資／現增）、重疊與相鄰區間合併、失敗請求、刪除已處理資料集皆運作正確。
- 本機 `2888`（現增）與 `3481`（缺條款減資）於任何跨事件研究視窗（含 `lookback_days=61` 與開盤對開盤）皆絕不靜默產出 `VALID`。
- **殘餘缺陷**：非交易日日曆縫隙盲點（`AUDIT-1.2B-FINAL-003`）與無公司行動覆蓋／全未驗證表仍回報 `total_return_ready=True`（`AUDIT-1.2B-FINAL-004`）。

### 3.5 Point-in-Time 五路徑一致與依賴突變失效（Section 8）
- 五路徑比對（獨立原始 PIT 帳本、查詢時即時重算、相容預計算 TRI、冷快取、熱快取）在微秒級邊界（`available_at - 1µs`、`== available_at`、`+ 1µs`）完全一致。
- 單一依賴突變驗證：歷史價格修正（有 `corporate_actions` 時）、公司行動新修訂版、可用時間戳前移／後移、覆蓋清單擴充、供應商權威覆蓋（`twse` 覆蓋 `finmind`）、研究市場範圍切換（`TWSE+TPEX → TWSE`）皆正確失效重算；`NaT` 永遠無法進入歷史衍生資料；明確區分公開可用時間（`available_at`）與本機擷取時間（`fetched_at`/`retrieved_at`），並確認免費供應商不提供歷史修訂紀錄之外部限制。
- **殘餘缺陷**：`security_master` 版本變更未使預計算 TRI 失效，且無 `corporate_actions` 時修改 `daily_prices` 亦未失效（`AUDIT-1.2B-FINAL-005`）。

### 3.6 全量對增量與視窗獨立性（Section 9）
- 日更、週更、亂序＋重疊批次、缺段補齊、歷史價格修正與 `h = 1, 5, 10, 20, 60, 120` 交易日持有期視窗獨立性皆驗證一致（`< 1e-12`）。
- **殘餘缺陷**：尾端停牌日事件與 `base_index` 變更（`AUDIT-1.2B-FINAL-006`），及全量重建 `incremental=False` 仍呼叫 `upsert_incremental()` 導致殘留不合格列無法刪除（`AUDIT-1.2B-FINAL-008`）。

---

## 4. 測試品質與變更審查（Section 12）

### 4.1 既有非稽核單元測試修改審查（`FinMindProvider._parse_dividends()`）
檢視 [test_p1_2b_corporate_actions_and_valuations.py](file:///home/tsshih/mygits/quant/tests/unit/test_p1_2b_corporate_actions_and_valuations.py#L648-L674) 與 `P1_2B_2_RESOLUTION.md` 第 2 節：
- **審查判定**：**屬於正當且必要的金融合約修正（非弱化測試）**。
- 原測試在 Phase 1.2B 撰寫時呼叫 `FinMindProvider._parse_dividends(raw_2884_div)`（未提供任何面額資訊）卻斷言產出 `1.020033197`，實質上是在鎖定已遭稽核否決的「硬編碼除以 10 元面額」錯誤假設（`AUDIT-1.2B-009`）。
- 修改後的測試**同時驗證正向與負向兩條合約**：(1) 顯式提供 `par_values={"2884": 10.0}` 產出 `1.020033197 (VERIFIED)`；(2) 省略 `par_values` 產出 `NaN (UNSUPPORTED_MISSING_TERMS)`。涵蓋力高於原版，未弱化測試。
- 唯同時需注意，我們的複稽核進一步發現顯式傳入 `par_values` 會繞過 `DataSyncPipeline` 的同批次 `面額變更` 防呆（`AUDIT-1.2B-FINAL-001`），此屬生產端設計盲點而非該單元測試弱化。

### 4.2 既有獨立稽核測試完整性驗證
比對 `tests/audit/test_*.py`（3 檔，32 項測試）與 `tests/audit/p1_2b/*.py`（6 檔，33 項測試，檔案修改時間 `Dec 21 17:46–17:52`）之內容與 SHA-256 雜湊，確認**全數 65 項既有獨立稽核測試 100% 保持原貌，無任何修改、跳過、xfail 或弱化**。

### 4.3 開發端新增單元測試之品質評析（`test_p1_2b_1_integrity.py`、`test_p1_2b_2_financial_correctness.py`）
- **優點**：大量採用獨立手算值與獨立 50 位 `Decimal` 參考實作，未重用生產公式，並涵蓋真實儲存層與 DuckDB PIT 查詢路徑。
- **發現之盲區（未能揭露本次新缺陷的原因）**：
  1. `test_p1_2b_2_financial_correctness.py` 的 `4763` 面額變更測試**將 2025-06-30 `面額變更` 放在同一次同步區間內**，且未傳入 `FinMindProvider(par_values=...)`，因而未能測出「分段只同步 2024 年」與「顯式 `par_values` 繞過防呆」兩大真實缺陷（`AUDIT-1.2B-FINAL-001`）。
  2. `test_p1_2b_1_integrity.py` 的覆蓋測試皆預先寫入他檔標的之 `_coverage.json` 或顯式傳 `require_coverage=True`，未測「從未同步 `corporate_actions` 時走預設 CLI 路徑」與「全表未驗證之就緒判定」（`AUDIT-1.2B-FINAL-004`），也未測非交易日覆蓋縫隙（`AUDIT-1.2B-FINAL-003`）。
  3. `test_p1_2b_1_integrity.py` 的快取失效測試僅突變 `corporate_actions`，未單獨突變 `security_master` 或在無 `corporate_actions` 時突變 `daily_prices`（`AUDIT-1.2B-FINAL-005`），亦未測試重分類後 `--full-rebuild` 移除不合格列（`AUDIT-1.2B-FINAL-008`）。
  4. `test_p1_2b_2_financial_correctness.py` 的開盤對開盤測試未傳入早於 `exit_date` 的 `as_of` 驗證價格 PIT 過濾（`AUDIT-1.2B-FINAL-002`）。

---

## 5. 回歸測試與程式碼品質執行紀錄（Section 13）

| 檢核指令 | 類別 | 結果 | 詳細統計 |
|---|---|---|---|
| `uv sync --offline` | 環境同步 | **PASS** | `Resolved 27 packages in 1ms; Checked 25 packages in 3ms` |
| `uv run ruff check .` | 靜態 lint | **PASS** | `All checks passed!`（0 errors） |
| `uv run ruff format --check .` | 程式碼格式 | **PASS** | `81 files already formatted` |
| `uv run pytest tests/unit -v` | 既有單元測試 | **PASS** | **`126 passed, 0 failed`**（`35.81s`） |
| `uv run pytest tests/audit/test_*.py -v` | 既有 P0–P1.2A 稽核測試 | **PASS** | **`32 passed, 0 failed`**（`6.86s`） |
| `uv run pytest tests/audit/p1_2b -v` | 既有 Phase 1.2B 稽核測試 | **PASS** | **`33 passed, 0 failed`**（`47.62s`，100% 轉綠） |
| `uv run pytest tests/audit/p1_2b_final -v` | **本次新增複稽核測試（22 項）** | **12 PASS / 10 FAIL** | `12 passed, 10 failed`（`65.32s`；10 項失敗精準對應 8 項新發現生產缺陷 `FINAL-001`~`008`） |
| `uv run pytest tests/audit -v` | 全部稽核測試（既有 65 ＋ 新增 22） | **77 PASS / 10 FAIL** | 既有 65/65 全過；新增複稽核 12 PASS / 10 FAIL |
| `uv run pytest -v` | 全專案離線套件 | **203 PASS / 10 FAIL / 1 SKIP** | `117.50s`；1 skip 為預設停用之 `--run-live` 連線測試；10 fail 皆為本次新增複稽核缺陷重現測試 |
| `uv run twquant inventory` & `validate-data` | 本機 `./data` CLI 驗證 | **WARN / READY** | `status=WARN, research_ready=True, errors=0, warnings=6`（4 項 readiness 皆為 `True`） |
