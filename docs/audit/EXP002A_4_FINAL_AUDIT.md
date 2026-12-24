# EXP002A.4 — 歷史宇宙 PIT 修復與終端事件契約最終獨立稽核報告（Final Audit）

- **稽核日期**：2026-12-24（Asia/Taipei）
- **稽核範圍**：
  1. EXP002A.4 歷史宇宙 PIT 修復最終驗收（`AUDIT-EXP002A2-001` ～ `005`）、6 項失敗測試獨立定性與正向回歸轉換、`0050` 前導零實證、長停牌同名橋接深度審查、Strict & Alternative 84 個月獨立重建對帳與全倉品質閘門。
  2. EXP002A.4B 終端事件規格審查補強：`TERMINAL-001`（前瞻報酬契約統一對齊 EXP001C `T close → T+1 open → T+1+H open`）與 `TERMINAL-002`（24 檔全版本化歷史事件修訂與嚴格 PIT 切換）。
- **隔離紀律聲明**：
  - **零修改任何生產程式碼**（`src/` 與 `experiments/` 未異動）。
  - **零修改既有研究資料**、**未執行 Stage B 全量下載**、**未執行 EXP002B 因子研究**、**零使用 2026 Holdout 行情**。
  - 僅更新並新增 `tests/audit/` 與 `docs/audit/` 獨立稽核產物（零 `skip`、零 `xfail`、零降低精度）。

---

## 一、五項最終獨立就緒判定（GO / CONDITIONAL GO / NO-GO）

| # | 驗收面向 | 最終判定 | 核心依據與放行條件 |
|---|---|---|---|
| **1** | **Historical universe correctness** | **GO** | 獨立 50 位 `Decimal` 重建全部 84 個月（`2019-01`～`2025-12`）× 雙政策（Strict 與 Alternative）：**`33,600` 筆成分股列（16,800 × 2）達零成分股差異、零排名差異、`max_abs_turnover_diff = 0.0`、`max_abs_close_diff = 0.0`、`zero_2026_holdings = true`**；Strict 84/84 個月精確滿足互斥會計合計不變量（`0` 溢額）；`961` 普通股 ＋ `0050` ＝ `962` 檔聯集與 Stage A 真實列數 **`1,989,473`**（`1,987,284 + 2,189`）100% 精確吻合。（附帶 P2 建議：補落盤 Alternative 月度摘要表 `AUDIT-EXP002A4-003`。） |
| **2** | **PIT correctness** | **CONDITIONAL GO** | **核心 PIT 引擎缺陷（`AUDIT-EXP002A2-001` 與 `002`）已 100% 修復驗證**：`_series_to_utc_ns()` 明確轉單位至 UTC 奈秒（阻斷遲到 1 µs 與 `NaT`、正確放行等於 cutoff 之 UTC/台北時間戳）；重複鍵 `(symbol, date)` 嚴格執行「先 PIT 過濾 → 再決定性去重 → 再市場過濾」，未來修訂與未來 `EMERGING` 修訂對 `6446` 年資與選股皆零影響。<br>**附帶 1 項 P2 條件（`AUDIT-EXP002A4-001`）**：EXP002A.4 新增之 `60 < gap <= 250` 同名橋接依賴 `daily_prices.name`，但獨立實證發現 **TWSE `MI_INDEX` 會將最新名稱回填至所有歷史日期（`0 / 1,442` 檔 TWSE 有歷史改名軌跡，`2887` 於 `2017-01-03` 即顯示 `台新新光金`）**，故 TWSE 名稱並非 PIT 身分證明。所幸現行 84 個月宇宙 Top 200 受影響為 `0` 筆，但後續應改以官方統編／ISIN 與復牌公告替代，絕不可擴大依賴 `daily_prices.name`。 |
| **3** | **Stage B raw acquisition readiness** | **CONDITIONAL GO** | Stage A `4,501` 原始檔與 `4,426,308` 列完整性 100% 驗證；Stage B `962` 檔動態實測列數（`1,989,473`）、SI/IEC 儲存容量分離（`985.22 MB` / `939.58 MiB`）與 API 估算（`1,952` 次、免費 Token `~3.2h`）均已對帳無誤。<br>**啟動下載前唯一必修條件（`AUDIT-EXP002A4-002`, P1）**：將 **`2887I`（台新辛特，`2025-07-24..2025-12-31`）** 加入 Stage B 公司行動抓取清單（由 `962` 增為 **`963`** 檔；可選併納 `2883B`, `3716`, `3717`），以確保 `2888` 於 `2025-07` 合併對價之完整覆蓋。 |
| **4** | **Stage B TRI construction readiness** | **CONDITIONAL GO** | `EXP002A.3` 分段 TRI 修復（`AUDIT-EXP002A1-001`..`005`）與 `EXP002A.4B` Rev 2 終端報酬規格契約（對齊 EXP001C Open-to-Open ＋ 49 列版本化修訂 `terminal_event_revisions.csv`）皆已定案。<br>**放行建置條件**：(1) Stage B Raw 完成下載（含 `2887I`）並寫入完整 `DataCoverage` 及 `TWTB8U` 面額變更交叉驗證；(2) 對 8 檔存續合併主體（`2887`, `2327`, `2883`, `2890`, `2375`, `4958`, `6271`, `2363`）之 `MERGER` / `identity_continuity_verified` 依 `EXP002A.3` 契約審核落實；(3) 維持原股與新設投控（`3714`/`3715`/`3716`/`3717`）嚴格不串接 TRI。 |
| **5** | **EXP002B research readiness** | **NO-GO（暫緩，待前置工程完成）** | 歷史宇宙與規格契約皆已就緒，但 EXP002B 正式因子研究啟動前仍必須完成三項工程：(1) 執行 Stage B Raw 下載（`962 + 2887I`）與 TRI 建置；(2) 依 `EXP002A_4B_TERMINAL_SPEC.md` Rev 2（`T close → T+1 open → T+1+H open`）與版本化 `terminal_event_revisions.csv` 落地實作生產終端結算模組並通過 `2448`/`2888` 黃金開盤對開盤測試；(3) 確認研究回測層絕不使用非 PIT 最新 `industry` 快照做歷史產業中性化。 |

