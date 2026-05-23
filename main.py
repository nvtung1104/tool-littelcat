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
import re
import difflib
import traceback
from pathlib import Path

from playwright.async_api import async_playwright

# Import menu functions
sys.path.insert(0, str(Path(__file__).parent))
from menu import interactive_menu
from pdf_extractor import extract_steps_from_pdf, find_pdf_for_lesson

# ── Config ────────────────────────────────────────────────────────────────────
WORK_DIR     = Path(__file__).resolve().parent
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
MIN_UNIQUE_TIME_STEP = 0.001  # avoid identical start/end values after rounding
TIMING_OFFSET_SECS = float(os.environ.get("LITTLECAT_TIMING_OFFSET", "0.0"))
FORCE_FILL_ALL_STEPS = os.environ.get("LITTLECAT_FORCE_FILL", "1") != "0"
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
            condition_on_previous_text=True,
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


# ══════════════════════════════════════════════════════════════════════════════
# CÁC HÀM CŨ CÓ THỂ GIỮ NGUYÊN (không xóa cũng được):
#   - get_whisper()
#   - _transcribe_slice()
#   - transcribe_segments()
#   - validate_and_fix_segments()   ← KHÔNG CẦN NỮA (forced align không hallucinate)
# ══════════════════════════════════════════════════════════════════════════════

NUMBER_WORDS = {
    "zero": "0", "oh": "0",
    "one": "1", "first": "1",
    "two": "2", "second": "2",
    "three": "3", "third": "3",
    "four": "4", "fourth": "4",
    "five": "5", "fifth": "5",
    "six": "6", "sixth": "6",
    "seven": "7", "seventh": "7",
    "eight": "8", "eighth": "8",
    "nine": "9", "ninth": "9",
    "ten": "10", "tenth": "10",
    "eleven": "11", "eleventh": "11",
    "twelve": "12", "twelfth": "12",
}


def normalize_match_word(value: str) -> str:
    value = value.replace("\u2019", "'").replace("\u2018", "'").replace("`", "'")
    value = re.sub(r"[^a-z0-9]+", "", value.lower())
    value = re.sub(r"([a-z])\1{2,}", r"\1", value)
    return NUMBER_WORDS.get(value, value)


def tokenize_for_match(text: str) -> list[str]:
    parts = re.findall(r"[A-Za-z0-9']+", text)
    return [token for token in (normalize_match_word(part) for part in parts) if token]


def sequence_match_score(target: list[str], candidate: list[str], start_idx: int, cursor: int) -> float:
    if not target or not candidate:
        return 0.0

    matcher = difflib.SequenceMatcher(None, target, candidate, autojunk=False)
    common = sum(block.size for block in matcher.get_matching_blocks())
    recall = common / len(target)
    precision = common / len(candidate)
    score = (0.55 * recall) + (0.25 * precision) + (0.20 * matcher.ratio())

    if candidate[0] == target[0]:
        score += 0.08
    if candidate[-1] == target[-1]:
        score += 0.08

    score -= abs(len(candidate) - len(target)) * 0.02
    score -= max(0, start_idx - cursor) * 0.0015
    return score


def sequence_coverage(target: list[str], candidate: list[str]) -> tuple[float, float, float]:
    if not target or not candidate:
        return 0.0, 0.0, 0.0
    matcher = difflib.SequenceMatcher(None, target, candidate, autojunk=False)
    common = sum(block.size for block in matcher.get_matching_blocks())
    return common / len(target), common / len(candidate), matcher.ratio()


def trim_span_to_target(target: list[str], whisper_tokens: list[str], start: int, end: int) -> tuple[int, int, float]:
    """Trim a candidate span so it does not swallow the next subtitle line."""
    best_start, best_end = start, end
    best_score = sequence_match_score(target, whisper_tokens[start:end], start, start)
    target_len = len(target)

    min_end = min(end, start + max(1, int(target_len * 0.65)))
    max_end = min(end, start + target_len + 3)
    for candidate_end in range(min_end, max_end + 1):
        score = sequence_match_score(target, whisper_tokens[start:candidate_end], start, start)
        if score > best_score:
            best_start, best_end, best_score = start, candidate_end, score

    return best_start, best_end, best_score


