from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

import pytest

from bot.clock import DUBAI, NY, SessionSchedule, TradingDay, dual_time, to_dubai, to_ny
from bot.config import AppConfig, ConfigError, config_from_dict, load_config
from bot.errors import ConfigError as ConfigErrorAlias
from bot.indicators import IndicatorState, compute_indicators, ema_series, vwap_series
from bot.models import Bar, round_price

from conftest import at_ny, make_bar, make_config, normal_day


def test_ema_span_3_matches_spec():
    values = ema_series([10, 11, 12, 13], 3)
    assert values == [Decimal("10"), Decimal("10.5"), Decimal("11.25"), Decimal("12.125")]


def test_ema_span_9_matches_spec():
    values = ema_series([100, 101, 102], 9)
    assert values == [Decimal("100"), Decimal("100.2"), Decimal("100.56")]


def test_vwap_matches_spec():
    bars = [
        Bar("QQQ", datetime(2026, 12, 17, 14, 30, tzinfo=timezone.utc), "9", "10", "8", "9", "100"),
        Bar("QQQ", datetime(2026, 12, 17, 14, 31, tzinfo=timezone.utc), "9", "12", "10", "11", "300"),
        Bar("QQQ", datetime(2026, 12, 17, 14, 32, tzinfo=timezone.utc), "9", "11", "9", "10", "100"),
    ]
    assert vwap_series(bars) == [Decimal("9.0"), Decimal("10.5"), Decimal("10.4")]


def test_vwap_resets_on_new_york_day_and_names_iex_source():
    day1 = date(2026, 12, 17)
    day2 = date(2026, 12, 18)
    bars = [
        make_bar(at_ny(day1, 15, 59), "100", high="101", low="99", volume="100", symbol="QQQ"),
        make_bar(at_ny(day2, 9, 30), "200", high="201", low="199", volume="100", symbol="QQQ"),
    ]
    rows = compute_indicators(bars)
    assert rows[0].vwap == Decimal("100")
    assert rows[1].vwap == Decimal("200")
    assert rows[0].session_date == day1
    assert rows[1].session_date == day2
    assert bars[0].source == "IEX"


def test_zero_volume_has_no_vwap_and_resets_per_session():
    d = date(2026, 12, 17)
    bars = [
        make_bar(at_ny(d, 9, 30), "100", volume="0"),
        make_bar(at_ny(d, 9, 31), "101", volume="0"),
        make_bar(at_ny(d, 9, 32), "102", volume="10", high="103", low="101"),
    ]
    rows = compute_indicators(bars)
    assert rows[0].vwap is None
    assert rows[1].vwap is None
    assert rows[0].has_vwap is False
    assert rows[1].above_all() is False
    assert rows[1].below_all() is False
    assert rows[2].vwap == Decimal("102")


def test_emas_carry_across_days_but_vwap_resets():
    day1 = date(2026, 12, 17)
    day2 = date(2026, 12, 18)
    state = IndicatorState()
    r1 = state.update(make_bar(at_ny(day1, 15, 59), "100"))
    close_before = r1.ema9
    r2 = state.update(make_bar(at_ny(day2, 9, 30), "110"))
    expected = Decimal("2") / Decimal("10") * Decimal("110") + Decimal("8") / Decimal("10") * close_before
    assert r2.ema9 == expected
    assert r2.vwap == Decimal("110")


def test_rounding_is_half_up_to_one_cent():
    assert round_price(Decimal("2.005")) == Decimal("2.01")
    assert round_price(Decimal("2.004")) == Decimal("2.00")
    assert round_price(Decimal("2.675")) == Decimal("2.68")


def test_default_config_matches_spec():
    cfg = AppConfig()
    assert cfg.session.first_entry_minutes_after_open == 15
    assert cfg.session.last_entry_minutes_before_close == 45
    assert cfg.session.flatten_minutes_before_close == 20
    assert cfg.entries.cooldown_after_stop_minutes == 5
    assert cfg.entries.max_trades_per_day == 6
    assert cfg.entries.max_consecutive_losses == 3
    assert cfg.contract.min_dte == 1 and cfg.contract.max_dte == 7
    assert cfg.contract.max_spread_pct == Decimal("0.08")
    assert cfg.contract.max_spread_dollars == Decimal("0.10")
    assert cfg.contract.min_mid == Decimal("0.50") and cfg.contract.max_mid == Decimal("10.00")
    assert cfg.sizing.risk_pct == Decimal("0.0025")
    assert cfg.sizing.max_contracts == 5
    assert cfg.sizing.max_cost_pct == Decimal("0.03")
    assert cfg.sizing.slippage_allowance == Decimal("0.02")
    assert cfg.orders.entry_limit_buffer == Decimal("0.01")
    assert cfg.orders.entry_timeout_seconds == 20
    assert cfg.orders.exit_reprice_seconds == 3
    assert cfg.orders.exit_reprices_before_market == 3
    assert cfg.exits.stop_loss_pct == Decimal("0.25")
    assert cfg.exits.profit_lock_trigger_pct == Decimal("0.20")
    assert cfg.exits.profit_lock_floor_pct == Decimal("0.05")
    assert cfg.exits.trail_activation_pct == Decimal("0.30")
    assert cfg.exits.trail_distance_pct == Decimal("0.12")
    assert cfg.exits.max_hold_minutes == 60
    assert cfg.data.stale_quote_warning_seconds == 30
    assert cfg.data.stale_quote_exit_seconds == 90
    assert cfg.risk.daily_loss_limit_pct == Decimal("0.01")
    assert cfg.safety.broker_stop_on is True
    assert cfg.safety.require_broker_stop is False


