# EXP002A.4B — Terminal Return & Delisting / Merger Production Specification（Rev 2：對齊 EXP001C Open-to-Open 契約與版本化事件修訂）

- **文件日期**：2026-12-24（Asia/Taipei）
- **修訂版本**：**Rev 2**（修正 `TERMINAL-001` 前瞻報酬契約對齊 EXP001C `T close → T+1 open → T+1+H open`，並新增 `TERMINAL-002` 版本化歷史事件修訂契約；差異對帳詳見 [EXP002A_4B_CONTRACT_RECONCILIATION.md](EXP002A_4B_CONTRACT_RECONCILIATION.md)）
- **文件定位**：供未來生產實作（`src/twquant/data/`、`experiments/exp002b_*`）直接依循之**終端報酬與下市／併購事件契約規範（Production Implementation Contract）**。本階段為獨立稽核規範，**未修改任何生產程式碼**。
- **配套稽核與實證產物**：
  - [EXP002A_4B_TERMINAL_AUDIT.md](EXP002A_4B_TERMINAL_AUDIT.md)
  - [EXP002A_4B_CONTRACT_RECONCILIATION.md](EXP002A_4B_CONTRACT_RECONCILIATION.md)
  - [historical_termination_evidence.csv](historical_termination_evidence.csv)（最終確認條款彙總表）
  - [terminal_event_revisions.csv](terminal_event_revisions.csv)（49 列版本化 PIT 歷史事件修訂表）
  - [terminal_event_impact.csv](terminal_event_impact.csv)（EXP001C Open-to-Open 契約 48 列量化影響表）
  - [tests/audit/exp002a/test_exp002a_4b_terminal_audit.py](../../tests/audit/exp002a/test_exp002a_4b_terminal_audit.py)

---

## 1. 硬性禁止條款（Hard Prohibitions）

任何生產實作、回測引擎、前瞻標籤器（forward labeler）與總報酬指數（TRI）建構器**必須嚴格遵守以下六項禁令**，違反任一項即構成 P0/P1 阻斷缺陷：

1. **禁止未查證即假設下市歸零（No Unverified Zero-Recovery Assumption）**：缺乏官方清算分配／破產終結公告時，不得將下市終端價值靜默設為 `0.0` 或將報酬設為 `-100%`。
2. **禁止未查證即假設最後收盤價可成交（No Unverified Last-Close Tradability Assumption）**：不得將 `last_trading_date` 收盤價無條件視同無滑價、必能成交之退場價格；尤須區分事前公告正常流動退場與突發停牌強制下市。
3. **禁止默認忽略下市標的（No Silent Dropping of Delisted Securities）**：不得因 `T+1` 或 `T+1+H` 缺價而 `dropna()` 靜默刪除，必須產出已結算終端報酬或顯式錯誤／遮蔽狀態碼。
4. **禁止未驗證主體連續性即串接 TRI（No Unverified TRI Splicing Across Merger / Symbol Reuse）**：延續 `AUDIT-EXP002A1-001` 與 `EXP002A.3` 契約，任何 `MERGER`、新設投控換股、吸收合併或代碼重用皆嚴禁跨主體串接 `tri_segment_id`。
5. **禁止使用 Close-to-Close TRI 比率替代正式 Open-to-Open 持有期報酬（`TERMINAL-001` 硬性禁令）**：既有 `EXP001C` / `EXP001` / `twquant.data.adjustments.compute_open_to_open_holding_return()` 的正式研究契約為 **`signal = T close`、`entry = T+1 open`、`exit = T+1+H open`**。**嚴禁**在正式前瞻標籤中使用 `TRI[T+H] / TRI[T] - 1` 替代開盤對開盤持有期報酬，亦不得於 `T+1` 缺價時自動順移進場日。
6. **禁止以未來修訂覆寫歷史可見條款（`TERMINAL-002` 硬性禁令）**：所有合併／收購／下市事件必須以版本化修訂（`terminal_event_revisions`）儲存，按 `available_at <= as_of` 嚴格解析當下可見版本；不得將未來修訂之換股比例或現金金額回填至初始公告時間點。

---

## 2. 版本化事件資料契約（Versioned Terminal Event Schema — `TERMINAL-002`）

生產實作必須以**不可變版本列（append-only revision table）** `terminal_event_revisions.parquet` 作為唯一 PIT 事件真相來源（而非單列覆寫表）：

