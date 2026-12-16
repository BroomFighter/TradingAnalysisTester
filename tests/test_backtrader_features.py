"""Specifications for the features taken from backtrader:
analyzers, indicator library, order types, trailing stop, sizers and commission schemes.
"""
from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd
import pytest

from backend.backtest.analyzers import compute_analyzers
from backend.backtest.engine import Backtester, resolve_options
from backend.backtest.metrics import Trade, compute_stats
from backend.config import load_config
from backend.indicators import (cci, donchian, enrich, keltner, obv, sma, stochastic,
                                williams_r, wma)
from backend.risk.profiles import load_profiles
from backend.strategies.core import Signal
from tests.conftest import make_h1, make_h4

CFG = load_config()
PROFILES = load_profiles(CFG)


def _trade(r: float, pnl: float, day: int, entry_day: int | None = None) -> Trade:
    entry = dt.datetime(2025, 1, entry_day or day, 10, tzinfo=dt.timezone.utc)
    exit_ = dt.datetime(2025, 1, day, 12, tzinfo=dt.timezone.utc)
    return Trade(symbol="BTC", strategy="A", direction="BUY", entry_time=entry, exit_time=exit_,
                 entry=100.0, exit=100.0 + pnl, stop=99.0, tp1=101.0, tp2=102.0, lots=1.0,
                 risk_cash=100.0, pnl=pnl, r_multiple=r, exit_reason="test")


def test_analyzers_sqn_and_streaks_are_exact():
    rs = [1.0, 2.0, -1.0, -1.0, 3.0, 0.5]
    trades = []
    equity = 100_000.0
    curve = []
    for i, r in enumerate(rs):
        t = _trade(r, r * 100.0, day=i + 1)
        trades.append(t)
        equity += t.pnl
        curve.append({"time": t.exit_time.isoformat(), "equity": equity, "cum_r": r})
    out = compute_analyzers(trades, curve, 100_000.0)
    expected_sqn = np.sqrt(len(rs)) * np.mean(rs) / np.std(rs, ddof=1)
    assert out["sqn"] == round(float(expected_sqn), 2)
    assert out["longest_winning_streak"] == 2
    assert out["best_trade_r"] == 3.0
    assert out["worst_trade_r"] == -1.0
    assert out["max_drawdown_cash"] == 200.0
    assert out["max_drawdown_pct"] == pytest.approx(200.0 / 100_300.0 * 100, abs=0.01)
    assert out["recovery_factor"] is not None
    assert out["drawdown_trades"] == 2


def test_analyzers_empty_and_stats_include_them():
    empty = compute_analyzers([], [], 100_000.0)
    assert empty["sqn"] is None and empty["sharpe"] is None
    stats = compute_stats([_trade(1.0, 100.0, 1), _trade(-0.5, -50.0, 2)], 100_000.0)
    d = stats.to_dict()
    assert "analyzers" in d and d["analyzers"]["best_trade_r"] == 1.0


def test_indicator_library_matches_known_definitions():
    h1 = make_h1(300)
    df = enrich(h1, CFG.indicators)
    assert df["sma20"].iloc[-1] == pytest.approx(h1["close"].rolling(20).mean().iloc[-1])
    w = df["wma20"].iloc[-1]
    assert w == pytest.approx(
        float(np.dot(h1["close"].iloc[-20:].to_numpy(), np.arange(1, 21)) / np.arange(1, 21).sum()))
    assert df["stoch_k"].dropna().between(0, 100).all()
    assert df["stoch_d"].dropna().between(0, 100).all()
    assert df["williams_r"].dropna().between(-100, 0).all()
    assert np.isfinite(df["cci"].dropna().iloc[-1])
    up, mid, low = donchian(h1)
    assert up.iloc[-1] == h1["high"].iloc[-20:].max()
    assert low.iloc[-1] == h1["low"].iloc[-20:].min()
    assert up.iloc[-1] >= mid.iloc[-1] >= low.iloc[-1]
    ku, km, kl = keltner(h1)
    assert ku.iloc[-1] > km.iloc[-1] > kl.iloc[-1]
    o = obv(h1)
    assert len(o) == len(h1) and o.notna().all()


