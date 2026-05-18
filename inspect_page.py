"""
Quick page inspection script — opens LittleCat, captures structure.
"""
import asyncio
import os
import json
from pathlib import Path
from playwright.async_api import async_playwright

START_URL = "https://littlecat.vn/stories/phonics-l3/01kn4gwhm812s1ne50x17yhdxk"
EDGE_EXECUTABLE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
EDGE_USER_DATA = os.path.join(os.environ["LOCALAPPDATA"], "Microsoft", "Edge", "User Data")
TMP_DIR = Path(r"C:\Users\ema03\littlecat_automation\tmp_audio")


async def inspect():
    async with async_playwright() as pw:
        # Use persistent context to reuse Edge profile/cookies
        context = await pw.chromium.launch_persistent_context(
            user_data_dir=EDGE_USER_DATA,
            executable_path=EDGE_EXECUTABLE,
            channel="msedge",
            headless=False,
            args=[
                "--profile-directory=Default",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-blink-features=AutomationControlled",
            ],
            viewport={"width": 1400, "height": 900},
        )

        page = context.pages[0] if context.pages else await context.new_page()

        print(f"Navigating to {START_URL}")
        await page.goto(START_URL, wait_until="domcontentloaded", timeout=30000)
        await asyncio.sleep(4)

        print(f"URL: {page.url}")
        print(f"Title: {await page.title()}")

        # Screenshot
        await page.screenshot(path=str(TMP_DIR / "inspect_initial.png"), full_page=True)

        # Save HTML
        html = await page.content()
        with open(TMP_DIR / "inspect_initial.html", "w", encoding="utf-8") as f:
            f.write(html)
        print(f"HTML saved ({len(html)} chars)")

        # Collect buttons
        buttons = await page.query_selector_all("button, a[role='button']")
        print(f"\nButtons/ActionLinks: {len(buttons)}")
        for btn in buttons:
            try:
                text = (await btn.inner_text()).strip()[:60]
                cls = (await btn.get_attribute("class") or "")[:50]
                href = await btn.get_attribute("href") or ""
                print(f"  [{text}] class={cls} href={href[:60]}")
            except:
                pass

        # Collect nav links
        all_links = await page.query_selector_all("a[href]")
        print(f"\nAll links: {len(all_links)}")
        hrefs = []
        for link in all_links:
            try:
                href = await link.get_attribute("href") or ""
                text = (await link.inner_text()).strip()[:40]
                if href and href not in hrefs:
                    hrefs.append(href)
                    print(f"  [{text}] → {href[:80]}")
            except:
                pass

        # Videos
        videos = await page.query_selector_all("video")
        print(f"\nVideo elements: {len(videos)}")
        for v in videos:
            try:
                src = await v.get_attribute("src") or ""
                print(f"  src={src[:100]}")
                # Check source children
                srcs = await v.query_selector_all("source")
                for s in srcs:
                    src2 = await s.get_attribute("src") or ""
                    print(f"  source.src={src2[:100]}")
            except:
                pass

        # Check login state
        page_text = await page.inner_text("body")
        print(f"\nPage text snippet (first 500 chars):\n{page_text[:500]}")

        # Save all href data
        with open(TMP_DIR / "inspect_links.json", "w") as f:
            json.dump(hrefs, f, indent=2)

        print("\nInspection complete. Check tmp_audio/ for screenshots and HTML.")
        print("Press Ctrl+C or close browser to exit.")

        await asyncio.sleep(60)
        await context.close()


asyncio.run(inspect())
