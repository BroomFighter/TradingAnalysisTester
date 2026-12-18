"""Application service container and background jobs."""
from __future__ import annotations

import asyncio
import threading
import uuid
from datetime import datetime
from typing import Any

from backend.alerts import AlertService
from backend.backtest.engine import Backtester, stress_survival
from backend.backtest.montecarlo import simulate_challenge
from backend.calendar import CalendarService
from backend.config import AppConfig
from backend.data.service import MarketData
from backend.db import Database
from backend.news import NewsService
from backend.paper import PaperAccount
from backend.predict.engine import PredictionService
from backend.risk.profiles import load_profiles
from backend.signals.service import SignalService
from backend.timeutil import now_utc
from backend.tradingview import WORKFLOW
from backend.x_api import XService


class Services:
    def __init__(self, cfg: AppConfig) -> None:
        self.cfg = cfg
        self.db = Database(cfg.db_path)
        self.profiles = load_profiles(cfg)
        self.profile_key = self.db.get_setting("profile", "ftmo_2step")
        if self.profile_key not in self.profiles:
            self.profile_key = "ftmo_2step"
        self.market = MarketData(cfg)
        self.calendar = CalendarService(cfg.data_dir / "calendar.json")
        self.profile = self.profiles[self.profile_key]
        self.paper = PaperAccount(cfg, self.db, self.profile,
                                  float(self.db.get_setting("initial_balance", 100_000)))
        self.prediction = PredictionService(cfg, self.db, cfg.data_dir / "models")
        self.alerts = AlertService(cfg, self.db)
        self.news = NewsService(cfg, self.db)
        self.x = XService(cfg, self.db)
        self.signals = SignalService(cfg, self.db, self.market, self.calendar,
                                     self.prediction, self.paper, self.alerts, self.profile)
        from backend.research_desk import ResearchDesk

        self.research_desk = ResearchDesk(self)
        self._tasks: list[asyncio.Task] = []
        self.briefing: dict | None = None
        self.briefing_day: str | None = None
        self.execution_mode = self.db.get_setting("execution_mode", "tradingview_paper")
        self.jobs: dict[str, dict] = {}
        self._jobs_lock = threading.Lock()

    async def start(self) -> None:
        await self.market.start()
        self._tasks.append(asyncio.create_task(self._scan_loop()))
        self._tasks.append(asyncio.create_task(self._calendar_loop()))
        self._tasks.append(asyncio.create_task(self._briefing_loop()))
        self._tasks.append(asyncio.create_task(self._news_loop()))

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        await self.market.stop()

    def set_profile(self, key: str, initial_balance: float | None = None) -> dict:
        if key not in self.profiles:
            raise ValueError(f"Unknown profile {key}")
        self.profile_key = key
        self.profile = self.profiles[key]
        self.db.set_setting("profile", key)
        self.paper.profile = self.profile
        self.signals.profile = self.profile
        self.db.execute("UPDATE account SET profile=? WHERE id=1", (key,))
        if initial_balance:
            self.db.execute("UPDATE account SET initial_balance=? WHERE id=1", (initial_balance,))
            self.db.set_setting("initial_balance", initial_balance)
        return self.risk_snapshot()

    def set_execution_mode(self, mode: str) -> dict:
        if mode not in {"tradingview_paper", "propdesk_paper"}:
            raise ValueError("Execution mode must be tradingview_paper or propdesk_paper")
        self.execution_mode = mode
        self.db.set_setting("execution_mode", mode)
        return self.execution_snapshot()

    def execution_snapshot(self) -> dict:
        mode = self.execution_mode
        return {
            "mode": mode,
            "label": ("TradingView paper trading" if mode == "tradingview_paper"
                      else "PropDesk paper account"),
            "workflow": WORKFLOW,
            "note": (
                "TradingView has no public paper-trading API. You place the trade by hand "
                "in TradingView and log the real fill here. PropDesk never sends an order."
                if mode == "tradingview_paper" else
                "Trades fill at the live quote inside PropDesk. Use this to practise the rules."
            ),
        }

    def onboarding(self) -> dict:
        live = sum(1 for h in self.market.health.values() if h.get("status") == "LIVE")
        validations = self.db.query("SELECT key, value FROM settings WHERE key LIKE 'validation:%'")
        validated = 0
        import json as _json

        for row in validations:
            try:
                if _json.loads(row["value"]).get("status") == "VALIDATED":
                    validated += 1
            except Exception:  # noqa: BLE001
                continue
        openings = self.db.one("SELECT COUNT(*) AS n FROM paper_trades") or {}
        journal = self.db.one("SELECT COUNT(*) AS n FROM journal") or {}
        openings = int(openings.get("n", 0))
        journal = int(journal.get("n", 0))
        steps = [
            {"key": "data", "title": "Get live data", "done": live > 0,
             "detail": f"{live} symbol(s) are LIVE. Crypto works now. Add a key or MT5 for FX and stocks.",
             "link": "settings"},
            {"key": "backtest", "title": "Test one strategy", "done": validated > 0 or bool(validations),
             "detail": ("A backtest has been run. Review VALIDATED or WATCH ONLY." if validations
                        else "Run one backtest in the Backtest lab. It takes a few seconds."),
             "link": "backtest"},
            {"key": "first_trade", "title": "Log your first TradingView paper trade",
             "done": openings > 0,
             "detail": ("You have logged a trade. Now follow it to the stop or target." if openings
                        else "Wait for an ACTIONABLE card, fill it on TradingView, then log the fill."),
             "link": "signals"},
            {"key": "review", "title": "Review 10 trades in the journal", "done": journal >= 10,
             "detail": f"{journal} journal entr(ies). Readiness needs 50 trades over 30 days.",
             "link": "journal"},
        ]
        return {"steps": steps, "complete": all(s["done"] for s in steps),
                "execution": self.execution_snapshot()}

    def risk_snapshot(self) -> dict:
        from backend.risk.engine import compute_floors, consistency, target_progress

        state = self.paper.state()
        floors = compute_floors(state, self.profile, float(self.cfg.risk["safety_buffer_pct"]))
        reset = self._next_reset()
        return {
            "profile": self.profile.display_name,
            "profile_key": self.profile.key,
            "source_url": self.profile.source_url,
            "verified_on": self.profile.verified_on,
            "account": {
                "initial": float(state.initial_balance), "balance": float(state.balance),
                "equity": float(state.equity), "midnight_balance": float(state.midnight_balance),
                "highest_midnight_balance": float(state.highest_midnight_balance),
                "open_risk": float(state.open_risk_cash),
                "trades_today": state.trades_today,
                "loss_streak": state.consecutive_losses_today,
            },
            "floors": floors.as_dict(),
            "headroom": round(float(floors.headroom), 2),
            "next_reset_utc": reset.isoformat(),
            "seconds_to_reset": max(0, int((reset - now_utc()).total_seconds())),
            "consistency": consistency(state, self.profile),
            "target": target_progress(state, self.profile),
            "limits": {
                "risk_pct_per_trade": self.cfg.risk["risk_pct_per_trade"],
                "max_total_open_risk_pct": self.cfg.risk["max_total_open_risk_pct"],
                "max_correlated_open_risk_pct": self.cfg.risk["max_correlated_open_risk_pct"],
                "trades_per_day": self.cfg.risk["max_trades_per_day"],
                "loss_streak": self.cfg.risk["max_consecutive_losses_per_day"],
                "safety_buffer_pct": self.cfg.risk["safety_buffer_pct"],
            },
            "lockout": float(state.equity) <= float(floors.binding_floor),
            "execution": self.execution_snapshot(),
            "open_trades": self.paper.open_trades(),
            "profile_rules": {
                "daily_loss_pct": self.profile.daily_loss_pct,
                "max_loss_pct": self.profile.max_loss_pct,
                "max_loss_type": self.profile.max_loss_type,
                "min_trading_days": self.profile.min_trading_days_per_phase,
                "consistency_pct": self.profile.consistency_pct,
                "profit_target_pct": list(self.profile.profit_target_pct),
            },
        }

    def _next_reset(self):
        from backend.timeutil import next_reset_utc
        from zoneinfo import ZoneInfo

        return next_reset_utc(now_utc(), ZoneInfo(self.profile.reset_timezone))

    async def _scan_loop(self) -> None:
        while True:
            try:
                await self.signals.scan_all()
                prices = {}
                for sym in self.cfg.symbols:
                    q = self.market.quote(sym)
                    if q and q.get("last"):
                        prices[sym] = float(q["last"])
                        self.db.set_setting(f"quote:{sym}", q)
                self.paper.update_prices(prices)
                self.db.set_setting("last_scan", self.signals.last_scan.isoformat() if self.signals.last_scan else None)
            except asyncio.CancelledError:
                return
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(60)

    async def _calendar_loop(self) -> None:
        while True:
            try:
                await self.calendar.refresh()
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(6 * 3600)

    async def _news_loop(self) -> None:
        await asyncio.sleep(30)
        while True:
            try:
                await self.news.collect()
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(30 * 60)

    async def _briefing_loop(self) -> None:
        from backend.briefing import build_briefing

        while True:
            try:
                local = now_utc().astimezone(self._dubai())
                target = str(self.cfg.app.get("briefing_time", "08:00"))
                today = local.date().isoformat()
                if local.strftime("%H:%M") >= target and self.briefing_day != today:
                    self.briefing = await build_briefing(self)
                    self.briefing_day = today
                    self.db.set_setting("briefing", self.briefing)
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(120)

    def _dubai(self):
        from zoneinfo import ZoneInfo

        return ZoneInfo(self.cfg.app.get("display_timezone", "Asia/Dubai"))

    def validation_view(self, symbol: str) -> dict:
        from backend.validation import build_validation_view

        return build_validation_view(self.cfg, self.db, self.prediction,
                                     self.market.registry.store, symbol)

    def validation_snapshot(self, symbols: list[str] | None = None) -> dict:
        names = [s.upper() for s in (symbols or self.cfg.symbols)]
        rows = []
        for name in names:
            try:
                rows.append(self.validation_view(name))
            except Exception as exc:  # noqa: BLE001
                rows.append({"symbol": name, "error": str(exc)})
        summary = {
            "validated": sum(1 for r in rows if (r.get("gate") or {}).get("status") == "VALIDATED"),
            "watch_only": sum(1 for r in rows if (r.get("gate") or {}).get("status") in {"WATCH ONLY", "NO GATE RUN"}),
            "model_edge": sum(1 for r in rows if (r.get("model") or {}).get("edge")),
            "ready_actionable": sum(1 for r in rows if r.get("can_be_actionable")),
            "needs_rerun": sum(1 for r in rows if r.get("needs_rerun")),
            "total": len(rows),
        }
        from backend.validation import pooled_gate

        stale = {r["symbol"] for r in rows
                 if (r.get("gate") or {}).get("settings_changed")
                 or (r.get("gate") or {}).get("status") == "NO GATE RUN"}
        pooled_rows = []
        for name in names:
            if name not in self.cfg.symbols:
                continue
            saved_trades = [] if name in stale else (
                self.db.get_setting(f"validation_trades:{name}") or [])
            pooled_rows.append({"symbol": name, "market": self.cfg.symbol(name).market,
                                "trades": saved_trades})
        pooled = pooled_gate(pooled_rows)
        return {
            "generated_at": now_utc().isoformat(), "symbols": rows, "pooled": pooled,
            "summary": summary,
            "thresholds": {
                "min_validated_trades": int(self.cfg.predict["min_validated_trades"]),
                "min_profit_factor": float(self.cfg.predict["min_profit_factor"]),
                "positive_expectancy_after_costs": True,
                "bootstrap_resamples": int(self.cfg.backtest.get("bootstrap_resamples", 5000)),
                "bootstrap_low_above_zero": True,
                "model_min_labelled": 120,
                "model_min_test_rows": 300,
            },
            "note": ("The gate rules are not loosened. VALIDATED needs 100+ out-of-sample "
                     "trades, profit factor 1.2+ after costs and the low end of the 95% "
                     "average R range above 0R (5,000 resamples). ACTIONABLE also needs "
                     "a signal model that beats the baseline on 300+ unseen signals."),
        }

    def rerun_gates(self, symbols: list[str] | None = None, only_stale: bool = True) -> dict:
        names = [s.upper() for s in (symbols or self.cfg.symbols)]
        targets = []
        for name in names:
            if name not in self.cfg.symbols:
                continue
            if only_stale:
                view = self.validation_view(name)
                if not view.get("needs_rerun"):
                    continue
            targets.append(name)
        results = []
        for name in targets:
            try:
                out = self.run_backtest(name, "ALL", None, 50000, {})
                view = self.validation_view(name)
                results.append({
                    "symbol": name, "status": view["gate"]["status"],
                    "tested": view["gate"]["tested"],
                    "run_seconds": (out.get("evidence") or {}).get("run_seconds"),
                })
            except Exception as exc:  # noqa: BLE001
                results.append({"symbol": name, "error": str(exc)})
        return {"rerun": results, "count": len(results),
                "note": "Gate runs use the longest stored H1 and default options."}

    def run_research(self, symbols: list[str], limit: int = 12000) -> dict:
        from backend.backtest.research import run_research as research_run

        names = [s.upper() for s in symbols]
        for name in names:
            if name not in self.cfg.symbols:
                raise ValueError(f"Unknown symbol {name}")
        return research_run(
            self.cfg, self.profile, self.market.registry.store, names, limit,
            lambda symbol: self.rate_frame_for(symbol),
        )

    def compare_strategies(self, symbol: str, profile_key: str | None = None,
                           limit: int = 4000) -> dict:
        from backend.strategies.core import STRATEGY_NAMES

        rows = []
        for key in ("A", "B", "C", "D"):
            out = self.run_backtest(symbol, key, profile_key, limit)
            oos = out.get("out_of_sample", {})
            rows.append({
                "strategy": key, "name": STRATEGY_NAMES[key],
                "trades": out["stats"]["trades"],
                "out_of_sample_trades": oos.get("trades", 0),
                "expectancy_r": oos.get("expectancy_r", 0.0),
                "profit_factor": oos.get("profit_factor", 0.0),
                "win_rate": oos.get("win_rate", 0.0),
                "net_pnl": out["stats"]["net_pnl"],
                "max_drawdown_r": out["stats"]["max_drawdown_r"],
                "status": out["validation"]["status"],
            })
        return {
            "symbol": symbol.upper(), "results": rows,
            "note": ("Each strategy is tested alone on the same 70/30 split. Single-strategy "
                     "runs are study only and do not change the VALIDATED gate. The gate "
                     "needs the combined ALL run."),
        }

    def rate_frame_for(self, symbol: str):
        """USD conversion series for cross-quoted symbols (for example USDJPY for EURJPY)."""
        from backend.rates import rate_frame_for as _rate_frame_for

        return _rate_frame_for(self.cfg, self.market.registry.store, symbol)

    def update_costs(self, symbol: str, spread_ticks: int, slippage_ticks: int,
                     commission_mode: str, commission_value: float,
                     verified: bool = False) -> dict:
        from backend.config import symbol_costs, update_symbol_costs

        target = update_symbol_costs(symbol, int(spread_ticks), int(slippage_ticks),
                                     commission_mode, float(commission_value),
                                     verified=bool(verified))
        spec = self.cfg.symbol(target["name"])
        spec.spread_ticks = int(target["spread_ticks"])
        spec.slippage_ticks = int(target["slippage_ticks"])
        spec.commission_mode = target["commission_mode"]
        spec.commission_value = float(target["commission_value"])
        spec.costs_verified = bool(target["costs_verified"])
        return {"symbol": symbol.upper(), "costs": symbol_costs(self.cfg),
                "verified": bool(target["costs_verified"])}

    def start_backtest_job(self, symbol: str, payload: dict) -> dict:
        """Run a backtest in a thread and report a real progress value."""
        job_id = uuid.uuid4().hex[:12]
        job = {"id": job_id, "symbol": symbol.upper(), "status": "running",
               "progress": 0.0, "message": "Starting…", "result": None, "error": None}
        with self._jobs_lock:
            self.jobs[job_id] = job

        def progress(value: float) -> None:
            job["progress"] = round(max(0.0, min(1.0, float(value))), 3)
            job["message"] = f"Testing candles… {int(job['progress'] * 100)}%"

        def work() -> None:
            try:
                out = self.run_backtest(
                    symbol, str(payload.get("strategy", "ALL")), payload.get("profile"),
                    int(payload.get("limit", 4000)), payload.get("options") or {},
                    progress_cb=progress)
                job["result"] = out
                job["status"] = "done"
                job["progress"] = 1.0
                job["message"] = "Finished."
            except Exception as exc:  # noqa: BLE001
                job["status"] = "error"
                job["error"] = str(exc)
                job["message"] = str(exc)

        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        return {"job_id": job_id, "status": job["status"]}

    def job_status(self, job_id: str) -> dict:
        with self._jobs_lock:
            job = self.jobs.get(job_id)
        if not job:
            raise KeyError("Unknown job")
        return dict(job)

    def today_snapshot(self) -> dict:
        """Home screen: one plain status, money still at risk and the next step."""
        from backend.today import build_today

        risk = self.risk_snapshot()
        events = self.calendar.upcoming(hours=72, impact="High")
        live = sum(1 for h in self.market.health.values() if h.get("status") == "LIVE")
        checklist = [
            {"name": "Risk rules allow a new trade",
             "passes": not risk.get("lockout") and float(risk.get("headroom") or 0) > 0},
            {"name": "No daily trade or loss limit reached",
             "passes": int((risk.get("account") or {}).get("trades_today") or 0)
             < int((risk.get("limits") or {}).get("trades_per_day") or 5)
             and int((risk.get("account") or {}).get("loss_streak") or 0)
             < int((risk.get("limits") or {}).get("loss_streak") or 3)},
            {"name": "At least one live data feed", "passes": live > 0},
            {"name": "Signals must pass the validation gate before ACTIONABLE",
             "passes": True},
        ]
        d_rows = []
        for name in self.cfg.symbols:
            row = self.db.get_setting(f"d_challenge:{name}")
            if row:
                d_rows.append(row)
        out = build_today(
            risk=risk, signals=self.signals.current, events=events,
            no_trade=self.signals.no_trade, checklist=checklist,
            now_dubai=now_utc().astimezone(self._dubai()).strftime("%H:%M"),
            d_challenge=d_rows,
        )
        out["execution"] = self.execution_snapshot()
        out["risk"] = risk
        out["events"] = events[:5]
        return out

    def _stress_summary(self, symbol: str, spec, profile, h1_used, h4_used,
                        result) -> dict:
        """Run the same gate with costs x1.5 and check whether strategy D survives."""
        multiplier = float(self.cfg.backtest.get("cost_stress_multiplier", 1.5) or 1.5)
        stress_bt = Backtester(self.cfg, spec, profile, strategy="ALL",
                               rate_frame=self.rate_frame_for(symbol),
                               cost_multiplier=multiplier)
        stress_res = stress_bt.run(h1_used, h4_used)
        d_before = (result.d_holdout or {}).get("out_of_sample") or {}
        d_after = (stress_res.d_holdout or {}).get("out_of_sample") or {}
        min_pf = float(self.cfg.predict["min_profit_factor"])
        survives = stress_survival(d_before, d_after, min_pf)
        gate_checks = stress_res.validation.get("checks") or []
        gate_survives = bool(gate_checks) and all(c["passes"] for c in gate_checks)

        def pick(seg: dict) -> dict:
            return {k: seg.get(k) for k in (
                "trades", "expectancy_r", "profit_factor", "win_rate", "bootstrap",
                "profit_factor", "max_drawdown_r")}

        return {
            "cost_multiplier": multiplier,
            "costs": stress_res.evidence.get("costs"),
            "d_before": pick(d_before),
            "d_after": pick(d_after),
            "d_holdout_after": pick((stress_res.d_holdout or {}).get("holdout") or {}),
            "d_survives": survives,
            "d_rule": ("D survives when its out-of-sample trades have expectancy above 0R, "
                       "profit factor at least "
                       f"{min_pf:.2f} and the low end of the 95% average R range above 0R "
                       f"after costs x{multiplier:g}."),
            "gate_survives": gate_survives,
            "gate_checks": gate_checks,
            "run_at": now_utc().isoformat(),
        }

    def _save_d_challenge(self, symbol: str, profile, result) -> None:
        """Run and save the strategy D challenge simulator for one symbol."""
        d_trades = [t for t in result.trades if t.strategy == "D"]
        risk_pct = float(self.cfg.risk["risk_pct_per_trade"])
        runs = int(self.cfg.backtest.get("monte_carlo_runs", 10000) or 10000)
        initial = float(self.paper.state().initial_balance)
        sim = simulate_challenge(d_trades, profile, initial=initial,
                                 risk_levels=(risk_pct,), runs=runs, max_days=252)
        row = {
            "symbol": symbol.upper(), "strategy": "D", "risk_pct": risk_pct,
            "trades": len(d_trades), "simulation": sim,
            "holdout_start": (result.d_holdout or {}).get("holdout_start"),
            "updated_at": now_utc().isoformat(),
            "note": ("ESTIMATE ONLY. Whole trading days of strategy D trades are resampled. "
                     "It does not change the validation gate."),
        }
        self.db.set_setting(f"d_challenge:{symbol}", row)

    def scoreboard(self, symbols: list[str] | None = None) -> dict:
        from backend.scoreboard import build_scoreboard

        return build_scoreboard(self.cfg, self.db, symbols)

    def run_backtest(self, symbol: str, strategy: str = "ALL", profile_key: str | None = None,
                     limit: int = 4000, options: dict | None = None,
                     progress_cb=None) -> dict:
        import pandas as pd

        spec = self.cfg.symbol(symbol)
        h1_all = self.market.registry.store.load(symbol, "H1")
        h4 = self.market.registry.store.load(symbol, "H4")
        if len(h1_all) < 400:
            raise ValueError("Not enough stored H1 history. Wait for the data refresh or import a CSV.")
        profile = self.profiles.get(profile_key, self.profile)
        bt = Backtester(self.cfg, spec, profile, options=options, strategy=strategy,
                        rate_frame=self.rate_frame_for(symbol))
        # The validation gate always uses the longest stored H1, whatever limit the
        # caller asked for. Study runs (single strategy or custom options) use limit.
        gate_run = (bt.default_options and bt.strategy == "ALL")
        h1_used = h1_all if gate_run else h1_all.tail(limit)
        h4_used = h4 if not h4.empty else None
        if h4_used is not None and len(h1_used):
            h4_start = h4_used["time"].iloc[0]
            h4_end = h4_used["time"].iloc[-1]
            h1_start = h1_used["time"].iloc[0]
            h1_end = h1_used["time"].iloc[-1]
            # If stored H4 does not cover the H1 window (for example after a long CSV
            # import), derive H4 from H1 so old bars get the correct market state.
            if h4_start > h1_start + pd.Timedelta(hours=4) or h4_end < h1_end - pd.Timedelta(hours=8):
                h4_used = None
        result = bt.run(h1_used, h4_used, progress_cb=progress_cb)
        if gate_run:
            result.notes.append(
                f"Gate run uses the longest stored H1: {len(h1_used)} bars. "
                "The requested candle limit is used for study runs only."
            )
        if bt.default_options and result.strategy == "ALL" and not result.study_only:
            stress = self._stress_summary(symbol, spec, profile, h1_used, h4_used, result)
            result.stress = stress
            result.validation = dict(result.validation)
            result.validation["stress"] = stress
            self._save_d_challenge(symbol, profile, result)
        out = result.to_dict()
        if bt.default_options and result.strategy == "ALL" and not result.study_only:
            self.db.set_setting(f"validation:{symbol}", result.validation)
            self.db.set_setting(f"backtest:{symbol}", {
                "stats": out["stats"], "out_of_sample": out["out_of_sample"],
                "validation": result.validation, "evidence": out.get("evidence"),
            })
            split = (out.get("evidence") or {}).get("split_time")
            split_ts = pd.Timestamp(split) if split else None
            compact = []
            for t in result.trades:
                if split_ts is not None and pd.Timestamp(t.entry_time) < split_ts:
                    continue
                compact.append({
                    "r_multiple": round(float(t.r_multiple), 5),
                    "pnl": round(float(t.pnl), 2),
                    "end_of_data": "end of data" in str(t.exit_reason).lower(),
                })
            self.db.set_setting(f"validation_trades:{symbol}", compact)
        return out