def test_indicators_have_no_lookahead():
    h1 = make_h1(300)
    full = enrich(h1, CFG.indicators)
    cut = enrich(h1.iloc[:200].copy(), CFG.indicators)
    for col in ("sma20", "wma20", "stoch_k", "williams_r", "cci", "obv", "donchian_up", "kc_up"):
        a, b = full[col].iloc[199], cut[col].iloc[199]
        if pd.isna(a) and pd.isna(b):
            continue
        assert float(a) == pytest.approx(float(b), rel=1e-9)


def test_options_default_and_validation():
    spec = CFG.symbol("EURUSD")
    profile = PROFILES["ftmo_2step"]
    defaults = resolve_options({}, CFG, profile, spec.market)
    assert defaults["entry_order"] == "market" and defaults["sizer"] == "risk_pct"
    assert defaults["trail_atr"] == 0.0 and defaults["commission_mode"] == "per_lot"
    bt_default = Backtester(CFG, spec, profile)
    bt_explicit = Backtester(CFG, spec, profile, options=defaults)
    assert bt_default.default_options is True
    assert bt_explicit.options == bt_default.options
    assert Backtester(CFG, spec, profile, options={"entry_order": "limit"}).default_options is False
    with pytest.raises(ValueError):
        resolve_options({"entry_order": "teleport"}, CFG, profile, spec.market)
    with pytest.raises(ValueError):
        resolve_options({"sizer": "fixed_lots", "fixed_lots": 0}, CFG, profile, spec.market)
    with pytest.raises(ValueError):
        resolve_options({"trail_atr": -1}, CFG, profile, spec.market)


def test_sizer_fixed_lots_and_fee_schemes():
    spec = CFG.symbol("EURUSD")
    profile = PROFILES["ftmo_2step"]
    bt = Backtester(CFG, spec, profile, options={"sizer": "fixed_lots", "fixed_lots": 0.37})
    lots, risk = bt._size(1.10, 1.095)
    assert lots == pytest.approx(0.37)
    assert risk > 0

    per_lot = Backtester(CFG, spec, profile, options={"commission_mode": "per_lot", "commission_value": 7.0})
    pct = Backtester(CFG, spec, profile, options={"commission_mode": "percent", "commission_value": 0.5})
    fixed = Backtester(CFG, spec, profile, options={"commission_mode": "fixed", "commission_value": 3.0})
    assert per_lot._fee(1.0, 1.10) == pytest.approx(7.0)
    assert pct._fee(1.0, 1.10) == pytest.approx(0.5 / 100 * 1.10 * spec.contract_size)
    assert fixed._fee(1.0, 1.10) == pytest.approx(3.0)
    assert fixed._fee(5.0, 1.10) == pytest.approx(3.0)


def _signal(direction: str = "BUY", entry: float = 100.0) -> Signal:
    stop = 98.0 if direction == "BUY" else 102.0
    tp1 = 103.0 if direction == "BUY" else 97.0
    tp2 = 106.0 if direction == "BUY" else 94.0
    return Signal(
        symbol="BTC", market="crypto", direction=direction, strategy="A", timeframe="H1",
        candle_time=dt.datetime(2025, 1, 1, 0, tzinfo=dt.timezone.utc),
        entry=entry, stop=stop, tp1=tp1, tp2=tp2, atr=1.0,
        created_at=dt.datetime(2025, 1, 1, 1, tzinfo=dt.timezone.utc),
    )


def _bar(open_: float, high: float, low: float, close: float, hour: int = 1) -> pd.Series:
    return pd.Series({
        "time": pd.Timestamp("2025-01-01T00:00:00Z") + pd.Timedelta(hours=hour),
        "open": open_, "high": high, "low": low, "close": close, "volume": 10.0,
    })


