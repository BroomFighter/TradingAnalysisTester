"""Daily risk rules: loss limit, trade cap, loss streak and cooldown.

The daily loss lock is saved in SQLite so a restart cannot clear it. It resets only
when the session date changes.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Optional

from .clock import ensure_utc, utc_now
from .config import AppConfig
from .models import D, decimal_to_str

DAILY_LOSS = "DAILY_LOSS_LIMIT"
MAX_TRADES = "MAX_TRADES"
MAX_CONSECUTIVE_LOSSES = "MAX_CONSECUTIVE_LOSSES"

STOP_REASON_CODES = {
    DAILY_LOSS: "REJECTED_DAILY_LIMIT",
    MAX_TRADES: "REJECTED_MAX_TRADES",
    MAX_CONSECUTIVE_LOSSES: "REJECTED_MAX_LOSSES",
}

REJECTED_COOLDOWN = "REJECTED_COOLDOWN"


@dataclass
class RiskManager:
    config: AppConfig
    session_date: date
    stopped_for_day: bool = False
    stopped_reason: Optional[str] = None
    daily_loss_tripped: bool = False
    realized_pnl: Decimal = Decimal("0")
    trades_count: int = 0
    consecutive_losses: int = 0
    last_exit_time: Optional[datetime] = None
    last_exit_stop_based: bool = False
    equity: Decimal = Decimal("0")
    last_equity: Decimal = Decimal("0")

    @classmethod
    def fresh(cls, config: AppConfig, session_date: date, equity: Decimal = Decimal("0"), last_equity: Decimal = Decimal("0")) -> "RiskManager":
        return cls(
            config=config,
            session_date=session_date,
            equity=D(equity),
            last_equity=D(last_equity),
        )

    def set_account(self, equity: Decimal, last_equity: Decimal) -> None:
        self.equity = D(equity)
        self.last_equity = D(last_equity)

    def begin_session(self, session_date: date, equity: Optional[Decimal] = None, last_equity: Optional[Decimal] = None) -> bool:
        """Start a new session if the date changed. Returns True when state was reset."""
        if equity is not None:
            self.equity = D(equity)
        if last_equity is not None:
            self.last_equity = D(last_equity)
        if session_date == self.session_date:
            return False
        self.session_date = session_date
        self.stopped_for_day = False
        self.stopped_reason = None
        self.daily_loss_tripped = False
        self.realized_pnl = Decimal("0")
        self.trades_count = 0
        self.consecutive_losses = 0
        self.last_exit_time = None
        self.last_exit_stop_based = False
        return True

    @property
    def daily_limit_dollars(self) -> Decimal:
        return self.last_equity * D(self.config.risk.daily_loss_limit_pct)

    @property
    def remaining_loss_budget(self) -> Decimal:
        """How much more can be lost today before the limit trips (never below zero)."""
        limit = self.daily_limit_dollars
        remaining = limit + self.realized_pnl
        return remaining if remaining > 0 else Decimal("0")

    def stop_for_day(self, reason: str) -> None:
        if reason == DAILY_LOSS:
            self.daily_loss_tripped = True
            self.stopped_for_day = True
            self.stopped_reason = DAILY_LOSS
            return
        if self.stopped_for_day and self.daily_loss_tripped:
            return
        if not self.stopped_for_day:
            self.stopped_for_day = True
            self.stopped_reason = reason

    def check_daily_loss(
        self,
        unrealized_pnl: Decimal,
        account_equity_delta: Optional[Decimal] = None,
    ) -> tuple[bool, Decimal, Decimal]:
        """Return (tripped, day_pnl_used, limit_dollars).

        day_pnl = realized_today + unrealized, also compared with equity - last_equity.
        The worse of the two is used.
        """
        limit = self.daily_limit_dollars
        day_pnl = D(self.realized_pnl) + D(unrealized_pnl)
        if account_equity_delta is not None and D(account_equity_delta) < day_pnl:
            day_pnl = D(account_equity_delta)
        if self.last_equity > 0 and day_pnl <= -limit:
            if not self.daily_loss_tripped:
                self.stop_for_day(DAILY_LOSS)
            return True, day_pnl, limit
        return self.daily_loss_tripped, day_pnl, limit

    def on_exit(self, exit_time: datetime, pnl: Decimal, stop_based: bool) -> None:
        """Record a closed trade and apply the trade-count and loss-streak guards."""
        exit_time = ensure_utc(exit_time)
        pnl = D(pnl)
        self.realized_pnl += pnl
        self.trades_count += 1
        if pnl < 0:
            self.consecutive_losses += 1
        else:
            self.consecutive_losses = 0
        self.last_exit_time = exit_time
        self.last_exit_stop_based = bool(stop_based)

        if self.consecutive_losses >= self.config.entries.max_consecutive_losses:
            self.stop_for_day(MAX_CONSECUTIVE_LOSSES)
        elif self.trades_count >= self.config.entries.max_trades_per_day:
            self.stop_for_day(MAX_TRADES)

    def entry_block_reason(self, now: datetime) -> Optional[str]:
        """Reason new entries are blocked by risk, or None."""
        if self.stopped_for_day:
            return STOP_REASON_CODES.get(self.stopped_reason or "", "REJECTED_DAILY_LIMIT")
        if self.trades_count >= self.config.entries.max_trades_per_day:
            return STOP_REASON_CODES[MAX_TRADES]
        if self.consecutive_losses >= self.config.entries.max_consecutive_losses:
            return STOP_REASON_CODES[MAX_CONSECUTIVE_LOSSES]
        cooldown_minutes = self.config.entries.cooldown_after_stop_minutes
        if (
            cooldown_minutes > 0
            and self.last_exit_time is not None
            and self.last_exit_stop_based
        ):
            until = self.last_exit_time + timedelta(minutes=cooldown_minutes)
            if ensure_utc(now) < until:
                return REJECTED_COOLDOWN
        return None

    def cooldown_until(self) -> Optional[datetime]:
        if self.last_exit_time is None or not self.last_exit_stop_based:
            return None
        minutes = self.config.entries.cooldown_after_stop_minutes
        if minutes <= 0:
            return None
        return self.last_exit_time + timedelta(minutes=minutes)

    def snapshot(self) -> dict:
        return {
            "session_date": self.session_date.isoformat(),
            "stopped_for_day": self.stopped_for_day,
            "stopped_reason": self.stopped_reason,
            "daily_loss_tripped": self.daily_loss_tripped,
            "realized_pnl": decimal_to_str(self.realized_pnl),
            "trades_count": self.trades_count,
            "consecutive_losses": self.consecutive_losses,
            "last_exit_time": self.last_exit_time.isoformat() if self.last_exit_time else None,
            "last_exit_stop_based": self.last_exit_stop_based,
            "equity": decimal_to_str(self.equity),
            "last_equity": decimal_to_str(self.last_equity),
            "daily_limit_dollars": decimal_to_str(self.daily_limit_dollars),
            "updated_at": utc_now().isoformat(),
        }

    @classmethod
    def from_snapshot(cls, config: AppConfig, snapshot: dict) -> "RiskManager":
        return cls(
            config=config,
            session_date=date.fromisoformat(snapshot["session_date"]),
            stopped_for_day=bool(snapshot.get("stopped_for_day", False)),
            stopped_reason=snapshot.get("stopped_reason"),
            daily_loss_tripped=bool(snapshot.get("daily_loss_tripped", False)),
            realized_pnl=D(snapshot.get("realized_pnl", "0")),
            trades_count=int(snapshot.get("trades_count", 0)),
            consecutive_losses=int(snapshot.get("consecutive_losses", 0)),
            last_exit_time=(
                ensure_utc(datetime.fromisoformat(snapshot["last_exit_time"]))
                if snapshot.get("last_exit_time")
                else None
            ),
            last_exit_stop_based=bool(snapshot.get("last_exit_stop_based", False)),
            equity=D(snapshot.get("equity", "0")),
            last_equity=D(snapshot.get("last_equity", "0")),
        )
