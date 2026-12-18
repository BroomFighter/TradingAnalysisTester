"""Entry signal rules for QQQ 1-minute bars.

A call signal needs a fresh cross above EMA 9, EMA 21, EMA 50 and session VWAP.
A put signal is the mirror image below all four lines. "Fresh" means the
previous bar of the same session was not already on that side.
"""

from __future__ import annotations

from collections import deque
from decimal import Decimal
from typing import Optional

from .clock import dual_time, to_dubai, to_ny
from .config import AppConfig
from .indicators import IndicatorRow
from .models import D, Signal, decimal_to_str

LINE_NAMES = ("ema9", "ema21", "ema50", "vwap")
READY = "READY_FOR_GUARDS"
REJECTED_MIN_DISTANCE = "REJECTED_MIN_DISTANCE"
REJECTED_NOT_STACKED = "REJECTED_NOT_STACKED"


def _line_values(row: IndicatorRow) -> dict:
    return {
        "ema9": row.ema9,
        "ema21": row.ema21,
        "ema50": row.ema50,
        "vwap": row.vwap,
    }


class Strategy:
    """Stateful detector. Feed closed IndicatorRows in time order."""

    def __init__(self, config: AppConfig):
        self.config = config
        self.previous: Optional[IndicatorRow] = None
        self._volumes: deque = deque(maxlen=20)
        self._true_ranges: deque = deque(maxlen=14)

    def prime(self, previous_row: Optional[IndicatorRow]) -> None:
        """Set the previous row after warmup without emitting a signal."""
        self.previous = previous_row

    def reset(self) -> None:
        self.previous = None
        self._volumes.clear()
        self._true_ranges.clear()

    def observe(self, row: IndicatorRow) -> Optional[Signal]:
        """Evaluate one new closed bar and remember it as the previous bar."""
        previous = self.previous
        self.previous = row

        if previous is None:
            return None

        volume_avg_20 = (
            sum(self._volumes, Decimal("0")) / Decimal(len(self._volumes))
            if self._volumes
            else None
        )
        true_range = max(
            row.high - row.low,
            abs(row.high - previous.close),
            abs(row.low - previous.close),
        )
        self._volumes.append(row.volume)
        self._true_ranges.append(true_range)
        atr_14 = sum(self._true_ranges, Decimal("0")) / Decimal(len(self._true_ranges))

        if previous.session_date != row.session_date:
            # The first bar of a session has no previous bar of the same session.
            return None
        if not row.has_vwap or not previous.has_vwap:
            return None
        if row.volume <= 0 or previous.volume <= 0:
            return None

        previous_above = previous.above_all()
        previous_below = previous.below_all()
        current_above = row.above_all()
        current_below = row.below_all()

        direction: Optional[str] = None
        if current_above and not previous_above:
            direction = "CALL"
        elif current_below and not previous_below:
            direction = "PUT"
        if direction is None:
            return None

        lines = _line_values(row)
        volume_ratio_20 = (
            row.volume / volume_avg_20
            if volume_avg_20 is not None and volume_avg_20 > 0
            else None
        )
        ema_values = (row.ema9, row.ema21, row.ema50)
        ema_spread_pct = (
            (max(ema_values) - min(ema_values)) / row.close if row.close != 0 else Decimal("0")
        )
        stacked_aligned = (
            row.ema9 > row.ema21 > row.ema50
            if direction == "CALL"
            else row.ema9 < row.ema21 < row.ema50
        )
        ny = to_ny(row.timestamp)
        open_ny = ny.replace(hour=9, minute=30, second=0, microsecond=0)
        minutes_since_open = max(0, int((ny - open_ny).total_seconds() // 60))

        distances_dollars = {name: row.close - D(lines[name]) for name in LINE_NAMES}
        distances_pct = {
            name: (distances_dollars[name] / row.close if row.close != 0 else Decimal("0"))
            for name in LINE_NAMES
        }
        nearest = row.distance_beyond_nearest()

        signal = Signal(
            timestamp=row.timestamp,
            direction=direction,
            close=row.close,
            bar=row_as_bar(row),
            indicators=lines,
            distances_dollars=distances_dollars,
            distances_pct=distances_pct,
            previous_close=previous.close,
            previous_above_all=previous_above,
            previous_below_all=previous_below,
            current_above_all=current_above,
            current_below_all=current_below,
            reason=READY,
        )
        signal.detail.update(
            {
                "bar_time_ny": to_ny(row.timestamp).isoformat(),
                "bar_time_dubai": to_dubai(row.timestamp).isoformat(),
                "bar_time_both": dual_time(row.timestamp),
                "volume_source": "IEX",
                "minutes_since_open": minutes_since_open,
                "volume_avg_20": decimal_to_str(volume_avg_20),
                "volume_ratio_20": decimal_to_str(volume_ratio_20),
                "bar_range_dollars": decimal_to_str(row.high - row.low),
                "true_range_dollars": decimal_to_str(true_range),
                "atr_14_dollars": decimal_to_str(atr_14),
                "ema9_slope": decimal_to_str(row.ema9 - previous.ema9),
                "ema21_slope": decimal_to_str(row.ema21 - previous.ema21),
                "ema50_slope": decimal_to_str(row.ema50 - previous.ema50),
                "ema_spread_pct": decimal_to_str(ema_spread_pct),
                "stacked_aligned": bool(stacked_aligned),
                "previous_indicators": {
                    name: decimal_to_str(value) for name, value in _line_values(previous).items()
                },
                "previous_above_all": previous_above,
                "previous_below_all": previous_below,
                "nearest_line_distance_dollars": decimal_to_str(nearest["dollars"]),
                "nearest_line_distance_pct": decimal_to_str(nearest["pct"]),
            }
        )
        signal.guards.append(
            {
                "guard": "FRESH_CROSS",
                "passed": True,
                "note": (
                    f"{row.close} crossed above all four lines"
                    if direction == "CALL"
                    else f"{row.close} crossed below all four lines"
                ),
            }
        )

        # Optional strategy filters. Both are off by default.
        if self.config.entries.stacked_emas:
            signal.guards.append(
                {"guard": "STACKED_EMAS", "passed": bool(stacked_aligned), "note": "EMA 9/21/50 in direction order"}
            )
            if not stacked_aligned:
                signal.reason = REJECTED_NOT_STACKED
                return signal

        min_distance = D(self.config.entries.min_distance_pct)
        if min_distance > 0:
            distance_pct = abs(D(nearest["pct"]))
            passed = distance_pct >= min_distance
            signal.guards.append(
                {
                    "guard": "MIN_DISTANCE",
                    "passed": bool(passed),
                    "note": (
                        f"close is {distance_pct * 100:.4f}% beyond the nearest line; "
                        f"minimum is {min_distance * 100:.4f}%"
                    ),
                }
            )
            if not passed:
                signal.reason = REJECTED_MIN_DISTANCE
                return signal

        return signal


def row_as_bar(row: IndicatorRow):
    """Build a Bar from an IndicatorRow for journaling."""
    from .models import Bar

    return Bar(
        symbol="QQQ",
        timestamp=row.timestamp,
        open=row.open,
        high=row.high,
        low=row.low,
        close=row.close,
        volume=row.volume,
        source="IEX",
    )
