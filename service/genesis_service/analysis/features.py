"""Local audio analysis with librosa (and optionally basic-pitch). Nothing leaves this machine.

Pipeline (one mono 22.05 kHz signal, hop 512 = 23 ms):

1. load            librosa.load (soundfile/libsndfile reads WAV, FLAC, OGG, MP3)
2. separate        librosa.effects.hpss -> harmonic part (notes) and percussive part (drums)
3. tempo + beats   onset strength of the percussive part -> librosa.feature.tempo ->
                   librosa.beat.beat_track; octave correction for electronic tempi
4. meter + bars    beat-level onset autocorrelation (3 vs 4), downbeat phase from harmonic
                   change + low-band energy
5. key + scale     CQT chroma of the harmonic part (+ bass chroma) -> scales.estimate_key
6. phrase          bar-level chroma/MFCC self-similarity at 2/4/8/16-bar lags
7. rhythm          melodic onsets (harmonic part, > 300 Hz) on a beat-locked grid ->
                   division (1/4, 1/8, 1/16, 1/16T) and density (occupied grid slots)
8. lanes           bass / pad / counter activity from band-limited harmonic energy and onsets
9. genre           genre.classify on the measured traits
10. notes          optional: basic-pitch (ONNX) -> melody/bass note statistics + MIDI

Progress goes to an optional callback ``progress(stage, fraction, message)``.
"""
from __future__ import annotations

import importlib
import math
import os
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import genre as genre_mod
from .model import Estimate, SongAnalysis
from . import sections as sec_mod
from .scales import (NOTE_NAMES, SCALE_INTERVALS, SCALE_NAMES, estimate_key, rank_scales,
                     scale_margin)

SR = 22050
HOP = 512
AUDIO_EXTENSIONS = (".wav", ".flac", ".ogg", ".oga", ".mp3", ".aif", ".aiff")
MAX_FILE_BYTES = 300 * 1024 * 1024
MIN_SECONDS = 8.0
DEFAULT_MAX_SECONDS = 150.0     # 'Quick' in the launcher; 0/None = whole song

Progress = Callable[[str, float, str], None]


class AnalysisUnavailable(RuntimeError):
    """The optional analysis libraries are not installed."""


def library_versions() -> Dict[str, str]:
    out = {}
    for name in ("librosa", "numpy", "scipy", "soundfile", "basic_pitch", "onnxruntime"):
        try:
            mod = importlib.import_module(name)
            out[name] = str(getattr(mod, "__version__", "installed"))
        except Exception:
            pass
    return out


def check_available() -> None:
    try:
        importlib.import_module("librosa")
    except Exception as exc:
        raise AnalysisUnavailable(
            "song analysis needs the 'analysis' extra: "
            ".venv\\Scripts\\python -m pip install -e \".[analysis]\"") from exc


def notes_available() -> Tuple[bool, str]:
    """basic-pitch with the ONNX backend (no TensorFlow). Returns (ok, reason)."""
    try:
        import onnxruntime  # noqa: F401
    except Exception as exc:
        return False, f"onnxruntime unavailable ({type(exc).__name__}: {str(exc)[:120]})"
    try:
        import logging
        logging.getLogger().setLevel(max(logging.getLogger().level, logging.ERROR))
        import basic_pitch  # noqa: F401
        if not getattr(basic_pitch, "ONNX_PRESENT", False):
            return False, "basic-pitch did not find onnxruntime"
    except Exception as exc:
        return False, f"basic-pitch unavailable ({type(exc).__name__})"
    return True, "ok"


def check_path(path: os.PathLike | str) -> Path:
    """A local, existing audio file of sane size. Raises ValueError with a user-facing reason."""
    if str(path).startswith(("\\\\", "//")):
        # A network (UNC) path would make Windows connect to that computer: local files only.
        raise ValueError("network paths are not supported; copy the song to this PC first")
    p = Path(path)
    if not p.is_absolute():
        p = p.resolve()
    if p.suffix.lower() not in AUDIO_EXTENSIONS:
        raise ValueError(f"unsupported file type {p.suffix or '(none)'}; use {', '.join(AUDIO_EXTENSIONS)}")
    if not p.is_file():
        raise ValueError("file not found")
    size = p.stat().st_size
    if size == 0 or size > MAX_FILE_BYTES:
        raise ValueError(f"file size {size} bytes is outside 1..{MAX_FILE_BYTES}")
    return p


def _clip01(x: float) -> float:
    return float(max(0.0, min(1.0, x)))


def _np():
    import numpy as np
    return np


# ---------------------------------------------------------------- steps (numpy in, numbers out)

