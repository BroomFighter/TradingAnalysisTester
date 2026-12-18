from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from bot.clock import NY, dual_time, ensure_utc, to_dubai, to_ny
from bot.errors import JournalCompletenessError
from bot.journal import Journal, check_trade_completeness
from bot.models import Signal
from bot.store import Store

from conftest import at_ny, make_bar, make_config


def sample_signal(ts):
    bar = make_bar(ts, "100.5", open_="100", high="100.6", low="99.9", volume="1000")
    return Signal(
        timestamp=ts,
        direction="CALL",
        close=Decimal("100.5"),
        bar=bar,
        indicators={"ema9": Decimal("100.1"), "ema21": Decimal("100.05"), "ema50": Decimal("100.02"), "vwap": Decimal("100.03")},
        distances_dollars={"ema9": Decimal("0.4"), "ema21": Decimal("0.45"), "ema50": Decimal("0.48"), "vwap": Decimal("0.47")},
        distances_pct={"ema9": "0.004", "ema21": "0.0045", "ema50": "0.0048", "vwap": "0.0047"},
        previous_close=Decimal("100"),
        previous_above_all=False,
        previous_below_all=False,
        current_above_all=True,
        current_below_all=False,
        detail={"previous_indicators": {"ema9": "100", "ema21": "100", "ema50": "100", "vwap": "100"}},
    )


def sample_detail(signal, entry_time):
    return {
        "why": {
            "bar": {**signal.bar.to_dict(), "timestamp_both": dual_time(signal.timestamp)},
            "indicators": {k: str(v) for k, v in signal.indicators.items()},
            "distances_dollars": {k: str(v) for k, v in signal.distances_dollars.items()},
            "distances_pct": {k: str(v) for k, v in signal.distances_pct.items()},
            "previous": {"close": str(signal.previous_close), "above_all": False, "below_all": False, "indicators": signal.detail["previous_indicators"]},
            "direction": "CALL",
            "guards": signal.guards or [{"guard": "FRESH_CROSS", "passed": True}],
            "data_source": "IEX bars / indicative option quotes",
            "warnings": [],
            "plain_english": "At 10:00 ET the bar closed above all four lines and we bought calls.",
        },
        "order": {
            "contract": {"symbol": "QQQ261218C00612000", "expiration_date": "2026-12-18", "strike_price": "612", "contract_type": "call", "underlying_symbol": "QQQ"},
            "quantity": 4,
            "bid": "2.00", "ask": "2.04", "mid": "2.02", "limit_price": "2.05", "fill_price": "2.04",
            "fill_time": entry_time.isoformat(), "slippage_vs_ask": "0.00", "spread": "0.04",
            "order_ids": ["entry-order-1"],
            "stop_plan": {
                "initial_stop": "1.53", "lock_trigger_price": "2.448", "lock_floor_price": "2.14",
                "trail_activation_price": "2.652", "trail_distance_pct": "0.12",
                "broker_stop_id": "stop-order-1", "broker_stop_active": True, "broker_stop_absent_reason": None,
            },
        },
    }


def sample_snapshot(ts, mark="2.04", stop="1.53"):
    return {
        "qqq_price": "612.20", "option_bid": "2.02", "option_ask": "2.06", "mark": mark,
        "pnl_dollars": "0.00", "pnl_pct": "0.00", "peak": mark, "stop": stop, "stop_rule": "STOP_INITIAL",
        "distance_to_stop": str(Decimal(mark) - Decimal(stop)),
        "ema9": "612.10", "ema21": "611.90", "ema50": "611.50", "vwap": "611.70",
    }


