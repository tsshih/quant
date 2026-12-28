# EXP003A — Industry Leadership Detection & Sector Rotation Research Plan

- **實驗編號**：`EXP003A`（研究準備階段 — **非策略實作、非績效最佳化**）
- **隔離目錄**：`experiments/exp003a_sector_rotation/`
- **研究期間規劃**：`2017–2018` Warm-up ｜ **`2019–2025` Formal Research** ｜ **`2026` Untouched Holdout（嚴禁存取）**
- **並行隔離聲明**：本階段未修改任何既有 production code、audit tests、`data/`、`outputs/` 或 `PROGRESS.md`，亦未動用 Session A 之 FinMind API 配額或干擾 Session A/B 作業。
- **配套交付檔案**：
  - [EXP003A_CLASSIFICATION_SPEC.md](EXP003A_CLASSIFICATION_SPEC.md)
  - [EXP003A_DATA_FEASIBILITY.md](EXP003A_DATA_FEASIBILITY.md)
  - [EXP003A_FACTOR_SPEC.md](EXP003A_FACTOR_SPEC.md)
  - [EXP003A_EVALUATION_SPEC.md](EXP003A_EVALUATION_SPEC.md)
  - [industry_classification_coverage.csv](industry_classification_coverage.csv)
  - [group_universe_comparison.csv](group_universe_comparison.csv)
  - [preparation_diagnostics.json](preparation_diagnostics.json)

---

## 1. 研究目標與假說邊界

本研究旨在檢驗：**僅利用截至 $T$ 日收盤可取得之台股 PIT 市場資料與歷史產業分類，能否提前辨識未來 `5`、`10`、`20` 個交易日相對市場具超額報酬的產業或主題族群**。

六大核心假說維度：
1. **Emerging Industry Leadership（剛開始轉強）**：中期基期尚低但短中期相對強度加速上升之族群，其風險調整後表現是否優於已高檔強勢或擁擠過熱族群。
2. **Sector Rotation（板塊輪動）**：相對強度排名躍升（`RS_RANK_IMPROVEMENT_5D`）是否具跨期延續性而非短期均值回歸。
3. **Relative Strength Acceleration（動能加速）**：二階斜率變化能否降低單純動能（`RS_20D`）追高與反轉風險。
4. **Market Breadth Expansion（廣度擴張）**：高勝率／廣度擴張之強勢族群，其超額報酬是否優於僅靠單一大型權值股撐盤的集中漲勢。
5. **Turnover Concentration（成交值集中度與爆量）**：成交值占比急增（`TURNOVER_SURGE_5D_60D`）屬於「資金啟動訊號」或「短期過熱反轉訊號」。
6. **Leadership Diffusion（領漲擴散）**：領頭羊先漲後、跟隨者廣度接棒擴散，是否標示輪動進入更穩健之續航階段。

---

## 2. 既有專案架構重用設計（Zero Duplicate Pipeline）

EXP003A 嚴格沿用既有資料與方法論資產，**禁止另建獨立且重複之 market data pipeline**：

```mermaid
flowchart LR
    A["Stage A 已驗證資料 (2017-2025)<br/>daily_prices / trading_calendar / security_master"] --> B["EXP002A.4 歷史宇宙引擎<br/>build_historical_universe()"]
    C["Stage B 公司行動 (Session A/B 審計中)<br/>twse/tpex/finmind corporate_actions"] --> D["TWQuant 分段總報酬引擎<br/>twquant.data.adjustments (tri_segment_id)"]
    A --> D
    E["EXP002A.4B Rev 2 終端契約<br/>terminal_event_revisions (TERMINAL-001/002)"] --> F["Open-to-Open 標籤器<br/>T close -> T+1 open -> T+1+H open"]
    D --> F
    G["未來新增：PIT 產業分類表<br/>membership_revisions.parquet (12 欄位)"] --> H["EXP003B 族群聚合與 16 因子層"]
    B --> H
    D --> H
    H --> I["EXP001C 修正後方法論與評估層<br/>SampleEligibilityMasks / canon Rank IC / aligned benchmark"]
    F --> I
```

