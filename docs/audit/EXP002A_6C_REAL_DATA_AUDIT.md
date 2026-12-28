# EXP002A.6C — Independent Real Acquisition Audit（Stage B 全量實測資料獨立驗收報告）

- **稽核日期**：2026-12-28（Asia/Taipei）
- **稽核性質**：**完全獨立、從零重算（From-Scratch Read-Only Audit）**——直接從 `data/exp002a_stage_b/raw/**/*.json.gz`、`manifest/stage_b_request_manifest.json`、`state/fetch_state.jsonl` 與 `state/provider_coverage.json` 逐檔解壓、獨立計算 SHA-256、逐列驗證 JSON Schema／`stock_id`／主副日期欄位，**絕不使用 production validator 作為唯一驗證依據**。
- **隔離紀律聲明**：
  - 完整保留 `EXP002A.6B` 全數稽核報告、問題清單與 26 項獨立測試。
  - **零修改任何 production code（`src/`、`experiments/`）、raw data、manifest 或 Session A outputs**。
  - **零啟動任何下載或外部 HTTP 請求**。
- **配套稽核產物**：
  - 問題分級清單（P0/P1/P2/P3）：[EXP002A_6C_REAL_DATA_ISSUES.md](EXP002A_6C_REAL_DATA_ISSUES.md)
  - 獨立覆蓋率重算表（`1,954` 列）：[independent_provider_coverage.csv](independent_provider_coverage.csv)
  - 全量空回應對帳表（`838` 列）：[empty_response_reconciliation.csv](empty_response_reconciliation.csv)
  - 跨資料源公司行動差異表（`50` 列）：[cross_provider_event_mismatches.csv](cross_provider_event_mismatches.csv)
  - 獨立驗收自動化測試套件：`tests/audit/exp002a/test_exp002a_6c_real_acquisition_audit.py`

---

## 一、四項最終就緒判定總覽（GO / CONDITIONAL GO / NO-GO）