def sample_exit(ts, entry_time, reason="TIME_STOP"):
    return {
        "reason": reason, "order_ids": ["exit-order-1"], "fill_price": "2.20",
        "fill_time": ts.isoformat(), "ema9": "612.30", "ema21": "612.00", "ema50": "611.60", "vwap": "611.90",
        "pnl_dollars": "64.00", "pnl_pct": "0.0784313725", "r_multiple": "0.6274509804",
        "mfe_dollars": "80.00", "mae_dollars": "-8.00", "mfe_pct": "0.098", "mae_pct": "-0.0098",
        "best_price": "2.24", "worst_price": "2.02", "peak": "2.24", "stop_at_exit": "1.53",
        "stop_rule": "STOP_INITIAL",
        "time_in_trade_seconds": (ts - entry_time).total_seconds(),
        "time_in_trade_minutes": (ts - entry_time).total_seconds() / 60,
        "plain_english": "The maximum hold time passed and we sold for a gain.",
    }


def make_journal(tmp_path):
    return Journal(db_path=tmp_path / "test.db", runtime_dir=tmp_path / "runtime")


def open_sample(journal, day, entry_time=None):
    entry_time = entry_time or at_ny(day, 10, 1)
    signal = sample_signal(at_ny(day, 10, 0))
    signal_id = journal.record_signal(signal, reason="TAKEN", taken=True)
    detail = sample_detail(signal, entry_time)
    trade_id = journal.open_trade(
        signal_id=signal_id, contract=detail["order"]["contract"], direction="CALL", qty=4,
        entry_time=entry_time, entry_price=Decimal("2.04"), detail=detail,
        state={"entry_price": "2.04"},
    )
    journal.add_event(trade_id, entry_time, "TRADE_OPENED", "Bought 4 calls at the ask plus buffer.")
    journal.add_event(trade_id, entry_time, "BROKER_STOP_PLACED", "Protective stop placed at $1.53.")
    journal.add_snapshot(trade_id, entry_time, sample_snapshot(entry_time), kind="ENTRY")
    journal.record_order(trade_id, entry_time, {
        "role": "ENTRY_LIMIT", "order_id": "entry-order-1", "client_order_id": "qp-1",
        "symbol": "QQQ261218C00612000", "side": "BUY", "qty": 4, "order_type": "limit",
        "status": "FILLED", "limit_price": "2.05", "filled_qty": 4, "filled_avg_price": "2.04",
        "submitted_at": entry_time.isoformat(), "filled_at": entry_time.isoformat(),
    })
    return trade_id, signal_id, signal


def test_store_uses_wal_mode_and_read_only_connection(tmp_path):
    journal = make_journal(tmp_path)
    row = journal.store.fetchone("PRAGMA journal_mode")
    assert list(row.values())[0].lower() == "wal"
    reader = Store(tmp_path / "test.db", read_only=True)
    before = len(reader.fetchall("SELECT * FROM signals"))
    with pytest.raises(RuntimeError):
        reader.execute("INSERT INTO bot_state (key, value, updated_at) VALUES ('x','1','now')")
    journal.record_signal(sample_signal(datetime(2026, 12, 17, 15, 0, tzinfo=timezone.utc)), reason="REJECTED", taken=False)
    assert len(reader.fetchall("SELECT * FROM signals")) == before + 1
    reader.close()


