# EXP002A.6B — Stage B Acquisition Pipeline 獨立稽核報告

- **稽核日期**：2026-12-24（Asia/Taipei）
- **稽核模式**：唯讀程式碼審查（read-only code review）＋ 獨立離線對抗性測試（mock transport + temporary fixtures）＋ 唯讀驗證生產 manifest 與已落盤官方大表快照。
- **隔離紀律聲明**：
  - **零修改任何生產程式碼**（`src/`、`experiments/` 零異動）。
  - **零修改、零刪除、零覆寫 Session A 使用中之任何檔案**（`data/exp002a_stage_b/`、`outputs/exp002a_5_stage_b/` 全程唯讀）。
  - **零執行全量下載或任何外部 HTTP 請求**。
  - 所有對抗測試與 fixture 皆運行於 pytest `tmp_path` 隔離目錄。
- **詳細缺陷清單**：見 [EXP002A_6B_ACQUISITION_ISSUES.md](EXP002A_6B_ACQUISITION_ISSUES.md)（共 12 項：`0` 項 P0、`7` 項 P1、`4` 項 P2、`1` 項 P3）。
- **獨立稽核測試套件**：`tests/audit/exp002a/test_exp002a_6b_acquisition_audit.py`（26 項測試全數通過）。

---

## 一、三大就緒判定總覽（GO / CONDITIONAL GO / NO-GO）

