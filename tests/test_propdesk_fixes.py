"""Test-first checks for the PropDesk revision: one trade per position, strategy C,
costs, bootstrap gate, pooled validation, 3-ATR/spike block, model gate and hash,
Dukascopy/crypto cap, Today page and plain-English helpers."""
from __future__ import annotations

import datetime as dt
import lzma
import struct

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


def _bar(time: str, open_: float, high: float, low: float, close: float) -> pd.Series:
    return pd.Series({
        "time": pd.Timestamp(time), "open": open_, "high": high, "low": low,
        "close": close, "volume": 10.0,
    })


def _sig(symbol: str, strategy: str, entry: float, stop: float, tp1: float,
         tp2: float | None, when: dt.datetime) -> Signal:
    return Signal(
        symbol=symbol, market="forex", direction="BUY", strategy=strategy, timeframe="H1",
        candle_time=when, entry=entry, stop=stop, tp1=tp1, tp2=tp2, atr=abs(entry - stop) / 2,
        created_at=when,
    )


def _trade(i: int, r: float, reason: str = "TP2") -> Trade:
    when = dt.datetime(2025, 1, 1, tzinfo=dt.timezone.utc) + dt.timedelta(hours=i)
    return Trade(
        symbol="BTC", strategy="A", direction="BUY", entry_time=when, exit_time=when,
        entry=100.0, exit=100.0 * (1 + r / 100), stop=99.0, tp1=None, tp2=None,
        lots=1.0, risk_cash=500.0, pnl=r * 500.0, r_multiple=r, exit_reason=reason,
    )


def test_partial_exits_count_as_one_trade():
    """Half at +1.5R then stop at breakeven is ONE trade of about +0.75R."""
    spec = CFG.symbol("EURUSD")
    bt = Backtester(CFG, spec, PROFILE)
    when = dt.datetime(2025, 1, 1, 1, tzinfo=dt.timezone.utc)
    sig = _sig("EURUSD", "A", 1.1000, 1.0950, 1.1075, 1.1150, when)
    pos = bt._enter(sig, 1.1000, when, 1, spread=0.0)
    assert pos is not None
    trades: list[Trade] = []
    tp1_bar = pd.DataFrame([_bar("2025-01-01T01:00:00Z", 1.1000, 1.1080, 1.0998, 1.1070)])
    pos2 = bt._manage(pos, tp1_bar, None, 0, trades)
    assert pos2 is not None and pos2["tp1_done"] is True
    # A partial exit must not be recorded as a separate closed trade.
    assert trades == [], "TP1 half must stay inside the open position"
    stop_bar = pd.DataFrame([_bar("2025-01-01T02:00:00Z", 1.1040, 1.1045, 1.0995, 1.0997)])
    closed = bt._manage(pos2, stop_bar, None, 0, trades)
    assert closed is None
    assert len(trades) == 1, f"one position must be one trade, got {len(trades)}"
    assert 0.65 <= trades[0].r_multiple <= 0.80, trades[0].r_multiple
    assert trades[0].lots == pytest.approx(pos["initial_lots"])


def test_strategy_c_closes_whole_position_at_target():
    """Strategy C has one target and never leaves a runner open."""
    spec = CFG.symbol("EURUSD")
    bt = Backtester(CFG, spec, PROFILE)
    when = dt.datetime(2025, 1, 1, 1, tzinfo=dt.timezone.utc)
    sig = _sig("EURUSD", "C", 1.1000, 1.0950, 1.1060, None, when)
    pos = bt._enter(sig, 1.1000, when, 1, spread=0.0)
    assert pos is not None
    trades: list[Trade] = []
    target_bar = pd.DataFrame([_bar("2025-01-01T01:00:00Z", 1.1000, 1.1070, 1.0995, 1.1060)])
    closed = bt._manage(pos, target_bar, None, 0, trades)
    assert closed is None, "strategy C must close the whole position at its target"
    assert len(trades) == 1
    assert trades[0].lots == pytest.approx(pos["initial_lots"])
    assert "target" in trades[0].exit_reason.lower()


def test_end_of_data_flagged_and_excluded_from_gate():
    """A trade still open at the end of data is flagged and left out of the gate."""
    trades = [_trade(i, 1.0 if i < 60 else -0.2) for i in range(100)]
    eod = _trade(999, -50.0, reason="end of data")
    trades.append(eod)
    assert eod.to_dict()["end_of_data"] is True
    bt = Backtester(CFG, CFG.symbol("EURUSD"), PROFILE)
    val = bt._validation(trades, {})
    assert val["out_of_sample_trades"] == 100
    assert val["excluded_end_of_data"] == 1
    assert val["status"] == "VALIDATED"


