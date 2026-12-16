"""Optional per-symbol model for 'TP1 before stop'. Walk-forward gate."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.isotonic import IsotonicRegression
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from backend.predict.features import FEATURES, prepare, signal_dataset
from backend.predict.model import save_model

MIN_LABELLED_SIGNALS = 120
MIN_TEST_SIGNALS = 300


class SignalModel:
    def __init__(self, model, calibrator) -> None:
        self.model = model
        self.calibrator = calibrator
        self.version = "signal-model"

    def predict_proba(self, x: pd.DataFrame) -> float:
        p = float(self.model.predict_proba(x)[0][1])
        if self.calibrator is not None:
            p = float(self.calibrator.predict([p])[0])
        return p


def _pipe() -> Pipeline:
    return Pipeline([
        ("scale", StandardScaler()),
        ("model", LogisticRegression(max_iter=800, class_weight="balanced")),
    ])


def train_signal_model(h1: pd.DataFrame, h4: pd.DataFrame, cfg: dict, symbol: str,
                       market: str, horizon: int = 48) -> dict:
    df = prepare(h1, h4, cfg)
    X, y, times, meta = signal_dataset(df, h4, cfg, symbol, market, horizon=horizon)
    if len(X) < MIN_LABELLED_SIGNALS or y.nunique() < 2:
        return {"ok": False,
                "reason": (f"Only {len(X)} labelled signals; need {MIN_LABELLED_SIGNALS} "
                           "with both outcomes."),
                "rows": len(X), "min_labelled": MIN_LABELLED_SIGNALS}

    # Expanding-window walk-forward. Each fold trains only on signals that closed
    # before the test window, with a purge/embargo so no outcome overlaps the test.
    n = len(X)
    folds = 4
    fold_size = max(20, n // (folds + 1))
    embargo = max(2, horizon // 12)
    predictions: list[np.ndarray] = []
    truth: list[int] = []
    baselines: list[np.ndarray] = []
    fold_reports: list[dict] = []
    for f in range(folds):
        test_start = fold_size * (f + 1)
        train_end = test_start - embargo
        if train_end < 40:
            continue
        test_end = min(test_start + fold_size, n)
        X_tr, y_tr = X.iloc[:train_end], y.iloc[:train_end]
        X_te, y_te = X.iloc[test_start:test_end], y.iloc[test_start:test_end]
        if len(X_te) == 0 or y_tr.nunique() < 2:
            continue
        pipe = _pipe()
        pipe.fit(X_tr, y_tr)
        predictions.append(pipe.predict_proba(X_te)[:, 1])
        truth.extend(int(v) for v in y_te.tolist())
        baselines.append(np.full(len(y_te), float(y_tr.mean())))
        fold_reports.append({"fold": f, "train_rows": len(X_tr), "test_rows": len(X_te)})

    if not truth:
        return {"ok": False, "reason": "Not enough signals for a walk-forward test.", "rows": n}

    p_arr = np.concatenate(predictions)
    y_arr = np.array(truth)
    base_arr = np.concatenate(baselines)
    brier = float(brier_score_loss(y_arr, p_arr))
    brier_base = float(brier_score_loss(y_arr, base_arr))
    edge = brier < brier_base - 1e-4
    test_rows = int(len(y_arr))
    status = "VALIDATED" if (edge and test_rows >= MIN_TEST_SIGNALS) else "NO EDGE"
    report = {
        "ok": True, "rows": n, "test_rows": test_rows, "folds": fold_reports,
        "tp1_rate": round(float(y.mean()), 4),
        "brier": round(brier, 5), "brier_baseline": round(brier_base, 5),
        "accuracy": round(float(((p_arr >= 0.5) == y_arr).mean()), 4),
        "features": FEATURES, "horizon": horizon, "edge": edge, "status": status,
        "min_labelled": MIN_LABELLED_SIGNALS, "min_test_rows": MIN_TEST_SIGNALS,
        "note": (f"{len(fold_reports)}-fold walk-forward on {test_rows} unseen signals. "
                 + ("The model beat the baseline and has 300+ unseen signals, so it passes the "
                    "model gate." if status == "VALIDATED"
                    else ("The model beat the baseline on fewer than 300 unseen signals, "
                          "so NO EDGE." if edge else
                          "The model did not beat the baseline out of sample, so NO EDGE."))),
    }

    path = Path(cfg.get("model_dir", "data/models"))
    path.mkdir(parents=True, exist_ok=True)
    model_path = path / f"{symbol}__signal.pkl"
    if status == "VALIDATED":
        # Fit a calibrated model on all labelled signals for live use.
        # A model is saved only when it passes the full walk-forward gate.
        split = int(n * 0.8)
        pipe = _pipe()
        pipe.fit(X.iloc[:split], y.iloc[:split])
        raw_cal = pipe.predict_proba(X.iloc[split:])[:, 1]
        iso = IsotonicRegression(out_of_bounds="clip").fit(raw_cal, y.iloc[split:].to_numpy())
        save_model({"model": SignalModel(pipe, iso), "features": FEATURES, "report": report},
                   model_path)
    elif model_path.exists():
        # Do not keep an old model that no longer passes the gate.
        model_path.unlink()
        side = model_path.with_name(model_path.name + ".sha256")
        if side.exists():
            side.unlink()
    return report
