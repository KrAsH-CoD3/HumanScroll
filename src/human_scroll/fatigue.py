"""Fatigue model — gradual performance decay with automatic idle recovery."""

from __future__ import annotations

import time


class FatigueModel:
    """Tracks cumulative scroll fatigue and auto-recovers during idle gaps.

    Fatigue increases scroll pauses, decreases speed, and increases variability
    over the course of a session. Idle gaps >5s trigger partial recovery.

    NOTE: tick() must be called explicitly once per scroll event, NOT inside
    current_multipliers(), to avoid double-counting when multipliers are
    queried multiple times per event.
    """

    def __init__(self, decay_rate: float = 0.0001):
        self.scroll_count: int = 0
        self.decay_rate = decay_rate
        self._last_tick: float = time.perf_counter()

    @property
    def fatigue_level(self) -> float:
        """Current fatigue level (0.0 = fresh, 0.3 = max fatigue)."""
        return min(0.3, self.scroll_count * self.decay_rate)

    def tick(self) -> None:
        """Call once per scroll event to advance fatigue state.

        Auto-detects idle gaps >5s and applies partial recovery before
        incrementing the scroll counter.
        """
        now = time.perf_counter()
        gap = now - self._last_tick
        self._last_tick = now

        if gap > 5.0:
            # 300s idle = full recovery (scroll_count → 0)
            recovery_ratio = min(1.0, gap / 300.0)
            self.scroll_count = max(
                0, self.scroll_count - int(recovery_ratio * self.scroll_count)
            )

        self.scroll_count += 1

    def current_multipliers(self) -> dict[str, float]:
        """Return speed / pause / variability multipliers based on fatigue.

        Does NOT advance the fatigue state — call tick() separately.
        """
        fatigue = self.fatigue_level
        return {
            "speed": 1.0 - fatigue * 0.5,
            "pause": 1.0 + fatigue * 0.8,
            "variability": 1.0 + fatigue * 0.3,
        }
