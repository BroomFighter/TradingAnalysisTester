# QQQ Pilot research notes

Last updated: 18 December 2026.

This file records the research baseline and a controlled experiment queue. It
does not claim that the current EMA/VWAP rule is profitable. It does not authorise
live trading or automatic parameter changes.

## 1. Frozen baseline

- Bot: paper-only QQQ long calls and puts, one open position at a time.
- Entry: closed 1-minute QQQ bars. A call needs `close > max(EMA9, EMA21, EMA50,
  IEX_VWAP)` now and not on the previous bar of the same session. A put is the
  mirror image below all four lines.
- Indicators: EMA 9, EMA 21 and EMA 50 carry across days. VWAP resets at the
  first bar of each New York trading date.
- Contract filters: 1 to 7 days to expiry, mid $0.50 to $10.00, spread no more
  than 8% and $0.10.
- Sizing: 0.25% planned stop risk, maximum 5 contracts, maximum 3% account cost.
- Exits: 25% stop loss, +20% profit lock to +5%, +30% trailing stop at 12%,
  60-minute time stop, flatten 20 minutes before the close.
- Feeds: QQQ bars from Alpaca IEX; option quotes from Alpaca Indicative Pricing.

## 2. Data and execution limits

- **IEX is not the full market.** IEX bars and the VWAP calculated from them are
  labelled `IEX_VWAP`. They are not consolidated SIP bars or consolidated VWAP.
- **Indicative option quotes are not OPRA NBBO.** The option quote filter and
  paper fills use indicative quotes. Results are labelled
  `INDICATIVE_FEED_SIMULATION` and are not NBBO-validated fills.
- **Paper fills are optimistic.** Alpaca paper trading does not model queue
  position, market impact, latency slippage, displayed quote size, or all fees.
- **Two risk numbers are reported.** `planned_stop_risk` is the estimated loss
  if the stop fills at its planned price. `maximum_debit_at_risk` is the total
  option premium paid. The 25% stop does not guarantee the planned risk amount.

## 3. Source matrix

The entries below come from the user-supplied research pack. Some free links
were opened later; paywalled papers were not re-fetched. Treat each source as
evidence to assess, not as proof that this bot's rule is profitable.

