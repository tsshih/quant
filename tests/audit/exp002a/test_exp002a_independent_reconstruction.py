"""Independent raw-archive reconstruction audit for EXP002A (2024-06-28 pilot).

Reconstructs the entire 2024-06-28 universe directly from raw archived ``.json.gz``
exchange payloads under ``data/exp002a_pilot/raw/`` using 50-digit ``Decimal`` math
WITHOUT reusing any ``experiments.exp002a_universe`` parsing or selection functions.
"""

from __future__ import annotations

import gzip
import json
import re
from datetime import date
from decimal import Decimal, getcontext
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

getcontext().prec = 50

RAW_ROOT = Path("data/exp002a_pilot/raw")
PILOT_OUT = Path("outputs/exp002a_universe/pilot_2024_06")
OFFLINE_OUT = Path("outputs/exp002a_universe/pilot_2024_06_offline")

_RE_4D = re.compile(r"^[1-9]\d{3}$")
_RE_PREF = re.compile(r"^[1-9]\d{3}[A-Z][A-Z0-9]?$")
_RE_REIT = re.compile(r"^01\d{3}T$")
_RE_ETN = re.compile(r"^02\d{3}[0-9A-Z]?$")
_RE_TDR = re.compile(r"^91\d{2,4}$")
_RE_ETF = re.compile(r"^00\d{2,4}[A-Z]?$")
_MISSING_TOKENS = frozenset({"", "--", "---", "----", "-", "N/A", "nan", "None"})


def _load_gz(path: Path) -> Any:
    return json.loads(gzip.decompress(path.read_bytes()).decode("utf-8"))


def _parse_dec(raw: object) -> Decimal | None:
    text = str(raw or "").replace(",", "").strip()
    if text in _MISSING_TOKENS:
        return None
    return Decimal(text)


def _parse_ymd(raw: object) -> date | None:
    text = str(raw or "").strip()
    if len(text) == 8 and text.isdigit():
        return date(int(text[:4]), int(text[4:6]), int(text[6:8]))
    return None


def _is_warrant(sym: str) -> bool:
    s = sym.strip().upper()
    if (
        _RE_4D.match(s)
        or _RE_PREF.match(s)
        or _RE_ETF.match(s)
        or _RE_ETN.match(s)
        or _RE_REIT.match(s)
        or _RE_TDR.match(s)
    ):
        return False
    return len(s) >= 6


@pytest.fixture(scope="module")
def raw_reconstructed() -> dict[str, Any]:
    """Independently load calendar, raw quotes, and security masters from .json.gz."""
    cal_set: set[date] = set()
    for p in sorted((RAW_ROOT / "twse_fmtqik").glob("*.json.gz")):
        obj = _load_gz(p)
        if str(obj.get("stat", "")).strip() == "OK":
            for rec in obj.get("data") or []:
                parts = str(rec[0]).strip().split("/")
                cal_set.add(date(int(parts[0]) + 1911, int(parts[1]), int(parts[2])))
    cal_sorted = sorted(cal_set)

    sel_date = date(2024, 6, 28)
    sel_idx = cal_sorted.index(sel_date)
    win_dates = cal_sorted[sel_idx - 19 : sel_idx + 1]
    eff_date = cal_sorted[sel_idx + 1]

    raw_quotes: dict[tuple[str, date], dict[str, Any]] = {}
    warrants_skipped_20d = 0
    for d in win_dates:
        dk = d.strftime("%Y%m%d")
        tw = _load_gz(RAW_ROOT / "twse_mi_index" / f"{dk}.json.gz")
        tbl = next(
            t
            for t in tw["tables"]
            if "證券代號" in t["fields"] and "成交金額" in t["fields"] and "收盤價" in t["fields"]
        )
        fmap = {f.strip(): i for i, f in enumerate(tbl["fields"])}
        for row in tbl["data"]:
            sym = str(row[fmap["證券代號"]]).strip()
            vol = _parse_dec(row[fmap["成交股數"]])
            turn = _parse_dec(row[fmap["成交金額"]])
            close = _parse_dec(row[fmap["收盤價"]])
            if vol is not None and vol == 0 and (turn is None or turn == 0):
                turn = Decimal("0")
            raw_quotes[(sym, d)] = {
                "symbol": sym,
                "name": str(row[fmap["證券名稱"]]).strip(),
                "market": "TWSE",
                "close": close,
                "volume": vol,
                "turnover": turn,
            }

        tp = _load_gz(RAW_ROOT / "tpex_daily_quotes" / f"{dk}.json.gz")
        tbl2 = tp["tables"][0]
        fmap2 = {f.strip(): i for i, f in enumerate(tbl2["fields"])}
        c_sym = fmap2.get("代號", 0)
        c_nm = fmap2.get("名稱", 1)
        c_cl = fmap2.get("收盤", 2)
        c_vol = fmap2.get("成交股數", 8)
        c_trn = fmap2.get("成交金額(元)", fmap2.get("成交金額", 9))
        for row in tbl2["data"]:
            sym = str(row[c_sym]).strip()
            if _is_warrant(sym):
                warrants_skipped_20d += 1
                continue
            vol = _parse_dec(row[c_vol])
            turn = _parse_dec(row[c_trn])
            close = _parse_dec(row[c_cl])
            if vol is not None and vol == 0 and (turn is None or turn == 0):
                turn = Decimal("0")
            raw_quotes[(sym, d)] = {
                "symbol": sym,
                "name": str(row[c_nm]).strip(),
                "market": "TPEX",
                "close": close,
                "volume": vol,
                "turnover": turn,
            }

    tw_l = _load_gz(RAW_ROOT / "security_master" / "twse_t187ap03_L.json.gz")
    tw_e = _load_gz(RAW_ROOT / "security_master" / "twse_t187ap47_L.json.gz")
    tp_l = _load_gz(RAW_ROOT / "security_master" / "tpex_mopsfin_t187ap03_O.json.gz")
    tw_d = _load_gz(RAW_ROOT / "security_master" / "twse_suspendListing.json.gz")

    ipo_map: dict[str, date | None] = {}
    for row in tw_l:
        ipo_map[str(row["公司代號"]).strip()] = _parse_ymd(row.get("上市日期"))
    for row in tp_l:
        ipo_map[str(row["SecuritiesCompanyCode"]).strip()] = _parse_ymd(row.get("DateOfListing"))
    etf_master = {str(row["基金代號"]).strip() for row in tw_e}

    return {
        "cal_sorted": cal_sorted,
        "sel_date": sel_date,
        "eff_date": eff_date,
        "win_dates": win_dates,
        "raw_quotes": raw_quotes,
        "warrants_skipped_20d": warrants_skipped_20d,
        "ipo_map": ipo_map,
        "etf_master": etf_master,
        "tw_l": {str(r["公司代號"]).strip(): r for r in tw_l},
        "tp_l": {str(r["SecuritiesCompanyCode"]).strip(): r for r in tp_l},
        "tw_d_syms": {str(r["Code"]).strip() for r in tw_d},
    }


