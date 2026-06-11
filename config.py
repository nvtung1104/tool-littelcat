"""
config.py — accuracy profiles for the subtitle-sync pipeline.

A profile bundles WhisperX ASR options, alignment thresholds, and timing rules.
Pick a profile via env ACCURACY_MODE or CLI --accuracy=fast|balanced|ultra.
"""

from typing import Any, Dict


# ── ASR / alignment models ────────────────────────────────────────────────────
WHISPERX_MODEL = "medium"
DEVICE = "cpu"
COMPUTE_TYPE = "int8"
LANGUAGE = "en"


# ── Profiles ──────────────────────────────────────────────────────────────────
PROFILE_CONFIG: Dict[str, Dict[str, Any]] = {
    "fast": {
        "language": "en",
        "beam_size": 1,
        "best_of": 1,
        "temperature": [0.0],
        "batch_size": 8,
        "vad_onset": 0.50,
        "vad_offset": 0.36,

        # alignment / DP
        "match_threshold": 0.30,         # min composite_score to accept a match
        "skip_pdf_cost": 0.55,           # cost of leaving a PDF sentence unmatched
        "skip_utterance_cost": 0.55,     # cost of declaring an utterance "recovered"
        "merge_bonus": 0.05,             # extra cost when merging 2 utterances → 1 PDF
        "split_bonus": 0.05,             # extra cost when splitting 1 utterance → 2 PDF

        # timing
        "min_gap": 0.08,
        "min_step_duration": 0.35,
        "rms_refine": False,
        "adaptive_padding": False,

        # confidence
        "confidence_threshold": 0.70,

        "description": "Fast — debugging and quick tests",
    },

    "balanced": {
        "language": "en",
        "beam_size": 5,
        "best_of": 5,
        "temperature": [0.0, 0.2],
        "batch_size": 4,
        "vad_onset": 0.35,
        "vad_offset": 0.25,

        "match_threshold": 0.35,
        "skip_pdf_cost": 0.55,
        "skip_utterance_cost": 0.55,
        "merge_bonus": 0.05,
        "split_bonus": 0.05,

        "min_gap": 0.10,
        "min_step_duration": 0.35,
        "rms_refine": True,
        "adaptive_padding": True,

        "confidence_threshold": 0.75,

        "description": "Balanced — recommended for production",
    },

    "ultra": {
        "language": "en",
        "beam_size": 8,
        "best_of": 8,
        "temperature": [0.0, 0.2, 0.4],
        "batch_size": 4,
        "condition_on_previous_text": True,
        "vad_onset": 0.25,
        "vad_offset": 0.15,

        "match_threshold": 0.40,
        "skip_pdf_cost": 0.50,
        "skip_utterance_cost": 0.50,
        "merge_bonus": 0.04,
        "split_bonus": 0.04,

        "min_gap": 0.12,
        "min_step_duration": 0.40,
        "rms_refine": True,
        "adaptive_padding": True,

        "confidence_threshold": 0.80,

        "description": "Ultra — maximum accuracy for difficult lessons",
    },
}

DEFAULT_PROFILE = "balanced"


# ── RMS refinement constants ──────────────────────────────────────────────────
RMS_SCAN_RANGE = 0.60          # ±seconds around anchor
RMS_FRAME_MS = 10
RMS_THRESHOLD_DB_OFFSET = 12   # speech_threshold = noise_floor + offset

# ── Utterance grouping (whisper word groups) ─────────────────────────────────
UTTERANCE_PAUSE_GAP = 0.55     # whisper words farther apart → new utterance


def get_profile(name: str = None) -> Dict[str, Any]:
    name = (name or DEFAULT_PROFILE).lower()
    if name not in PROFILE_CONFIG:
        print(f"[config] Unknown profile '{name}', falling back to '{DEFAULT_PROFILE}'")
        name = DEFAULT_PROFILE
    return PROFILE_CONFIG[name]


def list_profiles() -> None:
    for name, cfg in PROFILE_CONFIG.items():
        marker = " (default)" if name == DEFAULT_PROFILE else ""
        print(f"  {name.upper():8s}{marker}  beam={cfg['beam_size']}  "
              f"match≥{cfg['match_threshold']}  rms={cfg['rms_refine']}")


if __name__ == "__main__":
    list_profiles()
