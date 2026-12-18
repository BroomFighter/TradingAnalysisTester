"""Trade journal: signals, trades, events, snapshots, orders, cards and logs.

Every closed trade is checked for completeness before the database row is closed.
That makes an incomplete closed trade impossible, not just unlikely.
"""

from __future__ import annotations

import json
import os
import threading
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional

from .clock import dual_time, ensure_utc, to_ny, utc_now
from .errors import JournalCompletenessError
from .explain import format_duration
from .models import D, Signal, decimal_to_str
from .store import Store

EVENT_TYPES = frozenset(
    {
        "TRADE_OPENED",
        "STOP_INITIAL_SET",
        "BROKER_STOP_PLACED",
        "BROKER_STOP_REJECTED",
        "BROKER_STOP_REPLACED",
        "BROKER_STOP_PLACE_FAILED",
        "LOCK_ARMED",
        "TRAIL_ARMED",
        "STOP_RAISED",
        "DATA_STALE_WARNING",
        "INVALID_QUOTE_IGNORED",
        "OPPOSITE_SIGNAL_SEEN",
        "EXIT_STARTED",
        "EXIT_LIMIT_PLACED",
        "EXIT_LIMIT_REPRICED",
        "EXIT_MARKET_SENT",
        "BROKER_STOP_CANCEL_FILLED",
        "BROKER_STOP_MISSING_REARMED",
        "ORDER_NOTE",
        "SIGNAL_BAR_CLOSE",
        "EXIT_FILLED",
        "RECONCILED",
        "RISK_STOPPED_FOR_DAY",
        "COMMAND",
        "SYSTEM_WARNING",
    }
)

REQUIRED_WHY = (
    "bar",
    "indicators",
    "distances_dollars",
    "distances_pct",
    "previous",
    "direction",
    "guards",
    "data_source",
    "warnings",
    "plain_english",
)
REQUIRED_ORDER = (
    "contract",
    "quantity",
    "bid",
    "ask",
    "mid",
    "limit_price",
    "fill_price",
    "fill_time",
    "slippage_vs_ask",
    "spread",
    "order_ids",
    "stop_plan",
)
REQUIRED_STOP_PLAN = (
    "initial_stop",
    "lock_trigger_price",
    "lock_floor_price",
    "trail_activation_price",
    "trail_distance_pct",
    "broker_stop_id",
    "broker_stop_active",
    "broker_stop_absent_reason",
)
REQUIRED_SNAPSHOT = (
    "ts",
    "qqq_price",
    "option_bid",
    "option_ask",
    "mark",
    "pnl_dollars",
    "pnl_pct",
    "peak",
    "stop",
    "stop_rule",
    "distance_to_stop",
    "ema9",
    "ema21",
    "ema50",
    "vwap",
)
REQUIRED_EXIT = (
    "reason",
    "order_ids",
    "fill_price",
    "fill_time",
    "ema9",
    "ema21",
    "ema50",
    "vwap",
    "pnl_dollars",
    "pnl_pct",
    "r_multiple",
    "mfe_dollars",
    "mae_dollars",
    "mfe_pct",
    "mae_pct",
    "best_price",
    "worst_price",
    "peak",
    "time_in_trade_seconds",
    "time_in_trade_minutes",
    "plain_english",
    "stop_rule",
    "stop_at_exit",
)
REQUIRED_TRADE_COLUMNS = (
    "contract_symbol",
    "direction",
    "qty",
    "entry_time",
    "entry_price",
    "exit_time",
    "exit_price",
    "exit_reason",
    "pnl",
    "pnl_pct",
    "r_multiple",
    "status",
)


def _present(value: Any) -> bool:
    return value is not None and value != ""


def _missing(mapping: Any, keys: tuple[str, ...], prefix: str, missing: list[str]) -> None:
    if not isinstance(mapping, dict):
        missing.append(prefix)
        return
    for key in keys:
        if not _present(mapping.get(key)):
            missing.append(f"{prefix}.{key}")


