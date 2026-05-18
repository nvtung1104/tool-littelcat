"""
LittleCat Subtitle Timing Corrector
Processes lessons 1-50, downloads audio, transcribes with Whisper,
corrects subtitle timing via the web editor, and saves changes.
Uses Microsoft Edge with existing profile/session.
"""

import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeout

# ── Config ────────────────────────────────────────────────────────────────────
START_URL = "https://littlecat.vn/stories/phonics-l3/01kn4gwhm812s1ne50x17yhdxk"
EDGE_EXECUTABLE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
EDGE_USER_DATA = os.path.join(os.environ["LOCALAPPDATA"], "Microsoft", "Edge", "User Data")
TMP_DIR = Path(r"C:\Users\ema03\littlecat_automation\tmp_audio")
LOG_FILE = Path(r"C:\Users\ema03\littlecat_automation\progress.log")
WHISPER_MODEL = "base"  # base is fast & accurate enough for phonics content
MAX_LESSONS = 50

TMP_DIR.mkdir(parents=True, exist_ok=True)


def log(msg: str):
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(line + "\n")


# ── Audio extraction ──────────────────────────────────────────────────────────

def extract_audio(video_url: str, lesson_id: str) -> Path | None:
    """Download audio from video URL using yt-dlp or ffmpeg."""
    out_path = TMP_DIR / f"{lesson_id}.wav"
    if out_path.exists():
        log(f"  Audio already cached: {out_path.name}")
        return out_path

    log(f"  Downloading audio for lesson {lesson_id}...")
    # Try yt-dlp first (handles HLS/DASH streams)
    try:
        result = subprocess.run([
            "yt-dlp",
            "--extract-audio",
            "--audio-format", "wav",
            "--audio-quality", "0",
            "--no-playlist",
            "-o", str(TMP_DIR / f"{lesson_id}.%(ext)s"),
            video_url
        ], capture_output=True, text=True, timeout=300)
        if result.returncode == 0 and out_path.exists():
            log(f"  yt-dlp succeeded → {out_path.name}")
            return out_path
        # yt-dlp may produce different extension
        for f in TMP_DIR.glob(f"{lesson_id}.*"):
            if f.suffix in (".wav", ".mp3", ".m4a", ".webm", ".opus"):
                if f.suffix != ".wav":
                    wav = TMP_DIR / f"{lesson_id}.wav"
                    subprocess.run(["ffmpeg", "-y", "-i", str(f), str(wav)],
                                   capture_output=True, timeout=120)
                    f.unlink(missing_ok=True)
                    if wav.exists():
                        return wav
                return f
    except Exception as e:
        log(f"  yt-dlp error: {e}")

    # Fallback: direct ffmpeg download
    try:
        result = subprocess.run([
            "ffmpeg", "-y",
            "-i", video_url,
            "-vn", "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1",
            str(out_path)
        ], capture_output=True, text=True, timeout=300)
        if result.returncode == 0 and out_path.exists():
            log(f"  ffmpeg direct succeeded → {out_path.name}")
            return out_path
    except Exception as e:
        log(f"  ffmpeg error: {e}")

    log(f"  WARNING: Could not download audio for {lesson_id}")
    return None


# ── Whisper transcription ─────────────────────────────────────────────────────

_whisper_model = None

def get_whisper_model():
    global _whisper_model
    if _whisper_model is None:
        log("  Loading Whisper model (first time may download)...")
        from faster_whisper import WhisperModel
        _whisper_model = WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8")
        log("  Whisper model ready.")
    return _whisper_model


def transcribe_audio(audio_path: Path) -> list[dict]:
    """Return list of {start, end, text} segments from Whisper."""
    model = get_whisper_model()
    log(f"  Transcribing {audio_path.name}...")
    segments, info = model.transcribe(
        str(audio_path),
        language=None,  # auto-detect
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 300},
        word_timestamps=True,
    )
    result = []
    for seg in segments:
        result.append({
            "start": round(seg.start, 3),
            "end": round(seg.end, 3),
            "text": seg.text.strip(),
        })
    log(f"  Transcription: {len(result)} segments")
    return result


