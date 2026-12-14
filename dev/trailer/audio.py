#!/usr/bin/env python3
"""The trailer's sound, made from nothing but sine waves and noise (numpy only).

    python3 dev/trailer/audio.py                 # writes out/nadi-trailer-audio.wav

The idea: Nadi means pulse, so the sound has one. A soft beat at 60 a minute while the made-up
server is calm, twice as fast while it works hard (8.5 s to 14.5 s), then calm again. Around it:
a quiet drone in D, one small bell for each thing the picture shows, air for the camera moves,
and a soft click for each tap. Every time below is the same half-second grid the stage uses.
"""
from __future__ import annotations

import os
import wave

import numpy as np

SR = 48000
DUR = 30.0
N = int(SR * DUR)
HERE = os.path.dirname(os.path.abspath(__file__))
rng = np.random.default_rng(108)

NOTE = {"D2": 73.42, "A2": 110.0, "D3": 146.83, "G3": 196.0, "A3": 220.0, "D4": 293.66, "E4": 329.63, "F#4": 369.99,
        "G4": 392.0, "A4": 440.0, "B4": 493.88, "C5": 523.25, "D5": 587.33, "E5": 659.26, "F#5": 739.99, "A5": 880.0,
        "B5": 987.77, "D6": 1174.66}

t_all = np.arange(N) / SR


def db(x):
    return 10 ** (x / 20)


def sstep(a, b, x):
    f = np.clip((x - a) / (b - a), 0, 1)
    return f * f * (3 - 2 * f)


def window(t0, t1, rise, fall):
    """1 between t0 and t1 with soft edges, over the whole length."""
    return sstep(t0, t0 + rise, t_all) * (1 - sstep(t1 - fall, t1, t_all))


def pan(sig, p):
    """p from -1 (left) to 1 (right), equal power."""
    a = (p + 1) * np.pi / 4
    return np.stack([sig * np.cos(a), sig * np.sin(a)])


def add(bus, sig, at):
    """Mix a mono or stereo signal into a stereo bus, starting at `at` seconds."""
    i = int(round(at * SR))
    if sig.ndim == 1:
        sig = np.stack([sig, sig])
    n = min(sig.shape[1], N - i)
    if n > 0 and i >= 0:
        bus[:, i:i + n] += sig[:, :n]


def band(sig, lo, hi, soft=0.35):
    """Keep lo..hi Hz (soft edges), in the frequency domain."""
    spec = np.fft.rfft(sig)
    f = np.fft.rfftfreq(sig.shape[-1], 1 / SR)
    up = sstep(lo * (1 - soft), lo, f) if lo > 0 else 1.0
    down = 1 - sstep(hi, hi * (1 + soft), f)
    return np.fft.irfft(spec * up * down, sig.shape[-1])


# ------------------------------------------------------------------ voices

def bell(freq, length=2.6, bright=1.0):
    """A small mallet note: a sine, a quick glassy overtone, a soft knock at the start."""
    t = np.arange(int(length * SR)) / SR
    env = (1 - np.exp(-t / 0.004)) * np.exp(-t / 0.75)
    body = np.sin(2 * np.pi * freq * t) * env
    over = 0.22 * bright * np.sin(2 * np.pi * freq * 4.0 * t + 0.6) * np.exp(-t / 0.09)
    third = 0.10 * np.sin(2 * np.pi * freq * 2.0 * t) * np.exp(-t / 0.3)
    return (body + over + third) * (1 - np.exp(-t / 0.004))


def thump(strong=1.0):
    """The pulse: a soft low knock with enough middle to be heard on a phone."""
    t = np.arange(int(0.5 * SR)) / SR
    f = 52 + 70 * np.exp(-t / 0.028)
    low = np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-t / 0.13)
    mid = 0.5 * np.sin(2 * np.pi * NOTE["D3"] * t) * np.exp(-t / 0.07)
    # the part a phone speaker can play: a soft knock an octave and two octaves up
    knock = 0.6 * np.sin(2 * np.pi * NOTE["D4"] * t) * np.exp(-t / 0.05) + 0.34 * np.sin(2 * np.pi * NOTE["D5"] * t + 0.4) * np.exp(-t / 0.024)
    return (low + mid + knock) * (1 - np.exp(-t / 0.003)) * strong


def click():
    """A finger on glass."""
    t = np.arange(int(0.12 * SR)) / SR
    n = band(rng.standard_normal(t.size), 1500, 5200) * np.exp(-t / 0.006)
    tone = 0.5 * np.sin(2 * np.pi * 1320 * t) * np.exp(-t / 0.018)
    return (0.6 * n + tone) * (1 - np.exp(-t / 0.0007))


def ping():
    """A new reading arriving: very small, very high."""
    t = np.arange(int(0.5 * SR)) / SR
    return (np.sin(2 * np.pi * 2349.3 * t) + 0.4 * np.sin(2 * np.pi * 3520 * t)) * np.exp(-t / 0.05) * (1 - np.exp(-t / 0.002))