| 既有資產 | 重用方式與限制 |
|---|---|
| [SPEC.md](../../SPEC.md) | 遵守 Asia/Taipei 時區、字串 `symbol`（保留前導零）、TWD 單位、PIT 時間分離與交易費用假設 |
| [EXP001C_RESEARCH.md](../../docs/experiments/EXP001C_RESEARCH.md) | 重用 `canonicalize_for_ranking(zero_eps=1e-12)`、七層零前視樣本遮罩、分組加總恆等式、評估日基準對齊、交易日曆感知滾動指標與排除原因統計 |
| [EXP002A_1_TRI_SEGMENTS.md](../../docs/experiments/EXP002A_1_TRI_SEGMENTS.md) | 重用 `tri_segment_id` 與 `compute_tri_window_return()`，禁止跨越減資／現增／合併斷鏈 |
| [EXP002A_4_RESOLUTION.md](../../docs/audit/EXP002A_4_RESOLUTION.md) | 重用 `_series_to_utc_ns()` UTC 奈秒 PIT 守衛、PIT-first 去重與同名長停牌橋接（`A_TOP200_STRICT` 經實測 `16,800/16,800` 精確吻合） |
| [EXP002A_4B_TERMINAL_SPEC.md](../../docs/audit/EXP002A_4B_TERMINAL_SPEC.md) | 重用 `TERMINAL-001` Open-to-Open 契約、`TERMINAL-002` append-only 修訂模式與 7 大終止事件狀態機（註：若採 Universe C 需將 `2887I` 類後繼股檢查與下市證據擴展至 Universe C） |
| [EXP002A_6_COVERAGE.md](../../docs/experiments/EXP002A_6_COVERAGE.md) | 重用 `CoverageStatus.COMPLETE` 覆蓋閘門；在 Session A/B 完成審計前，**不執行**正式報酬計算 |

---

## 3. 族群宇宙（Group Universe）量化比較

透過 [analyze_preparation.py](analyze_preparation.py) 執行單次全市場 `build_historical_universe()`（`2018-12 .. 2025-11` 共 `84` 個選股月，對應 `2019-01 .. 2025-12` 持有月；**絕不套用靜態 961 檔歷史聯集**），實測比較 5 種宇宙定義 × 3 種最小族群規模（`3 / 5 / 10`）。完整數據見 [group_universe_comparison.csv](group_universe_comparison.csv)。

> **資料狀態警示**：下列 L1 產業分組數與集中度係使用本地 **`NON_PIT_SNAPSHOT_PROXY_FOR_STRUCTURAL_DIAGNOSTICS_ONLY`** 計算，僅供評估宇宙篩選對族群規模、覆蓋率與單股集中度之**結構性影響**，**不得**作為正式報酬或策略結論。

### 3.1 五大宇宙結構比較總表（`min_group_size = 5` 重點節錄）

| Universe ID | 定義 | 每月檔數 (min/med/max) | 84 月聯集 (vs Top200) | TPEx 占比中位 | 成交值覆蓋率 | 月單邊換手率 | 合格 L1 族群數 (min/med/max) | 涵蓋股票比 | `<=5` 檔小族群比 | Top-1 成交值占比中位 (`>50%` 族群數) | Pre-2026 下市股保留數 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **`A_TOP200_STRICT`** | 月頻 Top 200（`P>=10, TO>=50M, 0 susp`） | `200 / 200.0 / 200` | `961` (`+0`) | `24.50%` | `81.62%` | `20.00%` | **`7 / 10.0 / 13`** | `85.00%` | `9.55%` | `0.2389` (`0.0`) | `20` |
| **`B_ELIGIBLE_ORDINARY`** | 全體合格普通股（`age>=252d`, 無上限） | `1,498 / 1,628.0 / 1,736` | `1,925` (`+964`) | `43.28%` | `100.00%` | `2.49%` | **`32 / 33.0 / 33`** | `99.31%` | `3.03%` | `0.3014` (`7.0`) | `84` |
| **`C1_BROAD_LIQ_10M`** | 寬流動性（`P>=10, TO>=10M, traded>=18`） | `556 / 914.5 / 1,236` | `1,785` (`+824`) | `34.61%` | `99.05%` | `9.87%` | **`23 / 29.0 / 32`** | `98.16%` | `4.10%` | `0.2933` (`5.0`) | `55` |
| **`C2_BROAD_LIQ_20M`** | 中寬流動性（`P>=10, TO>=20M, traded>=18`） | `428 / 735.0 / 1,052` | `1,700` (`+739`) | `32.28%` | `98.23%` | `11.73%` | **`21 / 27.0 / 31`** | `96.58%` | `4.17%` | `0.2812` (`3.5`) | `49` |
| **`C3_BROAD_LIQ_50M_UNCAPPED`** | 高流動性不限 200（`P>=10, TO>=50M, 0 susp`） | `288 / 530.0 / 803` | `1,510` (`+549`) | `29.55%` | `95.75%` | `14.02%` | **`13 / 21.5 / 26`** | `93.44%` | `8.70%` | `0.2666` (`2.0`) | `37` |

