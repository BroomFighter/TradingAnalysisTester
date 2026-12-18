"""Shared test helpers. No test makes a network call to Alpaca."""

from __future__ import annotations

import sys
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bot.clock import NY, TradingDay, ensure_utc  # noqa: E402
from bot.models import Bar, OptionQuote  # noqa: E402


def make_config(**overrides):
    from bot.config import AppConfig, config_from_dict

    data = AppConfig().model_dump()
    for dotted, value in overrides.items():
        parts = dotted.split("__")
        node = data
        for part in parts[:-1]:
            node = node[part]
        node[parts[-1]] = value
    return config_from_dict(data)


def at_ny(day: date, hour: int, minute: int = 0, second: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute, second), tzinfo=NY).astimezone(timezone.utc)


def make_bar(ts: datetime, close: str | Decimal | float, *, open_=None, high=None, low=None, volume="1000", symbol="QQQ") -> Bar:
    c = Decimal(str(close))
    o = Decimal(str(open_)) if open_ is not None else c
    h = Decimal(str(high)) if high is not None else max(o, c) + Decimal("0.10")
    l = Decimal(str(low)) if low is not None else min(o, c) - Decimal("0.10")
    return Bar(symbol=symbol, timestamp=ensure_utc(ts), open=o, high=h, low=l, close=c, volume=Decimal(str(volume)))


def make_quote(ts: datetime, bid: str | float, ask: str | float, symbol="QQQ261218C00612000") -> OptionQuote:
    return OptionQuote(symbol=symbol, timestamp=ensure_utc(ts), bid=Decimal(str(bid)), ask=Decimal(str(ask)))


class FakeClock:
    """A deterministic clock. sleep() moves time forward instead of waiting."""

    def __init__(self, start: datetime):
        self.now = ensure_utc(start)
        self.sleeps: list[float] = []

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now = self.now + timedelta(seconds=seconds)

    def set(self, moment: datetime) -> None:
        value = ensure_utc(moment)
        if value > self.now:
            self.now = value

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.advance(seconds)


@pytest.fixture
def day() -> date:
    return date(2026, 12, 17)


@pytest.fixture
def clock(day) -> FakeClock:
    return FakeClock(at_ny(day, 9, 30))


def normal_day(day: date) -> TradingDay:
    return TradingDay.normal(day)
