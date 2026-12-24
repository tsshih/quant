# EXP002A.4 — 最終獨立稽核問題清單（Final Issues Register）

- **稽核日期**：2026-12-24（Asia/Taipei）
- **稽核範圍**：EXP002A.4 歷史宇宙 PIT 修復驗證（`AUDIT-EXP002A2-001` ～ `005`）＋ EXP002A.4B 終端事件與契約審核（`TERMINAL-001` / `002`）
- **原 5 項議題重驗結論**：`AUDIT-EXP002A2-001`（P1）、`002`（P1）、`003`（P2）、`004`（P3）已 **`VERIFIED_FIXED`**；`AUDIT-EXP002A2-005`（P3）已實作修正但引入一項新的名稱 PIT 有效性與身分連續性限制（見下方 `AUDIT-EXP002A4-001`）。

---

## 嚴重度統計

| 嚴重度 | 數量 | 問題編號 | 是否阻斷 84 個月已產出宇宙 | 是否阻斷 Stage B Raw 下載 | 是否阻斷 Stage B TRI / EXP002B |
|---|---:|---|---|---|---|
| **P0** | **0** | — | 否 | 否 | 否 |
| **P1** | **1** | `AUDIT-EXP002A4-002`（Stage B 缺 `2887I` 後繼特別股） | 否（宇宙本身無誤） | **條件放行**（下載前將 `2887I` 加入清單） | **是（阻斷 `2888` 終端結算與 EXP002B）** |
| **P2** | **2** | `AUDIT-EXP002A4-001`（TWSE 名稱回填非 PIT 致同名橋接不足為身分證明）、`AUDIT-EXP002A4-003`（Alternative 政策排除明細與摘要未完整落地） | 否（Top 200 零差異） | 否 | 建議於正式研究前補強 |
| **P3** | **1** | `AUDIT-EXP002A4-004`（歷史文件與測試端 CSV 讀取未全面強制 `dtype={"symbol": str}` 的防呆紀律） | 否 | 否 | 否 |

---

## 詳細問題清單

### `AUDIT-EXP002A4-001`（P2 — 方法論與潛在未來資訊洩漏風險）：TWSE `MI_INDEX` 回填最新名稱，導致「60 < gap <= 250 且前後名稱相同即橋接」在 TWSE 市場不具 PIT 身分連續性效力

