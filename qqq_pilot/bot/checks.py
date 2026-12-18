"""Startup checks. Read-only apart from a few harmless Alpaca GET requests."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Optional

from .clock import dual_time, to_ny, utc_now
from .config import AppConfig
from .contracts import select_contract
from .models import D


@dataclass(frozen=True)
class CheckResult:
    name: str
    ok: bool
    detail: str
    fix: str = ""


def _fail(name: str, detail: str, fix: str) -> CheckResult:
    return CheckResult(name=name, ok=False, detail=detail, fix=fix)


def _ok(name: str, detail: str) -> CheckResult:
    return CheckResult(name=name, ok=True, detail=detail)


def run_startup_checks(
    broker,
    market_data,
    config: AppConfig,
    *,
    now: Optional[datetime] = None,
) -> list[CheckResult]:
    """Check account, options level, clock, calendar, IEX bars, contract lookup and one quote.

    Every check catches its own errors so one failure does not hide the others.
    """
    moment = now or utc_now()
    ny_today = to_ny(moment).date()
    results: list[CheckResult] = []

    # 1. Account active and not blocked.
    account = None
    try:
        account = broker.get_account()
        if account.active:
            results.append(
                _ok(
                    "Alpaca account",
                    f"status {account.status}, equity ${account.equity:,.2f}, options buying power "
                    f"${account.options_buying_power:,.2f}",
                )
            )
        else:
            results.append(
                _fail(
                    "Alpaca account",
                    f"not active (status {account.status}, trading_blocked={account.trading_blocked}, "
                    f"account_blocked={account.account_blocked})",
                    "Log in to Alpaca, check the paper account is active and not blocked, and confirm you used paper keys.",
                )
            )
    except Exception as exc:
        results.append(
            _fail(
                "Alpaca account",
                f"could not read the account: {exc}",
                "Check ALPACA_API_KEY and ALPACA_SECRET_KEY in .env. Make sure they are PAPER keys from the Alpaca paper dashboard.",
            )
        )

    # 2. Options level. Current Alpaca docs require Level 2 to buy calls/puts.
    if account is None:
        results.append(
            _fail(
                "Options trading level",
                "could not read because the account check failed",
                "Fix the account check first, then confirm the paper account has options Level 2 enabled.",
            )
        )
    else:
        level = int(account.options_trading_level or 0)
        if level >= 2:
            results.append(_ok("Options trading level", f"Level {level} (Level 2 or higher can buy calls and puts)"))
        else:
            results.append(
                _fail(
                    "Options trading level",
                    f"Level {level}; Alpaca currently requires Level 2 to buy calls and puts",
                    "In Alpaca, open the paper account -> Options and apply for Level 2, or ask Alpaca support to enable options Level 2.",
                )
            )

    # 3. Clock.
    try:
        clock = broker.get_clock()
        results.append(
            _ok(
                "Alpaca clock",
                f"Alpaca time {dual_time(clock.timestamp)}; market open flag: {clock.is_open}",
            )
        )
    except Exception as exc:
        results.append(
            _fail(
                "Alpaca clock",
                f"could not read the market clock: {exc}",
                "Check your internet connection and paper keys, then run check again.",
            )
        )

    # 4. Market calendar.
    try:
        days = broker.get_calendar(ny_today - timedelta(days=1), ny_today + timedelta(days=14))
        if days:
            upcoming = [d for d in days if d.date >= ny_today]
            first = upcoming[0] if upcoming else days[-1]
            results.append(
                _ok(
                    "Market calendar",
                    f"{len(days)} trading day(s) returned; next/current session {first.date} open {dual_time(first.open)}",
                )
            )
        else:
            results.append(
                _fail(
                    "Market calendar",
                    "Alpaca returned no trading days for the next two weeks",
                    "Check the Alpaca status page and your paper keys, then run check again.",
                )
            )
    except Exception as exc:
        results.append(
            _fail(
                "Market calendar",
                f"could not read Alpaca's calendar: {exc}",
                "Check your internet connection and paper keys, then run check again.",
            )
        )

    # 5. QQQ IEX 1-minute bars.
    last_close: Optional[Decimal] = None
    try:
        bars = market_data.get_bars(moment - timedelta(days=10), moment, "QQQ")
        if bars:
            latest = max(bars, key=lambda b: b.timestamp)
            last_close = D(latest.close)
            results.append(
                _ok(
                    "QQQ market data (IEX)",
                    f"{len(bars)} 1-minute bar(s) returned from feed IEX; latest {dual_time(latest.timestamp)} close ${last_close}",
                )
            )
        else:
            results.append(
                _fail(
                    "QQQ market data (IEX)",
                    "Alpaca returned no QQQ 1-minute bars for the last 10 days",
                    "Check your Alpaca data plan includes IEX stock data, and your internet connection. If this is a long holiday, retry later.",
                )
            )
    except Exception as exc:
        results.append(
            _fail(
                "QQQ market data (IEX)",
                f"could not fetch QQQ bars with feed IEX: {exc}",
                "Check your Alpaca data plan and keys. The free plan allows IEX bars with feed=DataFeed.IEX.",
            )
        )

    # 6. One option contract lookup, then one quote.
    chosen_symbol: Optional[str] = None
    try:
        contracts = broker.get_option_contracts(
            "QQQ", ny_today, ny_today + timedelta(days=config.contract.max_dte + 7)
        )
        if contracts:
            selection = select_contract(
                contracts, "CALL", last_close if last_close is not None else D("0"), ny_today, config
            )
            chosen = selection.contract
            if chosen is None:
                tradable = [c for c in contracts if getattr(c, "tradable", False)]
                chosen = (tradable or contracts)[0]
            chosen_symbol = chosen.symbol
            results.append(
                _ok(
                    "Option contract lookup",
                    f"{len(contracts)} QQQ contract(s) returned; sample {chosen.symbol} "
                    f"(expires {chosen.expiration_date}, strike {chosen.strike_price})",
                )
            )
        else:
            results.append(
                _fail(
                    "Option contract lookup",
                    "Alpaca returned no QQQ option contracts",
                    "Check that options are enabled on the paper account and that your keys are paper keys. Run check again during a weekday.",
                )
            )
    except Exception as exc:
        results.append(
            _fail(
                "Option contract lookup",
                f"could not list QQQ option contracts: {exc}",
                "Check your paper keys and Alpaca's status page, then run check again.",
            )
        )

    if chosen_symbol is None:
        results.append(
            _fail(
                "Option quote (indicative)",
                "skipped because no contract was found to quote",
                "Fix the option contract lookup first, then run check again.",
            )
        )
    else:
        try:
            quote = broker.get_latest_quote(chosen_symbol)
            if quote is None:
                results.append(
                    _fail(
                        "Option quote (indicative)",
                        f"Alpaca returned no quote for {chosen_symbol}",
                        "Indicative option quotes can be absent outside market hours. Run check again near the open, and confirm your data plan.",
                    )
                )
            else:
                validity = "valid" if quote.is_valid_mark else "not usable right now (off-hours or stale)"
                results.append(
                    _ok(
                        "Option quote (indicative)",
                        f"{chosen_symbol} bid ${quote.bid} ask ${quote.ask} mid ${quote.mid} "
                        f"from the {quote.feed} feed; mark is {validity}",
                    )
                )
        except Exception as exc:
            results.append(
                _fail(
                    "Option quote (indicative)",
                    f"could not fetch a quote for {chosen_symbol}: {exc}",
                    "Check your data plan and internet connection. The free plan uses the indicative option quote feed.",
                )
            )

    return results


def format_check_results(results: list[CheckResult]) -> str:
    lines = []
    for result in results:
        prefix = "PASS" if result.ok else "FAIL"
        lines.append(f"{prefix} {result.name}: {result.detail}")
        if not result.ok and result.fix:
            lines.append(f"     How to fix: {result.fix}")
    return "\n".join(lines)
