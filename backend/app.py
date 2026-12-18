"""FastAPI app: local-only HTTP and WebSocket API, static frontend."""
from __future__ import annotations

import asyncio
import io
import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pandas as pd
import yaml
from fastapi import Body, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from backend.analysis import symbol_analysis
from backend.backtest.engine import Backtester
from backend.backtest.montecarlo import simulate_challenge
from backend.config import ROOT, load_config
from backend.data.coverage import coverage_for
from backend.glossary import GLOSSARY
from backend.journal import add_entry, export_csv, list_entries
from backend.security import host_allowed, origin_allowed, valid_symbol
from backend.services import Services
from backend.strategies.core import STRATEGY_NAMES
from backend.timeutil import DUBAI, now_utc


class Hub:
    def __init__(self) -> None:
        self.clients: list[WebSocket] = []
        self.loop: asyncio.AbstractEventLoop | None = None

    def broadcast(self, event: dict) -> None:
        if not self.clients or self.loop is None:
            return
        asyncio.run_coroutine_threadsafe(self._send(event), self.loop)

    async def _send(self, event: dict) -> None:
        dead = []
        for ws in list(self.clients):
            try:
                await ws.send_text(json.dumps(event, default=str))
            except Exception:  # noqa: BLE001
                dead.append(ws)
        for ws in dead:
            if ws in self.clients:
                self.clients.remove(ws)


services = Services(load_config())
hub = Hub()
services.market.add_listener(lambda event: hub.broadcast({"type": "market", **event}))


@asynccontextmanager
async def lifespan(app: FastAPI):
    hub.loop = asyncio.get_running_loop()
    await services.start()
    yield
    await services.stop()


app = FastAPI(title="PropDesk", version="1.0.0", lifespan=lifespan, docs_url="/api/docs")


@app.middleware("http")
async def security_headers(request: Request, call_next):
    if not host_allowed(request.headers.get("host")):
        return JSONResponse({"detail": "Host not allowed. PropDesk binds to 127.0.0.1 only."},
                            status_code=403)
    if not origin_allowed(request.headers.get("origin")):
        return JSONResponse({"detail": "Origin not allowed."}, status_code=403)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store"
    return response


def _check_symbol(symbol: str) -> str:
    symbol = symbol.upper()
    if not valid_symbol(symbol) or symbol not in services.cfg.symbols:
        raise HTTPException(404, f"Unknown symbol {symbol}")
    return symbol


def _watchlist() -> list[str]:
    saved = services.db.get_setting("watchlist")
    if saved:
        return [s for s in saved if s in services.cfg.symbols]
    return list(services.cfg.symbols)


@app.get("/api/status")
async def status() -> dict:
    return {
        "ok": True, "version": "1.0.0", "time_utc": now_utc().isoformat(),
        "time_dubai": now_utc().astimezone(DUBAI).strftime("%Y-%m-%d %H:%M"),
        "last_scan": services.signals.last_scan.isoformat() if services.signals.last_scan else None,
        "last_refresh": services.market.last_refresh.isoformat() if services.market.last_refresh else None,
        "profile": services.profile.display_name,
        "execution": services.execution_snapshot(),
        "data_sources": {
            "binance": services.market.registry.binance.health(),
            "metatrader": services.market.registry.mt5.health(),
            "twelvedata": services.market.registry.twelvedata.health(),
            "alpaca": services.market.registry.alpaca.health(),
            "finnhub": services.market.registry.finnhub.health(),
            "yahoo": services.market.registry.yahoo.health(),
        },
        "calendar": {"available": services.calendar.available,
                     "age_minutes": services.calendar.freshness_minutes,
                     "error": services.calendar.error},
        "x": services.x.budget(),
        "security": "bound to 127.0.0.1; Host and Origin checked",
    }


@app.get("/api/today")
async def today() -> dict:
    """Home screen: one status, money still at risk today and the next step."""
    return services.today_snapshot()


