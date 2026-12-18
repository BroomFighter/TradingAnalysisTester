"""Paper vs backtest scoreboard, grouped by symbol and by ISO week."""
from __future__ import annotations

import re
from typing import Any

import pandas as pd

from backend.timeutil import now_utc


def _week_key(value: Any) -> str | None:
    if not value:
        return None
    try:
        ts = pd.Timestamp(value)
        if ts.tzinfo is None:
            ts = ts.tz_localize("UTC")
        iso = ts.isocalendar()
        return f"{int(iso.year)}-W{int(iso.week):02d}"
    except Exception:  # noqa: BLE001
        return None


def _planned_from_notes(notes: str | None) -> float | None:
    text = str(notes or "")
    match = re.search(r"Signal entry\s+([0-9]+(?:\.[0-9]+)?)", text)
    if not match:
        return None
    try:
        return float(match.group(1))
    except ValueError:
        return None


def _aggregate(rows: list[dict]) -> dict:
    n = len(rows)
    if not n:
        return {"trades": 0, "paper_trades": 0, "avg_r": None, "win_rate": None,
                "costs": 0.0, "pnl": 0.0, "avg_fill_diff_r": None}
    rs = [float(r.get("r_multiple") or 0.0) for r in rows]
    diffs = [float(r["fill_diff_r"]) for r in rows if r.get("fill_diff_r") is not None]
    return {
        "trades": n,
        "paper_trades": n,
        "avg_r": round(sum(rs) / n, 4),
        "win_rate": round(sum(1 for r in rs if r > 0) / n, 4),
        "costs": round(sum(float(r.get("costs") or 0.0) for r in rows), 2),
        "pnl": round(sum(float(r.get("pnl") or 0.0) for r in rows), 2),
        "avg_fill_diff_r": round(sum(diffs) / len(diffs), 4) if diffs else None,
    }


def _backtest_snapshot(db, symbol: str, current_hash: str | None) -> dict:
    saved = db.get_setting(f"validation:{symbol}") or {}
    bt = db.get_setting(f"backtest:{symbol}") or {}
    oos = bt.get("out_of_sample") or {}
    stored_hash = (saved.get("strategy_settings_hash")
                   or (saved.get("evidence") or {}).get("strategy_settings_hash"))
    stale = bool(saved and current_hash and stored_hash != current_hash)
    compact = db.get_setting(f"validation_trades:{symbol}") or []
    clean = [t for t in compact if not t.get("end_of_data")]
    win_rate = oos.get("win_rate")
    if win_rate is None and clean:
        win_rate = sum(1 for t in clean if float(t.get("r_multiple") or 0) > 0) / len(clean)
    trades = saved.get("out_of_sample_trades")
    if trades is None:
        trades = oos.get("trades")
    expectancy = saved.get("expectancy_r")
    if expectancy is None:
        expectancy = oos.get("expectancy_r")
    pf = saved.get("profit_factor")
    if pf is None:
        pf = oos.get("profit_factor")
    return {
        "status": "NO GATE RUN" if (not saved or stale) else saved.get("status", "NO GATE RUN"),
        "out_of_sample_trades": trades,
        "expectancy_r": expectancy,
        "profit_factor": pf,
        "win_rate": win_rate,
        "bootstrap": saved.get("bootstrap"),
        "settings_changed": stale,
    }


def build_scoreboard(cfg, db, symbols: list[str] | None = None) -> dict:
    """Compare closed paper trades with the saved out-of-sample backtest."""
    from backend.config import strategy_settings_hash

    names = [s.upper() for s in (symbols or cfg.symbols)]
    current_hash = strategy_settings_hash(cfg)
    raw = db.query("SELECT * FROM paper_trades WHERE status='CLOSED' ORDER BY id ASC")
    rows: list[dict] = []
    for t in raw:
        planned = t.get("planned_entry")
        if planned is None:
            planned = _planned_from_notes(t.get("notes"))
        if planned is None:
            planned = t.get("entry")
        planned = float(planned) if planned is not None else None
        actual = float(t.get("entry")) if t.get("entry") is not None else None
        stop = float(t.get("stop")) if t.get("stop") is not None else None
        diff = (actual - planned) if (actual is not None and planned is not None) else 0.0
        risk_dist = abs(planned - stop) if (planned is not None and stop is not None) else 0.0
        diff_r = (diff / risk_dist) if risk_dist > 0 else None
        rows.append({
            "id": t.get("id"), "symbol": str(t.get("symbol") or "").upper(),
            "strategy": t.get("strategy"), "direction": t.get("direction"),
            "opened_at": t.get("opened_at"), "closed_at": t.get("closed_at"),
            "planned_entry": planned, "actual_entry": actual,
            "fill_diff": round(diff, 8) if actual is not None and planned is not None else None,
            "fill_diff_r": round(diff_r, 4) if diff_r is not None else None,
            "r_multiple": float(t.get("r_multiple") or 0.0),
            "pnl": float(t.get("pnl") or 0.0),
            "costs": float(t.get("cost_total") or 0.0),
            "week": _week_key(t.get("closed_at")),
        })

    by_symbol: list[dict] = []
    for symbol in names:
        paper_rows = [r for r in rows if r["symbol"] == symbol]
        bt = _backtest_snapshot(db, symbol, current_hash)
        paper_agg = _aggregate(paper_rows)
        delta = None
        if (paper_agg["avg_r"] is not None
                and isinstance(bt.get("expectancy_r"), (int, float))):
            delta = round(paper_agg["avg_r"] - float(bt["expectancy_r"]), 4)
        by_symbol.append({
            "symbol": symbol, "paper": paper_agg, "backtest": bt,
            "avg_r_difference": delta,
        })

    weeks: dict[str, list[dict]] = {}
    for r in rows:
        if r["week"]:
            weeks.setdefault(r["week"], []).append(r)
    weekly = []
    for week in sorted(weeks):
        agg = _aggregate(weeks[week])
        weekly.append({"week": week, **agg})
    updated_week = weekly[-1]["week"] if weekly else _week_key(now_utc())

    closes = [r.get("closed_at") for r in rows if r.get("closed_at")]
    return {
        "generated_at": now_utc().isoformat(),
        "updated_week": updated_week,
        "week_start_note": ("Weekly rows group closed paper trades by ISO week "
                            "(Monday to Sunday)."),
        "symbols": by_symbol,
        "fills": rows,
        "weekly": weekly,
        "totals": _aggregate(rows),
        "note": ("Paper vs backtest: planned entry is the signal entry; actual entry is the "
                 "logged fill. Backtest numbers are the saved out-of-sample gate run. "
                 "The scoreboard refreshes weekly by ISO week and on every request."),
    }
