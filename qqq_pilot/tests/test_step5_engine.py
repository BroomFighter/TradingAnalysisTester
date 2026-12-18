from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest

from bot.broker.base import BrokerAccount, BrokerClock, BrokerOrder, BrokerQuote, BrokerPosition
from bot.broker.fake_broker import FakeBroker
from bot.clock import SessionSchedule, TradingDay
from bot.config import AppConfig
from bot.engine import Engine
from bot.journal import Journal, check_trade_completeness
from bot.models import OptionContractInfo

from conftest import FakeClock, at_ny, make_bar, make_config

CALL = "QQQ261218C00100000"
PUT = "QQQ261218P00100000"
CALL_STRIKE_101 = "QQQ261218C00101000"
PUT_STRIKE_101 = "QQQ261218P00101000"


@dataclass
class Harness:
    engine: Engine
    broker: FakeBroker
    journal: Journal
    clock: FakeClock
    day: date
    cfg: AppConfig
    call: str = CALL


def build_harness(tmp_path, day, *, config=None, scenario=None, extra_days=()):
    cfg = config or AppConfig()
    days = [TradingDay.normal(day)] + [TradingDay.normal(d) for d in extra_days]
    schedule = SessionSchedule(days)
    clock = FakeClock(at_ny(day, 9, 30))
    contracts = [
        OptionContractInfo(CALL, "QQQ", day + timedelta(days=1), Decimal("100"), "call"),
        OptionContractInfo(PUT, "QQQ", day + timedelta(days=1), Decimal("100"), "put"),
        OptionContractInfo(CALL_STRIKE_101, "QQQ", day + timedelta(days=1), Decimal("101"), "call"),
        OptionContractInfo(PUT_STRIKE_101, "QQQ", day + timedelta(days=1), Decimal("101"), "put"),
    ]
    broker_scenario = {"entry_fill_price": "2.04", "exit_limit_fill": True}
    broker_scenario.update(scenario or {})
    broker = FakeBroker(
        account=BrokerAccount(
            equity=Decimal("100000"), last_equity=Decimal("100000"),
            options_buying_power=Decimal("100000"), options_trading_level=3,
        ),
        contracts=contracts,
        calendar=days,
        now_fn=clock,
        scenario=broker_scenario,
    )
    runtime = tmp_path / "runtime"
    journal = Journal(tmp_path / "test.db", runtime)
    engine = Engine(
        cfg, broker, journal, schedule, clock=clock, sleep_fn=clock.sleep,
        stop_file=runtime / "STOP", control_dir=runtime / "control",
    )
    engine.initialize(day)
    return Harness(engine=engine, broker=broker, journal=journal, clock=clock, day=day, cfg=cfg)


def set_quote(h: Harness, ts: datetime, bid="2.00", ask="2.04", symbol=CALL):
    h.clock.set(ts)
    return h.broker.set_quote(symbol, bid, ask, ts)


def flat(ts, close, volume="1000"):
    return make_bar(ts, close, open_=close, high=close, low=close, volume=volume)


def feed_flat(h: Harness, hour: int, minute: int, count: int, close="100", symbol=CALL, quote=("2.00", "2.04")):
    for i in range(count):
        ts = at_ny(h.day, hour, minute) + timedelta(minutes=i)
        close_time = ts + timedelta(minutes=1)
        set_quote(h, close_time, quote[0], quote[1], symbol)
        h.engine.on_bar(flat(ts, close))
        assert h.engine.position is None


def send_call_signal(h: Harness, quote=("2.00", "2.04")):
    """Five flat bars 09:45-09:49, then a fresh call cross at 09:50."""
    feed_flat(h, 9, 45, 5)
    ts = at_ny(h.day, 9, 50)
    set_quote(h, ts + timedelta(minutes=1), quote[0], quote[1], CALL)
    h.engine.on_bar(flat(ts, "100.50"))


def enter_call(h: Harness, quote=("2.00", "2.04")):
    send_call_signal(h, quote)
    assert h.engine.position is not None, "entry did not open; check the signal, quote and sizing setup"
    return h.engine.position


