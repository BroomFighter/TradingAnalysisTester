"""Plain-English validation checklist for every symbol.

This module only reads saved evidence and model reports. It never changes a gate
result and never loosens a threshold.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

import numpy as np
import pandas as pd

from backend.backtest.metrics import bootstrap_mean_ci
from backend.config import strategy_settings_hash

MODEL_MIN_LABELLED = 120
MODEL_MIN_TEST_ROWS = 300


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    try:
        ts = pd.Timestamp(value)
        if pd.isna(ts):
            return None
        if ts.tzinfo is None:
            ts = ts.tz_localize("UTC")
        return ts.tz_convert("UTC").isoformat()
    except Exception:  # noqa: BLE001
        return None


def _same_time(a: Any, b: Any) -> bool:
    try:
        return pd.Timestamp(a) == pd.Timestamp(b)
    except Exception:  # noqa: BLE001
        return False


def gate_checks(saved: dict, cfg) -> list[dict]:
    """The three backtest gate requirements with actual value and target."""
    min_trades = int(cfg.predict["min_validated_trades"])
    min_pf = float(cfg.predict["min_profit_factor"])
    has = bool(saved)
    trades = saved.get("out_of_sample_trades") if has else None
    exp = saved.get("expectancy_r") if has else None
    pf = saved.get("profit_factor") if has else None
    boot = (saved.get("bootstrap") or {}) if has else {}
    low = boot.get("low") if isinstance(boot.get("low"), (int, float)) else None
    high = boot.get("high") if isinstance(boot.get("high"), (int, float)) else None
    return [
        {
            "key": "out_of_sample_trades", "name": "Out-of-sample trades",
            "value": trades,
            "display": str(trades) if trades is not None else "not run",
            "target": f"at least {min_trades}",
            "passes": bool(has and trades is not None and trades >= min_trades),
        },
        {
            "key": "expectancy_r", "name": "Expectancy after costs",
            "value": round(exp, 4) if isinstance(exp, (int, float)) else exp,
            "display": f"{exp:.2f}R" if isinstance(exp, (int, float)) else "not run",
            "target": "above 0R",
            "passes": bool(has and isinstance(exp, (int, float)) and exp > 0),
        },
        {
            "key": "profit_factor", "name": "Profit factor",
            "value": round(pf, 4) if isinstance(pf, (int, float)) else pf,
            "display": f"{pf:.2f}" if isinstance(pf, (int, float)) else "not run",
            "target": f"at least {min_pf:.2f}",
            "passes": bool(has and isinstance(pf, (int, float)) and pf >= min_pf),
        },
        {
            "key": "bootstrap_low_r", "name": "Low end of 95% average R",
            "value": low,
            "display": (f"{low:.2f}R (range {low:.2f}R to {high:.2f}R)"
                        if low is not None and high is not None else "not run"),
            "target": "low end above 0R (5,000 resamples)",
            "passes": bool(has and low is not None and low > 0),
        },
    ]


def model_summary(report: dict | None) -> dict:
    """Model walk-forward gate result and sample details."""
    report = report or {}
    trained = bool(report)
    ok = bool(report.get("ok"))
    rows = report.get("rows")
    test_rows = report.get("test_rows")
    brier = report.get("brier")
    brier_base = report.get("brier_baseline")
    raw_edge = bool(report.get("edge"))
    enough_tests = isinstance(test_rows, (int, float)) and test_rows >= MODEL_MIN_TEST_ROWS
    edge = bool(ok and raw_edge and enough_tests
                and report.get("status", "VALIDATED") == "VALIDATED")
    if not trained:
        note = ("Model is not trained. It needs at least "
                f"{MODEL_MIN_LABELLED} labelled signals.")
    elif not ok:
        note = report.get("reason") or "The model has too few labelled signals to train."
    else:
        note = report.get("note") or (
            "The model beat the baseline out of sample." if edge
            else "The model did not beat the baseline out of sample."
        )
        if raw_edge and not enough_tests:
            note = (f"Edge was found on {test_rows} test signals, but the gate needs at least "
                    f"{MODEL_MIN_TEST_ROWS} unseen signals.")
    check = {
        "key": "model_edge", "name": "Signal model walk-forward edge",
        "value": "yes" if edge else "no", "display": "yes" if edge else "no",
        "target": f"beats the baseline on {MODEL_MIN_TEST_ROWS}+ unseen signals",
        "passes": edge,
    }
    return {
        "trained": trained, "ok": ok, "report_found": trained,
        "passes": edge, "edge": edge, "raw_edge": raw_edge,
        "status": "EDGE" if edge else "NO EDGE",
        "rows": rows if isinstance(rows, (int, float)) else None,
        "test_rows": test_rows if isinstance(test_rows, (int, float)) else None,
        "brier": brier if isinstance(brier, (int, float)) else None,
        "brier_baseline": brier_base if isinstance(brier_base, (int, float)) else None,
        "tp1_rate": report.get("tp1_rate"),
        "trained_at": report.get("trained_at"),
        "note": note,
        "min_labelled": MODEL_MIN_LABELLED,
        "min_test_rows": MODEL_MIN_TEST_ROWS,
        "check": check,
    }


def build_validation_view(cfg, db, prediction, store, symbol: str,
                          h1: pd.DataFrame | None = None) -> dict:
    """One symbol: gate checklist, evidence window and model-edge result."""
    spec = cfg.symbol(symbol)
    saved = db.get_setting(f"validation:{symbol}") or {}
    current_hash = strategy_settings_hash(cfg)
    stored_hash = (saved.get("strategy_settings_hash")
                   or (saved.get("evidence") or {}).get("strategy_settings_hash"))
    settings_changed = bool(saved) and stored_hash != current_hash
    if h1 is None:
        h1 = store.load(symbol, "H1")
    bars = int(len(h1)) if h1 is not None else 0
    first = h1["time"].iloc[0] if bars else None
    last = h1["time"].iloc[-1] if bars else None
    effective_saved = {} if settings_changed else saved
    checks = gate_checks(effective_saved, cfg)
    gate_ok = bool(effective_saved) and all(c["passes"] for c in checks)
    if not saved or settings_changed:
        status = "NO GATE RUN"
    else:
        status = "VALIDATED" if gate_ok else "WATCH ONLY"
    evidence = saved.get("evidence") or {}
    ev_bars = evidence.get("bars")
    history_changed = False
    needs_rerun = True
    rerun_note = "No gate run yet."
    if settings_changed:
        needs_rerun = True
        rerun_note = ("Strategy settings changed since the last gate run (settings hash "
                      "mismatch). Status reset to NO GATE RUN. Run the gate again.")
    elif saved and not evidence:
        rerun_note = ("This gate run has no saved evidence. Re-run the gate to save "
                      "the bars, dates, costs and run time.")
    elif saved and evidence:
        changed_bars = ev_bars is not None and int(ev_bars) != bars
        changed_first = (evidence.get("first_bar") and bars
                         and not _same_time(evidence.get("first_bar"), first))
        changed_last = (evidence.get("last_bar") and bars
                        and not _same_time(evidence.get("last_bar"), last))
        history_changed = bool(changed_bars or changed_first or changed_last)
        needs_rerun = history_changed
        if history_changed:
            rerun_note = (f"History changed since the gate run ({ev_bars} to {bars} bars). "
                          "Re-run the gate to update the evidence.")
        else:
            rerun_note = "Evidence matches the stored H1 history."
    if evidence:
        tested = (f"{evidence.get('bars')} bars from {str(evidence.get('first_bar'))[:10]} "
                  f"to {str(evidence.get('last_bar'))[:10]}")
        last_run = evidence.get("run_at")
        evidence_dict = dict(evidence)
    else:
        tested = "unknown (re-run the gate to save evidence)"
        last_run = saved.get("run_at")
        evidence_dict = None
    d_holdout = saved.get("d_holdout") or evidence.get("d_holdout") or None
    stress = saved.get("stress") or None
    model = model_summary(prediction.report(symbol, "signal") if prediction else None)
    all_checks = checks + [model["check"]]
    can_be_actionable = bool(status == "VALIDATED" and model["edge"])
    traffic = verdict_for(status, effective_saved.get("expectancy_r") if effective_saved else None,
                          effective_saved.get("out_of_sample_trades") if effective_saved else None)
    return {
        "symbol": symbol.upper(), "market": spec.market,
        "gate": {
            "status": status,
            "note": ("Strategy settings changed since the last gate run. Status reset to "
                     "NO GATE RUN. Run the gate again." if settings_changed else
                     ("Out-of-sample results meet the gate." if gate_ok else
                      ("No gate run yet." if not saved else
                       "Out-of-sample results do not meet the gate."))),
            "checks": checks,
            "evidence": evidence_dict,
            "tested": tested,
            "last_run": last_run,
            "settings_changed": settings_changed,
            "settings_hash": current_hash,
            "saved_settings_hash": stored_hash,
            "d_holdout": d_holdout,
            "stress": stress,
        },
        "model": model,
        "checks": all_checks,
        "traffic_light": traffic,
        "verdict": traffic,
        "bootstrap": effective_saved.get("bootstrap") if effective_saved else None,
        "d_holdout": d_holdout,
        "stress": stress,
        "can_be_actionable": can_be_actionable,
        "history": {
            "bars": bars,
            "first": _iso(first), "last": _iso(last),
            "years": round((pd.Timestamp(last) - pd.Timestamp(first)).days / 365.25, 2)
            if bars > 1 else 0.0,
            "needs_rerun": needs_rerun,
            "history_changed": history_changed,
            "note": rerun_note,
        },
        "needs_rerun": needs_rerun,
        "last_run": last_run,
        "tested": tested,
    }


def verdict_for(status: str, expectancy_r: Any = None, trades: Any = None) -> dict:
    """Traffic light. GREEN only when the validation gate passes."""
    if status == "VALIDATED":
        return {"colour": "GREEN", "label": "Worth paper trading",
                "reason": "This symbol passed the out-of-sample validation gate."}
    if (isinstance(expectancy_r, (int, float)) and expectancy_r <= 0
            and (trades is None or (isinstance(trades, (int, float)) and trades > 0))):
        return {"colour": "RED", "label": "Losing after costs",
                "reason": f"Out-of-sample average result is {expectancy_r:.2f}R after costs, "
                          "so it loses money on average."}
    if status == "NO GATE RUN":
        reason = "No gate run yet, so this symbol is not proven."
    else:
        reason = "The out-of-sample test has not met every validation check yet."
    return {"colour": "AMBER", "label": "Not proven yet", "reason": reason}


def pooled_gate(rows: list[dict]) -> list[dict]:
    """Pool out-of-sample trades by market group and apply the same gate."""
    cfg_like = None
    try:
        from backend.config import load_config

        cfg_like = load_config()
    except Exception:  # noqa: BLE001
        cfg_like = None
    min_trades = int(cfg_like.predict["min_validated_trades"]) if cfg_like else 100
    min_pf = float(cfg_like.predict["min_profit_factor"]) if cfg_like else 1.2
    groups: dict[str, list[dict]] = {}
    for row in rows:
        groups.setdefault(str(row.get("market") or "unknown"), []).append(row)
    out: list[dict] = []
    for group, items in sorted(groups.items()):
        trades: list[dict] = []
        symbols: list[str] = []
        for item in items:
            symbols.append(str(item.get("symbol", "")))
            for t in item.get("trades") or []:
                if t.get("end_of_data"):
                    continue
                trades.append(t)
        if not trades:
            out.append({
                "group": group, "label": "POOLED", "symbols": symbols,
                "status": "NO GATE RUN", "out_of_sample_trades": 0,
                "expectancy_r": None, "profit_factor": None,
                "checks": [], "bootstrap": None,
                "note": "No saved out-of-sample trades yet. Run the gate on these symbols.",
            })
            continue
        rs = np.array([float(t.get("r_multiple", 0.0)) for t in trades], dtype=float)
        pnls = np.array([float(t.get("pnl", t.get("r_multiple", 0.0) * 500.0)) for t in trades],
                        dtype=float)
        gross_win = float(pnls[pnls > 0].sum())
        gross_loss = float(-pnls[pnls < 0].sum())
        pf = (gross_win / gross_loss) if gross_loss > 0 else (float("inf") if gross_win > 0 else 0.0)
        exp = float(rs.mean())
        n = int(len(rs))
        boot = bootstrap_mean_ci(rs, resamples=5000)
        checks = [
            {"key": "out_of_sample_trades", "name": "Out-of-sample trades",
             "value": n, "display": str(n), "target": f"at least {min_trades}",
             "passes": n >= min_trades},
            {"key": "expectancy_r", "name": "Expectancy after costs",
             "value": round(exp, 4), "display": f"{exp:.2f}R", "target": "above 0R",
             "passes": exp > 0},
            {"key": "profit_factor", "name": "Profit factor",
             "value": round(pf, 4), "display": f"{pf:.2f}",
             "target": f"at least {min_pf:.2f}", "passes": pf >= min_pf},
            {"key": "bootstrap_low_r", "name": "Low end of 95% average R",
             "value": boot["low"],
             "display": f"{boot['low']:.2f}R (range {boot['low']:.2f}R to {boot['high']:.2f}R)",
             "target": "low end above 0R (5,000 resamples)",
             "passes": boot["low"] > 0},
        ]
        ok = all(c["passes"] for c in checks)
        out.append({
            "group": group, "label": "POOLED", "symbols": symbols,
            "status": "VALIDATED" if ok else "WATCH ONLY",
            "out_of_sample_trades": n,
            "expectancy_r": round(exp, 4), "profit_factor": round(pf, 3),
            "bootstrap": boot, "checks": checks,
            "note": ("POOLED result: all symbols in this market group are combined and the "
                     "same gate thresholds apply. It is labelled POOLED, not per-symbol."),
        })
    return out


def watch_only_reason(view: dict) -> str:
    """Exact WATCH ONLY reason with the actual numbers and targets."""
    gate = view["gate"]
    model = view["model"]
    if gate["status"] == "NO GATE RUN":
        return ("WATCH ONLY: no backtest gate run yet for this symbol. "
                "Run the default ALL backtest in the Backtest lab.")
    if gate["status"] != "VALIDATED":
        fails = [f"{c['name'].lower()} {c['display']} (need {c['target']})"
                 for c in gate["checks"] if not c["passes"]]
        return "WATCH ONLY: out-of-sample gate not met: " + "; ".join(fails) + "."
    if not model["passes"]:
        if not model.get("trained"):
            return ("WATCH ONLY: backtest is VALIDATED, but the signal model is not trained. "
                    f"Train it; it needs at least {model.get('min_labelled', MODEL_MIN_LABELLED)} "
                    "labelled signals. Open the Validation page.")
        if not model.get("ok"):
            return (f"WATCH ONLY: backtest is VALIDATED, but the signal model cannot train yet: "
                    f"{model.get('note')}")
        return (f"WATCH ONLY: backtest is VALIDATED, but the signal model has no walk-forward edge "
                f"(Brier {model.get('brier')} vs baseline {model.get('brier_baseline')}; "
                f"unseen signals {model.get('test_rows')}). Open the Validation page.")
    return ("WATCH ONLY: all gate checks pass, but another rule blocks this signal. "
            "Open the risk details.")
