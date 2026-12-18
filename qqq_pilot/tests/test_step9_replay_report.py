from __future__ import annotations

import json
import re
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

import bot.replay as replay_module
from bot.broker.base import BrokerAccount
from bot.broker.fake_broker import FakeBroker
from bot.clock import SessionSchedule, TradingDay
from bot.config import AppConfig, load_config
from bot.engine import Engine
from bot.journal import Journal
from bot.models import OptionContractInfo
from bot.replay import (
    build_signal_report,
    compute_atr_by_index,
    format_replay_text,
    format_report_text,
    load_replay_bars,
    parse_date_range,
    replay_strategy,
)
from bot.settings import load_settings
from bot.__main__ import main

from conftest import ROOT, FakeClock, at_ny, make_bar

CALL = "QQQ261218C00100000"


class FakeMarket:
    def __init__(self, bars):
        self.bars = list(bars)
        self.calls = []

    def get_bars(self, start, end, symbol="QQQ"):
        self.calls.append((start, end, symbol))
        return list(self.bars)


class FakeCalendarBroker:
    def __init__(self, days):
        self.days = list(days)
        self.calls = []

    def get_calendar(self, start=None, end=None):
        self.calls.append((start, end))
        return [d for d in self.days if (start is None or d.date >= start) and (end is None or d.date <= end)]


def make_flat_then_cross_bars(day):
    # 60 flat bars 09:30-10:29, then a call cross at 10:30, then a rising path to 11:00.
    bars = []
    base = at_ny(day, 9, 30)
    for i in range(91):
        ts = base + timedelta(minutes=i)
        if i < 60:
            close = "100"
        elif i == 60:
            close = "100.5"
        else:
            close = str(Decimal("100.5") + Decimal("0.05") * Decimal(i - 60))
        close_d = Decimal(close)
        bars.append(make_bar(ts, close_d, open_="100", high=max(Decimal("101"), close_d + Decimal("0.1")), low=min(Decimal("99"), close_d - Decimal("0.1")), volume="1000"))
    return bars


def test_replay_strategy_emits_fresh_call_and_put_and_does_not_look_ahead(day):
    config = AppConfig()
    bars = []
    start = at_ny(day, 9, 30)
    for i in range(60):
        bars.append(make_bar(start + timedelta(minutes=i), "100", open_="100", high="101", low="99"))
    cross_up = make_bar(at_ny(day, 10, 30), "100.5", open_="100", high="101", low="99")
    cross_down = make_bar(at_ny(day, 10, 31), "99", open_="100.5", high="100", low="98")
    bars.extend([cross_up, cross_down])
    signals = replay_strategy(bars, config, day, day)
    assert [(s.timestamp, s.direction) for s in signals] == [
        (at_ny(day, 10, 30), "CALL"),
        (at_ny(day, 10, 31), "PUT"),
    ]
    assert all(s.reason == "READY_FOR_GUARDS" for s in signals)
    first = signals[0]
    assert first.close == Decimal("100.5")
    assert first.previous_close == Decimal("100")
    assert first.indicators["ema9"] < first.close and first.indicators["vwap"] < first.close

    # Truncating the future bars must not change the earlier signal.
    early_only = replay_strategy(bars[:-2] + [bars[-2]], config, day, day)
    assert len(early_only) == 1
    assert early_only[0].timestamp == first.timestamp and early_only[0].direction == first.direction
    assert early_only[0].indicators == first.indicators

    # Signals outside the requested range are excluded even when warmup bars are present.
    assert replay_strategy(bars, config, day + timedelta(days=1), day + timedelta(days=1)) == []


def test_load_replay_bars_keeps_rth_bars_and_three_warmup_days(day):
    schedule = SessionSchedule([TradingDay.normal(day)])
    warm_days = schedule.previous_trading_days(day, 3)
    assert len(warm_days) == 3
    raw = []
    for d in warm_days:
        raw.append(make_bar(at_ny(d.date, 10, 0), "100"))
        raw.append(make_bar(at_ny(d.date, 8, 0), "99"))  # pre-market, not regular hours
    raw.extend([
        make_bar(at_ny(day, 9, 30), "100"),
        make_bar(at_ny(day, 15, 59), "101"),
        make_bar(at_ny(day, 16, 0), "102"),  # after the close, excluded
    ])
    market = FakeMarket(raw)
    data = load_replay_bars(market, day, day, schedule)
    assert len(data.warmup_bars) == 3
    assert all(to_date(b.timestamp) == warm_days[0].date for b in data.warmup_bars[:1])
    assert [b.timestamp for b in data.replay_bars] == [at_ny(day, 9, 30), at_ny(day, 15, 59)]
    start, end, symbol = market.calls[0]
    assert symbol == "QQQ"
    assert start == warm_days[0].open
    assert end == schedule.day_for(day).close


def to_date(value):
    from bot.clock import to_ny

    return to_ny(value).date()


