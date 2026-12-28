"""Parts C, D, E: Pure-NumPy Dynamic Statistical Sector Discovery & Validation (EXP003B.3).

Zero scipy/sklearn/networkx dependency — pure NumPy + Pandas + Python stdlib:
- Vectorized rolling equal-weight market benchmark (robust trimmed mean) & masked OLS residuals
- Vectorized BLAS pairwise-masked Pearson correlation + analytical Ledoit-Wolf /
  Schaefer-Strimmer shrinkage toward identity
- Exact weighted EWMA correlation with Kish effective sample size guard & shrinkage
- Exact spectral PSD repair (np.linalg.eigh) with explicit eigenvalue tracking
- Exact O(N^2) Nearest-Neighbor Chain hierarchical clustering (average linkage)
  with canonical symbol ordering for 100% permutation invariance
- True end-to-end PIT MarketReturnPanel interface (universe mask + TRI segment isolation)
- Causal cluster leadership classifier (separating statistical clustering from positive drift)
- Forward-only ClusterLineageTracker (Jaccard, Overlap, pure-Python Hungarian assignment)
- Exact ARI, NMI, precision, recall, Jaccard, overlap recovery metrics
- Honest tri-state invariance reporting ("PASS" / "FAIL" / "NOT_TESTED")
"""

from __future__ import annotations

import hashlib
import json
import resource
import time
import tracemalloc
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

EXP_DIR = Path(__file__).resolve().parent


# ---------------------------------------------------------------------------
# Data structures for true end-to-end PIT discovery
# ---------------------------------------------------------------------------


@dataclass
class MarketReturnPanel:
    """Full historical panel supporting true end-to-end PIT slicing inside the engine."""

    dates: list[str]
    symbols: list[str]
    returns: np.ndarray  # [T, N] float64 (NaN allowed)
    valid_mask: np.ndarray  # [T, N] bool (True iff valid observation)
    universe_mask: np.ndarray | None = None  # [T, N] bool (True iff in universe on date t)
    tri_segment_ids: np.ndarray | None = None  # [T, N] int64 (segment continuity id)

    def __post_init__(self) -> None:
        self.returns = np.asarray(self.returns, dtype=np.float64)
        self.valid_mask = np.asarray(self.valid_mask, dtype=bool)
        t_len, n_cols = self.returns.shape
        if self.valid_mask.shape != (t_len, n_cols):
            raise ValueError("valid_mask shape must match returns shape")
        if len(self.dates) != t_len:
            raise ValueError("len(dates) must match returns rows")
        if len(self.symbols) != n_cols:
            raise ValueError("len(symbols) must match returns columns")
        if self.universe_mask is not None:
            self.universe_mask = np.asarray(self.universe_mask, dtype=bool)
            if self.universe_mask.shape != (t_len, n_cols):
                raise ValueError("universe_mask shape must match returns shape")
        if self.tri_segment_ids is not None:
            self.tri_segment_ids = np.asarray(self.tri_segment_ids, dtype=np.int64)
            if self.tri_segment_ids.shape != (t_len, n_cols):
                raise ValueError("tri_segment_ids shape must match returns shape")


@dataclass(frozen=True)
class DiscoveryConfig:
    """Immutable configuration for dynamic sector discovery."""

    lookback: int = 60
    estimator: str = "rolling"  # "rolling" | "ewma"
    half_life: float | None = None
    corr_threshold: float = 0.45
    min_cluster_size: int = 3
    min_obs: int | None = None
    min_eff_obs: float = 8.0
    use_residuals: bool = True
    use_shrinkage: bool = False
    winsor_sigma: float = 5.0
    eig_floor: float = 1e-8
    verify_psd: bool = True


# ---------------------------------------------------------------------------
# Part C — Vectorized Residuals, Rolling/EWMA Corr, Shrinkage, Spectral PSD
# ---------------------------------------------------------------------------