| 欄位 | 型別 | 強制性 | 契約定義 |
|---|---|---|---|
| `event_id` | `string` | 必填 | 跨修訂穩定之事件主鍵（如 `TERM_TWSE_2888_20250724`） |
| `revision` | `int32` | 必填 | 嚴格遞增版本號（`1, 2, 3, ...`） |
| `symbol` | `string` | 必填 | 原證券代號（嚴格字串保留前導零） |
| `issuer_id` | `string` | 必填 | 唯一經濟／法律發行人識別碼 |
| `market` | `enum` | 必填 | `TWSE` \| `TPEX` |
| `announcement_at` | `string / timestamptz` | 必填 | 該版條款或交易所公告之發布日期／時間 |
| `available_at` | `timestamptz` | 必填 | 該版本進入 PIT 可見集合之時間（`Asia/Taipei`；若僅知公告日期無分秒，保守採當日 `23:59:59+08:00`；已知精確時間如 `2888` Rev 2 `2024-09-11T20:00:00+08:00`、`3454` Rev 1 `2025-12-01T20:30:00+08:00` 採實測時間） |
| `last_trading_date` | `date` \| `UNKNOWN` | 必填 | 截至本版已知之最後交易日（未定時為 `UNKNOWN`） |
| `suspension_date` | `date` \| `UNKNOWN` | 必填 | 截至本版已知之停止買賣起始日 |
| `effective_date` | `date` \| `UNKNOWN` | 必填 | 截至本版已知之合併／轉換基準日或終止上市櫃日 |
| `settlement_date` | `date` \| `UNKNOWN` | 必填 | 截至本版已知之現金入帳日或新股首日可交易日 |
| `successor_legs` | `list<struct>` | 必填 | 本版對價證券與現金清單（例如 `2888` Rev 1 僅含 `2887:COMMON_STOCK`；Rev 2 起為 `2887:COMMON_STOCK;2887I:PREFERRED_STOCK`） |
| `exchange_ratios` | `list<Decimal>` | 必填 | 對應各 leg 之精確比例／金額 |
| `cash_consideration_twd` | `Decimal` \| `UNKNOWN` | 必填 | 每股現金對價（無現金為 `0`；強制下市未確認清算殘值為 `UNKNOWN`） |
| `verification_status` | `enum` | 必填 | `VERIFIED` \| `PARTIALLY_VERIFIED` \| `UNVERIFIED` \| `OUTSIDE_RESEARCH_PERIOD` |
| `official_source` | `string` | 必填 | TWSE / TPEx / MOPS 官方來源 URL 或文號 |

### 雙軌解析規則（Ex-Ante PIT vs Ex-Post Realized Settlement）
- **Ex-Ante PIT 解析（任何決策日 `as_of` 之選股、因子或事件風險特徵）**：
  $$\text{visible\_rev}(e, \text{as\_of}) = \arg\max_{\text{rev}} \{\text{rev} \mid \text{available\_at}(e, \text{rev}) \le \text{as\_of}\}$$
  例如對 `2888`：`as_of = 2024-08-22T23:59:59+08:00` 與 `2024-09-11T19:59:59+08:00` **僅能看見 Rev 1（`0.6022 × 2887`，無 `2887I`）**；自 `2024-09-11T20:00:00+08:00` 起切換為 **Rev 2（`0.6720 × 2887 + 0.175 × 2887I`）**；自 `2025-06-27T23:59:59+08:00` 起切換為 **Rev 3（含確定停牌日 `2025-07-14` 與終止日 `2025-07-24`）**。歷史修訂絕不可回頭改變過去任何 `as_of` 的可見條款。
- **Ex-Post Realized Settlement 解析（計算真實歷史實現報酬／標籤）**：
  僅在 `evaluation_as_of >= effective_date`（且受 `label_available_at` 限制，嚴禁使用 2026 Holdout）時，採用於 `effective_date` 實際生效執行之最終確定版本（如 `2888` Rev 3、`2809` Rev 3、`5820` Rev 3、`5317` Rev 2），反映真實投資人跨事件持有收到的法定對價。

---

## 3. 統一開盤對開盤前瞻報酬契約（`TERMINAL-001` — 對齊 EXP001C）

正式研究契約與 `experiments/exp001_momentum/labels.py`（`compute_forward_return_labels`）及 `src/twquant/data/adjustments.py`（`compute_open_to_open_holding_return`）100% 統一：

