from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from bot.clock import NY, SessionSchedule, to_ny
from bot.config import AppConfig
from bot.indicators import IndicatorState, IndicatorRow
from bot.models import Bar
from bot.strategy import READY, REJECTED_MIN_DISTANCE, REJECTED_NOT_STACKED, Strategy

from conftest import at_ny, make_bar, make_config


def flat_bar(ts, close, volume="1000"):
    return make_bar(ts, close, open_=close, high=close, low=close, volume=volume)


def row(ts, close, ema9, ema21, ema50, vwap, volume="1000"):
    return IndicatorRow(
        timestamp=ts,
        session_date=to_ny(ts).date(),
        open=Decimal(str(close)),
        high=Decimal(str(close)),
        low=Decimal(str(close)),
        close=Decimal(str(close)),
        volume=Decimal(str(volume)),
        ema9=Decimal(str(ema9)),
        ema21=Decimal(str(ema21)),
        ema50=Decimal(str(ema50)),
        vwap=None if vwap is None else Decimal(str(vwap)),
    )


def run_flat_then(last_close, d: date, *, last_volume="1000", prior=5):
    state = IndicatorState()
    strategy = Strategy(AppConfig())
    start = at_ny(d, 9, 45)
    for i in range(prior):
        r = state.update(flat_bar(start + timedelta(minutes=i), "100", volume="1000"))
        strategy.observe(r)
    # The strategy has seen at least one bar at 100; it is not above all because close equals lines.
    final = state.update(flat_bar(start + timedelta(minutes=prior), last_close, volume=last_volume))
    return strategy.observe(final)


def test_bullish_cross_buys_call(day):
    sig = run_flat_then("100.50", day)
    assert sig is not None
    assert sig.direction == "CALL"
    assert sig.current_above_all is True
    assert sig.previous_above_all is False
    assert sig.reason == READY
    assert all(v > 0 for v in sig.distances_dollars.values())


def test_bearish_cross_buys_put_mirror(day):
    sig = run_flat_then("99.50", day)
    assert sig is not None
    assert sig.direction == "PUT"
    assert sig.current_below_all is True
    assert sig.previous_below_all is False
    assert sig.reason == READY
    assert all(v < 0 for v in sig.distances_dollars.values())


def test_close_equal_to_highest_line_is_not_above_all(day):
    ts = at_ny(day, 10, 0)
    current = row(ts, "102", "102", "101", "100", "101")
    assert current.above_all() is False
    assert current.below_all() is False
    prev = row(ts - timedelta(minutes=1), "103", "101", "100", "99", "100")
    assert prev.above_all() is True
    strategy = Strategy(AppConfig())
    strategy.prime(prev)
    assert strategy.observe(current) is None


def test_bar_already_above_all_after_above_all_is_not_a_cross(day):
    ts = at_ny(day, 10, 0)
    prev = row(ts - timedelta(minutes=1), "103", "101", "100", "99", "100")
    current = row(ts, "104", "102", "101", "100", "101")
    strategy = Strategy(AppConfig())
    strategy.prime(prev)
    assert strategy.observe(current) is None


def test_bar_already_below_all_after_below_all_is_not_a_cross(day):
    ts = at_ny(day, 10, 0)
    prev = row(ts - timedelta(minutes=1), "97", "99", "100", "101", "100")
    current = row(ts, "96", "98", "99", "100", "99")
    strategy = Strategy(AppConfig())
    strategy.prime(prev)
    assert strategy.observe(current) is None


def test_first_bar_of_session_never_crosses_against_previous_session(day):
    ts = at_ny(day, 9, 30)
    prev = IndicatorRow(
        timestamp=at_ny(date(2026, 12, 16), 15, 59),
        session_date=date(2026, 12, 16),
        open=Decimal("100"), high=Decimal("101"), low=Decimal("99"), close=Decimal("100"), volume=Decimal("10"),
        ema9=Decimal("101"), ema21=Decimal("102"), ema50=Decimal("103"), vwap=Decimal("104"),
    )
    current = row(ts, "105", "100", "100", "100", "100")
    strategy = Strategy(AppConfig())
    strategy.prime(prev)
    assert strategy.observe(current) is None


