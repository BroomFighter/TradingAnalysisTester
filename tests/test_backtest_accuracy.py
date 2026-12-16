"""Regression tests for R multiples, account-currency conversion and trade management."""
from __future__ import annotations

import datetime as dt

import pandas as pd
import pytest

from backend.backtest.engine import Backtester
from backend.backtest.metrics import Trade
from backend.config import load_config
from backend.risk.profiles import load_profiles
from backend.strategies.core import Signal
from tests.conftest import make_h1, make_h4

CFG = load_config()
PROFILES = load_profiles(CFG)
PROFILE = PROFILES["ftmo_2step"]


def _forex_signal(symbol: str, entry: float, stop: float, tp1: float, tp2: float,
                  when: dt.datetime, atr: float = 0.5) -> Signal:
    return Signal(
        symbol=symbol, market="forex", direction="BUY", strategy="A", timeframe="H1",
        candle_time=when, entry=entry, stop=stop, tp1=tp1, tp2=tp2, atr=atr,
        created_at=when,
    )


def _bar(time: str, open_: float, high: float, low: float, close: float) -> pd.Series:
    return pd.Series({
        "time": pd.Timestamp(time), "open": open_, "high": high, "low": low, "close": close,
        "volume": 10.0,
    })


def test_quote_currency_trade_loss_is_one_risk_unit():
    """A stop-out on USDJPY must be about -1R in account currency, not -150R."""
    spec = CFG.symbol("USDJPY")
    bt = Backtester(CFG, spec, PROFILE)
    when = dt.datetime(2025, 1, 1, 1, tzinfo=dt.timezone.utc)
    sig = _forex_signal("USDJPY", 150.00, 149.70, 150.45, 150.90, when)
    pos = bt._enter(sig, 150.00, when, 1, spread=0.0)
    assert pos is not None
    assert 0 < pos["risk_cash"] <= 500.0
    trade = bt._close(pos, 149.70, when, "stop", spec, bt.commission)
    assert -1.25 <= trade.r_multiple <= -0.75, (
        f"stop-out R was {trade.r_multiple:.2f}; PnL {trade.pnl:.2f} vs risk {trade.risk_cash:.2f}"
    )
    assert -600.0 <= trade.pnl <= -300.0


def test_jpy_cross_trade_uses_usd_conversion_rate():
    """EURJPY PnL is in JPY. With USDJPY at 150, a stop-out must be about -1R."""
    spec = CFG.symbol("EURJPY")
    rate_frame = pd.DataFrame({
        "time": pd.to_datetime(["2025-01-01T00:00:00Z", "2025-01-02T00:00:00Z"]),
        "rate": [150.0, 150.0],
    })
    bt = Backtester(CFG, spec, PROFILE, rate_frame=rate_frame)
    when = dt.datetime(2025, 1, 1, 1, tzinfo=dt.timezone.utc)
    sig = _forex_signal("EURJPY", 160.00, 159.50, 160.75, 161.50, when, atr=0.2)
    pos = bt._enter(sig, 160.00, when, 1, spread=0.0)
    assert pos is not None
    assert 0 < pos["risk_cash"] <= 500.0
    trade = bt._close(pos, 159.50, when, "stop", spec, bt.commission)
    assert -1.25 <= trade.r_multiple <= -0.75, (
        f"stop-out R was {trade.r_multiple:.2f}; PnL {trade.pnl:.2f} vs risk {trade.risk_cash:.2f}"
    )


def test_tp1_runner_stop_closes_all_remaining_lots():
    """After TP1 closes half, a stop closes the other half and records ONE trade."""
    spec = CFG.symbol("EURUSD")
    bt = Backtester(CFG, spec, PROFILE)
    when = dt.datetime(2025, 1, 1, 1, tzinfo=dt.timezone.utc)
    sig = _forex_signal("EURUSD", 1.1000, 1.0950, 1.1050, 1.1100, when, atr=0.002)
    pos = bt._enter(sig, 1.1000, when, 1, spread=0.0)
    assert pos is not None
    initial = pos["initial_lots"]
    trades: list[Trade] = []
    tp1_bar = pd.DataFrame([_bar("2025-01-01T01:00:00Z", 1.1000, 1.1060, 1.0998, 1.1055)])
    pos2 = bt._manage(pos, tp1_bar, None, 0, trades)
    assert pos2 is not None and pos2["tp1_done"] is True
    assert trades == []
    stop_bar = pd.DataFrame([_bar("2025-01-01T02:00:00Z", 1.1040, 1.1045, 1.0995, 1.0997)])
    closed = bt._manage(pos2, stop_bar, None, 0, trades)
    assert closed is None and len(trades) == 1
    assert trades[0].lots == pytest.approx(initial)
    assert "TP1" in trades[0].exit_reason and "stop" in trades[0].exit_reason.lower()


def test_entry_bar_is_managed_only_once(monkeypatch):
    """A market fill at the next open must not manage that entry bar twice."""
    spec = CFG.symbol("EURUSD")
    h1 = make_h1(400)
    h4 = make_h4(h1)
    entry = float(h1["open"].iloc[216])
    sig = Signal(
        symbol="EURUSD", market="forex", direction="BUY", strategy="A", timeframe="H1",
        candle_time=dt.datetime(2025, 1, 1, 10, tzinfo=dt.timezone.utc),
        entry=entry, stop=entry - 0.3, tp1=entry + 10.0, tp2=entry + 20.0, atr=1.0,
        created_at=dt.datetime(2025, 1, 1, 10, tzinfo=dt.timezone.utc),
    )
    monkeypatch.setattr("backend.backtest.engine.detect_all",
                        lambda h1_, h4_, i, *a, **k: [sig] if i == 215 else [])
    seen: list[int] = []
    original = Backtester._manage

    def spy(self, pos, h1_, m5, i, trades):
        seen.append(i)
        return original(self, pos, h1_, m5, i, trades)

    monkeypatch.setattr(Backtester, "_manage", spy)
    Backtester(CFG, spec, PROFILE).run(h1, h4)
    assert seen, "the test signal did not open a trade"
    assert len(seen) == len(set(seen)), f"bar managed more than once: {seen}"