def format_time(seconds: float) -> str:
    """Format seconds as HH:MM:SS,mmm (SRT format) or MM:SS.mmm."""
    ms = int((seconds % 1) * 1000)
    s = int(seconds) % 60
    m = (int(seconds) // 60) % 60
    h = int(seconds) // 3600
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def seconds_to_input(seconds: float) -> str:
    """Format as MM:SS.mmm for time input fields."""
    ms = int((seconds % 1) * 1000)
    s = int(seconds) % 60
    m = int(seconds) // 60
    return f"{m:02d}:{s:02d}.{ms:03d}"


# ── Playwright browser automation ─────────────────────────────────────────────

async def get_video_url(page) -> str | None:
    """Extract the video source URL from the page."""
    # Try HTML5 video element
    try:
        video = await page.query_selector("video")
        if video:
            src = await video.get_attribute("src")
            if src:
                return src
            # Check source children
            source = await page.query_selector("video source")
            if source:
                src = await source.get_attribute("src")
                if src:
                    return src
    except Exception:
        pass

    # Try network intercept - look for m3u8 or mp4 URLs in page
    content = await page.content()
    patterns = [
        r'https?://[^\s"\'<>]+\.m3u8[^\s"\'<>]*',
        r'https?://[^\s"\'<>]+\.mp4[^\s"\'<>]*',
        r'https?://[^\s"\'<>]+/video[^\s"\'<>]*',
    ]
    for pattern in patterns:
        matches = re.findall(pattern, content)
        if matches:
            return matches[0]
    return None


async def get_video_url_via_network(page) -> str | None:
    """Capture video URL via network request interception."""
    captured = []

    async def handle_request(request):
        url = request.url
        if any(ext in url for ext in ['.m3u8', '.mp4', '.webm', '/video', 'manifest']):
            if url not in captured:
                captured.append(url)

    page.on("request", handle_request)

    # Reload page to capture requests
    await page.reload(wait_until="networkidle", timeout=30000)

    # Try to play the video to trigger stream requests
    try:
        video = await page.query_selector("video")
        if video:
            await page.evaluate("document.querySelector('video').play()")
            await asyncio.sleep(2)
    except Exception:
        pass

    if captured:
        # Prefer m3u8, then mp4
        for url in captured:
            if '.m3u8' in url:
                return url
        return captured[0]
    return None


async def edit_lesson_subtitles(page, lesson_num: int, segments: list[dict]) -> bool:
    """Find subtitle rows in the edit interface and update timing."""
    log(f"  Updating subtitle timing for lesson {lesson_num}...")

    # Wait for subtitle editor to be visible
    await page.wait_for_load_state("networkidle", timeout=15000)

    # Look for subtitle input rows
    # Common patterns: table rows with time inputs, or a list of subtitle entries
    subtitle_containers = await page.query_selector_all(
        "[class*='subtitle'], [class*='caption'], [class*='timing'], [data-type='subtitle']"
    )

    if not subtitle_containers:
        # Try generic time input fields
        subtitle_containers = await page.query_selector_all("tr:has(input[type='text'])")

    if not subtitle_containers:
        log(f"  WARNING: Could not find subtitle containers")
        # Take screenshot for debugging
        await page.screenshot(path=str(TMP_DIR / f"debug_lesson_{lesson_num}.png"))
        return False

    log(f"  Found {len(subtitle_containers)} subtitle entries")

    updated = 0
    for i, (container, segment) in enumerate(zip(subtitle_containers, segments)):
        try:
            # Find start and end time inputs within the container
            inputs = await container.query_selector_all("input")
            if len(inputs) >= 2:
                # Clear and set start time
                await inputs[0].triple_click()
                await inputs[0].type(seconds_to_input(segment["start"]))
                # Clear and set end time
                await inputs[1].triple_click()
                await inputs[1].type(seconds_to_input(segment["end"]))
                updated += 1
        except Exception as e:
            log(f"  Warning: could not update subtitle {i}: {e}")

    log(f"  Updated {updated} subtitles")
    return updated > 0


async def process_lesson(page, lesson_url: str, lesson_num: int) -> bool:
    """Full pipeline for one lesson: navigate, edit, transcribe, save."""
    log(f"\n{'='*60}")
    log(f"LESSON {lesson_num}: {lesson_url}")

    try:
        # Navigate to lesson
        await page.goto(lesson_url, wait_until="domcontentloaded", timeout=30000)
        await asyncio.sleep(2)

        # Take screenshot to understand page structure
        await page.screenshot(path=str(TMP_DIR / f"lesson_{lesson_num}_before.png"))

        # Look for EDIT button
        edit_button = None
        edit_selectors = [
            "button:has-text('EDIT')", "button:has-text('Edit')",
            "a:has-text('EDIT')", "a:has-text('Edit')",
            "[class*='edit']:has-text('Edit')", "[class*='edit']:has-text('EDIT')",
            "text=EDIT", "text=Edit",
        ]
        for sel in edit_selectors:
            try:
                edit_button = await page.query_selector(sel)
                if edit_button:
                    log(f"  Found EDIT button with selector: {sel}")
                    break
            except Exception:
                pass

        if not edit_button:
            log(f"  ERROR: No EDIT button found on lesson {lesson_num}")
            await page.screenshot(path=str(TMP_DIR / f"lesson_{lesson_num}_no_edit.png"))
            return False

        # Get video URL BEFORE clicking edit (video may be on current page)
        video_url = await get_video_url(page)
        log(f"  Video URL (pre-edit): {video_url}")

        # Click EDIT
        await edit_button.click()
        await page.wait_for_load_state("networkidle", timeout=20000)
        await asyncio.sleep(2)
        await page.screenshot(path=str(TMP_DIR / f"lesson_{lesson_num}_edit.png"))

        # Try to get video URL from edit page too
        if not video_url:
            video_url = await get_video_url(page)
            log(f"  Video URL (edit page): {video_url}")

        if not video_url:
            video_url = await get_video_url_via_network(page)
            log(f"  Video URL (network capture): {video_url}")

        # Extract and transcribe audio
        segments = []
        if video_url:
            audio_path = extract_audio(video_url, f"lesson_{lesson_num:02d}")
            if audio_path and audio_path.exists():
                segments = transcribe_audio(audio_path)
                # Clean up audio to save space
                # audio_path.unlink(missing_ok=True)

        if not segments:
            log(f"  WARNING: No transcription for lesson {lesson_num} — skipping subtitle update")
            # Still take a screenshot for manual review
            await page.screenshot(path=str(TMP_DIR / f"lesson_{lesson_num}_no_audio.png"))
            return False

        # Update subtitles
        success = await edit_lesson_subtitles(page, lesson_num, segments)

        if success:
            # Find and click Save button
            save_selectors = [
                "button:has-text('Save')", "button:has-text('SAVE')",
                "button[type='submit']", "input[type='submit']",
                "[class*='save']", "text=Save",
            ]
            saved = False
            for sel in save_selectors:
                try:
                    save_btn = await page.query_selector(sel)
                    if save_btn:
                        await save_btn.click()
                        await page.wait_for_load_state("networkidle", timeout=15000)
                        await asyncio.sleep(1)
                        log(f"  Saved with selector: {sel}")
                        saved = True
                        break
                except Exception:
                    pass

            if not saved:
                log(f"  WARNING: Could not find Save button")
                await page.screenshot(path=str(TMP_DIR / f"lesson_{lesson_num}_no_save.png"))

        await page.screenshot(path=str(TMP_DIR / f"lesson_{lesson_num}_after.png"))
        return success

    except PlaywrightTimeout:
        log(f"  TIMEOUT on lesson {lesson_num}")
        return False
    except Exception as e:
        log(f"  ERROR on lesson {lesson_num}: {e}")
        traceback.print_exc()
        return False


async def discover_lesson_urls(page, start_url: str) -> list[str]:
    """Navigate to start URL and discover all lesson URLs."""
    log(f"Navigating to start URL: {start_url}")
    await page.goto(start_url, wait_until="domcontentloaded", timeout=30000)
    await asyncio.sleep(3)
    await page.screenshot(path=str(TMP_DIR / "page_initial.png"))

    # Dump page title and URL
    log(f"Page title: {await page.title()}")
    log(f"Page URL: {page.url}")

    # Get page HTML structure to understand lesson list
    content = await page.content()
    with open(TMP_DIR / "page_initial.html", "w", encoding="utf-8") as f:
        f.write(content)
    log(f"Saved initial HTML to tmp_audio/page_initial.html")

    # Look for lesson links
    lesson_links = []

    # Try various selectors for lesson list
    link_selectors = [
        "a[href*='/stories/']",
        "a[href*='/lesson']",
        "a[href*='/phonics']",
        "[class*='lesson'] a",
        "[class*='story'] a",
        "[class*='card'] a",
        "[class*='item'] a[href]",
    ]

    for sel in link_selectors:
        try:
            links = await page.query_selector_all(sel)
            if links:
                for link in links:
                    href = await link.get_attribute("href")
                    if href and href not in lesson_links:
                        if not href.startswith("http"):
                            href = "https://littlecat.vn" + href
                        lesson_links.append(href)
                if lesson_links:
                    log(f"Found {len(lesson_links)} lessons with selector: {sel}")
                    break
        except Exception:
            pass

    # If current URL is a lesson, we might need to look at sidebar/navigation
    if not lesson_links:
        log("No lesson links found — analyzing page structure...")
        # Get all anchor hrefs
        all_links = await page.eval_on_selector_all(
            "a[href]",
            "els => els.map(e => e.href)"
        )
        base = "https://littlecat.vn"
        for href in all_links:
            if "littlecat.vn" in href and href not in lesson_links:
                lesson_links.append(href)
        log(f"All links found: {len(lesson_links)}")
        for l in lesson_links[:20]:
            log(f"  {l}")

    return lesson_links[:MAX_LESSONS]


async def inspect_page_structure(page):
    """Deep inspection of the current page to understand UI elements."""
    log("\n--- PAGE STRUCTURE INSPECTION ---")

    # Get all buttons
    buttons = await page.query_selector_all("button")
    log(f"Buttons found: {len(buttons)}")
    for btn in buttons[:10]:
        try:
            text = await btn.inner_text()
            cls = await btn.get_attribute("class") or ""
            log(f"  Button: '{text.strip()[:50]}' class='{cls[:40]}'")
        except Exception:
            pass

    # Get all links
    links = await page.query_selector_all("a[href]")
    log(f"Links found: {len(links)}")
    for link in links[:20]:
        try:
            text = await link.inner_text()
            href = await link.get_attribute("href")
            log(f"  Link: '{text.strip()[:40]}' href='{str(href)[:60]}'")
        except Exception:
            pass

    # Video elements
    videos = await page.query_selector_all("video")
    log(f"Video elements: {len(videos)}")
    for vid in videos:
        try:
            src = await vid.get_attribute("src")
            log(f"  Video src: {src}")
        except Exception:
            pass


async def run_automation():
    log("="*60)
    log("LittleCat Subtitle Corrector — Starting")
    log("="*60)

    async with async_playwright() as pw:
        # Launch Edge with existing user profile (reuses cookies/sessions)
        browser = await pw.chromium.launch(
            executable_path=EDGE_EXECUTABLE,
            channel="msedge",
            headless=False,
            args=[
                f"--user-data-dir={EDGE_USER_DATA}",
                "--profile-directory=Default",
                "--no-first-run",
                "--no-default-browser-check",
            ],
        )

        context = browser.contexts[0] if browser.contexts else await browser.new_context()
        page = await context.new_page()

        try:
            # Navigate to the starting URL
            await page.goto(START_URL, wait_until="domcontentloaded", timeout=30000)
            await asyncio.sleep(3)

            log(f"Current URL: {page.url}")
            log(f"Page title: {await page.title()}")

            # Inspect initial page
            await inspect_page_structure(page)

            # Discover lesson URLs
            lesson_urls = await discover_lesson_urls(page, START_URL)

            if not lesson_urls:
                log("ERROR: No lesson URLs found. See screenshots and HTML dump for debugging.")
                log("Performing detailed page inspection...")
                await page.screenshot(path=str(TMP_DIR / "no_lessons_found.png"))
                # Stay on page for manual inspection
                await asyncio.sleep(10)
                return

            log(f"\nFound {len(lesson_urls)} lesson URLs to process")
            for i, url in enumerate(lesson_urls[:MAX_LESSONS], 1):
                log(f"  {i:02d}. {url}")

            # Process each lesson
            results = {"success": 0, "failed": 0, "skipped": 0}
            for i, url in enumerate(lesson_urls[:MAX_LESSONS], 1):
                try:
                    ok = await process_lesson(page, url, i)
                    if ok:
                        results["success"] += 1
                    else:
                        results["failed"] += 1
                except KeyboardInterrupt:
                    log("Interrupted by user")
                    break
                except Exception as e:
                    log(f"Unhandled error on lesson {i}: {e}")
                    results["failed"] += 1
                    continue

                # Brief pause between lessons
                await asyncio.sleep(1)

            log(f"\n{'='*60}")
            log(f"COMPLETED: {results['success']} success, {results['failed']} failed, {results['skipped']} skipped")

        except Exception as e:
            log(f"Fatal error: {e}")
            traceback.print_exc()
        finally:
            log("Browser staying open for 30s for inspection...")
            await asyncio.sleep(30)
            await browser.close()


if __name__ == "__main__":
    asyncio.run(run_automation())
