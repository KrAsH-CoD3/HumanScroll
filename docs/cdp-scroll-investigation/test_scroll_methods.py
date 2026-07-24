"""Test different CDP scroll methods to find the closest to real mouse/trackpad.

Tests:
  1. Input.dispatchMouseEvent (mouseWheel) — correct deltaY, but does it produce smooth scroll?
  2. Input.synthesizeScrollGesture — smooth scroll, but wrong deltaY
  3. Combined approach — dispatch wheel + synthesize gesture

Usage:
    python tests/test_scroll_methods.py
    python tests/test_scroll_methods.py --headed
"""

from __future__ import annotations

import asyncio
import time

from patchright.async_api import async_playwright


TEST_PAGE = r"C:\Users\KrAsHeD\Documents\C0d3\StealthCursor\tests\html\test_page.html"

# Real mouse deltaY on Windows at 100% DPI: WHEEL_DELTA(120) * pageScaleFactor
REAL_MOUSE_DELTA_Y = 175.0


async def setup_listeners(page):
    """Inject console-forwarding listeners so we can capture events from Python."""
    await page.evaluate("""() => {
        window.__scrollEvents = [];
        window.__wheelEvents = [];

        window.addEventListener('wheel', (e) => {
            window.__wheelEvents.push({
                deltaY: e.deltaY,
                scrollY: window.scrollY,
                isTrusted: e.isTrusted,
                timeStamp: e.timeStamp,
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
    """Clear captured events."""
    await page.evaluate("() => { window.__scrollEvents = []; window.__wheelEvents = []; }")


async def get_events(page):
    """Retrieve captured events."""
    return await page.evaluate("""() => ({
        wheels: window.__wheelEvents,
        scrolls: window.__scrollEvents,
    })""")


async def reset_scroll(page):
    """Scroll back to top and wait for scroll to settle."""
    await page.evaluate("window.scrollTo(0, 0)")
    await asyncio.sleep(0.5)
    await clear_events(page)
    await asyncio.sleep(0.1)


# ── Test 1: Input.dispatchMouseEvent (mouseWheel) ───────────────────────

async def test_dispatch_mouse_event(page, cdp, distance: float = 700):
    """Dispatch wheel events via CDP Input.dispatchMouseEvent.

    This produces the correct deltaY (175) but may not produce smooth scroll.
    """
    print(f"\n{'='*60}")
    print(f"TEST 1: Input.dispatchMouseEvent — {distance}px")
    print(f"  Expected: 1 wheel event per notch (deltaY={REAL_MOUSE_DELTA_Y})")
    print(f"{'='*60}")

    await reset_scroll(page)

    notches = max(1, round(distance / 100))  # 100px per notch
    print(f"  Dispatching {notches} wheel events, deltaY=-{REAL_MOUSE_DELTA_Y} each")

    t0 = time.perf_counter()
    for i in range(notches):
        await cdp.send("Input.dispatchMouseEvent", {
            "type": "mouseWheel",
            "x": 540,
            "y": 350,
            "deltaX": 0,
            "deltaY": -REAL_MOUSE_DELTA_Y,
            "modifiers": 0,
        })
        if i < notches - 1:
            await asyncio.sleep(0.07)  # 70ms between notches (real mouse timing)

    # Wait for any animation to complete
    await asyncio.sleep(1.5)
    elapsed = time.perf_counter() - t0

    events = await get_events(page)
    scroll_y = await page.evaluate("window.scrollY")

    print(f"\n  Results:")
    print(f"    scrollY:          {scroll_y:.1f}px")
    print(f"    wheel events:     {len(events['wheels'])}")
    print(f"    scroll events:    {len(events['scrolls'])}")
    print(f"    elapsed:          {elapsed:.3f}s")

    if events['wheels']:
        print(f"\n  Wheel deltaYs: {[fr"{w['deltaY']:.1f}" for w in events['wheels'][:10]]}")

    scroll_events = [s for s in events['scrolls'] if s['type'] == 'scroll']
    if scroll_events:
        print(f"  Scroll deltaYs: {[fr"{s['deltaY']:.1f}r" for s in scroll_events[:15]]}")

    has_start = any(s['type'] == 'scrollstart' for s in events['scrolls'])
    has_end = any(s['type'] == 'scrollend' for s in events['scrolls'])
    print(f"  Has scrollstart:   {has_start}")
    print(f"  Has scrollend:     {has_end}")

    return events


# ── Test 2: Input.synthesizeScrollGesture (current approach) ────────────

async def test_synthesize_scroll_gesture(page, cdp, distance: float = 700):
    """Use Input.synthesizeScrollGesture — produces smooth scroll but wrong deltaY."""
    print(f"\n{'='*60}")
    print(f"TEST 2: Input.synthesizeScrollGesture — {distance}px")
    print(f"  Expected: smooth scroll animation, but subdivided wheel events")
    print(f"{'='*60}")

    await reset_scroll(page)

    print(f"  Sending single gesture with yDistance=-{distance}")

    t0 = time.perf_counter()
    await cdp.send("Input.synthesizeScrollGesture", {
        "x": 540,
        "y": 350,
        "xDistance": 0,
        "yDistance": -distance,
        "gestureSourceType": "mouse",
    })

    await asyncio.sleep(2.0)
    elapsed = time.perf_counter() - t0

    events = await get_events(page)
    scroll_y = await page.evaluate("window.scrollY")

    print(f"\n  Results:")
    print(f"    scrollY:          {scroll_y:.1f}px")
    print(f"    wheel events:     {len(events['wheels'])}")
    print(f"    scroll events:    {len(events['scrolls'])}")
    print(f"    elapsed:          {elapsed:.3f}s")

    if events['wheels']:
        print(f"\n  Wheel deltaYs: {[fr"{w['deltaY']:.1f}" for w in events['wheels'][:10]]}")

    scroll_events = [s for s in events['scrolls'] if s['type'] == 'scroll']
    if scroll_events:
        print(f"  Scroll deltaYs: {[fr"{s['deltaY']:.1f}" for s in scroll_events[:15]]}")

    has_start = any(s['type'] == 'scrollstart' for s in events['scrolls'])
    has_end = any(s['type'] == 'scrollend' for s in events['scrolls'])
    print(f"  Has scrollstart:   {has_start}")
    print(f"  Has scrollend:     {has_end}")

    return events


# ── Test 3: Multiple dispatchMouseEvent at rapid intervals ──────────────

async def test_rapid_dispatch(page, cdp, distance: float = 700):
    """Dispatch many wheel events rapidly — does Chromium coalesce into fling?"""
    print(f"\n{'='*60}")
    print(f"TEST 3: Rapid dispatchMouseEvent — {distance}px")
    print(f"  Testing if Chromium coalesces rapid wheel events into smooth scroll")
    print(f"{'='*60}")

    await reset_scroll(page)

    notches = max(1, round(distance / 100))
    # Fire all at once with minimal delay — does Chromium batch them?
    print(f"  Dispatching {notches} wheel events with 10ms gap")

    t0 = time.perf_counter()
    for i in range(notches):
        await cdp.send("Input.dispatchMouseEvent", {
            "type": "mouseWheel",
            "x": 540,
            "y": 350,
            "deltaX": 0,
            "deltaY": -REAL_MOUSE_DELTA_Y,
            "modifiers": 0,
        })
        await asyncio.sleep(0.01)  # 10ms — rapid fire

    await asyncio.sleep(2.0)
    elapsed = time.perf_counter() - t0

    events = await get_events(page)
    scroll_y = await page.evaluate("window.scrollY")

    print(f"\n  Results:")
    print(f"    scrollY:          {scroll_y:.1f}px")
    print(f"    wheel events:     {len(events['wheels'])}")
    print(f"    scroll events:    {len(events['scrolls'])}")
    print(f"    elapsed:          {elapsed:.3f}s")

    scroll_events = [s for s in events['scrolls'] if s['type'] == 'scroll']
    if scroll_events:
        print(f"  Scroll deltaYs: {[fr"{s['deltaY']:.1f}" for s in scroll_events[:15]]}")

    has_start = any(s['type'] == 'scrollstart' for s in events['scrolls'])
    has_end = any(s['type'] == 'scrollend' for s in events['scrolls'])
    print(f"  Has scrollstart:   {has_start}")
    print(f"  Has scrollend:     {has_end}")

    return events


# ── Test 4: Combined — dispatch wheel + synthesize gesture ──────────────

async def test_combined(page, cdp, distance: float = 700):
    """Dispatch wheel event for correct deltaY, then synthesize gesture for smooth scroll."""
    print(f"\n{'='*60}")
    print(f"TEST 4: Combined — wheel event + synthesize gesture — {distance}px")
    print(f"  1. Dispatch 1 wheel event (deltaY={REAL_MOUSE_DELTA_Y})")
    print(f"  2. Then synthesizeScrollGesture for smooth animation")
    print(f"{'='*60}")

    await reset_scroll(page)

    t0 = time.perf_counter()

    # Step 1: Dispatch one wheel event for the correct deltaY
    await cdp.send("Input.dispatchMouseEvent", {
        "type": "mouseWheel",
        "x": 540,
        "y": 350,
        "deltaX": 0,
        "deltaY": -REAL_MOUSE_DELTA_Y,
        "modifiers": 0,
    })
    print(f"  [1] Wheel event dispatched (deltaY=-{REAL_MOUSE_DELTA_Y})")
    await asyncio.sleep(0.05)

    # Step 2: Synthesize scroll gesture for smooth animation
    await cdp.send("Input.synthesizeScrollGesture", {
        "x": 540,
        "y": 350,
        "xDistance": 0,
        "yDistance": -distance,
        "gestureSourceType": "mouse",
    })
    print(f"  [2] Gesture dispatched (yDistance=-{distance})")

    await asyncio.sleep(2.5)
    elapsed = time.perf_counter() - t0

    events = await get_events(page)
    scroll_y = await page.evaluate("window.scrollY")

    print(f"\n  Results:")
    print(f"    scrollY:          {scroll_y:.1f}px")
    print(f"    wheel events:     {len(events['wheels'])}")
    print(f"    scroll events:    {len(events['scrolls'])}")
    print(f"    elapsed:          {elapsed:.3f}s")

    if events['wheels']:
        print(f"\n  First wheel deltaY: {events['wheels'][0]['deltaY']:.1f}")
        print(f"  All wheel deltaYs: {[fr"{w['deltaY']:.1f}" for w in events['wheels'][:10]]}")

    scroll_events = [s for s in events['scrolls'] if s['type'] == 'scroll']
    if scroll_events:
        print(f"  Scroll deltaYs: {[fr"{s['deltaY']:.1f}" for s in scroll_events[:15]]}")

    has_start = any(s['type'] == 'scrollstart' for s in events['scrolls'])
    has_end = any(s['type'] == 'scrollend' for s in events['scrolls'])
    print(f"  Has scrollstart:   {has_start}")
    print(f"  Has scrollend:     {has_end}")

    return events


# ── Test 5: Real mouse reference (manual) ───────────────────────────────

async def test_reference(page, distance: float = 700):
    """Print the real mouse reference pattern for comparison."""
    print(f"\n{'='*60}")
    print(f"REFERENCE: Real mouse pattern (from your logs)")
    print(f"{'='*60}")
    print(f"  Wheel events:  7 (deltaY=175.0 each)")
    print(f"  Scroll events: 12 (deltaY varies: 1.7 → 115.4 → 8.0)")
    print(f"  Pattern:       WHEEL → SCROLL START → 12 scrolls → SCROLL END")
    print(f"  Total scroll:  ~700px")
    print(f"  Timing:        50-100ms between wheel notches")


# ── Summary comparison ──────────────────────────────────────────────────

def print_comparison(results: dict):
    """Print side-by-side comparison of all methods."""
    print(f"\n{'='*60}")
    print(f"COMPARISON SUMMARY")
    print(f"{'='*60}")

    ref_wheels = 7
    ref_scrolls = 12
    ref_deltaY = 175.0

    header = f"{'Method':<35} {'Wheels':>6} {'Scrolls':>7} {'First ΔY':>9} {'scrollY':>8}"
    print(f"\n{header}")
    print("-" * len(header))

    for name, evts in results.items():
        wheels = len(evts.get('wheels', []))
        scrolls = len([s for s in evts.get('scrolls', []) if s.get('type') == 'scroll'])
        first_delta = evts['wheels'][0]['deltaY'] if evts.get('wheels') else 0
        last_scroll = evts['scrolls'][-1]['scrollY'] if evts.get('scrolls') else 0
        print(f"  {name:<33} {wheels:>6} {scrolls:>7} {first_delta:>9.1f} {last_scroll:>8.1f}")

    print(f"  {'REAL MOUSE (ref)':<33} {ref_wheels:>6} {ref_scrolls:>7} {ref_deltaY:>9.1f} {'700':>8}")


# ── Main ────────────────────────────────────────────────────────────────

async def main():
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            headless=False,
            args=[
                "--window-position=0,32",
                "--auto-open-devtools-for-tabs",
            ],
        )
        context = await browser.new_context(
            viewport={"width": 1080, "height": 700},
            timezone_id="America/New_York",
        )

        page = await context.new_page()
        await page.goto(TEST_PAGE)
        await asyncio.sleep(1.0)

        # Setup event listeners
        await setup_listeners(page)

        # Get a CDP session
        cdp = await context.new_cdp_session(page)

        results = {}

        # Run all tests
        results["dispatchMouseEvent"] = await test_dispatch_mouse_event(page, cdp, distance=700)
        await asyncio.sleep(1.0)

        results["synthesizeScrollGesture"] = await test_synthesize_scroll_gesture(page, cdp, distance=700)
        await asyncio.sleep(1.0)

        results["rapid dispatch (10ms)"] = await test_rapid_dispatch(page, cdp, distance=700)
        await asyncio.sleep(1.0)

        results["combined (wheel+gesture)"] = await test_combined(page, cdp, distance=700)

        # Reference
        await test_reference(page, distance=700)

        # Summary
        print_comparison(results)

        print(f"\n{'='*60}")
        print("All tests complete. Check browser console for detailed output.")
        print(f"{'='*60}")

        input("\nPress Enter to close browser...")
        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
