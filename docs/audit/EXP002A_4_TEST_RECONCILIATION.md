# EXP002A.4 — 六項失敗測試獨立分類與對帳報告（Test Reconciliation）

- **稽核日期**：2026-12-24（Asia/Taipei）
- **稽核依據**：針對 Session A 回報 `300 passed, 1 skipped, 6 failed`（含並行新增 4B 測試前之全套執行結果）逐一執行獨立檢核，將全部 6 項失敗依四類標準（`A. Production defect`、`B. Obsolete bug reproduction test`、`C. Incorrect independent reference`、`D. Legitimate contract change`）精確判定並完成稽核測試對帳。
- **測試紀律聲明**：零修改任何生產程式碼；零使用 `skip` / `xfail`；零刪除重要驗證或降低精確度；僅更新 `tests/audit/` 中已證實過時、有參照錯誤或需反映已驗證契約變更之測試，並額外新增前導零（`0050`）、TWSE 非 PIT 名稱回填與版本化終端事件回歸測試。

---

## 一、六項失敗測試分類總表

| # | 失敗測試位置與名稱 | 獨立判定分類 | 處理方式 | 最終結果 |
|---|---|---|---|---|
| **1** | `tests/audit/exp002a/test_exp002a_pit_leakage_and_defects.py::test_audit_001_tpex_to_twse_transfer_evicted_even_with_multiyear_evidence` | **B. Obsolete bug reproduction test** | 轉換為正向回歸測試（改名 `test_audit_001_tpex_to_twse_transfer_retains_multiyear_listing_evidence`，保留歷史 pilot 唯讀紀錄驗證） | **PASS** |
| **2** | `tests/audit/exp002a/test_exp002a_pit_leakage_and_defects.py::test_audit_003_duplicate_symbol_date_breaks_permutation_invariance` | **B. Obsolete bug reproduction test** | 轉換為正向回歸測試（改名 `test_audit_003_duplicate_symbol_date_preserves_permutation_invariance`，驗證位元級等價與衝突記錄） | **PASS** |
| **3** | `tests/audit/exp002a/test_exp002a_pit_leakage_and_defects.py::test_audit_005_ticker_reuse_evidence_bleed_when_new_issuer_lacks_ipo` | **B. Obsolete bug reproduction test** | 轉換為正向回歸測試（改名 `test_audit_005_ticker_reuse_blocks_predecessor_evidence_bleed`，驗證新發行人僅保留 30 日並判為 `UNKNOWN_LISTING_AGE`） | **PASS** |
| **4** | `tests/audit/exp002a/test_exp002a_pit_leakage_and_defects.py::test_audit_006_provider_revision_timestamp_guard_and_sm_same_effective_date_order` | **B. Obsolete bug reproduction test** | 轉換為正向回歸測試（改名 `test_audit_006_provider_revision_guard_and_sm_same_effective_date_determinism`，驗證前後順序位元級一致與主檔衝突記錄） | **PASS** |
| **5** | `tests/audit/exp002a/test_exp002a_2_historical_audit.py::test_audit_2a2_004_stage_b_plan_union_row_count_matches_actual_stage_a_data` | **C. Incorrect independent reference** | 修正參照端 `pd.read_csv(..., dtype={"symbol": str})` 保留 `"0050"` 前導零，驗證 `961` 普通股（`1,987,284`）＋ `0050`（`2,189`）＝ `1,989,473`，並新增獨立前導零回歸測試 | **PASS** |
| **6** | `tests/audit/exp002a/test_exp002a_2_historical_audit.py::test_independent_84_month_decimal_universe_reconstruction` | **D. Legitimate contract change（附帶 P2 方法論保留意見）** | **不複製生產 250 日同名橋接規則**：保留保守 60 日獨立參照並強制 84 個月 Top 200 成分股／排名／成交額／收盤價零差異，同時顯性對帳並嚴格限定排除碼差異僅能為已稽核之 4 檔低流動長停牌股（`3089`/`4712`/`5259`/`6131`）共 42 列；另新增獨立風險測試揭露 TWSE 非 PIT 名稱回填缺陷（`AUDIT-EXP002A4-001`） | **PASS** |

