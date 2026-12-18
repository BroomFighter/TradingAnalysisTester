"""Command line entry point for QQQ Pilot.

Commands:
  python -m bot check     check config, keys, account, data access and quotes
  python -m bot run       start the paper-trading bot
  python -m bot status    show the last saved bot status
  python -m bot flatten   pause entries and close all positions now
  python -m bot replay    replay historical bars (same strategy and exit code)
  python -m bot report    ATR signal report (see bot/replay.py)
"""

from __future__ import annotations

import argparse
import queue
import sys
import traceback
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from .checks import format_check_results, run_startup_checks
from .clock import SessionSchedule, dual_time, ensure_utc, to_ny, utc_now
from .config import load_config
from .errors import BrokerError, ConfigError, LockError
from .journal import Journal
from .rate_limit import RateLimiter
from .safety import InstanceLock, perform_flatten
from .settings import Settings, load_settings
from .status import format_bot_status, load_bot_status

CHECK_ONLY = "check"
RUN = "run"
STATUS = "status"
FLATTEN = "flatten"
REPLAY = "replay"
REPORT = "report"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m bot",
        description="QQQ Pilot: a paper-only QQQ options bot. It never trades real money.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser(CHECK_ONLY, help="Check settings, paper keys, account, data access, one contract lookup and one quote.")
    sub.add_parser(RUN, help="Start the paper-trading bot. Stop with Ctrl+C or the STOP file.")
    sub.add_parser(STATUS, help="Print the last saved bot status from SQLite.")
    sub.add_parser(FLATTEN, help="Create the STOP file, pause entries and close all positions now.")

    replay = sub.add_parser(REPLAY, help="Replay QQQ 1-minute IEX bars through the same strategy code and list signals.")
    replay.add_argument("--start", required=True, help="Start date in New York time, for example 2026-12-01")
    replay.add_argument("--end", required=True, help="End date in New York time, for example 2026-12-05")

    report = sub.add_parser(REPORT, help="Measure how far QQQ moved after each signal, in ATR units, against random times.")
    report.add_argument("--start", required=True, help="Start date in New York time, for example 2026-12-01")
    report.add_argument("--end", required=True, help="End date in New York time, for example 2026-12-05")
    return parser


def _keys_help() -> str:
    return (
        "How to fix: create PAPER API keys at https://app.alpaca.markets (Paper Trading -> API Keys), "
        "copy .env.example to .env, and put them in ALPACA_API_KEY and ALPACA_SECRET_KEY."
    )


def cmd_check(settings: Settings) -> int:
    print("QQQ Pilot startup check (PAPER ONLY - no live trading)")
    try:
        config = load_config(settings.config_path)
    except ConfigError as exc:
        print(f"FAIL config: {exc}")
        print("     How to fix: correct config.yaml so every value is valid, then run check again.")
        return 1
    print(f"PASS config: {settings.config_path} is valid")

    if not settings.has_broker_keys:
        for name in settings.missing_broker_keys:
            print(f"FAIL {name}: missing from .env or environment")
        print("     " + _keys_help())
        print(
            "SKIPPED: Alpaca account, options level, clock, calendar, QQQ IEX bars, option contract lookup "
            "and indicative option quote (all need paper keys)."
        )
        if not settings.dashboard_token_ready():
            print("NOTE dashboard token: DASHBOARD_TOKEN is not set for the website. It is not needed for check or run.")
        return 1

    try:
        from .broker.alpaca_broker import AlpacaBroker
        from .data.feed import AlpacaMarketData

        limiter = RateLimiter(limit=120, period_seconds=60.0)
        broker = AlpacaBroker(settings.api_key or "", settings.secret_key or "", rate_limiter=limiter)
        market_data = AlpacaMarketData(settings.api_key or "", settings.secret_key or "", rate_limiter=limiter)
    except Exception as exc:
        print(f"FAIL Alpaca clients: could not create them: {exc}")
        print("     " + _keys_help())
        return 1

    results = run_startup_checks(broker, market_data, config)
    print(format_check_results(results))
    if all(r.ok for r in results):
        print("ALL CHECKS PASSED. The paper bot is ready to start with: python -m bot run")
        return 0
    print("ONE OR MORE CHECKS FAILED. Fix the items above; the bot will not start until they pass.")
    return 1


