# PropDesk

A local, signal-only trading terminal for prop-firm preparation. It analyses forex,
metals, energy, indices, crypto and US stocks, produces trade plans, and enforces firm
risk rules. **It never places orders.** There is no order-placing code anywhere, and a
test fails if any appears.

Runs on Windows (main target), macOS and Linux. Crypto works with no key.

---

## 1. Setup from zero on Windows

1. **Install Python 3.11** from <https://www.python.org/downloads/release/python-3119/>.
   Tick **Add python.exe to PATH** during setup. (3.11 is the newest version that the
   MetaTrader5 package supports.)
2. **Install Node.js 20 or 22 LTS** from <https://nodejs.org/>. This builds the interface.
3. Open the project folder in File Explorer, right-click inside it, and choose
   **Open in Terminal** (or open Git Bash there).
4. Start the app:

   ```bash
   python run.py
   ```

   The first run creates `.venv`, installs the pinned Python dependencies, installs the
   frontend dependencies and builds the interface. It then prints:

   ```text
   PropDesk is starting at http://127.0.0.1:8000
   ```

5. Open **http://127.0.0.1:8000** in your browser.
6. Stop the app with **Ctrl+C** in the terminal.

If `python` is not found, use `py -3.11 run.py`. To rebuild the interface after changes:
`cd frontend && npm run build`.

### Optional keys

Copy `.env.example` to `.env` and fill what you have:

| Variable | What it gives you | Where to get it |
|---|---|---|
| `TWELVEDATA_API_KEY` | Forex, metals, energy and index candles and quotes | <https://twelvedata.com/pricing> (free plan: about 8 credits/min, 800/day) |
| `FINNHUB_API_KEY` | US stock candles (fallback) and company news | <https://finnhub.io/register> (free: 60 calls/min) |
| `APCA_API_KEY_ID`, `APCA_API_SECRET_KEY` | US stocks and ETFs over the free IEX feed | <https://alpaca.markets/> |
| `X_BEARER_TOKEN` | Optional X (Twitter) collection. Paid, off by default. | <https://console.x.com> |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | Optional Telegram alerts, off by default | Telegram BotFather |
| `DISCORD_WEBHOOK_URL` | Optional Discord alerts, off by default | Discord channel settings |

Keys stay in `.env` on this computer. They are never logged or sent to the browser.

### TradingView paper trading (your first step)

You will practise on TradingView's own Paper Trading before paying for a challenge.
TradingView has **no public paper-trading API**, so PropDesk does not connect to it and
never sends an order. Instead:

1. Wait for an **ACTIONABLE** signal card.
2. Press **TradingView ↗** to open the same symbol and timeframe (mapped in
   `backend/tradingview.py`; override any symbol with `tradingview:` in `symbols.yaml`).
3. Place the order by hand in TradingView Paper Trading, using the card's entry, stop and size.
4. Return to the card and press **Log TradingView fill**. Type the price TradingView gave you
   and the lot size. The risk engine re-checks the fill, the stop side and the 0.25 ATR chase rule.
5. When you close in TradingView, press **Close…** in the Risk cockpit and type your exit price.

The journal records the venue (`tradingview paper`). Set this mode in **Settings → How you
trade**. The alternative, PropDesk paper, fills at the live quote inside the app.

### MetaTrader 5 (best prices for a prop firm)

1. Install the MetaTrader 5 terminal from your broker or prop firm and log in to a
   demo or trial account.
2. Install the package in the project environment:
   `.venv\Scripts\python -m pip install MetaTrader5`
3. Keep the terminal running and logged in. PropDesk connects at startup and uses the
   broker's prices and symbol names from `symbols.yaml`.
4. Use an **investor (read-only) password** if your broker offers one.

Without MetaTrader, every symbol falls back to a **keyless Yahoo Finance feed**. FX,
metals, energy, indices, stocks and crypto all show live prices, and the source column
says `yahoo`. That feed is public and can lag a few minutes, so it is not called an
exchange feed. If it is unreachable, the symbol shows `NOT CONFIGURED` or `STALE` and no
signals are produced. That is deliberate: no invented prices.

