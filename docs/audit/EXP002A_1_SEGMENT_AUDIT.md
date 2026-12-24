# EXP002A.1 分段總報酬指數（Segmented Total Return Series）獨立稽核報告

- **稽核日期**：2026-12-23
- **稽核標的**：`EXP002A.1` 分段總報酬指數（Schema 版本 `twquant_tri_v2_segmented`，`tri_segment_id`）
- **稽核邊界與隔離紀律**：
  - **零修改生產程式碼**（`src/` 與 `experiments/` 全數原樣保留，供 Session A 獨立處置）。
  - **零修改既有市場資料集**（`./data` 與 `outputs/exp001_momentum/baseline_2024_2025/` 完全未動，實盤驗證全部針對 `./data/exp002a_1_segmented_isolated` 執行）。
  - **零修改 universe 選股程式碼**。
  - 所有預期值皆由獨立 50 位有效數字 `Decimal` 帳本重新建構（不重用生產端分段建構邏輯）。
- **最終放行結論**：**CONDITIONAL GO（有條件放行）**
  - **允許放行範圍**：針對一般不支援公司行動（如 `RIGHTS_ISSUE`、`CAPITAL_REDUCTION` 缺條款）之離線研究與歷史資料回補，EXP002A.1 之核心分段數學公式、跨段阻斷、PIT 隔離、實盤 9 檔覆蓋恢復（`2888`、`3481` 及 7 檔未受影響標的）經獨立 `Decimal` 帳本驗證**精確無誤（`max_rel_err <= 9.02e-16`、跨段零洩漏）**。
  - **放行前提條件（Session A 必修正項目）**：進入全市場 2015+ 歷史回補前，**必須修復 2 項 P1 生產缺陷**（`AUDIT-EXP002A1-001`：`MERGER` 未驗證公司主體連續性即靜默自動重啟新區段；`AUDIT-EXP002A1-002`：首列為停牌且未覆蓋時增量重算靜默自 `UNVERIFIED_CORPORATE_ACTIONS` 恢復為 `VALID`），並建議併同修復 3 項 P2 缺陷（`AUDIT-EXP002A1-003` ~ `005`）。

---

## 一、分段財務契約獨立審查（Contract Review）

逐項驗證九大財務語意要求：

