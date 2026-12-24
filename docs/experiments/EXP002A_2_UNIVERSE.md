# EXP002A.2 — Historical Monthly Universe Construction & Reconciliation Report

- **研究持有期間**：`2019-01` ～ `2025-12`（**共 `84` 個月度投組**）
- **選股基準月份**：`2018-12`（對應 `2019-01` 持有）至 `2025-11`（對應 `2025-12` 持有）；**嚴格排除 `2026-01` 持有月**（`zero_2026_holdings = true`）
- **建構耗時**：`115.44s`（涵蓋 `4,426,308` 筆行情 × 84 個月 × 雙政策；CPU `114.76s`；Peak RSS `4,605.84 MB`）
- **不變量驗證**：嚴格版與替代版 **`all_*` 全數通過**（`all_strict_invariants_passed = true`、`all_alternative_invariants_passed = true`）

---

## 1. 已修復的 7 項稽核議題

| 議題 | 嚴重度 | 修復內容 | 模組 |
|---|---|---|---|
| `EXP002A-AUD-001` | P1 | 同一經濟主體連續之 TWSE+TPEx 交易歷史累加為有效上市天數；若 `evidence_observed_sessions >= 252`，轉板（TPEx→TWSE／創新板→一般板）之較晚 `上市日期` 不再覆寫並誤剔除（`EVIDENCE_CONTINUOUS_LISTING_OVERRIDES_BOARD_TRANSFER`） | [universe.py](../../experiments/exp002a_universe/universe.py) |
| `EXP002A-AUD-002` | P1 | 透過交易所買賣揭示價區分 `SUSPENDED`（無委託簿）與 `NO_TRADE`（有委託簿）及 `UNKNOWN`（零股無收盤）；並同時支援**嚴格版**與**替代版（`min_traded=18`、固定分母 20、確認停牌成交值 0）** | [market_wide.py](../../experiments/exp002a_universe/market_wide.py), [universe.py](../../experiments/exp002a_universe/universe.py) |
| `EXP002A-AUD-003` | P1 | 重複價量與同 `effective_date` 證券主檔採全序 `mergesort` 與明確來源優先序（官方 `MI_INDEX`/`dailyQuotes` 優先於 FinMind），輸入列亂序不變性保證並輸出衝突診斷 | [universe.py](../../experiments/exp002a_universe/universe.py) |
| `EXP002A-AUD-004` | P1 | `_manifest.jsonl` 紀錄 `latency_s` 與壓縮大小，離線重跑直接重建真實數值並區分 `measurement_source` | [market_wide.py](../../experiments/exp002a_universe/market_wide.py), [planner.py](../../experiments/exp002a_universe/planner.py), [run.py](../../experiments/exp002a_universe/run.py) |
| `EXP002A-AUD-005` | P2 | `evidence_observed_sessions` 嚴格截斷於前手 `delisting_date` 之後，且遇連續消失超過 `60` 個交易日自動切斷連續段，杜絕股票代號重用污染 | [universe.py](../../experiments/exp002a_universe/universe.py) |
| `EXP002A-AUD-006` | P2 | 獨立 Host 後置節流、產業代碼 `'91'` 與 FinMind 標籤正規化，並改採**實際 84 個月聯集**規劃 Stage B | [market_wide.py](../../experiments/exp002a_universe/market_wide.py), [planner.py](../../experiments/exp002a_universe/planner.py) |
| `EXP002A-AUD-007` | P3 | 快取 SHA-256 驗證、HTML/截斷偵測、合法空回應區分，並修正 `#200`/`#201` 邊界文件紀錄 | [market_wide.py](../../experiments/exp002a_universe/market_wide.py), 本文件 |

---

## 2. 84 個月度歷史宇宙總覽（`2019-01` ～ `2025-12`）

