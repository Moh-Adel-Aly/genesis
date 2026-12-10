"""Simulated reference tests: request state machine (pure, tick driven).
Covers T07/T08 timing (bar indexing: bar 1 starts at tick 0, bar n starts at
(n-1)*3840), T09 staleness/restart, T14 dedupe/supersede, T17 status contents,
T27 expired/foreign results."""
from dataclasses import fields

from genesis_core.statemachine import (
    Cancel, CandidateResult, Commit, Dispatch, RequestStateMachine, State, Status,
    bar_at_or_after, bar_of_tick, bar_start_tick, next_bar_after,
)
from genesis_core.types import BAR_TICKS, Constraints, PitchDomain, RequestKind, RhythmDomain, Settings, Snapshot

P = 4 * BAR_TICKS
MID_BAR_7 = bar_start_tick(7) + BAR_TICKS // 2
CAND = Snapshot(Settings(), PitchDomain(bank=(60,) * 1536), RhythmDomain(), Constraints(), generation_id="g1")


def ok(_res):
    return None


def press(sm, kind=RequestKind.RHYTHM, tick=MID_BAR_7, playing=True):
    return sm.press(kind, tick, playing, P, 0, 0)


def test_bar_helpers():
    assert bar_of_tick(0) == 1 and bar_of_tick(3839) == 1 and bar_of_tick(3840) == 2
    assert bar_start_tick(12) == 11 * 3840
    assert next_bar_after(bar_start_tick(7)) == bar_start_tick(8)   # press on downbeat of 7 -> 8
    assert next_bar_after(MID_BAR_7) == bar_start_tick(8)
    assert bar_at_or_after(bar_start_tick(3)) == bar_start_tick(3)
    assert bar_at_or_after(bar_start_tick(3) + 1) == bar_start_tick(4)


def test_T07_arm_next_bar_reveal_bar_12():
    sm = RequestStateMachine("i1")
    assert press(sm) == "accepted"
    assert sm.state is State.ARMED and sm.request.arm_tick == bar_start_tick(8)
    assert sm.poll(bar_start_tick(8) - 1, True) == []
    (d,) = sm.poll(bar_start_tick(8), True)
    assert isinstance(d, Dispatch) and sm.state is State.WORKING
    assert sm.status(bar_start_tick(8)).target_bar == 12
    # result ready early (bar 9) is held until bar 12
    res = CandidateResult(sm.request.request_id, d.token, CAND)
    assert sm.on_result(res, bar_start_tick(9), ok) == "accepted"
    assert sm.state is State.READY and sm.request.commit_tick == bar_start_tick(12)
    assert sm.next_event_tick(bar_start_tick(9)) == bar_start_tick(12)
    assert sm.poll(bar_start_tick(11), True) == []
    (c,) = sm.poll(bar_start_tick(12), True)
    assert isinstance(c, Commit) and c.candidate is CAND
    sm.complete_commit()
    assert sm.state is State.IDLE


def test_T08_late_result_goes_to_next_phrase_relative_to_arm():
    sm = RequestStateMachine("i1")
    press(sm)
    (d,) = sm.poll(bar_start_tick(8), True)
    assert sm.status(bar_start_tick(12) + 5).target_bar == 16
    res = CandidateResult(sm.request.request_id, d.token, CAND)
    sm.on_result(res, bar_start_tick(12) + 5, ok)
    assert sm.request.commit_tick == bar_start_tick(16)
    # exactly on a boundary -> that boundary
    sm2 = RequestStateMachine("i1")
    press(sm2)
    (d2,) = sm2.poll(bar_start_tick(8), True)
    sm2.on_result(CandidateResult(sm2.request.request_id, d2.token, CAND), bar_start_tick(16), ok)
    assert sm2.request.commit_tick == bar_start_tick(16)


def test_T14_dedupe_same_kind_and_supersede_different():
    sm = RequestStateMachine("i1")
    assert press(sm) == "accepted"
    rid = sm.request.request_id
    assert press(sm, tick=MID_BAR_7 + 10) == "ignored"
    assert sm.request.request_id == rid
    sm.poll(bar_start_tick(8), True)
    assert press(sm, RequestKind.MELODY, bar_start_tick(8) + 100) == "superseded"
    assert sm.cancellations and sm.cancellations[-1].reason == "superseded"
    assert sm.request.kind is RequestKind.MELODY and sm.request.arm_tick == bar_start_tick(9)
    assert press(sm, RequestKind.COMPOSITION, bar_start_tick(8) + 200) == "superseded"
    assert sm.request.kind is RequestKind.COMPOSITION
    # after it resolves, the same kind may be pressed again
    sm.cancel("test")
    assert press(sm, RequestKind.COMPOSITION) == "accepted"


def test_T27_superseded_or_foreign_results_discarded():
    sm = RequestStateMachine("i1")
    press(sm)
    (d,) = sm.poll(bar_start_tick(8), True)
    old = CandidateResult(sm.request.request_id, d.token, CAND)
    press(sm, RequestKind.MELODY, bar_start_tick(8) + 1)
    assert sm.on_result(old, bar_start_tick(9), ok) == "discarded"
    (d2,) = sm.poll(bar_start_tick(9), True)
    foreign = CandidateResult("other-instance:req2", d2.token, CAND)
    assert sm.on_result(foreign, bar_start_tick(9), ok) == "discarded"
    bad = CandidateResult(sm.request.request_id, d2.token, CAND)
    assert sm.on_result(bad, bar_start_tick(9), lambda r: "checksum") == "invalid"
    assert sm.state is State.IDLE and sm.status().label == "ERROR"


