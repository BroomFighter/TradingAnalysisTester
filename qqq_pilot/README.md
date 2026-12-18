# QQQ Pilot

A complete **paper-only** QQQ options trading bot on Alpaca, with a read-only dashboard, JSON API, trade journal, replay tool and signal report.

> **Learning exercise only.** Nothing here is financial advice or evidence that these rules make money. QQQ Pilot trades **simulated paper money only**. There is no live-trading switch, and the code creates Alpaca's trading client with `paper=True` in one place only. A test fails if a live endpoint or a live switch appears in the code.
>
> This build was checked with real Alpaca paper keys and paper data. Orders and live streams are still paper-only and were not validated as live-execution results. See [ASSUMPTIONS.md](ASSUMPTIONS.md) and [RESEARCH.md](RESEARCH.md) for open questions and data limits.

---

## 1. What the bot does

QQQ Pilot watches **closed 1-minute QQQ candles** during US regular trading hours (9:30 to 16:00 New York time). It calculates:

- EMA 9, EMA 21 and EMA 50 (exponential moving averages)
- VWAP (volume-weighted average price), reset each session at 9:30 New York time.
Because free QQQ bars come from IEX only, the bot labels it **IEX_VWAP**. It is not
consolidated-market VWAP.

Option quotes come from Alpaca's indicative feed. They are approximate and are
not OPRA NBBO quotes. Paper fills and results are labelled
`INDICATIVE_FEED_SIMULATION` and are not proof of live fills.

The bot reports two separate risk numbers:

- `planned_stop_risk`: estimated loss if the stop fills at its planned price.
- `maximum_debit_at_risk`: total option premium paid. This is the maximum
  contractual loss, apart from fees.

It buys **one option contract group at a time**:

- **Call** when a 1-minute candle closes **strictly above all four lines** and the previous candle of the same session was not above all four.
- **Put** when a candle closes **strictly below all four lines** and the previous candle was not below all four.

Every trade gets a stop from the moment it opens. Risk rules override signals. Every signal, taken or rejected, is saved in the journal with a reason. A rejected signal is never retried.

The strategy, exit and journal code is the same code in live paper mode, replay and tests.

---

## 2. Windows setup from zero

These steps assume Windows 10 or 11 and an empty-ish folder for the bot. Commands are shown for PowerShell. Git Bash and Command Prompt work too (use the matching activation script or just call `.venv\Scripts\python.exe` directly).

### Step 1 — Install Python 3.11 or 3.12

1. Go to <https://www.python.org/downloads/windows/>.
2. Download **Python 3.11.x** (64-bit) or **3.12.x** (64-bit). Python 3.11.0 was used for this build.
3. Run the installer and **tick "Add python.exe to PATH"** on the first screen.
4. Close and reopen PowerShell. Check:

```powershell
py --version
```

If `py` is not found, try `python --version` or reinstall Python with the PATH option ticked.

### Step 2 — Open a terminal in the project folder

In File Explorer, open the `qqq_pilot` folder. Click the address bar, type `powershell`, and press Enter. Or in PowerShell:

```powershell
cd "C:\path\to\qqq_pilot"
```

### Step 3 — Create a virtual environment and install packages

A virtual environment (venv) is a private Python folder for this project so its packages do not mix with other projects.

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

You do **not** have to "activate" the venv if you always call `.venv\Scripts\python.exe`. If you prefer activation:

```powershell
.\.venv\Scripts\Activate.ps1
```

