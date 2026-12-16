"""Indicators and market structure. Pure pandas, no look-ahead.

Every indicator at position i uses only candles 0..i. Swing points become
usable only after `wing` candles confirm them.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

OHLC = ["open", "high", "low", "close", "volume"]


def ema(series: pd.Series, period: int) -> pd.Series:
    return series.ewm(span=period, adjust=False, min_periods=period).mean()


def rsi(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    rs = gain / loss.replace(0, np.nan)
    out = 100 - (100 / (1 + rs))
    out = out.where(loss != 0, 100.0)
    out = out.where(gain != 0, 0.0)
    return out


def macd(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9):
    line = ema(close, fast) - ema(close, slow)
    sig = line.ewm(span=signal, adjust=False, min_periods=signal).mean()
    hist = line - sig
    return line, sig, hist


def true_range(df: pd.DataFrame) -> pd.Series:
    prev_close = df["close"].shift(1)
    return pd.concat([
        df["high"] - df["low"],
        (df["high"] - prev_close).abs(),
        (df["low"] - prev_close).abs(),
    ], axis=1).max(axis=1)


def atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    """Wilder ATR."""
    return true_range(df).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()


def adx(df: pd.DataFrame, period: int = 14) -> pd.Series:
    """Wilder ADX."""
    up = df["high"].diff()
    down = -df["low"].diff()
    plus_dm = pd.Series(np.where((up > down) & (up > 0), up, 0.0), index=df.index)
    minus_dm = pd.Series(np.where((down > up) & (down > 0), down, 0.0), index=df.index)
    tr = true_range(df)
    atr_w = tr.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    plus_di = 100 * plus_dm.ewm(alpha=1 / period, adjust=False, min_periods=period).mean() / atr_w
    minus_di = 100 * minus_dm.ewm(alpha=1 / period, adjust=False, min_periods=period).mean() / atr_w
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)
    return dx.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()


def bollinger(close: pd.Series, period: int = 20, std: float = 2.0):
    mid = close.rolling(period, min_periods=period).mean()
    sd = close.rolling(period, min_periods=period).std(ddof=0)
    return mid, mid + std * sd, mid - std * sd


def session_vwap(df: pd.DataFrame, session_start_utc_hour: int = 0) -> pd.Series:
    """VWAP that resets each UTC day. Only meaningful where volume is real."""
    if "volume" not in df:
        return pd.Series(np.nan, index=df.index)
    times = pd.to_datetime(df["time"], utc=True)
    day = times.dt.floor("D")
    tp = (df["high"] + df["low"] + df["close"]) / 3
    pv = tp * df["volume"]
    cum_pv = pv.groupby(day).cumsum()
    cum_v = df["volume"].groupby(day).cumsum()
    return cum_pv / cum_v.replace(0, np.nan)


def swing_points(df: pd.DataFrame, wing: int = 2) -> tuple[pd.Series, pd.Series]:
    """Confirmed swing highs/lows. NaN until `wing` candles on both sides closed."""
    highs = df["high"].to_numpy()
    lows = df["low"].to_numpy()
    n = len(df)
    sh = np.full(n, np.nan)
    sl = np.full(n, np.nan)
    for i in range(wing, n - wing):
        win_h = highs[i - wing: i + wing + 1]
        win_l = lows[i - wing: i + wing + 1]
        if highs[i] == win_h.max() and (win_h == highs[i]).sum() == 1:
            sh[i + wing] = highs[i]
        if lows[i] == win_l.min() and (win_l == lows[i]).sum() == 1:
            sl[i + wing] = lows[i]
    return pd.Series(sh, index=df.index), pd.Series(sl, index=df.index)


def sma(series: pd.Series, period: int = 20) -> pd.Series:
    return series.rolling(period, min_periods=period).mean()


def wma(series: pd.Series, period: int = 20) -> pd.Series:
    """Weighted moving average: the newest candle has weight `period`."""
    weights = np.arange(1, period + 1, dtype=float)
    return series.rolling(period, min_periods=period).apply(
        lambda x: float(np.dot(x, weights) / weights.sum()), raw=True)


def stochastic(df: pd.DataFrame, k_period: int = 14, d_period: int = 3):
    """Stochastic oscillator: %K 0-100 and its simple moving average %D."""
    lowest = df["low"].rolling(k_period, min_periods=k_period).min()
    highest = df["high"].rolling(k_period, min_periods=k_period).max()
    rng = (highest - lowest).replace(0, np.nan)
    k = 100 * (df["close"] - lowest) / rng
    d = k.rolling(d_period, min_periods=d_period).mean()
    return k, d


def williams_r(df: pd.DataFrame, period: int = 14) -> pd.Series:
    """Williams %R: -100 (oversold) to 0 (overbought)."""
    highest = df["high"].rolling(period, min_periods=period).max()
    lowest = df["low"].rolling(period, min_periods=period).min()
    rng = (highest - lowest).replace(0, np.nan)
    return -100 * (highest - df["close"]) / rng


def cci(df: pd.DataFrame, period: int = 20) -> pd.Series:
    """Commodity Channel Index from the typical price."""
    tp = (df["high"] + df["low"] + df["close"]) / 3
    mean = tp.rolling(period, min_periods=period).mean()
    dev = tp.rolling(period, min_periods=period).apply(
        lambda x: float(np.abs(x - x.mean()).mean()), raw=True)
    return (tp - mean) / (0.015 * dev.replace(0, np.nan))


def roc(close: pd.Series, period: int = 12) -> pd.Series:
    """Rate of change in percent."""
    return (close / close.shift(period) - 1) * 100


def momentum(close: pd.Series, period: int = 12) -> pd.Series:
    return close - close.shift(period)


def obv(df: pd.DataFrame) -> pd.Series:
    """On-balance volume: adds volume on up closes, subtracts it on down closes."""
    direction = np.sign(df["close"].diff()).fillna(0.0)
    return (direction * df["volume"].fillna(0.0)).cumsum()


def donchian(df: pd.DataFrame, period: int = 20):
    """Donchian channel: highest high, middle line and lowest low."""
    upper = df["high"].rolling(period, min_periods=period).max()
    lower = df["low"].rolling(period, min_periods=period).min()
    return upper, (upper + lower) / 2, lower


def keltner(df: pd.DataFrame, period: int = 20, atr_period: int = 14, mult: float = 2.0):
    """Keltner channel: EMA(20) plus and minus 2 ATR."""
    mid = ema(df["close"], period)
    band = mult * atr(df, atr_period)
    return mid + band, mid, mid - band


def enrich(df: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """Add all standard indicator columns. Input must be closed candles only."""
    if df is None or df.empty:
        return df
    out = df.copy()
    for p in cfg.get("ema_periods", [20, 50, 200]):
        out[f"ema{p}"] = ema(out["close"], p)
    out["rsi"] = rsi(out["close"], int(cfg.get("rsi_period", 14)))
    fast, slow, sig = cfg.get("macd", [12, 26, 9])
    out["macd"], out["macd_signal"], out["macd_hist"] = macd(out["close"], fast, slow, sig)
    out["atr"] = atr(out, int(cfg.get("atr_period", 14)))
    out["adx"] = adx(out, int(cfg.get("adx_period", 14)))
    mid, up, low = bollinger(out["close"], int(cfg.get("bb_period", 20)), float(cfg.get("bb_std", 2.0)))
    out["bb_mid"], out["bb_up"], out["bb_low"] = mid, up, low
    sh, sl = swing_points(out, int(cfg.get("swing_wing", 2)))
    out["swing_high"], out["swing_low"] = sh, sl
    # Indicator set modelled on the backtrader library. Chart and research only:
    # none of these change the strategies or the validation gate.
    out["sma20"] = sma(out["close"], 20)
    out["sma50"] = sma(out["close"], 50)
    out["wma20"] = wma(out["close"], 20)
    out["stoch_k"], out["stoch_d"] = stochastic(out)
    out["williams_r"] = williams_r(out)
    out["cci"] = cci(out)
    out["roc"] = roc(out["close"])
    out["mom"] = momentum(out["close"])
    out["obv"] = obv(out)
    out["donchian_up"], out["donchian_mid"], out["donchian_low"] = donchian(out)
    out["kc_up"], out["kc_mid"], out["kc_low"] = keltner(out)
    return out


from collections import OrderedDict

_ENRICH_CACHE: "OrderedDict[tuple, pd.DataFrame]" = OrderedDict()


def enrich_cached(df: pd.DataFrame, cfg: dict, max_entries: int = 8) -> pd.DataFrame:
    """Cache enriched indicators for the same closed-candle frame (backtest speed)."""
    if df is None or df.empty:
        return df
    try:
        import json

        cols = [c for c in ("open", "high", "low", "close", "volume") if c in df]
        digest = int(pd.util.hash_pandas_object(df[cols], index=False).sum())
        key = (
            len(df), int(pd.Timestamp(df["time"].iloc[0]).value),
            int(pd.Timestamp(df["time"].iloc[-1]).value), digest,
            json.dumps(cfg, sort_keys=True, default=str),
        )
    except Exception:  # noqa: BLE001
        return enrich(df, cfg)
    if key in _ENRICH_CACHE:
        _ENRICH_CACHE.move_to_end(key)
        return _ENRICH_CACHE[key].copy()
    out = enrich(df, cfg)
    _ENRICH_CACHE[key] = out
    while len(_ENRICH_CACHE) > max_entries:
        _ENRICH_CACHE.popitem(last=False)
    return out.copy()


def market_state(h4: pd.DataFrame, h1: pd.DataFrame, cfg: dict) -> dict:
    """TREND UP / TREND DOWN / RANGING / MIXED with volatility flags."""
    if h4 is None or h1 is None or len(h4) < 3 or len(h1) < 3:
        return {"state": "UNKNOWN", "reason": "Not enough closed candles yet"}
    last4 = h4.iloc[-1]
    last1 = h1.iloc[-1]
    trend_up = (
        last4["close"] > last4.get("ema200", np.nan)
        and last4.get("ema50", np.nan) > last4.get("ema200", np.nan)
        and last4.get("adx", 0) >= 20
    )
    trend_down = (
        last4["close"] < last4.get("ema200", np.nan)
        and last4.get("ema50", np.nan) < last4.get("ema200", np.nan)
        and last4.get("adx", 0) >= 20
    )
    ranging = last1.get("adx", 100) < 20
    if trend_up:
        state = "TREND UP"
        reason = (f"H4 close {last4['close']:.5g} is above EMA200 {last4['ema200']:.5g}, "
                  f"EMA50 is above EMA200, and H4 ADX {last4['adx']:.1f} is at least 20.")
    elif trend_down:
        state = "TREND DOWN"
        reason = (f"H4 close {last4['close']:.5g} is below EMA200 {last4['ema200']:.5g}, "
                  f"EMA50 is below EMA200, and H4 ADX {last4['adx']:.1f} is at least 20.")
    elif ranging:
        state = "RANGING"
        reason = f"H1 ADX {last1['adx']:.1f} is below 20, so there is no strong trend on H1."
    else:
        state = "MIXED"
        reason = "No trend definition is met: H4 trend and H1 ADX disagree."

    flags: list[str] = []
    atr_series = h1["atr"].dropna()
    if len(atr_series) >= 20:
        median = atr_series.rolling(min(len(atr_series), int(cfg.get("vol_median_len", 100)))).median().iloc[-1]
        current = atr_series.iloc[-1]
        if median and median > 0:
            ratio = current / median
            if ratio > float(cfg.get("vol_high_mult", 1.5)):
                flags.append(f"VOLATILE (H1 ATR is {ratio:.2f}x its median)")
            elif ratio < float(cfg.get("vol_low_mult", 0.7)):
                flags.append(f"QUIET (H1 ATR is {ratio:.2f}x its median)")
    return {
        "state": state,
        "reason": reason,
        "flags": flags,
        "h4_adx": float(last4.get("adx", np.nan)) if pd.notna(last4.get("adx")) else None,
        "h1_adx": float(last1.get("adx", np.nan)) if pd.notna(last1.get("adx")) else None,
        "h4_close": float(last4["close"]),
        "ema200_h4": _f(last4.get("ema200")),
        "ema50_h4": _f(last4.get("ema50")),
    }


def add_market_states(h1: pd.DataFrame, h4: pd.DataFrame, cfg: dict | None = None) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Per-bar states without look-ahead.

    H4 bars get TREND UP / TREND DOWN / MIXED from that bar's own values.
    H1 bars get the state of the last H4 bar that closed before the H1 close,
    overridden to RANGING when H1 ADX is below 20.
    """
    h4 = h4.copy()
    up = (h4["close"] > h4.get("ema200")) & (h4.get("ema50") > h4.get("ema200")) & (h4.get("adx") >= 20)
    down = (h4["close"] < h4.get("ema200")) & (h4.get("ema50") < h4.get("ema200")) & (h4.get("adx") >= 20)
    h4["state"] = np.select([up, down], ["TREND UP", "TREND DOWN"], default="MIXED")

    h1 = h1.copy()
    h4_times = pd.to_datetime(h4["time"], utc=True)
    h1_times = pd.to_datetime(h1["time"], utc=True)
    idx = np.searchsorted(h4_times.to_numpy(), (h1_times + pd.Timedelta(hours=1)).to_numpy(), side="right") - 1
    states = np.where(idx >= 0, h4["state"].to_numpy()[np.clip(idx, 0, None)], "MIXED")
    h1["h4_state"] = states
    h1["state"] = np.where(h1["adx"] < 20, "RANGING", h1["h4_state"])
    return h1, h4


