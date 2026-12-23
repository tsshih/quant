# EXP001 — Cross-Sectional Momentum Factor Research

本實驗為獨立於生產策略與回測引擎之外的量化研究實驗，旨在驗證 TWQuant Phase 1.2B 資料基礎設施
（`PointInTimeDataLoader`、`MarketDataView`、`total_return_prices`、`DataCoverage` 與
`compute_open_to_open_holding_return()`）於真實台股資料上的正確性、無前視隔離性與可重現性。

> **重要聲明**：本機實盤資料集僅含 8 檔普通股與 1 檔 ETF（`0050` 作獨立基準），樣本規模遠不足以建立普遍市場 Alpha 或投資獲利結論。本實驗絕不構成任何投資建議。

---

## 快速執行（Single Runnable Command）

```bash
uv run python -m experiments.exp001_momentum.run \
    --config experiments/exp001_momentum/config.yaml
```

可選參數：
- `--run-id <NAME>`：指定輸出資料夾名稱（未指定時自動使用 `Asia/Taipei` 時間戳）
- `--quantiles {2,3,5}`：覆蓋分組數（預設 `2`）
- `--min-cross-section-size <N>`：覆蓋每日最小截面有效標的數（預設 `5`）

---

## 模組結構

| 檔案 | 職責 |
|---|---|
| `config.yaml` | 實驗設定檔（資料範圍、動能視窗 `20/60/120`、持有期 `1/5/10/20`、最小截面與分組設定） |
| `factors.py` | 嚴格透過 `PointInTimeDataLoader.view(as_of, lookback_days=N+1)` 計算 `MOM_20`/`MOM_60`/`MOM_120`，絕不接觸未來標籤 |
| `labels.py` | 嚴格透過驗證過之 `compute_open_to_open_holding_return()` 計算 `T+1 open -> T+1+h open` 含權息前瞻報酬與 `0050` 獨立基準 |
| `analysis.py` | 每日橫截面 Pearson/Spearman IC（同值平均排名）、未年化 Rank ICIR、純決策日因子分組、非重疊累積財富與樣本排除診斷 |
| `report.py` | 產生完全離線可用的 Plotly 互動式繁體中文 HTML 報告（含全部 13 項圖表與財務定義） |
| `run.py` | 單一可執行入口，量測耗時／峰值記憶體並寫入完整可重現產出物 |

---

## 輸出產出物（`outputs/exp001_momentum/<run_id>/`）

每次執行會完整產出以下 9 個檔案：
- `config.yaml` — 當次實際驗證之完整設定快照
- `metadata.json` — Git commit、資料版本、覆蓋指紋、相依套件版本、seed、耗時與記憶體
- `factors.parquet` — 每日每檔 PIT 動能因子值、有效旗標與排除原因
- `forward_returns.parquet` — 每日每檔開盤對開盤前瞻持有期報酬（含獨立 `0050` 基準列）
- `daily_ic.parquet` — 每日橫截面 Pearson IC、Spearman Rank IC 與覆蓋統計
- `quantile_returns.parquet` — 每日分組報酬、缺漏標籤比例與 `Q_top - Q_bottom` 價差
- `summary.csv` — 全 12 組（因子 × 持有期）IC 摘要表
- `exclusions.csv` — 宇宙／因子／標籤三階段排除原因明細統計
- `report.html` — 單檔離線互動式繁體中文 Plotly 研究報告

---

## 測試指令

```bash
uv run pytest tests/experiments/test_exp001_momentum.py -v
```