| 指標 | 嚴格版（`strict`） | 替代版（`alternative_min18_traded`） |
|---|---:|---:|
| 持有月份數 | `84`（`2019-01`～`2025-12`） | `84`（`2019-01`～`2025-12`） |
| 總成分股列數 | `16,800`（每月皆滿額 `200`） | `16,800`（每月皆滿額 `200`） |
| 合格普通股母體（min / median / max） | `288` / `530` / `803` | 見 [policy_comparison.csv](../../outputs/exp002a_2_historical/policy_comparison.csv) |
| 平均 TWSE / TPEx 檔數 | `151.3` / `48.7` | 相近 |
| 月均單邊換手率（min / max） | `19.89%`（`10.0%` / `29.0%`） | — |
| 標記 `is_provisional` 月份（含 `UNKNOWN_LISTING_AGE`） | `70 / 84`（每月 `0`～`4` 檔，中位數 `1`） | `70 / 84` |
| **歷史成分股聯集（不含 0050）** | **`961` 檔** | **`961` 檔**（與嚴格版聯集完全一致） |
| 聯集含基準 `0050` | **`962` 檔** | **`962` 檔** |
| Membership SHA-256 | `313166f2...93a1fd` | `bdff9f98...82867f` |

### 嚴格版 vs 替代版暫停交易政策差異

依客觀規則比較，**不依未來動能報酬擇優**：

- **差異月份**：`84` 個月中有 **`31` 個月**出現成分股替換（每月替換 1～6 檔，例如 `2020-09` 替換 6 檔、`2024-09` 替換 4 檔）。
- **典型案例（`2024-06` 選股 → `2024-07` 持有）**：
  - 嚴格版（`exclude_suspended_in_window = true`）：`5347` 世界因 `2024-06-05` 停牌遭剔除，改納 `#200` `6753`。
  - 替代版（`min_traded_sessions = 18`、固定分母 20）：`5347` 世界保留並維持 **`#32`**。
- **聯集差異**：全 84 個月聯集皆為相同 `961` 檔（`strict_only = 0`、`alt_only = 0`）；差異僅在於個別停牌月份是否暫時略過。

---

## 3. `2024-06` Pilot 對帳與關鍵個股驗證

完整 40 檔對帳見 [pilot_reconciliation.csv](../../outputs/exp002a_2_historical/pilot_reconciliation.csv)。將原本僅有 1 個月樣本的 pilot 換用 `2017–2024` 完整歷史與修正邏輯後：

