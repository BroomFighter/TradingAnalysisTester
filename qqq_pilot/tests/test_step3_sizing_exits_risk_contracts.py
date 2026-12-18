from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest

from bot.config import AppConfig
from bot.contracts import (
    build_occ,
    check_entry_quote,
    parse_occ,
    select_contract,
)
from bot.exits import (
    BROKER_STOP,
    DAILY_LOSS_LIMIT,
    DATA_STALE,
    END_OF_DAY,
    KILL_SWITCH,
    OPPOSITE_SIGNAL,
    PROFIT_LOCK,
    STOP_INITIAL,
    TIME_STOP,
    TRAILING,
    ExitManager,
    decide_exit,
)
from bot.models import OptionContractInfo, OptionQuote
from bot.risk import (
    DAILY_LOSS,
    MAX_CONSECUTIVE_LOSSES,
    MAX_TRADES,
    REJECTED_COOLDOWN,
    RiskManager,
)
from bot.sizing import (
    REJECTED_BUYING_POWER,
    REJECTED_COST_TOO_HIGH,
    REJECTED_TOO_SMALL,
    size_position,
)

from conftest import at_ny, make_config, make_quote


# ---------------------------------------------------------------------------
# Sizing
# ---------------------------------------------------------------------------


def test_sizing_example_gives_four_contracts():
    cfg = AppConfig()
    result = size_position(Decimal("100000"), Decimal("2.00"), Decimal("100000"), cfg)
    assert result.risk_cash == Decimal("250.0000")
    assert result.stop_price == Decimal("1.50")
    assert result.risk_per_contract == Decimal("52.0000")
    assert result.qty == 4
    assert result.ok
    assert result.cost == Decimal("800.00")


def test_sizing_caps_by_max_contracts():
    cfg = make_config(sizing__risk_pct=Decimal("0.05"))  # risk $5,000
    result = size_position(Decimal("100000"), Decimal("2.00"), Decimal("100000"), cfg)
    assert result.qty == 5


def test_too_small_equity_gives_no_trade_with_reason():
    cfg = AppConfig()
    result = size_position(Decimal("1000"), Decimal("2.00"), Decimal("1000"), cfg)
    assert result.qty == 0
    assert result.reason == REJECTED_TOO_SMALL
    assert result.ok is False


def test_too_expensive_trade_by_risk_gives_no_trade():
    cfg = AppConfig()
    result = size_position(Decimal("100000"), Decimal("50.00"), Decimal("100000"), cfg)
    assert result.qty == 0
    assert result.reason == REJECTED_TOO_SMALL


def test_cost_cap_gives_no_trade_when_cost_limit_too_low():
    cfg = make_config(sizing__max_cost_pct=Decimal("0.0001"))  # $10 max cost
    result = size_position(Decimal("100000"), Decimal("2.00"), Decimal("100000"), cfg)
    assert result.qty == 0
    assert result.reason == REJECTED_COST_TOO_HIGH


def test_buying_power_caps_or_rejects():
    cfg = AppConfig()
    reduced = size_position(Decimal("100000"), Decimal("2.00"), Decimal("450"), cfg)
    assert reduced.qty == 2
    assert reduced.ok
    rejected = size_position(Decimal("100000"), Decimal("2.00"), Decimal("150"), cfg)
    assert rejected.qty == 0
    assert rejected.reason == REJECTED_BUYING_POWER


# ---------------------------------------------------------------------------
# Exits
# ---------------------------------------------------------------------------


def test_exit_example_reproduces_every_stop_value_reason_and_never_falls(day):
    cfg = AppConfig()
    manager = ExitManager(Decimal("2.00"), cfg)
    assert manager.stop == Decimal("1.50")
    assert manager.rule == STOP_INITIAL

    d = manager.update_with_mark(Decimal("2.00"))
    assert d.stop == Decimal("1.50") and d.rule == STOP_INITIAL and not d.exit

    # Peak 2.40 -> profit lock at 2.10.
    d = manager.update_with_mark(Decimal("2.40"))
    assert d.stop == Decimal("2.10") and d.rule == PROFIT_LOCK and not d.exit
    assert d.stop_changed

    # Peak 2.60 -> trail at 2.29.
    d = manager.update_with_mark(Decimal("2.60"))
    assert d.stop == Decimal("2.29") and d.rule == TRAILING and not d.exit

    # Peak 3.00 -> trail at 2.64.
    d = manager.update_with_mark(Decimal("3.00"))
    assert d.stop == Decimal("2.64") and d.rule == TRAILING and not d.exit

    # Mark falls to 2.80: stop stays 2.64.
    d = manager.update_with_mark(Decimal("2.80"))
    assert d.stop == Decimal("2.64") and d.rule == TRAILING and not d.exit
    assert not d.stop_changed

    # Mark at 2.64 exits as TRAILING.
    d = manager.update_with_mark(Decimal("2.64"))
    assert d.exit and d.reason == TRAILING and d.stop == Decimal("2.64")

    stops = [Decimal("1.50"), Decimal("2.10"), Decimal("2.29"), Decimal("2.64"), Decimal("2.64"), Decimal("2.64")]
    for a, b in zip(stops, stops[1:]):
        assert b >= a


