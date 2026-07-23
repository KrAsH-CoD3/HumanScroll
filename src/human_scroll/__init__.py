"""human_scroll — Human-like scrolling for Playwright."""

from .content import ContentDeduplicator, detect_content_features, estimate_reading_time
from .fatigue import FatigueModel
from .jitter import OUJitter
from .models import ScrollConfig, ScrollContext, ScrollDirection, ScrollEvent
from .scroller import HumanScroller
from .trajectory import (
    fitts_time,
    lognormal_cdf,
    lognormal_pdf,
    precompute_lognormal_profile,
    solve_lognormal_params,
    fitts_time,
    gaussian_distance,
    lognormal_cdf,
    lognormal_pdf,
    min_jerk_pos,
    min_jerk_vel,
    precompute_lognormal_profile,
    solve_lognormal_params,
    speed_multiplier,
    weibull_pause,
)

__all__ = [
    "HumanScroller",
    "ScrollConfig",
    "ScrollContext",
    "ScrollDirection",
    "ScrollEvent",
    "OUJitter",
    "FatigueModel",
    "ContentDeduplicator",
    "detect_content_features",
    "estimate_reading_time",
    "fitts_time",
    "gaussian_distance",
    "lognormal_cdf",
    "lognormal_pdf",
    "min_jerk_pos",
    "min_jerk_vel",
    "precompute_lognormal_profile",
    "solve_lognormal_params",
    "speed_multiplier",
    "weibull_pause",
    "fitts_time",
    "lognormal_cdf",
    "lognormal_pdf",
    "precompute_lognormal_profile",
    "solve_lognormal_params",
]
