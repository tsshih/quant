"""Standalone offline Plotly HTML report generator for EXP001 (Traditional Chinese)."""
# ruff: noqa: RUF001, E501

from __future__ import annotations

import html
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import plotly.io as pio
from plotly.offline import get_plotlyjs

from experiments.exp001_momentum.analysis import (
    FactorDiagnosticsBundle,
    compute_non_overlapping_cumulative_returns,
)


def _fmt_float(val: object, digits: int = 4, pct: bool = False) -> str:
    if val is None or pd.isna(val):
        return "N/A"
    f = float(val)
    if not np.isfinite(f):
        return "N/A"
    if pct:
        return f"{f * 100:.2f}%"
    return f"{f:.{digits}f}"


def _df_to_html_table(df: pd.DataFrame, *, pct_cols: set[str] | None = None) -> str:
    if df.empty:
        return "<p class='empty-note'>無可用觀測資料（誠實呈現空值，未補值）。</p>"
    pct_set = pct_cols or set()
    headers = "".join(f"<th>{html.escape(str(c))}</th>" for c in df.columns)
    body_rows: list[str] = []
    for rec in df.to_dict(orient="records"):
        cells: list[str] = []
        for col in df.columns:
            val = rec[col]
            if isinstance(val, float | np.floating):
                text = _fmt_float(val, pct=(col in pct_set))
            elif val is None or (isinstance(val, float) and np.isnan(val)):
                text = "N/A"
            else:
                text = str(val)
            cells.append(f"<td>{html.escape(text)}</td>")
        body_rows.append(f"<tr>{''.join(cells)}</tr>")
    return f"<table><thead><tr>{headers}</tr></thead><tbody>{''.join(body_rows)}</tbody></table>"


def _fig_to_div(fig: go.Figure) -> str:
    return pio.to_html(fig, full_html=False, include_plotlyjs=False, config={"responsive": True})


def _build_coverage_chart(
    factors_df: pd.DataFrame,
    factor_names: Sequence[str],
    min_cross_section_size: int,
) -> go.Figure:
    fig = go.Figure()
    for fn in factor_names:
        sub = factors_df[factors_df["factor_name"] == fn]
        daily = (
            sub.groupby("date", sort=True)["is_valid"].sum().reset_index(name="valid_count")
            if not sub.empty
            else pd.DataFrame(columns=["date", "valid_count"])
        )
        fig.add_trace(
            go.Scatter(
                x=daily["date"],
                y=daily["valid_count"],
                mode="lines",
                name=f"{fn} 有效普通股數",
            )
        )
    fig.add_hline(
        y=min_cross_section_size,
        line_dash="dash",
        line_color="#dc2626",
        annotation_text=f"最小截面門檻 (n={min_cross_section_size})",
        annotation_position="top right",
    )
    fig.update_layout(
        title="4. 每日動能因子有效普通股截面數量（vs 最小樣本門檻）",
        xaxis_title="決策交易日 T",
        yaxis_title="有效普通股檔數",
        template="plotly_white",
        height=380,
    )
    return fig


def _build_rank_ic_heatmap(
    summary_df: pd.DataFrame,
    factor_names: Sequence[str],
    horizons: Sequence[int],
) -> go.Figure:
    z: list[list[float | None]] = []
    text: list[list[str]] = []
    for fn in factor_names:
        row_z: list[float | None] = []
        row_t: list[str] = []
        for h in horizons:
            m = summary_df[(summary_df["factor_name"] == fn) & (summary_df["horizon"] == int(h))]
            if m.empty or pd.isna(m.iloc[0]["mean_rank_ic"]):
                row_z.append(None)
                row_t.append("N/A<br>(有效日=0)")
            else:
                v = float(m.iloc[0]["mean_rank_ic"])
                n_d = int(m.iloc[0]["valid_eval_date_count"])
                icir = m.iloc[0]["rank_icir"]
                row_z.append(v)
                row_t.append(f"{v:+.4f}<br>ICIR={_fmt_float(icir, 2)}<br>N_days={n_d}")
        z.append(row_z)
        text.append(row_t)

    fig = go.Figure(
        data=go.Heatmap(
            z=z,
            x=[f"FWD_{h}D (T+1→T+{1 + h})" for h in horizons],
            y=list(factor_names),
            text=text,
            texttemplate="%{text}",
            colorscale="RdBu",
            zmid=0.0,
            zmin=-0.5,
            zmax=0.5,
            colorbar={"title": "Mean Rank IC"},
        )
    )
    fig.update_layout(
        title="5. Spearman Rank IC 熱圖（全 12 組 因子 × 持有期）",
        xaxis_title="前瞻持有期（開盤對開盤）",
        yaxis_title="動能因子",
        template="plotly_white",
        height=360,
    )
    return fig


