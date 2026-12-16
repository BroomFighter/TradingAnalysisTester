"""Economic calendar from the free ForexFactory weekly JSON feed.

Forecast and previous values only. If the feed is unavailable the calendar is
marked unavailable, and FX, metals and indices signals are blocked.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from backend.data.http import FeedError, HttpClient
from backend.timeutil import DUBAI, UTC, now_utc

THIS_WEEK = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
NEXT_WEEK = "https://nfs.faireconomy.media/ff_calendar_nextweek.json"

CURRENCY_MAP = {
    "USD": ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "NZDUSD",
            "XAUUSD", "XAGUSD", "USOIL", "US30", "NAS100", "SPX500", "BTC", "ETH"],
    "EUR": ["EURUSD", "EURJPY", "GER40"],
    "GBP": ["GBPUSD", "GBPJPY"],
    "JPY": ["USDJPY", "EURJPY", "GBPJPY"],
    "AUD": ["AUDUSD"],
    "CAD": ["USDCAD", "USOIL"],
    "CHF": ["USDCHF"],
    "NZD": ["NZDUSD"],
    "CNY": ["XAUUSD", "USOIL", "AUDUSD"],
}


class CalendarService:
    def __init__(self, cache_path: Path) -> None:
        self.cache_path = cache_path
        self.http = HttpClient(per_minute=6)
        self.events: list[dict] = []
        self.fetched_at: datetime | None = None
        self.error: str | None = None
        self._load_cache()

    def _load_cache(self) -> None:
        if self.cache_path.exists():
            try:
                payload = json.loads(self.cache_path.read_text(encoding="utf-8"))
                self.events = payload.get("events", [])
                self.fetched_at = datetime.fromisoformat(payload["fetched_at"]) if payload.get("fetched_at") else None
            except (json.JSONDecodeError, KeyError):
                self.events = []

    def _save_cache(self) -> None:
        payload = {"events": self.events, "fetched_at": self.fetched_at.isoformat() if self.fetched_at else None}
        self.cache_path.write_text(json.dumps(payload), encoding="utf-8")

    @property
    def available(self) -> bool:
        return bool(self.events) and self.fetched_at is not None

    @property
    def freshness_minutes(self) -> float | None:
        if not self.fetched_at:
            return None
        return (now_utc() - self.fetched_at).total_seconds() / 60

    async def refresh(self) -> dict:
        events: list[dict] = []
        errors = []
        for url in (THIS_WEEK, NEXT_WEEK):
            try:
                data = await self.http.get_json(url)
                events.extend(self._parse(data))
            except FeedError as exc:
                errors.append(str(exc))
        if events:
            self.events = sorted(events, key=lambda e: e["time"])
            self.fetched_at = now_utc()
            self.error = None
            self._save_cache()
        else:
            self.error = "; ".join(errors) or "Calendar feed returned no events"
        return {"ok": bool(events), "count": len(self.events), "error": self.error}

    def _parse(self, data: Any) -> list[dict]:
        out = []
        if not isinstance(data, list):
            return out
        for item in data:
            try:
                when = datetime.fromisoformat(item["date"])
                if when.tzinfo is None:
                    when = when.replace(tzinfo=timezone.utc)
            except (KeyError, ValueError):
                continue
            impact = str(item.get("impact", "")).strip().title()
            if impact not in {"High", "Medium", "Low", "Holiday"}:
                continue
            out.append({
                "title": item.get("title", "Untitled event"),
                "country": item.get("country", ""),
                "time": when.astimezone(UTC).isoformat(),
                "time_dubai": when.astimezone(DUBAI).strftime("%a %d %b %H:%M"),
                "impact": impact,
                "forecast": item.get("forecast") or "",
                "previous": item.get("previous") or "",
                "actual": "",  # feed does not provide it before release
                "symbols": CURRENCY_MAP.get(item.get("country", ""), []),
            })
        return out

    def upcoming(self, hours: int = 24, impact: str | None = "High", now: datetime | None = None) -> list[dict]:
        now = now or now_utc()
        end = now + timedelta(hours=hours)
        out = []
        for e in self.events:
            when = datetime.fromisoformat(e["time"])
            if now - timedelta(minutes=5) <= when <= end and (impact is None or e["impact"] == impact):
                out.append(e)
        return out

    def events_for(self, symbol: str, hours: int = 24) -> list[dict]:
        return [e for e in self.upcoming(hours=hours, impact=None) if symbol in e["symbols"]]

    def is_blocked(self, symbol: str, window_minutes: int = 30, now: datetime | None = None) -> tuple[bool, dict | None]:
        now = now or now_utc()
        for e in self.events:
            if e["impact"] != "High" or symbol not in e["symbols"]:
                continue
            when = datetime.fromisoformat(e["time"])
            if abs((when - now).total_seconds()) <= window_minutes * 60:
                return True, e
        return False, None
