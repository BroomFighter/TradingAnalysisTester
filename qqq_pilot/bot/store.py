"""SQLite storage in WAL mode.

The bot uses a read/write Store. The website opens the same database read-only.
"""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Any, Iterable, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS signals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    session_date TEXT NOT NULL,
    direction TEXT NOT NULL,
    close TEXT NOT NULL,
    reason TEXT NOT NULL,
    taken INTEGER NOT NULL DEFAULT 0,
    detail_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_signals_ts ON signals(ts);
CREATE INDEX IF NOT EXISTS idx_signals_session ON signals(session_date);

CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    status TEXT NOT NULL,
    session_date TEXT NOT NULL,
    signal_id INTEGER,
    contract_symbol TEXT NOT NULL,
    direction TEXT NOT NULL,
    qty INTEGER NOT NULL,
    entry_time TEXT NOT NULL,
    entry_price TEXT NOT NULL,
    exit_time TEXT,
    exit_price TEXT,
    exit_reason TEXT,
    pnl TEXT,
    pnl_pct TEXT,
    r_multiple TEXT,
    detail_json TEXT NOT NULL,
    state_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_trades_status ON trades(status);
CREATE INDEX IF NOT EXISTS idx_trades_session ON trades(session_date);

CREATE TABLE IF NOT EXISTS trade_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_id INTEGER NOT NULL,
    ts TEXT NOT NULL,
    event_type TEXT NOT NULL,
    message TEXT NOT NULL,
    detail_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_trade ON trade_events(trade_id);

CREATE TABLE IF NOT EXISTS trade_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_id INTEGER NOT NULL,
    ts TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'PERIODIC',
    qqq_price TEXT,
    option_bid TEXT,
    option_ask TEXT,
    mark TEXT,
    pnl_dollars TEXT,
    pnl_pct TEXT,
    peak TEXT,
    stop TEXT,
    stop_rule TEXT,
    distance_to_stop TEXT,
    ema9 TEXT,
    ema21 TEXT,
    ema50 TEXT,
    vwap TEXT,
    detail_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_snapshots_trade ON trade_snapshots(trade_id);

CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_id INTEGER,
    ts TEXT NOT NULL,
    role TEXT NOT NULL,
    order_id TEXT,
    client_order_id TEXT,
    symbol TEXT NOT NULL,
    side TEXT,
    qty INTEGER,
    order_type TEXT,
    status TEXT,
    limit_price TEXT,
    stop_price TEXT,
    filled_qty INTEGER,
    filled_avg_price TEXT,
    submitted_at TEXT,
    filled_at TEXT,
    detail_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_orders_trade ON orders(trade_id);
CREATE INDEX IF NOT EXISTS idx_orders_order ON orders(order_id);

CREATE TABLE IF NOT EXISTS daily_stats (
    session_date TEXT PRIMARY KEY,
    started_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    trades_count INTEGER NOT NULL DEFAULT 0,
    wins INTEGER NOT NULL DEFAULT 0,
    losses INTEGER NOT NULL DEFAULT 0,
    realized_pnl TEXT NOT NULL DEFAULT '0',
    equity TEXT,
    last_equity TEXT,
    stopped_for_day INTEGER NOT NULL DEFAULT 0,
    stopped_reason TEXT,
    summary_json TEXT
);

CREATE TABLE IF NOT EXISTS commands (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    command TEXT NOT NULL,
    source TEXT,
    status TEXT,
    detail_json TEXT
);

CREATE TABLE IF NOT EXISTS market_bars (
    ts TEXT PRIMARY KEY,
    session_date TEXT NOT NULL,
    open TEXT NOT NULL,
    high TEXT NOT NULL,
    low TEXT NOT NULL,
    close TEXT NOT NULL,
    volume TEXT NOT NULL,
    ema9 TEXT,
    ema21 TEXT,
    ema50 TEXT,
    vwap TEXT,
    source TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_bars_session ON market_bars(session_date);

CREATE TABLE IF NOT EXISTS risk_state (
    session_date TEXT PRIMARY KEY,
    stopped_for_day INTEGER NOT NULL DEFAULT 0,
    stopped_reason TEXT,
    daily_loss_tripped INTEGER NOT NULL DEFAULT 0,
    realized_pnl TEXT NOT NULL DEFAULT '0',
    trades_count INTEGER NOT NULL DEFAULT 0,
    consecutive_losses INTEGER NOT NULL DEFAULT 0,
    last_exit_time TEXT,
    last_exit_stop_based INTEGER NOT NULL DEFAULT 0,
    equity TEXT,
    last_equity TEXT,
    updated_at TEXT NOT NULL,
    snapshot_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS bot_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


class Store:
    """Small thread-safe SQLite wrapper."""

    def __init__(self, path: str | Path = "runtime/qqq_pilot.db", read_only: bool = False):
        self.path = str(path)
        self.read_only = read_only
        self._lock = threading.RLock()
        if self.path == ":memory:":
            self._conn = sqlite3.connect(":memory:", check_same_thread=False)
        elif read_only:
            file_path = Path(self.path)
            if not file_path.exists():
                raise FileNotFoundError(f"Database not found: {file_path}")
            uri = file_path.resolve().as_uri() + "?mode=ro"
            self._conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
        else:
            file_path = Path(self.path)
            file_path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(str(file_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA busy_timeout=5000")
            if not read_only:
                self._conn.execute("PRAGMA journal_mode=WAL")
                self._conn.execute("PRAGMA synchronous=NORMAL")
                self._conn.execute("PRAGMA foreign_keys=ON")
                self._conn.executescript(SCHEMA)
                self._conn.commit()

    def execute(self, sql: str, params: Iterable[Any] = ()) -> int:
        if self.read_only:
            raise RuntimeError("This database connection is read-only")
        with self._lock:
            cursor = self._conn.execute(sql, tuple(params))
            self._conn.commit()
            return int(cursor.lastrowid or 0)

    def executemany(self, sql: str, seq_of_params: Iterable[Iterable[Any]]) -> None:
        if self.read_only:
            raise RuntimeError("This database connection is read-only")
        with self._lock:
            self._conn.executemany(sql, [tuple(p) for p in seq_of_params])
            self._conn.commit()

    def fetchone(self, sql: str, params: Iterable[Any] = ()) -> Optional[dict]:
        with self._lock:
            row = self._conn.execute(sql, tuple(params)).fetchone()
            return dict(row) if row is not None else None

    def fetchall(self, sql: str, params: Iterable[Any] = ()) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(sql, tuple(params)).fetchall()
            return [dict(row) for row in rows]

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def table_exists(self, name: str) -> bool:
        row = self.fetchone("SELECT name FROM sqlite_master WHERE type='table' AND name=?", (name,))
        return row is not None
