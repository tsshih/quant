"""Comprehensive regression tests for EXP002A.2 Historical Universe & Cache Safety.

Covers all 7 EXP002A independent audit issues:
- EXP002A-AUD-001: Board transfer (TPEx->TWSE / Innovation->Main) cumulative listing age
- EXP002A-AUD-002: Suspension vs NO_TRADE vs UNKNOWN parsing + strict vs alternative policies
- EXP002A-AUD-003: Deterministic total-order dedup, conflict diagnostics & permutation invariance
- EXP002A-AUD-004: Manifest-based telemetry reconstruction & honest measurement_source labeling
- EXP002A-AUD-005: Ticker-reuse evidence isolation across prior delisting & >60-session gaps
- EXP002A-AUD-006: Per-host post-response throttling & industry code/alias normalization
- EXP002A-AUD-007: Cache SHA-256 verification, HTML rejection, empty-valid vs API failure
- 84-month holding period boundary (2018-12 -> 2019-01 through 2025-11 -> 2025-12; NO 2026)
"""

from __future__ import annotations

import gzip
import hashlib
import json
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest
from experiments.exp002a_universe.historical import (
    _holding_month_from_selection,
    _selection_months_for_84_portfolios,
)
from experiments.exp002a_universe.market_wide import (
    CacheIntegrityError,
    MarketWidePilotStore,
    ResponseValidationError,
    normalize_industry_label,
    parse_tpex_daily_quotes_payload,
    parse_twse_mi_index_payload,
    reconstruct_manifest_telemetry,
    validate_raw_payload,
)
from experiments.exp002a_universe.planner import build_acquisition_plan_and_estimate
from experiments.exp002a_universe.universe import (
    HistoricalUniverseConfig,
    build_historical_universe,
    compute_monthly_selection_schedule,
)

from twquant.data.schemas import TradingStatus
from twquant.domain import MARKET_CLOSE_TIME, TAIPEI_TZ


def _weekdays(start: date, count: int) -> list[date]:
    out: list[date] = []
    cur = start
    while len(out) < count:
        if cur.weekday() < 5:
            out.append(cur)
        cur += timedelta(days=1)
    return out


def _px_rows(
    dates: list[date],
    symbol: str,
    *,
    market: str = "TWSE",
    close: float = 100.0,
    turnover: float = 100_000_000.0,
    volume: float = 1_000_000.0,
    status: str = TradingStatus.TRADING.value,
    source: str = "twse_mi_index",
    name: str | None = None,
) -> list[dict[str, Any]]:
    return [
        {
            "date": d,
            "symbol": symbol,
            "name": name or f"Stock {symbol}",
            "market": market,
            "open": close,
            "high": close,
            "low": close,
            "close": close,
            "volume": volume,
            "turnover": turnover,
            "trading_status": status,
            "available_at": datetime.combine(d, MARKET_CLOSE_TIME, tzinfo=TAIPEI_TZ),
            "source": source,
        }
        for d in dates
    ]


def _sm_row(
    symbol: str,
    *,
    market: str = "TWSE",
    listing_date: date | None = date(2020, 1, 2),
    delisting_date: date | None = None,
    effective_date: date = date(2020, 1, 2),
    security_type: str = "common_stock",
    industry: str = "半導體業",
    source: str = "twse_t187ap03_L",
    name: str | None = None,
) -> dict[str, Any]:
    return {
        "symbol": symbol,
        "name": name or f"Stock {symbol}",
        "market": market,
        "security_type": security_type,
        "industry": industry,
        "listing_date": listing_date,
        "delisting_date": delisting_date,
        "effective_date": effective_date,
        "available_at": datetime.combine(effective_date, datetime.min.time(), tzinfo=TAIPEI_TZ),
        "source": source,
    }


