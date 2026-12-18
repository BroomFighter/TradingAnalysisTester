"""Plain-English sentences for the journal, cards and logs.

The goal is that a beginner can read what happened and why.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Optional

from .clock import to_ny
from .models import D, Signal

LINE_LABELS = {"ema9": "EMA9", "ema21": "EMA21", "ema50": "EMA50", "vwap": "IEX_VWAP"}


def _money(value: Decimal) -> str:
    return f"${D(value):,.2f}"


def _pct(value: Decimal) -> str:
    return f"{D(value) * 100:.2f}%"


def _line_text(values: dict) -> str:
    return (
        f"EMA9 {D(values['ema9']).quantize(Decimal('0.01'))}, "
        f"EMA21 {D(values['ema21']).quantize(Decimal('0.01'))}, "
        f"EMA50 {D(values['ema50']).quantize(Decimal('0.01'))}, "
        f"IEX_VWAP {D(values['vwap']).quantize(Decimal('0.01'))}"
    )


def explain_entry(signal: Signal, qty: int, contract_symbol: str) -> str:
    """Example: At 10:32 ET the bar closed above all four lines. The previous bar was not above them."""
    ny = to_ny(signal.timestamp)
    time_text = f"{ny:%H:%M} ET"
    side = "above" if signal.direction == "CALL" else "below"
    verb = "cross up" if signal.direction == "CALL" else "cross down"
    plural = "calls" if signal.direction == "CALL" else "puts"
    lines = _line_text(signal.indicators)
    previous = signal.detail.get("previous_indicators") or signal.indicators
    below_lines = [LINE_LABELS[k] for k in ("ema9", "ema21", "ema50", "vwap") if signal.previous_close < D(previous[k])]
    above_lines = [LINE_LABELS[k] for k in ("ema9", "ema21", "ema50", "vwap") if signal.previous_close > D(previous[k])]
    if signal.direction == "CALL":
        if len(below_lines) == 4:
            prev_text = "was below all four lines"
        else:
            prev_text = "was not above all four lines"
    else:
        if len(above_lines) == 4:
            prev_text = "was above all four lines"
        else:
            prev_text = "was not below all four lines"
    qqq_word = "QQQ" if signal.bar.symbol == "QQQ" else signal.bar.symbol
    return (
        f"At {time_text} the 1-minute {qqq_word} bar closed at {D(signal.close).quantize(Decimal('0.01'))}, "
        f"{side} all four lines ({lines}). The previous bar closed at "
        f"{D(signal.previous_close).quantize(Decimal('0.01'))}, {prev_text}, so this is a fresh {verb}. "
        f"We bought {qty} {plural} ({contract_symbol})."
    )


def explain_exit(
    reason: str,
    fill_price: Decimal,
    pnl_dollars: Decimal,
    pnl_pct: Decimal,
    r_multiple: Decimal,
    *,
    entry_price: Optional[Decimal] = None,
    peak: Optional[Decimal] = None,
    stop: Optional[Decimal] = None,
    qty: int = 0,
    hours_minutes: Optional[str] = None,
    note: Optional[str] = None,
) -> str:
    fill = _money(fill_price)
    pnl = _money(pnl_dollars)
    pct = _pct(pnl_pct)
    r_text = f"{D(r_multiple):.2f}R"
    result_word = "gain" if pnl_dollars >= 0 else "loss"
    held = f" after {hours_minutes}" if hours_minutes else ""
    size = f" {qty} contract(s)" if qty else ""

    if reason == "STOP_INITIAL":
        return f"The option mid fell to the initial stop at {_money(stop or fill)}, so we sold{size} at {fill}{held}. Result: a {result_word} of {pnl} ({pct}, {r_text})."
    if reason == "PROFIT_LOCK":
        return (
            f"The trade reached a peak of {_money(peak or fill)}. The profit lock had moved the stop to "
            f"{_money(stop or fill)}. The mid touched the stop, so we sold{size} at {fill}{held} and kept a "
            f"{result_word} of {pnl} ({pct}, {r_text})."
        )
    if reason == "TRAILING":
        return (
            f"The trade peaked at {_money(peak or fill)}. The trailing stop had moved up to {_money(stop or fill)}. "
            f"The mid touched the stop, so we sold{size} at {fill}{held}. Result: a {result_word} of {pnl} ({pct}, {r_text})."
        )
    if reason == "BROKER_STOP":
        return f"The broker-side protective stop filled at {fill}{held}. This was the one and only exit. Result: a {result_word} of {pnl} ({pct}, {r_text})."
    if reason == "DATA_STALE":
        return f"No valid option quote arrived for the stale-quote limit. We closed the position with a market order at {fill}{held}. Result: a {result_word} of {pnl} ({pct}, {r_text})."
    if reason == "TIME_STOP":
        return f"The trade was held longer than the maximum hold time. We sold{size} at {fill}{held}. Result: a {result_word} of {pnl} ({pct}, {r_text})."
    if reason == "OPPOSITE_SIGNAL":
        return f"A closed QQQ bar crossed all four lines the other way. We sold{size} at {fill}{held}. Result: a {result_word} of {pnl} ({pct}, {r_text}). No same-bar reversal was taken."
    if reason == "END_OF_DAY":
        return f"The session flatten time arrived. We sold{size} at {fill}{held} so the bot does not hold the option into the close or expiry. Result: a {result_word} of {pnl} ({pct}, {r_text})."
    if reason == "DAILY_LOSS_LIMIT":
        return f"The daily loss limit was reached. We closed everything for the day at {fill}{held}. Result: a {result_word} of {pnl} ({pct}, {r_text}). New entries stay blocked until the next session."
    if reason == "KILL_SWITCH":
        return f"The STOP file or flatten command asked the bot to close everything. We sold{size} at {fill}{held}. Result: a {result_word} of {pnl} ({pct}, {r_text}). Entries are paused."
    if reason == "BROKER_STOP_UNAVAILABLE":
        return f"The broker rejected the protective stop and the settings require a broker stop. We closed the position at once at {fill}{held}. Result: a {result_word} of {pnl} ({pct}, {r_text})."
    if reason == "RECONCILED":
        return f"On reconciliation, the database and the broker did not match. The trade was closed as RECONCILED at {fill}{held}. Result: a {result_word} of {pnl} ({pct}, {r_text}). {note or ''}".strip()
    return f"The trade closed for reason {reason} at {fill}{held}. Result: a {result_word} of {pnl} ({pct}, {r_text})."


def format_duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    minutes, sec = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes}m"
    if minutes:
        return f"{minutes}m {sec}s"
    return f"{sec}s"
