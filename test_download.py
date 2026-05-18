"""Test audio download from S3 URL for lesson 1."""
import subprocess
import sys
import os
from pathlib import Path

# The S3 URL we saw in logs (partial - need to reconstruct)
# Video public_url is: https://littlecat.vn/media/videos/01kn4gwhm7jn7acqxabg20nmzz
# Which redirects to S3

VIDEO_ID = "01kn4gwhm7jn7acqxabg20nmzz"
VIDEO_URL = f"https://littlecat.vn/media/videos/{VIDEO_ID}"
OUT_DIR = Path(r"C:\Users\ema03\littlecat_automation\tmp_audio")
OUT_WAV = OUT_DIR / "test_lesson01.wav"

print(f"Testing download: {VIDEO_URL}")
print(f"Output: {OUT_WAV}")

# Test 1: ffmpeg direct (no cookies needed for S3 public URLs)
cmd = [
    "ffmpeg", "-y",
    "-i", VIDEO_URL,
    "-vn", "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1",
    str(OUT_WAV),
]
print(f"\nCommand: {' '.join(cmd[:5])}...")
result = subprocess.run(cmd, capture_output=True, timeout=120,
                        encoding="utf-8", errors="replace")
print(f"Return code: {result.returncode}")
if result.returncode == 0:
    print(f"SUCCESS! File size: {OUT_WAV.stat().st_size // 1024}KB")
else:
    print(f"STDERR last 500: {result.stderr[-500:]}")

    # Test 2: yt-dlp
    print("\nTrying yt-dlp...")
    cmd2 = [
        "yt-dlp",
        "--extract-audio",
        "--audio-format", "wav",
        "--no-playlist",
        "--verbose",
        "-o", str(OUT_DIR / "test_lesson01.%(ext)s"),
        VIDEO_URL,
    ]
    result2 = subprocess.run(cmd2, capture_output=True, timeout=180,
                             encoding="utf-8", errors="replace")
    print(f"yt-dlp return code: {result2.returncode}")
    print(f"stdout: {result2.stdout[-500:]}")
    print(f"stderr: {result2.stderr[-500:]}")

    # Test 3: Try to get the actual S3 URL first
    print("\nTrying to resolve redirect with requests...")
    try:
        import urllib.request
        req = urllib.request.Request(VIDEO_URL, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            print(f"Status: {resp.status}")
            print(f"Final URL: {resp.url}")
            print(f"Content-Type: {resp.headers.get('Content-Type')}")
    except Exception as e:
        print(f"Request error: {e}")
