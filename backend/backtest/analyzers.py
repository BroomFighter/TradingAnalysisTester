"""Backtest analyzers, modelled on the backtrader analyzer names.

All values come from closed trades only. Ratios are annualised from the daily
equity curve with 252 trading days and a zero risk-free rate. Undefined values
(for example a ratio with no losing days) are returned as None, never guessed.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

import numpy as np

NOTE = ("Ratios use closed trades only. Sharpe and Sortino are annualised from the daily "
        "equity curve with 252 trading days and a zero risk-free rate. "
        "SQN = sqrt(trades) x mean(R) / standard deviation(R). "
        "None means the sample is too small or has no losing days to divide by.")


def _round(value: float | None, digits: int = 3) -> float | None:
    if value is None or not np.isfinite(value):
        return None
    return round(float(value), digits)


def compute_analyzers(
    trades: list[Any],
    equity_curve: list[dict],
    start_equity: float = 100_000.0,
) -> dict:
    """Return backtrader-style analyzer values for a list of closed trades."""
    empty = {
        "sqn": None, "sharpe": None, "sortino": None, "calmar": None,
        "cagr_pct": None, "max_drawdown_pct": None, "max_drawdown_cash": None,
        "recovery_factor": None, "drawdown_trades": None,
        "longest_winning_streak": None, "best_trade_r": None, "worst_trade_r": None,
        "note": NOTE,
    }
    if not trades:
        return empty

    rs = np.array([float(t.r_multiple) for t in trades], dtype=float)
    n = len(rs)
    mean_r = float(rs.mean())
    std_r = float(rs.std(ddof=1)) if n > 1 else 0.0
    sqn = (np.sqrt(n) * mean_r / std_r) if std_r > 0 else None

    # Daily equity series, using the last equity value of each day.
    daily: dict[str, float] = {}
    for point in equity_curve:
        day = str(point.get("time", ""))[:10]
        if day:
            daily[day] = float(point["equity"])
    end_equity = float(equity_curve[-1]["equity"]) if equity_curve else start_equity
    sharpe = sortino = None
    if len(daily) >= 2:
        ordered = [start_equity] + [daily[k] for k in sorted(daily)]
        rets = np.diff(ordered) / np.array(ordered[:-1], dtype=float)
        rets = rets[np.isfinite(rets)]
        if len(rets) >= 2 and rets.std(ddof=1) > 0:
            sharpe = rets.mean() / rets.std(ddof=1) * np.sqrt(252)
        if len(rets) >= 1:
            downside = float(np.sqrt(np.mean(np.minimum(rets, 0.0) ** 2)))
            if downside > 0:
                sortino = rets.mean() / downside * np.sqrt(252)

    # Drawdown in cash and percent, plus the longest gap below a peak.
    peak = start_equity
    max_dd_cash = 0.0
    max_dd_pct = 0.0
    streak = 0
    longest_dd_trades = 0
    for point in equity_curve:
        eq = float(point["equity"])
        if eq >= peak:
            peak = eq
            streak = 0
        else:
            streak += 1
            longest_dd_trades = max(longest_dd_trades, streak)
            max_dd_cash = max(max_dd_cash, peak - eq)
            max_dd_pct = max(max_dd_pct, (peak - eq) / peak if peak > 0 else 0.0)

    first_entry: datetime = trades[0].entry_time
    last_exit: datetime = max(t.exit_time for t in trades)
    years = (last_exit - first_entry).days / 365.25
    cagr = None
    if years > 0 and start_equity > 0 and end_equity > 0:
        cagr = ((end_equity / start_equity) ** (1 / years) - 1) * 100
    calmar = (cagr / max_dd_pct) if (cagr is not None and max_dd_pct > 0) else None
    net_pnl = end_equity - start_equity
    recovery = (net_pnl / max_dd_cash) if max_dd_cash > 0 else None

    win_streak = cur = 0
    for r in rs:
        if r > 0:
            cur += 1
            win_streak = max(win_streak, cur)
        else:
            cur = 0

    return {
        "sqn": _round(sqn, 2),
        "sharpe": _round(sharpe, 2),
        "sortino": _round(sortino, 2),
        "calmar": _round(calmar, 2),
        "cagr_pct": _round(cagr, 2),
        "max_drawdown_pct": _round(100 * max_dd_pct, 2),
        "max_drawdown_cash": _round(max_dd_cash, 2),
        "recovery_factor": _round(recovery, 2),
        "drawdown_trades": int(longest_dd_trades),
        "longest_winning_streak": int(win_streak),
        "best_trade_r": _round(float(rs.max()), 2),
        "worst_trade_r": _round(float(rs.min()), 2),
        "note": NOTE,
    }
