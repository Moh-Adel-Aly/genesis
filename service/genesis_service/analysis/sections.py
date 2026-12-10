"""Section-by-section view of a whole song: where key, tempo, energy or drums change.

One light pass over the full signal (coarse frames, ~2 s blocks). Boundaries come from a
novelty curve: the distance between the 16 s before and after each block, over
harmony (chroma), loudness, drum activity, brightness and the local tempo pulse. Each
section then gets its own tempo (with the same sub-bin refinement as the main analysis),
key/scale and a short description.

Sections are what a listener would call parts (intro, break, drop), not bars: the minimum
length is :data:`MIN_SECTION_S`.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from .scales import NOTE_NAMES, estimate_key

HOP = 512           # onset envelope (as the main analysis)
CHOP = 2048         # chroma / loudness frames (~93 ms at 22.05 kHz)
BLOCK_S = 2.0       # novelty resolution
CONTEXT_S = 16.0    # each side of a candidate boundary
MIN_SECTION_S = 16.0


def _np():
    import numpy
    return numpy


def _blocks(x, frames_per_block: int):
    """Mean over consecutive blocks along the last axis (drops the ragged end)."""
    n =x.shape[-1] // frames_per_block
    if n == 0:
        return x[..., :0]
    return x[..., : n * frames_per_block].reshape(*x.shape[:-1], n, frames_per_block).mean(axis=-1)


def _pulse(env, sr: int, fpb: int):
    """Per block: strength of the 1-beat periodicity for 60..200 bpm (local tempogram), so a
    tempo change shows up as a moving peak."""
    import librosa
    np = _np()
    tg = librosa.feature.tempogram(onset_envelope=env, sr=sr, hop_length=HOP, win_length=384)
    freqs = librosa.tempo_frequencies(tg.shape[0], sr=sr, hop_length=HOP)
    # 12 log-spaced tempo bands 60..200 bpm
    edges = np.geomspace(60, 200, 13)
    bands = np.stack([tg[(freqs >= lo) & (freqs < hi)].mean(axis=0) if np.any((freqs >= lo) & (freqs < hi))
                      else np.zeros(tg.shape[1]) for lo, hi in zip(edges[:-1], edges[1:])])
    return _blocks(bands, fpb)


def _novelty(F, k: int):
    """Distance between the k blocks before and after each block boundary."""
    np = _np()
    n = F.shape[1]
    nov = np.zeros(n)
    for i in range(1, n):
        a, b = F[:, max(0, i - k):i], F[:, i:min(n, i + k)]
        if a.shape[1] < 2 or b.shape[1] < 2:
            continue
        nov[i] = float(np.linalg.norm(a.mean(axis=1) - b.mean(axis=1)))
    return nov


def _peaks(nov, min_gap: int, floor: float) -> List[int]:
    np = _np()
    order = np.argsort(nov)[::-1]
    chosen: List[int] = []
    for i in order:
        if nov[i] < floor:
            break
        if all(abs(int(i) - j) >= min_gap for j in chosen):
            chosen.append(int(i))
    return sorted(chosen)


def _section_tempo(env, sr: int) -> Tuple[Optional[float], float]:
    import librosa
    np = _np()
    from .features import _refine_bpm
    if len(env) < 8 * sr / HOP:
        return None, 0.0
    raw = float(np.atleast_1d(librosa.feature.tempo(onset_envelope=env, sr=sr, hop_length=HOP))[0])
    bpm = raw
    if bpm < 90 and 100 <= bpm * 2 <= 180:
        bpm *= 2
    elif bpm > 185:
        bpm /= 2
    bpm = _refine_bpm(env, bpm, sr)
    # Pulse clarity: how far the beat-lag autocorrelation stands out.
    x = env - env.mean()
    lag = int(round(60.0 / bpm * sr / HOP))
    ac = librosa.autocorrelate(x, max_size=lag * 2 + 2)
    clarity = float(max(0.0, ac[lag]) / ac[0]) if ac[0] > 0 else 0.0
    return bpm, clarity


def find_sections(y, sr: int, offset_s: float = 0.0) -> Dict[str, Any]:
    """-> {"list": [...], "boundaries": [...], "detail": {...}}. ``offset_s`` shifts the
    reported times (if ``y`` does not start at 0 in the song)."""
    import librosa
    np = _np()
    dur = len(y) / sr
    env = librosa.onset.onset_strength(y=y, sr=sr, hop_length=HOP)
    chroma = librosa.feature.chroma_cqt(y=y, sr=sr, hop_length=CHOP)
    bass = librosa.feature.chroma_cqt(y=y, sr=sr, hop_length=CHOP,
                                      fmin=librosa.note_to_hz("C1"), n_octaves=3)
    rms = librosa.feature.rms(y=y, hop_length=CHOP)[0]
    S = np.abs(librosa.stft(y, n_fft=2048, hop_length=CHOP))
    freqs = librosa.fft_frequencies(sr=sr, n_fft=2048)
    centroid = (freqs[:, None] * S).sum(axis=0) / (S.sum(axis=0) + 1e-9)
    low = S[freqs < 150].sum(axis=0)
    fpb_c = max(1, int(round(BLOCK_S * sr / CHOP)))
    fpb_o = max(1, int(round(BLOCK_S * sr / HOP)))
    ch_b = _blocks(chroma, fpb_c)
    loud_b = librosa.amplitude_to_db(_blocks(rms[None, :], fpb_c)[0] + 1e-9, ref=1.0)
    cen_b = _blocks(centroid[None, :], fpb_c)[0]
    low_b = librosa.amplitude_to_db(_blocks(low[None, :], fpb_c)[0] + 1e-9, ref=1.0)
    on_b = _blocks(env[None, :], fpb_o)[0]
    pulse_b = _pulse(env, sr, fpb_o)
    n = min(ch_b.shape[1], len(loud_b), len(on_b), pulse_b.shape[1])
    if n < 4:
        return {"list": [], "boundaries": [], "detail": {"reason": "too short"}}
    ch_b = ch_b[:, :n] / (ch_b[:, :n].sum(axis=0, keepdims=True) + 1e-9)
    loud = loud_b[:n]
    drums = on_b[:n] / (np.percentile(on_b[:n], 95) + 1e-9)
    pulse = pulse_b[:, :n] / (pulse_b[:, :n].sum(axis=0, keepdims=True) + 1e-9)
    F = np.vstack([
        2.0 * ch_b,                                     # harmony
        (loud / 6.0)[None, :],                          # 6 dB ~ one unit
        ((low_b[:n] - loud) / 6.0)[None, :],            # bass weight
        np.clip(drums, 0, 2)[None, :],
        (cen_b[:n] / 1500.0)[None, :],
        1.5 * pulse,
    ])
    k = max(2, int(round(CONTEXT_S / BLOCK_S)))
    nov = _novelty(F, k)
    # Floor: well above the typical within-section fluctuation of the song itself.
    med = float(np.median(nov[nov > 0])) if np.any(nov > 0) else 0.0
    mad = float(np.median(np.abs(nov[nov > 0] - med))) if np.any(nov > 0) else 0.0
    floor = max(0.35, med + 4.0 * mad)
    min_gap = max(2, int(round(MIN_SECTION_S / BLOCK_S)))
    cuts = [c for c in _peaks(nov, min_gap, floor) if min_gap <= c <= n - min_gap // 2]
    edges_blk = [0] + cuts + [n]
    sections: List[Dict[str, Any]] = []
    for a, b in zip(edges_blk[:-1], edges_blk[1:]):
        t0, t1 = a * BLOCK_S, (b * BLOCK_S if b < n else dur)
        sections.append(_describe(y, sr, env, chroma, bass, loud, drums, a, b, t0, t1))
    sections = _merge(sections)
    peak = max((s["loudnessDb"] for s in sections), default=0.0)
    for i, s in enumerate(sections):
        s["index"] = i
        s["relLoudnessDb"] = round(s["loudnessDb"] - peak, 1)
        s["label"] = _label(s, i, len(sections))
        s["start"] = round(s["start"] + offset_s, 1)
        s["end"] = round(s["end"] + offset_s, 1)
    return _plain({"list": sections,
            "boundaries": [s["start"] for s in sections[1:]],
            "detail": {"floor": round(floor, 3), "blockSeconds": BLOCK_S,
                       "maxNovelty": round(float(np.max(nov)), 3)}})


def _plain(x):
    """numpy scalars -> Python numbers, so the result is JSON-ready."""
    if isinstance(x, dict):
        return {k: _plain(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_plain(v) for v in x]
    if hasattr(x, "item") and not isinstance(x, (str, bytes)):
        return x.item()
    return x


def _describe(y, sr, env, chroma, bass, loud, drums, a: int, b: int, t0: float, t1: float) -> Dict[str, Any]:
    np = _np()
    e0, e1 = int(t0 * sr / HOP), int(t1 * sr / HOP)
    c0, c1 = int(t0 * sr / CHOP), int(t1 * sr / CHOP)
    bpm, clarity = _section_tempo(env[e0:e1], sr)
    prof = chroma[:, c0:c1].sum(axis=1)
    key = estimate_key(list(prof), list(bass[:, c0:c1].sum(axis=1)))
    has_beat = bool(float(np.mean(drums[a:b])) > 0.45 and clarity > 0.15)
    return {
        "start": round(float(t0), 1), "end": round(float(t1), 1),
        "bpm": round(float(bpm), 2) if bpm else None,
        "pulseClarity": round(float(clarity), 3),
        "beat": has_beat,
        "root": key.root, "rootName": NOTE_NAMES[key.root], "quality": key.quality,
        "scale": key.scale, "keyLabel": f"{NOTE_NAMES[key.root]} {key.scale}",
        "keyConfidence": round(float(key.key_confidence), 3),
        "loudnessDb": round(float(np.mean(loud[a:b])), 1),
        "drums": round(float(np.mean(drums[a:b])), 3),
    }


def _same(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    tempo_same = (a["bpm"] is None or b["bpm"] is None
                  or abs(a["bpm"] - b["bpm"]) <= 0.02 * max(a["bpm"], b["bpm"]) or not (a["beat"] and b["beat"]))
    return (a["root"] == b["root"] and tempo_same and a["beat"] == b["beat"]
            and abs(a["loudnessDb"] - b["loudnessDb"]) < 3.0)


def _merge(secs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Join neighbours that ended up the same in every reported respect."""
    out: List[Dict[str, Any]] = []
    for s in secs:
        if out and _same(out[-1], s):
            p = out[-1]
            la, lb = p["end"] - p["start"], s["end"] - s["start"]
            w = la / max(1e-9, la + lb)
            p["end"] = s["end"]
            p["loudnessDb"] = round(w * p["loudnessDb"] + (1 - w) * s["loudnessDb"], 1)
            p["drums"] = round(w * p["drums"] + (1 - w) * s["drums"], 3)
            if lb > la:
                for k in ("bpm", "pulseClarity", "keyLabel", "scale", "keyConfidence", "quality"):
                    p[k] = s[k]
            continue
        out.append(dict(s))
    return out


