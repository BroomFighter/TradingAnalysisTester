# Assumptions and Alpaca verification notes

Last updated: 17 December 2026.

This file records:

1. What was verified from official Alpaca documentation and the installed `alpaca-py==0.45.0` package source (not by calling Alpaca).
2. Where the implementation differs from the build specification, and why.
3. What was verified with real paper keys after the build (startup check and historical replay/report only).
4. What is still unverified and must be watched on the first real paper trading session.

**No live Alpaca API call was made while building or testing this project's test suite.** Every broker test uses `FakeBroker` or local mocks. After delivery, the user supplied paper keys, and the read-only startup check plus historical `replay`/`report` were run against Alpaca paper (see section 3). **No orders were submitted and no live market streams were tested.**

---

## 1. Verified from docs and installed SDK (no network calls)

Verified by reading the official Alpaca docs and inspecting the installed package (`alpaca-py 0.45.0`, Python 3.11 venv) on 17 December 2026:

### Account and client

- `TradingClient(api_key=..., secret_key=..., paper=True)` exists. The bot constructs it in exactly one place (`bot/broker/alpaca_broker.py`) with `paper=True` hard-coded. There is no `paper` parameter, config field or environment switch on the bot side.
- Paper accounts are simulated, start at $100,000 and have options enabled by default; paper orders fill only when marketable against the best current price.
- `TradeAccount` fields used: `status`, `trading_blocked`, `account_blocked`, `equity`, `last_equity`, `options_buying_power`, `options_trading_level`, `pattern_day_trader`, `daytrade_count`.
- `TradingClient.get_clock()` returns `timestamp`, `is_open`, `next_open`, `next_close`.
- `TradingClient.get_calendar(GetCalendarRequest(start=..., end=...))` exists and accepts date filters.
- `get_order_by_client_id`, `get_order_by_id`, `get_all_positions`, `get_orders(GetOrdersRequest(status=QueryOrderStatus.OPEN, limit=..., direction=Sort.ASC))`, `close_position(symbol)` exist. `QueryOrderStatus` is in `alpaca.trading.enums`; `Sort` is imported from `alpaca.trading.requests`, not `alpaca.trading.enums`.
- `cancel_order_by_id` returns `None` on success in the installed SDK; callers must re-fetch the order to confirm cancellation or fill.
- `replace_order_by_id(order_id, ReplaceOrderRequest(...))` returns a new `Order`.

### Options trading

- Option orders are single-leg only.
- Allowed option order types: `market`, `limit`, `stop`, `stop-limit`.
- `time_in_force` must be `day` for options (the bot always sends `TimeInForce.DAY`).
- Quantity is whole contracts.
- Alpaca does not support trailing-stop, bracket, OCO or OTO orders for options. The profit lock and trailing stop therefore run in software.
- Both `side` and `position_intent` are sent. Enums verified: `OrderSide.BUY` / `SELL`; `PositionIntent.BUY_TO_OPEN`, `SELL_TO_CLOSE`.
- A resting sell order reserves the contracts, so the exit cancels the protective stop and waits for cancel confirmation before sending another sell.
- On expiration day, QQQ options opening orders stop at 15:30 ET and Alpaca may auto-liquidate from 15:45 ET. The bot's defaults stop new entries at 15:30 ET and flatten by 15:25 ET on expiration day and never holds into expiration.
- Current Alpaca documentation states options **Level 2** is needed to buy calls and puts.

### Market data

- Free plan: one stock WebSocket connection, 30 symbols, IEX only; 200 REST calls/minute for market data and 200 for trading (the bot uses its own stricter **120 calls/minute shared limiter**).
- Historical stock bars on the free plan must request `feed=DataFeed.IEX`; recent consolidated data is not allowed on the free plan.
- Option quotes on the free plan use `OptionsFeed.INDICATIVE`; OPRA requires the paid Algo Trader Plus plan.
- `OptionHistoricalDataClient.get_option_latest_quote(OptionLatestQuoteRequest(symbol_or_symbols=[symbol], feed=OptionsFeed.INDICATIVE))` exists and returns a mapping keyed by symbol; quote fields used: `bid_price`, `ask_price`, `timestamp`.
- `StockDataStream(api_key, secret_key, feed=DataFeed.IEX).subscribe_bars(handler, "QQQ")` exists.
- `OptionDataStream(api_key, secret_key, feed=OptionsFeed.INDICATIVE).subscribe_quotes(handler, symbol)` exists and supports adding/removing subscriptions while running. The SDK keeps handlers and re-sends all current subscriptions after its internal reconnect; its `_drive_run` also reconnects with its own backoff. The bot adds an outer reconnect loop with exponential backoff (1, 2, 4, 8, 16, 32, 60 seconds) in case `run()` exits.
- `StockHistoricalDataClient.get_stock_bars(StockBarsRequest(...))` exists; the adapter uses `TimeFrame.Minute`, `Adjustment.RAW`, `feed=DataFeed.IEX`.
- `OptionContractsResponse` has `option_contracts` and `next_page_token`; `GetOptionContractsRequest` supports `underlying_symbols`, `status=AssetStatus.ACTIVE`, `expiration_date_gte`, `expiration_date_lte`, `limit`, `page_token`.
- Each Alpaca bar has its own `vwap`; the bot ignores it and computes session VWAP from 9:30 New York time.

