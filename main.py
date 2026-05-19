"""
LittleCat Subtitle Sync — v5
Flow per lesson:
  1. Open lesson page → get video URL
  2. Download full MP4 video (cached in tmp_video/)
  3. Extract WAV audio from local MP4 (cached)
  4. Whisper "medium" with word_timestamps=True → precise segment boundaries
  5. Open editor → delete/add/fill steps → Save
"""
import asyncio
import html as html_mod
import json
import os
import subprocess
import sys
import time
import traceback
from pathlib import Path

from playwright.async_api import async_playwright

# Import menu functions
sys.path.insert(0, str(Path(__file__).parent))
from menu import interactive_menu

# ── Config ────────────────────────────────────────────────────────────────────
WORK_DIR     = Path(r"C:\Users\ema03\littlecat_automation")
LINK_FILE    = WORK_DIR / "link.txt"

# Đọc BASE_URL từ link.txt
def get_base_url() -> str:
    """Đọc BASE_URL từ link.txt"""
    default_base = "https://littlecat.vn"
    try:
        if LINK_FILE.exists():
            url = LINK_FILE.read_text(encoding="utf-8").strip()
            if url:
                from urllib.parse import urlparse
                parsed = urlparse(url)
                return f"{parsed.scheme}://{parsed.netloc}"
    except Exception:
        pass
    return default_base

BASE_URL     = get_base_url()
START_URL    = f"{BASE_URL}/stories"  # Sẽ được override bởi menu
EDGE_EXE     = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
EDGE_PROFILE = os.path.join(os.environ["LOCALAPPDATA"], "Microsoft", "Edge", "User Data")
VIDEO_DIR    = WORK_DIR / "tmp_video"
AUDIO_DIR    = WORK_DIR / "tmp_audio"
LOG_FILE     = WORK_DIR / "progress.log"
RESULTS_FILE = WORK_DIR / "results.json"
CONFIG_FILE  = WORK_DIR / "selected_config.json"

WHISPER_MODEL    = "medium"   # more accurate than "small" for children's phonics
MIN_GAP_SECS     = 0.200      # minimum gap between consecutive steps (visible separation)
SPLIT_GAP_SECS   = 1.500      # hard split when gap between words > 1.5 s (vocabulary)
SENTENCE_GAP     = 0.300      # split at sentence boundary (. ? !) when pause > 300 ms

VIDEO_DIR.mkdir(parents=True, exist_ok=True)
AUDIO_DIR.mkdir(parents=True, exist_ok=True)

# ── Logging ───────────────────────────────────────────────────────────────────
_log_fh = open(LOG_FILE, "a", encoding="utf-8")

def log(msg: str, level: str = "INFO") -> None:
    line = f"[{time.strftime('%H:%M:%S')}][{level}] {msg}"
    try:
        print(line.encode("ascii", errors="replace").decode("ascii"), flush=True)
    except Exception:
        pass
    _log_fh.write(line + "\n")
    _log_fh.flush()


# ── Time format ───────────────────────────────────────────────────────────────

def secs_to_time(seconds: float) -> str:
    """Convert seconds → MM:SS.mmm"""
    seconds = max(0.0, seconds)
    m  = int(seconds) // 60
    s  = int(seconds) % 60
    ms = int(round((seconds % 1) * 1000))
    if ms >= 1000:
        s += 1; ms = 0
    return f"{m:02d}:{s:02d}.{ms:03d}"


# ── Whisper ───────────────────────────────────────────────────────────────────
_whisper = None

def get_whisper():
    global _whisper
    if _whisper is None:
        log(f"Loading Whisper '{WHISPER_MODEL}'...")
        from faster_whisper import WhisperModel
        _whisper = WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8")
        log("Whisper ready.")
    return _whisper


GAP_FILL_THRESHOLD = 4.0   # re-scan any gap larger than this (seconds)