---

## 二、`AUDIT-EXP002A2-001` ～ `005` 獨立重新驗證總表

| 原問題編號 | 原嚴重度 | 獨立重驗結論 | 實證證據 |
|---|---|---|---|
| **`AUDIT-EXP002A2-001`** | P1 | **VERIFIED FIXED** | 獨立測試確認：`datetime64[us, Asia/Taipei]` 遲到 **`1 µs`**（`18:00:00.000001+08:00`）嚴格阻斷；精確 cutoff 之 UTC 等價時間（`10:00:00+00:00`）正確可見；`NaT` / `None` / 非法字串均回傳 `valid=False` 嚴格阻斷（即使為選股日唯一列亦不會繞過）；1970 年前負 epoch 正常比較；`test_audit_2a2_001` **PASS**。 |
| **`AUDIT-EXP002A2-002`** | P1 | **VERIFIED FIXED** | 審查 `universe.py:891-931, 1200-1223` 並獨立實測：全域重複鍵獨立分流至 `dup_ev_by_sym`，每月嚴格執行 `PIT filter -> mergesort dedup -> _in_scope`；對 `6446` 注入 200 筆未來修訂與未來 `EMERGING` 修訂均零影響年資與選股；`test_audit_2a2_002` **PASS**。 |
| **`AUDIT-EXP002A2-003`** | P2 | **VERIFIED FIXED** | `monthly_universe_summary.csv` 全部 **`84 / 84` 個月**精確滿足 `selected + sum(all 15 excluded_*) == total_observed_securities`（最大溢額 `0`）；另獨立實測 Alternative 樣本月與 `validation.json` 亦為 `0` 溢額；`test_audit_2a2_003` **PASS**。 |
| **`AUDIT-EXP002A2-004`** | P3 | **VERIFIED FIXED** | 直接從 Stage A `daily_prices.parquet` 以字串重算：`961` 普通股 ＝ **`1,987,284`** 列、`0050` 基準 ＝ **`2,189`** 列、`962` 檔合計 ＝ **`1,989,473`** 列，與 `resource_estimate.json` 完全一致；SI（`MB/GB`）與 IEC（`MiB/GiB`）、`measured/estimated`、`raw/processed/derived`、`network/disk` 明確分離。修正測試端 `dtype={"symbol": str}` 後 `test_audit_2a2_004` 與新增前導零回歸測試皆 **PASS**。 |
| **`AUDIT-EXP002A2-005`** | P3 | **FIXED WITH RESERVATION（衍生 `AUDIT-EXP002A4-001`, P2）** | 4 檔無官方 IPO 日長停牌舊股（`3089`/`4712`/`5259`/`6131`）42 筆紀錄改判真實流動性／價格排除碼，`provisional_months` 由 `70 → 66`，Top 200 影響為 `0`；惟獨立審查揭露 **TWSE `MI_INDEX` 回填最新名稱並非 PIT 證據**（詳見 §四）。 |

