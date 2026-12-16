"""Study-only strategy research: parameter and filter variations.

Every run here is STUDY ONLY. It never saves a gate result and never changes a
threshold. A change is promoted only when the default ALL gate run (through the
normal Backtest lab) passes on more symbols afterwards.
"""
from __future__ import annotations

from typing import Callable

from backend.backtest.engine import Backtester

VARIANTS: list[dict] = [
    {
        "key": "baseline_all", "name": "Baseline: ALL strategies, default options",
        "strategy": "ALL", "options": {}, "overrides": {},
    },
    {
        "key": "only_d", "name": "D only: daily trend following",
        "strategy": "D", "options": {}, "overrides": {},
    },
    {
        "key": "no_c", "name": "Drop range reversion (A + B only)",
        "strategy": "AB", "options": {}, "overrides": {},
    },
    {
        "key": "only_a", "name": "A only: trend pullback",
        "strategy": "A", "options": {}, "overrides": {},
    },
    {
        "key": "only_b", "name": "B only: breakout and retest",
        "strategy": "B", "options": {}, "overrides": {},
    },
    {
        "key": "trail_1atr", "name": "ALL + 1 ATR trailing stop",
        "strategy": "ALL", "options": {"trail_atr": 1.0}, "overrides": {},
    },
    {
        "key": "tp2_4r", "name": "ALL + TP2 4R (A and B take profit further)",
        "strategy": "ALL", "options": {},
        "overrides": {"trend_pullback": {"tp2_r": 4.0},
                      "breakout_retest": {"tp2_r": 4.0}},
    },
    {
        "key": "adx25", "name": "ALL + ADX at least 25 on A and B entries",
        "strategy": "ALL", "options": {},
        "overrides": {"trend_pullback": {"min_adx": 25},
                      "breakout_retest": {"min_adx": 25}},
    },
    {
        "key": "b_h4_trend", "name": "ALL + B needs H4 trend in the breakout direction",
        "strategy": "ALL", "options": {},
        "overrides": {"breakout_retest": {"require_h4_trend": True}},
    },
    {
        "key": "only_abc", "name": "A + B + C only (daily trend off)",
        "strategy": "ALL", "options": {},
        "overrides": {"daily_trend": {"enabled": False}},
    },
]

PROMOTE_RULE = (
    "All rows are STUDY ONLY. A change is promoted only when the default ALL run in the "
    "normal Backtest lab passes the gate on more symbols with the longest stored H1. "
    "Single-strategy results stay study only."
)


def run_research_for_symbol(cfg, profile, store, symbol: str, limit: int,
                            rate_frame, variants: list[dict] | None = None) -> list[dict]:
    symbol = symbol.upper()
    spec = cfg.symbol(symbol)
    h1 = store.load(symbol, "H1")
    h4 = store.load(symbol, "H4")
    if len(h1) < 400:
        raise ValueError("Not enough stored H1 history for research. Download history first.")
    use = variants or VARIANTS
    h1_used = h1.tail(limit)
    h4_used = h4 if not h4.empty else None
    rows: list[dict] = []
    for variant in use:
        bt = Backtester(
            cfg, spec, profile,
            options=variant.get("options") or {},
            strategy=variant.get("strategy", "ALL"),
            rate_frame=rate_frame,
            strategy_overrides=variant.get("overrides") or {},
        )
        result = bt.run(h1_used, h4_used)
        stats = result.stats
        oos = result.out_of_sample
        gate_status = (result.validation.get("gate_status")
                       or result.validation.get("status"))
        rows.append({
            "symbol": symbol, "variant": variant["key"], "name": variant["name"],
            "strategy": variant.get("strategy", "ALL"),
            "overrides": variant.get("overrides") or {},
            "options": result.options,
            "study_only": True,
            "status": "STUDY ONLY",
            "meets_thresholds": gate_status == "VALIDATED",
            "out_of_sample_trades": oos.get("trades", 0),
            "out_of_sample_expectancy_r": oos.get("expectancy_r", 0.0),
            "out_of_sample_profit_factor": oos.get("profit_factor", 0.0),
            "out_of_sample_win_rate": oos.get("win_rate", 0.0),
            "trades": stats.trades,
            "expectancy_r": stats.expectancy_r,
            "profit_factor": stats.profit_factor,
            "max_drawdown_r": stats.max_drawdown_r,
            "net_pnl": stats.net_pnl,
            "bars": result.evidence.get("bars", len(h1_used)),
            "first_bar": result.evidence.get("first_bar"),
            "last_bar": result.evidence.get("last_bar"),
            "run_seconds": result.evidence.get("run_seconds"),
        })
    return rows


def summarize(rows: list[dict]) -> dict:
    """Per-variant pass counts (study thresholds) across the tested symbols."""
    variants: dict[str, dict] = {}
    for row in rows:
        item = variants.setdefault(row["variant"], {
            "variant": row["variant"], "name": row["name"],
            "symbols": 0, "meets_thresholds": 0,
        })
        item["symbols"] += 1
        if row.get("meets_thresholds"):
            item["meets_thresholds"] += 1
    baseline = next((v for v in variants.values() if v["variant"] == "baseline_all"), None)
    return {
        "variants": list(variants.values()),
        "baseline_passes": baseline["meets_thresholds"] if baseline else 0,
        "symbols": len({r["symbol"] for r in rows}),
    }


def run_research(cfg, profile, store, symbols: list[str], limit: int,
                 rate_frame_fn: Callable[[str], object],
                 variants: list[dict] | None = None) -> dict:
    rows: list[dict] = []
    errors: list[dict] = []
    for symbol in symbols:
        try:
            rows.extend(run_research_for_symbol(
                cfg, profile, store, symbol, limit, rate_frame_fn(symbol), variants))
        except Exception as exc:  # noqa: BLE001
            errors.append({"symbol": symbol, "error": str(exc)})
    out = {
        "rows": rows, "errors": errors, "limit": limit,
        "symbols": [s.upper() for s in symbols],
        "note": PROMOTE_RULE,
    }
    out["summary"] = summarize(rows)
    return out
