# EXP003B.1 — Early Detection Evaluation Methodology Addendum

- **文件定位**：擴充 [EXP003A_EVALUATION_SPEC.md](../exp003a_sector_rotation/EXP003A_EVALUATION_SPEC.md)（**未修改 EXP003A 原檔**），針對「提前辨識（Early Detection）」補強波段對齊、冷卻去重、右設限與防後視隔離之數學定義。
- **交易報酬契約**：完全沿用 `TERMINAL-001`（`Signal = T close` → `Entry = T+1 open` → `Exit = T+1+H open`）。

---

## 1. 雙軌嚴格隔離架構（Architectural Separation）

```text
[Production Causal Signal Track — 僅接受 MarketDataView(as_of=T)]
  raw_score(g, T) -> state(g, T) -> cooldown_dedup -> alert_event(g, T)
                                                       |
                                                       v (僅單向送往計分器)
[Ex-Post Episode Evaluation Track — 嚴禁反向注入任何特徵、權重或門檻]
  full_excess_curve(g) -> Episode(g, t_onset, t_peak, t_end)
                                                       |
                                                       v
                              Event-Level Matching & Metrics Engine
```

- **硬性禁令**：
  - 任何 `ex-post episode label`（`t_onset`、`t_peak`、`t_end`）儲存於獨立分析命名空間 `eval_episodes.parquet`，**不得**進入 `MarketDataView`、特徵工程函式、門檻校準器或回測下單器。
  - 若要調整警示觸發門檻或冷卻期長度，**僅允許**在 Walk-Forward 訓練折內進行並凍結套用至測試折。

---

## 2. 事件與警示核心物件定義（Exact Formal Definitions）

### 2.1 Episode Onset / Peak / End（事後強勢波段定義，Evaluation-Only）
對族群 $g$ 相較同母體基準（`MKT_UNIVERSE_EW` / `CTW`）之累積超額報酬曲線 $E_{g,t}$（官方交易日曆索引 $t$），事前固定參數 $(\theta_{\text{up}}, \theta_{\text{dd}}, L_{\min}, L_{\max})$（預設：`+8.0%`, `-4.0%`, `5` 日, `60` 日；敏感度並列 `+5%/-3%` 與 `+12%/-5%`）：
- **`t_onset`（起漲日）**：由局部低點 $t_0$ 起算，未來首次累計相對漲幅達 $\ge \theta_{\text{up}}$ 且途中相對 $t_0$ 最大回撤未破 $\theta_{\text{dd}}$ 的起始交易日（若需明確區分「盤整突破點」，可並列相對前 20 日區間高點突破之 `t_breakout` 作敏感度欄位）。
- **`t_peak`（波段相對高點日）**：自 `t_onset` 起至首次自波段高點回撤超過 $\theta_{\text{dd}}$（即 $E_{g,t} / \max_{\tau \in [t_{\text{onset}}, t]} E_{g,\tau} - 1 \le \theta_{\text{dd}}$）或達 $L_{\max}$ 日之前，使 $E_{g,\tau}$ 取得最大值之交易日。
- **`t_end`（波段確認結束日）**：首次觸發回撤 $\le \theta_{\text{dd}}$ 確認波段終結之交易日（或達 $L_{\max}$ 截斷日）。
- **重疊／合併規則**：若同一族群兩個候選波段重疊或間隔 $< 5$ 個交易日且期間未跌破 $\theta_{\text{dd}}$，合併為單一波段（取最早 `t_onset` 與最高 `t_peak`）。

### 2.2 Duplicate Alerts & Cooldown（重複警示與冷卻期）
對同一族群 $g$ 之原始因果警示序列 $a_{g,t} \in \{0, 1\}$，為避免連漲 15 天觸發 15 次警示灌水命中率，套用**嚴格因果冷卻期 $C$（預設 $C = 10$ 個官方交易日）**：
- 若 $a_{g,t} = 1$ 且距離上一筆**已接受主警示（Accepted Primary Alert）**之交易日差 $idx(t) - idx(t_{\text{last\_primary}}) > C$：接受 $t$ 為 **`PRIMARY_ALERT`**，更新 $t_{\text{last\_primary}} = t$。
- 若 $idx(t) - idx(t_{\text{last\_primary}}) \le C$：標記為 **`DUPLICATE_SUPPRESSED`**（不重複計入命中率、不重複計入 Precision/False Alert 分母，另於報告統計平均抑制次數作為 Signal Persistence 診斷）。
- *(敏感度對照：$C \in \{5, 10, 20\}$。)*

