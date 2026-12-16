"""Signal engine: detect, apply filters, score, and attach plain-English status."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import numpy as np
import pandas as pd

from backend.indicators import add_market_states, bias, support_resistance
from backend.sessions import active_sessions, in_session
from backend.strategies.core import detect_all, Signal
from backend.strategies.score import score_signal
from backend.timeutil import UTC


def _atr_ok(sig: Signal) -> bool:
    return sig.atr > 0


def apply_filters(
    sig: Signal,
    h1: pd.DataFrame,
    i: int,
    zones: list[dict],
    cfg: dict,
    *,
    quote_available: bool,
    spread: float | None,
    stale: bool,
    news_blocked: bool,
    calendar_available: bool,
    market: str,
    now: datetime | None = None,
) -> None:
    """Mark a signal BLOCKED or EXPIRED with reasons. Filters always win."""
    f = cfg["strategy"]["filters"]
    reasons: list[str] = []

    if stale:
        reasons.append("Data is STALE, so signals are suspended for this symbol.")
    if not _atr_ok(sig):
        reasons.append("ATR is not available, so risk cannot be sized.")
    if sig.atr and sig.atr > 0 and sig.r_distance and sig.r_distance > 3 * sig.atr:
        reasons.append(
            f"Stop distance {sig.r_distance:.5g} is wider than 3 ATR ({3 * sig.atr:.5g}); "
            "possible price spike, so the signal is blocked."
        )
    # Detect a price spike on the last closed candle.
    if len(h1) > 0:
        last = h1.iloc[i]
        try:
            bar_range = float(last["high"]) - float(last["low"])
            atr_v = float(h1["atr"].iloc[i]) if pd.notna(h1["atr"].iloc[i]) else 0.0
            if atr_v > 0 and bar_range > 3 * atr_v:
                reasons.append("Price spike detected on the last closed candle; signals are blocked.")
        except (KeyError, TypeError, ValueError):
            pass
    if news_blocked:
        reasons.append(
            f"A high-impact event is within {f['news_window_minutes']} minutes, so new entries are blocked."
        )
    if not calendar_available and market in {"forex", "metals", "energy", "indices"}:
        reasons.append("The economic calendar is unavailable, so FX, metals and indices are blocked by default.")
    if f.get("session_only", True) and market in {"forex", "metals", "energy", "indices"}:
        if not (in_session(sig.created_at or sig.candle_time, "London") or
                in_session(sig.created_at or sig.candle_time, "New York")):
            reasons.append("Outside the London and New York sessions, which are the only default FX windows.")
    if quote_available and spread is not None and sig.r_distance > 0:
        pct = 100 * spread / sig.r_distance
        if pct > float(f["max_spread_pct_of_stop"]):
            reasons.append(
                f"Spread {spread:.5g} is {pct:.1f}% of the stop distance, above the "
                f"{f['max_spread_pct_of_stop']}% limit."
            )
    if not quote_available:
        sig.status_reasons.append("Live quote unavailable; entry uses the last closed candle close.")
    if sig.strategy in {"A", "B"}:
        r = sig.r_distance
        for z in zones:
            if sig.direction == "BUY" and z["mid"] < sig.entry and z["high"] < sig.entry:
                if sig.entry - z["high"] < float(f["min_zone_distance_r"]) * r:
                    reasons.append(
                        f"Support zone {z['low']:.5g}-{z['high']:.5g} sits within 1.5R below the entry."
                    )
                    break
            if sig.direction == "SHORT" and z["mid"] > sig.entry and z["low"] > sig.entry:
                if z["low"] - sig.entry < float(f["min_zone_distance_r"]) * r:
                    reasons.append(
                        f"Resistance zone {z['low']:.5g}-{z['high']:.5g} sits within 1.5R above the entry."
                    )
                    break

    if reasons:
        sig.status = "BLOCKED"
        sig.status_reasons = reasons
    else:
        sig.status = "ACTIONABLE"
        sig.status_reasons = ["All symbol-level filters passed; the risk engine decides next."]


def scan_frames(
    symbol: str,
    market: str,
    h1: pd.DataFrame,
    h4: pd.DataFrame,
    d1: pd.DataFrame | None,
    cfg: dict,
    *,
    quote_available: bool = False,
    spread: float | None = None,
    stale: bool = False,
    news_blocked: bool = False,
    calendar_available: bool = True,
    now: datetime | None = None,
) -> list[Signal]:
    """Evaluate the latest closed H1 candle for all three strategies."""
    if h1 is None or h4 is None or len(h1) < 210 or len(h4) < 5:
        return []
    i = len(h1) - 1
    if "state" not in h4.columns or "state" not in h1.columns:
        h1, h4 = add_market_states(h1, h4)
    atr_v = float(h1["atr"].iloc[i]) if pd.notna(h1["atr"].iloc[i]) else 0.0
    zones = support_resistance(h1.iloc[: i + 1], atr_v, float(cfg["indicators"]["sr_cluster_atr"]))
    daily = d1 if d1 is not None and len(d1) > 0 else h4
    day_bias = bias(daily).get("bias", "Unknown")
    signals = detect_all(h1, h4, i, cfg, symbol, market, d1 if d1 is not None and len(d1) else None)
    for sig in signals:
        score_signal(sig, h1, i, day_bias, zones, cfg, sig.created_at or sig.candle_time)
        apply_filters(
            sig, h1, i, zones, cfg,
            quote_available=quote_available, spread=spread, stale=stale,
            news_blocked=news_blocked, calendar_available=calendar_available,
            market=market, now=now,
        )
    signals.sort(key=lambda s: s.score, reverse=True)
    return signals


def expiry_passed(sig: Signal, now: datetime) -> bool:
    return bool(sig.expires_at and now >= sig.expires_at)
