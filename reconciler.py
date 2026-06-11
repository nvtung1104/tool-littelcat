"""
reconciler.py — global subtitle reconciliation via DP alignment.

Pipeline per lesson:
  1. WhisperX transcribe (once) → word-level timestamps via wav2vec2 alignment.
  2. Group whisper words into "utterances" by pause length.
  3. Needleman-Wunsch DP between PDF sentences (N) and utterances (M).
     The DP allows:
       - match(i, j)        : PDF[i] ↔ Utterance[j]
       - merge_utt(i, j..k) : PDF[i] ↔ concat(utterances j..k) — one PDF
                              sentence spans several pauses
       - split_utt(i..k, j) : concat(PDF i..k) ↔ Utterance[j] — one utterance
                              covers several PDF sentences
       - skip_pdf(i)        : PDF[i] is in the book but never read aloud
                              (e.g. phonics title cards)
       - skip_utt(j)        : utterance is read aloud but not in the PDF
                              (recovery — surfaced as a "recovered" step)
  4. Build steps in reading order. PDF that was skipped → timing interpolated
     from neighbors. Skipped utterances → "recovered" steps inserted in time.

Key design choice: DP is GLOBALLY OPTIMAL. A single missing word in one
utterance no longer cascades into wrong matches for every later sentence.
"""

import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from config import (
    COMPUTE_TYPE,
    DEVICE,
    LANGUAGE,
    UTTERANCE_PAUSE_GAP,
    WHISPERX_MODEL,
    get_profile,
)
from utils import calculate_confidence, composite_score, tokenize, normalize_advanced


# ── Model cache (process-lifetime) ────────────────────────────────────────────
_whisperx_models: Dict[str, Any] = {}
_align_model = None
_align_metadata = None


def _profile_to_asr_options(profile: Dict[str, Any]) -> Dict[str, Any]:
    temps = profile.get("temperature", [0.0, 0.2])
    if not isinstance(temps, list):
        temps = [temps]
    return {
        "beam_size": profile.get("beam_size", 5),
        "best_of": profile.get("best_of", 5),
        "temperatures": temps,
        "condition_on_previous_text": profile.get("condition_on_previous_text", False),
    }


def _get_whisperx_model(profile_name: str = "balanced"):
    if profile_name in _whisperx_models:
        return _whisperx_models[profile_name]
    import whisperx
    profile = get_profile(profile_name)
    asr_options = _profile_to_asr_options(profile)
    
    # Extract VAD options from profile if specified, otherwise default to standard pyannote values
    vad_onset = profile.get("vad_onset", 0.50)
    vad_offset = profile.get("vad_offset", 0.363)
    vad_options = {
        "vad_onset": vad_onset,
        "vad_offset": vad_offset
    }
    
    print(f"[reconciler] Loading WhisperX '{WHISPERX_MODEL}' ({profile_name}, beam={asr_options['beam_size']})...")
    t0 = time.time()
    _whisperx_models[profile_name] = whisperx.load_model(
        WHISPERX_MODEL, DEVICE,
        compute_type=COMPUTE_TYPE, language=LANGUAGE,
        asr_options=asr_options,
        vad_options=vad_options,
    )
    print(f"[reconciler]   ready ({time.time()-t0:.1f}s)")
    return _whisperx_models[profile_name]


def _get_align_model():
    global _align_model, _align_metadata
    if _align_model is None:
        import whisperx
        print("[reconciler] Loading alignment model (wav2vec2)...")
        t0 = time.time()
        _align_model, _align_metadata = whisperx.load_align_model(
            language_code=LANGUAGE, device=DEVICE
        )
        print(f"[reconciler]   ready ({time.time()-t0:.1f}s)")
    return _align_model, _align_metadata


def preload_models(profile_name: str = "balanced") -> None:
    _get_whisperx_model(profile_name)
    _get_align_model()