If PowerShell blocks the activation script with an execution-policy error, either use the direct `.venv\Scripts\python.exe` commands shown throughout this README, or allow scripts for this terminal only:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
```

### Step 4 — Create an Alpaca paper account and paper keys

1. Go to <https://app.alpaca.markets> and create a free account (email only, open worldwide).
2. Switch to **Paper Trading** (top-left account selector). Paper accounts start at $100,000 simulated and have options enabled by default.
3. In the paper dashboard open **API Keys** and generate a **paper** key and secret. Copy both.
   - **Never use live keys.** Use the keys shown while you are in Paper Trading.
4. Options level: current Alpaca documentation says **options Level 2** is required to buy calls and puts. If the paper account shows a lower level, open the paper account's Options section and apply/enable Level 2. `python -m bot check` reports the level it sees and how to fix it.

### Step 5 — Create your `.env` file

`.env` holds secrets and must never be committed or shared. Copy the example:

```powershell
Copy-Item .env.example .env
notepad .env
```

Fill in:

```dotenv
ALPACA_API_KEY=your_paper_key_id
ALPACA_SECRET_KEY=your_paper_secret_key
DASHBOARD_TOKEN=change-me-to-a-long-random-string
ALLOWED_ORIGINS=http://127.0.0.1:8000,http://localhost:8000
```

Generate a strong dashboard token with:

```powershell
.\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(32))"
```

Paste that output as `DASHBOARD_TOKEN`. The website refuses to start if the token is missing, too short, or still the example value. Never put your Alpaca keys in the dashboard; it only uses `DASHBOARD_TOKEN`.

### Step 6 — Run the startup check

```powershell
.\.venv\Scripts\python.exe -m bot check
```

This checks:

1. `config.yaml` is valid
2. `ALPACA_API_KEY` and `ALPACA_SECRET_KEY` are set (without keys it prints exactly which are missing and skips the rest)
3. Alpaca account is active and not blocked
4. Options trading level is at least 2 (current Alpaca requirement to buy calls/puts)
5. Alpaca clock, market calendar and QQQ IEX historical bars are reachable
6. One QQQ option contract lookup and one indicative option quote work

Every failure prints **How to fix**. The command exits with code 1 if a check fails. No orders are placed by `check`.

### Step 7 — Start the paper bot

In one PowerShell window, from the project folder:

```powershell
.\.venv\Scripts\python.exe -m bot run
```

What happens:

- It runs the same checks again and refuses to trade if any fail.
- It loads the last 3 trading days of 1-minute QQQ IEX bars so the EMAs are warm, then opens the two Alpaca data streams (stock and option) in separate threads feeding one engine queue.
- It reconciles with Alpaca (orphan positions are flattened, leftover orders from earlier sessions are canceled) and then waits for signals.
- A lock file `runtime/bot.lock` stops a second bot from running in the same runtime folder.
- Stop it cleanly with **Ctrl+C**. The bot may be started outside market hours; it will show `MARKET CLOSED` or wait until the next session.

US options trade 9:30–16:00 New York time. In Dubai that is about **18:30–01:00 in winter** and **17:30–00:00 in summer** (the bot uses timezone data, so daylight-saving changes are handled). Keep the computer awake, plugged in, and connected. Check Windows power settings so sleep does not stop the bot.

If you want a quick status without the dashboard:

```powershell
.\.venv\Scripts\python.exe -m bot status
```

### Step 8 — Start the dashboard in a second PowerShell window

```powershell
.\.venv\Scripts\python.exe -m uvicorn web.app:create_app --factory --host 127.0.0.1 --port 8000
```

Open <http://127.0.0.1:8000> in your browser and enter the `DASHBOARD_TOKEN` from `.env`.

- If port 8000 is already in use, choose another port, for example `--port 8010`, and add `http://127.0.0.1:8010,http://localhost:8010` to `ALLOWED_ORIGINS` in `.env`, then restart the web process.
- The dashboard polls the Live page about every 3 seconds.
- The database connection in the website is **read-only**. Commands (pause, resume, flatten) are written as small files in `runtime/control/`, and the bot applies them on its next tick.

### One-click start (no typing commands)

Double-click **`start_pilot.cmd`** in the `qqq_pilot` folder. It opens two windows: one for the bot and one for the dashboard. It also opens <http://127.0.0.1:8000> in your browser after 3 seconds.

- Enter the `DASHBOARD_TOKEN` from `.env` on the page.
- Keep both windows open. Closing a window stops that program.
- Do not double-click the launcher twice. The lock file stops a second bot, and the second dashboard fails because port 8000 is busy.

To start both programs when you sign in to Windows, put a shortcut to `start_pilot.cmd` in your Startup folder:

1. Press `Win+R`, type `shell:startup`, and press Enter.
2. Right-click `start_pilot.cmd`, choose **Copy**, then right-click inside the Startup folder and choose **Paste shortcut**.

That starts the bot every time you sign in, also on days when the market is closed. The bot only watches and waits on those days. Keep the computer awake and connected during market hours.

---

## 3. Commands

Use the venv Python every time:

| Command | What it does |
|---|---|
| `.\.venv\Scripts\python.exe -m bot check` | Checks config, paper keys, account, options level, clock, calendar, IEX bars, one contract lookup and one quote. Works without keys and says what is missing. |
| `.\.venv\Scripts\python.exe -m bot run` | Starts the paper-trading bot. Refuses to start if startup checks fail. |
| `.\.venv\Scripts\python.exe -m bot status` | Prints the last saved status, heartbeat in New York/Dubai time, risk state and open trade. |
| `.\.venv\Scripts\python.exe -m bot flatten` | Creates `runtime/STOP` and closes everything now. If the bot is running it queues a flatten command for the bot; if not, it cancels open orders and closes positions directly through Alpaca. |
| `.\.venv\Scripts\python.exe -m bot replay --start 2026-12-01 --end 2026-12-05` | Runs the same indicator and strategy code over historical 1-minute QQQ IEX bars and lists every cross signal. Needs paper keys for historical data. |
| `.\.venv\Scripts\python.exe -m bot report --start 2026-12-01 --end 2026-12-05` | For each replay signal, measures QQQ movement after 5, 15 and 30 minutes in ATR units and compares it with random times. Measures **QQQ, not option profits**. |
| `.\.venv\Scripts\python.exe -m uvicorn web.app:create_app --factory --host 127.0.0.1 --port 8000` | Starts the read-only dashboard and JSON API. |
| `.\.venv\Scripts\python.exe -m pytest -q` | Runs the full test suite. No test calls Alpaca. |

