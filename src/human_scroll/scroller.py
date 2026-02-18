"""HumanScroller — the main scroll engine.

Implements §5 (event generation, smooth execution, scroll loops),
§6 (infinite scroll, long articles, chat history),
§7 (humanization: overshoot, micro-backtrack, fatigue, circadian, reading time).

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

from .content import ContentDeduplicator, estimate_reading_time
from .fatigue import FatigueModel
from .jitter import OUJitter
from .models import ScrollConfig, ScrollEvent
from .trajectory import min_jerk_vel, speed_multiplier

if TYPE_CHECKING:
    from patchright.async_api import Locator, Page


def _calculate_hour_offset(timezone_id: str) -> int:
    """Calculate hour offset between a timezone and the local server time.
    
    Args:
        timezone_id: IANA timezone ID (e.g., 'America/New_York', 'Europe/London')
    
    Returns:
        Hour offset: browser_hour - server_hour
    """
    now = datetime.now(timezone.utc)
    browser_tz = ZoneInfo(timezone_id)
    server_tz = datetime.now().astimezone().tzinfo
    
    browser_hour = now.astimezone(browser_tz).hour
    server_hour = now.astimezone(server_tz).hour
    
    return browser_hour - server_hour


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
        self._fatigue = FatigueModel(self.config.fatigue_decay_rate) if self.config.enable_fatigue else None
        self._first_scroll = True  # Track for orientation delay (§11.1)
        
        # Calculate hour offset from timezone_id
        self._proxy_hour_offset: int = _calculate_hour_offset(timezone_id) if timezone_id else 0
        
        # Set cursor position: use provided values or random 25-75% of viewport
        vp = page.viewport_size
        if vp is None:
            raise ValueError("Page viewport_size is not set. Create the page with a viewport.")
        
        self._viewport_width: float = vp['width']
        self._viewport_height: float = vp['height']
            
        # Set cursor position
        self.cursor_x = cursor_x if cursor_x is not None else random.uniform(
            self._viewport_width * 0.25, 
            self._viewport_width * 0.75
        )
        self.cursor_y = cursor_y if cursor_y is not None else random.uniform(
            self._viewport_height * 0.25, 
            self._viewport_height * 0.75
        )

    async def _nudge_cursor(self, dx: float, dy: float):
        """Nudges the actual cursor position for cross-modal drift (Section 11.4)"""
        self.cursor_x += dx
        self.cursor_y += dy
        try:
            await self.page.mouse.move(self.cursor_x, self.cursor_y)
        except:
            pass

    def set_cursor_position(self, x: float, y: float):
        """Syncs the internal cursor state for cross-modal drift (§11.4)"""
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
            target = (current + box['y']) - (vh * pref)
            
            # Check if already visible (using capped effective height)
            effective_height = min(box['height'], vh)
            visible_h = min(box['y'] + box['height'], vh) - max(box['y'], 0)
            actual_ratio = visible_h / effective_height if effective_height > 0 else 0
            
            if (actual_ratio >= ratio 
                and (0 <= box['y'] <= vh - (effective_height * 0.1))
            ):
                return None
                
            max_scroll = await self.page.evaluate("document.documentElement.scrollHeight - window.innerHeight")
            return max(0, min(target, max_scroll))
        except:
            return None

    # ── Event generation (§5.2) ──────────────────────────────────────

    def generate_event(
        self,
        override_distance: float | None = None,
        direction: int = 1,
        context: str | None = None,
        speed_factor: float = 1.0,
    ) -> ScrollEvent:
        speed_range = (self.config.speed_min, self.config.speed_max)
        pause_scale = self.config.pause_scale

        # Distance: Gaussian with floor and ceiling (§8)
        if override_distance is not None:
            distance = abs(override_distance)
        else:
            distance = max(
                self.config.distance_min,
                min(
                    self.config.distance_max,
                    random.gauss(self.config.distance_mean, self.config.distance_std),
                )
            )

        # Duration from speed
        speed = random.uniform(*speed_range) * speed_factor
        duration = distance / speed

        # Pause: Multi-modal distribution (§7)
        # Probability-based pause selection replaces single Weibull for higher entropy
        r = random.random()
        if r < 0.40:    # Motor prep
            pause = random.uniform(0.2, 0.4)
        elif r < 0.75:  # Visual scan
            pause = random.uniform(0.4, 0.8)
        elif r < 0.95:  # Reading
            pause = random.uniform(1.0, 2.0)
        else:           # Deep consideration
            pause = random.uniform(2.0, self.config.pause_max)

        # Baseline Weibull variability still applies to keep shape
        pause *= random.weibullvariate(1.0, self.config.pause_shape)
        pause = min(pause, self.config.pause_max)

        # Context modifiers (§2)
        if context == "reading":
            pause *= random.uniform(2.0, 4.0)
        elif context == "scanning":
            duration *= 0.8
            # Scanner: short fixations <300ms (§2)
            pause = random.uniform(0.1, 0.3)
        elif context == "hesitating":
            # Micro-movements, high variability, short erratic scrolls
            distance *= random.uniform(0.1, 0.3)
            duration *= 1.5
            pause *= random.uniform(1.5, 2.5)

        # Fatigue modifiers
        if self._fatigue and self.config.enable_fatigue:
            m = self._fatigue.current_multipliers()
            speed *= m["speed"]
            duration = distance / speed
            pause *= m["pause"]

        # Circadian
        circ = self._circadian_multiplier()
        duration /= circ
        pause /= circ

        return ScrollEvent(distance * direction, duration, pause, direction)

    # ── Smooth scroll execution (§5.3) ───────────────────────────────

    async def execute_smooth_scroll(self, event: ScrollEvent) -> None:
        """60Hz frame-based execution with minimum-jerk velocity + OU jitter."""
        duration = event.duration
        total_distance = event.distance * event.direction
        steps = max(10, int(duration * self.config.frame_rate))
        base_frame_time = 1.0 / self.config.frame_rate

        # Variability/Fatigue multiplier from model
        fatigue_multipliers = self._fatigue.current_multipliers() if self._fatigue else {"variability": 1.0}
        v_mult = fatigue_multipliers.get("variability", 1.0)

        # OU jitter instances for correlated noise (§3.2)
        # Scale volatility with fatigue variability multiplier
        dist_jitter = OUJitter(theta=5.0, sigma=1.5 * v_mult)
        time_jitter = OUJitter(theta=5.0, sigma=0.8 * v_mult)
        x_drift = OUJitter(theta=5.0, sigma=1.0 * v_mult)
        cursor_drift = OUJitter(theta=3.0, sigma=2.0)  # For mouse.move drift

        start_time = time.perf_counter()
        step_dist = 0.0  # Initialize for micro-correction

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

            # Sub-pixel jitter for detection resistance (§7)
            subpixel = random.uniform(-self.config.micro_jitter_pixels, self.config.micro_jitter_pixels)
            await self.page.mouse.wheel(jitter_x, step_dist + subpixel)

            # Cursor drift during scroll (§11.4)
            # Inject small x-axis `mouse.move` with OU-correlated offset (5-10% frames)
            # Non-blocking: use create_task to avoid delaying the main scroll loop
            if random.random() < 0.08:
                dx = cursor_drift.sample()
                dy = cursor_drift.sample() * 0.5
                asyncio.create_task(self._nudge_cursor(dx, dy)) 

            # 60Hz timing with OU-correlated jitter
            ou_time = max(0.92, min(1.08, 1.0 + time_jitter.sample() * 0.01))
            await asyncio.sleep(base_frame_time * ou_time)

        # 10% chance of micro-correction (§7)
        if random.random() < 0.10:
            correction = -step_dist * 0.3  # Reverse 30% of last step
            await self.page.mouse.wheel(0, correction)

        # Post-scroll pause
        await asyncio.sleep(event.pause * random.uniform(0.92, 1.08))

    # ── Overshoot & correction (§7) ──────────────────────────────────

    async def _execute_with_overshoot(self, event: ScrollEvent) -> None:
        """8-12% chance of overshooting, then partial correction."""
        if random.random() > self.config.overshoot_probability:
            await self.execute_smooth_scroll(event)
            return

        # Overshoot: faster, longer
        overshoot = ScrollEvent(
            distance=event.distance * random.uniform(1.2, 1.4),
            duration=event.duration * 0.85,
            pause=random.uniform(0.3, 0.6),
        )
        await self.execute_smooth_scroll(overshoot)

        # Non-deterministic correction 50-70%
        ratio = random.uniform(0.5, 0.7)
        correction = ScrollEvent(
            distance=-overshoot.distance * ratio,
            duration=event.duration * random.uniform(0.3, 0.5),
            pause=event.pause * random.uniform(0.5, 0.8),
        )
        await self.execute_smooth_scroll(correction)

    # ── Public scroll methods ────────────────────────────────────────

    async def scroll(self, distance: float = 1000, context: str | None = None) -> float:
        """Scroll a fixed distance down (§5.4)."""
        # First-scroll orientation delay (§11.1)
        if self._first_scroll:
            await asyncio.sleep(random.uniform(1.0, 3.0))
            self._first_scroll = False

        scrolled = 0.0
        while scrolled < distance:
            remaining = distance - scrolled
            event = self.generate_event(context=context)

            # Clamp final event proportionally
            if abs(event.distance) > remaining:
                ratio = remaining / abs(event.distance)
                event = ScrollEvent(
                    distance=remaining * event.direction,
                    duration=event.duration * ratio,
                    pause=event.pause,
                    direction=event.direction,
                )

            # Micro-backtrack chance (§7, config.reverse_adjust_probability)
            if random.random() < self.config.reverse_adjust_probability and scrolled > 0:
                back = ScrollEvent(-50 * random.uniform(0.8, 1.2), 0.5, 0.3, -1)
                await self.execute_smooth_scroll(back)
                await asyncio.sleep(random.uniform(0.5, 1.0))

            await self._execute_with_overshoot(event)
            scrolled += abs(event.distance)
            self._scroll_count += 1

        return scrolled

    async def scroll_to_element(self, locator: Locator, visibility_ratio: float = 0.9) -> bool:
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
            if scroll_count >= 2 and abs(current_real_y - last_real_y) < 1 and abs(total_distance) > 10:
                target_y = await self._calculate_target(locator, visibility_ratio)
                if target_y is None: return True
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
                        self.config.distance_mean, 
                        self.config.distance_std
                    )
                )
            )
            chunk_size = min(chunk_size, abs(remaining) * 1.2)
            
            direction = 1 if remaining > 0 else -1
            chunk_dist = chunk_size * direction
            
            if random.random() < self.config.overshoot_probability and abs(remaining) > 300:
                overshoot = ScrollEvent(chunk_dist * random.uniform(1.15, 1.35), 0, 0, direction)
                os_dur = abs(overshoot.distance) / random.uniform(self.config.speed_min, self.config.speed_max)
                overshoot = ScrollEvent(overshoot.distance, os_dur, 0.5, direction)
                await self.execute_smooth_scroll(overshoot)
                
                await asyncio.sleep(random.uniform(0.2, 0.5))
                correction_dist = -(overshoot.distance - chunk_dist)
                correction = ScrollEvent(correction_dist, abs(correction_dist)/400, 0.3, -direction)
                await self.execute_smooth_scroll(correction)
            else:
                # Normal chunk
                dur = abs(chunk_dist) / random.uniform(self.config.speed_min, self.config.speed_max)
                pause = self.config.pause_scale
                event = ScrollEvent(chunk_dist, dur, pause, direction)
                await self.execute_smooth_scroll(event)
            
            scroll_count += 1
            await asyncio.sleep(random.weibullvariate(0.6, 1.8))
        
        # Final fine-tune
        current = await self.page.evaluate("window.scrollY")
        final_correction = target_y - current
        if abs(final_correction) > 20:
             event = ScrollEvent(final_correction, abs(final_correction)/200, 0.2, 1 if final_correction > 0 else -1)
             await self.execute_smooth_scroll(event)

        return True

    async def scroll_to(self, locator: Locator, max_attempts: int = 50) -> bool:
        """Scroll until a locator is visible in the viewport (§5.4 direction-aware)."""
        for _ in range(max_attempts):
            # Use advanced visibility check
            target = await self._calculate_target(locator, 0.9)
            if target is None:
                return True

            direction = await self._direction_toward(locator)
            event = self.generate_event(
                direction=direction, 
                context="scanning",
                override_distance=self.config.distance_mean * 1.5
            )
            await self.execute_smooth_scroll(event)
            await asyncio.sleep(0.1)

        return False

    async def scroll_to_bottom(self) -> None:
        """Read-scroll-read to the bottom of the page (§5.4)."""
        # First-scroll orientation delay (§11.1)
        if self._first_scroll:
            await asyncio.sleep(random.uniform(1.0, 3.0))
            self._first_scroll = False

        while True:
            vp_height = self._viewport_height
            current = await self.page.evaluate("window.scrollY")
            total = await self.page.evaluate("document.body.scrollHeight")

            if current + vp_height >= total:
                break

            # Content-aware feature detection (§6, §12)
            features = await self.page.evaluate("""() => {
                const scrollY = window.scrollY;
                const vh = window.innerHeight;
                return Array.from(document.querySelectorAll('p, h1, h2, h3, img'))
                    .filter(el => {
                        const top = el.offsetTop;
                        return top > scrollY && top < scrollY + vh;
                    })
                    .map(el => el.tagName.toLowerCase());
            }""")
            
            # Reading pause based on content complexity
            visible_text = await self.page.evaluate("() => document.body.innerText.substring(0, 4000)")
            estimated_time = estimate_reading_time(visible_text, vp_height)
            
            # Contextual pause bonuses (§6)
            if 'h1' in features or 'h2' in features:
                estimated_time += random.uniform(1.0, 2.0)
            if 'img' in features:
                estimated_time += random.uniform(1.0, 3.0)
            
            await asyncio.sleep(estimated_time)

            # Micro-backtrack chance (§7)
            if random.random() < self.config.reverse_adjust_probability:
                await self.execute_smooth_scroll(ScrollEvent(-50, 0.5, 0.3, -1))
                await asyncio.sleep(random.uniform(0.5, 1.0))

            # Calculate position for U-shaped speed curve
            position_pct = current / total if total > 0 else 0.5
            speed_mod = speed_multiplier(position_pct)

            # Scroll ~70-90% viewport
            dist = vp_height * random.uniform(0.7, 0.9)
            
            # Generate event with position-based speed modifier
            event = self.generate_event(
                override_distance=dist, 
                direction=1, 
                speed_factor=speed_mod
            )
            # Clean up event duration/pause manually if needed, or trust generate_event
            # generate_event handles duration based on speed.
            # We might want to override pause for reading flow? 
            # generate_event uses Weibull pause. Reading pause is handled above via sleep.
            # The event pause is "post-scroll" pause which is short.
            
            await self.execute_smooth_scroll(event)

    async def scroll_until_end(self, stability_checks: int = 3, max_scrolls: int = 500) -> dict:
        """Infinite-scroll until no new content loads (§6)."""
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
                event = self.generate_event(override_distance=300, context="scanning")
                await self.execute_smooth_scroll(event)
                total_scrolled += event.distance
                scroll_count += 1

            await asyncio.sleep(0.3)
            
            # content stability checks
            height = await self.page.evaluate("document.body.scrollHeight")
            
            # Check current content hash (bottom of page)
            bottom_text = await self.page.evaluate("document.body.innerText.slice(-2000)")
            content_hash = str(hash(bottom_text))
            
            if height == last_height or deduplicator.is_duplicate_cycle(content_hash):
                stable_count += 1
            else:
                stable_count = 0
                last_height = height

        return {
            "completed": stable_count >= stability_checks,
            "total_scrolled": total_scrolled,
            "scroll_count": scroll_count,
        }

    async def mouse_trackpad(self, direction: str = "down"):
        """
        Simulates a high-fidelity trackpad/touch flick with kinetic inertia.
        Uses Neuroscientifically accurate Minimum Jerk Model for the surge.
        """
        distance = max(self.config.distance_min, random.gauss(self.config.distance_mean, self.config.distance_std)) * random.uniform(1.2, 1.8)
        if direction == "up":
            distance = -distance
            
        if abs(distance) < 5: return
        
        if self._first_scroll:
            await asyncio.sleep(random.uniform(1.0, 3.0))
            self._first_scroll = False
        
        friction = random.uniform(*self.config.kinetic_friction_range)
        acceleration = random.uniform(*self.config.trackpad_accel_range)
        
        # High-frequency OU jitters for trackpad feel with hand dominance
        v_jitter = OUJitter(theta=10.0, sigma=40.0 * self.config.timing_jitter, hand_dominance=self.config.hand_dominance * 3.0)
        sway_jitter = OUJitter(theta=3.0, sigma=4.0, hand_dominance=self.config.hand_dominance * 0.3)
        cursor_nudge = OUJitter(theta=1.0, sigma=1.2)
        
        # Determine speed multiplier based on fatigue/circadian
        speed_factor = 1.0
        if self._fatigue and self.config.enable_fatigue:
            speed_factor *= self._fatigue.current_multipliers().get("speed", 1.0)
        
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
                asyncio.create_task(self._nudge_cursor(cursor_nudge.sample(), cursor_nudge.sample()))
                
            await asyncio.sleep(frame_time * random.uniform(0.95, 1.05))
            
        # Phase 2: Fluid Coasting (Inertial Decay)
        while abs(velocity) > 12:
            now = time.perf_counter()
            dt = now - last_tick
            last_tick = now
            
            velocity *= math.pow(friction, dt * 60)
            
            rem_ratio = abs(traveled) / abs(distance)
            if rem_ratio > 0.95:
                velocity *= (1.0 - (rem_ratio - 0.95) * 4.0)
            
            sway = sway_jitter.sample() * math.sqrt(dt)
            step = velocity * dt
            traveled += step
            
            await self.page.mouse.wheel(sway, step)
            
            if random.random() < 0.05:
                asyncio.create_task(self._nudge_cursor(cursor_nudge.sample() * 0.5, cursor_nudge.sample() * 0.5))
            
            await asyncio.sleep(frame_time * random.uniform(0.98, 1.02))
            
            if (time.perf_counter() - start_time) > 4.0 or abs(traveled) > abs(distance) * 2.2:
                break

    async def mouse_drag_scroll(
        self, 
        locator: Locator, 
        visibility_ratio: float = 0.9,
        speed: float | None = None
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
        OVERSHOOT_PROBABILITY = 0.10  # 10% chance of scrolling past target
        MICRO_BACKTRACK_PROBABILITY = 0.08  # 8% chance of small reverse movement
        OVERSHOOT_DISTANCE_MIN = 20  # px - minimum overshoot distance
        OVERSHOOT_DISTANCE_MAX = 40  # px - maximum overshoot distance
        RELEASE_OFFSET_MAX = 3  # px - maximum imprecise release offset
        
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
        
        # P1: Apply fatigue model to speed
        if self._fatigue and self.config.enable_fatigue:
            m = self._fatigue.current_multipliers()
            target_speed *= m["speed"]
        
        # P1: Apply circadian rhythm to speed
        circ = self._circadian_multiplier()
        target_speed *= circ
        
        # 1. Setup anchor position
        anchor_x = self.cursor_x
        anchor_y = self.cursor_y
        
        initial_scroll_y = await self.page.evaluate("window.scrollY")
        total_distance = abs(target_y - initial_scroll_y)
        print(f"[drag_scroll] START  anchor=({anchor_x:.1f}, {anchor_y:.1f})  scrollY={initial_scroll_y:.0f}  target_y={target_y:.0f}  distance={total_distance:.0f}px  speed={target_speed:.0f}px/s", flush=True)
        
        # 2. Engage: press middle button down at anchor
        await self.page.mouse.down(button="middle")
        await asyncio.sleep(random.uniform(0.1, 0.2))
        
        # 3. Jitter generators for human-like micro tremor
        micro_tremor = OUJitter(theta=12.0, sigma=0.3)
        drift_x_ou = OUJitter(theta=0.5, sigma=0.1)
        drift_y_ou = OUJitter(theta=0.5, sigma=0.03)
        
        # P0: OU-based timing jitter for frame timing
        time_jitter = OUJitter(theta=5.0, sigma=0.8)
        
        prev_scroll_y = initial_scroll_y
        prev_time = time.perf_counter()
        stuck_counter = 0
        iteration = 0
        recalc_interval = random.randint(15, 25)
        
        LERP_ACCEL = 0.08   # Smooth ramp-up (hand inertia)
        LERP_DECEL = 0.15   # Smooth ramp-down
        
        current_offset = 0.0  # Current smoothed Y offset from anchor
        frame_time = 1.0 / 60.0  # 60Hz control loop
        measured_velocity = 0.0  # px per second (measured from actual scroll)
        
        # Track direction for overshoot prevention
        initial_direction = 1 if (target_y - initial_scroll_y) > 0 else -1
        crossed_target = False
        
        while True:
            # ── Measure current state (SINGLE evaluate to minimize latency) ──
            state = await self.page.evaluate(
                "() => [window.scrollY, document.documentElement.scrollHeight - window.innerHeight]"
            )
            current_y = state[0]
            max_scroll = state[1]
            
            # Periodically recalculate target
            iteration += 1
            if iteration % recalc_interval == 0:
                new_target = await self._calculate_target(locator, visibility_ratio)
                if new_target is None:
                    print(f"[drag_scroll] #{iteration}  target now visible — stopping", flush=True)
                    break
                target_y = new_target
                recalc_interval = random.randint(15, 25)
            
            remaining = target_y - current_y
            remaining_abs = abs(remaining)
            direction = 1 if remaining > 0 else -1
            
            # ── Overshoot detection: check if we crossed the target ──
            if direction != initial_direction:
                crossed_target = True
                print(f"[drag_scroll] #{iteration}  CROSSED TARGET — stopping immediately", flush=True)
                break
            
            # ── Measure actual scroll velocity (px/s) ──
            now = time.perf_counter()
            dt = now - prev_time
            prev_time = now
            
            scroll_delta = current_y - prev_scroll_y  # signed
            if dt > 0:
                instant_velocity = abs(scroll_delta) / dt  # px/s
                measured_velocity = measured_velocity * 0.7 + instant_velocity * 0.3  # smoothed
            prev_scroll_y = current_y
            
            # ── Exit conditions ──
            if remaining_abs < COMPLETION_THRESHOLD:
                print(f"[drag_scroll] #{iteration}  DONE — remaining={remaining:.0f}px  vel={measured_velocity:.0f}px/s", flush=True)
                break
            
            if remaining > 0 and current_y >= max_scroll - 2:
                print(f"[drag_scroll] #{iteration}  HIT BOTTOM — scrollY={current_y:.0f}  max={max_scroll:.0f}", flush=True)
                break
            if remaining < 0 and current_y <= 2:
                print(f"[drag_scroll] #{iteration}  HIT TOP — scrollY={current_y:.0f}", flush=True)
                break
            
            # Stuck detection
            if abs(scroll_delta) < 1:
                stuck_counter += 1
            else:
                stuck_counter = 0
            
            if stuck_counter > 30:
                print(f"[drag_scroll] #{iteration}  STUCK — no movement for {stuck_counter} iters", flush=True)
                break
            
            # ── Calculate desired speed with Fitts's law deceleration ──
            decel_start_distance = total_distance * DECEL_START_RATIO
            current_speed = target_speed
            
            if remaining_abs < APPROACH_THRESHOLD:
                # Final approach: extra careful slowdown
                # Minimum-jerk inspired: velocity scales with (d/D)^0.25
                ratio = remaining_abs / APPROACH_THRESHOLD
                current_speed = target_speed * math.pow(ratio, 0.25)
                current_speed = max(current_speed, 50)  # Minimum 50 px/s
            elif remaining_abs < decel_start_distance:
                # Deceleration zone: smooth velocity reduction
                ratio = remaining_abs / decel_start_distance
                # Minimum-jerk velocity profile: v = v_max * (1 - (1-ratio)^4)
                current_speed = target_speed * (1 - math.pow(1 - ratio, 4))
                current_speed = max(current_speed, 80)  # Minimum 80 px/s
            
            # ── Calculate required offset to achieve desired speed ──
            # Browser: scroll_speed = mouse_offset * browser_multiplier
            # We measure actual velocity and adjust offset accordingly
            if measured_velocity > 10:
                # Estimate browser multiplier from observed behavior
                # offset / measured_velocity gives us the effective multiplier
                effective_multiplier = abs(current_offset) / measured_velocity if current_offset != 0 else 0.05
                # Calculate offset needed for desired speed
                target_offset = (current_speed * effective_multiplier) + MIN_OFFSET
            else:
                # Starting phase: use default offset
                target_offset = MIN_OFFSET + 20
            
            # Clamp offset to reasonable range
            target_offset = min(target_offset, 80)  # Max 80px offset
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
            # P2: Continuous micro-tremor (always applied, not just 20%)
            tremor_x = micro_tremor.sample() * 0.5
            tremor_y = micro_tremor.sample()
            d_x = drift_x_ou.sample()
            d_y = drift_y_ou.sample()
            
            # P1: Micro-backtrack probability (small reverse movement)
            backtrack_offset = 0.0
            if random.random() < MICRO_BACKTRACK_PROBABILITY:
                backtrack_offset = random.uniform(3, 8) * -direction  # Small reverse movement
            
            move_x = anchor_x + d_x + tremor_x
            move_y = anchor_y + current_offset + d_y + tremor_y + backtrack_offset
            
            print(f"[drag_scroll] #{iteration}  scrollY={current_y:.0f}  remaining={remaining:.0f}  vel={measured_velocity:.0f}px/s  target_vel={current_speed:.0f}px/s  offset={current_offset:.1f}", flush=True)
            
            await self.page.mouse.move(move_x, move_y)
            
            # P0: 60Hz frame timing with OU-based jitter
            ou_time = max(0.92, min(1.08, 1.0 + time_jitter.sample() * 0.01))
            await asyncio.sleep(frame_time * ou_time)
        
        # P0: Overshoot behavior - scroll past target then correct back
        overshoot_occurred = False
        if random.random() < OVERSHOOT_PROBABILITY and not crossed_target:
            overshoot_distance = random.uniform(OVERSHOOT_DISTANCE_MIN, OVERSHOOT_DISTANCE_MAX)
            overshoot_offset = overshoot_distance * initial_direction
            
            print(f"[drag_scroll] OVERSHOOT  distance={overshoot_distance:.0f}px  direction={initial_direction}", flush=True)
            
            # Move past target (overshoot)
            overshoot_y = anchor_y + overshoot_offset + MIN_OFFSET
            await self.page.mouse.move(anchor_x, overshoot_y)
            await asyncio.sleep(random.uniform(0.1, 0.3))
            
            # Correct back toward target
            correction_y = anchor_y - (overshoot_distance * 0.3 * initial_direction)
            await self.page.mouse.move(anchor_x, correction_y)
            await asyncio.sleep(random.uniform(0.05, 0.15))
            
            overshoot_occurred = True
        
        # 4. Return cursor to anchor (stop scrolling) then release
        # P2: Imprecise release position - add small random offset
        release_offset_x = random.uniform(-RELEASE_OFFSET_MAX, RELEASE_OFFSET_MAX)
        release_offset_y = random.uniform(-RELEASE_OFFSET_MAX, RELEASE_OFFSET_MAX)
        await self.page.mouse.move(anchor_x + release_offset_x, anchor_y + release_offset_y)
        await asyncio.sleep(random.uniform(0.08, 0.15))
        
        final_y = await self.page.evaluate("window.scrollY")
        print(f"[drag_scroll] END  scrollY={final_y:.0f}  target_y={target_y:.0f}  delta={final_y - target_y:.0f}px  overshoot={overshoot_occurred}", flush=True)
        
        await self.page.mouse.up(button="middle")
        await asyncio.sleep(random.uniform(0.1, 0.2))
        
        return True

    async def scroll_chat_history(self, messages_to_load: int = 10, selector: str = ".message") -> int:
        """Scroll up in a chat container (§6 chat history)."""
        initial = len(await self.page.query_selector_all(selector))
        while len(await self.page.query_selector_all(selector)) < initial + messages_to_load:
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
        """Use getBoundingClientRect to determine scroll direction."""
        try:
            top = await locator.evaluate("el => el.getBoundingClientRect().top")
            return 1 if top > 0 else -1
        except Exception:
            return 1

    def _circadian_multiplier(self) -> float:
        """Time-of-day speed multiplier (§7). Uses proxy time if available."""
        hour = (datetime.now().hour + self._proxy_hour_offset) % 24
        if 6 <= hour < 10:
            return 0.9
        if 10 <= hour < 18:
            return 1.0
        if 18 <= hour < 22:
            return 1.1
        return 0.85  # late night