### SDK models used

- Option contract fields used: `symbol`, `underlying_symbol`, `expiration_date`, `strike_price`, `type`, `tradable`, `status`.
- `Order` fields used: `id`, `client_order_id`, `symbol`, `side`, `qty`, `order_type`/`type`, `status`, `position_intent`, `limit_price`, `stop_price`, `filled_qty`, `filled_avg_price`, `submitted_at`, `filled_at`, `canceled_at`, `replaced_by`, `replaces`.
- `Position` fields used: `symbol`, `qty`, `avg_entry_price`, `asset_class`.
- `Quote` fields used: `bid_price`, `ask_price`, `timestamp`.
- `Bar` fields used: `timestamp`, `open`, `high`, `low`, `close`, `volume`.

---

## 2. Differences from the specification and design decisions

| Topic | Specification wording | What was built | Reason / record |
|---|---|---|---|
| Options trading level in `check` | "options level at least 1" | `check` requires **Level 2** and prints a fix if lower | Current Alpaca docs say Level 2 is needed to buy calls and puts. Level 1 would not be able to run the strategy. The check detail states the Level 2 requirement explicitly. |
| REST rate limit | Alpaca free plan says 200 data + 200 trading calls/min; specification asks for a client-side limit of 120/min | One shared sliding-window limiter of **120 calls/minute** across the broker and market-data REST adapters | Follows the stricter client-side rule in the specification. Streaming websocket traffic is not counted as REST. |
| Historical option quotes | Replay/report description | `replay` lists QQQ cross signals using the same strategy code; it does **not** simulate option fills or option profits. `report` measures QQQ moves only. | Free Alpaca data does not include historical option quotes. Inventing option prices would be misleading and would violate the "never invent data" spirit. The parity test shows the same engine code gives identical strategy/exits/journal when the same bars and quotes are supplied. |
| Replay vs live parity | "Strategy, exits and journal give identical results in replay and in live paper mode on the same bars" | The live paper bot, replay and tests all use the same `IndicatorState`, `Strategy`, `ExitManager`, `risk`, `journal` and `Engine` modules. A test runs the same engine cycle in two independent folders with the same fake broker, bars and quotes and compares trade rows, events, snapshots, orders and trade cards. | Option quote history is not available, so the parity test supplies explicit fake quotes to both runs. |
| SQLite tables | Specification lists signals, trades, trade_events, trade_snapshots, orders, daily_stats, commands | Added `market_bars` (chart candles/indicators), `risk_state` (durable daily lock/risk snapshot) and `bot_state` (dashboard status/heartbeat) | Needed for charts, a lock that survives restart, and read-only status. |
| Daily loss "saved in database" | Guard against restart clearing the lock | `risk_state` stores the session snapshot; `Engine.initialize` reloads it for the same New York session date | Tested from clean SQLite. |
| Lock file | "Use a lock file so two bot instances cannot run" | OS byte-range/file lock in `runtime/bot.lock` plus in-process path registry, released automatically when the process exits | The lock file may remain on disk after a crash but is harmless because the OS lock is gone. |
| Flatten command | STOP file or CLI or dashboard closes everything and pauses | CLI creates `runtime/STOP` first. If a bot is running, it also queues a control command and lets the engine manage the exit with `KILL_SWITCH`. If no bot is running, it cancels open orders and calls `close_position` directly, and records the command/order in the journal. | Preserves journal completeness while still allowing flatten when the bot is stopped. |
| Commands via files | API read-only database; commands from dashboard | Bot and website are separate processes. Website writes command JSON files to `runtime/control/`; bot consumes and moves them to `processed/`. | Keeps the website's SQLite connection truly read-only. API returns 202 `queued`. |
| Dashboard shell authentication | "Every endpoint except /health needs Authorization" | `/` and `/static/*` are public but contain **no data**. All `/api/*` endpoints require `Authorization: Bearer $DASHBOARD_TOKEN`; `/health` is public. | A browser cannot attach a bearer header to the initial page navigation, so the static shell must load before the token prompt. No account, trade or market data is in the shell or JS files. |
| Command confirmation header | "Commands need an X-Confirm header" | Requires exact value `X-Confirm: yes` (case-insensitive); missing or other values return 400 | Chosen value documented in README and dashboard sends it after a browser confirmation dialog. |
| CSP for Lightweight Charts | "strict content-security policy" | `default-src 'self'`; `script-src 'self' https://cdnjs.cloudflare.com` (no inline scripts, no eval); `style-src 'self'`; `style-src-elem 'self' 'sha256-3pRED1tOXas1FXFoPb9TGCjmYe9XQsmO9OV23khV2nY='`; `style-src-attr 'unsafe-inline'`; `object-src 'none'`; `frame-ancestors 'none'` | Lightweight Charts 5.4.0 creates a canvas layout using element.style attributes and injects one fixed `<style>` block. The hash was captured from the browser CSP error and allows exactly that pinned stylesheet block; inline scripts and arbitrary style elements stay blocked. If the chart version is changed, the hash must be rechecked. |
| Chart CDN version | "pinned Lightweight Charts from cdnjs" | Pinned `5.4.0` standalone production build | cdnjs did not serve 4.2.x on 17 Dec 2026 (4.2.3, 4.2.2, 4.1.3 returned 404); the current cdnjs version was 5.4.0 and was verified to load. The dashboard uses the v5 API (`addSeries(CandlestickSeries/LineSeries, ...)` and `createSeriesMarkers`). |
| CSP style and chart hash | — | `style-src-attr 'unsafe-inline'` is a deliberate narrower allowance | It permits element-level style attributes that the chart library needs, while blocking inline `<style>` elements except the one pinned hash and blocking all inline scripts. |
| Dashboard default port | Not specified | Docs use 8000. Local preview during the build used 8010 because another project's server may occupy 8000. | `QQQ_PORT` is read by settings for reference, but the uvicorn command line sets the actual port. |
| Options expiry guard | "never holds into expiration" | On an expiration-day session, opening stops 30 minutes before close and flatten is 35 minutes before close | Defaults from config; validated so expiry flatten is at or before expiry open cutoff and both are at or before normal flatten. |
| Option contract request page cap | "page through all results" | Loops pages while `next_page_token` exists, with a safety cap of 100 pages × 1000 contracts | Protects against a malformed endless token; practically far above QQQ chain size. |
| Account / quote timestamps | Timezones | All datetimes normalized to UTC inside the bot; New York and Dubai displayed in logs/cards/status. | `tzdata` is installed for Windows zoneinfo. |
| Calendar open/close timezone | SDK returns datetimes | If a calendar open/close value has no tzinfo, it is treated as New York local time and converted to UTC. Aware values are converted to UTC. | Docs show exchange-local close times; this assumption is recorded in section 3 because it was not checked against a live calendar response. |

