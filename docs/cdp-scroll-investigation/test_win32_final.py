"""Test Win32 wheel — browser MUST be focused and visible.

Both PostMessageW and SendInput require the browser window to be
in the foreground. SendInput sends to the foreground window, so if
another app is focused, the scroll goes there instead.

This test explicitly focuses the browser before each test.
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
INPUT_MOUSE = 0
MOUSEEVENTF_WHEEL = 0x0800

user32 = ctypes.windll.user32


# ── Win32 helpers ────────────────────────────────────────────────────────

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


def ensure_foreground(hwnd):
    """Force the window to the foreground."""
    user32.SetForegroundWindow(hwnd)
    # Simulate an Alt key press/release to bypass Windows foreground lock
    user32.keybd_event(0x12, 0, 0, 0)       # Alt down
    user32.SetForegroundWindow(hwnd)
    user32.keybd_event(0x12, 0, 2, 0)       # Alt up


def send_postmessage(hwnd, delta_notches: int):
    """Send WM_MOUSEWHEEL via PostMessageW (targets specific HWND)."""
    point = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(point))
    lparam = (point.y << 16) | (point.x & 0xFFFF)
    # wparam: high word = wheel delta, low word = key state
    wparam = ctypes.c_int32(delta_notches * WHEEL_DELTA).value << 16
    user32.PostMessageW(hwnd, WM_MOUSEWHEEL, wparam, lparam)


def send_sendinput(delta_notches: int):
    """Send wheel via SendInput (targets foreground window)."""
    inp = INPUT()
    inp.type = INPUT_MOUSE
    # Two's complement for negative delta
    inp._input.mi.mouseData = ctypes.c_uint32(delta_notches * WHEEL_DELTA & 0xFFFFFFFF).value
    inp._input.mi.dwFlags = MOUSEEVENTF_WHEEL
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


# ── Event capture ────────────────────────────────────────────────────────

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
        for i in range(0, len(profile), 12):
            chunk = profile[i:i+12]
            print(f"      [{i:2d}-{i+len(chunk)-1:2d}]: {', '.join(chunk)}")

    return events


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

        print(f"\n{'='*64}")
        print("WIN32 WHEEL TESTS — browser focused")
        print(f"{'='*64}")
        print(f"  HWND: {hwnd:#x}")
        print(f"  DO NOT MINIMIZE or switch away during tests!")
        print(f"  Reference: Real mouse → 7 wheels (deltaY=175) + 12 scrolls")

        results = {}

        # ── Test A: PostMessageW single notch ───────────────────────
        print(f"\n{'─'*64}")
        print("A: PostMessageW — 1 notch")
        print(f"{'─'*64}")
        ensure_foreground(hwnd)
        await asyncio.sleep(0.3)
        await reset_scroll(page)
        t0 = time.perf_counter()
        send_postmessage(hwnd, -1)
        await asyncio.sleep(2.5)
        evts = await get_events(page)
        results["PM 1 notch"] = print_result("PostMessageW 1 notch", evts, time.perf_counter() - t0)
        await asyncio.sleep(1.0)

        # ── Test B: PostMessageW 7 notches sync ─────────────────────
        print(f"\n{'─'*64}")
        print("B: PostMessageW — 7 notches sync (no delay)")
        print(f"{'─'*64}")
        ensure_foreground(hwnd)
        await asyncio.sleep(0.3)
        await reset_scroll(page)
        t0 = time.perf_counter()
        for _ in range(7):
            send_postmessage(hwnd, -1)
        await asyncio.sleep(2.5)
        evts = await get_events(page)
        results["PM 7 sync"] = print_result("PostMessageW 7 sync", evts, time.perf_counter() - t0)
        await asyncio.sleep(1.0)

        # ── Test C: PostMessageW 7 notches × 50ms ───────────────────
        print(f"\n{'─'*64}")
        print("C: PostMessageW — 7 notches × 50ms")
        print(f"{'─'*64}")
        ensure_foreground(hwnd)
        await asyncio.sleep(0.3)
        await reset_scroll(page)
        t0 = time.perf_counter()
        for i in range(7):
            send_postmessage(hwnd, -1)
            if i < 6:
                await asyncio.sleep(0.05)
        await asyncio.sleep(2.5)
        evts = await get_events(page)
        results["PM 7×50ms"] = print_result("PostMessageW 7×50ms", evts, time.perf_counter() - t0)
        await asyncio.sleep(1.0)

        # ── Test D: SendInput single notch ──────────────────────────
        print(f"\n{'─'*64}")
        print("D: SendInput — 1 notch")
        print(f"{'─'*64}")
        ensure_foreground(hwnd)
        await asyncio.sleep(0.3)
        await reset_scroll(page)
        t0 = time.perf_counter()
        send_sendinput(-1)
        await asyncio.sleep(2.5)
        evts = await get_events(page)
        results["SI 1 notch"] = print_result("SendInput 1 notch", evts, time.perf_counter() - t0)
        await asyncio.sleep(1.0)

        # ── Test E: SendInput 7 notches sync ────────────────────────
        print(f"\n{'─'*64}")
        print("E: SendInput — 7 notches sync (no delay)")
        print(f"{'─'*64}")
        ensure_foreground(hwnd)
        await asyncio.sleep(0.3)
        await reset_scroll(page)
        t0 = time.perf_counter()
        for _ in range(7):
            send_sendinput(-1)
        await asyncio.sleep(2.5)
        evts = await get_events(page)
        results["SI 7 sync"] = print_result("SendInput 7 sync", evts, time.perf_counter() - t0)
        await asyncio.sleep(1.0)

        # ── Test F: SendInput 7 notches × 50ms ──────────────────────
        print(f"\n{'─'*64}")
        print("F: SendInput — 7 notches × 50ms")
        print(f"{'─'*64}")
        ensure_foreground(hwnd)
        await asyncio.sleep(0.3)
        await reset_scroll(page)
        t0 = time.perf_counter()
        for i in range(7):
            send_sendinput(-1)
            if i < 6:
                await asyncio.sleep(0.05)
        await asyncio.sleep(2.5)
        evts = await get_events(page)
        results["SI 7×50ms"] = print_result("SendInput 7×50ms", evts, time.perf_counter() - t0)

        # ── Summary ──────────────────────────────────────────────────
        print(f"\n{'='*64}")
        print("SUMMARY")
        print(f"{'='*64}")
        header = f"  {'Method':<25} {'Wheels':>6} {'Scrolls':>7} {'scrollY':>8} {'Trusted':>7}"
        print(f"\n{header}")
        print(f"  {'-'*55}")
        for name, evts in results.items():
            w = len(evts.get('wheels', []))
            s = len([e for e in evts.get('scrolls', []) if e.get('type') == 'scroll'])
            sy = evts['scrolls'][-1]['scrollY'] if evts.get('scrolls') else 0
            t = sum(1 for e in evts.get('wheels', []) if e.get('isTrusted'))
            print(f"  {name:<25} {w:>6} {s:>7} {sy:>8.0f} {t:>7}")
        print(f"  {'REAL MOUSE':<25} {'7':>6} {'12':>7} {'700':>8} {'7':>7}")

        print(f"\n{'='*64}")
        print("Done. DON'T minimize the browser during tests!")
        print(f"{'='*64}")

        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
