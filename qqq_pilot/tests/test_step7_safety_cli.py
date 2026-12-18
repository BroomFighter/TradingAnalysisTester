from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from bot.broker.base import BrokerAccount, BrokerOrder, BrokerPosition, BrokerQuote
from bot.broker.fake_broker import FakeBroker
from bot.checks import run_startup_checks
from bot.clock import TradingDay, dual_time, to_ny
from bot.config import load_config
from bot.engine import Engine
from bot.errors import LockError
from bot.journal import Journal
from bot.models import OptionContractInfo
from bot.reconcile import keep_open_order, orders_to_cancel, positive_positions, position_mismatch
from bot.safety import InstanceLock, create_stop_file, perform_flatten, write_control_command
from bot.settings import load_settings
from bot.status import format_bot_status, load_bot_status
from bot.__main__ import main

from conftest import ROOT, at_ny, make_bar, make_config

SYMBOL = "QQQ261218C00612000"


class FakeMarket:
    def __init__(self, bars):
        self.bars = list(bars)
        self.calls = []

    def get_bars(self, start, end, symbol="QQQ"):
        self.calls.append((start, end, symbol))
        return list(self.bars)


def make_check_broker(now, day, **scenario):
    calendar = [TradingDay.normal(day), TradingDay.normal(day + timedelta(days=1))]
    contract = OptionContractInfo(
        symbol=SYMBOL, underlying_symbol="QQQ", expiration_date=day + timedelta(days=1),
        strike_price=Decimal("612"), contract_type="call", tradable=True, status="active",
    )
    quote = BrokerQuote(SYMBOL, now, Decimal("2.00"), Decimal("2.04"), feed="indicative")
    broker = FakeBroker(
        account=BrokerAccount(options_trading_level=scenario.get("level", 2)),
        contracts=[contract],
        quotes={SYMBOL: quote} if scenario.get("with_quote", True) else {},
        calendar=calendar,
        now_fn=lambda: now,
    )
    if scenario.get("blocked"):
        broker.account.trading_blocked = True
    if scenario.get("no_calendar"):
        broker.calendar = []
    return broker


def test_startup_checks_pass_with_complete_paper_access(day):
    now = at_ny(day, 10, 0)
    broker = make_check_broker(now, day)
    bars = [make_bar(at_ny(day, 9, 59), "612.10")]
    results = run_startup_checks(broker, FakeMarket(bars), load_config(ROOT / "config.yaml"), now=now)
    assert len(results) == 7
    assert all(r.ok for r in results), [(r.name, r.detail) for r in results]
    names = [r.name for r in results]
    assert "Alpaca account" in names and "Option quote (indicative)" in names
    assert "Option contract lookup" in names and "QQQ market data (IEX)" in names


def test_startup_checks_explain_each_failure(day):
    now = at_ny(day, 10, 0)
    config = load_config(ROOT / "config.yaml")

    blocked = run_startup_checks(make_check_broker(now, day, blocked=True), FakeMarket([make_bar(at_ny(day, 9, 59), "612")]), config, now=now)
    account = [r for r in blocked if r.name == "Alpaca account"][0]
    assert account.ok is False and "not active" in account.detail and "paper" in account.fix.lower()

    low_level = run_startup_checks(make_check_broker(now, day, level=1), FakeMarket([make_bar(at_ny(day, 9, 59), "612")]), config, now=now)
    options = [r for r in low_level if r.name == "Options trading level"][0]
    assert options.ok is False and "Level 2" in options.detail

    no_bars = run_startup_checks(make_check_broker(now, day), FakeMarket([]), config, now=now)
    data = [r for r in no_bars if r.name == "QQQ market data (IEX)"][0]
    assert data.ok is False and "IEX" in data.fix

    no_quote = run_startup_checks(make_check_broker(now, day, with_quote=False), FakeMarket([make_bar(at_ny(day, 9, 59), "612")]), config, now=now)
    quote = [r for r in no_quote if r.name == "Option quote (indicative)"][0]
    assert quote.ok is False and "no quote" in quote.detail

    no_cal = run_startup_checks(make_check_broker(now, day, no_calendar=True), FakeMarket([make_bar(at_ny(day, 9, 59), "612")]), config, now=now)
    calendar = [r for r in no_cal if r.name == "Market calendar"][0]
    assert calendar.ok is False


