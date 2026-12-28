# EXP003B.1 — L3 Prospective Theme Database Architecture Design

- **文件狀態**：純資料庫架構與治理規範設計（**本階段零實作抓取、零建立虛構歷史 membership、零回填 2026 主題、零存取 2026 holdout 行情**）
- **隔離目錄**：`experiments/exp003b_classification_pilot/`
- **前置依據**：[EXP003A_CLASSIFICATION_SPEC.md](../exp003a_sector_rotation/EXP003A_CLASSIFICATION_SPEC.md)、[EXP003B_1_CLASSIFICATION_AUDIT.md](EXP003B_1_CLASSIFICATION_AUDIT.md)

> **核心禁令（Hard Prohibitions）**：
> 1. **禁止建立虛構歷史 membership**（不得憑主觀記憶填入 2019–2025 主題成分）。
> 2. **禁止將現在（2026）的主題名單回填至 2017–2025 歷史區間**。
> 3. **禁止存取 2026 holdout 行情**（前瞻主題資料庫僅儲存**非價格**之主題定義、成分與佐證文件，且獨立於 2019–2025 研究回測管線）。

---

## 1. 初始九大研究主題登錄表（Theme Registry）

| `theme_id` | 顯示名稱（繁中／英文） | 主題邊界定義與納入準則方向 | 常見重疊主題（Multi-Theme） |
|---|---|---|---|
| **`L3_CYBERSECURITY`** | 資安 / Cybersecurity | 資訊安全軟體、防火牆／MDR／SOC 服務、網路安全硬體、憑證與零信任方案 | `AI_SERVER`（雲端資安）、L1 資訊服務業／數位雲端 |
| **`L3_SILICON_PHOTONICS`** | 矽光子 / Silicon Photonics | 共同封裝光學（CPO）、矽光子晶片設計／磊晶／封測／光引擎與測試設備 | `OPTICAL_COMMUNICATION`、`ADVANCED_PACKAGING` |
| **`L3_OPTICAL_COMMUNICATION`** | 光通訊 / Optical Communication | 光收發模組（400G/800G+）、雷射二極體、光纖元件、光主動／被動模組 | `SILICON_PHOTONICS`、`AI_SERVER`、`LEO_SATELLITE` |
| **`L3_THERMAL_MANAGEMENT`** | 散熱 / Thermal Management | 均熱片（VC）、水冷板、CDU、分歧管、風扇與高瓦數伺服器散熱模組 | `AI_SERVER` |
| **`L3_ADVANCED_PACKAGING`** | 先進封裝 / Advanced Packaging | CoWoS／SoIC／FOPLP 相關設備、濕製程／檢測、ABF 載板、封裝材料與委外封測 | `SILICON_PHOTONICS`、`MEMORY`（HBM） |
| **`L3_ROBOTICS`** | 機器人 / Robotics | 協作型／工業機械手臂、減速機、伺服馬達、滾珠螺桿、機器視覺與感測器 | `AI_SERVER`（邊緣 AI）、L1 電機機械 |
| **`L3_MEMORY`** | 記憶體 / Memory | DRAM、NAND Flash、HBM 供應鏈、記憶體控制 IC、模組與封測 | `AI_SERVER`、`ADVANCED_PACKAGING` |
| **`L3_AI_SERVER`** | AI 伺服器 / AI Server | GPU/ASIC 伺服器 ODM/OEM、BMC、滑軌、機殼、高速連接器、CCL/PCB、高瓦電源 | `THERMAL_MANAGEMENT`、`OPTICAL_COMMUNICATION`、`MEMORY` |
| **`L3_LEO_SATELLITE`** | 低軌衛星 / LEO Satellite | 地面站接收設備、相控陣列天線、衛星通訊 PCB／射頻元件／組裝與線束 | `OPTICAL_COMMUNICATION` |

*(每項主題建立時必須在 `theme_registry` 記錄確切之 `theme_created_at`（不可回溯至過去）、`taxonomy_version`、`inclusion_criteria_doc` 與 `maintainer`。)*

---

## 2. 資料庫 Schema 設計（4 張不可變附加式資料表）

建議存放路徑（未來核准啟動前瞻收集後建立）：`data/prospective/l3_themes/`（**嚴格與 `data/exp002a_*` 歷史回測目錄隔離**）。

### 表 1：`theme_registry.parquet`（主題定義與生命週期表）
| 欄位 | 型別 | Nullable | 說明 |
|---|---|---|---|
| `theme_id` | `string` (PK) | NO | 穩定代碼（例：`L3_AI_SERVER`） |
| `theme_code` | `string` | NO | 短代碼（例：`AI_SERVER`） |
| `theme_name_zh` / `theme_name_en` | `string` | NO | 顯示名稱 |
| `theme_status` | `enum` | NO | `PROSPECTIVE_ACTIVE` \| `FROZEN` \| `DEPRECATED` \| `MERGED` |
| `theme_created_at` | `timestamp[ns, Asia/Taipei]` | NO | 主題首次正式建檔時間（**任何成員 `effective_from` 不得早於此日**） |
| `inclusion_criteria_text` | `string` | NO | 明文化納入與剔除規則 |
| `criteria_version` | `int32` (PK) | NO | 規則版本號（每次變更遞增） |
| `evidence_policy` | `string` | NO | 最低證據等級要求 |