def _tempo_and_beats(y_p, sr: int, forced: Optional[float] = None, hint: Optional[float] = None):
    import librosa
    np = _np()
    env = librosa.onset.onset_strength(y=y_p, sr=sr, hop_length=HOP)
    raw = float(np.atleast_1d(librosa.feature.tempo(onset_envelope=env, sr=sr, hop_length=HOP))[0])
    bpm = raw
    # Electronic dance tempi live in ~90..180. Fold obvious half/double-time readings.
    tg = librosa.feature.tempogram(onset_envelope=env, sr=sr, hop_length=HOP)
    ac = tg.mean(axis=1)
    freqs = librosa.tempo_frequencies(len(ac), sr=sr, hop_length=HOP)

    def strength(b: float) -> float:
        valid = np.isfinite(freqs) & (freqs > 0)
        i = int(np.argmin(np.abs(np.where(valid, freqs, np.inf) - b)))
        return float(ac[i])

    if forced:
        estimated = _refine_bpm(env, _fold(raw, strength), sr)
        bpm = _refine_bpm(env, float(forced), sr)
        if abs(bpm - forced) > 0.015 * forced:      # refinement wandered: trust the user
            bpm = float(forced)
    else:
        bpm = _refine_bpm(env, _fold(raw, strength), sr)
        if hint and abs(hint - bpm) > 0.03 * bpm and not any(abs(hint - bpm * r) <= 0.02 * hint
                                                              for r in (0.5, 2.0)):
            # The section pass measured another tempo for this part: keep whichever pulse the
            # onsets actually repeat at (librosa's prior can prefer a wrong lag when the
            # tempogram is flat, e.g. 112 for a 140 bpm 16th-note groove).
            h = _refine_bpm(env, float(hint), sr)
            if _comb(env, h, sr) > _comb(env, bpm, sr):
                bpm = h
    _, beats = librosa.beat.beat_track(onset_envelope=env, sr=sr, hop_length=HOP, bpm=bpm, units="frames")
    beats = np.asarray(beats, dtype=int)
    times = librosa.frames_to_time(beats, sr=sr, hop_length=HOP)
    conf = 0.0
    if len(times) >= 8:
        ibi = np.diff(times)
        # (No IBI-based tempo: beat_track rounds the period to whole frames, ~2 % steps.)
        cv = float(np.std(ibi) / max(1e-9, np.mean(ibi)))
        regularity = _clip01(1.0 - cv / 0.12)
        s_main = strength(bpm)
        s_other = max([strength(bpm * k) for k in (0.5, 2.0, 2 / 3, 1.5) if 50 <= bpm * k <= 220] or [0.0])
        salience = _clip01((s_main - s_other) / max(1e-9, s_main) + 0.5)
        conf = regularity * salience
    detail = {"rawBpm": round(raw, 2), "alternatives": _alternatives(bpm, strength)}
    if forced:
        detail.update({"source": "chosen", "estimatedBpm": round(estimated, 2)})
    else:
        detail["source"] = "estimated"
    return env, float(bpm), beats, times, conf, detail


def _comb(env, bpm: float, sr: int) -> float:
    """Mean onset autocorrelation at 1, 2 and 4 beats (normalized): how well ``bpm`` explains
    the repetition in ``env``."""
    import librosa
    np = _np()
    x = env - np.mean(env)
    lag = 60.0 / bpm * sr / HOP
    ac = librosa.autocorrelate(x, max_size=int(4 * lag) + 3)
    if ac[0] <= 0:
        return 0.0
    vals = []
    for k in (1, 2, 4):
        i = k * lag
        j = int(i)
        if j + 1 >= len(ac):
            break
        vals.append(float(ac[j] + (ac[j + 1] - ac[j]) * (i - j)))
    return float(np.mean(vals) / ac[0]) if vals else 0.0


def _fold(bpm: float, strength) -> float:
    """Electronic dance tempi live in ~90..180: fold obvious half/double-time readings."""
    if bpm < 90 and 100 <= bpm * 2 <= 180 and strength(bpm * 2) > 0.6 * strength(bpm):
        return bpm * 2
    if bpm > 185 and strength(bpm / 2) > 0.6 * strength(bpm):
        return bpm / 2
    return bpm


ALT_RATIOS = ((0.5, "half-time"), (2.0, "double-time"), (2 / 3, "x2/3: triplet feel"),
              (1.5, "x3/2"), (0.75, "x3/4: dotted / 3-against-4 feel"), (4 / 3, "x4/3"))


def _alternatives(bpm: float, strength) -> List[Dict[str, Any]]:
    """Tempi a listener (or another tool) could equally call the tempo of this music: the same
    pulse counted differently. ``strength`` is the share of the main tempo's periodicity."""
    bpm = float(bpm)
    s0 = max(1e-9, strength(bpm))
    out = []
    for r, why in ALT_RATIOS:
        b = bpm * r
        if 60 <= b <= 200:
            out.append({"bpm": round(b, 2), "ratio": round(r, 4), "why": why,
                        "strength": round(min(2.0, strength(b) / s0), 3)})
    out.sort(key=lambda a: -a["strength"])
    return out


def _refine_bpm(env, bpm: float, sr: int) -> float:
    """Sub-bin tempo from the onset autocorrelation, in a cascade over 1, 2, 4, 8 and 16 beats.

    librosa's tempo estimate is quantized to tempogram lags (~2-3 % steps at 120-145 bpm).
    Each step looks for the peak only within +-1/13 beat of where the previous, more
    precise step predicts it, so it cannot jump to a neighbouring 16th or triplet peak (the
    old one-shot search over +-4 % of 8 beats did exactly that at 145 bpm), and the longer
    lags then bring the error well under 0.5 %."""
    import librosa
    np = _np()
    x = env - np.mean(env)
    beat_lag = 60.0 / bpm * sr / HOP
    ac = None
    for beats in (1, 2, 4, 8, 16):
        lag0 = beats * beat_lag
        half = max(1.0, 0.075 * beat_lag)
        lo, hi = int(math.floor(lag0 - half)), int(math.ceil(lag0 + half)) + 1
        if lo < 1 or hi + 1 >= len(x) // 2:
            break
        if ac is None or len(ac) < hi + 2:
            ac = librosa.autocorrelate(x, max_size=min(len(x), max(hi + 2, int(17 * beat_lag) + 4)))
        i = lo + int(np.argmax(ac[lo:hi]))
        if not (0 < i < len(ac) - 1) or i in (lo, hi - 1) and beats > 1:
            break          # no real peak inside the window: keep the last good estimate
        a, b, c = ac[i - 1], ac[i], ac[i + 1]
        den = a - 2 * b + c
        shift = 0.5 * (a - c) / den if den != 0 else 0.0
        beat_lag = (i + max(-0.5, min(0.5, shift))) / beats
    return float(60.0 * sr / (HOP * beat_lag))


