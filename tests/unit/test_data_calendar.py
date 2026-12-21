"""Unit tests for TaiwanTradingCalendar and PIT publication availability rules."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pandas as pd
import pytest

from twquant.data.calendar import TaiwanTradingCalendar
from twquant.data.schemas import resolve_fundamental_available_at
from twquant.domain import TAIPEI_TZ
from twquant.interfaces import TradingCalendar


def test_rule_based_calendar_holidays_and_makeup_saturday() -> None:
    cal = TaiwanTradingCalendar(
        holidays=(date(2024, 1, 1), date(2024, 2, 8), date(2024, 2, 9)),
        extra_trading_days=(date(2024, 2, 17),),  # hypothetical Saturday make-up
    )
    assert isinstance(cal, TradingCalendar)

    assert cal.is_trading_day(date(2024, 1, 1)) is False
    assert cal.is_trading_day(date(2024, 1, 2)) is True
    assert cal.is_trading_day(date(2024, 1, 6)) is False  # normal Saturday
    assert cal.is_trading_day(date(2024, 2, 17)) is True  # make-up Saturday

    assert cal.next_trading_day(date(2023, 12, 29)) == date(2024, 1, 2)
    assert cal.previous_trading_day(date(2024, 1, 2)) == date(2023, 12, 29)
    assert cal.shift_trading_days(date(2024, 1, 2), 2) == date(2024, 1, 4)
    assert cal.shift_trading_days(date(2024, 1, 4), -2) == date(2024, 1, 2)

    open_dt = cal.market_open(date(2024, 1, 2))
    close_dt = cal.market_close(date(2024, 1, 2))
    assert open_dt.tzinfo == TAIPEI_TZ
    assert (open_dt.hour, open_dt.minute) == (9, 0)
    assert (close_dt.hour, close_dt.minute) == (13, 30)


def test_explicit_calendar_from_dataframe_captures_typhoon_closure() -> None:
    cal_df = pd.DataFrame(
        {
            "date": [
                date(2024, 7, 23),
                date(2024, 7, 24),  # typhoon closure
                date(2024, 7, 25),
                date(2024, 7, 26),
            ],
            "is_trading_day": [True, False, True, True],
        }
    )
    cal = TaiwanTradingCalendar.from_dataframe(cal_df)
    assert cal.is_trading_day(date(2024, 7, 24)) is False
    assert cal.next_trading_day(date(2024, 7, 23)) == date(2024, 7, 25)
    assert cal.previous_trading_day(date(2024, 7, 25)) == date(2024, 7, 23)
    assert cal.trading_days(date(2024, 7, 23), date(2024, 7, 26)) == (
        date(2024, 7, 23),
        date(2024, 7, 25),
        date(2024, 7, 26),
    )

    with pytest.raises(ValueError, match="No trading day available after"):
        cal.next_trading_day(date(2024, 7, 26))


def test_resolve_fundamental_available_at_enforces_next_trading_day_and_no_fallback() -> None:
    cal = TaiwanTradingCalendar(holidays=(date(2024, 1, 1),))

    # Unknown publication date MUST return None (never fall back to period_end)
    assert resolve_fundamental_available_at(None, cal) is None
    assert resolve_fundamental_available_at(pd.NaT, cal) is None

    # Date-only publication on Friday 2023-12-29 -> next trading day is Tue 2024-01-02 09:00+08:00
    avail = resolve_fundamental_available_at(date(2023, 12, 29), cal)
    assert avail == datetime(2024, 1, 2, 9, 0, tzinfo=TAIPEI_TZ)

    # Exact timezone-aware timestamp normalized to Asia/Taipei
    exact_utc = datetime(2024, 1, 2, 6, 15, tzinfo=UTC)
    exact_avail = resolve_fundamental_available_at(exact_utc, cal)
    assert exact_avail == datetime(2024, 1, 2, 14, 15, tzinfo=TAIPEI_TZ)

    # Naive datetime must raise ValueError
    with pytest.raises(ValueError, match="timezone-aware"):
        resolve_fundamental_available_at(datetime(2024, 1, 2, 14, 15), cal)
