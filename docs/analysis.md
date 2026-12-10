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

The **Song** tab of `GENESIS.exe`: choose a file, Analyze, review the ticked rows
(double-click to tick or untick), then Apply to the device. The tab lives in
`packaging/launcher/genesis_launcher/gui.py` and uses `genesis_launcher.song`:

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
2. Options: **Quick** (up to 2.5 min of the song's main part with a beat, about 25 s;
   default) or **Whole song**
   (slower, blurs songs that change key); **Detect notes** (default on: it fixes the scale
   choice, see Accuracy); **Save notes as MIDI** (a file to drag into Bitwig).
3. **Analyze** with a progress bar, a stage label and **Cancel**. Log each stage with a time.
4. A table of every settable value with its confidence (green/amber/red) and a **Use**
   checkbox, pre-ticked from `plan[].apply`: low-confidence rows and genre start unticked,
   and the row says why. Tempo, meter and detected notes are info rows (tempo is a Bitwig
   setting: "set Bitwig's tempo to 121 bpm"). So are the tempo alternatives and one row per
   part of the song ("Part 0:48-8:34: 121.1 bpm, A# Natural Minor - analyzed for the
   settings"). A tempo picker can rerun with `Options(tempo=...)` (`song.tempo_choices`).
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
basic-pitch is installed); `--tempo BPM` (use this tempo, e.g. one of the listed
alternatives, instead of estimating it); `--no-sections` (skip the whole-song section map);
`--midi FILE`; `--groups key,scale,genre,phrase,rhythm,lanes`
(which groups count as "apply"); `--json`; `--out FILE`. Exit codes: 0 ok, 2 bad input
(type, size, unreadable, shorter than 8 s), 3 analysis libraries not installed.

### Service API (loopback, bearer token)

- `POST /v1/analyze` `{"path": "<absolute local file>", "seconds": 150 | 0, "notes": null,
  "groups": [...], "tempo": null | 40..250, "sections": true}` → `{"schema", "analysis", "plan", "preset", "deviceSettings",
  "deviceSettingsConfidence"}`. `deviceSettings` is `{genre, root, scale, phraseBars}` with
  device names. Takes a path to a file that
  is already on this computer: no upload. One analysis at a time (409 `analysis_busy`).
- `POST /v1/analyze/apply` `{"slot": 1..4, "writes": [{"paramId", "value"}]}` → bridge op `P`
  to that slot's device, written immediately. Only the nine parameters below are accepted.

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
`onnxruntime`. `packaging/build_exe.ps1` bundles these libraries (and the basic-pitch model) into
`GENESIS.exe` when they load in the build venv; build with `-Python` pointing at a venv on a
short path (next paragraph). Without them the exe still builds, and its Song tab says the
analysis is not installed. The exe built on 2026-12-10 includes them (about 149 MB) and ran
a note-detection analysis on a test file.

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

## Sections and tempo choices

A song is often not one tempo or one key. Before the detailed analysis, one light pass over
the **whole** file (about 4 s for 10 minutes) maps its parts (`analysis.sections`):

- Boundaries come from a novelty curve over 2 s blocks: the change between the 16 s before
  and after, in harmony (chroma), loudness, bass weight, drum activity, brightness and the
  local tempo pulse. Parts are at least 16 s long; neighbours that end up equal are merged.
- Each part gets its own tempo (same sub-bin refinement as the main estimate), key and scale
  (chroma + bass), loudness relative to the loudest part, and whether it has a beat.
- `sections.summary` says whether the tempo or key changes; the warnings list them grouped,
  e.g. `tempo changes: 121 bpm (0:48-8:34), 161 bpm (8:34-10:10)`.
- **Quick mode listens to one part**: the main part with a beat (long and loud), not a fixed
  slice from 20 %. `sections.analyzed` says which and why. Whole-song mode still analyzes all.

**Tempo alternatives** (`tempo.detail.alternatives`): the same pulse counted differently
(half, double, x2/3 triplet feel, x3/2, x3/4 dotted feel, x4/3), with their periodicity
strength relative to the estimate, plus the tempo of every other part with a beat. Different
tools disagree on exactly these ratios (see the real-song run below). Rerun with
`--tempo BPM` (API `"tempo"`, launcher `Options(tempo=...)`) to use one: grid, density,
phrase and genre are then computed on that beat. `tempo.detail.source` is `estimated` or
`chosen`. The launcher lists the choices (`song.tempo_choices`) and shows one row per part.

## Accuracy benchmark

`python -m genesis_service.analysis.bench [--notes] [--real truth.json] [--out report.json]`
scores the analysis on songs with known answers:

- 14 **synthetic** songs (`analysis/synth.py`, generated, nothing recorded): house, techno,
  trance, psy (Phrygian), D&B, half-time, triplet house, swung Dorian, downtempo, ambient
  without drums, harmonic minor, and three multi-part songs (intro + drop, key change, tempo
  change).