- **影響位置**：
  - [universe.py](../../experiments/exp002a_universe/universe.py#L615-L621)（`_compute_continuous_evidence_sessions_with_diag`）
  - [daily_prices.parquet](../../data/exp002a_historical/processed/daily_prices.parquet)（TWSE `name` 欄位源自官方歷史 `MI_INDEX` API）
- **獨立實證發現**：
  1. **TWSE 官方歷史 `MI_INDEX` API 會將公司最新名稱回填至所有歷史交易日**！經直接核對原始壓縮快取 `data/exp002a_historical/raw/twse_mi_index/20170103.json.gz` 與全量 Parquet：
     - 全市場 `1,442` 檔 TWSE 證券在 `2017–2025` 全部 9 年間，擁有 `> 1` 個名稱者精確為 **`0 / 1,442`**（相對地，TPEx `dailyQuotes` 保留了真實歷史名稱，`81 / 1,115` 檔有改名軌跡）。
     - 實例：`2887` 於 `2017-01-03` 顯示 `2025-07-24` 合併後新名 **`台新新光金`**；`2883` 於 `2017-01-03` 顯示 2024 更名後新名 **`凱基金`**；`2375` 於 `2017-01-03` 顯示 `2019-09-30` 合併後新名 **`凱美`**。
  2. **因此「前後名稱相同」在 TWSE 上既非 PIT，亦不足以作為單一發行人身分證明**：
     - **未來資訊洩漏路徑**：若某 TWSE 標的於長停牌期間發生更名／借殼／重組，因 TWSE 歷史底帶把新名稱回填到停牌之前，左右兩端永遠顯示「同名」，導致不當橋接。
     - **同名異主體風險**：若同一代碼在缺漏 `delisting_date` 的情況下由同名／相近名稱主體重用且間隔 `<= 250` 日，亦會誤橋接。
     - **同主體改名誤切（TPEx 假陰性）**：反之，TPEx `3073`（`2020-08-18` `凱柏實業` → `2021-02-19` `天方能源`，間隔 `122` 日）實為同一上市統編發行人（`listing_date=2007-10-08`）更名，卻因名稱不同被歸為代碼重用切斷（幸而其具有官方 `listing_date`，未造成選股錯誤）。
- **對現行 84 個月宇宙之實測影響**：
  - 全 84 個月 Top 200 成分股、排名、成交額與收盤價影響為 **`0` 筆**（僅影響 4 檔遠低於 Top 200 流動性門檻之低價／低量股 `3089`/`4712`/`5259`/`6131` 共 42 筆排除原因，及 `1603` 華電於 `2024-04` 增加 `+LONG_HALT_BRIDGED` provenance 註記）。
- **保守替代方案建議**：
  - **禁止將 `daily_prices.name` 單獨視為跨長停牌之發行人身分憑證**。
  - 若要安全橋接 `60 < gap <= 250` 之長期停牌，應改採**官方發行人唯一識別碼（如營利事業統一編號 `tax_id` / ISIN）＋ 官方交易所停牌／復牌公告（TWSE/TPEx halt-resume notice）**作為唯一權威依據；在缺乏 `tax_id`／官方復牌公告前，保守維持不確定性（或僅在具備官方 `listing_date <= segment_start` 且無 `prior_delisting_date` 時橋接，且在 `provenance` 中明確標註 `UNVERIFIED_NAME_BRIDGE_HEURISTIC` 而非暗示已驗證 PIT 身分）。

---

### `AUDIT-EXP002A4-002`（P1 — Stage B TRI 與 EXP002B 阻斷條件）：Stage B 962 檔清單尚未納入後繼特別股 `2887I`（台新辛特），且終端報酬結算模組尚未實作

- **來源**：`EXP002A.4B` 獨立終端事件稽核（[EXP002A_4B_TERMINAL_AUDIT.md](EXP002A_4B_TERMINAL_AUDIT.md) 與 [EXP002A_4B_TERMINAL_SPEC.md](EXP002A_4B_TERMINAL_SPEC.md) Rev 2）。
- **具體證據**：
  - `2888` 新光金入選 `2025-07` 持有月（`#128`），於 `2025-07-11` 最後交易、`2025-07-24` 以每 1 股換發 `0.6720` 股 `2887` ＋ **`0.175` 股 `2887I`（台新辛特）**。
  - 在正式 EXP001C 開盤對開盤契約下，`2888` 共有 **`14` 筆**（`+10D`: 2 筆、`+20D`: 12 筆，含選股日 `2025-06-30` 之 `+20D`：`+9.6535%`）需依 `2887 + 2887I` 籃子結算；若漏計 `2887I`，報酬符號將由 `+9.65%` 錯誤反轉為 `-3.87%`！
- **建議修復**：
  1. 啟動 Stage B 下載前，將 **`2887I`（`2025-07-24..2025-12-31`）** 納入公司行動與 TRI 獲取清單（總標的由 `962` 增為 `963` 檔；可選併納 `2883B`、`3716`、`3717` 以支援無條件全面板研究）。
  2. 依 `EXP002A_4B_TERMINAL_SPEC.md` Rev 2（對齊 EXP001C `T close → T+1 open → T+1+H open` 契約）與版本化 `terminal_event_revisions.csv` 實作生產終端結算層，再啟動 EXP002B。

---

### `AUDIT-EXP002A4-003`（P2 — 報表可稽核性缺口）：`historical.py` 未落地 Alternative 政策之完整月度覆蓋摘要與排除明細，導致 `exp002a4_monthly_reconciliation.csv` 之 Alternative 診斷欄位全部為空

- **影響位置**：
  - [historical.py](../../experiments/exp002a_universe/historical.py#L851-L910)（`run_build_historical_universe`）
  - [exp002a4_monthly_reconciliation.csv](exp002a4_monthly_reconciliation.csv)（第 86–169 列之 `base_provisional`、`new_provisional`、`base_acct_excess`、`new_acct_excess`、`*_excl_*`、`excl_reason_diff_count` 共 12 欄全為空值）
- **根因確認**：
  `historical.py` 雖在記憶體內完整建構 `alt_res`（且於 `validation.json` 寫入 `alternative_validation_summary` 的聚合布林值 `all_months_mutually_exclusive_accounting: true` 與 `provisional_months: 66`），但**落盤檔案僅持久化了 Strict 的 `monthly_universe_summary.csv` 與 `universe_exclusions.csv`**，僅在 `monthly_universe_summary.csv` 尾端附加 4 個 Alternative 簡略欄位（`alt_selected_constituents`, `alt_eligible_ordinary_stocks`, `alt_one_way_turnover`, `alt_eventually_delisted_count`）。因此任何離線對帳腳本（包含 Session A 自己的 `exp002a4_monthly_reconciliation.csv`）都無法從落盤檔案讀取 Alternative 的逐月 `is_provisional`、15 項互斥排除計數或逐股排除碼！
- **獨立實證**：經於本稽核直接重建並獨立驗證 Alternative 政策，確認其 84 個月 Top 200 成分股、排名、成交額、收盤價與互斥會計不變量皆 **100% 正確**（且 `provisional_months = 66`、`acct_diff = 0`）。
- **建議修復**：於下次重跑 `historical.py` 時，同步落盤 `monthly_universe_summary_alternative.csv`（至少含 84 個月完整 16 項互斥計數與 `is_provisional`）及選配之 `universe_exclusions_alternative.parquet`。

---

### `AUDIT-EXP002A4-004`（P3 — 防呆紀律）：跨專案 CSV 讀取 `symbol` 欄位必須強制 `dtype={"symbol": str}`

- **影響位置**：過去獨立稽核測試 `test_audit_2a2_004` 因未加 `dtype={"symbol": str}` 將 `"0050"` 靜默轉為整數 `50`，遺失 `2,189` 筆 Stage A 觀測列。
- **處置現況**：本稽核已修正 `test_exp002a_2_historical_audit.py` 並新增 `test_audit_2a2_004_leading_zero_symbol_regression_across_csv_artifacts` 永久防呆；建議於 Stage B / EXP002B 所有資料載入器統一封裝 `read_symbol_csv()` 助手強制 `dtype={"symbol": str}`。
