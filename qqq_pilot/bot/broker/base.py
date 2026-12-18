"""Broker-neutral types and interface.

The engine, fake broker and Alpaca adapter all speak these types. That keeps the
strategy, exits and journal identical in live paper mode, replay and tests.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from ..clock import ensure_utc
from ..models import D, OptionContractInfo, round_price

ORDER_OPEN_STATUSES = frozenset(
    {"new", "accepted", "pending_new", "partially_filled", "pending_cancel", "pending_replace", "held", "calculated", "accepted_for_bidding", "stopped"}
)
ORDER_TERMINAL_STATUSES = frozenset({"filled", "canceled", "expired", "rejected", "replaced", "done_for_day", "suspended"})


def order_is_open(status: str) -> bool:
    return str(status).lower() in ORDER_OPEN_STATUSES


def order_is_terminal(status: str) -> bool:
    return str(status).lower() in ORDER_TERMINAL_STATUSES


@dataclass
class BrokerAccount:
    status: str = "ACTIVE"
    trading_blocked: bool = False
    account_blocked: bool = False
    equity: Decimal = Decimal("100000")
    last_equity: Decimal = Decimal("100000")
    options_buying_power: Decimal = Decimal("100000")
    options_trading_level: int = 3
    pattern_day_trader: bool = False
    daytrade_count: int = 0

    def __post_init__(self) -> None:
        self.equity = D(self.equity)
        self.last_equity = D(self.last_equity)
        self.options_buying_power = D(self.options_buying_power)
        self.options_trading_level = int(self.options_trading_level or 0)

    @property
    def active(self) -> bool:
        return str(self.status).upper() == "ACTIVE" and not self.trading_blocked and not self.account_blocked


@dataclass
class BrokerClock:
    timestamp: datetime
    is_open: bool
    next_open: Optional[datetime] = None
    next_close: Optional[datetime] = None

    def __post_init__(self) -> None:
        self.timestamp = ensure_utc(self.timestamp)
        if self.next_open is not None:
            self.next_open = ensure_utc(self.next_open)
        if self.next_close is not None:
            self.next_close = ensure_utc(self.next_close)


@dataclass
class BrokerQuote:
    symbol: str
    timestamp: datetime
    bid: Decimal
    ask: Decimal
    feed: str = "indicative"

    def __post_init__(self) -> None:
        self.timestamp = ensure_utc(self.timestamp)
        self.bid = D(self.bid)
        self.ask = D(self.ask)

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
        return round_price(self.mid_raw)

    @property
    def spread(self) -> Decimal:
        return self.ask - self.bid

    def to_dict(self) -> dict:
        return {
            "symbol": self.symbol,
            "timestamp": self.timestamp.isoformat(),
            "bid": str(self.bid),
            "ask": str(self.ask),
            "mid": str(self.mid),
            "spread": str(self.spread),
            "feed": self.feed,
        }


@dataclass
class BrokerOrder:
    id: str
    client_order_id: Optional[str]
    symbol: str
    side: str
    qty: int
    order_type: str
    status: str
    position_intent: Optional[str] = None
    limit_price: Optional[Decimal] = None
    stop_price: Optional[Decimal] = None
    filled_qty: int = 0
    filled_avg_price: Optional[Decimal] = None
    submitted_at: Optional[datetime] = None
    filled_at: Optional[datetime] = None
    canceled_at: Optional[datetime] = None
    replaced_by: Optional[str] = None
    replaces: Optional[str] = None

    def __post_init__(self) -> None:
        for name in ("limit_price", "stop_price", "filled_avg_price"):
            value = getattr(self, name)
            if value is not None:
                setattr(self, name, D(value))
        for name in ("submitted_at", "filled_at", "canceled_at"):
            value = getattr(self, name)
            if value is not None:
                setattr(self, name, ensure_utc(value))

    @property
    def is_open(self) -> bool:
        return order_is_open(self.status)

    @property
    def is_terminal(self) -> bool:
        return order_is_terminal(self.status)

    def to_dict(self) -> dict:
        return {
            "order_id": self.id,
            "client_order_id": self.client_order_id,
            "symbol": self.symbol,
            "side": self.side,
            "qty": self.qty,
            "order_type": self.order_type,
            "status": self.status,
            "position_intent": self.position_intent,
            "limit_price": self.limit_price,
            "stop_price": self.stop_price,
            "filled_qty": self.filled_qty,
            "filled_avg_price": self.filled_avg_price,
            "submitted_at": self.submitted_at.isoformat() if self.submitted_at else None,
            "filled_at": self.filled_at.isoformat() if self.filled_at else None,
            "canceled_at": self.canceled_at.isoformat() if self.canceled_at else None,
            "replaced_by": self.replaced_by,
            "replaces": self.replaces,
        }


@dataclass
class BrokerPosition:
    symbol: str
    qty: Decimal
    avg_entry_price: Decimal
    asset_class: str = "us_option"

    def __post_init__(self) -> None:
        self.qty = D(self.qty)
        self.avg_entry_price = D(self.avg_entry_price)


class Broker(ABC):
    """All methods used by the bot. No method can enable live trading."""

    @abstractmethod
    def get_account(self) -> BrokerAccount: ...

    @abstractmethod
    def get_clock(self) -> BrokerClock: ...

    @abstractmethod
    def get_calendar(self, start: Optional[date] = None, end: Optional[date] = None): ...

    @abstractmethod
    def get_option_contracts(self, underlying: str, expiration_gte: date, expiration_lte: date) -> list[OptionContractInfo]: ...

    @abstractmethod
    def get_latest_quote(self, symbol: str) -> Optional[BrokerQuote]: ...

    @abstractmethod
    def submit_limit_order(self, symbol: str, qty: int, limit_price: Decimal, side: str, position_intent: str, client_order_id: str) -> BrokerOrder: ...

    @abstractmethod
    def submit_market_order(self, symbol: str, qty: int, side: str, position_intent: str, client_order_id: str) -> BrokerOrder: ...

    @abstractmethod
    def submit_stop_order(self, symbol: str, qty: int, stop_price: Decimal, side: str, position_intent: str, client_order_id: str) -> BrokerOrder: ...

    @abstractmethod
    def replace_order(self, order_id: str, *, limit_price: Optional[Decimal] = None, stop_price: Optional[Decimal] = None, client_order_id: Optional[str] = None) -> BrokerOrder: ...

    @abstractmethod
    def cancel_order(self, order_id: str) -> None: ...

    @abstractmethod
    def get_order(self, order_id: str) -> BrokerOrder: ...

    @abstractmethod
    def get_positions(self) -> list[BrokerPosition]: ...

    @abstractmethod
    def get_open_orders(self) -> list[BrokerOrder]: ...

    @abstractmethod
    def close_position(self, symbol: str) -> BrokerOrder: ...