# ── 1. Transcription ──────────────────────────────────────────────────────────
def transcribe_audio(audio_path: Path, profile: Dict[str, Any], profile_name: str = "balanced") -> List[Dict[str, Any]]:
    """Returns a flat list of word dicts: {word, start, end, score}."""
    import whisperx

    print(f"[reconciler] Transcribe: {audio_path.name}")
    t0 = time.time()
    audio = whisperx.load_audio(str(audio_path))
    print(f"[reconciler]   audio {len(audio)/16000:.1f}s")

    model = _get_whisperx_model(profile_name)
    result = model.transcribe(
        audio,
        batch_size=profile.get("batch_size", 4),
        language=LANGUAGE,
        print_progress=False,
    )
    if not result.get("segments"):
        print("[reconciler]   no speech detected")
        return []

    align_model, align_metadata = _get_align_model()
    aligned = whisperx.align(
        result["segments"], align_model, align_metadata,
        audio, DEVICE, return_char_alignments=False,
    )

    words: List[Dict[str, Any]] = []
    for seg in aligned.get("segments", []):
        for w in seg.get("words", []):
            txt = (w.get("word") or "").strip()
            s, e = w.get("start"), w.get("end")
            if txt and s is not None and e is not None and e > s:
                words.append({
                    "word": txt,
                    "start": float(s),
                    "end": float(e),
                    "score": float(w.get("score") or 0.9),
                })
    print(f"[reconciler]   {len(words)} words ({time.time()-t0:.1f}s)")
    return words


# ── 2. Group words into utterances ────────────────────────────────────────────
def group_utterances(words: List[Dict[str, Any]], pause_gap: float = UTTERANCE_PAUSE_GAP) -> List[Dict[str, Any]]:
    """Group consecutive words separated by < pause_gap into one utterance."""
    if not words:
        return []
    groups: List[List[Dict[str, Any]]] = [[words[0]]]
    for w in words[1:]:
        if w["start"] - groups[-1][-1]["end"] > pause_gap:
            groups.append([w])
        else:
            groups[-1].append(w)
    utterances = []
    for g in groups:
        text = " ".join(w["word"] for w in g)
        utterances.append({
            "text": text,
            "tokens": tokenize(text),
            "words": g,
            "start": g[0]["start"],
            "end": g[-1]["end"],
            "avg_score": float(np.mean([w["score"] for w in g])),
        })
    return utterances


# ── 3. Needleman-Wunsch DP ────────────────────────────────────────────────────
# DP states:
#   M  = match (i, j)
#   MM = merge: PDF[i] absorbed utterance[j-1] AND utterance[j]
#   SP = skip PDF[i]
#   SU = skip utterance[j]
#   SS = split: utterance[j] absorbed PDF[i-1] AND PDF[i]
OP_MATCH = "M"
OP_MERGE_UTT = "MM"
OP_SKIP_PDF = "SP"
OP_SKIP_UTT = "SU"
OP_SPLIT_PDF = "SS"


def _match_cost(pdf_text: str, utt: Dict[str, Any], match_threshold: float) -> float:
    """Lower = better. Range [0, 1]. Below match_threshold means "not a match"."""
    sim = composite_score(pdf_text, utt["text"])
    # Enforce strict match threshold. Do not allow matches below threshold.
    if sim < match_threshold:
        return float('inf')
    return 1.0 - sim