| 編號 | 財務契約要求 | 實作驗證位置 | 獨立審查結論 | 關鍵證據與備註 |
|---|---|---|---|---|
| 1 | 不支援事件必須中斷報酬連續性 | `adjustments.py:685-733` | **PASS** | 遇 `UNSUPPORTED_CORPORATE_ACTION` 立即關閉當前段，標記 `is_adjustment_valid=False`、`tri_segment_id=-1`、`total_return_index=NaN`。 |
| 2 | 不支援事件本身必須維持無效 | `adjustments.py:697-728`、`555-594` | **PASS** | 單一與連續不支援事件當日皆為 `is_adjustment_valid=False`、`tri_segment_id=-1`，且 `raw_close` 原樣不變。 |
| 3 | 新區段僅能自可信價格開啟 | `adjustments.py:358-460`、`554-682` | **PASS** | 重啟日須同時通過：(a) `(prev_valid_date, row_date]` 完整公司行動覆蓋、(b) 有限正收盤價 `raw_c > 0`、(c) 該區間無新增不支援或無效事件。若斷點後緊接停牌（`NaN` close），維持等待至下一個可信交易日。 |
| 4 | 新區段必須以明確基準指數起始 | `adjustments.py:638-678` | **PASS** | 重啟日固定設 `total_return_index = base_index`（預設 `100.0`）、`cum_share_factor = 1.0`、`tr_open_entry = base_index * (raw_o / raw_c)`。 |
| 5 | 新區段首日之日報酬必須不可用 | `adjustments.py:662-666`、`validator.py:1243-1251` | **PASS** | 新區段首日明確輸出 `daily_total_return = NaN` 且 `tr_open_exit = NaN`（避免前段持股於重啟日開盤出場產生跨段偽報酬）。（註：Series 最初首列 `seg=0` 維持 `daily_total_return = 0.0` 與既往 P1.2B 契約相容。） |
| 6 | 區段識別碼不可重新連接無關歷史期間 | `adjustments.py:638`、`validator.py:1231-1251` | **PARTIAL（見 P2 `AUDIT-EXP002A1-005`）** | 生產計算端 `current_segment_id += 1` 嚴格遞增且不跳號（連續不支援事件仍僅遞增 1）。**但 `DataValidator` 僅檢核有效列非遞減**，無法攔截遭竄改／毀損而於斷點後重用同一 `tri_segment_id`（例如 `[0, -1, 0, 0]`）的資料集。 |
| 7 | 涉及合併（`MERGER`）之標的須具備已驗證主體連續性或明確分離 | `adjustments.py:686-692`、`corporate_actions.py:34` | **FAIL（見 P1 `AUDIT-EXP002A1-001`）** | 生產程式碼對所有 `UNSUPPORTED_CORPORATE_ACTION`（含 `MERGER`）一視同仁自動開啟 `seg=1`，**完全未檢查合併前後是否為同一法律／經濟主體**，亦無顯式主體分離機制（詳見問題清單）。 |
| 8 | 缺覆蓋（Missing coverage）不得被靜默當作可恢復或受支援事件 | `adjustments.py:358-400`、`1238-1268` | **PARTIAL（見 P1 `AUDIT-EXP002A1-002`）** | 全量計算路徑嚴格將缺覆蓋納入 `unresolved_broken_status = UNVERIFIED_CORPORATE_ACTIONS`，永不自動重啟。**但增量計算路徑在 `clean_prefix` 首列為停牌且未覆蓋時**（`valid_close_rows.empty == True`），因 `init_state = None` 遺失 `unresolved_broken_status`，次日竟靜默轉為 `VALID / seg=0 / TRI=100.0`！ |
| 9 | 不可產出任何跨區段報酬 | `adjustments.py:917-953`、`factors.py:411-425`、`engine.py:395-404, 764-784` | **PASS** | `compute_tri_window_return()`、EXP001 `compute_momentum_from_view()`、EXP001B 向量化動能與前瞻報酬引擎、以及 `compute_open_to_open_holding_return()` 皆嚴格阻斷任何跨段／跨不支援事件視窗，實測跨段有效筆數精確為 **`0`**。 |

> **補充觀察（不支援事件日當天開盤進場）**：經檢查 `compute_open_to_open_holding_return(entry_date=break_date, exit_date>break_date)`，因該函式語意為「於 `entry_date` 除權息後開盤買進，僅套用嚴格區間 `(entry_date, exit_date]` 內之公司行動」，實盤上 `2888` 於 `2024-07-11`（現增除權日）開盤進場至 `07-12` 及 `3481` 於 `2024-08-26`（減資換發新股恢復交易日）開盤進場至 `08-27` 皆由 scalar fallback 回傳 `VALID`。就財務經濟學而言，除權息後／換股後開盤進場者確實不享有舊股權益，且價格已反映新股基礎；惟由於 `2024-07-11` 與 `2024-08-26` 在 TRI 表上為 `seg=-1`，其前瞻標籤並不會被用於任何動能因子分位數（因 `decision_date = 2024-07-10` 對應 `entry_date = 2024-07-11` 在分位數評估時若涉及 `entry_date` 當日不支援事件，建議 Session A 在文件明確載明「`entry_date == break_date` 之 post-ex 開盤進場是否納入研究樣本」之政策）。

---

## 二、既有五項失敗獨立稽核測試分類與處置紀錄

開局重現 `./venv/bin/uv run pytest tests/audit -v`：`105 passed, 5 failed`。經逐一審核，分類與處置如下：

