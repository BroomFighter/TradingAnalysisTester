from __future__ import annotations

import json
import re
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from bot.broker.base import BrokerAccount
from bot.broker.fake_broker import FakeBroker
from bot.clock import SessionSchedule, TradingDay
from bot.config import AppConfig
from bot.engine import Engine
from bot.journal import Journal
from bot.models import OptionContractInfo
from bot.settings import load_settings
from web.app import create_app

from conftest import ROOT, FakeClock, at_ny, make_bar

CALL = "QQQ261218C00100000"
TOKEN = "test-token-1234567890abcdef"


def flat(ts, close, volume="1000"):
    return make_bar(ts, close, open_=close, high=close, low=close, volume=volume)


def build_harness(tmp_path, day):
    runtime = tmp_path / "runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    schedule = SessionSchedule([TradingDay.normal(day), TradingDay.normal(day + timedelta(days=1))])
    clock = FakeClock(at_ny(day, 9, 30))
    contracts = [OptionContractInfo(CALL, "QQQ", day + timedelta(days=1), Decimal("100"), "call")]
    broker = FakeBroker(
        account=BrokerAccount(
            equity=Decimal("100000"), last_equity=Decimal("100000"),
            options_buying_power=Decimal("100000"), options_trading_level=3,
        ),
        contracts=contracts,
        calendar=[TradingDay.normal(day), TradingDay.normal(day + timedelta(days=1))],
        now_fn=clock,
        scenario={"entry_fill_price": "2.04", "exit_limit_fill": True},
    )
    journal = Journal(runtime / "qqq_pilot.db", runtime)
    engine = Engine(
        AppConfig(), broker, journal, schedule, clock=clock, sleep_fn=clock.sleep,
        stop_file=runtime / "STOP", control_dir=runtime / "control",
    )
    engine.initialize(day)
    return engine, broker, journal, clock, runtime


def quote(broker, clock, ts, bid, ask, symbol=CALL):
    clock.set(ts)
    return broker.set_quote(symbol, bid, ask, ts)


def enter_call(engine, broker, clock, day):
    for i in range(5):
        ts = at_ny(day, 9, 45) + timedelta(minutes=i)
        close_time = ts + timedelta(minutes=1)
        q = quote(broker, clock, close_time, "2.00", "2.04")
        engine.on_bar(flat(ts, "100"))
        assert engine.position is None
    ts = at_ny(day, 9, 50)
    quote(broker, clock, ts + timedelta(minutes=1), "2.00", "2.04")
    engine.on_bar(flat(ts, "100.50"))
    assert engine.position is not None
    return engine.position


def seed_closed_trade(tmp_path, day):
    engine, broker, journal, clock, runtime = build_harness(tmp_path, day)
    pos = enter_call(engine, broker, clock, day)
    trade_id = pos.trade_id
    engine.on_quote(quote(broker, clock, at_ny(day, 10, 1, 10), "2.43", "2.47"))  # profit lock arms
    engine.on_quote(quote(broker, clock, at_ny(day, 10, 2, 10), "2.66", "2.70"))  # trailing stop arms
    engine.on_quote(quote(broker, clock, at_ny(day, 10, 3, 10), "2.34", "2.38"))  # hits trailing stop
    assert engine.position is None
    # A fresh bar after the exit keeps the feed fresh for status checks.
    engine.on_bar(flat(at_ny(day, 10, 3), "100.50"))
    engine.tick(at_ny(day, 10, 4))
    closed = journal.store.fetchone("SELECT * FROM trades WHERE id=?", (trade_id,))
    assert closed["status"] == "CLOSED" and closed["exit_reason"] == "TRAILING"
    # Add a rejected signal so the Signals page and summary include rejected ones.
    rejected_ts = at_ny(day, 10, 10).isoformat()
    journal.store.execute(
        "INSERT INTO signals (ts, session_date, direction, close, reason, taken, detail_json) VALUES (?,?,?,?,?,?,?)",
        (
            rejected_ts, day.isoformat(), "PUT", "100.1", "REJECTED_COOLDOWN", 0,
            json.dumps({"direction": "PUT", "guards": [{"guard": "RISK_GUARDS", "passed": False, "note": "cooldown after stop"}]}),
        ),
    )
    journal.store.close()
    return runtime, trade_id