def test_peak_2_40_then_mark_2_10_exits_profit_lock(day):
    manager = ExitManager(Decimal("2.00"), AppConfig())
    manager.update_with_mark(Decimal("2.40"))
    d = manager.update_with_mark(Decimal("2.10"))
    assert d.exit and d.reason == PROFIT_LOCK
    assert d.stop == Decimal("2.10")


def test_stop_can_trigger_on_first_mark_at_peak_jump(day):
    manager = ExitManager(Decimal("2.00"), AppConfig())
    manager.update_with_mark(Decimal("3.00"))
    assert manager.stop == Decimal("2.64")
    d = manager.update_with_mark(Decimal("2.50"))
    assert d.exit and d.reason == TRAILING


def test_initial_stop_exit_reason(day):
    manager = ExitManager(Decimal("2.00"), AppConfig())
    d = manager.update_with_mark(Decimal("1.50"))
    assert d.exit and d.reason == STOP_INITIAL


def test_stop_rounding_half_up(day):
    manager = ExitManager(Decimal("2.01"), AppConfig())
    # 2.01 * 0.75 = 1.5075 -> 1.51
    assert manager.stop == Decimal("1.51")


def test_exit_manager_restore_keeps_stop(day):
    cfg = AppConfig()
    original = ExitManager(Decimal("2.00"), cfg)
    original.update_with_mark(Decimal("2.60"))
    restored = ExitManager.from_snapshot(
        Decimal("2.00"), original.stop, original.rule, original.peak,
        original.lock_armed, original.trail_armed, cfg,
    )
    assert restored.stop == Decimal("2.29")
    assert restored.rule == TRAILING
    d = restored.update_with_mark(Decimal("2.29"))
    assert d.exit and d.reason == TRAILING


def _exit_decide(manager, mark, *, now, entry_time, last_valid, force=None, opposite=False, config=None):
    return decide_exit(
        manager, mark,
        now=now, entry_time=entry_time, last_valid_quote_time=last_valid,
        force_reason=force, opposite_signal=opposite, config=config or AppConfig(),
    )


def test_exit_priority_forced_exits_beat_stop(day):
    cfg = AppConfig()
    now = at_ny(day, 11, 0)
    entry = at_ny(day, 10, 0)
    for force in (KILL_SWITCH, DAILY_LOSS_LIMIT, END_OF_DAY):
        manager = ExitManager(Decimal("2.00"), cfg)
        reason, decision = _exit_decide(
            manager, Decimal("1.00"), now=now, entry_time=entry, last_valid=now, force=force, config=cfg
        )
        assert reason == force
        assert decision is not None and decision.stop == Decimal("1.50")


def test_exit_priority_stop_beats_stale_time_and_opposite(day):
    cfg = AppConfig()
    now = at_ny(day, 12, 0)
    entry = at_ny(day, 9, 30)
    manager = ExitManager(Decimal("2.00"), cfg)
    reason, _ = _exit_decide(
        manager, Decimal("1.40"), now=now, entry_time=entry,
        last_valid=now - timedelta(seconds=200), opposite=True, config=cfg,
    )
    assert reason == STOP_INITIAL


def test_exit_priority_stale_beats_time_and_opposite(day):
    cfg = AppConfig()
    now = at_ny(day, 12, 0)
    entry = at_ny(day, 9, 30)
    manager = ExitManager(Decimal("2.00"), cfg)
    reason, _ = _exit_decide(
        manager, Decimal("2.00"), now=now, entry_time=entry,
        last_valid=now - timedelta(seconds=90), opposite=True, config=cfg,
    )
    assert reason == DATA_STALE