def _dispatch_event(engine, event) -> None:
    from .data.feed import BarEvent, FeedStatusEvent, OptionQuoteEvent

    if isinstance(event, BarEvent):
        engine.on_bar(event.bar)
    elif isinstance(event, OptionQuoteEvent):
        engine.on_quote(event.quote)
    elif isinstance(event, FeedStatusEvent):
        engine.on_feed_status(event.level, event.code, event.message, event.ts)
        if event.level.upper() != "INFO":
            print(f"[feed {event.level}] {event.message}")


def cmd_run(settings: Settings, *, stop_after_seconds: Optional[float] = None) -> int:
    """Run the paper bot. stop_after_seconds is for local smoke tests only."""
    if not settings.has_broker_keys:
        print("Cannot start the paper bot: missing " + ", ".join(settings.missing_broker_keys))
        print("     " + _keys_help())
        return 1
    try:
        config = load_config(settings.config_path)
    except ConfigError as exc:
        print(f"Cannot start the paper bot. Invalid configuration:\n{exc}")
        return 1

    runtime = Path(settings.runtime_dir)
    runtime.mkdir(parents=True, exist_ok=True)
    lock = InstanceLock(runtime / "bot.lock")
    try:
        lock.acquire()
    except LockError as exc:
        print(f"Cannot start the paper bot: {exc}")
        return 1

    journal = None
    feed = None
    try:
        from .broker.alpaca_broker import AlpacaBroker
        from .data.feed import AlpacaMarketData, BarEvent, FeedStatusEvent, LiveFeed, OptionQuoteEvent

        limiter = RateLimiter(limit=120, period_seconds=60.0)
        broker = AlpacaBroker(settings.api_key or "", settings.secret_key or "", rate_limiter=limiter)
        market_data = AlpacaMarketData(settings.api_key or "", settings.secret_key or "", rate_limiter=limiter)
        journal = Journal(runtime / "qqq_pilot.db", runtime)

        print("QQQ Pilot is running startup checks (PAPER ONLY)...")
        results = run_startup_checks(broker, market_data, config)
        print(format_check_results(results))
        if not all(r.ok for r in results):
            print("Startup checks failed. The bot will not trade until they pass. Nothing was ordered.")
            return 1

        now = utc_now()
        ny_date = to_ny(now).date()
        try:
            days = broker.get_calendar(ny_date - timedelta(days=14), ny_date + timedelta(days=21))
        except BrokerError as exc:
            print(f"Could not load the Alpaca trading calendar: {exc}")
            return 1
        schedule = SessionSchedule(days)
        warm_days = schedule.previous_trading_days(ny_date, 3)
        warm_start = warm_days[0].open if warm_days else now - timedelta(days=5)
        try:
            raw_bars = market_data.get_bars(warm_start, now, "QQQ")
        except BrokerError as exc:
            print(f"Could not load warmup QQQ bars: {exc}")
            return 1
        # Only closed regular-hours 1-minute bars: a bar stamped 10:00 closes at 10:01.
        closed_bars = [
            b for b in raw_bars
            if schedule.is_regular_bar_time(b.timestamp) and b.timestamp + timedelta(minutes=1) <= now
        ]
        if not closed_bars:
            print(
                "Alpaca returned no closed QQQ 1-minute bars for the last 3 trading days. "
                "The bot will not start with cold indicators or invented data."
            )
            return 1

        event_queue: queue.Queue = queue.Queue()
        feed = LiveFeed(settings.api_key or "", settings.secret_key or "", market_data, event_queue)

        from .engine import Engine

        engine = Engine(
            config,
            broker,
            journal,
            schedule,
            subscribe_option=feed.subscribe_option,
            unsubscribe_option=feed.unsubscribe_option,
            stop_file=runtime / "STOP",
            control_dir=runtime / "control",
        )
        engine.initialize(ny_date)
        engine.warmup(closed_bars)
        feed.last_bar_ts = engine.last_bar_ts
        engine.reconcile_startup()
        feed.start()

        print("QQQ Pilot is LIVE in PAPER mode (no real money).")
        print(f"Runtime folder: {runtime.resolve()}")
        print(f"Emergency STOP file: {(runtime / 'STOP').resolve()}  (create it to pause and close)")
        print("Data: QQQ bars IEX (part of market volume); option quotes indicative (approximate, delayed).")
        print("Press Ctrl+C to stop cleanly.")
        if engine.position is not None:
            print(f"Resumed open trade #{engine.position.trade_id} {engine.position.contract.symbol}.")

        started = utc_now()
        while True:
            if stop_after_seconds is not None and (utc_now() - started).total_seconds() >= stop_after_seconds:
                print("Stopping after requested smoke-test duration.")
                break
            try:
                event = event_queue.get(timeout=0.25)
            except queue.Empty:
                event = None
            try:
                if event is not None:
                    _dispatch_event(engine, event)
                    for _ in range(100):
                        try:
                            queued = event_queue.get_nowait()
                        except queue.Empty:
                            break
                        _dispatch_event(engine, queued)
                engine.tick(utc_now())
            except BrokerError as exc:
                print(f"[warning] Broker call failed; the bot keeps running: {exc}")
            except Exception as exc:
                # Unexpected errors are printed with a traceback and stop the bot rather than guessing.
                print(f"[error] Unexpected error: {exc}")
                traceback.print_exc()
                return 1
        return 0
    finally:
        if feed is not None:
            feed.stop()
        if journal is not None:
            try:
                journal.store.close()
            except Exception:
                pass
        lock.release()


