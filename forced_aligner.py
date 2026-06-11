"""
forced_aligner.py — precision timing pass on reconciled steps.

The reconciler gives each step a coarse start/end derived from whisper word
timestamps. This module refines those boundaries using voice-band RMS so the
subtitle starts the moment speech actually begins (not when whisper *thinks*
it began).

It does NOT transcribe and does NOT change which words belong to which step —
those decisions are owned by the reconciler.
"""

import wave
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from scipy.signal import butter, filtfilt

from config import RMS_FRAME_MS, RMS_SCAN_RANGE, RMS_THRESHOLD_DB_OFFSET
from utils import calculate_confidence, composite_score, robust_bounds, tokenize, normalize_advanced  # noqa: F401


MIN_STEP_SECS = 0.350


# ── RMS helpers ───────────────────────────────────────────────────────────────
def _voice_band_rms(samples: np.ndarray, sr: int = 16000) -> float:
    try:
        nyq = sr / 2
        b, a = butter(4, [300 / nyq, 3400 / nyq], btype="band")
        filtered = filtfilt(b, a, samples.astype(float))
        return float(np.sqrt(np.mean(filtered ** 2)))
    except Exception:
        return float(np.sqrt(np.mean(samples.astype(float) ** 2)))


def _read_wav_window(audio_path: Path, anchor: float, scan_range: float):
    """Returns (samples np.int16, sr, abs_start_sec) or None on failure."""
    try:
        with wave.open(str(audio_path), "rb") as wf:
            sr = wf.getframerate()
            if sr != 16000 or wf.getnchannels() != 1 or wf.getsampwidth() != 2:
                return None
            start_sec = max(0.0, anchor - scan_range)
            end_sec = anchor + scan_range
            wf.setpos(int(start_sec * sr))
            raw = wf.readframes(int((end_sec - start_sec) * sr))
            samples = np.frombuffer(raw, dtype=np.int16)
            if len(samples) < 160:
                return None
            return samples, sr, start_sec
    except Exception:
        return None


def _frame_db(samples: np.ndarray, sr: int, frame_ms: int) -> List[float]:
    frame_size = int((frame_ms / 1000.0) * sr)
    n = len(samples) // frame_size
    out = []
    for f in range(n):
        chunk = samples[f * frame_size : (f + 1) * frame_size]
        rms = max(_voice_band_rms(chunk, sr), 1.0)
        out.append(20.0 * np.log10(rms / 32768.0))
    return out


def _adaptive_speech_threshold_db(audio_path: Path, anchor: float) -> float:
    win = _read_wav_window(audio_path, anchor, RMS_SCAN_RANGE)
    if win is None:
        return -35.0
    samples, sr, _ = win
    dbs = _frame_db(samples, sr, RMS_FRAME_MS)
    if not dbs:
        return -35.0
    noise_floor = float(np.percentile(dbs, 10))
    return noise_floor + RMS_THRESHOLD_DB_OFFSET


def refine_boundary_rms(
    audio_path: Path,
    anchor: float,
    is_start: bool,
    silence_db: Optional[float] = None,
) -> float:
    """Move `anchor` to the first/last frame above the speech threshold.

    Returns the original anchor if the window is empty or contains no speech.
    """
    if silence_db is None:
        silence_db = _adaptive_speech_threshold_db(audio_path, anchor)

    win = _read_wav_window(audio_path, anchor, RMS_SCAN_RANGE)
    if win is None:
        return anchor
    samples, sr, abs_start = win
    dbs = _frame_db(samples, sr, RMS_FRAME_MS)
    if not dbs:
        return anchor
    speech_idx = [i for i, db in enumerate(dbs) if db > silence_db]
    if not speech_idx:
        return anchor
    idx = speech_idx[0] if is_start else speech_idx[-1] + 1
    refined = abs_start + (idx * RMS_FRAME_MS / 1000.0)
    return round(max(anchor - RMS_SCAN_RANGE, min(refined, anchor + RMS_SCAN_RANGE)), 3)