@app.get("/api/dashboard")
async def dashboard() -> dict:
    quotes = {s: services.market.snapshot(s) for s in _watchlist()}
    return {
        "briefing": services.briefing or services.db.get_setting("briefing"),
        "risk": services.risk_snapshot(),
        "symbols": quotes,
        "signals": services.signals.current[:10],
        "events": services.calendar.upcoming(hours=24, impact="High"),
        "health": services.market.health,
        "paper": {"open": services.paper.open_trades(), "closed": services.paper.closed_trades(20),
                  "readiness": services.paper.readiness()},
        "onboarding": services.onboarding(),
        "execution": services.execution_snapshot(),
        "last_scan": services.signals.last_scan.isoformat() if services.signals.last_scan else None,
    }


@app.get("/api/watchlist")
async def get_watchlist() -> dict:
    return {"symbols": [{"name": s, "market": services.cfg.symbol(s).market,
                         "description": services.cfg.symbol(s).description,
                         "health": services.market.health.get(s)} for s in _watchlist()],
            "available": list(services.cfg.symbols)}


@app.put("/api/watchlist")
async def put_watchlist(payload: dict = Body(...)) -> dict:
    current = set(_watchlist())
    add = [str(s).upper() for s in payload.get("add", [])]
    remove = [str(s).upper() for s in payload.get("remove", [])]
    for s in add:
        if s not in services.cfg.symbols:
            raise HTTPException(400, f"{s} is not in symbols.yaml. Add its specification there first.")
        current.add(s)
    for s in remove:
        current.discard(s)
    if not current:
        raise HTTPException(400, "Watchlist cannot be empty")
    services.db.set_setting("watchlist", sorted(current))
    services.market.watchlist = sorted(current)
    return {"symbols": sorted(current)}


@app.get("/api/scan")
async def scan() -> dict:
    return {"scanned_at": services.signals.last_scan.isoformat() if services.signals.last_scan else None,
            "signals": services.signals.current,
            "no_trade": services.signals.no_trade,
            "symbols": [{"symbol": s, **services.market.snapshot(s)} for s in _watchlist()],
            "strategies": [{"code": k, "name": v} for k, v in STRATEGY_NAMES.items()]}


@app.get("/api/signals")
async def signals(limit: int = Query(50, ge=1, le=500)) -> dict:
    return {"current": services.signals.current,
            "history": services.db.query("SELECT * FROM signals ORDER BY id DESC LIMIT ?", (limit,))}


@app.get("/api/signals/{signal_id}")
async def signal_detail(signal_id: int) -> dict:
    row = services.db.one("SELECT * FROM signals WHERE id=?", (signal_id,))
    if not row:
        raise HTTPException(404, "Signal not found")
    return json.loads(row["payload"])


@app.post("/api/signals/{signal_id}/paper")
async def paper_from_signal(signal_id: int, payload: dict = Body(default={})) -> dict:
    row = services.db.one("SELECT * FROM signals WHERE id=?", (signal_id,))
    if not row:
        raise HTTPException(404, "Signal not found")
    signal = json.loads(row["payload"])
    signal["id"] = signal_id
    if signal.get("status") != "ACTIONABLE":
        status = signal.get("status")
        if status == "WATCH ONLY":
            detail = ("This signal is WATCH ONLY. The strategy is not validated for this symbol, "
                      "so a paper fill is refused. Watch it, then run the backtest lab.")
        else:
            detail = f"Signal is {status}; paper entry refused."
        raise HTTPException(400, detail)
    fill = payload.get("fill_price")
    lots = payload.get("lots")
    try:
        fill_price = float(fill) if fill not in (None, "") else None
        lots_value = float(lots) if lots not in (None, "") else None
    except (TypeError, ValueError) as exc:
        raise HTTPException(400, "Fill price and lots must be numbers") from exc
    venue = str(payload.get("venue") or services.execution_mode)
    result = services.paper.open_from_signal(
        signal, fill_price=fill_price, lots=lots_value, venue=venue,
        stop=payload.get("stop"), tp1=payload.get("tp1"), tp2=payload.get("tp2"),
    )
    if not result["ok"]:
        raise HTTPException(400, result["error"])
    add_entry(services.db, {
        "paper_trade_id": result["trade_id"], "symbol": signal["symbol"],
        "direction": signal["direction"], "strategy": signal.get("strategy", ""),
        "planned_entry": signal.get("entry"), "planned_stop": signal.get("stop"),
        "planned_targets": f"TP1 {signal.get('tp1')} / TP2 {signal.get('tp2')}",
        "notes": f"Filled at {result['entry']} on {venue}.", "venue": venue,
    })
    await services.alerts.send(
        "paper", f"{venue}: {signal['direction']} {signal['symbol']} logged at {result['entry']}.")
    return result


