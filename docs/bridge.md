# GENESIS Bridge — service → device delivery

Status: **built and checked offline only** (simulated host). Nothing in this
document has run inside Bitwig yet; see §8 for the real-host checks.

| Part | Path |
|---|---|
| Controller extension "GENESIS Bridge" (Java, official Controller API, no Patchbay) | `host/extension/genesis-bridge/` → `host/extension/build/GENESIS Bridge.bwextension` (`host/extension/build.ps1`) |
| Offline check (real extension classes, Proxy-stubbed API) | `host/extension/offline_check_bridge.py` + `genesis-bridge/offline/BridgeOfflineCheck.java` |
| Service side: wire codec, delivery | `service/genesis_service/bridge_protocol.py`, `service/genesis_service/delivery.py` |
| Delivery status contract | `contracts/schemas/delivery_status.v1.json` |
| Tests | `tests/unit/test_bridge_protocol.py`, `tests/integration/test_host_delivery.py` (+ `fake_bridge.py`) |

The Spike B bank bridge (`host/extension/genesis-bank-bridge/`, host-tested,
docs/host-matrix.md §6.5–§6.7) is kept unchanged as evidence; `build.ps1
-Project genesis-bank-bridge` still builds it. Do not install both: they open
the same TCP port.

## 1. Data path

```
job READY (coordinator) ──► HostDelivery (one thread per delivery)
   │ snapshot.pitch.bank ──► bank_protocol.encode (BEGIN, LEN, DATA×n, CK, COMMIT)
   │ snapshot.rhythm      ──► 7 parameter writes (rhythm/composition only)
   ▼
GENESIS Bridge (TCP 58017)          or   loopMIDI port (M1, mido, bank only)
   │ 'N' → NoteInput "GENESIS k" (slot k only)    │
   │ 'P' → Device.setDirectParameterValueNormalized("CONTENTS/<id>") at next bar
   ▼
track whose input is "GENESIS k" → GENESIS device: decode into inactive slot,
accept/reject (ch16 status), swap at its next bar line
```

Parameter writes (spec §2.1 inverse; each value round-trips exactly through the
device conversion, property-tested): `rhythm.density = pulses/steps`,
`rhythm.steps = (steps−4)/28`, `rhythm.rotation = rotation/(steps−1)`,
`rhythm.division = index/6` (enum order 1/32 … 1/2), `lane.{bass,pad,counter}.activity`.
New Melody writes none (overrides preserved, §2.4); `generation.variation` is
never written. Writes are deferred to the bar line so the Remote Controls change
with the reveal, not before (T17).

## 2. Wire protocol v2

Client → bridge: Bitwig `RemoteSocket` framing, 4-byte big-endian length +
payload. Payload = `op u8 | seq u16 BE | body`, at most 1,024 bytes.

| op | body | reply |
|---|---|---|
| `H` | ASCII `GENESIS-BRIDGE-2 <token>` (token 16–128 url-safe chars) — must be the first message | `{"ok":true,"proto":2,"slots":4,"testOps":false}` |
| `Q` | — | status (below) |
| `N` | `slot u8` + 1–256 `(key 0..127, velocity 1..127)` pairs; all validated before any injection; each pair → note-on + note-off on note input `GENESIS <slot>` | `{"ok":true,"symbols":n}` |
| `P` | `slot u8, flags u8 (bit0 = at next bar), count u8 (1..16)`, then `count × (f64 BE value 0..1, idLen u8, id)`; id regex `[a-z][a-z0-9_]*(\.[a-z0-9_]+){1,3}`, bridge adds `CONTENTS/`; every id must be in the device's direct-parameter id list, else nothing is written | `{"ok":true,"writes":n,"deferred":bool}` |
| `C` | `slot u8` — drop that slot's deferred writes | `{"ok":true}` |
| `T` | test-only transport ops (`p`, `s`, `J`+beat, `a`/`m`+slot+value, `L`); refused unless the preference **Enable test operations** is on (default off) | |