def _build_daily_and_rolling_ic_charts(
    daily_ic_df: pd.DataFrame,
    factor_names: Sequence[str],
    horizons: Sequence[int],
    rolling_window: int,
) -> tuple[go.Figure, go.Figure, go.Figure]:
    fig_daily = go.Figure()
    fig_roll = go.Figure()
    fig_hist = go.Figure()

    for fn in factor_names:
        for h in horizons:
            sub = daily_ic_df[
                (daily_ic_df["factor_name"] == fn)
                & (daily_ic_df["horizon"] == int(h))
                & (daily_ic_df["ic_status"] == "VALID")
            ].sort_values("date")
            if sub.empty:
                continue
            label = f"{fn} / FWD_{h}D"
            visible: bool | str = True if h == 20 else "legendonly"
            fig_daily.add_trace(
                go.Scatter(
                    x=sub["date"],
                    y=sub["spearman_ic"],
                    mode="lines+markers",
                    marker={"size": 4},
                    name=label,
                    visible=visible,
                )
            )
            roll_vals = sub["spearman_ic"].rolling(rolling_window, min_periods=5).mean()
            fig_roll.add_trace(
                go.Scatter(
                    x=sub["date"],
                    y=roll_vals,
                    mode="lines",
                    name=label,
                    visible=visible,
                )
            )
            fig_hist.add_trace(
                go.Histogram(
                    x=sub["spearman_ic"],
                    name=label,
                    opacity=0.6,
                    nbinsx=15,
                    visible=visible,
                )
            )

    fig_daily.add_hline(y=0.0, line_dash="dot", line_color="#475569")
    fig_daily.update_layout(
        title="6. 每日截面 Spearman Rank IC 時間序列（預設顯示 20 日持有期，點圖例切換全 12 組）",
        xaxis_title="決策交易日 T",
        yaxis_title="Spearman Rank IC",
        template="plotly_white",
        height=400,
    )
    fig_roll.add_hline(y=0.0, line_dash="dot", line_color="#475569")
    fig_roll.update_layout(
        title=f"7. {rolling_window} 日滾動平均 Rank IC（min_periods=5，點圖例切換全 12 組）",
        xaxis_title="決策交易日 T",
        yaxis_title=f"{rolling_window}D Rolling Mean Rank IC",
        template="plotly_white",
        height=380,
    )
    fig_hist.update_layout(
        title="8. 每日 Rank IC 分佈直方圖（點圖例切換全 12 組）",
        xaxis_title="Spearman Rank IC",
        yaxis_title="交易日次數",
        barmode="overlay",
        template="plotly_white",
        height=360,
    )
    return fig_daily, fig_roll, fig_hist


