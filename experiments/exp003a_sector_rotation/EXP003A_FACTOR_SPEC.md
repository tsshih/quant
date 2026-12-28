# EXP003A — Factor Specification & Data Contracts

- **文件狀態**：數學定義與資料契約規範（研究準備階段 — **未實作正式因子引擎**）
- **隔離目錄**：`experiments/exp003a_sector_rotation/`
- **對齊既有契約**：
  - [EXP001C_RESEARCH.md](../../docs/experiments/EXP001C_RESEARCH.md)（`canonicalize_for_ranking(zero_eps=1e-12)`、七層樣本遮罩、零前視規則）
  - [EXP002A_1_TRI_SEGMENTS.md](../../docs/experiments/EXP002A_1_TRI_SEGMENTS.md)（`tri_segment_id` 分段連續性契約）
  - [EXP002A_4B_TERMINAL_SPEC.md](../../docs/audit/EXP002A_4B_TERMINAL_SPEC.md)（`TERMINAL-001` Open-to-Open 前瞻報酬與 7 狀態機）
  - [DATA_COVERAGE.md](../../docs/data/DATA_COVERAGE.md)（`CoverageStatus.COMPLETE` 與 `covers_interval()`）

---

## 1. 全域資料契約與防呆禁令（Global Guardrails）

所有族群因子計算在時間點 $T$（`as_of = T 18:00:00+08:00`，僅讀取 $T$ 日收盤前已知資料）必須強制遵守：

1. **禁止使用未來成分股（Strict PIT Membership）**：
   族群 $g$ 於時間 $T$ 之成分集合 $G_{g}(T) = U(T) \cap M_{g}(T)$ 嚴格由當下 PIT 宇宙 $U(T)$（例：`C1_BROAD_LIQ_10M`）與雙時間軸 PIT 分類表 $M_g(T)$（[EXP003A_CLASSIFICATION_SPEC.md](EXP003A_CLASSIFICATION_SPEC.md) §3.2）決定。計算 $T$ 日過去 $L$ 日回溯窗口指標時，預設**固定使用決策日 $T$ 當下已知之成員集合 $G_g(T)$**（避免混入未來成員），同時對於具高換手風險之指標標註成分持續率。
2. **禁止錯誤跨越 TRI segment（Segment Continuity）**：
   任何個股 $i$ 之 $L$ 日總報酬 $R_{i, t-L \to t}$ 必須重用 `twquant.data.adjustments.compute_tri_window_return()` 規則：
   $$\text{valid}(i, t-L, t) \iff \text{tri\_segment\_id}_{i,t} = \text{tri\_segment\_id}_{i,t-L} \ge 0 \ \land\ \text{covers\_interval}(i, (t-L, t])$$
   任一端點或期間內跨段（減資、現增、合併等不支援事件）或停牌缺價時，**嚴格回傳 `NaN`（`CROSS_SEGMENT_DISCONTINUITY`）**，絕不前向填補或跨段相除。
3. **禁止使用未驗證公司行動計算正式報酬**：
   僅允許 `CoverageStatus.COMPLETE`（`data/exp002a_stage_b` 並經 Session B 獨立審計通過）之公司行動參與 TRI 建構。尚未取得或未通過審計之標的標記 `UNVERIFIED_CORPORATE_ACTIONS`，強制排除。
4. **有效樣本覆蓋率門檻（Minimum Effective Coverage Guard）**：
   對族群 $g$、因子 $f$、日期 $t$：令有效成分數為 $n^{\text{valid}}_{g,f,t}$，定義門檻：
   $$n^{\text{valid}}_{g,f,t} \ge \text{min\_group\_size}\ (\text{預設 } 5) \quad \text{且} \quad \frac{n^{\text{valid}}_{g,f,t}}{|G_g(t)|} \ge 0.70$$
   未達標者輸出 `NaN` 並記錄排除碼（`GROUP_TOO_SMALL` / `INSUFFICIENT_VALID_CONSTITUENTS`），禁止以單一或極少數倖存有效股代表全族群。