- **訊號決策時點**：決策日 $T$ 收盤後（`signal_as_of = T 13:30:00+08:00` / 宇宙選股 `18:00:00+08:00`）。
- **法定進場時點**：下一官方交易日 $t_{\text{entry}} = \text{cal}[idx(T) + 1]$ 之**開盤價 $O_{i, t_{\text{entry}}}$**（絕不因缺價而向後順移進場日）。
- **法定出場時點**：持有 $H \in \{1, 5, 10, 20\}$ 個交易日後，$t_{\text{exit}} = \text{cal}[idx(T) + 1 + H]$ 之**開盤價 $O_{i, t_{\text{exit}}}$**。
- **一般存續期間公式（$t_{\text{exit}} \le t_{\text{last}}$）**：直接使用已驗證之 `compute_open_to_open_holding_return(entry_date=T+1, exit_date=T+1+H)`（逐事件復權現金股利、股票股利、減資與分割，絕不使用收盤對收盤 `TRI[T+H]/TRI[T]-1`）。
- **跨越終止事件之開盤對開盤公式（$t_{\text{entry}} \le t_{\text{last}} < t_{\text{exit}}$）**：
  設在進場開盤日 $t_{\text{entry}}$ 買入 1 股原證券 $i$（成本 $O_{i, t_{\text{entry}}}$），於 $(t_{\text{entry}}, t_{\text{last}}]$ 期間經由同區段已驗證之公司行動累積為等價 $q_{\text{entry} \to \text{last}}$ 股（若期間無除權息／減資／分割，則 $q = 1$）：
  1. **純現金收購（$t_{\text{exit}} \ge t_{\text{eff}}$）**：
     $$R_{T,H}^{\text{o2o}} = \frac{q_{\text{entry}\to\text{last}} \cdot C_{\text{cash}}}{O_{i, t_{\text{entry}}}} - 1$$
  2. **純換股／多類別證券換股／混合現金與換股併購（$t_{\text{exit}} \ge t_{\text{eff}}$）**：
     每 1 股原證券於 $t_{\text{eff}}$ 轉為現金 $C_{\text{cash}}$ 及後繼證券籃子 $\{(s_k, r_k)\}_{k=1}^K$；各 leg $s_k$ 自 $t_{\text{eff}}$ 開盤起持有至 $t_{\text{exit}}$ 開盤（若 $t_{\text{exit}} > t_{\text{eff}}$ 且期間 $s_k$ 發生已驗證之除權息，則以 `compute_open_to_open_holding_return` 計算 $s_k$ 自 $t_{\text{eff}}$ 開盤至 $t_{\text{exit}}$ 開盤之總報酬倍率 $G_{s_k, t_{\text{eff}} \to t_{\text{exit}}}^{\text{o2o}}$；若 $t_{\text{exit}} = t_{\text{eff}}$ 則 $G = 1$）：
     $$V_{i, t_{\text{exit}}}^{\text{open}} = q_{\text{entry}\to\text{last}} \cdot \left( C_{\text{cash}} + \sum_{k=1}^{K} r_k \cdot O_{s_k, t_{\text{eff}}} \cdot G_{s_k, t_{\text{eff}} \to t_{\text{exit}}}^{\text{o2o}} \right)$$
     $$R_{T,H}^{\text{o2o}} = \frac{V_{i, t_{\text{exit}}}^{\text{open}}}{O_{i, t_{\text{entry}}}} - 1$$
     （註：當 $t_{\text{eff}} \le t_{\text{exit}}$ 期間後繼證券 $s_k$ 無任何除權息事件時，$O_{s_k, t_{\text{eff}}} \cdot G_{s_k, t_{\text{eff}} \to t_{\text{exit}}}^{\text{o2o}} = O_{s_k, t_{\text{exit}}}$，嚴格為出場日 $t_{\text{exit}}$ 籃子開盤價！）

---

## 4. 七大前瞻標籤狀態機（Forward Label Status Taxonomy — `TERMINAL-001`）

針對每個 `(decision_date T, symbol i, horizon H)`，依嚴格優先順序判定唯一狀態碼（嚴禁靜默丟棄或誤填 `0.0`/`-1.0`）：

