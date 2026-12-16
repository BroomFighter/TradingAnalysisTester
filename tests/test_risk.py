"""Specification tests 1-6 and 10: floors, sizing, blocked trades, reset time."""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from backend.config import load_config
from backend.risk.engine import AccountState, compute_floors, evaluate_trade
from backend.risk.profiles import load_profiles
from backend.risk.sizing import position_size
from backend.timeutil import PRAGUE, prague_midnight_utc

CFG = load_config()
PROFILES = load_profiles(CFG)


def test_1_two_step_floors():
    profile = PROFILES["ftmo_2step"]
    assert profile.max_loss_type == "static"
    state = AccountState.simple(100_000, 104_000)
    floors = compute_floors(state, profile)
    assert floors.daily_floor == Decimal("99000.00")
    assert floors.max_loss_floor == Decimal("90000.00")


def test_2_one_step_floors_and_next_day():
    profile = PROFILES["ftmo_1step"]
    state = AccountState(
        initial_balance=Decimal("100000"),
        balance=Decimal("104000"),
        equity=Decimal("104000"),
        midnight_balance=Decimal("104000"),
        highest_midnight_balance=Decimal("104000"),
        highest_closed_balance=Decimal("104000"),
    )
    floors = compute_floors(state, profile)
    assert floors.daily_floor == Decimal("101000.00")
    assert floors.max_loss_floor == Decimal("94000.00")
    # Next midnight balance is 101,000: daily floor falls, trailing max-loss floor does not.
    state2 = AccountState(
        initial_balance=Decimal("100000"),
        balance=Decimal("101000"),
        equity=Decimal("101000"),
        midnight_balance=Decimal("101000"),
        highest_midnight_balance=Decimal("104000"),
        highest_closed_balance=Decimal("104000"),
    )
    floors2 = compute_floors(state2, profile)
    assert floors2.daily_floor == Decimal("98000.00")
    assert floors2.max_loss_floor == Decimal("94000.00")


def test_3_eurusd_size():
    res = position_size(CFG.symbol("EURUSD"), 50, 1.1000, 1.0980, commission_per_lot=0)
    assert res.lots == Decimal("0.25")
    assert res.below_min_lot is False


def test_4_xauusd_size():
    res = position_size(CFG.symbol("XAUUSD"), 50, 2400.00, 2390.00, commission_per_lot=0)
    assert res.lots == Decimal("0.05")


def test_5_usdjpy_size():
    res = position_size(CFG.symbol("USDJPY"), 50, 150.00, 149.70, commission_per_lot=0)
    assert res.lots == Decimal("0.25")


def test_6_blocked_trade_arithmetic():
    profile = PROFILES["ftmo_2step"]
    state = AccountState(
        initial_balance=Decimal("100000"),
        balance=Decimal("104000"),
        equity=Decimal("99600"),
        midnight_balance=Decimal("104000"),
        highest_midnight_balance=Decimal("104000"),
        highest_closed_balance=Decimal("104000"),
    )
    decision = evaluate_trade(
        state, profile, CFG.risk, new_risk_cash=500, symbol="EURUSD", market="forex"
    )
    assert decision.status == "BLOCKED"
    assert decision.buffer_cash == Decimal("1000.00")
    check = next(c for c in decision.checks if c.name == "Headroom after worst case")
    assert not check.passed
    assert "99,600" in check.detail and "100,000" in check.detail


def test_size_below_min_lot_is_no_trade():
    res = position_size(CFG.symbol("EURUSD"), 0.01, 1.1000, 1.0980, commission_per_lot=0)
    assert res.below_min_lot and res.lots == 0


def test_10_prague_reset_dubai_time():
    winter = prague_midnight_utc(date(2026, 1, 15))
    summer = prague_midnight_utc(date(2026, 7, 15))
    from zoneinfo import ZoneInfo

    dubai = ZoneInfo("Asia/Dubai")
    assert winter.astimezone(dubai).strftime("%H:%M") == "03:00"
    assert summer.astimezone(dubai).strftime("%H:%M") == "02:00"
    assert winter.astimezone(timezone.utc).strftime("%H:%M") == "23:00"
    assert summer.astimezone(timezone.utc).strftime("%H:%M") == "22:00"


def test_allowed_trade_passes():
    profile = PROFILES["ftmo_2step"]
    state = AccountState.simple(100_000, 100_000)
    decision = evaluate_trade(state, profile, CFG.risk, 500, "BTC", "crypto")
    assert decision.status == "OK"
    assert decision.headroom_after > 0


def test_correlated_group_cap_blocks():
    profile = PROFILES["ftmo_2step"]
    state = AccountState.simple(100_000, 100_000)
    decision = evaluate_trade(
        state, profile, CFG.risk, 500, "GBPUSD", "forex",
        correlated_open_risk={"usd_majors": Decimal("800")},
    )
    assert decision.status == "BLOCKED"
