"""Shared value objects and exact price rounding."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, date
from decimal import Decimal, ROUND_FLOOR, ROUND_HALF_UP
from typing import Any, Optional

from .clock import ensure_utc

PRICE_STEP = Decimal("0.01")
ONE_HUNDRED = Decimal("100")


def D(value: Any) -> Decimal:
    """Convert a number or numeric string to Decimal without float noise."""
    if isinstance(value, Decimal):
        return value
    if value is None:
        return Decimal("0")
    return Decimal(str(value))


def round_price(value: Decimal) -> Decimal:
    """Round a money or option price to the $0.01 option price step."""
    return D(value).quantize(PRICE_STEP, rounding=ROUND_HALF_UP)


def floor_int(value: Decimal) -> int:
    return int(D(value).to_integral_value(rounding=ROUND_FLOOR))


def decimal_to_str(value: Optional[Decimal]) -> Optional[str]:
    if value is None:
        return None
    return format(D(value), "f")


@dataclass(frozen=True)
class Bar:
    """One closed 1-minute QQQ bar from regular trading hours."""

    symbol: str
    timestamp: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    source: str = "IEX"

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", ensure_utc(self.timestamp))
        for name in ("open", "high", "low", "close", "volume"):
            object.__setattr__(self, name, D(getattr(self, name)))

    @property
    def typical_price(self) -> Decimal:
        return (self.high + self.low + self.close) / Decimal("3")

    @property
    def session_date(self) -> date:
        from .clock import to_ny

        return to_ny(self.timestamp).date()

    @property
    def close_time(self) -> datetime:
        """The instant the bar is complete: one minute after its start stamp."""
        from datetime import timedelta

        return self.timestamp + timedelta(minutes=1)

    def to_dict(self) -> dict:
        return {
            "symbol": self.symbol,
            "timestamp": self.timestamp.isoformat(),
            "open": decimal_to_str(self.open),
            "high": decimal_to_str(self.high),
            "low": decimal_to_str(self.low),
            "close": decimal_to_str(self.close),
            "volume": decimal_to_str(self.volume),
            "source": self.source,
        }


@dataclass(frozen=True)
class OptionQuote:
    """A bid/ask quote for one option contract."""

    symbol: str
    timestamp: datetime
    bid: Decimal
    ask: Decimal
    feed: str = "indicative"

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", ensure_utc(self.timestamp))
        object.__setattr__(self, "bid", D(self.bid))
        object.__setattr__(self, "ask", D(self.ask))

    @property
    def crossed(self) -> bool:
        return self.ask < self.bid

    @property
    def has_zero_bid(self) -> bool:
        return self.bid <= 0

    @property
    def is_valid_mark(self) -> bool:
        return self.ask > 0 and self.bid > 0 and self.ask >= self.bid

    @property
    def mid_raw(self) -> Decimal:
        return (self.bid + self.ask) / Decimal("2")

    @property
    def mid(self) -> Decimal:
        """Mark price rounded to the option price step."""
        return round_price(self.mid_raw)

    @property
    def spread(self) -> Decimal:
        return self.ask - self.bid

    def to_dict(self) -> dict:
        return {
            "symbol": self.symbol,
            "timestamp": self.timestamp.isoformat(),
            "bid": decimal_to_str(self.bid),
            "ask": decimal_to_str(self.ask),
            "mid": decimal_to_str(self.mid),
            "spread": decimal_to_str(self.spread),
            "feed": self.feed,
        }


@dataclass(frozen=True)
class OptionContractInfo:
    """One option contract from the broker's contract list."""

    symbol: str
    underlying_symbol: str
    expiration_date: date
    strike_price: Decimal
    contract_type: str  # "call" or "put"
    tradable: bool = True
    status: str = "active"

    def to_dict(self) -> dict:
        return {
            "symbol": self.symbol,
            "underlying_symbol": self.underlying_symbol,
            "expiration_date": self.expiration_date.isoformat(),
            "strike_price": decimal_to_str(self.strike_price),
            "contract_type": self.contract_type,
            "tradable": self.tradable,
            "status": self.status,
        }


@dataclass
class Signal:
    """A fresh cross of all four lines, taken or rejected."""

    timestamp: datetime
    direction: str  # CALL or PUT
    close: Decimal
    bar: Bar
    indicators: dict
    distances_dollars: dict
    distances_pct: dict
    previous_close: Decimal
    previous_above_all: bool
    previous_below_all: bool
    current_above_all: bool
    current_below_all: bool
    reason: str = "PENDING"
    taken: bool = False
    guards: list = field(default_factory=list)
    detail: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "timestamp": self.timestamp.isoformat(),
            "direction": self.direction,
            "close": decimal_to_str(self.close),
            "bar": self.bar.to_dict(),
            "indicators": {k: decimal_to_str(v) if isinstance(v, Decimal) else v for k, v in self.indicators.items()},
            "distances_dollars": {k: decimal_to_str(v) for k, v in self.distances_dollars.items()},
            "distances_pct": {k: decimal_to_str(v) for k, v in self.distances_pct.items()},
            "previous_close": decimal_to_str(self.previous_close),
            "previous_above_all": self.previous_above_all,
            "previous_below_all": self.previous_below_all,
            "current_above_all": self.current_above_all,
            "current_below_all": self.current_below_all,
            "reason": self.reason,
            "taken": self.taken,
            "guards": list(self.guards),
            "detail": dict(self.detail),
        }