*(註：`C3` 與 `C2` 雖採用不同停牌規則，但實測 `C3 \ C2` 為 **`0` stock-months**，即 `C3 ⊂ C2 ⊂ C1 ⊂ B`。另 `A_TOP200_STRICT` 已通過與 EXP002A.4 `monthly_universe_strict.parquet` 100% 精確對帳：`16,800 / 16,800` 列零差異。)*

### 3.2 Top 200 早期辨識盲點量化證據（New Top-200 Entrants Early Capture）

統計 83 次月度轉換中全部 **`3,302` 筆「新擠入 Top 200」的股票-月份事件**，檢驗各宇宙在**該股進入 Top 200 之前 1、3、6 個月**是否早已將其納入觀測：

| Universe ID | 提前 1 個月已納入 (`t-1`) | 提前 3 個月已納入 (`t-3`) | 提前 6 個月已納入 (`t-6`) |
|---|---:|---:|---:|
| **`A_TOP200_STRICT`** | `0.00%`（0 / 3,302） | `29.39%`（956 / 3,253） | `30.12%`（949 / 3,151） |
| **`C3_BROAD_LIQ_50M_UNCAPPED`** | `87.52%`（2,890 / 3,302） | `78.02%`（2,538 / 3,253） | `70.20%`（2,212 / 3,151） |
| **`C2_BROAD_LIQ_20M`** | **`95.03%`**（3,138 / 3,302） | **`88.26%`**（2,871 / 3,253） | **`81.82%`**（2,578 / 3,151） |
| **`C1_BROAD_LIQ_10M`** | **`96.46%`**（3,185 / 3,302） | **`92.10%`**（2,996 / 3,253） | **`87.72%`**（2,764 / 3,151） |
| **`B_ELIGIBLE_ORDINARY`** | `98.21%`（3,243 / 3,302） | `98.49%`（3,204 / 3,253） | `97.87%`（3,084 / 3,151） |

**核心判讀**：`A_TOP200_STRICT` 嚴重排除了尚未爆發之中小型領先股（且僅能形成中位 `10` 個族群，`min=10` 更崩跌至 `6` 個，導致跨族群 Rank IC 樣本嚴重不足）；`B_ELIGIBLE_ORDINARY` 雖覆蓋最廣但包含大量日均成交值 `<100` 萬的殭屍股，可交易性差且雜訊高。**`C1_BROAD_LIQ_10M`** 僅用全市場 **`99.05%`** 的流動性即提前 3 個月捕獲 **`92.10%`** 的未來 Top-200 新星，同時維持中位 **`29.0` 個**合格 L1 族群（`min_group_size = 5`），是最適合早期族群偵測的主宇宙；`C2_BROAD_LIQ_20M` 與 `A_TOP200_STRICT` 則適合作為「大容量／機構可交易性對照基準」。

### 3.3 Minimum Group Size (`3 / 5 / 10`) 與四類結構風險分析

