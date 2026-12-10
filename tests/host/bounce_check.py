"""Host check (Spike B offline bounce): onsets and pitch of an exported WAV.

Expects a mono-ish synth render of GENESIS Bank Spike notes at a fixed tempo. Prints the
onset count, the deviation of each onset from the sixteenth grid, onsets per bar and
the set of detected pitches (MIDI). Usage: bounce_check.py FILE.wav --bpm 110
"""
from __future__ import annotations

import argparse
import wave

import numpy as np


def load(path):
    w = wave.open(path)
    sr, n, ch, sw = w.getframerate(), w.getnframes(), w.getnchannels(), w.getsampwidth()
    raw = w.readframes(n)
    if sw == 3:
        a = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3).astype(np.int32)
        x = a[:, 0] | (a[:, 1] << 8) | (a[:, 2] << 16)
        x = np.where(x >= 1 << 23, x - (1 << 24), x) / float(1 << 23)
    elif sw == 2:
        x = np.frombuffer(raw, dtype=np.int16) / 32768.0
    else:
        x = np.frombuffer(raw, dtype=np.int32) / float(1 << 31)
    return sr, x.reshape(-1, ch).mean(axis=1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("wav")
    ap.add_argument("--bpm", type=float, default=110.0)
    a = ap.parse_args()
    sr, x = load(a.wav)
    step = 60.0 / a.bpm / 4.0
    hop = max(1, int(sr * 0.002))
    env = np.sqrt(np.convolve(x * x, np.ones(hop) / hop, mode="same"))
    thr = env.max() * 0.15
    onsets, i = [], 0
    while i < len(env) - 1:
        if env[i] < thr <= env[i + 1]:
            onsets.append(i / sr)
            i += int(sr * step * 0.6)
        else:
            i += 1
    on = np.array(onsets)
    grid = np.round(on / step)
    err = (on - grid * step) * 1000.0
    print(f"file {a.wav}: {len(x) / sr:.2f} s at {sr} Hz, peak {np.abs(x).max():.3f}")
    print(f"onsets {len(on)}; grid deviation ms: mean {err.mean():.2f}, min {err.min():.2f}, max {err.max():.2f}")
    print("onsets per bar", np.bincount((grid // 16).astype(int)).tolist())
    midis = []
    for t in on:
        s = x[int((t + 0.01) * sr):int((t + 0.09) * sr)]
        s = s * np.hanning(len(s))
        spec = np.abs(np.fft.rfft(s, 1 << 16))
        fr = np.fft.rfftfreq(1 << 16, 1 / sr)
        m = (fr > 100) & (fr < 2000)
        midis.append(int(round(69 + 12 * np.log2(fr[m][spec[m].argmax()] / 440.0))))
    vals, counts = np.unique(midis, return_counts=True)
    print("detected pitch (MIDI): count", dict(zip(vals.tolist(), counts.tolist())))


if __name__ == "__main__":
    main()