### Emergency stop

Three ways to flatten and pause:

1. Dashboard **Flatten everything now** button.
2. `.\.venv\Scripts\python.exe -m bot flatten`
3. A file named `runtime\STOP` (create it with Notepad or `New-Item runtime\STOP`).

While `runtime/STOP` exists, entries are paused. Delete it only after checking Alpaca and deciding entries may continue. If the bot is running, its in-memory pause stays until **Resume** (or restart the bot after deleting STOP). Use **Pause entries** to block new entries only; the open trade is still managed by its exit rules.

---

## 4. Settings (`config.yaml`)

All settings are validated on start. Nonsense is rejected (for example a profit-lock floor above its trigger, or a stale warning after the stale exit). Percentages are stored as fractions of the option premium (`0.25` means 25%), except `risk_pct`, `max_cost_pct` and `daily_loss_limit_pct`, which are fractions of account equity.

| Group | Setting | Default | Plain meaning |
|---|---|---|---|
| Session | `first_entry_minutes_after_open` | 15 | No entries in the first 15 minutes (first entry 09:45 ET on a normal day). |
| | `last_entry_minutes_before_close` | 45 | Last entry 15:15 ET on a normal day. |
| | `flatten_minutes_before_close` | 20 | Flatten open trades 15:40 ET on a normal day. |
| | `expiration_day_open_cutoff_minutes_before_close` | 30 | On expiration day no new entries after 15:30 ET. |
| | `expiration_day_flatten_minutes_before_close` | 35 | On expiration day flatten by 15:25 ET, before Alpaca's possible 15:45 auto-liquidation. |
| Entries | `cooldown_after_stop_minutes` | 5 | Wait 5 minutes after a stop-based exit before another entry. |
| | `max_trades_per_day` | 6 | Stop for the day after 6 trades. |
| | `max_consecutive_losses` | 3 | Stop for the day after 3 losing trades in a row. |
| | `min_distance_pct` | `0.0` | Optional extra filter: close must be at least this fraction beyond the nearest line. Off by default. |
| | `stacked_emas` | `false` | Optional filter: EMA9 > EMA21 > EMA50 for calls (reverse for puts). Off by default. |
| Contract | `min_dte` / `max_dte` | 1 / 7 | Expiration must be 1 to 7 days away. |
| | strike | nearest to QQQ price | Ties: lower strike for calls, higher for puts. |
| | `max_spread_pct` / `max_spread_dollars` | 0.08 / $0.10 | Skip trades with a wider option spread. |
| | `min_mid` / `max_mid` | $0.50 / $10.00 | Skip options whose mid price is outside this range. |
| Sizing | `risk_pct` | 0.25% of equity | Dollars risked per trade. |
| | `max_contracts` | 5 | Hard cap on contracts. |
| | `max_cost_pct` | 3% of equity | Maximum total premium cost per trade. |
| | `slippage_allowance` | $0.02 | Extra per-share risk allowance in sizing. |
| Orders | `entry_limit_buffer` | $0.01 | Buy limit is ask + one tick. |
| | `entry_timeout_seconds` | 20 | Cancel unfilled entry after 20 seconds. |
| | `exit_reprice_seconds` | 3 | Re-price exit limit every 3 seconds. |
| | `exit_reprices_before_market` | 3 | After 3 re-prices, send a market order. |
| | `broker_stop_replace_min_seconds` | 5 | At most one broker stop replace every 5 seconds. |
| Exits | `stop_loss_pct` | 0.25 | Initial stop is 25% below entry fill. |
| | `profit_lock_trigger_pct` / `profit_lock_floor_pct` | 0.20 / 0.05 | At +20% peak, stop rises to at least +5% above entry. |
| | `trail_activation_pct` / `trail_distance_pct` | 0.30 / 0.12 | At +30% peak, stop follows peak minus 12%. |
| | `max_hold_minutes` | 60 | Time stop after 60 minutes. |
| Data | `stale_quote_warning_seconds` / `stale_quote_exit_seconds` | 30 / 90 | Warn after 30s without a valid option quote; exit with DATA_STALE after 90s. QQQ bar staleness pauses entries. |
| Risk | `daily_loss_limit_pct` | 0.01 | Stop for the day at a 1% loss of last equity. |
| Safety | `broker_stop_on` / `require_broker_stop` | true / false | Place a broker protective stop. If required and rejected, close at once. |
| | `orphan_policy` | flatten | Any broker position without a database trade is flattened. |
| | `reconcile_seconds` | 10 | Compare broker positions/orders and database every 10 seconds. |

### Normal and early-close day examples

- Normal day: first entry 09:45 ET, last entry 15:15 ET, flatten 15:40 ET.
- Early-close day (13:00 ET close): first entry 09:45 ET, last entry 12:15 ET, flatten 12:40 ET.

---

## 5. How a trade happens, step by step

