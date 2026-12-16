"""USD conversion rates for cross-quoted symbols (for example USDJPY for EURJPY).

One helper builds a rate frame from the stored reference symbol (used by backtests).
The same frame is used by signal sizing, so cards and backtests agree.
"""
from __future__ import annotations

from datetime import datetime

import numpy as np
import pandas as pd


def rate_frame_for(cfg, store, symbol: str) -> pd.DataFrame | None:
    spec = cfg.symbol(symbol)
    if spec.tick_value_mode != "cross" or not spec.rate_symbol:
        return None
    df = store.load(spec.rate_symbol, "H1")
    if df.empty:
        return None
    return df[["time", "close"]].rename(columns={"close": "rate"})


def rate_at(frame: pd.DataFrame | None, when: datetime | pd.Timestamp | None = None) -> float | None:
    """Rate at or before ``when`` (latest rate when ``when`` is None)."""
    if frame is None or frame.empty or "rate" not in frame:
        return None
    work = frame.copy()
    work["time"] = pd.to_datetime(work["time"], utc=True)
    work = work.sort_values("time").dropna(subset=["rate"])
    if work.empty:
        return None
    rates = work["rate"].astype(float)
    if when is None:
        return float(rates.iloc[-1])
    stamp = pd.Timestamp(when)
    stamp = stamp.tz_localize("UTC") if stamp.tzinfo is None else stamp.tz_convert("UTC")
    times = work["time"].astype("int64").to_numpy()
    pos = int(np.searchsorted(times, int(stamp.value), side="right")) - 1
    if pos < 0:
        return None
    return float(rates.iloc[pos])
