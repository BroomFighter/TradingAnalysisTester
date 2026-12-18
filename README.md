# Trading Analysis Lab

Two local trading-study tools in one repository:

| Project | What it does | Money mode |
|---|---|---|
| **PropDesk** (root folder) | Signal-only trading terminal for prop-firm practice. It analyses markets, builds trade plans, runs backtests and applies risk rules. | **No orders at all.** There is no order-placing code, and a test fails if one appears. |
| **QQQ Pilot** (`qqq_pilot/`) | QQQ options bot on Alpaca with a read-only dashboard, trade journal, replay tools and research notes. | **Paper money only.** It uses Alpaca Paper Trading and has no live-trading switch. |

Both projects are for learning and research. They are not financial advice and promise no profit.

---

## PropDesk

A local, signal-only terminal for prop-firm preparation. It covers forex, metals, energy, indices, crypto and US stocks.

Main features:

- Live dashboard, scanner, charts and analysis for a watchlist of symbols.
- Trade plans with entry, stop, size and risk arithmetic.
- Risk rules for prop-firm accounts, including daily and maximum loss floors.
- Backtest lab with 70/30 in-sample and out-of-sample split, execution options, analyzers and Monte Carlo stress tests.
- Validation gate: a symbol becomes `VALIDATED` only after its tested history passes the trade-count, expectancy and profit-factor tests.
- Paper-trade journal with TradingView manual fill logging and a paper vs backtest scoreboard.
- Data from keyless Yahoo Finance or Binance, with optional MetaTrader 5, Twelve Data, Finnhub and Alpaca feeds.

### Run PropDesk on Windows

Requirements: Python 3.11 and Node.js 20 or 22 LTS.

1. Open a terminal in the repository root.
2. Start the app:

   ```powershell
   python run.py
   ```

   The first run creates `.venv`, installs the Python and frontend dependencies, and builds the interface.
3. Open <http://127.0.0.1:8000>.
4. Stop it with `Ctrl+C`.

Optional API keys go in `.env` (copy `.env.example` first). Keys stay on your computer, and `.env` is ignored by Git.

Full PropDesk setup, page list, feed details, risk rules, backtests and validation steps are kept in [docs/PROPDESK.md](docs/PROPDESK.md). Other source docs:

- [docs/PROPDESK.md](docs/PROPDESK.md) — the original PropDesk setup and feature guide.
- [STRATEGIES.md](STRATEGIES.md) — strategy definitions and tests.
- [SELF_LEARNING.md](SELF_LEARNING.md) — model training notes.
- [ASSUMPTIONS.md](ASSUMPTIONS.md) — assumptions and limits.
- [SECURITY.md](SECURITY.md) — local security and dependency checks.
- [PROGRESS.md](PROGRESS.md) — build progress and open items.

---

## QQQ Pilot

A complete paper-only QQQ options bot for Alpaca, inside `qqq_pilot/`.

It watches closed 1-minute QQQ candles during US regular trading hours and uses:

- EMA 9, EMA 21 and EMA 50.
- IEX volume-weighted average price (`IEX_VWAP`, not full-market VWAP).
- Alpaca indicative option quotes (approximate quotes, not OPRA NBBO).

The bot buys one call or put contract at a time on a fresh cross of all four lines. It sizes each trade from risk limits, sets a stop from entry, logs every taken or rejected signal with a reason, and never retries a rejected signal. The same strategy, exit and journal code runs in live paper mode, replay and tests.

Exits include a 25% stop loss, profit lock at +20% to +5%, trailing stop at +30% with a 12% trail, a 60-minute time stop, and flattening 20 minutes before the close.

Paper results use Alpaca's indicative feed and optimistic paper fills. They are labelled `INDICATIVE_FEED_SIMULATION` and are **not** proof of live fills or future profit. The bot also labels IEX data as partial market volume.

### Run QQQ Pilot on Windows

Requirements: Python 3.11 or 3.12.

1. Go to the bot folder and create its environment:

   ```powershell
   cd qqq_pilot
   py -3.11 -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   ```

2. Copy `.env.example` to `.env` and fill these values:

   ```dotenv
   ALPACA_API_KEY=your_paper_key_id
   ALPACA_SECRET_KEY=your_paper_secret_key
   DASHBOARD_TOKEN=a_long_random_string
   ALLOWED_ORIGINS=http://127.0.0.1:8000,http://localhost:8000
   ```

   Use **Paper Trading** keys from Alpaca only. Never use live keys and never commit `.env`.

3. Run the startup check:

   ```powershell
   .\.venv\Scripts\python.exe -m bot check
   ```

   All 8 checks must pass. This check places no order.

4. Start the paper bot:

   ```powershell
   .\.venv\Scripts\python.exe -m bot run
   ```

5. Start the read-only dashboard in a second terminal:

   ```powershell
   .\.venv\Scripts\python.exe -m uvicorn web.app:create_app --factory --host 127.0.0.1 --port 8000
   ```

   Open <http://127.0.0.1:8000> and enter the `DASHBOARD_TOKEN` from `.env`.

On Windows you can also double-click `qqq_pilot\start_pilot.cmd` to start both programs.

Full QQQ Pilot setup, commands, settings, dashboard notes and emergency-stop steps are in [qqq_pilot/README.md](qqq_pilot/README.md).

### QQQ Pilot research and review

- [qqq_pilot/PROGRESS.md](qqq_pilot/PROGRESS.md) — baseline, tests, daily checks and restart steps.
- [qqq_pilot/RESEARCH.md](qqq_pilot/RESEARCH.md) — research limits and the pre-registered relative-volume filter test.
- [qqq_pilot/ASSUMPTIONS.md](qqq_pilot/ASSUMPTIONS.md) — data and execution assumptions.
- `review_journal.py` — read-only offline review of saved signals and trades.

The bot collects paper data with frozen settings. Do not change strategy rules during collection or tune settings on later-period data.

---

## Tests

PropDesk:

```powershell
.\.venv\Scripts\python.exe -m pytest tests -q
```

QQQ Pilot:

```powershell
cd qqq_pilot
.\.venv\Scripts\python.exe -m pytest -q
```

The QQQ Pilot suite last ran with **156 passed, 1 warning** on 18 December 2026. No QQQ Pilot test calls Alpaca. One test checks that no live-trading endpoint or live switch exists.

---

## Repository layout

```text
.
├─ backend/          PropDesk Python API and analysis code
├─ frontend/         PropDesk web interface
├─ tests/            PropDesk tests
├─ docs/             PropDesk setup and feature guide
├─ qqq_pilot/        Paper-only QQQ options bot (separate README and environment)
├─ run.py            PropDesk launcher
├─ config.yaml       PropDesk settings
├─ symbols.yaml      PropDesk symbol list
└─ README.md         This file
```

## Security and limits

- This repository is local-first. PropDesk binds to `127.0.0.1` and checks request origins.
- Secrets belong in `.env` only. `.env` is ignored by Git. Do not paste keys into issues, chat or commits.
- PropDesk never places orders. QQQ Pilot uses Alpaca Paper Trading only.
- Keyless Yahoo Finance data is unofficial and can lag or change. Missing or stale data must show a visible warning, not invented prices.
- QQQ Pilot uses partial IEX bars and indicative option quotes. Results are paper simulations, not live-execution evidence.
- No part of this repository is financial advice.
