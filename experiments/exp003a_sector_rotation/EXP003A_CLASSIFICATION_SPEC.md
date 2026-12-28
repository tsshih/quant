# EXP003A — Historical Industry & Theme Classification Specification

- **文件狀態**：研究準備規範（Research Preparation Spec — **零修改生產程式碼**）
- **隔離目錄**：`experiments/exp003a_sector_rotation/`
- **配套資料診斷**：[industry_classification_coverage.csv](industry_classification_coverage.csv)、[preparation_diagnostics.json](preparation_diagnostics.json)
- **對齊既有契約**：[SPEC.md](../../SPEC.md) §6 時間契約、[EXP002A_4_RESOLUTION.md](../../docs/audit/EXP002A_4_RESOLUTION.md)（UTC 奈秒 PIT 守衛與同名長停牌橋接）、[EXP002A_4B_TERMINAL_SPEC.md](../../docs/audit/EXP002A_4B_TERMINAL_SPEC.md)（`TERMINAL-002` 版本化修訂與不可回填原則）

> **核心禁令（Hard Prohibitions）**：
> 1. **禁止**將目前最新之 TWSE／TPEx／FinMind 產業分類快照直接回填至全體歷史日期（2017–2025）並宣稱 PIT 正確。
> 2. **禁止**使用 2026 年才公告或建立之產業調整、新設類別或市場主題回填歷史區間（2017–2025）。
> 3. **禁止**將事後才爆紅或具倖存者偏差之概念股名單（如 2023–2026 熱門題材）倒推套用於早期年度。

---

## 1. 現有本地分類非 PIT 污染實證（Empirical Audit Evidence）

在設計新分類契約前，已透過 [analyze_preparation.py](analyze_preparation.py) 離線稽核 `data/exp002a_historical/processed/security_master.parquet` 與 `outputs/exp002a_2_historical/monthly_universe_strict.parquet`（嚴格遮蔽 `listing_date >= 2026-01-01` 之 `118` 列與 `delisting_date >= 2026-01-01` 之 `6` 列），證實**現有本地分類僅屬 `UNVERIFIED_SNAPSHOT_DIAGNOSTIC_ONLY`，不可直接用於正式族群回測**：

| 污染類型 | 實測數據（2017–2025，零 2026） | 具體成因與影響 |
|---|---|---|
| **2023-07-03 新產業回填至事前期間** | `B_ELIGIBLE_ORDINARY`：**`5,893` 筆 stock-months**<br>`A_TOP200_STRICT`：**`372` 筆 stock-months** | 觀光餐旅（`1,934` / `77`）、居家生活（`1,272` / `30`）、運動休閒（`1,080` / `186`）、綠能環保（`929` / `29`）、數位雲端（`678` / `50`）於 `selection_date < 2023-07-03` 已出現在歷史月表，屬典型未來重分類回填 |
| **轉板股 `UNKNOWN` 產業缺口** | Stage A 共 **`19` 檔** 同時出現於 TWSE 與 TPEx<br>`A_TOP200_STRICT`：**`124` 筆 stock-months / `11` 檔**<br>`C1_BROAD_LIQ_10M`：**`420` 筆**<br>`B_ELIGIBLE_ORDINARY`：**`551` 筆 / `16` 檔** | 如 `6446` 藥華藥、`6472` 保瑞、`1795` 美時、`3563` 牧德、`6438` 迅得等轉板後，舊 `security_master` 之歷史紀錄遺失產業別而被歸類 `UNKNOWN` |
| **下市普通股產業缺漏與舊代碼** | Pre-2026 下市普通股 **`295` 檔**：<br>- TWSE `suspendListing`：`233` 檔（其中 **`107` 檔 `UNKNOWN`**）<br>- TPEx 缺 `security_master`：**`30` 檔**<br>- TPEx 提早終止交易（`<2025-11-01`）：`31` 檔 | 缺官方歷史分類歸檔導致大量已下市股無法歸入對應 L1 族群，若直接丟棄將產生嚴重存活者偏差 |
| **舊制前 2007 產業標籤混用** | `電子工業`：**`37` 檔**（全數 pre-2026 下市）<br>`化學生技醫療`：**`1` 檔**（pre-2026 下市） | 來自 `finmind_info_enrichment` / 舊標籤，未對齊 2007 後細分電子 8 類與生技醫療類 |
| **公司更名頻繁（`symbol` ≠ 穩定名稱）** | Stage A 2017–2025 普通股共 **`64` 檔** 發生更名 | 例：`2718` 晶悅→全心投控、`3073` 普格→凱柏實業→天方能源、`3089` 遠昇→元炬→億杰、`3191` 和進→雲科→雲嘉南、`3219` 倚強→倚強股份→倚強科。若以公司名稱而非 `issuer_id` 關聯將導致歷史斷鏈 |