| # | 驗收面向 | 最終判定 | 核心獨立實證與放行條件 |
|---|---|---|---|
| **1** | **Raw acquisition correctness** | **GO** | 獨立從零解壓驗證全部 **`1,954 / 1,954`** `.json.gz` 檔案：**`963`** 唯一證券、**`1,954`** 唯一請求（`0` 重複）、**`1,116`** non-empty、**`838`** empty、**`25,244`** 筆原始紀錄、`9,374,898` bytes 未壓縮 / `1,462,037` bytes gzip、**`0` failed、`0` quarantined、`0` corrupt gzip、`0` SHA-256 mismatch、`0` schema drift、`0` `stock_id` 錯置、`0` 筆主事件日期 `>= 2026-01-01`**（僅 12 筆 2025-12 除息股利之合法現金「發放日」`CashDividendPaymentDate` 落於 2026-01，非 2026 行情／事件汙染）。 |
| **2** | **Economic coverage readiness** | **CONDITIONAL GO** | 傳輸成功（Transport `1,954/1,954`）**不等於**經濟覆蓋 100% 無缺漏！獨立跨源交叉比對揭露三類實質經濟缺口：① **`1` 筆假空回應（`6283` 淳安）**：FinMind 權威空（0 筆），但 TWSE `TWT49U` 有 `2017-06-29` 真實權息事件；② **`2` 筆年底跨界截斷（`6488` 環球晶 NT$2.00、`6561` 是方 NT$6.60，均為 `2025-12-31` 除息）**：因 FinMind `date` 欄位為除息基準日（落於 2026-01）而被 `end_date=2025-12-31` 截斷，但官方 TPEx `exDailyQ` 完整保留；③ **`295` 檔 TPEx 減資空回應 ＋ `36` 檔 TPEx 非空減資 ＋ `6` 筆 TPEx 面額變更**因缺少 TPEx 官方減資／面額變更批次端點，僅屬單一來源（FinMind-only），無法官方交叉佐證。**放行條件**：正規化必須以 **TWSE `TWT49U` + TPEx `exDailyQ` 作為官方除權息主體骨幹**並與 FinMind 雙向交叉合併，絕不可單獨以 FinMind 作為唯一真相來源。 |
| **3** | **Normalization readiness** | **CONDITIONAL GO（需先處理 5 項實證 P1 規則再產出正式 TRI）** | 原始資料已完整到位可供 EXP002A.7 開發與驗證正規化管線，但**實證真實資料揭露 5 項 P1 級資料陷阱**，若未於正規化層顯性處理將直接導致錯誤 TRI：<br>① **`AUDIT-EXP002A6C-001`（P1）**：FinMind **4 筆漏失官方事件**（`6283` `2017-06-29`、`2030` `2017-07-26`、`6488` `2025-12-31`、`6561` `2025-12-31`）與 **1 筆除息日錯 7 天**（`8431` FinMind `2024-06-20` vs 官方 TPEx `2024-06-27`）；<br>② **`AUDIT-EXP002A6C-002`（P1）**：FinMind **5 筆現金股利嚴重偏差／被同日特別股增資覆寫為 0**（含重點標的 **`2888` `2020-08-05`** TWSE NT$0.388124 vs FinMind `0.0`；`3036` `2020-08-24` NT$2.088556 vs `0.0`；`3702` `2019-08-20` NT$2.70 vs `0.0`；`3594` `2017-09-06` NT$0.201359 vs `0.0`；`3680` `2021-03-11` 官方終版 NT$1.361480 vs FinMind 舊版未調整 NT$1.50）；<br>③ **`AUDIT-EXP002A6C-003`（P1）**：**14 筆 TPEx 股票股利面額換算地雷**（`3086`, `5536`, `5904`, `6763`, `8932`）：FinMind 股票股利欄位並非統一對齊現時面額，若直接除以 Stage A `security_master` 之 `CURRENT_SNAPSHOT` `par_value_twd` 將造成 **2x～10x 嚴重錯誤配股率**（TPEx 必須強制採 `tpex_exdailyq` 欄 14「每仟股無償配股」）；<br>④ **`AUDIT-EXP002A6C-004`（P1）**：**15 筆特別股現金增資混入普通股 `stock_id`**（含重點標的 **`2887`** `2018-10-09` 認購價 NT$50 與 `2022-06-28`、**`2888`** `2019-09-09` 與 `2020-08-05` 認購價 NT$45），若未與官方 `TWT49U` 對齊過濾將把普通股 TRI 誤切為 `UNSUPPORTED_EVENT_TYPE`；<br>⑤ **`AUDIT-EXP002A6B-011`（P1 實證確認）**：全量 7,671 筆 FinMind 股利中**唯一缺 `AnnouncementTime` 的就是基準 `0050` 全部 `18/18` 筆**（加上 `finmind_split` 全部 25 筆與 `finmind_capred` 全部 172 筆皆 `available_at=NaT`），必須於正規化層落地官方除權息 PIT `available_at` 規則。 |
| **4** | **C1 incremental acquisition readiness** | **CONDITIONAL GO（標的數與防重複完全正確，但 Manifest Schema 與管線 P1 須先補齊才可啟動下載）** | 獨立核對 `c1_incremental_manifest.json` 與 `c1_terminal_dependency_inventory.csv`：**`824`** 檔增量普通股 ＋ **`3`** 檔結算依賴（`2883B`, `3716`, `3717`）＝ **`827`** 檔新增唯一標的、**`1,654`** 筆新增 FinMind 請求（與既有 963 檔 Stage B **零標的重複、零請求重複**，且 100% 複用既有 28 檔官方大表 ＋ 1 檔 `finmind_split`）。<br>**阻斷直接重用既有管線之 P1 條件（`AUDIT-EXP002A6C-005`, P1）**：① `c1_incremental_manifest.json` 的 request schema **缺少 `StageBRequestSpec.from_dict()` 必備之 5 個欄位**（`dedup_key`, `endpoint_url`, `params`, `schema_version`, `estimated_raw_bytes`），且 `request_id` 命名格式不同（`finmind_dividend_1103_2017_2025` vs Stage B `finmind_dividend_1103`），**直接餵給 `StageBAcquisitionPipeline` 會立刻報 `KeyError` 崩潰**；② 併入既有 Stage B 執行前須先修復 `EXP002A.6B` 之 P1 缺陷（`001`、`002`、`003`、`004`、`009`）並加上 `end_date` 跨年除息補抓檢查（如 `6488`/`6561` `2025-12-31` 類案件）；③ `c1_terminal_dependency_inventory.csv` 中 34 檔 C1 增量下市股仍有 **`24` 檔非跨月下市股標記為 `UNVERIFIED_NON_CROSSING_NEEDS_OFFICIAL_AUDIT`** 與 **`7` 檔跨月下市股標記為 `SECONDARY_SOURCE_NEEDS_OFFICIAL_FILING`**（須於 C1 研究前完成官方核實，但非阻斷 Raw 下載）。 |