def test_exit_priority_time_stop_beats_opposite(day):
    cfg = AppConfig()
    now = at_ny(day, 11, 0, 1)
    entry = at_ny(day, 10, 0)
    manager = ExitManager(Decimal("2.00"), cfg)
    reason, _ = _exit_decide(
        manager, Decimal("2.00"), now=now, entry_time=entry,
        last_valid=now, opposite=True, config=cfg,
    )
    assert reason == TIME_STOP


def test_exit_priority_opposite_last_and_no_exit_when_safe(day):
    cfg = AppConfig()
    now = at_ny(day, 10, 30)
    entry = at_ny(day, 10, 0)
    manager = ExitManager(Decimal("2.00"), cfg)
    reason, _ = _exit_decide(manager, Decimal("2.00"), now=now, entry_time=entry, last_valid=now, opposite=True, config=cfg)
    assert reason == OPPOSITE_SIGNAL
    reason, _ = _exit_decide(manager, Decimal("2.00"), now=now, entry_time=entry, last_valid=now, opposite=False, config=cfg)
    assert reason is None


def test_exit_priority_stop_beats_stale_when_force_absent(day):
    cfg = AppConfig()
    now = at_ny(day, 10, 30)
    entry = at_ny(day, 10, 0)
    manager = ExitManager(Decimal("2.00"), cfg)
    reason, _ = _exit_decide(manager, Decimal("1.50"), now=now, entry_time=entry, last_valid=now - timedelta(seconds=100), config=cfg)
    assert reason == STOP_INITIAL


# ---------------------------------------------------------------------------
# Risk
# ---------------------------------------------------------------------------


def test_daily_loss_example_trips_and_flattens_signal(day):
    cfg = AppConfig()
    risk = RiskManager.fresh(cfg, day, equity=Decimal("99400"), last_equity=Decimal("100000"))
    risk.realized_pnl = Decimal("-600")
    tripped, day_pnl, limit = risk.check_daily_loss(Decimal("-450"), account_equity_delta=Decimal("-1050"))
    assert tripped is True
    assert day_pnl == Decimal("-1050")
    assert limit == Decimal("1000")
    assert risk.stopped_for_day is True
    assert risk.stopped_reason == DAILY_LOSS
    assert risk.entry_block_reason(at_ny(day, 11, 0)) == "REJECTED_DAILY_LIMIT"


def test_daily_loss_does_not_trip_just_above_limit(day):
    cfg = AppConfig()
    risk = RiskManager.fresh(cfg, day, last_equity=Decimal("100000"))
    risk.realized_pnl = Decimal("-500")
    tripped, day_pnl, _ = risk.check_daily_loss(Decimal("-499.99"))
    assert tripped is False
    assert day_pnl == Decimal("-999.99")
    assert risk.stopped_for_day is False


def test_daily_loss_uses_worse_of_book_and_account(day):
    cfg = AppConfig()
    risk = RiskManager.fresh(cfg, day, last_equity=Decimal("100000"))
    risk.realized_pnl = Decimal("-300")
    tripped, day_pnl, _ = risk.check_daily_loss(Decimal("-100"), account_equity_delta=Decimal("-1100"))
    assert tripped is True
    assert day_pnl == Decimal("-1100")


def test_daily_loss_lock_survives_restart_and_resets_next_session(day):
    cfg = AppConfig()
    risk = RiskManager.fresh(cfg, day, last_equity=Decimal("100000"))
    risk.realized_pnl = Decimal("-1000")
    tripped, _, _ = risk.check_daily_loss(Decimal("0"))
    assert tripped
    snapshot = risk.snapshot()

    restored = RiskManager.from_snapshot(cfg, snapshot)
    assert restored.stopped_for_day is True
    assert restored.stopped_reason == DAILY_LOSS
    assert restored.entry_block_reason(at_ny(day, 14, 0)) == "REJECTED_DAILY_LIMIT"

    next_day = day + timedelta(days=1)
    assert restored.begin_session(next_day, equity=Decimal("99000"), last_equity=Decimal("99000")) is True
    assert restored.stopped_for_day is False
    assert restored.stopped_reason is None
    assert restored.daily_loss_tripped is False
    assert restored.realized_pnl == 0
    assert restored.trades_count == 0
    assert restored.entry_block_reason(at_ny(next_day, 10, 0)) is None


def test_same_session_begin_does_not_clear_daily_lock(day):
    cfg = AppConfig()
    risk = RiskManager.fresh(cfg, day, last_equity=Decimal("100000"))
    risk.stop_for_day(DAILY_LOSS)
    changed = risk.begin_session(day, equity=Decimal("99000"), last_equity=Decimal("100000"))
    assert changed is False
    assert risk.stopped_for_day is True