### CSV import

Put files named `SYMBOL_TF.csv` (for example `EURUSD_H1.csv`) in `data/import/`, then
press **Rescan CSV imports** in Settings (or restart). Required columns:
`time, open, high, low, close`; `volume` is optional. Times must include a timezone or
are treated as UTC.

---

## 2. What runs where

- One process serves the API and the built interface at **http://127.0.0.1:8000**.
- The server binds to `127.0.0.1` only and checks the `Host` and `Origin` headers on
  HTTP and WebSocket requests.
- Market data refreshes in the background (crypto every minute; closed H1 candles are
  merged into Parquet files). Signals are scanned every minute.
- The calendar refreshes every 6 hours; news every 30 minutes.
- All times are stored in UTC and displayed in Dubai time (UTC+4).
- The daily reset is 00:00 Europe/Prague: **03:00 Dubai in winter, 02:00 in summer**.

## 3. Pages

| Page | What it is for |
|---|---|
| Dashboard | Equity, floors, headroom, top signals, data health, upcoming events, briefing, readiness |
| Scanner | Every watchlist symbol with state, health, last price and NO TRADE reason |
| Chart & analysis | Candles with EMA20/50/200 and entry/stop/target lines, biases, levels, zones, sessions, correlations, prediction |
| Signals | Full signal cards with score breakdown, position size, risk arithmetic, model and backtest status |
| Risk cockpit | Both floors, headroom meters, reset countdown, target progress, consistency, lockout, paper trades, manual account entry |
| Calendar | ForexFactory weekly events in Dubai time |
| Backtest lab | Event-driven backtest, 70/30 split, validation gate, execution options (order type, trailing stop, sizer, commission scheme), analyzers, Monte Carlo challenge simulator, strategy D holdout and cost stress run |
| Validation | One checklist for every symbol: pass/fail for each gate requirement with actual value and target, last run date, tested history window, evidence status, model-edge details, strategy D in-sample/out-of-sample/holdout and stress result. Buttons to re-run stale gates and train all models |
| Today | Plain status, money still at risk, next step, and the strategy D challenge simulator in plain English |
| Research | Study-only strategy research across symbols: drop C, test A or B alone, ATR trailing stop, TP2 4R, ADX filter, H4 trend filter for B. Never updates the gate |
| Journal | Notes, results in R, rule adherence, CSV export, readiness panel, and the paper vs backtest scoreboard |
| Settings | Watchlist, keys, alerts, X budget, per-symbol editable costs with a verified tick, history coverage and download button, CSV rescan, data quality, security notes |
| Glossary | Plain-English definitions of every trading term in the interface |

## 3a. Backtrader-style features

Some features are modelled on the open-source backtrader library and use plain words in the UI:

- **Execution options in the Backtest lab:** entry order type (Market at next open, Limit at the
  signal entry, or Stop at the signal entry, valid for N candles), trailing stop in ATR, sizer
  (risk percent or fixed lots) and commission scheme (per lot, percent of trade value, or fixed
  per trade). Defaults match the original run, so the validation gate is unchanged. A custom run is
  for study and does not update the VALIDATED gate.
- **Analyzers:** SQN, Sharpe, Sortino, Calmar, annual return (CAGR), max drawdown in percent and
  cash, recovery factor, longest drawdown in trades, winning streak, best and worst trade.
- **Indicator library on the chart:** SMA 20/50, WMA, Bollinger, Donchian and Keltner overlays, plus
  a Stochastic, Williams %R, CCI or rate-of-change pane. They are chart tools only. No strategy or
  validation gate uses them.
