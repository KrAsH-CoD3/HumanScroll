"""
Visual test script for HumanScroll — opens a real browser and exercises
every scroll method so you can watch the behavior.

Usage:
    python visual_test.py
    python visual_test.py --headed      # default, shows browser
    python visual_test.py --headless    # run without visible browser

Requires: patchright, humanscroll (pip install -e .)
"""

import asyncio
import argparse

from patchright.async_api import async_playwright

from human_scroll import HumanScroller, ScrollConfig, ScrollContext, ScrollDirection


# ── Test pages ───────────────────────────────────────────────────────
# We use Wikipedia articles because they're long, have headings, images,
# and don't block automation.

PAGES = {
    "wikipedia_long": "https://en.wikipedia.org/wiki/Monte_Carlo_method",
    "wikipedia_chat": "https://en.wikipedia.org/wiki/Internet_Relay_Chat",
    "wikipedia_infinite": "https://en.wikipedia.org/wiki/JavaScript",
}


async def demo_scroll_distance(page, scroller):
    """Scroll a fixed distance with human-like behavior."""
    print("\n" + "=" * 60)
    print("[1/8] SCROLL DISTANCE — scroll 2000px with reading pauses")
    print("=" * 60)

    await page.goto(PAGES["wikipedia_long"])
    await page.wait_for_load_state("domcontentloaded")
    await asyncio.sleep(1.0)

    scrolled = await scroller.scroll(distance=2000, context=ScrollContext.READING)
    print(f"  Scrolled {scrolled:.0f}px total")
    print(f"  Current scrollY: {await page.evaluate('window.scrollY')}")


async def demo_scroll_to_element(page, scroller):
    """Scroll to a specific element."""
    print("\n" + "=" * 60)
    print("[2/8] SCROLL TO ELEMENT — find 'Applications' heading")
    print("=" * 60)

    await page.goto(PAGES["wikipedia_long"])
    await page.wait_for_load_state("domcontentloaded")
    await asyncio.sleep(1.0)

    locator = page.locator("span.mw-headline:text('Applications')")
    found = await scroller.scroll_to_element(locator, visibility_ratio=0.9)
    print(f"  Element found: {found}")
    print(f"  Current scrollY: {await page.evaluate('window.scrollY')}")


async def demo_scroll_to_bottom(page, scroller):
    """Read-scroll-read to the bottom."""
    print("\n" + "=" * 60)
    print("[3/8] SCROLL TO BOTTOM — skim through article")
    print("=" * 60)

    # Use a shorter article so this doesn't take forever
    await page.goto(PAGES["wikipedia_chat"])
    await page.wait_for_load_state("domcontentloaded")
    await asyncio.sleep(1.0)

    total = await page.evaluate("document.body.scrollHeight")
    print(f"  Page height: {total}px")

    await scroller.scroll_to_bottom(context=ScrollContext.SCANNING)
    final_y = await page.evaluate("window.scrollY")
    print(f"  Reached scrollY: {final_y}")


async def demo_scroll_until_end(page, scroller):
    """Infinite scroll until no new content loads."""
    print("\n" + "=" * 60)
    print("[4/8] SCROLL UNTIL END — detect end of content")
    print("=" * 60)

    await page.goto(PAGES["wikipedia_long"])
    await page.wait_for_load_state("domcontentloaded")
    await asyncio.sleep(1.0)

    result = await scroller.scroll_until_end(max_scrolls=30)
    print(f"  Completed: {result['completed']}")
    print(f"  Total scrolled: {result['total_scrolled']:.0f}px")
    print(f"  Scroll count: {result['scroll_count']}")


async def demo_mouse_trackpad(page, scroller):
    """Trackpad flick with kinetic inertia."""
    print("\n" + "=" * 60)
    print("[5/8] MOUSE TRACKPAD — kinetic flick down then up")
    print("=" * 60)

    await page.goto(PAGES["wikipedia_long"])
    await page.wait_for_load_state("domcontentloaded")
    await asyncio.sleep(1.0)

    print("  Flicking DOWN...")
    await scroller.mouse_trackpad(direction=ScrollDirection.DOWN)
    y1 = await page.evaluate("window.scrollY")
    print(f"  scrollY after down: {y1}")

    await asyncio.sleep(0.5)

    print("  Flicking UP...")
    await scroller.mouse_trackpad(direction=ScrollDirection.UP)
    y2 = await page.evaluate("window.scrollY")
    print(f"  scrollY after up: {y2}")


