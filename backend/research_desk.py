"""Local multi-agent research desk, adapted from Tauric Research TradingAgents.

Features modelled on TradingAgents (Apache-2.0):
- plan mode and auto mode
- specialist agents (quant, macro, risk, equity)
- skills that choose the agents and the method
- numbered sources for every figure
- saved sessions, resume, search, delete, Markdown export and print view
- memory notes recalled as context, never as current evidence
- optional custom agents and skills from Markdown files

This module only reads stored data and computes numbers. It never changes a
signal, a validation result, or a risk rule. There is no order-placing code.
"""
from __future__ import annotations

import html
import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import yaml

from backend.analysis import symbol_analysis
from backend.config import ROOT
from backend.timeutil import DUBAI, now_utc

TRADINGAGENTS_URL = "https://github.com/TauricResearch/TradingAgents"
RESEARCH_DIR = ROOT / "research"

BUILTIN_AGENTS: list[dict[str, Any]] = [
    {
        "id": "quant", "label": "Quant Research", "engine": "quant",
        "description": "How the instrument has traded: returns, volatility, drawdowns, "
                       "correlations, trend, momentum and key levels.",
        "tools": ["quote", "price_history", "technicals", "correlations", "markets"],
        "steps": 12, "tier": "quick", "source": "built-in",
    },
    {
        "id": "macro", "label": "Macro Strategy", "engine": "macro",
        "description": "The backdrop: cross-asset moves, the economic calendar and the tone "
                       "of stored news. Rates, inflation and yield-curve series are not connected.",
        "tools": ["quote", "price_history", "markets", "calendar", "news"],
        "steps": 12, "tier": "quick", "source": "built-in",
    },
    {
        "id": "risk", "label": "Risk Analysis", "engine": "risk",
        "description": "What could make a position lose: volatility, tail loss, drawdown, "
                       "events, account headroom and validation gaps.",
        "tools": ["quote", "price_history", "technicals", "calendar", "account_risk", "backtest_gate"],
        "steps": 12, "tier": "quick", "source": "built-in",
    },
    {
        "id": "equity", "label": "Company Research", "engine": "equity",
        "description": "Company context for a stock from price, peers and news. Financial "
                       "statements, filings, estimates and ownership data are not connected.",
        "tools": ["quote", "price_history", "technicals", "news", "markets"],
        "steps": 12, "tier": "quick", "source": "built-in",
    },
]

BUILTIN_SKILLS: list[dict[str, Any]] = [
    {
        "id": "full-analysis", "label": "Full analysis", "group": "Markets",
        "description": "A full research view of one instrument: trend and risk, macro backdrop, "
                       "company context for stocks, and what would change the view.",
        "agents": ["quant", "macro", "risk", "equity"], "multi": False, "min_symbols": 1,
        "max_symbols": 1, "available": True,
        "method": ["Recall prior notes for context.", "Brief Quant, Macro, Risk and Company "
                   "(stocks only) in parallel.", "Weigh evidence into one sourced view.",
                   "Name what is missing and what would break the view."],
    },
    {
        "id": "technical-analysis", "label": "Technical analysis", "group": "Markets",
        "description": "One instrument's trend, momentum, volatility, price levels and the "
                       "conditions that would change the picture.",
        "agents": ["quant", "risk"], "multi": False, "min_symbols": 1, "max_symbols": 1,
        "available": True,
        "method": ["Measure returns, volatility and trend from daily and intraday bars.",
                   "Read RSI, ADX, ATR, moving averages and key levels.",
                   "State the invalidation levels and event risk."],
    },
    {
        "id": "market-brief", "label": "Market brief", "group": "Markets",
        "description": "What moved the instrument and its peers in the latest session, plus "
                       "the next events and news tone.",
        "agents": ["macro", "quant"], "multi": False, "min_symbols": 1, "max_symbols": 1,
        "available": True,
        "method": ["Compare the instrument with related markets.",
                   "Read the latest returns, trend and calendar events.",
                   "Summarise the tone of stored headlines."],
    },
    {
        "id": "macro-outlook", "label": "Macro outlook", "group": "Markets",
        "description": "Cross-asset moves, upcoming economic events and news tone around one "
                       "instrument. No rates or inflation series are connected.",
        "agents": ["macro", "quant"], "multi": False, "min_symbols": 1, "max_symbols": 1,
        "available": True,
        "method": ["Read cross-asset returns over 20 sessions.",
                   "List high-impact events for the next 72 hours.",
                   "Measure the tone of stored headlines and name the data gaps."],
    },
    {
        "id": "scenario-analysis", "label": "Scenario analysis", "group": "Valuation",
        "description": "Bull, base and bear paths with technical triggers, drivers and signs "
                       "that would show each case unfolding. No invented probabilities.",
        "agents": ["quant", "macro", "risk"], "multi": False, "min_symbols": 1, "max_symbols": 1,
        "available": True,
        "method": ["Use key levels and ATR to define triggers.",
                   "Give drivers and watching points for bull, base and bear.",
                   "State the invalidation conditions without probabilities."],
    },
    {
        "id": "risk-assessment", "label": "Risk assessment", "group": "Risk",
        "description": "Price risk, tail loss, drawdown, events, account headroom and what "
                       "would show the risk early.",
        "agents": ["risk", "quant"], "multi": False, "min_symbols": 1, "max_symbols": 1,
        "available": True,
        "method": ["Measure volatility, drawdown, VaR and expected shortfall.",
                   "Check the validation gate, feed health and account headroom.",
                   "List early warning signs and what the data cannot see."],
    },
    {
        "id": "portfolio-review", "label": "Portfolio review", "group": "Risk",
        "description": "How holdings or a selected basket behave together: weights, correlation, "
                       "combined volatility, drawdown, tail risk and risk share.",
        "agents": ["risk", "quant"], "multi": True, "min_symbols": 1, "max_symbols": 5,
        "available": True,
        "method": ["Use open paper trades by risk weight, or an equal-weight study basket.",
                   "Align daily returns on the dates all holdings share.",
                   "Measure combined risk, correlation and each holding's share of variance."],
    },
    {
        "id": "thesis-review", "label": "Thesis review", "group": "Risk",
        "description": "A challenge to the current research tilt: the strongest case against, "
                       "a pre-mortem and the developments that would break the view.",
        "agents": ["risk", "macro", "quant"], "multi": False, "min_symbols": 1, "max_symbols": 1,
        "available": True,
        "method": ["Read the current tilt from the evidence.",
                   "Assign a devil's advocate case from the opposite evidence.",
                   "List thesis-breaking risks and early signs."],
    },
    {
        "id": "performance-comparison", "label": "Performance comparison", "group": "Markets",
        "description": "Two to five instruments side by side on the same dates and windows: "
                       "returns, volatility, drawdown, risk-adjusted return and RSI.",
        "agents": ["quant"], "multi": True, "min_symbols": 2, "max_symbols": 5,
        "available": True,
        "method": ["Use the same daily window for every instrument.",
                   "Compare returns, volatility, drawdown, Sortino and Calmar.",
                   "State the window with the table because rankings can reverse."],
    },
    {
        "id": "company-snapshot", "label": "Company snapshot", "group": "Companies",
        "description": "A quick stock picture from price, peers and news. Financial statements "
                       "and filings are not connected.",
        "agents": ["equity", "quant", "risk"], "multi": False, "min_symbols": 1, "max_symbols": 1,
        "available": True,
        "method": ["Read the stock's price history, peers and stored news.",
                   "Separate observed figures from missing fundamentals.",
                   "Give a research view with the gaps named."],
    },
]

UNAVAILABLE_SKILLS: list[dict[str, Any]] = [
    {"id": "earnings-preview", "label": "Earnings preview", "group": "Companies"},
    {"id": "earnings-review", "label": "Earnings review", "group": "Companies"},
    {"id": "filing-review", "label": "Filing review", "group": "Companies"},
    {"id": "dcf-valuation", "label": "DCF valuation", "group": "Valuation"},
    {"id": "relative-valuation", "label": "Relative valuation", "group": "Valuation"},
    {"id": "sector-review", "label": "Sector review", "group": "Companies"},
]
UNAVAILABLE_REASON = ("Needs company statements, filings, analyst estimates or valuation data. "
                      "PropDesk has no connected source for these yet, so the skill is left out "
                      "instead of inventing figures.")

BENCHMARKS: dict[str, list[str]] = {
    "forex": ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "NZDUSD",
              "XAUUSD", "US30", "BTC"],
    "metals": ["XAUUSD", "XAGUSD", "USOIL", "USDJPY", "US30", "BTC"],
    "energy": ["USOIL", "XAUUSD", "USDCAD", "US30", "BTC"],
    "indices": ["US30", "NAS100", "SPX500", "GER40", "USOIL", "XAUUSD", "BTC", "USDJPY"],
    "crypto": ["BTC", "ETH", "SOL", "BNB", "XRP", "NAS100", "SPX500", "XAUUSD", "EURUSD"],
    "stocks": ["SPX500", "NAS100", "US30", "XAUUSD", "BTC", "USDJPY"],
}

SYMBOL_KEYWORDS: dict[str, list[str]] = {
    "EURUSD": ["eurusd", "euro", "ecb", "eurozone"],
    "GBPUSD": ["gbpusd", "pound", "sterling", "boe"],
    "USDJPY": ["usdjpy", "yen", "boj", "japan"],
    "AUDUSD": ["audusd", "aussie", "rba", "australia"],
    "USDCAD": ["usdcad", "loonie", "cad", "canada"],
    "USDCHF": ["usdchf", "franc", "snb", "swiss"],
    "NZDUSD": ["nzdusd", "kiwi", "rbnz", "zealand"],
    "EURJPY": ["eurjpy", "euro", "yen"],
    "GBPJPY": ["gbpjpy", "pound", "yen"],
    "XAUUSD": ["xauusd", "gold", "xau", "bullion"],
    "XAGUSD": ["xagusd", "silver", "xag"],
    "USOIL": ["usoil", "crude", "oil", "opec", "wti"],
    "US30": ["us30", "dow", "wall street"],
    "NAS100": ["nas100", "nasdaq"],
    "SPX500": ["spx500", "s&p 500", "s&p500"],
    "GER40": ["ger40", "dax", "germany"],
    "BTC": ["btc", "bitcoin"],
    "ETH": ["eth", "ethereum", "ether"],
    "SOL": ["sol", "solana"],
    "BNB": ["bnb", "binance coin"],
    "XRP": ["xrp", "ripple"],
    "AAPL": ["aapl", "apple"],
    "MSFT": ["msft", "microsoft"],
    "NVDA": ["nvda", "nvidia"],
    "AMZN": ["amzn", "amazon"],
    "GOOGL": ["googl", "google", "alphabet"],
    "META": ["meta", "facebook"],
    "TSLA": ["tsla", "tesla"],
}

MARKET_NEWS_TERMS: dict[str, list[str]] = {
    "forex": ["dollar", "fed", "central bank", "inflation", "rate", "currency"],
    "metals": ["gold", "silver", "fed", "inflation", "rates", "dollar"],
    "energy": ["oil", "crude", "opec", "energy"],
    "indices": ["stocks", "markets", "earnings", "wall street", "s&p", "nasdaq", "dow"],
    "crypto": ["bitcoin", "crypto", "etf", "regulation", "blockchain"],
    "stocks": ["stocks", "earnings", "wall street", "markets"],
}