---

## 2. 三層分類架構（Three-Layer Taxonomy）

本規範將族群分類解耦為三個語意與 PIT 要求截然不同的層級：

| 層級 (`group_type`) | 名稱 | 歸屬基數（Cardinality） | 類別規模與演變 | 主要用途與限制 |
|---|---|---|---|---|
| **`L1_OFFICIAL_INDUSTRY`** | 官方產業分類 | 單一發行人在同一時點**最多 1 個** `is_primary=True` 歸屬（1:1 per date）；跨時間為 1:N 版本軌跡 | TWSE：`2007-07-02..2023-07-02` 為 **29 類**，`2023-07-03` 起擴增為 **33 類**（新增「綠能環保、數位雲端、運動休閒、居家生活」，「觀光事業」更名「觀光餐旅」）；TPEx 同步整併「電子商務→數位雲端」、「貿易百貨→居家生活」 | 正式族群輪動第一階段（EXP003B）唯一候選主層；跨 2023-07-03 結構斷點必須透過版本化映射處理，**不可將 33 類倒推至 2023 前** |
| **`L2_SUB_INDUSTRY`** | 細分次產業 | **1:N**（一間公司可依部門營收比重同屬多個次產業，如 IC 設計 + 車用感測） | 約 80–150 類（如晶圓代工、IC 設計、封測、載板、CCL、散熱、被動元件、伺服器組裝、CDMO 等） | 捕捉官方「半導體／電子零組件」大類內之細分輪動；**目前本地無 PIT 資料（`NO-GO`）**，需商業授權或財報附註解析 |
| **`L3_MARKET_THEME`** | 市場主題／概念股 | **1:N**（高度重疊，且具動態誕生／退燒生命週期） | 不固定；須嚴格記錄主題建立日 `theme_created_at`（如「低軌衛星」「AI 伺服器」僅能自該主題實際進入市場共識且有可驗證公告日後生效） | 研究資金敘事與題材擴散；**目前本地無 PIT 資料且後視偏差極高（`NO-GO`）**，僅建議自今日起前瞻每日存檔 |

> **命名空間隔離**：所有 `group_id` 必須攜帶層級前綴與命名空間，例如 `L1_TWSE_24`（半導體業）、`L1_TWSE_35`（綠能環保）、`L2_IC_DESIGN`、`L3_AI_SERVER`；避免同名類別（如「貿易百貨」在 TWSE 與 TPEx 2023-07-03 後的差異）產生靜默合併。跨市場統一 L1 族群時，透過顯式 `taxonomy_version`（如 `TW_L1_V2007`、`TW_L1_V2023`）進行對照與斷點標記。

---

## 3. 強制資料表契約（Mandatory Schema Contract）

正式分類歷史表（建議路徑：`data/processed/industry_classification/membership_revisions.parquet`）採用**不可變附加式版本表（append-only bi-temporal table）**，與 [EXP002A_4B_TERMINAL_SPEC.md](../../docs/audit/EXP002A_4B_TERMINAL_SPEC.md) 的 `TERMINAL-002` 完全一致。

### 3.1 必要欄位定義（12 個核心欄位 + 建議擴充欄位）