5. **浮點排名一致性**：橫斷面百分位排名（`PctRank`）與 Spearman IC 一律沿用 EXP001C 之 `canonicalize_for_ranking(values, zero_eps=1e-12)`，排名同值取平均，降序同分按 `group_id` 升序。
6. **L1 結構斷點暖機保護**：如 `2023-07-03` 新設產業（`綠能環保`、`數位雲端`、`運動休閒`、`居家生活`），在該族群首次有效成立滿 $L$ 日（含 MA/Surge 緩衝）前，所有需要 $L$ 日歷史之因子輸出 `NaN`（`GROUP_INSUFFICIENT_HISTORY`）。

---

## 2. 三種族群報酬聚合方法比較（Group Return Aggregators）

對族群 $g$ 內有效成分集合 $S_{g,t}$，於單日 $t$（收盤對收盤 TRI 日報酬 $r_{i,t}^{\text{TRI}} = \text{TRI}_{i,t} / \text{TRI}_{i,t-1} - 1$，同段有效）定義三種聚合方式：

| 方法 | 單日報酬公式 $R_{g,t}$ | 優點 | 缺點與風險 | 本研究角色 |
|---|---|---|---|---|
| **1. Equal-Weight（等權重 `EW`）** | $R^{\text{EW}}_{g,t} = \dfrac{1}{|S_{g,t}|} \sum_{i \in S_{g,t}} r_{i,t}^{\text{TRI}}$ | 抗大型權值股綁架；對中小型擴散與早期輪動最敏感；低計算誤差 | 易受極小型波動股影響；資金容量低於成交值加權 | **主要因子計算口徑**（早期族群辨識與廣度一致） |
| **2. Capped Turnover-Weighted（上限成交值加權 `CTW`）** | 以**落後一日**（$t-1$）之 20 日均成交值 $\overline{\text{TO}}_{i,t-1}^{(20)}$ 為原始權重，執行迭代上限投影（`iterative water-filling cap`）確保 $w_{i,t} \le w_{\max} = 0.25$ 且 $\sum_i w_{i,t} = 1$（註：若 $|S_{g,t}| < 4$，改以 $w_{\max} = \max(0.25, 1/|S_{g,t}|)$ 或等權）；$R^{\text{CTW}}_{g,t} = \sum_{i \in S_{g,t}} w_{i,t} r_{i,t}^{\text{TRI}}$ | 兼顧流動性與可交易容量；使用落後 `t-1` 成交值消除當期內生性；顯著抑止 `1802`（玻璃陶瓷 82.7%）、`6505`（油電燃氣 79.9%）、`1101`（水泥 66.1%）單股主導 | 權重每日變動導致隱含再平衡換手略高；小族群（$n=4..6$）時上限 25% 仍偏集中 | **主要可交易基準與容量敏感度對照** |
| **3. Median Constituent Return（中位數報酬 `MED`）** | $R^{\text{MED}}_{g,t} = \operatorname{median}_{i \in S_{g,t}} \left( r_{i,t}^{\text{TRI}} \right)$ | 對單一個股漲跌停、極端併購溢價或異常雜訊最具穩健性（50% breakdown point） | 不可直接對應可交易投組（non-investable）；當少數領先股先起漲時反應略慢 | **穩健性診斷口徑**（區分「齊漲」vs「少數妖股拉抬」） |

> **重要區隔（Factor Index vs Tradable Forward Label）**：
> - **回溯因子視窗（$T-L \to T$）**：使用每日鏈式更新之 PIT 族群報酬指數 $I_{g,t} = I_{g,t-1} (1 + R_{g,t})$（或同段固定 $G_g(T)$ 之成員累積報酬），嚴禁前瞻。
> - **前瞻可交易標籤（$T+1\text{ open} \to T+1+H\text{ open}$）**：**嚴格固定決策日 $T$ 所選定之成分籃子與目標權重**（`EW` 或 `CTW`），以 [EXP002A_4B_TERMINAL_SPEC.md](../../docs/audit/EXP002A_4B_TERMINAL_SPEC.md) 的開盤對開盤買進持有報酬加總計算，**絕不在持有期內偷看或替換成未來新入選成分股**，並明確處理併購／下市／停牌 7 大狀態。