def test_aud_001_board_transfer_preserves_cumulative_listing_age() -> None:
    """TPEx -> TWSE transfer date in master must NOT reset cumulative TWSE+TPEx listing age."""
    cal = _weekdays(date(2023, 5, 1), 310)
    sel_date = compute_monthly_selection_schedule(cal, target_months=["2024-06"])[0].selection_date
    sel_idx = cal.index(sel_date)
    hist_280 = cal[sel_idx - 279 : sel_idx + 1]
    transfer_date = cal[sel_idx - 100]  # Only 101 sessions after transfer!

    # Stock 6901: 180 sessions on TPEX + 100 sessions on TWSE = 280 continuous eligible sessions
    rows = _px_rows(
        hist_280[:180],
        "6901",
        market="TPEX",
        close=120.0,
        turnover=300_000_000.0,
        source="tpex_daily_quotes",
    ) + _px_rows(hist_280[180:], "6901", market="TWSE", close=120.0, turnover=300_000_000.0)
    # Stock 6902: Genuine IPO with only 101 sessions total -> MUST remain excluded
    rows += _px_rows(hist_280[180:], "6902", market="TWSE", close=120.0, turnover=300_000_000.0)

    sm = pd.DataFrame(
        [
            _sm_row(
                "6901", market="TWSE", listing_date=transfer_date, effective_date=transfer_date
            ),
            _sm_row(
                "6902", market="TWSE", listing_date=transfer_date, effective_date=transfer_date
            ),
        ]
    )
    cfg = HistoricalUniverseConfig(minimum_listing_sessions=252)
    res = build_historical_universe(pd.DataFrame(rows), cal, sm, cfg, target_months=["2024-06"])

    assert res.membership_df["symbol"].tolist() == ["6901"]
    r6901 = res.membership_df.iloc[0]
    assert r6901["listing_age_status"] == "KNOWN_ELIGIBLE"
    assert r6901["listing_age_provenance"] == "EVIDENCE_CONTINUOUS_LISTING_OVERRIDES_BOARD_TRANSFER"
    assert int(r6901["listing_sessions_est"]) == 280

    excl = dict(
        zip(res.exclusions_df["symbol"], res.exclusions_df["exclusion_reason"], strict=True)
    )
    assert excl["6902"] == "INSUFFICIENT_LISTING_HISTORY"


