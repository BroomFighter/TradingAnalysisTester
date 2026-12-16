"""TradingView paper workflow tests: links, manual fills, chase guard, venue."""
from __future__ import annotations

import pytest

from backend.config import load_config
from backend.db import Database
from backend.paper import PaperAccount
from backend.risk.profiles import load_profiles
from backend.tradingview import chart_link, tv_symbol


@pytest.fixture
def paper(tmp_path):
    cfg = load_config()
    db = Database(tmp_path / "test.sqlite3")
    profile = load_profiles(cfg)["ftmo_2step"]
    return cfg, PaperAccount(cfg, db, profile)


def _signal(cfg, symbol="BTC", entry=None, stop=None):
    spec = cfg.symbol(symbol)
    price = entry if entry is not None else 40000.0
    return {
        "id": 1, "symbol": symbol, "direction": "BUY", "strategy": "A",
        "entry": price, "stop": stop if stop is not None else price - 400.0,
        "tp1": price + 600.0, "tp2": price + 1200.0, "atr": 400.0, "status": "ACTIONABLE",
    }


def test_tradingview_symbol_and_link():
    cfg = load_config()
    assert tv_symbol(cfg.symbol("BTC")) == "BINANCE:BTCUSDT"
    assert tv_symbol(cfg.symbol("EURUSD")) == "FX:EURUSD"
    link = chart_link(cfg.symbol("BTC"))
    assert link["url"].startswith("https://www.tradingview.com/chart/?symbol=BINANCE%3ABTCUSDT")
    assert "interval=60" in link["url"]


def test_manual_fill_saves_venue(tmp_path):
    cfg = load_config()
    db = Database(tmp_path / "fills.sqlite3")
    account = PaperAccount(cfg, db, load_profiles(cfg)["ftmo_2step"])
    signal = _signal(cfg, "BTC", entry=40000.0, stop=39600.0)
    result = account.open_from_signal(signal, fill_price=40010.0, lots=0.0001,
                                      venue="tradingview_paper")
    assert result["ok"], result.get("error")
    row = db.one("SELECT * FROM paper_trades WHERE id=?", (result["trade_id"],))
    assert row["venue"] == "tradingview_paper"
    assert abs(row["entry"] - 40010.0) < 1e-9


def test_chase_guard_refuses_far_fill(tmp_path):
    cfg = load_config()
    db = Database(tmp_path / "chase.sqlite3")
    account = PaperAccount(cfg, db, load_profiles(cfg)["ftmo_2step"])
    signal = _signal(cfg, "BTC", entry=40000.0, stop=39600.0)
    result = account.open_from_signal(signal, fill_price=40500.0, venue="tradingview_paper")
    assert not result["ok"]
    assert "Do not chase" in result["error"]


def test_wrong_side_stop_is_refused(tmp_path):
    cfg = load_config()
    db = Database(tmp_path / "side.sqlite3")
    account = PaperAccount(cfg, db, load_profiles(cfg)["ftmo_2step"])
    signal = _signal(cfg, "BTC", entry=40000.0, stop=40400.0)
    result = account.open_from_signal(signal, fill_price=40000.0, venue="tradingview_paper")
    assert not result["ok"]
    assert "stop must be below" in result["error"]


def test_watch_only_signal_refuses_fill(tmp_path):
    cfg = load_config()
    db = Database(tmp_path / "watch.sqlite3")
    account = PaperAccount(cfg, db, load_profiles(cfg)["ftmo_2step"])
    signal = _signal(cfg, "BTC", entry=40000.0, stop=39600.0)
    signal["status"] = "WATCH ONLY"
    result = account.open_from_signal(signal, fill_price=40000.0, venue="tradingview_paper")
    assert not result["ok"]
    assert "WATCH ONLY" in result["error"]
    assert db.one("SELECT COUNT(*) AS n FROM paper_trades")["n"] == 0


def test_blocked_signal_refuses_fill(tmp_path):
    cfg = load_config()
    db = Database(tmp_path / "blocked.sqlite3")
    account = PaperAccount(cfg, db, load_profiles(cfg)["ftmo_2step"])
    signal = _signal(cfg, "BTC", entry=40000.0, stop=39600.0)
    signal["status"] = "BLOCKED"
    result = account.open_from_signal(signal, fill_price=40000.0, venue="tradingview_paper")
    assert not result["ok"]
    assert db.one("SELECT COUNT(*) AS n FROM paper_trades")["n"] == 0
