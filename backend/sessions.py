"""Trading sessions, market hours and holidays (UTC storage, Dubai display).

US stock hours are evaluated in America/New_York so daylight saving time is
handled. TradingView's free tier delays US stock quotes by about 15 minutes;
that delay is documented in market_hours_note and reflected in the feed's
staleness thresholds, but the exchange hours themselves are real.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from backend.timeutil import UTC, to_utc

# Session windows in UTC hours. London/NY move by an hour with DST; we use fixed
# UTC hours and document the one-hour edge case in ASSUMPTIONS.md.
SESSIONS = {
    "Asia": (0, 8),
    "London": (7, 16),
    "New York": (12, 21),
}
FX_WEEKEND_CLOSE = (4, 21)  # Friday 21:00 UTC
FX_WEEKEND_OPEN = (6, 22)   # Sunday 22:00 UTC

NY_TZ = ZoneInfo("America/New_York")
LONDON_TZ = ZoneInfo("Europe/London")

# US market holidays (NYSE). Extended each year when the calendar is published.
US_HOLIDAYS = {
    date(2026, 1, 1), date(2026, 1, 19), date(2026, 2, 16), date(2026, 4, 3),
    date(2026, 5, 25), date(2026, 6, 19), date(2026, 7, 3), date(2026, 9, 7),
    date(2026, 11, 26), date(2026, 12, 25),
    date(2027, 1, 1), date(2027, 1, 18), date(2027, 2, 15), date(2027, 3, 26),
    date(2027, 5, 31), date(2027, 6, 18), date(2027, 7, 5), date(2027, 9, 6),
    date(2027, 11, 25), date(2027, 12, 24),
}

# European (Xetra/DAX) holidays are a subset; reuse US list plus German ones.
EU_HOLIDAYS = US_HOLIDAYS | {
    date(2026, 4, 6), date(2026, 5, 1), date(2026, 5, 14), date(2026, 5, 25),
    date(2026, 10, 3), date(2026, 12, 24), date(2026, 12, 31),
}


def in_session(dt: datetime, name: str) -> bool:
    start, end = SESSIONS[name]
    hour = to_utc(dt).hour
    return start <= hour < end


def active_sessions(dt: datetime) -> list[str]:
    return [n for n in SESSIONS if in_session(dt, n)]


def is_fx_open(dt: datetime) -> bool:
    dt = to_utc(dt)
    wd = dt.weekday()
    hour = dt.hour
    if wd == 5:
        return False
    if wd == 4 and hour >= FX_WEEKEND_CLOSE[1]:
        return False
    if wd == 6 and hour < FX_WEEKEND_OPEN[1]:
        return False
    return True


def is_crypto_open(dt: datetime) -> bool:
    return True


def is_us_stock_open(dt: datetime) -> bool:
    local = to_utc(dt).astimezone(NY_TZ)
    if local.weekday() >= 5 or local.date() in US_HOLIDAYS:
        return False
    minutes = local.hour * 60 + local.minute
    return 9 * 60 + 30 <= minutes < 16 * 60  # 09:30-16:00 ET


def is_eu_index_open(dt: datetime) -> bool:
    local = to_utc(dt).astimezone(LONDON_TZ)  # CET/CEST handled via London? use Berlin instead
    # Actually use Berlin time for DAX
    berlin = ZoneInfo("Europe/Berlin")
    local = to_utc(dt).astimezone(berlin)
    if local.weekday() >= 5 or local.date() in EU_HOLIDAYS:
        return False
    minutes = local.hour * 60 + local.minute
    return 9 * 60 <= minutes < 17 * 60 + 30  # 09:00-17:30 CET


def market_open(market: str, dt: datetime) -> bool:
    if market == "crypto":
        return True
    if market == "stocks":
        return is_us_stock_open(dt)
    if market == "indices":
        # US indices follow US hours; GER40 follows EU hours but we keep a single
        # conservative rule: open if either US or EU is open.
        return is_us_stock_open(dt) or is_eu_index_open(dt)
    return is_fx_open(dt)


def market_hours_note(market: str, dt: datetime) -> str:
    if market == "crypto":
        return "Crypto trades 24/7."
    if market == "stocks":
        local_now = to_utc(dt).astimezone(NY_TZ)
        return ("US stocks trade 09:30-16:00 New York time "
                f"({local_now.strftime('%Z')}); free TradingView data is delayed ~15 minutes.")
    if market == "indices":
        return ("US indices follow US hours; DAX follows 09:00-17:30 Berlin time. "
                "Free TradingView data is delayed ~15 minutes.")
    return "FX, metals and energy trade Sunday 22:00 to Friday 21:00 UTC."


def next_market_open(market: str, dt: datetime) -> datetime | None:
    dt = to_utc(dt)
    if market_open(market, dt):
        return dt
    for minutes in range(15, 60 * 24 * 4, 15):
        candidate = dt + timedelta(minutes=minutes)
        if market_open(market, candidate):
            return candidate
    return None


def session_bounds_utc(day: date, name: str) -> tuple[datetime, datetime]:
    start, end = SESSIONS[name]
    return (datetime.combine(day, time(start), tzinfo=UTC),
            datetime.combine(day, time(end), tzinfo=UTC))