---

## 二、逐項獨立審查明細（7 項必填欄位）

### 失敗 #1：`test_audit_001_tpex_to_twse_transfer_evicted_even_with_multiyear_evidence`
- **Original purpose**：重現 EXP002A 初版稽核缺陷 `EXP002A-AUD-001`（TPEx→TWSE 轉板股如 `6446` 藥華藥雖具 1,500 日交易紀錄，卻因較晚之 TWSE 上市日期遭誤踢出宇宙）。
- **Original assertion**：呼叫 `_assess_listing_sessions_pit(official_listing_date=2024-01-25, evidence_observed_sessions=1500, ...)` 後斷言舊版錯誤行為 `assert status == "KNOWN_INELIGIBLE"`、`assert sess == 100`。
- **Current production behavior**：回傳 `("KNOWN_ELIGIBLE", 1500, "EVIDENCE_CONTINUOUS_LISTING_OVERRIDES_BOARD_TRANSFER")`。
- **Independent expected behavior**：連續跨市場之同一經濟主體累積交易日 `1,500 >= 252` 必須判為 `KNOWN_ELIGIBLE`，絕不得被轉板日期歸零。
- **Classification**：**B. Obsolete bug reproduction test**。
- **Evidence**：`test_exp002a_pit_leakage_and_defects.py:204-213` 仍斷言修復前之錯誤狀態；`EXP002A.2` 與 `EXP002A.4` 均已獨立驗證 `6446`（#53）、`6472`（#54）及全期 16 檔轉板股正確入選。
- **Recommended action**：已轉為正向回歸測試 `test_audit_001_tpex_to_twse_transfer_retains_multiyear_listing_evidence`，斷言 `KNOWN_ELIGIBLE`、`1500` 與 `EVIDENCE_CONTINUOUS_LISTING_OVERRIDES_BOARD_TRANSFER`，並保留對唯讀歷史 pilot 快照的取證檢核。

### 失敗 #2：`test_audit_003_duplicate_symbol_date_breaks_permutation_invariance`
- **Original purpose**：重現初版 `EXP002A-AUD-003`（重複 `(symbol, date)` 導致 `1101` 入選結果隨列置頂／置尾順序翻轉）。
- **Original assertion**：斷言 `res_a`（置尾）不含 `1101`（`is False`）而 `res_b`（置頂）含 `1101`（`is True`）。
- **Current production behavior**：全序 `mergesort` 搭配明確來源與欄位決定性排序，使 `res_a` 與 `res_b` 完全位元級一致（均包含 `1101`）且記錄 `conflicting_price_keys >= 1`。
- **Independent expected behavior**：任何輸入列排列順序下，選股結果與排名必須 100% 位元級一致（permutation invariant），並輸出衝突診斷。
- **Classification**：**B. Obsolete bug reproduction test**。
- **Evidence**：`test_exp002a_pit_leakage_and_defects.py:251-258` 斷言修復前之順序相依漏洞；`universe.py:837-855` 已採 12 鍵全序 `mergesort`。
- **Recommended action**：已轉為正向回歸測試 `test_audit_003_duplicate_symbol_date_preserves_permutation_invariance`，以 `assert_frame_equal` 驗證 `membership_df` 與 `rankings_df` 零差異並確認衝突診斷計數。

