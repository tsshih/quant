# EXP003A — Early Detection Evaluation Methodology Specification

- **文件狀態**：提前辨識評估方法論與防後視契約規範（研究準備階段 — **未實作回測或策略最佳化**）
- **隔離目錄**：`experiments/exp003a_sector_rotation/`
- **對齊既有契約**：
  - [EXP001C_RESEARCH.md](../../docs/experiments/EXP001C_RESEARCH.md)（七層樣本契約、零前視分組報酬恆等式、`benchmark_aligned.csv` 對齊基準、交易日曆感知診斷）
  - [EXP002A_4B_TERMINAL_SPEC.md](../../docs/audit/EXP002A_4B_TERMINAL_SPEC.md) Rev 2（`TERMINAL-001` Open-to-Open 前瞻報酬與 7 大終止事件狀態機）
  - [SPEC.md](../../SPEC.md) §8（交易成本、整張／零股與漲跌停鎖死保守假設）

---

## 1. 正式可交易報酬契約（Tradable Return Contract — `TERMINAL-001`）

所有正式策略與提前辨識評估之未來報酬標籤，必須嚴格遵守：

$$\text{Signal} = T\text{ close} \;\longrightarrow\; \text{Entry} = T+1\text{ open} \;\longrightarrow\; \text{Exit} = T+1+H\text{ open}, \quad H \in \{5, 10, 20\}$$

- **硬性規則**：
  1. **嚴禁同收盤成交**（禁止 $T$ close 進場）；**嚴禁**在 $T+1$ 缺價／停牌時順移進場日。
  2. **嚴禁**使用 Close-to-Close TRI 比率（`TRI[T+H]/TRI[T]-1`）取代正式 Open-to-Open 持有期報酬；必須重用 `twquant.data.adjustments.compute_open_to_open_holding_return()`。
  3. **固定決策籃子**：在決策日 $T$ 收盤鎖定族群 $g$ 的當時有效成分集合 $G_g(T)$ 與權重 $w_{i,T}$（`EW` 或落後成交值 `CTW`）。在 $[T+1, T+1+H]$ 期間內**不得引入未來新入選成分股**，亦不得靜默丟棄停牌／併購／下市股。
  4. **終止事件 7 狀態機對齊**：逐筆成分股嚴格套用 `EXP002A.4B` Rev 2 的 `VALID_CONTINUOUS`、`SETTLEMENT_COMPLETED`、`EXIT_UNAVAILABLE_SETTLEMENT_PENDING`、`SUCCESSOR_SECURITY_UNAVAILABLE`、`UNRESOLVED_TERMINAL_VALUE`、`ENTRY_UNAVAILABLE`、`RIGHT_CENSORED`；族群層級若權重 $> 10\%$ 落入未結算或不可得狀態，則該 `(T, g, H)` 前瞻標籤標記 `GROUP_LABEL_INCOMPLETE`（`NaN`），絕不靜默以剩餘存續股重新歸一。
  5. **雙成本口徑並列**：同時報告 **毛報酬（Gross）** 與 **扣費保守淨報酬（Net）**（沿用 `SPEC.md` 預設參數作敏感到基準：手續費 `0.001425 × 0.6`、最低 `20` TWD、賣出證交稅 `0.003`、單邊滑價 `0.0005`；來回交易總成本約 `0.57%–0.65%`）。
  6. **漲跌停鎖死敏感度**：若 $T+1$ 開盤一字漲停鎖死（買進不可成交）或 $T+1+H$ 開盤一字跌停鎖死（賣出不可成交），於診斷欄位加註 `limit_locked_flag` 並另列次一可成交開盤日敏感度對照。

---

## 2. 十二項核心評估指標定義（Evaluation Metrics Matrix）

