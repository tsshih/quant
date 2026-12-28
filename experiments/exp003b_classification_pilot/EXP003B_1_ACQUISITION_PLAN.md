# EXP003B.1 — Dual Universe Acquisition Plan & Final Readiness Verdicts

- **文件狀態**：增量規劃與就緒審查報告（**未執行任何額外公司行動下載、未執行全量分類下載、未修改 production pipeline**）
- **隔離目錄**：`experiments/exp003b_classification_pilot/`
- **配套數據**：[c1_historical_union.csv](c1_historical_union.csv)、[c1_incremental_stage_b_symbols.csv](c1_incremental_stage_b_symbols.csv)、[c1_acquisition_estimate.json](c1_acquisition_estimate.json)、[pilot_audit_diagnostics.json](pilot_audit_diagnostics.json)

---

## 1. 雙宇宙架構（Dual Universe Architecture）

為同時解決 EXP003A 量化揭露的兩大矛盾（**「Top 200 排除早期中小型領先股」** vs **「全市場包含過多低流動性殭屍股與龐大執行成本」**），正式研究採用**三層解耦宇宙**：

| 角色 | 宇宙 ID | 篩選規則（每月 PIT 動態計算） | 84 月聯集檔數 | 主要職責 |
|---|---|---|---:|---|
| **Detection Universe（偵測宇宙）** | **`C1_BROAD_LIQ_10M`** | `common_stock`, `age>=252d`, `close>=10`, `20d avg TO>=1,000 萬`, `traded>=18/20` | **`1,785`** | 計算族群 16 項因子（RS 加速、廣度擴張、資金湧入、領漲擴散）與提前 3 個月捕獲 `92.10%` 新 Top-200 領先股（中位 `29.0` 個 L1 族群） |
| **Trading Universe（交易宇宙）** | **`A_TOP200_STRICT`** | `common_stock`, `age>=252d`, `close>=10`, `20d avg TO>=5,000 萬`, `0 susp`, Top `200`（與 EXP002A.4 **`16,800/16,800`** 精確一致） | **`961`** | 高容量機構可交易標的驗證；比較「在偵測宇宙選定強勢族群後，實際僅買進族群內可交易之高流動性個股」之真實淨績效 |
| **Market Reference（市場參考基準）** | **`B_ELIGIBLE_ORDINARY`** | `common_stock`, `age>=252d`, `close>0`, 未停牌於選股日（無上限） | **`1,925`** | 建構無單股（`2330`）權重偏誤之市場背景基準（`MKT_UNIVERSE_EW` / `CTW`）與廣度比較母體 |

---

## 2. `C1` 聯集 vs 現有 Stage B `963` Manifest 動態差集對帳

由 [c1_stage_b_planner.py](c1_stage_b_planner.py) 執行期動態計算（**零硬編碼 `824`**）：

| 統計項目 | 實測數值 | 說明 |
|---|---:|---|
| `C1_BROAD_LIQ_10M` 84 月歷史聯集 | **`1,785` 檔** | 全為普通股（不含 `0050` 與 `2887I`） |
| 現有 Stage B manifest 總檔數 | **`963` 檔** | `961` 成分股 + `0050`（基準） + `2887I`（`2888` 結算特別股） |
| 交集（`C1 ∩ Stage B 963`） | **`961` 檔** | 100% 涵蓋 `A_TOP200_STRICT` 聯集 |
| 僅在 Stage B（不在 `C1`） | **`2` 檔** | **`["0050", "2887I"]`**（必須保留作為基準與終端結算） |
| **增量差集（`C1 - Stage B 963`）** | **`824` 檔** | 恰與 EXP003A 預估值完全吻合；其中含 **`34` 檔 pre-2026 已下市普通股** 與 **`3` 檔轉板股** |

### 關鍵新發現：原本「選配」之 3 支終端後繼證券在 `C1` 下轉為 **必修**！

查核 `stage_b_request_manifest.json` 內 `optional_dependencies`（`2883B`, `3716`, `3717`）在 `C1_BROAD_LIQ_10M` 下母股的實際活躍月份：