1. **Closed candles only.** A 1-minute bar stamped 10:32 has closed at 10:33. The bot never decides on a forming candle and never uses future bars.
2. **Indicators.** EMA uses `alpha = 2 / (N + 1)`, seeded with the first close, and carries across days. VWAP uses typical price `(high + low + close) / 3` weighted by volume, reset at 9:30 New York time each session; there is no VWAP until volume is above zero. The bot ignores each Alpaca bar's own VWAP and labels the volume source **IEX** in every log because IEX is only part of market volume.
3. **Fresh cross.** "Above all" means close is **strictly above** EMA9, EMA21, EMA50 and VWAP. A close equal to the highest line is not above. A bar already above all after a bar above all is not a new cross. No volume means no signal. Puts are the mirror.
4. **Guards.** Inside the entry window, guards run in this order (all logged): not paused/kill switch, session window, daily loss lock / trade cap / loss streak / cooldown, data freshness, no open position, contract selection, quote checks (zero bid, crossed quote, spread limits, mid range), size and buying power, entry order fill. A rejection uses a reason code such as `REJECTED_COOLDOWN`, `REJECTED_POSITION_OPEN`, `REJECTED_DAILY_LIMIT`, `REJECTED_SPREAD`, `REJECTED_OUTSIDE_WINDOW`, `REJECTED_DATA_STALE`, `REJECTED_TOO_SMALL`.
5. **Choosing the contract.** The bot lists QQQ option contracts (paging through all results), keeps tradable, active contracts of the right type, takes the nearest expiration within `min_dte`..`max_dte` days, then the strike nearest to the current QQQ price (ties: lower strike for calls, higher for puts). OCC symbols look like `QQQ261218C00612000` = QQQ, 18 Dec 2026, Call, strike 612.000. It then reads the latest indicative quote and rejects missing/invalid/wide quotes.
6. **Sizing.**
   - `risk_cash = last_equity * risk_pct`
   - `stop_price = round(entry_ask * (1 - stop_loss_pct))`
   - `risk_per_contract = (entry_ask - stop_price + slippage_allowance) * 100`
   - `qty = floor(risk_cash / risk_per_contract)`, capped by `max_contracts` and by `floor(max_cost_cash / (entry_ask * 100))`
   - Less than 1 contract means no trade with a logged reason; options buying power is checked too.
   - Example: equity $100,000, risk 0.25% = $250, ask $2.00: stop $1.50; risk per contract = ($2.00 − $1.50 + $0.02) × 100 = $52; floor(250 / 52) = **4 contracts**.
7. **Entry order.** Buy-to-open **limit** order at ask + $0.01, `time_in_force=day`, unique `client_order_id`. The bot polls the order. If not filled within 20 seconds it cancels it, waits for cancel confirmation, accepts any partial fill as the position, and never chases.
8. **Stops from the actual fill.** Let `E` be the fill price. The initial software stop is `E × 0.75`, rounded to $0.01. A broker-side protective **stop** order (sell-to-close, day) is placed at that stop. If Alpaca rejects it, the software stop stays, a loud warning is shown and logged, and the position is closed at once if `require_broker_stop` is true. When the software stop rises by at least one tick, the broker stop is replaced (at most once per 5 seconds), always following the new order id Alpaca returns.
9. **Exits, in priority order.**
   1. `KILL_SWITCH`, `DAILY_LOSS_LIMIT`, `END_OF_DAY` (flatten time; also exact expiration-day cutoff)
   2. Software stop rules: `STOP_INITIAL`, `PROFIT_LOCK`, `TRAILING` when mark (quote mid) `<= stop`
   3. `DATA_STALE`: no valid quote for 90 seconds
   4. `TIME_STOP`: held longer than 60 minutes
   5. `OPPOSITE_SIGNAL`: a closed bar crosses the other way. The opposite entry is logged `REJECTED_CLOSING_PREVIOUS`; there is no same-bar reversal.
   
   Stops only ever rise. Example with `E = $2.00`: stop starts $1.50; at peak $2.40 it becomes $2.10 (`PROFIT_LOCK`); at peak $2.60 it becomes $2.29 (`TRAILING`); at peak $3.00 it becomes $2.64 and stays $2.64 if the mark falls to $2.80; a mark of $2.64 exits as `TRAILING`. A peak of $2.40 then a mark of $2.10 exits as `PROFIT_LOCK` with a small gain.
10. **Exit order.** Cancel the broker stop and wait until cancel is confirmed canceled or filled. If it filled, record `BROKER_STOP` and send nothing else. Otherwise send a sell-to-close limit at bid − $0.01, re-price every 3 seconds up to 3 times, then send a market order. Confirm the position is flat. The software stop is the primary control; the broker stop is crash insurance; neither can produce two exits for one trade.
11. **Daily loss limit.** `day_pnl = realized_today + unrealized`, also compared with `equity - last_equity` from the account; whichever is worse is used. When `day_pnl <= -(last_equity * daily_loss_limit_pct)`: close everything, block entries until the next session, show `STOPPED FOR THE DAY`, and save the lock in SQLite so a restart cannot clear it. Example: last equity $100,000, limit $1,000; realized −$600 plus unrealized −$450 = −$1,050 trips the limit. It is evaluated on every mark update, not only when trades close. Maximum trades and maximum consecutive losses also stop the day; a stop-based exit starts the cooldown.
12. **Stale or missing data.** No random or mock prices are ever invented in the running bot. A missing or stale feed pauses entries and is shown clearly. The bot ignores crossed or zero-bid quotes and flags them. It evaluates the stop on every quote, but at most once per second.

