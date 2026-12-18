"""Software exits: initial stop, profit lock and trailing stop.

The stop level only ever rises. Every comparison and calculation uses Decimal.
The exit reason is the rule that set the current stop.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Optional

from .config import AppConfig
from .models import D, round_price

STOP_INITIAL = "STOP_INITIAL"
PROFIT_LOCK = "PROFIT_LOCK"
TRAILING = "TRAILING"
BROKER_STOP = "BROKER_STOP"
DATA_STALE = "DATA_STALE"
TIME_STOP = "TIME_STOP"
OPPOSITE_SIGNAL = "OPPOSITE_SIGNAL"
END_OF_DAY = "END_OF_DAY"
DAILY_LOSS_LIMIT = "DAILY_LOSS_LIMIT"
KILL_SWITCH = "KILL_SWITCH"
BROKER_STOP_UNAVAILABLE = "BROKER_STOP_UNAVAILABLE"
RECONCILED = "RECONCILED"

STOP_BASED_REASONS = frozenset({STOP_INITIAL, PROFIT_LOCK, TRAILING, BROKER_STOP})
FORCED_REASONS = frozenset({KILL_SWITCH, DAILY_LOSS_LIMIT, END_OF_DAY})
ALL_EXIT_REASONS = frozenset(
    {
        STOP_INITIAL,
        PROFIT_LOCK,
        TRAILING,
        BROKER_STOP,
        DATA_STALE,
        TIME_STOP,
        OPPOSITE_SIGNAL,
        END_OF_DAY,
        DAILY_LOSS_LIMIT,
        KILL_SWITCH,
        BROKER_STOP_UNAVAILABLE,
        RECONCILED,
    }
)


@dataclass(frozen=True)
class ExitDecision:
    stop: Decimal
    rule: str
    peak: Decimal
    exit: bool
    reason: Optional[str]
    stop_changed: bool
    stop_raised: bool
    lock_armed: bool
    trail_armed: bool


class ExitManager:
    """Track the peak and the rising stop for one open trade."""

    def __init__(self, entry_price: Decimal, config: AppConfig):
        self.config = config
        self.entry_price = D(entry_price)
        self.initial_stop = round_price(self.entry_price * (Decimal("1") - D(config.exits.stop_loss_pct)))
        self._stop = self.initial_stop
        self._rule = STOP_INITIAL
        self._peak = self.entry_price
        self._lock_armed = False
        self._trail_armed = False

    @property
    def stop(self) -> Decimal:
        return self._stop

    @property
    def rule(self) -> str:
        return self._rule

    @property
    def peak(self) -> Decimal:
        return self._peak

    @property
    def lock_armed(self) -> bool:
        return self._lock_armed

    @property
    def trail_armed(self) -> bool:
        return self._trail_armed

    @property
    def lock_trigger_price(self) -> Decimal:
        return self.entry_price * (Decimal("1") + D(self.config.exits.profit_lock_trigger_pct))

    @property
    def lock_floor_price(self) -> Decimal:
        return round_price(
            self.entry_price * (Decimal("1") + D(self.config.exits.profit_lock_floor_pct))
        )

    @property
    def trail_activation_price(self) -> Decimal:
        return self.entry_price * (Decimal("1") + D(self.config.exits.trail_activation_pct))

    def update_with_mark(self, mark: Decimal) -> ExitDecision:
        """Mark the latest mid price. Raise the stop when a rule says so, then test the exit."""
        mark = D(mark)
        if mark > self._peak:
            self._peak = mark

        old_stop = self._stop
        proposed_stop = self._stop
        proposed_rule = self._rule
        exits = self.config.exits

        if not self._lock_armed and self._peak >= self.lock_trigger_price:
            self._lock_armed = True

        if self._lock_armed:
            lock_floor = self.lock_floor_price
            if lock_floor > proposed_stop:
                proposed_stop = lock_floor
                proposed_rule = PROFIT_LOCK

        if not self._trail_armed and self._peak >= self.trail_activation_price:
            self._trail_armed = True

        if self._trail_armed:
            trail_stop = round_price(self._peak * (Decimal("1") - D(exits.trail_distance_pct)))
            if trail_stop > proposed_stop:
                proposed_stop = trail_stop
                proposed_rule = TRAILING

        changed = proposed_stop > old_stop
        if changed:
            self._stop = proposed_stop
            self._rule = proposed_rule
        # The stop is never assigned a lower value.

        exited = mark <= self._stop
        return ExitDecision(
            stop=self._stop,
            rule=self._rule,
            peak=self._peak,
            exit=exited,
            reason=self._rule if exited else None,
            stop_changed=changed,
            stop_raised=changed,
            lock_armed=self._lock_armed,
            trail_armed=self._trail_armed,
        )

    @classmethod
    def from_snapshot(
        cls,
        entry_price: Decimal,
        stop: Decimal,
        rule: str,
        peak: Decimal,
        lock_armed: bool,
        trail_armed: bool,
        config: AppConfig,
    ) -> "ExitManager":
        manager = cls(entry_price, config)
        manager._stop = D(stop)
        manager._rule = rule
        manager._peak = D(peak)
        manager._lock_armed = bool(lock_armed)
        manager._trail_armed = bool(trail_armed)
        return manager

    def snapshot(self) -> dict:
        return {
            "entry_price": str(self.entry_price),
            "initial_stop": str(self.initial_stop),
            "stop": str(self._stop),
            "rule": self._rule,
            "peak": str(self._peak),
            "lock_armed": self._lock_armed,
            "trail_armed": self._trail_armed,
        }


def decide_exit(
    manager: ExitManager,
    mark: Optional[Decimal],
    *,
    now: datetime,
    entry_time: datetime,
    last_valid_quote_time: Optional[datetime],
    force_reason: Optional[str],
    opposite_signal: bool,
    config: AppConfig,
) -> tuple[Optional[str], Optional[ExitDecision]]:
    """Apply the full exit priority list.

    1. KILL_SWITCH, DAILY_LOSS_LIMIT, END_OF_DAY
    2. stop rules (STOP_INITIAL, PROFIT_LOCK, TRAILING, BROKER_STOP is external)
    3. DATA_STALE
    4. TIME_STOP
    5. OPPOSITE_SIGNAL

    The manager still updates its peak and stop when a mark exists, even if a forced exit wins.
    """
    decision: Optional[ExitDecision] = None
    if mark is not None:
        decision = manager.update_with_mark(mark)

    if force_reason in FORCED_REASONS:
        return force_reason, decision
    if decision is not None and decision.exit:
        return decision.rule, decision
    if last_valid_quote_time is None or (now - last_valid_quote_time).total_seconds() >= config.data.stale_quote_exit_seconds:
        return DATA_STALE, decision
    if (now - entry_time).total_seconds() > config.exits.max_hold_minutes * 60:
        return TIME_STOP, decision
    if opposite_signal:
        return OPPOSITE_SIGNAL, decision
    return None, decision
