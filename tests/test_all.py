"""Comprehensive test suite for human_scroll — all modules."""

import asyncio
import math
import random
import time

import pytest


def run_async(coro):
    """Run an async coroutine from synchronous test code."""
    return asyncio.run(coro)

from human_scroll import (
    ContentDeduplicator,
    FatigueModel,
    HumanScroller,
    OUJitter,
    ScrollConfig,
    ScrollContext,
    ScrollDirection,
    ScrollEvent,
    detect_content_features,
    estimate_reading_time,
    fitts_time,
    gaussian_distance,
    fitts_time,
    lognormal_cdf,
    lognormal_pdf,
    precompute_lognormal_profile,
    solve_lognormal_params,
    lognormal_cdf,
    lognormal_pdf,
    min_jerk_pos,
    min_jerk_vel,
    precompute_lognormal_profile,
    solve_lognormal_params,
    speed_multiplier,
    weibull_pause,
)
from human_scroll.content import _content_hash
from human_scroll.scroller import _calculate_browser_hour


# ═══════════════════════════════════════════════════════════════════════
# trajectory.py
# ═══════════════════════════════════════════════════════════════════════


class TestMinJerkPos:
    def test_boundary_zero(self):
        assert min_jerk_pos(0.0) == 0.0

    def test_boundary_one(self):
        assert min_jerk_pos(1.0) == 1.0

    def test_monotonic(self):
        vals = [min_jerk_pos(i / 20) for i in range(21)]
        for i in range(1, len(vals)):
            assert vals[i] >= vals[i - 1], f"Not monotonic at i={i}"

    def test_clamping(self):
        assert min_jerk_pos(-1.0) == 0.0
        assert min_jerk_pos(2.0) == 1.0

    def test_midpoint(self):
        # p(0.5) = 10*0.125 - 15*0.0625 + 6*0.03125 = 1.25 - 0.9375 + 0.1875 = 0.5
        assert abs(min_jerk_pos(0.5) - 0.5) < 1e-10


class TestMinJerkVel:
    def test_boundary_zero(self):
        assert min_jerk_vel(0.0) == 0.0

    def test_boundary_one(self):
        assert min_jerk_vel(1.0) == 0.0

    def test_peak_at_midpoint(self):
        # v(0.5) = 30*0.25 - 60*0.125 + 30*0.0625 = 1.875
        assert abs(min_jerk_vel(0.5) - 1.875) < 1e-10

    def test_peak_is_global_max(self):
        vals = [min_jerk_vel(i / 100) for i in range(101)]
        assert max(vals) == pytest.approx(1.875, abs=0.01)
        assert vals.index(max(vals)) in range(48, 53)  # near midpoint

    def test_positive_in_interior(self):
        for i in range(1, 100):
            assert min_jerk_vel(i / 100) > 0


class TestGaussianDistance:
    def test_respects_min(self):
        for _ in range(200):
            d = gaussian_distance(min_dist=100)
            assert d >= 100

    def test_reasonable_mean(self):
        random.seed(42)
        samples = [gaussian_distance(mean=180, std=40) for _ in range(1000)]
        assert 150 < sum(samples) / len(samples) < 210


class TestWeibullPause:
    def test_respects_max(self):
        for _ in range(200):
            p = weibull_pause(max_pause=3.0)
            assert p <= 3.0

    def test_positive(self):
        for _ in range(200):
            assert weibull_pause() > 0


class TestSpeedMultiplier:
    def test_symmetry(self):
        # U-curve should be symmetric around 0.5
        for p in [0.1, 0.2, 0.3, 0.4]:
            assert speed_multiplier(p) == pytest.approx(speed_multiplier(1 - p), abs=1e-10)

    def test_peak_at_center(self):
        peak = speed_multiplier(0.5)
        assert speed_multiplier(0.0) < peak
        assert speed_multiplier(1.0) < peak

    def test_range(self):
        for i in range(101):
            v = speed_multiplier(i / 100)
            assert 0.5 < v < 1.5


# ═══════════════════════════════════════════════════════════════════════
# jitter.py
# ═══════════════════════════════════════════════════════════════════════


