"""Standalone offline Plotly HTML report generator for EXP001C (Traditional Chinese)."""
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

from experiments.exp001c_research.methodology import (
    Exp001CDiagnostics,
    compute_calendar_aware_rolling_ic,
    compute_synchronized_non_overlapping_wealth,
)


def _fmt(val: object, digits: int = 4, pct: bool = False) -> str:
    if val is None or pd.isna(val):
        return "N/A"
    f = float(val)
    if not np.isfinite(f):
        return "N/A"
    if pct:
        return f"{f * 100:+.2f}%"
    return f"{f:.{digits}f}"


def _df_html(df: pd.DataFrame, *, pct_cols: set[str] | None = None) -> str:
    if df.empty:
        return "<p class='empty-note'>無可用觀測資料（誠實顯示為空，絕不補值或以 0 替代）。</p>"
    pcts = pct_cols or set()
    headers = "".join(f"<th>{html.escape(str(c))}</th>" for c in df.columns)
    rows: list[str] = []
    for rec in df.to_dict(orient="records"):
        cells: list[str] = []
        for col in df.columns:
            v = rec[col]
            if isinstance(v, float | np.floating):
                txt = _fmt(v, pct=(col in pcts))
            elif v is None or (isinstance(v, float) and np.isnan(v)):
                txt = "N/A"
            else:
                txt = str(v)
            cells.append(f"<td>{html.escape(txt)}</td>")
        rows.append(f"<tr>{''.join(cells)}</tr>")
    return f"<table><thead><tr>{headers}</tr></thead><tbody>{''.join(rows)}</tbody></table>"


def _div(fig: go.Figure) -> str:
    return pio.to_html(fig, full_html=False, include_plotlyjs=False, config={"responsive": True})


def _ic_heatmap(
    summary_df: pd.DataFrame,
    factor_names: Sequence[str],
    horizons: Sequence[int],
    title: str,
) -> go.Figure:
    z: list[list[float | None]] = []
    text: list[list[str]] = []
    for fn in factor_names:
        rz: list[float | None] = []
        rt: list[str] = []
        for h in horizons:
            m = summary_df[(summary_df["factor_name"] == fn) & (summary_df["horizon"] == int(h))]
            if m.empty or pd.isna(m.iloc[0]["mean_rank_ic"]):
                rz.append(None)
                rt.append("N/A<br>(N=0)")
            else:
                r = m.iloc[0]
                v = float(r["mean_rank_ic"])
                n_d = int(r["valid_eval_date_count"])
                n_o = int(r["valid_obs_count"])
                s_d = str(r.get("effective_start_date") or "")
                e_d = str(r.get("effective_end_date") or "")
                rz.append(v)
                rt.append(
                    f"{v:+.4f}<br>ICIR={_fmt(r['rank_icir'], 2)}<br>"
                    f"N={n_d}日 ({n_o}筆)<br>{s_d}..{e_d}"
                )
        z.append(rz)
        text.append(rt)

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
    fig.update_layout(title=title, template="plotly_white", height=380)
    return fig


