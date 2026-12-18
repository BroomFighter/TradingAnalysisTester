"""Paper trading account and journal. Uses the same risk and sizing code as live."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

import pandas as pd

from backend.config import AppConfig
from backend.db import Database
from backend.risk.engine import AccountState, compute_floors, evaluate_trade
from backend.risk.profiles import FirmProfile
from backend.risk.sizing import conversion_factor, loss_per_lot, position_size
from backend.timeutil import now_utc


class PaperAccount:
    def __init__(self, cfg: AppConfig, db: Database, profile: FirmProfile,
                 initial_balance: float = 100_000.0) -> None:
        self.cfg = cfg
        self.db = db
        self.profile = profile
        self.initial = initial_balance
        self._ensure_row()

    def _ensure_row(self) -> None:
        row = self.db.one("SELECT * FROM account WHERE id=1")
        if not row:
            self.db.execute(
                """INSERT INTO account(id, profile, initial_balance, balance, equity,
                   midnight_balance, highest_midnight_balance, day, mode)
                   VALUES (1,?,?,?,?,?,?,?,'paper')""",
                (self.profile.key, self.initial, self.initial, self.initial, self.initial,
                 self.initial, date.today().isoformat()),
            )
        else:
            self._roll_day()

    def _roll_day(self) -> None:
        row = self.db.one("SELECT * FROM account WHERE id=1")
        today = now_utc().astimezone(self._tz()).date().isoformat()
        if row and row["day"] != today:
            self.db.execute(
                "UPDATE account SET day=?, midnight_balance=balance, "
                "highest_midnight_balance=max(highest_midnight_balance, balance) WHERE id=1",
                (today,),
            )

    def _tz(self):
        from zoneinfo import ZoneInfo

        return ZoneInfo(self.profile.reset_timezone)

    def open_trades(self) -> list[dict]:
        return self.db.query("SELECT * FROM paper_trades WHERE status='OPEN' ORDER BY id")

    def closed_trades(self, limit: int = 500) -> list[dict]:
        return self.db.query("SELECT * FROM paper_trades WHERE status='CLOSED' ORDER BY id DESC LIMIT ?",
                             (limit,))

    def _rate_for(self, spec, price: float) -> float | None:
        """USD conversion rate for cross-quoted symbols (for example USDJPY for EURJPY)."""
        if spec.tick_value_mode != "cross" or not spec.rate_symbol:
            return None
        quote = self.db.get_setting(f"quote:{spec.rate_symbol}")
        if quote and quote.get("last"):
            try:
                return float(quote["last"])
            except (TypeError, ValueError):
                return None
        return None

    def _factor(self, spec, price: float) -> float:
        return float(conversion_factor(spec, price, self._rate_for(spec, price)))

    def _fee_per_lot(self, spec, price: float, rate: float | None) -> float:
        """Commission for one lot on one side, using the symbol cost settings."""
        mode = getattr(spec, "commission_mode", "per_lot") or "per_lot"
        value = getattr(spec, "commission_value", None)
        if value is None:
            value = self.profile.commission_for(spec.market)
        value = float(value)
        if mode == "per_lot":
            return value
        if mode == "percent":
            factor = float(conversion_factor(spec, price, rate))
            return value / 100.0 * price * spec.contract_size * factor
        return value

    def _leg_net(self, t: dict, spec, price: float, lots: float, initial_lots: float) -> tuple[float, float]:
        """Gross P&L and all costs for one leg, using mid-to-mid prices.

        Costs: commission on entry and exit, the full bid-ask spread, and
        slippage on entry and exit. The same assumptions as the backtester.
        """
        entry = float(t["entry"])
        factor = self._factor(spec, price)
        unit = lots * spec.contract_size * factor
        if t["direction"] == "BUY":
            gross = (price - entry) * unit
        else:
            gross = (entry - price) * unit
        entry_rate = self._rate_for(spec, entry)
        exit_rate = self._rate_for(spec, price)
        mode = getattr(spec, "commission_mode", "per_lot") or "per_lot"
        if mode == "fixed":
            fee_value = float(spec.commission_value if spec.commission_value is not None
                              else self.profile.commission_for(spec.market))
            share = lots / initial_lots if initial_lots else 1.0
            commission = fee_value * share * 2
        else:
            commission = (self._fee_per_lot(spec, entry, entry_rate) * lots
                          + self._fee_per_lot(spec, price, exit_rate) * lots)
        spread_cost = spec.spread_ticks * spec.tick_size * unit
        slip_cost = 2 * spec.slippage_ticks * spec.tick_size * unit
        total_cost = commission + spread_cost + slip_cost
        return gross - total_cost, total_cost

    def equity(self) -> float:
        row = self.db.one("SELECT balance FROM account WHERE id=1")
        balance = float(row["balance"]) if row else self.initial
        open_pnl = 0.0
        for t in self.open_trades():
            quote = self._price(t["symbol"])
            if quote is None:
                continue
            spec = self.cfg.symbol(t["symbol"])
            factor = self._factor(spec, quote)
            if t["direction"] == "BUY":
                open_pnl += (quote - t["entry"]) * t["lots"] * spec.contract_size * factor
            else:
                open_pnl += (t["entry"] - quote) * t["lots"] * spec.contract_size * factor
        return balance + open_pnl

    def _price(self, symbol: str) -> float | None:
        quote = self.db.get_setting(f"quote:{symbol}")
        if quote:
            return float(quote.get("last")) if quote.get("last") else None
        return None

    def state(self) -> AccountState:
        self._roll_day()
        row = self.db.one("SELECT * FROM account WHERE id=1")
        open_risk = 0.0
        for t in self.open_trades():
            open_risk += float(t["risk_cash"] or 0)
        today = now_utc().astimezone(self._tz()).date().isoformat()
        day_trades = self.db.query(
            "SELECT * FROM paper_trades WHERE substr(opened_at,1,10)=? ", (today,))
        realized = self.db.one(
            "SELECT COALESCE(SUM(pnl),0) AS pnl FROM paper_trades WHERE status='CLOSED'") or {"pnl": 0}
        return AccountState(
            initial_balance=Decimal(str(row["initial_balance"])),
            balance=Decimal(str(row["balance"])),
            equity=Decimal(str(round(self.equity(), 2))),
            midnight_balance=Decimal(str(row["midnight_balance"])),
            highest_midnight_balance=Decimal(str(row["highest_midnight_balance"])),
            highest_closed_balance=Decimal(str(row["balance"])),
            open_risk_cash=Decimal(str(round(open_risk, 2))),
            trades_today=len(day_trades),
            consecutive_losses_today=self._loss_streak(today),
            total_profit=Decimal(str(realized["pnl"])),
            best_day_profit=Decimal("0"),
        )

    def _loss_streak(self, day: str) -> int:
        rows = self.db.query(
            "SELECT pnl FROM paper_trades WHERE status='CLOSED' AND substr(closed_at,1,10)=? ORDER BY id DESC",
            (day,))
        streak = 0
        for r in rows:
            if r["pnl"] is not None and r["pnl"] < 0:
                streak += 1
            else:
                break
        return streak

    def can_open(self, symbol: str, risk_cash: float) -> dict:
        spec = self.cfg.symbol(symbol)
        state = self.state()
        decision = evaluate_trade(state, self.profile, self.cfg.risk, risk_cash, symbol, spec.market)
        return decision.as_dict()

    def open_from_signal(self, signal_payload: dict, fill_price: float | None = None,
                         lots: float | None = None, venue: str = "propdesk",
                         stop: float | None = None, tp1: float | None = None,
                         tp2: float | None = None) -> dict:
        status = str(signal_payload.get("status") or "").upper()
        if status and status != "ACTIONABLE":
            if status == "WATCH ONLY":
                return {"ok": False,
                        "error": ("This signal is WATCH ONLY. The strategy is not validated for "
                                  "this symbol, so a paper fill is refused. Run the backtest lab.")}
            return {"ok": False, "error": f"Signal is {status}; a paper fill is refused."}
        symbol = signal_payload["symbol"]
        spec = self.cfg.symbol(symbol)
        direction = signal_payload["direction"]
        planned_entry = float(signal_payload["entry"])
        entry = float(fill_price) if fill_price is not None else planned_entry
        stop = float(stop) if stop is not None else float(signal_payload["stop"])
        tp1 = tp1 if tp1 is not None else signal_payload.get("tp1")
        tp2 = tp2 if tp2 is not None else signal_payload.get("tp2")
        atr = float(signal_payload.get("atr") or 0)
        chase_limit = float(self.cfg.strategy["filters"]["max_chase_atr"]) * atr
        if atr > 0 and abs(entry - planned_entry) > chase_limit:
            return {"ok": False,
                    "error": (f"Fill {entry} is more than {chase_limit:.5g} away from the planned entry "
                              f"{planned_entry}. Do not chase this trade.")}
        if direction == "BUY" and entry <= stop:
            return {"ok": False, "error": "For a BUY, the stop must be below the fill price."}
        if direction == "SHORT" and entry >= stop:
            return {"ok": False, "error": "For a SHORT, the stop must be above the fill price."}
        risk_cash = float(self.cfg.risk["risk_pct_per_trade"]) / 100 * self.initial
        existing = self.db.one(
            "SELECT id FROM paper_trades WHERE symbol=? AND status='OPEN'", (symbol,))
        if existing:
            return {"ok": False, "error": f"{symbol} already has an open paper trade"}

        rate = self._rate_for(spec, entry)
        fee_per_lot = self._fee_per_lot(spec, entry, rate)
        slippage_ticks = int(getattr(spec, "slippage_ticks", self.cfg.backtest["slippage_ticks"]))
        size = position_size(spec, risk_cash, entry, stop,
                             fee_per_lot, slippage_ticks, rate=rate)
        if lots is not None:
            chosen = float(lots)
            if chosen <= 0:
                return {"ok": False, "error": "Lot size must be positive."}
            if chosen < spec.min_lot:
                return {"ok": False, "error": f"{chosen} is below the minimum lot {spec.min_lot}."}
            step = float(spec.lot_step)
            if abs(round(chosen / step) - chosen / step) > 1e-6:
                return {"ok": False, "error": f"Lot size must be a multiple of {step}."}
            from decimal import Decimal

            lpl = loss_per_lot(spec, abs(entry - stop), entry,
                               fee_per_lot, slippage_ticks, rate=rate)
            actual_risk = float(Decimal(str(chosen)) * lpl)
            if actual_risk > risk_cash * 1.01:
                return {"ok": False,
                        "error": (f"{chosen} lots risk {actual_risk:.2f}, above the per-trade budget "
                                  f"{risk_cash:.2f}. Reduce the size.")}
            size_cash = actual_risk
        else:
            if size.below_min_lot:
                return {"ok": False, "error": size.reason}
            chosen = float(size.lots)
            size_cash = float(size.actual_risk)

        gate = self.can_open(symbol, size_cash)
        if not gate["allowed"]:
            return {"ok": False, "error": "Risk engine blocked this trade", "risk": gate}

        cur = self.db.execute(
            """INSERT INTO paper_trades
               (signal_id, symbol, direction, strategy, lots, initial_lots, entry, stop, tp1, tp2,
                opened_at, status, profile, risk_cash, venue, notes, partial_pnl, planned_entry)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (signal_payload.get("id"), symbol, direction,
             signal_payload["strategy"], chosen, chosen, entry, stop, tp1, tp2,
             now_utc().isoformat(), "OPEN", self.profile.key, size_cash, venue,
             (f"Signal entry {planned_entry}. Costs on paper: spread {spec.spread_ticks} ticks, "
              f"slippage {slippage_ticks} ticks per side, commission "
              f"{spec.commission_value} {spec.commission_mode} per side."),
             0.0, planned_entry),
        )
        return {"ok": True, "trade_id": cur.lastrowid, "lots": chosen,
                "risk_cash": size_cash, "venue": venue, "entry": entry,
                "chase_used": round(abs(entry - planned_entry), 6), "risk": gate,
                "costs": {"spread_ticks": spec.spread_ticks,
                          "slippage_ticks": slippage_ticks,
                          "commission_mode": spec.commission_mode,
                          "commission_value": spec.commission_value}}

    def update_prices(self, quotes: dict[str, float]) -> list[dict]:
        """Fill paper trades when live price touches stop or targets."""
        closed = []
        for t in self.open_trades():
            price = quotes.get(t["symbol"])
            if price is None:
                continue
            long = t["direction"] == "BUY"
            stop_hit = price <= t["stop"] if long else price >= t["stop"]
            tp1_hit = t["tp1"] is not None and (price >= t["tp1"] if long else price <= t["tp1"])
            tp2_hit = t["tp2"] is not None and (price >= t["tp2"] if long else price <= t["tp2"])
            if stop_hit:
                closed.append(self._close_trade(t, t["stop"], "stop"))
            elif tp2_hit:
                closed.append(self._close_trade(t, t["tp2"], "TP2"))
            elif tp1_hit and not t["tp1_done"]:
                spec = self.cfg.symbol(t["symbol"])
                initial = float(t.get("initial_lots") or t["lots"])
                if t["tp2"] is None:
                    closed.append(self._close_trade(t, t["tp1"], "Target (single target)"))
                else:
                    half = initial / 2.0
                    net, cost = self._leg_net(t, spec, float(t["tp1"]), half, initial)
                    runner = initial - half
                    partial_cost = float(t.get("partial_cost") or 0.0) + float(cost)
                    self.db.execute(
                        "UPDATE paper_trades SET tp1_done=1, stop=?, lots=?, partial_pnl=?, "
                        "partial_cost=? WHERE id=?",
                        (t["entry"], runner, net, partial_cost, t["id"]),
                    )
                    self.db.execute("UPDATE account SET balance = balance + ?, "
                                    "equity = equity + ? WHERE id=1", (net, net))
                    t["tp1_done"] = 1
                    t["stop"] = t["entry"]
                    t["lots"] = runner
                    t["partial_pnl"] = net
                    t["partial_cost"] = partial_cost
        return closed

    def _close_trade(self, t: dict, price: float, reason: str) -> dict:
        spec = self.cfg.symbol(t["symbol"])
        initial = float(t.get("initial_lots") or t["lots"])
        partial = float(t.get("partial_pnl") or 0.0)
        runner_pnl, runner_cost = self._leg_net(
            t, spec, float(price), float(t["lots"]), initial)
        total_cost = float(t.get("partial_cost") or 0.0) + float(runner_cost)
        total_pnl = partial + runner_pnl
        risk = float(t["risk_cash"] or 0)
        r = total_pnl / risk if risk else 0.0
        self.db.execute(
            "UPDATE paper_trades SET status='CLOSED', closed_at=?, exit_price=?, pnl=?, "
            "r_multiple=?, tp1_done=?, cost_total=? WHERE id=?",
            (now_utc().isoformat(), price, total_pnl, r, t.get("tp1_done", 0),
             total_cost, t["id"]),
        )
        # The TP1 partial was already added to the balance when it closed.
        self.db.execute("UPDATE account SET balance = balance + ? WHERE id=1", (runner_pnl,))
        row = self.db.one("SELECT * FROM account WHERE id=1")
        self.db.execute("UPDATE account SET equity=? WHERE id=1", (row["balance"],))
        return {"trade_id": t["id"], "symbol": t["symbol"], "exit": price,
                "reason": reason, "pnl": round(total_pnl, 2), "r": round(r, 3),
                "partial_pnl": round(partial, 2), "runner_pnl": round(runner_pnl, 2),
                "costs": round(total_cost, 2)}

    def manual_close(self, trade_id: int, price: float) -> dict | None:
        t = self.db.one("SELECT * FROM paper_trades WHERE id=? AND status='OPEN'", (trade_id,))
        if not t:
            return None
        return self._close_trade(t, price, "manual")

    def readiness(self) -> dict:
        closed = self.closed_trades(1000)
        days = {t["closed_at"][:10] for t in closed if t["closed_at"]}
        rs = [t["r_multiple"] for t in closed if t["r_multiple"] is not None]
        expectancy = sum(rs) / len(rs) if rs else 0.0
        breach_rows = self.db.query("SELECT COUNT(*) AS n FROM paper_trades WHERE status='CLOSED' AND pnl < -risk_cash*1.01")
        breach_count = int(breach_rows[0]["n"]) if breach_rows else 0
        checks = [
            {"name": "30 different trading days", "value": len(days), "target": 30, "passes": len(days) >= 30},
            {"name": "50 closed paper trades", "value": len(closed), "target": 50, "passes": len(closed) >= 50},
            {"name": "Positive expectancy after costs", "value": round(expectancy, 3),
             "target": "> 0R", "passes": expectancy > 0},
            {"name": "No risk-rule breaches", "value": breach_count, "target": 0, "passes": breach_count == 0},
        ]
        return {"checks": checks, "ready": all(c["passes"] for c in checks),
                "note": ("You meet the readiness checks. Still treat a challenge as a cost you can lose."
                         if all(c["passes"] for c in checks)
                         else "Do not buy a challenge yet. Keep paper trading until every check passes."),
                "venues": {v["venue"]: v["n"] for v in self.db.query(
                    "SELECT venue, COUNT(*) AS n FROM paper_trades WHERE status='CLOSED' GROUP BY venue")}}
