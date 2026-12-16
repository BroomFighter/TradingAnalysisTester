"""Builds signal cards: filters, risk gate, sizing, score, model, persistence."""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import pandas as pd

from backend.alerts import AlertService
from backend.calendar import CalendarService
from backend.config import AppConfig
from backend.data.service import MarketData
from backend.db import Database
from backend.paper import PaperAccount
from backend.predict.engine import PredictionService
from backend.risk.engine import evaluate_trade
from backend.risk.profiles import FirmProfile
from backend.risk.sizing import position_size
from backend.sessions import market_open, market_hours_note
from backend.strategies.core import Signal
from backend.strategies.engine import scan_frames
from backend.strategies.score import score_signal
from backend.timeutil import now_utc
from backend.tradingview import WORKFLOW, chart_link
from backend.rates import rate_at, rate_frame_for
from backend.validation import build_validation_view, watch_only_reason


class SignalService:
    def __init__(self, cfg: AppConfig, db: Database, market: MarketData,
                 calendar: CalendarService, prediction: PredictionService,
                 paper: PaperAccount, alerts: AlertService, profile: FirmProfile) -> None:
        self.cfg = cfg
        self.db = db
        self.market = market
        self.calendar = calendar
        self.prediction = prediction
        self.paper = paper
        self.alerts = alerts
        self.profile = profile
        self.current: list[dict] = []
        self.no_trade: dict[str, dict] = {}
        self.last_scan: datetime | None = None

    def _risk_context(self) -> tuple[Any, FirmProfile]:
        return self.paper.state(), self.profile

    async def scan_symbol(self, symbol: str) -> dict:
        spec = self.cfg.symbol(symbol)
        health = self.market.health.get(symbol) or self.market.registry.health_for(symbol)
        status = health.get("status")
        if status == "NOT CONFIGURED":
            note = {"status": "NO TRADE", "reason": health.get("note", "Feed not configured.")}
            self.no_trade[symbol] = note
            return {"symbol": symbol, "signals": [], "no_trade": note}
        if status in {"STALE", "CLOSED", "ERROR", "MISMATCHED"}:
            note = {"status": "NO TRADE",
                    "reason": f"{status}: {health.get('note', 'Feed is not current.')} Signals are suspended."}
            self.no_trade[symbol] = note
            return {"symbol": symbol, "signals": [], "no_trade": note}
        if not market_open(spec.market, now_utc()):
            note = {"status": "NO TRADE", "reason": "Market is closed. No new entries."}
            self.no_trade[symbol] = note
            return {"symbol": symbol, "signals": [], "no_trade": note}

        h1, h4, d1 = self.market.analysis_frames(symbol)
        if h1 is None or h4 is None or h1.empty or h4.empty:
            note = {"status": "NO TRADE", "reason": "No closed candles stored yet."}
            self.no_trade[symbol] = note
            return {"symbol": symbol, "signals": [], "no_trade": note}
        quote = self.market.quote(symbol)
        blocked, event = self.calendar.is_blocked(symbol, int(self.cfg.strategy["filters"]["news_window_minutes"]))
        spread = self.market.spread(symbol)
        sigs = scan_frames(
            symbol, spec.market, h1, h4, d1, self.cfg.raw,
            quote_available=quote is not None, spread=spread, stale=False,
            news_blocked=blocked, calendar_available=self.calendar.available,
        )
        if not sigs:
            reason = (f"NO TRADE: no strategy trigger on the last closed H1 candle. "
                      f"Market state: {self.market.state(symbol).get('state', 'UNKNOWN')}.")
            if blocked and event:
                reason = f"NO TRADE: {event['title']} is within the news window."
            note = {"status": "NO TRADE", "reason": reason}
            self.no_trade[symbol] = note
            return {"symbol": symbol, "signals": [], "no_trade": note}
        self.no_trade.pop(symbol, None)
        cards = [self._to_card(sig) for sig in sigs]
        for card in cards:
            self.db.insert_signal(card)
        self._alert_new(cards)
        return {"symbol": symbol, "signals": cards, "no_trade": None}

    async def scan_all(self) -> dict:
        out = []
        signals: list[dict] = []
        for symbol in self.cfg.symbols:
            try:
                res = await self.scan_symbol(symbol)
            except Exception as exc:  # noqa: BLE001
                res = {"symbol": symbol, "signals": [],
                       "no_trade": {"status": "NO TRADE", "reason": f"Scan error: {type(exc).__name__}: {exc}"}}
            out.append(res)
            signals.extend(res["signals"])
        signals.sort(key=lambda s: s["score"], reverse=True)
        self.current = signals
        self.last_scan = now_utc()
        self._resolve_predictions()
        self._log_direction_predictions()
        return {"scanned_at": self.last_scan.isoformat(), "symbols": out,
                "signals": signals, "count": len(signals)}

    def _log_direction_predictions(self) -> None:
        """Append each direction prediction once per closed candle, before the outcome is known."""
        for symbol in self.cfg.symbols:
            report = self.prediction.report(symbol, "direction") or {}
            if not report.get("edge"):
                continue
            h1 = self.market.frames.get(symbol, {}).get("H1")
            h4 = self.market.frames.get(symbol, {}).get("H4")
            if h1 is None or h4 is None or h1.empty or h4.empty:
                continue
            try:
                self.prediction.predict_direction(
                    symbol, h1, h4,
                    k_atr=float(self.cfg.predict["dir_k_4h"]),
                    horizon=int(self.cfg.predict["horizon_h1_candles"]) // 12,
                    log=True,
                )
            except Exception:  # noqa: BLE001
                continue

    def _alert_new(self, cards: list[dict]) -> None:
        for card in cards:
            if card["status"] != "ACTIONABLE":
                continue
            key = f"alerted:{card['symbol']}:{card['candle_time']}:{card['strategy']}"
            if self.db.get_setting(key):
                continue
            self.db.set_setting(key, True)
            import asyncio

            message = (f"{card['direction']} {card['symbol']} ({card['strategy_name']}) "
                       f"entry {card['entry']:.5g}, stop {card['stop']:.5g}, "
                       f"TP1 {card['tp1']:.5g}. Score {card['score']}/100.")
            try:
                asyncio.create_task(self.alerts.send("signal", message, card))
            except RuntimeError:
                pass

    def _validation(self, symbol: str) -> dict:
        data = self.db.get_setting(f"validation:{symbol}")
        return data or {}

    def _to_card(self, sig: Signal) -> dict:
        spec = self.cfg.symbol(sig.symbol)
        state, profile = self._risk_context()
        risk_pct = float(self.cfg.risk["risk_pct_per_trade"])
        risk_cash = float(state.initial_balance) * risk_pct / 100
        decision = evaluate_trade(
            state, profile, self.cfg.risk, risk_cash, sig.symbol, spec.market,
            correlated_open_risk=self._group_risk(),
        )
        size_cash = risk_cash * float(decision.size_multiplier)
        # Use the same USD conversion as the backtest and paper account for cross pairs.
        rates = rate_frame_for(self.cfg, self.market.registry.store, sig.symbol)
        when = sig.created_at or sig.candle_time
        rate = rate_at(rates, when) if spec.tick_value_mode == "cross" else None
        size = position_size(spec, size_cash, sig.entry, sig.stop,
                             self.profile.commission_for(spec.market),
                             int(self.cfg.backtest["slippage_ticks"]),
                             rate=rate)
        try:
            h1_for_model, h4_for_model, _ = self.market.analysis_frames(sig.symbol)
        except Exception:  # noqa: BLE001
            h1_for_model = h4_for_model = None
        model = self.prediction.signal_probability(sig.symbol, sig, h1_for_model, h4_for_model)
        view = build_validation_view(self.cfg, self.db, self.prediction,
                                     self.market.registry.store, sig.symbol,
                                     h1=h1_for_model)
        # ACTIONABLE needs both the saved gate pass and a saved model file that passed the gate.
        model_edge = bool(view["model"].get("edge")) and bool((model or {}).get("edge"))

        status = "WATCH ONLY"
        reasons = list(sig.status_reasons)
        if sig.status == "BLOCKED":
            status = "BLOCKED"
        elif not decision.allowed:
            status = "BLOCKED"
            reasons.extend(c.name + ": " + c.detail for c in decision.checks if not c.passed)
        elif size.below_min_lot:
            status = "BLOCKED"
            reasons.append(size.reason)
        else:
            if view["gate"].get("status") == "VALIDATED" and model_edge:
                status = "ACTIONABLE"
                reasons.append("Out-of-sample backtest passed the validation gate and the model has "
                               "walk-forward edge for this symbol.")
            else:
                reasons.append(watch_only_reason(view))
        if sig.expires_at and now_utc() >= sig.expires_at:
            status = "EXPIRED"
            reasons.append("The signal expired after one H1 candle.")

        card = sig.to_dict()
        card.update({
            "id": None,
            "status": status,
            "status_reasons": reasons,
            "position": {
                "lots": float(size.lots), "below_min": size.below_min_lot,
                "loss_per_lot": float(size.loss_per_lot), "risk_cash": float(size.actual_risk),
                "risk_pct_of_initial": round(float(size.actual_risk) / float(state.initial_balance) * 100, 3),
                "commission": self.profile.commission_for(spec.market) * float(size.lots),
            },
            "risk": decision.as_dict(),
            "model": model or {
                "edge": False, "status": "NO EDGE",
                "note": view["model"].get("note") or
                        "No calibrated signal model has beaten the baseline for this symbol. "
                        "Train it in the Prediction panel first.",
            },
            "backtest": self._validation(sig.symbol),
            "validation_view": view,
            "expiry_countdown_seconds": max(0, int((sig.expires_at - now_utc()).total_seconds()))
            if sig.expires_at else 0,
            "market_session": self.market.health.get(sig.symbol, {}).get("status"),
            "hours_note": market_hours_note(spec.market, now_utc()),
            "tradingview": chart_link(spec, "H1"),
            "execution": self.db.get_setting("execution_mode", "tradingview_paper"),
            "workflow": WORKFLOW,
        })
        saved = self.db.one(
            """SELECT id FROM signals WHERE symbol=? AND candle_time=? AND strategy=? AND direction=?""",
            (sig.symbol, sig.candle_time.isoformat(), sig.strategy, sig.direction),
        )
        if saved:
            card["id"] = saved["id"]
        return card

    def _group_risk(self) -> dict:
        return {}

    def _resolve_predictions(self) -> None:
        """Score pending predictions whose horizon has passed."""
        pending = self.db.query("SELECT * FROM predictions WHERE outcome IS NULL ORDER BY id")
        for pred in pending:
            h1 = self.market.frames.get(pred["symbol"], {}).get("H1")
            if h1 is None or h1.empty:
                continue
            times = pd.to_datetime(h1["time"], utc=True)
            start = pd.Timestamp(pred["candle_time"])
            if start.tzinfo is None:
                start = start.tz_localize("UTC")
            after = h1[times > start]
            if len(after) < 4:
                continue
            future = after.iloc[:4]
            ref = float(h1[times == start]["close"].iloc[0]) if (times == start).any() else None
            if ref is None:
                continue
            atr_series = self.market.enriched(pred["symbol"], "H1")["atr"]
            atr_val = float(atr_series.iloc[-1]) if not atr_series.empty else 0.0
            outcome = "other"
            if atr_val > 0:
                hit_up = (future["high"] >= ref + atr_val).any()
                hit_down = (future["low"] <= ref - atr_val).any()
                outcome = "up" if hit_up and not hit_down else "down" if hit_down and not hit_up else "other"
            self.db.resolve_prediction(int(pred["id"]), outcome, 1 if outcome == "up" else 0)
