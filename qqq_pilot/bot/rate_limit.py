"""Client-side sliding-window rate limiter (default 120 calls per minute)."""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Callable


class RateLimiter:
    """Thread-safe limiter. Sleeps briefly instead of sending too many requests."""

    def __init__(
        self,
        limit: int = 120,
        period_seconds: float = 60.0,
        *,
        monotonic: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], None] = time.sleep,
    ):
        if limit < 1 or period_seconds <= 0:
            raise ValueError("limit must be at least 1 and period must be positive")
        self.limit = int(limit)
        self.period_seconds = float(period_seconds)
        self._monotonic = monotonic
        self._sleep = sleep_fn
        self._calls: deque[float] = deque()
        self._lock = threading.Lock()

    def acquire(self) -> None:
        """Wait until one more call fits in the window, then record it."""
        while True:
            wait_for = 0.0
            with self._lock:
                now = self._monotonic()
                cutoff = now - self.period_seconds
                while self._calls and self._calls[0] <= cutoff:
                    self._calls.popleft()
                if len(self._calls) < self.limit:
                    self._calls.append(now)
                    return
                wait_for = self.period_seconds - (now - self._calls[0])
            self._sleep(max(0.01, wait_for + 0.001))
