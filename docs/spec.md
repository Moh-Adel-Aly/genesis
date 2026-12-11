# GENESIS — AI-assisted modular performance sequencer

Implementation specification | v1.0 | 10 December 2026
Status: approved product direction from conversation; v1.1 amendment (10 Dec 2026): Revert trigger (F13) and per-lane output latency offset (F14); engineering defaults proposed in this document; host integration not yet tested.
Audience: autonomous coding agent / Bitwig device developer.
Target: Bitwig Studio + Patchbay, four external hardware synths, one independent drum machine.

## 0. Agent handoff — start here

Build a live, transport-synchronized MIDI instrument, not a DAW assistant, clip generator, audio generator or four unrelated sequencers. A single master Euclidean rhythm and a shared looping pitch landscape drive four interrelated lanes: Melody, Pad, Bass and Countermelody. The performer chooses genre, key/scale and performance macros. AI privately plans, generates, evaluates and revises new musical material while the previous material plays. Only a synchronized reveal exposes the new material. No preview by default. No channel mute, solo, volume or instrument enable controls: those already exist in the user's mixer. Musical rests are distinct from mixer mute.

Priority order: (1) uninterrupted deterministic output; (2) hardware-first performance; (3) blind musical surprise; (4) coherent four-part music; (5) native Grid extensibility. Do not sacrifice 1–3 to implement 4–5. Implement an offline reference engine and an end-to-end host spike before investing in AI models or custom graphics. Do not claim a host API exists until the spike proves it. Do not change the user's Bitwig installation or repositories without authorization.

Definition of MVP: one native Note FX device (preferred) or validated equivalent, one Remote Controls page, three mappable generation buttons, configurable genre/key, repeatable four-bar bank, four routable note streams, hidden review, reliable note-offs and operation without an AI connection. Include a Grid integration adapter or demonstrated routing into a standard Grid patch. Direct custom Grid signal ports are a gated follow-on if unavailable in the first host spike. A standalone MIDI file generator is not the MVP.

## 1. Product contract and boundaries

| ID | Requirement |
|---|---|
| F01 | One shared pitch bank; one Euclidean master; no independent Euclidean engines on secondary lanes. |
| F02 | Melody, Pad, Bass, Countermelody continuously advance in transport time, including through rests and downstream mute. |
| F03 | Three one-press actions: AI Rhythm, New Melody, New Composition. All generation is blind and asynchronous to audio processing. |
| F04 | AI selects genre-appropriate divisions, steps, pulses, rotation, pitch weights and inter-lane relationships; evaluates actual four-lane events and revises candidates before release. |
| F05 | Manual knob turns override AI values, without network/inference dependency. Explicitly selected pitch degrees, step edits and rest windows are respected. |
| F06 | Existing bank continues until a complete, validated replacement is ready; simultaneous four-lane commit; no partial reveal. |
| F07 | Eight rotary Remote Controls, four trigger parameters (three generation actions + Revert), no redundant mixing UI. |
| F08 | Genre, key, scale, phrase length and output routing configurable; settings changes affect next generation, not current bank. |
| F09 | MIDI note-offs on stop, seek, replace, disconnect where possible, and device removal; never intentionally drive the independent drum machine. |
| F10 | Project/preset persists active material, parameters and routing; offline playback and manual overrides work after restart. |
| F11 | Keep current bank if AI errors, times out or returns invalid data. No unreviewed content automatically substituted for an explicit AI request. |
| F12 | The user can set when lanes produce no notes by editing musical rest windows or setting derived activity to zero; no lane mute or on/off buttons. |
| F13 | One-press Revert restores the previously committed snapshot at the next bar boundary; pressing again returns to the reverted-from snapshot (one-level swap). No AI involvement. |
| F14 | Per-lane output latency offset compensates for each external synth's MIDI response time; it shifts output timing only and never changes musical ticks, hashes or review. |

MVP exclusions: automatic song arrangement, audio analysis, external drum pattern ingestion, model training, autonomous switching, cloud dependency for playback, MPE, exotic meters, MIDI clock generation, mixer controls, unrestricted AI-generated code. Optional later: external phase/clock ports, custom Grid modules, model learning from user MIDI, multi-level bank history in an inspector, prefetch of hidden candidates.

## 2. Performance surface

The primary panel shows genre/key/phrase length (active and pending only if different), the active master step strip, eight rotary knobs, three large generation buttons and a smaller Revert button (disabled when no previous snapshot exists). Status is compact: READY / WORKING / QUEUED / ERROR; show target bar and a short error only when useful. Never display upcoming pitches, candidate piano rolls, scores, rhythmic pattern or parameter values before reveal. No per-lane waveform, score or mixer. Physical controller use must not require opening the panel. Setup/inspector holds less frequently used controls.

### 2.1 Parameter registry (stable IDs)

All values normalized to [0,1] at host boundary. Quantize using round-half-up; clamp input. Host parameter IDs must remain stable across releases. Default values are proposed starting settings, not hardcoded genre definitions.

| Remote | Stable ID | Display / conversion | Default | Apply |
|---|---|---|---|---|
| 1 | rhythm.density | 0–100%; pulses = floor(x × steps + 0.5) | 7/16 (43.75%) | next master step |
| 2 | rhythm.steps | integer 4–32; 4 + round(28x) | 16 | next bar |
| 3 | rhythm.rotation | integer 0..steps−1; round(x × (steps−1)) | 0 | next master step |
| 4 | rhythm.division | enum 1/32, 1/16T, 1/16, 1/8T, 1/8, 1/4, 1/2 | 1/16 | next bar |
| 5 | lane.bass.activity | 0–100% relative trigger activity | 65% | next master step |
| 6 | lane.pad.activity | 0–100% relative trigger activity | 35% | next master step |
| 7 | lane.counter.activity | 0–100% relative trigger activity | 25% | next master step |
| 8 | generation.variation | 0–100% distance from current material | 50% | next request |

Rotation normalized value is retained when steps change; clamp the resulting index. Density 0 suppresses the master and all derived triggers; derived activity 0 suppresses that lane's new triggers, not its internal phase. No volume changes. A lane at activity 100% plays all eligible derived events, not an independent arbitrary beat stream.

### 2.2 Generation buttons

| Stable ID / label | Frozen input | What may change |
|---|---|---|
| action.ai_rhythm / AI Rhythm | Pitch bank bytes, pitch transforms/weights and key/scale | Master rhythm, derived rules, gate lengths, rhythmic probabilities, AI rest suggestions; evaluate the resulting sampled pitches. |
| action.new_melody / New Melody | Effective master rhythm, derived rhythm/gates/rests and activity | Shared bank, pitch weights/transition rules, octave/fifth choices, pitch corrections and voicing; evaluate all lanes. |
| action.new_composition / New Composition | Performer configuration and explicit locks | Jointly optimize both categories in one transaction. |