| # | 評估面向 | 獨立判定 | 核心理由與放行條件 |
|---|---|---|---|
| **1** | **Acquisition pipeline readiness** | **CONDITIONAL GO**（現行 Session A 原始下載可安全繼續完成；進入正式凍結／復用前須完成 3 項 P1 防護與收尾檢核） | **Manifest 本身完全正確**：`963` 檔唯一標的（`961` 成分股 ＋ `0050` ＋ `2887I`）、`1,954` 筆唯一去重請求、零 Stage A 重複下載、零 2026 Holdout 請求、Token 嚴格僅走記憶體 Header 且零落盤洩漏；已落盤之官方大表（28 檔）與首批 FinMind 快照 SHA-256 100% 吻合。<br>**放行前必補（P1）**：① 收斂 payload 驗證缺口（`AUDIT-EXP002A6B-001` TPEx `stat="error"` 與 FinMind `"unsuccessful"` 誤判、`AUDIT-EXP002A6B-002` 未驗 `stock_id` 與日期範圍／2026 回傳）；② 修復 `fetch_state.jsonl` 不完整尾行續寫破壞下一筆紀錄（`AUDIT-EXP002A6B-003`）與 `start` (`resume=False`) 未清舊狀態檔導致 `status()` 與 `provider_coverage.json` 矛盾（`AUDIT-EXP002A6B-004`）；③ 補齊 `validate()` 完整度檢核（`AUDIT-EXP002A6B-009`）——Session A 下載完成後須做一次**離線全量 1,954 檔內容掃描**（驗證 `stock_id`、日期 ≤ `2025-12-31`、全行 schema、且 `COMPLETE == 1954`）。 |
| **2** | **Coverage correctness** | **CONDITIONAL GO**（Stage B 單請求覆蓋表對 `NOT_FETCHED`/`FAILED`/`QUARANTINED` 不會誤判為無公司行動；但橋接至下游 `twquant.data.coverage` 前必須先修 2 項 P1） | 單請求層（`provider_coverage.json`）已正確區分 `NOT_FETCHED`、`FAILED`、`QUARANTINED`、`SUCCEEDED_EMPTY (is_empty_authoritative=True)` 與 `SUCCEEDED_NON_EMPTY`，未抓或失敗請求絕不會被標記為 `COMPLETE` 或 `is_empty_authoritative=True`。<br>**放行前必補（P1）**：① `AUDIT-EXP002A6B-009`：`validate()` 跳過 `NOT_FETCHED`/`FAILED`/`QUARANTINED` 仍回傳 `valid=True`，不得將 `validate()==True` 當作覆蓋率完整門檻；② `AUDIT-EXP002A6B-010`：交易所市場大表（`twse_twt49u`、`twse_twtauu`、`twse_twtb8u` 為 `ALL_TWSE`，`tpex_exdailyq` 為 `ALL_TPEX`）若直接以 `symbol=None` 映射至 `twquant.data.coverage.CoverageRecord`，會將 `ALL_TWSE` 錯誤覆蓋至 TPEx 股票（如 `6488`），必須強制依市場別展開或擴充 `market` 欄位；同時 `AUDIT-EXP002A6B-001` 須先修畢以杜絕錯誤回應偽裝成 `SUCCEEDED_EMPTY`。 |
| **3** | **Normalization readiness** | **NO-GO（尚未具備直接正規化與計算 TRI 能力；需先建置 Stage B 正規化層並解決 2 項 P1 ＋ 3 項結構性資料缺口）** | **核心發現**：目前程式碼庫僅完成「Stage B 原始 JSON.gz 下載」（Raw Acquisition），**尚未實作 Stage B 原始檔正規化管線**（無 `tpex_exdailyq` / `twse_twtb8u` parser，亦無跨 TWSE/TPEx/FinMind 合併器）。此外，實證已下載原始資料揭露四大金融資料阻斷點：<br>① **`AUDIT-EXP002A6B-011`（P1）**：`0050` 全部 `18/18` 筆 FinMind 股利皆缺 `AnnouncementDate`/`AnnouncementTime`（加上 `finmind_split` 與 `finmind_capred` 原生 `available_at=NaT`），現行 `deduplicate_corporate_actions()` 會因 `available_at is NaT` **100% 靜默丟棄**所有 `0050` 股利、所有分割與所有減資；<br>② **減資（131 筆 TWSE 聯集事件）與現金增資認股（Rights Issue，195 筆 TPEx ＋ 數百筆 TWSE）**：Stage B 原始檔僅提供參考價與原因，**缺乏正式減資換股率／每股退還現金**，無法直接進入 `adjustments.py` 計算（安全標為 `UNSUPPORTED_MISSING_TERMS` / `UNSUPPORTED_EVENT_TYPE`）；<br>③ **非整數面額變更與無面額／缺面額股票**：實證 `6548`（TPEx，`2022-09-05` `90.6 → 36.24`）為 **2.5 倍**非整數面額變更，現行 `infer_split_ratio_from_reference_prices` 僅支援整數倍；Stage A `security_master` 對 963 檔仍有 **`30` 檔缺 `par_value_twd`**（含 15 檔 TWSE 下市股、13 檔 TPEx 股、`0050`、`2887I`）與 **`14` 檔非 10 元面額股**（`par_value_provenance=CURRENT_SNAPSHOT`，非歷史 PIT）；<br>④ **TPEx 減資與面額變更無官方 TPEx 端點**：Stage B 清單僅抓 TWSE 的 `TWTAUU` 與 `TWTB8U`，331 檔 TPEx 股票的減資與面額變更（6 筆）完全單一依賴 FinMind。 |

---

## 二、Independent Manifest Audit（100% 獨立唯讀對帳結果）

直接唯讀解析 `data/exp002a_stage_b/manifest/stage_b_request_manifest.json`（並核對與 `outputs/exp002a_5_stage_b/stage_b_request_manifest.json` SHA-256 完全一致）、`outputs/exp002a_2_historical/historical_constituent_union.csv`、`monthly_universe_strict.parquet`、`monthly_universe_alternative.parquet` 與 `docs/audit/historical_termination_evidence.csv`：