- **Real** songs from a JSON list you keep outside git (`analysis_samples/` is ignored):
  `[{"path", "bpm" (number or list), "root" (0-11 or list), "scale", "division"}]`, any field
  optional.

Results (`tests/host/evidence/2026-12-10_analysis_benchmark.json`, notes on):

| Check | Before this change | Now |
|---|---|---|
| Tempo exact (within 2 %) | 12/14 | 13/14 (+ real song 2/2) |
| Tempo up to half/double/triplet/dotted, or in the offered alternatives | 13/14 | 14/14 (+ 2/2) |
| Key root | 14/14 | 14/14 (+ 2/2) |
| Grid (1/4, 1/8, 1/16, 1/16T) | 10/12 | 12/12 |
| Number of parts (multi-part songs) | 0/3 (no sections) | 3/3 |
| Scale | 9/12 | 9/12 |

What changed to get there: tempo refinement as a cascade over 1-2-4-8-16 beats (the old
one-shot search jumped to a neighbouring 16th at 145 bpm and said 140.6); a cross-check
against the part's own tempo (librosa's prior said 112 for a 140 bpm drop); 8th-note
grooves recognized by their phase lock to the 8th grid even with ghost onsets; triplets must
beat the 8th grid too; quick mode analyzes one part instead of a blend.

The remaining misses: the half-time case reads 170 for 85 (listed as an alternative), and
three scales between neighbouring modes (Phrygian/Dorian/Harmonic Minor read as Natural or
Melodic Minor). In those synthetic songs the distinguishing note is quiet, and basic-pitch
barely transcribes the synthetic melody (203 notes in 40 s, mostly bass), so the scale falls
back to audio chroma, where the top two scales are within 0.01-0.04.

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
- **Tempo**: one value per part; a drifting or live-played tempo gives an average. Songs that
  change tempo are split into parts (see above). Half/double/triplet/dotted readings are
  offered as alternatives; pick one with `--tempo`.
- **4/4 only**: the meter check only distinguishes 3 from 4 beats per bar.
- `madmom` (better beat/downbeat tracking) did not build on Windows/Python 3.11 (needs
  Cython at build time; not pursued).

## Real-song run (2026-12-10)

The user supplied a 10-minute track (not committed; only derived numbers in the evidence).
Its embedded cover art identified it as Shpongle, "Divine Moments of Truth" (1998), a
psychedelic downtempo track the user called "very hard". Published values disagree with each
other:

| Source | Tempo | Key |
|---|---|---|
| AcousticBrainz (Essentia, 6 of 37 submissions read) | 121.0 (second peak 157) | D# minor; chord-based A# minor |
| Beatport, 2017 remaster (search snippet only) | 121 | A# minor |
| Beatport, original mix (search snippet only) | 160 | Bb minor |
| Spotify-derived sites (songbpm, tunebat, 12notez) | 91 | F# major |
| Genre (Wikipedia) | psybient / world | |

91, 121 and 160 are each about 4/3 apart, and no human-verified value was found.

**What the section pass found** (`2026-12-10_song_analysis.json` quick, `..._whole.json`):

| Part | Tempo | Key (chroma + bass) |
|---|---|---|
| 0:00-0:48 intro, no beat | - | A# major |
| 0:48-8:34 (dip at 6:54) | **121.1** | A# major (audio) / **A# natural minor** (with notes) |
| 8:34-10:10 | **161.5** | A Phrygian / A# Lydian (both the F major note set) |

So the song **does** change tempo: 121 bpm for most of it, then x4/3 = 161 for the last
1.5 minutes. That explains why Essentia says 121 and Beatport 160. Spotify's 91 is 121 x 3/4
and is offered as an alternative too. Both readings now appear in the result: 121.1 as the
tempo, 161.5 ("tempo of section 8:34-9:36 (x4/3)") and 90.8 among the alternatives.

Main result (quick mode, notes on, part 0:48-3:18): tempo 121.09, key **A# natural minor**
(key conf 0.47, scale conf 0.60), grid 1/16T (hi-hats lock to triplets: 0.55 vs 0.03 on
straight 16ths), bass 0.87, pad 1.00. Key and tempo agree with Beatport's remaster listing and
with Essentia's tempo and chord key.

**Genre is wrong**: Progressive House 0.44 (whole song 0.50). The right family (psybient,
psychill) is not one of the 14 device genres, and the heuristic's Psytrance window starts
at 138 bpm. Genre starts unticked for this reason. The phrase length (conf 0.02-0.17) is not
applied.

## Not verified (BLOCKED until done by hand)

1. Launcher window: the Song tab itself is built on main. Here only the non-GUI helper
   (`genesis_launcher.song`) and a real analysis child process were run.
2. Apply with Bitwig open: `P` writes of `setup.key/scale/genre/phrase_bars` reach the device
   and show in its panel. The bridge accepts any id in the device's parameter list, and the
   setup ids are there (docs/device.md), but that path was only tested against a fake bridge.
3. `GENESIS.exe` built with PyInstaller: the Song tab should report "not installed"
   (exit 3), since the bundle has no librosa. Not built in this change.