def check_trade_completeness(trade: dict, detail: dict, events: list[dict], snapshots: list[dict]) -> list[str]:
    """Return a list of missing journal sections for a closed trade."""
    missing: list[str] = []
    for key in REQUIRED_TRADE_COLUMNS:
        if not _present(trade.get(key)):
            missing.append(f"trade.{key}")

    if not isinstance(detail, dict):
        return missing + ["detail"]

    holding_block = detail.get("holding")
    if (
        not isinstance(holding_block, dict)
        or not isinstance(holding_block.get("events"), list)
        or not isinstance(holding_block.get("snapshots"), list)
    ):
        missing.append("holding")

    why = detail.get("why")
    if not isinstance(why, dict):
        missing.append("why")
    else:
        for key in REQUIRED_WHY:
            if key not in why or why.get(key) is None:
                missing.append(f"why.{key}")
        if isinstance(why.get("bar"), dict):
            _missing(why["bar"], ("timestamp", "open", "high", "low", "close", "volume"), "why.bar", missing)
        else:
            missing.append("why.bar")
        if isinstance(why.get("indicators"), dict):
            _missing(why["indicators"], ("ema9", "ema21", "ema50", "vwap"), "why.indicators", missing)
        else:
            missing.append("why.indicators")
        _missing(why.get("distances_dollars"), ("ema9", "ema21", "ema50", "vwap"), "why.distances_dollars", missing)
        _missing(why.get("distances_pct"), ("ema9", "ema21", "ema50", "vwap"), "why.distances_pct", missing)
        if isinstance(why.get("previous"), dict):
            _missing(why["previous"], ("close", "above_all", "below_all", "indicators"), "why.previous", missing)
        else:
            missing.append("why.previous")
        if not isinstance(why.get("guards"), list) or not why.get("guards"):
            missing.append("why.guards")
        if not isinstance(why.get("warnings"), list):
            missing.append("why.warnings")
        if not _present(why.get("plain_english")):
            missing.append("why.plain_english")

    order = detail.get("order")
    if not isinstance(order, dict):
        missing.append("order")
    else:
        _missing(order, REQUIRED_ORDER, "order", missing)
        if isinstance(order.get("contract"), dict):
            _missing(order["contract"], ("symbol", "expiration_date", "strike_price", "contract_type"), "order.contract", missing)
        else:
            missing.append("order.contract")
        if isinstance(order.get("order_ids"), list) and not order.get("order_ids"):
            missing.append("order.order_ids")
        stop_plan = order.get("stop_plan")
        if isinstance(stop_plan, dict):
            for key in REQUIRED_STOP_PLAN:
                if key not in stop_plan:
                    missing.append(f"order.stop_plan.{key}")
            for key in (
                "initial_stop",
                "lock_trigger_price",
                "lock_floor_price",
                "trail_activation_price",
                "trail_distance_pct",
            ):
                if not _present(stop_plan.get(key)):
                    missing.append(f"order.stop_plan.{key}")
            if not _present(stop_plan.get("broker_stop_id")) and not _present(
                stop_plan.get("broker_stop_absent_reason")
            ):
                missing.append("order.stop_plan.broker_stop_id_or_absent_reason")
        else:
            missing.append("order.stop_plan")

    if not isinstance(events, list):
        missing.append("holding.events")
    else:
        for index, event in enumerate(events):
            if not isinstance(event, dict) or not _present(event.get("ts")) or not _present(event.get("event_type")):
                missing.append(f"holding.events[{index}]")

    if not isinstance(snapshots, list) or not snapshots:
        missing.append("holding.snapshots")
    else:
        for index, snapshot in enumerate(snapshots):
            if not isinstance(snapshot, dict):
                missing.append(f"holding.snapshots[{index}]")
                continue
            for key in REQUIRED_SNAPSHOT:
                if not _present(snapshot.get(key)):
                    missing.append(f"holding.snapshots[{index}].{key}")

    exit_data = detail.get("exit")
    if not isinstance(exit_data, dict):
        missing.append("exit")
    else:
        for key in REQUIRED_EXIT:
            if key == "stop_at_exit":
                if key not in exit_data:
                    missing.append(f"exit.{key}")
            elif not _present(exit_data.get(key)):
                missing.append(f"exit.{key}")
        order_ids = exit_data.get("order_ids")
        if not isinstance(order_ids, list) or (not order_ids and exit_data.get("reason") != "RECONCILED"):
            missing.append("exit.order_ids")
    return missing


def _parse_dt(value: Any) -> Optional[datetime]:
    if not value:
        return None
    try:
        return ensure_utc(datetime.fromisoformat(str(value)))
    except ValueError:
        return None