---

## 3. 市場基準定義（Market Benchmark）

為計算超額報酬與相對強度 $\text{RS}$，必須區分兩種經濟意義截然不同的基準：

1. **主要基準 `MKT_UNIVERSE_EW`（同母體等權 TRI）與 `MKT_UNIVERSE_CTW`（同母體上限成交值加權 TRI）**：
   - 在 Universe C（如 `C1_BROAD_LIQ_10M`）上計算，**排除台積電（`2330`）在市值加權基準中占約 50%+ 造成的結構性扭曲**（若用 `0050` 當基準，當 `2330` 大漲時所有非半導體產業會同步呈現虛假負超額報酬，而半導體相對 `0050` 的差異亦大幅縮小）。
2. **次要可交易基準 `BENCH_0050_TRI`（`0050` 含息報酬指數）**：
   - 嚴格與 [EXP001C_RESEARCH.md](../../docs/experiments/EXP001C_RESEARCH.md) 對齊，僅用於報告最終投組「相較直接買進持有大盤 ETF `0050` 之可交易超額報酬」。
   - （選配交叉核對：本地 `twse_mi_index` 已含發行量加權報酬指數 `TAIEX_TRI`，可作 TWSE 全市場參考。）

---

## 4. 十六項族群因子數學定義與資料契約

下列所有符號均於交易日曆索引 $t$ 上計算（僅使用截至 $t$ 收盤已知資訊）；`lookback` 單位皆為**官方市場交易日**；`Δ` 表示同交易日曆索引相減（**不跨越空白斷層**）。

### 4.1 相對強度與加速度因子（Relative Strength & Acceleration）

| 因子 ID | Lookback（交易日） | 數學定義 | `higher_is_better` | 邊界與缺值處置 |
|---|---:|---|:---:|---|
| **`RS_5D`** | $5+1=6$ | $\text{RS}_{g,t}^{(5)} = \left(\dfrac{I_{g,t}}{I_{g,t-5}} - 1\right) - \left(\dfrac{I_{m,t}}{I_{m,t-5}} - 1\right)$ | `True` | 需族群鏈式指數 $I_g$ 與基準 $I_m$ 期間內每日覆蓋達標（$\ge 70\%$ 且 $\ge n_{\min}$）；否則 `NaN` |
| **`RS_10D`** | $10+1=11$ | $\text{RS}_{g,t}^{(10)} = \left(\dfrac{I_{g,t}}{I_{g,t-10}} - 1\right) - \left(\dfrac{I_{m,t}}{I_{m,t-10}} - 1\right)$ | `True` | 同上 |
| **`RS_20D`** | $20+1=21$ | $\text{RS}_{g,t}^{(20)} = \left(\dfrac{I_{g,t}}{I_{g,t-20}} - 1\right) - \left(\dfrac{I_{m,t}}{I_{m,t-20}} - 1\right)$ | `True` | 同上 |
| **`RS_60D`** | $60+1=61$ | $\text{RS}_{g,t}^{(60)} = \left(\dfrac{I_{g,t}}{I_{g,t-60}} - 1\right) - \left(\dfrac{I_{m,t}}{I_{m,t-60}} - 1\right)$ | `True` | 同上；`2023-07-03` 新產業在滿 61 個交易日前為 `NaN` |
| **`RS_ACCELERATION_5D`** | $20+1=21$ | **主定義（短長斜率差）**：$\text{RS\_ACC}_{g,t}^{(5)} = \text{RS}_{g,t}^{(5)} - \dfrac{5}{20}\text{RS}_{g,t}^{(20)}$<br>*敏感度診斷定義*：$\text{RS}_{g,t}^{(20)} - \text{RS}_{g,t-5}^{(20)}$（需 26 日） | `True` | 捕捉相對強度二階導數（剛開始轉強 > 鈍化強勢）；兩項任一 `NaN` 則輸出 `NaN` |
| **`RS_RANK_IMPROVEMENT_5D`** | $25+1=26$ | $\text{RS\_RANK\_IMP}_{g,t}^{(5)} = \text{PctRank}_t\big(\text{RS}_{\cdot,t}^{(20)}\big)_g - \text{PctRank}_{t-5}\big(\text{RS}_{\cdot,t-5}^{(20)}\big)_g$，其中 $\text{PctRank} \in [0, 1]$ | `True` | 僅在 $t$ 與 $t-5$ 皆有 $\ge 10$ 個有效族群時計算（採 `canonicalize_for_ranking(zero_eps=1e-12)`）；**嚴格使用 $t$ 與 $t-5$ 各自當時的橫斷面有效族群集**（零前視） |

