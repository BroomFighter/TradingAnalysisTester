"""TradingView links and paper-trading guidance.

TradingView has no public API for paper trading, so PropDesk never sends an order
or reads a TradingView account. The trader places the trade on TradingView by hand
and logs the real fill here. That keeps the journal honest and keeps this app
signal-only.
"""
from __future__ import annotations

from typing import Any
from urllib.parse import quote

from backend.config import SymbolSpec

# Default charts. Edit `tradingview:` on any symbol in symbols.yaml to override.
TV_SYMBOLS = {
    "EURUSD": "FX:EURUSD", "GBPUSD": "FX:GBPUSD", "USDJPY": "FX:USDJPY",
    "AUDUSD": "FX:AUDUSD", "USDCAD": "FX:USDCAD", "USDCHF": "FX:USDCHF",
    "NZDUSD": "FX:NZDUSD", "EURJPY": "FX:EURJPY", "GBPJPY": "FX:GBPJPY",
    "XAUUSD": "OANDA:XAUUSD", "XAGUSD": "OANDA:XAGUSD", "USOIL": "TVC:USOIL",
    "US30": "TVC:DJI", "NAS100": "TVC:NDX", "SPX500": "TVC:SPX", "GER40": "TVC:DAX",
    "BTC": "BINANCE:BTCUSDT", "ETH": "BINANCE:ETHUSDT", "SOL": "BINANCE:SOLUSDT",
    "BNB": "BINANCE:BNBUSDT", "XRP": "BINANCE:XRPUSDT",
    "AAPL": "NASDAQ:AAPL", "MSFT": "NASDAQ:MSFT", "NVDA": "NASDAQ:NVDA",
    "AMZN": "NASDAQ:AMZN", "GOOGL": "NASDAQ:GOOGL", "META": "NASDAQ:META",
    "TSLA": "NASDAQ:TSLA", "AMD": "NASDAQ:AMD", "SPY": "AMEX:SPY", "QQQ": "NASDAQ:QQQ",
}

INTERVAL = {"M5": "5", "M15": "15", "H1": "60", "H4": "240", "D1": "D"}


def tv_symbol(spec: SymbolSpec) -> str:
    return spec.tradingview or TV_SYMBOLS.get(spec.name, spec.name)


def chart_link(spec: SymbolSpec, timeframe: str = "H1") -> dict[str, Any]:
    symbol = tv_symbol(spec)
    interval = INTERVAL.get(timeframe, "60")
    url = (
        "https://www.tradingview.com/chart/"
        f"?symbol={quote(symbol)}&interval={interval}&theme=dark"
    )
    return {
        "symbol": symbol,
        "url": url,
        "timeframe": timeframe,
        "note": "Opens the chart on TradingView. PropDesk does not connect to your account.",
    }


WORKFLOW = [
    {"step": 1, "title": "Wait for an ACTIONABLE card",
     "detail": "Do not trade WATCH ONLY, BLOCKED or expired cards."},
    {"step": 2, "title": "Open the chart in TradingView",
     "detail": "Check the plan on your own chart. Use the same timeframe."},
    {"step": 3, "title": "Place the order in TradingView Paper Trading",
     "detail": "Use the entry, stop and size shown on the card. TradingView fills it."},
    {"step": 4, "title": "Log the real fill in PropDesk",
     "detail": "Press 'Log TradingView fill' and type the price you got. The risk engine re-checks it."},
    {"step": 5, "title": "Close it in both places",
     "detail": "Close on TradingView, then press Close in PropDesk with your exit price."},
]