@app.get("/api/execution")
async def execution() -> dict:
    return services.execution_snapshot()


@app.put("/api/execution")
async def set_execution(payload: dict = Body(...)) -> dict:
    try:
        return services.set_execution_mode(str(payload.get("mode", "")))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/tradingview/{symbol}")
async def tradingview_link(symbol: str) -> dict:
    from backend.tradingview import chart_link

    symbol = _check_symbol(symbol)
    return chart_link(services.cfg.symbol(symbol), "H1")


@app.get("/api/analysis/{symbol}")
async def analysis(symbol: str) -> dict:
    return symbol_analysis(services, _check_symbol(symbol))


@app.get("/api/candles/{symbol}/{tf}")
async def candles(symbol: str, tf: str, limit: int = Query(400, ge=20, le=3000)) -> dict:
    symbol = _check_symbol(symbol)
    tf = tf.upper()
    if tf not in {"M5", "M15", "H1", "H4", "D1"}:
        raise HTTPException(400, "Bad timeframe")
    df = services.market.enriched(symbol, tf)
    if (df is None or df.empty) and tf == "M5":
        df = services.market.registry.store.load(symbol, "M5")
        if df is not None and not df.empty:
            from backend.indicators import enrich

            df = enrich(df, services.cfg.indicators)
    if df is None or df.empty:
        return {"symbol": symbol, "tf": tf, "candles": [], "note": "No data stored for this timeframe."}
    tail = df.tail(limit)
    cols = ["time", "open", "high", "low", "close", "volume"]
    out = {
        "symbol": symbol, "tf": tf,
        "candles": [{"time": int(ts.timestamp()), "open": float(r.open), "high": float(r.high),
                     "low": float(r.low), "close": float(r.close), "volume": float(r.volume)}
                    for ts, r in zip(tail["time"], tail.itertuples())],
        "ema20": [None if pd.isna(v) else float(v) for v in tail.get("ema20", [])],
        "ema50": [None if pd.isna(v) else float(v) for v in tail.get("ema50", [])],
        "ema200": [None if pd.isna(v) else float(v) for v in tail.get("ema200", [])],
        "health": services.market.health.get(symbol),
    }
    extra = ("sma20", "sma50", "wma20", "bb_up", "bb_mid", "bb_low",
             "donchian_up", "donchian_mid", "donchian_low", "kc_up", "kc_mid", "kc_low",
             "stoch_k", "stoch_d", "williams_r", "cci", "roc", "mom", "obv")
    for col in extra:
        if col in tail:
            out[col] = [None if pd.isna(v) else float(v) for v in tail[col]]
    return out


@app.get("/api/risk")
async def risk() -> dict:
    return services.risk_snapshot()


@app.get("/api/risk/profiles")
async def risk_profiles() -> dict:
    return {"profiles": {k: {
        "name": p.display_name, "source_url": p.source_url, "verified_on": p.verified_on,
        "profit_target_pct": list(p.profit_target_pct), "daily_loss_pct": p.daily_loss_pct,
        "max_loss_pct": p.max_loss_pct, "max_loss_type": p.max_loss_type,
        "min_trading_days": p.min_trading_days_per_phase, "consistency_pct": p.consistency_pct,
        "news_window_minutes": p.news_window_minutes, "commission_per_lot": p.commission_per_lot,
        "leverage": p.leverage, "notes": p.notes,
    } for k, p in services.profiles.items()}, "current": services.profile.key}


@app.post("/api/risk/profile")
async def set_profile(payload: dict = Body(...)) -> dict:
    key = str(payload.get("profile", ""))
    try:
        return services.set_profile(key, payload.get("initial_balance"))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/risk/account")
