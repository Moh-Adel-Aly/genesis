# Song analysis: feed GENESIS a song

Pick an audio file. GENESIS reads its tempo, key, scale, groove and lane activity, and turns
them into device settings you can apply with one click. Everything runs **on this computer**:
no audio, file path or result is sent to any AI provider. Only the derived settings (key,
scale, genre, density and so on) may later go into a normal job request, like knob values do.

Status: CLI, service routes and launcher logic are tested (simulated, synthetic audio). It ran
on one real song (below). The launcher **window** and **Apply to a running Bitwig** were not
run in a real session yet: **BLOCKED / not verified** until done by hand (see the end).

## Use it

### In the GENESIS window

The **Song** tab of `GENESIS.exe` (choose a file, Analyze, review, Apply to the device) is
built on `main` in `packaging/launcher/genesis_launcher/gui.py`. It calls `POST /v1/analyze`
and writes the setup values with `POST /v1/slots/{slot}/settings`. This branch provides the
analysis and a helper for that tab, `genesis_launcher.song`:

- `Run(song, Options(whole_song, notes, midi), on_progress, on_log, on_done)` runs the
  analysis in a child process (`GENESIS.exe --run-analysis ...`), so the window never freezes
  and **Cancel** works. Progress arrives as fractions plus messages, and library chatter is
  filtered out of the user log. The result JSON (and optional MIDI) is saved in
  `%LOCALAPPDATA%\GENESIS\analysis\`. Exit code 3 becomes an "install the analysis extra"
  message.
- `info_rows(result)`, `summary_text(result)`, `confidence_level(c)` (high ≥ 0.6, medium
  ≥ 0.3, low) for the table and the clipboard.
- `apply_to_device(slot, rows)` posts ticked rows to `POST /v1/analyze/apply`, with
  user-facing errors (service not running, bridge unreachable).

Recommended UX for the tab (the user asked for clear options and logs):

1. **Choose song...**, then a file name and size. Say plainly that the file stays on this computer.
2. Options: **Quick** (2.5 min from 20 % into the song, about 20 s; default) or **Whole song**
   (slower, blurs songs that change key); **Detect notes** (default on: it fixes the scale
   choice, see Accuracy); **Save notes as MIDI** (a file to drag into Bitwig).
3. **Analyze** with a progress bar, a stage label and **Cancel**. Log each stage with a time.
4. A table of every settable value with its confidence (green/amber/red) and a **Use**
   checkbox, pre-ticked from `plan[].apply`: low-confidence rows and genre start unticked,
   and the row says why. Tempo, meter and detected notes are info rows (tempo is a Bitwig
   setting: "set Bitwig's tempo to 121 bpm").
5. **Apply ticked settings** with a slot picker. Then say what happens next: key, scale,
   genre and phrase apply with the next New Composition; density, grid and lane activity
   change immediately.
6. **Copy summary** and **Open results folder**.

### Command line

```powershell
.venv\Scripts\python -m genesis_service analyze "C:\Music\track.mp3"
.venv\Scripts\python -m genesis_service analyze track.mp3 --json --out result.json
.venv\Scripts\python -m genesis_service analyze track.mp3 --full --midi notes.mid
```

Options: `--seconds N` (default 150) or `--full`; `--notes` / `--no-notes` (default: on when
basic-pitch is installed); `--midi FILE`; `--groups key,scale,genre,phrase,rhythm,lanes`
(which groups count as "apply"); `--json`; `--out FILE`. Exit codes: 0 ok, 2 bad input
(type, size, unreadable, shorter than 8 s), 3 analysis libraries not installed.

### Service API (loopback, bearer token)

- `POST /v1/analyze` `{"path": "<absolute local file>", "seconds": 150 | 0, "notes": null,
  "groups": [...]}` → `{"schema", "analysis", "plan", "preset", "deviceSettings",
  "deviceSettingsConfidence"}`. `deviceSettings` is `{genre, root, scale, phraseBars}` with
  device names, the body that `POST /v1/slots/{slot}/settings` takes. Takes a path to a file that
  is already on this computer: no upload. One analysis at a time (409 `analysis_busy`).
- `POST /v1/analyze/apply` `{"slot": 1..4, "writes": [{"paramId", "value"}]}` → bridge op `P`
  to that slot's device, written immediately. Only the nine parameters below are accepted.
  It covers density, division and lane activity too. `POST /v1/slots/{slot}/settings` (on
  main) covers only the four setup values.

Errors: 400 `invalid_request` / `invalid_path` / `invalid_writes`, 422 `invalid_audio`,
502 `bridge_refused`, 503 `analysis_unavailable` / `bridge_unavailable`. Logs record only the
event, status, duration, slot and count: never the path, file name or musical results.

## Install

```powershell
.venv\Scripts\python -m pip install -e ".[analysis]"
.venv\Scripts\python -m pip install --no-deps basic-pitch==0.4.0
```

`--no-deps` matters. On Python 3.11/Windows, a normal `pip install basic-pitch` pulls
TensorFlow 2.15 (about 500 MB) and downgrades numpy to 1.26, which breaks the repo's
`numpy==2.4.6` pin. With `--no-deps`, basic-pitch uses its ONNX model on the pinned
`onnxruntime`. The packaged `GENESIS.exe` does **not** include these libraries. Its Song tab
then says how to install them and to start the launcher from source.

**Long folder paths.** Windows could not load the native libraries (onnxruntime, cffi,
llvmlite) from a venv whose path is very deep (about 200+ characters; error "The filename or
extension is too long"). The same versions load fine from a short path such as
`C:\GENESIS\.venv`. Keep the repository in a short folder.

## What is extracted and how it maps

| Result | Method | Device parameter (normalized write) | Applied by default |
|---|---|---|---|
| Tempo (bpm) | librosa onset strength of the percussive part → `feature.tempo` → refined over 8 beats of onset autocorrelation (sub-percent); half/double-time folding into 90–180 | none (Bitwig tempo; shown only) | – |
| Meter | beat-level onset autocorrelation, 3 vs 4 | none; non-4/4 gives a warning (GENESIS is 4/4 only) | – |
| Key (root) | CQT chroma of the harmonic part + bass chroma vs Krumhansl–Kessler profiles | `setup.key` = root/11 | yes, if confidence ≥ 0.35 |
| Scale | fit of the 11 device scales for that root; with notes: chroma 35 % + transcribed notes 65 % | `setup.scale` = index/11 | yes, ≥ 0.30 |
| Genre | heuristic on tempo + traits (below) → one of the 14 device genres; **Custom** + hint words if nothing fits | `setup.genre` = index/13 | **no** (rough guess) |
| Phrase bars | bar self-similarity (each beat's chroma and timbre) at 2/4/8/16-bar lags | `setup.phrase_bars` = index/3 | yes, ≥ 0.35 |
| Density | share of grid slots per bar with a melodic onset (harmonic part, 300–4000 Hz) | `rhythm.density` (0..1; the device rounds to pulses/steps) | yes, ≥ 0.30 |
| Division | do melodic onsets lock to quarters, 8ths, 16ths or a triplet grid (circular phase statistics, offset-free) | `rhythm.division` = index/6 | yes, ≥ 0.30 |
| Bass activity | onsets per 8th in 30–160 Hz (harmonic) × low-band presence | `lane.bass.activity` | yes, ≥ 0.30 |
| Pad activity | share of time with steady mid-band (200–2000 Hz) harmonic energy | `lane.pad.activity` | yes, ≥ 0.30 |
| Counter activity | onsets per 16th in 2–8 kHz (harmonic) × high-band presence | `lane.counter.activity` | yes, ≥ 0.30 |
| Notes (optional) | basic-pitch (ONNX): melody = highest note per 1/16, bass = below E3; per-lane pitch-class profile, register, notes per bar, in-scale share, **degree weights** (the shape of the device's degree weights) | none yet (informational, MIDI export) | – |

Never written: tempo, rotation, steps, `generation.variation` (never AI- or
analysis-controlled), latency, pad voices, action triggers.

For a job request, `mapping.seed_request(analysis, base_request)` fills `settings` (genre,
customGenre, root, scale intervals, phraseBars, full pitch mask, rest masks resized to the
phrase with the default counter window) and `effectiveControls` (density as pulses/16, steps
16, rotation 0, division, lane activities). It also sets kind `composition` and moves
`earliestRevealTick` to at least one new phrase after `armTick`. It is checked against
`genesis_core.validate.validate_request` in the tests. The `preset` block of every result
holds the same `settings`/`effectiveControls`, plus the Bitwig tempo and meter.

Genre traits: four-on-the-floor kick (low-band percussive onsets on beats), offbeat hats,
syncopation, harmonic share (HPSS), brightness (spectral centroid), pad presence, 16th
basslines, percussive share, density, bar-to-bar harmonic repetition, minor key. Each genre
has a tempo window (e.g. Deep House 115–124, Trance 130–142, Psytrance 138–150, D&B 160–180
with half-time accepted) and a weighted trait mix; softmax gives the confidence. If the best
fit is below 0.55, the result is **Custom** with hint words from the closed Custom vocabulary
(`sparse`, `dense`, `melodic`, `syncopated`, `repetitive`). `genesis_core.genres` understands
those words.

## Accuracy and limits (read this before trusting a number)

- **Confidences are margins, not probabilities.** 0.5 means the winner clearly beat the
  runner-up on this song, not "50 % likely".
- **Key root** is the most reliable value. **Relative keys** (C major / A minor) share their
  notes, so a low key confidence usually means one of those two. **Major vs minor on the same
  root** can change between sections.
- **Scale from audio alone** leans towards scales with a raised 6th/7th (Melodic/Harmonic
  Minor). CQT chroma contains overtones, and the 5th harmonic adds a major third above every
  bass note. With **Detect notes** on, transcribed notes decide instead. Keep it on.
- **Genre is a heuristic.** There is no trained model that knows these 14 sub-genres and
  installs on Windows: Essentia's genre models need `essentia`/`essentia-tensorflow`, and on
  2026-12-10 `essentia` failed to build and `essentia-tensorflow` had no Windows wheel.
  Neighbouring genres (Progressive House / Melodic Techno / Deep House) are close calls, which
  is why genre starts unticked.
- **Phrase length** is often unclear. Many electronic tracks loop one chord for long stretches,
  so 4 vs 8 bars cannot be told from harmony. It is applied only when confident.
- **Lane activity** values are rough proxies. Mixes do not label which sound is "pad" or
  "counter". Treat them as a starting point for the knobs.
- **Tempo**: drifting or live-played tempo gives one average value. Very slow or very fast
  songs may be read at half or double time (alternatives are listed in `tempo.detail`).
- **4/4 only**: the meter check only distinguishes 3 from 4 beats per bar.
- `madmom` (better beat/downbeat tracking) did not build on Windows/Python 3.11 (needs
  Cython at build time; not pursued).

## Real-song run (2026-12-10)

`tests/host/evidence/2026-12-10_song_analysis.json`: a random 10-minute track the user
supplied (not committed; only derived numbers in the evidence). Quick mode (150 s from 122 s),
notes on, 20 s:

| Value | Result | Believable? |
|---|---|---|
| Tempo | 121.05 bpm (conf 0.40; an earlier unrefined build said 123.05, one tempogram bin away) | Likely; 4/4 kick found on 99 % of beats. Not checked against a reference. |
| Key | A# (Bb) minor, scale Natural Minor (key 0.47, scale 0.51) | Audio and transcribed notes agree on A#. Bass 81 % on A#. The whole-song audio-only run says A# **major**: the quality changes across sections. |
| Genre | Progressive House 0.37 (Melodic Techno 0.35 next) | Plausible family (123 bpm, steady kick, strong pads), but a coin toss between the two. Not applied by default. |
| Phrase | 8 bars, conf 0.17 | Unclear; not applied. |
| Grid / density | 1/16T, density 0.44 | Hats and melody both lock to a triplet grid (6 per beat), not straight 16ths: a shuffle/triplet groove. |
| Lanes | bass 0.83, pad 1.00, counter 0.03 | Heavy sustained pads and a busy bassline fit the numbers. Counter is near zero. |

Nobody has listened to compare, so these are **plausible, not verified**.

## Not verified (BLOCKED until done by hand)

1. Launcher window: the Song tab itself is built on main. Here only the non-GUI helper
   (`genesis_launcher.song`) and a real analysis child process were run.
2. Apply with Bitwig open: `P` writes of `setup.key/scale/genre/phrase_bars` reach the device
   and show in its panel. The bridge accepts any id in the device's parameter list, and the
   setup ids are there (docs/device.md), but that path was only tested against a fake bridge.
3. `GENESIS.exe` built with PyInstaller: the Song tab should report "not installed"
   (exit 3), since the bundle has no librosa. Not built in this change.