def _dp_align(
    pdf_sentences: List[str],
    utterances: List[Dict[str, Any]],
    profile: Dict[str, Any],
) -> List[Tuple[str, int, int]]:
    """Returns a list of (op, pdf_idx_or_-1, utt_idx_or_-1) in source order."""
    N = len(pdf_sentences)
    M = len(utterances)
    skip_pdf_cost = profile.get("skip_pdf_cost", 0.55)
    skip_utt_cost = profile.get("skip_utterance_cost", 0.55)
    merge_bonus = profile.get("merge_bonus", 0.05)
    split_bonus = profile.get("split_bonus", 0.05)
    match_threshold = profile.get("match_threshold", 0.35)

    INF = float("inf")
    # dp[i][j] = min cost aligning PDF[..i-1] with utterances[..j-1]
    dp = [[INF] * (M + 1) for _ in range(N + 1)]
    bp: List[List[Optional[Tuple[str, int, int]]]] = [[None] * (M + 1) for _ in range(N + 1)]
    dp[0][0] = 0.0
    for i in range(1, N + 1):
        dp[i][0] = dp[i - 1][0] + skip_pdf_cost
        bp[i][0] = (OP_SKIP_PDF, i - 1, -1)
    for j in range(1, M + 1):
        dp[0][j] = dp[0][j - 1] + skip_utt_cost
        bp[0][j] = (OP_SKIP_UTT, -1, j - 1)

    # Pre-compute match cost
    match_cache: Dict[Tuple[int, int], float] = {}
    def match(i: int, j: int) -> float:
        key = (i, j)
        if key not in match_cache:
            match_cache[key] = _match_cost(pdf_sentences[i], utterances[j], match_threshold)
        return match_cache[key]

    for i in range(1, N + 1):
        for j in range(1, M + 1):
            best = INF
            best_op: Optional[Tuple[str, int, int]] = None

            # 1) match PDF[i-1] ↔ Utt[j-1]
            c = dp[i - 1][j - 1] + match(i - 1, j - 1)
            if c < best:
                best, best_op = c, (OP_MATCH, i - 1, j - 1)

            # 2) merge: PDF[i-1] absorbs Utt[j-2..j-1].
            # Penalty grows with the gap between the two utterances — a long
            # pause means they are probably different reads (e.g. phonics
            # title intro then story), so we should prefer skip+match instead.
            if j >= 2:
                gap = utterances[j - 1]["start"] - utterances[j - 2]["end"]
                gap_pen = max(0.0, (gap - 0.6) * 0.30)  # 0 below 0.6s, +0.06/s above
                merged = utterances[j - 2]["text"] + " " + utterances[j - 1]["text"]
                sim = composite_score(pdf_sentences[i - 1], merged)
                merge_cost = (1.0 - sim) + merge_bonus + gap_pen
                c = dp[i - 1][j - 2] + merge_cost
                if c < best:
                    best, best_op = c, (OP_MERGE_UTT, i - 1, j - 1)

            # 3) split: Utt[j-1] absorbs PDF[i-2..i-1]
            if i >= 2:
                merged = pdf_sentences[i - 2] + " " + pdf_sentences[i - 1]
                sim = composite_score(merged, utterances[j - 1]["text"])
                split_cost = (1.0 - sim) + split_bonus
                c = dp[i - 2][j - 1] + split_cost
                if c < best:
                    best, best_op = c, (OP_SPLIT_PDF, i - 1, j - 1)

            # 4) skip PDF[i-1]
            c = dp[i - 1][j] + skip_pdf_cost
            if c < best:
                best, best_op = c, (OP_SKIP_PDF, i - 1, -1)

            # 5) skip Utt[j-1]
            c = dp[i][j - 1] + skip_utt_cost
            if c < best:
                best, best_op = c, (OP_SKIP_UTT, -1, j - 1)

            dp[i][j] = best
            bp[i][j] = best_op

    # Trace back
    ops: List[Tuple[str, int, int]] = []
    i, j = N, M
    while i > 0 or j > 0:
        op = bp[i][j]
        if op is None:
            break
        ops.append(op)
        kind = op[0]
        if kind == OP_MATCH:
            i, j = i - 1, j - 1
        elif kind == OP_MERGE_UTT:
            i, j = i - 1, j - 2
        elif kind == OP_SPLIT_PDF:
            i, j = i - 2, j - 1
        elif kind == OP_SKIP_PDF:
            i = i - 1
        elif kind == OP_SKIP_UTT:
            j = j - 1
        else:
            break
    ops.reverse()
    return ops


# ── 4. Build final steps from DP ops ──────────────────────────────────────────
def _step_from_match(pdf_text: str, utt: Dict[str, Any], pdf_idx: int) -> Dict[str, Any]:
    sim = composite_score(pdf_text, utt["text"])
    coverage = min(1.0, len(utt["tokens"]) / max(1, len(tokenize(pdf_text))))
    conf = calculate_confidence(sim, utt["avg_score"], coverage)
    return {
        "text": pdf_text,
        "start": round(utt["start"], 3),
        "end": round(utt["end"], 3),
        "matched_words": utt["words"],
        "source": "pdf",
        "pdf_idx": pdf_idx,
        "content_confidence": conf["content_confidence"],
        "timing_confidence": conf["timing_confidence"],
        "coverage_confidence": conf["coverage_confidence"],
        "overall_confidence": conf["overall_confidence"],
    }


