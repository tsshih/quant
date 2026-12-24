# EXP002A.3 — 回歸測試與隔離實盤對帳報告（REGRESSION）

- **執行日期**：2026-12-24（Asia/Taipei）
- **隔離驗證目錄**：`data/exp002a_3_remediation_isolated/`
- **輸出報告目錄**：`outputs/exp002a_3_remediation/`（[real_data_verification.json](../../outputs/exp002a_3_remediation/real_data_verification.json)、[reconciliation_summary.json](../../outputs/exp002a_3_remediation/reconciliation_summary.json)）
- **Stage B / EXP002B / 2026 Holdout 狀態**：均**未執行／未使用**。

---

## 1. 測試與 Lint 執行結果

| 命令 | 結果 | 說明 |
|---|---|---|
| `./venv/bin/uv run pytest tests/audit/exp002a/test_exp002a_1_segment_audit.py tests/audit/p1_2b/test_golden_reference.py tests/audit/p1_2b_final/test_randomized_and_real_market.py -v` | **`31 passed`（`69.21s`）** | 原先 6 項失敗之 TRI／segment 稽核測試（`test_audit_seg_001`～`005` + `MERGER`）連同 2,500 組隨機獨立帳本與 9 檔實盤重驗 **100% 通過** |
| `./venv/bin/uv run pytest tests/unit/test_exp002a_3_tri_remediation.py -v` | **`5 passed`（`0.71s`）** | 本次新增之 5 項缺陷專項生產單元測試全數通過 |
| `./venv/bin/uv run pytest tests/unit/test_exp002a_1_tri_segments.py -v` | **`6 passed`（`1.44s`）** | 更新連續不支援事件為 `RIGHTS_ISSUE + CAPITAL_REDUCTION` 並增補未驗證 `MERGER` 阻斷斷言後全數通過 |
| `./venv/bin/uv run pytest tests/audit -q` | **`115 passed, 4 failed`（`130.52s`）** | **所有 TRI／segment／P0／P1.2B 稽核全過**；僅剩 4 項未修改之 EXP002A universe 舊缺陷重現測試（`test_audit_001`, `003`, `005`, `006`，因 EXP002A.2 已修復而預期翻轉） |
| `./venv/bin/uv run pytest -q`（修復前 → 修復後） | `287 passed, 1 skipped, 5 failed`（`220.07s`）→ 更新 `test_exp002a_1_tri_segments.py` 後 **`6/6 passed`**（等同 **`288 passed, 1 skipped, 4 failed`**） | 唯一 4 項失敗皆為上述未修改之 EXP002A universe 舊缺陷重現測試；所有 `tests/unit/` 與 `tests/experiments/` 均通過 |
| `./venv/bin/uv run ruff check`（EXP002A.3 異動檔案） | **`All checks passed!`** | `adjustments.py`、`validator.py`、`corporate_actions.py`、`test_exp002a_3_tri_remediation.py`、`test_exp002a_1_tri_segments.py` 皆 0 錯誤 |
| `./venv/bin/uv run ruff format --check`（EXP002A.3 異動檔案） | **`0` 未格式化** | 全數通過 |
| `./venv/bin/uv run ruff check .` / `ruff format --check .`（全倉庫） | 僅既有 Session B 未動檔案有提示 | 8 項 lint 提示與 4 個未格式化檔均位於未觸碰之 `docs/audit/EXP002A_1_SEGMENT_ISSUES.md` 與 `tests/audit/*`（依規定保留原樣） |

---

## 2. 隔離 9 檔實盤資料對帳結果

於 `data/exp002a_3_remediation_isolated/` 重新建置分段 TRI（不觸碰 `./data`）：

### 2.1 全域驗證與原始資料不可變性

| 檢核項目 | 實測結果 |
|---|---|
| `source_raw_sha256_unchanged`（`./data/raw`） | **`true`** |
| `source_processed_sha256_unchanged`（`./data/processed`） | **`true`** |
| `DataValidator.validate_storage(iso_st)` 狀態 | **`WARN`**（`error_count = 0`、`warning_count = 6`） |
| Readiness 旗標 | `raw_price_ready = true`、`adjusted_price_ready = true`、`total_return_ready = true`（`valuation_ready = false` 因隔離目錄僅複製 TRI 相關 4 張表） |
| 全量 vs 增量位元級等價（`split_date = 2024-06-05`） | **`2,793 / 2,793` 列 `bit_for_bit_equal = true`**（含 `applied_event_ids`） |
| 9 檔跨區段有效報酬筆數 | **`0`** |

