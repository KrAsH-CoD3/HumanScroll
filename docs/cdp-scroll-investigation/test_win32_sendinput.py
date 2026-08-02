"""Test Win32 SendInput for batch wheel events.

PostMessageW may not reliably deliver batch messages to Chromium.
SendInput goes through the hardware input queue — the same path
as real mouse events.
"""

from __future__ import annotations

import asyncio
import ctypes
import struct
import time
from ctypes import wintypes

from patchright.async_api import async_playwright


TEST_PAGE = r"C:\Users\KrAsHeD\Documents\C0d3\StealthCursor\tests\html\test_page.html"

# Win32 constants
INPUT_MOUSE = 0
MOUSEEVENTF_WHEEL = 0x0800
WHEEL_DELTA = 120

user32 = ctypes.windll.user32


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class INPUT(ctypes.Structure):
    class _INPUT(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT)]
    _fields_ = [
        ("type", wintypes.DWORD),
        ("_input", _INPUT),
    ]


def send_wheel_input(delta_notches: int):
    """Send a wheel event via SendInput — hardware input queue."""
    inp = INPUT()
    inp.type = INPUT_MOUSE
    inp._input.mi.mouseData = delta_notches * WHEEL_DELTA
    inp._input.mi.dwFlags = MOUSEEVENTF_WHEEL
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def send_batch_sync(count: int):
    """Send N wheel events synchronously via SendInput."""
    for _ in range(count):
        send_wheel_input(-1)  # -1 = scroll down


async def send_batch_async(count: int, delay_ms: float):
    """Send N wheel events with async delay between them."""
    for i in range(count):
        send_wheel_input(-1)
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

        # Focus browser window
        hwnd = user32.GetForegroundWindow()
        user32.SetForegroundWindow(hwnd)
        await asyncio.sleep(0.5)

        print(f"\n{'='*64}")
        print("SendInput BATCH WHEEL TESTS")
        print(f"{'='*64}")
        print("Using SendInput (hardware input queue) instead of PostMessageW")
        print("Reference: Real mouse → 7 wheels (deltaY=175) + 12 scrolls")

        results = {}

        # ── Test 1: Single notch (baseline) ─────────────────────────
        print(f"\n{'─'*64}")
        print("1: Single notch (baseline)")
        print(f"{'─'*64}")
        await reset_scroll(page)
        t0 = time.perf_counter()
        send_wheel_input(-1)
        await asyncio.sleep(2.5)
        evts = await get_events(page)
        results["1 notch"] = print_result("1 notch", evts, time.perf_counter() - t0)
        await asyncio.sleep(1.0)

        # ── Test 2: 7 notches sync (no delay) ──────────────────────
        print(f"\n{'─'*64}")
        print("2: 7 notches sync (no delay — rapid fire)")
        print(f"{'─'*64}")
        await reset_scroll(page)
        t0 = time.perf_counter()
        send_batch_sync(7)
        await asyncio.sleep(2.5)
        evts = await get_events(page)
        results["7 sync"] = print_result("7 notches sync", evts, time.perf_counter() - t0)
        await asyncio.sleep(1.0)

        # ── Test 3: 7 notches × 10ms async ─────────────────────────
        print(f"\n{'─'*64}")
        print("3: 7 notches × 10ms (fast flick)")
        print(f"{'─'*64}")
        await reset_scroll(page)
        t0 = time.perf_counter()
        await send_batch_async(7, 10)
        await asyncio.sleep(2.5)
        evts = await get_events(page)
        results["7×10ms"] = print_result("7 × 10ms", evts, time.perf_counter() - t0)
        await asyncio.sleep(1.0)

        # ── Test 4: 7 notches × 20ms async ─────────────────────────
        print(f"\n{'─'*64}")
        print("4: 7 notches × 20ms")
        print(f"{'─'*64}")
        await reset_scroll(page)
        t0 = time.perf_counter()
        await send_batch_async(7, 20)
        await asyncio.sleep(2.5)
        evts = await get_events(page)
        results["7×20ms"] = print_result("7 × 20ms", evts, time.perf_counter() - t0)
        await asyncio.sleep(1.0)

        # ── Test 5: 7 notches × 50ms async ─────────────────────────
        print(f"\n{'─'*64}")
        print("5: 7 notches × 50ms (realistic)")
        print(f"{'─'*64}")
        await reset_scroll(page)
        t0 = time.perf_counter()
        await send_batch_async(7, 50)
        await asyncio.sleep(2.5)
        evts = await get_events(page)
        results["7×50ms"] = print_result("7 × 50ms", evts, time.perf_counter() - t0)
        await asyncio.sleep(1.0)

        # ── Test 6: 10 notches × 15ms async ────────────────────────
        print(f"\n{'─'*64}")
        print("6: 10 notches × 15ms (long flick)")
        print(f"{'─'*64}")
        await reset_scroll(page)
        t0 = time.perf_counter()
        await send_batch_async(10, 15)
        await asyncio.sleep(2.5)
        evts = await get_events(page)
        results["10×15ms"] = print_result("10 × 15ms", evts, time.perf_counter() - t0)
        await asyncio.sleep(1.0)

        # ── Test 7: 3 notches × 100ms async ────────────────────────
        print(f"\n{'─'*64}")
        print("7: 3 notches × 100ms (slow deliberate)")
        print(f"{'─'*64}")
        await reset_scroll(page)
        t0 = time.perf_counter()
        await send_batch_async(3, 100)
        await asyncio.sleep(2.5)
        evts = await get_events(page)
        results["3×100ms"] = print_result("3 × 100ms", evts, time.perf_counter() - t0)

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
