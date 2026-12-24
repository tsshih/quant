"""Market-wide Taiwan exchange data acquisition, raw archiving, and normalization.

Uses official exchange market-wide endpoints (TWSE ``MI_INDEX``, TPEx ``dailyQuotes``,
TWSE ``FMTQIK``, and TWSE/TPEx OpenAPI security masters) to avoid symbol-by-symbol
daily queries and preserve survivorship-free historical market membership.
"""

from __future__ import annotations

import contextlib
import gzip
import hashlib
import json
import re
import threading
import time
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime
from datetime import time as dt_time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import numpy as np
import pandas as pd

from twquant.data.corporate_actions import parse_tw_par_value
from twquant.data.providers import (
    HttpClient,
    UrllibHttpClient,
    parse_compact_gregorian_date,
    parse_roc_date,
)
from twquant.data.schemas import TradingStatus
from twquant.domain import MARKET_CLOSE_TIME, TAIPEI_TZ

MARKET_OPEN_TIME = dt_time(9, 0)
MAX_AUTHORIZED_STAGE_A_DATE = date(2025, 12, 31)

TWSE_MI_INDEX_URL = "https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX"
TWSE_FMTQIK_URL = "https://www.twse.com.tw/exchangeReport/FMTQIK"
TWSE_LISTED_INFO_URL = "https://openapi.twse.com.tw/v1/opendata/t187ap03_L"
TWSE_ETF_INFO_URL = "https://openapi.twse.com.tw/v1/opendata/t187ap47_L"
TWSE_DELISTED_URL = "https://openapi.twse.com.tw/v1/company/suspendListingCsvAndHtml"
TPEX_DAILY_QUOTES_URL = "https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes"
TPEX_LISTED_INFO_URL = "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O"
FINMIND_DATA_URL = "https://api.finmindtrade.com/api/v4/data"

# TWSE / TPEx industry code mapping for official t187ap03_L / mopsfin_t187ap03_O
TW_INDUSTRY_CODE_MAP: dict[str, str] = {
    "01": "水泥工業",
    "02": "食品工業",
    "03": "塑膠工業",
    "04": "紡織纖維",
    "05": "電機機械",
    "06": "電器電纜",
    "07": "化學生技醫療",
    "08": "玻璃陶瓷",
    "09": "造紙工業",
    "10": "鋼鐵工業",
    "11": "橡膠工業",
    "12": "汽車工業",
    "13": "電子工業",
    "14": "建材營造",
    "15": "航運業",
    "16": "觀光餐旅",
    "17": "金融保險業",
    "18": "貿易百貨",
    "19": "綜合",
    "20": "其他業",
    "21": "化學工業",
    "22": "生技醫療業",
    "23": "油電燃氣業",
    "24": "半導體業",
    "25": "電腦及週邊設備業",
    "26": "光電業",
    "27": "通信網路業",
    "28": "電子零組件業",
    "29": "電子通路業",
    "30": "資訊服務業",
    "31": "其他電子業",
    "32": "文化創意業",
    "33": "農業科技業",
    "34": "電子商務業",
    "35": "綠能環保",
    "36": "數位雲端",
    "37": "運動休閒",
    "38": "居家生活",
    "80": "管理股票",
    "91": "存託憑證",
}

# Canonicalize FinMind / historical label variants to official TWSE/TPEx names
INDUSTRY_ALIAS_MAP: dict[str, str] = {
    "金融保險": "金融保險業",
    "金融業": "金融保險業",
    "其他": "其他業",
    "其他電子類": "其他電子業",
    "居家生活類": "居家生活",
    "數位雲端類": "數位雲端",
    "綠能環保類": "綠能環保",
    "運動休閒類": "運動休閒",
    "電子通路類": "電子通路業",
    "觀光事業": "觀光餐旅",
    "農業科技": "農業科技業",
    "上櫃ETF": "ETF",
    "上櫃指數股票型基金(ETF)": "ETF",
    "指數投資證券(ETN)": "ETN",
    "創新版股票": "創新板股票",
}

_RE_4DIGIT_COMMON = re.compile(r"^[1-9]\d{3}$")
_RE_PREFERRED = re.compile(r"^[1-9]\d{3}[A-Z][A-Z0-9]?$")
_RE_REIT = re.compile(r"^01\d{3}T$")
_RE_ETN = re.compile(r"^02\d{3}[0-9A-Z]?$")
_RE_TDR = re.compile(r"^91\d{2,4}$")
_RE_ETF = re.compile(r"^00\d{2,4}[A-Z]?$")
_RE_WARRANT_6 = re.compile(r"^[03-8]\d{4}[0-9A-Z]$")

_MISSING_PRICE_TOKENS = frozenset({"", "--", "---", "----", "-", "N/A", "nan", "None"})

# Documented official empty-response indicators (valid non-trading days, NOT API failures)
_TWSE_EMPTY_STATS = (
    "很抱歉，沒有符合條件的資料",  # noqa: RUF001
    "查詢日期大於今日",
    "查詢日期小於",
    "沒有符合條件",
)


class CacheIntegrityError(RuntimeError):
    """Raised when a cached raw payload fails gzip, JSON, SHA-256, or schema verification."""


class ResponseValidationError(RuntimeError):
    """Raised when a provider response is HTML, malformed, truncated, or violates schema."""


def _parse_tw_float(raw: Any) -> float:
    if raw is None:
        return float("nan")
    text = str(raw).replace(",", "").strip()
    if text in _MISSING_PRICE_TOKENS:
        return float("nan")
    try:
        val = float(text)
    except ValueError:
        return float("nan")
    return val if np.isfinite(val) else float("nan")


def _parse_tw_int_or_nan(raw: Any) -> float:
    val = _parse_tw_float(raw)
    if np.isnan(val):
        return float("nan")
    return val


def normalize_industry_label(raw: Any) -> str:
    """Normalize TWSE/TPEx industry codes and FinMind label aliases deterministically."""
    text = str(raw or "").strip()
    if not text or text.lower() == "nan":
        return "UNKNOWN"
    mapped = TW_INDUSTRY_CODE_MAP.get(text, text)
    return INDUSTRY_ALIAS_MAP.get(mapped, mapped)


