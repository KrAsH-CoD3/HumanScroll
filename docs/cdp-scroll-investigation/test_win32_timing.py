"""Find the timing sweet spot — 7 notches at various delays.

Goal: find the delay between notches where Chromium coalesces
into ~12 scroll events (matching real mouse behavior).
"""

from __future__ import annotations

import asyncio
import ctypes
import time
from ctypes import wintypes

from patchright.async_api import async_playwright


TEST_PAGE = r"C:\Users\KrAsHeD\Documents\C0d3\StealthCursor\tests\html\test_page.html"

WM_MOUSEWHEEL = 0x020A
WHEEL_DELTA = 120
user32 = ctypes.windll.user32


def ensure_foreground(hwnd):
    user32.SetForegroundWindow(hwnd)
    user32.keybd_event(0x12, 0, 0, 0)
    user32.SetForegroundWindow(hwnd)
    user32.keybd_event(0x12, 0, 2, 0)


def send_notch(hwnd):
    point = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(point))
    lparam = (point.y << 16) | (point.x & 0xFFFF)
    wparam = ctypes.c_int32(-1 * WHEEL_DELTA).value << 16
    user32.PostMessageW(hwnd, WM_MOUSEWHEEL, wparam, lparam)


async def setup_listeners(page):
    await page.evaluate("""() => {
        window.__wheelEvents = [];
        window.__scrollEvents = [];
        window.addEventListener('wheel', (e) => {
            window.__wheelEvents.push({ deltaY: e.deltaY, scrollY: window.scrollY, isTrusted: e.isTrusted });
        }, { passive: true });
        let isScrolling = false;
        let lastY = window.scrollY;
        window.addEventListener('scroll', () => {
            if (!isScrolling) { isScrolling = true; window.__scrollEvents.push({ type: 'scrollstart', scrollY: window.scrollY }); }
            const currentY = window.scrollY;
            window.__scrollEvents.push({ type: 'scroll', deltaY: currentY - lastY, scrollY: currentY });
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


async def test_timing(page, hwnd, delay_ms: float):
    """Send 7 notches with given delay, return event counts."""
    ensure_foreground(hwnd)
    await asyncio.sleep(0.2)
    await reset_scroll(page)

    t0 = time.perf_counter()
    for i in range(7):
        send_notch(hwnd)
        if i < 6:
            await asyncio.sleep(delay_ms / 1000.0)
    await asyncio.sleep(2.5)
    elapsed = time.perf_counter() - t0

    events = await get_events(page)
    scroll_y = events['scrolls'][-1]['scrollY'] if events.get('scrolls') else 0
    scroll_events = [s for s in events['scrolls'] if s['type'] == 'scroll']
    wheels = len(events['wheels'])
    scrolls = len(scroll_events)
    trusted = sum(1 for w in events['wheels'] if w.get('isTrusted'))

    # Get scroll profile for first few events
    profile = [f"{s['deltaY']:.1f}" for s in scroll_events[:8]]

    return {
        'wheels': wheels,
        'scrolls': scrolls,
        'scroll_y': scroll_y,
        'trusted': trusted,
        'profile': profile,
        'elapsed': elapsed,
        'all_events': events,
    }


async def main():
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            headless=False,
            args=["--window-position=0,0", "--window-size=1080,700",
                  "--allow-file-access-from-files"],
        )
        context = await browser.new_context(
            viewport={"width": 1080, "height": 700},
            timezone_id="America/New_York",
        )

        page = await context.new_page()
        await page.goto(TEST_PAGE)
        await asyncio.sleep(2.0)

        await setup_listeners(page)
        hwnd = user32.GetForegroundWindow()
        ensure_foreground(hwnd)
        await asyncio.sleep(1.0)

        print(f"\n{'='*70}")
        print("TIMING SWEEP — 7 notches at various delays")
        print(f"{'='*70}")
        print(f"  Goal: find delay where scroll count ≈ 12 (real mouse)")
        print(f"  Reference: 7 wheels + 12 scrolls for 700px")

        # Test delays from 0ms to 50ms in small steps
        delays = [0, 1, 2, 3, 5, 7, 10, 12, 15, 18, 20, 25, 30, 35, 40, 45, 50]

        header = f"  {'Delay':>6} {'Wheels':>6} {'Scrolls':>7} {'scrollY':>8} {'Trusted':>7}  {'Profile (first 8)'}"
        print(f"\n{header}")
        print(f"  {'-'*66}")

        results = []
        for delay in delays:
            r = await test_timing(page, hwnd, delay)
            results.append((delay, r))
            profile_str = ', '.join(r['profile'])
            print(f"  {delay:>4}ms {r['wheels']:>6} {r['scrolls']:>7} {r['scroll_y']:>8.0f} {r['trusted']:>7}  {profile_str}")
            await asyncio.sleep(0.5)

        # Find closest to 12 scrolls
        print(f"\n  {'REAL MOUSE':>6} {'7':>6} {'12':>7} {'700':>8} {'7':>7}")

        closest = min(results, key=lambda x: abs(x[1]['scrolls'] - 12))
        print(f"\n  CLOSEST TO 12 SCROLLS: {closest[0]}ms delay → {closest[1]['scrolls']} scrolls")

        # Also find where wheel count = 7 (all notches delivered)
        perfect_wheels = [(d, r) for d, r in results if r['wheels'] == 7]
        if perfect_wheels:
            closest_perfect = min(perfect_wheels, key=lambda x: abs(x[1]['scrolls'] - 12))
            print(f"  CLOSEST (7 wheels):    {closest_perfect[0]}ms delay → {closest_perfect[1]['scrolls']} scrolls")

        # Print the best profile in detail
        print(f"\n{'='*70}")
        print(f"BEST MATCH: {closest[0]}ms delay")
        print(f"{'='*70}")
        all_events = closest[1]['all_events']
        scroll_events = [s for s in all_events['scrolls'] if s['type'] == 'scroll']
        print(f"  Wheels: {closest[1]['wheels']} (all deltaY=175)")
        print(f"  Scrolls: {closest[1]['scrolls']}")
        profile = [f"{s['deltaY']:.1f}" for s in scroll_events]
        print(f"  Full scroll profile:")
        for i in range(0, len(profile), 12):
            chunk = profile[i:i+12]
            print(f"    [{i:2d}-{i+len(chunk)-1:2d}]: {', '.join(chunk)}")

        print(f"\n{'='*70}")
        print("Done.")
        print(f"{'='*70}")

        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