| # | 指標名稱 | 數學定義 / 統計口徑 | 門檻與顯著性 / 防偏誤規範 |
|---:|---|---|---|
| 1 | **Forward 5/10/20-day Excess Return** | $R^{\text{ex}}_{g,T,H} = R^{\text{o2o}}_{g,T,H} - R^{\text{o2o}}_{m,T,H}$；並列兩種基準：主基準（同母體 `MKT_UNIVERSE_EW`/`CTW`）與次基準（`0050` 含息對齊） | **重疊視窗修正**：每日滾動評估具高度序列相關，必附 **Newey-West HAC t-stat**（lag $= H-1$ 或自動頻寬）及**非重疊 $H$ 日子樣本**（$H$ 組起始偏移均值）交叉驗證 |
| 2 | **Rank IC（橫斷面 Spearman）** | 每日有效族群上計算 $\text{IC}_T = \rho_S\big(\text{canon}(f_{\cdot,T}),\, \text{canon}(R^{\text{ex}}_{\cdot,T,H})\big)$（`zero_eps=1e-12`） | 要求當日有效配對族群數 $N_{\text{groups}} \ge 10$；報告 Mean Rank IC、樣本 Std、未年化 ICIR、正 IC 比例、Newey-West t-stat；低截面日顯式排除並揭露覆蓋損失 |
| 3 | **Top Quantile Spread** | 將當日有效族群依決策日因子值切分 $Q$ 組（`L1` 有效組數 $\approx 25..32$ 時採 $Q=5$；組數 $<20$ 時降為 $Q=3$ 或 `Top 3 vs Bottom 3`），報告 $\overline{R^{\text{ex}}_{\text{Top}} - R^{\text{ex}}_{\text{Bottom}}}$ | 嚴格沿用 **EXP001C 零前視恆等式**：分組歸屬只看 $T$ 日因子值，所有組別共用同一有效日期遮罩，強制驗算 $\overline{Q_K - Q_1} = \overline{Q_K} - \overline{Q_1}$（誤差 $< 10^{-12}$）；另附同步非重疊累積財富曲線 |
| 4 | **Precision@K** | 對每日模型排序前 $K \in \{1, 3, 5\}$ 個族群，定義事後真領導族群集 $\mathcal{L}_{T,H}$（例如 $R^{\text{ex}}_{g,T,H}$ 排名前 $K$ 或 $> +2.0\%$ 且前 20% 強勢）：$\text{Precision@K}_T = \dfrac{|\hat{\mathcal{L}}_{T,K} \cap \mathcal{L}_{T,H}|}{K}$ | 必須明列 $\mathcal{L}_{T,H}$ 門檻並於敏感度報表並列「固定 $K$（top-K overlap）」與「絕對超額報酬門檻（如 $+2\%/10D$）」兩種定義；與隨機基準 $K / N_T$ 比較 |
| 5 | **Recall@K** | $\text{Recall@K}_T = \dfrac{|\hat{\mathcal{L}}_{T,K} \cap \mathcal{L}_{T,H}|}{\max(1, |\mathcal{L}_{T,H}|)}$ | 評估提前辨識系統漏掉多少真正的強勢族群；必須與 Precision@K 與 FPR 成對呈現 |
| 6 | **Hit Rate（勝率）** | $\text{HR}_H = \dfrac{1}{M}\sum_{(T,g)\in\mathcal{A}} \mathbb{I}(R^{\text{ex}}_{g,T,H} > 0)$（對觸發警示或入選 Top-K 之所有事件 $\mathcal{A}$） | 分別報告 **Gross（$>0$）** 與 **Net Cost-Adjusted（扣費後 $>0$）**，另附相較母體基準無條件勝率之 lift |
| 7 | **False Positive Rate（偽陽率 `FPR`）** | $\text{FPR} = \dfrac{\text{FP}}{\text{FP} + \text{TN}}$，其中 $\text{FP}$ 為觸發警示但事後 $R^{\text{ex}}_{g,T,H} \le 0$（或落入後段班／未達門檻），$\text{TN}$ 為未觸發且事後亦非領導者 | 量化「假突破／一日行情」追高風險；另追蹤 **嚴重偽陽率（Severe FPR）**：警示後 $H$ 日內超額報酬 $< -3\%$（10D）或 $-5\%$（20D）的比例 |
| 8 | **Lead Time（領先時間）** | 在事前獨立定義的族群強勢事件（episode，見 §4）中，由**首次合法警示日**至**該波段相對強勢高點日**之交易日數：$\text{LeadTime} = idx(t_{\text{peak}}) - idx(t_{\text{first\_alert}})$ | 區分「提前捉到（LeadTime 正值大、已實現超額占比高）」vs「末段接棒（LeadTime 接近 0 或為負）」；報告中位數與 IQR，嚴禁只報命中事件而忽略未觸發事件 |
| 9 | **Maximum Adverse Excursion (`MAE`)** | 每筆由 $T+1$ open 進場持有 $H$ 日之事件，於 $[T+1, T+1+H]$ 期間內相較進場價之最大盤中／收盤不利偏移：<br>$\text{MAE}_{g,T,H} = \min_{\tau \in [T+1, T+1+H]} \left(\dfrac{I_{g,\tau}^{\text{low/close}}}{I_{g,T+1}^{\text{open}}} - 1\right)$（同時報告絕對報酬 `MAE_abs` 與相對市場基準 `MAE_ex`） | 衡量訊號進場後的套牢痛苦度與洗盤風險，協助評估是否易在停損點被掃出場 |
| 10 | **Signal Persistence（訊號持續度）** | (a) 連續觸發警示交易日數（run length 中位數與 90 分位）；(b) 族群因子橫斷面排名 lag-$k$ 自相關（$k \in \{1, 5, 10, 20\}$ 個**相鄰官方交易日**，嚴禁跨空白斷層平滑） | 區分可實際建倉之穩定趨勢訊號 vs 每日跳動無法交易之雜訊 |
| 11 | **Turnover（換手率）** | (a) **族群層級單邊換手**：$\text{TO}^{\text{grp}}_t = \dfrac{|\hat{\mathcal{L}}_t \setminus \hat{\mathcal{L}}_{t-1}|}{|\hat{\mathcal{L}}_t|}$（連續相鄰再平衡日，排除跨斷層跳躍）；<br>(b) **隱含個股層級單邊換手**：$\text{TO}^{\text{stock}}_t = \dfrac{1}{2}\sum_i |w_{i,t} - w_{i,t-1}^{\text{drift}}|$ | 揭示「族群雖未換組但內部權重劇烈變動」之隱藏交易成本，決定可承受之摩擦上限 |
| 12 | **Coverage（覆蓋率）** | 逐因子、逐持有期、逐狀態報告：(a) 有效評估日數 / 總交易日數；(b) 每日有效族群數（min/median/max）；(c) 覆蓋普通股數與成交值占母體比例；(d) 按排除原因拆解之 `exclusions.csv`（對齊 EXP001C） | 嚴防倖存有效日集中於單一牛市年份造成辛普森悖論 |

