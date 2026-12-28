# EXP002A.6C — Stage B 實測全量資料獨立稽核問題清單（P0 / P1 / P2 / P3）

- **稽核日期**：2026-12-28（Asia/Taipei）
- **主報告**：[EXP002A_6C_REAL_DATA_AUDIT.md](EXP002A_6C_REAL_DATA_AUDIT.md)
- **前序問題清單（保留不覆蓋）**：[EXP002A_6B_ACQUISITION_ISSUES.md](EXP002A_6B_ACQUISITION_ISSUES.md)
- **佐證 CSV**：
  - [independent_provider_coverage.csv](independent_provider_coverage.csv)（`1,954` 列）
  - [empty_response_reconciliation.csv](empty_response_reconciliation.csv)（`838` 列）
  - [cross_provider_event_mismatches.csv](cross_provider_event_mismatches.csv)（`50` 列）
- **嚴重度統計**：**`P0 = 0`**、**`P1 = 5`**、**`P2 = 3`**、**`P3 = 2`**（合計 **`10`** 項新實測問題；另持續追蹤 `EXP002A.6B` 之 `AUDIT-EXP002A6B-011` `0050` 公告時間戳缺口）

| 編號 | 嚴重度 | 分類 | 影響標的／範圍 | 核心摘要 |
|---|---|---|---|---|
| `AUDIT-EXP002A6C-001` | **P1** | Economic Coverage / Normalization | `6283`, `2030`, `6488`, `6561`, `8431`（5 筆） | FinMind **1 筆假空回應**（`6283`）、**3 筆非空檔漏官方除權息**（含 `6488`/`6561` `2025-12-31` 因基準日跨入 2026-01 遭 `end_date=2025-12-31` 截斷）與 **1 筆除息日錯 7 天**（`8431`） |
| `AUDIT-EXP002A6C-002` | **P1** | Financial Correctness / Normalization | `2888`, `3036`, `3702`, `3594`, `3680`（5 筆） | FinMind 4 筆現金股利因同日現增被覆寫為 `0.0`（含重點標的 **`2888` `2020-08-05` NT$0.388124**），另 `3680` (`2021-03-11`) 保留舊版未調整 NT$1.50（官方終版 NT$1.361480） |
| `AUDIT-EXP002A6C-003` | **P1** | Financial Correctness / Look-Ahead | `3086`, `5904`, `5536`, `6763`, `8932`（14 筆 TPEx 配股） | Stage A `security_master` `CURRENT_SNAPSHOT` `par_value_twd` 混入**未來／2026 面額變更**（`3086`, `5904` 變 1.0）且 FinMind 股票股利單位未統一，直接換算將造成 **2x～10x 錯誤配股率**與 2026 Look-Ahead 洩漏 |
| `AUDIT-EXP002A6C-004` | **P1** | Financial Correctness / Normalization | `2887`(×2), `2888`(×2), `2881`, `2882`, `2891`(×2) 等 15 筆 | FinMind 將金控「特別股現金增資」映射到普通股 `stock_id`（如 `2887` 認購價 NT$50、`2888` NT$45），未以官方 `TWT49U` 過濾會誤把普通股 TRI 切斷為 `UNSUPPORTED_EVENT_TYPE` |
| `AUDIT-EXP002A6C-005` | **P1** | C1 Expansion / Pipeline Reuse | `experiments/exp003b_2_foundation/c1_incremental_manifest.json` | C1 增量 Manifest 缺少 `StageBRequestSpec.from_dict()` 必備 5 欄位且 `request_id` 命名格式不一致，無法直接餵入現行 `StageBAcquisitionPipeline` |
| `AUDIT-EXP002A6C-006` | **P2** | Economic Coverage | `295` 檔 TPEx 空減資 ＋ `36` 檔 TPEx 非空減資 ＋ `6` 筆 TPEx 面額變更 | TPEx 缺乏官方減資／面額變更批次端點，共 331 檔 TPEx 標的減資與面額變更完全單一依賴 FinMind，不可與 TWSE 雙源驗證混同 |
| `AUDIT-EXP002A6C-007` | **P2** | Normalization | `2323`, `3356`, `6197`, `8150`（4 筆 TWSE） | 除息併案現金減資事件依 TWSE 官方備註**刻意不列入 `TWT49U`**，僅出現於 FinMind 與 `TWTAUU`；正規化層不可因 `TWT49U` 缺列而誤刪 |
| `AUDIT-EXP002A6C-008` | **P2** | C1 Expansion / Terminal Audit | `experiments/exp003b_2_foundation/c1_terminal_dependency_inventory.csv` | C1 增量 34 檔下市股中尚有 24 檔非跨月標記 `UNVERIFIED_NON_CROSSING_NEEDS_OFFICIAL_AUDIT` 及 7 檔跨月標記 `SECONDARY_SOURCE_NEEDS_OFFICIAL_FILING` |
| `AUDIT-EXP002A6C-009` | **P3** | Data Hygiene / Normalization | `186` 筆 pre-IPO 興櫃事件 ＋ `2887` 3 筆全零空表列 | FinMind `TaiwanStockDividend` 含上市前興櫃期間除權息（186 筆）與零金額空列（如 `2887` 2017–2019 3 筆），須於正規化層明確過濾 |
| `AUDIT-EXP002A6C-010` | **P3** | Boundary Reporting | `12` 筆 `2025-12` 除息之 `CashDividendPaymentDate` 落於 `2026-01` | 合法 2025 除息股利之 2026-01 發放日（非 2026 Holdout 汙染），但稽核腳本與下游 PIT 規則應顯性區分 `ex_date <= 2025-12-31` 與 `payment_date` |