| 稽核項目 | 期望值／契約 | 獨立唯讀實測值 | 判定 |
|---|---|---|---|
| **唯一標的總數** | `963` 唯一 symbol | `963` 筆（`len == len(set) == 963`） | **PASS** |
| **角色拆分** | `961` 成分股 ＋ `1` 基準 ＋ `1` 結算專用 | `UNIVERSE_CONSTITUENT=961`, `BENCHMARK=1 (0050)`, `SETTLEMENT_ONLY=1 (2887I)` | **PASS** |
| **歷史聯集正確性** | Strict ∪ Alternative 84 個月聯集 | `strict_syms (961) \| alt_syms (961) == csv_constituents (961) == manifest_constituents (961)`；24 檔下市／終止標的 `24/24` 全數涵蓋 | **PASS** |
| **唯一請求總數** | `1,954` 筆唯一 `request_id` 與 `dedup_key` | `1,954` 筆（`unique request_id = 1954`, `unique dedup_key = 1954`, `duplicates_dropped = 0`） | **PASS** |
| **資料集請求拆分** | 28 官方大表 ＋ 1,926 FinMind | `twse_twt49u=9`, `twse_twtauu=9`, `twse_twtb8u=1`, `tpex_exdailyq=9`, `finmind_split=1`, `finmind_dividend=963`, `finmind_capred=962` | **PASS** |
| **`0050` 前導零保留** | 字串 `"0050"`、`BENCHMARK`、排除選股排序 | `symbol="0050"`（無 `"50"`）、`included_in_research_ranking=False`、`finmind_dividend_0050` 參數 `data_id="0050"`（正確略過 ETF `finmind_capred`） | **PASS** |
| **`2887I` 結算專用隔離** | `SETTLEMENT_ONLY`、排除選股排序、`2025-07-24..2025-12-31` | `included_in_research_ranking=False`、`settlement_parent_symbols=["2888"]`、Stage A `110/110` 交易日（0 缺漏）、`finmind_dividend_2887I` 與 `finmind_capred_2887I` 皆嚴格限縮 `2025-07-24..2025-12-31` | **PASS** |
| **禁止重抓 Stage A** | 零 OHLC／日曆／估價端點 | 全 1,954 筆請求對 `MI_INDEX`/`dailyQuotes`/`FMTQIK`/`TaiwanStockPrice`/`tradingStock`/`STOCK_DAY`/`BWIBBU`/`TaiwanStockPER` 命中數 ＝ **`0`** | **PASS** |
| **2026 Holdout 隔離** | 所有起訖日期與參數 `<= 2025-12-31` | 全 1,954 筆 `start_date`/`end_date` 與 query params（含民國 115 年檢查）命中 2026 ＝ **`0`** | **PASS** |
| **Secret 零落盤** | Manifest / params 無 token／key | 零 forbidden secret param keys；Token 政策標明 `IN_MEMORY_HEADER_ONLY_NEVER_PERSISTED` | **PASS** |
| **Manifest 決定性重現** | 由 `load_stage_b_scope` + `build_stage_b_manifest` 100% 重建 | 獨立重跑比對 `scope_summary`、`request_summary`、全部 1,954 個 `request_id` 與 `dedup_key` 100% 一致 | **PASS** |
| **Provider Capabilities 宣告** | 請求能力須與實際資料源能力吻合 | **發現結構性缺口（P3 `AUDIT-EXP002A6B-012`）**：見 §四／§五——TWSE `TWT49U` 摘要表不含配股／增資明細、TPEx 缺官方減資與面額變更端點、`twse_twtauu` 與 `finmind_capred` 僅含參考價不含換股率／退還現金 | **CONCERN** |

> **註**：唯讀比對 Session A 截至稽核時點已完成之 `50 / 1,954` 筆下載（含全部 `28` 筆 TWSE/TPEx 官方大表、`finmind_split`、`0050`、`2887I` 等）：`50/50` SHA-256 100% 吻合，官方大表零跨年／零 2026 異常日期，FinMind 樣本 `0` 筆 `stock_id` 錯置、`0` 筆區間外日期。

---

## 三、Adversarial Acquisition Correctness（16 項對抗測試矩陣）

所有 16 項對抗向量皆已在 `tests/audit/exp002a/test_exp002a_6b_acquisition_audit.py` 實作離線自動化測試（`TestAdversarialAcquisitionCorrectness`）：

