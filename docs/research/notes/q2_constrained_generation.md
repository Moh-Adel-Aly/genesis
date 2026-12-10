# Q2: Controllable and constrained symbolic music generation for GENESIS (state of the art 2023-2026)

Scope: techniques that could replace or add to GENESIS's local search (`core/genesis_core/search.py`) and LLM planner/reviewer (`providers.py`, `local_provider.py`), for 4 bars x 4 lanes, under 30 s on a laptop CPU.

Grounding (read from the repo, not cited externally):
- The pitch engine is a stochastic sample-and-hold bank: 1,536 cells of 10 ticks each. Each cell tries the next scale degree with probability p[i] x T[prev][i] (`bank.py`, spec section 4.1). Lanes map the sampled pitch deterministically: fold into range, nearest legal pitch, bass root/fifth preference, pad closest inversion, counter transforms. A low-register-seconds guard runs last (`pitch.py`, spec section 4.4).
- Rhythm comes from one Euclidean master and Boolean gate templates (spec sections 4.2 and 4.3).
- Search loop (spec section 5.1): the planner returns a bounded `Recipe` (ranges or choices per whitelisted field id). The search samples 16 candidates (at most 64), renders them, runs hard validators and scores them with a weighted fitness (spec section 5.3). The reviewer returns ranked IDs and `Patch(candidate_id, field_id, value)` on whitelisted fields, with at most two rounds (spec section 6.4).
- Implication: GENESIS's search space is *parameters of a generator*, not notes. Any note-level technique must either (a) become a new parameterized generator or (b) produce precomputed per-(lane,tick) pitch choices. Spec section 4.4 already allows the second option.

## Q1. Constraint-based and search-based melody and voice leading: what is state of the art and cheap?

### Takeaway
Classic constraint and search methods are still the most predictable and CPU-cheap way to get guaranteed legality. Recent work (2023-2026) mostly wraps them around a neural or LLM proposer rather than replacing them. For a 4-bar x 4-lane problem (about 100-300 note decisions), a hand-written beam or simulated-annealing pass over GENESIS's own parameters, or a small CP-SAT model for per-onset pitch choice, fits easily in seconds. Heavyweight optimality-proving CP (Gecode tonal harmony) can take minutes on hard instances.

