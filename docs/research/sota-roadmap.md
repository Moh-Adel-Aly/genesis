# Sharpen GENESIS with cheap, verifiable upgrades

Research date: 2026-12-10. Synthesised from `docs/research/notes/q1`–`q5`, with recommendations tied to `docs/spec.md` and to `core/genesis_core/scoring.py`, `search.py` and `genres.py`. Nothing here has been implemented or measured. Every runtime figure for GENESIS is an **unmeasured estimate** unless a source is cited.

**Bottom line.** The 2023–2026 literature does not point GENESIS toward neural note generation. It supports the architecture GENESIS already has: an LLM that picks bounded parameters and critiques, while deterministic code realises, validates and commits the notes. The improvements with the best impact for the effort are small and local. First, replace the coarse "off-8th share" syncopation feature with a rotation-aware WNBD/LHL measure, so AI Rhythm can rank Euclidean rotations at all. Second, run T25 as a blinded paired-comparison protocol whose judgments fit the `WEIGHTS` dict through a Bradley–Terry model centred on the spec weights. Third, add consonance, groove-consistency and tension metrics at weight 0 until listening data justifies weighting them. On the engineering side, the highest-value M4 work is:

- integer-threshold probabilities, plus Hypothesis-driven differential and golden testing, for cross-language parity;
- a three-slot ACTIVE/PREVIOUS/STAGING index protocol that makes Revert allocation-free;
- a lookahead renderer for negative per-lane latency offsets, which official Bitwig docs show the HW Instrument will not provide.

The evidence on how well metrics predict human preference is thin, and much of it is negative. The calibration loop with the user's own A/B judgments therefore matters more than any single new metric.

## 1. Executive summary: top 10 improvements

Ranked by impact divided by effort. "Spec" refers to `docs/spec.md` sections and acceptance tests.

| # | Improvement | Impact | Effort | Spec section / test | Milestone | Evidence quality |
|---|---|---|---|---|---|---|
| 1 | Rotation-aware rhythm scoring: replace `syncopation` (share of melody+bass onsets with `t % 480 != 0`) with WNBD or LHL normalised across all N rotations of (N, P). Add beat-1 and quarter-coverage terms, a named-pattern bonus (e.g. bossa = E(5,16) R=6), and a guard against rotations that starve the `PAD_M_Q4`/`BASS_M_Q8` templates. AI Rhythm enumerates all R. | High | Low (~100 lines, ≤32×32 work) | §4.2, §4.3, §5.3, §5.4; `genres.py` `syncopation` Span; T01, T04 | M3 | Conference papers (Bridges 2005) plus a local computation; groove link peer-reviewed |
| 2 | T25 harness: blinded, randomised, within-subject reviewed-vs-unreviewed pairs at matched seeds. About 10% hidden repeat pairs to measure the listener's self-consistency; sign/binomial test per genre. In live sessions, log "Revert within 1–2 bars of a reveal" as an implicit rejection signal. | High | Low (~100-line script plus a log schema) | §5.3, T25, T17, T29 | M3 (offline A/B), M4 (in-situ logs) | Peer-reviewed (Cococo); preprint survey; protocol details are inference |
| 3 | Cross-language determinism: store acceptance/thinning/octave probabilities as integer thresholds (`u32 < round(p·2^32)`), never evaluate transcendental functions in the event path, and use f32-representable floats. Add a Hypothesis differential harness (random block partitions, a `RuleBasedStateMachine` for transport) and line-oriented event golden files. | High | Medium | §4.1, §4.3, §4.5, §6.2; T02, T15, T19, T29 | M4 | Official docs (Hypothesis, CLAP source); expert blog (Dawson) |
| 4 | Revert-safe snapshot hand-off: three preallocated fixed slots, swapped by atomically published indices, with ack-based slot reuse. Revert = swap ACTIVE↔PREVIOUS; no frees on the audio path. | High | Medium (Nitro primitive unknown) | §3.1, F13, ADR 0001 B1; T29, T27 | M4 | Source reading (farbot, crill); design is inference |
| 5 | Per-lane latency done by GENESIS itself: render ahead by max(−offset); suppress old-snapshot events whose *musical* tick ≥ the commit boundary; decide commits at least maxNegOffset early. Bitwig's HW Instrument compensates only the audio return. | High | Medium | §2.3 F14, §4.5; T30, T26 | M4 | Official docs (Bitwig user guide) |
| 6 | Calibrate `WEIGHTS` from T25 logs with a Bradley–Terry / logistic model on feature differences, L2 prior centred on the spec weights, w ≥ 0, partial pooling per genre. Recalibrate `ACCEPT_THRESHOLD` and `REVIEWER_BONUS_CAP` from the same log. | High | Medium (needs ~100–200 pairs over sessions; estimate) | §5.3; T25, T24 | M3 tooling, post-MVP adoption | Library README (choix); method is standard but the sample sizes are unsourced rules of thumb |
| 7 | New metrics at weight 0 in `ScoreReport.metrics`. A register-dependent consonance table (roughness blended with Huron-style interval-class term) replacing `_CONSONANCE`. Groove consistency including the bar-4→bar-1 wrap pair. Pitch-class entropy. Spiral-array tension per beat (Apache-2.0 partitura port). | Medium–High | Low–Medium | §5.3 harmony/motif/loop; T25 | M3 | Peer-reviewed for consonance (r ≈ .72–.88); tension's link to preference unverified |
| 8 | Reviewer input upgrade: a slot-indexed text grid per lane and bar, features as percentiles rather than raw scores, musician-readable violation strings, and the previous patch's failure reason in round 2. | Medium | Low | §5.1 step 5, §6.4; T24 | M3 | Preprints (Libretto, twelve-tone harness) |
| 9 | Exact per-lane Viterbi/DP pitch realisation over legal pitches near the sampled pitch, in spec order Melody→Bass→Pad→Counter, emitted as the (lane, tick) pitch-choice table §4.4 already allows. | Medium–High | Medium | §4.4, §5.1, §5.2; T05, T12 | Post-MVP (or late M3) | Inference; CP runtime evidence peer-reviewed (Diatony) |
| 10 | Replace i.i.d. recipe sampling with a deterministic elitist (μ+λ) / successive-halving loop over whitelisted fields, within the 64-candidate cap. | Medium | Medium | §5.1 step 3; T02, T04–T06 | Post-MVP | Inference; indirect support from search-over-prior results (AIIDE 2022) |