| 結構風險 | 量化實證 | 緩解設計（EXP003B 必須內建） |
|---|---|---|
| **小型族群（`min_group_size` 敏感度）** | `C1` 在 `min=3` 時有 `13.56%` 族群 `<=5` 檔（單股波動干擾大）；`min=5` 僅 `4.10%` 且維持 `29` 組（覆蓋 `98.16%` 股票）；`min=10` 降至 `22` 組（丟失綠能／數位雲端／居家／貿易／電纜等中小型族群） | 預設採用 **`min_group_size = 5`**，並強制輸出 `3` 與 `10` 作為穩健性敏感度表格 |
| **單一大型權值股主導** | 在 `C1` 中共有 **`7` 個 L1 產業**之 Top-1 成分股中位數占全組 20 日成交值 **`> 50%`**：`玻璃陶瓷`（`1802`: `82.7%`）、`油電燃氣業`（`6505`: `79.9%`）、`水泥工業`（`1101`: `66.1%`）、`文化創意業`（`3293`: `63.9%`）、`食品工業`（`1216`: `57.8%`）、`電器電纜`（`1605`: `55.4%`）、`貿易百貨`（`2912`: `51.4%`） | 1) 主因子計算採 **Equal-Weight (`EW`)** 並與 **Median (`MED`)** 對照；2) 成交值加權強制設上限 **`w_max = 0.25` (`CTW`)**；3) 搭配廣度指標 `BREADTH_OUTPERFORM_MARKET` 排除單股假強勢 |
| **流動性不足與高衝擊成本** | `B_ELIGIBLE_ORDINARY` 中位數比 `C1` 多出 **`713.5` 檔**（`1,628 - 914.5`），但這 713.5 檔合計僅貢獻全市場 **`0.95%`** 成交金額 | 正式可交易策略與主評估嚴守 `C1_BROAD_LIQ_10M`（`>=1,000 萬 TWD/日`）或 `C2_BROAD_LIQ_20M`（`>=2,000 萬 TWD/日`），禁止將 `B` 的低流動性等權報酬直接宣稱為可執行績效 |
| **主題重疊（L2/L3）** | 未來若導入 L2/L3 一對多分類，單一科技股（如 AI 伺服器兼半導體零組件）可能同時觸發 3–5 個主題警示，造成假性分散與重複計數 | 評估時必報 Jaccard 重疊矩陣、**`TURNOVER_SHARE` 不得加總至 100%**、組合層級去重複（deduplicated stock weights）並控制個股與底層產業曝險上限 |

**宇宙擴張之 Stage B 資料成本代價**：由既有 Top 200 聯集（`961` 檔）擴張至 `C1_BROAD_LIQ_10M`（`1,785` 檔）須額外補抓 **`+824` 檔** 之 Stage B 公司行動與終端事件查核（`C2` 則為 **`+739` 檔**、`B` 為 **`+964` 檔**）。依目前 FinMind 配額速率，需在 Session A 完成既定 `961+` 佇列後另立增量批次排程。

---

## 4. 基準比較與實驗設計（Baseline Research Plan）

所有模型共用**完全相同**的 PIT 宇宙、PIT L1 分類、有效評估日期遮罩、交易成本與 `T+1 open -> T+1+H open` 標籤（**嚴禁預設複合因子一定優於單因子**）：

| 模型 ID | 定義 | 檢驗目的 |
|---|---|---|
| **M0: `RANDOM_BASELINE`** | 固定 seed（如 1,000 次蒙地卡羅）於當日有效族群隨機抽取 Top-K | 建立零資訊下界，量化 Precision@K、Hit Rate、FPR 與雜訊分布 |
| **M1: `SIMPLE_RS_20D`** | 僅依 `RS_20D` 降序排序 | 傳統產業動能基線（確認早期偵測是否優於「追最強」） |
| **M2: `RS_ACCEL_ONLY`** | 僅依 `RS_ACCELERATION_5D`（搭配 `RS_RANK_IMPROVEMENT_5D` 診斷）排序 | 檢驗動能二階加速單獨預測力 |
| **M3: `BREADTH_ONLY`** | 僅依 `BREADTH_CHANGE_5D`（或等權廣度子集 `ABOVE_MA20` + `OUTPERFORM_MARKET` + `CHANGE_5D`）排序 | 檢驗市場廣度擴張單獨預測力 |
| **M4: `TURNOVER_SURGE_ONLY`** | 僅依 `TURNOVER_SURGE_5D_60D` 排序 | 檢驗資金湧入屬於早期啟動還是過熱反轉 |
| **M5: `EQUAL_WEIGHT_COMPOSITE`** | 四大面向（RS 加速、廣度擴張、成交值湧入、領漲擴散／共振）各維度先做當日 `PctRank`，再等權平均 | 零自由度複合基線；若無法在 Walk-Forward 樣本外勝過最佳單因子 M1–M4，則應捨棄複雜化 |
| **M6: `WEIGHTED_COMPOSITE_WF`** | 僅在訓練折內以 Ridge / IC-weighting / Rank-LR 學習非負權重（受 L2 正則化與單維度權重上限約束），凍結套用至測試折 | 檢驗資料驅動權重相較等權 M5 是否具真實樣本外增益（防過擬合） |

