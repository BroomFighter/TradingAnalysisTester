"""Causal features and outcome labels for the prediction engine.

Features at bar i use candles 0..i only. Labels look forward and are never inputs.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

import numpy as np
import pandas as pd

from backend.indicators import add_market_states, enrich
from backend.sessions import active_sessions
from backend.strategies.core import detect_all

FEATURES = [
    "ret1", "ret3", "ret6", "ret12", "ret24",
    "dist_ema20", "dist_ema50", "dist_ema200",
    "rsi", "adx", "bb_pos", "atr_pct",
    "trend_up", "trend_down", "ranging",
    "session_asia", "session_london", "session_ny",
    "weekday", "hour",
]


def prepare(h1: pd.DataFrame, h4: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    h1 = enrich(h1, cfg["indicators"])
    h4 = enrich(h4, cfg["indicators"])
    h1, h4 = add_market_states(h1, h4)
    return h1


def feature_frame(df: pd.DataFrame) -> pd.DataFrame:
    out = pd.DataFrame(index=df.index)
    close = df["close"]
    atr = df["atr"].replace(0, np.nan)
    out["ret1"] = close.pct_change(1)
    out["ret3"] = close.pct_change(3)
    out["ret6"] = close.pct_change(6)
    out["ret12"] = close.pct_change(12)
    out["ret24"] = close.pct_change(24)
    out["dist_ema20"] = (close - df["ema20"]) / atr
    out["dist_ema50"] = (close - df["ema50"]) / atr
    out["dist_ema200"] = (close - df["ema200"]) / atr
    out["rsi"] = df["rsi"] / 100.0
    out["adx"] = df["adx"] / 50.0
    width = (df["bb_up"] - df["bb_low"]).replace(0, np.nan)
    out["bb_pos"] = (close - df["bb_low"]) / width
    out["atr_pct"] = atr / close
    out["trend_up"] = (df["state"] == "TREND UP").astype(int)
    out["trend_down"] = (df["state"] == "TREND DOWN").astype(int)
    out["ranging"] = (df["state"] == "RANGING").astype(int)
    times = pd.to_datetime(df["time"], utc=True)
    sessions = times.apply(lambda t: active_sessions(t.to_pydatetime()))
    out["session_asia"] = sessions.apply(lambda s: int("Asia" in s))
    out["session_london"] = sessions.apply(lambda s: int("London" in s))
    out["session_ny"] = sessions.apply(lambda s: int("New York" in s))
    out["weekday"] = times.dt.weekday
    out["hour"] = times.dt.hour
    return out[FEATURES]


def label_direction(df: pd.DataFrame, i: int, k_atr: float, horizon: int) -> str:
    atr_v = df["atr"].iloc[i]
    if not np.isfinite(atr_v) or atr_v <= 0:
        return "neither"
    ref = float(df["close"].iloc[i])
    up_level = ref + k_atr * atr_v
    down_level = ref - k_atr * atr_v
    end = min(i + horizon, len(df) - 1)
    for j in range(i + 1, end + 1):
        hit_up = float(df["high"].iloc[j]) >= up_level
        hit_down = float(df["low"].iloc[j]) <= down_level
        if hit_up and hit_down:
            return "neither"
        if hit_up:
            return "up"
        if hit_down:
            return "down"
    return "neither"


def direction_dataset(df: pd.DataFrame, k_atr: float = 1.0, horizon: int = 4,
                      min_history: int = 220) -> tuple[pd.DataFrame, pd.Series, pd.Series]:
    """X, y and bar times. Last `horizon` rows have no resolved label and are dropped."""
    X = feature_frame(df)
    n = len(df)
    labels = []
    for i in range(n):
        if i < min_history or i >= n - horizon:
            labels.append(None)
        else:
            labels.append(label_direction(df, i, k_atr, horizon))
    mask = pd.Series(labels, index=df.index).notna()
    y = pd.Series(labels, index=df.index)[mask]
    X = X[mask]
    valid = X.notna().all(axis=1) & np.isfinite(X).all(axis=1)
    idx = X[valid].index
    times = pd.to_datetime(df["time"], utc=True)
    times.index = df.index
    return X.loc[idx], y.loc[idx], times.loc[idx]


def label_signal_outcome(df: pd.DataFrame, i: int, direction: str, entry: float, stop: float,
                         tp1: float, horizon: int = 48) -> str | None:
    """TP1 before stop within the horizon. Time-out counts as a miss."""
    end = min(i + horizon, len(df) - 1)
    if end <= i:
        return None
    for j in range(i + 1, end + 1):
        high = float(df["high"].iloc[j])
        low = float(df["low"].iloc[j])
        if direction == "BUY":
            hit_stop = low <= stop
            hit_tp = high >= tp1
        else:
            hit_stop = high >= stop
            hit_tp = low <= tp1
        if hit_stop and hit_tp:
            return "stop"  # conservative
        if hit_stop:
            return "stop"
        if hit_tp:
            return "tp1"
    return "timeout"


def signal_dataset(df: pd.DataFrame, h4: pd.DataFrame, cfg: dict, symbol: str, market: str,
                   horizon: int = 48, min_history: int = 220, step: int = 1
                   ) -> tuple[pd.DataFrame, pd.Series, pd.Series, list[dict]]:
    """Signals over history with TP1-before-stop labels. Uses the live strategy code."""
    X = feature_frame(df)
    # Daily bars for the slow daily trend strategy, built from the same H1 data.
    d1 = None
    try:
        s = df.copy()
        s["time"] = pd.to_datetime(s["time"], utc=True)
        d1 = (s.set_index("time").resample("1D", label="left", closed="left", origin="epoch")
              .agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
              .dropna(subset=["open", "high", "low", "close"]).reset_index())
        d1 = enrich(d1, cfg["indicators"])
    except Exception:  # noqa: BLE001
        d1 = None
    rows, labels, times, meta = [], [], [], []
    for i in range(min_history, len(df) - horizon, step):
        for sig in detect_all(df, h4, i, cfg, symbol, market, d1):
            label = label_signal_outcome(df, i, sig.direction, sig.entry, sig.stop, sig.tp1 or sig.entry,
                                         horizon)
            if label is None:
                continue
            feats = X.iloc[i]
            if feats.isna().any():
                continue
            rows.append(feats.values)
            labels.append(1 if label == "tp1" else 0)
            times.append(pd.Timestamp(df["time"].iloc[i], tz="UTC")
                         if df["time"].iloc[i].tzinfo is None
                         else pd.Timestamp(df["time"].iloc[i]).tz_convert("UTC"))
            meta.append({"strategy": sig.strategy, "direction": sig.direction, "index": i})
    if not rows:
        return pd.DataFrame(columns=FEATURES), pd.Series(dtype=int), pd.Series(dtype="datetime64[ns, UTC]"), meta
    return pd.DataFrame(rows, columns=FEATURES), pd.Series(labels, dtype=int), pd.Series(times), meta


def inputs_hash(features: dict[str, float]) -> str:
    payload = json.dumps({k: round(float(v), 8) for k, v in sorted(features.items())})
    return hashlib.sha256(payload.encode()).hexdigest()[:32]
