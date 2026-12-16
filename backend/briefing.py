"""Morning briefing at 08:00 Dubai time, built only from computed values."""
from __future__ import annotations

from typing import Any

from backend.timeutil import DUBAI, now_utc


async def build_briefing(services) -> dict:
    items = []
    for symbol in services.cfg.symbols:
        health = services.market.health.get(symbol, {})
        state = services.market.state(symbol)
        quote = services.market.quote(symbol)
        sigs = [s for s in services.signals.current if s["symbol"] == symbol]
        items.append({
            "symbol": symbol,
            "status": health.get("status", "UNKNOWN"),
            "state": state.get("state", "UNKNOWN"),
            "last": (quote or {}).get("last"),
            "signals": [{"direction": s["direction"], "strategy": s["strategy_name"],
                         "score": s["score"], "status": s["status"]} for s in sigs],
            "flags": state.get("flags", []),
        })
    events = services.calendar.upcoming(hours=18, impact="High")
    risk = services.risk_snapshot()
    return {
        "generated_at": now_utc().isoformat(),
        "dubai_time": now_utc().astimezone(DUBAI).strftime("%A %d %B %Y %H:%M"),
        "markets": items,
        "high_impact_events": events,
        "risk": {"headroom": risk["headroom"], "lockout": risk["lockout"],
                 "trades_today": risk["account"]["trades_today"],
                 "target_progress_pct": risk["target"]["progress_pct"]},
        "note": "This briefing only repeats computed values. It is not advice and promises nothing.",
    }