def _meter(env, beats) -> Tuple[int, float, Dict[str, float]]:
    np = _np()
    if len(beats) < 16:
        return 4, 0.0, {}
    b = env[beats] - np.mean(env[beats])

    def ac(lag: int) -> float:
        x, y = b[:-lag], b[lag:]
        den = math.sqrt(float(np.sum(x * x) * np.sum(y * y))) or 1.0
        return float(np.sum(x * y) / den)

    a3, a4 = ac(3), ac(4)
    meter = 3 if a3 > a4 + 0.1 else 4
    conf = _clip01(0.5 + abs(a4 - a3)) if meter == 4 else _clip01(abs(a3 - a4) * 2)
    return meter, conf, {"ac3": round(a3, 3), "ac4": round(a4, 3)}


def _downbeat_phase(chroma_h, low_energy, beats, meter: int) -> int:
    """Bar phase 0..meter-1: harmonic change + low-band energy are strongest on downbeats."""
    np = _np()
    n = chroma_h.shape[1]
    beats = beats[beats < n]
    if len(beats) < meter * 4:
        return 0
    import librosa
    bc = librosa.util.sync(chroma_h, beats, aggregate=np.median)
    change = np.r_[0.0, np.linalg.norm(np.diff(bc, axis=1), axis=0)]
    change = change[: len(beats)]
    low = low_energy[beats]
    low = low / (np.max(low) or 1.0)
    score = []
    for p in range(meter):
        score.append(float(np.mean(change[p::meter])) + 0.5 * float(np.mean(low[p::meter])))
    return int(np.argmax(score))


def _bar_starts(beats, phase: int, meter: int):
    return beats[phase::meter]


def _phrase(bar_feats) -> Tuple[int, float, Dict[str, float]]:
    """bar_feats: (dims, bars). Periodicity contrast at 2/4/8/16 bars."""
    np = _np()
    n = bar_feats.shape[1]
    if n < 12:
        return 4, 0.0, {"reason": "too few bars"}
    x = bar_feats - bar_feats.mean(axis=1, keepdims=True)
    x = x / (np.linalg.norm(x, axis=0, keepdims=True) + 1e-9)

    def sim(lag: int) -> float:
        if lag >= n - 2:
            return float("nan")
        return float(np.mean(np.sum(x[:, :-lag] * x[:, lag:], axis=0)))

    prior = {2: 0.92, 4: 1.0, 8: 1.0, 16: 0.9}
    contrast = {}
    for L in (2, 4, 8, 16):
        if L + 1 >= n - 2:
            continue
        around = [v for v in (sim(L - 1), sim(L + 1)) if not math.isnan(v)]
        c = sim(L) - (sum(around) / len(around) if around else 0.0)
        contrast[L] = c
    if not contrast:
        return 4, 0.0, {}
    scored = {L: c * prior[L] for L, c in contrast.items()}
    best = max(scored, key=lambda L: (scored[L], -abs(L - 4)))
    # Prefer the longer period when it repeats nearly as strongly (a 4-bar loop inside 8 bars).
    if best == 4 and 8 in scored and scored[8] >= 0.9 * scored[4]:
        best = 8
    ordered = sorted(scored.values(), reverse=True)
    top = scored[best]
    second = max([v for L, v in scored.items() if L != best] or [0.0])
    conf = _clip01((top - second) / max(0.05, abs(top))) * _clip01(top / 0.15) if top > 0 else 0.0
    del ordered
    return best, conf, {"contrast": {str(L): round(v, 3) for L, v in contrast.items()}}


def _grid_times(beat_times, per_beat: int):
    np = _np()
    pts = []
    for a, b in zip(beat_times[:-1], beat_times[1:]):
        pts.extend(a + (b - a) * k / per_beat for k in range(per_beat))
    return np.asarray(pts)


def _occupancy(onsets, grid, per_bar: int, tol: float):
    """Share of grid slots per bar that hold an onset (within tol of the slot spacing)."""
    np = _np()
    if len(grid) < per_bar or len(onsets) == 0:
        return np.zeros(1), np.zeros(len(grid), dtype=bool)
    idx = np.searchsorted(grid, onsets)
    hit = np.zeros(len(grid), dtype=bool)
    spacing = float(np.median(np.diff(grid)))
    for o, i in zip(onsets, idx):
        best = None
        for j in (i - 1, i):
            if 0 <= j < len(grid) and (best is None or abs(grid[j] - o) < abs(grid[best] - o)):
                best = j
        if best is not None and abs(grid[best] - o) <= tol * spacing:
            hit[best] = True
    bars = len(grid) // per_bar
    occ = hit[: bars * per_bar].reshape(bars, per_bar).mean(axis=1) if bars else np.zeros(1)
    return occ, hit


