"""Ornstein-Uhlenbeck jitter — correlated (pink) noise for biomechanical realism.

Includes signal-dependent noise scaling (Harris & Wolpert 1998):
noise variance scales with motor command magnitude, so faster
movements produce more jitter than slow ones.
"""

from __future__ import annotations

import math
import random


class OUJitter:
    """Enhanced OU process with fatigue-dependent volatility, hand dominance bias,
    and signal-dependent noise amplitude.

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
    noise_coefficient : signal-dependent noise coefficient (k in k*|v|^p)
    noise_exponent    : power exponent for velocity scaling (p in [1.0, 2.0])
    """

    def __init__(
        self,
        theta: float = 5.0,
        mu: float = 0.0,
        sigma: float = 1.5,
        dt: float = 1 / 60,
        fatigue_factor: float = 1.0,
        hand_dominance: float = 0.0,
        noise_coefficient: float = 0.03,
        noise_exponent: float = 1.5,
    ):
        self.theta = theta
        self.mu = mu
        self._base_sigma = sigma
        self.sigma = sigma * fatigue_factor
        self.dt = dt
        self.fatigue_factor = fatigue_factor
        self.hand_dominance = hand_dominance
        self.noise_coefficient = noise_coefficient
        self.noise_exponent = noise_exponent
        self.position: float = 0.0

    def sample(self, velocity_magnitude: float = 0.0) -> float:
        """Generate next correlated jitter value with signal-dependent amplitude.

        Noise variance scales with motor command magnitude (Harris & Wolpert 1998):
            effective_sigma = k * |velocity|^p

        When velocity_magnitude=0 (default), falls back to base sigma
        for backward compatibility with existing callers.

        Args:
            velocity_magnitude: Current scroll/cursor speed. When > 0,
                jitter amplitude scales proportionally.

        Returns:
            Correlated jitter value.
        """
        # Fatigue reduces mean reversion (tired hand corrects slower)
        adjusted_theta = self.theta / (1.0 + self.fatigue_factor * 0.3)

        position_delta = adjusted_theta * (self.mu - self.position) * self.dt

        # Signal-dependent: fast movement = more jitter
        if velocity_magnitude > 0:
            effective_sigma = self.noise_coefficient * (
                abs(velocity_magnitude) ** self.noise_exponent
            )
        else:
            effective_sigma = self._base_sigma

        # Hand dominance biases VARIABILITY, not position.
        adjusted_sigma = effective_sigma * (1.0 + self.hand_dominance * 0.15)
        position_delta += adjusted_sigma * math.sqrt(self.dt) * random.gauss(0, 1)

        self.position += position_delta
        return self.position

    def update_fatigue(self, new_fatigue: float) -> None:
        """Update fatigue factor mid-session."""
        self.fatigue_factor = new_fatigue
        self.sigma = self._base_sigma * new_fatigue

    def reset(self) -> None:
        self.position = 0.0
