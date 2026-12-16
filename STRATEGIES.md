# Strategy specification (as implemented)

All numbers live in `config.yaml` under `strategy`. ATR means H1 ATR(14), Wilder.
Every rule runs on closed candles only. Short rules mirror long rules.

## A. Trend pullback (`backend/strategies/core.py::detect_trend_pullback`)

1. H4 state is **TREND UP**: H4 close above EMA200, EMA50 above EMA200, H4 ADX ≥ 20.
2. Within the last 6 closed H1 candles, price traded into the zone between EMA20 and
   EMA50 (candle range overlaps the two averages) and RSI(14) reached 45 or lower.
3. Trigger: a bullish H1 candle closes above the previous candle's high with RSI above 50.
4. Entry at the next available price (live: current price; backtest: next bar open plus
   spread and slippage).
5. Stop: lowest low of the pullback window minus 0.5 ATR.
6. TP1 at 1.5R (close half, move the stop to entry). TP2 at 3R.

Short mirror: H4 TREND DOWN, price traded up into the zone, RSI ≥ 55, bearish close
below the previous low with RSI < 50, stop above the highest high plus 0.5 ATR.

## B. Breakout and retest (`detect_breakout_retest`)

1. Level: the highest high of the 20 H1 candles before the breakout candle. H4 must not
   be TREND DOWN.
2. Breakout: an H1 close at least 0.25 ATR above the level.
3. Within 8 candles: a low reaches the level plus 0.25 ATR or lower, then a bullish
   candle closes above the level. Cancel on any close below the level minus 0.25 ATR.
4. Entry after that close.
5. Stop: the lower of (level − 1 ATR) and (retest low − 0.25 ATR).
6. TP1 1.5R, TP2 3R.

Short mirror: the lowest low of 20 candles, close at least 0.25 ATR below, a high
retests the level minus 0.25 ATR, then a bearish close below the level. Stop is the
higher of (level + 1 ATR) and (retest high + 0.25 ATR).

## C. Range reversion (`detect_range_reversion`)

1. Only while **RANGING**: H1 ADX < 20.
2. One candle closes below the lower Bollinger Band (20, 2) with RSI ≤ 35.
3. The next candle closes back inside the band. Enter after that close.
4. Stop: the lowest low of the two candles minus 0.5 ATR.
5. Single target: the middle band. Skip when reward is under 1.2R.

Short mirror: close above the upper band with RSI ≥ 65, close back inside, stop above
the two-candle high plus 0.5 ATR, target the middle band, minimum 1.2R.

## D. Daily trend following (`detect_daily_trend`)

Added after a review of published trend-following research. It trades only in the
direction of the daily trend and holds winners with a trailing stop.

1. Daily trend up: daily close above EMA200 and daily EMA50 above EMA200.
   Daily trend down: daily close below EMA200 and daily EMA50 below EMA200.
   The daily bar must have closed before the H1 signal bar closes.
2. Fresh H1 breakout: a close above the previous 20-candle high (up trend) or below
   the previous 20-candle low (down trend), while the prior candle was not beyond it.
3. Stop: 2.5 ATR from entry (inside the 3 ATR spike cap).
4. TP1 at 3R closes half and moves the stop to entry. TP2 at 8R. A 3 ATR trailing
   stop runs the position; the trade stays one trade in statistics.

## Paper account costs

Paper fills use the per-symbol cost settings in `symbols.yaml`, the same as the
backtester: commission on entry and exit, the full spread, and slippage on entry
and exit. TP1 closes half and moves the stop to entry. The paper account still
refuses WATCH ONLY and BLOCKED cards.

## Filters (all strategies)

- No entry from 30 minutes before to 30 minutes after a high-impact event for the
  instrument. If the calendar is unavailable, forex, metals, energy and index signals
  are blocked.
- Spread above 10% of the stop distance blocks the trade.
- Strategies A and B are skipped when an opposing support/resistance zone sits closer
  than 1.5R.
- Chase guard: cancelled if price moves more than 0.25 ATR past the signal entry.
- Signals expire after one H1 candle.
- Forex, metals, energy and indices: London and New York sessions only by default
  (07:00–16:00 and 12:00–21:00 UTC).

## Score (0–100)

The score ranks signals. It is not a probability and it never bypasses a filter.

| Part | Weight | Formula |
|---|---|---|
| Higher-timeframe alignment | 30 | +12 when D1 bias matches; +18 when the H4 state matches (C: +30 for neutral/with-trend range) |
| Market state and strength | 20 | A/B: clamp((H1 ADX − 20) / 15) × 20; C: clamp((20 − ADX) / 10) × 20 |
| Level quality | 20 | 20 if within 0.5 ATR of a zone with ≥3 touches, 15 for 2 touches, 10 otherwise; at least 15 for breakout levels |
| Momentum | 15 | RSI distance from 50 (up to 8) + MACD histogram sign (4) + close beyond EMA20 (3) |
| Session and liquidity | 15 | Crypto 12; stocks 15; London+New York overlap 15; one of them 10; Asia 5; closed 0 |

The breakdown is shown on every signal card.

## Validation gate

A strategy is labelled **VALIDATED** for a symbol only when the out-of-sample part of a
70/30 chronological split has at least 100 trades, positive expectancy after costs and
a profit factor of at least 1.2. Otherwise it stays **WATCH ONLY**. Parameters are never
tuned on the out-of-sample period, and the backtester uses the same detection code as
live analysis.

## Prediction gate

A probability is shown only when the model beats the historical-frequency baseline out
of sample (Brier score) and stays calibrated. Otherwise the UI says **NO EDGE**.
Actionable signals need probability ≥ break-even + 0.05, where break-even = L / (W + L)
using the average net win and loss in R.
