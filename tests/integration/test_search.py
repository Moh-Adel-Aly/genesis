"""Generation loop (spec §5.1) against the real reference engine — simulated, no host.

T02 determinism, T04 AI Rhythm pitch hash identical, T05 New Melody rhythm hash /
onsets identical, T06 one joint snapshot, T10 invalid provider output keeps the
active bank, plus NO MATCH, malformed recipe/patch rejection, fabricated
candidate ids and cooperative cancellation/deadline.
"""
import threading
from dataclasses import replace

import pytest

render_mod = pytest.importorskip("genesis_core.render")
starter = pytest.importorskip("genesis_core.starter")
hashing = pytest.importorskip("genesis_core.hashing")
pytest.importorskip("genesis_core.bank")

from genesis_core.local_provider import LocalPlanner, LocalReviewer  # noqa: E402
from genesis_core.providers import Patch, ProviderError, Recipe, Review  # noqa: E402
from genesis_core.search import GenerationStatus, Limits, generate  # noqa: E402
from genesis_core.types import EffectiveControls, Lane, RequestKind  # noqa: E402

RID = "0b0e3c1e-1111-4222-8333-444455556666"


@pytest.fixture(scope="module")
def active():
    return starter.starter_snapshot(seed=7)


def request(kind, seed="123456789", **extra):
    r = {"schemaVersion": 1, "requestId": RID, "kind": kind, "seed": seed, "activeRevision": 3}
    r.update(extra)
    return r


def run(kind, active, planner=None, reviewer=None, **kw):
    req = kw.pop("req", None) or request(kind)
    return generate(req, active, planner or LocalPlanner(), reviewer or LocalReviewer(), **kw)


def validate_ok(snap):
    validate = pytest.importorskip("genesis_core.validate")
    return validate.validate_snapshot(snap)


# --- T02 ------------------------------------------------------------------------
def test_t02_deterministic_given_seed(active):
    a = run("composition", active)
    b = run("composition", active)
    assert a.status is GenerationStatus.READY
    assert hashing.full_sha256(a.snapshot) == hashing.full_sha256(b.snapshot)
    assert a.diagnostics["candidates"] == b.diagnostics["candidates"]
    assert render_mod.render(a.snapshot) == render_mod.render(b.snapshot)
    c = run("composition", active, req=request("composition", seed="987654321"))
    assert c.status is GenerationStatus.READY
    assert hashing.full_sha256(c.snapshot) != hashing.full_sha256(a.snapshot)


# --- T04 ------------------------------------------------------------------------
def test_t04_ai_rhythm_keeps_pitch_domain(active):
    r = run("rhythm", active)
    assert r.status is GenerationStatus.READY and r.kind is RequestKind.RHYTHM
    assert hashing.pitch_sha256(r.snapshot) == hashing.pitch_sha256(active)
    assert r.snapshot.pitch.bank == active.pitch.bank
    assert hashing.rhythm_sha256(r.snapshot) != hashing.rhythm_sha256(active)
    assert validate_ok(r.snapshot) == []


# --- T05 ------------------------------------------------------------------------
def test_t05_new_melody_keeps_rhythm_and_onsets(active):
    controls = {"density": 0.5, "bassActivity": 0.8}
    req = request("melody", effectiveControls=controls)
    r = run("melody", active, req=req)
    assert r.status is GenerationStatus.READY
    eff = EffectiveControls(density=0.5, bass_activity=0.8)
    assert hashing.rhythm_sha256(r.snapshot, eff) == hashing.rhythm_sha256(active, eff)
    assert hashing.rhythm_sha256(r.snapshot) == hashing.rhythm_sha256(active)
    assert r.snapshot.rhythm == active.rhythm
    assert hashing.pitch_sha256(r.snapshot) != hashing.pitch_sha256(active)
    old_on = {(e.lane, e.tick) for e in render_mod.render(active, eff)}
    new_on = {(e.lane, e.tick) for e in render_mod.render(r.snapshot, eff)}
    assert new_on <= old_on  # pitch guard may only suppress, never add onsets


