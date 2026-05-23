import re
from pathlib import Path

try:
    import fitz  # PyMuPDF
except ModuleNotFoundError as exc:
    raise ModuleNotFoundError(
        "Missing dependency 'PyMuPDF'. Install project dependencies with: "
        "python -m pip install -r requirements.txt"
    ) from exc

def clean_text(text: str) -> str:
    """Clean extracted text from PDF."""
    if not text:
        return ""
    text = text.replace('’', "'").replace('‘', "'").replace('“', '"').replace('”', '"')
    # Replace multiple spaces/newlines with a single space
    text = re.sub(r'\s+', ' ', text)
    return text.strip()

def normalize_text(text: str) -> str:
    """Normalize PDF text for page filtering and fuzzy matching."""
    text = text.replace("'", " ")
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()

def count_numbered_list_items(text: str) -> int:
    """Count worksheet-style numbered items like '1)' or '2.'."""
    return len(re.findall(r'(?:^|\s)\d+\s*[\).]', text))

def is_supplement_page(cleaned_text: str) -> bool:
    """Detect materials/activity pages even when their title is not extracted."""
    normalized = normalize_text(cleaned_text)

    skip_phrases = (
        "things you ll need",
        "things you will need",
        "do it yourself",
        "little fox books",
        "copyright",
        "all rights reserved",
    )
    if any(phrase in normalized for phrase in skip_phrases):
        return True

    # Activity sheets often extract as one collapsed numbered recipe list.
    if count_numbered_list_items(cleaned_text) >= 2:
        return True

    activity_phrases = (
        "preheat oven",
        "remove the paper snowflake",
        "when you re done",
        "stir in salt and baking powder",
    )
    if sum(1 for phrase in activity_phrases if phrase in normalized) >= 2:
        return True

    return False

def should_skip_page(cleaned_text: str, page_num: int) -> bool:
    """Skip cover, materials, activity, copyright, and other non-story pages."""
    normalized = normalize_text(cleaned_text)
    words = normalized.split()

    if not words:
        return True
    if re.fullmatch(r"\d+", normalized):
        return True

    if is_supplement_page(cleaned_text):
        return True

    # Title/cover pages usually contain level metadata and very little story text.
    if page_num == 0:
        return True
    if "level" in words and len(words) < 16:
        return True

    return False

def should_skip_step_text(text: str) -> bool:
    """Last-resort guard for text fragments from non-story pages."""
    normalized = normalize_text(text)
    if not normalized or re.fullmatch(r"\d+", normalized):
        return True
    if count_numbered_list_items(text) >= 1:
        return True
    if "remove the paper snowflake" in normalized or "when you re done" in normalized:
        return True
    return False

ABBREVIATIONS = {"mr.", "mrs.", "ms.", "dr.", "st.", "jr.", "sr."}

def is_abbreviation_at(text: str, punct_index: int) -> bool:
    """Return True when the period at punct_index belongs to a known abbreviation."""
    start = punct_index
    while start > 0 and (text[start - 1].isalpha() or text[start - 1] == "."):
        start -= 1
    token = text[start:punct_index + 1].lower()
    return token in ABBREVIATIONS

def ends_with_abbreviation(text: str) -> bool:
    """Return True when text ends with a known abbreviation, e.g. 'Mr.'."""
    match = re.search(r"([A-Za-z]+\.)\s*[\"')\]\u2019\u201d]*$", text.strip())
    return bool(match and match.group(1).lower() in ABBREVIATIONS)

def split_story_sentences(text: str) -> list[str]:
    """Split only on sentence-ending . ? !, not on PDF line breaks or abbreviations."""
    sentences = []
    start = 0
    i = 0
    while i < len(text):
        ch = text[i]
        if ch in ".?!":
            if ch == "." and is_abbreviation_at(text, i):
                i += 1
                continue

            end = i + 1
            while end < len(text) and text[end] in "\"')]}”’":
                end += 1

            sentence = text[start:end].strip()
            if sentence:
                sentences.append(sentence)

            while end < len(text) and text[end].isspace():
                end += 1
            start = end
            i = end
            continue
        i += 1

    tail = text[start:].strip()
    if tail:
        sentences.append(tail)
    return sentences

