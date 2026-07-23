"""Trajectory math — sigma-lognormal velocity, minimum jerk, Gaussian distance, Weibull pause, speed curve."""

from __future__ import annotations

import math
import random


# ── Sigma-Lognormal Velocity Profile (Plamondon et al.) ──────────────


def lognormal_pdf(time_seconds: float, lognormal_mu: float, lognormal_sigma: float) -> float:
    """Lognormal probability density — models a single neuromuscular impulse.

    speed(t) = 1/(sigma * sqrt(2pi) * t) * exp(-(ln(t) - mu)^2 / (2*sigma^2))

    The profile is front-loaded: fast rise, slow decay (asymmetric).
    This is the single biggest realism signal over symmetric min-jerk.

    Args:
        time_seconds: Time since impulse onset (must be > 0).
        lognormal_mu: Lognormal scale parameter (controls time-to-peak).
        lognormal_sigma: Lognormal shape parameter (smaller = sharper/ballistic).

    Returns:
        Speed at time_seconds, or 0.0 if time_seconds <= 0.
    """
    if time_seconds <= 0:
        return 0.0
    logarithm_of_time = math.log(time_seconds)
    return (1.0 / (lognormal_sigma * math.sqrt(2.0 * math.pi) * time_seconds)) * math.exp(
        -((logarithm_of_time - lognormal_mu) ** 2) / (2.0 * lognormal_sigma**2)
    )


def lognormal_cdf(time_seconds: float, lognormal_mu: float, lognormal_sigma: float) -> float:
    """Lognormal CDF via erf — used for direction profile sigmoid."""
    if time_seconds <= 0:
        return 0.0
    logarithm_of_time = math.log(time_seconds)
    return 0.5 * (
        1.0 + math.erf(
            (logarithm_of_time - lognormal_mu) / (lognormal_sigma * math.sqrt(2.0))
        )
    )


def solve_lognormal_params(
    duration: float,
    peak_time_fraction: float,
    sigma_range: tuple[float, float] = (0.15, 0.30),
    max_retries: int = 5,
) -> tuple[float, float]:
    """Solve (lognormal_mu, lognormal_sigma) for target duration and peak-time fraction.

    Time-to-peak: peak_time = exp(mu - sigma^2).
    Pick sigma from range, compute mu = ln(peak_time) + sigma^2, verify
    tail decays to <1% of peak by t=duration. Shrink sigma if not.
    (Spec section 22.1)

    Args:
        duration: Total movement duration in seconds.
        peak_time_fraction: Where velocity peaks (0.35-0.45 primary, 0.40-0.55 corrective).
        sigma_range: Min/max sigma to sample from.
        max_retries: Max shrink-and-retry attempts.

    Returns:
        (lognormal_mu, lognormal_sigma) for the lognormal velocity profile.
    """
    lognormal_sigma = random.uniform(*sigma_range)
    peak_time_target = duration * peak_time_fraction
    lognormal_mu = math.log(peak_time_target) + lognormal_sigma**2

    for _ in range(max_retries):
        velocity_at_end = lognormal_pdf(duration, lognormal_mu, lognormal_sigma)
        velocity_at_peak = lognormal_pdf(peak_time_target, lognormal_mu, lognormal_sigma)
        if velocity_at_peak > 0 and velocity_at_end / velocity_at_peak < 0.01:
            return lognormal_mu, lognormal_sigma
        lognormal_sigma *= 0.85
        lognormal_mu = math.log(peak_time_target) + lognormal_sigma**2

    return lognormal_mu, lognormal_sigma


def precompute_lognormal_profile(
    duration: float,
    peak_time_fraction: float = 0.40,
    sigma_range: tuple[float, float] = (0.15, 0.30),
) -> tuple[float, float, float, float]:
    """Pre-compute lognormal params + peak value for one scroll event.

    Call ONCE per scroll event (not per frame). Returns values to pass
    into the frame loop where lognormal_pdf() is called per-frame.

    Args:
        duration: Total scroll event duration in seconds.
        peak_time_fraction: Where velocity peaks (0.35-0.45 for primary).
        sigma_range: Sigma range for parameter solving.

    Returns:
        (lognormal_mu, lognormal_sigma, peak_velocity, peak_time) — pass to frame loop.
    """
    lognormal_mu, lognormal_sigma = solve_lognormal_params(
        duration, peak_time_fraction, sigma_range
    )
    peak_time = duration * peak_time_fraction
    peak_velocity = lognormal_pdf(peak_time, lognormal_mu, lognormal_sigma)
    return lognormal_mu, lognormal_sigma, peak_velocity, peak_time


# ── Fitts' Law ───────────────────────────────────────────────────────


def fitts_time(
    distance: float,
    target_width: float,
    reaction_time_intercept: float = 0.05,
    information_processing_slope: float = 0.15,
) -> float:
    """Shannon Fitts' Law movement time: MT = a + b * log2(D/W + 1).

    Args:
        distance: Distance from start to target center (px).
        target_width: Target width along movement axis (px).
        reaction_time_intercept: Base reaction time (~50ms typical).
        information_processing_slope: Information processing rate.

    Returns:
        Estimated movement time in seconds.
    """
    difficulty_index = math.log2(distance / target_width + 1)
    return reaction_time_intercept + information_processing_slope * difficulty_index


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
    """Truncated Gaussian scroll distance."""
    return max(min_dist, random.gauss(mean, std))


def weibull_pause(scale: float = 0.6, shape: float = 1.8, max_pause: float = 5.0) -> float:
    """Weibull-distributed pause duration."""
    return min(random.weibullvariate(scale, shape), max_pause)


def speed_multiplier(position: float) -> float:
    """U-shaped speed curve for long articles.

    Slower at start/end, faster through middle.
    """
    return 0.7 + 0.6 * (1 - 4 * (position - 0.5) ** 2)
