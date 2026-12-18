"""Tests for the latest eight-item revision.

Strategy enabled flags, D two-year holdout, strategy-settings hash reset,
verified cost tick + x1.5 stress run, D challenge simulator on Today,
paper-vs-backtest weekly scoreboard.
"""
from __future__ import annotations

import copy
import datetime as dt
import shutil

import pandas as pd
import pytest

from backend.backtest.engine import Backtester, d_holdout_split, stress_survival
from backend.backtest.metrics import Trade
from backend.config import load_config, strategy_settings_hash, update_symbol_costs
from backend.db import Database
from backend.risk.profiles import load_profiles

CFG = load_config()
PROFILES = load_profiles(CFG)
PROFILE = PROFILES["ftmo_2step"]


def _trade(day: pd.Timestamp, r: float, strategy: str = "D",
           symbol: str = "EURUSD") -> Trade:
    when = day.to_pydatetime()
    return Trade(
        symbol=symbol, strategy=strategy, direction="BUY", entry_time=when,
        exit_time=when, entry=100.0, exit=100.0 + r, stop=99.0, tp1=None, tp2=None,
        lots=1.0, risk_cash=500.0, pnl=r * 500.0, r_multiple=r, exit_reason="test",
    )


def test_strategy_enabled_flags_and_all_filter():
    from backend.strategies.core import Signal, enabled_strategy_codes, filter_enabled_signals

    s = CFG.raw["strategy"]
    assert s["trend_pullback"]["enabled"] is True
    assert s["breakout_retest"]["enabled"] is False
    assert s["range_reversion"]["enabled"] is False
    assert s["daily_trend"]["enabled"] is True
    assert enabled_strategy_codes(CFG.raw) == ["A", "D"]

    when = dt.datetime(2025, 1, 1, tzinfo=dt.timezone.utc)
    sigs = [
        Signal(symbol="EURUSD", market="forex", direction="BUY", strategy=code,
               timeframe="H1", candle_time=when, entry=1.1, stop=1.0, tp1=1.2,
               tp2=1.3, atr=0.01)
        for code in ("A", "B", "C", "D")
    ]
    kept = filter_enabled_signals(sigs, CFG.raw)
    assert [sig.strategy for sig in kept] == ["A", "D"]


def test_d_holdout_segments_and_95_range():
    first = pd.Timestamp("2018-01-01T00:00:00Z")
    last = pd.Timestamp("2024-01-01T00:00:00Z")
    trades = [
        _trade(pd.Timestamp("2019-06-01T00:00:00Z"), 0.5),
        _trade(pd.Timestamp("2020-01-01T00:00:00Z"), 0.7),
        _trade(pd.Timestamp("2021-06-01T00:00:00Z"), 0.1),
        _trade(pd.Timestamp("2021-07-01T00:00:00Z"), -0.2),
        _trade(pd.Timestamp("2023-06-01T00:00:00Z"), 1.2),
        _trade(pd.Timestamp("2023-07-01T00:00:00Z"), -0.4),
        _trade(pd.Timestamp("2023-08-01T00:00:00Z"), 0.3),
        # A non-D trade in the holdout must not enter the D split.
        _trade(pd.Timestamp("2023-09-01T00:00:00Z"), 5.0, strategy="A"),
    ]
    out = d_holdout_split(trades, first, last, int(CFG.backtest.get("bootstrap_resamples", 5000)))
    assert out["available"] is True
    holdout_start = pd.Timestamp(out["holdout_start"])
    assert holdout_start.year == 2022 and holdout_start.month == 1
    assert out["in_sample"]["trades"] == 2
    assert out["out_of_sample"]["trades"] == 2
    assert out["holdout"]["trades"] == 3
    assert out["holdout"]["expectancy_r"] == pytest.approx((1.2 - 0.4 + 0.3) / 3, abs=1e-3)
    for seg in ("in_sample", "out_of_sample", "holdout"):
        boot = out[seg]["bootstrap"]
        assert set(("low", "high", "resamples")) <= set(boot)
        assert boot["low"] <= out[seg]["expectancy_r"] <= boot["high"]

    # Only about two years stored: a two-year holdout would leave nothing to tune on.
    short = d_holdout_split(trades, pd.Timestamp("2022-01-01T00:00:00Z"),
                            pd.Timestamp("2024-01-01T00:00:00Z"), 500)
    assert short["available"] is False
    assert "2-year holdout" in short["reason"]


