from __future__ import annotations

import inspect
import json
import queue
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from alpaca.data.enums import DataFeed, OptionsFeed
from alpaca.data.timeframe import TimeFrame
from alpaca.trading.enums import AssetStatus, OrderSide, PositionIntent, QueryOrderStatus, TimeInForce
from alpaca.trading.requests import (
    GetCalendarRequest,
    GetOptionContractsRequest,
    GetOrdersRequest,
    LimitOrderRequest,
    MarketOrderRequest,
    ReplaceOrderRequest,
    StopOrderRequest,
)

import bot.broker.alpaca_broker as alpaca_broker_module
import bot.data.feed as feed_module
from bot.broker.alpaca_broker import AlpacaBroker
from bot.broker.base import BrokerOrder, BrokerQuote
from bot.clock import NY
from bot.data.feed import (
    AlpacaMarketData,
    BarEvent,
    FeedStatusEvent,
    LiveFeed,
    OptionQuoteEvent,
    backoff_delay,
    bar_from_sdk,
    quote_from_sdk,
)
from bot.models import Bar
from bot.rate_limit import RateLimiter
from bot.settings import DEFAULT_TOKEN, load_settings, require_dashboard_token

from conftest import at_ny, make_bar


def ns(**kwargs):
    return SimpleNamespace(**kwargs)


def fake_order(**overrides):
    base = dict(
        id="sdk-order-1", client_order_id="qp-1", symbol="QQQ261218C00100000", side="buy",
        qty="4", filled_qty="0", filled_avg_price=None, order_type="limit", type="limit",
        status="accepted", position_intent="buy_to_open", limit_price="2.05", stop_price=None,
        submitted_at=datetime(2026, 12, 17, 15, 0, tzinfo=timezone.utc), filled_at=None, canceled_at=None,
        replaced_by=None, replaces=None,
    )
    base.update(overrides)
    return ns(**base)


