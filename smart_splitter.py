"""
smart_splitter.py — split a PDF page into natural speech units.

A "speech unit" is roughly one sentence or one piece of dialogue. The reconciler
aligns each unit to one stretch of audio.

Rules:
  - Split on . ! ? when followed by space + uppercase or quote.
  - Don't split inside abbreviations (Mr. Mrs. Dr. U.S. ...).
  - Merge trailing speech tags ("said Mom") onto the preceding sentence.
  - Merge fragments < 3 words that don't start with uppercase (probably a
    splitter artefact).
"""

import re
from typing import List


ABBREVIATIONS = [
    "Mr.", "Mrs.", "Ms.", "Dr.", "Prof.", "St.", "Inc.", "Ltd.",
    "U.S.", "U.K.", "Jr.", "Sr.", "vs.", "etc.", "e.g.", "i.e.",
]

SPEECH_VERBS = {
    "said", "shouted", "asked", "replied", "cried", "whispered",
    "yelled", "answered", "added", "told", "exclaimed", "murmured",
    "muttered", "sighed", "called", "screamed", "gasped", "laughed",
    "thought", "wondered", "begged", "pleaded", "agreed",
}


def _protect_abbreviations(text: str) -> str:
    for i, abbr in enumerate(ABBREVIATIONS):
        text = text.replace(abbr, f"\x00ABBR{i}\x00")
    return text


def _restore_abbreviations(text: str) -> str:
    for i, abbr in enumerate(ABBREVIATIONS):
        text = text.replace(f"\x00ABBR{i}\x00", abbr)
    return text


def _smart_split(text: str) -> List[str]:
    text = _protect_abbreviations(text)
    pattern = re.compile(r"([.!?]['\"]*)(\s+)(?=['\"]*[A-Z])")
    parts = []
    last_idx = 0
    for match in pattern.finditer(text):
        start_space = match.start(2)
        end_space = match.end(2)
        parts.append(text[last_idx:start_space])
        last_idx = end_space
    parts.append(text[last_idx:])
    return [_restore_abbreviations(p).strip() for p in parts if p and p.strip()]


def _is_speech_tag(s: str) -> bool:
    # Remove any trailing punctuation and quotes, lowercase it
    s_clean = s.strip().rstrip(".,!?\"'“”‘’")
    words = s_clean.split()
    if not (1 <= len(words) <= 4):
        return False
    if s.startswith(('"', "'", "“", "‘")):
        return False
    
    words_lower = [w.lower() for w in words]
    has_verb = False
    verb_idx = -1
    for idx, w in enumerate(words_lower):
        if w in SPEECH_VERBS:
            has_verb = True
            verb_idx = idx
            break
            
    if not has_verb:
        return False
        
    # Check for capitalized determiner with non-strong speech verb (indicates new narration sentence)
    strong_verbs = {"said", "asked", "cried", "replied", "shouted", "whispered", "yelled", "called", "screamed", "exclaimed"}
    if words[0].lower() in {"the", "a", "an", "his", "her", "their", "my", "our", "its"} and words[0][0].isupper():
        if words_lower[verb_idx] not in strong_verbs:
            return False

    ALLOWED_WORDS = {
        # pronouns
        "he", "she", "they", "it", "i", "you", "we", "me", "him", "her", "them", "us",
        # determiners / possessives / articles
        "the", "a", "an", "this", "that", "these", "those", "my", "your", "his", "its", "our", "their",
        # prepositions / conjunctions
        "to", "at", "in", "on", "with", "by", "for", "from", "of", "about", "and", "as",
        # common speech adverbs/phrases
        "kindly", "proudly", "crossly", "happily", "sadly", "softly", "loudly", "angrily", "quietly", 
        "slowly", "quickly", "excitedly", "nervously", "fearfully", "sleepily", "too", "again",
        # numbers/quantifiers
        "one", "two", "three", "four", "all", "another", "other", "some", "each",
        # common nouns/roles for speakers
        "mom", "dad", "mother", "father", "grandma", "grandpa", "grandmother", "grandfather", 
        "master", "wizard", "wizards", "guard", "guards", "messenger", "king", "queen", 
        "knight", "knights", "prince", "princess", "jester", "ogre", "dragon", "cat", "dog", 
        "peddler", "servant", "teacher", "student", "friend", "voice", "voiceover", "narrator",
        "everyone", "someone", "nobody", "people", "girl", "boy", "man", "woman", "daughter", "son",
    }
    
    for idx, w in enumerate(words_lower):
        if idx == verb_idx:
            continue
        # Allow capitalized words (names)
        if words[idx][0].isupper():
            continue
        # Allow words in our allowed list
        if w in ALLOWED_WORDS:
            continue
        # Otherwise, not a speech tag!
        return False
        
    return True


def _merge_speech_tags(sentences: List[str]) -> List[str]:
    if len(sentences) <= 1:
        return list(sentences)
    out = [sentences[0]]
    for s in sentences[1:]:
        if _is_speech_tag(s):
            out[-1] = out[-1] + " " + s
        else:
            out.append(s)
    return out


def _merge_short_fragments(sentences: List[str]) -> List[str]:
    if len(sentences) <= 1:
        return list(sentences)
    out = [sentences[0]]
    for s in sentences[1:]:
        words = s.split()
        if len(words) < 3 and s and not s[0].isupper() and not s.startswith(('"', "'", "“", "‘")):
            out[-1] = out[-1] + " " + s
        else:
            out.append(s)
    return out


def split_pdf_page(page_text: str) -> List[str]:
    if not page_text or not page_text.strip():
        return []
    sentences = _smart_split(page_text)
    sentences = _merge_speech_tags(sentences)
    sentences = _merge_short_fragments(sentences)
    return [s.strip() for s in sentences if s.strip()]


def split_pdf_steps(pages: List[str]) -> List[str]:
    out: List[str] = []
    for page in pages:
        out.extend(split_pdf_page(page))
    return out


if __name__ == "__main__":
    cases = [
        "Hello. How are you? I am fine.",
        "Mr. Smith went to the U.S. yesterday.",
        '"No," she said. "I cannot go."',
        "No. Run! Go!",
        '"Hello!" said Mom. "How was school?" she asked.',
    ]
    for c in cases:
        print(c)
        for s in split_pdf_page(c):
            print(f"  • {s}")
        print()