def _build_quantile_charts(
    daily_quantile_df: pd.DataFrame,
    quantile_summary_df: pd.DataFrame,
    factor_names: Sequence[str],
    horizons: Sequence[int],
    calendar_dates: Sequence[date],
    n_groups: int,
) -> tuple[go.Figure, go.Figure, go.Figure]:
    # 9a. Quantile mean forward return comparison bar chart
    fig_qbar = go.Figure()
    for g in range(1, n_groups + 1):
        sub = quantile_summary_df[quantile_summary_df["quantile_group"] == g]
        x_labels = [
            f"{r.factor_name}<br>FWD_{int(r.horizon)}D" for r in sub.itertuples(index=False)
        ]
        y_vals = [
            float(r.mean_forward_return) * 100.0 if pd.notna(r.mean_forward_return) else None
            for r in sub.itertuples(index=False)
        ]
        fig_qbar.add_trace(go.Bar(x=x_labels, y=y_vals, name=f"Q{g}"))
    fig_qbar.update_layout(
        title=f"9a. 分組（Q1..Q{n_groups}）平均前瞻報酬比較（研究統計，不含交易成本）",
        xaxis_title="因子 × 持有期",
        yaxis_title="平均持有期報酬 (%)",
        barmode="group",
        template="plotly_white",
        height=400,
    )

    # 9b. Non-overlapping rebalance cumulative wealth (for h=5 & h=20)
    fig_cum = go.Figure()
    for fn in factor_names:
        for h in horizons:
            cum_df = compute_non_overlapping_cumulative_returns(
                daily_quantile_df, calendar_dates, factor_name=fn, horizon=h
            )
            if cum_df.empty:
                continue
            visible: bool | str = True if (fn == factor_names[0] and h == 5) else "legendonly"
            for grp_lbl, gdf in cum_df.groupby("group_label", sort=True):
                fig_cum.add_trace(
                    go.Scatter(
                        x=gdf["date"],
                        y=gdf["cumulative_wealth"],
                        mode="lines+markers",
                        name=f"{fn} FWD_{h}D {grp_lbl}",
                        visible=visible,
                    )
                )
    fig_cum.add_hline(y=1.0, line_dash="dot", line_color="#475569")
    fig_cum.update_layout(
        title="9b. 非重疊再平衡（Disjoint Rebalance）分組累積財富曲線（研究統計，不含交易成本）",
        xaxis_title="再平衡決策日 T（間距 >= h 交易日）",
        yaxis_title="累積財富指數（起點 = 1.0）",
        template="plotly_white",
        height=380,
    )

    # 10. Top-minus-bottom spread chart
    fig_spread = go.Figure()
    top_only = quantile_summary_df[quantile_summary_df["quantile_group"] == n_groups]
    x_sp = [f"{r.factor_name}<br>FWD_{int(r.horizon)}D" for r in top_only.itertuples(index=False)]
    y_sp = [
        float(r.mean_top_minus_bottom_spread) * 100.0
        if pd.notna(r.mean_top_minus_bottom_spread)
        else None
        for r in top_only.itertuples(index=False)
    ]
    colors = [
        "#16a34a" if (v is not None and v >= 0) else "#dc2626" if v is not None else "#94a3b8"
        for v in y_sp
    ]
    fig_spread.add_trace(
        go.Bar(x=x_sp, y=y_sp, marker_color=colors, name=f"Q{n_groups} - Q1 平均價差 (%)")
    )
    fig_spread.add_hline(y=0.0, line_color="#334155")
    fig_spread.update_layout(
        title=f"10. 多空價差（Q{n_groups} − Q1 平均前瞻報酬差，研究統計不含交易成本）",
        xaxis_title="因子 × 持有期",
        yaxis_title="Q_top − Q_bottom (%)",
        template="plotly_white",
        height=380,
    )
    return fig_qbar, fig_cum, fig_spread


def _build_correlation_and_exclusion_charts(
    diagnostics: FactorDiagnosticsBundle,
) -> tuple[go.Figure, go.Figure]:
    corr_df = diagnostics.factor_correlation_matrix
    z_vals = [
        [float(v) if pd.notna(v) else None for v in row]
        for row in corr_df.to_numpy(dtype=np.float64)
    ]
    t_vals = [[_fmt_float(v, 3) for v in row] for row in corr_df.to_numpy(dtype=np.float64)]
    fig_corr = go.Figure(
        data=go.Heatmap(
            z=z_vals,
            x=list(corr_df.columns),
            y=list(corr_df.index),
            text=t_vals,
            texttemplate="%{text}",
            colorscale="Blues",
            zmin=-1.0,
            zmax=1.0,
            colorbar={"title": "Mean Daily Spearman"},
        )
    )
    fig_corr.update_layout(
        title="11. 動能因子每日橫截面等級相關矩陣",
        template="plotly_white",
        height=340,
    )

    excl_df = diagnostics.exclusions_df
    fig_excl = go.Figure()
    if not excl_df.empty:
        grouped = (
            excl_df.groupby(["stage", "diagnostic_category"], sort=True)["count"]
            .sum()
            .reset_index()
            .sort_values("count", ascending=False)
        )
        for stage, sdf in grouped.groupby("stage", sort=True):
            fig_excl.add_trace(
                go.Bar(
                    x=sdf["diagnostic_category"],
                    y=sdf["count"],
                    name=f"Stage: {stage}",
                )
            )
    fig_excl.update_layout(
        title="12. 樣本排除原因分類統計（依階段：universe / factor / label）",
        xaxis_title="排除原因分類",
        yaxis_title="排除觀測筆數（symbol × date × item）",
        barmode="group",
        template="plotly_white",
        height=380,
    )
    return fig_corr, fig_excl


