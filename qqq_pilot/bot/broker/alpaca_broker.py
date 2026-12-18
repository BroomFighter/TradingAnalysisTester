"""Alpaca paper broker adapter.

This is the only place that creates an Alpaca TradingClient. It always passes
paper=True. There is no setting, environment variable or method that can turn
paper mode off. Option orders are single-leg, day orders, sent with both side
and position_intent, using the alpaca-py 0.45.0 names checked on 17 Dec 2026.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from alpaca.common.exceptions import APIError
from alpaca.data.enums import OptionsFeed
from alpaca.data.historical.option import OptionHistoricalDataClient
from alpaca.data.requests import OptionLatestQuoteRequest
from alpaca.trading.client import TradingClient
from alpaca.trading.enums import (
    AssetStatus,
    ContractType,
    OrderSide,
    PositionIntent,
    QueryOrderStatus,
    TimeInForce,
)
from alpaca.trading.requests import (
    GetCalendarRequest,
    GetOptionContractsRequest,
    GetOrdersRequest,
    LimitOrderRequest,
    MarketOrderRequest,
    ReplaceOrderRequest,
    Sort,
    StopOrderRequest,
)

from ..clock import NY, UTC, TradingDay, ensure_utc
from ..errors import BrokerError
from ..models import D, OptionContractInfo
from ..rate_limit import RateLimiter
from .base import (
    Broker,
    BrokerAccount,
    BrokerClock,
    BrokerOrder,
    BrokerPosition,
    BrokerQuote,
)

_SIDE = {"buy": OrderSide.BUY, "sell": OrderSide.SELL}
_INTENT = {
    "buy_to_open": PositionIntent.BUY_TO_OPEN,
    "buy_to_close": PositionIntent.BUY_TO_CLOSE,
    "sell_to_open": PositionIntent.SELL_TO_OPEN,
    "sell_to_close": PositionIntent.SELL_TO_CLOSE,
}
_CONTRACT_TYPE = {"call": ContractType.CALL, "put": ContractType.PUT}


def _value(enum_or_value) -> str:
    if enum_or_value is None:
        return ""
    return str(getattr(enum_or_value, "value", enum_or_value))


def _dt(value) -> Optional[datetime]:
    if value is None:
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return ensure_utc(value)


def _calendar_dt(value) -> datetime:
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is None:
        value = value.replace(tzinfo=NY)
    return value.astimezone(UTC)


def order_from_sdk(order) -> BrokerOrder:
    status = _value(getattr(order, "status", "")).lower()
    order_type = _value(getattr(order, "order_type", None)) or _value(getattr(order, "type", "")).lower()
    qty_raw = getattr(order, "qty", None)
    filled_raw = getattr(order, "filled_qty", None)
    avg_raw = getattr(order, "filled_avg_price", None)
    limit_raw = getattr(order, "limit_price", None)
    stop_raw = getattr(order, "stop_price", None)
    return BrokerOrder(
        id=str(getattr(order, "id", "")),
        client_order_id=getattr(order, "client_order_id", None),
        symbol=str(getattr(order, "symbol", "")),
        side=_value(getattr(order, "side", "")).lower(),
        qty=int(D(qty_raw)) if qty_raw not in (None, "") else 0,
        order_type=order_type,
        status=status,
        position_intent=_value(getattr(order, "position_intent", None)).lower() or None,
        limit_price=D(limit_raw) if limit_raw not in (None, "") else None,
        stop_price=D(stop_raw) if stop_raw not in (None, "") else None,
        filled_qty=int(D(filled_raw)) if filled_raw not in (None, "") else 0,
        filled_avg_price=D(avg_raw) if avg_raw not in (None, "") else None,
        submitted_at=_dt(getattr(order, "submitted_at", None)),
        filled_at=_dt(getattr(order, "filled_at", None)),
        canceled_at=_dt(getattr(order, "canceled_at", None)),
        replaced_by=str(getattr(order, "replaced_by")) if getattr(order, "replaced_by", None) else None,
        replaces=str(getattr(order, "replaces")) if getattr(order, "replaces", None) else None,
    )


class AlpacaBroker(Broker):
    """Paper-only broker backed by Alpaca's paper trading endpoint."""

    def __init__(self, api_key: str, secret_key: str, *, rate_limiter: Optional[RateLimiter] = None):
        if not api_key or not secret_key:
            raise ValueError("Alpaca paper API key and secret are required")
        self._rate = rate_limiter or RateLimiter(limit=120, period_seconds=60.0)
        # Non-negotiable rule 1: this client is always paper. Do not add a paper argument.
        self._client = TradingClient(api_key=api_key, secret_key=secret_key, paper=True)
        self._option_data = OptionHistoricalDataClient(api_key=api_key, secret_key=secret_key)

    def _call(self, fn, *args, **kwargs):
        self._rate.acquire()
        try:
            return fn(*args, **kwargs)
        except APIError as exc:
            raise BrokerError(f"Alpaca API error: {exc}") from exc
        except BrokerError:
            raise
        except Exception as exc:
            raise BrokerError(f"Alpaca request failed: {exc}") from exc

    # ------------------------------------------------------------------
    # Account, clock, calendar
    # ------------------------------------------------------------------
    def get_account(self) -> BrokerAccount:
        acct = self._call(self._client.get_account)
        return BrokerAccount(
            status=_value(acct.status).upper() or "UNKNOWN",
            trading_blocked=bool(acct.trading_blocked),
            account_blocked=bool(getattr(acct, "account_blocked", False)),
            equity=D(acct.equity),
            last_equity=D(acct.last_equity),
            options_buying_power=D(getattr(acct, "options_buying_power", "0") or "0"),
            options_trading_level=int(getattr(acct, "options_trading_level", 0) or 0),
            pattern_day_trader=bool(getattr(acct, "pattern_day_trader", False)),
            daytrade_count=int(getattr(acct, "daytrade_count", 0) or 0),
        )

    def get_clock(self) -> BrokerClock:
        clock = self._call(self._client.get_clock)
        return BrokerClock(
            timestamp=ensure_utc(clock.timestamp),
            is_open=bool(clock.is_open),
            next_open=_dt(getattr(clock, "next_open", None)),
            next_close=_dt(getattr(clock, "next_close", None)),
        )

    def get_calendar(self, start: Optional[date] = None, end: Optional[date] = None) -> list[TradingDay]:
        filters = GetCalendarRequest(start=start, end=end) if (start or end) else None
        rows = self._call(self._client.get_calendar, filters)
        days: list[TradingDay] = []
        for row in rows or []:
            days.append(
                TradingDay(
                    date=row.date if isinstance(row.date, date) else date.fromisoformat(str(row.date)),
                    open=_calendar_dt(row.open),
                    close=_calendar_dt(row.close),
                )
            )
        return days

    # ------------------------------------------------------------------
    # Option contracts and quotes
    # ------------------------------------------------------------------
    def get_option_contracts(self, underlying: str, expiration_gte: date, expiration_lte: date) -> list[OptionContractInfo]:
        contracts: list[OptionContractInfo] = []
        page_token: Optional[str] = None
        for _ in range(100):  # safety cap on pages
            request = GetOptionContractsRequest(
                underlying_symbols=[underlying],
                status=AssetStatus.ACTIVE,
                expiration_date_gte=expiration_gte,
                expiration_date_lte=expiration_lte,
                limit=1000,
                page_token=page_token,
            )
            response = self._call(self._client.get_option_contracts, request)
            for c in response.option_contracts or []:
                contracts.append(
                    OptionContractInfo(
                        symbol=str(c.symbol),
                        underlying_symbol=str(getattr(c, "underlying_symbol", underlying)),
                        expiration_date=c.expiration_date if isinstance(c.expiration_date, date) else date.fromisoformat(str(c.expiration_date)),
                        strike_price=D(getattr(c, "strike_price", "0")),
                        contract_type=_value(getattr(c, "type", "")).lower(),
                        tradable=bool(getattr(c, "tradable", False)),
                        status=_value(getattr(c, "status", "active")).lower(),
                    )
                )
            page_token = getattr(response, "next_page_token", None)
            if not page_token:
                break
        return contracts

    def get_latest_quote(self, symbol: str) -> Optional[BrokerQuote]:
        request = OptionLatestQuoteRequest(symbol_or_symbols=[symbol], feed=OptionsFeed.INDICATIVE)
        quotes = self._call(self._option_data.get_option_latest_quote, request)
        if not quotes:
            return None
        quote = quotes.get(symbol) if isinstance(quotes, dict) else None
        if quote is None:
            return None
        return BrokerQuote(
            symbol=symbol,
            timestamp=ensure_utc(quote.timestamp),
            bid=D(getattr(quote, "bid_price", "0")),
            ask=D(getattr(quote, "ask_price", "0")),
            feed="indicative",
        )

    # ------------------------------------------------------------------
    # Orders
    # ------------------------------------------------------------------
    def submit_limit_order(self, symbol: str, qty: int, limit_price: Decimal, side: str, position_intent: str, client_order_id: str) -> BrokerOrder:
        request = LimitOrderRequest(
            symbol=symbol,
            qty=int(qty),
            side=_SIDE[side.lower()],
            time_in_force=TimeInForce.DAY,
            limit_price=float(D(limit_price)),
            position_intent=_INTENT[position_intent],
            client_order_id=client_order_id,
        )
        return order_from_sdk(self._call(self._client.submit_order, request))

    def submit_market_order(self, symbol: str, qty: int, side: str, position_intent: str, client_order_id: str) -> BrokerOrder:
        request = MarketOrderRequest(
            symbol=symbol,
            qty=int(qty),
            side=_SIDE[side.lower()],
            time_in_force=TimeInForce.DAY,
            position_intent=_INTENT[position_intent],
            client_order_id=client_order_id,
        )
        return order_from_sdk(self._call(self._client.submit_order, request))

    def submit_stop_order(self, symbol: str, qty: int, stop_price: Decimal, side: str, position_intent: str, client_order_id: str) -> BrokerOrder:
        request = StopOrderRequest(
            symbol=symbol,
            qty=int(qty),
            side=_SIDE[side.lower()],
            time_in_force=TimeInForce.DAY,
            stop_price=float(D(stop_price)),
            position_intent=_INTENT[position_intent],
            client_order_id=client_order_id,
        )
        return order_from_sdk(self._call(self._client.submit_order, request))

    def replace_order(self, order_id: str, *, limit_price: Optional[Decimal] = None, stop_price: Optional[Decimal] = None, client_order_id: Optional[str] = None) -> BrokerOrder:
        fields: dict = {}
        if limit_price is not None:
            fields["limit_price"] = float(D(limit_price))
        if stop_price is not None:
            fields["stop_price"] = float(D(stop_price))
        if client_order_id is not None:
            fields["client_order_id"] = client_order_id
        request = ReplaceOrderRequest(**fields)
        return order_from_sdk(self._call(self._client.replace_order_by_id, order_id, request))

    def cancel_order(self, order_id: str) -> None:
        self._call(self._client.cancel_order_by_id, order_id)

    def get_order(self, order_id: str) -> BrokerOrder:
        return order_from_sdk(self._call(self._client.get_order_by_id, order_id))

    # ------------------------------------------------------------------
    # Positions and open orders
    # ------------------------------------------------------------------
    def get_positions(self) -> list[BrokerPosition]:
        rows = self._call(self._client.get_all_positions)
        return [
            BrokerPosition(
                symbol=str(p.symbol),
                qty=D(p.qty),
                avg_entry_price=D(p.avg_entry_price),
                asset_class=_value(getattr(p, "asset_class", "us_option")).lower(),
            )
            for p in rows or []
            if D(p.qty) != 0
        ]

    def get_open_orders(self) -> list[BrokerOrder]:
        request = GetOrdersRequest(status=QueryOrderStatus.OPEN, limit=500, direction=Sort.ASC)
        rows = self._call(self._client.get_orders, request)
        return [order_from_sdk(o) for o in rows or []]

    def close_position(self, symbol: str) -> BrokerOrder:
        return order_from_sdk(self._call(self._client.close_position, symbol))
