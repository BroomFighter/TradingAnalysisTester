"""Prediction service: trains, stores and scores models; logs predictions append-only."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from backend.config import AppConfig
from backend.db import Database
from backend.predict.features import (FEATURES, direction_dataset, feature_frame, inputs_hash,
                                      label_direction, prepare)
from backend.predict.model import (DirectionModel, evaluate, load_model, save_model,
                                   train_with_calibration, walk_forward_direction)
from backend.timeutil import UTC, now_utc


class PredictionService:
    def __init__(self, cfg: AppConfig, db: Database, model_dir: Path) -> None:
        self.cfg = cfg
        self.db = db
        self.model_dir = model_dir
        self.model_dir.mkdir(parents=True, exist_ok=True)
        self.cache: dict[tuple[str, str], Any] = {}
        self.reports: dict[tuple[str, str], dict] = {}
        self._load_reports()

    def _load_reports(self) -> None:
        for path in self.model_dir.glob("*_report.json"):
            try:
                key = path.stem.replace("_report", "").split("__")
                self.reports[(key[0], key[1])] = json.loads(path.read_text(encoding="utf-8"))
            except (IndexError, json.JSONDecodeError):
                continue

    def _paths(self, symbol: str, kind: str) -> tuple[Path, Path]:
        base = f"{symbol}__{kind}"
        return self.model_dir / f"{base}.pkl", self.model_dir / f"{base}_report.json"

    def report(self, symbol: str, kind: str = "direction") -> dict | None:
        return self.reports.get((symbol, kind))

    def train_direction(self, symbol: str, h1: pd.DataFrame, h4: pd.DataFrame,
                        k_atr: float = 1.0, horizon: int = 4, force: bool = False) -> dict:
        key = (symbol, "direction")
        if key in self.cache and not force:
            return self.reports.get(key, {"status": "cached"})
        df = prepare(h1, h4, self.cfg.raw)
        X, y, times = direction_dataset(df, k_atr=k_atr, horizon=horizon)
        if len(X) < 300:
            return {"ok": False, "reason": "Need at least 300 labelled rows to train."}
        report = walk_forward_direction(X, y, times, horizon=horizon,
                                        use_lgbm=self.cfg.predict.get("use_lgbm", True))
        report["symbol"] = symbol
        report["kind"] = "direction"
        report["k_atr"] = k_atr
        report["horizon"] = horizon
        report["trained_at"] = now_utc().isoformat()
        if report.get("ok") and report.get("edge"):
            kind = report["selected"] or "logreg"
            model = train_with_calibration(X, y, kind)
            # Final metrics on the newest 12 months, used once.
            times = pd.to_datetime(times, utc=True)
            lock_cut = times.iloc[-1] - pd.DateOffset(months=int(self.cfg.predict["lockaway_months"]))
            lock = times >= lock_cut
            if lock.sum() > 50:
                baseline = np.tile(np.array([np.mean(y == c) for c in DirectionModel.classes]),
                                   (int(lock.sum()), 1))
                final = evaluate(model, X[lock.to_numpy()], y[lock.to_numpy()], baseline)
                report["final_check"] = final.to_dict()
            model_path, report_path = self._paths(symbol, "direction")
            save_model({"model": model, "features": FEATURES, "k_atr": k_atr, "horizon": horizon},
                       model_path)
            self.cache[key] = model
            self.db.execute(
                "INSERT INTO model_runs(symbol, kind, created_at, version, metrics, edge) VALUES (?,?,?,?,?,?)",
                (symbol, "direction", now_utc().isoformat(), model.version, json.dumps(report),
                 1 if report.get("edge") else 0),
            )
        else:
            report["edge"] = False
            report.setdefault("edge_note", "NO EDGE: the model did not beat the baseline out of sample.")
        self.reports[key] = report
        _, report_path = self._paths(symbol, "direction")
        report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        return report

    def load_direction(self, symbol: str):
        key = (symbol, "direction")
        if key in self.cache:
            return self.cache[key]
        path, _ = self._paths(symbol, "direction")
        if not path.exists():
            return None
        try:
            bundle = load_model(path)
        except Exception:  # noqa: BLE001 - hash check failed or bad file
            return None
        self.cache[key] = bundle["model"]
        return bundle["model"]

    def predict_direction(self, symbol: str, h1: pd.DataFrame, h4: pd.DataFrame,
                          k_atr: float = 1.0, horizon: int = 4, log: bool = False) -> dict | None:
        model = self.load_direction(symbol)
        if model is None:
            return None
        report = self.report(symbol, "direction") or {}
        if not report.get("edge"):
            return {"edge": False, "note": "NO EDGE: model did not beat the baseline out of sample.",
                    "symbol": symbol}
        df = prepare(h1, h4, self.cfg.raw)
        features = feature_frame(df).iloc[-1]
        if features.isna().any():
            return None
        X = features.to_frame().T
        proba = model.predict_proba(X)[0]
        classes = DirectionModel.classes
        out = {
            "edge": True, "symbol": symbol,
            "probability_up": round(float(proba[classes.index("up")]), 4),
            "probability_down": round(float(proba[classes.index("down")]), 4),
            "probability_neither": round(float(proba[classes.index("neither")]), 4),
            "k_atr": k_atr, "horizon_bars": horizon,
            "model_version": model.version,
            "note": f"Chance price first moves {k_atr} ATR up, down, or neither within {horizon} hours.",
        }
        if log:
            candle_iso = pd.Timestamp(df["time"].iloc[-1]).isoformat()
            exists = self.db.one(
                "SELECT id FROM predictions WHERE symbol=? AND kind='direction' AND candle_time=?",
                (symbol, candle_iso))
            if not exists:
                pred = {
                    "symbol": symbol, "kind": "direction", "created_at": now_utc().isoformat(),
                    "candle_time": candle_iso,
                    "probability": out["probability_up"],
                    "baseline": (self.report(symbol, "direction") or {}).get("baseline", {}).get("brier"),
                    "model_version": model.version,
                    "inputs_hash": inputs_hash(features.to_dict()),
                    "payload": out,
                }
                out["prediction_id"] = self.db.insert_prediction(pred)
        return out

    def train_signal(self, symbol: str, h1: pd.DataFrame, h4: pd.DataFrame) -> dict:
        from backend.predict.signal_model import train_signal_model

        cfg = dict(self.cfg.raw)
        cfg["model_dir"] = str(self.model_dir)
        report = train_signal_model(h1, h4, cfg, symbol, self.cfg.symbol(symbol).market,
                                    int(self.cfg.predict["horizon_h1_candles"]))
        report["symbol"] = symbol
        report["trained_at"] = now_utc().isoformat()
        path = self.model_dir / f"{symbol}__signal_report.json"
        path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        self.reports[(symbol, "signal")] = report
        self.db.execute(
            "INSERT INTO model_runs(symbol, kind, created_at, version, metrics, edge) VALUES (?,?,?,?,?,?)",
            (symbol, "signal", report["trained_at"], "signal-model", json.dumps(report),
             1 if report.get("edge") and report.get("status") == "VALIDATED" else 0),
        )
        return report

    def signal_probability(self, symbol: str, sig, h1: pd.DataFrame | None = None,
                           h4: pd.DataFrame | None = None) -> dict | None:
        """Chance TP1 is hit before the stop, only when a tested model has an edge."""
        path = self.model_dir / f"{symbol}__signal.pkl"
        if not path.exists():
            return None
        try:
            bundle = load_model(path)
        except Exception:  # noqa: BLE001 - hash check failed or bad file
            return None
        report = bundle.get("report", {})
        # The model edge counts only when the full walk-forward gate passed:
        # it must beat the baseline AND have at least 300 unseen test signals.
        if (not report.get("edge") or report.get("status") != "VALIDATED"
                or int(report.get("test_rows") or 0) < 300):
            return {"edge": False, "status": "NO EDGE",
                    "note": report.get("note", "Model did not pass the walk-forward gate.")}
        probability = None
        if h1 is not None and not h1.empty and h4 is not None and sig is not None:
            try:
                from backend.predict.features import feature_frame

                df = prepare(h1, h4, self.cfg.raw)
                times = pd.to_datetime(df["time"], utc=True)
                target = pd.Timestamp(sig.candle_time)
                target = target.tz_localize("UTC") if target.tzinfo is None else target.tz_convert("UTC")
                matches = np.flatnonzero(times.to_numpy() == target.to_numpy())
                if len(matches):
                    row = feature_frame(df).iloc[int(matches[0])]
                    if not row.isna().any():
                        probability = bundle["model"].predict_proba(row.to_frame().T)
            except Exception:  # noqa: BLE001
                probability = None
        return {
            "edge": True, "status": report.get("status", "WATCH ONLY"),
            "probability_tp1_before_stop": (round(float(probability), 4)
                                           if probability is not None else None),
            "note": ("Chance TP1 is reached before the stop within 48 H1 candles. "
                     "Shown as WATCH ONLY because the model has not passed a walk-forward gate."),
            "report": report,
        }

    def track_record(self, symbol: str | None = None, kind: str = "direction") -> dict:
        where = "WHERE kind=?" + (" AND symbol=?" if symbol else "")
        params = (kind, symbol) if symbol else (kind,)
        resolved = self.db.query(
            f"SELECT * FROM predictions {where} AND outcome IS NOT NULL ORDER BY id DESC LIMIT 500",
            params)
        pending = self.db.one(
            f"SELECT COUNT(*) AS n FROM predictions {where} AND outcome IS NULL", params)
        if not resolved:
            return {"resolved": 0, "pending": pending["n"] if pending else 0,
                    "buckets": [], "note": "No resolved predictions yet. The log starts empty."}
        rows = []
        for bucket_low in [0.5, 0.6, 0.7, 0.8]:
            subset = [r for r in resolved if bucket_low <= r["probability"] < bucket_low + 0.1]
            if subset:
                hits = sum(1 for r in subset if r["correct"])
                rows.append({"said": f"{bucket_low:.1f}-{bucket_low + 0.1:.1f}",
                             "happened_pct": round(100 * hits / len(subset), 1),
                             "cases": len(subset)})
        last100 = resolved[:100]
        hit_rate = sum(1 for r in last100 if r["correct"]) / len(last100) if last100 else 0
        baseline_hit = np.mean([r["baseline"] if r["baseline"] is not None else 0.33 for r in last100]) if last100 else 0
        switched_off = len(last100) == 100 and hit_rate < baseline_hit
        return {
            "resolved": len(resolved), "pending": pending["n"] if pending else 0,
            "buckets": rows, "last_100_hit_rate": round(hit_rate, 3),
            "last_100_baseline": round(float(baseline_hit), 3),
            "switched_off": switched_off,
            "note": ("Recent live results are worse than the baseline, so this model is switched to NO EDGE."
                     if switched_off else "This is the live record, not a promise about the future."),
        }