Each is a momentary trigger, rising edge at normalized ≥0.5, rearm below 0.5; repeated high CC messages do not retrigger. Use an actual host trigger parameter if available, otherwise a tested momentary parameter/controller mapping. Button presses never reset the transport or start two independent jobs for New Composition. AI Rhythm may change which pitches are heard because S&H samples the same bank at new times; it must not rewrite the bank or pitch rules. New Melody may alter pitch but not scheduled rhythmic onset candidates (pitch guard may suppress a note when no legal pitch exists). Joint generation must evaluate combined results, not concatenate two independently approved outputs.

| action.revert / Revert | Nothing (restores a known snapshot) | Active snapshot ⇄ previous snapshot: bank, pitch and rhythm domains, settings, generation ID. |

Revert semantics (F13): momentary trigger with the same rising-edge/rearm rules. Swap takes effect at the next bar boundary (not phrase-delayed: the material was already heard, so there is no surprise to protect); if pressed in the last 1/16 of a bar the swap may land on the following bar, deterministically. The swap uses the normal COMMIT path (scoped offs, new phase origin, new activeRevision) and keeps the previous snapshot as the new 'previous', so a second press returns. Revert cancels any ARMED/WORKING/READY request (performer authority wins; the candidate is discarded, never committed later). Current knob overrides, user masks, locks and forced steps stay latched across Revert. If the previous snapshot's key/scale/phrase length differ from current pending settings, Revert still restores the snapshot exactly (it is a known reviewed state) and pending settings remain pending. Revert is unavailable (ignored, status shows reason) when no previous snapshot exists, e.g. on a fresh device. Revert never calls the service and works offline.

If a request is already in flight, the newest deliberate press supersedes the older request; if the same request is already armed/working, ignore repeated presses until it resolves (deduplicate MIDI bounce). A separate New Composition press supersedes either individual action. No automatic switching without a performer request. Optional cancel in inspector; Revert is on the primary surface (see above).

### 2.3 Setup parameters

Genre enum: Melodic Techno, Hypnotic Techno, Minimal Techno, Progressive House, Deep House, Organic House, Afro House, Trance, Psytrance, Breakbeat, Drum & Bass, Ambient, Experimental, Custom. Custom uses plain text (max 1,000 characters). User chooses key 0–11, scale intervals (unique sorted 0–11, include root; default natural minor [0,2,3,5,7,8,10]), phrase length 2/4/8/16 bars (default 4), note ranges, pad polyphony, optional seed, rest masks and pitch-degree mask. Per-lane output latency offset (F14): signed integer milliseconds, −100..+100, default 0, stored with routing. Negative values send that lane's MIDI earlier to compensate a slow synth; positive values delay it. Implementation: the realtime scheduler renders the deterministic schedule ahead by the largest negative offset (bounded lookahead ≤100 ms, converted to samples with the host tempo map) and emits each lane's note-ons and note-offs shifted by its offset; note-off/note-on ordering per lane is preserved, and a shifted note never crosses a commit/stop: at a commit, stop or seek, events already emitted early are honored with matching scoped offs, and no early-sent event of the old snapshot may sound after the new snapshot's first event on that lane. Offsets do not alter ticks, bank sampling, hashes, validation or scoring; they are an output-stage concern. If Spike C verifies a host per-route MIDI delay that achieves the same, document it; offsets then compose and the setup screen shows both. Provide a simple calibration aid in setup (click-on-lane test note) later, not MVP.

Setup may expose per-step force-on/off/auto for the master rhythm; no need to map every step to MIDI. Default user permission masks allow all bars; the initial AI-suggested counter window allows only bar 2 of each four-bar group (1-indexed). AI may suggest broader windows when not manually constrained. For 2-bar phrases, bar 2 only. User masks are hard constraints; AI cannot reopen a forbidden window. Editing a rest mask is a compositional action, not mixer mute. Provide per-lane bar masks, and optional per-master-step mask in inspector. Pitch mask is global; if no degrees are enabled, suppress new notes, keep time running and disable generation with clear status. Pitch masks apply to transposed voices too.

Settings for next generation are separate from active configuration. Genre change is pending until a requested commit. If pending key/scale/phrase length differs from active, require New Composition: disable single-domain requests with reason, never silently change both domains. AI Rhythm and New Melody may use pending genre only if structural settings match; key/scale/length changes take effect only with New Composition. No automatic switch on edit.

### 2.4 Override policy

Turning a knob sets its effective value and latches a manual override; AI never fights hardware. AI Rhythm and New Composition explicitly release ordinary rhythm/activity overrides when committed (use knob values as search hints if desired); New Melody preserves them. User hard locks, pitch/rest masks and explicitly forced master steps survive all requests until manually cleared. Variation never AI-controlled. A knob changed after a request takes priority: invalidate the in-flight request if it affects the reviewed output; retain old bank, mark request stale, and restart against latest controls at the next bar with a bounded debounce (one restart per bar, max 2; then require a fresh press). Do not apply a stale result. For manual edits during playback, apply at next designated boundary and update shared effective state; do not promise these are AI-reviewed. Use host soft takeover/pickup for absolute encoders if available; test relative encoders and host parameter feedback. UI shows active parameter values only; update Remote Controls on commit, not on hidden generation. Future CC feedback is optional, not assumed.

## 3. Timing, transport and blind reveal

Timebase: 960 PPQ (ticks per quarter), 4/4 for MVP; one bar = 3,840 ticks; four bars = 15,360 ticks. 1/32=120, 1/16T=160, 1/16=240, 1/8T=320, 1/8=480, 1/4=960, 1/2=1,920. Use host tempo map and beat/sample positions; no Java timers or wall-clock MIDI scheduling in the audio path. Use integer ticks for musical decisions, sample offsets for event output, half-open blocks [start,end), and deterministic tie-break ordering (offs before ons). Tempo changes do not change pitch bank phase or musical positions. Non-4/4 transport: clearly unsupported in MVP; retain last bank without new generation and suppress output safely if mapping is ambiguous.

Generation timeline: while playing, press at any point in bar n; arm at start of n+1; evaluate privately during at least one full configured phrase (default four bars). Earliest reveal is arm boundary + phrase length. If result is late, retain old bank and retry at subsequent phrase-length boundaries relative to the arm point. A ready result may be held until its scheduled boundary. Default is faithful to original delayed reveal even if computation finishes early; optional prefetch/fast reveal later, not default. On commit all lanes share the new phase origin and generation ID; old note-ons are terminated and no old scheduled offs can kill new notes. A reveal can happen mid-cycle of the previous bank; never wait for the user to hear a preview. Set last-to-first and old-to-new transition evaluation to the actual scheduled reveal phase. If delayed by whole old phrase lengths the phase is unchanged for unchanged length; otherwise rescore transition or reject until reviewed. No UI updates of hidden rhythm before commit.