def _transcribe_slice(audio_path: Path, start_sec: float, end_sec: float) -> list:
    """Transcribe a sub-slice of audio and return [{text,start,end}] with absolute times."""
    import tempfile
    fd, tmp_str = tempfile.mkstemp(suffix=".wav")
    import os; os.close(fd)
    tmp = Path(tmp_str)
    try:
        r = subprocess.run(
            ["ffmpeg", "-y", "-i", str(audio_path),
             "-ss", str(start_sec), "-t", str(end_sec - start_sec),
             str(tmp)],
            capture_output=True, timeout=30,
        )
        if r.returncode != 0 or not tmp.exists():
            return []
        model = get_whisper()
        segs_iter, _ = model.transcribe(
            str(tmp), language="en",
            vad_filter=True,
            vad_parameters={"threshold": 0.15, "min_silence_duration_ms": 200, "speech_pad_ms": 50},
            word_timestamps=True,
            condition_on_previous_text=False,
        )
        found = []
        for seg in segs_iter:
            text = seg.text.strip()
            if not text:
                continue
            words = list(seg.words or [])
            if words:
                abs_start = start_sec + words[0].start
                abs_end   = start_sec + words[-1].end
            else:
                abs_start = start_sec + seg.start
                abs_end   = start_sec + seg.end
            if abs_end - abs_start >= 0.05:
                found.append({"text": text, "start": abs_start, "end": abs_end})
        return found
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass


def transcribe_segments(audio_path: Path) -> list:
    """
    Transcribe audio → [{text, start, end}] using exact word-level timestamps.
    No buffer added — boundaries are exactly where words start/end.
    Consecutive steps are separated by at least MIN_GAP_SECS.
    Large gaps (> GAP_FILL_THRESHOLD) are re-scanned to catch quiet speech.
    Post-process to merge into complete sentences.
    """
    model = get_whisper()
    segs_iter, _ = model.transcribe(
        str(audio_path),
        language="en",
        vad_filter=True,
        vad_parameters={
            "threshold": 0.20,
            "min_silence_duration_ms": 300,
            "speech_pad_ms": 100,
        },
        word_timestamps=True,
        condition_on_previous_text=False,
    )

    raw = []
    for seg in segs_iter:
        text = seg.text.strip()
        if not text:
            continue
        words = list(seg.words or [])
        if not words:
            if seg.end - seg.start >= 0.05:
                raw.append({"text": text, "start": seg.start, "end": seg.end})
            continue

        # Split segment wherever:
        #   - gap > SPLIT_GAP_SECS (vocabulary words said separately), OR
        #   - previous word ends a sentence (. ? !) AND gap > SENTENCE_GAP AND
        #     next word starts with a capital letter
        group = [words[0]]
        for w in words[1:]:
            gap = w.start - group[-1].end
            prev_text = group[-1].word.strip()
            next_text = w.word.strip()
            ends_sentence = prev_text.endswith(('.', '?', '!'))
            next_is_capital = bool(next_text) and next_text[0].isupper()

            if gap > SPLIT_GAP_SECS:
                sub_text = "".join(ww.word for ww in group).strip()
                if sub_text and group[-1].end - group[0].start >= 0.05:
                    raw.append({"text": sub_text,
                                "start": group[0].start,
                                "end":   group[-1].end})
                group = [w]
            elif ends_sentence and gap > SENTENCE_GAP and next_is_capital:
                sub_text = "".join(ww.word for ww in group).strip()
                if sub_text and group[-1].end - group[0].start >= 0.05:
                    raw.append({"text": sub_text,
                                "start": group[0].start,
                                "end":   group[-1].end})
                group = [w]
            else:
                group.append(w)
        # last group
        sub_text = "".join(ww.word for ww in group).strip()
        if sub_text and group[-1].end - group[0].start >= 0.05:
            raw.append({"text": sub_text,
                        "start": group[0].start,
                        "end":   group[-1].end})

    if not raw:
        log("  Whisper: 0 segments")
        return []

    # Use exact timestamps — no buffer
    result = [{"text": r["text"],
               "start": round(r["start"], 3),
               "end":   round(r["end"],   3)} for r in raw]

    # Set step 1 start time to 3 seconds (before enforcing gaps)
    if result and len(result) > 0:
        original_start = result[0]["start"]
        result[0]["start"] = 3.0
        # Adjust end time if needed to maintain minimum duration
        if result[0]["end"] < 3.05:
            result[0]["end"] = round(result[0]["start"] + 0.05, 3)
        log(f"  Step 1 start time set to 3.0s (was {original_start:.3f}s)")

    # POST-PROCESSING: Merge fragments into complete sentences
    # A complete sentence should:
    # 1. Have at least 3 words OR end with punctuation (. ? !)
    # 2. Not be a single word unless it's a complete exclamation
    merged = []
    i = 0
    while i < len(result):
        current = result[i]
        text = current["text"].strip()
        word_count = len(text.split())
        
        # Check if this is a complete sentence
        ends_with_punct = text.endswith(('.', '?', '!'))
        is_complete = ends_with_punct or word_count >= 3
        
        # If incomplete and there's a next segment, try to merge
        if not is_complete and i + 1 < len(result):
            next_seg = result[i + 1]
            gap = next_seg["start"] - current["end"]
            
            # Merge if gap is small (< 2 seconds) - they belong together
            if gap < 2.0:
                # Merge current with next
                merged_text = text + " " + next_seg["text"].strip()
                merged.append({
                    "text": merged_text,
                    "start": current["start"],
                    "end": next_seg["end"]
                })
                i += 2  # Skip next since we merged it
                continue
        
        # Keep as is
        merged.append(current)
        i += 1
    
    result = merged
    
    # Second pass: Merge very short segments (< 2 words) with previous
    final = []
    for i, seg in enumerate(result):
        text = seg["text"].strip()
        word_count = len(text.split())
        
        # If very short and not the first segment, try to merge with previous
        if word_count < 2 and final:
            prev = final[-1]
            gap = seg["start"] - prev["end"]
            
            # Merge if gap is reasonable (< 3 seconds)
            if gap < 3.0:
                final[-1] = {
                    "text": prev["text"] + " " + text,
                    "start": prev["start"],
                    "end": seg["end"]
                }
                continue
        
        final.append(seg)
    
    result = final

    # Enforce minimum gap between consecutive steps
    for i in range(len(result) - 1):
        if result[i]["end"] + MIN_GAP_SECS > result[i + 1]["start"]:
            raw_mid   = (result[i]["end"] + result[i + 1]["start"]) / 2
            new_end   = round(raw_mid - MIN_GAP_SECS / 2, 3)
            new_start = round(raw_mid + MIN_GAP_SECS / 2, 3)

            if new_end > result[i]["start"] + 0.05:
                result[i]["end"] = new_end
            else:
                result[i]["end"] = round(result[i]["start"] + 0.05, 3)

            if new_start < result[i + 1]["end"] - 0.05:
                result[i + 1]["start"] = new_start
            else:
                result[i + 1]["start"] = round(result[i + 1]["end"] - 0.05, 3)

    # Gap-fill: re-scan any large gap to catch quiet speech missed by full-file VAD
    gaps_filled = 0
    i = 0
    while i < len(result) - 1:
        gap_start = result[i]["end"]
        gap_end   = result[i + 1]["start"]
        if gap_end - gap_start > GAP_FILL_THRESHOLD:
            # Add 0.3s margin on each side
            slice_start = max(0.0, gap_start - 0.3)
            slice_end   = gap_end + 0.3
            extra = _transcribe_slice(audio_path, slice_start, slice_end)
            # Keep only segments that fall within the gap (not overlapping existing)
            extra = [s for s in extra
                     if s["start"] > result[i]["end"] and s["end"] < result[i + 1]["start"]]
            if extra:
                log(f"  Gap-fill [{secs_to_time(gap_start)}-{secs_to_time(gap_end)}]: "
                    f"+{len(extra)} segment(s)")
                result = result[:i + 1] + extra + result[i + 1:]
                gaps_filled += len(extra)
                i += len(extra)
        i += 1

    if gaps_filled:
        log(f"  Gap-fill total: +{gaps_filled} segments")

    log(f"  Whisper: {len(result)} segments (after merging)")
    return result