---

## 一、P1 問題詳述（5 項）

### `AUDIT-EXP002A6C-001` [P1] — FinMind 存在 1 筆假空回應、3 筆漏失官方除權息（含年底跨界截斷）與 1 筆除息日錯 7 天

- **實證證據**（來源：`cross_provider_event_mismatches.csv` & `empty_response_reconciliation.csv`）：
  1. **假空回應（`6283` 淳安，TWSE）**：`finmind_dividend_6283.json.gz` 回傳 `status=200, msg="success", data=[]`（重試第 2 次取得），但官方 `twse_twt49u_2017.json.gz` 明確記載 `106年06月29日`（`2017-06-29`）除權息（`before=60.50, after=57.14, 權值+息值=3.357143, 權息`）。
  2. **歷史漏列（`2030` 彰源，TWSE）**：官方 `twse_twt49u_2017.json.gz` 明確記載 `2017-07-26` 現金除息 `NT$0.30`（`before=13.55, after=13.25`），`finmind_dividend_2030.json.gz` 完全缺失 2017 年紀錄。
  3. **年底查詢邊界截斷（`6488` 環球晶、`6561` 是方，TPEx）**：官方 `tpex_exdailyq_2025.json.gz` 記載兩檔均於 **`2025-12-31`** 現金除息（`6488` `NT$2.00`、`6561` `NT$6.60`）。因 FinMind `TaiwanStockDividend` 的 `date` 欄位是除息基準日（通常為除息日後 5–8 天，落於 `2026-01`），故 `end_date=2025-12-31` 的 API 查詢將兩筆真實 2025 封關日除息**靜默截斷**！
  4. **除息日延期未同步（`8431` 匯鑽科，TPEx）**：FinMind 記載 `CashExDividendTradingDate="2024-06-20"`（NT$0.30），但官方 `tpex_exdailyq_2024.json.gz` 實際除息交易日為 **`2024-06-27`**（`before=56.10, after=55.80`，相差 7 天）。
- **財務影響**：若正規化以 FinMind 為主或單源輸入，將直接漏計 `6488`（重點標的）、`6561`、`6283`、`2030` 之除權息，並將 `8431` 除息調整套用到錯誤交易日。
- **修復／正規化對策（EXP002A.7）**：
  - **必須以官方 `twse_twt49u` ＋ `tpex_exdailyq` 作為除權息事件存在性與除息日的主骨幹**（`source_priority: twse/tpex > finmind`），凡官方表存在但 FinMind 缺失或除息日不符者，強制以官方表為準補齊或修正（並保留跨源稽核日誌）。

---

