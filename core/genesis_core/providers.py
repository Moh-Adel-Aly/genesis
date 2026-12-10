"""Planner / reviewer provider contract (spec §6.4).

Local (rule-based) and AI (LLM) providers both implement these protocols.
Everything a provider returns is untrusted: callers validate recipes and
patches against MUTABLE_FIELDS for the request kind before use.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Optional, Protocol, Sequence, Tuple

from .types import RequestKind

# Patchable field ids, by domain. Values are validated by the search module.
RHYTHM_FIELDS = (
    "rhythm.steps", "rhythm.pulses", "rhythm.rotation", "rhythm.divisionTicks",
    "rhythm.lane.{lane}.template", "rhythm.lane.{lane}.windowTicks",
    "rhythm.lane.{lane}.chance", "rhythm.lane.{lane}.chanceQ16",
    "rhythm.lane.{lane}.durationTicks", "rhythm.lane.{lane}.velocity",
    "rhythm.lane.{lane}.suggestedBarMask",
)
PITCH_FIELDS = (
    "pitch.degreeWeights", "pitch.octaveUpProbability", "pitch.transitionBias",
    "pitch.lane.{lane}.transformProbs", "pitch.lane.{lane}.preferRootFifth",
    "pitch.lane.{lane}.padVoices", "pitch.harmonicAnchor", "pitch.regenerateBars",
)
MUTABLE_FIELDS = {
    RequestKind.RHYTHM: RHYTHM_FIELDS,
    RequestKind.MELODY: PITCH_FIELDS,
    RequestKind.COMPOSITION: RHYTHM_FIELDS + PITCH_FIELDS,
}


@dataclass(frozen=True)
class Recipe:
    """Bounded genre-conditioned search region. Keys are field ids above;
    values are either a fixed value or a {"min","max"} / {"choices"} range."""
    kind: RequestKind
    fields: Mapping[str, Any]
    provider: str                       # e.g. "local" or "anthropic:claude-opus-5-5"
    is_ai: bool
    rationale: str = ""


@dataclass(frozen=True)
class Issue:
    candidate_id: str
    lane: Optional[str]
    tick: Optional[int]
    reason: str


@dataclass(frozen=True)
class Patch:
    candidate_id: str
    field_id: str
    value: Any


@dataclass(frozen=True)
class Review:
    ranked_candidate_ids: Tuple[str, ...]
    issues: Tuple[Issue, ...] = ()
    patches: Tuple[Patch, ...] = ()
    rationale: str = ""
    provider: str = "local"
    is_ai: bool = False


@dataclass(frozen=True)
class CandidateSummary:
    """What a reviewer sees: compact, never the raw bank."""
    candidate_id: str
    metrics: Mapping[str, float]
    lane_summaries: Mapping[str, Any]   # per lane: onset count, pitch histogram, short event list
    score: float


class ProviderError(Exception):
    pass


class Planner(Protocol):
    name: str
    is_ai: bool

    def plan(self, request: Mapping[str, Any], allowed_fields: Sequence[str],
             limits: Mapping[str, Any]) -> Recipe: ...


class Reviewer(Protocol):
    name: str
    is_ai: bool

    def review(self, request: Mapping[str, Any], candidates: Sequence[CandidateSummary],
               metrics_doc: Mapping[str, str]) -> Review: ...