def _native_vs_common_bar(
    native_df: pd.DataFrame,
    common_df: pd.DataFrame,
    factor_names: Sequence[str],
    horizons: Sequence[int],
) -> go.Figure:
    fig = go.Figure()
    x_lbl = [f"{fn}<br>FWD_{h}D" for fn in factor_names for h in horizons]
    y_nat: list[float | None] = []
    y_com: list[float | None] = []
    t_nat: list[str] = []
    t_com: list[str] = []
    for fn in factor_names:
        for h in horizons:
            nr = native_df[(native_df["factor_name"] == fn) & (native_df["horizon"] == int(h))]
            cr = common_df[(common_df["factor_name"] == fn) & (common_df["horizon"] == int(h))]
            if not nr.empty and pd.notna(nr.iloc[0]["mean_rank_ic"]):
                y_nat.append(float(nr.iloc[0]["mean_rank_ic"]))
                t_nat.append(f"N={int(nr.iloc[0]['valid_eval_date_count'])}日")
            else:
                y_nat.append(None)
                t_nat.append("N/A")
            if not cr.empty and pd.notna(cr.iloc[0]["mean_rank_ic"]):
                y_com.append(float(cr.iloc[0]["mean_rank_ic"]))
                t_com.append(f"N={int(cr.iloc[0]['valid_eval_date_count'])}日")
            else:
                y_com.append(None)
                t_com.append("N/A")

    fig.add_trace(go.Bar(x=x_lbl, y=y_nat, text=t_nat, name="Native Sample (各自有效樣本)"))
    fig.add_trace(go.Bar(x=x_lbl, y=y_com, text=t_com, name="Common Sample (三因子共同交集)"))
    fig.add_hline(y=0.0, line_color="#334155")
    fig.update_layout(
        title="Native Sample vs Common Sample Mean Rank IC 對照（揭露辛普森悖論與排序反轉）",
        yaxis_title="Mean Spearman Rank IC",
        barmode="group",
        template="plotly_white",
        height=400,
    )
    return fig


def _benchmark_comparison_chart(
    benchmark_aligned_df: pd.DataFrame,
    factor_names: Sequence[str],
    horizons: Sequence[int],
) -> go.Figure:
    sub = benchmark_aligned_df[benchmark_aligned_df["sample_mode"] == "native"]
    fig = go.Figure()
    x_lbl = [f"{fn}<br>FWD_{h}D" for fn in factor_names for h in horizons]
    for col, label in (
        ("unconditional_benchmark_mean", "0050 全期非條件均值 (2024–2025)"),
        ("aligned_benchmark_mean", "0050 日期精確對齊均值"),
        ("high_quantile_mean", "高動能組 (Q_top) 均值（同日）"),
        ("low_quantile_mean", "低動能組 (Q_bottom) 均值（同日）"),
    ):
        vals: list[float | None] = []
        for fn in factor_names:
            for h in horizons:
                m = sub[(sub["factor_name"] == fn) & (sub["horizon"] == int(h))]
                vals.append(
                    float(m.iloc[0][col]) * 100.0
                    if (not m.empty and pd.notna(m.iloc[0][col]))
                    else None
                )
        fig.add_trace(go.Bar(x=x_lbl, y=vals, name=label))
    fig.add_hline(y=0.0, line_color="#334155")
    fig.update_layout(
        title="日期對齊基準 0050 與高低動能組前瞻報酬對照（Native 合格評估日，不含交易成本）",
        yaxis_title="平均持有期報酬 (%)",
        barmode="group",
        template="plotly_white",
        height=420,
    )
    return fig


