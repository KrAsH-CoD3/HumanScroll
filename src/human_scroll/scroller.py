"""HumanScroller — the main scroll engine.

Implements event generation, smooth execution, scroll loops,
infinite scroll, long articles, chat history,
and humanization: overshoot, micro-backtrack, fatigue, circadian, reading time.

Usage:
    scroller = HumanScroller(page)
    await scroller.scroll(distance=1000)
    await scroller.scroll_to(page.locator("h2:text('Conclusion')"))
    await scroller.scroll_until_end()
"""

from __future__ import annotations

import asyncio
import math
import random
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from .content import ContentDeduplicator, _content_hash, estimate_reading_time
from .fatigue import FatigueModel
from .jitter import OUJitter
from .models import ScrollConfig, ScrollContext, ScrollDirection, ScrollEvent
from .trajectory import min_jerk_vel, speed_multiplier

if TYPE_CHECKING:
    from patchright.async_api import Locator, Page


def _calculate_browser_hour(timezone_id: str) -> int:
    """Calculate the current hour in the given timezone.

    Avoids the DST-transition bug of a static offset by computing
    the actual hour fresh each time.

    Args:
        timezone_id: IANA timezone ID (e.g., 'America/New_York', 'Europe/London')

    Returns:
        Current hour (0-23) in the given timezone.
    """
    now = datetime.now(timezone.utc)
    browser_tz = ZoneInfo(timezone_id)
    return now.astimezone(browser_tz).hour