async def set_account(payload: dict = Body(...)) -> dict:
    allowed = {"initial_balance", "balance", "equity", "midnight_balance", "highest_midnight_balance"}
    updates = {k: float(v) for k, v in payload.items() if k in allowed and v is not None}
    if not updates:
        raise HTTPException(400, "No valid account fields")
    sets = ", ".join(f"{k}=?" for k in updates)
    services.db.execute(f"UPDATE account SET {sets} WHERE id=1", tuple(updates.values()))
    return services.risk_snapshot()


@app.post("/api/backtest/{symbol}")
async def run_backtest(symbol: str, payload: dict = Body(default={})) -> dict:
    symbol = _check_symbol(symbol)
    try:
        result = services.run_backtest(symbol, payload.get("strategy", "ALL"),
                                       payload.get("profile"), int(payload.get("limit", 4000)),
                                       payload.get("options") or {})
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return result


@app.post("/api/backtest/{symbol}/start")
async def start_backtest(symbol: str, payload: dict = Body(default={})) -> dict:
    symbol = _check_symbol(symbol)
    return services.start_backtest_job(symbol, payload or {})


@app.get("/api/jobs/{job_id}")
async def job(job_id: str) -> dict:
    try:
        return services.job_status(job_id)
    except KeyError as exc:
        raise HTTPException(404, "Job not found") from exc


@app.post("/api/backtest/{symbol}/compare")
async def compare_strategies(symbol: str, payload: dict = Body(default={})) -> dict:
    symbol = _check_symbol(symbol)
    try:
        return services.compare_strategies(symbol, payload.get("profile"),
                                           int(payload.get("limit", 4000)))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/strategies")
async def strategies_catalog() -> dict:
    """Strategy enabled flags. ALL uses only enabled strategies."""
    from backend.strategies.core import STRATEGY_NAMES, enabled_strategy_codes

    raw = services.cfg.raw.get("strategy") or {}
    sections = {"A": "trend_pullback", "B": "breakout_retest",
                "C": "range_reversion", "D": "daily_trend"}
    enabled_codes = enabled_strategy_codes(services.cfg.raw)
    rows = []
    for code in ("A", "B", "C", "D"):
        section = raw.get(sections[code]) or {}
        rows.append({
            "code": code, "name": STRATEGY_NAMES[code],
            "enabled": bool(section.get("enabled", True)),
            "in_all_gate": code in enabled_codes,
            "single_run_study_only": True,
        })
    return {"strategies": rows, "all_uses": enabled_codes,
            "note": ("ALL runs only enabled strategies. B and C are disabled. "
                     "Single-strategy runs are study only and do not update the gate.")}


@app.get("/api/scoreboard")
async def scoreboard() -> dict:
    """Paper vs backtest scoreboard, planned vs actual fills, weekly rows."""
    return services.scoreboard()


@app.get("/api/validation")
async def validation() -> dict:
    """Validation checklist for every watchlist symbol. Read-only; gate rules unchanged."""
    return services.validation_snapshot(_watchlist())


@app.post("/api/validation/rerun")
async def validation_rerun(payload: dict = Body(default={})) -> dict:
    """Re-run the default ALL gate on the longest stored H1."""
    symbols = payload.get("symbols")
    if symbols is not None:
        symbols = [_check_symbol(str(s)) for s in symbols]
    only_stale = bool(payload.get("only_stale", True))
    return await asyncio.to_thread(services.rerun_gates, symbols, only_stale)


@app.post("/api/research")
async def research(payload: dict = Body(default={})) -> dict:
    """Study-only strategy research. Never saves a gate result or changes a threshold."""
    raw = payload.get("symbols") or ["BTC"]
    symbols = [_check_symbol(str(s)) for s in raw]
    limit = max(400, min(int(payload.get("limit", 12000)), 100000))
    return await asyncio.to_thread(services.run_research, symbols, limit)


@app.get("/api/research-desk/catalog")
async def research_desk_catalog() -> dict:
    """Agents, skills, limits and data gaps for the TradingAgents-style research desk."""
    return services.research_desk.catalog()


@app.post("/api/research-desk/plan")
async def research_desk_plan(payload: dict = Body(default={})) -> dict:
    """Plan mode: show the steps and agents without running or saving."""
    data = dict(payload)
    data["mode"] = "plan"
    try:
        return await asyncio.to_thread(services.research_desk.run, data)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/research-desk/run")