def _f(value) -> float | None:
    try:
        return float(value) if pd.notna(value) else None
    except (TypeError, ValueError):
        return None


def bias(df: pd.DataFrame, atr_value: float | None = None) -> dict:
    """Bias on one timeframe from close vs EMA200 and EMA20 vs EMA50."""
    if df is None or len(df) < 2:
        return {"bias": "UNKNOWN", "reason": "No data"}
    last = df.iloc[-1]
    close = float(last["close"])
    ema200 = _f(last.get("ema200"))
    ema50 = _f(last.get("ema50"))
    ema20 = _f(last.get("ema20"))
    if ema200 is None or ema50 is None or ema20 is None:
        return {"bias": "UNKNOWN", "reason": "EMA warm-up not finished"}
    distance_atr = (close - ema200) / atr_value if atr_value and atr_value > 0 else None
    if close > ema200 and ema20 > ema50:
        label = "Bullish"
        reason = f"Close {close:.5g} is above EMA200 {ema200:.5g} and EMA20 is above EMA50."
    elif close < ema200 and ema20 < ema50:
        label = "Bearish"
        reason = f"Close {close:.5g} is below EMA200 {ema200:.5g} and EMA20 is below EMA50."
    else:
        label = "Neutral"
        reason = (f"Close {close:.5g} is on the other side of EMA200 {ema200:.5g} "
                  f"from EMA20 vs EMA50, so the picture is mixed.")
    return {"bias": label, "reason": reason, "distance_atr": distance_atr,
            "close": close, "ema200": ema200, "ema50": ema50, "ema20": ema20}