| 欄位名稱 | Arrow / Parquet 型別 | Nullable | 主鍵 | 契約定義與驗證規則 |
|---|---|---|---|---|
| **`symbol`** | `string` | NO | — | 證券代號，強制保留前導零（如 `"0050"`）與英文字尾（如 `"2887I"`）；禁止轉為整數 |
| **`issuer_id`** | `string` | NO | **PK** | 跨更名、轉板與代碼重用穩定之經濟／法律發行人識別碼（例如 `TW_ISS_<統一編號或穩定主鍵>`；暫無統編者以 `UNVER_<market>_<symbol>_<first_seen>` 暫代並降級 `verification_status`） |
| **`group_id`** | `string` | NO | **PK** | 跨版本穩定且含層級前綴之族群代碼（例：`L1_TW_SEMICONDUCTOR`、`L1_TW_GREEN_ENERGY`、`L2_FOUNDRY`） |
| **`group_name`** | `string` | NO | — | 該 `revision` 當下有效之族群顯示名稱（例：`2023-07-02` 前為「觀光事業」，`2023-07-03` 起為「觀光餐旅」；禁止事後改寫舊版名稱） |
| **`group_type`** | `dictionary<string>` | NO | — | 限定列舉值：`L1_OFFICIAL_INDUSTRY` \| `L2_SUB_INDUSTRY` \| `L3_MARKET_THEME` |
| **`effective_from`** | `date32[day]` | NO | **PK** | 該歸屬**生效起始日（含）**，Asia/Taipei 日曆日 |
| **`effective_to`** | `date32[day]` | YES | — | 該歸屬**生效終止日（不含，半開區間 `[effective_from, effective_to)`）**；`NULL` 代表截至 `available_at` 尚未終止 |
| **`available_at`** | `timestamp[ns, tz=Asia/Taipei]` | NO | — | 該版本進入 PIT 可見集合之確切時間戳（強制時區 `Asia/Taipei`；**嚴禁 naive datetime 或微秒/奈秒混用**）。若僅知公告日期無時分秒，保守採該日 `23:59:59+08:00`；若僅知月份快照（如 MOPS `t21sc03`），保守採次月法定申報截止後交易日或實際取得之公告日 |
| **`source`** | `string` | NO | — | 權威來源識別碼（例：`twse_official_notice`、`tpex_official_notice`、`mops_t21sc03`、`mops_filing`、`tej_pit`、`manual_verified_doc`） |
| **`revision`** | `int32` | NO | **PK** | 同一 `(issuer_id, group_id, effective_from)` 下嚴格連續遞增之版本號（`1, 2, 3, ...`）；永不就地覆寫舊列 |
| **`confidence`** | `float32` | NO | — | 歸屬／日期可信度分數 `[0.0, 1.0]`：`1.0` = 官方函令含精確公告日與生效日；`0.8–0.95` = 月頻官方歸檔（日期級近似）；`0.5–0.79` = 財報附註解析／人工對帳；`<0.5` = 啟發式或未驗證推斷（預設排除於正式研究） |
| **`verification_status`** | `dictionary<string>` | NO | — | 限定列舉值：`VERIFIED_OFFICIAL` \| `VERIFIED_FILING` \| `VERIFIED_MONTHLY_ARCHIVE` \| `PROVISIONAL` \| `UNVERIFIED_SNAPSHOT` \| `DISPUTED` |

建議附加之輔助欄位（非取代上述 12 必填欄位）：
- `announcement_at`（`timestamp[ns, tz=Asia/Taipei]`, nullable）：官方發布重訊／函令之原始時間（區分「公告日」與「生效日」）。
- `taxonomy_version`（`string`）：如 `TW_L1_V2007`、`TW_L1_V2023`。
- `is_primary`（`bool`）：L1 下每檔發行人在任一時點必須恰好有 1 筆 `True`；L2/L3 允許全部或主營 `True`。
- `membership_weight`（`float32`, nullable）：L2 部門營收權重或 L3 重疊主題權重（缺值時由因子引擎按 §4.8 處理）。
- `evidence_ref`（`string`, nullable）：公文文號、URL、本地 raw HTML SHA-256 或財報章節索引。

### 3.2 雙時間軸 PIT 解析公式（Bi-Temporal Resolution）

給定任何歷史決策時點 `as_of`（例如 `T` 日 `18:00:00+08:00`，對應決策日 `d = as_of.date()`）與允許最低信心度門檻 `c_min`、允許狀態集合 `V_ok`：

1. **知識時間過濾（Knowledge Time / As-Of Filter）**：
   $$\mathcal{R}_{\text{known}}(\text{as\_of}) = \{ r \mid r.\text{available\_at} \le \text{as\_of} \}$$