def seed_open_trade(tmp_path, day):
    engine, broker, journal, clock, runtime = build_harness(tmp_path, day)
    pos = enter_call(engine, broker, clock, day)
    engine.on_quote(quote(broker, clock, at_ny(day, 10, 0, 30), "2.20", "2.24"))
    now = at_ny(day, 10, 1)
    engine.tick(now)
    return engine, broker, journal, clock, runtime, pos.trade_id, now


@pytest.fixture
def settings(tmp_path):
    return load_settings(
        {
            "DASHBOARD_TOKEN": TOKEN,
            "ALLOWED_ORIGINS": "https://good.example,http://127.0.0.1:8000",
            "QQQ_RUNTIME_DIR": str(tmp_path / "runtime"),
            "ALPACA_API_KEY": "DO_NOT_LEAK_KEY",
            "ALPACA_SECRET_KEY": "DO_NOT_LEAK_SECRET",
        },
        load_env_file=False,
    )


def make_client(settings, runtime, **kwargs):
    app = create_app(settings, runtime_dir=runtime, **kwargs)
    client = TestClient(app)
    client.headers.update({"Authorization": f"Bearer {TOKEN}"})
    return app, client


def test_health_and_static_shell_are_public_and_safe(settings, tmp_path, day):
    runtime, _ = seed_closed_trade(tmp_path, day)
    app, client = make_client(settings, runtime)
    anon = TestClient(app)
    health = anon.get("/health")
    assert health.status_code == 200
    body = health.json()
    assert body == {"status": "ok", "service": "qqq-pilot-api", "paper_only": True, "database": True}
    assert "DO_NOT_LEAK" not in health.text and TOKEN not in health.text

    index = anon.get("/")
    assert index.status_code == 200
    html = index.text
    assert "QQQ Pilot" in html and "PAPER ONLY" in html
    assert "https://cdnjs.cloudflare.com/ajax/libs/lightweight-charts/5.4.0/lightweight-charts.standalone.production.js" in html
    assert "http://" not in html.split("lightweight-charts/5.4.0")[0][-80:]  # pinned script URL uses https
    assert "<script>" not in html and "onclick=" not in html and "style=" not in html
    assert 'name="viewport"' in html
    assert "DO_NOT_LEAK" not in html and TOKEN not in html

    js = anon.get("/static/app.js")
    assert js.status_code == 200
    assert ".innerHTML" not in js.text and "document.write" not in js.text and "eval(" not in js.text
    assert "insertAdjacentHTML" not in js.text
    assert "textContent" in js.text and "/api/command" in js.text and "X-Confirm" in js.text
    css = anon.get("/static/style.css")
    assert css.status_code == 200 and 'html[data-theme="light"]' in css.text


def test_api_requires_bearer_token(settings, tmp_path, day):
    runtime, _ = seed_closed_trade(tmp_path, day)
    app, client = make_client(settings, runtime)
    anon = TestClient(app)
    for path in ("/api/status", "/api/signals", "/api/trades", "/api/trades/1", f"/api/summary/{day.isoformat()}"):
        response = anon.get(path)
        assert response.status_code == 401, path
        assert response.headers.get("www-authenticate") == "Bearer"
    assert anon.get("/api/status", headers={"Authorization": "Bearer wrong-token"}).status_code == 401
    assert anon.get("/api/status", headers={"Authorization": TOKEN}).status_code == 401  # must say Bearer
    assert client.get("/api/status").status_code == 200


def test_cors_only_allows_configured_origins(settings, tmp_path, day):
    runtime, _ = seed_closed_trade(tmp_path, day)
    app, client = make_client(settings, runtime)
    good = client.get("/api/status", headers={"Origin": "https://good.example"})
    assert good.status_code == 200
    assert good.headers.get("access-control-allow-origin") == "https://good.example"
    bad = client.get("/api/status", headers={"Origin": "https://evil.example"})
    assert bad.status_code == 403
    assert "access-control-allow-origin" not in bad.headers
    preflight = client.options(
        "/api/command",
        headers={
            "Origin": "https://good.example",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type,x-confirm",
        },
    )
    assert preflight.status_code == 200
    assert preflight.headers.get("access-control-allow-origin") == "https://good.example"
    allowed_headers = preflight.headers.get("access-control-allow-headers", "").lower()
    assert "authorization" in allowed_headers and "x-confirm" in allowed_headers


