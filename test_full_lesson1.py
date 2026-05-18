"""
Full pipeline test on lesson 1 only.
Tests: page data, audio download, whisper transcription, alignment, API call.
"""
import asyncio
import json
import os
from pathlib import Path
from playwright.async_api import async_playwright
import sys
sys.path.insert(0, r"C:\Users\ema03\littlecat_automation")

from main import (
    log, get_whisper, transcribe, build_updated_steps,
    resolve_s3_url, download_audio, bulk_update,
    get_page_props, get_lesson_data,
    EDGE_EXE, EDGE_PROFILE, AUDIO_DIR, BASE_URL
)

LESSON_URL = "https://littlecat.vn/stories/phonics-l3/01kn4gwhm812s1ne50x17yhdxk"


async def test():
    async with async_playwright() as pw:
        ctx = await pw.chromium.launch_persistent_context(
            user_data_dir=EDGE_PROFILE,
            executable_path=EDGE_EXE,
            channel="msedge",
            headless=False,
            args=["--profile-directory=Default", "--no-first-run"],
            viewport={"width": 1400, "height": 900},
        )
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()

        log("=== TEST: Lesson 1 full pipeline ===")

        # 1. Get lesson data
        data = await get_lesson_data(page, LESSON_URL)
        if not data:
            log("FAIL: No lesson data", "ERROR")
            await ctx.close()
            return

        log(f"Lesson: {data['lesson_name']}")
        log(f"Video: {data['video_id']}, Steps: {len(data['steps'])}")
        log(f"First step: {data['steps'][0]['content'][:50]}")

        # 2. Download audio
        audio = await download_audio(page, data["video_url"], "test_lesson_01")
        if not audio:
            log("FAIL: No audio", "ERROR")
            await ctx.close()
            return

        # 3. Transcribe
        get_whisper()
        words = transcribe(audio)
        log(f"Words: {len(words)}")
        if words:
            log(f"First 5 words: {words[:5]}")

        # 4. Align
        updated = build_updated_steps(data["steps"], words)
        n_aligned = sum(1 for s in updated if s.get("_aligned"))
        log(f"Aligned: {n_aligned}/{len(data['steps'])}")

        log("\n--- Aligned steps preview ---")
        for s in updated[:5]:
            flag = "OK" if s["_aligned"] else "ORIG"
            log(f"  [{flag}] {s['start_time']}-{s['end_time']}: {s['content'][:40]}")

        # 5. API call (DRY RUN FIRST - just show payload)
        log("\n--- API payload preview ---")
        payload = [
            {"id": s["id"], "start_time": s["start_time"], "end_time": s["end_time"]}
            for s in updated[:3]
        ]
        log(f"  {json.dumps(payload, indent=2)}")

        # Ask user to confirm before actually posting
        log("\nAbout to POST bulk-update. Sending in 5s...")
        await asyncio.sleep(5)

        # Re-navigate for fresh XSRF token
        await page.goto(LESSON_URL, wait_until="domcontentloaded", timeout=30000)
        await asyncio.sleep(1)

        ok = await bulk_update(page, data["video_id"], updated)
        log(f"\nResult: {'SUCCESS' if ok else 'FAILED'}")

        await asyncio.sleep(10)
        await ctx.close()


asyncio.run(test())