### 失敗 #3：`test_audit_005_ticker_reuse_evidence_bleed_when_new_issuer_lacks_ipo`
- **Original purpose**：重現初版 `EXP002A-AUD-005`（股票代號重用 `2432` 在新發行人缺官方 IPO 日時錯誤繼承前手 280 個交易日，合計 `310 >= 252` 遭誤入選）。
- **Original assertion**：斷言舊版洩漏結果 `assert len(res.membership_df) == 1`、`listing_sessions_est == 310`。
- **Current production behavior**：於前手下市日 `2018-09-01` 強制切斷，新發行人僅計得 `30` 個交易日，正確排除為 `UNKNOWN_LISTING_AGE`（`membership_df.empty`）。
- **Independent expected behavior**：代碼重用之新發行人絕不可繼承前手下市前之交易歷史，在僅有 30 個交易日且無官方 IPO 日時應排除為 `UNKNOWN_LISTING_AGE`。
- **Classification**：**B. Obsolete bug reproduction test**。
- **Evidence**：`test_exp002a_pit_leakage_and_defects.py:347-349` 斷言舊版錯誤入選；`universe.py:1178-1183` 嚴格以前手 `delisting_date` 截斷 `min_allowed_cal_pos`。
- **Recommended action**：已轉為正向回歸測試 `test_audit_005_ticker_reuse_blocks_predecessor_evidence_bleed`，斷言 `res.membership_df.empty`、`exclusion_reason == "UNKNOWN_LISTING_AGE"` 且 `listing_sessions_est == 30`。

### 失敗 #4：`test_audit_006_provider_revision_timestamp_guard_and_sm_same_effective_date_order`
- **Original purpose**：前半驗證遲到修訂阻斷，後半重現初版 `security_master` 同 `(symbol, effective_date)` 無決定性排序（正序 `src_a`/`src_b` 排除 `2330`、反序則入選 `2330`）。
- **Original assertion**：後半斷言 `res_fwd.membership_df.empty` 且 `res_rev_sm.membership_df["symbol"].tolist() == ["2330"]`（故意斷言前後順序矛盾）。
- **Current production behavior**：`_resolve_pit_security_master()` 採 11 鍵全序 `mergesort`（含 `_src_apply_order` 與 `_src_norm`），使正序與反序輸入產出位元級完全相同之 `membership_df` 與 `exclusions_df`，並記錄 `security_master_same_effective_date_conflicts >= 1`。
- **Independent expected behavior**：主檔同日衝突必須完全與輸入列順序無關，並留下審計衝突紀錄。
- **Classification**：**B. Obsolete bug reproduction test**。
- **Evidence**：`test_exp002a_pit_leakage_and_defects.py:403-404` 預期反序翻轉；`universe.py:437-453` 已建立完整全序 tie-breaking。
- **Recommended action**：已轉為正向回歸測試 `test_audit_006_provider_revision_guard_and_sm_same_effective_date_determinism`，保留前半 PIT 守衛驗證並將後半改為位元級順序不變性與衝突診斷斷言。

### 失敗 #5：`test_audit_2a2_004_stage_b_plan_union_row_count_matches_actual_stage_a_data`
- **Original purpose**：驗證 Stage B 資源計畫之 `stage_b_union_total_return_rows` 等於 Stage A `daily_prices.parquet` 針對全部 962 檔（961 成分股 ＋ `0050` 基準）的真實列數（原本生產計畫以 `* 0.82` 低估為 `1,728,915`）。
- **Original assertion**：`assert actual_rows == planned_rows`，其中測試第 759 行以 `pd.read_csv(HIST_OUT_DIR / "historical_constituent_union.csv")` **未指定 `dtype={"symbol": str}`**，算得 `actual_rows = 1,987,284`。
- **Current production behavior**：`historical.py` 動態自 Stage A 實測全部 962 檔（保留字串 `"0050"`）得到 **`1,989,473`** 列（`961` 普通股 `1,987,284` ＋ `0050` 基準 `2,189` ＝ `1,989,473`）。
- **Independent expected behavior**：直接從 Stage A Parquet 以字串重算驗證：961 檔普通股精確 `1,987,284` 列、`0050` 基準精確 `2,189` 列、962 檔合計精確 **`1,989,473`** 列；測試端漏傳 `dtype={"symbol": str}` 導致 `"0050"` 被 pandas 推斷為整數 `50` 而在 `isin()` 比對中漏失 `2,189` 列。
- **Classification**：**C. Incorrect independent reference**（獨立稽核測試本身的 CSV 型別推斷錯誤；生產端 `1,989,473` 完全正確！）。
- **Evidence**：實測 `pd.read_csv("historical_constituent_union.csv")["symbol"].dtype == int64` 且 `0050` 變成 `50`；加上 `dtype={"symbol": str}` 後 `1,987,284 + 2,189 == 1,989,473 == planned_rows`。
- **Recommended action**：已修正測試端改傳 `dtype={"symbol": str}`，同時分項斷言 `961` 成分股（`1,987,284`）、`0050`（`2,189`）與 `962` 合計（`1,989,473`），並新增 `test_audit_2a2_004_leading_zero_symbol_regression_across_csv_artifacts` 永久防護前導零截斷。