| 後繼證券 | 母股（合併終止股） | 原 `A_TOP200` 最後入選月 | **`C1` 活躍月數（最後入選月）** | `C1` 下之處置判定 |
|---|---|---|---|---|
| **`2883B`**（凱基金乙特） | `2823` 中壽（`2021-12-30` 終止） | `2021-08`（未跨終止日） | **`36` 個月（`2021-11`！）** | **轉為必修**（`2021-12` 持有期跨併購終止日，需 `+2` FinMind req） |
| **`3716`**（中化控股） | `1701` 中化（`2024-09-02` 終止） | `2023-01`（未跨終止日） | **`49` 個月（`2024-07`！）** | **轉為必修**（`2024-08` 持有期之 +20D 跨換股日，需 `+2` FinMind req） |
| **`3717`**（聯嘉投控） | `6288` 聯嘉（`2025-08-15` 終止） | `2023-04`（未跨終止日） | **`68` 個月（`2025-07`！）** | **轉為必修**（`2025-08` 持有期跨換股日，需 `+2` FinMind req） |

*(註：上述 3 檔合計僅額外增加 **`6` 次 FinMind API 請求**（`1.2` 分鐘匿名 / `0.6` 分鐘免費 Token），在執行 `C1` 增量批次時必須一併納入，否則相關 3 檔終止股的 Open-to-Open 前瞻標籤將依 `EXP002A.4B` 阻斷為 `SUCCESSOR_SECURITY_UNAVAILABLE`。)*

---

## 3. `C1` 增量 Stage B 資源估算（僅增量部分，不含 Session A 既有佇列）

完整 JSON 見 [c1_acquisition_estimate.json](c1_acquisition_estimate.json)：

| 資源項目 | 既有可重用資產 | **`C1` 增量需求（`824` 檔，未含選配 `3` 檔）** | 備註 |
|---|---|---:|---|
| 官方批量端點（TWSE `TWT49U/TWTAUU/TWTB8U`、TPEx `exDailyQ`） | **`28 / 28` 100% 可重用** | **`0`** | 全市場批量已抓完 |
| FinMind 全市場分割（`finmind_split`） | **`1 / 1` 100% 可重用** | **`0`** | 全市場單次已抓完 |
| FinMind 個股請求（`dividend` + `capred`） | 快照時已完成 `14` + `13` 筆（Session A 持續中） | **`1,648` req**（`824 × 2`） | 若加計 `2883B/3716/3717` 為 **`1,654` req** |
| Stage A 行情列數（不重抓） | `1,989,583` 列（`963` 檔） | **`1,611,836` 列** | 合併總計 `3,601,419` 列 |
| Raw 未壓縮傳輸負載（估） | — | `14.39 MB`（`13.72 MiB`） | SI / IEC 並列 |
| Raw gzip 磁碟（估） | — | `2.88 MB`（`2.74 MiB`） | |
| Processed 公司行動 Parquet（估） | — | `21.39 MB`（`20.40 MiB`） | |
| Derived 分段 TRI Parquet（估） | — | `154.74 MB`（`147.57 MiB`） | 依 Stage A 行數線性縮放 |
| **合計新增磁碟估算** | — | **`179.01 MB`（`170.71 MiB`）** | 約 `0.18 GB` |
| **預估新增執行時間（匿名 `300 req/hr`, 12s 間隔）** | — | **`329.6 分鐘`（`5.49 小時`）** | 未含重試與 Session A 既有佇列 |
| **預估新增執行時間（免費 Token `600 req/hr`, 6s 間隔）** | — | **`164.8 分鐘`（`2.75 小時`）** | 建議待 Session A/B 完成審計後再啟動 |

---

## 4. 全量歷史 L1 產業分類重建方案（因 MOPS Pilot 證偽而修正！）

由於本次 live pilot **實證否決**了 `mopsov.twse.com.tw` `t21sc03` 靜態 HTML 作為 PIT 歷史分類來源（18/18 文件皆為 `RETROSPECTIVELY_REVISED`，且 0 筆實際下市股、100% 更名覆寫、含 `2026-06-01` `2601` 未來洩漏），**嚴禁執行原定 432 份 MOPS `t21sc03` 全量下載**。

建議改採以下三條修正路線（依優先序）：