### 4.2 市場廣度因子（Market Breadth — 一律使用同區段 `TRI`，禁止用未還原收盤價）

設 $S_{g,t}^{(L)}$ 為於 $[t-L+1, t]$（或對應報酬窗口）具連續同一非負 `tri_segment_id` 與 `COMPLETE` 公司行動覆蓋之成分股集合。

| 因子 ID | Lookback | 數學定義 | `higher_is_better` | 邊界與缺值處置 |
|---|---:|---|:---:|---|
| **`BREADTH_ABOVE_MA20`** | $20$ | $\dfrac{1}{|S_{g,t}^{(20)}|} \sum_{i \in S_{g,t}^{(20)}} \mathbb{I}\!\left(\text{TRI}_{i,t} > \dfrac{1}{20}\sum_{k=0}^{19}\text{TRI}_{i,t-k}\right)$ | `True` | 嚴禁以未還原 `close` 取代 `TRI`（避免除息日誤判跌破月線）；嚴禁跨越 `tri_segment_id` 計算均線；數值範圍 `[0, 1]` |
| **`BREADTH_ABOVE_MA60`** | $60$ | $\dfrac{1}{|S_{g,t}^{(60)}|} \sum_{i \in S_{g,t}^{(60)}} \mathbb{I}\!\left(\text{TRI}_{i,t} > \dfrac{1}{60}\sum_{k=0}^{59}\text{TRI}_{i,t-k}\right)$ | `True` | 同上，窗口 60 個官方交易日 |
| **`BREADTH_NEW_HIGH_20D`** | $20$ | $\dfrac{1}{|S_{g,t}^{(20)}|} \sum_{i \in S_{g,t}^{(20)}} \mathbb{I}\!\left(\text{TRI}_{i,t} \ge \max_{0 \le k \le 19}\text{TRI}_{i,t-k}\right)$ | `True` | 若成分股近 20 日內全部價格完全平盤（常數序列），改用嚴格條件 `>` 或標註 `FLAT_PRICE_NO_BREAKOUT`（預設採 $\text{TRI}_{i,t} > \max_{1 \le k \le 19}\text{TRI}_{i,t-k}$ 以避免平盤假新高） |
| **`BREADTH_OUTPERFORM_MARKET`** | $20+1=21$ | $\dfrac{1}{|S_{g,t}^{(20)}|} \sum_{i \in S_{g,t}^{(20)}} \mathbb{I}\!\left(R_{i,t-20\to t}^{\text{TRI}} > R_{m,t-20\to t}^{\text{TRI}}\right)$<br>*診斷變體*：5D 版本 $R_{i,t-5\to t}^{\text{TRI}} > R_{m,t-5\to t}^{\text{TRI}}$ | `True` | 衡量族群內有多少比例的個股真正跑贏市場基準，有效識別「僅靠單一權值股撐盤」的假強勢 |
| **`BREADTH_CHANGE_5D`** | $25$ | $\text{BREADTH\_ABOVE\_MA20}_{g,t} - \text{BREADTH\_ABOVE\_MA20}_{g,t-5}$ | `True` | 兩時點均需通過最小有效覆蓋率門檻；數值範圍 `[-1, 1]` |

