"""Test optimized scroll approaches based on CDP findings.

Key finding: CDP Input.dispatchMouseEvent does NOT scroll the page.
Only Input.synthesizeScrollGesture produces actual scrolling.

This tests whether notch-based synthesizeScrollGesture calls (with delays)
produce scroll events closer to real mouse behavior.

Usage:
    python tests/test_scroll_methods_v2.py
"""

from __future__ import annotations

import asyncio
import time

from patchright.async_api import async_playwright


TEST_PAGE = r"C:\Users\KrAsHeD\Documents\C0d3\StealthCursor\tests\html\test_page.html"
NOTCH_SIZE = 100.0  # Real mouse: 1 notch = 100px physical = deltaY 175


async def setup_listeners(page):
    """Inject event capture listeners."""
    await page.evaluate("""() => {
        window.__wheelEvents = [];
        window.__scrollEvents = [];

        window.addEventListener('wheel', (e) => {
            window.__wheelEvents.push({
                deltaY: e.deltaY,
                scrollY: window.scrollY,
                isTrusted: e.isTrusted,
            });
        }, { passive: true });

        let isScrolling = false;
        let lastY = window.scrollY;
        window.addEventListener('scroll', () => {
            if (!isScrolling) {
                isScrolling = true;
                window.__scrollEvents.push({ type: 'scrollstart', scrollY: window.scrollY });
            }
            const currentY = window.scrollY;
            window.__scrollEvents.push({
                type: 'scroll',
                deltaY: currentY - lastY,
                scrollY: currentY,
            });
            lastY = currentY;
        }, { passive: true });

        window.addEventListener('scrollend', () => {
            isScrolling = false;
            window.__scrollEvents.push({ type: 'scrollend', scrollY: window.scrollY });
        }, { passive: true });
    }""")


async def clear_events(page):
    await page.evaluate("() => { window.__wheelEvents = []; window.__scrollEvents = []; }")


async def get_events(page):
    return await page.evaluate("""() => ({
        wheels: window.__wheelEvents,
        scrolls: window.__scrollEvents,
    })""")


async def reset_scroll(page):
    await page.evaluate("window.scrollTo(0, 0)")
    await asyncio.sleep(0.5)
    await clear_events(page)
    await asyncio.sleep(0.1)


# ── Reference: Real mouse pattern ────────────────────────────────────────

def print_reference():
    print(f"\n{'='*64}")
    print("REFERENCE: Real mouse (from your logs)")
    print(f"{'='*64}")
    print("  7 wheel events (deltaY=175 each)")
    print("  12 scroll events (deltaY: 1.7 → 115.4 → 8.0)")
    print("  scrollstart → 12 scrolls → scrollend")
    print("  50-100ms between wheel notches")


# ── Approach A: Single gesture (current) ─────────────────────────────────

async def test_single_gesture(page, cdp, distance: float = 700):
    """Current approach: one synthesizeScrollGesture for full distance."""
    print(f"\n{'='*64}")
    print(f"A: Single gesture — {distance}px")
    print(f"{'='*64}")

    await reset_scroll(page)

    t0 = time.perf_counter()
    await cdp.send("Input.synthesizeScrollGesture", {
        "x": 540, "y": 350,
        "xDistance": 0,
        "yDistance": -distance,
        "gestureSourceType": "mouse",
    })
    await asyncio.sleep(2.0)
    elapsed = time.perf_counter() - t0

    events = await get_events(page)
    scroll_y = await page.evaluate("window.scrollY")
    scroll_events = [s for s in events['scrolls'] if s['type'] == 'scroll']

    print(f"  scrollY:       {scroll_y:.0f}px")
    print(f"  wheel events:  {len(events['wheels'])}")
    print(f"  scroll events: {len(scroll_events)}")
    print(f"  elapsed:       {elapsed:.2f}s")

    if events['wheels']:
        d = [w['deltaY'] for w in events['wheels']]
        print(f"  wheel deltaY range: {min(d):.1f} to {max(d):.1f}")
    if scroll_events:
        d = [s['deltaY'] for s in scroll_events]
        print(f"  scroll deltaY range: {min(d):.1f} to {max(d):.1f}")

    return events


# ── Approach B: Notch-based gestures with delays ─────────────────────────