def _step_from_merged_utts(pdf_text: str, utt_a: Dict[str, Any], utt_b: Dict[str, Any], pdf_idx: int) -> Dict[str, Any]:
    text_combined = utt_a["text"] + " " + utt_b["text"]
    sim = composite_score(pdf_text, text_combined)
    words = utt_a["words"] + utt_b["words"]
    avg_score = float(np.mean([w["score"] for w in words]))
    coverage = min(1.0, (len(utt_a["tokens"]) + len(utt_b["tokens"])) / max(1, len(tokenize(pdf_text))))
    conf = calculate_confidence(sim, avg_score, coverage)
    return {
        "text": pdf_text,
        "start": round(utt_a["start"], 3),
        "end": round(utt_b["end"], 3),
        "matched_words": words,
        "source": "pdf",
        "pdf_idx": pdf_idx,
        "content_confidence": conf["content_confidence"],
        "timing_confidence": conf["timing_confidence"],
        "coverage_confidence": conf["coverage_confidence"],
        "overall_confidence": conf["overall_confidence"],
    }


def _split_utt_into_two_steps(pdf_a: str, pdf_b: str, utt: Dict[str, Any], idx_a: int, idx_b: int) -> List[Dict[str, Any]]:
    """One utterance covers two PDF sentences — split words by semantically aligning them."""
    tokens_a = tokenize(pdf_a)
    tokens_b = tokenize(pdf_b)
    combined_pdf_tokens = tokens_a + tokens_b
    
    w_tokens = [normalize_advanced(w["word"]) for w in utt["words"]]
    
    try:
        from forced_aligner import align_words_dp
        matches = align_words_dp(combined_pdf_tokens, w_tokens)
        
        matches_a = [idx for idx in matches[:len(tokens_a)] if idx != -1]
        matches_b = [idx for idx in matches[len(tokens_a):] if idx != -1]
        
        if matches_a and matches_b:
            end_a = max(matches_a)
            start_b = min(matches_b)
            if start_b > end_a:
                cut = start_b
            else:
                cut = end_a + 1
        elif matches_a:
            cut = max(matches_a) + 1
        elif matches_b:
            cut = min(matches_b)
        else:
            # Fallback to proportional
            total = max(1, len(tokens_a) + len(tokens_b))
            cut = max(1, min(len(utt["words"]) - 1, round(len(utt["words"]) * len(tokens_a) / total)))
    except Exception:
        # Fallback to proportional
        total = max(1, len(tokens_a) + len(tokens_b))
        cut = max(1, min(len(utt["words"]) - 1, round(len(utt["words"]) * len(tokens_a) / total)))
        
    cut = max(1, min(len(utt["words"]) - 1, cut))
    words_a = utt["words"][:cut]
    words_b = utt["words"][cut:]

    def make(text: str, words: List[Dict[str, Any]], pdf_idx: int) -> Dict[str, Any]:
        if not words:
            # placeholder — timing will be filled by neighbor interpolation later
            return {
                "text": text, "start": None, "end": None,
                "matched_words": [], "source": "pdf", "pdf_idx": pdf_idx,
                "content_confidence": 0.0, "timing_confidence": 0.0,
                "coverage_confidence": 0.0, "overall_confidence": 0.0,
            }
        sim = composite_score(text, " ".join(w["word"] for w in words))
        avg_score = float(np.mean([w["score"] for w in words]))
        coverage = min(1.0, len(words) / max(1, len(tokenize(text))))
        conf = calculate_confidence(sim, avg_score, coverage)
        return {
            "text": text,
            "start": round(words[0]["start"], 3),
            "end": round(words[-1]["end"], 3),
            "matched_words": words,
            "source": "pdf", "pdf_idx": pdf_idx,
            "content_confidence": conf["content_confidence"],
            "timing_confidence": conf["timing_confidence"],
            "coverage_confidence": conf["coverage_confidence"],
            "overall_confidence": conf["overall_confidence"],
        }

    return [make(pdf_a, words_a, idx_a), make(pdf_b, words_b, idx_b)]