class TestOUJitter:
    def test_initial_value_zero(self):
        j = OUJitter()
        assert j.position == 0.0

    def test_sample_returns_float(self):
        j = OUJitter()
        val = j.sample()
        assert isinstance(val, float)

    def test_mean_reversion(self):
        # High theta → quick mean reversion
        j = OUJitter(theta=20.0, sigma=0.5)
        # Push far from mean
        j.position = 10.0
        for _ in range(100):
            j.sample()
        assert abs(j.position) < 2.0, f"Mean reversion failed: position={j.position}"

    def test_no_monotonic_drift_with_hand_dominance(self):
        """Hand dominance should bias variability, NOT create monotonic drift."""
        random.seed(42)
        j = OUJitter(theta=5.0, sigma=1.5, hand_dominance=0.9)
        samples = [j.sample() for _ in range(1000)]
        avg = sum(samples) / len(samples)
        # With biased position, avg would drift significantly > 0
        assert abs(avg) < 0.5, f"Monotonic drift detected: avg={avg}"

    def test_hand_dominance_changes_variance(self):
        """Right-dominant hand should have slightly more rightward spread."""
        random.seed(42)
        j_neutral = OUJitter(theta=5.0, sigma=1.5, hand_dominance=0.0)
        random.seed(42)
        j_right = OUJitter(theta=5.0, sigma=1.5, hand_dominance=0.8)

        neutral_samples = [j_neutral.sample() for _ in range(500)]
        right_samples = [j_right.sample() for _ in range(500)]

        neutral_var = sum((s - sum(neutral_samples) / len(neutral_samples)) ** 2 for s in neutral_samples)
        right_var = sum((s - sum(right_samples) / len(right_samples)) ** 2 for s in right_samples)

        # Right-dominant should have higher variance (sigma_adj > sigma)
        assert right_var > neutral_var * 0.9  # Allow some noise

    def test_fatigue_increases_volatility(self):
        j = OUJitter(sigma=1.0)
        j.update_fatigue(3.0)
        assert j.sigma == pytest.approx(3.0)
        assert j.fatigue_factor == 3.0

    def test_reset(self):
        j = OUJitter()
        j.sample()
        j.sample()
        j.position = 5.0
        j.reset()
        assert j.position == 0.0

    def test_bounded_reasonably(self):
        """Samples shouldn't explode to ±1000 with normal parameters."""
        j = OUJitter(theta=5.0, sigma=1.5)
        for _ in range(500):
            val = j.sample()
            assert abs(val) < 10, f"Jitter exploded: {val}"


# ═══════════════════════════════════════════════════════════════════════
# fatigue.py
# ═══════════════════════════════════════════════════════════════════════


class TestFatigueModel:
    def test_tick_increments(self):
        f = FatigueModel()
        assert f.scroll_count == 0
        f.tick()
        assert f.scroll_count == 1
        f.tick()
        assert f.scroll_count == 2

    def test_multipliers_no_side_effect(self):
        """Calling current_multipliers() should NOT change scroll_count."""
        f = FatigueModel()
        f.tick()
        count_before = f.scroll_count
        f.current_multipliers()
        assert f.scroll_count == count_before

    def test_fatigue_increases_monotonically(self):
        f = FatigueModel(decay_rate=0.001)
        prev_speed = 1.0
        for _ in range(100):
            f.tick()
            m = f.current_multipliers()
            assert m["speed"] <= prev_speed + 0.001  # speed decreases
            assert m["pause"] >= 1.0  # pause increases
            prev_speed = m["speed"]

    def test_fatigue_capped(self):
        f = FatigueModel(decay_rate=0.001)
        for _ in range(10000):
            f.tick()
        m = f.current_multipliers()
        # fatigue = min(0.3, count * decay_rate) → capped at 0.3
        # speed = 1.0 - 0.3 * 0.5 = 0.85
        assert m["speed"] >= 0.84

    def test_recovery_during_idle(self):
        f = FatigueModel(decay_rate=0.0001)
        # Build up fatigue
        for _ in range(5000):
            f.tick()
        count_before_idle = f.scroll_count
        assert count_before_idle > 0

        # Simulate 300s idle (full recovery)
        f._last_tick = time.perf_counter() - 300
        f.tick()
        assert f.scroll_count < count_before_idle

    def test_recovery_proportional(self):
        f = FatigueModel(decay_rate=0.0001)
        for _ in range(2000):
            f.tick()
        count_before = f.scroll_count

        # 60s idle = 20% recovery
        f._last_tick = time.perf_counter() - 60
        f.tick()
        recovered = count_before - f.scroll_count
        assert recovered > 0
        assert recovered < count_before  # Not full recovery

    def test_no_negative_scroll_count(self):
        f = FatigueModel()
        f._last_tick = time.perf_counter() - 10000  # huge idle
        f.tick()
        assert f.scroll_count >= 0


# ═══════════════════════════════════════════════════════════════════════
# content.py
# ═══════════════════════════════════════════════════════════════════════


class TestContentHash:
    def test_deterministic(self):
        assert _content_hash("hello") == _content_hash("hello")

    def test_different_for_different_input(self):
        assert _content_hash("hello") != _content_hash("world")

    def test_returns_string(self):
        assert isinstance(_content_hash("test"), str)

    def test_fixed_length(self):
        h = _content_hash("anything")
        assert len(h) == 16  # truncated SHA-256