# ── Video / Audio ──────────────────────────────────────────────────────────────

async def resolve_s3_url(page, video_url: str) -> str:
    tab = await page.context.new_page()
    s3_url = None
    try:
        resp = await tab.goto(video_url, wait_until="load", timeout=20000)
        if resp:
            url = resp.url
            ct  = resp.headers.get("content-type", "")
            if "video" in ct or "mp4" in ct or "s3" in url or url.endswith(".mp4"):
                s3_url = url
        if not s3_url:
            t = tab.url
            if "s3" in t or ".mp4" in t:
                s3_url = t
    except Exception as exc:
        log(f"  resolve_s3: {str(exc)[:80]}", "WARN")
    finally:
        try:
            await tab.close()
        except Exception:
            pass
    if s3_url:
        log(f"  S3: {s3_url[:80]}")
    return s3_url or video_url


async def download_video(page, video_url: str, lesson_id: str) -> Path:
    """Download full MP4 video (cached). Returns path or None."""
    mp4 = VIDEO_DIR / f"{lesson_id}.mp4"
    if mp4.exists() and mp4.stat().st_size > 50_000:
        log(f"  Video cached: {mp4.name}  ({mp4.stat().st_size // 1024} KB)")
        return mp4

    log(f"  Downloading video {lesson_id}...")
    s3 = await resolve_s3_url(page, video_url)
    try:
        # Download audio-only (no video stream) — nhỏ hơn ~10x, tải nhanh hơn
        r = subprocess.run(
            ["ffmpeg", "-y", "-i", s3, "-vn", "-acodec", "aac", "-b:a", "64k", str(mp4)],
            capture_output=True, timeout=600, encoding="utf-8", errors="replace",
        )
        if r.returncode == 0 and mp4.exists() and mp4.stat().st_size > 1_000:
            log(f"  Audio-only download: {mp4.stat().st_size // 1024} KB")
            return mp4
        log(f"  ffmpeg rc={r.returncode}: {r.stderr[-200:]}", "WARN")
    except Exception as exc:
        log(f"  ffmpeg error: {str(exc)[:100]}", "WARN")
    return None