def validate_raw_payload(category: str, payload: Any) -> str:
    """Validate decoded JSON payload schema and reject HTML/error responses.

    Returns ``"OK"`` for valid non-empty data responses or ``"EMPTY_VALID"`` for
    documented valid empty responses (e.g. non-trading holidays). Raises
    ``ResponseValidationError`` otherwise.
    """
    if isinstance(payload, str):
        head = payload.lstrip()[:64].lower()
        if head.startswith(("<!doctype", "<html", "<head", "<body", "<script")):
            raise ResponseValidationError(
                f"Category {category!r} returned HTML page instead of JSON"
            )
        raise ResponseValidationError(
            f"Category {category!r} returned raw string instead of JSON object/array"
        )

    if category == "security_master":
        if isinstance(payload, list):
            return "OK" if payload else "EMPTY_VALID"
        if isinstance(payload, Mapping) and "data" in payload:
            msg = str(payload.get("msg", "")).lower()
            if payload.get("status") not in (None, 200, "200") and "success" not in msg:
                raise ResponseValidationError(
                    f"FinMind security_master returned unexpected status={payload.get('status')!r}"
                )
            data = payload.get("data")
            if isinstance(data, list):
                return "OK" if data else "EMPTY_VALID"
        raise ResponseValidationError(
            f"Invalid security_master payload schema (type={type(payload).__name__})"
        )

    if not isinstance(payload, Mapping):
        raise ResponseValidationError(
            f"Category {category!r} expected JSON object, got {type(payload).__name__}"
        )

    stat = str(payload.get("stat", "")).strip()
    stat_lower = stat.lower()

    if category == "twse_fmtqik":
        if stat == "OK":
            data = payload.get("data")
            if not isinstance(data, list):
                raise ResponseValidationError("twse_fmtqik missing list 'data' field")
            return "OK" if data else "EMPTY_VALID"
        if any(tok in stat for tok in _TWSE_EMPTY_STATS):
            return "EMPTY_VALID"
        raise ResponseValidationError(f"twse_fmtqik unexpected stat={stat!r}")

    if category == "twse_mi_index":
        if stat == "OK":
            tables = payload.get("tables")
            if not isinstance(tables, list):
                raise ResponseValidationError("twse_mi_index missing list 'tables' field")
            for tbl in tables:
                if isinstance(tbl, Mapping):
                    fields = [str(f).strip() for f in (tbl.get("fields") or [])]
                    if "證券代號" in fields and "成交金額" in fields and "收盤價" in fields:
                        rows = tbl.get("data") or []
                        return "OK" if rows else "EMPTY_VALID"
            # stat == OK with tables list but no daily quote table (rare holiday/restructure)
            return "EMPTY_VALID"
        if any(tok in stat for tok in _TWSE_EMPTY_STATS):
            return "EMPTY_VALID"
        raise ResponseValidationError(f"twse_mi_index unexpected stat={stat!r}")

    if category == "tpex_daily_quotes":
        if stat_lower == "ok":
            tables = payload.get("tables")
            if not isinstance(tables, list):
                raise ResponseValidationError("tpex_daily_quotes missing list 'tables' field")
            if not tables:
                return "EMPTY_VALID"
            t0 = tables[0]
            if not isinstance(t0, Mapping):
                raise ResponseValidationError("tpex_daily_quotes tables[0] is not an object")
            rows = t0.get("data")
            if not isinstance(rows, list):
                raise ResponseValidationError("tpex_daily_quotes missing list 'data' field")
            return "OK" if rows else "EMPTY_VALID"
        if any(tok in stat for tok in _TWSE_EMPTY_STATS) or "no data" in stat_lower:
            return "EMPTY_VALID"
        raise ResponseValidationError(f"tpex_daily_quotes unexpected stat={stat!r}")

    return "OK"


def classify_security_type_strict(
    symbol: str,
    name: str = "",
    *,
    master_security_type: str | None = None,
) -> str:
    """Deterministic Taiwan security classifier preventing non-common-stock leakage.

    Categories returned:
    - ``common_stock``
    - ``etf``
    - ``preferred_stock``
    - ``etn``
    - ``reit``
    - ``tdr``
    - ``warrant``
    - ``other_non_equity``
    """
    sym = str(symbol).strip().upper()
    nm = str(name or "").strip()
    mtype = str(master_security_type or "").strip().lower()

    if not sym:
        return "other_non_equity"

    # Explicit structural symbol rules take precedence over noisy vendor categories
    if _RE_ETF.match(sym) or mtype == "etf":
        return "etf"
    if _RE_REIT.match(sym):
        return "reit"
    if _RE_ETN.match(sym) or "ETN" in nm.upper():
        return "etn"
    if _RE_TDR.match(sym) or nm.endswith("-DR") or mtype == "dr":
        return "tdr"
    if _RE_PREFERRED.match(sym) or mtype == "preferred_stock":
        return "preferred_stock"
    if nm.endswith("特") and not _RE_4DIGIT_COMMON.match(sym):
        return "preferred_stock"
    if len(sym) == 6 and _RE_WARRANT_6.match(sym):
        return "warrant"
    if mtype == "warrant":
        return "warrant"
    if _RE_4DIGIT_COMMON.match(sym):
        if mtype in ("", "unknown", "common_stock"):
            return "common_stock"
        return mtype
    if mtype == "common_stock":
        # Non-4-digit symbol tagged common_stock is treated cautiously as non-equity
        return "other_non_equity"
    return "other_non_equity"


def is_warrant_symbol(symbol: str) -> bool:
    """Fast check for Taiwan exchange warrant/structured-note codes."""
    sym = str(symbol).strip().upper()
    if _RE_4DIGIT_COMMON.match(sym) or _RE_PREFERRED.match(sym):
        return False
    if _RE_ETF.match(sym) or _RE_ETN.match(sym) or _RE_REIT.match(sym) or _RE_TDR.match(sym):
        return False
    return len(sym) >= 6


def _classify_tape_status(
    *,
    vol: float,
    turnover: float,
    close: float,
    has_book_cols: bool,
    last_bid: float,
    last_ask: float,
) -> tuple[str, bool, float, str]:
    """Classify daily quote status using exchange tape volume, close, and order-book quotes.

    Empirically verified against TWSE/TPEx tapes (2024-06-05 & 2024-06-28):
    - Material-info trading halts cancel all orders: ``vol == 0``, ``turnover == 0``,
      ``close == NaN``, and BOTH ``last_bid_price`` and ``last_ask_price`` are missing or ``<= 0``.
    - Illiquid ``NO_TRADE`` sessions have ``vol == 0``, ``turnover == 0``, ``close == NaN``,
      with active bid/ask quotes (``> 0``) on the limit-order book.
    - Odd-lot-only sessions have ``vol > 0`` and ``close == NaN`` -> ``UNKNOWN``.
    """
    if np.isfinite(vol) and vol == 0.0 and (np.isnan(turnover) or turnover == 0.0):
        norm_turn = 0.0
        no_bid = np.isnan(last_bid) or last_bid <= 0.0
        no_ask = np.isnan(last_ask) or last_ask <= 0.0
        if has_book_cols and np.isnan(close) and no_bid and no_ask:
            return (
                TradingStatus.SUSPENDED.value,
                True,
                norm_turn,
                "EXCHANGE_TAPE_HALT_NO_BOOK",
            )
        evidence = (
            "EXCHANGE_TAPE_ZERO_VOLUME_WITH_BOOK"
            if has_book_cols
            else "EXCHANGE_TAPE_ZERO_VOLUME_NO_BOOK_COLS"
        )
        return TradingStatus.NO_TRADE.value, False, norm_turn, evidence

    if np.isfinite(close) and close > 0.0:
        return TradingStatus.TRADING.value, False, turnover, "EXCHANGE_TAPE_TRADING"

    return TradingStatus.UNKNOWN.value, False, turnover, "EXCHANGE_TAPE_VOLUME_WITHOUT_CLOSE"


