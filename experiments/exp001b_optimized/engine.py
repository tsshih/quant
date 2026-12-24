"""Vectorized momentum factors, hybrid forward returns, and vectorized cross-sectional analysis.

All numerical operations preserve 100% mathematical & PIT equivalence with EXP001:
- Dense ``[T, S]`` arrays aligned strictly to exchange trading sessions (zero compression,
  zero forward-filling of prices or TRI).
- O(1) prefix-sum rolling validity masks & interval corporate-action coverage checks.
- Exact PIT fallback to ``PointInTimeDataLoader.view()`` / ``compute_momentum_from_view()``
  for any ``(date, symbol)`` cell flagged by ``pit_tr_dirty`` (late prices, late/revised CA,
  ``NaT available_at``, or materialized TRI dependency mismatch).
- Hybrid vectorized ``tr_open_exit[exit] / tr_open_entry[entry] - 1`` forward returns with
  authoritative ``compute_open_to_open_holding_return()`` scalar fallback whenever vectorized
  equivalence cannot be strictly established (e.g. post-discontinuity windows, late events,
  or non-standard evaluation cutoffs).
- Vectorized NumPy cross-sectional Pearson IC, Spearman Rank IC (exact average ranks),
  decision-date-only quantile assignment, and diagnostics.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime

import numpy as np
import pandas as pd

from experiments.exp001_momentum.analysis import (
    SUPPORTED_QUANTILE_COUNTS,
    FactorDiagnosticsBundle,
    average_ranks,
    compute_factor_diagnostics,
    pearson_corr,
    spearman_corr,
    summarize_ic,
)
from experiments.exp001_momentum.factors import (
    FactorExclusionReason,
    MomentumFactorResult,
    compute_momentum_from_view,
    factor_column_name,
)
from experiments.exp001_momentum.labels import LabelExclusionReason
from experiments.exp001b_optimized.batch_loader import (
    STATUS_ABSENT,
    STATUS_INVALID_EVENT,
    STATUS_MISSING_EX_DATE_PRICE,
    STATUS_MISSING_PRICE,
    STATUS_OTHER_INVALID,
    STATUS_UNSUPPORTED_CA,
    STATUS_UNVERIFIED_CA,
    STATUS_VALID,
    PITPanelBundle,
)
from twquant.data.adjustments import (
    HoldingPeriodReturnStatus,
    compute_open_to_open_holding_return,
)
from twquant.data.corporate_actions import EVENT_ORDER_PRIORITY
from twquant.data.loader import PointInTimeDataLoader
from twquant.data.storage import ParquetDuckDBStorage
from twquant.domain import ensure_taipei_datetime


@dataclass(frozen=True)
class VectorizedFactorOutputs:
    """Factor DataFrames plus intermediate dense ``[F, T_dec, S]`` matrices & fallback stats."""

    result: MomentumFactorResult
    factor_names: tuple[str, ...]
    values_3d: np.ndarray  # [F, T_dec, S] float64
    valid_3d: np.ndarray  # [F, T_dec, S] bool
    pit_fallback_dates: int
    pit_fallback_cells: int


@dataclass(frozen=True)
class VectorizedLabelOutputs:
    """Label DataFrame plus dense ``[H, T_dec, S]`` matrices & fast-path vs fallback telemetry."""

    labels_df: pd.DataFrame
    horizons: tuple[int, ...]
    returns_3d: np.ndarray  # [H, T_dec, S] float64
    valid_3d: np.ndarray  # [H, T_dec, S] bool
    vectorized_valid_count: int
    vectorized_excluded_count: int
    scalar_fallback_count: int


def _prefix_2d(mask: np.ndarray) -> np.ndarray:
    """Return 1-indexed prefix sums along axis 0: shape ``(T + 1, S)``."""
    t_len, s_len = mask.shape
    out = np.zeros((t_len + 1, s_len), dtype=np.int32)
    if t_len > 0 and s_len > 0:
        np.cumsum(mask.astype(np.int32), axis=0, out=out[1:])
    return out


def compute_momentum_vectorized(
    panel: PITPanelBundle,
    *,
    windows: Sequence[int] = (20, 60, 120),
    allow_verified_suspension_inside_window: bool = True,
    storage: ParquetDuckDBStorage | None = None,
) -> VectorizedFactorOutputs:
    """Vectorized ``[T, S]`` momentum calculation with exact PIT dirty-cell fallback."""
    s_len = len(panel.symbols)
    dec_idx = panel.decision_indices
    t_dec = len(dec_idx)
    f_names = tuple(factor_column_name(int(w)) for w in windows)
    f_len = len(windows)

    values_3d = np.full((f_len, t_dec, s_len), np.nan, dtype=np.float64)
    valid_3d = np.zeros((f_len, t_dec, s_len), dtype=bool)
    had_susp_3d = np.zeros((f_len, t_dec, s_len), dtype=bool)
    reason_3d = np.full((f_len, t_dec, s_len), None, dtype=object)
    tri_start_3d = np.full((f_len, t_dec, s_len), np.nan, dtype=np.float64)
    tri_end_3d = np.full((f_len, t_dec, s_len), np.nan, dtype=np.float64)

    # Precompute O(1) prefix sums for inner-window & interval-coverage diagnostics
    st = panel.tr_status
    absent = st == STATUS_ABSENT
    miss_p = (st == STATUS_MISSING_PRICE) | (st == STATUS_MISSING_EX_DATE_PRICE)
    unsup = st == STATUS_UNSUPPORTED_CA
    inv_ev = st == STATUS_INVALID_EVENT
    unver = st == STATUS_UNVERIFIED_CA
    other_inv = (st == STATUS_OTHER_INVALID) | ((st == STATUS_VALID) & (~panel.tr_is_valid))

    # Inner-window verified suspension vs unknown missing trading session
    inner_verified_susp = (absent | miss_p) & panel.px_suspended
    inner_unknown_miss = (absent | miss_p) & (~panel.px_suspended)
    inner_susp_blocked = (
        inner_verified_susp
        if not allow_verified_suspension_inside_window
        else np.zeros_like(inner_verified_susp)
    )
    inner_any_err = unsup | inv_ev | unver | inner_unknown_miss | inner_susp_blocked | other_inv

    p_unsup = _prefix_2d(unsup)
    p_inv_ev = _prefix_2d(inv_ev)
    p_unver = _prefix_2d(unver)
    p_unk_miss = _prefix_2d(inner_unknown_miss)
    p_ver_susp = _prefix_2d(inner_verified_susp)
    p_susp_blk = _prefix_2d(inner_susp_blocked)
    p_other_inv = _prefix_2d(other_inv)
    p_any_err = _prefix_2d(inner_any_err)
    p_cov_bad = _prefix_2d(~panel.step_cov_ok)

    # Endpoint validity masks
    tri_ok = np.isfinite(panel.tr_tri) & (panel.tr_tri > 0.0)
    end_valid_mat = (st == STATUS_VALID) & panel.tr_is_valid & tri_ok

    # Precompute start_date lookup per (f, t_dec)
    start_dates_2d = np.full((f_len, t_dec), None, dtype=object)

    # Track PIT dirty cells needing exact per-date fallback via PointInTimeDataLoader
    dirty_dates_set: set[int] = set()
    pit_fallback_cells = 0

    for f_i, win in enumerate(windows):
        w = int(win)
        for d_pos in range(t_dec):
            ti = int(dec_idx[d_pos])
            if ti < w:
                # INSUFFICIENT_LOOKBACK across all active common stocks on this date
                active_row = panel.active_common_mask[ti]
                reason_3d[f_i, d_pos, active_row] = (
                    FactorExclusionReason.INSUFFICIENT_LOOKBACK.value
                )
                continue

            si_start = ti - w
            start_d = panel.all_trading_days[si_start]
            start_dates_2d[f_i, d_pos] = start_d

            active_row = panel.active_common_mask[ti]
            if not active_row.any():
                continue

            if not panel.has_total_return_dataset:
                reason_3d[f_i, d_pos, active_row] = (
                    FactorExclusionReason.TOTAL_RETURN_DATASET_MISSING.value
                )
                continue

            # If any active common stock is PIT-dirty at ti, defer this date to exact PIT fallback
            if (panel.pit_tr_dirty[ti] & active_row).any():
                dirty_dates_set.add(d_pos)
                pit_fallback_cells += int((panel.pit_tr_dirty[ti] & active_row).sum())

            # Vectorized evaluation across ALL symbols s in [0, S) for (f_i, d_pos)
            # Only non-dirty active common stocks are filled here; dirty ones overwritten below.
            todo = active_row & (~panel.pit_tr_dirty[ti])
            if not todo.any():
                continue

            # Step 2: Check end observation at ti
            end_st = st[ti]
            end_abs = todo & (end_st == STATUS_ABSENT)
            if end_abs.any():
                reason_3d[f_i, d_pos, end_abs & panel.px_suspended[ti]] = (
                    FactorExclusionReason.SUSPENDED_AT_ENDPOINT.value
                )
                reason_3d[f_i, d_pos, end_abs & (~panel.px_suspended[ti])] = (
                    FactorExclusionReason.MISSING_ENDPOINT_DATA.value
                )
                todo = todo & (~end_abs)

            end_unsup = todo & (end_st == STATUS_UNSUPPORTED_CA)
            if end_unsup.any():
                reason_3d[f_i, d_pos, end_unsup] = (
                    FactorExclusionReason.UNSUPPORTED_CORPORATE_ACTION.value
                )
                todo = todo & (~end_unsup)

            end_inv = todo & (end_st == STATUS_INVALID_EVENT)
            if end_inv.any():
                reason_3d[f_i, d_pos, end_inv] = (
                    FactorExclusionReason.INVALID_CORPORATE_ACTION.value
                )
                todo = todo & (~end_inv)

            end_unver = todo & (end_st == STATUS_UNVERIFIED_CA)
            if end_unver.any():
                reason_3d[f_i, d_pos, end_unver] = (
                    FactorExclusionReason.UNVERIFIED_CORPORATE_ACTIONS.value
                )
                todo = todo & (~end_unver)

            end_mp = todo & (
                (end_st == STATUS_MISSING_PRICE) | (end_st == STATUS_MISSING_EX_DATE_PRICE)
            )
            if end_mp.any():
                reason_3d[f_i, d_pos, end_mp & panel.px_suspended[ti]] = (
                    FactorExclusionReason.SUSPENDED_AT_ENDPOINT.value
                )
                reason_3d[f_i, d_pos, end_mp & (~panel.px_suspended[ti])] = (
                    FactorExclusionReason.MISSING_ENDPOINT_DATA.value
                )
                todo = todo & (~end_mp)

            if not todo.any():
                continue

            # Step 3: Check start observation at si_start
            st_start = st[si_start]
            start_abs = todo & (st_start == STATUS_ABSENT)
            if start_abs.any():
                for s_i in np.flatnonzero(start_abs):
                    ld = panel.pit_listing_date[ti, s_i]
                    if ld is not None and start_d < ld:
                        reason_3d[f_i, d_pos, s_i] = (
                            FactorExclusionReason.INSUFFICIENT_LISTING_HISTORY.value
                        )
                    elif panel.px_suspended[si_start, s_i]:
                        reason_3d[f_i, d_pos, s_i] = (
                            FactorExclusionReason.SUSPENDED_AT_START_ENDPOINT.value
                        )
                    else:
                        reason_3d[f_i, d_pos, s_i] = (
                            FactorExclusionReason.MISSING_START_ENDPOINT_DATA.value
                        )
                todo = todo & (~start_abs)

            start_unsup = todo & (st_start == STATUS_UNSUPPORTED_CA)
            if start_unsup.any():
                reason_3d[f_i, d_pos, start_unsup] = (
                    FactorExclusionReason.UNSUPPORTED_CORPORATE_ACTION.value
                )
                todo = todo & (~start_unsup)

            start_inv = todo & (st_start == STATUS_INVALID_EVENT)
            if start_inv.any():
                reason_3d[f_i, d_pos, start_inv] = (
                    FactorExclusionReason.INVALID_CORPORATE_ACTION.value
                )
                todo = todo & (~start_inv)

            start_unver = todo & (st_start == STATUS_UNVERIFIED_CA)
            if start_unver.any():
                reason_3d[f_i, d_pos, start_unver] = (
                    FactorExclusionReason.UNVERIFIED_CORPORATE_ACTIONS.value
                )
                todo = todo & (~start_unver)

            start_mp = todo & (
                (st_start == STATUS_MISSING_PRICE) | (st_start == STATUS_MISSING_EX_DATE_PRICE)
            )
            if start_mp.any():
                reason_3d[f_i, d_pos, start_mp & panel.px_suspended[si_start]] = (
                    FactorExclusionReason.SUSPENDED_AT_START_ENDPOINT.value
                )
                reason_3d[f_i, d_pos, start_mp & (~panel.px_suspended[si_start])] = (
                    FactorExclusionReason.MISSING_START_ENDPOINT_DATA.value
                )
                todo = todo & (~start_mp)

            if not todo.any():
                continue

            # Step 4: Interval corporate action coverage over (si_start, ti]
            if panel.has_ca_coverage_metadata:
                cov_bad = todo & ((p_cov_bad[ti + 1] - p_cov_bad[si_start + 1]) > 0)
                if cov_bad.any():
                    reason_3d[f_i, d_pos, cov_bad] = (
                        FactorExclusionReason.UNVERIFIED_CORPORATE_ACTIONS.value
                    )
                    todo = todo & (~cov_bad)

            if not todo.any():
                continue

            # Step 5: Inner window (si_start + 1 .. ti - 1) continuity via O(1) prefix sums
            lo_in = si_start + 1
            hi_in = ti  # exclusive -> covers [si_start+1, ti-1]
            has_err = todo & ((p_any_err[hi_in] - p_any_err[lo_in]) > 0)
            if has_err.any():
                # Fast path when exactly one error type exists in (si_start, ti);
                # exact earliest-index scan ONLY when multiple error types overlap.
                c_unsup = (p_unsup[hi_in] - p_unsup[lo_in]) > 0
                c_inv = (p_inv_ev[hi_in] - p_inv_ev[lo_in]) > 0
                c_unver = (p_unver[hi_in] - p_unver[lo_in]) > 0
                c_unk = (p_unk_miss[hi_in] - p_unk_miss[lo_in]) > 0
                c_sblk = (p_susp_blk[hi_in] - p_susp_blk[lo_in]) > 0
                c_oth = (p_other_inv[hi_in] - p_other_inv[lo_in]) > 0
                n_types = (
                    c_unsup.astype(np.int8)
                    + c_inv.astype(np.int8)
                    + c_unver.astype(np.int8)
                    + c_unk.astype(np.int8)
                    + c_sblk.astype(np.int8)
                    + c_oth.astype(np.int8)
                )
                single = has_err & (n_types == 1)
                if single.any():
                    reason_3d[f_i, d_pos, single & c_unsup] = (
                        FactorExclusionReason.UNSUPPORTED_CORPORATE_ACTION.value
                    )
                    reason_3d[f_i, d_pos, single & c_inv] = (
                        FactorExclusionReason.INVALID_CORPORATE_ACTION.value
                    )
                    reason_3d[f_i, d_pos, single & c_unver] = (
                        FactorExclusionReason.UNVERIFIED_CORPORATE_ACTIONS.value
                    )
                    reason_3d[f_i, d_pos, single & c_unk] = (
                        FactorExclusionReason.MISSING_INTERNAL_SESSION.value
                    )
                    reason_3d[f_i, d_pos, single & c_sblk] = (
                        FactorExclusionReason.SUSPENDED_INSIDE_WINDOW.value
                    )
                    reason_3d[f_i, d_pos, single & c_oth] = (
                        FactorExclusionReason.INVALID_ADJUSTMENT_STATUS.value
                    )
                multi = has_err & (n_types > 1)
                if multi.any():
                    for s_i in np.flatnonzero(multi):
                        first_rel = int(np.flatnonzero(inner_any_err[lo_in:hi_in, s_i])[0])
                        k_err = lo_in + first_rel
                        if unsup[k_err, s_i]:
                            reason_3d[f_i, d_pos, s_i] = (
                                FactorExclusionReason.UNSUPPORTED_CORPORATE_ACTION.value
                            )
                        elif inv_ev[k_err, s_i]:
                            reason_3d[f_i, d_pos, s_i] = (
                                FactorExclusionReason.INVALID_CORPORATE_ACTION.value
                            )
                        elif unver[k_err, s_i]:
                            reason_3d[f_i, d_pos, s_i] = (
                                FactorExclusionReason.UNVERIFIED_CORPORATE_ACTIONS.value
                            )
                        elif inner_unknown_miss[k_err, s_i]:
                            reason_3d[f_i, d_pos, s_i] = (
                                FactorExclusionReason.MISSING_INTERNAL_SESSION.value
                            )
                        elif inner_susp_blocked[k_err, s_i]:
                            reason_3d[f_i, d_pos, s_i] = (
                                FactorExclusionReason.SUSPENDED_INSIDE_WINDOW.value
                            )
                        else:
                            reason_3d[f_i, d_pos, s_i] = (
                                FactorExclusionReason.INVALID_ADJUSTMENT_STATUS.value
                            )
                todo = todo & (~has_err)

            if not todo.any():
                continue

            # Step 6: Endpoint validity, same non-negative segment ID & finite positive TRI
            both_ok = todo & end_valid_mat[ti] & end_valid_mat[si_start]
            bad_ep = todo & (~both_ok)
            if bad_ep.any():
                reason_3d[f_i, d_pos, bad_ep] = (
                    FactorExclusionReason.INVALID_ADJUSTMENT_STATUS.value
                )
            if both_ok.any() and panel.has_tri_segment_id:
                seg_s = panel.tr_segment_id[si_start]
                seg_e = panel.tr_segment_id[ti]
                same_seg = (seg_s >= 0) & (seg_e >= 0) & (seg_s == seg_e)
                cross_seg = both_ok & (~same_seg)
                if cross_seg.any():
                    reason_3d[f_i, d_pos, cross_seg] = (
                        FactorExclusionReason.CROSS_SEGMENT_DISCONTINUITY.value
                    )
                    both_ok = both_ok & same_seg
            if both_ok.any():
                ts_vals = panel.tr_tri[si_start, both_ok]
                te_vals = panel.tr_tri[ti, both_ok]
                tri_start_3d[f_i, d_pos, both_ok] = ts_vals
                tri_end_3d[f_i, d_pos, both_ok] = te_vals
                values_3d[f_i, d_pos, both_ok] = te_vals / ts_vals - 1.0
                valid_3d[f_i, d_pos, both_ok] = True
                had_susp_3d[f_i, d_pos, both_ok] = (
                    p_ver_susp[hi_in, both_ok] - p_ver_susp[lo_in, both_ok]
                ) > 0

    # Exact PIT fallback for any dirty decision dates (late prices, late/revised CA, etc.)
    if dirty_dates_set and storage is not None:
        ref_loader = PointInTimeDataLoader(
            storage,
            panel.calendar,
            research_markets=panel.research_markets,
            strict_research_scope=panel.strict_research_scope,
        )
        max_lb = max(int(w) for w in windows) + 1
        fname_to_idx = {fn: i for i, fn in enumerate(f_names)}
        for d_pos in sorted(dirty_dates_set):
            ti = int(dec_idx[d_pos])
            d_cur = panel.all_trading_days[ti]
            view = ref_loader.view(panel.calendar.market_close(d_cur), lookback_days=max_lb)
            f_rows, _, _ = compute_momentum_from_view(
                view,
                panel.calendar,
                windows=windows,
                research_markets=panel.research_markets,
                coverage_records=panel.ca_coverage_records,
                has_coverage_metadata=panel.has_ca_coverage_metadata,
                allow_verified_suspension_inside_window=allow_verified_suspension_inside_window,
            )
            for row in f_rows:
                sym = str(row["symbol"])
                s_i = panel.symbol_to_idx.get(sym)
                f_i = fname_to_idx.get(str(row["factor_name"]))
                if s_i is None or f_i is None or not panel.pit_tr_dirty[ti, s_i]:
                    continue
                start_dates_2d[f_i, d_pos] = row["start_date"]
                tri_start_3d[f_i, d_pos, s_i] = float(row["tri_start"])
                tri_end_3d[f_i, d_pos, s_i] = float(row["tri_end"])
                values_3d[f_i, d_pos, s_i] = float(row["value"])
                valid_3d[f_i, d_pos, s_i] = bool(row["is_valid"])
                reason_3d[f_i, d_pos, s_i] = row["exclusion_reason"]
                had_susp_3d[f_i, d_pos, s_i] = bool(row["had_verified_suspension"])

    # Materialize tidy DataFrames matching EXP001 exact schema via vectorized column extraction
    active_dec = panel.active_common_mask[dec_idx]  # [T_dec, S]
    d_nz, s_nz = np.nonzero(active_dec)
    n_pairs = len(d_nz)

    dec_dates_arr = np.array(panel.decision_dates, dtype=object)
    dec_as_of_arr = np.array(
        [panel.calendar.market_close(d) for d in panel.decision_dates], dtype=object
    )
    syms_arr = np.array(panel.symbols, dtype=object)
    dec_mkt = panel.pit_market[dec_idx]
    dec_stype = panel.pit_security_type[dec_idx]

    if n_pairs > 0 and f_len > 0:
        frames: list[pd.DataFrame] = []
        base_dates = dec_dates_arr[d_nz]
        base_as_of = dec_as_of_arr[d_nz]
        base_syms = syms_arr[s_nz]
        base_mkt = dec_mkt[d_nz, s_nz]
        base_stype = dec_stype[d_nz, s_nz]
        for f_i, win in enumerate(windows):
            frames.append(
                pd.DataFrame(
                    {
                        "date": base_dates,
                        "as_of": base_as_of,
                        "symbol": base_syms,
                        "factor_name": f_names[f_i],
                        "window": int(win),
                        "start_date": start_dates_2d[f_i, d_nz],
                        "tri_start": tri_start_3d[f_i, d_nz, s_nz],
                        "tri_end": tri_end_3d[f_i, d_nz, s_nz],
                        "value": values_3d[f_i, d_nz, s_nz],
                        "is_valid": valid_3d[f_i, d_nz, s_nz],
                        "exclusion_reason": reason_3d[f_i, d_nz, s_nz],
                        "had_verified_suspension": had_susp_3d[f_i, d_nz, s_nz],
                        "market": base_mkt,
                        "security_type": base_stype,
                    }
                )
            )
        factors_df = (
            pd.concat(frames, ignore_index=True)
            .sort_values(["date", "factor_name", "symbol"], kind="mergesort")
            .reset_index(drop=True)
        )
    else:
        factors_df = pd.DataFrame(
            columns=[
                "date",
                "as_of",
                "symbol",
                "factor_name",
                "window",
                "start_date",
                "tri_start",
                "tri_end",
                "value",
                "is_valid",
                "exclusion_reason",
                "had_verified_suspension",
                "market",
                "security_type",
            ]
        )

    # Universe exclusions & daily counts
    excl_frames: list[pd.DataFrame] = []
    for mask_mat, reason_val in (
        (
            panel.out_of_market_mask[dec_idx],
            FactorExclusionReason.OUT_OF_RESEARCH_MARKET.value,
        ),
        (
            panel.excluded_non_common_mask[dec_idx],
            FactorExclusionReason.EXCLUDED_NON_COMMON_STOCK.value,
        ),
    ):
        ed, es = np.nonzero(mask_mat)
        if len(ed) > 0:
            excl_frames.append(
                pd.DataFrame(
                    {
                        "date": dec_dates_arr[ed],
                        "symbol": syms_arr[es],
                        "security_type": dec_stype[ed, es],
                        "market": dec_mkt[ed, es],
                        "exclusion_reason": reason_val,
                    }
                )
            )
    universe_exclusions_df = (
        pd.concat(excl_frames, ignore_index=True)
        .sort_values(["date", "symbol"], kind="mergesort")
        .reset_index(drop=True)
        if excl_frames
        else pd.DataFrame(columns=["date", "symbol", "security_type", "market", "exclusion_reason"])
    )

    elig_cnt = active_dec.sum(axis=1).astype(np.int64)
    excl_cnt = (
        panel.excluded_non_common_mask[dec_idx].sum(axis=1)
        + panel.out_of_market_mask[dec_idx].sum(axis=1)
    ).astype(np.int64)
    daily_counts_df = pd.DataFrame(
        {
            "date": dec_dates_arr,
            "as_of": dec_as_of_arr,
            "total_active_securities": elig_cnt + excl_cnt,
            "eligible_common_stocks": elig_cnt,
            "excluded_non_common_stocks": excl_cnt,
        }
    )

    return VectorizedFactorOutputs(
        result=MomentumFactorResult(
            factors_df=factors_df,
            universe_exclusions_df=universe_exclusions_df,
            daily_universe_counts_df=daily_counts_df,
        ),
        factor_names=f_names,
        values_3d=values_3d,
        valid_3d=valid_3d,
        pit_fallback_dates=len(dirty_dates_set),
        pit_fallback_cells=pit_fallback_cells,
    )


def compute_forward_returns_vectorized(
    panel: PITPanelBundle,
    *,
    horizons: Sequence[int] = (1, 5, 10, 20),
    benchmark_symbol: str | None = "0050",
    evaluation_as_of: datetime | None = None,
) -> VectorizedLabelOutputs:
    """Hybrid vectorized ``tr_open_exit / tr_open_entry - 1`` with authoritative scalar fallback.

    Preserves 100% numerical & status equivalence with ``compute_open_to_open_holding_return()``.
    """
    eval_cutoff = (
        ensure_taipei_datetime(evaluation_as_of, "evaluation_as_of")
        if evaluation_as_of is not None
        else None
    )
    t_len = len(panel.all_trading_days)
    s_len = len(panel.symbols)
    dec_idx = panel.decision_indices
    t_dec = len(dec_idx)
    h_tuple = tuple(int(h) for h in horizons)
    h_len = len(h_tuple)

    bm_sym = str(benchmark_symbol).strip() if benchmark_symbol else None
    bm_s_idx = panel.symbol_to_idx.get(bm_sym) if bm_sym is not None else None

    # Precompute O(1) prefix sums over corporate action status, coverage, and late-event flags
    st = panel.tr_status
    bad_ca = (
        (st == STATUS_UNSUPPORTED_CA) | (st == STATUS_INVALID_EVENT) | (st == STATUS_UNVERIFIED_CA)
    )
    p_bad_ca = _prefix_2d(bad_ca)
    p_cov_bad = _prefix_2d(~panel.step_cov_ok)
    p_late = _prefix_2d(panel.pit_ca_late_for_labels)

    valid_entry_open = (
        panel.px_present & (~panel.px_suspended) & np.isfinite(panel.px_open) & (panel.px_open > 0)
    )
    tr_entry_ok = (
        panel.tr_is_valid
        & (st == STATUS_VALID)
        & np.isfinite(panel.tr_open_entry)
        & (panel.tr_open_entry > 0.0)
    )
    tr_exit_ok = (
        panel.tr_is_valid
        & (st == STATUS_VALID)
        & np.isfinite(panel.tr_open_exit)
        & (panel.tr_open_exit > 0.0)
    )

    # Pre-index per-symbol daily_prices & corporate_actions for fast O(log N) scalar fallback
    px_by_sym: dict[str, tuple[list[date], pd.DataFrame]] = {}
    if not panel.daily_prices_df.empty:
        for sym, grp in panel.daily_prices_df.groupby("symbol", sort=False):
            g_sorted = grp.sort_values("date", kind="mergesort").reset_index(drop=True)
            px_by_sym[str(sym)] = (g_sorted["date"].tolist(), g_sorted)

    ca_by_sym: dict[str, tuple[list[date], pd.DataFrame]] = {}
    ca_any_mask = np.zeros((t_len, s_len), dtype=bool)
    if panel.corporate_actions_df is not None and not panel.corporate_actions_df.empty:
        ex_col = "ex_date" if "ex_date" in panel.corporate_actions_df.columns else "effective_date"
        all_days_list = list(panel.all_trading_days)
        for sym, grp in panel.corporate_actions_df.groupby("symbol", sort=False):
            g_ca = grp.dropna(subset=[ex_col]).copy()
            if g_ca.empty:
                continue
            ev_col = "event_type" if "event_type" in g_ca.columns else "action_type"
            g_ca["_prio"] = (
                g_ca[ev_col]
                .astype(str)
                .str.strip()
                .str.upper()
                .map(lambda t: EVENT_ORDER_PRIORITY.get(t, 99))
            )
            g_ca = g_ca.sort_values([ex_col, "_prio", "event_id"], kind="mergesort").reset_index(
                drop=True
            )
            ca_dates_list = g_ca[ex_col].tolist()
            ca_by_sym[str(sym)] = (ca_dates_list, g_ca.drop(columns=["_prio"]))
            s_i_opt = panel.symbol_to_idx.get(str(sym))
            if s_i_opt is not None:
                for ex_d in ca_dates_list:
                    # Map event ex_date to earliest trading day >= ex_d (same (d_{k-1}, d_k] bucket)
                    t_pos = bisect_left(all_days_list, ex_d)
                    if t_pos < t_len:
                        ca_any_mask[t_pos, s_i_opt] = True
    p_ca_any = _prefix_2d(ca_any_mask)

    empty_px = panel.daily_prices_df.iloc[0:0].copy()
    empty_ca = (
        panel.corporate_actions_df.iloc[0:0].copy()
        if panel.corporate_actions_df is not None
        else None
    )

    # Dense [H, T_dec, S] arrays for common-stock analysis consumption
    returns_3d = np.full((h_len, t_dec, s_len), np.nan, dtype=np.float64)
    valid_3d = np.zeros((h_len, t_dec, s_len), dtype=bool)

    vec_valid_cnt = 0
    vec_excl_cnt = 0
    fallback_cnt = 0

    all_days = panel.all_trading_days
    close_times = [panel.calendar.market_close(d) for d in all_days]
    active_dec = panel.active_common_mask[dec_idx]  # [T_dec, S]

    # Build target mask per (t_dec, s): common stocks active at t_dec + optional benchmark
    # We track common stock rows and benchmark rows separately to match EXP001 exact rows.
    out_frames: list[pd.DataFrame] = []

    def _eval_mask_for_horizon(
        h_i: int,
        h: int,
        target_mask: np.ndarray,  # [T_dec, S] bool
        *,
        is_benchmark: bool,
    ) -> pd.DataFrame:
        nonlocal vec_valid_cnt, vec_excl_cnt, fallback_cnt
        d_nz, s_nz = np.nonzero(target_mask)
        n = len(d_nz)
        if n == 0:
            return pd.DataFrame()

        t_arr = dec_idx[d_nz]
        entry_t = t_arr + 1
        exit_t = t_arr + 1 + h

        entry_open_arr = np.full(n, np.nan, dtype=np.float64)
        exit_open_arr = np.full(n, np.nan, dtype=np.float64)
        gross_arr = np.full(n, np.nan, dtype=np.float64)
        fwd_arr = np.full(n, np.nan, dtype=np.float64)
        is_val_arr = np.zeros(n, dtype=bool)
        reason_arr = np.full(n, None, dtype=object)
        ev_ids_arr = np.full(n, None, dtype=object)
        entry_d_arr = np.full(n, None, dtype=object)
        exit_d_arr = np.full(n, None, dtype=object)
        lbl_av_arr = np.full(n, None, dtype=object)

        # 1. Calendar boundary checks
        no_entry = entry_t >= t_len
        no_exit = (~no_entry) & (exit_t >= t_len)
        in_cal = (~no_entry) & (~no_exit)

        reason_arr[no_entry] = LabelExclusionReason.CALENDAR_BOUNDARY_ENTRY.value
        reason_arr[no_exit] = LabelExclusionReason.CALENDAR_BOUNDARY_EXIT.value
        vec_excl_cnt += int(no_entry.sum() + no_exit.sum())

        if no_exit.any():
            for idx_p in np.flatnonzero(no_exit):
                entry_d_arr[idx_p] = all_days[int(entry_t[idx_p])]

        if in_cal.any():
            ic_pos = np.flatnonzero(in_cal)
            en_t = entry_t[ic_pos]
            ex_t = exit_t[ic_pos]
            sy_i = s_nz[ic_pos]

            for pos_local, p_idx in enumerate(ic_pos):
                et_i = int(en_t[pos_local])
                xt_i = int(ex_t[pos_local])
                entry_d_arr[p_idx] = all_days[et_i]
                exit_d_arr[p_idx] = all_days[xt_i]
                lbl_av_arr[p_idx] = close_times[xt_i]

            # Check if eval_cutoff blocks exit_date (must route to scalar fallback)
            if eval_cutoff is not None:
                cutoff_ok = np.array(
                    [eval_cutoff >= close_times[int(xt)] for xt in ex_t], dtype=bool
                )
            else:
                cutoff_ok = np.ones(len(ic_pos), dtype=bool)

            # Check late prices/events in [en_t, ex_t]
            no_late = (p_late[ex_t + 1, sy_i] - p_late[en_t, sy_i]) == 0
            cov_ok = (
                (p_cov_bad[ex_t + 1, sy_i] - p_cov_bad[en_t + 1, sy_i]) == 0
                if panel.has_ca_coverage_metadata
                else np.ones(len(ic_pos), dtype=bool)
            )
            no_bad_ca = (p_bad_ca[ex_t + 1, sy_i] - p_bad_ca[en_t + 1, sy_i]) == 0

            same_seg_ok = (
                (panel.tr_segment_id[en_t, sy_i] >= 0)
                & (panel.tr_segment_id[ex_t, sy_i] >= 0)
                & (panel.tr_segment_id[en_t, sy_i] == panel.tr_segment_id[ex_t, sy_i])
                if panel.has_tri_segment_id
                else np.ones(len(ic_pos), dtype=bool)
            )

            # Fast-path 1: Verified vectorized tr_open_exit / tr_open_entry - 1
            fast_valid = (
                cutoff_ok
                & no_late
                & cov_ok
                & no_bad_ca
                & same_seg_ok
                & panel.materialized_tr_globally_compatible
                & valid_entry_open[en_t, sy_i]
                & valid_entry_open[ex_t, sy_i]
                & tr_entry_ok[en_t, sy_i]
                & tr_exit_ok[ex_t, sy_i]
            )
            if fast_valid.any():
                fv_pos = ic_pos[fast_valid]
                fv_en = en_t[fast_valid]
                fv_ex = ex_t[fast_valid]
                fv_sy = sy_i[fast_valid]
                eo = panel.px_open[fv_en, fv_sy]
                xo = panel.px_open[fv_ex, fv_sy]
                # Use exact xo / eo when verified COMPLETE coverage proves ZERO corporate actions
                # occurred in (entry_date, exit_date], avoiding 1-ULP IEEE-754 TRI rounding noise
                # that would otherwise break exact 0.0 == 0.0 ties in Spearman Rank IC.
                # For all event-spanning windows, use verified tr_open_exit / tr_open_entry.
                has_ca_in_win = (p_ca_any[fv_ex + 1, fv_sy] - p_ca_any[fv_en + 1, fv_sy]) > 0
                gr = np.where(
                    has_ca_in_win,
                    panel.tr_open_exit[fv_ex, fv_sy] / panel.tr_open_entry[fv_en, fv_sy],
                    xo / eo,
                )
                entry_open_arr[fv_pos] = eo
                exit_open_arr[fv_pos] = xo
                gross_arr[fv_pos] = gr
                fwd_arr[fv_pos] = gr - 1.0
                is_val_arr[fv_pos] = True
                vec_valid_cnt += int(fast_valid.sum())

                # Populate applied_event_ids ONLY for rows with corporate actions in (entry, exit]
                for loc_k in np.flatnonzero(has_ca_in_win):
                    p_idx = int(fv_pos[loc_k])
                    sym_str = panel.symbols[int(fv_sy[loc_k])]
                    ca_entry = ca_by_sym.get(sym_str)
                    if ca_entry is None:
                        continue
                    ca_dates, ca_sorted = ca_entry
                    ed = all_days[int(fv_en[loc_k])]
                    xd = all_days[int(fv_ex[loc_k])]
                    lo_ca = bisect_right(ca_dates, ed)
                    hi_ca = bisect_right(ca_dates, xd)
                    if lo_ca < hi_ca:
                        eids = ca_sorted.iloc[lo_ca:hi_ca]["event_id"].astype(str).tolist()
                        ev_ids_arr[p_idx] = ",".join(dict.fromkeys(eids))

            # Fast-path 2: Instant vectorized exclusions matching exact adjustments.py precedence
            rem = ~fast_valid
            en_present = panel.px_present[en_t, sy_i]
            en_susp = panel.px_suspended[en_t, sy_i]
            en_open_v = panel.px_open[en_t, sy_i]
            ex_present = panel.px_present[ex_t, sy_i]
            ex_susp = panel.px_suspended[ex_t, sy_i]
            ex_open_v = panel.px_open[ex_t, sy_i]

            safe_fast_excl = rem & cutoff_ok & no_late

            m_en_abs = safe_fast_excl & (~en_present)
            if m_en_abs.any():
                p_sub = ic_pos[m_en_abs]
                reason_arr[p_sub] = HoldingPeriodReturnStatus.MISSING_ENTRY_PRICE.value
                vec_excl_cnt += int(m_en_abs.sum())
                rem = rem & (~m_en_abs)
                safe_fast_excl = safe_fast_excl & (~m_en_abs)

            m_en_susp = safe_fast_excl & en_susp
            if m_en_susp.any():
                p_sub = ic_pos[m_en_susp]
                entry_open_arr[p_sub] = en_open_v[m_en_susp]
                reason_arr[p_sub] = HoldingPeriodReturnStatus.SUSPENDED_ENTRY.value
                vec_excl_cnt += int(m_en_susp.sum())
                rem = rem & (~m_en_susp)
                safe_fast_excl = safe_fast_excl & (~m_en_susp)

            m_en_bad_o = safe_fast_excl & (~(np.isfinite(en_open_v) & (en_open_v > 0.0)))
            if m_en_bad_o.any():
                p_sub = ic_pos[m_en_bad_o]
                entry_open_arr[p_sub] = en_open_v[m_en_bad_o]
                reason_arr[p_sub] = HoldingPeriodReturnStatus.MISSING_ENTRY_PRICE.value
                vec_excl_cnt += int(m_en_bad_o.sum())
                rem = rem & (~m_en_bad_o)
                safe_fast_excl = safe_fast_excl & (~m_en_bad_o)

            m_ex_abs = safe_fast_excl & (~ex_present)
            if m_ex_abs.any():
                p_sub = ic_pos[m_ex_abs]
                entry_open_arr[p_sub] = en_open_v[m_ex_abs]
                reason_arr[p_sub] = HoldingPeriodReturnStatus.MISSING_EXIT_PRICE.value
                vec_excl_cnt += int(m_ex_abs.sum())
                rem = rem & (~m_ex_abs)
                safe_fast_excl = safe_fast_excl & (~m_ex_abs)

            m_ex_susp = safe_fast_excl & ex_susp
            if m_ex_susp.any():
                p_sub = ic_pos[m_ex_susp]
                entry_open_arr[p_sub] = en_open_v[m_ex_susp]
                exit_open_arr[p_sub] = ex_open_v[m_ex_susp]
                reason_arr[p_sub] = HoldingPeriodReturnStatus.SUSPENDED_EXIT.value
                vec_excl_cnt += int(m_ex_susp.sum())
                rem = rem & (~m_ex_susp)
                safe_fast_excl = safe_fast_excl & (~m_ex_susp)

            m_ex_bad_o = safe_fast_excl & (~(np.isfinite(ex_open_v) & (ex_open_v > 0.0)))
            if m_ex_bad_o.any():
                p_sub = ic_pos[m_ex_bad_o]
                entry_open_arr[p_sub] = en_open_v[m_ex_bad_o]
                exit_open_arr[p_sub] = ex_open_v[m_ex_bad_o]
                reason_arr[p_sub] = HoldingPeriodReturnStatus.MISSING_EXIT_PRICE.value
                vec_excl_cnt += int(m_ex_bad_o.sum())
                rem = rem & (~m_ex_bad_o)
                safe_fast_excl = safe_fast_excl & (~m_ex_bad_o)

            m_uncov = safe_fast_excl & (~cov_ok)
            if m_uncov.any():
                p_sub = ic_pos[m_uncov]
                entry_open_arr[p_sub] = en_open_v[m_uncov]
                exit_open_arr[p_sub] = ex_open_v[m_uncov]
                reason_arr[p_sub] = HoldingPeriodReturnStatus.UNVERIFIED_CORPORATE_ACTIONS.value
                vec_excl_cnt += int(m_uncov.sum())
                rem = rem & (~m_uncov)

            # Fallback: Authoritative compute_open_to_open_holding_return() for ALL remaining
            # cases (e.g., post-discontinuity windows like 2888/3481, late events, cutoff < exit)
            if rem.any():
                for loc_r in np.flatnonzero(rem):
                    p_idx = int(ic_pos[loc_r])
                    et_i = int(en_t[loc_r])
                    xt_i = int(ex_t[loc_r])
                    s_i = int(sy_i[loc_r])
                    sym_str = panel.symbols[s_i]
                    ed = all_days[et_i]
                    xd = all_days[xt_i]
                    exit_av = close_times[xt_i]
                    lbl_as_of = (
                        eval_cutoff
                        if (eval_cutoff is not None and eval_cutoff < exit_av)
                        else exit_av
                    )

                    px_entry = px_by_sym.get(sym_str)
                    if px_entry is None:
                        win_px = empty_px
                    else:
                        d_list, g_sorted = px_entry
                        lo_p = bisect_left(d_list, ed)
                        hi_p = bisect_right(d_list, xd)
                        win_px = g_sorted.iloc[lo_p:hi_p]

                    ca_entry = ca_by_sym.get(sym_str)
                    if ca_entry is None:
                        win_ca = empty_ca
                    else:
                        ca_dates, ca_sorted = ca_entry
                        lo_c = bisect_right(ca_dates, ed)
                        hi_c = bisect_right(ca_dates, xd)
                        win_ca = ca_sorted.iloc[lo_c:hi_c] if lo_c < hi_c else empty_ca

                    cov_assess = (
                        panel.ca_coverage_by_symbol.get(sym_str)
                        if panel.has_ca_coverage_metadata
                        else None
                    )
                    res = compute_open_to_open_holding_return(
                        win_px,
                        win_ca,
                        symbol=sym_str,
                        entry_date=ed,
                        exit_date=xd,
                        as_of=lbl_as_of,
                        research_markets=panel.research_markets,
                        require_eligibility_metadata=panel.strict_research_scope,
                        coverage_assessment=cov_assess,
                    )
                    fallback_cnt += 1
                    entry_open_arr[p_idx] = res.entry_open if res.entry_open is not None else np.nan
                    exit_open_arr[p_idx] = res.exit_open if res.exit_open is not None else np.nan
                    gross_arr[p_idx] = res.gross_return if res.gross_return is not None else np.nan
                    fwd_arr[p_idx] = res.net_return if res.net_return is not None else np.nan
                    is_val_arr[p_idx] = bool(res.is_valid)
                    reason_arr[p_idx] = None if res.is_valid else str(res.status)
                    ev_ids_arr[p_idx] = (
                        ",".join(res.applied_event_ids) if res.applied_event_ids else None
                    )

        if not is_benchmark:
            returns_3d[h_i, d_nz, s_nz] = fwd_arr
            valid_3d[h_i, d_nz, s_nz] = is_val_arr

        dec_dates_arr = np.array(panel.decision_dates, dtype=object)
        sig_as_of_arr = np.array([close_times[int(ti)] for ti in dec_idx], dtype=object)
        syms_arr = np.array(panel.symbols, dtype=object)

        return pd.DataFrame(
            {
                "date": dec_dates_arr[d_nz],
                "signal_as_of": sig_as_of_arr[d_nz],
                "symbol": syms_arr[s_nz],
                "is_benchmark": is_benchmark,
                "horizon": h,
                "entry_date": entry_d_arr,
                "exit_date": exit_d_arr,
                "label_available_at": lbl_av_arr,
                "entry_open": entry_open_arr,
                "exit_open": exit_open_arr,
                "gross_return": gross_arr,
                "forward_return": fwd_arr,
                "is_valid": is_val_arr,
                "exclusion_reason": reason_arr,
                "applied_event_ids": ev_ids_arr,
            }
        )

    bm_mask = np.zeros((t_dec, s_len), dtype=bool)
    if bm_s_idx is not None:
        bm_mask[:, bm_s_idx] = True

    for h_i, h in enumerate(h_tuple):
        df_stocks = _eval_mask_for_horizon(h_i, h, active_dec, is_benchmark=False)
        if not df_stocks.empty:
            out_frames.append(df_stocks)
        if bm_s_idx is not None:
            df_bm = _eval_mask_for_horizon(h_i, h, bm_mask, is_benchmark=True)
            if not df_bm.empty:
                out_frames.append(df_bm)

    cols = [
        "date",
        "signal_as_of",
        "symbol",
        "is_benchmark",
        "horizon",
        "entry_date",
        "exit_date",
        "label_available_at",
        "entry_open",
        "exit_open",
        "gross_return",
        "forward_return",
        "is_valid",
        "exclusion_reason",
        "applied_event_ids",
    ]
    labels_df = (
        pd.concat(out_frames, ignore_index=True)
        .sort_values(["date", "is_benchmark", "horizon", "symbol"], kind="mergesort")
        .reset_index(drop=True)
        if out_frames
        else pd.DataFrame(columns=cols)
    )
    return VectorizedLabelOutputs(
        labels_df=labels_df,
        horizons=h_tuple,
        returns_3d=returns_3d,
        valid_3d=valid_3d,
        vectorized_valid_count=vec_valid_cnt,
        vectorized_excluded_count=vec_excl_cnt,
        scalar_fallback_count=fallback_cnt,
    )


def compute_analysis_vectorized(
    panel: PITPanelBundle,
    factor_out: VectorizedFactorOutputs,
    label_out: VectorizedLabelOutputs,
    *,
    min_cross_section_size: int = 5,
    n_groups: int = 2,
    include_full_diagnostics: bool = True,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame, FactorDiagnosticsBundle | None]:
    """Vectorized NumPy daily IC, quantile returns, and diagnostics directly from ``[T, S]``."""
    if n_groups not in SUPPORTED_QUANTILE_COUNTS:
        supported = sorted(SUPPORTED_QUANTILE_COUNTS)
        raise ValueError(f"Unsupported n_groups={n_groups}; supported values: {supported}")

    dec_idx = panel.decision_indices
    dec_dates = panel.decision_dates
    t_dec = len(dec_idx)
    f_names = factor_out.factor_names
    horizons = label_out.horizons
    syms_arr = np.array(panel.symbols, dtype=object)

    active_dec = panel.active_common_mask[dec_idx]  # [T_dec, S]
    n_univ_arr = active_dec.sum(axis=1).astype(np.int64)

    f_vals = factor_out.values_3d  # [F, T_dec, S]
    f_val_mask = factor_out.valid_3d & np.isfinite(f_vals)
    l_vals = label_out.returns_3d  # [H, T_dec, S]
    l_val_mask = label_out.valid_3d & np.isfinite(l_vals)

    # 1. Daily Cross-Sectional Pearson & Spearman IC (zero DataFrame merges!)
    ic_rows: list[dict[str, object]] = []
    for f_i, fn in enumerate(f_names):
        fm = f_val_mask[f_i]  # [T_dec, S]
        fv_mat = f_vals[f_i]
        n_vf_arr = fm.sum(axis=1).astype(np.int64)

        for h_i, h in enumerate(horizons):
            lm = l_val_mask[h_i]
            lv_mat = l_vals[h_i]
            pair_mask = fm & lm
            n_vl_arr = (lm & active_dec).sum(axis=1).astype(np.int64)
            n_pair_arr = pair_mask.sum(axis=1).astype(np.int64)

            p_ic_arr = np.full(t_dec, np.nan, dtype=np.float64)
            s_ic_arr = np.full(t_dec, np.nan, dtype=np.float64)
            status_arr = np.full(t_dec, "INSUFFICIENT_SAMPLE_SIZE", dtype=object)
            status_arr[n_univ_arr == 0] = "NO_UNIVERSE"

            eligible_dates = np.flatnonzero(
                (n_univ_arr > 0) & (n_pair_arr >= min_cross_section_size)
            )
            for d_pos in eligible_dates:
                m = pair_mask[d_pos]
                x = fv_mat[d_pos, m]
                y = lv_mat[d_pos, m]
                if float(np.min(x)) == float(np.max(x)) or float(np.min(y)) == float(np.max(y)):
                    status_arr[d_pos] = "CONSTANT_INPUT"
                    continue
                p_v = pearson_corr(x, y)
                s_v = spearman_corr(x, y)
                p_ic_arr[d_pos] = p_v
                s_ic_arr[d_pos] = s_v
                status_arr[d_pos] = (
                    "VALID" if (np.isfinite(p_v) and np.isfinite(s_v)) else "INVALID_CORR"
                )

            with np.errstate(divide="ignore", invalid="ignore"):
                cov_arr = np.where(n_univ_arr > 0, n_pair_arr / n_univ_arr, np.nan)

            ic_rows.append(
                pd.DataFrame(
                    {
                        "date": dec_dates,
                        "factor_name": fn,
                        "horizon": h,
                        "n_universe": n_univ_arr,
                        "n_valid_factor": n_vf_arr,
                        "n_valid_label": n_vl_arr,
                        "n_valid_pair": n_pair_arr,
                        "coverage": cov_arr,
                        "pearson_ic": p_ic_arr,
                        "spearman_ic": s_ic_arr,
                        "ic_status": status_arr,
                    }
                )
            )

    daily_ic_df = (
        pd.concat(ic_rows, ignore_index=True)
        .sort_values(["factor_name", "horizon", "date"], kind="mergesort")
        .reset_index(drop=True)
        if ic_rows
        else pd.DataFrame(
            columns=[
                "date",
                "factor_name",
                "horizon",
                "n_universe",
                "n_valid_factor",
                "n_valid_label",
                "n_valid_pair",
                "coverage",
                "pearson_ic",
                "spearman_ic",
                "ic_status",
            ]
        )
    )
    summary_df = summarize_ic(daily_ic_df, factor_names=f_names, horizons=horizons)

    # 2. Quantile assignment strictly from decision-date factors (zero future label lookahead!)
    min_q_req = max(int(min_cross_section_size), int(n_groups))
    expected_grp_set = set(range(1, n_groups + 1))

    # Precompute assignments once per (f_i, d_pos) -> shared across ALL horizons!
    q_rows: list[dict[str, object]] = []
    for f_i, fn in enumerate(f_names):
        fm = f_val_mask[f_i]
        fv_mat = f_vals[f_i]
        n_vf_arr = fm.sum(axis=1)
        valid_q_dates = np.flatnonzero(n_vf_arr >= min_q_req)

        # Store locked group indices per valid date
        locked_groups: list[tuple[int, dict[int, np.ndarray], dict[int, str]]] = []
        for d_pos in valid_q_dates:
            s_idx_valid = np.flatnonzero(fm[d_pos])
            vals = fv_mat[d_pos, s_idx_valid]
            if float(np.min(vals)) == float(np.max(vals)):
                continue
            ranks = average_ranks(vals)
            n_cur = vals.size
            grps = np.minimum(n_groups, np.floor((ranks - 1.0) * n_groups / n_cur).astype(int) + 1)
            if set(int(g) for g in grps) != expected_grp_set:
                continue
            grp_to_sidx: dict[int, np.ndarray] = {}
            grp_to_members: dict[int, str] = {}
            for g in range(1, n_groups + 1):
                g_sidx = s_idx_valid[grps == g]
                grp_to_sidx[g] = g_sidx
                grp_to_members[g] = ",".join(sorted(str(syms_arr[i]) for i in g_sidx))
            locked_groups.append((int(d_pos), grp_to_sidx, grp_to_members))

        for h_i, h in enumerate(horizons):
            lm = l_val_mask[h_i]
            lv_mat = l_vals[h_i]
            for d_pos, grp_to_sidx, grp_to_members in locked_groups:
                d_cur = dec_dates[d_pos]
                group_means: dict[int, float] = {}
                batch_entries: list[dict[str, object]] = []
                for g in range(1, n_groups + 1):
                    g_sidx = grp_to_sidx[g]
                    assigned_cnt = int(g_sidx.size)
                    v_mask = lm[d_pos, g_sidx]
                    valid_cnt = int(v_mask.sum())
                    missing_cnt = assigned_cnt - valid_cnt
                    missing_rate = missing_cnt / assigned_cnt if assigned_cnt > 0 else float("nan")
                    if valid_cnt > 0:
                        rets = lv_mat[d_pos, g_sidx[v_mask]]
                        mean_ret = float(np.mean(rets))
                        med_ret = float(np.median(rets))
                    else:
                        mean_ret = float("nan")
                        med_ret = float("nan")
                    group_means[g] = mean_ret
                    batch_entries.append(
                        {
                            "date": d_cur,
                            "factor_name": fn,
                            "horizon": h,
                            "n_groups": n_groups,
                            "quantile_group": g,
                            "group_label": f"Q{g}",
                            "assigned_count": assigned_cnt,
                            "valid_label_count": valid_cnt,
                            "missing_label_count": missing_cnt,
                            "missing_label_rate": missing_rate,
                            "mean_forward_return": mean_ret,
                            "median_forward_return": med_ret,
                            "top_minus_bottom_spread": np.nan,
                            "members": grp_to_members[g],
                        }
                    )
                top_m = group_means[n_groups]
                bot_m = group_means[1]
                spread = (
                    float(top_m - bot_m)
                    if (np.isfinite(top_m) and np.isfinite(bot_m))
                    else float("nan")
                )
                for entry in batch_entries:
                    entry["top_minus_bottom_spread"] = spread
                    q_rows.append(entry)

    q_cols = [
        "date",
        "factor_name",
        "horizon",
        "n_groups",
        "quantile_group",
        "group_label",
        "assigned_count",
        "valid_label_count",
        "missing_label_count",
        "missing_label_rate",
        "mean_forward_return",
        "median_forward_return",
        "top_minus_bottom_spread",
        "members",
    ]
    daily_q_df = (
        pd.DataFrame(q_rows, columns=q_cols)
        .sort_values(["factor_name", "horizon", "date", "quantile_group"], kind="mergesort")
        .reset_index(drop=True)
        if q_rows
        else pd.DataFrame(columns=q_cols)
    )

    # Quantile summary table
    q_sum_rows: list[dict[str, object]] = []
    for fn in f_names:
        for h in horizons:
            sub_fh = daily_q_df[
                (daily_q_df["factor_name"] == fn) & (daily_q_df["horizon"] == int(h))
            ]
            for g in range(1, n_groups + 1):
                sub_g = sub_fh[sub_fh["quantile_group"] == g]
                valid_means = sub_g["mean_forward_return"].dropna()
                valid_meds = sub_g["median_forward_return"].dropna()
                valid_spreads = sub_g["top_minus_bottom_spread"].dropna()
                assigned_total = int(sub_g["assigned_count"].sum()) if not sub_g.empty else 0
                valid_obs = int(sub_g["valid_label_count"].sum()) if not sub_g.empty else 0
                missing_obs = int(sub_g["missing_label_count"].sum()) if not sub_g.empty else 0
                q_sum_rows.append(
                    {
                        "factor_name": fn,
                        "horizon": int(h),
                        "n_groups": n_groups,
                        "quantile_group": g,
                        "group_label": f"Q{g}",
                        "valid_dates": len(valid_means),
                        "assigned_obs_count": assigned_total,
                        "valid_label_obs_count": valid_obs,
                        "missing_label_obs_count": missing_obs,
                        "missing_label_rate": (
                            float(missing_obs / assigned_total) if assigned_total > 0 else np.nan
                        ),
                        "mean_forward_return": (
                            float(valid_means.mean()) if not valid_means.empty else np.nan
                        ),
                        "median_forward_return": (
                            float(valid_meds.mean()) if not valid_meds.empty else np.nan
                        ),
                        "mean_top_minus_bottom_spread": (
                            float(valid_spreads.mean()) if not valid_spreads.empty else np.nan
                        ),
                        "median_top_minus_bottom_spread": (
                            float(valid_spreads.median()) if not valid_spreads.empty else np.nan
                        ),
                        "valid_spread_dates": len(valid_spreads),
                    }
                )
    quantile_summary_df = pd.DataFrame(q_sum_rows)

    diagnostics: FactorDiagnosticsBundle | None = None
    if include_full_diagnostics:
        diagnostics = compute_factor_diagnostics(
            factor_out.result.factors_df,
            label_out.labels_df,
            daily_ic_df,
            daily_q_df,
            factor_out.result.universe_exclusions_df,
            factor_names=f_names,
            horizons=horizons,
            n_groups=n_groups,
            security_master_full=panel.security_master_df,
            daily_prices_full=panel.daily_prices_df,
            calendar_dates=panel.all_trading_days,
        )

    return daily_ic_df, summary_df, daily_q_df, quantile_summary_df, diagnostics
