# EXP001C — Research Methodology Correction & Consolidated Baseline

本模組整合 `EXP001B` 向量化數值核心（重用 `BatchPITDataLoader`、`compute_momentum_vectorized`、
`compute_forward_returns_vectorized`，不重複複製底層載入與財務計算管線）與獨立審計所發現之全部
P1/P2/P3 方法論修補（`EXP001-AUD-001..005, 007, 008`）及排名零值一致性規範。

---

## 單一可重現執行指令

```bash
uv run python -m experiments.exp001c_research.run \
    --config experiments/exp001c_research/config.yaml \
    --run-id consolidated_2024_2025 \
    --reps 3
```

---

## 模組結構

| 檔案 | 職責 |
|---|---|
| `config.yaml` | 實驗與方法論設定（含 `min_cross_section_size`、`min_group_realized_count`、`min_group_coverage`、`diagnostics_min_cross_section_size`、`zero_return_rank_eps`） |
| `methodology.py` | 顯式樣本資格契約、Native/Common Sample IC、修正後同日遮罩分組與同步非重疊累積財富、日期對齊 0050 基準、日曆感知滾動 IC、連續交易日換手率與排名零值正規化 |
| `report.py` | 15 節連號之離線繁體中文 Plotly 互動研究報告 |
| `run.py` | 統合執行入口、3 次重複效能記錄、自動對照 EXP001/EXP001B 並寫入全部 12 項產出物 |

---

## 輸出產出物（`outputs/exp001c_research/<run_id>/`）

- `metadata.json`、`config.yaml`
- `factors.parquet`、`forward_returns.parquet`、`daily_ic.parquet`、`quantile_returns.parquet`
- `native_summary.csv`、`common_summary.csv`、`benchmark_aligned.csv`、`exclusions.csv`
- `comparison.json`、`report.html`
