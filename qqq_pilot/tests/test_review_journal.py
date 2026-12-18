"""Tests for the offline relative-volume journal comparison."""

from __future__ import annotations

import json
import sqlite3
from decimal import Decimal

from review_journal import (
    EARLY_END,
    EARLY_START,
    LATER_START,
    filter_comparison_lines,
    filter_group,
    outcome_summary,
    parse_volume_ratio,
    period_for_session,
)


def _db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE signals (
            id INTEGER PRIMARY KEY,
            ts TEXT NOT NULL,
            session_date TEXT NOT NULL,
            direction TEXT NOT NULL,
            close TEXT NOT NULL,
            reason TEXT NOT NULL,
            taken INTEGER NOT NULL DEFAULT 0,
            detail_json TEXT NOT NULL
        );
        CREATE TABLE trades (
            id INTEGER PRIMARY KEY,
            status TEXT NOT NULL,
            session_date TEXT NOT NULL,
            signal_id INTEGER,
            pnl TEXT,
            exit_reason TEXT
        );
        CREATE TABLE market_bars (
            ts TEXT PRIMARY KEY,
            session_date TEXT NOT NULL,
            high TEXT NOT NULL,
            low TEXT NOT NULL
        );
        """
    )
    return conn


def _signal(signal_id, session_date, ratio, ts=None, direction="CALL", close="100"):
    detail = {}
    if ratio is not None:
        detail["detail"] = {"volume_ratio_20": ratio}
    return {
        "id": signal_id,
        "ts": ts or f"{session_date}T15:00:00+00:00",
        "session_date": session_date,
        "direction": direction,
        "close": close,
        "reason": "TAKEN",
        "taken": 1,
        "detail_json": json.dumps(detail),
    }


def test_parse_volume_ratio_reads_nested_and_top_level():
    assert parse_volume_ratio(json.dumps({"detail": {"volume_ratio_20": "1.25"}})) == 1.25
    assert parse_volume_ratio(json.dumps({"volume_ratio_20": "0.75"})) == 0.75
    assert parse_volume_ratio(json.dumps({"detail": {"volume_ratio_20": None}})) is None
    assert parse_volume_ratio("{}") is None
    assert parse_volume_ratio("not json") is None


def test_filter_group_treats_missing_as_fail():
    assert filter_group(parse_volume_ratio('{"volume_ratio_20": "1.00"}')) == "pass"
    assert filter_group(parse_volume_ratio('{"volume_ratio_20": "0.99"}')) == "fail"
    assert filter_group(None) == "fail"


def test_period_for_session_uses_fixed_boundaries():
    assert period_for_session("2026-12-17") is None
    assert period_for_session(EARLY_START.isoformat()) == "Early"
    assert period_for_session(EARLY_END.isoformat()) == "Early"
    assert period_for_session(LATER_START.isoformat()) == "Later"
    assert period_for_session("2027-02-01") == "Later"


def test_comparison_splits_periods_groups_outcomes_and_trades():
    conn = _db()
    signals = [
        _signal(1, "2026-12-18", "1.20", ts="2026-12-18T15:00:00+00:00"),
        _signal(2, "2026-12-18", "0.80", ts="2026-12-18T15:10:00+00:00"),
        _signal(3, "2027-01-20", "1.50", ts="2027-01-20T15:00:00+00:00"),
        _signal(4, "2026-12-17", "0.50", ts="2026-12-17T15:00:00+00:00"),
    ]
    for ts, high, low in [
        ("2026-12-18T15:05:00+00:00", "101", "99"),
        ("2026-12-18T15:15:00+00:00", "102", "98"),
        ("2027-01-20T15:05:00+00:00", "103", "99"),
    ]:
        conn.execute(
            "INSERT INTO market_bars (ts, session_date, high, low) VALUES (?,?,?,?)",
            (ts, ts[:10], high, low),
        )
    trades = [
        {"id": 1, "status": "CLOSED", "session_date": "2026-12-18", "signal_id": 1, "pnl": "10"},
        {"id": 2, "status": "CLOSED", "session_date": "2026-12-18", "signal_id": 2, "pnl": "-5"},
        {"id": 3, "status": "CLOSED", "session_date": "2027-01-20", "signal_id": 3, "pnl": "20"},
    ]
    lines = filter_comparison_lines(conn, signals, trades)
    text = "\n".join(lines)
    assert "Signals outside fixed periods: 1 (not compared)" in text
    assert "Early period (2026-12-18 to 2027-01-19)" in text
    assert "Later period (2027-01-20 onward)" in text
    assert "Pass (>= 1.00): signals=1" in text
    assert "Fail (< 1.00 or missing): signals=1; missing ratio: 0" in text
    assert "Closed trades: 1; win rate 100.0%; avg P&L $10.00" in text
    assert "Closed trades: 1; win rate 0.0%; avg P&L $-5.00" in text
    assert "Minimum data:" in text
    assert "-> not met" in text
    conn.close()


def test_missing_ratio_counts_as_fail_in_comparison():
    conn = _db()
    signals = [_signal(1, "2026-12-18", None)]
    lines = filter_comparison_lines(conn, signals, [])
    text = "\n".join(lines)
    assert "Pass (>= 1.00): signals=0" in text
    assert "Fail (< 1.00 or missing): signals=1; missing ratio: 1" in text
    assert "Closed trades: none" in text
    conn.close()


def test_outcome_summary_returns_horizon_samples():
    conn = _db()
    signal = _signal(1, "2026-12-18", "1.20", ts="2026-12-18T15:00:00+00:00")
    conn.execute(
        "INSERT INTO market_bars (ts, session_date, high, low) VALUES (?,?,?,?)",
        ("2026-12-18T15:05:00+00:00", "2026-12-18", "102", "99"),
    )
    summary = outcome_summary(conn, [signal])
    samples, avg_fav, avg_adv = summary[5]
    assert samples == 1
    assert avg_fav == Decimal("0.02")
    assert avg_adv == Decimal("0.01")
    conn.close()