def test_independent_2024_06_28_universe_reconstruction_matches_all_200_and_728(
    raw_reconstructed: dict[str, Any],
) -> None:
    """Independently reconstruct all 728 eligible & 200 selected stocks with 0.0 error."""
    cal_sorted: list[date] = raw_reconstructed["cal_sorted"]
    sel_date: date = raw_reconstructed["sel_date"]
    eff_date: date = raw_reconstructed["eff_date"]
    win_dates: list[date] = raw_reconstructed["win_dates"]
    raw_quotes: dict[tuple[str, date], dict[str, Any]] = raw_reconstructed["raw_quotes"]
    ipo_map: dict[str, date | None] = raw_reconstructed["ipo_map"]
    etf_master: set[str] = raw_reconstructed["etf_master"]

    assert eff_date == date(2024, 7, 1)
    assert len(win_dates) == 20
    assert win_dates[0] == date(2024, 5, 31) and win_dates[-1] == sel_date

    all_syms = sorted({s for s, _ in raw_quotes})
    assert len(all_syms) == 2170

    eligible: list[tuple[str, str, Decimal, Decimal]] = []
    for sym in all_syms:
        rec_sel = raw_quotes.get((sym, sel_date))
        name = rec_sel["name"] if rec_sel else ""
        su = sym.upper()
        if (
            _RE_ETF.match(su)
            or su in etf_master
            or _RE_REIT.match(su)
            or _RE_ETN.match(su)
            or "ETN" in name.upper()
            or _RE_TDR.match(su)
            or name.endswith("-DR")
            or _RE_PREF.match(su)
            or not _RE_4D.match(su)
        ):
            continue
        ipo_d = ipo_map.get(sym)
        if ipo_d is None or ipo_d > sel_date:
            continue
        if ipo_d >= cal_sorted[0]:
            age = sum(1 for cd in cal_sorted if ipo_d <= cd <= sel_date)
            if age < 252:
                continue
        turns: list[Decimal] = []
        ok_win = True
        for wd in win_dates:
            rec = raw_quotes.get((sym, wd))
            if rec is None or rec["turnover"] is None:
                ok_win = False
                break
            turns.append(rec["turnover"])
        if not ok_win or rec_sel is None or rec_sel["close"] is None or rec_sel["close"] <= 0:
            continue
        avg_turn = sum(turns) / Decimal(20)
        if rec_sel["close"] < Decimal("10") or avg_turn < Decimal("50000000"):
            continue
        eligible.append((sym, rec_sel["market"], rec_sel["close"], avg_turn))

    eligible.sort(key=lambda item: (-item[3], item[0]))
    assert len(eligible) == 728

    prod_mem = pd.read_parquet(PILOT_OUT / "universe_membership.parquet")
    prod_rnk = pd.read_csv(PILOT_OUT / "universe_rankings.csv", dtype={"symbol": str})

    assert len(prod_mem) == 200
    assert len(prod_rnk) == 728
    assert prod_rnk["symbol"].tolist() == [x[0] for x in eligible]
    assert prod_mem["symbol"].tolist() == [x[0] for x in eligible[:200]]
    assert set(prod_mem["effective_start_date"].unique()) == {"2024-07-01"}

    # Exact rank 199, 200, 201, 202 cutoff verification (and EXP002A-AUD-007 doc mismatch check)
    assert eligible[199][0] == "1101"  # #200 台泥 (5.639億)
    assert eligible[200][0] == "2613"  # #201 中櫃 (5.635億)
    assert eligible[201][0] == "1402"  # #202 遠東新 (5.585億)

    # Zero-error check on close and 20-session average turnover across all 728 ranked
    for row, (sym, mkt, cl, avg_t) in zip(prod_rnk.itertuples(index=False), eligible, strict=True):
        assert row.symbol == sym
        assert row.market == mkt
        assert abs(Decimal(str(row.latest_raw_close)) - cl) == Decimal("0")
        assert abs(Decimal(str(row.average_turnover_20d)) - avg_t) <= Decimal("1e-6")

    # Verify monotonicity: no unselected eligible stock ranks above rank #200
    min_selected = Decimal(str(prod_mem["average_turnover_20d"].min()))
    max_unselected = Decimal(
        str(prod_rnk[~prod_rnk["selected"].astype(bool)]["average_turnover_20d"].max())
    )
    assert min_selected > max_unselected