| Source | Type | What it studies | Relevance to this bot | Not transferable / limits | Confidence |
|---|---|---|---|---|---|
| OCC, Characteristics and Risks of Standardized Options (2024) | Regulator disclosure | Option mechanics, exercise, assignment, expiry and risks | Contract-risk language and expiry safeguards | Not a trading signal | High for mechanics |
| OIC, Understanding Options Greeks | Exchange education | Delta, gamma, theta, vega, rho | Basis for future contract-quality features | Theoretical sensitivities, not guarantees | High for definitions |
| OIC, Understanding Bid and Ask / NBBO | Exchange education | Bid, ask, spread, quote size, NBBO | Shows why indicative quotes are weak evidence of executable spread | Not a strategy | High for definitions |
| Alpaca Market Data API / Historical Option Data / Real-time docs | Broker documentation | IEX vs SIP, indicative vs OPRA, historical option data fields | Confirms feed limits and available fields | Broker docs, not performance evidence | High for API scope |
| Alpaca Paper Trading docs | Broker documentation | Paper fill rules and omitted costs | Explains why paper PnL is not live PnL | Not a live execution model | High for paper limits |
| Bailey, Borwein, Lopez de Prado & Zhu (2017), Probability of Backtest Overfitting | Peer-reviewed | Backtest overfitting after many trials | Trial-count logging and out-of-sample discipline | Needs many strategy variants to apply CSCV | High for warning |
| Sullivan, Timmermann & White (1999), Data-Snooping, Technical Trading Rule Performance, and the Bootstrap | Peer-reviewed | Data snooping across technical rules | Evaluate the rule family, not only the best result | Daily data and older markets | Medium-high |
| Bajgrowicz & Scaillet (2012), Technical trading revisited | Peer-reviewed | False discoveries, persistence and transaction costs | Demand repeatability and net-of-cost results | Different data and rules | High |
| Lo, Mamaysky & Wang (2000), Foundations of Technical Analysis | Peer-reviewed / NBER | Systematic pattern definitions and conditional returns | Make signal rules explicit and testable | Does not validate this EMA/VWAP rule | Medium |
| Gao, Han, Li & Zhou (2018), Market intraday momentum | Peer-reviewed | Intraday return patterns in ETFs | Time-of-day and volatility-regime hypotheses | Not an options strategy or 1-minute crossover test | Medium |
| Brock, Lakonishok & LeBaron (1992), Simple Technical Trading Rules | Peer-reviewed | Moving-average and trading-range rules on old daily data | Methodological background for rule testing | Not QQQ, not intraday, not options | Medium for method |
| Wei & Zheng (2010), Trading activity and bid-ask spreads | Peer-reviewed | Option spread determinants | Liquidity filters and cost model ideas | Not a QQQ intraday signal | Medium-high |
| Cao & Wei (2010), Option market liquidity | Peer-reviewed | Commonality in option liquidity | Dynamic spread assumptions | Not a directional rule | Medium-high |
| Cho & Engle (1999), Market activity and option spreads | Working paper | Link between market activity and option spreads | Volatility/liquidity stress tests | Not a signal | Medium |
| Goyal & Saretto (2009), Option returns and volatility | Peer-reviewed | Realized vs implied volatility and option returns | IV/RV research feature | Cross-sectional stock options, not QQQ intraday | Medium |
| Black & Scholes (1973) | Peer-reviewed | Option pricing framework | Background for Greeks and IV | Assumptions do not model real execution | High for theory, low for execution |
| Kakade, Kearns, Mansour & Ortiz, Competitive Algorithms for VWAP and Limit Order Trading | Academic paper | VWAP and limit-order execution algorithms | Reminder that VWAP is an execution benchmark | Not evidence that VWAP predicts direction | Medium |
| Cboe, 0DTEs Decoded (2025) | Exchange research | 0DTE SPX positioning and impact | Market-structure context | SPX 0DTE is not QQQ 1-7 DTE | Medium for context only |

## 3b. Additional sources from the learning guide and source list

- Boyd et al. (2015), *Volume Weighted Average Price Optimal Execution*: execution and spread costs across intraday intervals. Use to study entry/exit timing and liquidity windows.
- Kakade et al., *Optimal VWAP Trading Strategy and Relative Volume*: VWAP, relative volume and execution risk. Use to test relative-volume filters, not as proof that VWAP predicts direction.
- IJSAT (2026), *Machine Learning-based Intraday Trading Strategy using Simple Moving Average & Volume Filters*: moving-average whipsaws and volume confirmation. Treat as a hypothesis to test on QQQ 1-minute data.
- ResearchGate / ML Multi-Indicator Study (2026): dynamic indicator weighting across regimes. Use only as motivation for a post-trade signal-quality study; keep hard risk rules fixed.
- OTRL Framework (2021): reinforcement learning for options with a protective closing strategy. Supports keeping hard stops and time exits; do not let a learned model override them.
- Bailey and Lopez de Prado (2014), *The Deflated Sharpe Ratio*; (2021), *How Backtest Overfitting Leads to False Discoveries*: selection bias and overfitting warnings. Use to report trial counts and deflated evidence.
- Arnott, Harvey and Markowitz (2019), *A Backtesting Protocol in the Era of Machine Learning*: protocol and out-of-sample discipline.
- Harvey, Liu and Zhu (2016), *...and the Cross-Section of Expected Returns*: multiple-testing thresholds. Use as a warning against accepting the best of many trials.
- Lopez de Prado (2018), *Advances in Financial Machine Learning*: purged and embargoed validation. Use for time-series split design.
- Park and Irwin (2007), *What Do We Know About the Profitability of Technical Analysis?*: mixed evidence after costs. Use as a prior against assuming technical rules work.
- Zarattini and Aziz (2023), *VWAP: The Holy Grail for Day Trading Systems*: VWAP day-trading hypothesis on shares. Preprint with a commercial link; test only, do not treat as proven.
- Zarattini, Aziz and Barbon (2024/2025), *Beat the Market: An Effective Intraday Momentum Strategy for SPY*: intraday momentum in an ETF. Relevant as a hypothesis, not direct proof for QQQ options.
- Baltussen, Da, Lammers and Martens (2021), *Hedging Demand and Market Intraday Momentum*: economic explanation for intraday momentum.
- Coval and Shumway (2001), *Expected Option Returns*; Muravyev and Pearson (2020), *Options Trading Costs Are Lower than You Think*; Bryzgalova, Pavlova and Sikorskaya (2023), *Retail Trading in Options*: option returns, costs and market structure. Use for cost and risk context.
- Beckmeyer, Branger and Gayda (2023), *Retail Traders Love 0DTE Options... But Should They?*: short-dated option risk. Context only; this bot uses 1-7 DTE.
- Chague, De-Losso and Giovannetti (2019-2020), *Day Trading for a Living?*: persistence and losses among day traders. A warning against assuming skill or profit.