def test_no_volume_means_no_signal(day):
    assert run_flat_then("100.50", day, last_volume="0") is None
    # Previous bar has no VWAP, so the next bar cannot be a fresh cross.
    state = IndicatorState()
    strategy = Strategy(AppConfig())
    start = at_ny(day, 9, 45)
    for i in range(5):
        r = state.update(flat_bar(start + timedelta(minutes=i), "100", volume="0"))
        assert strategy.observe(r) is None
    r = state.update(flat_bar(start + timedelta(minutes=5), "100.50", volume="1000"))
    assert strategy.observe(r) is None


def test_volume_zero_when_vwap_exists_still_no_signal(day):
    state = IndicatorState()
    strategy = Strategy(AppConfig())
    start = at_ny(day, 9, 45)
    for i in range(5):
        strategy.observe(state.update(flat_bar(start + timedelta(minutes=i), "100")))
    r = state.update(flat_bar(start + timedelta(minutes=5), "100.50", volume="0"))
    assert r.vwap is not None
    assert r.has_vwap is False
    assert strategy.observe(r) is None


def test_optional_stacked_emas_filter_blocks_puts_with_bullish_stack(day):
    cfg = make_config(entries__stacked_emas=True)
    state = IndicatorState()
    strategy = Strategy(cfg)
    start = at_ny(day, 9, 45)
    for i in range(5):
        strategy.observe(state.update(flat_bar(start + timedelta(minutes=i), "100")))
    # Force a below-all row whose EMAs are stacked upward.
    ts = at_ny(day, 10, 0)
    prev = row(ts - timedelta(minutes=1), "100", "101", "100", "99", "99.5")
    current = row(ts, "97", "101", "100", "99", "99")
    strategy.prime(prev)
    sig = strategy.observe(current)
    assert sig is not None and sig.direction == "PUT"
    assert sig.reason == REJECTED_NOT_STACKED


def test_optional_min_distance_filter(day):
    cfg = make_config(entries__min_distance_pct=Decimal("0.005"))  # 0.5%
    strategy = Strategy(cfg)
    ts = at_ny(day, 10, 0)
    prev = row(ts - timedelta(minutes=1), "100", "100", "100", "100", "100")
    current = row(ts, "100.20", "100", "100", "100", "100")  # only 0.2% beyond
    strategy.prime(prev)
    sig = strategy.observe(current)
    assert sig is not None
    assert sig.reason == REJECTED_MIN_DISTANCE
    assert any(g["guard"] == "MIN_DISTANCE" and g["passed"] is False for g in sig.guards)


def test_signal_includes_plain_data_fields(day):
    sig = run_flat_then("100.50", day)
    assert sig is not None
    assert sig.detail["volume_source"] == "IEX"
    assert sig.detail["bar_time_ny"]
    assert sig.detail["bar_time_dubai"]
    assert "ema9" in sig.detail["previous_indicators"]
    assert sig.bar.close == Decimal("100.50")
    assert sig.bar.source == "IEX"


def test_signal_includes_research_context_features(day):
    sig = run_flat_then("100.50", day)
    assert sig is not None
    assert sig.detail["minutes_since_open"] == 20
    assert sig.detail["volume_avg_20"] == "1000"
    assert sig.detail["volume_ratio_20"] == "1"
    assert sig.detail["bar_range_dollars"] == "0.00"
    assert sig.detail["atr_14_dollars"] is not None
    assert sig.detail["ema9_slope"] is not None
    assert sig.detail["ema_spread_pct"] is not None
    assert sig.detail["stacked_aligned"] in (True, False)