| # | 對抗測試向量 | 現行管線實際行為 | 狀態 | 對應 Issue |
|---|---|---|---|---|
| **1** | **HTTP 200 with error message** | 攔截 FinMind `status!=200`、TWSE 非 `OK` error stat、HTML 錯誤頁；**但放行** TPEx `{"stat":"error","tables":[]}` 及 FinMind `{"status":200,"msg":"request unsuccessful","data":[]}` 並誤標為 `SUCCEEDED_EMPTY`（`COMPLETE`） | **FAIL（部分破口）** | `AUDIT-EXP002A6B-001` (P1) |
| **2** | **HTTP 200 with empty response** | 0-byte、空白字元、空 JSON `{}` 均正確拋出 `InvalidEmptyResponseError` / `SchemaDriftError` 並標 `FAILED` | **PASS** | — |
| **3** | **Incorrect symbol response** | `validate_stage_b_payload(dataset, raw_bytes)` 未接收 `req.symbol`；請求 `2330` 卻回傳 `stock_id="9999"` 被靜默存檔並標為 `SUCCEEDED_NON_EMPTY` + `COMPLETE` | **FAIL** | `AUDIT-EXP002A6B-002` (P1) |
| **4** | **Incorrect date range** | 未驗證回傳資料列日期範圍，**回傳 2026-06-15 holdout 列被靜默接受存檔**；另 `validate_manifest_document` 未驗 `params` 內日期參數是否與外層 `start_date`/`end_date` 一致 | **FAIL** | `AUDIT-EXP002A6B-002` (P1), `AUDIT-EXP002A6B-006` (P2) |
| **5** | **Truncated JSON** | 正確拋出 `SchemaDriftError`（不寫入 cache，標 `FAILED`） | **PASS** | — |
| **6** | **Invalid gzip** | `_verify_cached_entry` 正確拋出 `CacheIntegrityError`；`validate()` 檢出、`resume` 隔離至 `quarantine/` 並重抓 | **PASS** | — |
| **7** | **Corrupted cache** | 合法 gzip 包裝損毀 JSON 正確檢出、隔離並重抓 | **PASS** | — |
| **8** | **SHA-256 mismatch** | 合法 gzip + 合法 JSON 但內容遭竄改（SHA-256 不符）正確檢出、隔離並重抓 | **PASS** | — |
| **9** | **Provider schema drift** | `data[0]` 缺欄、TPEx 舊版 `aaData`、TWSE 欄位不足可攔截；**但僅檢 `data[0]` 忽略 `data[1..N]`**，且 `twse_twtb8u` `min_cols=1`（實際 9 欄）過寬 | **PARTIAL** | `AUDIT-EXP002A6B-005` (P2) |
| **10** | **HTTP 429** | 數值型 `Retry-After` 與獨立 per-provider cooldown 正確生效；**但** ① HTTP-date 格式 `Retry-After` 未解析而退回固定預設間隔；② FinMind 若以 HTTP 200 回傳 JSON `status=402` 額度耗盡，**零重試即直接標 `FAILED`** | **PARTIAL** | `AUDIT-EXP002A6B-007` (P2) |
| **11** | **Interrupted download** | `KeyboardInterrupt` / `SIGTERM` 乾淨捕捉、flush 狀態與 coverage，再 `resume` 無縫復用已驗 cache | **PASS** | — |
| **12** | **Partial write** | 原始 `.json.gz` 與 JSON 檔採 `tmp + os.replace` 原子寫入安全；**但 `fetch_state.jsonl` 採直接 append**：若當機留下無 `\n` 截斷尾行，下次 `resume` append 會直接黏接在殘行後方，**導致新成功紀錄被吞噬遺失** | **FAIL** | `AUDIT-EXP002A6B-003` (P1) |
| **13** | **Restart and resume** | `resume=True` 正常；**但 `start` (`resume=False`) 不清空 `fetch_state.jsonl` 卻以空 dict 重建 `provider_coverage.json`**，若搭配 `--max-requests` 或中途停機，造成 `provider_coverage.json`（顯示 1 筆 COMPLETE）與 `status()`（重讀舊 JSONL 顯示全數完成）嚴重矛盾 | **FAIL** | `AUDIT-EXP002A6B-004` (P1) |
| **14** | **Duplicate requests** | `load_stage_b_scope` 與 `build_stage_b_manifest` 決定性去重，`validate_manifest_document` 正確攔截注入之重複 `request_id` 與 `dedup_key` | **PASS** | — |
| **15** | **Stale manifest** | `_load_or_build_manifest(rebuild=False)` 盲目重用舊 manifest，不驗證 `union_csv` 雜湊、`include_optional_settlement` 或先前窄化的 `providers_filter`（例如先前 `dry-run --providers twse` 會讓後續無過濾 `resume` 只跑 19 筆 TWSE） | **FAIL** | `AUDIT-EXP002A6B-008` (P2) |
| **16** | **Provider authentication failure** | HTTP `401` / `403` 立即標 `FAILED`（`attempts=1` 不浪費重試、`is_empty_authoritative=False`），且 Token 嚴格不洩漏至任何磁碟產物 | **PASS** | — |