---

## 6. Journal and files

Everything is saved under `runtime/` (ignored by git):

| Path | Contents |
|---|---|
| `runtime/qqq_pilot.db` | SQLite database in WAL mode: signals, trades, trade events, trade snapshots, orders, daily stats, commands, market bars, risk states, bot state. |
| `runtime/journal.jsonl` | Append-only JSON-lines log of every signal, order, trade, warning, command and card event. |
| `runtime/trade_cards/trade_0001.md` | One Markdown trade card per trade with the full story. |
| `runtime/daily/YYYY-MM-DD.md` | Daily summary file. |
| `runtime/STOP` | Emergency pause/close file. While present, entries are paused. |
| `runtime/control/` | Dashboard/CLI command files consumed by the bot; processed files move to `control/processed/`. |
| `runtime/bot.lock` | OS-level single-instance lock; released automatically if the process exits. |

Every trade records:

- **Why it was bought:** bar time in New York and Dubai time, open/high/low/close/volume, EMA 9/21/50 and VWAP, dollar and percent distance of close from each line, previous bar close against the lines, direction, every guard and result, data source (IEX bars, indicative option quotes), data warnings and a plain-English sentence such as: *"At 10:32 ET the 1-minute QQQ bar closed at 612.45, above all four lines (EMA9 611.80, EMA21 611.20, EMA50 610.55, VWAP 611.05). The previous bar closed at 611.60, not above all four lines, so this is a fresh cross up. We bought 4 calls."*
- **The order:** contract, quantity, bid/ask/mid at decision, limit price, fill price and time, slippage against the ask, spread, order ids, stop plan (initial stop, lock trigger/floor, trail activation/distance, broker stop id or its absence).
- **How it was held:** a snapshot at least every 15 seconds while open and at every bar close (time, QQQ price, option bid/ask/mark, P&L in dollars and percent, peak, current stop and rule, distance to stop, EMAs and VWAP), plus an event for every change (`TRADE_OPENED`, `LOCK_ARMED`, `TRAIL_ARMED`, `STOP_RAISED`, `BROKER_STOP_PLACED`, `BROKER_STOP_REPLACED`, `DATA_STALE_WARNING`, `OPPOSITE_SIGNAL_SEEN`, `EXIT_STARTED`, `EXIT_FILLED`, etc.).
- **The exit:** reason code, order ids, fill price/time, EMA/VWAP at exit, P&L in dollars, percent and R (profit divided by dollars risked at entry), best and worst points (MFE/MAE), time in trade and a plain-English exit sentence.

A completeness check runs before any trade is marked closed. If a required field is missing, closing fails with `JournalCompletenessError` instead of writing an incomplete closed trade.

**Crash safety:** at start the bot runs checks, loads any saved daily lock, reconciles open positions/orders with the database (orphan positions are flattened, database trades with no broker position are closed as `RECONCILED` with a note, stale orders from earlier sessions are canceled), and resumes managing an open trade. Reconciliation runs again every 10 seconds. After 5 consecutive Alpaca API failures it tries to flatten and halts with a clear message. Streams reconnect with exponential backoff and missing 1-minute bars inside the same session are filled from REST with `feed=DataFeed.IEX`.

---

## 7. Dashboard and JSON API

One HTML page with vanilla JavaScript, no build step. Lightweight Charts is pinned from cdnjs:

`https://cdnjs.cloudflare.com/ajax/libs/lightweight-charts/5.4.0/lightweight-charts.standalone.production.js`

Pages:

- **Live:** big status (`WAITING FOR A SIGNAL`, `IN A TRADE`, `STOPPED FOR THE DAY`, `PAUSED`, `HALTED`, `STALE DATA - ENTRIES PAUSED`, `MARKET CLOSED`), today's profit against the daily loss limit, the current trade with its stop ladder and a one-line reason, controls (Pause, Resume, Flatten), recent warnings.
- **Trades:** list of paper trades, click **Details** for the full story.
- **Trade detail:** plain-English why/exit, full order and stop plan, event timeline, snapshot table, order table, **QQQ candles with EMA 9/21/50 and VWAP plus entry, stop-change and exit markers**, and **option mid price against the software stop**.
- **Signals:** every signal, including rejected ones, with reason and failed guards.
- **Learn:** plain-English glossary and how a trade happens. Dark/light theme toggle and phone-friendly layout are included.

Endpoints:

| Method | Path | Auth | Returns |
|---|---|---|---|
| GET | `/health` | none | `{"status":"ok","service":"qqq-pilot-api","paper_only":true,"database":true/false}` |
| GET | `/api/status` | Bearer | Bot state, heartbeat, risk/day P&L, open trade with stop plan and latest snapshot |
| GET | `/api/signals?date=YYYY-MM-DD&limit=100` | Bearer | Signals, including rejected ones |
| GET | `/api/trades?date=YYYY-MM-DD&status=OPEN|CLOSED&limit=200` | Bearer | Trade summaries |
| GET | `/api/trades/{id}` | Bearer | Full trade story, events, snapshots, orders and chart series |
| GET | `/api/summary/{date}` | Bearer | Daily stats, risk snapshot, trades and signal counts for a day |
| POST | `/api/command` | Bearer + `X-Confirm: yes` | Body `{"command":"pause"|"resume"|"flatten"}`, queued via `runtime/control/` |

Example with curl (replace the token):

```bash
curl -H "Authorization: Bearer YOUR_DASHBOARD_TOKEN" http://127.0.0.1:8000/api/status
curl -X POST -H "Authorization: Bearer YOUR_DASHBOARD_TOKEN" -H "X-Confirm: yes" -H "Content-Type: application/json" -d "{\"command\":\"pause\"}" http://127.0.0.1:8000/api/command
```

Security properties:

- Binds to **127.0.0.1 by default** (the uvicorn command sets the host; the app itself does not bind a public interface).
- The static HTML/CSS/JS shell has **no data** and is public so a browser can load it. Every `/api/*` endpoint requires `Authorization: Bearer $DASHBOARD_TOKEN`; `/health` is public. Missing/wrong token returns 401.
- Commands require `X-Confirm: yes`; missing/wrong returns 400. Commands are restricted to `pause`, `resume`, `flatten` and written as timestamped files; no user-supplied path or shell command is used.
- Only origins listed in `ALLOWED_ORIGINS` are accepted; a request with any other `Origin` header gets 403. CORS allows only GET/POST/OPTIONS, Authorization/Content-Type/X-Confirm and no credentials.
- Sliding-window rate limit (120 requests per minute per client IP by default) with HTTP 429 and `Retry-After`.
- Strict Content-Security-Policy: `default-src 'self'`, scripts only from self and the pinned cdnjs URL (no inline scripts, no eval), `object-src 'none'`, `frame-ancestors 'none'`, `base-uri 'none'`. Inline `<style>` elements are blocked except the one fixed hash needed by the pinned Lightweight Charts 5.4.0; inline style **attributes** are allowed because the chart library positions its canvas with `element.style`. No dynamic HTML string injection is used: all output is written with `textContent` and DOM nodes.
- `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Permissions-Policy`, `Cache-Control: no-store` on API/health.
- Read-only SQLite connection (`mode=ro`); the API never writes the database. Alpaca keys are never read into responses, never written to the database and never sent to the browser.
- The dashboard token is kept in the browser tab's `sessionStorage`, not `localStorage`.

### Public use requires HTTPS

The default setup is local only. **Do not expose the dashboard directly to the internet.** If you must reach it remotely, put it behind a reverse proxy that terminates **HTTPS** (for example Caddy or Nginx with a real certificate), keep the proxy on the same machine or a private network, forward only to `127.0.0.1:8000`, set `ALLOWED_ORIGINS` to your exact HTTPS site origin (for example `https://pilot.example.com`), use a long random `DASHBOARD_TOKEN`, and restrict access with authentication/firewall rules at the proxy as well. Never expose Alpaca keys or `.env` through the web server. Do not bind uvicorn to `0.0.0.0` unless your proxy/firewall protects it.

---

## 8. Replay and signal report

```powershell
.\.venv\Scripts\python.exe -m bot replay --start 2026-12-01 --end 2026-12-05
.\.venv\Scripts\python.exe -m bot report --start 2026-12-01 --end 2026-12-05
```

- Both need paper keys because they fetch historical 1-minute QQQ bars with `feed=DataFeed.IEX`. They never place orders.
- **Replay** loads warmup bars (3 trading days before the start date), feeds them through the same `IndicatorState` and `Strategy` classes as the live paper bot, and lists every cross signal with time (New York and Dubai), direction, close, line values and whether optional filters would skip it. No future bar is used for a decision.
- Replay does **not** simulate option fills or option profits: the free plan does not include historical option quotes.
- **Report** uses ATR(14): the simple average true range over the 14 one-minute bars ending at the signal bar. For 5, 15 and 30 minutes, it measures the QQQ close move in the signal's direction (CALL wants QQQ up, PUT wants QQQ down), divided by ATR at the signal bar. A positive number means QQQ moved the way the signal expected. N/A means not enough bars were left in the session or ATR was unavailable.
- The random baseline picks up to 500 random times in the same date range (same ATR and horizon rules) with a random CALL/PUT direction, using a fixed seed (20261217) so it is reproducible.
- The report states clearly that it measures **QQQ price movement, not option profits**. Option premiums have their own spread, time decay and volatility.

