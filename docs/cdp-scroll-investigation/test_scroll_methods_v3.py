"""Test v3: Can we reduce scroll event count to match real mouse?

Hypothesis: fewer, larger gesture calls with longer delays between them
might produce fewer scroll events per gesture, closer to the 12-event
pattern of real mouse.

Also tests: what if we use very small yDistance per gesture?
"""

from __future__ import annotations

import asyncio
import time

from patchright.async_api import async_playwright


TEST_PAGE = r"C:\Users\KrAsHeD\Documents\C0d3\StealthCursor\tests\html\test_page.html"


async def setup_listeners(page):
    await page.evaluate("""() => {
        window.__wheelEvents = [];
        window.__scrollEvents = [];

        window.addEventListener('wheel', (e) => {
            window.__wheelEvents.push({
                deltaY: e.deltaY,
                scrollY: window.scrollY,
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


def print_result(name, events, elapsed):
    scroll_y = 0
    if events['scrolls']:
        scroll_y = events['scrolls'][-1]['scrollY']
    scroll_events = [s for s in events['scrolls'] if s['type'] == 'scroll']
    has_start = any(s['type'] == 'scrollstart' for s in events['scrolls'])
    has_end = any(s['type'] == 'scrollend' for s in events['scrolls'])

    print(f"\n  {name}")
    print(f"    scrollY:       {scroll_y:.0f}px")
    print(f"    wheel events:  {len(events['wheels'])}")
    print(f"    scroll events: {len(scroll_events)}")
    print(f"    scrollstart:   {has_start}  scrollend: {has_end}")
    print(f"    elapsed:       {elapsed:.2f}s")

    if events['wheels']:
        d = [w['deltaY'] for w in events['wheels']]
        print(f"    wheel deltaY:  {min(d):.1f} to {max(d):.1f}")
    if scroll_events:
        d = [s['deltaY'] for s in scroll_events]
        print(f"    scroll deltaY: {min(d):.1f} to {max(d):.1f}")
        profile = [f"{s['deltaY']:.1f}" for s in scroll_events]
        print(f"    profile:       {profile[:25]}{'...' if len(profile) > 25 else ''}")
    return events


# ── Test A: Single gesture (baseline) ────────────────────────────────────

async def test_A(page, cdp):
    print(f"\n{'='*64}")
    print("A: Single gesture 700px (baseline)")
    print(f"{'='*64}")
    await reset_scroll(page)
    t0 = time.perf_counter()
    await cdp.send("Input.synthesizeScrollGesture", {
        "x": 540, "y": 350,
        "xDistance": 0, "yDistance": -700,
        "gestureSourceType": "mouse",
    })
    await asyncio.sleep(2.5)
    return print_result("A", await get_events(page), time.perf_counter() - t0)


# ── Test F: 2 large gestures with long delay ─────────────────────────────

async def test_F(page, cdp):
    """2 gestures × 350px with 200ms delay between."""
    print(f"\n{'='*64}")
    print("F: 2 gestures × 350px, 200ms apart")
    print(f"{'='*64}")
    await reset_scroll(page)
    t0 = time.perf_counter()
    for i in range(2):
        await cdp.send("Input.synthesizeScrollGesture", {
            "x": 540, "y": 350,
            "xDistance": 0, "yDistance": -350,
            "gestureSourceType": "mouse",
        })
        if i < 1:
            await asyncio.sleep(0.2)
    await asyncio.sleep(2.5)
    return print_result("F", await get_events(page), time.perf_counter() - t0)


# ── Test G: 3 gestures with long delays ──────────────────────────────────

async def test_G(page, cdp):
    """3 gestures × 233px with 300ms delay."""
    print(f"\n{'='*64}")
    print("G: 3 gestures × 233px, 300ms apart")
    print(f"{'='*64}")
    await reset_scroll(page)
    t0 = time.perf_counter()
    for i in range(3):
        await cdp.send("Input.synthesizeScrollGesture", {
            "x": 540, "y": 350,
            "xDistance": 0, "yDistance": -233,
            "gestureSourceType": "mouse",
        })
        if i < 2:
            await asyncio.sleep(0.3)
    await asyncio.sleep(2.5)
    return print_result("G", await get_events(page), time.perf_counter() - t0)


# ── Test H: 7 gestures × 100px (one per notch) with 150ms delay ─────────

async def test_H(page, cdp):
    """7 gestures × 100px with 150ms delay — simulating real mouse notches."""
    print(f"\n{'='*64}")
    print("H: 7 gestures × 100px, 150ms apart (notch simulation)")
    print(f"{'='*64}")
    await reset_scroll(page)
    t0 = time.perf_counter()
    for i in range(7):
        await cdp.send("Input.synthesizeScrollGesture", {
            "x": 540, "y": 350,
            "xDistance": 0, "yDistance": -100,
            "gestureSourceType": "mouse",
        })
        if i < 6:
            await asyncio.sleep(0.15)
    await asyncio.sleep(2.5)
    return print_result("H", await get_events(page), time.perf_counter() - t0)


# ── Test I: Single gesture with very small distance ──────────────────────

async def test_I(page, cdp):
    """Single gesture 100px — how many events does one notch produce?"""
    print(f"\n{'='*64}")
    print("I: Single gesture 100px (one notch only)")
    print(f"{'='*64}")
    await reset_scroll(page)
    t0 = time.perf_counter()
    await cdp.send("Input.synthesizeScrollGesture", {
        "x": 540, "y": 350,
        "xDistance": 0, "yDistance": -100,
        "gestureSourceType": "mouse",
    })
    await asyncio.sleep(2.0)
    return print_result("I", await get_events(page), time.perf_counter() - t0)


# ── Test J: Single gesture 200px ─────────────────────────────────────────

async def test_J(page, cdp):
    """Single gesture 200px."""
    print(f"\n{'='*64}")
    print("J: Single gesture 200px")
    print(f"{'='*64}")
    await reset_scroll(page)
    t0 = time.perf_counter()
    await cdp.send("Input.synthesizeScrollGesture", {
        "x": 540, "y": 350,
        "xDistance": 0, "yDistance": -200,
        "gestureSourceType": "mouse",
    })
    await asyncio.sleep(2.0)
    return print_result("J", await get_events(page), time.perf_counter() - t0)


# ── Test K: Single gesture 350px ─────────────────────────────────────────

async def test_K(page, cdp):
    """Single gesture 350px."""
    print(f"\n{'='*64}")
    print("K: Single gesture 350px")
    print(f"{'='*64}")
    await reset_scroll(page)
    t0 = time.perf_counter()
    await cdp.send("Input.synthesizeScrollGesture", {
        "x": 540, "y": 350,
        "xDistance": 0, "yDistance": -350,
        "gestureSourceType": "mouse",
    })
    await asyncio.sleep(2.0)
    return print_result("K", await get_events(page), time.perf_counter() - t0)


# ── Summary ──────────────────────────────────────────────────────────────

def print_summary(results: dict):
    print(f"\n{'='*64}")
    print("SUMMARY — scroll events per gesture distance")
    print(f"{'='*64}")
    header = f"  {'Test':<35} {'Dist':>5} {'Wheels':>6} {'Scrolls':>7} {'Evt/100px':>9}"
    print(header)
    print("  " + "-" * 62)
    for name, (evts, dist) in results.items():
        wheels = len(evts.get('wheels', []))
        scrolls = len([s for s in evts.get('scrolls', []) if s.get('type') == 'scroll'])
        per100 = scrolls / (dist / 100) if dist > 0 else 0
        print(f"  {name:<35} {dist:>4}px {wheels:>6} {scrolls:>7} {per100:>8.1f}")
    print(f"  {'REAL MOUSE (ref)':<35} {'700':>4}px {'7':>6} {'12':>7} {'1.7':>8}")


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

        results = {}

        evts = await test_A(page, cdp)
        results["A: Single 700px"] = (evts, 700)
        await asyncio.sleep(1.0)

        evts = await test_I(page, cdp)
        results["I: Single 100px"] = (evts, 100)
        await asyncio.sleep(1.0)

        evts = await test_J(page, cdp)
        results["J: Single 200px"] = (evts, 200)
        await asyncio.sleep(1.0)

        evts = await test_K(page, cdp)
        results["K: Single 350px"] = (evts, 350)
        await asyncio.sleep(1.0)

        evts = await test_F(page, cdp)
        results["F: 2×350px 200ms"] = (evts, 700)
        await asyncio.sleep(1.0)

        evts = await test_G(page, cdp)
        results["G: 3×233px 300ms"] = (evts, 700)
        await asyncio.sleep(1.0)

        evts = await test_H(page, cdp)
        results["H: 7×100px 150ms"] = (evts, 700)

        print_summary(results)

        print(f"\n{'='*64}")
        print("Done.")
        print(f"{'='*64}")

        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