# --- T06 ------------------------------------------------------------------------
class CountingPlanner(LocalPlanner):
    def __init__(self):
        self.calls = 0

    def plan(self, *a, **k):
        self.calls += 1
        return super().plan(*a, **k)


def test_t06_single_joint_snapshot(active):
    p = CountingPlanner()
    r = run("composition", active, planner=p)
    assert p.calls == 1
    assert r.status is GenerationStatus.READY and r.snapshot is not None
    s = r.snapshot
    assert s.request_id == RID and s.parent_revision == 3
    assert hashing.pitch_sha256(s) != hashing.pitch_sha256(active)
    assert hashing.rhythm_sha256(s) != hashing.rhythm_sha256(active)
    assert validate_ok(s) == []
    assert r.diagnostics["selected"]["report"]["passed"] is True
    assert r.diagnostics["evaluated"] <= 64


def test_composition_structural_change(active):
    req = request("composition", settings={"genre": "Ambient", "root": 2, "scale": [0, 2, 4, 5, 7, 9, 11],
                                           "phraseBars": 2})
    r = run("composition", active, req=req)
    assert r.status in (GenerationStatus.READY, GenerationStatus.NO_MATCH)
    if r.snapshot:
        assert r.snapshot.settings.phrase_bars == 2 and len(r.snapshot.pitch.bank) == 768
        assert validate_ok(r.snapshot) == []


def test_single_domain_rejects_structural_change(active):
    r = run("rhythm", active, req=request("rhythm", settings={"root": 5}))
    assert r.status is GenerationStatus.ERROR and r.snapshot is None
    assert "New Composition" in r.diagnostics["error"]


def test_pending_genre_allowed_for_single_domain(active):
    r = run("rhythm", active, req=request("rhythm", settings={"genre": "Psytrance"}))
    assert r.status in (GenerationStatus.READY, GenerationStatus.NO_MATCH)
    if r.snapshot:
        assert r.snapshot.settings.genre == "Psytrance"
        assert hashing.pitch_sha256(r.snapshot) == hashing.pitch_sha256(active)


def test_locks_respected(active):
    r = run("composition", active, req=request("composition", locks=["rhythm.steps", "rhythm.divisionTicks"]))
    assert r.status is GenerationStatus.READY
    assert r.snapshot.rhythm.steps == active.rhythm.steps
    assert r.snapshot.rhythm.division_ticks == active.rhythm.division_ticks


# --- NO MATCH ---------------------------------------------------------------------
def test_no_match_keeps_active(active):
    before = hashing.full_sha256(active)
    r = run("composition", active, limits=Limits(threshold=1.01, max_candidates=500))
    assert r.status is GenerationStatus.NO_MATCH and r.snapshot is None
    assert hashing.full_sha256(active) == before
    assert r.diagnostics["outcome"] == "NO MATCH"
    assert r.diagnostics["evaluated"] <= 64


# --- malformed recipes ------------------------------------------------------------
class FixedPlanner:
    name, is_ai = "fake-ai", True

    def __init__(self, recipe):
        self.recipe = recipe

    def plan(self, request, allowed, limits):
        return self.recipe


@pytest.mark.parametrize("recipe", [
    Recipe(RequestKind.RHYTHM, {"rhythm.bogus": 3}, "fake", True),
    Recipe(RequestKind.RHYTHM, {"rhythm.steps": 99}, "fake", True),
    Recipe(RequestKind.RHYTHM, {"rhythm.divisionTicks": 250}, "fake", True),
    Recipe(RequestKind.RHYTHM, {"rhythm.lane.bass.template": "M"}, "fake", True),
    Recipe(RequestKind.RHYTHM, {"rhythm.lane.pad.chance": {"min": 0.9, "max": 0.1}}, "fake", True),
    Recipe(RequestKind.RHYTHM, {"pitch.octaveUpProbability": 0.3}, "fake", True),   # wrong domain
    Recipe(RequestKind.MELODY, {}, "fake", True),                                   # wrong kind
    Recipe(RequestKind.RHYTHM, {"rhythm.lane.bass.chance": float("nan")}, "fake", True),
    Recipe(RequestKind.RHYTHM, {"rhythm.steps": True}, "fake", True),
    {"kind": "rhythm", "fields": {}},                                               # not a Recipe
])
def test_malformed_recipe_rejected(active, recipe):
    r = run("rhythm", active, planner=FixedPlanner(recipe))
    assert r.status is GenerationStatus.ERROR and r.snapshot is None
    assert r.diagnostics["error"].startswith("invalid_recipe")