def extract_audio(video_path: Path) -> Path:
    """Extract 16kHz mono WAV from local MP4 (cached)."""
    wav = AUDIO_DIR / (video_path.stem + ".wav")
    if wav.exists() and wav.stat().st_size > 5_000:
        log(f"  Audio cached: {wav.name}")
        return wav

    log(f"  Extracting audio from {video_path.name}...")
    r = subprocess.run(
        ["ffmpeg", "-y", "-i", str(video_path),
         "-vn", "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1", str(wav)],
        capture_output=True, timeout=120, encoding="utf-8", errors="replace",
    )
    if r.returncode == 0 and wav.exists() and wav.stat().st_size > 5_000:
        log(f"  Audio: {wav.stat().st_size // 1024} KB")
        return wav
    log(f"  Audio extract failed: {r.stderr[-150:]}", "WARN")
    return None


def get_video_duration(video_path: Path) -> float:
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "quiet", "-show_entries", "format=duration",
             "-of", "csv=p=0", str(video_path)],
            capture_output=True, text=True, timeout=10,
        )
        return float(r.stdout.strip())
    except Exception:
        return 0.0


# ── Page data ──────────────────────────────────────────────────────────────────

async def get_page_props(page) -> dict:
    try:
        raw = await page.eval_on_selector(
            "[data-page]", "el => el.getAttribute('data-page')"
        )
        if raw:
            return json.loads(html_mod.unescape(raw))
    except Exception:
        pass
    return {}


async def get_lesson_data(page, url: str) -> dict:
    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=30000)
        await asyncio.sleep(2)
    except Exception as exc:
        log(f"  Nav error: {str(exc)[:80]}", "ERROR")
        return None

    props  = await get_page_props(page)
    lesson = props.get("props", {}).get("lesson")
    if not lesson:
        log("  No lesson props", "ERROR")
        return None

    video = lesson.get("video", {})
    return {
        "lesson_id":   lesson["id"],
        "lesson_name": lesson.get("name", ""),
        "video_id":    lesson["video_id"],
        "video_url":   video.get("public_url", ""),
    }


# ── Validation ────────────────────────────────────────────────────────────────

# Danh sách các cụm từ Whisper thường hallucinate (tự thêm vào)
HALLUCINATION_PHRASES = [
    "thanks for watching",
    "thank you for watching",
    "please subscribe",
    "like and subscribe",
    "don't forget to subscribe",
    "hit the bell",
    "turn on notifications",
    "see you next time",
    "see you in the next video",
    "bye bye",
]

def is_hallucination(text: str) -> bool:
    """
    Kiểm tra xem text có phải là hallucination của Whisper không.
    Whisper thường tự thêm các cụm từ YouTube phổ biến vào khoảng im lặng.
    """
    text_lower = text.lower().strip()
    
    # Kiểm tra các cụm từ hallucination phổ biến
    for phrase in HALLUCINATION_PHRASES:
        if phrase in text_lower:
            return True
    
    return False


def is_complete_sentence(text: str) -> bool:
    """
    Kiểm tra xem text có phải là câu hoàn chỉnh không.
    Tiêu chí:
    - Có ít nhất 3 từ HOẶC
    - Kết thúc bằng dấu câu (. ? !) HOẶC
    - Là câu cảm thán ngắn (Oh, Ah, Yes, No, etc.)
    """
    text = text.strip()
    if not text:
        return False
    
    # Đếm số từ
    words = text.split()
    word_count = len(words)
    
    # Kết thúc bằng dấu câu
    ends_with_punct = text.endswith(('.', '?', '!'))
    
    # Câu cảm thán ngắn hợp lệ
    short_exclamations = ['oh', 'ah', 'yes', 'no', 'wow', 'hey', 'well', 'so', 'now', 'then']
    is_exclamation = word_count <= 2 and words[0].lower() in short_exclamations
    
    # Câu hoàn chỉnh nếu:
    # 1. Có >= 3 từ
    # 2. Kết thúc bằng dấu câu
    # 3. Là câu cảm thán hợp lệ
    return word_count >= 3 or ends_with_punct or is_exclamation


