"""Device button presses -> generation jobs (bridge delivery only).

The GENESIS device cannot reach the service itself. The GENESIS Bridge extension counts
rising edges of the device's AI Rhythm / New Melody / New Composition parameters and reports
them, together with the device's knob and setup values, in its ``Q`` status reply
(``slots[k].presses`` = [rhythm, melody, composition], ``slots[k].values`` = normalized 0..1).

``PressWatcher`` polls that status, and for each new press builds a request for the slot's
instance and submits it through the same validation path as ``POST /v1/jobs``. The READY
result is then delivered by ``HostDelivery`` as usual.

The service keeps no snapshot cache in the request path, so this module tracks what each
instance is playing: the bank it last committed there (persisted under
``%LOCALAPPDATA%\\GENESIS\\instances``), or the device's built-in starter bank
(``starter_snapshot(1)``) for a device that never received one. A Revert press on the device
swaps active and previous, as the device does. A project reopened with a different bank
than the one recorded here is not detectable; the next New Composition re-synchronizes.
"""
from __future__ import annotations

import json
import logging
import math
import os
import secrets
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from .logs import log_event

PPQ = 960
BAR_TICKS = 4 * PPQ
KINDS = ("rhythm", "melody", "composition")       # order of slots[k].presses

# Device parameter tables (host/nitro/genesis/build.py, same order).
GENRES = ("Melodic Techno", "Hypnotic Techno", "Minimal Techno", "Progressive House", "Deep House",
          "Organic House", "Afro House", "Trance", "Psytrance", "Breakbeat", "Drum & Bass", "Ambient",
          "Experimental", "Custom")
SCALE_NAMES = ("Natural Minor", "Major", "Dorian", "Phrygian", "Lydian", "Mixolydian", "Locrian",
               "Harmonic Minor", "Melodic Minor", "Minor Pentatonic", "Major Pentatonic", "Active scale")
SCALES: Dict[str, Tuple[int, ...]] = {
    "Natural Minor": (0, 2, 3, 5, 7, 8, 10),
    "Major": (0, 2, 4, 5, 7, 9, 11),
    "Dorian": (0, 2, 3, 5, 7, 9, 10),
    "Phrygian": (0, 1, 3, 5, 7, 8, 10),
    "Lydian": (0, 2, 4, 6, 7, 9, 11),
    "Mixolydian": (0, 2, 4, 5, 7, 9, 10),
    "Locrian": (0, 1, 3, 5, 6, 8, 10),
    "Harmonic Minor": (0, 2, 3, 5, 7, 8, 11),
    "Melodic Minor": (0, 2, 3, 5, 7, 9, 11),
    "Minor Pentatonic": (0, 3, 5, 7, 10),
    "Major Pentatonic": (0, 2, 4, 7, 9),
}
DIVISIONS = ("1/32", "1/16T", "1/16", "1/8T", "1/8", "1/4", "1/2")
PHRASES = (2, 4, 8, 16)
STEPS_RANGE = (4, 32)
ROUTING = {"melody": 1, "pad": 2, "bass": 3, "counter": 4}


def _index(v: Optional[float], n: int, default: int) -> int:
    if not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v):
        return default
    return max(0, min(n - 1, int(round(float(v) * (n - 1)))))


def _int_range(v: Optional[float], lo: int, hi: int, default: int) -> int:
    if not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v):
        return default
    return max(lo, min(hi, int(round(lo + float(v) * (hi - lo)))))


def _unit(v: Optional[float], default: float) -> float:
    if not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v):
        return default
    return max(0.0, min(1.0, float(v)))


def decode_values(values: Mapping[str, Any], active_scale: Sequence[int]) -> Dict[str, Any]:
    """Normalized device values -> request settings/controls (device defaults when missing)."""
    scale_name = SCALE_NAMES[_index(values.get("setup.scale"), len(SCALE_NAMES), 0)]
    scale = tuple(active_scale) if scale_name == "Active scale" else SCALES[scale_name]
    steps = _int_range(values.get("rhythm.steps"), *STEPS_RANGE, 16)
    return {
        "genre": GENRES[_index(values.get("setup.genre"), len(GENRES), 0)],
        "root": _int_range(values.get("setup.key"), 0, 11, 0),
        "scale": list(scale),
        "phraseBars": PHRASES[_index(values.get("setup.phrase_bars"), len(PHRASES), 1)],
        "padVoices": _int_range(values.get("setup.pad_voices"), 1, 3, 1),
        "variation": _unit(values.get("generation.variation"), 0.5),
        "controls": {
            "density": _unit(values.get("rhythm.density"), 0.4375),
            "steps": steps,
            "rotation": min(steps - 1, int(round(_unit(values.get("rhythm.rotation"), 0.0) * (steps - 1)))),
            "division": DIVISIONS[_index(values.get("rhythm.division"), len(DIVISIONS), 2)],
            "bassActivity": _unit(values.get("lane.bass.activity"), 0.65),
            "padActivity": _unit(values.get("lane.pad.activity"), 0.35),
            "counterActivity": _unit(values.get("lane.counter.activity"), 0.25),
        },
    }