def find_best_word_span(target_tokens: list[str], whisper_tokens: list[str], cursor: int) -> tuple[int, int, float] | None:
    if not target_tokens or cursor >= len(whisper_tokens):
        return None

    target_len = len(target_tokens)
    max_start = min(len(whisper_tokens) - 1, cursor + max(24, target_len * 3))

    # Short lines are the easiest to misplace globally, so only accept the next exact local hit.
    if target_len <= 2:
        for start in range(cursor, max_start + 1):
            end = start + target_len
            if whisper_tokens[start:end] == target_tokens:
                return start, end, 1.0
        return None

    # Prefer a phrase start where the first PDF token is actually heard.
    first_token = target_tokens[0]
    start_positions = [i for i in range(cursor, max_start + 1) if whisper_tokens[i] == first_token]
    if not start_positions:
        start_positions = range(cursor, max_start + 1)

    min_len = max(1, int(target_len * 0.75))
    max_len = min(len(whisper_tokens), target_len + 4)
    best = None
    best_score = 0.0

    for start in start_positions:
        for length in range(min_len, max_len + 1):
            end = start + length
            if end > len(whisper_tokens):
                break
            start2, end2, score = trim_span_to_target(target_tokens, whisper_tokens, start, end)
            recall, precision, ratio = sequence_coverage(target_tokens, whisper_tokens[start2:end2])
            if recall < 0.72:
                continue
            if score > best_score:
                best = (start2, end2, score)
                best_score = score

    if best and best_score >= 0.62:
        return best
    return None


def enforce_non_overlapping_segments(segments: list) -> list:
    """Guarantee strictly increasing non-overlapping timings."""
    for i in range(len(segments) - 1):
        current = segments[i]
        nxt = segments[i + 1]
        if current["end"] + MIN_GAP_SECS > nxt["start"]:
            new_end = max(current["start"] + 0.1, nxt["start"] - MIN_GAP_SECS)
            current["end"] = round(new_end, 3)
            if current["end"] + MIN_GAP_SECS > nxt["start"]:
                duration = max(0.1, nxt["end"] - nxt["start"])
                nxt["start"] = round(current["end"] + MIN_GAP_SECS, 3)
                nxt["end"] = round(nxt["start"] + duration, 3)
    return segments


def make_times_unique(segments: list) -> list:
    """Ensure no start or end timestamp is duplicated after millisecond rounding."""
    used_starts = set()
    used_ends = set()

    for seg in segments:
        start = round(max(0.0, seg["start"]), 3)
        end = round(max(start + MIN_UNIQUE_TIME_STEP, seg["end"]), 3)

        while start in used_starts:
            start = round(start + MIN_UNIQUE_TIME_STEP, 3)
        if end <= start:
            end = round(start + MIN_UNIQUE_TIME_STEP, 3)
        while end in used_ends or end <= start:
            end = round(end + MIN_UNIQUE_TIME_STEP, 3)

        seg["start"] = start
        seg["end"] = end
        used_starts.add(start)
        used_ends.add(end)

    return segments


def normalize_segment_times(segments: list) -> list:
    """Final timing cleanup before writing to files/UI."""
    return make_times_unique(enforce_non_overlapping_segments(segments))


def estimate_missing_duration(tokens: list[str]) -> float:
    return min(2.5, max(0.45, len(tokens) * 0.24))


def fill_unmatched_segments(segments: list) -> list:
    """Place weak/unmatched lines between surrounding matched anchors."""
    filled = [dict(seg) for seg in segments]
    i = 0

    while i < len(filled):
        if filled[i].get("start") is not None:
            i += 1
            continue

        run_start = i
        while i < len(filled) and filled[i].get("start") is None:
            i += 1
        run_end = i

        prev_end = filled[run_start - 1]["end"] if run_start > 0 and filled[run_start - 1].get("end") is not None else 0.0
        next_start = filled[run_end]["start"] if run_end < len(filled) and filled[run_end].get("start") is not None else None
        estimates = [estimate_missing_duration(filled[j].get("tokens", [])) for j in range(run_start, run_end)]
        total = sum(estimates) + (len(estimates) - 1) * MIN_GAP_SECS

        if next_start is not None:
            cursor_time = max(prev_end + MIN_GAP_SECS, next_start - MIN_GAP_SECS - total)
        else:
            cursor_time = prev_end + MIN_GAP_SECS

        for j, duration in zip(range(run_start, run_end), estimates):
            start = cursor_time
            end = start + duration
            if next_start is not None:
                end = min(end, next_start - MIN_GAP_SECS)
            filled[j]["start"] = round(start, 3)
            filled[j]["end"] = round(max(start + 0.1, end), 3)
            cursor_time = filled[j]["end"] + MIN_GAP_SECS

    for seg in filled:
        seg.pop("tokens", None)
        seg.pop("matched", None)
    return filled