def validate_and_fix_segments(segments: list) -> list:
    """
    Kiểm tra và sửa các segments để đảm bảo mỗi step là câu hoàn chỉnh.
    Loại bỏ các hallucination của Whisper.
    Trả về danh sách segments đã được fix.
    """
    if not segments:
        return segments
    
    log("  Validating segments...")
    
    # Bước 1: Loại bỏ hallucinations
    filtered = []
    hallucinations_removed = 0
    
    for seg in segments:
        text = seg["text"].strip()
        
        if is_hallucination(text):
            hallucinations_removed += 1
            log(f"    Removed hallucination: \"{text}\"", "WARN")
            continue
        
        filtered.append(seg)
    
    if hallucinations_removed > 0:
        log(f"  Removed {hallucinations_removed} hallucination(s)")
    
    segments = filtered
    
    # Bước 2: Merge các câu chưa hoàn chỉnh
    fixed = []
    issues_found = 0
    
    i = 0
    while i < len(segments):
        current = segments[i]
        text = current["text"].strip()
        
        # Kiểm tra xem câu có hoàn chỉnh không
        if is_complete_sentence(text):
            fixed.append(current)
            i += 1
            continue
        
        # Câu chưa hoàn chỉnh - cần merge
        issues_found += 1
        log(f"    Issue #{issues_found}: \"{text[:50]}...\" (incomplete)", "WARN")
        
        # Thử merge với segment tiếp theo
        if i + 1 < len(segments):
            next_seg = segments[i + 1]
            gap = next_seg["start"] - current["end"]
            
            # Merge nếu gap hợp lý (< 3 giây)
            if gap < 3.0:
                merged_text = text + " " + next_seg["text"].strip()
                merged = {
                    "text": merged_text,
                    "start": current["start"],
                    "end": next_seg["end"]
                }
                log(f"      → Merged with next: \"{merged_text[:60]}...\"")
                fixed.append(merged)
                i += 2  # Skip next vì đã merge
                continue
        
        # Không thể merge - giữ nguyên nhưng cảnh báo
        log(f"      → Kept as-is (cannot merge)", "WARN")
        fixed.append(current)
        i += 1
    
    if issues_found > 0:
        log(f"  Validation: Fixed {issues_found} incomplete sentences")
    else:
        log(f"  Validation: All {len(segments)} segments are complete sentences ✓")
    
    return fixed


# ── UI interaction ─────────────────────────────────────────────────────────────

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
        log("  Clicked 'Edit step'")
        return True
    except Exception as exc:
        log(f"  click_edit_step: {str(exc)[:80]}", "WARN")
        return False


TIME_TOLERANCE = 0.5  # seconds — acceptable timing difference between Whisper and UI


def _parse_time(t: str) -> float:
    """Parse MM:SS.mmm → seconds. Returns -1 on failure."""
    try:
        t = t.strip()
        parts = t.split(":")
        if len(parts) == 2:
            return int(parts[0]) * 60 + float(parts[1])
        return float(t)
    except Exception:
        return -1.0


async def _read_step_values(card) -> dict:
    """Read {start, end, text} from a step card. Returns {} on failure."""
    try:
        inputs = card.locator("input")
        start_str = await inputs.nth(0).input_value()
        end_str   = await inputs.nth(1).input_value()
        ta = card.locator("textarea")
        if await ta.count() > 0:
            text = await ta.first.input_value()
        else:
            ce = card.locator("[contenteditable='true']")
            text = (await ce.first.inner_text()) if await ce.count() > 0 else ""
        return {"start": _parse_time(start_str), "end": _parse_time(end_str), "text": text.strip()}
    except Exception:
        return {}


def _step_matches(ui: dict, seg: dict) -> bool:
    """True if UI step timing and text already match the segment."""
    if not ui or ui["start"] < 0:
        return False
    time_ok = (abs(ui["start"] - seg["start"]) <= TIME_TOLERANCE and
               abs(ui["end"]   - seg["end"])   <= TIME_TOLERANCE)
    text_ok = ui["text"].lower() == seg["text"].lower()
    return time_ok and text_ok