def parse_twse_mi_index_payload(
    payload: Mapping[str, Any],
    trading_date: date,
) -> tuple[pd.DataFrame, dict[str, int]]:
    """Parse TWSE ``MI_INDEX?type=ALLBUT0999`` JSON into normalized daily quote rows.

    Distinguishes:
    - ``TRADING`` (valid closing price ``> 0``)
    - ``SUSPENDED`` (``vol == 0``, ``turnover == 0``, ``close == NaN``, no bid/ask book)
    - ``NO_TRADE`` (``vol == 0``, ``turnover == 0`` with active quotes or without book cols)
    - ``UNKNOWN`` (e.g. odd-lot-only volume with missing board-lot close)
    """
    stat = str(payload.get("stat", "")).strip()
    if stat != "OK":
        return pd.DataFrame(), {"raw_rows": 0, "parsed_rows": 0}

    target_table: Mapping[str, Any] | None = None
    for tbl in payload.get("tables", []) or []:
        fields = [str(f).strip() for f in (tbl.get("fields") or [])]
        if "證券代號" in fields and "成交金額" in fields and "收盤價" in fields:
            target_table = tbl
            break

    if target_table is None:
        return pd.DataFrame(), {"raw_rows": 0, "parsed_rows": 0}

    fields = [str(f).strip() for f in target_table.get("fields", [])]
    idx = {name: i for i, name in enumerate(fields)}
    raw_rows = target_table.get("data") or []
    avail_ts = datetime.combine(trading_date, MARKET_CLOSE_TIME, tzinfo=TAIPEI_TZ)

    col_bid = idx.get("最後揭示買價")
    col_ask = idx.get("最後揭示賣價")
    has_book_cols = col_bid is not None and col_ask is not None

    parsed: list[dict[str, Any]] = []
    for row in raw_rows:
        if len(row) < 9:
            continue
        sym = str(row[idx["證券代號"]]).strip()
        if not sym:
            continue
        name = str(row[idx["證券名稱"]]).strip()
        vol = _parse_tw_int_or_nan(row[idx["成交股數"]])
        tx = _parse_tw_int_or_nan(row[idx["成交筆數"]]) if "成交筆數" in idx else float("nan")
        turnover = _parse_tw_float(row[idx["成交金額"]])
        o = _parse_tw_float(row[idx["開盤價"]])
        h = _parse_tw_float(row[idx["最高價"]])
        low = _parse_tw_float(row[idx["最低價"]])
        c = _parse_tw_float(row[idx["收盤價"]])
        last_bid = (
            _parse_tw_float(row[col_bid])
            if col_bid is not None and col_bid < len(row)
            else float("nan")
        )
        last_ask = (
            _parse_tw_float(row[col_ask])
            if col_ask is not None and col_ask < len(row)
            else float("nan")
        )

        status, is_halted, norm_turn, evidence = _classify_tape_status(
            vol=vol,
            turnover=turnover,
            close=c,
            has_book_cols=has_book_cols,
            last_bid=last_bid,
            last_ask=last_ask,
        )

        parsed.append(
            {
                "date": trading_date,
                "symbol": sym,
                "name": name,
                "market": "TWSE",
                "open": o,
                "high": h,
                "low": low,
                "close": c,
                "volume": vol,
                "turnover": norm_turn,
                "transactions": tx,
                "last_bid_price": last_bid,
                "last_ask_price": last_ask,
                "trading_status": status,
                "trading_status_evidence": evidence,
                "is_halted": is_halted,
                "available_at": avail_ts,
                "source": "twse_mi_index",
            }
        )

    df = pd.DataFrame(parsed)
    return df, {"raw_rows": len(raw_rows), "parsed_rows": len(df)}


def parse_tpex_daily_quotes_payload(
    payload: Mapping[str, Any],
    trading_date: date,
    *,
    exclude_warrants: bool = True,
) -> tuple[pd.DataFrame, dict[str, int]]:
    """Parse TPEx ``dailyQuotes`` JSON into normalized single-share / single-TWD rows.

    Resilient to both historical 17-column (2017-2020) and 19-column (2024-2025)
    schemas by locating columns by header name rather than hard-coded tail positions.
    """
    stat = str(payload.get("stat", "")).strip().lower()
    if stat != "ok":
        return pd.DataFrame(), {"raw_rows": 0, "parsed_rows": 0, "warrant_rows_skipped": 0}

    tables = payload.get("tables") or []
    if not tables:
        return pd.DataFrame(), {"raw_rows": 0, "parsed_rows": 0, "warrant_rows_skipped": 0}

    target_table = tables[0]
    fields = [str(f).strip() for f in (target_table.get("fields") or [])]
    idx = {name: i for i, name in enumerate(fields)}
    raw_rows = target_table.get("data") or []
    avail_ts = datetime.combine(trading_date, MARKET_CLOSE_TIME, tzinfo=TAIPEI_TZ)

    # TPEx dailyQuotes field names (resilient across 17-col 2017-2020 and 19-col 2024-2025)
    col_sym = idx.get("代號", 0)
    col_name = idx.get("名稱", 1)
    col_close = idx.get("收盤", 2)
    col_open = idx.get("開盤", 4)
    col_high = idx.get("最高", 5)
    col_low = idx.get("最低", 6)
    col_vol = idx.get("成交股數", 8)
    col_turn = idx.get("成交金額(元)", idx.get("成交金額", 9))
    col_tx = idx.get("成交筆數", 10)
    col_bid = idx.get("最後買價")
    col_ask = idx.get("最後賣價")
    has_book_cols = col_bid is not None and col_ask is not None

    parsed: list[dict[str, Any]] = []
    warrant_skipped = 0
    for row in raw_rows:
        if len(row) <= max(col_sym, col_close, col_open, col_high, col_low, col_vol, col_turn):
            continue
        sym = str(row[col_sym]).strip()
        if not sym:
            continue
        if exclude_warrants and is_warrant_symbol(sym):
            warrant_skipped += 1
            continue
        name = str(row[col_name]).strip()
        vol = _parse_tw_int_or_nan(row[col_vol])
        turnover = _parse_tw_float(row[col_turn])
        tx = _parse_tw_int_or_nan(row[col_tx]) if col_tx < len(row) else float("nan")
        o = _parse_tw_float(row[col_open])
        h = _parse_tw_float(row[col_high])
        low = _parse_tw_float(row[col_low])
        c = _parse_tw_float(row[col_close])
        last_bid = (
            _parse_tw_float(row[col_bid])
            if col_bid is not None and col_bid < len(row)
            else float("nan")
        )
        last_ask = (
            _parse_tw_float(row[col_ask])
            if col_ask is not None and col_ask < len(row)
            else float("nan")
        )

        status, is_halted, norm_turn, evidence = _classify_tape_status(
            vol=vol,
            turnover=turnover,
            close=c,
            has_book_cols=has_book_cols,
            last_bid=last_bid,
            last_ask=last_ask,
        )

        parsed.append(
            {
                "date": trading_date,
                "symbol": sym,
                "name": name,
                "market": "TPEX",
                "open": o,
                "high": h,
                "low": low,
                "close": c,
                "volume": vol,
                "turnover": norm_turn,
                "transactions": tx,
                "last_bid_price": last_bid,
                "last_ask_price": last_ask,
                "trading_status": status,
                "trading_status_evidence": evidence,
                "is_halted": is_halted,
                "available_at": avail_ts,
                "source": "tpex_daily_quotes",
            }
        )

    df = pd.DataFrame(parsed)
    return df, {
        "raw_rows": len(raw_rows),
        "parsed_rows": len(df),
        "warrant_rows_skipped": warrant_skipped,
    }


