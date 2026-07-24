"""Test: OS-level WM_MOUSEWHEEL via Win32 API.

This sends REAL hardware wheel events that Chromium processes through
the normal input pipeline — producing the exact same event pattern
as a physical mouse.

Root cause of CDP failure:
  CDP Input.dispatchMouseEvent creates a "synthesized" wheel event.
  Chromium's ScrollThread checks is_synthesized and skips the
  scroll pipeline. Only real WM_MOUSEWHEEL triggers the fling animation.

This test sends WM_MOUSEWHEEL via Win32 PostMessage and verifies
the event pattern matches real mouse behavior.
"""

from __future__ import annotations

import asyncio
import ctypes
import time
from ctypes import wintypes

from patchright.async_api import async_playwright


TEST_PAGE = r"C:\Users\KrAsHeD\Documents\C0d3\StealthCursor\tests\html\test_page.html"

# Win32 constants
WM_MOUSEWHEEL = 0x020A
WHEEL_DELTA = 120  # One notch = 120 units
MOUSEEVENTF_WHEEL = 0x0800

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32


def get_cursor_pos() -> tuple[int, int]:
    point = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(point))
    return point.x, point.y


def get_foreground_window() -> int:
    return user32.GetForegroundWindow()


def send_wheel_notch(delta_notches: int, hwnd: int | None = None):
    """Send a real WM_MOUSEWHEEL message.

    Args:
        delta_notches: Number of notches. Positive = scroll up, negative = scroll down.
        hwnd: Target window handle. If None, uses foreground window.
    """
    if hwnd is None:
        hwnd = get_foreground_window()

    x, y = get_cursor_pos()
    # lparam: cursor position (x in low word, y in high word)
    lparam = (y << 16) | (x & 0xFFFF)
    # wparam: wheel delta in high word, key state in low word
    wparam = (delta_notches * WHEEL_DELTA) << 16

    # PostMessage is async (like real hardware), SendMessage is sync
    user32.PostMessageW(hwnd, WM_MOUSEWHEEL, wparam, lparam)


def send_wheel_pixels(delta_pixels: float, hwnd: int | None = None):
    """Send wheel event for a given pixel distance.

    Real mouse: 1 notch = WHEEL_DELTA(120) → browser deltaY=175 → ~100px scroll.
    So delta_pixels / 100 = notches, and each notch = WHEEL_DELTA.
    """
    notches = delta_pixels / 100.0
    raw_delta = int(notches * WHEEL_DELTA)
    if hwnd is None:
        hwnd = get_foreground_window()
    x, y = get_cursor_pos()
    lparam = (y << 16) | (x & 0xFFFF)
    wparam = raw_delta << 16
    user32.PostMessageW(hwnd, WM_MOUSEWHEEL, wparam, lparam)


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


# ── Tests ────────────────────────────────────────────────────────────────

async def test_win32_single_notch(page):
    """Send 1 WM_MOUSEWHEEL notch and check event pattern."""
    print(f"\n{'='*64}")
    print("TEST: Win32 single notch (1 × WHEEL_DELTA)")
    print(f"{'='*64}")

    await reset_scroll(page)

    # Get the browser window handle
    # Patchright uses Chromium — find its window
    hwnd = get_foreground_window()
    print(f"  Foreground HWND: {hwnd:#x}")

    t0 = time.perf_counter()
    send_wheel_notch(-1, hwnd)  # -1 = scroll down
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
        print(f"  wheel deltaY:  {[f'{v:.1f}' for v in d[:10]]}")
        print(f"  isTrusted:     {[w['isTrusted'] for w in events['wheels'][:5]]}")
    if scroll_events:
        d = [s['deltaY'] for s in scroll_events]
        print(f"  scroll deltaY: {[f'{v:.1f}' for v in d[:15]]}")

    has_start = any(s['type'] == 'scrollstart' for s in events['scrolls'])
    has_end = any(s['type'] == 'scrollend' for s in events['scrolls'])
    print(f"  scrollstart:   {has_start}")
    print(f"  scrollend:     {has_end}")

    return events


