"""Deterministic synthetic Taiwan equity market fixtures for offline testing.

IMPORTANT: Data generated here is strictly synthetic and exists solely to verify
schema contracts, point-in-time isolation, corporate actions, and edge cases.
It MUST NEVER be used to claim real backtest performance.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

import numpy as np
import pandas as pd

from twquant.config import AppConfig
from twquant.domain import (
    TAIPEI_TZ,
    CorporateAction,
    CorporateActionType,
    Currency,
    MarketDataView,
    MarketSnapshot,
)

MARKET_OPEN_TIME = time(9, 0, 0)
MARKET_CLOSE_TIME = time(13, 30, 0)

SYNTHETIC_COMMON_SYMBOLS: tuple[str, ...] = ("9001", "9002", "9003", "9004", "9005")
SYNTHETIC_BENCHMARK_SYMBOL: str = "0050"
SYNTHETIC_ALL_SYMBOLS: tuple[str, ...] = (*SYNTHETIC_COMMON_SYMBOLS, SYNTHETIC_BENCHMARK_SYMBOL)

# Deterministic scenario anchors (0-based trading-day indices in a >= 20-day calendar)
HALT_SYMBOL = "9002"
HALT_DAY_INDICES: tuple[int, ...] = (8, 9)

GAP_SYMBOL = "9003"
GAP_DAY_INDEX = 12
GAP_RETURN = 0.08  # +8.0% overnight jump

DIVIDEND_SYMBOL = "9001"
DIVIDEND_EX_DAY_INDEX = 15
DIVIDEND_PAY_DAY_INDEX = 20
DIVIDEND_CASH_PER_SHARE = 5.0

DELAYED_FILING_SYMBOL = "9004"
NORMAL_FILING_DAY_INDEX = 3
DELAYED_FILING_DAY_INDEX = 14


def _generate_weekdays(start: date, count: int) -> tuple[date, ...]:
    days: list[date] = []
    current = start
    while len(days) < count:
        if current.weekday() < 5:
            days.append(current)
        current += timedelta(days=1)
    return tuple(days)


def taipei_dt(day: date, at: time) -> datetime:
    """Create a timezone-aware Asia/Taipei datetime for a trading date."""
    return datetime.combine(day, at, tzinfo=TAIPEI_TZ)


@dataclass(frozen=True)
class SyntheticMarketBundle:
    """Self-contained deterministic synthetic Taiwan equity market dataset."""

    seed: int
    trading_days: tuple[date, ...]
    prices: pd.DataFrame
    total_return_prices: pd.DataFrame
    fundamentals: pd.DataFrame
    security_master: pd.DataFrame
    corporate_actions: tuple[CorporateAction, ...]
    valuations: pd.DataFrame = None  # type: ignore[assignment]
    currency: Currency = Currency.TWD
    is_synthetic: bool = True

    def build_view(self, as_of: datetime) -> MarketDataView:
        """Construct a PIT-enforced MarketDataView strictly capped at ``as_of``."""
        cutoff = as_of.astimezone(TAIPEI_TZ)
        cutoff_date = cutoff.date()
        prices_pit = self.prices[
            (self.prices["date"] <= cutoff_date) & (self.prices["available_at"] <= cutoff)
        ].copy()
        tr_pit = self.total_return_prices[
            (self.total_return_prices["date"] <= cutoff_date)
            & (self.total_return_prices["available_at"] <= cutoff)
        ].copy()
        fund_pit = self.fundamentals[self.fundamentals["available_at"] <= cutoff].copy()
        val_pit: pd.DataFrame | None = None
        if self.valuations is not None:
            val_pit = self.valuations[
                (self.valuations["date"] <= cutoff_date)
                & (self.valuations["available_at"] <= cutoff)
            ].copy()

        sm_pit = self.security_master[
            (self.security_master["effective_date"] <= cutoff_date)
            & (self.security_master["available_at"] <= cutoff)
        ].copy()
        if not sm_pit.empty:
            sm_pit = sm_pit.drop_duplicates(subset=["symbol"], keep="last")
            listed_ok = sm_pit["listing_date"].map(
                lambda d: d is None or pd.isna(d) or d <= cutoff_date
            )
            not_delisted = sm_pit["delisting_date"].map(
                lambda d: d is None or pd.isna(d) or d > cutoff_date
            )
            sm_pit = sm_pit[listed_ok & not_delisted].copy()
            sm_pit["delisting_date"] = sm_pit["delisting_date"].map(
                lambda d: None if (d is None or pd.isna(d) or d > cutoff_date) else d
            )

        actions_pit = tuple(a for a in self.corporate_actions if a.available_at <= cutoff)

        available_candidates: list[datetime] = []
        for frame in (prices_pit, tr_pit, fund_pit, val_pit, sm_pit):
            if frame is not None and not frame.empty and "available_at" in frame.columns:
                max_ts = frame["available_at"].dropna().max()
                if max_ts is not None and not pd.isna(max_ts):
                    available_candidates.append(max_ts.to_pydatetime().astimezone(TAIPEI_TZ))
        for action in actions_pit:
            available_candidates.append(action.available_at)
        latest_available = (
            min(cutoff, max(available_candidates)) if available_candidates else cutoff
        )

        return MarketDataView(
            as_of=cutoff,
            available_at=latest_available,
            prices=prices_pit.reset_index(drop=True),
            total_return_prices=tr_pit.reset_index(drop=True),
            fundamentals=fund_pit.reset_index(drop=True),
            valuations=val_pit.reset_index(drop=True) if val_pit is not None else None,
            security_master=sm_pit.reset_index(drop=True),
            corporate_actions=actions_pit,
            currency=self.currency,
            is_synthetic=True,
        )

    def build_snapshot(self, trading_day: date) -> MarketSnapshot:
        """Construct a close-of-day MarketSnapshot for ``trading_day``."""
        as_of = taipei_dt(trading_day, MARKET_CLOSE_TIME)
        day_bars = self.prices[self.prices["date"] == trading_day].copy()
        if day_bars.empty:
            raise ValueError(f"No synthetic market bars for trading_day={trading_day}")
        bars = day_bars.set_index("symbol")
        actions = tuple(
            a
            for a in self.corporate_actions
            if a.ex_date == trading_day and a.available_at <= as_of
        )
        return MarketSnapshot(
            trading_date=trading_day,
            as_of=as_of,
            available_at=as_of,
            bars=bars,
            currency=self.currency,
            corporate_actions=actions,
            is_synthetic=True,
        )


def generate_synthetic_market(
    *,
    seed: int = 42,
    start_date: date = date(2024, 1, 2),
    num_days: int = 25,
) -> SyntheticMarketBundle:
    """Generate a reproducible synthetic market with halt, gap, dividend, and delayed filing."""
    if num_days < 21:
        raise ValueError("num_days must be >= 21 to accommodate all synthetic scenarios")

    rng = np.random.default_rng(seed)
    trading_days = _generate_weekdays(start_date, num_days)

    base_prices: dict[str, float] = {
        "9001": 100.0,
        "9002": 50.0,
        "9003": 80.0,
        "9004": 120.0,
        "9005": 35.0,
        "0050": 135.0,
    }
    markets: dict[str, str] = {
        "9001": "TWSE",
        "9002": "TWSE",
        "9003": "TWSE",
        "9004": "TPEX",
        "9005": "TPEX",
        "0050": "TWSE",
    }
    industries: dict[str, str] = {
        "9001": "Semiconductor",
        "9002": "Hardware",
        "9003": "Financial",
        "9004": "Biotech",
        "9005": "Industrial",
        "0050": "ETF",
    }
    security_types: dict[str, str] = {
        "9001": "common_stock",
        "9002": "common_stock",
        "9003": "common_stock",
        "9004": "common_stock",
        "9005": "common_stock",
        "0050": "etf",
    }

    ex_date = trading_days[DIVIDEND_EX_DAY_INDEX]
    pay_date = trading_days[DIVIDEND_PAY_DAY_INDEX]
    div_available_at = taipei_dt(trading_days[5], MARKET_OPEN_TIME)

    dividend_action = CorporateAction(
        symbol=DIVIDEND_SYMBOL,
        action_type=CorporateActionType.CASH_DIVIDEND,
        ex_date=ex_date,
        payment_date=pay_date,
        available_at=div_available_at,
        cash_per_share=DIVIDEND_CASH_PER_SHARE,
        share_ratio=1.0,
        currency=Currency.TWD,
        metadata={"synthetic": True, "scenario": "cash_dividend"},
    )

    price_rows: list[dict[str, object]] = []
    tr_rows: list[dict[str, object]] = []

    for sym in SYNTHETIC_ALL_SYMBOLS:
        prev_raw_close = base_prices[sym]
        tr_factor = 1.0

        for idx, day in enumerate(trading_days):
            avail = taipei_dt(day, MARKET_CLOSE_TIME)
            is_halted = sym == HALT_SYMBOL and idx in HALT_DAY_INDICES

            if is_halted:
                price_rows.append(
                    {
                        "date": day,
                        "symbol": sym,
                        "open": float("nan"),
                        "high": float("nan"),
                        "low": float("nan"),
                        "close": round(prev_raw_close, 2),
                        "volume": 0,
                        "turnover": 0.0,
                        "is_halted": True,
                        "currency": Currency.TWD.value,
                        "available_at": avail,
                    }
                )
                tr_rows.append(
                    {
                        "date": day,
                        "symbol": sym,
                        "tr_close": round(prev_raw_close * tr_factor, 4),
                        "currency": Currency.TWD.value,
                        "available_at": avail,
                    }
                )
                continue

            # Overnight reference price (adjusted down by cash dividend on ex-date)
            ref_price = prev_raw_close
            if sym == DIVIDEND_SYMBOL and idx == DIVIDEND_EX_DAY_INDEX:
                cum_close = prev_raw_close
                ref_price = cum_close - DIVIDEND_CASH_PER_SHARE
                # Reinvest dividend at ex-date reference price for total-return continuity
                tr_factor *= cum_close / ref_price

            if sym == GAP_SYMBOL and idx == GAP_DAY_INDEX:
                open_price = round(ref_price * (1.0 + GAP_RETURN), 2)
            else:
                overnight_ret = float(rng.normal(0.0, 0.004))
                open_price = round(max(1.0, ref_price * (1.0 + overnight_ret)), 2)

            intraday_ret = float(rng.normal(0.0005, 0.01))
            close_price = round(max(1.0, open_price * (1.0 + intraday_ret)), 2)
            spread = abs(float(rng.normal(0.006, 0.002)))
            high_price = round(max(open_price, close_price) * (1.0 + spread), 2)
            low_price = round(max(0.5, min(open_price, close_price) * (1.0 - spread)), 2)

            lots = int(rng.integers(500, 3000))
            volume_shares = lots * 1000
            turnover_twd = round(close_price * volume_shares, 2)

            price_rows.append(
                {
                    "date": day,
                    "symbol": sym,
                    "open": open_price,
                    "high": high_price,
                    "low": low_price,
                    "close": close_price,
                    "volume": volume_shares,
                    "turnover": turnover_twd,
                    "is_halted": False,
                    "currency": Currency.TWD.value,
                    "available_at": avail,
                }
            )
            tr_rows.append(
                {
                    "date": day,
                    "symbol": sym,
                    "tr_close": round(close_price * tr_factor, 4),
                    "currency": Currency.TWD.value,
                    "available_at": avail,
                }
            )
            prev_raw_close = close_price

    prices_df = pd.DataFrame(price_rows)
    prices_df["volume"] = prices_df["volume"].astype("int64")
    prices_df["is_halted"] = prices_df["is_halted"].astype("bool")
    prices_df["available_at"] = pd.to_datetime(prices_df["available_at"]).dt.tz_convert(TAIPEI_TZ)

    tr_df = pd.DataFrame(tr_rows)
    tr_df["available_at"] = pd.to_datetime(tr_df["available_at"]).dt.tz_convert(TAIPEI_TZ)

    # Point-in-time fundamentals (Q4 period_end = 2023-12-31) with a delayed filer
    period_end = date(2023, 12, 31)
    fundamental_rows: list[dict[str, object]] = []
    for sym_idx, sym in enumerate(SYNTHETIC_COMMON_SYMBOLS):
        filing_idx = (
            DELAYED_FILING_DAY_INDEX if sym == DELAYED_FILING_SYMBOL else NORMAL_FILING_DAY_INDEX
        )
        pub_day = trading_days[filing_idx]
        # Per SPEC Section 6: date-only publication becomes available on next trading day.
        avail_day = trading_days[filing_idx + 1]
        published_at = taipei_dt(pub_day, MARKET_CLOSE_TIME)
        available_at = taipei_dt(avail_day, MARKET_OPEN_TIME)

        fundamental_rows.extend(
            [
                {
                    "symbol": sym,
                    "field": "revenue_yoy",
                    "period_end": period_end,
                    "published_at": published_at,
                    "available_at": available_at,
                    "value": round(0.05 + 0.04 * sym_idx, 4),
                    "revision": 0,
                },
                {
                    "symbol": sym,
                    "field": "roe",
                    "period_end": period_end,
                    "published_at": published_at,
                    "available_at": available_at,
                    "value": round(0.10 + 0.02 * sym_idx, 4),
                    "revision": 0,
                },
                {
                    "symbol": sym,
                    "field": "pe",
                    "period_end": period_end,
                    "published_at": published_at,
                    "available_at": available_at,
                    "value": round(12.0 + 3.0 * sym_idx, 2),
                    "revision": 0,
                },
            ]
        )

    fundamentals_df = pd.DataFrame(fundamental_rows)
    fundamentals_df["published_at"] = pd.to_datetime(fundamentals_df["published_at"]).dt.tz_convert(
        TAIPEI_TZ
    )
    fundamentals_df["available_at"] = pd.to_datetime(fundamentals_df["available_at"]).dt.tz_convert(
        TAIPEI_TZ
    )
    fundamentals_df["revision"] = fundamentals_df["revision"].astype("int64")

    sm_eff_date = trading_days[0]
    sm_avail_at = taipei_dt(trading_days[0], MARKET_OPEN_TIME)
    security_master_df = pd.DataFrame(
        [
            {
                "symbol": sym,
                "market": markets[sym],
                "industry": industries[sym],
                "security_type": security_types[sym],
                "listing_date": date(2015, 1, 5),
                "delisting_date": None,
                "effective_date": sm_eff_date,
                "available_at": sm_avail_at,
                "is_synthetic": True,
            }
            for sym in SYNTHETIC_ALL_SYMBOLS
        ]
    )
    security_master_df["available_at"] = pd.to_datetime(
        security_master_df["available_at"]
    ).dt.tz_convert(TAIPEI_TZ)

    valuation_rows: list[dict[str, object]] = []
    for sym_idx, sym in enumerate(SYNTHETIC_COMMON_SYMBOLS):
        for day in trading_days:
            valuation_rows.append(
                {
                    "date": day,
                    "symbol": sym,
                    "pe": round(12.0 + 2.5 * sym_idx, 2),
                    "pb": round(1.5 + 0.3 * sym_idx, 2),
                    "dividend_yield": round(0.03 + 0.005 * sym_idx, 4),
                    "available_at": taipei_dt(day, MARKET_CLOSE_TIME),
                }
            )
    valuations_df = pd.DataFrame(valuation_rows)
    valuations_df["available_at"] = pd.to_datetime(valuations_df["available_at"]).dt.tz_convert(
        TAIPEI_TZ
    )

    return SyntheticMarketBundle(
        seed=seed,
        trading_days=trading_days,
        prices=prices_df,
        total_return_prices=tr_df,
        fundamentals=fundamentals_df,
        security_master=security_master_df,
        corporate_actions=(dividend_action,),
        valuations=valuations_df,
        currency=Currency.TWD,
        is_synthetic=True,
    )


def build_synthetic_config(*, seed: int = 42) -> AppConfig:
    """Return a validated AppConfig with shortened windows explicitly marked synthetic."""
    return AppConfig.model_validate(
        {
            "experiment": {"name": "synthetic_smoke_v0", "seed": seed, "synthetic": True},
            "data": {"provider": "synthetic", "storage": "memory", "path": "./data/synthetic"},
            "backtest": {
                "start_date": "2024-01-02",
                "end_date": "2024-02-05",
                "initial_capital": 1_000_000,
                "benchmark": SYNTHETIC_BENCHMARK_SYMBOL,
                "rebalance": "weekly",
            },
            "universe": {
                "markets": ["TWSE", "TPEX"],
                "min_listing_days": 5,
                "min_price": 10.0,
                "min_avg_turnover": 1_000_000.0,
                "turnover_window": 5,
            },
            "factors": {
                "normalization": "percentile_rank",
                "missing_policy": "exclude",
                "winsorize": None,
                "items": [
                    {"id": "mom_5", "name": "momentum", "window": 5, "weight": 0.4},
                    {"id": "revenue_yoy", "name": "revenue_yoy", "weight": 0.3},
                    {"id": "roe", "name": "roe", "weight": 0.3},
                ],
            },
            "strategy": {"type": "ranking", "top_k": 2, "exit_rank": 3},
            "portfolio": {
                "weighting": "equal",
                "max_positions": 3,
                "max_position_weight": 0.50,
                "max_industry_weight": 0.60,
                "cash_reserve": 0.0,
                "leverage": 1.0,
            },
            "execution": {
                "price": "next_open",
                "lot_size": 1000,
                "commission_rate": 0.001425,
                "commission_discount": 0.6,
                "min_commission": 20.0,
                "sell_tax": 0.003,
                "slippage": 0.0005,
            },
            "analysis": {
                "forward_periods": [1, 3, 5],
                "quantiles": 2,
                "annualization_days": 252,
                "risk_free_rate": 0.0,
            },
        }
    )