async def _get_card(page, step_labels, i: int):
    label  = step_labels.nth(i)
    handle = await label.element_handle()
    if not handle:
        return None, 0
    info = await page.evaluate("""(el) => {
        let node = el;
        for (let k = 0; k < 12; k++) {
            if (!node?.parentElement) break;
            node = node.parentElement;
            const inputs = node.querySelectorAll('input');
            if (inputs.length >= 2)
                return {found: true, count: inputs.length};
        }
        return {found: false, count: 0};
    }""", handle)
    if not info.get("found"):
        return None, 0
    card = label.locator(f"xpath=ancestor::*[count(.//input)>={info['count']}][1]")
    return card, info["count"]


async def _delete_last_step(page) -> bool:
    """Click the last 'Remove Step' button and accept the confirmation dialog."""
    # Register dialog handler BEFORE clicking so it fires when the confirm appears
    async def _accept_dialog(dialog):
        await dialog.accept()

    remove_btns = page.locator("button[title='Remove Step']")
    btn_count = await remove_btns.count()
    if btn_count > 0:
        last_btn = remove_btns.nth(btn_count - 1)
        await last_btn.scroll_into_view_if_needed()
        page.once("dialog", _accept_dialog)
        await last_btn.click()
        await asyncio.sleep(1.5)  # wait for dialog accept + React re-render
        return True

    # Fallback selectors
    for sel in ["button[title*='emove']", "button[title*='elete']",
                "button[title*='rash']", "button[aria-label*='emove']"]:
        btns = page.locator(sel)
        n = await btns.count()
        if n > 0:
            page.once("dialog", _accept_dialog)
            await btns.nth(n - 1).scroll_into_view_if_needed()
            await btns.nth(n - 1).click()
            await asyncio.sleep(1.5)
            return True

    log("    No remove button found", "WARN")
    return False


async def sync_steps_via_ui(page, segments: list, lesson_num: int) -> bool:
    try:
        await page.wait_for_selector("text=Reading Practice Editor", timeout=15000)
        await asyncio.sleep(1.5)
        log("  Editor open")

        step_labels = page.locator("text=STEP DETAILS")
        ui_count    = await step_labels.count()
        target      = len(segments)
        log(f"  UI steps: {ui_count}  |  Whisper segments: {target}")

        # Delete extra steps (scroll to bottom first so last card is visible)
        while ui_count > target:
            await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            await asyncio.sleep(0.3)
            ok = await _delete_last_step(page)
            await asyncio.sleep(0.5)
            new_count = await step_labels.count()
            if not ok or new_count >= ui_count:
                log(f"  Delete failed at {ui_count}", "WARN")
                break
            ui_count = new_count
            log(f"  Deleted -> {ui_count} remaining")

        # Add missing steps
        if target > ui_count:
            add_btn = page.get_by_role("button", name="Add step")
            for _ in range(target - ui_count):
                await add_btn.click()
                await asyncio.sleep(0.7)
            ui_count = await step_labels.count()
            log(f"  Added -> {ui_count}")

        # Check which steps already match — skip those, only fix wrong ones
        step_match = []
        for i, seg in enumerate(segments):
            if i >= ui_count:
                step_match.append(False)
                continue
            card, _ = await _get_card(page, step_labels, i)
            if card is None:
                step_match.append(False)
                continue
            ui_vals = await _read_step_values(card)
            step_match.append(_step_matches(ui_vals, seg))

        all_correct = all(step_match)
        if all_correct:
            log("  All steps already correct — skipping save")
            return True

        # Fill only steps that don't match
        filled = 0
        skipped = 0
        for i, seg in enumerate(segments):
            if i >= ui_count:
                break

            if step_match[i]:
                log(f"    {i+1}: already correct — skip")
                skipped += 1
                continue

            card, _ = await _get_card(page, step_labels, i)
            if card is None:
                log(f"    Step {i+1}: card not found", "WARN")
                continue

            inputs = card.locator("input")

            await inputs.first.scroll_into_view_if_needed()
            await inputs.first.fill(secs_to_time(seg["start"]))
            await page.keyboard.press("Tab")
            await asyncio.sleep(0.05)

            await inputs.nth(1).fill(secs_to_time(seg["end"]))
            await page.keyboard.press("Tab")
            await asyncio.sleep(0.05)

            text_filled = False
            ta = card.locator("textarea")
            if await ta.count() > 0:
                await ta.first.fill(seg["text"])
                text_filled = True
            if not text_filled:
                ce = card.locator("[contenteditable='true']")
                if await ce.count() > 0:
                    await ce.first.fill(seg["text"])

            log(f"    {i+1}: {secs_to_time(seg['start'])} -> {secs_to_time(seg['end'])}"
                f"  \"{seg['text'][:55]}\"")
            filled += 1
            await asyncio.sleep(0.05)

        log(f"  Filled {filled}/{target} steps  (skipped {skipped} already correct)")

        # Screenshot before save
        await page.screenshot(path=str(AUDIO_DIR / f"lesson_{lesson_num:02d}_before_save.png"))

        # Save
        await page.get_by_role("button", name="Save Changes").click()
        await asyncio.sleep(3)

        # Detect save errors
        for sel in ["[role='alert']", ".alert", ".toast", ".notification"]:
            try:
                el = page.locator(sel)
                if await el.count() > 0:
                    txt = (await el.first.text_content() or "").strip()
                    if txt:
                        log(f"  Save notice: {txt[:120]}", "WARN")
                        break
            except Exception:
                pass

        await page.screenshot(path=str(AUDIO_DIR / f"lesson_{lesson_num:02d}_after_save.png"))
        log("  Saved")
        return True

    except Exception as exc:
        log(f"  sync_steps_via_ui error: {str(exc)[:100]}", "ERROR")
        return False


