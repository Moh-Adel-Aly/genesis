"""Host delivery: approved snapshot -> GENESIS device in Bitwig (docs/bridge.md).

When the job coordinator marks a job READY, :class:`HostDelivery` encodes the
snapshot as a bank frame (``bank_protocol``, host/nitro/genesis-bank-spike) plus
Remote Control parameter writes and delivers it

* through the GENESIS Bridge controller extension over TCP (``bridge``, M2), or
* as MIDI note pairs to a loopMIDI port (``midi``, M1, optional ``mido``).

Safety rules (spec §3, §5.1 step 7, §8; tests T07-T10, T23, T27, T29):

* Only the job's own instance is ever addressed: instanceId -> bridge slot comes
  from configuration; an unmapped instance is never delivered (T23).
* Before every chunk, and again right before the chunk carrying COMMIT, the job
  must still be deliverable (READY, current for its instance, revisions not
  stale, not revoked). An aborted frame is closed with a deliberately invalid
  COMMIT, so the device rejects it and keeps its active bank (T10, T27).
* A job revoked after its frame was accepted but before the device's bar swap is
  retracted (a new BEGIN cancels READY on the device), the deferred parameter
  writes are dropped. A device Revert press (bridge ``revertEdges``) revokes the
  pending delivery: the candidate is never committed later (T29).
* Nothing is sent before the bridge accepted the authenticated hello; a failed
  hello is not retried in a loop.
* Bridge address must be loopback. No secrets or musical content are logged.

Timing (``reveal_bar``, needs the bridge's transport status): the spike device
swaps a received bank at its next bar line, so the frame is sent inside the bar
before the request's ``earliestRevealTick``; if that window was missed the target
moves by whole phrases (T07/T08). Seek/loop-wrap backwards or a stop while
waiting abort the delivery (spec §3 discontinuity rule). ``immediate`` sends at
once (device-held reveal, or M1 tests).
"""
from __future__ import annotations

import importlib.util
import logging
import math

import socket
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from . import bridge_protocol as bpr
from . import metrics
from .config import ServiceConfig, is_loopback_host
from .logs import log_event

PPQ = 960
# Fixed instance ids for bridge slots 1..4 when no --instance-slot mapping is given.
DEFAULT_SLOT_INSTANCES = {k: str(uuid.uuid5(uuid.NAMESPACE_URL, f"genesis://bridge/slot/{k}"))
                          for k in range(1, 5)}
SCHEMA_VERSION = 1

# delivery states (contracts/schemas/delivery_status.v1.json)
QUEUED, WAITING, SENDING, SENT, ACCEPTED = "queued", "waiting", "sending", "sent", "accepted"
COMMITTED, RETRACTED, ABORTED, FAILED = "committed", "retracted", "aborted", "failed"
FINAL = frozenset({COMMITTED, RETRACTED, ABORTED, FAILED})