A parity test feeds identical bars and quotes to the live paper engine path and a replay run and checks that the strategy signal, exit, journal events, snapshots and orders are identical (excluding the random unique client order ids).

---

## 9. Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

The suite covers the specification's acceptance criteria: EMA and VWAP examples, cross truth table, sizing example (4 contracts), exit stop ladder example, daily-loss trip/restart reset, session windows including early close, OCC round-trip, paper-only/live-endpoint guard, broker-stop rejection and close-at-once, broker stop filling during cancel (single `BROKER_STOP` exit), reconciliation (orphan, missing position, stale order), stale quote warning and exit, 3-bar-late signal, partial fills, journal completeness with New York and Dubai timestamps, replay/live parity, plus API security, CSP, CORS, rate limiting, read-only database, commands, and replay/report calculations.

No test calls Alpaca. All broker behaviour uses `FakeBroker` or local mocks; a test fails if a live endpoint or `paper=False` appears in runtime code.

---

## 10. Free-data limits, paper trading and what is not verified

- **Paper only:** Alpaca paper accounts are simulated, start at $100,000 and are open worldwide. Paper orders fill only when marketable against the best current price.
- **Free market data:** one stock WebSocket connection, 30 symbols, IEX only. IEX covers only part of market volume. Request REST bars with `feed=DataFeed.IEX`. The bot uses a client-side limiter of **120 Alpaca calls per minute** shared by trading and data REST calls.
- **Option quotes:** free plan gives **indicative** option quotes, which are approximations of real ones, so paper exits and fills are approximate. **OPRA** real-time option quotes need Alpaca's paid Algo Trader Plus plan ($99/month).
- **Options order support:** Alpaca option orders are single-leg only; allowed types are market, limit, stop and stop-limit, `time_in_force=day`, whole contracts. Alpaca does not support trailing stops, bracket, OCO or OTO for options, so the profit lock and trailing stop run in software. Resting sell orders reserve contracts, so the bot cancels and confirms before another sell.
- **Expiration:** options opening stops at 15:30 ET on expiration day and Alpaca may auto-liquidate from 15:45 ET; the bot stays clear of both and never holds into expiration.
- **Not verified against real Alpaca:** no Alpaca keys were available while building. Paper account fields, real option contract listing/paging, live IEX bar timestamps, indicative quote availability/freshness, live stream behaviour on the free plan, stop-order/replace/cancel behaviour and paper fills were **not** tested against Alpaca. They are documented in [ASSUMPTIONS.md](ASSUMPTIONS.md). Run `python -m bot check` with your paper keys, then watch a paper session carefully.

---

## 11. Trading words explained

| Word | Plain English |
|---|---|
| Call option | A contract that tends to gain value when QQQ rises. The bot buys a call on a fresh cross above all four lines. |
| Put option | A contract that tends to gain value when QQQ falls. The bot buys a put on a fresh cross below all four lines. |
| Premium | The option price per share. One contract is 100 shares, so $2.00 premium costs $200 per contract. |
| Strike price | The fixed QQQ price in the contract. The bot picks the strike nearest to QQQ. |
| Expiration date | The day the option expires. The bot picks options 1–7 days out and closes before the session ends. |
| OCC symbol | Official option name, e.g. `QQQ261218C00612000`: QQQ, 18 Dec 2026, Call, strike 612.000. |
| Bid / Ask / Mid | Bid is what a buyer offers now; ask is what a seller asks; mid is halfway between them. The bot buys at the ask and marks the trade at the mid. |
| Spread | Ask minus bid. Wide spreads are costly, so entries are rejected above the configured spread limits. |
| EMA | Exponential moving average: a smoothed average that reacts more to recent closes. The bot uses EMA 9, 21 and 50. |
| VWAP | Volume-weighted average price, computed by the bot from 9:30 ET each day and reset each session. |
| Cross | Price moving from one side of the lines to the other. The bot requires a fresh candle close above all four (call) or below all four (put). |
| 1-minute candle (bar) | One minute of open/high/low/close/volume. The bot uses only closed candles, never a forming one. |
| Look-ahead | Using future information. The bot decides only from candles that have already closed. |
| Limit order | Order with a maximum buy price or minimum sell price. Entry is a limit at ask + $0.01. |
| Market order | Order that fills at the best current price. Used only as the final exit fallback. |
| Stop loss | Price where the bot exits to limit a loss. Initial stop is 25% below the entry fill. |
| Profit lock | At +20% peak the stop rises to at least +5% above entry. |
| Trailing stop | At +30% peak the stop follows the peak, 12% below it, and only rises. |
| Broker stop | Protective sell order resting at Alpaca as crash insurance. Alpaca has no trailing/bracket/OCO for options; the software stop is primary. |
| Daily loss limit | At a 1% loss of last equity, close everything and stop for the day; the lock survives a restart. |
| Cooldown | 5-minute wait after a stop-based exit before another entry. |
| Slippage | Difference between expected and fill price. Sizing allows $0.02 per share. |
| MFE / MAE | Best point (maximum favorable excursion) and worst point (maximum adverse excursion) of an open trade. |
| R multiple | Profit divided by dollars risked at entry. +1R means profit equals the risk. |
| P&L | Profit and loss in dollars. |
| Reconciliation | Comparing the bot's database with Alpaca positions/orders; orphans are flattened and stale orders canceled. |
| Kill switch / flatten | Emergency command that closes everything and pauses entries (`STOP` file, `flatten` command or dashboard button). |
| Paper trading | Simulated trading with fake money. No live trading exists in QQQ Pilot. |
| Indicative quotes | Free Alpaca option quotes; approximate/delayed, not real OPRA quotes. |
| ATR | Average true range: a measure of typical QQQ movement used by the signal report. |
| Data stale | A feed stopped updating. Stale QQQ bars pause entries; stale option quotes trigger a warning then a DATA_STALE exit. |