async def test_notch_gestures(page, cdp, distance: float = 700, notch_ms: float = 70):
    """Multiple synthesizeScrollGesture calls, one per notch, with delays.

    Real mouse: each notch triggers a fling, next notch extends it.
    We simulate this by dispatching a gesture per notch with proper timing.
    """
    print(f"\n{'='*64}")
    print(f"B: Notch-based gestures ({notch_ms}ms apart) — {distance}px")
    print(f"{'='*64}")

    await reset_scroll(page)

    notches = max(1, round(distance / NOTCH_SIZE))
    print(f"  {notches} notches × {NOTCH_SIZE}px = {notches * NOTCH_SIZE:.0f}px target")

    t0 = time.perf_counter()
    for i in range(notches):
        await cdp.send("Input.synthesizeScrollGesture", {
            "x": 540, "y": 350,
            "xDistance": 0,
            "yDistance": -NOTCH_SIZE,
            "gestureSourceType": "mouse",
        })
        if i < notches - 1:
            await asyncio.sleep(notch_ms / 1000.0)

    await asyncio.sleep(2.0)
    elapsed = time.perf_counter() - t0

    events = await get_events(page)
    scroll_y = await page.evaluate("window.scrollY")
    scroll_events = [s for s in events['scrolls'] if s['type'] == 'scroll']

    print(f"  scrollY:       {scroll_y:.0f}px")
    print(f"  wheel events:  {len(events['wheels'])}")
    print(f"  scroll events: {len(scroll_events)}")
    print(f"  elapsed:       {elapsed:.2f}s")

    if events['wheels']:
        d = [w['deltaY'] for w in events['wheels']]
        print(f"  wheel deltaY range: {min(d):.1f} to {max(d):.1f}")
    if scroll_events:
        d = [s['deltaY'] for s in scroll_events]
        print(f"  scroll deltaY range: {min(d):.1f} to {max(d):.1f}")
        # Show velocity profile
        profile = [f"{s['deltaY']:.1f}" for s in scroll_events[:20]]
        print(f"  scroll deltaY profile: {profile}")

    return events


# ── Approach C: Notch gestures with varying delays ───────────────────────

async def test_notch_varying_delay(page, cdp, distance: float = 700):
    """Notch-based with realistic timing: faster at start, slower at end.

    Real mouse: first few notches are rapid (flick), then slower (settling).
    """
    print(f"\n{'='*64}")
    print(f"C: Notch gestures with varying delay — {distance}px")
    print(f"{'='*64}")

    await reset_scroll(page)

    notches = max(1, round(distance / NOTCH_SIZE))
    # Realistic timing: 40ms for first 3, 70ms for middle, 100ms for last
    delays = []
    for i in range(notches):
        if i < 3:
            delays.append(0.040)  # Fast flick
        elif i < notches - 2:
            delays.append(0.070)  # Normal
        else:
            delays.append(0.100)  # Settling

    print(f"  {notches} notches, timing: fast(40ms) → normal(70ms) → slow(100ms)")

    t0 = time.perf_counter()
    for i in range(notches):
        await cdp.send("Input.synthesizeScrollGesture", {
            "x": 540, "y": 350,
            "xDistance": 0,
            "yDistance": -NOTCH_SIZE,
            "gestureSourceType": "mouse",
        })
        if i < notches - 1:
            await asyncio.sleep(delays[i])

    await asyncio.sleep(2.0)
    elapsed = time.perf_counter() - t0

    events = await get_events(page)
    scroll_y = await page.evaluate("window.scrollY")
    scroll_events = [s for s in events['scrolls'] if s['type'] == 'scroll']

    print(f"  scrollY:       {scroll_y:.0f}px")
    print(f"  wheel events:  {len(events['wheels'])}")
    print(f"  scroll events: {len(scroll_events)}")
    print(f"  elapsed:       {elapsed:.2f}s")

    if scroll_events:
        d = [s['deltaY'] for s in scroll_events]
        print(f"  scroll deltaY range: {min(d):.1f} to {max(d):.1f}")
        profile = [f"{s['deltaY']:.1f}" for s in scroll_events[:20]]
        print(f"  scroll deltaY profile: {profile}")

    return events


# ── Approach D: Single gesture with speed parameter ──────────────────────