### `AUDIT-EXP002A6C-002` [P1] — FinMind 4 筆現金股利被同日現增覆寫為 `0.0`（含 `2888`）＋ 1 筆保留未調整舊版股利（`3680`）

- **實證證據**：
  1. **`2888`（新光金，TWSE，`2020-08-05`）**：官方 `twse_twt49u_2020.json.gz` 明確記載 `kind='息'`, `before=8.49`, `after=8.10`, 息值 `0.388124`；但 FinMind 同日僅存 1 筆特別股現增（`CashEarningsDistribution=0.0, TotalNumberOfCashCapitalIncrease=222000000, sub_price=45.0`），普通股現金股利 `0.388124`（殖利率 `4.57%`）完全蒸發！
  2. **`3036`（文曄，TWSE，`2020-08-24`）**：TWSE `TWT49U` 現金除息 `2.088556`（`41.65 -> 39.56`），FinMind 同日僅存現增且現金股利 `0.0`。
  3. **`3702`（大聯大，TWSE，`2019-08-20`）**：TWSE `TWT49U` 現金除息 `2.70`（`40.20 -> 37.50`），FinMind 同日僅存現增且現金股利 `0.0`。
  4. **`3594`（磐儀，TPEx，`2017-09-06`）**：TPEx `exDailyQ` 除權息含現金股利 `0.20135852` ＋ 增資，FinMind 現金股利為 `0.0`。
  5. **`3680`（家登，TPEx，`2021-03-11`）**：官方 `tpex_exdailyq_2021.json.gz` 最終現金股利為 **`1.36147979`**（`before=313.00, after=311.64`），FinMind 仍停留於除息前未因可轉債／股數變動調整之舊版 **`1.50`**（高估 `+10.17%`）。
- **修復／正規化對策（EXP002A.7）**：
  - 純除息（TWSE `kind=='息'`）與全體 TPEx 現金股利金額，**強制以官方 `twse_twt49u` 欄 5 / `tpex_exdailyq` 欄 13 為主值覆核**，絕不讓 FinMind `0.0` 或未修訂舊值覆蓋官方除息金額。

---

### `AUDIT-EXP002A6C-003` [P1] — 14 筆 TPEx 股票股利存在面額換算與 2026 Look-Ahead 洩漏地雷（`3086`, `5904`, `5536`, `6763`, `8932`）

- **實證證據**：
  - 獨立比對官方 `tpex_exdailyq` 欄 14（`每仟股無償配股`，單位為「股／每千股」，完全不依賴面額）與 FinMind `StockEarningsDistribution` ÷ Stage A `security_master.par_value_twd`（`CURRENT_SNAPSHOT`），發現 **`14` 筆嚴重倍數錯誤（2x～10x）**：
    - **`3086`（華義*）**（2022–2025 共 4 筆）與 **`5904`（寶雅*）**（2017–2025 共 6 筆）：兩檔於 2017–2025 期間均未變更面額（`finmind_split` 0 筆、Stage A 價格無 1:10 跳空，當時面額為 10 元），但 Stage A 抓到的最新 `security_master` 已帶入 **2026 年變更後之面額 `1.0` 元**（`CURRENT_SNAPSHOT`）！若直接用 `security_master.par_value_twd=1.0` 換算 FinMind 股票股利，會把 `3086` 2022 年每千股配 150 股（1.15x）算成 **配 1,500 股（2.50x）**——既算出 10 倍錯價，更引入 **2026 Look-Ahead Bias**！
    - **`5536`（聖暉*）** `2018-06-27` 與 **`6763`（綠界科技*）** `2022-07-21`：發生於面額變更日（`2022-09-19` / `2024-09-09`）**之前**，套用變更後現時面額（5.0 / 1.0）會算錯 2 倍／10 倍。
    - **`8932`（智通*）** `2024-10-28` 與 `2025-09-08`：發生於 `2024-09-09` 面額變更為 2.5 元**之後**，官方 TPEx 每千股配 `13.05` / `84.14` 股，但 FinMind 欄位 `0.06525` / `0.420706` 竟以面額 5.0 折算（除以 2.5 得 26.1 / 168.28，錯 2 倍）！
