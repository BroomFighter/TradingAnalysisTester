"""Optional X (Twitter) collection with the official API only and a hard budget.

Price checked on 14 December 2026: $0.005 per post read, 3 million post reads a
month. Default budget $25, about 5,000 posts or about 165 posts a day.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

import yaml

from backend.config import AppConfig, ROOT
from backend.db import Database
from backend.data.http import FeedError, HttpClient
from backend.sentiment import is_spam, safe_display, score_text
from backend.timeutil import now_utc

API = "https://api.x.com/2"


class XBudgetExceeded(RuntimeError):
    pass


class XService:
    def __init__(self, cfg: AppConfig, db: Database) -> None:
        self.cfg = cfg
        self.db = db
        self.token = cfg.env.get("X_BEARER_TOKEN", "").strip()
        self.http = HttpClient(per_minute=10)
        self.sources = yaml.safe_load((ROOT / "x_sources.yaml").read_text(encoding="utf-8"))
        self.last_error: str | None = None
        self._ensure_table()

    def _ensure_table(self) -> None:
        self.db.conn.executescript("""
        CREATE TABLE IF NOT EXISTS x_posts (
            id TEXT PRIMARY KEY, author TEXT, created_at TEXT, text TEXT,
            symbols TEXT, sentiment REAL, source TEXT, fetched_at TEXT
        );
        """)
        self.db.conn.commit()

    @property
    def enabled(self) -> bool:
        return bool(self.cfg.x.get("enabled")) and bool(self.token)

    def budget(self) -> dict:
        month = now_utc().strftime("%Y-%m")
        rows = self.db.query("SELECT * FROM x_usage WHERE day LIKE ?", (month + "%",))
        spent = sum(r["cost_usd"] for r in rows)
        posts = sum(r["posts_read"] for r in rows)
        today = now_utc().strftime("%Y-%m-%d")
        today_row = self.db.one("SELECT * FROM x_usage WHERE day=?", (today,)) or {"posts_read": 0, "cost_usd": 0}
        monthly = float(self.cfg.x["monthly_budget_usd"])
        per_post = float(self.cfg.x["post_cost_usd"])
        daily_cap = int(self.cfg.x["daily_max_posts"])
        return {
            "enabled": self.enabled,
            "price_per_post_usd": per_post,
            "monthly_budget_usd": monthly,
            "spent_usd": round(spent, 4),
            "posts_this_month": posts,
            "remaining_usd": round(max(0.0, monthly - spent), 4),
            "max_posts_by_budget": int((monthly - spent) / per_post) if per_post else 0,
            "today_posts": today_row["posts_read"],
            "daily_cap": daily_cap,
            "remaining_today": max(0, daily_cap - int(today_row["posts_read"])),
            "note": ("Set X_BEARER_TOKEN and x.enabled=true to collect posts. "
                     "The collector stops at the budget and the daily cap."),
        }

    def _charge(self, posts: int) -> None:
        """Check and record spending before any read is made."""
        budget = self.budget()
        cost = posts * float(self.cfg.x["post_cost_usd"])
        if budget["spent_usd"] + cost > budget["monthly_budget_usd"]:
            raise XBudgetExceeded("Monthly X budget would be exceeded; collection stopped.")
        if budget["today_posts"] + posts > budget["daily_cap"]:
            raise XBudgetExceeded("Daily X post cap would be exceeded; collection stopped.")
        day = now_utc().strftime("%Y-%m-%d")
        self.db.execute(
            """INSERT INTO x_usage(day, posts_read, cost_usd, requests) VALUES (?,?,?,1)
               ON CONFLICT(day) DO UPDATE SET posts_read=posts_read+?,
               cost_usd=cost_usd+?, requests=requests+1""",
            (day, posts, cost, posts, cost),
        )

    async def collect(self, cashtags: list[str] | None = None) -> dict:
        if not self.enabled:
            return {"ok": False, "error": "X is disabled. It is optional and off by default."}
        if not self.token:
            return {"ok": False, "error": "X_BEARER_TOKEN is not set."}
        headers = {"Authorization": f"Bearer {self.token}"}
        collected = 0
        try:
            for cashtag in (cashtags or []):
                query = f"({cashtag}) -is:retweet lang:en"
                data = await self.http.get_json(f"{API}/tweets/search/recent", params={
                    "query": query, "max_results": 10,
                    "tweet.fields": "created_at,author_id,text",
                }, headers=headers)
                posts = (data or {}).get("data") or []
                self._charge(len(posts))
                collected += self._store(posts, f"cashtag:{cashtag}")
            for account in self.sources.get("accounts", []):
                since = self._since(f"user:{account['id']}")
                params = {
                    "max_results": 5, "tweet.fields": "created_at,author_id,text",
                    "exclude": "retweets,replies",
                }
                if since:
                    params["since_id"] = since
                data = await self.http.get_json(f"{API}/users/{account['id']}/tweets",
                                                params=params, headers=headers)
                posts = (data or {}).get("data") or []
                self._charge(len(posts))
                collected += self._store(posts, str(account.get("label", "account")))
                newest = (data or {}).get("meta", {}).get("newest_id")
                if newest:
                    self._set_since(f"user:{account['id']}", newest)
        except XBudgetExceeded as exc:
            return {"ok": False, "error": str(exc), "collected": collected, "budget": self.budget()}
        except FeedError as exc:
            self.last_error = str(exc)
            return {"ok": False, "error": str(exc), "collected": collected, "budget": self.budget()}
        return {"ok": True, "collected": collected, "budget": self.budget()}

    def _store(self, posts: list[dict], source: str) -> int:
        saved = 0
        for post in posts:
            text = post.get("text", "")
            if is_spam(text):
                continue
            sentiment = score_text(text)
            try:
                self.db.execute(
                    """INSERT OR IGNORE INTO x_posts
                       (id, author, created_at, text, symbols, sentiment, source, fetched_at)
                       VALUES (?,?,?,?,?,?,?,?)""",
                    (post["id"], post.get("author_id", ""), post.get("created_at", ""),
                     safe_display(text), "", sentiment["score"], source, now_utc().isoformat()),
                )
                saved += 1
            except Exception:  # noqa: BLE001
                continue
        return saved

    def _since(self, key: str) -> str | None:
        row = self.db.one("SELECT since_id FROM x_since WHERE source=?", (key,))
        return row["since_id"] if row else None

    def _set_since(self, key: str, value: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO x_since(source, since_id) VALUES (?,?)", (key, value))

    def summary(self) -> dict:
        rows = self.db.query(
            "SELECT COUNT(*) AS n, AVG(sentiment) AS avg FROM x_posts WHERE created_at >= ?",
            ((now_utc().replace(hour=0, minute=0, second=0, microsecond=0)).isoformat(),))
        first = self.db.one("SELECT MIN(fetched_at) AS first FROM x_posts")
        months = 0.0
        if first and first.get("first"):
            try:
                start = datetime.fromisoformat(first["first"])
                months = (now_utc() - start).days / 30.4
            except ValueError:
                months = 0.0
        return {
            "posts_today": rows[0]["n"] if rows else 0,
            "average_sentiment": round(rows[0]["avg"], 4) if rows and rows[0]["avg"] is not None else None,
            "months_collected": round(months, 2),
            "proven": months >= 6,
            "label": "USABLE SIGNAL" if months >= 6 else "NOT YET PROVEN",
            "note": ("X measures are display-only until at least 6 months are collected and they improve "
                     "out-of-sample results over price alone."),
        }
