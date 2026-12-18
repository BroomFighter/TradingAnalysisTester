"""OCC option symbols, contract selection and entry quote checks."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Iterable, Optional

from .config import AppConfig
from .models import D, OptionContractInfo

_OCC_RE = re.compile(r"^(?P<root>[A-Z0-9]+?)(?P<yy>\d{2})(?P<mm>\d{2})(?P<dd>\d{2})(?P<cp>[CP])(?P<strike>\d{8})$")

REJECTED_NO_CONTRACT = "REJECTED_NO_CONTRACT"
OK = "OK"


def build_occ(root: str, expiration: date, contract_type: str, strike: Decimal) -> str:
    """Build an OCC symbol such as QQQ261218C00612000."""
    root = root.strip().upper()
    if not root or not root.isalnum():
        raise ValueError("OCC root must be letters and digits only")
    kind = contract_type.strip().lower()
    if kind not in {"call", "put"}:
        raise ValueError("contract_type must be call or put")
    if not (2000 <= expiration.year <= 2099):
        raise ValueError("OCC expiration year must be between 2000 and 2099")
    decimal_strike = D(strike)
    thousandths = decimal_strike * Decimal("1000")
    if thousandths != thousandths.to_integral_value() or thousandths <= 0 or thousandths >= Decimal("100000000"):
        raise ValueError("strike must be a positive multiple of 0.001 that fits in 8 digits")
    cp = "C" if kind == "call" else "P"
    return f"{root}{expiration.year % 100:02d}{expiration.month:02d}{expiration.day:02d}{cp}{int(thousandths):08d}"


@dataclass(frozen=True)
class ParsedOCC:
    root: str
    expiration: date
    contract_type: str  # "call" or "put"
    strike: Decimal
    symbol: str


def parse_occ(symbol: str) -> ParsedOCC:
    """Parse an OCC symbol and reject malformed values."""
    text = symbol.strip().upper()
    match = _OCC_RE.match(text)
    if not match:
        raise ValueError(f"Not a valid OCC option symbol: {symbol!r}")
    year = 2000 + int(match.group("yy"))
    try:
        expiration = date(year, int(match.group("mm")), int(match.group("dd")))
        strike = (Decimal(int(match.group("strike"))) / Decimal("1000")).normalize()
    except (ValueError, InvalidOperation) as exc:
        raise ValueError(f"Not a valid OCC option symbol: {symbol!r}") from exc
    if strike <= 0:
        raise ValueError(f"OCC strike must be positive: {symbol!r}")
    kind = "call" if match.group("cp") == "C" else "put"
    return ParsedOCC(
        root=match.group("root"),
        expiration=expiration,
        contract_type=kind,
        strike=strike,
        symbol=text,
    )


@dataclass(frozen=True)
class ContractSelection:
    contract: Optional[OptionContractInfo]
    reason: Optional[str]
    detail: dict = field(default_factory=dict)


def days_to_expiry(contract: OptionContractInfo, today: date) -> int:
    return (contract.expiration_date - today).days


def select_contract(
    contracts: Iterable[OptionContractInfo],
    direction: str,
    qqq_price: Decimal,
    today: date,
    config: AppConfig,
) -> ContractSelection:
    """Pick nearest expiration in [today+min_dte, today+max_dte], then nearest strike.

    Ties: lower strike for calls, higher strike for puts.
    """
    wanted_type = "call" if direction.upper() == "CALL" else "put"
    price = D(qqq_price)
    cfg = config.contract
    eligible: list[OptionContractInfo] = []
    for contract in contracts:
        if not contract.tradable:
            continue
        if str(contract.status).lower() not in {"active", ""}:
            continue
        if str(contract.contract_type).lower() != wanted_type:
            continue
        dte = days_to_expiry(contract, today)
        if dte < cfg.min_dte or dte > cfg.max_dte:
            continue
        eligible.append(contract)

    detail: dict = {
        "direction": direction.upper(),
        "option_type": wanted_type,
        "qqq_price": str(price),
        "today": today.isoformat(),
        "min_dte": cfg.min_dte,
        "max_dte": cfg.max_dte,
        "eligible_count": len(eligible),
    }
    if not eligible:
        return ContractSelection(None, REJECTED_NO_CONTRACT, detail)

    nearest_expiry = min(c.expiration_date for c in eligible)
    expiry_chain = [c for c in eligible if c.expiration_date == nearest_expiry]
    if wanted_type == "call":
        chosen = min(
            expiry_chain,
            key=lambda c: (abs(D(c.strike_price) - price), D(c.strike_price), c.symbol),
        )
    else:
        chosen = min(
            expiry_chain,
            key=lambda c: (abs(D(c.strike_price) - price), -D(c.strike_price), c.symbol),
        )
    detail.update(
        {
            "nearest_expiration": nearest_expiry.isoformat(),
            "days_to_expiry": (nearest_expiry - today).days,
            "contracts_at_expiration": len(expiry_chain),
            "chosen_symbol": chosen.symbol,
            "chosen_strike": str(chosen.strike_price),
        }
    )
    return ContractSelection(chosen, None, detail)


@dataclass(frozen=True)
class QuoteCheck:
    ok: bool
    reason: Optional[str]
    detail: dict


def check_entry_quote(quote, config: AppConfig) -> QuoteCheck:
    """Validate an option quote for a new entry.

    quote needs bid, ask and timestamp attributes. Reasons are specific so the
    journal explains exactly why a signal was rejected.
    """
    bid = D(quote.bid)
    ask = D(quote.ask)
    cfg = config.contract
    detail: dict = {
        "bid": str(bid),
        "ask": str(ask),
        "spread": str(ask - bid),
    }
    if bid <= 0:
        return QuoteCheck(False, "REJECTED_ZERO_BID", {**detail, "note": "bid is zero or negative"})
    if ask <= 0:
        return QuoteCheck(False, "REJECTED_ZERO_ASK", {**detail, "note": "ask is zero or negative"})
    if ask < bid:
        return QuoteCheck(False, "REJECTED_CROSSED_QUOTE", {**detail, "note": "ask is below bid"})
    mid_raw = (bid + ask) / Decimal("2")
    spread = ask - bid
    spread_pct = spread / mid_raw if mid_raw > 0 else Decimal("0")
    detail.update(
        {
            "mid": str(mid_raw),
            "spread_pct": str(spread_pct),
            "max_spread_dollars": str(cfg.max_spread_dollars),
            "max_spread_pct": str(cfg.max_spread_pct),
        }
    )
    if spread > D(cfg.max_spread_dollars):
        return QuoteCheck(False, "REJECTED_SPREAD", {**detail, "note": "spread in dollars is above the limit"})
    if mid_raw <= 0 or spread_pct > D(cfg.max_spread_pct):
        return QuoteCheck(False, "REJECTED_SPREAD", {**detail, "note": "spread as a share of mid is above the limit"})
    if mid_raw < D(cfg.min_mid) or mid_raw > D(cfg.max_mid):
        return QuoteCheck(
            False,
            "REJECTED_MID_RANGE",
            {**detail, "note": "mid price is outside the allowed range"},
        )
    return QuoteCheck(True, None, detail)
