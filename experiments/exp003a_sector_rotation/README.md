# EXP003A — Industry Leadership Detection & Sector Rotation Research Preparation

本目錄為完全隔離之 **EXP003A 研究準備階段**產物，專注於資料可行性、雙時間軸 PIT 歷史產業分類架構、族群宇宙量化比較、16 項族群因子契約與防後視提前辨識評估方法論。

> **嚴格隔離與合規聲明**
> - **零干擾並行 Session**：所有檔案僅建立於 `experiments/exp003a_sector_rotation/`，未修改 `src/`、`tests/`、`docs/`、`configs/`、`data/`、`outputs/`、`PROGRESS.md` 或任何既有實驗。
> - **零 2026 Holdout 存取**：離線診斷腳本內建硬性日期守衛，驗證 `daily_prices <= 2025-12-31`、`trading_calendar <= 2025-12-31`、`holding_month <= 2025-12`，並於靜態清點時遮蔽 `118` 列 2026 上市列與 `6` 列 2026 下市日期。
> - **零批量下載／零 API 配額消耗**：未呼叫 FinMind API，未使用 Session A 配額。
> - **零非 PIT 回填宣稱**：本地 `security_master` 之產業標籤明確標註為 `NON_PIT_SNAPSHOT_PROXY_FOR_STRUCTURAL_DIAGNOSTICS_ONLY`。

---

## 交付文件索引

| 檔案 | 內容摘要 |
|---|---|
| [EXP003A_RESEARCH_PLAN.md](EXP003A_RESEARCH_PLAN.md) | 研究目標、架構重用圖、Universe A/B/C 比較結論、M0–M6 基線設計、Walk-Forward / 情境 / 多重檢定控制、路線圖與四大就緒判定 |
| [EXP003A_CLASSIFICATION_SPEC.md](EXP003A_CLASSIFICATION_SPEC.md) | L1/L2/L3 三層分類、12 個強制欄位與雙時間軸 PIT schema、9 大邊界契約、`2023-07-03` 結構斷點協定與入庫驗收測試 |
| [EXP003A_DATA_FEASIBILITY.md](EXP003A_DATA_FEASIBILITY.md) | TWSE、TPEx、MOPS、歷史財報、公開／商業來源七維度可行性評估、本地覆蓋稽核與分階段取得建議 |
| [EXP003A_FACTOR_SPEC.md](EXP003A_FACTOR_SPEC.md) | TRI 分段防呆契約、EW/CTW/MED 三種聚合比較、16 項族群因子完整數學定義與輸出 schema |
| [EXP003A_EVALUATION_SPEC.md](EXP003A_EVALUATION_SPEC.md) | `TERMINAL-001` Open-to-Open 契約、12 項核心評估指標、因果 A/B/C 三態分類、偵測延遲與防後視評估協定 |
| [industry_classification_coverage.csv](industry_classification_coverage.csv) | 3 列層級摘要 + 37 列本地 L1 產業標籤覆蓋、回填污染、轉板缺口、下市數與 Top-1 成交值集中度實測表 |
| [group_universe_comparison.csv](group_universe_comparison.csv) | 5 種宇宙 × 3 種最小族群規模（`3/5/10`）共 15 列結構量化比較表（含提前 1/3/6 個月捕獲 Top-200 新星比例） |
| [preparation_diagnostics.json](preparation_diagnostics.json) | 腳本產出之可重現稽核摘要（含 `A_TOP200_STRICT` 100% parity、更名案例、轉板股清單、非 PIT 回填統計） |
| [analyze_preparation.py](analyze_preparation.py) | 離線可重現診斷腳本（單次重用 `build_historical_universe()`） |
| [test_exp003a_preparation.py](test_exp003a_preparation.py) | 隔離驗證測試（2026 守衛、CSV 不變量、16 因子與 3 聚合器合成數值驗算、交付檔案完整性） |

---

## 最終就緒判定（Readiness Verdicts）

| 評估項目 | 判定 | 核心說明 |
|---|---|---|
| **Official industry (L1) research readiness** | **`CONDITIONAL GO`** | 待完成 2017–2025 PIT L1 分類重建（修復 `2023-07-03` 回填、`19` 檔轉板股與下市缺口）及 Session A/B Stage B 公司行動審計 + 分段 TRI |
| **Sub-industry (L2) research readiness** | **`NO-GO`** | 本地零 PIT 資料；`ic.tpex.org.tw` 僅為現況快照且具存活者偏差，尚無 TEJ 授權 |
| **Market theme (L3) research readiness** | **`NO-GO`** | 公開概念股具高度後視／倖存者偏差，嚴禁回填 2026 主題；僅建議今日起前瞻每日存檔 |
| **Early detection research readiness** | **`CONDITIONAL GO`** | 方法論與契約已就緒，限定先以 L1 Official Industry 啟動，待上述 L1 與 Stage B 前置閘門解除後進入 EXP003B |

---

## 重現與驗證命令

```bash
# 重新執行離線診斷並產出 CSV / JSON（耗時約 1.5 分鐘）
./venv/bin/uv run python -m experiments.exp003a_sector_rotation.analyze_preparation

# 執行 EXP003A 隔離驗證測試
./venv/bin/uv run pytest experiments/exp003a_sector_rotation/test_exp003a_preparation.py -v

# 程式碼檢查（僅限本目錄，不影響 Session A/B）
./venv/bin/uv run ruff check experiments/exp003a_sector_rotation
./venv/bin/uv run ruff format --check experiments/exp003a_sector_rotation
```