def parse_official_security_master_payloads(
    *,
    twse_listed: Sequence[Mapping[str, Any]],
    twse_etf: Sequence[Mapping[str, Any]],
    twse_delisted: Sequence[Mapping[str, Any]],
    tpex_listed: Sequence[Mapping[str, Any]],
    finmind_info: Sequence[Mapping[str, Any]] | None = None,
    fallback_effective_date: date = date(2017, 1, 1),
) -> pd.DataFrame:
    """Build combined historical security master metadata without fabricating IPO dates.

    FinMind ``TaiwanStockInfo`` is used strictly as supplementary industry/name metadata
    for delisted companies absent from current TWSE/TPEx active lists; its ``date`` field
    is NEVER treated as an IPO ``listing_date``.
    """
    fm_industry_by_sym: dict[str, str] = {}
    fm_name_by_sym: dict[str, str] = {}
    if finmind_info:
        for row in finmind_info:
            sym = str(row.get("stock_id", "")).strip()
            if not sym:
                continue
            ind = str(row.get("industry_category", "")).strip()
            if ind and sym not in fm_industry_by_sym:
                fm_industry_by_sym[sym] = ind
            nm = str(row.get("stock_name", "")).strip()
            if nm and sym not in fm_name_by_sym:
                fm_name_by_sym[sym] = nm

    records: dict[tuple[str, str], dict[str, Any]] = {}

    # 1. TWSE active common stocks
    for row in twse_listed:
        sym = str(row.get("公司代號", "")).strip()
        if not sym:
            continue
        ipo = parse_compact_gregorian_date(row.get("上市日期"))
        eff = ipo if ipo is not None else fallback_effective_date
        par = parse_tw_par_value(row.get("普通股每股面額"))
        name = str(row.get("公司簡稱") or row.get("公司名稱") or "").strip()
        records[(sym, "TWSE")] = {
            "symbol": sym,
            "name": name,
            "market": "TWSE",
            "security_type": classify_security_type_strict(
                sym, name, master_security_type="common_stock"
            ),
            "industry": normalize_industry_label(row.get("產業別")),
            "par_value_twd": par,
            "par_value_provenance": "CURRENT_SNAPSHOT" if par is not None else "UNKNOWN",
            "listing_date": ipo,
            "delisting_date": None,
            "effective_date": eff,
            "available_at": datetime.combine(eff, MARKET_OPEN_TIME, tzinfo=TAIPEI_TZ),
            "source": "twse_t187ap03_L",
        }

    # 2. TWSE active ETFs
    for row in twse_etf:
        sym = str(row.get("基金代號", "")).strip()
        if not sym:
            continue
        ipo = parse_compact_gregorian_date(row.get("上市日期"))
        eff = ipo if ipo is not None else fallback_effective_date
        name = str(row.get("基金簡稱") or row.get("基金中文名稱") or "").strip()
        records[(sym, "TWSE")] = {
            "symbol": sym,
            "name": name,
            "market": "TWSE",
            "security_type": "etf",
            "industry": "ETF",
            "par_value_twd": None,
            "par_value_provenance": "UNKNOWN",
            "listing_date": ipo,
            "delisting_date": None,
            "effective_date": eff,
            "available_at": datetime.combine(eff, MARKET_OPEN_TIME, tzinfo=TAIPEI_TZ),
            "source": "twse_t187ap47_L",
        }

    # 3. TWSE delisted companies (preserve listing_date=None — NEVER fabricate!)
    extra_historical_records: list[dict[str, Any]] = []
    for row in twse_delisted:
        sym = str(row.get("Code", "")).strip()
        if not sym:
            continue
        delist = parse_compact_gregorian_date(row.get("DelistingDate"))
        name = str(row.get("Company", "")).strip() or fm_name_by_sym.get(sym, "")
        key = (sym, "TWSE")
        if key in records:
            active_rec = records[key]
            active_ipo = active_rec.get("listing_date")
            # Ticker reuse (old issuer delisted years before a new issuer listed under same code)
            if delist is not None and active_ipo is not None and active_ipo > delist:
                eff = min(fallback_effective_date, delist)
                extra_historical_records.append(
                    {
                        "symbol": sym,
                        "name": name,
                        "market": "TWSE",
                        "security_type": classify_security_type_strict(sym, name),
                        "industry": normalize_industry_label(
                            fm_industry_by_sym.get(sym, "UNKNOWN")
                        ),
                        "par_value_twd": None,
                        "par_value_provenance": "UNKNOWN",
                        "listing_date": None,
                        "delisting_date": delist,
                        "effective_date": eff,
                        "available_at": datetime.combine(eff, MARKET_OPEN_TIME, tzinfo=TAIPEI_TZ),
                        "source": "twse_suspendListing_historical_predecessor",
                    }
                )
            continue
        eff = min(fallback_effective_date, delist) if delist else fallback_effective_date
        ind = normalize_industry_label(fm_industry_by_sym.get(sym, "UNKNOWN"))
        records[key] = {
            "symbol": sym,
            "name": name,
            "market": "TWSE",
            "security_type": classify_security_type_strict(sym, name),
            "industry": ind,
            "par_value_twd": None,
            "par_value_provenance": "UNKNOWN",
            "listing_date": None,
            "delisting_date": delist,
            "effective_date": eff,
            "available_at": datetime.combine(eff, MARKET_OPEN_TIME, tzinfo=TAIPEI_TZ),
            "source": "twse_suspendListing",
        }

    # 4. TPEx active common stocks
    for row in tpex_listed:
        sym = str(row.get("SecuritiesCompanyCode", "")).strip()
        if not sym:
            continue
        ipo = parse_compact_gregorian_date(row.get("DateOfListing"))
        eff = ipo if ipo is not None else fallback_effective_date
        par = parse_tw_par_value(row.get("ParValueOfCommonStock"))
        name = str(row.get("CompanyAbbreviation") or row.get("CompanyName") or "").strip()
        records[(sym, "TPEX")] = {
            "symbol": sym,
            "name": name,
            "market": "TPEX",
            "security_type": classify_security_type_strict(
                sym, name, master_security_type="common_stock"
            ),
            "industry": normalize_industry_label(row.get("SecuritiesIndustryCode")),
            "par_value_twd": par,
            "par_value_provenance": "CURRENT_SNAPSHOT" if par is not None else "UNKNOWN",
            "listing_date": ipo,
            "delisting_date": None,
            "effective_date": eff,
            "available_at": datetime.combine(eff, MARKET_OPEN_TIME, tzinfo=TAIPEI_TZ),
            "source": "tpex_mopsfin_t187ap03_O",
        }

    # 5. Enrich any remaining delisted / historical TPEx symbols known only to FinMind info
    existing_syms = {sym for sym, _ in records}
    if finmind_info:
        for row in finmind_info:
            sym = str(row.get("stock_id", "")).strip()
            if not sym or sym in existing_syms:
                continue
            mkt_raw = str(row.get("type", "")).strip().upper()
            if mkt_raw not in ("TWSE", "TPEX"):
                continue
            name = str(row.get("stock_name", "")).strip()
            ind = normalize_industry_label(row.get("industry_category"))
            sec_type = classify_security_type_strict(sym, name)
            records[(sym, mkt_raw)] = {
                "symbol": sym,
                "name": name,
                "market": mkt_raw,
                "security_type": sec_type,
                "industry": ind,
                "par_value_twd": None,
                "par_value_provenance": "UNKNOWN",
                "listing_date": None,
                "delisting_date": None,
                "effective_date": fallback_effective_date,
                "available_at": datetime.combine(
                    fallback_effective_date, MARKET_OPEN_TIME, tzinfo=TAIPEI_TZ
                ),
                "source": "finmind_info_enrichment",
            }
            existing_syms.add(sym)

    df = pd.DataFrame([*records.values(), *extra_historical_records])
    if not df.empty:
        df = df.sort_values(
            by=["symbol", "effective_date", "market", "source"], kind="mergesort"
        ).reset_index(drop=True)
    return df


def _load_manifest_latest_by_key(manifest_path: Path) -> dict[str, dict[str, Any]]:
    """Load latest manifest metadata per raw snapshot key."""
    latest: dict[str, dict[str, Any]] = {}
    if not manifest_path.exists():
        return latest
    for line in manifest_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        k = obj.get("key")
        if k is not None:
            latest[str(k)] = obj
    return latest