# ── Lesson processor ───────────────────────────────────────────────────────────

async def process_lesson(page, lesson_url: str, lesson_num: int) -> dict:
    result = {"lesson_num": lesson_num, "url": lesson_url,
              "status": "pending", "segments": 0}
    log(f"\n{'='*60}")
    log(f"LESSON {lesson_num}: {lesson_url}")

    # 1. Get lesson/video info
    data = await get_lesson_data(page, lesson_url)
    if not data:
        result["status"] = "error_no_data"
        return result

    log(f"  {data['lesson_name']}  |  video_id={data['video_id']}")
    result["lesson_name"] = data["lesson_name"]

    # 2. Download full video
    video = await download_video(page, data["video_url"], f"lesson_{lesson_num:02d}")
    if not video:
        result["status"] = "error_no_video"
        return result

    # 3. Extract audio from local video
    audio = extract_audio(video)
    if not audio:
        result["status"] = "error_no_audio"
        return result

    # 4. Video duration
    duration = get_video_duration(video)
    log(f"  Duration: {duration:.1f} s")

    # 5. Whisper transcription
    try:
        segments = transcribe_segments(audio)
    except Exception as exc:
        log(f"  Whisper error: {str(exc)[:100]}", "ERROR")
        result["status"] = "error_whisper"
        return result

    if not segments:
        log("  No speech detected — skip", "WARN")
        result["status"] = "skip_no_speech"
        return result

    # Clamp end times to video duration
    if duration > 0:
        for seg in segments:
            seg["end"] = min(seg["end"], duration)

    # 6. VALIDATE AND FIX segments to ensure complete sentences
    segments = validate_and_fix_segments(segments)

    result["segments"] = len(segments)

    # Log all segments
    log(f"  Final segments ({len(segments)} total):")
    for s in segments:
        log(f"    [{secs_to_time(s['start'])} -> {secs_to_time(s['end'])}]  \"{s['text'][:60]}\"")

    # Verify no overlaps
    overlap_found = False
    for i in range(len(segments) - 1):
        gap = segments[i + 1]["start"] - segments[i]["end"]
        if gap < 0:
            log(f"  OVERLAP step {i+1}/{i+2}: gap={gap:.3f}s", "ERROR")
            overlap_found = True
        elif gap < MIN_GAP_SECS:
            log(f"  Tight gap step {i+1}/{i+2}: {gap:.3f}s", "WARN")
    if not overlap_found:
        log("  Overlap check OK")

    # Save segments JSON
    with open(AUDIO_DIR / f"lesson_{lesson_num:02d}_segments.json", "w", encoding="utf-8") as f:
        json.dump(segments, f, indent=2, ensure_ascii=False)

    # 7. Open editor and sync
    await page.goto(lesson_url, wait_until="domcontentloaded", timeout=30000)
    await asyncio.sleep(1)
    await click_edit_step(page)
    ok = await sync_steps_via_ui(page, segments, lesson_num)
    result["status"] = "success" if ok else "error_ui"

    # Cleanup: xóa video và audio sau khi xong để tiết kiệm dung lượng
    for f in [video, audio,
              AUDIO_DIR / f"lesson_{lesson_num:02d}_segments.json",
              AUDIO_DIR / f"lesson_{lesson_num:02d}_before_save.png",
              AUDIO_DIR / f"lesson_{lesson_num:02d}_after_save.png"]:
        try:
            if f and Path(f).exists():
                Path(f).unlink()
        except Exception:
            pass
    log(f"  Cleaned up lesson {lesson_num} files")

    return result