def _alignment(onsets, beat_times, per_beat: int) -> Tuple[float, float]:
    """How tightly onsets sit on a ``per_beat`` grid, independent of a constant offset.

    Each onset's position inside its beat, times ``per_beat``, is a phase; R is the length of
    the mean phase vector (1 = all on the grid, ~0 = random) and the second value is the
    grid offset in beats (onset detectors and the beat tracker disagree by a few ms)."""
    np = _np()
    if len(beat_times) < 2 or len(onsets) == 0:
        return 0.0, 0.0
    o = onsets[(onsets >= beat_times[0]) & (onsets < beat_times[-1])]
    if len(o) == 0:
        return 0.0, 0.0
    i = np.searchsorted(beat_times, o, side="right") - 1
    frac = (o - beat_times[i]) / (beat_times[i + 1] - beat_times[i])
    z = np.exp(2j * np.pi * frac * per_beat)
    m = z.mean()
    return float(abs(m)), float(np.angle(m) / (2 * np.pi) / per_beat)


def _band_onsets(S_db, mel_f, lo: float, hi: float, sr: int):
    import librosa
    np = _np()
    sel = (mel_f >= lo) & (mel_f < hi)
    env = librosa.onset.onset_strength(S=S_db[sel], sr=sr, hop_length=HOP)
    on = librosa.onset.onset_detect(onset_envelope=env, sr=sr, hop_length=HOP, units="time")
    return env, np.asarray(on)


def _degree_stats(pcs, root: int, scale: str) -> Dict[str, Any]:
    """Share of note time inside the scale and the relative weight of each scale degree
    (1.0 = most used). The weights have the shape of the device's degree weights."""
    iv = SCALE_INTERVALS[scale]
    pcs = [float(v) for v in pcs]
    in_scale = sum(pcs[(root + i) % 12] for i in iv)
    degree = [pcs[(root + i) % 12] for i in iv]
    top = max(degree) or 1.0
    return {"inScaleShare": round(in_scale, 3), "degreeWeights": [round(d / top, 3) for d in degree]}


def _note_material(y, sr: int, root: int, scale: str, bpm: float, midi_out: Optional[Path]
                   ) -> Dict[str, Any]:
    np = _np()
    import tempfile
    import soundfile as sf
    from basic_pitch import ICASSP_2022_MODEL_PATH
    from basic_pitch.inference import predict
    # basic-pitch reads a file: hand it exactly the analyzed slice, via a private temp file.
    # GENESIS_ANALYSIS_TMP: a folder the launcher deletes even when Cancel kills this process.
    with tempfile.TemporaryDirectory(prefix="genesis-analysis-",
                                     dir=os.environ.get("GENESIS_ANALYSIS_TMP") or None) as tmp:
        wav = Path(tmp) / "slice.wav"
        sf.write(str(wav), y, sr)
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()):   # it prints the temp path
            _, midi, events = predict(str(wav), ICASSP_2022_MODEL_PATH, midi_tempo=float(bpm))
    if midi_out is not None:
        midi.write(str(midi_out))
    notes = [(float(s), float(e), int(p), float(a)) for s, e, p, a, *_ in events]
    out: Dict[str, Any] = {"method": "basic-pitch (ONNX)", "noteCount": len(notes)}
    if not notes:
        return out
    bar_s = 4 * 60.0 / bpm
    span = max(e for _, e, _, _ in notes) - min(s for s, _, _, _ in notes)
    bars = max(1.0, span / bar_s)
    def lane(sel: List[Tuple[float, float, int, float]]) -> Dict[str, Any]:
        if not sel:
            return {"noteCount": 0}
        pcs = np.zeros(12)
        for s, e, p, a in sel:
            pcs[p % 12] += (e - s) * a
        pcs = pcs / (pcs.sum() or 1.0)
        pitches = [p for _, _, p, _ in sel]
        return {
            "noteCount": len(sel), "notesPerBar": round(len(sel) / bars, 2),
            "lowest": int(min(pitches)), "highest": int(max(pitches)),
            "meanPitch": round(float(np.mean(pitches)), 1),
            **_degree_stats(pcs, root, scale),
            "pitchClassProfile": [round(float(v), 4) for v in pcs],
        }

    bass = [n for n in notes if n[2] < 52]
    upper = [n for n in notes if n[2] >= 55]
    # Skyline: the highest note per 1/16 onset slot is the melody.
    slot = bar_s / 16
    top: Dict[int, Tuple[float, float, int, float]] = {}
    for n in upper:
        k = int(n[0] / slot)
        if k not in top or n[2] > top[k][2]:
            top[k] = n
    melody = sorted(top.values())
    all_pc = np.zeros(12)
    for s, e, p, a in notes:
        all_pc[p % 12] += (e - s) * a
    k = estimate_key(list(all_pc))
    norm_pc = all_pc / (all_pc.sum() or 1.0)
    out["_profile"] = [float(v) for v in norm_pc]
    out.update({"melody": lane(melody), "bass": lane(bass),
                "keyFromNotes": {"root": k.root, "label": k.label,
                                 "confidence": k.key_confidence}})
    return out


# ---------------------------------------------------------------- public entry point

def window(total: float, max_seconds: Optional[float]) -> Tuple[float, Optional[float]]:
    """(offset, duration) of the part to analyze. Long songs: a slice starting at 20 % (past
    the intro, where the groove and harmony have usually settled). ``max_seconds`` None/0 =
    whole file."""
    if not max_seconds or not math.isfinite(total) or total <= max_seconds:
        return 0.0, None
    offset = min(0.2 * total, total - max_seconds)
    return round(max(0.0, offset), 2), float(max_seconds)