def test_atr14_and_directional_moves_in_atr_units_are_exact(day):
    base = at_ny(day, 9, 30)
    bars = []
    for i in range(45):
        ts = base + timedelta(minutes=i)
        if i <= 13:
            close = Decimal("100")
        elif i == 14:
            close = Decimal("100.5")  # fresh CALL cross, TR = 2
        elif i == 19:
            close = Decimal("102.5")  # +5 minutes: +2.00 = +1.0 ATR
        elif i == 29:
            close = Decimal("98.5")   # +15 minutes: -2.00 = -1.0 ATR
        elif i == 44:
            close = Decimal("103.5")  # +30 minutes: +3.00 = +1.5 ATR
        else:
            close = Decimal("100.5") if i > 14 else Decimal("100")
        bars.append(make_bar(ts, close, open_="100", high=max(Decimal("101"), close + Decimal("0.1")), low=min(Decimal("99"), close - Decimal("0.1"))))
    atr = compute_atr_by_index(bars)
    assert atr[:13] == [None] * 13
    assert atr[13] == Decimal("2")
    assert atr[14] == Decimal("2")
    signals = replay_strategy(bars, AppConfig(), day, day)
    assert signals and signals[0].timestamp == at_ny(day, 9, 44) and signals[0].direction == "CALL"
    report = build_signal_report([signals[0]], bars, start_date=day, end_date=day, random_samples=5, seed=7)
    row = report.rows[0]
    assert row.atr == Decimal("2")
    assert row.atr_units[5] == Decimal("1")
    assert row.atr_units[15] == Decimal("-1")
    assert row.atr_units[30] == Decimal("1.5")
    assert [s.horizon for s in report.summaries] == [5, 15, 30]
    assert report.summaries[0].signal_n == 1 and report.summaries[0].signal_avg == Decimal("1")
    assert report.random_samples_requested == 5 and report.random_candidates > 5
    # Deterministic random baseline: same seed gives the same summary.
    report2 = build_signal_report([signals[0]], bars, start_date=day, end_date=day, random_samples=5, seed=7)
    assert report.summaries == report2.summaries
    # A late signal lacks later bars: horizons are N/A, not invented.
    late = build_signal_report([signals[0]], bars[:20], start_date=day, end_date=day, random_samples=2, seed=7)
    assert late.rows[0].atr_units[5] is not None
    assert late.rows[0].atr_units[15] is None and late.rows[0].atr_units[30] is None


def test_report_text_states_qqq_not_option_profits_and_shows_baseline(day):
    bars = make_flat_then_cross_bars(day)
    config = load_config(ROOT / "config.yaml")
    signals = replay_strategy(bars, config, day, day)
    assert len(signals) == 1 and signals[0].timestamp == at_ny(day, 10, 30) and signals[0].direction == "CALL"
    data = type("D", (), {"start_date": day, "end_date": day, "replay_bars": bars, "warmup_bars": []})()
    replay_text = format_replay_text(data, signals)
    assert "does not simulate option fills" in replay_text
    assert "CALL" in replay_text and "10:30" in replay_text and "IEX" in replay_text
    report = build_signal_report(signals, bars, start_date=day, end_date=day, random_samples=50, seed=1)
    text = format_report_text(report)
    assert "NOT option profits" in text
    assert "Random baseline" in text and "ATR(14)" in text
    assert "+5 min" in text and "+15 min" in text and "+30 min" in text
    row = report.rows[0]
    assert row.atr == Decimal("2")
    assert row.atr_units[5] == Decimal("0.125")
    assert row.atr_units[15] == Decimal("0.375")
    assert row.atr_units[30] == Decimal("0.75")
    assert "+0.125" in text and "+0.375" in text and "+0.750" in text


def test_parse_date_range_rejects_bad_dates():
    assert parse_date_range("2026-12-01", "2026-12-02") == (date(2026, 12, 1), date(2026, 12, 2))
    with pytest.raises(ValueError):
        parse_date_range("2026-12-02", "2026-12-01")
    with pytest.raises(ValueError):
        parse_date_range("12/01/2026", "2026-12-02")