---

## 二、Section 1 — Independent Acquisition Verification（完全獨立從零重算）

不呼叫任何 `stage_b_acquisition.py` validator，直接以獨立腳本遍歷 `data/exp002a_stage_b/raw/**/*.json.gz`（全部 1,954 檔）重新計算與對帳：

| 驗收指標 | Session A 宣稱值 | 獨立從零重算值 | 判定 |
|---|---:|---:|---|
| 唯一證券數（`manifest["securities"]`） | `963` | **`963`**（`961` 普通股 ＋ `0050` ＋ `2887I`） | **EXACT MATCH** |
| 唯一請求數（`manifest["requests"]`） | `1,954` | **`1,954`**（`unique id=1954`, `unique dedup_key=1954`） | **EXACT MATCH** |
| 磁碟 `.json.gz` 檔案總數 | `1,954` | **`1,954`** | **EXACT MATCH** |
| `SUCCEEDED_NON_EMPTY` | `1,116` | **`1,116`** | **EXACT MATCH** |
| `SUCCEEDED_EMPTY` | `838` | **`838`**（`16` dividend ＋ `822` capred） | **EXACT MATCH** |
| 原始紀錄總筆數（Raw Records） | `25,244` | **`25,244`** | **EXACT MATCH** |
| 未壓縮總位元組 / gzip 總位元組 | `9,374,898` / `1,462,037` | **`9,374,898` / `1,462,037`** | **EXACT MATCH** |
| `FAILED` / `QUARANTINED` | `0` / `0` | **`0` / `0`**（`quarantine/` 不存在） | **EXACT MATCH** |
| 逐檔 gzip 解壓 & SHA-256 重算 | `1,954 / 1,954` | **`1,954 / 1,954`**（`0` 損毀、`0` 不符） | **PASS** |
| 逐列 JSON Schema（全列非僅 `data[0]`） | — | **`0` 錯誤**（TWSE `49U>=15`, `AUU>=11`, `B8U>=9`; TPEx `stat=="ok"` 且 `>=21` 欄; FinMind `status==200` 且 `msg.lower()=="success"`） | **PASS** |
| 逐列 `stock_id == req.symbol`（全部 1,925 per-symbol 檔） | — | **`0` 錯股** | **PASS** |
| 主日期 `date` 越界或 `>= 2026-01-01` | `0` | **`0` 筆**（全部嚴格落於請求區間且 `<= 2025-12-31`） | **PASS** |
| 副日期欄位 `>= 2026-01-01` 獨立查核 | 未區分檢核 | **`12` 筆**（全數為 `2025-12` 除息之合法 `CashDividendPaymentDate` 落於 `2026-01-08..2026-01-22`，例如 `2330` `2025-12-17` 除息 → `2026-01-08` 發放；**`0` 筆 2026 除息日或 2026 公告日**） | **PASS（無 Holdout 汙染）** |

