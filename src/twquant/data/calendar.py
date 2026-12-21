"""Taiwan equity market trading calendar (Asia/Taipei)."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Iterable
from datetime import date, datetime, timedelta

import pandas as pd

from twquant.data.schemas import MARKET_CLOSE_TIME, MARKET_OPEN_TIME
from twquant.domain import TAIPEI_TZ


class TaiwanTradingCalendar:
    """Trading calendar supporting explicit exchange sessions or holiday rules.

    Two deterministic modes:
    1. **Explicit sessions** (``from_trading_days`` / ``from_dataframe``): uses exact
       observed exchange trading dates (accurately capturing typhoon closures and
       historical Saturday make-up sessions).
    2. **Rule-based** (``holidays`` + ``extra_trading_days``): weekdays excluding
       explicit holidays plus any Saturday make-up sessions.
    """

    def __init__(
        self,
        *,
        holidays: Iterable[date] = (),
        extra_trading_days: Iterable[date] = (),
        explicit_trading_days: Iterable[date] | None = None,
    ) -> None:
        self._holidays: frozenset[date] = frozenset(self._check_dates(holidays, "holidays"))
        self._extra_trading_days: frozenset[date] = frozenset(
            self._check_dates(extra_trading_days, "extra_trading_days")
        )
        if explicit_trading_days is not None:
            sorted_days = tuple(
                sorted(set(self._check_dates(explicit_trading_days, "explicit_trading_days")))
            )
            if not sorted_days:
                raise ValueError("explicit_trading_days must not be empty")
            self._explicit_days: tuple[date, ...] | None = sorted_days
            self._explicit_set: frozenset[date] = frozenset(sorted_days)
        else:
            self._explicit_days = None
            self._explicit_set = frozenset()

    @classmethod
    def from_trading_days(cls, trading_days: Iterable[date]) -> TaiwanTradingCalendar:
        """Create a calendar backed strictly by observed trading sessions."""
        return cls(explicit_trading_days=trading_days)

    @classmethod
    def from_dataframe(cls, df: pd.DataFrame) -> TaiwanTradingCalendar:
        """Build a calendar from a canonical ``trading_calendar`` DataFrame."""
        if "date" not in df.columns or "is_trading_day" not in df.columns:
            raise ValueError("trading_calendar DataFrame requires 'date' and 'is_trading_day'")
        active = df[df["is_trading_day"].astype(bool)]["date"]
        days = [d.date() if isinstance(d, datetime | pd.Timestamp) else d for d in active.tolist()]
        return cls.from_trading_days(days)

    @staticmethod
    def _check_date(day: date, name: str) -> date:
        if not isinstance(day, date) or isinstance(day, datetime):
            raise TypeError(f"{name} must be a datetime.date, got {type(day).__name__}")
        return day

    @classmethod
    def _check_dates(cls, days: Iterable[date], name: str) -> list[date]:
        return [cls._check_date(d, name) for d in days]

    def is_trading_day(self, day: date) -> bool:
        """Return True if Taiwan equities trade on ``day``."""
        day = self._check_date(day, "day")
        if self._explicit_days is not None:
            return day in self._explicit_set
        if day in self._extra_trading_days:
            return True
        if day in self._holidays:
            return False
        return day.weekday() < 5

    def trading_days(self, start_date: date, end_date: date) -> tuple[date, ...]:
        """Return all trading days in the closed interval ``[start_date, end_date]``."""
        start_date = self._check_date(start_date, "start_date")
        end_date = self._check_date(end_date, "end_date")
        if end_date < start_date:
            raise ValueError(f"end_date ({end_date}) must be >= start_date ({start_date})")

        if self._explicit_days is not None:
            lo = bisect_left(self._explicit_days, start_date)
            hi = bisect_right(self._explicit_days, end_date)
            return self._explicit_days[lo:hi]

        result: list[date] = []
        current = start_date
        while current <= end_date:
            if self.is_trading_day(current):
                result.append(current)
            current += timedelta(days=1)
        return tuple(result)

    def next_trading_day(self, day: date) -> date:
        """Return the earliest trading day strictly after ``day``."""
        day = self._check_date(day, "day")
        if self._explicit_days is not None:
            idx = bisect_right(self._explicit_days, day)
            if idx >= len(self._explicit_days):
                raise ValueError(f"No trading day available after {day} in explicit calendar")
            return self._explicit_days[idx]

        candidate = day + timedelta(days=1)
        for _ in range(366):
            if self.is_trading_day(candidate):
                return candidate
            candidate += timedelta(days=1)
        raise ValueError(f"Unable to find next trading day within 366 days after {day}")

    def previous_trading_day(self, day: date) -> date:
        """Return the latest trading day strictly before ``day``."""
        day = self._check_date(day, "day")
        if self._explicit_days is not None:
            idx = bisect_left(self._explicit_days, day) - 1
            if idx < 0:
                raise ValueError(f"No trading day available before {day} in explicit calendar")
            return self._explicit_days[idx]

        candidate = day - timedelta(days=1)
        for _ in range(366):
            if self.is_trading_day(candidate):
                return candidate
            candidate -= timedelta(days=1)
        raise ValueError(f"Unable to find previous trading day within 366 days before {day}")

    def shift_trading_days(self, day: date, offset: int) -> date:
        """Shift ``day`` by ``offset`` trading days (negative for lookback)."""
        day = self._check_date(day, "day")
        if isinstance(offset, bool) or not isinstance(offset, int):
            raise TypeError(f"offset must be an integer, got {type(offset).__name__}")
        current = day
        if offset > 0:
            for _ in range(offset):
                current = self.next_trading_day(current)
        elif offset < 0:
            for _ in range(-offset):
                current = self.previous_trading_day(current)
        return current

    def market_open(self, day: date) -> datetime:
        """Return Taiwan market open timestamp (09:00 Asia/Taipei) for ``day``."""
        day = self._check_date(day, "day")
        return datetime.combine(day, MARKET_OPEN_TIME, tzinfo=TAIPEI_TZ)

    def market_close(self, day: date) -> datetime:
        """Return Taiwan market close timestamp (13:30 Asia/Taipei) for ``day``."""
        day = self._check_date(day, "day")
        return datetime.combine(day, MARKET_CLOSE_TIME, tzinfo=TAIPEI_TZ)

    def latest_available_trading_day(self, as_of: datetime) -> date | None:
        """Return the latest market trading session whose daily close is available at ``as_of``.

        - On a trading day at or after market close (13:30 Asia/Taipei): returns ``as_of.date()``.
        - On a trading day before market close (pre-market / intraday), weekend, or holiday:
          returns the most recent prior trading day, or ``None`` if ``as_of`` precedes the
          earliest trading day in an explicit calendar.
        """
        cutoff = as_of.astimezone(TAIPEI_TZ)
        day = cutoff.date()
        if self.is_trading_day(day) and cutoff >= self.market_close(day):
            return day
        try:
            return self.previous_trading_day(day)
        except ValueError:
            return None

    def latest_trading_days(self, on_or_before: date, count: int) -> tuple[date, ...]:
        """Return up to ``count`` most recent market trading sessions on or before ``on_or_before``.

        If an explicit calendar contains fewer than ``count`` sessions on or before
        ``on_or_before``, returns all available sessions in ascending order without raising.
        """
        on_or_before = self._check_date(on_or_before, "on_or_before")
        if isinstance(count, bool) or not isinstance(count, int) or count <= 0:
            raise ValueError(f"count must be a positive integer, got {count!r}")

        if self._explicit_days is not None:
            hi = bisect_right(self._explicit_days, on_or_before)
            if hi == 0:
                return ()
            lo = max(0, hi - count)
            return self._explicit_days[lo:hi]

        sessions: list[date] = []
        current = on_or_before
        while len(sessions) < count:
            if self.is_trading_day(current):
                sessions.append(current)
            current -= timedelta(days=1)
        sessions.reverse()
        return tuple(sessions)