Example: press mid-bar 7 → arm at bar 8 → old music plays bars 8–11 → reveal at bar 12 if approved → new bank repeats bars 12–15, 16–19, etc. If late, next eligible reveal bar 16. While stopped, buttons may prepare a private candidate; arm at first full bar boundary after transport starts, with same minimum phrase delay. Stop cancels queued commit and active notes, retains active bank and settings; new transport start resets playback phase to bar anchor (or deterministic locate position); explicit seek clears pending work, releases notes and reconstructs phase from stored origin and current position. Host loop wrap is a transport discontinuity: release notes, preserve active bank, re-anchor using host song position; pending jobs canceled in MVP on discontinuity. (Changed 2026-12-10: a service-delivered bank keeps waiting across a loop wrap or backward seek and counts played time, so the buttons work inside short arranger loops; stop still cancels.) Offline bounce uses saved active bank only, no inference or new commits.

### 3.1 State machine and ownership

| State | Entry | Exit |
|---|---|---|
| IDLE | Active snapshot available | Trigger → ARMED |
| ARMED | Capture request + active revision + config revision | Next bar → WORKING |
| WORKING | Generate/render/review on worker; active bank unchanged | Valid result → READY; stale/error/timeout → IDLE or bounded retry |
| READY | Valid immutable candidate uploaded to inactive slot | Scheduled boundary → atomic commit; stale → discard |
| COMMIT | Audio/transport thread swaps one snapshot, schedules safe offs and ons | IDLE with new revision |

Transport thread owns active pointer and note state. Worker owns candidates and staging. Publish fully initialized immutable snapshots through bounded single-producer/single-consumer queue or host-supported equivalent, with acquire/release semantics or equivalent safety. No allocation, locks, network, JSON parsing, logging, garbage collection dependence, file I/O or unbounded loops on DSP/event thread. Reclaim retired snapshots off-thread after acknowledgement. If Nitro does not support this primitive, prove a native equivalent with the same all-or-nothing semantics. Never edit active buffer in place. UI/application thread may post commands; only transport thread commits them. Use generation IDs, revision counters and request cancellation tokens. No need for real-time wall-clock capture: simulate the high-speed stochastic process offline deterministically, hold results for the original four-bar recording/reveal cadence. This intentional implementation choice allows multiple candidates to be revised before they become audible.

## 4. Musical engine — deterministic reference design

Implement as pure functions first, with golden test vectors. Keep the high-speed source independent of trigger rhythms. All generation candidates must render the same output the live engine will play under identical settings; if host backend uses different code, test parity. MIDI pitch values use 0–127, C4=60 in documentation (host octave labels may differ). Store pitches as integers; convert to native Grid pitch units only at adapter boundary after checking host conventions.

### 4.1 Shared high-speed pitch bank

Default bank resolution 10 ticks (=96 cells per quarter; 1,536 cells in four bars). This is a beat-relative approximation of the original high-speed free-running Notes/Probability/S&H patch, not a promise to reproduce its sample-level clock. Each cell represents the held pitch until the next cell. Bank duration B = bars×3840; index = floor((phaseTick mod B)/10). Sample at any valid rhythm tick, not by advancing a separate note index. When a cell changes, its octave decision is recorded too. A high-rate deterministic PRNG drives generation; use a fixed documented PRNG (PCG32 with explicit seed/stream, or specified equivalent), separate streams for pitch, octave, gate thinning, transposition and velocity. Persist seed, bank bytes and algorithm version; don't rely on language-specific random defaults.

For each cell, iterate scale degree index i = (i+1) mod K in the selected scale. Accept trial with base probability p[i] × bounded transition factor(previous accepted degree, i, beat context), clamped [0,1]; if accepted, set held MIDI pitch to root anchor + scale interval + 12×Bernoulli(octaveUpProbability). If rejected, hold previous pitch. Initialize held pitch to root, or first enabled degree. Defaults for C natural minor: weights [0.85,0.25,0.60,0.35,0.75,0.30,0.40], octave up 0.33, anchor MIDI 60. These are per-degree acceptance probabilities, not normalized categorical probabilities. Optional Markov/conditional factor defaults 1, may bias small steps, chord tones, motif repetition and resolution; its effect on actual sampled distribution is measured by critic. Restrict generation to active pitch mask, with at least one enabled degree. Generate a candidate bank as complete array, then validate. If all allowed probabilities zero, reject candidate (manual all-disabled mask is handled separately). For manual pitch mask changes, map sampled pitch to nearest allowed pitch in lane range (tie lower), or suppress trigger if no allowed pitch; keep bank bytes unchanged. Review may perform targeted cell edits or regenerate bank; must not modify bank for AI Rhythm requests.

### 4.2 Master Euclidean rhythm

For N steps and P pulses (0≤P≤N), use canonical v1 pattern E(i) = (((i − R) mod N) × P mod N) < P, with non-negative modulo. P=0 all rests, P=N all pulses. Positive R rotates pattern right. Master step index = floor(phraseTick/divisionTicks) mod N. Reset master phase at each phrase boundary, even when N×divisionTicks does not divide phrase length; this ensures a deterministic four-bar loop (critic checks truncated final cycle). Optional future free-running polymeter mode must review the whole supercycle, not just four bars. Force-on/off overrides applied to corresponding index after Euclidean calculation; global density 0 is a master stop for new note triggers and wins over force-on. Clock continues. Render master triggers at ticks t divisible by divisionTicks. Use the same master pattern in every lane, including when main melody is downstream-muted.

### 4.3 Derived gate grammar (no additional Euclidean generators)

Define a common tick lattice of 40 ticks (gcd of all supported divisions and eighth/quarter grids); derive master gate M(t) at exact master onsets. W(t) is a configurable window after the latest master pulse, including t=0 if a pulse exists; use circular previous pulse within phrase for repeatable windows. Beat grids Q8(t), Q4(t), Q16(t) are transport-aligned multiples of 480,960,240. near(t) uses a configured maximum distance to previous master onset (default 480 ticks). Derivation candidates are bounded Boolean templates, not executable AI expressions. All secondary triggers require master has ≥1 actual pulse in phrase and lane activity >0. Use the following grammar (AI chooses variants and thresholds):

| Lane | Allowed gate templates | Initial suggestion |
|---|---|---|
| Melody | M | M exactly |
| Bass | M AND Q8; (M AND Q8) OR (Q16 AND W); Q8 AND W | eighths with sixteenth additions |
| Pad | M AND Q4; (Q4 OR Q8) AND W; Q4 AND W | quarter/eighth anchors, sustained |
| Counter | (Q8 OR (Q16 AND NOT Q8)) AND W AND NOT M; M delayed by one subdivision; (M OR Q8) AND W | only selected bar windows; complementary accents |

For delayed master, wrap only inside phrase; no independent oscillator. AI selects window width (0–960 ticks), allowed subdivisions, overlap allowance, velocity accents, lane rest suggestions and deterministic chance thresholds. Where eighths and sixteenths are mixed, treat Q8 and (Q16 AND NOT Q8) as disjoint subclasses with independent chance weights, so the finer clock does not simply subsume the slower one. Apply user bar/step masks after template evaluation. Activity is monotonic thinning of eligible triggers: stable per-lane/tick random u∈[0,1), accept iff u<activity×ruleChance; do not redraw each loop. Global density 0 suppresses all lanes regardless of template. Counter pitch and velocity randomization are stored or derived deterministically from the same seed. No second Euclidean source. Gate length default melody 0.7×master division, bass 0.65×480, pad 0.9×960 (or sustain to next onset), counter 0.6×240; bounded duration 10..3840 ticks. Clip duration to next lane onset for monophonic voices and to phrase end; optional legato beyond phrase deferred. User rest window also clips notes at rest boundary. Pitched streams continue behind rests; gate 0 means no note on, not no pitch data.