2. **版本解析（Latest Known Revision per Key）**：
   對每一組 `(issuer_id, group_id, effective_from)`，僅取 $\mathcal{R}_{\text{known}}$ 中 `revision` 最大（若同號則拋錯）之版本列 $\hat{r}$。
3. **有效時間過濾（Valid Time / Effective Date Filter）**：
   $$\mathcal{M}(\text{as\_of}) = \{ \hat{r} \mid \hat{r}.\text{effective\_from} \le d < \hat{r}.\text{effective\_to}\ \ (\text{或}\ \hat{r}.\text{effective\_to is NULL}) \}$$
4. **品質閘門（Confidence & Verification Gate）**：
   僅保留 $\hat{r}.\text{confidence} \ge c_{\min}$ 且 $\hat{r}.\text{verification\_status} \in V_{\text{ok}}$ 之紀錄。
5. **不變量檢核**：對 `group_type = L1_OFFICIAL_INDUSTRY`，同 `(issuer_id, d)` 在有效集合中**不得**超過 1 筆 `is_primary = True`；發生重疊時直接拋出契約例外（禁止靜默 `drop_duplicates`）。

---

## 4. 九大邊界情境處置規範（Edge-Case Contracts）

| # | 邊界情境 | 規範要求 |
|---|---|---|
| 1 | **一對多歸屬（One-to-many）** | 同一 `(issuer_id, d)` 於 L2/L3 可同時屬於多個 `group_id`；L1 強制單一 `is_primary=True`。因子引擎與評估報表不得假設 `sum_g |G_g| == |U|`。 |
| 2 | **歷史生效日區間（Effective dates）** | 嚴格採半開區間 `[effective_from, effective_to)`。例如 TWSE 2023-07-03 調整：`舊類別` 之 `effective_to = 2023-07-03`，`新類別` 之 `effective_from = 2023-07-03`（零空隙、零重疊）。 |
| 3 | **公告時間 vs 生效時間（Announcement timestamps）** | 台灣交易所通常於每年 **5 月中旬公告**，並於 **6 月初或 7 月初實施**。在 `announcement_at <= as_of < effective_from` 期間：**族群歸屬仍維持舊類別**（尚未生效），但系統保留該已公告未來版本供「即將轉類風險」診斷；在 `as_of < announcement_at` 時完全不可見。 |
| 4 | **修訂與撤回（Revisions）** | 採 append-only 遞增 `revision`（例如初始錯誤分類或公司提出異議修正）。**嚴禁就地更新或刪除舊版本**。撤回一筆歸屬時新增一筆 `effective_to = effective_from`（空區間）或降低權重之新 `revision`。 |
| 5 | **公司更名（Renamed companies）** | 分類主鍵強制使用 `issuer_id` 而非 `name` 或僅 `symbol`。如 `2718`（晶悅→全心投控）、`3073`（普格→凱柏實業→天方能源），只要統一編號／法律主體未變，更名前後維持同一 `issuer_id` 並延續分類連續性；若伴隨借殼轉型觸發交易所改類，則依正式公告日切分 `effective_from`。 |
| 6 | **下市／併購終止證券（Delisted securities）** | 永久保留下市股歷史有效區間 `[effective_from, delisting_date)`（**嚴禁從分類表刪除**）。未來 `delisting_date` 在公告前必須遮蔽；`effective_to` 僅能在收盤終止確定後設為 `delisting_date`，且 `available_at` 不得早於官方公告日。若缺歷史產業紀錄，必須明確標記 `UNMAPPED_DELISTED` 而非靜默丟棄。 |
| 7 | **轉板（Board transfers: TPEx → TWSE / 創新板 → 一般板）** | 同一 `issuer_id` 轉板時（Stage A 共 **`19` 檔**），**不得遺失產業歸屬**。必須透過 `issuer_id` 連續串接轉板前後紀錄；若兩板代碼相同但市場標籤切換（例：`6446`、`6472`、`1795`），僅在交易所明確公告變更產業時才開立新 `effective_from`，徹底解決目前 Top 200 中 `124` 筆 stock-months（Universe B 中 `551` 筆）誤落 `UNKNOWN` 之問題。 |
| 8 | **主題重疊（Overlapping themes, L2/L3）** | 必須同時輸出：(a) **二元歸屬矩陣（Incidence Matrix）** 與族群間 **Jaccard 重疊度** $J(g_a, g_b) = |G_a \cap G_b| / |G_a \cup G_b|$；(b) **權重契約**：族群內部因子計算採「完整成員（full membership）」以保持經濟語意，但在**跨族群資金占比（`TURNOVER_SHARE`）與組合曝險歸因**時，必須禁止將重疊族群之 `TURNOVER_SHARE` 直接相加宣稱 100%，並另報 `1/k` 分攤調整版（fractional allocation）作敏感度對照。 |
| 9 | **歷史分類不確定性（Classification uncertainty）** | 無法確認精確公告日或歷史類別之紀錄（如 TPEx 缺 `security_master` 之 `30` 檔、TWSE `suspendListing` 缺產業之 `107` 檔），強制設定 `confidence < 0.8` 與 `verification_status ∈ {PROVISIONAL, UNVERIFIED_SNAPSHOT, DISPUTED}`。正式研究預設排除 `UNVERIFIED_SNAPSHOT`，並於敏感度報表揭露未歸類股票占母體檔數與成交值比例。 |

