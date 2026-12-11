"""Анализ звука: BPM, громкость, спектр, а также шум эфира."""
import math
import os
import random
import subprocess
import wave

import numpy as np

from ..colors import clamp

# Параметры анализа звука (моно, 11 кГц).
SR, HOP, WIN, NB = 11025, 128, 512, 32
ENV_FPS = SR / HOP
INT_FPS = ENV_FPS / 8
BAND_FPS = ENV_FPS / 4

NOWIN = 0x08000000 if os.name == "nt" else 0

def decode_mono(path, ffmpeg):
    cmd = [ffmpeg, "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"]
    p = subprocess.run(cmd, capture_output=True, creationflags=NOWIN)
    return np.frombuffer(p.stdout, dtype=np.float32)


def smooth(x, k):
    if k <= 1 or len(x) == 0:
        return x
    xp = np.pad(x, (k // 2, k - 1 - k // 2), mode="edge")
    return np.convolve(xp, np.ones(k) / k, mode="valid")

def analyze(y):
    n = (len(y) - WIN) // HOP + 1
    if n < 400:
        return None
    win = np.hanning(WIN).astype(np.float32)
    nb = WIN // 2 + 1
    mags = np.empty((n, nb), np.float32)
    rms = np.empty(n, np.float32)
    ar = np.arange(WIN)
    for s in range(0, n, 2048):
        e = min(n, s + 2048)
        seg = y[(np.arange(s, e) * HOP)[:, None] + ar[None, :]]
        rms[s:e] = np.sqrt((seg * seg).mean(1))
        mags[s:e] = np.abs(np.fft.rfft(seg * win, axis=1))
    lm = np.log1p(mags[:, :160] * 4)
    flux = np.concatenate([[0.0], np.maximum(lm[1:] - lm[:-1], 0).sum(1)])
    env = np.maximum(flux - smooth(flux, 32), 0)
    env_n = np.clip(env / (np.percentile(env, 98) + 1e-6), 0, 1)

    x = flux - flux.mean()
    L = len(x)
    F = np.fft.rfft(x, 2 * L)
    ac = np.fft.irfft(F * np.conj(F))[:L]
    lags = np.arange(int(ENV_FPS * 60 / 190), min(int(ENV_FPS * 60 / 60), L - 2) + 1)
    bpms = 60 * ENV_FPS / lags
    sc = ac[lags] / (L - lags) * np.exp(-0.5 * (np.log2(bpms / 120) / 0.8) ** 2)
    j = int(np.argmax(sc))
    lag = float(lags[j])
    if 0 < j < len(lags) - 1:
        a, b, c = sc[j - 1], sc[j], sc[j + 1]
        den = a - 2 * b + c
        if den != 0:
            lag += 0.5 * (a - c) / den
    bpm = 60 * ENV_FPS / lag

    g = 8
    m = n // g
    db = 20 * np.log10(rms[:m * g].reshape(m, g).mean(1) + 1e-5)
    lo, hi = np.percentile(db, [8, 95])
    rel = np.clip((db - lo) / max(hi - lo, 6.0), 0, 1)
    absl = np.clip((db + 42) / 26, 0, 1)
    dens = smooth(env_n[:m * g].reshape(m, g).mean(1), 40)
    dens_n = np.clip(dens / (np.percentile(dens, 95) + 1e-6), 0, 1)
    bpm_n = clamp((bpm - 70) / 100)
    inten = 0.35 * rel + 0.2 * absl + 0.25 * dens_n + 0.2 * bpm_n
    inten = np.clip((smooth(inten, 24) - 0.12) / 0.75, 0, 1)

    edges = np.round(np.geomspace(2, 250, NB + 1)).astype(int)
    for i in range(1, len(edges)):
        edges[i] = max(edges[i], edges[i - 1] + 1)
    edges = np.minimum(edges, nb)
    mb = n // 4
    mg = mags[:mb * 4].reshape(mb, 4, nb).mean(1)
    bands = np.stack([mg[:, edges[i]:max(edges[i + 1], edges[i] + 1)].mean(1) for i in range(NB)], axis=1)
    bands = np.log1p(bands * 8) * np.linspace(0.8, 1.6, NB)[None, :]
    bands = np.clip(bands / (np.percentile(bands, 99) + 1e-6), 0, 1)
    return {"bpm": float(bpm), "env": env_n.astype(np.float16), "inten": inten.astype(np.float16),
            "bands": bands.astype(np.float16)}


def pseudo_analysis(vid, dur):
    rnd = random.Random(vid)
    bpm = rnd.uniform(78, 150)
    t = np.arange(int(dur * ENV_FPS)) / ENV_FPS
    env = np.exp(-((t * bpm / 60) % 1.0) * 6)
    ti = np.arange(int(dur * INT_FPS)) / INT_FPS
    inten = np.clip(0.5 * (0.5 + 0.5 * np.sin(2 * math.pi * ti / rnd.uniform(40, 90) + rnd.uniform(0, 6)))
                    + 0.5 * clamp((bpm - 70) / 100), 0, 1)
    tb = np.arange(int(dur * BAND_FPS)) / BAND_FPS
    shape = np.linspace(1.0, 0.35, NB)[None, :]
    bands = np.clip(shape * (0.35 + 0.5 * np.exp(-((tb * bpm / 60) % 1.0) * 3))[:, None]
                    * (0.8 + 0.4 * np.random.default_rng(1).random((len(tb), NB))), 0, 1)
    return {"bpm": float(bpm), "env": env.astype(np.float16), "inten": inten.astype(np.float16),
            "bands": bands.astype(np.float16), "fake": True}

def make_noise_wav(path, kind="white", crackle=True, secs=4, sr=44100):
    rng = np.random.default_rng(7)
    n = secs * sr
    w = rng.standard_normal(n)
    if kind == "pink":
        X = np.fft.rfft(w)
        f = np.arange(len(X), dtype=np.float64)
        f[0] = 1
        w = np.fft.irfft(X / np.sqrt(f), n)
        w /= w.std() * 4
    else:
        w /= 4
    t = np.arange(n) / sr
    w *= 0.8 + 0.2 * np.sin(2 * np.pi * 0.6 * t)
    if crackle:
        idx = rng.integers(0, n - 400, 60)
        for i in idx:
            k = np.exp(-np.arange(300) / 40.0) * rng.uniform(0.5, 1.0) * rng.choice([-1, 1])
            w[i:i + 300] += k * rng.standard_normal(300)
    pcm = (np.clip(w, -1, 1) * 32767 * 0.9).astype(np.int16)
    with wave.open(str(path), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(sr)
        f.writeframes(pcm.tobytes())
