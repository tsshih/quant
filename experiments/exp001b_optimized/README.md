# EXP001B — Research Pipeline Performance Optimization

本模組為 EXP001 橫截面動能因子研究管線的效能最佳化實作，完全隔離於
`experiments/exp001_momentum/`（原始參考實作）與 `src/twquant/`（生產核心）之外，
在不改變任何研究語意、不引入前視洩漏的前提下，透過批次 PIT 載入、向量化 `[T, S]`
動能計算、混合向量化開盤對開盤報酬與向量化橫截面統計大幅縮短執行時間。

---

## 核心指令

```bash
# 1. 執行 EXP001B 最佳化管線（產出至 outputs/exp001b_optimized/<run_id>/）
uv run python -m experiments.exp001b_optimized.run \
    --config experiments/exp001b_optimized/config.yaml \
    --run-id optimized_2024_2025

# 2. 與 EXP001 原始基準輸出執行逐欄逐鍵數值等價驗證（rtol=1e-10, atol=1e-12）
uv run python -m experiments.exp001b_optimized.compare \
    --ref outputs/exp001_momentum/baseline_2024_2025 \
    --opt outputs/exp001b_optimized/optimized_2024_2025

# 3. 執行 3 次冷／熱快取實盤基準測試與 Case A/B/C 合成擴展性基準測試
uv run python -m experiments.exp001b_optimized.benchmark \
    --config experiments/exp001b_optimized/config.yaml \
    --run-id optimized_2024_2025
```

---

## 模組架構

| 檔案 | 職責 |
|---|---|
| `config.yaml` | 與 EXP001 完全一致之研究參數設定 |
| `batch_loader.py` | 單一持久化唯讀 DuckDB 連線、欄位投影、版本感知快取、歷史 PIT `security_master` 解析與遲到／修訂事件髒格偵測 |
| `engine.py` | 向量化 `[T, S]` 動能與前綴和連續性檢核、混合 `tr_open_exit / tr_open_entry - 1` ＋權威 `compute_open_to_open_holding_return()` 回退、純 NumPy 橫截面 IC／分組分析 |
| `run.py` | 端到端執行入口並產出 `metadata.json`、`stage_timings.csv`、`summary.csv`、`report.html` 等完整產出物 |
| `compare.py` | 顯式主鍵對齊數值等價比對器，產出 `comparison.json` 與 `numerical_comparison.csv` |
| `benchmark.py` | EXP001 vs EXP001B 三重複冷／熱快取基準與 100×1250、500×2500、2000×2500 合成擴展性測試，產出 `benchmark.json` |
