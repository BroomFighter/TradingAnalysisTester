"""Prop-firm risk engine: floors, lockouts and the pre-trade gate.

Every money amount is Decimal inside calculations, to avoid float drift.
Risk rules always override signals.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from backend.risk.profiles import FirmProfile


def _d(value: float | str | Decimal) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _money(value: Decimal) -> str:
    return f"{value.quantize(Decimal('0.01')):,}"


@dataclass
class AccountState:
    initial_balance: Decimal
    balance: Decimal
    equity: Decimal
    # balance at the current day's reset (Prague midnight), and the highest such value
    midnight_balance: Decimal
    highest_midnight_balance: Decimal
    # highest balance after a closed trade (used by intraday trailing)
    highest_closed_balance: Decimal | None = None
    open_risk_cash: Decimal = Decimal("0")
    pending_risk_cash: Decimal = Decimal("0")
    day_realized_pnl: Decimal = Decimal("0")
    trades_today: int = 0
    consecutive_losses_today: int = 0
    days_traded: int = 0
    total_profit: Decimal = Decimal("0")
    best_day_profit: Decimal = Decimal("0")

    @classmethod
    def simple(cls, initial: float, balance: float, equity: float | None = None) -> "AccountState":
        initial_d = _d(initial)
        balance_d = _d(balance)
        return cls(
            initial_balance=initial_d,
            balance=balance_d,
            equity=_d(equity) if equity is not None else balance_d,
            midnight_balance=balance_d,
            highest_midnight_balance=balance_d,
            highest_closed_balance=balance_d,
        )


@dataclass
class Floors:
    daily_floor: Decimal | None
    max_loss_floor: Decimal
    binding_floor: Decimal
    daily_loss_amount: Decimal
    max_loss_amount: Decimal
    daily_used: Decimal
    max_used: Decimal
    buffer_cash: Decimal
    equity: Decimal
    headroom: Decimal
    max_loss_type: str

    @property
    def headroom_pct_of_initial(self) -> Decimal:
        return Decimal("0")

    def as_dict(self) -> dict:
        return {
            "daily_floor": float(self.daily_floor) if self.daily_floor is not None else None,
            "max_loss_floor": float(self.max_loss_floor),
            "binding_floor": float(self.binding_floor),
            "daily_loss_amount": float(self.daily_loss_amount),
            "max_loss_amount": float(self.max_loss_amount),
            "daily_used": float(self.daily_used),
            "max_used": float(self.max_used),
            "buffer_cash": float(self.buffer_cash),
            "equity": float(self.equity),
            "headroom": float(self.headroom),
            "max_loss_type": self.max_loss_type,
        }


def compute_floors(state: AccountState, profile: FirmProfile, safety_buffer_pct: float = 1.0) -> Floors:
    initial = state.initial_balance
    daily_amount = _d(profile.daily_loss_pct) / Decimal("100") * initial
    max_amount = _d(profile.max_loss_pct) / Decimal("100") * initial
    buffer_cash = _d(safety_buffer_pct) / Decimal("100") * initial

    daily_floor = (state.midnight_balance - daily_amount) if profile.daily_loss_pct else None

    if profile.max_loss_type == "static":
        max_floor = initial - max_amount
    elif profile.max_loss_type == "eod_trailing":
        # Never decreases: max(initial, highest midnight balance) - amount.
        max_floor = max(initial, state.highest_midnight_balance) - max_amount
    else:  # intraday_trailing
        high = state.highest_closed_balance or state.balance
        max_floor = max(initial, state.highest_midnight_balance, high) - max_amount

    binding = max_floor if daily_floor is None else max(daily_floor, max_floor)
    equity = state.equity
    daily_used = state.midnight_balance - equity if daily_floor is not None else Decimal("0")
    max_used = initial - equity if profile.max_loss_type == "static" else \
        max(initial, state.highest_midnight_balance) - equity
    return Floors(
        daily_floor=daily_floor,
        max_loss_floor=max_floor,
        binding_floor=binding,
        daily_loss_amount=daily_amount,
        max_loss_amount=max_amount,
        daily_used=daily_used,
        max_used=max_used,
        buffer_cash=buffer_cash,
        equity=equity,
        headroom=equity - binding,
        max_loss_type=profile.max_loss_type,
    )


@dataclass
class Check:
    name: str
    passed: bool
    detail: str


@dataclass
class Decision:
    status: str  # OK | BLOCKED
    checks: list[Check] = field(default_factory=list)
    arithmetic: str = ""
    floors: dict = field(default_factory=dict)
    headroom_before: Decimal = Decimal("0")
    headroom_after: Decimal = Decimal("0")
    buffer_cash: Decimal = Decimal("0")
    size_multiplier: Decimal = Decimal("1")
    correlated_group: str = ""

    @property
    def allowed(self) -> bool:
        return self.status == "OK"

    def as_dict(self) -> dict:
        return {
            "status": self.status,
            "allowed": self.allowed,
            "checks": [c.__dict__ for c in self.checks],
            "arithmetic": self.arithmetic,
            "floors": self.floors,
            "headroom_before": float(self.headroom_before),
            "headroom_after": float(self.headroom_after),
            "buffer_cash": float(self.buffer_cash),
            "size_multiplier": float(self.size_multiplier),
            "correlated_group": self.correlated_group,
        }


CORRELATION_GROUPS = {
    "EURUSD": "usd_majors", "GBPUSD": "usd_majors", "AUDUSD": "usd_majors", "NZDUSD": "usd_majors",
    "USDJPY": "jpy", "EURJPY": "jpy", "GBPJPY": "jpy",
    "USDCHF": "usd_majors", "USDCAD": "usd_majors",
    "XAUUSD": "metals", "XAGUSD": "metals",
    "USOIL": "energy",
    "US30": "indices", "NAS100": "indices", "SPX500": "indices", "GER40": "indices",
    "BTC": "crypto", "ETH": "crypto", "SOL": "crypto", "BNB": "crypto", "XRP": "crypto",
}


def correlation_group(symbol: str, market: str) -> str:
    if symbol in CORRELATION_GROUPS:
        return CORRELATION_GROUPS[symbol]
    if market == "stocks":
        return "stocks"
    return market


def evaluate_trade(
    state: AccountState,
    profile: FirmProfile,
    risk_cfg: dict,
    new_risk_cash: float,
    symbol: str,
    market: str,
    correlated_open_risk: dict[str, Decimal] | None = None,
) -> Decision:
    """Pre-trade gate. Returns BLOCKED with arithmetic when any rule fails."""
    floors = compute_floors(state, profile, float(risk_cfg.get("safety_buffer_pct", 1.0)))
    buffer_cash = floors.buffer_cash
    new_risk = _d(new_risk_cash)
    group = correlation_group(symbol, market)
    correlated_open_risk = correlated_open_risk or {}
    group_risk = _d(correlated_open_risk.get(group, Decimal("0")))

    headroom_before = state.equity - floors.binding_floor
    checks: list[Check] = []

    # 1. Already breached: hard lockout.
    checks.append(Check(
        "Equity above binding floor",
        state.equity > floors.binding_floor,
        f"equity {_money(state.equity)} vs binding floor {_money(floors.binding_floor)}",
    ))

    # 2. Personal daily stop: half of the firm daily limit.
    if profile.daily_loss_pct:
        personal_limit = floors.daily_loss_amount * _d(risk_cfg.get("daily_stop_fraction_of_firm_limit", 0.5))
        day_loss = state.midnight_balance - state.equity
        checks.append(Check(
            "Personal daily stop",
            day_loss < personal_limit,
            f"day loss {_money(day_loss)} vs personal stop {_money(personal_limit)} "
            f"(half of firm daily limit {_money(floors.daily_loss_amount)})",
        ))

    # 3. Trade count and loss streak for the day.
    checks.append(Check(
        "Max trades per day",
        state.trades_today < int(risk_cfg.get("max_trades_per_day", 5)),
        f"{state.trades_today} of {risk_cfg.get('max_trades_per_day', 5)} used",
    ))
    checks.append(Check(
        "Loss streak stop",
        state.consecutive_losses_today < int(risk_cfg.get("max_consecutive_losses_per_day", 3)),
        f"{state.consecutive_losses_today} losses in a row today",
    ))

    # 4. Total and correlated open risk.
    total_open = state.open_risk_cash + state.pending_risk_cash
    max_total = _d(risk_cfg.get("max_total_open_risk_pct", 1.5)) / 100 * state.initial_balance
    checks.append(Check(
        "Total open risk cap",
        total_open + new_risk <= max_total,
        f"open {_money(total_open)} + new {_money(new_risk)} vs cap {_money(max_total)}",
    ))
    max_group = _d(risk_cfg.get("max_correlated_open_risk_pct", 1.0)) / 100 * state.initial_balance
    checks.append(Check(
        "Correlated group risk cap",
        group_risk + new_risk <= max_group,
        f"{group}: open {_money(group_risk)} + new {_money(new_risk)} vs cap {_money(max_group)}",
    ))

    # 5. Post-trade equity must stay above floor + safety buffer.
    worst_case = state.equity - total_open - new_risk
    required = floors.binding_floor + buffer_cash
    checks.append(Check(
        "Headroom after worst case",
        worst_case >= required,
        f"equity {_money(state.equity)} - open risk {_money(total_open)} - new risk {_money(new_risk)} "
        f"= {_money(worst_case)} vs floor {_money(floors.binding_floor)} + buffer {_money(buffer_cash)} "
        f"= {_money(required)}",
    ))

    allowed = all(c.passed for c in checks)
    multiplier = Decimal("1")
    low_headroom = _d(risk_cfg.get("low_headroom_pct", 5.0)) / 100 * state.initial_balance
    if allowed and headroom_before < low_headroom:
        multiplier = _d(risk_cfg.get("low_headroom_risk_multiplier", 0.5))
        checks.append(Check(
            "Low headroom risk cut",
            True,
            f"headroom {_money(headroom_before)} below {_money(low_headroom)}: risk halved",
        ))
        new_risk = new_risk * multiplier

    headroom_after = state.equity - total_open - new_risk - floors.binding_floor
    arithmetic = (
        f"binding floor = max(daily {_money(floors.daily_floor) if floors.daily_floor is not None else 'n/a'}, "
        f"max-loss {_money(floors.max_loss_floor)}) = {_money(floors.binding_floor)}; "
        f"buffer = {_money(buffer_cash)}; new risk = {_money(new_risk)}."
    )
    return Decision(
        status="OK" if allowed else "BLOCKED",
        checks=checks,
        arithmetic=arithmetic,
        floors=floors.as_dict(),
        headroom_before=headroom_before,
        headroom_after=headroom_after,
        buffer_cash=buffer_cash,
        size_multiplier=multiplier,
        correlated_group=group,
    )


def consistency(state: AccountState, profile: FirmProfile) -> dict:
    """Best day as a share of total profit, including losing days."""
    if profile.consistency_pct is None:
        return {"enabled": False, "best_day_share_pct": None, "limit_pct": None,
                "passes": True, "detail": "No consistency rule in this profile."}
    if state.total_profit <= 0:
        share = None
        passes = True
        detail = "No profit yet, so the consistency rule cannot be broken."
    else:
        share = float(state.best_day_profit / state.total_profit * 100)
        passes = share <= profile.consistency_pct
        detail = f"Best day is {share:.1f}% of total profit; limit {profile.consistency_pct:.0f}%."
    return {
        "enabled": True,
        "best_day_share_pct": share,
        "limit_pct": profile.consistency_pct,
        "passes": passes,
        "detail": detail,
    }


def target_progress(state: AccountState, profile: FirmProfile) -> dict:
    gained = state.balance - state.initial_balance
    target = _d(profile.first_target_pct) / 100 * state.initial_balance
    pct = float(max(Decimal("0"), gained) / target * 100) if target > 0 else 0.0
    return {
        "target_pct": profile.first_target_pct,
        "target_cash": float(target),
        "gained": float(gained),
        "progress_pct": round(min(pct, 100.0), 1),
        "reached": gained >= target,
    }