1. **路線 A（免費、推薦主線）：官方調整公告事件表重建法（Event-Log Reconstruction）**
   - **範圍**：蒐集 TWSE／TPEx 2017–2025 所有「產業類別劃分暨調整」官方公告（含發布日 `announcement_at`、實施日 `effective_from`、原類別 → 新類別），特別是：
     - `2019-07-01`（TWSE 24 家汽車／營造調整）
     - `2020-06-01`（TWSE 2 家）
     - `2021-06-01`（TWSE 11 家）
     - `2022-06-01`（TWSE 3 家）
     - `2023-07-03`（TWSE 47 家 + TPEx 56 家上櫃／新增 4 大類／觀光更名／TPEx 兩類整併）
     - `2024-06-03`（TPEx 7 家）及 2024 TWSE 核查
     - `2025-06-02`（TPEx 11 家）及 2025 TWSE 核查
     - 另須補查 **2017–2018 TWSE** 與 **2017–2022 TPEx** 年度公告，以及 **`19` 檔轉板股** 的初始產業別。
     - **嚴格排除 `2026-06-01`（如 `2601` 益航）之未來調整！**
   - **驗證交叉點**：以既有本地快取 `twse_mi_index`（2017–2025 共 `2,194` 日）之官方類股報酬指數對照，確認斷點日期與類別覆蓋一致；並查核 **`295` 檔 pre-2026 下市股**（含缺產業之 `107` 檔 TWSE 與 `30` 檔 TPEx），無法取得一級官方證明者一律標記 `UNKNOWN`（不得臆測）。
   - **估計成本**：`$0` 授權費；約 **3–5 人日** 人工蒐集公文 PDF/公告並雙重核對。
2. **路線 B（付費、黃金標準）：商業 PIT 資料庫（TEJ 台灣經濟新報）**
   - 若機構／校園具備合法授權，直接匯入 TEJ 歷史產業異動軌跡（含已下市股、轉板股、知識日），可同步解鎖 **L1 與 L2 次產業**。
   - 估計 ETL 工時 `1–2 人日`，成本依商業年費授權另議。
3. **路線 C（前瞻自建）：今日起每日凍結官方 OpenAPI 快照**
   - 以極低成本（每日 2 次 JSON 請求，零 FinMind 配額）自今日起保存 `t187ap03_L`、`mopsfin_t187ap03_O`、`t187ap04_L`、`ic.tpex.org.tw` 之**真實不可變快照**，確保未來 `2027+` 擁有 100% 無疑慮之 `VERIFIED_HISTORICAL` 紀錄。

---

## 5. 五大最終就緒判定（Final Readiness Verdicts）

| # | 評估項目 | 判定 | 具體依據與解除條件 |
|---:|---|---|---|
| **1** | **Historical MOPS source readiness** | **`NO-GO`** | 實測 `mopsov.twse.com.tw` `t21sc03` 全部 `18/18` 份文件均於 `2026-12-27/28` 重新生成，呈現 100% 更名覆寫（`50/50`）、`0` 筆實際下市股、板別與未來上市洩漏、`2019-01` 含 2023-07-03 與 **2026-06-01（`2601`）** 分類；判定 **`RETROSPECTIVELY_REVISED`**，禁止作為 PIT 歷史分類來源。 |
| **2** | **L1 PIT reconstruction readiness** | **`CONDITIONAL GO`** | 雙時間軸 `PITClassificationStore` 原型與 12 項獨立 PIT 回歸測試已通過；但**須改走「路線 A：TWSE/TPEx 官方歷次產業調整公告逆向重建 + 補齊 2017–2022 歷史與下市股」或「路線 B：TEJ 商業 PIT 資料庫」**，禁止依賴 `mopsov` 靜態 HTML。 |
| **3** | **Full classification acquisition readiness** | **`NO-GO`** | 原定批量抓取 432 份 MOPS `t21sc03` 之計畫**正式中止**（會導入 2026-12 回溯污染與存活者偏差）。待完成「路線 A 官方公告清單盤點」或「路線 B 授權確認」後始得重評放行。 |
| **4** | **Detection Universe readiness** | **`CONDITIONAL GO`** | `C1_BROAD_LIQ_10M`（`1,785` 檔）與 `A_TOP200_STRICT`（`961` 檔，100% parity）雙宇宙切分與增量估算已完成；須待 Session A/B 完成既有 `963` 檔 Stage B 審計，並完成增量 **`824` 檔（`1,648` req）＋ 3 檔轉為必修之後繼股 `2883B/3716/3717`（`6` req）** 公司行動下載與審計後方達正式就緒。 |
| **5** | **L3 prospective data collection readiness** | **`GO`** | `EXP003B_1_THEME_ARCHITECTURE.md` 已完成 9 大初始主題登錄、4 表不可變 schema、佐證與信心評分規準及授權合規矩陣；可立即在獨立 `data/prospective/l3_themes/` 啟動低頻前瞻存證（嚴禁回填歷史與存取 2026 行情）。 |