## 3c. Logged signal context and offline outcomes

Each fresh-cross signal now records research context in its SQLite detail:
minutes since the open, EMA slopes, EMA spread, stacked alignment, 20-bar
volume average and volume ratio, 1-minute range, true range and 14-bar ATR.
Contract selection and quote checks record DTE, strike, mid, spread and spread
percentage when available.

`review_journal.py` now computes offline forward QQQ outcomes for saved signals:
average favorable and adverse move at 5, 15, 30 and 60 minutes. It is a study
tool only. It does not change entries, exits or risk limits.

## 3d. Pre-registered relative-volume filter test

Registered: 18 December 2026, before the 18 December session opened.
Code baseline: commit `e003711` (`config.yaml` SHA-256
`eef1b1d8a7e53c718ef6a00dd5e998c45dcf134b457f7da088c9bead18ff34da`).
This section only fixes the research test in advance. It does not change the
paper bot, entries, exits or risk limits.

### Rule

- Use the saved `volume_ratio_20` on each fresh-cross signal. It is the signal
  bar's IEX volume divided by the average IEX volume of the previous up to 20
  bars (the rolling window crosses sessions). Missing ratio counts as a fail.
- A signal **passes** the filter only if `volume_ratio_20 >= 1.00`.
- A signal **fails** the filter if `volume_ratio_20 < 1.00`, or if the ratio is
  missing.
- The filter does not change the entry rule, contract filter, sizing, exits or
  risk limits. All signals are still saved and reviewed. For the study, compare
  signals that pass with signals that fail. Later, if reviewed and accepted,
  the filter would block entries only and record a clear rejection reason.
- If the accepted filter is ever implemented, a failed-filter signal is
  rejected and never retried, like any other rejected signal.

### Expected effect

- Primary hypothesis: signals with `volume_ratio_20 < 1.00` are weaker. They
  have lower average forward favorable QQQ moves and worse paper trade results
  than signals with `volume_ratio_20 >= 1.00`.
- Expected gain: fewer trades in low-volume false breaks, which should raise
  average forward favorable move and net expectancy per trade, and reduce the
  number of losing trades.
- Expected cost: fewer trades in total, and some good trades will be missed.
  A filter that only cuts trade count without better per-trade results is not
  an improvement.
- Primary threshold: 1.00. Sensitivity thresholds 0.75 and 1.25 are checked
  one at a time only after the primary result. Every threshold tried is logged.
  Do not pick the best threshold from the data.

### Early / later session split (fixed)

- **Early (development) period:** 2026-12-18 through 2027-01-19, the first 20
  scheduled trading sessions. Use this period to study and review the idea.
- **Later (check) period:** 2027-01-20 onward. Do not tune on these sessions.
  Use them only once to check whether the early result repeats.
- Sessions are grouped by New York trading date. A day when the bot is off
  still belongs to its period by date; do not move dates between periods.
- Minimum data before judging: at least 15 signals with a complete 60-minute
  outcome and at least 5 closed trades in each period. If the later period is
  short, extend the later period only. Never extend the early period into the
  later dates.
- If the early period fails the minimum data rule by 2027-01-19, stop the test
  and register a new split before looking at later-period results.