class FakeTradingClient:
    instances: list["FakeTradingClient"] = []

    def __init__(self, api_key=None, secret_key=None, paper=True, **kwargs):
        self.init_args = {"api_key": api_key, "secret_key": secret_key, "paper": paper, **kwargs}
        self.calls: list[tuple] = []
        self.order_requests: list = []
        self.contract_requests: list[GetOptionContractsRequest] = []
        self.replace_calls: list = []
        self.canceled: list[str] = []
        self.calendar_requests: list = []
        self.order_filters: list = []
        self.contract_page = 0
        self.closed_symbol: str | None = None
        FakeTradingClient.instances.append(self)

    def get_account(self):
        self.calls.append(("get_account",))
        return ns(
            status="ACTIVE", trading_blocked=False, account_blocked=False, equity="100000.00",
            last_equity="100000.00", options_buying_power="50000.00", options_trading_level=3,
            pattern_day_trader=False, daytrade_count=0,
        )

    def get_clock(self):
        self.calls.append(("get_clock",))
        return ns(
            timestamp=datetime(2026, 12, 17, 15, 0, tzinfo=timezone.utc), is_open=True,
            next_open=datetime(2026, 12, 18, 14, 30, tzinfo=timezone.utc),
            next_close=datetime(2026, 12, 17, 21, 0, tzinfo=timezone.utc),
        )

    def get_calendar(self, filters=None):
        self.calendar_requests.append(filters)
        # Naive New York times must be treated as New York, not UTC.
        return [
            ns(date=date(2026, 12, 17), open=datetime(2026, 12, 17, 9, 30), close=datetime(2026, 12, 17, 16, 0)),
            ns(date=date(2026, 11, 27), open=datetime(2026, 11, 27, 9, 30), close=datetime(2026, 11, 27, 13, 0)),
        ]

    def get_option_contracts(self, request):
        self.calls.append(("get_option_contracts",))
        self.contract_requests.append(request)
        self.contract_page += 1
        if self.contract_page == 1:
            return ns(
                option_contracts=[
                    ns(
                        symbol="QQQ261218C00100000", underlying_symbol="QQQ", expiration_date=date(2026, 12, 18),
                        strike_price="100", type="call", tradable=True, status="active",
                    )
                ],
                next_page_token="page-2",
            )
        return ns(
            option_contracts=[
                ns(
                    symbol="QQQ261218P00100000", underlying_symbol="QQQ", expiration_date=date(2026, 12, 18),
                    strike_price="100", type="put", tradable=True, status="active",
                )
            ],
            next_page_token=None,
        )

    def submit_order(self, request):
        self.calls.append(("submit_order",))
        self.order_requests.append(request)
        kind = getattr(request.type, "value", str(request.type))
        return fake_order(
            id=f"sdk-order-{len(self.order_requests)}", client_order_id=request.client_order_id,
            symbol=request.symbol, side=getattr(request.side, "value", str(request.side)),
            qty=str(request.qty), order_type=kind, type=kind, status="accepted",
            position_intent=getattr(request.position_intent, "value", str(request.position_intent)),
            limit_price=str(getattr(request, "limit_price", "") or "") or None,
            stop_price=str(getattr(request, "stop_price", "") or "") or None,
        )

    def replace_order_by_id(self, order_id, request):
        self.replace_calls.append((order_id, request))
        return fake_order(id="sdk-order-replaced", status="new", order_type="stop", type="stop",
                          stop_price=str(getattr(request, "stop_price", "2.10") or "2.10"))

    def cancel_order_by_id(self, order_id):
        self.canceled.append(str(order_id))

    def get_order_by_id(self, order_id):
        return fake_order(id=str(order_id), status="canceled")

    def get_all_positions(self):
        self.calls.append(("get_all_positions",))
        return [ns(symbol="QQQ261218C00100000", qty="4", avg_entry_price="2.04", asset_class="us_option")]

    def get_orders(self, request=None):
        self.order_filters.append(request)
        return [fake_order(id="open-order-1", status="new", order_type="stop", type="stop", stop_price="1.53", limit_price=None)]

    def close_position(self, symbol):
        self.closed_symbol = symbol
        return fake_order(id="close-order-1", symbol=symbol, side="sell", qty="4", filled_qty="4",
                          filled_avg_price="1.95", order_type="market", type="market", status="filled",
                          position_intent="sell_to_close", limit_price=None)


class FakeOptionData:
    instances: list["FakeOptionData"] = []

    def __init__(self, api_key=None, secret_key=None, **kwargs):
        self.init_args = {"api_key": api_key, "secret_key": secret_key, **kwargs}
        self.requests: list = []
        FakeOptionData.instances.append(self)

    def get_option_latest_quote(self, request):
        self.requests.append(request)
        return {
            request.symbol_or_symbols[0]: ns(
                symbol=request.symbol_or_symbols[0],
                timestamp=datetime(2026, 12, 17, 15, 0, tzinfo=timezone.utc),
                bid_price=2.0, ask_price=2.04,
            )
        }


@pytest.fixture
def patched_broker(monkeypatch):
    FakeTradingClient.instances.clear()
    FakeOptionData.instances.clear()
    monkeypatch.setattr(alpaca_broker_module, "TradingClient", FakeTradingClient)
    monkeypatch.setattr(alpaca_broker_module, "OptionHistoricalDataClient", FakeOptionData)
    limiter = RateLimiter(limit=1000)
    broker = AlpacaBroker("paper-key", "paper-secret", rate_limiter=limiter)
    return broker, FakeTradingClient.instances[0], FakeOptionData.instances[0]


def test_alpaca_broker_is_always_paper_and_has_no_paper_switch(patched_broker):
    broker, client, _ = patched_broker
    assert client.init_args["paper"] is True
    assert client.init_args["api_key"] == "paper-key"
    assert client.init_args["secret_key"] == "paper-secret"
    params = inspect.signature(AlpacaBroker.__init__).parameters
    assert "paper" not in params
    assert set(params) == {"self", "api_key", "secret_key", "rate_limiter"}
    with pytest.raises(ValueError):
        AlpacaBroker("", "secret")
    with pytest.raises(ValueError):
        AlpacaBroker("key", "")