def new_quote(h: Harness, ts: datetime, bid, ask, symbol=None):
    q = set_quote(h, ts, bid, ask, symbol or CALL)
    return q


def closed_trades(h: Harness):
    return h.journal.store.fetchall("SELECT * FROM trades WHERE status='CLOSED' ORDER BY id")


def trade_bundle(h: Harness, trade_id):
    return h.journal.get_trade_bundle(trade_id)


# ---------------------------------------------------------------------------
# Normal cycle and journal
# ---------------------------------------------------------------------------


def test_full_paper_cycle_entry_and_stop_exit_are_complete(tmp_path, day):
    h = build_harness(tmp_path, day)
    pos = enter_call(h)
    assert pos.qty == 4
    assert pos.contract.symbol == CALL
    assert pos.entry_price == Decimal("2.04")
    assert pos.initial_stop == Decimal("1.53")
    assert pos.broker_stop_active is True
    assert pos.broker_stop_price == Decimal("1.53")
    assert pos.broker_stop_order_id
    order = h.journal.get_orders(pos.trade_id)
    assert [o["role"] for o in order] == ["ENTRY_LIMIT", "BROKER_STOP"]


def test_trade_reports_feed_labels_and_two_risk_numbers(tmp_path, day):
    h = build_harness(tmp_path, day)
    pos = enter_call(h)
    row = h.journal.store.fetchone("SELECT detail_json FROM trades WHERE id=?", (pos.trade_id,))
    detail = json.loads(row["detail_json"])
    assert detail["environment"]["paper_only"] is True
    assert detail["environment"]["result_label"] == "INDICATIVE_FEED_SIMULATION"
    assert detail["environment"]["vwap_label"] == "IEX_VWAP"
    stop_plan = detail["order"]["stop_plan"]
    assert stop_plan["planned_stop_risk"] == "204.00"
    assert stop_plan["maximum_debit_at_risk"] == "816.00"
    signal = h.journal.store.fetchone("SELECT * FROM signals ORDER BY id DESC LIMIT 1")
    assert signal["reason"] == "TAKEN" and signal["taken"] == 1
    assert h.broker.positions[CALL].qty == Decimal("4")

    q = new_quote(h, at_ny(day, 10, 2), "1.50", "1.52")
    assert q.mid == Decimal("1.51")
    h.engine.on_quote(q)
    assert h.engine.position is None
    closed = closed_trades(h)
    assert len(closed) == 1
    trade = closed[0]
    assert trade["exit_reason"] == "STOP_INITIAL"
    assert trade["status"] == "CLOSED"
    bundle = trade_bundle(h, trade["id"])
    assert check_trade_completeness(bundle["trade"], bundle["trade"]["detail"], bundle["events"], bundle["snapshots"]) == []
    detail = bundle["trade"]["detail"]
    assert detail["why"]["plain_english"]
    assert detail["exit"]["reason"] == "STOP_INITIAL"
    assert detail["exit"]["plain_english"]
    assert detail["exit"]["order_ids"]
    assert detail["order"]["stop_plan"]["broker_stop_id"]
    assert Decimal(detail["exit"]["fill_price"]) == Decimal("1.49")
    assert Decimal(trade["pnl"]) == Decimal("-220.00")
    # The stop was canceled and one exit limit filled.
    orders = h.journal.get_orders(trade["id"])
    assert any(o["role"] == "EXIT_LIMIT" and o["status"] == "filled" for o in orders)
    assert not any(o["role"] == "EXIT_MARKET" for o in orders)
    card = (tmp_path / "runtime" / "trade_cards" / f"trade_{trade['id']:04d}.md").read_text(encoding="utf-8")
    assert "## 1. Why it was bought" in card and "## 4. The exit" in card


