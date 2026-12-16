"""Causal model training: baseline, logistic regression, LightGBM, calibration.

Walk-forward only. Purging and an embargo at least as long as the horizon.
"""
from __future__ import annotations

import hashlib
import pickle
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from sklearn.isotonic import IsotonicRegression
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, log_loss
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

try:
    from lightgbm import LGBMClassifier
    HAS_LGBM = True
except Exception:  # pragma: no cover - depends on the machine
    LGBMClassifier = None  # type: ignore
    HAS_LGBM = False


def _logreg() -> Pipeline:
    return Pipeline([
        ("scale", StandardScaler()),
        ("model", LogisticRegression(max_iter=800, multi_class="auto")),
    ])


def _lgbm() -> Any:
    return LGBMClassifier(
        n_estimators=160, learning_rate=0.05, num_leaves=15, max_depth=4,
        min_child_samples=40, subsample=0.8, colsample_bytree=0.8,
        reg_lambda=1.0, random_state=7, verbose=-1,
    )


@dataclass
class Metrics:
    brier: float
    log_loss: float
    baseline_brier: float
    baseline_log_loss: float
    rows: int
    reliability: list[dict] = field(default_factory=list)
    classes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "brier": round(self.brier, 5), "log_loss": round(self.log_loss, 5),
            "baseline_brier": round(self.baseline_brier, 5),
            "baseline_log_loss": round(self.baseline_log_loss, 5),
            "rows": self.rows, "reliability": self.reliability, "classes": self.classes,
            "beats_baseline": self.brier < self.baseline_brier - 1e-4,
        }


def multiclass_brier(y_onehot: np.ndarray, proba: np.ndarray) -> float:
    return float(np.mean(np.sum((proba - y_onehot) ** 2, axis=1)))


def reliability_table(y: np.ndarray, p: np.ndarray, bins: int = 5) -> list[dict]:
    edges = np.linspace(0, 1, bins + 1)
    out = []
    for b in range(bins):
        mask = (p >= edges[b]) & (p < edges[b + 1] if b < bins - 1 else p <= 1.0)
        if mask.sum() == 0:
            continue
        out.append({
            "bin": f"{edges[b]:.1f}-{edges[b + 1]:.1f}",
            "mean_predicted": round(float(p[mask].mean()), 3),
            "observed": round(float(y[mask].mean()), 3),
            "count": int(mask.sum()),
        })
    return out


class Calibrator:
    """One-vs-rest isotonic calibration on a held-out slice."""

    def __init__(self) -> None:
        self.models: dict[int, IsotonicRegression] = {}

    def fit(self, proba: np.ndarray, y_idx: np.ndarray, classes: list[int]) -> "Calibrator":
        for c in classes:
            iso = IsotonicRegression(out_of_bounds="clip")
            iso.fit(proba[:, c], (y_idx == c).astype(float))
            self.models[c] = iso
        return self

    def transform(self, proba: np.ndarray) -> np.ndarray:
        cols = []
        for c in range(proba.shape[1]):
            model = self.models.get(c)
            cols.append(model.predict(proba[:, c]) if model else proba[:, c])
        arr = np.column_stack(cols)
        sums = arr.sum(axis=1, keepdims=True)
        return np.divide(arr, sums, out=np.full_like(arr, 1 / arr.shape[1]), where=sums > 0)


