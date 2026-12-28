# EXP003B.2 — Industry Classification Foundation & Dynamic Sector Discovery Preparation

本目錄為完全隔離之 **EXP003B.2 實驗模組**（原始 HTTP 探測回應與 L3 theme prototype DB 存於 `data/exp003b_2_foundation/`，已 gitignore）。未修改任何既有 production pipeline、Session B audit tests、`data/exp002a_*`、`data/exp003b_1_pilot/` 或 EXP003A/EXP003B.1 原檔；未重新使用已證偽之 MOPS `t21sc03` HTML，未使用 FinMind API，未存取 2026 holdout 行情。

---

## 交付檔案索引

| 檔案 | 說明 |
|---|---|
| [EXP003B_2_HISTORICAL_SOURCE_AUDIT.md](EXP003B_2_HISTORICAL_SOURCE_AUDIT.md) | Part A 官方探測結論（TWSE `MI_INDEX` 回溯覆寫改類 vs TPEx `stk_wn1430` 9/9 通過）與重建方案比較 |
| [EXP003B_2_THEME_DATABASE.md](EXP003B_2_THEME_DATABASE.md) | Part B `ProspectiveThemeDatabase` 4 表架構、9 大初始主題與快照驗證 |
| [EXP003B_2_DYNAMIC_CLUSTER_SPEC.md](EXP003B_2_DYNAMIC_CLUSTER_SPEC.md) | Part C 動態統計分群技術規格 + Part F 提前辨識與反循環論證設計 |
| [EXP003B_2_CLUSTER_TRACKING_SPEC.md](EXP003B_2_CLUSTER_TRACKING_SPEC.md) | Part D Jaccard / Overlap / Hungarian 比較與 `cluster_id` 血緣 schema |
| [EXP003B_2_SYNTHETIC_VALIDATION.md](EXP003B_2_SYNTHETIC_VALIDATION.md) | Part E 八大合成情境驗證結果（`8 / 8 PASSED`） |
| [EXP003B_2_PERFORMANCE.md](EXP003B_2_PERFORMANCE.md) | Part E `200 / 1,000 / 1,800` 檔規模基準與 7 年滾動耗時估算 |
| [EXP003B_2_C1_ACQUISITION_PLAN.md](EXP003B_2_C1_ACQUISITION_PLAN.md) | Part G `C1` `1,785` 檔終端依賴稽核、`827` 檔 / `1,654` req 估算與五大最終判定 |
| [official_industry_source_inventory.csv](official_industry_source_inventory.csv) | 18 項來源 × 12 必填欄位清冊 |
| [theme_registry.csv](theme_registry.csv) | 9 大初始前瞻主題與完整治理規則 |
| [cluster_synthetic_results.csv](cluster_synthetic_results.csv) | 8 大合成情境量化指標表 |
| [c1_incremental_manifest.json](c1_incremental_manifest.json) | Dry-run `C1` 增量請求 manifest（`824 + 3 = 827` 檔 / `1,654` req） |
| [c1_terminal_dependency_inventory.csv](c1_terminal_dependency_inventory.csv) | 全 `54` 檔 `C1` pre-2026 下市股終端依賴盤點 |
| [part_a_official_probe.py](part_a_official_probe.py) | 預算強制 TWSE/TPEx 探測器（`29/40` req）與離線分析 |
| [part_b_theme_database.py](part_b_theme_database.py) | 版本化前瞻 L3 主題資料庫原型 |
| [part_c_d_e_dynamic_clustering.py](part_c_d_e_dynamic_clustering.py) | 純 NumPy 動態分群、血緣追蹤、合成驗證與規模基準 |
| [part_g_c1_manifest_audit.py](part_g_c1_manifest_audit.py) | 離線 `C1` 終端依賴稽核與 manifest 產生器 |
| [test_exp003b_2_foundation.py](test_exp003b_2_foundation.py) | 完整隔離 pytest 測試套件 |

---

## 五大最終就緒判定

| # | 項目 | 判定 |
|---:|---|---|
| 1 | L1 historical reconstruction readiness | **`CONDITIONAL GO`** |
| 2 | L3 prospective collection readiness | **`GO`** |
| 3 | Dynamic cluster implementation readiness | **`GO`** |
| 4 | C1 incremental acquisition readiness | **`CONDITIONAL GO`** |
| 5 | Early detection research readiness | **`CONDITIONAL GO`** |

---

## 重現與驗證命令

```bash
./venv/bin/uv run python -m experiments.exp003b_2_foundation.part_a_official_probe --mode analyze
./venv/bin/uv run python -m experiments.exp003b_2_foundation.part_b_theme_database
./venv/bin/uv run python -m experiments.exp003b_2_foundation.part_c_d_e_dynamic_clustering
./venv/bin/uv run python -m experiments.exp003b_2_foundation.part_g_c1_manifest_audit
./venv/bin/uv run pytest experiments/exp003b_2_foundation/test_exp003b_2_foundation.py -v
./venv/bin/uv run ruff check experiments/exp003b_2_foundation
./venv/bin/uv run ruff format --check experiments/exp003b_2_foundation
```