def _quantile_and_spread_charts(
    daily_q_df: pd.DataFrame,
    summary_q_df: pd.DataFrame,
    factor_names: Sequence[str],
    horizons: Sequence[int],
    calendar_dates: Sequence[date],
    n_groups: int,
) -> tuple[go.Figure, go.Figure, go.Figure, go.Figure]:
    nat_q = summary_q_df[summary_q_df["sample_mode"] == "native"]
    com_q = summary_q_df[summary_q_df["sample_mode"] == "common"]

    # 1. Corrected quantile mean forward returns (Native, identical cross-group date mask)
    fig_q = go.Figure()
    for g in range(1, n_groups + 1):
        sub = nat_q[nat_q["quantile_group"] == g]
        x_l = [
            f"{r.factor_name}<br>FWD_{int(r.horizon)}D<br>(N={int(r.valid_eval_dates)}日)"
            for r in sub.itertuples(index=False)
        ]
        y_v = [
            float(r.mean_forward_return) * 100.0 if pd.notna(r.mean_forward_return) else None
            for r in sub.itertuples(index=False)
        ]
        fig_q.add_trace(go.Bar(x=x_l, y=y_v, name=f"Q{g} (合格對齊日)"))
    fig_q.add_hline(y=0.0, line_color="#334155")
    fig_q.update_layout(
        title=f"修正後分組平均前瞻報酬（Q1..Q{n_groups} 共用相同 is_eval_valid 日期遮罩，不含交易成本）",
        yaxis_title="平均持有期報酬 (%)",
        barmode="group",
        template="plotly_white",
        height=400,
    )

    # 2. Synchronized non-overlapping cumulative wealth
    fig_cum = go.Figure()
    for mode_lbl, mode_key in (("Native", "native"), ("Common", "common")):
        for fn in factor_names:
            for h in horizons:
                w_df = compute_synchronized_non_overlapping_wealth(
                    daily_q_df,
                    calendar_dates,
                    sample_mode=mode_key,
                    factor_name=fn,
                    horizon=h,
                    n_groups=n_groups,
                )
                if w_df.empty:
                    continue
                vis: bool | str = (
                    True
                    if (mode_key == "native" and fn == factor_names[0] and h == 5)
                    else "legendonly"
                )
                for gl, gdf in w_df.groupby("group_label", sort=True):
                    fig_cum.add_trace(
                        go.Scatter(
                            x=gdf["date"],
                            y=gdf["cumulative_wealth"],
                            mode="lines+markers",
                            name=f"[{mode_lbl}] {fn} FWD_{h}D {gl} ({len(gdf)}步)",
                            visible=vis,
                        )
                    )
    fig_cum.add_hline(y=1.0, line_dash="dot", line_color="#475569")
    fig_cum.update_layout(
        title="跨組同步非重疊再平衡累積財富曲線（全組共享相同再平衡日期序列，研究統計不含交易成本）",
        xaxis_title="同步再平衡決策日 T",
        yaxis_title="累積財富（起點 = 1.0）",
        template="plotly_white",
        height=380,
    )

    # 3. Corrected vs Unfiltered Spread (explicitly exposing EXP001-AUD-001 correction!)
    fig_sp = go.Figure()
    top_nat = nat_q[nat_q["quantile_group"] == n_groups]
    top_com = com_q[com_q["quantile_group"] == n_groups]
    x_sp = [f"{r.factor_name}<br>FWD_{int(r.horizon)}D" for r in top_nat.itertuples(index=False)]
    fig_sp.add_trace(
        go.Bar(
            x=x_sp,
            y=[
                float(r.unfiltered_mean_spread_all_assigned) * 100.0
                if pd.notna(r.unfiltered_mean_spread_all_assigned)
                else None
                for r in top_nat.itertuples(index=False)
            ],
            name="未濾截面舊法（含 n<5 缺漏日，EXP001 原報）",
            marker_color="#94a3b8",
        )
    )
    fig_sp.add_trace(
        go.Bar(
            x=x_sp,
            y=[
                float(r.mean_top_minus_bottom_spread) * 100.0
                if pd.notna(r.mean_top_minus_bottom_spread)
                else None
                for r in top_nat.itertuples(index=False)
            ],
            name="修正後 Native 價差（嚴格 n>=5 且各組有效）",
            marker_color="#2563eb",
        )
    )
    fig_sp.add_trace(
        go.Bar(
            x=x_sp,
            y=[
                float(r.mean_top_minus_bottom_spread) * 100.0
                if pd.notna(r.mean_top_minus_bottom_spread)
                else None
                for r in top_com.itertuples(index=False)
            ],
            name="修正後 Common 價差（共同樣本交集）",
            marker_color="#ea580c",
        )
    )
    fig_sp.add_hline(y=0.0, line_color="#334155")
    fig_sp.update_layout(
        title=f"多空價差修正前後對照（Q{n_groups} − Q1，涵蓋 MOM_120/FWD_20D 符號修正）",
        yaxis_title="平均多空價差 (%)",
        barmode="group",
        template="plotly_white",
        height=400,
    )

    # 4. Missing-label rate by quantile group (all assigned vs eval-valid)
    fig_miss = go.Figure()
    for g in range(1, n_groups + 1):
        sub = nat_q[nat_q["quantile_group"] == g]
        x_m = [f"{r.factor_name}<br>FWD_{int(r.horizon)}D" for r in sub.itertuples(index=False)]
        fig_miss.add_trace(
            go.Bar(
                x=x_m,
                y=[
                    float(r.missing_label_rate_all_assigned) * 100.0
                    if pd.notna(r.missing_label_rate_all_assigned)
                    else None
                    for r in sub.itertuples(index=False)
                ],
                name=f"Q{g} 全分派日缺漏率 (%)",
            )
        )
        fig_miss.add_trace(
            go.Bar(
                x=x_m,
                y=[
                    float(r.missing_label_rate_eval) * 100.0
                    if pd.notna(r.missing_label_rate_eval)
                    else None
                    for r in sub.itertuples(index=False)
                ],
                name=f"Q{g} 合格評估日缺漏率 (%)",
            )
        )
    fig_miss.update_layout(
        title="各分組缺漏標籤比例診斷（過濾前全分派日 vs 過濾後合格評估日）",
        yaxis_title="標籤缺漏率 (%)",
        barmode="group",
        template="plotly_white",
        height=380,
    )
    return fig_q, fig_cum, fig_sp, fig_miss


