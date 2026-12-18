# QQQ Pilot build progress

Last updated: 18 December 2026.

## Status: paper bot and dashboard running; waiting for the market open

The build is complete in the `qqq_pilot` folder. The strategy and risk code is
unchanged from code baseline `e003711fdaa635e2dff211a736c85fd7d5c77a16`
("Add QQQ Pilot baseline with research logging and review tooling").

Later commits change only documentation, review tooling and tests:
`3948eb6` pre-registers the relative-volume test and updates this log;
`c4e058e` extends `review_journal.py` with the fixed-period comparison and
adds `tests/test_review_journal.py`. Current HEAD is `c4e058e`.

Repository note: the old `.git` folder was missing, so the earlier stage
commits are not available. All ten stages are in baseline `e003711`. Old stage
commit IDs in earlier notes cannot be checked and are not repeated here.

## Collection freeze

- Freeze start: 2026-12-18 (New York trading date).
- Strategy and risk code baseline: `e003711fdaa635e2dff211a736c85fd7d5c77a16`.
  Current HEAD `c4e058e` adds only research docs, review tooling and tests.
- Config: `config.yaml` SHA-256
  `eef1b1d8a7e53c718ef6a00dd5e998c45dcf134b457f7da088c9bead18ff34da`.
- Plan: keep strategy, risk, feed and sizing settings fixed for at least 2 to 4
  weeks (2026-12-18 through 2027-01-15 or later). Do not change settings during
  collection.
- Research test split is fixed in `RESEARCH.md` section 3d: early period
  2026-12-18 to 2027-01-19, later period from 2027-01-20.
- Bot process: started 2026-12-17 in the background. Dashboard: started
  2026-12-17 at `http://127.0.0.1:8000`.
- Keep-running plan: both processes run as background jobs in Freebuff Desktop.
  They stay up while Freebuff Desktop stays open and stop if it closes. Keep it
  open through the early period. If the jobs stop, follow
  "How to resume after an interruption" below. No operating-system service or
  restart task was added.
- Key rotation: requested on 2026-12-18 because the paper keys were pasted in
  chat. Status: waiting for the user to make new paper keys in Alpaca and put
  them in `.env`. Rotate outside market hours or when no trade is open. After
  rotation, run `python -m bot check` and restart the bot.

## Daily health log

Add one line per market day after the open and near the close. Use `bot status`
and the dashboard. Record gaps and data pauses.

| Date (New York) | Check time (Dubai) | Heartbeat | Market | Bars / signals / trades | Data pauses | Notes |
|---|---|---|---|---|---|---|
| 2026-12-18 | 08:42 (+04) | fresh, 0s ago | closed (pre-open) | none yet | none | Bot waits for open; daily P&L so far $301.00 from 17 Dec; 3 trades, no open trade |
| 2026-12-18 | 09:29 (+04) | fresh, 0s ago | closed (pre-open) | 0 today / 10 old signals / 3 closed trades (17 Dec) | none | Bot and dashboard running; `/health` returned 200 with `paper_only: true`; no open trade; entries blocked by `REJECTED_OUTSIDE_WINDOW` |

## Weekly journal review log

Run `.venv/Scripts/python.exe review_journal.py` once a week and save the main
numbers here. Compare taken signals with rejected signals and record why they
were rejected.

### 2026-12-18 (baseline data before the freeze)

- Database: `runtime/qqq_pilot.db`.
- Trades: 3 closed, 3 wins, 0 losses, win rate 100.0%, total P&L $301.00,
  average P&L $100.33, best $137.00, worst $78.00.
- Exit reasons: TRAILING 1, TIME_STOP 1, KILL_SWITCH 1.
- Signals: 10 total, 3 taken, 7 rejected (all `REJECTED_POSITION_OPEN`).
- Forward QQQ moves (10 samples): 5 min +0.068% with / 0.073% against;
  15 min +0.184% / 0.096%; 30 min +0.254% / 0.117%; 60 min +0.444% / 0.125%.
- Daily stats: 2026-12-17 trades=3, wins=3, losses=0, P&L $301.00,
  stopped_for_day=False.
- Note: small sample (one session) and paper fills with indicative option
  quotes. Not evidence of edge.
- Relative-volume filter comparison (fixed periods): all 10 saved signals are
  from 2026-12-17, before the early period. They are outside the fixed periods
  and are not compared. Both periods have no signals yet, so there are no
  pass/fail groups yet.
- `volume_ratio_20`: the 10 old signals were saved before this field was added.
  No new signal has been saved since the 18 December 2026 open yet. Confirm the
  field on the first new signal in the early period.

## Build and verification record

- Full test suite (last run 18 December 2026):
  `.venv/Scripts/python.exe -m pytest -q` -> **156 passed, 1 warning**
  (Starlette/anyio deprecation warning). No test calls Alpaca.
- Review tool extension in commit `c4e058e`: `review_journal.py` now compares
  signals with `volume_ratio_20 >= 1.00` against signals below 1.00 (missing
  counts as fail) in the fixed early and later periods. Six new tests are in
  `tests/test_review_journal.py`. No bot rule changed.