---

## 四、Coverage Correctness（8 項覆蓋率防呆審查）

對應測試：`TestCoverageCorrectness`（`tests/audit/exp002a/test_exp002a_6b_acquisition_audit.py`）：

| # | 覆蓋率情境 | 驗證結果 | 細節說明 |
|---|---|---|---|
| **1** | **Never fetched** | **PASS** | `provider_coverage.json` 標為 `request_status=NOT_FETCHED`, `coverage_status=NOT_FETCHED`, `is_empty_authoritative=False`；`evaluate_symbol_coverage` 回傳 `NOT_FETCHED`（絕不默認為無公司行動）。 |
| **2** | **Partial fetch** | **PASS（附註 P1）** | `provider_coverage.json` 正確逐筆記錄 `COMPLETE` / `FAILED` / `NOT_FETCHED`；惟 `pipeline.validate()` 僅校驗已成功檔案而略過未抓／失敗項目，仍回傳 `valid=True`（`AUDIT-EXP002A6B-009`, P1）。 |
| **3** | **Failed requests** | **PASS** | 永遠記錄為 `FAILED` 且 `is_empty_authoritative=False`，絕不升級為 `COMPLETE`。 |
| **4** | **Valid empty response** | **PASS（附註 P1）** | `twquant.data.coverage.evaluate_symbol_coverage` 嚴格要求 `status==COMPLETE` 且 `is_empty_authoritative=True` 才認可空回應（非權威空回應降級為 `UNKNOWN`）；惟 Stage B 端 `AUDIT-EXP002A6B-001`（TPEx `stat="error"` / FinMind `"unsuccessful"`）必須修復以免錯誤回應偽造 `is_empty_authoritative=True`。 |
| **5** | **Missing historical intervals** | **PASS** | `evaluate_symbol_coverage` 與 `covers_interval` 精確檢出中間缺年（如缺 2021）並回傳 `PARTIAL` 與精確 `missing_intervals`。 |
| **6** | **Incorrect provider capability** | **FAIL（跨市場漏洞）** | 單一標的缺少能力（如僅有股利缺分割／減資）正確判 `PARTIAL`；**但** Stage B 之交易所大表（`twse_twt49u`, `twse_twtauu`, `twse_twtb8u`）為 `symbol=None, security_role="ALL_TWSE"`，而 `twquant.data.coverage.CoverageRecord` 無 `market` 維度——若直接橋接 `symbol=None`，`evaluate_symbol_coverage` 會**將 TWSE `TWTAUU` 誤判為覆蓋 TPEx 股票 `6488` 之 `CAPITAL_REDUCTION` = `COMPLETE`**（`AUDIT-EXP002A6B-010`, P1）。 |
| **7** | **Quarantined data** | **PASS（附註 P1）** | 被隔離損毀檔於 `provider_coverage.json` 映射為 `coverage_status=FAILED`（`request_status=QUARANTINED`, `is_empty_authoritative=False`），不會誤標為 `COMPLETE`；惟 `validate()` 仍略過 `QUARANTINED` 回傳 `valid=True`（`AUDIT-EXP002A6B-009`, P1）。 |
| **8** | **Incomplete settlement dependency** | **PASS** | `2888 -> 0.6720*2887 + 0.175*2887I` 之雙標的覆蓋檢查可獨立偵測 `2887` 完成但 `2887I` `FAILED`/`NOT_FETCHED`；Manifest 亦正確記錄 `2448->3714` 與 `2888->2887+2887I`（含 `2887I` Stage A `110/110` 零缺漏）。 |