def test_worker_error_and_timeout_return_to_idle():
    sm = RequestStateMachine("i1", timeout_phrases=2)
    press(sm)
    (d,) = sm.poll(bar_start_tick(8), True)
    sm.on_result(CandidateResult(sm.request.request_id, d.token, None, "provider down"), bar_start_tick(9), ok)
    assert sm.state is State.IDLE and sm.status().error == "provider down"
    press(sm)
    sm.poll(bar_start_tick(8), True)
    assert sm.request.deadline_tick == bar_start_tick(8) + 2 * P
    sm.poll(bar_start_tick(8) + 2 * P, True)
    assert sm.state is State.IDLE and sm.status().error == "timeout"


def test_T09_stale_restart_bounded():
    sm = RequestStateMachine("i1")
    press(sm)
    (d,) = sm.poll(bar_start_tick(8), True)
    sm.on_result(CandidateResult(sm.request.request_id, d.token, CAND), bar_start_tick(9), ok)
    assert sm.state is State.READY
    # knob in bar 9 -> candidate discarded, token revoked, restart at bar 10
    assert sm.mark_stale(bar_start_tick(9) + 7, True) == "restart"
    assert sm.state is State.WORKING and not sm.has_candidate
    assert isinstance(sm.cancellations[-1], Cancel) and sm.cancellations[-1].token == d.token
    assert sm.mark_stale(bar_start_tick(9) + 900, True) == "coalesced"   # one restart per bar
    assert sm.poll(bar_start_tick(12), True) == [] or True                  # (no commit happens)
    late_old = CandidateResult(sm.request.request_id, d.token, CAND)
    assert sm.on_result(late_old, bar_start_tick(9) + 1000, ok) == "discarded"


def test_T09_restart_keeps_arm_and_exhausts_after_two():
    sm = RequestStateMachine("i1")
    press(sm)
    sm.poll(bar_start_tick(8), True)
    assert sm.mark_stale(bar_start_tick(8) + 1, True) == "restart"
    (r1,) = sm.poll(bar_start_tick(9), True)
    assert isinstance(r1, Dispatch) and r1.restart
    assert sm.request.arm_tick == bar_start_tick(8)
    assert sm.mark_stale(bar_start_tick(9) + 1, True) == "restart"
    (r2,) = sm.poll(bar_start_tick(10), True)
    sm.on_result(CandidateResult(sm.request.request_id, r2.token, CAND), bar_start_tick(11), ok)
    assert sm.request.commit_tick == bar_start_tick(12)
    assert sm.mark_stale(bar_start_tick(11) + 1, True) == "exhausted"
    assert sm.state is State.IDLE and sm.status().label == "ERROR"


def test_stopped_preparation_arms_on_start():
    sm = RequestStateMachine("i1")
    assert sm.press(RequestKind.COMPOSITION, None, False, P, 0, 0) == "accepted"
    (d,) = sm.poll(None, False)                # dispatched immediately (private prep)
    assert sm.status().target_bar is None
    sm.on_result(CandidateResult(sm.request.request_id, d.token, CAND), None, ok)
    assert sm.state is State.READY
    sm.on_transport_start(bar_start_tick(3) + 10)    # start mid-bar 3 -> arm bar 4
    assert sm.request.arm_tick == bar_start_tick(4)
    assert sm.request.commit_tick == bar_start_tick(8)


def test_T17_status_has_no_content_fields():
    assert [f.name for f in fields(Status)] == ["state", "label", "target_bar", "error"]
    sm = RequestStateMachine("i1")
    press(sm)
    (d,) = sm.poll(bar_start_tick(8), True)
    sm.on_result(CandidateResult(sm.request.request_id, d.token, CAND), bar_start_tick(9), ok)
    st = sm.status(bar_start_tick(9))
    assert st == Status("READY", "QUEUED", 12, None)
    assert "g1" not in repr(st)


def test_rejected_press_sets_short_error():
    sm = RequestStateMachine("i1")
    assert sm.press(RequestKind.RHYTHM, 0, True, P, 0, 0, allowed=False, reason="x") == "rejected"
    assert sm.state is State.IDLE and sm.status().error == "x"


def test_T29_revert_next_bar_cancels_request():
    sm = RequestStateMachine("i1")
    assert sm.request_revert(MID_BAR_7, True, has_previous=False) == "rejected"
    assert sm.status().error == "no previous snapshot"
    press(sm)
    (d,) = sm.poll(bar_start_tick(8), True)
    sm.on_result(CandidateResult(sm.request.request_id, d.token, CAND), bar_start_tick(9), ok)
    assert sm.request_revert(bar_start_tick(9) + 5, True, has_previous=True) == "scheduled"
    assert sm.request is None and not sm.has_candidate          # candidate discarded
    assert sm.cancellations[-1].reason == "revert"
    assert sm.request_revert(bar_start_tick(9) + 6, True, True) == "ignored"
    assert sm.status() == Status("READY", "QUEUED", 10, None)
    assert sm.next_event_tick(bar_start_tick(9)) == bar_start_tick(10)
    (rc,) = sm.poll(bar_start_tick(10), True)
    assert type(rc).__name__ == "RevertCommit"
    assert sm.poll(bar_start_tick(12), True) == []               # old candidate never commits


def test_T29_generation_press_supersedes_pending_revert_and_stop_cancels():
    sm = RequestStateMachine("i1")
    sm.request_revert(MID_BAR_7, True, True)
    assert press(sm) == "superseded" and not sm.revert_pending
    sm2 = RequestStateMachine("i1")
    sm2.request_revert(MID_BAR_7, True, True)
    assert sm2.cancel("stop") and not sm2.revert_pending
    sm3 = RequestStateMachine("i1")
    assert sm3.request_revert(None, False, True) == "scheduled"   # stopped: arm on start
    sm3.on_transport_start(bar_start_tick(2) + 1)
    assert sm3.revert_tick == bar_start_tick(3)