def test_gate_bootstrap_requires_positive_low_end():
    """Positive expectancy and PF are not enough if the 5,000-resample low end is <= 0."""
    # 50 wins of +0.5R and 50 losses of -0.4R: expectancy +0.05R, PF 1.25,
    # but the bootstrap 2.5% low end of average R is below zero.
    trades = [_trade(i, 0.5 if i < 50 else -0.4) for i in range(100)]
    bt = Backtester(CFG, CFG.symbol("EURUSD"), PROFILE)
    val = bt._validation(trades, {})
    boot = val["bootstrap"]
    assert boot["resamples"] == 5000
    assert boot["low"] <= 0
    check = next(c for c in val["checks"] if c["key"] == "bootstrap_low_r")
    assert check["passes"] is False
    assert val["status"] == "WATCH ONLY"


def test_symbol_costs_configured_and_unverified_label():
    crypto = CFG.symbol("BTC")
    assert crypto.commission_mode == "percent"
    assert crypto.commission_value == pytest.approx(0.1, abs=0.02)
    stock = CFG.symbol("AAPL")
    assert stock.commission_value > 0
    for spec in CFG.symbols.values():
        assert spec.spread_ticks >= 0
        assert spec.slippage_ticks >= 0
        assert hasattr(spec, "costs_verified")
    assert crypto.costs_verified is False
    # The default backtest uses the per-symbol cost values.
    bt = Backtester(CFG, crypto, PROFILE)
    assert bt.options["commission_mode"] == "percent"
    assert bt.default_options is True


def test_pooled_validation_by_market_group_and_labelled():
    from backend.validation import pooled_gate

    rows = [
        {"symbol": "BTC", "market": "crypto",
         "trades": [{"r_multiple": 1.0, "pnl": 500.0, "end_of_data": False}] * 60},
        {"symbol": "ETH", "market": "crypto",
         "trades": [{"r_multiple": -0.2, "pnl": -100.0, "end_of_data": False}] * 40},
    ]
    out = pooled_gate(rows)
    crypto = next(x for x in out if x["group"] == "crypto")
    assert crypto["label"] == "POOLED"
    assert crypto["out_of_sample_trades"] == 100
    assert crypto["status"] == "VALIDATED"


def test_backtest_blocks_stop_wider_than_3_atr(monkeypatch):
    """The live 3-ATR stop cap also applies in the backtester."""
    spec = CFG.symbol("EURUSD")
    h1 = make_h1(400)
    h4 = make_h4(h1)
    entry = float(h1["open"].iloc[216])
    sig = Signal(
        symbol="EURUSD", market="forex", direction="BUY", strategy="A", timeframe="H1",
        candle_time=dt.datetime(2025, 1, 1, 10, tzinfo=dt.timezone.utc),
        entry=entry, stop=entry - 0.3, tp1=entry + 10.0, tp2=entry + 20.0, atr=0.002,
        created_at=dt.datetime(2025, 1, 1, 10, tzinfo=dt.timezone.utc),
    )
    monkeypatch.setattr("backend.backtest.engine.detect_all",
                        lambda h1_, h4_, i, *a, **k: [sig] if i == 215 else [])
    res = Backtester(CFG, spec, PROFILE).run(h1, h4)
    assert res.stats.trades == 0


def test_backtest_blocks_spike_candle(monkeypatch):
    """The live spike block also applies in the backtester."""
    spec = CFG.symbol("EURUSD")
    h1 = make_h1(400)
    h4 = make_h4(h1)
    # Make the signal candle a spike: range ~10x ATR.
    idx = 215
    open_ = float(h1["open"].iloc[idx])
    h1.loc[idx, "high"] = open_ * 1.05
    h1.loc[idx, "low"] = open_ * 0.95
    entry = float(h1["open"].iloc[216])
    sig = Signal(
        symbol="EURUSD", market="forex", direction="BUY", strategy="A", timeframe="H1",
        candle_time=dt.datetime(2025, 1, 1, 10, tzinfo=dt.timezone.utc),
        entry=entry, stop=entry - 0.002, tp1=entry + 10.0, tp2=entry + 20.0, atr=0.002,
        created_at=dt.datetime(2025, 1, 1, 10, tzinfo=dt.timezone.utc),
    )
    monkeypatch.setattr("backend.backtest.engine.detect_all",
                        lambda h1_, h4_, i, *a, **k: [sig] if i == idx else [])
    res = Backtester(CFG, spec, PROFILE).run(h1, h4)
    assert res.stats.trades == 0