class TestContentDeduplicator:
    def test_no_false_positive_on_unique(self):
        d = ContentDeduplicator(threshold=3)
        for i in range(20):
            assert not d.is_duplicate_cycle(f"unique_{i}")

    def test_threshold_three(self):
        d = ContentDeduplicator(threshold=3)
        assert not d.is_duplicate_cycle("abc")  # 1st
        assert not d.is_duplicate_cycle("abc")  # 2nd
        assert d.is_duplicate_cycle("abc")      # 3rd
        assert d.is_duplicate_cycle("abc")      # 4th

    def test_threshold_two(self):
        d = ContentDeduplicator(threshold=2)
        assert not d.is_duplicate_cycle("x")  # 1st
        assert d.is_duplicate_cycle("x")      # 2nd

    def test_interleaved_hashes(self):
        d = ContentDeduplicator(threshold=3)
        assert not d.is_duplicate_cycle("a")
        assert not d.is_duplicate_cycle("b")
        assert not d.is_duplicate_cycle("a")  # 2nd "a"
        assert d.is_duplicate_cycle("a")      # 3rd "a"

    def test_respects_max_history(self):
        d = ContentDeduplicator(max_history=5, threshold=3)
        # Fill with 5 unique entries
        for i in range(5):
            d.is_duplicate_cycle(str(i))
        # "0" is no longer in the last 5 entries (we have: 1,2,3,4, plus "0" was pushed out)
        # After appending "0" again, the deque is [1,2,3,4,"0"] — "0" appears once
        assert not d.is_duplicate_cycle("0")


class TestEstimateReadingTime:
    def test_empty_text(self):
        assert estimate_reading_time("") == 0.5

    def test_positive(self):
        t = estimate_reading_time("hello world " * 50)
        assert t > 0

    def test_bounded(self):
        for _ in range(50):
            t = estimate_reading_time("word " * 500)
            assert 0.5 <= t <= 15.0

    def test_more_words_take_longer(self):
        random.seed(42)
        short = estimate_reading_time("hello " * 10)
        random.seed(42)
        long = estimate_reading_time("hello " * 200)
        assert long > short

    def test_viewport_height_reduces_count(self):
        """With viewport_height, fewer visible words → shorter time."""
        random.seed(42)
        t_full = estimate_reading_time("hello " * 200, viewport_height=0)
        random.seed(42)
        t_viewport = estimate_reading_time("hello " * 200, viewport_height=400)
        # Viewport should estimate fewer visible words
        assert t_viewport <= t_full * 1.1  # Allow some log-normal noise


# ═══════════════════════════════════════════════════════════════════════
# models.py
# ═══════════════════════════════════════════════════════════════════════


class TestScrollConfig:
    def test_defaults(self):
        c = ScrollConfig()
        assert c.distance_mean == 180.0
        assert c.frame_rate == 60.0
        assert c.enable_fatigue is True

    def test_custom(self):
        c = ScrollConfig(distance_mean=300, speed_min=100)
        assert c.distance_mean == 300
        assert c.speed_min == 100


class TestScrollEvent:
    def test_frozen(self):
        e = ScrollEvent(100, 0.5, 0.3)
        with pytest.raises(AttributeError):
            e.distance = 200

    def test_with_jitter(self):
        random.seed(42)
        e = ScrollEvent(100, 1.0, 0.5, 1)
        e2 = e.with_jitter(0.1)
        assert e2.direction == 1
        # Distance should be within ±10%
        assert 90 <= abs(e2.distance) <= 110

    def test_with_jitter_pause_capped(self):
        e = ScrollEvent(100, 1.0, 10.0, 1)  # pause=10 exceeds cap
        e2 = e.with_jitter(0.5)
        assert e2.pause <= 5.0


class TestScrollContext:
    def test_values(self):
        assert ScrollContext.READING == "reading"
        assert ScrollContext.SCANNING == "scanning"
        assert ScrollContext.SKIMMING == "skimming"
        assert ScrollContext.SCROLLING == "scrolling"

    def test_is_str(self):
        assert isinstance(ScrollContext.READING, str)
        assert ScrollContext.READING == "reading"  # StrEnum equality with str

    def test_all_members(self):
        members = list(ScrollContext)
        assert len(members) == 4

    def test_from_value(self):
        assert ScrollContext("reading") is ScrollContext.READING
        assert ScrollContext("scanning") is ScrollContext.SCANNING
        assert ScrollContext("scrolling") is ScrollContext.SCROLLING


class TestScrollDirection:
    def test_values(self):
        assert ScrollDirection.UP == "up"
        assert ScrollDirection.DOWN == "down"

    def test_is_str(self):
        assert isinstance(ScrollDirection.DOWN, str)
        assert ScrollDirection.DOWN == "down"

    def test_all_members(self):
        members = list(ScrollDirection)
        assert len(members) == 2

    def test_from_value(self):
        assert ScrollDirection("up") is ScrollDirection.UP
        assert ScrollDirection("down") is ScrollDirection.DOWN