---

## 3. 因果三態分類定義（Causal 3-State Leadership Taxonomy）

**核心研究問題**：同一時間高排名的族群，可能處於截然不同的生命週期階段——追高「已經過熱的族群」往往承受高偽陽率與大幅 `MAE`。因此必須在決策日 $T$ 收盤後**僅使用當下已知資訊**，將每個有效族群嚴格互斥分類為以下三種狀態（所有百分位門檻於 Walk-Forward 訓練折內凍結，以下預設值為事前假設起始點）：

| 狀態 | 標籤代碼 | 嚴格因果判定規則（僅依 $T$ 收盤已知資訊） | 經濟意義與預期風險輪廓 |
|---|---|---|---|
| **A. 已經強勢的族群** | **`ALREADY_STRONG`** | 1. $\text{PctRank}_T(\text{RS\_20D}) \ge 0.70$（或同時 $\text{RS\_60D} > 0$ 且 $\text{BREADTH\_ABOVE\_MA60} \ge 0.60$）<br>2. 未觸發 `OVERHEATED_CROWDED`<br>3. 未滿足 `EMERGING_LEADERSHIP` 之「近期自低／中位加速躍升」條件 | 趨勢已成形、市場共識高；動能延續性可能尚存，但剩餘爆發空間低於 B、擁擠風險高於 B |
| **B. 剛開始轉強的族群** | **`EMERGING_LEADERSHIP`** | **同時滿足四項因果條件（早期起漲目標狀態）**：<br>1. **中期基期未過高**：$\text{PctRank}_{T-5}(\text{RS\_20D}) < 0.70$（或 $\text{RS\_60D} \le \text{Q}_{75}(\text{RS\_60D})$）<br>2. **相對強度明確加速**：$\text{RS\_ACCELERATION\_5D} > 0$ 且 $\text{RS\_RANK\_IMPROVEMENT\_5D} \ge +0.15$<br>3. **廣度正在擴張（非單股拉抬）**：$\text{BREADTH\_CHANGE\_5D} > 0$ 且 $\text{BREADTH\_OUTPERFORM\_MARKET}_{5D} \ge 0.50$<br>4. **資金開始回流但尚未過熱**：$\text{TURNOVER\_SURGE\_5D\_60D} > 0$ 且未觸發 `OVERHEATED_CROWDED` | 本研究核心偵測目標：辨識領頭羊點火、跟隨者剛開始擴散、資金初期進駐且尚未擁擠之轉折點 |
| **C. 短期過熱的族群** | **`OVERHEATED_CROWDED`** | 滿足下列任兩項（或單一極端擁擠條件）即優先覆蓋為 C：<br>1. **相對漲幅過度延伸**：$\text{RS\_20D}$ 達歷史滾動 252 日（訓練折內）$\ge 90$ 百分位，**或** $\text{RS\_5D} > 2 \cdot \sigma_{g,60}$<br>2. **資金極度擁擠**：$\text{TURNOVER\_SURGE\_5D\_60D}$ 達滾動 252 日 $\ge 90$ 百分位，**或** `TURNOVER_SHARE` 創 60 日新高且單股成交值集中度上升<br>3. **廣度極端或高檔背離**：$\text{BREADTH\_ABOVE\_MA20} \ge 0.85$（全面過熱），**或** `RS_20D` 創 20 日新高但 `BREADTH_CHANGE_5D < 0`（僅剩權值股撐盤、廣度惡化） | 擁擠交易／力竭風險最高；獨立追蹤以驗證是否具反轉、高 `MAE` 或低風險調整後報酬特徵 |
| *（基準對照）* | `NEUTRAL_OR_WEAK` | 不符合 A/B/C 任一狀態者 | 提供無條件母體背景基準 |

