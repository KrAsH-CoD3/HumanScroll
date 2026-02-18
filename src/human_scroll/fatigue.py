"""Fatigue model — gradual performance decay with automatic idle recovery."""

from __future__ import annotations

import time


class FatigueModel:
    """Tracks cumulative scroll fatigue and auto-recovers during idle gaps.

    Fatigue increases scroll pauses, decreases speed, and increases variability
    over the course of a session.  Idle gaps >5s trigger partial recovery.
    """

    def __init__(self, decay_rate: float = 0.0001):
        self.scroll_count: int = 0
        self.decay_rate = decay_rate
        self._last_tick: float = time.perf_counter()

    def _tick(self) -> None:
        """Auto-detect idle gaps >5s and apply partial recovery."""
        now = time.perf_counter()
        gap = now - self._last_tick
        self._last_tick = now

        if gap > 5.0:  # Idle detected
            recovery = gap / 300  # 5 min = full recovery
            self.scroll_count = max(0, self.scroll_count - int(recovery * 5000))

        self.scroll_count += 1

    def current_multipliers(self) -> dict[str, float]:
        """Return speed / pause / variability multipliers based on fatigue."""
        self._tick()
        fatigue = min(0.3, self.scroll_count * self.decay_rate)
        return {
            "speed": 1.0 - fatigue * 0.5,
            "pause": 1.0 + fatigue * 0.8,
            "variability": 1.0 + fatigue * 0.3,
        }
