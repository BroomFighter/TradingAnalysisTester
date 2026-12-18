"""Streaming indicators: EMA 9, EMA 21, EMA 50 and session VWAP.

Only closed 1-minute regular-hours QQQ bars go in. EMAs carry across days.
VWAP resets at the first bar of each New York trading date.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Dict, Iterable, Optional

from .clock import to_ny
from .models import Bar, D

EMA_SPANS = (9, 21, 50)


@dataclass(frozen=True)
class IndicatorRow:
    timestamp: datetime
    session_date: date
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    ema9: Decimal
    ema21: Decimal
    ema50: Decimal
    vwap: Optional[Decimal]

    @property
    def has_vwap(self) -> bool:
        return self.vwap is not None and self.volume > 0

    def line(self, name: str) -> Optional[Decimal]:
        if name == "ema9":
            return self.ema9
        if name == "ema21":
            return self.ema21
        if name == "ema50":
            return self.ema50
        if name == "vwap":
            return self.vwap
        raise KeyError(name)

    def above_all(self) -> bool:
        if not self.has_vwap:
            return False
        assert self.vwap is not None
        return self.close > self.ema9 and self.close > self.ema21 and self.close > self.ema50 and self.close > self.vwap

    def below_all(self) -> bool:
        if not self.has_vwap:
            return False
        assert self.vwap is not None
        return self.close < self.ema9 and self.close < self.ema21 and self.close < self.ema50 and self.close < self.vwap

    def distance_beyond_nearest(self) -> Dict[str, Decimal]:
        """Dollar distance from close to the nearest of the four lines, signed.

        Positive means the close is beyond the highest line (above all).
        Negative means the close is below the lowest line (below all).
        """
        if not self.has_vwap:
            return {"dollars": Decimal("0"), "pct": Decimal("0")}
        assert self.vwap is not None
        lines = [self.ema9, self.ema21, self.ema50, self.vwap]
        if self.above_all():
            dollars = self.close - max(lines)
        elif self.below_all():
            dollars = self.close - min(lines)
        else:
            dollars = Decimal("0")
        pct = dollars / self.close if self.close != 0 else Decimal("0")
        return {"dollars": dollars, "pct": pct}


def ema_series(values: Iterable[Decimal], span: int) -> list[Decimal]:
    """Exact EMA recursion: alpha = 2 / (span + 1), seeded with the first close."""
    alpha = Decimal("2") / Decimal(span + 1)
    result: list[Decimal] = []
    current: Optional[Decimal] = None
    for raw in values:
        value = D(raw)
        current = value if current is None else alpha * value + (Decimal("1") - alpha) * current
        result.append(current)
    return result


def vwap_series(bars: Iterable[Bar]) -> list[Optional[Decimal]]:
    """Session VWAP using typical price (high + low + close) / 3.

    The cumulative sums reset whenever the New York calendar date changes.
    Bars with zero volume add nothing; VWAP stays None until volume is above zero.
    """
    result: list[Optional[Decimal]] = []
    current_day: Optional[date] = None
    cumulative_pv = Decimal("0")
    cumulative_volume = Decimal("0")
    for bar in bars:
        day = to_ny(bar.timestamp).date()
        if day != current_day:
            current_day = day
            cumulative_pv = Decimal("0")
            cumulative_volume = Decimal("0")
        if bar.volume > 0:
            cumulative_pv += bar.typical_price * bar.volume
            cumulative_volume += bar.volume
        result.append(cumulative_pv / cumulative_volume if cumulative_volume > 0 else None)
    return result


class IndicatorState:
    """Streaming state for the four lines. Feed each closed bar exactly once."""

    def __init__(self) -> None:
        self._emas: Dict[int, Optional[Decimal]] = {span: None for span in EMA_SPANS}
        self._session_date: Optional[date] = None
        self._cumulative_pv = Decimal("0")
        self._cumulative_volume = Decimal("0")

    def reset(self) -> None:
        self.__init__()

    def update(self, bar: Bar) -> IndicatorRow:
        day = to_ny(bar.timestamp).date()
        if day != self._session_date:
            self._session_date = day
            self._cumulative_pv = Decimal("0")
            self._cumulative_volume = Decimal("0")

        close = D(bar.close)
        for span in EMA_SPANS:
            alpha = Decimal("2") / Decimal(span + 1)
            previous = self._emas[span]
            self._emas[span] = close if previous is None else alpha * close + (Decimal("1") - alpha) * previous

        if bar.volume > 0:
            self._cumulative_pv += bar.typical_price * bar.volume
            self._cumulative_volume += bar.volume
        vwap = self._cumulative_pv / self._cumulative_volume if self._cumulative_volume > 0 else None

        return IndicatorRow(
            timestamp=bar.timestamp,
            session_date=day,
            open=D(bar.open),
            high=D(bar.high),
            low=D(bar.low),
            close=close,
            volume=D(bar.volume),
            ema9=self._emas[9],
            ema21=self._emas[21],
            ema50=self._emas[50],
            vwap=vwap,
        )


def compute_indicators(bars: Iterable[Bar]) -> list[IndicatorRow]:
    """Convenience helper for tests, replay and reports."""
    state = IndicatorState()
    return [state.update(bar) for bar in bars]