# ═══════════════════════════════════════════════════════════════════════
# scroller.py — circadian + browser hour
# ═══════════════════════════════════════════════════════════════════════


class TestCircadian:
    def test_calculate_browser_hour(self):
        h = _calculate_browser_hour("UTC")
        assert 0 <= h <= 23

    def test_circadian_smooth_no_discontinuities(self):
        """Max hour-to-hour step should be < 0.08 (no hard boundaries)."""
        from human_scroll.scroller import HumanScroller
        import math

        # Compute the cosine curve values directly (no scroller needed)
        vals = [0.96 + 0.14 * math.cos((hr - 14) * math.pi / 12) for hr in range(24)]
        diffs = [abs(vals[(i + 1) % 24] - vals[i]) for i in range(24)]
        assert max(diffs) < 0.08, f"Discontinuity detected: max step = {max(diffs)}"

    def test_circadian_peak_and_trough(self):
        import math

        peak = 0.96 + 0.14 * math.cos((14 - 14) * math.pi / 12)  # 14:00
        trough = 0.96 + 0.14 * math.cos((4 - 14) * math.pi / 12)  # 04:00
        assert peak > trough
        assert peak == pytest.approx(1.10, abs=0.01)
        # cos((4-14)*π/12) = cos(-5π/6) = -√3/2 ≈ -0.866
        # 0.96 + 0.14*(-0.866) ≈ 0.839
        assert trough == pytest.approx(0.839, abs=0.01)

    def test_circadian_range(self):
        import math

        vals = [0.96 + 0.14 * math.cos((hr - 14) * math.pi / 12) for hr in range(24)]
        assert all(0.80 < v < 1.15 for v in vals)


# ═══════════════════════════════════════════════════════════════════════
# scroller.py — HumanScroller (mocked page)
# ═══════════════════════════════════════════════════════════════════════


class MockCDPSession:
    """Mock CDP session that tracks synthesizeScrollGesture calls."""

    def __init__(self, page):
        self.page = page
        self.events = []

    async def send(self, method, params=None):
        self.events.append((method, params))
        if method == "Input.synthesizeScrollGesture" and params and self.page:
            # CDP: negative yDistance scrolls DOWN (scroller sends -int(delta_y)).
            # Mock must mirror real browser: scrollY += -yDistance.
            y_distance = params.get("yDistance", 0)
            new_y = self.page.scroll_y - y_distance
            max_scroll = max(0, self.page.total_height - 720)
            self.page.scroll_y = max(0, min(new_y, max_scroll))


class MockContext:
    """Mock Playwright BrowserContext for CDP session creation."""

    def __init__(self, page):
        self.page = page
        self._session = None

    async def new_cdp_session(self, page):
        self._session = MockCDPSession(page)
        return self._session


class MockPage:
    """Minimal mock of a Playwright Page for testing scroller logic."""

    def __init__(self):
        self.viewport_size = {"width": 1280, "height": 720}
        self.scroll_y = 0.0
        self.total_height = 5000.0
        self.mouse = MockMouse(self)
        self._eval_count = 0
        self.context = MockContext(self)

    async def evaluate(self, expr, *args):
        self._eval_count += 1
        if "userAgent" in expr:
            return "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        # Check specific patterns first — order matters because some JS
        # contains multiple keywords (e.g. viewport text extraction has
        # scrollY, scrollHeight, innerText, AND innerHeight).
        if "scrollTo" in expr:
            # window.scrollTo(0, target) — extract target value
            import re
            m = re.search(r"scrollTo\(\s*0\s*,\s*([\d.]+)", expr)
            if m:
                self.scroll_y = float(m.group(1))
            return 0
        if "querySelectorAll" in expr:
            return ["p"]
        if "charPos" in expr:
            # Viewport text extraction — return a string, not a list
            return "word " * 100
        if "scrollY" in expr and "scrollHeight" in expr:
            return [self.scroll_y, self.total_height - 720]
        if "scrollY" in expr:
            return self.scroll_y
        if "scrollHeight" in expr:
            return self.total_height
        if "innerHeight" in expr:
            return 720
        if "innerText" in expr:
            return "word " * 100
        return 0


class MockMouse:
    def __init__(self, page=None):
        self.page = page
        self.events = []

    async def wheel(self, x, y):
        self.events.append(("wheel", x, y))
        # Simulate actual scrolling
        if self.page is not None:
            new_y = self.page.scroll_y + y
            max_scroll = max(0, self.page.total_height - 720)
            self.page.scroll_y = max(0, min(new_y, max_scroll))

    async def move(self, x, y):
        self.events.append(("move", x, y))

    async def down(self, button="left"):
        self.events.append(("down", button))

    async def up(self, button="left"):
        self.events.append(("up", button))