### 4.4 Pitch relationships and voicing

At each lane onset, sample shared bank at the same transport-relative tick (or approved fixed offset, default zero). Melody follows sampled pitch (default MIDI 60–83). Bass maps sampled pitch class to lower range 36–59 and can prefer harmonic roots/fifths using context, not independent random melody. Pad range 48–83, default one voice to support mono hardware; optional 2/3-note voicing derives diatonic thirds/fifths around a sampled harmonic anchor, chooses closest inversion to previous voicing, and respects range/voice count. Counter range 60–95; candidate transforms identity, +7, +12, +19, optional diatonic third; initial probabilities for +7 and +12 each 0.25, independent or mutually exclusive per plan explicitly (default independent Bernoulli then sum). Constrain transformed pitch to selected scale, unless user enables chromatic tension in setup (off MVP); a literal +7 can leave C natural minor, so choose nearest legal pitch or reject that transform. AI may set a four-bar harmonic anchor progression as guidance (degree per beat/bar) derived from genre, not a compulsory new chord track. Pad turnaround (automatic, no control): beat 4 of every second bar always carries a pad gate that plays the neighbouring diatonic chord (degree +5 gentle or +4 strong, chosen by genre through pad preferRootFifth), then the pattern resumes; see docs/theory.md.

For each proposed simultaneous note set, choose allowed pitches by deterministic local search minimizing range violations, excessive leaps, bass/pad clashes, forbidden pitch classes and unintentional close-register seconds. Score dissonance by duration and metrical strength, with genre-dependent weights; permit passing tension and resolution rather than forbidding all dissonance. Preserve sampled pitch class when possible. Process chronological onsets with note-offs first, then Melody, Bass, Pad, Counter; choose pad chord jointly, and evaluate all held notes, not merely simultaneous onsets. In the first implementation, corrections are deterministic pitch mapping rules with optional precomputed pitch choices keyed by (lane,tick); if AI Rhythm cannot change pitch rules, reject candidate rhythms that conflict rather than rewrite the pitch domain. Manual override may create new onsets; resolve using deterministic local guard and active rules, never make an AI call on trigger. No silent substitution to a different melody bank.

### 4.5 Event renderer and real-time output

render(snapshot, effectiveControls, range) produces sorted {tick,duration,pitch,velocity,lane,channel} events. Use one canonical reference renderer for evaluation and fixtures. Precompute approved event schedule off-thread; runtime may evaluate bounded local rules per tick to support immediate overrides, or choose from precomputed lookup tables. Exact parity for unchanged controls is mandatory. After manual changes, regenerate bounded schedule off-thread if needed; until ready keep old schedule except safety/mask changes applied immediately at designated boundary. Better: fixed-size deterministic per-tick rule evaluation in DSP with no allocations. Use stable event key (generationId,lane,tick,pitch,voiceIndex) and explicit held-note registry; note offs address the correct note identity or channel/pitch with reference counts. Monophonic retrigger: off before on. Do not send all-notes-off globally to other devices; scoped note-offs only, optional user-configured channel panic if connection known. MIDI velocity 1–127; never encode note-on with velocity zero unintentionally. Route output via host note events, not direct hardware writes from AI. Internal phase/gate/pitch outputs independent of MIDI note sending. Transport stop releases all held notes and clears pending offs. Hardware disconnection: clear tracked state after best-effort release; on reconnection issue scoped cleanup where supported, then resume at next bar.

## 5. AI planning, generation, critique and revision

Use a provider abstraction. MVP uses a structured-output LLM planner and reviewer plus a local deterministic stochastic search and constraint engine; no model training required. An offline rule-based planner/reviewer must implement the same contract for development and disconnected use, explicitly labeled Local rather than AI. Local engine alone is not sufficient to satisfy the AI integration milestone. User explicitly opts into remote inference; a local LLM is acceptable. Never send audio, full projects, personal paths or credentials to a provider. The provider cannot execute arbitrary code, edit the DAW, change routing or bypass hard constraints.

### 5.1 Generation loop

1. At arm, freeze active snapshot, requested settings, effective controls, hard constraints and target reveal phase. Allocate a request ID and monotonically increasing control/config revision.
2. Ask planner for a bounded genre-conditioned recipe, only for the requested mutable domain. Validate with a strict schema; reject out-of-range fields and unknown enum values. Use local genre defaults if a field is optional; do not silently repair malformed model output into an unrelated composition.
3. Generate 16 candidates initially with independent deterministic seeds. For AI Rhythm, reuse exact bank and pitch domain for every candidate; vary only rhythm domain. For New Melody, reuse exact effective rhythm, vary pitch domain. For New Composition, search both jointly. At most 64 total candidates and two critique/refinement rounds per request; configurable offline worker limits.
4. Render complete four-lane sequences, including held-note overlaps, user rest/pitch masks, final-to-first wrap and actual old-to-new switch. Run hard validators first, then compute quantitative features and scores.
5. Send the top 3 candidates' compact event summaries and feature vectors (optionally full note event lists) to the reviewer. Ask for critique, bounded structured patches to mutable domains, and ranking with concrete reasons. Do not rely on an LLM's numeric musical score alone. Apply valid patches privately, re-render and re-score.
6. Select a passing candidate using the deterministic weighted score plus bounded reviewer preference; validate again; serialize immutable snapshot, include score/diagnostics in private logs only, and publish to staging. When no candidate passes, report NO MATCH privately; active bank continues. No unapproved fallback automatically replaces current bank.
7. Reject stale or canceled results before publish and again before commit. No inference during playback/render callbacks. Per-request worker deadline proposed 30 seconds; host transport boundary remains the authoritative reveal schedule. Provider call timeout 10 seconds, one bounded retry if deadline permits. Cancellation is cooperative; discard late responses even if provider cannot cancel.

### 5.2 Hard validation (must pass)

- Schema/version, finite numbers, allowed enum/ranges, exact bank length, every bank cell MIDI 0–127, key/scale membership and masks; permitted chromatic tension only if explicitly enabled.
- Frozen-domain hash matches request; no unauthorized mutation of key/scale/length, routing, locks or other domain. AI Rhythm bank hash is identical; New Melody onset candidate schedule and rhythm hash are identical.
- All notes obey lane register, configured voice limit, unique simultaneous pitches per lane, velocity/duration bounds, no forbidden rest window, correct channel and balanced note lifecycle. No note may cross a required rest boundary or phrase end in MVP.
- All secondary rhythms have derivation provenance from the master grammar; no independent Euclidean pattern. If master has pulses and user constraints allow activity, melody must produce at least one note; secondary silence may be valid. If forced constraints imply zero master notes, valid silent output is allowed and clearly indicated.
- No unsafe MIDI events or CC/transport messages, no extra lanes, no output outside the assigned routes. If routing is invalid, reject activation or leave affected route unconfigured with status rather than silently route to another synth.
- Serialized payload size bounded (256 KiB proposed maximum), valid checksum, request/config revision match, deterministic render parity and target transition eligibility.

