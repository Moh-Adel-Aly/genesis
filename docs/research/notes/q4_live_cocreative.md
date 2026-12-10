# Live / performance-oriented co-creative music AI and human-AI musical interaction evaluation (for GENESIS)

Scope note: researched 2026-12-10. GENESIS grounding read from `docs/spec.md` §1 (F03 blind async generation, F06 all-or-nothing commit, F11 keep bank on error, F13 one-level Revert swap), §2 (8 knobs, 3 generation triggers + Revert, no preview of hidden material, manual overrides latch, "AI never fights hardware"), §3 (press in bar n → arm n+1 → private evaluation for ≥1 phrase → reveal at phrase boundary; late results retried at next phrase boundary), tests T17 (blind UI), T25 (A/B listening unreviewed vs reviewed across genres with the user; "do not claim quality from score alone"), T29 (Revert semantics).
Evidence labels: **[PR]** peer-reviewed; **[PRE]** preprint / workshop; **[README/MKT]** project README, blog, or marketing. ~25 tool calls; everything cited below was opened (pages, PDFs, or GitHub API metadata).

## Q1. Co-creative live / generative performance tools — what UX patterns work for hardware-first performers?

### Takeaway
The strongest 2025–2026 live systems (ReaLJam, jam_bot, Magenta RT 2) converge on: (a) a fixed **commit horizon** so the AI never changes material the performer is about to hear, (b) keeping already-scheduled material playing while the model is pending, (c) a small number of coarse, high-level controls (plus a physical controller such as a pedal) rather than many parameters, and (d) letting performers dial the AI's "wildness" down. GENESIS's phrase-boundary commit, keep-old-bank-until-ready, and coarse buttons are consistent with this; GENESIS's *no-preview* stance is the main deliberate departure (most systems show a forecast).