| 優先序 | 狀態碼 (`terminal_label_status`) | 觸發條件（`entry = T+1`, `exit = T+1+H`） | `forward_return` 輸出 | 實證案例與說明 |
|---:|---|---|---|---|
| **1** | **`ENTRY_UNAVAILABLE`** | `T > last_trading_date`（持倉月內終止後之剩餘日），**或** `T == last_trading_date`（訊號當日雖有收盤，但次日 `T+1` 已停止買賣無開盤價），或 `T+1` 當日停牌／缺開盤價 | `NaN`（`is_valid = False`） | **關鍵差異（vs 舊版 close-to-close）**：`2448` 在 `T=2020-12-23`、`2888` 在 `T=2025-07-11` 雖於 $T$ 有收盤價，但 $T+1$ 開盤已停牌無法建倉，故 **1D/5D/10D/20D 全數歸為 `ENTRY_UNAVAILABLE`**（不可順移進場日）！ |
| **2** | **`RIGHT_CENSORED`** | `entry <= last_trading_date` 且 `exit > 2025-12-31`（超出研究期邊界） | `NaN`（`is_valid = False`） | 嚴格隔離 2026 Holdout，絕不讀取 2026 開盤價 |
| **3** | **`UNRESOLVED_TERMINAL_VALUE`** | `entry <= last_trading_date < exit`，且事件為強制下市／破產／長停牌導致終端清算價值 `UNKNOWN` | `NaN`（`is_valid = False`） | `2358` 廷鑫、`6452` 康友-KY、`3202` 樺晟、`4803` VHQ-KY；**嚴禁填 `0.0` 或 `-1.0`** |
| **4** | **`EXIT_UNAVAILABLE_SETTLEMENT_PENDING`** | `entry <= last_trading_date < exit < effective_date`（已進場，但目標出場日 $T+1+H$ 落於併購／換股／現金收購之**過戶停牌鎖定期**，既無原股開盤亦尚未交割新股／現金） | 主欄 `NaN`（`is_valid = False`）；可選衍生欄 `deferred_return` 記錄遞延至首可交易日 $t_{\text{eff}}$ 開盤之報酬並附 `realized_horizon_days > H` | `2448` `T=2020-11-30` (+20D → `exit=2020-12-29` 落於 `12-24..01-05` 鎖定期)；`2888` `T=2025-06-30` (+10D → `exit=2025-07-15` 落於 `07-14..07-23` 鎖定期) |
| **5** | **`SUCCESSOR_SECURITY_UNAVAILABLE`** | `entry <= last_trading_date` 且 `exit >= effective_date`，對價條款已知，但任一後繼證券 leg $s_k$ 在 $t_{\text{eff}}$ 或 $t_{\text{exit}}$ 缺失合法開盤價／公司行動覆蓋（例如 Stage B 未抓取 `2887I` 台新辛特） | `NaN`（`is_valid = False`） | **防靜默截斷條款**：若 Stage B 未涵蓋 `2887I`，`2888` 所有 12 筆 `+20D` 與 2 筆 `+10D` 必報此碼阻斷，絕不漏算特別股 leg！ |
| **6** | **`SETTLEMENT_COMPLETED`** | `entry <= last_trading_date` 且 `exit >= effective_date`，所有現金與後繼證券 leg 條款已知且在 $t_{\text{eff}}$ 與 $t_{\text{exit}}$ 均具合法開盤價與公司行動覆蓋 | **精確計算 $R_{T,H}^{\text{o2o}}$**（`is_valid = True`）；若 $t_{\text{exit}}$ 任一 leg 一字漲跌停鎖死（`O==H==L==C`），附 `exit_limit_locked = True` 並於敏感度報表並列首個非鎖板日開盤價 | `2888` `T=2025-06-30` (+20D → `entry=2025-07-01 open 11.50` → `exit=2025-07-29 open: 0.672×16.45 + 0.175×8.89 = 12.61015` → **`+9.6535%`**，兩 leg 皆正常無鎖板！) |
| **7** | **`VALID_CONTINUOUS`** | `exit <= last_trading_date` 且 `compute_open_to_open_holding_return()` 回傳有效 | 精確 open-to-open 報酬（`is_valid = True`） | 正常存續期間 |

*(註：若 $t_{\text{exit}} \le t_{\text{last}}$ 但當日發生一般單日停牌／缺開盤價，依既有 `compute_open_to_open_holding_return` 歸為 `EXIT_UNAVAILABLE_MARKET_HALT`，同屬 `EXIT_UNAVAILABLE` 大類且絕不前向填補。)*

---

## 5. 九大終止情境處置總表（全面統一至 Open-to-Open 契約）

