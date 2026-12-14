#!/usr/bin/env python3
"""Precision and recall of sound-clip detection on synthetic takes (offline).

Each take is speech (espeak-ng, a word at a time so every word's time is
known) with events between phrases: vocal sounds that should become clips
(a growl, a lip trill, a gliding "krouuu", a "bonk", a "pew", a held
"pshhh", and sound words the recogniser would spell, "bonk" / "kablow"
said by the voice) and events that must not (breaths, coughs, lip smacks,
pauses, "um" and "hmm" (heard as words), keyboard clicks over fan noise and
mains hum). A sound starts 0-350 ms after the words before it, at -12 to +3 dB
around its kind's usual level against the speech.

Two word-time sources are scored: "timed" (the recogniser's word times, as
the fork's `transcribe --json --words` gives them, jittered ±30 ms) and
"aligned" (no word times: Shuush's own estimate from the energy track).

    python3 tests/eval/sound_clips_eval.py [--takes 200] [--seed 7] [--json]

Needs numpy and espeak-ng; never uses a microphone, a speaker or a network.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import wave
import io
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "libexec"))
import shuush_sound_clips as sc  # noqa: E402

RATE = 16000
WORDS = ("the monster should also growl when it sees you and whenever you block or hit or kick it should "
         "make a sound give me something like that the electric ones are all bad this is embarrassing "
         "let's make the zombie louder add a new level with more enemies and a boss at the end please "
         "also fix the jump so it feels lighter and the camera follows the player smoothly then run the "
         "tests again and tell me what failed").split()
SOUND_WORDS = ("bonk", "kablow", "pow", "zap", "boom")
_cache: dict[tuple, np.ndarray] = {}


def espeak(word: str, voice: str, speed: int, pitch: int) -> np.ndarray:
    key = (word, voice, speed, pitch)
    if key not in _cache:
        out = subprocess.run(["espeak-ng", "-v", voice, "-s", str(speed), "-p", str(pitch), "--stdout", word],
                             capture_output=True, check=True, timeout=10).stdout
        with wave.open(io.BytesIO(out)) as w:
            rate = w.getframerate()
            x = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
        n = int(len(x) * RATE / rate)
        x = np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32)
        env = np.abs(x) > 0.01
        idx = np.flatnonzero(env)
        x = x[max(0, idx[0] - 40): idx[-1] + 40] if len(idx) else x[:0]
        _cache[key] = x * (0.5 / (np.abs(x).max() + 1e-9))
    return _cache[key]


def envelope(n: int, attack: float, release: float) -> np.ndarray:
    a, r = max(1, int(attack * RATE)), max(1, int(release * RATE))
    e = np.ones(n, dtype=np.float32)
    e[:a] = np.linspace(0, 1, min(a, n))[: min(a, n)]
    e[-r:] *= np.linspace(1, 0, min(r, n))[-min(r, n):] if r <= n else 1
    return e


def voiced(f0: np.ndarray, formants=(500, 1500), bw=150.0, harm=25) -> np.ndarray:
    phase = 2 * np.pi * np.cumsum(f0) / RATE
    x = np.zeros_like(f0, dtype=np.float32)
    for k in range(1, harm + 1):
        fk = k * f0
        gain = sum(np.exp(-((fk - f) ** 2) / (2 * (bw * 2) ** 2)) for f in formants) + 0.15 / k
        x += (gain * np.sin(k * phase) * (fk < RATE / 2)).astype(np.float32)
    return x / (np.abs(x).max() + 1e-9)


def band_noise(n: int, lo: float, hi: float, rng: np.random.Generator) -> np.ndarray:
    spec = np.fft.rfft(rng.standard_normal(n))
    f = np.fft.rfftfreq(n, 1 / RATE)
    spec[(f < lo) | (f > hi)] = 0
    x = np.fft.irfft(spec, n).astype(np.float32)
    return x / (np.abs(x).max() + 1e-9)


def t_axis(sec: float) -> np.ndarray:
    return np.arange(int(sec * RATE)) / RATE


def sound(kind: str, rng: np.random.Generator) -> np.ndarray:
    if kind == "growl":
        t = t_axis(rng.uniform(0.45, 1.2))
        f0 = 85 + 15 * np.sin(2 * np.pi * 3 * t)
        x = voiced(f0, (450, 1100)) * (0.55 + 0.45 * np.sin(2 * np.pi * rng.uniform(22, 32) * t))
        return x * envelope(len(t), 0.03, 0.08)
    if kind == "trill":
        t = t_axis(rng.uniform(0.4, 1.0))
        x = voiced(110 + 0 * t, (350, 900)) * (0.15 + 0.85 * (np.sin(2 * np.pi * 28 * t) > 0))
        return x * envelope(len(t), 0.02, 0.06)
    if kind == "glide":
        t = t_axis(rng.uniform(0.5, 1.4))
        f0 = np.linspace(rng.uniform(140, 180), rng.uniform(220, 300), len(t))
        burst = band_noise(int(0.03 * RATE), 1500, 4000, rng) * 0.6
        x = voiced(f0, (320, 850)) * envelope(len(t), 0.04, 0.15)
        return np.concatenate([burst, x])
    if kind == "bonk":
        t = t_axis(rng.uniform(0.22, 0.32))
        x = voiced(170 + 0 * t, (600, 1000)) * np.exp(-t / 0.12)
        x[:80] += band_noise(80, 500, 3000, rng) * 0.8
        return x
    if kind == "pew":
        t = t_axis(rng.uniform(0.25, 0.4))
        return voiced(np.linspace(900, 260, len(t)), (1200, 2500), harm=8) * envelope(len(t), 0.01, 0.05)
    if kind == "pshh":
        n = int(rng.uniform(0.45, 0.8) * RATE)
        x = band_noise(n, 2000, 6500, rng) * envelope(n, 0.02, 0.1)
        return x
    if kind == "breath":
        n = int(rng.uniform(0.3, 0.7) * RATE)
        return band_noise(n, 300, 2500, rng) * np.hanning(n).astype(np.float32)
    if kind == "cough":
        parts = []
        for _ in range(rng.integers(1, 3)):
            n = int(rng.uniform(0.12, 0.22) * RATE)
            t = np.arange(n) / RATE
            x = band_noise(n, 150, 5000, rng) * 0.8 + voiced(240 + 0 * t, (700, 1400)) * 0.35
            parts.append(x * np.exp(-t / 0.06) * envelope(n, 0.004, 0.02))
            parts.append(np.zeros(int(rng.uniform(0.05, 0.1) * RATE), dtype=np.float32))
        return np.concatenate(parts[:-1])
    if kind == "smack":
        n = int(0.015 * RATE)
        return band_noise(n, 500, 6000, rng) * np.exp(-np.arange(n) / 60.0)
    if kind == "pause":
        return np.zeros(int(rng.uniform(0.4, 1.5) * RATE), dtype=np.float32)
    raise ValueError(kind)


POSITIVE = ("growl", "trill", "glide", "bonk", "pew", "pshh", "word")
NEGATIVE = ("breath", "cough", "smack", "pause", "um", "hmm")
LEVEL_DB = {"growl": -4, "trill": -4, "glide": -3, "bonk": -2, "pew": -5, "pshh": -6, "breath": -28,
            "cough": 0, "smack": -10, "pause": 0}


def make_take(rng: np.random.Generator, *, positives: bool) -> dict:
    voice = rng.choice(["en-us", "en-gb", "en-us+m3", "en-gb-x-rp", "en+m5"])  # the female variants add random noise
    speed, pitch = int(rng.integers(150, 200)), int(rng.integers(35, 70))
    audio: list[np.ndarray] = [np.zeros(int(0.25 * RATE), dtype=np.float32)]
    words: list[dict] = []
    events: list[dict] = []
    raw: list[str] = []
    pos = len(audio[0])
    n_phr = int(rng.integers(2, 5))
    for p in range(n_phr):
        for w in rng.choice(WORDS, size=int(rng.integers(3, 8))):
            x = espeak(str(w), voice, speed, pitch)
            words.append({"word": str(w), "start_ms": pos * 1000 // RATE, "end_ms": (pos + len(x)) * 1000 // RATE})
            raw.append(str(w))
            audio.append(x)
            pos += len(x)
            gap = np.zeros(int(rng.uniform(0.0, 0.05) * RATE), dtype=np.float32)
            audio.append(gap)
            pos += len(gap)
        if p == n_phr - 1 and rng.random() < 0.5:
            break
        kind = str(rng.choice(POSITIVE if positives and rng.random() < 0.7 else NEGATIVE))
        lead = np.zeros(int(rng.uniform(0.0, 0.35) * RATE), dtype=np.float32)
        audio.append(lead)
        pos += len(lead)
        if kind in ("word", "um", "hmm"):
            w = str(rng.choice(SOUND_WORDS)) if kind == "word" else kind
            x = espeak(w, voice, speed, min(99, pitch + 20))
            entry = {"word": (w.capitalize() + "!") if kind == "word" else w.capitalize() + ".",
                     "start_ms": pos * 1000 // RATE, "end_ms": (pos + len(x)) * 1000 // RATE}
            words.append(entry)
            raw.append(entry["word"])
        else:
            x = sound(kind, rng) * (0.5 * 10 ** ((LEVEL_DB[kind] + rng.uniform(-6, 3)) / 20))
        if kind in POSITIVE:
            events.append({"kind": kind, "start_ms": pos * 1000 // RATE, "end_ms": (pos + len(x)) * 1000 // RATE,
                           "after": len(raw) - (2 if kind == "word" else 1)})
        audio.append(x.astype(np.float32))
        pos += len(x)
        tail = np.zeros(int(rng.uniform(0.1, 0.35) * RATE), dtype=np.float32)
        audio.append(tail)
        pos += len(tail)
    audio.append(np.zeros(int(0.3 * RATE), dtype=np.float32))
    y = np.concatenate(audio)
    fan = band_noise(len(y), 20, 800, rng) * 10 ** (rng.uniform(-58, -46) / 20)
    hum = np.sin(2 * np.pi * 50 * np.arange(len(y)) / RATE).astype(np.float32) * 10 ** (-60 / 20)
    y = y + fan + hum
    for _ in range(int(rng.integers(0, 6))):
        at = int(rng.integers(0, len(y) - 100))
        y[at: at + 80] += band_noise(80, 1000, 7000, rng) * 10 ** (rng.uniform(-40, -30) / 20)
    jitter = [{"word": w["word"], "start_ms": max(0, w["start_ms"] + int(rng.normal(0, 30))),
               "end_ms": w["end_ms"] + int(rng.normal(0, 30))} for w in words]
    for i in range(1, len(jitter)):
        jitter[i]["start_ms"] = max(jitter[i]["start_ms"], jitter[i - 1]["end_ms"])
        jitter[i]["end_ms"] = max(jitter[i]["end_ms"], jitter[i]["start_ms"] + 20)
    return {"audio": y.astype(np.float32), "words": jitter, "events": events, "raw": " ".join(raw)}


def overlap(a: dict, b: dict) -> float:
    inter = min(a["end_ms"], b["end_ms"]) - max(a["start_ms"], b["start_ms"])
    return max(0, inter) / max(1, min(a["end_ms"] - a["start_ms"], b["end_ms"] - b["start_ms"]))


def score(takes: list[dict], mode: str) -> dict:
    tp = fp = fn = placed = 0
    by_kind: dict[str, list[int]] = {}
    neg_takes = neg_fp = 0
    for tk in takes:
        t = sc.track(tk["audio"], RATE)
        if mode == "timed":
            words = [sc.Word(w["word"], w["start_ms"], w["end_ms"]) for w in tk["words"]]
            timing = "tdt"
        else:
            words = sc.estimate_words(t, sc.activity(t), tk["raw"])
            timing = "aligned" if words else ""
        spans = sc.detect(t, words, timing, total_ms=len(tk["audio"]) * 1000 // RATE)
        found = [{"start_ms": s.start_ms, "end_ms": s.end_ms, "raw": sc.to_raw_index(s, words, tk["raw"]), "kind": s.kind}
                 for s in spans]
        used = set()
        for ev in tk["events"]:
            hit = next((i for i, f in enumerate(found) if i not in used and overlap(ev, f) >= 0.5), None)
            by_kind.setdefault(ev["kind"], [0, 0])[1] += 1
            if hit is None:
                fn += 1
                continue
            used.add(hit)
            tp += 1
            by_kind[ev["kind"]][0] += 1
            if found[hit]["raw"] == (ev["after"] + 1 if ev["kind"] == "word" else ev["after"]):
                placed += 1
        extra = len(found) - len(used)
        fp += extra
        if not tk["events"]:
            neg_takes += 1
            neg_fp += extra
    return {
        "mode": mode, "tp": tp, "fp": fp, "fn": fn,
        "precision": round(tp / max(1, tp + fp), 3), "recall": round(tp / max(1, tp + fn), 3),
        "placed": round(placed / max(1, tp), 3),
        "negative_takes": neg_takes, "false_clips_per_negative_take": round(neg_fp / max(1, neg_takes), 3),
        "recall_by_kind": {k: f"{v[0]}/{v[1]}" for k, v in sorted(by_kind.items())},
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--takes", type=int, default=200)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    rng = np.random.default_rng(args.seed)
    seeds = rng.integers(0, 2**32, size=args.takes)
    takes = [make_take(np.random.default_rng(int(sd)), positives=i % 3 != 0) for i, sd in enumerate(seeds)]
    res = [score(takes, "timed"), score(takes, "aligned")]
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        n_pos = sum(len(t["events"]) for t in takes)
        print(f"{len(takes)} takes, {n_pos} vocal sounds, seed {args.seed}")
        for r in res:
            print(f"{r['mode']:>8}: precision {r['precision']:.3f}  recall {r['recall']:.3f}  "
                  f"placed {r['placed']:.3f}  (tp {r['tp']} fp {r['fp']} fn {r['fn']}; "
                  f"{r['false_clips_per_negative_take']:.2f} false clips per take without sounds)")
            print("          recall by kind: " + "  ".join(f"{k} {v}" for k, v in r["recall_by_kind"].items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
