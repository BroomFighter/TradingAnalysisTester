"""Shared synthetic candle generators for tests (never used by the running app)."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from backend.config import load_config
from backend.indicators import add_market_states, enrich


def make_h1(n: int = 600, seed: int = 11, trend: float = 0.0002, noise: float = 0.0015) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    start = pd.Timestamp("2025-01-01T00:00:00Z")
    times = pd.date_range(start, periods=n, freq="1h", tz="UTC")
    rets = trend + rng.normal(0, noise, n)
    close = 100 * np.exp(np.cumsum(rets))
    open_ = np.r_[close[0], close[:-1]]
    high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.0006, n)))
    low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.0006, n)))
    volume = rng.integers(100, 1000, n).astype(float)
    return pd.DataFrame({"time": times, "open": open_, "high": high, "low": low,
                         "close": close, "volume": volume})


def make_h4(h1: pd.DataFrame) -> pd.DataFrame:
    s = h1.set_index("time")
    out = s.resample("4h", label="left", closed="left", origin="epoch").agg({
        "open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum",
    }).dropna().reset_index()
    return out


def enriched(h1: pd.DataFrame, h4: pd.DataFrame, cfg) -> tuple[pd.DataFrame, pd.DataFrame]:
    a = enrich(h1, cfg.indicators)
    b = enrich(h4, cfg.indicators)
    return add_market_states(a, b)


@pytest.fixture
def cfg():
    return load_config()