---

## 3. Verified with real paper keys (17 December 2026, market closed)

These calls were made with the user's paper keys in `.env` (ignored by git). No order was placed and no bot stream was started.

### `python -m bot check` — all checks passed, exit 0

Run at 2026-12-17 00:54 EST / 09:54 +04 (market open flag `False`):

- **Account:** status `ACTIVE`, equity `$100,000.00`, options buying power `$100,000.00`.
- **Options trading level:** paper account returned **Level 3** (the bot requires Level 2 or higher; the Level 2 threshold remains a conservative minimum).
- **Clock:** Alpaca time `2026-12-17 00:54:35 EST` / `2026-12-17 09:54:35 +04`, market open flag `False`.
- **Calendar:** 11 trading days returned; next session 2026-12-17 open `09:30:00 EST` / `18:30:00 +04`. This matches the New York open and confirms the calendar adapter's timezone handling for this response.
- **QQQ IEX 1-minute bars:** 3159 bars returned with `feed=IEX` over the 10-day check window. The latest raw bar was **2026-12-16 16:54:00 EST** at close `$640.00`. This timestamp is after the 16:00 regular close: Alpaca's historical bars included after-hours bars. The engine, replay loader and check's contract selection filter to regular trading hours with `schedule.is_regular_bar_time`; replay for 2026-12-14..16 kept 1169 regular-hours bars. Do not assume the raw REST response contains only 9:30–16:00 bars.
- **Option contracts:** 4036 QQQ contracts returned (pagination worked); sample `QQQ261218C00640000`, expiration 2026-12-18, strike 640.0.
- **Indicative option quote:** `QQQ261218C00640000` bid `$6.5`, ask `$6.6`, mid `$6.55`, from the indicative feed; marked valid even though the clock said market closed. This is an off-hours snapshot and does not show live quote freshness during a session.

