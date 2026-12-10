# Symbolic music evaluation metrics, learned critics and preference calibration for the GENESIS scorer

Research date: 2026-12-10. Grounding comes from reading `docs/spec.md` §5.1–5.4 and §10 (T24, T25), and `core/genesis_core/scoring.py`, `genres.py` and `pitch.py`. In this notes file, "current scorer" means `score_events()`. It has seven features (harmony .24, rhythm .20, genre .15, motif .15, loop .12, register .08, novelty .06), `ACCEPT_THRESHOLD = 0.65` and `REVIEWER_BONUS_CAP = 0.05`. Every feature is a genre-relative `fit(v, lo, hi)` against the `GenreProfile` ranges. Consonance comes from a hand-made 12-entry interval-class table `_CONSONANCE`. Motif is scored by interval 3-gram repeat rate.

Evidence labels: **[peer-reviewed]**, **[preprint]**, **[README/code claim]** (taken from a repository's README or source, checked through the GitHub API), **[inference]** (my own reasoning, not sourced).

---

## Q1. Which music-theory-aware objective metrics fit symbolic multitrack loops, and which can be computed in milliseconds per candidate?

### Takeaway
Most of the standard symbolic metrics are simple counts and histograms over a pianoroll. Examples are MusPy's pitch-class entropy, scale consistency, groove consistency, empty-beat rate and polyphony, plus mgeval's pitch-class transition matrix and IOI histograms. On one 4-bar, four-lane loop they take microseconds to a millisecond in pure Python, so GENESIS can reimplement them directly on `NoteEvent` lists without new dependencies. Three upgrades have the most value. (a) Replace the ad-hoc `_CONSONANCE` table with a published consonance model, precomputed as a lookup table. (b) Add a spiral-array tonal-tension curve (Herremans/Chew), ported from partitura's Apache-2.0 implementation. (c) Add an IDyOM-style information-content (IC) measure from a small self-written variable-order Markov model. The existing IDyOM ports are GPL and can only be used as references.

### Cited Findings
- MusPy (MIT, last push 2026-03-11, about 532 stars) ships these metrics: `n_pitches_used`, `n_pitch_classes_used`, `pitch_range`, `empty_beat_rate`, `empty_measure_rate`, `polyphony`, `polyphony_rate`, `pitch_in_scale_rate(root, mode)`, `scale_consistency`, `drum_in_pattern_rate`, `drum_pattern_consistency`, `pitch_entropy`, `pitch_class_entropy` and `groove_consistency(measure_resolution)` **[README/code claim]** — [muspy/metrics/metrics.py](https://github.com/salu133445/muspy/blob/main/muspy/metrics/metrics.py); [repo](https://github.com/salu133445/muspy)
- mgeval (Yang & Lerch) defines per-sample features: pitch count, 12-bin pitch-class histogram, 12×12 pitch-class transition matrix, pitch range and average pitch interval. The README lists further features, including IOI and note-length histograms. It compares sets with "absolute" metrics and with "relative" metrics such as generated vs training. The repo has **no LICENSE file** (the GitHub license API returns 404) and was last pushed 2021-08-02. Treat it as reference only. **[README claim]**; the paper is *Neural Computing and Applications* (DOI 10.1007/s00521-018-3849-7). I could not open it because of a paywall redirect — [mgeval](https://github.com/RichardYang40148/mgeval)
- Kader & Karmaker's 2025 survey describes pitch-class-histogram entropy this way: low entropy means clear tonality, high entropy means "unstable, scattered tonality". It credits the metric to Wu & Yang (2020). It also lists chord-histogram entropy, scale consistency (noting that its use is not standardized), grooving-pattern similarity (XOR between binary onset patterns) and Information Rate (mutual information under a first-order Markov chain, Lattner et al. 2018) as a repetition-structure measure **[preprint]** — [arXiv:2509.00051](https://arxiv.org/abs/2509.00051)
- partitura (Apache-2.0, last push 2026-12-07, about 386 stars) has `partitura/musicanalysis/tonal_tension.py` with `estimate_tonaltension`. The function implements Chew's spiral array and the Herremans & Chew (2016, TENOR) "tension ribbons", using only numpy and scipy (default weights 0.516/0.315/0.168, α = β = 0.75) **[code claim]** — [tonal_tension.py](https://github.com/CPJKU/partitura/blob/main/partitura/musicanalysis/tonal_tension.py); [repo](https://github.com/CPJKU/partitura)
- midi-miner (GPL-3.0, last push 2024-06-18) computes the three Herremans tension measures: cloud diameter, cloud momentum and tensile strain. The default window is one bar and can be set per beat with `-w`. The README cites its use as a control signal for a tension-conditioned VAE (Guo et al. 2020) **[README claim]**. Because it is GPL, use it as a reference only — [midi-miner](https://github.com/ruiguo-bio/midi-miner)
- Harrison & Pearce (2020) evaluated 20 consonance models on perceptual data from more than 500 participants. On the Bowling et al. (2018) dataset:
  - Hutchinson–Knopoff interference: r = .77
  - Harrison–Pearce periodicity/harmonicity: r = .72
  - corpus-based cultural familiarity: r = .72
  - the composite model: r = .88 [.85, .90], significantly better than every single model
  - the simple symbolic models of Huron (1994, dyadic sums) and Parncutt (1988) "perform remarkably well given their simplicity"

  The authors say generalization across the other datasets is "qualified". They conclude that consonance is composite: interference, plus periodicity/harmonicity, plus familiarity **[peer-reviewed, Psychological Review 127(2):216–244, DOI 10.1037/rev0000169]** — [PMC7032667](https://pmc.ncbi.nlm.nih.gov/articles/PMC7032667/)
- The composite model and 15 other models are released in the R package `incon`. Its GitHub license reads "NOASSERTION" and the last push was 2024-02-06 — [pmcharrison/incon](https://github.com/pmcharrison/incon). For Python, `dissonant` (MIT, last push 2018) implements Plomp–Levelt, Sethares (1993), Vassilakis and other roughness models over harmonic partials **[README claim]** — [bzamecnik/dissonant](https://github.com/bzamecnik/dissonant)
- IDyOM: the reference Lisp implementation is GPL-3.0 and active (last push 2026-10-12) — [mtpearce/idyom](https://github.com/mtpearce/idyom). The Python port IDyOMpy is also GPL-3.0 (last push 2025-08-01) — [GuiMarion/IDyOMpy](https://github.com/GuiMarion/IDyOMpy). Both are reference only.

### Inferences (concrete mapping onto `scoring.py`)
- **Cost.** Every metric below is O(n²) or better on n of about 20–200 events. This matches the existing `_segments` sweep, which already does pairwise work, and adds less than 1 ms each in CPython. The budget is 64 candidates × ≤3 scorings per request, against a 30 s deadline. **[inference]**
- **Metrics worth adding:**
  - **Pitch-class entropy** (MusPy formula, normalized by log2(12), or by log2(|scale|) under masks) as a `motif` sub-term. Add a genre range in `GenreProfile`, e.g. `pc_entropy: Span`. It partly overlaps `pc_occupancy` but is weighted by duration and count, so it can replace occupancy. **[inference]**
  - **Groove consistency.** MusPy's definition is 1 − mean Hamming distance between consecutive bars' onset vectors. GENESIS should compute it per lane at 1/16 resolution, *including the bar-4 → bar-1 wrap pair*. It is the natural measure of "hypnotic restraint" for the Hypnotic/Minimal profiles and could replace part of `motif_repetition` for rhythm-only requests. Add `groove_consistency: Span` per profile. **[inference]**
  - **Empty-beat rate / polyphony rate** per lane pair. These are cheap sanity metrics. Report them in `metrics` but do not weight them; they duplicate `sparsity` and `coincidence`. **[inference]**
  - **Scale consistency / pitch-in-scale rate** carry no information in GENESIS. §5.2 hard validation already enforces scale membership, so they are always 1 unless chromatic tension is enabled. Report only when `chromatic` is on. **[inference]**
- **Consonance replacement (highest value, lowest risk).** Replace `_CONSONANCE[abs(a-b)%12]` with a **register-dependent dyad table `D[p_low][p_high]`, precomputed once at import (128×128 floats)**. Build it from a Plomp–Levelt/Sethares or Hutchinson–Knopoff roughness of harmonic complex tones (generate offline with `dissonant`, MIT, and commit the table), blended with a Huron-style interval-class term. This captures roughness in the low register automatically, so the ad-hoc `low_register_seconds` / `<55` rule can become a reported metric rather than a separate 0.15 sub-weight. The roughness of an actual hardware-synth timbre is unknown, so keep the genre-relative `fit()` and `consonance_weight`. Harrison & Pearce's finding that the composite model beats any single one argues for blending two terms rather than replacing one table with another. **[inference]**
- **Tonal tension.** Port `estimate_tonaltension` (Apache-2.0, attribution required) into a numpy-only helper. GENESIS already knows the key and scale, so pitch spelling can come from the scale. Compute per-beat cloud diameter (dissonance), cloud momentum (harmonic change) and tensile strain (distance from the key). Two uses:
  - a new `loop` sub-term: low tensile strain in bar 4 beat 4 relative to bars 2–3 gives a "resolution before the wrap"; this generalizes the current `resolution` heuristic, which only looks at the final melody degree.
  - a `tension_arc` diagnostic sent to the LLM reviewer (§5.1 step 5), so its patches can target a specific bar.

  Window = 1 beat at 960 PPQ means 16 windows per loop, which is trivially cheap. **[inference]**
- **IDyOM-style expectancy.** Implement a small PPM-C or interpolated variable-order (n ≤ 3) Markov model over melody (interval, IOI-class) symbols in about 100 lines. Do **not** vendor the GPL ports. Two models:
  - (i) **short-term**, trained on the candidate's own first two bars, gives the IC of bars 3–4 and so measures internal predictability, a better motif metric than exact 3-gram repeats.
  - (ii) **long-term**, trained online on snapshots the user kept or committed, gives familiarity with the user's own style.

  Score mean IC with a genre `fit()` range rather than a monotone reward, because both too predictable and too surprising may be disliked (see the Gaps section for the unverified evidence). Mean IC also gives a principled per-genre target for the `novelty`/variation macro. **[inference]**
- **Voice leading.** The current `vl` term only looks at mean |interval| within each lane. Add cheap inter-lane checks: parallel perfect fifths and octaves between bass and melody/counter at shared onsets, and voice crossing between counter and melody. Report them as metrics and keep the weight small or genre-gated; techno/house often uses parallel motion deliberately. **[inference]**

### Gaps
- I found no published benchmark of per-candidate runtime for MusPy, partitura tension or IDyOM. The millisecond estimates above are reasoned from algorithmic complexity, not measured. A quick `timeit` harness on GENESIS fixtures is recommended.
- I did not open the original Herremans & Chew (2016) TENOR paper or any perceptual validation of its tension measures against listener ratings. The tension metrics' link to preference is therefore unverified here.
- No consonance model is validated for detuned, filtered hardware-synth timbres. All of the cited validation uses harmonic or piano-like tones.

---

## Q2. Are Fréchet-style distances (FMD, CLaMP-based metrics) and learned discriminators/critics meaningful for 4-bar loops?

### Takeaway
No, not as a per-candidate scorer. FMD is a *distribution-level* metric: it compares one set of embeddings to another. Its value is heavily biased at small sample sizes, and it needs a CLaMP neural encoder. It can serve as an *offline regression check across GENESIS versions* (about 1,000 loops per genre against a reference set), but not for ranking 16–64 candidates in a 30 s window. A CLaMP-similarity critic in the NotaGen "CLaMP-DPO" style could, in principle, score a single candidate against a set of user-approved loops. It would add a model dependency and GPU-scale cost, for an unproven benefit on 4-bar electronic loops.

### Cited Findings
- FMD (Retkowski, Stępniak, Modrzejewski; submitted Dec 2024, revised Jan 2025) is a Fréchet distance between reference and generated embedding distributions, by analogy with FID and FAD **[preprint]** — [arXiv:2412.07948](https://arxiv.org/abs/2412.07948)
  - It uses CLaMP 1 (ABC) and CLaMP 2 (ABC, and MIDI via the MTF text format) as embedders.
  - Sample-size bias is severe. On MAESTRO with CLaMP 2 MIDI, FMD = 0.28 at 1,000 samples, 1.62 at 500 and 11.14 at 100. On MidiCaps, 1.15 at 10,000 and 12.15 at 1,000. All estimators overestimated FMD at small n; shrinkage estimation was least affected.
  - Stated limitations: it depends on the embedder's pretraining biases, its sensitivity to mode and instrumentation is unclear, it is sensitive to preprocessing, and pitch augmentation strongly affects FMD while velocity augmentation barely does. It "needs further validation through listening tests with musicians."

  Source: [arXiv HTML](https://arxiv.org/html/2412.07948)
- FMD library: MIT, last push 2025-02-04, about 32 stars — [jryban/frechet-music-distance](https://github.com/jryban/frechet-music-distance). CLaMP 2 is MIT (last push 2025-02-28), README says NAACL 2025 — [sanderwood/clamp2](https://github.com/sanderwood/clamp2). CLaMP 3 is MIT (last push 2025-05-11), README says ACL 2025 — [sanderwood/clamp3](https://github.com/sanderwood/clamp3).
- NotaGen's CLaMP-DPO improves symbolic generation "without requiring human annotations or predefined rewards". The authors report subjective A/B wins over the baselines **[preprint, v5 Mar 2025]** — [arXiv:2502.18008](https://arxiv.org/abs/2502.18008). Code: MIT, last push 2025-04-21 — [ElectricAlexis/NotaGen](https://github.com/ElectricAlexis/NotaGen). The abstract does not describe how the CLaMP reward is built; see Gaps.

### Inferences
- A 4-bar, four-lane loop is far from CLaMP's training distribution, which is mostly ABC/MIDI of full pieces. Per-loop embedding differences may mostly reflect pitch content: FMD responds strongly to pitch augmentation and weakly to velocity, and velocity/articulation is a GENESIS axis. **[inference]**
- Recommended use: an **offline "drift" test only**. Generate N ≥ 1,000 loops per genre profile per release and compute FMD (shrinkage estimator) against (a) the previous release and (b) a set of user-kept snapshots once it is large. Track the trend; never threshold an absolute value. Not part of T24/T25 gating. **[inference]**
- **A learned discriminator/critic is not justified at MVP scale.** There is no labeled GENESIS corpus, and a generic MIDI discriminator would reward "sounds like the training corpus", which is the wrong target for a user-tuned instrument. A cheaper "critic" is the **pairwise preference model on interpretable features** (Q3). It is auditable, fits the spec rule "report metrics separately so a high score cannot conceal a hard violation", and keeps the LLM reviewer's influence bounded. **[inference]**

### Gaps
- I could not confirm from the opened abstract how CLaMP-DPO builds its preference pairs; the full paper was not read.
- I found no study that applies FMD or CLaMP similarity to short loops (≤ 8 bars) or to electronic-dance-music MIDI.

---

## Q3. How should a heuristic fitness function be calibrated against listener preference from a small number of A/B judgments?

### Takeaway
Treat each T25 A/B judgment as a pairwise comparison and fit a **Bradley–Terry / pairwise logistic model on the feature-difference vector**: P(A ≻ B) = σ(w·(f_A − f_B)). Use a strong prior centered on the spec weights. This calibrates the `WEIGHTS` dict directly, can be refit in milliseconds, and works with tens of judgments rather than the hundreds of thousands used by audio RLHF systems. Choose pairs actively, collect a few repeats to measure the rater's own consistency, and recalibrate `ACCEPT_THRESHOLD` and `REVIEWER_BONUS_CAP` from the same log.

### Cited Findings
- `choix` (MIT, last push 2026-12-07, about 207 stars) provides Bradley–Terry (pairwise), Plackett–Luce (rankings) and top-1-choice inference with Luce Spectral Ranking, MM, Rank Centrality and EP Bayesian inference. Its references include Chu & Ghahramani's GP ranking with active learning **[README claim]** — [lucasmaystre/choix](https://github.com/lucasmaystre/choix)
- TrueSkill Python implementation: license "NOASSERTION", last push 2023-08-30 — [sublee/trueskill](https://github.com/sublee/trueskill). Usable for online item ratings, but its license is unclear.
- MusicRL (Google DeepMind, Feb 2024) fine-tuned MusicLM using about **300,000** pairwise user preferences (MusicRL-U) plus rater-built reward functions for text adherence and quality (MusicRL-R). The combined MusicRL-RU was preferred most. Ablations showed that text adherence and quality explain only *part* of user preference, and the authors argue that subjectivity requires keeping humans in the loop **[preprint]** — [arXiv:2402.04229](https://arxiv.org/abs/2402.04229)
- A human-preference study of text-to-music systems collected about 15,000 pairwise comparisons from about 2,500 participants on about 6,000 songs from 12 models, to test how widely used metrics align with preference (accepted at ICASSP 2025 per arXiv) **[preprint/peer-reviewed]**. The abstract does not give the preference model or per-metric correlations — [arXiv:2506.19085](https://arxiv.org/abs/2506.19085)

### Inferences (concrete protocol for T25 → `scoring.py`)
1. **Logging.** For every A/B trial, store `{genre, request kind, features_A, features_B, metrics_A, metrics_B, reviewer_rank_A/B, choice ∈ {A, B, tie}, trial_id, repeat_of}` in private logs (§8). Present each pair in random A/B order, and play both through the same routes and tempo. **[inference]**
2. **Model.** Fit an L2-regularized logistic regression on Δf. Center the regularizer on the spec weights: minimize −loglik + λ‖w − w₀‖², with w₀ = the `WEIGHTS` scaled to a slope that gives a sensible P(A ≻ B). Score ties as 0.5, or drop them. Constrain w ≥ 0 so each feature keeps its documented direction. Renormalize the learned w to sum to 1 so `total` stays in [0, 1] and the threshold stays interpretable. Pure numpy; or use `choix` for item-level BT when the same candidates recur. **[inference]**
3. **Hierarchy.** Use one global w plus per-genre offsets with a stronger shrinkage prior (partial pooling). Per-genre data will be thin, and §5.4 says profiles are seeds, not rules. **[inference]**
4. **Range calibration in `genres.py`.** Besides the weights, update the `fit()` ranges themselves. For each raw metric (e.g. `syncopation`, `consonance`, `motifRepetition`), compare its distribution among *winners* vs *losers*. If winners concentrate in a band, move the profile `Span` toward the winners' 10th–90th percentile. Require ≥ ~15 winning observations per genre before moving a range. **[inference]**
5. **Active pair selection.** Choose the next pair from the current candidate pool to maximize expected information: a predicted P(A ≻ B) near 0.5 under the current w, *and* a large ‖Δf‖ on under-sampled features. Also include the spec-mandated baseline: unreviewed vs reviewed (T25), which measures the value of the LLM reviewer directly. **[inference]**
6. **Sample-size guidance (rule of thumb, not sourced).** With a strong prior and about 7–10 features, 30–50 judgments per session can detect gross weight errors. A reasonably stable global w needs about 10–20 judgments per free parameter, roughly 100–200 pairs over several sessions. Per-genre offsets need about 30+ per genre. Report held-out pairwise accuracy (leave-one-session-out) against the unmodified spec weights. Adopt new weights only if they beat w₀ by a margin larger than the bootstrap CI. **[inference]**
7. **Rater-consistency ceiling.** Repeat about 10% of pairs, hidden and order-swapped. The rater's self-agreement rate is the upper bound on achievable model accuracy. If self-agreement is near 60%, stop tuning weights; the noise is in the judgments. **[inference]**
8. **Threshold and reviewer cap.**
   - `ACCEPT_THRESHOLD`: set it from the logged `total` of candidates the user judged "acceptable vs current", e.g. the score that gives about 80% acceptance under the learned w.
   - `REVIEWER_BONUS_CAP`: estimate how often the LLM reviewer's rank agrees with the user's choice. If agreement is no better than chance, reduce the cap; if it is clearly better, the spec's ±0.05 may be raised modestly. Either way, keep the cap bounded, per §5.1.

   Document all of this as calibration, not as a quality claim (§5.3, T25). **[inference]**
9. **Elo/TrueSkill vs BT-on-features.** Item-level ratings (Elo/TrueSkill/choix BT) rank *specific loops* but do not generalize to new candidates. Feature-level BT generalizes, so it is the right tool for scorer weights. Item-level ratings are still useful for building the "kept snapshots" set used by the long-term IDyOM model (Q1) and by an FMD drift reference (Q2). **[inference]**

### Gaps
- I found no music-specific study (2023–2026) on how many pairwise judgments a single listener needs to calibrate a symbolic heuristic scorer. The numbers above are statistical rules of thumb, not sourced.
- I did not open any music DPO/RLHF paper on symbolic music other than NotaGen's abstract, so I cannot cite reward-model details for symbolic preference learning.

---

## Q4. What evidence is there on how well objective metrics correlate with human ratings?

### Takeaway
The evidence is thin and mostly negative or qualified. Surveys and the FMD authors themselves say that symbolic metrics are simplistic or unvalidated by listening tests. The strongest psychometric validation I found is for *consonance* models (r ≈ .7–.88 against perceptual ratings of isolated chords), not for whole-piece quality. Do not treat any GENESIS score as a quality measure. Use the metrics as interpretable features whose *weights* come from the user's own A/B data.

### Cited Findings
- The 2025 survey states that symbolic evaluation "often relies on simplistic feature based measures that might miss important aspects of music quality". Its correlation evidence concerns *audio*: CLAP-score, FAD and KLD often align poorly with human preference, according to work by Yuan et al. (2025) that the survey cites **[preprint]** — [arXiv:2509.00051](https://arxiv.org/html/2509.00051v1)
- The FMD authors list "needs further validation through listening tests with musicians" as a limitation **[preprint]** — [arXiv:2412.07948](https://arxiv.org/html/2412.07948)
- MusicRL: even with 300k preferences, the explicit attributes (text adherence, quality) explained only part of what users preferred **[preprint]** — [arXiv:2402.04229](https://arxiv.org/abs/2402.04229)
- Consonance models correlate r = .72–.88 with perceptual consonance ratings of chords, with qualified generalization across datasets **[peer-reviewed]** — [Harrison & Pearce 2020, PMC7032667](https://pmc.ncbi.nlm.nih.gov/articles/PMC7032667/)
- A large human-preference dataset for text-to-music audio exists: about 15k pairs from about 2.5k participants **[ICASSP 2025 / preprint]** — [arXiv:2506.19085](https://arxiv.org/abs/2506.19085)

### Inferences
- The spec's existing stance ("do not claim threshold objectively measures musical quality", T25 "do not claim quality from score alone") is consistent with the literature and should be kept in the docstrings of any new metric. **[inference]**
- Perceptual validation exists for the "local" metrics (consonance of a sonority) far more than for "global" ones (motif, groove, tension arc). So a reasonable prior is to keep `harmony` weight high and let the A/B data decide the rest. **[inference]**

### Gaps
- My web search returned two items I did not open, so they are **not cited as findings**:
  - a 2025 study on South Asian classical music claiming that only KL divergence, out of five symbolic metrics, correlated significantly with human judgments (r = −0.73)
  - Gold et al. 2019 (*J. Neurosci.*, DOI 10.1523/JNEUROSCI.0428-19.2019), reporting an inverted-U relationship between IDyOM information content/entropy and liking

  The Gold paper's pages (PMC6867811 and jneurosci.org) blocked fetching, behind a browser check and HTTP 403. Verify it before relying on the inverted-U argument for the IC `fit()` range in Q1.
- I found no study that reports metric-by-metric correlations with human ratings specifically for multitrack symbolic loops or electronic genres.

---

## Q5. Which GitHub repositories can be reused?

### Takeaway
For GENESIS's pure-Python, deterministic core, the best approach is to **reimplement small formulas** (MusPy metrics, spiral-array tension) and **precompute tables** (roughness dyads) rather than add runtime dependencies. Only `choix`, and optionally `numpy`, are worth taking as a dependency for the offline calibration tool. Everything GPL or unlicensed is reference only.

### Cited Findings (all checked through `gh api repos/...` on 2026-12-10; licenses are GitHub SPDX, dates are last push)

| Repo | License | Last push | What to reuse | Status |
|---|---|---|---|---|
| [salu133445/muspy](https://github.com/salu133445/muspy) | MIT | 2026-03-11 | Formulas for pitch-class entropy, groove consistency, empty-beat rate, polyphony, scale consistency (`muspy/metrics/metrics.py`) | Reimplement on NoteEvent; cite |
| [CPJKU/partitura](https://github.com/CPJKU/partitura) | Apache-2.0 | 2026-12-07 | `musicanalysis/tonal_tension.py`: spiral array + Herremans/Chew tension ribbons (numpy/scipy) | Port with NOTICE attribution |
| [lucasmaystre/choix](https://github.com/lucasmaystre/choix) | MIT | 2026-12-07 | Bradley–Terry / Plackett–Luce / EP inference for the offline T25 calibration tool | OK as dev/offline dependency |
| [bzamecnik/dissonant](https://github.com/bzamecnik/dissonant) | MIT | 2018-04-03 | Sethares / Plomp–Levelt / Vassilakis roughness, to *generate* a committed 128×128 dyad table offline | Offline only; stale but small |
| [jryban/frechet-music-distance](https://github.com/jryban/frechet-music-distance) | MIT | 2025-02-04 | FMD with CLaMP 1/2 embedders, shrinkage estimator | Optional offline drift test only |
| [sanderwood/clamp2](https://github.com/sanderwood/clamp2) / [clamp3](https://github.com/sanderwood/clamp3) | MIT / MIT | 2025-02-28 / 2025-05-11 | Symbolic music embeddings (FMD backend; possible similarity-to-kept-loops critic) | Heavy; not for the real-time path |
| [ElectricAlexis/NotaGen](https://github.com/ElectricAlexis/NotaGen) | MIT | 2025-04-21 | CLaMP-DPO reference for annotation-free preference optimization | Reference |
| [CuthbertLab/music21](https://github.com/cuthbertLab/music21) | BSD-3-Clause | 2026-11-18 | Analysis toolkit (key finding, roman numerals) for offline diagnostics/tests | Too heavy for the scorer hot path |
| [craffel/pretty-midi](https://github.com/craffel/pretty-midi) | MIT | 2026-11-08 | MIDI I/O for offline FMD/MusPy export of fixtures | Offline |
| [Natooz/MidiTok](https://github.com/Natooz/MidiTok) | MIT | 2026-11-25 | Tokenizers, if a learned critic is ever trained | Future |
| [cifkao/groove2groove](https://github.com/cifkao/groove2groove) | BSD-3-Clause | 2024-09-16 | Accompaniment-style transfer reference (rhythm/style features) | Reference |
| [RichardYang40148/mgeval](https://github.com/RichardYang40148/mgeval) | **none** | 2021-08-02 | Feature list + intra/inter-set KL/overlap evaluation method | Reference only (no license) |
| [ruiguo-bio/midi-miner](https://github.com/ruiguo-bio/midi-miner) | **GPL-3.0** | 2024-06-18 | Tension calculation CLI (diameter/momentum/strain) | Reference only |
| [mtpearce/idyom](https://github.com/mtpearce/idyom) | **GPL-3.0** | 2026-10-12 | Canonical IDyOM (Lisp) | Reference only |
| [GuiMarion/IDyOMpy](https://github.com/GuiMarion/IDyOMpy) | **GPL-3.0** | 2025-08-01 | Python IDyOM port | Reference only |
| [pmcharrison/incon](https://github.com/pmcharrison/incon) | NOASSERTION | 2024-02-06 | R consonance models incl. Harrison–Pearce composite | Reference; license unclear |
| [sublee/trueskill](https://github.com/sublee/trueskill) | NOASSERTION | 2023-08-30 | TrueSkill item ratings | Avoid (license unclear); use choix |

### Inferences
- Suggested new modules, without modifying the existing API:
  - `core/genesis_core/metrics_ext.py`: pc-entropy, groove consistency, inter-lane voice-leading checks, short-term IC model.
  - `core/genesis_core/tension.py`: a partitura port, Apache NOTICE.
  - `core/genesis_core/data/dyad_roughness.json`: the generated table.
  - `tools/calibrate_t25.py`: a choix/numpy BT fit producing a proposed `WEIGHTS` and `GenreProfile` diffs for human review.

  New features should first enter `ScoreReport.metrics` only, with weight 0, and get weight only after A/B evidence. This preserves the current tests and the "report metrics separately" contract. **[inference]**

### Gaps
- I did not verify whether MusPy's or partitura's metric implementations have published unit-test fixtures that could be reused as golden values for GENESIS tests.