def _label(s: Dict[str, Any], i: int, n: int) -> str:
    if not s["beat"]:
        return "intro (no beat)" if i == 0 else ("outro (no beat)" if i == n - 1 else "break (no beat)")
    if s["relLoudnessDb"] > -2.5:
        return "main / peak"
    return "groove"


def main_section(secs: List[Dict[str, Any]], min_s: float = 30.0) -> Optional[Dict[str, Any]]:
    """The section a quick analysis should listen to: the longest one with a beat among the
    loudest, else the longest one."""
    if not secs:
        return None
    beat = [s for s in secs if s["beat"] and s["end"] - s["start"] >= min_s]
    pool = beat or [s for s in secs if s["end"] - s["start"] >= min_s]
    if not pool:
        return None
    return max(pool, key=lambda s: (s["end"] - s["start"]) + 4.0 * s["relLoudnessDb"])


def summary(sections: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Whether the song changes key or tempo, and the share of time in each key / tempo."""
    if not sections:
        return {"keyChanges": False, "tempoChanges": False}
    total = sum(s["end"] - s["start"] for s in sections) or 1.0
    keys: Dict[str, float] = {}
    tempi: List[Tuple[float, float]] = []
    for s in sections:
        keys[s["keyLabel"]] = keys.get(s["keyLabel"], 0.0) + (s["end"] - s["start"]) / total
        if s["beat"] and s["bpm"]:
            tempi.append((s["bpm"], s["end"] - s["start"]))
    roots = {s["root"] for s in sections if s["end"] - s["start"] >= MIN_SECTION_S}
    tempo_changes = False
    if tempi:
        ref = max(tempi, key=lambda t: t[1])[0]
        tempo_changes = any(abs(b - ref) > 0.03 * ref for b, _ in tempi)
    return {"keyChanges": len(roots) > 1, "tempoChanges": tempo_changes,
            "keyShare": {k: round(v, 3) for k, v in sorted(keys.items(), key=lambda kv: -kv[1])}}


RATIOS = ((1.0, "same"), (0.5, "half-time"), (2.0, "double-time"), (2 / 3, "x2/3 (triplet feel)"),
          (1.5, "x3/2"), (0.75, "x3/4 (dotted / 3-against-4 feel)"), (4 / 3, "x4/3"))


def relation(a: float, b: float) -> Optional[str]:
    """How tempo a relates to b, if they are the same pulse felt differently."""
    for r, name in RATIOS:
        if abs(a - b * r) <= 0.02 * a:
            return name
    return None


def runs(sections: List[Dict[str, Any]], key) -> List[Tuple[Any, float, float]]:
    """Consecutive sections with the same ``key(section)`` joined: [(value, start, end)].
    ``key`` returning None skips that section (e.g. no beat for tempo)."""
    out: List[Tuple[Any, float, float]] = []
    for s in sections:
        v = key(s)
        if v is None:
            continue
        if out and out[-1][0] == v and abs(out[-1][2] - s["start"]) < 0.5:
            out[-1] = (v, out[-1][1], s["end"])
        else:
            out.append((v, s["start"], s["end"]))
    return out


def tempo_runs(sections: List[Dict[str, Any]]) -> List[Tuple[float, float, float]]:
    """Like :func:`runs` for tempo: neighbours within 3 % count as one tempo."""
    out: List[Tuple[float, float, float]] = []
    for s in sections:
        b = s.get("bpm")
        if not (s.get("beat") and b):
            continue
        if out and abs(out[-1][0] - b) <= 0.03 * b and abs(out[-1][2] - s["start"]) < 0.5:
            v, a, _ = out[-1]
            out[-1] = (v, a, s["end"])
        else:
            out.append((float(b), s["start"], s["end"]))
    return out


def describe_time(t: float) -> str:
    m, s = divmod(int(round(t)), 60)
    return f"{m}:{s:02d}"


__all__ = ["find_sections", "main_section", "summary", "describe_time", "MIN_SECTION_S"]