def _rolling_ic_and_timeline_charts(
    daily_ic_df: pd.DataFrame,
    factors_df: pd.DataFrame,
    factor_names: Sequence[str],
    horizons: Sequence[int],
    calendar_dates: Sequence[date],
    min_cross_section_size: int,
    rolling_window: int,
    rolling_min_periods: int,
) -> tuple[go.Figure, go.Figure, go.Figure]:
    # 1. Cross-sectional sample size chart
    fig_cs = go.Figure()
    for fn in factor_names:
        sub = factors_df[factors_df["factor_name"] == fn]
        daily = sub.groupby("date", sort=True)["is_valid"].sum().reset_index(name="n_valid")
        fig_cs.add_trace(
            go.Scatter(
                x=daily["date"], y=daily["n_valid"], mode="lines", name=f"{fn} 決策日有效普通股數"
            )
        )
    fig_cs.add_hline(
        y=min_cross_section_size,
        line_dash="dash",
        line_color="#dc2626",
        annotation_text=f"最小截面門檻 (n={min_cross_section_size})",
    )
    fig_cs.update_layout(
        title="每日橫截面有效普通股數量（決策日因子覆蓋）",
        xaxis_title="決策交易日 T",
        yaxis_title="有效普通股檔數",
        template="plotly_white",
        height=360,
    )

    # 2. Calendar-aware rolling Rank IC (connectgaps=False so missing months stay visually broken!)
    fig_roll = go.Figure()
    for fn in factor_names:
        for h in horizons:
            rdf = compute_calendar_aware_rolling_ic(
                daily_ic_df,
                calendar_dates,
                sample_mode="native",
                factor_name=fn,
                horizon=h,
                window=rolling_window,
                min_periods=rolling_min_periods,
            )
            vis: bool | str = True if h == 20 else "legendonly"
            fig_roll.add_trace(
                go.Scatter(
                    x=rdf["date"],
                    y=rdf["rolling_mean_rank_ic"],
                    mode="lines",
                    connectgaps=False,
                    name=f"{fn} / FWD_{h}D",
                    visible=vis,
                )
            )
    fig_roll.add_hline(y=0.0, line_dash="dot", line_color="#475569")
    fig_roll.update_layout(
        title=(
            f"交易所日曆對齊 {rolling_window} 日滾動平均 Rank IC"
            f"（min_periods={rolling_min_periods}，嚴禁跨越無效空白月連線）"
        ),
        xaxis_title="交易所交易日 T",
        yaxis_title=f"{rolling_window}D Calendar-Aligned Rolling Rank IC",
        template="plotly_white",
        height=380,
    )

    # 3. Evaluation-date distribution timeline (showing exact active months for Native vs Common)
    fig_ev = go.Figure()
    nat_ic = daily_ic_df[(daily_ic_df["sample_mode"] == "native") & (daily_ic_df["horizon"] == 20)]
    com_ic = daily_ic_df[
        (daily_ic_df["sample_mode"] == "common")
        & (daily_ic_df["horizon"] == 20)
        & (daily_ic_df["factor_name"] == factor_names[0])
    ]
    for fn in factor_names:
        s_v = nat_ic[(nat_ic["factor_name"] == fn) & (nat_ic["ic_status"] == "VALID")]
        fig_ev.add_trace(
            go.Scatter(
                x=s_v["date"],
                y=[f"Native {fn} (N={len(s_v)})"] * len(s_v),
                mode="markers",
                marker={"size": 6, "symbol": "square"},
                name=f"Native {fn} h=20",
            )
        )
    c_v = com_ic[com_ic["ic_status"] == "VALID"]
    fig_ev.add_trace(
        go.Scatter(
            x=c_v["date"],
            y=[f"Common 3-Factor (N={len(c_v)})"] * len(c_v),
            mode="markers",
            marker={"size": 7, "symbol": "diamond", "color": "#dc2626"},
            name="Common 3-Factor h=20",
        )
    )
    fig_ev.update_layout(
        title="有效評估日期時間軸分佈（以 FWD_20D 為例：清楚呈現在 2024H1/H2/2025 之區間不對稱與空白斷層）",
        xaxis_title="決策交易日 T",
        template="plotly_white",
        height=320,
    )
    return fig_cs, fig_roll, fig_ev