### 4.3 成交值集中度與資金輪動因子（Turnover Concentration & Surge）

設 $\text{TO}_{i,\tau}$ 為個股 $i$ 於交易日 $\tau$ 之原始 TWD 成交金額（`confirmed SUSPENDED` 視為 `0.0`，`UNKNOWN` 缺失則排除且當日總母體同步一致性處理）。

| 因子 ID | Lookback | 數學定義 | `higher_is_better` | 邊界與缺值處置 |
|---|---:|---|:---:|---|
| **`TURNOVER_SHARE`** | $5$（診斷：$1$） | 單日占比 $s_{g,\tau} = \dfrac{\sum_{i \in G_g(t)} \text{TO}_{i,\tau}}{\sum_{j \in U(t)} \text{TO}_{j,\tau}}$；<br>主指標（5 日平滑）：$\overline{s}_{g,t}^{(5)} = \dfrac{1}{5}\sum_{k=0}^{4} s_{g,t-k}$ | 診斷性（見下註） | L1 族群每日 $\sum_g s_{g,\tau} = 1$（扣除 `UNKNOWN`）；**L2/L3 因一對多主題重疊，禁止強行正規化或相加宣稱 100%**。高水準未必代表未來續漲（過熱擁擠風險），需與 `TURNOVER_SURGE_5D_60D` 與過熱狀態分拆檢驗 |
| **`TURNOVER_SURGE_5D_60D`** | $65$ | 分母採**非重疊**落後 60 日窗口 `[t-64, t-5]`：<br>$\overline{s}_{g,t-5}^{(60)} = \dfrac{1}{60}\sum_{k=5}^{64} s_{g,t-k}$；<br>主定義（超額比率）：$\dfrac{\overline{s}_{g,t}^{(5)}}{\overline{s}_{g,t-5}^{(60)}} - 1$<br>*對數穩健變體*：$\ln\!\left(\dfrac{\overline{s}_{g,t}^{(5)}}{\overline{s}_{g,t-5}^{(60)}}\right)$ | 假說檢定（雙向） | 若分母 $\overline{s}_{g,t-5}^{(60)} \le 10^{-6}$（如極小／極低流動性或新設族群），回傳 `NaN`（`ZERO_OR_TINY_DENOMINATOR`）防止爆炸值。為防單日爆量雜訊，另輸出截尾 `[ -1.0, +5.0 ]` 診斷版 |

### 4.4 族群連動性與領漲擴散因子（Co-movement & Leadership Diffusion）