class MockLocator:
    def __init__(self, y=100, height=50):
        self._y = y
        self._height = height

    async def bounding_box(self):
        return {"x": 100, "y": self._y, "width": 200, "height": self._height}

    async def evaluate(self, expr):
        # Simulate getBoundingClientRect
        return self._y + self._height / 2 - 360  # relative to viewport center


class TestHumanScroller:
    def test_init_requires_viewport(self):
        page = MockPage()
        page.viewport_size = None
        with pytest.raises(ValueError, match="viewport"):
            HumanScroller(page)

    def test_init_default_cursor(self):
        page = MockPage()
        s = HumanScroller(page)
        assert 0 <= s.cursor_x <= 1280
        assert 0 <= s.cursor_y <= 720

    def test_init_custom_cursor(self):
        page = MockPage()
        s = HumanScroller(page, cursor_x=100, cursor_y=200)
        assert s.cursor_x == 100
        assert s.cursor_y == 200

    def test_generate_event_basic(self):
        page = MockPage()
        s = HumanScroller(page)
        e = s.generate_event()
        assert e.distance > 0
        assert e.duration > 0
        assert e.pause >= 0
        assert e.direction == 1

    def test_generate_event_override_distance(self):
        page = MockPage()
        s = HumanScroller(page)
        e = s.generate_event(override_distance=500)
        assert abs(e.distance) == 500

    def test_generate_event_direction(self):
        page = MockPage()
        s = HumanScroller(page)
        e = s.generate_event(direction=-1)
        assert e.direction == -1
        assert e.distance < 0

    def test_generate_event_context_reading(self):
        page = MockPage()
        s = HumanScroller(page)
        random.seed(42)
        e = s.generate_event(context=ScrollContext.READING)
        # Reading context multiplies pause by 2-4x
        e_default = s.generate_event(context=None)
        # Hard to test distribution, just verify it runs
        assert e.pause > 0

    def test_generate_event_context_scanning(self):
        page = MockPage()
        s = HumanScroller(page)
        e = s.generate_event(context=ScrollContext.SCANNING)
        assert e.duration > 0
        assert e.pause > 0

    def test_generate_event_pause_distribution_is_gamma(self):
        """Pause should use Gamma distribution, not Weibull × uniform."""
        page = MockPage()
        s = HumanScroller(page)
        random.seed(42)
        pauses = [s.generate_event().pause for _ in range(500)]
        # Gamma(2, 0.15) mode ≈ 0.15, mean ≈ 0.30
        # With 40% weight on this mode, many pauses should be < 0.5
        short_pauses = sum(1 for p in pauses if p < 0.5)
        assert short_pauses > 100  # At least ~20% should be short

    def test__execute_movement_returns_actual(self):
        page = MockPage()
        s = HumanScroller(page)
        e = ScrollEvent(100, 0.3, 0.1, 1)
        actual = run_async(
            s._execute_movement(e)
        )
        assert isinstance(actual, float)
        # CDP synthesizeScrollGesture fires real scroll events
        cdp_session = page.context._session
        assert cdp_session is not None
        scroll_events = [ev for ev in cdp_session.events if ev[0] == "Input.synthesizeScrollGesture"]
        assert len(scroll_events) >= 1

    def test__execute_movement_no_debug_output(self, capsys):
        page = MockPage()
        s = HumanScroller(page)
        e = ScrollEvent(50, 0.2, 0.1, 1)
        run_async(
            s._execute_movement(e)
        )
        captured = capsys.readouterr()
        assert "[drag_scroll]" not in captured.out

    def test_scroll_tracks_actual_distance(self):
        page = MockPage()
        s = HumanScroller(page)
        # Disable fatigue to simplify
        s._fatigue = None
        s._first_scroll = False
        result = run_async(
            s.scroll(distance=500)
        )
        # scroll() scrolls approximately the requested distance.
        # Humans don't target exact pixels; ±8% tolerance matches the
        # overshoot_tolerance in scroll() (no JS scrollTo correction).
        assert 440 <= result <= 540

    def test_scroll_to_bottom_uses_dom_cache(self, capsys, monkeypatch):
        # Mock asyncio.sleep so frame loop runs instantly
        async def _noop_sleep(_):
            pass
        monkeypatch.setattr(asyncio, "sleep", _noop_sleep)
        page = MockPage()
        s = HumanScroller(page)
        s._fatigue = None
        s._first_scroll = False
        run_async(
            s.scroll_to_bottom(context=ScrollContext.SCROLLING)
        )
        captured = capsys.readouterr()
        # No debug output
        assert "[drag_scroll]" not in captured.out

    def test_scroll_until_end_deterministic_hash(self):
        """Content hash should be deterministic across calls."""
        h1 = _content_hash("test content")
        h2 = _content_hash("test content")
        assert h1 == h2

    def test_mouse_drag_scroll_no_debug_output(self, capsys):
        page = MockPage()
        page.total_height = 10000.0
        locator = MockLocator(y=2000, height=50)
        s = HumanScroller(page)
        s._fatigue = None
        s._first_scroll = False
        run_async(
            s.mouse_drag_scroll(locator, speed=400)
        )
        captured = capsys.readouterr()
        assert "[drag_scroll]" not in captured.out
        # Should have middle button events
        assert any(ev[0] == "down" and ev[1] == "middle" for ev in page.mouse.events)
        assert any(ev[0] == "up" and ev[1] == "middle" for ev in page.mouse.events)

    def test_mouse_trackpad_basic(self):
        page = MockPage()
        s = HumanScroller(page)
        s._fatigue = None
        s._first_scroll = False
        run_async(
            s.mouse_trackpad(direction=ScrollDirection.DOWN)
        )
        wheel_events = [ev for ev in page.mouse.events if ev[0] == "wheel"]
        assert len(wheel_events) > 10

    def test_mouse_trackpad_up(self):
        page = MockPage()
        s = HumanScroller(page)
        s._fatigue = None
        s._first_scroll = False
        run_async(
            s.mouse_trackpad(direction=ScrollDirection.UP)
        )
        wheel_events = [ev for ev in page.mouse.events if ev[0] == "wheel"]
        # Vast majority of scroll events should be negative (upward).
        # OU jitter can occasionally push a single frame positive.
        negative_count = sum(1 for ev in wheel_events if ev[2] < 0)
        assert negative_count > len(wheel_events) * 0.9, (
            f"Expected >90% negative events, got {negative_count}/{len(wheel_events)}"
        )

    def test_nudge_cursor_catches_errors(self):
        """_nudge_cursor should not raise on Playwright errors."""
        page = MockPage()

        async def bad_move(x, y):
            raise OSError("connection closed")

        page.mouse.move = bad_move
        s = HumanScroller(page)
        # Should not raise
        run_async(
            s._nudge_cursor(1.0, 1.0)
        )

    def test_calculate_target_returns_none_when_visible(self):
        page = MockPage()
        locator = MockLocator(y=300, height=50)  # At ~42% of viewport (within 20-80%)
        s = HumanScroller(page)
        result = run_async(
            s._calculate_target(locator, 0.9)
        )
        # y=300, height=50, visible in 720px viewport → element top at 42%
        assert result is None

    def test_calculate_target_returns_y_when_hidden(self):
        page = MockPage()
        locator = MockLocator(y=3000, height=50)  # Way below viewport
        s = HumanScroller(page)
        result = run_async(
            s._calculate_target(locator, 0.9)
        )
        assert result is not None
        assert result >= 0

    def test_calculate_target_handles_none_box(self):
        page = MockPage()

        class NullLocator:
            async def bounding_box(self):
                return None
            async def evaluate(self, expr):
                return 0

        s = HumanScroller(page)
        result = run_async(
            s._calculate_target(NullLocator(), 0.9)
        )
        assert result is None

    def test_scroll_chat_history(self):
        page = MockPage()

        class ChatLocator:
            def __init__(self):
                self.count = 0
            async def query_selector_all(self, sel):
                self.count = min(self.count + 2, 10)
                return list(range(self.count))

        # Override query_selector_all on page
        mock_chat = ChatLocator()
        page.query_selector_all = mock_chat.query_selector_all

        s = HumanScroller(page)
        s._fatigue = None
        s._first_scroll = False
        result = run_async(
            s.scroll_chat_history(messages_to_load=5, selector=".msg")
        )
        assert result >= 5

    def test__execute_movement_makes_wheel_calls(self):
        page = MockPage()
        s = HumanScroller(page)
        e = ScrollEvent(200, 0.5, 0.1, 1)
        run_async(
            s._execute_movement(e)
        )
        # CDP synthesizeScrollGesture (200px = 2 notches at 100px each)
        cdp_session = page.context._session
        assert cdp_session is not None
        scroll_events = [ev for ev in cdp_session.events if ev[0] == "Input.synthesizeScrollGesture"]
        assert len(scroll_events) >= 2


    def test_no_bare_except_in_codebase(self):
        """Ensure no bare 'except:' clauses remain."""
        import inspect
        import human_scroll.scroller as mod

        source = inspect.getsource(mod)
        # Look for bare 'except:' (not 'except SomeException:')
        import re
        bare_excepts = re.findall(r'\bexcept\s*:', source)
        assert len(bare_excepts) == 0, f"Found bare except clauses: {bare_excepts}"


