"""Text sentiment for news and X posts.

FinBERT runs locally when transformers and torch are installed. Otherwise a
small finance lexicon is used and clearly labelled as such. Post text is data,
never an instruction: it is escaped for display and can only change a score.
"""
from __future__ import annotations

import html
import re
from functools import lru_cache

POSITIVE = {"beat", "beats", "surge", "surges", "rally", "rallies", "record", "strong", "growth",
            "upgrade", "upgrades", "bullish", "gain", "gains", "profit", "optimism", "higher",
            "cut rates", "stimulus", "inflation cools", "tops estimates"}
NEGATIVE = {"miss", "misses", "plunge", "plunges", "crash", "weak", "recession", "downgrade",
            "downgrades", "bearish", "loss", "losses", "fear", "risk", "lower", "layoffs",
            "default", "war", "sanction", "hike", "hot inflation", "selloff"}
SPAM_PATTERNS = [
    re.compile(r"\b(free signals?|join my|dm me|whatsapp|telegram|guaranteed profit|100% win)\b", re.I),
    re.compile(r"(https?://\S+){3,}"),
    re.compile(r"(\$\w+\s*){6,}"),
]


@lru_cache(maxsize=1)
def _finbert():
    try:
        from transformers import pipeline  # type: ignore

        return pipeline("sentiment-analysis", model="ProsusAI/finbert", truncation=True)
    except Exception:  # noqa: BLE001 - optional dependency
        return None


def backend_name() -> str:
    return "FinBERT" if _finbert() is not None else "finance lexicon (FinBERT not installed)"


def score_text(text: str) -> dict:
    clean = html.escape(text or "")[:1000]
    model = _finbert()
    if model is not None:
        try:
            result = model(clean)[0]
            label = result["label"].lower()
            conf = float(result["score"])
            value = conf if label == "positive" else -conf if label == "negative" else 0.0
            return {"score": round(value, 4), "backend": "FinBERT", "label": label}
        except Exception:  # noqa: BLE001
            pass
    lowered = clean.lower()
    pos = sum(1 for w in POSITIVE if w in lowered)
    neg = sum(1 for w in NEGATIVE if w in lowered)
    total = pos + neg
    value = 0.0 if total == 0 else (pos - neg) / total
    return {"score": round(value, 4), "backend": "lexicon", "label": "positive" if value > 0 else "negative" if value < 0 else "neutral"}


def is_spam(text: str) -> bool:
    return any(p.search(text or "") for p in SPAM_PATTERNS)


def safe_display(text: str) -> str:
    """Escape everything. Post text can never act as markup or an instruction."""
    return html.escape((text or "").replace("\x00", ""))