class HumanScroller:
    """Human-like scroller using page.mouse.wheel() at 60Hz.

    Args:
        page: Playwright Page object
        config: ScrollConfig with tuning parameters (uses defaults if None)
        timezone_id: IANA timezone ID of the browser/proxy (e.g., 'America/New_York').
            Used for circadian rhythm humanization. No JS execution needed.
        cursor_x: Initial cursor X position. If None, random 25-75% of viewport width.
        cursor_y: Initial cursor Y position. If None, random 25-75% of viewport height.

            Example:
                context = await browser.new_context(timezone_id='America/New_York')
                scroller = HumanScroller(page, timezone_id='America/New_York')
    """

    def __init__(
        self,
        page: Page,
        config: ScrollConfig | None = None,
        timezone_id: str | None = None,
        cursor_x: float | None = None,
        cursor_y: float | None = None,
    ):
        self.page = page
        self.config = config or ScrollConfig()
        self._scroll_count = 0
        self._fatigue = (
            FatigueModel(self.config.fatigue_decay_rate)
            if self.config.enable_fatigue
            else None
        )
        self._first_scroll = True  # Track for orientation delay

        # Store timezone_id for on-demand hour lookup (avoids DST offset bug)
        self._timezone_id = timezone_id

        # Set cursor position: use provided values or random 25-75% of viewport
        vp = page.viewport_size
        if vp is None:
            raise ValueError(
                "Page viewport_size is not set. Create the page with a viewport."
            )

        self._viewport_width: float = vp["width"]
        self._viewport_height: float = vp["height"]

        # Set cursor position
        self.cursor_x = cursor_x if cursor_x is not None else random.uniform(
            self._viewport_width * 0.25,
            self._viewport_width * 0.75,
        )
        self.cursor_y = cursor_y if cursor_y is not None else random.uniform(
            self._viewport_height * 0.25,
            self._viewport_height * 0.75,
        )

        # Directional persistence: track recent scroll directions for
        # human-like "runs" (humans don't alternate direction every event).
        self._direction_history: list[int] = []

    # ── Internal helpers ────────────────────────────────────────────

    def _tick_fatigue(self) -> None:
        """Advance fatigue state once per scroll event."""
        if self._fatigue:
            self._fatigue.tick()

    def _get_fatigue_multipliers(self) -> dict[str, float]:
        """Read fatigue multipliers without advancing state."""
        if self._fatigue:
            return self._fatigue.current_multipliers()
        return {"speed": 1.0, "pause": 1.0, "variability": 1.0}

    def _pick_direction(self, preferred: int = 1) -> int:
        """Pick scroll direction with human-like persistence.

        Real humans scroll in "runs" — they go down for a while,
        occasionally backtrack, then continue. This method biases
        toward continuing the same direction based on recent history.
        """
        self._direction_history.append(preferred)
        # Keep a sliding window of the last 8 directions
        if len(self._direction_history) > 8:
            self._direction_history = self._direction_history[-8:]

        # Count how many of the last 8 were the same as preferred
        same_count = sum(1 for d in self._direction_history[-8:] if d == preferred)
        # Persistence probability: more of the same → more likely to continue
        persistence = 0.6 + 0.05 * same_count  # 0.60 – 1.00

        if random.random() < persistence:
            return preferred
        return -preferred

    async def _nudge_cursor(self, dx: float, dy: float):
        """Nudges the actual cursor position for cross-modal drift (Section 11.4)"""
        self.cursor_x += dx
        self.cursor_y += dy
        try:
            await self.page.mouse.move(self.cursor_x, self.cursor_y)
        except (OSError, Exception):
            # Catch Playwright connection/page errors, not BaseException
            pass

    def set_cursor_position(self, x: float, y: float):
        """Syncs the internal cursor state for cross-modal drift"""
        self.cursor_x = x
        self.cursor_y = y

    async def _calculate_target(self, locator: Locator, ratio: float) -> float | None:
        """Visibility calculation handling elements larger than viewport."""
        try:
            box = await locator.bounding_box()
            if not box:
                return None

            vh = self._viewport_height
            current = await self.page.evaluate("window.scrollY")

            # Target center-ish with triangular bias
            pref = random.triangular(0.15, 0.65, 0.35)
            target = (current + box["y"]) - (vh * pref)

            # Check if already visible (using capped effective height)
            effective_height = min(box["height"], vh)
            visible_h = min(box["y"] + box["height"], vh) - max(box["y"], 0)
            actual_ratio = visible_h / effective_height if effective_height > 0 else 0

            if actual_ratio >= ratio and (
                0 <= box["y"] <= vh - (effective_height * 0.1)
            ):
                return None

            max_scroll = await self.page.evaluate(
                "document.documentElement.scrollHeight - window.innerHeight"
            )
            return max(0, min(target, max_scroll))
        except (OSError, Exception):
            return None

    # ── Event generation ───────────────────────────────────────────

    def generate_event(
        self,
        override_distance: float | None = None,
        direction: int = 1,
        context: ScrollContext | None = None,
        speed_factor: float = 1.0,
    ) -> ScrollEvent:
        speed_range = (self.config.speed_min, self.config.speed_max)

        # Distance: Gaussian with floor and ceiling
        if override_distance is not None:
            distance = abs(override_distance)
        else:
            distance = max(
                self.config.distance_min,
                min(
                    self.config.distance_max,
                    random.gauss(self.config.distance_mean, self.config.distance_std),
                ),
            )

        # Duration from speed
        speed = random.uniform(*speed_range) * speed_factor
        duration = distance / speed

        # Pause: Multi-modal distribution
        # Each mode is a Gamma distribution (generalization of Weibull)
        # with mode-specific shape/scale, selected by probability weight.
        r = random.random()
        if r < 0.40:    # Motor prep — sharp, short
            pause = random.gammavariate(2.0, 0.15)
        elif r < 0.75:  # Visual scan — moderate
            pause = random.gammavariate(3.0, 0.18)
        elif r < 0.95:  # Reading — longer, heavier tail
            pause = random.gammavariate(4.0, 0.35)
        else:           # Deep consideration — long tail
            pause = random.gammavariate(2.5, 0.8)
        pause = min(pause, self.config.pause_max)

        # Context modifiers
        if context == ScrollContext.READING:
            pause *= random.uniform(2.0, 4.0)
        elif context == ScrollContext.SCANNING:
            duration *= 0.8
            # Scanner: short fixations <300ms
            pause = random.uniform(0.1, 0.3)
        elif context == ScrollContext.HESITATING:
            # Micro-movements, high variability, short erratic scrolls
            distance *= random.uniform(0.1, 0.3)
            duration *= 1.5
            pause *= random.uniform(1.5, 2.5)

        # Fatigue modifiers (read only — tick happens in the caller)
        m = self._get_fatigue_multipliers()
        speed *= m["speed"]
        duration = distance / speed
        pause *= m["pause"]

        # Circadian
        circ = self._circadian_multiplier()
        duration /= circ
        pause /= circ

        return ScrollEvent(distance * direction, duration, pause, direction)

    # ── Smooth scroll execution ────────────────────────────────────

    async def execute_smooth_scroll(self, event: ScrollEvent) -> float:
        """60Hz frame-based execution with minimum-jerk velocity + OU jitter.

        Returns the actual total distance scrolled (signed) so callers can
        track real displacement instead of requested displacement.
        """
        duration = event.duration
        total_distance = event.distance * event.direction
        steps = max(10, int(duration * self.config.frame_rate))
        base_frame_time = 1.0 / self.config.frame_rate

        # Variability/Fatigue multiplier from model (read only, no tick)
        m = self._get_fatigue_multipliers()
        v_mult = m.get("variability", 1.0)

        # OU jitter instances for correlated noise
        # Scale volatility with fatigue variability multiplier
        dist_jitter = OUJitter(theta=5.0, sigma=1.5 * v_mult)
        time_jitter = OUJitter(theta=5.0, sigma=0.8 * v_mult)
        x_drift = OUJitter(theta=5.0, sigma=1.0 * v_mult)
        cursor_drift = OUJitter(theta=3.0, sigma=2.0)

        start_time = time.perf_counter()
        step_dist = 0.0  # Initialize for micro-correction
        actual_scrolled = 0.0

        for i in range(steps):
            elapsed = time.perf_counter() - start_time
            if elapsed > duration:
                break

            # Minimum jerk velocity (bell-shaped)
            t = i / max(1, steps - 1)
            velocity = min_jerk_vel(t)
            speed_mult = velocity / 1.875  # normalise to [0, 1]

            # Per-frame distance with OU jitter ±8%
            base_step = (total_distance / steps) * speed_mult * 2.0
            ou_dist = max(0.92, min(1.08, 1.0 + dist_jitter.sample() * 0.01))
            step_dist = base_step * ou_dist

            # X-axis OU drift (hand imprecision)
            jitter_x = x_drift.sample()

            # Sub-pixel jitter for detection resistance
            subpixel = random.uniform(
                -self.config.micro_jitter_pixels, self.config.micro_jitter_pixels
            )
            await self.page.mouse.wheel(jitter_x, step_dist + subpixel)
            actual_scrolled += step_dist + subpixel

            # Cursor drift during scroll
            # Inject small x-axis `mouse.move` with OU-correlated offset (5-10% frames)
            if random.random() < 0.08:
                dx = cursor_drift.sample()
                dy = cursor_drift.sample() * 0.5
                asyncio.create_task(self._nudge_cursor(dx, dy))

            # 60Hz timing with OU-correlated jitter
            ou_time = max(0.92, min(1.08, 1.0 + time_jitter.sample() * 0.01))
            await asyncio.sleep(base_frame_time * ou_time)

        # 10% chance of micro-correction
        if random.random() < 0.10 and step_dist != 0:
            correction = -step_dist * 0.3  # Reverse 30% of last step
            await self.page.mouse.wheel(0, correction)
            actual_scrolled += correction

        # Post-scroll pause
        await asyncio.sleep(event.pause * random.uniform(0.92, 1.08))

        return actual_scrolled

    # ── Overshoot & correction ────────────────────────────────────

    async def _execute_with_overshoot(self, event: ScrollEvent) -> float:
        """8-12% chance of overshooting, then partial correction.

        Returns actual total distance scrolled (signed).
        """
        if random.random() > self.config.overshoot_probability:
            return await self.execute_smooth_scroll(event)

        # Overshoot: faster, longer
        overshoot = ScrollEvent(
            distance=event.distance * random.uniform(1.2, 1.4),
            duration=event.duration * 0.85,
            pause=random.uniform(0.3, 0.6),
        )
        actual = await self.execute_smooth_scroll(overshoot)

        # Non-deterministic correction 50-70%
        ratio = random.uniform(0.5, 0.7)
        correction = ScrollEvent(
            distance=-overshoot.distance * ratio,
            duration=event.duration * random.uniform(0.3, 0.5),
            pause=event.pause * random.uniform(0.5, 0.8),
        )
        actual += await self.execute_smooth_scroll(correction)
        return actual

    # ── Public scroll methods ────────────────────────────────────────

    async def scroll(self, distance: float = 1000, context: ScrollContext | None = None) -> float:
        """Scroll a fixed distance down.

        Returns the actual distance scrolled (may differ from requested
        due to overshoot/backtrack mechanics).
        """
        # First-scroll orientation delay
        if self._first_scroll:
            await asyncio.sleep(random.uniform(1.0, 3.0))
            self._first_scroll = False

        scrolled = 0.0
        while scrolled < distance:
            remaining = distance - scrolled

            # Advance fatigue once per scroll event
            self._tick_fatigue()

            direction = self._pick_direction(preferred=1)
            event = self.generate_event(context=context, direction=direction)

            # Clamp final event proportionally
            if abs(event.distance) > remaining:
                ratio = remaining / abs(event.distance)
                event = ScrollEvent(
                    distance=remaining * event.direction,
                    duration=event.duration * ratio,
                    pause=event.pause,
                    direction=event.direction,
                )

            # Micro-backtrack chance (config.reverse_adjust_probability)
            if random.random() < self.config.reverse_adjust_probability and scrolled > 0:
                self._tick_fatigue()
                back = ScrollEvent(-50 * random.uniform(0.8, 1.2), 0.5, 0.3, -1)
                await self.execute_smooth_scroll(back)
                await asyncio.sleep(random.uniform(0.5, 1.0))

            actual = await self._execute_with_overshoot(event)
            scrolled += abs(actual)
            self._scroll_count += 1

        return scrolled

    async def scroll_to_element(
        self, locator: Locator, visibility_ratio: float = 0.9
    ) -> bool:
        target_y = await self._calculate_target(locator, visibility_ratio)
        if target_y is None:
            return True  # Already visible

        current_y = await self.page.evaluate("window.scrollY")
        total_distance = target_y - current_y

        last_real_y = current_y
        scroll_count = 0

        while True:
            current_real_y = await self.page.evaluate("window.scrollY")

            # Stuck detection — only after at least 2 scroll actions
            if (
                scroll_count >= 2
                and abs(current_real_y - last_real_y) < 1
                and abs(total_distance) > 10
            ):
                target_y = await self._calculate_target(locator, visibility_ratio)
                if target_y is None:
                    return True
                break

            remaining = target_y - current_real_y
            if abs(remaining) < 100:
                break

            last_real_y = current_real_y

            # Generate Gaussian chunk
            chunk_size = max(
                self.config.distance_min,
                min(
                    self.config.distance_max,
                    random.gauss(
                        self.config.distance_mean, self.config.distance_std
                    ),
                ),
            )
            chunk_size = min(chunk_size, abs(remaining) * 1.2)

            direction = 1 if remaining > 0 else -1
            chunk_dist = chunk_size * direction

            self._tick_fatigue()

            if (
                random.random() < self.config.overshoot_probability
                and abs(remaining) > 300
            ):
                overshoot = ScrollEvent(
                    chunk_dist * random.uniform(1.15, 1.35), 0, 0, direction
                )
                os_dur = abs(overshoot.distance) / random.uniform(
                    self.config.speed_min, self.config.speed_max
                )
                overshoot = ScrollEvent(overshoot.distance, os_dur, 0.5, direction)
                await self.execute_smooth_scroll(overshoot)

                await asyncio.sleep(random.uniform(0.2, 0.5))
                correction_dist = -(overshoot.distance - chunk_dist)
                correction = ScrollEvent(
                    correction_dist,
                    abs(correction_dist) / 400,
                    0.3,
                    -direction,
                )
                await self.execute_smooth_scroll(correction)
            else:
                # Normal chunk
                dur = abs(chunk_dist) / random.uniform(
                    self.config.speed_min, self.config.speed_max
                )
                pause = self.config.pause_scale
                event = ScrollEvent(chunk_dist, dur, pause, direction)
                await self.execute_smooth_scroll(event)

            scroll_count += 1
            await asyncio.sleep(random.weibullvariate(0.6, 1.8))

        # Final fine-tune
        current = await self.page.evaluate("window.scrollY")
        final_correction = target_y - current
        if abs(final_correction) > 20:
            event = ScrollEvent(
                final_correction,
                abs(final_correction) / 200,
                0.2,
                1 if final_correction > 0 else -1,
            )
            await self.execute_smooth_scroll(event)

        return True

    async def scroll_to(self, locator: Locator, max_attempts: int = 50) -> bool:
        """Scroll until a locator is visible in the viewport (direction-aware)."""
        last_y = None
        stuck_count = 0

        for _ in range(max_attempts):
            # Use advanced visibility check
            target = await self._calculate_target(locator, 0.9)
            if target is None:
                return True

            current_y = await self.page.evaluate("window.scrollY")

            # Stuck detection: if scrollY hasn't changed for 3 iterations,
            # try flipping direction or bail.
            if last_y is not None and abs(current_y - last_y) < 1:
                stuck_count += 1
                if stuck_count >= 3:
                    return False
            else:
                stuck_count = 0
            last_y = current_y

            direction = await self._direction_toward(locator)
            self._tick_fatigue()
            event = self.generate_event(
                direction=direction,
                context=ScrollContext.SCANNING,
                override_distance=self.config.distance_mean * 1.5,
            )
            await self.execute_smooth_scroll(event)
            await asyncio.sleep(random.uniform(0.08, 0.15))

        return False

    async def scroll_to_bottom(self, context: ScrollContext | None = None) -> None:
        """Read-scroll-read to the bottom of the page.

        Args:
            context: Reading behavior mode.
                None                          — normal reading (default, ~238 wpm)
                ScrollContext.SCANNING        — skim headlines/images only, 3× faster
                ScrollContext.SKIMMING        — very fast, 5× faster, minimal pauses
        """
        # First-scroll orientation delay
        if self._first_scroll:
            await asyncio.sleep(random.uniform(1.0, 3.0))
            self._first_scroll = False

        vp_height = self._viewport_height

        # Cache DOM query results; re-query every N iterations to avoid
        # the 60Hz querySelectorAll fingerprint.
        dom_cache: list[str] | None = None
        DOM_CACHE_INTERVAL = 5

        iter_count = 0
        while True:
            current = await self.page.evaluate("window.scrollY")
            total = await self.page.evaluate("document.body.scrollHeight")

            if current + vp_height >= total:
                break

            # Content-aware feature detection — cached
            if iter_count % DOM_CACHE_INTERVAL == 0:
                dom_cache = await self.page.evaluate("""() => {
                    const scrollY = window.scrollY;
                    const vh = window.innerHeight;
                    return Array.from(document.querySelectorAll('p, h1, h2, h3, img'))
                        .filter(el => {
                            const top = el.offsetTop;
                            return top > scrollY && top < scrollY + vh;
                        })
                        .map(el => el.tagName.toLowerCase());
                }""")
            features = dom_cache or []

            # Reading pause based on content complexity
            # Extract text from the CURRENT viewport, not the page top.
            visible_text = await self.page.evaluate("""() => {
                const scrollY = window.scrollY;
                const vh = window.innerHeight;
                const totalH = document.body.scrollHeight;
                const fullText = document.body.innerText;
                if (!fullText || totalH <= vh) return fullText || '';
                // Map scroll position to character offset (linear approximation)
                const charPos = Math.floor((scrollY / totalH) * fullText.length);
                const charLen = Math.floor((vh / totalH) * fullText.length);
                return fullText.substring(charPos, charPos + Math.max(charLen, 200));
            }""")
            estimated_time = estimate_reading_time(visible_text, vp_height)

            # Context: scale reading time for different reading modes
            if context == ScrollContext.SCANNING:
                estimated_time *= random.uniform(0.25, 0.40)  # ~3× faster
            elif context == ScrollContext.SKIMMING:
                estimated_time *= random.uniform(0.10, 0.20)  # ~5-7× faster

            # Contextual pause bonuses
            if "h1" in features or "h2" in features:
                estimated_time += random.uniform(0.2, 0.5) if context == ScrollContext.SKIMMING else random.uniform(1.0, 2.0)
            if "img" in features:
                estimated_time += random.uniform(0.3, 0.8) if context == ScrollContext.SKIMMING else random.uniform(1.0, 3.0)

            await asyncio.sleep(estimated_time)

            # Micro-backtrack chance
            if random.random() < self.config.reverse_adjust_probability:
                await self.execute_smooth_scroll(ScrollEvent(-50, 0.5, 0.3, -1))
                await asyncio.sleep(random.uniform(0.5, 1.0))

            # Calculate position for U-shaped speed curve
            position_pct = current / total if total > 0 else 0.5
            speed_mod = speed_multiplier(position_pct)

            # Scroll ~70-90% viewport
            dist = vp_height * random.uniform(0.7, 0.9)

            self._tick_fatigue()

            # Generate event with position-based speed modifier
            event = self.generate_event(
                override_distance=dist, direction=1, speed_factor=speed_mod
            )

            await self.execute_smooth_scroll(event)
            iter_count += 1

    async def scroll_until_end(
        self, stability_checks: int = 3, max_scrolls: int = 500
    ) -> dict:
        """Infinite-scroll until no new content loads."""
        last_height = await self.page.evaluate("document.body.scrollHeight")
        stable_count = 0
        total_scrolled = 0.0
        scroll_count = 0

        # Use content deduplication to detect loops/end of content
        deduplicator = ContentDeduplicator()

        while stable_count < stability_checks and scroll_count < max_scrolls:
            # Variable batch 3-7 to break periodic patterns
            batch = random.randint(3, 7)
            for _ in range(batch):
                self._tick_fatigue()
                event = self.generate_event(
                    override_distance=300, context=ScrollContext.SCANNING
                )
                actual = await self.execute_smooth_scroll(event)
                total_scrolled += abs(actual)
                scroll_count += 1

            await asyncio.sleep(0.3)

            # content stability checks
            height = await self.page.evaluate("document.body.scrollHeight")

            # Check current content hash (bottom of page) — deterministic hash
            bottom_text = await self.page.evaluate(
                "document.body.innerText.slice(-2000)"
            )
            content_hash = _content_hash(bottom_text)

            if height == last_height or deduplicator.is_duplicate_cycle(
                content_hash
            ):
                stable_count += 1
            else:
                stable_count = 0
                last_height = height

        return {
            "completed": stable_count >= stability_checks,
            "total_scrolled": total_scrolled,
            "scroll_count": scroll_count,
        }

    async def mouse_trackpad(self, direction: ScrollDirection = ScrollDirection.DOWN):
        """
        Simulates a high-fidelity trackpad/touch flick with kinetic inertia.
        Uses Neuroscientifically accurate Minimum Jerk Model for the surge.
        """
        distance = max(
            self.config.distance_min,
            random.gauss(self.config.distance_mean, self.config.distance_std),
        ) * random.uniform(1.2, 1.8)
        if direction == ScrollDirection.UP:
            distance = -distance

        if abs(distance) < 5:
            return

        if self._first_scroll:
            await asyncio.sleep(random.uniform(1.0, 3.0))
            self._first_scroll = False

        friction = random.uniform(*self.config.kinetic_friction_range)
        acceleration = random.uniform(*self.config.trackpad_accel_range)

        # High-frequency OU jitters for trackpad feel with hand dominance
        v_jitter = OUJitter(
            theta=10.0,
            sigma=40.0 * self.config.timing_jitter,
            hand_dominance=self.config.hand_dominance,
        )
        sway_jitter = OUJitter(
            theta=3.0,
            sigma=4.0,
            hand_dominance=self.config.hand_dominance * 0.3,
        )
        cursor_nudge = OUJitter(theta=1.0, sigma=1.2)

        # Determine speed multiplier based on fatigue/circadian
        speed_factor = 1.0
        m = self._get_fatigue_multipliers()
        speed_factor *= m.get("speed", 1.0)
        speed_factor *= self._circadian_multiplier()

        max_speed = random.uniform(800, 1600) * speed_factor
        direction_mult = 1 if distance > 0 else -1

        velocity = 0.0
        traveled = 0.0
        last_tick = time.perf_counter()
        start_time = last_tick
        frame_time = 0.008

        # Phase 1: Minimum Jerk Surge (Finger Contact)
        surge_duration = random.uniform(0.18, 0.28)
        while (time.perf_counter() - start_time) < surge_duration:
            now = time.perf_counter()
            dt = now - last_tick
            last_tick = now

            t = (now - start_time) / surge_duration
            # v(t) for min jerk
            jerk_vel = (30 * t**2 - 60 * t**3 + 30 * t**4) / 1.875

            target_v = max_speed * jerk_vel * direction_mult
            velocity += (target_v - velocity) * acceleration * dt
            velocity += v_jitter.sample() * math.sqrt(dt)

            step = velocity * dt
            traveled += step
            await self.page.mouse.wheel(0, step)

            if random.random() < 0.15:
                asyncio.create_task(
                    self._nudge_cursor(
                        cursor_nudge.sample(), cursor_nudge.sample()
                    )
                )

            await asyncio.sleep(frame_time * random.uniform(0.95, 1.05))

        # Phase 2: Fluid Coasting (Inertial Decay)
        # Minimum 0.5s coasting to avoid abrupt stop (real trackpads coast
        # for 1-3s; a hard cutoff at velocity=12 produces unnatural stops)
        MIN_COAST_SECONDS = 0.5
        while abs(velocity) > 8:
            now = time.perf_counter()
            dt = now - last_tick
            last_tick = now

            velocity *= math.pow(friction, dt * 60)

            rem_ratio = abs(traveled) / abs(distance)
            if rem_ratio > 0.95:
                velocity *= 1.0 - (rem_ratio - 0.95) * 4.0

            sway = sway_jitter.sample() * math.sqrt(dt)
            step = velocity * dt
            traveled += step

            await self.page.mouse.wheel(sway, step)

            if random.random() < 0.05:
                asyncio.create_task(
                    self._nudge_cursor(
                        cursor_nudge.sample() * 0.5,
                        cursor_nudge.sample() * 0.5,
                    )
                )

            await asyncio.sleep(frame_time * random.uniform(0.98, 1.02))

            elapsed = time.perf_counter() - start_time
            if elapsed > 4.0 or abs(traveled) > abs(distance) * 2.2:
                break
            # Don't stop coasting before MIN_COAST_SECONDS even if velocity is low
            if elapsed < MIN_COAST_SECONDS and abs(traveled) < abs(distance) * 0.9:
                continue
            # After min coast, allow natural decay to stop us
            if elapsed >= MIN_COAST_SECONDS:
                break

    async def mouse_drag_scroll(
        self,
        locator: Locator,
        visibility_ratio: float = 0.9,
        speed: float | None = None,
    ) -> bool:
        """
        Simulates "Middle-Click & Drag" auto-scrolling (Press-Hold-Drag-Release).

        Uses a velocity-controlled approach where mouse offset is dynamically adjusted
        to achieve a target scroll speed in px/s. Implements Fitts's law deceleration
        for smooth, human-like stopping behavior.

        Args:
            locator: Playwright locator for the target element
            visibility_ratio: How much of the element should be visible (0.0-1.0)
            speed: Target scroll speed in pixels per second. If None, uses human-like
                   default of 300-500 px/s.

        Returns:
            True if scroll completed successfully
        """
        # Constants for velocity control and deceleration
        DECEL_START_RATIO = 0.25  # Start decelerating at 25% of distance
        MIN_OFFSET = 15  # Minimum offset above browser dead zone (~10-15px)
        COMPLETION_THRESHOLD = 30  # Release when within 30px
        APPROACH_THRESHOLD = 100  # Extra careful approach zone
        DEFAULT_SPEED_MIN = 300  # Human-like minimum speed (px/s)
        DEFAULT_SPEED_MAX = 500  # Human-like maximum speed (px/s)

        # Anti-detection constants
        OVERSHOOT_PROBABILITY = 0.10
        MICRO_BACKTRACK_PROBABILITY = 0.08
        OVERSHOOT_DISTANCE_MIN = 20
        OVERSHOOT_DISTANCE_MAX = 40
        RELEASE_OFFSET_MAX = 3

        target_y = await self._calculate_target(locator, visibility_ratio)
        if target_y is None:
            return True  # Already visible

        if self._first_scroll:
            await asyncio.sleep(random.uniform(1.0, 3.0))
            self._first_scroll = False

        # Determine target speed in px/s
        if speed is None:
            target_speed = random.uniform(DEFAULT_SPEED_MIN, DEFAULT_SPEED_MAX)
        else:
            target_speed = speed

        # Apply fatigue model to speed
        m = self._get_fatigue_multipliers()
        target_speed *= m["speed"]

        # Apply circadian rhythm to speed
        circ = self._circadian_multiplier()
        target_speed *= circ

        # 1. Setup anchor position
        anchor_x = self.cursor_x
        anchor_y = self.cursor_y

        initial_scroll_y = await self.page.evaluate("window.scrollY")
        total_distance = abs(target_y - initial_scroll_y)

        # 2. Engage: press middle button down at anchor
        await self.page.mouse.down(button="middle")
        await asyncio.sleep(random.uniform(0.1, 0.2))

        # 3. Jitter generators for human-like micro tremor
        micro_tremor = OUJitter(theta=12.0, sigma=0.3)
        drift_x_ou = OUJitter(theta=0.5, sigma=0.1)
        drift_y_ou = OUJitter(theta=0.5, sigma=0.03)

        # OU-based timing jitter for frame timing
        time_jitter = OUJitter(theta=5.0, sigma=0.8)

        prev_scroll_y = initial_scroll_y
        prev_time = time.perf_counter()
        stuck_counter = 0
        iteration = 0
        recalc_interval = random.randint(15, 25)

        LERP_ACCEL = 0.08  # Smooth ramp-up (hand inertia)
        LERP_DECEL = 0.15  # Smooth ramp-down

        current_offset = 0.0  # Current smoothed Y offset from anchor
        frame_time = 1.0 / 60.0  # 60Hz control loop
        measured_velocity = 0.0  # px per second (measured from actual scroll)

        # Warmup: skip offset estimation for the first N frames to let
        # the velocity EMA converge and avoid oscillation.
        WARMUP_FRAMES = 10

        # Track direction for overshoot prevention
        initial_direction = 1 if (target_y - initial_scroll_y) > 0 else -1
        crossed_target = False

        while True:
            # ── Measure current state (SINGLE evaluate to minimize latency) ──
            state = await self.page.evaluate(
                "() => [window.scrollY, document.documentElement"
                ".scrollHeight - window.innerHeight]"
            )
            current_y = state[0]
            max_scroll = state[1]

            # Periodically recalculate target
            iteration += 1
            if iteration % recalc_interval == 0:
                new_target = await self._calculate_target(
                    locator, visibility_ratio
                )
                if new_target is None:
                    break
                target_y = new_target
                recalc_interval = random.randint(15, 25)

            remaining = target_y - current_y
            remaining_abs = abs(remaining)
            direction = 1 if remaining > 0 else -1

            # ── Overshoot detection: check if we crossed the target ──
            if direction != initial_direction:
                crossed_target = True
                break

            # ── Measure actual scroll velocity (px/s) ──
            now = time.perf_counter()
            dt = now - prev_time
            prev_time = now

            scroll_delta = current_y - prev_scroll_y  # signed
            if dt > 0:
                instant_velocity = abs(scroll_delta) / dt  # px/s
                # EMA with higher weight on new sample during warmup
                if iteration <= WARMUP_FRAMES:
                    alpha = 0.5
                else:
                    alpha = 0.3
                measured_velocity = (
                    measured_velocity * (1 - alpha) + instant_velocity * alpha
                )
            prev_scroll_y = current_y

            # ── Exit conditions ──
            if remaining_abs < COMPLETION_THRESHOLD:
                break

            if remaining > 0 and current_y >= max_scroll - 2:
                break
            if remaining < 0 and current_y <= 2:
                break

            # Stuck detection
            if abs(scroll_delta) < 1:
                stuck_counter += 1
            else:
                stuck_counter = 0

            if stuck_counter > 30:
                break

            # ── Calculate desired speed with Fitts's law deceleration ──
            decel_start_distance = total_distance * DECEL_START_RATIO
            current_speed = target_speed

            if remaining_abs < APPROACH_THRESHOLD:
                ratio = remaining_abs / APPROACH_THRESHOLD
                current_speed = target_speed * math.pow(ratio, 0.25)
                current_speed = max(current_speed, 50)
            elif remaining_abs < decel_start_distance:
                ratio = remaining_abs / decel_start_distance
                current_speed = target_speed * (1 - math.pow(1 - ratio, 4))
                current_speed = max(current_speed, 80)

            # ── Calculate required offset to achieve desired speed ──
            # Use a fixed initial multiplier during warmup, then switch
            # to measured-feedback control once the EMA has converged.
            FIXED_MULTIPLIER = 0.05  # Conservative default (px offset per px/s)

            if iteration <= WARMUP_FRAMES or measured_velocity < 10:
                target_offset = current_speed * FIXED_MULTIPLIER + MIN_OFFSET
            else:
                effective_multiplier = (
                    abs(current_offset) / measured_velocity
                    if current_offset != 0
                    else FIXED_MULTIPLIER
                )
                target_offset = (
                    current_speed * effective_multiplier + MIN_OFFSET
                )

            # Clamp offset to reasonable range
            target_offset = min(target_offset, 80)
            target_offset = max(target_offset, MIN_OFFSET)

            # Apply direction
            target_offset_directed = target_offset * direction

            # Asymmetric lerp for smooth transitions
            if abs(target_offset_directed) < abs(current_offset):
                lerp = LERP_DECEL
            else:
                lerp = LERP_ACCEL

            current_offset += (target_offset_directed - current_offset) * lerp

            # ── Add human micro-movements ──
            tremor_x = micro_tremor.sample() * 0.5
            tremor_y = micro_tremor.sample()
            d_x = drift_x_ou.sample()
            d_y = drift_y_ou.sample()

            # Micro-backtrack probability (small reverse movement)
            backtrack_offset = 0.0
            if random.random() < MICRO_BACKTRACK_PROBABILITY:
                backtrack_offset = random.uniform(3, 8) * -direction

            move_x = anchor_x + d_x + tremor_x
            move_y = (
                anchor_y
                + current_offset
                + d_y
                + tremor_y
                + backtrack_offset
            )

            await self.page.mouse.move(move_x, move_y)

            # 60Hz frame timing with OU-based jitter
            ou_time = max(
                0.92, min(1.08, 1.0 + time_jitter.sample() * 0.01)
            )
            await asyncio.sleep(frame_time * ou_time)

        # Overshoot behavior - scroll past target then correct back
        overshoot_occurred = False
        if random.random() < OVERSHOOT_PROBABILITY and not crossed_target:
            overshoot_distance = random.uniform(
                OVERSHOOT_DISTANCE_MIN, OVERSHOOT_DISTANCE_MAX
            )
            overshoot_offset = overshoot_distance * initial_direction

            # Move past target (overshoot)
            overshoot_y = anchor_y + overshoot_offset + MIN_OFFSET
            await self.page.mouse.move(anchor_x, overshoot_y)
            await asyncio.sleep(random.uniform(0.1, 0.3))

            # Correct back toward target
            correction_y = anchor_y - (
                overshoot_distance * 0.3 * initial_direction
            )
            await self.page.mouse.move(anchor_x, correction_y)
            await asyncio.sleep(random.uniform(0.05, 0.15))

            overshoot_occurred = True

        # 4. Return cursor to anchor (stop scrolling) then release
        # Imprecise release position - add small random offset
        release_offset_x = random.uniform(-RELEASE_OFFSET_MAX, RELEASE_OFFSET_MAX)
        release_offset_y = random.uniform(-RELEASE_OFFSET_MAX, RELEASE_OFFSET_MAX)
        await self.page.mouse.move(
            anchor_x + release_offset_x, anchor_y + release_offset_y
        )
        await asyncio.sleep(random.uniform(0.08, 0.15))

        await self.page.mouse.up(button="middle")
        await asyncio.sleep(random.uniform(0.1, 0.2))

        return True

    async def scroll_chat_history(
        self, messages_to_load: int = 10, selector: str = ".message"
    ) -> int:
        """Scroll up in a chat container."""
        initial = len(await self.page.query_selector_all(selector))
        while len(await self.page.query_selector_all(selector)) < (
            initial + messages_to_load
        ):
            self._tick_fatigue()
            event = self.generate_event()
            event = ScrollEvent(
                distance=-abs(event.distance) * 0.67,  # smaller, upward
                duration=event.duration,
                pause=event.pause,
                direction=-1,
            )
            await self.execute_smooth_scroll(event)
            await asyncio.sleep(0.3)
        return len(await self.page.query_selector_all(selector))

    # ── Private helpers ──────────────────────────────────────────────

    async def _direction_toward(self, locator: Locator) -> int:
        """Use getBoundingClientRect to determine scroll direction.

        Returns 1 (down) if element is below viewport center, -1 (up)
        if above. Falls back to scrolling down on errors.
        """
        try:
            vh = self._viewport_height
            # Get element's position relative to viewport
            box = await locator.bounding_box()
            if not box:
                return 1
            # Element center relative to viewport
            elem_center_y = box["y"] + box["height"] / 2
            # If element center is below viewport midpoint, scroll down
            return 1 if elem_center_y > vh / 2 else -1
        except (OSError, Exception):
            return 1

    def _circadian_multiplier(self) -> float:
        """Time-of-day speed multiplier using smooth cosine interpolation.

        Uses cosine curve instead of hard step boundaries to avoid
        detectable discontinuities at hour transitions.
        Peak alertness at 14:00 (2 PM), trough at 04:00 (4 AM).
        """
        if self._timezone_id:
            hour = _calculate_browser_hour(self._timezone_id)
        else:
            hour = datetime.now().hour

        # Cosine curve: peak at 14h, trough at 04h, range [0.82, 1.10]
        # 0.96 + 0.14 * cos((hour - 14) * pi / 12)
        # At hour=14: 0.96 + 0.14 * cos(0) = 1.10
        # At hour=04: 0.96 + 0.14 * cos(pi) = 0.82
        # At hour=10: 0.96 + 0.14 * cos(-pi/4) ≈ 1.06
        # At hour=22: 0.96 + 0.14 * cos(pi/2) = 0.96
        return 0.96 + 0.14 * math.cos((hour - 14) * math.pi / 12)
