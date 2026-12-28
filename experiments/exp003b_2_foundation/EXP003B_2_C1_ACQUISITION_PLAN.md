# EXP003B.2 — C1 Incremental Acquisition Plan & Final Readiness Verdicts (Part G)

- **執行模式**：**`DRY_RUN_PLANNING_ONLY_NO_DOWNLOAD`**（零 FinMind API 請求、零下載、零存取 2026 Holdout）
- **配套檔案**：[c1_incremental_manifest.json](c1_incremental_manifest.json)、[c1_terminal_dependency_inventory.csv](c1_terminal_dependency_inventory.csv)

---

## 1. 動態數量驗證（零硬編碼）

由 [part_g_c1_manifest_audit.py](part_g_c1_manifest_audit.py) 即時對帳 `c1_historical_union.csv` 與 `data/exp002a_stage_b/manifest/stage_b_request_manifest.json`：

| 指標 | 動態實測值 | 與待驗證基線對照 |
|---|---:|---|
| `C1_BROAD_LIQ_10M` 84 月歷史聯集 | **`1,785` 檔** | 吻合（`1,785`） |
| 既有 Stage B manifest 檔數 | **`963` 檔** | 吻合（`961` + `0050` + `2887I`） |
| 交集（`C1 ∩ Stage B 963`） | **`961` 檔** | 100% 可重用 |
| 增量普通股（`C1 - Stage B 963`） | **`824` 檔** | 吻合（`824`） |
| 新增必要結算依賴（`2883B`, `3716`, `3717`） | **`3` 檔** | 吻合（`3`） |
| **合計新增不重複證券數** | **`827` 檔** | 吻合（`824 + 3 = 827`） |
| **預估新增 FinMind API 請求** | **`1,654` 次** | 吻合（`827 × 2`：`dividend` + `capred`） |
| 100% 可重用既有官方批量端點 / 分割端點 | **`28` / `1`** | 零重複抓取 |
| 新增 Stage A 行情涵蓋列數（本地重用不重抓） | **`1,613,226` 列** | — |
| 預估 Raw 未壓縮 / gzip 磁碟 | `14.44 MB` / `2.89 MB` | — |
| 預估新增耗時（匿名 `300/hr` / 免費 Token `600/hr`） | **`5.51 小時`（`330.8m`）** / **`2.76 小時`（`165.4m`）** | 不含 Session A 既有佇列與重試 |

---

## 2. 全 `1,785` 檔 `C1` 歷史下市／併購結算依賴稽核（`54` 檔 pre-2026）

完整逐檔明細見 [c1_terminal_dependency_inventory.csv](c1_terminal_dependency_inventory.csv)（共 `54` 檔 = `20` 檔已在 EXP002A.4B 稽核 + **`34` 檔增量 pre-2026 下市股**）。

### 2.1 `34` 檔增量下市股拆解
- **`24` 檔未跨越其 `C1` 最後持有月**（`UNVERIFIED_NON_CROSSING_NEEDS_OFFICIAL_AUDIT`）：最後一次入選 `C1` 的持有月底早於最後交易日（註：在正式實作前仍須確認無 `+20D` 視窗跨入最後交易日或事前合併公告洩漏）。
- **`10` 檔直接跨越其 `C1` 最後持有月（須重點處置）**：

