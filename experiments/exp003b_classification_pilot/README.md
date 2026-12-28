# EXP003B.1 — Historical Industry Classification Pilot & PIT Data Foundation

本目錄為完全隔離之 **EXP003B.1 實驗模組**，原始 HTTP 快照、fetch manifest 與 prototype Parquet 隔離於 `data/exp003b_1_pilot/`。

> **關鍵實測發現（改變專案方向）**：對官方 `mopsov.twse.com.tw` `t21sc03` 執行 20 次預算上限內之 live pilot（`18/18` HTTP `200 OK`）後，**證實其歷史靜態 HTML 均於 `2026-12-27/28` 以最新 2026-12 主檔重新產生**（100% 更名覆寫、`0` 筆實際下市股、`2019-01` 含 2023-07-03 新產業與 **`2026-06-01` `2601 -> 航運業`** 洩漏、轉板股 `6446/6472/1795` 板別提前覆寫），**全部 `18/18` 份文件誠實判定為 `RETROSPECTIVELY_REVISED`，正式否決全量抓取計畫**。

---

## 交付檔案索引

| 檔案 | 說明 |
|---|---|
| [EXP003B_1_PILOT.md](EXP003B_1_PILOT.md) | 20 次預算 HTTP 探測日誌、18 份回應 metadata / `Last-Modified` / SHA-256 與 Stage A 覆蓋率對照 |
| [EXP003B_1_CLASSIFICATION_AUDIT.md](EXP003B_1_CLASSIFICATION_AUDIT.md) | 9 大歷史稽核發現、`4947/5317/6446/2448/2888` + `2432` 對帳表與文件級誠實分類 |
| [EXP003B_1_PIT_VALIDATION.md](EXP003B_1_PIT_VALIDATION.md) | 雙時間軸 `PITClassificationStore` 設計、四類時間戳分離與 12 項獨立回歸測試矩陣 |
| [EXP003B_1_EVALUATION_ADDENDUM.md](EXP003B_1_EVALUATION_ADDENDUM.md) | 提前辨識評估補強（Onset Lead Time、Detection Delay、RCR、Pre-breakout Precision、FAR、MER、冷卻與右設限） |
| [EXP003B_1_THEME_ARCHITECTURE.md](EXP003B_1_THEME_ARCHITECTURE.md) | 9 大初始 L3 前瞻主題資料庫 4 表不可變 schema、佐證與授權合規設計 |
| [EXP003B_1_ACQUISITION_PLAN.md](EXP003B_1_ACQUISITION_PLAN.md) | Dual Universe（`C1` / `A` / `B`）、`824` 檔動態增量估算、`2883B/3716/3717` 轉為必修發現與五大最終就緒判定 |
| [pilot_industry_coverage.csv](pilot_industry_coverage.csv) | 各探測月份 × 市場 × 產業覆蓋與驗證狀態明細 |
| [pilot_classification_changes.csv](pilot_classification_changes.csv) | 跨探測月變動與觀察清單紀錄（實測 `0` 筆異動，全為 `INITIAL_OBSERVED`） |
| [pilot_audit_diagnostics.json](pilot_audit_diagnostics.json) | 完整結構化稽核數據 |
| [c1_historical_union.csv](c1_historical_union.csv) | `C1_BROAD_LIQ_10M` 84 月歷史聯集（`1,785` 檔） |
| [c1_incremental_stage_b_symbols.csv](c1_incremental_stage_b_symbols.csv) | 動態差集 `C1 - Stage B 963`（`824` 檔） |
| [c1_acquisition_estimate.json](c1_acquisition_estimate.json) | 增量 API 請求、磁碟、耗時與選配後繼股檢核 |
| [pit_classification.py](pit_classification.py) | 雙時間軸 revision-aware PIT prototype |
| [mops_pilot.py](mops_pilot.py) | 預算強制 MOPS live pilot 與離線解析稽核器 |
| [c1_stage_b_planner.py](c1_stage_b_planner.py) | 離線 Dual Universe 與 C1 Stage B 增量規劃器 |
| [test_exp003b_1_pit_classification.py](test_exp003b_1_pit_classification.py) | 12 項獨立 PIT 回歸測試 + live pilot / C1 / deliverables 整合驗證 |

---

## 五大最終就緒判定

| # | 項目 | 判定 |
|---:|---|---|
| 1 | Historical MOPS source readiness | **`NO-GO`** |
| 2 | L1 PIT reconstruction readiness | **`CONDITIONAL GO`** |
| 3 | Full classification acquisition readiness | **`NO-GO`** |
| 4 | Detection Universe readiness | **`CONDITIONAL GO`** |
| 5 | L3 prospective data collection readiness | **`GO`** |

---

## 驗證與重現命令

```bash
# 離線重跑 MOPS pilot 稽核與 prototype Parquet（零網路請求）
./venv/bin/uv run python -m experiments.exp003b_classification_pilot.mops_pilot --mode analyze

# 離線重跑 Dual Universe 與 C1 Stage B 增量規劃
./venv/bin/uv run python -m experiments.exp003b_classification_pilot.c1_stage_b_planner

# 執行獨立 PIT 回歸與整合測試
./venv/bin/uv run pytest experiments/exp003b_classification_pilot/test_exp003b_1_pit_classification.py -v

# 程式碼檢查（僅限本目錄）
./venv/bin/uv run ruff check experiments/exp003b_classification_pilot
./venv/bin/uv run ruff format --check experiments/exp003b_classification_pilot
```