def air(t0, t1, lo, hi, peak=0.5, level=1.0):
    """Moving air for a camera move: filtered noise that swells and falls, a little wider than the move."""
    length = t1 - t0 + 0.5
    n = int(length * SR)
    t = np.arange(n) / SR
    env = np.sin(np.pi * np.clip(t / length, 0, 1)) ** 2
    skew = np.clip(t / length / max(peak, 1e-3), 0, 1) ** 1.5 * np.clip((1 - t / length) / max(1 - peak, 1e-3), 0, 1)
    env = env * 0.4 + skew * 0.6
    out = np.stack([band(rng.standard_normal(n), lo, hi) for _ in range(2)]) * env * level
    return out, t0 - 0.2


def pad_note(freq, env, detune=0.0025, seed=0):
    """A soft held tone: three slightly detuned sines per side and two quiet overtones."""
    out = np.zeros((2, N))
    r = np.random.default_rng(seed)
    for side in range(2):
        for k in (-1, 0, 1):
            f = freq * (1 + k * detune * (1 + 0.3 * side))
            ph = r.uniform(0, 2 * np.pi, 3)
            out[side] += (np.sin(2 * np.pi * f * t_all + ph[0]) + 0.3 * np.sin(2 * np.pi * 2 * f * t_all + ph[1])
                          + 0.09 * np.sin(2 * np.pi * 3 * f * t_all + ph[2])) / 3
    return out * env


# ------------------------------------------------------------------ the score

dry = np.zeros((2, N))        # goes out as it is
wet = np.zeros((2, N))        # goes through the room

busy = window(8.5, 14.9, 0.6, 1.4)                     # the job
light = sstep(24.5, 25.4, t_all)                       # after the theme switch
ending = sstep(27.6, 28.2, t_all)

# the drone: D and A all the way, a fourth (G) while the server works, a third (F#) once it is light
slow = 0.86 + 0.14 * np.sin(2 * np.pi * t_all / 6.0 - 1.2)          # one slow breath every 6 s
start = sstep(0.0, 1.6, t_all)
tail = 1 - sstep(29.2, 30.0, t_all)
pad = np.zeros((2, N))
pad += pad_note(NOTE["D2"], start * (0.9 + 0.5 * busy), seed=1)
pad += pad_note(NOTE["A2"], start * 0.75, seed=2)
pad += pad_note(NOTE["D3"], start * (0.6 + 0.3 * busy), seed=3)
pad += pad_note(NOTE["A3"], start * (0.32 + 0.2 * busy + 0.15 * light), seed=4)
pad += pad_note(NOTE["G3"], 0.55 * busy, seed=5)
pad += pad_note(NOTE["F#4"], 0.2 * light * (1 - busy), seed=6)
pad += pad_note(NOTE["D4"], start * 0.2 + 0.22 * (light + 0.6 * ending), seed=7)
pad += pad_note(NOTE["A4"], start * (0.1 + 0.06 * busy), seed=9)
pad += pad_note(NOTE["E5"], 0.05 * ending, seed=8)
pad *= slow * tail
dry += pad * db(-21.5)
wet += pad * db(-27)

# the pulse
beats = [(float(t), 1.0) for t in np.arange(1.0, 8.01, 1.0)]
beats += [(8.5 + 0.5 * i, 1.12 if i % 2 == 0 else 0.8) for i in range(13)]        # 8.5 .. 14.5, twice as fast
beats += [(float(t), 1.0) for t in np.arange(15.0, 27.01, 1.0)]
for t, strong in beats:
    add(dry, thump(strong) * db(-11.5), t)
add(dry, thump(1.2) * db(-9.5), 0.0)
add(dry, thump(1.25) * db(-9.5), 28.0)

# a new reading every 2 s
for t in np.arange(0.5, 28.6, 2.0):
    add(wet, pan(ping(), 0.35 if int(t) % 4 == 0 else -0.35) * db(-25), float(t))

# one small bell for each thing shown
BELLS = [
    (0.0, ["D4", "A4"], -17.5, 0.0), (1.0, ["D5", "F#5"], -16, 0.15),
    (4.0, ["A4"], -15.5, -0.2), (4.5, ["E5"], -21, 0.3), (6.5, ["B4"], -15.5, 0.2),
    (8.5, ["D4", "G4"], -15, 0.0), (10.5, ["G4", "C5"], -14.5, -0.1),
    (13.5, ["E5"], -17, 0.2), (14.0, ["A4"], -16, -0.25), (15.5, ["B4"], -16, 0.0), (16.5, ["D5"], -16, 0.25),
    (17.5, ["F#5"], -17, -0.2), (19.0, ["A4"], -17, 0.1),
    (20.0, ["D5"], -15.5, -0.3), (21.0, ["E5"], -15.5, -0.1), (22.0, ["F#5"], -15.5, 0.1), (23.0, ["A5"], -15.5, 0.3),
    (25.5, ["B4", "D5"], -16.5, 0.0),
    (28.0, ["D4", "A4", "F#5"], -14, 0.0), (28.25, ["E5"], -19, 0.25), (28.5, ["A5"], -21, -0.25),
]
for t, notes, level, p in BELLS:
    for i, name in enumerate(notes):
        sig = pan(bell(NOTE[name]), p + (i - (len(notes) - 1) / 2) * 0.3) * db(level - 2.5 * i)
        add(dry, sig * 0.75, t + 0.004 * i)
        add(wet, sig * 0.9, t + 0.004 * i)