def test_valid_partial_recipe_filled_from_genre(active):
    recipe = Recipe(RequestKind.RHYTHM, {"rhythm.steps": 16, "rhythm.pulses": {"min": 9, "max": 9}},
                    "fake", True)
    r = run("rhythm", active, planner=FixedPlanner(recipe), limits=Limits(threshold=0.0))
    assert r.status is GenerationStatus.READY
    assert r.snapshot.rhythm.steps == 16 and r.snapshot.rhythm.pulses == 9
    assert r.diagnostics["planner"]["isAi"] is True


class FailingPlanner:
    name, is_ai = "fake-ai", True

    def __init__(self):
        self.calls = 0

    def plan(self, *a):
        self.calls += 1
        raise ProviderError("service down")


def test_t10_provider_failure_keeps_active_with_one_retry(active):
    p = FailingPlanner()
    r = run("composition", active, planner=p)
    assert r.status is GenerationStatus.ERROR and r.snapshot is None
    assert p.calls == 2


class BadReviewer:
    name, is_ai = "fake-ai", True

    def __init__(self, make):
        self.make = make
        self.seen = []

    def review(self, request, candidates, metrics_doc):
        ids = [c.candidate_id for c in candidates]
        self.seen.append(ids)
        return self.make(ids)


def test_reviewer_wrong_type_is_error(active):
    r = run("rhythm", active, reviewer=BadReviewer(lambda ids: {"ranked": ids}))
    assert r.status is GenerationStatus.ERROR and r.snapshot is None


# --- patches ---------------------------------------------------------------------
def test_malformed_patches_rejected(active):
    def make(ids):
        return Review(ranked_candidate_ids=tuple(ids), patches=(
            Patch(ids[0], "pitch.octaveUpProbability", 0.9),       # pitch field on rhythm request
            Patch(ids[0], "rhythm.steps", 64),                     # out of range
            Patch(ids[0], "rhythm.lane.melody.template", "M&Q8"),  # unknown enum for lane
            Patch(ids[0], "rhythm.lane.counter.chance", 0.3),      # valid
        ))
    rev = BadReviewer(make)
    r = run("rhythm", active, reviewer=rev)
    assert r.status is GenerationStatus.READY
    reasons = r.diagnostics["rejectedPatches"]
    assert len(reasons) >= 3
    assert hashing.pitch_sha256(r.snapshot) == hashing.pitch_sha256(active)
    patched = [c for c in r.diagnostics["candidates"] if c["parent"]]
    assert patched and all(c["parent"] in rev.seen[0] for c in patched[:1])


def test_valid_patch_is_applied_and_rescored(active):
    target = {}

    def make(ids):
        target.setdefault("id", ids[-1])
        return Review(ranked_candidate_ids=(ids[-1],),
                      patches=(Patch(ids[-1], "rhythm.lane.counter.chance", 0.0),))
    r = run("rhythm", active, reviewer=BadReviewer(make), limits=Limits(max_rounds=1))
    child = [c for c in r.diagnostics["candidates"] if c["parent"] == target["id"]]
    assert len(child) == 1 and child[0]["score"] is not None


def test_fabricated_candidate_ids_ignored(active):
    def make(ids):
        return Review(ranked_candidate_ids=("fake-99", "r9-99") + tuple(ids),
                      patches=(Patch("fake-99", "rhythm.lane.counter.chance", 0.5),))
    r = run("rhythm", active, reviewer=BadReviewer(make))
    assert r.status is GenerationStatus.READY
    assert "fake-99" in r.diagnostics["ignoredRankIds"]
    assert not any(c["parent"] == "fake-99" for c in r.diagnostics["candidates"])
    assert any(p["reason"] == "unknown candidate id" for p in r.diagnostics["rejectedPatches"])
    for c in r.diagnostics["candidates"]:
        assert abs(c["bonus"]) <= 0.05 + 1e-12