### Measures

- Signal level: count of pass/fail signals, and from `review_journal.py` the
  average favorable and adverse QQQ move at 5, 15, 30 and 60 minutes for pass
  vs fail. Compare fail signals as if blocked (cost avoided) and pass signals
  as kept.
- Trade level: trade count, win rate, average P&L, net expectancy per trade,
  profit factor, maximum drawdown and worst trade for the kept group vs the
  baseline journal.
- Report all results for the early period and then the later period. Report
  losing and mixed results too.
- Decision rule: promote only if the later period repeats the direction of the
  early result, the kept group has better net expectancy per trade after
  reported costs, and the trade count remains useful. Any promotion needs
  explicit review, a versioned test and a code change. No automatic setting
  change.
- Limits: IEX volume is partial market volume, so `volume_ratio_20` is not a
  full-market relative volume. Option results depend on indicative quotes and
  optimistic paper fills.

## 4. Controlled experiment queue

Do not change more than one of these at a time. Run each on the same frozen
baseline, record the config hash and commit, and keep losing trials in the log.

1. **Contract delta and moneyness pilot.** Add delta, moneyness, open interest
   and quote age to contract selection records. Compare fixed delta bands and
   DTE buckets. Requires contemporaneous option contract data, not only QQQ bars.
2. **Conservative fill model.** Simulate entry at ask, exit at bid, added
   slippage, partial fills and fees. Compare paper PnL with this stress case.
   Requires historical option quotes and sizes.
3. **EMA alignment variant.** Test `EMA9 > EMA21 > EMA50` for calls and the
   mirror for puts, using the existing `stacked_emas` switch. Measure trade count
   and net out-of-sample expectancy, not only win rate.
4. **Time-of-day and volatility regimes.** Split signals into open, midday and
   late sessions and by ATR or realized-volatility buckets. Check whether
   results persist across days and regimes.
5. **Exit ablation.** Test the 25% stop, profit lock, trailing stop and 60-minute
   time stop one at a time. Measure stop overshoot and net PnL after costs.
6. **Second-bar confirmation.** Require the next closed bar to stay aligned
   before entry. Measure whether it reduces false breaks or only delays entries.
7. **Quote-age and liquidity filters.** Test stricter quote-age, spread and
   size filters using actual quote fields. Do not label indicative quotes as
   NBBO.
8. **IV and IV/RV context.** Add implied and realized volatility context after a
   reliable historical option dataset is available. Treat it as context, not a
   new signal by default.
9. **Relative-volume filter.** Pre-registered in section 3d on 18 December
   2026. Gate signals by `volume_ratio_20` (primary threshold 1.00), use the
   fixed early period 2026-12-18 to 2027-01-19 and later period from
   2027-01-20. Test other thresholds one at a time and log all trials.
10. **Post-trade signal-quality study.** Use saved signal features and forward
    outcomes to train a small filter classifier. Keep all hard risk rules fixed.
    Treat the classifier as a research experiment, not an automatic live switch.

## 5. Required test protocol

1. Record code commit, config hash, feed, timezone, data range and exact rule.
2. Split data by time into development, validation and a final untouched test
   period. Never tune on the final period.
3. Use contemporaneous option contracts and quotes. Do not use today's surviving
   contracts for past dates.
4. Use conservative fills: long option entry near ask, exit near bid, plus
   slippage and costs.
5. Log every parameter combination tried, including failures.
6. Report net expectancy per trade and in R, profit factor, maximum drawdown,
   tail loss, average win/loss, trade count, cost contribution, and uncertainty
   by day or session blocks.
7. Stress test wider spreads, extra slippage, slower quotes, lower fill rates
   and stop overshoot.
8. Promote a change only after unseen-period validation and paper observation.
   No automatic change to paper or live settings.

## 6. Current decision

No strategy change is approved by this review. The current action is to keep
the frozen paper baseline trading, label feed limitations clearly, report both
risk numbers, and collect data under the frozen settings. The relative-volume
filter test in section 3d is fixed in advance and waits for enough early and
later session data. Contract-data and conservative-fill work still needs
historical option quote data.
