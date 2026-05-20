import fitz  # PyMuPDF
import re
from pathlib import Path

def clean_text(text: str) -> str:
    """Clean extracted text from PDF."""
    if not text:
        return ""
    text = text.replace('’', "'").replace('‘', "'").replace('“', '"').replace('”', '"')
    # Replace multiple spaces/newlines with a single space
    text = re.sub(r'\s+', ' ', text)
    return text.strip()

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
            text = page.get_text("text")
            cleaned_text = clean_text(text)
            
            if not cleaned_text:
                continue
                
            if "Copyright" in cleaned_text or "All rights reserved" in cleaned_text:
                continue
                
            # Check if it's the title page (usually first page or contains "Level")
            if page_num == 0 or ("Level" in cleaned_text and len(cleaned_text.split()) < 10):
                continue
                
            # Remove leading number (e.g. "1 Hello")
            cleaned_text = re.sub(r'^\d+\s+', '', cleaned_text)
            # Remove trailing number (e.g. "Hello 1")
            cleaned_text = re.sub(r'\s+\d+$', '', cleaned_text)
            
            if len(cleaned_text.split()) > 0:
                # Remove quotes
                cleaned_text = cleaned_text.replace('"', '').replace('”', '').replace('“', '')
                
                # Split into sentences
                sentences = re.split(r'(?<=[.!?])\s+(?=[A-Z])', cleaned_text)
                for sentence in sentences:
                    sentence = sentence.strip()
                    if sentence:
                        steps.append(sentence)
                
        doc.close()
    except Exception as e:
        print(f"Error extracting PDF: {e}")
    
    return steps

import glob

def find_pdf_for_lesson(level: str, story_name: str, lesson_name: str) -> str:
    """Finds the corresponding PDF file for a given level, story, and lesson."""
    level_num = level.replace('L', '').replace('l', '')
    story_clean = story_name.replace("'", "_")
    # Clean up lesson name. Sometimes it has "1. " at the start
    lesson_clean = re.sub(r'^\d+\.\s*', '', lesson_name)
    words = [w for w in re.split(r'\W+', lesson_clean) if len(w) > 2][:3]
    search_pattern = f"story/level{level_num}/*{story_clean}*/*" + "*".join(words) + "*.pdf"
    
    matches = glob.glob(search_pattern)
    if matches:
        return matches[0]
    return ""

if __name__ == "__main__":
    # Simple test
    test_pdf = r"C:\Users\ema03\littlecat_automation\story\level3\Hana_s Album\lv03-001_Hana_s Album 1_Meet the Characters.pdf"
    if Path(test_pdf).exists():
        steps = extract_steps_from_pdf(test_pdf)
        for i, text in enumerate(steps):
            print(f"Page {i+1}: {text}")
