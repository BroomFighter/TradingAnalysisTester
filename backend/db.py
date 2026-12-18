"""SQLite storage. The predictions table is append-only, enforced by triggers."""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from backend.timeutil import now_utc

SCHEMA = """
CREATE TABLE IF NOT EXISTS signals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL, candle_time TEXT NOT NULL, direction TEXT NOT NULL,
    strategy TEXT NOT NULL, status TEXT NOT NULL, score INTEGER NOT NULL,
    entry REAL, stop REAL, tp1 REAL, tp2 REAL,
    payload TEXT NOT NULL, created_at TEXT NOT NULL, expires_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_signal_unique
    ON signals(symbol, candle_time, strategy, direction);
CREATE TABLE IF NOT EXISTS predictions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL, kind TEXT NOT NULL, created_at TEXT NOT NULL,
    candle_time TEXT NOT NULL, probability REAL NOT NULL, baseline REAL,
    model_version TEXT NOT NULL, inputs_hash TEXT NOT NULL,
    payload TEXT NOT NULL, outcome TEXT, resolved_at TEXT, correct INTEGER
);
CREATE TRIGGER IF NOT EXISTS predictions_append_only
BEFORE UPDATE OF probability, inputs_hash, model_version ON predictions
BEGIN
    SELECT RAISE(ABORT, 'predictions are append-only');
END;
CREATE TRIGGER IF NOT EXISTS predictions_no_delete
BEFORE DELETE ON predictions
BEGIN
    SELECT RAISE(ABORT, 'predictions cannot be deleted');
END;
CREATE TABLE IF NOT EXISTS paper_trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    signal_id INTEGER, symbol TEXT NOT NULL, direction TEXT NOT NULL,
    strategy TEXT NOT NULL, lots REAL NOT NULL, entry REAL NOT NULL,
    stop REAL NOT NULL, tp1 REAL, tp2 REAL, opened_at TEXT NOT NULL,
    closed_at TEXT, exit_price REAL, pnl REAL, r_multiple REAL,
    status TEXT NOT NULL, profile TEXT NOT NULL, risk_cash REAL,
    tp1_done INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS journal (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    paper_trade_id INTEGER, symbol TEXT NOT NULL, direction TEXT NOT NULL,
    strategy TEXT NOT NULL, planned_entry REAL, planned_stop REAL,
    planned_targets TEXT, result_r REAL, followed_rules INTEGER,
    notes TEXT, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS account (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    profile TEXT NOT NULL, initial_balance REAL NOT NULL, balance REAL NOT NULL,
    equity REAL NOT NULL, midnight_balance REAL NOT NULL,
    highest_midnight_balance REAL NOT NULL, day TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'paper'
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY, value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS x_usage (
    day TEXT PRIMARY KEY, posts_read INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0, requests INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS x_since (
    source TEXT PRIMARY KEY, since_id TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL,
    kind TEXT NOT NULL, message TEXT NOT NULL, payload TEXT
);
CREATE TABLE IF NOT EXISTS news (
    id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT NOT NULL,
    title TEXT NOT NULL, url TEXT, published_at TEXT,
    symbols TEXT, sentiment REAL, created_at TEXT NOT NULL,
    UNIQUE(source, url, title)
);
CREATE TABLE IF NOT EXISTS model_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL, kind TEXT NOT NULL,
    created_at TEXT NOT NULL, version TEXT NOT NULL, metrics TEXT NOT NULL,
    edge INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS research_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    title TEXT NOT NULL, symbol TEXT NOT NULL, symbols TEXT NOT NULL,
    skill TEXT NOT NULL, skill_label TEXT NOT NULL, mode TEXT NOT NULL,
    question TEXT, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS research_memory (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL, symbol TEXT NOT NULL,
    view TEXT, note TEXT, price_at_save REAL, source_session_id INTEGER
);
"""