- **Strategy research:** select one strategy (A, B or C) in the Backtest lab, or use
  "Compare A / B / C" to test each strategy alone on the same 70/30 split. The Research page runs
  study-only parameter and filter variations on several symbols: drop C (A + B), A alone, B alone,
  1 ATR trailing stop, TP2 at 4R, ADX at least 25 on A and B entries, and B needing the H4 trend
  in the breakout direction. Single-strategy and variant runs are STUDY ONLY and never change the
  saved VALIDATED gate. Promote a change only when the default ALL run in the Backtest lab passes
  the gate on more symbols afterwards.
- **Account-currency PnL:** quote-quoted pairs (USDJPY, USDCAD, USDCHF) and cross-quoted pairs
  (EURJPY, GBPJPY with USDJPY; GER40 with EURUSD) convert PnL and sizing to USD in backtests,
  signal cards and paper PnL. The same USD rate is used in all three places. R multiples are
  therefore in risk units, and a stop-out is about -1R.
- **Gate evidence:** a gate run (default options, ALL) always uses the longest stored H1 and saves
  the bars, first and last date, costs, run time and run date with the result. Single-strategy or
  custom-option runs use the chosen candle limit and save nothing. The Validation page flags
  symbols whose stored H1 has changed since the last gate run and can re-run stale gates.
- **Model edge:** the signal model uses a 4-fold expanding walk-forward test with an embargo. It
  needs at least 120 labelled signals and 100 unseen test signals, and it must beat the baseline
  Brier score. A model file is saved only when this gate passes.

## 4. Tests

```bash
.venv\Scripts\python -m pytest tests -q
```

The suite covers:

1. FTMO 2-Step floors at $100k/$104k: daily $99,000, max-loss $90,000.
2. FTMO 1-Step floors: $101,000 daily, $94,000 trailing; next midnight keeps $94,000.
3. EURUSD sizing: risk $50, stop 0.0020 → 0.25 lots.
4. XAUUSD sizing: risk $50, stop $10 → 0.05 lots.
5. USDJPY sizing: risk $50 at 150.00, stop 0.30 → 0.25 lots.
6. Equity $99,600, floor $99,000, buffer $1,000, new risk $500 → BLOCKED.
7. Truncated data produces the same signals as full data up to that time.
8. A stale feed produces no actionable signal.
9. No order-placing call exists anywhere.
10. The Prague reset is 03:00 Dubai in winter and 02:00 in summer.
11. A model trained on shuffled labels shows no edge.
12. Features at an earlier bar do not change when later data is added.
13. W = 1.4 and L = 1.1 give a break-even of 0.44.
14. TradingView links build correctly, a manual fill is saved with its venue, a fill too far
    from the plan is refused, and a stop on the wrong side is refused. WATCH ONLY and
    BLOCKED signals refuse a paper fill.
15. Every symbol has a keyless Yahoo ticker, and the Yahoo parser drops empty bars.
16. Analyzer math (SQN, drawdown, streaks), indicator definitions and no look-ahead, limit and
    stop order fills, trailing stop ratchet, fixed-lot sizer and commission schemes.

## 5. Honest status

**Works now, with the keyless feeds (Binance for crypto, Yahoo for everything else):**
dashboards, scanner, chart, analysis, risk cockpit, calendar (free feed), backtest,
Monte Carlo, journal, settings, glossary, data quality, TradingView paper logging with
manual fills, prediction training for symbols with enough history. All 31 symbols in
`symbols.yaml` showed live prices on 14 December 2026.

**Optional better feeds:** MetaTrader 5 or Twelve Data for FX, metals, energy and
indices; Alpaca or Finnhub for US stocks. Add a key and the app uses that source first,
with Yahoo as the fallback. If every source is down, the symbol shows `NOT CONFIGURED`
or `STALE` and no signals are produced.

**TradingView:** chart links and manual fill logging work; there is no account link because
TradingView offers no public paper-trading API. Some index and FX chart mappings are my best
match and can be edited in `symbols.yaml` or `backend/tradingview.py`.

**Not verified by me:** FTMO's live rule page (I checked public sources on
14 December 2026; confirm on FTMO's site before paying). Twelve Data, Finnhub and
Alpaca endpoints were implemented from their official docs but could not be tested here
without keys. The Yahoo feed was tested here for all 31 symbols; it is unofficial, so a
provider change can break it. X collection was not tested because no bearer token was
supplied.