# ── Validation ────────────────────────────────────────────────────────────────
def validate_segments(
    segments: List[Dict[str, Any]],
    min_gap: float,
    min_step: float,
    audio_duration: Optional[float] = None,
) -> List[Dict[str, Any]]:
    """Enforce non-overlapping, minimum duration, minimum gap, and stay within audio duration bounds."""
    valid: List[Dict[str, Any]] = []
    for s in segments:
        text = (s.get("text") or "").strip()
        if not text:
            continue
        s = dict(s)
        s["text"] = text
        s["start"] = max(0.0, float(s["start"]))
        s["end"] = max(s["start"] + min_step, float(s["end"]))
        valid.append(s)

    if not valid:
        return []

    valid.sort(key=lambda x: x["start"])

    # Forward pass: resolve overlaps by shifting forward
    for i in range(len(valid) - 1):
        cur, nxt = valid[i], valid[i + 1]
        gap = nxt["start"] - cur["end"]
        if gap < min_gap:
            nxt["start"] = round(cur["end"] + min_gap, 3)
            if nxt["end"] < nxt["start"] + min_step:
                nxt["end"] = round(nxt["start"] + min_step, 3)

    # If audio_duration is provided, check if any segments go beyond it and push back if necessary
    if audio_duration and audio_duration > 0:
        if valid[-1]["end"] > audio_duration:
            valid[-1]["end"] = round(audio_duration, 3)
            valid[-1]["start"] = round(max(0.0, valid[-1]["end"] - min_step), 3)
            
            # Backward pass: resolve overlaps by shifting backward
            for i in range(len(valid) - 2, -1, -1):
                cur, nxt = valid[i], valid[i + 1]
                gap = nxt["start"] - cur["end"]
                if gap < min_gap:
                    cur["end"] = round(nxt["start"] - min_gap, 3)
                    cur["start"] = round(max(0.0, cur["end"] - min_step), 3)
                    # If start becomes 0.0, ensure we still preserve a minimal positive duration
                    if cur["start"] == 0.0 and cur["end"] < min_step:
                        cur["end"] = round(max(0.01, cur["end"]), 3)

    # Final sanity checks and clamps
    for i in range(len(valid) - 1):
        cur, nxt = valid[i], valid[i + 1]
        if nxt["start"] < cur["end"] + min_gap:
            nxt["start"] = round(cur["end"] + min_gap, 3)
        if nxt["end"] < nxt["start"] + min_step:
            nxt["end"] = round(nxt["start"] + min_step, 3)

    if audio_duration and audio_duration > 0:
        for s in valid:
            if s["end"] > audio_duration:
                s["end"] = round(audio_duration, 3)
                if s["start"] >= s["end"]:
                    s["start"] = round(max(0.0, s["end"] - min_step), 3)
    return valid


