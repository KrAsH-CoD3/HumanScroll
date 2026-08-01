"""Data models for human-like scrolling — ScrollConfig and ScrollEvent."""

from __future__ import annotations

import random
from dataclasses import dataclass
from enum import StrEnum


class ScrollContext(StrEnum):
    """Reading behavior mode for scroll methods.

    Controls pause duration, scroll speed, and content interaction.
    """

    READING = "reading"
    """Normal reading — full word-by-word reading pauses (~238 wpm)."""

    SCANNING = "scanning"
    """Quick scan — short fixations on headlines and key phrases (~700 wpm)."""

    SKIMMING = "skimming"
    """Fast scroll — no reading pauses, large chunks, minimal delays."""

    SCROLLING = "scrolling"
    """Pure scroll intent — no reading, no content analysis. Fast path to the bottom."""


class ScrollDirection(StrEnum):
    """Scroll direction for trackpad and mouse simulations."""

    UP = "up"
    """Scroll toward the top of the page."""

    DOWN = "down"
    """Scroll toward the bottom of the page."""


@dataclass
class ScrollConfig:
    """All tunable parameters for the scroller."""

    # Distance (Gaussian)
    distance_mean: float = 180.0
    distance_std: float = 40.0
    distance_min: float = 50.0
    distance_max: float = 500.0

    # Speed
    speed_min: float = 300.0
    speed_max: float = 700.0

    # Pause (Weibull)
    pause_scale: float = 0.6
    pause_shape: float = 1.8
    pause_max: float = 5.0

    # Execution
    frame_rate: float = 60.0
    timing_jitter: float = 0.1

    # Humanization
    micro_jitter_pixels: float = 2.0
    
    # Fatigue
    enable_fatigue: bool = True
    fatigue_decay_rate: float = 0.0001
    
    # Trackpad / Kinetic Specifics
    kinetic_friction_range: tuple = (0.965, 0.985) # Longer coasting for trackpads
    trackpad_accel_range: tuple = (12.0, 18.0)    # Snappier trackpad flicks
    
    # Biometric Personalization
    hand_dominance: float = 0.2  # -1.0 (Left) to 1.0 (Right) bias scale

    # Signal-dependent noise (spec section 10)
    noise_coefficient: float = 0.03  # k in k*|v|^p
    noise_exponent: float = 1.5      # p in [1.0, 2.0]

    # Overshoot / reverse adjustment
    overshoot_probability: float = 0.1       # Probability of overshoot after reaching target
    reverse_adjust_probability: float = 0.1   # Probability of reverse adjustment after reaching target

    # Lapse channel: extended pauses (10-60s) mid-scroll to simulate attention lapses
    lapse_probability: float = 0.005          # ~0.5% chance per scroll event
    lapse_min_ms: int = 10000                # 10 seconds minimum
    lapse_max_ms: int = 60000                # 60 seconds maximum


@dataclass(frozen=True)
class ScrollEvent:
    """A single scroll action: how far, how long, and how long to pause after."""

    distance: float   # px (positive=down, negative=up)
    duration: float   # seconds for execution
    pause: float      # seconds to pause after
    direction: int = 1

    def with_jitter(self, jitter: float) -> ScrollEvent:
        return ScrollEvent(
            distance=self.distance * random.uniform(1 - jitter, 1 + jitter),
            duration=self.duration * random.uniform(1 - jitter, 1 + jitter),
            pause=min(self.pause * random.uniform(0.8, 1.2), 5.0),
            direction=self.direction,
        )
