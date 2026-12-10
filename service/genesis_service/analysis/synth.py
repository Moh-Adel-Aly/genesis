"""Synthetic songs with known answers, for tests and the accuracy benchmark (numpy only).

Each :class:`Part` is a stretch of music with its own tempo, key, scale, groove and drum
pattern. A :class:`SongSpec` strings parts together, so section detection has a ground truth
too. The tones can be plain (sine + one octave) or ``rich`` (saw-like, 10 harmonics), which
puts strong overtones into the chroma - the case that fooled the first scale estimate.

Nothing here is recorded music; it is generated from the spec, deterministically per seed.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from .scales import SCALE_INTERVALS

SR = 22050

# Grooves: positions of the melodic notes inside one beat, as fractions of the beat.
GROOVES = {
    "straight16": (0.0, 0.25, 0.5, 0.75),
    "straight8": (0.0, 0.5),
    "triplet": (0.0, 1 / 3, 2 / 3),                 # 1/8T
    "triplet16": (0.0, 1 / 6, 2 / 6, 3 / 6, 4 / 6, 5 / 6),
    "swing16": (0.0, 0.29, 0.5, 0.79),               # swung 16ths
    "quarter": (0.0,),
}
GROOVE_DIVISION = {"straight16": "1/16", "straight8": "1/8", "triplet": "1/8T",
                   "triplet16": "1/16T", "swing16": "1/16", "quarter": "1/4"}


@dataclass(frozen=True)
class Part:
    seconds: float
    bpm: float
    root: int                       # 0..11
    scale: str = "Natural Minor"    # device scale name
    groove: str = "straight8"
    drums: str = "four"             # four (kick every beat), half (kick on 1 and 3... of half time), none
    hats: bool = True
    rich: bool = False              # saw-like tones with many overtones
    pad: bool = True
    melody_skip: float = 0.0        # probability to rest on a groove slot


@dataclass(frozen=True)
class SongSpec:
    name: str
    parts: Tuple[Part, ...]
    seed: int = 1
    genre_hint: Optional[str] = None   # what a human would call it (for the report only)

    @property
    def seconds(self) -> float:
        return sum(p.seconds for p in self.parts)


@dataclass
class Truth:
    name: str
    bpm: float
    root: int
    scale: str
    division: str
    meter: int = 4
    sections: List[Tuple[float, float, float, int]] = field(default_factory=list)  # start, end, bpm, root


def truth(spec: SongSpec, main: int = -1) -> Truth:
    """Ground truth; ``main`` = index of the part the analysis is expected to describe
    (default: the longest part with drums)."""
    if main < 0:
        drummed = [i for i, p in enumerate(spec.parts) if p.drums != "none"] or list(range(len(spec.parts)))
        main = max(drummed, key=lambda i: spec.parts[i].seconds)
    p = spec.parts[main]
    secs, t = [], 0.0
    for q in spec.parts:
        secs.append((round(t, 2), round(t + q.seconds, 2), q.bpm, q.root))
        t += q.seconds
    return Truth(spec.name, p.bpm, p.root, p.scale, GROOVE_DIVISION[p.groove], 4, secs)


def render(spec: SongSpec):
    """-> float32 mono signal at :data:`SR`."""
    import numpy as np
    rng = np.random.default_rng(spec.seed)
    total = int(spec.seconds * SR) + SR
    y = np.zeros(total, dtype=np.float64)

    def add(start: float, sig) -> None:
        i = int(start * SR)
        j = min(total, i + len(sig))
        if 0 <= i < total:
            y[i:j] += sig[: j - i]

    def tone(midi: float, dur: float, amp: float, rich: bool, decay: float = 3.0):
        t = np.arange(max(1, int(dur * SR))) / SR
        f = 440.0 * 2 ** ((midi - 69) / 12)
        env = np.exp(-t * decay) * np.minimum(1.0, t / 0.005)
        if rich:
            sig = sum(np.sin(2 * np.pi * f * k * t) / k for k in range(1, 11) if f * k < SR / 2)
        else:
            sig = np.sin(2 * np.pi * f * t) + 0.3 * np.sin(4 * np.pi * f * t)
        return amp * env * sig

    kt = np.arange(int(0.15 * SR)) / SR
    kick = 0.9 * np.sin(2 * np.pi * (50 + 80 * np.exp(-kt * 30)) * kt) * np.exp(-kt * 25)
    hn = int(0.03 * SR)
    t0 = 0.0
    for part in spec.parts:
        beat = 60.0 / part.bpm
        iv = SCALE_INTERVALS[part.scale]
        # Melody uses every scale degree (so the scale is actually audible: a mode differs from
        # its neighbours in one note), stressing tonic, third and fifth.
        degrees = ([0, 2, 4, 5, 4, 1, 0, 6, 5, 3, 2, 4, 0, 4, 2, 0] if len(iv) >= 7
                   else [0, 1, 2, 3, 4, 2, 1, 0])
        beats = int(part.seconds / beat)
        offsets = GROOVES[part.groove]
        k = 0
        for b in range(beats):
            tb = t0 + b * beat
            if part.drums == "four" or (part.drums == "half" and b % 2 == 0):
                add(tb, kick)
            if part.hats:
                hat = 0.15 * rng.standard_normal(hn) * np.exp(-np.arange(hn) / SR * 150)
                add(tb + beat / 2, hat)
            bar = b // 4
            bass_deg = (0, 0, 5, 4)[bar % 4] % len(iv)
            add(tb, tone(36 + part.root + iv[bass_deg], beat * 0.9, 0.35, part.rich))
            for off in offsets:
                if part.melody_skip and rng.random() < part.melody_skip:
                    continue
                d = degrees[k % len(degrees)]
                k += 1
                octave, idx = divmod(d, len(iv))
                note = 60 + part.root + iv[idx] + 12 * octave
                step = (offsets[1] if len(offsets) > 1 else 1.0) * beat
                add(tb + off * beat, tone(note, step * 0.9, 0.22, part.rich))
            if part.pad and b % 4 == 0:
                for i in (0, 2, 4):
                    add(tb, tone(48 + part.root + iv[i % len(iv)] + (12 if i >= len(iv) else 0),
                                 4 * beat, 0.06, part.rich, decay=0.4))
        t0 += part.seconds
    y = y[: int(spec.seconds * SR)]
    y /= (np.max(np.abs(y)) or 1.0) * 1.1
    return y.astype(np.float32)


def write(spec: SongSpec, path) -> None:
    import soundfile as sf
    sf.write(str(path), render(spec), SR)


# --- the benchmark set ------------------------------------------------------------------------

def benchmark_specs() -> List[SongSpec]:
    """Cases chosen to catch the failure modes seen on real music."""
    P = Part
    return [
        SongSpec("house 124 A minor", (P(40, 124, 9, groove="straight16"),)),
        SongSpec("techno 132 F minor rich", (P(40, 132, 5, groove="straight16", rich=True),)),
        SongSpec("trance 138 D major rich", (P(40, 138, 2, "Major", groove="straight16", rich=True),)),
        SongSpec("psy 145 E phrygian", (P(40, 145, 4, "Phrygian", groove="straight16", rich=True),)),
        SongSpec("dnb 174 G minor", (P(40, 174, 7, groove="straight16", drums="half"),)),
        SongSpec("halftime 85 C minor", (P(40, 85, 0, groove="straight8", drums="half"),)),
        SongSpec("triplet house 121 A# minor", (P(40, 121, 10, groove="triplet16", rich=True),)),
        SongSpec("swing deep 120 G dorian", (P(40, 120, 7, "Dorian", groove="swing16"),)),
        SongSpec("downtempo 96 B minor", (P(40, 96, 11, groove="straight8"),)),
        SongSpec("ambient 70 E major no drums",
                 (P(40, 70, 4, "Major", groove="quarter", drums="none", hats=False),)),
        SongSpec("harmonic minor 128 D", (P(40, 128, 2, "Harmonic Minor", groove="straight8", rich=True),)),
        SongSpec("intro + drop 140 Bb minor",
                 (P(24, 140, 10, groove="quarter", drums="none", hats=False),
                  P(48, 140, 10, groove="straight16", rich=True))),
        SongSpec("key change A min -> C min 126",
                 (P(36, 126, 9, groove="straight8"), P(36, 126, 0, groove="straight8"))),
        SongSpec("tempo change 110 -> 145",
                 (P(36, 110, 5, groove="straight8"), P(36, 145, 5, groove="straight16"))),
    ]