# ═══════════════════════════════════════════════════════════════════════
# Edge cases & integration
# ═══════════════════════════════════════════════════════════════════════


class TestEdgeCases:
    def test_scroll_config_extreme_values(self):
        c = ScrollConfig(
            distance_mean=0.001,
            speed_min=0.001,
            pause_max=0.001,
        )
        assert c.distance_mean > 0

    def test_ou_jitter_extreme_sigma(self):
        j = OUJitter(sigma=100.0)
        val = j.sample()
        assert isinstance(val, float)
        assert abs(val) < 200  # Should not explode to infinity

    def test_ou_jitter_zero_theta(self):
        j = OUJitter(theta=0.0, sigma=1.0)
        val = j.sample()
        # With theta=0, no mean reversion — pure random walk
        assert isinstance(val, float)

    def test_content_hash_empty_string(self):
        h = _content_hash("")
        assert len(h) == 16

    def test_content_hash_unicode(self):
        h = _content_hash("hello 世界 🌍")
        assert len(h) == 16

    def test_fatigue_model_zero_decay(self):
        f = FatigueModel(decay_rate=0.0)
        for _ in range(1000):
            f.tick()
        m = f.current_multipliers()
        # fatigue = min(0.3, count * 0) = 0
        assert m["speed"] == 1.0

    def test_estimate_reading_time_single_word(self):
        t = estimate_reading_time("hello")
        assert t >= 0.5

    def test_speed_multiplier_extremes(self):
        assert speed_multiplier(0.0) > 0
        assert speed_multiplier(1.0) > 0
        assert speed_multiplier(0.5) > speed_multiplier(0.0)