def transcribe_segments(audio_path: Path, pdf_steps: list) -> list:
    """
    Transcribe audio to word timestamps, then map each PDF step to the next best local audio span.
    """
    model = get_whisper()
    segs_iter, _ = model.transcribe(
        str(audio_path),
        language="en",
        vad_filter=True,
        word_timestamps=True,
    )

    whisper_words = []
    for seg in segs_iter:
        if seg.words:
            for w in seg.words:
                token = normalize_match_word(w.word.strip())
                if token:
                    whisper_words.append({"word": w.word.strip(), "token": token, "start": w.start, "end": w.end})

    if not whisper_words:
        log("  Whisper: 0 words detected")
        return []

    whisper_tokens = [word["token"] for word in whisper_words]
    raw_segments = []
    cursor = 0
    last_matched_end = 0.0
    matched = 0
    fallback = 0

    for idx, step in enumerate(pdf_steps):
        while cursor < len(whisper_words) and whisper_words[cursor]["end"] < last_matched_end - 0.05:
            cursor += 1

        target_tokens = tokenize_for_match(step)
        span = find_best_word_span(target_tokens, whisper_tokens, cursor)

        if span:
            start_idx, end_idx, score = span
            s_time = whisper_words[start_idx]["start"]
            e_time = whisper_words[end_idx - 1]["end"]
            cursor = max(cursor + 1, end_idx)
            matched += 1
            last_matched_end = e_time
            raw_segments.append({
                "text": step,
                "start": round(s_time, 3),
                "end": round(e_time, 3),
                "tokens": target_tokens,
                "matched": True,
            })
        else:
            fallback += 1
            log(f"  Weak match step {idx+1}: \"{step[:70]}\"", "WARN")
            raw_segments.append({
                "text": step,
                "start": None,
                "end": None,
                "tokens": target_tokens,
                "matched": False,
            })

    result = normalize_segment_times(fill_unmatched_segments(raw_segments))

    log(f"  Whisper + PDF: {len(result)} segments ({matched} matched, {fallback} interpolated)")
    return result


def token_substitution_cost(pdf_token: str, audio_token: str) -> float:
    """Cost for forced-aligning one PDF token to one audio token."""
    if pdf_token == audio_token:
        return 0.0
    ratio = difflib.SequenceMatcher(None, pdf_token, audio_token, autojunk=False).ratio()
    if ratio >= 0.86:
        return 0.25
    if ratio >= 0.74:
        return 0.55
    if ratio >= 0.64:
        return 0.95
    return 1.70


def build_pdf_token_stream(pdf_steps: list[str]) -> list[dict]:
    stream = []
    for step_idx, step in enumerate(pdf_steps):
        for token in tokenize_for_match(step):
            stream.append({"token": token, "step": step_idx})
    return stream


def forced_align_token_stream(pdf_tokens: list[dict], audio_tokens: list[dict]) -> list[tuple[int, int]]:
    """Global monotonic alignment. Returns [(pdf_token_index, audio_token_index), ...]."""
    n = len(pdf_tokens)
    m = len(audio_tokens)
    if n == 0 or m == 0:
        return []

    delete_cost = 1.0   # PDF token not found in audio
    insert_cost = 0.85  # extra Whisper/audio token

    prev = [j * insert_cost for j in range(m + 1)]
    parent = [bytearray(m + 1) for _ in range(n + 1)]
    for j in range(1, m + 1):
        parent[0][j] = 2
    for i in range(1, n + 1):
        parent[i][0] = 1

    for i in range(1, n + 1):
        curr = [i * delete_cost] + [0.0] * m
        pdf_token = pdf_tokens[i - 1]["token"]
        for j in range(1, m + 1):
            audio_token = audio_tokens[j - 1]["token"]
            diag = prev[j - 1] + token_substitution_cost(pdf_token, audio_token)
            up = prev[j] + delete_cost
            left = curr[j - 1] + insert_cost

            best = diag
            direction = 0
            if up < best:
                best = up
                direction = 1
            if left < best:
                best = left
                direction = 2

            curr[j] = best
            parent[i][j] = direction
        prev = curr

    pairs = []
    i, j = n, m
    while i > 0 or j > 0:
        direction = parent[i][j]
        if i > 0 and j > 0 and direction == 0:
            pdf_idx = i - 1
            audio_idx = j - 1
            cost = token_substitution_cost(pdf_tokens[pdf_idx]["token"], audio_tokens[audio_idx]["token"])
            if cost <= 0.95:
                pairs.append((pdf_idx, audio_idx))
            i -= 1
            j -= 1
        elif i > 0 and (j == 0 or direction == 1):
            i -= 1
        else:
            j -= 1

    pairs.reverse()
    return pairs


