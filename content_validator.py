"""
content_validator.py — backward-compatible shim around reconciler.

Old callers (regression tests, legacy entry points) imported from this module.
The actual logic now lives in reconciler.py.
"""

from pathlib import Path
from typing import Any, Dict, List, Tuple

from reconciler import (
    _get_align_model,
    _get_whisperx_model,
    preload_models,
    reconcile,
)
from utils import composite_score  # noqa: F401 — used by regression tests


__all__ = [
    "validate_and_reconcile",
    "preload_models",
    "_get_whisperx_model",
    "_get_align_model",
    "composite_score",
]


def validate_and_reconcile(
    audio_path,
    pdf_steps: List[str],
    lesson_name: str = "",
    cfg: dict = None,
    profile_name: str = None,
) -> Tuple[List[str], Dict[str, Any], List[Dict[str, Any]]]:
    """Returns (text_steps, report, whisper_words). Kept for legacy callers."""
    profile_name = profile_name or "balanced"
    label = f"[validator][{lesson_name}] " if lesson_name else "[validator] "
    print(f"\n{label}reconcile (profile={profile_name})")

    final_steps, report, whisper_words = reconcile(
        Path(audio_path), pdf_steps, profile_name=profile_name,
    )

    text_steps = [s["text"] for s in final_steps]
    report.setdefault("kept_pdf", [s["text"] for s in final_steps if s.get("source") == "pdf"])
    report.setdefault("duplicates_removed", [])
    return text_steps, report, whisper_words
