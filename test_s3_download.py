"""
Test getting S3 URL via Playwright (authenticated) then downloading directly.
"""
import asyncio
import subprocess
import os
from pathlib import Path
from playwright.async_api import async_playwright

EDGE_EXE     = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
EDGE_PROFILE = os.path.join(os.environ["LOCALAPPDATA"], "Microsoft", "Edge", "User Data")
VIDEO_URL    = "https://littlecat.vn/media/videos/01kn4gwhm7jn7acqxabg20nmzz"
OUT_DIR      = Path(r"C:\Users\ema03\littlecat_automation\tmp_audio")


async def get_s3_url():
    async with async_playwright() as pw:
        ctx = await pw.chromium.launch_persistent_context(
            user_data_dir=EDGE_PROFILE,
            executable_path=EDGE_EXE,
            channel="msedge",
            headless=False,
            args=["--profile-directory=Default", "--no-first-run"],
        )
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        tab = await ctx.new_page()

        captured_urls = []

        def on_response(resp):
            url = resp.url
            ct = resp.headers.get("content-type", "")
            if "video" in ct or "mp4" in ct or url.endswith(".mp4") or "s3" in url:
                print(f"  Captured: {url[:120]}")
                captured_urls.append((url, ct))

        tab.on("response", on_response)

        print(f"Navigating to {VIDEO_URL}")
        try:
            resp = await tab.goto(VIDEO_URL, wait_until="load", timeout=20000)
            print(f"Final URL: {resp.url}")
            print(f"Status: {resp.status}")
            print(f"Content-Type: {resp.headers.get('content-type', 'n/a')}")
        except Exception as e:
            print(f"Navigation: {e}")

        print(f"\nCaptured URLs: {len(captured_urls)}")
        for url, ct in captured_urls:
            print(f"  {ct}: {url[:120]}")

        s3_url = None
        for url, ct in captured_urls:
            if "s3" in url or ".mp4" in url or "video" in ct:
                s3_url = url
                break

        if not s3_url and captured_urls:
            s3_url = captured_urls[0][0]

        # Also check final page URL
        final_url = tab.url
        print(f"\nFinal tab URL: {final_url}")
        if "s3" in final_url or ".mp4" in final_url:
            s3_url = final_url

        await tab.close()
        print(f"\nBest URL: {s3_url}")

        if s3_url:
            print("\nTesting ffmpeg download from S3 URL...")
            wav_path = OUT_DIR / "test_s3_lesson01.wav"
            cmd = [
                "ffmpeg", "-y",
                "-i", s3_url,
                "-vn", "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1",
                "-t", "30",  # just 30 seconds for testing
                str(wav_path),
            ]
            result = subprocess.run(cmd, capture_output=True, timeout=60,
                                   encoding="utf-8", errors="replace")
            if result.returncode == 0:
                size = wav_path.stat().st_size // 1024
                print(f"SUCCESS! Downloaded {size}KB to {wav_path}")
            else:
                print(f"FAILED: {result.stderr[-400:]}")

        await asyncio.sleep(5)
        await ctx.close()

asyncio.run(get_s3_url())
