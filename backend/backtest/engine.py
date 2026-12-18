"""Event-driven backtester. Same strategy functions as live. Next-price fills.

Execution options follow the backtrader model: order types (Market, Limit, Stop),
a trailing stop (StopTrail), sizers (risk percent, fixed lots) and commission
schemes (per lot, percent of trade value, fixed per trade). Defaults are the
original behaviour, so the validation gate is unchanged.

Stop and target in one candle: the stop is assumed first unless M5 data is
supplied, in which case the lower timeframe decides.
"""
from __future__ import annotations

import copy
import time
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, ROUND_FLOOR
from typing import Any

import numpy as np
import pandas as pd

from backend.config import AppConfig, SymbolSpec, strategy_settings_hash
from backend.indicators import add_market_states, enrich, enrich_cached
from backend.risk.profiles import FirmProfile
from backend.risk.sizing import loss_per_lot, position_size, tick_value
from backend.sessions import in_session
from backend.strategies.core import (detect_all, filter_enabled_signals, Signal,
                                     STRATEGY_NAMES)
from backend.backtest.metrics import (Stats, Trade, bootstrap_mean_ci, compute_stats,
                                      is_end_of_data)
from backend.timeutil import now_utc

class _Bar:
    """Lightweight candle row. Avoids pandas row deep-copy on every managed bar."""

    __slots__ = ("time_ns", "open", "high", "low", "close")

    def __init__(self, time_ns: int, open_: float, high: float, low: float, close: float) -> None:
        self.time_ns = int(time_ns)
        self.open = float(open_)
        self.high = float(high)
        self.low = float(low)
        self.close = float(close)

    @property
    def time(self) -> pd.Timestamp:
        return pd.Timestamp(self.time_ns, tz="UTC")

    def __getitem__(self, key: str):
        if key == "time":
            return self.time
        return getattr(self, key)


SIZERS = {"risk_pct", "fixed_lots"}
ENTRY_ORDERS = {"market", "limit", "stop"}
COMMISSION_MODES = {"per_lot", "percent", "fixed"}
STRATEGIES = {"ALL", "A", "B", "C", "D", "AB"}


def _segment_stats(trades: list[Trade], resamples: int) -> dict:
    """Stats for one D segment, excluding end-of-data trades, with 95% range."""
    clean = [t for t in trades if not is_end_of_data(t)]
    out = compute_stats(clean).to_dict()
    out["bootstrap"] = bootstrap_mean_ci([t.r_multiple for t in clean], resamples=resamples)
    out["excluded_end_of_data"] = len(trades) - len(clean)
    return out


def d_holdout_split(trades: list[Trade], first_bar: Any, last_bar: Any,
                    resamples: int = 5000, years: float = 2.0,
                    in_sample_fraction: float = 0.7) -> dict:
    """Split strategy D trades into in-sample, out-of-sample and a 2-year holdout.

    The holdout is the most recent ``years`` of data and is never used for tuning.
    When the stored history is too short to keep a separate holdout, the split
    reports that clearly instead of quietly shrinking the holdout.
    """
    first = pd.Timestamp(first_bar)
    last = pd.Timestamp(last_bar)
    if first.tzinfo is None:
        first = first.tz_localize("UTC")
    if last.tzinfo is None:
        last = last.tz_localize("UTC")
    d_trades = [t for t in trades if getattr(t, "strategy", None) == "D"]
    span_days = max(0.0, (last - first).total_seconds() / 86400.0)
    years_label = int(round(years))
    holdout_available = span_days >= years * 2 * 365.25
    if not holdout_available:
        split_time = first + (last - first) * float(in_sample_fraction)
        is_trades = [t for t in d_trades if t.entry_time < split_time.to_pydatetime()]
        oos_trades = [t for t in d_trades if t.entry_time >= split_time.to_pydatetime()]
        hold_trades: list[Trade] = []
        oos_start = split_time
        holdout_start = None
        reason = (f"Stored history is {span_days / 365.25:.1f} years; a {years_label}-year "
                  "holdout would leave no in-sample/out-of-sample window.")
    else:
        if abs(years - years_label) < 1e-9:
            holdout_ts = last - pd.DateOffset(years=years_label)
        else:
            holdout_ts = last - pd.Timedelta(days=years * 365.25)
        pre_span = holdout_ts - first
        oos_ts = first + pre_span * float(in_sample_fraction)
        holdout_start = holdout_ts.to_pydatetime()
        oos_start = oos_ts
        is_trades = [t for t in d_trades if t.entry_time < oos_ts.to_pydatetime()]
        oos_trades = [t for t in d_trades
                      if oos_ts.to_pydatetime() <= t.entry_time < holdout_start]
        hold_trades = [t for t in d_trades if t.entry_time >= holdout_start]
        reason = (f"The most recent {years_label} years are reserved as the holdout and "
                  "are not used for tuning.")
    return {
        "strategy": "D", "available": bool(holdout_available), "reason": reason,
        "holdout_years": years,
        "holdout_start": holdout_start.isoformat() if holdout_start else None,
        "out_of_sample_start": oos_start.isoformat() if oos_start is not None else None,
        "first_bar": first.isoformat(), "last_bar": last.isoformat(),
        "trades_total": len(d_trades),
        "excluded_end_of_data": sum(1 for t in d_trades if is_end_of_data(t)),
        "in_sample": _segment_stats(is_trades, resamples),
        "out_of_sample": _segment_stats(oos_trades, resamples),
        "holdout": _segment_stats(hold_trades, resamples),
    }