---

## 三、六項失敗測試分類結論摘要

完整 7 欄位逐項分析見 [EXP002A_4_TEST_RECONCILIATION.md](EXP002A_4_TEST_RECONCILIATION.md)：
- **0 項 `A. Production defect`**（本次 6 項失敗中無一源於生產引擎錯誤）。
- **4 項 `B. Obsolete bug reproduction test`**（`test_audit_001`, `003`, `005`, `006` 仍斷言 EXP002A 初版修復前的舊錯誤）→ 全數轉換為正向回歸測試並通過。
- **1 項 `C. Incorrect independent reference`**（`test_audit_2a2_004` 讀取 `historical_constituent_union.csv` 漏設 `dtype={"symbol": str}`，將 `"0050"` 轉為 `50` 漏計 `2,189` 列）→ 修正為字串讀取並新增前導零回歸測試。
- **1 項 `D. Legitimate contract change`**（`test_independent_84_month_decimal_universe_reconstruction` 寫死 `max_gap=60`，於 `6131` 排除碼與 EXP002A.4 長停牌橋接規則分歧）→ 保留保守 60 日獨立參照不抄寫生產規則，顯性驗證全部 84 個月 Top 200 零差異與 42 筆受稽核低流動股邊界差異。

---

## 四、長停牌同名橋接規則（`60 < gap <= 250`）深度獨立審查

對 Stage A `2017–2025` 全市場 `4,426,308` 列掃描出**全部 `25` 處 `gap > 60` 交易日之缺口**（涵蓋 `21` 檔證券，間隔 `65`～`207` 日），執行七大情境審查：

| 審查情境 | 獨立實證與行為判定 | 結論 |
|---|---|---|
| **1. 同發行人長停牌（無官方 IPO）** | `3089`(118d), `4712`(121d), `5259`(69d), `6131`(207d) 共 4 檔在現行規則下全數橋接（42 筆由 `UNKNOWN_LISTING_AGE` 改判流動性／價格排除），Top 200 影響 **`0`** | 結果巧合正確，但 TWSE `5259`/`6131` 的「同名」實為非 PIT 回填 |
| **2. 同名但不同發行人（缺 `delisting_date`）** | 合成測試實證：若兩發行人同名且主檔遺漏前手下市日、間隔 120 日，生產程式回傳 `bridged=True, cnt=290`（**假陽性誤橋接**） | 名稱不足以排除同名代碼重用 |
| **3. 代碼重用（具 `delisting_date`）** | `2432`（前手 `2008-09-01` 下市）由 `min_allowed_cal_pos` 硬切斷，即使同名亦無法跨越 | 若主檔完整則安全；若缺 TPEx 歷史下市日則脆弱 |
| **4. 同發行人長停牌期間更名** | 實證 TPEx `3073`（`2020-08-18` `凱柏實業` → `2021-02-19` `天方能源`，122d）為**同公司改名**而非代碼重用，卻遭切斷（**假陰性**；幸有官方 `listing_date=2007-10-08` 未誤殺） | 名稱變更無法區分「改名」與「代碼重用」 |
| **5. 合併／重組（含存續更名）** | `2887`、`2883`、`2375` 在 TWSE 歷史底帶 2017 起即被覆寫為最新合併後名稱 | **名稱不具主體連續性證明力** |
| **6. 缺漏市場資料（非真停牌之資料遺失）** | 若未來資料源漏抓 65～250 日行情，同名橋接會將資料缺口誤標為 `+LONG_HALT_BRIDGED` | 必須結合官方停牌公告或完整日期覆蓋證明 |
| **7. 未來發行人名稱洩漏（最關鍵發現）** | **全市場 `1,442` 檔 TWSE 標的在 `2017–2025` 中 `0` 檔有超過 1 個名稱**（直接核驗原始 `twse_mi_index/20170103.json.gz` 確認交易所 API 本身即回填最新名稱） | **確認構成 P2 方法論瑕疵（`AUDIT-EXP002A4-001`）**：不得將 TWSE 名稱相同視為 PIT 身分證據 |

**保守替代方案**：未來建置主檔時應納入公司唯一識別碼（營利事業統一編號 `tax_id` / ISIN）與交易所官方停牌／復牌公告；在未取得唯一識別碼前，切勿擴大依賴 `daily_prices.name` 進行任何主體連續性或合併識別。

---