### Cited Findings
- **Markov constraints (Pachet & Roy, *Constraints* journal, 2011; peer-reviewed).** Markov generation is recast as a constraint satisfaction problem. "Elementary Markov constraints" combine to give fixed-order, variable-order or smoothed models, and the paper demonstrates them on chord-sequence and melody generation. — [Springer DOI 10.1007/s10601-010-9101-4](https://link.springer.com/article/10.1007/s10601-010-9101-4) (abstract and search summary only; full text not read)
- **MaxOrder (Papadopoulos, Roy & Pachet, AAAI 2014; peer-reviewed).** A global constraint that bans copied chunks longer than a maximum order. The training order alone does not bound plagiarism. — [AAAI: Avoiding Plagiarism in Markov Sequence Generation](https://ojs.aaai.org/index.php/AAAI/article/view/9126) (abstract-level)
- Follow-up: control constraints within the Markov scope can be "compiled" into a new Markov model that is statistically equivalent to the original. In practice this means a constrained sampler that needs no backtracking. There is also a Springer book, *Constrained Markov Sequence Generation* (Pachet, Papadopoulos, Roy). — [Springer book page](https://link.springer.com/978-3-319-43496-4) (search summary only)
- **CP for tonal harmony, "Diatony" (Sprockeels & Van Roy, IJCAI 2024; peer-reviewed).**
  - Gecode model of four-voice diatonic voicing and voice leading for a *given* chord progression, with strict rules plus weighted preferences.
  - Without restarts, some instances hit the 450 s timeout and others took 206 s and 315 s to prove optimality. Restarts significantly reduce time on hard instances.
  - Code: github.com/sprockeelsd/Diatony; the paper states no license.
  - The paper cites Sprockeels et al. 2023 as a full formalization of Fux two-voice counterpoint with a composer-facing rule interface.
  — [IJCAI 2024, DOI 10.24963/ijcai.2024/858](https://ijcai.org/proceedings/2024/858.md)
- **NeuralConstraints (Vassallo, Sandred, Vincenot, *Frontiers in Computer Science*, 2025; peer-reviewed).**
  - Uses a feedforward NN as a heuristic or strict rule inside the Cluster-Engine backtracking solver (Lisp, Max/PWGL).
  - Problems reported: strict NN thresholds caused "excessively long iterations" and backtracking loops; generated melodies often fall into loops; the rhythm domain has no metric awareness.
  - No runtimes and no formal quality evaluation.
  — [Frontiers 10.3389/fcomp.2025.1543074](https://www.frontiersin.org/articles/10.3389/fcomp.2025.1543074/full)
- **MCTS decoding (Ferreira et al., AIIDE 2022; peer-reviewed).**
  - AlphaZero-style PUCT search over a music LM: the LM is the policy, and an emotion classifier plus a discriminator form the value.
  - Outperforms stochastic bi-objective beam search (SBBS) and the CS baseline in almost all quality and emotion metrics.
  - This is the main evidence that search over a learned prior beats plain sampling for controllability.
  — [arXiv 2208.05162](https://arxiv.org/abs/2208.05162) (search summary)
- **Text2midi-InferAlign (2025; preprint).** Reward-guided tree search at inference time over a text-to-MIDI model. Rewards combine text-audio alignment and music-structure alignment; an LM mutates captions to start independent searches. — [arXiv 2505.12669](https://arxiv.org/html/2505.12669v1) (search summary)
- **OR-Tools (CP-SAT):** Apache-2.0; last push 2026-12-10, about 14.5k stars, per `gh api repos/google/or-tools`. **MiniZinc (libminizinc):** license reported as NOASSERTION by GitHub (MPL-2.0 per upstream is my recollection, unverified); last push 2026-12-10. — [google/or-tools](https://github.com/google/or-tools), [MiniZinc/libminizinc](https://github.com/MiniZinc/libminizinc)
- No 2023-2026 peer-reviewed paper on genetic algorithms or simulated annealing for melody turned up in this pass. See Gaps.

### Inferences
- GENESIS's spec explicitly allows "optional precomputed pitch choices keyed by (lane,tick)" (section 4.4). The cleanest drop-in upgrade is a **per-phrase joint pitch assignment** solved as weighted CSP/COP:
  - Variables: pitch per onset (melody, bass, counter) and pad voicing per onset.
  - Domains: legal pitches in the lane range.
  - Soft costs: the existing fitness terms (beat-weighted dissonance, leaps, low seconds, voice-leading distance, distance to the sampled pitch).
  - Size: about 50-200 variables with domains of about 10-25 values. That is small for CP-SAT or for hand-rolled DP/beam search.
- Per-lane monophonic lines with pairwise terms only against already-fixed lanes can be solved *exactly* by Viterbi/DP in milliseconds. Process the lanes in the spec's order (Melody -> Bass -> Pad -> Counter), with costs on adjacent intervals and simultaneous intervals against fixed lanes. This is the cheapest "state of the art" move and needs no dependency.
- Markov constraints / MaxOrder are a good conceptual fit for the pitch bank itself:
  - The bank is already a constrained Markov-ish sampler (p[i] x T[prev][i]).
  - "Compile constraints into the Markov model" maps onto adjusting `transitionBias`/T so constraints (e.g. end on root at bar 4, no 5-gram repeats) hold by construction rather than by rejection.
- Avoid optimality-proving CP (Gecode/Diatony style) on the real-time path. The minutes-scale worst cases above break a 30 s budget. If CP is used, give CP-SAT a time limit and accept the best solution found (anytime behavior).
- Recommended search over generator parameters (the current architecture):
  - Replace i.i.d. sampling of 16-64 recipes with a small **evolutionary or SA loop**: mutate whitelisted fields, keep elites.
  - Or use **successive halving**: render cheap features first, fully score the survivors.
  - The deterministic seeds already make this reproducible.

### Gaps
- I found no source with CPU timing for CP-SAT/MiniZinc on a counterpoint-sized model. The "milliseconds to seconds" estimate above is engineering judgment, not a citation.
- I did not open Sprockeels et al. 2023 (Fux counterpoint) or the full Pachet/Roy texts. Algorithmic details (e.g. arc-consistency cost) are unverified.
- I did not find recent (2023-2026) GA/SA melody papers with a quantitative evaluation. I did not search deeply, so absence here is not evidence that none exist.
- No Strasheela status was checked. It is likely dormant; unverified.

## Q2. Small local symbolic transformers: license, size, CPU feasibility, infilling, activity

### Takeaway
- **Anticipatory Music Transformer:** Apache-2.0 code and weights, 128M "small" model, native infilling and accompaniment. It is the only candidate with both permissive weights and true time-span infilling, so it is the best reuse candidate.
- **MIDI-GPT:** strongest control surface (per-bar and per-track infilling, density, polyphony, pitch range, pitch-class sets, CPU wheels, real-time OSC server), but its **weights are non-commercial**. Treat it as reference-only for commercial use.
- **Composer's Assistant:** MIT code, ISMIR-published, but tied to REAPER and its weight license is unclear.
- **MusicLang Predict:** GPL-3.0. Reference-only.
- **MIDI-LLM, NotaGen, text2midi:** GPU-oriented and/or ABC/score-oriented. Unrealistic for <30 s CPU and lacking infilling.

### Cited Findings

Comparison (GitHub metadata pulled via `gh api` on 2026-12-10):

| Model | Code license | Weights license | Size | Infilling / control | CPU notes | Last push | Evidence |
|---|---|---|---|---|---|---|---|
| Anticipatory Music Transformer (Thickstun et al.) | Apache-2.0 | Apache-2.0 (HF card `stanford-crfm/music-small-800k`) | small = 128M; `music-medium-800k` also exists (size not checked) | accompaniment given melody controls; infilling Colab | README examples use `.cuda()`; no CPU timing | 2026-07-19 (210 stars) | preprint [arXiv 2306.08620](https://arxiv.org/abs/2306.08620); [repo](https://github.com/jthickstun/anticipation); [HF card](https://huggingface.co/stanford-crfm/music-small-800k) |
| MIDI-GPT (Pasquier et al., Metacreation) | MIT | "Metacreation Non-Commercial Research License" → **reference-only** | default arch 512-dim, 6 layers, 8 heads; models yellow_small/medium, prism_medium, expressive_medium; 2048-4096 token context | bar infill keeping other tracks; per-bar/global controls: density, polyphony, duration, plus key, pitch range, silence, pitch-class set, genre (prism/expressive) | CPU default; prebuilt wheels CPython 3.10-3.14 for Win/macOS/Linux; C++20 core; REST and real-time OSC bar-by-bar server; no latency figures | 2026-10-26 (131 stars) | preprint [arXiv 2501.17011](https://arxiv.org/abs/2501.17011); [repo](https://github.com/Metacreation-Lab/MIDI-GPT) README claim |
| Composer's Assistant 1/2 (Malandro) | MIT | not stated on README; trained only on public-domain/permissive MIDI, license ships with download | not stated | multi-track MIDI infilling inside REAPER; CA2 adds "fine-grained user control" | CPU PyTorch works, "a bit slower" than CUDA | 2025-06-16 (74 stars) | peer-reviewed ISMIR 2023 pp. 327-334 and ISMIR 2024 pp. 438-445 (citations per [repo](https://github.com/m-malandro/composers-assistant-REAPER)) |
| MusicLang Predict | **GPL-3.0** → reference-only | own model license, commercial use requires contacting authors | LLaMA2 arch via llama2.c, trained on LAKH | chord/structure-controlled prediction (not detailed here) | llama2.c lineage suggests CPU-friendly (unverified) | 2024-03-25 (dormant) | README claim, [repo](https://github.com/MusicLang/musiclang_predict); base `musiclang` package is BSD (GitHub reports bsd-2-clause, README says BSD 3-Clause; conflict noted) |
| Moonbeam (Guo & Dixon) | Apache-2.0 (repo) | not stated on abstract page | not stated | finetuning architectures with "full anticipatory capabilities" incl. infilling | not stated | 2025-06-12 | preprint [arXiv 2505.15559](https://arxiv.org/abs/2505.15559); [repo](https://github.com/guozixunnicolas/Moonbeam-MIDI-Foundation-Model) |
| MIDI-LLM (Wu et al.) | GitHub reports NOASSERTION (custom LICENSE.md) | not stated | Llama-3.2-1B base + MIDI vocab | text-to-MIDI; no infilling mentioned | recommends GPU ≥16 GB VRAM, CUDA 12, vLLM | 2026-07-27 | [arXiv 2511.03942](https://arxiv.org/abs/2511.03942) (README says ISMIR 2026); [repo](https://github.com/slSeanWU/MIDI-LLM) |
| NotaGen | MIT code | weights license not stated | 110M / 244M / 516M | ABC output, period-composer-instrumentation prompts; no infilling | large needs ≥24 GB GPU; NotaGen-X about 8 GB | 2025-04-21 (1,253 stars) | preprint [arXiv 2502.18008](https://arxiv.org/abs/2502.18008); [repo](https://github.com/ElectricAlexis/NotaGen) |
| text2midi (Bhandari et al., AMAAI-Lab) | MIT | not checked | not stated on abstract | caption → MIDI, LLM encoder + AR decoder | not stated | 2025-02-28 | peer-reviewed AAAI 2025, [arXiv 2412.16526](https://arxiv.org/abs/2412.16526); [repo](https://github.com/AMAAI-Lab/Text2midi) |
| SymphonyNet | MIT | not checked | not checked | symphonic multi-track generation | not checked | 2022-10-07 (dormant) | [repo](https://github.com/symphonynet/SymphonyNet) metadata only |

- MidiTok tokenizer library: MIT, last push 2026-11-25. Useful glue if any token model is adopted. — [Natooz/MidiTok](https://github.com/Natooz/MidiTok)

### Inferences
- **CPU feasibility (estimate, not measured):**
  - 4 bars x 4 lanes at 16th resolution is on the order of 200-600 events. Anticipation uses 3 tokens per event, so roughly 600-1,800 tokens.
  - A 128M GPT-2-class model on a modern laptop CPU in PyTorch typically decodes tens of tokens per second. That puts one sample at roughly 10-60 s, which is borderline for <30 s and leaves no room for 16+ candidates.
  - MIDI-GPT's 6-layer/512-dim default is several times smaller, and its C++ core makes multiple samples per 30 s plausible. Its weight license blocks commercial use.
- **Fit with GENESIS's design:**
  - GENESIS's pitches must come from the shared bank and its rhythms from the master Euclidean grammar (spec section 5.2: "provenance from the master grammar", "no independent Euclidean pattern").
  - A token model generating free notes breaks these invariants. It could only serve as (a) a **scorer/prior**, i.e. a log-likelihood critic of rendered candidates, or (b) a pitch proposer on *fixed* onsets, mapped back into bank cells or (lane,tick) pitch choices.
  - Anticipation's "controls" mechanism (condition on given events) fits (b): fix the melody and onsets, sample the accompaniment pitches.
- Likelihood scoring is far cheaper than generation: one forward pass over about 1-2k tokens per candidate. So a 128M model could rescore 16-64 candidates on CPU within budget. That is my estimate; benchmark it before relying on it.

### Gaps
- No source gave measured CPU latency for any of these models. All CPU numbers above are my estimates and need a benchmark.
- I did not verify the size of Anticipation medium/large or confirm its peer-reviewed venue (believed TMLR; unverified).
- No license was verified for the Moonbeam, Composer's Assistant, text2midi or SymphonyNet weights.
- MMM (the older Metacreation Multi-Track Music Machine) appears to be superseded by MIDI-GPT. The repo at `Metacreation-Lab/MMM-JSB` was not found.
- I did not open the MuPT paper (it is not under `MuPT-hub`, which looks unrelated) or the ChatMusician paper. ChatMusician's GitHub repo has no license file (`gh api` reports none; last push 2024-04-24), so treat it as reference-only.

## Q3. LLM as planner/composer with structured output: what works vs. fails

### Takeaway
Across 2024-2026 evidence, raw LLM note generation is unreliable: low constraint compliance and degenerate textures. Results improve markedly when the LLM works inside a **generate -> measure/verify -> revise** loop over an editable symbolic representation with explicit feedback. Even then, about half the runs abstain or fail on hard constraints. This supports GENESIS's existing split: the LLM chooses bounded parameters or patches and critiques; deterministic code realizes and validates the notes.

### Cited Findings
- **ComposerX (Deng et al., 2024; preprint).** Current LLMs "easily fail" at composition, "generating ill-written music even when equipped with modern techniques like In-Context-Learning and Chain-of-Thoughts". A multi-agent GPT-4 setup "significantly improves" quality. The abstract has no quantitative figures. — [arXiv 2404.18081](https://arxiv.org/abs/2404.18081)
- **Verifier-guided twelve-tone composition (Dai et al., July 2026; preprint).**
  - An LLM proposer sits inside a symbolic generate-verify-repair-trace harness.
  - Constraint-checked delivery rose from 13.3% (raw) to 48.1%, and the harness abstains on 51.9% of runs.
  - A narrower collision/serialization check rose from 33.5% to 58.3%.
  - Raw outputs often "look legal" but collapse into degenerate textures.
  - The symbolic components handle pitch-class assignment.
  — [arXiv 2607.11334](https://arxiv.org/abs/2607.11334)
- **Libretto (June 2026; preprint via HF papers).**
  - Plain-text grammar with integer onset slots, per-voice and per-bar blocks.
  - A 29-axis "structural fingerprint" in percentiles against a fixed 314-song corpus, used to flag degeneracy, not to measure quality.
  - Agent loop: Claude Code with Opus 4.8 generates, measures and revises from musician-readable feedback.
  - Pass rates: full-piece generation 62% -> 94% with the loop; gap filling 12% -> 39%. Retrieval tripled full-piece pass rate (25% -> 75%).
  — [HF papers 2606.22708](https://huggingface.co/papers/2606.22708.md)
- **ABC-Eval (Zhao, Li, Li, Yoshii, Sept 2025; preprint).** 1,086 samples, 10 sub-tasks from ABC syntax parsing to sequence-level reasoning. Seven SOTA LLMs show "notable limitations" in symbolic music processing. — [arXiv 2509.23350](https://arxiv.org/abs/2509.23350v1)
- Other 2025-26 reasoning benchmarks were found but only their abstracts were read; no results are taken from them:
  - CSyMR-Bench: 126 compositional-reasoning MCQs. — [arXiv 2601.11556](https://arxiv.org/abs/2601.11556)
  - WildScore: multimodal score reasoning. — [arXiv 2509.04744](https://arxiv.org/abs/2509.04744)
  - LogicLM-style symbolic reasoning for music. — [arXiv 2510.22455](https://arxiv.org/html/2510.22455v1)
- **Neural/LLM proposer + symbolic solver (NeuralConstraints, 2025)** and the twelve-tone harness are the closest published analogues of "LLM/NN plans, solver realizes and verifies". I found no paper where an LLM emits constraints that a counterpoint CP solver then realizes. — [Frontiers 2025](https://www.frontiersin.org/articles/10.3389/fcomp.2025.1543074/full); [arXiv 2607.11334](https://arxiv.org/abs/2607.11334)

### Inferences
- GENESIS's current contract (Recipe ranges, plus Review patches on whitelisted fields, plus local hard validation) already matches the pattern the evidence supports. Do not move to LLM-emitted notes.
- Libretto and the twelve-tone harness give concrete improvements to borrow:
  1. Show the reviewer an **editable, slot-indexed text view** of the 4 lanes, e.g. one line per bar per lane with 16th-slot indices, plus the per-feature metrics *as percentiles against a reference set*. Avoid raw scores, which reviewers misread.
  2. Give **musician-readable diagnostics**, e.g. "bar 3 beat 1: bass Eb2 against pad D3, minor 9th on a downbeat". The current `Issue(reason)` already carries these.
  3. Allow abstention ("NO MATCH"); the spec already does.
  4. Feed back the **failure reason of the previous patch** in round 2.
- Use the LLM where the evidence says it is useful:
  - Genre-to-parameter mapping (planner).
  - Choosing a harmonic anchor progression (`pitch.harmonicAnchor`).
  - Ranking and explaining among already-valid candidates (reviewer).
  - Do not use it for numeric quality scores; the spec already caps the reviewer at ±0.05.
- One LLM round trip per request is affordable (10 s provider timeout). Multi-agent ComposerX-style pipelines are not, within 30 s.

### Gaps
- No source gave head-to-head numbers for specific frontier models (GPT-4o/5, Claude) on harmony or voice-leading tasks. The ABC-Eval abstract does not name its models.
- I did not open the ChatMusician or MuPT papers, so their claims are not reported here.
- Libretto's authors and code license were not shown on the page I read.

## Q4. Realistic recommendation for 4 bars, <30 s, laptop CPU

### Takeaway
Keep the LLM as a bounded planner/reviewer and make the deterministic side smarter:
1. Exact per-lane DP/Viterbi (or a time-limited CP-SAT model) for per-(lane,tick) pitch choices under the existing fitness terms.
2. An elitist evolutionary/SA loop over whitelisted recipe fields instead of i.i.d. sampling.
3. Optionally, a small permissive symbolic model (Anticipation small, Apache-2.0) used *only as a likelihood critic*, after a CPU benchmark.

Neural note generators should not be on the critical path in v1.

### Cited Findings
- Optimality-proving CP can take minutes on four-voice harmony instances (timeouts at 450 s without restarts). — [IJCAI 2024 Diatony](https://ijcai.org/proceedings/2024/858.md)
- Search guided by a learned prior plus a value model (PUCT) beats beam-style baselines for controllable generation. — [arXiv 2208.05162](https://arxiv.org/abs/2208.05162)
- Measure-and-revise loops raise LLM pass rates substantially but not to 100%. — [Libretto](https://huggingface.co/papers/2606.22708.md); [arXiv 2607.11334](https://arxiv.org/abs/2607.11334)
- The only permissive-weights infilling model found is Anticipatory Music Transformer small (128M, Apache-2.0). — [HF card](https://huggingface.co/stanford-crfm/music-small-800k)
- MIDI-GPT has the best control and CPU tooling but non-commercial weights. — [MIDI-GPT repo](https://github.com/Metacreation-Lab/MIDI-GPT)

### Inferences
Proposed budget (estimates):

| Stage | What | Time |
|---|---|---|
| Planner | 1 LLM call | ≤10 s, timeout-bounded |
| Search | 64 candidates x (bank generation + render + score) in pure Python | a few seconds, depending on profiling of `search.py` |
| Pitch realization | Viterbi per lane over about 30-120 onsets x about 20 legal pitches | about 10^5 cost evaluations, sub-second in Python |
| Reviewer | 1 LLM call on top 3 candidates, then 1 patch round | ≤10 s |

Optional likelihood-critic pass with a 128M model: one forward pass per finalist only (e.g. top 8), to stay inside budget.

Concrete steps:
1. Add `pitch.choiceTable` / precomputed (lane,tick) pitch choices from a DP solver. The spec already permits this in section 4.4. The bank stays authoritative and the DP only chooses among legal pitches near the sampled pitch, with a cost for deviating from it.
2. Constrain the bank with Markov-constraint ideas: end-of-phrase cadence cells, MaxOrder-style anti-repetition, solved by regenerating only the targeted bars (`pitch.regenerateBars` already exists).
3. Swap uniform recipe sampling for (μ+λ) evolution with deterministic seeds; keep the 64-candidate cap.
4. Reviewer prompt: a slot-grid text rendering plus percentile features plus explicit violations, following Libretto and the twelve-tone harness.
5. Defer neural generators. If explored, prototype Anticipation as a critic offline and benchmark CPU tokens/s on the target laptop first.

### Gaps
- None of the time estimates in this section are backed by measurements. They need profiling on the target laptop.
- I found no published comparison of Anticipation likelihood against a hand-crafted fitness for scoring short loops.

## Q5. Reusable GitHub repos (excluding the known list)

### Takeaway
The safest to reuse are google/or-tools (Apache-2.0, active), jthickstun/anticipation (Apache-2.0 code and weights), and Natooz/MidiTok (MIT, active). MIDI-GPT is MIT code with non-commercial weights. MusicLang Predict is GPL. ChatMusician has no license. Diatony has no stated license. Treat the last four as reference-only.

### Cited Findings
GitHub metadata pulled via `gh api` on 2026-12-10:

| Repo | License | Last push | Reuse | Risk |
|---|---|---|---|---|
| [google/or-tools](https://github.com/google/or-tools) | Apache-2.0 | 2026-12-10 | CP-SAT for time-limited pitch/voicing COP | large dependency (wheel about tens of MB); determinism needs fixed seed and 1 worker |
| [MiniZinc/libminizinc](https://github.com/MiniZinc/libminizinc) | NOASSERTION per GitHub | 2026-12-10 | modelling language for prototyping counterpoint rules | extra toolchain; license needs manual check |
| [jthickstun/anticipation](https://github.com/jthickstun/anticipation) | Apache-2.0 (weights Apache-2.0 per HF) | 2026-07-19 | infilling/accompaniment model, likelihood critic | CPU speed unknown; Lakh-trained; free-note output conflicts with bank invariants |
| [Metacreation-Lab/MIDI-GPT](https://github.com/Metacreation-Lab/MIDI-GPT) | MIT code / NC weights | 2026-10-26 | API design reference: per-bar attribute controls, OSC bar-by-bar server | **weights non-commercial: reference-only** |
| [m-malandro/composers-assistant-REAPER](https://github.com/m-malandro/composers-assistant-REAPER) | MIT code | 2025-06-16 | infilling UX and control ideas | REAPER-coupled; weight license unclear |
| [guozixunnicolas/Moonbeam-MIDI-Foundation-Model](https://github.com/guozixunnicolas/Moonbeam-MIDI-Foundation-Model) | Apache-2.0 | 2025-06-12 | anticipatory infilling finetune | weight license and size unverified; low activity |
| [MusicLang/musiclang_predict](https://github.com/MusicLang/musiclang_predict) | **GPL-3.0** | 2024-03-25 | reference: chord-conditioned small LLaMA | **GPL plus restricted model; dormant** |
| [MusicLang/musiclang](https://github.com/MusicLang/musiclang) | BSD (2- vs 3-clause conflict) | 2024-03-25 | symbolic music DSL (chord/scale-degree representation) | dormant |
| [Natooz/MidiTok](https://github.com/Natooz/MidiTok) | MIT | 2026-11-25 | tokenization if any model is used | none significant |
| [ElectricAlexis/NotaGen](https://github.com/ElectricAlexis/NotaGen) | MIT code | 2025-04-21 | reference only | GPU-only, ABC/classical |
| [AMAAI-Lab/Text2midi](https://github.com/AMAAI-Lab/Text2midi) | MIT | 2025-02-28 | reference only | text-to-MIDI with no infilling; size and speed unknown |
| [slSeanWU/MIDI-LLM](https://github.com/slSeanWU/MIDI-LLM) | custom (NOASSERTION) | 2026-07-27 | reference only | 1B params, GPU ≥16 GB recommended |
| [hf-lin/ChatMusician](https://github.com/hf-lin/ChatMusician) | none detected | 2024-04-24 | reference only | **no license** |
| [sprockeelsd/Diatony](https://github.com/sprockeelsd/Diatony/tree/IJCAI2024) (repo cited by IJCAI paper) | not stated | not checked | rule set for 4-voice voice leading (strict plus weighted) | license unknown; Gecode C++ |
| juansv2k2/NeuralConstraints (cited by Frontiers paper) | not stated | not checked | design reference | Max/Lisp; license unknown |

### Inferences
- Best reuse is *ideas plus small permissive libraries*, not model weights:
  - Port Diatony-style strict and weighted voice-leading rules into GENESIS's own Python scorer and DP.
  - Use OR-Tools only if the DP turns out insufficient.
- MIDI-GPT's per-bar attribute vocabulary (density, polyphony, pitch range, pitch-class set, silence) is a good template for extending GENESIS's planner `Recipe` fields per bar. The idea is not encumbered by the weight license.

### Gaps
- Last-commit dates are `pushed_at` from the GitHub API, which can reflect any branch push. They are not proof of maintenance.
- I did not check the licenses or last activity of Diatony and NeuralConstraints.
- I did not check the MiniZinc license text.
