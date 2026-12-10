# Q3: Rhythm theory and groove research for GENESIS (scoring terms, AI Rhythm heuristics, gate/velocity/microtiming rules)

Research date: 2026-12-10. Evidence labels: **[peer-reviewed]**, **[preprint]**, **[conference]**, **[README claim]**, **[snippet-only]** = seen only in a search-result summary, full text NOT opened (treat as unverified lead). **[local computation]** = I computed it in a scratch script against the GENESIS formula; it is not from a source.

Grounding in the repo (read, not modified):
- Master pattern: `E(i) = (((i - R) mod N) * P mod N) < P` (spec §4.2, `core/genesis_core/euclid.py`). N 4..32, rotation knob `round(x*(N-1))`.
- Gates are Boolean templates over M, W (window after the last master pulse), Q4/Q8/Q16 (spec §4.3, `gates.py`). Chance thinning is a stable hash per (seed, lane, tick).
- Current rhythm-related scoring (`scoring.py`): `metric_strength(tick)` is a 6-level hierarchy (bar 1.0, half 0.85, quarter 0.7, 8th 0.5, 16th 0.35, else 0.2). The **"syncopation" feature is simply the share of melody+bass onsets off the 8th grid** (`t % 480 != 0`), fitted against per-genre ranges (`genres.py`, e.g. Melodic Techno 0.2–0.6, Afro House 0.4–0.8, Trance 0.1–0.45). Rhythm complementarity = coincidence fit + counter-vs-melody avoidance + clutter (IOI < 120 ticks). Rhythm distance = Jaccard over (lane, tick) sets. **Nothing scores rotation R directly**, and there is no microtiming or velocity-accent model in scoring.

---

## 1. Euclidean / necklace / maximally even rhythms: which measures tell good rotations apart?

### Takeaway
Evenness is the same for every rotation, so it cannot rank rotations. Every R of a given (N, P) is equally "Euclidean". To rank rotations GENESIS needs **metre-relative** measures: downbeat onset, onsets on quarter-note beats, a syncopation measure (LHL/WNBD), and a match against named traditional rotations (tresillo, bossa, samba). The GENESIS formula also uses a different default rotation than Toussaint's Bjorklund-style listing, so an offset table is needed to land on named patterns.