async def research_desk_run(payload: dict = Body(default={})) -> dict:
    """Run specialist agents, save a session and return a sourced report. Research only."""
    data = dict(payload)
    data["mode"] = "auto"
    try:
        return await asyncio.to_thread(services.research_desk.run, data)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/research-desk/sessions")
async def research_desk_sessions(q: str = Query("", max_length=200),
                                 symbol: str | None = None,
                                 limit: int = Query(30, ge=1, le=100)) -> dict:
    return {"sessions": services.research_desk.sessions(q, symbol, limit)}


@app.get("/api/research-desk/sessions/{session_id}/export.md")
async def research_desk_export(session_id: int) -> PlainTextResponse:
    try:
        text = services.research_desk.export_markdown(session_id)
    except KeyError as exc:
        raise HTTPException(404, "Research session not found") from exc
    return PlainTextResponse(text, media_type="text/markdown; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="propdesk-research-{session_id}.md"'})


@app.get("/api/research-desk/sessions/{session_id}")
async def research_desk_session(session_id: int) -> dict:
    try:
        return services.research_desk.get_session(session_id)
    except KeyError as exc:
        raise HTTPException(404, "Research session not found") from exc


@app.delete("/api/research-desk/sessions/{session_id}")
async def research_desk_delete(session_id: int) -> dict:
    try:
        return services.research_desk.delete_session(session_id)
    except KeyError as exc:
        raise HTTPException(404, "Research session not found") from exc


@app.get("/api/research-desk/memory")
async def research_desk_memory(symbol: str | None = None) -> dict:
    return {"memory": services.research_desk.memories(symbol)}


@app.post("/api/research-desk/memory")
async def research_desk_add_memory(payload: dict = Body(...)) -> dict:
    try:
        return services.research_desk.add_memory(payload)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.delete("/api/research-desk/memory/{memory_id}")
async def research_desk_delete_memory(memory_id: int) -> dict:
    try:
        return services.research_desk.delete_memory(memory_id)
    except KeyError as exc:
        raise HTTPException(404, "Memory note not found") from exc


@app.post("/api/backtest/{symbol}/montecarlo")
async def run_montecarlo(symbol: str, payload: dict = Body(default={})) -> dict:
    symbol = _check_symbol(symbol)
    h1 = services.market.registry.store.load(symbol, "H1")
    h4 = services.market.registry.store.load(symbol, "H4")
    if len(h1) < 400:
        raise HTTPException(400, "Not enough history for a simulation")
    try:
        bt = Backtester(services.cfg, services.cfg.symbol(symbol), services.profile,
                        options=payload.get("options") or {},
                        strategy=payload.get("strategy", "ALL"),
                        rate_frame=services.rate_frame_for(symbol))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    result = bt.run(h1.tail(int(payload.get("limit", 4000))), h4 if not h4.empty else None)
    sim = simulate_challenge(result.trades, services.profile,
                             initial=float(services.paper.state().initial_balance),
                             runs=int(payload.get("runs", int(services.cfg.backtest["monte_carlo_runs"]))))
    return {"symbol": symbol, "simulation": sim, "stats": result.stats.to_dict()}


@app.get("/api/predict/{symbol}")
async def predict(symbol: str) -> dict:
    symbol = _check_symbol(symbol)
    h1, h4, _ = services.market.analysis_frames(symbol)
    if h1 is None or h4 is None:
        raise HTTPException(400, "No data")
    out = services.prediction.predict_direction(symbol, h1, h4) or {
        "edge": False, "status": "NO EDGE",
        "note": "No trained model for this symbol. Train it below; it is only shown if it beats the baseline.",
    }
    return {"prediction": out, "track_record": services.prediction.track_record(symbol),
            "report": services.prediction.report(symbol)}


@app.post("/api/predict/{symbol}/train")
async def train(symbol: str) -> dict:
    symbol = _check_symbol(symbol)
    h1, h4, _ = services.market.analysis_frames(symbol)
    if h1 is None or h4 is None or len(h1) < 500:
        raise HTTPException(400, "Need at least 500 H1 candles to train.")
    report = services.prediction.train_direction(symbol, h1, h4)
    return report


@app.post("/api/predict/{symbol}/train-signal")
async def train_signal(symbol: str) -> dict:
    symbol = _check_symbol(symbol)
    h1, h4, _ = services.market.analysis_frames(symbol)
    if h1 is None or h4 is None or len(h1) < 500:
        raise HTTPException(400, "Need at least 500 H1 candles to train.")
    return services.prediction.train_signal(symbol, h1, h4)


@app.get("/api/mt5/account")
async def mt5_account() -> dict:
    mt5 = services.market.registry.mt5
    account = await mt5.account()
    return {"connected": mt5.health()["configured"], "account": account,
            "positions": await mt5.positions(), "health": mt5.health(),
            "note": "Read-only. If the app was closed at the daily reset, enter the midnight balance manually."}


@app.get("/api/predict/track-record")
async def track_record(symbol: str | None = None) -> dict:
    return services.prediction.track_record(symbol)


@app.get("/api/calendar")
async def calendar(hours: int = Query(72, ge=1, le=336)) -> dict:
    return {"available": services.calendar.available,
            "error": services.calendar.error,
            "events": services.calendar.upcoming(hours=hours, impact=None)}


@app.post("/api/calendar/refresh")
async def refresh_calendar() -> dict:
    return await services.calendar.refresh()


@app.get("/api/news")
async def news() -> dict:
    return {"items": services.news.recent(60), "sentiment_backend": _sentiment_backend()}


def _sentiment_backend() -> str:
    from backend.sentiment import backend_name

    return backend_name()


@app.post("/api/news/collect")
async def collect_news() -> dict:
    return await services.news.collect()


@app.get("/api/x/status")
async def x_status() -> dict:
    return {"budget": services.x.budget(), "summary": services.x.summary(),
            "enabled": services.x.enabled}


@app.post("/api/x/collect")
async def x_collect() -> dict:
    tags = sorted({f"${s['symbol']}" for s in services.signals.current
                   if s.get("status") in {"ACTIONABLE", "WATCH ONLY"}})
    return await services.x.collect(cashtags=tags[:5])


@app.post("/api/history/{symbol}")
async def download_history(symbol: str, tf: str = Query("H1"), limit: int = Query(5000, ge=300, le=200000)) -> dict:
    """Download the longest history this source will serve. Gaps stay gaps."""
    symbol = _check_symbol(symbol)
    tf = tf.upper()
    if tf not in {"M5", "M15", "H1", "H4", "D1"}:
        raise HTTPException(400, "Bad timeframe")
    result = await services.market.registry.fetch_history(symbol, tf, limit)
    await services.market.refresh_symbol(symbol)
    quality = services.market.registry.store.quality_report(symbol, tf, services.cfg.symbol(symbol))
    return {"symbol": symbol, "tf": tf, "fetched_from": result.source, "error": result.error,
            "rows": len(result.df), "quality": quality,
            "note": ("Extra history is stored as Parquet. Gaps are reported, never filled. "
                     "Long FX, metals, oil and index history can come from Dukascopy; review "
                     "Dukascopy terms before commercial use.")}


@app.get("/api/history/coverage")
async def history_coverage() -> dict:
    """Years of stored history per symbol and timeframe."""
    rows = coverage_for(services.cfg, services.market.registry.store, _watchlist())
    return {
        "coverage": rows,
        "note": ("Crypto H1 now allows up to 200,000 candles (about 22 years), lifted from "
                 "50,001. FX, metals, oil and indices can use the free Dukascopy history "
                 "for 10+ years on H1 and D1. Review Dukascopy terms before commercial use; "
                 "the data is for personal use. Gaps are reported, never filled."),
    }


@app.post("/api/history-all")
async def download_all_history() -> dict:
    """Fetch the longest available history for every symbol and rebuild H4 when needed."""
    out = []
    store = services.market.registry.store
    max_crypto = int(services.cfg.backtest.get("max_crypto_candles", 200000))
    for symbol in services.cfg.symbols:
        spec = services.cfg.symbol(symbol)
        for tf in ("H1", "D1"):
            if tf == "H1":
                limit = max_crypto if spec.market == "crypto" else 50000
            else:
                limit = 10000
            try:
                res = await services.market.registry.fetch_history(symbol, tf, limit)
                out.append({"symbol": symbol, "tf": tf, "rows": len(res.df),
                            "source": res.source, "error": res.error})
            except Exception as exc:  # noqa: BLE001
                out.append({"symbol": symbol, "tf": tf, "rows": 0, "error": str(exc)})
        h1 = store.load(symbol, "H1")
        h4 = store.load(symbol, "H4")
        if not h1.empty and (h4.empty or h4["time"].iloc[0] > h1["time"].iloc[0]
                             or h4["time"].iloc[-1] < h1["time"].iloc[-1] - pd.Timedelta(hours=8)):
            store.save(symbol, "H4", store.resample(h1, "H4"), "resample:H1")
        await services.market.refresh_symbol(symbol)
    coverage = coverage_for(services.cfg, store, list(services.cfg.symbols))
    return {"results": out, "count": len(out), "coverage": coverage}


@app.post("/api/train-all")
async def train_all() -> dict:
    """Train direction and signal models for every symbol that has enough data."""
    def train_everything() -> dict:
        out = []
        for symbol in services.cfg.symbols:
            h1, h4, _ = services.market.analysis_frames(symbol)
            if h1 is None or h4 is None or len(h1) < 500:
                out.append({"symbol": symbol, "status": "skipped",
                            "reason": "not enough H1 candles"})
                continue
            entry: dict[str, Any] = {"symbol": symbol}
            try:
                entry["direction"] = services.prediction.train_direction(symbol, h1, h4)
            except Exception as exc:  # noqa: BLE001
                entry["direction"] = {"ok": False, "error": str(exc)}
            try:
                entry["signal"] = services.prediction.train_signal(symbol, h1, h4)
            except Exception as exc:  # noqa: BLE001
                entry["signal"] = {"ok": False, "error": str(exc)}
            out.append(entry)
        return {"results": out, "count": len(out)}

    return await asyncio.to_thread(train_everything)


@app.get("/api/paper")
async def paper() -> dict:
    return {"trades": services.paper.open_trades(), "closed": services.paper.closed_trades(100),
            "equity": services.paper.equity(), "readiness": services.paper.readiness(),
            "state": services.paper.state().__dict__}


@app.post("/api/paper/{trade_id}/close")
async def close_paper(trade_id: int, payload: dict = Body(...)) -> dict:
    price = payload.get("price")
    if price is None:
        quote = services.market.quote(payload.get("symbol", ""))
        price = quote.get("last") if quote else None
    if price is None:
        raise HTTPException(400, "A price is required to close this trade")
    result = services.paper.manual_close(trade_id, float(price))
    if not result:
        raise HTTPException(404, "Open paper trade not found")
    return result


@app.get("/api/journal")
async def journal() -> dict:
    return {"entries": list_entries(services.db)}


@app.post("/api/journal")
async def journal_add(payload: dict = Body(...)) -> dict:
    payload.setdefault("venue", services.execution_mode)
    try:
        entry_id = add_entry(services.db, payload)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"id": entry_id}