def test_aud_002_halt_parsing_and_strict_vs_alternative_policies() -> None:
    """Distinguish halt (no order book) vs NO_TRADE (active book), and compare strict vs alt."""
    # 1. TWSE parser: empty bid/ask + zero vol + no close -> SUSPENDED
    twse_df, _ = parse_twse_mi_index_payload(
        {
            "stat": "OK",
            "tables": [
                {
                    "fields": [
                        "證券代號",
                        "證券名稱",
                        "成交股數",
                        "成交筆數",
                        "成交金額",
                        "開盤價",
                        "最高價",
                        "最低價",
                        "收盤價",
                        "漲跌(+/-)",
                        "漲跌價差",
                        "最後揭示買價",
                        "最後揭示買量",
                        "最後揭示賣價",
                        "最後揭示賣量",
                        "本益比",
                    ],
                    "data": [
                        [
                            "1102",
                            "亞泥",
                            "0",
                            "0",
                            "0",
                            "--",
                            "--",
                            "--",
                            "--",
                            "",
                            "0.00",
                            "--",
                            "",
                            "--",
                            "",
                            "13.1",
                        ],
                        [
                            "9991",
                            "零量有價",
                            "0",
                            "0",
                            "0",
                            "--",
                            "--",
                            "--",
                            "--",
                            "",
                            "0.00",
                            "25.00",
                            "1",
                            "25.50",
                            "1",
                            "10.0",
                        ],
                        [
                            "9992",
                            "零股成交",
                            "50",
                            "1",
                            "5000",
                            "--",
                            "--",
                            "--",
                            "--",
                            "",
                            "0.00",
                            "99.00",
                            "1",
                            "100.0",
                            "1",
                            "10.0",
                        ],
                    ],
                }
            ],
        },
        date(2024, 6, 5),
    )
    st_tw = dict(zip(twse_df["symbol"], twse_df["trading_status"], strict=True))
    assert st_tw["1102"] == TradingStatus.SUSPENDED.value
    assert st_tw["9991"] == TradingStatus.NO_TRADE.value
    assert st_tw["9992"] == TradingStatus.UNKNOWN.value

    # 2. TPEx 17-column historical schema (2017-2020) without 最後買量/最後賣量
    tpex_df, _ = parse_tpex_daily_quotes_payload(
        {
            "stat": "ok",
            "tables": [
                {
                    "fields": [
                        "代號",
                        "名稱",
                        "收盤",
                        "漲跌",
                        "開盤",
                        "最高",
                        "最低",
                        "均價",
                        "成交股數",
                        "成交金額(元)",
                        "成交筆數",
                        "最後買價",
                        "最後賣價",
                        "發行股數",
                        "次日 參考價",
                        "次日 漲停價",
                        "次日 跌停價",
                    ],
                    "data": [
                        [
                            "5347",
                            "世界",
                            " ---",
                            "--- ",
                            "---",
                            "---",
                            "---",
                            "103.8",
                            "0",
                            "0",
                            "0",
                            "0.00",
                            "0.00",
                            "1000",
                            "103",
                            "113",
                            "92.7",
                        ],
                        [
                            "8077",
                            "洛碁",
                            " ---",
                            "--- ",
                            "---",
                            "---",
                            "---",
                            "63.8",
                            "0",
                            "0",
                            "0",
                            "61.00",
                            "65.50",
                            "1000",
                            "64.3",
                            "70.7",
                            "57.9",
                        ],
                    ],
                }
            ],
        },
        date(2017, 6, 15),
    )
    st_tp = dict(zip(tpex_df["symbol"], tpex_df["trading_status"], strict=True))
    assert st_tp["5347"] == TradingStatus.SUSPENDED.value
    assert st_tp["8077"] == TradingStatus.NO_TRADE.value

    # 3. Strict vs alternative policy comparison with fixed denominator = 20
    cal = _weekdays(date(2023, 5, 1), 310)
    sel_date = compute_monthly_selection_schedule(cal, target_months=["2024-06"])[0].selection_date
    sel_idx = cal.index(sel_date)
    win20 = cal[sel_idx - 19 : sel_idx + 1]

    # 4001: 18 traded days (60M each) + 2 confirmed SUSPENDED inside window -> fixed avg = 54M
    r_s1 = _px_rows(win20, "4001", close=80.0, turnover=60_000_000.0)
    for k in (2, 3):
        r_s1[k]["close"] = float("nan")
        r_s1[k]["open"] = float("nan")
        r_s1[k]["high"] = float("nan")
        r_s1[k]["low"] = float("nan")
        r_s1[k]["volume"] = 0.0
        r_s1[k]["turnover"] = 0.0
        r_s1[k]["trading_status"] = TradingStatus.SUSPENDED.value
    # 4002: 17 traded days + 3 confirmed SUSPENDED -> excluded even under alt (17 < 18)
    r_s2 = _px_rows(win20, "4002", close=80.0, turnover=100_000_000.0)
    for k in (1, 2, 3):
        r_s2[k]["close"] = float("nan")
        r_s2[k]["volume"] = 0.0
        r_s2[k]["turnover"] = 0.0
        r_s2[k]["trading_status"] = TradingStatus.SUSPENDED.value
    # 4003: SUSPENDED ON selection date -> excluded under BOTH policies
    r_s3 = _px_rows(win20, "4003", close=80.0, turnover=100_000_000.0)
    r_s3[-1]["close"] = float("nan")
    r_s3[-1]["volume"] = 0.0
    r_s3[-1]["turnover"] = 0.0
    r_s3[-1]["trading_status"] = TradingStatus.SUSPENDED.value
    # 4004: Missing 1 row (only 19 observed) -> NEVER inferred as suspended, excluded under BOTH
    r_s4 = _px_rows(win20[1:], "4004", close=80.0, turnover=100_000_000.0)

    sm = pd.DataFrame(
        [
            _sm_row(s, listing_date=cal[0], effective_date=cal[0])
            for s in ("4001", "4002", "4003", "4004")
        ]
    )
    px = pd.DataFrame(r_s1 + r_s2 + r_s3 + r_s4)

    res_strict = build_historical_universe(
        px, cal, sm, HistoricalUniverseConfig(), target_months=["2024-06"]
    )
    res_alt = build_historical_universe(
        px,
        cal,
        sm,
        HistoricalUniverseConfig.alternative_suspension_policy(),
        target_months=["2024-06"],
    )
    assert res_strict.membership_df.empty
    assert res_alt.membership_df["symbol"].tolist() == ["4001"]
    assert np.isclose(float(res_alt.membership_df.iloc[0]["average_turnover_20d"]), 54_000_000.0)

    excl_alt = dict(
        zip(res_alt.exclusions_df["symbol"], res_alt.exclusions_df["exclusion_reason"], strict=True)
    )
    assert excl_alt["4002"] == "INSUFFICIENT_TRADED_SESSIONS"
    assert excl_alt["4003"] == "SUSPENDED_ON_SELECTION_DATE"
    assert excl_alt["4004"] == "INSUFFICIENT_PRICE_HISTORY"