def test_signal_rejected_outside_window_and_contract_data(tmp_path, day):
    h = build_harness(tmp_path, day)
    # Warm up before the entry window, then cross after the last allowed entry time.
    for i, minute in enumerate([5, 10, 14]):
        ts = at_ny(day, 15, minute)
        set_quote(h, ts + timedelta(minutes=1))
        h.engine.on_bar(flat(ts, "100"))
    ts = at_ny(day, 15, 20)
    set_quote(h, ts + timedelta(minutes=1))
    h.engine.on_bar(flat(ts, "100.50"))
    assert h.engine.position is None
    sig = h.journal.store.fetchone("SELECT * FROM signals ORDER BY id DESC LIMIT 1")
    assert sig["reason"] == "REJECTED_OUTSIDE_WINDOW"


# ---------------------------------------------------------------------------
# Profit lock, trailing stop, broker stop maintenance
# ---------------------------------------------------------------------------


def test_profit_lock_and_trailing_stop_raise_software_and_broker_stop(tmp_path, day):
    h = build_harness(tmp_path, day)
    pos = enter_call(h)
    trade_id = pos.trade_id
    first_stop_id = pos.broker_stop_order_id

    q = new_quote(h, at_ny(day, 10, 1, 10), "2.43", "2.47")  # mid 2.45
    h.engine.on_quote(q)
    bundle = trade_bundle(h, trade_id)
    detail = bundle["trade"]["detail"]
    assert h.engine.position.manager.rule == "PROFIT_LOCK"
    assert h.engine.position.manager.stop == Decimal("2.14")
    assert h.engine.position.broker_stop_price == Decimal("2.14")
    assert h.engine.position.broker_stop_order_id != first_stop_id
    assert any(e["event_type"] == "STOP_RAISED" for e in bundle["events"])
    assert any(e["event_type"] == "BROKER_STOP_REPLACED" for e in bundle["events"])
    new_stop_order = h.broker.orders[h.engine.position.broker_stop_order_id]
    assert new_stop_order.stop_price == Decimal("2.14")
    assert new_stop_order.status == "new"
    assert h.broker.orders[first_stop_id].status == "replaced"

    q = new_quote(h, at_ny(day, 10, 1, 20), "2.68", "2.72")  # mid 2.70
    h.engine.on_quote(q)
    assert h.engine.position.manager.stop == Decimal("2.38")
    assert h.engine.position.manager.rule == "TRAILING"
    assert h.engine.position.broker_stop_price == Decimal("2.38")
    assert h.engine.position.last_mark == Decimal("2.70")

    q = new_quote(h, at_ny(day, 10, 1, 30), "2.48", "2.52")  # mid 2.50
    h.engine.on_quote(q)
    assert h.engine.position.manager.stop == Decimal("2.38")

    q = new_quote(h, at_ny(day, 10, 1, 40), "2.36", "2.40")  # mid 2.38
    h.engine.on_quote(q)
    assert h.engine.position is None
    trade = closed_trades(h)[0]
    assert trade["exit_reason"] == "TRAILING"
    detail = trade_bundle(h, trade_id)["trade"]["detail"]
    assert Decimal(detail["exit"]["stop_at_exit"]) == Decimal("2.38")
    assert Decimal(detail["exit"]["peak"]) == Decimal("2.70")


def test_broker_stop_replacement_waits_at_least_five_seconds(tmp_path, day):
    h = build_harness(tmp_path, day)
    pos = enter_call(h)
    trade_id = pos.trade_id
    first_stop_id = pos.broker_stop_order_id
    # Only 2 seconds after entry: trailing stop jumps to 2.38, broker replacement must wait.
    q = new_quote(h, at_ny(day, 9, 51, 2), "2.68", "2.72")  # mid 2.70
    h.engine.on_quote(q)
    assert h.engine.position.manager.stop == Decimal("2.38")
    assert h.engine.position.broker_stop_price == Decimal("1.53")
    assert h.engine.position.broker_stop_order_id == first_stop_id
    roles = [o["role"] for o in h.journal.get_orders(trade_id)]
    assert "BROKER_STOP_REPLACE" not in roles

    h.clock.set(at_ny(day, 9, 51, 8))
    h.engine.tick()
    assert h.engine.position.broker_stop_price == Decimal("2.38")
    assert h.engine.position.broker_stop_order_id != first_stop_id
    roles = [o["role"] for o in h.journal.get_orders(trade_id)]
    assert roles.count("BROKER_STOP_REPLACE") == 1
    assert any(e["event_type"] == "BROKER_STOP_REPLACED" for e in h.journal.get_events(trade_id))


