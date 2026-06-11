"""
pdf_extractor.py — turn a lesson PDF into a list of speech-unit sentences.

Cover pages and copyright pages are detected by content, not by page number,
because a few PDFs in the corpus have the cover on page 2 or no cover at all.
"""

import glob
import re
from pathlib import Path
from typing import List

import fitz  # PyMuPDF

from smart_splitter import split_pdf_steps


_COPYRIGHT_RE = re.compile(r"copyright|all rights reserved|©", re.IGNORECASE)


def _clean_text(text: str) -> str:
    if not text:
        return ""
    text = (
        text.replace("’", "'").replace("‘", "'")
            .replace("“", '"').replace("”", '"')
    )
    return re.sub(r"\s+", " ", text).strip()


def _looks_like_cover(text: str, word_count: int) -> bool:
    """Cover page heuristic. Real lesson pages have multiple sentences and
    end in a period. Covers are short title-style strings, often with a
    series label like 'Phonics', 'Story Time', etc."""
    if word_count == 0:
        return True
    if word_count > 12:
        return False
    # short text without sentence-ending punctuation between words → title
    inner = text.rstrip(".!?")
    if not re.search(r"[.!?]\s", inner):
        return True
    return False


def _strip_page_artifacts(text: str) -> str:
    # leading page number followed by uppercase: "3 Little Birds" -> "Little Birds"
    # ... but keep "3 little birds" intact (allow optional quotes before uppercase)
    text = re.sub(r"^\d{1,3}\s+(?=['\"]*[A-Z])", "", text)
    text = re.sub(r"\s+\d{1,3}$", "", text)
    return text


def extract_steps_from_pdf(pdf_path: str) -> List[str]:
    """Return one cleaned text blob per non-cover, non-copyright page."""
    path = Path(pdf_path)
    if not path.exists():
        raise FileNotFoundError(f"PDF file not found: {pdf_path}")

    steps: List[str] = []
    cover_skipped = False

    with fitz.open(pdf_path) as doc:
        print(f"[PDF] {path.name} ({len(doc)} pages)")
        for page_num, page in enumerate(doc):
            raw = _clean_text(page.get_text("text"))
            if not raw:
                print(f"[PDF]   p{page_num+1}: empty — skip")
                continue
            if _COPYRIGHT_RE.search(raw):
                print(f"[PDF]   p{page_num+1}: copyright — skip")
                continue

            words = raw.split()
            # Skip the FIRST cover-like page only — later pages with short
            # exclamations like "No!" are real content.
            if not cover_skipped and _looks_like_cover(raw, len(words)):
                print(f"[PDF]   p{page_num+1}: cover — skip ('{raw[:40]}')")
                cover_skipped = True
                continue
            cover_skipped = True  # any subsequent text counts as content

            cleaned = _strip_page_artifacts(raw)
            if cleaned:
                steps.append(cleaned)
                print(f"[PDF]   p{page_num+1}: \"{cleaned[:60]}\" ({len(cleaned.split())} words)")

    print(f"[PDF] -> {len(steps)} pages of content")
    return steps


def extract_sentences_from_pdf(pdf_path: str) -> List[str]:
    raw_sentences = split_pdf_steps(extract_steps_from_pdf(pdf_path))
    cleaned_sentences = []
    for s in raw_sentences:
        s_clean = s.replace('"', "").replace("“", "").replace("”", "").replace("‘", "").replace("’", "")
        s_clean = re.sub(r"\s+", " ", s_clean).strip()
        if s_clean:
            cleaned_sentences.append(s_clean)
    return cleaned_sentences


def find_pdf_for_lesson(level: str, story_name: str, lesson_name: str) -> str:
    """Best-effort glob match. Returns "" if nothing matches."""
    level_num = level.replace("L", "").replace("l", "")
    story_clean = story_name.replace("'", "_")
    lesson_clean = re.sub(r"^\d+\.\s*", "", lesson_name)
    words = [w for w in re.split(r"\W+", lesson_clean) if len(w) > 2 or w.isdigit()][:5]
    if not words:
        return ""
    pattern = f"story/level{level_num}/*{story_clean}*/*" + "*".join(words) + "*.pdf"
    matches = glob.glob(pattern)
    return matches[0] if matches else ""


if __name__ == "__main__":
    test_pdf = (
        r"C:\Users\ema03\littlecat_automation\story\level3\Phonics"
        r"\lv03-001_Phonics 1_'C' words Can a Cat Bake a Cake.pdf"
    )
    if Path(test_pdf).exists():
        for i, s in enumerate(extract_sentences_from_pdf(test_pdf), 1):
            print(f"[{i:2d}] {s}")