### 表 2：`theme_snapshots.parquet`（不可變快照清單表）
| 欄位 | 型別 | Nullable | 說明 |
|---|---|---|---|
| `snapshot_id` | `string` (PK) | NO | 決定性 ID（例：`SNAP_20270104_L3_V1`） |
| `captured_at` | `timestamp[ns, Asia/Taipei]` | NO | 本地實際擷取時間（唯一真實 PIT 時間錨） |
| `theme_id` | `string` | NO | 對應主題 |
| `source_id` | `string` | NO | 來源識別碼（詳見 §4 授權） |
| `raw_artifact_path` | `string` | NO | 本地原始快照檔路徑（不可覆寫） |
| `raw_sha256` | `string` | NO | 原始快照 SHA-256 校驗碼 |
| `member_count` | `int32` | NO | 快照當下成員數 |
| `schema_version` | `string` | NO | 解析器／schema 版本 |
| `prev_snapshot_id` | `string` | YES | 前一版本快照 ID（形成可審計之不可變鏈結） |

### 表 3：`theme_membership_events.parquet`（Add / Remove / Revise 事件流表）
| 欄位 | 型別 | Nullable | 說明 |
|---|---|---|---|
| `event_id` | `string` (PK) | NO | 穩定事件主鍵 |
| `event_type` | `enum` | NO | `ADD` \| `REMOVE` \| `WEIGHT_CHANGE` \| `EVIDENCE_UPDATE` \| `CONFIDENCE_UPDATE` \| `STATUS_CHANGE` |
| `theme_id` | `string` | NO | 多主題支援（一檔 `issuer_id` 可同時於多主題擁有 `ADD` 事件） |
| `symbol` | `string` | NO | 證券代號（保留前導零與英文字尾） |
| `issuer_id` | `string` | NO | 跨更名／轉板／代碼重用穩定發行人識別碼 |
| `effective_from` | `date32` | NO | 歸屬生效日（`ADD`）或變更日 |
| `effective_to` | `date32` | YES | 移除日（`REMOVE` 時填入，半開區間） |
| `announcement_at` | `timestamp[ns, Asia/Taipei]` | YES | 官方／媒體揭露時間（若未知填 `NULL`，不得臆測） |
| `available_at` | `timestamp[ns, Asia/Taipei]` | NO | 進入本庫 PIT 可見集合之時間（`>= captured_at`） |
| `retrieved_at` | `timestamp[ns, Asia/Taipei]` | NO | 本地寫入時間 |
| `snapshot_id` | `string` | NO | 對應不可變快照 |
| `revision` | `int32` | NO | 同主鍵遞增版本號（append-only，絕不就地覆寫） |
| `membership_role` | `enum` | NO | `CORE`（主營／核心供應商）\| `PERIPHERAL`（次要業務／題材連動）\| `SPECULATIVE`（尚未見實質營收） |
| `revenue_exposure_pct` | `float32` | YES | 若財報／法說揭露實質營收占比（`0–100`）；未知填 `NULL` |
| `confidence` | `float32` | NO | `[0.0, 1.0]` 依 §3 評分規準計算 |
| `verification_status` | `enum` | NO | `VERIFIED_FILING` \| `VERIFIED_OFFICIAL` \| `PARTIALLY_VERIFIED` \| `MEDIA_CONSENSUS` \| `UNVERIFIED` |
| `evidence_ids` | `list<string>` | NO | 必填！關聯至表 4 `theme_evidence`（**無證據禁止 `ADD`**） |
| `reason_code` | `string` | NO | 例：`FILING_SEGMENT_DISCLOSURE`、`EARNINGS_CALL_CONFIRM`、`TIP_INDEX_REBALANCE`、`DISCONTINUED_PRODUCT`、`DELISTED` |

### 表 4：`theme_evidence.parquet`（佐證來源登錄表）
| 欄位 | 型別 | Nullable | 說明 |
|---|---|---|---|
| `evidence_id` | `string` (PK) | NO | 決定性 ID（含來源 SHA-256 前綴） |
| `evidence_type` | `enum` | NO | `MOPS_FILING` \| `EARNINGS_CALL` \| `OFFICIAL_ANNOUNCEMENT` \| `TIP_INDEX_NOTICE` \| `IC_TPEX_SNAPSHOT` \| `COMPANY_PRESS_RELEASE` \| `LICENSED_VENDOR` \| `FINANCIAL_MEDIA` |
| `source_url` | `string` | NO | 原始網址或文號 |
| `published_at` | `timestamp[ns, Asia/Taipei]` | YES | 原始文件公開日／時間 |
| `captured_at` | `timestamp[ns, Asia/Taipei]` | NO | 本地存證時間 |
| `excerpt_hash` | `string` | NO | 摘要原文／檔案之 SHA-256（防竄改與重現） |
| `license_class` | `enum` | NO | `PUBLIC_OFFICIAL` \| `PUBLIC_FILING` \| `PERSONAL_RESEARCH_ONLY` \| `COMMERCIAL_LICENSED` \| `RESTRICTED_DO_NOT_SCRAPE` |
| `is_independent_primary` | `bool` | NO | 是否為一級獨立法定來源（財報／重訊／法說） |