### Cited Findings
**ReaLJam (CHI EA 2025) [PR, extended abstract]** — Scarlatos, Wu, Simon, Roberts, Cooijmans, Jaques, Tarakajian, Huang. [arXiv:2502.21267](https://arxiv.org/abs/2502.21267v1) / [HTML](https://arxiv.org/html/2502.21267v1)
- Human plays melody, RL-tuned Transformer (ReaLchords) plays chords. Client sends session history to a stateless server and schedules returned chords; **cached future chords keep playing while a response is pending**; most responses return in <100 ms — [ReaLJam](https://arxiv.org/html/2502.21267v1)
- Planning structure: an initial **silence/listen period**, a lookahead window, and a **commit period** during which planned chords are frozen; the remainder is an "adaptive" region still being re-planned — [ReaLJam](https://arxiv.org/html/2502.21267v1)
- Without commit beats the agent changed plans abruptly; **4 commit beats improved stability**; an 8-beat initial silence produced a more harmonic first chord; 5/6 participants chose 8-beat silence in their free-choice final take — [ReaLJam](https://arxiv.org/html/2502.21267v1)
- A "waterfall" display shows upcoming chords (uncommitted ones semi-transparent). Hiding incoming chords raised perceived interest via surprise, **yet 5/6 still chose to show them** in the final take; one participant rarely looked at the screen — [ReaLJam](https://arxiv.org/html/2502.21267v1)
- Users disagreed on metronome and commit timing → authors argue for fine-grained user control; most chose temperature 1 (diversity) over 0 (5/6) — [ReaLJam](https://arxiv.org/html/2502.21267v1)

**jam_bot (ISMIR 2025) [PR]** — Blanchard, Naseck, Brade, Lecamwasam, Rudess, Huang, Paradiso. ISMIR 2025 pp. 755–762, [DOI 10.5281/zenodo.17811478](https://doi.org/10.5281/zenodo.17811478); [project page](https://www.media.mit.edu/publications/the-jam_bot-a-real-time-system-for-collaborative-free-improvisation-with-music-language-models/)
- Different musical roles are obtained by changing the model's **context and conditioning signals**, not by building separate systems; making symbolic music LMs performance-ready required model optimization plus a **low-latency multi-threaded architecture that listens, prompts and schedules** — [Media Lab publication page](https://www.media.mit.edu/publications/the-jam_bot-a-real-time-system-for-collaborative-free-improvisation-with-music-language-models/) (page summary; full paper not opened)
- Debut was a Sept 2024 concert; Rudess described it as fun and "really, really challenging"; MIT News reports the jam_bot was fine-tuned on Rudess's own recordings — [MIT News 2024](https://news.mit.edu/2024/model-virtuosity-jordan-rudess-jam-bot-1119) [MKT/news]

**Agents in Concert (IUI 2026) [PR]** — Brade et al. [DOI 10.1145/3742413.3789104](https://doi.org/10.1145/3742413.3789104); [page](https://www.media.mit.edu/publications/agents-in-concert/)
- Two-month longitudinal codesign with jazz musicians ending in a concert (97 attendees) with VampNet, Somax2 and jam_bot — [Agents in Concert](https://www.media.mit.edu/publications/agents-in-concert/)
- **Pairing a generative system with a guitar pedal** fitted it into loop-based practice; **visually forecasting the AI's predictions** helped musicians anticipate it — [Agents in Concert](https://www.media.mit.edu/publications/agents-in-concert/)
- Musicians tended to **rein in the wilder behaviour** of the systems; some audience members expected maximal AI agency/spontaneity; musicians wanted more rehearsal and advised future performers to "lean more into the uncertainty" — [Agents in Concert](https://www.media.mit.edu/publications/agents-in-concert/)

**Magenta RealTime / MRT2 (audio, not MIDI-out, but instructive on latency)**
- "Live Music Models" (Lyria Team, Google DeepMind), NeurIPS 2025 Creative AI track [PR]; 750M-param open-weights model, generates audio in 2 s chunks, steerable by text/audio style prompts — [arXiv:2508.04651](https://arxiv.org/abs/2508.04651v1) (via search summary + NeurIPS listing [NeurIPS](https://papers.neurips.cc/paper_files/paper/2025/hash/6a2b9382fa7c131ed57aa7e6b2587e5e-Abstract-Creative_AI_Track.html))
- MRT2 (blog, 4 June 2026) [MKT]: 2.4B params (+230M small), 40 ms frames vs 2 s, **control latency ~200 ms vs ~3 s**; controls = text/audio style, a 128-ch pianoroll at 25 Hz (MIDI) with "Auto-Strum" on/off, drums on/off; direct drum-hit control judged impractical given end-to-end latency; Apple Silicon only; no user evaluation reported — [Magenta RT 2 blog](https://magenta.tensorflow.org/magenta-realtime-2)
- Repo: code Apache-2.0, weights CC-BY-4.0; contains AUv3 plugin, standalone macOS app, `examples/jam` note-control app — [GitHub magenta/magenta-realtime](https://github.com/magenta/magenta-realtime)

**StreamMUSE / "Real-Time Language Model Jamming" (RTAS 2026) [PR per arXiv comment]** — Zheng et al., [arXiv:2606.11886](https://arxiv.org/abs/2606.11886). Defines "frame-synchronous streaming inference": client sends high-frequency requests on newest input, server outputs aligned to an external clock; models relationship between hyperparameters and round-trip latency; reports a "consistent correspondence" between real-time performance and music quality (no numbers on abstract page) — [arXiv:2606.11886](https://arxiv.org/abs/2606.11886)

**Wizard-of-Oz "AI" jamming UI (NeurIPS 2022 workshop) [PRE/workshop]** — Thelle & Fiebrink. [PDF](https://ualresearchonline.arts.ac.uk/id/eprint/20204/1/ThelleFiebrink_NeurIPSCreativity2023.pdf)
- N=3 musicians; the participant's UI gave only **three high-level buttons: "Go back" (repeat previous behaviour), "Change" (try something new), "Thumbs up"** — [Thelle & Fiebrink](https://ualresearchonline.arts.ac.uk/id/eprint/20204/1/ThelleFiebrink_NeurIPSCreativity2023.pdf)
- Musicians held lower musical expectations of an "AI", felt freed from judgement, and were positively surprised when it responded unexpectedly — [Thelle & Fiebrink](https://ualresearchonline.arts.ac.uk/id/eprint/20204/1/ThelleFiebrink_NeurIPSCreativity2023.pdf)

**Hardware sequencers**
- Torso T-1 product page [MKT]: Euclidean rhythms "with built-in movement", randomization "across any parameter", arpeggiator, scale constraint, real-time MIDI transforms, step editing, and ability to "return to earlier states"; specific undo/pattern-recall semantics not stated on that page — [Torso T-1](https://torsoelectronics.com/pages/t-1)

**Live-coding environments (licensing relevant to reuse)**
- Strudel: AGPL-3.0; GitHub repo archived 2025-06-19 and moved to Codeberg (codeberg.org/uzu/strudel) — [GitHub API / tidalcycles/strudel](https://github.com/tidalcycles/strudel)
- TidalCycles (Haskell): GPL-3.0, GitHub repo archived 2025-06-13 — [GitHub tidalcycles/Tidal](https://github.com/tidalcycles/Tidal)
- Sonic Pi: LICENSE.md now states desktop app, web app and plugin are **AGPL-3.0-or-later** (parts under other licences) — [sonic-pi LICENSE.md](https://github.com/sonic-pi-net/sonic-pi/blob/dev/LICENSE.md)

### Inferences
- GENESIS's "existing bank continues until a validated replacement is ready" (F06/F11) is the same pattern as ReaLJam's cached future chords; GENESIS's ≥1-phrase private evaluation window is an extreme (very long) commit horizon. ReaLJam's evidence that commit periods increase stability supports this; its evidence that 5/6 users still wanted to *see* plans is the main counter-signal to T17's blind reveal. The design defence is that GENESIS's surprise is opt-in per button press and recoverable via Revert, whereas ReaLJam's chords change continuously without undo.
- Thelle & Fiebrink's Go back / Change / Thumbs up UI is close to GENESIS's Revert / New * / (implicit keep). That their participants found such a coarse UI workable is weak support for GENESIS's minimal surface (N=3, wizard, not real AI).
- Agents in Concert's pedal finding and Torso's knob-per-parameter approach suggest GENESIS should keep all three generation actions and Revert on physical momentary controls (spec §2 already requires no panel dependence). Footswitch mapping for Revert is a cheap win.
- Musicians "reining in wildness" → GENESIS's Variation knob (generation.variation) is the right lever; it should be validated in T25 at a few settings rather than only at the default 50%.
- MRT2's ~200 ms control latency is irrelevant to GENESIS's phrase-delayed reveal, which tolerates multi-second inference; GENESIS does not need low-latency inference, only deterministic commit timing.

### Gaps
- Did not open the full jam_bot ISMIR paper; turn-taking/control-mode details unverified.
- Could not find primary docs for Bitwig/Ableton generative MIDI devices, Oxi One, Elektron conditional trigs, Google Music AI Sandbox, Neutone live use, or Shimon within budget; no peer-reviewed UX studies of hardware Euclidean sequencers found.
- No study found that evaluated a *phrase-delayed blind reveal* specifically.

## Q2. Blind reveal, surprise, agency, trust, undo/revert and latency in co-creative AI

### Takeaway
Evidence consistently shows a tension: surprise is valued and drives enjoyment, but performers also want to feel the AI "gets" them and want control to filter or reject output. Steering tools, multiple alternatives and the ability to go back raise trust, control and ownership (Cococo, N=21). For GENESIS, blind reveal is defensible only because Revert provides a fast, reliable "no"; Revert reliability (T29) is therefore a trust-critical feature, not a convenience.

### Cited Findings
- Cococo (CHI 2020) [PR], N=21 within-subjects, counterbalanced, vs conventional generate interface: AI-steering tools (voice restriction, example-based slider, semantic sliders incl. **conventional/surprising = temperature**, **multiple alternatives auditioned in context then keep or go back to original**) were rated more controllable (5.9 vs 3.5, p<0.0001), comprehensible (5.3 vs 3.2), collaborative (5.9 vs 4.0) and increased self-efficacy (5.9 vs 3.7) and ownership; no significant difference in effort — Louie, Coenen, Huang, Terry, Cai, [DOI 10.1145/3313831.3376739](https://doi.org/10.1145/3313831.3376739), [PDF](https://youralien.github.io/files/cococo_chi2020_copy.pdf) (pre-2023, included as the canonical control/ownership result)
- Same study: with the conventional interface users were optimistic about being surprised by suggestions, but disliked its "black box", "take-it-or-leave-it" persona — [Cococo PDF](https://youralien.github.io/files/cococo_chi2020_copy.pdf)
- ReaLJam: moments where the agent predicted the chord the user had in mind were the most positive; chords that felt "random" lowered enjoyment; hiding upcoming chords raised interest via surprise but most still chose visibility; users wanted phrase-end resolution/structure — [ReaLJam](https://arxiv.org/html/2502.21267v1) [PR, EA]
- Rhapsody Refiner (2025) [PRE], N=8 musicians, 4-week ecological study (journals, logs, interviews, thematic analysis): randomness valued for ideas but became "overpowering" under some settings; participants felt in control because they had to filter/shape outputs; ownership varied (one attributed ~10% of a song to the tool) — Krol, Llano, McCormack, [arXiv:2509.25834](https://arxiv.org/abs/2509.25834v1)
- Stefánsdóttir & Magnusson (Frontiers in Computer Science 2025) [PR], first-person practice-led study with violin + RAVE models: agency is relational (performer–instrument–model); control became "negotiation"; **stopping a loop functioned as saying "no"** to a wrong result; unexpected outputs sometimes opened new directions; trust broke down when the system felt too compositional, restored by changing performance design — [Frontiers 10.3389/fcomp.2025.1578595](https://doi.org/10.3389/fcomp.2025.1578595)
- Agents in Concert: performers reined in AI wildness while some audience wanted more spontaneity — [Agents in Concert](https://www.media.mit.edu/publications/agents-in-concert/) [PR]
- CAVI (search-result snippet only, not opened): perceived agency fluctuates with coordination and balance between surprise and familiarity — listed in Gaps.

### Inferences
- Map to GENESIS: Revert ≈ Cococo's "go back to original" and the violinist's "stopping a loop = no"; Variation knob ≈ Cococo's conventional/surprising slider. GENESIS lacks Cococo's "multiple alternatives" by design (no preview); the Revert swap is the live substitute (two-state A/B the performer can flip at bar boundaries).
- Because GENESIS shows nothing before reveal, trust must come from: deterministic reveal timing (status shows target bar), never-partial commits (F06), the critic loop rejecting "random-feeling" output (ReaLJam's main complaint), and instant-feeling Revert (next bar, F13). Consider logging reveal→Revert latency in sessions as an implicit "rejection" signal (see Q3).
- ReaLJam's request for phrase-end resolution supports GENESIS's reveal-at-phrase-boundary and its transition (last-to-first, old-to-new) scoring in spec §3.
- Risk: one-level Revert means two consecutive bad reveals lose the last good state; studies above don't test this, so T29/T25 sessions should note whether the performer wanted deeper history (spec already lists multi-level history as optional later).

### Gaps
- No primary study found on *latency of AI suggestions* tolerances specific to phrase-quantized reveal; only system latency figures (ReaLJam <100 ms, MRT2 ~200 ms).
- CAVI paper ([duo.uio.no record](https://www.duo.uio.no/handle/10852/110981)) and "Exploring the Collaborative Co-Creation Process with AI" ([arXiv:2501.15276](https://arxiv.org/pdf/2501.15276)) appeared in search results but were not opened; their claims are not used.
- Mixed-initiative co-creativity theory papers (e.g., ICCC) not reviewed within budget.

## Q3. Human-AI musical interaction evaluation methods and a practical protocol for T25

### Takeaway
There is no de-facto standard; the 2025 evaluation survey recommends mixed methods (listening judgments + questionnaires + interviews/think-aloud). For GENESIS's single-user T25, the defensible design is a blinded, randomized, within-subject paired comparison (reviewed vs unreviewed) at matched seeds per genre, analysed descriptively/with a sign or binomial test, triangulated with in-situ performance logs (Revert rate) and short structured reflection. Avoid MUSHRA (designed for audio-quality degradation with a reference) and Turing-style tests.

### Cited Findings
- Survey (Lerch, Arthur et al., 2025) [PRE, arXiv:2506.05104]: "no de-facto standards" for which data collection methods fit which methodology; triangulation/mixed methods is crucial; MUSHRA (ITU-R BS.1534) uses an anchor and needs fewer participants than MOS; BS.1116 is double-blind triple-stimulus with hidden reference; Likert scales are the most common for quality/enjoyment/coherence — [arXiv:2506.05104](https://arxiv.org/html/2506.05104v4)
- Same survey: Turing tests conflate indistinguishability with aesthetic success and "over-reward imitation"; small samples + high variance bias toward wrongly accepting "no difference"; tested excerpts may not represent the model's overall output depending on selection — [arXiv:2506.05104](https://arxiv.org/html/2506.05104v4)
- Same survey citing Chu et al. 2022: listener criteria overlap (e.g., melodiousness vs naturalness); creativity was absent across 40 reviewed studies; give participants operational definitions since listeners conflate artistic and recording quality — [arXiv:2506.05104](https://arxiv.org/html/2506.05104v4)
- Same survey on model *use*: NASA-TLX, SUS, UEQ, User Engagement Scale, Goldsmiths MSI; **Creativity Support Index (Cherry & Latulipe 2014)** is "the most influential" creativity-tool questionnaire, but few AI-music studies use it; Bougueng Tchemeube et al. (2023) added trust, perceived authorship and flexibility items; CSI lacks reflection (Ford & Bryan-Kinns 2023); controlled A-B comparisons often use a baseline without AI features (Louie et al.); interviews have no standard question set, typically thematic analysis — [arXiv:2506.05104](https://arxiv.org/html/2506.05104v4)
- Pairwise preference at scale: a 2025 benchmark collected 15,600 pairwise comparisons over 12 generators and ranked with Elo (search-result description; paper not opened) — see Gaps.
- ReaLJam's small-N protocol (N=6, 1-hour remote sessions, 45 s baseline + eight 45 s takes each varying one setting + free-choice final take; pairwise comparisons on interest/adaptation/control/enjoyment; post-study 1–5 Likert) and its honest limitation of no statistical tests — [ReaLJam](https://arxiv.org/html/2502.21267v1)
- Cococo: within-subjects, counterbalanced order, 7-point items on control/comprehension/collaboration/trust/ownership with significance testing at N=21 — [Cococo PDF](https://youralien.github.io/files/cococo_chi2020_copy.pdf)
- First-person methods: Stefánsdóttir & Magnusson used stimulated recall of video/audio, think-aloud, and reflective discussion with collaborators — [Frontiers 2025](https://doi.org/10.3389/fcomp.2025.1578595); Rhapsody Refiner used diaries + logs + interviews over 4 weeks — [arXiv:2509.25834](https://arxiv.org/abs/2509.25834v1)
- Wizard-of-Oz as a method for testing interactions not yet implementable, with ethical care at debrief — [Thelle & Fiebrink](https://ualresearchonline.arts.ac.uk/id/eprint/20204/1/ThelleFiebrink_NeurIPSCreativity2023.pdf)

### Inferences — proposed T25 protocol (single expert user, within-subject)
1. **Stimuli**: for each genre profile in scope (e.g., 4–6 of the 13), and for each of the three actions, generate K≥5 matched pairs: same request, seed, current bank and knob state; A = first unreviewed candidate (baseline that passes hard validation only — required by F11), B = reviewed/revised output. Render deterministically through the *same external synths* (record audio), each excerpt = old bank last phrase + reveal + 1–2 phrases (so the transition is judged, matching spec §3). Fix loudness; no visual cues.
2. **Blinding**: a script assigns left/right randomly and logs the key; the user never sees which is which (consistent with T17's ethos). Include ~10% duplicate pairs (same pair repeated, sides swapped) to measure the listener's self-consistency, and a few identical-pair catch trials.
3. **Response**: forced-choice preference + strength (e.g., 3-point) on 2–3 operationally defined criteria (e.g., "fits the genre", "transition works", "would keep it live"); optional free-text one-liner. Avoid MUSHRA (no meaningful reference/anchor for generative music) and Turing questions per the survey's critique.
4. **Analysis**: per genre, report win rate of B with a two-sided sign/binomial test and a confidence interval; pool across genres with a Bradley-Terry/Elo-style fit only if multiple system variants are compared (e.g., tuned metric versions). Report self-consistency rate; treat differences below it as noise. State explicitly it is N=1 and does not generalize (the spec already says "do not claim quality from score alone").
5. **Metric tuning link**: correlate the fitness-function score difference (B−A) with preference per pair; disagreements are the tuning set. Keep a held-out set of pairs not used for tuning to avoid overfitting the critic to one session.
6. **In-situ complement (ecological)**: during real performance sessions log presses, reveals, and whether Revert was pressed within N bars of a reveal, and whether the user then re-reverted (returned). "Revert within 1–2 bars" is an implicit rejection signal, comparable across reviewed vs unreviewed modes (toggle hidden in inspector, counterbalanced by session).
7. **Qualitative**: after each session, 5-minute stimulated recall (replay recording, user narrates surprising/bad reveals), plus a short CSI-style questionnaire with added trust/authorship items (per Bougueng Tchemeube et al. via survey) administered at most once per week to see trends rather than significance.

### Gaps
- Did not open Cherry & Latulipe's CSI paper directly or Bougueng Tchemeube et al. 2023; item wording not verified.
- No music-specific best-worst scaling (BWS) study found; BWS rationale for music evaluation is unverified, so it is not recommended here over pairwise comparison.
- No guidance found on minimum trials for single-listener paired comparisons in music; the K≥5 per cell figure above is an inference, not sourced.
- The pairwise Elo benchmark (arXiv:2506.19085) was not opened.

## Q4. Reusable GitHub repositories (license, last activity, what to reuse)

### Takeaway
Very little live-co-creative code is permissively licensed *and* MIDI-centric. Magenta RealTime and magenta-js/Magenta Studio (Apache-2.0) are the reusable permissive options; VampNet is MIT (audio). Strudel, Tidal, Sonic Pi and Somax2 are copyleft (AGPL/GPL) and should be reference-only. For T25 tooling, pymushra (MIT) is reusable; webMUSHRA uses a custom Fraunhofer licence; beaqleJS is GPL.

### Cited Findings (license and last push from GitHub API, queried 2026-12-10)
| Repo | License | Last push | Reuse for GENESIS |
|---|---|---|---|
| [magenta/magenta-realtime](https://github.com/magenta/magenta-realtime) | Apache-2.0 (code); weights CC-BY-4.0 per README | 2026-12-10 | Reference for streaming scheduler, MIDI-note conditioning, AUv3 packaging; audio model itself not a fit for MIDI-out |
| [magenta/magenta-js](https://github.com/magenta/magenta-js) | Apache-2.0 | 2026-06-22 | MIDI note-sequence utilities, MusicVAE/Coconet-style symbolic models (TS/JS) |
| [magenta/magenta-studio](https://github.com/magenta/magenta-studio) | Apache-2.0 | 2026-06-19 | Example of generative MIDI tools packaged for a DAW (Max for Live / standalone) |
| [hugofloresgarcia/vampnet](https://github.com/hugofloresgarcia/vampnet) | MIT | 2025-05-16 | Audio masked-token generation; used live in Agents in Concert; conceptual only |
| [DYCI2/Somax2](https://github.com/DYCI2/Somax2) | GPL-3.0 | 2026-11-25 | **Reference-only**; co-improvisation agent design (Max) |
| [tidalcycles/strudel](https://github.com/tidalcycles/strudel) | AGPL-3.0, archived (moved to Codeberg) | 2025-06-19 | **Reference-only**; pattern/Euclid semantics |
| [tidalcycles/Tidal](https://github.com/tidalcycles/Tidal) | GPL-3.0, archived | 2025-06-13 | **Reference-only** |
| [sonic-pi-net/sonic-pi](https://github.com/sonic-pi-net/sonic-pi) | AGPL-3.0-or-later per LICENSE.md (API reports NOASSERTION) | 2026-12-10 | **Reference-only**; time-sync/live-loop scheduling ideas |
| [Neutone/neutone_sdk](https://github.com/Neutone/neutone_sdk) | LGPL-2.1 | 2025-12-05 | Audio-model plugin SDK; weak copyleft, audio-only — low relevance |
| [acids-ircam/RAVE](https://github.com/acids-ircam/RAVE) | CC BY-NC 4.0 (LICENSE file) | 2026-12-05 | **Not reusable commercially**; audio only |
| [nils-werner/pymushra](https://github.com/nils-werner/pymushra) | MIT | 2026-07-03 | Python harness for web listening tests (pairs with webMUSHRA) |
| [audiolabs/webMUSHRA](https://github.com/audiolabs/webMUSHRA) | Custom Fraunhofer software licence ("patent licenses may be required") | 2026-05-20 | Supports MUSHRA and paired-comparison style tests; check licence before redistribution |
| [HSU-ANT/beaqlejs](https://github.com/HSU-ANT/beaqlejs) | GPL-3.0 | 2019-03-09 | **Reference-only**; ABX/MUSHRA browser tests, stale |

- Strudel's default sound banks are licensed separately (dough-samples) from its AGPL code — search-result summary of README, [Codeberg uzu/strudel](https://codeberg.org/uzu/strudel) (not opened directly).

### Inferences
- For T25 the simplest compliant option is a ~100-line in-repo script (randomize pair order/sides, play WAVs, log choices to CSV) rather than adopting a web test framework; pymushra/webMUSHRA are overkill for N=1 and webMUSHRA's licence needs review.
- Euclidean/Bjorklund algorithms are trivial and should be implemented from the published algorithm rather than ported from GPL/AGPL code (Strudel/Tidal).
- No public code was found for ReaLJam or jam_bot (`google-research/ReaLchords` and `lancelotblanchard/jam_bot` returned 404 — guessed paths, so absence is not proven).

### Gaps
- Did not check permissive Euclidean libraries or Bitwig-extension example repos (out of scope / adjacent researcher).
- ReaLchords/ReaLJam code availability unconfirmed.