### 各資料集獨立重算明細

| Dataset | Provider | Non-Empty 檔 | Empty 檔 | 原始紀錄總筆數 | 經濟交叉驗證狀態 |
|---|---|---:|---:|---:|---|
| `twse_twt49u` | `twse` | `9` | `0` | `9,002` | 官方 TWSE 除權息（963 聯集命中 `4,967` 筆） |
| `twse_twtauu` | `twse` | `9` | `0` | `242` | 官方 TWSE 減資（963 聯集命中 `131` 筆，與 FinMind 100% 吻合） |
| `twse_twtb8u` | `twse` | `1` | `0` | `8` | 官方 TWSE 面額變更（963 聯集命中 `6` 筆，與 FinMind 100% 吻合） |
| `tpex_exdailyq` | `tpex` | `9` | `0` | `8,124` | 官方 TPEx 除權息（963 聯集命中 `2,472` 筆） |
| `finmind_split` | `finmind` | `1` | `0` | `25` | 963 聯集 `13` 筆（`6` 筆 TWSE 有 `TWTB8U` 佐證、`6` 筆 TPEx ＋ `0050` 單一來源） |
| `finmind_dividend` | `finmind` | `947` | `16` | `7,671` | 1 筆假空（`6283`）；另有 3 筆非空檔漏官方事件（`2030`, `6488`, `6561`） |
| `finmind_capred` | `finmind` | `140` | `822` | `172` | TWSE `104` 非空 ＋ `527` 空 100% 吻合 `TWTAUU`；TPEx `36` 非空 ＋ `295` 空單一來源 |
| **合計** | — | **`1,116`** | **`838`** | **`25,244`** | 詳見 [independent_provider_coverage.csv](independent_provider_coverage.csv) |

---

## 三、Section 2 — Authoritative Empty Audit（838 筆空回應全量官方對帳）

嚴格區分 **Transport Success（HTTP 200 + `status==200, msg=="success", data==[]`）** 與 **Economic Coverage（真實市場是否確實零公司行動）**。完整 838 列見 [empty_response_reconciliation.csv](empty_response_reconciliation.csv)：

### 3.1 `16` 筆 Empty `finmind_dividend` 對帳結果

| 分類 | 檔數 | 標的清單 | 獨立官方交叉比對結論 |
|---|---:|---|---|
| **`FALSE_EMPTY_PROVIDER_OMISSION`（假空回應！P1）** | **`1`** | **`6283`（淳安，TWSE）** | **重大發現**：FinMind 經 2 次嘗試後回傳 `HTTP 200, status=200, msg="success", data=[]`（Session A 標為權威空）；**但 TWSE 官方 `twse_twt49u_2017.json.gz` 明確記載 `6283` 於 `2017-06-29`（106年06月29日）有除權息（`before=60.50, after=57.14, 權值+息值=3.357143, 權息`）！** 證實 FinMind `status=200, data=[]` **不等於**經濟上無事件。 |
| **`CONFIRMED_EMPTY_SETTLEMENT_WINDOW`** | **`1`** | **`2887I`（台新辛特，`SETTLEMENT_ONLY`）** | 限縮視窗 `2025-07-24..2025-12-31`（上市首日即開始）經 TWSE `TWT49U` 2025 核實確為 `0` 筆配息，空回應正確。 |
| **`CONFIRMED_AUTHORITATIVE_EMPTY`** | **`14`** | TWSE(8): `1903, 2007, 2305, 2349, 3041, 3308, 6695, 9955`<br>TPEx(6): `3083, 3176, 3508, 4157, 4903, 5475` | 全部 `14` 檔於官方 `twse_twt49u`（9 年）與 `tpex_exdailyq`（9 年）均為 `0` 筆除權息；均為連年虧損或生技／轉型無配息公司，且均非下市股（`0` 檔下市不支援問題）。 |