Bridge → client: `RemoteConnection.send` adds **no** length prefix (host
evidence, 39 replies in `tests/host/evidence/*writer*`), so every reply is one
JSON object terminated by `\n`, always with `seq`, `op`, `ok` and on failure
`error`. Error codes: `hello_required`, `bad_hello`, `auth_failed`,
`auth_locked`, `service_token_unavailable`, `rate_limited`, `too_large`,
`bad_message`, `bad_slot`, `bad_notes`, `bad_params`, `bad_param_id`,
`bad_param_value`, `unknown_param`, `unknown_op`, `test_ops_disabled`,
`slot_unbound`, `track_not_found`, `track_name_ambiguous`,
`track_bound_to_two_slots`, `device_not_found`, `device_ambiguous`, `internal`.
Errors before/at authentication, rate-limit and size violations close the
session; errors of authenticated ops only fail that op.

Status (`Q`): `proto, playing, beat, barBeats, testOps, symbols, rejected,
slots[{slot, track, ready, problem, devices, deferred, revertEdges, paramIds}]`.
`revertEdges` counts rising edges (≥0.5 after <0.5) of `CONTENTS/action.revert`
/ `action.revert.press` on the slot's device.

Clients must wait ~500 ms after connect before the hello (host-proven: earlier
bytes are lost; `bridge_protocol.CONNECT_WAIT_S`).

## 3. Multi-instance addressing (T23)

* Four slots. Slot *k* = note input **"GENESIS k"** (created with
  `includeInAllInputs(false)`, so "All Ins" tracks never see bank symbols) +
  the per-project setting **"Slot k track"** (Bitwig: GENESIS Bridge panel,
  its icon in the title bar; `DocumentState`, saved with the project).
* A slot is *ready* only if exactly one track (flat track bank, 64 tracks) has
  that name, the name is bound to no other slot, and exactly one device on it
  matches the GENESIS device UUID (`createBitwigDeviceMatcher`; preference
  "GENESIS device UUID", default = the production GENESIS `834dbe83-…`; after a
  change restart the extension). Otherwise
  `P` is refused with the problem code and the service waits.
* Bank symbols for slot *k* go only into note input *k*; parameter writes only
  to the resolved device. The service maps `instanceId → slot` from its own
  configuration (`--instance-slot <uuid>=<k>`); an unmapped instance is never
  delivered (`unknown_instance`), and delivery views are visible to the owning
  instance only.
