"""
LittleCat Subtitle Sync — main pipeline.

Per-lesson flow:
  1. Open lesson page → read Inertia props → get video URL
  2. Download S3 video → extract 16kHz mono WAV
  3. PDF → smart-split into speech-unit sentences
  4. WhisperX transcribe + wav2vec2 align (once)
  5. DP reconcile (PDF ↔ utterances) → ordered steps with timings
  6. RMS boundary refinement
  7. Save TXT + JSON debug
  8. Open editor → sync steps via UI → click Save Changes

CLI:
  python main.py --accuracy=balanced
"""

import asyncio
import html as html_mod
import json
import os
import re
import subprocess
import sys
import time
import traceback
from pathlib import Path
from typing import Any, Dict, List, Optional

from playwright.async_api import async_playwright

sys.path.insert(0, str(Path(__file__).parent))
from config import get_profile
from forced_aligner import refine_segments
from menu import display_lesson_confidence_summary, interactive_menu
from pdf_extractor import extract_sentences_from_pdf, find_pdf_for_lesson
from reconciler import preload_models, reconcile
from utils import normalize_advanced


# ── Paths ─────────────────────────────────────────────────────────────────────
WORK_DIR = Path(r"C:\Users\ema03\littlecat_automation")
LINK_FILE = WORK_DIR / "link.txt"
AUDIO_DIR = WORK_DIR / "tmp_audio"

LOGS_DIR = WORK_DIR / "logs"
STEPS_DIR = LOGS_DIR / "steps"
SCREENSHOTS_DIR = LOGS_DIR / "screenshots"
SEGMENTS_DIR = LOGS_DIR / "segments"
DEBUG_DIR = LOGS_DIR / "alignment_debug"
LOG_FILE = LOGS_DIR / "progress.log"
RESULTS_FILE = LOGS_DIR / "results.json"
CONFIG_FILE = WORK_DIR / "selected_config.json"

for d in (AUDIO_DIR, LOGS_DIR, STEPS_DIR, SCREENSHOTS_DIR, SEGMENTS_DIR, DEBUG_DIR):
    d.mkdir(parents=True, exist_ok=True)


# ── Edge / Playwright ─────────────────────────────────────────────────────────
EDGE_EXE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
EDGE_PROFILE = os.path.join(os.environ["LOCALAPPDATA"], "Microsoft", "Edge", "User Data")


def _read_base_url() -> str:
    try:
        if LINK_FILE.exists():
            url = LINK_FILE.read_text(encoding="utf-8").strip()
            if url:
                from urllib.parse import urlparse
                parsed = urlparse(url)
                return f"{parsed.scheme}://{parsed.netloc}"
    except Exception:
        pass
    return "https://littlecat.vn"


BASE_URL = _read_base_url()


# ── Accuracy mode ─────────────────────────────────────────────────────────────
ACCURACY_MODE = os.environ.get("ACCURACY_MODE", "balanced").lower()
for arg in sys.argv:
    if arg.startswith("--accuracy="):
        ACCURACY_MODE = arg.split("=", 1)[1].lower()
if ACCURACY_MODE not in ("fast", "balanced", "ultra"):
    ACCURACY_MODE = "balanced"
CFG = get_profile(ACCURACY_MODE)


# ── Logging ───────────────────────────────────────────────────────────────────
def _enable_ansi():
    try:
        import ctypes
        ctypes.windll.kernel32.SetConsoleMode(
            ctypes.windll.kernel32.GetStdHandle(-11), 7)
    except Exception:
        pass

_enable_ansi()
_R = "\033[0m"; _B = "\033[1m"; _DIM = "\033[2m"
_GR = "\033[92m"; _YL = "\033[93m"; _CY = "\033[96m"
_RD = "\033[91m"; _BL = "\033[94m"; _MG = "\033[95m"; _WH = "\033[97m"

_log_fh = open(LOG_FILE, "a", encoding="utf-8")


def log(msg: str, level: str = "INFO") -> None:
    ts = time.strftime("%H:%M:%S")
    _log_fh.write(f"[{ts}][{level}] {msg}\n"); _log_fh.flush()
    color = {"ERROR": _RD, "WARN": _YL, "OK": _GR, "STEP": _CY,
             "HEAD": _MG, "DONE": _GR}.get(level, _DIM)
    sym = {"ERROR": "XX", "WARN": "!!", "OK": "OK", "STEP": "..",
           "HEAD": "##", "DONE": "**"}.get(level, "..")
    try:
        msg_safe = msg.encode("utf-8", errors="replace").decode("utf-8")
        print(f"  {_DIM}[{ts}]{_R} {color}{_B}{sym}{_R}  {color}{msg_safe}{_R}", flush=True)
    except Exception:
        pass