def test_empty_rank_is_tolerated(active):
    r = run("melody", active, reviewer=BadReviewer(lambda ids: Review(ranked_candidate_ids=())))
    assert r.status is GenerationStatus.READY


# --- cancellation / deadline ---------------------------------------------------------
def test_cancel_before_start(active):
    ev = threading.Event()
    ev.set()
    r = run("composition", active, cancel=ev)
    assert r.status is GenerationStatus.CANCELED and r.snapshot is None


def test_cancel_midway(active):
    calls = {"n": 0}

    def cancel():
        calls["n"] += 1
        return calls["n"] > 5
    r = run("composition", active, cancel=cancel)
    assert r.status is GenerationStatus.CANCELED and r.snapshot is None
    assert r.diagnostics.get("evaluated") is None


def test_deadline_exceeded(active):
    t = {"now": 0.0}

    def clock():
        t["now"] += 1.0
        return t["now"]
    r = run("composition", active, clock=clock, limits=Limits(deadline_s=10.0))
    assert r.status is GenerationStatus.ERROR and r.snapshot is None
    assert "deadline" in r.diagnostics["error"]


def test_slow_provider_response_discarded_then_retried(active):
    t = {"now": 0.0}

    class SlowOnce(LocalPlanner):
        calls = 0

        def plan(self, *a):
            SlowOnce.calls += 1
            if SlowOnce.calls == 1:
                t["now"] += 11.0
            return super().plan(*a)
    r = run("rhythm", active, planner=SlowOnce(), clock=lambda: t["now"])
    assert SlowOnce.calls == 2
    assert r.status is GenerationStatus.READY


# --- misc --------------------------------------------------------------------------
def test_invalid_request_kind(active):
    r = generate({"kind": "drums", "requestId": RID}, active, LocalPlanner(), LocalReviewer())
    assert r.status is GenerationStatus.ERROR


def test_all_pitch_degrees_disabled_disables_generation(active):
    r = run("melody", active, req=request("melody", settings={"pitchMask": [False] * 7}))
    assert r.status is GenerationStatus.ERROR


def test_reveal_phase_recorded_and_affects_transition(active):
    a = run("melody", active, req=request("melody", revealPhaseTick=0))
    b = run("melody", active, req=request("melody", earliestRevealTick=15360 * 3 + 1920))
    assert a.diagnostics["revealPhase"] == 0 and b.diagnostics["revealPhase"] == 1920


def test_user_masks_survive(active):
    masks = {"counter": [False, False, False, False], "melody": [True, True, False, True]}
    r = run("composition", active, req=request("composition", settings={"restMasks": masks}))
    assert r.status is GenerationStatus.READY
    evs = render_mod.render(r.snapshot)
    assert not any(e.lane is Lane.COUNTER for e in evs)
    assert not any(e.lane is Lane.MELODY and 7680 <= e.tick < 11520 for e in evs)


def test_active_snapshot_not_mutated(active):
    snap = replace(active)
    before = hashing.full_sha256(snap)
    for kind in ("rhythm", "melody", "composition"):
        run(kind, snap)
    assert hashing.full_sha256(snap) == before


def test_providers_never_see_active_snapshot(active):
    seen = []

    class Spy(LocalPlanner):
        def plan(self, request, allowed, limits):
            seen.append(request)
            return super().plan(request, allowed, limits)
    req = request("melody", activeSnapshot={"bank": [60] * 1536}, settings={"customGenre": ""})
    r = run("melody", active, planner=Spy(), req=req)
    assert r.status is GenerationStatus.READY
    assert "activeSnapshot" not in seen[0]
    assert seen[0]["settings"]["scale"] == list(active.settings.scale)
