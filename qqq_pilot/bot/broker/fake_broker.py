"""In-memory broker for tests, replay and local engine checks.

It never uses random prices. Scenarios decide fills, rejections and partial fills.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Callable, Iterable, Optional

from ..clock import TradingDay, ensure_utc, utc_now
from ..errors import BrokerError
from ..models import D, OptionContractInfo
from .base import (
    Broker,
    BrokerAccount,
    BrokerClock,
    BrokerOrder,
    BrokerPosition,
    BrokerQuote,
    order_is_terminal,
)

FAKE_CALENDAR_START = date(2020, 1, 1)
FAKE_CALENDAR_END = date(2035, 12, 31)


class FakeBroker(Broker):
    """A deterministic paper broker double.

    Scenario keys:
      entry_fill: "full" | "partial" | "none" | "reject"
      entry_fill_ratio: fraction filled for "partial" (default 0.5)
      entry_fill_price: optional fill price; default is the entry limit price
      entry_reject: raise BrokerError on entry submit
      exit_limit_fill: fill a sell limit at once (default True)
      exit_limit_fill_after_reprices: int; fill only after this many re-prices
      exit_limit_fill_price: optional sell limit fill price; default limit
      exit_limit_fill_on_cancel: sell limit fills while cancel is requested
      exit_requires_market: every sell limit stays open until market order
      exit_market_fill: fill market sells (default True)
      exit_market_fill_price: optional market fill price; default current bid
      reject_stops: reject new protective stops with BrokerError
      reject_stop_replace: reject stop replacements with BrokerError
      stop_fill_on_cancel: protective stop fills when cancel is requested
      stop_fill_price: optional stop fill price; default stop price
      close_position_fails: close_position raises BrokerError
      get_order_fails: get_order raises BrokerError (not used by default)
    """

    def __init__(
        self,
        *,
        account: Optional[BrokerAccount] = None,
        contracts: Optional[Iterable[OptionContractInfo]] = None,
        quotes: Optional[dict[str, BrokerQuote]] = None,
        calendar: Optional[Iterable[TradingDay]] = None,
        now_fn: Optional[Callable[[], datetime]] = None,
        scenario: Optional[dict] = None,
    ):
        self.account = account or BrokerAccount()
        self.contracts = list(contracts or [])
        self.quotes: dict[str, BrokerQuote] = dict(quotes or {})
        self.calendar = list(calendar or [])
        self.now_fn = now_fn or utc_now
        self.scenario: dict = {
            "entry_fill": "full",
            "entry_fill_ratio": 0.5,
            "entry_fill_price": None,
            "entry_reject": False,
            "exit_limit_fill": True,
            "exit_limit_fill_after_reprices": None,
            "exit_limit_fill_price": None,
            "exit_limit_fill_on_cancel": False,
            "exit_requires_market": False,
            "exit_market_fill": True,
            "exit_market_fill_price": None,
            "reject_stops": False,
            "reject_stop_replace": False,
            "stop_fill_on_cancel": False,
            "stop_fill_price": None,
            "close_position_fails": False,
            "get_order_fails": False,
            **dict(scenario or {}),
        }
        self.orders: dict[str, BrokerOrder] = {}
        self.order_order: list[str] = []
        self.positions: dict[str, BrokerPosition] = {}
        self.order_counter = 0
        self.closed_positions: list[BrokerOrder] = []
        self.is_open = True
        self.fail_next_calls = 0

    # ------------------------------------------------------------------
    # Helpers for tests and replays
    # ------------------------------------------------------------------
    def now(self) -> datetime:
        return ensure_utc(self.now_fn())

    def _next_id(self) -> str:
        self.order_counter += 1
        return f"fake-order-{self.order_counter}"

    def _maybe_fail(self) -> None:
        if self.scenario.get("get_order_fails"):
            raise BrokerError("fake broker get_order failure")
        if self.fail_next_calls > 0:
            self.fail_next_calls -= 1
            raise BrokerError("fake broker transient API failure")

    def set_quote(self, symbol: str, bid, ask, ts: Optional[datetime] = None) -> BrokerQuote:
        quote = BrokerQuote(symbol=symbol, timestamp=ts or self.now(), bid=D(bid), ask=D(ask))
        self.quotes[symbol] = quote
        return quote

    def set_position(self, symbol: str, qty: int, avg_entry_price) -> BrokerPosition:
        position = BrokerPosition(symbol=symbol, qty=Decimal(qty), avg_entry_price=D(avg_entry_price))
        self.positions[symbol] = position
        return position

    def add_open_order(self, order: BrokerOrder) -> BrokerOrder:
        self.orders[order.id] = order
        self.order_order.append(order.id)
        return order

    def _remember(self, order: BrokerOrder) -> BrokerOrder:
        self.orders[order.id] = order
        self.order_order.append(order.id)
        return order

    def _apply_fill(self, symbol: str, side: str, qty: int, price: Decimal) -> None:
        if qty <= 0:
            return
        existing = self.positions.get(symbol)
        if side.lower() == "buy":
            if existing is None:
                self.positions[symbol] = BrokerPosition(symbol=symbol, qty=Decimal(qty), avg_entry_price=price)
            else:
                total_qty = existing.qty + Decimal(qty)
                avg = (existing.avg_entry_price * existing.qty + price * Decimal(qty)) / total_qty
                self.positions[symbol] = BrokerPosition(symbol=symbol, qty=total_qty, avg_entry_price=avg)
            self.account.options_buying_power -= price * Decimal(qty) * Decimal("100")
        else:
            if existing is None:
                return
            remaining = existing.qty - Decimal(qty)
            if remaining <= 0:
                self.positions.pop(symbol, None)
            else:
                self.positions[symbol] = BrokerPosition(symbol=symbol, qty=remaining, avg_entry_price=existing.avg_entry_price)

    def _new_order(self, order: BrokerOrder, *, status: str, filled_qty: int = 0, fill_price: Optional[Decimal] = None, now: Optional[datetime] = None) -> BrokerOrder:
        order.status = status
        order.filled_qty = filled_qty
        order.filled_avg_price = fill_price
        order.submitted_at = order.submitted_at or now or self.now()
        if filled_qty > 0:
            order.filled_at = now or self.now()
            self._apply_fill(order.symbol, order.side, filled_qty, D(fill_price))
        return self._remember(order)

    def _fill_order(self, order: BrokerOrder, qty: int, price: Decimal) -> None:
        order.filled_qty = qty
        order.filled_avg_price = D(price)
        order.filled_at = self.now()
        order.status = "filled"
        self._apply_fill(order.symbol, order.side, qty, D(price))

    def fill_broker_stop(self, price: Optional[Decimal] = None, order_id: Optional[str] = None) -> Optional[BrokerOrder]:
        """Simulate the broker-side stop filling on its own."""
        stop_order = None
        if order_id:
            stop_order = self.orders.get(order_id)
        else:
            for oid in reversed(self.order_order):
                order = self.orders[oid]
                if order.order_type == "stop" and order.status in {"new", "accepted", "held", "pending_new"}:
                    stop_order = order
                    break
        if stop_order is None or stop_order.is_terminal:
            return None
        fill_price = D(price) if price is not None else D(stop_order.stop_price)
        self._fill_order(stop_order, stop_order.qty, fill_price)
        return stop_order

    # ------------------------------------------------------------------
    # Broker API
    # ------------------------------------------------------------------
    def get_account(self) -> BrokerAccount:
        self._maybe_fail()
        return self.account

    def get_clock(self) -> BrokerClock:
        now = self.now()
        nxt = self.calendar[0] if self.calendar else None
        return BrokerClock(timestamp=now, is_open=self.is_open, next_open=nxt.open if nxt else None, next_close=nxt.close if nxt else None)

    def get_calendar(self, start: Optional[date] = None, end: Optional[date] = None) -> list[TradingDay]:
        self._maybe_fail()
        result = []
        for day in self.calendar:
            if start and day.date < start:
                continue
            if end and day.date > end:
                continue
            result.append(day)
        return result

    def get_option_contracts(self, underlying: str, expiration_gte: date, expiration_lte: date) -> list[OptionContractInfo]:
        self._maybe_fail()
        return [
            c for c in self.contracts
            if c.underlying_symbol.upper() == underlying.upper()
            and expiration_gte <= c.expiration_date <= expiration_lte
        ]

    def get_latest_quote(self, symbol: str) -> Optional[BrokerQuote]:
        self._maybe_fail()
        return self.quotes.get(symbol)

    def submit_limit_order(self, symbol: str, qty: int, limit_price: Decimal, side: str, position_intent: str, client_order_id: str) -> BrokerOrder:
        self._maybe_fail()
        if side.lower() == "buy":
            if self.scenario.get("entry_reject"):
                raise BrokerError("fake broker rejected the entry order")
            mode = self.scenario.get("entry_fill", "full")
            self.scenario["_next_reprice_index"] = 0
            order = BrokerOrder(
                id=self._next_id(), client_order_id=client_order_id, symbol=symbol, side="buy",
                qty=int(qty), order_type="limit", status="new", position_intent=position_intent,
                limit_price=D(limit_price), submitted_at=self.now(),
            )
            if mode == "reject":
                order.status = "rejected"
                return self._remember(order)
            if mode == "full":
                price = D(self.scenario["entry_fill_price"]) if self.scenario.get("entry_fill_price") is not None else D(limit_price)
                self._new_order(order, status="filled", filled_qty=int(qty), fill_price=price)
            elif mode == "partial":
                ratio = D(self.scenario.get("entry_fill_ratio", 0.5))
                filled = int(Decimal(int(qty)) * ratio)
                if filled >= int(qty):
                    filled = max(1, int(qty) - 1)
                price = D(self.scenario["entry_fill_price"]) if self.scenario.get("entry_fill_price") is not None else D(limit_price)
                if filled > 0:
                    self._new_order(order, status="partially_filled", filled_qty=filled, fill_price=price)
                else:
                    self._new_order(order, status="new")
            else:  # none
                self._new_order(order, status="new")
            return order

        # Sell limit (exit)
        reprice_index = int(self.scenario.get("_next_reprice_index", 0))
        self.scenario["_next_reprice_index"] = reprice_index + 1
        fill = False
        if not self.scenario.get("exit_requires_market"):
            after = self.scenario.get("exit_limit_fill_after_reprices")
            if after is None:
                fill = bool(self.scenario.get("exit_limit_fill", True))
            else:
                fill = reprice_index >= int(after)
        order = BrokerOrder(
            id=self._next_id(), client_order_id=client_order_id, symbol=symbol, side="sell",
            qty=int(qty), order_type="limit", status="new", position_intent=position_intent,
            limit_price=D(limit_price), submitted_at=self.now(),
        )
        if fill:
            price = D(self.scenario["exit_limit_fill_price"]) if self.scenario.get("exit_limit_fill_price") is not None else D(limit_price)
            self._new_order(order, status="filled", filled_qty=int(qty), fill_price=price)
        else:
            self._new_order(order, status="new")
        return order

    def submit_market_order(self, symbol: str, qty: int, side: str, position_intent: str, client_order_id: str) -> BrokerOrder:
        self._maybe_fail()
        order = BrokerOrder(
            id=self._next_id(), client_order_id=client_order_id, symbol=symbol, side=side.lower(),
            qty=int(qty), order_type="market", status="new", position_intent=position_intent,
            submitted_at=self.now(),
        )
        if side.lower() == "sell" and not self.scenario.get("exit_market_fill", True):
            return self._new_order(order, status="new")
        if side.lower() == "sell":
            price = self.scenario.get("exit_market_fill_price")
            if price is None:
                quote = self.quotes.get(symbol)
                if quote is None:
                    order.status = "rejected"
                    return self._remember(order)
                price = quote.bid
            self._fill_order(order, int(qty), D(price))
            return self._remember(order)
        quote = self.quotes.get(symbol)
        if quote is None:
            order.status = "rejected"
            return self._remember(order)
        self._fill_order(order, int(qty), quote.ask)
        return self._remember(order)

    def submit_stop_order(self, symbol: str, qty: int, stop_price: Decimal, side: str, position_intent: str, client_order_id: str) -> BrokerOrder:
        self._maybe_fail()
        if self.scenario.get("reject_stops"):
            raise BrokerError("fake broker rejected the protective stop")
        order = BrokerOrder(
            id=self._next_id(), client_order_id=client_order_id, symbol=symbol, side=side.lower(),
            qty=int(qty), order_type="stop", status="new", position_intent=position_intent,
            stop_price=D(stop_price), submitted_at=self.now(),
        )
        return self._new_order(order, status="new")

    def replace_order(self, order_id: str, *, limit_price: Optional[Decimal] = None, stop_price: Optional[Decimal] = None, client_order_id: Optional[str] = None) -> BrokerOrder:
        self._maybe_fail()
        old = self.orders.get(order_id)
        if old is None:
            raise BrokerError(f"fake broker does not know order {order_id}")
        if old.is_terminal:
            raise BrokerError(f"fake broker cannot replace terminal order {order_id} ({old.status})")
        if old.order_type == "stop" and self.scenario.get("reject_stop_replace"):
            raise BrokerError("fake broker rejected the stop replacement")
        new = BrokerOrder(
            id=self._next_id(),
            client_order_id=client_order_id or old.client_order_id,
            symbol=old.symbol,
            side=old.side,
            qty=old.qty,
            order_type=old.order_type,
            status="new",
            position_intent=old.position_intent,
            limit_price=D(limit_price) if limit_price is not None else old.limit_price,
            stop_price=D(stop_price) if stop_price is not None else old.stop_price,
            submitted_at=self.now(),
            replaces=old.id,
        )
        old.status = "replaced"
        old.replaced_by = new.id
        self._remember(new)
        if old.order_type == "limit" and old.side == "sell":
            # A replacement sell limit gets the same fill scenario check as a new sell limit.
            reprice_index = int(self.scenario.get("_next_reprice_index", 0))
            self.scenario["_next_reprice_index"] = reprice_index + 1
            fill = False
            if not self.scenario.get("exit_requires_market"):
                after = self.scenario.get("exit_limit_fill_after_reprices")
                if after is None:
                    fill = bool(self.scenario.get("exit_limit_fill", True))
                else:
                    fill = reprice_index >= int(after)
            if fill:
                price = D(self.scenario["exit_limit_fill_price"]) if self.scenario.get("exit_limit_fill_price") is not None else D(new.limit_price)
                self._fill_order(new, new.qty, price)
        return new

    def cancel_order(self, order_id: str) -> None:
        self._maybe_fail()
        order = self.orders.get(order_id)
        if order is None:
            raise BrokerError(f"fake broker does not know order {order_id}")
        if order.is_terminal:
            return
        if order.order_type == "stop" and self.scenario.get("stop_fill_on_cancel"):
            price = D(self.scenario["stop_fill_price"]) if self.scenario.get("stop_fill_price") is not None else D(order.stop_price)
            self._fill_order(order, order.qty, price)
            return
        if order.order_type == "limit" and order.side == "sell" and self.scenario.get("exit_limit_fill_on_cancel"):
            price = D(self.scenario["exit_limit_fill_price"]) if self.scenario.get("exit_limit_fill_price") is not None else D(order.limit_price)
            self._fill_order(order, order.qty, price)
            return
        order.status = "canceled"
        order.canceled_at = self.now()

    def get_order(self, order_id: str) -> BrokerOrder:
        self._maybe_fail()
        order = self.orders.get(order_id)
        if order is None:
            raise BrokerError(f"fake broker does not know order {order_id}")
        return order

    def get_positions(self) -> list[BrokerPosition]:
        self._maybe_fail()
        return [p for p in self.positions.values() if p.qty != 0]

    def get_open_orders(self) -> list[BrokerOrder]:
        self._maybe_fail()
        return [self.orders[oid] for oid in self.order_order if not self.orders[oid].is_terminal]

    def close_position(self, symbol: str) -> BrokerOrder:
        self._maybe_fail()
        if self.scenario.get("close_position_fails"):
            raise BrokerError("fake broker failed to close the position")
        position = self.positions.get(symbol)
        if position is None or position.qty <= 0:
            raise BrokerError(f"fake broker has no open position in {symbol}")
        order = BrokerOrder(
            id=self._next_id(), client_order_id=f"close-{symbol}-{self.order_counter}", symbol=symbol,
            side="sell", qty=int(position.qty), order_type="market", status="new",
            position_intent="sell_to_close", submitted_at=self.now(),
        )
        price = self.scenario.get("exit_market_fill_price")
        if price is None:
            quote = self.quotes.get(symbol)
            price = quote.bid if quote is not None and quote.bid > 0 else position.avg_entry_price
        self._fill_order(order, int(position.qty), D(price))
        self._remember(order)
        self.closed_positions.append(order)
        return order