def default_state_dir() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "GENESIS" / "instances"
    return Path.home() / ".config" / "genesis" / "instances"


class InstanceStore:
    """Active/previous snapshot (wire dicts) and request revision per instance, on disk."""

    def __init__(self, directory: Optional[Path] = None):
        self._dir = directory
        self._lock = threading.Lock()
        self._mem: Dict[str, Dict[str, Any]] = {}

    def _path(self, iid: str) -> Optional[Path]:
        return None if self._dir is None else self._dir / f"{iid}.json"

    def get(self, iid: str) -> Dict[str, Any]:
        with self._lock:
            if iid in self._mem:
                return self._mem[iid]
            st: Dict[str, Any] = {"active": None, "previous": None, "revision": 0}
            p = self._path(iid)
            if p is not None and p.is_file():
                try:
                    d = json.loads(p.read_text(encoding="utf-8"))
                    if isinstance(d, dict):
                        st.update({k: d.get(k) for k in ("active", "previous")})
                        st["revision"] = int(d.get("revision") or 0)
                except (OSError, ValueError, TypeError):
                    log_event("instance_state_unreadable", logging.WARNING, instanceId=iid)
            self._mem[iid] = st
            return st

    def _save(self, iid: str) -> None:
        p = self._path(iid)
        if p is None:
            return
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._mem[iid]), encoding="utf-8")
            os.replace(tmp, p)
        except OSError:
            log_event("instance_state_unwritable", logging.WARNING, instanceId=iid)

    def next_revision(self, iid: str) -> int:
        st = self.get(iid)
        with self._lock:
            st["revision"] = int(st.get("revision") or 0) + 1
            self._save(iid)
            return st["revision"]

    def committed(self, iid: str, snapshot: Mapping[str, Any],
                  initial: Optional[Mapping[str, Any]] = None) -> None:
        """``initial``: what the device played before its first delivery (becomes 'previous')."""
        st = self.get(iid)
        with self._lock:
            before = st.get("active") if st.get("active") is not None else initial
            st["previous"], st["active"] = (dict(before) if before is not None else None), dict(snapshot)
            self._save(iid)

    def reverted(self, iid: str) -> None:
        st = self.get(iid)
        with self._lock:
            if st.get("previous") is not None:
                st["previous"], st["active"] = st.get("active"), st["previous"]
                self._save(iid)


def build_request(kind: str, instance_id: str, values: Mapping[str, Any], active: Mapping[str, Any],
                  *, revision: int, beat: float, playing: bool,
                  seed: Optional[int] = None) -> Optional[Dict[str, Any]]:
    """A schema-valid request for a device press, or None when the device itself refuses
    the press (key/scale/length changed for a single-domain action: needs New Composition)."""
    from genesis_core.hashing import full_sha256
    from genesis_core.serialize import snapshot_from_dict
    from genesis_core.starter import starter_counter_mask

    snap = snapshot_from_dict(active)
    a = active["settings"]
    d = decode_values(values, a["scale"])
    if kind != "composition" and (d["root"] != a["root"] or tuple(d["scale"]) != tuple(a["scale"])
                                  or d["phraseBars"] != a["phraseBars"]):
        return None
    bars = d["phraseBars"]
    counter = list(starter_counter_mask(bars)) if bars in (2, 4) else [i % 4 == 1 for i in range(bars)]
    bar_beats = 4.0
    arm_bar = math.floor(max(0.0, beat) / bar_beats + 1e-9) + 1 if playing else math.floor(max(0.0, beat) / bar_beats + 1e-9)
    arm = int(arm_bar) * BAR_TICKS
    active_bars = int(a["phraseBars"])
    return {
        "schemaVersion": 1, "requestId": str(uuid.uuid4()), "instanceId": instance_id, "kind": kind,
        "activeRevision": revision, "controlRevision": revision, "configRevision": revision,
        "armTick": arm, "earliestRevealTick": arm + active_bars * BAR_TICKS,
        "settings": {"genre": d["genre"], "customGenre": "", "root": d["root"], "scale": d["scale"],
                     "phraseBars": bars, "variation": d["variation"],
                     "pitchMask": [True] * len(d["scale"]),
                     "restMasks": {"melody": [True] * bars, "pad": [True] * bars,
                                   "bass": [True] * bars, "counter": counter}},
        "activeSnapshotRef": full_sha256(snap), "activeSnapshot": dict(active),
        "effectiveControls": d["controls"], "locks": [],
        "seed": str(seed if seed is not None else secrets.randbits(32)),
        "padVoiceLimit": d["padVoices"], "routing": dict(ROUTING),
    }


def starter_active() -> Dict[str, Any]:
    """The bank a fresh GENESIS device plays (seed 1, default settings)."""
    from genesis_core.serialize import snapshot_to_dict
    from genesis_core.starter import starter_snapshot
    return snapshot_to_dict(starter_snapshot(1))