# the theme switch: four quick notes going up, like a light coming on
for i, name in enumerate(["D5", "F#5", "A5", "D6"]):
    sig = pan(bell(NOTE[name], bright=1.3), -0.3 + 0.2 * i) * db(-18.5 - i)
    add(dry, sig * 0.6, 24.5 + 0.075 * i)
    add(wet, sig, 24.5 + 0.075 * i)

# taps
for t in (14.0, 15.5, 16.5, 24.5):
    add(dry, click() * db(-11), t)
    add(wet, click() * db(-22), t)

# air for the camera
MOVES = [
    (0.0, 1.6, 180, 1400, 0.25, -24.5), (4.0, 4.9, 400, 2600, 0.5, -31), (6.3, 8.2, 300, 2000, 0.5, -32),
    (8.2, 9.0, 250, 2400, 0.45, -28.5), (10.5, 11.3, 400, 2600, 0.5, -31), (12.8, 13.6, 400, 3000, 0.5, -30),
    (14.0, 14.4, 500, 3600, 0.4, -29), (17.5, 18.3, 500, 3000, 0.5, -32), (19.0, 19.4, 500, 3200, 0.5, -30),
    (19.45, 20.0, 600, 3600, 0.55, -30.5), (20.45, 21.0, 600, 3600, 0.55, -30.5), (21.45, 22.0, 600, 3600, 0.55, -30.5),
    (22.45, 23.0, 600, 3600, 0.55, -30.5), (23.9, 24.45, 300, 4200, 0.6, -25.5), (24.5, 25.2, 900, 6000, 0.35, -30),
    (25.2, 26.1, 250, 2200, 0.5, -28), (27.2, 28.1, 220, 2400, 0.6, -26.5),
]
for t0, t1, lo, hi, peak, level in MOVES:
    sig, at = air(t0, t1, lo, hi, peak, db(level + 6.5))
    add(dry, sig, max(0.0, at))
    add(wet, sig * 0.5, max(0.0, at))

# a breath of air under everything, so silence is never digital silence
dry += np.stack([band(rng.standard_normal(N), 150, 1800) for _ in range(2)]) * db(-52) * tail

# ------------------------------------------------------------------ the room

def room(length=3.2, decay=0.75):
    n = int(length * SR)
    t = np.arange(n) / SR
    ir = np.zeros((2, n))
    for side in range(2):
        low = band(rng.standard_normal(n), 120, 1500) * np.exp(-t / decay)
        high = band(rng.standard_normal(n), 1500, 7000) * np.exp(-t / (decay * 0.45)) * 0.7
        ir[side] = (low + high) * (1 - np.exp(-t / 0.012))
    return ir / np.sqrt((ir ** 2).sum(axis=1, keepdims=True))


ir = room()
size = N + ir.shape[1]
rev = np.stack([np.fft.irfft(np.fft.rfft(wet[s], size) * np.fft.rfft(ir[s], size), size)[:N] for s in range(2)])
mix = dry + rev * db(-3.5)

# ------------------------------------------------------------------ out

mix = np.stack([band(mix[s], 28, 16000, soft=0.3) for s in range(2)])
edge = np.minimum(sstep(0, 0.012, t_all), 1 - sstep(DUR - 0.5, DUR - 0.02, t_all))
mix *= edge
# The beats are the only tall peaks. Rounding them off a little (a soft curve, no hard clipping) lets
# everything else sit louder, and gives the low beat overtones a small speaker can play.
mix /= np.abs(mix).max()
mix = np.tanh(1.7 * mix) / np.tanh(1.7)
mix *= db(-3.2)
out_dir = os.path.join(HERE, "out")
os.makedirs(out_dir, exist_ok=True)
path = os.path.join(out_dir, "nadi-trailer-audio.wav")
pcm = np.clip(mix.T * 32767, -32768, 32767).astype("<i2")
with wave.open(path, "wb") as w:
    w.setnchannels(2)
    w.setsampwidth(2)
    w.setframerate(SR)
    w.writeframes(pcm.tobytes())
rms = np.sqrt((mix ** 2).mean())
print("wrote %s  (%.1f s, peak %.1f dBFS, rms %.1f dBFS)" % (path, N / SR, 20 * np.log10(np.abs(mix).max()), 20 * np.log10(rms)))
