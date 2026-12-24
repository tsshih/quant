"""EXP002A.2 / EXP002A.4 Independent Historical Universe Audit Test Suite.

Completely independent verification of:
1. Re-verification of original EXP002A-AUD-001 through EXP002A-AUD-007 repairs.
2. Stage A 2017-2025 raw cache, manifest SHA-256, and processed Parquet integrity
   (4,426,308 rows, 2,194 market sessions, 0 duplicates, OHLC & turnover units,
   SUSPENDED / NO_TRADE / UNKNOWN classification, 30 missing-SM delisted TPEx stocks).
3. Independent 50-digit Decimal reconstruction of ALL 84 monthly universes
   (2019-01..2025-12) for both strict and alternative suspension policies
   WITHOUT calling production universe selection functions as reference.
   Preserves the conservative independent 60-session continuity reference while explicitly
   reconciling the bounded 4-symbol / 42-row long-halt exclusion delta introduced by
   AUDIT-EXP002A2-005 (zero Top-200 impact).
4. Bias, leakage, and future-mutation tests (AUD-2A2-001 .. 005 positive regressions).
5. Leading-zero symbol preservation (0050) and Stage B dynamic row count verification
   (961 constituents = 1,987,284 rows + 0050 = 2,189 rows -> 1,989,473 rows).
6. Long-suspension continuity edge-case & TWSE non-PIT name-backfill audit tests.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import re
from bisect import bisect_left, bisect_right
from datetime import date, datetime, time
from decimal import Decimal, getcontext
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from experiments.exp002a_universe.market_wide import (
    MAX_AUTHORIZED_STAGE_A_DATE,
    MarketWidePilotStore,
    normalize_industry_label,
    reconstruct_manifest_telemetry,
)
from experiments.exp002a_universe.universe import (
    HistoricalUniverseConfig,
    _assess_listing_sessions_pit,
    _compute_continuous_evidence_sessions_with_diag,
    build_historical_universe,
)

from twquant.domain import TAIPEI_TZ

getcontext().prec = 50

HIST_DATA_DIR = Path("data/exp002a_historical")
HIST_RAW_DIR = HIST_DATA_DIR / "raw"
HIST_PROC_DIR = HIST_DATA_DIR / "processed"
HIST_OUT_DIR = Path("outputs/exp002a_2_historical")

_RE_ETF = re.compile(r"^00\d{2,4}[A-Z]?$")
_RE_REIT = re.compile(r"^01\d{3}T$")
_RE_ETN = re.compile(r"^02\d{4}$")
_RE_TDR = re.compile(r"^91\d{2}(\d{2})?$")
_RE_PREF = re.compile(r"^[1-9]\d{3}[A-Z][0-9]?$")
_RE_WARR6 = re.compile(r"^[0-9A-Z]{6}$")
_RE_4D = re.compile(r"^[1-9]\d{3}$")

# Audited 4-symbol set affected by EXP002A.4 AUDIT-EXP002A2-005 long-halt bridging
# (60 < gap <= 250 with identical name and no official IPO date).
_AUDITED_LONG_HALT_DELTA_SYMBOLS = frozenset({"3089", "4712", "5259", "6131"})


def _require_stage_a() -> None:
    if not (HIST_PROC_DIR / "daily_prices.parquet").is_file():
        pytest.skip("EXP002A.2 historical Stage A dataset not present")


def _indep_classify(sym: str, name: str, mtype: str | None) -> str:
    """Independent security classifier (zero reuse of production classifier)."""
    s = str(sym).strip().upper()
    nm = str(name or "").strip()
    mt = str(mtype or "").strip().lower()
    if not s:
        return "other_non_equity"
    if _RE_ETF.match(s) or mt == "etf":
        return "etf"
    if _RE_REIT.match(s):
        return "reit"
    if _RE_ETN.match(s) or "ETN" in nm.upper():
        return "etn"
    if _RE_TDR.match(s) or nm.endswith("-DR") or mt == "dr":
        return "tdr"
    if _RE_PREF.match(s) or mt == "preferred_stock":
        return "preferred_stock"
    if nm.endswith("特") and not _RE_4D.match(s):
        return "preferred_stock"
    if len(s) == 6 and _RE_WARR6.match(s):
        return "warrant"
    if mt == "warrant":
        return "warrant"
    if _RE_4D.match(s):
        return "common_stock" if mt in ("", "unknown", "common_stock") else mt
    return "other_non_equity"


def _indep_pit_sm(
    sm_rows: list[dict[str, Any]],
    sel_date: date,
    as_of_utc: pd.Timestamp,
) -> dict[str, dict[str, Any]]:
    filt = [
        r
        for r in sm_rows
        if r["available_at_utc"] is not None
        and r["available_at_utc"] <= as_of_utc
        and (r["effective_date"] is None or r["effective_date"] <= sel_date)
    ]
    filt.sort(
        key=lambda r: (
            r["symbol"],
            r["effective_date"].isoformat() if r["effective_date"] else "",
            -r["src_rank"],
            r["available_at_utc"].value,
            r["market"],
            r["source"],
        )
    )
    out: dict[str, dict[str, Any]] = {}
    for r in filt:
        sym = r["symbol"]
        dl = (
            r["delisting_date"]
            if (r["delisting_date"] and r["delisting_date"] <= sel_date)
            else None
        )
        lst = r["listing_date"]
        prev = out.get(sym)
        prior_dls = list(prev["prior_dls"]) if prev else []
        if dl is not None and dl < sel_date and dl not in prior_dls:
            prior_dls.append(dl)
        reused_after = prev["reused_after"] if prev else None
        is_relist = False
        if prev is not None:
            pdl = prev["delisting_date"]
            if pdl is not None and lst is not None and lst > pdl:
                is_relist = True
                if reused_after is None or pdl > reused_after:
                    reused_after = pdl
            elif prev["listing_date"] is not None and (lst is None or prev["listing_date"] < lst):
                lst = prev["listing_date"]
            if (
                dl is None
                and pdl is not None
                and not is_relist
                and r["src_rank"] > prev["src_rank"]
            ):
                dl = pdl
        out[sym] = {
            "name": r["name"] or (prev["name"] if prev else ""),
            "market": r["market"] or (prev["market"] if prev else ""),
            "security_type": r["security_type"] or (prev["security_type"] if prev else ""),
            "industry": (
                r["industry"]
                if r["industry"] != "UNKNOWN"
                else (prev["industry"] if prev else "UNKNOWN")
            ),
            "listing_date": lst,
            "delisting_date": dl,
            "prior_dls": prior_dls,
            "reused_after": reused_after,
            "src_rank": r["src_rank"],
        }
    return out


def _indep_cont_sessions(
    positions: list[int],
    sel_pos_excl: int,
    min_pos: int,
    max_gap: int = 60,
) -> tuple[int, int | None]:
    """Conservative independent continuity reference (strict 60-session gap break)."""
    lo = bisect_left(positions, min_pos)
    hi = bisect_left(positions, sel_pos_excl)
    if hi <= lo:
        return 0, None
    seg = positions[lo:hi]
    if len(seg) == 1:
        return 1, seg[0]
    start_i = 0
    for k in range(len(seg) - 1, 0, -1):
        if seg[k] - seg[k - 1] > max_gap:
            start_i = k
            break
    return len(seg) - start_i, seg[start_i]


# =============================================================================
# 1. Re-verification of EXP002A-AUD-001 .. 007 Repairs
# =============================================================================


def test_reverify_original_seven_audit_fixes() -> None:
    """Independently verify EXP002A-AUD-001 through 007 repairs on actual Stage A data."""
    _require_stage_a()
    cal_df = pd.read_parquet(HIST_PROC_DIR / "trading_calendar.parquet")
    sm_df = pd.read_parquet(HIST_PROC_DIR / "security_master.parquet")
    px_df = pd.read_parquet(HIST_PROC_DIR / "daily_prices.parquet")
    cal_dates = sorted(pd.to_datetime(cal_df["date"]).dt.date.unique().tolist())

    # AUD-001: Board transfer retains continuous listing history (>= 252 sessions)
    st, est, prov = _assess_listing_sessions_pit(
        official_listing_date=date(2024, 1, 25),
        evidence_observed_sessions=1826,
        calendar_dates=cal_dates,
        selection_date=date(2024, 6, 28),
        minimum_listing_sessions=252,
        segment_first_date=date(2017, 1, 3),
    )
    assert st == "KNOWN_ELIGIBLE"
    assert est == 1826
    assert "BOARD_TRANSFER" in prov

    # AUD-002: 5347 & 1102 on 2024-06-05 are SUSPENDED; 8077 on 2024-06-28 is NO_TRADE
    px_d = pd.to_datetime(px_df["date"]).dt.date
    r5347 = px_df[(px_d == date(2024, 6, 5)) & (px_df["symbol"] == "5347")].iloc[0]
    r1102 = px_df[(px_d == date(2024, 6, 5)) & (px_df["symbol"] == "1102")].iloc[0]
    r8077 = px_df[(px_d == date(2024, 6, 28)) & (px_df["symbol"] == "8077")].iloc[0]
    assert r5347["trading_status"] == "SUSPENDED" and bool(r5347["is_halted"]) is True
    assert r1102["trading_status"] == "SUSPENDED" and bool(r1102["is_halted"]) is True
    assert r8077["trading_status"] == "NO_TRADE" and bool(r8077["is_halted"]) is False

    # AUD-003: Permutation invariance under duplicate price & same-effective-date SM rows
    sub_px = px_df[(px_d >= date(2024, 5, 31)) & (px_d <= date(2024, 6, 28))].copy()
    dup_px = (
        sub_px[
            (sub_px["symbol"] == "1101")
            & (pd.to_datetime(sub_px["date"]).dt.date == date(2024, 6, 28))
        ]
        .iloc[0:1]
        .copy()
    )
    dup_px["turnover"] = 100.0
    dup_px["source"] = "finmind"
    cfg = HistoricalUniverseConfig()
    res_t = build_historical_universe(
        pd.concat([sub_px, dup_px], ignore_index=True),
        cal_dates,
        sm_df,
        cfg,
        target_months=["2024-06"],
    )
    res_h = build_historical_universe(
        pd.concat([dup_px, sub_px], ignore_index=True),
        cal_dates,
        sm_df,
        cfg,
        target_months=["2024-06"],
    )
    pd.testing.assert_frame_equal(res_t.membership_df, res_h.membership_df)

    sm_dup = sm_df[sm_df["symbol"] == "2330"].iloc[0:1].copy()
    sm_dup["security_type"] = "etf"
    sm_dup["source"] = "finmind_info_enrichment"
    r_smt = build_historical_universe(
        sub_px,
        cal_dates,
        pd.concat([sm_df, sm_dup], ignore_index=True),
        cfg,
        target_months=["2024-06"],
    )
    r_smh = build_historical_universe(
        sub_px,
        cal_dates,
        pd.concat([sm_dup, sm_df], ignore_index=True),
        cfg,
        target_months=["2024-06"],
    )
    pd.testing.assert_frame_equal(r_smt.membership_df, r_smh.membership_df)
    assert "2330" in set(r_smt.membership_df["symbol"])

    # AUD-004: Honest manifest-reconstructed telemetry
    tel = reconstruct_manifest_telemetry(HIST_RAW_DIR)
    assert tel["measurement_source"] == "reconstructed_from_raw_manifest"
    assert tel["manifest_entries"] == 4501
    assert tel["raw_gzip_compression_ratio"] == pytest.approx(0.2309, abs=1e-4)
    assert (
        tel["twse_daily_mean_latency_s"] is not None
        and tel["tpex_daily_mean_latency_s"] is not None
    )

    # AUD-005: Predecessor delisting isolated from ticker-reusing successor
    sm_2432 = sm_df[sm_df["symbol"] == "2432"]
    assert len(sm_2432) == 2

    # AUD-006: Industry code '91' mapped & no raw numeric codes in security_master
    assert normalize_industry_label("91") == "存託憑證"
    assert not any(str(x).isdigit() for x in sm_df["industry"].dropna().unique())

    # AUD-007: Cache SHA-256 verification enabled by default & hard 2025-12-31 date guard
    assert date(2025, 12, 31) == MAX_AUTHORIZED_STAGE_A_DATE
    store = MarketWidePilotStore(HIST_DATA_DIR)
    assert store.verify_cache_sha256 is True


# =============================================================================
# 2. Stage A 2017-2025 Data Integrity & Raw-to-Parquet Reconciliation
# =============================================================================


def test_stage_a_raw_cache_manifest_and_processed_integrity() -> None:
    """Independently verify 4,501 raw files, 2,194 sessions, 4,426,308 rows, and 0 2026 leakage."""
    _require_stage_a()
    expected_counts = {
        "twse_fmtqik": 108,
        "twse_mi_index": 2194,
        "tpex_daily_quotes": 2194,
        "security_master": 5,
    }
    for cat, exp_n in expected_counts.items():
        cdir = HIST_RAW_DIR / cat
        files = sorted(cdir.glob("*.json.gz"))
        assert len(files) == exp_n
        latest: dict[str, dict[str, Any]] = {}
        for line in (cdir / "_manifest.jsonl").read_text(encoding="utf-8").splitlines():
            if line.strip():
                obj = json.loads(line)
                latest[str(obj["key"])] = obj
        assert len(latest) == exp_n
        assert not any(k.startswith("2026") for k in latest)
        # Verify SHA-256 on all calendar/SM files and stratified sample of daily files
        sample = files if len(files) <= 120 else [files[0], files[-1], *files[::50]]
        for f in sample:
            k = f.name.replace(".json.gz", "")
            raw_b = gzip.decompress(f.read_bytes())
            assert hashlib.sha256(raw_b).hexdigest() == latest[k]["sha256"]

    # Independently rebuild calendar from raw FMTQIK json.gz
    fmtqik_dates: set[date] = set()
    for f in sorted((HIST_RAW_DIR / "twse_fmtqik").glob("*.json.gz")):
        payload = json.loads(gzip.decompress(f.read_bytes()).decode("utf-8"))
        if payload.get("stat") == "OK":
            for row in payload.get("data") or []:
                parts = str(row[0]).strip().split("/")
                if len(parts) == 3:
                    fmtqik_dates.add(date(int(parts[0]) + 1911, int(parts[1]), int(parts[2])))
    cal_df = pd.read_parquet(HIST_PROC_DIR / "trading_calendar.parquet")
    cal_dates = sorted(pd.to_datetime(cal_df["date"]).dt.date.unique().tolist())
    assert sorted(fmtqik_dates) == cal_dates
    assert len(cal_dates) == 2194
    assert cal_dates[0] == date(2017, 1, 3) and cal_dates[-1] == date(2025, 12, 31)

    px_df = pd.read_parquet(HIST_PROC_DIR / "daily_prices.parquet")
    assert len(px_df) == 4_426_308
    px_d = pd.to_datetime(px_df["date"]).dt.date
    assert px_d.min() == date(2017, 1, 3) and px_d.max() == date(2025, 12, 31)
    assert set(px_d[px_df["market"] == "TWSE"].unique()) == set(cal_dates)
    assert set(px_d[px_df["market"] == "TPEX"].unique()) == set(cal_dates)
    assert int(px_df.duplicated(subset=["date", "symbol"]).sum()) == 0
    assert int((px_df["close"].notna() & (px_df["close"] <= 0)).sum()) == 0
    assert (
        int((px_df["high"].notna() & px_df["low"].notna() & (px_df["high"] < px_df["low"])).sum())
        == 0
    )
    assert int((px_df["turnover"].notna() & (px_df["turnover"] < 0)).sum()) == 0
    assert px_df["trading_status"].value_counts().to_dict() == {
        "TRADING": 4_352_054,
        "NO_TRADE": 52_314,
        "UNKNOWN": 21_267,
        "SUSPENDED": 673,
    }
    # Verify is_halted aligns 1-to-1 with SUSPENDED
    assert bool(((px_df["trading_status"] == "SUSPENDED") == px_df["is_halted"].astype(bool)).all())


# =============================================================================
# 3. Independent 84-Month Decimal Universe Reconstruction (Strict & Alternative)
# =============================================================================


def test_independent_84_month_decimal_universe_reconstruction() -> None:
    """Reconstruct all 84 months (2019-01..2025-12) independently with 50-digit Decimal.

    Maintains the strict 60-session conservative independent reference WITHOUT copying
    production's name-based 250-session bridging rule. Verifies:
    - 100% exact membership, rank order, 20D turnover, and selection-date close match across
      all 84 months x both Strict and Alternative policies (zero Top-200 divergence).
    - Strict exclusion-reason match for all 158,157 non-bridged rows, while verifying that
      the ONLY exclusion-reason differences are the audited 42 rows across the 4 illiquid
      long-halt symbols {3089, 4712, 5259, 6131} (UNKNOWN_LISTING_AGE -> real liquidity/price
      exclusion under AUDIT-EXP002A2-005).
    """
    _require_stage_a()
    cal_df = pd.read_parquet(HIST_PROC_DIR / "trading_calendar.parquet")
    sm_df = pd.read_parquet(HIST_PROC_DIR / "security_master.parquet")
    px_df = pd.read_parquet(HIST_PROC_DIR / "daily_prices.parquet")

    prod_strict = pd.read_parquet(HIST_OUT_DIR / "monthly_universe_strict.parquet")
    prod_alt = pd.read_parquet(HIST_OUT_DIR / "monthly_universe_alternative.parquet")
    prod_excl = pd.read_csv(
        HIST_OUT_DIR / "universe_exclusions.csv", dtype={"symbol": str}, low_memory=False
    )
    prod_union = pd.read_csv(
        HIST_OUT_DIR / "historical_constituent_union.csv", dtype={"symbol": str}
    )

    cal_dates = sorted(pd.to_datetime(cal_df["date"]).dt.date.unique().tolist())
    cal_pos = {d: i for i, d in enumerate(cal_dates)}
    last_by_month = {f"{d.year:04d}-{d.month:02d}": (i, d) for i, d in enumerate(cal_dates)}
    target_months = ["2018-12"] + [
        f"{y:04d}-{m:02d}" for y in range(2019, 2026) for m in range(1, 12 if y == 2025 else 13)
    ]
    assert len(target_months) == 84

    px_work = px_df.copy()
    px_work["d_col"] = pd.to_datetime(px_work["date"]).dt.date
    px_work["symbol"] = px_work["symbol"].astype(str).str.strip()
    px_work["market"] = px_work["market"].astype(str).str.strip().str.upper()
    px_work["st_col"] = px_work["trading_status"].astype(str).str.strip().str.upper()
    px_work["avail_utc"] = pd.to_datetime(px_work["available_at"], utc=True)

    sym_cpos = {
        sym: sorted({cal_pos[d] for d in grp["d_col"].tolist()})
        for sym, grp in px_work[px_work["market"].isin({"TWSE", "TPEX"})].groupby(
            "symbol", sort=False
        )
    }
    needed_dates = {
        wd
        for mk in target_months
        for wd in cal_dates[last_by_month[mk][0] + 1 - 20 : last_by_month[mk][0] + 1]
    }
    px_by_date: dict[date, dict[str, tuple[Any, ...]]] = {}
    for d, grp in px_work[px_work["d_col"].isin(needed_dates)].groupby("d_col", sort=False):
        px_by_date[d] = {
            r.symbol: (
                r.market,
                str(r.name or "").strip(),
                None if pd.isna(r.close) else Decimal(str(r.close)),
                None if pd.isna(r.turnover) else Decimal(str(r.turnover)),
                r.st_col,
                r.avail_utc,
            )
            for r in grp.itertuples(index=False)
        }

    sm_rows = []
    for r in sm_df.itertuples(index=False):
        src = str(r.source or "").strip()
        sm_rows.append(
            {
                "symbol": str(r.symbol).strip(),
                "name": str(r.name or "").strip(),
                "market": str(r.market or "").strip().upper(),
                "security_type": str(r.security_type or "").strip().lower(),
                "industry": str(r.industry or "UNKNOWN").strip(),
                "listing_date": (
                    None if pd.isna(r.listing_date) else pd.Timestamp(r.listing_date).date()
                ),
                "delisting_date": (
                    None if pd.isna(r.delisting_date) else pd.Timestamp(r.delisting_date).date()
                ),
                "effective_date": (
                    None if pd.isna(r.effective_date) else pd.Timestamp(r.effective_date).date()
                ),
                "available_at_utc": (
                    pd.Timestamp(r.available_at).tz_convert("UTC")
                    if pd.notna(r.available_at)
                    else None
                ),
                "source": src,
                "src_rank": {
                    "twse_t187ap03_L": 0,
                    "tpex_mopsfin_t187ap03_O": 0,
                    "twse_t187ap47_L": 0,
                    "twse_suspendListing": 1,
                    "twse_suspendListing_historical_predecessor": 2,
                    "finmind_info_enrichment": 3,
                }.get(src, 5),
            }
        )

    prod_excl_by_m = {
        str(m): dict(
            zip(
                g["symbol"].astype(str).str.strip(),
                g["exclusion_reason"].astype(str),
                strict=True,
            )
        )
        for m, g in prod_excl.groupby("month")
    }

    long_halt_delta_rows: list[tuple[str, str, str, str]] = []

    for policy_name, prod_df, excl_susp_in_win, min_traded in (
        ("strict", prod_strict, True, None),
        ("alternative_min18_traded", prod_alt, False, 18),
    ):
        prod_by_m = {
            str(m): g.sort_values("rank").reset_index(drop=True)
            for m, g in prod_df.groupby("month")
        }
        assert len(prod_by_m) == 84
        assert not any(str(hm).startswith("2026") for hm in prod_df["holding_month"].unique())

        union_syms: set[str] = set()
        for mk in target_months:
            sel_idx, sel_date = last_by_month[mk]
            eff_start = cal_dates[sel_idx + 1]
            sel_pos = sel_idx + 1
            win_dates = cal_dates[sel_pos - 20 : sel_pos]
            as_of_utc = pd.Timestamp(
                datetime.combine(sel_date, time(18, 0), tzinfo=TAIPEI_TZ)
            ).tz_convert("UTC")
            sm_pit = _indep_pit_sm(sm_rows, sel_date, as_of_utc)
            obs_syms = {
                s for wd in win_dates for s, tup in px_by_date[wd].items() if tup[5] <= as_of_utc
            }
            sel_map = {s: tup for s, tup in px_by_date[sel_date].items() if tup[5] <= as_of_utc}

            eligible: list[tuple[str, str, Decimal, Decimal]] = []
            indep_excl: dict[str, str] = {}

            for sym in sorted(obs_syms):
                smr = sm_pit.get(sym)
                sr = sel_map.get(sym)
                last_nm = next(
                    (
                        px_by_date[wd][sym][1]
                        for wd in reversed(win_dates)
                        if sym in px_by_date[wd]
                        and px_by_date[wd][sym][5] <= as_of_utc
                        and px_by_date[wd][sym][1]
                    ),
                    "",
                )
                nm = (
                    (sr[1] if sr and sr[1] else "")
                    or (smr["name"] if smr and smr["name"] else "")
                    or last_nm
                )
                mkt = sr[0] if sr else (smr["market"] if smr and smr["market"] else "UNKNOWN")
                stype = _indep_classify(sym, nm, smr["security_type"] if smr else None)

                if stype != "common_stock":
                    indep_excl[sym] = (
                        "EXCLUDED_ETF"
                        if stype == "etf"
                        else (
                            "EXCLUDED_PREFERRED_SHARE"
                            if stype == "preferred_stock"
                            else "EXCLUDED_NON_EQUITY_PRODUCT"
                        )
                    )
                    continue
                if smr and smr["delisting_date"] is not None and smr["delisting_date"] <= sel_date:
                    indep_excl[sym] = "EXCLUDED_DELISTED"
                    continue
                if mkt not in ("TWSE", "TPEX"):
                    indep_excl[sym] = "OUT_OF_SCOPE_MARKET"
                    continue

                min_pos = (
                    bisect_right(cal_dates, smr["reused_after"])
                    if (smr and smr["reused_after"])
                    else (
                        bisect_right(cal_dates, max(smr["prior_dls"]))
                        if (smr and smr["prior_dls"])
                        else 0
                    )
                )
                ev_cnt, seg_first_pos = _indep_cont_sessions(
                    sym_cpos.get(sym, []), sel_pos, min_pos, 60
                )
                seg_first_d = cal_dates[seg_first_pos] if seg_first_pos is not None else None
                ipo = smr["listing_date"] if smr else None

                if ev_cnt >= 252:
                    age_st = "KNOWN_ELIGIBLE"
                elif ipo is not None:
                    if seg_first_d is not None and seg_first_d < ipo:
                        age_st = (
                            (
                                "KNOWN_ELIGIBLE"
                                if (sel_pos - bisect_left(cal_dates, seg_first_d)) >= 252
                                else "KNOWN_INELIGIBLE"
                            )
                            if seg_first_d > cal_dates[0]
                            else "UNKNOWN"
                        )
                    elif ipo > sel_date:
                        age_st = "KNOWN_INELIGIBLE"
                    elif ipo >= cal_dates[0]:
                        age_st = (
                            "KNOWN_ELIGIBLE"
                            if (sel_pos - bisect_left(cal_dates, ipo)) >= 252
                            else "KNOWN_INELIGIBLE"
                        )
                    else:
                        age_st = "KNOWN_ELIGIBLE" if sel_pos >= 252 else "UNKNOWN"
                else:
                    age_st = "UNKNOWN"

                if age_st == "KNOWN_INELIGIBLE":
                    indep_excl[sym] = "INSUFFICIENT_LISTING_HISTORY"
                    continue
                if age_st == "UNKNOWN":
                    indep_excl[sym] = "UNKNOWN_LISTING_AGE"
                    continue

                obs_d = susp_d = unk_d = acc_d = trd_d = 0
                turn_sum = Decimal("0")
                for wd in win_dates:
                    t = px_by_date[wd].get(sym)
                    if t is None or t[5] > as_of_utc or t[0] not in ("TWSE", "TPEX"):
                        continue
                    obs_d += 1
                    _, _, cl, trn, st, _ = t
                    if st == "SUSPENDED":
                        susp_d += 1
                        acc_d += 1
                    elif st == "UNKNOWN":
                        unk_d += 1
                    else:
                        if trn is not None:
                            acc_d += 1
                            turn_sum += trn
                        if (
                            st == "TRADING"
                            and trn is not None
                            and cl is not None
                            and cl > Decimal("0")
                        ):
                            trd_d += 1

                sel_st = sr[4] if sr else "MISSING"
                if sel_st == "SUSPENDED":
                    indep_excl[sym] = "SUSPENDED_ON_SELECTION_DATE"
                    continue
                if excl_susp_in_win and susp_d > 0:
                    indep_excl[sym] = "SUSPENDED_IN_LOOKBACK_WINDOW"
                    continue
                if obs_d < 20:
                    indep_excl[sym] = "INSUFFICIENT_PRICE_HISTORY"
                    continue
                if unk_d > 0:
                    indep_excl[sym] = "UNKNOWN_TRADING_STATUS"
                    continue
                if acc_d < 20:
                    indep_excl[sym] = "MISSING_TURNOVER"
                    continue
                if min_traded is not None and trd_d < min_traded:
                    indep_excl[sym] = "INSUFFICIENT_TRADED_SESSIONS"
                    continue

                avg_turn = turn_sum / Decimal("20")
                sel_close = sr[2] if sr else None
                if sel_close is None or sel_close <= Decimal("0"):
                    indep_excl[sym] = "MISSING_LATEST_CLOSE"
                    continue
                if sel_close < Decimal("10"):
                    indep_excl[sym] = "BELOW_MIN_RAW_CLOSE"
                    continue
                if avg_turn < Decimal("50000000"):
                    indep_excl[sym] = "BELOW_MIN_AVG_TURNOVER"
                    continue
                eligible.append((sym, mkt, sel_close, avg_turn))

            eligible.sort(key=lambda x: (-x[3], x[0]))
            top200 = eligible[:200]
            for x in eligible[200:]:
                indep_excl[x[0]] = "RANK_BEYOND_UNIVERSE_SIZE"
            for x in top200:
                union_syms.add(x[0])

            pm = prod_by_m[mk]
            assert pm["symbol"].astype(str).tolist() == [x[0] for x in top200]
            assert str(pm["effective_start_date"].iloc[0]) == eff_start.isoformat()
            indep_map = {x[0]: x for x in top200}
            for r in pm.itertuples(index=False):
                ix = indep_map[str(r.symbol)]
                assert abs(Decimal(str(r.average_turnover_20d)) - ix[3]) <= Decimal("1e-6")
                assert abs(Decimal(str(r.latest_raw_close)) - ix[2]) == Decimal("0")

            if policy_name == "strict":
                pe_m = prod_excl_by_m[mk]
                assert set(pe_m.keys()) == set(indep_excl.keys())
                for sym_k, indep_reason in indep_excl.items():
                    prod_reason = pe_m[sym_k]
                    if prod_reason != indep_reason:
                        # Only permitted delta vs conservative 60-session reference is the
                        # audited 4-symbol AUDIT-EXP002A2-005 long-halt bridging change.
                        assert sym_k in _AUDITED_LONG_HALT_DELTA_SYMBOLS, (
                            f"Unexpected exclusion diff in {mk} for {sym_k}: "
                            f"prod={prod_reason} vs conservative_ref={indep_reason}"
                        )
                        assert indep_reason == "UNKNOWN_LISTING_AGE"
                        assert prod_reason in {
                            "BELOW_MIN_AVG_TURNOVER",
                            "BELOW_MIN_RAW_CLOSE",
                            "INSUFFICIENT_PRICE_HISTORY",
                            "UNKNOWN_TRADING_STATUS",
                        }
                        long_halt_delta_rows.append((mk, sym_k, indep_reason, prod_reason))

        assert len(union_syms) == 961
        assert union_syms == set(
            prod_union.loc[~prod_union["is_benchmark"], "symbol"].astype(str).str.strip()
        )

    assert len(long_halt_delta_rows) == 42
    assert {r[1] for r in long_halt_delta_rows} == _AUDITED_LONG_HALT_DELTA_SYMBOLS


# =============================================================================
# 4. Future Mutation & Non-Leakage Tests
# =============================================================================


def test_future_price_delisting_ipo_and_industry_mutations_do_not_alter_selection() -> None:
    """Verify future prices, future IPOs, future delistings, and industry changes do not leak."""
    _require_stage_a()
    cal_df = pd.read_parquet(HIST_PROC_DIR / "trading_calendar.parquet")
    sm_df = pd.read_parquet(HIST_PROC_DIR / "security_master.parquet")
    px_df = pd.read_parquet(HIST_PROC_DIR / "daily_prices.parquet")
    cal_dates = sorted(pd.to_datetime(cal_df["date"]).dt.date.unique().tolist())

    px_d = pd.to_datetime(px_df["date"]).dt.date
    sub_px = px_df[(px_d >= date(2023, 1, 1)) & (px_d <= date(2024, 8, 30))].copy()
    cfg = HistoricalUniverseConfig()
    base = build_historical_universe(sub_px, cal_dates, sm_df, cfg, target_months=["2024-06"])

    # 1. Wild future price mutation (> 2024-06-28)
    px_mut = sub_px.copy()
    fut = pd.to_datetime(px_mut["date"]).dt.date > date(2024, 6, 28)
    px_mut.loc[fut, "close"] = 99999.0
    px_mut.loc[fut, "turnover"] = 1e12
    px_mut.loc[fut, "trading_status"] = "SUSPENDED"
    r_px = build_historical_universe(px_mut, cal_dates, sm_df, cfg, target_months=["2024-06"])
    pd.testing.assert_frame_equal(base.membership_df, r_px.membership_df)

    # 2. Future delisting + future IPO in security_master
    sm_mut = sm_df.copy()
    sm_mut.loc[sm_mut["symbol"] == "2330", "delisting_date"] = date(2024, 7, 1)
    new_ipo = sm_df.iloc[0:1].copy()
    new_ipo["symbol"] = "9876"
    new_ipo["listing_date"] = date(2024, 7, 1)
    new_ipo["effective_date"] = date(2024, 7, 1)
    new_ipo["available_at"] = datetime(2024, 7, 1, 9, 0, tzinfo=TAIPEI_TZ)
    r_sm = build_historical_universe(
        sub_px,
        cal_dates,
        pd.concat([sm_mut, new_ipo], ignore_index=True),
        cfg,
        target_months=["2024-06"],
    )
    pd.testing.assert_frame_equal(base.membership_df, r_sm.membership_df)

    # 3. Latest industry mutation has ZERO effect on historical symbol selection or ranking
    sm_ind = sm_df.copy()
    sm_ind["industry"] = "SYNTHETIC_MUTATED_INDUSTRY"
    r_ind = build_historical_universe(sub_px, cal_dates, sm_ind, cfg, target_months=["2024-06"])
    cols = [c for c in base.membership_df.columns if c != "industry"]
    pd.testing.assert_frame_equal(base.membership_df[cols], r_ind.membership_df[cols])


# =============================================================================
# 5. EXP002A.4 Remediated Defect Regressions (AUDIT-EXP002A2-001 .. 005)
# =============================================================================


def test_audit_2a2_001_pit_available_at_microsecond_vs_nanosecond_bypass() -> None:
    """AUDIT-EXP002A2-001 (P1): available_at PIT guard strictly enforced on us-precision columns."""
    _require_stage_a()
    cal_df = pd.read_parquet(HIST_PROC_DIR / "trading_calendar.parquet")
    sm_df = pd.read_parquet(HIST_PROC_DIR / "security_master.parquet")
    px_df = pd.read_parquet(HIST_PROC_DIR / "daily_prices.parquet")
    cal_dates = sorted(pd.to_datetime(cal_df["date"]).dt.date.unique().tolist())

    px_d = pd.to_datetime(px_df["date"]).dt.date
    sub_px = px_df[(px_d >= date(2024, 5, 31)) & (px_d <= date(2024, 6, 28))].copy()
    cfg = HistoricalUniverseConfig()
    base = build_historical_universe(sub_px, cal_dates, sm_df, cfg, target_months=["2024-06"])

    # Inject a late-arriving revision for 2330 on 2024-06-28 available on 2024-07-05
    late_rev = (
        sub_px[
            (sub_px["symbol"] == "2330")
            & (pd.to_datetime(sub_px["date"]).dt.date == date(2024, 6, 28))
        ]
        .iloc[0:1]
        .copy()
    )
    late_rev["close"] = 1.0
    late_rev["turnover"] = 1.0
    late_rev["available_at"] = datetime(2024, 7, 5, 18, 0, tzinfo=TAIPEI_TZ)

    mutated = build_historical_universe(
        pd.concat([sub_px, late_rev], ignore_index=True),
        cal_dates,
        sm_df,
        cfg,
        target_months=["2024-06"],
    )
    assert "2330" in set(mutated.membership_df["symbol"]), (
        "Late-arriving 2024-07-05 price revision leaked through available_at <= 2024-06-28T18:00 "
        "PIT guard due to datetime64[us] int64 vs Timestamp.value (ns) 1000x unit mismatch!"
    )
    pd.testing.assert_frame_equal(base.membership_df, mutated.membership_df)


def test_audit_2a2_002_pre_pit_dedup_in_sym_ev_index_corrupts_listing_age() -> None:
    """AUDIT-EXP002A2-002 (P1): Future revisions must not erase historical listing-age sessions."""
    _require_stage_a()
    cal_df = pd.read_parquet(HIST_PROC_DIR / "trading_calendar.parquet")
    sm_df = pd.read_parquet(HIST_PROC_DIR / "security_master.parquet")
    px_df = pd.read_parquet(HIST_PROC_DIR / "daily_prices.parquet")
    cal_dates = sorted(pd.to_datetime(cal_df["date"]).dt.date.unique().tolist())

    px_d = pd.to_datetime(px_df["date"]).dt.date
    sub_px = px_df[(px_d >= date(2023, 1, 1)) & (px_d <= date(2024, 6, 28))].copy()
    # Normalize available_at to ns precision to isolate AUD-2A2-002 from AUD-2A2-001
    sub_px["available_at"] = pd.to_datetime(sub_px["available_at"], utc=True).astype(
        "datetime64[ns, UTC]"
    )
    cfg = HistoricalUniverseConfig()
    base = build_historical_universe(sub_px, cal_dates, sm_df, cfg, target_months=["2024-06"])
    assert "6446" in set(base.membership_df["symbol"])

    # Add future revision rows (available_at = 2024-07-05) for 200 historical 6446 dates
    rev_6446 = (
        sub_px[
            (sub_px["symbol"] == "6446")
            & (pd.to_datetime(sub_px["date"]).dt.date < date(2024, 1, 25))
        ]
        .head(200)
        .copy()
    )
    rev_6446["available_at"] = pd.Timestamp(
        datetime(2024, 7, 5, 18, 0, tzinfo=TAIPEI_TZ)
    ).tz_convert("UTC")

    mutated = build_historical_universe(
        pd.concat([sub_px, rev_6446], ignore_index=True),
        cal_dates,
        sm_df,
        cfg,
        target_months=["2024-06"],
    )
    assert "6446" in set(mutated.membership_df["symbol"]), (
        "Future revisions (2024-07-05) erased 200 historical sessions of 6446 in sym_ev_index "
        "and wrongly evicted 6446 from the 2024-06 universe!"
    )


def test_audit_2a2_003_coverage_summary_double_counts_suspended_in_window() -> None:
    """AUDIT-EXP002A2-003 (P2): monthly_universe_summary.csv must satisfy mutual exclusivity."""
    _require_stage_a()
    summary = pd.read_csv(HIST_OUT_DIR / "monthly_universe_summary.csv")
    excl_cols = [
        "selected_constituents",
        "excluded_etfs",
        "excluded_preferred_shares",
        "excluded_non_equity_products",
        "excluded_delisted",
        "excluded_out_of_scope_market",
        "excluded_insufficient_listing_history",
        "excluded_unknown_listing_age",
        "excluded_insufficient_price_history",
        "excluded_suspended_in_window",
        "excluded_suspended_on_selection_date",
        "excluded_insufficient_traded_sessions",
        "excluded_missing_turnover",
        "excluded_price_threshold",
        "excluded_liquidity_threshold",
        "excluded_rank_cutoff",
    ]
    diff = summary[excl_cols].sum(axis=1) - summary["total_observed_securities"]
    assert (diff == 0).all(), (
        f"Mutual exclusivity violated in {(diff != 0).sum()}/84 months: "
        f"max excess={int(diff.max())} (double-counted excluded_suspended_in_window)"
    )


def test_audit_2a2_004_stage_b_plan_union_row_count_matches_actual_stage_a_data() -> None:
    """AUDIT-EXP002A2-004 (P3): Stage B plan dynamically matches exact Stage A 962-symbol rows.

    Fixed reference CSV read to pass ``dtype={'symbol': str}`` so benchmark ``'0050'``
    retains its leading zeros (961 constituents = 1,987,284 rows + '0050' = 2,189 rows
    = 1,989,473 exact Stage A rows).
    """
    _require_stage_a()
    px_df = pd.read_parquet(HIST_PROC_DIR / "daily_prices.parquet")
    union_df = pd.read_csv(HIST_OUT_DIR / "historical_constituent_union.csv", dtype={"symbol": str})
    est = json.loads((HIST_OUT_DIR / "resource_estimate.json").read_text(encoding="utf-8"))

    px_syms = px_df["symbol"].astype(str).str.strip()
    union_syms = set(union_df["symbol"].astype(str).str.strip())
    non_bm_syms = set(union_df.loc[~union_df["is_benchmark"], "symbol"].astype(str).str.strip())
    bm_syms = set(union_df.loc[union_df["is_benchmark"], "symbol"].astype(str).str.strip())

    # Leading-zero preservation invariants
    assert bm_syms == {"0050"}
    assert "0050" in union_syms
    assert "50" not in union_syms
    assert len(non_bm_syms) == 961
    assert len(union_syms) == 962

    rows_961 = int(px_syms.isin(non_bm_syms).sum())
    rows_0050 = int((px_syms == "0050").sum())
    actual_rows = int(px_syms.isin(union_syms).sum())
    assert rows_961 == 1_987_284
    assert rows_0050 == 2_189
    assert actual_rows == 1_989_473
    assert rows_961 + rows_0050 == actual_rows

    planned_rows = int(
        est["extrapolated_stage_b_and_horizon_estimates"]["expected_observations"][
            "stage_b_union_total_return_rows"
        ]
    )
    assert actual_rows == planned_rows


def test_audit_2a2_004_leading_zero_symbol_regression_across_csv_artifacts() -> None:
    """Leading-zero regression: every symbol with leading zeros must survive string CSV load."""
    _require_stage_a()
    union_df = pd.read_csv(HIST_OUT_DIR / "historical_constituent_union.csv", dtype={"symbol": str})
    assert union_df["symbol"].dtype in (object, "string", "str")
    assert "0050" in set(union_df["symbol"])

    # Confirm default numeric inference without dtype=str WOULD corrupt '0050' -> 50
    corrupted = pd.read_csv(HIST_OUT_DIR / "historical_constituent_union.csv")
    assert "0050" not in set(corrupted["symbol"].astype(str))

    # Verify Stage A parquet retains all 433 leading-zero symbols (ETFs/REITs/ETNs) as strings
    px_df = pd.read_parquet(HIST_PROC_DIR / "daily_prices.parquet", columns=["symbol"])
    lz_syms = {s for s in px_df["symbol"].astype(str).unique() if s.startswith("0")}
    assert "0050" in lz_syms
    assert len(lz_syms) >= 400


def test_audit_2a2_005_long_suspension_name_bridging_risks_and_twse_name_backfill() -> None:
    """Independent audit of AUDIT-EXP002A2-005 name-based bridging limitations.

    Documents two structural limitations verified on Stage A data:
    1. TWSE MI_INDEX retrofits current names onto historical dates (0/1,442 TWSE symbols
       have >1 distinct name across 2017-2025, e.g. 2887 shows '台新新光金' on 2017-01-03!),
       so TWSE name equality across a long gap is NOT true PIT issuer identity evidence.
    2. Identical name across two distinct issuers without an official predecessor delisting
       record would be falsely bridged if 60 < gap <= 250, while a genuine same-issuer
       rename during a long halt (e.g., 3073 凱柏實業 -> 天方能源) is broken.
    """
    _require_stage_a()
    px_df = pd.read_parquet(
        HIST_PROC_DIR / "daily_prices.parquet", columns=["date", "symbol", "market", "name"]
    )

    # 1. Empirical proof that TWSE MI_INDEX daily_prices.name is NOT point-in-time
    twse_multi_name = int(
        (px_df[px_df["market"] == "TWSE"].groupby("symbol")["name"].nunique() > 1).sum()
    )
    tpex_multi_name = int(
        (px_df[px_df["market"] == "TPEX"].groupby("symbol")["name"].nunique() > 1).sum()
    )
    assert twse_multi_name == 0, "Expected TWSE MI_INDEX to backfill latest issuer names"
    assert tpex_multi_name > 50, "Expected TPEx dailyQuotes to preserve historical names"

    # Specifically, 2887 shows post-2025-07-24 merger name '台新新光金' on 2017-01-03!
    r2887_2017 = px_df[
        (px_df["symbol"] == "2887") & (pd.to_datetime(px_df["date"]).dt.date == date(2017, 1, 3))
    ].iloc[0]
    assert str(r2887_2017["name"]).strip() == "台新新光金"

    # 2. Synthetic boundary check: same-name distinct issuer with gap=120 & missing delisting_date
    pos = pd.Series(list(range(0, 260)) + list(range(380, 410))).to_numpy(dtype="int64")
    same_names = pd.Series(["同名公司"] * len(pos)).to_numpy(dtype=object)
    cnt, _, had_break, bridged = _compute_continuous_evidence_sessions_with_diag(
        pos,
        sel_pos_exclusive=410,
        min_allowed_cal_pos=0,
        max_gap_sessions=60,
        names=same_names,
        same_issuer_max_halt_gap_sessions=250,
    )
    assert bridged is True and had_break is False and cnt == 290

    # 3. Synthetic boundary check: same-issuer rename during 120-day halt breaks continuity
    ren_names = pd.Series(["舊名公司"] * 260 + ["新名公司"] * 30).to_numpy(dtype=object)
    cnt_r, _, had_break_r, bridged_r = _compute_continuous_evidence_sessions_with_diag(
        pos,
        sel_pos_exclusive=410,
        min_allowed_cal_pos=0,
        max_gap_sessions=60,
        names=ren_names,
        same_issuer_max_halt_gap_sessions=250,
    )
    assert bridged_r is False and had_break_r is True and cnt_r == 30