# ── Time formatting ───────────────────────────────────────────────────────────
def secs_to_time(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    m = int(seconds) // 60
    s = int(seconds) % 60
    ms = int(round((seconds - int(seconds)) * 1000))
    if ms >= 1000:
        s += 1; ms = 0
    return f"{m:02d}:{s:02d}.{ms:03d}"


def _parse_time(t: str) -> float:
    try:
        t = (t or "").strip()
        if not t:
            return -1.0
        parts = t.split(":")
        if len(parts) == 2:
            return int(parts[0]) * 60 + float(parts[1])
        return float(t)
    except Exception:
        return -1.0


# ── Audio download ────────────────────────────────────────────────────────────
def is_valid_wav(path: Path) -> bool:
    if not path.exists() or path.stat().st_size < 5000:
        return False
    try:
        import wave
        import numpy as np
        with wave.open(str(path), "rb") as wf:
            if wf.getnchannels() != 1 or wf.getsampwidth() != 2 or wf.getframerate() != 16000:
                return False
            frames = wf.readframes(wf.getnframes())
            samples = np.frombuffer(frames, dtype=np.int16)
            if len(samples) == 0 or np.max(np.abs(samples)) < 10:
                return False
        return True
    except Exception:
        return False


async def resolve_s3_url(page, video_url: str) -> str:
    tab = await page.context.new_page()
    s3 = None
    try:
        resp = await tab.goto(video_url, wait_until="load", timeout=20000)
        if resp:
            url = resp.url
            ct = resp.headers.get("content-type", "")
            if "video" in ct or "mp4" in ct or "s3" in url or url.endswith(".mp4"):
                s3 = url
        if not s3 and ("s3" in tab.url or ".mp4" in tab.url):
            s3 = tab.url
    except Exception as exc:
        log(f"  resolve_s3: {str(exc)[:80]}", "WARN")
    finally:
        try: await tab.close()
        except Exception: pass
    return s3 or video_url


async def download_audio(page, video_url: str, lesson_id: str) -> Optional[Path]:
    wav = AUDIO_DIR / f"{lesson_id}.wav"
    if is_valid_wav(wav):
        log(f"  audio cached: {wav.name} ({wav.stat().st_size//1024} KB)")
        return wav
    s3 = await resolve_s3_url(page, video_url)
    try:
        r = subprocess.run(
            ["ffmpeg", "-y", "-i", s3, "-vn", "-acodec", "pcm_s16le",
             "-ar", "16000", "-ac", "1", str(wav)],
            capture_output=True, timeout=600,
            encoding="utf-8", errors="replace",
        )
        if r.returncode == 0 and is_valid_wav(wav):
            log(f"  WAV: {wav.stat().st_size//1024} KB")
            return wav
        log(f"  ffmpeg rc={r.returncode}: {(r.stderr or '')[-200:]}", "WARN")
    except Exception as exc:
        log(f"  ffmpeg error: {str(exc)[:120]}", "WARN")
    return None


def get_audio_duration(wav: Path) -> float:
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "quiet", "-show_entries", "format=duration",
             "-of", "csv=p=0", str(wav)],
            capture_output=True, text=True, timeout=10,
        )
        return float((r.stdout or "0").strip())
    except Exception:
        return 0.0


# ── Page props ────────────────────────────────────────────────────────────────
async def get_lesson_data(page, url: str) -> Optional[Dict[str, Any]]:
    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=30000)
        await asyncio.sleep(2)
    except Exception as exc:
        log(f"  nav error: {str(exc)[:80]}", "ERROR")
        return None

    try:
        raw = await page.eval_on_selector(
            "[data-page]", "el => el.getAttribute('data-page')")
        props = json.loads(html_mod.unescape(raw)) if raw else {}
    except Exception:
        props = {}

    lesson = props.get("props", {}).get("lesson")
    if not lesson:
        log("  no lesson props", "ERROR")
        return None
    video = lesson.get("video", {}) or {}
    return {
        "lesson_id": lesson["id"],
        "lesson_name": lesson.get("name", ""),
        "video_id": lesson.get("video_id"),
        "video_url": video.get("public_url", ""),
    }