The dashboard's **Learn** page has the same glossary and a plain-English walkthrough.

---

## 12. Troubleshooting

| Symptom | Fix |
|---|---|
| `python` or `py` not found | Reinstall Python 3.11/3.12 and tick "Add python.exe to PATH"; reopen PowerShell. |
| `Activate.ps1` blocked | Use `.\.venv\Scripts\python.exe ...` directly, or run `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass` for that window. |
| `check` says `ALPACA_API_KEY` / `ALPACA_SECRET_KEY` missing | Copy `.env.example` to `.env` and paste **paper** API keys; never live keys. |
| `check` says options level below 2 | Open the Alpaca paper account's Options section and enable/apply for Level 2. |
| `check` says no QQQ bars / no option quote | Check internet and Alpaca status; run during a weekday; free plan uses IEX and indicative quotes, which can be absent outside market hours. |
| `Cannot start the paper bot: Another QQQ Pilot bot is already running` | Only one bot can run per runtime folder. Stop the other bot first. The lock is released automatically when the old process exits. |
| Dashboard refuses to start: `DASHBOARD_TOKEN` error | Set a long random value in `.env` (not the example). |
| Browser shows 401 / "Invalid dashboard token" | Use the same `DASHBOARD_TOKEN` from `.env`; click **Lock** and unlock again. |
| Browser shows 403 Origin not allowed | Add the exact page origin (scheme, host, port) to `ALLOWED_ORIGINS` in `.env` and restart the web process. |
| Dashboard says heartbeat stale | The web process is running but the bot is not, or the computer slept. Run `python -m bot status`; start the bot with `python -m bot run`. |
| Bot paused and will not resume | A `runtime\STOP` file may exist. Delete it, then use **Resume** in the dashboard (or restart the bot after deleting it). |
| `replay`/`report` says keys missing | They need paper keys to fetch historical IEX bars. They never place orders. |
| Chart library does not load | The page needs internet access to the pinned cdnjs script. The rest of the dashboard and the trade story still work; check your connection/firewall. |
| Port already in use | Use another port such as `--port 8010` and add its origin to `ALLOWED_ORIGINS`. |

---

## 13. Project layout

```
qqq_pilot/
  config.yaml              validated default settings
  requirements.txt         pinned Python packages
  .env.example             template for paper keys and dashboard token
  bot/
    __main__.py            check, run, status, flatten, replay, report
    config.py              Pydantic settings validation
    clock.py               New York/Dubai time, sessions, early close, expiry windows
    indicators.py          EMA 9/21/50 and session VWAP
    strategy.py            cross rules and optional filters
    contracts.py           OCC symbols, contract choice, entry quote checks
    sizing.py              risk-based contract sizing with Decimal
    exits.py               initial stop, profit lock, trailing stop, decisions
    risk.py                daily loss lock, trade/loss caps, cooldown
    store.py               SQLite WAL schema and wrapper
    journal.py             journal, completeness guard, cards, daily summaries
    explain.py             plain-English entry/exit sentences
    engine.py              single-threaded trading engine
    broker/base.py         broker interface and types
    broker/alpaca_broker.py  paper-only Alpaca adapter
    broker/fake_broker.py  deterministic fake broker for tests/replay parity
    data/feed.py           IEX bars, indicative quotes, live streams, gap fill
    checks.py              startup checks with fix instructions
    reconcile.py           reconciliation helpers
    safety.py              instance lock, STOP file, controls, flatten
    status.py              read-only status summary
    settings.py            .env settings
    rate_limit.py          120 calls/minute client-side limiter
    replay.py              replay and ATR report
  web/
    app.py                 FastAPI read-only JSON API and security middleware
    static/index.html      one-page vanilla dashboard
    static/app.js          dashboard logic and charts
    static/style.css       responsive dark/light styles
  tests/                   pytest suite (no Alpaca network calls)
  README.md
  ASSUMPTIONS.md
  PROGRESS.md
```

**Paper trading only. Learning exercise only. This is not financial advice and not evidence of profit.**