def test_strategy_hash_is_stable_and_changes_with_settings():
    raw_a = copy.deepcopy(CFG.raw)
    raw_b = copy.deepcopy(CFG.raw)
    h = strategy_settings_hash(raw_a)
    assert h == strategy_settings_hash(raw_b)
    raw_b["strategy"]["daily_trend"]["tp2_r"] = 9.0
    assert strategy_settings_hash(raw_b) != h
    raw_c = copy.deepcopy(CFG.raw)
    raw_c["strategy"]["breakout_retest"]["enabled"] = True
    assert strategy_settings_hash(raw_c) != h


def test_gate_status_resets_when_strategy_settings_change(tmp_path):
    from backend.validation import build_validation_view

    cfg = load_config()
    db = Database(tmp_path / "gate.sqlite3")

    class Store:
        def load(self, symbol, tf):
            return None

    current_hash = strategy_settings_hash(cfg.raw)
    saved = {
        "status": "WATCH ONLY",
        "out_of_sample_trades": 12,
        "expectancy_r": 0.1,
        "profit_factor": 1.1,
        "bootstrap": {"low": -0.1, "high": 0.3, "resamples": 5000},
        "strategy_settings_hash": current_hash,
        "evidence": {"bars": 0, "run_at": "2026-01-01T00:00:00+00:00"},
    }
    db.set_setting("validation:EURUSD", saved)
    view = build_validation_view(cfg, db, None, Store(), "EURUSD")
    assert view["gate"]["status"] == "WATCH ONLY"
    assert view["needs_rerun"] is False

    cfg.raw["strategy"]["daily_trend"]["tp2_r"] = 9.0
    view2 = build_validation_view(cfg, db, None, Store(), "EURUSD")
    assert view2["gate"]["status"] == "NO GATE RUN"
    assert view2["needs_rerun"] is True
    assert view2["gate"]["settings_changed"] is True
    assert "settings" in view2["history"]["note"].lower()
    assert all(not c["passes"] for c in view2["gate"]["checks"])


def test_verified_cost_flag_and_stress_costs(tmp_path):
    shutil.copy("symbols.yaml", tmp_path / "symbols.yaml")
    row = update_symbol_costs("EURUSD", 3, 2, "per_lot", 7.0, verified=False,
                              root=tmp_path)
    assert row["costs_verified"] is False
    row = update_symbol_costs("EURUSD", 3, 2, "per_lot", 7.0, verified=True,
                              root=tmp_path)
    assert row["costs_verified"] is True

    spec = CFG.symbol("EURUSD")
    base = Backtester(CFG, spec, PROFILE)
    stress = Backtester(CFG, spec, PROFILE, cost_multiplier=1.5)
    assert stress.default_options is True
    assert stress.study_only_cost is True
    assert stress._fee(2.0, 1.10) == pytest.approx(base._fee(2.0, 1.10) * 1.5)
    when = dt.datetime(2025, 1, 1, 1, tzinfo=dt.timezone.utc)
    from backend.strategies.core import Signal

    sig = Signal(symbol="EURUSD", market="forex", direction="BUY", strategy="A",
                 timeframe="H1", candle_time=when, entry=1.10, stop=1.095,
                 tp1=1.11, tp2=1.12, atr=0.002, created_at=when)
    pos_base = base._enter(sig, 1.10, when, 1, spread=base.spread_ticks * spec.tick_size)
    pos_stress = stress._enter(
        sig, 1.10, when, 1, spread=stress.spread_ticks * spec.tick_size * 1.5)
    assert pos_base is not None and pos_stress is not None
    assert pos_stress["spread"] == pytest.approx(pos_base["spread"] * 1.5)

    good = {"trades": 20, "expectancy_r": 0.1, "profit_factor": 1.3,
            "bootstrap": {"low": 0.02}}
    before = {"trades": 20, "expectancy_r": 0.2, "profit_factor": 1.5,
              "bootstrap": {"low": 0.05}}
    assert stress_survival(before, good, 1.2) is True
    bad = dict(good, expectancy_r=-0.01)
    assert stress_survival(before, bad, 1.2) is False


