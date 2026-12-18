"""The single-threaded trading engine.

The same engine runs in live paper mode, in replay with FakeBroker and in tests.
Inputs are closed QQQ bars, option quotes and periodic ticks. It never places a
live order: the broker adapter is always paper-only.
"""

from __future__ import annotations

import json
import shutil
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Optional

from .broker.base import Broker, BrokerAccount, BrokerOrder, BrokerPosition, BrokerQuote
from .clock import SessionSchedule, TradingDay, dual_time, ensure_utc, to_ny, utc_now
from .config import AppConfig
from .contracts import check_entry_quote, select_contract
from .errors import BrokerError, JournalCompletenessError
from .exits import (
    BROKER_STOP,
    BROKER_STOP_UNAVAILABLE,
    DAILY_LOSS_LIMIT,
    DATA_STALE,
    END_OF_DAY,
    KILL_SWITCH,
    STOP_BASED_REASONS,
    ExitManager,
    decide_exit,
)
from .explain import explain_entry, explain_exit, format_duration
from .indicators import IndicatorRow, IndicatorState
from .journal import Journal
from .models import Bar, D, OptionContractInfo, Signal, decimal_to_str, round_price
from .reconcile import orders_to_cancel, positive_positions
from .risk import DAILY_LOSS, RiskManager
from .sizing import size_position
from .strategy import READY, Strategy

TICK = Decimal("0.01")
SNAPSHOT_SECONDS = 15.0
ACCEPTED = "ACCEPTED"


@dataclass
class PositionState:
    trade_id: int
    signal_id: Optional[int]
    contract: OptionContractInfo
    direction: str
    qty: int
    entry_price: Decimal
    entry_time: datetime
    entry_order_id: str
    entry_client_order_id: str
    limit_price: Decimal
    requested_qty: int
    entry_bid: Decimal
    entry_ask: Decimal
    entry_mid: Decimal
    entry_spread: Decimal
    entry_slippage: Decimal
    manager: ExitManager
    initial_stop: Decimal
    broker_stop_order_id: Optional[str] = None
    broker_stop_active: bool = False
    broker_stop_price: Optional[Decimal] = None
    broker_stop_absent_reason: Optional[str] = "Pending broker stop placement"
    last_broker_stop_attempt: Optional[datetime] = None
    last_mark: Optional[Decimal] = None
    last_bid: Optional[Decimal] = None
    last_ask: Optional[Decimal] = None
    last_quote_time: Optional[datetime] = None
    last_valid_quote_time: Optional[datetime] = None
    lowest_mark: Optional[Decimal] = None
    mfe_dollars: Decimal = Decimal("0")
    mae_dollars: Decimal = Decimal("0")
    mfe_pct: Decimal = Decimal("0")
    mae_pct: Decimal = Decimal("0")
    exit_in_progress: bool = False
    pending_exit_reason: Optional[str] = None
    pending_exit_order_id: Optional[str] = None
    exit_order_ids: list = field(default_factory=list)
    opposite_pending: bool = False
    indicators: dict = field(default_factory=dict)
    qqq_price: Decimal = Decimal("0")
    last_snapshot_time: Optional[datetime] = None
    entry_time_both: str = ""

    def __post_init__(self) -> None:
        self.entry_price = D(self.entry_price)
        self.entry_time = ensure_utc(self.entry_time)
        self.limit_price = D(self.limit_price)
        self.entry_bid = D(self.entry_bid)
        self.entry_ask = D(self.entry_ask)
        self.entry_mid = D(self.entry_mid)
        self.entry_spread = D(self.entry_spread)
        self.entry_slippage = D(self.entry_slippage)
        self.initial_stop = D(self.initial_stop)
        if self.lowest_mark is None:
            self.lowest_mark = self.entry_price
        else:
            self.lowest_mark = D(self.lowest_mark)
        if self.last_mark is not None:
            self.last_mark = D(self.last_mark)
        if self.last_bid is not None:
            self.last_bid = D(self.last_bid)
        if self.last_ask is not None:
            self.last_ask = D(self.last_ask)
        if self.broker_stop_price is not None:
            self.broker_stop_price = D(self.broker_stop_price)
        self.indicators = {
            k: (str(v) if v is not None else None) for k, v in (self.indicators or {}).items()
        }
        self.qqq_price = D(self.qqq_price)

    def to_state(self) -> dict:
        return {
            "signal_id": self.signal_id,
            "contract": self.contract.to_dict(),
            "direction": self.direction,
            "qty": self.qty,
            "entry_price": str(self.entry_price),
            "entry_time": self.entry_time.isoformat(),
            "entry_order_id": self.entry_order_id,
            "entry_client_order_id": self.entry_client_order_id,
            "limit_price": str(self.limit_price),
            "requested_qty": self.requested_qty,
            "entry_bid": str(self.entry_bid),
            "entry_ask": str(self.entry_ask),
            "entry_mid": str(self.entry_mid),
            "entry_spread": str(self.entry_spread),
            "entry_slippage": str(self.entry_slippage),
            "manager": self.manager.snapshot(),
            "initial_stop": str(self.initial_stop),
            "broker_stop_order_id": self.broker_stop_order_id,
            "broker_stop_active": self.broker_stop_active,
            "broker_stop_price": str(self.broker_stop_price) if self.broker_stop_price is not None else None,
            "broker_stop_absent_reason": self.broker_stop_absent_reason,
            "last_broker_stop_attempt": self.last_broker_stop_attempt.isoformat() if self.last_broker_stop_attempt else None,
            "last_mark": str(self.last_mark) if self.last_mark is not None else None,
            "last_bid": str(self.last_bid) if self.last_bid is not None else None,
            "last_ask": str(self.last_ask) if self.last_ask is not None else None,
            "last_quote_time": self.last_quote_time.isoformat() if self.last_quote_time else None,
            "last_valid_quote_time": self.last_valid_quote_time.isoformat() if self.last_valid_quote_time else None,
            "lowest_mark": str(self.lowest_mark) if self.lowest_mark is not None else None,
            "mfe_dollars": str(self.mfe_dollars),
            "mae_dollars": str(self.mae_dollars),
            "mfe_pct": str(self.mfe_pct),
            "mae_pct": str(self.mae_pct),
            "exit_order_ids": list(self.exit_order_ids),
            "opposite_pending": self.opposite_pending,
            "indicators": self.indicators,
            "qqq_price": str(self.qqq_price),
            "last_snapshot_time": self.last_snapshot_time.isoformat() if self.last_snapshot_time else None,
            "entry_time_both": self.entry_time_both,
        }

    @classmethod
    def from_state(cls, trade_id: int, state: dict, config: AppConfig) -> "PositionState":
        c = state["contract"]
        contract = OptionContractInfo(
            symbol=c["symbol"],
            underlying_symbol=c.get("underlying_symbol", "QQQ"),
            expiration_date=date.fromisoformat(c["expiration_date"]),
            strike_price=D(c["strike_price"]),
            contract_type=c["contract_type"],
            tradable=c.get("tradable", True),
            status=c.get("status", "active"),
        )
        ms = state["manager"]
        manager = ExitManager.from_snapshot(
            entry_price=D(ms["entry_price"]),
            stop=D(ms["stop"]),
            rule=ms["rule"],
            peak=D(ms["peak"]),
            lock_armed=bool(ms["lock_armed"]),
            trail_armed=bool(ms["trail_armed"]),
            config=config,
        )
        parse_dt = lambda value: ensure_utc(datetime.fromisoformat(value)) if value else None
        return cls(
            trade_id=trade_id,
            signal_id=state.get("signal_id"),
            contract=contract,
            direction=state["direction"],
            qty=int(state["qty"]),
            entry_price=D(state["entry_price"]),
            entry_time=parse_dt(state["entry_time"]),
            entry_order_id=state["entry_order_id"],
            entry_client_order_id=state["entry_client_order_id"],
            limit_price=D(state["limit_price"]),
            requested_qty=int(state.get("requested_qty", state["qty"])),
            entry_bid=D(state["entry_bid"]),
            entry_ask=D(state["entry_ask"]),
            entry_mid=D(state["entry_mid"]),
            entry_spread=D(state["entry_spread"]),
            entry_slippage=D(state["entry_slippage"]),
            manager=manager,
            initial_stop=D(state["initial_stop"]),
            broker_stop_order_id=state.get("broker_stop_order_id"),
            broker_stop_active=bool(state.get("broker_stop_active", False)),
            broker_stop_price=D(state["broker_stop_price"]) if state.get("broker_stop_price") is not None else None,
            broker_stop_absent_reason=state.get("broker_stop_absent_reason"),
            last_broker_stop_attempt=parse_dt(state.get("last_broker_stop_attempt")),
            last_mark=D(state["last_mark"]) if state.get("last_mark") is not None else None,
            last_bid=D(state["last_bid"]) if state.get("last_bid") is not None else None,
            last_ask=D(state["last_ask"]) if state.get("last_ask") is not None else None,
            last_quote_time=parse_dt(state.get("last_quote_time")),
            last_valid_quote_time=parse_dt(state.get("last_valid_quote_time")),
            lowest_mark=D(state["lowest_mark"]) if state.get("lowest_mark") is not None else None,
            mfe_dollars=D(state.get("mfe_dollars", "0")),
            mae_dollars=D(state.get("mae_dollars", "0")),
            mfe_pct=D(state.get("mfe_pct", "0")),
            mae_pct=D(state.get("mae_pct", "0")),
            exit_order_ids=list(state.get("exit_order_ids", [])),
            opposite_pending=bool(state.get("opposite_pending", False)),
            indicators=dict(state.get("indicators", {})),
            qqq_price=D(state.get("qqq_price", "0")),
            last_snapshot_time=parse_dt(state.get("last_snapshot_time")),
            entry_time_both=state.get("entry_time_both", ""),
        )