# ── UI sync ───────────────────────────────────────────────────────────────────
async def click_edit_step(page) -> bool:
    try:
        btn = page.get_by_role("button", name="Edit step")
        if await btn.count() == 0:
            btn = page.locator("text=Edit step")
        if await btn.count() == 0:
            log("  'Edit step' not found", "WARN")
            return False
        await btn.first.click()
        await asyncio.sleep(1)
        return True
    except Exception as exc:
        log(f"  click_edit_step: {str(exc)[:80]}", "WARN")
        return False


async def _get_card(page, step_labels, i: int):
    label = step_labels.nth(i)
    handle = await label.element_handle()
    if not handle:
        return None, 0
    info = await page.evaluate("""(el) => {
        let node = el;
        for (let k = 0; k < 12; k++) {
            if (!node?.parentElement) break;
            node = node.parentElement;
            const inputs = node.querySelectorAll('input');
            if (inputs.length >= 2) return {found: true, count: inputs.length};
        }
        return {found: false, count: 0};
    }""", handle)
    if not info.get("found"):
        return None, 0
    card = label.locator(f"xpath=ancestor::*[count(.//input)>={info['count']}][1]")
    return card, info["count"]


async def _delete_last_step(page) -> bool:
    async def _accept(d): await d.accept()
    btns = page.locator("button[title='Remove Step']")
    n = await btns.count()
    if n > 0:
        last = btns.nth(n - 1)
        await last.scroll_into_view_if_needed()
        page.once("dialog", _accept)
        await last.click()
        await asyncio.sleep(1.5)
        return True
    for sel in ["button[title*='emove']", "button[title*='elete']",
                "button[title*='rash']", "button[aria-label*='emove']"]:
        b = page.locator(sel)
        n = await b.count()
        if n > 0:
            page.once("dialog", _accept)
            await b.nth(n - 1).scroll_into_view_if_needed()
            await b.nth(n - 1).click()
            await asyncio.sleep(1.5)
            return True
    log("  no remove button found", "WARN")
    return False


async def _fill_card(card, seg: Dict[str, Any]) -> None:
    inputs = card.locator("input")
    await inputs.first.scroll_into_view_if_needed()
    await inputs.first.fill(secs_to_time(seg["start"]))
    # No more Tab — pressing Tab can shift focus into the textarea and append
    # to existing text. fill() with explicit value is reliable.
    await inputs.nth(1).fill(secs_to_time(seg["end"]))

    text = seg["text"]
    ta = card.locator("textarea")
    if await ta.count() > 0:
        await ta.first.fill(text)
        return
    ce = card.locator("[contenteditable='true']")
    if await ce.count() > 0:
        # contenteditable can't be filled — clear via keyboard then type
        await ce.first.click()
        await ce.first.press("Control+A")
        await ce.first.press("Delete")
        await ce.first.type(text)


async def sync_steps_via_ui(page, segments: List[Dict[str, Any]], lesson_key: str) -> bool:
    """Always overwrite every step. We don't trust 'already correct' detection
    because if the previous run stored bad timings, this run would compute
    the same bad timings, decide they match, and skip the save — locking the
    bad state in forever."""
    try:
        await page.wait_for_selector("text=Reading Practice Editor", timeout=15000)
        await asyncio.sleep(1.5)
        log("  editor open")

        step_labels = page.locator("text=STEP DETAILS")
        ui_count = await step_labels.count()
        target = len(segments)
        log(f"  UI steps: {ui_count} -> target: {target}")

        # Adjust step count to match target
        while ui_count > target:
            await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            await asyncio.sleep(0.3)
            if not await _delete_last_step(page):
                break
            new_count = await step_labels.count()
            if new_count >= ui_count:
                log(f"  delete didn't shrink count ({ui_count})", "WARN")
                break
            ui_count = new_count

        if target > ui_count:
            add_btn = page.get_by_role("button", name="Add step")
            for _ in range(target - ui_count):
                await add_btn.click()
                await asyncio.sleep(0.7)
            ui_count = await step_labels.count()
            log(f"  added -> {ui_count}")

        # Always fill every card with our computed values
        filled = 0
        for i, seg in enumerate(segments):
            # Resolve the locator dynamically to get the latest elements
            step_labels = page.locator("text=STEP DETAILS")
            card, _ = await _get_card(page, step_labels, i)
            if card is None:
                # Wait a bit for the card to render
                await asyncio.sleep(0.5)
                step_labels = page.locator("text=STEP DETAILS")
                card, _ = await _get_card(page, step_labels, i)
                if card is None:
                    log(f"  card {i+1} not found, skipping", "WARN")
                    continue
            try:
                await _fill_card(card, seg)
                filled += 1
            except Exception as exc:
                log(f"  fill step {i+1}: {str(exc)[:100]}", "WARN")
            await asyncio.sleep(0.05)

        log(f"  filled {filled}/{target}")
        await page.screenshot(path=str(SCREENSHOTS_DIR / f"{lesson_key}_before_save.png"))

        await page.get_by_role("button", name="Save Changes").click()
        await asyncio.sleep(3)

        # Capture any toast/alert that appeared
        for sel in ["[role='alert']", ".alert", ".toast", ".notification"]:
            try:
                el = page.locator(sel)
                if await el.count() > 0:
                    txt = (await el.first.text_content() or "").strip()
                    if txt:
                        log(f"  notice: {txt[:120]}", "WARN")
                        break
            except Exception:
                pass

        await page.screenshot(path=str(SCREENSHOTS_DIR / f"{lesson_key}_after_save.png"))

        # Verify: read back a few cards and confirm they match what we sent
        ok = await _verify_ui_state(page, segments, sample=min(3, target))
        if ok:
            log("  saved + verified", "OK")
        else:
            log("  save completed but verification failed", "WARN")
        return ok
    except Exception as exc:
        log(f"  sync_steps_via_ui error: {str(exc)[:120]}", "ERROR")
        return False