---

## 5. 資料切分、Walk-Forward、市場情境與多重檢定控制

### 5.1 嚴格時間切分（Zero 2026 Leakage）
- **`2017-01-03 .. 2018-12-31`（Warm-up，`493` 交易日）**：僅用於滿足 252 日上市年資、60–81 日因子回溯窗口與滾動殘差 Beta 估計；**不計入正式績效統計**。
- **`2019-01-02 .. 2025-12-31`（Formal Research，`1,701` 交易日）**：正式研究、Walk-Forward 交叉驗證、市場情境切分與統計顯著性檢定。
- **`2026-01-01+`（Untouched Holdout）**：**完全封存**；禁止於 EXP003A、EXP003B 任何特徵設計、門檻調整、因子篩選或模型選擇階段讀取 2026 行情或 2026 公告。

### 5.2 Expanding Walk-Forward 驗證折
| Fold | 訓練／校準視窗（凍結門檻與權重） | 樣本外驗證視窗（Strict OOS） | 涵蓋關鍵市場環境 |
|---:|---|---|---|
| 1 | `2019–2021`（3 年） | **`2022`** | 升息空頭、估值壓縮 |
| 2 | `2019–2022`（4 年） | **`2023`** | 震盪復甦 + **2023-07-03 L1 改制斷點** + AI 初起 |
| 3 | `2019–2023`（5 年） | **`2024`** | 半導體權值主升、中小型輪動分化 |
| 4 | `2019–2024`（6 年） | **`2025`** | 跨年度風格切換、終端併購事件驗證 |

### 5.3 市場情境切分（Market Regime Analysis）
所有情境標籤皆須嚴格使用截至 $T$ 收盤可知之因果指標，分開彙報績效與 IC：
1. **趨勢情境**：`MKT_UNIVERSE_EW` 高於 vs 低於其 60 日／120 日均線（Risk-On vs Risk-Off）。
2. **波動情境**：同母體 20 日實現年化波動率高於 vs 低於過去 252 日中位數（高波動 vs 低波動）。
3. **集中度／風格情境**：`0050`（大型權值）相對 `MKT_UNIVERSE_EW` 之 20 日超額報酬（權值主導 vs 中小型百花齊放）。
4. **制度斷點切分**：`Pre-Break (2019-01..2023-06)` vs `Post-Break (2023-07..2025-12)`。

### 5.4 多重檢定控制（Multiple Testing Control）
因同時檢驗 16 因子 × 3 持有期（5/10/20D）× 3 聚合（EW/CTW/MED）× 7 模型，**未修正之 `p < 0.05` 極易產生大量偽陽性發現**：
1. **事前假說預算（Pre-registered Primary Family）**：主檢定族限定於事先指定之核心假說（例：`EW` 主口徑、主宇宙 `C1_BROAD_LIQ_10M`、`min_group_size = 5`、`H = 10D` / `20D`），其餘組合一律標註 `EXPLORATORY_SENSITIVITY`。
2. **FDR 與 FWER 修正**：主檢定族全面計算 **Benjamini-Hochberg FDR（$q = 0.05$）** 與較保守之 **Holm-Bonferroni** 調整後 p-value（底層原始 p-value 皆由 Newey-West HAC t-stat 產生）。
3. **資料探勘修正**：在比較多個候選策略（M0–M6）時，報告 **Deflated Sharpe Ratio (DSR)** 及/或 **Hansen's SPA Test**（相對 M0 / M1 基線），誠實揭露試驗總數 $N_{\text{trials}}$。
4. **跨年度一致性**：要求主結論不得由單一異常年份（如 2020 或 2024）貢獻超過 50% 之累積超額報酬。

---

## 6. 未來實作路線圖、主要缺口與研究風險