async def demo_mouse_drag_scroll(page, scroller):
    """Middle-click drag auto-scroll."""
    print("\n" + "=" * 60)
    print("[6/8] MOUSE DRAG SCROLL — middle-click drag to heading")
    print("=" * 60)

    await page.goto(PAGES["wikipedia_long"])
    await page.wait_for_load_state("domcontentloaded")
    await asyncio.sleep(1.0)

    # Scroll down a bit first so there's room to drag
    await scroller.scroll(distance=500)
    await asyncio.sleep(0.5)

    locator = page.locator("span.mw-headline:text('History')")
    found = await scroller.mouse_drag_scroll(locator, speed=400)
    print(f"  Drag scroll completed: {found}")
    print(f"  Current scrollY: {await page.evaluate('window.scrollY')}")


async def demo_scroll_to(page, scroller):
    """Direction-aware scroll until visible."""
    print("\n" + "=" * 60)
    print("[7/8] SCROLL TO — direction-aware scanning")
    print("=" * 60)

    await page.goto(PAGES["wikipedia_long"])
    await page.wait_for_load_state("domcontentloaded")
    await asyncio.sleep(1.0)

    locator = page.locator('//*[@id="Philosophy"]')
    found = await scroller.scroll_to(locator, max_attempts=30)
    print(f"  Found: {found}")
    print(f"  Current scrollY: {await page.evaluate('window.scrollY')}")


async def demo_chat_history(page, scroller):
    """Scroll up in chat history."""
    print("\n" + "=" * 60)
    print("[8/8] CHAT HISTORY — scroll up to load more messages")
    print("=" * 60)

    await page.goto(PAGES["wikipedia_infinite"])
    await page.wait_for_load_state("domcontentloaded")
    await asyncio.sleep(1.0)

    # First scroll to the bottom
    await scroller.scroll_until_end(max_scrolls=10)

    # Now scroll back up (simulating loading chat history)
    print("  Scrolling up to load more...")
    count = await scroller.scroll_chat_history(
        messages_to_load=5,
        selector="p"
    )
    print(f"  Loaded {count} elements")


async def main(headed: bool = True):
    print("=" * 60)
    print(" HumanScroll — Visual Test Suite")
    print(" Watch the browser to verify human-like scrolling")
    print("=" * 60)

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=not headed,
            executable_path=r"C:\Users\KrAsHeD\Documents\CustomBrowsers\CloakBrowser\windows-x64-v146\chrome.exe",
        )
        context = await browser.new_context(
            viewport={"width": 1280, "height": 720},
            timezone_id="America/New_York",
        )
        page = await context.new_page()

        # Use different configs for different demos to show variety
        configs = [
            ScrollConfig(),                          # Default
            ScrollConfig(
                distance_mean=250,
                speed_min=400,
                speed_max=800,
                enable_fatigue=True,
            ),                                       # Fast reader
            ScrollConfig(
                distance_mean=120,
                speed_min=200,
                speed_max=500,
                overshoot_probability=0.15,
                reverse_adjust_probability=0.12,
            ),                                       # Cautious reader
        ]

        demos = [
            # ("Default config", configs[0], demo_scroll_distance),
            # ("Default config", configs[0], demo_scroll_to_element),
            # ("Fast reader config", configs[1], demo_scroll_to_bottom),
            # ("Default config", configs[0], demo_scroll_until_end),
            ("Cautious config", configs[2], demo_mouse_trackpad),
            ("Fast reader config", configs[1], demo_mouse_drag_scroll),
            ("Cautious config", configs[2], demo_scroll_to),
            # ("Default config", configs[0], demo_chat_history),
        ]

        for label, config, demo_fn in demos:
            scroller = HumanScroller(
                page,
                config=config,
                timezone_id="America/New_York",
            )
            print(f"\n>>> Using: {label}")
            try:
                await demo_fn(page, scroller)
            except Exception as e:
                print(f"  ERROR: {type(e).__name__}: {e}")

            await asyncio.sleep(1.5)

        await browser.close()

    print("\n" + "=" * 60)
    print(" All demos complete!")
    print("=" * 60)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="HumanScroll visual test")
    parser.add_argument("--headless", action="store_true", help="Run headless")
    parser.add_argument("--headed", action="store_true", default=True, help="Show browser (default)")
    args = parser.parse_args()

    asyncio.run(main(headed=not args.headless))
