"""Signal score 0-100. The score ranks signals; it never bypasses a filter."""
from __future__ import annotations

import pandas as pd

from backend.sessions import active_sessions
from backend.strategies.core import Signal


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def score_signal(
    sig: Signal,
    h1: pd.DataFrame,
    i: int,
    daily_bias: str,
    zones: list[dict],
    cfg: dict,
    candle_close_time,
) -> None:
    weights = cfg["strategy"]["score"]
    row = h1.iloc[i]
    atr_v = sig.atr
    direction = sig.direction
    breakdown: dict[str, int] = {}

    # 1. Higher-timeframe alignment (30).
    want = "Bullish" if direction == "BUY" else "Bearish"
    state_want = "TREND UP" if direction == "BUY" else "TREND DOWN"
    htf = 0
    if daily_bias == want:
        htf += 12
    if sig.meta.get("h4_state") == state_want or (sig.strategy == "C" and sig.meta.get("h4_state") == "RANGING"):
        htf += 18
    if sig.strategy == "C":
        # Range trades want a neutral higher timeframe.
        htf = 30 if daily_bias == "Neutral" or daily_bias == want else 18
    breakdown["htf_alignment"] = int(_clamp(htf, 0, weights["htf_alignment"]))

    # 2. Market state and trend strength (20).
    adx = float(row.get("adx", 0) or 0)
    if sig.strategy == "C":
        strength = _clamp((20 - adx) / 10, 0, 1)
    else:
        strength = _clamp((adx - 20) / 15, 0, 1)
    breakdown["market_state"] = int(round(strength * weights["market_state"]))

    # 3. Level quality (20): nearest zone with touches, minus opposing zone crowding.
    lq = 8
    price = sig.entry
    tol = 0.5 * atr_v
    for z in zones:
        near = z["low"] - tol <= price <= z["high"] + tol
        if near:
            lq = 20 if z["touches"] >= 3 else 15 if z["touches"] == 2 else 10
            break
    if sig.level is not None:
        lq = max(lq, 15)
    breakdown["level_quality"] = int(_clamp(lq, 0, weights["level_quality"]))

    # 4. Momentum (15).
    rsi = float(row.get("rsi", 50) or 50)
    hist = float(row.get("macd_hist", 0) or 0)
    if direction == "BUY":
        mom = _clamp((rsi - 50) / 25, 0, 1) * 8 + (4 if hist > 0 else 0) + (3 if row["close"] > row["ema20"] else 0)
    else:
        mom = _clamp((50 - rsi) / 25, 0, 1) * 8 + (4 if hist < 0 else 0) + (3 if row["close"] < row["ema20"] else 0)
    breakdown["momentum"] = int(_clamp(round(mom), 0, weights["momentum"]))

    # 5. Session and liquidity (15).
    sessions = active_sessions(candle_close_time)
    if sig.market == "crypto":
        sess = 12
    elif sig.market == "stocks":
        sess = 15
    elif "London" in sessions and "New York" in sessions:
        sess = 15
    elif "London" in sessions or "New York" in sessions:
        sess = 10
    elif sessions:
        sess = 5
    else:
        sess = 0
    breakdown["session_liquidity"] = int(_clamp(sess, 0, weights["session_liquidity"]))

    sig.score_breakdown = breakdown
    sig.score = int(sum(breakdown.values()))
