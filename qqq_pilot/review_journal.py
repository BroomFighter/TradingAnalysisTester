#!/usr/bin/env python3
"""Offline review of QQQ Pilot journal data.

Reads the local SQLite journal only. It does not use the network and does not
trade. Use it to study past paper trades before changing config.yaml.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from collections import Counter
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

HORIZONS = (5, 15, 30, 60)

# Pre-registered relative-volume filter test (RESEARCH.md section 3d).
FILTER_THRESHOLD = Decimal("1.00")
EARLY_START = date(2026, 12, 18)
EARLY_END = date(2027, 1, 19)
LATER_START = date(2027, 1, 20)
PERIODS = (
    ("Early", f"{EARLY_START} to {EARLY_END}"),
    ("Later", f"{LATER_START} onward"),
)
MIN_SIGNALS_60 = 15
MIN_CLOSED_TRADES = 5


def money(value) -> Decimal:
    if value is None:
        return Decimal("0")
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return Decimal("0")


def parse_ts(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def parse_volume_ratio(detail_json):
    """Read volume_ratio_20 from saved signal detail. Missing values stay None."""
    if not detail_json:
        return None
    try:
        payload = json.loads(detail_json) if isinstance(detail_json, str) else detail_json
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    detail = payload.get("detail")
    candidates = []
    if isinstance(detail, dict):
        candidates.append(detail.get("volume_ratio_20"))
    candidates.append(payload.get("volume_ratio_20"))
    for raw in candidates:
        if raw is None or raw == "":
            continue
        try:
            return Decimal(str(raw))
        except (InvalidOperation, ValueError):
            return None
    return None


def period_for_session(session_date):
    """Map a New York session date to the fixed early or later test period."""
    try:
        session = date.fromisoformat(str(session_date)[:10])
    except (TypeError, ValueError):
        return None
    if EARLY_START <= session <= EARLY_END:
        return "Early"
    if session >= LATER_START:
        return "Later"
    return None


def filter_group(ratio):
    """Pass needs a saved ratio at or above the threshold. Missing fails."""
    if ratio is not None and ratio >= FILTER_THRESHOLD:
        return "pass"
    return "fail"


def signal_outcomes(conn, signals, horizons=HORIZONS):
    """Average forward QQQ move in the signal direction and against it."""
    rows = []
    for signal in signals:
        signal_ts = parse_ts(signal.get("ts"))
        close = money(signal.get("close"))
        if signal_ts is None or close <= 0:
            continue
        direction = str(signal.get("direction", "")).upper()
        for minutes in horizons:
            end_ts = signal_ts + timedelta(minutes=minutes)
            bars = conn.execute(
                "SELECT ts, high, low FROM market_bars WHERE session_date=? AND ts > ? AND ts <= ? ORDER BY ts",
                (signal.get("session_date"), signal.get("ts"), end_ts.isoformat()),
            ).fetchall()
            if not bars:
                continue
            highest = max(money(bar["high"]) for bar in bars)
            lowest = min(money(bar["low"]) for bar in bars)
            if direction == "CALL":
                favorable = highest - close
                adverse = close - lowest
            else:
                favorable = close - lowest
                adverse = highest - close
            rows.append((minutes, favorable / close, adverse / close))
    return rows


def outcome_summary(conn, signals):
    """Return horizon -> (samples, avg favorable, avg adverse)."""
    outcomes = signal_outcomes(conn, signals)
    summary = {}
    for minutes in HORIZONS:
        subset = [row for row in outcomes if row[0] == minutes]
        if not subset:
            continue
        avg_fav = sum(row[1] for row in subset) / Decimal(len(subset))
        avg_adv = sum(row[2] for row in subset) / Decimal(len(subset))
        summary[minutes] = (len(subset), avg_fav, avg_adv)
    return summary


def closed_trade_stats(trades):
    """Summarize closed paper trades with P&L."""
    closed = [trade for trade in trades if trade.get("status") == "CLOSED" and trade.get("pnl") is not None]
    pnls = [money(trade["pnl"]) for trade in closed]
    wins = [value for value in pnls if value > 0]
    losses = [value for value in pnls if value < 0]
    total = sum(pnls, Decimal("0"))
    stats = {
        "count": len(pnls),
        "wins": len(wins),
        "losses": len(losses),
        "total": total,
        "average": total / Decimal(len(pnls)) if pnls else Decimal("0"),
        "best": max(pnls) if pnls else Decimal("0"),
        "worst": min(pnls) if pnls else Decimal("0"),
        "profit_factor": None,
        "max_drawdown": Decimal("0"),
    }
    if losses:
        stats["profit_factor"] = sum(wins, Decimal("0")) / abs(sum(losses, Decimal("0")))
    cumulative = Decimal("0")
    peak = Decimal("0")
    max_drawdown = Decimal("0")
    for value in pnls:
        cumulative += value
        if cumulative > peak:
            peak = cumulative
        drawdown = peak - cumulative
        if drawdown > max_drawdown:
            max_drawdown = drawdown
    stats["max_drawdown"] = max_drawdown
    return stats


def filter_comparison_lines(conn, signals, trades):
    """Build the read-only pass/fail comparison for the fixed periods."""
    lines = [
        "Relative-volume filter comparison (pre-registered, read-only)",
        f"  Pass: volume_ratio_20 >= {FILTER_THRESHOLD}; fail: below {FILTER_THRESHOLD} or missing",
        f"  Early period: {EARLY_START} to {EARLY_END}",
        f"  Later period: {LATER_START} onward",
    ]

    grouped = {
        period: {"pass": [], "fail": [], "missing": 0}
        for period, _ in PERIODS
    }
    outside = 0
    for signal in signals:
        period = period_for_session(signal.get("session_date"))
        if period is None:
            outside += 1
            continue
        ratio = parse_volume_ratio(signal.get("detail_json"))
        group = filter_group(ratio)
        grouped[period][group].append(signal)
        if group == "fail" and ratio is None:
            grouped[period]["missing"] += 1

    if outside:
        lines.append(f"  Signals outside fixed periods: {outside} (not compared)")

    signal_map = {signal.get("id"): signal for signal in signals}
    unlinked = [
        trade for trade in trades
        if trade.get("status") == "CLOSED" and trade.get("signal_id") not in signal_map
    ]
    if unlinked:
        lines.append(f"  Closed trades with no linked signal: {len(unlinked)} (not compared)")

    for period, label in PERIODS:
        lines.append("")
        lines.append(f"{period} period ({label})")
        period_total = len(grouped[period]["pass"]) + len(grouped[period]["fail"])
        if period_total == 0:
            lines.append("  No signals in this period.")
            continue
        for group, group_name in (("pass", "Pass (>= 1.00)"), ("fail", "Fail (< 1.00 or missing)")):
            subset = grouped[period][group]
            suffix = f"; missing ratio: {grouped[period]['missing']}" if group == "fail" else ""
            lines.append(f"  {group_name}: signals={len(subset)}{suffix}")
            summary = outcome_summary(conn, subset)
            if not summary:
                lines.append("    No saved bars for forward outcomes.")
            else:
                lines.append("    Horizon   Samples   Avg move with signal   Avg move against signal")
                for minutes in HORIZONS:
                    if minutes not in summary:
                        continue
                    samples, avg_fav, avg_adv = summary[minutes]
                    lines.append(
                        f"    {minutes:>3} min   {samples:>7}   {avg_fav * 100:>20.3f}%   {avg_adv * 100:>25.3f}%"
                    )

            ids = {signal.get("id") for signal in subset}
            group_trades = [trade for trade in trades if trade.get("signal_id") in ids]
            stats = closed_trade_stats(group_trades)
            if stats["count"] == 0:
                lines.append("    Closed trades: none")
            else:
                win_rate = Decimal(stats["wins"]) / Decimal(stats["count"]) * Decimal("100")
                profit_factor = (
                    f"{stats['profit_factor']:.2f}"
                    if stats["profit_factor"] is not None
                    else "n/a (no losses)"
                )
                lines.append(
                    f"    Closed trades: {stats['count']}; win rate {win_rate:.1f}%; "
                    f"avg P&L ${stats['average']:.2f}; total P&L ${stats['total']:.2f}; "
                    f"profit factor {profit_factor}; max drawdown ${stats['max_drawdown']:.2f}; "
                    f"worst trade ${stats['worst']:.2f}"
                )
            signal_60 = outcome_summary(conn, subset).get(60, (0,))[0]
            met = signal_60 >= MIN_SIGNALS_60 and stats["count"] >= MIN_CLOSED_TRADES
            lines.append(
                f"    Minimum data: 60-min signal outcomes={signal_60} (need {MIN_SIGNALS_60}); "
                f"closed trades={stats['count']} (need {MIN_CLOSED_TRADES}) -> "
                f"{'met' if met else 'not met'}"
            )
    return lines


def main() -> int:
    db_path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("runtime/qqq_pilot.db")
    if not db_path.exists():
        print(f"Journal not found: {db_path}")
        print("Run the bot first, or pass a database path: python review_journal.py path/to/qqq_pilot.db")
        return 1

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        trades = [dict(row) for row in conn.execute("SELECT * FROM trades ORDER BY id")]
        signals = [dict(row) for row in conn.execute("SELECT * FROM signals ORDER BY id")]
        daily = [dict(row) for row in conn.execute("SELECT * FROM daily_stats ORDER BY session_date")]
        try:
            outcomes = signal_outcomes(conn, signals)
        except sqlite3.OperationalError:
            outcomes = []
        lines = filter_comparison_lines(conn, signals, trades)
    finally:
        conn.close()

    print("QQQ Pilot journal review (offline, paper data only)")
    print(f"Database: {db_path}")
    print()

    print("Trades")
    print(f"  Total trades: {len(trades)}")
    by_status = Counter(trade["status"] for trade in trades)
    for status, count in sorted(by_status.items()):
        print(f"  {status}: {count}")

    closed = [trade for trade in trades if trade["status"] == "CLOSED" and trade.get("pnl") is not None]
    pnl_values = [money(trade["pnl"]) for trade in closed]
    wins = [value for value in pnl_values if value > 0]
    losses = [value for value in pnl_values if value < 0]
    print(f"  Closed with P&L: {len(closed)}")
    print(f"  Wins: {len(wins)}")
    print(f"  Losses: {len(losses)}")
    if closed:
        win_rate = Decimal(len(wins)) / Decimal(len(closed)) * Decimal("100")
        print(f"  Win rate: {win_rate:.1f}%")
        print(f"  Total P&L: ${sum(pnl_values, Decimal('0')):.2f}")
        print(f"  Average P&L: ${sum(pnl_values, Decimal('0')) / Decimal(len(pnl_values)):.2f}")
        print(f"  Best trade: ${max(pnl_values):.2f}")
        print(f"  Worst trade: ${min(pnl_values):.2f}")

    exit_reasons = Counter(trade.get("exit_reason") for trade in closed if trade.get("exit_reason"))
    if exit_reasons:
        print("  Exit reasons:")
        for reason, count in exit_reasons.most_common():
            print(f"    {reason}: {count}")

    print()
    print("Signals")
    print(f"  Total signals: {len(signals)}")
    taken = [signal for signal in signals if signal.get("taken")]
    rejected = [signal for signal in signals if not signal.get("taken")]
    print(f"  Taken: {len(taken)}")
    print(f"  Rejected: {len(rejected)}")
    if rejected:
        print("  Rejection reasons:")
        for reason, count in Counter(signal["reason"] for signal in rejected).most_common():
            print(f"    {reason}: {count}")

    print()
    print("Signal outcomes on QQQ bars")
    if not outcomes:
        print("  No saved bars for forward outcomes.")
    else:
        print("  Horizon   Samples   Avg move with signal   Avg move against signal")
        for minutes in HORIZONS:
            subset = [row for row in outcomes if row[0] == minutes]
            if not subset:
                continue
            avg_fav = sum(row[1] for row in subset) / Decimal(len(subset))
            avg_adv = sum(row[2] for row in subset) / Decimal(len(subset))
            print(
                f"  {minutes:>3} min   {len(subset):>7}   {avg_fav * 100:>20.3f}%   {avg_adv * 100:>25.3f}%"
            )

    print()
    for line in lines:
        print(line)

    print()
    print("Daily stats")
    if not daily:
        print("  No daily stats saved yet.")
    for row in daily:
        print(
            f"  {row['session_date']}: trades={row['trades_count']}, "
            f"wins={row['wins']}, losses={row['losses']}, "
            f"pnl=${money(row['realized_pnl']):.2f}, "
            f"stopped_for_day={bool(row['stopped_for_day'])}"
        )

    print()
    print("Next step: study the outcomes, then test one change in replay.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
