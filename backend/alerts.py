"""Alerts: browser + sound by default; Telegram and Discord are off by default."""
from __future__ import annotations

from typing import Any

from backend.config import AppConfig
from backend.data.http import HttpClient
from backend.db import Database
from backend.security import redact
from backend.timeutil import now_utc


class AlertService:
    def __init__(self, cfg: AppConfig, db: Database) -> None:
        self.cfg = cfg
        self.db = db
        self.http = HttpClient(per_minute=20)
        self.last_error: str | None = None

    async def send(self, kind: str, message: str, payload: dict | None = None) -> dict:
        self.db.log_alert(kind, message, payload)
        sent: list[str] = ["browser"]
        if self.cfg.alerts.get("sound_enabled", True):
            sent.append("sound")
        if self.cfg.alerts.get("telegram_enabled") and self.cfg.has_key("TELEGRAM_BOT_TOKEN"):
            token = self.cfg.env["TELEGRAM_BOT_TOKEN"]
            chat = self.cfg.env.get("TELEGRAM_CHAT_ID", "")
            if chat:
                try:
                    await self.http.get_json(
                        f"https://api.telegram.org/bot{token}/sendMessage",
                        params={"chat_id": chat, "text": message[:4000]},
                    )
                    sent.append("telegram")
                except Exception as exc:  # noqa: BLE001
                    self.last_error = redact(str(exc))
        if self.cfg.alerts.get("discord_enabled") and self.cfg.has_key("DISCORD_WEBHOOK_URL"):
            try:
                url = self.cfg.env["DISCORD_WEBHOOK_URL"]
                client = await self.http._get()  # noqa: SLF001 - shared client
                await client.post(url, json={"content": message[:1900]})
                sent.append("discord")
            except Exception as exc:  # noqa: BLE001
                self.last_error = redact(str(exc))
        return {"sent": sent, "at": now_utc().isoformat(), "error": self.last_error}

    def recent(self, limit: int = 50) -> list[dict[str, Any]]:
        return self.db.query("SELECT * FROM alerts ORDER BY id DESC LIMIT ?", (limit,))