## 2. Detailed findings

### Q1. Consonance is the only metric with real perceptual validation

The standard symbolic metrics are cheap counts and histograms, and GENESIS can reimplement them on `NoteEvent` lists without new dependencies. Examples are MusPy's `pitch_class_entropy`, `groove_consistency` and `empty_beat_rate` ([MusPy metrics.py](https://github.com/salu133445/muspy/blob/main/muspy/metrics/metrics.py), README/code claim) and mgeval's pitch-class transition matrix and IOI histograms ([mgeval](https://github.com/RichardYang40148/mgeval), README claim, no license). The claim that each costs well under 1 ms per candidate is an **unmeasured estimate** from algorithmic complexity. A `timeit` harness on GENESIS fixtures should confirm it before anything enters the hot path.

The best-supported upgrade is to the harmony term. Harrison & Pearce evaluated 20 consonance models against data from more than 500 participants. Hutchinson–Knopoff interference reached r = .77 and periodicity/harmonicity r = .72; **a composite model reached r = .88, significantly better than any single model**. The simple symbolic models "perform remarkably well given their simplicity", though generalisation across datasets is "qualified" ([Harrison & Pearce 2020, PMC7032667](https://pmc.ncbi.nlm.nih.gov/articles/PMC7032667/), peer-reviewed, Psychological Review). The concrete change in `scoring.py` follows from this. Replace the hand-made 12-entry `_CONSONANCE[abs(a-b)%12]` with a 128×128 dyad table precomputed at import. Build it offline from a Plomp–Levelt/Sethares roughness model (the MIT [dissonant](https://github.com/bzamecnik/dissonant) package can generate it) and blend it with an interval-class term. A blend, not a swap, because the composite model wins. A side effect: the ad-hoc `low_register_seconds`/`<55` sub-rule becomes an emergent property of register-dependent roughness. The `fit()` against `GenreProfile.consonance` must stay, because no consonance model has been validated on detuned or filtered hardware-synth timbres.

Two structural metrics are worth adding as reported-only features. The first is spiral-array tonal tension. [partitura's `tonal_tension.py`](https://github.com/CPJKU/partitura/blob/main/partitura/musicanalysis/tonal_tension.py) (Apache-2.0, code claim) implements Chew's spiral array and the Herremans–Chew cloud diameter, cloud momentum and tensile strain with numpy only. A per-beat port gives 16 windows per loop. It would generalise the `resolution` heuristic in `_harmony` ("low strain at bar 4 beat 4 before the wrap") and give the reviewer a `tension_arc` to target. Its link to listener preference was **not verified** in this research. The second is an IDyOM-style information content from a small, self-written variable-order Markov model over (interval, IOI-class). The canonical [IDyOM](https://github.com/mtpearce/idyom) and [IDyOMpy](https://github.com/GuiMarion/IDyOMpy) are GPL-3.0, so they are reference only. IC fitted against a genre range would be a better motif measure than the current exact interval 3-gram repeat rate. The "inverted-U between IC and liking" argument behind a range target rests on a paper (Gold et al. 2019) whose pages could not be opened, so treat it as unverified.

Fréchet-style metrics do not fit per-candidate ranking. FMD is a distribution-level distance, and its bias at small samples is severe: on MAESTRO with CLaMP 2, **FMD = 0.28 at 1,000 samples but 11.14 at 100**. Its authors say it "needs further validation through listening tests with musicians" ([arXiv:2412.07948](https://arxiv.org/html/2412.07948), preprint). Its one sensible GENESIS use is an offline drift check across releases (≥1,000 loops per genre, shrinkage estimator, trend only). Evidence that metrics track preference is weak in general. A 2025 survey calls symbolic evaluation "simplistic feature based measures" ([arXiv:2509.00051](https://arxiv.org/html/2509.00051v1), preprint). Even with roughly 300,000 pairwise preferences, MusicRL found that explicit attributes explained only part of user preference ([arXiv:2402.04229](https://arxiv.org/abs/2402.04229), preprint). This is why item 6, calibration, outranks any single new metric.

The calibration model itself is standard pairwise statistics. P(A≻B) = σ(w·(f_A − f_B)), fitted with L2 shrinkage toward the spec weights, w ≥ 0, renormalised so `total` stays in [0, 1]. The MIT [choix](https://github.com/lucasmaystre/choix) library supplies Bradley–Terry and Plackett–Luce inference if item-level ratings are also wanted (README claim). The same log can recentre the `genres.py` Spans on the 10th–90th percentile of winners, after about 15 wins per genre (an unsourced rule of thumb). It can also set `REVIEWER_BONUS_CAP` from how often the LLM reviewer's ranking agrees with the user. Feature-level Bradley–Terry is the right tool here because it generalises to unseen candidates. Item-level Elo or TrueSkill does not.

### Q2. LLMs succeed as bounded planners, not composers

The 2024–2026 evidence against LLM-emitted notes is consistent. ComposerX reports that LLMs "easily fail" at composition even with in-context learning and chain-of-thought ([arXiv 2404.18081](https://arxiv.org/abs/2404.18081), preprint). The best published harnesses still fail often:

- A verifier-guided twelve-tone system raised constraint-checked delivery **from 13.3% to 48.1%**, and still abstains on 51.9% of runs. Raw outputs often "look legal" but collapse into degenerate textures ([arXiv 2607.11334](https://arxiv.org/abs/2607.11334), preprint).
- Libretto's generate–measure–revise agent loop raised full-piece pass rates **from 62% to 94%**, but gap filling only from 12% to 39% ([HF papers 2606.22708](https://huggingface.co/papers/2606.22708.md), preprint).

Gap filling is GENESIS's actual problem shape (4 bars under fixed constraints), so these numbers vindicate the current contract: `Recipe` ranges plus whitelisted `Patch` fields, with local hard validation (§5.1–5.2, §6.4). What is worth borrowing is Libretto's input format. Give the reviewer an editable text view indexed by slot, percentile features against a reference set, musician-readable diagnostics (the existing `Issue(reason)` strings already qualify), and feedback on why the previous patch failed. This is item 8 in the summary table.

For deterministic realisation, constraint programming that proves optimality is too slow for a 30 s budget. Diatony's Gecode model of four-voice voice leading **hit 450 s timeouts and took 206–315 s on hard instances** without restarts ([IJCAI 2024, DOI 10.24963/ijcai.2024/858](https://ijcai.org/proceedings/2024/858.md), peer-reviewed). Per-lane exact dynamic programming is far cheaper. Each monophonic lane, with pairwise costs only against lanes already fixed, is a Viterbi problem of roughly 30–120 onsets × ~20 legal pitches. The estimated ~10^5 cost evaluations would be sub-second in Python (**unmeasured**). That fills the "precomputed pitch choices keyed by (lane,tick)" slot §4.4 already defines, while the bank stays authoritative. If the DP proves insufficient, [OR-Tools CP-SAT](https://github.com/google/or-tools) (Apache-2.0) with a time limit, a fixed seed and one worker remains deterministic and anytime. The Markov-constraints literature ([Pachet & Roy, Constraints 2011](https://link.springer.com/article/10.1007/s10601-010-9101-4); [MaxOrder, AAAI 2014](https://ojs.aaai.org/index.php/AAAI/article/view/9126), peer-reviewed, abstract-level) maps onto the bank's p[i] × T[prev][i] sampler. Constraints such as a cadence at bar 4 or no long copied n-grams can be compiled into `transitionBias` and targeted `pitch.regenerateBars` instead of being enforced by rejection. On the search side, PUCT search guided by a learned prior beat beam-style baselines for controllability ([arXiv 2208.05162](https://arxiv.org/abs/2208.05162), peer-reviewed AIIDE 2022). That is indirect support for replacing `search.py`'s independent recipe draws with an elitist loop.

Small local models do not fit the 30 s CPU budget as generators. The only permissively licensed infilling model found is the [Anticipatory Music Transformer](https://github.com/jthickstun/anticipation), with Apache-2.0 code and Apache-2.0 128M weights ([HF card](https://huggingface.co/stanford-crfm/music-small-800k); [arXiv 2306.08620](https://arxiv.org/abs/2306.08620), preprint). A 4-bar, 4-lane loop is roughly 600–1,800 tokens, so one CPU sample would take an **estimated** 10–60 s. Free-note output would also break the "provenance from the master grammar" and shared-bank invariants of §5.2. Its plausible role is a likelihood critic on finalists only, after a CPU benchmark. [MIDI-GPT](https://github.com/Metacreation-Lab/MIDI-GPT) has the best control vocabulary and CPU tooling (per-bar density, polyphony, pitch range, pitch-class sets; README claim), but its weights are non-commercial. Its *attribute vocabulary* is still a good template for per-bar `Recipe` fields.

### Q3. Rotation is GENESIS's unscored rhythm decision

Rotating a Euclidean pattern never changes its evenness: E(k,n) is maximally even and unique up to rotation ([Demaine et al., arXiv:0705.4085](https://ar5iv.labs.arxiv.org/html/0705.4085), peer-reviewed version in *Computational Geometry* 2009). The musical choice is therefore *where* pulses fall relative to the metre, and nothing in `scoring.py` scores R. A local computation in the notes shows why. For E(5,16), the current feature takes only two values across all rotations (0.40 or 0.60). It cannot separate GENESIS's default R=0 (`x...x..x..x..x..`) from **R=6, which is exactly the bossa-nova form** Toussaint documents ([Toussaint, Bridges 2005](https://cgm.cs.mcgill.ca/~godfried/publications/banff.pdf), conference). LHL and WNBD do separate them: across the 16 rotations of E(5,16), LHL ranges 5–9 and WNBD 3.2–4.8. E(7,16) R=2 reproduces samba. WNBD showed "greater agreement with human perception of syncopation" than Keith or off-beatness measures on clave timelines ([Gómez et al., Bridges 2005](https://archive.bridgesmathart.org/2005/bridges2005-73.html), conference). It also works for any N, including the 7/11/13-step patterns in Experimental.

The proposed term has three parts: beat-1 onset, quarter coverage Q/4, and WNBD as a percentile among the N/gcd(N,P) distinct rotations. These are fitted to genre bands, plus a named-pattern bonus and a hard-ish requirement of ≥1 `M∧Q4` and `M∧Q8` hit per bar when the pad/bass templates depend on them. Golden vectors come free: the Toussaint patterns, and the Bridges 2005 WNBD ordering (bossa > rumba ≈ soukous ≈ gahu > son > shiko).

The groove literature also rules out a universal "medium syncopation is best" target. Senn et al. (2018, n = 665, 248 drum patterns) found only a weak linear syncopation effect (R² = 0.010). Style bias was the largest isolated effect (R² = 0.123) ([PLOS ONE 2018](https://journals.plos.org/plosone/article?id=10.1371/journal.pone.0199604), peer-reviewed). Senn et al. (2024) found **no inverted-U for idiomatic patterns** (quadratic p = .834), and reanalysing Witek's 2014 data shrank the effect to R² = .003 once the composed extremes were removed. In that study familiarity had the largest total effect on urge to move ([PLOS ONE 2024](https://journals.plos.org/plosone/article?id=10.1371/journal.pone.0311877), peer-reviewed). Per-genre Spans in `genres.py` are therefore the right structure. They should be recalibrated on reference patterns in the new WNBD units rather than guessed. The same evidence favours template matching. For the variation macro, a swap distance (the sum of |i_k − j_k| over sorted onsets) is a better rhythm distance than the current Jaccard over (lane, tick) when onset counts match, because a one-16th nudge becomes a small change (inference).

Microtiming evidence argues against random humanisation. Residual microtiming had no significant effect on groove in Senn 2018. Swing ratio falls with tempo per Friberg & Sundström 2002, a **snippet-only** source ([KTH](https://www.speech.kth.se/music/performance/Texts/ensemble_swing.htm)). The safe design has three parts:

- An optional, off-by-default per-lane swing parameter applied in the renderer after gates. The formula is `(ratio/(1+ratio) − 0.5) × 2 × subdivisionTicks`, i.e. +48 ticks at 60% on 16ths. EDM swing seeds are unsourced.
- A fixed, deterministic per-lane push/pull with a hard cap.
- Velocity driven by the existing 6-level `metric_strength`, with an accent on the first onset after a ≥1-beat rest.

Scoring stays on the quantised grid, so current tests remain valid. The [Groove MIDI Dataset](https://magenta.tensorflow.org/datasets/groove) (CC BY 4.0, 13.6 h, 18 genres) is the one confirmed permissive source for fitting velocity-by-position tables offline.

### Q4. Blind reveal stays defensible only if Revert is trusted

The strongest live systems agree on commit horizons and on keeping material running. ReaLJam keeps cached future chords playing while a response is pending; **4 commit beats improved stability**, and an 8-beat initial silence improved the first chord ([arXiv:2502.21267](https://arxiv.org/html/2502.21267v1), peer-reviewed CHI EA 2025). GENESIS's keep-old-bank-until-valid behaviour (F06/F11) and its ≥1-phrase private window are the same pattern taken to an extreme.

The main counter-signal to T17 comes from the same study. Hiding upcoming chords raised perceived interest through surprise, **yet 5 of 6 participants chose to show them** in their final take. The Agents in Concert codesign found that visually forecasting AI predictions helped musicians, and that pairing a generative system with a guitar pedal fitted loop-based practice. Musicians also tended to rein in the systems' wilder behaviour ([Agents in Concert, IUI 2026](https://www.media.mit.edu/publications/agents-in-concert/), peer-reviewed). Cococo (N = 21) showed that steering tools plus "audition alternatives, then keep or go back" raised perceived control (5.9 vs 3.5), ownership and trust over a take-it-or-leave-it generator ([Cococo PDF](https://youralien.github.io/files/cococo_chi2020_copy.pdf), peer-reviewed, pre-2023). In a first-person violin study, stopping a loop worked as saying "no" ([Frontiers 2025](https://doi.org/10.3389/fcomp.2025.1578595), peer-reviewed).

Taken together, GENESIS's blind reveal is defensible because surprise is opt-in per button press and Revert gives a fast, reliable "no". That makes T29 a trust-critical feature, not a convenience. It also makes a footswitch mapping for Revert a cheap win. Thelle & Fiebrink's Go back / Change / Thumbs-up interface is the closest published analogue to Revert / New / keep. It is only weak support: N = 3, Wizard-of-Oz ([PDF](https://ualresearchonline.arts.ac.uk/id/eprint/20204/1/ThelleFiebrink_NeurIPSCreativity2023.pdf), workshop). No study has evaluated a phrase-delayed blind reveal specifically.

For T25 itself, the 2025 evaluation survey finds "no de-facto standards". It recommends mixed methods and warns that Turing tests "over-reward imitation" and that small, high-variance samples bias toward wrongly accepting "no difference" ([arXiv:2506.05104](https://arxiv.org/html/2506.05104v4), preprint). The resulting protocol for one expert listener:

- **Pairs.** K ≥ 5 matched pairs per genre × action (an unsourced figure). A = first unreviewed candidate that passes validation; B = the reviewed output. Both are rendered through the same hardware.
- **Excerpts.** Each covers the old phrase, the reveal and 1–2 new phrases, so the §3 transition is judged.
- **Blinding.** A script randomises sides. About 10% of pairs are hidden, side-swapped repeats, plus identical-pair catch trials.
- **Responses.** Forced choice with a strength rating on 2–3 operationally defined criteria.
- **Analysis.** Sign/binomial test per genre, with differences smaller than the listener's self-agreement treated as noise.

MUSHRA does not fit, because generative loops have no meaningful reference or anchor. In-situ logs of "Revert within N bars of reveal", comparable across a counterbalanced reviewed/unreviewed toggle, add ecological evidence. A short weekly questionnaire in the style of the Creativity Support Index, with trust and authorship items, adds trend data. The question wording for those items was not verified.

### Q5. Integer time and three slots make M4 provable

Two maintained permissive C++ libraries cover realtime object sharing. [farbot](https://github.com/hogliux/farbot) (MIT) provides `RealtimeObject` in `nonRealtimeMutatable` mode (the RT reader takes the object with `exchange(nullptr)`; the writer spins) and `realtimeMutatable` mode (an index/busy-bit double buffer), plus `AsyncCaller` for deferred frees (source reading). [crill](https://github.com/crill-dev/crill) (BSL-1.0) ships `seqlock_object` with P3825 semantics but **no longer has a `reclaim_object` header**, so plans should not depend on one. Neither fits a one-level Revert out of the box. A simpler design does: three preallocated `SnapshotV1` slots with `active/previous/staging` indices. The worker writes only `staging` and publishes `{slot, generationId, hash}`. The transport thread commits at the bar boundary (previous←active, active←staging) or reverts (swap active↔previous), then acks the free slot. This is ADR 0001 option B1 with zero frees, and it mirrors directly onto Nitro arrays, if Nitro exposes ordering guarantees (still unknown, Spike B). A seqlock suits only the small RT→UI status block, not the 1.5 KB bank.

Cross-language parity fails mostly through floats. Bruce Dawson lists FMA contraction, fast-math reordering, library-dependent transcendentals and evaluation order as sources of divergence, and recommends `-ffp-contract=off`, no fast-math, and owning one's math routines ([Dawson 2013](https://randomascii.wordpress.com/2013/07/16/floating-point-determinism/), expert blog). Hence item 3: precompute every probability in §4.1/§4.3 as an integer threshold in the snapshot, and compile any C++ fallback with `/fp:strict`. CLAP already uses fixed-point time (`CLAP_BEATTIME_FACTOR = 1LL << 31`; [clap fixedpoint.h](https://github.com/free-audio/clap/blob/main/include/clap/fixedpoint.h), source), so `tick = (song_pos_beats × 960) >> 31` stays exact. Hypothesis supplies `floats(width=32)` and `RuleBasedStateMachine` for fuzzing play/stop/seek/wrap/commit/revert sequences ([Hypothesis docs](https://hypothesis.readthedocs.io/en/latest/reference/strategies.html), official docs). The block-size partition strategy specifically exercises the half-open `[start,end)` rule. For golden files, a one-event-per-line text format with SHA-256 keeps approval diffs readable ([ApprovalTests.Python](https://github.com/approvals/ApprovalTests.Python), Apache-2.0). `oscairn/arpeggiator` provides a model for an offline deterministic render CLI and a docs-versus-code test ([repo](https://github.com/oscairn/arpeggiator), MIT, README).

Host facts constrain T30 and Spike C. Bitwig's HW Instrument can **preserve per-note channels ("Same Ch.")**. Its only latency control is an *audio-return* offset in samples, and **no MIDI-output timing offset is described** ([Bitwig user guide, Hardware](https://bitwig.com/userguide/latest/hardware), official docs). F14's GENESIS-side lookahead renderer is therefore required, not optional. Spike C should test GENESIS → Channel Filter(ch n) → HW Instrument (Same Ch.) → monitor, because Same Ch. forwards channels without filtering them. The Bitwig 6.0 and 6.1 release notes list scale-aware note FX, Grid Pitch Class/Scale modules and phase parameters that **wrap instead of clip**, but no Controller API, CLAP-note or MIDI 2.0 changes ([6.0 notes](https://downloads.bitwig.com/6.0/Release-Notes-6.0.html); [6.1 notes](https://downloads.bitwig.com/6.1/Release-Notes-6.1.html), official docs). Phase wrapping is relevant to a §7.4 Grid adapter in M5.

For the CLAP fallback, the `"note-effect"` feature string covers "a note effect or a note generator/sequencer". The fallback should declare CLAP+MIDI dialects with CLAP preferred, and treat `IS_LOOP_ACTIVE` with a backward `song_pos_beats` jump as the §3 loop-wrap discontinuity ([plugin-features.h](https://github.com/free-audio/clap/blob/main/include/clap/plugin-features.h); [events.h](https://github.com/free-audio/clap/blob/main/include/clap/events.h), source). How Bitwig routes plugin-emitted `clap_event_note.channel` remains **unverified**.

Measured MIDI transport is not the bottleneck. Microsoft's unofficial round-trip measurements show USB-MIDI 1.0 interfaces looped through DIN at **~1.2–1.5 ms round trip with ~23–120 µs IQR jitter**, on one PC running an Insider build ([Microsoft KB](https://microsoft.github.io/MIDI/kb/usb-midi-device-round-trip-measurements/), official but explicitly "not a benchmark"). That is well under one tick at 120 BPM (≈520 µs per tick, so ~3 ticks for the round trip). Static per-lane offsets are therefore sufficient, and adaptive jitter compensation is unnecessary. T26/T30 should measure synth response with audio loopback: a Bitwig click on the same tick versus synth onset, ≥100 notes per lane, median and IQR, with a percussive patch. The synth figures available (3–5 ms) date from 2002 and are snippet-only.

Windows MIDI Services offers absolute 100 ns scheduled sends up to five minutes ahead, with negative offsets "to make up for a known output delay" ([MidiClock.md](https://github.com/microsoft/MIDI/blob/main/docs/sdk-reference/MidiClock.md)). But scheduled outgoing timestamps are **unavailable through WinMM** ([api-back-compat.md](https://github.com/microsoft/MIDI/blob/main/docs/kb/api-back-compat.md)), and the API requires Windows 11 25H2 or later ([migration guide](https://github.com/microsoft/MIDI/blob/main/docs/kb/moving-from-winmm-to-wms.md)). It therefore helps only a §7.5 fallback-4 standalone bridge and loopback-based T13/T26 capture, not Bitwig's main output path.

## 3. Reusable repositories (new, not already in `docs/third-party.md`)

Licenses are GitHub SPDX unless noted; "last activity" is `pushed_at` from the GitHub API as of 2026-12-10, which reflects any branch push and does not prove maintenance. **Reference-only** = GPL/AGPL/LGPL-for-our-purposes, non-commercial, custom or unlicensed.

| Repo | License | Last activity | What to reuse | Risk |
|---|---|---|---|---|
| [salu133445/muspy](https://github.com/salu133445/muspy) | MIT | 2026-03-11 | Formulas: pc-entropy, groove consistency, empty-beat rate, polyphony | None; reimplement and cite |
| [CPJKU/partitura](https://github.com/CPJKU/partitura) | Apache-2.0 | 2026-12-07 | Port `tonal_tension.py` (spiral array, tension ribbons) | Needs NOTICE attribution |
| [lucasmaystre/choix](https://github.com/lucasmaystre/choix) | MIT | 2026-12-07 | Bradley–Terry/Plackett–Luce for an offline `tools/calibrate_t25.py` | Dev dependency only |
| [bzamecnik/dissonant](https://github.com/bzamecnik/dissonant) | MIT | 2018-04-03 | Generate a committed roughness dyad table offline | Stale; offline only |
| [jryban/frechet-music-distance](https://github.com/jryban/frechet-music-distance) | MIT | 2025-02-04 | Offline release-drift check only | Needs CLaMP; small-n bias |
| [sanderwood/clamp2](https://github.com/sanderwood/clamp2) / [clamp3](https://github.com/sanderwood/clamp3) | MIT / MIT | 2025-02-28 / 2025-05-11 | Embeddings backend for FMD | Heavy; not real-time |
| [ElectricAlexis/NotaGen](https://github.com/ElectricAlexis/NotaGen) | MIT (code; weights unstated) | 2025-04-21 | CLaMP-DPO idea reference | GPU, ABC/classical |
| [cuthbertLab/music21](https://github.com/cuthbertLab/music21) | BSD-3-Clause | 2026-11-18 | Offline diagnostics/test analysis | Too heavy for the scorer |
| [craffel/pretty-midi](https://github.com/craffel/pretty-midi) | MIT | 2026-11-08 | Fixture export to MIDI for offline tools | None |
| [Natooz/MidiTok](https://github.com/Natooz/MidiTok) | MIT | 2026-11-25 | Tokenisation if a model critic is ever tried | Future only |
| [cifkao/groove2groove](https://github.com/cifkao/groove2groove) | BSD-3-Clause | 2024-09-16 | Style-transfer reference | Reference |
| [google/or-tools](https://github.com/google/or-tools) | Apache-2.0 | 2026-12-10 | Time-limited CP-SAT pitch/voicing model if DP is insufficient | Large wheel; fix seed + 1 worker |
| [MiniZinc/libminizinc](https://github.com/MiniZinc/libminizinc) | NOASSERTION | 2026-12-10 | Rule prototyping | **Reference-only until license verified** |
| [jthickstun/anticipation](https://github.com/jthickstun/anticipation) | Apache-2.0 (weights Apache-2.0 per HF) | 2026-07-19 | Likelihood critic on finalists, after a CPU benchmark | CPU speed unknown; free-note output conflicts with invariants |
| [Metacreation-Lab/MIDI-GPT](https://github.com/Metacreation-Lab/MIDI-GPT) | MIT code, **non-commercial weights** | 2026-10-26 | Per-bar control vocabulary, OSC server design | **Reference-only** |
| [m-malandro/composers-assistant-REAPER](https://github.com/m-malandro/composers-assistant-REAPER) | MIT code, weights unclear | 2025-06-16 | Infilling UX ideas | REAPER-coupled; reference |
| [guozixunnicolas/Moonbeam-MIDI-Foundation-Model](https://github.com/guozixunnicolas/Moonbeam-MIDI-Foundation-Model) | Apache-2.0 (repo) | 2025-06-12 | Anticipatory infilling reference | Weight license unverified |
| [AMAAI-Lab/Text2midi](https://github.com/AMAAI-Lab/Text2midi) | MIT | 2025-02-28 | Reference | No infilling; speed unknown |
| [MusicLang/musiclang](https://github.com/MusicLang/musiclang) | BSD (2- vs 3-clause conflict) | 2024-03-25 | Scale-degree DSL ideas | Dormant |
| [slSeanWU/MIDI-LLM](https://github.com/slSeanWU/MIDI-LLM) | Custom (NOASSERTION) | 2026-07-27 | — | **Reference-only**; GPU ≥16 GB |
| [MusicLang/musiclang_predict](https://github.com/MusicLang/musiclang_predict) | **GPL-3.0** | 2024-03-25 | — | **Reference-only** |
| [hf-lin/ChatMusician](https://github.com/hf-lin/ChatMusician) | **None** | 2024-04-24 | — | **Reference-only** |
| [sprockeelsd/Diatony](https://github.com/sprockeelsd/Diatony/tree/IJCAI2024) | Not stated | not checked | Strict/weighted voice-leading rule list | **Reference-only** |
| [RichardYang40148/mgeval](https://github.com/RichardYang40148/mgeval) | **None** | 2021-08-02 | Feature list, intra/inter-set method | **Reference-only** |
| [ruiguo-bio/midi-miner](https://github.com/ruiguo-bio/midi-miner) | **GPL-3.0** | 2024-06-18 | Tension CLI | **Reference-only** |
| [mtpearce/idyom](https://github.com/mtpearce/idyom) / [GuiMarion/IDyOMpy](https://github.com/GuiMarion/IDyOMpy) | **GPL-3.0** | 2026-10-12 / 2025-08-01 | IC model design | **Reference-only** |
| [pmcharrison/incon](https://github.com/pmcharrison/incon) | NOASSERTION | 2024-02-06 | Composite consonance model (R) | **Reference-only** |
| [sublee/trueskill](https://github.com/sublee/trueskill) | NOASSERTION | 2023-08-30 | — | Avoid; use choix |
| [danielgomezmarin/rhythmtoolbox](https://github.com/danielgomezmarin/rhythmtoolbox) | None shown | not visible | Descriptor list (sync, polySync, balance, evenness) | **Reference-only**; reimplement |
| [Groove MIDI Dataset](https://magenta.tensorflow.org/datasets/groove) (dataset) | CC BY 4.0 | — | Offline velocity/timing tables, genre band calibration | Attribution required |
| [magenta/magenta-realtime](https://github.com/magenta/magenta-realtime) | Apache-2.0 (weights CC-BY-4.0) | 2026-12-10 | Streaming scheduler reference | Audio model, not MIDI-out |
| [magenta/magenta-js](https://github.com/magenta/magenta-js) / [magenta-studio](https://github.com/magenta/magenta-studio) | Apache-2.0 | 2026-06-22 / 2026-06-19 | Note-sequence utils; DAW-packaging example | Low relevance |
| [hugofloresgarcia/vampnet](https://github.com/hugofloresgarcia/vampnet) | MIT | 2025-05-16 | Conceptual only | Audio |
| [DYCI2/Somax2](https://github.com/DYCI2/Somax2) | **GPL-3.0** | 2026-11-25 | Co-improvisation agent design | **Reference-only** |
| [tidalcycles/strudel](https://github.com/tidalcycles/strudel) / [Tidal](https://github.com/tidalcycles/Tidal) | **AGPL-3.0 / GPL-3.0**, archived | 2025-06-19 / 2025-06-13 | Pattern semantics | **Reference-only** |
| [sonic-pi-net/sonic-pi](https://github.com/sonic-pi-net/sonic-pi) | **AGPL-3.0-or-later** per LICENSE.md | 2026-12-10 | Live-loop timing ideas | **Reference-only** |
| [Neutone/neutone_sdk](https://github.com/Neutone/neutone_sdk) | LGPL-2.1 | 2025-12-05 | — | Weak copyleft, audio; skip |
| [acids-ircam/RAVE](https://github.com/acids-ircam/RAVE) | **CC BY-NC 4.0** | 2026-12-05 | — | **Reference-only** |
| [nils-werner/pymushra](https://github.com/nils-werner/pymushra) | MIT | 2026-07-03 | Listening-test harness | Overkill for N=1 |
| [audiolabs/webMUSHRA](https://github.com/audiolabs/webMUSHRA) | Custom Fraunhofer | 2026-05-20 | Paired-comparison UI | **Reference-only until license reviewed** |
| [HSU-ANT/beaqlejs](https://github.com/HSU-ANT/beaqlejs) | **GPL-3.0** | 2019-03-09 | — | **Reference-only**, stale |
| [hogliux/farbot](https://github.com/hogliux/farbot) | MIT | 2026-11-05 | `RealtimeObject`, `fifo`, `AsyncCaller` for the CLAP fallback | Writer spins; Revert needs own slot logic |
| [crill-dev/crill](https://github.com/crill-dev/crill) | BSL-1.0 | 2025-11-30 | `seqlock_object` for RT→UI status | WIP; no `reclaim_object` |
| [cameron314/readerwriterqueue](https://github.com/cameron314/readerwriterqueue) | NOASSERTION (BSD per project, verify) | 2026-11-28 | Alternative SPSC queue | Verify LICENSE.md |
| [robbert-vdh/nih-plug](https://github.com/robbert-vdh/nih-plug) | ISC | 2026-09-03 | Rust CLAP path; `midi_inverter`, `sysex` note I/O examples | VST3 export licensing separate |
| [oscairn/arpeggiator](https://github.com/oscairn/arpeggiator) | MIT | 2026-12-06 | CLAP note-effect structure, `upstream.json` header pin, offline render CLI, docs-vs-code test | v0.1.8, 0 stars, no Windows build |
| [loowps/midi-bouncer](https://github.com/loowps/midi-bouncer) | **None** | 2026-08-30 | Channel-based CLAP note effect | **Reference-only** |
| [free-audio/clap-host](https://github.com/free-audio/clap-host) | MIT | 2026-06-18 | Headless CI smoke host for the fallback | Not Bitwig routing |
| [free-audio/clap-juce-extensions](https://github.com/free-audio/clap-juce-extensions) | MIT | 2026-12-09 | Only if JUCE is used | JUCE is AGPL/commercial — avoid |
| [surge-synthesizer/clap-saw-demo](https://github.com/surge-synthesizer/clap-saw-demo) / [baconpaul/six-sines](https://github.com/baconpaul/six-sines) | MIT / MIT | 2025-02-22 / 2026-12-05 | Skeleton; CMake/CI/installer layout | Synths, not note effects |
| [HypothesisWorks/hypothesis](https://github.com/HypothesisWorks/hypothesis) | NOASSERTION (MPL-2.0 per project, verify) | 2026-12-10 | Property, stateful and differential fuzzing | Test dependency only |
| [approvals/ApprovalTests.Python](https://github.com/approvals/ApprovalTests.Python) / [.Java](https://github.com/approvals/ApprovalTests.Java) | Apache-2.0 | 2026-12-07 / 2026-12-10 | Golden-file approval workflow | Low |
| [Tracktion/choc](https://github.com/Tracktion/choc) | NOASSERTION (ISC per project, verify) | 2026-12-08 | Header-only MIDI/FIFO/JSON for a C++ offline renderer | Verify license |

New facts about repos already listed in `docs/third-party.md`:

- **microsoft/MIDI** ships `scheduled-send-messages`, `scheduled-messages-com-extensions` and `detect-midi-services` samples, plus a round-trip measurement script. It is still on a prerelease "In-box Preview" cadence (preview 16, 2026-12-07), and the API needs Windows 11 25H2+.
- **free-audio/clap** defines the `"note-effect"` feature string, the `IS_LOOP_ACTIVE`/`IS_WITHIN_PRE_ROLL` transport flags and fixed-point `CLAP_BEATTIME_FACTOR = 2^31`.
- **bitwig/bitwig-extensions** was pushed 2026-12-07.

No CLAP note-generator example exists in free-audio/clap-plugins (unchanged); oscairn/arpeggiator and nih-plug's examples fill that gap.

## 4. Evaluated and rejected

| Option | Why rejected |
|---|---|
| FMD / CLaMP similarity as a per-candidate critic | Distribution-level metric with severe small-n bias (0.28 → 11.14 from n=1,000 → 100); embedder trained on full pieces; unvalidated by listening tests ([arXiv:2412.07948](https://arxiv.org/html/2412.07948)). Kept only as an offline drift check. |
| Learned discriminator critic | No labelled GENESIS corpus; a generic discriminator rewards "sounds like the training set", which is the wrong target for a user-tuned instrument. Bradley–Terry on interpretable features is auditable and preserves "report metrics separately". |
| Neural note generators on the critical path (MIDI-LLM, NotaGen, Text2midi, Anticipation as generator) | GPU-oriented or an estimated 10–60 s per CPU sample; free notes violate the shared-bank and master-grammar provenance rules of §5.2; MIDI-GPT weights are non-commercial. |
| LLM-emitted notes or ComposerX-style multi-agent pipelines | Best published harnesses still abstain or fail on about 50% of constrained tasks ([arXiv 2607.11334](https://arxiv.org/abs/2607.11334)); multi-agent round trips do not fit the 10 s provider timeout / 30 s deadline. |
| Optimality-proving CP (Gecode/Diatony) at request time | Minutes-scale worst cases ([IJCAI 2024](https://ijcai.org/proceedings/2024/858.md)). Use DP, or time-limited CP-SAT, instead. |
| Universal inverted-U syncopation target | Not supported for idiomatic patterns (R² = .003 after reanalysis; [PLOS ONE 2024](https://journals.plos.org/plosone/article?id=10.1371/journal.pone.0311877)). Keep genre bands. |
| Random microtiming jitter as "groove" | No groove effect of residual microtiming in 248 patterns ([PLOS ONE 2018](https://journals.plos.org/plosone/article?id=10.1371/journal.pone.0199604)); doubled jazz microtiming lowered swing (snippet-only). Systematic, capped offsets only. |
| Scale-consistency / pitch-in-scale metrics | Carry no information: §5.2 already enforces scale membership. Report only when chromatic tension is enabled. |
| MUSHRA or Turing-style tests for T25 | No meaningful reference/anchor for generative loops; Turing tests "over-reward imitation" ([arXiv:2506.05104](https://arxiv.org/html/2506.05104v4)). |
| Elo/TrueSkill item ratings to set weights | Rate specific loops, do not generalise to new candidates; TrueSkill license unclear. Fine only for curating a "kept snapshots" set. |
| `std::shared_ptr`, RCU or crill `reclaim_object` for the snapshot hand-off | `shared_ptr` called "fundamentally the wrong tool" for RT sharing ([JUCE forum quote](https://forum.juce.com/t/timur-doumler-talks-on-c-audio-sharing-data-across-threads/26311/26)); standard RCU has only Folly implementation experience ([P2545R4](https://open-std.org/JTC1/sc22/wg21/docs/papers/2023/p2545r4.pdf)); `reclaim_object` is absent from crill. Three fixed slots need no reclamation. |
| Seqlock for the 1.5 KB bank | Readers retry under concurrent writes; unsuitable on the RT read side. |
| Windows MIDI Services scheduling for the main Bitwig path | Scheduled sends unavailable to WinMM apps; Bitwig's backend unknown; requires 25H2+. Useful only for a standalone bridge and loopback measurement. |
| Low-latency streaming models (Magenta RT 2) | Their ~200 ms control latency ([Magenta RT 2 blog](https://magenta.tensorflow.org/magenta-realtime-2)) solves a problem GENESIS does not have: the phrase-delayed reveal tolerates multi-second inference. Audio-out, Apple-Silicon only. |
| Porting Euclid/pattern code from Strudel/Tidal/Sonic Pi | AGPL/GPL; the algorithms are trivial to implement from the published papers. |

## 5. Open questions

### For T25 listening sessions

1. What is the listener's self-agreement rate on hidden, side-swapped repeats? If it is near 60%, weight tuning should stop and the noise should be accepted.
2. Does reviewed beat unreviewed per genre and action, and does the LLM reviewer's ranking agree with the listener better than chance? The answer sets `REVIEWER_BONUS_CAP` (keep it bounded per §5.1).
3. Does the bossa/samba-matching rotation actually win over GENESIS's default R=0 in house/techno profiles, or only in Afro House / Breakbeat?
4. Do the new weight-0 metrics (register-dependent consonance, groove consistency with wrap, pc-entropy, tension at bar 4, IC) separate winners from losers? Which one first earns a weight?
5. Does preference vary with the Variation knob, given that musicians "rein in wildness"? Test at a few settings, not just 50%.
6. Is phrase-delayed blindness acceptable live, or does the performer want a status-only forecast (target bar, which domain changed) as ReaLJam/Agents in Concert users did? Within T17, that would mean status only, never content.
7. Did the performer ever want deeper Revert history after two consecutive bad reveals?
8. Is swing on any lane, at any ratio, preferred in the target genres? There are no sourced EDM swing values.

### For host and hardware verification

1. Does Nitro provide acquire/release ordering between `data_array_component` writes and DSP reads (Spike B)? If not, what native equivalent gives all-or-nothing three-slot semantics?
2. Does Channel Filter → HW Instrument "Same Ch." isolate lanes as expected (Spike C)? Does Bitwig 6.1.7 honour `clap_event_note.channel` from a CLAP note effect? Only a snippet about 6.1.x CLAP note-expression fixes was found.
3. Which MIDI API does Bitwig 6.1.7 use on Windows (WinMM, WinRT MIDI 1.0 or WMS)? Is WMS enabled on the performance PC, and which servicing branch does build 26300 map to?
4. What are each synth's MIDI-to-sound median latency and IQR under the audio-loopback recipe (≥100 notes per lane, percussive patch)? Do they stay static enough that fixed F14 offsets suffice?
5. Is there any host-side per-route MIDI delay that composes with F14? The user guide describes none; one forum claim of automatic measurement is unverified.
6. What are the measured CPU costs on the target laptop of: the full 64-candidate search, the proposed metrics, a per-lane DP, and (if pursued) an Anticipation-small forward pass on finalists?

## 6. Sources, evidence quality and gaps

The strongest evidence is peer-reviewed psychometrics on consonance (Harrison & Pearce) and groove (Senn 2018, 2024). Next come peer-reviewed HCI studies with small samples: Cococo N=21, ReaLJam N=6, Agents in Concert as a codesign. After those are official vendor docs (Bitwig user guide and release notes, CLAP headers, Microsoft MIDI docs) and source reading of farbot and crill. Much of the LLM-composition evidence is 2025–2026 preprints (Libretto, twelve-tone harness, ABC-Eval). Repository facts are README claims plus GitHub API metadata; `pushed_at` is not proof of maintenance, and several licenses (Hypothesis, choc, readerwriterqueue, MiniZinc) are NOASSERTION and need the LICENSE file read before vendoring.

The main gaps:

- No runtime of any metric, DP or model was measured on GENESIS fixtures.
- No study evaluates metric–preference correlation for short multitrack electronic loops.
- No source gives the number of pairwise judgments a single listener needs. The 30–50 per session and 100–200 total figures are rules of thumb.
- No study evaluates a phrase-delayed blind reveal.
- The tension-to-preference link and the IC inverted-U (Gold et al. 2019) were not verified.
- Diatony's and rhythmtoolbox's licenses are unknown.
- Bitwig's Windows MIDI backend and CLAP channel routing are unverified.
- No 2023–2026 peer-reviewed hardware-synth latency study was found.