def test_project_config_yaml_loads_and_equals_defaults():
    cfg = load_config("config.yaml")
    assert cfg == AppConfig()


def test_config_rejects_profit_lock_floor_above_trigger():
    with pytest.raises(ConfigError, match="floor"):
        make_config(exits__profit_lock_floor_pct=Decimal("0.25"))


def test_config_rejects_lock_floor_equal_to_trigger():
    with pytest.raises(ConfigError, match="floor"):
        make_config(exits__profit_lock_floor_pct=Decimal("0.20"))


def test_config_rejects_bad_session_order():
    with pytest.raises(ConfigError, match="later than the flatten|earlier than the flatten"):
        make_config(session__last_entry_minutes_before_close=15, session__flatten_minutes_before_close=20)
    with pytest.raises(ConfigError, match="last entry"):
        make_config(session__first_entry_minutes_after_open=300, session__last_entry_minutes_before_close=100)


def test_config_rejects_bad_contract_and_stale_ranges():
    with pytest.raises(ConfigError, match="min_dte"):
        make_config(contract__min_dte=8, contract__max_dte=7)
    with pytest.raises(ConfigError, match="min_mid"):
        make_config(contract__min_mid=Decimal("11"), contract__max_mid=Decimal("10"))
    with pytest.raises(ConfigError, match="stale quote warning"):
        make_config(data__stale_quote_warning_seconds=100, data__stale_quote_exit_seconds=90)
    with pytest.raises(ConfigError, match="require_broker_stop"):
        make_config(safety__broker_stop_on=False, safety__require_broker_stop=True)


def test_config_rejects_unknown_keys_and_bad_numbers():
    with pytest.raises(ConfigError):
        config_from_dict({"unknown": {}})
    with pytest.raises(ConfigError):
        make_config(sizing__risk_pct=Decimal("-0.1"))
    with pytest.raises(ConfigError):
        config_from_dict([])


def test_load_config_missing_file_is_clear(tmp_path):
    with pytest.raises(ConfigErrorAlias, match="not found"):
        load_config(tmp_path / "missing.yaml")


def test_session_windows_normal_day(day):
    cfg = AppConfig()
    schedule = SessionSchedule([TradingDay.normal(day)])
    today = schedule.day_for(day)
    start, end = schedule.entry_window(today, cfg)
    assert to_ny(start).strftime("%H:%M") == "09:45"
    assert to_ny(end).strftime("%H:%M") == "15:15"
    assert to_ny(schedule.flatten_time(today, cfg)).strftime("%H:%M") == "15:40"


def test_session_windows_early_close_day():
    cfg = AppConfig()
    early = date(2026, 11, 27)
    schedule = SessionSchedule([TradingDay.normal(early, open_time=time(9, 30), close_time=time(13, 0))])
    today = schedule.day_for(early)
    start, end = schedule.entry_window(today, cfg)
    assert to_ny(start).strftime("%H:%M") == "09:45"
    assert to_ny(end).strftime("%H:%M") == "12:15"
    assert to_ny(schedule.flatten_time(today, cfg)).strftime("%H:%M") == "12:40"


def test_entry_window_status_boundaries(day):
    cfg = AppConfig()
    schedule = SessionSchedule()
    assert schedule.entry_window_status(at_ny(day, 9, 44), cfg) == "BEFORE_WINDOW"
    assert schedule.entry_window_status(at_ny(day, 9, 45), cfg) == "ALLOWED"
    assert schedule.entry_window_status(at_ny(day, 15, 15), cfg) == "ALLOWED"
    assert schedule.entry_window_status(at_ny(day, 15, 16), cfg) == "AFTER_WINDOW"
    assert schedule.entry_window_status(at_ny(date(2026, 12, 19), 10, 0), cfg) == "CLOSED"


def test_weekend_and_regular_bar_filter(day):
    schedule = SessionSchedule()
    assert schedule.day_for(date(2026, 12, 19)) is None
    assert schedule.is_regular_bar_time(at_ny(day, 9, 29)) is False
    assert schedule.is_regular_bar_time(at_ny(day, 9, 30)) is True
    assert schedule.is_regular_bar_time(at_ny(day, 15, 59)) is True
    assert schedule.is_regular_bar_time(at_ny(day, 16, 0)) is False


def test_time_zones_show_new_york_and_dubai_correctly_in_winter_and_summer():
    winter = at_ny(date(2026, 12, 17), 10, 32)
    assert to_ny(winter).strftime("%H:%M %Z") == "10:32 EST"
    assert to_dubai(winter).strftime("%H:%M %Z") == "19:32 +04"
    assert dual_time(winter) == "2026-12-17 10:32:00 EST / 2026-12-17 19:32:00 +04"

    summer = at_ny(date(2026, 7, 15), 10, 32)
    assert to_ny(summer).strftime("%H:%M %Z") == "10:32 EDT"
    assert to_dubai(summer).strftime("%H:%M %Z") == "18:32 +04"


def test_previous_trading_days_skip_weekend():
    schedule = SessionSchedule()
    prev = schedule.previous_trading_days(date(2026, 12, 21), 3)  # Monday
    assert [d.date.isoformat() for d in prev] == ["2026-12-16", "2026-12-17", "2026-12-18"]