| 代號 | 名稱 | 市場 | 最後持有月 / 最後交易日 | 終止類型與初步對價 | 後繼股覆蓋狀態 | 稽核狀態 |
|---|---|---|---|---|---|---|
| **`1262`** | 綠悅-KY | TWSE | `2019-10` / `2019-10-07` | 現金私有化（`NT$40`） | `N/A_CASH_ONLY` | 待官方 PDF 核實 |
| **`1704`** | 榮化 | TWSE | `2019-01` / `2019-01-23` | KKR 現金收購（除息後 `53.1` / 含息 `56`） | `N/A_CASH_ONLY` | 待官方 PDF 核實 |
| **`1902`** | 台紙 | TWSE | `2020-05` / `2020-05-25` | **`UNKNOWN`（待查官方終止案條款）** | **`UNVERIFIED_NEEDS_OFFICIAL_FILING`** | **阻塞項（須核實）** |
| **`3089`** | 億杰 | TPEX | `2023-07` / `2023-07-19` | 停止買賣屆滿 6 個月強制終止上櫃 | `N/A_FORCED_DELISTING` → `UNRESOLVED_TERMINAL_VALUE` | 已核對 TPEx 公告 |
| **`3698`** | 隆達 | TWSE | `2020-12` / `2020-12-23` | 與 `2448` 共組富采投控 `3714` | **`YES_IN_STAGE_B_963`**（`3714` 已在 963 內；須核實精確換股比例） | 待官方 PDF 核實比例 |
| **`4141`** | 龍燈-KY | TWSE | `2022-04` / `2022-04-26` | Albaugh 現金反三角合併（`NT$26.23`） | `N/A_CASH_ONLY` | 待官方 PDF 核實 |
| **`4152`** | 台微體 | TPEX | `2021-09` / `2021-09-29` | 私有化股份轉換（現金 `NT$100` 或未上市特別股） | `N/A_UNLISTED_PREFERRED_OR_CASH` | 待官方 PDF 核實 |
| **`4944`** | 兆遠 | TPEX | `2023-10` / `2023-10-25` | 環球晶 `6488` 換股（`1 → 0.02 × 6488`） | **`YES_IN_STAGE_B_963`**（`6488` 已在 963 內） | 已核對 TPEx 公告 |
| **`5305`** | 敦南 | TWSE | `2020-11` / `2020-11-23` | 美商達爾科技現金收購 | `N/A_CASH_ONLY` | 待核實官方精確金額 |
| **`5383`** | 金利 | TPEX | `2024-05` / `2024-05-22` | 健策 `3653` 換股（`22.2422 → 1 × 3653`） | **`YES_IN_STAGE_B_963`**（`3653` 已在 963 內） | 已核對 TPEx 公告 |

**關鍵結論**：在已查證之 10 檔直接跨月終止股中，**所有上市櫃股票換股後繼標的（`3714`, `6488`, `3653`）均已位於既有 Stage B `963` 清單內，未額外發現新的公開市場後繼股缺口（`extra_untracked_public_successors_found: []`）**；但 **`1902` 台紙** 以及其餘 6 檔現金收購／比例條款仍須於啟動正式回測前向官方公告／PDF 核實，並依 `EXP002A.4B` Rev 2 寫入不可變 `terminal_event_revisions` 表。

---

## 3. 五大最終就緒判定（Final Readiness Verdicts）

| # | 評估項目 | 判定 | 依據與前置條件 |
|---:|---|---|---|
| **1** | **L1 historical reconstruction readiness** | **`CONDITIONAL GO`** | 實測揭露 TWSE `MI_INDEX?type=XX` **保留下市股但回溯覆寫改類股（含 `2026-06-01` `2601`）**，而 TPEx `stk_wn1430_result?se=XX` **已測 `9 / 9` 項目全數通過（極具 PIT 潛力）**。須先補測 TPEx 全 `se=` 代碼表，並對 TWSE 補齊 `2017–2025` 官方調整公告（或採用 TEJ 商業 PIT / 部分期間可驗證方案）；禁止以未知分類填充缺口。 |
| **2** | **L3 prospective collection readiness** | **`GO`** | `ProspectiveThemeDatabase` 原型（4 表 Parquet、9 大初始主題、`theme_registry.csv`、全部 9+ API 方法、反回填／佐證／過期／撤回／衝突與 SHA-256 快照驗證）已實作並通過測試，可立即在獨立目錄啟動前瞻真實存證。 |
| **3** | **Dynamic cluster implementation readiness** | **`GO`** | 純 NumPy 動態分群引擎（滾動殘差、向量化遮罩相關、譜分解 PSD 修復、$O(N^2)$ NN-Chain 階層分群）與 `ClusterLineageTracker`（Hungarian + Overlap）**全數通過 `8 / 8` synthetic 情境與 `1,800` 檔 `0.90s` 規模測試**，無需外部重依賴，且完全不受 L1 重建阻塞，可優先推進實盤管線準備！ |
| **4** | **C1 incremental acquisition readiness** | **`CONDITIONAL GO`** | Dry-run manifest（`824 + 3 = 827` 檔 / `1,654` req）與 `54` 檔下市盤點已完成；**須待 Session A/B 完成既有 `963` 檔 Stage B 下載與獨立審計，並補齊 `1902` 等 `10` 檔跨月終止股官方條款核實後方得執行增量下載**。 |
| **5** | **Early detection research readiness** | **`CONDITIONAL GO`** | 評估方法論（`EXP003B_1_EVALUATION_ADDENDUM.md` + Part F 防循環視窗隔離）與動態分群引擎均已就緒；待 Session A/B 完成 Stage B 審計與分段 `TRI`（以及 C1 增量或 L1 部分期間核實表完成），即可啟動無後視偏差之實證研究。 |