def forced_align_segments(audio_path: Path, pdf_steps: list[str]) -> list:
    """
    Forced-align PDF text to audio word timestamps.
    PDF text is authoritative; Whisper only supplies word timings.
    """
    model = get_whisper()
    segs_iter, _ = model.transcribe(
        str(audio_path),
        language="en",
        vad_filter=True,
        word_timestamps=True,
        condition_on_previous_text=False,
    )

    audio_tokens = []
    for seg in segs_iter:
        for word in list(seg.words or []):
            token = normalize_match_word(word.word.strip())
            if token:
                audio_tokens.append({
                    "token": token,
                    "word": word.word.strip(),
                    "start": word.start,
                    "end": word.end,
                })

    if not audio_tokens:
        log("  Forced align: 0 audio words detected", "WARN")
        return []

    pdf_tokens = build_pdf_token_stream(pdf_steps)
    pairs = forced_align_token_stream(pdf_tokens, audio_tokens)

    step_audio = {idx: [] for idx in range(len(pdf_steps))}
    for pdf_idx, audio_idx in pairs:
        step_idx = pdf_tokens[pdf_idx]["step"]
        step_audio[step_idx].append(audio_idx)

    raw_segments = []
    matched = 0
    weak = 0
    for step_idx, step in enumerate(pdf_steps):
        indices = step_audio[step_idx]
        tokens = tokenize_for_match(step)
        if indices:
            start = audio_tokens[min(indices)]["start"]
            end = audio_tokens[max(indices)]["end"]
            matched += 1
            raw_segments.append({
                "text": step,
                "start": round(start, 3),
                "end": round(max(start + 0.1, end), 3),
                "tokens": tokens,
                "matched": True,
            })
        else:
            weak += 1
            log(f"  Forced align weak step {step_idx+1}: \"{step[:70]}\"", "WARN")
            raw_segments.append({
                "text": step,
                "start": None,
                "end": None,
                "tokens": tokens,
                "matched": False,
            })

    result = normalize_segment_times(fill_unmatched_segments(raw_segments))
    log(f"  Forced align: {len(result)} segments ({matched} matched, {weak} interpolated)")
    return result


def apply_timing_offset(segments: list, offset_secs: float, duration: float = 0.0) -> list:
    """Shift subtitle timings. Negative values make subtitles appear earlier."""
    if abs(offset_secs) < 0.001:
        return segments

    shifted = []
    for seg in segments:
        start = max(0.0, seg["start"] + offset_secs)
        end = max(start + 0.1, seg["end"] + offset_secs)
        if duration > 0:
            end = min(end, duration)
        shifted.append({
            **seg,
            "start": round(start, 3),
            "end": round(end, 3),
        })

    log(f"  Applied timing offset: {offset_secs:+.3f}s")
    return shifted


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
            if gap < 10.0:  # Increased to merge long pauses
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


async def sync_steps_via_ui(page, segments: list, lesson_num: int, force_fill: bool = False) -> bool:
    try:
        await page.wait_for_selector("text=Reading Practice Editor", timeout=15000)
        await asyncio.sleep(1.5)
        log("  Editor open")

        step_labels = page.locator("text=STEP DETAILS")
        ui_count    = await step_labels.count()
        target      = len(segments)
        log(f"  UI steps: {ui_count}  |  Whisper segments: {target}")
        if force_fill:
            log("  Timing offset active: force updating all steps")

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
            step_match.append(False if force_fill else _step_matches(ui_vals, seg))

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