- **修復／正規化對策（EXP002A.7）**：
  - **TPEx 股票股利一律以官方 `tpex_exdailyq` 欄 14「每仟股無償配股」為唯一權威**（`share_ratio = 1 + col14 / 1000`），徹底免除面額歧義；
  - **TWSE 股票股利嚴禁使用未驗證之 `CURRENT_SNAPSHOT` `par_value_twd`**：必須先以 `twse_twtb8u` + `finmind_split` 建立歷史 PIT 面額區間，並比對 `TWT49U` 之 `before_price / after_price` 驗算股票股利比率，任何無法通過價格參考驗算者一律標記 `UNSUPPORTED_MISSING_TERMS`（絕不可靜默乘錯倍數）。

---

### `AUDIT-EXP002A6C-004` [P1] — FinMind 將 15 筆特別股現金增資混入普通股 `stock_id`（含重點標的 `2887`, `2888`）

- **實證證據**：
  - 在 `2887`（`2018-10-09` 認購價 NT$50、`2022-06-28`）、`2888`（`2019-09-09`、`2020-08-05` 認購價 NT$45）、`2881`、`2882`、`2891` 等 15 筆紀錄中，官方 `twse_twt49u` 均無普通股除權紀錄（因係發行特別股現金增資，如台新戊特二、新光甲特，非普通股除權交易），但 FinMind 將其記錄在普通股 `stock_id` 下。
- **財務影響**：若正規化無條件信任 FinMind 的 `TotalNumberOfCashCapitalIncrease > 0` 而產生普通股 `RIGHTS_ISSUE` 事件，將導致 `2887`、`2888`、`2881`、`2882`、`2891` 等大型權值金融股在完全沒有普通股除權的日期被誤判 `UNSUPPORTED_EVENT_TYPE` 並強行切斷 TRI 連續段。
- **修復／正規化對策（EXP002A.7）**：
  - 普通股 `RIGHTS_ISSUE` 僅於**官方 `twse_twt49u`（`kind in {'權', '權息'}` 且「除權息參考價 ≠ 減除股利參考價」）或 `tpex_exdailyq`（欄 15 `現金增資股數 > 0`）確認存在普通股除權**時才生效；單獨出現於 FinMind 之特別股認購紀錄須標記為非普通股除權並排除於普通股 TRI 切段之外。

---

### `AUDIT-EXP002A6C-005` [P1] — `c1_incremental_manifest.json` 與 `StageBAcquisitionPipeline` Schema 不相容，無法直接啟動下載

- **位置**：`experiments/exp003b_2_foundation/c1_incremental_manifest.json` vs `experiments/exp002a_universe/stage_b_acquisition.py:358-374, 1614`
- **實證證據**：
  - `StageBRequestSpec.from_dict()` 強制要求欄位：`dedup_key`, `endpoint_url`, `params`, `schema_version`, `estimated_raw_bytes`（以及外層 `securities` 鍵）。
  - `c1_incremental_manifest.json` 的 1,654 筆請求僅含 8 個欄位（`capabilities`, `dataset`, `end_date`, `provider`, `request_id`, `security_role`, `start_date`, `symbol`），缺少上述 5 個必備欄位，且 `request_id` 採用 `finmind_dividend_1103_2017_2025`（與既有 Stage B 的 `finmind_dividend_1103` 命名慣例不同）。
- **修復建議（啟動 C1 下載前必做）**：
  - 建置正規化轉接器，使用 `stage_b_acquisition._make_request_spec()` 統一產生符合 `stage_b_req_v1` 契約之 1,654 筆請求（沿用一致 `request_id` 命名並補齊 `dedup_key`, `endpoint_url`, `params`），且於啟動前先套用 `EXP002A.6B` 之 P1 修復（`001`、`002`、`003`、`004`、`009`）。

---

## 二、P2 問題詳述（3 項）

### `AUDIT-EXP002A6C-006` [P2] — 331 檔 TPEx 標的（295 空 ＋ 36 非空減資 ＋ 6 筆面額變更）缺乏官方 TPEx 批次端點交叉佐證