def load_bank_protocol():
    """Import host/nitro/genesis-bank-spike/bank_protocol.py (the device's encoder)."""
    path = Path(__file__).resolve().parents[2] / "host" / "nitro" / "genesis-bank-spike" / "bank_protocol.py"
    spec = importlib.util.spec_from_file_location("genesis_bank_protocol", path)
    if spec is None or spec.loader is None or not path.is_file():
        raise ImportError(f"bank_protocol not found at {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


bank_protocol = load_bank_protocol()


class TransportError(Exception):
    """Retryable: connection lost, timeout, malformed reply."""


class BridgeRefused(Exception):
    """Non-retryable answer of the bridge (auth failed, unknown parameter, ...)."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


# -- bridge client -------------------------------------------------------------------------
class BridgeConnection:
    """One authenticated TCP session with the GENESIS Bridge extension."""

    def __init__(self, host: str, port: int, token: str, *, connect_timeout: float = 2.0,
                 reply_timeout: float = 2.0, connect_wait: float = bpr.CONNECT_WAIT_S,
                 socket_factory: Callable[..., Any] = socket.create_connection,
                 sleep: Callable[[float], None] = time.sleep):
        if not is_loopback_host(host):
            raise ValueError("the bridge address must be loopback")
        self._addr = (host.strip("[]"), int(port))
        self._token = token
        self._connect_timeout = connect_timeout
        self._reply_timeout = reply_timeout
        self._connect_wait = connect_wait
        self._factory = socket_factory
        self._sleep = sleep
        self._sock = None
        self._reader = bpr.ReplyReader()
        self._seq = 0
        self.authenticated = False

    def open(self) -> None:
        try:
            self._sock = self._factory(self._addr, timeout=self._connect_timeout)
        except OSError as exc:
            raise TransportError(f"connect failed: {type(exc).__name__}") from None
        # Host 2026-12-10: bytes sent before the extension installed its receive callback are lost.
        self._sleep(self._connect_wait)
        reply = self._roundtrip("H", lambda seq: bpr.hello(seq, self._token), require_auth=False)
        if not reply.get("ok") or reply.get("proto") != bpr.PROTOCOL_VERSION:
            self.close()
            raise BridgeRefused(str(reply.get("error") or "hello_refused"))
        self.authenticated = True

    def close(self) -> None:
        self.authenticated = False
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
        self._sock = None
        self._reader = bpr.ReplyReader()

    def _next_seq(self) -> int:
        self._seq = (self._seq + 1) & 0xFFFF
        return self._seq

    def _roundtrip(self, op: str, build: Callable[[int], bytes], *, require_auth: bool = True) -> Dict[str, Any]:
        if require_auth and not self.authenticated:
            raise BridgeRefused("unauthenticated")      # never send during an unauthenticated session
        if self._sock is None:
            raise TransportError("not connected")
        seq = self._next_seq()
        payload = build(seq)
        try:
            self._sock.sendall(bpr.frame(payload))
            deadline = time.monotonic() + self._reply_timeout
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TransportError("reply timeout")
                self._sock.settimeout(remaining)
                data = self._sock.recv(4096)
                if not data:
                    raise TransportError("bridge closed the connection")
                for reply in self._reader.feed(data):
                    if reply.get("seq") == seq and reply.get("op") == op:
                        return reply
        except (OSError, bpr.ProtocolError) as exc:
            self.close()
            raise TransportError(f"bridge i/o: {type(exc).__name__}") from None
        except TransportError:
            self.close()
            raise

    def request(self, op: str, build: Callable[[int], bytes]) -> Dict[str, Any]:
        reply = self._roundtrip(op, build)
        if not reply.get("ok"):
            raise BridgeRefused(str(reply.get("error") or "refused"))
        return reply


class BridgeTransport:
    """Thread-safe bridge access (one connection shared by all slot workers)."""

    name = "bridge"
    can_params = True
    has_status = True
    paced_mailbox = True     # bridge 0.3+: symbols reach the device as paced parameter batches

    def __init__(self, host: str, port: int, token: str, **conn_kw: Any):
        self._lock = threading.RLock()
        self._make = lambda: BridgeConnection(host, port, token, **conn_kw)
        self._conn: Optional[BridgeConnection] = None
        self.auth_failed = False

    def _connection(self) -> BridgeConnection:
        if self.auth_failed:
            raise BridgeRefused("bridge_auth_failed")   # no hello loop: needs a service restart
        if self._conn is None or not self._conn.authenticated:
            conn = self._make()
            try:
                conn.open()
            except BridgeRefused:
                self.auth_failed = True
                log_event("bridge_auth_failed", logging.WARNING, transport="bridge")
                raise
            self._conn = conn
            log_event("bridge_connected", transport="bridge")
        return self._conn

    def _call(self, op: str, build: Callable[[int], bytes]) -> Dict[str, Any]:
        with self._lock:
            return self._connection().request(op, build)

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
            self._conn = None

    def status(self) -> Dict[str, Any]:
        return self._call("Q", bpr.status)

    def send_notes(self, slot: int, pairs: Sequence[Tuple[int, int]]) -> None:
        self._call("N", lambda seq: bpr.notes(seq, slot, pairs))

    def send_params(self, slot: int, writes: Sequence[Tuple[str, float]], at_next_bar: bool) -> None:
        for i in range(0, len(writes), bpr.MAX_PARAMS_PER_MESSAGE):
            part = writes[i:i + bpr.MAX_PARAMS_PER_MESSAGE]
            self._call("P", lambda seq: bpr.params(seq, slot, part, at_next_bar=at_next_bar))

    def clear_deferred(self, slot: int) -> None:
        self._call("C", lambda seq: bpr.clear_deferred(seq, slot))

    def lock(self):
        return self._lock


class MidiTransport:
    """M1: note pairs to a loopMIDI output port (mido). No status, no parameters."""

    name = "midi"
    can_params = False
    has_status = False

    def __init__(self, port_name: str, *, opener: Optional[Callable[[str], Any]] = None):
        self._port_name = port_name
        self._opener = opener
        self._out = None
        self._lock = threading.RLock()

    def _port(self):
        if self._out is None:
            if self._opener is not None:
                self._out = self._opener(self._port_name)
            else:
                try:
                    import mido
                except ImportError as exc:
                    raise BridgeRefused("mido_not_installed") from exc
                names = mido.get_output_names()
                hits = [n for n in names if n == self._port_name] or \
                       [n for n in names if n.startswith(self._port_name + " ")]
                if len(hits) != 1:
                    raise TransportError("midi output port not found")
                self._out = mido.open_output(hits[0])
        return self._out

    def send_notes(self, slot: int, pairs: Sequence[Tuple[int, int]]) -> None:
        with self._lock:
            try:
                out = self._port()
                for status, d0, d1 in bank_protocol.raw_midi(pairs):
                    out.send(_midi_message(status, d0, d1))
            except (OSError, IOError) as exc:
                self.close()
                raise TransportError(f"midi: {type(exc).__name__}") from None

    def close(self) -> None:
        with self._lock:
            if self._out is not None:
                try:
                    self._out.close()
                except Exception:
                    pass
            self._out = None

    def lock(self):
        return self._lock


def _midi_message(status: int, d0: int, d1: int):
    try:
        import mido
        return mido.Message.from_bytes([status, d0, d1])
    except ImportError:
        return (status, d0, d1)


class StatusMonitor:
    """Device status notes (MIDI channel 16) from a monitor input port.

    ``feed(key, velocity)`` is called by the mido callback (or by tests)."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._cond = threading.Condition()
        self._events: List[Tuple[int, int, int]] = []     # (sequence number, key, velocity)
        self._seq = 0
        self._port = None

    @classmethod
    def open(cls, port_name: str) -> "StatusMonitor":
        import mido
        mon = cls()
        names = mido.get_input_names()
        hits = [n for n in names if n == port_name] or [n for n in names if n.startswith(port_name + " ")]
        if len(hits) != 1:
            raise TransportError("midi monitor port not found")

        def on_msg(msg):
            if msg.type == "note_on" and msg.channel == bank_protocol.STATUS_CHANNEL and msg.velocity > 0:
                mon.feed(msg.note, msg.velocity)

        mon._port = mido.open_input(hits[0], callback=on_msg)
        return mon

    def feed(self, key: int, velocity: int) -> None:
        with self._cond:
            self._seq += 1
            self._events.append((self._seq, key, velocity))
            del self._events[:-256]
            self._cond.notify_all()

    def mark(self) -> int:
        """Sequence number of the newest event; pass it as ``since`` to ignore older events."""
        with self._cond:
            return self._seq

    def wait_for(self, gen: int, codes: Sequence[int], since: int, timeout: float) -> Optional[int]:
        vel = bank_protocol.status_velocity(gen)
        end = self._clock() + timeout
        with self._cond:
            while True:
                for n, key, v in self._events:
                    if n > since and v == vel and key in codes:
                        return key
                remaining = end - self._clock()
                if remaining <= 0:
                    return None
                self._cond.wait(min(remaining, 0.05))

    def close(self) -> None:
        if self._port is not None:
            try:
                self._port.close()
            except Exception:
                pass


# -- delivery records ----------------------------------------------------------------------
@dataclass
class DeliveryRecord:
    job_id: str
    instance_id: str
    slot: Optional[int]
    transport: str
    state: str = QUEUED
    reason: str = ""
    gen: Optional[int] = None
    attempts: int = 0
    symbols: int = 0
    param_count: int = 0
    verified: bool = False
    target_beat: Optional[float] = None
    created: float = field(default_factory=time.monotonic)
    revoked: threading.Event = field(default_factory=threading.Event)
    revoke_reason: str = ""
    snapshot_hash: str = ""
    kind: str = ""
    snapshot: Optional[Dict[str, Any]] = field(default=None, repr=False)

    def view(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {"schemaVersion": SCHEMA_VERSION, "jobId": self.job_id,
                             "instanceId": self.instance_id, "transport": self.transport,
                             "state": self.state, "attempts": self.attempts, "verified": self.verified}
        if self.slot is not None:
            d["slot"] = self.slot
        if self.reason:
            d["reason"] = self.reason[:200]
        if self.snapshot_hash and self.state == COMMITTED:
            d["snapshotHash"] = self.snapshot_hash     # rate it via POST /v1/metrics/ratings
        return d


@dataclass(frozen=True)
class DeliveryPlan:
    symbols: List[Tuple[int, int]]
    writes: List[Tuple[str, float]]
    gen: int
    reveal_tick: Optional[int]
    phrase_bars: int


class DeliveryError(Exception):
    def __init__(self, state: str, reason: str):
        super().__init__(reason)
        self.state, self.reason = state, reason


class HostDelivery:
    """Delivers READY jobs to their own device instance. One worker thread per delivery."""

    def __init__(self, config: ServiceConfig, coordinator: Any, transport: Any, *,
                 monitor: Optional[StatusMonitor] = None, poll_s: float = 0.05,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
                 verify_timeout_s: float = 2.0, chunk: int = 64):
        self._cfg = config
        self._co = coordinator
        self._tx = transport
        self._mon = monitor
        self._poll = poll_s
        self._sleep = sleep
        self._clock = clock
        self._verify_timeout = verify_timeout_s
        self._chunk = chunk
        self._slots: Dict[str, int] = {iid: slot for iid, slot in config.instance_slots}
        if not self._slots and getattr(transport, "name", "") == "bridge":
            # No explicit mapping: each bridge slot k gets its own fixed instance id, so device
            # presses (press.py) work without configuration.
            self._slots = {iid: k for k, iid in DEFAULT_SLOT_INSTANCES.items()}
        self._commit_listeners: List[Callable[[DeliveryRecord], None]] = []
        if getattr(transport, "name", "") == "midi" and len(self._slots) > 1:
            raise ValueError("M1 (midi) delivery has a single note stream: map exactly one instance")
        self._lock = threading.Lock()
        self._records: Dict[str, DeliveryRecord] = {}
        self._current: Dict[str, str] = {}          # instance -> job being delivered
        self._gen = 0
        self._slot_frame: Dict[int, int] = {}        # slot -> gen of the last frame started there
        self._threads: List[threading.Thread] = []
        self._closed = False
        coordinator.add_listener(self.on_job_event)

    @property
    def transport(self) -> Any:
        return self._tx

    def slot_instances(self) -> Dict[int, str]:
        """bridge slot -> instance id."""
        return {slot: iid for iid, slot in self._slots.items()}

    def add_commit_listener(self, fn: Callable[[DeliveryRecord], None]) -> None:
        self._commit_listeners.append(fn)

    # -- events from the coordinator / API ------------------------------------------------
    def on_job_event(self, event: str, job_id: str, instance_id: str) -> None:
        if event == "ready":
            self.submit(job_id, instance_id)
        elif event in ("canceled", "failed"):
            self.revoke(job_id, instance_id, reason=event)

    def submit(self, job_id: str, instance_id: str) -> DeliveryRecord:
        slot = self._slots.get(instance_id)
        rec = DeliveryRecord(job_id, instance_id, slot, getattr(self._tx, "name", "?"))
        with self._lock:
            if self._closed:
                rec.state, rec.reason = ABORTED, "shutting_down"
                self._records[job_id] = rec
                return rec
            if job_id in self._records:
                return self._records[job_id]
            prev = self._current.get(instance_id)
            if prev and prev in self._records and self._records[prev].state not in FINAL:
                self._records[prev].revoke_reason = "superseded"
                self._records[prev].revoked.set()
            self._records[job_id] = rec
            self._current[instance_id] = job_id
            self._trim_locked()
            if slot is None:
                rec.state, rec.reason = FAILED, "unknown_instance"   # never address another instance
                log_event("delivery_failed", logging.WARNING, jobId=job_id, instanceId=instance_id,
                          reason="unknown_instance")
                return rec
            t = threading.Thread(target=self._run, args=(rec,), name=f"genesis-deliver-{slot}", daemon=True)
            self._threads = [x for x in self._threads if x.is_alive()] + [t]
        t.start()
        return rec

    def revoke(self, job_id: str, instance_id: str, reason: str = "revoked") -> Optional[Dict[str, Any]]:
        with self._lock:
            rec = self._records.get(job_id)
            if rec is None or rec.instance_id != instance_id:
                return None
            if rec.state not in FINAL:
                rec.revoke_reason = rec.revoke_reason or reason
                rec.revoked.set()
            return rec.view()

    def get(self, job_id: str, instance_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            rec = self._records.get(job_id)
            if rec is None or rec.instance_id != instance_id:
                return None
            return rec.view()

    def wait(self, job_id: str, states=FINAL, timeout: float = 5.0) -> Optional[str]:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            with self._lock:
                rec = self._records.get(job_id)
                if rec is not None and rec.state in states:
                    return rec.state
            time.sleep(0.005)
        return None

    def health(self) -> Dict[str, Any]:
        with self._lock:
            active = sum(1 for r in self._records.values() if r.state not in FINAL)
        return {"mode": getattr(self._tx, "name", "?"), "timing": self._cfg.delivery_timing,
                "slots": len(self._slots), "activeDeliveries": active,
                "monitor": self._mon is not None,
                "authFailed": bool(getattr(self._tx, "auth_failed", False))}

    def shutdown(self, timeout: float = 2.0) -> None:
        with self._lock:
            self._closed = True
            for rec in self._records.values():
                if rec.state not in FINAL:
                    rec.revoke_reason = "shutting_down"
                    rec.revoked.set()
            threads = list(self._threads)
        for t in threads:
            t.join(timeout)
        try:
            self._tx.close()
        except Exception:
            pass

    def _trim_locked(self, keep: int = 256) -> None:
        if len(self._records) > keep:
            for jid in [j for j, r in self._records.items() if r.state in FINAL][: len(self._records) - keep]:
                del self._records[jid]

    # -- worker -----------------------------------------------------------------------------
    def _set(self, rec: DeliveryRecord, state: str, reason: str = "") -> None:
        with self._lock:
            rec.state = state
            if reason:
                rec.reason = reason
        if state == COMMITTED and rec.snapshot_hash:
            try:
                provider = str(self._co.get(rec.job_id, rec.instance_id).get("provider") or "")
            except Exception:
                provider = ""
            model = provider.split(":", 1)[1] if provider.startswith("anthropic:") else (provider or None)
            metrics.record_commit(job_id=rec.job_id, model=model, snap_hash=rec.snapshot_hash, action=rec.kind)
            for fn in list(self._commit_listeners):
                try:
                    fn(rec)
                except Exception as exc:       # a listener must never break delivery
                    log_event("commit_listener_failed", logging.WARNING, errorType=type(exc).__name__)
        log_event("delivery_state", jobId=rec.job_id, instanceId=rec.instance_id, slot=rec.slot,
                  deliveryState=state, reason=reason or None, attempt=rec.attempts, gen=rec.gen,
                  transport=rec.transport)

    def _live(self, rec: DeliveryRecord) -> bool:
        return not rec.revoked.is_set() and self._co.is_deliverable(rec.job_id, rec.instance_id)

    def _abort_reason(self, rec: DeliveryRecord) -> str:
        return rec.revoke_reason or "stale_or_canceled"

    def _next_gen(self) -> int:
        with self._lock:
            self._gen = (self._gen + 1) % 126   # status velocity 1 + gen % 126 stays unique per gen
            return self._gen

    def plan(self, rec: DeliveryRecord) -> DeliveryPlan:
        payload = self._co.ready_payload(rec.job_id, rec.instance_id)
        if payload is None:
            raise DeliveryError(ABORTED, "stale_or_canceled")
        kind, snapshot, request = payload
        rec.snapshot_hash, rec.kind = metrics.snapshot_hash(snapshot), kind
        rec.snapshot = snapshot
        try:
            cells = [int(c) for c in snapshot["pitch"]["bank"]]
        except (KeyError, TypeError, ValueError):
            raise DeliveryError(FAILED, "invalid_snapshot") from None
        if not 1 <= len(cells) <= bank_protocol.MAX_CELLS:
            raise DeliveryError(FAILED, "bank_too_large_for_device_protocol")
        try:
            writes = bpr.snapshot_param_writes(snapshot, kind)
        except (bpr.ProtocolError, KeyError, TypeError, ValueError):
            raise DeliveryError(FAILED, "invalid_snapshot") from None
        if writes and not getattr(self._tx, "can_params", False):
            if self._cfg.midi_params_policy == "refuse":
                # F06: no partial reveal (bank without its rhythm).
                raise DeliveryError(FAILED, "params_unsupported_by_transport")
            writes = []
        gen = self._next_gen()
        symbols = bank_protocol.encode(cells, gen)
        reveal = request.get("earliestRevealTick")
        reveal = int(reveal) if isinstance(reveal, int) and not isinstance(reveal, bool) and reveal >= 0 else None
        phrase = snapshot.get("settings", {}).get("phraseBars", 4)
        return DeliveryPlan(symbols, writes, gen, reveal, int(phrase) if isinstance(phrase, int) else 4)

    def _run(self, rec: DeliveryRecord) -> None:
        try:
            plan = self.plan(rec)
            with self._lock:
                rec.gen, rec.symbols, rec.param_count = plan.gen, len(plan.symbols), len(plan.writes)
            self._deliver(rec, plan)
        except DeliveryError as exc:
            self._set(rec, exc.state, exc.reason)
        except BridgeRefused as exc:
            self._set(rec, FAILED, f"bridge_refused:{exc.code}")
        except Exception as exc:     # a delivery failure must never take the service down
            log_event("delivery_exception", logging.WARNING, jobId=rec.job_id, errorType=type(exc).__name__)
            self._set(rec, FAILED, "internal")

    def _slot_status(self, st: Mapping[str, Any], slot: int) -> Mapping[str, Any]:
        for s in st.get("slots") or []:
            if isinstance(s, Mapping) and s.get("slot") == slot:
                return s
        return {}

    def _status(self) -> Optional[Dict[str, Any]]:
        if not getattr(self._tx, "has_status", False):
            return None
        return self._tx.status()

    def _wait_window(self, rec: DeliveryRecord, plan: DeliveryPlan, revert0: Optional[int]) -> Optional[int]:
        """Block until the device slot is bound and (reveal_bar) the reveal window is open.
        Returns the revertEdges baseline. Raises DeliveryError to abort."""
        self._set(rec, WAITING)
        end = self._clock() + self._cfg.delivery_max_wait_s
        timing = self._cfg.delivery_timing if getattr(self._tx, "has_status", False) else "immediate"
        target = plan.reveal_tick / PPQ if plan.reveal_tick is not None else None
        transfer = self._transfer_beats(plan)
        margin = self._cfg.reveal_margin_beats + transfer
        prev_raw: Optional[float] = None
        offset = 0.0             # beats added by loop wraps / seeks: time is counted as PLAYED time
        seen_playing = False
        seen_stopped = False
        transient = 0
        while True:
            if not self._live(rec):
                raise DeliveryError(ABORTED, self._abort_reason(rec))
            if self._clock() > end:
                raise DeliveryError(FAILED, "timeout_waiting_for_window")
            if not getattr(self._tx, "has_status", False):
                return None
            try:
                st = self._status()
            except TransportError:
                transient += 1
                if transient > self._cfg.delivery_attempts:
                    raise DeliveryError(FAILED, "bridge_unreachable")
                self._sleep(min(1.0, 0.2 * 2 ** transient))
                continue
            ss = self._slot_status(st, rec.slot)
            edges = ss.get("revertEdges")
            if revert0 is None and isinstance(edges, int):
                revert0 = edges
            elif isinstance(edges, int) and revert0 is not None and edges > revert0:
                raise DeliveryError(ABORTED, "device_revert")          # T29: performer authority
            if not ss.get("ready"):
                rec.reason = "waiting_for_device:" + str(ss.get("problem") or "slot_unbound")
                self._sleep(self._poll)
                continue
            if timing == "immediate" or target is None:
                return revert0
            bar = float(st.get("barBeats") or 0)
            if bar != 4.0:
                raise DeliveryError(FAILED, "unsupported_meter")       # spec §3: 4/4 only in MVP
            playing, raw = bool(st.get("playing")), float(st.get("beat") or 0.0)
            if playing and seen_playing and prev_raw is not None and raw < prev_raw - 1e-6:
                # Arranger loop wrap or seek back. The device keeps a pending direct load across
                # it (docs/device.md), so keep counting played time instead of aborting.
                offset += prev_raw - raw
                log_event("delivery_transport_wrap", jobId=rec.job_id, slot=rec.slot)
            prev_raw = raw if playing else None
            beat = raw + offset
            phrase_beats = plan.phrase_bars * bar
            if seen_playing and not playing:
                raise DeliveryError(ABORTED, "transport_stopped")
            if not playing:
                seen_stopped = True
            if playing:
                if not seen_playing:
                    seen_playing = True
                    if seen_stopped and beat > target - margin:
                        # pressed while stopped / target already passed: next bar + one phrase
                        target = math.floor(beat / bar + 1) * bar + phrase_beats
                while beat > target - margin:
                    target += phrase_beats                              # late: next phrase (T08)
                rec.target_beat = target
                if beat >= target - bar - transfer:
                    return revert0
            self._sleep(self._poll)

    def _transfer_beats(self, plan: DeliveryPlan) -> float:
        """Beats the bridge needs to write the frame into the device mailbox (0 for MIDI paths),
        at the fastest tempo we plan for, rounded up to whole beats."""
        if not getattr(self._tx, "paced_mailbox", False):
            return 0.0
        batches = math.ceil(len(plan.symbols) / max(1, self._cfg.mailbox_batch_symbols))
        seconds = (batches + 1) * self._cfg.mailbox_pace_s + 0.25   # + one batch + host slack
        return float(math.ceil(seconds * self._cfg.mailbox_max_beats_per_s))

    def _send_frame(self, rec: DeliveryRecord, plan: DeliveryPlan) -> None:
        """Send all symbols; COMMIT only if the job is still deliverable at that moment."""
        chunks = list(bpr.chunk_pairs(plan.symbols, self._chunk))
        sent_any = False
        with self._tx.lock():
            if self._live(rec):
                self._slot_frame[rec.slot] = plan.gen   # its BEGIN supersedes any older staged frame
            for i, part in enumerate(chunks):
                if not self._live(rec):
                    if sent_any:
                        self._close_open_frame(rec, plan.gen)
                    raise DeliveryError(ABORTED, self._abort_reason(rec))
                if i == len(chunks) - 1 and len(part) > 1:
                    self._tx.send_notes(rec.slot, part[:-1])
                    sent_any = True
                    if not self._live(rec):                    # final re-check before COMMIT
                        self._close_open_frame(rec, plan.gen)
                        raise DeliveryError(ABORTED, self._abort_reason(rec))
                    part = part[-1:]
                self._tx.send_notes(rec.slot, part)
                sent_any = True
            if plan.writes:
                self._tx.send_params(rec.slot, plan.writes, at_next_bar=True)

    def _close_open_frame(self, rec: DeliveryRecord, gen: int) -> None:
        """Retract: BEGIN cancels a READY slot; a COMMIT with another gen closes the frame as
        bad-frame so the decoder is not left writing (which would block Revert)."""
        if self._slot_frame.get(rec.slot) != gen:
            return   # a newer frame already started on this slot: its BEGIN cancelled ours
        other = (gen + 1) % 128
        try:
            self._tx.send_notes(rec.slot, [(other, bank_protocol.OP_BEGIN), ((other + 1) % 128, bank_protocol.OP_COMMIT)])
            if getattr(self._tx, "can_params", False):
                self._tx.clear_deferred(rec.slot)
        except (TransportError, BridgeRefused):
            pass   # connection lost mid-frame: the device never saw a COMMIT for this gen

    def _deliver(self, rec: DeliveryRecord, plan: DeliveryPlan) -> None:
        revert0 = self._wait_window(rec, plan, None)
        attempts = max(1, self._cfg.delivery_attempts)
        while True:
            rec.attempts += 1
            self._set(rec, SENDING)
            t_sent = self._mon.mark() if self._mon is not None else 0
            try:
                self._send_frame(rec, plan)
            except TransportError as exc:
                self._tx.close()
                if rec.attempts >= attempts:
                    raise DeliveryError(FAILED, f"transport:{exc}") from None
                self._sleep(min(1.0, 0.2 * 2 ** rec.attempts))
                if not self._live(rec):
                    raise DeliveryError(ABORTED, self._abort_reason(rec))
                continue
            self._set(rec, SENT)
            if self._mon is None:
                break
            code = self._mon.wait_for(plan.gen, list(bank_protocol.STATUS_NAMES)[:5], t_sent, self._verify_timeout)
            if code == bank_protocol.ST_ACCEPT:
                rec.verified = True
                self._set(rec, ACCEPTED)
                break
            reason = bank_protocol.STATUS_NAMES.get(code, "no_device_ack") if code else "no_device_ack"
            if rec.attempts >= attempts:
                if code is None:
                    self._close_open_frame(rec, plan.gen)   # never leave an unknown READY behind
                raise DeliveryError(FAILED, reason)
            log_event("delivery_retry", jobId=rec.job_id, reason=reason, attempt=rec.attempts)
            if not self._live(rec):
                raise DeliveryError(ABORTED, self._abort_reason(rec))
        self._await_commit(rec, plan, revert0, t_sent)

    def _await_commit(self, rec: DeliveryRecord, plan: DeliveryPlan, revert0: Optional[int], t_sent: int) -> None:
        """Until the device swaps, a revoke (cancel, supersede, Revert press) retracts."""
        end = self._clock() + self._cfg.delivery_max_wait_s
        swap_beat: Optional[float] = None
        last_beat: Optional[float] = None
        while True:
            revoked = not self._live(rec)
            if not revoked and getattr(self._tx, "has_status", False):
                try:
                    st = self._tx.status()
                    ss = self._slot_status(st, rec.slot)
                    edges = ss.get("revertEdges")
                    if isinstance(edges, int) and revert0 is not None and edges > revert0:
                        rec.revoke_reason, revoked = "device_revert", True
                    elif st.get("playing"):
                        beat, bar = float(st.get("beat") or 0.0), float(st.get("barBeats") or 4.0)
                        wrapped = last_beat is not None and beat < last_beat - 1e-6
                        last_beat = beat
                        if swap_beat is None:
                            swap_beat = math.floor(beat / bar + 1) * bar
                        elif self._mon is None and (beat >= swap_beat or wrapped):
                            # a loop wrap loads the pending bank at the wrap point (device.md)
                            self._set(rec, COMMITTED, "estimated_bar_swap")
                            return
                except TransportError:
                    pass
            if revoked:
                with self._tx.lock():
                    self._close_open_frame(rec, plan.gen)
                raise DeliveryError(RETRACTED, self._abort_reason(rec))
            if self._mon is not None:
                code = self._mon.wait_for(plan.gen, [bank_protocol.ST_SWAP], t_sent, self._poll)
                if code == bank_protocol.ST_SWAP:
                    self._set(rec, COMMITTED, "device_swap")
                    return
            elif not getattr(self._tx, "has_status", False):
                self._set(rec, COMMITTED, "sent_unverified")      # M1 without monitor: no feedback
                return
            else:
                self._sleep(self._poll)
            if self._clock() > end:
                self._set(rec, COMMITTED if self._mon is None else FAILED, "no_swap_observed")
                return


def create_delivery(config: ServiceConfig, coordinator: Any, token: str) -> Optional[HostDelivery]:
    """Factory used by app.create_app. Returns None when delivery is off."""
    if config.delivery_mode == "off":
        return None
    monitor = None
    if config.midi_monitor_port:
        try:
            monitor = StatusMonitor.open(config.midi_monitor_port)
        except Exception as exc:
            log_event("delivery_monitor_unavailable", logging.WARNING, errorType=type(exc).__name__)
    if config.delivery_mode == "bridge":
        transport: Any = BridgeTransport(config.bridge_host, config.bridge_port, token)
    else:
        if not config.midi_out_port:
            raise ValueError("delivery_mode midi needs midi_out_port")
        transport = MidiTransport(config.midi_out_port)
    return HostDelivery(config, coordinator, transport, monitor=monitor)