| # | 原失敗測試 | 歸類 | 獨立判定依據 | 處置與 Before / After 契約對照 |
|---|---|---|---|---|
| 1 | `tests/audit/p1_2b/test_golden_reference.py::test_case_o_unsupported_or_invalid_corporate_actions[CAPITAL_REDUCTION-...]` | **B（合法財務契約變更）** | `CAPITAL_REDUCTION` 缺條款屬單一主體已知不支援公司行動；`d1` 維持無效（`seg=-1, TRI=NaN`），`d2` 開啟 `seg=1`（`TRI=100, daily_ret=NaN, tr_open_exit=NaN`）且 `d0→d2` 回傳 `CROSS_SEGMENT_DISCONTINUITY`，財務語意正確。 | **已更新參考引擎與測試**。<br>**Before**：斷言 `d2` 永久 `is_adjustment_valid=False`。<br>**After**：同時驗證 `d1` 維持無效、`d2` 精確吻合雙獨立分段 Decimal 參考（`seg=1, TRI=100, daily_ret=NaN, tr_open_exit=NaN`）、且 `compute_tri_window_return(d0, d2)` 嚴格阻斷並回報 `CROSS_SEGMENT_DISCONTINUITY`（`INVALID_EVENT` 案例則仍強制永久無效）。 |
| 2 | `tests/audit/p1_2b/test_golden_reference.py::test_case_o_unsupported_or_invalid_corporate_actions[RIGHTS_ISSUE-...]` | **B（合法財務契約變更）** | 同上，現金增資不改變公司法律主體，斷點後可安全重啟新區段。 | **已更新參考引擎與測試**（同上強化斷言）。 |
| 3 | `tests/audit/p1_2b/test_golden_reference.py::test_case_o_unsupported_or_invalid_corporate_actions[MERGER-...]` | **A（生產缺陷：`AUDIT-EXP002A1-001`）** | `MERGER` 涉及公司主體合併／吸收／存續消滅，**欠缺已驗證主體連續性證明時不得靜默重啟新區段**。 | **保留為失敗測試（FAIL）**，不妥協放寬斷言，連同獨立缺陷回歸測試 `test_audit_seg_001_*` 正式回報 Session A。 |
| 4 | `tests/audit/p1_2b_final/test_randomized_and_real_market.py::test_2500_randomized_scenarios_against_independent_chronological_ledger` | **B（合法財務契約變更）** | 隨機產生器僅注入 `RIGHTS_ISSUE` 與 `CAPITAL_REDUCTION`；舊版 `independent_ledger.py` 採永久無效契約。 | **已升級獨立帳本與測試**。<br>**Before**：不支援事件後永久 `is_valid=False`。<br>**After**：`independent_ledger.py::run_close_to_close_ledger()` 獨立實作分段投資人世代帳本（保留 `allow_segment_recovery` 參數）；測試逐列核對 `tri_segment_id`、重啟日 `daily_total_return=NaN` 與 `tr_open_exit=NaN`、同段開盤比率精確度，並對所有跨段端點額外驗證 `compute_tri_window_return()` 必回報 `CROSS_SEGMENT_DISCONTINUITY`。 |
| 5 | `tests/audit/p1_2b_final/test_randomized_and_real_market.py::test_real_nine_symbol_dataset_independent_ledger_reverification` | **B（合法財務契約變更）** | 本機 `./data` 實體表仍為舊版未分段表（無 `tri_segment_id`），而 `PointInTimeDataLoader.view()` 依新契約強制 PIT 即時重算為分段版；舊測試 line 399 斷言 `2888` 於 `2024-08-01` 仍為 `UNSUPPORTED_CORPORATE_ACTION`。 | **已升級測試並強化斷言**。<br>**Before**：僅驗 `2024-08-01` 為 `False` 與兩組 `hp`。<br>**After**：依實體表 schema 核對全 9 檔；在 PIT `view()` 上明確逐日驗證 `2024-07-10`（`seg=0, VALID`）、`2024-07-11`（`seg=-1, UNSUPPORTED_CORPORATE_ACTION, TRI=NaN`）、`2024-07-12`（`seg=1, TRI=100, daily_ret=NaN, tr_open_exit=NaN`）、`2024-08-01`（`seg=1, VALID`）、以及 `2024-07-10 → 2024-08-01` 必為 `CROSS_SEGMENT_DISCONTINUITY`，並保留 `hp_2888`/`hp_3481` 阻斷驗證。 |

