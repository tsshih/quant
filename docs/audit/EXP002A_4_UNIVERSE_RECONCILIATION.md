# EXP002A.4 — 84 個月歷史宇宙離線重建與基線逐月對帳報告

- **執行日期**：2026-12-24
- **資料來源**：100% 離線重用既有 `data/exp002a_historical/processed/`（**零重新下載**、**零 2026 holdout 資料**）
- **對帳基準快照**：[outputs/exp002a_2_baseline_snapshot/](file:///home/tsshih/mygits/quant/outputs/exp002a_2_baseline_snapshot)（EXP002A.2 原始產出）
- **新產出目錄**：[outputs/exp002a_2_historical/](file:///home/tsshih/mygits/quant/outputs/exp002a_2_historical)
- **逐月對帳明細（168 列 = 84 個月 × 雙政策）**：[exp002a4_monthly_reconciliation.csv](file:///home/tsshih/mygits/quant/docs/audit/exp002a4_monthly_reconciliation.csv)（副本：[outputs/exp002a_2_historical/exp002a4_monthly_reconciliation.csv](file:///home/tsshih/mygits/quant/outputs/exp002a_2_historical/exp002a4_monthly_reconciliation.csv)）

---

## 1. 總覽：Before / After 關鍵指標對帳

| 指標 | EXP002A.2 基線 | EXP002A.4 重建 | 差異 / 說明 |
|---|---:|---:|---|
| 建構月份 / 持有月範圍 | `84`（`2019-01`..`2025-12`） | `84`（`2019-01`..`2025-12`） | `0`（零 2026 洩漏） |
| Strict `membership_df` SHA-256 | 一致 | 一致（`True`） | **位元級完全相同** |
| Alternative `membership_df` SHA-256 | 一致 | 一致（`True`） | **位元級完全相同** |
| 成分股集合差異總數（Strict + Alt） | — | **`0`** | `168 / 168` 月零差異 |
| Top 200 排名順序差異總數（Strict + Alt） | — | **`0`** | `168 / 168` 月零差異 |
| 20 日均成交額最大絕對差異 | — | **`0.0` TWD** | 完全一致 |
| 選股日收盤價最大絕對差異 | — | **`0.0` TWD** | 完全一致 |
| 已入選股 `listing_sessions_est` 差異 | — | **`0`** | 完全一致 |
| Strict / Alt 成分股聯集（不含 `0050`） | `961` / `961` | `961` / `961` | `historical_constituent_union.csv` 100% 相同 |
| 合計不變量違反月數（`selected + sum(excl) != observed`） | **`70 / 84`**（最大溢額 `+11`） | **`0 / 84`** | **`AUDIT-EXP002A2-003` 完全修復** |
| `provisional_months`（Strict / Alt） | `70` / `70` | **`66`** / **`66`** | **減少 `4` 個月**（見 §3） |
| Strict `UNKNOWN_LISTING_AGE` 總筆數 | `138`（`13` 檔） | **`96`**（`9` 檔） | **減少 `42` 筆**（`4` 檔長停牌股回歸真實排除碼） |
| Strict 排除碼異動月份 / 筆數 | — | `32` 個月 / **`42` 筆** | 全數來自 `AUDIT-EXP002A2-005` 4 檔長停牌股 |
| 建構 Wall-clock 耗時 | `115.44s` | `182.71s` | `+67.27s`（PIT-first 重複鍵檢測 + 發行人名稱追蹤） |
| 峰值記憶體（Peak RSS） | `4,605.84 MiB` | `5,031.75 MiB` | `+425.91 MiB` |

---

## 2. 排除碼異動逐項解釋（42 筆 / 32 個月，全數源自 `AUDIT-EXP002A2-005`）

原 `max_continuity_gap_sessions = 60` 將 4 檔**無官方 IPO 日且無任何前手下市紀錄**的單一發行人長期停牌舊股誤切為新掛牌段，導致復牌後約 12 個月落入 `UNKNOWN_LISTING_AGE`。改用「PIT 前後名稱一致且間隔 `<= 250` 交易日」的長停牌橋接後，該 4 檔均正確接續歷史上市年資並落入其真實排除原因，**零筆進入 Top 200**：

| 代號 | 停牌間隔（交易日） | 排除碼轉移（EXP002A.2 → EXP002A.4） | 影響月數 | 選股月範圍 |
|---|---:|---|---:|---|
| `3089` | `118` | `UNKNOWN_LISTING_AGE → BELOW_MIN_AVG_TURNOVER` | `9` | `2021-08..2022-06` |
| `3089` | `118` | `UNKNOWN_LISTING_AGE → INSUFFICIENT_PRICE_HISTORY` | `1` | `2021-07` |
| `3089` | `118` | `UNKNOWN_LISTING_AGE → UNKNOWN_TRADING_STATUS` | `2` | `2022-03..2022-04` |
| `4712` | `121` | `UNKNOWN_LISTING_AGE → INSUFFICIENT_PRICE_HISTORY` | `1` | `2022-02` |
| `4712` | `121` | `UNKNOWN_LISTING_AGE → UNKNOWN_TRADING_STATUS` | `11` | `2022-03..2023-01` |
| `5259` | `69` | `UNKNOWN_LISTING_AGE → INSUFFICIENT_PRICE_HISTORY` | `2` | `2019-07, 2019-11` |
| `5259` | `69` | `UNKNOWN_LISTING_AGE → UNKNOWN_TRADING_STATUS` | `3` | `2019-08..2019-10` |
| `6131` | `207` | `UNKNOWN_LISTING_AGE → BELOW_MIN_RAW_CLOSE` | `10` | `2019-05..2020-03` |
| `6131` | `207` | `UNKNOWN_LISTING_AGE → INSUFFICIENT_PRICE_HISTORY` | `1` | `2019-03` |
| `6131` | `207` | `UNKNOWN_LISTING_AGE → UNKNOWN_TRADING_STATUS` | `2` | `2019-04..2019-08` |
| **合計** | — | — | **`42`** | **`32` 個選股月** |

> 另確認代碼重用案例 **`3073`**（`2020-08-18` `凱柏實業` → `2021-02-19` `天方能源`，間隔 `122` 日）因前後名稱不同，仍嚴格執行連續性切斷保護（未誤橋接）。

---

## 3. Provisional Months 變化（70 → 66）

以下 4 個選股月因上述長停牌舊股回歸真實排除碼後，當月已無任何 `UNKNOWN_LISTING_AGE` 標的，故由 `is_provisional=True` 轉為 `False`：

- `2019-05`
- `2022-11`
- `2022-12`
- `2023-01`

剩餘 **`66` 個 provisional 月份**涵蓋 `9` 檔確實缺乏官方 IPO 日且連續觀察未滿 252 日的證券（`6589`, `6747`, `5236`, `4945`, `6806`, `6873`, `6423`, `6288`, `8497`），合計 `96` 筆 `UNKNOWN_LISTING_AGE`（其中 `6589` 台康生技在 `2020-05` / `2020-06` 確實未滿 252 日，其餘皆遠低於 `#200` 門檻）。

---

## 4. 已入選股 Provenance 顯性標記異動

全 16,800 筆 Strict 已入選列中，`listing_sessions_est` 零差異；僅 **`1` 筆**的 `listing_age_provenance` 增加長停牌橋接診斷標籤：

| 選股月 | 代號 | EXP002A.2 Provenance | EXP002A.4 Provenance |
|---|---|---|---|
| `2024-04` | `1603` | `OFFICIAL_IPO_LOWER_BOUND` | `OFFICIAL_IPO_LOWER_BOUND+LONG_HALT_BRIDGED` |

---

## 5. 互斥合計不變量修復驗證（`AUDIT-EXP002A2-003`）

- 基線 `monthly_universe_summary.csv`：`70 / 84` 個月 `sum(selected + 15 excluded_*) > total_observed_securities`（最大溢額 `+11`，精確等於 `excluded_suspended_in_window`）。
- EXP002A.4 `monthly_universe_summary.csv`：**`84 / 84` 個月精確滿足 `selected + sum(all 15 excluded_*) == total_observed_securities`**（最大溢額 `0`），且 `validation_summary["all_months_mutually_exclusive_accounting"] = True`（Strict 與 Alternative 皆通過）。

---

## 6. Stage B 聯集列數與 `0050` 前導零關鍵發現（`AUDIT-EXP002A2-004`）

| 項目 | EXP002A.2 舊估算 | Session B 稽核腳本計算 | **EXP002A.4 動態實測** | 說明 |
|---|---:|---:|---:|---|
| 成分股聯集數（含 `0050`） | `962` | `961`（漏 `0050`） | **`962`** | `961` 普通股 ＋ `0050` 基準 |
| Stage A 聯集日行情列數 | `1,728,915`（82% 粗估） | `1,987,284` | **`1,989,473`** | 差異 **`2,189` 列** ＝ `0050` 在 Stage A 的完整列數 |

> **根本原因確認**：獨立稽核測試 `test_audit_2a2_004` 使用 `pd.read_csv("historical_constituent_union.csv")` 而未指定 `dtype={"symbol": str}`，導致 `"0050"` 被轉為整數 `np.int64(50)`，進而漏計 `0050` 的 **`2,189`** 筆日行情（`1,987,284 + 2,189 = 1,989,473`）。生產程式 `historical.py` 保留 `"0050"` 字串前導零，並未為了通過該測試而剔除 `0050` 或寫死常數。