> **狀態互斥優先順序**：`OVERHEATED_CROWDED (C)` > `EMERGING_LEADERSHIP (B)` > `ALREADY_STRONG (A)` > `NEUTRAL_OR_WEAK`。正式評估報告必須**分狀態獨立呈現**全部 12 項指標，檢驗狀態 B 相較狀態 A 與狀態 C 是否確實具備更優的「Forward Excess Return − Drawdown/MAE 權衡」與「更低的偽陽率」。

---

## 4. 偵測延遲與防後視評估協定（Detection Delay & Anti-Hindsight Protocol）

為了客觀量化「是否真的提前辨識」，而非陷入事後挑案例（cherry-picking / hindsight bias），本規範**嚴格隔離兩套軌道**：

```text
[軌道 1：Ex-Ante 因果訊號軌 — 決定可交易性]
  T close (只看 <= T 資料) → 產生警示 alert(g, T) → T+1 open 進場 → T+1+H open 出場

[軌道 2：Ex-Post 事件真值軌 — 僅供事後計分，永遠不可回寫進軌道 1]
  使用全研究期超額報酬指數，客觀標記「強勢波段 Episode」的起始日 t_onset 與高點日 t_peak
```

### 4.1 事後強勢波段（Ex-Post Leadership Episode）客觀定義
對每一族群 $g$ 的超額報酬累積曲線 $E_{g,t}$（相較同母體基準），僅在**研究分析層（禁止回流特徵層）**套用事前固定之規則：
- **波段成立門檻**：存在區間 $[t_{\text{onset}}, t_{\text{peak}}]$（長度 $5 \le \text{len} \le 60$ 個交易日），期間相對超額報酬累計漲幅 $\ge +8.0\%$（另做 $+5\%$ / $+12\%$ 敏感度檢查），且期間內部回撤未跌破 $-4.0\%$（高點定義為下一次自高點回撤超過 $-4.0\%$ 前之最大值）。
- **嚴格禁令**：不得將 `t_onset` 反向當作歷史可交易訊號日；不得僅針對「後來漲超過 8% 的族群」計算勝率；**必須同時計入所有未形成波段但觸發警示之失敗事件（`False Alarms`）**。