def _step_from_skipped_utt(utt: Dict[str, Any]) -> Dict[str, Any]:
    """Utterance not in the PDF — keep as a recovered step if it looks like real speech."""
    return {
        "text": utt["text"],
        "start": round(utt["start"], 3),
        "end": round(utt["end"], 3),
        "matched_words": utt["words"],
        "source": "recovered",
        "pdf_idx": None,
        "content_confidence": 0.85,
        "timing_confidence": utt["avg_score"],
        "coverage_confidence": 1.0,
        "overall_confidence": round(0.7 * 0.85 + 0.3 * utt["avg_score"], 3),
    }


def _step_from_skipped_pdf(pdf_text: str, pdf_idx: int) -> Dict[str, Any]:
    """PDF sentence with no audio — placeholder, timing will be interpolated."""
    return {
        "text": pdf_text,
        "start": None,
        "end": None,
        "matched_words": [],
        "source": "pdf",
        "pdf_idx": pdf_idx,
        "content_confidence": 0.0,
        "timing_confidence": 0.0,
        "coverage_confidence": 0.0,
        "overall_confidence": 0.0,
    }


def _is_meaningful_recovery(text: str, pdf_sentences: Optional[List[str]] = None, avg_score: float = 1.0) -> bool:
    """Drop short/garbage utterances but keep meaningful spoken text.
    Do not reject utterances similar to PDF sentences so that duplicate reads are preserved."""
    toks = tokenize(text)
    if not toks:
        return False
    if len(toks) < 2:
        # Allow confident single-word exclamations (e.g. "No!", "Oops!") but filter low-conf noise
        if avg_score < 0.82:
            return False
    HALLUCINATIONS = {"thanks for watching", "thank you", "please subscribe", "subscribe"}
    low = text.lower()
    if any(h in low for h in HALLUCINATIONS):
        return False
    return True