def test_limit_and_stop_order_fills():
    spec = CFG.symbol("BTC")
    profile = PROFILES["ftmo_2step"]
    limit = Backtester(CFG, spec, profile, options={"entry_order": "limit"})
    sig = _signal("BUY", 100.0)
    pending = limit._make_pending(sig, 1)
    spread = limit.spread_ticks * spec.tick_size
    slip = limit.slippage_ticks * spec.tick_size
    # Price never trades down to the limit: no fill.
    assert limit._try_pending(pending, _bar(102, 103, 101, 102), spread) is None
    # Price trades through the limit: fill at the limit or better.
    fill = limit._try_pending(pending, _bar(101, 101.5, 99.5, 100.5), spread)
    assert fill == pytest.approx(100.0 + spread / 2 + slip)
    # Gap open below the limit fills at the open.
    fill_gap = limit._try_pending(pending, _bar(99.0, 99.5, 98.5, 99.2), spread)
    assert fill_gap == pytest.approx(99.0 + spread / 2 + slip)

    stop = Backtester(CFG, spec, profile, options={"entry_order": "stop"})
    assert stop._try_pending(pending, _bar(99, 99.8, 98.5, 99), spread) is None
    fill_stop = stop._try_pending(pending, _bar(99.5, 100.5, 99.2, 100.2), spread)
    assert fill_stop == pytest.approx(100.0 + spread / 2 + slip)

    # Short side mirrors the long side.
    short_sig = _signal("SHORT", 100.0)
    sp = limit._make_pending(short_sig, 1)
    assert limit._try_pending(sp, _bar(98, 98.5, 97.5, 98), spread) is None
    assert limit._try_pending(sp, _bar(98.5, 100.5, 98.2, 99.5), spread) == pytest.approx(
        100.0 - spread / 2 - slip)


def test_trailing_stop_ratchets_up_and_never_back():
    spec = CFG.symbol("BTC")
    profile = PROFILES["ftmo_2step"]
    bt = Backtester(CFG, spec, profile, options={"trail_atr": 1.0})
    sig = _signal("BUY", 100.0)
    spread = bt.spread_ticks * spec.tick_size
    pos = bt._enter(sig, 100.0, dt.datetime(2025, 1, 1, 1, tzinfo=dt.timezone.utc), 1, spread)
    assert pos is not None and pos["stop"] == 98.0
    bars = pd.DataFrame([
        {"time": pd.Timestamp("2025-01-01T01:00:00Z"), "open": 100, "high": 102.0, "low": 99.9, "close": 101.5},
        {"time": pd.Timestamp("2025-01-01T02:00:00Z"), "open": 101.5, "high": 102.5, "low": 101.3, "close": 102.2},
        {"time": pd.Timestamp("2025-01-01T03:00:00Z"), "open": 102.2, "high": 102.4, "low": 101.0, "close": 101.2},
    ])
    trades: list[Trade] = []
    pos = bt._manage(pos, bars, None, 0, trades)
    assert pos is not None and pos["stop"] == pytest.approx(101.0)  # 102 high - 1 ATR
    pos = bt._manage(pos, bars, None, 1, trades)
    assert pos is not None and pos["stop"] == pytest.approx(101.5)  # 102.5 high - 1 ATR
    # Third candle falls to 101.0: the trailing stop at 101.5 is hit, exit is the stop.
    closed = bt._manage(pos, bars, None, 2, trades)
    assert closed is None and len(trades) == 1
    assert trades[0].exit_reason == "stop" and trades[0].stop == pytest.approx(101.5)


def test_default_backtest_runs_and_reports_options_and_analyzers():
    spec = CFG.symbol("BTC")
    profile = PROFILES["ftmo_2step"]
    h1 = make_h1(700)
    h4 = make_h4(h1)
    res = Backtester(CFG, spec, profile).run(h1, h4)
    d = res.to_dict()
    assert d["custom_options"] is False
    assert d["options"]["entry_order"] == "market"
    assert "analyzers" in d["stats"]
    assert any("Execution:" in n for n in d["notes"])
    assert res.validation["status"] in {"VALIDATED", "WATCH ONLY"}
    custom = Backtester(CFG, spec, profile, options={"entry_order": "limit", "entry_expiry": 4})
    res2 = custom.run(h1, h4)
    assert res2.custom_options is True
    assert res2.validation["status"] == "STUDY ONLY"
    assert res2.validation["gate_status"] in {"VALIDATED", "WATCH ONLY"}
    assert any("does not update the VALIDATED gate" in n for n in res2.notes)
    single = Backtester(CFG, spec, profile, strategy="A")
    res3 = single.run(h1, h4)
    assert res3.strategy == "A"
    assert res3.custom_options is False
    assert res3.study_only is True
    assert res3.validation["status"] == "STUDY ONLY"
    assert all(t.strategy == "A" for t in res3.trades)