def support_resistance(df: pd.DataFrame, atr_value: float, cluster_atr: float = 0.5,
                       max_zones: int = 6) -> list[dict]:
    """Cluster confirmed swing highs/lows into zones. Uses only confirmed swings."""
    highs = df["swing_high"].dropna().to_numpy()
    lows = df["swing_low"].dropna().to_numpy()
    points = [(float(x), "high") for x in highs] + [(float(x), "low") for x in lows]
    if not points or not atr_value or atr_value <= 0:
        return []
    points.sort(key=lambda p: p[0])
    zones: list[list] = []
    tol = cluster_atr * atr_value
    for price, kind in points:
        if zones and price - zones[-1][-1][0] <= tol:
            zones[-1].append((price, kind))
        else:
            zones.append([(price, kind)])
    result = []
    for group in zones:
        prices = [p for p, _ in group]
        result.append({
            "low": min(prices),
            "high": max(prices),
            "mid": sum(prices) / len(prices),
            "touches": len(prices),
            "kinds": sorted({k for _, k in group}),
        })
    result.sort(key=lambda z: z["touches"], reverse=True)
    return result[:max_zones]


def previous_extremes(h1: pd.DataFrame, last_closed_time: pd.Timestamp) -> dict:
    """Previous completed day and week high/low, computed in UTC."""
    if h1 is None or h1.empty:
        return {}
    times = pd.to_datetime(h1["time"], utc=True)
    day = times.dt.floor("D")
    week = times.dt.to_period("W-SUN").dt.start_time.dt.tz_localize("UTC")
    current_day = pd.Timestamp(last_closed_time).tz_convert("UTC").floor("D")
    prev_day_mask = day < current_day
    current_week = pd.Timestamp(last_closed_time).tz_convert("UTC").to_period("W-SUN").start_time.tz_localize("UTC")
    prev_week_mask = week < current_week
    out: dict = {}

    def pack(mask, prefix):
        sub = h1[mask]
        if sub.empty:
            return
        day_last = day[mask].iloc[-1]
        sub_day = h1[mask & (day == day_last)]
        out[f"{prefix}_high"] = float(sub_day["high"].max())
        out[f"{prefix}_low"] = float(sub_day["low"].min())

    pack(prev_day_mask, "prev_day")
    pack(prev_week_mask, "prev_week")
    return out