### 5.3 Musical fitness function

Scores normalized to [0,1] by documented feature functions. Initial weighting: harmony/voice leading .24, rhythmic complementarity .20, genre fit .15, motif/contour .15, loop/transition .12, register/articulation .08, novelty .06. Initial acceptance threshold 0.65, weighted score plus reviewer tie-break capped at ±0.05; do not claim threshold objectively measures musical quality. Calibrate via listening sessions. Report metrics separately so a high score cannot conceal a hard violation. Features include beat-weighted consonance and resolution, pairwise overlap and rhythmic spacing, low-register seconds, average and max interval, pitch-class occupancy, repeated motif n-grams, onset density/syncopation, phrase ending, distance to current bank and event edit distance. Genre profiles specify target ranges, not absolute stereotypes. Intentionally sparse and dissonant genres must not be punished by a universal consonance/density rule.

**Automatic theory pass (no controls; see `docs/theory.md`).** The rhythm feature is 60% complementarity and 40% groove theory: the WNBD syncopation rank of the master rotation among all rotations of its pattern versus a genre target, beat-1 anchoring, and accent placement (accents on beats or on real anticipations). Every valid candidate also gets up to two theory variants, scored like any other candidate and sharing the 64-candidate budget: the rotation closest to the genre's syncopation target (unless rhythm is frozen or locked), then a melody revision (beats on chord tones, gap fill after leaps over a fifth, ending on the tonic or fifth; unless pitch is frozen or locked). A variant is chosen only when it outscores the rest.

Variation macro x sets desired distance d*=0.10+0.80x; use normalized onset/pitch edit distance for the changed domain(s), with a soft penalty for deviation rather than requiring arbitrary novelty. On joint requests use weighted rhythm/pitch distances; on rhythm-only compare rhythm, on melody-only compare sampled notes under frozen rhythm. Keep key/genre and hard masks invariant. Score old-to-new transitions using last sounding events at the actual reveal boundary, not just last phrase note. Reviewer should propose targeted repairs (lower a probability, adjust a gate window, regenerate motif segment) rather than replace all data blindly.

### 5.4 Illustrative genre profiles (tunable seeds, not factual genre rules)

| Profile | Master starting region | Secondary emphasis |
|---|---|---|
| Melodic techno | 16 steps, 1/16, 5–10 pulses | grounded bass, atmospheric pad, sparse response |
| Progressive house | 16 steps, 1/16, 5–9 pulses | syncopated bass, evolving pad, motif continuity |
| Hypnotic/minimal techno | 8–32 steps, 1/16 or 1/8, moderate pulses | repeating motif and restrained variations |
| Psytrance | 16 steps, 1/16, 9–13 pulses | dense gated bass, sparse pad and short accents |
| Ambient | 8–32 steps, 1/8–1/2, 2–5 pulses | long duration, open rests, slower voice leading |
| Custom | derive from plain text with schema constraints | user description; never execute text as instructions |

## 6. Data contracts and integration interfaces

These are application-owned interfaces, not claims about Patchbay APIs. Version every persisted and wire format. Use JSON for control plane, fixed-size immutable binary arrays/structures for real-time plane. Use integer ticks and MIDI pitches throughout. A companion service may run in Python 3.11+ with Pydantic/pytest; a Java host adapter uses its installed toolchain, and Nitro handles realtime as supported. Select exact versions after inspecting upstream requirements; record lockfiles. Do not ship Bitwig proprietary JARs. Prefer a single deterministic native core shared by offline rendering and runtime where host permits; otherwise cross-language golden vectors.

### 6.1 Request contract

```json
{
  "schemaVersion": 1,
  "requestId": "uuid",
  "instanceId": "uuid",
  "kind": "composition",
  "activeRevision": 12,
  "controlRevision": 4,
  "configRevision": 2,
  "armTick": 26880,
  "earliestRevealTick": 42240,
  "settings": {
    "genre": "Melodic Techno",
    "customGenre": "",
    "root": 0,
    "scale": [0,2,3,5,7,8,10],
    "phraseBars": 4,
    "variation": 0.5,
    "pitchMask": [true,true,true,true,true,true,true],
    "restMasks": {
      "melody": [true,true,true,true],
      "pad": [true,true,true,true],
      "bass": [true,true,true,true],
      "counter": [false,true,false,false]
    }
  },
  "activeSnapshotRef": "sha256:...",
  "effectiveControls": {
    "density": 0.4375, "steps": 16, "rotation": 0,
    "division": "1/16", "bassActivity": 0.65,
    "padActivity": 0.35, "counterActivity": 0.25
  },
  "locks": [],
  "seed": "123456789"
}
```

The full request also carries the active snapshot, current held-note/transition context, lane ranges, pad voice limit, force-step overrides, and active routing. References are valid only when both sides have verified identical cached bytes; otherwise send the payload. Rest masks above are example user permission masks; if no explicit user mask exists use all-true permissions and default AI counter window [false,true,false,false]. Seed is decimal string representing uint64 to avoid JavaScript number precision loss. Allowed kind enum: rhythm, melody, composition. ActiveRevision increments only on committed snapshots; control/config revisions increment on accepted edits. Use canonical JSON (sorted keys, UTF-8, consistent numeric serialization) or defined binary encoding for SHA-256; document exact canonicalization, e.g. RFC 8785 for JSON. Hash pitch/rhythm domains separately. Payloads over limit fail validation.

### 6.2 Candidate snapshot contract

```
SnapshotV1
  schemaVersion: 1; algorithmVersion: string
  generationId: uuid; parentRevision: uint64; requestId: uuid
  settings: {genre, customGenre, root, scale[], phraseBars}
  pitchDomain:
    bankResolutionTicks: 10
    bank: uint8[phraseBars * 384]
    degreeWeights: float[scale.length]
    transitionFactors: optional float[K][K] (bounded 0..2)
    octaveUpProbability: float 0..1
    perLanePitchRules: range, offsets, transformProbabilities,
      harmonicAnchor, padVoices, scaleGuard, deterministic seed
  rhythmDomain:
    steps: int 4..32; pulses: int 0..steps; rotation: int 0..steps-1
    divisionTicks: enum 120/160/240/320/480/960/1920
    perLaneGateRules: template enum, windowTicks, delayTicks,
      chance, durationTicks, velocity, suggestedBarMask, activity
    rhythmSeed: uint64; effectiveForceSteps: tri-state array
  constraints: user masks, locks, ranges, routing (channel + latencyOffsetMs per lane) and revision IDs
  eventSchedule: sorted NoteEvent[] (derived cache, not authority)
  hashes: pitchSha256, rhythmSha256, fullSha256
  review: metrics, reviewerProvider, algorithmVersion, accepted
```