| 情境類型 | 最後可交易價 | 生效與結算規則 | TRI 區段邊界 | PIT 與風險控管 |
|---|---|---|---|---|
| **1. Cash Acquisition** | $t \le t_{\text{last}}$ 用開盤／收盤市價 | $t_{\text{exit}} \ge t_{\text{eff}}$ 鎖定 $q \cdot C_{\text{cash}}$；$t_{\text{last}} < t_{\text{exit}} < t_{\text{eff}}$ 標 `EXIT_UNAVAILABLE_SETTLEMENT_PENDING` | 嚴格終止於 $t_{\text{last}}$ | 若 `settlement_date=UNKNOWN`，現金入帳前按 0% 無息不假設提前再投入 |
| **2. Stock-for-Stock Merger**（含新設投控與多類別特別股） | 同上 | $t_{\text{exit}} \ge t_{\text{eff}}$ 按全部 leg $s_k$ 之 $O_{s_k, t_{\text{eff}}} \cdot G^{\text{o2o}}$ 加總估值；缺任一 leg 報 `SUCCESSOR_SECURITY_UNAVAILABLE` | 原股終止於 $t_{\text{last}}$；後繼股獨立計算，**嚴禁串接** | 首日 `O==H==L==C` 鎖板（`3714` `2021-01-06`、`2887I` `2025-07-24`）加註 `exit_limit_locked=True` 並對照次日開盤 |
| **3. Mixed Cash & Stock Merger** | 同上 | $C_{\text{cash}} + \sum r_k O_{s_k, t_{\text{eff}}} G^{\text{o2o}}$ | 同上 | 現金與特別股 leg 缺一不可（如 `2809`, `2823`+`2883B`） |
| **4. Bankruptcy** | 同上 | 清算公告前歸 `UNRESOLVED_TERMINAL_VALUE`；公告後於清算基準日始確認 $C_{\text{liq}}$ | 終止於 $t_{\text{last}}$ | 嚴禁事前歸零 |
| **5. Ordinary / Involuntary Delisting** | 同上 | 無收購／清算公告者一律歸 `UNRESOLVED_TERMINAL_VALUE`（`NaN`）；僅於獨立敏感度報告揭露 `[0, last_close]` 區間 | 終止於 $t_{\text{last}}$ | 嚴禁假設 0 或假設最後收盤可成交 |
| **6. Prolonged Suspension** | 停牌前最後開盤／收盤 | 進場日落停牌 → `ENTRY_UNAVAILABLE`；出場日落停牌 → `EXIT_UNAVAILABLE`（若復牌可於衍生欄計遞延平倉價；若至 2025-12-31 未復牌 → `UNRESOLVED_TERMINAL_VALUE`） | 停牌列 `seg=-1`，復牌同主體可延續同段 | 區分單日停牌、長停牌復牌與終止前停牌 |
| **7. Unknown Terminal Settlement** | — | 強制 `UNRESOLVED_TERMINAL_VALUE`（`NaN`）＋ 獨立曝險計數器；超過 0.5% 成分月或單月權重 2% 觸發 `WARN` | 終止於 $t_{\text{last}}$ | 靜默歸零或 `dropna()` 視為 `ERROR` |
| **8. Successor Listing** | 新股掛牌首日開盤 | 獨立 `symbol` 建檔；多主體新設投控（`3714`）年資重計；存續合併（`2887` 等）遇 `MERGER` 須 `identity_continuity_verified=True` 方可開新 `tri_segment_id` | 嚴禁跨主體串接 | 同月雙重持倉（如 `2025-07` `2888`+`2887`）於月底統一再平衡，`2887I` 特別股月底出清 |
| **9. Symbol Reuse** | 按 `(symbol, issuer_id)` 隔離 | 主鍵 `(symbol, issuer_id)`，任何 `delisting_date` 後重出代碼強制新發行人 | 強制隔離不沿用前手 TRI | 選股年資嚴格截斷於前手 `delisting_date` 之後 |

---

## 6. 雙案例 Open-to-Open 黃金數值驗收基準（`2448` 與 `2888`）

供未來生產實作單元測試直接對帳（均以 `Decimal` 精確計算，嚴格遵循 `T close → T+1 open → T+1+H open`）：