def test_alpaca_account_clock_and_calendar_conversion(patched_broker):
    broker, client, _ = patched_broker
    account = broker.get_account()
    assert account.status == "ACTIVE" and account.active is True
    assert account.equity == Decimal("100000.00")
    assert account.last_equity == Decimal("100000.00")
    assert account.options_buying_power == Decimal("50000.00")
    assert account.options_trading_level == 3
    clock = broker.get_clock()
    assert clock.is_open is True and clock.timestamp.tzinfo is not None
    days = broker.get_calendar(date(2026, 11, 27), date(2026, 11, 27))
    assert isinstance(client.calendar_requests[0], GetCalendarRequest)
    early = [d for d in days if d.date == date(2026, 11, 27)][0]
    # 09:30 New York in November is 14:30 UTC; 13:00 New York is 18:00 UTC.
    assert early.open == datetime(2026, 11, 27, 14, 30, tzinfo=timezone.utc)
    assert early.close == datetime(2026, 11, 27, 18, 0, tzinfo=timezone.utc)


def test_alpaca_contract_lookup_pages_and_converts(patched_broker):
    broker, client, _ = patched_broker
    contracts = broker.get_option_contracts("QQQ", date(2026, 12, 18), date(2026, 12, 24))
    assert [c.symbol for c in contracts] == ["QQQ261218C00100000", "QQQ261218P00100000"]
    assert [c.contract_type for c in contracts] == ["call", "put"]
    assert contracts[0].strike_price == Decimal("100")
    assert contracts[0].expiration_date == date(2026, 12, 18)
    assert contracts[0].tradable is True
    assert len(client.contract_requests) == 2
    first, second = client.contract_requests
    assert isinstance(first, GetOptionContractsRequest)
    assert first.underlying_symbols == ["QQQ"]
    assert first.status == AssetStatus.ACTIVE
    assert first.expiration_date_gte == date(2026, 12, 18)
    assert first.expiration_date_lte == date(2026, 12, 24)
    assert first.page_token is None
    assert second.page_token == "page-2"


def test_alpaca_option_quote_uses_indicative_feed(patched_broker):
    broker, _, option_data = patched_broker
    quote = broker.get_latest_quote("QQQ261218C00100000")
    assert quote is not None
    assert quote.bid == Decimal("2.0") and quote.ask == Decimal("2.04")
    assert quote.mid == Decimal("2.02")
    assert quote.feed == "indicative"
    request = option_data.requests[0]
    assert request.feed == OptionsFeed.INDICATIVE
    assert request.symbol_or_symbols == ["QQQ261218C00100000"]


def test_alpaca_option_order_requests_use_day_single_leg_side_and_intent(patched_broker):
    broker, client, _ = patched_broker
    entry = broker.submit_limit_order(
        "QQQ261218C00100000", 4, Decimal("2.05"), "buy", "buy_to_open", "qp-entry-1"
    )
    assert isinstance(client.order_requests[0], LimitOrderRequest)
    req = client.order_requests[0]
    assert req.symbol == "QQQ261218C00100000" and req.qty == 4
    assert req.side == OrderSide.BUY
    assert req.position_intent == PositionIntent.BUY_TO_OPEN
    assert req.time_in_force == TimeInForce.DAY
    assert req.limit_price == 2.05
    assert req.client_order_id == "qp-entry-1"
    assert getattr(req.type, "value", req.type) == "limit"
    assert entry.status == "accepted" and entry.side == "buy" and entry.qty == 4
    assert entry.position_intent == "buy_to_open"

    broker.submit_stop_order("QQQ261218C00100000", 4, Decimal("1.53"), "sell", "sell_to_close", "qp-stop-1")
    stop_req = client.order_requests[1]
    assert isinstance(stop_req, StopOrderRequest)
    assert stop_req.side == OrderSide.SELL
    assert stop_req.position_intent == PositionIntent.SELL_TO_CLOSE
    assert stop_req.time_in_force == TimeInForce.DAY
    assert stop_req.stop_price == 1.53

    broker.submit_market_order("QQQ261218C00100000", 4, "sell", "sell_to_close", "qp-exit-1")
    market_req = client.order_requests[2]
    assert isinstance(market_req, MarketOrderRequest)
    assert market_req.side == OrderSide.SELL
    assert market_req.position_intent == PositionIntent.SELL_TO_CLOSE
    assert market_req.time_in_force == TimeInForce.DAY
    assert getattr(market_req.type, "value", market_req.type) == "market"