---

## 3. 信心度評分規準（Confidence Scoring Rubric）

每筆 `theme_membership_events` 必須依佐證層級決定性給分（禁止任意填 `1.0`）：

| 分數區間 | `verification_status` | 必備佐證條件 | 正式研究預設資格 |
|---|---|---|---|
| **`0.90–1.00`** | `VERIFIED_FILING` / `VERIFIED_OFFICIAL` | 法定財報附註／年報／法說會明確揭露該主題相關產品或營收比重（或官方指數定審納入），且具可驗證公告時間 | **允許**（`CORE` 權重資格） |
| **`0.70–0.89`** | `PARTIALLY_VERIFIED` | 公司官方新聞稿、`ic.tpex.org.tw` 自報產業鏈快照（當日存證）或重訊證實實質訂單／認證，但無量化營收占比 | **允許**（須標註 `PERIPHERAL` 或敏感度分組） |
| **`0.40–0.69`** | `MEDIA_CONSENSUS` | 至少兩家獨立合法來源報導，但尚無公司一級公告佐證 | **僅限探索性診斷**（預設排除於核心因子） |
| **`0.00–0.39`** | `UNVERIFIED` | 單一匿名論壇／社群傳聞／缺佐證 | **禁止納入任何研究運算** |

---

## 4. 多主題歸屬（Multi-Theme Membership）與權重規則

- **1:N 歸屬**：一檔股票可同時出現在多個主題（例如同時屬於 `L3_AI_SERVER`、`L3_THERMAL_MANAGEMENT`、`L3_ADVANCED_PACKAGING`），**無總和 = 1 限制**。
- **跨主題防重複計算**：
  1. 主題內部因子（如 `RS_20D`、`BREADTH_ABOVE_MA20`）採完整成員集合（full membership）。
  2. 跨主題 `TURNOVER_SHARE` **禁止相加宣稱總和為 100%**；必同時計算 Jaccard 重疊矩陣與 `1/k`（一檔同屬 $k$ 主題則各分攤 $1/k$）敏感度口徑。
  3. 投組建構層級強制以 `issuer_id` 合併權重，並套用單一股票與單一底層 L1 產業曝險上限。
- **主題成員變動處理**：與 `EXP003A_CLASSIFICATION_SPEC.md` 一致——回溯因子僅讀取當下 `available_at <= T` 之主題快照；前瞻報酬標籤固定決策日 $T$ 的成員籃子持有至 $T+1+H$，不偷看未來新增成員。

---

## 5. 資料來源授權合規矩陣（Source Licensing）

| 來源類型 | `license_class` | 合規前瞻收集策略 |
|---|---|---|
| MOPS 重大訊息／年報／法說會簡報 | `PUBLIC_FILING` | **最高優先**：法定揭露、無存活者偏差、可留存原始 SHA-256 證據 |
| 臺灣指數公司（TIP）主題指數公告 | `PUBLIC_OFFICIAL`（網頁公告） | 僅記錄公開新聞稿／定審名單；商業再散布或完整成分權重須洽談授權 |
| 產業價值鏈資訊平台（`ic.tpex.org.tw`） | `PUBLIC_OFFICIAL`（免責聲明） | 可低頻（週頻／雙週頻）前瞻存證快照作為輔助 `PARTIALLY_VERIFIED` 佐證 |
| 商業資料商（如 TEJ／授權 API） | `COMMERCIAL_LICENSED` | 僅在合法合約範圍內使用，嚴禁外流或公開上傳原始資料 |
| 民間網站（CMoney／MoneyDJ／社群概念股） | `RESTRICTED_DO_NOT_SCRAPE` | **禁止自動化爬蟲抓取**；僅可於人工閱讀後尋找對應之公司一級公告作為正式佐證 |

---

## 6. 啟動前瞻收集前之里程碑條件

1. 完成獨立儲存目錄 `data/prospective/l3_themes/` 與不可變快照寫入器（絕不觸碰 `data/exp002a_*` 與 `data/exp003b_1_pilot/`）。
2. 為初始 9 大主題撰寫並凍結 `criteria_version = 1` 的明文化納入／剔除準則。
3. 以**週頻或雙週頻**啟動人工＋自動輔助存證，嚴格以**真實擷取當日**作為 `available_at`。
4. 累積至少 **12–24 個月** 真正無後視偏差之快照歷史（與未來樣本外視窗同步）後，始可啟動 L3 早期領先偵測統計檢定。
