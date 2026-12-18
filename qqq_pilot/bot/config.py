"""Load and validate config.yaml.

All percentages are stored as fractions (0.25 means 25%).
Decimal fields keep exact values so money and option prices never use binary floats.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Literal, Optional

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .errors import ConfigError


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SessionConfig(_StrictModel):
    first_entry_minutes_after_open: int = Field(default=15, ge=0, le=389)
    last_entry_minutes_before_close: int = Field(default=45, ge=1, le=389)
    flatten_minutes_before_close: int = Field(default=20, ge=0, le=388)
    expiration_day_open_cutoff_minutes_before_close: int = Field(default=30, ge=0, le=389)
    expiration_day_flatten_minutes_before_close: int = Field(default=35, ge=0, le=389)

    @model_validator(mode="after")
    def _check_windows(self) -> "SessionConfig":
        first = self.first_entry_minutes_after_open
        last = self.last_entry_minutes_before_close
        flat = self.flatten_minutes_before_close
        exp_open = self.expiration_day_open_cutoff_minutes_before_close
        exp_flat = self.expiration_day_flatten_minutes_before_close
        if first + last >= 390:
            raise ValueError("first entry time must come before the last entry time")
        if last <= flat:
            raise ValueError("last entry must be earlier than the flatten time")
        if first >= 390 - flat:
            raise ValueError("the flatten time must come after the first allowed entry")
        if not (exp_flat >= exp_open >= flat):
            raise ValueError(
                "expiration-day flatten time must be at or before the open cutoff, "
                "and both must be at or before the normal flatten time"
            )
        return self


class EntriesConfig(_StrictModel):
    cooldown_after_stop_minutes: int = Field(default=5, ge=0, le=390)
    max_trades_per_day: int = Field(default=6, ge=1, le=100)
    max_consecutive_losses: int = Field(default=3, ge=1, le=100)
    min_distance_pct: Decimal = Field(default=Decimal("0"), ge=Decimal("0"), lt=Decimal("0.05"))
    stacked_emas: bool = False


class ContractConfig(_StrictModel):
    min_dte: int = Field(default=1, ge=0, le=3650)
    max_dte: int = Field(default=7, ge=0, le=3650)
    max_spread_pct: Decimal = Field(default=Decimal("0.08"), gt=Decimal("0"), le=Decimal("1"))
    max_spread_dollars: Decimal = Field(default=Decimal("0.10"), gt=Decimal("0"))
    min_mid: Decimal = Field(default=Decimal("0.50"), gt=Decimal("0"))
    max_mid: Decimal = Field(default=Decimal("10.00"), gt=Decimal("0"))

    @model_validator(mode="after")
    def _check_ranges(self) -> "ContractConfig":
        if self.min_dte > self.max_dte:
            raise ValueError("min_dte must not be greater than max_dte")
        if self.min_mid > self.max_mid:
            raise ValueError("min_mid must not be greater than max_mid")
        return self


class SizingConfig(_StrictModel):
    risk_pct: Decimal = Field(default=Decimal("0.0025"), gt=Decimal("0"), le=Decimal("0.25"))
    max_contracts: int = Field(default=5, ge=1, le=1000)
    max_cost_pct: Decimal = Field(default=Decimal("0.03"), gt=Decimal("0"), le=Decimal("1"))
    slippage_allowance: Decimal = Field(default=Decimal("0.02"), ge=Decimal("0"))


class OrdersConfig(_StrictModel):
    entry_limit_buffer: Decimal = Field(default=Decimal("0.01"), ge=Decimal("0"))
    entry_timeout_seconds: float = Field(default=20.0, gt=0)
    exit_reprice_seconds: float = Field(default=3.0, gt=0)
    exit_reprices_before_market: int = Field(default=3, ge=0, le=100)
    poll_interval_seconds: float = Field(default=0.25, gt=0, le=10)
    cancel_confirm_timeout_seconds: float = Field(default=10.0, gt=0)
    exit_fill_timeout_seconds: float = Field(default=15.0, gt=0)
    broker_stop_replace_min_seconds: float = Field(default=5.0, ge=0)
    broker_stop_check_seconds: float = Field(default=1.0, gt=0)


class ExitsConfig(_StrictModel):
    stop_loss_pct: Decimal = Field(default=Decimal("0.25"), gt=Decimal("0"), lt=Decimal("1"))
    profit_lock_trigger_pct: Decimal = Field(default=Decimal("0.20"), gt=Decimal("0"), le=Decimal("10"))
    profit_lock_floor_pct: Decimal = Field(default=Decimal("0.05"), ge=Decimal("0"), lt=Decimal("1"))
    trail_activation_pct: Decimal = Field(default=Decimal("0.30"), gt=Decimal("0"), le=Decimal("10"))
    trail_distance_pct: Decimal = Field(default=Decimal("0.12"), gt=Decimal("0"), lt=Decimal("1"))
    max_hold_minutes: int = Field(default=60, gt=0, le=1440)

    @model_validator(mode="after")
    def _check_lock(self) -> "ExitsConfig":
        if self.profit_lock_floor_pct >= self.profit_lock_trigger_pct:
            raise ValueError("profit lock floor must be below its trigger")
        return self


class DataConfig(_StrictModel):
    stale_quote_warning_seconds: float = Field(default=30.0, gt=0)
    stale_quote_exit_seconds: float = Field(default=90.0, gt=0)

    @model_validator(mode="after")
    def _check_stale(self) -> "DataConfig":
        if self.stale_quote_warning_seconds >= self.stale_quote_exit_seconds:
            raise ValueError("stale quote warning must come before the stale quote exit")
        return self


class RiskConfig(_StrictModel):
    daily_loss_limit_pct: Decimal = Field(default=Decimal("0.01"), gt=Decimal("0"), le=Decimal("1"))


class SafetyConfig(_StrictModel):
    broker_stop_on: bool = True
    require_broker_stop: bool = False
    orphan_policy: Literal["flatten"] = "flatten"
    reconcile_seconds: float = Field(default=10.0, gt=0)

    @model_validator(mode="after")
    def _check_stop_requirement(self) -> "SafetyConfig":
        if self.require_broker_stop and not self.broker_stop_on:
            raise ValueError("require_broker_stop needs broker_stop_on to be true")
        return self


class AppConfig(_StrictModel):
    session: SessionConfig = SessionConfig()
    entries: EntriesConfig = EntriesConfig()
    contract: ContractConfig = ContractConfig()
    sizing: SizingConfig = SizingConfig()
    orders: OrdersConfig = OrdersConfig()
    exits: ExitsConfig = ExitsConfig()
    data: DataConfig = DataConfig()
    risk: RiskConfig = RiskConfig()
    safety: SafetyConfig = SafetyConfig()


def config_from_dict(data: object) -> AppConfig:
    if not isinstance(data, dict):
        raise ConfigError("config.yaml must contain a mapping of setting groups")
    try:
        return AppConfig.model_validate(data)
    except ValidationError as exc:
        lines = []
        for err in exc.errors():
            loc = ".".join(str(part) for part in err.get("loc", ())) or "config"
            lines.append(f"{loc}: {err.get('msg', 'invalid value')}")
        raise ConfigError("Invalid configuration:\n  " + "\n  ".join(lines)) from exc


def load_config(path: str | Path = "config.yaml") -> AppConfig:
    file_path = Path(path)
    if not file_path.exists():
        raise ConfigError(f"Configuration file not found: {file_path}")
    try:
        raw = yaml.safe_load(file_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"Could not parse {file_path}: {exc}") from exc
    return config_from_dict(raw)


def default_config() -> AppConfig:
    return AppConfig()


def optional_decimal(value: Optional[object]) -> Optional[Decimal]:
    if value is None:
        return None
    return Decimal(str(value))