> **零測試被刪除、跳過（skip）或標記 xfail**；所有修改過之測試均具備與原測試相等或更強之財務斷言。

---

## 三、獨立 50 位 `Decimal` 數值重構驗證結果

### 3.1 2,500 組隨機對抗情境（`seed=20261223`，分段獨立帳本）

| 指標 | 數值 |
|---|---:|
| 隨機情境數 | `2,500`（`11,033` 筆公司行動） |
| 有效 TRI 觀測筆數（含 `578` 次新區段重啟） | `21,931` |
| 拒絕／無效 TRI 觀測筆數（停牌＋不支援斷點） | `3,166` |
| TRI 最大絕對誤差 / 最大相對誤差 | **`9.948e-14`** / **`9.015e-16`** |
| 日總報酬（`daily_total_return`）最大絕對誤差 | **`4.441e-16`** |
| 有效直接開盤對開盤持有期筆數（拒絕筆數） | `1,902`（`598`） |
| 直接開盤對開盤最大絕對 / 相對誤差 | **`3.886e-16`** / **`4.258e-16`** |
| 同段 `tr_open_exit / tr_open_entry` 驗證筆數與最大相對誤差 | `1,392` 筆 / **`8.328e-16`** |
| 跨段端點對 `compute_tri_window_return()` 阻斷次數 / 漏阻斷數 | `114` / **`0`** |
| 不變量失敗數 | **`0`** |

### 3.2 專項邊界與突變測試（`tests/audit/exp002a/test_exp002a_1_segment_audit.py`）

| 驗證情境 | 測試結果 | 說明 |
|---|---|---|
| 多重不連續斷點（`seg 0 → -1 → 1 → -1 → 2`） | **PASS** | 區段號唯一單調遞增，全組跨段對均阻斷 |
| 連續相鄰不支援事件（`d2` 現增＋`d3` 減資） | **PASS** | 兩日皆 `seg=-1`，`d4` 開啟 `seg=1` 不跳號 |
| 停牌日不支援事件（`d6` 停牌＋減資 → `d7` 復牌 → `d8` 停牌 → `d9` 重啟） | **PASS** | `d6=MISSING_EX_DATE_PRICE`、`d7=UNSUPPORTED`、`d8=MISSING_PRICE`、`d9=seg 2` |
| 恢復區段內受支援事件（`seg 1` 除息、`seg 2` 1 拆 2） | **PASS** | 與 50 位 `Decimal` 帳本精確一致（`< 1e-12`） |
| 歷史事件修訂（不支援→已驗證、不支援→無效） | **PASS** | 全量與增量完全一致 |
| 缺覆蓋不自動恢復（`UNVERIFIED_CORPORATE_ACTIONS`） | **PASS（全量） / FAIL（增量首列停牌，`AUDIT-EXP002A1-002`）** | 全量嚴格阻斷，增量於特定邊界存在缺陷 |
| 歷史市場資格異動（`EMERGING → TWSE`） | **PASS（過濾） / FAIL（增量 `TPEX → TWSE` 標籤更新，`AUDIT-EXP002A1-004`）** | 不合格市場嚴格隔離；但同為合格市場內轉板之增量 `market` 欄位未更新 |
| 視窗獨立性（自 `seg 1` 首日起算 vs 完整序列） | **PASS** | 區段內所有 TRI 比值差異 `< 1e-14` |
| PIT 未來資料突變隔離 | **PASS** | 修改未來價格與新增未來不支援事件後，歷史 `as_of` 視圖位元級一致 |
| 增量切換 `allow_segment_recovery` 模式 | **FAIL（`AUDIT-EXP002A1-003`）** | `_find_earliest_dirty_index()` 未檢核模式切換 |

---

## 四、實盤隔離資料獨立驗證（`./data/exp002a_1_segmented_isolated`）

### 4.1 原始價格不可變性與未受影響標的核算