def _num(value: Any) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _p(value: Any, digits: int = 5) -> str:
    number = _num(value)
    if number is None:
        return "n/a"
    return f"{number:.{digits}g}"


def _pct(value: Any, digits: int = 1) -> str:
    number = _num(value)
    if number is None:
        return "n/a"
    return f"{number:+.{digits}f}%"


def _pct_plain(value: Any, digits: int = 1) -> str:
    number = _num(value)
    if number is None:
        return "n/a"
    return f"{number:.{digits}f}%"


def _iso(value: Any, fallback: str | None = None) -> str:
    if value is None or value == "":
        return fallback or now_utc().isoformat()
    try:
        ts = pd.Timestamp(value)
        if ts.tzinfo is None:
            ts = ts.tz_localize("UTC")
        return ts.tz_convert("UTC").isoformat()
    except Exception:  # noqa: BLE001
        return str(value)


def _date(value: Any) -> str:
    text = _iso(value)
    return text[:10]


def _dubai(value: Any) -> str:
    try:
        ts = pd.Timestamp(value)
        if ts.tzinfo is None:
            ts = ts.tz_localize("UTC")
        return ts.tz_convert("UTC").astimezone(DUBAI).strftime("%a %d %b %H:%M")
    except Exception:  # noqa: BLE001
        return str(value or "n/a")


def _cited(text: str, *ids: int | None) -> str:
    marks = "".join(f"[{i}]" for i in dict.fromkeys(i for i in ids if i))
    return f"{text} {marks}".strip()


def _front_matter(path: Path) -> tuple[dict[str, Any], str]:
    text = path.read_text(encoding="utf-8", errors="ignore")
    if not text.startswith("---"):
        return {}, text.strip()
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}, text.strip()
    try:
        meta = yaml.safe_load(parts[1]) or {}
    except yaml.YAMLError:
        meta = {}
    return (meta if isinstance(meta, dict) else {}), parts[2].strip()


def load_custom_agents(root: Path = RESEARCH_DIR) -> list[dict[str, Any]]:
    """Load user agents from research/agents/*.md."""
    out: list[dict[str, Any]] = []
    folder = root / "agents"
    if not folder.exists():
        return out
    for path in sorted(folder.glob("*.md")):
        if path.name.lower().startswith(("readme", "_")):
            continue
        meta, body = _front_matter(path)
        name = str(meta.get("name") or path.stem).strip().lower()
        if not re.match(r"^[a-z0-9_-]+$", name):
            continue
        tools = meta.get("tools") or ["price_history", "technicals"]
        if isinstance(tools, str):
            tools = [x.strip() for x in tools.split(",") if x.strip()]
        engine = str(meta.get("engine") or _infer_engine(name, tools)).lower()
        if engine not in {"quant", "macro", "risk", "equity"}:
            engine = "quant"
        out.append({
            "id": name, "label": str(meta.get("label") or name.replace("_", " ").title()),
            "description": str(meta.get("description") or "Custom research agent."),
            "tools": tools, "steps": int(meta.get("steps") or 12),
            "tier": str(meta.get("tier") or "quick"), "engine": engine,
            "source": "custom", "instructions": body[:1200], "path": str(path),
        })
    return out


def _infer_engine(name: str, tools: list[str]) -> str:
    joined = " ".join([name] + [str(t) for t in tools]).lower()
    if any(x in joined for x in ("risk", "statement", "balance")):
        return "risk"
    if any(x in joined for x in ("macro", "calendar", "news", "rates")):
        return "macro"
    if any(x in joined for x in ("equity", "filing", "valuation", "company")):
        return "equity"
    return "quant"


def load_custom_skills(root: Path = RESEARCH_DIR) -> list[dict[str, Any]]:
    """Load user skills from research/skills/<name>/SKILL.md."""
    out: list[dict[str, Any]] = []
    folder = root / "skills"
    if not folder.exists():
        return out
    for skill_file in sorted(folder.glob("*/SKILL.md")):
        meta, body = _front_matter(skill_file)
        name = str(meta.get("name") or skill_file.parent.name).strip().lower()
        if not re.match(r"^[a-z0-9-]+$", name):
            continue
        agents = meta.get("agents") or ["quant", "macro", "risk"]
        if isinstance(agents, str):
            agents = [x.strip() for x in agents.split(",") if x.strip()]
        agents = [str(a).strip().lower() for a in agents if str(a).strip()]
        out.append({
            "id": name, "label": str(meta.get("label") or name.replace("-", " ").title()),
            "group": str(meta.get("group") or "Custom"),
            "description": str(meta.get("description") or "Custom research skill."),
            "agents": agents, "multi": bool(meta.get("multi", False)),
            "min_symbols": 1, "max_symbols": int(meta.get("max_symbols") or (5 if meta.get("multi") else 1)),
            "available": True, "source": "custom", "method": body[:1500],
            "path": str(skill_file),
        })
    return out


class SourceRegistry:
    """Numbered sources in first-use order."""

    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []
        self._index: dict[tuple[str, str, str], int] = {}

    def add(self, tool: str, query: str, origin: str, as_of: Any, kind: str = "computed") -> int:
        key = (tool, query, origin)
        if key in self._index:
            return self._index[key]
        source_id = len(self.items) + 1
        self.items.append({
            "id": source_id, "tool": tool, "query": query, "origin": origin,
            "as_of": _iso(as_of), "kind": kind,
        })
        self._index[key] = source_id
        return source_id