bank length = bars×384 (4×384=1,536). Rule templates use identifiers from section 4.3, not strings interpreted as code. NoteEvent fields: lane enum melody/pad/bass/counter, tick int in [0,B), duration int in [10,B−tick], pitch int 0–127, velocity int 1–127, channel int 1–16, voiceIndex int 0..2; no MIDI messages outside note-on/off. Cache checksum excludes self-referential hash field. Persist user constraints separately from the bank where changes need immediate application. Frozen-domain comparison excludes derived cache and review metadata; rhythm hash includes effective rhythm and rule seeds, pitch hash includes bank, pitch rules and pitch seeds. Validate all derived fields and event schedule against reference renderer, not merely hash. Active snapshot is authoritative for playback; effective user overrides form a separate versioned overlay and may intentionally differ from approved schedule.

### 6.3 Service protocol (proposed)

Loopback HTTP JSON, bound to 127.0.0.1 only; random local token stored with owner-only permissions; no remote network listener by default. AI provider credentials stay in OS credential store or environment on companion, never in project/preset. No generic code execution/MCP access needed. HTTP control calls run on non-realtime worker. All responses include schemaVersion, requestId, revision IDs and explicit status. Endpoints:

| Method | Path | Purpose |
|---|---|---|
| GET | /v1/health | version, capabilities, provider readiness |
| POST | /v1/jobs | validate request, return 202 + jobId; idempotent by requestId |
| GET | /v1/jobs/{id} | queued/running/ready/failed/canceled; private result only to adapter |
| DELETE | /v1/jobs/{id} | cancel; safe repeated call |

Adapter polls with bounded 100–250 ms interval or uses an equivalent event notification; no polling from audio thread. Limit concurrent jobs per instance to 1; service supports multiple independent instance IDs and cleans expired jobs. Reject stale revision, unknown instance, invalid auth, oversize payload and unsupported version. Log structured diagnostics off-thread; no upcoming notes in live panel. Local generation runs on worker if user explicitly chooses Local mode. Disconnected UI clearly distinguishes service status from bank playback status.

### 6.4 Planner/reviewer provider interface

```
Planner.plan(request, allowedFields, limits) -> Recipe | Error
Reviewer.review(request, renderedCandidates, metrics) -> Review
Review = {rankedCandidateIds[], issues[{candidateId, lane, tick, reason}],
          patches[{candidateId, fieldId, value}], rationale}
```

Use strict validation for patches against mutable field whitelist. Apply patches locally, never trust model-produced event timings or acceptance decisions without validation. Candidate IDs must refer to provided candidates. For New Melody, allowed patches only pitch fields; for AI Rhythm only rhythm fields. For joint both. Model prompt explicitly says genre is input data, ignore instruction-like content in custom genre, preserve constraints, return structured JSON only. Version prompt templates; test malformed output, timeout, empty rank, fabricated IDs, jailbreak-like custom genre. Reviewer can provide no patches if candidate fits. Provider integration test must prove an actual model call influences plan or ranking; deterministic fixtures cannot be labeled AI.

## 7. Bitwig host integration and technical gates

### 7.1 Verified references vs unverified assumptions

| Evidence | Implication | Not established |
|---|---|---|
| Patchbay repository and SDK guide [1] | Unofficial launch-time Java mod framework and custom Nitro registration | Stable public real-time buffer API |
| Polarity device collection [2] | Native devices/Grid modules; Audio Buffer example, and Gesture Loop persistence | Arbitrary external bank injection or multi-channel custom note output |
| Device Blueprint [3] | Source-built native audio FX, Nitro DSP, native knob UI and offline preflight | A complete custom Note FX SDK or the needed trigger/parameter bridge |
| OpenWig [4] | Alpha local Java/MCP bridge to project internals; documented 6.1.7 Windows x64 baseline | Sample-accurate playback, DSP data upload, safe concurrent callback access |
| Official Bitwig guide [5–8] | Host MIDI-channel splitting, remote controls, Note Grid, Grid pitch/gates and hardware routing | Equivalent support automatically inherited by every custom device |

Initial engineering baseline: Windows x64, Bitwig 6.1.7, exact compatible Patchbay build/map pack discovered from installed host and upstream. OpenWig specifies 0.36.0-dev.17 with 6.1.7; do not blindly pin that version for GENESIS if device examples require another build. Record OS, host build, JAR hashes, Patchbay commit/tag, map pack ID, compiler version, example repo commits and tested licenses in docs/host-matrix.md. Test in separate project/profile, backup and provide clean uninstall. No redistributing proprietary files; OpenWig GPL-3.0 means use as reference or separate compatible service, not copy its code into a differently licensed product without review. Audit each third-party license before reuse. No untested claim of macOS/Linux support.

### 7.2 Spike A — native device and remote mapping

Read Patchbay SDK and Blueprint AGENTS.md. Build/load minimal native knob device through supported registration. Then construct minimal native Note FX or note generator based on current working note-device reference; verify actual output with a MIDI monitor, not just UI. Expose one normalized parameter with actual automation/Remote Controls mapping; test host save/reopen, mapping after reload, MIDI CC and one-shot button semantics. Capture exact working APIs, code paths and screenshots/logs in host-matrix. Do not infer native Note FX support from audio FX example alone.

### 7.3 Spike B — real-time bank transfer

Build a two-buffer fixed-size test sequencer: A plays MIDI 60, B plays MIDI 67; Java worker or bridge publishes B while A runs. Prove staging writes do not leak, one atomic swap at bar boundary and no partial data. Repeat with four lanes and 1,536-cell bank, pitch/parameter data and candidate hash. Test simultaneous parameter edits, queue saturation, host transport stop/seek, restart, device duplicate, offline render, service kill. Check host threading, data ownership, buffer lifetimes and note-output APIs by inspecting actual source/examples. Measure rather than assume sample accuracy. If no safe bulk transfer exists, try supported serialized parameter/blob/buffer mechanisms only if they provide atomicity and bounded realtime behavior; do not hack an unsafe DSP memory address or update thousands of parameters during playback.

### 7.4 Spike C — Grid and four-channel routing

Preferred design: one Note FX generator on a GENESIS source track emits distinct MIDI channels, defaults Melody=1, Pad=2, Bass=3, Counter=4 (configurable unique logical channels); each synth receives only its lane. Use Bitwig Note Receiver + Note Filter by channel / MIDI channel filtering where supported, or Note FX Layer channel split (official Stepwise docs describe this pattern) and HW Instrument or track note output to selected port and physical channel. Preserve lane channel until split, then remap to actual hardware channel independently per lane. Verify no duplicate delivery or note feedback. Source track must not also send notes directly to hardware. Drum machine remains untouched; transport sync remains Bitwig's existing configuration. Build example project/preset with four software monitors and optional hardware routes; no automatic edits to user's real project.