def stress_survival(before: dict | None, after: dict | None,
                    min_profit_factor: float = 1.2) -> bool:
    """True when strategy D still has positive edge after costs x stress."""
    if not isinstance(after, dict):
        return False
    trades = after.get("trades") or 0
    exp = after.get("expectancy_r")
    pf = after.get("profit_factor")
    boot_low = (after.get("bootstrap") or {}).get("low")
    return bool(
        trades > 0
        and isinstance(exp, (int, float)) and exp > 0
        and isinstance(pf, (int, float)) and pf >= min_profit_factor
        and isinstance(boot_low, (int, float)) and boot_low > 0
    )


def resolve_options(raw: dict | None, cfg: AppConfig, profile: FirmProfile,
                    spec: SymbolSpec) -> dict:
    """Validate and fill in execution options. Defaults come from symbols.yaml."""
    if isinstance(spec, str):
        market = spec
        match = next((s for s in cfg.symbols.values() if s.market == market), None)
        spec_obj = match
    else:
        market = spec.market
        spec_obj = spec
    raw = dict(raw or {})
    default_mode = getattr(spec_obj, "commission_mode", "per_lot")
    if default_mode not in COMMISSION_MODES:
        default_mode = "per_lot"
    default_value = getattr(spec_obj, "commission_value", None)
    if default_value is None:
        default_value = profile.commission_for(market)

    def num(key: str, default: float) -> float:
        value = raw.get(key)
        if value in (None, ""):
            return float(default)
        try:
            return float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Option {key} must be a number") from exc

    def text(key: str, default: str, allowed: set[str]) -> str:
        value = str(raw.get(key, default) or default).strip().lower()
        if value not in allowed:
            raise ValueError(f"Option {key} must be one of: {', '.join(sorted(allowed))}")
        return value

    opts = {
        "sizer": text("sizer", "risk_pct", SIZERS),
        "risk_pct": num("risk_pct", float(cfg.risk["risk_pct_per_trade"])),
        "fixed_lots": num("fixed_lots", 0.0),
        "entry_order": text("entry_order", "market", ENTRY_ORDERS),
        "entry_expiry": int(num("entry_expiry", 3)),
        "trail_atr": num("trail_atr", 0.0),
        "commission_mode": text("commission_mode", default_mode, COMMISSION_MODES),
        "commission_value": num("commission_value", default_value),
    }
    if opts["risk_pct"] <= 0 or opts["risk_pct"] > 10:
        raise ValueError("Option risk_pct must be above 0 and at most 10")
    if opts["sizer"] == "fixed_lots" and opts["fixed_lots"] <= 0:
        raise ValueError("Option fixed_lots must be above 0 for the fixed_lots sizer")
    if not 1 <= opts["entry_expiry"] <= 50:
        raise ValueError("Option entry_expiry must be between 1 and 50 candles")
    if opts["trail_atr"] < 0 or opts["trail_atr"] > 10:
        raise ValueError("Option trail_atr must be between 0 (off) and 10")
    if opts["commission_value"] < 0:
        raise ValueError("Option commission_value cannot be negative")
    return opts


@dataclass
class BacktestResult:
    symbol: str
    strategy: str
    trades: list[Trade]
    stats: Stats
    in_sample: dict = field(default_factory=dict)
    out_of_sample: dict = field(default_factory=dict)
    validation: dict = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    equity_start: float = 100_000.0
    options: dict = field(default_factory=dict)
    custom_options: bool = False
    study_only: bool = False
    evidence: dict = field(default_factory=dict)
    d_holdout: dict = field(default_factory=dict)
    stress: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "symbol": self.symbol,
            "strategy": self.strategy,
            "trades": [t.to_dict() for t in self.trades],
            "stats": self.stats.to_dict(),
            "in_sample": self.in_sample,
            "out_of_sample": self.out_of_sample,
            "validation": self.validation,
            "notes": self.notes,
            "equity_start": self.equity_start,
            "options": self.options,
            "custom_options": self.custom_options,
            "study_only": self.study_only,
            "evidence": self.evidence,
            "d_holdout": self.d_holdout,
            "stress": self.stress,
        }