def find_drop_cap(page) -> tuple[str, tuple[float, float, float, float] | None]:
    """Find the decorative first letter at the start of the story body."""
    try:
        raw = page.get_text("rawdict")
    except Exception:
        return "", None

    candidates = []
    body_chars = []
    for block in raw.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            for span in line.get("spans", []):
                for char in span.get("chars", []):
                    value = char.get("c", "")
                    bbox = char.get("bbox", [0, 0, 0, 0])
                    height = bbox[3] - bbox[1]
                    if not value.strip():
                        continue
                    body_chars.append((bbox[0], bbox[1], height, value, bbox))
                    if re.fullmatch(r"[A-Z]", value):
                        candidates.append((bbox[0], bbox[1], height, value, bbox))

    if not candidates or not body_chars:
        return "", None

    top_y = min(y for _x, y, _height, _value, _bbox in body_chars)
    left_x = min(x for x, _y, _height, _value, _bbox in body_chars)
    normal_heights = sorted(height for _x, _y, height, _value, _bbox in body_chars if height > 0)
    median_height = normal_heights[len(normal_heights) // 2]

    # Drop caps sit at the top-left of the story text and are much taller than body letters.
    near_story_start = [
        (height, y, x, value, bbox)
        for x, y, height, value, bbox in candidates
        if y <= top_y + 28 and x <= left_x + 90 and height >= max(24, median_height * 1.8)
    ]
    if not near_story_start:
        return "", None

    near_story_start.sort(key=lambda item: (-item[0], item[1], item[2]))
    return near_story_start[0][3], tuple(near_story_start[0][4])

def same_bbox(first, second, tolerance: float = 0.01) -> bool:
    """Compare PDF bboxes with a small float tolerance."""
    if not first or not second or len(first) != len(second):
        return False
    return all(abs(a - b) <= tolerance for a, b in zip(first, second))

def infer_text_from_chars(chars: list[tuple[float, float, float, str]]) -> str:
    """Build a line from positioned chars, adding spaces when extraction omits them."""
    if not chars:
        return ""

    chars = sorted(chars, key=lambda item: item[0])
    normal_widths = [max(0.0, x1 - x0) for x0, _y0, x1, value in chars if value.strip()]
    median_width = sorted(normal_widths)[len(normal_widths) // 2] if normal_widths else 4.0
    gap_threshold = max(3.0, median_width * 0.65)

    text = ""
    prev_x1 = None
    for x0, _y0, x1, value in chars:
        if prev_x1 is not None and value.strip():
            gap = x0 - prev_x1
            if gap > gap_threshold and text and not text.endswith(" "):
                text += " "
        text += value
        if value.strip():
            prev_x1 = x1
    return re.sub(r"\s+", " ", text).strip()

def extract_ordered_page_text(page, repair_drop_cap: bool = False) -> str:
    """Extract text by positioned spans so decorative drop caps are preserved."""
    try:
        raw = page.get_text("rawdict")
    except Exception:
        return page.get_text("text")

    drop_cap, drop_cap_bbox = find_drop_cap(page) if repair_drop_cap else ("", None)
    items = []
    for block in raw.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            chars = []
            for span in line.get("spans", []):
                for char in span.get("chars", []):
                    value = char.get("c", "")
                    if value:
                        bbox = char.get("bbox", [0, 0, 0, 0])
                        if drop_cap_bbox and same_bbox(bbox, drop_cap_bbox):
                            continue
                        chars.append((bbox[0], bbox[1], bbox[2], value))
            if not chars:
                continue
            line_bbox = line.get("bbox", [0, 0, 0, 0])
            text = infer_text_from_chars(chars)
            if text.strip():
                items.append((round(line_bbox[1], 1), line_bbox[0], text.strip()))

    if not items:
        return page.get_text("text")

    items.sort(key=lambda item: (item[0], item[1]))
    parts = []
    last_y = None
    for y, _x, text in items:
        if last_y is not None and abs(y - last_y) > 18:
            parts.append("\n")
        parts.append(text)
        last_y = y

    text = " ".join(part for part in parts if part != "\n")
    stripped = text.lstrip()
    if drop_cap and stripped[:1].islower():
        leading_len = len(text) - len(stripped)
        text = text[:leading_len] + drop_cap + stripped
    return text

def post_process_steps(steps: list[str]) -> list[str]:
    """Repair PDF extraction artifacts such as separated drop caps."""
    if not steps:
        return steps

    cleaned = [step.strip() for step in steps if step.strip()]

    # Some PDFs extract a decorative first letter separately, e.g. "N" + "ina" or "A" + "ttention".
    i = 0
    while i < len(cleaned) - 1:
        if re.fullmatch(r"[A-Z]", cleaned[i]) and cleaned[i + 1][:1].islower():
            cleaned[i + 1] = cleaned[i] + cleaned[i + 1]
            del cleaned[i]
            continue
        i += 1

    # Sometimes the drop cap appears later in extraction order; attach it to the first lowercase start.
    first_lower = next((i for i, step in enumerate(cleaned) if step[:1].islower()), None)
    prefix_idx = next((i for i, step in enumerate(cleaned) if re.fullmatch(r"[A-Z]", step)), None)
    if first_lower is not None and prefix_idx is not None and prefix_idx != first_lower:
        cleaned[first_lower] = cleaned[prefix_idx] + cleaned[first_lower]
        del cleaned[prefix_idx]

    # Drop remaining single-letter artifacts. Real subtitles should not be one extracted letter.
    cleaned = [step for step in cleaned if not re.fullmatch(r"[A-Z]", step)]

    def should_merge_with_next(text: str, next_text: str) -> bool:
        words = text.split()
        if text.strip().lower() in ABBREVIATIONS or ends_with_abbreviation(text):
            return True
        if text[:1].isupper() and len(words) == 1 and next_text[:1].islower():
            return True
        if text.endswith((".", "?", "!", '"')):
            return False
        # A sentence can be split across PDF lines/pages; if there is no sentence
        # punctuation yet, keep joining until the real sentence end appears.
        return True

    merged = []
    i = 0
    while i < len(cleaned):
        current = cleaned[i]
        # PDF text extraction can split line wraps into separate "sentences":
        # "Miss" + "Shelly pointed..." or "That" + "way when...".
        while i + 1 < len(cleaned) and should_merge_with_next(current, cleaned[i + 1]):
            current = f"{current} {cleaned[i + 1]}"
            i += 1
        i += 1
        merged.append(current)

    return merged

def extract_steps_from_pdf(pdf_path: str) -> list[str]:
    """
    Extracts text from each page of the PDF.
    Returns a list where each element is the text content of one page (representing a step).
    """
    path = Path(pdf_path)
    if not path.exists():
        raise FileNotFoundError(f"PDF file not found: {pdf_path}")
    
    steps = []
    try:
        doc = fitz.open(pdf_path)
        for page_num in range(len(doc)):
            page = doc.load_page(page_num)
            text = extract_ordered_page_text(page, repair_drop_cap=(len(steps) == 0))
            cleaned_text = clean_text(text)

            if should_skip_page(cleaned_text, page_num):
                continue
                
            # Remove leading number (e.g. "1 Hello")
            cleaned_text = re.sub(r'^\d+\s+', '', cleaned_text)
            # Remove trailing number (e.g. "Hello 1")
            cleaned_text = re.sub(r'\s+\d+$', '', cleaned_text)
            
            if len(cleaned_text.split()) > 0:
                # Remove quotes
                cleaned_text = cleaned_text.replace('"', '').replace('”', '').replace('“', '')
                
                # Split by story punctuation only; PDF line breaks have already been normalized.
                sentences = split_story_sentences(cleaned_text)
                for sentence in sentences:
                    sentence = sentence.strip()
                    if sentence and not should_skip_step_text(sentence):
                        steps.append(sentence)
                
        doc.close()
    except Exception as e:
        print(f"Error extracting PDF: {e}")
    
    return post_process_steps(steps)

def find_pdf_for_lesson(level: str, story_name: str, lesson_name: str) -> str:
    """Finds the corresponding PDF file for a given level, story, and lesson."""
    project_root = Path(__file__).resolve().parent
    level_num = level.replace('L', '').replace('l', '')

    def normalize(value: str) -> str:
        value = value.replace("_", " ").replace("'", " ")
        return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()

    def tokens(value: str) -> list[str]:
        # Ignore very short words for matching unless the title has only short words.
        raw = normalize(value).split()
        meaningful = [token for token in raw if len(token) > 2 or token.isdigit()]
        return meaningful or raw

    lesson_clean = re.sub(r'^\d+\.\s*', '', lesson_name)
    lesson_tokens = tokens(lesson_clean)
    story_tokens = tokens(story_name)

    roots = [project_root / "PDF", project_root / "story"]
    level_dir_name = f"level{level_num}"
    candidates = []

    for root in roots:
        if not root.exists():
            continue

        search_base = root / level_dir_name
        if not search_base.exists():
            search_base = root

        for pdf_path in search_base.rglob("*.pdf"):
            normalized_name = normalize(pdf_path.stem)
            normalized_parent = normalize(pdf_path.parent.name)
            if not all(token in normalized_name for token in lesson_tokens):
                continue

            score = 0
            if pdf_path.parent.parent.name.lower() == level_dir_name:
                score += 20
            if all(token in normalized_parent for token in story_tokens):
                score += 10
            if all(token in normalized_name for token in story_tokens):
                score += 5
            score -= len(pdf_path.name)
            candidates.append((score, pdf_path))

    if candidates:
        candidates.sort(key=lambda item: item[0], reverse=True)
        return str(candidates[0][1])
    return ""

if __name__ == "__main__":
    # Simple test
    test_pdf = Path(__file__).resolve().parent / "story" / "level3" / "Hana_s Album" / "lv03-001_Hana_s Album 1_Meet the Characters.pdf"
    if Path(test_pdf).exists():
        steps = extract_steps_from_pdf(test_pdf)
        for i, text in enumerate(steps):
            print(f"Page {i+1}: {text}")
