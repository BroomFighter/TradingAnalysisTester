"""FastAPI dashboard and read-only JSON API.

Security model:
  * Bind to 127.0.0.1 by default (set by the uvicorn command, never 0.0.0.0 here).
  * The static HTML shell has no data and is public so a browser can load it.
  * Every /api/* endpoint requires Authorization: Bearer <DASHBOARD_TOKEN>.
  * Commands require X-Confirm: yes and are queued as files in runtime/control.
  * Only browser origins listed in ALLOWED_ORIGINS are accepted.
  * The SQLite connection is read-only. The website never writes the database.
  * Alpaca keys are never read into responses. No settings or secrets are returned.
  * A strict Content-Security-Policy and security headers are on every response.
"""

from __future__ import annotations

import json
import math
import secrets
import threading
import time
from collections import deque
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Callable, Literal, Optional

from fastapi import Depends, FastAPI, HTTPException, Path as ApiPath, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from bot.clock import dual_time, ensure_utc, utc_now
from bot.models import D
from bot.safety import write_control_command
from bot.settings import Settings, load_settings, require_dashboard_token
from bot.store import Store

STATIC_DIR = Path(__file__).resolve().parent / "static"
MAX_BODY_BYTES = 4096


class SlidingWindowLimiter:
    """In-memory per-client request limiter. Good for one local website process."""

    def __init__(self, limit: int = 120, window_seconds: float = 60.0, monotonic: Callable[[], float] = time.monotonic):
        if limit < 1 or window_seconds <= 0:
            raise ValueError("rate limit must be positive")
        self.limit = int(limit)
        self.window_seconds = float(window_seconds)
        self._monotonic = monotonic
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def check(self, key: str) -> tuple[bool, float]:
        with self._lock:
            now = self._monotonic()
            cutoff = now - self.window_seconds
            bucket = self._hits.setdefault(key, deque())
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self.limit:
                retry_after = max(0.01, self.window_seconds - (now - bucket[0]))
                return False, retry_after
            bucket.append(now)
            return True, 0.0


class CommandBody(BaseModel):
    command: Literal["pause", "resume", "flatten"]


def _parse_json(value, default=None):
    if value is None:
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return default


def _parse_dt(value) -> Optional[datetime]:
    if not value:
        return None
    try:
        return ensure_utc(datetime.fromisoformat(str(value).replace("Z", "+00:00")))
    except ValueError:
        return None


def _epoch(value) -> Optional[int]:
    parsed = _parse_dt(value)
    return int(parsed.timestamp()) if parsed is not None else None


def _both(value) -> Optional[str]:
    parsed = _parse_dt(value)
    return dual_time(parsed) if parsed is not None else None


def _num(value, default: str = "0") -> Decimal:
    try:
        return D(value)
    except (InvalidOperation, ValueError, TypeError):
        return D(default)


def _summary_trade(row: dict) -> dict:
    detail = _parse_json(row.get("detail_json"), {}) or {}
    why = detail.get("why") or {}
    exit_info = detail.get("exit") or {}
    return {
        "id": row.get("id"),
        "status": row.get("status"),
        "session_date": row.get("session_date"),
        "signal_id": row.get("signal_id"),
        "contract_symbol": row.get("contract_symbol"),
        "direction": row.get("direction"),
        "qty": row.get("qty"),
        "entry_time": row.get("entry_time"),
        "entry_time_both": _both(row.get("entry_time")),
        "entry_price": row.get("entry_price"),
        "exit_time": row.get("exit_time"),
        "exit_time_both": _both(row.get("exit_time")),
        "exit_price": row.get("exit_price"),
        "exit_reason": row.get("exit_reason"),
        "pnl": row.get("pnl"),
        "pnl_pct": row.get("pnl_pct"),
        "r_multiple": row.get("r_multiple"),
        "entry_plain_english": why.get("plain_english"),
        "exit_plain_english": exit_info.get("plain_english"),
    }


