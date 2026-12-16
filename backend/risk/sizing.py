"""Position sizing with Decimal arithmetic and the broker's symbol specification."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_FLOOR
from typing import Any

from backend.config import SymbolSpec


def _d(value: float | str | Decimal) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _convert_tick_value(base_value: Decimal, rate: float | Decimal | None) -> Decimal:
    """Convert a tick value using a rate.

    A rate above 5 is treated as quote-currency units per US dollar (JPY style)
    and divides. A rate between 1 and 5 is treated as US dollars per quote unit
    (EURUSD style) and multiplies. A rate below 1 is treated as quote units per
    US dollar and divides.
    """
    if rate is None:
        return base_value
    rate_d = _d(rate)
    if rate_d <= 0:
        raise ValueError("conversion rate must be positive")
    if rate_d > 5:
        return base_value / rate_d
    if rate_d >= 1:
        return base_value * rate_d
    return base_value / rate_d


def _resolve_rate(kwargs: dict[str, Any]) -> float | Decimal | None:
    aliases = ("rate", "usd_rate", "fx_rate", "conversion_rate", "usd_jpy",
               "eurusd", "usd_rate_value")
    for name in aliases:
        value = kwargs.pop(name, None)
        if value is not None:
            return value
    return None


def tick_value(spec: SymbolSpec, price: float | Decimal, *args: Any,
               **kwargs: Any) -> Decimal:
    """Money in account currency for one tick, for one lot.

    ``price`` is the symbol's own price. Extra conversion rates may be passed
    positionally or by keyword (rate, usd_rate, fx_rate, conversion_rate, ...).
    """
    rate = args[0] if args else _resolve_rate(kwargs)
    price_d = _d(price)
    contract = _d(spec.contract_size)
    tick = _d(spec.tick_size)
    base_value = contract * tick
    if price_d <= 0:
        raise ValueError("price must be positive to value a quote-currency tick")
    mode = spec.tick_value_mode
    if mode == "base":
        return base_value
    if mode in {"quote", "cross"}:
        if rate is not None:
            return _convert_tick_value(base_value, rate)
        return base_value / price_d
    raise ValueError(f"unknown tick_value_mode {mode!r}")


def conversion_factor(spec: SymbolSpec, price: float | Decimal,
                      rate: float | Decimal | None = None) -> Decimal:
    """Account-currency value of one price unit, per one unit of the symbol.

    Base-quoted symbols return 1. Quote-quoted symbols divide by their own price
    when no rate is supplied. Cross-quoted symbols use the supplied USD rate
    (for example USDJPY for EURJPY, or EURUSD for GER40).
    """
    base = _d(spec.contract_size) * _d(spec.tick_size)
    if base == 0:
        return Decimal("1")
    tv = tick_value(spec, price, rate) if rate is not None else tick_value(spec, price)
    return tv / base


def loss_per_lot(
    spec: SymbolSpec,
    stop_distance: float | Decimal,
    price: float | Decimal,
    commission_per_lot: float = 0.0,
    slippage_ticks: int = 0,
    *args: Any,
    **kwargs: Any,
) -> Decimal:
    """Full loss for one lot if the stop is hit, in account currency.

    Includes commission (round turn) and slippage on the stop.
    """
    if stop_distance <= 0:
        raise ValueError("stop distance must be positive")
    rate = args[0] if args else _resolve_rate(kwargs)
    tv = tick_value(spec, price, rate) if rate is not None else tick_value(spec, price)
    ticks = _d(stop_distance) / _d(spec.tick_size)
    return (ticks + _d(slippage_ticks)) * tv + _d(commission_per_lot)


@dataclass
class SizeResult:
    lots: Decimal
    loss_per_lot: Decimal
    risk_cash: Decimal
    actual_risk: Decimal
    notional: Decimal
    below_min_lot: bool
    reason: str


def position_size(
    spec: SymbolSpec,
    risk_cash: float,
    entry: float,
    stop: float,
    commission_per_lot: float = 0.0,
    slippage_ticks: int = 0,
    *args: Any,
    **kwargs: Any,
) -> SizeResult:
    """lots = floor(risk_cash / loss_per_lot / lot_step) * lot_step."""
    stop_distance = abs(_d(entry) - _d(stop))
    risk_d = _d(risk_cash)
    if stop_distance <= 0:
        return SizeResult(Decimal("0"), Decimal("0"), risk_d, Decimal("0"), Decimal("0"),
                          True, "Stop distance is zero")
    if risk_d <= 0:
        return SizeResult(Decimal("0"), Decimal("0"), risk_d, Decimal("0"), Decimal("0"),
                          True, "Risk budget is zero")
    rate = args[0] if args else _resolve_rate(kwargs)
    if rate is not None:
        lpl = loss_per_lot(spec, stop_distance, entry, commission_per_lot, slippage_ticks, rate)
    else:
        lpl = loss_per_lot(spec, stop_distance, entry, commission_per_lot, slippage_ticks)
    if lpl <= 0:
        return SizeResult(Decimal("0"), Decimal("0"), risk_d, Decimal("0"), Decimal("0"),
                          True, "Loss per lot is zero")
    raw = risk_d / lpl
    step = _d(spec.lot_step)
    steps = (raw / step).to_integral_value(rounding=ROUND_FLOOR)
    lots = (steps * step).normalize()
    below = lots < _d(spec.min_lot)
    if below:
        return SizeResult(
            Decimal("0"), lpl, risk_d, Decimal("0"), Decimal("0"), True,
            f"Computed size {lots} is below the minimum lot {spec.min_lot}: NO TRADE",
        )
    notional = lots * _d(spec.contract_size) * _d(entry)
    return SizeResult(
        lots=lots,
        loss_per_lot=lpl,
        risk_cash=risk_d,
        actual_risk=(lots * lpl).quantize(Decimal("0.01")),
        notional=notional.quantize(Decimal("0.01")),
        below_min_lot=False,
        reason=f"{lots} lots at {lpl} per lot",
    )