---

## 五、Financial Data Readiness（四階就緒度矩陣）

明確區分各公司行動類別於現行 Stage B 原始資料下之四個狀態：
- **已下載（Downloaded）**：Stage B manifest 與原始 `.json.gz` 是否涵蓋該來源
- **可解析（Parseable）**：程式碼庫中是否存在可直接消費 Stage B 原始 `.json.gz` 的 parser
- **可驗證（Verifiable）**：是否具備跨來源交叉驗證與精確數值欄位（無需猜測／無歧義）
- **可用於正式計算（Calculable）**：是否能直接進入 `twquant.data.adjustments` 產出正式 PIT TRI／調整後價格

| 金融事件類別 | Stage B 原始來源（實測筆數） | 已下載 | 可解析 | 可驗證 | 可用於正式計算 | 實證關鍵缺口與阻斷原因 |
|---|---|---|---|---|---|---|
| **Cash dividend（現金股利）** | `finmind_dividend` (963 檔)、`twse_twt49u` (4,216 息 / 411 權息)、`tpex_exdailyq` (1,981 除息 / 264 除權息) | **是**（Session A 進行中；官方大表 28 檔已完成） | **部分**（`FinMindProvider._parse_dividends` 與 `TWSEProvider.fetch_ex_right_dividend` 存在；**無** Stage B 離線 gz loader 與 TPEx `exDailyQ` parser） | **部分**（金額可跨源核對；`twse_twt49u`「權息」欄僅給合併權值+息值不含拆分現金股利） | **否（受 P1 阻斷）** | **`AUDIT-EXP002A6B-011`（P1）**：實測 `0050` `18/18` 筆 FinMind 股利皆缺 `AnnouncementDate`/`AnnouncementTime` → `available_at=NaT` → 現行 `deduplicate_corporate_actions()` **100% 丟棄**；須明確定義官方除息表之 PIT `available_at` 規則。 |
| **Stock dividend（股票股利）** | `finmind_dividend`（TWD 元）、`tpex_exdailyq`（每仟股無償配股，298 筆）、`twse_twt49u`（僅合計權值） | **是** | **部分**（僅 FinMind；**無** TPEx `exDailyQ` parser，而 TPEx 原生直接給「每仟股配股」免除面額歧義！） | **部分**（TWSE `TWT49U` 無獨立配股率欄位；Stage A `security_master` 有 `30/963` 檔缺 `par_value_twd`、`14` 檔非 10 元面額且為 `CURRENT_SNAPSHOT`） | **部分（風險高）** | FinMind 以「元／面額」表示配股，需**歷史 PIT 面額**才能轉為 `share_ratio`；若直接套用現時快照面額，14 檔曾變更面額股會算錯倍數；30 檔缺面額（含 15 檔 TWSE 下市股）將落入 `UNSUPPORTED_MISSING_TERMS`。TPEx 應優先用 `tpex_exdailyq` 欄 14「每仟股無償配股」。 |
| **Stock split（正向分割）** | `finmind_split`（25 筆全市場，含 `0050` 4-for-1 與 `11` 筆聯集面額變更）、`twse_twtb8u`（8 筆 TWSE 面額變更） | **是**（已完成） | **部分**（`FinMindProvider._parse_splits` 可解析；**無** `twse_twtb8u` parser） | **部分**（`0050`、`2327`、`6415` 等整數倍可由參考價推得；**但 `6548` `2022-09-05` 2.5 倍無法由整數推論**） | **否（受 P1 阻斷）** | ① `FinMindProvider._parse_splits` 硬寫 `available_at=pd.NaT`，會被 `deduplicate_corporate_actions()` **100% 丟棄**（`AUDIT-EXP002A6B-011`）；② `6548`（TPEx，`90.6→36.24`）2.5 倍面額變更標為 `UNSUPPORTED_MISSING_TERMS`（需 MOPS 正式面額變更比率）；③ `0050` ETF 分割不在 `twse_twtb8u`，單一依賴 `finmind_split`。 |
| **Reverse split（反分割）** | `finmind_split`（全市場 5 筆反分割，均為槓反 ETF `00632R`/`00676R`/`00673R`/`00706L`/`00715L`，聯集內 0 筆） | **是**（已完成） | **是**（`FinMindProvider._parse_splits`） | **是**（整數反分割可由參考價驗證） | **否（受 P1 阻斷）** | 同正向分割：`_parse_splits` 輸出 `available_at=NaT` 會被 `deduplicate_corporate_actions()` 丟棄（雖本 963 檔聯集內無反分割事件，但管線契約上仍不具備計算就緒）。 |
| **Capital reduction（減資）** | `twse_twtauu`（全市場 242 筆、聯集 131 筆：彌補虧損 43 ＋ 退還股款 88）、`finmind_capred`（962 檔） | **部分**（`twse_twtauu` 完成；`finmind_capred` 進行中；**無 TPEx 官方減資端點**） | **部分**（皆輸出 `UNSUPPORTED_MISSING_TERMS` + `NaN` 參數） | **否**（`TWTAUU` 與 `finmind_capred` 皆**只給停牌前收盤價、恢復買賣參考價與減資原因**，不給「換股率」與「每股退還現金」） | **否** | 對於「退還股款」（88 筆）同時變動股數與退還現金，單憑一組 `(P_before, P_after)` 兩未知數一方程式**數學上不可唯一反解**；現行正確標為 `UNSUPPORTED_MISSING_TERMS`（於 TRI 切分新 segment）。另 331 檔 TPEx 股票無官方 TPEx 減資表交叉比對（`AUDIT-EXP002A6B-012`）。 |
| **Rights issue（現金增資認股）** | `tpex_exdailyq`（聯集 195 筆，含完整認購價與仟股認購率）、`finmind_dividend`（含 `CashIncreaseSubscriptionRate` 與 `CashIncreaseSubscriptionpRrice`）、`twse_twt49u`（僅註記「權」/「權息」無認購價） | **是**（官方大表完成；FinMind 進行中） | **部分**（FinMind 標為 `UNSUPPORTED_EVENT_TYPE`；無 TPEx parser） | **部分**（TPEx 與 FinMind 有認購率／認購價；TWSE `TWT49U` 摘要表無認購價） | **否** | `twquant.data.corporate_actions.SUPPORTED_ADJUSTMENT_EVENT_TYPES` 明定不支援 `RIGHTS_ISSUE` 連續調整（標 `UNSUPPORTED_EVENT_TYPE` 並由分段 TRI 安全切段），符合設計契約；惟若未來要升級計算理論除權值，需補 TWSE 細項端點。 |
| **Par value changes（面額變更）** | `twse_twtb8u`（8 筆 TWSE）、`finmind_split`（聯集 12 筆：6 TWSE ＋ 6 TPEx） | **是**（已完成） | **否**（無 `twse_twtb8u` parser；無歷史 PIT `par_value_twd` 時間軸建置器） | **部分**（6 筆 TWSE 可跨源核對；6 筆 TPEx 單一依賴 FinMind；`6548` 2.5 倍無正式比率欄位） | **否** | ① 6 筆 TPEx 面額變更（`6548`×2, `5536`, `6763`, `8932`, `5314`）缺乏官方 TPEx 變更面額端點對帳；② 必須將面額變更時間軸回寫至 PIT `security_master`，否則歷史股票股利換算比率將產生系統性錯誤。 |
| **Merger settlement dependencies（合併結算依賴）** | Stage A `daily_prices`（`2887I` 110/110、全部 24 檔下市股）、Stage B `finmind_dividend/capred`（含 `2887I`）、`docs/audit/terminal_event_revisions.csv`（49 列版本化證據） | **是**（`2887I` Stage B 兩檔已證實為權威空；Stage A 完整） | **部分**（審計 CSV 結構化完整，但尚無生產結算模組消費） | **是**（24 檔終止事件＋49 列修訂已由 EXP002A.4B 雙重驗證；可選依賴 `2883B`/`3716`/`3717` 明確區隔） | **否（待 EXP002A.7 落地）** | Stage B 原始資料端已完全就緒支援 `2448->3714` 與 `2888->2887+2887I`；但生產端尚未落地 Open-to-Open 終端結算器與 `identity_continuity_verified` 審核表。 |
| **Historical event revisions（歷史事件修訂）** | 終端事件：`docs/audit/terminal_event_revisions.csv`（49 列）；一般公司行動：TWSE/TPEx/FinMind 皆為「現行最新快照」 | **終端事件：是；一般 CA：否** | **終端事件：CSV 就緒；一般 CA：無修訂軌跡** | **終端事件：是；一般 CA：否** | **僅終端事件具備版本化歷史** | **已知外部資料源限制（`AUDIT-EXP002A6B-012`, P3）**：FinMind、TWSE `TWT49U`/`TWTAUU`/`TWTB8U` 與 TPEx `exDailyQ` 均僅回傳最新定案版本，**不提供一般股利／除權息公告後的歷次修訂歷史**（如董事會初擬 → 股東會改定 → 除息前微調），且 TWSE `TWT49U` 亦無 `AnnouncementDate`。 |

