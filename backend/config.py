"""Typed loaders for config.yaml, symbols.yaml, profiles.yaml, x_sources.yaml."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv
import os

ROOT = Path(__file__).resolve().parent.parent


def _load_yaml(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    if not isinstance(data, dict):
        raise ValueError(f"{path.name} must contain a mapping")
    return data


@dataclass
class SymbolSpec:
    name: str
    market: str
    description: str
    priority: int
    session_group: str
    contract_size: float
    tick_size: float
    tick_value_mode: str
    min_lot: float
    lot_step: float
    digits: int
    volume_meaningful: bool = False
    mt5: str | None = None
    twelvedata: str | None = None
    finnhub: str | None = None
    alpaca: str | None = None
    binance: str | None = None
    coinbase: str | None = None
    kraken: str | None = None
    yahoo: str | None = None
    tradingview: str | None = None
    spread_ticks: int = 2
    slippage_ticks: int = 1
    commission_mode: str = "per_lot"
    commission_value: float | None = None
    costs_verified: bool = False
    dukascopy: str | None = None
    rate_symbol: str | None = None

    @property
    def is_fx_like(self) -> bool:
        return self.market in {"forex", "metals", "energy", "indices"}


@dataclass
class AppConfig:
    raw: dict[str, Any]
    symbols: dict[str, SymbolSpec]
    firms: dict[str, dict[str, Any]]
    x_sources: dict[str, Any]
    env: dict[str, str] = field(default_factory=dict)

    # -- convenience accessors -------------------------------------------------
    @property
    def app(self) -> dict[str, Any]:
        return self.raw["app"]

    @property
    def risk(self) -> dict[str, Any]:
        return self.raw["risk"]

    @property
    def strategy(self) -> dict[str, Any]:
        return self.raw["strategy"]

    @property
    def indicators(self) -> dict[str, Any]:
        return self.raw["indicators"]

    @property
    def backtest(self) -> dict[str, Any]:
        return self.raw["backtest"]

    @property
    def predict(self) -> dict[str, Any]:
        return self.raw["predict"]

    @property
    def x(self) -> dict[str, Any]:
        return self.raw["x"]

    @property
    def alerts(self) -> dict[str, Any]:
        return self.raw["alerts"]

    @property
    def data_dir(self) -> Path:
        path = ROOT / self.app.get("data_dir", "data")
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def db_path(self) -> Path:
        return self.data_dir / "propdesk.sqlite3"

    @property
    def candles_dir(self) -> Path:
        path = self.data_dir / "candles"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def symbol(self, name: str) -> SymbolSpec:
        try:
            return self.symbols[name.upper()]
        except KeyError as exc:
            raise KeyError(f"Unknown symbol {name!r}. Add it to symbols.yaml.") from exc

    def has_key(self, name: str) -> bool:
        return bool(self.env.get(name, "").strip())


def load_config(root: Path = ROOT) -> AppConfig:
    load_dotenv(root / ".env", override=False)
    raw = _load_yaml(root / "config.yaml")
    sym_raw = _load_yaml(root / "symbols.yaml")
    firms = _load_yaml(root / "profiles.yaml")["firms"]
    x_sources = _load_yaml(root / "x_sources.yaml")
    symbols: dict[str, SymbolSpec] = {}
    for entry in sym_raw["symbols"]:
        spec = SymbolSpec(**entry)
        if spec.tick_value_mode not in {"base", "quote", "cross"}:
            raise ValueError(f"{spec.name}: tick_value_mode must be base, quote or cross")
        if spec.lot_step <= 0 or spec.tick_size <= 0:
            raise ValueError(f"{spec.name}: lot_step and tick_size must be positive")
        if spec.commission_mode not in {"per_lot", "percent", "fixed"}:
            raise ValueError(f"{spec.name}: commission_mode must be per_lot, percent or fixed")
        symbols[spec.name.upper()] = spec
    env_keys = [
        "TWELVEDATA_API_KEY", "FINNHUB_API_KEY", "APCA_API_KEY_ID", "APCA_API_SECRET_KEY",
        "X_BEARER_TOKEN", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "DISCORD_WEBHOOK_URL",
        "OPENAI_API_KEY",
    ]
    env = {k: os.environ.get(k, "") for k in env_keys}
    return AppConfig(raw=raw, symbols=symbols, firms=firms, x_sources=x_sources, env=env)


def strategy_settings_hash(cfg) -> str:
    """Stable SHA-256 hash of every setting under the strategy section."""
    raw = getattr(cfg, "raw", cfg) or {}
    strategy = raw.get("strategy") or {}
    payload = json.dumps(strategy, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def update_symbol_costs(symbol: str, spread_ticks: int, slippage_ticks: int,
                        commission_mode: str, commission_value: float,
                        verified: bool = False, root: Path = ROOT) -> dict:
    """Save per-symbol costs to symbols.yaml. The user sets verified themselves."""
    if commission_mode not in {"per_lot", "percent", "fixed"}:
        raise ValueError("commission_mode must be per_lot, percent or fixed")
    if spread_ticks < 0 or slippage_ticks < 0 or commission_value < 0:
        raise ValueError("Costs cannot be negative")
    path = root / "symbols.yaml"
    data = _load_yaml(path)
    target = None
    for entry in data.get("symbols", []):
        if str(entry.get("name", "")).upper() == symbol.upper():
            target = entry
            break
    if target is None:
        raise KeyError(f"Unknown symbol {symbol}")
    target["spread_ticks"] = int(spread_ticks)
    target["slippage_ticks"] = int(slippage_ticks)
    target["commission_mode"] = commission_mode
    target["commission_value"] = float(commission_value)
    target["costs_verified"] = bool(verified)
    with path.open("w", encoding="utf-8") as fh:
        yaml.safe_dump(data, fh, sort_keys=False, allow_unicode=True)
    return target


def symbol_costs(cfg: AppConfig) -> list[dict]:
    """Cost rows for Settings. Unverified defaults are labelled."""
    rows = []
    for spec in cfg.symbols.values():
        mode = spec.commission_mode
        value = spec.commission_value if spec.commission_value is not None else 0.0
        unit = ("per lot per side" if mode == "per_lot" else
                "% of trade value per side" if mode == "percent" else "fixed per trade")
        rows.append({
            "symbol": spec.name, "market": spec.market,
            "spread_ticks": spec.spread_ticks, "slippage_ticks": spec.slippage_ticks,
            "commission_mode": mode, "commission_value": value,
            "commission_text": f"{value:g} {unit}",
            "verified": bool(spec.costs_verified),
            "label": "YOUR NUMBERS" if spec.costs_verified else "UNVERIFIED DEFAULT",
        })
    return rows