def test_challenge_simulator_expected_months():
    from backend.backtest.montecarlo import simulate_challenge

    trades = []
    start = dt.datetime(2025, 1, 1, tzinfo=dt.timezone.utc)
    for day in range(25):
        for hour in range(2):
            when = start + dt.timedelta(days=day, hours=hour + 1)
            trades.append(Trade(
                symbol="EURUSD", strategy="D", direction="BUY", entry_time=when,
                exit_time=when, entry=1.1, exit=1.1, stop=1.09, tp1=None, tp2=None,
                lots=1.0, risk_cash=500.0, pnl=250.0, r_multiple=0.5, exit_reason="test",
            ))
    sim = simulate_challenge(trades, PROFILE, initial=100_000.0, risk_levels=(1.0,),
                             runs=300, max_days=252, seed=7)
    row = sim["levels"][0]
    assert row["pass_pct"] == 100.0
    assert row["daily_breach_pct"] == 0.0 and row["max_breach_pct"] == 0.0
    assert row["expected_months"] is not None and 0 < row["expected_months"] <= 12
    empty = simulate_challenge([], PROFILE, risk_levels=(1.0,), runs=10)
    assert empty["levels"] == [] and empty["note"]


def test_today_d_challenge_plain_english():
    from backend.today import build_today

    risk = {
        "account": {"initial": 100000.0, "equity": 99000.0},
        "headroom": 4000.0, "lockout": False,
        "limits": {"trades_per_day": 5, "loss_streak": 3, "risk_pct_per_trade": 0.5},
        "account_trades_today": 0, "account_loss_streak": 0,
    }
    rows = [
        {"symbol": "EURUSD", "risk_pct": 0.5, "trades": 40,
         "simulation": {"source_trades": 40, "max_days": 252, "levels": [
             {"risk_pct": 0.5, "pass_pct": 12.5, "daily_breach_pct": 10.0,
              "max_breach_pct": 20.0, "neither_pct": 57.5, "expected_months": 3.2}]}},
        {"symbol": "XAUUSD", "risk_pct": 0.5, "trades": 0,
         "simulation": {"source_trades": 0, "levels": []}},
    ]
    out = build_today(risk=risk, signals=[], events=[], no_trade={}, checklist=[],
                      now_dubai="10:00", d_challenge=rows)
    items = out["d_challenge"]["rows"]
    eur = next(r for r in items if r["symbol"] == "EURUSD")
    assert "12.5%" in eur["plain"] and "+10%" in eur["plain"]
    assert "3.2" in eur["plain"] and "month" in eur["plain"].lower()
    xau = next(r for r in items if r["symbol"] == "XAUUSD")
    assert "no trades" in xau["plain"].lower()
    assert out["d_challenge"]["note"]