class ResearchDesk:
    def __init__(self, services) -> None:
        self.services = services
        self.db = services.db

    # ------------------------------------------------------------------ catalog
    def catalog(self) -> dict[str, Any]:
        custom_agents = load_custom_agents()
        custom_skills = load_custom_skills()
        builtin_ids = {a["id"] for a in BUILTIN_AGENTS}
        agents = [dict(a) for a in BUILTIN_AGENTS] + [a for a in custom_agents if a["id"] not in builtin_ids]
        skills = [dict(s) for s in BUILTIN_SKILLS] + [s for s in custom_skills if s["id"] not in
                                                       {b["id"] for b in BUILTIN_SKILLS}]
        return {
            "engine": {
                "provider": "local", "label": "Local research engine",
                "note": ("Runs on stored PropDesk data with no model key and no external AI call. "
                         "Every figure is computed or comes from a stored source."),
            },
            "attribution": {
                "name": "TradingAgents", "author": "Tauric Research",
                "url": TRADINGAGENTS_URL, "license": "Apache-2.0",
                "note": "Agent roles, skills, plan mode, sourced answers, sessions, memory and "
                        "exports are adapted for PropDesk.",
            },
            "agents": agents,
            "skills": skills,
            "unavailable_skills": [
                {**s, "available": False, "reason": UNAVAILABLE_REASON} for s in UNAVAILABLE_SKILLS
            ],
            "limits": {
                "max_symbols": 5, "max_question_chars": 1000,
                "sessions_saved": int((self.db.one("SELECT COUNT(*) AS n FROM research_sessions") or {}).get("n", 0)),
                "memory_notes": int((self.db.one("SELECT COUNT(*) AS n FROM research_memory") or {}).get("n", 0)),
            },
            "custom_paths": {
                "agents": "research/agents/<name>.md",
                "skills": "research/skills/<name>/SKILL.md",
                "note": ("Custom agents run the local quant, macro, risk or equity tool set chosen "
                         "with the front-matter key engine. The local engine does not call an LLM."),
            },
            "disclaimer": self._disclaimer(),
        }

    # --------------------------------------------------------------- validation
    def _disclaimer(self) -> str:
        return ("Research only. Not financial advice. PropDesk never places orders. "
                "A research view never changes a signal status or the validation gate.")

    def _all_agents(self) -> dict[str, dict[str, Any]]:
        out = {a["id"]: dict(a) for a in BUILTIN_AGENTS}
        for agent in load_custom_agents():
            if agent["id"] not in out:
                out[agent["id"]] = agent
        return out

    def _all_skills(self) -> dict[str, dict[str, Any]]:
        out = {s["id"]: dict(s) for s in BUILTIN_SKILLS}
        for skill in load_custom_skills():
            if skill["id"] not in out:
                out[skill["id"]] = skill
        return out

    def _validate(self, payload: dict[str, Any]) -> tuple[dict[str, Any], list[str], str, str]:
        skills = self._all_skills()
        skill_id = str(payload.get("skill") or "full-analysis").strip().lower()
        if skill_id not in skills:
            raise ValueError(f"Unknown skill: {skill_id}")
        skill = skills[skill_id]
        raw_symbols = payload.get("symbols")
        if not isinstance(raw_symbols, list):
            raw_symbols = [payload.get("symbol")] if payload.get("symbol") else []
        symbols: list[str] = []
        for item in raw_symbols:
            symbol = str(item).strip().upper()
            if not symbol:
                continue
            if symbol not in self.services.cfg.symbols:
                raise ValueError(f"Unknown symbol {symbol}")
            if symbol not in symbols:
                symbols.append(symbol)
        if not symbols:
            raise ValueError("Choose at least one symbol.")
        if len(symbols) < int(skill.get("min_symbols", 1)):
            raise ValueError(f"{skill['label']} needs at least {skill['min_symbols']} symbols.")
        if len(symbols) > int(skill.get("max_symbols", 1)):
            raise ValueError(f"{skill['label']} takes at most {skill['max_symbols']} symbols.")
        if skill_id == "company-snapshot":
            market = self.services.cfg.symbol(symbols[0]).market
            if market != "stocks":
                raise ValueError("Company snapshot is only for stocks in the watchlist.")
        question = str(payload.get("question") or "").strip()[:1000]
        mode = str(payload.get("mode") or "auto").strip().lower()
        if mode not in {"auto", "plan"}:
            mode = "auto"
        return skill, symbols, question, mode

    # --------------------------------------------------------------------- plan
    def run(self, payload: dict[str, Any]) -> dict[str, Any]:
        skill, symbols, question, mode = self._validate(payload)
        parent_id = payload.get("parent_id")
        parent = self.get_session(int(parent_id)) if parent_id not in (None, "") else None
        plan = self._build_plan(skill, symbols, question, parent)
        if mode == "plan":
            return {
                "plan_only": True, "plan": plan, "skill": skill["id"],
                "skill_label": skill["label"], "symbols": symbols, "symbol": symbols[0],
                "question": question, "mode": "plan",
                "note": "Plan only. Nothing ran and no session was saved. Press Run plan to start.",
            }
        report = self._execute(skill, symbols, question, plan, parent)
        session_id = self._save_session(report)
        report["id"] = session_id
        return report

    def _build_plan(self, skill: dict[str, Any], symbols: list[str], question: str,
                    parent: dict[str, Any] | None) -> dict[str, Any]:
        agents = self._all_agents()
        primary = symbols[0]
        spec = self.services.cfg.symbol(primary)
        primary_market = spec.market
        selected_agents: list[str] = []
        briefs: list[dict[str, Any]] = []
        for agent_id in skill.get("agents", ["quant", "macro", "risk"]):
            if agent_id not in agents:
                continue
            if agent_id == "equity" and primary_market != "stocks" and skill["id"] != "company-snapshot":
                continue
            selected_agents.append(agent_id)
            agent = agents[agent_id]
            brief = self._brief(agent_id, skill["id"], symbols, question)
            briefs.append({
                "agent": agent_id, "label": agent["label"], "brief": brief,
                "tools": agent["tools"], "steps": agent["steps"],
            })
        steps = [
            {"step": 1, "title": "Recall prior research",
             "detail": f"Look up saved memory notes for {', '.join(symbols)}. Notes are context, not current evidence."},
        ]
        for idx, brief in enumerate(briefs, start=2):
            steps.append({"step": idx, "title": f"Brief {brief['label']}",
                          "detail": brief["brief"] + f" Tools: {', '.join(brief['tools'])}."})
        steps.append({"step": len(steps) + 1, "title": "Weigh the evidence",
                      "detail": f"Apply the {skill['label']} method: {self._method_text(skill)}"})
        steps.append({"step": len(steps) + 1, "title": "Save and cite",
                      "detail": "Number every source, save the session for resume and export, and list data gaps."})
        return {
            "title": f"{skill['label']}: {', '.join(symbols)}",
            "skill": skill["id"], "skill_label": skill["label"], "group": skill.get("group", "Custom"),
            "symbols": symbols, "primary": primary,
            "question": question or self._default_question(skill, symbols),
            "method": self._method_text(skill),
            "agents": briefs,
            "selected_agents": selected_agents,
            "steps": steps,
            "follow_up_of": parent["id"] if parent else None,
            "follow_up_note": (f"Follow-up to session #{parent['id']}: {parent['title']}" if parent else None),
            "limits": {"max_symbols": int(skill.get("max_symbols", 1)), "question_chars": 1000},
            "data_policy": ("Uses only stored PropDesk data and exact calculations. Missing data is "
                            "named. No external AI model is called."),
        }

    def _default_question(self, skill: dict[str, Any], symbols: list[str]) -> str:
        label = ", ".join(symbols)
        return f"{skill['label']} for {label} using the stored data."

    def _method_text(self, skill: dict[str, Any]) -> str:
        method = skill.get("method")
        if isinstance(method, list):
            return " ".join(str(x).rstrip(".") + "." for x in method)
        return str(method or "Read the stored data, weigh the evidence and name the gaps.")

    def _brief(self, agent_id: str, skill_id: str, symbols: list[str], question: str) -> str:
        label = ", ".join(symbols)
        focus = {
            "quant": "Measure returns, volatility, drawdown, trend, momentum and correlations.",
            "macro": "Read cross-asset moves, upcoming events and stored news tone.",
            "risk": "Weigh what could make a position lose, account limits and validation gaps.",
            "equity": "Summarise the company context available from price, peers and news.",
        }.get(agent_id, "Research the assigned question from stored data.")
        question_text = f" Question: {question}" if question else ""
        return f"{focus} Instrument(s): {label}. Skill: {skill_id}.{question_text}"

    # ------------------------------------------------------------------ execute
    def _execute(self, skill: dict[str, Any], symbols: list[str], question: str,
                 plan: dict[str, Any], parent: dict[str, Any] | None) -> dict[str, Any]:
        reg = SourceRegistry()
        primary = symbols[0]
        spec = self.services.cfg.symbol(primary)
        analysis = symbol_analysis(self.services, primary)
        if not analysis.get("available"):
            raise ValueError(analysis.get("note") or f"No stored data for {primary}.")
        memory = self._memory_recall(reg, symbols)
        agents_meta = self._all_agents()
        reports: list[dict[str, Any]] = []
        for agent_id in plan["selected_agents"]:
            agent = agents_meta[agent_id]
            engine = agent.get("engine", agent_id)
            if agent_id == "equity" and spec.market != "stocks":
                reports.append({
                    "agent": agent_id, "label": agent["label"], "status": "skipped",
                    "summary": "Company Research is left out: this instrument has no company statements or filings.",
                    "sections": [], "tables": [], "data_gaps": [], "source_ids": [],
                })
                continue
            if engine == "quant":
                report = self._agent_quant(reg, symbols, question, skill["id"], analysis)
            elif engine == "macro":
                report = self._agent_macro(reg, primary, question, analysis)
            elif engine == "risk":
                report = self._agent_risk(reg, primary, question, analysis)
            elif engine == "equity":
                report = self._agent_equity(reg, primary, question, analysis)
            else:
                report = self._agent_quant(reg, symbols, question, skill["id"], analysis)
            report["agent"] = agent_id
            report["label"] = agent["label"]
            if agent.get("source") == "custom":
                report["custom"] = True
                report["sections"].append({
                    "heading": "Custom brief",
                    "body": (agent.get("instructions") or "")[:800] +
                            (f" [{agent['id']}]" if self._source_for_agent(reg, agent) else ""),
                })
            reports.append(report)

        gate = self._gate(reg, primary)
        final = self._compose_final(reg, skill, symbols, question, analysis, reports, gate, memory)
        data_gaps = list(dict.fromkeys(
            [gap for report in reports for gap in report.get("data_gaps", [])] + [
                "Research runs on stored closed candles, the stored news list and the economic calendar cache.",
                "No external AI model is called. No statements, filings, analyst estimates, ownership data, "
                "option positioning or yield-curve series are connected.",
            ]
        ))
        report = {
            "title": f"{skill['label']}: {', '.join(symbols)}",
            "symbol": primary, "symbols": symbols, "market": spec.market,
            "skill": skill["id"], "skill_label": skill["label"], "group": skill.get("group", "Custom"),
            "question": question or self._default_question(skill, symbols),
            "created_at": now_utc().isoformat(),
            "engine": "local research engine (no model key)",
            "mode": "auto",
            "plan": plan,
            "gate": gate,
            "view": final["view"],
            "answer": {"sections": final["sections"], "tables": final.get("tables", [])},
            "agents": reports,
            "sources": reg.items,
            "memory_recalled": memory,
            "data_gaps": data_gaps,
            "next_checks": final["next_checks"],
            "follow_up_of": parent["id"] if parent else None,
            "parent_summary": (
                {"id": parent["id"], "title": parent["title"], "question": parent["question"],
                 "view": parent.get("view", {}).get("label")} if parent else None
            ),
            "disclaimer": self._disclaimer(),
            "attribution": {"name": "TradingAgents", "url": TRADINGAGENTS_URL, "license": "Apache-2.0"},
        }
        return report

    def _source_for_agent(self, reg: SourceRegistry, agent: dict[str, Any]) -> int:
        return reg.add("agent_brief", f"{agent['label']} custom instructions",
                       agent.get("path") or "research/agents", now_utc(), kind="instruction")

    # ------------------------------------------------------------- data helpers
    def _quote(self, reg: SourceRegistry, symbol: str, analysis: dict[str, Any]) -> tuple[int, float | None]:
        quote = analysis.get("quote") or {}
        last = _num(analysis.get("last"))
        source = quote.get("source") or "closed H1 candle"
        as_of = quote.get("time") or ((analysis.get("quality") or {}).get("last"))
        source_id = reg.add("quote", f"{symbol} latest price", f"PropDesk market data ({source})",
                            as_of, kind="market_data")
        return source_id, last

    def _daily_metrics(self, reg: SourceRegistry, symbol: str) -> dict[str, Any]:
        store = self.services.market.registry.store
        d1 = self.services.market.enriched(symbol, "D1")
        origin = "PropDesk D1 store"
        if d1 is None or d1.empty or d1["close"].dropna().shape[0] < 30:
            h1 = self.services.market.enriched(symbol, "H1")
            if h1 is None or h1.empty:
                d1 = pd.DataFrame()
            else:
                d1 = store.resample(h1, "D1")
            origin = "resampled from PropDesk H1 store"
        if d1 is None or d1.empty:
            return {"available": False, "note": "No daily candles stored."}
        d1 = d1.dropna(subset=["close"]).sort_values("time")
        closes = d1.set_index("time")["close"].astype(float)
        if len(closes) < 2:
            return {"available": False, "note": "Not enough daily candles."}
        start, end = closes.index[0], closes.index[-1]
        meta = store.meta_for(symbol, "D1") if origin.startswith("PropDesk D1") else {}
        sources = ", ".join(meta.get("sources", [])) if meta else "resampled H1"
        if sources:
            origin = f"{origin} ({sources})"
        source_id = reg.add(
            "price_history", f"{symbol} daily bars, {len(closes)} sessions to {_date(end)}",
            origin, end, kind="market_data",
        )
        last = float(closes.iloc[-1])
        returns: dict[str, float | None] = {}
        for label, n in (("1_session", 1), ("5_sessions", 5), ("20_sessions", 20), ("60_sessions", 60)):
            returns[label] = round((last / float(closes.iloc[-1 - n]) - 1) * 100, 2) if len(closes) > n else None
        rets = closes.pct_change().dropna().tail(252)
        curve = closes.tail(min(len(closes), 253))
        peak = curve.cummax()
        drawdown = curve / peak - 1.0
        trough = drawdown.idxmin()
        max_dd_pct = float(drawdown.min() * 100) if len(drawdown) else None
        peak_before = curve.loc[:trough].idxmax() if trough is not None else None
        ann_vol = float(rets.std(ddof=1) * math.sqrt(252) * 100) if len(rets) >= 10 else None
        period_years = max((curve.index[-1] - curve.index[0]).days / 365.25, 1e-9) if len(curve) > 1 else 0.0
        ann_return = None
        if len(curve) > 1 and float(curve.iloc[0]) > 0 and period_years > 0:
            ann_return = ((float(curve.iloc[-1]) / float(curve.iloc[0])) ** (1 / period_years) - 1) * 100
        var_95 = es_95 = worst_day = None
        sortino = calmar = None
        if len(rets) >= 10:
            p5 = float(np.percentile(rets.to_numpy(), 5))
            var_95 = max(0.0, -p5 * 100)
            tail = rets[rets <= p5]
            es_95 = max(0.0, -float(tail.mean()) * 100) if len(tail) else var_95
            worst_day = float(rets.min() * 100)
            downside = rets[rets < 0]
            down_ann = float(downside.std(ddof=1) * math.sqrt(252) * 100) if len(downside) >= 5 else None
            if down_ann and down_ann > 0:
                sortino = float(rets.mean() * 252 * 100) / down_ann
            if ann_return is not None and max_dd_pct and max_dd_pct < 0:
                calmar = ann_return / abs(max_dd_pct)
        return {
            "available": True, "source_id": source_id, "start": _iso(start), "end": _iso(end),
            "sessions": int(len(closes)), "last": last, "returns": returns,
            "ann_vol_pct": ann_vol, "ann_return_pct": ann_return,
            "max_drawdown_pct": max_dd_pct,
            "drawdown_peak": _date(peak_before) if peak_before is not None else None,
            "drawdown_trough": _date(trough) if trough is not None else None,
            "var_95_loss_pct": var_95, "expected_shortfall_pct": es_95,
            "worst_day_pct": worst_day, "sortino": sortino, "calmar": calmar,
            "closes": closes,
        }

    def _technical(self, reg: SourceRegistry, symbol: str, analysis: dict[str, Any]) -> dict[str, Any]:
        h1, h4, d1 = self.services.market.analysis_frames(symbol)
        as_of = h1["time"].iloc[-1] if h1 is not None and not h1.empty else now_utc()
        source_id = reg.add(
            "technicals", f"{symbol} EMA, RSI, ADX, ATR and MACD on H1/H4/D1",
            "computed from PropDesk closed candles", as_of, kind="computed",
        )
        state_src = reg.add("market_state", f"{symbol} market state",
                            "computed from PropDesk H4 and H1 candles",
                            h4["time"].iloc[-1] if h4 is not None and not h4.empty else as_of,
                            kind="computed")
        last1 = h1.iloc[-1] if h1 is not None and not h1.empty else {}
        last4 = h4.iloc[-1] if h4 is not None and not h4.empty else {}
        lastd = d1.iloc[-1] if d1 is not None and not d1.empty else {}
        return {
            "source_id": source_id, "state_source_id": state_src,
            "close": _num(last1.get("close") if hasattr(last1, "get") else None),
            "ema20": _num(last1.get("ema20") if hasattr(last1, "get") else None),
            "ema50": _num(last1.get("ema50") if hasattr(last1, "get") else None),
            "ema200": _num(last1.get("ema200") if hasattr(last1, "get") else None),
            "rsi": _num(last1.get("rsi") if hasattr(last1, "get") else None),
            "adx_h1": _num(last1.get("adx") if hasattr(last1, "get") else None),
            "atr_h1": _num(last1.get("atr") if hasattr(last1, "get") else None),
            "macd_hist": _num(last1.get("macd_hist") if hasattr(last1, "get") else None),
            "adx_h4": _num(last4.get("adx") if hasattr(last4, "get") else None),
            "ema50_h4": _num(last4.get("ema50") if hasattr(last4, "get") else None),
            "ema200_h4": _num(last4.get("ema200") if hasattr(last4, "get") else None),
            "adx_d1": _num(lastd.get("adx") if hasattr(lastd, "get") else None),
            "rsi_d1": _num(lastd.get("rsi") if hasattr(lastd, "get") else None),
            "state": analysis.get("state") or {},
            "biases": analysis.get("biases") or {},
            "levels": analysis.get("levels") or [],
            "zones": analysis.get("zones") or [],
            "invalidation": analysis.get("invalidation") or "",
        }

    def _news(self, reg: SourceRegistry, symbol: str, market: str) -> dict[str, Any]:
        rows = self.services.news.recent(200)
        terms = [t.lower() for t in SYMBOL_KEYWORDS.get(symbol, [symbol.lower()])]
        if market == "stocks":
            spec = self.services.cfg.symbol(symbol)
            terms += [w.lower() for w in re.findall(r"[A-Za-z]{4,}", spec.description)
                      if w.lower() not in {"corp", "inc", "company"}]
        terms += MARKET_NEWS_TERMS.get(market, [])
        matched: list[dict[str, Any]] = []
        for row in rows:
            title = html.unescape(str(row.get("title") or ""))
            low = title.lower()
            if any(term and term in low for term in terms):
                matched.append({
                    "title": title, "source": row.get("source") or "news",
                    "published_at": row.get("published_at") or row.get("created_at"),
                    "sentiment": _num(row.get("sentiment")) or 0.0,
                })
            if len(matched) >= 8:
                break
        as_of = matched[0]["published_at"] if matched else now_utc()
        source_id = reg.add(
            "news", f"stored headlines matching {symbol} / {market}",
            "PropDesk news store (GDELT, central-bank RSS, Finnhub when configured)",
            as_of, kind="news",
        )
        count = len(matched)
        avg = round(sum(m["sentiment"] for m in matched) / count, 3) if count else None
        positive = sum(1 for m in matched if m["sentiment"] > 0.05)
        negative = sum(1 for m in matched if m["sentiment"] < -0.05)
        neutral = count - positive - negative
        tone = "neutral / mixed"
        if avg is not None:
            tone = "positive" if avg > 0.1 else "negative" if avg < -0.1 else "neutral / mixed"
        return {
            "source_id": source_id, "count": count, "items": matched[:5],
            "average_sentiment": avg, "positive": positive, "negative": negative,
            "neutral": neutral, "tone": tone,
        }

    def _calendar(self, reg: SourceRegistry, symbol: str) -> dict[str, Any]:
        events = self.services.calendar.events_for(symbol, 72)
        source_id = reg.add(
            "calendar", f"{symbol} economic events, next 72 hours",
            "ForexFactory weekly feed stored in PropDesk",
            getattr(self.services.calendar, "fetched_at", None) or now_utc(), kind="calendar",
        )
        clean = [{
            "title": e.get("title"), "time": e.get("time"), "time_dubai": e.get("time_dubai"),
            "impact": e.get("impact"), "country": e.get("country"),
            "forecast": e.get("forecast"), "previous": e.get("previous"),
        } for e in events[:8]]
        return {"source_id": source_id, "events": clean, "count": len(clean)}

    def _cross_assets(self, reg: SourceRegistry, symbol: str, market: str) -> dict[str, Any]:
        peers = [p for p in BENCHMARKS.get(market, []) if p != symbol and p in self.services.cfg.symbols]
        if not peers:
            peers = [p for p in self.services.cfg.symbols if p != symbol][:5]
        rows: list[dict[str, Any]] = []
        used: list[str] = []
        for peer in peers[:5]:
            d1 = self.services.market.enriched(peer, "D1")
            if d1 is None or d1.empty or len(d1.dropna(subset=["close"])) < 22:
                h1 = self.services.market.enriched(peer, "H1")
                if h1 is not None and not h1.empty:
                    d1 = self.services.market.registry.store.resample(h1, "D1")
            if d1 is None or d1.empty:
                continue
            closes = d1.dropna(subset=["close"]).sort_values("time")["close"].astype(float)
            if len(closes) < 22:
                continue
            last = float(closes.iloc[-1])
            rows.append({
                "symbol": peer,
                "return_5d": round((last / float(closes.iloc[-6]) - 1) * 100, 2),
                "return_20d": round((last / float(closes.iloc[-21]) - 1) * 100, 2),
            })
            used.append(peer)
        source_id = reg.add(
            "markets", f"cross-asset 5 and 20 session returns: {', '.join(used) or 'none available'}",
            "computed from PropDesk daily candles", now_utc(), kind="computed",
        )
        return {"source_id": source_id, "rows": rows}

    def _gate(self, reg: SourceRegistry, symbol: str) -> dict[str, Any]:
        try:
            view = self.services.validation_view(symbol)
        except Exception as exc:  # noqa: BLE001
            return {"status": "UNKNOWN", "note": f"Validation view unavailable: {exc}",
                    "source_id": reg.add("backtest_gate", f"{symbol} validation gate",
                                         "PropDesk validation gate", now_utc(), kind="risk")}
        gate = view.get("gate") or {}
        model = view.get("model") or {}
        source_id = reg.add(
            "backtest_gate", f"{symbol} validation gate and model edge",
            "PropDesk validation gate", gate.get("last_run") or now_utc(), kind="risk",
        )
        failing = [c for c in gate.get("checks", []) if not c.get("passes")]
        return {
            "source_id": source_id, "status": gate.get("status") or "NO GATE RUN",
            "tested": gate.get("tested"), "last_run": gate.get("last_run"),
            "failing": [{"name": c.get("name"), "display": c.get("display"), "target": c.get("target")}
                        for c in failing],
            "model_edge": bool(model.get("edge")), "model_status": model.get("status"),
            "model_note": model.get("note"), "can_be_actionable": bool(view.get("can_be_actionable")),
            "traffic_light": view.get("traffic_light"),
        }

    def _account_risk(self, reg: SourceRegistry) -> dict[str, Any]:
        risk = self.services.risk_snapshot()
        account = risk.get("account") or {}
        limits = risk.get("limits") or {}
        source_id = reg.add(
            "account_risk", "paper account headroom, floors and daily limits",
            "PropDesk risk engine", now_utc(), kind="risk",
        )
        return {
            "source_id": source_id, "profile": risk.get("profile"),
            "equity": account.get("equity"), "initial": account.get("initial"),
            "headroom": risk.get("headroom"), "lockout": risk.get("lockout"),
            "open_risk": account.get("open_risk"), "trades_today": account.get("trades_today"),
            "loss_streak": account.get("loss_streak"),
            "risk_pct_per_trade": limits.get("risk_pct_per_trade"),
            "max_trades_per_day": limits.get("trades_per_day"),
            "max_loss_streak": limits.get("loss_streak"),
            "max_total_open_risk_pct": limits.get("max_total_open_risk_pct"),
            "open_trades": risk.get("open_trades") or [],
        }

    def _memory_recall(self, reg: SourceRegistry, symbols: list[str]) -> list[dict[str, Any]]:
        placeholders = ",".join("?" for _ in symbols)
        rows = self.db.query(
            f"SELECT * FROM research_memory WHERE symbol IN ({placeholders}) "
            "ORDER BY id DESC LIMIT 5", tuple(symbols),
        )
        if not rows:
            return []
        source_id = reg.add(
            "memory", f"prior research notes for {', '.join(symbols)}",
            "PropDesk research memory (context only)", now_utc(), kind="memory",
        )
        out = []
        for row in rows:
            price_now = None
            quote = self.services.market.quote(row["symbol"]) or {}
            if _num(quote.get("last")) is not None:
                price_now = float(quote["last"])
            else:
                h1 = self.services.market.enriched(row["symbol"], "H1")
                if h1 is not None and not h1.empty:
                    price_now = float(h1["close"].iloc[-1])
            saved_price = _num(row.get("price_at_save"))
            change = ((price_now / saved_price - 1) * 100
                      if price_now is not None and saved_price else None)
            try:
                age = (now_utc() - datetime.fromisoformat(row["created_at"])).days
            except Exception:  # noqa: BLE001
                age = None
            out.append({
                "id": row["id"], "symbol": row["symbol"], "view": row.get("view"),
                "note": row.get("note"), "created_at": row["created_at"],
                "age_days": age, "price_at_save": saved_price, "price_now": price_now,
                "change_pct": round(change, 2) if change is not None else None,
                "source_id": source_id,
            })
        return out

    # ------------------------------------------------------------------- agents
    def _agent_quant(self, reg: SourceRegistry, symbols: list[str], question: str,
                     skill_id: str, analysis: dict[str, Any]) -> dict[str, Any]:
        primary = symbols[0]
        quote_src, last = self._quote(reg, primary, analysis)
        metrics = self._daily_metrics(reg, primary)
        tech = self._technical(reg, primary, analysis)
        src = metrics.get("source_id") if metrics.get("available") else quote_src
        ts = tech["source_id"]
        ms = tech["state_source_id"]
        rets = metrics.get("returns", {}) if metrics.get("available") else {}
        state = tech["state"]
        biases = tech["biases"]
        d1_bias = (biases.get("D1") or {}).get("bias", "Unknown")
        h4_bias = (biases.get("H4") or {}).get("bias", "Unknown")
        h1_bias = (biases.get("H1") or {}).get("bias", "Unknown")

        sections = [{
            "heading": "Trend and momentum",
            "body": _cited(
                f"Market state is {state.get('state', 'UNKNOWN')}. {state.get('reason', '')} "
                f"Bias is {d1_bias} on D1, {h4_bias} on H4 and {h1_bias} on H1. "
                f"H1 RSI is {_p(tech.get('rsi'), 4)} and H1 ADX is {_p(tech.get('adx_h1'), 4)}. "
                f"H1 ATR is {_p(tech.get('atr_h1'), 5)}.",
                ms, ts,
            ),
            "bullets": [
                _cited(f"Last closed H1 price: {_p(last)}.", quote_src),
                _cited(
                    f"EMA20 {_p(tech.get('ema20'))}, EMA50 {_p(tech.get('ema50'))}, "
                    f"EMA200 {_p(tech.get('ema200'))} on H1.", ts,
                ),
                _cited(
                    f"H4 ADX {_p(tech.get('adx_h4'), 4)}; D1 RSI {_p(tech.get('rsi_d1'), 4)} "
                    f"and D1 ADX {_p(tech.get('adx_d1'), 4)}.", ts,
                ),
            ],
        }]
        if metrics.get("available"):
            sections.append({
                "heading": "Returns and risk history",
                "body": _cited(
                    f"Over {metrics['sessions']} daily sessions from {_date(metrics['start'])} to "
                    f"{_date(metrics['end'])}: 1-session return {_pct(rets.get('1_session'))}, "
                    f"5-session {_pct(rets.get('5_sessions'))}, 20-session {_pct(rets.get('20_sessions'))}, "
                    f"60-session {_pct(rets.get('60_sessions'))}. Annualised volatility is "
                    f"{_pct_plain(metrics.get('ann_vol_pct'))}; deepest drawdown is "
                    f"{_pct_plain(metrics.get('max_drawdown_pct'))} "
                    f"(peak {metrics.get('drawdown_peak') or 'n/a'}, trough "
                    f"{metrics.get('drawdown_trough') or 'n/a'}).",
                    src,
                ),
                "bullets": [
                    _cited(
                        f"One-day 95% VaR is a loss of {_pct_plain(metrics.get('var_95_loss_pct'))}; "
                        f"expected shortfall is {_pct_plain(metrics.get('expected_shortfall_pct'))}; "
                        f"worst day in the window is {_pct(metrics.get('worst_day_pct'))}.", src,
                    ),
                    _cited(
                        f"Annualised return {_pct(metrics.get('ann_return_pct'))}, Sortino "
                        f"{_p(metrics.get('sortino'), 3)}, Calmar {_p(metrics.get('calmar'), 3)}. "
                        "Risk-free rate is assumed 0% because no T-bill series is connected.", src,
                    ),
                ],
            })
        correlations = analysis.get("correlations") or []
        corr_src = reg.add(
            "correlations", f"{primary} 30-day correlations with related symbols",
            "computed from PropDesk H1 candles", now_utc(), kind="computed",
        )
        if correlations:
            corr_text = "; ".join(f"{c['with']} {c['correlation_30d']:+.2f}" for c in correlations)
            sections.append({
                "heading": "Correlation",
                "body": _cited(f"30-day daily-return correlations: {corr_text}.", corr_src),
            })

        table = None
        if skill_id == "performance-comparison" and len(symbols) > 1:
            rows = []
            for sym in symbols:
                q_src, q_last = self._quote(reg, sym, analysis if sym == primary
                                            else symbol_analysis(self.services, sym))
                m = metrics if sym == primary else self._daily_metrics(reg, sym)
                t = tech if sym == primary else self._technical(
                    reg, sym, analysis if sym == primary else symbol_analysis(self.services, sym))
                r = m.get("returns", {}) if m.get("available") else {}
                rows.append([
                    sym, _p(q_last), _pct(r.get("5_sessions")), _pct(r.get("20_sessions")),
                    _pct(r.get("60_sessions")), _pct_plain(m.get("ann_vol_pct")),
                    _pct_plain(m.get("max_drawdown_pct")), _p(m.get("sortino"), 3),
                    _p(m.get("calmar"), 3), _p(t.get("rsi"), 4),
                ])
            table = {
                "title": "Same-window comparison",
                "columns": ["Symbol", "Last", "5 sessions", "20 sessions", "60 sessions",
                            "Ann. vol", "Max drawdown", "Sortino", "Calmar", "RSI H1"],
                "rows": rows,
            }
            sections.append({
                "heading": "Comparison",
                "body": _cited(
                    "The table uses the same daily window for each instrument where data exists. "
                    "A missing figure is shown as n/a, not filled.", src,
                ),
                "tables": [table],
            })
            sections[-1].pop("tables", None)
        summary = _cited(
            f"Market state is {state.get('state', 'UNKNOWN')}; bias is {d1_bias} on D1, "
            f"{h4_bias} on H4 and {h1_bias} on H1. 20-session return is "
            f"{_pct(rets.get('20_sessions'))} and annualised volatility is "
            f"{_pct_plain(metrics.get('ann_vol_pct'))}.", ms, ts, src,
        )
        if skill_id == "performance-comparison":
            summary = _cited(
                f"Compared {len(symbols)} instruments on the same daily windows. "
                "The table shows returns, volatility, drawdown and risk-adjusted measures.", src,
            )
        return {
            "status": "done", "summary": summary, "sections": sections,
            "tables": [table] if table else [],
            "data_gaps": [
                "No order-flow, positioning or sector fundamentals data. Returns use stored closed daily bars."
            ],
            "source_ids": [quote_src, src, ts, ms, corr_src],
        }

    def _agent_macro(self, reg: SourceRegistry, symbol: str, question: str,
                     analysis: dict[str, Any]) -> dict[str, Any]:
        spec = self.services.cfg.symbol(symbol)
        quote_src, last = self._quote(reg, symbol, analysis)
        cross = self._cross_assets(reg, symbol, spec.market)
        calendar = self._calendar(reg, symbol)
        news = self._news(reg, symbol, spec.market)
        movers = "; ".join(
            f"{r['symbol']} {r['return_20d']:+.1f}% (20 sessions)" for r in cross["rows"][:4]
        ) or "no peer data available"
        sections = [{
            "heading": "Cross-asset backdrop",
            "body": _cited(
                f"Related markets over 20 sessions: {movers}. These are price moves, not a "
                "growth or inflation forecast.", cross["source_id"],
            ),
        }]
        table = None
        if cross["rows"]:
            table = {
                "title": "Cross-asset moves",
                "columns": ["Symbol", "5 sessions", "20 sessions"],
                "rows": [[r["symbol"], _pct(r["return_5d"]), _pct(r["return_20d"])]
                         for r in cross["rows"]],
            }
        events = calendar["events"]
        if events:
            event_lines = [
                f"{e['time_dubai'] or _dubai(e['time'])} — {e['title']} ({e['impact']}, "
                f"forecast {e['forecast'] or 'n/a'}, previous {e['previous'] or 'n/a'})"
                for e in events[:5]
            ]
            event_body = "Upcoming events: " + "; ".join(event_lines) + "."
        else:
            event_body = "No stored economic events for this symbol in the next 72 hours."
        sections.append({"heading": "Event calendar", "body": _cited(event_body, calendar["source_id"])})
        if news["count"]:
            headlines = " | ".join(f"{m['title']} ({m['source']})" for m in news["items"][:3])
            news_body = (
                f"{news['count']} matching stored headlines: {news['positive']} positive, "
                f"{news['negative']} negative, {news['neutral']} neutral; average sentiment "
                f"{news['average_sentiment']:+.2f} ({news['tone']}). Latest: {headlines}."
            )
        else:
            news_body = "No matching headlines in the stored news list. News tone is unknown."
        sections.append({"heading": "News tone", "body": _cited(news_body, news["source_id"])})
        summary = _cited(
            f"Cross-asset 20-session moves: {movers}. "
            + (f"Next event: {events[0]['title']} ({events[0]['impact']}). " if events else
               "No stored event in the next 72 hours. ")
            + f"News tone is {news['tone']} from {news['count']} matching headlines.",
            cross["source_id"], calendar["source_id"], news["source_id"],
        )
        return {
            "status": "done", "summary": summary, "sections": sections,
            "tables": [table] if table else [],
            "data_gaps": [
                "No policy rates, yield curve, inflation, growth or prediction-market series are connected. "
                "Macro context uses cross-asset prices, the calendar and stored headlines only."
            ],
            "source_ids": [quote_src, cross["source_id"], calendar["source_id"], news["source_id"]],
        }

    def _agent_risk(self, reg: SourceRegistry, symbol: str, question: str,
                    analysis: dict[str, Any]) -> dict[str, Any]:
        quote_src, last = self._quote(reg, symbol, analysis)
        metrics = self._daily_metrics(reg, symbol)
        tech = self._technical(reg, symbol, analysis)
        gate = self._gate(reg, symbol)
        account = self._account_risk(reg)
        calendar = self._calendar(reg, symbol)
        flags = list((tech["state"] or {}).get("flags") or [])
        health = (analysis.get("health") or {})
        risks: list[str] = []
        if gate["status"] != "VALIDATED":
            risks.append(f"Validation gate is {gate['status']}, so no paper trade can qualify from this symbol yet.")
        if not gate.get("model_edge"):
            risks.append("Signal model shows no walk-forward edge.")
        if flags:
            risks.append("Volatility flags: " + "; ".join(flags) + ".")
        high_events = [e for e in calendar["events"] if e.get("impact") == "High"]
        if high_events:
            risks.append(f"High-impact event risk: {high_events[0]['title']} at "
                         f"{high_events[0]['time_dubai'] or _dubai(high_events[0]['time'])}.")
        if health.get("status") and health.get("status") != "LIVE":
            risks.append(f"Data feed status is {health.get('status')}: {health.get('note', '')}")
        if account.get("lockout"):
            risks.append("Risk lockout is active: equity is at or below the binding floor.")
        if _num(account.get("headroom")) is not None and float(account["headroom"]) <= 0:
            risks.append("Account headroom is zero or negative.")
        if not risks:
            risks.append("No extra risk flag fired, but historical measures do not predict future losses.")
        sections = [{
            "heading": "What could make a position lose",
            "body": _cited(
                f"One-day 95% VaR is a loss of {_pct_plain(metrics.get('var_95_loss_pct'))} and "
                f"expected shortfall is {_pct_plain(metrics.get('expected_shortfall_pct'))}. "
                f"Deepest drawdown is {_pct_plain(metrics.get('max_drawdown_pct'))} "
                f"({metrics.get('drawdown_peak') or 'n/a'} to {metrics.get('drawdown_trough') or 'n/a'}). "
                f"Worst day is {_pct(metrics.get('worst_day_pct'))}.",
                metrics.get("source_id") or quote_src,
            ),
            "bullets": [r for r in risks],
        }, {
            "heading": "Account and rule risk",
            "body": _cited(
                f"Profile {account.get('profile')}: equity ${_p(account.get('equity'), 8)}, "
                f"headroom ${_p(account.get('headroom'), 6)}, open risk ${_p(account.get('open_risk'), 6)}, "
                f"trades today {account.get('trades_today')}/{account.get('max_trades_per_day')}, "
                f"loss streak {account.get('loss_streak')}/{account.get('max_loss_streak')}. "
                f"Per-trade risk limit is {account.get('risk_pct_per_trade')}% of initial balance.",
                account["source_id"],
            ),
        }, {
            "heading": "Validation and early warning",
            "body": _cited(
                f"Gate status {gate['status']}; model edge: {'yes' if gate.get('model_edge') else 'no'}. "
                + (f"Failing checks: " + "; ".join(
                    f"{c['name']} {c['display']} (need {c['target']})" for c in gate.get("failing", [])
                ) + "." if gate.get("failing") else "No failing gate checks saved.")
                + f" Invalidation: {tech.get('invalidation') or 'not available'}",
                gate["source_id"], tech["source_id"], quote_src,
            ),
        }]
        return {
            "status": "done",
            "summary": _cited(
                f"Gate is {gate['status']} and model edge is "
                f"{'present' if gate.get('model_edge') else 'absent'}. Annualised volatility "
                f"{_pct_plain(metrics.get('ann_vol_pct'))}, max drawdown "
                f"{_pct_plain(metrics.get('max_drawdown_pct'))}, 1-day 95% VaR "
                f"{_pct_plain(metrics.get('var_95_loss_pct'))}. Account headroom "
                f"${_p(account.get('headroom'), 6)}. {len(risks)} risk flag(s).",
                gate["source_id"], metrics.get("source_id"), account["source_id"],
            ),
            "sections": sections, "tables": [],
            "data_gaps": [
                "For stocks, balance-sheet strength, debt, cash burn and filing risk factors are not connected.",
                "Event risk uses the weekly economic calendar only; company earnings dates are not in the calendar.",
            ],
            "source_ids": [quote_src, metrics.get("source_id"), tech["source_id"],
                           gate["source_id"], account["source_id"], calendar["source_id"]],
        }

    def _agent_equity(self, reg: SourceRegistry, symbol: str, question: str,
                      analysis: dict[str, Any]) -> dict[str, Any]:
        spec = self.services.cfg.symbol(symbol)
        quote_src, last = self._quote(reg, symbol, analysis)
        metrics = self._daily_metrics(reg, symbol)
        news = self._news(reg, symbol, "stocks")
        cross = self._cross_assets(reg, symbol, "stocks")
        rets = metrics.get("returns", {}) if metrics.get("available") else {}
        sections = [{
            "heading": "Company context from available data",
            "body": _cited(
                f"{spec.description} ({symbol}) last traded at {_p(last)}. 20-session return "
                f"{_pct(rets.get('20_sessions'))}, 60-session {_pct(rets.get('60_sessions'))}, "
                f"annualised volatility {_pct_plain(metrics.get('ann_vol_pct'))}. "
                f"Stored news tone is {news['tone']} from {news['count']} matching headlines.",
                quote_src, metrics.get("source_id"), news["source_id"],
            ),
        }, {
            "heading": "Peer and market context",
            "body": _cited(
                "Related market moves: " + ("; ".join(
                    f"{r['symbol']} {r['return_20d']:+.1f}% (20 sessions)" for r in cross["rows"][:4]
                ) or "no peer data available") + ".",
                cross["source_id"],
            ),
        }]
        if news["items"]:
            sections.append({
                "heading": "Recent headlines",
                "body": " | ".join(f"{m['title']} ({m['source']})" for m in news["items"][:3]) + ".",
            })
            sections[-1]["body"] = _cited(sections[-1]["body"], news["source_id"])
        return {
            "status": "done",
            "summary": _cited(
                f"{spec.description}: 20-session return {_pct(rets.get('20_sessions'))}, "
                f"news tone {news['tone']}. Statements, filings, estimates and ownership are not connected.",
                quote_src, metrics.get("source_id"), news["source_id"],
            ),
            "sections": sections, "tables": [],
            "data_gaps": [
                "Financial statements, filings, analyst estimates, valuation multiples, ownership and "
                "corporate actions are not connected. No DCF or relative valuation is possible from stored data."
            ],
            "source_ids": [quote_src, metrics.get("source_id"), news["source_id"], cross["source_id"]],
        }

    # ------------------------------------------------------------- final answer
    def _tilt(self, analysis: dict[str, Any], tech: dict[str, Any]) -> tuple[str, int]:
        score = 0
        for tf in ("D1", "H4", "H1"):
            label = ((analysis.get("biases") or {}).get(tf) or {}).get("bias", "Neutral")
            score += 1 if label == "Bullish" else -1 if label == "Bearish" else 0
        state = (tech.get("state") or {}).get("state")
        score += 1 if state == "TREND UP" else -1 if state == "TREND DOWN" else 0
        if score >= 2:
            return "Bullish", score
        if score <= -2:
            return "Bearish", score
        return "Mixed", score

    def _compose_final(self, reg: SourceRegistry, skill: dict[str, Any], symbols: list[str],
                       question: str, analysis: dict[str, Any],
                       reports: list[dict[str, Any]], gate: dict[str, Any],
                       memory: list[dict[str, Any]]) -> dict[str, Any]:
        primary = symbols[0]
        tech = self._technical(reg, primary, analysis)
        metrics = self._daily_metrics(reg, primary)
        news = self._news(reg, primary, self.services.cfg.symbol(primary).market)
        tilt, score = self._tilt(analysis, tech)
        skill_id = skill["id"]
        by_agent = {r["agent"]: r for r in reports}
        quant = by_agent.get("quant") or {}
        macro = by_agent.get("macro") or {}
        risk = by_agent.get("risk") or {}
        equity = by_agent.get("equity") or {}
        sections: list[dict[str, Any]] = []
        next_checks: list[str] = []
        label = f"{tilt} research view"
        tone = "ok" if tilt == "Bullish" else "bad" if tilt == "Bearish" else "warn"
        if skill_id in {"risk-assessment", "thesis-review", "performance-comparison", "portfolio-review"}:
            label = {
                "risk-assessment": "Risk review",
                "thesis-review": "Thesis challenge",
                "performance-comparison": "Comparison",
                "portfolio-review": "Portfolio review",
            }[skill_id]
            tone = "warn"

        if skill_id == "portfolio-review":
            portfolio = self._portfolio_review(reg, symbols)
            sections.append({
                "heading": "Portfolio view",
                "body": portfolio["summary"],
            })
            sections.append({
                "heading": "How the risk is shared",
                "body": portfolio["risk_text"],
                "bullets": portfolio["bullets"],
            })
            if portfolio["table"]:
                sections.append({
                    "heading": "Holdings table", "body": _cited(
                        "Weights, standalone risk and each holding's share of portfolio variance.",
                        portfolio["source_id"],
                    ),
                    "table": portfolio["table"],
                })
            tables = [portfolio["table"]] if portfolio["table"] else []
            next_checks = portfolio["next_checks"]
            view = {"label": label, "tone": tone, "tilt": tilt,
                    "summary": portfolio["summary"]}
        else:
            tables: list[dict[str, Any]] = []
            # Main view summary.
            gate_text = f"Validation gate: {gate['status']}."
            if skill_id == "scenario-analysis":
                scenarios = self._scenarios(reg, primary, analysis, tech, metrics, macro)
                sections.append({
                    "heading": "Scenarios", "body": scenarios["summary"], "bullets": scenarios["bullets"],
                })
                tables.append(scenarios["table"])
                sections.append({
                    "heading": "What would show each case",
                    "body": "Watch the trigger levels on closed candles and the event calendar. "
                            "These are technical triggers, not forecasts or probabilities.",
                    "bullets": scenarios["watching"],
                })
                summary = _cited(
                    f"Three paths around {_p((analysis.get('last')))}: bull trigger, base range and bear "
                    f"trigger come from stored key levels and ATR. Current tilt is {tilt}. {gate_text}",
                    tech["source_id"], tech["state_source_id"],
                )
                next_checks = scenarios["watching"]
            elif skill_id == "thesis-review":
                challenge = self._thesis_challenge(reg, primary, analysis, tech, macro, risk, tilt)
                sections.append({"heading": "The case against the current tilt",
                                 "body": challenge["body"], "bullets": challenge["bullets"]})
                sections.append({"heading": "Pre-mortem",
                                 "body": challenge["premortem"]})
                sections.append({"heading": "Thesis-breaking risks",
                                 "body": challenge["breaks"]})
                summary = _cited(
                    f"The current evidence tilts {tilt} (score {score:+d} from MAs and trend). "
                    "The counter-case below argues the other side from the same record. "
                    + gate_text, tech["source_id"], tech["state_source_id"],
                )
                next_checks = challenge["watching"]
            elif skill_id == "risk-assessment":
                sections.append({"heading": "Risk summary",
                                 "body": risk.get("summary", "Risk data unavailable.")})
                for sec in (risk.get("sections") or [])[:3]:
                    sections.append(sec)
                summary = risk.get("summary", "Risk data unavailable.")
                next_checks = [
                    "Watch the nearest support and resistance for a closed break.",
                    "Check high-impact calendar events before any manual paper trade.",
                    "Re-run the validation gate when stored history changes.",
                ]
            elif skill_id == "performance-comparison":
                leader = self._leader(symbols)
                sections.append({
                    "heading": "Comparison",
                    "body": _cited(
                        f"{leader} had the highest 20-session return among the selected symbols. "
                        "The same window and measures are used for each row; a ranking can reverse "
                        "over another window.", quant.get("source_ids", [None])[0],
                    ),
                })
                if quant.get("tables"):
                    tables.extend(quant["tables"])
                summary = _cited(
                    f"Compared {len(symbols)} instruments over the same daily windows. "
                    f"{leader} leads on 20-session return in this sample. {gate_text}",
                    quant.get("source_ids", [None])[0],
                )
                next_checks = [
                    "Compare a second window before treating the ranking as stable.",
                    "Check each symbol's validation gate separately.",
                ]
            else:
                sections.append({
                    "heading": "What the evidence shows",
                    "body": (quant.get("summary") or "No quant report.") + " " +
                            (macro.get("summary") or ""),
                    "bullets": [
                        r.get("summary", "") for r in reports
                        if r.get("status") == "done" and r.get("agent") in {"quant", "macro", "risk", "equity"}
                    ][:4],
                })
                # Keep bullets short by using agent summaries directly as text.
                sections[-1]["bullets"] = []
                sections.append({
                    "heading": "Macro and event backdrop",
                    "body": macro.get("summary") or "No macro report.",
                })
                sections.append({
                    "heading": "Risk and what would change the view",
                    "body": risk.get("summary") or "No risk report.",
                    "bullets": [
                        f"Invalidation: {tech.get('invalidation') or 'not available'}",
                        f"Validation gate: {gate['status']}; model edge: "
                        f"{'yes' if gate.get('model_edge') else 'no'}.",
                    ],
                })
                if equity and equity.get("status") == "done":
                    sections.append({"heading": "Company context", "body": equity.get("summary", "")})
                summary = self._view_summary(primary, tilt, score, quant, macro, risk, tech, metrics, gate, news)
                next_checks = [
                    f"Watch the invalidation condition: {tech.get('invalidation') or 'not available'}",
                    "Check the next high-impact event in the Calendar page.",
                    "Treat any trade decision as manual paper trading only; signals stay under the gate.",
                ]
            view = {"label": label, "tone": tone, "tilt": tilt, "summary": summary}
            if quant.get("tables"):
                for table in quant["tables"]:
                    if table not in tables:
                        tables.append(table)

        # Prior memory and follow-up context.
        if memory:
            lines = []
            for m in memory:
                change = f", change since saved {_pct(m.get('change_pct'))}" if m.get("change_pct") is not None else ""
                lines.append(f"#{m['id']} {m['symbol']} ({m.get('age_days')} days old){change}: "
                             f"{m.get('note') or m.get('view') or 'no note'}")
            memo_src = memory[0]["source_id"]
            sections.append({
                "heading": "Prior research (context only)",
                "body": _cited("Earlier notes are context, not evidence about today. " + " | ".join(lines),
                               memo_src),
            })
        if gate["status"] != "VALIDATED":
            sections.append({
                "heading": "Signal and gate status",
                "body": _cited(
                    f"{gate_text} This report does not change it. Any ACTIONABLE signal still needs the "
                    "out-of-sample gate and model edge. PropDesk never places orders.",
                    gate["source_id"],
                ),
            })
        return {"view": view, "sections": sections, "tables": tables,
                "next_checks": list(dict.fromkeys(next_checks))}

    def _view_summary(self, symbol: str, tilt: str, score: int, quant: dict[str, Any],
                      macro: dict[str, Any], risk: dict[str, Any], tech: dict[str, Any],
                      metrics: dict[str, Any], gate: dict[str, Any], news: dict[str, Any]) -> str:
        rets = metrics.get("returns", {}) if metrics.get("available") else {}
        return _cited(
            f"{symbol} evidence tilts {tilt} (trend score {score:+d}). 20-session return "
            f"{_pct(rets.get('20_sessions'))}; annualised volatility "
            f"{_pct_plain(metrics.get('ann_vol_pct'))}; max drawdown "
            f"{_pct_plain(metrics.get('max_drawdown_pct'))}. News tone is {news.get('tone')} "
            f"from {news.get('count')} matching headlines. Validation gate is {gate['status']}; "
            "model edge is " + ("present." if gate.get("model_edge") else "absent."),
            metrics.get("source_id"), tech["source_id"], news["source_id"], gate["source_id"],
        )

    def _scenarios(self, reg: SourceRegistry, symbol: str, analysis: dict[str, Any],
                   tech: dict[str, Any], metrics: dict[str, Any],
                   macro: dict[str, Any]) -> dict[str, Any]:
        last = _num(analysis.get("last")) or 0.0
        atr = _num(tech.get("atr_h1")) or (last * 0.005 if last else 0.0)
        levels = sorted(analysis.get("levels") or [], key=lambda x: abs(float(x.get("price", last)) - last))
        above = [l for l in levels if _num(l.get("price")) and float(l["price"]) > last]
        below = [l for l in levels if _num(l.get("price")) and float(l["price"]) < last]
        resistance = min(above, key=lambda x: float(x["price"])) if above else None
        support = max(below, key=lambda x: float(x["price"])) if below else None
        bull_trigger = _num(resistance.get("price")) if resistance else last + 1.0 * atr
        bear_trigger = _num(support.get("price")) if support else last - 1.0 * atr
        bull_name = resistance.get("name") if resistance else "1 ATR above last"
        bear_name = support.get("name") if support else "1 ATR below last"
        bull_target = bull_trigger + 1.5 * atr if bull_trigger else None
        bear_target = bear_trigger - 1.5 * atr if bear_trigger else None
        src = tech["source_id"]
        table = {
            "title": "Scenario triggers (technical, no probabilities)",
            "columns": ["Scenario", "Trigger", "What it means", "First sign"],
            "rows": [
                ["Bull", f"Closed H1 above {_p(bull_trigger)} ({bull_name})",
                 f"Path opens toward {_p(bull_target)} (1.5 ATR beyond trigger)",
                 "Hold above the broken level; rising H1 ADX"],
                ["Base", f"Price stays between {_p(bear_trigger)} and {_p(bull_trigger)}",
                 f"Range around {_p(last)}; about {_p(atr)} ATR of noise",
                 "ADX stays low; no closed break"],
                ["Bear", f"Closed H1 below {_p(bear_trigger)} ({bear_name})",
                 f"Path opens toward {_p(bear_target)} (1.5 ATR beyond trigger)",
                 "Failed retest; falling H1 ADX turn up with bearish bias"],
            ],
        }
        bullets = [
            _cited(f"Bull case: a closed H1 candle above {_p(bull_trigger)} ({bull_name}) "
                   f"puts {_p(bull_target)} in view. Driver needed: cross-asset support or a "
                   "positive news tone; confirm with rising ADX.", src),
            _cited(f"Base case: price holds between {_p(bear_trigger)} and {_p(bull_trigger)}; "
                   f"H1 ATR is {_p(atr)} and market state is "
                   f"{(tech.get('state') or {}).get('state', 'UNKNOWN')}.", src),
            _cited(f"Bear case: a closed H1 candle below {_p(bear_trigger)} ({bear_name}) "
                   f"puts {_p(bear_target)} in view. Driver needed: risk-off cross-asset move or "
                   "negative news; confirm with a failed retest.", src),
        ]
        watching = [
            f"Bull: closed H1 above {_p(bull_trigger)} and hold above it.",
            f"Bear: closed H1 below {_p(bear_trigger)} and failed retest.",
            "Check the economic calendar for high-impact events before any manual action.",
        ]
        return {
            "summary": _cited(
                f"Scenario levels use the nearest stored key levels and H1 ATR {_p(atr)}. "
                "They are technical triggers, not forecasts, and carry no invented probabilities.",
                src,
            ),
            "bullets": bullets, "table": table, "watching": watching,
        }

    def _thesis_challenge(self, reg: SourceRegistry, symbol: str, analysis: dict[str, Any],
                          tech: dict[str, Any], macro: dict[str, Any], risk: dict[str, Any],
                          tilt: str) -> dict[str, Any]:
        biases = tech.get("biases") or {}
        news = self._news(reg, symbol, self.services.cfg.symbol(symbol).market)
        opposite = "Bearish" if tilt == "Bullish" else "Bullish" if tilt == "Bearish" else "a clear direction"
        src = tech["source_id"]
        counter: list[str] = []
        for tf in ("D1", "H4", "H1"):
            bias_label = (biases.get(tf) or {}).get("bias", "Unknown")
            if (tilt == "Bullish" and bias_label == "Bearish") or (tilt == "Bearish" and bias_label == "Bullish"):
                counter.append(_cited(f"{tf} bias is {bias_label}, against the {tilt.lower()} tilt.", src))
        if tilt == "Mixed":
            counter.append(_cited(
                f"The tilt is mixed, so the strongest challenge is simply that the evidence has no "
                f"direction: state is {(tech.get('state') or {}).get('state', 'UNKNOWN')}.", src,
            ))
        risk_src = (risk.get("source_ids") or [None])[0]
        counter.append(_cited(
            f"Validation gate is not a proven edge source: {risk.get('summary', 'see risk report')}",
            risk_src,
        ))
        if news.get("count"):
            counter.append(_cited(
                f"News tone can reverse fast: {news['negative']} of {news['count']} matching headlines "
                f"are negative and average sentiment is {news['average_sentiment']:+.2f}.",
                news["source_id"],
            ))
        breaks = _cited(
            f"The view breaks if price closes beyond the invalidation level: "
            f"{tech.get('invalidation') or 'a closed H4 break of EMA200'}. "
            f"A high-impact calendar event or a shift in cross-asset direction would also break it. "
            f"The assigned devil's advocate case is {opposite}.", src,
        )
        premortem = _cited(
            "One year from now the position lost a third of its value. The likely path is not one "
            "large gap alone: a trend that was already late, a volatility spike, and a stop that was "
            "placed inside normal ATR noise. Check the daily drawdown, VaR and event risk before sizing.",
            src, risk.get("source_ids", [None])[0] if risk else None,
        )
        return {
            "body": _cited(
                f"Devil's advocate is assigned to argue {opposite}. Counter-evidence from the same record:",
                src,
            ),
            "bullets": counter, "premortem": premortem, "breaks": breaks,
            "watching": [
                "Watch the invalidation level on closed candles.",
                "Watch the next high-impact event for the instrument's currency or market.",
                "Re-check daily trend and volatility after a large move.",
            ],
        }

    def _portfolio_review(self, reg: SourceRegistry, symbols: list[str]) -> dict[str, Any]:
        open_trades = self.services.paper.open_trades()
        used_open = bool(open_trades)
        if used_open:
            weights: dict[str, float] = {}
            for trade in open_trades:
                sym = str(trade.get("symbol") or "").upper()
                if not sym:
                    continue
                weights[sym] = weights.get(sym, 0.0) + float(trade.get("risk_cash") or 1.0)
            holdings = list(weights)
            total_w = sum(weights.values()) or 1.0
            weights = {k: v / total_w for k, v in weights.items()}
            basis = "open paper trades, weighted by risk cash"
        else:
            holdings = list(symbols)
            weights = {s: 1.0 / len(holdings) for s in holdings} if holdings else {}
            basis = "equal-weight study basket (paper account has no open trades)"
        series: dict[str, pd.Series] = {}
        for sym in holdings:
            m = self._daily_metrics(reg, sym)
            if m.get("available") and len(m.get("closes", [])) >= 20:
                series[sym] = m["closes"].pct_change().dropna().tail(252)
        source_id = reg.add(
            "portfolio", f"portfolio risk for {', '.join(holdings)}",
            "computed from PropDesk paper account and daily candles", now_utc(), kind="computed",
        )
        if not series:
            return {
                "summary": "No holdings have enough common daily history for a portfolio review.",
                "risk_text": "No combined risk could be measured.", "bullets": [],
                "table": None, "source_id": source_id,
                "next_checks": ["Use at least one symbol with 20+ stored daily sessions."],
            }
        frame = pd.concat(series, axis=1, join="inner").dropna()
        if len(frame) < 10:
            return {
                "summary": "The selected holdings do not share at least 10 common daily returns.",
                "risk_text": "No combined risk could be measured on a common window.", "bullets": [],
                "table": None, "source_id": source_id,
                "next_checks": ["Choose instruments with overlapping history."],
            }
        active = [s for s in holdings if s in frame.columns]
        w = np.array([weights[s] for s in active], dtype=float)
        w = w / w.sum()
        port_ret = frame[active].to_numpy() @ w
        port_series = pd.Series(port_ret)
        ann_vol = float(port_series.std(ddof=1) * math.sqrt(252) * 100)
        curve = (1 + port_series).cumprod()
        dd = float((curve / curve.cummax() - 1).min() * 100)
        p5 = float(np.percentile(port_ret, 5))
        var95 = max(0.0, -p5 * 100)
        es95 = max(0.0, -float(port_series[port_series <= p5].mean()) * 100) if len(port_series[port_series <= p5]) else var95
        cov = frame[active].cov().to_numpy() * 252
        port_var = float(w @ cov @ w)
        risk_share = (w * (cov @ w) / port_var) if port_var > 0 else np.zeros_like(w)
        effective = 1.0 / float(np.sum(w ** 2)) if len(w) else 0.0
        effective_risk = 1.0 / float(np.sum(risk_share ** 2)) if float(np.sum(risk_share ** 2)) > 0 else 0.0
        corr = frame[active].corr()
        pairs = []
        for i, a in enumerate(active):
            for j, b in enumerate(active):
                if j > i:
                    pairs.append((a, b, float(corr.loc[a, b])))
        highest_pair = max(pairs, key=lambda x: abs(x[2])) if pairs else None
        top_idx = int(np.argmax(risk_share))
        rows = []
        for i, sym in enumerate(active):
            m = self._daily_metrics(reg, sym)
            ret20 = (m.get("returns") or {}).get("20_sessions") if m.get("available") else None
            vol = m.get("ann_vol_pct") if m.get("available") else None
            rows.append([sym, f"{w[i] * 100:.1f}%", _pct(ret20), _pct_plain(vol),
                         f"{risk_share[i] * 100:.1f}%"])
        table = {
            "title": "Holdings and risk share",
            "columns": ["Holding", "Weight", "20-session return", "Ann. vol", "Share of variance"],
            "rows": rows,
        }
        window_start = frame.index[0].date().isoformat()
        window_end = frame.index[-1].date().isoformat()
        summary = _cited(
            f"Portfolio basis: {basis}. Common window {window_start} to {window_end} "
            f"({len(frame)} daily returns). Combined annualised volatility "
            f"{_pct_plain(ann_vol)}; max drawdown {_pct_plain(dd)}; 1-day 95% VaR a loss of "
            f"{_pct_plain(var95)}; expected shortfall {_pct_plain(es95)}. "
            f"Effective holdings by weight: {effective:.2f}; by risk: {effective_risk:.2f}. "
            f"Largest share of variance: {active[top_idx]} ({risk_share[top_idx] * 100:.1f}%).",
            source_id,
        )
        risk_text = _cited(
            "Correlation drives the combined risk. " + (
                f"Closest pair: {highest_pair[0]} and {highest_pair[1]} at {highest_pair[2]:+.2f}."
                if highest_pair else "Only one holding is in the basket."
            ), source_id,
        )
        bullets = [
            f"{active[i]}: weight {w[i] * 100:.1f}%, risk share {risk_share[i] * 100:.1f}%."
            for i in np.argsort(-risk_share)
        ]
        return {
            "summary": summary, "risk_text": risk_text, "bullets": bullets,
            "table": table, "source_id": source_id,
            "next_checks": [
                "Check whether the largest risk contributor fits the account's correlated-risk limit.",
                "A modest weight can carry a large risk share; compare weight with variance share.",
                "Optimised weights would describe this window only and are not a recommendation.",
            ],
        }

    def _leader(self, symbols: list[str]) -> str:
        best = None
        best_ret = None
        for sym in symbols:
            m = self._daily_metrics(SourceRegistry(), sym)
            r = (m.get("returns") or {}).get("20_sessions") if m.get("available") else None
            if r is not None and (best_ret is None or r > best_ret):
                best, best_ret = sym, r
        return best or symbols[0]

    # ---------------------------------------------------------- sessions/memory
    def _save_session(self, report: dict[str, Any]) -> int:
        cur = self.db.execute(
            """INSERT INTO research_sessions
               (created_at, updated_at, title, symbol, symbols, skill, skill_label, mode, question, payload)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (report["created_at"], report["created_at"], report["title"], report["symbol"],
             ",".join(report["symbols"]), report["skill"], report["skill_label"], report["mode"],
             report["question"], json.dumps(report)),
        )
        return int(cur.lastrowid)

    def _session_row(self, session_id: int) -> dict[str, Any]:
        row = self.db.one("SELECT * FROM research_sessions WHERE id=?", (session_id,))
        if not row:
            raise KeyError("Research session not found")
        return row

    def get_session(self, session_id: int) -> dict[str, Any]:
        row = self._session_row(session_id)
        payload = json.loads(row["payload"])
        payload["id"] = int(row["id"])
        return payload

    def sessions(self, query: str = "", symbol: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
        sql = ("SELECT id, created_at, title, symbol, symbols, skill, skill_label, mode, question "
               "FROM research_sessions WHERE 1=1")
        params: list[Any] = []
        if query:
            sql += " AND (title LIKE ? OR question LIKE ? OR symbol LIKE ? OR payload LIKE ?)"
            like = f"%{query}%"
            params += [like, like, like, like]
        if symbol:
            sql += " AND symbols LIKE ?"
            params.append(f"%{symbol.upper()}%")
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(max(1, min(int(limit), 100)))
        rows = self.db.query(sql, tuple(params))
        for row in rows:
            row["symbols"] = [s for s in str(row.get("symbols") or "").split(",") if s]
        return rows

    def delete_session(self, session_id: int) -> dict[str, Any]:
        self._session_row(session_id)
        self.db.execute("DELETE FROM research_sessions WHERE id=?", (session_id,))
        return {"ok": True, "deleted": session_id}

    def export_markdown(self, session_id: int) -> str:
        return report_to_markdown(self.get_session(session_id))

    def add_memory(self, payload: dict[str, Any]) -> dict[str, Any]:
        symbol = str(payload.get("symbol") or "").upper()
        if symbol not in self.services.cfg.symbols:
            raise ValueError("Unknown symbol")
        note = str(payload.get("note") or "").strip()[:1000]
        view = str(payload.get("view") or "")[:120]
        if not note and not view:
            raise ValueError("A note or view is required.")
        price = _num(payload.get("price"))
        if price is None:
            quote = self.services.market.quote(symbol) or {}
            price = _num(quote.get("last"))
            if price is None:
                h1 = self.services.market.enriched(symbol, "H1")
                if h1 is not None and not h1.empty:
                    price = float(h1["close"].iloc[-1])
        session_id = payload.get("session_id")
        cur = self.db.execute(
            """INSERT INTO research_memory (created_at, symbol, view, note, price_at_save, source_session_id)
               VALUES (?,?,?,?,?,?)""",
            (now_utc().isoformat(), symbol, view, note, price,
             int(session_id) if session_id not in (None, "") else None),
        )
        return {"ok": True, "id": int(cur.lastrowid), "symbol": symbol, "price_at_save": price}

    def memories(self, symbol: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        sql = "SELECT * FROM research_memory"
        params: list[Any] = []
        if symbol:
            sql += " WHERE symbol=?"
            params.append(symbol.upper())
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(max(1, min(int(limit), 100)))
        rows = self.db.query(sql, tuple(params))
        for row in rows:
            sym = row["symbol"]
            quote = self.services.market.quote(sym) or {}
            price_now = _num(quote.get("last"))
            if price_now is None:
                h1 = self.services.market.enriched(sym, "H1")
                if h1 is not None and not h1.empty:
                    price_now = float(h1["close"].iloc[-1])
            saved = _num(row.get("price_at_save"))
            row["price_now"] = price_now
            row["change_pct"] = (round((price_now / saved - 1) * 100, 2)
                                 if price_now is not None and saved else None)
        return rows

    def delete_memory(self, memory_id: int) -> dict[str, Any]:
        row = self.db.one("SELECT id FROM research_memory WHERE id=?", (memory_id,))
        if not row:
            raise KeyError("Memory note not found")
        self.db.execute("DELETE FROM research_memory WHERE id=?", (memory_id,))
        return {"ok": True, "deleted": memory_id}


def report_to_markdown(report: dict[str, Any]) -> str:
    lines = [
        f"# {report.get('title', 'Research report')}",
        "",
        f"- Created: {report.get('created_at', '')}",
        f"- Skill: {report.get('skill_label', report.get('skill', ''))}",
        f"- Symbols: {', '.join(report.get('symbols') or [report.get('symbol', '')])}",
        f"- Question: {report.get('question', '')}",
        f"- Engine: {report.get('engine', 'local research engine')}",
        "",
        f"> {report.get('disclaimer', '')}",
        "",
        "## Research view",
        "",
        f"**{report.get('view', {}).get('label', '')}** — {report.get('view', {}).get('summary', '')}",
        "",
    ]
    for section in (report.get("answer") or {}).get("sections", []):
        lines += [f"### {section.get('heading', 'Section')}", "", str(section.get("body") or "")]
        for bullet in section.get("bullets") or []:
            lines.append(f"- {bullet}")
        table = section.get("table")
        if table:
            lines += ["", _markdown_table(table), ""]
        lines.append("")
    agents = report.get("agents") or []
    if agents:
        lines += ["## Specialist reports", ""]
        for agent in agents:
            lines += [f"### {agent.get('label', agent.get('agent'))}", "", str(agent.get("summary") or "")]
            for section in agent.get("sections") or []:
                lines += ["", f"**{section.get('heading', '')}**", "", str(section.get("body") or "")]
                for bullet in section.get("bullets") or []:
                    lines.append(f"- {bullet}")
            for table in agent.get("tables") or []:
                lines += ["", _markdown_table(table), ""]
            lines.append("")
    memory = report.get("memory_recalled") or []
    if memory:
        lines += ["## Prior research (context only)", ""]
        for item in memory:
            change = (f" ({item['change_pct']:+.2f}% since saved)"
                      if item.get("change_pct") is not None else "")
            lines.append(f"- #{item['id']} {item['symbol']}{change}: {item.get('note') or item.get('view') or ''}")
        lines.append("")
    lines += ["## Sources", ""]
    for source in report.get("sources") or []:
        lines.append(
            f"[{source['id']}] {source['tool']}: {source['query']} — {source['origin']} "
            f"(as of {str(source.get('as_of', ''))[:16].replace('T', ' ')} UTC)"
        )
    lines.append("")
    gaps = report.get("data_gaps") or []
    if gaps:
        lines += ["## Data gaps", ""] + [f"- {gap}" for gap in gaps] + [""]
    checks = report.get("next_checks") or []
    if checks:
        lines += ["## Next checks", ""] + [f"- {item}" for item in checks] + [""]
    if report.get("follow_up_of"):
        lines += [f"Follow-up to session #{report['follow_up_of']}.", ""]
    lines += ["---", "", report.get("disclaimer", ""), ""]
    if report.get("attribution"):
        attr = report["attribution"]
        lines.append(f"Research workflow adapted from {attr['name']} ({attr['url']}, {attr['license']}).")
    return "\n".join(lines)


def _markdown_table(table: dict[str, Any]) -> str:
    cols = table.get("columns") or []
    rows = table.get("rows") or []
    if not cols:
        return ""
    out = ["| " + " | ".join(cols) + " |", "| " + " | ".join("---" for _ in cols) + " |"]
    for row in rows:
        out.append("| " + " | ".join(str(cell).replace("|", "/") for cell in row) + " |")
    if table.get("title"):
        return f"**{table['title']}**\n\n" + "\n".join(out)
    return "\n".join(out)
