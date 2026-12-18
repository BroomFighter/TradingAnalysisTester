"""Broker/database reconciliation helpers.

Reconciliation compares three things: the broker's open positions, the broker's
open orders and the bot's own journal. Positions with no journal record are
orphans and are flattened. Leftover orders from earlier sessions are canceled.
"""

from __future__ import annotations

from datetime import datetime
from typing import Iterable, Optional

from .broker.base import BrokerOrder, BrokerPosition
from .clock import ensure_utc, to_ny


def positive_positions(positions: Iterable[BrokerPosition]) -> dict[str, BrokerPosition]:
    """Index open long option positions by symbol; ignore zero-quantity rows."""
    return {p.symbol: p for p in positions if p.qty > 0}


def keep_open_order(
    order: BrokerOrder,
    *,
    active_stop_id: Optional[str],
    position,
    now: datetime,
) -> bool:
    """True when an open order belongs to the currently managed trade.

    Kept orders are:
      * the active protective stop order, and
      * an exit order from the same session that belongs to the open position
        (recorded exit order id or the pending exit order id).
    Everything else is stale and gets canceled.
    """
    if active_stop_id and order.id == active_stop_id:
        return True
    if position is None:
        return False
    submitted_day = to_ny(order.submitted_at).date() if order.submitted_at else None
    if submitted_day != to_ny(ensure_utc(now)).date():
        return False
    order_ids = set(position.exit_order_ids or [])
    if position.pending_exit_order_id:
        order_ids.add(position.pending_exit_order_id)
    return order.id in order_ids


def orders_to_cancel(
    open_orders: Iterable[BrokerOrder],
    *,
    active_stop_id: Optional[str],
    position,
    now: datetime,
) -> list[BrokerOrder]:
    now = ensure_utc(now)
    return [
        order
        for order in open_orders
        if not keep_open_order(order, active_stop_id=active_stop_id, position=position, now=now)
    ]


def position_mismatch(position, broker_position: Optional[BrokerPosition]) -> Optional[str]:
    """Return a human description when database and broker disagree, else None."""
    if position is None:
        return None
    from .models import D

    if broker_position is None:
        return "missing broker position"
    if D(broker_position.qty) != D(position.qty):
        return f"broker quantity {broker_position.qty} differs from database quantity {position.qty}"
    return None
