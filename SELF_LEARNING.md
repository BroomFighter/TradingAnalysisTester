# Self-learning design (signal-only)

PropDesk is deliberately **signal-only**: it never sends an order, and `tests/test_no_orders.py`
fails if order-placing code appears. A full auto-execution engine is therefore out of scope
and would break that guarantee. The design below keeps the learning loop inside the signal and
prediction layer only.

## What already self-learns
- `backend/predict/engine.py` trains direction and signal models with expanding-window
  walk-forward validation, purging and an embargo (`walk_forward_direction`).
- A model is saved only when its Brier score beats the historical-frequency baseline out
  of sample (`edge` flag). Otherwise the answer stays NO EDGE / WATCH ONLY.
- `signal_model.py` is capped at WATCH ONLY because a single 70/30 split is not a
  walk-forward test.
- `track_record()` flips a model to switched-off when the last 100 live predictions score
  worse than the baseline.
- `backend/signals/service.py` only marks a card ACTIONABLE when the backtest is VALIDATED,
  the model has an edge, and every risk check passes.

## Proposed additions (not yet built)
1. Replay buffer table: store the feature vector, signal id, fill, slippage and R multiple
   for every closed paper trade.
2. Nightly cron in `backend/services.py` that retrains per-symbol models on the newest
   closed candles plus replay-buffer labels.
3. Shadow gate: a newly trained model runs in shadow mode (scores live candles but does not
   change cards) for N trades; it replaces the production model only if its Sharpe and max
   drawdown beat the current one.
4. Rollback: keep the previous model file; revert if live drawdown exceeds 5%.
5. Look-ahead guard: every feature input is lagged by one completed bar (already true in
   `features.py`).

## Data collection answers
- History: 3 years recommended. Use `/api/history/{symbol}` or import CSV into `data/import/`.
- Timeframes: M15, M30, H1, H4, D1 (M30 would be a new addition; not yet stored).
- Data: full AI training dataset (OHLCV + indicators + market structure), never invented values.
- Format: Parquet (already used by `CandleStore`).

## Real-time charts
- Added `frontend/src/TradingViewChart.tsx`, an embedded TradingView advanced chart widget
  on the Analysis page. It is free, real time, and covers every symbol in the watchlist.
- Backend request load: Yahoo fallback now refreshes non-crypto symbols at most every 5
  minutes and skips closed markets; Yahoo history range reduced from 1y to 3mo for routine
  refreshes. Yahoo bucket lowered to 60 requests/minute.
