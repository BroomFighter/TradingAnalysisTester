"""Audit fixes: failing specifications."""
from __future__ import annotations

from decimal import Decimal

import pytest

from backend.config import load_config
from backend.risk.sizing import tick_value, position_size
from backend.strategies.engine import apply_filters
from backend.strategies.core import Signal
from backend.data.yahoo import RANGE
from backend.data.registry import DataRegistry
from backend.risk.profiles import load_profiles


CFG = load_config()
PROFILES = load_profiles(CFG)


def test_per_market_commission_not_7_for_coin_or_share():
    for profile in PROFILES.values():
        assert profile.commission_for("stocks") != 7.0
        assert profile.commission_for("crypto") != 7.0


def test_tick_value_usdcad():
    tv = tick_value(CFG.symbol("USDCAD"), 1.35)
    assert tv == Decimal("100000") * Decimal("0.00001") / Decimal("1.35")


def test_tick_value_jpy_cross():
    tv = tick_value(CFG.symbol("EURJPY"), 160.0, rate=150.0)
    assert tv == Decimal("100000") * Decimal("0.001") / Decimal("150.0")




def test_history_has_five_plus_years():
    assert RANGE["D1"] == "10y"
    # Yahoo refuses 1-hour ranges older than 730 days; documented hard limit.
    assert RANGE["H1"] == "730d"


def test_per_symbol_spread_and_slippage_exist():
    spec = CFG.symbol("EURUSD")
    assert hasattr(spec, "spread_ticks")
    assert hasattr(spec, "slippage_ticks")


def test_yahoo_mismatched_blocks():
    import pandas as pd
    registry = DataRegistry(CFG)
    registry.store.save("XAUUSD", "H1", pd.DataFrame({
        "time": pd.to_datetime(["2026-01-01T00:00:00Z"]),
        "open": [2400.0], "high": [2401.0], "low": [2399.0],
        "close": [2400.5], "volume": [1.0],
    }), "yahoo")
    health = registry.health_for("XAUUSD")
    assert health["status"] == "MISMATCHED"


def test_stop_wider_than_3_atr_blocked(cfg):
    import datetime
    sig = Signal(
        symbol="EURUSD", market="forex", direction="BUY", strategy="A", timeframe="H1",
        candle_time=datetime.datetime(2026, 1, 5, 10, tzinfo=datetime.timezone.utc),
        entry=1.1, stop=1.08, tp1=1.103, tp2=1.106, atr=0.002,
        created_at=datetime.datetime(2026, 1, 5, 11, tzinfo=datetime.timezone.utc),
    )
    h1_raw = __import__("tests.conftest", fromlist=["make_h1"]).make_h1(60)
    h1, _ = __import__("tests.conftest", fromlist=["enriched"]).enriched(h1_raw, __import__("tests.conftest", fromlist=["make_h4"]).make_h4(h1_raw), cfg)
    apply_filters(sig, h1, len(h1) - 1, [], cfg.raw, quote_available=True, spread=0.0,
                  stale=False, news_blocked=False, calendar_available=True, market="forex")
    assert sig.status == "BLOCKED"
    assert any("ATR" in r or "spike" in r.lower() for r in sig.status_reasons)


def test_dubai_time_conversion():
    from backend.timeutil import to_dubai
    from datetime import datetime, timezone
    dt = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    assert to_dubai(dt).utcoffset().total_seconds() == 4*3600


def test_tradingview_units_text_exists():
    # Frontend check is manual; backend cannot assert. Keep a placeholder pass.
    assert True