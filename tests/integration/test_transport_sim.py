"""Simulated reference tests (no host): block-based transport engine.

Covers T07, T08, T09, T11, T14, T15, T17, T18, T21, T23, T27, T28, T29, T30.
Bar indexing: bar 1 starts at song tick 0; bar n starts at (n-1)*3840
(``statemachine.bar_start_tick``). A press mid-bar 7 arms at bar 8 and reveals
at bar 12.

Most tests inject a small fake renderer so they do not depend on the engine
package; the last tests use the real ``render``/``starter`` when present.
"""
from dataclasses import replace

import pytest

from genesis_core.controls import REASON_NO_PREVIOUS, REASON_STRUCTURAL
from genesis_core.notes import NOTE_OFF, NOTE_ON
from genesis_core.statemachine import CandidateResult, bar_start_tick
from genesis_core.transport import (
    Engine, ScriptedWorker, TransportEvent as TE, latency_samples, payload_checksum, simulate,
)
from genesis_core.triggers import knob_to_pulses
from genesis_core.types import (
    BAR_TICKS, CELLS_PER_BAR, DIVISION_TICKS, Constraints, EffectiveControls, Lane, NoteEvent,
    PitchDomain, RequestKind, RhythmDomain, Settings, Snapshot, phrase_ticks,
)

BLOCK = 256
MID7 = bar_start_tick(7) + BAR_TICKS // 2


# --- fixtures -----------------------------------------------------------------

def euclid(n, p, r):
    return [(((i - r) % n) * p) % n < p for i in range(n)]