def test_paper_vs_backtest_scoreboard_and_weekly_update(tmp_path):
    from backend.scoreboard import build_scoreboard

    cfg = load_config()
    db = Database(tmp_path / "score.sqlite3")
    db.set_setting("validation:EURUSD", {
        "status": "WATCH ONLY", "out_of_sample_trades": 120,
        "expectancy_r": 0.11, "profit_factor": 1.25,
        "bootstrap": {"low": 0.02, "high": 0.2},
    })
    db.set_setting("backtest:EURUSD", {"out_of_sample": {
        "trades": 120, "expectancy_r": 0.11, "profit_factor": 1.25, "win_rate": 0.48,
    }})
    rows = [
        # planned 1.1000, actual 1.1004 -> +0.0004 = 0.08R (risk distance 0.0050)
        (1, "EURUSD", 1.1000, 1.1004, 1.0950, 0.4, 200.0, 8.5,
         "2026-12-14T10:00:00+00:00"),
        (2, "EURUSD", 1.1000, 1.0998, 1.0950, -0.2, -100.0, 8.5,
         "2026-12-15T10:00:00+00:00"),
        # previous week
        (3, "EURUSD", 1.0950, 1.0952, 1.0900, 0.5, 250.0, 8.5,
         "2026-12-08T10:00:00+00:00"),
    ]
    for (trade_id, sym, planned, entry, stop, r, pnl, cost, closed) in rows:
        db.execute(
            """INSERT INTO paper_trades
               (id, signal_id, symbol, direction, strategy, lots, entry, stop, tp1, tp2,
                opened_at, closed_at, exit_price, pnl, r_multiple, status, profile,
                risk_cash, tp1_done, venue, planned_entry, cost_total)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (trade_id, None, sym, "BUY", "D", 1.0, entry, stop, None, None,
             closed, closed, entry + r * (entry - stop), pnl, r, "CLOSED", "ftmo_2step",
             500.0, 0, "tradingview", planned, cost),
        )
    out = build_scoreboard(cfg, db, ["EURUSD"])
    totals = out["totals"]
    assert totals["paper_trades"] == 3
    assert totals["avg_r"] == pytest.approx((0.4 - 0.2 + 0.5) / 3, abs=1e-3)
    assert totals["win_rate"] == pytest.approx(2 / 3, abs=1e-3)
    assert totals["costs"] == pytest.approx(25.5)
    fill = out["fills"][0]
    assert fill["planned_entry"] == pytest.approx(1.1000)
    assert fill["actual_entry"] == pytest.approx(1.1004)
    assert fill["fill_diff_r"] == pytest.approx(0.08, abs=1e-3)
    sym = out["symbols"][0]
    assert sym["symbol"] == "EURUSD"
    assert sym["backtest"]["out_of_sample_trades"] == 120
    assert sym["backtest"]["expectancy_r"] == pytest.approx(0.11)
    assert sym["backtest"]["win_rate"] == pytest.approx(0.48)
    assert sym["paper"]["trades"] == 3
    weeks = {w["week"]: w for w in out["weekly"]}
    assert "2026-W50" in weeks and "2026-W51" in weeks
    assert weeks["2026-W51"]["trades"] == 2
    assert out["updated_week"] == "2026-W51"
    assert out["note"]


def test_paper_stores_planned_entry_and_total_costs(tmp_path):
    from backend.paper import PaperAccount

    db = Database(tmp_path / "paper.sqlite3")
    paper = PaperAccount(CFG, db, PROFILE, 100_000.0)
    payload = {
        "id": None, "symbol": "EURUSD", "direction": "BUY", "strategy": "D",
        "status": "ACTIONABLE", "entry": 1.1000, "stop": 1.0950, "tp1": 1.1050,
        "tp2": 1.1100, "atr": 0.0020,
    }
    res = paper.open_from_signal(payload, lots=1.0)
    assert res["ok"], res
    row = db.one("SELECT * FROM paper_trades WHERE id=?", (res["trade_id"],))
    assert row["planned_entry"] == pytest.approx(1.1000)
    paper.manual_close(res["trade_id"], 1.1000)
    closed = db.one("SELECT * FROM paper_trades WHERE id=?", (res["trade_id"],))
    assert closed["cost_total"] > 0