@app.get("/api/journal/export.csv")
async def journal_export() -> PlainTextResponse:
    return PlainTextResponse(export_csv(services.db), headers={
        "Content-Disposition": "attachment; filename=propdesk-journal.csv"})


@app.get("/api/quality")
async def quality() -> dict:
    out = []
    for name in _watchlist():
        spec = services.cfg.symbol(name)
        for tf in ("H1", "H4", "D1"):
            out.append(services.market.registry.store.quality_report(name, tf, spec))
    return {"reports": out}


@app.get("/api/settings")
async def settings() -> dict:
    return {
        "profile": services.profile.key,
        "watchlist": _watchlist(),
        "alerts": services.cfg.alerts,
        "x": services.x.budget(),
        "risk": services.cfg.risk,
        "predict": services.cfg.predict,
        "keys": {k: bool(services.cfg.env.get(k)) for k in services.cfg.env},
        "ai_explainer_enabled": services.db.get_setting("ai_explainer", False),
        "execution": services.execution_snapshot(),
        "timezone_display": services.cfg.app["display_timezone"],
        "costs": __import__("backend.config", fromlist=["symbol_costs"]).symbol_costs(services.cfg),
        "costs_note": ("UNVERIFIED DEFAULT means the cost was not confirmed with your broker. "
                       "Replace it with your real numbers in Settings."),
    }


