"""Keyless Yahoo Finance feed: mapping for every symbol, parsing, no key needed."""
from __future__ import annotations

import pytest

from backend.config import load_config
from backend.data.yahoo import YahooAdapter, frame_from_chart


def _payload(stamps, closes, volumes=None):
    return {"chart": {"result": [{
        "meta": {"symbol": "TEST", "regularMarketPrice": 100.0},
        "timestamp": stamps,
        "indicators": {"quote": [{
            "open": closes, "high": closes, "low": closes, "close": closes,
            "volume": volumes if volumes is not None else [1] * len(stamps),
        }]},
    }], "error": None}}


def test_every_symbol_has_a_yahoo_mapping():
    cfg = load_config()
    missing = [name for name, spec in cfg.symbols.items() if not spec.yahoo]
    assert not missing, f"symbols without a yahoo ticker: {missing}"


def test_yahoo_health_needs_no_key():
    health = YahooAdapter().health()
    assert health["configured"] is True
    assert "no key" in health["note"].lower()


def test_frame_from_chart_drops_empty_bars():
    df = frame_from_chart(_payload([1700000000, 1700003600], [100.0, None]), "H1")
    assert list(df.columns) == ["time", "open", "high", "low", "close", "volume"]
    assert len(df) == 1
    assert float(df["close"].iloc[0]) == 100.0


def test_frame_from_chart_reports_bad_payload():
    from backend.data.http import FeedError

    with pytest.raises(FeedError):
        frame_from_chart({"chart": {"result": None, "error": {"description": "Not found"}}}, "H1")


def test_yahoo_is_in_the_chain_for_stocks_and_fx():
    from backend.db import Database
    from backend.data.registry import DataRegistry

    cfg = load_config()
    registry = DataRegistry(cfg)
    names = [a.name for a in registry.chain(cfg.symbol("AAPL"))]
    assert "yahoo" in names
    names = [a.name for a in registry.chain(cfg.symbol("XAUUSD"))]
    assert "yahoo" in names
    assert registry.configured(cfg.symbol("TSLA")) is True