async def _verify_ui_state(page, segments: List[Dict[str, Any]], sample: int) -> bool:
    """Spot-check the first `sample` cards. Tight tolerance to actually catch drift."""
    if sample <= 0 or not segments:
        return True
    step_labels = page.locator("text=STEP DETAILS")
    ok_count = 0
    for i in range(sample):
        card, _ = await _get_card(page, step_labels, i)
        if card is None:
            continue
        try:
            inputs = card.locator("input")
            ui_start = _parse_time(await inputs.nth(0).input_value())
            ui_end = _parse_time(await inputs.nth(1).input_value())
            ta = card.locator("textarea")
            if await ta.count() > 0:
                ui_text = (await ta.first.input_value()) or ""
            else:
                ce = card.locator("[contenteditable='true']")
                ui_text = (await ce.first.inner_text()) if await ce.count() > 0 else ""
        except Exception:
            continue

        seg = segments[i]
        if (abs(ui_start - seg["start"]) <= 0.10
                and abs(ui_end - seg["end"]) <= 0.10
                and normalize_advanced(ui_text) == normalize_advanced(seg["text"])):
            ok_count += 1
    return ok_count == sample


# ── Lesson processor ──────────────────────────────────────────────────────────
async def process_lesson(page, lesson_url: str, lesson_num: int, total: int, config: dict) -> Dict[str, Any]:
    result = {"lesson_num": lesson_num, "url": lesson_url, "status": "pending", "segments": 0}
    t_start = time.time()

    level = config.get("level", "Unknown")
    story_name = config.get("course_name", "Unknown")
    course_slug = config.get("course_slug", "course")
    lesson_key = f"{course_slug}_lesson_{lesson_num:02d}"

    data = await get_lesson_data(page, lesson_url)
    if not data:
        result["status"] = "error_no_data"
        return result

    lesson_name = data["lesson_name"]
    result["lesson_name"] = lesson_name

    print()
    print(f"{_BL}{_B}=== Lesson {lesson_num:02d}/{total} — [{level}] {story_name} — {lesson_name} ==={_R}")
    log(f"video_id={data['video_id']}", "STEP")

    # 1. Audio
    audio = await download_audio(page, data["video_url"], lesson_key)
    if not audio:
        result["status"] = "error_no_audio"
        return result
    duration = get_audio_duration(audio)
    log(f"  duration: {duration:.1f}s")

    # 2. PDF
    pdf_path = find_pdf_for_lesson(level, story_name, lesson_name)
    pdf_sentences: List[str] = []
    if pdf_path and Path(pdf_path).exists():
        pdf_sentences = extract_sentences_from_pdf(pdf_path)
        log(f"  PDF: {len(pdf_sentences)} sentences")
    else:
        log(f"  no PDF for '{lesson_name}' — audio-only mode", "WARN")

    # 3. Reconcile
    log("reconcile...", "STEP")
    try:
        steps, report, whisper_words = reconcile(
            audio, pdf_sentences, profile_name=ACCURACY_MODE,
        )
    except Exception as exc:
        log(f"reconcile error: {str(exc)[:160]}", "ERROR")
        traceback.print_exc()
        result["status"] = "error_reconcile"
        return result

    if not steps:
        log("no steps after reconcile — skip", "WARN")
        result["status"] = "skip_empty_steps"
        return result

    log(f"  kept={report.get('kept',0)} added={report.get('added',0)} "
        f"interpolated={report.get('swapped',0)} -> {len(steps)}")

    # 4. Refine timing
    log("refine timing...", "STEP")
    try:
        segments = refine_segments(audio, steps, whisper_words, CFG)
    except Exception as exc:
        log(f"refine error: {str(exc)[:160]}", "ERROR")
        result["status"] = "error_alignment"
        return result

    if not segments:
        log("no segments after refine", "WARN")
        result["status"] = "skip_no_speech"
        return result

    # Clamp end to audio duration
    if duration > 0:
        for seg in segments:
            seg["end"] = min(seg["end"], duration)

    # 5. Save TXT + JSON debug
    safe = re.sub(r"[^\w\s-]", "", f"{level}_{story_name}_{lesson_name}")
    txt = STEPS_DIR / f"{safe}_steps.txt"
    with open(txt, "w", encoding="utf-8") as tf:
        for i, s in enumerate(segments):
            tf.write(
                f"Level: {level} | Story: {story_name} | Bài: {lesson_num} | "
                f"Lesson: {lesson_name} | Step: {i+1} | "
                f"Time: {secs_to_time(s['start'])} - {secs_to_time(s['end'])} | "
                f"Content: {s['text']}\n"
            )

    with open(SEGMENTS_DIR / f"{lesson_key}_segments.json", "w", encoding="utf-8") as f:
        json.dump(segments, f, indent=2, ensure_ascii=False)
    with open(DEBUG_DIR / f"{lesson_key}_reconcile_report.json", "w", encoding="utf-8") as f:
        # remove non-serializable entries
        slim = {k: v for k, v in report.items() if k != "steps_meta"}
        json.dump(slim, f, indent=2, ensure_ascii=False)

    debug_alignment = []
    meta = report.get("steps_meta", steps)
    for idx, s in enumerate(segments):
        m = meta[idx] if idx < len(meta) else {}
        debug_alignment.append({
            "expected": s["text"],
            "start_raw": s.get("start_raw", s["start"]),
            "end_raw": s.get("end_raw", s["end"]),
            "start_refined": s["start"],
            "end_refined": s["end"],
            "content_confidence": s.get("content_confidence", 1.0),
            "timing_confidence": s.get("timing_confidence", 1.0),
            "overall_confidence": s.get("overall_confidence", 1.0),
            "source": m.get("source", s.get("source", "unknown")),
        })
    with open(DEBUG_DIR / f"{lesson_key}_alignment_debug.json", "w", encoding="utf-8") as f:
        json.dump(debug_alignment, f, indent=2, ensure_ascii=False)

    result["segments"] = len(segments)

    # Brief overlap / confidence summary
    low_conf = sum(1 for s in segments if s.get("content_confidence", 1.0) < 0.5)
    if low_conf:
        log(f"  {low_conf}/{len(segments)} segments have content_confidence<0.5", "WARN")

    recovered_count = len(report.get("recovered_from_audio", []))
    display_lesson_confidence_summary(segments, recovered_count, len(pdf_sentences))

    # 6. UI sync
    await page.goto(lesson_url, wait_until="domcontentloaded", timeout=30000)
    await asyncio.sleep(1)
    await click_edit_step(page)
    ok = await sync_steps_via_ui(page, segments, lesson_key)
    result["status"] = "success" if ok else "error_ui"

    # Cleanup
    for f in (# audio,
              SEGMENTS_DIR / f"{lesson_key}_segments.json",
              SCREENSHOTS_DIR / f"{lesson_key}_before_save.png",
              SCREENSHOTS_DIR / f"{lesson_key}_after_save.png"):
        try:
            if f and Path(f).exists():
                Path(f).unlink()
        except Exception:
            pass

    rotate_logs()

    elapsed = time.time() - t_start
    color = _GR if result["status"] == "success" else _RD
    print(f"  {color}-> {result['status']}  {len(segments)} segs  {elapsed:.1f}s{_R}")
    return result