class Journal:
    """Write-side journal API used by the engine and tests."""

    def __init__(self, db_path: str | Path = "runtime/qqq_pilot.db", runtime_dir: str | Path = "runtime", store: Optional[Store] = None):
        self.store = store or Store(db_path, read_only=False)
        self.runtime_dir = Path(runtime_dir)
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        self.jsonl_path = self.runtime_dir / "journal.jsonl"
        self.cards_dir = self.runtime_dir / "trade_cards"
        self.daily_dir = self.runtime_dir / "daily"
        self.cards_dir.mkdir(parents=True, exist_ok=True)
        self.daily_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    # ------------------------------------------------------------------
    # JSON lines and helpers
    # ------------------------------------------------------------------
    def _json(self, value: Any) -> Any:
        if isinstance(value, Decimal):
            return str(value)
        if isinstance(value, (datetime, date)):
            return value.isoformat()
        if isinstance(value, dict):
            return {str(k): self._json(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self._json(v) for v in value]
        return value

    def _dumps(self, value: Any) -> str:
        return json.dumps(self._json(value), ensure_ascii=False, sort_keys=True, default=str)

    def log_jsonl(self, kind: str, payload: dict) -> None:
        record = {"ts": utc_now().isoformat(), "kind": kind, **self._json(payload)}
        line = json.dumps(record, ensure_ascii=False, sort_keys=True, default=str)
        with self._lock:
            with self.jsonl_path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(line + "\n")
                handle.flush()
                os.fsync(handle.fileno())

    # ------------------------------------------------------------------
    # Signals
    # ------------------------------------------------------------------
    def record_signal(self, signal: Signal, reason: Optional[str] = None, taken: bool = False, detail: Optional[dict] = None) -> int:
        signal.reason = reason or signal.reason
        signal.taken = bool(taken)
        if detail:
            signal.detail.update(detail)
        session_date = to_ny(signal.timestamp).date().isoformat()
        payload = signal.to_dict()
        payload["guards"] = self._json(signal.guards)
        signal_id = self.store.execute(
            "INSERT INTO signals (ts, session_date, direction, close, reason, taken, detail_json) VALUES (?,?,?,?,?,?,?)",
            (
                signal.timestamp.isoformat(),
                session_date,
                signal.direction,
                decimal_to_str(signal.close),
                signal.reason,
                1 if signal.taken else 0,
                self._dumps(payload),
            ),
        )
        self.log_jsonl("signal", {"signal_id": signal_id, **payload})
        return signal_id

    def update_signal(self, signal_id: int, reason: str, taken: bool = False, note: Optional[str] = None) -> None:
        row = self.store.fetchone("SELECT detail_json FROM signals WHERE id=?", (signal_id,))
        detail = json.loads(row["detail_json"]) if row else {}
        detail["reason"] = reason
        detail["taken"] = bool(taken)
        if note:
            detail["final_note"] = note
        self.store.execute(
            "UPDATE signals SET reason=?, taken=?, detail_json=? WHERE id=?",
            (reason, 1 if taken else 0, self._dumps(detail), signal_id),
        )
        self.log_jsonl("signal_update", {"signal_id": signal_id, "reason": reason, "taken": bool(taken), "note": note})

    # ------------------------------------------------------------------
    # Trades
    # ------------------------------------------------------------------
    def open_trade(
        self,
        *,
        signal_id: Optional[int],
        contract: dict,
        direction: str,
        qty: int,
        entry_time: datetime,
        entry_price: Decimal,
        detail: dict,
        state: dict,
    ) -> int:
        entry_time = ensure_utc(entry_time)
        session_date = to_ny(entry_time).date().isoformat()
        now_iso = utc_now().isoformat()
        payload = dict(detail)
        payload.setdefault("holding", {"events": [], "snapshots": []})
        trade_id = self.store.execute(
            """
            INSERT INTO trades (status, session_date, signal_id, contract_symbol, direction, qty, entry_time,
                                entry_price, detail_json, state_json, created_at, updated_at)
            VALUES ('OPEN', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                session_date,
                signal_id,
                contract["symbol"],
                direction,
                int(qty),
                entry_time.isoformat(),
                decimal_to_str(entry_price),
                self._dumps(payload),
                self._dumps(state),
                now_iso,
                now_iso,
            ),
        )
        self.log_jsonl(
            "trade_opened",
            {
                "trade_id": trade_id,
                "session_date": session_date,
                "contract_symbol": contract["symbol"],
                "direction": direction,
                "qty": qty,
                "entry_time": entry_time.isoformat(),
                "entry_price": decimal_to_str(entry_price),
                "why": detail.get("why", {}).get("plain_english"),
            },
        )
        self.refresh_daily(session_date)
        return trade_id

    def update_trade_state(self, trade_id: int, state: dict) -> None:
        self.store.execute(
            "UPDATE trades SET state_json=?, updated_at=? WHERE id=? AND status='OPEN'",
            (self._dumps(state), utc_now().isoformat(), trade_id),
        )

    def update_trade_detail(self, trade_id: int, detail: dict) -> None:
        """Replace the order/why detail of an OPEN trade (for example after stop placement)."""
        self.store.execute(
            "UPDATE trades SET detail_json=?, updated_at=? WHERE id=? AND status='OPEN'",
            (self._dumps(detail), utc_now().isoformat(), trade_id),
        )

    def add_event(self, trade_id: int, ts: datetime, event_type: str, message: str, detail: Optional[dict] = None) -> int:
        if event_type not in EVENT_TYPES:
            raise ValueError(f"Unknown trade event type: {event_type}")
        event_ts = ensure_utc(ts).isoformat()
        event_id = self.store.execute(
            "INSERT INTO trade_events (trade_id, ts, event_type, message, detail_json) VALUES (?,?,?,?,?)",
            (trade_id, event_ts, event_type, message, self._dumps(detail or {})),
        )
        self.log_jsonl(
            "trade_event",
            {
                "trade_id": trade_id,
                "event_id": event_id,
                "ts": event_ts,
                "ts_both": dual_time(ensure_utc(ts)),
                "event_type": event_type,
                "message": message,
                "detail": detail or {},
            },
        )
        return event_id

    def add_snapshot(self, trade_id: int, ts: datetime, snapshot: dict, kind: str = "PERIODIC") -> int:
        snap_ts = ensure_utc(ts).isoformat()
        row = {
            "qqq_price": decimal_to_str(snapshot.get("qqq_price")),
            "option_bid": decimal_to_str(snapshot.get("option_bid")),
            "option_ask": decimal_to_str(snapshot.get("option_ask")),
            "mark": decimal_to_str(snapshot.get("mark")),
            "pnl_dollars": decimal_to_str(snapshot.get("pnl_dollars")),
            "pnl_pct": decimal_to_str(snapshot.get("pnl_pct")),
            "peak": decimal_to_str(snapshot.get("peak")),
            "stop": decimal_to_str(snapshot.get("stop")),
            "stop_rule": snapshot.get("stop_rule"),
            "distance_to_stop": decimal_to_str(snapshot.get("distance_to_stop")),
            "ema9": decimal_to_str(snapshot.get("ema9")),
            "ema21": decimal_to_str(snapshot.get("ema21")),
            "ema50": decimal_to_str(snapshot.get("ema50")),
            "vwap": decimal_to_str(snapshot.get("vwap")),
        }
        snapshot_id = self.store.execute(
            """
            INSERT INTO trade_snapshots (trade_id, ts, kind, qqq_price, option_bid, option_ask, mark, pnl_dollars,
                pnl_pct, peak, stop, stop_rule, distance_to_stop, ema9, ema21, ema50, vwap, detail_json)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                trade_id,
                snap_ts,
                kind,
                row["qqq_price"],
                row["option_bid"],
                row["option_ask"],
                row["mark"],
                row["pnl_dollars"],
                row["pnl_pct"],
                row["peak"],
                row["stop"],
                row["stop_rule"],
                row["distance_to_stop"],
                row["ema9"],
                row["ema21"],
                row["ema50"],
                row["vwap"],
                self._dumps(snapshot.get("extra") or {}),
            ),
        )
        self.log_jsonl("trade_snapshot", {"trade_id": trade_id, "snapshot_id": snapshot_id, "ts": snap_ts, "kind": kind, **snapshot})
        return snapshot_id

    def record_order(self, trade_id: Optional[int], ts: datetime, order: dict) -> int:
        submitted = order.get("submitted_at")
        filled = order.get("filled_at")
        order_id = self.store.execute(
            """
            INSERT INTO orders (trade_id, ts, role, order_id, client_order_id, symbol, side, qty, order_type, status,
                limit_price, stop_price, filled_qty, filled_avg_price, submitted_at, filled_at, detail_json)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                trade_id,
                ensure_utc(ts).isoformat(),
                order["role"],
                order.get("order_id"),
                order.get("client_order_id"),
                order["symbol"],
                order.get("side"),
                order.get("qty"),
                order.get("order_type"),
                order.get("status"),
                decimal_to_str(order.get("limit_price")),
                decimal_to_str(order.get("stop_price")),
                order.get("filled_qty"),
                decimal_to_str(order.get("filled_avg_price")),
                submitted,
                filled,
                self._dumps(order.get("detail") or {}),
            ),
        )
        self.log_jsonl("order", {"trade_id": trade_id, **self._json(order)})
        return order_id

    def get_events(self, trade_id: int) -> list[dict]:
        rows = self.store.fetchall("SELECT * FROM trade_events WHERE trade_id=? ORDER BY id", (trade_id,))
        for row in rows:
            row["detail"] = json.loads(row.get("detail_json") or "{}")
        return rows

    def get_snapshots(self, trade_id: int) -> list[dict]:
        rows = self.store.fetchall("SELECT * FROM trade_snapshots WHERE trade_id=? ORDER BY id", (trade_id,))
        for row in rows:
            row["extra"] = json.loads(row.get("detail_json") or "{}")
        return rows

    def get_orders(self, trade_id: int) -> list[dict]:
        rows = self.store.fetchall("SELECT * FROM orders WHERE trade_id=? ORDER BY id", (trade_id,))
        for row in rows:
            row["detail"] = json.loads(row.get("detail_json") or "{}")
        return rows

    def get_trade_bundle(self, trade_id: int) -> Optional[dict]:
        row = self.store.fetchone("SELECT * FROM trades WHERE id=?", (trade_id,))
        if row is None:
            return None
        row["detail"] = json.loads(row.get("detail_json") or "{}")
        row["state"] = json.loads(row["state_json"]) if row.get("state_json") else None
        return {
            "trade": row,
            "events": self.get_events(trade_id),
            "snapshots": self.get_snapshots(trade_id),
            "orders": self.get_orders(trade_id),
        }

    def get_open_trade(self) -> Optional[dict]:
        row = self.store.fetchone("SELECT * FROM trades WHERE status='OPEN' ORDER BY id DESC LIMIT 1")
        if row is None:
            return None
        row["detail"] = json.loads(row.get("detail_json") or "{}")
        row["state"] = json.loads(row["state_json"]) if row.get("state_json") else None
        return row

    def close_trade(self, trade_id: int, exit_data: dict) -> None:
        row = self.store.fetchone("SELECT * FROM trades WHERE id=?", (trade_id,))
        if row is None:
            raise JournalCompletenessError(f"Trade {trade_id} does not exist")
        detail = json.loads(row.get("detail_json") or "{}")
        events = self.get_events(trade_id)
        snapshots = self.get_snapshots(trade_id)
        detail["holding"] = {
            "events": [
                {
                    "ts": e["ts"],
                    "ts_both": dual_time(_parse_dt(e["ts"]) or utc_now()),
                    "event_type": e["event_type"],
                    "message": e["message"],
                    "detail": e.get("detail") or {},
                }
                for e in events
            ],
            "snapshots": [
                {
                    "ts": s["ts"],
                    "ts_both": dual_time(_parse_dt(s["ts"]) or utc_now()),
                    "kind": s.get("kind"),
                    **{key: s.get(key) for key in REQUIRED_SNAPSHOT if key != "ts"},
                }
                for s in snapshots
            ],
        }
        detail["exit"] = exit_data

        exit_time = exit_data.get("fill_time")
        exit_price = exit_data.get("fill_price")
        pnl = exit_data.get("pnl_dollars")
        pnl_pct = exit_data.get("pnl_pct")
        r_multiple = exit_data.get("r_multiple")
        reason = exit_data.get("reason")
        provisional = {
            **row,
            "status": "CLOSED",
            "exit_time": exit_time,
            "exit_price": decimal_to_str(D(exit_price)) if exit_price is not None else None,
            "exit_reason": reason,
            "pnl": decimal_to_str(D(pnl)) if pnl is not None else None,
            "pnl_pct": decimal_to_str(D(pnl_pct)) if pnl_pct is not None else None,
            "r_multiple": decimal_to_str(D(r_multiple)) if r_multiple is not None else None,
        }
        missing = check_trade_completeness(provisional, detail, events, snapshots)
        if missing:
            raise JournalCompletenessError(
                f"Trade {trade_id} is missing journal fields and was not closed: " + ", ".join(missing)
            )

        updated_detail = self._dumps(detail)
        updated_at = utc_now().isoformat()
        self.store.execute(
            """
            UPDATE trades SET status='CLOSED', exit_time=?, exit_price=?, exit_reason=?, pnl=?, pnl_pct=?,
                r_multiple=?, detail_json=?, state_json=NULL, updated_at=? WHERE id=?
            """,
            (
                ensure_utc(datetime.fromisoformat(str(exit_time))).isoformat(),
                provisional["exit_price"],
                reason,
                provisional["pnl"],
                provisional["pnl_pct"],
                provisional["r_multiple"],
                updated_detail,
                updated_at,
                trade_id,
            ),
        )
        self.log_jsonl(
            "trade_closed",
            {
                "trade_id": trade_id,
                "contract_symbol": row["contract_symbol"],
                "direction": row["direction"],
                "qty": row["qty"],
                "exit_reason": reason,
                "exit_price": provisional["exit_price"],
                "exit_time": provisional["exit_time"],
                "pnl_dollars": provisional["pnl"],
                "pnl_pct": provisional["pnl_pct"],
                "r_multiple": provisional["r_multiple"],
                "plain_english": exit_data.get("plain_english"),
            },
        )
        self._render_trade_card(trade_id)
        self.refresh_daily(row["session_date"])

    # ------------------------------------------------------------------
    # Daily stats, risk state, bot state, bars, commands
    # ------------------------------------------------------------------
    def refresh_daily(self, session_date: str, risk_snapshot: Optional[dict] = None, extra: Optional[dict] = None) -> None:
        closed = self.store.fetchall(
            "SELECT pnl, exit_time FROM trades WHERE session_date=? AND status='CLOSED' ORDER BY exit_time",
            (session_date,),
        )
        open_count_row = self.store.fetchone(
            "SELECT COUNT(*) AS n FROM trades WHERE session_date=? AND status='OPEN'", (session_date,)
        )
        wins = sum(1 for t in closed if D(t["pnl"]) > 0)
        losses = sum(1 for t in closed if D(t["pnl"]) < 0)
        realized = sum((D(t["pnl"]) for t in closed), Decimal("0"))
        risk_row = self.store.fetchone("SELECT snapshot_json FROM risk_state WHERE session_date=?", (session_date,))
        risk = risk_snapshot or (json.loads(risk_row["snapshot_json"]) if risk_row else {})
        existing = self.store.fetchone("SELECT started_at, summary_json FROM daily_stats WHERE session_date=?", (session_date,))
        now_iso = utc_now().isoformat()
        started_at = existing["started_at"] if existing else now_iso
        old_summary = json.loads(existing["summary_json"]) if existing and existing.get("summary_json") else {}
        summary = {
            **old_summary,
            "trades_closed": len(closed),
            "open_trades": int(open_count_row["n"]) if open_count_row else 0,
            "wins": wins,
            "losses": losses,
            "realized_pnl": decimal_to_str(realized),
            "stopped_for_day": bool(risk.get("stopped_for_day", False)),
            "stopped_reason": risk.get("stopped_reason"),
            "closed_trade_ids": [
                r["id"] for r in self.store.fetchall(
                    "SELECT id FROM trades WHERE session_date=? AND status='CLOSED' ORDER BY exit_time", (session_date,)
                )
            ],
            **{k: self._json(v) for k, v in (extra or {}).items()},
        }
        self.store.execute(
            """
            INSERT INTO daily_stats (session_date, started_at, updated_at, trades_count, wins, losses, realized_pnl,
                                     equity, last_equity, stopped_for_day, stopped_reason, summary_json)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(session_date) DO UPDATE SET updated_at=excluded.updated_at, trades_count=excluded.trades_count,
                wins=excluded.wins, losses=excluded.losses, realized_pnl=excluded.realized_pnl, equity=excluded.equity,
                last_equity=excluded.last_equity, stopped_for_day=excluded.stopped_for_day,
                stopped_reason=excluded.stopped_reason, summary_json=excluded.summary_json
            """,
            (
                session_date,
                started_at,
                now_iso,
                len(closed),
                wins,
                losses,
                decimal_to_str(realized),
                risk.get("equity"),
                risk.get("last_equity"),
                1 if risk.get("stopped_for_day") else 0,
                risk.get("stopped_reason"),
                self._dumps(summary),
            ),
        )
        self._render_daily_summary(session_date)

    def save_risk_state(self, risk) -> None:
        snapshot = risk.snapshot()
        self.store.execute(
            """
            INSERT INTO risk_state (session_date, stopped_for_day, stopped_reason, daily_loss_tripped, realized_pnl,
                trades_count, consecutive_losses, last_exit_time, last_exit_stop_based, equity, last_equity,
                updated_at, snapshot_json)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(session_date) DO UPDATE SET stopped_for_day=excluded.stopped_for_day,
                stopped_reason=excluded.stopped_reason, daily_loss_tripped=excluded.daily_loss_tripped,
                realized_pnl=excluded.realized_pnl, trades_count=excluded.trades_count,
                consecutive_losses=excluded.consecutive_losses, last_exit_time=excluded.last_exit_time,
                last_exit_stop_based=excluded.last_exit_stop_based, equity=excluded.equity,
                last_equity=excluded.last_equity, updated_at=excluded.updated_at,
                snapshot_json=excluded.snapshot_json
            """,
            (
                snapshot["session_date"],
                1 if snapshot["stopped_for_day"] else 0,
                snapshot["stopped_reason"],
                1 if snapshot["daily_loss_tripped"] else 0,
                snapshot["realized_pnl"],
                snapshot["trades_count"],
                snapshot["consecutive_losses"],
                snapshot["last_exit_time"],
                1 if snapshot["last_exit_stop_based"] else 0,
                snapshot["equity"],
                snapshot["last_equity"],
                snapshot["updated_at"],
                self._dumps(snapshot),
            ),
        )
        self.log_jsonl("risk_state", snapshot)
        self.refresh_daily(risk.session_date.isoformat(), risk_snapshot=snapshot)

    def load_risk_state(self, session_date: date | str) -> Optional[dict]:
        key = session_date.isoformat() if isinstance(session_date, date) else str(session_date)
        row = self.store.fetchone("SELECT snapshot_json FROM risk_state WHERE session_date=?", (key,))
        if row is None:
            return None
        try:
            return json.loads(row["snapshot_json"])
        except json.JSONDecodeError:
            return None

    def set_bot_state(self, values: dict) -> None:
        now_iso = utc_now().isoformat()
        for key, value in values.items():
            self.store.execute(
                "INSERT INTO bot_state (key, value, updated_at) VALUES (?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (str(key), self._dumps(value), now_iso),
            )

    def get_bot_state(self) -> dict:
        rows = self.store.fetchall("SELECT key, value FROM bot_state")
        result: dict = {}
        for row in rows:
            try:
                result[row["key"]] = json.loads(row["value"])
            except json.JSONDecodeError:
                result[row["key"]] = row["value"]
        return result

    def record_bar(self, row) -> None:
        self.store.execute(
            """
            INSERT INTO market_bars (ts, session_date, open, high, low, close, volume, ema9, ema21, ema50, vwap, source)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(ts) DO UPDATE SET open=excluded.open, high=excluded.high, low=excluded.low,
                close=excluded.close, volume=excluded.volume, ema9=excluded.ema9, ema21=excluded.ema21,
                ema50=excluded.ema50, vwap=excluded.vwap, source=excluded.source
            """,
            (
                ensure_utc(row.timestamp).isoformat(),
                row.session_date.isoformat(),
                decimal_to_str(row.open),
                decimal_to_str(row.high),
                decimal_to_str(row.low),
                decimal_to_str(row.close),
                decimal_to_str(row.volume),
                decimal_to_str(row.ema9),
                decimal_to_str(row.ema21),
                decimal_to_str(row.ema50),
                decimal_to_str(row.vwap),
                "IEX",
            ),
        )

    def record_command(self, ts: datetime, command: str, source: str = "dashboard", status: str = "executed", detail: Optional[dict] = None) -> int:
        command_id = self.store.execute(
            "INSERT INTO commands (ts, command, source, status, detail_json) VALUES (?,?,?,?,?)",
            (ensure_utc(ts).isoformat(), command, source, status, self._dumps(detail or {})),
        )
        self.log_jsonl("command", {"command_id": command_id, "ts": ts, "command": command, "source": source, "status": status, "detail": detail or {}})
        return command_id

    # ------------------------------------------------------------------
    # Markdown outputs
    # ------------------------------------------------------------------
    @staticmethod
    def _md(value: Any) -> str:
        return str(value if value is not None else "-").replace("|", "\\|").replace("\n", " ")

    def _render_trade_card(self, trade_id: int) -> None:
        bundle = self.get_trade_bundle(trade_id)
        if bundle is None:
            return
        trade = bundle["trade"]
        detail = trade["detail"]
        why = detail.get("why", {})
        order = detail.get("order", {})
        holding = detail.get("holding", {})
        exit_data = detail.get("exit", {})
        lines: list[str] = []
        lines.append(f"# QQQ Pilot trade card #{trade['id']:04d}")
        lines.append("")
        status_text = trade["status"]
        if trade["status"] == "CLOSED":
            status_text += f" - {trade.get('exit_reason')}"
        lines.append(f"**Status:** {status_text}  ")
        lines.append(f"**Contract:** {trade['contract_symbol']} ({trade['direction']})  ")
        lines.append(f"**Quantity:** {trade['qty']} contract(s)  ")
        entry_dt = _parse_dt(trade.get("entry_time"))
        exit_dt = _parse_dt(trade.get("exit_time"))
        lines.append(f"**Entry:** {dual_time(entry_dt) if entry_dt else '-'} at ${trade.get('entry_price')}  ")
        lines.append(f"**Exit:** {dual_time(exit_dt) if exit_dt else '-'} at ${trade.get('exit_price')}  ")
        lines.append(f"**Profit / loss:** ${trade.get('pnl')} ({trade.get('pnl_pct')} of premium), {trade.get('r_multiple')}R  ")
        lines.append("")
        lines.append(f"**In plain English (entry):** {why.get('plain_english', '-')}")
        lines.append("")
        lines.append(f"**In plain English (exit):** {exit_data.get('plain_english', '-')}")
        lines.append("")
        lines.append("## 1. Why it was bought")
        bar = why.get("bar", {})
        lines.append("")
        lines.append(f"- Bar time (start): {bar.get('timestamp_both') or bar.get('timestamp', '-')}")
        lines.append(f"- Open / high / low / close: {bar.get('open')} / {bar.get('high')} / {bar.get('low')} / {bar.get('close')}")
        lines.append(f"- Volume: {bar.get('volume')} (source: IEX, only part of the market)")
        indicators = why.get("indicators", {})
        lines.append(f"- EMA 9: {indicators.get('ema9')}, EMA 21: {indicators.get('ema21')}, EMA 50: {indicators.get('ema50')}, VWAP: {indicators.get('vwap')}")
        dd = why.get("distances_dollars", {})
        dp = why.get("distances_pct", {})
        lines.append(f"- Close minus lines ($): EMA9 {dd.get('ema9')}, EMA21 {dd.get('ema21')}, EMA50 {dd.get('ema50')}, VWAP {dd.get('vwap')}")
        lines.append(f"- Close minus lines (%): EMA9 {dp.get('ema9')}, EMA21 {dp.get('ema21')}, EMA50 {dp.get('ema50')}, VWAP {dp.get('vwap')}")
        prev = why.get("previous", {})
        lines.append(f"- Previous bar close: {prev.get('close')} (above all: {prev.get('above_all')}, below all: {prev.get('below_all')})")
        lines.append(f"- Direction: {why.get('direction')}")
        lines.append(f"- Data source: {why.get('data_source')}")
        lines.append(f"- Data warnings: {', '.join(why.get('warnings', [])) or 'none'}")
        lines.append("- Guards:")
        for guard in why.get("guards", []):
            lines.append(f"  - {guard.get('guard')}: {'PASS' if guard.get('passed') else 'BLOCK'} - {guard.get('note', '')}")
        lines.append("")
        lines.append("## 2. The order")
        contract = order.get("contract", {})
        lines.append("")
        lines.append(f"- Contract: {contract.get('symbol')} | expiration {contract.get('expiration_date')} | strike {contract.get('strike_price')} | {contract.get('contract_type')}")
        lines.append(f"- Quantity: {order.get('quantity')}")
        lines.append(f"- At decision: bid {order.get('bid')}, ask {order.get('ask')}, mid {order.get('mid')}, spread {order.get('spread')}")
        lines.append(f"- Entry limit: {order.get('limit_price')}; fill: {order.get('fill_price')} at {order.get('fill_time')}")
        lines.append(f"- Slippage against the ask: {order.get('slippage_vs_ask')}")
        lines.append(f"- Order ids: {', '.join(str(x) for x in order.get('order_ids', []))}")
        plan = order.get("stop_plan", {})
        lines.append(f"- Initial stop: {plan.get('initial_stop')} (source: {order.get('initial_stop_source', 'fill')})")
        lines.append(f"- Profit lock trigger: {plan.get('lock_trigger_price')}; lock floor: {plan.get('lock_floor_price')}")
        lines.append(f"- Trail activation: {plan.get('trail_activation_price')}; trail distance: {plan.get('trail_distance_pct')} of peak")
        lines.append(f"- Broker stop: id {plan.get('broker_stop_id')} | active {plan.get('broker_stop_active')} | {plan.get('broker_stop_absent_reason') or 'no note'}")
        lines.append("")
        lines.append("## 3. How it was held")
        lines.append("")
        lines.append("### Events")
        lines.append("")
        lines.append("| Time (New York / Dubai) | Event | Message |")
        lines.append("|---|---|---|")
        for event in holding.get("events", []):
            lines.append(f"| {self._md(event.get('ts_both'))} | {self._md(event.get('event_type'))} | {self._md(event.get('message'))} |")
        lines.append("")
        lines.append(f"### Snapshots ({len(holding.get('snapshots', []))})")
        lines.append("")
        lines.append("| Time (New York / Dubai) | QQQ | Bid | Ask | Mark | P&L $ | P&L % | Peak | Stop | Rule | Distance to stop |")
        lines.append("|---|---|---|---|---|---|---|---|---|---|---|")
        for snap in holding.get("snapshots", []):
            lines.append(
                f"| {self._md(snap.get('ts_both'))} | {self._md(snap.get('qqq_price'))} | {self._md(snap.get('option_bid'))} | "
                f"{self._md(snap.get('option_ask'))} | {self._md(snap.get('mark'))} | {self._md(snap.get('pnl_dollars'))} | "
                f"{self._md(snap.get('pnl_pct'))} | {self._md(snap.get('peak'))} | {self._md(snap.get('stop'))} | "
                f"{self._md(snap.get('stop_rule'))} | {self._md(snap.get('distance_to_stop'))} |"
            )
        lines.append("")
        lines.append("## 4. The exit")
        lines.append("")
        lines.append(f"- Reason: {exit_data.get('reason')} (stop rule at exit: {exit_data.get('stop_at_exit')})")
        lines.append(f"- Order ids: {', '.join(str(x) for x in exit_data.get('order_ids', [])) or 'none'}")
        lines.append(f"- Fill: {exit_data.get('fill_price')} at {exit_data.get('fill_time')}")
        lines.append(f"- EMA9 {exit_data.get('ema9')}, EMA21 {exit_data.get('ema21')}, EMA50 {exit_data.get('ema50')}, VWAP {exit_data.get('vwap')} at exit")
        lines.append(f"- Profit / loss: ${exit_data.get('pnl_dollars')} ({exit_data.get('pnl_pct')}), {exit_data.get('r_multiple')}R")
        lines.append(f"- Best point (MFE): ${exit_data.get('mfe_dollars')} ({exit_data.get('mfe_pct')}) at mark ${exit_data.get('best_price')}")
        lines.append(f"- Worst point (MAE): ${exit_data.get('mae_dollars')} ({exit_data.get('mae_pct')}) at mark ${exit_data.get('worst_price')}")
        lines.append(f"- Peak mark: ${exit_data.get('peak')}; stop at exit: ${exit_data.get('stop_at_exit')}")
        lines.append(f"- Time in trade: {exit_data.get('time_in_trade_minutes')} minutes ({format_duration(exit_data.get('time_in_trade_seconds', 0))})")
        if exit_data.get("note"):
            lines.append(f"- Note: {exit_data.get('note')}")
        lines.append("")
        lines.append("_This is a paper-trading learning exercise. Nothing here is evidence of future profit._")
        lines.append("")
        path = self.cards_dir / f"trade_{int(trade_id):04d}.md"
        path.write_text("\n".join(lines), encoding="utf-8")

    def _render_daily_summary(self, session_date: str) -> None:
        stats = self.store.fetchone("SELECT * FROM daily_stats WHERE session_date=?", (session_date,))
        if stats is None:
            return
        trades = self.store.fetchall("SELECT * FROM trades WHERE session_date=? ORDER BY id", (session_date,))
        summary = json.loads(stats.get("summary_json") or "{}")
        lines = [f"# QQQ Pilot daily summary - {session_date}", ""]
        lines.append(f"- Trades closed: {stats['trades_count']} (wins {stats['wins']}, losses {stats['losses']})")
        lines.append(f"- Open trades: {summary.get('open_trades', 0)}")
        lines.append(f"- Realized profit / loss: ${stats['realized_pnl']}")
        lines.append(f"- Stopped for the day: {bool(stats['stopped_for_day'])} ({stats.get('stopped_reason') or 'not stopped'})")
        lines.append(f"- Equity: {stats.get('equity')}; last equity: {stats.get('last_equity')}")
        lines.append("")
        lines.append("## Trades")
        lines.append("")
        if not trades:
            lines.append("No trades were recorded today.")
        for trade in trades:
            lines.append(
                f"- #{trade['id']:04d} {trade['contract_symbol']} {trade['direction']} x{trade['qty']} "
                f"entry ${trade['entry_price']} exit {('$' + str(trade['exit_price'])) if trade.get('exit_price') else '-'} "
                f"reason {trade.get('exit_reason') or trade['status']} P&L ${trade.get('pnl') or '0'} "
                f"({trade.get('pnl_pct') or '0'}) {trade.get('r_multiple') or '-'}R"
            )
        lines.append("")
        lines.append("_Paper trading only. This is a learning exercise._")
        lines.append("")
        path = self.daily_dir / f"{session_date}.md"
        path.write_text("\n".join(lines), encoding="utf-8")
