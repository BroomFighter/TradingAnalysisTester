"""Environment settings. Keys stay in .env and are never written to the database."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Optional

from dotenv import load_dotenv

DEFAULT_TOKEN = "change-me-to-a-long-random-string"


@dataclass
class Settings:
    api_key: Optional[str] = None
    secret_key: Optional[str] = None
    dashboard_token: Optional[str] = None
    allowed_origins: list[str] = field(default_factory=lambda: ["http://127.0.0.1:8000", "http://localhost:8000"])
    config_path: str = "config.yaml"
    runtime_dir: str = "runtime"
    host: str = "127.0.0.1"
    port: int = 8000

    @property
    def has_broker_keys(self) -> bool:
        return bool(self.api_key and self.secret_key)

    @property
    def missing_broker_keys(self) -> list[str]:
        missing = []
        if not self.api_key:
            missing.append("ALPACA_API_KEY")
        if not self.secret_key:
            missing.append("ALPACA_SECRET_KEY")
        return missing

    def dashboard_token_ready(self) -> bool:
        return bool(self.dashboard_token and self.dashboard_token != DEFAULT_TOKEN and len(self.dashboard_token) >= 16)


def load_settings(env: Optional[Mapping[str, str]] = None, *, load_env_file: bool = True, env_file: str = ".env") -> Settings:
    if env is None:
        if load_env_file and Path(env_file).exists():
            load_dotenv(env_file, override=False)
        env = os.environ
    allowed_raw = env.get("ALLOWED_ORIGINS", "http://127.0.0.1:8000,http://localhost:8000")
    origins = [origin.strip() for origin in str(allowed_raw).split(",") if origin.strip()]
    try:
        port = int(env.get("QQQ_PORT", "8000"))
    except ValueError:
        port = 8000
    return Settings(
        api_key=(env.get("ALPACA_API_KEY") or "").strip() or None,
        secret_key=(env.get("ALPACA_SECRET_KEY") or "").strip() or None,
        dashboard_token=(env.get("DASHBOARD_TOKEN") or "").strip() or None,
        allowed_origins=origins,
        config_path=(env.get("QQQ_CONFIG") or "config.yaml").strip(),
        runtime_dir=(env.get("QQQ_RUNTIME_DIR") or "runtime").strip(),
        host=(env.get("QQQ_HOST") or "127.0.0.1").strip(),
        port=port,
    )


def require_dashboard_token(settings: Settings) -> str:
    if not settings.dashboard_token_ready():
        raise ValueError(
            "DASHBOARD_TOKEN is missing, too short, or still the example value. "
            "Set a long random value in .env before starting the website."
        )
    return str(settings.dashboard_token)