class Engine:
    def __init__(
        self,
        config: AppConfig,
        broker: Broker,
        journal: Journal,
        schedule: Optional[SessionSchedule] = None,
        *,
        clock: Optional[Callable[[], datetime]] = None,
        sleep_fn: Optional[Callable[[float], None]] = None,
        subscribe_option: Optional[Callable[[str], None]] = None,
        unsubscribe_option: Optional[Callable[[str], None]] = None,
        stop_file: Optional[str | Path] = None,
        control_dir: Optional[str | Path] = None,
    ):
        self.config = config
        self.broker = broker
        self.journal = journal
        self.schedule = schedule or SessionSchedule()
        self._clock = clock or utc_now
        self._sleep_fn = sleep_fn or self._default_sleep
        self.subscribe_option = subscribe_option
        self.unsubscribe_option = unsubscribe_option
        self.stop_file = Path(stop_file) if stop_file else None
        self.control_dir = Path(control_dir) if control_dir else None
        self.indicators = IndicatorState()
        self.strategy = Strategy(config)
        self.risk: Optional[RiskManager] = None
        self.account: Optional[BrokerAccount] = None
        self.session_date: Optional[date] = None
        self.position: Optional[PositionState] = None
        self.paused = False
        self.kill_switch = False
        self.halted = False
        self.halt_reason: Optional[str] = None
        self.last_bar_ts: Optional[datetime] = None
        self.last_bar_closed_at: Optional[datetime] = None
        self.last_bar_row: Optional[IndicatorRow] = None
        self.current_qqq_price: Optional[Decimal] = None
        self.warnings: list[dict] = []
        self._warning_times: dict[str, datetime] = {}
        self.consecutive_api_failures = 0
        self.last_reconcile_time: Optional[datetime] = None
        self.last_account_refresh: Optional[datetime] = None
        self.last_broker_stop_check: Optional[datetime] = None
        self.stale_warned = False
        self.invalid_quote_warned = False
        self._initialized = False
        self._last_publish: Optional[datetime] = None
        self._last_status: Optional[str] = None
        self._last_equity_seen: Optional[tuple] = None
        self._processed_commands: set[str] = set()

    @staticmethod
    def _default_sleep(seconds: float) -> None:
        import time

        time.sleep(seconds)

    def _now(self) -> datetime:
        return ensure_utc(self._clock())

    def _sleep(self, seconds: float) -> None:
        if seconds > 0:
            self._sleep_fn(seconds)

    # ------------------------------------------------------------------
    # Broker calls and warnings
    # ------------------------------------------------------------------
    def _record_api_failure(self, exc: Exception) -> None:
        self.consecutive_api_failures += 1
        self._warn("BROKER_API_ERROR", f"Broker call failed ({self.consecutive_api_failures} in a row): {exc}", self._now(), dedupe=0)
        if self.consecutive_api_failures >= 5 and not self.halted:
            self._emergency_halt(f"Five broker calls failed in a row. Last error: {exc}")

    def _broker(self, fn: Callable, *args, **kwargs):
        try:
            result = fn(*args, **kwargs)
        except BrokerError as exc:
            self._record_api_failure(exc)
            raise
        except Exception as exc:  # SDK or network errors are wrapped as BrokerError by the adapter.
            wrapped = BrokerError(str(exc))
            self._record_api_failure(wrapped)
            raise wrapped from exc
        self.consecutive_api_failures = 0
        return result

    def _emergency_halt(self, message: str) -> None:
        self.halted = True
        self.paused = True
        self.halt_reason = message
        self._warn("HALTED", message, self._now(), dedupe=0)
        if self.position is not None:
            symbol = self.position.contract.symbol
            try:
                self.broker.cancel_order(self.position.broker_stop_order_id) if self.position.broker_stop_active and self.position.broker_stop_order_id else None
            except Exception:
                pass
            try:
                self.broker.close_position(symbol)
            except Exception:
                pass
        if self.position is not None:
            try:
                self.journal.add_event(self.position.trade_id, self._now(), "SYSTEM_WARNING", message)
            except Exception:
                pass
        try:
            self.journal.set_bot_state({"halted": True, "halt_reason": message, "paused": True, "status": "HALTED"})
        except Exception:
            pass

    def _warn(self, code: str, message: str, now: datetime, dedupe: float = 30.0) -> None:
        now = ensure_utc(now)
        last = self._warning_times.get(code)
        if dedupe and last is not None and (now - last).total_seconds() < dedupe:
            return
        self._warning_times[code] = now
        entry = {"ts": now.isoformat(), "ts_both": dual_time(now), "code": code, "message": message}
        self.warnings.append(entry)
        self.warnings = self.warnings[-25:]
        try:
            self.journal.log_jsonl("warning", entry)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Session, account and state
    # ------------------------------------------------------------------
    def on_feed_status(self, level: str, code: str, message: str, ts: Optional[datetime] = None) -> None:
        """Record a data-feed status message from the live feed threads."""
        now = ensure_utc(ts) if ts is not None else self._now()
        if str(level).upper() == "INFO":
            try:
                self.journal.log_jsonl("feed", {"code": code, "message": message, "ts": now.isoformat()})
            except Exception:
                pass
        else:
            self._warn(code, message, now, dedupe=5.0)

    def initialize(self, session_date: Optional[date] = None, account: Optional[BrokerAccount] = None) -> None:
        now = self._now()
        today = session_date or to_ny(now).date()
        if account is None:
            account = self._broker(self.broker.get_account)
        self.account = account
        snapshot = self.journal.load_risk_state(today)
        if snapshot is not None:
            self.risk = RiskManager.from_snapshot(self.config, snapshot)
            self.risk.set_account(account.equity, account.last_equity)
        else:
            self.risk = RiskManager.fresh(self.config, today, equity=account.equity, last_equity=account.last_equity)
        self.session_date = today
        self.last_account_refresh = now
        self._last_equity_seen = (str(account.equity), str(account.last_equity))
        self._initialized = True
        self.journal.save_risk_state(self.risk)
        self._publish_state(now)

    def _refresh_account(self, now: Optional[datetime] = None) -> BrokerAccount:
        account = self._broker(self.broker.get_account)
        self.account = account
        if self.risk is not None:
            self.risk.set_account(account.equity, account.last_equity)
        self.last_account_refresh = now or self._now()
        return account

    def warmup(self, bars: list[Bar]) -> None:
        """Feed historical closed bars into the indicators without emitting signals."""
        last_row: Optional[IndicatorRow] = None
        for bar in sorted(bars, key=lambda b: b.timestamp):
            if not self.schedule.is_regular_bar_time(bar.timestamp):
                continue
            if self.last_bar_ts is not None and bar.timestamp <= self.last_bar_ts:
                continue
            row = self.indicators.update(bar)
            self.journal.record_bar(row)
            self.last_bar_ts = row.timestamp
            last_row = row
        if last_row is not None:
            self.last_bar_row = last_row
            self.strategy.prime(last_row)
            self.last_bar_closed_at = None  # do not call the feed stale before the first live bar

    def _start_new_session(self, day: TradingDay, now: datetime) -> None:
        if self.position is not None and not self.position.exit_in_progress:
            self._exit_position(END_OF_DAY, now, bid=self.position.last_bid, mark=self.position.last_mark)
        account = self._refresh_account(now)
        assert self.risk is not None
        changed = self.risk.begin_session(day.date, equity=account.equity, last_equity=account.last_equity)
        if changed:
            self.risk.set_account(account.equity, account.last_equity)
        self.session_date = day.date
        self.kill_switch = False
        self.journal.save_risk_state(self.risk)
        self.journal.log_jsonl("session_start", {"session_date": day.date.isoformat(), "open": day.open.isoformat(), "close": day.close.isoformat()})

    def _save_position_state(self) -> None:
        if self.position is not None:
            self.journal.update_trade_state(self.position.trade_id, self.position.to_state())

    def _client_id(self, tag: str) -> str:
        return f"qp-{tag}-{uuid.uuid4().hex[:24]}"

    # ------------------------------------------------------------------
    # Bars
    # ------------------------------------------------------------------
    def on_bar(self, bar: Bar) -> None:
        if bar.symbol.upper() != "QQQ":
            return
        bar = Bar(
            symbol=bar.symbol.upper(), timestamp=bar.timestamp, open=bar.open, high=bar.high,
            low=bar.low, close=bar.close, volume=bar.volume, source=bar.source,
        )
        if not self.schedule.is_regular_bar_time(bar.timestamp):
            return
        if self.last_bar_ts is not None and bar.timestamp <= self.last_bar_ts:
            return
        if self.last_bar_ts is not None and (bar.timestamp - self.last_bar_ts) > timedelta(minutes=1):
            missing = int((bar.timestamp - self.last_bar_ts).total_seconds() // 60) - 1
            self._warn("BAR_GAP", f"{missing} one-minute bar(s) missing before {dual_time(bar.timestamp)}.", self._now(), dedupe=0)
        now = self._now()
        day = self.schedule.day_for(to_ny(bar.timestamp).date())
        if day is None:
            return
        if not self._initialized:
            self.initialize(day.date)
        elif self.session_date is None:
            self.session_date = day.date
        elif day.date > self.session_date:
            self._start_new_session(day, now)
        elif day.date < self.session_date:
            return

        row = self.indicators.update(bar)
        self.last_bar_row = row
        self.last_bar_ts = row.timestamp
        self.last_bar_closed_at = bar.close_time
        self.current_qqq_price = row.close
        self.journal.record_bar(row)
        if self.position is not None:
            self.position.qqq_price = row.close
            self.position.indicators = {
                "ema9": str(row.ema9), "ema21": str(row.ema21), "ema50": str(row.ema50),
                "vwap": str(row.vwap) if row.vwap is not None else None,
            }

        signal = self.strategy.observe(row)

        if self.position is not None and not self.position.exit_in_progress:
            # A snapshot at every bar close while a trade is open.
            self._add_snapshot(self.position, bar.close_time, "BAR_CLOSE")

        if signal is not None:
            if self.position is not None:
                direction = self.position.direction
                opposite = (direction == "CALL" and signal.direction == "PUT") or (
                    direction == "PUT" and signal.direction == "CALL"
                )
                if opposite:
                    self.journal.record_signal(
                        signal,
                        reason="REJECTED_CLOSING_PREVIOUS",
                        taken=False,
                        detail={"guards": [{"guard": "ONE_POSITION", "passed": False, "note": "opposite cross closes the open trade; no same-bar reversal"}]},
                    )
                    self.position.opposite_pending = True
                    self.journal.add_event(
                        self.position.trade_id, now, "OPPOSITE_SIGNAL_SEEN",
                        f"A closed QQQ bar crossed all four lines the other way ({signal.direction}). The open {direction} position will be closed if no higher-priority exit applies.",
                    )
                    self._save_position_state()
                    self._evaluate_position(now, use_last_mark=True, opposite=True)
                else:
                    self.journal.record_signal(
                        signal,
                        reason="REJECTED_POSITION_OPEN",
                        taken=False,
                        detail={"guards": [{"guard": "ONE_POSITION", "passed": False, "note": "a position is already open"}]},
                    )
                self._publish_state(now)
                return
            self._handle_candidate(signal, day, now)
            return

        if self.position is not None and not self.position.exit_in_progress:
            self._evaluate_position(now, use_last_mark=True)
        self._publish_state(now)

    # ------------------------------------------------------------------
    # Candidate guards and entry
    # ------------------------------------------------------------------
    @staticmethod
    def _add_guard(signal: Signal, name: str, passed: bool, note: str = "") -> None:
        signal.guards.append({"guard": name, "passed": bool(passed), "note": note})

    def _reject(self, signal: Signal, signal_id: Optional[int], reason: str, note: str = "", now: Optional[datetime] = None):
        if note:
            self._add_guard(signal, reason, False, note)
        if signal_id is None:
            self.journal.record_signal(signal, reason=reason, taken=False)
        else:
            self.journal.update_signal(signal_id, reason, False, note or None)
        return None

    def _handle_candidate(self, signal: Signal, day: TradingDay, now: datetime):
        cfg = self.config
        # Optional strategy filters (min distance / stacked EMAs).
        if signal.reason != READY:
            self.journal.record_signal(signal, reason=signal.reason, taken=False)
            return None

        if self.halted:
            return self._reject(signal, None, "REJECTED_PAUSED", "bot is halted")
        if self.paused or self.kill_switch:
            return self._reject(signal, None, "REJECTED_PAUSED", "entries are paused or a flatten command is active")

        window_status = self.schedule.entry_window_status(signal.timestamp, cfg)
        self._add_guard(signal, "ENTRY_WINDOW", window_status == "ALLOWED", f"bar time status: {window_status}")
        if window_status != "ALLOWED":
            return self._reject(signal, None, "REJECTED_OUTSIDE_WINDOW", f"bar is outside the entry window ({window_status})")

        assert self.risk is not None
        risk_reason = self.risk.entry_block_reason(now)
        self._add_guard(signal, "RISK_GUARDS", risk_reason is None, risk_reason or "risk guards passed")
        if risk_reason is not None:
            return self._reject(signal, None, risk_reason, f"risk guard: {risk_reason}")

        if self.last_bar_closed_at is None or (now - self.last_bar_closed_at).total_seconds() > cfg.data.stale_quote_exit_seconds:
            self._add_guard(signal, "DATA_FRESH", False, "QQQ bar feed is stale")
            return self._reject(signal, None, "REJECTED_DATA_STALE", "QQQ bar feed is stale; entries are paused")

        if self.account is None or not self.account.active:
            self._add_guard(signal, "ACCOUNT_ACTIVE", False, "account is not active or is trading blocked")
            return self._reject(signal, None, "REJECTED_ACCOUNT_BLOCKED", "account is not active or is trading blocked")
        self._add_guard(signal, "ACCOUNT_ACTIVE", True, "account active and not blocked")

        today = to_ny(signal.timestamp).date()
        expiration_gte = today + timedelta(days=cfg.contract.min_dte)
        expiration_lte = today + timedelta(days=cfg.contract.max_dte)
        try:
            contracts = self._broker(self.broker.get_option_contracts, "QQQ", expiration_gte, expiration_lte)
        except BrokerError as exc:
            return self._reject(signal, None, "REJECTED_BROKER_ERROR", f"contract lookup failed: {exc}")
        selection = select_contract(contracts, signal.direction, signal.close, today, cfg)
        self._add_guard(
            signal, "CONTRACT_SELECTION", selection.contract is not None,
            f"chose {selection.contract.symbol}" if selection.contract else "no tradable contract in the allowed expiry range",
        )
        if selection.contract is None:
            return self._reject(signal, None, selection.reason or "REJECTED_NO_CONTRACT", "no tradable contract in the allowed expiry range")
        contract = selection.contract

        if contract.expiration_date == today and now >= self.schedule.expiration_open_cutoff(day, cfg):
            return self._reject(signal, None, "REJECTED_OUTSIDE_WINDOW", "expiration-day opening cutoff reached")

        try:
            quote = self._broker(self.broker.get_latest_quote, contract.symbol)
        except BrokerError as exc:
            return self._reject(signal, None, "REJECTED_BROKER_ERROR", f"quote lookup failed: {exc}")
        if quote is None:
            self._add_guard(signal, "QUOTE_AVAILABLE", False, "no quote returned")
            return self._reject(signal, None, "REJECTED_NO_QUOTE", "no quote returned for the chosen contract")
        if (now - quote.timestamp).total_seconds() > cfg.data.stale_quote_warning_seconds:
            self._add_guard(signal, "QUOTE_FRESH", False, f"quote age is above the stale warning limit: {quote.timestamp.isoformat()}")
            return self._reject(signal, None, "REJECTED_DATA_STALE", "option quote is stale; entries are paused")
        quote_check = check_entry_quote(quote, cfg)
        self._add_guard(signal, "QUOTE_CHECK", quote_check.ok, quote_check.detail.get("note", "bid/ask/spread/mid accepted"))
        if not quote_check.ok:
            return self._reject(signal, None, quote_check.reason or "REJECTED_POOR_QUOTE", str(quote_check.detail.get("note", "")))

        size = size_position(self.risk.last_equity, quote.ask, self.account.options_buying_power, cfg)
        self._add_guard(signal, "POSITION_SIZE", size.ok, f"qty {size.qty}; {size.reason or 'risk, cost and buying-power caps passed'}")
        if not size.ok:
            return self._reject(signal, None, size.reason or "REJECTED_TOO_SMALL", "position size is below one contract")

        signal.reason = "TAKEN"
        signal.taken = True
        detail = {
            "guards": list(signal.guards),
            "contract_selection": selection.detail,
            "entry_quote": quote.to_dict(),
            "quote_check": quote_check.detail,
            "sizing": size.to_dict(),
        }
        signal_id = self.journal.record_signal(signal, reason="TAKEN", taken=True, detail=detail)
        self._enter_position(signal, signal_id, contract, quote, size, now)
        return signal_id

    def _why_detail(self, signal: Signal, qty: int, contract: OptionContractInfo) -> dict:
        prev_indicators = signal.detail.get("previous_indicators", {})
        bar = signal.bar
        return {
            "bar": {**bar.to_dict(), "timestamp_both": dual_time(signal.timestamp)},
            "indicators": {k: (str(v) if v is not None else None) for k, v in signal.indicators.items()},
            "distances_dollars": {k: str(v) for k, v in signal.distances_dollars.items()},
            "distances_pct": {k: str(v) for k, v in signal.distances_pct.items()},
            "previous": {
                "close": str(signal.previous_close),
                "above_all": signal.previous_above_all,
                "below_all": signal.previous_below_all,
                "indicators": prev_indicators,
            },
            "direction": signal.direction,
            "guards": json.loads(json.dumps(signal.guards, default=str)),
            "data_source": "QQQ bars: IEX (part of market volume); IEX VWAP; option quotes: indicative (approximate, delayed)",
            "warnings": [f"{w['code']}: {w['message']}" for w in self.warnings[-5:]],
            "plain_english": explain_entry(signal, qty, contract.symbol),
        }

    def _order_plan(self, contract: OptionContractInfo, qty: int, requested_qty: int, limit_price: Decimal, fill_price: Decimal, fill_time: datetime, quote: BrokerQuote, manager: ExitManager, order_id: str) -> dict:
        planned_stop_risk = (fill_price - manager.stop) * Decimal(qty) * Decimal("100")
        maximum_debit_at_risk = fill_price * Decimal(qty) * Decimal("100")
        return {
            "contract": contract.to_dict(),
            "quantity": qty,
            "requested_quantity": requested_qty,
            "bid": str(quote.bid),
            "ask": str(quote.ask),
            "mid": str(quote.mid),
            "limit_price": str(limit_price),
            "fill_price": str(fill_price),
            "fill_time": fill_time.isoformat(),
            "fill_time_both": dual_time(fill_time),
            "slippage_vs_ask": str(fill_price - quote.ask),
            "spread": str(quote.spread),
            "order_ids": [order_id],
            "initial_stop_source": "fill",
            "stop_plan": {
                "initial_stop": str(manager.stop),
                "lock_trigger_price": str(manager.lock_trigger_price),
                "lock_floor_price": str(manager.lock_floor_price),
                "trail_activation_price": str(manager.trail_activation_price),
                "trail_distance_pct": str(self.config.exits.trail_distance_pct),
                "planned_stop_risk": str(planned_stop_risk),
                "maximum_debit_at_risk": str(maximum_debit_at_risk),
                "broker_stop_id": None,
                "broker_stop_active": None,
                "broker_stop_absent_reason": "Pending broker stop placement",
            },
        }

    def _update_detail_stop_plan(self, pos: PositionState) -> None:
        row = self.journal.store.fetchone("SELECT detail_json FROM trades WHERE id=?", (pos.trade_id,))
        if row is None:
            return
        try:
            detail = json.loads(row["detail_json"])
        except (TypeError, json.JSONDecodeError):
            return
        plan = detail.setdefault("order", {}).setdefault("stop_plan", {})
        plan.update(
            {
                "initial_stop": str(pos.initial_stop),
                "lock_trigger_price": str(pos.manager.lock_trigger_price),
                "lock_floor_price": str(pos.manager.lock_floor_price),
                "trail_activation_price": str(pos.manager.trail_activation_price),
                "trail_distance_pct": str(self.config.exits.trail_distance_pct),
                "broker_stop_id": pos.broker_stop_order_id,
                "broker_stop_active": pos.broker_stop_active,
                "broker_stop_absent_reason": pos.broker_stop_absent_reason,
                "broker_stop_price": str(pos.broker_stop_price) if pos.broker_stop_price is not None else None,
            }
        )
        self.journal.update_trade_detail(pos.trade_id, detail)

    def _record_order(self, pos: Optional[PositionState], order: BrokerOrder, role: str, detail: Optional[dict] = None) -> None:
        payload = order.to_dict()
        payload["role"] = role
        payload["detail"] = detail or {}
        self.journal.record_order(pos.trade_id if pos is not None else None, self._now(), payload)

    def _entry_poll(self, order_id: str) -> BrokerOrder:
        cfg = self.config.orders
        assert self.risk is not None
        deadline = self._now() + timedelta(seconds=cfg.entry_timeout_seconds)
        while True:
            order = self._broker(self.broker.get_order, order_id)
            if order.status == "filled" or order.is_terminal:
                return order
            now = self._now()
            if now >= deadline:
                return order
            self._sleep(min(cfg.poll_interval_seconds, max(0.0, (deadline - now).total_seconds())))

    def _enter_position(self, signal: Signal, signal_id: int, contract: OptionContractInfo, quote: BrokerQuote, size, now: datetime) -> None:
        cfg = self.config
        limit_price = round_price(quote.ask + D(cfg.orders.entry_limit_buffer))
        client_id = self._client_id("E")
        try:
            submitted = self._broker(
                self.broker.submit_limit_order, contract.symbol, size.qty, limit_price, "buy", "buy_to_open", client_id
            )
        except BrokerError as exc:
            self.journal.update_signal(signal_id, "REJECTED_ORDER_ERROR", False, f"entry submit failed: {exc}")
            return
        self.journal.record_order(None, now, {**submitted.to_dict(), "role": "ENTRY_LIMIT", "detail": {"event": "submitted"}})
        try:
            order = self._entry_poll(submitted.id)
            if order.status != "filled" and not order.is_terminal:
                # Entry timeout: cancel, wait for confirmation, accept any partial fill.
                try:
                    self._broker(self.broker.cancel_order, order.id)
                except BrokerError:
                    pass
                cancel_deadline = self._now() + timedelta(seconds=cfg.orders.cancel_confirm_timeout_seconds)
                while True:
                    order = self._broker(self.broker.get_order, order.id)
                    if order.is_terminal or order.status == "filled":
                        break
                    current = self._now()
                    if current >= cancel_deadline:
                        break
                    self._sleep(min(cfg.orders.poll_interval_seconds, max(0.0, (cancel_deadline - current).total_seconds())))
        except BrokerError as exc:
            self.journal.update_signal(signal_id, "REJECTED_ORDER_ERROR", False, f"entry order polling failed: {exc}")
            return

        if order.status == "filled" or order.filled_qty > 0:
            pass
        else:
            self.journal.record_order(None, self._now(), {**order.to_dict(), "role": "ENTRY_LIMIT", "detail": {"event": "unfilled"}})
            reason = "REJECTED_ENTRY_UNFILLED"
            self.journal.update_signal(signal_id, reason, False, f"entry not filled within {cfg.orders.entry_timeout_seconds:g}s; cancel status {order.status}")
            return
        if order.status not in {"filled", "canceled", "expired"} and not order.is_terminal:
            self.journal.record_order(None, self._now(), {**order.to_dict(), "role": "ENTRY_LIMIT", "detail": {"event": "cancel_unconfirmed"}})
            self.journal.update_signal(signal_id, "REJECTED_ORDER_ERROR", False, "cancel was not confirmed after entry timeout")
            return

        filled_qty = int(order.filled_qty or 0)
        if filled_qty <= 0 or order.filled_avg_price is None:
            self.journal.update_signal(signal_id, "REJECTED_ENTRY_UNFILLED", False, "no contracts filled")
            return
        fill_price = D(order.filled_avg_price)
        fill_time = order.filled_at or self._now()
        manager = ExitManager(entry_price=fill_price, config=cfg)
        initial_decision = manager.update_with_mark(quote.mid)
        initial_stop = manager.stop

        pos = PositionState(
            trade_id=0,
            signal_id=signal_id,
            contract=contract,
            direction=signal.direction,
            qty=filled_qty,
            entry_price=fill_price,
            entry_time=fill_time,
            entry_order_id=order.id,
            entry_client_order_id=order.client_order_id or client_id,
            limit_price=limit_price,
            requested_qty=size.qty,
            entry_bid=quote.bid,
            entry_ask=quote.ask,
            entry_mid=quote.mid,
            entry_spread=quote.spread,
            entry_slippage=fill_price - quote.ask,
            manager=manager,
            initial_stop=initial_stop,
            last_mark=quote.mid,
            last_bid=quote.bid,
            last_ask=quote.ask,
            last_quote_time=fill_time,
            last_valid_quote_time=fill_time,
            lowest_mark=quote.mid,
            indicators={k: (str(v) if v is not None else None) for k, v in signal.indicators.items()},
            qqq_price=signal.close,
            last_snapshot_time=fill_time,
            entry_time_both=dual_time(fill_time),
        )

        detail = {
            "environment": {
                "paper_only": True,
                "result_label": "INDICATIVE_FEED_SIMULATION",
                "qqq_bar_feed": "IEX",
                "vwap_label": "IEX_VWAP",
                "option_quote_feed": "indicative",
            },
            "why": self._why_detail(signal, filled_qty, contract),
            "order": self._order_plan(contract, filled_qty, size.qty, limit_price, fill_price, fill_time, quote, manager, order.id),
        }
        trade_id = self.journal.open_trade(
            signal_id=signal_id,
            contract=contract.to_dict(),
            direction=signal.direction,
            qty=filled_qty,
            entry_time=fill_time,
            entry_price=fill_price,
            detail=detail,
            state=pos.to_state(),
        )
        pos.trade_id = trade_id
        self.position = pos
        self._record_order(pos, order, "ENTRY_LIMIT", {"event": "final"})
        self.journal.add_event(
            trade_id, fill_time, "TRADE_OPENED",
            f"Bought {filled_qty} {signal.direction.lower()} contract(s) {contract.symbol} at ${fill_price} (ask ${quote.ask}, limit ${limit_price}).",
        )
        self.journal.add_event(
            trade_id, fill_time, "STOP_INITIAL_SET",
            f"Initial software stop ${initial_stop} = fill ${fill_price} x (1 - {cfg.exits.stop_loss_pct}).",
        )
        self._add_snapshot(pos, fill_time, "ENTRY")
        self._save_position_state()
        if self.subscribe_option is not None:
            try:
                self.subscribe_option(contract.symbol)
            except Exception as exc:
                self._warn("OPTION_SUBSCRIBE_FAILED", f"Could not subscribe to option quotes for {contract.symbol}: {exc}", fill_time)

        # Broker-side crash insurance.
        if cfg.safety.broker_stop_on:
            try:
                stop_order = self._broker(
                    self.broker.submit_stop_order, contract.symbol, filled_qty, manager.stop, "sell", "sell_to_close", self._client_id("S")
                )
            except BrokerError as exc:
                pos.broker_stop_active = False
                pos.broker_stop_order_id = None
                pos.broker_stop_price = None
                pos.broker_stop_absent_reason = f"Broker rejected protective stop: {exc}"
                pos.last_broker_stop_attempt = self._now()
                self._warn("BROKER_STOP_REJECTED", f"PROTECTIVE STOP REJECTED for trade {trade_id}: software stop ${manager.stop} is still active. Do not rely on broker-side protection.", self._now(), dedupe=0)
                self.journal.add_event(trade_id, self._now(), "BROKER_STOP_REJECTED", f"Broker rejected the protective stop: {exc}. Software stop remains at ${manager.stop}.")
                rejected = BrokerOrder(
                    id="", client_order_id=None, symbol=contract.symbol, side="sell", qty=filled_qty,
                    order_type="stop", status="rejected", position_intent="sell_to_close", stop_price=manager.stop,
                    submitted_at=self._now(),
                )
                self._record_order(pos, rejected, "BROKER_STOP", {"error": str(exc)})
                self._update_detail_stop_plan(pos)
                self._save_position_state()
                if cfg.safety.require_broker_stop:
                    self._exit_position(BROKER_STOP_UNAVAILABLE, self._now(), bid=pos.last_bid, mark=pos.last_mark, skip_cancel=True)
                self._publish_state(self._now())
                return
            pos.broker_stop_order_id = stop_order.id
            pos.broker_stop_active = True
            pos.broker_stop_price = D(stop_order.stop_price or manager.stop)
            pos.broker_stop_absent_reason = None
            pos.last_broker_stop_attempt = self._now()
            self._record_order(pos, stop_order, "BROKER_STOP", {"event": "placed"})
            self.journal.add_event(trade_id, self._now(), "BROKER_STOP_PLACED", f"Broker protective stop placed at ${pos.broker_stop_price} (order {stop_order.id}).")
        else:
            pos.broker_stop_active = False
            pos.broker_stop_order_id = None
            pos.broker_stop_price = None
            pos.broker_stop_absent_reason = "Disabled by config: broker_stop_on is false (software stop only)"
            self.journal.add_event(trade_id, self._now(), "ORDER_NOTE", "Broker-side protective stop is disabled in config; the software stop is the only stop.")
        self._update_detail_stop_plan(pos)
        self._save_position_state()
        self._publish_state(self._now())

    # ------------------------------------------------------------------
    # Option quotes, snapshots and exits
    # ------------------------------------------------------------------
    def on_quote(self, quote: BrokerQuote) -> None:
        pos = self.position
        if pos is None or quote.symbol != pos.contract.symbol or pos.exit_in_progress:
            return
        now = self._now()
        if pos.broker_stop_active:
            self._check_broker_stop(now)
            if self.position is None or self.position.exit_in_progress:
                self._publish_state(now)
                return
            pos = self.position
        if not quote.is_valid_mark:
            # Ignore invalid quotes (crossed or zero bid) and flag them once per streak.
            if not self.invalid_quote_warned:
                self.invalid_quote_warned = True
                self.journal.add_event(
                    pos.trade_id, now, "INVALID_QUOTE_IGNORED",
                    f"Ignored an invalid option quote (bid ${quote.bid}, ask ${quote.ask}). The software stop still uses the last valid mark.",
                )
                self._warn("INVALID_QUOTE", f"Ignored invalid option quote for {quote.symbol}: bid ${quote.bid}, ask ${quote.ask}.", now, dedupe=0)
            self._evaluate_position(now, mark_override=None, use_last_mark=False)
            self._publish_state(now)
            return
        self.invalid_quote_warned = False
        self.stale_warned = False
        pos.last_bid = quote.bid
        pos.last_ask = quote.ask
        pos.last_mark = quote.mid
        pos.last_quote_time = now
        pos.last_valid_quote_time = now
        self._evaluate_position(now, use_last_mark=True)
        self._publish_state(now)

    def _unrealized(self, mark: Optional[Decimal]) -> Decimal:
        pos = self.position
        if pos is None or mark is None:
            return Decimal("0")
        return (D(mark) - pos.entry_price) * Decimal(pos.qty) * Decimal("100")

    def _is_stock_data_stale(self, now: datetime) -> bool:
        day = self.schedule.day_containing(now)
        if day is None:
            return False
        if self.last_bar_closed_at is None:
            return now >= day.open + timedelta(seconds=90)
        return (now - self.last_bar_closed_at).total_seconds() > self.config.data.stale_quote_exit_seconds

    def _forced_exit_reason(self, now: datetime) -> Optional[str]:
        pos = self.position
        if pos is None:
            return None
        if self.kill_switch:
            return KILL_SWITCH
        assert self.risk is not None
        if self.risk.last_equity > 0:
            delta = (self.account.equity - self.account.last_equity) if self.account is not None else None
            was_tripped = self.risk.daily_loss_tripped
            tripped, _, _ = self.risk.check_daily_loss(self._unrealized(pos.last_mark), delta)
            if tripped:
                if not was_tripped:
                    self.journal.save_risk_state(self.risk)
                    self.journal.add_event(pos.trade_id, now, "RISK_STOPPED_FOR_DAY", "The daily loss limit was reached. Closing everything and blocking new entries until the next session.")
                    self._warn("DAILY_LOSS_LIMIT", "STOPPED FOR THE DAY: the daily loss limit was reached.", now, dedupe=0)
                return DAILY_LOSS_LIMIT
        local_day = to_ny(now).date()
        if pos.contract.expiration_date <= local_day:
            return END_OF_DAY
        day = self.schedule.day_containing(now)
        if day is None:
            return END_OF_DAY
        if now >= self.schedule.flatten_time(day, self.config):
            return END_OF_DAY
        return None

    def _update_extrema(self, price: Decimal) -> None:
        pos = self.position
        if pos is None:
            return
        price = D(price)
        pnl = (price - pos.entry_price) * Decimal(pos.qty) * Decimal("100")
        pct = (price - pos.entry_price) / pos.entry_price if pos.entry_price > 0 else Decimal("0")
        if pnl > pos.mfe_dollars:
            pos.mfe_dollars = pnl
        if pnl < pos.mae_dollars:
            pos.mae_dollars = pnl
        if pct > pos.mfe_pct:
            pos.mfe_pct = pct
        if pct < pos.mae_pct:
            pos.mae_pct = pct
        if pos.lowest_mark is None or price < pos.lowest_mark:
            pos.lowest_mark = price

    def _add_snapshot(
        self,
        pos: PositionState,
        ts: datetime,
        kind: str,
        *,
        mark_override: Optional[Decimal] = None,
        bid_override: Optional[Decimal] = None,
        ask_override: Optional[Decimal] = None,
    ) -> None:
        mark = D(mark_override) if mark_override is not None else pos.last_mark
        if mark is None:
            mark = pos.entry_price
        bid = D(bid_override) if bid_override is not None else (pos.last_bid if pos.last_bid is not None else pos.entry_bid)
        ask = D(ask_override) if ask_override is not None else (pos.last_ask if pos.last_ask is not None else pos.entry_ask)
        pnl = (mark - pos.entry_price) * Decimal(pos.qty) * Decimal("100")
        pct = (mark - pos.entry_price) / pos.entry_price if pos.entry_price > 0 else Decimal("0")
        ind = pos.indicators or {}
        snapshot = {
            "qqq_price": str(pos.qqq_price),
            "option_bid": str(bid),
            "option_ask": str(ask),
            "mark": str(mark),
            "pnl_dollars": str(pnl),
            "pnl_pct": str(pct),
            "peak": str(pos.manager.peak),
            "stop": str(pos.manager.stop),
            "stop_rule": pos.manager.rule,
            "distance_to_stop": str(mark - pos.manager.stop),
            "ema9": ind.get("ema9"),
            "ema21": ind.get("ema21"),
            "ema50": ind.get("ema50"),
            "vwap": ind.get("vwap"),
            "extra": {"kind": kind, "qty": pos.qty},
        }
        self.journal.add_snapshot(pos.trade_id, ts, snapshot, kind=kind)
        pos.last_snapshot_time = ts

    def _evaluate_position(self, now: datetime, *, mark_override: Optional[Decimal] = None, use_last_mark: bool = True, opposite: Optional[bool] = None) -> None:
        pos = self.position
        if pos is None or pos.exit_in_progress:
            return
        cfg = self.config
        mark: Optional[Decimal]
        if mark_override is not None:
            mark = D(mark_override)
        elif use_last_mark:
            mark = pos.last_mark
        else:
            mark = None
        opposite_here = pos.opposite_pending if opposite is None else bool(opposite)

        # Warn once when the option quote stream goes quiet, before the exit threshold.
        last_valid = pos.last_valid_quote_time or pos.entry_time
        if (now - last_valid).total_seconds() >= cfg.data.stale_quote_warning_seconds and not self.stale_warned:
            self.stale_warned = True
            self.journal.add_event(
                pos.trade_id, now, "DATA_STALE_WARNING",
                f"No valid option quote for {format_duration((now - last_valid).total_seconds())}. A stale quote ends the trade after {cfg.data.stale_quote_exit_seconds:g} seconds.",
            )
            self._warn("OPTION_QUOTE_STALE", f"Option quote stream is stale for {pos.contract.symbol}; no valid quote for {(now - last_valid).total_seconds():.0f}s.", now, dedupe=0)

        if mark is not None:
            self._update_extrema(mark)
        forced = self._forced_exit_reason(now)

        old_lock = pos.manager.lock_armed
        old_trail = pos.manager.trail_armed
        old_stop = pos.manager.stop
        old_rule = pos.manager.rule
        reason, decision = decide_exit(
            pos.manager,
            mark,
            now=now,
            entry_time=pos.entry_time,
            last_valid_quote_time=pos.last_valid_quote_time,
            force_reason=forced,
            opposite_signal=opposite_here,
            config=cfg,
        )

        stop_raised = False
        if mark is not None and decision is not None:
            if not old_lock and pos.manager.lock_armed:
                self.journal.add_event(
                    pos.trade_id, now, "LOCK_ARMED",
                    f"Profit lock armed: peak ${pos.manager.peak} reached the trigger ${pos.manager.lock_trigger_price}. Stop floor ${pos.manager.lock_floor_price}.",
                )
            if not old_trail and pos.manager.trail_armed:
                self.journal.add_event(
                    pos.trade_id, now, "TRAIL_ARMED",
                    f"Trailing stop armed: peak ${pos.manager.peak} reached the activation ${pos.manager.trail_activation_price}.",
                )
            if decision.stop_raised:
                stop_raised = True
                self.journal.add_event(
                    pos.trade_id, now, "STOP_RAISED",
                    f"Software stop raised from ${old_stop} to ${decision.stop}; rule is now {decision.rule} (mark ${mark}, peak ${decision.peak}).",
                )

        if reason is not None:
            self._save_position_state()
            self._exit_position(reason, now, bid=pos.last_bid, mark=mark if mark is not None else pos.last_mark)
            return

        snapshot_due = (now - pos.last_snapshot_time).total_seconds() >= SNAPSHOT_SECONDS if pos.last_snapshot_time else True
        if mark is not None and (snapshot_due or stop_raised or old_lock != pos.manager.lock_armed or old_trail != pos.manager.trail_armed):
            if snapshot_due:
                self._add_snapshot(pos, now, "PERIODIC")
            self._save_position_state()

        if cfg.safety.broker_stop_on and (
            not pos.broker_stop_active
            or pos.broker_stop_price is None
            or pos.manager.stop > pos.broker_stop_price
        ):
            self._raise_broker_stop_if_due(now)

    def _fresh_bid(self, fallback: Optional[Decimal]) -> Optional[Decimal]:
        pos = self.position
        if pos is None:
            return fallback
        try:
            quote = self._broker(self.broker.get_latest_quote, pos.contract.symbol)
        except BrokerError:
            return fallback
        if quote is not None and quote.bid > 0 and not quote.crossed and quote.ask > 0:
            return quote.bid
        return fallback

    def _poll_order_until(self, order_id: str, timeout_seconds: float, done: Callable[[BrokerOrder], bool]) -> BrokerOrder:
        deadline = self._now() + timedelta(seconds=timeout_seconds)
        poll = min(self.config.orders.poll_interval_seconds, max(0.01, timeout_seconds / 4))
        while True:
            order = self._broker(self.broker.get_order, order_id)
            if done(order) or order.is_terminal:
                return order
            current = self._now()
            if current >= deadline:
                return order
            self._sleep(min(poll, max(0.0, (deadline - current).total_seconds())))

    def _exit_position(self, reason: str, now: datetime, *, bid: Optional[Decimal] = None, mark: Optional[Decimal] = None, skip_cancel: bool = False) -> bool:
        pos = self.position
        if pos is None:
            return False
        if pos.exit_in_progress:
            if pos.pending_exit_order_id:
                return self._poll_pending_exit(now)
            return False
        pos.exit_in_progress = True
        pos.pending_exit_reason = reason
        self.journal.add_event(pos.trade_id, now, "EXIT_STARTED", f"Exit started for {reason}.")
        self._save_position_state()
        bid = pos.last_bid if bid is None else bid
        mark = pos.last_mark if mark is None else mark
        cfg = self.config.orders
        settled = False
        try:
            if not skip_cancel and pos.broker_stop_active and pos.broker_stop_order_id:
                stop_id = pos.broker_stop_order_id
                try:
                    self._broker(self.broker.cancel_order, stop_id)
                except BrokerError:
                    # The stop may have filled just before the cancel arrived.
                    check = self._broker(self.broker.get_order, stop_id)
                    if check.status == "filled" and check.filled_qty > 0:
                        self._record_order(pos, check, "BROKER_STOP", {"event": "filled_before_cancel"})
                        self.journal.add_event(pos.trade_id, now, "BROKER_STOP_CANCEL_FILLED", f"The broker stop filled at ${check.filled_avg_price} while cancel was requested. No other sell order will be sent.")
                        self._finalize_exit(BROKER_STOP, fill_price=D(check.filled_avg_price), fill_time=check.filled_at or now, order_ids=[check.id], now=now)
                        return True
                    if not check.is_terminal:
                        raise
                    stop_order = check
                else:
                    stop_order = self._poll_order_until(stop_id, cfg.cancel_confirm_timeout_seconds, lambda o: o.is_terminal or o.status == "filled")
                if stop_order.status == "filled" and stop_order.filled_qty > 0:
                    self._record_order(pos, stop_order, "BROKER_STOP", {"event": "filled_during_cancel"})
                    self.journal.add_event(pos.trade_id, now, "BROKER_STOP_CANCEL_FILLED", f"The broker stop filled at ${stop_order.filled_avg_price} while cancel was requested. No other sell order will be sent.")
                    self._finalize_exit(BROKER_STOP, fill_price=D(stop_order.filled_avg_price), fill_time=stop_order.filled_at or now, order_ids=[stop_order.id], now=now)
                    return True
                if not stop_order.is_terminal:
                    raise BrokerError(f"protective stop cancel was not confirmed (status {stop_order.status})")
                self._record_order(pos, stop_order, "BROKER_STOP", {"event": "canceled_for_exit"})
                pos.broker_stop_active = False
                pos.broker_stop_absent_reason = f"Canceled before software exit ({reason})"
                self.journal.add_event(pos.trade_id, now, "ORDER_NOTE", f"Broker stop {stop_id} was confirmed canceled before sending the exit order.")

            if bid is not None and D(bid) > 0:
                settled = self._exit_with_limit_then_market(pos, reason, now, D(bid))
            else:
                settled = self._exit_with_market(pos, reason, now, note="No valid bid was available, so a market order was sent.")
            return settled
        except BrokerError as exc:
            self._warn("EXIT_FLOW_ERROR", f"Exit for {reason} is not complete: {exc}", now, dedupe=0)
            if not pos.pending_exit_order_id:
                pos.exit_in_progress = False
                pos.pending_exit_reason = None
            self._save_position_state()
            return False

    def _exit_with_limit_then_market(self, pos: PositionState, reason: str, now: datetime, bid: Decimal) -> bool:
        cfg = self.config.orders
        limit_price = max(TICK, round_price(bid - TICK))
        client_id = self._client_id("X")
        order = self._broker(
            self.broker.submit_limit_order, pos.contract.symbol, pos.qty, limit_price, "sell", "sell_to_close", client_id
        )
        pos.exit_order_ids.append(order.id)
        self._record_order(pos, order, "EXIT_LIMIT", {"event": "submitted", "reason": reason})
        self.journal.add_event(pos.trade_id, now, "EXIT_LIMIT_PLACED", f"Sell-to-close limit for {pos.qty} at ${limit_price} (bid ${bid} minus one tick).")
        self._save_position_state()

        max_reprices = int(cfg.exit_reprices_before_market)
        for cycle in range(max_reprices + 1):
            order = self._poll_order_until(order.id, cfg.exit_reprice_seconds, lambda o: o.status == "filled")
            if order.status == "filled" and order.filled_qty > 0:
                self._record_order(pos, order, "EXIT_LIMIT", {"event": "filled", "reason": reason})
                self._finalize_exit(reason, fill_price=D(order.filled_avg_price), fill_time=order.filled_at or self._now(), order_ids=[order.id], now=self._now(), note="Exit limit filled.")
                return True
            if order.is_terminal:
                break
            if cycle >= max_reprices:
                break
            new_bid = self._fresh_bid(bid)
            if new_bid is None or new_bid <= 0:
                new_bid = bid
            new_limit = max(TICK, round_price(D(new_bid) - TICK))
            try:
                new_order = self._broker(
                    self.broker.replace_order, order.id, limit_price=new_limit, client_order_id=self._client_id("X")
                )
            except BrokerError as exc:
                self._warn("EXIT_REPRICE_FAILED", f"Could not re-price the exit limit: {exc}", self._now(), dedupe=0)
                self.journal.record_order(pos.trade_id, self._now(), {
                    "role": "EXIT_LIMIT_REPRICE", "order_id": order.id, "client_order_id": None,
                    "symbol": pos.contract.symbol, "side": "sell", "qty": pos.qty, "order_type": "limit",
                    "status": "rejected", "limit_price": new_limit, "detail": {"error": str(exc)},
                })
                break
            order = new_order
            pos.exit_order_ids.append(order.id)
            self._record_order(pos, order, "EXIT_LIMIT_REPRICE", {"event": "repriced", "from_order": order.replaces})
            self.journal.add_event(
                pos.trade_id, self._now(), "EXIT_LIMIT_REPRICED",
                f"Exit limit re-priced to ${new_limit} (bid ${new_bid} minus one tick), re-price {cycle + 1} of {max_reprices}.",
            )
            self._save_position_state()

        # Cancel the resting sell limit and wait until it is confirmed canceled or filled.
        if order.is_open:
            try:
                self._broker(self.broker.cancel_order, order.id)
            except BrokerError:
                latest = self._broker(self.broker.get_order, order.id)
                if latest.status == "filled" and latest.filled_qty > 0:
                    self._record_order(pos, latest, "EXIT_LIMIT", {"event": "filled_during_cancel"})
                    self._finalize_exit(reason, fill_price=D(latest.filled_avg_price), fill_time=latest.filled_at or self._now(), order_ids=[latest.id], now=self._now(), note="Exit limit filled while cancel was requested.")
                    return True
                if not latest.is_terminal:
                    raise
                order = latest
            else:
                order = self._poll_order_until(order.id, cfg.cancel_confirm_timeout_seconds, lambda o: o.is_terminal or o.status == "filled")
            if order.status == "filled" and order.filled_qty > 0:
                self._record_order(pos, order, "EXIT_LIMIT", {"event": "filled_during_cancel"})
                self._finalize_exit(reason, fill_price=D(order.filled_avg_price), fill_time=order.filled_at or self._now(), order_ids=[order.id], now=self._now(), note="Exit limit filled while cancel was requested.")
                return True
            if not order.is_terminal:
                raise BrokerError(f"exit limit cancel was not confirmed (status {order.status})")
            self._record_order(pos, order, "EXIT_LIMIT", {"event": "canceled_before_market"})
        elif order.status == "filled" and order.filled_qty > 0:
            self._record_order(pos, order, "EXIT_LIMIT", {"event": "filled"})
            self._finalize_exit(reason, fill_price=D(order.filled_avg_price), fill_time=order.filled_at or self._now(), order_ids=[order.id], now=self._now(), note="Exit limit filled.")
            return True

        return self._exit_with_market(
            pos, reason, self._now(), note=f"Exit limit did not fill after {max_reprices} re-price(s). A market order was sent."
        )

    def _exit_with_market(self, pos: PositionState, reason: str, now: datetime, note: str = "") -> bool:
        cfg = self.config.orders
        order = self._broker(
            self.broker.submit_market_order, pos.contract.symbol, pos.qty, "sell", "sell_to_close", self._client_id("M")
        )
        pos.exit_order_ids.append(order.id)
        self._record_order(pos, order, "EXIT_MARKET", {"event": "submitted", "reason": reason})
        self.journal.add_event(pos.trade_id, now, "EXIT_MARKET_SENT", f"Sell-to-close market order sent for {pos.qty} contract(s). {note}".strip())
        self._save_position_state()
        filled = self._poll_order_until(order.id, cfg.exit_fill_timeout_seconds, lambda o: o.status == "filled")
        self._record_order(pos, filled, "EXIT_MARKET", {"event": "after_poll", "reason": reason})
        if filled.status == "filled" and filled.filled_qty > 0:
            self._finalize_exit(reason, fill_price=D(filled.filled_avg_price), fill_time=filled.filled_at or self._now(), order_ids=[filled.id], now=self._now(), note=note or None)
            return True
        if filled.is_open:
            pos.pending_exit_order_id = filled.id
            self._warn("EXIT_ORDER_WORKING", f"Exit market order {filled.id} is still open; the bot will keep checking it and will not send a second sell.", self._now(), dedupe=0)
            self._save_position_state()
            return False
        raise BrokerError(f"exit market order ended {filled.status} without filling")

    def _poll_pending_exit(self, now: datetime) -> bool:
        pos = self.position
        if pos is None or not pos.pending_exit_order_id:
            return False
        order = self._broker(self.broker.get_order, pos.pending_exit_order_id)
        if order.status == "filled" and order.filled_qty > 0:
            pos.pending_exit_order_id = None
            self._finalize_exit(pos.pending_exit_reason or "TIME_STOP", fill_price=D(order.filled_avg_price), fill_time=order.filled_at or now, order_ids=[order.id], now=now, note="Exit market order filled after polling.")
            return True
        if order.is_terminal:
            pos.pending_exit_order_id = None
            pos.exit_in_progress = False
            pos.pending_exit_reason = None
            self._warn("EXIT_RETRY", f"Exit order {order.id} ended {order.status} without filling. The bot will try to exit again.", now, dedupe=0)
            self._save_position_state()
        return False

    def _finalize_exit(
        self,
        reason: str,
        *,
        fill_price: Decimal,
        fill_time: datetime,
        order_ids: list,
        now: datetime,
        note: Optional[str] = None,
    ) -> None:
        pos = self.position
        if pos is None:
            return
        fill_price = D(fill_price)
        fill_time = ensure_utc(fill_time)
        self._update_extrema(fill_price)
        pnl = (fill_price - pos.entry_price) * Decimal(pos.qty) * Decimal("100")
        pnl_pct = (fill_price - pos.entry_price) / pos.entry_price if pos.entry_price > 0 else Decimal("0")
        risk_dollars = (pos.entry_price - pos.initial_stop) * Decimal(pos.qty) * Decimal("100")
        r_multiple = pnl / risk_dollars if risk_dollars > 0 else Decimal("0")
        seconds = max(0.0, (fill_time - pos.entry_time).total_seconds())
        minutes = seconds / 60.0
        peak = pos.manager.peak
        stop_at_exit = pos.manager.stop if reason != BROKER_STOP else (pos.broker_stop_price or pos.manager.stop)
        stop_rule = reason if reason in {"STOP_INITIAL", "PROFIT_LOCK", "TRAILING"} else pos.manager.rule
        ind = pos.indicators or {}
        plain = explain_exit(
            reason, fill_price, pnl, pnl_pct, r_multiple,
            entry_price=pos.entry_price, peak=peak, stop=stop_at_exit, qty=pos.qty,
            hours_minutes=format_duration(seconds), note=note,
        )
        all_order_ids: list[str] = []
        for oid in list(pos.exit_order_ids) + list(order_ids):
            if oid and oid not in all_order_ids:
                all_order_ids.append(oid)

        # Final snapshot at the exit fill, using the last known bid/ask and mark.
        exit_mark = pos.last_mark if pos.last_mark is not None else fill_price
        self._add_snapshot(
            pos, fill_time, "EXIT_FILL",
            mark_override=exit_mark,
            bid_override=pos.last_bid if pos.last_bid is not None else pos.entry_bid,
            ask_override=pos.last_ask if pos.last_ask is not None else pos.entry_ask,
        )
        self.journal.add_event(pos.trade_id, fill_time, "EXIT_FILLED", f"Exit filled for {reason} at ${fill_price}: {plain}")

        exit_data = {
            "reason": reason,
            "order_ids": all_order_ids,
            "fill_price": str(fill_price),
            "fill_time": fill_time.isoformat(),
            "fill_time_both": dual_time(fill_time),
            "ema9": ind.get("ema9"),
            "ema21": ind.get("ema21"),
            "ema50": ind.get("ema50"),
            "vwap": ind.get("vwap"),
            "pnl_dollars": str(pnl),
            "pnl_pct": str(pnl_pct),
            "r_multiple": str(r_multiple),
            "mfe_dollars": str(pos.mfe_dollars),
            "mae_dollars": str(pos.mae_dollars),
            "mfe_pct": str(pos.mfe_pct),
            "mae_pct": str(pos.mae_pct),
            "best_price": str(peak),
            "worst_price": str(pos.lowest_mark if pos.lowest_mark is not None else pos.entry_price),
            "peak": str(peak),
            "stop_at_exit": str(stop_at_exit),
            "stop_rule": stop_rule,
            "time_in_trade_seconds": seconds,
            "time_in_trade_minutes": minutes,
            "plain_english": plain,
        }
        if note:
            exit_data["note"] = note

        trade_id = pos.trade_id
        self.journal.close_trade(trade_id, exit_data)

        stop_based = reason in STOP_BASED_REASONS
        was_stopped = self.risk.stopped_for_day if self.risk is not None else False
        assert self.risk is not None
        self.risk.on_exit(fill_time, pnl, stop_based)
        delta = (self.account.equity - self.account.last_equity) if self.account is not None else None
        self.risk.check_daily_loss(Decimal("0"), delta)
        self.journal.save_risk_state(self.risk)
        if self.risk.stopped_for_day:
            self.journal.add_event(
                trade_id, fill_time, "RISK_STOPPED_FOR_DAY",
                f"STOPPED FOR THE DAY: {self.risk.stopped_reason}. No new entries until the next session.",
            )
            if not was_stopped:
                self._warn("STOPPED_FOR_DAY", f"STOPPED FOR THE DAY: {self.risk.stopped_reason}.", fill_time, dedupe=0)

        symbol = pos.contract.symbol
        self.position = None
        self.invalid_quote_warned = False
        self.stale_warned = False
        if self.unsubscribe_option is not None:
            try:
                self.unsubscribe_option(symbol)
            except Exception:
                pass
        self.journal.log_jsonl("exit", {"trade_id": trade_id, "reason": reason, "fill_price": str(fill_price), "pnl_dollars": str(pnl), "order_ids": all_order_ids})
        self._publish_state(self._now())

    # ------------------------------------------------------------------
    # Broker-side stop maintenance
    # ------------------------------------------------------------------
    def _raise_broker_stop_if_due(self, now: datetime, force: bool = False) -> None:
        pos = self.position
        if pos is None or pos.exit_in_progress or not self.config.safety.broker_stop_on:
            return
        desired = pos.manager.stop
        if pos.broker_stop_active and pos.broker_stop_price is not None and desired <= pos.broker_stop_price:
            return
        min_gap = self.config.orders.broker_stop_replace_min_seconds
        if not force and pos.last_broker_stop_attempt is not None and (now - pos.last_broker_stop_attempt).total_seconds() < min_gap:
            return
        pos.last_broker_stop_attempt = now
        if pos.broker_stop_active and pos.broker_stop_order_id:
            old_id = pos.broker_stop_order_id
            old_price = pos.broker_stop_price
            try:
                new_order = self._broker(
                    self.broker.replace_order, old_id, stop_price=desired, client_order_id=self._client_id("S")
                )
            except BrokerError as exc:
                self.journal.record_order(pos.trade_id, now, {
                    "role": "BROKER_STOP_REPLACE", "order_id": old_id, "client_order_id": None,
                    "symbol": pos.contract.symbol, "side": "sell", "qty": pos.qty, "order_type": "stop",
                    "status": "rejected", "stop_price": desired, "detail": {"error": str(exc)},
                })
                self.journal.add_event(pos.trade_id, now, "BROKER_STOP_PLACE_FAILED", f"Broker rejected raising the stop from ${old_price} to ${desired}: {exc}. Software stop remains ${desired}.")
                self._warn("BROKER_STOP_REPLACE_FAILED", f"Broker rejected raising the stop to ${desired} for trade {pos.trade_id}. Software stop remains active.", now, dedupe=0)
                self._save_position_state()
                if self.config.safety.require_broker_stop:
                    self._exit_position(BROKER_STOP_UNAVAILABLE, now, bid=pos.last_bid, mark=pos.last_mark)
                return
            pos.broker_stop_order_id = new_order.id
            pos.broker_stop_price = D(new_order.stop_price or desired)
            pos.broker_stop_active = not new_order.is_terminal
            self._record_order(pos, new_order, "BROKER_STOP_REPLACE", {"event": "replaced", "from_order": old_id})
            self.journal.add_event(pos.trade_id, now, "BROKER_STOP_REPLACED", f"Broker protective stop raised from ${old_price} to ${pos.broker_stop_price} (old order {old_id}, new order {new_order.id}).")
            self._update_detail_stop_plan(pos)
            self._save_position_state()
            return

        # No active broker stop: try to place one (first attempt was rejected or the stop went missing).
        try:
            new_order = self._broker(
                self.broker.submit_stop_order, pos.contract.symbol, pos.qty, desired, "sell", "sell_to_close", self._client_id("S")
            )
        except BrokerError as exc:
            self.journal.record_order(pos.trade_id, now, {
                "role": "BROKER_STOP", "order_id": None, "client_order_id": None, "symbol": pos.contract.symbol,
                "side": "sell", "qty": pos.qty, "order_type": "stop", "status": "rejected", "stop_price": desired,
                "detail": {"error": str(exc)},
            })
            pos.broker_stop_absent_reason = f"Broker rejected protective stop: {exc}"
            self.journal.add_event(pos.trade_id, now, "BROKER_STOP_PLACE_FAILED", f"Broker still rejects the protective stop at ${desired}: {exc}. Software stop remains active.")
            self._warn("BROKER_STOP_REJECTED", f"PROTECTIVE STOP REJECTED for trade {pos.trade_id}: software stop ${desired} is still active.", now, dedupe=0)
            self._update_detail_stop_plan(pos)
            self._save_position_state()
            if self.config.safety.require_broker_stop:
                self._exit_position(BROKER_STOP_UNAVAILABLE, now, bid=pos.last_bid, mark=pos.last_mark)
            return
        pos.broker_stop_order_id = new_order.id
        pos.broker_stop_active = not new_order.is_terminal
        pos.broker_stop_price = D(new_order.stop_price or desired)
        pos.broker_stop_absent_reason = None
        self._record_order(pos, new_order, "BROKER_STOP", {"event": "placed_retry"})
        self.journal.add_event(pos.trade_id, now, "BROKER_STOP_PLACED", f"Broker protective stop placed at ${pos.broker_stop_price} (order {new_order.id}).")
        self._update_detail_stop_plan(pos)
        self._save_position_state()

    def _check_broker_stop(self, now: datetime, force: bool = False) -> bool:
        pos = self.position
        if pos is None or pos.exit_in_progress or not pos.broker_stop_active or not pos.broker_stop_order_id:
            return False
        gap = self.config.orders.broker_stop_check_seconds
        if not force and self.last_broker_stop_check is not None and (now - self.last_broker_stop_check).total_seconds() < gap:
            return False
        self.last_broker_stop_check = now
        try:
            order = self._broker(self.broker.get_order, pos.broker_stop_order_id)
        except BrokerError:
            return False
        if order.status == "filled" and order.filled_qty > 0:
            self._record_order(pos, order, "BROKER_STOP", {"event": "filled"})
            self.journal.add_event(
                pos.trade_id, now, "EXIT_STARTED",
                f"The broker-side protective stop {order.id} filled at ${order.filled_avg_price}. No other sell order will be sent.",
            )
            self._finalize_exit(
                BROKER_STOP,
                fill_price=D(order.filled_avg_price or pos.broker_stop_price or pos.manager.stop),
                fill_time=order.filled_at or now,
                order_ids=[order.id],
                now=now,
                note="The broker-side protective stop filled on its own. No software sell order was sent.",
            )
            return True
        if order.status in {"canceled", "expired", "rejected"}:
            old_id = pos.broker_stop_order_id
            pos.broker_stop_active = False
            pos.broker_stop_order_id = None
            pos.broker_stop_price = None
            pos.broker_stop_absent_reason = f"Broker stop {old_id} is no longer active ({order.status}); re-arming"
            self.journal.add_event(pos.trade_id, now, "BROKER_STOP_PLACE_FAILED", f"Broker stop {old_id} is {order.status}. Trying to re-arm at the software stop ${pos.manager.stop}.")
            self._warn("BROKER_STOP_MISSING", f"Broker stop {old_id} is {order.status}. Re-arming at ${pos.manager.stop}.", now, dedupe=0)
            self._raise_broker_stop_if_due(now, force=True)
        return False

    # ------------------------------------------------------------------
    # Reconciliation and crash safety
    # ------------------------------------------------------------------
    def _close_db_trade_reconciled(self, trade_row: dict, now: datetime, note: str, reason: str = "RECONCILED") -> None:
        trade_id = trade_row["id"]
        entry_price = D(trade_row.get("entry_price") or "0")
        qty = int(trade_row.get("qty") or 0)
        snapshots = self.journal.get_snapshots(trade_id)
        last = snapshots[-1] if snapshots else {}
        mark = D(last.get("mark")) if last.get("mark") else entry_price
        fill_time = now
        pnl = (mark - entry_price) * Decimal(qty) * Decimal("100")
        pnl_pct = (mark - entry_price) / entry_price if entry_price > 0 else Decimal("0")
        detail = json.loads(trade_row.get("detail_json") or "{}")
        state = trade_row.get("state")
        if state is None and trade_row.get("state_json"):
            try:
                state = json.loads(trade_row["state_json"])
            except (TypeError, json.JSONDecodeError):
                state = None
        state = state or {}
        plan = detail.get("order", {}).get("stop_plan", {})
        initial_stop = D(plan.get("initial_stop") or state.get("initial_stop") or (entry_price * Decimal("0.75")))
        risk_dollars = (entry_price - initial_stop) * Decimal(qty) * Decimal("100")
        r_multiple = pnl / risk_dollars if risk_dollars > 0 else Decimal("0")
        ind = state.get("indicators") or {}
        if not ind:
            why_ind = detail.get("why", {}).get("indicators", {})
            ind = why_ind
        stop_rule = state.get("manager", {}).get("rule") or last.get("stop_rule") or "STOP_INITIAL"
        stop_at_exit = last.get("stop") or str(initial_stop)
        seconds = max(0.0, (fill_time - ensure_utc(datetime.fromisoformat(trade_row["entry_time"]))).total_seconds())
        plain = explain_exit(
            reason, mark, pnl, pnl_pct, r_multiple,
            peak=D(last.get("peak")) if last.get("peak") else mark,
            stop=D(stop_at_exit), qty=qty, hours_minutes=format_duration(seconds), note=note,
        )
        exit_data = {
            "reason": reason,
            "order_ids": [],
            "fill_price": str(mark),
            "fill_time": fill_time.isoformat(),
            "fill_time_both": dual_time(fill_time),
            "ema9": ind.get("ema9"),
            "ema21": ind.get("ema21"),
            "ema50": ind.get("ema50"),
            "vwap": ind.get("vwap"),
            "pnl_dollars": str(pnl),
            "pnl_pct": str(pnl_pct),
            "r_multiple": str(r_multiple),
            "mfe_dollars": state.get("mfe_dollars", "0"),
            "mae_dollars": state.get("mae_dollars", "0"),
            "mfe_pct": state.get("mfe_pct", "0"),
            "mae_pct": state.get("mae_pct", "0"),
            "best_price": state.get("manager", {}).get("peak") or last.get("peak") or str(mark),
            "worst_price": state.get("lowest_mark") or str(mark),
            "peak": state.get("manager", {}).get("peak") or last.get("peak") or str(mark),
            "stop_at_exit": str(stop_at_exit),
            "stop_rule": stop_rule,
            "time_in_trade_seconds": seconds,
            "time_in_trade_minutes": seconds / 60.0,
            "plain_english": plain,
            "note": note,
        }
        if not snapshots:
            # There is no snapshot to attach; use the trade's own entry bar and quote so the journal stays complete.
            entry_state = state
            order = detail.get("order", {})
            why = detail.get("why", {})
            snap = {
                "qqq_price": str(entry_state.get("qqq_price") or why.get("bar", {}).get("close") or "0"),
                "option_bid": str(entry_state.get("entry_bid") or order.get("bid") or mark),
                "option_ask": str(entry_state.get("entry_ask") or order.get("ask") or mark),
                "mark": str(mark),
                "pnl_dollars": str(pnl),
                "pnl_pct": str(pnl_pct),
                "peak": str(mark),
                "stop": str(stop_at_exit),
                "stop_rule": stop_rule,
                "distance_to_stop": str(mark - D(stop_at_exit)),
                "ema9": ind.get("ema9"), "ema21": ind.get("ema21"), "ema50": ind.get("ema50"), "vwap": ind.get("vwap"),
                "extra": {"kind": "RECONCILED"},
            }
            self.journal.add_snapshot(trade_id, fill_time, snap, kind="RECONCILED")
        self.journal.add_event(trade_id, fill_time, "RECONCILED", note)
        self.journal.close_trade(trade_id, exit_data)
        if self.risk is not None:
            self.risk.on_exit(fill_time, pnl, False)
            self.risk.check_daily_loss(Decimal("0"), (self.account.equity - self.account.last_equity) if self.account is not None else None)
            self.journal.save_risk_state(self.risk)

    def restore_position(self, trade_row: dict, broker_position: BrokerPosition) -> bool:
        state = trade_row.get("state")
        if not state:
            return False
        try:
            pos = PositionState.from_state(trade_row["id"], state, self.config)
        except Exception:
            return False
        if pos.contract.symbol != broker_position.symbol or Decimal(pos.qty) != broker_position.qty:
            return False
        # A restart cannot trust a stale quote clock. Require a fresh quote before the stale exit can fire.
        pos.last_valid_quote_time = self._now()
        pos.last_quote_time = self._now()
        pos.exit_in_progress = False
        pos.pending_exit_order_id = None
        self.position = pos
        self.journal.add_event(pos.trade_id, self._now(), "RECONCILED", f"Restarted with an open {pos.contract.symbol} position of {pos.qty} contract(s); managing it again with the saved stop ${pos.manager.stop}.")
        if self.subscribe_option is not None:
            try:
                self.subscribe_option(pos.contract.symbol)
            except Exception as exc:
                self._warn("OPTION_SUBSCRIBE_FAILED", f"Could not re-subscribe for {pos.contract.symbol}: {exc}", self._now())
        self._save_position_state()
        return True

    def reconcile_startup(self) -> None:
        now = self._now()
        account = self._refresh_account(now)
        positions = self._broker(self.broker.get_positions)
        open_orders = self._broker(self.broker.get_open_orders)
        db_trade = self.journal.get_open_trade()
        matched_symbol: Optional[str] = None
        pos_by_symbol = positive_positions(positions)

        if db_trade is not None:
            symbol = db_trade["contract_symbol"]
            broker_pos = pos_by_symbol.get(symbol)
            if broker_pos is not None and self.restore_position(db_trade, broker_pos):
                matched_symbol = symbol
            else:
                if broker_pos is not None:
                    # Quantity mismatch or unreadable state: flatten the broker side first.
                    try:
                        close_order = self._broker(self.broker.close_position, broker_pos.symbol)
                        self.record_external_order(close_order, "ORPHAN_CLOSE", {"note": "Position quantity or saved state did not match the database; flattened."})
                        pos_by_symbol.pop(symbol, None)
                    except BrokerError as exc:
                        self._warn("ORPHAN_CLOSE_FAILED", f"Could not flatten orphan {symbol}: {exc}", now, dedupe=0)
                        return
                note = "The database had an open trade but the broker had no matching position. Closed as RECONCILED at the last known mark."
                self._close_db_trade_reconciled(db_trade, now, note)
                db_trade = None

        # Any broker position that is still unmatched is an orphan.
        for symbol, broker_pos in list(pos_by_symbol.items()):
            if symbol == matched_symbol:
                continue
            if self.position is not None and self.position.contract.symbol == symbol:
                continue
            try:
                close_order = self._broker(self.broker.close_position, symbol)
                self.record_external_order(close_order, "ORPHAN_CLOSE", {"note": "Broker position had no database trade; flattened."})
                self._warn("ORPHAN_FLATTENED", f"Flattened orphan broker position {symbol} ({broker_pos.qty} contract(s)) with no database trade.", now, dedupe=0)
            except BrokerError as exc:
                self._warn("ORPHAN_CLOSE_FAILED", f"Could not flatten orphan {symbol}: {exc}", now, dedupe=0)

        active_stop_id = self.position.broker_stop_order_id if self.position is not None and self.position.broker_stop_active else None
        for order in orders_to_cancel(open_orders, active_stop_id=active_stop_id, position=self.position, now=now):
            try:
                self._broker(self.broker.cancel_order, order.id)
                refreshed = self._broker(self.broker.get_order, order.id)
                self.journal.record_order(self.position.trade_id if self.position is not None else None, now, {
                    **refreshed.to_dict(), "role": "STALE_ORDER", "detail": {"note": "Canceled leftover order during reconciliation."},
                })
                self.journal.log_jsonl("stale_order_canceled", {"order": refreshed.to_dict(), "now": now})
            except BrokerError as exc:
                self._warn("STALE_ORDER_CANCEL_FAILED", f"Could not cancel leftover order {order.id}: {exc}", now, dedupe=0)

        self.last_reconcile_time = now
        self.last_account_refresh = now
        self.last_broker_stop_check = now
        self.journal.save_risk_state(self.risk)
        self._publish_state(now)

    def reconcile(self, now: Optional[datetime] = None) -> None:
        now = ensure_utc(now) if now is not None else self._now()
        if self.halted:
            return
        try:
            account = self._refresh_account(now)
        except BrokerError:
            self.last_reconcile_time = now
            return
        try:
            positions = self._broker(self.broker.get_positions)
            open_orders = self._broker(self.broker.get_open_orders)
        except BrokerError:
            self.last_reconcile_time = now
            return
        pos_by_symbol = positive_positions(positions)

        if self.position is not None and not self.position.exit_in_progress:
            if self.position.broker_stop_active:
                self._check_broker_stop(now, force=True)
            if self.position is not None and not self.position.exit_in_progress:
                broker_pos = pos_by_symbol.get(self.position.contract.symbol)
                if broker_pos is None:
                    trade_row = self.journal.store.fetchone("SELECT * FROM trades WHERE id=?", (self.position.trade_id,))
                    if trade_row is not None:
                        trade_row = dict(trade_row)
                        trade_row["detail_json"] = self.journal.store.fetchone("SELECT detail_json FROM trades WHERE id=?", (trade_row["id"],))["detail_json"]
                        self._close_db_trade_reconciled(
                            trade_row, now,
                            "Reconciliation found no broker position for this open database trade. Closed as RECONCILED at the last known mark; check Alpaca activity for the actual fill.",
                        )
                        self.position = None
                        account = self._refresh_account(now)
                elif broker_pos.qty != Decimal(self.position.qty):
                    # Quantity changed outside the bot (for example an external partial close).
                    self._warn("POSITION_MISMATCH", f"Broker quantity {broker_pos.qty} differs from database quantity {self.position.qty} for {self.position.contract.symbol}.", now, dedupe=0)
                    try:
                        self._exit_position(KILL_SWITCH, now, bid=self.position.last_bid, mark=self.position.last_mark)
                    except Exception:
                        pass

        if self.position is None:
            for symbol, broker_pos in pos_by_symbol.items():
                try:
                    close_order = self._broker(self.broker.close_position, symbol)
                    self.record_external_order(close_order, "ORPHAN_CLOSE", {"note": "Broker position had no database trade; flattened."})
                    self._warn("ORPHAN_FLATTENED", f"Flattened orphan broker position {symbol} ({broker_pos.qty} contract(s)) with no database trade.", now, dedupe=0)
                except BrokerError as exc:
                    self._warn("ORPHAN_CLOSE_FAILED", f"Could not flatten orphan {symbol}: {exc}", now, dedupe=0)

        active_stop_id = self.position.broker_stop_order_id if self.position is not None and self.position.broker_stop_active else None
        for order in orders_to_cancel(open_orders, active_stop_id=active_stop_id, position=self.position, now=now):
            try:
                self._broker(self.broker.cancel_order, order.id)
                refreshed = self._broker(self.broker.get_order, order.id)
                self.journal.record_order(self.position.trade_id if self.position is not None else None, now, {
                    **refreshed.to_dict(), "role": "STALE_ORDER", "detail": {"note": "Canceled leftover order during reconciliation."},
                })
            except BrokerError as exc:
                self._warn("STALE_ORDER_CANCEL_FAILED", f"Could not cancel leftover order {order.id}: {exc}", now, dedupe=0)
        self.last_reconcile_time = now
        self.last_account_refresh = now
        self.journal.save_risk_state(self.risk)
        self._publish_state(now)

    def record_external_order(self, order: BrokerOrder, role: str, detail: Optional[dict] = None) -> None:
        payload = order.to_dict()
        payload["role"] = role
        payload["detail"] = detail or {}
        self.journal.record_order(None, self._now(), payload)
        self.journal.log_jsonl("external_order", payload)

    # ------------------------------------------------------------------
    # Controls and tick
    # ------------------------------------------------------------------
    def _process_controls(self, now: datetime) -> None:
        if self.stop_file is not None and self.stop_file.exists():
            if not self.kill_switch:
                self.kill_switch = True
                self.paused = True
                self.journal.record_command(now, "STOP_FILE", source="file", status="executed", detail={"path": str(self.stop_file)})
                self._warn("STOP_FILE", f"STOP file found at {self.stop_file}. Entries are paused and any open trade will be closed.", now, dedupe=0)
            if self.position is not None and not self.position.exit_in_progress:
                self.journal.add_event(self.position.trade_id, now, "COMMAND", "STOP file found: closing the open trade and pausing entries.")
                self._exit_position(KILL_SWITCH, now, bid=self.position.last_bid, mark=self.position.last_mark)
        if self.control_dir is None or not self.control_dir.exists():
            return
        processed_dir = self.control_dir / "processed"
        for path in sorted(self.control_dir.glob("*.json")):
            if path.name in self._processed_commands:
                continue
            self._processed_commands.add(path.name)
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                command = str(payload.get("command", "")).lower()
            except Exception as exc:
                self._warn("BAD_COMMAND_FILE", f"Ignored unreadable command file {path.name}: {exc}", now, dedupe=0)
                continue
            if command not in {"pause", "resume", "flatten"}:
                self.journal.record_command(now, command or "unknown", source="dashboard", status="rejected", detail={"error": "unknown command"})
            elif command == "pause":
                self.paused = True
                self.journal.record_command(now, "pause", source="dashboard", status="executed")
                if self.position is not None:
                    self.journal.add_event(self.position.trade_id, now, "COMMAND", "Pause requested. The open trade is still managed; no new entries.")
            elif command == "resume":
                if self.stop_file is not None and self.stop_file.exists():
                    self.journal.record_command(now, "resume", source="dashboard", status="rejected", detail={"error": "STOP file still exists"})
                    self._warn("RESUME_BLOCKED", "Resume was requested but the STOP file still exists. Remove the file first.", now, dedupe=0)
                else:
                    self.paused = False
                    self.kill_switch = False
                    self.journal.record_command(now, "resume", source="dashboard", status="executed")
            else:  # flatten
                self.paused = True
                self.journal.record_command(now, "flatten", source="dashboard", status="executed")
                if self.position is not None and not self.position.exit_in_progress:
                    self.journal.add_event(self.position.trade_id, now, "COMMAND", "Flatten requested. Closing the open trade and pausing entries.")
                    self._exit_position(KILL_SWITCH, now, bid=self.position.last_bid, mark=self.position.last_mark)
            try:
                processed_dir.mkdir(parents=True, exist_ok=True)
                target = processed_dir / path.name
                if target.exists():
                    target = processed_dir / f"{path.stem}-{uuid.uuid4().hex[:6]}{path.suffix}"
                shutil.move(str(path), str(target))
            except OSError:
                pass

    def tick(self, now: Optional[datetime] = None) -> None:
        now = ensure_utc(now) if now is not None else self._now()
        if not self._initialized:
            self.initialize(to_ny(now).date())
        assert self.risk is not None
        self._process_controls(now)
        if self.halted:
            self._publish_state(now)
            return
        reconcile_gap = self.config.safety.reconcile_seconds
        if self.last_account_refresh is None or (now - self.last_account_refresh).total_seconds() >= reconcile_gap:
            try:
                self._refresh_account(now)
            except BrokerError:
                pass
        if self.position is not None:
            if self.position.exit_in_progress:
                if self.position.pending_exit_order_id:
                    try:
                        self._poll_pending_exit(now)
                    except BrokerError:
                        pass
            else:
                if self.position.broker_stop_active:
                    self._check_broker_stop(now)
                if self.position is not None and not self.position.exit_in_progress:
                    self._evaluate_position(now, mark_override=None, use_last_mark=False)
        if self.last_reconcile_time is not None and (now - self.last_reconcile_time).total_seconds() >= reconcile_gap:
            self.reconcile(now)
        self._publish_state(now)

    def _compute_status(self, now: datetime) -> str:
        if self.halted:
            return "HALTED"
        if self.position is not None:
            return "IN A TRADE"
        if self.risk is not None and self.risk.stopped_for_day:
            return "STOPPED FOR THE DAY"
        if self.paused or self.kill_switch:
            return "PAUSED"
        if self._is_stock_data_stale(now):
            return "STALE DATA - ENTRIES PAUSED"
        if self.schedule.day_containing(now) is None:
            return "MARKET CLOSED"
        return "WAITING FOR A SIGNAL"

    def _publish_state(self, now: Optional[datetime] = None) -> None:
        if not self._initialized or self.risk is None:
            return
        now = ensure_utc(now) if now is not None else self._now()
        status = self._compute_status(now)
        day = self.schedule.day_containing(now)
        pos = self.position
        stock_stale = self._is_stock_data_stale(now)
        if stock_stale and not self.stale_warned:
            self.stale_warned = True
            self._warn("DATA_STALE", "No fresh QQQ bar is arriving. New entries are paused until data returns.", now, dedupe=0)
        block_reason = None
        if self.paused or self.kill_switch:
            block_reason = "REJECTED_PAUSED"
        elif self.halted:
            block_reason = "HALTED"
        elif self.risk.stopped_for_day:
            block_reason = self.risk.entry_block_reason(now)
        elif stock_stale:
            block_reason = "REJECTED_DATA_STALE"
        elif self.schedule.day_containing(now) is None:
            block_reason = "REJECTED_OUTSIDE_WINDOW"
        state = {
            "status": status,
            "paused": self.paused,
            "kill_switch": self.kill_switch,
            "halted": self.halted,
            "halt_reason": self.halt_reason,
            "warnings": self.warnings[-10:],
            "active_trade_id": pos.trade_id if pos is not None else None,
            "in_trade": pos is not None,
            "last_bar_ts": self.last_bar_ts.isoformat() if self.last_bar_ts else None,
            "last_bar_closed_at": self.last_bar_closed_at.isoformat() if self.last_bar_closed_at else None,
            "last_quote_ts": pos.last_quote_time.isoformat() if pos is not None and pos.last_quote_time else None,
            "last_valid_quote_ts": pos.last_valid_quote_time.isoformat() if pos is not None and pos.last_valid_quote_time else None,
            "heartbeat": now.isoformat(),
            "market_open": day is not None,
            "session_date": self.session_date.isoformat() if self.session_date else None,
            "next_close": day.close.isoformat() if day is not None else None,
            "qqq_price": str(self.current_qqq_price) if self.current_qqq_price is not None else None,
            "entries_block_reason": block_reason,
            "data_source": "QQQ bars: IEX (part of market volume); option quotes: indicative (approximate, delayed)",
            "mode": "paper",
            "consecutive_api_failures": self.consecutive_api_failures,
            "stock_data_stale": stock_stale,
        }
        self.journal.set_bot_state(state)
        self._last_publish = now
        self._last_status = status
