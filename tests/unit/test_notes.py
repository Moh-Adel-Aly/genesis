"""Simulated reference tests: held-note registry. Covers T15 (scoped note-offs,
zero outstanding state, no orphan off kills a new note) and the §4.5 rule that a
note-on never carries velocity 0."""
from genesis_core.notes import NOTE_OFF, NOTE_ON, HeldNoteRegistry, NoteKey
from genesis_core.types import Lane


def k(gen="g0", lane=Lane.MELODY, tick=0, pitch=60, v=0):
    return NoteKey(gen, lane, tick, pitch, v)


def kinds(evs):
    return [(e.kind, e.tick, e.channel, e.pitch) for e in evs]


def test_basic_on_off():
    r = HeldNoteRegistry()
    assert kinds(r.note_on(k(), 1, 60, 100, 0, 240)) == [(NOTE_ON, 0, 1, 60)]
    assert r.outstanding() == 1 and r.refcount(1, 60) == 1
    assert kinds(r.pop_due(240, inclusive=False)) == []
    assert kinds(r.pop_due(240, inclusive=True)) == [(NOTE_OFF, 240, 1, 60)]
    assert r.outstanding() == 0 and r.sounding() == ()


def test_T15_no_orphan_off_kills_new_note():
    r = HeldNoteRegistry()
    a, b = k(lane=Lane.MELODY), k(lane=Lane.COUNTER, tick=120)
    r.note_on(a, 1, 60, 100, 0, 480)
    # second identity on same channel/pitch: off-before-on on the wire
    assert kinds(r.note_on(b, 1, 60, 90, 120, 960)) == [(NOTE_OFF, 120, 1, 60), (NOTE_ON, 120, 1, 60)]
    assert r.refcount(1, 60) == 2
    # a's scheduled off at 480 must stay silent: b is still sounding
    assert r.pop_due(480, inclusive=True) == []
    assert r.refcount(1, 60) == 1
    assert kinds(r.pop_due(960, inclusive=True)) == [(NOTE_OFF, 960, 1, 60)]
    # an off for an unknown identity is never emitted
    assert r.note_off(a, 1000) == []


def test_same_identity_retrigger_ends_previous():
    r = HeldNoteRegistry()
    r.note_on(k(), 1, 60, 100, 0, 99999)
    evs = r.note_on(k(), 1, 60, 100, 15360, 15600)
    assert kinds(evs) == [(NOTE_OFF, 15360, 1, 60), (NOTE_ON, 15360, 1, 60)]
    assert r.refcount(1, 60) == 1


def test_T15_release_all_scoped_and_clears():
    r = HeldNoteRegistry()
    r.note_on(k(pitch=60), 1, 60, 100, 0, 999)
    r.note_on(k(pitch=36, lane=Lane.BASS), 3, 36, 100, 0, 999)
    r.note_on(k(pitch=60, lane=Lane.COUNTER), 1, 60, 100, 0, 999)
    evs = r.release_all(500)
    # one off per sounding (channel, pitch), sorted; nothing for channels we never used
    assert kinds(evs) == [(NOTE_OFF, 500, 1, 60), (NOTE_OFF, 500, 3, 36)]
    assert r.outstanding() == 0 and r.sounding() == ()
    assert r.pop_due(10**9, inclusive=True) == []     # scheduled offs cleared too


def test_never_velocity_zero_note_on_and_invalid_dropped():
    r = HeldNoteRegistry()
    on = r.note_on(k(), 1, 60, 0, 0, 10)[-1]
    assert on.kind == NOTE_ON and on.velocity == 1
    assert r.note_on(k(pitch=61), 1, 61, 500, 0, 10)[-1].velocity == 127
    assert r.note_on(k(pitch=200), 1, 200, 100, 0, 10) == []
    assert r.note_on(k(pitch=62), 17, 62, 100, 0, 10) == []
    assert r.dropped == 2


def test_capacity_bounded():
    r = HeldNoteRegistry(capacity=2)
    for p in range(4):
        r.note_on(k(pitch=60 + p), 1, 60 + p, 100, 0, 100)
    assert r.outstanding() == 2 and r.dropped == 2


def test_deterministic_due_order():
    r = HeldNoteRegistry()
    r.note_on(k(pitch=64), 2, 64, 100, 0, 100)
    r.note_on(k(pitch=60), 1, 60, 100, 0, 100)
    r.note_on(k(pitch=62), 1, 62, 100, 0, 50)
    assert [(e.tick, e.channel, e.pitch) for e in r.pop_due(100, True)] == [(50, 1, 62), (100, 1, 60), (100, 2, 64)]