# ── Log rotation ──────────────────────────────────────────────────────────────
MAX_LOG_LESSONS = 10


def rotate_logs():
    for directory, pattern in [(STEPS_DIR, "*_steps.txt"),
                                (SCREENSHOTS_DIR, "*.png"),
                                (SEGMENTS_DIR, "*.json")]:
        files = sorted(directory.glob(pattern), key=lambda f: f.stat().st_mtime, reverse=True)
        for old in files[MAX_LOG_LESSONS:]:
            try: old.unlink()
            except Exception: pass


# ── Config loading ────────────────────────────────────────────────────────────
async def load_or_select_config() -> Optional[dict]:
    if CONFIG_FILE.exists():
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                config = json.load(f)
            print(f"\n{_YL}{_B}Config from previous run:{_R}")
            print(f"  Level   : {config.get('level','N/A')}")
            print(f"  Story   : {config.get('course_name','N/A')}")
            print(f"  Lessons : {len(config.get('lesson_urls', []))}")
            choice = input(f"\n  {_YL}Use this config? (y/n, default n): {_R}").strip().lower()
            if choice == "y":
                log("using cached config", "OK")
                return config
            CONFIG_FILE.unlink()
            log("cleared config — running menu", "WARN")
        except Exception as exc:
            log(f"config read error: {exc}", "WARN")

    if not await interactive_menu():
        return None
    if not CONFIG_FILE.exists():
        log("no config after menu", "ERROR")
        return None
    with open(CONFIG_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


# ── Run ───────────────────────────────────────────────────────────────────────
async def run() -> None:
    log(f"LittleCat pipeline — {ACCURACY_MODE.upper()}", "HEAD")

    config = await load_or_select_config()
    if not config:
        log("no config", "ERROR"); return

    lesson_urls = config.get("lesson_urls", [])
    if not lesson_urls:
        log("no lessons", "ERROR"); return

    total = len(lesson_urls)
    print(f"\n{_MG}{_B}LittleCat pipeline  •  {ACCURACY_MODE.upper()}  •  {total} lessons{_R}")
    input(f"\n  {_YL}Press Enter to start...{_R}")

    all_results: List[Dict[str, Any]] = []
    t_run = time.time()

    async with async_playwright() as pw:
        ctx = await pw.chromium.launch_persistent_context(
            user_data_dir=EDGE_PROFILE,
            executable_path=EDGE_EXE,
            channel="msedge",
            headless=False,
            ignore_https_errors=True,
            args=["--profile-directory=Default", "--no-first-run",
                  "--no-default-browser-check", "--disable-extensions"],
            viewport={"width": 1400, "height": 900},
        )
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()

        try:
            log("preloading WhisperX + align models...", "STEP")
            preload_models(ACCURACY_MODE)
            log("models ready", "OK")

            for i, lesson_info in enumerate(lesson_urls, 1):
                url = lesson_info.get("url")
                lesson_config = dict(config)
                if lesson_info.get("story_name"):
                    lesson_config["course_name"] = lesson_info["story_name"]
                try:
                    result = await process_lesson(page, url, i, total, lesson_config)
                    all_results.append(result)
                    log(f"lesson {i}/{total} — {result['status']} "
                        f"({result.get('segments',0)} segs)",
                        "OK" if result["status"] == "success" else "WARN")
                except KeyboardInterrupt:
                    log("interrupted by user", "WARN"); break
                except Exception as exc:
                    log(f"lesson {i} unhandled: {str(exc)[:120]}", "ERROR")
                    traceback.print_exc()
                    all_results.append({
                        "lesson_num": i, "url": url,
                        "status": "error_unhandled", "error": str(exc),
                    })
                await asyncio.sleep(1)
        except Exception as exc:
            log(f"fatal: {str(exc)[:120]}", "ERROR")
            traceback.print_exc()
        finally:
            with open(RESULTS_FILE, "w", encoding="utf-8") as f:
                json.dump(all_results, f, indent=2, ensure_ascii=False)

            elapsed = time.time() - t_run
            success = sum(1 for r in all_results if r.get("status") == "success")
            print(f"\n{_GR}{_B}Done. {success}/{len(all_results)} success "
                  f"in {elapsed:.0f}s ({elapsed/60:.1f}min){_R}")

            cache = WORK_DIR / "course_structure.json"
            try:
                if cache.exists():
                    cache.unlink()
            except Exception:
                pass

            await asyncio.sleep(10)
            await ctx.close()


if __name__ == "__main__":
    asyncio.run(run())
