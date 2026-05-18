"""Test Whisper transcription on lesson 01 audio."""
from pathlib import Path
from faster_whisper import WhisperModel
import json

WAV = Path(r"C:\Users\ema03\littlecat_automation\tmp_audio\test_s3_lesson01.wav")
if not WAV.exists():
    print("WAV file not found - run test_s3_download.py first")
    exit(1)

print("Loading Whisper small model...")
model = WhisperModel("small", device="cpu", compute_type="int8")
print("Transcribing (30s clip)...")

segments, info = model.transcribe(
    str(WAV),
    language="en",
    vad_filter=True,
    vad_parameters={"min_silence_duration_ms": 300},
    word_timestamps=True,
)

words = []
for seg in segments:
    print(f"  [{seg.start:.2f} → {seg.end:.2f}] {seg.text.strip()}")
    if seg.words:
        for w in seg.words:
            words.append({"word": w.word.strip(), "start": round(w.start, 3), "end": round(w.end, 3)})

print(f"\nTotal words: {len(words)}")
print("\nFirst 20 words with timestamps:")
for w in words[:20]:
    print(f"  {w['start']:.3f}–{w['end']:.3f}: {w['word']}")

out = Path(r"C:\Users\ema03\littlecat_automation\tmp_audio\test_words.json")
with open(out, "w", encoding="utf-8") as f:
    json.dump(words, f, indent=2)
print(f"\nSaved {len(words)} words to {out}")