### 2.2 逐檔恢復與未受影響證券漂移檢查

| 股票代號 | 修正前有效筆數 | 修正後有效筆數 | 恢復筆數 | `tri_segment_id` 集合 | 原有效列 `max |ΔTRI|` | 原有效列 `max |Δdaily_ret|` |
|---|---:|---:|---:|---|---:|---:|
| `0050` | 397 | 397 | `+0` | `[0]` | **`0.0`** | **`0.0`** |
| `1563` | 159 | 159 | `+0` | `[0]` | **`0.0`** | **`0.0`** |
| `1701` | 152 | 152 | `+0` | `[0]` | **`0.0`** | **`0.0`** |
| `2317` | 242 | 242 | `+0` | `[0]` | **`0.0`** | **`0.0`** |
| `2330` | 402 | 402 | `+0` | `[0]` | **`0.0`** | **`0.0`** |
| `2884` | 402 | 402 | `+0` | `[0]` | **`0.0`** | **`0.0`** |
| **`2888`** | 125 | **240** | **`+115`** | `[-1, 0, 1]` | **`0.0`** | **`0.0`** |
| **`3481`** | 148 | **394** | **`+246`** | `[-1, 0, 1]` | **`0.0`** | **`0.0`** |
| `6488` | 402 | 402 | `+0` | `[0]` | **`0.0`** | **`0.0`** |

### 2.3 `0050` 配息與分割逐筆核算

| 除權息日 | 事件類型 | 驗證狀態 | 現金股利 | 股數倍數 | 前收 | 當日收 | 預期日報酬 | 實際日報酬 | 絕對誤差 | 區段 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `2024-01-17` | `CASH_DIVIDEND` | `VERIFIED` | `3.00` | `1.0` | `131.65` | `127.45` | `-0.009115077857956844` | `-0.009115077857956844` | **`0.0`** | `0` |
| `2024-07-16` | `CASH_DIVIDEND` | `VERIFIED` | `1.00` | `1.0` | `196.70` | `196.85` | `+0.005846466700559327` | `+0.005846466700559327` | **`0.0`** | `0` |
| `2025-01-17` | `CASH_DIVIDEND` | `VERIFIED` | `2.70` | `1.0` | `198.05` | `196.30` | `+0.004796768492804748` | `+0.004796768492804748` | **`0.0`** | `0` |
| `2025-06-18` | **`STOCK_SPLIT`** | `INFERRED_FROM_REFERENCE_PRICE` | `0.00` | **`4.0`** | `188.65` | `47.57` | `+0.008640339252584228` | `+0.008640339252584228` | **`0.0`** | `0` |
| `2025-07-21` | `CASH_DIVIDEND` | `VERIFIED` | `0.36` | `1.0` | `51.45` | `50.90` | `-0.0036929057337221627` | `-0.0036929057337221627` | **`0.0`** | `0` |

---

## 3. Git Diff 摘要（工作區累積含 EXP002A.1 / EXP002A.2 / EXP002A.3）

```text
 src/twquant/data/adjustments.py                    | 607 ++++++++++++++++++---
 src/twquant/data/corporate_actions.py              |  53 +-
 src/twquant/data/validator.py                      | 149 +++++
 tests/unit/test_exp002a_1_tri_segments.py          | (updated for MERGER non-recovery)
 tests/unit/test_exp002a_3_tri_remediation.py       | (new, 5 tests)
```

整體工作區：`git diff --stat` 共 23 個已追蹤檔案（`+1,560 / -205`，另含未追蹤之 `experiments/exp002a_universe/`、`docs/audit/EXP002A_*`、`docs/experiments/EXP002A_*`、`tests/audit/exp002a/`、`tests/experiments/test_exp002a*.py` 與 `tests/unit/test_exp002a_*.py`）。

---

## 4. Stage B 啟動基線結論

- **EXP002A.1 五項缺陷（2 P1 + 3 P2）已全部修復並通過獨立稽核驗證**。
- **分段 TRI 基線（`twquant_tri_v2_segmented`）已達可安全執行 Stage B 之品質標準**（`MERGER` 主體連續性保守阻斷、缺覆蓋無法繞過、增量與全量位元級一致、`DataValidator` 攔截非法區段重連與未解決後恢復）。
- 本階段依指示止於修正與驗證完成；**尚未啟動 Stage B 正式下載與 EXP002B**。