def reconstruct_manifest_telemetry(raw_dir: str | Path) -> dict[str, Any]:
    """Reconstruct exact byte, compression, and latency metrics directly from ``_manifest.jsonl``.

    Never fabricates missing latency or compression ratio values. Returns ``None`` for
    any metric lacking manifest evidence and labels ``measurement_source`` honestly.
    """
    root = Path(raw_dir)
    if not root.exists():
        return {
            "measurement_source": "fallback_defaults",
            "manifest_entries": 0,
            "raw_files_count": 0,
            "raw_bytes_total_manifest": 0,
            "raw_disk_bytes_manifest": 0,
            "raw_gzip_compression_ratio": None,
            "twse_daily_mean_raw_bytes": None,
            "tpex_daily_mean_raw_bytes": None,
            "twse_daily_mean_latency_s": None,
            "tpex_daily_mean_latency_s": None,
            "latency_sample_count": 0,
        }

    latest_entries: list[dict[str, Any]] = []
    for manifest_path in sorted(root.glob("*/_manifest.jsonl")):
        cat_map = _load_manifest_latest_by_key(manifest_path)
        latest_entries.extend(cat_map.values())

    if not latest_entries:
        return {
            "measurement_source": "fallback_defaults",
            "manifest_entries": 0,
            "raw_files_count": 0,
            "raw_bytes_total_manifest": 0,
            "raw_disk_bytes_manifest": 0,
            "raw_gzip_compression_ratio": None,
            "twse_daily_mean_raw_bytes": None,
            "tpex_daily_mean_raw_bytes": None,
            "twse_daily_mean_latency_s": None,
            "tpex_daily_mean_latency_s": None,
            "latency_sample_count": 0,
        }

    raw_bytes_total = sum(int(e.get("raw_bytes") or 0) for e in latest_entries)
    disk_bytes_total = sum(int(e.get("disk_bytes") or 0) for e in latest_entries)
    twse_bytes = [
        int(e["raw_bytes"])
        for e in latest_entries
        if e.get("category") == "twse_mi_index" and e.get("raw_bytes") is not None
    ]
    tpex_bytes = [
        int(e["raw_bytes"])
        for e in latest_entries
        if e.get("category") == "tpex_daily_quotes" and e.get("raw_bytes") is not None
    ]
    twse_lat = [
        float(e["latency_s"])
        for e in latest_entries
        if e.get("category") == "twse_mi_index" and e.get("latency_s") is not None
    ]
    tpex_lat = [
        float(e["latency_s"])
        for e in latest_entries
        if e.get("category") == "tpex_daily_quotes" and e.get("latency_s") is not None
    ]
    twse_disk = [
        int(e["disk_bytes"])
        for e in latest_entries
        if e.get("category") == "twse_mi_index" and e.get("disk_bytes") is not None
    ]
    tpex_disk = [
        int(e["disk_bytes"])
        for e in latest_entries
        if e.get("category") == "tpex_daily_quotes" and e.get("disk_bytes") is not None
    ]
    lat_count = sum(1 for e in latest_entries if e.get("latency_s") is not None)
    gz_ratio = round(disk_bytes_total / raw_bytes_total, 4) if raw_bytes_total > 0 else None
    twse_gz = round(sum(twse_disk) / sum(twse_bytes), 4) if sum(twse_bytes) > 0 else None
    tpex_gz = round(sum(tpex_disk) / sum(tpex_bytes), 4) if sum(tpex_bytes) > 0 else None

    return {
        "measurement_source": "reconstructed_from_raw_manifest",
        "manifest_entries": len(latest_entries),
        "raw_files_count": len(latest_entries),
        "raw_bytes_total_manifest": raw_bytes_total,
        "raw_disk_bytes_manifest": disk_bytes_total,
        "raw_gzip_compression_ratio": gz_ratio,
        "twse_gzip_compression_ratio": twse_gz,
        "tpex_gzip_compression_ratio": tpex_gz,
        "twse_daily_mean_raw_bytes": (round(float(np.mean(twse_bytes)), 1) if twse_bytes else None),
        "tpex_daily_mean_raw_bytes": (round(float(np.mean(tpex_bytes)), 1) if tpex_bytes else None),
        "twse_daily_mean_latency_s": (round(float(np.mean(twse_lat)), 4) if twse_lat else None),
        "tpex_daily_mean_latency_s": (round(float(np.mean(tpex_lat)), 4) if tpex_lat else None),
        "latency_sample_count": lat_count,
    }


@dataclass
class PilotAcquisitionTelemetry:
    """Measured resource telemetry for market-wide acquisition runs."""

    requests_executed: int = 0
    requests_from_cache: int = 0
    requests_retried: int = 0
    requests_failed: int = 0
    corrupt_cache_quarantined: int = 0
    raw_bytes_downloaded: int = 0
    raw_bytes_on_disk: int = 0
    download_wall_seconds: float = 0.0
    twse_daily_bytes: list[int] | None = None
    tpex_daily_bytes: list[int] | None = None
    twse_daily_latencies: list[float] | None = None
    tpex_daily_latencies: list[float] | None = None
    tpex_warrants_skipped_total: int = 0
    request_log: list[dict[str, Any]] | None = None
    failures: list[dict[str, Any]] | None = None

    def __post_init__(self) -> None:
        if self.twse_daily_bytes is None:
            self.twse_daily_bytes = []
        if self.tpex_daily_bytes is None:
            self.tpex_daily_bytes = []
        if self.twse_daily_latencies is None:
            self.twse_daily_latencies = []
        if self.tpex_daily_latencies is None:
            self.tpex_daily_latencies = []
        if self.request_log is None:
            self.request_log = []
        if self.failures is None:
            self.failures = []

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "requests_executed": self.requests_executed,
            "requests_from_cache": self.requests_from_cache,
            "requests_retried": self.requests_retried,
            "requests_failed": self.requests_failed,
            "corrupt_cache_quarantined": self.corrupt_cache_quarantined,
            "raw_bytes_downloaded": self.raw_bytes_downloaded,
            "raw_bytes_on_disk": self.raw_bytes_on_disk,
            "download_wall_seconds": round(self.download_wall_seconds, 4),
            "twse_daily_mean_raw_bytes": (
                round(float(np.mean(self.twse_daily_bytes)), 1) if self.twse_daily_bytes else None
            ),
            "tpex_daily_mean_raw_bytes": (
                round(float(np.mean(self.tpex_daily_bytes)), 1) if self.tpex_daily_bytes else None
            ),
            "twse_daily_mean_latency_s": (
                round(float(np.mean(self.twse_daily_latencies)), 4)
                if self.twse_daily_latencies
                else None
            ),
            "tpex_daily_mean_latency_s": (
                round(float(np.mean(self.tpex_daily_latencies)), 4)
                if self.tpex_daily_latencies
                else None
            ),
            "tpex_warrants_skipped_total": self.tpex_warrants_skipped_total,
        }