async def test_win32_multi_notch(page):
    """Send 7 WM_MOUSEWHEEL notches (like real mouse 700px scroll)."""
    print(f"\n{'='*64}")
    print("TEST: Win32 7 notches × 100ms (simulating 700px mouse scroll)")
    print(f"{'='*64}")

    await reset_scroll(page)

    hwnd = get_foreground_window()
    notches = 7

    print(f"  Sending {notches} notches, 100ms apart")

    t0 = time.perf_counter()
    for i in range(notches):
        send_wheel_notch(-1, hwnd)  # -1 = scroll down
        if i < notches - 1:
            await asyncio.sleep(0.1)  # 100ms between notches

    await asyncio.sleep(2.5)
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
        print(f"  wheel deltaY:  {[f'{v:.1f}' for v in d[:15]]}")
        print(f"  isTrusted:     {[w['isTrusted'] for w in events['wheels'][:5]]}")
    if scroll_events:
        d = [s['deltaY'] for s in scroll_events]
        print(f"  scroll deltaY: {[f'{v:.1f}' for v in d[:20]]}")

    has_start = any(s['type'] == 'scrollstart' for s in events['scrolls'])
    has_end = any(s['type'] == 'scrollend' for s in events['scrolls'])
    print(f"  scrollstart:   {has_start}")
    print(f"  scrollend:     {has_end}")

    return events


async def test_win32_flick(page):
    """Send 7 notches rapidly (40ms apart) like a fast flick."""
    print(f"\n{'='*64}")
    print("TEST: Win32 fast flick (7 notches × 40ms)")
    print(f"{'='*64}")

    await reset_scroll(page)

    hwnd = get_foreground_window()
    notches = 7

    t0 = time.perf_counter()
    for i in range(notches):
        send_wheel_notch(-1, hwnd)
        if i < notches - 1:
            await asyncio.sleep(0.04)

    await asyncio.sleep(2.5)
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
        print(f"  wheel deltaY:  {[f'{v:.1f}' for v in d[:15]]}")
    if scroll_events:
        d = [s['deltaY'] for s in scroll_events]
        print(f"  scroll deltaY: {[f'{v:.1f}' for v in d[:20]]}")

    return events


async def test_win32_with_cdp(page, cdp):
    """Compare: Win32 wheel + CDP gesture for smooth scroll."""
    print(f"\n{'='*64}")
    print("TEST: Win32 wheel (deltaY) + CDP gesture (smooth scroll)")
    print(f"{'='*64}")

    await reset_scroll(page)

    hwnd = get_foreground_window()

    t0 = time.perf_counter()

    # Step 1: Send 1 real WM_MOUSEWHEEL for correct deltaY
    send_wheel_notch(-1, hwnd)
    await asyncio.sleep(0.05)

    # Step 2: CDP gesture for smooth scroll animation
    await cdp.send("Input.synthesizeScrollGesture", {
        "x": 540, "y": 350,
        "xDistance": 0, "yDistance": -600,
        "gestureSourceType": "mouse",
    })

    await asyncio.sleep(2.5)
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
        print(f"  wheel deltaY:  {[f'{v:.1f}' for v in d[:15]]}")
        print(f"  isTrusted:     {[w['isTrusted'] for w in events['wheels'][:5]]}")
    if scroll_events:
        d = [s['deltaY'] for s in scroll_events]
        print(f"  scroll deltaY: {[f'{v:.1f}' for v in d[:15]]}")

    return events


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

        # Focus the browser window so Win32 messages reach it
        hwnd = get_foreground_window()
        user32.SetForegroundWindow(hwnd)
        await asyncio.sleep(0.5)

        print(f"\n  Browser HWND: {hwnd:#x}")
        print(f"  Cursor pos:   {get_cursor_pos()}")

        # Run tests
        await test_win32_single_notch(page)
        await asyncio.sleep(1.0)

        await test_win32_multi_notch(page)
        await asyncio.sleep(1.0)

        await test_win32_flick(page)
        await asyncio.sleep(1.0)

        await test_win32_with_cdp(page, cdp)

        # Reference
        print(f"\n{'='*64}")
        print("REFERENCE: Real mouse pattern")
        print(f"{'='*64}")
        print("  7 wheel events (deltaY=175 each, isTrusted=true)")
        print("  12 scroll events (deltaY: 1.7 → 115.4 → 8.0)")
        print("  scrollstart → 12 scrolls → scrollend")

        print(f"\n{'='*64}")
        print("Done.")
        print(f"{'='*64}")

        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