class Database:
    def __init__(self, path: Path | str) -> None:
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        with self._lock:
            self.conn.executescript(SCHEMA)
            self._migrate()
            self.conn.commit()

    def _migrate(self) -> None:
        """Add columns introduced after the first release, without losing data."""
        cols = {row["name"] for row in self.conn.execute("PRAGMA table_info(paper_trades)")}
        if "venue" not in cols:
            self.conn.execute(
                "ALTER TABLE paper_trades ADD COLUMN venue TEXT NOT NULL DEFAULT 'propdesk'")
        if "notes" not in cols:
            self.conn.execute(
                "ALTER TABLE paper_trades ADD COLUMN notes TEXT")
        if "initial_lots" not in cols:
            self.conn.execute(
                "ALTER TABLE paper_trades ADD COLUMN initial_lots REAL")
        if "partial_pnl" not in cols:
            self.conn.execute(
                "ALTER TABLE paper_trades ADD COLUMN partial_pnl REAL DEFAULT 0")
        if "planned_entry" not in cols:
            self.conn.execute(
                "ALTER TABLE paper_trades ADD COLUMN planned_entry REAL")
        if "partial_cost" not in cols:
            self.conn.execute(
                "ALTER TABLE paper_trades ADD COLUMN partial_cost REAL DEFAULT 0")
        if "cost_total" not in cols:
            self.conn.execute(
                "ALTER TABLE paper_trades ADD COLUMN cost_total REAL DEFAULT 0")
        journal_cols = {row["name"] for row in self.conn.execute("PRAGMA table_info(journal)")}
        if "venue" not in journal_cols:
            self.conn.execute("ALTER TABLE journal ADD COLUMN venue TEXT DEFAULT 'propdesk'")

    def execute(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self.conn.execute(sql, params)
            self.conn.commit()
            return cur

    def query(self, sql: str, params: tuple = ()) -> list[dict]:
        with self._lock:
            rows = self.conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def one(self, sql: str, params: tuple = ()) -> dict | None:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def insert_signal(self, payload: dict) -> int | None:
        try:
            cur = self.execute(
                """INSERT OR IGNORE INTO signals
                   (symbol, candle_time, direction, strategy, status, score, entry, stop, tp1, tp2,
                    payload, created_at, expires_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (payload["symbol"], payload["candle_time"], payload["direction"], payload["strategy"],
                 payload["status"], payload["score"], payload.get("entry"), payload.get("stop"),
                 payload.get("tp1"), payload.get("tp2"), json.dumps(payload),
                 payload.get("created_at") or now_utc().isoformat(), payload.get("expires_at")),
            )
            return cur.lastrowid if cur.rowcount else None
        except sqlite3.IntegrityError:
            return None

    def insert_prediction(self, pred: dict) -> int:
        cur = self.execute(
            """INSERT INTO predictions
               (symbol, kind, created_at, candle_time, probability, baseline, model_version,
                inputs_hash, payload)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (pred["symbol"], pred["kind"], pred["created_at"], pred["candle_time"],
             float(pred["probability"]), pred.get("baseline"), pred["model_version"],
             pred["inputs_hash"], json.dumps(pred.get("payload", {}))),
        )
        return int(cur.lastrowid)

    def resolve_prediction(self, pred_id: int, outcome: str, correct: int) -> None:
        self.execute(
            "UPDATE predictions SET outcome=?, resolved_at=?, correct=? WHERE id=?",
            (outcome, now_utc().isoformat(), correct, pred_id),
        )

    def get_setting(self, key: str, default: Any = None) -> Any:
        row = self.one("SELECT value FROM settings WHERE key=?", (key,))
        if not row:
            return default
        try:
            return json.loads(row["value"])
        except json.JSONDecodeError:
            return default

    def set_setting(self, key: str, value: Any) -> None:
        self.execute("INSERT OR REPLACE INTO settings(key, value) VALUES (?, ?)",
                     (key, json.dumps(value)))

    def log_alert(self, kind: str, message: str, payload: dict | None = None) -> None:
        self.execute("INSERT INTO alerts(created_at, kind, message, payload) VALUES (?,?,?,?)",
                     (now_utc().isoformat(), kind, message, json.dumps(payload or {})))

    def close(self) -> None:
        with self._lock:
            self.conn.close()
