"""Per-instrument analysis page data, built only from computed values."""
from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from backend.indicators import (bias, daily_returns, previous_extremes, session_ranges,
                                support_resistance)
from backend.sessions import SESSIONS, market_hours_note
from backend.timeutil import DUBAI, now_utc
from backend.tradingview import WORKFLOW, chart_link


def symbol_analysis(services, symbol: str) -> dict:
    cfg = services.cfg
    spec = cfg.symbol(symbol)
    h1, h4, d1 = services.market.analysis_frames(symbol)
    if h1 is None or h1.empty or h4 is None or h4.empty:
        return {"symbol": symbol, "available": False,
                "note": "No closed candles stored yet. Check data health.",
                "health": services.market.health.get(symbol)}
    state = services.market.state(symbol)
    atr_h1 = float(h1["atr"].iloc[-1]) if pd.notna(h1["atr"].iloc[-1]) else None
    atr_h4 = float(h4["atr"].iloc[-1]) if pd.notna(h4["atr"].iloc[-1]) else None
    zones = support_resistance(h1, atr_h1 or 0.0, float(cfg.indicators["sr_cluster_atr"]))
    last_close = float(h1["close"].iloc[-1])
    levels = _levels(h1, last_close, atr_h1)
    quotes = services.market.quote(symbol) or {}
    correlations = _correlations(services, symbol)
    events = services.calendar.events_for(symbol, hours=48)
    biases = {
        "D1": bias(d1, atr_h4),
        "H4": bias(h4, atr_h4),
        "H1": bias(h1, atr_h1),
    }
    summary = _summary(symbol, state, biases, levels, last_close, atr_h1)
    invalidation = _invalidation(state, biases, levels)
    sessions = session_ranges(h1, SESSIONS)
    quality = services.market.registry.store.quality_report(symbol, "H1", spec)
    return {
        "symbol": symbol, "available": True, "description": spec.description,
        "market": spec.market, "last": quotes.get("last", last_close), "quote": quotes,
        "health": services.market.health.get(symbol),
        "state": state, "biases": biases, "levels": levels, "zones": zones,
        "sessions": sessions, "previous": previous_extremes(h1, h1["time"].iloc[-1]),
        "correlations": correlations, "events": events, "summary": summary,
        "invalidation": invalidation, "quality": quality,
        "atr_h1": atr_h1, "atr_h4": atr_h4,
        "signals": [s for s in services.signals.current if s["symbol"] == symbol],
        "tradingview": chart_link(spec, "H1"),
        "workflow": WORKFLOW,
        "time_dubai": now_utc().astimezone(DUBAI).strftime("%Y-%m-%d %H:%M"),
        "hours_note": market_hours_note(spec.market, now_utc()),
    }


def _levels(h1: pd.DataFrame, last: float, atr: float | None) -> list[dict]:
    out = []
    prev = previous_extremes(h1, h1["time"].iloc[-1])
    names = {"prev_day_high": "Previous day high", "prev_day_low": "Previous day low",
             "prev_week_high": "Previous week high", "prev_week_low": "Previous week low"}
    for key, label in names.items():
        if key in prev:
            price = prev[key]
            out.append({"name": label, "price": price,
                        "distance_atr": round((price - last) / atr, 2) if atr else None,
                        "side": "above" if price >= last else "below"})
    zones = support_resistance(h1, atr or 0.0)
    for i, z in enumerate(zones[:4]):
        out.append({"name": f"Zone {i + 1} ({'resistance' if z['mid'] > last else 'support'})",
                    "price": round(z["mid"], 5),
                    "distance_atr": round((z["mid"] - last) / atr, 2) if atr else None,
                    "side": "above" if z["mid"] >= last else "below",
                    "touches": z["touches"], "range": [z["low"], z["high"]]})
    return out


def _correlations(services, symbol: str) -> list[dict]:
    det = services.market.frames.get(symbol, {}).get("H1")
    if det is None or det.empty:
        return []
    base = daily_returns(det, 30)
    out = []
    for other in ("BTC", "SPY", "EURUSD", "XAUUSD", "US30"):
        if other == symbol:
            continue
        other_df = services.market.frames.get(other, {}).get("H1")
        if other_df is None or other_df.empty:
            continue
        other_ret = daily_returns(other_df, 30)
        joined = pd.concat([base, other_ret], axis=1, join="inner").dropna()
        if len(joined) < 10:
            continue
        corr = joined.iloc[:, 0].corr(joined.iloc[:, 1])
        if pd.notna(corr):
            out.append({"with": other, "correlation_30d": round(float(corr), 2),
                        "days": int(len(joined))})
        if len(out) >= 4:
            break
    return out


def _summary(symbol: str, state: dict, biases: dict, levels: list[dict], last: float,
             atr: float | None) -> str:
    d1 = biases["D1"].get("bias", "Unknown")
    h4 = biases["H4"].get("bias", "Unknown")
    h1 = biases["H1"].get("bias", "Unknown")
    nearest = min(levels, key=lambda l: abs(l["price"] - last)) if levels else None
    parts = [
        f"{symbol} last closed at {last:.5g}.",
        f"Market state is {state.get('state', 'UNKNOWN')}: {state.get('reason', '')}",
        f"Bias is {d1} on D1, {h4} on H4 and {h1} on H1.",
    ]
    if nearest:
        parts.append(f"The nearest key level is {nearest['name']} at {nearest['price']:.5g}, "
                     f"{nearest['distance_atr']} ATR away." if nearest.get("distance_atr") is not None
                     else f"The nearest key level is {nearest['name']} at {nearest['price']:.5g}.")
    if state.get("flags"):
        parts.append("Flags: " + "; ".join(state["flags"]) + ".")
    return " ".join(parts)


def _invalidation(state: dict, biases: dict, levels: list[dict]) -> str:
    if state.get("state") == "TREND UP":
        return ("A closed H4 candle back below EMA200, or EMA50 crossing below EMA200, "
                "would end the TREND UP state.")
    if state.get("state") == "TREND DOWN":
        return ("A closed H4 candle back above EMA200, or EMA50 crossing above EMA200, "
                "would end the TREND DOWN state.")
    if state.get("state") == "RANGING":
        return "H1 ADX rising above 20 would end the RANGING state."
    return "A clear H4 close beyond the nearest key level would resolve the mixed picture."