- `daily_prices` 與原 `./data` 位元級一致（`dp_orig.equals(dp_iso) == True`）。
- 全部 `2,793` 筆合格列之 `raw_open / raw_high / raw_low / raw_close` 與 `daily_prices` 100% 精確相等（`0` 筆差異）。
- 全 9 檔逐列以獨立 50 位 `Decimal` 分段帳本重算：**`2,793 / 2,793` 列 `tri_segment_id`、`is_adjustment_valid`、`total_return_index`、`daily_total_return`、`tr_open_entry`、`tr_open_exit` 全部精確通過（容差 `< 1e-12`）**。
- 7 檔未受影響標的（`0050`、`1563`、`1701`、`2317`、`2330`、`2884`、`6488`）及 `2888`/`3481` 原有效列與舊版 `./data` 差異精確為 **`0.0`**。

### 4.2 `2888` 與 `3481` 實盤覆蓋恢復與動能／前瞻報酬對照表

| 指標 | `2888` 修正前 | `2888` 修正後（恢復） | `3481` 修正前 | `3481` 修正後（恢復） | 獨立帳本核對結果 |
|---|---:|---:|---:|---:|---|
| 有效 TRI 列數 | 125 | **240（`+115`）** | 148 | **394（`+246`）** | **100% 精確一致**（`2888` 另含 `2024-08-22` 停牌列 `MISSING_PRICE / seg=-1`） |
| 區段集合 `tri_segment_id` | — | `[-1, 0, 1]` | — | `[-1, 0, 1]` | `2888`: `07-11` 斷、`07-12` 啟 `seg=1`；`3481`: `08-26` 斷、`08-27` 啟 `seg=1` |
| **`MOM_20`** 有效視窗數 | 105 | **199（`+94`）** | 128 | **354（`+226`）** | 全數有效值與獨立 Decimal 帳本一致（`< 1e-12`） |
| **`MOM_60`** 有效視窗數 | 65 | **120（`+55`）** | 88 | **274（`+186`）** | 全數有效值與獨立 Decimal 帳本一致（`< 1e-12`） |
| **`MOM_120`** 有效視窗數 | 5 | **5（`+0`）** | 28 | **154（`+126`）** | 全數有效值與獨立 Decimal 帳本一致（`2888` `seg=1` 僅 115 日故為 +0） |
| 跨斷點動能視窗有效數 / 總數 | — | **`0` / 203** | — | **`0` / 203** | **零跨段洩漏** |
| **`Forward 1D`** 有效標籤數 | 237 | **237（`+0`）** | 392 | **392（`+0`）** | 全數有效標籤與獨立開盤帳本一致（`max_diff <= 2.22e-16`） |
| **`Forward 5D`** 有效標籤數 | 229 | **229（`+0`）** | 384 | **384（`+0`）** | 全數有效標籤與獨立開盤帳本一致（`max_diff <= 4.44e-16`） |
| **`Forward 10D`** 有效標籤數 | 219 | **219（`+0`）** | 374 | **374（`+0`）** | 全數有效標籤與獨立開盤帳本一致（`max_diff <= 6.66e-16`） |
| **`Forward 20D`** 有效標籤數 | 199 | **199（`+0`）** | 354 | **354（`+0`）** | 全數有效標籤與獨立開盤帳本一致（`max_diff <= 5.55e-16`） |
| 跨斷點前瞻標籤有效數 / 總數 | — | **`0` / 36** | — | **`0` / 36** | **零跨段洩漏**（`2888` 36 筆全 `UNSUPPORTED`；`3481` 16 筆 `UNSUPPORTED` + 20 筆停牌 `MISSING_ENTRY_PRICE`） |