| 因子 ID | Lookback | 數學定義 | `higher_is_better` | 邊界與缺值處置 |
|---|---:|---|:---:|---|
| **`INTRA_GROUP_CORRELATION`** | $20+1=21$ | 取過去 20 個交易日 `[t-19, t]` 之同段有效日 TRI 報酬 $r_{i,\tau}^{\text{TRI}}$，對每對有效個股 $(i, j)$（$i < j$，共同有效日 $\ge 15$ 且雙方樣本標準差 $> 10^{-10}$）計算 Pearson 相關 $\rho_{ij}$：<br>$\bar{\rho}_{g,t} = \dfrac{2}{m(m-1)} \sum_{i<j} \rho_{ij}$ | `True`（資金同向共振假說） | 需有效配對股數 $m \ge \max(3, \lceil 0.7 |G_g| \rceil)$；大盤系統性崩盤時亦會拉高全市場相關性，故**必須與 `RESIDUAL_CORRELATION` 並列檢驗** |
| **`RESIDUAL_CORRELATION`** | $80+1=81$（前 60 日估 $\beta$，近 20 日算殘差相關） | 在無重疊落後窗口 `[t-79, t-20]` 以 OLS 估計市場模型（$r_{m,\tau}$ 為同母體等權/上限成交值加權日報酬，至少 40 個共同有效日）：<br>$\hat{r}_{i,\tau} = \hat{\alpha}_i + \hat{\beta}_i r_{m,\tau}$；<br>計算 `[t-19, t]` 之殘差 $\varepsilon_{i,\tau} = r_{i,\tau}^{\text{TRI}} - \hat{r}_{i,\tau}$，並取成對 Pearson 平均相關 $\bar{\rho}_{g,t}^{\varepsilon}$ | `True`（剔除大盤 Beta 後之純族群共振） | 若個別股票估計期有效日 $< 40$，退回簡化市場調整殘差 $r_{i,\tau}^{\text{TRI}} - r_{m,\tau}$ 並標記 `BETA_FALLBACK_SIMPLE_EXCESS`。若有效配對數不足則回傳 `NaN` |
| **`LEADERSHIP_DIFFUSION`** | $25+1=26$ | **嚴格因果「領頭羊 → 跟隨者」擴散度**：<br>1. 於**落後時點 $t-5$**，依當時已知之個股 20 日超額報酬 $\text{RS}_{i,t-5}^{(20)}$ 將族群有效成員分為：<br>- 領頭羊 $L_g$：前 $k = \max(1, \lfloor 0.25 |S_{g,t-5}| \rfloor)$ 檔<br>- 跟隨者 $F_g = S_{g,t-5} \setminus L_g$（要求 $|F_g| \ge 3$）<br>2. 計算跟隨者族群之 5 日跑贏市場廣度變化：<br>$\text{DIFF}_{g,t} = \text{BreadthOutperform}_{5D}(F_g, t) - \text{BreadthOutperform}_{5D}(F_g, t-5)$<br>3. 並同時記錄兩個伴隨條件指標（**不靜默混成黑盒**）：<br>- 領頭羊先行強度 `leader_rs20_lag5` $= \overline{\text{RS}}_{L_g, t-5}^{(20)}$<br>- 有效貢獻分散度 `neff_ratio` $= \dfrac{(\sum_i \max(0, r_{i,5D}^{\text{ex}}))^2}{|S_{g,t}| \sum_i (\max(0, r_{i,5D}^{\text{ex}}))^2}$ | `True`（假說：領頭羊強勢後跟隨者開始擴散代表輪動進入主升段） | 需 $|S_{g,t-5}| \ge 4$（確保至少 1 檔領頭羊 + 3 檔跟隨者）。於條件式評估中可檢驗 `leader_rs20_lag5 > 0` 條件下的 `DIFF` 預測力，避免把「全族群跌深反彈」誤判為領漲擴散 |

---

## 5. 標準化與合成因子介面（Normalization & Composite Contract）

- 所有因子單獨保存原始值（`raw_factor_value`）與當日橫斷面標準化值（`score_pct_rank` / `score_zscore`），**絕不覆寫原始經濟單位**。
- **截面標準化**僅在當日同時通過最小覆蓋率門檻之有效族群集合內進行（至少 $N_{\text{groups}} \ge 10$；`A_TOP200_STRICT` 在 `min_group_size=5` 下部分月份僅 `7` 組，故跨族群 IC 與標準化會明確標記低截面警告）。
- 複合因子預設採**等權百分位平均（Equal-Weight Composite）**作為基準，任何權重學習（Weighted Composite）**僅允許在 Walk-Forward 訓練折內擬合**並凍結套用至測試折。

---

## 6. 因子輸出表 Schema（未來 EXP003B 實作介面）

`group_factor_scores.parquet` 欄位契約：
`date (date32)`, `as_of (timestamp[ns, Asia/Taipei])`, `universe_id (str)`, `group_type (str)`, `group_id (str)`, `group_agg_method (EW|CTW|MED)`, `benchmark_id (str)`, `factor_id (str)`, `raw_value (float64)`, `norm_value (float64)`, `n_members_total (int32)`, `n_members_valid (int32)`, `valid_coverage_ratio (float32)`, `is_valid (bool)`, `exclusion_reason (str)`, `tri_schema_version (str)`, `classification_version (str)`, `data_version (str)`.