# ── Entry point ────────────────────────────────────────────────────────────────

def print_header(title: str):
    """In header đẹp"""
    print("\n" + "=" * 70)
    print(f"  {title}")
    print("=" * 70)


async def load_or_select_config() -> dict:
    """Load config từ file hoặc chạy menu để chọn"""
    
    # Kiểm tra xem đã có config chưa
    if CONFIG_FILE.exists():
        print_header("💾 TÌM THẤY CONFIG TỪ LẦN CHẠY TRƯỚC")
        
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                config = json.load(f)
            
            print(f"\nLevel: {config.get('level', 'N/A')}")
            print(f"Story: {config.get('course_name', 'N/A')}")
            print(f"Lessons: {len(config.get('lesson_urls', []))}")
            
            choice = input("\nSử dụng config này? (y/n, mặc định n): ").strip().lower()
            
            if choice == "y":
                print("\n✅ Sử dụng config cũ")
                return config
            else:
                print("\n🗑️  Xóa config cũ, chạy menu mới")
                CONFIG_FILE.unlink()
        
        except Exception as e:
            print(f"\n⚠️  Lỗi đọc config: {e}")
            print("Chạy menu mới...")
    
    # Chạy menu để chọn
    print_header("📋 CHỌN LESSONS")
    
    result = await interactive_menu()
    
    if not result:
        print("\n❌ Menu đã hủy hoặc không có lựa chọn!")
        return None
    
    # Kiểm tra config đã được tạo chưa
    if not CONFIG_FILE.exists():
        print("\n❌ Không tìm thấy config! Menu có thể đã bị lỗi.")
        return None
    
    # Load config vừa tạo
    with open(CONFIG_FILE, "r", encoding="utf-8") as f:
        config = json.load(f)
    
    return config


async def run() -> None:
    log("=" * 60)
    log("LittleCat Subtitle Sync v5  (video download + Whisper medium)")
    log("=" * 60)

    # Load hoặc chọn config
    config = await load_or_select_config()
    
    if not config:
        log("ERROR: No config available", "ERROR")
        return
    
    lesson_urls = config.get("lesson_urls", [])
    
    if not lesson_urls:
        log("ERROR: No lessons in config", "ERROR")
        return
    
    print_header("🚀 BẮT ĐẦU XỬ LÝ")
    print(f"Level: {config.get('level', 'N/A')}")
    print(f"Story: {config.get('course_name', 'N/A')}")
    print(f"Lessons: {len(lesson_urls)}")
    
    input("\nNhấn Enter để bắt đầu...")

    all_results = []

    async with async_playwright() as pw:
        ctx = await pw.chromium.launch_persistent_context(
            user_data_dir=EDGE_PROFILE,
            executable_path=EDGE_EXE,
            channel="msedge",
            headless=False,
            args=[
                "--profile-directory=Default",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-extensions",
            ],
            viewport={"width": 1400, "height": 900},
        )
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()

        try:
            get_whisper()  # preload model

            for i, lesson_info in enumerate(lesson_urls, 1):
                url = lesson_info.get("url")
                name = lesson_info.get("name", "Unknown")
                
                log(f"\n{'='*60}")
                log(f"LESSON {i}/{len(lesson_urls)}: {name}")
                log(f"URL: {url}")
                
                try:
                    result = await process_lesson(page, url, i)
                    all_results.append(result)
                    log(f"  => Lesson {i}: {result['status']} ({result.get('segments', 0)} segs)")
                except KeyboardInterrupt:
                    log("Interrupted")
                    break
                except Exception as exc:
                    log(f"  Lesson {i} unhandled: {str(exc)[:100]}", "ERROR")
                    traceback.print_exc()
                    all_results.append({
                        "lesson_num": i, "url": url,
                        "status": "error_unhandled", "error": str(exc),
                    })
                await asyncio.sleep(1)

        except Exception as exc:
            log(f"Fatal: {str(exc)[:100]}", "ERROR")
            traceback.print_exc()
        finally:
            with open(RESULTS_FILE, "w", encoding="utf-8") as f:
                json.dump(all_results, f, indent=2, ensure_ascii=False)

            success = sum(1 for r in all_results if r.get("status") == "success")
            errors  = sum(1 for r in all_results if "error" in r.get("status", ""))
            log(f"\n{'='*60}")
            log(f"DONE: {success} OK | {errors} errors | {len(all_results)} total")

            await asyncio.sleep(30)
            await ctx.close()


if __name__ == "__main__":
    asyncio.run(run())