async def test_gesture_with_speed(page, cdp, distance: float = 700):
    """Single gesture but with speed parameter to control animation."""
    print(f"\n{'='*64}")
    print(f"D: Single gesture with speed — {distance}px")
    print(f"{'='*64}")

    await reset_scroll(page)

    t0 = time.perf_counter()
    await cdp.send("Input.synthesizeScrollGesture", {
        "x": 540, "y": 350,
        "xDistance": 0,
        "yDistance": -distance,
        "speed": 800,  # Higher speed = faster animation
        "gestureSourceType": "mouse",
    })
    await asyncio.sleep(2.0)
    elapsed = time.perf_counter() - t0

    events = await get_events(page)
    scroll_y = await page.evaluate("window.scrollY")
    scroll_events = [s for s in events['scrolls'] if s['type'] == 'scroll']

    print(f"  scrollY:       {scroll_y:.0f}px")
    print(f"  wheel events:  {len(events['wheels'])}")
    print(f"  scroll events: {len(scroll_events)}")
    print(f"  elapsed:       {elapsed:.2f}s")

    if scroll_events:
        d = [s['deltaY'] for s in scroll_events]
        print(f"  scroll deltaY range: {min(d):.1f} to {max(d):.1f}")

    return events


# ── Approach E: Trackpad gesture (full inertial) ────────────────────────

async def test_trackpad_gesture(page, cdp, distance: float = 700):
    """Single gesture with gestureSourceType=touch for trackpad-like behavior."""
    print(f"\n{'='*64}")
    print(f"E: Trackpad gesture (touch) — {distance}px")
    print(f"{'='*64}")

    await reset_scroll(page)

    t0 = time.perf_counter()
    await cdp.send("Input.synthesizeScrollGesture", {
        "x": 540, "y": 350,
        "xDistance": 0,
        "yDistance": -distance,
        "gestureSourceType": "touch",
    })
    await asyncio.sleep(3.0)
    elapsed = time.perf_counter() - t0

    events = await get_events(page)
    scroll_y = await page.evaluate("window.scrollY")
    scroll_events = [s for s in events['scrolls'] if s['type'] == 'scroll']

    print(f"  scrollY:       {scroll_y:.0f}px")
    print(f"  wheel events:  {len(events['wheels'])}")
    print(f"  scroll events: {len(scroll_events)}")
    print(f"  elapsed:       {elapsed:.2f}s")

    if scroll_events:
        d = [s['deltaY'] for s in scroll_events]
        print(f"  scroll deltaY range: {min(d):.1f} to {max(d):.1f}")

    return events


# ── Summary ──────────────────────────────────────────────────────────────

def print_summary(results: dict):
    print(f"\n{'='*64}")
    print("COMPARISON SUMMARY")
    print(f"{'='*64}")

    header = f"{'Method':<40} {'Wheels':>6} {'Scrolls':>7} {'scrollY':>8}"
    print(f"\n{header}")
    print("-" * len(header))

    for name, evts in results.items():
        wheels = len(evts.get('wheels', []))
        scrolls = len([s for s in evts.get('scrolls', []) if s.get('type') == 'scroll'])
        last_scroll = evts['scrolls'][-1]['scrollY'] if evts.get('scrolls') else 0
        print(f"  {name:<38} {wheels:>6} {scrolls:>7} {last_scroll:>8.0f}")

    print(f"  {'REAL MOUSE (ref)':<38} {'7':>6} {'12':>7} {'700':>8}")


# ── Main ────────────────────────────────────────────────────────────────

async def main():
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            headless=False,
            args=["--window-position=0,32", "--allow-file-access-from-files"],
        )
        context = await browser.new_context(
            viewport={"width": 1080, "height": 700},
            timezone_id="America/New_York",
        )

        page = await context.new_page()
        await page.goto(TEST_PAGE)
        await asyncio.sleep(2.0)

        await setup_listeners(page)
        cdp = await context.new_cdp_session(page)

        print_reference()

        results = {}

        results["A: Single gesture"] = await test_single_gesture(page, cdp, 700)
        await asyncio.sleep(1.0)

        results["B: Notch (70ms)"] = await test_notch_gestures(page, cdp, 700, notch_ms=70)
        await asyncio.sleep(1.0)

        results["C: Notch (varying)"] = await test_notch_varying_delay(page, cdp, 700)
        await asyncio.sleep(1.0)

        results["D: Gesture + speed"] = await test_gesture_with_speed(page, cdp, 700)
        await asyncio.sleep(1.0)

        results["E: Trackpad (touch)"] = await test_trackpad_gesture(page, cdp, 700)

        print_summary(results)

        print(f"\n{'='*64}")
        print("All tests complete.")
        print(f"{'='*64}")

        input("\nPress Enter to close browser...")
        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