* Controller MIDI input: the loopMIDI port **"GENESIS Bridge In"** (host-proven:
  with no input the controller stays inactive; a lane port such as GENESIS
  Monitor/Melody/Pad/Bass/Counter would feed GENESIS's output back into it).
  Preference "GENESIS device UUID" = `834dbe83-ac35-5307-bd60-8201783f1f5f`;
  "Enable test operations … UNSAFE" off. User steps: [setup.md §8](setup.md).
* Setup per instance: name the track, set "Slot k track" to that name, set the
  track's input to Bridge → "Bridge – GENESIS k" and monitoring **On**.
* Limit: the API cannot read a track's input routing, so the bridge cannot
  verify that the track using input *k* is the one named in slot *k*. A
  mis-wired input would feed the bank to the wrong device while parameters go
  to the right one. With a MIDI monitor configured, the service only marks a
  delivery `committed` after the expected device's ch16 swap.

## 4. Security design and its limits

* **Authentication.** The hello must carry the service's bearer token, read by
  the bridge from `%LOCALAPPDATA%\GENESIS\service.token` on every hello (a new
  random 256-bit token per service start; file deleted on stop). Comparison:
  SHA-256 of both, then `MessageDigest.isEqual` (constant time, length-
  independent). Nothing but a valid hello is accepted on a new session; any
  other first message closes it.
  The bridge reads the Bitwig user's real `%LOCALAPPDATA%`, so the companion
  service must run as that normal user, not in a sandbox or as another account
  (host-proven: otherwise `bridge_refused:service_token_unavailable`).
* **Brute force / abuse.** After a failed hello all hellos are refused for 2 s;
  after 5 failures for 60 s. Unauthenticated sessions are closed after 3 s. At
  most 4 concurrent sessions. Per-session token bucket 100 messages, refill
  100/s. Messages over 1,024 bytes close the session. All values validated
  before any effect (velocity 0 never injected, NaN/out-of-range values refused,
  ids restricted to the device's own parameters).
* **Test ops** (transport, arm, monitor, loop) exist only while the preference is
  on; default off. **Debug file log** (`%TEMP%\genesis-bridge.log`) only when its
  preference is on; it never contains payloads or the token.
* **Service side.** Bridge address must be loopback (enforced); nothing is sent
  before the bridge acknowledged the hello; a refused hello is sticky (no retry
  loop until restart). The Anthropic key is never sent to the bridge; logs
  carry ids/states only.
* **Limits (not fixable in the extension).** Bitwig's `RemoteSocket` binds all
  interfaces (`::`) with no bind-address API, and the 6.1.7 `RemoteConnection`
  exposes no peer address (javap: only `disconnect`, `setDisconnectCallback`,
  `setReceiveCallback`, `send`), so **non-loopback peers cannot be dropped**:
  a LAN host can connect and is stopped only by the token. Keep the Windows
  Firewall *block* rule for inbound TCP 58017 (deny the network prompt).
  Traffic is plaintext TCP; on loopback that is acceptable, on a LAN the token
  would be exposed to sniffing — another reason for the firewall rule. Bitwig
  reads the length prefix before the extension sees a message, so oversized
  frames are buffered by Bitwig before we can reject them. Any local process of
  the same user can read the token file (same trust boundary as the HTTP API).

## 5. Delivery state machine (service)

`queued → waiting → sending → sent → [accepted] → committed`, or
`aborted` / `retracted` / `failed`.

* **Re-checks.** The job must be READY, still the instance's current job, with
  revisions not older than the newest seen, and not revoked — before every
  chunk and again immediately before the chunk carrying COMMIT. An aborted
  frame is closed with BEGIN + a COMMIT of another gen (device: reject-frame,
  decoder idle, active bank untouched).
* **Retract.** A revoke (DELETE /v1/jobs/{id}, supersede, device Revert edge)
  after the frame was sent but before the swap sends BEGIN (cancels READY on
  the device) + bad COMMIT and `C` (drops deferred params) — unless a newer
  frame already started on that slot (its BEGIN already cancelled ours).
* **Timing** `reveal_bar` (default, needs bridge status): send within the bar
  before `earliestRevealTick/960`, at least `reveal_margin_beats` (0.5) before
  it; late → +phrase length (T08); started from stopped → next bar + one phrase;
  stop while waiting → `aborted transport_stopped`. A loop wrap or seek backwards
  does not abort: the wait counts played time across it (`delivery_transport_wrap`
  in the log), and a wrap after sending counts as the swap, because the device
  loads a pending direct load at the next bar, wrap included (spec §3, changed
  2026-12-10); non-4/4 → `failed unsupported_meter`.
  `immediate` sends at once (M1 always behaves like this).
* **Retries.** Connection errors and device rejects (with monitor) resend the
  whole frame (BEGIN restarts it), at most `delivery_attempts` (3), with
  backoff. Auth refusal is not retried.
* **Verification.** With `--midi-monitor PORT`, ch16 note key 1 (accept, velocity
  = 1 + gen % 126) marks `accepted/verified`; key 2–5 = reject → resend; key 10
  → `committed (device_swap)`. Without a monitor, `committed
  (estimated_bar_swap)` after the bridge reports the next bar line.
* **M1 (loopMIDI)** cannot write parameters: rhythm/composition jobs are refused
  (`params_unsupported_by_transport`, F06 no partial reveal) unless
  `--midi-params skip`; one instance only.
* **Payload limits.** Banks over 1,536 cells (spike protocol) → `failed
  bank_too_large_for_device_protocol`, nothing sent.

## 6. Service configuration and API

CLI (`python -m genesis_service`): `--delivery off|bridge|midi` (default off: no
connection to Bitwig), `--bridge-port 58017`, `--instance-slot UUID=K`
(repeatable), `--delivery-timing reveal_bar|immediate`, `--midi-out PORT`,
`--midi-monitor PORT`, `--midi-params refuse|skip`. Same fields on
`ServiceConfig`.

HTTP (loopback, bearer token, as §6.3): `GET /v1/jobs/{id}/delivery?instanceId=`
→ `delivery_status.v1`; `DELETE /v1/jobs/{id}` additionally revokes the
delivery (the job view stays `ready`); `GET /v1/health` has a `delivery` block.

`POST /v1/analyze/apply` writes song-analysis settings onto the device of a slot
(immediate `P`); see [analysis.md](analysis.md).

### 6.1 Device buttons → jobs (press watcher)

With `--delivery bridge` (GENESIS.exe always starts the service this way) the service
polls `Q` every 150 ms. For each ready slot the extension reports
`"presses":[rhythm, melody, composition]`: counts of rising edges (≥ 0.5) of the
device's `action.*.press` triggers. It also reports `"values"`, which holds the device's
knob/setup values (ids without `CONTENTS/`). On a new count the service builds a job
from those values, as `service/genesis_service/press.py` does: `build_request`. It
submits the job like `/v1/jobs` and delivers the result at the next phrase. Composition
wins over melody, which wins over rhythm. Melody and Rhythm presses that would change
key, scale or phrase are ignored; press NEW COMP for those. Revert edges swap back to
the previous bank.
The service keeps each slot's active/previous bank in `%LOCALAPPDATA%\GENESIS\instances\`.
Without `--instance-slot`, slot k uses the fixed instance id
`uuid5(URL, "genesis://bridge/slot/k")`. The extension's default device UUID is the
production GENESIS (`834dbe83-…`). Turn it off with `ServiceConfig.press_watch=False`.

## 7. Verified offline

* `host/extension/offline_check_bridge.py`: 20/20 — full 1,543-symbol bank
  injected into slot 2 only and identical to `bank_protocol.raw_midi`; reference
  decoder accepts; wrong token / message before hello / silent connection /
  cooldown / oversize / rate limit / velocity 0 refused; CONTENTS/ writes on the
  right device, unknown id and ambiguous slot refused; deferred writes applied
  at the bar line (and on play start on a bar line) only; revert edges; test ops
  gated. Label: simulated.
* pytest: `test_bridge_protocol.py` (7), `test_host_delivery.py` (22).

## 8. Needs a real-host check (BLOCKED until run in Bitwig)

1. Extension loads in 6.1.7; four note inputs "GENESIS 1–4" appear;
   `includeInAllInputs(false)` keeps them out of "All Ins"; slot 2–4 inputs
   created without masks still deliver `sendRawMidiEvent` notes.
2. `DocumentState` string settings "Slot k track" visible, editable, saved with
   the project.
3. `createTrackBank(64,0,0,true)` + per-track `DeviceBank` with
   `createBitwigDeviceMatcher(uuid)`: `itemCount`/`exists` reflect the GENESIS
   device; `addDirectParameterIdObserver` on those devices reports
   `CONTENTS/<id>`; `setDirectParameterValueNormalized` on a bank device (not a
   cursor device) works like the host-proven cursor path.
4. `playPosition` observer rate: deferred writes land how many ms after the
   device's bar swap (density "next master step" — a late write could miss the
   first step of the bar).
5. Revert edge observation through `addDirectParameterNormalizedValueObserver`
   on the trigger parameter (needs the production device's `action.revert`).
6. Token hello end-to-end with the running service; behaviour when the service
   restarts (new token) mid-session; port behaviour if the spike bridge is also
   installed (`getPort()` returned −1 in the spike's status).
7. Multi-instance: two tracks/devices, slots 1 and 2, banks never cross (MIDI
   monitors on both outputs), duplicate track renamed → ambiguity refusal.
8. Retract on the device: BEGIN + bad COMMIT after accept cancels READY (Nitro
   decoder, not only the reference model) and leaves Revert usable — with the
   two-slot spike device the inactive slot (the previous bank) is invalidated by
   any BEGIN, so Revert after a retract is refused there; the production device
   should keep previous/staged slots separate (spec §8: three slots).