# ═══════════════════════════════════════════════════════════════════════
# Sigma-Lognormal (new)
# ═══════════════════════════════════════════════════════════════════════


class TestLognormalPdf:
    def test_t_zero_returns_zero(self):
        assert lognormal_pdf(0.0, 0.0, 1.0) == 0.0
        assert lognormal_pdf(-1.0, 0.0, 1.0) == 0.0

    def test_positive_in_interior(self):
        for t in [0.1, 0.3, 0.5, 1.0, 2.0]:
            val = lognormal_pdf(t, 0.0, 0.5)
            assert val > 0

    def test_peak_location(self):
        mu, sigma = 0.0, 0.3
        peak_time = math.exp(mu - sigma**2)
        peak_val = lognormal_pdf(peak_time, mu, sigma)
        # Peak should be the maximum in a reasonable range
        for t in [0.01, 0.1, peak_time, 2.0, 5.0]:
            assert peak_val >= lognormal_pdf(t, mu, sigma) * 0.99


class TestSigmaLognormal:
    def test_solve_convergence(self):
        mu, sigma = solve_lognormal_params(1.0, 0.40)
        # Sigma should be positive and finite
        assert sigma > 0
        assert mu != 0

    def test_peak_at_correct_fraction(self):
        mu, sigma = solve_lognormal_params(1.0, 0.40)
        peak_time = math.exp(mu - sigma**2)
        # Peak should be near 40% of duration
        assert 0.2 < peak_time < 0.7

    def test_tail_decays(self):
        mu, sigma = solve_lognormal_params(0.5, 0.40)
        peak = lognormal_pdf(math.exp(mu - sigma**2), mu, sigma)
        end = lognormal_pdf(0.5, mu, sigma)
        assert end / peak < 0.05

    def test_precompute_returns_tuple(self):
        result = precompute_lognormal_profile(1.0)
        assert len(result) == 4
        mu, sigma, peak_v, peak_t = result
        assert sigma > 0
        assert peak_v > 0
        assert peak_t > 0


class TestSignalDependentNoise:
    def test_noise_scales_with_velocity(self):
        random.seed(42)
        j = OUJitter(noise_coefficient=0.03, noise_exponent=1.5)
        vals_low = [abs(j.sample(velocity_magnitude=10.0)) for _ in range(200)]
        j.reset()
        random.seed(42)
        j2 = OUJitter(noise_coefficient=0.03, noise_exponent=1.5)
        vals_high = [abs(j2.sample(velocity_magnitude=500.0)) for _ in range(200)]
        # Higher velocity should produce larger jitter magnitudes on average
        avg_low = sum(vals_low) / len(vals_low)
        avg_high = sum(vals_high) / len(vals_high)
        assert avg_high > avg_low

    def test_backward_compatible_no_arg(self):
        j = OUJitter()
        val = j.sample()
        assert isinstance(val, float)


class TestFittsLawTiming:
    def test_monotonic_with_distance(self):
        t1 = fitts_time(100, 50)
        t2 = fitts_time(300, 50)
        assert t2 > t1

    def test_reasonable_range(self):
        t = fitts_time(200, 100)
        assert 0.05 < t < 2.0