---

## 六、針對正在執行中之 Session A 的具體建議（不干擾執行）

1. **無需中斷 Session A**：目前 manifest（`963` 檔、`1,954` 筆請求）本身 100% 正確無誤、零 2026 請求、零 Stage A 重抓、零 Token 洩漏，可讓 Session A 安全跑完既有下載。
2. **切勿在 Session A 跑完前執行 `start` (`resume=False`)**：因 `AUDIT-EXP002A6B-004`，請僅使用 `resume` 或唯讀 `status`。
3. **Session A 結束後（進入 Stage B Normalization 前）之強制收尾檢核**：
   - 切勿僅憑 `stage_b_cli validate` 回傳 `valid=True` 就宣告完成（因 `AUDIT-EXP002A6B-009` 會跳過 `FAILED`/`NOT_FETCHED`/`QUARANTINED`）。
   - 必須先核對 `status()["by_status"]` 滿足 `SUCCEEDED_NON_EMPTY + SUCCEEDED_EMPTY == 1954` 且 `NOT_FETCHED == FAILED == QUARANTINED == 0`。
   - 另須執行一次**離線全量 1,954 檔內容掃描**（針對 `AUDIT-EXP002A6B-001`、`002`、`005`）：驗證所有 FinMind 檔案每列 `stock_id == req.symbol`、每列日期 `<= 2025-12-31`、全列 schema 完整、TPEx `stat == "ok"`、FinMind `msg.lower() == "success"`。

---

## 七、獨立稽核測試實測執行結果

- 指令：`./venv/bin/uv run pytest tests/audit/exp002a/test_exp002a_6b_acquisition_audit.py -v`
- 結果：**`26 passed in 3.38s`**（`0 failed`, `0 skipped`）
- 唯讀保護核對：全程未寫入或修改 `data/exp002a_stage_b/`、`outputs/exp002a_5_stage_b/`、`src/` 或 `experiments/` 內任何檔案。