class MarketWidePilotStore:
    """Isolated raw + processed store (resumable, SHA-256 verified, per-host throttled)."""

    def __init__(
        self,
        data_dir: str | Path,
        *,
        http_client: HttpClient | None = None,
        max_http_requests: int = 80,
        request_interval_seconds: float = 0.55,
        gzip_raw_snapshots: bool = True,
        verify_cache_sha256: bool = True,
        max_validation_retries: int = 4,
        retry_backoff_base_seconds: float = 1.5,
    ) -> None:
        self.root = Path(data_dir)
        self.raw_dir = self.root / "raw"
        self.processed_dir = self.root / "processed"
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        self.processed_dir.mkdir(parents=True, exist_ok=True)
        self._http = http_client or UrllibHttpClient(
            max_retries=3,
            backoff_base_sec=1.5,
            user_agent="TWQuant-EXP002A-Historical/0.2",
        )
        self.max_http_requests = max_http_requests
        self.request_interval_seconds = request_interval_seconds
        self.gzip_raw_snapshots = gzip_raw_snapshots
        self.verify_cache_sha256 = verify_cache_sha256
        self.max_validation_retries = max_validation_retries
        self.retry_backoff_base_seconds = retry_backoff_base_seconds

        # Per-host post-response rate limiting (EXP002A-AUD-006)
        self._state_lock = threading.Lock()
        self._host_locks: dict[str, threading.Lock] = {}
        self._host_last_resp_end: dict[str, float] = {}
        self._manifest_cache: dict[str, dict[str, dict[str, Any]]] = {}
        self._manifest_locks: dict[str, threading.Lock] = {}
        self.telemetry = PilotAcquisitionTelemetry()

    def _get_host_lock(self, host: str) -> threading.Lock:
        with self._state_lock:
            lock = self._host_locks.get(host)
            if lock is None:
                lock = threading.Lock()
                self._host_locks[host] = lock
            return lock

    def _get_manifest_index(self, category: str) -> dict[str, dict[str, Any]]:
        with self._state_lock:
            idx = self._manifest_cache.get(category)
            if idx is None:
                manifest_path = self.raw_dir / category / "_manifest.jsonl"
                idx = _load_manifest_latest_by_key(manifest_path)
                self._manifest_cache[category] = idx
            return idx

    def _get_manifest_lock(self, category: str) -> threading.Lock:
        with self._state_lock:
            lock = self._manifest_locks.get(category)
            if lock is None:
                lock = threading.Lock()
                self._manifest_locks[category] = lock
            return lock

    def _raw_path(self, category: str, key: str) -> Path:
        suffix = ".json.gz" if self.gzip_raw_snapshots else ".json"
        path = self.raw_dir / category / f"{key}{suffix}"
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def _quarantine_corrupt_file(self, path: Path, category: str, key: str, reason: str) -> None:
        qdir = self.raw_dir / "_quarantine" / category
        qdir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(tz=TAIPEI_TZ).strftime("%Y%m%dT%H%M%S")
        target = qdir / f"{key}.{ts}.{path.name}"
        with contextlib.suppress(OSError):
            path.replace(target)
        log_path = qdir / "_quarantine.jsonl"
        rec = {
            "category": category,
            "key": key,
            "original_path": str(path),
            "quarantined_path": str(target),
            "reason": reason,
            "quarantined_at": datetime.now(tz=TAIPEI_TZ).isoformat(),
        }
        with self._state_lock:
            self.telemetry.corrupt_cache_quarantined += 1
            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def _load_and_verify_cached(
        self,
        existing: Path,
        category: str,
        key: str,
    ) -> tuple[Any, int, float, bool]:
        try:
            disk_bytes = existing.read_bytes()
            raw_bytes = gzip.decompress(disk_bytes) if existing.suffix == ".gz" else disk_bytes
        except (OSError, EOFError, gzip.BadGzipFile) as exc:
            raise CacheIntegrityError(
                f"Corrupt or truncated cached file {existing}: {exc}"
            ) from exc

        actual_sha = hashlib.sha256(raw_bytes).hexdigest()
        manifest_idx = self._get_manifest_index(category)
        entry = manifest_idx.get(key)
        if self.verify_cache_sha256 and entry is not None:
            expected_sha = entry.get("sha256")
            if expected_sha and actual_sha != expected_sha:
                raise CacheIntegrityError(
                    f"SHA-256 mismatch for cached {category}/{key}: "
                    f"expected={expected_sha[:16]}, actual={actual_sha[:16]}"
                )

        try:
            payload = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise CacheIntegrityError(f"Invalid JSON in cached file {existing}: {exc}") from exc

        try:
            validate_raw_payload(category, payload)
        except ResponseValidationError as exc:
            raise CacheIntegrityError(
                f"Cached file {existing} failed schema validation: {exc}"
            ) from exc

        with self._state_lock:
            self.telemetry.requests_from_cache += 1
            self.telemetry.raw_bytes_on_disk += len(disk_bytes)
        return payload, len(raw_bytes), 0.0, True

    def _fetch_or_load_raw(
        self,
        *,
        category: str,
        key: str,
        url: str,
        params: Mapping[str, Any] | None = None,
        offline_only: bool = False,
    ) -> tuple[Any, int, float, bool]:
        """Return ``(payload, uncompressed_bytes, latency_s, from_cache)``."""
        raw_path = self._raw_path(category, key)
        alt_path = (
            self.raw_dir
            / category
            / (f"{key}.json" if self.gzip_raw_snapshots else f"{key}.json.gz")
        )
        existing = raw_path if raw_path.exists() else (alt_path if alt_path.exists() else None)
        if existing is not None:
            try:
                return self._load_and_verify_cached(existing, category, key)
            except CacheIntegrityError as exc:
                if offline_only:
                    raise
                self._quarantine_corrupt_file(existing, category, key, str(exc))

        if offline_only:
            raise FileNotFoundError(
                f"Offline mode requested but cached raw snapshot missing: {raw_path}"
            )

        with self._state_lock:
            if self.telemetry.requests_executed >= self.max_http_requests:
                raise RuntimeError(
                    f"EXP002A request budget exceeded ({self.max_http_requests} requests)"
                )

        host = urlparse(url).netloc or "default"
        host_lock = self._get_host_lock(host)

        last_exc: Exception | None = None
        payload: Any = None
        resp_status = "OK"
        dt = 0.0

        for attempt in range(self.max_validation_retries):
            with host_lock:
                # Enforce minimum interval strictly AFTER previous response completed
                last_end = self._host_last_resp_end.get(host, 0.0)
                if self.request_interval_seconds > 0.0 and last_end > 0.0:
                    elapsed = time.monotonic() - last_end
                    if elapsed < self.request_interval_seconds:
                        time.sleep(self.request_interval_seconds - elapsed)
                t0 = time.perf_counter()
                try:
                    cand_payload = self._http.get_json(url, params=params)
                    dt = time.perf_counter() - t0
                    resp_status = validate_raw_payload(category, cand_payload)
                    payload = cand_payload
                    last_exc = None
                except Exception as exc:
                    dt = time.perf_counter() - t0
                    last_exc = exc
                finally:
                    self._host_last_resp_end[host] = time.monotonic()

            if last_exc is None:
                break

            with self._state_lock:
                self.telemetry.requests_retried += 1
            if attempt + 1 < self.max_validation_retries:
                backoff = self.retry_backoff_base_seconds * (2**attempt)
                time.sleep(backoff)

        if last_exc is not None:
            with self._state_lock:
                self.telemetry.requests_failed += 1
                assert self.telemetry.failures is not None
                self.telemetry.failures.append(
                    {
                        "category": category,
                        "key": key,
                        "url": url,
                        "params": dict(params or {}),
                        "error": str(last_exc),
                        "failed_at": datetime.now(tz=TAIPEI_TZ).isoformat(),
                    }
                )
            raise ResponseValidationError(
                f"Failed to fetch valid payload for {category}/{key} after "
                f"{self.max_validation_retries} attempts: {last_exc}"
            ) from last_exc

        raw_bytes = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        sha256 = hashlib.sha256(raw_bytes).hexdigest()

        tmp_path = raw_path.with_suffix(raw_path.suffix + ".tmp")
        if self.gzip_raw_snapshots:
            compressed = gzip.compress(raw_bytes, compresslevel=6)
            tmp_path.write_bytes(compressed)
            disk_size = len(compressed)
        else:
            tmp_path.write_bytes(raw_bytes)
            disk_size = len(raw_bytes)
        tmp_path.replace(raw_path)

        manifest_path = raw_path.parent / "_manifest.jsonl"
        entry = {
            "category": category,
            "key": key,
            "url": url,
            "params": dict(params or {}),
            "retrieved_at": datetime.now(tz=TAIPEI_TZ).isoformat(),
            "response_status": resp_status,
            "latency_s": round(dt, 4),
            "raw_bytes": len(raw_bytes),
            "disk_bytes": disk_size,
            "sha256": sha256,
        }
        mlock = self._get_manifest_lock(category)
        with mlock:
            with manifest_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
            self._get_manifest_index(category)[key] = entry

        with self._state_lock:
            self.telemetry.requests_executed += 1
            self.telemetry.raw_bytes_downloaded += len(raw_bytes)
            self.telemetry.raw_bytes_on_disk += disk_size
            self.telemetry.download_wall_seconds += dt
            assert self.telemetry.request_log is not None
            self.telemetry.request_log.append(entry)
        return payload, len(raw_bytes), dt, False

    def _atomic_write_parquet(self, df: pd.DataFrame, out_path: Path) -> None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = out_path.with_suffix(out_path.suffix + ".tmp")
        df.to_parquet(tmp_path, engine="pyarrow", index=False)
        tmp_path.replace(out_path)

    def sync_trading_calendar(
        self,
        start_date: date,
        end_date: date,
        *,
        offline_only: bool = False,
    ) -> pd.DataFrame:
        """Fetch or load TWSE official ``FMTQIK`` trading calendar across month range."""
        trading_days: set[date] = set()
        cur = date(start_date.year, start_date.month, 1)
        end_month = date(end_date.year, end_date.month, 1)
        while cur <= end_month:
            key = cur.strftime("%Y%m")
            payload, _, _, _ = self._fetch_or_load_raw(
                category="twse_fmtqik",
                key=key,
                url=TWSE_FMTQIK_URL,
                params={"response": "json", "date": cur.strftime("%Y%m%d")},
                offline_only=offline_only,
            )
            if isinstance(payload, Mapping) and str(payload.get("stat", "")).strip() == "OK":
                for rec in payload.get("data") or []:
                    if rec:
                        d = parse_roc_date(str(rec[0]))
                        if start_date <= d <= end_date:
                            trading_days.add(d)
            cur = date(cur.year + 1, 1, 1) if cur.month == 12 else date(cur.year, cur.month + 1, 1)

        rows = [
            {
                "date": d,
                "is_trading_day": True,
                "source": "twse_fmtqik",
                "available_at": datetime.combine(d, dt_time(0, 0), tzinfo=TAIPEI_TZ),
            }
            for d in sorted(trading_days)
        ]
        df = pd.DataFrame(rows)
        out_path = self.processed_dir / "trading_calendar.parquet"
        self._atomic_write_parquet(df, out_path)
        return df

    def sync_security_master(
        self,
        *,
        include_finmind_info: bool = True,
        offline_only: bool = False,
    ) -> pd.DataFrame:
        """Fetch or load official TWSE/TPEx security masters + optional FinMind enrichment."""
        twse_listed, _, _, _ = self._fetch_or_load_raw(
            category="security_master",
            key="twse_t187ap03_L",
            url=TWSE_LISTED_INFO_URL,
            offline_only=offline_only,
        )
        twse_etf, _, _, _ = self._fetch_or_load_raw(
            category="security_master",
            key="twse_t187ap47_L",
            url=TWSE_ETF_INFO_URL,
            offline_only=offline_only,
        )
        twse_delisted, _, _, _ = self._fetch_or_load_raw(
            category="security_master",
            key="twse_suspendListing",
            url=TWSE_DELISTED_URL,
            offline_only=offline_only,
        )
        tpex_listed, _, _, _ = self._fetch_or_load_raw(
            category="security_master",
            key="tpex_mopsfin_t187ap03_O",
            url=TPEX_LISTED_INFO_URL,
            offline_only=offline_only,
        )
        fm_rows: list[Mapping[str, Any]] | None = None
        if include_finmind_info:
            fm_payload, _, _, _ = self._fetch_or_load_raw(
                category="security_master",
                key="finmind_taiwan_stock_info",
                url=FINMIND_DATA_URL,
                params={"dataset": "TaiwanStockInfo"},
                offline_only=offline_only,
            )
            if isinstance(fm_payload, Mapping):
                fm_rows = fm_payload.get("data") or []

        df = parse_official_security_master_payloads(
            twse_listed=twse_listed if isinstance(twse_listed, list) else [],
            twse_etf=twse_etf if isinstance(twse_etf, list) else [],
            twse_delisted=twse_delisted if isinstance(twse_delisted, list) else [],
            tpex_listed=tpex_listed if isinstance(tpex_listed, list) else [],
            finmind_info=fm_rows,
        )
        out_path = self.processed_dir / "security_master.parquet"
        self._atomic_write_parquet(df, out_path)
        return df

    def _sync_single_exchange_date(
        self,
        exchange: str,
        d: date,
        *,
        exclude_tpex_warrants: bool = True,
        offline_only: bool = False,
    ) -> tuple[pd.DataFrame, dict[str, int]]:
        date_key = d.strftime("%Y%m%d")
        if exchange == "TWSE":
            payload, nbytes, dt, cached = self._fetch_or_load_raw(
                category="twse_mi_index",
                key=date_key,
                url=TWSE_MI_INDEX_URL,
                params={"date": date_key, "type": "ALLBUT0999", "response": "json"},
                offline_only=offline_only,
            )
            with self._state_lock:
                assert self.telemetry.twse_daily_bytes is not None
                assert self.telemetry.twse_daily_latencies is not None
                self.telemetry.twse_daily_bytes.append(nbytes)
                if not cached:
                    self.telemetry.twse_daily_latencies.append(dt)
            return parse_twse_mi_index_payload(payload, d)

        payload, nbytes, dt, cached = self._fetch_or_load_raw(
            category="tpex_daily_quotes",
            key=date_key,
            url=TPEX_DAILY_QUOTES_URL,
            params={"date": d.strftime("%Y/%m/%d"), "response": "json"},
            offline_only=offline_only,
        )
        df, stats = parse_tpex_daily_quotes_payload(
            payload, d, exclude_warrants=exclude_tpex_warrants
        )
        with self._state_lock:
            assert self.telemetry.tpex_daily_bytes is not None
            assert self.telemetry.tpex_daily_latencies is not None
            self.telemetry.tpex_daily_bytes.append(nbytes)
            if not cached:
                self.telemetry.tpex_daily_latencies.append(dt)
            self.telemetry.tpex_warrants_skipped_total += int(stats.get("warrant_rows_skipped", 0))
        return df, stats

    def sync_market_wide_daily_prices(
        self,
        trading_dates: Sequence[date],
        *,
        exclude_tpex_warrants: bool = True,
        offline_only: bool = False,
        enforce_max_date: date | None = None,
    ) -> pd.DataFrame:
        """Fetch or load all-market TWSE ``MI_INDEX`` + TPEx ``dailyQuotes`` for given dates."""
        ordered_dates = sorted(set(trading_dates))
        if enforce_max_date is not None:
            bad = [d for d in ordered_dates if d > enforce_max_date]
            if bad:
                raise ValueError(
                    f"Refusing to acquire dates beyond authorized cutoff "
                    f"{enforce_max_date.isoformat()}: {bad[:3]}"
                )

        frames: list[pd.DataFrame] = []
        for d in ordered_dates:
            twse_df, _ = self._sync_single_exchange_date(
                "TWSE", d, exclude_tpex_warrants=exclude_tpex_warrants, offline_only=offline_only
            )
            if not twse_df.empty:
                frames.append(twse_df)
            tpex_df, _ = self._sync_single_exchange_date(
                "TPEX", d, exclude_tpex_warrants=exclude_tpex_warrants, offline_only=offline_only
            )
            if not tpex_df.empty:
                frames.append(tpex_df)

        if not frames:
            df = pd.DataFrame()
        else:
            df = pd.concat(frames, ignore_index=True)
            df = df.sort_values(
                by=["date", "market", "symbol", "source"], kind="mergesort"
            ).drop_duplicates(subset=["date", "symbol", "market"], keep="last")
            df = df.reset_index(drop=True)

        out_path = self.processed_dir / "daily_prices.parquet"
        self._atomic_write_parquet(df, out_path)
        return df

    def sync_market_wide_daily_prices_historical(
        self,
        trading_dates: Sequence[date],
        *,
        exclude_tpex_warrants: bool = True,
        offline_only: bool = False,
        max_date: date = MAX_AUTHORIZED_STAGE_A_DATE,
        parallel_hosts: bool = True,
        progress_every: int = 50,
    ) -> dict[str, Any]:
        """Resumable year-partitioned Stage A acquisition (1 sequential worker per exchange host).

        Strict safety guarantees:
        - Hard-rejects any date ``> max_date`` (default ``2025-12-31``).
        - Runs at most 1 concurrent request per exchange host (``TWSE`` and ``TPEX``),
          respecting independent post-response throttling intervals.
        - Persists atomic year-partitioned Parquet checkpoints under
          ``processed/daily_prices_by_year/<YYYY>.parquet`` so interrupted runs resume cleanly.
        """
        ordered_dates = sorted(set(trading_dates))
        bad_dates = [d for d in ordered_dates if d > max_date]
        if bad_dates:
            raise ValueError(
                f"Refusing to acquire unauthorized dates > {max_date.isoformat()}: "
                f"{[d.isoformat() for d in bad_dates[:5]]}"
            )

        by_year: dict[int, list[date]] = {}
        for d in ordered_dates:
            by_year.setdefault(d.year, []).append(d)

        yr_dir = self.processed_dir / "daily_prices_by_year"
        yr_dir.mkdir(parents=True, exist_ok=True)
        year_summaries: list[dict[str, Any]] = []
        failed_dates: list[dict[str, str]] = []

        def _fetch_exchange_year(exchange: str, dates_list: list[date]) -> list[pd.DataFrame]:
            out_frames: list[pd.DataFrame] = []
            for idx_d, d in enumerate(dates_list, start=1):
                try:
                    df_d, _ = self._sync_single_exchange_date(
                        exchange,
                        d,
                        exclude_tpex_warrants=exclude_tpex_warrants,
                        offline_only=offline_only,
                    )
                    if not df_d.empty:
                        out_frames.append(df_d)
                except Exception as exc:
                    with self._state_lock:
                        failed_dates.append(
                            {
                                "date": d.isoformat(),
                                "exchange": exchange,
                                "error": str(exc),
                            }
                        )
                if progress_every > 0 and (idx_d % progress_every == 0 or idx_d == len(dates_list)):
                    print(
                        f"  [{dates_list[0].year}][{exchange}] "
                        f"{idx_d}/{len(dates_list)} dates "
                        f"(live={self.telemetry.requests_executed}, "
                        f"cache={self.telemetry.requests_from_cache}, "
                        f"fail={self.telemetry.requests_failed})",
                        flush=True,
                    )
            return out_frames

        all_yr_paths: list[Path] = []
        for yr in sorted(by_year.keys()):
            dates_yr = by_year[yr]
            t_yr = time.perf_counter()
            if parallel_hosts:
                with ThreadPoolExecutor(max_workers=2) as pool:
                    fut_tw = pool.submit(_fetch_exchange_year, "TWSE", dates_yr)
                    fut_tp = pool.submit(_fetch_exchange_year, "TPEX", dates_yr)
                    frames_yr = fut_tw.result() + fut_tp.result()
            else:
                frames_yr = _fetch_exchange_year("TWSE", dates_yr) + _fetch_exchange_year(
                    "TPEX", dates_yr
                )

            if frames_yr:
                df_yr = pd.concat(frames_yr, ignore_index=True)
                df_yr = df_yr.sort_values(
                    by=["date", "market", "symbol", "source"], kind="mergesort"
                ).drop_duplicates(subset=["date", "symbol", "market"], keep="last")
                df_yr = df_yr.reset_index(drop=True)
            else:
                df_yr = pd.DataFrame()

            yr_path = yr_dir / f"{yr}.parquet"
            self._atomic_write_parquet(df_yr, yr_path)
            all_yr_paths.append(yr_path)

            dt_yr = round(time.perf_counter() - t_yr, 2)
            yr_summary = {
                "year": yr,
                "expected_sessions": len(dates_yr),
                "rows_written": len(df_yr),
                "twse_sessions": (
                    int(df_yr.loc[df_yr["market"] == "TWSE", "date"].nunique())
                    if not df_yr.empty
                    else 0
                ),
                "tpex_sessions": (
                    int(df_yr.loc[df_yr["market"] == "TPEX", "date"].nunique())
                    if not df_yr.empty
                    else 0
                ),
                "parquet_bytes": yr_path.stat().st_size,
                "wall_seconds": dt_yr,
            }
            year_summaries.append(yr_summary)
            print(
                f"[YEAR {yr} DONE] rows={yr_summary['rows_written']:,}, "
                f"TWSE={yr_summary['twse_sessions']}/{len(dates_yr)}, "
                f"TPEx={yr_summary['tpex_sessions']}/{len(dates_yr)}, "
                f"size={yr_summary['parquet_bytes'] / (1024 * 1024):.1f}MB, "
                f"elapsed={dt_yr:.1f}s",
                flush=True,
            )

        # Write consolidated daily_prices.parquet only when all year partitions exist
        part_files = sorted(yr_dir.glob("*.parquet"))
        consolidated_rows = 0
        if part_files:
            import pyarrow.parquet as pq

            consolidated_path = self.processed_dir / "daily_prices.parquet"
            tmp_path = consolidated_path.with_suffix(".parquet.tmp")
            writer: pq.ParquetWriter | None = None
            try:
                for pf in part_files:
                    tbl = pq.read_table(pf)
                    if tbl.num_rows == 0:
                        continue
                    consolidated_rows += tbl.num_rows
                    if writer is None:
                        writer = pq.ParquetWriter(tmp_path, tbl.schema, compression="zstd")
                    else:
                        tbl = tbl.cast(writer.schema, safe=False)
                    writer.write_table(tbl)
            finally:
                if writer is not None:
                    writer.close()
            if tmp_path.exists():
                tmp_path.replace(consolidated_path)
            else:
                self._atomic_write_parquet(pd.DataFrame(), consolidated_path)

        return {
            "years": year_summaries,
            "failed_dates": failed_dates,
            "consolidated_rows": consolidated_rows,
            "telemetry": self.telemetry.to_summary_dict(),
        }

    def load_processed_tables(self) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
        """Load cached processed tables for 100% offline deterministic reconstruction."""
        cal_df = pd.read_parquet(self.processed_dir / "trading_calendar.parquet")
        sm_df = pd.read_parquet(self.processed_dir / "security_master.parquet")
        px_df = pd.read_parquet(self.processed_dir / "daily_prices.parquet")
        return cal_df, sm_df, px_df