def test_max_trades_stops_entries_for_day(day):
    cfg = make_config(entries__max_trades_per_day=2, entries__max_consecutive_losses=10)
    risk = RiskManager.fresh(cfg, day, last_equity=Decimal("100000"))
    risk.on_exit(at_ny(day, 10, 0), Decimal("10"), stop_based=False)
    assert risk.entry_block_reason(at_ny(day, 10, 1)) is None
    risk.on_exit(at_ny(day, 10, 5), Decimal("10"), stop_based=False)
    assert risk.stopped_for_day is True
    assert risk.stopped_reason == MAX_TRADES
    assert risk.entry_block_reason(at_ny(day, 10, 6)) == "REJECTED_MAX_TRADES"


def test_max_consecutive_losses_stops_entries_and_win_resets_streak(day):
    cfg = make_config(entries__max_trades_per_day=10, entries__max_consecutive_losses=3)
    risk = RiskManager.fresh(cfg, day, last_equity=Decimal("100000"))
    risk.on_exit(at_ny(day, 10, 0), Decimal("-10"), stop_based=False)
    risk.on_exit(at_ny(day, 10, 5), Decimal("-5"), stop_based=False)
    assert risk.consecutive_losses == 2
    risk.on_exit(at_ny(day, 10, 10), Decimal("5"), stop_based=False)
    assert risk.consecutive_losses == 0
    assert risk.stopped_for_day is False
    risk.on_exit(at_ny(day, 10, 15), Decimal("-1"), stop_based=False)
    risk.on_exit(at_ny(day, 10, 20), Decimal("-1"), stop_based=False)
    risk.on_exit(at_ny(day, 10, 25), Decimal("-1"), stop_based=False)
    assert risk.stopped_for_day is True
    assert risk.stopped_reason == MAX_CONSECUTIVE_LOSSES
    assert risk.entry_block_reason(at_ny(day, 10, 30)) == "REJECTED_MAX_LOSSES"


def test_cooldown_only_after_stop_based_exit(day):
    cfg = AppConfig()
    risk = RiskManager.fresh(cfg, day, last_equity=Decimal("100000"))
    risk.on_exit(at_ny(day, 10, 0), Decimal("10"), stop_based=True)
    assert risk.entry_block_reason(at_ny(day, 10, 4, 59)) == REJECTED_COOLDOWN
    assert risk.entry_block_reason(at_ny(day, 10, 5, 0)) is None
    risk2 = RiskManager.fresh(cfg, day, last_equity=Decimal("100000"))
    risk2.on_exit(at_ny(day, 10, 0), Decimal("10"), stop_based=False)
    assert risk2.entry_block_reason(at_ny(day, 10, 1)) is None


# ---------------------------------------------------------------------------
# Contracts and OCC symbols
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "symbol, root, expiry, kind, strike",
    [
        ("QQQ261218C00612000", "QQQ", date(2026, 12, 18), "call", Decimal("612")),
        ("QQQ270115P00512500", "QQQ", date(2027, 1, 15), "put", Decimal("512.5")),
        ("SPY261218C00612000", "SPY", date(2026, 12, 18), "call", Decimal("612")),
        ("QQQ261218C00612001", "QQQ", date(2026, 12, 18), "call", Decimal("612.001")),
        ("QQQ261218C00000500", "QQQ", date(2026, 12, 18), "call", Decimal("0.5")),
    ],
)
def test_occ_symbols_round_trip_exactly(symbol, root, expiry, kind, strike):
    parsed = parse_occ(symbol)
    assert parsed.root == root
    assert parsed.expiration == expiry
    assert parsed.contract_type == kind
    assert parsed.strike == strike
    assert parsed.symbol == symbol
    assert build_occ(root, expiry, kind, strike) == symbol


def test_occ_rejects_bad_symbols_and_strikes():
    for bad in ["", "QQQ", "QQQ261332C00612000", "QQQ261218X00612000", "QQQ261218C612000", "ABC!261218C00612000"]:
        with pytest.raises(ValueError):
            parse_occ(bad)
    with pytest.raises(ValueError):
        build_occ("QQQ", date(2026, 12, 18), "call", Decimal("0"))
    with pytest.raises(ValueError):
        build_occ("QQQ", date(2026, 12, 18), "straddle", Decimal("1"))
    with pytest.raises(ValueError):
        build_occ("QQQ", date(2026, 12, 18), "call", Decimal("1.0001"))


