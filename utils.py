"""
utils.py — text normalization, similarity, timing helpers.

Used by reconciler, forced_aligner, smart_splitter, main.
"""

import re
from typing import Dict, List, Tuple

import numpy as np


CONTRACTIONS = {
    "don't": "do not", "can't": "cannot", "won't": "will not",
    "shouldn't": "should not", "wouldn't": "would not", "couldn't": "could not",
    "isn't": "is not", "aren't": "are not", "wasn't": "was not", "weren't": "were not",
    "hasn't": "has not", "haven't": "have not", "hadn't": "had not",
    "doesn't": "does not", "didn't": "did not",
    "i'm": "i am", "you're": "you are", "he's": "he is", "she's": "she is",
    "it's": "it is", "we're": "we are", "they're": "they are",
    "i've": "i have", "you've": "you have", "we've": "we have", "they've": "they have",
    "i'll": "i will", "you'll": "you will", "he'll": "he will", "she'll": "she will",
    "we'll": "we will", "they'll": "they will",
    "let's": "let us", "that's": "that is", "who's": "who is", "what's": "what is",
    "here's": "here is", "there's": "there is",
}

FILLERS = {"uh", "um", "ah", "oh", "er", "hmm", "mm", "mhm", "uhm"}

NUMBER_WORDS = {
    "zero": "0", "one": "1", "two": "2", "three": "3", "four": "4",
    "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9",
    "ten": "10",
}


def normalize_advanced(text: str) -> str:
    """Lowercase, expand contractions, strip fillers/punct, collapse spaces."""
    if not text:
        return ""
    text = text.lower()
    # unify smart quotes
    text = text.replace("’", "'").replace("‘", "'")
    text = text.replace("“", '"').replace("”", '"')
    for c, exp in CONTRACTIONS.items():
        text = re.sub(r"\b" + re.escape(c) + r"\b", exp, text)
    words = [w for w in text.split() if w not in FILLERS]
    text = " ".join(words)
    for w, d in NUMBER_WORDS.items():
        text = re.sub(r"\b" + w + r"\b", d, text)
    text = re.sub(r"[^\w\s']", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def tokenize(text: str) -> List[str]:
    return [t for t in normalize_advanced(text).split() if t]


def token_levenshtein_ratio(a: List[str], b: List[str]) -> float:
    """Token-level Levenshtein → similarity (0..1)."""
    if not a or not b:
        return 0.0
    m, n = len(a), len(b)
    prev = list(range(n + 1))
    cur = [0] * (n + 1)
    for i in range(1, m + 1):
        cur[0] = i
        ai = a[i - 1]
        for j in range(1, n + 1):
            cost = 0 if ai == b[j - 1] else 1
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
        prev, cur = cur, prev
    dist = prev[n]
    return 1.0 - dist / max(m, n)


def token_jaccard(a: List[str], b: List[str]) -> float:
    if not a or not b:
        return 0.0
    sa, sb = set(a), set(b)
    return len(sa & sb) / len(sa | sb)


def composite_score(a_text: str, b_text: str) -> float:
    """0..1 similarity. 0.7 levenshtein + 0.3 jaccard. Exact-norm = 1.0."""
    a = tokenize(a_text)
    b = tokenize(b_text)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return 0.7 * token_levenshtein_ratio(a, b) + 0.3 * token_jaccard(a, b)


def text_equal_normalized(a: str, b: str) -> bool:
    return normalize_advanced(a) == normalize_advanced(b)


def adaptive_padding(word_gaps: List[float]) -> float:
    """Pad based on local pause distribution."""
    if not word_gaps:
        return 0.10
    avg = float(np.mean(word_gaps))
    return max(0.05, min(avg * 0.3, 0.15))


def calculate_confidence(
    content_conf: float, timing_conf: float, coverage_conf: float
) -> Dict[str, float]:
    overall = 0.7 * content_conf + 0.3 * timing_conf
    return {
        "content_confidence": round(float(content_conf), 3),
        "timing_confidence": round(float(timing_conf), 3),
        "coverage_confidence": round(float(coverage_conf), 3),
        "overall_confidence": round(float(overall), 3),
    }


def confidence_band(score: float) -> str:
    if score >= 0.92: return "excellent"
    if score >= 0.80: return "good"
    if score >= 0.70: return "warning"
    if score >= 0.60: return "retry"
    return "reject"


def robust_bounds(timestamps: List[float]) -> Tuple[float, float]:
    """IQR-filtered (min, max). Used by external callers — keep for API stability."""
    if not timestamps:
        return 0.0, 0.0
    if len(timestamps) == 1:
        return timestamps[0], timestamps[0]
    arr = np.array(timestamps, dtype=float)
    q1, q3 = np.percentile(arr, 25), np.percentile(arr, 75)
    iqr = q3 - q1
    keep = arr[(arr >= q1 - 1.5 * iqr) & (arr <= q3 + 1.5 * iqr)]
    if not len(keep):
        keep = arr
    return float(np.min(keep)), float(np.max(keep))


# ── Backward-compatible aliases ───────────────────────────────────────────────
fuzzy_ratio = lambda a, b: token_levenshtein_ratio(tokenize(a), tokenize(b))
token_overlap = lambda a, b: token_jaccard(tokenize(a), tokenize(b))


def token_levenshtein(a, b):
    """Legacy: accepts either list[str] or str."""
    if isinstance(a, str):
        a = tokenize(a)
    if isinstance(b, str):
        b = tokenize(b)
    return token_levenshtein_ratio(a, b)