### Cited Findings
- Toussaint (Bridges 2005) argues that the Euclidean algorithm efficiently generates a large family of traditional timelines. He defines a **rhythm necklace** as the set of rotations of one interval pattern and gives the cultural "start onset" for several. **[conference]** — [Toussaint, "The Euclidean Algorithm Generates Traditional Musical Rhythms", Bridges 2005 (PDF)](https://cgm.cs.mcgill.ca/~godfried/publications/banff.pdf)
  - E(3,8) = `x..x..x.` tresillo; E(5,8) = `x.xx.xx.` cinquillo (started on the 2nd onset it is the Spanish tango); E(5,12) = Venda clapping; E(7,12) = West African bell.
  - E(5,16) = `x..x..x..x..x....` is the bossa-nova **necklace**. The actual bossa "usually starts on the third onset", giving `x..x..x...x..x..`.
  - E(7,16) is a samba necklace; actual samba = `x.x..x.x.x..x.x.` (starting E(7,16) on its last onset). E(9,16) is a Central African necklace; started on the 4th onset it is a West/Central African pattern and a samba cowbell pattern.
- Demaine, Gómez-Martín, Meijer, Rappaport, Taslakian, Toussaint, Winograd, Wood, "The Distance Geometry of Music" (arXiv:0705.4085, 2007; later in *Computational Geometry* 2009) **[preprint/peer-reviewed]** — [arXiv / ar5iv](https://ar5iv.labs.arxiv.org/html/0705.4085):
  - Preferred evenness measure: the **sum of all pairwise chordal (Euclidean) distances** between onsets on the circle, described as "more discriminating" than the others. The sum of geodesic arc-lengths is too coarse: all six fundamental 4/4 clave/bell patterns score 48.
  - Theorem: for n ≥ k ≥ 2 these are equivalent: maximally even; a rotation of the Clough–Douthett rhythm; a rotation of E(k,n). The maximally even rhythm is **unique up to rotation**. Characterisation (⋆): for every ℓ, the clockwise distance between onsets ℓ apart is ⌊ℓn/k⌋ or ⌈ℓn/k⌉.
  - "Essentially all" Euclidean rhythms are **Erdős-deep** (every multiplicity 1..k−1 is realised by exactly one distance). **Shelling** (remove onsets one at a time while staying Erdős-deep) is proposed as a model of stylistically coherent improvisation.
- Rhythmic oddity (Arom): a rhythm on an even span has the property if no two onsets split the cycle into two equal halves. It is defined only for even spans, and it does not separate more and less syncopated rhythms within the 12-unit bell family. **[conference]** — [Gómez, Melvin, Rappaport, Toussaint, "Mathematical Measures of Syncopation", Bridges 2005](https://archive.bridgesmathart.org/2005/bridges2005-73.html)

**[local computation]** The GENESIS formula against the named patterns (N=16, 1/16 grid). Beat1 = onset on step 0; Q = onsets on steps 0, 4, 8, 12. LHL here is my simplified Longuet-Higgins & Lee: 16-step weights 0/−1/−2/−3/−4, cyclic, summing w(strongest rest before the next onset) − w(note) when positive. WNBD is per the Bridges 2005 definition with quarter-note "strong beats":

| (P,N), R | Pattern | Beat1 | Q | off-8th share (current GENESIS syncopation) | LHL | WNBD | Note |
|---|---|---|---|---|---|---|---|
| E(3,8) R=0 | `x..x..x.` | 1 | – | – | – | – | = tresillo exactly |
| E(5,16) R=0 | `x...x..x..x..x..` | 1 | 2 | 0.40 | 5 | 3.20 | GENESIS default: the long gap comes first, unlike Toussaint's listing |
| E(5,16) R=6 | `x..x..x...x..x..` | 1 | 1 | 0.40 | 6 | 4.00 | **= bossa nova** (Toussaint's "actual" form) |
| E(5,16) R=12 | `x..x..x..x..x...` | 1 | 2 | 0.40 | 5 | 3.20 | = Toussaint's E(5,16) listing |
| E(5,16) R=5/7/13 | `..x..x...x..x..x` etc. | 0 | 1 | 0.60 | 9 | 4.80 | most syncopated rotations |
| E(7,16) R=2 | `x.x..x.x.x..x.x.` | 1 | 2 | 0.43 | 6 | 3.14 | **= samba** (Toussaint) |
| E(7,16) R=7/15 | `.x.x.x.x..x.x.x.` | 0 | 1 | 0.57 | 10 | 4.29 | most syncopated |
| E(9,16) R=0/8 | `x.x.x.x.xx.x.x.x` | 1 | 3 | 0.44 | 4 | 2.67 | least syncopated |

- For E(5,16), LHL across the 16 rotations ranges 5–9 and WNBD 3.2–4.8. For E(7,16), LHL is 6–10. The current `off-8th share` feature only takes two values per (P,N) (onsets on even vs odd 16ths), so it is **too coarse to rank rotations**. It cannot, for example, separate bossa R=6 from R=0.

### Inferences
- **Scoring term proposal, "rotation metric fit":** for each candidate R compute (a) beat-1 onset (binary), (b) quarter-beat coverage Q/4, and (c) an LHL or WNBD syncopation value normalised by the min/max over all N rotations of the same (N, P). Then fit (c) to a genre target band expressed as a rotation-relative percentile, not an absolute value. Because rotation leaves evenness and density unchanged, this percentile isolates the "where the pulses fall" choice. It is cheap: at most 32 rotations × 32 steps.
- **AI Rhythm heuristic:** enumerate all R for the chosen (N, P), score each with the term above plus a "named-pattern bonus" (exact match to a genre template list, e.g. bossa = E(5,16) R=6, samba = E(7,16) R=2, tresillo = E(3,8) R=0 or E(6,16) family) and pick the best. Deduplicate rotations that produce the same pattern when gcd(N, P) > 1, because the necklace then has only N/gcd distinct rotations.
- House/techno profiles probably want beat1=1 and high Q coverage for the melody (master) lane, since bass and pad derive from M∧Q8 / M∧Q4. A rotation that removes pulses from quarter positions starves the `PAD_M_Q4` and `BASS_M_Q8` templates. This could be added as a hard-ish penalty when those templates are chosen: count `|M ∧ Q4|` and `|M ∧ Q8|` and require ≥ 1 per bar.
- Erdős-deep "shelling" order is a principled **density-down path**: when the AI lowers P (or activity thins), remove onsets in shelling order so the pattern stays deep. This suits GENESIS's monotonic-thinning philosophy, though it applies to the master, not to the hash thinning.

### Gaps
- I did not open a source giving the formal "rotation preference" literature (e.g. Toussaint's book *The Geometry of Musical Rhythm*, 2013/2019). The MTO review surfaced only as a search result.
- Necklace enumeration counts and algorithms (Burnside, Sawada) were not researched. They are not needed for N ≤ 32, where brute force is trivial.
- Bjorklund vs. GENESIS's modular formula: I verified only that both give maximally even sets of the same necklace (local computation plus the Demaine et al. theorem). There is no published "canonical rotation" standard. Different tools (Bjorklund, Ableton/Bitwig devices) start at different onsets.

---

## 2. Syncopation measures and the syncopation–groove relationship

### Takeaway
WNBD (Gómez et al. 2005) and LHL-derived indices are the standard computable measures. WNBD outperformed Keith and off-beatness on clave timelines. The Witek et al. (2014) inverted-U between syncopation and groove has **not held up well**. Senn et al. (2018, n=665, 248 patterns) found only a weak positive linear effect. Senn et al. (2024) found no inverted-U for idiomatic patterns; reanalysing Witek's data, the effect drops to R²=.003 once experimenter-composed extremes are removed. GENESIS should therefore treat syncopation as a **genre-band target**, not as a universal "medium is best" optimum. Familiarity/idiomaticity matter more, which argues for template matching.

### Cited Findings
- **Definitions (Bridges 2005)** **[conference]** — [Gómez, Melvin, Rappaport, Toussaint 2005](https://archive.bridgesmathart.org/2005/bridges2005-73.html) (full text read via the PDF):
  - **Keith:** classifies note events as hesitation (starts on beat, ends off), anticipation (starts off, ends on) or syncopation (both), weighted 1, 2, 3. Limited to meters with a power-of-2 number of beats; the weights are subjective.
  - **Toussaint off-beatness:** for an n-unit cycle, onsets at positions that are **totatives of n** (coprime to n; for n=12: 1, 5, 7, 11) count as off-beat. The measure = number of such onsets; maximum φ(n). It works best for even n, and is coarse.
  - **WNBD:** notes end where the next starts. For note x between strong beats e_i and e_{i+1}, T(x) = min distance to either beat, in beat units. D(x) = 0 if x is on a beat; 1/T if the note ends by e_{i+1}; 2/T if it ends after e_{i+1} but by e_{i+2}; 1/T if it ends later. WNBD = ΣD/n. Conclusion: WNBD "has greater agreement with human perception of syncopation than the other measures", with bossa-nova scored as the most syncopated binary clave and shiko the least. The authors note the weights are ambiguous.
- **Groove in 248 drum patterns** **[peer-reviewed]** — [Senn, Kilchenmann, Bechtold, Hoesl 2018, PLOS ONE 13(6):e0199604, doi:10.1371/journal.pone.0199604](https://journals.plos.org/plosone/article?id=10.1371/journal.pone.0199604):
  - 665 participants, 8,329 ratings. Syncopation has a weak positive effect on groove (R²=0.010; professionals 0.026). The paper finds little support for an inverted-U. Event density has a positive effect (R²=0.011). Style bias is the largest isolated effect (R²=0.123); familiarity η²=0.051.
  - Its syncopation index is a modified Witek/LHL procedure: per-stroke values from metric position, whether the stroke precedes a rest on a stronger position, and polyphonic rules. Only kick, snare and toms count (hi-hat and cymbals excluded). Values are averaged per beat over 32 beats.
- **Null effect of complexity** **[peer-reviewed]** — [Senn, Hoesl, Bechtold, Kilchenmann, Jerjen, Witek 2024, PLOS ONE 19(11):e0311877, doi:10.1371/journal.pone.0311877](https://journals.plos.org/plosone/article?id=10.1371/journal.pone.0311877):
  - 179 listeners, 40 idiomatic pop/rock/funk patterns. No inverted-U between perceived complexity and urge to move (quadratic p=.834; linear p=.857). Syncopation index range 0.5–8.3 per beat; the Witek 2014 set spanned about 0–10.1.
  - In a reanalysis of Witek et al. 2014, the inverted-U was significant with all 50 stimuli (R²=.070) but tiny with the 36 idiomatic ones (R²=.003).
  - Complexity lowers perceived regularity (b=−.408) and raises interest (b=.263), and the two paths cancel. Familiarity had the largest total effect on urge to move (0.403).
  - Witek et al. 2014 (PLOS ONE 9:e94446) itself reported the inverted-U for funk breaks. **[snippet-only for the original]** — [DOAJ record](https://doaj.org/article/743d9013fbde436999b78a244c718d37)
- Hoesl & Senn 2018 formalised the Witek index and gave a revised version that re-estimates metric-position weights. **[snippet-only, Musicae Scientiae/Music & Science]** — [doi:10.1177/2059204318791464](https://journals.sagepub.com/doi/10.1177/2059204318791464). Senn et al. 2023 published a 40-pattern stimulus set with perceived complexity, noting the index correlates "only moderately" with perceived syncopation. **[snippet-only]** — [doi:10.1177/20592043231202576](https://doi.org/10.1177/20592043231202576)

### Inferences
- **Replace or augment** the current "off-8th share" syncopation feature with one of the following, keeping genre bands:
  1. **WNBD** on the melody (master) lane with quarter-note strong beats. It is defined for any N and division, and handles GENESIS's odd step counts (7, 11, 13 in "Experimental"), where LHL/Keith weights are awkward.
  2. A **polyphonic LHL/Witek-style index** on bass+melody (kick-like = bass, snare-like = counter or pad). It rewards syncopations where one lane rests on a strong beat while another sounds, which suits GENESIS's complementarity term. Weights: reuse `metric_strength` levels.
- Do **not** encode a universal inverted-U. Genre bands (already in `genres.py`) are consistent with the 2018/2024 evidence that style and familiarity dominate. Calibrate the bands by computing the chosen index on reference patterns per genre rather than guessing.
- Consider a separate "regularity" counter-term (e.g. inter-bar repetition), since Senn 2024 shows complexity acts through lowered regularity (negative) and raised interest (positive). GENESIS's motif/loop terms partly cover this.

### Gaps
- No 2025–2026 syncopation-groove study was found within the call budget.
- Sioros & Guedes' syncopation/"kinetic" measures and the Song (2015) seven-model consolidation were seen only via search snippets (SMC 2015 SynPy paper on Zenodo, [record 851079](https://zenodo.org/record/851079)) and were not opened.
- Exact Witek/Hoesl numeric weights per metric level were not extracted; they are in Witek et al. 2014 S1.

---

## 3. Genre-specific rhythmic similarity, templates and rhythm spaces

### Takeaway
The usable similarity tools for GENESIS's variation macro are (a) template matching to named patterns (Toussaint's necklace list gives the exact rotations above) and (b) descriptor-space distance (rhythmtoolbox descriptors from Gómez-Marín et al. 2020). The present Jaccard (lane, tick) distance ignores near-misses. A swap/edit distance would treat a one-16th shift as a small change, which better matches the "variation x" semantics.

### Cited Findings
- Traditional patterns as Euclidean necklaces with explicit start onsets (tresillo, cinquillo, bossa, samba, Venda, Bembé-family bells). **[conference]** — [Toussaint 2005](https://cgm.cs.mcgill.ca/~godfried/publications/banff.pdf)
- Ten West African 12-unit bell timelines (Soli, Tambú, Bembé, Bembé-2, Yoruba, Tonada, Asaadua, Sorsonet, Bemba, Ashanti) are rotations of three canonical patterns. Interval vectors are given, e.g. Bembé = (2 2 1 2 2 2 1). Bembé has the highest off-beatness (3) and "is the most frequently used". **[conference]** — [Gómez et al. 2005](https://archive.bridgesmathart.org/2005/bridges2005-73.html)
- Gómez-Marín, Jordà, Herrera, "Drum rhythm spaces: from polyphonic similarity to generative maps", *JNMR* 2020, doi:10.1080/09298215.2020.1806887. It is the reference for the rhythmtoolbox descriptors. **[peer-reviewed; snippet-only, not opened]** — [UPF repository](https://repositori.upf.edu/items/2b543e67-fcf2-4e22-aa8f-8c8d91e5cf21/full)
- The rhythmtoolbox README lists descriptors: noi, polyDensity, low/mid/hiDensity, lowness/midness/hiness, stepDensity (any length); and **16-step only**: sync, low/mid/hiSync, syness (sync/density), balance (Milne & Herff 2020), polyBalance, evenness (Milne & Dean 2016), polyEvenness, polySync (Witek et al. 2014). Onsets at other resolutions are snapped to the nearest 16th. **[README claim]** — [github.com/danielgomezmarin/rhythmtoolbox](https://github.com/danielgomezmarin/rhythmtoolbox)

### Inferences
- **Genre template library (seed data, not facts):** store per-genre reference master patterns as (N, P, R) triples plus optional 16-step lane templates. Examples: four-on-floor = E(4,16) R=0; tresillo bass = E(3,8) R=0 at 1/16 over half a bar, or the 3-3-2 family; bossa = E(5,16) R=6; samba = E(7,16) R=2; 12/8 bell = E(7,12) rotations, at 12 steps × 1/8T with division 160 ticks in GENESIS. Score "genre fit" partly as min distance to the template set.
- **Distance for variation:** a swap distance (minimum number of adjacent onset swaps; for equal onset counts this is the sum of |i_k − j_k| over sorted onset positions) is O(P) and would make a small rotation-like nudge count as a small change. Keep Jaccard as the domain-agnostic fallback when onset counts differ. This is an inference from the standard definition; the swap-distance paper itself was not opened.
- Milne-style **balance** (magnitude of the mean onset vector on the circle, i.e. the first DFT coefficient) is an O(N) evenness-like feature usable for gate-derived lanes, where maximal evenness is no longer guaranteed.

### Gaps
- GrooveExplorer and the Vogl/Knees drum-pattern variation work, the directed swap distance (Toussaint/Díaz-Báñez), and genre-classification-by-rhythm studies were **not researched** within the budget.
- No sourced per-genre electronic templates (house/techno/DnB) were found. Templates above are illustrative seeds.

---

## 4. Groove, microtiming, swing and velocity rules

### Takeaway
The evidence that microtiming deviations *increase* groove is weak to negative for drum patterns and jazz piano. Residual microtiming had no effect in 248 drum patterns, and doubling jazz microtiming lowered swing. The safe rule for GENESIS is **systematic, small, parameterised** timing (a swing ratio and, optionally, a consistent per-lane offset), not random jitter. Swing ratio should depend on tempo: ride-cymbal ratios fall from about 3.5:1 at slow tempi toward 1:1 at fast tempi (Friberg & Sundström 2002, unverified detail). Velocity accents should follow the metric hierarchy GENESIS already has.

### Cited Findings
- In Senn et al. 2018, residual microtiming had **no significant effect** on groove. 8th-note swing had a tiny negative association and 16th-note swing a tiny positive one. Beat salience had no effect. **[peer-reviewed]** — [Senn et al. 2018, PLOS ONE](https://journals.plos.org/plosone/article?id=10.1371/journal.pone.0199604)
- Groove MIDI Dataset (GMD) **[dataset page]** — [magenta.tensorflow.org/datasets/groove](https://magenta.tensorflow.org/datasets/groove):
  - About 13.6 h, 1,150 MIDI files, more than 22,000 measures and 445,494 hits from 10 drummers (over 80% hired professionals), played to a metronome.
  - 18 genre labels (afrobeat, afrocuban, … funk, hiphop, jazz, latin, reggae, rock, soul…). Audio is aligned to MIDI within 2 ms.
  - **License: CC BY 4.0** (Google LLC), usable with attribution.
  - Associated paper: Gillick, Roberts, Engel, Eck, Bamman, "Learning to Groove with Inverse Sequence Transformations", ICML 2019. It trains models to invert quantisation/voice-removal ("humanisation"). **[peer-reviewed]** — [arXiv:1905.06118](https://arxiv.org/abs/1905.06118)
- Datseris et al. 2019, *Scientific Reports* (doi:10.1038/s41598-019-55981-3): 12 jazz piano recordings with microtiming deviations quantised, doubled or inverted; 160 listeners. Doubling consistently lowered swing ratings, and the authors concluded natural MTD fluctuations are "not an essential factor" for swing. A 2022 *Communications Physics* paper from the same group (doi:10.1038/s42005-022-00995-z) reports that **downbeat delays** (soloist slightly behind the beat) do increase swing. **[snippet-only; full texts returned 403/login]** — [Göttingen record](https://www.psych.uni-goettingen.de/de/cognition/publications/datseris2019microtiming)
- Friberg & Sundström 2002, *Music Perception* 19(3):333–349: the ride-cymbal swing ratio decreases roughly linearly with tempo, from about 3.5:1 (slow) to 1:1 (fast) over about 110–330 BPM. A 2:1 "triplet feel" occurs only around one tempo. **[snippet-only]** — [KTH ensemble swing page](https://www.speech.kth.se/music/performance/Texts/ensemble_swing.htm)

### Inferences (concrete rule proposals; values marked as seeds)
- **Swing rule (per lane, off by default):** delay every odd 16th (or odd 8th) by `swingTicks = (ratio/(1+ratio) − 0.5) × 2 × subdivisionTicks`. At 240-tick 16ths: ratio 1.5 (60%) → +48 ticks; 2:1 (66.7%) → +80 ticks. EDM-typical seeds of 52–58% have no source here and must be calibrated by ear. Apply swing in the event renderer after gates, so gate grammar and scoring stay on the grid. A tempo-dependent ceiling (lower ratio at higher BPM) is consistent with Friberg & Sundström.
- **Microtiming:** do not add random jitter as a "groove" feature. The evidence (Senn 2018; Datseris 2019) does not support it. If any offset is offered, make it a **fixed per-lane push/pull** (e.g. bass −5..0 ms, pad +5..+15 ms as seeds) that is stored and deterministic, with a hard cap. These ms values are unsourced seeds.
- **Velocity accent rule:** `vel = lo + (hi − lo) × f(metric_strength(t))`, reusing the existing 6-level `metric_strength` and the per-genre `velocity` span. Add an extra accent on the first onset after a rest of at least one beat (an LHL-style syncopated note) to make syncopations audible rather than masked. GMD is the CC-BY source for fitting per-genre velocity-by-position tables if desired later.
- **Scoring:** add no microtiming term to fitness. If swing is enabled, score on the quantised grid (which keeps current tests valid) and expose swing only as a render parameter.

### Gaps
- No exact GMD velocity or offset statistics (e.g. mean |offset| in ms per genre) were obtained; they would need computing from the data.
- No 2023–2026 microtiming study was opened in full. The 2023 *Cognition* probabilistic microtiming-perception model (Aarhus) surfaced only as a search result.
- No sourced swing percentages for house/techno were found.

---

## 5. Reusable repos, libraries and datasets

### Takeaway
GMD (CC BY 4.0) is the only clearly permissively licensed groove dataset confirmed here. rhythmtoolbox has the right descriptors (sync, polySync, balance, evenness) but **no license is stated on its page**, so treat it as reference-only and re-implement. The formulas are short (WNBD, LHL and balance each take about 20 lines; see §2), so writing them in-house in `scoring.py` is the low-risk path.

### Cited Findings
- **Groove MIDI Dataset**: CC BY 4.0; 13.6 h; 18 genres. **Reusable with attribution** (velocity/offset tables, calibrating genre syncopation bands). — [Magenta GMD page](https://magenta.tensorflow.org/datasets/groove)
- **rhythmtoolbox** (Daniel Gómez-Marín): Python, `pip install git+https://github.com/danielgomezmarin/rhythmtoolbox`. Functions `midifile2descriptors`, `pianoroll2descriptors`, `pattlist2descriptors`. 64 commits, 14 stars; last-commit date not visible. **No license shown on the page** → reference-only until a LICENSE file is confirmed. Its sync descriptors are 16-step only. **[README claim]** — [GitHub](https://github.com/danielgomezmarin/rhythmtoolbox)
- **SynPy** (Song et al., SMC 2015): Python implementations of seven syncopation models (LHL, Pressing, Toussaint off-beatness, Keith, WNBD, Sioros-Guedes, Witek polyphonic). Found on Zenodo and the SoundSoftware Mercurial host, not GitHub. **[snippet-only]**; license unknown. — [Zenodo 851079](https://zenodo.org/record/851079)

### Inferences
- Implement in-house: `wnbd(onsets, n, beat_steps)`, `lhl_sync(pattern, weights)`, `poly_sync(lanes)`, `balance(pattern)` (|mean of e^{2πi k/N}|), `chordal_evenness(pattern)`, `swap_distance(a, b)`, `rotation_profile(N, P)` → table of metrics per R. These cost almost nothing at N ≤ 32 and fit the "pure functions + golden vectors" rule of spec §4. Golden vectors: the Toussaint patterns in §1 and the Bridges 2005 ordering (bossa > rumba ≈ soukous ≈ gahu > son > shiko under WNBD).
- Use GMD offline only (calibration scripts) and keep the derived tables with CC-BY attribution in docs.

### Gaps
- License and last activity of rhythmtoolbox, SynPy and the Magenta code repo were not verified.
- No GitHub search was done for Euclidean/necklace libraries (e.g. Bjorklund implementations). Brute force suffices for GENESIS.