def test_strict_security_headers_on_all_responses(settings, tmp_path, day):
    runtime, _ = seed_closed_trade(tmp_path, day)
    app, client = make_client(settings, runtime)
    anon = TestClient(app)
    for response in (anon.get("/"), anon.get("/health"), anon.get("/api/status"), client.get("/api/status")):
        csp = response.headers.get("content-security-policy", "")
        assert "default-src 'self'" in csp
        assert "script-src 'self' https://cdnjs.cloudflare.com" in csp
        script_directive = csp.split("script-src", 1)[1].split(";", 1)[0]
        assert "unsafe-inline" not in script_directive and "unsafe-eval" not in script_directive
        # Only inline style attributes are allowed (Lightweight Charts positions its canvas with element.style).
        # Inline <style> elements and all inline scripts stay blocked.
        assert "style-src-elem 'self' 'sha256-3pRED1tOXas1FXFoPb9TGCjmYe9XQsmO9OV23khV2nY='" in csp
        assert "style-src-attr 'unsafe-inline'" in csp
        assert "style-src 'self' 'unsafe-inline'" not in csp
        assert "frame-ancestors 'none'" in csp and "object-src 'none'" in csp
        assert response.headers.get("x-content-type-options") == "nosniff"
        assert response.headers.get("x-frame-options") == "DENY"
        assert response.headers.get("referrer-policy") == "no-referrer"
        assert "DO_NOT_LEAK" not in response.text
    assert client.get("/api/status").headers.get("cache-control") == "no-store"


def test_rate_limit_returns_429_with_retry_after(settings, tmp_path, day):
    runtime, _ = seed_closed_trade(tmp_path, day)
    app, client = make_client(settings, runtime, rate_limit=3, rate_window=60)
    assert client.get("/health").status_code == 200
    assert client.get("/health").status_code == 200
    assert client.get("/health").status_code == 200
    blocked = client.get("/health")
    assert blocked.status_code == 429
    assert int(blocked.headers.get("retry-after", "0")) >= 1


def test_status_and_trades_endpoints_read_real_journal_data(settings, tmp_path, day):
    runtime, trade_id = seed_closed_trade(tmp_path, day)
    app, client = make_client(settings, runtime, now_fn=lambda: at_ny(day, 10, 4))
    status = client.get("/api/status")
    assert status.status_code == 200
    data = status.json()
    assert data["paper_only"] is True and data["bot_alive"] is True
    assert data["state"]["status"] == "WAITING FOR A SIGNAL"
    assert data["state"]["mode"] == "paper"
    assert data["heartbeat_both"] and "/" in data["heartbeat_both"]
    assert data["open_trade"] is None
    assert Decimal(data["risk"]["day_pnl"]) != Decimal("0")  # the closed trade has a result
    assert Decimal(data["risk"]["daily_limit_dollars"]) == Decimal("1000.00")
    assert "DO_NOT_LEAK" not in status.text

    trades = client.get("/api/trades").json()
    assert trades["count"] == 1
    summary = trades["trades"][0]
    assert summary["id"] == trade_id and summary["status"] == "CLOSED"
    assert summary["exit_reason"] == "TRAILING"
    assert summary["entry_plain_english"] and summary["exit_plain_english"]
    assert summary["entry_time_both"] and "EST" in summary["entry_time_both"] and "+04" in summary["entry_time_both"]
    assert client.get(f"/api/trades?date={day.isoformat()}").json()["count"] == 1
    assert client.get(f"/api/trades?date={(day - timedelta(days=3)).isoformat()}").json()["count"] == 0
    assert client.get("/api/trades?status=OPEN").json()["count"] == 0
    assert client.get("/api/trades?status=CLOSED").json()["count"] == 1


