"""Local-only security: Host/Origin checks, input validation, secret redaction."""
from __future__ import annotations

import re
from urllib.parse import urlparse

ALLOWED_HOSTS = {"127.0.0.1", "localhost", "::1"}
ALLOWED_ORIGINS = {
    "http://127.0.0.1:8000",
    "http://localhost:8000",
    "http://127.0.0.1:5173",
    "http://localhost:5173",
}
SYMBOL_RE = re.compile(r"^[A-Z0-9]{2,15}$")
TIMEFRAMES = {"M5", "M15", "H1", "H4", "D1"}

SECRET_KEYS = (
    "TWELVEDATA_API_KEY", "FINNHUB_API_KEY", "APCA_API_KEY_ID", "APCA_API_SECRET_KEY",
    "X_BEARER_TOKEN", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "DISCORD_WEBHOOK_URL",
    "OPENAI_API_KEY", "apikey", "token", "secret",
)


def host_allowed(host_header: str | None) -> bool:
    if not host_header:
        return False
    hostname = host_header.rsplit(":", 1)[0].strip("[]").lower()
    return hostname in ALLOWED_HOSTS


def origin_allowed(origin: str | None) -> bool:
    # No Origin header = same-origin navigation or curl; allow it on loopback only.
    if not origin:
        return True
    parsed = urlparse(origin)
    if parsed.scheme not in {"http", "https"}:
        return False
    if parsed.hostname not in ALLOWED_HOSTS:
        return False
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    return port in {8000, 5173}


def redact(text: str) -> str:
    """Remove anything that looks like an API key from log lines."""
    out = text
    for key in SECRET_KEYS:
        out = re.sub(rf"({re.escape(key)}[=:\s]+)\S+", r"\1***", out, flags=re.IGNORECASE)
    out = re.sub(r"([?&](?:api_?key|token|apikey)=)[^&\s]+", r"\1***", out, flags=re.IGNORECASE)
    out = re.sub(r"Bearer\s+[A-Za-z0-9\-_\.]+", "Bearer ***", out)
    return out


def valid_symbol(symbol: str) -> bool:
    return bool(SYMBOL_RE.match(symbol))


def validate_tf(tf: str) -> str:
    if tf not in TIMEFRAMES:
        raise ValueError(f"timeframe must be one of {sorted(TIMEFRAMES)}")
    return tf