def create_app(
    settings: Optional[Settings] = None,
    *,
    runtime_dir: Optional[str | Path] = None,
    rate_limit: int = 120,
    rate_window: float = 60.0,
    now_fn: Callable[[], datetime] = utc_now,
) -> FastAPI:
    settings = settings or load_settings()
    token = require_dashboard_token(settings)
    runtime = Path(runtime_dir) if runtime_dir is not None else Path(settings.runtime_dir)
    db_path = runtime / "qqq_pilot.db"

    app = FastAPI(
        title="QQQ Pilot API (read-only, paper only)",
        description="Read-only dashboard API for the QQQ Pilot paper-trading bot. No live trading exists.",
        version="1.0.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.settings = settings
    app.state.runtime_dir = runtime
    app.state.db_path = db_path
    app.state.token = token
    app.state.store = None
    app.state.store_lock = threading.Lock()
    app.state.limiter = SlidingWindowLimiter(rate_limit, rate_window)
    app.state.now_fn = now_fn

    def get_store() -> Store:
        with app.state.store_lock:
            if app.state.store is not None:
                return app.state.store
            if not db_path.exists():
                raise HTTPException(
                    status_code=503,
                    detail="Bot database is not created yet. Start the bot with: python -m bot run",
                )
            try:
                app.state.store = Store(db_path, read_only=True)
            except Exception as exc:
                raise HTTPException(status_code=503, detail=f"Bot database is not readable yet: {exc}") from exc
            return app.state.store

    def require_auth(request: Request) -> None:
        header = request.headers.get("authorization", "")
        if not header.lower().startswith("bearer "):
            raise HTTPException(
                status_code=401,
                detail="Missing bearer token. Send Authorization: Bearer <DASHBOARD_TOKEN>.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        supplied = header[7:].strip()
        if not supplied or not secrets.compare_digest(supplied, token):
            raise HTTPException(
                status_code=401,
                detail="Invalid dashboard token.",
                headers={"WWW-Authenticate": "Bearer"},
            )

    def current_state(store: Store) -> dict:
        if not store.table_exists("bot_state"):
            return {}
        rows = store.fetchall("SELECT key, value FROM bot_state")
        return {row["key"]: _parse_json(row["value"], row["value"]) for row in rows}

    def latest_risk(store: Store, session_date: Optional[str] = None) -> Optional[dict]:
        if not store.table_exists("risk_state"):
            return None
        if session_date:
            row = store.fetchone("SELECT snapshot_json FROM risk_state WHERE session_date=?", (session_date,))
        else:
            row = store.fetchone(
                "SELECT snapshot_json FROM risk_state ORDER BY session_date DESC, updated_at DESC LIMIT 1"
            )
        if row is None:
            return None
        return _parse_json(row.get("snapshot_json"), None)

    def is_bot_alive(state: dict, now: datetime) -> bool:
        heartbeat = _parse_dt(state.get("heartbeat"))
        if heartbeat is None:
            return False
        return (now - heartbeat).total_seconds() <= 10.0

    @app.middleware("http")
    async def security_middleware(request: Request, call_next):
        def finish(response):
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; "
                "script-src 'self' https://cdnjs.cloudflare.com; "
                "style-src 'self'; "
                "style-src-elem 'self' 'sha256-3pRED1tOXas1FXFoPb9TGCjmYe9XQsmO9OV23khV2nY='; "
                "style-src-attr 'unsafe-inline'; "
                "img-src 'self' data:; "
                "connect-src 'self'; "
                "font-src 'self'; "
                "object-src 'none'; "
                "base-uri 'none'; "
                "frame-ancestors 'none'; "
                "form-action 'self'"
            )
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["X-Frame-Options"] = "DENY"
            response.headers["Referrer-Policy"] = "no-referrer"
            response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
            path = request.url.path
            if path.startswith("/api") or path == "/health":
                response.headers["Cache-Control"] = "no-store"
            else:
                response.headers["Cache-Control"] = "no-cache"
            return response

        origin = request.headers.get("origin")
        if origin and origin not in settings.allowed_origins:
            return finish(JSONResponse({"detail": "Origin not allowed by ALLOWED_ORIGINS."}, status_code=403))

        client_key = request.client.host if request.client else "unknown"
        allowed, retry_after = app.state.limiter.check(client_key)
        if not allowed:
            response = JSONResponse(
                {"detail": "Too many requests. Slow down."},
                status_code=429,
                headers={"Retry-After": str(max(1, math.ceil(retry_after)))},
            )
            return finish(response)

        if request.method in {"POST", "PUT", "PATCH"}:
            length = request.headers.get("content-length")
            try:
                if length is not None and int(length) > MAX_BODY_BYTES:
                    return finish(JSONResponse({"detail": "Request body is too large."}, status_code=413))
            except ValueError:
                pass
        response = await call_next(request)
        return finish(response)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.allowed_origins),
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Confirm"],
        max_age=600,
    )

    # ------------------------------------------------------------------
    # Public: shell and health
    # ------------------------------------------------------------------
    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html", media_type="text/html; charset=utf-8")

    @app.get("/health")
    def health() -> dict:
        return {
            "status": "ok",
            "service": "qqq-pilot-api",
            "paper_only": True,
            "database": bool(db_path.exists()),
        }

    # ------------------------------------------------------------------
    # Protected JSON API
    # ------------------------------------------------------------------
    @app.get("/api/status", dependencies=[Depends(require_auth)])
    def api_status() -> dict:
        store = get_store()
        now = ensure_utc(now_fn())
        state = current_state(store)
        risk = latest_risk(store, state.get("session_date")) if state.get("session_date") else latest_risk(store)
        open_trade = None

        trade_row = None
        active_id = state.get("active_trade_id")
        if active_id is not None:
            trade_row = store.fetchone("SELECT * FROM trades WHERE id=?", (active_id,))
        if trade_row is None and store.table_exists("trades"):
            trade_row = store.fetchone("SELECT * FROM trades WHERE status='OPEN' ORDER BY id DESC LIMIT 1")

        if trade_row is not None:
            detail = _parse_json(trade_row.get("detail_json"), {}) or {}
            snap_row = store.fetchone(
                "SELECT * FROM trade_snapshots WHERE trade_id=? ORDER BY ts DESC, id DESC LIMIT 1",
                (trade_row["id"],),
            )
            snapshot = None
            if snap_row is not None:
                snapshot = {
                    key: value
                    for key, value in snap_row.items()
                    if key not in {"detail_json"}
                }
                snapshot["ts_both"] = _both(snap_row.get("ts"))
                snapshot["detail"] = _parse_json(snap_row.get("detail_json"), {})
            order_detail = detail.get("order") or {}
            why = detail.get("why") or {}
            open_trade = {
                "id": trade_row.get("id"),
                "status": trade_row.get("status"),
                "session_date": trade_row.get("session_date"),
                "contract_symbol": trade_row.get("contract_symbol"),
                "direction": trade_row.get("direction"),
                "qty": trade_row.get("qty"),
                "entry_time": trade_row.get("entry_time"),
                "entry_time_both": _both(trade_row.get("entry_time")),
                "entry_price": trade_row.get("entry_price"),
                "stop_plan": order_detail.get("stop_plan"),
                "entry_plain_english": why.get("plain_english"),
                "latest_snapshot": snapshot,
            }

        risk_out: dict = dict(risk or {})
        unrealized = Decimal("0")
        if open_trade and open_trade.get("latest_snapshot"):
            unrealized = _num(open_trade["latest_snapshot"].get("pnl_dollars"), "0")
        realized = _num(risk_out.get("realized_pnl"), "0")
        if not risk_out.get("daily_limit_dollars"):
            limit = _num(risk_out.get("last_equity"), "0") * D("0.01")
            risk_out["daily_limit_dollars"] = str(limit)
        risk_out["unrealized_pnl"] = str(unrealized)
        risk_out["day_pnl"] = str(realized + unrealized)
        risk_out.setdefault("realized_pnl", "0")
        risk_out.setdefault("stopped_for_day", False)

        heartbeat = _parse_dt(state.get("heartbeat"))
        return {
            "paper_only": True,
            "server_time": now.isoformat(),
            "server_time_both": dual_time(now),
            "heartbeat_both": dual_time(heartbeat) if heartbeat is not None else None,
            "bot_alive": is_bot_alive(state, now),
            "state": state,
            "risk": risk_out,
            "open_trade": open_trade,
        }

    @app.get("/api/signals", dependencies=[Depends(require_auth)])
    def api_signals(
        session_date: Optional[date] = Query(default=None, alias="date"),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict:
        store = get_store()
        if session_date is not None:
            rows = store.fetchall(
                "SELECT * FROM signals WHERE session_date=? ORDER BY ts DESC, id DESC LIMIT ?",
                (session_date.isoformat(), limit),
            )
        else:
            rows = store.fetchall("SELECT * FROM signals ORDER BY ts DESC, id DESC LIMIT ?", (limit,))
        signals = []
        for row in rows:
            signals.append(
                {
                    "id": row["id"],
                    "ts": row["ts"],
                    "ts_both": _both(row["ts"]),
                    "session_date": row["session_date"],
                    "direction": row["direction"],
                    "close": row["close"],
                    "reason": row["reason"],
                    "taken": bool(row["taken"]),
                    "detail": _parse_json(row.get("detail_json"), {}),
                }
            )
        return {"signals": signals, "count": len(signals)}

    @app.get("/api/trades", dependencies=[Depends(require_auth)])
    def api_trades(
        session_date: Optional[date] = Query(default=None, alias="date"),
        status: Optional[Literal["OPEN", "CLOSED"]] = Query(default=None),
        limit: int = Query(default=200, ge=1, le=500),
    ) -> dict:
        store = get_store()
        clauses = []
        params: list = []
        if session_date is not None:
            clauses.append("session_date=?")
            params.append(session_date.isoformat())
        if status is not None:
            clauses.append("status=?")
            params.append(status)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = store.fetchall(
            f"SELECT * FROM trades{where} ORDER BY entry_time DESC, id DESC LIMIT ?", (*params, limit)
        )
        trades = [_summary_trade(row) for row in rows]
        return {"trades": trades, "count": len(trades)}

    @app.get("/api/trades/{trade_id}", dependencies=[Depends(require_auth)])
    def api_trade_detail(trade_id: int = ApiPath(ge=1)) -> dict:
        store = get_store()
        row = store.fetchone("SELECT * FROM trades WHERE id=?", (trade_id,))
        if row is None:
            raise HTTPException(status_code=404, detail=f"Trade {trade_id} not found")
        detail = _parse_json(row.get("detail_json"), {}) or {}
        state = _parse_json(row.get("state_json"), None)

        events = []
        for event in store.fetchall("SELECT * FROM trade_events WHERE trade_id=? ORDER BY ts, id", (trade_id,)):
            events.append(
                {
                    "id": event["id"],
                    "ts": event["ts"],
                    "ts_both": _both(event["ts"]),
                    "event_type": event["event_type"],
                    "message": event["message"],
                    "detail": _parse_json(event.get("detail_json"), {}),
                }
            )

        snapshots = []
        for snap in store.fetchall("SELECT * FROM trade_snapshots WHERE trade_id=? ORDER BY ts, id", (trade_id,)):
            item = {key: value for key, value in snap.items() if key != "detail_json"}
            item["ts_both"] = _both(snap["ts"])
            item["time"] = _epoch(snap["ts"])
            item["detail"] = _parse_json(snap.get("detail_json"), {})
            snapshots.append(item)

        orders = []
        for order in store.fetchall("SELECT * FROM orders WHERE trade_id=? ORDER BY ts, id", (trade_id,)):
            item = {key: value for key, value in order.items() if key != "detail_json"}
            item["ts_both"] = _both(order.get("ts"))
            item["detail"] = _parse_json(order.get("detail_json"), {})
            orders.append(item)

        # QQQ candles with EMAs and VWAP for the chart. For a closed trade stop at the exit time.
        session_date_value = row["session_date"]
        if row.get("exit_time"):
            bar_rows = store.fetchall(
                "SELECT ts, open, high, low, close, volume, ema9, ema21, ema50, vwap FROM market_bars "
                "WHERE session_date=? AND ts <= ? ORDER BY ts",
                (session_date_value, row["exit_time"]),
            )
        else:
            bar_rows = store.fetchall(
                "SELECT ts, open, high, low, close, volume, ema9, ema21, ema50, vwap FROM market_bars "
                "WHERE session_date=? ORDER BY ts",
                (session_date_value,),
            )
        qqq_bars = []
        for bar in bar_rows:
            qqq_bars.append(
                {
                    "ts": bar["ts"],
                    "time": _epoch(bar["ts"]),
                    "open": bar["open"],
                    "high": bar["high"],
                    "low": bar["low"],
                    "close": bar["close"],
                    "volume": bar["volume"],
                    "ema9": bar["ema9"],
                    "ema21": bar["ema21"],
                    "ema50": bar["ema50"],
                    "vwap": bar["vwap"],
                }
            )

        option_series = []
        stop_changes = []
        previous_stop = None
        for snap in snapshots:
            option_series.append(
                {
                    "ts": snap["ts"],
                    "time": snap.get("time"),
                    "kind": snap.get("kind"),
                    "qqq_price": snap.get("qqq_price"),
                    "bid": snap.get("option_bid"),
                    "ask": snap.get("option_ask"),
                    "mark": snap.get("mark"),
                    "stop": snap.get("stop"),
                    "stop_rule": snap.get("stop_rule"),
                    "peak": snap.get("peak"),
                    "pnl_dollars": snap.get("pnl_dollars"),
                    "pnl_pct": snap.get("pnl_pct"),
                    "distance_to_stop": snap.get("distance_to_stop"),
                }
            )
            if snap.get("stop") is not None and str(snap.get("stop")) != previous_stop:
                stop_changes.append(
                    {
                        "ts": snap["ts"],
                        "time": snap.get("time"),
                        "stop": snap.get("stop"),
                        "stop_rule": snap.get("stop_rule"),
                        "mark": snap.get("mark"),
                    }
                )
                previous_stop = str(snap.get("stop"))

        markers = {
            "entry": {"time": _epoch(row.get("entry_time")), "price": row.get("entry_price"), "ts": row.get("entry_time")},
            "exit": (
                {"time": _epoch(row.get("exit_time")), "price": row.get("exit_price"), "ts": row.get("exit_time")}
                if row.get("exit_time")
                else None
            ),
        }

        return {
            "trade": _summary_trade(row),
            "detail": detail,
            "state": state,
            "events": events,
            "snapshots": snapshots,
            "orders": orders,
            "chart": {
                "qqq_bars": qqq_bars,
                "option_series": option_series,
                "stop_changes": stop_changes,
                "markers": markers,
            },
        }

    @app.get("/api/summary/{summary_date}", dependencies=[Depends(require_auth)])
    def api_summary(summary_date: date) -> dict:
        store = get_store()
        key = summary_date.isoformat()
        row = store.fetchone("SELECT * FROM daily_stats WHERE session_date=?", (key,))
        if row is None:
            raise HTTPException(status_code=404, detail=f"No daily summary saved for {key}")
        daily = dict(row)
        daily["summary"] = _parse_json(daily.pop("summary_json", None), {})
        trades = [
            _summary_trade(t)
            for t in store.fetchall(
                "SELECT * FROM trades WHERE session_date=? ORDER BY entry_time, id", (key,)
            )
        ]
        signal_rows = store.fetchall(
            "SELECT direction, reason, taken, COUNT(*) AS count FROM signals WHERE session_date=? "
            "GROUP BY direction, reason, taken ORDER BY direction, reason, taken",
            (key,),
        )
        signals = [
            {
                "direction": s["direction"],
                "reason": s["reason"],
                "taken": bool(s["taken"]),
                "count": s["count"],
            }
            for s in signal_rows
        ]
        risk = latest_risk(store, key)
        return {"session_date": key, "daily": daily, "risk": risk, "trades": trades, "signals": signals}

    @app.post("/api/command", dependencies=[Depends(require_auth)])
    async def api_command(request: Request, body: CommandBody) -> JSONResponse:
        confirm = request.headers.get("x-confirm", "").strip().lower()
        if confirm != "yes":
            raise HTTPException(
                status_code=400,
                detail="Commands need the header X-Confirm: yes. This prevents accidental clicks or cross-site form posts.",
            )
        now = ensure_utc(now_fn())
        try:
            control_path = write_control_command(
                app.state.runtime_dir, body.command, source="dashboard", now=now
            )
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"Could not queue the command: {exc}") from exc

        alive = False
        store = None
        try:
            store = get_store()
            state = current_state(store)
            alive = is_bot_alive(state, now)
        except HTTPException:
            alive = False
        message = (
            f"Command '{body.command}' queued. The running bot will apply it on its next tick (about one second)."
            if alive
            else f"Command '{body.command}' queued, but the bot heartbeat is stale or missing. It will be processed when the bot runs. Check: python -m bot status"
        )
        return JSONResponse(
            status_code=202,
            content={
                "ok": True,
                "queued": True,
                "command": body.command,
                "control_file": control_path.name,
                "bot_alive": alive,
                "message": message,
            },
        )

    # Static dashboard files (HTML shell, CSS, JS) contain no data.
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    return app
