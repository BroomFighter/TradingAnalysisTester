"""Backtest metrics from a list of trades (R multiples and cash)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import numpy as np


@dataclass
class Trade:
    symbol: str
    strategy: str
    direction: str
    entry_time: datetime
    exit_time: datetime
    entry: float
    exit: float
    stop: float
    tp1: float | None
    tp2: float | None
    lots: float
    risk_cash: float
    pnl: float
    r_multiple: float
    exit_reason: str
    commission: float = 0.0
    spread_cost: float = 0.0
    swap: float = 0.0
    score: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol, "strategy": self.strategy, "direction": self.direction,
            "entry_time": self.entry_time.isoformat(), "exit_time": self.exit_time.isoformat(),
            "entry": self.entry, "exit": self.exit, "stop": self.stop,
            "tp1": self.tp1, "tp2": self.tp2, "lots": self.lots, "risk_cash": self.risk_cash,
            "pnl": round(self.pnl, 2), "r_multiple": round(self.r_multiple, 4),
            "exit_reason": self.exit_reason, "commission": round(self.commission, 2),
            "spread_cost": round(self.spread_cost, 2), "swap": round(self.swap, 2),
            "score": self.score,
            "end_of_data": "end of data" in str(self.exit_reason).lower(),
        }


def is_end_of_data(trade: Trade) -> bool:
    return "end of data" in str(trade.exit_reason).lower()


def bootstrap_mean_ci(values, resamples: int = 5000, seed: int = 7) -> dict:
    """Bootstrap 95% range for the mean R of single trades."""
    arr = np.asarray(list(values), dtype=float)
    n = len(arr)
    if n == 0:
        return {"mean": 0.0, "low": 0.0, "high": 0.0, "resamples": resamples}
    rng = np.random.default_rng(seed)
    means: list[np.ndarray] = []
    chunk = 500
    for start in range(0, resamples, chunk):
        k = min(chunk, resamples - start)
        idx = rng.integers(0, n, size=(k, n))
        means.append(arr[idx].mean(axis=1))
    all_means = np.concatenate(means)
    return {
        "mean": round(float(arr.mean()), 4),
        "low": round(float(np.percentile(all_means, 2.5)), 4),
        "high": round(float(np.percentile(all_means, 97.5)), 4),
        "resamples": int(resamples),
    }


@dataclass
class Stats:
    trades: int = 0
    win_rate: float = 0.0
    avg_win_r: float = 0.0
    avg_loss_r: float = 0.0
    expectancy_r: float = 0.0
    profit_factor: float = 0.0
    max_drawdown_r: float = 0.0
    longest_losing_streak: int = 0
    net_pnl: float = 0.0
    monthly: dict[str, float] = field(default_factory=dict)
    equity_curve: list[dict] = field(default_factory=list)
    break_even_probability: float | None = None
    break_even_note: str = ""
    analyzers: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "trades": self.trades, "win_rate": round(self.win_rate, 4),
            "avg_win_r": round(self.avg_win_r, 3), "avg_loss_r": round(self.avg_loss_r, 3),
            "expectancy_r": round(self.expectancy_r, 4), "profit_factor": round(self.profit_factor, 3),
            "max_drawdown_r": round(self.max_drawdown_r, 3),
            "longest_losing_streak": self.longest_losing_streak,
            "net_pnl": round(self.net_pnl, 2), "monthly": self.monthly,
            "equity_curve": self.equity_curve,
            "break_even_probability": (round(self.break_even_probability, 3)
                                       if self.break_even_probability is not None else None),
            "break_even_note": self.break_even_note,
            "analyzers": self.analyzers,
        }


def break_even(W: float, L: float) -> float | None:
    """L / (W + L). W and L are positive average net gain/loss in R."""
    if W <= 0 or L <= 0:
        return None
    return L / (W + L)


def compute_stats(trades: list[Trade], start_equity: float = 100_000.0) -> Stats:
    if not trades:
        return Stats()
    rs = np.array([t.r_multiple for t in trades], dtype=float)
    pnls = np.array([t.pnl for t in trades], dtype=float)
    wins = rs[rs > 0]
    losses = rs[rs <= 0]
    gross_win = float(pnls[pnls > 0].sum())
    gross_loss = float(-pnls[pnls < 0].sum())
    equity = start_equity
    peak = start_equity
    max_dd_r = 0.0
    peak_r = 0.0
    cum_r = 0.0
    curve = []
    for t in trades:
        equity += t.pnl
        cum_r += t.r_multiple
        peak_r = max(peak_r, cum_r)
        max_dd_r = max(max_dd_r, peak_r - cum_r)
        peak = max(peak, equity)
        curve.append({"time": t.exit_time.isoformat(), "equity": round(equity, 2),
                      "cum_r": round(cum_r, 3)})
    streak = worst = 0
    for r in rs:
        if r <= 0:
            streak += 1
            worst = max(worst, streak)
        else:
            streak = 0
    monthly: dict[str, float] = {}
    for t in trades:
        key = t.exit_time.strftime("%Y-%m")
        monthly[key] = round(monthly.get(key, 0.0) + t.pnl, 2)

    b = break_even(float(wins.mean()) if len(wins) else 0.0,
                   float(-losses.mean()) if len(losses) else 0.0)
    if b is None:
        note = ("No break-even probability can be quoted: winning trades average "
                f"{float(wins.mean()) if len(wins) else 0:.2f}R and losing trades average "
                f"{float(losses.mean()) if len(losses) else 0:.2f}R.")
    else:
        note = f"Break-even probability = L / (W + L) = {b:.3f}."
    from backend.backtest.analyzers import compute_analyzers

    return Stats(
        trades=len(trades),
        win_rate=float((rs > 0).mean()),
        avg_win_r=float(wins.mean()) if len(wins) else 0.0,
        avg_loss_r=float(losses.mean()) if len(losses) else 0.0,
        expectancy_r=float(rs.mean()),
        profit_factor=(gross_win / gross_loss) if gross_loss > 0 else float("inf") if gross_win > 0 else 0.0,
        max_drawdown_r=max_dd_r,
        longest_losing_streak=worst,
        net_pnl=float(pnls.sum()),
        monthly=monthly,
        equity_curve=curve,
        break_even_probability=b,
        break_even_note=note,
        analyzers=compute_analyzers(trades, curve, start_equity),
    )