### 失敗 #6：`test_independent_84_month_decimal_universe_reconstruction`
- **Original purpose**：獨立以 50 位 `Decimal` 重建 84 個月 × 雙政策（嚴格版與替代版）全部 16,800 筆成分股及 158,199 筆排除原因，核對與生產產出是否零誤差。
- **Original assertion**：使用保守固定門檻 `max_gap=60`（無長停牌橋接），於第 572 行斷言 `assert prod_excl_by_m[mk] == indep_excl`；在 `2019-03` 遇見 `6131` 時回報 `prod='INSUFFICIENT_PRICE_HISTORY' != indep='UNKNOWN_LISTING_AGE'`。
- **Current production behavior**：為回應 `AUDIT-EXP002A2-005`，EXP002A.4 引入 `60 < gap <= 250` 且前後名稱相同即橋接規則，使 4 檔無官方 IPO 日且長期停牌之低流動舊股（`3089`, `4712`, `5259`, `6131`）共 42 筆紀錄由 `UNKNOWN_LISTING_AGE` 改判為真實流動性／價格排除碼，令 `provisional_months` 由 `70` 降至 `66`；全部 84 個月 Top 200 成分股、排名、20 日均成交額與收盤價皆零差異。
- **Independent expected behavior**：
  - 本身屬針對 `AUDIT-EXP002A2-005` 的合法契約演進，**但獨立稽核審查發現「以 `daily_prices.name` 相同作為單一發行人橋接證據」在 TWSE 市場存在嚴重結構性瑕疵（`AUDIT-EXP002A4-001`）**：TWSE `MI_INDEX` 會將**最新公司名稱回填覆寫至所有歷史日期**（全體 1,442 檔 TWSE 標的在 2017–2025 均只有 `1` 個名稱，例如 `2887` 於 `2017-01-03` 即顯示 2025 年合併後新名「台新新光金」），因此 TWSE 之「名稱相同」並非真正 PIT 發行人身分證據！
  - 因此獨立參照**不應盲從複製生產的 250 日同名橋接規則**，而應保留保守 60 日獨立參照，驗證全部 84 個月 Top 200 零差異、全部非橋接 `158,157` 筆排除碼 100% 精確一致，且嚴格鎖定差異集精確等於已稽核之 `{3089, 4712, 5259, 6131}` 共 42 筆。
- **Classification**：**D. Legitimate contract change**（並衍生 1 項新獨立稽核議題 `AUDIT-EXP002A4-001` 供未來架構精進）。
- **Evidence**：全期 Stage A 共 25 處 `gap > 60`；在 84 個月中，除該 4 檔 42 筆低流動股排除碼轉移外（均遠低於 Top 200 門檻，0 筆影響入選），其餘 `33,600` 筆入選列（嚴格＋替代）與 `158,157` 筆排除列均 100% 精確一致。
- **Recommended action**：已更新獨立測試保留保守 60 日參照並顯性檢核 42 列邊界不變量，並新增 `test_audit_2a2_005_long_suspension_name_bridging_risks_and_twse_name_backfill` 明確鎖定 TWSE 名稱回填事證與邊界風險。