def analyze(path: os.PathLike | str, *, max_seconds: Optional[float] = DEFAULT_MAX_SECONDS,
            notes: bool = False, midi_out: Optional[os.PathLike | str] = None,
            progress: Optional[Progress] = None, sections: bool = True,
            tempo: Optional[float] = None) -> SongAnalysis:
    """Analyze one local audio file. Raises ValueError (bad input) or AnalysisUnavailable.

    ``max_seconds``: analyze at most this many seconds (a slice from 20 % into the song);
    None or 0 analyzes the whole file. ``notes``: also transcribe notes with basic-pitch;
    ``midi_out``: write those notes as a MIDI file. ``sections``: also map the whole song's
    parts (key / tempo / energy changes); in quick mode the analyzed slice is then the main
    part with a beat instead of a fixed slice from 20 %. ``tempo``: use this bpm (one of the
    offered alternatives, or the user's own) instead of estimating it; grid, density, phrase
    and genre then follow from it."""
    check_available()
    p = check_path(path)
    say = progress or (lambda *_: None)
    timings: Dict[str, float] = {}
    warnings: List[str] = []
    t0 = time.perf_counter()

    def lap(name: str, t: float) -> float:
        now = time.perf_counter()
        timings[name] = now - t
        return now

    import warnings as _w
    _w.filterwarnings("ignore", category=UserWarning, module="librosa")
    _w.filterwarnings("ignore", category=FutureWarning, module="librosa")
    import librosa
    np = _np()

    say("load", 0.02, f"loading {p.suffix.lower()} file")
    try:
        total = float(librosa.get_duration(path=str(p)))
    except Exception:
        total = float("nan")
    offset, duration = window(total, max_seconds)
    sec_out: Optional[Dict[str, Any]] = None
    try:
        if sections:
            y_full, sr = librosa.load(str(p), sr=SR, mono=True)      # one decode for both
            total = len(y_full) / sr
            offset, duration = window(total, max_seconds)
        else:
            y, sr = librosa.load(str(p), sr=SR, mono=True, offset=offset, duration=duration)
    except Exception as exc:
        raise ValueError(f"could not decode audio ({type(exc).__name__})") from None
    if sections:
        if len(y_full) / sr >= MIN_SECONDS and float(np.max(np.abs(y_full))) >= 1e-4:
            say("sections", 0.05, "mapping the song's sections (whole song)")
            ts = time.perf_counter()
            found = sec_mod.find_sections(y_full, sr)
            sec_list = found["list"]
            reason = "whole song" if duration is None else "fixed slice from 20 % (no clear main part)"
            main = sec_mod.main_section(sec_list)
            sm = sec_mod.summary(sec_list)
            # Quick mode listens to one part, the main one with a beat, whenever the song has
            # parts: averaging an intro, a drop and a tempo change describes none of them.
            changes = len(sec_list) > 1
            if max_seconds and (duration is not None or changes) and main \
                    and main["end"] - main["start"] >= 30:
                offset = float(main["start"])
                duration = float(min(max_seconds, main["end"] - main["start"]))
                reason = f"main part with a beat ({main['label']})"
            sec_out = {"list": sec_list, "summary": sm,
                       "analyzed": {"start": round(offset, 1),
                                    "end": round(offset + (duration or total), 1), "reason": reason},
                       "detail": found["detail"]}
            timings["sections"] = time.perf_counter() - ts
            say("sections", 0.09, f"found {len(sec_list)} section(s)")
        i0 = int(offset * sr)
        y = y_full[i0: i0 + int(duration * sr)] if duration else y_full
        del y_full
    analyzed = len(y) / sr
    if not math.isfinite(total):
        total = analyzed
    if analyzed < MIN_SECONDS:
        raise ValueError(f"audio is {analyzed:.1f} s long; need at least {MIN_SECONDS:.0f} s")
    if float(np.max(np.abs(y))) < 1e-4:
        raise ValueError("audio is silent")
    if total > analyzed + 1:
        warnings.append(f"analyzed {analyzed:.0f} s of {total:.0f} s, from {offset:.0f} s "
                        "(choose 'Whole song' for everything)")
    if sec_out:
        sm, sl = sec_out["summary"], sec_out["list"]
        dt = sec_mod.describe_time
        tr = sec_mod.tempo_runs(sl)
        if sm.get("tempoChanges") and len(tr) > 1:
            warnings.append("tempo changes: " + ", ".join(
                f"{b:.0f} bpm ({dt(a0)}-{dt(a1)})" for b, a0, a1 in tr)
                + "; the device follows Bitwig's tempo, so pick the part you want")
        kr = sec_mod.runs(sl, lambda x: x["keyLabel"] if x["end"] - x["start"] >= sec_mod.MIN_SECTION_S else None)
        if sm.get("keyChanges") and len(kr) > 1:
            warnings.append("key changes: " + ", ".join(f"{k} ({dt(a0)}-{dt(a1)})" for k, a0, a1 in kr))
    say("load", 0.10, f"loaded {analyzed:.0f} s of {total:.0f} s")
    t = lap("load", t0)

    say("separate", 0.12, "splitting harmonic and percussive parts")
    y_h, y_p = librosa.effects.hpss(y)
    e_h, e_p = float(np.sum(y_h ** 2)), float(np.sum(y_p ** 2))
    harmonic_ratio = e_h / max(1e-12, e_h + e_p)
    t = lap("separate", t)

    say("tempo", 0.30, "finding tempo and beats")
    hint = None
    if sec_out:
        an = sec_out["analyzed"]
        inside = [x for x in sec_out["list"] if x["beat"] and x["bpm"]
                  and x["start"] <= an["start"] + 1 and x["end"] >= an["end"] - 1]
        hint = inside[0]["bpm"] if inside else None
    env, bpm, beats, beat_times, tempo_conf, tempo_detail = _tempo_and_beats(y_p, sr, tempo, hint)
    if len(beats) < 8:
        warnings.append("no steady beat found; rhythm values are rough")
    if sec_out:
        seen = []
        for x in sec_out["list"]:
            b = x.get("bpm")
            if not (x["beat"] and b) or abs(b - bpm) <= 0.03 * bpm or any(abs(b - q) <= 0.02 * b for q in seen):
                continue
            seen.append(b)
            tempo_detail["alternatives"].insert(0, {
                "bpm": round(b, 2), "ratio": round(b / bpm, 4),
                "why": f"tempo of section {sec_mod.describe_time(x['start'])}-{sec_mod.describe_time(x['end'])}"
                       + (f" ({sec_mod.relation(b, bpm)})" if sec_mod.relation(b, bpm) else ""),
                "strength": None, "section": x["index"]})
    t = lap("tempo", t)

    say("key", 0.45, "estimating key and scale")
    chroma_h = librosa.feature.chroma_cqt(y=y_h, sr=sr, hop_length=HOP)
    weight = librosa.feature.rms(y=y_h, hop_length=HOP)[0][: chroma_h.shape[1]]
    prof = (chroma_h[:, : len(weight)] * weight).sum(axis=1)
    bass_chroma = librosa.feature.chroma_cqt(y=y_h, sr=sr, hop_length=HOP,
                                             fmin=librosa.note_to_hz("C1"), n_octaves=3)
    bass_prof = bass_chroma.sum(axis=1)
    key = estimate_key(list(prof), list(bass_prof))
    t = lap("key", t)

    say("structure", 0.55, "meter, bars and phrase length")
    S = librosa.feature.melspectrogram(y=y_h, sr=sr, hop_length=HOP, n_mels=96)
    S_db = librosa.power_to_db(S, ref=np.max)
    mel_f = librosa.mel_frequencies(n_mels=96, fmax=sr / 2)
    S_p = librosa.feature.melspectrogram(y=y_p, sr=sr, hop_length=HOP, n_mels=96)
    low_energy = S_p[mel_f < 150].sum(axis=0) + S[mel_f < 150].sum(axis=0)
    meter, meter_conf, meter_detail = _meter(env, beats)
    phase = _downbeat_phase(chroma_h, low_energy, beats, meter)
    bar_frames = _bar_starts(beats, phase, meter)
    n_frames = chroma_h.shape[1]
    bar_frames = bar_frames[bar_frames < n_frames]
    mfcc = librosa.feature.mfcc(S=librosa.power_to_db(S), n_mfcc=13)
    if len(bar_frames) >= 3:
        # Per bar: the chroma and timbre of each of its beats (pattern inside the bar, not just
        # its average), so a melody that repeats every 4 bars over one chord is still visible.
        bf = beats[(beats >= bar_frames[0]) & (beats < n_frames)]
        beat_chroma = librosa.util.sync(chroma_h, bf, aggregate=np.mean)[:, 1:]
        beat_mfcc = librosa.util.sync(mfcc[1:], bf, aggregate=np.mean)[:, 1:]
        beat_mfcc = beat_mfcc / (np.std(beat_mfcc) or 1.0)
        nb = (beat_chroma.shape[1] // meter) * meter
        per_beat = np.vstack([beat_chroma[:, :nb], 0.5 * beat_mfcc[:, :nb]])
        feats = per_beat.reshape(per_beat.shape[0], nb // meter, meter).transpose(0, 2, 1)
        feats = feats.reshape(per_beat.shape[0] * meter, nb // meter)
        phrase_bars, phrase_conf, phrase_detail = _phrase(feats)
    else:
        phrase_bars, phrase_conf, phrase_detail = 4, 0.0, {"reason": "too few bars"}
    t = lap("structure", t)

    say("rhythm", 0.68, "measuring rhythm density and grid")
    bt = beat_times
    _, mel_on = _band_onsets(S_db, mel_f, 300, 4000, sr)
    _, bass_on = _band_onsets(S_db, mel_f, 30, 160, sr)
    _, high_on = _band_onsets(S_db, mel_f, 2000, 8000, sr)
    p_db = librosa.power_to_db(S_p, ref=np.max)
    _, kick_on = _band_onsets(p_db, mel_f, 30, 150, sr)
    _, hat_on = _band_onsets(p_db, mel_f, 5000, 11000, sr)
    start = bt[phase] if len(bt) > phase else 0.0
    bt_bars = bt[bt >= start - 1e-6]
    g16 = _grid_times(bt_bars, 4)
    g8 = _grid_times(bt_bars, 2)
    g4 = _grid_times(bt_bars, 1)
    g16t = _grid_times(bt_bars, 6)
    r16, off16 = _alignment(mel_on, bt_bars, 4)
    r16t, off16t = _alignment(mel_on, bt_bars, 6)
    r8, _ = _alignment(mel_on, bt_bars, 2)
    beat_len = 60.0 / bpm
    mel_on16 = mel_on - off16 * beat_len          # remove the constant detector offset
    occ16, hit16 = _occupancy(mel_on16, g16, 16, 0.3)
    occ8, _ = _occupancy(mel_on16, g8, 8, 0.3)
    occ4, _ = _occupancy(mel_on16, g4, 4, 0.3)
    off8 = float(hit16[1::2].sum() / max(1, hit16.sum()))          # onsets on odd 16ths
    hit8 = hit16[0::2]
    off4 = float(hit8[1::2].sum() / max(1, hit8.sum())) if len(hit8) else 0.0
    if len(mel_on) < 4 or len(g16) < 16:
        division, density, div_conf, dens_conf = "1/16", 0.25, 0.0, 0.0
        warnings.append("too few melodic onsets for a rhythm estimate; using defaults")
    else:
        # Triplet only when onsets clearly lock to sixths of a beat, not to 16ths or 8ths.
        triplet = r16t > r16 + 0.15 and r16 < 0.35 and r16t > r8 + 0.1
        if triplet:
            division = "1/16T"
            occ, _ = _occupancy(mel_on - off16t * beat_len, g16t, 24, 0.3)
            # Hats on the same triplet grid back this up; melody alone could be a swung 16th.
            hats_t = _alignment(hat_on, bt_bars, 6)[0] > _alignment(hat_on, bt_bars, 4)[0] + 0.1
            div_conf = min(0.85 if hats_t else 0.6, _clip01((r16t - r16) / 0.3))
        elif off8 < 0.12 and off4 < 0.12:
            division, occ, div_conf = "1/4", occ4, _clip01(1 - off4 / 0.12)
        elif off8 < 0.12:
            division, occ, div_conf = "1/8", occ8, _clip01(1 - off8 / 0.12)
        elif r8 >= 0.35:
            # Onsets lock to the 8th grid (phase-coherent), and the odd-16th onsets are a minority
            # (ghost triggers of decaying notes, ornaments): straight 16ths give r8 near 0.
            division, occ, div_conf = "1/8", occ8, _clip01((r8 - 0.2) / 0.4) * _clip01(1.2 - off8)
        else:
            division, occ, div_conf = "1/16", occ16, _clip01(min(off8 / 0.25, r16 / 0.4))
        density = _clip01(float(np.mean(occ)))
        cv = float(np.std(occ) / max(1e-6, np.mean(occ)))
        dens_conf = _clip01(1.0 - cv / 1.5) * _clip01(len(occ) / 16)
        density = max(1 / 16, density)
    syncopation = off8 if division in ("1/16", "1/16T") else off4
    t = lap("rhythm", t)

    say("lanes", 0.78, "estimating lane activity")
    band = lambda lo, hi: S[(mel_f >= lo) & (mel_f < hi)].sum(axis=0)      # noqa: E731
    total_e = S.sum(axis=0) + 1e-12
    low_share = float(np.mean(band(30, 160) / total_e))
    occ_b8, _ = _occupancy(bass_on, g8, 8, 0.3)
    occ_b16, hit_b16 = _occupancy(bass_on, g16, 16, 0.3)
    bass_present = _clip01(low_share / 0.15)
    bass_act = _clip01((0.25 + 0.9 * float(np.mean(occ_b8))) * bass_present)
    mid = band(200, 2000)
    mid_db = librosa.power_to_db(mid + 1e-12, ref=np.max)
    sustained = float(np.mean(mid_db > -25))                 # share of frames with steady mid energy
    mid_onset_rate = len(mel_on) / max(1.0, analyzed)
    pad_act = _clip01(sustained * harmonic_ratio * 1.2 * (1.0 if mid_onset_rate < 6 else 0.8))
    occ_h16, _ = _occupancy(high_on, g16, 16, 0.3)
    high_share = float(np.mean(band(2000, 8000) / total_e))
    counter_act = _clip01(float(np.mean(occ_h16)) * 1.3 * _clip01(high_share / 0.05))
    lane_conf = 0.35 + 0.25 * tempo_conf
    lanes = {
        "melody": Estimate(round(density, 3), round(dens_conf, 3), {"source": "melodic onsets > 300 Hz"}),
        "bass": Estimate(round(bass_act, 3), round(lane_conf * _clip01(bass_present + 0.3), 3),
                         {"lowBandShare": round(low_share, 3), "onsetsPer8th": round(float(np.mean(occ_b8)), 3)}),
        "pad": Estimate(round(pad_act, 3), round(lane_conf * 0.8, 3),
                        {"sustainedShare": round(sustained, 3)}),
        "counter": Estimate(round(counter_act, 3), round(lane_conf * 0.7, 3),
                            {"highBandShare": round(high_share, 3)}),
    }
    t = lap("lanes", t)

    say("genre", 0.85, "matching a GENESIS genre")
    kick_occ, _ = _occupancy(kick_on, g4, 4, 0.25)
    hat_hits = _occupancy(hat_on, g8, 8, 0.25)[1]
    hats_off = float(hat_hits[1::2].mean()) if len(hat_hits) > 1 else 0.0
    rep = 0.0
    if "contrast" in phrase_detail and len(bar_frames) > 6:
        bc = librosa.util.sync(chroma_h, bar_frames, aggregate=np.mean)
        diffs = np.linalg.norm(np.diff(bc, axis=1), axis=0)
        rep = _clip01(1.0 - float(np.median(diffs)) / 0.5)
    centroid = float(np.mean(librosa.feature.spectral_centroid(y=y, sr=sr, hop_length=HOP)))
    gf = {
        "bpm": bpm,
        "four_on_floor": _clip01(float(np.mean(kick_occ))),
        "offbeat_hats": _clip01(hats_off),
        "syncopation": _clip01(syncopation),
        "harmonic_ratio": _clip01(harmonic_ratio),
        "brightness": _clip01((centroid - 1000) / 3000),
        "pad": pad_act,
        "bass16": _clip01(float(np.mean(occ_b16)) * 1.5),
        "percussive": _clip01((1 - harmonic_ratio) * 2.2),
        "density": density,
        "repetition": rep,
        "minor": 1.0 if key.quality == "minor" else 0.0,
    }
    g_name, g_conf, g_detail = genre_mod.classify(gf)
    t = lap("genre", t)

    notes_out: Optional[Dict[str, Any]] = None
    scale_from_notes: Optional[Tuple[str, float]] = None
    if notes:
        ok, why = notes_available()
        if not ok:
            notes_out = {"skipped": why}
            warnings.append(f"note extraction skipped: {why}")
        else:
            say("notes", 0.88, "transcribing notes with basic-pitch (slow)")
            try:
                notes_out = _note_material(y, sr, key.root, key.scale, bpm,
                                           Path(midi_out) if midi_out else None)
                kfn = notes_out.get("keyFromNotes")
                prof_notes = notes_out.pop("_profile", None)
                if kfn and kfn["root"] == key.root and prof_notes is not None:
                    # Transcribed notes have no overtones, so they decide 6th/7th degrees better
                    # than CQT chroma (whose harmonics add false major thirds).
                    chroma_n = [float(v) for v in prof]
                    cs = sum(chroma_n) or 1.0
                    mix = [0.35 * c / cs + 0.65 * n for c, n in zip(chroma_n, prof_notes)]
                    ranked = rank_scales(mix, key.root, None)
                    # Coverage matters more than the margin: if the notes sit inside the scale,
                    # using it is musically safe even when a neighbouring mode fits as well.
                    cover = _degree_stats(prof_notes, key.root, ranked[0][0])["inScaleShare"]
                    conf = 0.5 * scale_margin(ranked) + 0.5 * _clip01((cover - 0.8) / 0.2)
                    scale_from_notes = (ranked[0][0], round(conf, 3))
                if kfn and kfn["root"] == key.root:
                    notes_out["agreesWithAudioKey"] = True
                elif kfn:
                    notes_out["agreesWithAudioKey"] = False
                    warnings.append(f"notes suggest {kfn['label']}, audio suggests {key.label}")
            except Exception as exc:
                notes_out = {"skipped": f"basic-pitch failed ({type(exc).__name__})"}
                warnings.append(notes_out["skipped"])
            t = lap("notes", t)

    if meter != 4:
        warnings.append(f"meter looks like {meter}/4; GENESIS plays 4/4 only")
    key_conf = key.key_confidence
    scale_name, scale_conf, scale_src = key.scale, key.scale_confidence, "audio chroma"
    scale_scores = [list(x) for x in key.scale_scores]
    if scale_from_notes is not None:
        scale_name, scale_conf, scale_src = scale_from_notes[0], scale_from_notes[1], "chroma + notes"
        scale_scores = [[n, round(v, 3)] for n, v in ranked[:4]]
    if notes_out:
        for lane_name in ("melody", "bass"):
            ln = notes_out.get(lane_name) or {}
            if "pitchClassProfile" in ln:
                ln.update(_degree_stats(ln["pitchClassProfile"], key.root, scale_name))
    if notes_out and notes_out.get("agreesWithAudioKey"):
        key_conf = min(1.0, key_conf + 0.15)
    say("done", 1.0, "analysis complete")
    timings["total"] = time.perf_counter() - t0
    return SongAnalysis(
        file_name=p.name, duration_s=total, analyzed_s=analyzed,
        tempo=Estimate(round(bpm, 2), round(tempo_conf, 3), tempo_detail),
        meter=Estimate(meter, round(meter_conf, 3), {**meter_detail, "supported": meter == 4}),
        key=Estimate(key.root, round(key_conf, 3),
                     {"rootName": NOTE_NAMES[key.root], "quality": key.quality,
                      "label": f"{NOTE_NAMES[key.root]} {scale_name}", "candidates": [list(c) for c in key.candidates]}),
        scale=Estimate(scale_name, scale_conf,
                       {"index": SCALE_NAMES.index(scale_name),
                        "intervals": list(SCALE_INTERVALS[scale_name]),
                        "source": scale_src, "audioOnly": key.scale, "scores": scale_scores}),
        genre=Estimate(g_name, g_conf, g_detail),
        phrase=Estimate(phrase_bars, round(phrase_conf, 3), phrase_detail),
        density=Estimate(round(density, 3), round(dens_conf, 3),
                         {"pulsesOf16": max(1, round(density * 16)), "syncopation": round(syncopation, 3)}),
        division=Estimate(division, round(div_conf, 3),
                          {"align16": round(r16, 3), "align16T": round(r16t, 3), "align8": round(r8, 3),
                           "offbeat16Share": round(off8, 3),
                           "hatsAlign16": round(_alignment(hat_on, bt_bars, 4)[0], 3),
                           "hatsAlign16T": round(_alignment(hat_on, bt_bars, 6)[0], 3),
                           "offsetMs": round(1000 * off16 * beat_len, 1)}),
        lanes=lanes, notes=notes_out, sections=sec_out, warnings=warnings, libraries=library_versions(),
        timings_s=timings,
    )