def test_broker_stop_fills_while_cancel_is_pending_creates_exactly_one_exit(tmp_path, day):
    h = build_harness(tmp_path, day)
    pos = enter_call(h)
    trade_id = pos.trade_id
    h.broker.scenario["stop_fill_on_cancel"] = True
    h.broker.scenario["stop_fill_price"] = "1.50"
    q = new_quote(h, at_ny(day, 10, 2), "1.49", "1.51")  # mid 1.50 <= 1.53 stop
    h.engine.on_quote(q)
    assert h.engine.position is None
    closed = closed_trades(h)
    assert len(closed) == 1
    assert closed[0]["exit_reason"] == "BROKER_STOP"
    assert Decimal(closed[0]["exit_price"]) == Decimal("1.50")
    orders = h.journal.get_orders(trade_id)
    assert not any(o["role"] in {"EXIT_LIMIT", "EXIT_MARKET"} for o in orders)
    assert any(o["role"] == "BROKER_STOP" and o["status"] == "filled" for o in orders)
    # Further quotes after flat must not make another exit.
    q2 = new_quote(h, at_ny(day, 10, 3), "1.00", "1.02")
    h.engine.on_quote(q2)
    assert len(closed_trades(h)) == 1
    assert len(h.journal.get_orders(trade_id)) == len(orders)


def test_broker_stop_can_fill_on_its_own(tmp_path, day):
    h = build_harness(tmp_path, day)
    pos = enter_call(h)
    trade_id = pos.trade_id
    filled = h.broker.fill_broker_stop(price="1.50")
    assert filled is not None and filled.status == "filled"
    h.clock.set(at_ny(day, 10, 1, 2))
    h.engine.tick()
    assert h.engine.position is None
    trade = closed_trades(h)[0]
    assert trade["exit_reason"] == "BROKER_STOP"
    orders = h.journal.get_orders(trade_id)
    assert not any(o["role"] in {"EXIT_LIMIT", "EXIT_MARKET"} for o in orders)


def test_rejected_broker_stop_keeps_software_stop(tmp_path, day):
    h = build_harness(tmp_path, day, scenario={"reject_stops": True})
    pos = enter_call(h)
    trade_id = pos.trade_id
    assert h.engine.position is not None
    assert h.engine.position.broker_stop_active is False
    assert h.engine.position.broker_stop_order_id is None
    assert h.engine.position.manager.stop == Decimal("1.53")
    events = h.journal.get_events(trade_id)
    assert any(e["event_type"] == "BROKER_STOP_REJECTED" for e in events)
    state = h.journal.get_bot_state()
    assert any("PROTECTIVE STOP REJECTED" in w["message"] for w in state["warnings"])
    detail = trade_bundle(h, trade_id)["trade"]["detail"]
    assert "Broker rejected" in detail["order"]["stop_plan"]["broker_stop_absent_reason"]
    q = new_quote(h, at_ny(day, 10, 2), "1.51", "1.53")  # mid 1.52 <= stop
    h.engine.on_quote(q)
    assert h.engine.position is None
    assert closed_trades(h)[0]["exit_reason"] == "STOP_INITIAL"
    bundle = trade_bundle(h, trade_id)
    assert check_trade_completeness(bundle["trade"], bundle["trade"]["detail"], bundle["events"], bundle["snapshots"]) == []


