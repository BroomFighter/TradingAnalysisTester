"""The three strategies, implemented exactly as specified.

Detection functions take enriched candle frames and an H1 bar index. They only
read candles up to that index, so backtest, paper and live use the same code.
The per-bar loops read cached numpy columns (same values, much faster than
pandas scalar indexing on every bar).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import numpy as np
import pandas as pd

from backend.timeutil import UTC

STRATEGY_NAMES = {
    "A": "Trend pullback",
    "B": "Breakout and retest",
    "C": "Range reversion",
    "D": "Daily trend following",
}

STRATEGY_SECTIONS = {
    "A": "trend_pullback", "B": "breakout_retest",
    "C": "range_reversion", "D": "daily_trend",
}

_NP_COLS = ("open", "high", "low", "close", "atr", "rsi", "adx",
            "ema20", "ema50", "bb_up", "bb_mid", "bb_low")


@dataclass
class Signal:
    symbol: str
    market: str
    direction: str  # BUY | SHORT
    strategy: str  # A | B | C
    timeframe: str
    candle_time: datetime
    entry: float
    stop: float
    tp1: float | None
    tp2: float | None
    atr: float
    reasons: list[str] = field(default_factory=list)
    invalidations: list[str] = field(default_factory=list)
    level: float | None = None
    meta: dict[str, Any] = field(default_factory=dict)
    status: str = "CANDIDATE"
    status_reasons: list[str] = field(default_factory=list)
    score: int = 0
    score_breakdown: dict[str, int] = field(default_factory=dict)
    expires_at: datetime | None = None
    created_at: datetime | None = None
    spread: float | None = None

    @property
    def strategy_name(self) -> str:
        return STRATEGY_NAMES[self.strategy]

    @property
    def r_distance(self) -> float:
        return abs(self.entry - self.stop)

    @property
    def rr_tp1(self) -> float | None:
        if self.tp1 is None:
            return None
        r = self.r_distance
        return abs(self.tp1 - self.entry) / r if r else None

    @property
    def rr_tp2(self) -> float | None:
        if self.tp2 is None:
            return None
        r = self.r_distance
        return abs(self.tp2 - self.entry) / r if r else None

    def to_dict(self) -> dict:
        return {
            "symbol": self.symbol,
            "market": self.market,
            "direction": self.direction,
            "strategy": self.strategy,
            "strategy_name": self.strategy_name,
            "timeframe": self.timeframe,
            "candle_time": self.candle_time.isoformat(),
            "entry": self.entry,
            "stop": self.stop,
            "tp1": self.tp1,
            "tp2": self.tp2,
            "atr": self.atr,
            "reasons": self.reasons,
            "invalidations": self.invalidations,
            "level": self.level,
            "meta": self.meta,
            "status": self.status,
            "status_reasons": self.status_reasons,
            "score": self.score,
            "score_breakdown": self.score_breakdown,
            "expires_at": self.expires_at.isoformat() if self.expires_at else None,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "spread": self.spread,
            "r_distance": self.r_distance,
            "rr_tp1": self.rr_tp1,
            "rr_tp2": self.rr_tp2,
        }


def _arrays(df: pd.DataFrame) -> dict[str, Any]:
    """Cached numpy columns for one enriched frame. Same values as df.iloc."""
    cached = df.attrs.get("_core_np_v1")
    if cached is not None:
        return cached
    out: dict[str, Any] = {}
    for col in _NP_COLS:
        if col in df.columns:
            out[col] = df[col].to_numpy(dtype=float, copy=False)
        else:
            out[col] = np.full(len(df), np.nan)
    times = pd.to_datetime(df["time"], utc=True)
    out["time_ns"] = times.astype("int64").to_numpy()
    df.attrs["_core_np_v1"] = out
    return out


def _h4_cache(h4: pd.DataFrame) -> tuple[np.ndarray | None, np.ndarray | None]:
    close_ns = h4.attrs.get("h4_close_ns")
    states = h4.attrs.get("h4_states")
    if close_ns is None or states is None:
        if "time" not in h4:
            return None, None
        times = pd.to_datetime(h4["time"], utc=True) + pd.Timedelta(hours=4)
        close_ns = times.astype("int64").to_numpy()
        states = h4["state"].astype(str).to_numpy() if "state" in h4 else None
        h4.attrs["h4_close_ns"] = close_ns
        h4.attrs["h4_states"] = states
    return close_ns, states


def _state_for_ns(close_ns: np.ndarray | None, states: np.ndarray | None,
                  stamp_ns: int) -> str:
    if close_ns is None or states is None or len(close_ns) == 0:
        return "UNKNOWN"
    idx = int(np.searchsorted(close_ns, stamp_ns, side="right")) - 1
    if idx < 0:
        return "UNKNOWN"
    return str(states[idx])


def _utc_ts(value) -> pd.Timestamp:
    ts = pd.Timestamp(value)
    if ts.tzinfo is None:
        return ts.tz_localize("UTC")
    return ts.tz_convert("UTC")


def h4_state_asof(h4: pd.DataFrame, h1_close_time: pd.Timestamp) -> str:
    """State of the last H4 candle that closed at or before the H1 close time."""
    close_ns = h4.attrs.get("h4_close_ns")
    states = h4.attrs.get("h4_states")
    if close_ns is None or states is None:
        close_ns, states = _h4_cache(h4)
    if close_ns is None or states is None:
        # Fallback without a cached state column: compare timestamps directly.
        close_times = pd.to_datetime(h4["time"], utc=True) + pd.Timedelta(hours=4)
        valid = close_times <= h1_close_time
        if not valid.any():
            return "UNKNOWN"
        idx = int(np.flatnonzero(valid.to_numpy())[-1])
        return str(h4["state"].iloc[idx]) if "state" in h4 else "UNKNOWN"
    stamp = _utc_ts(h1_close_time).value
    idx = int(np.searchsorted(close_ns, stamp, side="right")) - 1
    if idx < 0:
        return "UNKNOWN"
    return str(states[idx])


def _base(signal_kwargs: dict) -> Signal:
    return Signal(**signal_kwargs)


_STRATEGY_SECTIONS = {
    "A": "trend_pullback", "B": "breakout_retest",
    "C": "range_reversion", "D": "daily_trend",
}


def strategy_enabled(cfg: dict, code: str) -> bool:
    """Read the enabled flag for strategy A, B, C or D."""
    section = (cfg.get("strategy") or {}).get(_STRATEGY_SECTIONS.get(code, "")) or {}
    return bool(section.get("enabled", True))


def enabled_strategy_codes(cfg: dict) -> list[str]:
    """Enabled strategy codes in order. ALL uses only these strategies."""
    return [code for code in ("A", "B", "C", "D") if strategy_enabled(cfg, code)]


def filter_enabled_signals(signals: list[Signal], cfg: dict) -> list[Signal]:
    """Drop signals from disabled strategies (used by the ALL gate run)."""
    allowed = set(enabled_strategy_codes(cfg))
    return [sig for sig in signals if sig.strategy in allowed]


def detect_trend_pullback(h1: pd.DataFrame, h4: pd.DataFrame, i: int, cfg: dict,
                          symbol: str, market: str) -> Signal | None:
    s = cfg["strategy"]["trend_pullback"]
    if not bool(s.get("enabled", True)):
        return None
    lookback = int(s["pullback_lookback"])
    if i < 210 or i < lookback + 2:
        return None
    a = _arrays(h1)
    atr_v = float(a["atr"][i])
    if not np.isfinite(atr_v) or atr_v <= 0:
        return None
    close_ns, states = _h4_cache(h4)
    h1_close_ns = int(a["time_ns"][i]) + 3_600_000_000_000
    state = _state_for_ns(close_ns, states, h1_close_ns)
    close_t = pd.Timestamp(int(a["time_ns"][i]), tz="UTC")
    h1_close = close_t + pd.Timedelta(hours=1)
    o, h, l, c = a["open"], a["high"], a["low"], a["close"]
    ema20, ema50 = a["ema20"], a["ema50"]
    rsi = a["rsi"]
    min_adx = float(s.get("min_adx", 0) or 0)
    if min_adx > 0 and float(a["adx"][i] or 0) < min_adx:
        return None
    rsi_now = float(rsi[i])
    w0 = i - lookback
    win_low = l[w0:i]
    win_high = h[w0:i]
    win_rsi = rsi[w0:i]
    win_ema20 = ema20[w0:i]
    win_ema50 = ema50[w0:i]

    for direction in ("BUY", "SHORT"):
        if direction == "BUY" and state != "TREND UP":
            continue
        if direction == "SHORT" and state != "TREND DOWN":
            continue
        if direction == "BUY":
            touched = bool(np.any((win_low <= win_ema20) & (win_high >= win_ema50)))
            pulled = float(win_rsi.min()) <= float(s["rsi_pullback"])
            trigger = bool(c[i] > o[i] and c[i] > h[i - 1] and rsi_now > float(s["trigger_rsi"]))
        else:
            touched = bool(np.any((win_high >= win_ema20) & (win_low <= win_ema50)))
            pulled = float(win_rsi.max()) >= float(s["rsi_pullback_short"]
                                                   if "rsi_pullback_short" in s else 55)
            trigger = bool(c[i] < o[i] and c[i] < l[i - 1]
                           and rsi_now < float(s["trigger_rsi_short"]
                                               if "trigger_rsi_short" in s else 50))
        if not (touched and pulled and trigger):
            continue

        entry = float(c[i])
        if direction == "BUY":
            swing_low = float(min(float(win_low.min()), float(l[i])))
            stop = swing_low - float(s["stop_atr_buffer"]) * atr_v
            risk = entry - stop
            if risk <= 0:
                continue
            tp1 = entry + float(s["tp1_r"]) * risk
            tp2 = entry + float(s["tp2_r"]) * risk
            reasons = [
                "H4 trend is up (EMA50 above EMA200, ADX at least 20).",
                f"Within the last {lookback} H1 candles price traded into the EMA20-EMA50 zone.",
                f"RSI pulled down to {float(win_rsi.min()):.1f}, at or below {s['rsi_pullback']}.",
                f"The trigger candle closed above the previous high {float(h[i - 1]):.5g} "
                f"with RSI {rsi_now:.1f}.",
            ]
            inval = [
                f"A close back below the EMA50 zone or below the entry stop {stop:.5g}.",
                "H4 trend state turns to TREND DOWN.",
                f"Price runs more than {cfg['strategy']['filters']['max_chase_atr']} ATR past "
                "the entry before you take it.",
            ]
        else:
            swing_high = float(max(float(win_high.max()), float(h[i])))
            stop = swing_high + float(s["stop_atr_buffer"]) * atr_v
            risk = stop - entry
            if risk <= 0:
                continue
            tp1 = entry - float(s["tp1_r"]) * risk
            tp2 = entry - float(s["tp2_r"]) * risk
            reasons = [
                "H4 trend is down (EMA50 below EMA200, ADX at least 20).",
                f"Within the last {lookback} H1 candles price traded into the EMA20-EMA50 zone.",
                f"RSI rose to {float(win_rsi.max()):.1f}, at or above 55.",
                f"The trigger candle closed below the previous low {float(l[i - 1]):.5g} "
                f"with RSI {rsi_now:.1f}.",
            ]
            inval = [
                f"A close back above the EMA50 zone or above the entry stop {stop:.5g}.",
                "H4 trend state turns to TREND UP.",
            ]
        candle_time = h1["time"].iloc[i].to_pydatetime() if hasattr(h1["time"].iloc[i], "to_pydatetime") \
            else close_t.to_pydatetime()
        return _base(dict(
            symbol=symbol, market=market, direction=direction, strategy="A", timeframe="H1",
            candle_time=candle_time, entry=entry, stop=stop, tp1=tp1, tp2=tp2, atr=atr_v,
            reasons=reasons, invalidations=inval,
            meta={"h4_state": state, "rsi": rsi_now,
                  "pullback_low_rsi": float(win_rsi.min()),
                  "pullback_high_rsi": float(win_rsi.max())},
            expires_at=(h1_close + pd.Timedelta(hours=1)).to_pydatetime(),
            created_at=h1_close.to_pydatetime(),
        ))
    return None


def detect_breakout_retest(h1: pd.DataFrame, h4: pd.DataFrame, i: int, cfg: dict,
                           symbol: str, market: str) -> Signal | None:
    s = cfg["strategy"]["breakout_retest"]
    if not bool(s.get("enabled", True)):
        return None
    look = int(s["level_lookback"])
    window = int(s["retest_window"])
    if i < max(look + window + 2, 210):
        return None
    a = _arrays(h1)
    atr_v = float(a["atr"][i])
    if not np.isfinite(atr_v) or atr_v <= 0:
        return None
    close_ns, states = _h4_cache(h4)
    close_t = pd.Timestamp(int(a["time_ns"][i]), tz="UTC")
    h1_close = close_t + pd.Timedelta(hours=1)
    o, h, l, c = a["open"], a["high"], a["low"], a["close"]
    bull = c[i] > o[i]
    bear = c[i] < o[i]
    breakout_atr = float(s["breakout_atr"])
    tol_atr = float(s["retest_tol_atr"])
    cancel_atr = float(s["cancel_atr"])
    min_adx = float(s.get("min_adx", 0) or 0)
    if min_adx > 0 and float(a["adx"][i] or 0) < min_adx:
        return None
    require_trend = bool(s.get("require_h4_trend", False))
    state_now = (_state_for_ns(close_ns, states, int(a["time_ns"][i]) + 3_600_000_000_000)
                 if require_trend else "")
    j_start = max(i - window + 1, look)

    for direction in ("BUY", "SHORT"):
        if require_trend:
            if direction == "BUY" and state_now != "TREND UP":
                continue
            if direction == "SHORT" and state_now != "TREND DOWN":
                continue
        for j in range(j_start, i + 1):
            if direction == "BUY":
                level = float(h[j - look: j].max())
                if c[j] < level + breakout_atr * atr_v:
                    continue
            else:
                level = float(l[j - look: j].min())
                if c[j] > level - breakout_atr * atr_v:
                    continue
            state_j = _state_for_ns(close_ns, states,
                                    int(a["time_ns"][j]) + 3_600_000_000_000)
            if direction == "BUY" and state_j == "TREND DOWN":
                continue
            if direction == "SHORT" and state_j == "TREND UP":
                continue
            retest_low = None
            retest_high = None
            cancelled = False
            for k in range(j + 1, i + 1):
                if direction == "BUY":
                    if float(c[k]) < level - cancel_atr * atr_v:
                        cancelled = True
                        break
                    if float(l[k]) <= level + tol_atr * atr_v:
                        retest_low = float(l[k]) if retest_low is None \
                            else min(retest_low, float(l[k]))
                else:
                    if float(c[k]) > level + cancel_atr * atr_v:
                        cancelled = True
                        break
                    if float(h[k]) >= level - tol_atr * atr_v:
                        retest_high = float(h[k]) if retest_high is None \
                            else max(retest_high, float(h[k]))
            if cancelled or (retest_low is None and retest_high is None):
                continue
            if direction == "BUY":
                if not (bull and float(c[i]) > level and retest_low is not None):
                    continue
                stop = min(level - float(s["stop_level_atr"]) * atr_v,
                           retest_low - float(s["stop_retest_buffer_atr"]) * atr_v)
                entry = float(c[i])
                risk = entry - stop
                if risk <= 0:
                    continue
                tp1 = entry + float(s["tp1_r"]) * risk
                tp2 = entry + float(s["tp2_r"]) * risk
            else:
                if not (bear and float(c[i]) < level and retest_high is not None):
                    continue
                stop = max(level + float(s["stop_level_atr"]) * atr_v,
                           retest_high + float(s["stop_retest_buffer_atr"]) * atr_v)
                entry = float(c[i])
                risk = stop - entry
                if risk <= 0:
                    continue
                tp1 = entry - float(s["tp1_r"]) * risk
                tp2 = entry - float(s["tp2_r"]) * risk
            reasons = [
                f"{'Resistance' if direction == 'BUY' else 'Support'} level {level:.5g} was "
                f"taken from the {look} H1 candles before the breakout.",
                f"Breakout candle closed {'above' if direction == 'BUY' else 'below'} the level "
                f"by at least {breakout_atr} ATR.",
                f"The level was retested within {window} candles and price closed back "
                f"{'above' if direction == 'BUY' else 'below'} it.",
                "H4 was not trending against the trade.",
            ]
            inval = [
                f"A close back {'below' if direction == 'BUY' else 'above'} the level by "
                f"{cancel_atr} ATR cancels the setup.",
                f"The stop at {stop:.5g} would invalidate the idea.",
            ]
            return _base(dict(
                symbol=symbol, market=market, direction=direction, strategy="B", timeframe="H1",
                candle_time=close_t.to_pydatetime(), entry=entry, stop=stop, tp1=tp1, tp2=tp2,
                atr=atr_v, reasons=reasons, invalidations=inval, level=level,
                meta={"breakout_index": j, "h4_state": state_j},
                expires_at=(h1_close + pd.Timedelta(hours=1)).to_pydatetime(),
                created_at=h1_close.to_pydatetime(),
            ))
    return None


def detect_range_reversion(h1: pd.DataFrame, h4: pd.DataFrame, i: int, cfg: dict,
                           symbol: str, market: str) -> Signal | None:
    s = cfg["strategy"]["range_reversion"]
    if not bool(s.get("enabled", True)):
        return None
    if i < 210:
        return None
    a = _arrays(h1)
    atr_v = float(a["atr"][i])
    if not np.isfinite(atr_v) or atr_v <= 0:
        return None
    close_t = pd.Timestamp(int(a["time_ns"][i]), tz="UTC")
    h1_close = close_t + pd.Timedelta(hours=1)
    p = i - 1
    c = i
    adx_i = float(a["adx"][i]) if np.isfinite(a["adx"][i]) else 100.0
    if not (adx_i < 20):
        return None
    state = "RANGING"
    reasons_c = "H1 ADX is below 20, so the market is RANGING."
    rsi_low = float(s["rsi_low"])
    rsi_high = float(s["rsi_high"])
    min_reward = float(s["min_reward_r"])
    buffer = float(s["stop_atr_buffer"])

    for direction in ("BUY", "SHORT"):
        if direction == "BUY":
            if not (a["close"][p] < a["bb_low"][p] and a["rsi"][p] <= rsi_low):
                continue
            if not (a["close"][c] > a["bb_low"][c] and a["close"][c] < a["bb_up"][c]):
                continue
            entry = float(a["close"][c])
            stop = min(float(a["low"][p]), float(a["low"][c])) - buffer * atr_v
            target = float(a["bb_mid"][c])
            risk = entry - stop
            reward = target - entry
            if risk <= 0 or reward <= 0:
                continue
            if reward / risk < min_reward:
                continue
            reasons = [
                reasons_c,
                f"Previous H1 candle closed below the lower Bollinger Band with RSI "
                f"{float(a['rsi'][p]):.1f}.",
                f"This candle closed back inside the band at {entry:.5g}.",
                f"Target is the middle band at {target:.5g}, which is {reward / risk:.2f}R away.",
            ]
            inval = [f"A close below {stop:.5g} invalidates the range idea.",
                     "H1 ADX rising above 20 means the range is ending."]
            tp1, tp2 = target, None
        else:
            if not (a["close"][p] > a["bb_up"][p] and a["rsi"][p] >= rsi_high):
                continue
            if not (a["close"][c] < a["bb_up"][c] and a["close"][c] > a["bb_low"][c]):
                continue
            entry = float(a["close"][c])
            stop = max(float(a["high"][p]), float(a["high"][c])) + buffer * atr_v
            target = float(a["bb_mid"][c])
            risk = stop - entry
            reward = entry - target
            if risk <= 0 or reward <= 0:
                continue
            if reward / risk < min_reward:
                continue
            reasons = [
                reasons_c,
                f"Previous H1 candle closed above the upper Bollinger Band with RSI "
                f"{float(a['rsi'][p]):.1f}.",
                f"This candle closed back inside the band at {entry:.5g}.",
                f"Target is the middle band at {target:.5g}, which is {reward / risk:.2f}R away.",
            ]
            inval = [f"A close above {stop:.5g} invalidates the range idea.",
                     "H1 ADX rising above 20 means the range is ending."]
            tp1, tp2 = target, None
        return _base(dict(
            symbol=symbol, market=market, direction=direction, strategy="C", timeframe="H1",
            candle_time=close_t.to_pydatetime(), entry=entry, stop=stop, tp1=tp1, tp2=tp2,
            atr=atr_v, reasons=reasons, invalidations=inval,
            meta={"h4_state": state, "target_kind": "middle band"},
            expires_at=(h1_close + pd.Timedelta(hours=1)).to_pydatetime(),
            created_at=h1_close.to_pydatetime(),
        ))
    return None


def _daily_arrays(d1: pd.DataFrame) -> dict[str, Any]:
    """Daily close times and trend state, cached for fast lookups. No look-ahead."""
    cached = d1.attrs.get("_daily_np_v1")
    if cached is not None:
        return cached
    times = pd.to_datetime(d1["time"], utc=True) + pd.Timedelta(days=1)
    close = d1["close"].to_numpy(dtype=float)
    ema50 = d1["ema50"].to_numpy(dtype=float) if "ema50" in d1 else np.full(len(d1), np.nan)
    ema200 = d1["ema200"].to_numpy(dtype=float) if "ema200" in d1 else np.full(len(d1), np.nan)
    state = np.full(len(d1), "UNKNOWN", dtype=object)
    up = (close > ema200) & (ema50 > ema200)
    down = (close < ema200) & (ema50 < ema200)
    state[up] = "TREND UP"
    state[down] = "TREND DOWN"
    state[~(up | down)] = "NEUTRAL"
    state[np.isnan(close) | np.isnan(ema50) | np.isnan(ema200)] = "UNKNOWN"
    out = {"close_ns": times.astype("int64").to_numpy(), "state": state}
    d1.attrs["_daily_np_v1"] = out
    return out


def _daily_state_asof(d1: pd.DataFrame | None, h1_close_ns: int) -> str:
    if d1 is None or len(d1) == 0:
        return "UNKNOWN"
    a = _daily_arrays(d1)
    idx = int(np.searchsorted(a["close_ns"], h1_close_ns, side="right")) - 1
    if idx < 0:
        return "UNKNOWN"
    return str(a["state"][idx])


def detect_daily_trend(h1: pd.DataFrame, h4: pd.DataFrame, i: int, cfg: dict,
                       symbol: str, market: str, d1: pd.DataFrame | None = None) -> Signal | None:
    """Slow trend following: trade only with the daily EMA50/EMA200 trend.

    Entry is a fresh 20-candle H1 channel breakout in the daily trend direction.
    The stop is wide (2.5 ATR) and a 3 ATR trailing stop lets winners run.
    """
    s = cfg["strategy"].get("daily_trend") or {}
    if not bool(s.get("enabled", True)):
        return None
    look = int(s.get("entry_lookback", 20))
    if i < max(look + 2, 210) or d1 is None or len(d1) < 201:
        return None
    a = _arrays(h1)
    atr_v = float(a["atr"][i])
    if not np.isfinite(atr_v) or atr_v <= 0:
        return None
    close_ns = int(a["time_ns"][i]) + 3_600_000_000_000
    state = _daily_state_asof(d1, close_ns)
    if state not in {"TREND UP", "TREND DOWN"}:
        return None
    h, l, c = a["high"], a["low"], a["close"]
    high_prev = float(np.max(h[i - look:i]))
    high_prev2 = float(np.max(h[i - look - 1:i - 1]))
    low_prev = float(np.min(l[i - look:i]))
    low_prev2 = float(np.min(l[i - look - 1:i - 1]))
    close_t = pd.Timestamp(int(a["time_ns"][i]), tz="UTC")
    h1_close = close_t + pd.Timedelta(hours=1)
    stop_atr = float(s.get("stop_atr", 2.5))
    direction = None
    if state == "TREND UP" and c[i] > high_prev and c[i - 1] <= high_prev2:
        direction = "BUY"
    elif state == "TREND DOWN" and c[i] < low_prev and c[i - 1] >= low_prev2:
        direction = "SHORT"
    if direction is None:
        return None
    entry = float(c[i])
    if direction == "BUY":
        stop = entry - stop_atr * atr_v
        risk = entry - stop
        tp1 = entry + float(s.get("tp1_r", 3.0)) * risk
        tp2 = entry + float(s.get("tp2_r", 8.0)) * risk
        reasons = [
            "Daily trend is up: daily close is above EMA200 and EMA50 is above EMA200.",
            f"H1 closed above the previous {look}-candle high {high_prev:.5g} (fresh breakout).",
            f"Stop is {stop_atr} ATR below entry; a 3 ATR trailing stop lets the winner run.",
        ]
    else:
        stop = entry + stop_atr * atr_v
        risk = stop - entry
        tp1 = entry - float(s.get("tp1_r", 3.0)) * risk
        tp2 = entry - float(s.get("tp2_r", 8.0)) * risk
        reasons = [
            "Daily trend is down: daily close is below EMA200 and EMA50 is below EMA200.",
            f"H1 closed below the previous {look}-candle low {low_prev:.5g} (fresh breakout).",
            f"Stop is {stop_atr} ATR above entry; a 3 ATR trailing stop lets the winner run.",
        ]
    inval = [
        f"Stop at {stop:.5g} invalidates the idea.",
        "Daily trend turns neutral or reverses against the trade.",
    ]
    return _base(dict(
        symbol=symbol, market=market, direction=direction, strategy="D", timeframe="H1",
        candle_time=close_t.to_pydatetime(), entry=entry, stop=stop, tp1=tp1, tp2=tp2,
        atr=atr_v, reasons=reasons, invalidations=inval,
        meta={"daily_state": state, "h4_state": state, "breakout_high": high_prev,
              "breakout_low": low_prev},
        expires_at=(h1_close + pd.Timedelta(hours=1)).to_pydatetime(),
        created_at=h1_close.to_pydatetime(),
    ))


def detect_all(h1: pd.DataFrame, h4: pd.DataFrame, i: int, cfg: dict,
               symbol: str, market: str, d1: pd.DataFrame | None = None) -> list[Signal]:
    _h4_cache(h4)
    out = []
    for fn in (detect_trend_pullback, detect_breakout_retest, detect_range_reversion):
        sig = fn(h1, h4, i, cfg, symbol, market)
        if sig is not None:
            out.append(sig)
    sig = detect_daily_trend(h1, h4, i, cfg, symbol, market, d1)
    if sig is not None:
        out.append(sig)
    return out
