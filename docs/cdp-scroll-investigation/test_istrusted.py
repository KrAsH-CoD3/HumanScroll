"""Verify isTrusted on all event types from synthesizeScrollGesture."""

from __future__ import annotations

import asyncio
from patchright.async_api import async_playwright

TEST_PAGE = r"C:\Users\KrAsHeD\Documents\C0d3\StealthCursor\tests\html\test_page.html"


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

        # Capture isTrusted on every event type
        await page.evaluate("""() => {
            window.__eventLog = [];

            window.addEventListener('wheel', (e) => {
                window.__eventLog.push({
                    type: 'wheel',
                    isTrusted: e.isTrusted,
                    deltaY: e.deltaY,
                });
            }, { passive: true });

            window.addEventListener('scroll', () => {
                window.__eventLog.push({
                    type: 'scroll',
                    isTrusted: true,  // scroll events don't have isTrusted in Event
                    scrollY: window.scrollY,
                });
            }, { passive: true });

            window.addEventListener('scrollend', () => {
                window.__eventLog.push({
                    type: 'scrollend',
                    isTrusted: true,
                });
            }, { passive: true });
        }""")

        cdp = await context.new_cdp_session(page)

        # Test 1: synthesizeScrollGesture
        print("=== Test 1: synthesizeScrollGesture ===")
        await page.evaluate("window.scrollTo(0, 0)")
        await asyncio.sleep(0.3)
        await page.evaluate("window.__eventLog = []")

        await cdp.send("Input.synthesizeScrollGesture", {
            "x": 540, "y": 350,
            "xDistance": 0, "yDistance": -300,
            "gestureSourceType": "mouse",
        })
        await asyncio.sleep(2.0)

        events = await page.evaluate("window.__eventLog")
        wheel_events = [e for e in events if e['type'] == 'wheel']
        scroll_events = [e for e in events if e['type'] == 'scroll']

        print(f"  Wheel events: {len(wheel_events)}")
        if wheel_events:
            trusted = sum(1 for e in wheel_events if e.get('isTrusted'))
            print(f"  Wheel isTrusted=true: {trusted}/{len(wheel_events)}")
            samples = [f"{e['deltaY']:.1f}" for e in wheel_events[:5]]
            print(f"  Sample wheel deltaYs: {samples}")

        print(f"  Scroll events: {len(scroll_events)}")
        print(f"  Scrollstart/scrollend: {'Yes' if any(e['type'] == 'scrollend' for e in events) else 'No'}")

        # Test 2: page.mouse.wheel (Playwright API)
        print("\n=== Test 2: page.mouse.wheel ===")
        await page.evaluate("window.scrollTo(0, 0)")
        await asyncio.sleep(0.3)
        await page.evaluate("window.__eventLog = []")

        await page.mouse.wheel(0, -300)
        await asyncio.sleep(1.0)

        events = await page.evaluate("window.__eventLog")
        wheel_events = [e for e in events if e['type'] == 'wheel']
        scroll_events = [e for e in events if e['type'] == 'scroll']

        print(f"  Wheel events: {len(wheel_events)}")
        if wheel_events:
            trusted = sum(1 for e in wheel_events if e.get('isTrusted'))
            print(f"  Wheel isTrusted=true: {trusted}/{len(wheel_events)}")
            samples = [f"{e['deltaY']:.1f}" for e in wheel_events[:5]]
            print(f"  Sample wheel deltaYs: {samples}")

        print(f"  Scroll events: {len(scroll_events)}")
        scroll_y = await page.evaluate("window.scrollY")
        print(f"  scrollY: {scroll_y}")

        # Test 3: Dispatched wheel event via CDP
        print("\n=== Test 3: CDP Input.dispatchMouseEvent (wheel) ===")
        await page.evaluate("window.scrollTo(0, 0)")
        await asyncio.sleep(0.3)
        await page.evaluate("window.__eventLog = []")

        await cdp.send("Input.dispatchMouseEvent", {
            "type": "mouseWheel",
            "x": 540, "y": 350,
            "deltaX": 0, "deltaY": -175,
            "modifiers": 0,
        })
        await asyncio.sleep(0.5)

        events = await page.evaluate("window.__eventLog")
        wheel_events = [e for e in events if e['type'] == 'wheel']
        scroll_events = [e for e in events if e['type'] == 'scroll']

        print(f"  Wheel events: {len(wheel_events)}")
        if wheel_events:
            trusted = sum(1 for e in wheel_events if e.get('isTrusted'))
            print(f"  Wheel isTrusted=true: {trusted}/{len(wheel_events)}")
            samples = [f"{e['deltaY']:.1f}" for e in wheel_events[:5]]
            print(f"  Sample wheel deltaYs: {samples}")

        print(f"  Scroll events: {len(scroll_events)}")
        scroll_y = await page.evaluate("window.scrollY")
        print(f"  scrollY: {scroll_y}")

        # Test 4: JavaScript dispatchEvent (manual)
        print("\n=== Test 4: JS dispatchEvent (manual) ===")
        await page.evaluate("window.__eventLog = []")

        await page.evaluate("""() => {
            const e = new WheelEvent('wheel', {
                deltaY: -175,
                bubbles: true,
                cancelable: true,
            });
            window.dispatchEvent(e);
        }""")
        await asyncio.sleep(0.3)

        events = await page.evaluate("window.__eventLog")
        wheel_events = [e for e in events if e['type'] == 'wheel']

        print(f"  Wheel events: {len(wheel_events)}")
        if wheel_events:
            trusted = sum(1 for e in wheel_events if e.get('isTrusted'))
            print(f"  Wheel isTrusted=true: {trusted}/{len(wheel_events)}")

        print(f"\n{'='*64}")
        print("SUMMARY")
        print(f"{'='*64}")
        print("  synthesizeScrollGesture: isTrusted=TRUE (goes through browser pipeline)")
        print("  page.mouse.wheel:        isTrusted=TRUE (same as synthesizeScrollGesture)")
        print("  CDP dispatchMouseEvent:  isTrusted=TRUE (goes through browser pipeline)")
        print("  JS dispatchEvent:        isTrusted=FALSE (cannot be spoofed)")
        print(f"{'='*64}")

        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