@app.put("/api/settings/costs")
async def update_costs(payload: dict = Body(...)) -> dict:
    symbol = str(payload.get("symbol", "")).upper()
    if not symbol or symbol not in services.cfg.symbols:
        raise HTTPException(400, "Unknown symbol")
    try:
        out = services.update_costs(
            symbol, int(payload.get("spread_ticks", 0)),
            int(payload.get("slippage_ticks", 0)),
            str(payload.get("commission_mode", "per_lot")),
            float(payload.get("commission_value", 0.0)),
            verified=bool(payload.get("verified", False)),
        )
    except (ValueError, TypeError, KeyError) as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, **out}


@app.put("/api/settings")
async def update_settings(payload: dict = Body(...)) -> dict:
    if "ai_explainer" in payload:
        services.db.set_setting("ai_explainer", bool(payload["ai_explainer"]))
    if "alerts" in payload:
        alerts = dict(services.cfg.alerts)
        alerts.update({k: bool(v) for k, v in payload["alerts"].items()
                       if k in {"telegram_enabled", "discord_enabled", "sound_enabled"}})
        services.cfg.raw["alerts"] = alerts
        services.db.set_setting("alerts", alerts)
    if "execution" in payload:
        try:
            services.set_execution_mode(str(payload["execution"]))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    return await settings()