def test_required_broker_stop_rejection_closes_at_once(tmp_path, day):
    cfg = make_config(safety__require_broker_stop=True)
    h = build_harness(tmp_path, day, config=cfg, scenario={"reject_stops": True})
    send_call_signal(h)
    assert h.engine.position is None
    closed = closed_trades(h)
    assert len(closed) == 1
    assert closed[0]["exit_reason"] == "BROKER_STOP_UNAVAILABLE"
    events = h.journal.get_events(closed[0]["id"])
    assert any(e["event_type"] == "BROKER_STOP_REJECTED" for e in events)
    assert any(e["event_type"] == "EXIT_FILLED" for e in events)
    bundle = trade_bundle(h, closed[0]["id"])
    assert check_trade_completeness(bundle["trade"], bundle["trade"]["detail"], bundle["events"], bundle["snapshots"]) == []


# ---------------------------------------------------------------------------
# Entry fills and timeouts
# ---------------------------------------------------------------------------


def test_partial_entry_fill_sets_quantity_stop_and_trade_size(tmp_path, day):
    h = build_harness(tmp_path, day, scenario={"entry_fill": "partial", "entry_fill_ratio": "0.5"})
    pos = enter_call(h)
    trade_id = pos.trade_id
    assert pos.qty == 2
    assert pos.requested_qty == 4
    assert pos.initial_stop == Decimal("1.53")
    assert h.broker.positions[CALL].qty == Decimal("2")
    stop_order = h.broker.orders[pos.broker_stop_order_id]
    assert stop_order.qty == 2
    trade = h.journal.store.fetchone("SELECT * FROM trades WHERE id=?", (trade_id,))
    assert trade["qty"] == 2
    entry_order = [o for o in h.journal.get_orders(trade_id) if o["role"] == "ENTRY_LIMIT"][-1]
    assert entry_order["filled_qty"] == 2
    assert entry_order["status"] == "canceled"
    detail = trade_bundle(h, trade_id)["trade"]["detail"]
    assert detail["order"]["quantity"] == 2
    assert detail["order"]["requested_quantity"] == 4


def test_entry_timeout_without_fill_rejects_signal(tmp_path, day):
    h = build_harness(tmp_path, day, scenario={"entry_fill": "none"})
    feed_flat(h, 9, 45, 5)
    ts = at_ny(day, 9, 50)
    set_quote(h, ts + timedelta(minutes=1))
    h.engine.on_bar(flat(ts, "100.50"))
    assert h.engine.position is None
    assert h.journal.store.fetchall("SELECT * FROM trades") == []
    sig = h.journal.store.fetchone("SELECT * FROM signals ORDER BY id DESC LIMIT 1")
    assert sig["reason"] == "REJECTED_ENTRY_UNFILLED"
    assert sig["taken"] == 0
    assert h.clock.sleeps, "entry timeout should have slept in short poll steps"


def test_three_bar_late_signal_is_never_taken(tmp_path, day):
    h = build_harness(tmp_path, day)
    feed_flat(h, 9, 45, 5)
    ts = at_ny(day, 9, 50)
    # The signal bar closed at 09:51. The clock is now 09:56, five minutes late.
    set_quote(h, at_ny(day, 9, 56))
    h.engine.on_bar(flat(ts, "100.50"))
    assert h.engine.position is None
    sig = h.journal.store.fetchone("SELECT * FROM signals ORDER BY id DESC LIMIT 1")
    assert sig["reason"] == "REJECTED_DATA_STALE"


def test_out_of_order_bar_is_ignored(tmp_path, day):
    h = build_harness(tmp_path, day)
    enter_call(h)
    before = h.journal.store.fetchone("SELECT COUNT(*) AS n FROM signals")["n"]
    h.clock.set(at_ny(day, 10, 2))
    h.engine.on_bar(flat(at_ny(day, 9, 40), "99.0"))
    after = h.journal.store.fetchone("SELECT COUNT(*) AS n FROM signals")["n"]
    assert after == before


# ---------------------------------------------------------------------------
# Data staleness
# ---------------------------------------------------------------------------


