"""Offline rule-based planner/reviewer (spec §5, §6.4), labeled Local, not AI.

Deterministic: the same inputs always give the same recipe / review. The
planner returns the genre profile's default search region (genres.py),
narrowed or widened by the variation macro, restricted to the allowed
fields. The reviewer ranks by deterministic score and proposes small,
targeted repairs (lower a chance, shorten a window, reduce a transform
probability) for the weakest feature, only on fields the request may change.
Custom genre text is never read as instructions: only genres.custom_hints.
"""
from __future__ import annotations

from typing import Any, Dict, List, Mapping, Sequence

from . import genres as _genres
from .providers import CandidateSummary, Issue, Patch, Recipe, Review
from .types import DEFAULT_SCALE, GENRES, RequestKind

LOCAL_NAME = "local"
_ISSUE_FLOOR = 0.5


def _settings(request: Mapping[str, Any]) -> Mapping[str, Any]:
    s = request.get("settings", {}) if isinstance(request, Mapping) else {}
    return s if isinstance(s, Mapping) else {}


def _variation(request: Mapping[str, Any]) -> float:
    s = _settings(request)
    v = s.get("variation")
    if v is None:
        ec = request.get("effectiveControls") or {}
        v = ec.get("variation", 0.5) if isinstance(ec, Mapping) else 0.5
    try:
        return min(1.0, max(0.0, float(v)))
    except (TypeError, ValueError):
        return 0.5


class LocalPlanner:
    name = LOCAL_NAME
    is_ai = False

    def plan(self, request: Mapping[str, Any], allowed_fields: Sequence[str],
             limits: Mapping[str, Any]) -> Recipe:
        kind = RequestKind(request.get("kind"))
        s = _settings(request)
        genre = s.get("genre", "Melodic Techno")
        genre = genre if genre in GENRES else "Custom"
        profile = _genres.get_profile(genre, s.get("customGenre", ""))
        scale = s.get("scale") or DEFAULT_SCALE
        bars = s.get("phraseBars", 4)
        specs = _genres.default_field_specs(profile, kind, len(scale), bars)
        allowed = set(allowed_fields)
        fields: Dict[str, Any] = {k: v for k, v in specs.items() if k in allowed}
        x = _variation(request)
        # Low variation: keep secondary chances high and stable (closer to the
        # current feel); high variation: open the full genre region.
        if x < 0.35:
            for fid, spec in list(fields.items()):
                if fid.endswith(".chance") and isinstance(spec, Mapping) and "min" in spec:
                    fields[fid] = {"min": round((spec["min"] + spec["max"]) / 2, 4), "max": spec["max"]}
        hints = f" hints={','.join(profile.hints)}" if profile.hints else ""
        return Recipe(kind=kind, fields=fields, provider=LOCAL_NAME, is_ai=False,
                      rationale=f"local genre defaults for {profile.name}{hints}, variation {x:.2f}")


def _lane_param(c: CandidateSummary, lane: str, fid: str):
    lane_s = c.lane_summaries.get(lane) if isinstance(c.lane_summaries, Mapping) else None
    if not isinstance(lane_s, Mapping):
        return None
    params = lane_s.get("params") or {}
    return params.get(fid) if isinstance(params, Mapping) else None


class LocalReviewer:
    name = LOCAL_NAME
    is_ai = False

    def review(self, request: Mapping[str, Any], candidates: Sequence[CandidateSummary],
               metrics_doc: Mapping[str, str]) -> Review:
        kind = RequestKind(request.get("kind"))
        rhythm_ok = kind in (RequestKind.RHYTHM, RequestKind.COMPOSITION)
        pitch_ok = kind in (RequestKind.MELODY, RequestKind.COMPOSITION)
        ranked = sorted(candidates, key=lambda c: (-float(c.score), c.candidate_id))
        issues: List[Issue] = []
        patches: List[Patch] = []
        for c in ranked:
            feats = {k: float(v) for k, v in c.metrics.items()
                     if k in ("harmony", "rhythm", "genre", "motif", "loop", "register", "novelty")}
            if not feats:
                continue
            weakest = min(sorted(feats), key=lambda k: feats[k])
            for k in sorted(feats):
                if feats[k] < _ISSUE_FLOOR:
                    issues.append(Issue(c.candidate_id, None, None, f"{k} low ({feats[k]:.2f})"))
            if feats[weakest] >= _ISSUE_FLOOR:
                continue
            patch = self._repair(c, weakest, rhythm_ok, pitch_ok)
            if patch is not None:
                patches.append(patch)
        return Review(ranked_candidate_ids=tuple(c.candidate_id for c in ranked),
                      issues=tuple(issues), patches=tuple(patches),
                      rationale="local: ranked by deterministic weighted score; targeted repair of weakest feature",
                      provider=LOCAL_NAME, is_ai=False)

    @staticmethod
    def _repair(c: CandidateSummary, weakest: str, rhythm_ok: bool, pitch_ok: bool):
        cid = c.candidate_id
        if weakest in ("rhythm", "genre") and rhythm_ok:
            ch = _lane_param(c, "counter", "rhythm.lane.counter.chance")
            if isinstance(ch, (int, float)) and ch > 0.2:
                return Patch(cid, "rhythm.lane.counter.chance", round(max(0.1, ch - 0.25), 4))
            w = _lane_param(c, "bass", "rhythm.lane.bass.windowTicks")
            if isinstance(w, int) and w > 120:
                return Patch(cid, "rhythm.lane.bass.windowTicks", max(0, w - 240))
        if weakest in ("harmony", "motif", "register") and pitch_ok:
            tp = _lane_param(c, "counter", "pitch.lane.counter.transformProbs")
            if isinstance(tp, Mapping) and any(float(p) > 0.1 for p in tp.values()):
                return Patch(cid, "pitch.lane.counter.transformProbs",
                             {k: round(float(p) * 0.5, 4) for k, p in sorted(tp.items())})
            return Patch(cid, "pitch.transitionBias", 0.6)
        if weakest == "loop" and pitch_ok:
            return Patch(cid, "pitch.transitionBias", 0.5)
        if weakest in ("harmony", "loop", "register") and rhythm_ok:
            d = _lane_param(c, "pad", "rhythm.lane.pad.durationTicks")
            if isinstance(d, int) and d > 480:
                return Patch(cid, "rhythm.lane.pad.durationTicks", max(240, d // 2))
        return None