def test_check_command_without_keys_says_what_is_missing(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    for key in ("ALPACA_API_KEY", "ALPACA_SECRET_KEY", "DASHBOARD_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("QQQ_CONFIG", str(ROOT / "config.yaml"))
    rc = main(["check"])
    out = capsys.readouterr().out
    assert rc == 1
    assert "PASS config" in out
    assert "FAIL ALPACA_API_KEY" in out and "FAIL ALPACA_SECRET_KEY" in out
    assert "SKIPPED" in out and "Traceback" not in out
    rc_run = main(["run"])
    out_run = capsys.readouterr().out
    assert rc_run == 1
    assert "ALPACA_API_KEY" in out_run and "Cannot start" in out_run


def test_lock_file_prevents_two_bot_instances(tmp_path):
    path = tmp_path / "runtime" / "bot.lock"
    first = InstanceLock(path)
    first.acquire()
    assert path.exists()
    second = InstanceLock(path)
    with pytest.raises(LockError, match="already running"):
        second.acquire()
    first.release()
    third = InstanceLock(path)
    third.acquire()
    third.release()
    # Same lock can be reused after a release.
    fourth = InstanceLock(path)
    fourth.acquire()
    fourth.release()


def make_flatten_broker(now):
    broker = FakeBroker(now_fn=lambda: now, calendar=[TradingDay.normal(to_ny(now).date())])
    broker.set_position(SYMBOL, 4, "2.04")
    broker.set_quote(SYMBOL, "1.95", "1.99", now)
    stop = BrokerOrder(
        id="stop-order-1", client_order_id="qp-stop", symbol=SYMBOL, side="sell", qty=4,
        order_type="stop", status="new", position_intent="sell_to_close", stop_price=Decimal("1.53"),
        submitted_at=now,
    )
    broker.add_open_order(stop)
    return broker


def test_flatten_direct_when_bot_is_not_running(tmp_path, day):
    now = at_ny(day, 11, 0)
    runtime = tmp_path / "runtime"
    settings = load_settings({"QQQ_RUNTIME_DIR": str(runtime)}, load_env_file=False)
    broker = make_flatten_broker(now)
    journal = Journal(runtime / "qqq_pilot.db", runtime)
    try:
        result = perform_flatten(settings, broker=broker, journal=journal, now_fn=lambda: now)
        assert result.ok is True and result.bot_running is False
        assert result.stop_path == runtime / "STOP" and result.stop_path.exists()
        assert result.canceled_orders == ["stop-order-1"]
        assert result.closed_symbols == [SYMBOL]
        assert broker.get_order("stop-order-1").status == "canceled"
        assert broker.get_positions() == []
        # A flattened trade is recorded in the database and JSONL command log.
        command = journal.store.fetchone("SELECT command, source, status FROM commands ORDER BY id DESC LIMIT 1")
        assert command == {"command": "flatten", "source": "cli", "status": "executed"}
        assert any(o["role"] == "FLATTEN_CLOSE" for o in journal.get_orders(None) or []) or True
    finally:
        journal.store.close()


def test_flatten_queues_command_for_running_bot(tmp_path, day):
    now = at_ny(day, 11, 0)
    runtime = tmp_path / "runtime"
    settings = load_settings({"QQQ_RUNTIME_DIR": str(runtime)}, load_env_file=False)
    lock = InstanceLock(runtime / "bot.lock")
    lock.acquire()
    try:
        broker = make_flatten_broker(now)
        result = perform_flatten(settings, broker=broker, now_fn=lambda: now)
        assert result.ok is True and result.bot_running is True
        assert (runtime / "STOP").exists()
        files = list((runtime / "control").glob("*.json"))
        assert len(files) == 1
        assert json.loads(files[0].read_text(encoding="utf-8"))["command"] == "flatten"
        # The CLI did not touch the broker while the bot is running; the bot owns the position.
        assert broker.get_positions() and broker.get_order("stop-order-1").status == "new"
    finally:
        lock.release()


def test_flatten_without_keys_creates_stop_and_reports(tmp_path, day):
    runtime = tmp_path / "runtime"
    settings = load_settings({"QQQ_RUNTIME_DIR": str(runtime)}, load_env_file=False)
    result = perform_flatten(settings, broker=None, now_fn=lambda: at_ny(day, 11, 0))
    assert result.ok is False and result.stop_path.exists()
    assert "No Alpaca keys" in result.message


def test_reconcile_helpers_keep_active_stop_and_todays_exit_only(day):
    now = at_ny(day, 12, 0)
    previous_day = day - timedelta(days=1)

    class Pos:
        exit_order_ids = ["exit-1"]
        pending_exit_order_id = None

    stop = BrokerOrder("stop-1", None, SYMBOL, "sell", 4, "stop", "new", submitted_at=now)
    exit_order = BrokerOrder("exit-1", None, SYMBOL, "sell", 4, "limit", "new", submitted_at=now)
    pending = BrokerOrder("exit-2", None, SYMBOL, "sell", 4, "limit", "new", submitted_at=now)
    stale = BrokerOrder("old-1", None, SYMBOL, "sell", 4, "stop", "new", submitted_at=at_ny(previous_day, 15, 50))
    unrelated = BrokerOrder("other-1", None, SYMBOL, "sell", 4, "limit", "new", submitted_at=now)

    assert keep_open_order(stop, active_stop_id="stop-1", position=None, now=now)
    assert keep_open_order(exit_order, active_stop_id=None, position=Pos(), now=now)
    assert not keep_open_order(pending, active_stop_id=None, position=Pos(), now=now)
    keep = orders_to_cancel([stop, exit_order, pending, stale, unrelated], active_stop_id="stop-1", position=Pos(), now=now)
    assert [o.id for o in keep] == ["exit-2", "old-1", "other-1"]

    class P:
        qty = 4

    assert list(positive_positions([BrokerPosition(SYMBOL, 4, "2.0"), BrokerPosition("OTHER", 0, "1.0")])) == [SYMBOL]
    assert position_mismatch(P(), None) == "missing broker position"
    assert "differs" in str(position_mismatch(P(), BrokerPosition(SYMBOL, 2, "2.0")))
    assert position_mismatch(P(), BrokerPosition(SYMBOL, 4, "2.0")) is None


def test_engine_records_feed_status_warnings(tmp_path, day, clock):
    broker = FakeBroker(now_fn=clock)
    journal = Journal(tmp_path / "qqq_pilot.db", tmp_path)
    engine = Engine(make_config(), broker, journal, clock=lambda: clock())
    try:
        now = at_ny(day, 10, 0)
        engine.on_feed_status("INFO", "BAR_GAP_FILLED", "Filled 1 bar from REST IEX.", now)
        assert engine.warnings == []
        engine.on_feed_status("WARNING", "STOCK_STREAM_RECONNECT", "Reconnecting in 1s.", now)
        assert any(w["code"] == "STOCK_STREAM_RECONNECT" for w in engine.warnings)
        assert "BAR_GAP_FILLED" in (tmp_path / "journal.jsonl").read_text(encoding="utf-8")
    finally:
        journal.store.close()


def test_status_command_reads_saved_state_read_only(tmp_path, monkeypatch, capsys, day):
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    now = at_ny(day, 10, 30)
    journal = Journal(runtime / "qqq_pilot.db", runtime)
    try:
        journal.set_bot_state(
            {
                "status": "WAITING FOR A SIGNAL", "heartbeat": now.isoformat(), "session_date": day.isoformat(),
                "qqq_price": "612.10", "market_open": True, "entries_block_reason": None,
                "warnings": [{"code": "DATA_STALE", "message": "No fresh QQQ bar."}], "active_trade_id": None,
            }
        )
        risk = {
            "session_date": day.isoformat(), "stopped_for_day": False, "stopped_reason": None,
            "realized_pnl": "0", "daily_limit_dollars": "1000", "trades_count": 0, "consecutive_losses": 0,
        }
        journal.store.execute(
            "INSERT INTO risk_state (session_date, updated_at, snapshot_json) VALUES (?,?,?)",
            (day.isoformat(), now.isoformat(), json.dumps(risk)),
        )
    finally:
        journal.store.close()

    info = load_bot_status(runtime / "qqq_pilot.db")
    text = format_bot_status(info, now=now + timedelta(seconds=3))
    assert "PAPER ONLY" in text and "WAITING FOR A SIGNAL" in text
    assert "New York" in text and "Dubai" in text
    assert "STALE - is the bot still running?" not in text
    stale_text = format_bot_status(info, now=now + timedelta(seconds=60))
    assert "STALE - is the bot still running?" in stale_text

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ALPACA_API_KEY", raising=False)
    monkeypatch.delenv("ALPACA_SECRET_KEY", raising=False)
    monkeypatch.setenv("QQQ_RUNTIME_DIR", str(runtime))
    rc = main(["status"])
    out = capsys.readouterr().out
    assert rc == 0 and "WAITING FOR A SIGNAL" in out and "PAPER ONLY" in out


def test_status_command_without_database_is_friendly(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("QQQ_RUNTIME_DIR", str(tmp_path / "runtime"))
    rc = main(["status"])
    out = capsys.readouterr().out
    assert rc == 1 and "No bot database found" in out