class DirectionModel:
    """One model for the three-way direction outcome."""

    classes = ["down", "neither", "up"]

    def __init__(self, kind: str = "logreg", calibrator: Calibrator | None = None) -> None:
        self.kind = kind
        self.model = _logreg() if kind == "logreg" else _lgbm()
        self.calibrator = calibrator
        self.version = "untrained"
        self.metrics: Metrics | None = None

    def fit(self, X: pd.DataFrame, y: pd.Series, sample_weight: np.ndarray | None = None) -> "DirectionModel":
        y_idx = np.array([self.classes.index(v) for v in y])
        if sample_weight is not None:
            self.model.fit(X, y_idx, model__sample_weight=sample_weight) if self.kind == "logreg" \
                else self.model.fit(X, y_idx, sample_weight=sample_weight)
        else:
            self.model.fit(X, y_idx)
        digest = hashlib.sha256(pd.util.hash_pandas_object(X).values.tobytes()).hexdigest()[:12]
        self.version = f"{self.kind}-{len(X)}-{digest}"
        return self

    def raw_proba(self, X: pd.DataFrame) -> np.ndarray:
        proba = self.model.predict_proba(X)
        # Keep a full three-column matrix even if a training fold lacks a class.
        full = np.zeros((len(X), len(self.classes)))
        for j, cls in enumerate(self.model.classes_):
            full[:, int(cls)] = proba[:, j]
        return full

    def predict_proba(self, X: pd.DataFrame) -> np.ndarray:
        p = self.raw_proba(X)
        return self.calibrator.transform(p) if self.calibrator else p


def train_with_calibration(X: pd.DataFrame, y: pd.Series, kind: str,
                           cal_fraction: float = 0.2, seed: int = 7) -> DirectionModel:
    n = len(X)
    cut = max(int(n * (1 - cal_fraction)), int(n * 0.6))
    X_tr, y_tr = X.iloc[:cut], y.iloc[:cut]
    X_cal, y_cal = X.iloc[cut:], y.iloc[cut:]
    model = DirectionModel(kind).fit(X_tr, y_tr)
    cal = Calibrator().fit(model.raw_proba(X_cal), np.array([DirectionModel.classes.index(v) for v in y_cal]),
                           list(range(len(DirectionModel.classes))))
    model.calibrator = cal
    return model


def evaluate(model: DirectionModel, X: pd.DataFrame, y: pd.Series,
             baseline_proba: np.ndarray) -> Metrics:
    proba = model.predict_proba(X)
    y_idx = np.array([DirectionModel.classes.index(v) for v in y])
    onehot = np.eye(len(DirectionModel.classes))[y_idx]
    brier = multiclass_brier(onehot, proba)
    brier_base = multiclass_brier(onehot, baseline_proba)
    try:
        ll = log_loss(y_idx, proba, labels=[0, 1, 2])
        ll_base = log_loss(y_idx, baseline_proba, labels=[0, 1, 2])
    except ValueError:
        ll = ll_base = float("nan")
    top = proba.argmax(axis=1)
    top_p = proba.max(axis=1)
    top_correct = (top == y_idx).astype(int)
    return Metrics(
        brier=brier, log_loss=float(ll), baseline_brier=brier_base,
        baseline_log_loss=float(ll_base), rows=len(X),
        reliability=reliability_table(top_correct, top_p),
        classes=DirectionModel.classes,
    )


