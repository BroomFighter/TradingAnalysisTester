# Assumptions recorded during the build

1. **Python 3.11** is used because every pinned dependency, including MetaTrader5,
   supports it. Dependencies are pinned in `requirements.txt`.
2. **Time**: all candle timestamps are UTC. Dubai display is UTC+4 (no daylight saving).
   The firm reset is computed with `zoneinfo` for Europe/Prague, so it follows CET/CEST.
3. **Sessions** use fixed UTC windows: Asia 00:00–08:00, London 07:00–16:00,
   New York 12:00–21:00. London and New York shift by an hour with daylight saving; the
   fixed window can be one hour off at the edges. This is a deliberate simplification.
4. **Higher timeframes** are aggregated from stored H1 candles (H4, D1). This avoids
   extra API calls on free plans and never fills gaps. A provider's native H4 is used
   when it is available from the same source.
5. **H1 ATR(14)** is used everywhere the specification says ATR, including strategy
   stops. H4/D1 analysis has its own ATR for distance display.
6. **Symbol specifications** (contract size, tick size, lot step, minimum lot) are
   defaults in `symbols.yaml`. Real brokers differ. Check them before sizing a live
   account. JPY pairs value one tick as `contract_size × tick_size / price`.
7. **Commission** defaults to $7 per lot round turn for prop profiles, $0 for custom.
   Backtests use `backtest.commission_per_lot`. Swap defaults to zero because the
   specification does not provide swap rates.
8. **Spread in backtests** is a constant number of ticks from `config.yaml`; live spread
   comes from the quote when the feed provides bid and ask.
9. **Stop and target in the same candle**: the stop is assumed first. When M5 data is
   supplied, the lower timeframe decides the order.
10. **News filter in backtests**: historical high-impact events are not stored, so the
    filter could not be applied. Every backtest report states this. Session, spread and
    opposing-zone filters are applied.
11. **Calendar**: the free ForexFactory weekly JSON feed (`nfs.faireconomy.media`).
    Forecast and previous only. If it is unreachable, its last cached copy is used and
    its age is shown; with no copy, FX/metals/indices are blocked.
12. **X sentiment**: FinBERT is used only when `transformers` and `torch` are installed.
    Otherwise a small finance lexicon is used and labelled. X measures are display-only
    and NOT YET PROVEN until six months are collected.
13. **AI explainer** is off by default. The enabled endpoint only repeats computed values
    and cannot change a signal.
14. **Paper account** is the default risk account. Balance, equity, midnight balance and
    highest midnight balance can be edited in the risk cockpit. If the app was closed at
    reset, the user enters the midnight balance manually; deal-history reconstruction is
    not implemented.
15. **Validation labels** are stored per symbol in the settings table after a backtest.
    They are not hand-written.
16. **MetaTrader** is optional. Without it and without a Twelve Data key, FX/metals/
    indices are `NOT CONFIGURED` rather than filled with fake prices.
17. **History depth**: the app requests up to 5,000 H1 candles from the configured
    source. Binance bulk archives and Dukascopy are not downloaded.
18. **IEX volume** is partial, so any Alpaca-sourced volume is labelled in the data
    quality report.
19. **Custom symbols** must first be specified in `symbols.yaml`; the Settings page can
    only add symbols that exist there.
20. **TradingView has no public paper-trading API.** PropDesk therefore cannot read fills
    or place trades there. The trader places the trade and enters the real fill by hand.
    This preserves the signal-only rule and keeps the journal honest.
21. **Fill checks:** a manual fill must stay within 0.25 ATR of the planned entry, the stop
    must be on the correct side, the lot size must meet the broker step and minimum, and the
    resulting risk must fit the per-trade budget and the risk engine.
22. **TradingView chart symbols** are defaults in `backend/tradingview.py`. Index mappings
    (US30, NAS100, SPX500, GER40) and broker-specific FX feeds can differ; edit them in
    `symbols.yaml` with a `tradingview:` field if a chart opens the wrong market.
23. **Paper account balance** is separate from the TradingView paper balance. The default is
    $100,000 to match a typical TradingView paper account. If your TradingView paper balance
    differs, set the initial balance in the risk cockpit.
24. **Keyless price feed:** every symbol has a `yahoo:` ticker in `symbols.yaml`. The public
    Yahoo Finance chart endpoint needs no key and is used when MetaTrader 5, Twelve Data,
    Alpaca or Finnhub are absent. It is unofficial and can lag a few minutes, so the source
    is shown as `yahoo`. Gold, silver and WTI use the front futures contract (`GC=F`,
    `SI=F`, `CL=F`); indices use the cash index (`^DJI`, `^NDX`, `^GSPC`, `^GDAXI`).
25. **Paper fills need an ACTIONABLE signal.** WATCH ONLY and BLOCKED signals refuse the
    fill, and the WATCH ONLY card says why: the strategy has no validated out-of-sample
    backtest for that symbol yet.
