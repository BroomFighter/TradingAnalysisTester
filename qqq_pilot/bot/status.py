"""Read-only status summary for `python -m bot status` and simple local use."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from .clock import dual_time, ensure_utc, utc_now
from .store import Store


def _loads(value, default):
    if value is None:
        return default
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return default


def load_bot_status(db_path: str | Path) -> dict:
    path = Path(db_path)
    if not path.exists():
        raise FileNotFoundError(f"Database not found: {path}")
    store = Store(path, read_only=True)
    try:
        state_rows = store.fetchall("SELECT key, value FROM bot_state") if store.table_exists("bot_state") else []
        state = {row["key"]: _loads(row["value"], row["value"]) for row in state_rows}
        risk = None
        if store.table_exists("risk_state"):
            row = store.fetchone("SELECT snapshot_json FROM risk_state ORDER BY session_date DESC, updated_at DESC LIMIT 1")
            if row:
                risk = _loads(row["snapshot_json"], None)
        open_trade = None
        if store.table_exists("trades"):
            row = store.fetchone(
                "SELECT id, contract_symbol, direction, qty, entry_time, entry_price FROM trades "
                "WHERE status='OPEN' ORDER BY id DESC LIMIT 1"
            )
            open_trade = row
        daily = None
        if store.table_exists("daily_stats"):
            row = store.fetchone("SELECT * FROM daily_stats ORDER BY session_date DESC LIMIT 1")
            if row:
                row["summary"] = _loads(row.get("summary_json"), {})
                daily = row
        return {"state": state, "risk": risk, "open_trade": open_trade, "daily": daily, "db_path": str(path)}
    finally:
        store.close()


def format_bot_status(info: dict, *, now: Optional[datetime] = None) -> str:
    state = info.get("state") or {}
    risk = info.get("risk") or {}
    open_trade = info.get("open_trade")
    lines: list[str] = ["QQQ Pilot status - PAPER ONLY (no live trading)"]
    if not state:
        lines.append("No bot status has been saved yet. Start the bot with: python -m bot run")
        return "\n".join(lines)

    lines.append(f"Status: {state.get('status', 'UNKNOWN')}")
    heartbeat_raw = state.get("heartbeat")
    if heartbeat_raw:
        try:
            heartbeat = ensure_utc(datetime.fromisoformat(str(heartbeat_raw)))
            moment = ensure_utc(now) if now is not None else utc_now()
            age = max(0.0, (moment - heartbeat).total_seconds())
            stale = " (STALE - is the bot still running?)" if age > 10 else ""
            lines.append(f"Last heartbeat (New York / Dubai): {dual_time(heartbeat)}; {age:.0f}s ago{stale}")
        except ValueError:
            lines.append(f"Last heartbeat: {heartbeat_raw}")
    lines.append(
        f"Session date: {state.get('session_date') or '-'} | QQQ price: ${state.get('qqq_price') or '-'} | "
        f"Market open: {state.get('market_open')}"
    )
    block = state.get("entries_block_reason")
    lines.append(f"Entries blocked by: {block or 'nothing; waiting for a valid signal'}")
    if state.get("warnings"):
        latest = state["warnings"][-1]
        lines.append(f"Latest warning: [{latest.get('code')}] {latest.get('message')}")
    if risk:
        stopped = "yes" if risk.get("stopped_for_day") else "no"
        reason = risk.get("stopped_reason")
        lines.append(
            f"Risk today: stopped_for_day={stopped}{f' ({reason})' if reason else ''}; "
            f"realized P&L ${risk.get('realized_pnl', '0')}; daily loss limit ${risk.get('daily_limit_dollars', '0')}; "
            f"trades {risk.get('trades_count', 0)}; consecutive losses {risk.get('consecutive_losses', 0)}"
        )
    if open_trade:
        lines.append(
            f"Open trade: #{open_trade.get('id')} {open_trade.get('direction')} {open_trade.get('qty')} x "
            f"{open_trade.get('contract_symbol')} entered at ${open_trade.get('entry_price')} on {open_trade.get('entry_time')}"
        )
    elif state.get("active_trade_id"):
        lines.append(f"Open trade id in bot state: {state.get('active_trade_id')}")
    else:
        lines.append("Open trade: none")
    lines.append(
        "Data sources: QQQ bars IEX (partial market volume); option quotes indicative (approximate, delayed)."
    )
    return "\n".join(lines)