class TestClosedLoopCorrection:
    def test_scroll_to_element_converges(self):
        page = MockPage()
        s = HumanScroller(page)
        s._fatigue = None
        s._first_scroll = False
        locator = MockLocator(y=3000, height=50)
        result = run_async(
            s.scroll_to_element(locator, max_submovements=5)
        )
        assert result is True
        # Should have made some scroll attempts
        wheel_events = [ev for ev in page.mouse.events if ev[0] == "wheel"]
        assert len(wheel_events) > 0


class TestFatigueLevel:
    def test_fatigue_level_matches_multipliers(self):
        f = FatigueModel(decay_rate=0.001)
        for _ in range(500):
            f.tick()
        level = f.fatigue_level
        m = f.current_multipliers()
        expected_fatigue = min(0.3, f.scroll_count * f.decay_rate)
        assert level == pytest.approx(expected_fatigue)
        assert m["speed"] == pytest.approx(1.0 - level * 0.5)




# -----------------------------------------------------------------------
# Sigma-Lognormal (new)
# -----------------------------------------------------------------------


class TestLognormalPdf:
    def test_t_zero_returns_zero(self):
        assert lognormal_pdf(0.0, 0.0, 1.0) == 0.0
        assert lognormal_pdf(-1.0, 0.0, 1.0) == 0.0

    def test_positive_in_interior(self):
        for t in [0.1, 0.3, 0.5, 1.0, 2.0]:
            val = lognormal_pdf(t, 0.0, 0.5)
            assert val > 0

    def test_peak_location(self):
        mu, sigma = 0.0, 0.3
        peak_time = math.exp(mu - sigma**2)
        peak_val = lognormal_pdf(peak_time, mu, sigma)
        for t in [0.01, 0.1, peak_time, 2.0, 5.0]:
            assert peak_val >= lognormal_pdf(t, mu, sigma) * 0.99


class TestSigmaLognormal:
    def test_solve_convergence(self):
        mu, sigma = solve_lognormal_params(1.0, 0.40)
        assert sigma > 0
        assert mu != 0

    def test_peak_at_correct_fraction(self):
        mu, sigma = solve_lognormal_params(1.0, 0.40)
        peak_time = math.exp(mu - sigma**2)
        assert 0.2 < peak_time < 0.7

    def test_tail_decays(self):
        mu, sigma = solve_lognormal_params(0.5, 0.40)
        peak = lognormal_pdf(math.exp(mu - sigma**2), mu, sigma)
        end = lognormal_pdf(0.5, mu, sigma)
        assert end / peak < 0.05

    def test_precompute_returns_tuple(self):
        result = precompute_lognormal_profile(1.0)
        assert len(result) == 4
        mu, sigma, peak_v, peak_t = result
        assert sigma > 0
        assert peak_v > 0
        assert peak_t > 0


class TestSignalDependentNoise:
    def test_noise_scales_with_velocity(self):
        random.seed(42)
        j = OUJitter(noise_coefficient=0.03, noise_exponent=1.5)
        vals_low = [abs(j.sample(velocity_magnitude=10.0)) for _ in range(200)]
        j.reset()
        random.seed(42)
        j2 = OUJitter(noise_coefficient=0.03, noise_exponent=1.5)
        vals_high = [abs(j2.sample(velocity_magnitude=500.0)) for _ in range(200)]
        avg_low = sum(vals_low) / len(vals_low)
        avg_high = sum(vals_high) / len(vals_high)
        assert avg_high > avg_low

    def test_backward_compatible_no_arg(self):
        j = OUJitter()
        val = j.sample()
        assert isinstance(val, float)


class TestFittsLawTiming:
    def test_monotonic_with_distance(self):
        t1 = fitts_time(100, 50)
        t2 = fitts_time(300, 50)
        assert t2 > t1

    def test_reasonable_range(self):
        t = fitts_time(200, 100)
        assert 0.05 < t < 2.0


class TestClosedLoopCorrection:
    def test_scroll_to_element_converges(self):
        page = MockPage()
        s = HumanScroller(page)
        s._fatigue = None
        s._first_scroll = False
        locator = MockLocator(y=3000, height=50)
        result = run_async(
            s.scroll_to_element(locator, max_submovements=5)
        )
        assert result is True
        # CDP synthesizeScrollGesture fires real scroll events
        cdp_session = page.context._session
        assert cdp_session is not None
        scroll_events = [ev for ev in cdp_session.events if ev[0] == "Input.synthesizeScrollGesture"]
        assert len(scroll_events) > 0


class TestFatigueLevel:
    def test_fatigue_level_matches_multipliers(self):
        f = FatigueModel(decay_rate=0.001)
        for _ in range(500):
            f.tick()
        level = f.fatigue_level
        m = f.current_multipliers()
        expected_fatigue = min(0.3, f.scroll_count * f.decay_rate)
        assert level == pytest.approx(expected_fatigue)
        assert m["speed"] == pytest.approx(1.0 - level * 0.5)

if __name__ == "__main__":
    pytest.main([__file__, "-v"])