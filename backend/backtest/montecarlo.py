"""Monte Carlo challenge simulator. Resamples whole trading days. It is an estimate."""
from __future__ import annotations

from collections import defaultdict
from statistics import median

import numpy as np

from backend.backtest.metrics import Trade
from backend.risk.profiles import FirmProfile


def simulate_challenge(
    trades: list[Trade],
    profile: FirmProfile,
    initial: float = 100_000.0,
    risk_levels: tuple[float, ...] = (0.25, 0.5, 1.0),
    runs: int = 10_000,
    max_days: int = 252,
    seed: int = 7,
) -> dict:
    """Resample trading days with replacement; report pass and breach estimates."""
    by_day: dict[str, list[float]] = defaultdict(list)
    for t in trades:
        by_day[t.exit_time.strftime("%Y-%m-%d")].append(t.r_multiple)
    days = [np.array(v, dtype=float) for v in by_day.values() if v]
    if not days:
        return {"runs": 0, "note": "No trades to resample.", "levels": []}
    rng = np.random.default_rng(seed)
    daily_amount = profile.daily_loss_pct / 100 * initial
    max_amount = profile.max_loss_pct / 100 * initial
    target = profile.first_target_pct / 100 * initial
    out = []
    for risk_pct in risk_levels:
        passes = daily_breach = max_breach = neither = 0
        pass_days: list[int] = []
        for _ in range(runs):
            equity = initial
            day_start = initial
            highest_eod = initial
            outcome = "neither"
            for _day in range(max_days):
                sample = days[rng.integers(0, len(days))]
                for r in sample:
                    equity += equity * (risk_pct / 100) * float(r)
                    floor_daily = day_start - daily_amount
                    floor_max = max(initial, highest_eod) - max_amount
                    if equity < floor_daily:
                        outcome = "daily_breach"
                        break
                    if equity < floor_max:
                        outcome = "max_breach"
                        break
                if outcome != "neither":
                    break
                if equity >= initial + target:
                    outcome = "pass"
                    pass_days.append(_day + 1)
                    break
                day_start = equity
                highest_eod = max(highest_eod, equity)
            if outcome == "pass":
                passes += 1
            elif outcome == "daily_breach":
                daily_breach += 1
            elif outcome == "max_breach":
                max_breach += 1
            else:
                neither += 1
        median_days = float(median(pass_days)) if pass_days else None
        expected_months = round(median_days / 21.0, 2) if median_days is not None else None
        out.append({
            "risk_pct": risk_pct,
            "pass_pct": round(100 * passes / runs, 2),
            "daily_breach_pct": round(100 * daily_breach / runs, 2),
            "max_breach_pct": round(100 * max_breach / runs, 2),
            "neither_pct": round(100 * neither / runs, 2),
            "expected_months": expected_months,
            "median_days_to_pass": median_days,
            "month_basis": "21 trading days per month; passing runs only",
        })
    return {
        "runs": runs, "max_days": max_days,
        "days_resampled": len(days),
        "levels": out,
        "note": ("ESTIMATE ONLY. Whole trading days are resampled with replacement, so the "
                 "result shows what this trade sample could produce, not what will happen."),
        "source_trades": len(trades),
    }