class Backtester:
    def __init__(self, cfg: AppConfig, spec: SymbolSpec, profile: FirmProfile,
                 risk_pct: float | None = None, commission_per_lot: float | None = None,
                 spread_ticks: int | None = None, slippage_ticks: int | None = None,
                 equity_start: float = 100_000.0, options: dict | None = None,
                 strategy: str = "ALL", rate_frame: pd.DataFrame | None = None,
                 strategy_overrides: dict | None = None,
                 cost_multiplier: float = 1.0) -> None:
        self.cfg = cfg
        self.spec = spec
        self.profile = profile
        self.strategy = str(strategy or "ALL").strip().upper()
        if self.strategy not in STRATEGIES:
            raise ValueError("Strategy must be ALL, A, B, C or AB")
        # Study-only strategy parameter overrides (used by the research runner).
        self.strategy_overrides = dict(strategy_overrides or {})
        self._strategy_cfg = copy.deepcopy(cfg.raw)
        if self.strategy_overrides:
            strategy_section = self._strategy_cfg.setdefault("strategy", {})
            for section, values in self.strategy_overrides.items():
                if isinstance(values, dict):
                    strategy_section.setdefault(section, {}).update(values)
        self.cost_multiplier = float(cost_multiplier)
        if self.cost_multiplier <= 0:
            raise ValueError("cost_multiplier must be above 0")
        self.study_only_cost = abs(self.cost_multiplier - 1.0) > 1e-9
        self._rate_times: np.ndarray | None = None
        self._rates: np.ndarray | None = None
        if rate_frame is not None and not rate_frame.empty and "rate" in rate_frame:
            frame = rate_frame.copy()
            frame["time"] = pd.to_datetime(frame["time"], utc=True)
            frame = frame.sort_values("time").dropna(subset=["rate"])
            if not frame.empty:
                self._rate_times = frame["time"].astype("int64").to_numpy()
                self._rates = frame["rate"].astype(float).to_numpy()
        raw = dict(options or {})
        self.options = resolve_options(raw, cfg, profile, spec)
        if risk_pct is not None and "risk_pct" not in raw:
            self.options["risk_pct"] = float(risk_pct)
            self.options["sizer"] = "risk_pct"
        if commission_per_lot is not None and "commission_value" not in raw:
            self.options["commission_mode"] = "per_lot"
            self.options["commission_value"] = float(commission_per_lot)
        self.default_options = self.options == resolve_options({}, cfg, profile, spec)
        self.risk_pct = float(self.options["risk_pct"])
        bt = cfg.backtest
        self.commission = float(self.options["commission_value"])
        if spread_ticks is None:
            self.spread_ticks = int(getattr(self.spec, "spread_ticks", bt.get("default_spread_ticks", 2)))
        else:
            self.spread_ticks = int(spread_ticks)
        if slippage_ticks is None:
            self.slippage_ticks = int(getattr(self.spec, "slippage_ticks", bt.get("slippage_ticks", 1)))
        else:
            self.slippage_ticks = int(slippage_ticks)
        self.equity_start = equity_start
        self.equity = equity_start
        self.progress_cb = None

    # -- costs and sizing -----------------------------------------------------
    def _rate_at(self, when: datetime | pd.Timestamp) -> float | None:
        """USD conversion rate for a cross-quoted symbol at a point in time."""
        if self._rate_times is None or self._rates is None or len(self._rate_times) == 0:
            return None
        stamp = pd.Timestamp(when)
        stamp = stamp.tz_localize("UTC") if stamp.tzinfo is None else stamp.tz_convert("UTC")
        pos = int(np.searchsorted(self._rate_times, int(stamp.value), side="right")) - 1
        if pos < 0:
            pos = 0
        return float(self._rates[pos])

    def _conversion_factor(self, price: float, rate: float | None) -> float:
        """Account-currency value of one price unit, per one unit of quote.

        Base-quoted symbols keep 1. Quote-quoted symbols (USDJPY, USDCAD, USDCHF)
        divide by the price. Cross-quoted symbols (EURJPY, GBPJPY, GER40) divide by
        the supplied USD rate, or fall back to the symbol price if none is given.
        """
        tv = float(tick_value(self.spec, price, rate))
        base = float(self.spec.contract_size) * float(self.spec.tick_size)
        return tv / base if base else 1.0

    def _fee(self, lots: float, price: float, rate: float | None = None) -> float:
        mode = self.options["commission_mode"]
        value = float(self.options["commission_value"]) * self.cost_multiplier
        if mode == "per_lot":
            return value * lots
        if mode == "percent":
            factor = self._conversion_factor(price, rate)
            return value / 100.0 * price * lots * self.spec.contract_size * factor
        return value  # fixed amount per closed trade

    def _fee_per_lot(self, price: float, rate: float | None = None) -> float:
        mode = self.options["commission_mode"]
        value = float(self.options["commission_value"]) * self.cost_multiplier
        if mode == "per_lot":
            return value
        if mode == "percent":
            factor = self._conversion_factor(price, rate)
            return value / 100.0 * price * self.spec.contract_size * factor
        base = float(self.options["fixed_lots"] or 1.0)
        return value / base if base > 0 else 0.0

    def _size(self, entry: float, stop: float, when: datetime | None = None) -> tuple[float, float] | None:
        rate = (self._rate_at(when) if when is not None else None) \
            if self.spec.tick_value_mode == "cross" else None
        fee_per_lot = self._fee_per_lot(entry, rate)
        if self.options["sizer"] == "fixed_lots":
            step = Decimal(str(self.spec.lot_step))
            raw = Decimal(str(self.options["fixed_lots"]))
            steps = (raw / step).to_integral_value(rounding=ROUND_FLOOR)
            lots_d = steps * step
            if lots_d < Decimal(str(self.spec.min_lot)):
                return None
            lots = float(lots_d)
            slip_ticks = self.slippage_ticks * self.cost_multiplier
            if rate is not None:
                per_lot = float(loss_per_lot(self.spec, abs(entry - stop), entry,
                                             fee_per_lot, slip_ticks, rate))
            else:
                per_lot = float(loss_per_lot(self.spec, abs(entry - stop), entry,
                                             fee_per_lot, slip_ticks))
            return lots, lots * per_lot
        risk_cash = self.equity_start * (self.risk_pct / 100.0)
        slip_ticks = self.slippage_ticks * self.cost_multiplier
        if rate is not None:
            size = position_size(self.spec, risk_cash, entry, stop, fee_per_lot,
                                 slip_ticks, rate)
        else:
            size = position_size(self.spec, risk_cash, entry, stop, fee_per_lot,
                                 slip_ticks)
        if size.below_min_lot:
            return None
        return float(size.lots), float(size.actual_risk)

    # -- main loop ------------------------------------------------------------
    def run(self, h1_raw: pd.DataFrame, h4_raw: pd.DataFrame | None = None,
            m5: pd.DataFrame | None = None, progress_cb=None) -> BacktestResult:
        started = time.perf_counter()
        self.progress_cb = progress_cb
        notes: list[str] = [
            "Same strategy code as live analysis.",
            "Historical high-impact news data is not stored, so the news filter could not be applied in this backtest.",
            "When stop and target fall in one candle, the stop is assumed first unless M5 data is supplied.",
            self._options_note(),
        ]
        study_only = ((not self.default_options) or self.strategy != "ALL"
                      or bool(self.strategy_overrides) or self.study_only_cost)
        if not self.default_options:
            notes.append("Custom execution options are used. This run does not update the VALIDATED gate.")
        if self.study_only_cost:
            notes.append(f"Cost stress run: spread, slippage and commission x{self.cost_multiplier:g}. "
                         "This run is study only and does not update the VALIDATED gate.")
        if self.strategy_overrides:
            notes.append("Strategy parameter overrides are used. This run is study only "
                         "and does not update the VALIDATED gate.")
        if self.strategy != "ALL":
            label = ("A + B (range reversion C excluded)" if self.strategy == "AB"
                     else f"{self.strategy} ({STRATEGY_NAMES.get(self.strategy, '')})")
            notes.append(
                f"Only strategy {label} is tested. "
                "This run is study only and does not update the VALIDATED gate."
            )
        if self.spec.tick_value_mode == "cross" and self._rate_times is None:
            notes.append(
                f"No USD conversion series was supplied for {self.spec.name}; PnL uses the "
                "symbol price as an approximation."
            )
        h1 = enrich_cached(h1_raw, self.cfg.indicators)
        if h4_raw is None or h4_raw.empty:
            h4 = self._resample(h1_raw, "4h")
            h4 = enrich_cached(h4, self.cfg.indicators)
        else:
            h4 = enrich_cached(h4_raw, self.cfg.indicators)
        h1, h4 = add_market_states(h1, h4)
        # Daily bars for the slow daily trend strategy. Built from the same H1
        # series so the backtest and live views use the same rule.
        d1 = self._resample(h1_raw, "1D")
        d1 = enrich_cached(d1, self.cfg.indicators)
        # Cache the H4 close times and states so the per-bar state lookup is a
        # binary search, not a full scan of the H4 frame on every signal check.
        h4_close_ns = (pd.to_datetime(h4["time"], utc=True)
                       + pd.Timedelta(hours=4)).astype("int64").to_numpy()
        h4.attrs["h4_close_ns"] = h4_close_ns
        h4.attrs["h4_states"] = h4["state"].astype(str).to_numpy() if "state" in h4 else None
        m5 = None if m5 is None or m5.empty else m5.copy()
        if m5 is not None:
            m5["time"] = pd.to_datetime(m5["time"], utc=True)
            m5 = enrich(m5, self.cfg.indicators)

        spread = self.spread_ticks * self.spec.tick_size * self.cost_multiplier
        trades: list[Trade] = []
        position: dict | None = None
        pending: dict | None = None
        n = len(h1)
        start_idx = 210

        span = max(1, n - 1 - start_idx)
        for i in range(start_idx, n - 1):
            if progress_cb and (i - start_idx) % 250 == 0:
                try:
                    progress_cb(min(1.0, (i - start_idx) / span))
                except Exception:  # noqa: BLE001
                    pass
            if position is not None:
                position = self._manage(position, h1, m5, i, trades)
            if pending is not None:
                bar = h1.iloc[i]
                fill = self._try_pending(pending, bar, spread)
                if fill is not None:
                    when = bar["time"].to_pydatetime()
                    trade = self._enter(pending["signal"], fill, when, i, spread)
                    pending = None
                    if trade is not None:
                        position = self._manage(trade, h1, m5, i, trades)
                elif i >= pending["placed_idx"] + int(self.options["entry_expiry"]) - 1:
                    pending = None
            if position is None and pending is None:
                sigs = detect_all(h1, h4, i, self._strategy_cfg, self.spec.name, self.spec.market, d1)
                if self.strategy != "ALL":
                    allowed = set(self.strategy)
                    sigs = [sig for sig in sigs if sig.strategy in allowed]
                else:
                    sigs = filter_enabled_signals(sigs, self._strategy_cfg)
                for sig in sigs:
                    if not self._signal_allowed(sig, h1, i):
                        continue
                    if self.spec.market != "crypto" and not (
                            in_session(sig.created_at or sig.candle_time, "London") or
                            in_session(sig.created_at or sig.candle_time, "New York")):
                        continue
                    if self.options["entry_order"] == "market":
                        trade = self._open(sig, h1, i + 1, spread)
                        if trade is not None:
                            position = trade
                            # The next loop step manages the entry bar once.
                            break
                    else:
                        pending = self._make_pending(sig, i + 1)
                        break
        # Close any trade still open at the end and flag it as end of data.
        if position is not None:
            last = h1.iloc[-1]
            trades.append(self._close(position, float(last["close"]), last["time"], "end of data",
                                      self.spec, self.commission))
            self.equity += trades[-1].pnl
            position = None
        if progress_cb:
            try:
                progress_cb(1.0)
            except Exception:  # noqa: BLE001
                pass

        split = int(n * float(self.cfg.backtest["in_sample_fraction"]))
        split_time = h1["time"].iloc[min(split, n - 1)]
        in_trades = [t for t in trades if t.entry_time < split_time.to_pydatetime()]
        out_trades = [t for t in trades if t.entry_time >= split_time.to_pydatetime()]
        stats = compute_stats(trades, self.equity_start)
        out_gate = [t for t in out_trades if not is_end_of_data(t)]
        first_bar = h1["time"].iloc[0]
        last_bar = h1["time"].iloc[-1]
        resamples = int(self.cfg.backtest.get("bootstrap_resamples", 5000))
        holdout_years = float(self.cfg.backtest.get("d_holdout_years", 2.0) or 2.0)
        d_split = d_holdout_split(
            trades, first_bar, last_bar, resamples=resamples, years=holdout_years,
            in_sample_fraction=float(self.cfg.backtest["in_sample_fraction"]),
        )
        settings_hash = strategy_settings_hash(self.cfg)
        evidence = {
            "bars": int(n),
            "first_bar": first_bar.isoformat(),
            "last_bar": last_bar.isoformat(),
            "split_time": split_time.isoformat(),
            "holdout_start": d_split.get("holdout_start"),
            "years": round((last_bar - first_bar).days / 365.25, 2),
            "run_seconds": round(time.perf_counter() - started, 2),
            "run_at": now_utc().isoformat(),
            "strategy": self.strategy,
            "strategy_settings_hash": settings_hash,
            "options": dict(self.options),
            "costs": {
                "spread_ticks": self.spread_ticks,
                "slippage_ticks": self.slippage_ticks,
                "commission_mode": self.options["commission_mode"],
                "commission_value": self.options["commission_value"],
                "cost_multiplier": self.cost_multiplier,
            },
            "in_sample_fraction": float(self.cfg.backtest["in_sample_fraction"]),
            "study_only": bool(study_only),
            "strategy_overrides": bool(self.strategy_overrides),
        }
        res = BacktestResult(
            symbol=self.spec.name, strategy=self.strategy, trades=trades, stats=stats,
            in_sample=compute_stats(in_trades, self.equity_start).to_dict(),
            out_of_sample=compute_stats(out_gate, self.equity_start).to_dict(),
            notes=notes, equity_start=self.equity_start,
            options=dict(self.options), custom_options=not self.default_options,
            study_only=study_only, evidence=evidence, d_holdout=d_split,
        )
        res.validation = self._validation(out_trades, evidence, d_split)
        if study_only:
            # Custom options or a single-strategy study run do not update the
            # saved gate. Label the result as study only so it is never read as
            # a gate verdict.
            res.validation = dict(res.validation)
            res.validation["gate_status"] = res.validation.get("status")
            res.validation["status"] = "STUDY ONLY"
            res.validation["note"] = (
                "Custom execution options or a single-strategy run. This result is study "
                "only and does not update the saved validation gate."
            )
        return res

    def _options_note(self) -> str:
        o = self.options
        entry = {
            "market": "Market order: fill at the next candle open.",
            "limit": (f"Limit order at the signal entry price, valid {o['entry_expiry']} candle(s); "
                      "cancelled if not filled. Fills at that price or better."),
            "stop": (f"Stop order at the signal entry price, valid {o['entry_expiry']} candle(s); "
                     "fills when price trades through it."),
        }[o["entry_order"]]
        sizer = (f"Fixed {o['fixed_lots']} lots per trade." if o["sizer"] == "fixed_lots"
                 else f"Risk {o['risk_pct']}% of the start equity per trade, sized from the stop distance.")
        trail = (f"Trailing stop: {o['trail_atr']} ATR from the best price, tightened after each candle."
                 if o["trail_atr"] > 0 else "Trailing stop: off.")
        comm = {
            "per_lot": f"Commission {o['commission_value']} per lot, charged on close.",
            "percent": f"Commission {o['commission_value']}% of trade value, charged on close.",
            "fixed": f"Commission {o['commission_value']} fixed per trade, charged on close.",
        }[o["commission_mode"]]
        return f"Execution: {entry} {sizer} {trail} {comm}"

    def _resample(self, df: pd.DataFrame, rule: str) -> pd.DataFrame:
        s = df.copy()
        s["time"] = pd.to_datetime(s["time"], utc=True)
        out = s.set_index("time").resample(rule, label="left", closed="left", origin="epoch").agg({
            "open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum",
        }).dropna(subset=["open", "high", "low", "close"]).reset_index()
        return out

    def _validation(self, out_trades: list[Trade], evidence: dict | None = None,
                    d_holdout: dict | None = None) -> dict:
        gate_trades = [t for t in out_trades if not is_end_of_data(t)]
        excluded = len(out_trades) - len(gate_trades)
        stats = compute_stats(gate_trades)
        min_trades = int(self.cfg.predict["min_validated_trades"])
        min_pf = float(self.cfg.predict["min_profit_factor"])
        resamples = int(self.cfg.backtest.get("bootstrap_resamples", 5000))
        bootstrap = bootstrap_mean_ci([t.r_multiple for t in gate_trades], resamples=resamples)
        checks = [
            {
                "key": "out_of_sample_trades", "name": "Out-of-sample trades",
                "value": stats.trades,
                "display": str(stats.trades),
                "target": f"at least {min_trades}",
                "passes": stats.trades >= min_trades,
            },
            {
                "key": "expectancy_r", "name": "Expectancy after costs",
                "value": round(stats.expectancy_r, 4),
                "display": f"{stats.expectancy_r:.2f}R",
                "target": "above 0R",
                "passes": stats.expectancy_r > 0,
            },
            {
                "key": "profit_factor", "name": "Profit factor",
                "value": round(stats.profit_factor, 4),
                "display": f"{stats.profit_factor:.2f}",
                "target": f"at least {min_pf:.2f}",
                "passes": stats.profit_factor >= min_pf,
            },
            {
                "key": "bootstrap_low_r", "name": "Low end of 95% average R",
                "value": bootstrap["low"],
                "display": f"{bootstrap['low']:.2f}R (range {bootstrap['low']:.2f}R to {bootstrap['high']:.2f}R)",
                "target": "low end above 0R (5,000 resamples)",
                "passes": bootstrap["low"] > 0,
            },
        ]
        ok = all(c["passes"] for c in checks)
        return {
            "status": "VALIDATED" if ok else "WATCH ONLY",
            "out_of_sample_trades": stats.trades,
            "expectancy_r": stats.expectancy_r,
            "profit_factor": stats.profit_factor,
            "bootstrap": bootstrap,
            "excluded_end_of_data": excluded,
            "requirements": {
                "min_trades": min_trades, "positive_expectancy_after_costs": True,
                "min_profit_factor": min_pf, "bootstrap_resamples": resamples,
                "bootstrap_low_above_zero": True,
            },
            "checks": checks,
            "evidence": evidence,
            "strategy_settings_hash": ((evidence or {}).get("strategy_settings_hash")
                                       or strategy_settings_hash(self.cfg)),
            "d_holdout": d_holdout or {},
            "note": ("Out-of-sample results meet the gate." if ok else
                     "Out-of-sample results do not meet the gate, so this symbol is WATCH ONLY."),
        }

    def _signal_allowed(self, sig: Signal, h1: pd.DataFrame, i: int) -> bool:
        """Same live safety blocks: 3-ATR stop cap and spike candle block."""
        atr_v = float(sig.atr or 0.0)
        if not np.isfinite(atr_v) or atr_v <= 0:
            return False
        if sig.r_distance and sig.r_distance > 3 * atr_v:
            return False
        try:
            bar = h1.iloc[i]
            bar_range = float(bar["high"]) - float(bar["low"])
            if bar_range > 3 * atr_v:
                return False
        except (KeyError, TypeError, ValueError, IndexError):
            return False
        return True

    # -- entries --------------------------------------------------------------
    def _open(self, sig: Signal, h1: pd.DataFrame, entry_idx: int, spread: float) -> dict | None:
        """Market order: fill at the next candle open."""
        if entry_idx >= len(h1):
            return None
        next_bar = h1.iloc[entry_idx]
        atr_v = sig.atr
        slip = self.slippage_ticks * self.spec.tick_size * self.cost_multiplier
        if sig.direction == "BUY":
            entry = float(next_bar["open"]) + spread / 2 + slip
            if entry - sig.entry > float(self.cfg.strategy["filters"]["max_chase_atr"]) * atr_v:
                return None
        else:
            entry = float(next_bar["open"]) - spread / 2 - slip
            if sig.entry - entry > float(self.cfg.strategy["filters"]["max_chase_atr"]) * atr_v:
                return None
        return self._enter(sig, entry, next_bar["time"].to_pydatetime(), entry_idx, spread)

    def _make_pending(self, sig: Signal, placed_idx: int) -> dict:
        return {"signal": sig, "placed_idx": placed_idx, "price": float(sig.entry)}

    def _try_pending(self, pending: dict, bar: pd.Series, spread: float) -> float | None:
        sig = pending["signal"]
        level = pending["price"]
        slip = self.slippage_ticks * self.spec.tick_size * self.cost_multiplier
        high, low, open_ = float(bar["high"]), float(bar["low"]), float(bar["open"])
        buy = sig.direction == "BUY"
        if self.options["entry_order"] == "limit":
            if buy:
                if low <= level:
                    return min(open_, level) + spread / 2 + slip
            elif high >= level:
                return max(open_, level) - spread / 2 - slip
            return None
        # Stop order: fills when price trades through the level.
        if buy:
            if high >= level:
                return max(open_, level) + spread / 2 + slip
        elif low <= level:
            return min(open_, level) - spread / 2 - slip
        return None

    def _enter(self, sig: Signal, entry: float, when: datetime, entry_idx: int,
               spread: float) -> dict | None:
        stop = sig.stop
        if (sig.direction == "BUY" and entry <= stop) or (sig.direction == "SHORT" and entry >= stop):
            return None
        sizing = self._size(entry, stop, when)
        if sizing is None:
            return None
        lots, risk_cash = sizing
        slip = self.slippage_ticks * self.spec.tick_size * self.cost_multiplier
        risk_per_unit = abs(entry - stop)
        rate = self._rate_at(when) if self.spec.tick_value_mode == "cross" else None
        tp1 = entry + (sig.tp1 - sig.entry) if sig.tp1 is not None else None
        tp2 = entry + (sig.tp2 - sig.entry) if sig.tp2 is not None else None
        trail = float(self.options["trail_atr"])
        if sig.strategy == "D":
            d_cfg = (self._strategy_cfg.get("strategy") or {}).get("daily_trend") or {}
            trail = max(trail, float(d_cfg.get("trail_atr", 3.0) or 0.0))
        return {
            "direction": sig.direction, "entry": entry, "stop": stop, "tp1": tp1, "tp2": tp2,
            "entry_time": when, "lots": float(lots),
            "risk_cash": float(risk_cash), "entry_idx": entry_idx,
            "risk_per_unit": risk_per_unit, "strategy": sig.strategy, "score": sig.score,
            "tp1_done": False, "runner": float(lots), "initial_lots": float(lots),
            "entry_fees": self._fee(float(lots), entry, rate), "spread": spread,
            "entry_slippage": slip, "atr": float(sig.atr),
            "trail_atr": trail, "extreme": float(entry),
            "single_target": sig.strategy == "C" or tp2 is None,
            "partial_pnl": 0.0, "partial_commission": 0.0, "partial_spread_cost": 0.0,
            "partial_reason": "",
        }

    # -- management -----------------------------------------------------------
    def _get_bar(self, h1: pd.DataFrame, i: int) -> _Bar:
        cols = h1.attrs.get("_bt_np")
        if cols is None:
            times = pd.to_datetime(h1["time"], utc=True).astype("int64").to_numpy()
            cols = {
                "time_ns": times,
                "open": h1["open"].to_numpy(dtype=float, copy=False),
                "high": h1["high"].to_numpy(dtype=float, copy=False),
                "low": h1["low"].to_numpy(dtype=float, copy=False),
                "close": h1["close"].to_numpy(dtype=float, copy=False),
            }
            h1.attrs["_bt_np"] = cols
        return _Bar(cols["time_ns"][i], cols["open"][i], cols["high"][i],
                    cols["low"][i], cols["close"][i])

    def _manage(self, pos: dict, h1: pd.DataFrame, m5: pd.DataFrame | None,
                i: int, trades: list[Trade]) -> dict | None:
        bar = self._get_bar(h1, i)
        hit_stop, hit_tp1, hit_tp2, exit_price, reason, when = self._check_bar(pos, bar, m5)
        if hit_stop:
            trades.append(self._close(pos, exit_price, when, reason, self.spec, self.commission,
                                      lots=pos["runner"]))
            self.equity += trades[-1].pnl
            return None
        if hit_tp1 and not pos["tp1_done"] and pos["tp1"] is not None:
            if pos.get("single_target") or pos.get("strategy") == "C":
                # Strategy C has one target: close the whole position there.
                final = self._close(pos, exit_price if exit_price else pos["tp1"],
                                    when or bar["time"].to_pydatetime(),
                                    "Target (single target)", self.spec, self.commission,
                                    lots=pos["runner"])
                trades.append(final)
                self.equity += final.pnl
                return None
            half = pos["initial_lots"] / 2
            self._partial(pos, pos["tp1"], when or bar["time"].to_pydatetime(),
                          half, self.spec)
            pos["tp1_done"] = True
            pos["runner"] = pos["initial_lots"] - half
            pos["stop"] = pos["entry"]
        if hit_tp2 and pos["tp2"] is not None and pos["runner"] > 0 and (pos["tp1_done"] or pos["tp1"] is None):
            final = self._close(pos, pos["tp2"], when or bar["time"].to_pydatetime(), "TP2",
                                self.spec, self.commission, lots=pos["runner"])
            trades.append(final)
            self.equity += final.pnl
            return None
        # Trailing stop (StopTrail): tighten from this candle's extreme. It is
        # updated after the stop check, so it never assumes a better fill.
        trail = float(pos.get("trail_atr", 0.0))
        atr_v = float(pos.get("atr", 0.0))
        if trail > 0 and atr_v > 0:
            if pos["direction"] == "BUY":
                pos["extreme"] = max(float(pos.get("extreme", pos["entry"])), float(bar["high"]))
                candidate = pos["extreme"] - trail * atr_v
                if candidate > pos["stop"]:
                    pos["stop"] = candidate
            else:
                pos["extreme"] = min(float(pos.get("extreme", pos["entry"])), float(bar["low"]))
                candidate = pos["extreme"] + trail * atr_v
                if candidate < pos["stop"]:
                    pos["stop"] = candidate
        return pos

    def _check_bar(self, pos: dict, bar: pd.Series, m5: pd.DataFrame | None):
        """Return (stop, tp1, tp2, exit_price, reason, time) for one bar."""
        long = pos["direction"] == "BUY"
        bar_time = bar["time"].to_pydatetime()
        if m5 is not None and "time" in m5:
            start = pd.Timestamp(pos["entry_time"])
            end = pd.Timestamp(bar_time) + pd.Timedelta(hours=1)
            sub = m5[(m5["time"] >= start) & (m5["time"] < end)]
        else:
            sub = None
        candles = sub.itertuples() if sub is not None and not sub.empty else [bar]
        for c in candles:
            when = c.time.to_pydatetime() if hasattr(c.time, "to_pydatetime") else bar_time
            high, low = float(c.high), float(c.low)
            if long:
                if low <= pos["stop"]:
                    return True, False, False, pos["stop"], "stop", when
                if pos["tp1"] is not None and not pos["tp1_done"] and high >= pos["tp1"]:
                    if pos["tp2"] is not None and high >= pos["tp2"]:
                        return False, True, True, pos["tp2"], "TP2 (same candle)", when
                    return False, True, False, pos["tp1"], "TP1", when
                if pos["tp2"] is not None and pos["tp1_done"] and high >= pos["tp2"]:
                    return False, False, True, pos["tp2"], "TP2", when
            else:
                if high >= pos["stop"]:
                    return True, False, False, pos["stop"], "stop", when
                if pos["tp1"] is not None and not pos["tp1_done"] and low <= pos["tp1"]:
                    if pos["tp2"] is not None and low <= pos["tp2"]:
                        return False, True, True, pos["tp2"], "TP2 (same candle)", when
                    return False, True, False, pos["tp1"], "TP1", when
                if pos["tp2"] is not None and pos["tp1_done"] and low <= pos["tp2"]:
                    return False, False, True, pos["tp2"], "TP2", when
        return False, False, False, 0.0, "", bar_time

    def _leg(self, pos: dict, price: float, use_lots: float, spec: SymbolSpec,
             when: datetime) -> tuple[float, float, float, float, float | None]:
        spread = pos.get("spread", 0.0)
        rate = self._rate_at(when) if spec.tick_value_mode == "cross" else None
        factor = self._conversion_factor(price, rate)
        if pos["direction"] == "BUY":
            exec_price = price - spread / 2
            gross = (exec_price - pos["entry"]) * use_lots * spec.contract_size * factor
        else:
            exec_price = price + spread / 2
            gross = (pos["entry"] - exec_price) * use_lots * spec.contract_size * factor
        fee = self._fee(use_lots, exec_price, rate)
        spread_cost = spread * use_lots * spec.contract_size * factor
        return exec_price, gross, fee, spread_cost, rate

    def _partial(self, pos: dict, price: float, when: datetime, lots: float,
                 spec: SymbolSpec) -> float:
        """Book the TP1 half inside the position. The position stays one trade."""
        _, gross, fee, spread_cost, _ = self._leg(pos, price, lots, spec, when)
        init = pos["initial_lots"] or 1.0
        entry_fee = float(pos.get("entry_fees", 0.0)) * (lots / init)
        net = gross - fee - entry_fee
        pos["partial_pnl"] = float(pos.get("partial_pnl", 0.0)) + net
        pos["partial_commission"] = float(pos.get("partial_commission", 0.0)) + fee + entry_fee
        pos["partial_spread_cost"] = float(pos.get("partial_spread_cost", 0.0)) + spread_cost
        pos["partial_reason"] = "TP1 (half)"
        return net

    def _close(self, pos: dict, price: float, when: datetime, reason: str, spec: SymbolSpec,
               commission: float, fraction: float = 1.0, lots: float | None = None) -> Trade:
        use_lots = lots if lots is not None else pos["runner"] * fraction
        exec_price, gross, fee, spread_cost, _ = self._leg(pos, price, use_lots, spec, when)
        init = pos["initial_lots"] or 1.0
        entry_fee = float(pos.get("entry_fees", 0.0)) * (use_lots / init)
        pnl = gross - fee - entry_fee + float(pos.get("partial_pnl", 0.0))
        total_commission = fee + entry_fee + float(pos.get("partial_commission", 0.0))
        total_spread = spread_cost + float(pos.get("partial_spread_cost", 0.0))
        had_partial = bool(pos.get("partial_reason"))
        total_lots = pos["initial_lots"] if had_partial else use_lots
        risk_cash = float(pos["risk_cash"])
        r_mult = pnl / risk_cash if risk_cash else 0.0
        full_reason = (f"{pos['partial_reason']} then {reason}" if had_partial else reason)
        return Trade(
            symbol=spec.name, strategy=pos["strategy"], direction=pos["direction"],
            entry_time=pos["entry_time"], exit_time=when, entry=pos["entry"], exit=exec_price,
            stop=pos["stop"], tp1=pos["tp1"], tp2=pos["tp2"], lots=total_lots,
            risk_cash=risk_cash, pnl=pnl, r_multiple=r_mult, exit_reason=full_reason,
            commission=total_commission, spread_cost=total_spread,
            swap=0.0, score=pos["score"],
        )