> **為什麼 Forward 1D/5D/10D/20D 有效數為 `+0`？** 因為 EXP001 基線原本即透過 `compute_open_to_open_holding_return()` 直接依 `(entry_date, exit_date]` 計算前瞻標籤（不依賴 TRI 連續性），因此在修正前 `2888`/`3481` 斷點後的同段前瞻標籤本就有效。導入分段 TRI 後，**EXP001B 向量化引擎現可直接於 `seg=1` 走快速路徑（`vec_valid=10,708`，`scalar_fallback` 由原本斷點後全數退回驟降至僅 `60` 筆）**，且數值與舊基線及獨立 Decimal 帳本完全吻合（誤差 `<= 1.33e-15`）。
>
> **3481 恢復後除息驗算（`2025-05-22` 現金股利 `1.0 TWD`）**：`2025-05-21` 收 `14.10`（`seg=1`）→ `2025-05-22` 收 `13.15`（`seg=1`），獨立 50 位 Decimal 核算 `(13.15 + 1.0) / 14.10 - 1 = +0.0035460992907801418...`，系統輸出 `+0.0035460992907800915`（IEEE-754 float64 1-ULP 內精確吻合）。
>
> **文件／輸出檔小幅不一致備註**：`outputs/exp002a_1_tri_segments/real_data_verification.json` 記錄 `validator_total_return_ready: false`（因 `verify_tri_segments.py:118` 僅單獨驗證 `datasets=("total_return_prices",)`，未納入 `daily_prices` 致 `raw_price_ready=False`），而對完整隔離目錄執行 `validator.validate_storage(iso_storage)` 則確為 `errors=0, warnings=6, raw_price_ready=True, adjusted_price_ready=True, total_return_ready=True`（與 `EXP002A_1_COVERAGE_COMPARISON.md` 摘要相符）。

---

## 五、新發現生產缺陷摘要（完整細節見 `EXP002A_1_SEGMENT_ISSUES.md`）

| 編號 | 嚴重度 | 模組位置 | 缺陷摘要 |
|---|---|---|---|
| **AUDIT-EXP002A1-001** | **P1** | `adjustments.py:685-696` | `MERGER` 未驗證公司主體連續性即自動開啟新區段 `seg=1` |
| **AUDIT-EXP002A1-002** | **P1** | `adjustments.py:1251-1268` | 首列為停牌且缺公司行動覆蓋時，增量重算靜默將次日自 `UNVERIFIED_CORPORATE_ACTIONS` 翻轉為 `VALID` |
| **AUDIT-EXP002A1-003** | **P2** | `adjustments.py:965-1111` | `_find_earliest_dirty_index()` 忽略 `allow_segment_recovery` 模式切換，導致增量與全量分歧 |
| **AUDIT-EXP002A1-004** | **P2** | `adjustments.py:1037-1048` | `_find_earliest_dirty_index()` 未比對歷史 `market` 欄位異動（如 `TPEX → TWSE`），增量輸出保留陳舊市場別 |
| **AUDIT-EXP002A1-005** | **P2** | `validator.py:1231-1264` | `DataValidator` 未檢核跨不支援斷點後 `tri_segment_id` 是否嚴格遞增，無法攔截 `[0, -1, 0, 0]` 區段重連 |

---

## 六、獨立審計測試執行總結

- 本次新增／更新之獨立稽核檔案：
  - 更新：[tests/audit/p1_2b/reference_engine.py](../../tests/audit/p1_2b/reference_engine.py)
  - 更新：[tests/audit/p1_2b/test_golden_reference.py](../../tests/audit/p1_2b/test_golden_reference.py)
  - 更新：[tests/audit/p1_2b_final/independent_ledger.py](../../tests/audit/p1_2b_final/independent_ledger.py)
  - 更新：[tests/audit/p1_2b_final/test_randomized_and_real_market.py](../../tests/audit/p1_2b_final/test_randomized_and_real_market.py)
  - 新增：[tests/audit/exp002a/test_exp002a_1_segment_audit.py](../../tests/audit/exp002a/test_exp002a_1_segment_audit.py)
- 執行結果（針對 EXP002A.1 相關 31 項獨立稽核測試）：**`25 passed, 6 failed`**
  - 原 5 項失敗測試中，**4 項屬合法契約更新並已驗證通過**（含 2,500 組隨機帳本與 9 檔實盤重算），**1 項（`MERGER`）確認為生產缺陷並保留失敗**。
  - 新增 9 項獨立分段稽核測試中，**4 項核心數值與實盤全面驗證全部通過**，**5 項新發現生產缺陷回歸測試按設計保留為失敗**，待 Session A 修復後轉綠。