def cmd_status(settings: Settings) -> int:
    db_path = Path(settings.runtime_dir) / "qqq_pilot.db"
    try:
        info = load_bot_status(db_path)
    except FileNotFoundError:
        print(f"No bot database found at {db_path}. Start the bot first with: python -m bot run")
        return 1
    print(format_bot_status(info))
    return 0


def cmd_flatten(settings: Settings) -> int:
    broker = None
    journal = None
    if settings.has_broker_keys:
        try:
            from .broker.alpaca_broker import AlpacaBroker

            limiter = RateLimiter(limit=120, period_seconds=60.0)
            broker = AlpacaBroker(settings.api_key or "", settings.secret_key or "", rate_limiter=limiter)
            runtime = Path(settings.runtime_dir)
            runtime.mkdir(parents=True, exist_ok=True)
            journal = Journal(runtime / "qqq_pilot.db", runtime)
        except Exception as exc:
            print(f"Could not create Alpaca client: {exc}. A STOP file will still be created.")
            broker = None
            journal = None
    try:
        result = perform_flatten(settings, broker=broker, journal=journal)
    finally:
        if journal is not None:
            try:
                journal.store.close()
            except Exception:
                pass
    print(result.message)
    print(f"STOP file: {result.stop_path}")
    if result.bot_running:
        print("Entries stay paused. Use the dashboard Resume command after deleting the STOP file, or restart the bot after deleting it.")
    else:
        print("Entries stay paused for the next start while runtime/STOP exists. Delete runtime/STOP only when you want entries again.")
    return 0 if result.ok else 1


def cmd_replay(settings: Settings, args) -> int:
    from .replay import run_replay_command

    return run_replay_command(settings, args.start, args.end)


def cmd_report(settings: Settings, args) -> int:
    from .replay import run_report_command

    return run_report_command(settings, args.start, args.end)


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    settings = load_settings()
    if args.command == CHECK_ONLY:
        return cmd_check(settings)
    if args.command == RUN:
        return cmd_run(settings)
    if args.command == STATUS:
        return cmd_status(settings)
    if args.command == FLATTEN:
        return cmd_flatten(settings)
    if args.command == REPLAY:
        return cmd_replay(settings, args)
    if args.command == REPORT:
        return cmd_report(settings, args)
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
