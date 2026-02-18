"""Trajectory math — minimum jerk, Gaussian distance, Weibull pause, speed curve."""

from __future__ import annotations

import random


# ── Minimum Jerk (Flash & Hogan, 1985) ──────────────────────────────

def min_jerk_pos(t_norm: float) -> float:
    """Normalized position [0,1] on a minimum-jerk trajectory.

    p(τ) = 10τ³ - 15τ⁴ + 6τ⁵
    """
    tau = max(0.0, min(1.0, t_norm))
    return 10 * tau**3 - 15 * tau**4 + 6 * tau**5


def min_jerk_vel(t_norm: float) -> float:
    """Normalized velocity on a minimum-jerk trajectory.

    Bell-shaped: 0 at start, peaks at 0.5 (value 1.875), 0 at end.
    v(τ) = 30τ² - 60τ³ + 30τ⁴
    """
    tau = max(0.0, min(1.0, t_norm))
    return 30 * tau**2 - 60 * tau**3 + 30 * tau**4


# ── Statistical distributions ────────────────────────────────────────

def gaussian_distance(mean: float = 180.0, std: float = 40.0, min_dist: float = 50.0) -> float:
    """Truncated Gaussian scroll distance (§2)."""
    return max(min_dist, random.gauss(mean, std))


def weibull_pause(scale: float = 0.6, shape: float = 1.8, max_pause: float = 5.0) -> float:
    """Weibull-distributed pause duration (§2)."""
    return min(random.weibullvariate(scale, shape), max_pause)


def speed_multiplier(position: float) -> float:
    """U-shaped speed curve for long articles (§6).

    Slower at start/end, faster through middle.
    """
    return 0.7 + 0.6 * (1 - 4 * (position - 0.5) ** 2)