def test_trade_detail_has_full_story_and_chart_series(settings, tmp_path, day):
    runtime, trade_id = seed_closed_trade(tmp_path, day)
    app, client = make_client(settings, runtime)
    response = client.get(f"/api/trades/{trade_id}")
    assert response.status_code == 200
    data = response.json()
    assert data["trade"]["id"] == trade_id and data["trade"]["status"] == "CLOSED"
    detail = data["detail"]
    for key in ("why", "order", "exit", "holding"):
        assert key in detail
    assert detail["why"]["plain_english"] and detail["order"]["stop_plan"]["initial_stop"]
    assert detail["exit"]["reason"] == "TRAILING" and detail["exit"]["r_multiple"]
    assert data["events"] and any(e["event_type"] == "STOP_RAISED" for e in data["events"])
    assert data["snapshots"] and data["orders"]
    assert any(o["role"] == "ENTRY_LIMIT" for o in data["orders"])
    assert any(o["role"] == "EXIT_LIMIT" or o["role"] == "EXIT_MARKET" for o in data["orders"])
    chart = data["chart"]
    assert len(chart["qqq_bars"]) > 0
    first_bar = chart["qqq_bars"][0]
    assert first_bar["time"] and first_bar["ema9"] is not None and first_bar["vwap"] is not None
    assert len(chart["option_series"]) >= 2
    assert any(s["mark"] and s["stop"] for s in chart["option_series"])
    assert len(chart["stop_changes"]) >= 2
    stops = [Decimal(change["stop"]) for change in chart["stop_changes"]]
    assert stops == sorted(stops)  # stop changes only rise
    assert chart["markers"]["entry"]["time"] and chart["markers"]["entry"]["price"]
    assert chart["markers"]["exit"]["time"]
    assert client.get("/api/trades/999999").status_code == 404


def test_open_trade_status_and_commands_are_processed_by_engine(settings, tmp_path, day):
    engine, broker, journal, clock, runtime, trade_id, now = seed_open_trade(tmp_path, day)
    try:
        app, client = make_client(settings, runtime, now_fn=lambda: now)
        status = client.get("/api/status").json()
        assert status["bot_alive"] is True
        assert status["state"]["status"] == "IN A TRADE"
        open_trade = status["open_trade"]
        assert open_trade["id"] == trade_id and open_trade["contract_symbol"] == CALL
        assert open_trade["stop_plan"]["initial_stop"] == "1.53"
        assert open_trade["latest_snapshot"]["mark"] is not None
        assert open_trade["entry_plain_english"]

        # Missing or wrong X-Confirm is rejected and creates no file.
        assert client.post("/api/command", json={"command": "pause"}).status_code == 400
        wrong = client.post("/api/command", json={"command": "pause"}, headers={"X-Confirm": "no"})
        assert wrong.status_code == 400
        assert not (runtime / "control").exists() or not list((runtime / "control").glob("*.json"))
        # Invalid command and bad body.
        assert client.post("/api/command", json={"command": "sell_everything"}, headers={"X-Confirm": "yes"}).status_code == 422

        queued = client.post("/api/command", json={"command": "pause"}, headers={"X-Confirm": "yes"})
        assert queued.status_code == 202
        body = queued.json()
        assert body["ok"] is True and body["command"] == "pause" and body["bot_alive"] is True
        files = list((runtime / "control").glob("*.json"))
        assert len(files) == 1
        payload = json.loads(files[0].read_text(encoding="utf-8"))
        assert payload["command"] == "pause" and payload["source"] == "dashboard"

        # The real engine consumes the dashboard command file on its next tick.
        engine.tick(now + timedelta(seconds=1))
        assert engine.paused is True
        command_row = journal.store.fetchone("SELECT command, source, status FROM commands ORDER BY id DESC LIMIT 1")
        assert command_row == {"command": "pause", "source": "dashboard", "status": "executed"}
        assert not any((runtime / "control").glob("*.json"))
        assert list((runtime / "control" / "processed").glob("*.json"))

        # Flatten also works through the same file queue.
        flatten = client.post("/api/command", json={"command": "flatten"}, headers={"X-Confirm": "yes"})
        assert flatten.status_code == 202
        engine.tick(now + timedelta(seconds=2))
        assert engine.position is None or engine.position.exit_in_progress
        last_command = journal.store.fetchone("SELECT command, status FROM commands ORDER BY id DESC LIMIT 1")
        assert last_command["command"] == "flatten"
    finally:
        journal.store.close()