async def process_lesson(page, lesson_url: str, lesson_num: int, config: dict) -> dict:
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

    level = config.get("level", "Unknown")
    story_name = config.get("course_name", "Unknown")
    lesson_name = data.get("lesson_name", "")

    pdf_path = find_pdf_for_lesson(level, story_name, lesson_name)
    if not pdf_path or not Path(pdf_path).exists():
        log(f"  No PDF found for lesson {lesson_name}", "ERROR")
        result["status"] = "error_no_pdf"
        return result
        
    pdf_steps = extract_steps_from_pdf(pdf_path)
    log(f"  Extracted {len(pdf_steps)} steps from PDF.")

    # 5. Forced alignment: PDF text is authoritative; Whisper supplies word timings.
    try:
        segments = forced_align_segments(audio, pdf_steps)
    except Exception as exc:
        log(f"  Forced align error: {str(exc)[:100]}", "ERROR")
        result["status"] = "error_whisper"
        return result

    if not segments:
        log("  No speech detected — skip", "WARN")
        result["status"] = "skip_no_speech"
        return result

    segments = apply_timing_offset(segments, TIMING_OFFSET_SECS, duration)

    # Clamp end times to video duration
    if duration > 0:
        for seg in segments:
            seg["end"] = min(seg["end"], duration)
    segments = normalize_segment_times(segments)

    # 6. Save extracted output to text file
    safe_name = re.sub(r'[^\w\s-]', '', f"{level}_{story_name}_{lesson_name}")
    txt_file_path = WORK_DIR / f"{safe_name}_steps.txt"
    
    with open(txt_file_path, "w", encoding="utf-8") as tf:
        for i, s in enumerate(segments):
            tf.write(f"Level: {level} | Story: {story_name} | Bài: {lesson_num} | Lesson: {lesson_name} | Step: {i+1} | Time: {secs_to_time(s['start'])} - {secs_to_time(s['end'])} | Content: {s['text']}\n")
    log(f"  Saved TXT file: {txt_file_path.name}")

    result["segments"] = len(segments)

    # Log all segments
    log(f"  Final segments ({len(segments)} total):")
    for s in segments:
        log(f"    [{secs_to_time(s['start'])} -> {secs_to_time(s['end'])}]  \"{s['text'][:60]}\"")

    # Verify no overlaps
    overlap_found = False
    duplicate_found = False
    seen_starts = {}
    seen_ends = {}
    for i in range(len(segments) - 1):
        gap = segments[i + 1]["start"] - segments[i]["end"]
        if gap < 0:
            log(f"  OVERLAP step {i+1}/{i+2}: gap={gap:.3f}s", "ERROR")
            overlap_found = True
        elif gap < MIN_GAP_SECS:
            log(f"  Tight gap step {i+1}/{i+2}: {gap:.3f}s", "WARN")
    for i, seg in enumerate(segments):
        if seg["start"] in seen_starts:
            log(f"  DUPLICATE start step {seen_starts[seg['start']]+1}/{i+1}: {secs_to_time(seg['start'])}", "ERROR")
            duplicate_found = True
        if seg["end"] in seen_ends:
            log(f"  DUPLICATE end step {seen_ends[seg['end']]+1}/{i+1}: {secs_to_time(seg['end'])}", "ERROR")
            duplicate_found = True
        seen_starts[seg["start"]] = i
        seen_ends[seg["end"]] = i
    if not overlap_found:
        log("  Overlap check OK")
    if not duplicate_found:
        log("  Unique time check OK")

    # Save segments JSON
    with open(AUDIO_DIR / f"lesson_{lesson_num:02d}_segments.json", "w", encoding="utf-8") as f:
        json.dump(segments, f, indent=2, ensure_ascii=False)

    # 7. Open editor and sync
    await page.goto(lesson_url, wait_until="domcontentloaded", timeout=30000)
    await asyncio.sleep(1)
    await click_edit_step(page)
    ok = await sync_steps_via_ui(
        page,
        segments,
        lesson_num,
        force_fill=FORCE_FILL_ALL_STEPS or abs(TIMING_OFFSET_SECS) >= 0.001,
    )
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
                    result = await process_lesson(page, url, i, config)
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
