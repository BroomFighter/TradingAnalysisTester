"""Prop-firm risk profiles loaded from profiles.yaml."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from backend.config import AppConfig


@dataclass(frozen=True)
class FirmProfile:
    key: str
    display_name: str
    profit_target_pct: tuple[float, ...]
    daily_loss_pct: float
    max_loss_pct: float
    max_loss_type: str  # static | eod_trailing | intraday_trailing
    reset_timezone: str
    min_trading_days_per_phase: int
    consistency_pct: float | None
    news_window_minutes: int
    weekend_holding: bool
    leverage: float
    commission_per_lot: float
    source_url: str
    verified_on: str
    notes: str = ""
    commission_per_market: dict[str, float] = field(default_factory=dict)

    def commission_for(self, market: str) -> float:
        """Commission in account currency for one lot, for the given market."""
        if market in self.commission_per_market:
            return float(self.commission_per_market[market])
        if market in {"stocks", "crypto"}:
            return 0.0
        return float(self.commission_per_lot)

    @property
    def first_target_pct(self) -> float:
        return self.profit_target_pct[0]


def profile_from_dict(key: str, raw: dict[str, Any]) -> FirmProfile:
    ltype = raw.get("max_loss_type", "static")
    if ltype not in {"static", "eod_trailing", "intraday_trailing"}:
        raise ValueError(f"profile {key}: bad max_loss_type {ltype!r}")
    targets = raw.get("profit_target_pct") or [10.0]
    return FirmProfile(
        key=key,
        display_name=raw.get("display_name", key),
        profit_target_pct=tuple(float(x) for x in targets),
        daily_loss_pct=float(raw.get("daily_loss_pct") or 0.0),
        max_loss_pct=float(raw["max_loss_pct"]),
        max_loss_type=ltype,
        reset_timezone=raw.get("reset_timezone", "Europe/Prague"),
        min_trading_days_per_phase=int(raw.get("min_trading_days_per_phase", 0)),
        consistency_pct=(float(raw["consistency_pct"]) if raw.get("consistency_pct") else None),
        news_window_minutes=int(raw.get("news_window_minutes", 30)),
        weekend_holding=bool(raw.get("weekend_holding", True)),
        leverage=float(raw.get("leverage", 100)),
        commission_per_lot=float(raw.get("commission_per_lot", 0.0)),
        commission_per_market=_market_commissions(raw),
        source_url=raw.get("source_url", ""),
        verified_on=str(raw.get("verified_on", "")),
        notes=raw.get("notes", ""),
    )


def load_profiles(cfg: AppConfig) -> dict[str, FirmProfile]:
    out: dict[str, FirmProfile] = {}
    for key, raw in cfg.firms.items():
        out[key] = profile_from_dict(key, raw)
    if not out:
        raise ValueError("profiles.yaml has no firms")
    return out


def _market_commissions(raw: dict[str, Any]) -> dict[str, float]:
    data = raw.get("commission_per_market")
    if isinstance(data, dict):
        return {str(k): float(v) for k, v in data.items()}
    base = float(raw.get("commission_per_lot", 0.0))
    return {
        "forex": base, "metals": base, "energy": base, "indices": base,
        "stocks": 0.0, "crypto": 0.0,
    }