**History download (`fetch_long_history.py`):**
- Crypto H1: Binance paginates up to 200,000 closed H1 candles and rebuilds H4.
- FX, metals, oil and indices H1: Dukascopy serves up to 13 years of hourly candles. Files are
  cached under `data/dukascopy_cache` and merged into the Parquet store. Prices use the
  instrument's own decimals (3 for oil and indices).
- Stocks H1: Yahoo free 1-hour bars are limited to about one year (3,481 candles), so stock
  symbols still have only about one year of H1. Connect MT5 or import a `SYMBOL_H1.csv`
  archive for longer stock history.
- Daily D1: Yahoo range `10y` stores true daily candles for about 10 years for all symbols.
  (`range=max` returns monthly bars, so it is not used.)
- Settings has a History coverage table (rows, years, source, 5+ years flag per symbol and
  timeframe), one button to download the longest history each source allows, and a CSV rescan
  button. H1 imports rebuild H4 when H4 is shorter, so old bars get market states.
- Gaps are reported, never filled.

**Not implemented (stated honestly):**
- Paid tick history and full-depth order book archives. Dukascopy hourly candles are implemented for FX, metals, oil and indices.
- Full historical economic-calendar data, so the news filter cannot be applied in
  backtests. The backtest says so in its notes.
- FinBERT runs only if `transformers` and `torch` are installed. Otherwise a small
  finance lexicon is used and labelled as such.
- Reconstruction of the midnight balance from MT5 deal history after the app was closed
  at reset. Enter it manually in the risk cockpit.
- X cashtag search uses recent search (last 7 days); no historical buys are made.

**Validation gate:** every symbol starts as `WATCH ONLY`. The steps are:
1. Check the data is clean and fresh (no STALE, MISMATCHED or NOT CONFIGURED feed).
2. Run the default backtest for ALL strategies on the longest stored history. It uses the same
   strategy code as live, closed candles only, next-open fills, spread, commission and slippage.
   The oldest 70% is in-sample; the newest 30% is out-of-sample. The run saves its evidence
   (bars, first and last date, costs, run time, run date) with the gate result.
3. The symbol becomes `VALIDATED` only when the out-of-sample result has at least 100 trades,
   positive expectancy after costs and a profit factor of at least 1.2. Otherwise it stays
   `WATCH ONLY`.
4. The most recent 2 years are reserved as a holdout for strategy D and are never used for
   tuning. Validation shows in-sample, out-of-sample and holdout side by side, each with the
   95% range.
5. A hash of all strategy settings is saved with each gate run. If any strategy setting
   changes, the status resets to `NO GATE RUN`.
6. Costs (spread, slippage, commission) are editable per symbol in Settings with a verified
   tick that you set yourself. A stress run at costs x1.5 shows whether strategy D survives.
7. A signal becomes `ACTIONABLE` only when the symbol is `VALIDATED`, a trained model shows
   out-of-sample edge on its walk-forward gate, and all filters and risk rules pass. Anything
   else is `WATCH ONLY` or `BLOCKED` with the exact reason and numbers shown.
Single-strategy and custom-option runs are STUDY ONLY and never update the gate. The Validation
page shows every requirement as pass/fail with the actual value and target, the tested window,
whether history changed since the run, and the model-edge result. The Today page shows the
strategy D challenge simulator in plain English, and the Journal page shows the paper vs
backtest scoreboard updated weekly.

Strategy A and D are enabled by default. Strategy B and C are disabled, and strategy A is
study-only. The `ALL` gate run uses only enabled strategies.

## 6. Security

- Local-only bind, Host/Origin checks, strict input validation.
- No secrets in the frontend, logs or commits. `.env` is gitignored.
- `pip-audit` and `npm audit` are run as documented in `SECURITY.md`.
- The app is analysis software, not financial advice, and promises no profit.