def test_alpaca_replace_cancel_positions_and_open_orders(patched_broker):
    broker, client, _ = patched_broker
    replaced = broker.replace_order("sdk-order-1", stop_price=Decimal("2.10"), client_order_id="qp-stop-2")
    order_id, request = client.replace_calls[0]
    assert order_id == "sdk-order-1"
    assert isinstance(request, ReplaceOrderRequest)
    assert request.stop_price == 2.10
    assert request.client_order_id == "qp-stop-2"
    assert replaced.id == "sdk-order-replaced" and replaced.status == "new"
    broker.cancel_order("sdk-order-1")
    assert client.canceled == ["sdk-order-1"]
    positions = broker.get_positions()
    assert len(positions) == 1 and positions[0].symbol == "QQQ261218C00100000"
    assert positions[0].qty == Decimal("4") and positions[0].avg_entry_price == Decimal("2.04")
    orders = broker.get_open_orders()
    assert orders[0].order_type == "stop" and orders[0].stop_price == Decimal("1.53")
    assert isinstance(client.order_filters[0], GetOrdersRequest)
    assert client.order_filters[0].status == QueryOrderStatus.OPEN
    closed = broker.close_position("QQQ261218C00100000")
    assert client.closed_symbol == "QQQ261218C00100000"
    assert closed.status == "filled" and closed.filled_avg_price == Decimal("1.95")
    assert broker.get_order("sdk-order-1").status == "canceled"


# ---------------------------------------------------------------------------
# Rate limiter and data feed
# ---------------------------------------------------------------------------


