"""HumanScroller — the main scroll engine.

Implements event generation, smooth execution, scroll loops,
infinite scroll, long articles, chat history,
and humanization: overshoot, micro-backtrack, fatigue, circadian, reading time.

Usage:
    scroller = HumanScroller(page)
    await scroller.scroll(distance=1000)
    await scroller.scroll_to_element(page.locator("h2:text('Conclusion')"))
    await scroller.scroll_until_end()
"""

from __future__ import annotations

import asyncio
import math
import random
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Callable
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
    """Human-like scroller using CDP wheel events for real smooth scroll.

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
        self._cdp_session = None  # Lazy CDP session for scroll gesture

        # Store timezone_id for on-demand hour lookup (avoids DST offset bug)
        self._timezone_id = timezone_id

        # Set cursor position: use provided values or random 25-75% of viewport
        viewport_size = page.viewport_size
        if viewport_size is None:
            raise ValueError(
                "Page viewport_size is not set. Create the page with a viewport."
            )

        self._viewport_width: float = viewport_size["width"]
        self._viewport_height: float = viewport_size["height"]

        # Set cursor position
        self.cursor_x = cursor_x if cursor_x is not None else random.uniform(
            self._viewport_width * 0.25,
            self._viewport_width * 0.75,
        )
        self.cursor_y = cursor_y if cursor_y is not None else random.uniform(
            self._viewport_height * 0.25,
            self._viewport_height * 0.75,
        )

        # Device persona: lazily detected on first use (needs browser JS context)
        self._persona: dict | None = None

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

    async def _cdp_scroll(self, delta_x: float, delta_y: float) -> None:
        """Fire ONE NOTCH mouse wheel & scroll event via CDP.
        This is a temp usage method as the aim is to fire only scroll event 
        but this fires both wheel and scroll severally.

        Input.synthesizeScrollGesture produces the browser's native scroll:
        wheel event + scrollstart + smooth scroll animation + scrollend — exactly like
        a real physical mouse wheel with a caveat.

        It emit several wheel event along side the several expected scroll event.
        This is the closest to real laptop trackpad.
        From testing: An external mouse 1 notch produce 100px
        I.E: e.deltaY=174.99999217689071 which is 100px <== This is a the expected value from a real external mouse
        """
        if self._cdp_session is None:
            self._cdp_session = await self.page.context.new_cdp_session(self.page)

        # https://chromedevtools.github.io/devtools-protocol/tot/Input/#method-synthesizeScrollGesture
        # This is an experimential feature which might be unsupported in the nearest future
        await self._cdp_session.send("Input.synthesizeScrollGesture", {
            "x": int(self.cursor_x), # X coordinate of the start of the gesture in CSS pixels.
            # "x": int(100), # TODO: REMOVE THIS AND USE THE REAL
            "y": int(self.cursor_y),        # Y coordinate of the start of the gesture in CSS pixels.
            "xDistance": int(delta_x),      # Jitter left or right
            "yDistance": -(int(delta_y)),   # <=== The distance to scroll along the Y axis (positive to scroll up).
            "gestureSourceType": "mouse"    # "mouse" or "touch". Optional but i'm trying to be explicit.
        })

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
        """Calculate scroll target so element lands at 20-80% of viewport height.

        Returns None only if element is already within 20-80% of viewport
        AND visible at the required ratio. Returns a scroll target otherwise.
        """
        try:
            box = await locator.bounding_box()
            if not box:
                return None

            viewport_height = self._viewport_height
            current = await self.page.evaluate("window.scrollY")

            # Random position between 20-80% of viewport height
            pref = random.uniform(0.20, 0.80)
            target = (current + box["y"]) - (viewport_height * pref)

            # Check if element is already within 20-80% of viewport
            effective_height = min(box["height"], viewport_height)
            visible_h = min(box["y"] + box["height"], viewport_height) - max(box["y"], 0)
            actual_ratio = visible_h / effective_height if effective_height > 0 else 0

            # Only return None (already positioned) if:
            # 1. Element is visible at required ratio
            # 2. Element's top is between 20-80% of viewport
            element_top_pct = box["y"] / viewport_height if viewport_height > 0 else 0
            if actual_ratio >= ratio and 0.20 <= element_top_pct <= 0.80:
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

        # Pause: Single unimodal Gamma distribution
        pause = random.gammavariate(2.5, 0.3)
        pause = min(pause, self.config.pause_max)

        # Engagement-based context scaling (continuous, no hard boundaries)
        # Higher engagement = longer pause, slower speed, SMALLER distance
        # (reading = small careful scrolls; scrolling = large fast chunks)
        engagement = self._engagement_for_context(context)
        pause *= engagement
        speed *= (0.7 + 0.3 * engagement)

        # Only scale distance when not overridden (caller handles distance)
        # Distance is INVERSE to engagement: SCROLLING gets largest, SKIMMING smallest
        if override_distance is None:
            distance *= (1.5 - engagement)
        duration = distance / speed

        # Fatigue modifiers (read only — tick happens in the caller)
        fatigue_multipliers = self._get_fatigue_multipliers()
        speed *= fatigue_multipliers["speed"]
        duration = distance / speed
        pause *= fatigue_multipliers["pause"]

        # Circadian
        circadian_multiplier = self._circadian_multiplier()
        duration /= circadian_multiplier
        pause /= circadian_multiplier

        return ScrollEvent(distance * direction, duration, pause, direction)

    def _engagement_for_context(self, context: ScrollContext | None) -> float:
        """Map ScrollContext to continuous engagement level (0.0-1.3)."""
        if context is None:
            return 1.0
        return {
            ScrollContext.READING: 1.0,
            ScrollContext.SCANNING: 0.4,
            ScrollContext.SKIMMING: 0.1,
            ScrollContext.SCROLLING: 0.0,
        }.get(context, 1.0)

    # ── Smooth scroll execution ────────────────────────────────────

    async def _execute_movement(self, event: ScrollEvent) -> float:
        """Burst-pattern notch scroll — matches real mouse wheel behavior.

        Real mouse wheels produce exactly 100px per notch (deltaY=100).
        The browser's built-in smooth scroll handles the acceleration curve
        (12 frames: ramp up → peak → decelerate). We just send the right
        deltaY and let the browser do the work.

        Humans scroll in bursts: rapid flicks of 1-5 notches, pause to
        process, then flick again.

        Returns the actual total distance scrolled (signed).
        """
        total_distance = event.distance
        direction = 1 if total_distance > 0 else -1

        # Notch size depends on device persona (175px = Windows wheel mouse,
        # ~100px = macOS trackpad / line-mode). Jitter ±8% so it isn't constant.
        persona = await self._ensure_persona()
        NOTCH_SIZE = persona["notch_size"] * random.uniform(0.92, 1.08)

        # Number of notches to cover total distance (rounded to whole notches)
        total_notches = max(1, round(abs(total_distance) / NOTCH_SIZE))

        # Base inter-notch interval from event duration
        base_interval = event.duration / total_notches if total_notches > 0 else 0.05

        # Variability/Fatigue multiplier from model (read only, no tick)
        fatigue_multipliers = self._get_fatigue_multipliers()
        variability_multiplier = fatigue_multipliers.get("variability", 1.0)

        # OU jitters for hand imprecision
        x_axis_drift = OUJitter(theta=5.0, sigma=1.0 * variability_multiplier)
        cursor_drift_ou = OUJitter(theta=3.0, sigma=2.0)

        actual_scrolled = 0.0
        notches_remaining = total_notches

        while notches_remaining > 0:
            # Determine burst size: 1-5 notches, but don't exceed remaining
            if notches_remaining == 1:
                burst_size = 1
            elif notches_remaining <= 3:
                burst_size = notches_remaining
            else:
                burst_size = random.randint(2, min(5, notches_remaining))

            # Execute burst: rapid notches
            for i in range(burst_size):
                # Each notch: fire wheel event + CDP scroll simulation
                jitter_x = x_axis_drift.sample() if random.random() < 0.3 else 0.0

                await self._cdp_scroll(jitter_x, NOTCH_SIZE * direction)
                # await self.page.mouse.wheel(jitter_x, NOTCH_SIZE * direction)
                
                # input("Enter: ")
                actual_scrolled += NOTCH_SIZE
                notches_remaining -= 1

                # Intra-notch timing: rapid (real wheel flicks are 20-50ms apart)
                intra_pause = base_interval * random.uniform(0.3, 0.7)
                await asyncio.sleep(intra_pause)

                # Cursor drift — occasional
                if random.random() < 0.05:
                    dx = cursor_drift_ou.sample()
                    dy = cursor_drift_ou.sample() * 0.5
                    await self._nudge_cursor(dx, dy)

            # Inter-burst pause: let browser finish smooth scroll + processing
            if notches_remaining > 0:
                inter_pause = base_interval * random.uniform(1.5, 3.0)
                await asyncio.sleep(inter_pause)

        # Post-scroll pause
        await asyncio.sleep(event.pause * random.uniform(0.92, 1.08))

        return actual_scrolled

    # ── Public scroll methods ────────────────────────────────────────

    async def scroll(self, distance: float = 1_000, context: ScrollContext | None = None) -> float:
        """Scroll a fixed distance down.

        Scrolls the requested pixel distance using human-like
        scroll events (bursts of wheel notches, OU jitter, fatigue).
        Sigma-lognormal velocity primitives live in trajectory.py for
        frame-level paths (trackpad); notch bursts defer acceleration
        to the browser's native fling animation.

        Returns the actual distance scrolled.
        """
        # First-scroll orientation delay
        if self._first_scroll:
            await asyncio.sleep(random.uniform(1.0, 3.0))
            self._first_scroll = False

        scrolled = 0.0
        overshoot_tolerance = 0.08  # 8% tolerance — humans don't hit exact pixels
        while True:
            remaining = distance - scrolled

            # Converge: remaining is within overshoot tolerance → close enough
            if remaining <= distance * overshoot_tolerance:
                break

            # Bottom-of-page check: no point scrolling further
            current_y = await self.page.evaluate("window.scrollY")
            max_scroll = await self.page.evaluate(
                "document.documentElement.scrollHeight - window.innerHeight"
            )
            if current_y >= max_scroll - 2:  # within 2px of bottom
                break

            # Advance fatigue once per scroll event
            self._tick_fatigue()

            # scroll() always goes down — the caller asked for a downward
            # distance; oscillation from _pick_direction caused the loop to
            # never converge when direction=-1 events scrolled backward.
            event = self.generate_event(context=context, direction=1)

            # Clamp final event proportionally
            if abs(event.distance) > remaining:
                ratio = remaining / abs(event.distance)
                event = ScrollEvent(
                    distance=remaining * event.direction,
                    duration=event.duration * ratio,
                    pause=event.pause * ratio,
                    direction=event.direction,
                )
            actual = await self._execute_movement(event)
            scrolled += actual
            self._scroll_count += 1

        return scrolled

    async def scroll_to_element(
        self,
        locator: Locator,
        visibility_ratio: float = 0.9,
        max_submovements: int = 50,
    ) -> bool:
        """Scroll to element — positions it at 20-80% of viewport height.

        Uses adaptive chunk sizes: large chunks when far, small for precision.
        Iterations scale with distance so far-away elements are reachable.

        Args:
            locator: Target element locator.
            visibility_ratio: Required visibility fraction (0.0-1.0).
            max_submovements: Max scroll attempts (default 50 covers ~25000px).
        """
        for attempt in range(max_submovements):
            # Check if already positioned at 20-80% of viewport
            target_y = await self._calculate_target(locator, visibility_ratio)
            if target_y is None:
                return True  # Element is already at 20-80%

            self._tick_fatigue()

            # Scroll toward target
            current_scroll_y = await self.page.evaluate("window.scrollY")
            scroll_error = target_y - current_scroll_y

            # Large chunks early (cover distance fast), small for precision
            # First 80% of attempts: use 60-90% of remaining error
            # Last 20%: use 20-40% for fine-tuning
            if attempt < max_submovements * 0.8:
                chunk_pct = random.uniform(0.60, 0.90)
            else:
                chunk_pct = random.uniform(0.20, 0.40)

            chunk_size = max(
                self.config.distance_min,
                min(self.config.distance_max, abs(scroll_error) * chunk_pct),
            )
            scroll_direction = 1 if scroll_error > 0 else -1

            scroll_duration = abs(chunk_size) / random.uniform(
                self.config.speed_min, self.config.speed_max
            )
            scroll_event = ScrollEvent(
                chunk_size * scroll_direction, scroll_duration,
                self.config.pause_scale, scroll_direction
            )
            await self._execute_movement(scroll_event)
            await asyncio.sleep(random.weibullvariate(0.6, 1.8))

        return True

    async def scroll_to_bottom(self, context: ScrollContext | None = None) -> None:
        """Scroll to the bottom of the page.

        Args:
            context: Reading behavior mode.
                None                          — normal reading (default, ~238 wpm)
                ScrollContext.SCANNING        — skim headlines/images only, 3× faster
                ScrollContext.SKIMMING        — fast scroll, no reading pauses, large chunks
                ScrollContext.SCROLLING       — pure scroll intent, no reading, fastest
        """
        # First-scroll orientation delay (skipped for fast contexts)
        if self._first_scroll and context not in (ScrollContext.SCROLLING, ScrollContext.SKIMMING):
            await asyncio.sleep(random.uniform(1.0, 3.0))
            self._first_scroll = False

        viewport_height = self._viewport_height

        # SCROLLING: pure fast path — no content analysis at all
        if context == ScrollContext.SCROLLING:
            await self._scroll_to_bottom_fast()
            return

        # Cache DOM query results; re-query every N iterations to avoid
        # the 60Hz querySelectorAll fingerprint.
        dom_cache: list[str] | None = None
        DOM_CACHE_INTERVAL = 5

        iter_count = 0
        while True:
            current = await self.page.evaluate("window.scrollY")
            total = await self.page.evaluate("document.body.scrollHeight")

            if current + viewport_height >= total:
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
            persona = await self._ensure_persona()
            estimated_time = estimate_reading_time(
                visible_text, viewport_height, wpm=persona["wpm"]
            )

            # Engagement-based scaling for reading time
            engagement = self._engagement_for_context(context)
            estimated_time *= engagement

            # Contextual pause bonuses (scaled by engagement)
            if "h1" in features or "h2" in features:
                estimated_time += random.uniform(0.5, 1.5) * engagement
            if "img" in features:
                estimated_time += random.uniform(0.5, 2.0) * engagement

            await asyncio.sleep(estimated_time)

            # Calculate position for U-shaped speed curve
            position_percentage = current / total if total > 0 else 0.5
            speed_modifier = speed_multiplier(position_percentage)

            # Scroll distance scaled by engagement
            scroll_distance = viewport_height * random.uniform(0.7, 1.3) * (0.5 + 0.5 * engagement)

            self._tick_fatigue()

            # Generate event with position-based speed modifier
            event = self.generate_event(
                override_distance=scroll_distance, direction=1, speed_factor=speed_modifier,
                context=context,
            )

            await self._execute_movement(event)
            iter_count += 1

            # Regressive micro-scroll: occasionally re-read above-fold content
            # after passing a header (humans skip back to re-check context).
            if random.random() < self.config.reverse_adjust_probability:
                regress = viewport_height * random.uniform(0.3, 0.9)
                regress_event = ScrollEvent(
                    distance=-regress, duration=regress / random.uniform(300, 700),
                    pause=random.uniform(0.2, 0.6), direction=-1,
                )
                await self._execute_movement(regress_event)

            # Lapse channel: rare extended pause simulating attention lapse
            # (phone buzz, glance away). One of the strongest session-level
            # authenticity signals.
            if random.random() < self.config.lapse_probability:
                lapse_s = random.uniform(
                    self.config.lapse_min_ms / 1000, self.config.lapse_max_ms / 1000
                )
                await asyncio.sleep(lapse_s)

    async def _scroll_to_bottom_fast(self) -> None:
        """Fast scroll to bottom — no reading, no content analysis.

        Scrolls in large viewport-sized chunks with minimal pauses.
        Uses the notch-burst engine (burst timing, OU jitter, fatigue)
        but skips all reading simulation.
        """
        viewport_height = self._viewport_height
        no_progress_count = 0

        while True:
            state = await self.page.evaluate(
                "() => [window.scrollY, document.documentElement.scrollHeight - window.innerHeight]"
            )
            current_y = state[0]
            max_scroll = state[1]

            if current_y >= max_scroll - 2:
                break

            remaining = max_scroll - current_y

            # Scroll 0.7-1.4 viewports (or whatever remains)
            chunk = min(
                remaining,
                viewport_height * random.uniform(0.7, 1.4),
            )

            self._tick_fatigue()

            event = self.generate_event(
                override_distance=chunk,
                direction=1,
                speed_factor=1.3,
            )
            await self._execute_movement(event)

            # Short inter-chunk pause (just motor prep, no reading)
            await asyncio.sleep(random.uniform(0.08, 0.20))

            # Stuck detection: if the page didn't move, assume bottom.
            new_y = await self.page.evaluate("window.scrollY")
            if abs(new_y - current_y) < 1:
                no_progress_count += 1
                if no_progress_count >= 2:
                    break
            else:
                no_progress_count = 0
        # Loop breaks exactly at max_scroll; humans accept ~8% imprecision.
        # No JS scrollTo fallback — the gradual approach is the feature.

    async def scroll_until_end(
        self, stability_checks: int = 3
    ) -> dict:
        """Infinite-scroll until no new content loads.

        Terminates when: content height stabilises AND scroll position stops
        changing (stuck), or a content repeat cycle is detected. No artificial
        scroll cap — infinite pages scroll infinitely.
        """
        last_height = await self.page.evaluate("document.body.scrollHeight")
        stable_count = 0
        total_scrolled = 0.0
        scroll_count = 0
        prev_scroll_y = 0.0
        stuck_rounds = 0

        # Use content deduplication to detect loops/end of content
        deduplicator = ContentDeduplicator()

        while stable_count < stability_checks:
            # Variable batch 3-7 to break periodic patterns
            batch = random.randint(3, 7)
            for _ in range(batch):
                self._tick_fatigue()
                # Vary distance by viewport to avoid metronome effect
                viewport_height = self._viewport_height
                scan_distance = random.uniform(
                    viewport_height * 0.6,  # 60% of viewport
                    viewport_height * 1.4,  # 140% of viewport
                )
                event = self.generate_event(
                    override_distance=scan_distance,
                    context=ScrollContext.SCANNING
                )
                actual = await self._execute_movement(event)
                total_scrolled += abs(actual)
                scroll_count += 1

            # Variable pause between batches (100-500ms)
            await asyncio.sleep(random.uniform(0.1, 0.5))

            # content stability checks
            height = await self.page.evaluate("document.body.scrollHeight")
            current_y = await self.page.evaluate("window.scrollY")

            # Check current content hash (bottom of page) — deterministic hash
            bottom_text = await self.page.evaluate(
                "document.body.innerText.slice(-2000)"
            )
            content_hash = _content_hash(bottom_text)

            # Stuck detection: scrollY hasn't moved after a full batch
            if abs(current_y - prev_scroll_y) < 1:
                stuck_rounds += 1
                if stuck_rounds >= 2:
                    # Can't scroll further — treat as stable regardless of height
                    stable_count = stability_checks
                    break
            else:
                stuck_rounds = 0
            prev_scroll_y = current_y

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
        fatigue_multipliers = self._get_fatigue_multipliers()
        speed_factor *= fatigue_multipliers.get("speed", 1.0)
        speed_factor *= self._circadian_multiplier()

        max_speed = random.uniform(800, 1600) * speed_factor
        direction_mult = 1 if distance > 0 else -1

        velocity = 0.0
        traveled = 0.0
        last_tick = time.perf_counter()
        start_time = last_tick
        frame_time = 1.0 / 60.0

        # Phase 1: Minimum Jerk Surge (Finger Contact)
        surge_duration = random.uniform(0.18, 0.28)
        while (time.perf_counter() - start_time) < surge_duration:
            now = time.perf_counter()
            dt = now - last_tick
            last_tick = now

            normalized_time = (now - start_time) / surge_duration
            # v(normalized_time) for min jerk
            min_jerk_velocity = (30 * normalized_time**2 - 60 * normalized_time**3 + 30 * normalized_time**4) / 1.875

            target_velocity = max_speed * min_jerk_velocity * direction_mult
            velocity += (target_velocity - velocity) * acceleration * dt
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

            remaining_ratio = abs(traveled) / abs(distance)
            if remaining_ratio > 0.95:
                velocity *= 1.0 - (remaining_ratio - 0.95) * 4.0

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
        on_cursor_update: Callable[[float, float, float], None] | None = None,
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
            on_cursor_update: Optional callback receiving (cursor_x, cursor_y, scroll_velocity)
                each frame for cursor sync.

        Returns:
            True if scroll completed successfully, False if the device persona
            doesn't support middle-click drag (e.g. macOS trackpad).
        """
        # Persona gate: middle-click autoscroll doesn't exist on trackpads/macOS
        persona = await self._ensure_persona()
        if not persona["can_middle_drag"]:
            return False

        # Constants for velocity control and deceleration
        DECEL_START_RATIO = 0.25  # Start decelerating at 25% of distance
        MIN_OFFSET = 15  # Minimum offset above browser dead zone (~10-15px)
        COMPLETION_THRESHOLD = 30  # Release when within 30px
        APPROACH_THRESHOLD = 100  # Extra careful approach zone
        DEFAULT_SPEED_MIN = 300  # Human-like minimum speed (px/s)
        DEFAULT_SPEED_MAX = 500  # Human-like maximum speed (px/s)

        # Anti-detection constants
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
        fatigue_multipliers = self._get_fatigue_multipliers()
        target_speed *= fatigue_multipliers["speed"]

        # Apply circadian rhythm to speed
        circadian_multiplier = self._circadian_multiplier()
        target_speed *= circadian_multiplier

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

        # OU-based timing jitter for frame timing
        time_jitter = OUJitter(theta=5.0, sigma=0.8)

        previous_scroll_y = initial_scroll_y
        prev_time = time.perf_counter()
        stuck_counter = 0
        iteration = 0
        recalculation_interval = random.randint(15, 25)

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
            if iteration % recalculation_interval == 0:
                new_target = await self._calculate_target(
                    locator, visibility_ratio
                )
                if new_target is None:
                    break
                target_y = new_target
                recalculation_interval = random.randint(15, 25)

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

            scroll_delta = current_y - previous_scroll_y  # signed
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
            previous_scroll_y = current_y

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

            # ── Device-specific brake (overshoot prevention) ──
            persona = await self._ensure_persona()
            if persona["device"] == "trackpad" and remaining_abs < 30:
                current_speed = 60  # Brake hard on final approach
            elif persona["device"] == "wheel_mouse" and remaining_abs < 60:
                current_speed = 100  # Coarser for hardware mouse wheel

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

            # Asymmetric interpolation for smooth transitions
            if abs(target_offset_directed) < abs(current_offset):
                interpolation_factor = LERP_DECEL
            else:
                interpolation_factor = LERP_ACCEL

            current_offset += (target_offset_directed - current_offset) * interpolation_factor

            # ── Add human micro-movements ──
            tremor_x = micro_tremor.sample() * 0.5
            tremor_y = micro_tremor.sample()

            move_x = anchor_x + tremor_x
            move_y = (
                anchor_y
                + current_offset
                + tremor_y
            )

            await self.page.mouse.move(move_x, move_y)

            if on_cursor_update is not None:
                on_cursor_update(move_x, move_y, measured_velocity)

            # 60Hz frame timing with OU-based jitter
            ou_time_jitter = max(
                0.92, min(1.08, 1.0 + time_jitter.sample() * 0.01)
            )
            await asyncio.sleep(frame_time * ou_time_jitter)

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
        """Scroll up in a chat container.

        Terminates when: target message count reached, or scroll position
        is stuck (scrollTop near 0 or not decreasing) — meaning the
        container has no more history.
        """
        initial = len(await self.page.query_selector_all(selector))
        prev_scroll_top = None
        stuck_count = 0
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
            await self._execute_movement(event)
            await asyncio.sleep(random.uniform(0.2, 0.5))

            # Stuck detection: check scrollTop of the first matching container
            scroll_top = await self.page.evaluate(
                f"document.querySelector('{selector}')?.closest('[style*=overflow], [class*=chat], [class*=scroll], [class*=message-list]')?.scrollTop ?? 0"
            )
            if prev_scroll_top is not None and prev_scroll_top <= scroll_top:
                stuck_count += 1
                if stuck_count >= 3:
                    break
            else:
                stuck_count = 0
            prev_scroll_top = scroll_top

        return len(await self.page.query_selector_all(selector))

    # ── Private helpers ──────────────────────────────────────────────

    async def _detect_persona(self) -> dict:
        """Infer device persona from the JS environment (no fingerprintable probes).

        Determines which scroll grammars this session may use. Sampled once
        per scroller instance so behavior is consistent within a session.

        Keys:
            platform: 'mac' | 'windows' | 'linux' | 'unknown'
            notch_size: scroll travel per wheel notch in px (~100 across platforms;
                the 175 figure from the CDP investigation is wheel deltaY, not travel)
            can_middle_drag: whether middle-click autoscroll is plausible
            device: 'wheel_mouse' | 'trackpad'
        """
        try:
            ua = (await self.page.evaluate("navigator.userAgent")).lower()
        except Exception:
            ua = ""
        ua = ua.lower()

        if "mac" in ua:
            platform = "mac"
        elif "win" in ua:
            platform = "windows"
        elif "linux" in ua:
            platform = "linux"
        else:
            platform = "unknown"

        # macOS personas are overwhelmingly laptop/precision-trackpad;
        # Windows skews wheel mouse. Not perfect, but persona-consistent.
        if platform == "mac":
            device = "trackpad"
            notch_size = 100.0
            can_middle_drag = False
        elif platform == "windows":
            device = "wheel_mouse"
            notch_size = 100.0  # scroll travel per notch; wheel deltaY=175 is CDP-level
            can_middle_drag = True
        else:
            device = "wheel_mouse"
            notch_size = 100.0
            can_middle_drag = False

        return {
            "platform": platform,
            "device": device,
            "notch_size": notch_size,
            "can_middle_drag": can_middle_drag,
            # Per-persona reading speed: ~N(220, 40) truncated to [175, 320] wpm.
            # Sampled once so content reading stays consistent within a session.
            "wpm": min(320, max(175, random.gauss(238, 40))),
            # Hand dominance sampled per persona (-1 left … +1 right)
            "hand_dominance": random.uniform(-1.0, 1.0),
        }

    async def _ensure_persona(self) -> dict:
        """Lazily detect the device persona on first scroll."""
        if self._persona is None:
            self._persona = await self._detect_persona()
        return self._persona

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
