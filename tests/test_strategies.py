"""Specification tests 7 and 8, plus strategy rule checks."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from backend.strategies.core import Signal, detect_all
from backend.strategies.engine import apply_filters, scan_frames
from tests.conftest import enriched, make_h1, make_h4


def test_7_truncated_data_matches_full_data(cfg):
    """Signals from data cut at any time match signals from the full set up to that time."""
    h1_raw = make_h1(520, seed=5)
    h4_raw = make_h4(h1_raw)
    h1, h4 = enriched(h1_raw, h4_raw, cfg)
    checked = 0
    for i in range(300, len(h1) - 1, 17):
        full = detect_all(h1, h4, i, cfg.raw, "EURUSD", "forex")
        trunc_h1, trunc_h4 = enriched(h1_raw.iloc[: i + 1], make_h4(h1_raw.iloc[: i + 1]), cfg)
        cut = detect_all(trunc_h1, trunc_h4, len(trunc_h1) - 1, cfg.raw, "EURUSD", "forex")
        assert [s.to_dict() for s in full] == [s.to_dict() for s in cut]
        checked += 1
    assert checked > 5


def test_8_stale_feed_blocks_signal(cfg):
    sig = Signal(
        symbol="EURUSD", market="forex", direction="BUY", strategy="A", timeframe="H1",
        candle_time=datetime(2026, 1, 5, 10, tzinfo=timezone.utc), entry=1.1, stop=1.098,
        tp1=1.103, tp2=1.106, atr=0.002, created_at=datetime(2026, 1, 5, 11, tzinfo=timezone.utc),
        expires_at=datetime(2026, 1, 5, 12, tzinfo=timezone.utc),
    )
    h1_raw = make_h1(60)
    h1, _ = enriched(h1_raw, make_h4(h1_raw), cfg)
    apply_filters(sig, h1, len(h1) - 1, [], cfg.raw, quote_available=True, spread=0.0,
                  stale=True, news_blocked=False, calendar_available=True, market="forex")
    assert sig.status == "BLOCKED"
    assert any("STALE" in r for r in sig.status_reasons)


def test_no_entry_outside_london_and_new_york(cfg):
    sig = Signal(
        symbol="EURUSD", market="forex", direction="BUY", strategy="A", timeframe="H1",
        candle_time=datetime(2026, 1, 5, 2, tzinfo=timezone.utc), entry=1.1, stop=1.098,
        tp1=1.103, tp2=1.106, atr=0.002, created_at=datetime(2026, 1, 5, 3, tzinfo=timezone.utc),
    )
    h1_raw = make_h1(60)
    h1, _ = enriched(h1_raw, make_h4(h1_raw), cfg)
    apply_filters(sig, h1, len(h1) - 1, [], cfg.raw, quote_available=True, spread=0.0,
                  stale=False, news_blocked=False, calendar_available=True, market="forex")
    assert sig.status == "BLOCKED"
    assert any("session" in r.lower() for r in sig.status_reasons)


def test_wide_spread_blocks(cfg):
    sig = Signal(
        symbol="XAUUSD", market="metals", direction="BUY", strategy="C", timeframe="H1",
        candle_time=datetime(2026, 1, 5, 10, tzinfo=timezone.utc), entry=2400, stop=2390,
        tp1=2410, tp2=None, atr=5, created_at=datetime(2026, 1, 5, 11, tzinfo=timezone.utc),
    )
    h1_raw = make_h1(60)
    h1, _ = enriched(h1_raw, make_h4(h1_raw), cfg)
    apply_filters(sig, h1, len(h1) - 1, [], cfg.raw, quote_available=True, spread=2.0,
                  stale=False, news_blocked=False, calendar_available=True, market="metals")
    assert sig.status == "BLOCKED"
    assert any("Spread" in r for r in sig.status_reasons)


def test_news_window_blocks(cfg):
    sig = Signal(
        symbol="EURUSD", market="forex", direction="BUY", strategy="A", timeframe="H1",
        candle_time=datetime(2026, 1, 5, 10, tzinfo=timezone.utc), entry=1.1, stop=1.098,
        tp1=1.103, tp2=1.106, atr=0.002, created_at=datetime(2026, 1, 5, 11, tzinfo=timezone.utc),
    )
    h1_raw = make_h1(60)
    h1, _ = enriched(h1_raw, make_h4(h1_raw), cfg)
    apply_filters(sig, h1, len(h1) - 1, [], cfg.raw, quote_available=True, spread=0.0,
                  stale=False, news_blocked=True, calendar_available=True, market="forex")
    assert sig.status == "BLOCKED"
    assert any("high-impact event" in r for r in sig.status_reasons)