## 五、Strict 與 Alternative 雙政策歷史對帳與診斷欄位空值說明

- **獨立重建驗證結果**：
  - **Strict（84 個月）**：`16,800` 成分股列、`961` 聯集、零成分股／排名／成交額／收盤價差異、`66` 個 provisional 月份（`9` 檔共 `96` 筆 `UNKNOWN_LISTING_AGE`）、`84 / 84` 個月互斥合計溢額 `0`、`1603`（`2024-04`）為唯一新增 `+LONG_HALT_BRIDGED` 註記之入選列。
  - **Alternative（`min_traded=18`，84 個月）**：`16,800` 成分股列、`961` 聯集（與 Strict 聯集完全相同）、零成分股／排名／成交額／收盤價差異；實證 `validation.json` 與抽樣重跑確認 `provisional_months = 66`、`all_months_mutually_exclusive_accounting = true`（`acct_diff = 0`）。
- **為何 `exp002a4_monthly_reconciliation.csv` 中 Alternative 12 個診斷欄位全為空值？**
  - 根因確認（`AUDIT-EXP002A4-003`, P2）：[historical.py](../../experiments/exp002a_universe/historical.py#L851-L910) 僅落盤 Strict 的 `monthly_universe_summary.csv`（含完整 15 項排除計數與 `is_provisional`）及 `universe_exclusions.csv`，並未持久化 Alternative 的 `coverage_summary_df` 或 `exclusions_df`（僅於 `monthly_universe_summary.csv` 併入 4 個 Alternative 摘要欄），因此離線對帳 CSV 無法填入 Alternative 逐月診斷欄。

---

## 六、EXP002A.4B 補強審查摘要（`TERMINAL-001` & `TERMINAL-002`）

完整前後對帳見 [EXP002A_4B_CONTRACT_RECONCILIATION.md](EXP002A_4B_CONTRACT_RECONCILIATION.md)：
1. **`TERMINAL-001`（Open-to-Open 契約統一）**：`EXP002A_4B_TERMINAL_SPEC.md` 已升級為 Rev 2，嚴格統一至 `EXP001C` 正式研究契約（`signal = T close → entry = T+1 open → exit = T+1+H open`），明確禁止 close-to-close TRI ratio；完整定義七大標籤狀態並重算 `terminal_event_impact.csv`（可觀測訊號受影響視窗由 `72` 筆更新為 **`80`** 筆：`1D=4, 5D=12, 10D=22, 20D=42`，拆分為 `ENTRY_UNAVAILABLE=8`、`EXIT_SETTLEMENT_PENDING=44`、`SETTLEMENT_COMPLETED=28` [其中 `2888` 14 筆待 Stage B 納 `2887I`]、`UNRESOLVED_TERMINAL_VALUE=0`、`RIGHT_CENSORED=0`，另含 `T > last_trade` 20 日 × 4 期 ＝ `80` 筆 `ENTRY_UNAVAILABLE`）。
2. **`TERMINAL-002`（版本化歷史事件修訂）**：普查全 24 檔並建立 **`49` 列**不可變版本表 [terminal_event_revisions.csv](terminal_event_revisions.csv)，除 `2888`（`2024-08-22` `0.6022` → `2024-09-11 20:00` `0.6720 + 0.175×2887I` → `2025-06-27` 官方排程）外，另查明 **`2809`**（`1.15 → 1.2375`）、**`5820`**（`12.41 → 11.71`）與 **`5317`**（`1.165 → 1.1541`）三檔實質對價修訂，以及 4 檔基準日改期與 `3454` 跨期公告，全數通過 PIT 版本切換自動化測試。

---

## 七、最終全倉品質閘門實測執行結果

所有指令均於最終檔案狀態下真實執行完畢，零失敗、零 Lint 錯誤、零格式差異：

| 品質閘門指令 | 實測輸出 | 狀態 |
|---|---|---|
| `./venv/bin/uv run pytest tests/audit -q` | **`134 passed in 236.27s (0:03:56)`**（`0 failed`, `0 skipped`） | **PASS** |
| `./venv/bin/uv run pytest -q` | **`313 passed, 1 skipped in 310.81s (0:05:10)`**（唯一 skipped 為預設停用之 live API 整合測試 `tests/integration/test_live_market_data.py:25`） | **PASS** |
| `./venv/bin/uv run ruff check .` | **`All checks passed!`**（`0 errors`） | **PASS** |
| `./venv/bin/uv run ruff format --check .` | **`162 files already formatted`**（`0 unformatted`） | **PASS** |
