"""Prediction tests: break-even formula, shuffled labels, causal features."""
from __future__ import annotations

import numpy as np
import pandas as pd

from backend.backtest.metrics import break_even
from backend.predict.features import feature_frame
from backend.predict.model import shuffled_label_test, walk_forward_direction
from tests.conftest import enriched, make_h1, make_h4


def test_break_even_formula():
    assert round(break_even(1.4, 1.1), 2) == 0.44


def test_break_even_none_when_no_loss():
    assert break_even(1.4, 0.0) is None


def test_shuffled_labels_show_no_edge(cfg):
    h1_raw = make_h1(900, seed=3, trend=0.0, noise=0.002)
    h1, h4 = enriched(h1_raw, make_h4(h1_raw), cfg)
    X = feature_frame(h1)
    labels = []
    for i in range(len(h1)):
        if i < 220 or i >= len(h1) - 4:
            labels.append(None)
        else:
            labels.append("up" if h1["close"].iloc[i + 2] > h1["close"].iloc[i] else "down")
    mask = pd.Series(labels).notna().to_numpy()
    X = X[mask].dropna()
    y = pd.Series([v for v in labels if v is not None]).iloc[: len(X)]
    # Shuffle labels and test with the same walk-forward gate.
    from backend.predict.model import DirectionModel, train_with_calibration, evaluate
    rng = np.random.default_rng(9)
    y_shuffled = pd.Series(rng.permutation(y.to_numpy()), index=X.index)
    split = int(len(X) * 0.7)
    model = train_with_calibration(X.iloc[:split], y_shuffled.iloc[:split], "logreg")
    base = np.tile(np.array([np.mean(y_shuffled.iloc[:split] == c) for c in DirectionModel.classes]),
                   (len(X) - split, 1))
    metrics = evaluate(model, X.iloc[split:], y_shuffled.iloc[split:], base)
    assert metrics.brier >= metrics.baseline_brier - 0.01


def test_later_data_does_not_change_earlier_features(cfg):
    h1_raw = make_h1(700, seed=8)
    h1, h4 = enriched(h1_raw, make_h4(h1_raw), cfg)
    full = feature_frame(h1)
    cut_idx = 500
    h1_cut, h4_cut = enriched(h1_raw.iloc[: cut_idx + 1],
                              make_h4(h1_raw.iloc[: cut_idx + 1]), cfg)
    cut = feature_frame(h1_cut)
    pd.testing.assert_series_equal(full.iloc[cut_idx], cut.iloc[cut_idx])
    # And the same for a few earlier rows.
    for i in (300, 400, 450):
        pd.testing.assert_series_equal(full.iloc[i], cut.iloc[i])