def _corr_heatmap(diagnostics: Exp001CDiagnostics, diag_min_cs: int) -> go.Figure:
    c_df = diagnostics.factor_correlation_matrix
    n_df = diagnostics.factor_correlation_dates
    z = [
        [float(v) if pd.notna(v) else None for v in row] for row in c_df.to_numpy(dtype=np.float64)
    ]
    txt = [
        [
            f"{_fmt(c_df.iloc[i, j], 3)}<br>(N={int(n_df.iloc[i, j])}日)"
            for j in range(len(c_df.columns))
        ]
        for i in range(len(c_df.index))
    ]
    fig = go.Figure(
        data=go.Heatmap(
            z=z,
            x=list(c_df.columns),
            y=list(c_df.index),
            text=txt,
            texttemplate="%{text}",
            colorscale="Blues",
            zmin=-1.0,
            zmax=1.0,
            colorbar={"title": "Mean Daily Spearman"},
        )
    )
    fig.update_layout(
        title=f"動能因子橫截面等級相關矩陣（統一採用可配置門檻 n ≥ {diag_min_cs}，排除 2025 年 n=3 區間）",
        template="plotly_white",
        height=340,
    )
    return fig


def generate_exp001c_html_report(
    output_path: Path,
    *,
    metadata: Mapping[str, Any],
    dataset_overview_df: pd.DataFrame,
    factors_df: pd.DataFrame,
    daily_ic_df: pd.DataFrame,
    native_summary_df: pd.DataFrame,
    common_summary_df: pd.DataFrame,
    daily_quantile_df: pd.DataFrame,
    quantile_summary_df: pd.DataFrame,
    benchmark_aligned_df: pd.DataFrame,
    diagnostics: Exp001CDiagnostics,
    factor_names: Sequence[str],
    horizons: Sequence[int],
    calendar_dates: Sequence[date],
    min_cross_section_size: int,
    diagnostics_min_cross_section_size: int,
    n_groups: int,
    rolling_ic_window: int,
    rolling_ic_min_periods: int,
) -> Path:
    """Render standalone offline Plotly HTML report with sequential Sections 1-15."""
    fig_nat = _ic_heatmap(
        native_summary_df,
        factor_names,
        horizons,
        f"Native Sample Spearman Rank IC 熱圖（各因子獨立評估，n ≥ {min_cross_section_size}）",
    )
    fig_com = _ic_heatmap(
        common_summary_df,
        factor_names,
        horizons,
        f"Common Sample Spearman Rank IC 熱圖（三因子共同標的與日期交集，n ≥ {min_cross_section_size}）",
    )
    fig_nvc = _native_vs_common_bar(native_summary_df, common_summary_df, factor_names, horizons)
    fig_bm = _benchmark_comparison_chart(benchmark_aligned_df, factor_names, horizons)
    fig_q, fig_cum, fig_sp, fig_miss = _quantile_and_spread_charts(
        daily_quantile_df, quantile_summary_df, factor_names, horizons, calendar_dates, n_groups
    )
    fig_cs, fig_roll, fig_ev = _rolling_ic_and_timeline_charts(
        daily_ic_df,
        factors_df,
        factor_names,
        horizons,
        calendar_dates,
        min_cross_section_size,
        rolling_ic_window,
        rolling_ic_min_periods,
    )
    fig_corr = _corr_heatmap(diagnostics, diagnostics_min_cross_section_size)

    plotly_js = get_plotlyjs()
    run_id = html.escape(str(metadata.get("run_id", "")))
    exec_ts = html.escape(str(metadata.get("executed_at", "")))
    git_commit = html.escape(str(metadata.get("git_commit", "unknown")))
    rt_s = _fmt(metadata.get("runtime_seconds"), 2)
    mem_mb = _fmt(metadata.get("peak_memory_mb"), 2)
    zero_eps = metadata.get("config", {}).get("analysis", {}).get("zero_return_rank_eps", 1e-12)

    pct_ic = {"positive_rank_ic_ratio", "mean_coverage", "coverage_loss_obs_pct"}
    pct_q = {
        "missing_label_rate_eval",
        "missing_label_rate_all_assigned",
        "mean_forward_return",
        "median_of_daily_mean_return",
        "mean_of_daily_median_return",
        "mean_top_minus_bottom_spread",
        "median_top_minus_bottom_spread",
        "unfiltered_mean_spread_all_assigned",
    }
    pct_bm = {
        "unconditional_benchmark_mean",
        "unconditional_benchmark_median",
        "aligned_benchmark_mean",
        "aligned_benchmark_median",
        "high_quantile_mean",
        "low_quantile_mean",
        "high_quantile_excess_return",
        "low_quantile_excess_return",
    }

    html_doc = f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>EXP001C — 研究方法論修正與統合動能基準報告 ({run_id})</title>
  <script type="text/javascript">{plotly_js}</script>
  <style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans TC", sans-serif;
           margin: 0; padding: 24px 36px; background: #f8fafc; color: #0f172a; line-height: 1.6; }}
    h1 {{ border-bottom: 3px solid #1e293b; padding-bottom: 8px; margin-bottom: 12px; }}
    h2 {{ color: #1e293b; border-left: 4px solid #2563eb; padding-left: 10px; margin-top: 28px; }}
    h3 {{ color: #334155; margin-top: 18px; }}
    .card {{ background: #ffffff; border: 1px solid #e2e8f0; border-radius: 8px;
             padding: 18px 22px; margin: 16px 0; box-shadow: 0 1px 2px rgba(15,23,42,0.04); }}
    .warn-box {{ background: #fffbeb; border-left: 4px solid #d97706; padding: 12px 16px;
                 border-radius: 4px; margin: 12px 0; }}
    .kpi-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(175px, 1fr));
                 gap: 12px; margin: 12px 0; }}
    .kpi {{ background: #f1f5f9; border-radius: 6px; padding: 10px 14px; }}
    .kpi-label {{ font-size: 12px; color: #475569; }}
    .kpi-val {{ font-size: 17px; font-weight: 700; color: #0f172a; }}
    table {{ border-collapse: collapse; width: 100%; font-size: 12.5px; margin: 10px 0; }}
    th, td {{ border: 1px solid #cbd5e1; padding: 5px 7px; text-align: right; }}
    th {{ background: #f1f5f9; color: #0f172a; font-weight: 600; }}
    td:first-child, th:first-child, td:nth-child(2), th:nth-child(2) {{ text-align: left; }}
    .empty-note {{ color: #64748b; font-style: italic; }}
    code {{ background: #e2e8f0; padding: 1px 4px; border-radius: 3px; font-size: 90%; }}
  </style>
</head>
<body>
  <h1>EXP001C — 台股橫截面動能研究方法論修正與統合基準報告</h1>

  <div class="warn-box">
    <strong>重要研究與統計聲明：</strong>本報告整合 <code>EXP001B</code> 向量化數值基礎設施與獨立研究審計全部 P1/P2/P3 方法論修補（<code>EXP001-AUD-001..005, 007, 008</code>）。本機實盤樣本僅含 <strong>8 檔普通股</strong>（另 <code>0050</code> ETF 為獨立基準），非重疊視窗數極少，<strong>絕不可宣稱投資獲利能力、市場 Alpha 或統計顯著性，亦不構成投資建議</strong>；所有分組報酬均為<strong>不含交易成本之研究統計</strong>。
  </div>

  <div class="card">
    <h2>1. 實驗總覽（Experiment Overview）</h2>
    <div class="kpi-grid">
      <div class="kpi"><div class="kpi-label">Run ID</div><div class="kpi-val">{run_id}</div></div>
      <div class="kpi"><div class="kpi-label">執行時間 (Asia/Taipei)</div><div class="kpi-val">{exec_ts}</div></div>
      <div class="kpi"><div class="kpi-label">Git Commit</div><div class="kpi-val">{git_commit[:12]}</div></div>
      <div class="kpi"><div class="kpi-label">截面 / 診斷門檻</div><div class="kpi-val">n ≥ {min_cross_section_size} / n ≥ {diagnostics_min_cross_section_size}</div></div>
      <div class="kpi"><div class="kpi-label">排名零值正規化容差</div><div class="kpi-val">|r| ≤ {zero_eps:.0e} → 0</div></div>
      <div class="kpi"><div class="kpi-label">耗時 / 峰值 RSS</div><div class="kpi-val">{rt_s}s / {mem_mb} MB</div></div>
    </div>
    <p>本實驗明確區分<strong>決策日資格遮罩</strong>（歷史宇宙、因子資格、三因子共同決策資格——絕不存取未來標籤）與<strong>事後評估遮罩</strong>（有效配對、各組實現門檻、跨組同日對齊與基準配對日）。</p>
  </div>

  <div class="card">
    <h2>2. 資料集覆蓋率（Dataset Coverage）</h2>
    {_df_html(dataset_overview_df)}
  </div>

  <div class="card">
    <h2>3. Native Sample Rank IC 熱圖與摘要</h2>
    {_div(fig_nat)}
    {_df_html(native_summary_df, pct_cols=pct_ic)}
  </div>

  <div class="card">
    <h2>4. Common Sample Rank IC 熱圖與摘要（三因子同日同股交集）</h2>
    {_div(fig_com)}
    {_df_html(common_summary_df, pct_cols=pct_ic)}
  </div>

  <div class="card">
    <h2>5. Native vs Common Sample 對照分析（辛普森悖論揭露）</h2>
    {_div(fig_nvc)}
    <h3>二因子共同樣本補充對照（含 MOM_20 ∩ MOM_60）</h3>
    {_df_html(diagnostics.pairwise_common_ic_df)}
  </div>

  <div class="card">
    <h2>6. 日期對齊基準比較（0050 全期 vs 日期精確對齊超額報酬）</h2>
    {_div(fig_bm)}
    {_df_html(benchmark_aligned_df, pct_cols=pct_bm)}
  </div>

  <div class="card">
    <h2>7. 修正後分組前瞻報酬比較（同日遮罩與同步非重疊累積財富）</h2>
    {_div(fig_q)}
    {_div(fig_cum)}
    <h3>分組前瞻報酬完整統計表（嚴格滿足 Mean(Q_top − Q_bottom) = Mean(Q_top) − Mean(Q_bottom)）</h3>
    {_df_html(quantile_summary_df, pct_cols=pct_q)}
  </div>

  <div class="card">
    <h2>8. 修正後多空價差比較（EXP001-AUD-001 修正前後對照）</h2>
    {_div(fig_sp)}
  </div>

  <div class="card">
    <h2>9. 缺漏標籤診斷與樣本排除明細（含 benchmark_label）</h2>
    {_div(fig_miss)}
    {_df_html(diagnostics.exclusions_df)}
  </div>

  <div class="card">
    <h2>10. 每日橫截面樣本數分佈</h2>
    {_div(fig_cs)}
  </div>

  <div class="card">
    <h2>11. 交易所日曆對齊滾動平均 Rank IC（無跨月空白連線）</h2>
    {_div(fig_roll)}
  </div>

  <div class="card">
    <h2>12. 因子相關矩陣、排名自相關與連續交易日換手率</h2>
    {_div(fig_corr)}
    <h3>排名自相關（統一門檻 n ≥ {diagnostics_min_cross_section_size}）</h3>
    {_df_html(diagnostics.rank_autocorrelation_df)}
    <h3>頂層組連續交易日換手率（獨立區分跨空白斷層跳躍）</h3>
    {_df_html(diagnostics.top_group_turnover_df, pct_cols={"mean_consecutive_daily_turnover", "median_consecutive_daily_turnover"})}
  </div>

  <div class="card">
    <h2>13. 有效評估日期分佈（時間軸覆蓋與斷層視覺化）</h2>
    {_div(fig_ev)}
  </div>

  <div class="card">
    <h2>14. 分期統計（2024H1 / 2024H2 / 2025）</h2>
    {_df_html(diagnostics.subperiod_ic_df)}
  </div>

  <div class="card">
    <h2>15. 財務指標定義與已知限制（Metric Definitions &amp; Limitations）</h2>
    <ul>
      <li><strong><code>MOM_N(t)</code></strong>：<code>TRI(t) / TRI(t-N) - 1</code>（完整 <code>N+1</code> 個交易所交易日視窗，無 forward-fill、不跨不支援公司行動）。</li>
      <li><strong><code>FWD_hD</code></strong>：訊號 <code>T</code> 收盤後，<code>T+1</code> 開盤進場、<code>T+1+h</code> 開盤出場（含權息開盤對開盤報酬）。</li>
      <li><strong>排名零值正規化</strong>：僅於等級排名（Spearman Rank IC／平手偵測）將 <code>|x| ≤ {zero_eps:.0e}</code> 映射為 <code>0.0</code>（消除 <code>(1/x)*x - 1 = -1.11e-16</code> 等 1-ULP 雜訊），原始報酬值與均值／價差 100% 保留未四捨五入。</li>
      <li><strong>分組摘要中位數區分</strong>：<code>median_of_daily_mean_return</code> 為每日組均報酬之時間中位數（與 <code>median_top_minus_bottom_spread</code> 口徑一致）；<code>mean_of_daily_median_return</code> 為每日組內中位報酬之時間平均。</li>
      <li><strong>殘餘結構限制（<code>EXP001-AUD-006</code>，延至 EXP002）</strong>：本機僅 8 檔普通股且 2025 年有效日為 0、<code>2888</code>/<code>3481</code> 事件後缺 <code>tri_segment_id</code>、奇數截面 Q1/Q2 檔數不對稱、<code>0050</code> 2025-06-18 1 拆 4 為 <code>INFERRED_FROM_REFERENCE_PRICE</code>（數值已獨立核實）。</li>
    </ul>
  </div>
</body>
</html>
"""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(html_doc, encoding="utf-8")
    return output_path