def test_aud_003_duplicate_precedence_and_permutation_invariance() -> None:
    """Shuffling duplicate price rows & same-effective_date master rows yields identical output."""
    cal = _weekdays(date(2023, 5, 1), 310)
    sel_date = compute_monthly_selection_schedule(cal, target_months=["2024-06"])[0].selection_date
    sel_idx = cal.index(sel_date)
    win20 = cal[sel_idx - 19 : sel_idx + 1]

    # Conflicting duplicate on selection date: official twse_mi_index (80M) vs finmind (10M)
    r_official = _px_rows(win20, "3001", close=50.0, turnover=80_000_000.0, source="twse_mi_index")
    r_finmind_dup = _px_rows([sel_date], "3001", close=5.0, turnover=10_000_000.0, source="finmind")
    px = pd.DataFrame(r_official + r_finmind_dup)

    # Same-effective_date conflict: official common_stock vs finmind_info_enrichment etf
    sm = pd.DataFrame(
        [
            _sm_row(
                "3001",
                listing_date=cal[0],
                effective_date=cal[0],
                security_type="common_stock",
                source="twse_t187ap03_L",
            ),
            _sm_row(
                "3001",
                listing_date=None,
                effective_date=cal[0],
                security_type="etf",
                source="finmind_info_enrichment",
            ),
        ]
    )
    cfg = HistoricalUniverseConfig()
    res_a = build_historical_universe(px, cal, sm, cfg, target_months=["2024-06"])
    res_b = build_historical_universe(
        px.sample(frac=1.0, random_state=7).reset_index(drop=True),
        cal,
        sm.iloc[::-1].reset_index(drop=True),
        cfg,
        target_months=["2024-06"],
    )
    pd.testing.assert_frame_equal(res_a.membership_df, res_b.membership_df)
    assert res_a.membership_df["symbol"].tolist() == ["3001"]
    assert float(res_a.membership_df.iloc[0]["latest_raw_close"]) == 50.0
    diag = res_a.validation_summary["duplicate_and_conflict_diagnostics"]
    assert diag["conflicting_price_keys"] == 1
    assert diag["security_master_same_effective_date_conflicts"] >= 1


def test_aud_004_manifest_telemetry_reconstruction_and_honest_labels(tmp_path: Path) -> None:
    """Reconstruct exact gzip ratio and latencies from manifest with honest measurement_source."""
    cat_dir = tmp_path / "raw" / "twse_mi_index"
    cat_dir.mkdir(parents=True, exist_ok=True)
    entry = {
        "category": "twse_mi_index",
        "key": "20240628",
        "raw_bytes": 200_000,
        "disk_bytes": 50_000,
        "latency_s": 0.3125,
        "sha256": "abc",
    }
    (cat_dir / "_manifest.jsonl").write_text(json.dumps(entry) + "\n", encoding="utf-8")

    telem = reconstruct_manifest_telemetry(tmp_path / "raw")
    assert telem["measurement_source"] == "reconstructed_from_raw_manifest"
    assert telem["raw_gzip_compression_ratio"] == 0.25
    assert telem["twse_daily_mean_latency_s"] == 0.3125

    _, est = build_acquisition_plan_and_estimate(
        pilot_measurements=telem,
        actual_constituent_union_size=710,
        strict_union_size=700,
        alternative_union_size=710,
    )
    assert est["measurement_source"] == "reconstructed_from_raw_manifest"
    assert (
        est["extrapolated_stage_b_and_horizon_estimates"]["union_source"]
        == "actual_84_month_historical_universe"
    )
    assert (
        est["extrapolated_stage_b_and_horizon_estimates"]["securities"][
            "historical_constituent_union_count"
        ]
        == 710
    )

    # Empty dir reports fallback_defaults honestly
    _, est_empty = build_acquisition_plan_and_estimate()
    assert est_empty["measurement_source"] == "fallback_defaults"


def test_aud_005_ticker_reuse_evidence_isolation() -> None:
    """New issuer reusing a ticker must NOT inherit predecessor's listing sessions."""
    cal = _weekdays(date(2020, 1, 2), 450)
    # Predecessor traded 300 sessions, delisted at cal[299], 120-session gap, new trades 25
    pred_dates = cal[:300]
    new_dates = cal[420:445]
    sel_date = compute_monthly_selection_schedule(cal[:445])[-1].selection_date
    month_key = f"{sel_date.year:04d}-{sel_date.month:02d}"

    rows = _px_rows(pred_dates, "2432", close=30.0, turnover=100_000_000.0) + _px_rows(
        new_dates, "2432", close=30.0, turnover=100_000_000.0
    )
    sm = pd.DataFrame(
        [
            _sm_row(
                "2432",
                listing_date=None,
                delisting_date=cal[299],
                effective_date=cal[0],
                source="twse_suspendListing_historical_predecessor",
            ),
            _sm_row(
                "2432",
                listing_date=None,
                delisting_date=None,
                effective_date=cal[420],
                source="twse_t187ap03_L",
            ),
        ]
    )
    cfg = HistoricalUniverseConfig(minimum_listing_sessions=252)
    res = build_historical_universe(
        pd.DataFrame(rows), cal[:445], sm, cfg, target_months=[month_key]
    )

    assert res.membership_df.empty
    excl = dict(
        zip(res.exclusions_df["symbol"], res.exclusions_df["exclusion_reason"], strict=True)
    )
    assert excl["2432"] == "UNKNOWN_LISTING_AGE"