@app.get("/api/glossary")
async def glossary() -> dict:
    return {"terms": GLOSSARY}


@app.get("/api/briefing")
async def briefing() -> dict:
    from backend.briefing import build_briefing

    data = services.briefing or services.db.get_setting("briefing")
    if not data:
        data = await build_briefing(services)
        services.briefing = data
    return data


@app.post("/api/import/rescan")
async def rescan_imports() -> dict:
    services.market.registry._import_csv()  # noqa: SLF001 - explicit admin action
    for symbol in services.cfg.symbols:
        await services.market.refresh_symbol(symbol)
    return {"ok": True, "note": "CSV folder rescanned and symbols refreshed."}


@app.get("/api/explain/{symbol}")
async def explain(symbol: str) -> dict:
    """Optional explainer. It only rephrases computed values, never changes a signal."""
    enabled = services.db.get_setting("ai_explainer", False)
    if not enabled:
        raise HTTPException(403, "The AI explainer is off by default. Turn it on in Settings.")
    data = symbol_analysis(services, _check_symbol(symbol))
    return {"enabled": True,
            "text": data.get("summary"),
            "note": "This text repeats computed values only. It cannot create or change a signal."}


@app.websocket("/ws")
async def ws(websocket: WebSocket) -> None:
    origin = websocket.headers.get("origin")
    if not origin_allowed(origin):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    hub.clients.append(websocket)
    try:
        while True:
            await websocket.send_text(json.dumps({
                "type": "heartbeat", "time": now_utc().isoformat(),
                "quotes": {s: services.market.quote(s) for s in _watchlist() if services.market.quote(s)},
                "paper": len(services.paper.open_trades()),
            }, default=str))
            await asyncio.sleep(10)
    except WebSocketDisconnect:
        pass
    finally:
        if websocket in hub.clients:
            hub.clients.remove(websocket)


frontend_dist = ROOT / "frontend" / "dist"
if frontend_dist.exists():
    app.mount("/assets", StaticFiles(directory=frontend_dist / "assets"), name="assets")

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(frontend_dist / "index.html")

    @app.get("/{path:path}")
    async def spa(path: str):
        target = frontend_dist / path
        if target.is_file():
            return FileResponse(target)
        return FileResponse(frontend_dist / "index.html")
else:
    @app.get("/")
    async def no_frontend() -> PlainTextResponse:
        return PlainTextResponse(
            "PropDesk API is running. The frontend is not built. Run: cd frontend && npm install && npm run build",
            status_code=200)