def test_signals_and_summary_include_rejected_signals(settings, tmp_path, day):
    runtime, _ = seed_closed_trade(tmp_path, day)
    app, client = make_client(settings, runtime)
    signals = client.get("/api/signals").json()["signals"]
    reasons = {s["reason"] for s in signals}
    assert "TAKEN" in reasons and "REJECTED_COOLDOWN" in reasons
    rejected = [s for s in signals if s["reason"] == "REJECTED_COOLDOWN"][0]
    assert rejected["taken"] is False and rejected["ts_both"]
    assert rejected["detail"]["guards"][0]["guard"] == "RISK_GUARDS"
    assert client.get(f"/api/signals?date={day.isoformat()}").json()["count"] == len(signals)
    assert client.get("/api/signals?limit=1").json()["count"] == 1
    assert client.get("/api/signals?limit=0").status_code == 422

    summary_response = client.get(f"/api/summary/{day.isoformat()}")
    assert summary_response.status_code == 200
    summary = summary_response.json()
    assert summary["session_date"] == day.isoformat()
    assert summary["daily"]["session_date"] == day.isoformat()
    assert summary["daily"]["summary"]
    assert len(summary["trades"]) == 1
    assert summary["risk"] is not None and summary["risk"]["session_date"] == day.isoformat()
    assert any(s["reason"] == "TAKEN" for s in summary["signals"])
    assert any(s["reason"] == "REJECTED_COOLDOWN" for s in summary["signals"])
    assert client.get(f"/api/summary/{(day - timedelta(days=7)).isoformat()}").status_code == 404
    assert client.get("/api/summary/not-a-date").status_code == 422


def test_database_connection_is_read_only_and_keys_never_leak(settings, tmp_path, day):
    runtime, trade_id = seed_closed_trade(tmp_path, day)
    app, client = make_client(settings, runtime)
    for path in ("/api/status", "/api/signals", "/api/trades", f"/api/trades/{trade_id}", f"/api/summary/{day.isoformat()}"):
        response = client.get(path)
        assert response.status_code == 200
        assert "DO_NOT_LEAK" not in response.text
        assert TOKEN not in response.text
    assert "paper" in client.get("/api/status").text.lower()
    store = app.state.store
    assert store is not None and store.read_only is True
    with pytest.raises(RuntimeError):
        store.execute("DELETE FROM trades")
    # Still there after the attempted write.
    assert client.get(f"/api/trades/{trade_id}").status_code == 200


def test_missing_database_returns_503_and_health_stays_up(tmp_path):
    settings = load_settings({"DASHBOARD_TOKEN": TOKEN}, load_env_file=False)
    app = create_app(settings, runtime_dir=tmp_path / "empty_runtime")
    client = TestClient(app)
    client.headers.update({"Authorization": f"Bearer {TOKEN}"})
    health = client.get("/health")
    assert health.status_code == 200 and health.json()["database"] is False
    response = client.get("/api/status")
    assert response.status_code == 503 and "not created yet" in response.json()["detail"]
    assert client.post("/api/command", json={"command": "pause"}, headers={"X-Confirm": "yes"}).status_code == 202


def test_app_refuses_to_start_without_a_strong_dashboard_token(tmp_path):
    settings = load_settings({}, load_env_file=False)
    with pytest.raises(ValueError, match="DASHBOARD_TOKEN"):
        create_app(settings, runtime_dir=tmp_path)
    settings2 = load_settings({"DASHBOARD_TOKEN": "change-me-to-a-long-random-string"}, load_env_file=False)
    with pytest.raises(ValueError, match="DASHBOARD_TOKEN"):
        create_app(settings2, runtime_dir=tmp_path)