### 3.2 `822` 筆 Empty `finmind_capred` 對帳結果

| 分類 | 檔數 | 市場歸屬 | 獨立官方交叉比對結論 |
|---|---:|---|---|
| **`CONFIRMED_AUTHORITATIVE_EMPTY`** | **`527`** | TWSE（`526` 普通股 ＋ `2887I`） | 與官方 TWSE `twse_twtauu`（2017–2025 全部 9 年）交叉核對：**`0` 筆假空**（且非空 104 檔 TWSE 減資 131 筆事件與 `TWTAUU` 131 筆事件**筆數、日期、前後參考價 100% 精確一致**）。 |
| **`UNVERIFIED_EMPTY_NO_TPEX_OFFICIAL_SOURCE`** | **`295`** | TPEx（上櫃普通股） | **關鍵區分**：此 295 檔 Transport 100% 成功（`status=200, data=[]`），但因 Stage B 未收錄 TPEx 官方減資批次表，**缺乏第二獨立官方來源交叉佐證**。必須在經濟覆蓋報告中顯性區分為「單一來源空回應」，不可與 TWSE 雙源核實之 527 檔混為一談。 |

### 3.3 七大風險排查結論

- **Delisted symbol unsupported**：檢查全部 `24` 檔終止／下市標的（`historical_termination_evidence.csv`），FinMind 均正常支援歷史股利與減資（`0` 筆假空；僅正常呈現下市前事件，例如 `2448` 2 筆、`2888` 9 筆、`5317` 1 筆 TPEx 減資）。
- **Historical provider coverage gap**：**發現（P1）**——2017 年 TWSE 兩筆官方除權息在 FinMind 完全漏失（`6283` `2017-06-29`、`2030` `2017-07-26`）。
- **Incorrect API date range / boundary truncation**：**發現（P1）**——FinMind `TaiwanStockDividend` 以「除權息基準日／申報日 `date`」而非「除息交易日 `CashExDividendTradingDate`」做 `start_date`/`end_date` 篩選！因此 **`6488`（環球晶）與 `6561`（是方）於 `2025-12-31` 的真實除息**因基準日落於 `2026-01` 而被 `end_date=2025-12-31` **靜默截斷**（官方 TPEx `tpex_exdailyq_2025.json.gz` 完整記載 `6488` NT$2.00 與 `6561` NT$6.60）。
- **ETF or preferred share unsupported**：`0050` ETF 18 筆現金股利與 1 筆 4-for-1 分割均有資料，但 `0050` `18/18` 筆皆缺 `AnnouncementDate`/`AnnouncementTime`（全 963 檔唯一缺公告時間之標的）；`2887I` 特別股於 `2025-07-24..2025-12-31` 確無除息。
- **Symbol mapping error**：無錯股回傳（`0 / 1,925`）；但 **FinMind 將金控「特別股現金增資」映射到普通股 `stock_id`**（`15` 筆，如 `2887`, `2888`, `2881`, `2882`, `2891`）。
- **Provider permission limitation / Silent truncation**：無 HTTP 401/403 權限失敗，無單檔筆數上限截斷（`2330` 完整 29 筆、`twse_twt49u_2025` 完整 1,358 筆）。

---

## 四、Section 3 — Independent Financial Event Checks（10 檔重點標的 ＋ 全市場差異）

### 4.1 10 檔重點標的逐檔獨立核對表

