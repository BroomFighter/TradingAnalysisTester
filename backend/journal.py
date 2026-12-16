"""Trade journal: plan, result, notes, rule adherence, CSV export."""
from __future__ import annotations

import csv
import io
from typing import Any

from backend.db import Database
from backend.timeutil import now_utc


def add_entry(db: Database, entry: dict) -> int:
    for field in ("symbol", "direction", "strategy"):
        if not entry.get(field):
            raise ValueError(f"journal entry needs {field}")
    cur = db.execute(
        """INSERT INTO journal
           (paper_trade_id, symbol, direction, strategy, planned_entry, planned_stop,
            planned_targets, result_r, followed_rules, notes, created_at, venue)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (entry.get("paper_trade_id"), entry["symbol"], entry["direction"], entry["strategy"],
         entry.get("planned_entry"), entry.get("planned_stop"),
         str(entry.get("planned_targets", "")), entry.get("result_r"),
         1 if entry.get("followed_rules") else 0, entry.get("notes", ""),
         now_utc().isoformat(), entry.get("venue", "propdesk")),
    )
    return int(cur.lastrowid)


def list_entries(db: Database, limit: int = 200) -> list[dict]:
    return db.query("SELECT * FROM journal ORDER BY id DESC LIMIT ?", (limit,))


def update_notes(db: Database, entry_id: int, notes: str) -> None:
    db.execute("UPDATE journal SET notes=? WHERE id=?", (notes, entry_id))


def export_csv(db: Database) -> str:
    rows = db.query("SELECT * FROM journal ORDER BY id")
    buf = io.StringIO()
    if not rows:
        return "symbol,direction,strategy,planned_entry,planned_stop,result_r,followed_rules,notes\n"
    writer = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    return buf.getvalue()