### `replay` and `report` — exit 0

Run for 2026-12-14 to 2026-12-16 (New York dates) against real historical IEX bars:

- Replay loaded 1169 regular-hours 1-minute QQQ bars and 1161 warmup bars, and listed 123 QQQ cross signals with New York and Dubai timestamps, line values and `READY` status.
- The report printed 5/15/30-minute forward QQQ moves in ATR units for every signal (with `N/A` where the session lacked enough bars) and completed with exit 0.
- These calls confirm historical IEX retrieval, warmup loading, the same strategy code in replay and report formatting. They do **not** validate option fills, option profits, live streams or broker orders.

---

## 4. Behaviour not verified before the startup check

Some items in this section were later checked by the startup check and replay/report run above (account basics, clock, calendar, REST IEX bars, contract listing/paging, one indicative quote snapshot). **The items about live orders, streams, fills, stop orders, cancel races, quote freshness during market hours, rate limits and 429 responses remain unverified.** They must be watched on the first supervised paper session. If Alpaca behaves differently, trust the API, adapt the adapter, and update this file.

### Account and calendar

- Exact HTTP values of paper account fields, especially `options_trading_level` (integer vs string vs missing), `options_buying_power` (present for paper accounts, string vs None), `status` enum value (`ACTIVE` vs other spelling), and blocked flags. *(Basic status/equity/buying power/level were verified by the startup check; `last_equity` and reset behaviour across a session were not.)*
- Whether `last_equity` is populated as expected on a brand-new paper account or resets daily.
- `get_calendar` response shape for early-close days and holidays, whether `open`/`close` include timezone offsets or are naive local times, and whether `GetCalendarRequest(start=..., end=...)` is inclusive. *(One normal session was verified; early-close days were not.)*
- Alpaca clock skew versus local machine time and behaviour just before/after the open.

### Option contracts and quotes

- That `GetOptionContractsRequest(status=AssetStatus.ACTIVE, underlying_symbols=["QQQ"], expiration_date_gte=..., expiration_date_lte=..., limit=1000, page_token=...)` returns the expected QQQ chain, `next_page_token` pagination, `tradable` flags, `type` values (`call`/`put`), and expiration-date boundary handling. *(Listing 4036 contracts and selecting a sample symbol was verified; expiration-boundary and `tradable`/`type` edge cases were not individually observed.)*
- Whether the free plan allows listing all QQQ contracts for the 1–7 DTE window.
- Whether `OptionLatestQuoteRequest(feed=OptionsFeed.INDICATIVE)` returns quotes outside market hours, how stale their `timestamp` is, and how often bid is zero or the quote is crossed. The engine rejects invalid marks and stale quotes; this has not been observed during market hours against Alpaca.
- Whether indicative option quotes are present for every contract that `get_option_contracts` lists as tradable.

### Market data

- `StockBarsRequest(timeframe=TimeFrame.Minute, feed=DataFeed.IEX, adjustment=Adjustment.RAW)` on the free plan: actual bar timestamps (timezone, bar-start vs bar-end labelling), whether `end` is exclusive, and whether a partially formed current minute can ever be returned. The bot asks for closed bars and filters `bar.timestamp + 1 minute <= now`. *(REST retrieval was verified; the raw response included a 16:54 EST after-hours bar, which the bot filters out. Bar-start labelling and partial-bar exclusion during live minutes were not observed.)*
- Whether IEX historical bars cover the last 3 trading days reliably for warmup, especially on low-volume days or around holidays.
- Live stream behaviour on the free plan: single stock connection, 30 symbol limit, IEX subscription permission, option quote subscription permission/count, message cadence, and reconnect/slow-consumer behaviour. The SDK handles its own reconnect; the outer loop handles a full stream return.
- Whether dynamically subscribing/unsubscribing to option quotes while the option stream is running works as inspected in the SDK source.
- Whether REST gap fill for missing bars inside a session receives the expected bars without extra delay, and whether stream bars are ever duplicated or corrected. Duplicates and out-of-order bars are ignored; corrections (`updatedBars`) are deliberately not subscribed to avoid repainting.