| 標的 | 市場 / 角色 | FinMind 股利列（現/股/增） | 官方除權息筆數 | 減資（FM vs TWSE） | 分割／面額（FM vs TWSE） | 獨立稽核發現與差異證據 |
|---|---|---:|---:|---|---|---|
| **`0050`** | TWSE / `BENCHMARK` | `18`（18/0/0） | `18`（TWT49U） | N/A vs `0` | **`1`**（`2025-06-18` 4:1 `188.65->47.16`）vs `0` | **P1（`AUDIT-EXP002A6B-011`）**：全 963 檔**唯一缺 `AnnouncementTime`** 之標的（`18/18` 筆均空）＋ 分割 `available_at=NaT`；若未補官方除息 PIT 規則，`deduplicate_corporate_actions()` 將清空 0050 所有股利與分割。18 筆日期與金額與 TWSE 100% 吻合。 |
| **`2330`** | TWSE / `CONSTITUENT` | `29`（29/0/0） | `29`（TWT49U） | `0` vs `0` | `0` vs `0` | **100% 跨源精確吻合**（29 筆季／年配息全具 `AnnouncementTime`；2025-12-17 除息之 `CashDividendPaymentDate=2026-01-08` 為合法發放日，無 2026 汙染）。 |
| **`2888`** | TWSE / `CONSTITUENT` | `9`（5/1/5） | `9`（TWT49U） | `0` vs `0` | `0` vs `0` | **P1（`AUDIT-EXP002A6C-002`）**：**`2020-08-05`** TWSE `TWT49U` 明載現金除息 **`NT$0.388124`**（`before=8.49, after=8.10, kind='息'`），**但 FinMind 同日紀錄僅存特別股現增（認購價 NT$45、2.22 億股）且 `CashEarningsDistribution=0.0`！** 直接導致普通股漏計 4.57% 配息且誤判成 `RIGHTS_ISSUE` 切斷 TRI。另 2019-09-09 亦為認購價 NT$45 之特別股增資。終端合併 `2888 -> 0.6720*2887 + 0.175*2887I` 獨立存於 `terminal_event_revisions.csv`（3 修訂）。 |
| **`2887`** | TWSE / `CONSTITUENT` | `14`（9/8/2） | `9`（TWT49U） | `0` vs `0` | `0` vs `0` | **P1（`AUDIT-EXP002A6C-004`）**：9 筆常規除權息 100% 吻合，但 FinMind 多出 **3 筆全零空表列**（`2017-07-17`, `2018-07-10`, `2019-07-15` 全數 0.0）及 **2 筆官方 `TWT49U` 不存在之現增列**（`2018-10-09` 認購價 NT$50 為台新戊特二特別股增資、`2022-06-28` 認購價 NT$17.65），不可污染普通股 `2887` TRI。 |
| **`2887I`** | TWSE / `SETTLEMENT_ONLY` | `0` | `0` | `0` vs `0` | `0` vs `0` | **100% 確認無誤**（`2025-07-24..2025-12-31` 雙源確認無股利、無減資；Stage A 110/110 交易日完整）。 |
| **`2448`** | TWSE / `CONSTITUENT` | `2`（2/0/0） | `2`（TWT49U） | `0` vs `0` | `0` vs `0` | **100% 跨源精確吻合**（2018、2019 兩筆配息；終端 `2448 -> 0.5*3714` 獨立存於 `terminal_event_revisions.csv`）。 |
| **`3714`** | TWSE / `CONSTITUENT` | `3`（3/0/0） | `3`（TWT49U） | `0` vs `0` | `0` vs `0` | **100% 跨源精確吻合**（2022–2025 3 筆配息）。 |
| **`3481`** | TWSE / `CONSTITUENT` | `7`（7/0/0） | `7`（TWT49U） | **`3` vs `3`** | `0` vs `0` | **日期與參考價 100% 跨源吻合**（`2022-10-11`, `2023-08-28`, `2024-08-26` 均為現金減資退還股款）；惟雙源皆缺減資換股率與退還金額，正規化須正確標記 `UNSUPPORTED_MISSING_TERMS` 並安全切段（或另補 MOPS 核實條款）。 |
| **`6488`** | TPEx / `CONSTITUENT` | **`14`**（14/0/0） | **`15`**（exDailyQ） | `0` vs N/A | `0` vs N/A | **P1（`AUDIT-EXP002A6C-001`）**：**`2025-12-31` 現金除息 `NT$2.00`**（`before=413.00, after=411.00`）存在於官方 `tpex_exdailyq_2025.json.gz`，**但在 FinMind 完全漏失**（因 FinMind 基準日 `date` 落於 2026-01 被 `end_date=2025-12-31` 截斷）！若單依 FinMind 會遺失 2025 封關日除息。 |
| **`2884`** | TWSE / `CONSTITUENT` | `11`（9/9/2） | `11`（TWT49U） | `0` vs `0` | `0` vs `0` | **100% 跨源日期吻合**（9 筆除權息 ＋ `2017-04-14`, `2023-04-07` 兩筆普通股現金增資均同時列於 `TWT49U` 與 FinMind；現增依法標為 `UNSUPPORTED_EVENT_TYPE` 切段）。 |

