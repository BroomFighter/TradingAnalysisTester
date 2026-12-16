"""Today page: one plain status, money at risk today and the next step."""
from __future__ import annotations


def build_today(*, risk: dict, signals: list[dict], events: list[dict],
                no_trade: dict, checklist: list[dict], now_dubai: str) -> dict:
    """Build the home-screen summary in plain English."""
    account = risk.get("account") or {}
    limits = risk.get("limits") or {}
    initial = float(account.get("initial") or account.get("initial_balance") or 100_000.0)
    headroom = float(risk.get("headroom") or 0.0)
    can_lose_today = max(0.0, headroom)
    risk_pct = float(limits.get("risk_pct_per_trade") or 0.5)
    one_r_money = initial * risk_pct / 100.0
    trades_today = int(account.get("trades_today") or risk.get("account_trades_today") or 0)
    loss_streak = int(account.get("loss_streak") or risk.get("account_loss_streak") or 0)
    max_trades = int(limits.get("trades_per_day") or 5)
    max_streak = int(limits.get("loss_streak") or 3)
    actionable = [s for s in (signals or []) if s.get("status") == "ACTIONABLE"]

    if risk.get("lockout") or can_lose_today <= 0:
        status = "STOP FOR TODAY"
        reason = ("Your equity is at the safety floor. Do not open new trades today. "
                  "Wait for the daily reset.")
        next_step = "Stop for today. Do not open new trades. Come back after the daily reset."
    elif trades_today >= max_trades:
        status = "STOP FOR TODAY"
        reason = (f"You already took {trades_today} trades today, which is the daily limit "
                  f"of {max_trades}.")
        next_step = "Stop for today. The limit resets at the next daily reset."
    elif loss_streak >= max_streak:
        status = "STOP FOR TODAY"
        reason = f"You have {loss_streak} losses in a row today, which is the daily limit."
        next_step = "Stop for today. Do not try to win the money back."
    elif actionable:
        status = "TRADE ALLOWED"
        reason = (f"{len(actionable)} signal(s) passed every check, including the validation "
                  "gate. Risk rules still apply.")
        first = actionable[0]
        next_step = (f"Open {first.get('symbol', 'the signal')} and check the plan. Place it on "
                     "TradingView paper, then log the fill here.")
    else:
        status = "WAIT"
        reason = ("No signal passed every check right now. Waiting is a normal result and "
                  "protects your account.")
        next_step = "Do nothing now. Check the Signals page after the next closed H1 candle."

    feed: list[dict] = []
    for symbol, note in list((no_trade or {}).items())[:6]:
        text = note if isinstance(note, str) else str((note or {}).get("reason") or "")
        if text:
            feed.append({"time": now_dubai, "text": f"{symbol}: {text}"})
    for sig in (signals or [])[:6]:
        if sig.get("status") == "BLOCKED":
            reasons = sig.get("status_reasons") or ["A risk rule blocked this signal."]
            feed.append({"time": now_dubai,
                         "text": f"{sig.get('symbol')}: signal blocked. {reasons[0]}"})
    if not actionable:
        feed.append({"time": now_dubai,
                     "text": "No trade was suggested because no setup passed every rule."})
    feed.append({"time": now_dubai,
                 "text": f"You can still lose about ${can_lose_today:,.2f} today before the "
                         "safety floor stops you."})

    return {
        "status": status,
        "reason": reason,
        "next_step": next_step,
        "can_lose_today": round(can_lose_today, 2),
        "account_size": initial,
        "one_r_money": round(one_r_money, 2),
        "signals": (signals or [])[:3],
        "next_big_news": (events or [None])[0] if events else None,
        "checklist": checklist or [],
        "feed": feed[:12],
        "now_dubai": now_dubai,
    }
