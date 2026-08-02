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
TEST_PAGE = r"C:\Users\KrAsHeD\Documents\C0d3\StealthCursor\tests\html\test_page.html"


async def demo_scroll_distance(page, scroller: HumanScroller):
    """Scroll a fixed distance with human-like behavior."""
    # print("\n" + "=" * 60)
    # print("[1/8] SCROLL DISTANCE — scroll 1200px with reading pauses")
    # print("=" * 60)

    await page.goto(TEST_PAGE)
    # await page.wait_for_load_state("domcontentloaded")
    # await asyncio.sleep(1.0)

    scrolled = await scroller.scroll(distance=2_000, context=ScrollContext.READING)
    input("enter : ")
    # print(f"  Scrolled {scrolled:.0f}px total")
    # print(f"  Current scrollY: {await page.evaluate('window.scrollY')}")


async def demo_scroll_to_element(page, scroller):
    """Scroll to a specific element."""
    print("\n" + "=" * 60)
    print("[2/8] SCROLL TO ELEMENT — find 'Data Table' heading")
    print("=" * 60)

    await page.goto(TEST_PAGE)
    await page.wait_for_load_state("domcontentloaded")
    await asyncio.sleep(1.0)

    locator = page.locator("#data-table h2")
    found = await scroller.scroll_to_element(locator, visibility_ratio=0.9)
    print(f"  Element found: {found}")
    print(f"  Current scrollY: {await page.evaluate('window.scrollY')}")


async def demo_scroll_to_bottom(page, scroller):
    """Read-scroll-read to the bottom."""
    print("\n" + "=" * 60)
    print("[3/8] SCROLL TO BOTTOM — skim through page")
    print("=" * 60)

    await page.goto(TEST_PAGE)
    await page.wait_for_load_state("domcontentloaded")
    await asyncio.sleep(1.0)

    total = await page.evaluate("document.body.scrollHeight")
    print(f"  Page height: {total}px")

    await scroller.scroll_to_bottom(context=ScrollContext.SCANNING)
    final_y = await page.evaluate("window.scrollY")
    print(f"  Reached scrollY: {final_y}")


async def demo_scroll_until_end(page, scroller):
    """Scroll until end of content (max_scrolls capped since this is a static page)."""
    print("\n" + "=" * 60)
    print("[4/8] SCROLL UNTIL END — detect end of content")
    print("=" * 60)

    await page.goto(TEST_PAGE)
    await page.wait_for_load_state("domcontentloaded")
    await asyncio.sleep(1.0)

    result = await scroller.scroll_until_end(max_scrolls=10)
    print(f"  Completed: {result['completed']}")
    print(f"  Total scrolled: {result['total_scrolled']:.0f}px")
    print(f"  Scroll count: {result['scroll_count']}")


async def demo_mouse_trackpad(page, scroller):
    """Trackpad flick with kinetic inertia."""
    print("\n" + "=" * 60)
    print("[5/8] MOUSE TRACKPAD — kinetic flick down then up")
    print("=" * 60)

    await page.goto(TEST_PAGE)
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
    print("[6/8] MOUSE DRAG SCROLL — middle-click drag toward Pricing section")
    print("=" * 60)

    await page.goto(TEST_PAGE)
    await page.wait_for_load_state("domcontentloaded")
    await asyncio.sleep(1.0)

    # Scroll down a bit first so there's room to drag
    await scroller.scroll(distance=500)
    await asyncio.sleep(0.5)

    locator = page.locator("#pricing h2")
    found = await scroller.mouse_drag_scroll(locator, speed=400)
    print(f"  Drag scroll completed: {found}")
    print(f"  Current scrollY: {await page.evaluate('window.scrollY')}")


async def demo_scroll_to(page, scroller):
    """Direction-aware scroll until visible."""
    print("\n" + "=" * 60)
    print("[7/8] SCROLL TO — direction-aware scanning toward FAQ")
    print("=" * 60)

    await page.goto(TEST_PAGE)
    await page.wait_for_load_state("domcontentloaded")
    await asyncio.sleep(1.0)

    locator = page.locator("#faq")
    found = await scroller.scroll_to(locator, max_attempts=30)
    print(f"  Found: {found}")
    print(f"  Current scrollY: {await page.evaluate('window.scrollY')}")


async def demo_scroll_up(page, scroller):
    """Scroll back up after reaching the bottom."""
    print("\n" + "=" * 60)
    print("[8/8] SCROLL UP — return toward the top")
    print("=" * 60)

    await page.goto(TEST_PAGE)
    # await page.wait_for_load_state("domcontentloaded")
    # await asyncio.sleep(1.0)

    # First scroll to the bottom
    await scroller.scroll_to_bottom(context=ScrollContext.SCANNING)
    bottom_y = await page.evaluate("window.scrollY")
    print(f"  At bottom, scrollY: {bottom_y}")

    # Now scroll back up
    print("  Scrolling up toward 'Interactive Buttons'...")
    locator = page.locator(".section:first-child h2")
    found = await scroller.scroll_to(locator, max_attempts=30)
    print(f"  Found: {found}")
    print(f"  Current scrollY: {await page.evaluate('window.scrollY')}")


async def main(headed: bool = True):

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=not headed,
            executable_path=r"C:\Users\KrAsHeD\Documents\CustomBrowsers\CloakBrowser\windows-x64-v146\chrome.exe",
            args=[
                "--window-position=0,32", 
                "--auto-open-devtools-for-tabs",
                # "--allow-file-access-from-files"
            ]
        )
        context = await browser.new_context(
            viewport={"width": 1080, "height": 700},
            timezone_id="America/New_York",
        )
        
        # # scroll visualizer
        # await context.add_init_script("""
        # window.addEventListener("wheel", (e) => {
        #     console.log(`WHEEL==>`, {
        #         deltaY: e.deltaY,
        #         scrollY: window.scrollY,
        #         timeStamp: e.timeStamp,
        #         isTrusted: e.isTrusted,
        #     });
        # });

        # let isScrolling = false;
        # let lastY = window.scrollY;
        # window.addEventListener("scroll", (e) => {
        #     if (!isScrolling) {
        #         isScrolling = true;
        #         console.log("===== SCROLL START =====");
        #     }

        #     const currentY = window.scrollY;
        #     const deltaY = currentY - lastY;

        #     console.log(`Scroll: `, {
        #         deltaY,
        #         scrollY: currentY,
        #         type: e.type,
        #         target: e.target,
        #         currentTarget: e.currentTarget,
        #         timeStamp: e.timeStamp,
        #         isTrusted: e.isTrusted,
        #         bubbles: e.bubbles,
        #         cancelable: e.cancelable,
        #         defaultPrevented: e.defaultPrevented,
        #         eventPhase: e.eventPhase
        #     });

        #     lastY = currentY;
        # });

        # window.addEventListener("scrollend", () => {
        #     isScrolling = false;
        #     console.log("===== SCROLL END =====");
        # });
        # """)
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
            ("Default config", configs[0], demo_scroll_distance),
            # ("Default config", configs[0], demo_scroll_to_element),
            # ("Fast reader config", configs[1], demo_scroll_to_bottom),
            # ("Default config", configs[0], demo_scroll_until_end),
            # ("Cautious config", configs[2], demo_mouse_trackpad),
            # ("Fast reader config", configs[1], demo_mouse_drag_scroll),
            # ("Cautious config", configs[2], demo_scroll_to),
            # ("Default config", configs[0], demo_scroll_up),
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
