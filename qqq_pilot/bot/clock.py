"""Time zone helpers and market session windows.

New York time controls trading sessions. Dubai time is shown alongside it in logs.
Zoneinfo uses the tzdata package on Windows, so daylight saving changes are handled.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Dict, Iterable, Optional
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
DUBAI = ZoneInfo("Asia/Dubai")
UTC = timezone.utc


def utc_now() -> datetime:
    return datetime.now(UTC)


def ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def to_ny(value: datetime) -> datetime:
    return ensure_utc(value).astimezone(NY)


def to_dubai(value: datetime) -> datetime:
    return ensure_utc(value).astimezone(DUBAI)


def dual_time(value: datetime) -> str:
    """Format one instant in New York and Dubai time for logs and trade cards."""
    ny = to_ny(value)
    dxb = to_dubai(value)
    return f"{ny:%Y-%m-%d %H:%M:%S %Z} / {dxb:%Y-%m-%d %H:%M:%S %Z}"


@dataclass(frozen=True)
class TradingDay:
    """One market session with its open and close instants in UTC."""

    date: date
    open: datetime
    close: datetime

    @classmethod
    def normal(cls, day: date, open_time: time = time(9, 30), close_time: time = time(16, 0)) -> "TradingDay":
        return cls(
            date=day,
            open=datetime.combine(day, open_time, tzinfo=NY).astimezone(UTC),
            close=datetime.combine(day, close_time, tzinfo=NY).astimezone(UTC),
        )

    @property
    def duration_minutes(self) -> float:
        return (self.close - self.open).total_seconds() / 60.0


class SessionSchedule:
    """Answer questions about entry, flatten and expiry windows.

    If a date is not in the calendar, weekdays use regular hours 09:30-16:00 New York time.
    Weekends are closed. Early-close days come from the broker calendar.
    """

    def __init__(self, days: Optional[Iterable[TradingDay]] = None):
        self._days: Dict[date, TradingDay] = {}
        for day in days or ():
            self.add(day)

    def add(self, day: TradingDay) -> None:
        self._days[day.date] = day

    def day_for(self, day: date) -> Optional[TradingDay]:
        if day in self._days:
            return self._days[day]
        if day.weekday() >= 5:
            return None
        return TradingDay.normal(day)

    def trading_days(self, start: date, end: date) -> list[TradingDay]:
        result: list[TradingDay] = []
        cursor = start
        while cursor <= end:
            found = self.day_for(cursor)
            if found is not None:
                result.append(found)
            cursor += timedelta(days=1)
        return result

    def previous_trading_days(self, day: date, count: int) -> list[TradingDay]:
        result: list[TradingDay] = []
        cursor = day - timedelta(days=1)
        while len(result) < count:
            found = self.day_for(cursor)
            if found is not None:
                result.append(found)
            cursor -= timedelta(days=1)
        result.reverse()
        return result

    def next_trading_day(self, day: date) -> Optional[TradingDay]:
        cursor = day + timedelta(days=1)
        for _ in range(30):
            found = self.day_for(cursor)
            if found is not None:
                return found
            cursor += timedelta(days=1)
        return None

    def day_containing(self, moment: datetime) -> Optional[TradingDay]:
        """Return the session whose regular hours contain this instant."""
        local_ny = to_ny(moment)
        day = self.day_for(local_ny.date())
        if day is None:
            return None
        instant = ensure_utc(moment)
        if day.open <= instant < day.close:
            return day
        return None

    def is_regular_bar_time(self, moment: datetime) -> bool:
        """True if a 1-minute bar timestamp is inside regular trading hours."""
        local_ny = to_ny(moment)
        day = self.day_for(local_ny.date())
        if day is None:
            return False
        instant = ensure_utc(moment)
        return day.open <= instant < day.close

    @staticmethod
    def _first_entry(day: TradingDay, cfg) -> datetime:
        return day.open + timedelta(minutes=cfg.session.first_entry_minutes_after_open)

    @staticmethod
    def _last_entry(day: TradingDay, cfg) -> datetime:
        return day.close - timedelta(minutes=cfg.session.last_entry_minutes_before_close)

    @staticmethod
    def flatten_time(day: TradingDay, cfg) -> datetime:
        return day.close - timedelta(minutes=cfg.session.flatten_minutes_before_close)

    @staticmethod
    def expiration_open_cutoff(day: TradingDay, cfg) -> datetime:
        return day.close - timedelta(
            minutes=cfg.session.expiration_day_open_cutoff_minutes_before_close
        )

    @staticmethod
    def expiration_flatten_time(day: TradingDay, cfg) -> datetime:
        return day.close - timedelta(
            minutes=cfg.session.expiration_day_flatten_minutes_before_close
        )

    def entry_window(self, day: TradingDay, cfg) -> tuple[datetime, datetime]:
        return self._first_entry(day, cfg), self._last_entry(day, cfg)

    def entry_window_status(self, moment: datetime, cfg) -> str:
        """Return ALLOWED, BEFORE_WINDOW, AFTER_WINDOW or CLOSED."""
        instant = ensure_utc(moment)
        ny = to_ny(instant)
        day = self.day_for(ny.date())
        if day is None:
            return "CLOSED"
        if instant < day.open:
            return "BEFORE_WINDOW"
        if instant >= day.close:
            return "AFTER_WINDOW"
        start, end = self.entry_window(day, cfg)
        if instant < start:
            return "BEFORE_WINDOW"
        if instant > end:
            return "AFTER_WINDOW"
        return "ALLOWED"

    def flatten_time_for(self, moment: datetime, cfg) -> Optional[datetime]:
        day = self.day_containing(moment)
        if day is None:
            return None
        return self.flatten_time(day, cfg)


def bars_to_rth_only(bars: Iterable, schedule: SessionSchedule) -> list:
    """Keep only bars stamped inside regular trading hours."""
    return [bar for bar in bars if schedule.is_regular_bar_time(bar.timestamp)]