def fake_render(snapshot, controls=None, start=0, end=None):
    """Tiny deterministic 4-lane renderer honoring controls, activity and rest masks."""
    c = controls or EffectiveControls()
    r = snapshot.rhythm
    steps = c.steps or r.steps
    pulses = r.pulses if c.density is None else knob_to_pulses(c.density, steps)
    rot = c.rotation if c.rotation is not None else min(r.rotation, steps - 1)
    div = DIVISION_TICKS[c.division] if c.division else r.division_ticks
    B = phrase_ticks(snapshot.settings.phrase_bars)
    pat = euclid(steps, pulses, rot)
    ch = snapshot.constraints.channels
    bank = snapshot.pitch.bank
    rest = snapshot.constraints.rest_masks
    act = {Lane.BASS: c.bass_activity, Lane.PAD: c.pad_activity, Lane.COUNTER: c.counter_activity}

    def plays(lane, t):
        a = act.get(lane)
        if a is not None and a <= 0:
            return False
        m = rest.get(lane)
        return not m or m[(t // BAR_TICKS) % len(m)]

    evs = []
    for t in range(0, B, div):
        if not pat[(t // div) % steps]:
            continue
        p = bank[(t // 10) % len(bank)]
        spec = [(Lane.MELODY, True, 0, max(10, int(0.7 * div))),
                (Lane.BASS, t % 480 == 0, -24, 312),
                (Lane.PAD, t % 960 == 0, -12, 864),
                (Lane.COUNTER, t % BAR_TICKS == 0, 12, 144)]
        for lane, ok, tr, dur in spec:
            if ok and plays(lane, t):
                evs.append(NoteEvent(t, min(dur, B - t), p + tr, 100, lane, ch[lane]))
    end = B if end is None else end
    return [e for e in evs if start <= e.tick < end]


def mk(gen="g0", pitch=60, pulses=7, settings=Settings(), constraints=None, force=()):
    return Snapshot(settings, PitchDomain(bank=(pitch,) * (settings.phrase_bars * CELLS_PER_BAR)),
                    RhythmDomain(pulses=pulses, force_steps=force),
                    constraints or Constraints(), generation_id=gen)


def make_candidate(job):
    b = job.base
    gid = f"{job.request_id}#{job.token}"
    if job.kind is RequestKind.RHYTHM:
        pulses = 5 if job.hints.density is None else knob_to_pulses(job.hints.density, b.rhythm.steps)
        return replace(b, rhythm=replace(b.rhythm, pulses=pulses), settings=job.settings,
                       generation_id=gid, request_id=job.request_id)
    if job.kind is RequestKind.MELODY:
        return replace(b, pitch=replace(b.pitch, bank=(72,) * len(b.pitch.bank)),
                       settings=job.settings, generation_id=gid, request_id=job.request_id)
    s = job.settings
    return replace(b, settings=s, generation_id=gid, request_id=job.request_id,
                   pitch=replace(b.pitch, bank=(67,) * (s.phrase_bars * CELLS_PER_BAR)),
                   rhythm=replace(b.rhythm, pulses=9))


def press(tick, action="action.ai_rhythm"):
    return [TE("param", tick, action, 1.0), TE("param", tick + 1, action, 0.0)]


def knob(tick, pid, v):
    return TE("param", tick, pid, v)


def ons(evs):
    return [e for e in evs if e.kind == NOTE_ON]


def gen_of(e):
    return e.key.generation_id


def check_stream(evs, final_empty=False, monotone=True):
    """Wire validity: no stacked ons, no orphan offs, velocity 1..127, samples monotone."""
    sounding = set()
    last = -1
    for e in evs:
        cp = (e.channel, e.pitch)
        assert 1 <= e.channel <= 16 and 0 <= e.pitch <= 127
        if e.kind == NOTE_ON:
            assert cp not in sounding, f"stacked note-on {e}"
            assert 1 <= e.velocity <= 127
            sounding.add(cp)
        else:
            assert cp in sounding, f"orphan note-off {e}"
            sounding.discard(cp)
        assert e.sample >= last or not monotone
        last = e.sample
    if final_empty:
        assert not sounding
    return sounding


def engine(snapshot=None, **kw):
    return Engine(snapshot or mk(), fake_render, **kw)


def run(eng, end, events=(), worker=None, start=0, play=True):
    evs = ([TE("play", start)] if play else []) + list(events)
    return simulate(eng, start, end, BLOCK, evs, worker)


# --- T07 / T08 ----------------------------------------------------------------

def test_T07_press_mid_bar_7_swaps_exactly_at_bar_12():
    eng, w = engine(), ScriptedWorker(make_candidate, delay_ticks=0)   # ready early
    evs = run(eng, bar_start_tick(14), press(MID7), w)
    b12 = bar_start_tick(12)
    assert [(t, k) for t, _, k in eng.commits] == [(b12, "rhythm")]
    assert len(w.jobs) == 1 and w.jobs[0].dispatch_tick == bar_start_tick(8)
    new_gen = eng.commits[0][1]
    for e in ons(evs):
        assert (gen_of(e) == new_gen) == (e.tick >= b12)
    first_new = {e.lane for e in ons(evs) if e.tick == b12}
    assert first_new == set(Lane)                       # all four lanes swap together
    at = [e for e in evs if e.tick == b12]
    assert [e.kind for e in at] == sorted((e.kind for e in at), key=lambda k: k != NOTE_OFF)
    assert eng.origin == b12 and eng.phrase_position(b12) == 0
    check_stream(evs)


def test_T07_status_target_bar_while_waiting():
    eng, w = engine(), ScriptedWorker(make_candidate)
    run(eng, bar_start_tick(10), press(MID7), w)
    st = eng.status()
    assert (st.state, st.label, st.target_bar, st.error) == ("READY", "QUEUED", 12, None)


def test_T08_late_result_commits_bar_16_without_gap():
    eng = engine()
    w = ScriptedWorker(make_candidate, delay_ticks=5 * BAR_TICKS)     # ready in bar 13
    evs = run(eng, bar_start_tick(18), press(MID7), w)
    assert [t for t, _, _ in eng.commits] == [bar_start_tick(16)]
    old = [e for e in ons(evs) if e.lane is Lane.MELODY and gen_of(e) == "g0"]
    for bar in range(1, 16):        # old music continues every bar through bar 15
        assert any(bar_start_tick(bar) <= e.tick < bar_start_tick(bar + 1) for e in old)
    assert all(e.tick >= bar_start_tick(16) for e in ons(evs) if gen_of(e) != "g0")
    check_stream(evs)


# --- T09 ----------------------------------------------------------------------

def test_T09_knob_while_ready_rejects_stale_and_preserves_change():
    eng, w = engine(), ScriptedWorker(make_candidate)
    t_knob = bar_start_tick(9) + 1000
    evs = run(eng, bar_start_tick(14), press(MID7) + [knob(t_knob, "rhythm.density", 0.0)], w)
    # knob applied at next master step boundary (1/16 = 240 ticks)
    apply = bar_start_tick(9) + 1200
    assert not [e for e in ons(evs) if apply <= e.tick < bar_start_tick(12)]
    assert [e for e in ons(evs) if bar_start_tick(9) <= e.tick < apply]
    # stale candidate discarded; restart dispatched at bar 10 with the latest hint
    assert len(w.jobs) == 2 and w.jobs[1].restart and w.jobs[1].dispatch_tick == bar_start_tick(10)
    assert w.jobs[1].hints.density == 0.0
    assert any(c.token == w.jobs[0].token for c in w.cancels)
    # restart keeps the arm grid: commit at bar 12 of the restarted (reviewed) candidate
    assert eng.commits == [(bar_start_tick(12), f"{w.jobs[1].request_id}#{w.jobs[1].token}", "rhythm")]
    assert not ons([e for e in evs if e.tick >= bar_start_tick(12)])   # performer's silence kept
    check_stream(evs)


def test_T09_restart_budget_exhausted_requires_fresh_press():
    eng, w = engine(), ScriptedWorker(make_candidate)
    ks = [knob(bar_start_tick(b) + 10, "lane.pad.activity", v) for b, v in ((9, .1), (10, .2), (11, .3))]
    run(eng, bar_start_tick(14), press(MID7) + ks, w)
    assert eng.commits == []
    assert eng.status().label == "ERROR" and eng.status().error == "controls changed; press again"
    assert eng.controls.overrides()["lane.pad.activity"] == .3


# --- T11 ----------------------------------------------------------------------

def test_T11_density_activity_and_rest_mask_suppress_only_note_ons():
    eng = engine()
    rest = Constraints(rest_masks={Lane.BASS: (True, True, False, True)})
    evs = run(eng, bar_start_tick(9), [
        knob(bar_start_tick(1) + 500, "lane.pad.activity", 0.0),
        TE("constraints", bar_start_tick(1) + 700, payload=rest),
        knob(bar_start_tick(5) + 100, "rhythm.density", 0.0),
        knob(bar_start_tick(7) + 100, "rhythm.density", 7 / 16),
        TE("stop", bar_start_tick(9) - 1),
    ])
    on = ons(evs)
    assert not [e for e in on if e.lane is Lane.PAD and e.tick >= 720]
    bass_bar3 = [e for e in on if e.lane is Lane.BASS and bar_start_tick(3) <= e.tick < bar_start_tick(4)]
    assert not bass_bar3 and [e for e in on if e.lane is Lane.BASS and e.tick >= bar_start_tick(4)]
    assert not [e for e in on if bar_start_tick(5) + 240 <= e.tick < bar_start_tick(7) + 240]
    # time kept running: resumed notes land on the original phase grid
    resumed = [e for e in on if e.lane is Lane.MELODY and e.tick >= bar_start_tick(7) + 240]
    pat = euclid(16, 7, 0)
    assert resumed and all(pat[((e.tick % 15360) // 240) % 16] for e in resumed)
    check_stream(evs, final_empty=True)              # held notes all released


# --- T14 ----------------------------------------------------------------------

def test_T14_rapid_cc_one_job_dedupe_and_supersede():
    eng, w = engine(), ScriptedWorker(make_candidate, delay_ticks=10 * BAR_TICKS)
    bounce = [TE("param", MID7 + i, "action.ai_rhythm", v) for i, v in enumerate([1, 1, 1, .9, 1])]
    again = press(MID7 + 600)                              # deliberate re-press, same action
    later = press(bar_start_tick(8) + 100, "action.new_melody") + \
        press(bar_start_tick(9) + 100, "action.new_composition")
    run(eng, bar_start_tick(11), bounce + [TE("param", MID7 + 300, "action.ai_rhythm", 0)] + again + later, w)
    kinds = [j.kind for j in w.jobs]
    assert kinds == [RequestKind.RHYTHM, RequestKind.MELODY, RequestKind.COMPOSITION]
    assert ("press", "ignored") in eng.outcomes
    assert [c.reason for c in w.cancels] == ["superseded", "superseded"]
    assert eng.sm.request.kind is RequestKind.COMPOSITION


# --- T15 ----------------------------------------------------------------------

def test_T15_zero_outstanding_after_reveal_stop_seek_wrap():
    eng, w = engine(), ScriptedWorker(make_candidate)
    out = run(eng, bar_start_tick(12) + 100, press(MID7), w)
    assert eng.commits
    assert eng.notes.outstanding() <= 4                  # only new-generation notes
    assert all(k.generation_id != "g0" for k in eng.notes._held)
    # implicit seek (block discontinuity)
    out += eng.process(bar_start_tick(3) + 37, bar_start_tick(3) + 300)
    # loop wrap back to bar 1
    out += eng.process(0, 200, [TE("loop_wrap", 0)])
    out += eng.process(200, 400)
    out += eng.process(400, 600, [TE("stop", 450)])
    assert eng.notes.outstanding() == 0 and eng.wire_sounding() == ()
    check_stream(out, final_empty=True, monotone=False)


def test_T15_no_orphan_off_with_shared_channel_pitch():
    def overlap(snapshot, controls=None, start=0, end=None):
        return [NoteEvent(0, 1000, 60, 100, Lane.MELODY, 1), NoteEvent(240, 200, 60, 90, Lane.COUNTER, 1),
                NoteEvent(480, 100, 60, 80, Lane.PAD, 1)]
    eng = Engine(mk(), overlap)
    out = run(eng, 2 * phrase_ticks(4))
    check_stream(out)
    # wire: on@0, off+on@240 (retrigger), off+on@480; the counter's off@440 and the
    # pad's off@580 are silent because the melody identity still holds (1, 60);
    # the last holder's off@1000 ends the sounding note.
    first = [(e.kind, e.tick) for e in out if e.tick < 2000]
    assert first == [(NOTE_ON, 0), (NOTE_OFF, 240), (NOTE_ON, 240), (NOTE_OFF, 480), (NOTE_ON, 480), (NOTE_OFF, 1000)]


# --- T17 ----------------------------------------------------------------------

def strip(evs):
    return [(e.kind, e.tick, e.channel, e.pitch, e.velocity, e.sample) for e in evs]


def test_T17_staged_candidate_is_invisible_until_commit():
    ref = engine()
    blind, w = engine(), ScriptedWorker(make_candidate)
    end = bar_start_tick(12)
    a = run(ref, end)
    b = run(blind, end, press(MID7), w)
    assert blind.sm.has_candidate and blind.status().label == "QUEUED"
    assert strip(a) == strip(b)
    assert ref.display_parameters() == blind.display_parameters()
    st = blind.status()
    assert set(vars(st)) == {"state", "label", "target_bar", "error"}
    gid = w.jobs[0].request_id
    assert gid not in repr(st) and "pulses" not in repr(st)


# --- T18 ----------------------------------------------------------------------

def test_T18_structural_edit_while_playing():
    ref, eng = engine(), engine()
    w = ScriptedWorker(make_candidate)
    edit = [TE("settings", bar_start_tick(2) + 5, payload={"root": 2, "genre": "Trance"})]
    a = run(ref, bar_start_tick(6))
    b = run(eng, bar_start_tick(6), edit + press(bar_start_tick(3) + 9), w)
    assert strip(a) == strip(b)                              # current bank unchanged
    assert eng.settings.active.root == 0 and eng.settings.pending.root == 2
    assert eng.status().error == REASON_STRUCTURAL and not w.jobs
    more = press(bar_start_tick(6) + 9, "action.new_composition")
    simulate(eng, bar_start_tick(6), bar_start_tick(12), BLOCK, more, w)
    assert w.jobs[0].settings.root == 2 and w.jobs[0].settings.genre == "Trance"
    assert eng.commits and eng.commits[0][0] == bar_start_tick(11)
    assert eng.active.settings.root == 2 and not eng.settings.structural_mismatch()


# --- T21 ----------------------------------------------------------------------

def test_T21_offline_bounce_deterministic_with_tempo_changes():
    tempo = [TE("tempo", bar_start_tick(2), bpm=150.0), TE("tempo", bar_start_tick(4) + 960, bpm=90.0)]
    runs = []
    for _ in range(2):
        eng = engine(offline=True)
        w = ScriptedWorker(make_candidate)
        runs.append(run(eng, bar_start_tick(9), tempo + press(MID7 - BAR_TICKS * 5), w))
        assert not w.jobs and not eng.commits and eng.status().error == "offline bounce"
    assert strip(runs[0]) == strip(runs[1])
    plain = run(engine(offline=True), bar_start_tick(9))
    assert [(e.kind, e.tick, e.pitch) for e in runs[0]] == [(e.kind, e.tick, e.pitch) for e in plain]

    def expected(t):     # 48 kHz: 25 samples/tick @120, 20 @150, 100/3 @90
        b2, b4 = bar_start_tick(2), bar_start_tick(4) + 960
        if t < b2:
            return t * 25
        if t < b4:
            return b2 * 25 + (t - b2) * 20
        return b2 * 25 + (b4 - b2) * 20 + ((t - b4) * 100) // 3
    assert all(e.sample == expected(e.tick) for e in runs[0])
    assert all(0 <= e.offset for e in runs[0])


# --- T23 ----------------------------------------------------------------------

def test_T23_two_instances_isolated():
    a, b = engine(instance_id="devA"), engine(instance_id="devB")
    wa, wb = ScriptedWorker(make_candidate), ScriptedWorker(make_candidate, delay_ticks=10**9)
    run(a, bar_start_tick(9), press(MID7), wa)
    run(b, bar_start_tick(9), press(MID7, "action.new_melody"), wb)
    assert wa.jobs[0].request_id.startswith("devA:") and wb.jobs[0].request_id.startswith("devB:")
    # cross-deliver A's result into B: rejected, B untouched
    job = wa.jobs[0]
    snap = make_candidate(job)
    b.result_queue.push(CandidateResult(job.request_id, wb.jobs[0].token, snap, None, payload_checksum(snap)))
    simulate(b, bar_start_tick(9), bar_start_tick(13), BLOCK, (), None)
    assert b.commits == [] and b.active.generation_id == "g0"
    simulate(a, bar_start_tick(9), bar_start_tick(13), BLOCK, (), wa)
    assert len(a.commits) == 1 and b.sm.request.kind is RequestKind.MELODY


# --- T27 ----------------------------------------------------------------------

@pytest.mark.parametrize("corrupt,expect", [
    (lambda r: replace(r, checksum="deadbeef"), "invalid candidate"),
    (lambda r: replace(r, snapshot=None, error="disconnect"), "disconnect"),
    (lambda r: replace(r, snapshot=replace(r.snapshot, pitch=replace(r.snapshot.pitch, bank=(1,) * 3)),
                       checksum=payload_checksum(replace(r.snapshot, pitch=replace(r.snapshot.pitch, bank=(1,) * 3)))),
     "invalid candidate"),
])
def test_T27_payload_failures_keep_active_state(corrupt, expect):
    ref = engine()
    eng, w = engine(), ScriptedWorker(make_candidate, corrupt=corrupt)
    a = run(ref, bar_start_tick(14))
    b = run(eng, bar_start_tick(14), press(MID7), w)
    assert eng.commits == [] and eng.active.generation_id == "g0"
    assert eng.status().error == expect
    assert strip(a) == strip(b)                         # playback never interrupted


def test_T27_full_queue_and_expired_results():
    eng = engine(result_capacity=2)
    w = ScriptedWorker(make_candidate, delay_ticks=10**9)
    run(eng, bar_start_tick(9), press(MID7), w)
    job = w.jobs[0]
    junk = CandidateResult(job.request_id, 999, None, "x")
    assert eng.result_queue.push(junk) and eng.result_queue.push(junk)
    assert not eng.result_queue.push(junk) and eng.result_queue.rejected == 1
    simulate(eng, bar_start_tick(9), bar_start_tick(10), BLOCK)
    assert eng.status().state == "WORKING" and eng.active.generation_id == "g0"   # expired tokens ignored
    # worker error (exception) -> ERROR, bank kept
    eng2 = engine()
    def boom(job):
        raise RuntimeError("provider timeout")
    run(eng2, bar_start_tick(13), press(MID7), ScriptedWorker(boom))
    assert eng2.status().error == "provider timeout" and eng2.commits == []


def test_T27_rhythm_request_may_not_change_pitch():
    def bad(job):
        c = make_candidate(job)
        return replace(c, pitch=replace(c.pitch, bank=(61,) * len(c.pitch.bank)))
    eng = engine()
    run(eng, bar_start_tick(13), press(MID7), ScriptedWorker(bad))
    assert eng.commits == [] and eng.status().error == "invalid candidate"


# --- T28 ----------------------------------------------------------------------

def test_T28_forced_steps_and_masks_survive_and_live_edits_stay_blind():
    base = mk(force=(0, 1, 0, 0, -1), constraints=Constraints(pitch_mask=(True,) * 6 + (False,)))
    def drop_force(job):
        c = make_candidate(job)
        return replace(c, rhythm=replace(c.rhythm, force_steps=()))
    eng = engine(base)
    run(eng, bar_start_tick(13), press(MID7), ScriptedWorker(drop_force))
    assert eng.commits == [] and eng.status().error == "invalid candidate"

    eng2, w = engine(base), ScriptedWorker(make_candidate)
    run(eng2, bar_start_tick(13), press(MID7), w)
    assert eng2.active.rhythm.force_steps == (0, 1, 0, 0, -1)
    assert eng2.active.constraints == base.constraints

    # live mask edit while a candidate is staged: stale, nothing disclosed
    ref = engine(base)
    eng3, w3 = engine(base), ScriptedWorker(make_candidate)
    edit = TE("constraints", bar_start_tick(10) + 5, payload=Constraints(pitch_mask=(True,) * 7))
    a = run(ref, bar_start_tick(12), [TE("constraints", bar_start_tick(10) + 5, payload=edit.payload)])
    b = run(eng3, bar_start_tick(12), press(MID7) + [edit], w3)
    assert strip(a) == strip(b)
    assert len(w3.jobs) == 2 and w3.jobs[1].constraints == edit.payload
    assert set(vars(eng3.status())) == {"state", "label", "target_bar", "error"}


# --- T29 Revert ------------------------------------------------------------------

def test_T29_revert_swaps_next_bar_and_back():
    eng, w = engine(), ScriptedWorker(make_candidate)
    evs = run(eng, bar_start_tick(18),
              press(MID7) + press(bar_start_tick(13) + 777, "action.revert")
              + press(bar_start_tick(15) + 3839 - 2, "action.revert")
              + [knob(bar_start_tick(12) + 5, "lane.bass.activity", 0.4)], w)
    g1 = eng.commits[0][1]
    assert [(t, g, k) for t, g, k in eng.commits] == [
        (bar_start_tick(12), g1, "rhythm"), (bar_start_tick(14), "g0", "revert"),
        (bar_start_tick(16), g1, "revert")]
    for e in ons(evs):
        expect = "g0" if e.tick < bar_start_tick(12) or bar_start_tick(14) <= e.tick < bar_start_tick(16) else g1
        assert gen_of(e) == expect
    assert {e.lane for e in ons(evs) if e.tick == bar_start_tick(14)} == set(Lane)
    assert eng.controls.overrides()["lane.bass.activity"] == 0.4     # overrides stay latched
    assert len(w.jobs) == 1                                          # never calls the worker
    check_stream(evs)


def test_T29_revert_cancels_in_flight_and_unavailable_without_previous():
    eng = engine()
    run(eng, bar_start_tick(3), press(bar_start_tick(2) + 5, "action.revert"))
    assert eng.commits == [] and eng.status().error == REASON_NO_PREVIOUS

    prev = mk("g-old", pitch=55)
    eng2 = Engine(mk("g-now"), fake_render, previous=prev)       # e.g. after project reopen
    w = ScriptedWorker(make_candidate, delay_ticks=BAR_TICKS)
    evs = run(eng2, bar_start_tick(16), press(MID7) + press(bar_start_tick(9) + 100, "action.revert"), w)
    assert [(t, g) for t, g, _ in eng2.commits] == [(bar_start_tick(10), "g-old")]
    assert w.cancels and w.cancels[0].reason == "revert"
    assert eng2.previous.generation_id == "g-now"
    check_stream(evs)


# --- T30 latency offsets -----------------------------------------------------------

OFFS = {Lane.MELODY: -100, Lane.BASS: 0, Lane.PAD: 50, Lane.COUNTER: 0}


def by_identity(evs):
    out = {}
    for e in evs:
        k = (e.kind, e.tick, e.channel, e.pitch)
        assert k not in out
        out[k] = e
    return out


@pytest.mark.parametrize("bpm", [120.0, 150.0])
def test_T30_offsets_shift_only_samples(bpm):
    k = Constraints(latency_offsets_ms=OFFS)
    ref = Engine(mk(), fake_render, bpm=bpm)
    eng = Engine(mk(constraints=k), fake_render, bpm=bpm)
    extra = [TE("tempo", bar_start_tick(5), bpm=bpm * 0.8)]
    a = run(ref, bar_start_tick(9), extra)
    b = run(eng, bar_start_tick(9), extra)
    check_stream(b)
    edge = bar_start_tick(9) - 400       # lookahead/delay legitimately crosses the run end
    A = by_identity([e for e in a if e.tick < edge])
    Bm = by_identity([e for e in b if e.tick < edge])
    assert set(A) == set(Bm)                                     # ticks/pitches unchanged
    exp = {lane: latency_samples(ms, 48000) for lane, ms in OFFS.items()}
    assert exp[Lane.MELODY] == -4800 and exp[Lane.PAD] == 2400
    window = range(bar_start_tick(5) - 400, bar_start_tick(5) + 400)   # early-sent across the change
    checked = 0
    for key, e in Bm.items():
        if e.tick < BAR_TICKS or e.tick in window:
            continue
        assert e.sample - A[key].sample == exp[e.lane], (e, A[key])
        checked += 1
    assert checked > 100


def test_T30_no_early_old_event_after_commit_or_stop_and_no_stuck_notes():
    k = Constraints(latency_offsets_ms=OFFS)
    eng, w = Engine(mk(constraints=k), fake_render), ScriptedWorker(make_candidate)
    evs = run(eng, bar_start_tick(14), press(MID7) + [TE("stop", bar_start_tick(14) - 100)], w)
    check_stream(evs, final_empty=True)
    g1 = eng.commits[0][1]
    for lane in Lane:
        lane_evs = [e for e in evs if e.lane is lane]
        first_new = min(e.sample for e in lane_evs if e.kind == NOTE_ON and gen_of(e) == g1)
        old = [e for e in lane_evs if e.key is not None and gen_of(e) == "g0"]
        assert max(e.sample for e in old) <= first_new
    stop_sample = eng.tempo.tick_to_sample(bar_start_tick(14) - 100)
    assert all(e.sample <= stop_sample for e in evs if e.tick >= bar_start_tick(14) - 100)
    assert eng.wire_sounding() == () and eng._outq == []


def test_T30_seek_drops_early_sent_events():
    k = Constraints(latency_offsets_ms={Lane.MELODY: -100})
    eng = Engine(mk(constraints=k), fake_render)
    out = run(eng, bar_start_tick(3))
    out += eng.process(bar_start_tick(7), bar_start_tick(8))      # implicit seek
    out += eng.process(bar_start_tick(8), bar_start_tick(8) + 512, [TE("stop", bar_start_tick(8) + 10)])
    check_stream(out, final_empty=True, monotone=False)


# --- real renderer integration (skipped if the engine package is absent) ---------

def _real():
    render = pytest.importorskip("genesis_core.render")
    starter = pytest.importorskip("genesis_core.starter")
    return render.render, starter.starter_snapshot


def test_integration_real_renderer_parity_and_T07():
    render, starter_snapshot = _real()
    snap = starter_snapshot(1)
    B = phrase_ticks(snap.settings.phrase_bars)
    eng = Engine(snap, render)
    out = simulate(eng, 0, 2 * B, 480, [TE("play", 0)])
    check_stream(out)
    want = sorted((e.tick, e.channel, e.pitch, max(1, min(127, e.velocity))) for e in render(snap))
    for k in range(2):
        got = sorted((e.tick - k * B, e.channel, e.pitch, e.velocity) for e in ons(out)
                     if k * B <= e.tick < (k + 1) * B)
        assert got == want

    def cand(job):
        b = job.base
        return replace(b, rhythm=replace(b.rhythm, pulses=max(1, b.rhythm.pulses - 2)),
                       settings=job.settings, generation_id="real-1", request_id=job.request_id)
    eng2, w = Engine(snap, render), ScriptedWorker(cand)
    out2 = simulate(eng2, 0, bar_start_tick(14), 333, [TE("play", 0)] + press(MID7), w)
    assert [t for t, _, _ in eng2.commits] == [bar_start_tick(12)]
    for e in ons(out2):
        assert (gen_of(e) == "real-1") == (e.tick >= bar_start_tick(12))
    check_stream(out2)