def test_stale_quote_warns_then_exits_data_stale(tmp_path, day):
    h = build_harness(tmp_path, day)
    pos = enter_call(h)
    trade_id = pos.trade_id
    h.clock.set(at_ny(day, 9, 51, 31))
    h.engine.tick()
    assert h.engine.position is not None
    events = h.journal.get_events(trade_id)
    assert any(e["event_type"] == "DATA_STALE_WARNING" for e in events)
    h.clock.set(at_ny(day, 9, 52, 31))
    h.engine.tick()
    assert h.engine.position is None
    trade = closed_trades(h)[0]
    assert trade["exit_reason"] == "DATA_STALE"
    bundle = trade_bundle(h, trade_id)
    assert check_trade_completeness(bundle["trade"], bundle["trade"]["detail"], bundle["events"], bundle["snapshots"]) == []


def test_invalid_quotes_are_ignored_and_flagged(tmp_path, day):
    h = build_harness(tmp_path, day)
    pos = enter_call(h)
    trade_id = pos.trade_id
    before_mark = pos.last_mark
    q = new_quote(h, at_ny(day, 9, 51, 2), "0.00", "2.00")
    h.engine.on_quote(q)
    assert h.engine.position is not None
    assert h.engine.position.last_mark == before_mark
    assert any(e["event_type"] == "INVALID_QUOTE_IGNORED" for e in h.journal.get_events(trade_id))
    # A crossed quote is also ignored.
    q = new_quote(h, at_ny(day, 9, 51, 3), "2.10", "2.00")
    h.engine.on_quote(q)
    assert h.engine.position.last_mark == before_mark


# ---------------------------------------------------------------------------
# Daily loss, EOD, opposite signal, cooldown
# ---------------------------------------------------------------------------


def test_daily_loss_trips_flattens_persists_restart_and_resets_next_session(tmp_path, day):
    next_day = day + timedelta(days=1)
    cfg = make_config(risk__daily_loss_limit_pct=Decimal("0.005"))  # $500 limit
    h = build_harness(tmp_path, day, config=cfg, extra_days=(next_day,))
    pos = enter_call(h)
    trade_id = pos.trade_id
    q = new_quote(h, at_ny(day, 10, 1, 5), "0.69", "0.71")  # mark 0.70; unrealized -$536
    h.engine.on_quote(q)
    assert h.engine.position is None
    trade = closed_trades(h)[0]
    assert trade["exit_reason"] == "DAILY_LOSS_LIMIT"
    assert h.engine.risk.stopped_for_day is True
    assert h.engine.risk.stopped_reason == "DAILY_LOSS_LIMIT"
    bundle = trade_bundle(h, trade_id)
    assert check_trade_completeness(bundle["trade"], bundle["trade"]["detail"], bundle["events"], bundle["snapshots"]) == []

    # Restart: the lock survives.
    engine2 = Engine(cfg, h.broker, h.journal, h.engine.schedule, clock=h.clock, sleep_fn=h.clock.sleep)
    engine2.initialize(day)
    assert engine2.risk.stopped_for_day is True
    assert engine2.risk.stopped_reason == "DAILY_LOSS_LIMIT"
    assert engine2.risk.entry_block_reason(at_ny(day, 14, 0)) == "REJECTED_DAILY_LIMIT"

    # Next session: the lock resets.
    engine2.initialize(next_day)
    assert engine2.risk.stopped_for_day is False
    assert engine2.risk.stopped_reason is None
    assert engine2.risk.realized_pnl == 0


def test_end_of_day_flatten(tmp_path, day):
    h = build_harness(tmp_path, day)
    pos = enter_call(h)
    trade_id = pos.trade_id
    h.clock.set(at_ny(day, 15, 40))
    h.engine.tick()
    assert h.engine.position is None
    assert closed_trades(h)[0]["exit_reason"] == "END_OF_DAY"
    bundle = trade_bundle(h, trade_id)
    assert check_trade_completeness(bundle["trade"], bundle["trade"]["detail"], bundle["events"], bundle["snapshots"]) == []
    assert "END_OF_DAY" in bundle["trade"]["detail"]["exit"]["plain_english"] or "flatten" in bundle["trade"]["detail"]["exit"]["plain_english"]