def _resolve_out_of_order_matches(steps: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    # Find unmatched PDFs and recovered steps
    # Treating low confidence matches (content_confidence < 0.25) as unmatched to recover them properly
    unmatched_pdfs = [
        s for s in steps 
        if s["source"] == "pdf" and (not s.get("matched_words") or s.get("content_confidence", 1.0) < 0.25)
    ]
    recovered_steps = [s for s in steps if s["source"] == "recovered"]

    if not unmatched_pdfs or not recovered_steps:
        return steps

    resolved_recovered = set()
    resolved_pdfs = set()

    for r in recovered_steps:
        # We try to match r against a contiguous subsequence of unmatched_pdfs
        # Search length from 1 to 3
        best_match = None
        best_len = 0
        best_sim = 0.0

        for seq_len in (1, 2, 3):
            for i in range(len(unmatched_pdfs) - seq_len + 1):
                seq = unmatched_pdfs[i : i + seq_len]
                if any(id(p) in resolved_pdfs for p in seq):
                    continue

                combined_text = " ".join(p["text"] for p in seq)
                sim = composite_score(combined_text, r["text"])

                if sim >= 0.65 and sim > best_sim:
                    best_sim = sim
                    best_match = (seq, i)
                    best_len = seq_len

        if best_match:
            seq, start_idx = best_match
            resolved_recovered.add(id(r))
            for p in seq:
                resolved_pdfs.add(id(p))

            # Align words of r to the combined text of the sequence
            from utils import tokenize, normalize_advanced
            w_tokens = [normalize_advanced(w["word"]) for w in r["matched_words"]]

            pdf_token_counts = []
            combined_pdf_tokens = []
            for p in seq:
                tokens = tokenize(p["text"])
                pdf_token_counts.append(len(tokens))
                combined_pdf_tokens.extend(tokens)

            from forced_aligner import align_words_dp
            matches = align_words_dp(combined_pdf_tokens, w_tokens)

            # Distribute words of r to each p in seq
            token_offset = 0
            for p_idx, p in enumerate(seq):
                num_tokens = pdf_token_counts[p_idx]
                p_matches = matches[token_offset : token_offset + num_tokens]
                token_offset += num_tokens

                matched_w_indices = [idx for idx in p_matches if idx != -1]
                if matched_w_indices:
                    w_start_idx = min(matched_w_indices)
                    w_end_idx = max(matched_w_indices)
                    p["matched_words"] = r["matched_words"][w_start_idx : w_end_idx + 1]
                    p["start"] = round(p["matched_words"][0]["start"], 3)
                    p["end"] = round(p["matched_words"][-1]["end"], 3)
                else:
                    # Fallback to proportional split of r's duration
                    share = 1.0 / len(seq)
                    duration = r["end"] - r["start"]
                    p_start = r["start"] + p_idx * share * duration
                    p_end = p_start + share * duration
                    p["start"] = round(p_start, 3)
                    p["end"] = round(p_end, 3)
                    p["matched_words"] = r["matched_words"]

                # Update confidence scores for p
                sim_p = composite_score(p["text"], " ".join(w["word"] for w in p["matched_words"]))
                coverage_p = min(1.0, len(p["matched_words"]) / max(1, num_tokens))
                conf = calculate_confidence(sim_p, r["timing_confidence"], coverage_p)
                p.update(conf)

    # Filter out resolved recovered steps
    filtered_steps = [s for s in steps if id(s) not in resolved_recovered]
    return filtered_steps


def _interpolate_missing_timings(steps: List[Dict[str, Any]], audio_duration: float, profile: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Fill start/end for steps where timing is None (PDF skips with no neighbor info)."""
    min_step = profile.get("min_step_duration", 0.35)
    min_gap = profile.get("min_gap", 0.10)
    n = len(steps)

    # Forward pass: each None step → place after previous step's end
    for i, s in enumerate(steps):
        if s["start"] is not None:
            continue
        # find next step with timing
        next_start = audio_duration if audio_duration > 0 else None
        for k in range(i + 1, n):
            if steps[k]["start"] is not None:
                next_start = steps[k]["start"]
                break

        prev_end = 0.0
        for k in range(i - 1, -1, -1):
            if steps[k]["end"] is not None:
                prev_end = steps[k]["end"]
                break

        # how many consecutive None steps starting at i?
        run = 1
        for k in range(i + 1, n):
            if steps[k]["start"] is None:
                run += 1
            else:
                break

        if next_start is None or next_start <= prev_end:
            # tail with no next anchor → space them out by min_step+min_gap
            slot_start = prev_end + min_gap
            steps[i]["start"] = round(slot_start, 3)
            steps[i]["end"] = round(slot_start + min_step, 3)
        else:
            available = next_start - prev_end - min_gap * (run + 1)
            slot = max(min_step, available / run)
            slot_start = prev_end + min_gap
            steps[i]["start"] = round(slot_start, 3)
            steps[i]["end"] = round(slot_start + slot, 3)
    return steps


def _enforce_monotonic(steps: List[Dict[str, Any]], min_gap: float, min_step: float) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for s in steps:
        s = dict(s)
        if out:
            prev_end = out[-1]["end"]
            if s["start"] < prev_end + min_gap:
                s["start"] = round(prev_end + min_gap, 3)
        if s["end"] - s["start"] < min_step:
            s["end"] = round(s["start"] + min_step, 3)
        out.append(s)
    return out


# ── 5. Orchestration ──────────────────────────────────────────────────────────
def reconcile(
    audio_path: Path,
    pdf_sentences: List[str],
    profile_name: str = "balanced",
) -> Tuple[List[Dict[str, Any]], Dict[str, Any], List[Dict[str, Any]]]:
    """Returns (final_steps, report, whisper_words)."""
    audio_path = Path(audio_path)
    profile = get_profile(profile_name)
    print(f"\n[reconciler] === {audio_path.name} ===  profile={profile_name}  pdf={len(pdf_sentences)}")

    whisper_words = transcribe_audio(audio_path, profile, profile_name)
    utterances = group_utterances(whisper_words)
    print(f"[reconciler]   {len(utterances)} utterances")

    # Compute audio duration from words (fallback)
    audio_duration = whisper_words[-1]["end"] if whisper_words else 0.0

    # Edge cases
    if not pdf_sentences and not whisper_words:
        return [], {"status": "empty", "pdf_count": 0, "final_count": 0, "kept": 0, "added": 0, "removed": 0, "swapped": 0}, []

    if not pdf_sentences:
        # audio-only mode
        steps = [_step_from_skipped_utt(u) for u in utterances if _is_meaningful_recovery(u["text"], avg_score=u["avg_score"])]
        steps = _enforce_monotonic(steps, profile["min_gap"], profile["min_step_duration"])
        return steps, {
            "status": "audio_only",
            "pdf_count": 0, "final_count": len(steps),
            "kept": 0, "added": len(steps), "removed": 0, "swapped": 0,
            "recovered_from_audio": [s["text"] for s in steps],
        }, whisper_words

    if not whisper_words:
        # no audio: emit placeholder steps, ~3s each
        steps = []
        for i, t in enumerate(pdf_sentences):
            steps.append({
                "text": t,
                "start": round(i * 3.0, 3),
                "end": round((i + 1) * 3.0 - 0.5, 3),
                "matched_words": [], "source": "pdf", "pdf_idx": i,
                "content_confidence": 0.0, "timing_confidence": 0.0,
                "coverage_confidence": 0.0, "overall_confidence": 0.0,
            })
        return steps, {"status": "no_speech", "pdf_count": len(pdf_sentences), "final_count": len(steps),
                       "kept": len(steps), "added": 0, "removed": 0, "swapped": 0}, []

    # Full DP
    ops = _dp_align(pdf_sentences, utterances, profile)

    steps: List[Dict[str, Any]] = []
    for op, i, j in ops:
        if op == OP_MATCH:
            steps.append(_step_from_match(pdf_sentences[i], utterances[j], i))
        elif op == OP_MERGE_UTT:
            # j is the second utterance index, j-1 is first
            a, b = utterances[j - 1], utterances[j]
            steps.append(_step_from_merged_utts(pdf_sentences[i], a, b, i))
        elif op == OP_SPLIT_PDF:
            # i is second pdf, i-1 is first; j is the single utterance
            steps.extend(_split_utt_into_two_steps(
                pdf_sentences[i - 1], pdf_sentences[i], utterances[j], i - 1, i
            ))
        elif op == OP_SKIP_PDF:
            steps.append(_step_from_skipped_pdf(pdf_sentences[i], i))
        elif op == OP_SKIP_UTT:
            if _is_meaningful_recovery(utterances[j]["text"], pdf_sentences, avg_score=utterances[j]["avg_score"]):
                steps.append(_step_from_skipped_utt(utterances[j]))

    # Resolve out-of-order matches before interpolation
    steps = _resolve_out_of_order_matches(steps)

    # Sort: matched / recovered steps go in time order; skipped-PDF in
    # reading order between neighbors. The DP already returns them in source
    # order which matches reading order, so we only need to fill missing times.
    steps = _interpolate_missing_timings(steps, audio_duration, profile)
    steps = sorted(steps, key=lambda s: (s["start"] if s["start"] is not None else 0.0))
    steps = _enforce_monotonic(steps, profile["min_gap"], profile["min_step_duration"])

    kept = sum(1 for s in steps if s["source"] == "pdf" and s["matched_words"])
    skipped_pdf = sum(1 for s in steps if s["source"] == "pdf" and not s["matched_words"])
    recovered = sum(1 for s in steps if s["source"] == "recovered")
    report = {
        "status": "success",
        "profile": profile_name,
        "pdf_count": len(pdf_sentences),
        "whisper_words": len(whisper_words),
        "utterances": len(utterances),
        "final_count": len(steps),
        "kept": kept,
        "added": recovered,
        "removed": 0,
        "swapped": skipped_pdf,
        "recovered_from_audio": [s["text"] for s in steps if s["source"] == "recovered"],
        "steps_meta": steps,
    }
    print(f"[reconciler] -> {len(steps)} steps  ({kept} matched + {recovered} recovered + {skipped_pdf} interpolated)")
    return steps, report, whisper_words