def session_ranges(h1: pd.DataFrame, session_windows: dict[str, tuple[int, int]]) -> dict:
    """Today's Asia/London/New York ranges from closed H1 candles."""
    if h1 is None or h1.empty:
        return {}
    times = pd.to_datetime(h1["time"], utc=True)
    today = pd.Timestamp.utcnow().tz_convert("UTC").floor("D")
    out: dict = {}
    for name, (start, end) in session_windows.items():
        hours = times.dt.hour
        if start < end:
            mask = (times.dt.floor("D") == today) & (hours >= start) & (hours < end)
        else:
            mask = ((times.dt.floor("D") == today) & (hours >= start)) | \
                   ((times.dt.floor("D") == today - pd.Timedelta(days=1)) & (hours < end))
        sub = h1[mask]
        if sub.empty:
            out[name] = {"available": False}
            continue
        out[name] = {
            "available": True,
            "high": float(sub["high"].max()),
            "low": float(sub["low"].min()),
            "range": float(sub["high"].max() - sub["low"].min()),
        }
    return out


def daily_returns(df: pd.DataFrame, days: int = 30) -> pd.Series:
    """Close-to-close daily returns from any intraday or daily series."""
    if df is None or df.empty:
        return pd.Series(dtype=float)
    s = df.copy()
    s["time"] = pd.to_datetime(s["time"], utc=True)
    daily = s.set_index("time")["close"].resample("1D").last().dropna()
    rets = daily.pct_change().dropna()
    cutoff = rets.index.max() - pd.Timedelta(days=days)
    return rets[rets.index > cutoff]