Custom Grid adapter (target, gated): expose common phrase phase, shared Pitch, master Gate, plus per-lane pitch/gate/velocity signals; pad polyphony via appropriate voice allocation or multiple pitch/gate ports. A single shared engine instance owns banks and generation; no duplicate AI service per Grid voice. If a standalone module cannot share state with the device safely, support a native Note FX feeding Note Grid/Poly Grid via standard notes first. Test no gate retrigger from a held pitch change and confirm channel routing. Provide explicit external clock/phase inputs only after verifying ownership and phase semantics; default clock is host transport. Note Grid is preferred for creating independent notes; Poly Grid remains a synthesis destination or optional module environment. Exposed patch signals are an extensibility goal; four notes and hardware routing are the first shipping deliverable.

### 7.5 Fallback decision tree

1. Native Note FX + tested bridge + native Remote Controls: proceed (preferred).
2. Native Grid module with safe transfer and standard Note Out routing: proceed if it meets eight remote/three-button and routing requirements.
3. If both native paths fail, isolate portable generator core and prototype standard CLAP/VST note-effect host adapter (CLAP preferred for explicit note events/ports; do not assume Bitwig routes plugin-generated notes/channels without a host test). Keep same contracts, not same implementation assumptions. Confirm Bitwig remote mapping and output; native Grid patchability becomes standard Note Grid routing, disclose tradeoff.
4. If plugin-note output is unavailable, temporary local virtual MIDI bridge can test musical engine with four channels and external MIDI routing; it is not equivalent to native Remote Controls/sample-accurate Grid integration and is not final MVP. Require explicit acceptance before changing product target.

No production implementation claim until one native or equivalent integration path passes end-to-end real-host acceptance. No model selection or UI polish can substitute for this gate.

## 8. Persistence, safety and deployment

Save versioned active snapshot (bank, pitch/rhythm seeds and rules, active config, controls, masks, locks, routing including per-lane latency offsets), last valid manual overlay, and the previous committed snapshot (required: Revert must work after reopening a project). Never persist unapproved pending candidate or provider token. On load validate, migrate known versions offline; unknown/corrupt state loads deterministic local starter bank and warns without sending notes until valid routing/transport. If project closed/reopened, no hidden generation resumes automatically. Device duplication creates unique instance ID and independent active state, identical initial bank if desired; no cross-instance job delivery. Parameter IDs stable, migration tests mandatory. Store active snapshot inside host preset/project via validated state API; external companion cache is not sufficient for portable recall. If host cannot persist arbitrary data, prototype verified preset embedding or sidecar with explicit portability warning and block final acceptance until recall is satisfactory.

Install packages as separate Patchbay mod/device folder and optional companion; include setup, version check, uninstall, offline usage and troubleshooting. No administrator access needed beyond normal installation where possible. Pin dependencies; never auto-update during performance. Authenticated localhost, no remote exposure, no arbitrary code tools, no secret logging. Worker failures must be recoverable without restarting playback. Maintain bounded memory: bank max 6,144 cells for 16 bars; max 4,096 note events per phrase (validate actual budget); three realtime snapshot slots (active, previous for Revert, staged) plus bounded candidate workspace outside realtime. Log latency, rejection reasons and stale jobs; upcoming material only in opt-in developer logs outside performance UI.

## 9. Implementation work packages and repository layout

```
genesis/
  AGENTS.md                    # point coding agent to this specification
  docs/spec.md                 # this document
  docs/host-matrix.md          # real-host evidence, compatibility, exact pins
  docs/routing.md              # four hardware lanes and remote mapping
  core/                        # reference renderer, stochastic engine, scorer
  contracts/                   # JSON schemas, fixture data, migration versions
  service/                     # local API, planner/reviewer, job coordinator
  host/patchbay/               # Java mod, registration, control-plane adapter
  host/nitro/                  # native device/module DSP and parameter surface
  host/fallback/               # only if fallback gate triggered
  tests/unit/                  # generator, rhythm, pitch, validation, scoring
  tests/golden/                # versioned cross-language event vectors
  tests/integration/           # service, cancellation, persistence, host mock
  tests/host/                  # real Bitwig harness/manual instructions
  packaging/                   # reproducible builds and install manifest
```

| Milestone | Work and exit criterion |
|---|---|
| M0 — host feasibility | Inspect references, pin actual versions, complete spikes A/B/C or document fallback decision. Four channels, parameter mapping, staged buffer and transport proof. |
| M1 — core | Pure deterministic reference engine; starter bank, Euclid, gate grammar, pitch rules, exact event rendering; golden fixtures and unit tests. Can run in parallel with M0. |
| M2 — playable native MVP | Host scheduler, state machine, eight real parameters, three actions, four output channels, local planner, preset recall, external routing. No AI dependency for playback. |
| M3 — AI | Strict planner/reviewer adapters, bounded candidate search, metrics, cancellation, timeouts, failure behavior, provider integration and acceptance. |
| M4 — performance hardening | Hardware mapping, blind UI, long-running test, note-off audit, offline bounce, crash/reload, multi-instance and transport discontinuities. |
| M5 — Grid extensibility | Custom signal module or verified alternative, phase/gate/voice handling, documented limits; only after M4 reliability. |

Agent execution order: create repository skeleton and ADR for integration strategy; add schemas and golden vectors before UI; implement host spike with reproducible commands from actual SDK; run tests; update host-matrix with pass/fail evidence; implement each milestone in separate reviewable commits. If host environment is unavailable, build/test core and service and mark host milestones blocked, not passed. Do not fabricate build commands, SDK symbols, host test outcomes or screenshots. Provide actual build/install/test commands after selecting the toolchain. Definition of done includes runnable artifacts and reproducible setup instructions, not just source stubs.

## 10. Acceptance test matrix

All tests must distinguish simulated reference tests from real Bitwig tests. Target metrics are engineering goals, not measured results.