def test_rate_limiter_waits_when_window_is_full():
    now = [0.0]
    sleeps: list[float] = []

    def sleep_fn(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    limiter = RateLimiter(limit=3, period_seconds=10, monotonic=lambda: now[0], sleep_fn=sleep_fn)
    for _ in range(3):
        limiter.acquire()
    assert sleeps == []
    limiter.acquire()
    assert len(sleeps) == 1 and sleeps[0] >= 10
    # After the wait, three fresh calls fit again.
    limiter.acquire()
    limiter.acquire()
    assert len(sleeps) == 1


def test_backoff_delays_are_exponential_and_capped():
    assert [backoff_delay(i) for i in range(8)] == [1.0, 2.0, 4.0, 8.0, 16.0, 32.0, 60.0, 60.0]


def test_bar_and_quote_conversion_from_sdk_objects():
    ts = datetime(2026, 12, 17, 15, 0, tzinfo=timezone.utc)
    sdk_bar = ns(symbol="QQQ", timestamp=ts, open=100.1, high=100.5, low=99.9, close=100.4, volume=1234.0, vwap=99.0)
    bar = bar_from_sdk(sdk_bar)
    assert isinstance(bar, Bar)
    assert bar.source == "IEX"
    assert bar.close == Decimal("100.4") and bar.volume == Decimal("1234.0")
    assert bar.timestamp == ts
    sdk_quote = ns(symbol="QQQ261218C00100000", timestamp=ts, bid_price=2.0, ask_price=2.04)
    quote = quote_from_sdk(sdk_quote)
    assert quote.feed == "indicative" and quote.bid == Decimal("2.0") and quote.mid == Decimal("2.02")


class FakeStockData:
    def __init__(self, bars):
        self.bars = bars
        self.requests = []

    def get_stock_bars(self, request):
        self.requests.append(request)
        return ns(data={"QQQ": self.bars})


class FakeOptionDataREST:
    def __init__(self, quote=None):
        self.quote = quote
        self.requests = []

    def get_option_latest_quote(self, request):
        self.requests.append(request)
        return {"QQQ261218C00100000": self.quote} if self.quote else {}


def test_market_data_rest_requests_use_iex_and_indicative(monkeypatch):
    ts = datetime(2026, 12, 17, 15, 0, tzinfo=timezone.utc)
    sdk_bar = ns(symbol="QQQ", timestamp=ts, open=100.1, high=100.5, low=99.9, close=100.4, volume=1234.0, vwap=99.0)
    stock = FakeStockData([sdk_bar])
    option = FakeOptionDataREST(ns(symbol="QQQ261218C00100000", timestamp=ts, bid_price=1.0, ask_price=1.04))
    monkeypatch.setattr(feed_module, "StockHistoricalDataClient", lambda api_key=None, secret_key=None: stock)
    monkeypatch.setattr(feed_module, "OptionHistoricalDataClient", lambda api_key=None, secret_key=None: option)
    data = AlpacaMarketData("k", "s", rate_limiter=RateLimiter(limit=1000))
    bars = data.get_bars(ts - timedelta(minutes=5), ts + timedelta(minutes=1))
    request = stock.requests[0]
    assert request.feed == DataFeed.IEX
    assert request.timeframe.amount == TimeFrame.Minute.amount == 1
    assert request.timeframe.unit == TimeFrame.Minute.unit
    assert request.symbol_or_symbols == ["QQQ"]
    assert len(bars) == 1 and bars[0].close == Decimal("100.4")
    quote = data.get_latest_option_quote("QQQ261218C00100000")
    assert option.requests[0].feed == OptionsFeed.INDICATIVE
    assert quote is not None and quote.ask == Decimal("1.04")


class FakeGapMarketData:
    def __init__(self, gaps):
        self.gaps = list(gaps)
        self.calls = []

    def get_bars(self, start, end, symbol="QQQ"):
        self.calls.append((start, end, symbol))
        return list(self.gaps)


def make_live_feed(tmp_path, day, gap_bars=None):
    q: queue.Queue = queue.Queue()
    market_data = FakeGapMarketData(gap_bars or [])
    feed = LiveFeed("dummy-key", "dummy-secret", market_data, q)
    return feed, q, market_data


def test_live_feed_fills_missing_bars_from_rest_in_order_and_ignores_duplicates(tmp_path, day):
    missing = [make_bar(at_ny(day, 9, 31), "100"), make_bar(at_ny(day, 9, 32), "101")]
    feed, q, market = make_live_feed(tmp_path, day, missing)
    feed.last_bar_ts = at_ny(day, 9, 30)
    current = make_bar(at_ny(day, 9, 33), "102")
    feed._accept_bar(current)
    assert market.calls and market.calls[0][2] == "QQQ"
    events = []
    while not q.empty():
        events.append(q.get_nowait())
    bars = [e.bar.timestamp for e in events if isinstance(e, BarEvent)]
    assert bars == [at_ny(day, 9, 31), at_ny(day, 9, 32), at_ny(day, 9, 33)]
    assert any(isinstance(e, FeedStatusEvent) and e.code == "BAR_GAP_FILLED" for e in events)
    assert feed.last_bar_ts == current.timestamp
    # Duplicate or out-of-order bar is ignored.
    feed._accept_bar(current)
    feed._accept_bar(make_bar(at_ny(day, 9, 32), "101"))
    assert q.empty()


def test_live_feed_does_not_fill_across_sessions_or_large_gaps(tmp_path, day):
    feed, q, market = make_live_feed(tmp_path, day, [make_bar(at_ny(day, 9, 31), "100")])
    previous_day = day - timedelta(days=1)
    feed.last_bar_ts = at_ny(previous_day, 15, 59)
    feed._accept_bar(make_bar(at_ny(day, 9, 30), "100"))
    assert market.calls == []
    events = []
    while not q.empty():
        events.append(q.get_nowait())
    assert len([e for e in events if isinstance(e, BarEvent)]) == 1

    feed2, q2, market2 = make_live_feed(tmp_path, day, [])
    feed2.last_bar_ts = at_ny(day, 9, 30)
    feed2._accept_bar(make_bar(at_ny(day, 10, 15), "100"))  # 44 missing bars
    assert market2.calls == []
    events2 = []
    while not q2.empty():
        events2.append(q2.get_nowait())
    assert any(isinstance(e, FeedStatusEvent) and e.code == "BAR_GAP_LARGE" for e in events2)


def test_live_feed_does_not_warn_for_closed_market_gaps(tmp_path, day):
    # A gap from the previous close to the next open is the normal overnight gap.
    feed, q, market = make_live_feed(tmp_path, day, [])
    previous_day = day - timedelta(days=1)
    feed.last_bar_ts = at_ny(previous_day, 15, 59)
    feed._accept_bar(make_bar(at_ny(day, 9, 30), "100"))
    assert market.calls == []
    events = []
    while not q.empty():
        events.append(q.get_nowait())
    assert not any(isinstance(e, FeedStatusEvent) and e.code == "BAR_GAP_LARGE" for e in events)
    assert any(isinstance(e, BarEvent) for e in events)


def test_live_feed_option_quotes_only_for_subscribed_symbols(tmp_path, day):
    feed, q, _ = make_live_feed(tmp_path, day)
    ts = at_ny(day, 10, 0)
    quote = BrokerQuote("QQQ261218C00100000", ts, Decimal("2.00"), Decimal("2.04"))
    feed._accept_option_quote(quote)
    assert q.empty()
    feed.subscribe_option("QQQ261218C00100000")
    assert "QQQ261218C00100000" in feed.option_stream._handlers["quotes"]
    feed._accept_option_quote(quote)
    event = q.get_nowait()
    assert isinstance(event, OptionQuoteEvent) and event.quote == quote
    feed.unsubscribe_option("QQQ261218C00100000")
    assert "QQQ261218C00100000" not in feed._option_symbols


# ---------------------------------------------------------------------------
# Settings and paper-only guard
# ---------------------------------------------------------------------------


def test_settings_report_missing_keys_and_bad_token():
    settings = load_settings({}, load_env_file=False)
    assert settings.missing_broker_keys == ["ALPACA_API_KEY", "ALPACA_SECRET_KEY"]
    assert settings.has_broker_keys is False
    assert settings.host == "127.0.0.1"
    assert settings.dashboard_token_ready() is False
    with pytest.raises(ValueError, match="DASHBOARD_TOKEN"):
        require_dashboard_token(settings)
    settings2 = load_settings(
        {
            "ALPACA_API_KEY": "k", "ALPACA_SECRET_KEY": "s",
            "DASHBOARD_TOKEN": "x" * 32,
            "ALLOWED_ORIGINS": "https://example.com, http://localhost:8000",
            "QQQ_PORT": "8010",
        },
        load_env_file=False,
    )
    assert settings2.has_broker_keys is True
    assert require_dashboard_token(settings2) == "x" * 32
    assert settings2.allowed_origins == ["https://example.com", "http://localhost:8000"]
    assert settings2.port == 8010


def test_no_live_endpoint_or_live_switch_exists_anywhere_in_runtime_code():
    root = Path(__file__).resolve().parents[1]
    forbidden_flag = "paper" + "=" + "False"
    forbidden_host = "api." + "alpaca.markets"
    forbidden_env = "ALPACA_" + "LIVE"
    paths = list((root / "bot").rglob("*.py")) + [root / "config.yaml", root / ".env.example"]
    for path in paths:
        text = path.read_text(encoding="utf-8")
        assert forbidden_flag not in text, f"live switch found in {path}"
        assert forbidden_host not in text, f"live endpoint found in {path}"
        assert forbidden_env not in text, f"live env switch found in {path}"
    source = (root / "bot" / "broker" / "alpaca_broker.py").read_text(encoding="utf-8")
    assert "TradingClient(api_key=api_key, secret_key=secret_key, paper=True)" in source
    # No code reads an environment variable or config field named paper.
    for path in (root / "bot").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "getenv(\"PAPER" not in text
        assert "paper_mode" not in text