- **實證證據**：TWSE 側 `104` 檔非空減資（131 筆）與 `527` 檔空減資已與 `twse_twtauu` 完成 100% 雙源核對，6 筆 TWSE 面額變更亦與 `twse_twtb8u` 完成 100% 雙源核對；但 TPEx 側 `295` 檔空減資、`36` 檔非空減資（41 筆）與 `6` 筆 TPEx 面額變更（含 `6548` 2.5 倍非整數）全數單一依賴 FinMind。
- **處置建議**：於覆蓋表（見 `independent_provider_coverage.csv`）明確區分雙源核實與單一來源狀態，並評估於下一階段補齊 TPEx 官方減資／面額變更端點。

### `AUDIT-EXP002A6C-007` [P2] — 4 筆「除息併案現金減資」事件依 TWSE 規則刻意不在 `TWT49U` 中

- **實證證據**：`2323`（`2022-10-14`）、`3356`（`2024-10-31`）、`6197`（`2017-09-19`）、`8150`（`2018-10-18`）均於同年同月辦理退還股款減資（列於 `twse_twtauu`），TWSE `TWT49U` 官方備註明載「本表不含除息併案辦理退還股款減資或分割減資之資料」，但 FinMind 完整保留其現金股利紀錄。
- **處置建議**：正規化層在以 `TWT49U` 為主表對帳時，必須對「同月存在 `TWTAUU` 退還股款減資」之標的放行 FinMind 現金股利並與減資切段規則協同處理，避免誤刪。

### `AUDIT-EXP002A6C-008` [P2] — C1 終端下市清單中 31 檔增量下市股尚未完成官方公告終審

- **位置**：`experiments/exp003b_2_foundation/c1_terminal_dependency_inventory.csv`
- **實證證據**：34 檔 C1 增量下市股中，僅 3 檔完成 TPEx 公告驗證（`3089`, `4944`, `5383`）；其餘 `7` 檔跨月下市股標記 `SECONDARY_SOURCE_NEEDS_OFFICIAL_FILING`（`1262, 1704, 1902, 3698, 4141, 4152, 5305`），`24` 檔非跨月下市股標記 `UNVERIFIED_NON_CROSSING_NEEDS_OFFICIAL_AUDIT`。
- **處置建議**：雖不阻斷 C1 原始公司行動下載，但進入 C1 正式回測／終端結算前須補齊官方 MOPS／交易所公告核實與版本化修訂紀錄。

---

## 三、P3 問題詳述（2 項）

### `AUDIT-EXP002A6C-009` [P3] — FinMind 含 186 筆興櫃（Pre-IPO）除權息與零金額空列

- **實證證據**：`186` 筆 FinMind 除權息發生於各標的 Stage A 上市／上櫃首日之前（屬興櫃 Emerging Market）；另如 `2887` 2017–2019 含 3 筆全數為 `0.0` 之無效空列。正規化層應依 `listing_date` / `research_eligible` 過濾並忽略全零列。

### `AUDIT-EXP002A6C-010` [P3] — 12 筆 2025-12 除息股利之合法發放日（`CashDividendPaymentDate`）落於 2026-01

- **實證證據**：`2330, 2474, 2753, 3680, 4912, 5306, 6121, 6438, 6548, 8070, 8299, 8467` 共 12 檔於 `2025-12-17..2025-12-31` 除息，其發放日為 `2026-01-08..2026-01-22`。所有主事件日與除息日均 `<= 2025-12-31`（非 2026 Holdout 汙染），惟自動化 Holdout 掃描器須區分 `ex_date` 與 `payment_date` 以免誤報。

---

## 四、持續追蹤前序 P1（來自 `EXP002A.6B` 之全量實證確認）

- **`AUDIT-EXP002A6B-011`（P1，全量實證確認）**：經掃描全部 `7,671` 筆 FinMind 股利列，**`0050`（18/18 筆）是全 963 檔唯一缺少 `AnnouncementDate`/`AnnouncementTime` 之標的**（另 `finmind_split` 25 筆與 `finmind_capred` 172 筆皆 `available_at=NaT`）。EXP002A.7 正規化層必須實作保守且具明確 provenance 之官方除權息 PIT `available_at` 規則，否則基準 `0050` 全部配息與 1:4 分割將遭 `deduplicate_corporate_actions()` 100% 丟棄。