def test_journal_closes_complete_trade_and_writes_all_outputs(tmp_path, day):
    journal = make_journal(tmp_path)
    trade_id, signal_id, _ = open_sample(journal, day)
    entry_time = at_ny(day, 10, 1)
    exit_time = at_ny(day, 11, 1, 1)
    journal.add_event(trade_id, at_ny(day, 10, 20), "STOP_RAISED", "Stop raised from $1.53 to $2.14.")
    journal.add_snapshot(trade_id, at_ny(day, 10, 20), sample_snapshot(at_ny(day, 10, 20), mark="2.30", stop="2.14"))
    journal.close_trade(trade_id, sample_exit(exit_time, entry_time))

    bundle = journal.get_trade_bundle(trade_id)
    assert bundle["trade"]["status"] == "CLOSED"
    assert bundle["trade"]["exit_reason"] == "TIME_STOP"
    assert bundle["trade"]["pnl"] == "64.00"
    assert check_trade_completeness(
        bundle["trade"], bundle["trade"]["detail"], bundle["events"], bundle["snapshots"]
    ) == []
    detail = bundle["trade"]["detail"]
    assert len(detail["holding"]["events"]) == 3
    assert len(detail["holding"]["snapshots"]) == 2
    assert detail["exit"]["plain_english"]

    jsonl = (tmp_path / "runtime" / "journal.jsonl").read_text(encoding="utf-8").splitlines()
    kinds = [json.loads(line)["kind"] for line in jsonl]
    assert "signal" in kinds and "trade_opened" in kinds and "trade_event" in kinds
    assert "order" in kinds and "trade_closed" in kinds
    card = (tmp_path / "runtime" / "trade_cards" / f"trade_{trade_id:04d}.md").read_text(encoding="utf-8")
    assert "## 1. Why it was bought" in card
    assert "## 2. The order" in card
    assert "## 3. How it was held" in card
    assert "## 4. The exit" in card
    assert "EST /" in card and "+04" in card
    daily = (tmp_path / "runtime" / "daily" / f"{day.isoformat()}.md").read_text(encoding="utf-8")
    assert "Realized profit / loss: $64.00" in daily
    assert f"#{trade_id:04d}" in daily


def test_journal_refuses_to_close_trade_missing_a_section(tmp_path, day):
    journal = make_journal(tmp_path)
    trade_id, _, _ = open_sample(journal, day)
    entry_time = at_ny(day, 10, 1)
    exit_time = at_ny(day, 11, 1, 1)
    bad_exit = sample_exit(exit_time, entry_time)
    del bad_exit["r_multiple"]
    with pytest.raises(JournalCompletenessError, match="exit.r_multiple"):
        journal.close_trade(trade_id, bad_exit)
    trade = journal.store.fetchone("SELECT status FROM trades WHERE id=?", (trade_id,))
    assert trade["status"] == "OPEN"


def test_no_snapshots_fails_completeness(tmp_path, day):
    journal = make_journal(tmp_path)
    entry_time = at_ny(day, 10, 1)
    signal = sample_signal(at_ny(day, 10, 0))
    signal_id = journal.record_signal(signal, reason="TAKEN", taken=True)
    detail = sample_detail(signal, entry_time)
    trade_id = journal.open_trade(
        signal_id=signal_id, contract=detail["order"]["contract"], direction="CALL", qty=4,
        entry_time=entry_time, entry_price=Decimal("2.04"), detail=detail, state={},
    )
    journal.add_event(trade_id, entry_time, "TRADE_OPENED", "Bought.")
    with pytest.raises(JournalCompletenessError, match="holding.snapshots"):
        journal.close_trade(trade_id, sample_exit(at_ny(day, 11, 1), entry_time))


def test_completeness_detects_each_missing_group(tmp_path, day):
    journal = make_journal(tmp_path)
    trade_id, _, _ = open_sample(journal, day)
    entry_time = at_ny(day, 10, 1)
    journal.add_event(trade_id, entry_time, "TRADE_OPENED", "Bought.")
    journal.close_trade(trade_id, sample_exit(at_ny(day, 11, 1, 1), entry_time))
    bundle = journal.get_trade_bundle(trade_id)
    trade, detail = bundle["trade"], bundle["trade"]["detail"]
    assert check_trade_completeness(trade, detail, bundle["events"], bundle["snapshots"]) == []
    for section in ("why", "order", "holding", "exit"):
        broken = json.loads(json.dumps(detail, default=str))
        del broken[section]
        missing = check_trade_completeness(trade, broken, bundle["events"], bundle["snapshots"])
        assert any(m.startswith(section) or m == section for m in missing), section