### 6.1 分階段實作建議
1. **等待 Session A/B 完成**：取得經獨立審計通過之 Stage B 公司行動覆蓋與 `EXP002A.4B` 終端結算驗證。
2. **EXP003B-prep（低成本探測，約 2–4 人日）**：
   - 執行 `MOPS t21sc03` 3-樣本點探測（`2019-01`, `2023-06`, `2023-08`），通過後重建 `2017–2025` PIT L1 `membership_revisions.parquet` 並補齊 19 檔轉板股與 295 檔 pre-2026 下市股標籤。
   - 若決定採 `C1_BROAD_LIQ_10M`（`1,785` 檔）作為主宇宙，排程增量補抓額外 **`+824` 檔** Stage B 公司行動（避免在未覆蓋標的上計算假報酬）。
3. **EXP003B（L1 早期領先偵測實證研究）**：
   - 嚴格以本規範之 `EXP003A_FACTOR_SPEC.md` 與 `EXP003A_EVALUATION_SPEC.md` 實作隔離引擎，跑完 M0–M6 基準比較與 4 折 Walk-Forward（仍不碰 2026 Holdout）。
4. **L2 / L3 長期建設（平行但不阻塞 L1）**：
   - 評估 TEJ 授權是否划算以解鎖 L2；同步啟動每日 L3 概念／主題快照前瞻歸檔（累積未來真實無偏 OOS 樣本）。

### 6.2 核心研究風險
- **統計檢定力不足風險**：L1 有效族群數僅 `29` 組（`C1`, `min=5`），且 7 年研究期對 `H=20D` 僅約 `85` 個非重疊橫斷面期數，容易難以跨過多重檢定顯著門檻。
- **制度斷點風險**：`2023-07-03` 改制造成 4 個新經濟類缺乏 2023 前歷史，跨期可比性受限。
- **交易成本侵蝕風險**：若領先族群換手頻繁（如每 5 日輪替），台股單邊滑價與證交稅（來回 `~0.57%–0.65%`）極易吞噬毛超額報酬。
- **存活者與回填殘餘風險**：`2017–2020` 有 `30` 檔缺 `security_master` 之 TPEx 下市股及 `107` 檔缺產業之 TWSE 下市股，若在 L1 重建時仍未能全數映射，必須揭露敏感度區間（最差/中性情境）。

---

## 7. 最終就緒判定（Final Readiness Verdicts）

| 評估維度 | 最終判定 | 判定依據與前置解除條件（Exit Criteria） |
|---|---|---|
| **Official industry (L1) research readiness** | **`CONDITIONAL GO`** | 設計與架構就緒，但存在兩項**硬性前置阻塞**：(1) 須先完成 2017–2025 **PIT L1 `membership_revisions.parquet`**（透過 `MOPS t21sc03` 探測與 TWSE/TPEx 官方公告重建，修復 `5,893`/`372` 筆回填污染、`19` 檔轉板 `UNKNOWN` 與下市股）；(2) 須等待 Session A/B 完成 **Stage B 公司行動獨立審計與分段 TRI**（若選用主宇宙 `C1_BROAD_LIQ_10M`，須額外補抓 `+824` 檔覆蓋並通過 `EXP002A.4B` 終端檢查）。 |
| **Sub-industry (L2) research readiness** | **`NO-GO`** | 本地覆蓋率 **`0%`**。免費來源 `ic.tpex.org.tw` 為具嚴重存活者偏差之現況快照（無歷史 PIT 版本軌跡）；歷史財報附註萃取成本高昂；目前亦無 TEJ 等商業 PIT 授權。在取得合法 PIT 次產業來源前禁止啟動回測。 |
| **Market theme (L3) research readiness** | **`NO-GO`** | 本地覆蓋率 **`0%`**。公開概念股清單普遍具極高後視偏差、倖存者偏差與授權限制；禁止將 2023–2026 主題倒推回填至 2019–2025。建議僅啟動前瞻每日快照存檔供未來 OOS 研究。 |
| **Early detection research readiness** | **`CONDITIONAL GO`** | 研究方法論、16 項因子契約、因果三態分類（A/B/C）、防後視延遲評估框架、Walk-Forward 切分與多重檢定控制皆已完成規格化。**範圍限定優先於 L1 Official Industry 推進**；須待上述 L1 PIT 分類表與 Stage B 公司行動／TRI 審計條件全數解除後方得啟動正式實證回測（EXP003B）。 |