### 4.2 全市場 963 檔跨資料源差異統計（共 `50` 筆列於 `cross_provider_event_mismatches.csv`）

| 差異類別 | 筆數 | 嚴重度 | 代表案例與財務影響 |
|---|---:|---|---|
| `OFFICIAL_ONLY_MISSING_IN_FINMIND` | `4` | **P1** | `6283` (`2017-06-29` 權息)、`2030` (`2017-07-26` 息 NT$0.30)、**`6488` (`2025-12-31` 息 NT$2.00)**、`6561` (`2025-12-31` 息 NT$6.60) |
| `CASH_AMOUNT_MISMATCH_OR_DROPPED_IN_FINMIND` | `5` | **P1** | **`2888` (`2020-08-05` NT$0.388124 vs `0`)**、`3036` (`2020-08-24` NT$2.088556 vs `0`)、`3702` (`2019-08-20` NT$2.70 vs `0`)、`3594` (`2017-09-06` NT$0.201359 vs `0`)、`3680` (`2021-03-11` 官方終版 NT$1.361480 vs FinMind 舊版 NT$1.50，證實 FinMind 未同步除息前股數調整修訂) |
| `EX_DATE_MISMATCH_FINMIND_VS_OFFICIAL` | `1` | **P1** | `8431`（匯鑽科）：FinMind `2024-06-20` vs 官方 TPEx `2024-06-27`（錯 7 天，證實 FinMind 未同步除息日延期修訂） |
| `STOCK_DIVIDEND_PAR_VALUE_UNIT_MISMATCH` | `14` | **P1** | `3086`（4 筆）、`5904`（6 筆）、`5536`（1 筆）、`6763`（1 筆）、`8932`（2 筆）：若將 FinMind 股票股利除以 Stage A `security_master` 現時 `par_value_twd`（1.0 / 2.5 / 5.0）會產生 **2x～10x 嚴重錯誤配股率**（註：`3086`、`5904` 是在 **2026** 或非 2017–2025 變更面額，故 `CURRENT_SNAPSHOT` 面額 1.0 已混入未來資訊，構成 **2026 Look-Ahead 洩漏陷阱**！而 `8932` 變更面額為 2.5 後，FinMind 仍將 `StockEarningsDistribution` 誤以面額 5 換算，唯官方 TPEx 欄 14「每仟股配股」100% 正確！） |
| `FINMIND_ONLY_RIGHTS_OR_PREFERRED_ISSUE` | `15` | **P2** | `2887`(×2), `2881`, `2882`, `2891`(×2), `1101`, `1522`, `3312`, `5871`, `8027`, `8112`(×2), `8916`, `9941`：特別股增資或非除權交易混入普通股 `stock_id` |
| `SPLIT_OR_PAR_CHANGE_FINMIND_ONLY_NO_OFFICIAL_BULK` | `7` | **P1(1) / P2(6)** | `6548` `2022-09-05` 2.5x 非整數面額變更（P1）＋ 其餘 5 筆 TPEx 面額變更 ＋ `0050` 4:1 分割（P2） |
| `CONCURRENT_CAPRED_EXDIV_OMITTED_FROM_TWT49U` | `4` | **P2** | `2323` (`2022-10-14`), `3356` (`2024-10-31`), `6197` (`2017-09-19`), `8150` (`2018-10-18`)：符合 TWSE `TWT49U` 官方備註「本表不含除息併案辦理退還股款減資之資料」，反而在 FinMind 與 `TWTAUU` 可互相印證（正規化應以 FinMind 補齊並與減資切段協同處理） |

