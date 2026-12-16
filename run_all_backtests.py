"""Run the default ALL gate for every symbol and save before/after evidence."""
import json
import time
from pathlib import Path

from backend.config import load_config
from backend.services import Services

cfg = load_config()
svc = Services(cfg)
before_path = Path("before_backtests.json")
before = json.loads(before_path.read_text(encoding="utf-8")) if before_path.exists() else {}
after = {}
started = time.time()
for symbol in cfg.symbols:
    try:
        out = svc.run_backtest(symbol, "ALL", None, 4000, {})
        gate = out.get("validation") or {}
        boot = gate.get("bootstrap") or {}
        after[symbol] = {
            "trades": gate.get("out_of_sample_trades"),
            "expectancy": round(float(gate.get("expectancy_r") or 0.0), 4),
            "pf": round(float(gate.get("profit_factor") or 0.0), 3),
            "validation": gate.get("status"),
            "bootstrap_low": boot.get("low"),
            "bootstrap_high": boot.get("high"),
            "excluded_end_of_data": gate.get("excluded_end_of_data"),
            "stats_trades": (out.get("stats") or {}).get("trades"),
            "run_seconds": ((out.get("evidence") or {}).get("run_seconds")),
            "bars": ((out.get("evidence") or {}).get("bars")),
        }
    except Exception as exc:  # noqa: BLE001
        after[symbol] = {"error": str(exc)}
    print(symbol, after[symbol], flush=True)
Path("after_backtests.json").write_text(json.dumps(after, indent=2), encoding="utf-8")

# Pooled view from the saved out-of-sample trades.
snapshot = svc.validation_snapshot()
Path("after_validation.json").write_text(json.dumps({
    "summary": snapshot["summary"], "pooled": snapshot["pooled"],
    "thresholds": snapshot["thresholds"],
    "rows": [{k: r.get(k) for k in ("symbol", "market", "gate", "model", "traffic_light", "needs_rerun")}
             for r in snapshot["symbols"]],
}, indent=2, default=str), encoding="utf-8")

lines = [
    "# Before / after gate table",
    "",
    "Each row is the default ALL gate run on the longest stored H1.",
    "Before = saved before this revision. After = after one-trade-per-position, "
    "per-symbol costs (both sides), 3-ATR/spike block, end-of-data exclusion and "
    "5,000-resample bootstrap gate.",
    "",
    "| Symbol | Before trades | Before expectancy | Before PF | Before status | "
    "After trades | After expectancy | After PF | After low 95% | After status |",
    "|---|---:|---:|---:|---|---:|---:|---:|---:|---|",
]
for symbol in cfg.symbols:
    b = before.get(symbol, {})
    a = after.get(symbol, {})
    lines.append(
        f"| {symbol} | {b.get('trades', '—')} | {b.get('expectancy', '—')} | "
        f"{b.get('pf', '—')} | {b.get('validation', '—')} | "
        f"{a.get('trades', '—')} | {a.get('expectancy', '—')} | {a.get('pf', '—')} | "
        f"{a.get('bootstrap_low', '—')} | {a.get('validation', a.get('error', '—'))} |"
    )
lines.append("")
lines.append(f"Total run time: {round(time.time() - started, 1)} seconds.")
Path("before_after_backtests.md").write_text("\n".join(lines), encoding="utf-8")
print("done in", round(time.time() - started, 1), "s")
