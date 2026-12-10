"""Local song analysis: audio file -> GENESIS settings (docs/analysis.md).

Runs fully on this machine. No audio, path or analysis result is sent to any AI provider;
only the derived settings may later go into a normal job request.

The heavy libraries (librosa, optional basic-pitch) are imported lazily, so importing this
package is cheap and works without the ``analysis`` extra.
"""
from __future__ import annotations

from .model import ANALYSIS_VERSION, Estimate, SongAnalysis
from .features import (AUDIO_EXTENSIONS, AnalysisUnavailable, analyze, check_available, check_path,
                       library_versions, notes_available)
from .mapping import (DEFAULT_GROUPS, DEFAULT_MIN_CONFIDENCE, GROUPS, PlanItem, check_writes,
                      device_writes, effective_controls, plan, preset, request_settings, seed_request)

__all__ = [
    "ANALYSIS_VERSION", "AUDIO_EXTENSIONS", "AnalysisUnavailable", "DEFAULT_GROUPS",
    "DEFAULT_MIN_CONFIDENCE", "Estimate", "GROUPS", "PlanItem", "SongAnalysis", "analyze",
    "check_available", "check_path", "check_writes", "device_writes", "effective_controls",
    "library_versions", "notes_available", "plan", "preset", "request_settings", "seed_request",
]