### Orders, stops and fills

- That Alpaca paper accepts single-leg option `LimitOrderRequest`, `StopOrderRequest` and `MarketOrderRequest` with both `side` and `position_intent`, `timeInForce=day`, and whole-contract quantity.
- Whether paper option limit buy orders fill only when marketable at or below the limit, how partial fills behave, and whether the entry timeout (20s) is realistic for the indicative quote feed.
- Whether Alpaca accepts a sell-to-close **stop** order on an option position while the position is open, and how stop price rounding/tick rules apply to option prices.
- `replace_order_by_id` on a protective option stop order: whether the replacement returns a new order id, whether `replaces`/`replaced_by` fields behave as expected, whether quantity must be sent, and whether a unique `client_order_id` is accepted in the replace request.
- Cancel race behaviour: canceling a stop that fills at the same moment; the code handles cancel errors by re-fetching order status, and tests cover the "broker stop filled during cancel" case with the fake broker, but Alpaca's exact error payload and timing were not observed.
- Whether `close_position(symbol)` works for a long option position and what order type/status it returns.
- Alpaca option trading hours, expiration-day opening cutoffs and auto-liquidation times may change; the bot uses conservative defaults, but actual API enforcement was not verified.
- Paper exercise/assignment/expiry activity is documented as appearing a day late; the bot avoids expiry entirely, so this was not exercised.
- `get_orders(status=QueryOrderStatus.OPEN, limit=500)` returns all leftover open orders needed for reconciliation. Pagination beyond 500 open orders is not implemented because the bot keeps at most a few orders; if Alpaca returns more, only the first 500 are seen.
- Error handling for API failures: `APIError` is caught and wrapped as `BrokerError`; after 5 consecutive failures the engine attempts an emergency flatten and halts. The exact error classes/messages from Alpaca's paper endpoint were not observed live.

### Rate limits and connectivity

- Actual Alpaca rate limit responses and 429 behaviour under the bot's 120 calls/minute shared limiter; the limiter itself was tested with a fake clock.
- Real network retry timing for the two websocket streams over a long session.

---

## 5. Research pack limits (17 December 2026)

- Free QQQ bars are IEX-only, not consolidated SIP bars. The bot labels its session VWAP as `IEX_VWAP` and must not be described as consolidated-market VWAP.
- Free option quotes are Alpaca's Indicative Pricing Feed, not OPRA NBBO. Spread filters and paper fills use indicative quotes. Trade records carry `INDICATIVE_FEED_SIMULATION` and are not NBBO-validated results.
- Alpaca paper fills do not model queue position, market impact, latency slippage, displayed quote size or all fees. Paper PnL is not a prediction of live PnL.
- The 25% stop is a planned exit level, not a guaranteed maximum loss. Trade records report `planned_stop_risk` and `maximum_debit_at_risk` separately.
- The research baseline, source matrix and controlled experiment queue are in [RESEARCH.md](RESEARCH.md). No strategy change is approved by that review.

## 6. Testing statement

- The test suite (150 tests) makes **no network calls to Alpaca**. It uses `FakeBroker`, local SQLite in temporary folders, FastAPI's TestClient, and monkeypatched SDK client classes to verify request construction and response mapping.
- Adapter tests verify that:
  - `TradingClient` is constructed with `paper=True` and `AlpacaBroker.__init__` has no paper/live switch;
  - order requests use `LimitOrderRequest` / `StopOrderRequest` / `MarketOrderRequest` with day TIF, single-leg symbol, side and position_intent;
  - option quotes request `OptionsFeed.INDICATIVE`; stock bars request `DataFeed.IEX`;
  - contract paging follows `next_page_token`;
  - account, clock, calendar, order, position and quote conversions produce the bot's models.
- A test scans runtime code (`bot/**/*.py`, `web/**/*` where applicable, `config.yaml`, `.env.example`) and fails if a live Alpaca host, a `paper=False` switch, or a live environment switch appears.
- The dashboard was started locally with seeded fake data during the build, inspected via the browser preview, and checked for console/CSP errors, rendered charts and mobile layout. It was not connected to a live Alpaca paper account.

If the first live paper run shows different SDK behaviour, fix the adapter and record the change here.