> 另查：其餘 `186` 筆 FinMind-only 事件（總計 `206 - 20 = 186`）均早於 Stage A 上市／上櫃首日（屬興櫃 Emerging Market 期間之除權息），對 TWSE/TPEx 研究視窗無影響，正規化時依上市日與市場資格過濾即可。

---

## 五、Section 4 — Incremental Expansion Readiness（C1 增量擴展獨立稽核）

唯讀審查 `experiments/exp003b_2_foundation/c1_incremental_manifest.json`、`c1_terminal_dependency_inventory.csv` 與 `experiments/exp003b_classification_pilot/c1_historical_union.csv`：

| 稽核項目 | 規格目標 | 獨立唯讀實測值 | 判定 |
|---|---|---|---|
| **C1 歷史聯集 vs Stage B 963** | `1,785` 聯集 − `961` 重疊 ＝ `824` | `1,785` 聯集，`961` 重疊，`824` 新增普通股（與 `c1_incremental_stage_b_symbols.csv` 100% 一致） | **PASS** |
| **新增結算依賴** | `3` 檔（`2883B`, `3716`, `3717`） | `3` 檔，`role="SETTLEMENT_ONLY"`，各自嚴格限縮有效視窗（`2021-12-30..`, `2024-09-02..`, `2025-08-15..` 至 `2025-12-31`） | **PASS** |
| **新增唯一標的總數** | `827` 檔（`824 + 3`） | **`827`** 唯一標的 | **PASS** |
| **預估新增請求數** | `1,654` 筆（`827 × 2`） | **`1,654`** 唯一 `request_id`（`827` `finmind_dividend` ＋ `827` `finmind_capred`） | **PASS** |
| **無重複既有 Stage B 請求** | `0` 重疊 | `overlap(c1_syms, stage_b_963) = 0`、`overlap(c1_req_ids, stage_b_1954) = 0`、`overlap((ds, sym)) = 0`；100% 複用既有 28 檔官方大表 ＋ 1 檔 `finmind_split` | **PASS** |
| **2026 Holdout 隔離** | `0` 筆 `> 2025-12-31` | `0` 筆越界日期 | **PASS** |
| **C1 終端下市依賴盤點** | `54` 檔（`20` 既有 ＋ `34` 增量） | `54 / 54` 全數落於 `Stage B (963) ∪ C1 (827) = 1,790` 標的內；所有已知換股存續標的（`3714`, `6488`, `3653`）均已在 Stage B 963 中；惟 **`24` 檔非跨月增量下市股待審核**、**`7` 檔跨月增量下市股待官方公告核實** | **CONDITIONAL** |
| **直接相容 `StageBAcquisitionPipeline`** | 可安全重用 EXP002A.6 管線 | **FAIL（P1 `AUDIT-EXP002A6C-005`）**：`c1_incremental_manifest.json` 缺少 `StageBRequestSpec.from_dict()` 必備 5 欄位（`dedup_key`, `endpoint_url`, `params`, `schema_version`, `estimated_raw_bytes`），且 `request_id` 命名格式不一致（多了 `_2017_2025` 後綴），直接傳入現行管線會失敗 | **FAIL（需轉接器／補齊欄位）** |

---

## 六、獨立自動化測試結果

- 新增獨立實測驗收測試：`tests/audit/exp002a/test_exp002a_6c_real_acquisition_audit.py`
- 同步保留並重跑：`tests/audit/exp002a/test_exp002a_6b_acquisition_audit.py`（26 項全過）
- 所有測試全程唯讀，未寫入任何 `data/exp002a_stage_b/` 或 Session A outputs。