def test_model_needs_300_unseen_signals_and_no_edge_label():
    from backend.predict import signal_model
    from backend.validation import MODEL_MIN_TEST_ROWS, model_summary

    assert signal_model.MIN_TEST_SIGNALS >= 300
    assert MODEL_MIN_TEST_ROWS >= 300
    report = {"ok": True, "edge": True, "status": "VALIDATED", "test_rows": 150,
              "rows": 500, "brier": 0.1, "brier_baseline": 0.2}
    summary = model_summary(report)
    assert summary["edge"] is False
    assert summary["status"] == "NO EDGE"


def test_model_file_hash_check(tmp_path):
    from backend.predict.model import load_model, save_model

    path = tmp_path / "m.pkl"
    save_model({"a": [1, 2, 3]}, path)
    assert load_model(path) == {"a": [1, 2, 3]}
    raw = bytearray(path.read_bytes())
    raw[-1] ^= 0xFF
    path.write_bytes(bytes(raw))
    with pytest.raises(ValueError):
        load_model(path)


def test_crypto_cap_lifted():
    assert int(CFG.backtest.get("max_crypto_candles", 0)) > 50001


def test_dukascopy_decoder_and_mapping():
    from backend.data.dukascopy import decode_bi5, dukascopy_available

    # Two hourly candles: time offset 0 and 3600 seconds; prices scaled by 1e5.
    # Record order is time, open, close, low, high, volume.
    records = b"".join([
        struct.pack(">IIIIIf", 0, 110000, 110200, 109900, 110500, 10.0),
        struct.pack(">IIIIIf", 3600, 110200, 110700, 110100, 110800, 12.0),
    ])
    df = decode_bi5(lzma.compress(records), day=dt.date(2025, 1, 1), digits=5)
    assert len(df) == 2
    assert round(float(df["open"].iloc[0]), 5) == pytest.approx(1.1000)
    assert round(float(df["close"].iloc[1]), 5) == pytest.approx(1.1070)
    assert dukascopy_available() is True
    assert CFG.symbol("EURUSD").dukascopy == "EURUSD"
    assert CFG.symbol("BTC").dukascopy is None


def test_paper_costs_charge_spread_slippage_and_commission(tmp_path):
    """Paper fills use symbol costs on both sides, same as the backtester."""
    from backend.db import Database
    from backend.paper import PaperAccount

    db = Database(tmp_path / "paper.sqlite3")
    paper = PaperAccount(CFG, db, PROFILE, 100_000.0)
    payload = {
        "id": None, "symbol": "EURUSD", "direction": "BUY", "strategy": "A",
        "status": "ACTIONABLE", "entry": 1.1000, "stop": 1.0950, "tp1": 1.1050,
        "tp2": 1.1100, "atr": 0.0020,
    }
    res = paper.open_from_signal(payload, lots=1.0)
    assert res["ok"], res
    closed = paper.manual_close(res["trade_id"], 1.1000)
    spec = CFG.symbol("EURUSD")
    expected = (2 * spec.commission_value
                + spec.spread_ticks * spec.tick_size * spec.contract_size
                + 2 * spec.slippage_ticks * spec.tick_size * spec.contract_size)
    assert closed["pnl"] == pytest.approx(-expected, abs=0.05)
    assert closed["pnl"] < 0, "a flat trade must still lose the round-trip costs"


def test_today_page_logic_and_plain_helpers():
    from backend.today import build_today
    from backend.validation import verdict_for

    risk = {
        "account": {"initial": 100000.0, "equity": 99000.0},
        "headroom": 4000.0,
        "lockout": False,
        "limits": {"trades_per_day": 5, "loss_streak": 3, "risk_pct_per_trade": 0.5},
        "account_trades_today": 0,
        "account_loss_streak": 0,
    }
    out = build_today(risk=risk, signals=[], events=[], no_trade={"EURUSD": "NO TRADE: no trigger"},
                      checklist=[{"name": "Risk rules", "passes": True}], now_dubai="10:00")
    assert out["status"] == "WAIT"
    assert out["can_lose_today"] == 4000.0
    assert out["next_step"]
    locked = build_today(risk={**risk, "lockout": True}, signals=[], events=[], no_trade={},
                         checklist=[], now_dubai="10:00")
    assert locked["status"] == "STOP FOR TODAY"
    assert locked["reason"]
    assert out["feed"], "the Today page needs a plain what-happened feed"
    assert verdict_for("VALIDATED", 0.2)["colour"] == "GREEN"
    assert verdict_for("WATCH ONLY", 0.2)["colour"] == "AMBER"
    assert verdict_for("WATCH ONLY", -0.1)["colour"] == "RED"