def _contract(symbol, expiry, strike, kind, tradable=True, status="active"):
    return OptionContractInfo(
        symbol=symbol,
        underlying_symbol="QQQ",
        expiration_date=expiry,
        strike_price=Decimal(str(strike)),
        contract_type=kind,
        tradable=tradable,
        status=status,
    )


def test_contract_selection_nearest_expiry_then_nearest_strike():
    cfg = AppConfig()
    today = date(2026, 12, 17)
    contracts = [
        _contract("QQQ261218C00612000", date(2026, 12, 18), 612, "call"),
        _contract("QQQ261218C00613000", date(2026, 12, 18), 613, "call"),
        _contract("QQQ261221C00612000", date(2026, 12, 21), 612, "call"),
        _contract("QQQ261218P00612000", date(2026, 12, 18), 612, "put"),
    ]
    result = select_contract(contracts, "CALL", Decimal("612.40"), today, cfg)
    assert result.reason is None
    assert result.contract is not None
    assert result.contract.symbol == "QQQ261218C00612000"
    put = select_contract(contracts, "PUT", Decimal("612.40"), today, cfg)
    assert put.contract is not None and put.contract.symbol == "QQQ261218P00612000"


def test_contract_selection_tie_breaks_lower_for_calls_higher_for_puts():
    cfg = AppConfig()
    today = date(2026, 12, 17)
    contracts = [
        _contract("QQQ261218C00612000", date(2026, 12, 18), 612, "call"),
        _contract("QQQ261218C00613000", date(2026, 12, 18), 613, "call"),
        _contract("QQQ261218P00612000", date(2026, 12, 18), 612, "put"),
        _contract("QQQ261218P00613000", date(2026, 12, 18), 613, "put"),
    ]
    call = select_contract(contracts, "CALL", Decimal("612.5"), today, cfg)
    put = select_contract(contracts, "PUT", Decimal("612.5"), today, cfg)
    assert call.contract is not None and call.contract.strike_price == Decimal("612")
    assert put.contract is not None and put.contract.strike_price == Decimal("613")


def test_contract_selection_skips_untradable_inactive_and_wrong_dte():
    cfg = AppConfig()
    today = date(2026, 12, 17)
    contracts = [
        _contract("QQQ261217C00612000", date(2026, 12, 17), 612, "call"),  # 0 DTE, below min
        _contract("QQQ261218C00612000", date(2026, 12, 18), 612, "call", tradable=False),
        _contract("QQQ261218C00613000", date(2026, 12, 18), 613, "call", status="inactive"),
        _contract("QQQ261225C00612000", date(2026, 12, 25), 612, "call"),  # 8 DTE, above max
    ]
    result = select_contract(contracts, "CALL", Decimal("612"), today, cfg)
    assert result.contract is None
    assert result.reason == "REJECTED_NO_CONTRACT"


def test_contract_selection_dte_boundaries_inclusive():
    cfg = AppConfig()
    today = date(2026, 12, 17)
    one = _contract("QQQ261218C00612000", date(2026, 12, 18), 612, "call")
    seven = _contract("QQQ261224C00612000", date(2026, 12, 24), 612, "call")
    assert select_contract([one], "CALL", Decimal("612"), today, cfg).contract == one
    assert select_contract([seven], "CALL", Decimal("612"), today, cfg).contract == seven


def test_quote_checks(day):
    cfg = AppConfig()
    ts = at_ny(day, 10, 0)
    assert check_entry_quote(make_quote(ts, "1.00", "1.05"), cfg).ok
    assert check_entry_quote(make_quote(ts, "0", "1.00"), cfg).reason == "REJECTED_ZERO_BID"
    assert check_entry_quote(make_quote(ts, "1.10", "1.00"), cfg).reason == "REJECTED_CROSSED_QUOTE"
    assert check_entry_quote(make_quote(ts, "1.00", "1.11"), cfg).reason == "REJECTED_SPREAD"  # $0.11 > $0.10
    assert check_entry_quote(make_quote(ts, "0.50", "0.60"), cfg).reason == "REJECTED_SPREAD"  # 18% > 8%
    assert check_entry_quote(make_quote(ts, "0.45", "0.46"), cfg).reason == "REJECTED_MID_RANGE"
    assert check_entry_quote(make_quote(ts, "10.00", "10.05"), cfg).reason == "REJECTED_MID_RANGE"
    okish = check_entry_quote(make_quote(ts, "0.50", "0.54"), cfg)  # 7.7%, mid .52
    assert okish.ok