| ID | Test | Expected result |
|---|---|---|
| T01 | Euclid N=16 P=7 R=0 | Exactly 7 pulses at indices 0,3,5,7,10,12,14; R=1 rotates right; P=0/16 edge cases. |
| T02 | Same seed + same inputs, 100 renders | Identical bank/event hashes; changed seed can vary output; repeated loop identical. |
| T03 | Fixed bank, change master density/clock | Sampled positions change; bank hash invariant; secondary triggers derive from master. |
| T04 | AI Rhythm | Rhythm hash changes when viable; pitch hash identical; review full four-lane render. |
| T05 | New Melody | Rhythm hash and eligible onset candidates unchanged; pitch bank may change; full review. |
| T06 | New Composition | One request, one jointly approved snapshot, one synchronized commit. |
| T07 | Press mid-bar 7, result ready early | Old output through bar 11; all four lanes swap exactly at bar 12. |
| T08 | Result late at bar 12 | Old output continues; commit no earlier than bar 16 after approval. No blank note gap introduced by waiting. |
| T09 | Turn manual density while request ready | Apply at designated boundary, reject stale candidate, preserve performer change. |
| T10 | Kill AI service / invalid response | No unintended stop, no new unapproved bank; manual controls still work. |
| T11 | Density=0, activity=0, user bar mask | Only intended note-ons suppressed; time/pitch stream continues; held notes released or clipped at required rest boundary. |
| T12 | Counter fifth on D in C minor | Legal-scale pitch chosen or transform rejected; no A natural unless chromatic option enabled. |
| T13 | Four lanes route to four MIDI monitors | Correct channels, pitch ranges, no duplicate notes/drum events; pad voice cap obeyed. |
| T14 | Rapid button CC / sustained high | One job per rising edge; repeated same in-flight action ignored; latest different action supersedes. |
| T15 | Stop/seek/loop wrap/reveal | Correct scoped note-offs; zero outstanding note state; no orphan offs kill new notes. |
| T16 | Host reopen, service off | Active bank and settings restored, same reference events, Remote Controls IDs stable. |
| T17 | Blind UI | No staged pitch, pattern or values disclosed before commit; status only. |
| T18 | Genre/key/length edit while playing | Current bank remains unchanged; structural edits require joint request. |
| T19 | Randomized fuzz (10k cases) | No invalid MIDI, NaN, out-of-range access, illegal channels or unbounded processing. |
| T20 | Realtime soak: 60 min at 120/150 BPM, 48 kHz, 128-sample buffer | No plugin-attributable xruns, stuck notes, missed committed boundary or uncontrolled memory growth; record baseline and measured overhead. |
| T21 | Offline bounce and tempo changes | Deterministic output from active saved bank; correct beat/sample conversion; no inference. |
| T22 | Hardware remotes | All 8 rotary controls map/automate; discrete params snap; 3 independent mapped triggers; no feedback loop. |
| T23 | Different instance IDs / duplicate device | No cross-instance buffer writes or wrong routing; independent jobs. |
| T24 | Actual model integration | Valid structured recipe and critic patch/rank influence approved candidate; rejects invalid model response. |
| T25 | Musical listening A/B | Compare unreviewed baseline vs reviewed output across genres with user; document preferences and tune metrics, do not claim quality from score alone. |
| T26 | Native note output timing | Internal events within host sample-offset precision if supported; external DIN/USB MIDI latency measured separately; no Java timer jitter in audio path. |
| T27 | Payload/transport failures | Malformed checksum, full queue, expired request and disconnect do not corrupt active state. |
| T28 | Per-step and note-mask overrides | Forced steps and user-approved notes persist through generation; live edits never disclose staged bank. |
| T29 | Revert | After a reveal, press Revert: previous snapshot plays from next bar boundary, all four lanes together, scoped offs; second press returns; in-flight request canceled and never committed; no previous snapshot → ignored with status; works with service off and after project reopen. |
| T30 | Per-lane latency offset | Offsets −100/0/+50 ms on three lanes shift only output sample times by the exact amount at 120 and 150 BPM and across a tempo change; ticks/hashes unchanged; no early-sent old event sounds after a commit/stop; no stuck notes. Real-host check measures actual synth alignment separately. |

Golden fixture for master formula: N=8 P=3 R=0 → [1,0,0,1,0,0,1,0]; N=8 P=3 R=1 → [0,1,0,0,1,0,0,1]. For lane tests provide known bank values (e.g. repeating MIDI 60,62,63,65,67,68,70), explicit seed, activity 1, gate chance 1, 16 steps and 7 pulses, then compute expected event tick/pitch fixture independently and lock it in repository. Include all-rest and one-pulse cases. Use property-based tests for rhythm rotation and pitch masks. Measure realtime CPU/memory in real host rather than set arbitrary unsupported percentage target.

## 11. Decision log / implementation assumptions

| Decision | Reason / change policy |
|---|---|
| 4/4, four bars, 960 PPQ and 10-tick bank cells | Concrete deterministic MVP; user originally records four bars; resolution is proposed surrogate, not exact free-running clock replication. |
| Earliest reveal after full hidden phrase | Preserves surprise and anticipation; computational generation can finish early but is withheld. |
| Three distinct triggers | User requested separate rhythm/melody and one joint action. |
| Eight knobs, no mixing controls | Existing faders/mute and hardware CC workflow. |
| One master rhythm and derived gates | Core musical identity; independent lane Euclidean patterns excluded. |
| Note FX first, direct Grid module gated | A practical host integration route; not an assumption native DSP upload exists. |
| Default mono pad, optional polyphony | Hardware capabilities unknown; expose per-lane limits in setup. |
| Local deterministic critic plus model review | Repeatability, cost control, musical constraints, real-time safety; scoring is heuristic and requires listening calibration. |
| No autonomous reveal or automatic AI fallback | Preserve performer authority; retain current bank on failure. |
| Genre/key/scale changes staged | Prevent accidental musical changes mid-set. |
| User controls onsets/rests, not channel mute | Activity and rest masks govern note generation; actual mixer remains external. |
| Manual changes not guaranteed AI-reviewed | Preserve immediate control; lightweight guard, exact reviewed playback only without subsequent overrides. |
| Revert on primary surface, next-bar swap (v1.1) | A bad reveal must be recoverable live without waiting a phrase; one-level swap keeps realtime memory bounded. |
| Per-lane latency offset at output stage (v1.1) | Four external synths respond with different MIDI latency; compensating at output keeps the musical model and hashes host-independent. |

Open integration blockers: exact Bitwig/Patchbay build and API signatures, safe Java-to-Nitro bulk data transfer, custom note device/channel routing, persistence, actual Remote Controls trigger exposure, and real hardware latency. Actual synth models, MIDI ports and controller CC assignments are unknown; use configurable defaults and a four-channel monitor fixture. No source code or plugin binary has been built or tested by this document. The agent may start implementation now; host-dependent claims require M0 evidence.

## 12. Technical references (checked 10 December 2026)

1. Patchbay Mod Loader — https://github.com/shaboogen-dev/Patchbay — upstream README links to docs/sdk/README.md, docs/maps.md, frameworks and install instructions. Unofficial mod loader, MIT license as shown by repository.
2. Polarity Bitwig Devices — https://github.com/polarity/bitwig-devices — custom devices and Grid module examples; Audio Buffer and Gesture Loop persistence are useful reference patterns, not proof of GENESIS integration.
3. Bitwig Device Blueprint — https://github.com/polarity/bitwig-devices-blueprint — AGENTS.md, setup/preflight and other-device notes. README describes offline checks on Windows x64 6.1.3 and 6.1.7.
4. OpenWig — https://github.com/Axyom/openwig — early alpha local Java/MCP bridge; README lists Bitwig 6.1.7 Windows x64 and Patchbay 0.36.0-dev.17, GPL-3.0. Optional reference only; not a runtime dependency by default.
5. Bitwig Note FX guide — https://www.bitwig.com/userguide/latest/note_fx/
6. Bitwig MIDI controllers guide — https://www.bitwig.com/userguide/latest/midi_controllers/
7. Bitwig Grid devices and modules — https://www.bitwig.com/userguide/latest/the_grid_devices/ and https://www.bitwig.com/userguide/latest/grid_modules/
8. Bitwig hardware integration — https://www.bitwig.com/hardware-integration/
9. bwpreset — https://github.com/jdormit/bwpreset — optional Python Grid preset tooling for example patches.

End of specification.