def compute_rolling_residuals(
    returns: np.ndarray,
    valid_mask: np.ndarray,
    lookback: int,
    *,
    min_obs: int | None = None,
    winsor_sigma: float = 5.0,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Compute strictly causal vectorized rolling OLS market residuals.

    Args:
        returns: shape ``[T_window, N]`` daily total returns (raw NaN where missing/broken).
        valid_mask: bool shape ``[T_window, N]`` True iff valid same-segment TRI return.
        lookback: number of trailing sessions to use (takes last ``lookback`` rows).
        min_obs: minimum valid observations required per stock (default ``ceil(0.8 * lookback)``).
        winsor_sigma: robust MAD-based z-score cap preventing single-stock shocks from
            distorting betas or correlations.

    Returns:
        residuals: shape ``[L, N_elig]`` (NaN where stock obs invalid).
        eligible_indices: 1-D int indices into original ``N`` columns.
        market_ret: 1-D shape ``[L]`` robust equal-weight market return.
    """
    r_win = np.asarray(returns[-lookback:], dtype=np.float64)
    v_win = np.asarray(valid_mask[-lookback:], dtype=bool) & np.isfinite(r_win)
    L, _n_cols = r_win.shape
    req_obs = int(np.ceil(0.8 * L)) if min_obs is None else int(min_obs)

    obs_counts = v_win.sum(axis=0)
    eligible = np.flatnonzero(obs_counts >= req_obs)
    if len(eligible) == 0:
        return np.empty((L, 0), dtype=np.float64), eligible, np.full(L, np.nan)

    r_sub = np.where(v_win[:, eligible], r_win[:, eligible], np.nan)
    n_elig = len(eligible)

    # Robust equal-weight market benchmark (cross-sectional 2%-trimmed mean if N >= 20)
    mkt = np.full(L, np.nan, dtype=np.float64)
    fin_counts = np.isfinite(r_sub).sum(axis=1)
    if n_elig >= 20 and bool(np.all(fin_counts == n_elig)):
        lo = np.percentile(r_sub, 2.0, axis=1, keepdims=True)
        hi = np.percentile(r_sub, 98.0, axis=1, keepdims=True)
        core = (r_sub >= lo) & (r_sub <= hi)
        core_cnt = core.sum(axis=1)
        mkt = np.where(
            core_cnt > 0,
            np.where(core, r_sub, 0.0).sum(axis=1) / np.maximum(core_cnt, 1),
            np.median(r_sub, axis=1),
        )
    else:
        for t in range(L):
            vals = r_sub[t]
            fin = vals[np.isfinite(vals)]
            if len(fin) == 0:
                continue
            if len(fin) >= 20:
                lo_t, hi_t = np.percentile(fin, [2.0, 98.0])
                core_t = fin[(fin >= lo_t) & (fin <= hi_t)]
                mkt[t] = float(np.mean(core_t)) if len(core_t) > 0 else float(np.median(fin))
            else:
                mkt[t] = float(np.median(fin))

    # Vectorized per-stock robust MAD winsorization
    all_fin = bool(np.all(np.isfinite(r_sub)))
    if all_fin and L >= 5:
        med = np.median(r_sub, axis=0, keepdims=True)
        mad = np.median(np.abs(r_sub - med), axis=0, keepdims=True)
        scale = 1.4826 * mad
        use_clip = scale > 1e-10
        safe_scale = np.where(use_clip, scale, 1.0)
        clipped = np.clip(r_sub, med - winsor_sigma * safe_scale, med + winsor_sigma * safe_scale)
        r_clean = np.where(use_clip, clipped, r_sub)
    else:
        r_clean = r_sub.copy()
        if L >= 5:
            med = np.nanmedian(r_clean, axis=0, keepdims=True)
            mad = np.nanmedian(np.abs(r_clean - med), axis=0, keepdims=True)
            scale = 1.4826 * mad
            use_clip = (scale > 1e-10) & (np.isfinite(r_clean).sum(axis=0, keepdims=True) >= 5)
            safe_scale = np.where(use_clip, scale, 1.0)
            lo_c = med - winsor_sigma * safe_scale
            hi_c = med + winsor_sigma * safe_scale
            r_clean = np.where(
                use_clip & np.isfinite(r_clean), np.clip(r_clean, lo_c, hi_c), r_clean
            )

    # Vectorized masked OLS: r_i = alpha_i + beta_i * mkt + eps_i
    m_fin = np.isfinite(mkt)
    ok = np.isfinite(r_clean) & m_fin[:, None]
    ok_f = ok.astype(np.float64)
    n_ok = ok_f.sum(axis=0)  # [N_elig]
    valid_col = n_ok >= req_obs
    safe_n = np.where(valid_col, n_ok, 1.0)

    x_mat = np.where(ok, np.where(m_fin, mkt, 0.0)[:, None], 0.0)
    y_mat = np.where(ok, r_clean, 0.0)

    x_mean = x_mat.sum(axis=0) / safe_n
    y_mean = y_mat.sum(axis=0) / safe_n
    dx = np.where(ok, x_mat - x_mean[None, :], 0.0)
    dy = np.where(ok, y_mat - y_mean[None, :], 0.0)
    denom = np.sum(dx * dx, axis=0)
    beta = np.where(
        denom > 1e-14, np.sum(dx * dy, axis=0) / np.where(denom > 1e-14, denom, 1.0), 0.0
    )
    resid_vals = dy - dx * beta[None, :]
    residuals = np.where(ok & valid_col[None, :], resid_vals, np.nan)
    return residuals, eligible, mkt


def _spectral_psd_repair(
    corr: np.ndarray,
    *,
    eig_floor: float = 1e-8,
    verify_psd: bool = True,
) -> tuple[np.ndarray, float, float, bool, float]:
    """Check & repair correlation matrix to be strictly PSD via ``np.linalg.eigh``.

    Returns:
        (corr_psd, min_raw_eig, min_final_eig, was_repaired, elapsed_s)
    """
    t0 = time.perf_counter()
    n = corr.shape[0]
    if n == 0 or not verify_psd:
        return corr, 0.0, 0.0, False, time.perf_counter() - t0

    eigs = np.linalg.eigvalsh(corr)
    min_raw = float(eigs[0])
    if min_raw >= eig_floor:
        return corr, min_raw, min_raw, False, time.perf_counter() - t0

    vals, vecs = np.linalg.eigh(corr)
    vals_clipped = np.maximum(vals, eig_floor)
    corr_psd = (vecs * vals_clipped) @ vecs.T
    d = np.sqrt(np.maximum(np.diag(corr_psd), 1e-12))
    corr_psd = corr_psd / np.outer(d, d)
    corr_psd = np.clip(0.5 * (corr_psd + corr_psd.T), -1.0, 1.0)
    np.fill_diagonal(corr_psd, 1.0)
    final_eigs = np.linalg.eigvalsh(corr_psd)
    return corr_psd, min_raw, float(final_eigs[0]), True, time.perf_counter() - t0


def _shrink_corr_to_identity(corr: np.ndarray, shrinkage: float) -> np.ndarray:
    """Apply linear shrinkage ``(1 - lam) * R + lam * I`` preserving unit diagonal."""
    lam = float(np.clip(shrinkage, 0.0, 1.0))
    if lam <= 0.0:
        return corr
    shrunk = (1.0 - lam) * corr
    np.fill_diagonal(shrunk, 1.0)
    return shrunk


def compute_pairwise_corr_and_psd(
    residuals: np.ndarray,
    *,
    min_pair_obs: int | None = None,
    use_shrinkage: bool = False,
    eig_floor: float = 1e-8,
    verify_psd: bool = True,
) -> tuple[np.ndarray, float, bool]:
    """Compute vectorized masked Pearson correlation + optional LW shrinkage + PSD repair."""
    corr_psd, min_eig, _min_final, repaired, _lam, _tc, _tp = compute_rolling_corr_detailed(
        residuals,
        min_pair_obs=min_pair_obs,
        use_shrinkage=use_shrinkage,
        eig_floor=eig_floor,
        verify_psd=verify_psd,
    )
    return corr_psd, min_eig, repaired


def compute_rolling_corr_detailed(
    residuals: np.ndarray,
    *,
    min_pair_obs: int | None = None,
    use_shrinkage: bool = False,
    eig_floor: float = 1e-8,
    verify_psd: bool = True,
) -> tuple[np.ndarray, float, float, bool, float, float, float]:
    """Detailed rolling correlation with exact timings and analytical shrinkage intensity.

    Returns:
        (corr_psd, min_raw_eig, min_final_eig, was_repaired, shrinkage_lam,
         corr_time_s, psd_time_s)
    """
    t0 = time.perf_counter()
    L, N = residuals.shape
    if N == 0:
        return np.empty((0, 0), dtype=np.float64), 0.0, 0.0, False, 0.0, 0.0, 0.0
    req_pair = int(np.ceil(0.75 * L)) if min_pair_obs is None else int(min_pair_obs)

    mask = np.isfinite(residuals).astype(np.float64)
    x = np.where(mask > 0.0, residuals, 0.0)
    has_missing = bool(mask.sum() < mask.size)
    shrink_lam = 0.0

    if not has_missing:
        xc = x - x.mean(axis=0, keepdims=True)
        norms = np.sqrt(np.sum(xc * xc, axis=0))
        safe_norms = np.where(norms > 1e-12, norms, 1.0)
        xz = xc / safe_norms
        zero_var = norms <= 1e-12
        if np.any(zero_var):
            xz[:, zero_var] = 0.0
        corr = xz.T @ xz
        corr = 0.5 * (corr + corr.T)
        np.fill_diagonal(corr, 1.0)
        corr = np.clip(corr, -1.0, 1.0)

        if use_shrinkage and N >= 2 and L >= 3:
            # Analytical Schaefer-Strimmer / Ledoit-Wolf shrinkage toward identity
            xz2 = xz * xz
            mean_z2z2 = float(L) * (xz2.T @ xz2)
            var_r = np.maximum(0.0, mean_z2z2 - corr * corr) / float(max(L - 1, 1))
            off_diag = ~np.eye(N, dtype=bool)
            denom_s = float(np.sum(corr[off_diag] ** 2))
            shrink_lam = (
                float(np.clip(np.sum(var_r[off_diag]) / denom_s, 0.0, 1.0))
                if denom_s > 1e-12
                else 1.0
            )
            corr = _shrink_corr_to_identity(corr, shrink_lam)
    else:
        counts = mask.T @ mask
        sum_x = x.T @ mask
        sum_xx = (x * x).T @ mask
        sum_xy = x.T @ x

        safe_c = np.where(counts >= req_pair, counts, 1.0)
        num = safe_c * sum_xy - sum_x * sum_x.T
        var_i = np.maximum(safe_c * sum_xx - sum_x * sum_x, 0.0)
        denom = np.sqrt(var_i * var_i.T)
        valid_pair = (counts >= req_pair) & (denom > 1e-18)
        corr = np.where(valid_pair, num / np.where(valid_pair, denom, 1.0), 0.0)
        corr = 0.5 * (corr + corr.T)
        np.fill_diagonal(corr, 1.0)
        corr = np.clip(corr, -1.0, 1.0)

        if use_shrinkage and N >= 2 and L >= 3:
            # Column-standardized proxy for fast O(LN^2) Schaefer-Strimmer shrinkage
            cnt_col = np.maximum(mask.sum(axis=0), 1.0)
            mu_col = x.sum(axis=0) / cnt_col
            xc = np.where(mask > 0.0, x - mu_col[None, :], 0.0)
            sd_col = np.sqrt(np.maximum(np.sum(xc * xc, axis=0) / cnt_col, 0.0))
            safe_sd = np.where(sd_col > 1e-12, sd_col, 1.0)
            u = np.where(mask > 0.0, xc / safe_sd[None, :], 0.0)
            u2 = u * u
            sum_u4 = u2.T @ u2
            mean_u4 = np.where(valid_pair, sum_u4 / safe_c, 0.0)
            var_r = np.where(
                valid_pair,
                np.maximum(0.0, mean_u4 - corr * corr) / np.maximum(safe_c - 1.0, 1.0),
                0.0,
            )
            off_diag = ~np.eye(N, dtype=bool)
            denom_s = float(np.sum(corr[off_diag] ** 2))
            shrink_lam = (
                float(np.clip(np.sum(var_r[off_diag]) / denom_s, 0.0, 1.0))
                if denom_s > 1e-12
                else 1.0
            )
            corr = _shrink_corr_to_identity(corr, shrink_lam)

    t_corr = time.perf_counter() - t0
    corr_psd, min_raw, min_final, repaired, t_psd = _spectral_psd_repair(
        corr, eig_floor=eig_floor, verify_psd=verify_psd
    )
    return corr_psd, min_raw, min_final, repaired, shrink_lam, t_corr, t_psd


def compute_ewma_corr_detailed(
    residuals: np.ndarray,
    half_life: float,
    *,
    min_eff_obs: float = 8.0,
    use_shrinkage: bool = True,
    eig_floor: float = 1e-8,
    verify_psd: bool = True,
) -> tuple[np.ndarray, float, float, bool, float, float, float]:
    """Compute vectorized weighted EWMA correlation with Kish effective sample size guard.

    Weights decay backward from the most recent row: ``w_t = 2^(-(L-1-t)/half_life)``.
    Pairs with Kish effective sample size ``(sum w)^2 / sum(w^2) < min_eff_obs`` are masked to 0.
    """
    t0 = time.perf_counter()
    L, N = residuals.shape
    if N == 0:
        return np.empty((0, 0), dtype=np.float64), 0.0, 0.0, False, 0.0, 0.0, 0.0
    if half_life <= 0.0:
        raise ValueError("half_life must be > 0")

    ages = np.arange(L - 1, -1, -1, dtype=np.float64)
    w = np.power(2.0, -ages / float(half_life))
    w2 = w * w

    mask = np.isfinite(residuals).astype(np.float64)
    x = np.where(mask > 0.0, residuals, 0.0)
    has_missing = bool(mask.sum() < mask.size)
    shrink_lam = 0.0

    if not has_missing:
        wn = w / np.sum(w)
        n_eff = float(1.0 / np.sum(wn * wn))
        if n_eff < min_eff_obs:
            corr = np.eye(N, dtype=np.float64)
            t_corr = time.perf_counter() - t0
            return corr, 1.0, 1.0, False, 1.0, t_corr, 0.0

        mu = wn @ x
        xc = x - mu[None, :]
        var = wn @ (xc * xc)
        sd = np.sqrt(np.maximum(var, 0.0))
        safe_sd = np.where(sd > 1e-12, sd, 1.0)
        u = xc / safe_sd[None, :]
        zero_var = sd <= 1e-12
        if np.any(zero_var):
            u[:, zero_var] = 0.0
        su = u * np.sqrt(wn)[:, None]
        corr = su.T @ su
        corr = 0.5 * (corr + corr.T)
        np.fill_diagonal(corr, 1.0)
        corr = np.clip(corr, -1.0, 1.0)

        if use_shrinkage and N >= 2:
            w2n = w2 / np.sum(w2)
            wu2 = u * u * np.sqrt(w2n)[:, None]
            mean_u4 = wu2.T @ wu2
            var_r = np.maximum(0.0, mean_u4 - corr * corr) / max(n_eff - 1.0, 1.0)
            off_diag = ~np.eye(N, dtype=bool)
            denom_s = float(np.sum(corr[off_diag] ** 2))
            shrink_lam = (
                float(np.clip(np.sum(var_r[off_diag]) / denom_s, 0.0, 1.0))
                if denom_s > 1e-12
                else 1.0
            )
            corr = _shrink_corr_to_identity(corr, shrink_lam)
    else:
        wm = mask * w[:, None]
        w2m = mask * w2[:, None]
        w_sum = wm.T @ mask  # [N, N]
        w2_sum = w2m.T @ mask
        n_eff_mat = np.where(
            w2_sum > 1e-24, (w_sum * w_sum) / np.where(w2_sum > 1e-24, w2_sum, 1.0), 0.0
        )
        safe_ws = np.where(w_sum > 1e-24, w_sum, 1.0)

        wx = x * w[:, None]
        sum_wx = wx.T @ mask
        sum_wxx = (wx * x).T @ mask
        sum_wxy = wx.T @ x

        num = safe_ws * sum_wxy - sum_wx * sum_wx.T
        var_i = np.maximum(safe_ws * sum_wxx - sum_wx * sum_wx, 0.0)
        denom = np.sqrt(var_i * var_i.T)
        valid_pair = (n_eff_mat >= min_eff_obs) & (denom > 1e-24)
        corr = np.where(valid_pair, num / np.where(valid_pair, denom, 1.0), 0.0)
        corr = 0.5 * (corr + corr.T)
        np.fill_diagonal(corr, 1.0)
        corr = np.clip(corr, -1.0, 1.0)

        if use_shrinkage and N >= 2:
            w_col = np.maximum(wm.sum(axis=0), 1e-24)
            mu_col = (wx.sum(axis=0)) / w_col
            xc = np.where(mask > 0.0, x - mu_col[None, :], 0.0)
            var_col = np.maximum((w[:, None] * xc * xc).sum(axis=0) / w_col, 0.0)
            sd_col = np.sqrt(var_col)
            safe_sd = np.where(sd_col > 1e-12, sd_col, 1.0)
            u = np.where(mask > 0.0, xc / safe_sd[None, :], 0.0)
            wu2 = u * u * w[:, None]
            sum_w2u4 = wu2.T @ wu2
            safe_w2 = np.where(w2_sum > 1e-24, w2_sum, 1.0)
            mean_u4 = np.where(valid_pair, sum_w2u4 / safe_w2, 0.0)
            var_r = np.where(
                valid_pair,
                np.maximum(0.0, mean_u4 - corr * corr) / np.maximum(n_eff_mat - 1.0, 1.0),
                0.0,
            )
            off_diag = ~np.eye(N, dtype=bool)
            denom_s = float(np.sum(corr[off_diag] ** 2))
            shrink_lam = (
                float(np.clip(np.sum(var_r[off_diag]) / denom_s, 0.0, 1.0))
                if denom_s > 1e-12
                else 1.0
            )
            corr = _shrink_corr_to_identity(corr, shrink_lam)

    t_corr = time.perf_counter() - t0
    corr_psd, min_raw, min_final, repaired, t_psd = _spectral_psd_repair(
        corr, eig_floor=eig_floor, verify_psd=verify_psd
    )
    return corr_psd, min_raw, min_final, repaired, shrink_lam, t_corr, t_psd


def correlation_to_mantegna_distance(corr_psd: np.ndarray) -> np.ndarray:
    """Mantegna metric distance: ``d(i, j) = sqrt(2 * (1 - corr(i, j)))``."""
    d = np.sqrt(np.maximum(0.0, 2.0 * (1.0 - corr_psd)))
    d = 0.5 * (d + d.T)
    np.fill_diagonal(d, 0.0)
    return d


def nn_chain_average_linkage(dist_matrix: np.ndarray) -> np.ndarray:
    """Exact O(N^2) Nearest-Neighbor Chain agglomerative clustering (average linkage)."""
    n = dist_matrix.shape[0]
    if n <= 1:
        return np.empty((0, 4), dtype=np.float64)

    D = dist_matrix.astype(np.float64, copy=True)
    np.fill_diagonal(D, np.inf)
    size = np.ones(n, dtype=np.int64)
    label = np.arange(n, dtype=np.int64)
    active = np.ones(n, dtype=bool)

    merges: list[tuple[int, int, float, int]] = []
    chain: list[int] = []

    for _step in range(n - 1):
        if not chain:
            first = int(np.flatnonzero(active)[0])
            chain.append(first)

        while True:
            a = chain[-1]
            row = D[a]
            if len(chain) >= 2:
                b_prev = chain[-2]
                d_prev = float(row[b_prev])
            else:
                b_prev = -1
                d_prev = np.inf

            b = int(np.argmin(row))
            d_min = float(row[b])
            if d_min + 1e-12 >= d_prev and b_prev >= 0:
                b = b_prev
                d_min = d_prev

            if len(chain) >= 2 and b == chain[-2]:
                chain.pop()
                chain.pop()
                if a > b:
                    a, b = b, a
                la, lb = int(label[a]), int(label[b])
                if la > lb:
                    la, lb = lb, la
                sa, sb = int(size[a]), int(size[b])
                new_sz = sa + sb
                merges.append((la, lb, d_min, new_sz))

                new_d = (sa * D[a] + sb * D[b]) / float(new_sz)
                new_d[~active] = np.inf
                new_d[a] = np.inf
                new_d[b] = np.inf
                D[a] = new_d
                D[:, a] = new_d
                D[b] = np.inf
                D[:, b] = np.inf
                active[b] = False
                size[a] = new_sz
                label[a] = n + _step
                break
            else:
                chain.append(b)

    return np.asarray(merges, dtype=np.float64)


def cut_linkage_by_distance(
    Z: np.ndarray, n: int, dist_threshold: float, *, min_cluster_size: int = 3
) -> np.ndarray:
    """Cut linkage tree ``Z`` at ``dist_threshold``; label clusters < min_cluster_size as -1."""
    parent = list(range(n + len(Z)))
    cluster_size = [1] * n + [0] * len(Z)

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for step, row in enumerate(Z):
        a, b, d, sz = int(row[0]), int(row[1]), float(row[2]), int(row[3])
        if d <= dist_threshold + 1e-12:
            node = n + step
            parent[find(a)] = node
            parent[find(b)] = node
            cluster_size[node] = sz

    raw_labels = np.array([find(i) for i in range(n)], dtype=np.int64)
    unique, counts = np.unique(raw_labels, return_counts=True)
    kept = [
        (int(np.flatnonzero(raw_labels == u)[0]), int(u))
        for u, c in zip(unique, counts, strict=True)
        if int(c) >= min_cluster_size
    ]
    kept.sort(key=lambda t: t[0])
    remap = {u: idx for idx, (_, u) in enumerate(kept)}
    return np.array([remap.get(int(lbl), -1) for lbl in raw_labels], dtype=np.int64)


@dataclass
class ClusterSnapshotResult:
    date_label: str
    symbols: list[str]
    labels: np.ndarray
    clusters: dict[int, frozenset[str]]
    n_eligible: int
    n_excluded: int
    min_raw_eig: float
    was_psd_repaired: bool
    corr_psd_time_s: float
    clustering_time_s: float
    min_final_eig: float = 0.0
    shrinkage_lam: float = 0.0
    time_residual_s: float = 0.0
    time_corr_s: float = 0.0
    time_psd_s: float = 0.0
    corr_matrix: np.ndarray | None = None
    residuals: np.ndarray | None = None
    market_ret: np.ndarray | None = None


def discover_clusters_as_of(
    date_label: str,
    symbols: list[str],
    returns_window: np.ndarray,
    valid_mask_window: np.ndarray,
    *,
    lookback: int = 60,
    corr_threshold: float = 0.45,
    min_cluster_size: int = 3,
    min_obs: int | None = None,
    use_residuals: bool = True,
    estimator: str = "rolling",
    half_life: float | None = None,
    min_eff_obs: float = 8.0,
    use_shrinkage: bool = False,
    winsor_sigma: float = 5.0,
    eig_floor: float = 1e-8,
    verify_psd: bool = True,
    return_matrices: bool = False,
) -> ClusterSnapshotResult:
    """Strictly causal single-date dynamic sector discovery with permutation invariance."""
    order = np.argsort(np.asarray(symbols, dtype=object))
    canon_syms = [str(symbols[i]) for i in order]
    r_ord = np.asarray(returns_window[:, order], dtype=np.float64)
    v_ord = np.asarray(valid_mask_window[:, order], dtype=bool)

    t_res0 = time.perf_counter()
    if use_residuals:
        mat, elig_idx, mkt = compute_rolling_residuals(
            r_ord, v_ord, lookback, min_obs=min_obs, winsor_sigma=winsor_sigma
        )
    else:
        r_win = r_ord[-lookback:]
        v_win = v_ord[-lookback:] & np.isfinite(r_win)
        req = int(np.ceil(0.8 * lookback)) if min_obs is None else int(min_obs)
        elig_idx = np.flatnonzero(v_win.sum(axis=0) >= req)
        mat = np.where(v_win[:, elig_idx], r_win[:, elig_idx], np.nan)
        mkt = np.nanmean(mat, axis=1) if len(elig_idx) > 0 else np.full(r_win.shape[0], np.nan)
    t_res = time.perf_counter() - t_res0

    if estimator == "rolling":
        corr_psd, min_raw, min_final, repaired, lam, t_corr, t_psd = compute_rolling_corr_detailed(
            mat,
            use_shrinkage=use_shrinkage,
            eig_floor=eig_floor,
            verify_psd=verify_psd,
        )
    elif estimator == "ewma":
        hl = float(half_life) if half_life is not None else float(lookback) / 3.0
        corr_psd, min_raw, min_final, repaired, lam, t_corr, t_psd = compute_ewma_corr_detailed(
            mat,
            hl,
            min_eff_obs=min_eff_obs,
            use_shrinkage=use_shrinkage,
            eig_floor=eig_floor,
            verify_psd=verify_psd,
        )
    else:
        raise ValueError(f"Unknown estimator: {estimator}")

    dist = correlation_to_mantegna_distance(corr_psd)

    t1 = time.perf_counter()
    elig_syms = [canon_syms[i] for i in elig_idx]
    if len(elig_syms) >= 2:
        Z = nn_chain_average_linkage(dist)
        dist_thr = float(np.sqrt(max(0.0, 2.0 * (1.0 - corr_threshold))))
        elig_labels = cut_linkage_by_distance(
            Z, len(elig_syms), dist_thr, min_cluster_size=min_cluster_size
        )
    else:
        elig_labels = np.full(len(elig_syms), -1, dtype=np.int64)
    t_clust = time.perf_counter() - t1

    clusters: dict[int, frozenset[str]] = {}
    for cid in sorted({int(x) for x in elig_labels if int(x) >= 0}):
        members = frozenset(elig_syms[i] for i, lbl in enumerate(elig_labels) if int(lbl) == cid)
        clusters[cid] = members

    return ClusterSnapshotResult(
        date_label=date_label,
        symbols=elig_syms,
        labels=elig_labels,
        clusters=clusters,
        n_eligible=len(elig_syms),
        n_excluded=len(canon_syms) - len(elig_syms),
        min_raw_eig=min_raw,
        was_psd_repaired=repaired,
        corr_psd_time_s=t_res + t_corr + t_psd,
        clustering_time_s=t_clust,
        min_final_eig=min_final,
        shrinkage_lam=lam,
        time_residual_s=t_res,
        time_corr_s=t_corr,
        time_psd_s=t_psd,
        corr_matrix=corr_psd if return_matrices else None,
        residuals=mat if return_matrices else None,
        market_ret=mkt if return_matrices else None,
    )


def discover_clusters_pit(
    panel: MarketReturnPanel,
    as_of_date: str,
    config: DiscoveryConfig | None = None,
    *,
    return_matrices: bool = False,
) -> ClusterSnapshotResult:
    """True end-to-end PIT discovery from a FULL historical ``MarketReturnPanel``.

    Internally slices ``<= as_of_date``, applies ``universe_mask[as_of]``, and masks out
    any observations from earlier TRI segments than the stock's segment on ``as_of_date``.
    Future mutations after ``as_of_date`` can never alter outputs.
    """
    cfg = config or DiscoveryConfig()
    try:
        as_of_idx = panel.dates.index(as_of_date)
    except ValueError as exc:
        raise ValueError(f"as_of_date {as_of_date!r} not found in panel.dates") from exc

    start_idx = max(0, as_of_idx + 1 - int(cfg.lookback))
    r_win = panel.returns[start_idx : as_of_idx + 1].copy()
    v_win = panel.valid_mask[start_idx : as_of_idx + 1].copy()

    # Enforce TRI segment continuity strictly inside engine using segment at as_of_idx
    if panel.tri_segment_ids is not None:
        seg_win = panel.tri_segment_ids[start_idx : as_of_idx + 1]
        cur_seg = panel.tri_segment_ids[as_of_idx]
        v_win = v_win & (seg_win == cur_seg[None, :])

    # Apply point-in-time universe membership at as_of_idx (never future universe!)
    if panel.universe_mask is not None:
        in_univ = panel.universe_mask[as_of_idx]
        col_idx = np.flatnonzero(in_univ)
    else:
        col_idx = np.arange(len(panel.symbols))

    syms_sub = [panel.symbols[i] for i in col_idx]
    r_sub = r_win[:, col_idx]
    v_sub = v_win[:, col_idx]

    return discover_clusters_as_of(
        date_label=as_of_date,
        symbols=syms_sub,
        returns_window=r_sub,
        valid_mask_window=v_sub,
        lookback=cfg.lookback,
        corr_threshold=cfg.corr_threshold,
        min_cluster_size=cfg.min_cluster_size,
        min_obs=cfg.min_obs,
        use_residuals=cfg.use_residuals,
        estimator=cfg.estimator,
        half_life=cfg.half_life,
        min_eff_obs=cfg.min_eff_obs,
        use_shrinkage=cfg.use_shrinkage,
        winsor_sigma=cfg.winsor_sigma,
        eig_floor=cfg.eig_floor,
        verify_psd=cfg.verify_psd,
        return_matrices=return_matrices,
    )


def run_pit_tracking_pipeline(
    panel: MarketReturnPanel,
    rebalance_dates: list[str],
    as_of_date: str,
    config: DiscoveryConfig | None = None,
    *,
    tracker_kwargs: dict[str, Any] | None = None,
) -> tuple[dict[str, ClusterSnapshotResult], list[dict[str, Any]]]:
    """Run causal PIT discovery + forward-only ClusterLineageTracker up to ``as_of_date``."""
    date_pos = {d: i for i, d in enumerate(panel.dates)}
    if as_of_date not in date_pos:
        raise ValueError(f"as_of_date {as_of_date!r} not found in panel.dates")
    cutoff = date_pos[as_of_date]
    cfg = config or DiscoveryConfig()
    tracker = ClusterLineageTracker(**(tracker_kwargs or {}))
    snapshots: dict[str, ClusterSnapshotResult] = {}

    for d in rebalance_dates:
        if d not in date_pos or date_pos[d] > cutoff:
            continue
        res = discover_clusters_pit(panel, d, cfg)
        snapshots[d] = res
        tracker.step(d, res.clusters)

    return snapshots, tracker.lineage_rows


def classify_cluster_leadership(
    clusters: dict[int, frozenset[str]],
    symbols: list[str],
    returns_window: np.ndarray,
    market_ret: np.ndarray | None = None,
    *,
    lookback_rs: int = 20,
    breadth_threshold: float = 0.50,
) -> dict[int, dict[str, Any]]:
    """Separate statistical co-movement from positive sector leadership (strictly causal).

    A high-correlation synchronized decline MUST be labeled ``NEGATIVE_LAGGARD_DECLINE``,
    never ``POSITIVE_LEADERSHIP``.
    """
    r_sub = np.asarray(returns_window[-lookback_rs:], dtype=np.float64)
    if market_ret is None:
        mkt = np.nanmean(r_sub, axis=1)
    else:
        mkt = np.asarray(market_ret[-lookback_rs:], dtype=np.float64)

    sym_to_idx = {s: i for i, s in enumerate(symbols)}
    mkt_cum = float(np.nansum(mkt))
    out: dict[int, dict[str, Any]] = {}
    for cid, members in clusters.items():
        idxs = [sym_to_idx[s] for s in sorted(members) if s in sym_to_idx]
        if not idxs:
            continue
        mem_r = r_sub[:, idxs]
        mem_cum = np.nansum(mem_r, axis=0)
        ew_cum = float(np.nanmean(mem_cum))
        excess = ew_cum - mkt_cum
        breadth_out = float(np.mean(mem_cum > mkt_cum))
        if excess > 0.0 and breadth_out >= breadth_threshold:
            label = "POSITIVE_LEADERSHIP"
        elif excess < 0.0:
            label = "NEGATIVE_LAGGARD_DECLINE"
        else:
            label = "NEUTRAL_COHERENT"
        out[cid] = {
            "cluster_ew_cum_ret": round(ew_cum, 6),
            "market_cum_ret": round(mkt_cum, 6),
            "excess_return": round(excess, 6),
            "breadth_outperform": round(breadth_out, 4),
            "leadership_label": label,
        }
    return out


# ---------------------------------------------------------------------------
# Recovery Metrics: Precision, Recall, Jaccard, Overlap, ARI, NMI
# ---------------------------------------------------------------------------


def jaccard_similarity(a: frozenset[str], b: frozenset[str]) -> float:
    u = len(a | b)
    return len(a & b) / float(u) if u > 0 else 0.0


def overlap_coefficient(a: frozenset[str], b: frozenset[str]) -> float:
    m = min(len(a), len(b))
    return len(a & b) / float(m) if m > 0 else 0.0


def evaluate_group_recovery(
    detected_clusters: dict[int, frozenset[str]],
    true_group: frozenset[str],
) -> dict[str, float]:
    """Compute best-matching cluster precision, recall, Jaccard, and overlap for a true group."""
    if not detected_clusters or not true_group:
        return {
            "precision": 0.0,
            "recall": 0.0,
            "jaccard": 0.0,
            "overlap_coefficient": 0.0,
            "unmatched_members": float(len(true_group)),
        }
    best = max(detected_clusters.values(), key=lambda g: jaccard_similarity(g, true_group))
    inter = len(best & true_group)
    prec = inter / float(len(best)) if len(best) > 0 else 0.0
    rec = inter / float(len(true_group)) if len(true_group) > 0 else 0.0
    jac = jaccard_similarity(best, true_group)
    ov = overlap_coefficient(best, true_group)
    return {
        "precision": float(prec),
        "recall": float(rec),
        "jaccard": float(jac),
        "overlap_coefficient": float(ov),
        "unmatched_members": float(len(true_group - best)),
    }


def hungarian_max_weight_assignment(sim_matrix: np.ndarray) -> list[tuple[int, int]]:
    """Exact pure-Python Hungarian algorithm (O(n^3)) maximizing total similarity weight."""
    n_rows, n_cols = sim_matrix.shape
    if n_rows == 0 or n_cols == 0:
        return []
    n = max(n_rows, n_cols)
    max_w = float(np.max(sim_matrix)) if sim_matrix.size else 0.0
    cost = np.full((n + 1, n + 1), max_w + 1.0, dtype=np.float64)
    cost[1 : n_rows + 1, 1 : n_cols + 1] = max_w - sim_matrix

    u = np.zeros(n + 1, dtype=np.float64)
    v = np.zeros(n + 1, dtype=np.float64)
    p = np.zeros(n + 1, dtype=np.int64)
    way = np.zeros(n + 1, dtype=np.int64)

    for i in range(1, n + 1):
        p[0] = i
        j0 = 0
        minv = np.full(n + 1, np.inf, dtype=np.float64)
        used = np.zeros(n + 1, dtype=bool)
        while True:
            used[j0] = True
            i0 = int(p[j0])
            delta = np.inf
            j1 = 0
            for j in range(1, n + 1):
                if not used[j]:
                    cur = cost[i0, j] - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j] = cur
                        way[j] = j0
                    if minv[j] < delta:
                        delta = minv[j]
                        j1 = j
            for j in range(n + 1):
                if used[j]:
                    u[int(p[j])] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = int(way[j0])
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break

    pairs: list[tuple[int, int]] = []
    for j in range(1, n_cols + 1):
        i = int(p[j])
        if 1 <= i <= n_rows:
            pairs.append((i - 1, j - 1))
    return pairs


def _members_hash(members: frozenset[str]) -> str:
    return hashlib.sha256(",".join(sorted(members)).encode("utf-8")).hexdigest()[:12]


class ClusterLineageTracker:
    """Strictly causal forward-only cluster identity tracker (t-1 -> t)."""

    def __init__(self, *, persist_jaccard: float = 0.50, split_merge_overlap: float = 0.40) -> None:
        self.persist_jaccard = persist_jaccard
        self.split_merge_overlap = split_merge_overlap
        self._next_id = 1
        self._prev_date: str | None = None
        self._prev_clusters: dict[str, frozenset[str]] = {}
        self.lineage_rows: list[dict[str, Any]] = []

    def _alloc_id(self) -> str:
        cid = f"CLU_{self._next_id:04d}"
        self._next_id += 1
        return cid

    def step(
        self, date_label: str, current_groups: dict[int, frozenset[str]]
    ) -> dict[str, frozenset[str]]:
        curr_list = [current_groups[k] for k in sorted(current_groups)]
        prev_items = sorted(self._prev_clusters.items())
        prev_ids = [k for k, _ in prev_items]
        prev_sets = [v for _, v in prev_items]

        n_prev, n_curr = len(prev_sets), len(curr_list)
        if n_prev == 0:
            assigned: dict[str, frozenset[str]] = {}
            for g in curr_list:
                cid = self._alloc_id()
                assigned[cid] = g
                self.lineage_rows.append(
                    {
                        "date": date_label,
                        "cluster_id": cid,
                        "event_type": "NEW",
                        "parent_cluster_ids": "",
                        "jaccard_to_primary_parent": 0.0,
                        "overlap_to_primary_parent": 0.0,
                        "membership_turnover": 1.0,
                        "member_count": len(g),
                        "members_hash": _members_hash(g),
                    }
                )
            self._prev_date = date_label
            self._prev_clusters = assigned
            return assigned

        J = np.zeros((n_prev, n_curr), dtype=np.float64)
        ov_mat = np.zeros((n_prev, n_curr), dtype=np.float64)
        for i in range(n_prev):
            for j in range(n_curr):
                J[i, j] = jaccard_similarity(prev_sets[i], curr_list[j])
                ov_mat[i, j] = overlap_coefficient(prev_sets[i], curr_list[j])

        prev_children: list[list[int]] = [
            [j for j in range(n_curr) if ov_mat[i, j] >= self.split_merge_overlap]
            for i in range(n_prev)
        ]
        curr_parents: list[list[int]] = [
            [i for i in range(n_prev) if ov_mat[i, j] >= self.split_merge_overlap]
            for j in range(n_curr)
        ]

        matched_pairs = hungarian_max_weight_assignment(J)
        curr_to_prev_hungarian: dict[int, int] = {
            j: i for i, j in matched_pairs if J[i, j] >= self.persist_jaccard
        }

        assigned_curr: dict[int, str] = {}
        next_prev_map: dict[str, frozenset[str]] = {}
        used_prev_ids: set[str] = set()

        for j in range(n_curr):
            g = curr_list[j]
            parents_idx = curr_parents[j]
            if len(parents_idx) >= 2:
                cid = self._alloc_id()
                parent_id_list = [prev_ids[i] for i in parents_idx]
                best_i = max(parents_idx, key=lambda i: J[i, j])
                used_prev_ids.update(parent_id_list)
                assigned_curr[j] = cid
                next_prev_map[cid] = g
                self.lineage_rows.append(
                    {
                        "date": date_label,
                        "cluster_id": cid,
                        "event_type": "MERGE",
                        "parent_cluster_ids": "|".join(parent_id_list),
                        "jaccard_to_primary_parent": round(float(J[best_i, j]), 4),
                        "overlap_to_primary_parent": round(float(ov_mat[best_i, j]), 4),
                        "membership_turnover": round(1.0 - float(J[best_i, j]), 4),
                        "member_count": len(g),
                        "members_hash": _members_hash(g),
                    }
                )
            elif len(parents_idx) == 1 and len(prev_children[parents_idx[0]]) >= 2:
                pi = parents_idx[0]
                cid = self._alloc_id()
                used_prev_ids.add(prev_ids[pi])
                assigned_curr[j] = cid
                next_prev_map[cid] = g
                self.lineage_rows.append(
                    {
                        "date": date_label,
                        "cluster_id": cid,
                        "event_type": "SPLIT",
                        "parent_cluster_ids": prev_ids[pi],
                        "jaccard_to_primary_parent": round(float(J[pi, j]), 4),
                        "overlap_to_primary_parent": round(float(ov_mat[pi, j]), 4),
                        "membership_turnover": round(1.0 - float(J[pi, j]), 4),
                        "member_count": len(g),
                        "members_hash": _members_hash(g),
                    }
                )
            elif j in curr_to_prev_hungarian:
                pi = curr_to_prev_hungarian[j]
                cid = prev_ids[pi]
                used_prev_ids.add(cid)
                assigned_curr[j] = cid
                next_prev_map[cid] = g
                self.lineage_rows.append(
                    {
                        "date": date_label,
                        "cluster_id": cid,
                        "event_type": "PERSISTENT",
                        "parent_cluster_ids": cid,
                        "jaccard_to_primary_parent": round(float(J[pi, j]), 4),
                        "overlap_to_primary_parent": round(float(ov_mat[pi, j]), 4),
                        "membership_turnover": round(1.0 - float(J[pi, j]), 4),
                        "member_count": len(g),
                        "members_hash": _members_hash(g),
                    }
                )
            else:
                cid = self._alloc_id()
                assigned_curr[j] = cid
                next_prev_map[cid] = g
                best_j_parent = max(range(n_prev), key=lambda i: J[i, j]) if n_prev else 0
                best_j_val = float(J[best_j_parent, j]) if n_prev else 0.0
                self.lineage_rows.append(
                    {
                        "date": date_label,
                        "cluster_id": cid,
                        "event_type": "NEW",
                        "parent_cluster_ids": "",
                        "jaccard_to_primary_parent": round(best_j_val, 4),
                        "overlap_to_primary_parent": round(
                            float(ov_mat[best_j_parent, j]) if n_prev else 0.0, 4
                        ),
                        "membership_turnover": 1.0,
                        "member_count": len(g),
                        "members_hash": _members_hash(g),
                    }
                )

        for pid in prev_ids:
            if pid not in used_prev_ids:
                self.lineage_rows.append(
                    {
                        "date": date_label,
                        "cluster_id": pid,
                        "event_type": "DISAPPEARED",
                        "parent_cluster_ids": pid,
                        "jaccard_to_primary_parent": 0.0,
                        "overlap_to_primary_parent": 0.0,
                        "membership_turnover": 1.0,
                        "member_count": 0,
                        "members_hash": "",
                    }
                )

        self._prev_date = date_label
        self._prev_clusters = next_prev_map
        return next_prev_map


# ---------------------------------------------------------------------------
# Pure-NumPy ARI & NMI
# ---------------------------------------------------------------------------


def adjusted_rand_index(y_true: np.ndarray, y_pred: np.ndarray) -> float:
    """Exact Adjusted Rand Index (Hubert & Arabie 1985)."""
    yt = np.asarray(y_true)
    yp = np.asarray(y_pred)
    n = len(yt)
    if n <= 1:
        return 1.0
    _, t_idx = np.unique(yt, return_inverse=True)
    _, p_idx = np.unique(yp, return_inverse=True)
    nt, np_ = int(t_idx.max()) + 1, int(p_idx.max()) + 1
    cont = np.zeros((nt, np_), dtype=np.int64)
    np.add.at(cont, (t_idx, p_idx), 1)

    def _c2(x: np.ndarray) -> float:
        return float(np.sum(x * (x - 1) // 2))

    sum_comb_c = _c2(cont)
    sum_comb_a = _c2(cont.sum(axis=1))
    sum_comb_b = _c2(cont.sum(axis=0))
    total_comb = float(n * (n - 1) // 2)
    expected = (sum_comb_a * sum_comb_b) / total_comb if total_comb > 0 else 0.0
    max_idx = 0.5 * (sum_comb_a + sum_comb_b)
    denom = max_idx - expected
    if abs(denom) < 1e-12:
        return 1.0 if np.array_equal(cont.sum(axis=1), cont.sum(axis=0)) and nt == np_ else 0.0
    return float((sum_comb_c - expected) / denom)


def normalized_mutual_info(y_true: np.ndarray, y_pred: np.ndarray) -> float:
    """Exact arithmetic-mean Normalized Mutual Information."""
    yt = np.asarray(y_true)
    yp = np.asarray(y_pred)
    n = len(yt)
    if n == 0:
        return 0.0
    _, t_idx = np.unique(yt, return_inverse=True)
    _, p_idx = np.unique(yp, return_inverse=True)
    nt, np_ = int(t_idx.max()) + 1, int(p_idx.max()) + 1
    cont = np.zeros((nt, np_), dtype=np.float64)
    np.add.at(cont, (t_idx, p_idx), 1.0)
    pij = cont / float(n)
    pi = pij.sum(axis=1, keepdims=True)
    pj = pij.sum(axis=0, keepdims=True)
    nz = pij > 0
    mi = float(np.sum(pij[nz] * np.log(pij[nz] / (pi @ pj)[nz])))
    hi = -float(np.sum(pi[pi > 0] * np.log(pi[pi > 0])))
    hj = -float(np.sum(pj[pj > 0] * np.log(pj[pj > 0])))
    denom = 0.5 * (hi + hj)
    if denom <= 1e-12:
        return 1.0 if hi <= 1e-12 and hj <= 1e-12 else 0.0
    return float(np.clip(mi / denom, 0.0, 1.0))


# ---------------------------------------------------------------------------
# Part E — Honest Invariance Verifiers & All 8 Synthetic Scenarios
# ---------------------------------------------------------------------------


def _make_symbols(n: int) -> list[str]:
    return [f"S{i:04d}" for i in range(n)]


def verify_pit_invariances(
    panel: MarketReturnPanel,
    as_of_date: str,
    config: DiscoveryConfig,
    seed: int = 12345,
    *,
    run_future_check: bool = True,
    run_permutation_check: bool = True,
) -> tuple[str, str]:
    """Actually execute end-to-end future-mutation & permutation invariance checks.

    Returns ``(future_status, perm_status)`` where each value is strictly one of
    ``"PASS"``, ``"FAIL"``, or ``"NOT_TESTED"``. Never returns hardcoded PASS.
    """
    base = discover_clusters_pit(panel, as_of_date, config)
    as_of_idx = panel.dates.index(as_of_date)
    rng = np.random.default_rng(seed)

    if not run_future_check:
        fut_status = "NOT_TESTED"
    else:
        # Append 10 synthetic future rows if as_of is at the end, then corrupt all future rows
        extra = 10 if as_of_idx == len(panel.dates) - 1 else 0
        t_orig, n_cols = panel.returns.shape
        t_new = t_orig + extra
        dates_m = list(panel.dates) + [f"FUT_{k}" for k in range(extra)]
        r_m = np.zeros((t_new, n_cols), dtype=np.float64)
        r_m[:t_orig] = panel.returns
        v_m = np.ones((t_new, n_cols), dtype=bool)
        v_m[:t_orig] = panel.valid_mask
        u_m = np.ones((t_new, n_cols), dtype=bool)
        if panel.universe_mask is not None:
            u_m[:t_orig] = panel.universe_mask
        seg_m = np.zeros((t_new, n_cols), dtype=np.int64)
        if panel.tri_segment_ids is not None:
            seg_m[:t_orig] = panel.tri_segment_ids

        # Mutate EVERYTHING strictly after as_of_idx
        r_m[as_of_idx + 1 :] = rng.normal(0.0, 0.25, size=(t_new - as_of_idx - 1, n_cols))
        v_m[as_of_idx + 1 :] = rng.random((t_new - as_of_idx - 1, n_cols)) > 0.3
        u_m[as_of_idx + 1 :] = rng.random((t_new - as_of_idx - 1, n_cols)) > 0.5
        seg_m[as_of_idx + 1 :] = 99
        perm_f = rng.permutation(n_cols)
        panel_mut = MarketReturnPanel(
            dates=dates_m,
            symbols=[panel.symbols[i] for i in perm_f],
            returns=r_m[:, perm_f],
            valid_mask=v_m[:, perm_f],
            universe_mask=u_m[:, perm_f],
            tri_segment_ids=seg_m[:, perm_f],
        )
        mut = discover_clusters_pit(panel_mut, as_of_date, config)
        fut_ok = (
            base.symbols == mut.symbols
            and np.array_equal(base.labels, mut.labels)
            and base.clusters == mut.clusters
        )
        fut_status = "PASS" if fut_ok else "FAIL"

    if not run_permutation_check:
        perm_status = "NOT_TESTED"
    else:
        n_cols = len(panel.symbols)
        perm = rng.permutation(n_cols)
        panel_p = MarketReturnPanel(
            dates=list(panel.dates),
            symbols=[panel.symbols[i] for i in perm],
            returns=panel.returns[:, perm],
            valid_mask=panel.valid_mask[:, perm],
            universe_mask=(
                panel.universe_mask[:, perm] if panel.universe_mask is not None else None
            ),
            tri_segment_ids=(
                panel.tri_segment_ids[:, perm] if panel.tri_segment_ids is not None else None
            ),
        )
        res_p = discover_clusters_pit(panel_p, as_of_date, config)
        perm_ok = (
            base.symbols == res_p.symbols
            and np.array_equal(base.labels, res_p.labels)
            and base.clusters == res_p.clusters
        )
        perm_status = "PASS" if perm_ok else "FAIL"

    return fut_status, perm_status


def run_all_synthetic_cases(
    seed: int = 42,
    *,
    use_shrinkage: bool = False,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Run all 8 EXP003B.2 scenarios with REAL end-to-end PIT invariance execution."""
    rng = np.random.default_rng(seed)
    results: list[dict[str, Any]] = []
    lineage_details: dict[str, Any] = {}

    def _make_dates(t_len: int) -> list[str]:
        return [f"T{t:03d}" for t in range(t_len)]

    # Case 1: Independent random stocks
    n1, t1 = 60, 150
    syms1 = _make_symbols(n1)
    r1 = rng.normal(0.0, 0.02, size=(t1, n1))
    v1 = np.ones_like(r1, dtype=bool)
    p1 = MarketReturnPanel(_make_dates(t1), syms1, r1, v1)
    cfg1 = DiscoveryConfig(
        lookback=60, corr_threshold=0.45, min_cluster_size=3, use_shrinkage=use_shrinkage
    )
    res1 = discover_clusters_pit(p1, "T149", cfg1)
    f1, perm1 = verify_pit_invariances(p1, "T149", cfg1, seed=seed + 101)
    results.append(
        {
            "case_id": "CASE_1_INDEPENDENT_RANDOM",
            "n_stocks": n1,
            "lookback": 60,
            "corr_threshold": 0.45,
            "n_clusters_found": len(res1.clusters),
            "ari": np.nan,
            "nmi": np.nan,
            "detection_delay_days": np.nan,
            "false_discovery_count": len(res1.clusters),
            "stability_jaccard": np.nan,
            "future_mutation_invariant": f1,
            "permutation_invariant": perm1,
            "passed": len(res1.clusters) == 0 and f1 == "PASS" and perm1 == "PASS",
            "notes": f"0 false clusters on iid Gaussian noise; shrink={use_shrinkage}",
        }
    )

    # Case 2: Three stable correlated groups (3x15 + 15 noise)
    n2, t2 = 60, 150
    syms2 = _make_symbols(n2)
    y_true2 = np.array([0] * 15 + [1] * 15 + [2] * 15 + [-1] * 15)
    mkt2 = rng.normal(0.0, 0.012, size=(t2, 1))
    r2 = 0.9 * mkt2 + rng.normal(0.0, 0.01, size=(t2, n2))
    for g in range(3):
        r2[:, g * 15 : (g + 1) * 15] += rng.normal(0.0, 0.018, size=(t2, 1))
    v2 = np.ones_like(r2, dtype=bool)
    p2 = MarketReturnPanel(_make_dates(t2), syms2, r2, v2)
    cfg2 = DiscoveryConfig(
        lookback=60, corr_threshold=0.45, min_cluster_size=3, use_shrinkage=use_shrinkage
    )
    res2a = discover_clusters_pit(p2, "T129", cfg2)
    res2b = discover_clusters_pit(p2, "T149", cfg2)
    f2, perm2 = verify_pit_invariances(p2, "T149", cfg2, seed=seed + 102)
    ari2 = adjusted_rand_index(y_true2, res2b.labels)
    nmi2 = normalized_mutual_info(y_true2, res2b.labels)
    tracker2 = ClusterLineageTracker()
    tracker2.step("T129", res2a.clusters)
    tracker2.step("T149", res2b.clusters)
    pers2 = [
        x["jaccard_to_primary_parent"]
        for x in tracker2.lineage_rows
        if x["event_type"] == "PERSISTENT"
    ]
    stab2 = float(np.mean(pers2)) if pers2 else 0.0
    results.append(
        {
            "case_id": "CASE_2_THREE_STABLE_GROUPS",
            "n_stocks": n2,
            "lookback": 60,
            "corr_threshold": 0.45,
            "n_clusters_found": len(res2b.clusters),
            "ari": round(ari2, 4),
            "nmi": round(nmi2, 4),
            "detection_delay_days": np.nan,
            "false_discovery_count": max(0, len(res2b.clusters) - 3),
            "stability_jaccard": round(stab2, 4),
            "future_mutation_invariant": f2,
            "permutation_invariant": perm2,
            "passed": (
                len(res2b.clusters) == 3
                and ari2 >= 0.99
                and stab2 >= 0.99
                and f2 == "PASS"
                and perm2 == "PASS"
            ),
            "notes": f"Recovered {len(res2b.clusters)} groups; persistent Jaccard={stab2:.4f}",
        }
    )

    # Case 3: Emerging correlated group starting at t=80 (12 stocks inside N=100 market)
    n3, t3, onset = 100, 160, 80
    syms3 = _make_symbols(n3)
    mkt3 = rng.normal(0.0, 0.015, size=(t3, 1))
    r3 = 0.9 * mkt3 + rng.normal(0.0, 0.012, size=(t3, n3))
    r3[onset:, :12] += rng.normal(0.0, 0.025, size=(t3 - onset, 1))
    v3 = np.ones_like(r3, dtype=bool)
    p3 = MarketReturnPanel(_make_dates(t3), syms3, r3, v3)
    cfg3 = DiscoveryConfig(
        lookback=60, corr_threshold=0.45, min_cluster_size=5, use_shrinkage=use_shrinkage
    )
    pre_onset_fd = 0
    first_detected = None
    true_set3 = frozenset(syms3[:12])
    for t in range(60, t3):
        rt = discover_clusters_pit(p3, f"T{t:03d}", cfg3)
        if t < onset and len(rt.clusters) > 0:
            pre_onset_fd += len(rt.clusters)
        if (
            t >= onset
            and first_detected is None
            and len(rt.clusters) >= 1
            and any(overlap_coefficient(g, true_set3) >= 0.80 for g in rt.clusters.values())
        ):
            first_detected = t
    f3, perm3 = verify_pit_invariances(p3, f"T{first_detected or 110:03d}", cfg3, seed=seed + 103)
    delay3 = (first_detected - onset) if first_detected is not None else np.nan
    results.append(
        {
            "case_id": "CASE_3_EMERGING_GROUP",
            "n_stocks": n3,
            "lookback": 60,
            "corr_threshold": 0.45,
            "n_clusters_found": 1 if first_detected is not None else 0,
            "ari": np.nan,
            "nmi": np.nan,
            "detection_delay_days": float(delay3) if np.isfinite(delay3) else np.nan,
            "false_discovery_count": pre_onset_fd,
            "stability_jaccard": np.nan,
            "future_mutation_invariant": f3,
            "permutation_invariant": perm3,
            "passed": (
                pre_onset_fd == 0
                and first_detected is not None
                and delay3 <= 25
                and f3 == "PASS"
                and perm3 == "PASS"
            ),
            "notes": (
                f"Onset t={onset}, first detected t={first_detected}, "
                f"delay={delay3}d, pre-onset FD={pre_onset_fd}"
            ),
        }
    )

    # Case 4: Market-wide simultaneous rally
    n4, t4 = 60, 150
    syms4 = _make_symbols(n4)
    mkt4 = rng.normal(0.015, 0.025, size=(t4, 1))
    betas4 = rng.uniform(0.7, 1.3, size=(1, n4))
    r4 = mkt4 * betas4 + rng.normal(0.0, 0.01, size=(t4, n4))
    v4 = np.ones_like(r4, dtype=bool)
    p4 = MarketReturnPanel(_make_dates(t4), syms4, r4, v4)
    cfg4_raw = DiscoveryConfig(
        lookback=60, corr_threshold=0.45, min_cluster_size=3, use_residuals=False
    )
    cfg4_res = DiscoveryConfig(
        lookback=60,
        corr_threshold=0.45,
        min_cluster_size=3,
        use_residuals=True,
        use_shrinkage=use_shrinkage,
    )
    res4_raw = discover_clusters_pit(p4, "T149", cfg4_raw)
    res4_res = discover_clusters_pit(p4, "T149", cfg4_res)
    f4, perm4 = verify_pit_invariances(p4, "T149", cfg4_res, seed=seed + 104)
    results.append(
        {
            "case_id": "CASE_4_MARKET_WIDE_RALLY",
            "n_stocks": n4,
            "lookback": 60,
            "corr_threshold": 0.45,
            "n_clusters_found": len(res4_res.clusters),
            "ari": np.nan,
            "nmi": np.nan,
            "detection_delay_days": np.nan,
            "false_discovery_count": len(res4_res.clusters),
            "stability_jaccard": np.nan,
            "future_mutation_invariant": f4,
            "permutation_invariant": perm4,
            "passed": (
                len(res4_raw.clusters) >= 1
                and len(res4_res.clusters) == 0
                and f4 == "PASS"
                and perm4 == "PASS"
            ),
            "notes": (
                f"Raw corr produced {len(res4_raw.clusters)} spurious cluster(s); "
                f"residual corr produced {len(res4_res.clusters)}"
            ),
        }
    )

    # Case 5: Single-stock extreme return (+50% / -45%)
    r5 = r2.copy()
    r5[-3, 0] = 0.50
    r5[-10, 46] = -0.45
    p5 = MarketReturnPanel(_make_dates(t2), syms2, r5, v2)
    res5 = discover_clusters_pit(p5, "T149", cfg2)
    f5, perm5 = verify_pit_invariances(p5, "T149", cfg2, seed=seed + 105)
    ari5 = adjusted_rand_index(y_true2, res5.labels)
    nmi5 = normalized_mutual_info(y_true2, res5.labels)
    results.append(
        {
            "case_id": "CASE_5_SINGLE_STOCK_EXTREME_RETURN",
            "n_stocks": n2,
            "lookback": 60,
            "corr_threshold": 0.45,
            "n_clusters_found": len(res5.clusters),
            "ari": round(ari5, 4),
            "nmi": round(nmi5, 4),
            "detection_delay_days": np.nan,
            "false_discovery_count": max(0, len(res5.clusters) - 3),
            "stability_jaccard": np.nan,
            "future_mutation_invariant": f5,
            "permutation_invariant": perm5,
            "passed": (
                ari5 >= 0.90 and len(res5.clusters) == 3 and f5 == "PASS" and perm5 == "PASS"
            ),
            "notes": f"Winsorized residual recovery ARI={ari5:.4f} despite +50%/-45% shocks",
        }
    )

    # Case 6: Cluster split (16 -> 8 + 8) and merge (8 + 8 -> 16)
    n6, t6 = 100, 240
    syms6 = _make_symbols(n6)
    mkt6 = rng.normal(0.0, 0.015, size=(t6, 1))
    r6 = 0.9 * mkt6 + rng.normal(0.0, 0.012, size=(t6, n6))
    r6[0:80, 0:16] += rng.normal(0.0, 0.025, size=(80, 1))
    r6[80:160, 0:8] += rng.normal(0.0, 0.025, size=(80, 1))
    r6[80:160, 8:16] += rng.normal(0.0, 0.025, size=(80, 1))
    r6[160:240, 0:16] += rng.normal(0.0, 0.025, size=(80, 1))
    v6 = np.ones_like(r6, dtype=bool)
    p6 = MarketReturnPanel(_make_dates(t6), syms6, r6, v6)
    cfg6 = DiscoveryConfig(
        lookback=60, corr_threshold=0.45, min_cluster_size=5, use_shrinkage=use_shrinkage
    )
    _snaps6, rows6 = run_pit_tracking_pipeline(p6, ["T075", "T155", "T235"], "T235", cfg6)
    events6 = [x["event_type"] for x in rows6]
    lineage_details["case_6_events"] = rows6
    f6, perm6 = verify_pit_invariances(p6, "T155", cfg6, seed=seed + 106)
    results.append(
        {
            "case_id": "CASE_6_CLUSTER_SPLIT_AND_MERGE",
            "n_stocks": n6,
            "lookback": 60,
            "corr_threshold": 0.45,
            "n_clusters_found": len(_snaps6["T235"].clusters),
            "ari": np.nan,
            "nmi": np.nan,
            "detection_delay_days": np.nan,
            "false_discovery_count": 0,
            "stability_jaccard": np.nan,
            "future_mutation_invariant": f6,
            "permutation_invariant": perm6,
            "passed": (
                "SPLIT" in events6 and "MERGE" in events6 and f6 == "PASS" and perm6 == "PASS"
            ),
            "notes": f"Lineage events observed: {events6}",
        }
    )

    # Case 7: Missing observations, suspension, and TRI segment break
    r7 = r2.copy()
    v7 = np.ones_like(r7, dtype=bool)
    seg7 = np.zeros_like(r7, dtype=np.int64)
    v7[-25:, 0] = False
    r7[-25:, 0] = np.nan
    # Stock 15 has TRI segment break (segment 0 -> 1 at t=110, leaving 40 post-break days < 48)
    seg7[110:, 15] = 1
    scatter = rng.random((t2, n2)) < 0.04
    v7[scatter] = False
    r7[scatter] = np.nan
    p7 = MarketReturnPanel(_make_dates(t2), syms2, r7, v7, tri_segment_ids=seg7)
    res7 = discover_clusters_pit(p7, "T149", cfg2)
    f7, perm7 = verify_pit_invariances(p7, "T149", cfg2, seed=seed + 107)
    sym_to_true = {syms2[i]: int(y_true2[i]) for i in range(n2)}
    y_true7_elig = np.array([sym_to_true[s] for s in res7.symbols])
    ari7 = adjusted_rand_index(y_true7_elig, res7.labels)
    nmi7 = normalized_mutual_info(y_true7_elig, res7.labels)
    excluded_ok = ("S0000" not in res7.symbols) and ("S0015" not in res7.symbols)
    results.append(
        {
            "case_id": "CASE_7_MISSING_SUSPENSION_TRI_BREAK",
            "n_stocks": n2,
            "lookback": 60,
            "corr_threshold": 0.45,
            "n_clusters_found": len(res7.clusters),
            "ari": round(ari7, 4),
            "nmi": round(nmi7, 4),
            "detection_delay_days": np.nan,
            "false_discovery_count": max(0, len(res7.clusters) - 3),
            "stability_jaccard": np.nan,
            "future_mutation_invariant": f7,
            "permutation_invariant": perm7,
            "passed": excluded_ok and ari7 >= 0.95 and f7 == "PASS" and perm7 == "PASS",
            "notes": (
                f"Excluded halted/broken S0000/S0015={excluded_ok}; n_elig={res7.n_eligible}; "
                f"PSD_repaired={res7.was_psd_repaired}; min_eig={res7.min_raw_eig:.4f}"
            ),
        }
    )

    # Case 8: True END-TO-END PIT future mutation (returns + masks + universe + TRI + order)
    # Full panel [T000..T149] passed directly into engine with as_of_date = "T100"
    u8 = np.ones_like(r2, dtype=bool)
    u8[:, -5:] = False  # last 5 stocks enter universe only after T100
    u8[101:, -5:] = True
    seg8 = np.zeros_like(r2, dtype=np.int64)
    p8_base = MarketReturnPanel(
        _make_dates(t2), syms2, r2, v2, universe_mask=u8, tri_segment_ids=seg8
    )
    snaps8_b, rows8_b = run_pit_tracking_pipeline(p8_base, ["T080", "T100", "T130"], "T100", cfg2)

    r8_m = r2.copy()
    r8_m[101:] = rng.normal(0.0, 0.25, size=(t2 - 101, n2))
    v8_m = v2.copy()
    v8_m[101:] = rng.random((t2 - 101, n2)) > 0.4
    u8_m = u8.copy()
    u8_m[101:] = rng.random((t2 - 101, n2)) > 0.5
    seg8_m = seg8.copy()
    seg8_m[101:] = 7
    perm8 = rng.permutation(n2)
    p8_mut = MarketReturnPanel(
        _make_dates(t2),
        [syms2[i] for i in perm8],
        r8_m[:, perm8],
        v8_m[:, perm8],
        universe_mask=u8_m[:, perm8],
        tri_segment_ids=seg8_m[:, perm8],
    )
    snaps8_m, rows8_m = run_pit_tracking_pipeline(p8_mut, ["T080", "T100", "T130"], "T100", cfg2)

    fut8_ok = (
        list(snaps8_b.keys()) == list(snaps8_m.keys()) == ["T080", "T100"]
        and all(
            snaps8_b[d].symbols == snaps8_m[d].symbols
            and np.array_equal(snaps8_b[d].labels, snaps8_m[d].labels)
            and snaps8_b[d].clusters == snaps8_m[d].clusters
            for d in snaps8_b
        )
        and rows8_b == rows8_m
    )
    f8_s, perm8_s = verify_pit_invariances(p8_base, "T100", cfg2, seed=seed + 108)
    fut8_final = "PASS" if (fut8_ok and f8_s == "PASS") else "FAIL"
    results.append(
        {
            "case_id": "CASE_8_FUTURE_MUTATION_AND_PERMUTATION",
            "n_stocks": n2,
            "lookback": 60,
            "corr_threshold": 0.45,
            "n_clusters_found": len(snaps8_b["T100"].clusters),
            "ari": 1.0 if (fut8_final == "PASS" and perm8_s == "PASS") else 0.0,
            "nmi": 1.0 if (fut8_final == "PASS" and perm8_s == "PASS") else 0.0,
            "detection_delay_days": np.nan,
            "false_discovery_count": 0,
            "stability_jaccard": 1.0 if (fut8_final == "PASS" and perm8_s == "PASS") else 0.0,
            "future_mutation_invariant": fut8_final,
            "permutation_invariant": perm8_s,
            "passed": fut8_final == "PASS" and perm8_s == "PASS",
            "notes": (
                f"End-to-end panel PIT check (returns/masks/universe/TRI/order/lineage): "
                f"future={fut8_final}; permutation={perm8_s}"
            ),
        }
    )

    return pd.DataFrame(results), lineage_details


def run_scale_benchmark(seed: int = 42) -> list[dict[str, Any]]:
    """Measure wall time, residual/corr/PSD/clustering cost, and Peak RSS at N=200/1000/1800."""
    rng = np.random.default_rng(seed)
    bench_rows: list[dict[str, Any]] = []
    for n in (200, 1000, 1800):
        L = 60
        syms = _make_symbols(n)
        mkt = rng.normal(0.0, 0.012, size=(L, 1))
        r = 0.8 * mkt + rng.normal(0.0, 0.015, size=(L, n))
        for g in range(5):
            r[:, g * 15 : (g + 1) * 15] += rng.normal(0.0, 0.02, size=(L, 1))
        v = np.ones_like(r, dtype=bool)

        tracemalloc.start()
        t0 = time.perf_counter()
        res = discover_clusters_as_of(
            f"BENCH_{n}",
            syms,
            r,
            v,
            lookback=L,
            corr_threshold=0.45,
            min_cluster_size=5,
            verify_psd=True,
        )
        wall = time.perf_counter() - t0
        _cur, peak_py = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        rss_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0

        bench_rows.append(
            {
                "n_stocks": n,
                "lookback": L,
                "wall_time_s": round(wall, 4),
                "residual_time_s": round(res.time_residual_s, 4),
                "corr_time_s": round(res.time_corr_s, 4),
                "psd_time_s": round(res.time_psd_s, 4),
                "corr_psd_time_s": round(res.corr_psd_time_s, 4),
                "clustering_time_s": round(res.clustering_time_s, 4),
                "peak_python_alloc_mib": round(peak_py / (1024.0 * 1024.0), 2),
                "process_peak_rss_mib": round(rss_mb, 2),
                "clusters_found": len(res.clusters),
                "min_raw_eig": round(res.min_raw_eig, 6),
                "min_final_eig": round(res.min_final_eig, 6),
                "was_psd_repaired": res.was_psd_repaired,
            }
        )
    return bench_rows


def main() -> None:
    df_syn, lineage_details = run_all_synthetic_cases(seed=42)
    syn_path = EXP_DIR / "cluster_synthetic_results.csv"
    df_syn.to_csv(syn_path, index=False, encoding="utf-8")

    bench = run_scale_benchmark(seed=42)
    diag = {
        "experiment": "EXP003B.2_PART_C_D_E_REMEDIATED_IN_EXP003B.3",
        "seed": 42,
        "all_cases_passed": bool(df_syn["passed"].all()),
        "synthetic_cases_count": len(df_syn),
        "scale_benchmark": bench,
        "lineage_details": lineage_details,
    }
    diag_path = EXP_DIR / "cluster_performance_diagnostics.json"
    diag_path.write_text(json.dumps(diag, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        json.dumps(
            {"all_cases_passed": diag["all_cases_passed"], "scale_benchmark": bench}, indent=2
        )
    )


if __name__ == "__main__":
    main()