### 2.3 Alert Matching Window（警示配對窗口）
對每一事後波段 $e = (g, t_{\text{onset}}, t_{\text{peak}})$，定義雙段式合法配對窗口（僅使用 **同一族群 $g$** 之 `PRIMARY_ALERT`）：
- **Pre-Breakout Window（提前埋伏窗）**：$[t_{\text{onset}} - W_{\text{pre}},\; t_{\text{onset}}]$（預設 $W_{\text{pre}} = 10$ 個交易日）
- **Full Matching Window（完整波段配對窗）**：$[t_{\text{onset}} - W_{\text{pre}},\; t_{\text{peak}}]$
- **一對一貪婪配對規則**：每個 `PRIMARY_ALERT` 至多配對一個波段（優先配對距離最近且涵蓋它的最早波段）；每個波段取窗口內**最早**的 `PRIMARY_ALERT` 為 `matched_alert(e)`，窗口內後續其餘 `PRIMARY_ALERT`（若有，如跨冷卻期重發）標記為 `REDUNDANT_IN_EPISODE`。
- **Unmatched Alerts（未配對警示）**：不落入任何有效波段完整配對窗之 `PRIMARY_ALERT`（排除右設限未結算警示），直接計為 **`FALSE_ALERT`**。
- **Unmatched Episodes（未配對波段）**：在完整配對窗 $[t_{\text{onset}} - W_{\text{pre}}, t_{\text{peak}}]$ 內無任何 `PRIMARY_ALERT` 之波段，直接計為 **`MISSED_EPISODE`**。

### 2.4 Right Censoring（右設限邊界規則）
研究截止日設為 $T_{\max} = \text{2025-12-31}$（嚴禁讀取 2026 Holdout）：
- 若某 `PRIMARY_ALERT` 發生於 $t > T_{\max} - (W_{\text{pre}} + L_{\min})$（或 `t + 1 + H > T_max`）導致截至 `2025-12-31` 尚未有足夠未來交易日觀察波段是否成立，則標記為 **`RIGHT_CENSORED_ALERT`**——**既不計入 `TRUE_ALERT`，亦不計入 `FALSE_ALERT`**，獨立揭露筆數。
- 若某候選波段截至 $T_{\max}$ 尚未觸發回撤確認結束（`t_end > T_max`），標記為 **`RIGHT_CENSORED_EPISODE`**，排除於 `Return Capture Ratio` 與 `Peak Lead Time` 完整樣本均值外，另列於邊界明細表。

---

## 3. 新增與保留評估指標完整公式

| 指標名稱 | 狀態 | 精確數學定義 | 解讀重點 |
|---|---|---|---|
| **Peak Lead Time** | **保留**（EXP003A） | $\text{PeakLeadTime}(e) = idx(t_{\text{peak}}(e)) - idx(t_{\text{alert}}(e))$ | 警示後距離波段相對高點尚餘多少交易日（正值越大，出場空間越充足） |
| **Onset Lead Time** | **新增** | $\text{OnsetLeadTime}(e) = idx(t_{\text{onset}}(e)) - idx(t_{\text{alert}}(e))$ | **正值**代表在波段正式起漲**前**即提前警示；負值代表起漲後才追到（$= -\text{DetectionDelay}$） |
| **Detection Delay** | **新增** | $\text{DetectionDelay}(e) = idx(t_{\text{alert}}(e)) - idx(t_{\text{onset}}(e))$ | 越小越早（`<= 0` 為提前偵測；`> 0` 為落後確認日數）；必同時報告命中率與中位數／IQR，避免「只挑快命中的案例」 |
| **Return Capture Ratio** | **新增** | $\text{RCR}(e) = \dfrac{R^{\text{o2o,ex}}(g,\; t_{\text{alert}}+1\text{ open} \to t_{\text{peak}}\text{ open})}{R^{\text{o2o,ex}}(g,\; t_{\text{onset}}\text{ open} \to t_{\text{peak}}\text{ open})}$ | 若 `t_alert >= t_onset`，衡量實際可進場賺到該波段總超額報酬之比例（若因跳空追高，分母未變但分子大幅縮水甚至為負！）；另報 truncated `[0, 1]` 與未截尾原始值（提前埋伏可 `> 1`） |
| **Pre-breakout Precision** | **新增** | $\text{PreBreakoutPrec} = \dfrac{|\{a \in \mathcal{A}_{\text{primary}}^{\text{uncens}} : \exists e,\, a \in [t_{\text{onset}}(e)-W_{\text{pre}},\, t_{\text{onset}}(e)]\}|}{|\mathcal{A}_{\text{primary}}^{\text{uncens}}|}$ | 最嚴格提前辨識指標：所有未右設限之主警示中，真正於**起漲前**發出之比例 |
| **False Alert Rate** | **新增** | $\text{FAR} = \dfrac{|\mathcal{A}_{\text{unmatched}}^{\text{uncens}}|}{|\mathcal{A}_{\text{primary}}^{\text{uncens}}|}$ | 所有未右設限主警示中，最終**完全未對應任何合格波段**之偽警報比例（`1 - FullPrecision`；與以 TN 為分母的傳統 `FPR` 並列報告） |
| **Missed Episode Rate** | **新增** | $\text{MER} = \dfrac{|\mathcal{E}_{\text{unmatched}}^{\text{uncens}}|}{|\mathcal{E}^{\text{uncens}}|}$ | 所有未右設限之真實強勢波段中，**完全漏抓**之比例（`1 - EpisodeRecall`） |

> **公平性報告規範**：所有指標必須同時輸出於「隨機冷卻警示基準（Random Alert Baseline）」與「單純 `RS_20D` 高排警示基準」，且強制附上 `Pre-Breakout vs Post-Onset` 拆解與 `+1d` 進場延遲（`T+2 open`）壓力測試。