# ── Word-level DP alignment ───────────────────────────────────────────────────
def align_words_dp(pdf_tokens: List[str], w_tokens: List[str]) -> List[int]:
    """Returns a list of length len(pdf_tokens) containing the index of the matched
    word in w_tokens, or -1 if unmatched."""
    n, m = len(pdf_tokens), len(w_tokens)
    if n == 0 or m == 0:
        return [-1] * n

    # dp[i][j] = min cost to align pdf_tokens[:i] with w_tokens[:j]
    dp = [[0.0] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        dp[i][0] = i * 1.0
    for j in range(1, m + 1):
        dp[0][j] = 0.0  # Free deletions at the start of w_tokens (semi-global)

    for i in range(1, n + 1):
        pt = pdf_tokens[i - 1]
        for j in range(1, m + 1):
            wt = w_tokens[j - 1]
            sub_cost = 0.0 if pt == wt else (0.5 if (pt in wt or wt in pt) else 1.2)
            dp[i][j] = min(
                dp[i - 1][j] + 1.0,          # delete PDF token
                dp[i][j - 1] + 1.0,          # delete Whisper token
                dp[i - 1][j - 1] + sub_cost  # substitution
            )

    # Find the best ending position in w_tokens for semi-global alignment
    best_j = m
    min_cost = dp[n][m]
    for j in range(m + 1):
        if dp[n][j] < min_cost:
            min_cost = dp[n][j]
            best_j = j

    # Traceback
    matches = [-1] * n
    i, j = n, best_j
    while i > 0 and j > 0:
        pt = pdf_tokens[i - 1]
        wt = w_tokens[j - 1]
        sub_cost = 0.0 if pt == wt else (0.5 if (pt in wt or wt in pt) else 1.2)

        cost_del_pdf = dp[i - 1][j] + 1.0
        cost_del_whisper = dp[i][j - 1] + 1.0
        cost_sub = dp[i - 1][j - 1] + sub_cost

        if abs(dp[i][j] - cost_sub) < 1e-5:
            if sub_cost < 1.0: # matched or similar
                matches[i - 1] = j - 1
            i, j = i - 1, j - 1
        elif abs(dp[i][j] - cost_del_pdf) < 1e-5:
            i -= 1
        else:
            j -= 1
    return matches


def prune_boundary_outliers(matched_indices: List[int], words: List[Dict[str, Any]], max_gap: float = 1.5) -> List[int]:
    if len(matched_indices) <= 1:
        return matched_indices
    matched_indices = sorted(matched_indices)
    # Prune from the start
    while len(matched_indices) > 1:
        idx_first = matched_indices[0]
        idx_second = matched_indices[1]
        gap = words[idx_second]["start"] - words[idx_first]["end"]
        if gap > max_gap:
            matched_indices.pop(0)
        else:
            break
    # Prune from the end
    while len(matched_indices) > 1:
        idx_last = matched_indices[-1]
        idx_prev = matched_indices[-2]
        gap = words[idx_last]["start"] - words[idx_prev]["end"]
        if gap > max_gap:
            matched_indices.pop()
        else:
            break
    return matched_indices


def refine_step_timing_with_words(pdf_text: str, words: List[Dict[str, Any]]) -> Tuple[float, float]:
    if not words:
        return 0.0, 0.0
    pdf_tokens = tokenize(pdf_text)
    if not pdf_tokens:
        return words[0]["start"], words[-1]["end"]

    w_tokens = [normalize_advanced(w["word"]) for w in words]
    matches = align_words_dp(pdf_tokens, w_tokens)

    matched_indices = [idx for idx in matches if idx != -1]
    if matched_indices:
        matched_indices = prune_boundary_outliers(matched_indices, words)
        start_idx = min(matched_indices)
        end_idx = max(matched_indices)
        return words[start_idx]["start"], words[end_idx]["end"]

    return words[0]["start"], words[-1]["end"]


# ── Main entry ────────────────────────────────────────────────────────────────
def refine_segments(
    audio_path: Path,
    reconciled_steps: List[Dict[str, Any]],
    whisper_words: Optional[List[Dict[str, Any]]] = None,
    profile: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    audio_path = Path(audio_path)
    profile = profile or {}
    min_gap = profile.get("min_gap", 0.10)
    min_step = profile.get("min_step_duration", MIN_STEP_SECS)
    rms_enabled = profile.get("rms_refine", True)

    if not reconciled_steps:
        return []

    from typing import Tuple

    segments: List[Dict[str, Any]] = []
    for idx, step in enumerate(reconciled_steps):
        text = step.get("text", "")
        s_raw = float(step["start"])
        e_raw = float(step["end"])

        # Refine raw boundaries based on matched words first
        if step.get("matched_words"):
            try:
                s_w, e_w = refine_step_timing_with_words(text, step["matched_words"])
                if s_w > 0 or e_w > 0:
                    s_raw, e_raw = s_w, e_w
            except Exception:
                pass

        timing_conf = float(step.get("timing_confidence", 0.8))

        s_ref, e_ref = s_raw, e_raw
        if rms_enabled and step.get("matched_words"):
            try:
                prev_end = segments[-1]["end"] if segments else 0.0
                max_backward_s = min(0.55, max(0.0, s_raw - (prev_end + min_gap)))

                next_start = float(reconciled_steps[idx + 1]["start"]) if idx + 1 < len(reconciled_steps) else float('inf')
                max_forward_e = min(0.55, max(0.0, next_start - min_gap - e_raw))

                s_try = refine_boundary_rms(audio_path, s_raw, is_start=True)
                e_try = refine_boundary_rms(audio_path, e_raw, is_start=False)

                # Check and clamp the shifts
                if s_try < s_raw:
                    s_ref = max(s_try, s_raw - max_backward_s)
                else:
                    s_ref = min(s_try, s_raw + 0.55)

                if e_try > e_raw:
                    e_ref = min(e_try, e_raw + max_forward_e)
                else:
                    e_ref = max(e_try, e_raw - 0.55)

                if e_ref - s_ref < min_step:
                    s_ref, e_ref = s_raw, e_raw
            except Exception:
                pass

        seg = {
            "text": text,
            "start": round(s_ref, 3),
            "end": round(e_ref, 3),
            "start_raw": round(s_raw, 3),
            "end_raw": round(e_raw, 3),
            "timing_confidence": timing_conf,
            "source": step.get("source", "pdf"),
        }
        seg.update(calculate_confidence(
            step.get("content_confidence", 1.0),
            timing_conf,
            step.get("coverage_confidence", 1.0),
        ))
        segments.append(seg)

    # Get audio duration using wave
    duration = 0.0
    try:
        with wave.open(str(audio_path), "rb") as wf:
            duration = wf.getnframes() / wf.getframerate()
    except Exception:
        pass

    segments = validate_segments(segments, min_gap, min_step, audio_duration=duration)

    # Double-verify: re-score content against whisper words inside the refined
    # window. This catches cases where RMS shifted us into the wrong utterance.
    if whisper_words:
        for seg in segments:
            slice_words = [
                w["word"] for w in whisper_words
                if w["start"] >= seg["start"] - 0.05 and w["end"] <= seg["end"] + 0.05
            ]
            transcript = " ".join(slice_words)
            if transcript:
                content_sim = composite_score(transcript, seg["text"])
                seg["content_confidence"] = round(float(content_sim), 3)
                seg.update(calculate_confidence(
                    content_sim,
                    seg["timing_confidence"],
                    seg.get("coverage_confidence", content_sim),
                ))

    print(f"[forced_aligner] refined {len(segments)} segments")
    return segments


# ── Backward-compat shim ──────────────────────────────────────────────────────
def align_segments(
    audio_path: Path,
    pdf_steps: list,
    whisper_words: list = None,
    cfg: dict = None,
) -> list:
    audio_path = Path(audio_path)
    cfg = cfg or {}
    if pdf_steps and isinstance(pdf_steps[0], dict):
        return refine_segments(audio_path, pdf_steps, whisper_words, cfg)
    raise RuntimeError(
        "align_segments requires reconciled step dicts. "
        "Call reconciler.reconcile() first."
    )