- `python -m bot check` with real paper keys: all 8 checks passed on
  17 December 2026 while the market was closed. Account ACTIVE, equity
  $100,000.00, options level 3, 3159 IEX 1-minute bars, 4036 QQQ option
  contracts, one indicative quote returned. No order was placed.
- `python -m bot replay --start 2026-12-14 --end 2026-12-16`: exit 0, 1169
  regular-hours bars and 123 QQQ signals listed.
- `python -m bot report --start 2026-12-14 --end 2026-12-16`: exit 0, forward
  5/15/30-minute QQQ moves in ATR units printed.
- Startup check without keys explains missing `ALPACA_API_KEY` and
  `ALPACA_SECRET_KEY`, and exits 1 without a traceback.
- All 16 acceptance criteria have dedicated tests: EMA and VWAP examples,
  cross truth table, sizing, stop ladder, daily loss, session times, OCC
  symbols, paper-only guard, broker stop fallback, stop fill during cancel,
  reconcile cases, stale data, partial fills, journal completeness and
  timestamps, and live/replay parity.
- Dashboard with seeded local data: token gate, Live, Trades, trade detail, QQQ
  candlestick chart with EMA/VWAP and trade markers, option mark vs stop chart,
  dark theme, mobile layout, security headers and read-only API checks passed.
- Fresh cleanup (17 December 2026): baseline committed as `e003711` after the
  review changes; the test count then was 150. It became 156 after commit
  `c4e058e` added the review comparison tests.
- Started with real paper keys (17 December 2026): bot started in background
  (`python -m bot run`) and dashboard started at `http://127.0.0.1:8000`. Root
  and `/health` returned 200 with `paper_only: true`. The market was closed, so
  no order, fill, live stream or broker stop was exercised yet.

## Live paper path check (17 and 18 December 2026)

Checked from the saved journal and order records, without changing code. All
three trades opened on 17 December 2026 were paper trades. Each one got an
initial software stop at 25% below its fill and a broker protective stop order.

| Trade | Entry fill | Initial stop | Broker stop placed after fill | Exit |
|---|---|---|---|---|
| 1 | $5.16 | $3.87 | 0.9 s | TRAILING at $6.02, after stop raised by profit lock and trailing rule |
| 2 | $5.67 | $4.25 | 0.4 s | TIME_STOP at $7.04 after 60 min |
| 3 | $5.41 | $4.06 | 0.3 s | KILL_SWITCH at $6.19 after `runtime/STOP` was found |

- Broker stop placement, raising, replacement and cancel are all recorded.
  Each exit canceled the broker stop before sending the sell order.
- Profit lock armed and raised the stop on trades 1 and 2. Trailing armed and
  led to the exit on trade 1.
- Trade 3 closed because of the STOP kill switch. Entries paused until the STOP
  file was removed. No STOP file is present now.
- No broker stop has triggered and filled yet. No exit has used the
  PROFIT_LOCK reason yet.
- Order re-pricing returned Alpaca error 42210000 ("order parameters are not
  changed") on trades 2 and 3 when the price was unchanged. The bot then sent a
  market sell order and the exit filled. This is recorded as a non-blocking
  broker response to watch.

## What still needs a supervised paper session

1. Watch a broker protective stop trigger and fill. Placement, raising,
   replacement and cancel are already verified from 17 December.
2. Confirm new signals after 18 December save `volume_ratio_20`, then run
   `review_journal.py` to start the early-period comparison.
3. Watch the dashboard and API against the live paper bot during market hours.
4. Watch rate-limit 429 responses and websocket reconnects over a long session.

## What could not be tested yet

- A broker stop order trigger and fill.
- A PROFIT_LOCK exit reason (profit lock armed and raised the stop, but no exit
  used that reason yet).
- Real indicative option quote quality during market hours.
- Early-close calendar responses and `last_equity` reset across a session.
- A true option-profit backtest: the free plan has no historical QQQ option
  quotes.

## How to resume after an interruption

Keep Freebuff Desktop open while the bot collects data. If the bot or dashboard
stops, open a terminal in `qqq_pilot` and run the checks first:

```powershell
.\.venv\Scripts\python.exe -m bot check
.\.venv\Scripts\python.exe -m bot status
```

Confirm `bot status` shows no open trade, and remove `runtime/STOP` only if you
want to allow entries (`rm runtime/STOP`). Then start the bot:

```powershell
.\.venv\Scripts\python.exe -m bot run
```

In a second terminal, start the dashboard:

```powershell
.\.venv\Scripts\python.exe -m uvicorn web.app:create_app --factory --host 127.0.0.1 --port 8000
```

Then open `http://127.0.0.1:8000/health`. It should return `status: ok` and
`paper_only: true`. Check `bot status` again for a fresh heartbeat.

## Known non-blocking notes

- `requirements.txt` pins direct dependencies.
- The dashboard CSP hash is tied to the pinned Lightweight Charts `5.4.0` file
  from cdnjs. Re-check the hash if that file changes.
- `python -m bot check` exits 1 when keys are missing or a check fails. This is
  intentional.
- `runtime/` is ignored by git and holds the database, journal, cards, daily
  summaries, STOP file and command files. Keys stay in `.env`.