### 4.2 延遲與可捕捉報酬拆解公式
對每個事後成立之波段 $e = (g, t_{\text{onset}}, t_{\text{peak}})$，在 $[t_{\text{onset}} - 5, t_{\text{peak}}]$ 內尋找**首次合法因果警示日** $t_{\text{alert}}$（若未觸發則計為 `Missed Episode`）：

1. **Detection Delay（偵測延遲，越小越早）**：
   $$\text{Delay}(e) = idx(t_{\text{alert}}) - idx(t_{\text{onset}})$$
   （若 $t_{\text{alert}} < t_{\text{onset}}$ 為負值代表提前埋伏警示；正值代表起漲後第幾日才識別到）
2. **Lead Time（剩餘領先時間）**：
   $$\text{LeadTime}(e) = idx(t_{\text{peak}}) - idx(t_{\text{alert}})$$
3. **Post-Alert Capturable Excess Return（警示後實際可捕捉之開盤對開盤報酬）**：
   $$R^{\text{cap}}(e) = \text{O2O\_ExcessReturn}\big(g,\; \text{entry} = t_{\text{alert}}+1\text{ open},\; \text{exit} = t_{\text{peak}}\text{ open}\big)$$
4. **Capture Ratio（波段可捕捉比例）**：
   $$\text{CaptureRatio}(e) = \dfrac{R^{\text{cap}}(e)}{R^{\text{total}}(t_{\text{onset}}\text{ open} \to t_{\text{peak}}\text{ open})}$$
5. **+1 日執行延遲壓力測試（Execution Delay Stress Test）**：
   將進場日延後至 $T+2$ open（出場同步 $T+2+H$ open），檢驗超額報酬衰減速度；若超額報酬在延遲 1 日後即大幅消失，代表訊號屬極短線追高雜訊（Alpha decay 過快）。

---

## 5. 反洩漏自動化回歸檢核清單（EXP003B 實作前置驗收）

在發布任何 EXP003B 實證結論前，必須通過下列 6 項回歸測試：

1. **Future Perturbation Invariance**：竄改 `T` 日之後所有價格、財報與分類修訂，`T` 日之所有 16 項因子與 A/B/C 三態分類必須 **bit-for-bit 完全不變**。
2. **Zero-2026 Hard Isolation**：驗證全部因子、狀態門檻校準、Walk-Forward 訓練折與評估報表皆嚴格截斷於 `<= 2025-12-31`。
3. **Anti-Reverse-Labeling Audit**：驗證 `alert(g, T)` 函式簽章只接受 `MarketDataView(as_of=T)`，不具備讀取任何 ex-post episode 表的權限。
4. **Identity & Benchmark Alignment Test**：逐 `(model, state, horizon)` 驗證 `mean(Q_top - Q_bottom) == mean(Q_top) - mean(Q_bottom)` 誤差 $< 10^{-12}$，且所有超額報酬基準日與進出場日精確對齊。
5. **No Silent Drop of Delisted / Halted**：在含 `2448` 晶電（`2020-12`）與 `2888` 新光金（`2025-07`）等終止事件之合成／真實測試中，確認族群標籤正確觸發 `EXP002A.4B` 狀態碼而非靜默剔除。
6. **Pre- vs Post-2023-07-03 Stability Split**：確認報表分開呈現 `2019-01..2023-06` 與 `2023-07..2025-12`，杜絕制度斷點混雜。