def generate_html_report(
    output_path: Path,
    *,
    metadata: Mapping[str, Any],
    dataset_overview_df: pd.DataFrame,
    factors_df: pd.DataFrame,
    daily_ic_df: pd.DataFrame,
    summary_df: pd.DataFrame,
    daily_quantile_df: pd.DataFrame,
    quantile_summary_df: pd.DataFrame,
    diagnostics: FactorDiagnosticsBundle,
    factor_names: Sequence[str],
    horizons: Sequence[int],
    calendar_dates: Sequence[date],
    min_cross_section_size: int,
    n_groups: int,
    rolling_ic_window: int,
) -> Path:
    """Render a standalone offline Plotly HTML report containing all 13 required sections."""
    fig_cov = _build_coverage_chart(factors_df, factor_names, min_cross_section_size)
    fig_heat = _build_rank_ic_heatmap(summary_df, factor_names, horizons)
    fig_daily, fig_roll, fig_hist = _build_daily_and_rolling_ic_charts(
        daily_ic_df, factor_names, horizons, rolling_ic_window
    )
    fig_qbar, fig_cum, fig_spread = _build_quantile_charts(
        daily_quantile_df, quantile_summary_df, factor_names, horizons, calendar_dates, n_groups
    )
    fig_corr, fig_excl = _build_correlation_and_exclusion_charts(diagnostics)

    plotly_js = get_plotlyjs()

    summary_table_html = _df_to_html_table(
        summary_df,
        pct_cols={"positive_rank_ic_ratio", "mean_coverage"},
    )
    q_table_html = _df_to_html_table(
        quantile_summary_df,
        pct_cols={
            "missing_label_rate",
            "mean_forward_return",
            "median_forward_return",
            "mean_top_minus_bottom_spread",
            "median_top_minus_bottom_spread",
        },
    )
    bm_table_html = _df_to_html_table(
        diagnostics.benchmark_summary_df,
        pct_cols={"mean_forward_return", "median_forward_return"},
    )
    dataset_table_html = _df_to_html_table(dataset_overview_df)
    autocorr_table_html = _df_to_html_table(diagnostics.rank_autocorrelation_df)
    turnover_table_html = _df_to_html_table(
        diagnostics.top_group_turnover_df,
        pct_cols={"mean_daily_turnover", "median_daily_turnover"},
    )
    subperiod_table_html = _df_to_html_table(diagnostics.subperiod_ic_df)
    excl_table_html = _df_to_html_table(diagnostics.exclusions_df)

    run_id = html.escape(str(metadata.get("run_id", "")))
    exec_ts = html.escape(str(metadata.get("executed_at", "")))
    git_commit = html.escape(str(metadata.get("git_commit", "unknown")))
    runtime_sec = _fmt_float(metadata.get("runtime_seconds"), 2)
    peak_mb = _fmt_float(metadata.get("peak_memory_mb"), 2)

    html_content = f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>EXP001 — 台股橫截面動能因子研究報告 ({run_id})</title>
  <script type="text/javascript">{plotly_js}</script>
  <style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans TC", sans-serif;
           margin: 0; padding: 24px 36px; background: #f8fafc; color: #0f172a; line-height: 1.6; }}
    h1 {{ border-bottom: 3px solid #1e293b; padding-bottom: 8px; margin-bottom: 12px; }}
    h2 {{ color: #1e293b; border-left: 4px solid #2563eb; padding-left: 10px; margin-top: 32px; }}
    h3 {{ color: #334155; margin-top: 20px; }}
    .card {{ background: #ffffff; border: 1px solid #e2e8f0; border-radius: 8px;
             padding: 18px 22px; margin: 16px 0; box-shadow: 0 1px 2px rgba(15,23,42,0.04); }}
    .warn-box {{ background: #fffbeb; border-left: 4px solid #d97706; padding: 12px 16px;
                 border-radius: 4px; margin: 12px 0; }}
    .kpi-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
                 gap: 12px; margin: 12px 0; }}
    .kpi {{ background: #f1f5f9; border-radius: 6px; padding: 12px 14px; }}
    .kpi-label {{ font-size: 12px; color: #475569; }}
    .kpi-val {{ font-size: 18px; font-weight: 700; color: #0f172a; }}
    table {{ border-collapse: collapse; width: 100%; font-size: 13px; margin: 10px 0; }}
    th, td {{ border: 1px solid #cbd5e1; padding: 6px 8px; text-align: right; }}
    th {{ background: #f1f5f9; color: #0f172a; font-weight: 600; }}
    td:first-child, th:first-child, td:nth-child(2), th:nth-child(2) {{ text-align: left; }}
    .empty-note {{ color: #64748b; font-style: italic; }}
    code {{ background: #e2e8f0; padding: 1px 4px; border-radius: 3px; font-size: 90%; }}
  </style>
</head>
<body>
  <h1>EXP001 — 台股橫截面動能因子研究報告（Cross-Sectional Momentum Factor Research）</h1>

  <div class="warn-box">
    <strong>重要研究與法規聲明：</strong>本實驗旨在驗證 TWQuant Phase 1.2B 資料基礎設施的正確性、
    Point-in-Time 隔離與可重現性。本機實盤樣本僅含 <strong>8 檔普通股</strong>（另 1 檔 ETF <code>0050</code>
    作獨立基準對照），樣本量遠不足以宣稱普遍市場 Alpha、統計顯著性或投資獲利能力。
    <strong>本報告絕不構成任何投資建議</strong>，且所有分組報酬均為<strong>不含交易成本之研究統計</strong>。
  </div>

  <div class="card">
    <h2>1. 實驗總覽（Experiment Overview）</h2>
    <div class="kpi-grid">
      <div class="kpi"><div class="kpi-label">Run ID</div><div class="kpi-val">{run_id}</div></div>
      <div class="kpi"><div class="kpi-label">執行時間 (Asia/Taipei)</div><div class="kpi-val">{exec_ts}</div></div>
      <div class="kpi"><div class="kpi-label">Git Commit</div><div class="kpi-val">{git_commit[:12]}</div></div>
      <div class="kpi"><div class="kpi-label">最小截面門檻</div><div class="kpi-val">n ≥ {min_cross_section_size}</div></div>
      <div class="kpi"><div class="kpi-label">分組數</div><div class="kpi-val">Q1..Q{n_groups}</div></div>
      <div class="kpi"><div class="kpi-label">執行耗時 / 峰值記憶體</div><div class="kpi-val">{runtime_sec}s / {peak_mb} MB</div></div>
    </div>
    <h3>全 12 組（因子 × 持有期）橫截面 IC 摘要</h3>
    {summary_table_html}
  </div>

  <div class="card">
    <h2>2. 資料集覆蓋率（Dataset Coverage）</h2>
    <p>本實驗完全使用本機已驗證之真實市場資料（<code>./data</code>，零額外下載），透過
    <code>PointInTimeDataLoader(strict_research_scope=True)</code> 嚴格隔離上市前（如 <code>1563</code> 83 筆興櫃列）、
    非普通股（<code>0050</code> ETF 不納入普通股排序）與不支援公司行動後之不可調整區間（<code>2888</code> 現金增資、<code>3481</code> 現金減資）。</p>
    {dataset_table_html}
    <h3>獨立基準對照（0050 開盤對開盤前瞻持有期報酬，不納入股票排序）</h3>
    {bm_table_html}
  </div>

  <div class="card">
    <h2>3. 研究假設與財務指標定義（Research Assumptions &amp; Metric Definitions）</h2>
    <ul>
      <li><strong>動能因子（<code>MOM_N(t)</code>）</strong>：<code>TRI(t) / TRI(t-N) - 1</code>，其中 <code>N ∈ {{20, 60, 120}}</code>
          為交易所實際交易日數（需完整 <code>N+1</code> 個交易日窗口）；嚴禁前值填補（forward-fill）、禁止縮短視窗、禁止跨越不支援公司行動斷點；
          並明確區分已確認停牌（<code>SUSPENDED</code>）與未知缺漏交易日（<code>MISSING_INTERNAL_SESSION</code>）。</li>
      <li><strong>前瞻持有期報酬（<code>FWD_hD</code>）</strong>：決策日 <code>T</code> 收盤後產生訊號，於 <code>T+1</code> 開盤進場、
          <code>T+1+h</code> 開盤出場（<code>h ∈ {{1, 5, 10, 20}}</code>），嚴格透過生產級驗證函式
          <code>compute_open_to_open_holding_return()</code> 計算，事件區間為 <code>(T+1, T+1+h]</code>，絕不使用單欄 <code>tr_open</code> 比值，
          亦不靜默挪移缺漏之進／出場交易日。</li>
      <li><strong>Pearson IC 與 Spearman Rank IC</strong>：僅於每個決策日 <code>T</code> 進行當日橫截面計算（絕不跨日跨股池化）；
          同值採平均排名（average rank）；當任一序列為常數或有效配對樣本數 <code>n &lt; {min_cross_section_size}</code> 時誠實輸出 <code>NaN</code>。</li>
      <li><strong>未年化 Rank ICIR</strong>：<code>Mean(Daily Rank IC) / SampleStd(Daily Rank IC, ddof=1)</code>（不作年化乘數以免對重疊視窗誇大顯著性）。</li>
      <li><strong>分組分析（Quantile Analysis）</strong>：於決策日 <code>T</code> <strong>僅依當下可知因子值</strong>將有效普通股分為 <code>Q1..Q{n_groups}</code>
          （絕不偷看未來標籤可用性決定分組）；累積財富曲線採<strong>非重疊再平衡（間距 ≥ h 交易日）</strong>，絕不天真複利重疊多日報酬。</li>
    </ul>
  </div>

  <div class="card">{_fig_to_div(fig_cov)}</div>
  <div class="card">{_fig_to_div(fig_heat)}</div>
  <div class="card">{_fig_to_div(fig_daily)}</div>
  <div class="card">{_fig_to_div(fig_roll)}</div>
  <div class="card">{_fig_to_div(fig_hist)}</div>

  <div class="card">
    {_fig_to_div(fig_qbar)}
    {_fig_to_div(fig_cum)}
    <h3>分組前瞻報酬與缺漏標籤覆蓋率明細（研究統計，不含交易成本）</h3>
    {q_table_html}
  </div>

  <div class="card">{_fig_to_div(fig_spread)}</div>

  <div class="card">
    {_fig_to_div(fig_corr)}
    <h3>因子排名自相關（Rank Autocorrelation）</h3>
    {autocorr_table_html}
    <h3>頂層分組每日成分換手率（Top-Group Turnover）</h3>
    {turnover_table_html}
    <h3>分期／年度橫截面 IC 統計（Subperiod Statistics）</h3>
    {subperiod_table_html}
  </div>

  <div class="card">
    {_fig_to_div(fig_excl)}
    <h3>樣本排除診斷明細表</h3>
    {excl_table_html}
  </div>

  <div class="card">
    <h2>13. 已知限制與偏誤說明（Known Limitations）</h2>
    <ul>
      <li><strong>極小截面與選擇偏誤（Selection Bias）</strong>：本機實盤僅含 8 檔為資料驗證挑選之代表性普通股
          （權值龍頭、金融、面板、新上市與下市案例），非全市場隨機抽樣，結果不可推論至台灣整體股市。</li>
      <li><strong>2025 年截面不足</strong>：<code>1563</code>、<code>2317</code>、<code>2888</code> 僅下載至 2024-12-31，<code>1701</code> 於 2024-09-02 下市，
          <code>3481</code> 於 2024-08-26 減資後無法計算調整報酬，導致 2025 年僅餘 3 檔有效普通股（<code>2330</code>、<code>2884</code>、<code>6488</code>），
          低於 <code>min_cross_section_size=5</code>，故 2025 年有效評估日為 0。</li>
      <li><strong>重疊持有期非獨立性</strong>：對於 <code>h ∈ {{5, 10, 20}}</code>，逐日計算之 Rank IC 序列存在高度重疊自相關，
          不可套用 i.i.d. t 檢定宣稱統計顯著性；報告已列出約略非重疊視窗數（<code>valid_eval_dates / h</code>）供保守判讀。</li>
      <li><strong>不可調整公司行動造成之樣本流失</strong>：現行 <code>total_return_prices</code> 在遇見不支援事件（<code>2888</code> 現金增資、<code>3481</code> 缺條款減資）後
          保守標為 <code>NaN</code> 至期末（<code>AUDIT-1.2B-012</code>），待未來實作 <code>tri_segment_id</code> 後方可安全恢復事件後新區段之動能計算。</li>
    </ul>
  </div>
</body>
</html>
"""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(html_content, encoding="utf-8")
    return output_path