def test_signals_store_taken_and_rejected_with_reasons(tmp_path, day):
    journal = make_journal(tmp_path)
    s1 = sample_signal(at_ny(day, 10, 0))
    s2 = sample_signal(at_ny(day, 10, 5))
    id1 = journal.record_signal(s1, reason="TAKEN", taken=True)
    id2 = journal.record_signal(s2, reason="REJECTED_COOLDOWN", taken=False)
    rows = journal.store.fetchall("SELECT * FROM signals ORDER BY id")
    assert [(r["id"], r["reason"], r["taken"]) for r in rows] == [(id1, "TAKEN", 1), (id2, "REJECTED_COOLDOWN", 0)]
    journal.update_signal(id2, "REJECTED_ENTRY_UNFILLED", False, note="timeout")
    assert journal.store.fetchone("SELECT reason FROM signals WHERE id=?", (id2,))["reason"] == "REJECTED_ENTRY_UNFILLED"


def test_dual_time_in_logs_and_snapshots_correct_for_dubai(tmp_path, day):
    journal = make_journal(tmp_path)
    ts = at_ny(day, 10, 32)
    assert to_ny(ts).hour == 10 and to_dubai(ts).hour == 19 and to_dubai(ts).minute == 32
    journal.record_signal(sample_signal(ts), reason="TAKEN", taken=True)
    last = json.loads((tmp_path / "runtime" / "journal.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert last["timestamp"] == ts.isoformat()
    assert "19:32" in dual_time(ts) or "19:32" in last["detail"]["bar_time_both"]


def test_risk_state_persists_and_daily_summary_reads_it(tmp_path, day):
    from bot.config import AppConfig
    from bot.risk import DAILY_LOSS, RiskManager

    journal = make_journal(tmp_path)
    risk = RiskManager.fresh(AppConfig(), day, equity=Decimal("99400"), last_equity=Decimal("100000"))
    risk.realized_pnl = Decimal("-600")
    risk.check_daily_loss(Decimal("-450"), account_equity_delta=Decimal("-1050"))
    journal.save_risk_state(risk)
    loaded = journal.load_risk_state(day)
    assert loaded["stopped_for_day"] is True
    assert loaded["stopped_reason"] == DAILY_LOSS
    stats = journal.store.fetchone("SELECT * FROM daily_stats WHERE session_date=?", (day.isoformat(),))
    assert stats["stopped_for_day"] == 1
    assert stats["realized_pnl"] == "0"
    daily = (tmp_path / "runtime" / "daily" / f"{day.isoformat()}.md").read_text(encoding="utf-8")
    assert "Stopped for the day: True (DAILY_LOSS_LIMIT)" in daily


def test_bot_state_round_trip_and_commands(tmp_path, day):
    journal = make_journal(tmp_path)
    journal.set_bot_state({"status": "WAITING FOR A SIGNAL", "paused": False, "last_bar_ts": "2026-12-17T15:00:00+00:00"})
    state = journal.get_bot_state()
    assert state["status"] == "WAITING FOR A SIGNAL"
    assert state["paused"] is False
    journal.set_bot_state({"paused": True})
    assert journal.get_bot_state()["paused"] is True
    journal.record_command(at_ny(day, 11, 0), "pause", "dashboard", "executed")
    cmd = journal.store.fetchone("SELECT * FROM commands")
    assert cmd["command"] == "pause" and cmd["status"] == "executed"


def test_market_bars_and_open_trade_bundle(tmp_path, day):
    from bot.indicators import IndicatorState

    journal = make_journal(tmp_path)
    state = IndicatorState()
    row = state.update(make_bar(at_ny(day, 10, 0), "100.5"))
    journal.record_bar(row)
    bar = journal.store.fetchone("SELECT * FROM market_bars")
    assert bar["close"] == "100.5" and bar["ema9"] is not None
    trade_id, _, _ = open_sample(journal, day)
    open_trade = journal.get_open_trade()
    assert open_trade["id"] == trade_id
    assert open_trade["state"]["entry_price"] == "2.04"
    journal.update_trade_state(trade_id, {"entry_price": "2.04", "stop": "1.60"})
    assert journal.get_open_trade()["state"]["stop"] == "1.60"