class PressWatcher:
    """Polls the bridge status and turns new device presses into jobs."""

    def __init__(self, delivery: Any, submit: Callable[[Dict[str, Any]], Tuple[bool, Any]], *,
                 store: Optional[InstanceStore] = None, poll_s: float = 0.15,
                 sleep: Optional[Callable[[float], None]] = None):
        self._dl = delivery
        self._submit = submit
        self._store = store or InstanceStore(default_state_dir())
        self._poll = poll_s
        self._stop = threading.Event()
        self._sleep = sleep or self._stop.wait          # stop() interrupts the wait at once
        self._seen: Dict[int, List[int]] = {}         # slot -> last press counters
        self._reverts: Dict[int, int] = {}
        self._track: Dict[int, Any] = {}              # slot -> bank index of its resolved track
        self._thread: Optional[threading.Thread] = None
        delivery.add_commit_listener(self._on_commit)

    # -- lifecycle -----------------------------------------------------------------------------
    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="genesis-press-watcher", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)

    def _loop(self) -> None:
        failures = 0
        while not self._stop.is_set():
            try:
                self.poll_once()
                failures = 0
            except Exception as exc:     # bridge away / Bitwig closed: back off, keep trying
                failures += 1
                for slot in list(self._seen):   # Bitwig/extension may restart: re-baseline after
                    self._forget(slot)
                if failures in (1, 10) or failures % 100 == 0:
                    log_event("press_watch_unavailable", logging.INFO, errorType=type(exc).__name__)
                self._sleep(min(5.0, self._poll * 2 ** min(failures, 5)))
                continue
            self._sleep(self._poll)

    # -- core ----------------------------------------------------------------------------------
    def _on_commit(self, rec: Any) -> None:
        if rec.snapshot is not None:
            self._store.committed(rec.instance_id, rec.snapshot, initial=starter_active())

    def active(self, iid: str) -> Dict[str, Any]:
        stored = self._store.get(iid).get("active")
        if stored:
            try:
                from genesis_core.serialize import snapshot_from_dict
                snapshot_from_dict(stored)            # stale or damaged file: fall back, never block
                return stored
            except Exception as exc:
                log_event("press_store_unreadable", logging.WARNING, instanceId=iid, errorType=type(exc).__name__)
        return starter_active()

    def poll_once(self) -> List[str]:
        """One status poll. Returns the request ids submitted (for tests/logs)."""
        st = self._dl.transport.status()
        submitted: List[str] = []
        instances = self._dl.slot_instances()
        for ss in st.get("slots") or []:
            if not isinstance(ss, Mapping):
                continue
            slot = ss.get("slot")
            iid = instances.get(slot)
            presses = ss.get("presses")
            if iid is None or not ss.get("ready") or not isinstance(presses, list) or len(presses) != 3:
                self._forget(slot)
                continue
            counts = [int(x) if isinstance(x, int) else 0 for x in presses]
            reverts = ss.get("revertEdges") if isinstance(ss.get("revertEdges"), int) else 0
            track = ss.get("trackIndex")
            prev, prev_rev = self._seen.get(slot), self._reverts.get(slot)
            moved = self._track.get(slot) != track
            self._seen[slot], self._reverts[slot], self._track[slot] = counts, reverts, track
            if prev is None or prev_rev is None or moved:
                continue          # first sight / slot now on another track: baseline only, no replay
            if any(c < p for c, p in zip(counts, prev)) or reverts < prev_rev:
                continue          # counters went back: extension restarted, re-baselined above
            if reverts > prev_rev:
                self._store.reverted(iid)
            new = [i for i in range(3) if counts[i] > prev[i]]
            if not new:
                continue
            kind = KINDS[max(new)]  # New Composition supersedes the single-domain actions (spec §2.2)
            try:
                rid = self._press(kind, iid, slot, ss.get("values") or {}, st)
            except Exception as exc:  # one bad slot must not block the others or the loop
                log_event("press_failed", logging.WARNING, instanceId=iid, slot=slot, kind=kind,
                          errorType=type(exc).__name__)
                rid = None
            if rid:
                submitted.append(rid)
        return submitted

    def _forget(self, slot: Any) -> None:
        self._seen.pop(slot, None)
        self._reverts.pop(slot, None)
        self._track.pop(slot, None)

    def _press(self, kind: str, iid: str, slot: int, values: Mapping[str, Any], st: Mapping[str, Any]) -> Optional[str]:
        active = self.active(iid)
        req = build_request(kind, iid, values, active, revision=self._store.next_revision(iid),
                            beat=float(st.get("beat") or 0.0), playing=bool(st.get("playing")))
        if req is None:
            log_event("press_ignored", instanceId=iid, slot=slot, kind=kind, reason="structural_change")
            return None
        ok, info = self._submit(req)
        log_event("press_submitted" if ok else "press_rejected", logging.INFO if ok else logging.WARNING,
                  instanceId=iid, slot=slot, kind=kind, requestId=req["requestId"],
                  reason=None if ok else str(info)[:200])
        return req["requestId"] if ok else None
