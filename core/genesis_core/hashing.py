"""Domain hashes (spec §2.2, §5.2, §6.1, §6.2).

Every hash is ``"sha256:" + lowercase hex`` of SHA-256 over the canonical JSON
(see canonical.py / contracts/README.md) of a *preimage* object:

pitch_sha256   {"hash": "genesis.pitch/1", "root", "scale", "pitch": <pitch domain wire dict>}
               -> bank, bankResolutionTicks, degreeWeights, transitionFactors,
                  octaveUpProbability, anchor, laneRules (ranges, offsets, transforms,
                  pad voices, root/fifth bias, harmonic anchor) and pitchSeed,
                  plus key/scale (frozen input of AI Rhythm, spec §2.2).
rhythm_sha256  {"hash": "genesis.rhythm/1", "phraseBars", "rhythm": <effective rhythm wire dict>}
               -> steps, pulses, rotation, divisionTicks, laneGates (template, window,
                  delay, chances, duration, velocities, suggestedBarMask, activity),
                  rhythmSeed and forceSteps, after applying the optional knob overlay.
full_sha256    {"hash": "genesis.snapshot/1", "snapshot": <snapshot_to_dict(s)>}
               -> all authoritative content (identity, settings, both domains,
                  constraints). Excludes eventSchedule (derived cache), review
                  metadata, hashes and checksum (never part of snapshot_to_dict),
                  and constraints.latencyOffsetMs (F14: output-stage only; spec
                  §1 says offsets never change hashes, so recalibrating a synth
                  does not invalidate references or frozen-domain checks).
                  Latency offsets are likewise outside the pitch/rhythm preimages.
"""
from __future__ import annotations

import hashlib
from dataclasses import replace
from typing import Any, Dict, Optional

from .canonical import canonical_json
from .types import (
    DIVISION_TICKS, EffectiveControls, Lane, RhythmDomain, Snapshot,
)

PREFIX = "sha256:"
PITCH_TAG = "genesis.pitch/1"
RHYTHM_TAG = "genesis.rhythm/1"
FULL_TAG = "genesis.snapshot/1"

__all__ = ["sha256_hex", "pitch_sha256", "rhythm_sha256", "full_sha256", "snapshot_hashes",
           "effective_rhythm", "pitch_preimage", "rhythm_preimage", "full_preimage"]


def sha256_hex(obj: Any) -> str:
    return PREFIX + hashlib.sha256(canonical_json(obj)).hexdigest()


def effective_rhythm(rhythm: RhythmDomain, controls: Optional[EffectiveControls] = None) -> RhythmDomain:
    """Apply the knob overlay (spec §2.1) to a rhythm domain.

    steps / rotation / division replace the snapshot values; density maps to
    pulses = floor(density * steps + 0.5); lane activity knobs replace the
    gate rule's activity. Rotation and pulses are clamped to the effective steps.
    """
    if controls is None:
        return rhythm
    steps = rhythm.steps if controls.steps is None else max(4, min(32, int(controls.steps)))
    if controls.density is not None:
        d = min(1.0, max(0.0, controls.density))
        pulses = int(d * steps + 0.5)
    else:
        pulses = rhythm.pulses
    pulses = max(0, min(pulses, steps))
    rotation = controls.rotation if controls.rotation is not None else rhythm.rotation
    rotation = max(0, min(rotation, steps - 1))
    if controls.division is not None:
        if controls.division not in DIVISION_TICKS:
            raise ValueError(f"unknown division {controls.division!r}")
        division = DIVISION_TICKS[controls.division]
    else:
        division = rhythm.division_ticks
    gates = dict(rhythm.lane_gates)
    for lane, act in ((Lane.BASS, controls.bass_activity), (Lane.PAD, controls.pad_activity),
                      (Lane.COUNTER, controls.counter_activity)):
        if act is not None and lane in gates:
            gates[lane] = replace(gates[lane], activity=min(1.0, max(0.0, float(act))))
    return replace(rhythm, steps=steps, pulses=pulses, rotation=rotation,
                   division_ticks=division, lane_gates=gates)


def pitch_preimage(s: Snapshot) -> Dict[str, Any]:
    from .serialize import _pitch_to_dict
    return {"hash": PITCH_TAG, "root": s.settings.root, "scale": list(s.settings.scale),
            "pitch": _pitch_to_dict(s.pitch)}


def rhythm_preimage(s: Snapshot, controls: Optional[EffectiveControls] = None) -> Dict[str, Any]:
    from .serialize import _rhythm_to_dict
    return {"hash": RHYTHM_TAG, "phraseBars": s.settings.phrase_bars,
            "rhythm": _rhythm_to_dict(effective_rhythm(s.rhythm, controls))}


def full_preimage(s: Snapshot) -> Dict[str, Any]:
    from .serialize import snapshot_to_dict
    d = snapshot_to_dict(s)
    d["constraints"] = {k: v for k, v in d["constraints"].items() if k != "latencyOffsetMs"}
    return {"hash": FULL_TAG, "snapshot": d}


def pitch_sha256(s: Snapshot) -> str:
    return sha256_hex(pitch_preimage(s))


def rhythm_sha256(s: Snapshot, controls: Optional[EffectiveControls] = None) -> str:
    return sha256_hex(rhythm_preimage(s, controls))


def full_sha256(s: Snapshot) -> str:
    return sha256_hex(full_preimage(s))


def snapshot_hashes(s: Snapshot) -> Dict[str, str]:
    """The ``hashes`` member of a snapshot document (rhythm hash without overlay)."""
    return {"pitchSha256": pitch_sha256(s), "rhythmSha256": rhythm_sha256(s),
            "fullSha256": full_sha256(s)}
