"""Replay and ATR signal report.

Replay feeds historical, closed 1-minute QQQ IEX bars through the same
IndicatorState and Strategy classes the live paper bot uses. It lists every
cross signal; it does NOT simulate option fills or option profits, because the
free Alpaca plan does not include historical option quotes.

The report measures how far QQQ moved in the signal's direction after 5, 15
and 30 minutes, in ATR(14) units, next to random times with a random direction.
That is a check of the QQQ entry signal, not of option P&L.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Iterable, Optional

from .clock import SessionSchedule, TradingDay, dual_time, to_ny
from .config import AppConfig, load_config
from .errors import ConfigError
from .indicators import IndicatorState
from .models import Bar, D, Signal, decimal_to_str
from .rate_limit import RateLimiter
from .settings import Settings
from .strategy import READY, Strategy

HORIZONS = (5, 15, 30)
ATR_PERIOD = 14
DEFAULT_RANDOM_SAMPLES = 500
DEFAULT_REPORT_SEED = 20261217

# Imported at module level so tests can replace them with fake clients without network.
from .broker.alpaca_broker import AlpacaBroker  # noqa: E402
from .data.feed import AlpacaMarketData  # noqa: E402


@dataclass
class ReplayData:
    start_date: date
    end_date: date
    schedule: SessionSchedule
    all_bars: list[Bar]
    warmup_bars: list[Bar]
    replay_bars: list[Bar]


def parse_date_range(start: str, end: str) -> tuple[date, date]:
    try:
        start_date = date.fromisoformat(str(start))
        end_date = date.fromisoformat(str(end))
    except ValueError as exc:
        raise ValueError("Dates must use YYYY-MM-DD, for example 2026-12-01") from exc
    if start_date > end_date:
        raise ValueError("--start must be on or before --end")
    return start_date, end_date


def load_replay_bars(
    market_data,
    start_date: date,
    end_date: date,
    schedule: SessionSchedule,
    *,
    warmup_days: int = 3,
) -> ReplayData:
    """Fetch historical IEX bars plus warmup days and keep regular-hours closed bars."""
    warm_days = schedule.previous_trading_days(start_date, warmup_days)
    if warm_days:
        fetch_start = warm_days[0].open
    else:
        fetch_start = TradingDay.normal(start_date).open
    end_day = schedule.day_for(end_date) or TradingDay.normal(end_date)
    fetch_end = end_day.close
    raw = market_data.get_bars(fetch_start, fetch_end, "QQQ")
    clean: list[Bar] = []
    seen: set[datetime] = set()
    for bar in sorted(raw, key=lambda b: b.timestamp):
        if bar.symbol.upper() != "QQQ":
            continue
        if not schedule.is_regular_bar_time(bar.timestamp):
            continue
        if bar.timestamp + timedelta(minutes=1) > fetch_end:
            continue
        if bar.timestamp in seen:
            continue
        seen.add(bar.timestamp)
        clean.append(bar)
    warmup = [b for b in clean if to_ny(b.timestamp).date() < start_date]
    replay_bars = [b for b in clean if start_date <= to_ny(b.timestamp).date() <= end_date]
    return ReplayData(
        start_date=start_date,
        end_date=end_date,
        schedule=schedule,
        all_bars=clean,
        warmup_bars=warmup,
        replay_bars=replay_bars,
    )


def replay_strategy(
    bars: Iterable[Bar],
    config: AppConfig,
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
) -> list[Signal]:
    """Run the live IndicatorState + Strategy over bars and return every cross signal.

    The indicators are fed from the first bar (warmup included). Signals are
    returned only for bars whose New York date is inside [start_date, end_date]
    when those bounds are supplied. No future bar is used for any decision.
    """
    state = IndicatorState()
    strategy = Strategy(config)
    signals: list[Signal] = []
    for bar in sorted(bars, key=lambda b: b.timestamp):
        row = state.update(bar)
        signal = strategy.observe(row)
        if signal is None:
            continue
        day = to_ny(signal.timestamp).date()
        if start_date is not None and day < start_date:
            continue
        if end_date is not None and day > end_date:
            continue
        signals.append(signal)
    return signals


def compute_atr_by_index(bars: list[Bar], period: int = ATR_PERIOD) -> list[Optional[Decimal]]:
    """Simple average true range over the `period` bars ending at each bar.

    True range = max(high - low, abs(high - previous close), abs(low - previous close)).
    The first bar of a session uses its own open as the previous close. ATR is
    None until there are `period` bars in the same New York session.
    """
    result: list[Optional[Decimal]] = []
    for i, bar in enumerate(bars):
        session = to_ny(bar.timestamp).date()
        if i < period - 1:
            result.append(None)
            continue
        window = bars[i - period + 1 : i + 1]
        if any(to_ny(item.timestamp).date() != session for item in window):
            result.append(None)
            continue
        total = Decimal("0")
        for j in range(i - period + 1, i + 1):
            current = bars[j]
            previous = bars[j - 1] if j > 0 and to_ny(bars[j - 1].timestamp).date() == session else None
            previous_close = D(previous.close) if previous is not None else D(current.open)
            high = D(current.high)
            low = D(current.low)
            tr = max(high - low, abs(high - previous_close), abs(low - previous_close))
            total += tr
        atr = total / Decimal(period)
        result.append(atr if atr > 0 else None)
    return result


@dataclass
class SignalMove:
    signal: Signal
    signal_bar_index: Optional[int]
    atr: Optional[Decimal]
    atr_units: dict[int, Optional[Decimal]] = field(default_factory=dict)


@dataclass
class HorizonSummary:
    horizon: int
    signal_n: int
    signal_avg: Optional[Decimal]
    signal_positive_share: Optional[Decimal]
    random_n: int
    random_avg: Optional[Decimal]
    random_positive_share: Optional[Decimal]


@dataclass
class SignalReport:
    start_date: date
    end_date: date
    seed: int
    random_samples_requested: int
    random_candidates: int
    rows: list[SignalMove]
    summaries: list[HorizonSummary]
    atr_period: int = ATR_PERIOD


def _directional_move(
    bars: list[Bar],
    by_ts: dict[datetime, int],
    index: int,
    direction: str,
    horizon: int,
    atr: Optional[Decimal],
) -> Optional[Decimal]:
    if atr is None or atr <= 0:
        return None
    base = bars[index]
    target_ts = base.timestamp + timedelta(minutes=horizon)
    target_index = by_ts.get(target_ts)
    if target_index is None:
        return None
    target = bars[target_index]
    if to_ny(target.timestamp).date() != to_ny(base.timestamp).date():
        return None
    if direction.upper() == "CALL":
        move = D(target.close) - D(base.close)
    else:
        move = D(base.close) - D(target.close)
    return move / atr


def _avg(values: list[Decimal]) -> Optional[Decimal]:
    if not values:
        return None
    return sum(values, Decimal("0")) / Decimal(len(values))


def _positive_share(values: list[Decimal]) -> Optional[Decimal]:
    if not values:
        return None
    positive = sum(1 for value in values if value > 0)
    return Decimal(positive) / Decimal(len(values))


def build_signal_report(
    signals: list[Signal],
    replay_bars: list[Bar],
    *,
    start_date: date,
    end_date: date,
    random_samples: int = DEFAULT_RANDOM_SAMPLES,
    seed: int = DEFAULT_REPORT_SEED,
    atr_period: int = ATR_PERIOD,
) -> SignalReport:
    """Measure directional QQQ moves after each signal and at random times."""
    bars = sorted(replay_bars, key=lambda b: b.timestamp)
    by_ts = {bar.timestamp: i for i, bar in enumerate(bars)}
    atr_values = compute_atr_by_index(bars, atr_period)

    rows: list[SignalMove] = []
    for signal in signals:
        index = by_ts.get(signal.timestamp)
        atr = atr_values[index] if index is not None else None
        units: dict[int, Optional[Decimal]] = {}
        for horizon in HORIZONS:
            if index is None:
                units[horizon] = None
            else:
                units[horizon] = _directional_move(bars, by_ts, index, signal.direction, horizon, atr)
        rows.append(SignalMove(signal=signal, signal_bar_index=index, atr=atr, atr_units=units))

    in_range = [
        i
        for i, bar in enumerate(bars)
        if start_date <= to_ny(bar.timestamp).date() <= end_date and atr_values[i] is not None
    ]
    rng = random.Random(seed)
    if len(in_range) <= random_samples:
        chosen = list(in_range)
    else:
        chosen = rng.sample(in_range, random_samples)
    random_units: dict[int, list[Decimal]] = {h: [] for h in HORIZONS}
    for index in chosen:
        direction = rng.choice(("CALL", "PUT"))
        for horizon in HORIZONS:
            value = _directional_move(bars, by_ts, index, direction, horizon, atr_values[index])
            if value is not None:
                random_units[horizon].append(value)

    summaries: list[HorizonSummary] = []
    for horizon in HORIZONS:
        signal_values = [row.atr_units[horizon] for row in rows if row.atr_units.get(horizon) is not None]
        summaries.append(
            HorizonSummary(
                horizon=horizon,
                signal_n=len(signal_values),
                signal_avg=_avg(signal_values),
                signal_positive_share=_positive_share(signal_values),
                random_n=len(random_units[horizon]),
                random_avg=_avg(random_units[horizon]),
                random_positive_share=_positive_share(random_units[horizon]),
            )
        )
    return SignalReport(
        start_date=start_date,
        end_date=end_date,
        seed=seed,
        random_samples_requested=random_samples,
        random_candidates=len(in_range),
        rows=rows,
        summaries=summaries,
        atr_period=atr_period,
    )


def _fmt_atr(value: Optional[Decimal]) -> str:
    if value is None:
        return "N/A"
    quantized = D(value).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
    return f"{quantized:+.3f}"


def _fmt_share(value: Optional[Decimal]) -> str:
    if value is None:
        return "N/A"
    return f"{(D(value) * Decimal('100')).quantize(Decimal('0.1'), rounding=ROUND_HALF_UP):.1f}%"


def format_replay_text(data: ReplayData, signals: list[Signal]) -> str:
    lines = [
        f"QQQ Pilot replay: {data.start_date.isoformat()} to {data.end_date.isoformat()} (New York dates)",
        f"Bars: {len(data.replay_bars)} regular-hours 1-minute QQQ bars; warmup bars fed first: {len(data.warmup_bars)}",
        "Data source: Alpaca IEX bars (partial market volume). Signals use the same IndicatorState and Strategy code as the live paper bot.",
        "Replay lists QQQ entry signals only. It does not simulate option fills or option profits, because the free plan has no historical option quotes.",
        "",
    ]
    if not signals:
        lines.append("No cross signals found in this range.")
        return "\n".join(lines)
    lines.append(f"{len(signals)} signal(s) found:")
    for signal in signals:
        row = signal.bar
        indicators = signal.indicators
        side = "above all" if signal.direction == "CALL" else "below all"
        line_text = (
            f"EMA9 {D(indicators['ema9']).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)}, "
            f"EMA21 {D(indicators['ema21']).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)}, "
            f"EMA50 {D(indicators['ema50']).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)}, "
            f"VWAP {D(indicators['vwap']).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)}"
        )
        status = "READY (would fire)" if signal.reason == READY else f"SKIPPED ({signal.reason})"
        lines.append(
            f"- {dual_time(signal.timestamp)} | {signal.direction} | QQQ close {D(signal.close).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)} "
            f"{side} lines ({line_text}) | previous close {D(signal.previous_close).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)} | {status}"
        )
    return "\n".join(lines)


def format_report_text(report: SignalReport) -> str:
    lines = [
        f"QQQ Pilot signal report: {report.start_date.isoformat()} to {report.end_date.isoformat()} (New York dates)",
        "",
        "IMPORTANT: this report measures QQQ price movement, NOT option profits. Option premiums move differently",
        "(they have their own spread, time decay and volatility), and this is a past-data learning check, not proof of future profit.",
        "",
        f"Method: ATR({report.atr_period}) is the simple average true range over the {report.atr_period} one-minute bars ending at the signal bar.",
        "For each horizon, the move is measured from the signal bar close to the close of the bar stamped N minutes later,",
        "in the signal's direction (CALL wants QQQ up; PUT wants QQQ down), divided by ATR at the signal bar.",
        "Positive is good for the signal's direction. N/A means not enough bars were left in the session or ATR was unavailable.",
        f"Random baseline: {report.random_samples_requested} random times in the same range (chosen from {report.random_candidates} eligible bars) with a random CALL/PUT direction, seed {report.seed}.",
        "",
        "Summary (average move in ATR units; positive share = share of cases that moved the right way)",
        f"{'Horizon':<8} {'Signals n':>9} {'Signal avg':>11} {'Signal win%':>11} {'Random n':>9} {'Random avg':>11} {'Random win%':>11}",
    ]
    for summary in report.summaries:
        lines.append(
            f"{str(summary.horizon) + ' min':<8} {summary.signal_n:>9} {_fmt_atr(summary.signal_avg):>11} "
            f"{_fmt_share(summary.signal_positive_share):>11} {summary.random_n:>9} {_fmt_atr(summary.random_avg):>11} "
            f"{_fmt_share(summary.random_positive_share):>11}"
        )
    lines.append("")
    if not report.rows:
        lines.append("No signals found, so there are no per-signal rows. The random baseline above is shown for context.")
        return "\n".join(lines)
    lines.append("Per-signal results (ATR units)")
    lines.append(f"{'Time (New York / Dubai)':<46} {'Dir':<5} {'QQQ close':>9} {'ATR':>8} {'+5 min':>9} {'+15 min':>9} {'+30 min':>9} {'Status'}")
    for row in report.rows:
        signal = row.signal
        status = "READY" if signal.reason == READY else signal.reason
        lines.append(
            f"{dual_time(signal.timestamp):<46} {signal.direction:<5} {D(signal.close).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)!s:>9} "
            f"{(row.atr.quantize(Decimal('0.001'), rounding=ROUND_HALF_UP) if row.atr is not None else 'N/A')!s:>8} "
            f"{_fmt_atr(row.atr_units.get(5)):>9} {_fmt_atr(row.atr_units.get(15)):>9} {_fmt_atr(row.atr_units.get(30)):>9} {status}"
        )
    return "\n".join(lines)


def _prepare(settings: Settings):
    if not settings.has_broker_keys:
        print("This command needs Alpaca PAPER keys to fetch historical QQQ IEX bars. Missing: " + ", ".join(settings.missing_broker_keys))
        print("Add them to .env; see .env.example. Replay never places orders.")
        return None
    try:
        config = load_config(settings.config_path)
    except ConfigError as exc:
        print(f"Invalid configuration:\n{exc}")
        return None
    return config


def _fetch(settings: Settings, start_date: date, end_date: date) -> Optional[ReplayData]:
    limiter = RateLimiter(limit=120, period_seconds=60.0)
    broker = AlpacaBroker(settings.api_key or "", settings.secret_key or "", rate_limiter=limiter)
    market_data = AlpacaMarketData(settings.api_key or "", settings.secret_key or "", rate_limiter=limiter)
    try:
        days = broker.get_calendar(start_date - timedelta(days=14), end_date + timedelta(days=14))
        schedule = SessionSchedule(days)
        return load_replay_bars(market_data, start_date, end_date, schedule)
    except Exception as exc:
        print(f"Could not load historical QQQ bars from Alpaca: {exc}")
        return None


def run_replay_command(settings: Settings, start: str, end: str) -> int:
    try:
        start_date, end_date = parse_date_range(start, end)
    except ValueError as exc:
        print(f"Invalid dates: {exc}")
        return 1
    config = _prepare(settings)
    if config is None:
        return 1
    data = _fetch(settings, start_date, end_date)
    if data is None:
        return 1
    if not data.replay_bars:
        print(f"Alpaca returned no QQQ IEX regular-hours bars for {start_date} to {end_date}.")
        return 1
    signals = replay_strategy(data.all_bars, config, data.start_date, data.end_date)
    print(format_replay_text(data, signals))
    return 0


def run_report_command(settings: Settings, start: str, end: str) -> int:
    try:
        start_date, end_date = parse_date_range(start, end)
    except ValueError as exc:
        print(f"Invalid dates: {exc}")
        return 1
    config = _prepare(settings)
    if config is None:
        return 1
    data = _fetch(settings, start_date, end_date)
    if data is None:
        return 1
    if not data.replay_bars:
        print(f"Alpaca returned no QQQ IEX regular-hours bars for {start_date} to {end_date}.")
        return 1
    signals = replay_strategy(data.all_bars, config, data.start_date, data.end_date)
    report = build_signal_report(
        signals,
        data.replay_bars,
        start_date=data.start_date,
        end_date=data.end_date,
    )
    print(format_report_text(report))
    return 0