def test_replay_and_report_commands_need_keys_and_work_with_fake_clients(tmp_path, monkeypatch, capsys, day):
    monkeypatch.chdir(tmp_path)
    for name in ("ALPACA_API_KEY", "ALPACA_SECRET_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("QQQ_CONFIG", str(ROOT / "config.yaml"))
    assert main(["replay", "--start", day.isoformat(), "--end", day.isoformat()]) == 1
    out = capsys.readouterr().out
    assert "ALPACA_API_KEY" in out and "PAPER keys" in out
    assert main(["report", "--start", day.isoformat(), "--end", day.isoformat()]) == 1
    assert "ALPACA_SECRET_KEY" in capsys.readouterr().out

    bars = make_flat_then_cross_bars(day)
    days = [TradingDay.normal(day)]
    monkeypatch.setenv("ALPACA_API_KEY", "paper-key")
    monkeypatch.setenv("ALPACA_SECRET_KEY", "paper-secret")
    monkeypatch.setattr(replay_module, "AlpacaBroker", lambda *a, **k: FakeCalendarBroker(days))
    monkeypatch.setattr(replay_module, "AlpacaMarketData", lambda *a, **k: FakeMarket(bars))

    assert main(["replay", "--start", day.isoformat(), "--end", day.isoformat()]) == 0
    replay_out = capsys.readouterr().out
    assert "CALL" in replay_out and "READY (would fire)" in replay_out
    assert "does not simulate option fills" in replay_out and "IEX" in replay_out

    assert main(["report", "--start", day.isoformat(), "--end", day.isoformat()]) == 0
    report_out = capsys.readouterr().out
    assert "NOT option profits" in report_out and "Random baseline" in report_out
    assert "+0.125" in report_out and "+0.750" in report_out

    assert main(["replay", "--start", "not-a-date", "--end", day.isoformat()]) == 1
    assert "YYYY-MM-DD" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# Acceptance 16: same strategy, exits and journal in replay and live paper mode
# ---------------------------------------------------------------------------


def run_engine_cycle(runtime_root: Path, day: date):
    runtime = runtime_root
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

    def flat(ts, close):
        return make_bar(ts, close, open_=close, high=close, low=close, volume="1000")

    bars = []
    for i in range(5):
        ts = at_ny(day, 9, 45) + timedelta(minutes=i)
        clock.set(ts + timedelta(minutes=1))
        broker.set_quote(CALL, "2.00", "2.04", ts + timedelta(minutes=1))
        bar = flat(ts, "100")
        bars.append(bar)
        engine.on_bar(bar)
    ts = at_ny(day, 9, 50)
    clock.set(ts + timedelta(minutes=1))
    broker.set_quote(CALL, "2.00", "2.04", ts + timedelta(minutes=1))
    cross = flat(ts, "100.50")
    bars.append(cross)
    engine.on_bar(cross)
    assert engine.position is not None

    for quote_ts, bid, ask in (
        (at_ny(day, 10, 1, 10), "2.43", "2.47"),
        (at_ny(day, 10, 2, 10), "2.66", "2.70"),
        (at_ny(day, 10, 3, 10), "2.34", "2.38"),
    ):
        clock.set(quote_ts)
        q = broker.set_quote(CALL, bid, ask, quote_ts)
        engine.on_quote(q)
    assert engine.position is None
    trade = journal.store.fetchone("SELECT * FROM trades ORDER BY id LIMIT 1")
    bundle = journal.get_trade_bundle(trade["id"])
    cards_path = runtime / "trade_cards" / f"trade_{trade['id']:04d}.md"
    card = cards_path.read_text(encoding="utf-8")
    result = {
        "bars": bars,
        "trade": trade,
        "events": [(e["ts"], e["event_type"], e["message"]) for e in bundle["events"]],
        "snapshots": [
            {k: s.get(k) for k in ("ts", "kind", "qqq_price", "option_bid", "option_ask", "mark", "pnl_dollars", "pnl_pct", "peak", "stop", "stop_rule", "distance_to_stop", "ema9", "ema21", "ema50", "vwap")}
            for s in bundle["snapshots"]
        ],
        "orders": [
            {k: o.get(k) for k in ("role", "order_id", "symbol", "side", "qty", "order_type", "status", "limit_price", "stop_price", "filled_qty", "filled_avg_price")}
            for o in bundle["orders"]
        ],
        "signals": journal.store.fetchall("SELECT ts, session_date, direction, close, reason, taken FROM signals ORDER BY id"),
        "card": card,
    }
    journal.store.close()
    return result


def test_strategy_exits_and_journal_are_identical_in_replay_and_live_paper_mode(tmp_path, day):
    live = run_engine_cycle(tmp_path / "live_paper", day)
    replay = run_engine_cycle(tmp_path / "replay", day)

    # The replay strategy code finds the same entry signal that the live paper engine took.
    replay_signals = replay_strategy(live["bars"], AppConfig(), day, day)
    assert len(replay_signals) == 1
    assert replay_signals[0].timestamp == at_ny(day, 9, 50) and replay_signals[0].direction == "CALL"
    taken = [s for s in live["signals"] if s["taken"] == 1]
    assert len(taken) == 1 and taken[0]["ts"] == replay_signals[0].timestamp.isoformat()
    assert taken[0]["direction"] == replay_signals[0].direction

    # Strategy, exits and journal results are identical on the same bars and quotes.
    for key in ("entry_time", "entry_price", "exit_time", "exit_price", "exit_reason", "pnl", "pnl_pct", "r_multiple", "status", "qty", "contract_symbol"):
        assert live["trade"][key] == replay["trade"][key], key
    assert live["trade"]["exit_reason"] == "TRAILING"
    assert live["events"] == replay["events"]
    assert live["snapshots"] == replay["snapshots"]
    assert live["orders"] == replay["orders"]
    assert live["signals"] == replay["signals"]
    # Client order ids are random by design; everything else in the card is identical.
    normalize = lambda text: re.sub(r"qp-[A-Z]-[0-9a-f]+", "qp-<unique>", text)
    assert normalize(live["card"]) == normalize(replay["card"])
    assert len(live["events"]) >= 4 and len(live["snapshots"]) >= 2