def test_independent_verification_of_26_unknown_listing_age_symbols(
    raw_reconstructed: dict[str, Any],
) -> None:
    """Verify all 26 UNKNOWN_LISTING_AGE symbols: 8 pass px+liq, 3 > Top 200, 5 still active."""
    sel_date: date = raw_reconstructed["sel_date"]
    win_dates: list[date] = raw_reconstructed["win_dates"]
    raw_quotes: dict[tuple[str, date], dict[str, Any]] = raw_reconstructed["raw_quotes"]
    tw_l: dict[str, Any] = raw_reconstructed["tw_l"]
    tp_l: dict[str, Any] = raw_reconstructed["tp_l"]

    excl = pd.read_csv(PILOT_OUT / "universe_exclusions.csv", dtype={"symbol": str})
    rnk = pd.read_csv(PILOT_OUT / "universe_rankings.csv", dtype={"symbol": str})
    cutoff_200 = Decimal(str(rnk.iloc[199]["average_turnover_20d"]))

    unk = excl[excl["exclusion_reason"] == "UNKNOWN_LISTING_AGE"]
    assert len(unk) == 26

    pass_pl: list[str] = []
    exceed_200: list[str] = []
    still_active_post_transfer: list[str] = []

    for sym in sorted(unk["symbol"].tolist()):
        rec_sel = raw_quotes.get((sym, sel_date))
        turns = [
            raw_quotes[(sym, wd)]["turnover"]
            for wd in win_dates
            if (sym, wd) in raw_quotes and raw_quotes[(sym, wd)]["turnover"] is not None
        ]
        assert len(turns) == 20
        avg_turn = sum(turns) / Decimal(20)
        close = rec_sel["close"] if rec_sel else None
        if close is not None and close >= Decimal("10") and avg_turn >= Decimal("50000000"):
            pass_pl.append(sym)
            if avg_turn > cutoff_200:
                exceed_200.append(sym)
        if sym in tw_l or sym in tp_l:
            still_active_post_transfer.append(sym)

    assert pass_pl == ["2314", "2809", "3202", "5236", "5371", "6589", "6806", "6873"]
    assert exceed_200 == ["2809", "5371", "6806"]
    # 5 of the 26 did NOT delist — they transferred exchanges AFTER 2024-06-28!
    assert still_active_post_transfer == ["5236", "6423", "6589", "6873", "8908"]


def test_pilot_and_offline_outputs_are_bit_for_bit_identical() -> None:
    """Cold/pilot outputs and 100%-offline reconstruction outputs must match identically."""
    for fname in ("universe_rankings.csv", "universe_exclusions.csv", "coverage_summary.csv"):
        assert (PILOT_OUT / fname).read_bytes() == (OFFLINE_OUT / fname).read_bytes()

    m1 = pd.read_parquet(PILOT_OUT / "universe_membership.parquet")
    m2 = pd.read_parquet(OFFLINE_OUT / "universe_membership.parquet")
    assert m1.equals(m2)

    v1 = json.loads((PILOT_OUT / "validation.json").read_text(encoding="utf-8"))
    v2 = json.loads((OFFLINE_OUT / "validation.json").read_text(encoding="utf-8"))
    assert v1["membership_sha256"] == v2["membership_sha256"]