---

## 5. `2023-07-03` 結構斷點處置方案（Structural Break Protocol）

針對台灣股市 2017–2025 研究期內最大之制度斷點（`2023-07-03` 新增 4 大類、觀光更名、TPEx 兩類整併），正式研究（EXP003B）必須同時遵循：

1. **禁止事後回填**：`2017-01-03 .. 2023-07-02` 期間，TWSE 嚴格維持 **29 類**，TPEx 嚴格保留 `電子商務` 與 `貿易百貨`；**`綠能環保`、`數位雲端`、`運動休閒`、`居家生活` 不得出現於 `2023-07-03` 之前**。
2. **斷點日滾動視窗保護（Lookback Continuity Guard）**：對 `2023-07-03` 新成立之 4 類或組成變動 $>25\%$ 之族群（如觀光餐旅／貿易百貨／電子商務）：
   - **禁止**將 2023-07-03 前不存在之族群於當日強行回算 60 日 `RS_60D` 或 `TURNOVER_SURGE_5D_60D`（需待滿實測暖機日數 `20/60/65` 交易日後始啟用）。
   - 於評估報告中強制切分 `Pre-Break (2019-01..2023-06)` 與 `Post-Break (2023-07..2025-12)` 子區間檢驗因子穩定性。
3. **跨斷點敏感度對照（選配）**：若需比較一致 29 類面板，僅允許**前向合併**（將 2023-07-03 後被拆出之標的依「事先凍結之 2023-07-02 前舊母類規則」映射回舊分類，**而非**把新類倒推回 2019）。

---

## 6. 入庫自動化驗收測試清單（EXP003B 實作前置閘門）

正式分類表建置完成後，必須通過下列自動化契約測試方得啟動 EXP003B：

1. **Timestamp 單位與時區測試**：所有 `available_at` 與 `announcement_at` 皆為 tz-aware `Asia/Taipei` 奈秒精度，重現 `AUDIT-EXP002A2-001`（遲到 1 µs 不可見）。
2. **Anti-Backfill 斷點測試**：`as_of <= 2023-07-02T23:59:59+08:00` 查詢結果中，4 大新增類別筆數必須精確為 **`0`**。
3. **Zero-2026 隔離測試**：`as_of <= 2025-12-31T23:59:59+08:00` 時，不可見 `2026-06-01` 生效之調整（如 `2601` 益航改列）或任何 2026 新主題。
4. **L1 互斥覆蓋測試**：任一交易日 `d` 上，每個 `issuer_id` 至多 1 筆 L1 `is_primary=True` 歸屬，且所有有效歸屬符合 `effective_from <= d < effective_to`。
5. **更名／轉板連續性測試**：對 Stage A 全部 `19` 檔轉板股與 `64` 檔更名股驗證 `issuer_id` 一致性與 L1 無意外掉為 `UNKNOWN`。
6. **下市股保留測試**：驗證 `295` 檔 pre-2026 下市普通股在其掛牌存續期間仍保留歷史分類紀錄（未因現行清單過濾而消失）。