def test_opposite_signal_closes_without_same_bar_reversal(tmp_path, day):
    h = build_harness(tmp_path, day)
    enter_call(h)
    # Fresh option quote, then a bearish cross bar. The previous bar was above all four lines.
    ts = at_ny(day, 10, 2)
    set_quote(h, ts + timedelta(minutes=1), "2.00", "2.04")
    h.engine.on_quote(BrokerQuote(CALL, ts + timedelta(minutes=1), Decimal("2.00"), Decimal("2.04")))
    assert h.engine.position is not None
    h.engine.on_bar(flat(ts, "98.00"))
    assert h.engine.position is None
    closed = closed_trades(h)
    assert len(closed) == 1
    assert closed[0]["exit_reason"] == "OPPOSITE_SIGNAL"
    latest = h.journal.store.fetchone("SELECT * FROM signals ORDER BY id DESC LIMIT 1")
    assert latest["direction"] == "PUT"
    assert latest["reason"] == "REJECTED_CLOSING_PREVIOUS"
    assert latest["taken"] == 0


def test_cooldown_after_stop_exit_rejects_next_cross(tmp_path, day):
    h = build_harness(tmp_path, day)
    pos = enter_call(h)
    # Stop out at 10:02.
    q = new_quote(h, at_ny(day, 10, 2), "1.50", "1.52")
    h.engine.on_quote(q)
    assert h.engine.position is None
    assert closed_trades(h)[0]["exit_reason"] == "STOP_INITIAL"
    # A fresh cross down at 10:03 would be a put, but the stop cooldown is 5 minutes.
    ts = at_ny(day, 10, 3)
    set_quote(h, ts + timedelta(minutes=1), "2.00", "2.04", PUT)
    h.engine.on_bar(flat(ts, "98.00"))
    assert h.engine.position is None
    sig = h.journal.store.fetchone("SELECT * FROM signals ORDER BY id DESC LIMIT 1")
    assert sig["direction"] == "PUT"
    assert sig["reason"] == "REJECTED_COOLDOWN"
    assert sig["taken"] == 0


# ---------------------------------------------------------------------------
# Exit re-pricing fallback
# ---------------------------------------------------------------------------


def test_exit_limit_reprices_three_times_then_uses_market_order(tmp_path, day):
    h = build_harness(tmp_path, day)
    pos = enter_call(h)
    trade_id = pos.trade_id
    h.broker.scenario.update({
        "exit_limit_fill": False,
        "exit_limit_fill_after_reprices": None,
        "exit_requires_market": False,
        "exit_market_fill": True,
        "exit_market_fill_price": "1.50",
    })
    q = new_quote(h, at_ny(day, 10, 2), "1.49", "1.51")  # mid 1.50, stop triggers
    h.engine.on_quote(q)
    assert h.engine.position is None
    trade = closed_trades(h)[0]
    assert trade["exit_reason"] == "STOP_INITIAL"
    assert Decimal(trade["exit_price"]) == Decimal("1.50")
    orders = h.journal.get_orders(trade_id)
    roles = [o["role"] for o in orders]
    assert roles.count("EXIT_LIMIT_REPRICE") == 3
    assert "EXIT_MARKET" in roles
    market = [o for o in orders if o["role"] == "EXIT_MARKET" and o["status"] == "filled"]
    assert len({o["order_id"] for o in market}) == 1 and market[0]["order_type"] == "market"
    # Each limit/reprice used bid minus one tick.
    for o in orders:
        if o["role"] in {"EXIT_LIMIT", "EXIT_LIMIT_REPRICE"} and o["limit_price"]:
            assert Decimal(o["limit_price"]) == Decimal("1.48")
    bundle = trade_bundle(h, trade_id)
    assert check_trade_completeness(bundle["trade"], bundle["trade"]["detail"], bundle["events"], bundle["snapshots"]) == []


# ---------------------------------------------------------------------------
# Reconciliation and restart
# ---------------------------------------------------------------------------


