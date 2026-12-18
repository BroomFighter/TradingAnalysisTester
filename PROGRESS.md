# Build progress

Order from the specification, with honest state:

1. **Risk engine — done.** Floors (daily, static, end-of-day trailing), binding floor,
   pre-trade gate with arithmetic, correlated-group risk cap, personal daily stop,
   consistency, target progress. Tests 1–6 and 10 pass.
2. **Data layer and history — done.** Binance/Coinbase (no key), Yahoo Finance (no key,
   every symbol), Twelve Data, Finnhub, Alpaca, MetaTrader 5 and Dukascopy adapters;
   Parquet store; health; staleness; quality report; CSV import. Dukascopy now serves up
   to 13 years of hourly candles for FX, metals, oil and indices. Paid tick history and
   full-depth archives are not implemented.
3. **Indicators and analysis — done.** EMA 20/50/200, RSI 14, MACD, Wilder ATR and ADX,
   Bollinger 20/2, session VWAP, confirmed swings, S/R zones, previous day/week levels,
   session ranges, market state and volatility flags, correlations, 08:00 briefing.
4. **Strategies — done.** A/B/C/D with all filters and the score breakdown; shared by
   backtest, paper and live. Enabled flags for A, B, C and D like D: A and D enabled,
   B and C disabled, A study-only. The ALL gate run uses only enabled strategies.
5. **Backtester — done.** Event-driven, next-price fills, costs, stop-first assumption,
   70/30 split, Monte Carlo challenge simulator, validation gate, strategy D 2-year holdout
   (in-sample, out-of-sample and holdout with 95% range), cost stress run at x1.5, and
   strategy settings hash that resets the gate on change.
6. **Prediction engine — done in outline.** Baseline/logistic/LightGBM, walk-forward with
   purging and embargo, calibration, locked final check, append-only log, track record,
   shuffled-label and causality tests. Signal-outcome model is a 70/30 check and stays
   WATCH ONLY.
7. **Interface — done.** Ten pages, dark theme, charts with entry/stop/target lines,
   data health, explanations, glossary.
8. **Paper trading and alerts — done.** TradingView paper workflow: chart deep links,
   manual fill logging with risk re-checks, venue labels, exit by typed price, journal,
   CSV export, readiness, browser/sound alerts and optional webhooks (off). PropDesk paper
   still fills at the live quote if you prefer it. Per-symbol costs are editable with a
   verified tick, and the paper vs backtest scoreboard updates weekly.
9. **X and news — done, optional.** Budget enforcement ($25 default, $0.005/post,
   daily cap), since_id, official API only, escaped text, GDELT/Finnhub/RSS news.
   Not exercised without a token.
10. **Security and documentation — in progress at hand-off.** Host/Origin checks,
    local bind, secret redaction, security headers, audits, README/STRATEGIES/
    ASSUMPTIONS/SECURITY.

## Known gaps

- Paid tick history and full-depth order book archives.
- Historical calendar data for backtests.
- Stocks still have about one year of H1 because Yahoo free 1-hour bars are limited.
- Paper vs backtest scoreboard fills only from logged paper trades.
- FinBERT is optional (heavy install); lexicon fallback is labelled.
- X collection is untested without a token.
- MT5 was not available on this machine, so the adapter is untested at runtime.
- Yahoo's public feed is unofficial and can lag a few minutes; a broker feed gives exact
  prices.
- The daily reset reconstruction from deal history is manual.