| 代號 | 名稱 | Pilot 狀態 | EXP002A.2 嚴格版狀態 | 替代版狀態 | 原因與驗證結論 |
|---|---|---|---|---|---|
| `6446` | 藥華藥 | `INSUFFICIENT_LISTING_HISTORY` (100d) | **`SELECTED #53`** | **`SELECTED #54`** | TPEx→TWSE 轉板（`2024-01-25`），實證連續 `1,826` 交易日，均成交值 `20.69` 億 |
| `6472` | 保瑞 | `INSUFFICIENT_LISTING_HISTORY` (126d) | **`SELECTED #54`** | **`SELECTED #55`** | TPEx→TWSE 轉板（`2023-12-19`），實證連續 `1,759` 交易日，均成交值 `19.77` 億 |
| `6806` | 森崴能源 | `UNKNOWN_LISTING_AGE` (20d) | **`SELECTED #69`** | **`SELECTED #70`** | 完整歷史實證 `636` 交易日，均成交值 `17.02` 億 |
| `5371` | 中光電 | `UNKNOWN_LISTING_AGE` (20d) | **`SELECTED #145`** | **`SELECTED #146`** | 完整歷史實證 `1,826` 交易日，均成交值 `9.19` 億 |
| `2809` | 京城銀 | `UNKNOWN_LISTING_AGE` (20d) | **`SELECTED #196`** | **`SELECTED #197`** | 完整歷史實證 `1,826` 交易日，均成交值 `6.14` 億 |
| `5347` | 世界 | `SELECTED #32`（漏攔停牌） | **`SUSPENDED_IN_LOOKBACK_WINDOW`** | **`SELECTED #32`** | `2024-06-05` 停牌（無買賣委託簿）；嚴格版剔除、替代版保留 |
| `1102` | 亞泥 | `RANK_BEYOND_200 #234` | **`SUSPENDED_IN_LOOKBACK_WINDOW`** | `RANK_BEYOND_200 #239` | `2024-06-05` 停牌（無買賣委託簿） |
| `6423` | 億而得-創 | `UNKNOWN_LISTING_AGE` (20d) | `UNKNOWN_LISTING_AGE` (32d) | `UNKNOWN_LISTING_AGE` (32d) | 2024-05 新上市（僅 32 日），**唯一未解之原 26 檔未知股** |
| `4736` | 泰博 | `INSUFFICIENT_LISTING_HISTORY` (123d) | `BELOW_MIN_AVG_TURNOVER` | `BELOW_MIN_AVG_TURNOVER` | 轉板驗證通過（`1,826` 日），均量 `3,727` 萬未達門檻 |
| `8476` | 台境* | `INSUFFICIENT_LISTING_HISTORY` (161d) | `BELOW_MIN_AVG_TURNOVER` | `BELOW_MIN_AVG_TURNOVER` | 轉板驗證通過（`1,773` 日），均量 `681` 萬未達門檻 |
| `6873` | 泓德能源 | `UNKNOWN_LISTING_AGE` (20d) | `RANK_BEYOND_200 #559` | `RANK_BEYOND_200 #561` | 實證 `322` 日，均量 `1.03` 億，排在 200 名外 |
| `1101` | 台泥 | `SELECTED #200` | `RANK_BEYOND_200 #204` | `RANK_BEYOND_200 #205` | 修正舊文件誤植：`#200` 為 `1101`（`5.639` 億）、`#201` 為 `2613` 中櫃（`5.635` 億）、`#202` 為 `1402` 遠東新（`5.585` 億）；納入 5 檔並剔除 `5347` 後名次順移 +4 |

> 原本 26 檔 `UNKNOWN_LISTING_AGE` 標的已有 **25 檔** 依 `2017–2024` 交易所實證完成判定（3 檔入選前 200），僅剩 `6423`（2024-05 新掛牌）維持 `UNKNOWN_LISTING_AGE`。

---

## 4. 存活者偏差検証與剩餘風險

本階段確實成功保留並選入 **24 檔** 事後下市／終止掛牌的歷史成分股（無現行清單濾網）：

- **TWSE 官方確認下市（15 檔）**：含 `6452` 康友-KY（14 個月，2021-04 下市）、`2448` 晶電（23/24 個月）、`2456` 奇力新（30 個月）、`2823` 中壽（20 個月）、`5264` 鎧勝-KY、`6251` 定穎、`2358` 廷鑫、`1701` 中化、`2888` 新光金、`6288` 聯嘉、`2809` 京城銀，以及 4 檔 **2026 才下市** 之未來下市股（`1589`、`2314`、`3454`、`6806`，在 2019–2025 皆正確遮蔽未來下市日）。TWSE `0` 檔遺漏。
- **TPEx 行情提前終止（9 檔，缺官方批次下市表）**：`3202` 樺晟、`4803` VHQ-KY、`4947` 昂寶-KY、`5317` 凱美、`5349` 先豐、`5820` 日盛金、`6238` 勝麗、`6457` 紘康、`8406` 金可-KY。

**不可宣稱零存活者偏差**，剩餘風險如下：
1. 缺乏 TPEx 官方批次下市表，難以區分上述 9 檔 TPEx 終止掛牌的精確下市日、公告日與處置方式（下市歸零 vs 併購換股）。
2. 每月仍有 `0`～`4` 檔 `UNKNOWN_LISTING_AGE`（共 `70/84` 月標記 `is_provisional`）。
3. 尚未取得公司事件／下市清算殘值，因此 Stage B 必須對這 `24` 檔歷史下市股建立明確終端報酬／清算規則。
4. 現行 `security_master` 產業別仍為最新快照，非 PIT 歷史產業分類。
