"""Position sizing with Decimal money math.

risk_cash = last_equity * risk_pct
stop_price = entry_ask * (1 - stop_loss_pct), rounded to $0.01
risk_per_contract = (entry_ask - stop_price + slippage_allowance) * 100
qty = floor(risk_cash / risk_per_contract), capped by max contracts,
      by max trade cost and by options buying power.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

from .config import AppConfig
from .models import D, ONE_HUNDRED, decimal_to_str, floor_int, round_price

REJECTED_TOO_SMALL = "REJECTED_TOO_SMALL"
REJECTED_COST_TOO_HIGH = "REJECTED_COST_TOO_HIGH"
REJECTED_BUYING_POWER = "REJECTED_BUYING_POWER"
INVALID_PRICE = "REJECTED_INVALID_PRICE"
INVALID_EQUITY = "REJECTED_NO_EQUITY"


@dataclass(frozen=True)
class SizeResult:
    qty: int
    reason: Optional[str]
    entry_ask: Decimal
    last_equity: Decimal
    risk_cash: Decimal
    stop_price: Decimal
    risk_per_contract: Decimal
    max_contracts: int
    max_cost_cash: Decimal
    cost: Decimal
    options_buying_power: Decimal
    qty_by_risk: int
    qty_by_cost: int
    qty_by_buying_power: int

    @property
    def ok(self) -> bool:
        return self.reason is None and self.qty >= 1

    def to_dict(self) -> dict:
        return {
            "qty": self.qty,
            "reason": self.reason,
            "entry_ask": decimal_to_str(self.entry_ask),
            "last_equity": decimal_to_str(self.last_equity),
            "risk_cash": decimal_to_str(self.risk_cash),
            "stop_price": decimal_to_str(self.stop_price),
            "risk_per_contract": decimal_to_str(self.risk_per_contract),
            "max_contracts": self.max_contracts,
            "max_cost_cash": decimal_to_str(self.max_cost_cash),
            "cost": decimal_to_str(self.cost),
            "options_buying_power": decimal_to_str(self.options_buying_power),
            "qty_by_risk": self.qty_by_risk,
            "qty_by_cost": self.qty_by_cost,
            "qty_by_buying_power": self.qty_by_buying_power,
        }


def size_position(
    last_equity: Decimal,
    entry_ask: Decimal,
    options_buying_power: Decimal,
    config: AppConfig,
) -> SizeResult:
    equity = D(last_equity)
    ask = D(entry_ask)
    buying_power = max(D(options_buying_power), Decimal("0"))
    sizing = config.sizing
    exits = config.exits

    risk_cash = equity * D(sizing.risk_pct)
    max_cost_cash = equity * D(sizing.max_cost_pct)
    stop_price = round_price(ask * (Decimal("1") - D(exits.stop_loss_pct)))
    risk_per_contract = (ask - stop_price + D(sizing.slippage_allowance)) * ONE_HUNDRED
    cost_per_contract = ask * ONE_HUNDRED

    if equity <= 0:
        qty_by_risk = qty_by_cost = qty_by_buying_power = 0
        return SizeResult(
            qty=0, reason=INVALID_EQUITY, entry_ask=ask, last_equity=equity,
            risk_cash=risk_cash, stop_price=stop_price, risk_per_contract=risk_per_contract,
            max_contracts=sizing.max_contracts, max_cost_cash=max_cost_cash, cost=Decimal("0"),
            options_buying_power=buying_power, qty_by_risk=0, qty_by_cost=0, qty_by_buying_power=0,
        )
    if ask <= 0:
        return SizeResult(
            qty=0, reason=INVALID_PRICE, entry_ask=ask, last_equity=equity,
            risk_cash=risk_cash, stop_price=stop_price, risk_per_contract=risk_per_contract,
            max_contracts=sizing.max_contracts, max_cost_cash=max_cost_cash, cost=Decimal("0"),
            options_buying_power=buying_power, qty_by_risk=0, qty_by_cost=0, qty_by_buying_power=0,
        )

    qty_by_cost = floor_int(max_cost_cash / cost_per_contract) if cost_per_contract > 0 else 0
    qty_by_buying_power = floor_int(buying_power / cost_per_contract)
    if risk_per_contract <= 0:
        qty_by_risk = 0
        reason: Optional[str] = REJECTED_TOO_SMALL
        qty = 0
    else:
        qty_by_risk = floor_int(risk_cash / risk_per_contract)
        qty = min(qty_by_risk, int(sizing.max_contracts), qty_by_cost, qty_by_buying_power)
        if qty_by_risk < 1:
            reason = REJECTED_TOO_SMALL
        elif qty_by_cost < 1:
            reason = REJECTED_COST_TOO_HIGH
        elif qty_by_buying_power < 1:
            reason = REJECTED_BUYING_POWER
        elif qty < 1:
            reason = REJECTED_TOO_SMALL
        else:
            reason = None
            qty = max(qty, 0)

    cost = Decimal(qty) * cost_per_contract if qty > 0 else Decimal("0")
    return SizeResult(
        qty=qty,
        reason=reason,
        entry_ask=ask,
        last_equity=equity,
        risk_cash=risk_cash,
        stop_price=stop_price,
        risk_per_contract=risk_per_contract,
        max_contracts=sizing.max_contracts,
        max_cost_cash=max_cost_cash,
        cost=cost,
        options_buying_power=buying_power,
        qty_by_risk=qty_by_risk,
        qty_by_cost=qty_by_cost,
        qty_by_buying_power=qty_by_buying_power,
    )