### 6.1 `2448` 晶電（`2020-12` 持有月：`T = 2020-11-30`，進場 `2020-12-01` 開盤 `38.20`）
- **+1D (`exit=2020-12-02`)、+5D (`2020-12-08`)、+10D (`2020-12-15`)**：`VALID_CONTINUOUS`（均 $\le$ `2020-12-23`）。
- **+20D (`exit=2020-12-29`)**：落於停牌鎖定期（`2020-12-24..2021-01-05`）→ **`EXIT_UNAVAILABLE_SETTLEMENT_PENDING`**（主欄 `NaN`；若衍生遞延至 `3714` 首日開盤 `2021-01-06` `0.5 × 91.00 = 45.50` [`limit_locked=True`] 為 `+19.1099%`，遞延至首個非鎖板日開盤 `2021-01-07` `0.5 × 91.20 = 45.60` 為 `+19.3717%`，或當日收盤 `0.5 × 83.80 = 41.90` 為 `+9.6859%`）。
- **日訊號 `T = 2020-12-23`（最後交易日）**：次日 `T+1 = 2020-12-24` 已停止買賣 → **全數 1/5/10/20D 為 `ENTRY_UNAVAILABLE`**。
- **日訊號 `T = 2020-12-07` (+20D → `entry=2020-12-08 open 41.75` → `exit=2021-01-06 open 0.5 × 91.00 = 45.50`)**：`SETTLEMENT_COMPLETED`（`+8.9820%`，帶 `exit_limit_locked=True`）。
- **日訊號 `T = 2020-12-08` (+20D → `entry=2020-12-09 open 43.45` → `exit=2021-01-07 open 0.5 × 91.20 = 45.60`)**：`SETTLEMENT_COMPLETED`（`+4.9482%`，非鎖板）。

### 6.2 `2888` 新光金（`2025-07` 持有月：`T = 2025-06-30`，進場 `2025-07-01` 開盤 `11.50`）
- **+1D (`exit=2025-07-02`)、+5D (`2025-07-08`)**：`VALID_CONTINUOUS`。
- **+10D (`exit=2025-07-15`)**：落於停牌鎖定期（`2025-07-14..2025-07-23`）→ **`EXIT_UNAVAILABLE_SETTLEMENT_PENDING`**（主欄 `NaN`；衍生遞延至 `2025-07-24` 開盤 `0.6720×16.45 + 0.175×9.00 = 12.62940` 為 `+9.8209%` [`2887I limit_locked=True`]，或 `2025-07-25` 首非鎖板開盤 `0.6720×16.30 + 0.175×8.69 = 12.47435` 為 `+8.4726%`）。
- **+20D (`exit=2025-07-29`)**：**`SETTLEMENT_COMPLETED`**！兩支 leg 均正常無鎖板交易（`2887` 開盤 `16.45`、`2887I` 開盤 `8.89`；期間無除權息，`2887` 除息日在 `2025-08-12`）：
  - 籃子開盤價值：`0.6720 × 16.45 + 0.175 × 8.89 = 12.61015` TWD；
  - Open-to-Open +20D 報酬：`12.61015 / 11.50 - 1 = +9.6535%`（若未納 `2887I` 進 Stage B，必輸出 `SUCCESSOR_SECURITY_UNAVAILABLE` 而非誤算為 `-3.8748%`！）。
- **整月開盤對開盤持有（`2025-07-01` 開盤 `11.50` → 下月首交易日 `2025-08-01` 開盤 `0.6720×16.20 + 0.175×8.94 = 12.45090`）**：**`+8.2687%`**（月底 `2025-07-31` 開盤 `12.57480` 為 `+9.3461%`）。
- **日訊號 `T = 2025-07-11`（最後交易日）**：次日 `T+1 = 2025-07-14` 已停牌 → **全數 1/5/10/20D 為 `ENTRY_UNAVAILABLE`**。

---

## 7. Stage B 後繼證券相依需求（重申 P1 項目）

- **`2887I`（台新辛特，`2025-07-24..2025-12-31`）**：**P1 必修**。未納入 Stage B 公司行動覆蓋前，`2888` 於 `2025-07` 共有 `14` 筆開盤對開盤視窗（`+10D`: 2 筆、`+20D`: 12 筆，含選股日 `T=2025-06-30` 之 `+20D`）將被迫落入 `SUCCESSOR_SECURITY_UNAVAILABLE`。
- **`2883B`、`3716`、`3717`**：選配（原股 `2823`/`1701`/`6288` 在固定 Top 200 宇宙未跨終止日，但納入可支援全市場無條件面板研究）。