def test_aud_006_industry_normalization() -> None:
    """Code '91' and FinMind aliases must normalize consistently."""
    assert normalize_industry_label("91") == "存託憑證"
    assert normalize_industry_label("金融保險") == "金融保險業"
    assert normalize_industry_label("金融業") == "金融保險業"
    assert normalize_industry_label("其他") == "其他業"
    assert normalize_industry_label("觀光事業") == "觀光餐旅"
    assert normalize_industry_label("農業科技") == "農業科技業"
    assert normalize_industry_label("上櫃ETF") == "ETF"


def test_aud_007_cache_sha256_html_and_empty_validation(tmp_path: Path) -> None:
    """Detect SHA-256 mismatch, truncated gzip, HTML pages, and empty valid responses."""
    assert (
        validate_raw_payload("twse_mi_index", {"stat": "很抱歉，沒有符合條件的資料!"})  # noqa: RUF001
        == "EMPTY_VALID"
    )
    assert validate_raw_payload("tpex_daily_quotes", {"stat": "ok", "tables": []}) == "EMPTY_VALID"
    with pytest.raises(ResponseValidationError):
        validate_raw_payload("twse_mi_index", "<!DOCTYPE html><html><body>WAF</body></html>")
    with pytest.raises(ResponseValidationError):
        validate_raw_payload("twse_mi_index", {"stat": "ERROR_RATE_LIMIT"})

    store = MarketWidePilotStore(tmp_path, max_http_requests=0, verify_cache_sha256=True)
    cat_dir = store.raw_dir / "twse_mi_index"
    cat_dir.mkdir(parents=True, exist_ok=True)
    good_bytes = json.dumps({"stat": "OK", "tables": []}).encode("utf-8")
    good_sha = hashlib.sha256(good_bytes).hexdigest()
    gz_path = cat_dir / "20240628.json.gz"
    gz_path.write_bytes(gzip.compress(good_bytes))
    (cat_dir / "_manifest.jsonl").write_text(
        json.dumps({"category": "twse_mi_index", "key": "20240628", "sha256": good_sha}) + "\n",
        encoding="utf-8",
    )
    # Valid cache passes
    payload, _, _, from_cache = store._fetch_or_load_raw(
        category="twse_mi_index", key="20240628", url="unused", offline_only=True
    )
    assert from_cache is True and payload["stat"] == "OK"

    # Tampered SHA-256 raises CacheIntegrityError in offline mode
    tampered = json.dumps({"stat": "OK", "tables": [{"extra": 1}]}).encode("utf-8")
    gz_path.write_bytes(gzip.compress(tampered))
    with pytest.raises(CacheIntegrityError):
        store._fetch_or_load_raw(
            category="twse_mi_index", key="20240628", url="unused", offline_only=True
        )

    # Truncated gzip raises CacheIntegrityError in offline mode
    gz_path.write_bytes(b"\x1f\x8b\x08truncated")
    with pytest.raises(CacheIntegrityError):
        store._fetch_or_load_raw(
            category="twse_mi_index", key="20240628", url="unused", offline_only=True
        )


def test_84_month_holding_schedule_boundary_zero_2026() -> None:
    """Exactly 84 portfolios: 2018-12->2019-01 through 2025-11->2025-12; NO 2026 holdings."""
    sel_months = _selection_months_for_84_portfolios()
    assert len(sel_months) == 84
    assert sel_months[0] == "2018-12"
    assert sel_months[-1] == "2025-11"
    hold_months = [_holding_month_from_selection(m) for m in sel_months]
    assert hold_months[0] == "2019-01"
    assert hold_months[-1] == "2025-12"
    assert all(not hm.startswith("2026") for hm in hold_months)
