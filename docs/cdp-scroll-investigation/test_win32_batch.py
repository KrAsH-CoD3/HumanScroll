"""Test Win32 batch notch scrolling — simulating real human flick behavior.

Real users don't scroll notch-by-notch. They do a rapid flick of multiple
notches, then the browser's fling animation handles the rest.

Test: send N notches at various intervals and compare the event pattern
to the real mouse reference.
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


def get_hwnd():
    return user32.GetForegroundWindow()


def send_notch(hwnd):
    """Send 1 WM_MOUSEWHEEL notch (scroll down)."""
    point = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(point))
    lparam = (point.y << 16) | (point.x & 0xFFFF)
    wparam = (-1 * WHEEL_DELTA) << 16  # negative = scroll down
    user32.PostMessageW(hwnd, WM_MOUSEWHEEL, wparam, lparam)


def send_batch_sync(hwnd, count: int):
    """Send N notches in rapid succession (no delay — OS queues them)."""
    for _ in range(count):
        send_notch(hwnd)


async def send_batch_async(hwnd, count: int, delay_ms: float):
    """Send N notches with async delay between them (doesn't block event loop)."""
    for i in range(count):
        send_notch(hwnd)
        if i < count - 1:
            await asyncio.sleep(delay_ms / 1000.0)


async def setup_listeners(page):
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


def print_result(name, events, elapsed):
    scroll_y = 0
    if events['scrolls']:
        scroll_y = events['scrolls'][-1]['scrollY']
    scroll_events = [s for s in events['scrolls'] if s['type'] == 'scroll']
    has_start = any(s['type'] == 'scrollstart' for s in events['scrolls'])
    has_end = any(s['type'] == 'scrollend' for s in events['scrolls'])

    wheels = len(events['wheels'])
    scrolls = len(scroll_events)
    trusted = sum(1 for w in events['wheels'] if w.get('isTrusted'))

    print(f"\n  {name}")
    print(f"    scrollY:       {scroll_y:.0f}px")
    print(f"    wheel events:  {wheels}  (trusted: {trusted})")
    print(f"    scroll events: {scrolls}")
    print(f"    scrollstart:   {has_start}  scrollend: {has_end}")
    print(f"    elapsed:       {elapsed:.2f}s")

    if events['wheels']:
        d = [w['deltaY'] for w in events['wheels']]
        print(f"    wheel deltaY:  {[f'{v:.1f}' for v in d[:15]]}")
    if scroll_events:
        d = [s['deltaY'] for s in scroll_events]
        profile = [f"{v:.1f}" for v in d]
        print(f"    scroll profile ({scrolls} events):")
        # Print in rows of 10
        for i in range(0, len(profile), 10):
            chunk = profile[i:i+10]
            print(f"      [{i:2d}-{i+len(chunk)-1:2d}]: {', '.join(chunk)}")

    return events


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
        hwnd = get_hwnd()
        user32.SetForegroundWindow(hwnd)
        await asyncio.sleep(0.5)

        print(f"\n{'='*64}")
        print("BATCH NOTCH SCROLL TESTS")
        print(f"{'='*64}")
        print("Reference: Real mouse → 7 wheels (deltaY=175) + 12 scrolls")

        results = {}

        # ── Test 1: 3 notches × 30ms ────────────────────────────────
        print(f"\n{'─'*64}")
        print("1: 3 notches × 30ms (small flick)")
        print(f"{'─'*64}")
        await reset_scroll(page)
        t0 = time.perf_counter()
        await send_batch_async(hwnd, 3, 30)
        await asyncio.sleep(2.5)
        evts = await get_events(page)
        results["3×30ms"] = print_result("3 notches × 30ms", evts, time.perf_counter() - t0)
        await asyncio.sleep(1.0)

        # ── Test 2: 5 notches × 25ms ────────────────────────────────
        print(f"\n{'─'*64}")
        print("2: 5 notches × 25ms (medium flick)")
        print(f"{'─'*64}")
        await reset_scroll(page)
        t0 = time.perf_counter()
        await send_batch_async(hwnd, 5, 25)
        await asyncio.sleep(2.5)
        evts = await get_events(page)
        results["5×25ms"] = print_result("5 notches × 25ms", evts, time.perf_counter() - t0)
        await asyncio.sleep(1.0)

        # ── Test 3: 7 notches × 20ms ────────────────────────────────
        print(f"\n{'─'*64}")
        print("3: 7 notches × 20ms (fast flick)")
        print(f"{'─'*64}")
        await reset_scroll(page)
        t0 = time.perf_counter()
        await send_batch_async(hwnd, 7, 20)
        await asyncio.sleep(2.5)
        evts = await get_events(page)
        results["7×20ms"] = print_result("7 notches × 20ms", evts, time.perf_counter() - t0)
        await asyncio.sleep(1.0)

        # ── Test 4: 7 notches × 10ms (very fast) ────────────────────
        print(f"\n{'─'*64}")
        print("4: 7 notches × 10ms (very fast flick)")
        print(f"{'─'*64}")
        await reset_scroll(page)
        t0 = time.perf_counter()
        await send_batch_async(hwnd, 7, 10)
        await asyncio.sleep(2.5)
        evts = await get_events(page)
        results["7×10ms"] = print_result("7 notches × 10ms", evts, time.perf_counter() - t0)
        await asyncio.sleep(1.0)

        # ── Test 5: 10 notches × 15ms ───────────────────────────────
        print(f"\n{'─'*64}")
        print("5: 10 notches × 15ms (long flick)")
        print(f"{'─'*64}")
        await reset_scroll(page)
        t0 = time.perf_counter()
        await send_batch_async(hwnd, 10, 15)
        await asyncio.sleep(2.5)
        evts = await get_events(page)
        results["10×15ms"] = print_result("10 notches × 15ms", evts, time.perf_counter() - t0)
        await asyncio.sleep(1.0)

        # ── Test 6: 5 notches × 50ms (slow deliberate) ──────────────
        print(f"\n{'─'*64}")
        print("6: 5 notches × 50ms (slow deliberate scroll)")
        print(f"{'─'*64}")
        await reset_scroll(page)
        t0 = time.perf_counter()
        await send_batch_async(hwnd, 5, 50)
        await asyncio.sleep(2.5)
        evts = await get_events(page)
        results["5×50ms"] = print_result("5 notches × 50ms", evts, time.perf_counter() - t0)
        await asyncio.sleep(1.0)

        # ── Test 7: 7 notches × 50ms (realistic mouse scroll) ───────
        print(f"\n{'─'*64}")
        print("7: 7 notches × 50ms (realistic mouse scroll)")
        print(f"{'─'*64}")
        await reset_scroll(page)
        t0 = time.perf_counter()
        await send_batch_async(hwnd, 7, 50)
        await asyncio.sleep(2.5)
        evts = await get_events(page)
        results["7×50ms"] = print_result("7 notches × 50ms", evts, time.perf_counter() - t0)
        await asyncio.sleep(1.0)

        # ── Test 8: 3 notches × 100ms (slow deliberate) ─────────────
        print(f"\n{'─'*64}")
        print("8: 3 notches × 100ms (slow deliberate)")
        print(f"{'─'*64}")
        await reset_scroll(page)
        t0 = time.perf_counter()
        await send_batch_async(hwnd, 3, 100)
        await asyncio.sleep(2.5)
        evts = await get_events(page)
        results["3×100ms"] = print_result("3 notches × 100ms", evts, time.perf_counter() - t0)

        # ── Summary ──────────────────────────────────────────────────
        print(f"\n{'='*64}")
        print("SUMMARY")
        print(f"{'='*64}")
        header = f"  {'Config':<20} {'Wheels':>6} {'Scrolls':>7} {'scrollY':>8} {'Trusted':>7}"
        print(f"\n{header}")
        print(f"  {'-'*50}")
        for name, evts in results.items():
            w = len(evts.get('wheels', []))
            s = len([e for e in evts.get('scrolls', []) if e.get('type') == 'scroll'])
            sy = evts['scrolls'][-1]['scrollY'] if evts.get('scrolls') else 0
            t = sum(1 for e in evts.get('wheels', []) if e.get('isTrusted'))
            print(f"  {name:<20} {w:>6} {s:>7} {sy:>8.0f} {t:>7}")
        print(f"  {'REAL MOUSE':<20} {'7':>6} {'12':>7} {'700':>8} {'7':>7}")

        print(f"\n{'='*64}")
        print("Done.")
        print(f"{'='*64}")

        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