def walk_forward_direction(X: pd.DataFrame, y: pd.Series, times: pd.Series,
                           horizon: int = 4, folds: int = 4,
                           locked_months: int = 12, use_lgbm: bool = True) -> dict:
    """Expanding-window walk-forward. The newest locked months are used once, at the end."""
    if len(X) < 300:
        return {"ok": False, "reason": "Not enough rows for a walk-forward test (need 300)."}
    times = pd.to_datetime(times, utc=True)
    lock_cut = times.iloc[-1] - pd.DateOffset(months=locked_months)
    train_mask = times < lock_cut
    lock_mask = times >= lock_cut
    if train_mask.sum() < 300 or lock_mask.sum() < 50:
        # Small dataset: use 70/30 in time order, still purged.
        split = int(len(X) * 0.7)
        train_mask = pd.Series(False, index=X.index)
        train_mask.iloc[:split] = True
        lock_mask = ~train_mask
        lock_cut = times.iloc[split]
    X_tr_all, y_tr_all = X[train_mask], y[train_mask]
    n = len(X_tr_all)
    fold_size = max(50, n // (folds + 1))
    preds = {"logreg": [], "lgbm": [], "baseline": []}
    truth: list[str] = []
    fold_reports = []
    for f in range(folds):
        test_start = fold_size * (f + 1)
        train_end = test_start - horizon  # purge + embargo
        if train_end < 150:
            continue
        test_end = min(test_start + fold_size, n)
        X_train, y_train = X_tr_all.iloc[:train_end], y_tr_all.iloc[:train_end]
        X_test, y_test = X_tr_all.iloc[test_start:test_end], y_tr_all.iloc[test_start:test_end]
        if len(X_test) == 0:
            continue
        base = np.tile(np.array([np.mean(y_train == c) for c in DirectionModel.classes]), (len(X_test), 1))
        preds["baseline"].append(base)
        for kind in ("logreg", "lgbm"):
            if kind == "lgbm" and (not use_lgbm or not HAS_LGBM):
                continue
            m = train_with_calibration(X_train, y_train, kind)
            preds[kind].append(m.predict_proba(X_test))
        truth.extend(y_test.tolist())
        fold_reports.append({"fold": f, "train_rows": len(X_train), "test_rows": len(X_test)})
    if not truth:
        return {"ok": False, "reason": "No usable folds."}
    y_true = pd.Series(truth)
    y_idx = np.array([DirectionModel.classes.index(v) for v in y_true])
    onehot = np.eye(3)[y_idx]
    report: dict[str, Any] = {"ok": True, "folds": fold_reports, "rows": len(y_true),
                              "locked_rows": int(lock_mask.sum()), "models": {}}
    baseline = np.vstack(preds["baseline"])
    report["baseline"] = {
        "brier": round(multiclass_brier(onehot, baseline), 5),
        "log_loss": round(float(log_loss(y_idx, baseline, labels=[0, 1, 2])), 5),
    }
    for kind in ("logreg", "lgbm"):
        if not preds[kind]:
            continue
        p = np.vstack(preds[kind])
        top = p.argmax(axis=1)
        report["models"][kind] = {
            "brier": round(multiclass_brier(onehot, p), 5),
            "log_loss": round(float(log_loss(y_idx, p, labels=[0, 1, 2])), 5),
            "accuracy": round(float((top == y_idx).mean()), 4),
            "reliability": reliability_table((top == y_idx).astype(int), p.max(axis=1)),
        }
    best = min(report["models"], key=lambda k: report["models"][k]["brier"], default=None)
    if best:
        report["selected"] = best
        report["edge"] = report["models"][best]["brier"] < report["baseline"]["brier"] - 1e-4
        report["edge_note"] = (
            f"{best} beats the historical-frequency baseline out of sample."
            if report["edge"] else
            "No model beat the baseline out of sample, so this market shows NO EDGE."
        )
    else:
        report["selected"] = None
        report["edge"] = False
        report["edge_note"] = "LightGBM is unavailable and logistic regression did not run."
    return report


def shuffled_label_test(X: pd.DataFrame, y: pd.Series, horizon: int = 4, seed: int = 3) -> dict:
    rng = np.random.default_rng(seed)
    y_shuffled = pd.Series(rng.permutation(y.to_numpy()), index=y.index)
    report = walk_forward_direction(X, y_shuffled, pd.Series(range(len(X))), horizon=horizon,
                                    folds=2, locked_months=0, use_lgbm=False)
    if not report.get("ok"):
        return {"ok": False, "reason": report.get("reason")}
    return {"ok": True, "edge": bool(report.get("edge")), "report": report}


def _model_digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def model_paths(path) -> tuple[Path, Path]:
    p = Path(path)
    return p, p.with_name(p.name + ".sha256")


def save_model(model: Any, path) -> None:
    """Save a model with a SHA-256 sidecar so tampering is detected on load."""
    data = pickle.dumps(model, protocol=pickle.HIGHEST_PROTOCOL)
    p, side = model_paths(path)
    p.write_bytes(data)
    side.write_text(_model_digest(data), encoding="utf-8")


def load_model(path):
    """Load only when the SHA-256 hash sidecar matches the file."""
    p, side = model_paths(path)
    if not side.exists():
        raise ValueError("Model hash file is missing; the model was not loaded.")
    data = p.read_bytes()
    expected = side.read_text(encoding="utf-8").strip()
    if _model_digest(data) != expected:
        raise ValueError("Model hash check failed; the file was changed.")
    return pickle.loads(data)
