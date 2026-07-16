"""Ornstein-Uhlenbeck jitter — correlated (pink) noise for biomechanical realism."""

from __future__ import annotations

import math
import random


class OUJitter:
    """Enhanced OU process with fatigue-dependent volatility and hand dominance bias.

    Human motor error is correlated (1/f pink noise), not white noise.
    The OU process models mean-reverting hand tremor:  dX = θ(μ - X)dt + σdW

    Parameters
    ----------
    theta : mean reversion rate — how fast jitter corrects back (higher = snappier)
    mu    : long-term mean (0 for jitter around baseline)
    sigma : volatility — magnitude of random fluctuations
    dt    : time step (1/60 ≈ 16.6ms for 60Hz)
    fatigue_factor  : scales volatility (tired hand = more jitter)
    hand_dominance  : biases VARIABILITY in one direction (-1.0 to 1.0),
                      NOT position. A right-dominant hand has slightly more
                      rightward variability, not a constant rightward drift.
    """

    def __init__(
        self,
        theta: float = 5.0,
        mu: float = 0.0,
        sigma: float = 1.5,
        dt: float = 1 / 60,
        fatigue_factor: float = 1.0,
        hand_dominance: float = 0.0,
    ):
        self.theta = theta
        self.mu = mu
        self._base_sigma = sigma
        self.sigma = sigma * fatigue_factor
        self.dt = dt
        self.fatigue_factor = fatigue_factor
        self.hand_dominance = hand_dominance
        self.x: float = 0.0

    def sample(self) -> float:
        """Generate next correlated jitter value with biomechanical factors."""
        # Fatigue reduces mean reversion (tired hand corrects slower)
        theta_adj = self.theta / (1.0 + self.fatigue_factor * 0.3)

        dx = theta_adj * (self.mu - self.x) * self.dt

        # Hand dominance biases VARIABILITY, not position.
        # Right-dominant hand: slightly larger positive excursions.
        # Left-dominant hand: slightly larger negative excursions.
        sigma_adj = self.sigma * (1.0 + self.hand_dominance * 0.15)
        dx += sigma_adj * math.sqrt(self.dt) * random.gauss(0, 1)

        self.x += dx
        return self.x

    def update_fatigue(self, new_fatigue: float) -> None:
        """Update fatigue factor mid-session."""
        self.fatigue_factor = new_fatigue
        self.sigma = self._base_sigma * new_fatigue

    def reset(self) -> None:
        self.x = 0.0