def test_reconcile_flattens_orphan_broker_position(tmp_path, day):
    h = build_harness(tmp_path, day)
    h.broker.set_position(CALL, 2, "2.00")
    set_quote_no_clock = h.broker.set_quote(CALL, "1.95", "2.00", at_ny(day, 10, 0))
    h.engine.reconcile_startup()
    assert h.engine.position is None
    assert h.broker.positions == {}
    assert h.journal.store.fetchall("SELECT * FROM trades") == []
    external = h.journal.store.fetchall("SELECT * FROM orders")
    assert len(external) == 1
    assert external[0]["role"] == "ORPHAN_CLOSE" and external[0]["status"] == "filled"


def test_reconcile_closes_db_trade_when_broker_position_is_missing(tmp_path, day):
    h = build_harness(tmp_path, day)
    pos = enter_call(h)
    trade_id = pos.trade_id
    # Simulate the broker position disappearing outside the bot.
    h.broker.positions.clear()
    h.clock.set(at_ny(day, 10, 5))
    h.engine.reconcile(h.clock.now)
    assert h.engine.position is None
    trade = h.journal.store.fetchone("SELECT * FROM trades WHERE id=?", (trade_id,))
    assert trade["status"] == "CLOSED"
    assert trade["exit_reason"] == "RECONCILED"
    bundle = trade_bundle(h, trade_id)
    assert any(e["event_type"] == "RECONCILED" for e in bundle["events"])
    assert check_trade_completeness(bundle["trade"], bundle["trade"]["detail"], bundle["events"], bundle["snapshots"]) == []


def test_reconcile_cancels_stale_orders_from_earlier_sessions(tmp_path, day):
    h = build_harness(tmp_path, day)
    stale = BrokerOrder(
        id="stale-order-1", client_order_id="old", symbol=CALL, side="sell", qty=1,
        order_type="limit", status="new", limit_price=Decimal("9.99"),
        submitted_at=at_ny(day - timedelta(days=1), 14, 0),
    )
    h.broker.add_open_order(stale)
    h.engine.reconcile_startup()
    assert h.broker.orders["stale-order-1"].status == "canceled"
    rows = h.journal.store.fetchall("SELECT * FROM orders WHERE role='STALE_ORDER'")
    assert rows and rows[0]["order_id"] == "stale-order-1"


def test_restart_resumes_open_trade_and_manages_it(tmp_path, day):
    h = build_harness(tmp_path, day)
    pos = enter_call(h)
    trade_id = pos.trade_id
    saved_stop_id = pos.broker_stop_order_id
    saved_broker_stop_price = pos.broker_stop_price
    # A new process starts with the same database and broker.
    engine2 = Engine(
        h.cfg, h.broker, h.journal, h.engine.schedule, clock=h.clock, sleep_fn=h.clock.sleep,
        stop_file=tmp_path / "runtime" / "STOP", control_dir=tmp_path / "runtime" / "control",
    )
    engine2.initialize(day)
    engine2.reconcile_startup()
    assert engine2.position is not None
    assert engine2.position.trade_id == trade_id
    assert engine2.position.manager.stop == Decimal("1.53")
    assert engine2.position.broker_stop_order_id == saved_stop_id
    assert engine2.position.broker_stop_price == saved_broker_stop_price
    assert any(e["event_type"] == "RECONCILED" for e in h.journal.get_events(trade_id))
    # The resumed engine still exits on the software stop.
    q = new_quote_from_broker(h, at_ny(day, 10, 2), "1.49", "1.51")
    engine2.on_quote(q)
    assert engine2.position is None
    assert closed_trades(h)[0]["exit_reason"] == "STOP_INITIAL"
    bundle = trade_bundle(h, trade_id)
    assert check_trade_completeness(bundle["trade"], bundle["trade"]["detail"], bundle["events"], bundle["snapshots"]) == []


def new_quote_from_broker(h: Harness, ts, bid, ask, symbol=CALL):
    h.clock.set(ts)
    h.broker.set_quote(symbol, bid, ask, ts)
    return BrokerQuote(symbol, ts, Decimal(bid), Decimal(ask))
