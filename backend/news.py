"""News from GDELT, Finnhub and central-bank RSS feeds. No Reddit or StockTwits."""
from __future__ import annotations

import asyncio
import html
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from typing import Any

from backend.config import AppConfig
from backend.data.finnhub import FinnhubAdapter
from backend.data.http import FeedError, HttpClient
from backend.db import Database
from backend.sentiment import is_spam, score_text
from backend.timeutil import UTC, now_utc

GDELT = "https://api.gdeltproject.org/api/v2/doc/doc"
RSS_FEEDS = {
    "Federal Reserve": "https://www.federalreserve.gov/feeds/press_all.xml",
    "ECB": "https://www.ecb.europa.eu/rss/press.html",
    "Bank of England": "https://www.bankofengland.co.uk/rss/news",
}
QUERIES = {
    "forex": "(dollar OR euro OR yen) AND (inflation OR central bank)",
    "metals": "(gold OR silver) AND (prices OR inflation OR Fed)",
    "indices": "(stocks OR \"S&P 500\" OR Nasdaq) AND (markets OR earnings)",
    "crypto": "(bitcoin OR ethereum OR crypto) AND (prices OR ETF OR regulation)",
    "stocks": "(\"stock market\" OR earnings) AND (Wall Street)",
}


class NewsService:
    def __init__(self, cfg: AppConfig, db: Database) -> None:
        self.cfg = cfg
        self.db = db
        self.http = HttpClient(per_minute=20)
        self.finnhub = FinnhubAdapter(cfg.env.get("FINNHUB_API_KEY", ""))
        self.last_error: str | None = None

    async def _gdelt(self, market: str, query: str) -> list[dict]:
        try:
            data = await asyncio.wait_for(self.http.get_json(GDELT, params={
                "query": query, "format": "json", "mode": "artlist",
                "maxrecords": 20, "timespan": "1d", "sort": "datedesc",
            }, retries=0), timeout=10)
        except (FeedError, asyncio.TimeoutError) as exc:
            self.last_error = f"GDELT {market}: {type(exc).__name__}"
            return []
        return [{
            "source": "GDELT", "title": a.get("title", ""),
            "url": a.get("url"), "published_at": a.get("seendate"),
            "symbols": [], "market": market,
        } for a in (data or {}).get("articles", [])]

    async def _rss(self, name: str, url: str) -> list[dict]:
        try:
            text = await asyncio.wait_for(self.http.get_text(url, retries=0), timeout=8)
            return self._parse_rss(name, text)
        except (FeedError, asyncio.TimeoutError):
            return []

    async def collect(self) -> dict:
        tasks = [self._gdelt(m, q) for m, q in QUERIES.items()]
        tasks += [self._rss(n, u) for n, u in RSS_FEEDS.items()]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        items: list[dict] = []
        for result in results:
            if isinstance(result, list):
                items.extend(result)
            elif isinstance(result, Exception):
                self.last_error = f"news: {type(result).__name__}"
        saved = 0
        for item in items:
            title = item["title"]
            if not title or is_spam(title):
                continue
            sentiment = score_text(title)
            try:
                self.db.execute(
                    """INSERT OR IGNORE INTO news
                       (source, title, url, published_at, symbols, sentiment, created_at)
                       VALUES (?,?,?,?,?,?,?)""",
                    (item["source"], title[:500], item.get("url"), item.get("published_at"),
                     ",".join(item.get("symbols", [])), sentiment["score"], now_utc().isoformat()),
                )
                saved += 1
            except Exception:  # noqa: BLE001
                continue
        return {"ok": True, "items": saved, "error": self.last_error}

    def _parse_rss(self, source: str, text: str) -> list[dict]:
        out = []
        try:
            root = ET.fromstring(text)
        except ET.ParseError:
            return out
        for item in root.iter("item"):
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            published = (item.findtext("pubDate") or "").strip()
            if title:
                out.append({"source": source, "title": html.unescape(re.sub("<[^>]+>", "", title)),
                            "url": link, "published_at": published, "symbols": [], "market": "central banks"})
        return out

    def recent(self, limit: int = 50) -> list[dict]:
        rows = self.db.query("SELECT * FROM news ORDER BY id DESC LIMIT ?", (limit,))
        for row in rows:
            row["title"] = html.escape(row["title"])
        return rows
